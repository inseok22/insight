"""Desk account deletion: reservation and job guards, the kept record, LSC sync and mail. No real Slurm or SMTP."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.api.router import api_router
from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import get_current_admin_user
from app.models.resource_reservation import ResourceReservationRequest
from app.models.signup_request import ExternalSignupRequest
from app.models.user import ApprovalStatus, User
from app.services.lsc_sync import LscSyncResult
from app.services.mail_service import MailResult
from app.services.slurm_service import SlurmCallResult, SlurmJobListResult
from app.services.user_service import approve_user

PASSWORD = "test-only-delete-Password1!"
URL = "/api/v1/users/1/delete"


class DeskUserDeleteTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'delete.sqlite'}",
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        User.__table__.create(self.engine)
        ExternalSignupRequest.__table__.create(self.engine)
        ResourceReservationRequest.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(User(id=1, username="tester01", password_hash=hash_password(PASSWORD, "ssha"),
                        surname="김", given_name="테스트", full_name="김테스트", uid_number=10006,
                        email="tester01@example.test", phone="010-1111-2222", birth_date="1990-01-15",
                        affiliation="연구1팀", approval_status=ApprovalStatus.APPROVED))
            db.add(User(id=2, username="waiting01", password_hash=hash_password(PASSWORD, "ssha"),
                        surname="이", given_name="대기", full_name="이대기", approval_status=ApprovalStatus.PENDING))
            db.add(User(id=3, username="other01", password_hash=hash_password(PASSWORD, "ssha"),
                        surname="박", given_name="다른", full_name="박다른", uid_number=10005,
                        approval_status=ApprovalStatus.APPROVED))
            db.commit()
        settings = Settings(_env_file=None, monitoring_scope="insight", signup_enabled=True)
        for target in ("app.dependencies.features.get_settings", "app.core.security.get_settings"):
            self.patch(target, return_value=settings)
        self.sync = self.patch("app.api.v1.endpoints.users.run_lsc_sync",
                               return_value=LscSyncResult(ok=True, detail="ok"))
        self.mail = self.patch("app.api.v1.endpoints.users.send_mail",
                               return_value=MailResult(ok=True, detail="sent"))
        self.configured = self.patch("app.api.v1.endpoints.users.slurm_rest_configured", return_value=True)
        self.jobs = self.patch("app.api.v1.endpoints.users.list_active_slurm_jobs_of_user",
                               return_value=SlurmJobListResult(success=True, job_ids=[]))
        self.cancel = self.patch("app.api.v1.endpoints.users.cancel_slurm_job",
                                 return_value=SlurmCallResult(success=True))

        def database():
            with Session(self.engine) as db:
                yield db

        app = FastAPI()
        app.include_router(api_router, prefix="/api/v1")
        app.dependency_overrides[get_user_db] = database
        app.dependency_overrides[get_admin_db] = database
        app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(username="operator")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def user(self, user_id=1):
        with Session(self.engine) as db:
            return db.get(User, user_id)

    def delete(self, url=URL, **body):
        return self.client.post(url, json={"reason": "퇴사", **body})

    def reservation(self, **values):
        with Session(self.engine) as db:
            db.add(ResourceReservationRequest(
                source_system="TD", requester_username="tester01", title="예약", validation_status="OK", **values))
            db.commit()

    def test_delete_keeps_the_row_so_the_uid_and_id_are_never_reissued(self):
        response = self.delete()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["success"])
        for part in ("계정이 삭제", "LSC 동기화가 완료", "결과 메일을 발송", "홈 폴더"):
            self.assertIn(part, response.json()["message"])
        user = self.user()
        self.assertEqual((user.approval_status, user.is_active, user.deleted_by, user.deletion_reason),
                         (ApprovalStatus.DELETED, False, "operator", "퇴사"))
        self.assertIsNotNone(user.deleted_at)
        # 계정을 알아볼 값은 남기고, 더 쓸 일이 없는 값은 지운다.
        self.assertEqual((user.username, user.uid_number, user.full_name, user.email),
                         ("tester01", 10006, "김테스트", "tester01@example.test"))
        self.assertEqual((user.phone, user.birth_date), (None, None))
        self.assertFalse(verify_password(PASSWORD, user.password_hash))
        self.sync.assert_called_once()
        recipient, subject, body = self.mail.call_args.args
        self.assertEqual(recipient, "tester01@example.test")
        self.assertIn("계정이 삭제", subject)
        self.assertIn("퇴사", body)
        self.assertNotIn("010-1111-2222", body)

        # 가장 큰 번호의 계정을 지워도 그 번호는 다음 사람에게 가지 않는다.
        with Session(self.engine) as db:
            self.assertEqual(approve_user(db, user_id=2, reviewed_by="operator").uid_number, 10007)
            self.assertEqual(db.scalar(select(func.count()).select_from(User)), 3)
        signup = self.client.post("/api/v1/auth/register", json={
            "username": "tester01", "password": PASSWORD, "surname": "김", "given_name": "다시",
            "email": "again@example.test", "phone": "010-3333-4444"})
        self.assertEqual(signup.status_code, 409)
        self.assertIn("다시 사용할 수 없습니다", signup.json()["detail"])
        # 삭제된 계정은 수정·비밀번호 변경·재삭제 대상이 아니고, 승인된 사용자 목록에도 나오지 않는다.
        self.assertEqual(self.client.patch("/api/v1/users/1", json={"surname": "박"}).status_code, 409)
        self.assertEqual(self.delete().status_code, 409)
        listed = self.client.get("/api/v1/users", params={"approval_status": "approved"}).json()
        self.assertNotIn("tester01", [row["username"] for row in listed])
        detail = self.client.get("/api/v1/users/1").json()
        self.assertEqual((detail["approval_status"], detail["deleted_by"], detail["deletion_reason"]),
                         ("deleted", "operator", "퇴사"))

    def test_reason_is_required_and_only_approved_users_can_be_deleted(self):
        for body in ({"reason": ""}, {"reason": "   "}, {}, {"reason": "가" * 501}, {"reason": "퇴사", "force": True}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post(URL, json=body).status_code, 422)
        self.assertEqual(self.delete("/api/v1/users/2/delete").status_code, 409)
        self.assertEqual(self.delete("/api/v1/users/99/delete").status_code, 404)
        self.assertEqual(self.user().approval_status, ApprovalStatus.APPROVED)
        self.sync.assert_not_called()
        self.mail.assert_not_called()

    def test_unsettled_reservations_block_the_delete(self):
        soon = datetime.now(timezone.utc) + timedelta(days=1)
        for status in ("PENDING_APPROVAL", "APPLYING_TO_SLURM", "SLURM_APPLY_FAILED", "SLURM_RESERVED"):
            with self.subTest(status=status):
                self.reservation(status=status, start_at=soon, end_at=soon + timedelta(hours=2))
                response = self.delete()
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIn("자원 예약 1건", response.json()["detail"])
                with Session(self.engine) as db:
                    db.query(ResourceReservationRequest).delete()
                    db.commit()
        self.assertEqual(self.user().approval_status, ApprovalStatus.APPROVED)
        self.jobs.assert_not_called()
        # 끝난 예약, 거절·취소된 요청, 다른 사람의 예약은 막지 않는다.
        past = datetime.now(timezone.utc) - timedelta(days=2)
        self.reservation(status="SLURM_RESERVED", start_at=past, end_at=past + timedelta(hours=2))
        self.reservation(status="REJECTED", start_at=soon, end_at=soon + timedelta(hours=2))
        self.reservation(status="CANCELLED", start_at=soon, end_at=soon + timedelta(hours=2))
        with Session(self.engine) as db:
            db.add(ResourceReservationRequest(source_system="TD", requester_username="other01", title="남의 예약",
                                              validation_status="OK", status="SLURM_RESERVED", start_at=soon,
                                              end_at=soon + timedelta(hours=2)))
            db.commit()
        self.assertEqual(self.delete().status_code, 200)

    def test_running_jobs_need_a_second_confirmation_before_they_are_ended(self):
        self.jobs.return_value = SlurmJobListResult(success=True, job_ids=[41, 42])
        first = self.delete()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual((first.json()["success"], first.json()["active_job_count"]), (False, 2))
        self.assertEqual(self.user().approval_status, ApprovalStatus.APPROVED)
        self.cancel.assert_not_called()
        self.sync.assert_not_called()
        self.jobs.assert_called_with("tester01")

        second = self.delete(terminate_jobs=True)
        self.assertTrue(second.json()["success"], second.text)
        self.assertIn("작업 2개를 종료", second.json()["message"])
        self.assertEqual([call.args[0] for call in self.cancel.call_args_list], [41, 42])
        self.assertEqual(self.user().approval_status, ApprovalStatus.DELETED)

    def test_slurm_trouble_stops_the_delete(self):
        self.jobs.return_value = SlurmJobListResult(success=False, job_ids=[], error="slurmrestd 500 internal")
        with self.assertLogs("app.api.v1.endpoints.users", "ERROR"):
            unknown = self.delete(terminate_jobs=True)
        self.assertEqual(unknown.status_code, 502)
        self.assertNotIn("slurmrestd", unknown.text)

        self.jobs.return_value = SlurmJobListResult(success=True, job_ids=[41, 42])
        self.cancel.side_effect = [SlurmCallResult(success=True), SlurmCallResult(success=False, error="denied")]
        with self.assertLogs("app.api.v1.endpoints.users", "ERROR"):
            stuck = self.delete(terminate_jobs=True)
        self.assertEqual(stuck.status_code, 502)
        self.assertIn("작업 42", stuck.json()["detail"])
        self.assertEqual(self.user().approval_status, ApprovalStatus.APPROVED)
        self.sync.assert_not_called()
        self.mail.assert_not_called()

    def test_without_slurm_settings_the_delete_goes_ahead_and_says_jobs_were_not_checked(self):
        self.configured.return_value = False
        response = self.delete()
        self.assertTrue(response.json()["success"], response.text)
        self.assertIn("작업은 확인하지 않았습니다", response.json()["message"])
        self.jobs.assert_not_called()

    def test_sync_or_mail_failure_keeps_the_delete_and_says_so(self):
        self.sync.return_value = LscSyncResult(ok=False, detail="종료 코드 255: connection refused")
        self.mail.return_value = MailResult(ok=False, detail="smtp down")
        response = self.delete()
        self.assertTrue(response.json()["success"], response.text)
        for part in ("LSC 동기화에 실패", "connection refused", "메일 발송에 실패"):
            self.assertIn(part, response.json()["message"])
        self.assertEqual(self.user().approval_status, ApprovalStatus.DELETED)


if __name__ == "__main__":
    unittest.main()

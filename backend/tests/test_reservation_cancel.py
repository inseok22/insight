"""Cancelling a created reservation: jobs are ended only after confirmation, Slurm is never contacted for real."""
from contextlib import ExitStack
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.api.admin import resource
from app.core.config import Settings
from app.db import init_db
from app.db.session import get_admin_db
from app.dependencies.auth import get_current_admin_user
from app.models.resource_reservation import ResourceReservationRequest
from app.services import resource_reservation_service as service
from app.services import slurm_service
from app.services.mail_service import MailResult
from app.services.slurm_service import SlurmCallResult, SlurmJobListResult, SlurmReservationQueryResult

OK = SlurmCallResult(success=True, data={})
BUSY = SlurmCallResult(success=False, error="Slurm API returned HTTP 500: reservation busy")


class ReservationCancelTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'cancel.sqlite'}",
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        ResourceReservationRequest.__table__.create(self.engine)
        soon = datetime.now() + timedelta(days=3)
        with Session(self.engine) as db:
            db.add(self.row(1, "DESK-1", "SLURM_RESERVED", soon))
            db.add(self.row(2, "DESK-2", "PENDING_APPROVAL", soon, name=None))
            db.add(self.row(3, "DESK-3", "SLURM_RESERVED", datetime.now() - timedelta(days=2)))
            db.commit()

        self.settings = Settings(_env_file=None, monitoring_scope="insight", resource_reservations_enabled=True)
        patcher = patch("app.dependencies.features.get_settings", return_value=self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(resource.router, prefix="/api")

        def admin_db():
            with Session(self.engine) as db:
                yield db
        app.dependency_overrides[get_admin_db] = admin_db
        self.app = app
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.login()

    @staticmethod
    def row(request_id, ticket, status, start, name="keep"):
        return ResourceReservationRequest(
            id=request_id, source_system="DESK", external_ticket_id=ticket, requester_username="tester01",
            notification_email="tester01@example.test", title="학습 예약", slurm_partition="gpu_part",
            start_at=start, end_at=start + timedelta(hours=12), status=status, validation_status="OK",
            slurm_reservation_name=ticket if name else None)

    def login(self):
        self.app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(username="admin")

    def cancel(self, request_id=1, *, jobs=(), job_results=None, delete_results=(OK,), still_listed=True, **body):
        """Run one cancel call against a scripted Slurm and return (response, calls made)."""
        calls = SimpleNamespace(jobs=[], deletes=0, mails=[])
        delete_iter = iter(delete_results)

        def cancel_job(job_id):
            calls.jobs.append(job_id)
            return (job_results or {}).get(job_id, OK)

        def delete(_name):
            calls.deletes += 1
            return next(delete_iter)

        def mail(to, subject, mail_body):
            calls.mails.append((to, subject, mail_body))
            return MailResult(ok=True, detail="sent")

        listed = [{"name": f"DESK-{request_id}"}] if still_listed else []
        with ExitStack() as stack:
            for name, replacement in (
                ("list_active_slurm_jobs_in_reservation",
                 lambda _name: jobs if isinstance(jobs, SlurmJobListResult)
                 else SlurmJobListResult(success=True, job_ids=list(jobs))),
                ("cancel_slurm_job", cancel_job), ("delete_slurm_reservation", delete),
                ("list_slurm_reservations",
                 lambda: SlurmReservationQueryResult(success=True, reservations=listed)),
                ("send_mail", mail),
            ):
                stack.enter_context(patch.object(service, name, side_effect=replacement))
            stack.enter_context(patch.object(service.time, "sleep"))
            response = self.client.post(f"/api/admin/resource/reservation-requests/{request_id}/cancel",
                                        json={"cancellationReason": "장비 점검", **body})
        return response, calls

    def stored(self, request_id=1):
        with Session(self.engine) as db:
            return db.get(ResourceReservationRequest, request_id)

    def test_upcoming_reservation_is_deleted_and_the_requester_is_told_why(self):
        response, calls = self.cancel()
        data = response.json()
        self.assertEqual((response.status_code, data["success"], data["status"]), (200, True, "CANCELLED"))
        self.assertEqual((calls.jobs, calls.deletes), ([], 1))
        row = self.stored()
        self.assertEqual((row.status, row.cancelled_by, row.cancellation_reason, row.cancelled_job_count),
                         ("CANCELLED", "admin", "장비 점검", 0))
        self.assertIsNotNone(row.cancelled_at)
        (to, subject, body), = calls.mails
        self.assertEqual(to, "tester01@example.test")
        self.assertIn("취소", subject)
        self.assertIn("취소 사유: 장비 점검", body)
        self.assertIn("예약 이름: DESK-1", body)
        self.assertNotIn("함께 종료", body)

    def test_running_jobs_need_an_explicit_confirmation_before_anything_is_touched(self):
        response, calls = self.cancel(jobs=(11, 12))
        data = response.json()
        self.assertEqual((data["success"], data["status"], data["activeJobCount"]), (False, "SLURM_RESERVED", 2))
        self.assertEqual((calls.jobs, calls.deletes, calls.mails), ([], 0, []))
        self.assertEqual(self.stored().status, "SLURM_RESERVED")

    def test_confirmed_cancel_ends_the_jobs_then_retries_the_delete_until_slurm_lets_go(self):
        response, calls = self.cancel(jobs=(11, 12), delete_results=(BUSY, BUSY, OK), terminateJobs=True)
        data = response.json()
        self.assertEqual((data["success"], data["status"], data["activeJobCount"]), (True, "CANCELLED", 2))
        self.assertEqual((calls.jobs, calls.deletes), ([11, 12], 3))
        self.assertEqual(self.stored().cancelled_job_count, 2)
        self.assertIn("작업 2개가 함께 종료", calls.mails[0][2])

    def test_slurm_failures_leave_the_request_reserved_so_it_can_be_tried_again(self):
        cases = (
            dict(jobs=SlurmJobListResult(success=False, job_ids=[], error="jobs down")),
            dict(jobs=(11, 12), job_results={12: BUSY}, terminateJobs=True),
            dict(delete_results=(BUSY,)),
            dict(jobs=(11,), delete_results=(BUSY,) * service.RESERVATION_DELETE_ATTEMPTS, terminateJobs=True),
        )
        for case in cases:
            with self.subTest(case=case):
                response, calls = self.cancel(**case)
                data = response.json()
                self.assertEqual((data["success"], data["status"]), (False, "SLURM_RESERVED"))
                self.assertTrue(data["slurmError"])
                self.assertEqual(calls.mails, [])
                self.assertEqual((self.stored().status, self.stored().cancelled_at), ("SLURM_RESERVED", None))
        response, _ = self.cancel()
        self.assertEqual((response.json()["status"], self.stored().slurm_error), ("CANCELLED", None))

    def test_reservation_already_gone_from_slurm_counts_as_cancelled(self):
        response, calls = self.cancel(delete_results=(BUSY,), still_listed=False)
        self.assertEqual((response.json()["status"], calls.deletes), ("CANCELLED", 1))

    def test_only_a_live_created_reservation_with_a_reason_can_be_cancelled(self):
        for request_id, body, code in ((2, {}, 400), (3, {}, 400), (99, {}, 404),
                                       (1, {"cancellationReason": "   "}, 400)):
            with self.subTest(request_id=request_id, body=body):
                response, calls = self.cancel(request_id, **body)
                self.assertEqual(response.status_code, code)
                self.assertEqual((calls.deletes, calls.mails), (0, []))
        self.assertEqual(self.client.post("/api/admin/resource/reservation-requests/1/cancel", json={}).status_code, 422)

    def test_cancel_needs_login_and_the_feature(self):
        del self.app.dependency_overrides[get_current_admin_user]
        self.assertEqual(self.cancel()[0].status_code, 401)
        self.login()
        self.settings = Settings(_env_file=None, monitoring_scope="insight", resource_reservations_enabled=False)
        with patch("app.dependencies.features.get_settings", return_value=self.settings):
            response, calls = self.cancel()
        self.assertEqual((response.status_code, calls.deletes), (403, 0))
        self.assertEqual(self.stored().status, "SLURM_RESERVED")

    def test_cancelled_request_shows_in_lists_can_be_mailed_again_and_reaches_the_integration(self):
        self.cancel(jobs=(11,), terminateJobs=True)
        with patch.object(service, "send_mail", return_value=MailResult(ok=True, detail="sent")) as mail:
            resent = self.client.post("/api/admin/resource/reservation-requests/1/resend-notification")
        self.assertTrue(resent.json()["success"])
        self.assertIn("작업 1개가 함께 종료", mail.call_args.args[2])
        item = next(row for row in self.client.get("/api/admin/resource/reservation-requests").json()["items"]
                    if row["id"] == "1")
        self.assertEqual((item["status"], item["cancellationReason"], item["cancelledBy"], item["cancelledJobCount"]),
                         ("CANCELLED", "장비 점검", "admin", 1))
        self.assertEqual(item["auditLogs"][-1]["action"], "CANCELLED")
        with Session(self.engine) as db:
            external = service.get_external_reservation_status(db, source_system="DESK", request_id=1)
            other = service.get_external_reservation_status(db, source_system="DESK", request_id=3)
        self.assertEqual((external.status, external.cancellationReason, external.slurmReservationName),
                         ("CANCELLED", "장비 점검", None))
        self.assertIsNotNone(external.cancelledAt)
        self.assertIsNone(other.cancellationReason)

    def test_lookup_marks_only_live_insight_reservations_as_cancellable(self):
        raw = [{"name": "DESK-1"}, {"name": "manual"}]
        with patch.object(service, "list_slurm_reservations",
                          return_value=SlurmReservationQueryResult(success=True, reservations=raw)):
            before = self.client.get("/api/admin/resource/reservations").json()["items"]
            self.cancel()
            after = self.client.get("/api/admin/resource/reservations").json()["items"]
        self.assertEqual([item["insightRequestId"] for item in before], ["1", None])
        self.assertEqual([item["insightRequestId"] for item in after], [None, None])


class SlurmCancelCallsTest(unittest.TestCase):
    def setUp(self):
        settings = Settings(_env_file=None, monitoring_scope="insight", SLURM_REST_BASE_URL="http://slurm.test:6820",
                            SLURM_REST_API_VERSION="v0.0.44", SLURM_REST_USER_NAME="root",
                            SLURM_REST_USER_TOKEN="test-only-token")
        patcher = patch.object(slurm_service, "get_settings", return_value=settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, function, argument, body):
        sent = []

        def urlopen(request, timeout):
            sent.append((request.get_method(), request.full_url, request.get_header("X-slurm-user-token")))
            if isinstance(body, Exception):
                raise body
            return io.BytesIO(json.dumps(body).encode())
        with patch.object(slurm_service, "urlopen", side_effect=urlopen):
            return function(argument), sent

    def test_only_unfinished_jobs_of_that_reservation_are_listed(self):
        jobs = [{"job_id": 1, "resv_name": "DESK-1", "job_state": ["RUNNING"]},
                {"job_id": 2, "resv_name": "DESK-1", "job_state": ["PENDING"]},
                {"job_id": 3, "resv_name": "DESK-1", "job_state": ["COMPLETED"]},
                {"job_id": 4, "resv_name": "DESK-1", "job_state": "CANCELLED"},
                {"job_id": 5, "resv_name": "DESK-10", "job_state": ["RUNNING"]},
                {"job_id": 6, "resv_name": "", "job_state": ["RUNNING"]}]
        result, sent = self.call(slurm_service.list_active_slurm_jobs_in_reservation, "DESK-1", {"jobs": jobs})
        self.assertEqual((result.success, result.job_ids), (True, [1, 2]))
        self.assertEqual(sent, [("GET", "http://slurm.test:6820/slurm/v0.0.44/jobs/", "test-only-token")])

    def test_delete_calls_use_escaped_paths_and_report_errors_in_a_200_body(self):
        result, sent = self.call(slurm_service.delete_slurm_reservation, "a/b c", {"errors": []})
        self.assertTrue(result.success)
        self.assertEqual(sent[0][:2], ("DELETE", "http://slurm.test:6820/slurm/v0.0.44/reservation/a%2Fb%20c"))
        result, sent = self.call(slurm_service.cancel_slurm_job, 42, {"errors": [{"error": "Invalid job id"}]})
        self.assertFalse(result.success)
        self.assertIn("Invalid job id", result.error)
        self.assertEqual(sent[0][:2], ("DELETE", "http://slurm.test:6820/slurm/v0.0.44/job/42"))
        refused = HTTPError("http://slurm.test", 500, "err", None, io.BytesIO(b'{"errors":[{"error":"busy"}]}'))
        result, _ = self.call(slurm_service.delete_slurm_reservation, "DESK-1", refused)
        self.assertFalse(result.success)
        self.assertIn("HTTP 500", result.error)
        self.assertNotIn("test-only-token", result.error)


class ReservationSchemaUpgradeTest(unittest.TestCase):
    def test_existing_table_gains_the_cancel_columns_and_a_second_run_changes_nothing(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        engine = create_engine(f"sqlite:///{Path(directory.name) / 'old.sqlite'}")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE resource_reservation_requests (id INTEGER PRIMARY KEY, admin_memo TEXT)"))
        with patch.object(init_db, "admin_engine", engine):
            init_db.ensure_resource_reservation_schema()
            init_db.ensure_resource_reservation_schema()
        columns = {column["name"] for column in inspect(engine).get_columns("resource_reservation_requests")}
        self.assertLessEqual({"cancelled_by", "cancelled_at", "cancellation_reason", "cancelled_job_count"}, columns)


if __name__ == "__main__":
    unittest.main()

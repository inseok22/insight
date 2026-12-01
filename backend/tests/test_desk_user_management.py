"""Admin edits of approved Desk users against isolated SQLite; LSC sync is never really run."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.router import api_router
from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import get_current_admin_user
from app.models.user import ApprovalStatus, User
from app.services.lsc_sync import LscSyncResult

OLD_PASSWORD = "test-only-old-Password1!"
NEW_PASSWORD = "test-only-new-Password2!"


class DeskUserManagementTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'users.sqlite'}",
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        User.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(User(id=1, username="tester01", password_hash=hash_password(OLD_PASSWORD, "ssha"),
                        surname="김", given_name="테스트", full_name="김테스트", group_name="tslurm",
                        uid_number=10005, email="tester01@example.test", birth_date="1990-01-15",
                        affiliation="연구1팀", approval_status=ApprovalStatus.APPROVED))
            db.add(User(id=2, username="waiting01", password_hash=hash_password(OLD_PASSWORD, "ssha"),
                        surname="이", given_name="대기", full_name="이대기",
                        approval_status=ApprovalStatus.PENDING))
            db.commit()
        settings = Settings(_env_file=None, monitoring_scope="insight", signup_enabled=True)
        for target in ("app.dependencies.features.get_settings", "app.core.security.get_settings"):
            patcher = patch(target, return_value=settings)
            patcher.start()
            self.addCleanup(patcher.stop)
        sync = patch("app.api.v1.endpoints.users.run_lsc_sync",
                     return_value=LscSyncResult(ok=True, detail="ok"))
        self.sync = sync.start()
        self.addCleanup(sync.stop)

        def database():
            with Session(self.engine) as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(api_router, prefix="/api/v1")
        self.app.dependency_overrides[get_user_db] = database
        self.app.dependency_overrides[get_admin_db] = lambda: None
        self.app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(username="operator")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def user(self, user_id=1):
        with Session(self.engine) as db:
            return db.get(User, user_id)

    def change_password(self, user_id=1, **body):
        return self.client.put(f"/api/v1/users/{user_id}/password",
                               json={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD, **body})

    def test_profile_change_updates_full_name_and_syncs(self):
        response = self.client.patch("/api/v1/users/1", json={
            "surname": " 박 ", "email": "changed@example.test", "affiliation": ""})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("LSC 동기화가 완료", response.json()["message"])
        user = self.user()
        self.assertEqual((user.surname, user.given_name, user.full_name), ("박", "테스트", "박테스트"))
        self.assertEqual((user.email, user.affiliation, user.birth_date),
                         ("changed@example.test", None, "1990-01-15"))
        self.assertEqual((user.username, user.uid_number, user.group_name), ("tester01", 10005, "tslurm"))
        self.assertTrue(verify_password(OLD_PASSWORD, user.password_hash))
        self.sync.assert_called_once()

    def test_desk_only_fields_and_unchanged_values_do_not_sync(self):
        response = self.client.patch("/api/v1/users/1", json={"affiliation": "연구2팀", "birth_date": "1991-02-03"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("LSC", response.json()["message"])
        same = self.client.patch("/api/v1/users/1", json={"surname": "김", "email": "tester01@example.test"})
        self.assertEqual(same.json()["message"], "변경된 내용이 없습니다.")
        self.sync.assert_not_called()

    def test_identity_fields_cannot_be_changed(self):
        for field, value in (("username", "other01"), ("uid_number", 1), ("group_name", "root"),
                             ("id", 9), ("password", NEW_PASSWORD), ("password_hash", "{SSHA}x"),
                             ("approval_status", "pending"), ("is_active", True)):
            with self.subTest(field=field):
                response = self.client.patch("/api/v1/users/1", json={field: value, "surname": "박"})
                self.assertEqual(response.status_code, 422, response.text)
        user = self.user()
        self.assertEqual((user.username, user.surname, user.uid_number), ("tester01", "김", 10005))
        self.sync.assert_not_called()

    def test_profile_rejects_empty_names_and_empty_requests(self):
        for body in ({}, {"surname": ""}, {"surname": "  "}, {"given_name": None}, {"surname": "가" * 51},
                     {"email": "a" * 101}):
            with self.subTest(body=body):
                self.assertEqual(self.client.patch("/api/v1/users/1", json=body).status_code, 422)
        self.assertEqual(self.user().full_name, "김테스트")

    def test_password_change_replaces_only_the_hash(self):
        response = self.change_password()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(NEW_PASSWORD, response.text)
        user = self.user()
        self.assertTrue(user.password_hash.startswith("{SSHA}"))
        self.assertTrue(verify_password(NEW_PASSWORD, user.password_hash))
        self.assertFalse(verify_password(OLD_PASSWORD, user.password_hash))
        self.assertEqual((user.username, user.full_name, user.email), ("tester01", "김테스트", "tester01@example.test"))
        self.sync.assert_called_once()

    def test_invalid_password_requests_change_nothing_and_echo_nothing(self):
        cases = [{"password_confirm": NEW_PASSWORD + "x"}, {"password": "Abc123!", "password_confirm": "Abc123!"},
                 {"password": "a" * 129, "password_confirm": "a" * 129}, {"password_confirm": None},
                 {"username": "other01"}, {"password": {"value": NEW_PASSWORD}}]
        for body in cases:
            with self.subTest(fields=list(body)):
                response = self.change_password(**body)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIsInstance(response.json()["detail"], str)
                for secret in (NEW_PASSWORD, "Abc123!", '"input"'):
                    self.assertNotIn(secret, response.text)
        missing = self.client.put("/api/v1/users/1/password", json={"password": NEW_PASSWORD})
        self.assertEqual(missing.status_code, 422)
        broken = self.client.put("/api/v1/users/1/password", headers={"Content-Type": "application/json"},
                                 content='{"password":"' + NEW_PASSWORD)
        self.assertEqual(broken.status_code, 422)
        self.assertNotIn(NEW_PASSWORD, broken.text)
        self.assertTrue(verify_password(OLD_PASSWORD, self.user().password_hash))
        self.sync.assert_not_called()

    def test_only_approved_existing_users_can_be_edited(self):
        self.assertEqual(self.client.patch("/api/v1/users/2", json={"surname": "박"}).status_code, 409)
        self.assertEqual(self.change_password(2).status_code, 409)
        self.assertEqual(self.client.patch("/api/v1/users/99", json={"surname": "박"}).status_code, 404)
        self.assertEqual(self.change_password(99).status_code, 404)
        waiting = self.user(2)
        self.assertEqual(waiting.surname, "이")
        self.assertTrue(verify_password(OLD_PASSWORD, waiting.password_hash))
        self.sync.assert_not_called()

    def test_sync_failure_or_skip_keeps_the_change_and_says_so(self):
        self.sync.return_value = LscSyncResult(ok=False, detail="connection refused")
        failed = self.change_password()
        self.assertEqual(failed.status_code, 200)
        self.assertIn("실패", failed.json()["message"])
        self.assertTrue(verify_password(NEW_PASSWORD, self.user().password_hash))
        self.sync.return_value = LscSyncResult(ok=True, detail="", skipped=True)
        skipped = self.client.patch("/api/v1/users/1", json={"given_name": "변경"})
        self.assertIn("실행하지 않았습니다", skipped.json()["message"])
        self.assertNotIn("완료", skipped.json()["message"])

    def test_requires_admin_login_and_the_signup_feature(self):
        del self.app.dependency_overrides[get_current_admin_user]
        self.assertEqual(self.client.patch("/api/v1/users/1", json={"surname": "박"}).status_code, 401)
        self.assertEqual(self.change_password().status_code, 401)
        off = Settings(_env_file=None, monitoring_scope="insight", signup_enabled=False)
        with patch("app.dependencies.features.get_settings", return_value=off):
            self.assertEqual(self.client.patch("/api/v1/users/1", json={"surname": "박"}).status_code, 404)
            self.assertEqual(self.change_password().status_code, 404)
        self.assertEqual(self.user().surname, "김")

    def test_signup_validation_error_does_not_echo_the_password(self):
        response = self.client.post("/api/v1/auth/register", json={
            "username": "Bad Name", "password": "Abc123!", "surname": "김", "given_name": "테스트"})
        self.assertEqual(response.status_code, 422)
        self.assertIsInstance(response.json()["detail"], str)
        self.assertNotIn("Abc123!", response.text)
        ok = self.client.post("/api/v1/auth/register", json={
            "username": "newuser01", "password": NEW_PASSWORD, "surname": "김", "given_name": "신규"})
        self.assertEqual(ok.status_code, 201, ok.text)
        self.assertNotIn(NEW_PASSWORD, ok.text)


if __name__ == "__main__":
    unittest.main()

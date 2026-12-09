"""Admin edits of approved Desk users against isolated SQLite; LSC sync is never really run."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from app.api.router import api_router
from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import get_current_admin_user
from app.models.signup_request import ExternalSignupRequest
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
        ExternalSignupRequest.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(User(id=1, username="tester01", password_hash=hash_password(OLD_PASSWORD, "ssha"),
                        surname="김", given_name="테스트", full_name="김테스트", group_name="tslurm",
                        uid_number=10005, email="tester01@example.test", phone="010-1111-2222",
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
        self.assertEqual((user.email, user.affiliation, user.phone),
                         ("changed@example.test", None, "010-1111-2222"))
        self.assertEqual((user.username, user.uid_number, user.group_name), ("tester01", 10005, "tslurm"))
        self.assertTrue(verify_password(OLD_PASSWORD, user.password_hash))
        self.sync.assert_called_once()

    def test_desk_only_fields_and_unchanged_values_do_not_sync(self):
        response = self.client.patch("/api/v1/users/1", json={"affiliation": "연구2팀", "phone": " 010-3333-4444 "})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("LSC", response.json()["message"])
        self.assertEqual(self.user().phone, "010-3333-4444")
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
                     {"email": "a" * 101}, {"email": "not-an-address"}, {"phone": ""}, {"phone": None},
                     {"phone": "01011112222"}, {"phone": "02-123-4567"}, {"phone": "010-1111-22223"},
                     {"birth_date": "1990-01-15"}):
            with self.subTest(body=body):
                self.assertEqual(self.client.patch("/api/v1/users/1", json=body).status_code, 422)
        self.assertEqual((self.user().full_name, self.user().phone), ("김테스트", "010-1111-2222"))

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
        signup = {"username": "newuser01", "password": NEW_PASSWORD, "surname": "김", "given_name": "신규",
                  "email": "newuser01@example.test", "phone": "010-5555-6666"}
        # 이메일과 연락처는 필수이고, 연락처는 010-0000-0000 모양만 받는다.
        for change in ({"email": None}, {"phone": None}, {"email": ""}, {"phone": ""}, {"email": "newuser01"},
                       {"phone": "01055556666"}, {"phone": "011-555-6666"}):
            with self.subTest(change=change):
                bad = {key: value for key, value in {**signup, **change}.items() if value is not None}
                self.assertEqual(self.client.post("/api/v1/auth/register", json=bad).status_code, 422)
        ok = self.client.post("/api/v1/auth/register", json={**signup, "birth_date": "1990-01-15"})
        self.assertEqual(ok.status_code, 201, ok.text)
        self.assertEqual((ok.json()["phone"], ok.json()["email"]), ("010-5555-6666", "newuser01@example.test"))
        self.assertNotIn("birth_date", ok.json())
        with Session(self.engine) as db:
            self.assertIsNone(db.scalar(select(User).where(User.username == "newuser01")).birth_date)
        self.assertNotIn(NEW_PASSWORD, ok.text)


class UserPhoneColumnTest(unittest.TestCase):
    """연락처를 받기 전에 만들어진 서버를 올릴 때의 동작."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'old.sqlite'}")
        self.addCleanup(self.engine.dispose)
        patcher = patch("app.db.init_db.user_engine", self.engine)
        patcher.start()
        self.addCleanup(patcher.stop)

    def phones(self):
        with self.engine.connect() as connection:
            return dict(connection.execute(text("SELECT username, phone FROM users")).all())

    def test_existing_accounts_get_the_placeholder_once(self):
        from app.db.init_db import LEGACY_USER_PHONE, ensure_user_phone_column
        ensure_user_phone_column()  # 표가 아직 없으면 아무것도 하지 않는다
        with self.engine.begin() as connection:
            connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50), "
                                    "approval_status VARCHAR(20), birth_date VARCHAR(20))"))
            connection.execute(text("INSERT INTO users (username, approval_status, birth_date) VALUES "
                                    "('user1', 'approved', '1990-01-15'), ('waiting01', 'pending', NULL)"))
        ensure_user_phone_column()
        self.assertEqual(LEGACY_USER_PHONE, "010-1234-5678")
        self.assertEqual(self.phones(), {"user1": LEGACY_USER_PHONE, "waiting01": LEGACY_USER_PHONE})
        # 열이 이미 있으면 다시 채우지 않는다. 고친 번호도, 비어 있는 값도 그대로 둔다.
        with self.engine.begin() as connection:
            connection.execute(text("UPDATE users SET phone = '010-9999-0000' WHERE username = 'user1'"))
            connection.execute(text("INSERT INTO users (username, approval_status) VALUES ('later01', 'pending')"))
        ensure_user_phone_column()
        self.assertEqual(self.phones(), {"user1": "010-9999-0000", "waiting01": LEGACY_USER_PHONE, "later01": None})
        columns = {column["name"] for column in inspect(self.engine).get_columns("users")}
        self.assertIn("birth_date", columns)  # 예전 값은 지우지 않는다


if __name__ == "__main__":
    unittest.main()

"""Desk signup password storage: {SSHA} by default, {ARGON2} when the site opts in."""
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.schemas.user import UserCreate
from app.services import user_service

PASSWORD = "test-only-Password1!"


class FakeDb:
    def __init__(self):
        self.added = []

    def scalar(self, *_):
        return None

    def add(self, item):
        self.added.append(item)

    def commit(self):
        pass

    def refresh(self, _):
        pass


class DeskPasswordSchemeTest(unittest.TestCase):
    def test_default_keeps_the_existing_ssha_format(self):
        settings = Settings(_env_file=None)
        self.assertEqual(settings.desk_password_scheme, "ssha")
        with patch("app.core.security.get_settings", return_value=settings):
            self.assertTrue(hash_password(PASSWORD).startswith("{SSHA}"))

    def test_argon2_uses_the_openldap_module_format(self):
        settings = Settings(_env_file=None, desk_password_scheme="argon2")
        with patch("app.core.security.get_settings", return_value=settings):
            first, second = hash_password(PASSWORD), hash_password(PASSWORD)
        # OpenLDAP's argon2 module expects the scheme name followed by the PHC string.
        self.assertRegex(first, r"^\{ARGON2\}\$argon2id\$v=19\$m=\d+,t=\d+,p=\d+\$[A-Za-z0-9+/]+\$[A-Za-z0-9+/]+$")
        self.assertNotEqual(first, second)
        self.assertNotIn(PASSWORD, first)
        self.assertLessEqual(len(first), User.password_hash.type.length)
        self.assertTrue(verify_password(PASSWORD, first))
        self.assertFalse(verify_password("incorrect-password", first))
        self.assertFalse(verify_password(PASSWORD, "{ARGON2}not-a-hash"))

    def test_unknown_scheme_is_rejected_at_startup(self):
        for value in ("sha1", "plain", "", "ARGON2ID"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, desk_password_scheme=value)

    def test_signup_stores_the_configured_scheme(self):
        payload = UserCreate(username="tester01", password=PASSWORD, surname="Kim", given_name="Test",
                             group_name="tslurm", email="tester01@example.test", phone="010-1234-5678")
        for scheme, prefix in (("ssha", "{SSHA}"), ("argon2", "{ARGON2}$argon2id$")):
            with self.subTest(scheme=scheme):
                db = FakeDb()
                settings = Settings(_env_file=None, desk_password_scheme=scheme)
                with patch("app.core.security.get_settings", return_value=settings):
                    user_service.create_user(db, payload)
                self.assertTrue(db.added[0].password_hash.startswith(prefix))

    def test_signup_password_needs_at_least_eight_characters(self):
        from app.schemas.auth import RegisterRequest
        fields = dict(username="tester01", surname="Kim", given_name="Test", email="tester01@example.test",
                      phone="010-1234-5678")
        for schema in (UserCreate, RegisterRequest):
            with self.subTest(schema=schema.__name__):
                with self.assertRaises(ValidationError):
                    schema(password="Abc123!", **fields)          # 7자
                self.assertEqual(schema(password="Abc1234!", **fields).password, "Abc1234!")  # 8자
                with self.assertRaises(ValidationError):
                    schema(password="a" * 129, **fields)


if __name__ == "__main__":
    unittest.main()

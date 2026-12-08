"""Desk ids: 3~20 lowercase letters and digits, starting with a letter, on both signup and admin creation."""
import unittest

from pydantic import ValidationError

from app.schemas.auth import RegisterRequest
from app.schemas.user import UserCreate

COMMON = dict(password="test-only-pass-1", surname="테스트", given_name="사용자", email="u@example.test",
              phone="010-1234-5678")


class UsernameRuleTest(unittest.TestCase):
    def test_accepted_and_refused_ids(self):
        for schema in (RegisterRequest, UserCreate):
            for good in ("abc", "user1", "a1b2c3", "a" * 20):
                with self.subTest(schema=schema.__name__, good=good):
                    self.assertEqual(schema(username=good, **COMMON).username, good)
            for bad in ("ab", "a" * 21, "desk-user", "desk_user", "User1", "1user", "12345", "us er", "사용자"):
                with self.subTest(schema=schema.__name__, bad=bad):
                    with self.assertRaises(ValidationError):
                        schema(username=bad, **COMMON)


if __name__ == "__main__":
    unittest.main()

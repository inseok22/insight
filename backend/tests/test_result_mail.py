"""Approval/rejection result mail against a local fake SMTP server; no real mail server is contacted."""
from datetime import datetime
from email import message_from_string
from email.header import decode_header, make_header
from pathlib import Path
import socketserver
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.admin import resource
from app.api.external import td as external_td, v1 as external_v1
from app.api.router import api_router
from app.core.config import Settings
from app.core.security import hash_password
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import get_current_admin_user
from app.models.resource_reservation import ResourceReservationRequest
from app.models.signup_request import ExternalSignupRequest
from app.models.user import ApprovalStatus, User
from app.services import mail_service
from app.services.lsc_sync import LscSyncResult
from app.services.mail_service import MailResult
from app.services.slurm_service import SlurmReservationResult

SMTP_PASSWORD = "test-only-smtp-Password1!"
PORTAL_KEY = "test-only-portal-key-000000000000"
DESK_KEY = "test-only-legacy-td-key"
SIGNUP_PASSWORD = "test-only-signup-Password1!"
PORTAL_URL = "/api/external/v1/resource-reservation-requests"
DESK_URL = "/api/external/td/resource-reservation-requests"


def reservation_body(**changes):
    return {"externalTicketId": "AX-7", "requesterUsername": "tester02", "notificationEmail": "tester02@example.test",
            "title": "추론 예약", "partitionLabel": "GPU", "requestedCpuCores": 32, "requestedGpuCount": 2,
            "requestedMemoryGb": 64,
            "schedule": {"year": 2027, "month": 1, "day": 5, "hour": 9, "minute": 0, "durationText": "4h"}, **changes}


class FakeSmtpHandler(socketserver.StreamRequestHandler):
    """Just enough SMTP to accept one message per connection and keep it."""

    def handle(self):
        self.wfile.write(b"220 fake ESMTP\r\n")
        while line := self.rfile.readline():
            command = line.strip().upper()
            if command.startswith((b"EHLO", b"HELO")):
                self.wfile.write(b"250 fake\r\n")
            elif command == b"DATA":
                self.wfile.write(b"354 go\r\n")
                data = b""
                while (part := self.rfile.readline()) not in (b".\r\n", b""):
                    data += part
                self.server.messages.append(data.decode("utf-8"))
                self.wfile.write(b"250 queued\r\n")
            elif command == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"250 ok\r\n")


def text_of(raw: str) -> tuple[str, str, str]:
    message = message_from_string(raw)
    body = message.get_payload(decode=True).decode(message.get_content_charset() or "utf-8")
    return str(make_header(decode_header(message["Subject"]))), message["To"], body


class ResultMailTest(unittest.TestCase):
    def setUp(self):
        self.smtp = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSmtpHandler)
        self.smtp.messages = []
        threading.Thread(target=self.smtp.serve_forever, daemon=True).start()
        self.addCleanup(self.smtp.server_close)
        self.addCleanup(self.smtp.shutdown)
        self.use(MAIL_ENABLED=True)

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'mail.sqlite'}",
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        User.__table__.create(self.engine)
        ExternalSignupRequest.__table__.create(self.engine)
        ResourceReservationRequest.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(User(id=1, username="waiting01", password_hash=hash_password("seed-only-Password1!", "ssha"),
                        surname="최", given_name="대기", full_name="최대기", email="waiting01@example.test"))
            db.add(User(id=2, username="nomail01", password_hash=hash_password("seed-only-Password1!", "ssha"),
                        surname="무", given_name="메일", full_name="무메일"))
            # 포탈 예약 접수는 승인된 계정의 아이디만 받는다.
            db.add(User(id=3, username="tester02", password_hash=hash_password("seed-only-Password1!", "ssha"),
                        surname="예", given_name="약", full_name="예약", email="tester02@example.test",
                        approval_status="approved"))
            db.add(ResourceReservationRequest(
                id=1, source_system="TD", external_ticket_id="T-1", requester_username="tester01",
                notification_email="tester01@example.test", title="학습 예약", slurm_partition="gpu_part",
                start_at=datetime(2026, 12, 24, 9, 0), end_at=datetime(2026, 12, 24, 18, 0),
                status="PENDING_APPROVAL", validation_status="OK"))
            db.commit()

        def database():
            with Session(self.engine) as db:
                yield db

        self.lsc = self.patch("app.api.v1.endpoints.users.run_lsc_sync",
                              return_value=LscSyncResult(ok=True, detail="ok"))
        self.slurm = self.patch("app.services.resource_reservation_service.create_or_update_slurm_reservation",
                                return_value=SlurmReservationResult(success=True))
        self.patch("app.services.resource_reservation_service.build_slurm_reservation_payload",
                   return_value={"name": "td-1-tester01"})
        app = FastAPI()
        app.include_router(api_router, prefix="/api/v1")
        app.include_router(resource.router, prefix="/api")
        app.include_router(external_v1.router, prefix="/api")
        app.include_router(external_td.router, prefix="/api")
        app.dependency_overrides[get_user_db] = database
        app.dependency_overrides[get_admin_db] = database
        app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(username="operator")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def use(self, **overrides):
        values = dict(monitoring_scope="insight", signup_enabled=True, SMTP_HOST="127.0.0.1",
                      EXTERNAL_API_KEYS=f"axportal={PORTAL_KEY}", TD_API_KEY=DESK_KEY,
                      SMTP_PORT=self.smtp.server_address[1], SMTP_SECURITY="none",
                      MAIL_FROM="insight@example.test", DESK_LOGIN_URL="https://desk.example.test/login")
        self.settings = Settings(_env_file=None, **{**values, **overrides})
        for target in ("app.services.mail_service.get_settings", "app.dependencies.features.get_settings",
                       "app.core.security.get_settings", "app.api.external.v1.get_settings",
                       "app.api.external.td.get_settings", "app.services.resource_reservation_service.get_settings"):
            self.patch(target, return_value=self.settings)

    def reservation(self):
        with Session(self.engine) as db:
            return db.get(ResourceReservationRequest, 1)

    def act(self, action, **body):
        return self.client.post(f"/api/admin/resource/reservation-requests/1/{action}", json=body)

    def test_message_reaches_the_server_with_readable_korean_headers(self):
        result = mail_service.send_mail("tester01@example.test", "[TSlurm Insight]  승인\n안내", "본문입니다.\n")
        self.assertTrue(result.ok and not result.skipped, result)
        subject, to, body = text_of(self.smtp.messages[0])
        self.assertEqual((subject, to, body.strip()), ("[TSlurm Insight] 승인 안내", "tester01@example.test", "본문입니다."))
        self.assertIn("insight@example.test", message_from_string(self.smtp.messages[0])["From"])

    def test_disabled_missing_or_unsafe_recipient_sends_nothing(self):
        for recipient in (None, "", "  ", "not-an-address", "a@b", "a@example.test\nBcc: other@example.test",
                          "a@example.test, b@example.test"):
            with self.subTest(recipient=recipient):
                self.assertTrue(mail_service.send_mail(recipient, "제목", "본문").skipped)
        self.use(MAIL_ENABLED=False)
        self.assertTrue(mail_service.send_mail("tester01@example.test", "제목", "본문").skipped)
        self.assertEqual(self.smtp.messages, [])
        self.assertFalse(Settings(_env_file=None).mail_enabled)

    def test_incomplete_settings_and_unreachable_server_fail_without_raising(self):
        for overrides in ({"SMTP_HOST": ""}, {"MAIL_FROM": ""}, {"MAIL_FROM": "no-address"}):
            with self.subTest(overrides=overrides):
                self.use(MAIL_ENABLED=True, **overrides)
                result = mail_service.send_mail("tester01@example.test", "제목", "본문")
                self.assertFalse(result.ok or result.skipped)
        self.smtp.shutdown()
        self.smtp.server_close()
        self.use(MAIL_ENABLED=True)
        result = mail_service.send_mail("tester01@example.test", "제목", "본문")
        self.assertFalse(result.ok or result.skipped)
        self.assertIn("실패", mail_service.mail_result_sentence(result))

    def test_login_uses_starttls_and_never_reports_the_password(self):
        self.use(MAIL_ENABLED=True, SMTP_SECURITY="starttls", SMTP_USERNAME="mailer", SMTP_PASSWORD=SMTP_PASSWORD)
        self.assertNotIn(SMTP_PASSWORD, repr(self.settings))
        client = MagicMock()
        client.__enter__.return_value = client
        client.login.side_effect = mail_service.smtplib.SMTPAuthenticationError(535, b"auth failed")
        with patch("app.services.mail_service.smtplib.SMTP", return_value=client), \
             self.assertLogs("app.services.mail_service", "ERROR") as logs:
            result = mail_service.send_mail("tester01@example.test", "제목", "본문")
        client.starttls.assert_called_once()
        client.login.assert_called_once_with("mailer", SMTP_PASSWORD)
        client.send_message.assert_not_called()
        self.assertFalse(result.ok)
        self.assertNotIn(SMTP_PASSWORD, result.detail + "".join(logs.output))
        with patch("app.services.mail_service.smtplib.SMTP_SSL", return_value=client) as ssl_client:
            self.use(MAIL_ENABLED=True, SMTP_SECURITY="ssl", SMTP_PORT=465)
            mail_service.send_mail("tester01@example.test", "제목", "본문")
        self.assertEqual(ssl_client.call_args.args[:2], ("127.0.0.1", 465))

    def test_reservation_approval_mails_the_requester_once_slurm_has_the_reservation(self):
        response = self.act("approve")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("결과 메일을 발송했습니다", response.json()["message"])
        subject, to, body = text_of(self.smtp.messages[0])
        self.assertIn("승인", subject)
        self.assertEqual(to, "tester01@example.test")
        for expected in ("학습 예약", "td-1-tester01", "gpu_part", "2026-12-24 09:00 (KST)", "2026-12-24 18:00 (KST)"):
            self.assertIn(expected, body)
        self.assertEqual((self.reservation().status, self.reservation().notification_status), ("SLURM_RESERVED", "SENT"))
        listed = self.client.get("/api/admin/resource/reservation-requests").json()["items"][0]
        self.assertEqual((listed["notificationStatus"], listed["notificationError"]), ("SENT", None))

    def test_slurm_failure_sends_no_mail_until_a_retry_succeeds(self):
        self.slurm.return_value = SlurmReservationResult(success=False, error="partition down")
        self.assertFalse(self.act("approve").json()["success"])
        self.assertEqual(self.smtp.messages, [])
        self.assertIsNone(self.reservation().notification_status)
        self.assertEqual(self.act("resend-notification").status_code, 400)
        self.slurm.return_value = SlurmReservationResult(success=True)
        self.assertTrue(self.act("retry-slurm").json()["success"])
        self.assertEqual(len(self.smtp.messages), 1)

    def test_reservation_rejection_mails_the_reason(self):
        response = self.act("reject", rejectionReason="기간이 겹칩니다")
        self.assertEqual(response.status_code, 200, response.text)
        subject, _, body = text_of(self.smtp.messages[0])
        self.assertIn("반려", subject)
        self.assertIn("기간이 겹칩니다", body)
        self.assertEqual(self.reservation().notification_status, "SENT")

    def test_mail_failure_keeps_the_decision_and_can_be_resent(self):
        with patch("app.services.resource_reservation_service.send_mail",
                   return_value=MailResult(ok=False, detail="connection refused")):
            response = self.act("approve")
        self.assertTrue(response.json()["success"])
        self.assertIn("메일 발송에 실패", response.json()["message"])
        saved = self.reservation()
        self.assertEqual((saved.status, saved.notification_status, saved.notification_error),
                         ("SLURM_RESERVED", "FAILED", "connection refused"))
        resent = self.act("resend-notification")
        self.assertTrue(resent.json()["success"], resent.text)
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertEqual((self.reservation().notification_status, self.reservation().notification_error), ("SENT", None))
        self.slurm.assert_called_once()

    def test_disabled_mail_is_recorded_as_skipped_not_sent(self):
        self.use(MAIL_ENABLED=False)
        message = self.act("reject", rejectionReason="중복 신청").json()["message"]
        self.assertIn("보내지 않았습니다", message)
        self.assertNotIn("발송했습니다", message)
        self.assertEqual(self.reservation().notification_status, "SKIPPED")
        self.assertFalse(self.act("resend-notification").json()["success"])

    def test_resend_needs_login_a_finished_request_and_the_feature(self):
        self.assertEqual(self.act("resend-notification").status_code, 400)
        self.assertEqual(self.client.post("/api/admin/resource/reservation-requests/99/resend-notification").status_code, 404)
        del self.client.app.dependency_overrides[get_current_admin_user]
        self.assertEqual(self.act("resend-notification").status_code, 401)
        self.use(MAIL_ENABLED=True, resource_reservations_enabled=False)
        self.assertEqual(self.act("resend-notification").status_code, 403)
        self.assertEqual(self.smtp.messages, [])

    def test_signup_approval_mail_has_the_login_address_but_no_password(self):
        response = self.client.patch("/api/v1/users/1/approval", json={"status": "approved"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("결과 메일을 발송했습니다", response.json()["message"])
        subject, to, body = text_of(self.smtp.messages[0])
        self.assertIn("승인", subject)
        self.assertEqual(to, "waiting01@example.test")
        self.assertIn("waiting01", body)
        self.assertIn("https://desk.example.test/login", body)
        self.assertNotIn("seed-only-Password1!", body)
        self.assertNotIn("{SSHA}", body)

    def test_signup_approval_without_a_working_account_sends_no_mail(self):
        self.lsc.return_value = LscSyncResult(ok=False, detail="connection refused")
        message = self.client.patch("/api/v1/users/1/approval", json={"status": "approved"}).json()["message"]
        self.assertIn("승인 메일은 보내지 않았으니", message)
        self.assertEqual(self.smtp.messages, [])
        with Session(self.engine) as db:
            self.assertEqual(db.get(User, 1).approval_status, ApprovalStatus.APPROVED)

    def test_signup_rejection_mails_the_reason_then_deletes_the_request(self):
        response = self.client.patch("/api/v1/users/1/approval", json={
            "status": "rejected", "rejection_reason": "  소속 확인 불가  "})
        self.assertEqual(response.status_code, 200, response.text)
        subject, to, body = text_of(self.smtp.messages[0])
        self.assertIn("반려", subject)
        self.assertEqual(to, "waiting01@example.test")
        self.assertIn("반려 사유: 소속 확인 불가\n", body)
        with Session(self.engine) as db:
            self.assertIsNone(db.get(User, 1))
        self.assertEqual(self.client.patch("/api/v1/users/1/approval", json={"status": "rejected"}).status_code, 404)

    def test_signup_without_an_email_is_processed_and_says_no_mail_went_out(self):
        for user_id, body in ((2, {"status": "approved"}),):
            message = self.client.patch(f"/api/v1/users/{user_id}/approval", json=body).json()["message"]
            self.assertIn("보내지 않았습니다", message)
        self.assertEqual(self.smtp.messages, [])


    def signup(self, **changes):
        return self.client.post("/api/v1/auth/register", json={
            "username": "newuser01", "password": SIGNUP_PASSWORD, "surname": "신", "given_name": "규",
            "email": "newuser01@example.test", "phone": "010-5555-6666", **changes})

    def test_signup_is_acknowledged_by_mail_without_the_password_or_phone(self):
        self.assertEqual(self.signup().status_code, 201)
        subject, to, body = text_of(self.smtp.messages[0])
        self.assertIn("가입 신청이 접수", subject)
        self.assertEqual(to, "newuser01@example.test")
        self.assertIn("newuser01", body)
        self.assertIn("승인 후", body)
        for hidden in (SIGNUP_PASSWORD, "{SSHA}", "010-5555-6666"):
            self.assertNotIn(hidden, body)
        # 이미 있는 아이디로 온 신청은 거절되고 메일도 가지 않는다.
        self.assertEqual(self.signup().status_code, 409)
        self.assertEqual(len(self.smtp.messages), 1)

    def test_signup_is_accepted_even_when_the_mail_server_is_down(self):
        self.use(MAIL_ENABLED=True, SMTP_PORT=1)
        with self.assertLogs("app.services.mail_service", "ERROR"):
            self.assertEqual(self.signup().status_code, 201)
        self.use(MAIL_ENABLED=False)
        self.assertEqual(self.signup(username="newuser02").status_code, 201)
        self.assertEqual(self.smtp.messages, [])

    def test_reservation_request_is_acknowledged_once_on_both_paths(self):
        for url, headers, ticket in ((PORTAL_URL, {"X-API-Key": PORTAL_KEY}, "AX-7"),
                                     (DESK_URL, {"X-TD-API-KEY": DESK_KEY}, "DESK-2027-AAAAAA")):
            with self.subTest(url=url):
                self.smtp.messages.clear()
                body = reservation_body(externalTicketId=ticket, sourceSystem="TD")
                created = self.client.post(url, headers=headers, json=body)
                self.assertEqual((created.status_code, created.json()["status"]), (200, "PENDING_APPROVAL"), created.text)
                subject, to, text = text_of(self.smtp.messages[0])
                self.assertIn("자원 예약 신청이 접수", subject)
                self.assertEqual(to, "tester02@example.test")
                for shown in ("tester02", "추론 예약", "CPU 32코어, GPU 2장, 메모리 64GB", "2027-01-05 09:00", "2027-01-05 13:00", "확정된 것은 아닙니다"):
                    self.assertIn(shown, text)
                # 같은 요청을 다시 보내면 새로 접수되지 않으므로 메일도 다시 가지 않는다.
                self.assertTrue(self.client.post(url, headers=headers, json=body).json()["duplicated"])
                self.assertEqual(len(self.smtp.messages), 1)
                with Session(self.engine) as db:
                    row = db.get(ResourceReservationRequest, int(created.json()["requestId"]))
                    # 접수 메일은 결과 메일의 발송 기록을 건드리지 않는다.
                    self.assertEqual((row.notification_status, row.notification_error), (None, None))

    def test_reservation_request_with_errors_or_no_mail_server_gets_no_acknowledgement(self):
        headers = {"X-API-Key": PORTAL_KEY}
        broken = self.client.post(PORTAL_URL, headers=headers, json=reservation_body(partitionLabel="unknown"))
        self.assertEqual(broken.json()["status"], "VALIDATION_FAILED")
        self.assertEqual(self.client.post(PORTAL_URL, headers=headers,
                                          json=reservation_body(notificationEmail="")).status_code, 400)
        self.assertEqual(self.smtp.messages, [])
        self.use(MAIL_ENABLED=True, SMTP_PORT=1)
        with self.assertLogs("app.services.mail_service", "ERROR"):
            accepted = self.client.post(PORTAL_URL, headers=headers, json=reservation_body(externalTicketId="AX-8"))
        self.assertEqual((accepted.status_code, accepted.json()["status"]), (200, "PENDING_APPROVAL"))


if __name__ == "__main__":
    unittest.main()

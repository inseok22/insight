"""Per-integration external API: key authentication, isolation between integrations, status queries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.external import td, v1
from app.core.config import Settings
from app.db.session import get_admin_db
from app.models.resource_reservation import ResourceReservationRequest

PORTAL_KEY = "test-only-portal-key-0123456789"
DESK_KEY = "test-only-desk-key-0123456789ab"
URL = "/api/external/v1/resource-reservation-requests"


def body(**changes):
    return {"externalTicketId": "AX-1", "requesterUsername": "user2", "notificationEmail": "user2@example.test",
            "title": "학습 예약", "partitionLabel": "GPU", "requestedCpuCores": "16", "requestedGpuCount": "1",
            "requestedMemoryGb": "30G", "requestedDiskGb": "100G",
            "schedule": {"year": "2027", "month": "1", "day": "5", "hour": "9", "minute": "0", "durationText": "2h"},
            **changes}


class ExternalApiTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'external.sqlite'}",
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        ResourceReservationRequest.__table__.create(self.engine)
        self.use(EXTERNAL_API_KEYS=f"axportal={PORTAL_KEY}, desk={DESK_KEY}")

        def database():
            with Session(self.engine) as db:
                yield db

        app = FastAPI()
        app.include_router(v1.router, prefix="/api")
        app.include_router(td.router, prefix="/api")
        app.dependency_overrides[get_admin_db] = database
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.portal = {"X-API-Key": PORTAL_KEY}
        self.desk = {"Authorization": f"Bearer {DESK_KEY}"}

    def use(self, **overrides):
        self.settings = Settings(_env_file=None, monitoring_scope="insight", **overrides)
        for target in ("app.api.external.v1.get_settings", "app.api.external.td.get_settings",
                       "app.dependencies.features.get_settings", "app.services.resource_reservation_service.get_settings"):
            patcher = patch(target, return_value=self.settings)
            patcher.start()
            self.addCleanup(patcher.stop)

    def edit(self, request_id, **values):
        with Session(self.engine) as db:
            row = db.get(ResourceReservationRequest, int(request_id))
            for name, value in values.items():
                setattr(row, name, value)
            db.commit()

    def test_submit_then_read_own_request(self):
        created = self.client.post(URL, headers=self.portal, json=body())
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual((created.json()["accepted"], created.json()["status"]), (True, "PENDING_APPROVAL"))
        request_id = created.json()["requestId"]
        read = self.client.get(f"{URL}/{request_id}", headers=self.portal)
        self.assertEqual(read.status_code, 200, read.text)
        data = read.json()
        self.assertEqual((data["externalTicketId"], data["status"], data["requesterUsername"], data["partitionType"]),
                         ("AX-1", "PENDING_APPROVAL", "user2", "GPU"))
        self.assertEqual(data["startAt"], "2027-01-05T09:00:00+09:00")
        self.assertEqual((data["slurmReservationName"], data["rejectionReason"]), (None, None))
        again = self.client.post(URL, headers=self.portal, json=body())
        self.assertEqual((again.json()["requestId"], again.json()["duplicated"]), (request_id, True))

    def test_source_comes_from_the_key_not_from_the_body_or_headers(self):
        created = self.client.post(URL, headers={**self.portal, "X-Source": "desk"}, json=body(sourceSystem="desk"))
        with Session(self.engine) as db:
            self.assertEqual(db.get(ResourceReservationRequest, int(created.json()["requestId"])).source_system, "axportal")

    def test_integrations_cannot_see_or_collide_with_each_other(self):
        mine = self.client.post(URL, headers=self.portal, json=body(idempotencyKey="k-1")).json()["requestId"]
        theirs = self.client.post(URL, headers=self.desk, json=body(idempotencyKey="k-1"))
        self.assertEqual(theirs.status_code, 200, theirs.text)
        self.assertNotEqual(theirs.json()["requestId"], mine)
        self.assertNotIn("duplicated", theirs.json())
        self.assertEqual(self.client.get(f"{URL}/{mine}", headers=self.desk).status_code, 404)
        self.assertEqual(self.client.get(f"{URL}/{mine}", headers=self.portal).status_code, 200)
        listed = self.client.get(URL, headers=self.desk).json()
        self.assertEqual((listed["total"], [item["requestId"] for item in listed["items"]]),
                         (1, [theirs.json()["requestId"]]))
        # 기존 Desk 경로로 들어온 요청도 새 연동처에는 보이지 않는다.
        self.use(EXTERNAL_API_KEYS=f"axportal={PORTAL_KEY}", TD_API_KEY="test-only-legacy-td-key")
        legacy = self.client.post("/api/external/td/resource-reservation-requests",
                                  headers={"X-TD-API-KEY": "test-only-legacy-td-key"},
                                  json=body(sourceSystem="TD", externalTicketId="T-9"))
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertEqual(self.client.get(f"{URL}/{legacy.json()['requestId']}", headers=self.portal).status_code, 404)
        self.assertEqual(self.client.get(URL, headers=self.portal).json()["total"], 1)

    def test_result_fields_follow_the_decision_and_hide_internal_ones(self):
        request_id = self.client.post(URL, headers=self.portal, json=body()).json()["requestId"]
        self.edit(request_id, status="SLURM_APPLY_FAILED", slurm_reservation_name="ax-1", approved_by="operator",
                  admin_memo="내부 메모", slurm_error="slurmrestd 500 internal", slurm_payload_json={"name": "ax-1"})
        failed = self.client.get(f"{URL}/{request_id}", headers=self.portal)
        self.assertIsNone(failed.json()["slurmReservationName"])
        for hidden in ("내부 메모", "operator", "slurmrestd", "adminMemo", "slurmError", "notificationError"):
            self.assertNotIn(hidden, failed.text)
        # 결과를 받을 주소와 메일 발송 결과는 알려 주되, SMTP 오류 원문은 내보내지 않는다.
        self.assertEqual((failed.json()["notificationEmail"], failed.json()["notificationStatus"]),
                         ("user2@example.test", None))
        self.edit(request_id, notification_status="FAILED", notification_error="smtp 535 auth failed")
        mailed = self.client.get(f"{URL}/{request_id}", headers=self.portal)
        self.assertEqual(mailed.json()["notificationStatus"], "FAILED")
        self.assertNotIn("535", mailed.text)
        self.assertIsNone(mailed.json()["slurmFailureMessage"])
        # slurmrestd 가 돌려준 errors[].error 문구만 신청자에게 보여 줄 수 있게 내보낸다. 응답의 나머지는 숨긴다.
        self.edit(request_id, slurm_response_json={"errors": [{"error": "Requested nodes are busy", "error_number": 2017,
                                                               "source": "slurmctld internal"}]})
        busy = self.client.get(f"{URL}/{request_id}", headers=self.portal)
        self.assertEqual(busy.json()["slurmFailureMessage"], "Requested nodes are busy")
        self.assertNotIn("slurmctld internal", busy.text)
        self.edit(request_id, status="SLURM_RESERVED")
        reserved = self.client.get(f"{URL}/{request_id}", headers=self.portal).json()
        self.assertEqual((reserved["slurmReservationName"], reserved["slurmFailureMessage"]), ("ax-1", None))
        self.edit(request_id, status="REJECTED", rejection_reason="기간이 겹칩니다")
        rejected = self.client.get(f"{URL}/{request_id}", headers=self.portal).json()
        self.assertEqual((rejected["rejectionReason"], rejected["slurmReservationName"]), ("기간이 겹칩니다", None))

    def test_list_filters_and_pages(self):
        ids = [self.client.post(URL, headers=self.portal, json=body(externalTicketId=f"AX-{n}")).json()["requestId"]
               for n in range(1, 4)]
        self.edit(ids[0], status="REJECTED")
        everything = self.client.get(URL, headers=self.portal).json()
        self.assertEqual((everything["total"], [item["requestId"] for item in everything["items"]]), (3, ids[::-1]))
        one = self.client.get(URL, headers=self.portal, params={"externalTicketId": "AX-2"}).json()
        self.assertEqual([item["requestId"] for item in one["items"]], [ids[1]])
        rejected = self.client.get(URL, headers=self.portal, params={"status": "REJECTED"}).json()
        self.assertEqual([item["requestId"] for item in rejected["items"]], [ids[0]])
        page = self.client.get(URL, headers=self.portal, params={"limit": 1, "offset": 1}).json()
        self.assertEqual((page["total"], page["limit"], page["offset"], [i["requestId"] for i in page["items"]]),
                         (3, 1, 1, [ids[1]]))
        for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"status": "DONE"}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(URL, headers=self.portal, params=params).status_code, 422)

    def test_authentication_is_required_on_every_route(self):
        routes = (("post", URL), ("get", URL), ("get", f"{URL}/1"))
        for method, path in routes:
            for headers, expected in (({}, 401), ({"X-API-Key": "wrong"}, 403), ({"X-API-Key": PORTAL_KEY[:-1]}, 403),
                                      ({"Authorization": f"Basic {PORTAL_KEY}"}, 401)):
                with self.subTest(method=method, path=path, headers=list(headers), expected=expected):
                    response = getattr(self.client, method)(path, headers=headers)
                    self.assertEqual(response.status_code, expected)
                    self.assertNotIn(PORTAL_KEY, response.text)
        # 키를 하나도 설정하지 않으면 어떤 값으로도 통과하지 못하고, 기존 Desk 키도 이 경로에서는 쓰이지 않는다.
        self.use(EXTERNAL_API_KEYS="", TD_API_KEY="test-only-legacy-td-key")
        for token in ("", "test-only-legacy-td-key", PORTAL_KEY):
            self.assertIn(self.client.get(URL, headers={"X-API-Key": token}).status_code, (401, 403))
        self.use(EXTERNAL_API_KEYS=f"axportal={PORTAL_KEY}", resource_reservations_enabled=False)
        self.assertEqual(self.client.get(URL, headers=self.portal).status_code, 403)

    def test_notification_email_is_required_and_checked(self):
        for value in (None, "", "   ", "user2", "user2@localhost", "a@b.co, c@d.co", "a@b.co\nBcc: x@y.co", 7):
            with self.subTest(value=value):
                payload = body(externalTicketId="AX-MAIL")
                if value is None:
                    del payload["notificationEmail"]
                else:
                    payload["notificationEmail"] = value
                response = self.client.post(URL, headers=self.portal, json=payload)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn("notificationEmail", response.json()["detail"])
        self.assertEqual(self.client.get(URL, headers=self.portal).json()["total"], 0)
        saved = self.client.post(URL, headers=self.portal, json=body(notificationEmail=" user2@example.test "))
        self.assertEqual(saved.status_code, 200, saved.text)
        item = self.client.get(f"{URL}/{saved.json()['requestId']}", headers=self.portal).json()
        self.assertEqual(item["notificationEmail"], "user2@example.test")
        self.assertEqual(self.client.get(URL, headers=self.portal, params={"status": "CANCELLED"}).json()["total"], 0)

    def test_desk_path_keeps_accepting_but_flags_a_bad_address(self):
        self.use(EXTERNAL_API_KEYS=f"axportal={PORTAL_KEY}", TD_API_KEY="test-only-legacy-td-key")
        response = self.client.post("/api/external/td/resource-reservation-requests",
                                    headers={"X-TD-API-KEY": "test-only-legacy-td-key"},
                                    json=body(sourceSystem="TD", externalTicketId="T-10", notificationEmail="user2"))
        self.assertEqual((response.status_code, response.json()["validationStatus"]), (200, "ERROR"), response.text)
        with Session(self.engine) as db:
            row = db.get(ResourceReservationRequest, int(response.json()["requestId"]))
            self.assertEqual(row.status, "VALIDATION_FAILED")
            self.assertIn("notificationEmail 형식이 올바르지 않습니다.", row.validation_messages_json)

    def test_bad_bodies_are_rejected_without_creating_requests(self):
        for content in (b"{not json", b"[1, 2]", b'"text"'):
            with self.subTest(content=content):
                response = self.client.post(URL, headers={**self.portal, "Content-Type": "application/json"},
                                            content=content)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(URL, headers=self.portal).json()["total"], 0)
        self.assertEqual(self.client.get(f"{URL}/not-a-number", headers=self.portal).status_code, 422)

    def test_key_setting_is_validated_at_startup_without_echoing_keys(self):
        self.assertEqual(Settings(_env_file=None).external_api_clients, {})
        self.assertEqual(self.settings.external_api_clients, {PORTAL_KEY: "axportal", DESK_KEY: "desk"})
        self.assertNotIn(PORTAL_KEY, repr(self.settings))
        short = "short-secret-value"
        for value in (PORTAL_KEY, f"=={PORTAL_KEY}", f"bad name={PORTAL_KEY}", f"axportal={short}",
                      f"a={PORTAL_KEY},a={DESK_KEY}", f"a={PORTAL_KEY},b={PORTAL_KEY}", f"a={PORTAL_KEY} with space"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as raised:
                    Settings(_env_file=None, EXTERNAL_API_KEYS=value)
                for secret in (PORTAL_KEY, DESK_KEY, short):
                    self.assertNotIn(secret, str(raised.exception))


if __name__ == "__main__":
    unittest.main()

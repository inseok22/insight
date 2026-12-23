"""Portal API v1.2: signup requests, the approved-account check on reservations, and resource status."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.external import td, v1, v1_signup
from app.api.v1.endpoints import users as admin_users
from app.core.config import Settings
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import get_current_admin_user
from app.models.resource_reservation import ResourceReservationRequest
from app.models.signup_request import ExternalSignupRequest
from app.models.user import User
from app.services import slurm_resource_service, user_service
from app.services.lsc_sync import LscSyncResult
from app.services.mail_service import MailResult
from app.services.slurm_service import SlurmCallResult, SlurmReservationQueryResult, SlurmReservationResult

PORTAL_KEY = "test-only-portal-key-0123456789"
OTHER_KEY = "test-only-other-key-0123456789a"
DESK_KEY = "test-only-desk-webhook-key-0123"
SIGNUPS = "/api/external/v1/signup-requests"
RESERVATION_REQUESTS = "/api/external/v1/resource-reservation-requests"
PASSWORD = "test-only-Password1!"


def signup_body(**changes):
    return {"externalUserId": "AX-USER-1", "username": "user3", "password": PASSWORD, "surname": "홍",
            "givenName": "길동", "email": "user3@example.test", "phone": "010-1234-5678", "affiliation": "AX연구소",
            **changes}


def reservation_body(**changes):
    return {"externalTicketId": "AX-1", "requesterUsername": "user3", "notificationEmail": "user3@example.test",
            "title": "학습 예약", "partitionLabel": "axlab_H200_8", "requestedCpuCores": 16, "requestedGpuCount": 1,
            "requestedMemoryGb": 30,
            "schedule": {"year": 2027, "month": 1, "day": 5, "hour": 9, "minute": 0, "durationText": "2h"}, **changes}


class PortalApiTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(directory.name) / 'portal.sqlite'}",
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        for model in (User, ExternalSignupRequest, ResourceReservationRequest):
            model.__table__.create(self.engine)
        self.use()

        def database():
            with Session(self.engine) as db:
                yield db

        app = FastAPI()
        for router in (v1.router, v1_signup.router, td.router):
            app.include_router(router, prefix="/api")
        app.include_router(admin_users.router, prefix="/api/v1")
        app.dependency_overrides[get_admin_db] = database
        app.dependency_overrides[get_user_db] = database
        app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(username="operator")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.portal = {"X-API-Key": PORTAL_KEY}
        self.other = {"X-API-Key": OTHER_KEY}
        self.mails = []
        for target in ("app.api.external.v1_signup.send_mail", "app.api.external.v1.send_mail",
                       "app.api.external.td.send_mail"):
            patcher = patch(target, side_effect=lambda to, subject, body: self.mails.append((to, subject)))
            patcher.start()
            self.addCleanup(patcher.stop)

    def use(self, **overrides):
        values = dict(monitoring_scope="insight", signup_enabled=True, TD_API_KEY=DESK_KEY,
                      EXTERNAL_API_KEYS=f"axportal={PORTAL_KEY}, other={OTHER_KEY}",
                      SLURM_RESERVATION_PARTITION="axlab_H200_8")
        values.update(overrides)
        self.settings = Settings(_env_file=None, **values)
        for target in ("app.api.external.v1.get_settings", "app.api.external.td.get_settings",
                       "app.dependencies.features.get_settings",
                       "app.services.resource_reservation_service.get_settings",
                       "app.services.slurm_resource_service.get_settings"):
            patcher = patch(target, return_value=self.settings)
            patcher.start()
            self.addCleanup(patcher.stop)

    def signup(self, headers=None, **changes):
        return self.client.post(SIGNUPS, headers=headers or self.portal, json=signup_body(**changes))

    def account(self, username="user3"):
        with Session(self.engine) as db:
            return db.scalar(select(User).where(User.username == username))

    def approve(self, username="user3"):
        with Session(self.engine) as db:
            user_service.approve_user(db, user_id=self.account(username).id, reviewed_by="operator")

    # ---- signup ---------------------------------------------------------------------------------------

    def test_signup_is_stored_as_a_pending_desk_account_and_can_be_read_back(self):
        created = self.signup(idempotencyKey="signup-1")
        self.assertEqual(created.status_code, 200, created.text)
        data = created.json()
        self.assertEqual((data["accepted"], data["status"], data["message"]),
                         (True, "PENDING", "가입 신청이 접수되었습니다."))
        self.assertNotIn("duplicated", data)
        account = self.account()
        self.assertEqual((account.approval_status.value, account.full_name, account.phone),
                         ("pending", "홍길동", "010-1234-5678"))
        # The password is stored hashed and never comes back.
        self.assertNotIn(PASSWORD, account.password_hash)
        self.assertEqual(self.mails, [("user3@example.test", self.mails[0][1])])
        self.assertIn("접수", self.mails[0][1])

        read = self.client.get(f"{SIGNUPS}/{data['signupRequestId']}", headers=self.portal)
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json(), {
            "signupRequestId": data["signupRequestId"], "externalUserId": "AX-USER-1", "username": "user3",
            "status": "PENDING", "surname": "홍", "givenName": "길동", "email": "user3@example.test",
            "phone": "010-1234-5678", "affiliation": "AX연구소", "rejectionReason": None, "deletionReason": None,
            "reviewedAt": None, "createdAt": read.json()["createdAt"], "updatedAt": read.json()["updatedAt"]})
        for text in (created.text, read.text):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn("password", text.lower())

        # Sending the same key again returns the same request and creates nothing.
        again = self.signup(idempotencyKey="signup-1")
        self.assertEqual((again.json()["signupRequestId"], again.json()["duplicated"]), (data["signupRequestId"], True))
        self.assertEqual(len(self.mails), 1)
        with Session(self.engine) as db:
            self.assertEqual(len(db.scalars(select(User)).all()), 1)

    def test_bad_signup_is_refused_with_a_fixed_message_and_nothing_is_stored(self):
        cases = (dict(username="User3"), dict(username="1user"), dict(username="ab"), dict(username="user-3"),
                 dict(password="short"), dict(password=12345678), dict(surname=""), dict(givenName=None),
                 dict(email="not-an-email"), dict(phone="01012345678"), dict(affiliation="가" * 101),
                 dict(externalUserId="x" * 101), dict(idempotencyKey=["k"]))
        for changes in cases:
            with self.subTest(changes=changes):
                response = self.signup(**changes)
                self.assertEqual((response.status_code, response.json()["detail"]), (400, v1_signup.INVALID_SIGNUP))
                self.assertNotIn(PASSWORD, response.text)
        self.assertEqual(self.client.post(SIGNUPS, headers=self.portal, json=["x"]).status_code, 400)
        self.assertEqual(self.client.post(SIGNUPS, headers=self.portal, content=b"{").status_code, 400)
        self.assertIsNone(self.account())
        self.assertEqual(self.mails, [])

    def test_taken_or_deleted_username_is_a_conflict(self):
        self.assertEqual(self.signup().status_code, 200)
        taken = self.signup(externalUserId="AX-USER-2")
        self.assertEqual((taken.status_code, taken.json()["detail"]), (409, "이미 존재하는 사용자 아이디입니다."))
        self.approve()
        with Session(self.engine) as db:
            user_service.delete_user(db, user_id=self.account().id, deleted_by="operator", reason="퇴사")
        deleted = self.signup(externalUserId="AX-USER-3")
        self.assertEqual((deleted.status_code, deleted.json()["detail"]),
                         (409, "삭제된 계정의 아이디는 다시 사용할 수 없습니다."))
        with Session(self.engine) as db:
            self.assertEqual(len(db.scalars(select(ExternalSignupRequest)).all()), 1)

    def test_status_follows_the_admin_decision(self):
        request_id = self.signup().json()["signupRequestId"]

        def read():
            return self.client.get(f"{SIGNUPS}/{request_id}", headers=self.portal).json()

        self.approve()
        approved = read()
        self.assertEqual((approved["status"], approved["rejectionReason"], approved["deletionReason"]),
                         ("APPROVED", None, None))
        self.assertIsNotNone(approved["reviewedAt"])
        self.assertNotIn("operator", str(approved))
        with Session(self.engine) as db:
            user_service.delete_user(db, user_id=self.account().id, deleted_by="operator", reason="퇴사")
        deleted = read()
        self.assertEqual((deleted["status"], deleted["deletionReason"], deleted["phone"]), ("DELETED", "퇴사", None))

    def test_rejected_signup_stays_readable_and_the_username_can_be_requested_again(self):
        first = self.signup().json()["signupRequestId"]
        with Session(self.engine) as db:
            user_service.reject_user(db, user_id=self.account().id, reason="소속 확인 불가")
        self.assertIsNone(self.account())
        rejected = self.client.get(f"{SIGNUPS}/{first}", headers=self.portal).json()
        # The applicant's phone number is not kept once the request is rejected.
        self.assertEqual((rejected["status"], rejected["rejectionReason"], rejected["givenName"], rejected["phone"]),
                         ("REJECTED", "소속 확인 불가", "길동", None))
        self.assertIsNotNone(rejected["reviewedAt"])

        second = self.signup(givenName="철수")
        self.assertEqual((second.status_code, second.json()["status"]), (200, "PENDING"))
        self.assertNotEqual(second.json()["signupRequestId"], first)
        # The new account does not revive the old request, even if the database reuses the row id.
        still = self.client.get(f"{SIGNUPS}/{first}", headers=self.portal).json()
        self.assertEqual((still["status"], still["givenName"]), ("REJECTED", "길동"))

    def test_each_integration_sees_only_its_own_signups_and_can_filter_them(self):
        mine = [self.signup(username=f"user{i}", externalUserId=f"AX-{i}").json()["signupRequestId"] for i in (1, 2, 3)]
        theirs = self.signup(self.other, username="other1").json()["signupRequestId"]
        self.approve("user2")
        self.assertEqual(self.client.get(f"{SIGNUPS}/{theirs}", headers=self.portal).status_code, 404)
        self.assertEqual(self.client.get(f"{SIGNUPS}/999", headers=self.portal).status_code, 404)

        def listed(**params):
            data = self.client.get(SIGNUPS, headers=self.portal, params=params).json()
            return data["total"], [item["signupRequestId"] for item in data["items"]]

        self.assertEqual(listed(), (3, mine[::-1]))
        self.assertEqual(listed(status="APPROVED"), (1, [mine[1]]))
        self.assertEqual(listed(status="PENDING", limit=1, offset=1), (2, [mine[0]]))
        self.assertEqual(listed(username="user3"), (1, [mine[2]]))
        self.assertEqual(listed(externalUserId="AX-1"), (1, [mine[0]]))
        self.assertEqual(self.client.get(SIGNUPS, headers=self.portal, params={"status": "bogus"}).status_code, 422)

    def test_signup_api_needs_a_key_and_the_signup_feature(self):
        self.assertEqual(self.client.post(SIGNUPS, json=signup_body()).status_code, 401)
        self.assertEqual(self.signup({"X-API-Key": "wrong-key-wrong-key-wrong-key-00"}).status_code, 403)
        # The Desk webhook key is not a portal key.
        self.assertEqual(self.signup({"X-API-Key": DESK_KEY}).status_code, 403)
        self.use(signup_enabled=False)
        self.assertEqual(self.signup().status_code, 403)
        self.assertEqual(self.client.get(SIGNUPS, headers=self.portal).status_code, 403)
        self.assertIsNone(self.account())

    def test_admin_user_list_shows_which_accounts_came_through_the_portal(self):
        self.signup()
        with Session(self.engine) as db:
            db.add(User(username="deskuser", password_hash="{SSHA}test-only", surname="데", given_name="스크",
                        full_name="데스크", email="deskuser@example.test"))
            db.commit()
        rows = {row["username"]: row for row in self.client.get("/api/v1/users").json()}
        self.assertEqual((rows["user3"]["signup_source"], rows["user3"]["external_user_id"]), ("axportal", "AX-USER-1"))
        self.assertEqual((rows["deskuser"]["signup_source"], rows["deskuser"]["external_user_id"]), (None, None))
        detail = self.client.get(f"/api/v1/users/{rows['user3']['id']}").json()
        self.assertEqual((detail["signup_source"], detail["external_user_id"]), ("axportal", "AX-USER-1"))
        # Still shown after approval, when the account moves to the user management list.
        self.approve()
        approved = self.client.get("/api/v1/users", params={"approval_status": "approved"}).json()
        self.assertEqual([(row["username"], row["signup_source"]) for row in approved], [("user3", "axportal")])

    # ---- reservations need an approved account ----------------------------------------------------------

    def test_portal_reservation_is_accepted_only_for_an_approved_account(self):
        def reserve(ticket):
            data = self.client.post(RESERVATION_REQUESTS, headers=self.portal,
                                    json=reservation_body(externalTicketId=ticket)).json()
            detail = self.client.get(f"{RESERVATION_REQUESTS}/{data['requestId']}", headers=self.portal).json()
            return data["status"], detail["validationMessages"]

        self.assertEqual(reserve("AX-1"), ("VALIDATION_FAILED", [v1.UNAPPROVED_ACCOUNT]))
        self.signup()
        self.assertEqual(reserve("AX-2"), ("VALIDATION_FAILED", [v1.UNAPPROVED_ACCOUNT]))
        self.approve()
        self.assertEqual(reserve("AX-3"), ("PENDING_APPROVAL", []))
        with Session(self.engine) as db:
            user_service.delete_user(db, user_id=self.account().id, deleted_by="operator", reason="퇴사")
        self.assertEqual(reserve("AX-4"), ("VALIDATION_FAILED", [v1.UNAPPROVED_ACCOUNT]))

    def test_admin_lists_show_where_a_reservation_came_from_and_its_gpu_count(self):
        from app.services import resource_reservation_service as reservations

        self.signup()
        self.approve()
        self.client.post(RESERVATION_REQUESTS, headers=self.portal, json=reservation_body())
        self.client.post("/api/external/td/resource-reservation-requests", headers={"X-TD-API-KEY": DESK_KEY},
                         json=reservation_body(externalTicketId="OOD-2027-BBBBBB", sourceSystem="OOD"))
        with Session(self.engine) as db:
            listed = reservations.list_resource_reservation_requests(db).items
            self.assertEqual(sorted(item.sourceSystem for item in listed), ["OOD", "axportal"])
            row = db.scalar(select(ResourceReservationRequest).where(
                ResourceReservationRequest.source_system == "axportal"))
            row.slurm_reservation_name = "AX-1"
            db.commit()
            by_name = reservations._index_reserved_requests(db)
            now = reservations.now_kst()
            mine = reservations._build_slurm_reservation_item({"name": "AX-1", "tres": "cpu=16"}, by_name, now, 0)
            manual = reservations._build_slurm_reservation_item(
                {"name": "manual", "tres": "cpu=8,gres/gpu:h200=2"}, by_name, now, 1)
            plain = reservations._build_slurm_reservation_item({"name": "plain", "tres": "cpu=8"}, by_name, now, 2)
        # Insight requests show what was asked for; other reservations show what Slurm holds.
        self.assertEqual((mine.gpuCount, manual.gpuCount, plain.gpuCount), (1, 2, 0))

    def test_account_check_is_only_for_the_portal_path_with_signup_enabled(self):
        # The Desk webhook keeps working for accounts that were never registered through Insight.
        desk = self.client.post("/api/external/td/resource-reservation-requests", headers={"X-TD-API-KEY": DESK_KEY},
                                json=reservation_body(externalTicketId="OOD-2027-AAAAAA"))
        self.assertEqual((desk.status_code, desk.json()["status"]), (200, "PENDING_APPROVAL"), desk.text)
        # A delivery without signup has no account list to check against.
        self.use(signup_enabled=False)
        portal = self.client.post(RESERVATION_REQUESTS, headers=self.portal, json=reservation_body())
        self.assertEqual(portal.json()["status"], "PENDING_APPROVAL")

    # ---- resource status --------------------------------------------------------------------------------

    def resources(self, nodes, partitions, failures=None):
        results = {"nodes": SlurmCallResult(success=True, data={"nodes": nodes}),
                   "partitions": SlurmCallResult(success=True, data={"partitions": partitions}), **(failures or {})}
        with patch.object(slurm_resource_service, "list_slurm_nodes", return_value=results["nodes"]), \
             patch.object(slurm_resource_service, "list_slurm_partitions", return_value=results["partitions"]):
            return self.client.get("/api/external/v1/resources", headers=self.portal)

    def test_resources_are_summed_per_partition_from_the_nodes(self):
        nodes = [
            {"name": "gpu02", "state": ["DOWN", "DRAIN"], "partitions": ["axlab_H200_8"], "cpus": 128, "alloc_cpus": 0,
             "real_memory": 2048000, "alloc_memory": 0, "gres": "gpu:h200:8(S:0-1)", "gres_used": "gpu:h200:0(IDX:N/A)"},
            {"name": "gpu01", "state": ["MIXED"], "partitions": ["axlab_H200_8"], "cpus": 128, "alloc_cpus": 20,
             "real_memory": {"set": True, "infinite": False, "number": 2048000}, "alloc_memory": 30720,
             "gres": "gpu:h200:8(S:0-1)", "gres_used": "gpu:h200:1(IDX:0)"},
            {"name": "cpu01", "state": "IDLE", "partitions": ["normal", "debug"], "cpus": 64, "alloc_cpus": 0,
             "real_memory": 512000, "alloc_memory": 0, "gres": "", "gres_used": ""},
        ]
        partitions = [{"name": "axlab_H200_8", "partition": {"state": ["UP"]}},
                      {"name": "normal", "partition": {"state": ["DOWN"]}}]
        response = self.resources(nodes, partitions)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual([node["name"] for node in data["nodes"]], ["cpu01", "gpu01", "gpu02"])
        gpu01 = data["nodes"][1]
        self.assertEqual(gpu01, {
            "name": "gpu01", "partitions": ["axlab_H200_8"], "states": ["MIXED"],
            "cpus": {"total": 128, "allocated": 20, "idle": 108},
            "memoryGb": {"total": 2000, "allocated": 30, "idle": 1970},
            "gpus": {"total": 8, "allocated": 1, "idle": 7}, "gpuType": "h200"})
        # A node that cannot take jobs contributes nothing to idle.
        self.assertEqual((data["nodes"][2]["cpus"], data["nodes"][2]["gpus"]),
                         ({"total": 128, "allocated": 0, "idle": 0}, {"total": 8, "allocated": 0, "idle": 0}))
        self.assertEqual(data["nodes"][0]["gpuType"], None)
        by_name = {partition["name"]: partition for partition in data["partitions"]}
        self.assertEqual(list(by_name), ["axlab_H200_8", "debug", "normal"])
        self.assertEqual(by_name["axlab_H200_8"], {
            "name": "axlab_H200_8", "reservable": True, "state": "UP", "nodeCount": 2,
            "cpus": {"total": 256, "allocated": 20, "idle": 108},
            "memoryGb": {"total": 4000, "allocated": 30, "idle": 1970},
            "gpus": {"total": 16, "allocated": 1, "idle": 7}})
        self.assertEqual((by_name["normal"]["reservable"], by_name["normal"]["state"], by_name["debug"]["state"]),
                         (False, "DOWN", "UNKNOWN"))

    def test_slurm_failure_is_a_502_without_the_raw_error(self):
        broken = SlurmCallResult(success=False, error="Slurm API returned HTTP 500: token=secret-internal-detail")
        for failures in ({"nodes": broken}, {"partitions": broken}):
            with self.subTest(failures=list(failures)), self.assertLogs("app.api.external.v1", "WARNING"):
                response = self.resources([], [], failures)
                self.assertEqual(response.status_code, 502)
                self.assertNotIn("secret-internal-detail", response.text)
        with patch.object(slurm_resource_service, "list_slurm_reservations",
                          return_value=SlurmReservationQueryResult(success=False, reservations=[], error="down")), \
             self.assertLogs("app.api.external.v1", "WARNING"):
            self.assertEqual(self.client.get("/api/external/v1/reservations", headers=self.portal).status_code, 502)

    def test_reservation_slots_hide_who_holds_the_others(self):
        now = datetime.now(timezone.utc)

        def epoch(hours):
            return int((now + timedelta(hours=hours)).timestamp())

        with Session(self.engine) as db:
            db.add(ResourceReservationRequest(id=7, source_system="axportal", external_ticket_id="AX-7",
                                              slurm_reservation_name="AX-7", status="SLURM_RESERVED",
                                              validation_status="OK"))
            db.add(ResourceReservationRequest(id=8, source_system="OOD", external_ticket_id="OOD-8",
                                              slurm_reservation_name="DESK-8", status="SLURM_RESERVED",
                                              validation_status="OK"))
            db.commit()
        raw = [
            {"name": "AX-7", "partition": "axlab_H200_8", "node_list": "gpu01", "tres": "cpu=16,gres/gpu=1",
             "start_time": {"set": True, "number": epoch(24)}, "end_time": {"set": True, "number": epoch(48)}},
            {"name": "DESK-8", "partition": "axlab_H200_8", "node_list": "gpu01", "tres": "cpu=20",
             "start_time": epoch(-1), "end_time": epoch(5)},
            {"name": "maint", "partition": "axlab_H200_8", "node_list": "", "tres": "",
             "start_time": epoch(72), "end_time": epoch(80)},
            {"name": "ended", "partition": "axlab_H200_8", "start_time": epoch(-10), "end_time": epoch(-2)},
        ]
        with patch.object(slurm_resource_service, "list_slurm_reservations",
                          return_value=SlurmReservationQueryResult(success=True, reservations=raw)):
            mine = self.client.get("/api/external/v1/reservations", headers=self.portal)
            theirs = self.client.get("/api/external/v1/reservations", headers=self.other)
        self.assertEqual(mine.status_code, 200, mine.text)
        items = mine.json()["items"]
        self.assertEqual([(item["state"], item["cpus"], item["gpus"], item["mine"], item["requestId"],
                           item["reservationName"], item["nodeList"]) for item in items],
                         [("RUNNING", 20, 0, False, None, None, "gpu01"),
                          ("UPCOMING", 16, 1, True, "7", "AX-7", "gpu01"),
                          ("UPCOMING", None, None, False, None, None, None)])
        for hidden in ("DESK-8", "maint", "ended"):
            self.assertNotIn(hidden, mine.text)
        self.assertNotIn("AX-7", theirs.text)
        self.assertEqual([item["mine"] for item in theirs.json()["items"]], [False, False, False])

    def test_resource_status_needs_a_key_and_the_reservation_feature(self):
        self.assertEqual(self.client.get("/api/external/v1/resources").status_code, 401)
        self.use(resource_reservations_enabled=False)
        for path in ("resources", "reservations"):
            self.assertEqual(self.client.get(f"/api/external/v1/{path}", headers=self.portal).status_code, 403)

    # ---- approval through the API -------------------------------------------------------------------------

    def allow_approval(self, names="axportal"):
        self.use(EXTERNAL_API_APPROVERS=names)

    def decide_signup(self, signup_id, action="approve", headers=None, sync=LscSyncResult(ok=True, detail="ok"), **kw):
        with patch("app.api.external.v1_signup.run_lsc_sync", return_value=sync) as lsc:
            response = self.client.post(f"{SIGNUPS}/{signup_id}/{action}", headers=headers or self.portal, **kw)
        return response, lsc

    def approved_account_reservation(self, **changes):
        self.signup()
        self.approve()
        return self.client.post(RESERVATION_REQUESTS, headers=self.portal,
                                json=reservation_body(**changes)).json()["requestId"]

    def decide_reservation(self, request_id, action="approve", headers=None,
                           slurm=SlurmReservationResult(success=True, response_json={}), **kw):
        with patch("app.services.resource_reservation_service.create_or_update_slurm_reservation",
                   return_value=slurm) as call, \
             patch("app.services.resource_reservation_service.send_mail",
                   return_value=MailResult(ok=True, detail="sent")):
            response = self.client.post(f"{RESERVATION_REQUESTS}/{request_id}/{action}",
                                        headers=headers or self.portal, **kw)
        return response, call

    def test_approval_is_closed_until_the_site_names_the_integration(self):
        signup_id = self.signup().json()["signupRequestId"]
        refused, lsc = self.decide_signup(signup_id)
        self.assertEqual((refused.status_code, refused.json()["detail"]), (403, "이 연동처에는 승인 권한이 없습니다."))
        self.assertEqual(self.decide_signup(signup_id, "reject", json={"rejectionReason": "x"})[0].status_code, 403)
        lsc.assert_not_called()
        self.assertEqual(self.account().approval_status.value, "pending")

        self.approve()
        request_id = self.client.post(RESERVATION_REQUESTS, headers=self.portal, json=reservation_body()).json()["requestId"]
        for action, body in (("approve", None), ("reject", {"rejectionReason": "x"})):
            refused, slurm = self.decide_reservation(request_id, action, json=body)
            self.assertEqual(refused.status_code, 403, refused.text)
            slurm.assert_not_called()
        # Naming one integration does not open it for the others, and a key is still needed.
        self.allow_approval()
        self.assertEqual(self.decide_reservation(request_id, headers=self.other)[0].status_code, 403)
        self.assertEqual(self.client.post(f"{RESERVATION_REQUESTS}/{request_id}/approve").status_code, 401)
        with self.assertRaises(ValueError):
            Settings(_env_file=None, EXTERNAL_API_APPROVERS="ax portal")

    def test_portal_approves_its_own_signup_like_the_admin_screen_does(self):
        self.allow_approval("axportal, other")
        signup_id = self.signup().json()["signupRequestId"]
        self.mails.clear()
        # Another integration cannot touch it even with approval rights.
        self.assertEqual(self.decide_signup(signup_id, headers=self.other)[0].status_code, 404)

        approved, lsc = self.decide_signup(signup_id)
        self.assertEqual(approved.status_code, 200, approved.text)
        data = approved.json()
        self.assertEqual((data["status"], data["accountSync"], data["username"]), ("APPROVED", "DONE", "user3"))
        self.assertTrue(data["reviewedAt"])
        self.assertNotIn("password", approved.text.lower())
        lsc.assert_called_once()
        account = self.account()
        self.assertEqual((account.approval_status.value, account.reviewed_by), ("approved", "api:axportal"))
        self.assertIsNotNone(account.uid_number)
        self.assertEqual([to for to, _ in self.mails], ["user3@example.test"])
        self.assertEqual(self.client.get(f"{SIGNUPS}/{signup_id}", headers=self.portal).json()["status"], "APPROVED")

        again, lsc = self.decide_signup(signup_id)
        self.assertEqual((again.status_code, again.json()["detail"]), (409, "이미 처리된 신청입니다."))
        self.assertEqual(self.decide_signup(signup_id, "reject", json={"rejectionReason": "늦음"})[0].status_code, 409)
        lsc.assert_not_called()
        self.assertEqual(self.decide_signup(9999)[0].status_code, 404)

    def test_signup_approval_reports_a_failed_account_sync_without_the_raw_error(self):
        self.allow_approval()
        signup_id = self.signup().json()["signupRequestId"]
        self.mails.clear()
        failed, _ = self.decide_signup(signup_id, sync=LscSyncResult(ok=False, detail="ssh: connect to 10.0.0.9 refused"))
        data = failed.json()
        self.assertEqual((failed.status_code, data["status"], data["accountSync"]), (200, "APPROVED", "FAILED"))
        self.assertNotIn("10.0.0.9", failed.text)
        # The account cannot log in yet, so the approval mail is held back as on the admin screen.
        self.assertEqual(self.mails, [])

        self.signup(username="user4", externalUserId="AX-USER-2", email="user4@example.test")
        other_id = self.client.get(SIGNUPS, headers=self.portal, params={"username": "user4"}).json()["items"][0]["signupRequestId"]
        skipped, _ = self.decide_signup(other_id, sync=LscSyncResult(ok=True, detail="off", skipped=True))
        self.assertEqual(skipped.json()["accountSync"], "SKIPPED")

    def test_portal_rejects_its_own_signup_with_a_reason(self):
        self.allow_approval()
        signup_id = self.signup().json()["signupRequestId"]
        self.mails.clear()
        for body in ({}, {"rejectionReason": "  "}, {"rejectionReason": "가" * 256}, ["no"]):
            bad, _ = self.decide_signup(signup_id, "reject", json=body)
            self.assertEqual(bad.status_code, 400, bad.text)
        self.assertIsNotNone(self.account())

        rejected, lsc = self.decide_signup(signup_id, "reject", json={"rejectionReason": " 소속 확인 불가 "})
        data = rejected.json()
        self.assertEqual((rejected.status_code, data["status"], data["rejectionReason"], data["accountSync"]),
                         (200, "REJECTED", "소속 확인 불가", None))
        self.assertIsNone(data["phone"])
        lsc.assert_not_called()
        self.assertIsNone(self.account())
        self.assertEqual([to for to, _ in self.mails], ["user3@example.test"])
        self.assertEqual(self.decide_signup(signup_id)[0].status_code, 409)
        # The username is free again, as after a rejection on the admin screen.
        self.assertEqual(self.signup(externalUserId="AX-USER-9").status_code, 200)

    def test_portal_approves_its_own_reservation_and_slurm_decides_the_outcome(self):
        self.allow_approval("axportal,other")
        request_id = self.approved_account_reservation()
        self.assertEqual(self.decide_reservation(request_id, headers=self.other)[0].status_code, 404)

        approved, slurm = self.decide_reservation(request_id)
        self.assertEqual(approved.status_code, 200, approved.text)
        data = approved.json()
        self.assertEqual((data["status"], data["slurmReservationName"]), ("SLURM_RESERVED", "AX-1"))
        self.assertTrue(data["approvedAt"])
        slurm.assert_called_once()
        with Session(self.engine) as db:
            self.assertEqual(db.get(ResourceReservationRequest, int(request_id)).approved_by, "api:axportal")
        again, slurm = self.decide_reservation(request_id)
        self.assertEqual(again.status_code, 409, again.text)
        slurm.assert_not_called()

        # Slurm refusing the reservation is an outcome the portal reads, not an HTTP error.
        second = self.client.post(RESERVATION_REQUESTS, headers=self.portal,
                                  json=reservation_body(externalTicketId="AX-2")).json()["requestId"]
        refused, _ = self.decide_reservation(second, slurm=SlurmReservationResult(
            success=False, response_json={"errors": [{"error": "Requested nodes are busy"}]}, error="HTTP 500 raw"))
        data = refused.json()
        self.assertEqual((refused.status_code, data["status"], data["slurmFailureMessage"], data["slurmReservationName"]),
                         (200, "SLURM_APPLY_FAILED", "Requested nodes are busy", None))
        self.assertNotIn("HTTP 500 raw", refused.text)

    def test_portal_cannot_approve_what_it_did_not_submit_or_what_failed_validation(self):
        self.allow_approval()
        desk = self.client.post("/api/external/td/resource-reservation-requests", headers={"X-TD-API-KEY": DESK_KEY},
                                json=reservation_body(externalTicketId="OOD-2027-AAAAAA")).json()["requestId"]
        for action, body in (("approve", None), ("reject", {"rejectionReason": "x"})):
            hidden, slurm = self.decide_reservation(desk, action, json=body)
            self.assertEqual(hidden.status_code, 404, hidden.text)
            slurm.assert_not_called()
        # No approved account yet, so this one is stored as a validation failure.
        invalid = self.client.post(RESERVATION_REQUESTS, headers=self.portal, json=reservation_body()).json()
        self.assertEqual(invalid["status"], "VALIDATION_FAILED")
        blocked, slurm = self.decide_reservation(invalid["requestId"])
        self.assertEqual(blocked.status_code, 409, blocked.text)
        slurm.assert_not_called()

    def test_portal_rejects_its_own_reservation_with_a_reason(self):
        self.allow_approval()
        request_id = self.approved_account_reservation()
        self.assertEqual(self.decide_reservation(request_id, "reject", json={})[0].status_code, 400)
        rejected, slurm = self.decide_reservation(request_id, "reject", json={"rejectionReason": "장비 점검 기간"})
        data = rejected.json()
        self.assertEqual((rejected.status_code, data["status"], data["rejectionReason"]),
                         (200, "REJECTED", "장비 점검 기간"))
        slurm.assert_not_called()
        with Session(self.engine) as db:
            self.assertEqual(db.get(ResourceReservationRequest, int(request_id)).rejected_by, "api:axportal")
        self.assertEqual(self.decide_reservation(request_id)[0].status_code, 409)
        # The approval paths follow the same feature switches as the rest of the integration API.
        self.use(resource_reservations_enabled=False, EXTERNAL_API_APPROVERS="axportal")
        self.assertEqual(self.decide_reservation(request_id)[0].status_code, 403)
        self.use(signup_enabled=False, EXTERNAL_API_APPROVERS="axportal")
        self.assertEqual(self.decide_signup(1)[0].status_code, 403)


if __name__ == "__main__":
    unittest.main()

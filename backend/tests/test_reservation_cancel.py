"""Cancelling a created reservation: ended now (or deleted if not started), never touching real Slurm."""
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

    def cancel(self, request_id=1, *, jobs=(), end_result=OK, delete_result=OK, still_listed=True, **body):
        """Run one cancel call against a scripted Slurm and return (response, calls made)."""
        calls = SimpleNamespace(order=[], mails=[])

        def end_now(name):
            calls.order.append(("end", name))
            return end_result

        def delete(name):
            calls.order.append(("delete", name))
            return delete_result

        def mail(to, subject, mail_body):
            calls.mails.append((to, subject, mail_body))
            return MailResult(ok=True, detail="sent")

        listed = [{"name": f"DESK-{request_id}"}] if still_listed else []
        with ExitStack() as stack:
            for name, replacement in (
                ("list_active_slurm_jobs_in_reservation",
                 lambda _name: jobs if isinstance(jobs, SlurmJobListResult)
                 else SlurmJobListResult(success=True, job_ids=list(jobs))),
                ("end_slurm_reservation_now", end_now), ("delete_slurm_reservation", delete),
                ("list_slurm_reservations",
                 lambda: SlurmReservationQueryResult(success=True, reservations=listed)),
                ("send_mail", mail),
            ):
                stack.enter_context(patch.object(service, name, side_effect=replacement))
            response = self.client.post(f"/api/admin/resource/reservation-requests/{request_id}/cancel",
                                        json={"cancellationReason": "장비 점검", **body})
        return response, calls

    def stored(self, request_id=1):
        with Session(self.engine) as db:
            return db.get(ResourceReservationRequest, request_id)

    def test_running_reservation_is_ended_now_and_the_requester_is_told_why(self):
        response, calls = self.cancel()
        data = response.json()
        self.assertEqual((response.status_code, data["success"], data["status"]), (200, True, "CANCELLED"))
        # Ending it is enough: the reservation is not deleted on top of that.
        self.assertEqual(calls.order, [("end", "DESK-1")])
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

    def test_reservation_that_has_not_started_is_deleted_when_ending_it_is_refused(self):
        refused = SlurmCallResult(success=False, error="Reservation end time is before its start time")
        response, calls = self.cancel(end_result=refused)
        self.assertEqual(response.json()["status"], "CANCELLED")
        self.assertEqual(calls.order, [("end", "DESK-1"), ("delete", "DESK-1")])

    def test_running_jobs_need_an_explicit_confirmation_before_anything_is_touched(self):
        response, calls = self.cancel(jobs=(11, 12))
        data = response.json()
        self.assertEqual((data["success"], data["status"], data["activeJobCount"]), (False, "SLURM_RESERVED", 2))
        self.assertEqual((calls.order, calls.mails), ([], []))
        self.assertEqual(self.stored().status, "SLURM_RESERVED")

    def test_confirmed_cancel_leaves_ending_the_jobs_to_slurm(self):
        response, calls = self.cancel(jobs=(11, 12), terminateJobs=True)
        data = response.json()
        self.assertEqual((data["success"], data["status"], data["activeJobCount"]), (True, "CANCELLED", 2))
        self.assertEqual(calls.order, [("end", "DESK-1")])
        self.assertEqual(self.stored().cancelled_job_count, 2)
        self.assertIn("작업 2개가 함께 종료", calls.mails[0][2])

    def test_slurm_failures_leave_the_request_reserved_so_it_can_be_tried_again(self):
        cases = (
            dict(jobs=SlurmJobListResult(success=False, job_ids=[], error="jobs down")),
            dict(end_result=BUSY, delete_result=BUSY),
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
        response, calls = self.cancel(end_result=BUSY, delete_result=BUSY, still_listed=False)
        self.assertEqual(response.json()["status"], "CANCELLED")
        self.assertEqual(len(calls.order), 2)

    def test_only_a_live_created_reservation_with_a_reason_can_be_cancelled(self):
        for request_id, body, code in ((2, {}, 400), (3, {}, 400), (99, {}, 404),
                                       (1, {"cancellationReason": "   "}, 400)):
            with self.subTest(request_id=request_id, body=body):
                response, calls = self.cancel(request_id, **body)
                self.assertEqual(response.status_code, code)
                self.assertEqual((calls.order, calls.mails), ([], []))
        self.assertEqual(self.client.post("/api/admin/resource/reservation-requests/1/cancel", json={}).status_code, 422)

    def test_cancel_needs_login_and_the_feature(self):
        del self.app.dependency_overrides[get_current_admin_user]
        self.assertEqual(self.cancel()[0].status_code, 401)
        self.login()
        self.settings = Settings(_env_file=None, monitoring_scope="insight", resource_reservations_enabled=False)
        with patch("app.dependencies.features.get_settings", return_value=self.settings):
            response, calls = self.cancel()
        self.assertEqual((response.status_code, calls.order), (403, []))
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
            sent.append((request.get_method(), request.full_url, request.get_header("X-slurm-user-token"),
                         json.loads(request.data) if request.data else None))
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
        self.assertEqual(sent, [("GET", "http://slurm.test:6820/slurm/v0.0.44/jobs/", "test-only-token", None)])

    def test_delete_calls_use_escaped_paths_and_report_errors_in_a_200_body(self):
        result, sent = self.call(slurm_service.delete_slurm_reservation, "a/b c", {"errors": []})
        self.assertTrue(result.success)
        self.assertEqual(sent[0][:2], ("DELETE", "http://slurm.test:6820/slurm/v0.0.44/reservation/a%2Fb%20c"))
        result, sent = self.call(slurm_service.cancel_slurm_job, 42, {"errors": [{"error": "Invalid job id"}]})
        self.assertFalse(result.success)
        self.assertIn("Invalid job id", result.error)
        self.assertEqual(sent[0][:2], ("DELETE", "http://slurm.test:6820/slurm/v0.0.44/job/42"))
        # Only the readable errors[].error text is kept, so it can be shown as is.
        refused = HTTPError("http://slurm.test", 500, "err", None,
                            io.BytesIO(b'{"errors":[{"error":"Reservation busy","error_number":2017}]}'))
        result, _ = self.call(slurm_service.delete_slurm_reservation, "DESK-1", refused)
        self.assertEqual((result.success, result.error), (False, "Reservation busy"))
        bare = HTTPError("http://slurm.test", 502, "err", None, io.BytesIO(b"gateway down"))
        result, _ = self.call(slurm_service.delete_slurm_reservation, "DESK-1", bare)
        self.assertIn("HTTP 502", result.error)
        self.assertNotIn("test-only-token", result.error)

    def test_ending_now_moves_the_end_time_through_the_reservations_endpoint(self):
        with patch.object(slurm_service.time, "time", return_value=1796660000.7):
            result, sent = self.call(slurm_service.end_slurm_reservation_now, "DESK-1", {"errors": []})
        self.assertTrue(result.success)
        self.assertEqual(sent[0][:2], ("POST", "http://slurm.test:6820/slurm/v0.0.44/reservations"))
        self.assertEqual(sent[0][3], {"reservations": [{"name": "DESK-1", "end_time": {"set": True, "number": 1796660000}}]})

    def test_create_is_wrapped_in_a_reservations_list_and_errors_in_a_200_body_fail_it(self):
        result, sent = self.call(slurm_service.create_or_update_slurm_reservation, {"name": "DESK-1"}, {"errors": []})
        self.assertTrue(result.success)
        self.assertEqual(sent[0][:2], ("POST", "http://slurm.test:6820/slurm/v0.0.44/reservations"))
        self.assertEqual(sent[0][3], {"reservations": [{"name": "DESK-1"}]})
        busy = {"errors": [{"error": "Requested nodes are busy"}, {"error": "Requested nodes are busy"}]}
        result, _ = self.call(slurm_service.create_or_update_slurm_reservation, {"name": "DESK-1"}, busy)
        self.assertEqual((result.success, result.error), (False, "Requested nodes are busy"))
        self.assertEqual(result.response_json, busy)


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

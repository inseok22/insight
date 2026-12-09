"""Insight delivery scope: menu set, URL-driven Network, signup/reservation switches."""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from app.api.router import api_router
from app.api.admin import resource
from app.api.external import td
from app.core.config import Settings
from app.core.product import product_config
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import get_current_active_admin, get_current_admin_user

SIGNUP_ROUTES = (("get", "/api/v1/users"), ("get", "/api/v1/users/1"),
                 ("patch", "/api/v1/users/1/approval"), ("post", "/api/v1/users"),
                 ("patch", "/api/v1/users/1"), ("put", "/api/v1/users/1/password"),
                 ("post", "/api/v1/auth/register"))
RESERVATION_ROUTES = (("get", "/api/admin/resource/reservations"),
                      ("get", "/api/admin/resource/reservation-requests"),
                      ("post", "/api/external/td/resource-reservation-requests"))


class InsightDeliveryTest(unittest.TestCase):
    def client_for(self, **overrides):
        self.settings = Settings(_env_file=None, monitoring_scope="insight", **overrides)
        for module in ("app.api.v1.endpoints.config", "app.dependencies.features",
                       "app.api.v1.endpoints.terminals"):
            patcher = patch(f"{module}.get_settings", return_value=self.settings)
            patcher.start()
            self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(api_router, prefix="/api/v1")
        app.include_router(resource.router, prefix="/api")
        app.include_router(td.router, prefix="/api")
        app.dependency_overrides[get_admin_db] = lambda: None
        app.dependency_overrides[get_user_db] = lambda: None
        self.app = app
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def test_menu_set_branding_and_home(self):
        client = self.client_for(terminal_enabled=True, resource_reservations_enabled=False,
                                 k8s_url="https://excluded.test/k8s", vllm_url="https://excluded.test/llm")
        data = client.get("/api/v1/config/product").json()
        self.assertEqual(data["features"], ["gpu", "server", "job", "power"])
        self.assertEqual((data["profile"], data["product_name"], data["home_path"]),
                         ("hpc", "TSlurm Insight", "/ops/server"))
        self.assertNotIn("excluded.test", str(data))

    def test_network_appears_only_when_its_url_is_configured(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                settings = Settings(_env_file=None, monitoring_scope="insight", snmp_url=value)
                self.assertNotIn("network", product_config(settings)["features"])
        client = self.client_for(snmp_url="/grafana/d/snmp/network?kiosk")
        self.assertIn("network", client.get("/api/v1/config/product").json()["features"])
        self.app.dependency_overrides[get_current_active_admin] = lambda: object()
        self.assertEqual(client.get("/api/v1/config/frontend").json()["dashboards"]["snmp_url"],
                         "/grafana/d/snmp/network?kiosk")

    def test_frontend_config_uses_single_dashboards_and_hides_excluded_urls(self):
        client = self.client_for(
            gpu_url="/grafana/d/gpu/gpu?orgId=1&kiosk", node_url="https://example.test/d/server",
            job_url="/grafana/d/job/job", power_url="/grafana/d/power/power",
            k8s_url="https://excluded.test/k8s", vllm_url="https://excluded.test/llm",
            terminal_enabled=True)
        self.assertEqual(client.get("/api/v1/config/frontend").status_code, 401)
        self.app.dependency_overrides[get_current_active_admin] = lambda: object()
        data = client.get("/api/v1/config/frontend").json()
        self.assertEqual(data["dashboard_layout"], "single-dashboard")
        self.assertEqual(data["dashboards"]["gpu_url"], "/grafana/d/gpu/gpu?orgId=1&kiosk")
        self.assertEqual(data["dashboards"]["node_url"], "https://example.test/d/server")
        self.assertEqual(data["dashboards"]["job_url"], "/grafana/d/job/job")
        self.assertEqual(data["dashboards"]["power_url"], "/grafana/d/power/power")
        for key in ("k8s_url", "vllm_url", "snmp_url", "overview_url"):
            self.assertIsNone(data["dashboards"][key])
        self.assertEqual(data["terminals"], [])
        self.assertEqual(client.get("/api/v1/terminals/targets").status_code, 403)
        with self.assertRaises(WebSocketDisconnect):
            with client.websocket_connect("/api/v1/ws/term/master?token=unused"):
                pass

    def test_signup_is_hidden_unless_enabled(self):
        client = self.client_for()
        self.assertNotIn("signup", client.get("/api/v1/config/product").json()["features"])
        for method, path in SIGNUP_ROUTES:
            with self.subTest(path=path, method=method):
                self.assertEqual(getattr(client, method)(path).status_code, 404)

    def test_signup_enabled_opens_registration_and_keeps_admin_authentication(self):
        client = self.client_for(signup_enabled=True)
        self.assertIn("signup", client.get("/api/v1/config/product").json()["features"])
        # 공개 신청은 가드를 통과해 본문 검증까지 도달하고, 승인 관리는 관리자 인증을 계속 요구한다.
        self.assertEqual(client.post("/api/v1/auth/register").status_code, 422)
        for method, path in SIGNUP_ROUTES[:-1]:
            with self.subTest(path=path, method=method):
                self.assertEqual(getattr(client, method)(path).status_code, 401)

    def test_approval_does_not_claim_a_sync_that_was_skipped(self):
        client = self.client_for(signup_enabled=True, LSC_SYNC_ENABLED=False)
        self.app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(username="admin")
        with patch("app.api.v1.endpoints.users.approve_user") as approve, \
             patch("app.services.lsc_sync.get_settings", return_value=self.settings), \
             patch("app.services.lsc_sync.subprocess.run") as ssh:
            response = client.patch("/api/v1/users/7/approval", json={"status": "approved"})
        self.assertEqual(response.status_code, 200)
        approve.assert_called_once()
        ssh.assert_not_called()
        self.assertIn("실행하지 않았습니다", response.json()["message"])
        self.assertNotIn("완료", response.json()["message"])

    def test_lsc_connection_check_never_runs_the_sync_command(self):
        from app.services import lsc_sync
        off = Settings(_env_file=None, monitoring_scope="insight", LSC_SYNC_ENABLED=False)
        on = Settings(_env_file=None, monitoring_scope="insight", LSC_SYNC_ENABLED=True, LSC_SSH_HOST="10.0.0.9",
                      LSC_SSH_PORT=22, LSC_SSH_KEY_PATH="/secrets/lsc_sync_key")
        with patch("app.services.lsc_sync.get_settings", return_value=off), \
             patch("app.services.lsc_sync.subprocess.run") as ssh:
            self.assertTrue(lsc_sync.check_lsc_connection().skipped)
            ssh.assert_not_called()
        for code, stderr, ok in ((0, "", True), (255, "Warning: Permanently added\nPermission denied (publickey).", False)):
            with self.subTest(code=code), patch("app.services.lsc_sync.get_settings", return_value=on), \
                 patch("app.services.lsc_sync.subprocess.run",
                       return_value=SimpleNamespace(returncode=code, stderr=stderr, stdout="")) as ssh:
                result = lsc_sync.check_lsc_connection()
            command = ssh.call_args.args[0]
            self.assertEqual(command[-2:], ["root@10.0.0.9", "true"])
            self.assertIn("/secrets/lsc_sync_key", command)
            self.assertNotIn(on.lsc_sync_command, command)
            self.assertEqual(result.ok, ok)
            self.assertIn("root@10.0.0.9:22", result.detail)
        self.assertIn("Permission denied", result.detail)
        self.assertNotIn("Warning", result.detail)

    def test_sync_failure_reports_the_exit_code_not_the_ssh_host_key_notice(self):
        from app.services import lsc_sync
        on = Settings(_env_file=None, monitoring_scope="insight", LSC_SYNC_ENABLED=True, LSC_SSH_HOST="10.0.0.9")
        notice = "Warning: Permanently added '[10.0.0.9]:22' (ED25519) to the list of known hosts."
        for stderr, stdout, expected in ((notice, "", "종료 코드 1 (원격 명령이 오류 문구 없이 실패)"),
                                         (notice + "\nlsc: connection refused", "", "종료 코드 1: lsc: connection refused"),
                                         (notice, "sync failed", "종료 코드 1: sync failed")):
            with self.subTest(stderr=stderr, stdout=stdout), \
                 patch("app.services.lsc_sync.get_settings", return_value=on), \
                 patch("app.services.lsc_sync.subprocess.run",
                       return_value=SimpleNamespace(returncode=1, stderr=stderr, stdout=stdout)):
                result = lsc_sync.run_lsc_sync()
            self.assertEqual((result.ok, result.detail), (False, expected))

    def test_signup_switch_does_not_open_other_deliveries(self):
        for scope in ("profile", "kac", "gpu_llm"):
            with self.subTest(scope=scope):
                settings = Settings(_env_file=None, monitoring_scope=scope, signup_enabled=True)
                self.assertNotIn("signup", product_config(settings)["features"])

    def test_reservation_switch_controls_menu_and_direct_api(self):
        client = self.client_for(resource_reservations_enabled=False)
        for method, path in RESERVATION_ROUTES:
            with self.subTest(enabled=False, path=path):
                self.assertEqual(getattr(client, method)(path).status_code, 403)
        client = self.client_for(resource_reservations_enabled=True)
        self.assertIn("resource_reservations", client.get("/api/v1/config/product").json()["features"])
        for method, path in RESERVATION_ROUTES:
            with self.subTest(enabled=True, path=path):
                self.assertNotIn(getattr(client, method)(path).status_code, (403, 404))

    def test_reservation_partition_comes_from_site_setting(self):
        from app.services import resource_reservation_service as service

        payload = {"sourceSystem": "TD", "externalTicketId": "T-1", "requesterUsername": "user2",
                   "notificationEmail": "user2@example.test", "title": "t", "partitionLabel": "GPU",
                   "requestedCpuCores": "20", "requestedMemoryGb": "30G",
                   "schedule": {"year": "2027", "month": "1", "day": "5", "hour": "9", "minute": "0",
                                "durationText": "2h"}}
        for configured, expected in (("axlab_H200_8", "axlab_H200_8"), ("axlab_H200_8*", "axlab_H200_8"),
                                     (None, "bridge_1")):
            with self.subTest(configured=configured):
                overrides = {} if configured is None else {"SLURM_RESERVATION_PARTITION": configured}
                settings = Settings(_env_file=None, monitoring_scope="insight", **overrides)
                with patch.object(service, "get_settings", return_value=settings):
                    request = service._build_request(payload)
                    self.assertEqual((request.status, request.slurm_partition),
                                     (service.STATUS_PENDING_APPROVAL, expected))
                    request.id = 7
                    slurm_payload = service.build_slurm_reservation_payload(request)
                    self.assertEqual(slurm_payload["partition"], expected)
                    # slurmrestd v0.0.44 takes users as a list; a bare string is dropped and the reservation refused.
                    self.assertEqual(slurm_payload["users"], ["user2"])
        # A request that failed with an older payload format is retried with a freshly built one.
        request.status = service.STATUS_SLURM_APPLY_FAILED
        request.slurm_reservation_name = "T-1"
        request.slurm_payload_json = {"name": "T-1", "users": "user2", "partition": "bridge_1"}
        sent = []
        with patch.object(service, "_get_request_or_raise", return_value=request), \
             patch.object(service, "create_or_update_slurm_reservation",
                          side_effect=lambda body: sent.append(body) or SimpleNamespace(
                              success=True, response_json={}, error=None)):
            result = service.retry_slurm_reservation_request(MagicMock(), request_id=7)
        self.assertTrue(result.success)
        self.assertEqual((sent[0]["name"], sent[0]["users"]), ("T-1", ["user2"]))
        # Desk tickets arrive as "OOD-..."; the reservation is named "DESK-..." while the ticket id is kept as sent.
        for ticket, stored, expected in (("OOD-2026-4E2081", None, "DESK-2026-4E2081"), ("AX-OOD-1", None, "AX-OOD-1"),
                                         ("OOD-2026-4E2081", "OOD-2026-4E2081", "OOD-2026-4E2081")):
            with self.subTest(ticket=ticket, stored=stored):
                request.external_ticket_id, request.slurm_reservation_name = ticket, stored
                self.assertEqual(service.build_slurm_reservation_payload(request)["name"], expected)
                self.assertEqual(request.external_ticket_id, ticket)
        for bad in ("", "a b", "p;rm", "../x", "*"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, monitoring_scope="insight", SLURM_RESERVATION_PARTITION=bad)

    def test_same_origin_paths_are_accepted_and_unsafe_ones_rejected(self):
        for field in ("gpu_url", "node_url"):
            Settings(_env_file=None, monitoring_scope="insight", **{field: "/grafana/d/abc/x?orgId=1&kiosk"})
            for value in ("//evil.test/d/x", "/grafana/d/a b", "/grafana\\d", "javascript:alert(1)",
                          "grafana/d/x", '[{"id":"a","name":"a","url":"/grafana/d/x"}]',
                          "https://user:private-password@example.test"):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValidationError) as error:
                        Settings(_env_file=None, monitoring_scope="insight", **{field: value})
                    self.assertNotIn("private-password", str(error.exception))


if __name__ == "__main__":
    unittest.main()

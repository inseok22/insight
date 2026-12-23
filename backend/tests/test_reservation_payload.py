"""What Insight sends to slurmrestd for an approved request, and which requests never get that far."""
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.services import resource_reservation_service as service


def request_body(**changes):
    body = {"sourceSystem": "OOD", "externalTicketId": "OOD-2026-791D56", "requesterUsername": "user1",
            "notificationEmail": "user1@example.test", "title": "학습", "partitionLabel": "axlab_H200_8",
            "requestedCpuCores": 20, "requestedGpuCount": 0, "requestedMemoryGb": "30G", "requestedDiskGb": "100G",
            "schedule": {"year": 2026, "month": 12, "day": 7, "hour": 23, "minute": 0, "durationText": "12h"}}
    body.update(changes)
    return body


class ReservationPayloadTest(unittest.TestCase):
    def setUp(self):
        settings = Settings(_env_file=None, monitoring_scope="insight", SLURM_RESERVATION_PARTITION="axlab_H200_8")
        patcher = patch.object(service, "get_settings", return_value=settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, **changes):
        request = service._build_request(request_body(**changes))
        request.id = 11
        return request

    def test_payload_matches_the_agreed_request(self):
        request = self.build()
        self.assertEqual((request.status, request.validation_messages_json), ("PENDING_APPROVAL", []))
        self.assertEqual(service.build_slurm_reservation_payload(request), {
            "name": "DESK-2026-791D56",
            "users": ["user1"],
            "partition": "axlab_H200_8",
            "start_time": {"set": True, "number": 1796652000},
            "end_time": {"set": True, "number": 1796695200},
            "node_count": 1,
            "tres": [{"type": "cpu", "count": 20}],
            "comment": "source=OOD; request_id=11; ticket_id=OOD-2026-791D56; requester=user1; tsd:mem=30G,disk=100G",
        })

    def test_gpus_are_added_by_card_and_zero_disk_is_left_out_of_the_comment(self):
        payload = service.build_slurm_reservation_payload(
            self.build(partitionLabel="GPU", requestedCpuCores="16", requestedGpuCount="1", requestedMemoryGb=30,
                       requestedDiskGb="0G"))
        self.assertEqual(payload["tres"], [{"type": "cpu", "count": 16}, {"type": "gres", "name": "gpu", "count": 1}])
        self.assertTrue(payload["comment"].endswith("; requester=user1; tsd:mem=30G"))
        self.assertNotIn("flags", payload)
        payload = service.build_slurm_reservation_payload(self.build(requestedDiskGb=None))
        self.assertTrue(payload["comment"].endswith("; tsd:mem=30G"))

    def test_missing_cpu_or_memory_is_refused_before_slurm(self):
        cases = ((dict(requestedCpuCores=0), "CPU 코어 수를 입력해야 합니다."),
                 (dict(requestedCpuCores=None), "CPU 코어 수를 입력해야 합니다."),
                 (dict(requestedMemoryGb="0G"), "메모리를 입력해야 합니다."),
                 (dict(requestedMemoryGb=""), "메모리를 입력해야 합니다."),
                 (dict(requestedGpuCount=-1), "GPU 수는 0 이상이어야 합니다."),
                 (dict(requestedMemoryGb="30T"), "requestedMemoryGb을 GB 단위 정수로 파싱할 수 없습니다."))
        for changes, message in cases:
            with self.subTest(changes=changes):
                request = self.build(**changes)
                self.assertEqual(request.status, "VALIDATION_FAILED")
                self.assertIn(message, request.validation_messages_json)
                with self.assertRaises(ValueError):
                    service.build_slurm_reservation_payload(request)

    def test_old_format_request_still_waiting_cannot_be_sent(self):
        # Accepted before CPU became required: approving it now stops before slurmrestd.
        request = self.build()
        request.requested_cpu_cores = None
        with self.assertRaisesRegex(ValueError, "CPU 코어 수를 입력해야 합니다."):
            service.build_slurm_reservation_payload(request)

    def test_partition_labels_and_the_site_partition_name_are_both_accepted(self):
        for label in ("GPU", "General", "BigMem", "axlab_H200_8", "AXLAB_H200_8"):
            with self.subTest(label=label):
                request = self.build(partitionLabel=label)
                self.assertEqual((request.status, request.slurm_partition), ("PENDING_APPROVAL", "axlab_H200_8"))
        unknown = self.build(partitionLabel="other_part")
        self.assertEqual(unknown.status, "VALIDATION_FAILED")
        self.assertIn("partitionLabel을 Slurm partition으로 매핑할 수 없습니다.", unknown.validation_messages_json)


if __name__ == "__main__":
    unittest.main()

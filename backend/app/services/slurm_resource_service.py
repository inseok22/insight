"""연동처에 보여 주는 자원 현황: slurmrestd 의 노드·파티션·예약 정보를 읽어 정리한다."""
import re

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.schemas.external_resources import (
    ExternalNodeResources,
    ExternalPartitionResources,
    ExternalReservationSlot,
    ExternalReservationSlotsResponse,
    ExternalResourcesResponse,
    ResourceAmount,
)
from app.services.resource_reservation_service import (
    _derive_reservation_status,
    _index_reserved_requests,
    _raw_text,
    _slurm_epoch_to_kst,
    _slurm_number,
)
from app.services.slurm_service import list_slurm_nodes, list_slurm_partitions, list_slurm_reservations
from app.utils.timezone import now_kst

# 이 상태가 하나라도 있는 노드는 지금 작업을 받을 수 없으므로 남은 자원을 0으로 본다.
UNAVAILABLE_NODE_STATES = frozenset({
    "DOWN", "DRAIN", "DRAINING", "DRAINED", "FAIL", "FAILING", "NOT_RESPONDING", "FUTURE", "POWERED_DOWN",
    "POWERING_DOWN", "INVALID", "INVALID_REG", "UNKNOWN",
})


def read_external_resources() -> ExternalResourcesResponse:
    """조회 실패 시 RuntimeError 를 던져 호출부(엔드포인트)가 502 로 바꾼다."""
    nodes_result = list_slurm_nodes()
    if not nodes_result.success:
        raise RuntimeError(nodes_result.error or "Slurm 노드 정보를 조회하지 못했습니다.")
    partitions_result = list_slurm_partitions()
    if not partitions_result.success:
        raise RuntimeError(partitions_result.error or "Slurm 파티션 정보를 조회하지 못했습니다.")

    raw_nodes = nodes_result.data.get("nodes", []) if isinstance(nodes_result.data, dict) else []
    nodes = [node for raw in raw_nodes if isinstance(raw, dict) and (node := _node(raw)) is not None]
    nodes.sort(key=lambda node: node.name)

    raw_partitions = partitions_result.data.get("partitions", []) if isinstance(partitions_result.data, dict) else []
    states = {name: _partition_state(raw) for raw in raw_partitions
              if isinstance(raw, dict) and (name := _raw_text(raw.get("name")))}
    names = sorted(set(states) | {name for node in nodes for name in node.partitions})
    reservable = get_settings().slurm_reservation_partition.lower()
    partitions = []
    for name in names:
        members = [node for node in nodes if name in node.partitions]
        partitions.append(ExternalPartitionResources(
            name=name, reservable=name.lower() == reservable, state=states.get(name, "UNKNOWN"),
            nodeCount=len(members),
            cpus=_sum(node.cpus for node in members),
            memoryGb=_sum(node.memoryGb for node in members),
            gpus=_sum(node.gpus for node in members)))
    return ExternalResourcesResponse(
        generatedAt=now_kst().isoformat(timespec="seconds"), partitions=partitions, nodes=nodes)


def read_external_reservation_slots(db: Session, *, source_system: str) -> ExternalReservationSlotsResponse:
    """지금 걸려 있거나 앞으로 시작할 Slurm 예약. 조회 실패 시 RuntimeError."""
    result = list_slurm_reservations()
    if not result.success:
        raise RuntimeError(result.error or "Slurm 예약 정보를 조회하지 못했습니다.")
    now = now_kst()
    by_name = _index_reserved_requests(db)
    slots: list[tuple[object, ExternalReservationSlot]] = []
    for raw in result.reservations:
        if not isinstance(raw, dict):
            continue
        name = _raw_text(raw.get("name")) or ""
        start, end = _slurm_epoch_to_kst(raw.get("start_time")), _slurm_epoch_to_kst(raw.get("end_time"))
        state = _derive_reservation_status(start, end, now, name)
        if state not in {"UPCOMING", "RUNNING"}:
            continue
        request = by_name.get(name)
        mine = request is not None and request.source_system == source_system
        tres = _raw_text(raw.get("tres")) or ""
        slots.append((start, ExternalReservationSlot(
            partition=_raw_text(raw.get("partition")) or "",
            nodeList=(_raw_text(raw.get("node_list")) or None),
            startAt=start.isoformat(timespec="seconds"),
            endAt=end.isoformat(timespec="seconds"),
            state=state,
            cpus=_tres_count(tres, "cpu"),
            gpus=_tres_count(tres, "gres/gpu") if tres else None,
            mine=mine,
            requestId=str(request.id) if mine else None,
            reservationName=name if mine else None)))
    slots.sort(key=lambda item: item[0])
    return ExternalReservationSlotsResponse(
        generatedAt=now.isoformat(timespec="seconds"), items=[slot for _start, slot in slots])


def _node(raw: dict) -> ExternalNodeResources | None:
    name = _raw_text(raw.get("name"))
    if not name:
        return None
    state = raw.get("state")
    states = [str(item) for item in state] if isinstance(state, list) else [str(state)] if state else []
    usable = not (set(states) & UNAVAILABLE_NODE_STATES)
    partitions = raw.get("partitions")
    gpu_total, gpu_type = _gres_gpus(_raw_text(raw.get("gres")))
    gpu_used, _ = _gres_gpus(_raw_text(raw.get("gres_used")))
    return ExternalNodeResources(
        name=name,
        partitions=[str(item) for item in partitions] if isinstance(partitions, list) else [],
        states=states,
        cpus=_amount(_slurm_number(raw.get("cpus")), _slurm_number(raw.get("alloc_cpus")), usable),
        # Slurm 은 메모리를 MB 로 준다.
        memoryGb=_amount(_mb_to_gb(raw.get("real_memory")), _mb_to_gb(raw.get("alloc_memory")), usable),
        gpus=_amount(gpu_total, gpu_used, usable),
        gpuType=gpu_type)


def _amount(total: int | None, allocated: int | None, usable: bool) -> ResourceAmount:
    total = max(total or 0, 0)
    allocated = min(max(allocated or 0, 0), total)
    return ResourceAmount(total=total, allocated=allocated, idle=total - allocated if usable else 0)


def _sum(amounts) -> ResourceAmount:
    amounts = list(amounts)
    return ResourceAmount(total=sum(a.total for a in amounts), allocated=sum(a.allocated for a in amounts),
                          idle=sum(a.idle for a in amounts))


def _mb_to_gb(value: object) -> int | None:
    number = _slurm_number(value)
    return None if number is None else number // 1024


def _gres_gpus(gres: str | None) -> tuple[int, str | None]:
    """"gpu:h200:8(S:0-1)", "gpu:8", "gpu:h200:2(IDX:0-1)" 같은 GRES 문자열에서 GPU 수와 종류를 읽는다."""
    total, kind = 0, None
    # 괄호 안(소켓·인덱스 목록)에도 쉼표가 있을 수 있어 먼저 떼어 낸다.
    for item in re.sub(r"\([^)]*\)", "", gres or "").split(","):
        parts = item.strip().split(":")
        if parts[0] != "gpu" or len(parts) < 2 or not parts[-1].isdigit():
            continue
        total += int(parts[-1])
        if len(parts) >= 3 and kind is None:
            kind = parts[1]
    return total, kind


def _tres_count(tres: str, name: str) -> int | None:
    """"cpu=20,gres/gpu=1" 에서 이름이 name 이거나 name: 으로 시작하는 항목의 합. TRES 가 없으면 None."""
    if not tres:
        return None
    total = 0
    for item in tres.split(","):
        key, _, value = item.strip().partition("=")
        if (key == name or key.startswith(name + ":")) and value.isdigit():
            total += int(value)
    return total


def _partition_state(raw: dict) -> str:
    partition = raw.get("partition")
    state = partition.get("state") if isinstance(partition, dict) else raw.get("state")
    if isinstance(state, list):
        return str(state[0]) if state else "UNKNOWN"
    return str(state) if state else "UNKNOWN"

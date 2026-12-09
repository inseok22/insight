from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.resource_reservation import ResourceReservationRequest
from app.schemas.resource_reservation import (
    ExternalReservationStatusListResponse,
    ExternalReservationStatusResponse,
    ReservationAuditLogResponse,
    ResourceReservationActionResponse,
    ResourceReservationRequestListResponse,
    ResourceReservationRequestResponse,
    SlurmReservationItem,
    SlurmReservationListResponse,
)
from app.services.mail_service import (
    MailResult, mail_result_sentence, reservation_approved_mail, reservation_cancelled_mail,
    reservation_received_mail, reservation_rejected_mail, send_mail, valid_mail_address,
)
from app.services.slurm_service import (
    create_or_update_slurm_reservation,
    delete_slurm_reservation,
    end_slurm_reservation_now,
    list_active_slurm_jobs_in_reservation,
    list_slurm_reservations,
    slurm_error_messages,
)
from app.utils.timezone import (
    KST,
    epoch_seconds_from_kst_business_datetime,
    now_kst,
    parse_td_schedule_as_kst,
    to_kst_iso_business,
    to_kst_iso_system,
)

STATUS_PENDING_APPROVAL = "PENDING_APPROVAL"
STATUS_VALIDATION_FAILED = "VALIDATION_FAILED"
STATUS_APPLYING_TO_SLURM = "APPLYING_TO_SLURM"
STATUS_SLURM_RESERVED = "SLURM_RESERVED"
STATUS_SLURM_APPLY_FAILED = "SLURM_APPLY_FAILED"
STATUS_REJECTED = "REJECTED"
STATUS_CANCELLED = "CANCELLED"
DESK_TICKET_PREFIX = "OOD-"
DESK_RESERVATION_PREFIX = "DESK-"
VALIDATION_OK = "OK"
NOTIFICATION_SENT = "SENT"
NOTIFICATION_FAILED = "FAILED"
NOTIFICATION_SKIPPED = "SKIPPED"
VALIDATION_ERROR = "ERROR"


@dataclass(frozen=True)
class ReservationCreateResult:
    request: ResourceReservationRequest
    duplicated: bool


def receive_resource_reservation_request(
    db: Session,
    payload: object,
    source_hint: str | None = None,
    extra_validation_messages: list[str] | None = None,
) -> ReservationCreateResult:
    """extra_validation_messages: 접수 경로가 본문 밖에서 확인한 검증 오류(예: 승인되지 않은 계정)."""
    payload = _with_source_hint(payload, source_hint)
    existing = _find_existing_request(db, payload)
    if existing:
        return ReservationCreateResult(request=existing, duplicated=True)

    request = _build_request(payload, extra_validation_messages)
    db.add(request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = _find_existing_request(db, payload)
        if existing:
            return ReservationCreateResult(request=existing, duplicated=True)
        raise
    db.refresh(request)
    return ReservationCreateResult(request=request, duplicated=False)


def count_open_reservation_requests(db: Session, username: str) -> int:
    """그 사용자의 요청 중 아직 정리되지 않은 것의 수: 승인 대기, 처리 중, 생성 실패, 끝나지 않은 예약."""
    now = datetime.now(timezone.utc)
    rows = db.execute(select(ResourceReservationRequest).where(
        ResourceReservationRequest.requester_username == username,
        ResourceReservationRequest.status.in_(
            [STATUS_PENDING_APPROVAL, STATUS_APPLYING_TO_SLURM, STATUS_SLURM_APPLY_FAILED, STATUS_SLURM_RESERVED]),
    )).scalars().all()
    count = 0
    for row in rows:
        end_at = row.end_at
        if end_at is not None and end_at.tzinfo is None:
            end_at = end_at.replace(tzinfo=KST)
        if row.status != STATUS_SLURM_RESERVED or end_at is None or end_at > now:
            count += 1
    return count


def reservation_received_notice(result: ReservationCreateResult) -> tuple[str, str, str] | None:
    """새로 접수된 요청의 접수 확인 메일 (받는 주소, 제목, 본문). 보낼 일이 없으면 None.

    중복 접수와 검증 오류가 있는 요청에는 보내지 않는다. 접수 메일의 발송 결과는 notification_status 에
    남기지 않는다. 그 값은 승인·반려·취소 결과 메일의 것이다.
    """
    request = result.request
    if result.duplicated or request.status != STATUS_PENDING_APPROVAL or not request.notification_email:
        return None
    parts = [f"CPU {request.requested_cpu_cores}코어" if request.requested_cpu_cores else None,
             f"GPU {request.requested_gpu_count}장" if request.requested_gpu_count else None,
             f"메모리 {request.requested_memory_gb}GB" if request.requested_memory_gb else None,
             f"디스크 {request.requested_disk_gb}GB" if request.requested_disk_gb else None]
    resource = ", ".join(part for part in parts if part) or None
    subject, body = reservation_received_mail(
        title=request.title or "", username=request.requester_username or "", resource=resource,
        start_at=_mail_time(request.start_at), end_at=_mail_time(request.end_at))
    return request.notification_email, subject, body


def _with_source_hint(payload: object, source_hint: str | None) -> object:
    """본문에 sourceSystem이 없으면 X-Source 헤더 값으로 채운다."""
    if isinstance(payload, dict) and source_hint and not payload.get("sourceSystem"):
        merged = dict(payload)
        merged["sourceSystem"] = source_hint
        return merged
    return payload


def get_external_reservation_status(db: Session, *, source_system: str, request_id: int) -> ExternalReservationStatusResponse:
    """연동처 자신이 접수한 요청만 돌려준다. 다른 연동처의 요청은 없는 것과 같게 취급한다."""
    request = db.get(ResourceReservationRequest, request_id)
    if request is None or request.source_system != source_system:
        raise LookupError("예약 요청을 찾을 수 없습니다.")
    return _to_external_status(request)


def list_external_reservation_statuses(
    db: Session, *, source_system: str, external_ticket_id: str | None, status: str | None, limit: int, offset: int,
) -> ExternalReservationStatusListResponse:
    conditions = [ResourceReservationRequest.source_system == source_system]
    if external_ticket_id:
        conditions.append(ResourceReservationRequest.external_ticket_id == external_ticket_id)
    if status:
        conditions.append(ResourceReservationRequest.status == status)
    total = db.scalar(select(func.count()).select_from(ResourceReservationRequest).where(*conditions)) or 0
    rows = db.execute(
        select(ResourceReservationRequest).where(*conditions)
        .order_by(ResourceReservationRequest.id.desc()).limit(limit).offset(offset)
    ).scalars().all()
    return ExternalReservationStatusListResponse(
        total=total, limit=limit, offset=offset, items=[_to_external_status(row) for row in rows])


def _to_external_status(request: ResourceReservationRequest) -> ExternalReservationStatusResponse:
    reserved = request.status == STATUS_SLURM_RESERVED
    return ExternalReservationStatusResponse(
        requestId=str(request.id),
        externalTicketId=request.external_ticket_id,
        status=request.status,
        validationStatus=request.validation_status,
        validationMessages=_as_string_list(request.validation_messages_json),
        title=request.title,
        requesterUsername=request.requester_username,
        notificationEmail=request.notification_email,
        # 결과 메일 발송 결과(SENT/FAILED/SKIPPED). 아직 보낼 일이 없었으면 null. SMTP 오류 원문은 담지 않는다.
        notificationStatus=request.notification_status,
        partitionType=request.partition_type,
        slurmPartition=request.slurm_partition,
        requestedCpuCores=request.requested_cpu_cores,
        requestedMemoryGb=request.requested_memory_gb,
        requestedGpuNodes=request.requested_gpu_nodes,
        requestedGpuCount=request.requested_gpu_count,
        requestedDiskGb=request.requested_disk_gb,
        startAt=to_kst_iso_business(request.start_at),
        endAt=to_kst_iso_business(request.end_at),
        durationMinutes=request.duration_minutes,
        # 예약 이름은 승인 시점에 정해지지만, Slurm 에 실제로 생긴 뒤에만 알려 준다.
        slurmReservationName=request.slurm_reservation_name if reserved else None,
        slurmFailureMessage=(
            "; ".join(slurm_error_messages(request.slurm_response_json)) or None
            if request.status == STATUS_SLURM_APPLY_FAILED else None),
        rejectionReason=request.rejection_reason if request.status == STATUS_REJECTED else None,
        cancellationReason=request.cancellation_reason if request.status == STATUS_CANCELLED else None,
        approvedAt=to_kst_iso_system(request.approved_at),
        rejectedAt=to_kst_iso_system(request.rejected_at),
        cancelledAt=to_kst_iso_system(request.cancelled_at),
        createdAt=to_kst_iso_system(request.created_at) or "",
        updatedAt=to_kst_iso_system(request.updated_at) or "",
    )


def list_resource_reservation_requests(db: Session) -> ResourceReservationRequestListResponse:
    statement = select(ResourceReservationRequest).order_by(ResourceReservationRequest.created_at.desc(), ResourceReservationRequest.id.desc())
    requests = db.execute(statement).scalars().all()
    return ResourceReservationRequestListResponse(
        generatedAt=now_kst().isoformat(timespec="seconds"),
        items=[_to_list_item(request) for request in requests],
    )


def list_resource_reservations(db: Session) -> SlurmReservationListResponse:
    """실제 Slurm(GET /reservations)에 등록된 예약을 조회하고 Insight DB와 교차해 반환한다.

    조회 실패 시 RuntimeError를 던져 호출부(엔드포인트)가 502로 변환한다.
    """
    result = list_slurm_reservations()
    now = now_kst()
    generated_at = now.isoformat(timespec="seconds")
    if not result.success:
        raise RuntimeError(result.error or "Slurm 예약 정보를 조회하지 못했습니다.")

    by_name = _index_reserved_requests(db)
    items: list[SlurmReservationItem] = []
    for index, raw in enumerate(result.reservations):
        item = _build_slurm_reservation_item(raw, by_name, now, index)
        if item is not None:
            items.append(item)
    return SlurmReservationListResponse(generatedAt=generated_at, items=items)


def _index_reserved_requests(db: Session) -> dict[str, ResourceReservationRequest]:
    statement = select(ResourceReservationRequest).where(ResourceReservationRequest.slurm_reservation_name.isnot(None))
    by_name: dict[str, ResourceReservationRequest] = {}
    for request in db.execute(statement).scalars().all():
        if request.slurm_reservation_name:
            by_name.setdefault(request.slurm_reservation_name, request)
    return by_name


def _build_slurm_reservation_item(
    raw: object,
    by_name: dict[str, ResourceReservationRequest],
    now: datetime,
    index: int,
) -> SlurmReservationItem | None:
    if not isinstance(raw, dict):
        return None

    name = _raw_text(raw.get("name")) or ""
    db_req = by_name.get(name) if name else None

    start_dt = _slurm_epoch_to_kst(raw.get("start_time"))
    end_dt = _slurm_epoch_to_kst(raw.get("end_time"))
    slurm_partition = _raw_text(raw.get("partition")) or ""
    tres = _blank_to_none(_raw_text(raw.get("tres")))
    node_count = _slurm_number(raw.get("node_count"))
    users = _slurm_users(raw.get("users"))

    if db_req and db_req.partition_type:
        partition_type = db_req.partition_type
    else:
        partition_type = _infer_partition_type(slurm_partition, tres)

    if db_req:
        cpu_cores = db_req.requested_cpu_cores
        memory_gb = db_req.requested_memory_gb
        gpu_node_count = db_req.requested_gpu_nodes
    else:
        cpu_cores, memory_gb = _parse_tres_cpu_mem(tres)
        gpu_node_count = node_count if partition_type == "GPU" else None
    gpu_count = db_req.requested_gpu_count if db_req and db_req.requested_gpu_count is not None else None
    if gpu_count is None:
        gpu_count = tres_count(tres or "", "gres/gpu")

    requester = db_req.requester_username if (db_req and db_req.requester_username) else (users[0] if users else "")
    title = db_req.title if (db_req and db_req.title) else name

    return SlurmReservationItem(
        id=name or f"resv-{index}",
        reservationName=name,
        displayStatus=_derive_reservation_status(start_dt, end_dt, now, name),
        source="INSIGHT" if db_req else "SLURM_MANUAL",
        externalTicketId=(db_req.external_ticket_id if db_req else None),
        title=title,
        requesterUsername=requester,
        requesterEmail=(db_req.notification_email if db_req else None),
        users=users,
        partitionType=partition_type,
        slurmPartition=slurm_partition,
        startAt=start_dt.isoformat(timespec="seconds") if start_dt else "",
        endAt=end_dt.isoformat(timespec="seconds") if end_dt else "",
        durationText=_format_duration_minutes(_minutes_between(start_dt, end_dt)),
        cpuCores=cpu_cores,
        memoryGb=memory_gb,
        gpuNodeCount=gpu_node_count,
        gpuCount=gpu_count,
        nodeList=_blank_to_none(_raw_text(raw.get("node_list"))),
        tres=tres,
        comment=_blank_to_none(_raw_text(raw.get("comment"))),
        slurmExists=True,
        insightRequestExists=db_req is not None,
        insightRequestId=str(db_req.id) if db_req and db_req.status == STATUS_SLURM_RESERVED else None,
        lastSyncedAt=now.isoformat(timespec="seconds"),
    )


def _slurm_number(value: object) -> int | None:
    """Slurm 응답의 숫자 필드를 int로 정규화한다(평문 int 또는 {set,infinite,number} 래퍼 모두 지원)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, dict):
        if value.get("set") is False or value.get("infinite") is True:
            return None
        number = value.get("number")
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            return int(number)
    return None


def _slurm_epoch_to_kst(value: object) -> datetime | None:
    ts = _slurm_number(value)
    if ts is None or ts <= 0:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(KST)
    except (OverflowError, OSError, ValueError):
        return None


def _slurm_users(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = _raw_text(value)
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _infer_partition_type(partition: str | None, tres: str | None) -> str:
    haystack = f"{partition or ''} {tres or ''}".lower()
    if "gpu" in haystack:
        return "GPU"
    if "bigmem" in haystack:
        return "BIGMEM"
    return "GENERAL"


def _parse_tres_cpu_mem(tres: str | None) -> tuple[int | None, int | None]:
    cpu: int | None = None
    mem: int | None = None
    if not tres:
        return cpu, mem
    for part in tres.split(","):
        item = part.strip()
        if item.startswith("cpu="):
            try:
                cpu = int(item[4:])
            except ValueError:
                pass
        elif item.startswith("mem="):
            mem = _parse_mem_to_gb(item[4:].strip())
    return cpu, mem


def tres_count(tres: str, name: str) -> int | None:
    """"cpu=20,gres/gpu=1" 에서 이름이 name 이거나 name: 으로 시작하는 항목의 합. TRES 가 없으면 None."""
    if not tres:
        return None
    total = 0
    for item in tres.split(","):
        key, _, value = item.strip().partition("=")
        if (key == name or key.startswith(name + ":")) and value.isdigit():
            total += int(value)
    return total


def _parse_mem_to_gb(raw: str) -> int | None:
    if not raw:
        return None
    text = raw.upper()
    try:
        if text.endswith("T"):
            return int(float(text[:-1]) * 1024)
        if text.endswith("G"):
            return int(float(text[:-1]))
        if text.endswith("M"):
            return int(float(text[:-1]) / 1024)
        return int(float(text))
    except ValueError:
        return None


def _minutes_between(start_dt: datetime | None, end_dt: datetime | None) -> int | None:
    if start_dt is None or end_dt is None:
        return None
    minutes = int((end_dt - start_dt).total_seconds() // 60)
    return minutes if minutes > 0 else None


def _format_duration_minutes(total: int | None) -> str:
    if total is None or total <= 0:
        return ""
    days, remainder = divmod(total, 1440)
    hours, minutes = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    return "".join(parts) or "0m"


def _derive_reservation_status(
    start_dt: datetime | None,
    end_dt: datetime | None,
    now: datetime,
    name: str,
) -> str:
    if not name or start_dt is None or end_dt is None:
        return "ERROR"
    if now < start_dt:
        return "UPCOMING"
    if start_dt <= now < end_dt:
        return "RUNNING"
    return "ENDED"


def approve_resource_reservation_request(
    db: Session,
    *,
    request_id: int,
    admin_username: str,
    admin_memo: str | None = None,
) -> ResourceReservationActionResponse:
    request = _get_request_or_raise(db, request_id)
    if request.status != STATUS_PENDING_APPROVAL:
        raise ValueError("승인 대기 상태의 요청만 승인할 수 있습니다.")
    if request.validation_status == VALIDATION_ERROR:
        raise ValueError("검증 오류가 있는 요청은 승인할 수 없습니다.")

    payload = build_slurm_reservation_payload(request)
    now = datetime.now(timezone.utc)
    request.slurm_reservation_name = str(payload["name"])
    request.slurm_payload_json = payload
    request.admin_memo = _blank_to_none(admin_memo)
    request.approved_by = admin_username
    request.approved_at = now
    request.status = STATUS_APPLYING_TO_SLURM
    request.slurm_error = None
    request.updated_at = now
    db.commit()
    db.refresh(request)
    return _apply_slurm_payload(db, request, success_message="Slurm 예약 생성이 완료되었습니다.")


def reject_resource_reservation_request(
    db: Session,
    *,
    request_id: int,
    admin_username: str,
    rejection_reason: str,
) -> ResourceReservationActionResponse:
    request = _get_request_or_raise(db, request_id)
    if request.status not in {STATUS_PENDING_APPROVAL, STATUS_VALIDATION_FAILED, STATUS_SLURM_APPLY_FAILED}:
        raise ValueError("현재 상태에서는 예약 요청을 거절할 수 없습니다.")

    reason = _blank_to_none(rejection_reason)
    if not reason:
        raise ValueError("거절 사유를 입력해 주세요.")

    now = datetime.now(timezone.utc)
    request.status = STATUS_REJECTED
    request.rejected_by = admin_username
    request.rejected_at = now
    request.rejection_reason = reason
    request.updated_at = now
    db.commit()
    db.refresh(request)
    mail = _notify_requester(db, request)
    return ResourceReservationActionResponse(
        success=True,
        status=request.status,
        requestId=str(request.id),
        message=f"예약 요청이 거절되었습니다. {mail_result_sentence(mail)}",
    )


def cancel_resource_reservation_request(
    db: Session,
    *,
    request_id: int,
    admin_username: str,
    cancellation_reason: str,
    terminate_jobs: bool = False,
) -> ResourceReservationActionResponse:
    """Slurm 예약을 끝내거나 지워 자원을 회수한다. 진행 중이면 그 예약의 작업도 Slurm 이 함께 끝낸다.

    Slurm 쪽 단계가 하나라도 실패하면 요청 상태는 그대로 두므로, 같은 요청을 다시 보내 이어서 처리할 수 있다.
    """
    request = _get_request_or_raise(db, request_id)
    if request.status != STATUS_SLURM_RESERVED or not request.slurm_reservation_name:
        raise ValueError("예약이 생성된 요청만 취소할 수 있습니다.")
    reason = _blank_to_none(cancellation_reason)
    if not reason:
        raise ValueError("취소 사유를 입력해 주세요.")
    end_at = request.end_at.replace(tzinfo=KST) if request.end_at and request.end_at.tzinfo is None else request.end_at
    if end_at is not None and end_at <= now_kst():
        raise ValueError("이미 종료된 예약은 취소할 수 없습니다.")

    name = request.slurm_reservation_name

    def failed(message: str, error: str | None, job_count: int | None = None) -> ResourceReservationActionResponse:
        request.slurm_error = error
        db.commit()
        db.refresh(request)
        return ResourceReservationActionResponse(
            success=False, status=request.status, requestId=str(request.id), slurmReservationName=name,
            message=message, slurmError=error, activeJobCount=job_count)

    jobs = list_active_slurm_jobs_in_reservation(name)
    if not jobs.success:
        return failed("예약에 걸린 작업을 조회하지 못해 취소하지 않았습니다.", jobs.error)
    if jobs.job_ids and not terminate_jobs:
        # 사용자 작업을 끊는 일이라 관리자가 작업 수를 보고 한 번 더 확인해야 진행한다. 오류는 아니다.
        return ResourceReservationActionResponse(
            success=False, status=request.status, requestId=str(request.id), slurmReservationName=name,
            message=f"이 예약으로 제출된 작업 {len(jobs.job_ids)}개가 아직 끝나지 않았습니다. "
                    "취소하면 이 작업들이 강제 종료됩니다.",
            activeJobCount=len(jobs.job_ids))
    # 진행 중인 예약을 바로 지우면 실행 중인 작업 때문에 "Reservation busy" 로 실패한다. 그래서 먼저 종료 시각을
    # 지금으로 당겨 예약을 끝낸다(작업 종료, 메모리·디스크 해제, 대기 작업 정리는 Slurm 쪽이 맡는다). 시작 전
    # 예약은 이 변경이 오류를 돌려주므로 그때 지운다.
    ended = end_slurm_reservation_now(name)
    if not ended.success:
        deleted = delete_slurm_reservation(name)
        if not deleted.success and _slurm_has_reservation(name):
            return failed("Slurm 예약을 종료하지도 삭제하지도 못했습니다.",
                          f"종료: {ended.error} / 삭제: {deleted.error}", len(jobs.job_ids) or None)

    now = datetime.now(timezone.utc)
    request.status = STATUS_CANCELLED
    request.cancelled_by = admin_username
    request.cancelled_at = now
    request.cancellation_reason = reason
    request.cancelled_job_count = len(jobs.job_ids)
    request.slurm_error = None
    request.updated_at = now
    db.commit()
    db.refresh(request)
    mail = _notify_requester(db, request)
    job_note = f" 작업 {len(jobs.job_ids)}개는 Slurm 이 종료합니다." if jobs.job_ids else ""
    return ResourceReservationActionResponse(
        success=True, status=request.status, requestId=str(request.id), slurmReservationName=name,
        message=f"예약을 취소하고 자원을 회수했습니다.{job_note} {mail_result_sentence(mail)}",
        activeJobCount=len(jobs.job_ids))


def _slurm_has_reservation(name: str) -> bool:
    """삭제가 실패했을 때 예약이 실제로 남아 있는지 본다. 확인하지 못하면 남아 있다고 본다."""
    listed = list_slurm_reservations()
    if not listed.success:
        return True
    return any(isinstance(item, dict) and item.get("name") == name for item in listed.reservations)


def resend_reservation_notification(db: Session, *, request_id: int) -> ResourceReservationActionResponse:
    request = _get_request_or_raise(db, request_id)
    if request.status not in {STATUS_SLURM_RESERVED, STATUS_REJECTED, STATUS_CANCELLED}:
        raise ValueError("예약이 생성됐거나 거절·취소된 요청만 결과 메일을 보낼 수 있습니다.")
    mail = _notify_requester(db, request)
    return ResourceReservationActionResponse(
        success=mail.ok and not mail.skipped,
        status=request.status,
        requestId=str(request.id),
        slurmReservationName=request.slurm_reservation_name,
        message=mail_result_sentence(mail).removeprefix("다만 "),
    )


def _notify_requester(db: Session, request: ResourceReservationRequest) -> MailResult:
    """신청자에게 결과 메일을 보내고 발송 결과를 요청에 남긴다. 실패해도 승인·거절은 그대로 둔다."""
    fields = {"title": request.title or "", "username": request.requester_username or ""}
    if request.status == STATUS_REJECTED:
        subject, body = reservation_rejected_mail(**fields, reason=request.rejection_reason)
    elif request.status == STATUS_CANCELLED:
        subject, body = reservation_cancelled_mail(
            **fields, reservation_name=request.slurm_reservation_name, start_at=_mail_time(request.start_at),
            end_at=_mail_time(request.end_at), reason=request.cancellation_reason,
            terminated_jobs=request.cancelled_job_count)
    else:
        subject, body = reservation_approved_mail(
            **fields, reservation_name=request.slurm_reservation_name, partition=request.slurm_partition,
            start_at=_mail_time(request.start_at), end_at=_mail_time(request.end_at))
    mail = send_mail(request.notification_email, subject, body)
    request.notification_status = (
        NOTIFICATION_SKIPPED if mail.skipped else NOTIFICATION_SENT if mail.ok else NOTIFICATION_FAILED)
    request.notification_error = None if mail.ok and not mail.skipped else mail.detail
    db.commit()
    db.refresh(request)
    return mail


def _mail_time(value: datetime | None) -> str | None:
    if value is None:
        return None
    # 예약 시각은 to_kst_iso_business 와 같게, 시간대 없는 값을 KST 로 본다.
    if value.tzinfo is None:
        value = value.replace(tzinfo=KST)
    return value.astimezone(KST).strftime("%Y-%m-%d %H:%M (KST)")


def retry_slurm_reservation_request(
    db: Session,
    *,
    request_id: int,
    admin_memo: str | None = None,
) -> ResourceReservationActionResponse:
    request = _get_request_or_raise(db, request_id)
    if request.status != STATUS_SLURM_APPLY_FAILED:
        raise ValueError("Slurm 반영 실패 상태의 요청만 재시도할 수 있습니다.")

    # 저장해 둔 payload를 다시 보내지 않고 새로 만든다. 예약 이름은 처음 정한 것을 그대로 쓰므로 같은
    # 예약을 가리키고, payload 형식을 고친 뒤에는 실패했던 요청도 재시도로 고친 형식이 나간다.
    payload = build_slurm_reservation_payload(request)
    now = datetime.now(timezone.utc)
    request.slurm_reservation_name = str(payload["name"])
    request.slurm_payload_json = payload
    if admin_memo is not None:
        request.admin_memo = _blank_to_none(admin_memo)
    request.status = STATUS_APPLYING_TO_SLURM
    request.slurm_error = None
    request.updated_at = now
    db.commit()
    db.refresh(request)
    return _apply_slurm_payload(db, request, success_message="Slurm 예약 생성이 완료되었습니다.")


def build_slurm_reservation_payload(request: ResourceReservationRequest) -> dict[str, object]:
    errors = _validate_for_slurm_payload(request)
    if errors:
        raise ValueError("Slurm payload를 생성할 수 없습니다: " + " ".join(errors))

    # reservation name은 externalTicketId를 우선 사용한다(slurmrestd 목표 포맷). 재시도 시에는
    # 처음 정한 이름(slurm_reservation_name)을 그대로 재사용한다.
    reservation_name = _safe_slurm_reservation_name(
        request.slurm_reservation_name
        or _reservation_name_from_ticket(request.external_ticket_id)
        or f"insight-rsv-{request.id}"
    )
    # slurmrestd v0.0.44는 tres를 문자열이 아니라 리스트(TRES 객체 목록)로 요구한다. 메모리는 예약이
    # 확보하지 못하므로 tres 에 넣지 않고 아래 comment 로 넘긴다.
    tres: list[dict[str, object]] = [{"type": "cpu", "count": request.requested_cpu_cores}]
    if request.requested_gpu_count:
        tres.append({"type": "gres", "name": "gpu", "count": request.requested_gpu_count})

    # flags 는 보내지 않는다. IGNORE_JOBS 가 있으면 실행 중인 작업이 쓰는 자원도 골라, 예약이 시작돼도 그 작업이
    # 끝날 때까지 예약자가 자원을 못 쓴다. 없으면 고를 자원이 없을 때 "Requested nodes are busy" 로 바로 실패한다.
    return {
        "name": reservation_name,
        # slurmrestd v0.0.44는 users를 목록으로 받는다. 문자열로 보내면 경고와 함께 버려져
        # 사용자 없는 예약이 되고 "Invalid account or account/partition combination"(2045)으로 거절된다.
        "users": [request.requester_username],
        "partition": request.slurm_partition,
        "start_time": {"set": True, "number": epoch_seconds_from_kst_business_datetime(request.start_at)},
        "end_time": {"set": True, "number": epoch_seconds_from_kst_business_datetime(request.end_at)},
        "node_count": 1,
        "tres": tres,
        "comment": _reservation_comment(request),
    }


def _reservation_comment(request: ResourceReservationRequest) -> str:
    """Slurm 관리 노드의 동기화 프로그램이 끝의 "tsd:" 항목을 읽어 예약 기간에만 메모리 상한과 디스크 쿼터를 건다.

    형식이 조금만 달라도 제한이 걸리지 않는다: "; " 로 이어 붙이고, 항목 사이는 쉼표만, 디스크가 0 이면 뺀다.
    """
    comment = (
        f"source={request.source_system or 'TD'}; request_id={request.id}; "
        f"ticket_id={request.external_ticket_id or ''}; requester={request.requester_username}"
    )
    limits = f"tsd:mem={request.requested_memory_gb}G"
    if request.requested_disk_gb:
        limits += f",disk={request.requested_disk_gb}G"
    return f"{comment}; {limits}"


def _reservation_name_from_ticket(ticket_id: str | None) -> str | None:
    """Desk 가 보내는 티켓 번호는 "OOD-" 로 시작한다. 예약 이름에는 제품 이름인 "DESK-" 를 쓴다.

    티켓 번호 자체는 받은 그대로 저장하므로 Desk 쪽 번호와 계속 대조할 수 있다.
    """
    if ticket_id and ticket_id.startswith(DESK_TICKET_PREFIX):
        return DESK_RESERVATION_PREFIX + ticket_id[len(DESK_TICKET_PREFIX):]
    return ticket_id


def _find_existing_request(db: Session, payload: object) -> ResourceReservationRequest | None:
    if not isinstance(payload, dict):
        return None

    source_system = _blank_to_none(_raw_text(payload.get("sourceSystem")))
    external_ticket_id = _blank_to_none(_raw_text(payload.get("externalTicketId")))
    idempotency_key = _blank_to_none(_raw_text(payload.get("idempotencyKey")))
    conditions = []
    if source_system and external_ticket_id:
        conditions.append(
            (ResourceReservationRequest.source_system == source_system)
            & (ResourceReservationRequest.external_ticket_id == external_ticket_id)
        )
    if idempotency_key:
        conditions.append(ResourceReservationRequest.idempotency_key == idempotency_key)
    if not conditions:
        return None

    statement = select(ResourceReservationRequest).where(or_(*conditions)).order_by(ResourceReservationRequest.id.asc())
    return db.execute(statement).scalars().first()


def _build_request(payload: object, extra_messages: list[str] | None = None) -> ResourceReservationRequest:
    data = payload if isinstance(payload, dict) else {}
    schedule = data.get("schedule") if isinstance(data.get("schedule"), dict) else {}
    messages: list[str] = list(extra_messages or [])

    source_system = _blank_to_none(_raw_text(data.get("sourceSystem")))
    external_ticket_id = _blank_to_none(_raw_text(data.get("externalTicketId")))
    idempotency_key = _blank_to_none(_raw_text(data.get("idempotencyKey")))
    requester_username = _required_text(data.get("requesterUsername"), "requesterUsername", messages)
    notification_email = _required_text(data.get("notificationEmail"), "notificationEmail", messages)
    if notification_email and notification_email.strip():
        # 결과 메일을 보낼 수 없는 주소는 접수 단계에서 알린다. 발송 때와 같은 기준으로 본다.
        address = valid_mail_address(notification_email)
        if address:
            notification_email = address
        else:
            messages.append("notificationEmail 형식이 올바르지 않습니다.")
    title = _required_text(data.get("title"), "title", messages)
    detail = _raw_text(data.get("detail"))

    raw_partition_label = _required_text(data.get("partitionLabel"), "partitionLabel", messages)
    partition_type, slurm_partition = _map_partition(raw_partition_label)
    if raw_partition_label and not partition_type:
        messages.append("partitionLabel을 Slurm partition으로 매핑할 수 없습니다.")

    raw_cpu_cores = _raw_text(data.get("requestedCpuCores"))
    raw_memory_gb = _raw_text(data.get("requestedMemoryGb"))
    raw_gpu_nodes = _raw_text(data.get("requestedGpuNodes"))
    raw_gpu_count = _raw_text(data.get("requestedGpuCount"))
    raw_disk_gb = _raw_text(data.get("requestedDiskGb"))
    requested_cpu_cores = _parse_optional_int(raw_cpu_cores, "requestedCpuCores", messages)
    requested_memory_gb = _parse_optional_size_gb(raw_memory_gb, "requestedMemoryGb", messages)
    requested_gpu_nodes = _parse_optional_int(raw_gpu_nodes, "requestedGpuNodes", messages)
    requested_gpu_count = _parse_optional_int(raw_gpu_count, "requestedGpuCount", messages)
    requested_disk_gb = _parse_optional_size_gb(raw_disk_gb, "requestedDiskGb", messages)
    messages.extend(_resource_errors(
        cpu_cores=requested_cpu_cores, memory_gb=requested_memory_gb, gpu_count=requested_gpu_count,
        disk_gb=requested_disk_gb))
    if partition_type is None and raw_partition_label and _is_configured_partition(raw_partition_label):
        # 라벨 대신 현장 Slurm 파티션 이름을 그대로 보내는 신청도 받는다. 자원 유형은 GPU 장 수로 가른다.
        partition_type = "GPU" if requested_gpu_count else "GENERAL"
        slurm_partition = get_settings().slurm_reservation_partition
        messages.remove("partitionLabel을 Slurm partition으로 매핑할 수 없습니다.")

    raw_year = _raw_text(schedule.get("year"))
    raw_month = _raw_text(schedule.get("month"))
    raw_day = _raw_text(schedule.get("day"))
    raw_hour = _raw_text(schedule.get("hour"))
    raw_minute = _raw_text(schedule.get("minute"))
    raw_duration_text = _raw_text(schedule.get("durationText"))
    year = _parse_required_int(raw_year, "schedule.year", messages)
    month = _parse_required_int(raw_month, "schedule.month", messages)
    day = _parse_required_int(raw_day, "schedule.day", messages)
    hour = _parse_required_int(raw_hour, "schedule.hour", messages)
    minute = _parse_required_int(raw_minute, "schedule.minute", messages)
    duration_minutes = _parse_duration_minutes(raw_duration_text)
    if duration_minutes is None:
        messages.append("schedule.durationText를 분 단위로 파싱할 수 없습니다.")

    start_at = _build_start_at(year, month, day, hour, minute, messages)
    end_at = start_at + timedelta(minutes=duration_minutes) if start_at and duration_minutes is not None else None
    if start_at is None or end_at is None:
        messages.append("startAt/endAt을 계산할 수 없습니다.")

    if not isinstance(payload, dict):
        messages.append("요청 JSON은 object 형식이어야 합니다.")

    validation_status = VALIDATION_ERROR if messages else VALIDATION_OK
    status = STATUS_VALIDATION_FAILED if validation_status == VALIDATION_ERROR else STATUS_PENDING_APPROVAL

    return ResourceReservationRequest(
        source_system=source_system,
        external_ticket_id=external_ticket_id,
        idempotency_key=idempotency_key,
        requester_username=requester_username,
        notification_email=notification_email,
        title=title,
        detail=detail,
        raw_payload_json=payload,
        raw_partition_label=raw_partition_label,
        partition_type=partition_type,
        slurm_partition=slurm_partition,
        raw_cpu_cores=raw_cpu_cores,
        raw_memory_gb=raw_memory_gb,
        raw_gpu_nodes=raw_gpu_nodes,
        requested_cpu_cores=requested_cpu_cores,
        requested_memory_gb=requested_memory_gb,
        requested_gpu_nodes=requested_gpu_nodes,
        raw_gpu_count=raw_gpu_count,
        raw_disk_gb=raw_disk_gb,
        requested_gpu_count=requested_gpu_count,
        requested_disk_gb=requested_disk_gb,
        raw_year=raw_year,
        raw_month=raw_month,
        raw_day=raw_day,
        raw_hour=raw_hour,
        raw_minute=raw_minute,
        raw_duration_text=raw_duration_text,
        start_at=start_at,
        end_at=end_at,
        duration_minutes=duration_minutes,
        status=status,
        validation_status=validation_status,
        validation_messages_json=messages,
    )


def _get_request_or_raise(db: Session, request_id: int) -> ResourceReservationRequest:
    request = db.get(ResourceReservationRequest, request_id)
    if request is None:
        raise LookupError("예약 요청을 찾을 수 없습니다.")
    return request


def _apply_slurm_payload(
    db: Session,
    request: ResourceReservationRequest,
    *,
    success_message: str,
) -> ResourceReservationActionResponse:
    payload = request.slurm_payload_json if isinstance(request.slurm_payload_json, dict) else build_slurm_reservation_payload(request)
    result = create_or_update_slurm_reservation(payload)
    now = datetime.now(timezone.utc)
    request.slurm_response_json = result.response_json
    request.updated_at = now

    if result.success:
        request.status = STATUS_SLURM_RESERVED
        request.slurm_error = None
        db.commit()
        db.refresh(request)
        mail = _notify_requester(db, request)
        return ResourceReservationActionResponse(
            success=True,
            status=request.status,
            requestId=str(request.id),
            slurmReservationName=request.slurm_reservation_name,
            message=f"{success_message} {mail_result_sentence(mail)}",
        )

    request.status = STATUS_SLURM_APPLY_FAILED
    request.slurm_error = result.error or "Slurm 예약 생성에 실패했습니다."
    db.commit()
    db.refresh(request)
    return ResourceReservationActionResponse(
        success=False,
        status=request.status,
        requestId=str(request.id),
        slurmReservationName=request.slurm_reservation_name,
        message=f"Slurm 예약 생성에 실패했습니다: {request.slurm_error}",
        slurmError=request.slurm_error,
    )


def _to_list_item(request: ResourceReservationRequest) -> ResourceReservationRequestResponse:
    return ResourceReservationRequestResponse(
        id=str(request.id),
        sourceSystem=request.source_system,
        externalTicketId=request.external_ticket_id or "",
        status=request.status,
        validationStatus=request.validation_status,
        validationMessages=_as_string_list(request.validation_messages_json),
        title=request.title or "",
        detail=request.detail or "",
        requesterUsername=request.requester_username or "",
        requesterEmail=request.notification_email,
        partitionType=request.partition_type,
        slurmPartition=request.slurm_partition,
        requestedCpuCores=request.requested_cpu_cores,
        requestedMemoryGb=request.requested_memory_gb,
        requestedGpuNodes=request.requested_gpu_nodes,
        requestedGpuCount=request.requested_gpu_count,
        requestedDiskGb=request.requested_disk_gb,
        startAt=to_kst_iso_business(request.start_at),
        endAt=to_kst_iso_business(request.end_at),
        durationText=request.raw_duration_text or "",
        durationMinutes=request.duration_minutes,
        slurmReservationName=request.slurm_reservation_name,
        slurmPayloadPreview=request.slurm_payload_json,
        adminMemo=request.admin_memo,
        rejectionReason=request.rejection_reason,
        approvedBy=request.approved_by,
        approvedAt=to_kst_iso_system(request.approved_at),
        rejectedBy=request.rejected_by,
        rejectedAt=to_kst_iso_system(request.rejected_at),
        cancellationReason=request.cancellation_reason,
        cancelledBy=request.cancelled_by,
        cancelledAt=to_kst_iso_system(request.cancelled_at),
        cancelledJobCount=request.cancelled_job_count,
        slurmError=request.slurm_error,
        notificationStatus=request.notification_status,
        notificationError=request.notification_error,
        createdAt=to_kst_iso_system(request.created_at) or "",
        updatedAt=to_kst_iso_system(request.updated_at) or "",
        auditLogs=_build_audit_logs(request),
    )


def _build_audit_logs(request: ResourceReservationRequest) -> list[ReservationAuditLogResponse]:
    logs = [
        ReservationAuditLogResponse(
            action="SUBMITTED",
            actor=request.source_system or "TD",
            message="외부 티켓으로 예약 요청이 접수되었습니다.",
            createdAt=to_kst_iso_system(request.created_at) or "",
        )
    ]
    for message in _as_string_list(request.validation_messages_json):
        if request.validation_status == VALIDATION_ERROR:
            action = "VALIDATION_FAILED"
        else:
            action = "VALIDATION_WARNING"
        logs.append(
            ReservationAuditLogResponse(
                action=action,
                actor="Insight",
                message=message,
                createdAt=to_kst_iso_system(request.updated_at) or "",
            )
        )
    if request.approved_at:
        logs.append(
            ReservationAuditLogResponse(
                action="APPROVED",
                actor=request.approved_by or "admin",
                message="관리자가 예약 요청을 승인했습니다.",
                createdAt=to_kst_iso_system(request.approved_at) or "",
            )
        )
    if request.status == STATUS_SLURM_RESERVED:
        logs.append(
            ReservationAuditLogResponse(
                action="SLURM_RESERVED",
                actor="Insight",
                message="Slurm 예약 생성이 완료되었습니다.",
                createdAt=to_kst_iso_system(request.updated_at) or "",
            )
        )
    if request.status == STATUS_SLURM_APPLY_FAILED:
        logs.append(
            ReservationAuditLogResponse(
                action="SLURM_APPLY_FAILED",
                actor="Insight",
                message=request.slurm_error or "Slurm 예약 생성에 실패했습니다.",
                createdAt=to_kst_iso_system(request.updated_at) or "",
            )
        )
    if request.rejected_at:
        logs.append(
            ReservationAuditLogResponse(
                action="REJECTED",
                actor=request.rejected_by or "admin",
                message=request.rejection_reason or "관리자가 예약 요청을 거절했습니다.",
                createdAt=to_kst_iso_system(request.rejected_at) or "",
            )
        )
    if request.cancelled_at:
        logs.append(
            ReservationAuditLogResponse(
                action="CANCELLED",
                actor=request.cancelled_by or "admin",
                message=request.cancellation_reason or "관리자가 예약을 취소했습니다.",
                createdAt=to_kst_iso_system(request.cancelled_at) or "",
            )
        )
    return logs


def _as_string_list(value: object | None) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if value is None:
        return []
    return [str(value)]


def _validate_for_slurm_payload(request: ResourceReservationRequest) -> list[str]:
    errors: list[str] = []
    if not request.requester_username:
        errors.append("requester_username이 없습니다.")
    if not request.slurm_partition:
        errors.append("slurm_partition이 없습니다.")
    if not request.partition_type:
        errors.append("partition_type이 없습니다.")
    if request.start_at is None:
        errors.append("start_at이 없습니다.")
    if request.end_at is None:
        errors.append("end_at이 없습니다.")
    # 예전 형식으로 접수돼 CPU·메모리가 없는 요청도 여기서 막혀 Slurm 으로 나가지 않는다.
    errors.extend(_resource_errors(
        cpu_cores=request.requested_cpu_cores, memory_gb=request.requested_memory_gb,
        gpu_count=request.requested_gpu_count, disk_gb=request.requested_disk_gb))
    return errors


def _safe_slurm_reservation_name(value: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "_", value.strip())
    return sanitized or "insight-rsv"


def _raw_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


def _blank_to_none(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    return value


def _required_text(value: object, field_name: str, messages: list[str]) -> str | None:
    text = _raw_text(value)
    if text is None or not text.strip():
        messages.append(f"{field_name}은 필수입니다.")
        return text
    return text


def _parse_required_int(value: str | None, field_name: str, messages: list[str]) -> int | None:
    if value is None or not value.strip():
        messages.append(f"{field_name}은 필수 정수 값입니다.")
        return None
    try:
        return int(value.strip())
    except ValueError:
        messages.append(f"{field_name}을 정수로 파싱할 수 없습니다.")
        return None


def _parse_optional_int(value: str | None, field_name: str, messages: list[str]) -> int | None:
    if value is None or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError:
        messages.append(f"{field_name}을 정수로 파싱할 수 없습니다.")
        return None


def _map_partition(label: str | None) -> tuple[str | None, str | None]:
    """OOD partitionLabel("GPU"/"General"/"BigMem")을 (자원 유형, Slurm 파티션 이름)으로 변환한다.

    Slurm 파티션은 현장마다 이름이 달라 SLURM_RESERVATION_PARTITION 설정에서 읽는다. 지금은 세 라벨
    모두 그 한 파티션으로 보낸다. 라벨별로 파티션을 나눠야 하면 아래 두 번째 값을 나눈다.
    (자원 유형 GENERAL/BIGMEM/GPU 구분은 자원 필드 매핑/검증용으로 유지한다.)
    """
    if not label:
        return None, None
    partition = get_settings().slurm_reservation_partition
    normalized = label.lower()
    if "일반" in label or "general" in normalized:
        return "GENERAL", partition
    if "대용량" in label or "bigmem" in normalized:
        return "BIGMEM", partition
    if "gpu" in normalized:
        return "GPU", partition
    return None, None


def _is_configured_partition(label: str) -> bool:
    return label.strip().lower() == get_settings().slurm_reservation_partition.lower()


def _resource_errors(*, cpu_cores: int | None, memory_gb: int | None, gpu_count: int | None,
                     disk_gb: int | None) -> list[str]:
    """예약 자원의 공통 규칙. 접수할 때와 Slurm 으로 보내기 직전에 같은 기준으로 본다.

    예약은 늘 노드 1대로 만들고 CPU 를 그 안에서 고르므로 CPU 코어 수가 없으면 보낼 수 없다. 메모리는 Slurm 이
    직접 확보하지 못해 comment 로 넘기는데, 그 값이 없으면 관리 노드가 메모리 상한을 걸지 못한다.
    """
    errors: list[str] = []
    if cpu_cores is None or cpu_cores < 1:
        errors.append("CPU 코어 수를 입력해야 합니다.")
    if memory_gb is None or memory_gb < 1:
        errors.append("메모리를 입력해야 합니다.")
    if gpu_count is not None and gpu_count < 0:
        errors.append("GPU 수는 0 이상이어야 합니다.")
    if disk_gb is not None and disk_gb < 0:
        errors.append("디스크 용량은 0 이상이어야 합니다.")
    return errors


def _parse_optional_size_gb(value: str | None, field_name: str, messages: list[str]) -> int | None:
    """GB 단위 정수. 신청 화면이 쓰는 "30G" 형태도 받는다."""
    if value is None or not value.strip():
        return None
    match = re.fullmatch(r"(-?\d+)\s*(?:G|GB)?", value.strip(), flags=re.IGNORECASE)
    if not match:
        messages.append(f"{field_name}을 GB 단위 정수로 파싱할 수 없습니다.")
        return None
    return int(match.group(1))


def _parse_duration_minutes(value: str | None) -> int | None:
    if value is None:
        return None
    text = value.strip().lower()
    if not text:
        return None

    total = 0
    matched_spans: list[tuple[int, int]] = []
    for match in re.finditer(r"(\d+)\s*([dh])", text):
        amount = int(match.group(1))
        unit = match.group(2)
        total += amount * 1440 if unit == "d" else amount * 60
        matched_spans.append(match.span())

    if not matched_spans:
        return None

    remainder = text
    for start, end in reversed(matched_spans):
        remainder = remainder[:start] + remainder[end:]
    if remainder.strip():
        return None
    return total


def _build_start_at(
    year: int | None,
    month: int | None,
    day: int | None,
    hour: int | None,
    minute: int | None,
    messages: list[str],
) -> datetime | None:
    if None in {year, month, day, hour, minute}:
        return None
    try:
        return parse_td_schedule_as_kst(year, month, day, hour, minute)
    except ValueError as exc:
        messages.append(f"schedule 날짜/시간 값이 유효하지 않습니다: {exc}")
        return None

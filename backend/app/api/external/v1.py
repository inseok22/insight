"""연동처 공용 API. 연동처마다 API 키를 따로 두고, 각자 접수한 예약 요청만 보고 다룰 수 있다.

기존 /external/td 경로는 그대로 두고, 새 연동처는 이 경로를 쓴다.
"""
from json import JSONDecodeError
import logging
from secrets import compare_digest
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.product import product_config
from app.db.session import get_admin_db, get_user_db
from app.dependencies.features import require_feature
from app.models.user import ApprovalStatus
from app.services.mail_service import send_mail, valid_mail_address
from app.schemas.external_resources import ExternalReservationSlotsResponse, ExternalResourcesResponse
from app.schemas.resource_reservation import (
    ExternalReservationStatusListResponse,
    ExternalReservationStatusResponse,
    TdResourceReservationResponse,
)
from app.services.resource_reservation_service import (
    VALIDATION_ERROR,
    approve_resource_reservation_request,
    get_external_reservation_status,
    list_external_reservation_statuses,
    receive_resource_reservation_request,
    reject_resource_reservation_request,
    reservation_received_notice,
)
from app.services.slurm_resource_service import read_external_reservation_slots, read_external_resources
from app.services.user_service import get_user_by_username

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/external/v1", tags=["external-v1"],
                   dependencies=[Depends(require_feature("resource_reservations"))])
AdminDbDep = Annotated[Session, Depends(get_admin_db)]
UserDbDep = Annotated[Session, Depends(get_user_db)]
UNAPPROVED_ACCOUNT = "requesterUsername이 승인된 계정이 아닙니다."
ReservationStatus = Literal["PENDING_APPROVAL", "VALIDATION_FAILED", "APPLYING_TO_SLURM", "SLURM_RESERVED",
                            "SLURM_APPLY_FAILED", "REJECTED", "CANCELLED"]


def authenticate_client(
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> str:
    """API 키로 연동처를 가려내 그 이름을 돌려준다."""
    token = x_api_key
    if not token and authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer":
            token = value.strip()
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="X-API-Key 또는 Authorization: Bearer 토큰이 필요합니다.")
    client = None
    # 일치하는 키를 찾은 뒤에도 끝까지 비교해 응답 시간으로 키를 추측하기 어렵게 한다.
    for key, name in get_settings().external_api_clients.items():
        if compare_digest(token.encode(), key.encode()):
            client = name
    if client is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="API 키가 올바르지 않습니다.")
    return client


ClientDep = Annotated[str, Depends(authenticate_client)]


def require_approver(client: ClientDep) -> str:
    """승인·거절은 EXTERNAL_API_APPROVERS 에 이름을 적은 연동처만 할 수 있다. 기본은 아무도 못 한다."""
    if client not in get_settings().external_api_approver_names:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 연동처에는 승인 권한이 없습니다.")
    return client


ApproverDep = Annotated[str, Depends(require_approver)]
REJECTION_REASON_MAX_LENGTH = 255


def reviewer_name(client: str) -> str:
    """처리자 칸에 남길 이름. 관리자 계정과 구분되도록 앞에 api: 를 붙인다."""
    return f"api:{client}"[:50]


async def read_rejection_reason(request: Request) -> str:
    """거절 요청 본문에서 사유를 꺼낸다. 사유는 신청자에게 가는 결과 메일에 그대로 들어간다."""
    try:
        payload = await request.json()
    except (JSONDecodeError, ValueError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON request body.") from None
    reason = payload.get("rejectionReason") if isinstance(payload, dict) else None
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > REJECTION_REASON_MAX_LENGTH:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"rejectionReason은 필수이며 {REJECTION_REASON_MAX_LENGTH}자 이하여야 합니다.")
    return reason.strip()


RejectionReasonDep = Annotated[str, Depends(read_rejection_reason)]


def _slurm_unavailable(exc: Exception) -> HTTPException:
    # Slurm 응답 원문은 연동처에 내보내지 않고 서버 로그에만 남긴다.
    logger.warning("연동처 자원 현황 조회 실패: %s", exc)
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                         detail="Slurm에서 자원 현황을 읽지 못했습니다. 잠시 후 다시 조회해 주세요.")


def _account_errors(user_db: Session, username: object) -> list[str]:
    """연동처가 보낸 아이디가 가입이 승인된 계정인지 본다. 아니면 승인해도 Slurm 이 예약을 거절한다.

    가입 기능을 쓰지 않는 납품 구성에는 계정 목록이 없으므로 확인하지 않는다. 아이디가 비어 있는 경우는
    본문 검증이 따로 알린다.
    """
    if "signup" not in product_config(get_settings())["features"]:
        return []
    if not isinstance(username, str) or not username.strip():
        return []
    user = get_user_by_username(user_db, username.strip())
    if user is None or user.approval_status != ApprovalStatus.APPROVED:
        return [UNAPPROVED_ACCOUNT]
    return []


@router.post("/resource-reservation-requests", response_model=TdResourceReservationResponse,
             response_model_exclude_none=True)
async def create_reservation_request(request: Request, client: ClientDep, db: AdminDbDep, user_db: UserDbDep,
                                     background: BackgroundTasks) -> TdResourceReservationResponse:
    try:
        payload = await request.json()
    except (JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON request body.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="요청 본문은 JSON 객체여야 합니다.")

    # 처리 결과를 메일로 알려야 하므로 받을 주소가 없는 요청은 접수하지 않는다.
    if not valid_mail_address(payload.get("notificationEmail")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="notificationEmail은 필수이며 올바른 이메일 주소여야 합니다.")

    # 출처는 본문이 아니라 API 키로 정한다. 중복 방지 키도 연동처별로 나눠 서로의 요청과 섞이지 않게 한다.
    payload = {**payload, "sourceSystem": client}
    idempotency_key = payload.get("idempotencyKey")
    if isinstance(idempotency_key, (str, int)) and str(idempotency_key).strip():
        payload["idempotencyKey"] = f"{client}:{str(idempotency_key).strip()}"

    result = receive_resource_reservation_request(
        db, payload, extra_validation_messages=_account_errors(user_db, payload.get("requesterUsername")))
    saved = result.request
    # 접수 확인 메일은 응답을 보낸 뒤에 보낸다. 메일 서버가 느리거나 실패해도 접수에는 영향이 없다.
    if notice := reservation_received_notice(result):
        background.add_task(send_mail, *notice)
    if result.duplicated:
        message = "이미 접수된 예약 요청입니다."
    elif saved.validation_status == VALIDATION_ERROR:
        message = "자원 예약 요청은 접수되었지만 검증 오류가 있습니다."
    else:
        message = "자원 예약 요청이 접수되었습니다."
    return TdResourceReservationResponse(
        accepted=True, requestId=str(saved.id), status=saved.status, validationStatus=saved.validation_status,
        duplicated=True if result.duplicated else None, message=message)


@router.get("/resource-reservation-requests", response_model=ExternalReservationStatusListResponse)
def read_reservation_requests(
    client: ClientDep,
    db: AdminDbDep,
    external_ticket_id: Annotated[str | None, Query(alias="externalTicketId", max_length=100)] = None,
    reservation_status: Annotated[ReservationStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ExternalReservationStatusListResponse:
    return list_external_reservation_statuses(
        db, source_system=client, external_ticket_id=external_ticket_id, status=reservation_status,
        limit=limit, offset=offset)


@router.get("/resource-reservation-requests/{request_id}", response_model=ExternalReservationStatusResponse)
def read_reservation_request(request_id: int, client: ClientDep, db: AdminDbDep) -> ExternalReservationStatusResponse:
    try:
        return get_external_reservation_status(db, source_system=client, request_id=request_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


def _decide_reservation(db: Session, client: str, request_id: int, decide) -> ExternalReservationStatusResponse:
    """자기가 접수한 요청인지 먼저 보고 처리한 뒤, 조회와 같은 모양으로 결과를 돌려준다."""
    try:
        get_external_reservation_status(db, source_system=client, request_id=request_id)
        decide()
        return get_external_reservation_status(db, source_system=client, request_id=request_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    except ValueError as exc:
        # 이미 처리됐거나 검증 오류가 있는 요청.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.post("/resource-reservation-requests/{request_id}/approve", response_model=ExternalReservationStatusResponse)
def approve_reservation_request(request_id: int, client: ApproverDep, db: AdminDbDep) -> ExternalReservationStatusResponse:
    """관리자 화면의 승인과 같은 처리. Slurm 이 예약을 거절하면 200 으로 SLURM_APPLY_FAILED 상태를 돌려준다."""
    return _decide_reservation(db, client, request_id, lambda: approve_resource_reservation_request(
        db, request_id=request_id, admin_username=reviewer_name(client)))


@router.post("/resource-reservation-requests/{request_id}/reject", response_model=ExternalReservationStatusResponse)
def reject_reservation_request(request_id: int, client: ApproverDep, reason: RejectionReasonDep,
                               db: AdminDbDep) -> ExternalReservationStatusResponse:
    return _decide_reservation(db, client, request_id, lambda: reject_resource_reservation_request(
        db, request_id=request_id, admin_username=reviewer_name(client), rejection_reason=reason))


@router.get("/resources", response_model=ExternalResourcesResponse)
def read_resources(_client: ClientDep) -> ExternalResourcesResponse:
    """파티션·노드의 자원 현황. 어느 연동처든 같은 내용을 본다."""
    try:
        return read_external_resources()
    except RuntimeError as exc:
        raise _slurm_unavailable(exc) from None


@router.get("/reservations", response_model=ExternalReservationSlotsResponse)
def read_reservation_slots(client: ClientDep, db: AdminDbDep) -> ExternalReservationSlotsResponse:
    """지금 걸려 있거나 앞으로 시작할 예약의 시간대와 자원."""
    try:
        return read_external_reservation_slots(db, source_system=client)
    except RuntimeError as exc:
        raise _slurm_unavailable(exc) from None

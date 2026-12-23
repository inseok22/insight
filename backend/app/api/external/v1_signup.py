"""연동처 공용 API 의 가입 신청. 접수와 조회는 키가 있는 연동처 모두가, 승인·거절은 권한을 받은 연동처만 한다.

승인·거절은 Insight 관리자 화면에서 하는 것과 같은 처리이고, 화면에서도 그대로 할 수 있다.
"""
from json import JSONDecodeError
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.external.v1 import ApproverDep, ClientDep, RejectionReasonDep, reviewer_name
from app.db.session import get_user_db
from app.dependencies.features import require_feature
from app.schemas.external_signup import (
    ExternalSignupAcceptedResponse,
    ExternalSignupDecisionResponse,
    ExternalSignupStatusListResponse,
    ExternalSignupStatusResponse,
)
from app.schemas.user import UserCreate
from app.services.external_signup_service import (
    get_pending_signup,
    get_signup_status,
    list_signup_statuses,
    receive_signup_request,
    signup_status_of,
    to_signup_status,
)
from app.services.lsc_sync import run_lsc_sync
from app.services.mail_service import send_mail, signup_approved_mail, signup_received_mail, signup_rejected_mail
from app.services.user_service import approve_user, reject_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/external/v1", tags=["external-v1-signup"], dependencies=[Depends(require_feature("signup"))])
UserDbDep = Annotated[Session, Depends(get_user_db)]
SignupStatus = Literal["PENDING", "APPROVED", "REJECTED", "DELETED"]
# 가입 신청 본문에는 비밀번호가 있어, 검증 오류에 입력값이 되돌아가지 않도록 고정 문구로 응답한다.
INVALID_SIGNUP = ("입력값을 확인해 주세요. 아이디는 영문 소문자로 시작하는 3~20자의 영문 소문자와 숫자, 비밀번호는 8~128자, "
                  "성·이름·이메일과 연락처(010-0000-0000)는 필수입니다.")


def _optional_text(value: object, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("문자열이 아닙니다.")
    text = str(value).strip()
    if len(text) > max_length:
        raise ValueError("너무 깁니다.")
    return text or None


@router.post("/signup-requests", response_model=ExternalSignupAcceptedResponse, response_model_exclude_none=True)
async def create_signup_request(request: Request, client: ClientDep, db: UserDbDep,
                                background: BackgroundTasks) -> ExternalSignupAcceptedResponse:
    try:
        payload = await request.json()
    except (JSONDecodeError, ValueError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON request body.") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="요청 본문은 JSON 객체여야 합니다.")

    try:
        user_data = UserCreate(
            username=payload.get("username"), password=payload.get("password"), surname=payload.get("surname"),
            given_name=payload.get("givenName"), email=payload.get("email"), phone=payload.get("phone"),
            affiliation=_optional_text(payload.get("affiliation"), 100))
        external_user_id = _optional_text(payload.get("externalUserId"), 100)
        idempotency_key = _optional_text(payload.get("idempotencyKey"), 200)
    except (ValidationError, ValueError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_SIGNUP) from None

    try:
        result = receive_signup_request(db, source_system=client, payload=user_data,
                                        external_user_id=external_user_id, idempotency_key=idempotency_key)
    except ValueError as exc:
        # 이미 있는 아이디이거나 삭제된 계정의 아이디.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None

    saved = result.request
    if result.duplicated:
        message = "이미 접수된 가입 신청입니다."
    else:
        message = "가입 신청이 접수되었습니다."
        # 접수 확인 메일은 응답을 보낸 뒤에 보낸다. 실패해도 신청은 그대로 접수된다.
        background.add_task(send_mail, result.user.email, *signup_received_mail(
            username=result.user.username, full_name=result.user.full_name))
    return ExternalSignupAcceptedResponse(
        accepted=True, signupRequestId=str(saved.id), status=signup_status_of(saved, result.user),
        duplicated=True if result.duplicated else None, message=message)


@router.get("/signup-requests", response_model=ExternalSignupStatusListResponse)
def read_signup_requests(
    client: ClientDep,
    db: UserDbDep,
    external_user_id: Annotated[str | None, Query(alias="externalUserId", max_length=100)] = None,
    username: Annotated[str | None, Query(max_length=50)] = None,
    signup_status: Annotated[SignupStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ExternalSignupStatusListResponse:
    return list_signup_statuses(db, source_system=client, external_user_id=external_user_id, username=username,
                                status=signup_status, limit=limit, offset=offset)


@router.get("/signup-requests/{signup_request_id}", response_model=ExternalSignupStatusResponse)
def read_signup_request(signup_request_id: int, client: ClientDep, db: UserDbDep) -> ExternalSignupStatusResponse:
    try:
        return get_signup_status(db, source_system=client, signup_request_id=signup_request_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None


def _pending_signup(db: Session, client: str, signup_request_id: int):
    try:
        return get_pending_signup(db, source_system=client, signup_request_id=signup_request_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.post("/signup-requests/{signup_request_id}/approve", response_model=ExternalSignupDecisionResponse)
def approve_signup_request(signup_request_id: int, client: ApproverDep, db: UserDbDep,
                           background: BackgroundTasks) -> ExternalSignupDecisionResponse:
    """관리자 화면의 승인과 같은 처리: 계정을 승인하고 LSC(OpenLDAP) 동기화를 바로 실행한다."""
    request, user = _pending_signup(db, client, signup_request_id)
    try:
        user = approve_user(db, user_id=user.id, reviewed_by=reviewer_name(client))
    except ValueError as exc:
        # 확인과 승인 사이에 관리자가 먼저 처리한 경우.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    sync = run_lsc_sync()
    if not sync.ok:
        # 동기화 오류 원문은 연동처에 내보내지 않는다. 계정이 아직 없어 로그인할 수 없으므로 승인 메일도 보내지 않는다.
        logger.warning("연동처 %s 가입 승인 뒤 LSC 동기화 실패: %s", client, sync.detail)
        account_sync = "FAILED"
        message = "가입 신청은 승인되었지만 클러스터 계정 등록에 실패했습니다. 운영자가 확인한 뒤 등록합니다."
    else:
        account_sync = "SKIPPED" if sync.skipped else "DONE"
        message = "가입 신청이 승인되었습니다."
        background.add_task(send_mail, user.email, *signup_approved_mail(
            username=user.username, full_name=user.full_name))
    return ExternalSignupDecisionResponse(
        **to_signup_status(request, user).model_dump(), accountSync=account_sync, message=message)


@router.post("/signup-requests/{signup_request_id}/reject", response_model=ExternalSignupDecisionResponse)
def reject_signup_request(signup_request_id: int, client: ApproverDep, reason: RejectionReasonDep, db: UserDbDep,
                          background: BackgroundTasks) -> ExternalSignupDecisionResponse:
    """관리자 화면의 거절과 같은 처리: 계정 행은 지워지고 신청 기록에 사유가 남는다."""
    request, user = _pending_signup(db, client, signup_request_id)
    # 거절하면 계정 행이 지워지므로 메일에 쓸 값을 먼저 꺼내 둔다.
    email, username, full_name = user.email, user.username, user.full_name
    try:
        reject_user(db, user_id=user.id, reason=reason)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    db.refresh(request)
    background.add_task(send_mail, email, *signup_rejected_mail(username=username, full_name=full_name, reason=reason))
    return ExternalSignupDecisionResponse(
        **to_signup_status(request, None).model_dump(), accountSync=None, message="가입 신청이 거절되었습니다.")

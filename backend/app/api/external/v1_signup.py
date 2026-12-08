"""연동처 공용 API 의 가입 신청. 접수와 조회만 하고, 승인·거절은 Insight 관리자가 화면에서 한다."""
from json import JSONDecodeError
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.external.v1 import ClientDep
from app.db.session import get_user_db
from app.dependencies.features import require_feature
from app.schemas.external_signup import (
    ExternalSignupAcceptedResponse,
    ExternalSignupStatusListResponse,
    ExternalSignupStatusResponse,
)
from app.schemas.user import UserCreate
from app.services.external_signup_service import (
    get_signup_status,
    list_signup_statuses,
    receive_signup_request,
    signup_status_of,
)
from app.services.mail_service import send_mail, signup_received_mail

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

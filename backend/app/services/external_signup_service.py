"""연동처가 API 로 접수하는 가입 신청. 승인·거절·삭제는 기존 Desk 가입자 관리 흐름을 그대로 쓴다."""
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.signup_request import ExternalSignupRequest
from app.models.user import ApprovalStatus, User
from app.schemas.external_signup import ExternalSignupStatusListResponse, ExternalSignupStatusResponse
from app.schemas.user import UserCreate
from app.services.user_service import create_user, get_user_by_username
from app.utils.timezone import to_kst_iso_system

SIGNUP_PENDING = "PENDING"
SIGNUP_APPROVED = "APPROVED"
SIGNUP_REJECTED = "REJECTED"
SIGNUP_DELETED = "DELETED"
SIGNUP_STATUSES = (SIGNUP_PENDING, SIGNUP_APPROVED, SIGNUP_REJECTED, SIGNUP_DELETED)
_ACCOUNT_STATUS = {
    ApprovalStatus.PENDING: SIGNUP_PENDING,
    ApprovalStatus.APPROVED: SIGNUP_APPROVED,
    ApprovalStatus.REJECTED: SIGNUP_REJECTED,
    ApprovalStatus.DELETED: SIGNUP_DELETED,
}


@dataclass(frozen=True)
class SignupCreateResult:
    request: ExternalSignupRequest
    user: User | None
    duplicated: bool


def receive_signup_request(
    db: Session, *, source_system: str, payload: UserCreate, external_user_id: str | None, idempotency_key: str | None,
) -> SignupCreateResult:
    """가입 신청을 접수한다. 아이디가 이미 있으면 create_user 가 ValueError 를 낸다."""
    existing = _find_by_idempotency_key(db, source_system, idempotency_key)
    if existing:
        return SignupCreateResult(request=existing, user=_account_of(db, existing), duplicated=True)

    # 계정과 신청 기록을 한 번에 확정해, 한쪽만 남는 일이 없게 한다.
    user = create_user(db, payload, commit=False)
    request = ExternalSignupRequest(
        source_system=source_system, external_user_id=external_user_id, idempotency_key=idempotency_key,
        user_id=user.id, username=user.username, surname=user.surname, given_name=user.given_name,
        email=user.email, phone=user.phone, affiliation=user.affiliation)
    db.add(request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # 같은 키의 요청이 동시에 들어와 다른 쪽이 먼저 저장된 경우.
        existing = _find_by_idempotency_key(db, source_system, idempotency_key)
        if existing:
            return SignupCreateResult(request=existing, user=_account_of(db, existing), duplicated=True)
        if get_user_by_username(db, payload.username):
            # 같은 아이디의 신청이 동시에 들어와 다른 쪽이 먼저 저장된 경우.
            raise ValueError("이미 존재하는 사용자 아이디입니다.") from None
        raise
    db.refresh(request)
    db.refresh(user)
    return SignupCreateResult(request=request, user=user, duplicated=False)


def get_signup_status(db: Session, *, source_system: str, signup_request_id: int) -> ExternalSignupStatusResponse:
    """연동처 자신이 접수한 신청만 돌려준다. 다른 연동처의 신청은 없는 것과 같게 취급한다."""
    request = db.get(ExternalSignupRequest, signup_request_id)
    if request is None or request.source_system != source_system:
        raise LookupError("가입 신청을 찾을 수 없습니다.")
    return to_signup_status(request, _account_of(db, request))


def get_pending_signup(db: Session, *, source_system: str, signup_request_id: int) -> tuple[ExternalSignupRequest, User]:
    """연동처가 승인·거절하려는 신청과 그 계정. 자기가 접수한, 아직 처리되지 않은 신청만 돌려준다."""
    request = db.get(ExternalSignupRequest, signup_request_id)
    if request is None or request.source_system != source_system:
        raise LookupError("가입 신청을 찾을 수 없습니다.")
    user = _account_of(db, request)
    if user is None or user.approval_status != ApprovalStatus.PENDING:
        raise ValueError("이미 처리된 신청입니다.")
    return request, user


def list_signup_statuses(
    db: Session, *, source_system: str, external_user_id: str | None, username: str | None, status: str | None,
    limit: int, offset: int,
) -> ExternalSignupStatusListResponse:
    conditions = [ExternalSignupRequest.source_system == source_system]
    if external_user_id:
        conditions.append(ExternalSignupRequest.external_user_id == external_user_id)
    if username:
        conditions.append(ExternalSignupRequest.username == username)
    requests = db.scalars(
        select(ExternalSignupRequest).where(*conditions).order_by(ExternalSignupRequest.id.desc())).all()
    user_ids = {request.user_id for request in requests if request.user_id is not None}
    users = {user.id: user for user in db.scalars(select(User).where(User.id.in_(user_ids)))} if user_ids else {}
    # 상태는 계정 행에서 읽어 오는 값이라, 상태 조건은 읽은 뒤에 거른다. 연동처 하나의 가입 신청 수는 많지 않다.
    items = [to_signup_status(request, _matching_account(request, users.get(request.user_id))) for request in requests]
    if status:
        items = [item for item in items if item.status == status]
    return ExternalSignupStatusListResponse(
        total=len(items), limit=limit, offset=offset, items=items[offset:offset + limit])


def signup_status_of(request: ExternalSignupRequest, user: User | None) -> str:
    if request.rejected or user is None:
        return SIGNUP_REJECTED
    return _ACCOUNT_STATUS[user.approval_status]


def to_signup_status(request: ExternalSignupRequest, user: User | None) -> ExternalSignupStatusResponse:
    status = signup_status_of(request, user)
    # 계정이 남아 있으면 관리자가 고친 현재 값을, 거절돼 지워졌으면 신청 당시 값을 보여 준다.
    source = user if user is not None else request
    return ExternalSignupStatusResponse(
        signupRequestId=str(request.id),
        externalUserId=request.external_user_id,
        username=request.username,
        status=status,
        surname=source.surname,
        givenName=source.given_name,
        email=source.email,
        phone=source.phone,
        affiliation=source.affiliation,
        rejectionReason=request.rejection_reason if status == SIGNUP_REJECTED else None,
        deletionReason=user.deletion_reason if user is not None and status == SIGNUP_DELETED else None,
        reviewedAt=to_kst_iso_system(user.reviewed_at if user is not None else request.reviewed_at),
        createdAt=to_kst_iso_system(request.created_at) or "",
        updatedAt=to_kst_iso_system(user.updated_at if user is not None else request.updated_at) or "",
    )


def _find_by_idempotency_key(db: Session, source_system: str, key: str | None) -> ExternalSignupRequest | None:
    if not key:
        return None
    return db.scalar(select(ExternalSignupRequest).where(
        ExternalSignupRequest.source_system == source_system, ExternalSignupRequest.idempotency_key == key))


def _account_of(db: Session, request: ExternalSignupRequest) -> User | None:
    if request.user_id is None:
        return None
    return _matching_account(request, db.get(User, request.user_id))


def _matching_account(request: ExternalSignupRequest, user: User | None) -> User | None:
    """기록이 가리키는 계정이 정말 그 신청의 계정인지 아이디로 한 번 더 본다."""
    if request.rejected or user is None or user.username != request.username:
        return None
    return user

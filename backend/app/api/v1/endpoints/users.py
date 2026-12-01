import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.validation import fixed_validation_message_route
from app.db.session import get_user_db
from app.dependencies.auth import AdminUserDep
from app.dependencies.features import require_feature
from app.models.user import ApprovalStatus
from app.schemas.auth import MessageResponse
from app.schemas.user import (
    UserAdminRead, UserApprovalPatch, UserCreate, UserPasswordChange, UserProfilePatch, UserRead,
)
from app.services.lsc_sync import run_lsc_sync
from app.services.mail_service import mail_result_sentence, send_mail, signup_approved_mail, signup_rejected_mail
from app.services.user_service import (
    LDAP_PROFILE_FIELDS, approve_user, change_user_password, create_user, get_user_by_id, list_users,
    reject_user, update_user_profile,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["users"],
                   dependencies=[Depends(require_feature("signup", hidden=True))])
# 비밀번호가 실린 요청은 검증 오류에 입력값이 되돌아가지 않도록 고정 문구로 응답한다.
password_router = APIRouter(route_class=fixed_validation_message_route(
    "입력값을 확인해 주세요. 비밀번호는 8~128자이며 재확인과 같아야 합니다."))
UserDbDep = Annotated[Session, Depends(get_user_db)]


def _with_sync_result(done: str) -> MessageResponse:
    """Desk 로그인은 OpenLDAP 을 보므로 DB 변경 뒤 LSC 동기화를 실행한다. 실패해도 DB 변경은 유지한다."""
    sync = run_lsc_sync()
    if sync.skipped:
        return MessageResponse(message=f"{done} LSC 동기화는 비활성화되어 있어 실행하지 않았습니다.")
    if sync.ok:
        return MessageResponse(message=f"{done} LSC 동기화가 완료되었습니다.")
    return MessageResponse(message=f"{done} 다만 LSC 동기화에 실패했습니다. 수동 확인이 필요합니다. (사유: {sync.detail})")


@router.get("", response_model=list[UserAdminRead])
def read_users(
    _: AdminUserDep,
    db: UserDbDep,
    approval_status: ApprovalStatus | None = Query(default=None),
    q: str | None = Query(default=None, max_length=100),
    is_active: bool | None = Query(default=None),
) -> list[UserAdminRead]:
    return list_users(db, approval_status=approval_status, q=q, is_active=is_active)


@router.get("/{user_id}", response_model=UserAdminRead)
def read_user_detail(user_id: int, _: AdminUserDep, db: UserDbDep) -> UserAdminRead:
    user = get_user_by_id(db, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")
    return user


@router.patch("/{user_id}/approval", response_model=MessageResponse)
def patch_user_approval(user_id: int, payload: UserApprovalPatch, current_admin: AdminUserDep, db: UserDbDep) -> MessageResponse:
    try:
        if payload.status == ApprovalStatus.APPROVED:
            user = approve_user(db, user_id=user_id, reviewed_by=current_admin.username)
            # 승인 직후 LSC(OpenLDAP) 동기화 즉시 실행. 실패해도 승인은 유지하고 경고만 반환.
            sync = run_lsc_sync()
            if not sync.ok:
                # 계정이 아직 OpenLDAP 에 없어 로그인할 수 없으므로 승인 메일은 보내지 않는다.
                return MessageResponse(
                    message=f"신청은 승인되었으나 LSC 동기화에 실패했습니다. 수동 확인이 필요합니다. (사유: {sync.detail}) "
                            "승인 메일은 보내지 않았으니 계정 등록을 마친 뒤 신청자에게 직접 알려 주세요."
                )
            mail = send_mail(user.email, *signup_approved_mail(username=user.username, full_name=user.full_name))
            if sync.skipped:
                done = "신청이 승인되었습니다. LSC 동기화는 비활성화되어 있어 실행하지 않았습니다."
            else:
                done = "신청이 승인되고 LSC 동기화가 완료되었습니다."
            return MessageResponse(message=f"{done} {mail_result_sentence(mail)}")
        if payload.status == ApprovalStatus.REJECTED:
            # 거절하면 신청 레코드가 지워지므로 메일에 쓸 값을 먼저 꺼내 둔다.
            user = get_user_by_id(db, user_id)
            recipient = (user.email, user.username, user.full_name) if user else None
            reject_user(db, user_id=user_id)
            email, username, full_name = recipient
            mail = send_mail(email, *signup_rejected_mail(
                username=username, full_name=full_name, reason=payload.rejection_reason))
            return MessageResponse(message=f"신청이 반려되어 삭제되었습니다. {mail_result_sentence(mail)}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="지원하지 않는 상태입니다.")
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def create_new_user(payload: UserCreate, _: AdminUserDep, db: UserDbDep) -> UserRead:
    try:
        user = create_user(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return user


@router.patch("/{user_id}", response_model=MessageResponse)
def patch_user_profile(user_id: int, payload: UserProfilePatch, current_admin: AdminUserDep, db: UserDbDep) -> MessageResponse:
    try:
        changed = update_user_profile(db, user_id=user_id, changes=payload.model_dump(exclude_unset=True))
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if not changed:
        return MessageResponse(message="변경된 내용이 없습니다.")
    logger.info("Desk 사용자 정보 변경: user_id=%s 항목=%s 처리자=%s", user_id, sorted(changed), current_admin.username)
    if changed & LDAP_PROFILE_FIELDS:
        return _with_sync_result("사용자 정보가 변경되었습니다.")
    return MessageResponse(message="사용자 정보가 변경되었습니다.")


@password_router.put("/{user_id}/password", response_model=MessageResponse)
def put_user_password(user_id: int, payload: UserPasswordChange, current_admin: AdminUserDep, db: UserDbDep) -> MessageResponse:
    try:
        change_user_password(db, user_id=user_id, password=payload.password.get_secret_value())
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    logger.info("Desk 사용자 비밀번호 변경: user_id=%s 처리자=%s", user_id, current_admin.username)
    return _with_sync_result("비밀번호가 변경되었습니다.")


router.include_router(password_router)

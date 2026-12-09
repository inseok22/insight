import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.validation import fixed_validation_message_route
from app.db.session import get_user_db
from app.dependencies.auth import AdminDbDep, AdminUserDep
from app.dependencies.features import require_feature
from app.models.signup_request import ExternalSignupRequest
from app.models.user import ApprovalStatus, User
from app.schemas.auth import MessageResponse
from app.schemas.user import (
    UserAdminRead, UserApprovalPatch, UserCreate, UserDeleteRequest, UserDeleteResponse, UserPasswordChange,
    UserProfilePatch, UserRead,
)
from app.services.lsc_sync import run_lsc_sync
from app.services.mail_service import (
    account_deleted_mail, mail_result_sentence, send_mail, signup_approved_mail, signup_rejected_mail,
)
from app.services.resource_reservation_service import count_open_reservation_requests
from app.services.slurm_service import cancel_slurm_job, list_active_slurm_jobs_of_user, slurm_rest_configured
from app.services.user_service import (
    signup_origins,
    LDAP_PROFILE_FIELDS, approve_user, change_user_password, create_user, delete_user, get_user_by_id, list_users,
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
    users = list_users(db, approval_status=approval_status, q=q, is_active=is_active)
    origins = signup_origins(db, [user.id for user in users])
    return [_admin_read(user, origins.get(user.id)) for user in users]


@router.get("/{user_id}", response_model=UserAdminRead)
def read_user_detail(user_id: int, _: AdminUserDep, db: UserDbDep) -> UserAdminRead:
    user = get_user_by_id(db, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")
    return _admin_read(user, signup_origins(db, [user.id]).get(user.id))


def _admin_read(user: User, origin: ExternalSignupRequest | None) -> UserAdminRead:
    data = UserAdminRead.model_validate(user)
    # 계정 번호가 같아도 아이디가 다르면 그 계정의 신청 기록이 아니다.
    if origin is not None and origin.username == user.username:
        data.signup_source = origin.source_system
        data.external_user_id = origin.external_user_id
    return data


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
            reject_user(db, user_id=user_id, reason=payload.rejection_reason)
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


@router.post("/{user_id}/delete", response_model=UserDeleteResponse)
def delete_user_account(user_id: int, payload: UserDeleteRequest, current_admin: AdminUserDep, db: UserDbDep,
                        admin_db: AdminDbDep) -> UserDeleteResponse:
    """승인된 계정을 삭제한다. 정리되지 않은 예약이 있으면 거부하고, 끝나지 않은 작업은 확인을 받은 뒤 종료한다."""
    user = get_user_by_id(db, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")
    if user.approval_status != ApprovalStatus.APPROVED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="승인된 사용자만 삭제할 수 있습니다.")
    username = user.username

    open_requests = count_open_reservation_requests(admin_db, username)
    if open_requests:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"이 사용자의 자원 예약 {open_requests}건이 아직 정리되지 않았습니다. "
                   "자원 예약 화면에서 예약을 삭제하거나 신청을 거절한 뒤 다시 시도해 주세요.")

    # 작업이 도는 중에 계정이 사라지면 그 작업이 깨질 수 있어, 확인하지 못한 채로는 지우지 않는다.
    terminated = 0
    jobs_checked = slurm_rest_configured()
    if jobs_checked:
        jobs = list_active_slurm_jobs_of_user(username)
        if not jobs.success:
            logger.error("Desk 계정 삭제 중단: user=%s 작업 조회 실패 (%s)", username, jobs.error)
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                                detail="Slurm에서 이 사용자의 작업을 확인하지 못해 삭제하지 않았습니다. Slurm 연결을 확인해 주세요.")
        if jobs.job_ids and not payload.terminate_jobs:
            return UserDeleteResponse(
                success=False, active_job_count=len(jobs.job_ids),
                message=f"이 사용자의 작업 {len(jobs.job_ids)}개가 아직 끝나지 않았습니다.")
        for job_id in jobs.job_ids:
            cancelled = cancel_slurm_job(job_id)
            if not cancelled.success:
                logger.error("Desk 계정 삭제 중단: user=%s 작업 %s 종료 실패 (%s)", username, job_id, cancelled.error)
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"작업 {job_id}을(를) 종료하지 못해 계정을 삭제하지 않았습니다. (종료한 작업 {terminated}개)")
            terminated += 1

    try:
        user = delete_user(db, user_id=user_id, deleted_by=current_admin.username, reason=payload.reason)
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    logger.info("Desk 계정 삭제: user=%s uid=%s 종료한 작업=%s 처리자=%s", username, user.uid_number, terminated,
                current_admin.username)

    done = "계정이 삭제되었습니다."
    if terminated:
        done += f" 작업 {terminated}개를 종료했습니다."
    elif not jobs_checked:
        done += " Slurm 연동이 설정되지 않아 실행 중인 작업은 확인하지 않았습니다."
    result = _with_sync_result(done)
    mail = send_mail(user.email, *account_deleted_mail(username=username, full_name=user.full_name, reason=payload.reason))
    return UserDeleteResponse(
        success=True,
        message=f"{result.message} {mail_result_sentence(mail)} 홈 폴더는 지워지지 않으니 필요하면 직접 삭제해 주세요.")


router.include_router(password_router)

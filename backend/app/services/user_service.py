from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

UID_NUMBER_START = 10005  # LDAP uidNumber 시작값

from app.core.security import hash_password
from app.models.signup_request import ExternalSignupRequest
from app.models.user import ApprovalStatus, User
from app.schemas.user import UserCreate


def get_user_by_username(db: Session, username: str) -> User | None:
    stmt = select(User).where(User.username == username)
    return db.scalar(stmt)


def list_users(
    db: Session,
    *,
    approval_status: ApprovalStatus | None = None,
    q: str | None = None,
    is_active: bool | None = None,
) -> list[User]:
    stmt = select(User).order_by(User.id.asc())
    if approval_status is not None:
        stmt = stmt.where(User.approval_status == approval_status)
    if is_active is not None:
        stmt = stmt.where(User.is_active == is_active)
    if q:
        keyword = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.username.ilike(keyword),
                User.full_name.ilike(keyword),
                User.email.ilike(keyword),
            )
        )
    return list(db.scalars(stmt).all())


def signup_origins(db: Session, user_ids: list[int]) -> dict[int, ExternalSignupRequest]:
    """연동처 API 로 접수된 계정의 신청 기록을 계정 번호별로 돌려준다. Desk 에서 직접 가입한 계정은 빠진다."""
    if not user_ids:
        return {}
    requests = db.scalars(select(ExternalSignupRequest).where(ExternalSignupRequest.user_id.in_(user_ids)))
    return {request.user_id: request for request in requests}


def get_user_by_id(db: Session, user_id: int) -> User | None:
    stmt = select(User).where(User.id == user_id)
    return db.scalar(stmt)


def create_user(db: Session, payload: UserCreate, *, commit: bool = True) -> User:
    """commit=False 면 저장만 준비해 두고, 부르는 쪽이 다른 변경과 한 번에 확정한다."""
    existing = get_user_by_username(db, payload.username)
    if existing:
        if existing.approval_status == ApprovalStatus.DELETED:
            raise ValueError("삭제된 계정의 아이디는 다시 사용할 수 없습니다.")
        raise ValueError("이미 존재하는 사용자 아이디입니다.")

    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        surname=payload.surname,
        given_name=payload.given_name,
        full_name=f"{payload.surname}{payload.given_name}",  # 성+이름 (표시/검색용)
        group_name=payload.group_name,
        email=payload.email,
        phone=payload.phone,
        affiliation=payload.affiliation,
        is_active=False,
        approval_status=ApprovalStatus.PENDING,
    )
    db.add(user)
    if not commit:
        db.flush()
        return user
    db.commit()
    db.refresh(user)
    return user


def approve_user(db: Session, *, user_id: int, reviewed_by: str) -> User:
    user = get_user_by_id(db, user_id)
    if not user:
        raise LookupError("사용자를 찾을 수 없습니다.")
    if user.approval_status != ApprovalStatus.PENDING:
        raise ValueError("이미 처리된 신청입니다.")

    user.approval_status = ApprovalStatus.APPROVED
    user.is_active = False
    user.reviewed_at = datetime.now(timezone.utc)
    user.reviewed_by = reviewed_by
    user.rejection_reason = None
    # uidNumber 발급: 승인 순서대로 10005부터, 중복 없음 (이미 있으면 유지)
    if user.uid_number is None:
        current_max = db.scalar(select(func.max(User.uid_number)))
        user.uid_number = UID_NUMBER_START if current_max is None else current_max + 1
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def reject_user(db: Session, *, user_id: int, reason: str | None = None) -> None:
    user = get_user_by_id(db, user_id)
    if not user:
        raise LookupError("사용자를 찾을 수 없습니다.")
    if user.approval_status != ApprovalStatus.PENDING:
        raise ValueError("이미 처리된 신청입니다.")
    # 연동처가 접수한 신청이면 계정 행이 지워진 뒤에도 거절 결과를 조회할 수 있게 기록에 남긴다.
    for request in db.scalars(select(ExternalSignupRequest).where(ExternalSignupRequest.user_id == user.id)):
        request.user_id = None
        request.rejected = True
        # 거절된 신청자의 연락처는 더 쓸 일이 없으므로 남기지 않는다.
        request.phone = None
        request.rejection_reason = reason
        request.reviewed_at = datetime.now(timezone.utc)
    db.delete(user)
    db.commit()


# OpenLDAP 계정에 실려 있는 항목. 이 값이 바뀌면 LSC 동기화가 필요하다.
LDAP_PROFILE_FIELDS = frozenset({"surname", "given_name", "email"})


def _get_approved_user(db: Session, user_id: int) -> User:
    user = get_user_by_id(db, user_id)
    if not user:
        raise LookupError("사용자를 찾을 수 없습니다.")
    if user.approval_status != ApprovalStatus.APPROVED:
        raise ValueError("승인된 사용자만 수정할 수 있습니다.")
    return user


def update_user_profile(db: Session, *, user_id: int, changes: dict[str, str | None]) -> set[str]:
    """신상정보를 고치고 실제로 값이 바뀐 항목 이름을 돌려준다."""
    user = _get_approved_user(db, user_id)
    changed = {name for name, value in changes.items() if getattr(user, name) != value}
    for name in changed:
        setattr(user, name, changes[name])
    if changed & {"surname", "given_name"}:
        user.full_name = f"{user.surname or ''}{user.given_name or ''}"
    if changed:
        db.add(user)
        db.commit()
    return changed


# 삭제된 계정의 비밀번호 칸에 넣는 값. 어떤 해시 형식도 아니어서 무엇과도 일치하지 않는다.
DELETED_PASSWORD_HASH = "{DELETED}"


def delete_user(db: Session, *, user_id: int, deleted_by: str, reason: str) -> User:
    """승인된 계정을 삭제 상태로 바꾼다. 행은 남겨 uidNumber 와 아이디가 다시 발급되지 않게 한다.

    LSC 는 승인 상태인 계정만 읽으므로, 다음 동기화에서 OpenLDAP 계정이 지워진다.
    """
    user = _get_approved_user(db, user_id)
    user.approval_status = ApprovalStatus.DELETED
    user.is_active = False
    user.deleted_at = datetime.now(timezone.utc)
    user.deleted_by = deleted_by
    user.deletion_reason = reason
    # 더 쓸 일이 없는 값은 지운다. 이름·이메일·소속은 누구의 계정이었는지 알 수 있게 남긴다.
    user.password_hash = DELETED_PASSWORD_HASH
    user.phone = None
    user.birth_date = None
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def change_user_password(db: Session, *, user_id: int, password: str) -> User:
    user = _get_approved_user(db, user_id)
    user.password_hash = hash_password(password)
    db.add(user)
    db.commit()
    return user

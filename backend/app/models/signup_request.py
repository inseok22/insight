from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import UserBase


class ExternalSignupRequest(UserBase):
    """연동처(포탈)가 API 로 접수한 가입 신청의 기록.

    계정 자체는 users 표에 있다. 거절하면 users 행이 지워지므로, 연동처가 결과를 계속 조회할 수 있게
    누가 무엇을 신청했는지와 거절 결과를 여기에 따로 남긴다. 승인·삭제 상태는 users 행에서 읽는다.
    """
    __tablename__ = "external_signup_requests"
    __table_args__ = (
        UniqueConstraint("source_system", "idempotency_key", name="uq_external_signup_idempotency"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    source_system: Mapped[str] = mapped_column(String(50), index=True)
    external_user_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # users.id. 거절되면 그 행이 지워지므로 비운다.
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # 신청 당시 값. 계정이 남아 있는 동안에는 users 의 현재 값을 보여 준다.
    username: Mapped[str] = mapped_column(String(50), index=True)
    surname: Mapped[str | None] = mapped_column(String(50), nullable=True)
    given_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    affiliation: Mapped[str | None] = mapped_column(String(100), nullable=True)
    rejected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rejection_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

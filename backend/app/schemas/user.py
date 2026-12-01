from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_serializer, field_validator, model_validator

from app.models.user import ApprovalStatus
from app.utils.timezone import to_kst_iso_system

# LDAP uid / POSIX 계정명 규칙: 소문자로 시작, 소문자·숫자·-·_ 만, 3~32자
USERNAME_PATTERN = r"^[a-z][a-z0-9_-]{2,31}$"

# 그룹 라벨 → LDAP gidNumber 매핑 (현재는 tslurm만)
GROUP_GID_MAP: dict[str, int] = {"tslurm": 10002}
GroupName = Literal["tslurm"]

# Desk 비밀번호 정책: 가입과 변경에 같은 길이 제한을 쓴다. 이미 저장된 해시에는 소급하지 않는다.
DESK_PASSWORD_MIN_LENGTH = 8
DESK_PASSWORD_MAX_LENGTH = 128


class UserCreate(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN, max_length=50)
    password: str = Field(min_length=DESK_PASSWORD_MIN_LENGTH, max_length=DESK_PASSWORD_MAX_LENGTH)
    surname: str = Field(min_length=1, max_length=50)        # sn (성)
    given_name: str = Field(min_length=1, max_length=50)     # cn (이름)
    group_name: GroupName = "tslurm"                         # gidNumber 매핑
    email: str | None = Field(default=None, max_length=100)
    birth_date: str | None = Field(default=None, max_length=20)
    affiliation: str | None = Field(default=None, max_length=100)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    surname: str | None = None
    given_name: str | None = None
    full_name: str | None = None
    group_name: str | None = None
    uid_number: int | None = None
    email: str | None = None
    birth_date: str | None = None
    affiliation: str | None = None
    is_active: bool
    approval_status: ApprovalStatus
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_system_datetime(self, value: datetime) -> str | None:
        return to_kst_iso_system(value)


class UserAdminRead(UserRead):
    reviewed_at: datetime | None = None
    reviewed_by: str | None = None
    rejection_reason: str | None = None

    @field_serializer("reviewed_at")
    def serialize_reviewed_at(self, value: datetime | None) -> str | None:
        return to_kst_iso_system(value)


class UserApprovalPatch(BaseModel):
    status: ApprovalStatus
    rejection_reason: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def validate_rejection_reason(self) -> "UserApprovalPatch":
        if self.status == ApprovalStatus.APPROVED:
            self.rejection_reason = None
        elif self.rejection_reason is not None:
            # 반려 메일 본문에 들어가므로 앞뒤 공백을 떼고, 빈 값은 사유 없음으로 본다.
            self.rejection_reason = self.rejection_reason.strip() or None
        return self


class UserProfilePatch(BaseModel):
    """관리자가 고칠 수 있는 신상정보. 아이디·uidNumber·그룹은 받지 않는다(extra=forbid)."""
    model_config = ConfigDict(extra="forbid")

    surname: str | None = Field(default=None, min_length=1, max_length=50)
    given_name: str | None = Field(default=None, min_length=1, max_length=50)
    email: str | None = Field(default=None, max_length=100)
    birth_date: str | None = Field(default=None, max_length=20)
    affiliation: str | None = Field(default=None, max_length=100)

    @field_validator("*", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("email", "birth_date", "affiliation")
    @classmethod
    def blank_clears(cls, value: str | None) -> str | None:
        return value or None

    @model_validator(mode="after")
    def validate_changes(self) -> "UserProfilePatch":
        if not self.model_fields_set:
            raise ValueError("변경할 항목이 없습니다.")
        for name in ("surname", "given_name"):
            # 성·이름은 LDAP sn/cn 이라 비울 수 없다.
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError("성과 이름은 비울 수 없습니다.")
        return self


class UserPasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    password: SecretStr = Field(min_length=DESK_PASSWORD_MIN_LENGTH, max_length=DESK_PASSWORD_MAX_LENGTH)
    password_confirm: SecretStr

    @model_validator(mode="after")
    def validate_confirmation(self) -> "UserPasswordChange":
        if self.password.get_secret_value() != self.password_confirm.get_secret_value():
            raise ValueError("비밀번호가 일치하지 않습니다.")
        return self

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, field_serializer, field_validator, model_validator

from app.models.user import ApprovalStatus
from app.services.mail_service import valid_mail_address
from app.utils.timezone import to_kst_iso_system

# Desk 아이디(LDAP uid / POSIX 계정명) 규칙: 영문 소문자·숫자만, 3~20자. 숫자로만 된 이름이 UID 로 오인되지
# 않도록 첫 글자는 영문 소문자로 둔다. 새로 만드는 계정에만 적용하고 이미 있는 계정은 그대로 둔다.
USERNAME_PATTERN = r"^[a-z][a-z0-9]{2,19}$"

# 그룹 라벨 → LDAP gidNumber 매핑 (현재는 tslurm만)
GROUP_GID_MAP: dict[str, int] = {"tslurm": 10002}
GroupName = Literal["tslurm"]

# Desk 비밀번호 정책: 가입과 변경에 같은 길이 제한을 쓴다. 이미 저장된 해시에는 소급하지 않는다.
DESK_PASSWORD_MIN_LENGTH = 8
DESK_PASSWORD_MAX_LENGTH = 128

# 연락처는 휴대폰 번호만 받는다. 화면이 숫자만 받아도 이 모양으로 정리해 보낸다.
PHONE_PATTERN = r"^010-\d{4}-\d{4}$"
PHONE_MESSAGE = "연락처는 010-0000-0000 형식으로 입력해 주세요."
EMAIL_MESSAGE = "이메일 주소 형식이 올바르지 않습니다."


def clean_phone(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(PHONE_PATTERN, value):
        raise ValueError(PHONE_MESSAGE)
    return value


def clean_email(value: str) -> str:
    # 결과 메일을 실제로 보낼 수 있는 주소인지 발송 때와 같은 기준으로 본다.
    address = valid_mail_address(value)
    if not address:
        raise ValueError(EMAIL_MESSAGE)
    return address


Phone = Annotated[str, AfterValidator(clean_phone)]
Email = Annotated[str, Field(max_length=100), AfterValidator(clean_email)]


class UserCreate(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN, max_length=50)
    password: str = Field(min_length=DESK_PASSWORD_MIN_LENGTH, max_length=DESK_PASSWORD_MAX_LENGTH)
    surname: str = Field(min_length=1, max_length=50)        # sn (성)
    given_name: str = Field(min_length=1, max_length=50)     # cn (이름)
    group_name: GroupName = "tslurm"                         # gidNumber 매핑
    email: Email                                             # 승인·반려 결과를 받을 주소
    phone: Phone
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
    phone: str | None = None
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
    deleted_at: datetime | None = None
    deleted_by: str | None = None
    deletion_reason: str | None = None
    # 연동처 API 로 접수된 가입이면 그 연동처 이름(예: axportal)과 연동처의 회원 번호. Desk 화면에서 직접
    # 가입했거나 관리자가 만든 계정이면 둘 다 없다.
    signup_source: str | None = None
    external_user_id: str | None = None

    @field_serializer("reviewed_at", "deleted_at")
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


class UserDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(max_length=500)
    # 끝나지 않은 작업이 있을 때, 그 수를 확인한 관리자가 강제 종료까지 승인했는지.
    terminate_jobs: bool = False

    @field_validator("reason")
    @classmethod
    def reason_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("삭제 사유를 입력해 주세요.")
        return value


class UserDeleteResponse(BaseModel):
    success: bool
    message: str
    # 삭제를 멈추고 확인을 구할 때만 채운다: 끝나지 않은 작업 수.
    active_job_count: int | None = None


class UserProfilePatch(BaseModel):
    """관리자가 고칠 수 있는 신상정보. 아이디·uidNumber·그룹은 받지 않는다(extra=forbid)."""
    model_config = ConfigDict(extra="forbid")

    surname: str | None = Field(default=None, min_length=1, max_length=50)
    given_name: str | None = Field(default=None, min_length=1, max_length=50)
    email: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=20)
    affiliation: str | None = Field(default=None, max_length=100)

    @field_validator("*", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("email", "affiliation")
    @classmethod
    def blank_clears(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str | None) -> str | None:
        return clean_email(value) if value else None

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str | None) -> str | None:
        # 연락처는 필수 항목이라 빈 값으로 지울 수 없다.
        if value is None:
            raise ValueError(PHONE_MESSAGE)
        return clean_phone(value)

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

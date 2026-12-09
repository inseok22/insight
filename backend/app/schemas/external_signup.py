from pydantic import BaseModel


class ExternalSignupAcceptedResponse(BaseModel):
    accepted: bool
    signupRequestId: str
    status: str
    message: str
    duplicated: bool | None = None


class ExternalSignupStatusResponse(BaseModel):
    """연동처에 돌려주는 가입 신청 상태. 비밀번호와 처리한 관리자 이름은 담지 않는다."""
    signupRequestId: str
    externalUserId: str | None
    username: str
    status: str
    surname: str | None
    givenName: str | None
    email: str | None
    phone: str | None
    affiliation: str | None
    rejectionReason: str | None
    deletionReason: str | None
    reviewedAt: str | None
    createdAt: str
    updatedAt: str


class ExternalSignupStatusListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ExternalSignupStatusResponse]

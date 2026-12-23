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


class ExternalSignupDecisionResponse(ExternalSignupStatusResponse):
    """승인·거절 API 의 응답. 조회와 같은 항목에 처리 결과 두 가지를 더한다."""
    # 승인일 때 클러스터 계정 등록(LDAP 동기화) 결과: DONE, FAILED, SKIPPED(동기화를 쓰지 않는 구성). 거절이면 null.
    accountSync: str | None
    message: str


class ExternalSignupStatusListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ExternalSignupStatusResponse]

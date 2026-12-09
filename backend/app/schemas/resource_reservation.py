from pydantic import BaseModel


class TdResourceReservationResponse(BaseModel):
    accepted: bool
    requestId: str
    status: str
    validationStatus: str
    message: str
    duplicated: bool | None = None


class ExternalReservationStatusResponse(BaseModel):
    """연동처에 돌려주는 예약 요청 상태. 관리자 메모·처리자·Slurm 원본 응답은 담지 않는다."""
    requestId: str
    externalTicketId: str | None
    status: str
    validationStatus: str
    validationMessages: list[str]
    title: str | None
    requesterUsername: str | None
    notificationEmail: str | None
    notificationStatus: str | None
    partitionType: str | None
    slurmPartition: str | None
    requestedCpuCores: int | None
    requestedMemoryGb: int | None
    requestedGpuNodes: int | None
    requestedGpuCount: int | None = None
    requestedDiskGb: int | None = None
    startAt: str | None
    endAt: str | None
    durationMinutes: int | None
    slurmReservationName: str | None
    # Slurm 예약 생성이 실패했을 때 slurmrestd 가 돌려준 errors[].error 문구(예: "Requested nodes are busy").
    # 신청자에게 그대로 보여 줄 수 있는 부분만 담고, 응답 원문은 담지 않는다.
    slurmFailureMessage: str | None = None
    rejectionReason: str | None
    cancellationReason: str | None
    approvedAt: str | None
    rejectedAt: str | None
    cancelledAt: str | None
    createdAt: str
    updatedAt: str


class ExternalReservationStatusListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ExternalReservationStatusResponse]


class ReservationAuditLogResponse(BaseModel):
    action: str
    actor: str
    message: str
    createdAt: str


class ResourceReservationRequestResponse(BaseModel):
    id: str
    # 접수한 곳. Desk 웹훅은 OOD, 연동처 API 는 그 연동처 이름(예: axportal).
    sourceSystem: str | None = None
    externalTicketId: str
    status: str
    validationStatus: str
    validationMessages: list[str]
    title: str
    detail: str
    requesterUsername: str
    requesterEmail: str | None
    partitionType: str | None
    slurmPartition: str | None
    requestedCpuCores: int | None
    requestedMemoryGb: int | None
    requestedGpuNodes: int | None
    requestedGpuCount: int | None = None
    requestedDiskGb: int | None = None
    startAt: str | None
    endAt: str | None
    durationText: str
    durationMinutes: int | None
    slurmReservationName: str | None
    slurmPayloadPreview: object | None
    adminMemo: str | None
    rejectionReason: str | None
    approvedBy: str | None
    approvedAt: str | None
    rejectedBy: str | None
    rejectedAt: str | None
    cancellationReason: str | None
    cancelledBy: str | None
    cancelledAt: str | None
    cancelledJobCount: int | None
    slurmError: str | None
    notificationStatus: str | None
    notificationError: str | None
    createdAt: str
    updatedAt: str
    auditLogs: list[ReservationAuditLogResponse]


class ResourceReservationRequestListResponse(BaseModel):
    generatedAt: str
    items: list[ResourceReservationRequestResponse]


class ResourceReservationApproveRequest(BaseModel):
    adminMemo: str | None = None


class ResourceReservationRejectRequest(BaseModel):
    rejectionReason: str


class ResourceReservationCancelRequest(BaseModel):
    cancellationReason: str
    # 예약 안에 끝나지 않은 작업이 있을 때, 그 작업을 강제 종료해도 된다는 관리자의 확인.
    terminateJobs: bool = False


class ResourceReservationRetryRequest(BaseModel):
    adminMemo: str | None = None


class ResourceReservationActionResponse(BaseModel):
    success: bool
    status: str
    requestId: str
    message: str
    slurmReservationName: str | None = None
    slurmError: str | None = None
    # 취소를 막고 있는(확인이 필요한) 작업 수, 또는 취소하면서 종료한 작업 수.
    activeJobCount: int | None = None


class SlurmReservationItem(BaseModel):
    id: str
    reservationName: str
    displayStatus: str
    source: str
    externalTicketId: str | None
    title: str
    requesterUsername: str
    requesterEmail: str | None
    users: list[str]
    partitionType: str
    slurmPartition: str
    startAt: str
    endAt: str
    durationText: str
    cpuCores: int | None
    memoryGb: int | None
    gpuNodeCount: int | None
    # GPU 장 수. Insight 요청이면 신청 값, 아니면 Slurm TRES 의 gres/gpu.
    gpuCount: int | None = None
    nodeList: str | None
    tres: str | None
    comment: str | None
    slurmExists: bool
    insightRequestExists: bool
    # 화면에서 취소할 수 있는(Insight 가 만들어 아직 유효한) 예약일 때만 채운다.
    insightRequestId: str | None = None
    lastSyncedAt: str | None


class SlurmReservationListResponse(BaseModel):
    generatedAt: str
    items: list[SlurmReservationItem]

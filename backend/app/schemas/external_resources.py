from pydantic import BaseModel


class ResourceAmount(BaseModel):
    total: int
    allocated: int
    idle: int


class ExternalPartitionResources(BaseModel):
    name: str
    reservable: bool
    state: str
    nodeCount: int
    cpus: ResourceAmount
    memoryGb: ResourceAmount
    gpus: ResourceAmount


class ExternalNodeResources(BaseModel):
    name: str
    partitions: list[str]
    states: list[str]
    cpus: ResourceAmount
    memoryGb: ResourceAmount
    gpus: ResourceAmount
    gpuType: str | None


class ExternalResourcesResponse(BaseModel):
    generatedAt: str
    partitions: list[ExternalPartitionResources]
    nodes: list[ExternalNodeResources]


class ExternalReservationSlot(BaseModel):
    """예약 한 건이 차지한 시간대와 자원. 다른 연동처의 예약은 이름과 요청 번호를 비운다."""
    partition: str
    nodeList: str | None
    startAt: str
    endAt: str
    state: str
    cpus: int | None
    gpus: int | None
    mine: bool
    requestId: str | None
    reservationName: str | None


class ExternalReservationSlotsResponse(BaseModel):
    generatedAt: str
    items: list[ExternalReservationSlot]

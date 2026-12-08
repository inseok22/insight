# TSlurm Insight 자원 예약 연동 API 정의서 (v1)

- 문서 기준: 2026-12-03, Insight 번들 `2026-12-01-r12`
- 대상: 포탈 등 Insight에 자원 예약을 요청하고 결과를 조회하는 외부 시스템(이하 "연동처")

## 1. 개요

연동처가 예약 요청을 보내면 Insight 관리자가 화면에서 승인하거나 거절합니다. 승인되면 Slurm에 예약이 만들어지고, 처리 결과는 신청자 이메일로 발송됩니다. 연동처는 조회 API로 진행 상태를 확인합니다.

| 번호 | 호출 | 내용 |
|---|---|---|
| 1 | `POST /api/external/v1/resource-reservation-requests` | 예약 요청 접수 |
| 2 | `GET /api/external/v1/resource-reservation-requests/{requestId}` | 요청 하나의 상태 조회 |
| 3 | `GET /api/external/v1/resource-reservation-requests` | 자기 요청 목록 조회 |

- Insight가 연동처를 호출하는 일(콜백, 웹훅)은 없습니다. 결과는 조회 API로 확인합니다.
- 연동처는 예약을 직접 승인·거절·삭제할 수 없습니다. 이 처리는 Insight 관리자만 합니다.

## 2. 공통 사항

### 2.1 접속

| 항목 | 값 |
|---|---|
| 기본 주소 | `https://<Insight 주소>:8443` |
| 통신 | HTTPS만 사용, 포트 8443 하나 |
| 본문 형식 | `application/json`, UTF-8 |
| 시간 표기 | 한국 표준시(KST), ISO 8601 (`2026-12-10T09:00:00+09:00`) |

Insight 서버 인증서는 사설 인증기관으로 발급됩니다. 연동처는 전달받은 CA 인증서(`ca.crt`)를 신뢰 목록에 등록해 검증합니다. 인증서 검증을 끄는 방식은 권장하지 않습니다.

### 2.2 인증

연동처마다 API 키를 하나씩 발급합니다. 모든 호출에 아래 헤더 중 하나를 넣습니다.

```
X-API-Key: <발급받은 키>
```

```
Authorization: Bearer <발급받은 키>
```

- 키로 연동처가 식별됩니다. 본문에 `sourceSystem`을 넣어도 무시되고, 키에 등록된 연동처 이름이 출처가 됩니다.
- 연동처는 자기가 접수한 요청만 조회할 수 있습니다. 다른 연동처의 요청은 `404`로 응답합니다.
- 키는 별도 경로로 전달하며, 유출이 의심되면 Insight 운영자에게 교체를 요청합니다.

### 2.3 오류 응답

오류는 HTTP 상태 코드와 `detail` 문구로 응답합니다.

```json
{ "detail": "API 키가 올바르지 않습니다." }
```

| 코드 | 경우 |
|---|---|
| `400` | 본문이 JSON이 아니거나 JSON 객체가 아님, `notificationEmail`이 없거나 형식이 틀림 |
| `401` | 인증 헤더가 없음 |
| `403` | API 키가 틀림, 또는 이 Insight에서 자원 예약 기능이 꺼져 있음 |
| `404` | 해당 요청이 없거나 다른 연동처의 요청임 |
| `422` | 경로·질의 값이 형식에 맞지 않음(`requestId`가 숫자가 아님, `status` 값이 목록에 없음 등). 이때 `detail`은 배열입니다. |

## 3. 예약 요청 접수

`POST /api/external/v1/resource-reservation-requests`

### 3.1 요청 본문

| 항목 | 형식 | 필수 | 설명 |
|---|---|---|---|
| `externalTicketId` | 문자열 | 권장 | 연동처의 요청 번호. Slurm 예약 이름으로 쓰이므로 영문·숫자·`-`·`_`·`.`만 권장합니다(그 밖의 글자는 `_`로 바뀝니다). |
| `idempotencyKey` | 문자열 | 선택 | 중복 접수 방지 키. 3.3 참조. |
| `requesterUsername` | 문자열 | 필수 | 예약을 쓸 사용자의 클러스터 계정 아이디(Desk 로그인 아이디). |
| `notificationEmail` | 문자열 | **필수** | 처리 결과를 받을 이메일 주소 하나. 없거나 형식이 틀리면 `400`으로 거절됩니다. |
| `title` | 문자열 | 필수 | 요청 제목. 관리자 화면과 결과 메일에 표시됩니다. |
| `detail` | 문자열 | 선택 | 요청 설명. |
| `partitionLabel` | 문자열 | 필수 | 자원 유형. `GPU`, `General`, `BigMem` 중 하나, 또는 Insight에 설정된 Slurm 파티션 이름(대소문자 무관). |
| `requestedCpuCores` | 정수 | **필수** | 논리 CPU 수. 1 이상. 없거나 0이면 검증 오류("CPU 코어 수를 입력해야 합니다.")로 접수되고 Slurm으로 보내지 않습니다. |
| `requestedMemoryGb` | 정수 또는 문자열 | **필수** | 메모리(GB). 1 이상. `30`과 `"30G"`를 모두 받습니다. 없거나 0이면 검증 오류("메모리를 입력해야 합니다."). |
| `requestedGpuCount` | 정수 | 선택 | GPU 장 수. 0 이상, 없으면 0으로 봅니다. |
| `requestedDiskGb` | 정수 또는 문자열 | 선택 | 디스크(GB). 0 이상. `100`과 `"100G"`를 모두 받습니다. 없거나 0이면 디스크 쿼터를 걸지 않습니다. |
| `requestedGpuNodes` | 정수 | 사용 안 함 | 예전 형식의 GPU 노드 수. 받아서 저장만 하고 예약에는 쓰지 않습니다. 예약은 늘 노드 1대로 만듭니다. |
| `schedule.year` | 정수 | 필수 | 시작 연도. |
| `schedule.month` | 정수 | 필수 | 시작 월(1~12). |
| `schedule.day` | 정수 | 필수 | 시작 일. |
| `schedule.hour` | 정수 | 필수 | 시작 시(0~23). |
| `schedule.minute` | 정수 | 필수 | 시작 분(0~59). |
| `schedule.durationText` | 문자열 | 필수 | 사용 기간. 일(`d`)과 시간(`h`) 단위만 씁니다. 예: `4h`, `2d`, `2d 4h`. 분 단위(`90m`)는 받지 않습니다. |

- 시작 시각은 한국 표준시로 해석합니다.
- 숫자 항목은 숫자와 숫자 문자열(`"1"`)을 모두 받습니다.

### 3.2 요청 예

```bash
curl --cacert ca.crt -X POST "https://<Insight 주소>:8443/api/external/v1/resource-reservation-requests" \
  -H "X-API-Key: <발급받은 키>" -H "Content-Type: application/json" \
  -d '{
    "externalTicketId": "AX-2026-000123",
    "idempotencyKey": "AX-2026-000123",
    "requesterUsername": "user3",
    "notificationEmail": "user3@example.com",
    "title": "LLM 학습용 GPU 예약",
    "detail": "12월 2주차 학습",
    "partitionLabel": "GPU",
    "requestedCpuCores": 16,
    "requestedGpuCount": 1,
    "requestedMemoryGb": "30G",
    "requestedDiskGb": "100G",
    "schedule": { "year": 2026, "month": 12, "day": 10, "hour": 9, "minute": 0, "durationText": "2d 4h" }
  }'
```

### 3.3 응답

HTTP `200`

| 항목 | 형식 | 설명 |
|---|---|---|
| `accepted` | 불리언 | 접수 여부. `200` 응답에서는 항상 `true`. |
| `requestId` | 문자열 | Insight가 붙인 요청 번호. 조회에 씁니다. |
| `status` | 문자열 | 요청 상태(5장 참조). |
| `validationStatus` | 문자열 | `OK` 또는 `ERROR`. |
| `message` | 문자열 | 안내 문구. |
| `duplicated` | 불리언 | 이미 접수된 요청일 때만 `true`로 나옵니다. |

```json
{
  "accepted": true,
  "requestId": "1",
  "status": "PENDING_APPROVAL",
  "validationStatus": "OK",
  "message": "자원 예약 요청이 접수되었습니다."
}
```

**`accepted: true`가 승인을 뜻하지는 않습니다.** 접수만 된 것이며, 아래 두 경우를 구분해야 합니다.

- **검증 오류**: 이메일 이외의 항목이 빠졌거나 형식이 틀리면 요청은 저장되지만 `status`가 `VALIDATION_FAILED`, `validationStatus`가 `ERROR`로 나옵니다. 이 요청은 승인될 수 없습니다. 원인은 단건 조회의 `validationMessages`에 있습니다. 고쳐서 다시 보낼 때는 **새 `externalTicketId`와 새 `idempotencyKey`**를 써야 합니다.
- **중복 접수**: 같은 연동처가 같은 `externalTicketId` 또는 같은 `idempotencyKey`로 다시 보내면 새로 만들지 않고 기존 요청을 돌려주며 `duplicated: true`가 붙습니다. 본문이 달라도 기존 내용은 바뀌지 않습니다. 통신 오류로 응답을 못 받았을 때 같은 값으로 다시 보내도 안전합니다.

`notificationEmail`이 없거나 틀리면 저장하지 않고 거절합니다.

```json
{ "detail": "notificationEmail은 필수이며 올바른 이메일 주소여야 합니다." }
```

## 4. 상태 조회

### 4.1 단건 조회

`GET /api/external/v1/resource-reservation-requests/{requestId}`

```bash
curl --cacert ca.crt -H "X-API-Key: <발급받은 키>" \
  "https://<Insight 주소>:8443/api/external/v1/resource-reservation-requests/1"
```

HTTP `200`

| 항목 | 형식 | 설명 |
|---|---|---|
| `requestId` | 문자열 | Insight 요청 번호. |
| `externalTicketId` | 문자열 또는 null | 연동처가 보낸 요청 번호. |
| `status` | 문자열 | 요청 상태(5장). |
| `validationStatus` | 문자열 | `OK` 또는 `ERROR`. |
| `validationMessages` | 문자열 배열 | 검증 오류 사유. 오류가 없으면 빈 배열. |
| `title` | 문자열 또는 null | 요청 제목. |
| `requesterUsername` | 문자열 또는 null | 예약 사용자 아이디. |
| `notificationEmail` | 문자열 또는 null | 결과를 받을 이메일 주소. |
| `notificationStatus` | 문자열 또는 null | 결과 메일 발송 결과(4.3). |
| `partitionType` | 문자열 또는 null | `GPU`, `GENERAL`, `BIGMEM`. |
| `slurmPartition` | 문자열 또는 null | 예약이 걸리는 Slurm 파티션 이름. |
| `requestedCpuCores` | 정수 또는 null | 요청 CPU 코어 수. |
| `requestedMemoryGb` | 정수 또는 null | 요청 메모리(GB). |
| `requestedGpuNodes` | 정수 또는 null | 예전 형식의 GPU 노드 수. 새 요청에서는 null. |
| `requestedGpuCount` | 정수 또는 null | 요청 GPU 장 수. |
| `requestedDiskGb` | 정수 또는 null | 요청 디스크(GB). |
| `startAt` | 문자열 또는 null | 예약 시작 시각(KST). |
| `endAt` | 문자열 또는 null | 예약 종료 시각(KST). |
| `durationMinutes` | 정수 또는 null | 사용 기간(분). |
| `slurmReservationName` | 문자열 또는 null | Slurm 예약 이름. `status`가 `SLURM_RESERVED`일 때만 나옵니다. |
| `slurmFailureMessage` | 문자열 또는 null | Slurm 예약 생성이 실패했을 때 Slurm이 돌려준 사유(예: `Requested nodes are busy` — 고를 자원이 없음). `SLURM_APPLY_FAILED`일 때만 나오며 신청자에게 그대로 보여 줄 수 있습니다. |
| `rejectionReason` | 문자열 또는 null | 거절 사유. `REJECTED`일 때만 나옵니다. |
| `cancellationReason` | 문자열 또는 null | 예약 삭제(회수) 사유. `CANCELLED`일 때만 나옵니다. |
| `approvedAt` | 문자열 또는 null | 승인 시각. |
| `rejectedAt` | 문자열 또는 null | 거절 시각. |
| `cancelledAt` | 문자열 또는 null | 예약 삭제 시각. |
| `createdAt` | 문자열 | 접수 시각. |
| `updatedAt` | 문자열 | 마지막 변경 시각. |

```json
{
  "requestId": "1",
  "externalTicketId": "AX-2026-000123",
  "status": "SLURM_RESERVED",
  "validationStatus": "OK",
  "validationMessages": [],
  "title": "LLM 학습용 GPU 예약",
  "requesterUsername": "user3",
  "notificationEmail": "user3@example.com",
  "notificationStatus": "SENT",
  "partitionType": "GPU",
  "slurmPartition": "gpu",
  "requestedCpuCores": 16,
  "requestedMemoryGb": 30,
  "requestedGpuNodes": null,
  "requestedGpuCount": 1,
  "requestedDiskGb": 100,
  "startAt": "2026-12-10T09:00:00+09:00",
  "endAt": "2026-12-12T13:00:00+09:00",
  "durationMinutes": 3120,
  "slurmReservationName": "AX-2026-000123",
  "slurmFailureMessage": null,
  "rejectionReason": null,
  "cancellationReason": null,
  "approvedAt": "2026-12-02T16:10:05+09:00",
  "rejectedAt": null,
  "cancelledAt": null,
  "createdAt": "2026-12-02T15:38:24+09:00",
  "updatedAt": "2026-12-02T16:10:07+09:00"
}
```

사용자는 `slurmReservationName`을 작업 제출 때 지정해 예약 자원을 씁니다(예: `sbatch --reservation=AX-2026-000123 ...`).

관리자 메모, 처리한 관리자 이름, Slurm 오류 원문, 메일 서버 오류 원문은 응답에 포함되지 않습니다.

### 4.2 목록 조회

`GET /api/external/v1/resource-reservation-requests`

| 질의 값 | 형식 | 기본값 | 설명 |
|---|---|---|---|
| `externalTicketId` | 문자열 | 없음 | 이 번호와 일치하는 요청만. |
| `status` | 문자열 | 없음 | 이 상태의 요청만. 5장의 값 중 하나. |
| `limit` | 정수 | 50 | 한 번에 받을 개수(1~100). |
| `offset` | 정수 | 0 | 건너뛸 개수. |

최근 접수한 요청부터 나옵니다.

```bash
curl --cacert ca.crt -H "X-API-Key: <발급받은 키>" \
  "https://<Insight 주소>:8443/api/external/v1/resource-reservation-requests?status=SLURM_RESERVED&limit=20"
```

HTTP `200`

```json
{
  "total": 2,
  "limit": 20,
  "offset": 0,
  "items": [ { "requestId": "2", "...": "단건 조회와 같은 항목" } ]
}
```

`total`은 조건에 맞는 전체 개수입니다.

### 4.3 결과 메일 (`notificationEmail`, `notificationStatus`)

Insight는 아래 경우에 `notificationEmail`로 메일을 보냅니다.

| 경우 | 메일 내용 |
|---|---|
| 요청이 접수됨(`PENDING_APPROVAL`) | 접수 확인: 제목, 신청 자원, 기간 |
| 승인되어 Slurm 예약이 만들어짐 | 예약 이름, 파티션, 기간 |
| 거절됨 | 거절 사유 |
| 만들어진 예약이 삭제(회수)됨 | 삭제 사유, 강제 종료된 작업 수 |

| `notificationStatus` | 의미 |
|---|---|
| `null` | 아직 메일을 보낼 일이 없었음(승인 대기 등). |
| `SENT` | 메일 서버에 전달함. |
| `FAILED` | 발송 실패. 예약 처리 자체는 그대로 유효합니다. 관리자가 다시 보낼 수 있습니다. |
| `SKIPPED` | 이 Insight에 메일 발송이 꺼져 있거나 주소가 없어 보내지 않음. |

- `notificationStatus`는 가장 최근 결과 메일(승인·거절·삭제)의 발송 결과입니다. 접수 확인 메일은 이 값에 반영되지 않습니다.
- 접수 확인 메일은 검증 오류가 있는 요청(`VALIDATION_FAILED`)과 중복 접수에는 보내지 않습니다.
- `SENT`는 메일 서버가 받아 줬다는 뜻이며, 수신함 도착까지 보장하지는 않습니다.
- 메일 수신 여부와 관계없이, 처리 결과의 기준은 조회 API의 `status`입니다.

## 5. 요청 상태

| `status` | 의미 | 이후 변화 |
|---|---|---|
| `PENDING_APPROVAL` | 접수됨. 관리자 승인 대기. | 승인 또는 거절 |
| `VALIDATION_FAILED` | 접수됐지만 내용에 오류가 있어 승인할 수 없음. | 거절만 가능. 고쳐서 새 번호로 다시 접수. |
| `APPLYING_TO_SLURM` | 승인되어 Slurm 예약을 만드는 중. 보통 수 초. | 예약 완료 또는 생성 실패 |
| `SLURM_RESERVED` | Slurm 예약이 만들어짐. `slurmReservationName` 사용 가능. | 관리자가 삭제하면 `CANCELLED` |
| `SLURM_APPLY_FAILED` | 승인했지만 Slurm 예약 생성에 실패함(자원·기간 충돌, 없는 계정 등). | 관리자가 다시 시도하거나 거절 |
| `REJECTED` | 거절됨. `rejectionReason` 참조. | 끝 |
| `CANCELLED` | 만들어진 예약을 관리자가 삭제해 자원을 회수함. `cancellationReason` 참조. | 끝 |

```
접수 ─┬─ PENDING_APPROVAL ─┬─ 승인 ─ APPLYING_TO_SLURM ─┬─ SLURM_RESERVED ─ (삭제) ─ CANCELLED
      │                    │                            └─ SLURM_APPLY_FAILED ─ (재시도 / 거절)
      │                    └─ 거절 ─ REJECTED
      └─ VALIDATION_FAILED ─ 거절 ─ REJECTED
```

- 예약 기간이 끝나도 `status`는 `SLURM_RESERVED`로 남습니다. 종료 여부는 `endAt`으로 판단합니다.
- `REJECTED`와 `CANCELLED`는 더 바뀌지 않습니다.

## 6. 연동 시 권장 사항

1. 접수 응답의 `requestId`를 저장하고, `validationStatus`가 `ERROR`이면 바로 단건 조회로 `validationMessages`를 확인합니다.
2. 접수 때 `idempotencyKey`를 항상 넣습니다. 응답을 받지 못했으면 같은 값으로 다시 보냅니다.
3. 상태는 `REJECTED`, `CANCELLED`가 되거나 `endAt`이 지날 때까지 주기적으로 조회합니다. 승인은 사람이 하므로 1~5분 간격이면 충분합니다. `SLURM_RESERVED` 이후에도 `CANCELLED`로 바뀔 수 있으니 조회를 멈추지 않습니다.
4. `requesterUsername`은 클러스터에 실제로 있는 계정이어야 합니다. 접수 때는 확인하지 않으며, 없는 계정이면 승인 뒤 `SLURM_APPLY_FAILED`가 됩니다.
5. 과거 시각의 예약도 접수는 되지만 Slurm 예약 생성 단계에서 실패할 수 있습니다. 시작 시각은 현재 이후로 보냅니다.

## 7. 변경 이력

| 날짜 | 내용 |
|---|---|
| 2026-12-01 | v1 최초 제공(접수, 단건·목록 조회). |
| 2026-12-02 | 접수 확인 메일 추가. `notificationEmail` 필수화(없으면 `400`), 조회 응답에 `notificationEmail`·`notificationStatus` 추가, 상태 `CANCELLED`와 `cancellationReason`·`cancelledAt` 추가. |

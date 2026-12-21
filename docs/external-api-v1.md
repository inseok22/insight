# TSlurm Insight 자원 예약 연동 API 정의서 (v1.3)

- 문서 기준: 2026-12-21. v1.3에서 더한 승인·거절 API(3.4, 5.4)는 납품용 docx(v1.2)에 아직 없습니다. 납품용 문서는 `TSlurm Insight 자원 예약 연동 API 정의서 v1.2.docx`이며, 이 파일은 같은 내용을 코드 옆에 둔 것입니다(화면 예시 장은 docx에만 있습니다). 납품용 docx는 받는 쪽이 아는 말로 적습니다: 이 파일의 "연동처"는 "AX 포털", "Insight"는 "GPU 자원관리 솔루션", "Desk"는 "사용자 웹 화면(TSlurmDesk)"입니다.
- 대상: 포탈 등 Insight에 가입과 자원 예약을 신청하고 결과와 자원 현황을 조회하는 외부 시스템(이하 "연동처")

## 1. 개요

연동처는 이 API로 클러스터 계정 가입 신청, 자원 예약 신청, 자원 현황 조회를 합니다. 가입 신청과 예약 신청은 Insight 관리자가 화면에서 승인하거나 거절하며, 승인 권한을 받은 연동처는 자기가 접수한 신청을 API로도 승인·거절할 수 있습니다(3.4, 5.4). 가입이 승인되면 클러스터 계정이 만들어지고, 예약이 승인되면 Slurm에 예약이 만들어집니다. 처리 결과는 신청자 이메일로 발송되며, 연동처는 조회 API로 진행 상태를 확인합니다.

| 번호 | 호출 | 내용 |
|---|---|---|
| 1 | `POST /api/external/v1/signup-requests` | 가입 신청 접수 |
| 2 | `GET /api/external/v1/signup-requests/{signupRequestId}` | 가입 신청 하나의 상태 조회 |
| 3 | `GET /api/external/v1/signup-requests` | 자기 가입 신청 목록 조회 |
| 4 | `POST /api/external/v1/resource-reservation-requests` | 예약 요청 접수 |
| 5 | `GET /api/external/v1/resource-reservation-requests/{requestId}` | 예약 요청 하나의 상태 조회 |
| 6 | `GET /api/external/v1/resource-reservation-requests` | 자기 예약 요청 목록 조회 |
| 7 | `GET /api/external/v1/resources` | 파티션·노드 자원 현황 조회 |
| 8 | `GET /api/external/v1/reservations` | 예약 현황 조회 |
| 9 | `POST /api/external/v1/signup-requests/{signupRequestId}/approve` | 가입 승인 (승인 권한 필요) |
| 10 | `POST /api/external/v1/signup-requests/{signupRequestId}/reject` | 가입 거절 (승인 권한 필요) |
| 11 | `POST /api/external/v1/resource-reservation-requests/{requestId}/approve` | 예약(장비 할당) 승인 (승인 권한 필요) |
| 12 | `POST /api/external/v1/resource-reservation-requests/{requestId}/reject` | 예약(장비 할당) 거절 (승인 권한 필요) |

- Insight가 연동처를 호출하는 일(콜백, 웹훅)은 없습니다. 결과는 조회 API로 확인합니다.
- 승인·거절 API(9~12)는 Insight 운영자가 승인 권한을 준 연동처만 쓸 수 있고, 자기가 접수한 신청만 처리할 수 있습니다. 권한이 없는 연동처는 `403`을 받습니다. 관리자 화면에서의 승인·거절은 그대로 할 수 있으며, 먼저 처리한 쪽의 결과가 남습니다.
- 만들어진 예약의 회수(삭제)와 계정 삭제는 API로 할 수 없습니다. 이 처리는 Insight 관리자만 합니다.
- 가입이 승인된 아이디가 클러스터 계정입니다. Desk 로그인, Slurm 작업 제출, 예약 요청의 `requesterUsername`에 모두 이 아이디를 씁니다.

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
- 연동처는 자기가 접수한 가입 신청과 예약 요청만 조회할 수 있습니다. 다른 연동처의 것은 `404`로 응답합니다.
- 키는 별도 경로로 전달하며, 유출이 의심되면 Insight 운영자에게 교체를 요청합니다.

### 2.3 오류 응답

오류는 HTTP 상태 코드와 `detail` 문구로 응답합니다.

```json
{ "detail": "API 키가 올바르지 않습니다." }
```

| 코드 | 경우 |
|---|---|
| `400` | 본문이 JSON이 아니거나 JSON 객체가 아님, 가입 신청의 항목이 빠졌거나 형식이 틀림, 예약 요청의 `notificationEmail`이 없거나 형식이 틀림, 거절 요청의 `rejectionReason`이 없거나 255자를 넘음 |
| `401` | 인증 헤더가 없음 |
| `403` | API 키가 틀림, 이 Insight에서 해당 기능(가입, 자원 예약)이 꺼져 있음, 또는 승인 권한이 없는 연동처가 승인·거절을 호출함 |
| `404` | 해당 요청이 없거나 다른 연동처의 요청임 |
| `409` | 가입 신청의 아이디가 이미 있거나 삭제된 계정의 아이디임. 승인·거절에서는 이미 처리된 신청이거나 검증 오류가 있는 예약 요청임 |
| `422` | 경로·질의 값이 형식에 맞지 않음(`requestId`가 숫자가 아님, `status` 값이 목록에 없음 등). 이때 `detail`은 배열입니다. |
| `502` | Slurm에서 자원 현황을 읽지 못함(7장). 잠시 후 다시 조회합니다. |

## 3. 가입 신청

클러스터를 쓰려면 클러스터 계정이 있어야 합니다. 연동처가 사용자의 가입 신청을 보내면 Insight 관리자(또는 승인 권한을 받은 연동처, 3.4)가 승인하고, 승인되면 계정이 만들어집니다(LDAP 계정, 홈 디렉터리, Slurm 사용자 등록).

### 3.1 가입 신청 접수

`POST /api/external/v1/signup-requests`

| 항목 | 형식 | 필수 | 설명 |
|---|---|---|---|
| `externalUserId` | 문자열 | 권장 | 연동처의 회원 번호나 아이디. 조회할 때 이 값으로 찾을 수 있습니다. 100자 이하. |
| `idempotencyKey` | 문자열 | 선택 | 중복 접수 방지 키. 같은 값으로 다시 보내면 기존 신청을 돌려줍니다. |
| `username` | 문자열 | 필수 | 만들 클러스터 계정 아이디. 영문 소문자로 시작하는 3~20자의 영문 소문자와 숫자. |
| `password` | 문자열 | 필수 | Desk 로그인 비밀번호. 8~128자. |
| `surname` | 문자열 | 필수 | 성. 50자 이하. |
| `givenName` | 문자열 | 필수 | 이름. 50자 이하. |
| `email` | 문자열 | 필수 | 가입 결과를 받을 이메일 주소. 100자 이하. |
| `phone` | 문자열 | 필수 | 휴대폰 번호. `010-0000-0000` 형식. |
| `affiliation` | 문자열 | 선택 | 소속. 100자 이하. |

- 비밀번호는 HTTPS로만 전달되고 Insight에는 해시로만 저장됩니다. 어떤 응답에도 나오지 않습니다. 연동처도 이 값을 저장하거나 로그에 남기지 않기를 권장합니다.
- 연동처 로그인과 Desk 로그인은 별개입니다. 가입 후 Desk 비밀번호 변경은 Insight 관리자에게 요청합니다.
- `username`은 가입 후 바꿀 수 없습니다.
- `username`에는 연동처(AX 포털)의 아이디를 그대로 넣고, 사용자가 따로 입력하지 않게 합니다. 두 시스템의 아이디가 같아야 사용자가 혼동하지 않습니다. 연동처의 아이디가 위 규칙에 맞지 않는 경우의 처리 방법은 연동 전에 협의합니다.

```bash
curl --cacert ca.crt -X POST "https://<Insight 주소>:8443/api/external/v1/signup-requests" \
  -H "X-API-Key: <발급받은 키>" -H "Content-Type: application/json" \
  -d '{
    "externalUserId": "AX-USER-0001",
    "idempotencyKey": "AX-USER-0001-signup",
    "username": "user3",
    "password": "<비밀번호>",
    "surname": "홍",
    "givenName": "길동",
    "email": "user3@example.com",
    "phone": "010-1234-5678",
    "affiliation": "AX연구소"
  }'
```

HTTP `200`

| 항목 | 형식 | 설명 |
|---|---|---|
| `accepted` | 불리언 | 접수 여부. `200` 응답에서는 항상 `true`. |
| `signupRequestId` | 문자열 | Insight가 붙인 가입 신청 번호. 조회에 씁니다. |
| `status` | 문자열 | 가입 상태(3.3 참조). |
| `message` | 문자열 | 안내 문구. |
| `duplicated` | 불리언 | 이미 접수된 신청일 때만 `true`로 나옵니다. |

```json
{
  "accepted": true,
  "signupRequestId": "1",
  "status": "PENDING",
  "message": "가입 신청이 접수되었습니다."
}
```

**`accepted: true`가 승인을 뜻하지는 않습니다.** 접수만 된 것이며, 승인 여부는 조회로 확인합니다. 아래 경우는 접수되지 않습니다.

- **형식 오류**: 항목이 빠졌거나 형식이 틀리면 저장하지 않고 `400`으로 거절합니다. 비밀번호가 들어 있는 요청이라 입력값을 되돌려 주지 않고 고정 문구로 응답합니다.
- **아이디 중복**: 이미 있는 아이디이거나 삭제된 계정의 아이디이면 `409`로 거절합니다. 다른 아이디로 다시 신청합니다.
- **중복 접수**: 같은 연동처가 같은 `idempotencyKey`로 다시 보내면 새로 만들지 않고 기존 신청을 돌려주며 `duplicated: true`가 붙습니다.

```json
{ "detail": "이미 존재하는 사용자 아이디입니다." }
```

### 3.2 가입 상태 조회

`GET /api/external/v1/signup-requests/{signupRequestId}`

HTTP `200`

| 항목 | 형식 | 설명 |
|---|---|---|
| `signupRequestId` | 문자열 | Insight 가입 신청 번호. |
| `externalUserId` | 문자열 또는 null | 연동처가 보낸 회원 번호. |
| `username` | 문자열 | 클러스터 계정 아이디. |
| `status` | 문자열 | 가입 상태(3.3). |
| `surname` | 문자열 | 성. |
| `givenName` | 문자열 | 이름. |
| `email` | 문자열 | 가입 결과를 받는 이메일 주소. |
| `phone` | 문자열 또는 null | 휴대폰 번호. 거절되거나 계정이 삭제되면 null. |
| `affiliation` | 문자열 또는 null | 소속. |
| `rejectionReason` | 문자열 또는 null | 거절 사유. `REJECTED`일 때만 나옵니다. |
| `deletionReason` | 문자열 또는 null | 계정 삭제 사유. `DELETED`일 때만 나옵니다. |
| `reviewedAt` | 문자열 또는 null | 승인 또는 거절 시각. |
| `createdAt` | 문자열 | 접수 시각. |
| `updatedAt` | 문자열 | 마지막 변경 시각. |

비밀번호와 처리한 관리자 이름은 응답에 포함되지 않습니다.

목록은 `GET /api/external/v1/signup-requests`로 조회합니다. 최근 접수한 신청부터 나오며, 응답 형식은 예약 요청 목록(5.2)과 같습니다.

| 질의 값 | 형식 | 기본값 | 설명 |
|---|---|---|---|
| `externalUserId` | 문자열 | 없음 | 이 회원 번호와 일치하는 신청만. |
| `username` | 문자열 | 없음 | 이 아이디와 일치하는 신청만. |
| `status` | 문자열 | 없음 | 이 상태의 신청만. 3.3의 값 중 하나. |
| `limit` | 정수 | 50 | 한 번에 받을 개수(1~100). |
| `offset` | 정수 | 0 | 건너뛸 개수. |

### 3.3 가입 상태와 결과 메일

| `status` | 의미 | 이후 변화 |
|---|---|---|
| `PENDING` | 접수됨. 관리자 승인 대기. | 승인 또는 거절 |
| `APPROVED` | 승인되어 클러스터 계정이 만들어짐. 이 아이디로 Desk 로그인과 예약 신청을 할 수 있음. | 관리자가 계정을 삭제하면 `DELETED` |
| `REJECTED` | 거절됨. `rejectionReason` 참조. | 끝. 같은 아이디로 새로 신청할 수 있음. |
| `DELETED` | 승인됐던 계정을 관리자가 삭제함. `deletionReason` 참조. | 끝. 이 아이디는 다시 쓸 수 없음. |

Insight는 가입 신청이 접수됐을 때, 승인됐을 때, 거절됐을 때, 계정이 삭제됐을 때 가입 신청의 `email`로 메일을 보냅니다.

- 승인 직후 계정 등록(LDAP 동기화)이 실패하면 승인 메일을 보내지 않고 운영자가 수동으로 등록합니다. 이 동안 `status`는 `APPROVED`이지만 로그인이 되지 않을 수 있습니다.
- 메일 수신 여부와 관계없이, 처리 결과의 기준은 조회 API의 `status`입니다.

### 3.4 가입 승인·거절

승인 권한을 받은 연동처가 자기가 접수한, 아직 처리되지 않은(`PENDING`) 가입 신청을 처리합니다. Insight 관리자 화면의 승인·거절과 같은 처리이고 결과 메일도 같게 나갑니다.

`POST /api/external/v1/signup-requests/{signupRequestId}/approve` — 본문 없음

`POST /api/external/v1/signup-requests/{signupRequestId}/reject`

| 항목 | 형식 | 필수 | 설명 |
|---|---|---|---|
| `rejectionReason` | 문자열 | **필수** | 거절 사유. 255자 이하. 신청자에게 가는 메일에 그대로 들어갑니다. |

```bash
curl --cacert ca.crt -X POST -H "X-API-Key: <발급받은 키>" \
  "https://<Insight 주소>:8443/api/external/v1/signup-requests/12/approve"
```

HTTP `200`. 가입 상태 조회(3.2)와 같은 항목에 아래 두 항목이 더해집니다.

| 항목 | 형식 | 설명 |
|---|---|---|
| `accountSync` | 문자열 또는 null | 승인일 때 클러스터 계정 등록(LDAP 동기화) 결과. `DONE`: 등록 완료. `FAILED`: 등록 실패, 운영자가 수동으로 등록합니다. `SKIPPED`: 이 Insight가 계정 등록을 직접 하지 않는 구성. 거절이면 null. |
| `message` | 문자열 | 처리 결과 안내 문구. |

```json
{
  "signupRequestId": "12",
  "externalUserId": "AX-USER-1",
  "username": "user3",
  "status": "APPROVED",
  "surname": "홍",
  "givenName": "길동",
  "email": "user3@example.com",
  "phone": "010-1234-5678",
  "affiliation": "AX연구소",
  "rejectionReason": null,
  "deletionReason": null,
  "reviewedAt": "2026-12-21T11:30:00+09:00",
  "createdAt": "2026-12-21T11:20:00+09:00",
  "updatedAt": "2026-12-21T11:30:00+09:00",
  "accountSync": "DONE",
  "message": "가입 신청이 승인되었습니다."
}
```

- 승인은 계정 등록까지 한 번에 하므로 응답에 수 초에서 수십 초가 걸릴 수 있습니다. 1분 안에 응답이 오지 않으면 연결이 끊길 수 있으며, 이때는 다시 호출하지 말고 조회 API로 상태를 확인합니다.
- `accountSync`가 `FAILED`여도 `status`는 `APPROVED`입니다. 계정 등록이 끝날 때까지 로그인과 예약이 되지 않을 수 있습니다.
- 이미 승인·거절된 신청은 `409`, 없거나 다른 연동처의 신청은 `404`, 승인 권한이 없으면 `403`입니다.
- 거절하면 같은 아이디로 새로 신청할 수 있습니다(새 `idempotencyKey` 필요).

## 4. 예약 요청 접수

`POST /api/external/v1/resource-reservation-requests`

### 4.1 요청 본문

| 항목 | 형식 | 필수 | 설명 |
|---|---|---|---|
| `externalTicketId` | 문자열 | 권장 | 연동처의 요청 번호. Slurm 예약 이름으로 쓰이므로 영문·숫자·`-`·`_`·`.`만 권장합니다(그 밖의 글자는 `_`로 바뀝니다). |
| `idempotencyKey` | 문자열 | 선택 | 중복 접수 방지 키. 4.3 참조. |
| `requesterUsername` | 문자열 | 필수 | 예약을 쓸 사용자의 클러스터 계정 아이디. 가입이 승인된 계정이어야 합니다. |
| `notificationEmail` | 문자열 | **필수** | 처리 결과를 받을 이메일 주소 하나. 없거나 형식이 틀리면 `400`으로 거절됩니다. |
| `title` | 문자열 | 필수 | 요청 제목. 관리자 화면과 결과 메일에 표시됩니다. |
| `detail` | 문자열 | 선택 | 요청 설명. |
| `partitionLabel` | 문자열 | 필수 | 예약할 Slurm 파티션 이름. 자원 현황 조회(7.1)에서 `reservable`이 `true`인 파티션의 `name`을 넣습니다(대소문자 무관). 이전 값 `GPU`, `General`, `BigMem`도 받으며 기본 예약 파티션으로 처리합니다. |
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

### 4.2 요청 예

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
    "partitionLabel": "axlab_H200_8",
    "requestedCpuCores": 16,
    "requestedGpuCount": 1,
    "requestedMemoryGb": "30G",
    "requestedDiskGb": "100G",
    "schedule": { "year": 2026, "month": 12, "day": 10, "hour": 9, "minute": 0, "durationText": "2d 4h" }
  }'
```

### 4.3 응답

HTTP `200`

| 항목 | 형식 | 설명 |
|---|---|---|
| `accepted` | 불리언 | 접수 여부. `200` 응답에서는 항상 `true`. |
| `requestId` | 문자열 | Insight가 붙인 요청 번호. 조회에 씁니다. |
| `status` | 문자열 | 요청 상태(6장 참조). |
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

- **검증 오류**: 이메일 이외의 항목이 빠졌거나 형식이 틀리면, 또는 `requesterUsername`이 승인된 계정이 아니면 요청은 저장되지만 `status`가 `VALIDATION_FAILED`, `validationStatus`가 `ERROR`로 나옵니다. 이 요청은 승인될 수 없습니다. 원인은 단건 조회의 `validationMessages`에 있습니다. 고쳐서 다시 보낼 때는 **새 `externalTicketId`와 새 `idempotencyKey`**를 써야 합니다.
- **중복 접수**: 같은 연동처가 같은 `externalTicketId` 또는 같은 `idempotencyKey`로 다시 보내면 새로 만들지 않고 기존 요청을 돌려주며 `duplicated: true`가 붙습니다. 본문이 달라도 기존 내용은 바뀌지 않습니다. 통신 오류로 응답을 못 받았을 때 같은 값으로 다시 보내도 안전합니다.

`notificationEmail`이 없거나 틀리면 저장하지 않고 거절합니다.

```json
{ "detail": "notificationEmail은 필수이며 올바른 이메일 주소여야 합니다." }
```

## 5. 예약 상태 조회

### 5.1 단건 조회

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
| `status` | 문자열 | 요청 상태(6장). |
| `validationStatus` | 문자열 | `OK` 또는 `ERROR`. |
| `validationMessages` | 문자열 배열 | 검증 오류 사유. 오류가 없으면 빈 배열. |
| `title` | 문자열 또는 null | 요청 제목. |
| `requesterUsername` | 문자열 또는 null | 예약 사용자 아이디. |
| `notificationEmail` | 문자열 또는 null | 결과를 받을 이메일 주소. |
| `notificationStatus` | 문자열 또는 null | 결과 메일 발송 결과(5.3). |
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

관리자 메모, 처리한 관리자 이름, Slurm 응답 원문, 메일 서버 오류 원문은 응답에 포함되지 않습니다. Slurm 예약 생성이 실패했을 때는 Slurm이 돌려준 사유 문구만 `slurmFailureMessage`로 제공합니다.

### 5.2 목록 조회

`GET /api/external/v1/resource-reservation-requests`

| 질의 값 | 형식 | 기본값 | 설명 |
|---|---|---|---|
| `externalTicketId` | 문자열 | 없음 | 이 번호와 일치하는 요청만. |
| `status` | 문자열 | 없음 | 이 상태의 요청만. 6장의 값 중 하나. |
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

### 5.3 결과 메일 (`notificationEmail`, `notificationStatus`)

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

### 5.4 예약(장비 할당) 승인·거절

승인 권한을 받은 연동처가 자기가 접수한 예약 요청을 처리합니다. Insight 관리자 화면의 승인·거절과 같은 처리이고 결과 메일도 같게 나갑니다.

`POST /api/external/v1/resource-reservation-requests/{requestId}/approve` — 본문 없음

`POST /api/external/v1/resource-reservation-requests/{requestId}/reject`

| 항목 | 형식 | 필수 | 설명 |
|---|---|---|---|
| `rejectionReason` | 문자열 | **필수** | 거절 사유. 255자 이하. 신청자에게 가는 메일에 그대로 들어갑니다. |

```bash
curl --cacert ca.crt -X POST -H "X-API-Key: <발급받은 키>" \
  "https://<Insight 주소>:8443/api/external/v1/resource-reservation-requests/29/approve"
```

```bash
curl --cacert ca.crt -X POST -H "X-API-Key: <발급받은 키>" -H "Content-Type: application/json" \
  -d '{"rejectionReason":"장비 점검 기간"}' \
  "https://<Insight 주소>:8443/api/external/v1/resource-reservation-requests/29/reject"
```

HTTP `200`. 응답은 단건 조회(5.1)와 같은 형식이며 처리 뒤의 상태가 담깁니다.

- 승인하면 그 자리에서 Slurm 예약을 만듭니다. 성공하면 `status`가 `SLURM_RESERVED`이고 `slurmReservationName`이 나옵니다.
- **Slurm이 예약을 거절해도 HTTP `200`입니다.** 이때 `status`는 `SLURM_APPLY_FAILED`이고 사유는 `slurmFailureMessage`에 있습니다. 이 요청은 다시 승인할 수 없으므로, 거절한 뒤 조건을 고쳐 새 번호로 접수합니다(다시 시도는 Insight 관리자 화면에서만 할 수 있습니다).
- 승인은 `PENDING_APPROVAL` 상태의 요청만, 거절은 `PENDING_APPROVAL`·`VALIDATION_FAILED`·`SLURM_APPLY_FAILED` 상태의 요청만 할 수 있습니다. 그 밖의 상태와 검증 오류가 있는 요청의 승인은 `409`입니다.
- 없거나 다른 연동처·Desk가 접수한 요청은 `404`, 승인 권한이 없으면 `403`입니다.
- 만들어진 예약의 회수(삭제)는 API로 할 수 없습니다.

## 6. 예약 요청 상태

| `status` | 의미 | 이후 변화 |
|---|---|---|
| `PENDING_APPROVAL` | 접수됨. 관리자 승인 대기. | 승인 또는 거절 |
| `VALIDATION_FAILED` | 접수됐지만 내용에 오류가 있어 승인할 수 없음. | 거절만 가능. 고쳐서 새 번호로 다시 접수. |
| `APPLYING_TO_SLURM` | 승인되어 Slurm 예약을 만드는 중. 보통 수 초. | 예약 완료 또는 생성 실패 |
| `SLURM_RESERVED` | Slurm 예약이 만들어짐. `slurmReservationName` 사용 가능. | 관리자가 삭제하면 `CANCELLED` |
| `SLURM_APPLY_FAILED` | 승인했지만 Slurm 예약 생성에 실패함(그 시간대에 쓸 수 있는 자원이 없음, 없는 계정 등). 사유는 `slurmFailureMessage` 참조. | 관리자가 다시 시도하거나 거절 |
| `REJECTED` | 거절됨. `rejectionReason` 참조. | 끝 |
| `CANCELLED` | 만들어진 예약을 관리자가 삭제해 자원을 회수함. `cancellationReason` 참조. | 끝 |

```
접수 ─┬─ PENDING_APPROVAL ─┬─ 승인 ─ APPLYING_TO_SLURM ─┬─ SLURM_RESERVED ─ (삭제) ─ CANCELLED
      │                    │                            └─ SLURM_APPLY_FAILED ─ (재시도 / 거절)
      │                    └─ 거절 ─ REJECTED
      └─ VALIDATION_FAILED ─ 거절 ─ REJECTED
```

- 예약 기간이 끝나면 자원은 자동으로 회수됩니다. `status`는 `SLURM_RESERVED`로 남으므로 종료 여부는 `endAt`으로 판단합니다.
- 관리자는 사용 중인 예약도 회수할 수 있습니다. 이때 그 예약으로 실행 중인 작업은 종료되고 `status`가 `CANCELLED`가 됩니다.
- `REJECTED`와 `CANCELLED`는 더 바뀌지 않습니다.

## 7. 자원 현황 조회

Slurm이 관리하는 파티션과 노드의 자원 현황, 예약 현황을 조회합니다. 조회 시점의 값이며, 신청 화면에서 예약할 수 있는 자원과 시간대를 안내하는 데 씁니다.

### 7.1 파티션·노드 현황

`GET /api/external/v1/resources`

| 항목 | 형식 | 설명 |
|---|---|---|
| `generatedAt` | 문자열 | 조회 시각(KST). |
| `partitions[].name` | 문자열 | Slurm 파티션 이름. |
| `partitions[].reservable` | 불리언 | 이 API로 예약할 수 있는 파티션이면 `true`. 예약 요청의 `partitionLabel`에 이 파티션의 `name`을 넣습니다. |
| `partitions[].state` | 문자열 | 파티션 상태. `UP`이면 작업을 받을 수 있습니다. |
| `partitions[].nodeCount` | 정수 | 파티션에 속한 노드 수. |
| `partitions[].cpus` | 객체 | 논리 CPU 수. `total`(전체), `allocated`(사용 중), `idle`(지금 쓸 수 있는 수). |
| `partitions[].memoryGb` | 객체 | 메모리(GB). `total`, `allocated`, `idle`. |
| `partitions[].gpus` | 객체 | GPU 수(장). `total`, `allocated`, `idle`. |
| `nodes[].name` | 문자열 | 노드 이름. |
| `nodes[].partitions` | 문자열 배열 | 노드가 속한 파티션 이름. |
| `nodes[].states` | 문자열 배열 | Slurm 노드 상태. `IDLE`, `MIXED`, `ALLOCATED`, `RESERVED`, `DRAIN`, `DOWN` 등. |
| `nodes[].cpus` | 객체 | 논리 CPU 수. `total`, `allocated`, `idle`. |
| `nodes[].memoryGb` | 객체 | 메모리(GB). `total`, `allocated`, `idle`. |
| `nodes[].gpus` | 객체 | GPU 수(장). `total`, `allocated`, `idle`. |
| `nodes[].gpuType` | 문자열 또는 null | GPU 종류(예: `h200`). GPU가 없는 노드는 null. |

```json
{
  "generatedAt": "2026-12-08T10:00:00+09:00",
  "partitions": [
    {
      "name": "axlab_H200_8",
      "reservable": true,
      "state": "UP",
      "nodeCount": 1,
      "cpus": { "total": 128, "allocated": 20, "idle": 108 },
      "memoryGb": { "total": 2000, "allocated": 30, "idle": 1970 },
      "gpus": { "total": 8, "allocated": 1, "idle": 7 }
    }
  ],
  "nodes": [
    {
      "name": "gpu01",
      "partitions": ["axlab_H200_8"],
      "states": ["MIXED"],
      "cpus": { "total": 128, "allocated": 20, "idle": 108 },
      "memoryGb": { "total": 2000, "allocated": 30, "idle": 1970 },
      "gpus": { "total": 8, "allocated": 1, "idle": 7 },
      "gpuType": "h200"
    }
  ]
}
```

- `allocated`는 지금 실행 중인 작업이 쓰는 양입니다. 아직 시작하지 않은 예약은 반영되지 않으므로, 특정 시간대에 쓸 수 있는지는 예약 현황(7.2)과 함께 판단합니다.
- `idle`에는 `DOWN`·`DRAIN` 상태인 노드의 자원이 들어가지 않습니다.
- 현황은 참고용입니다. 조회 때 비어 있어도 승인 시점에 다른 작업이 쓰고 있으면 Slurm 예약 생성이 실패할 수 있습니다(`SLURM_APPLY_FAILED`).
- Slurm에서 현황을 읽지 못하면 `502`로 응답합니다.

### 7.2 예약 현황

`GET /api/external/v1/reservations`

| 항목 | 형식 | 설명 |
|---|---|---|
| `generatedAt` | 문자열 | 조회 시각(KST). |
| `items[].partition` | 문자열 | 예약이 걸린 Slurm 파티션 이름. |
| `items[].nodeList` | 문자열 또는 null | 예약이 잡은 노드. |
| `items[].startAt` | 문자열 | 예약 시작 시각(KST). |
| `items[].endAt` | 문자열 | 예약 종료 시각(KST). |
| `items[].state` | 문자열 | `UPCOMING`(시작 전) 또는 `RUNNING`(진행 중). |
| `items[].cpus` | 정수 또는 null | 예약된 CPU 수. |
| `items[].gpus` | 정수 또는 null | 예약된 GPU 수(장). |
| `items[].mine` | 불리언 | 이 연동처가 접수한 요청으로 만들어진 예약이면 `true`. |
| `items[].requestId` | 문자열 또는 null | 예약 요청 번호. `mine`이 `true`일 때만 나옵니다. |
| `items[].reservationName` | 문자열 또는 null | Slurm 예약 이름. `mine`이 `true`일 때만 나옵니다. |

- 끝난 예약은 나오지 않습니다. 시작 시각이 빠른 예약부터 나옵니다.
- 다른 연동처나 관리자가 만든 예약은 시간대와 자원만 보여 주고, 예약 이름과 사용자는 보여 주지 않습니다.

## 8. 연동 시 권장 사항

1. 사용자가 클러스터를 처음 쓸 때 가입 신청을 먼저 보내고, 가입 `status`가 `APPROVED`가 된 뒤에 예약 신청을 받습니다. 승인 전 아이디로 보낸 예약 요청은 검증 오류가 됩니다.
2. 접수 응답의 `signupRequestId`와 `requestId`를 저장합니다. 예약 접수 응답의 `validationStatus`가 `ERROR`이면 바로 단건 조회로 `validationMessages`를 확인합니다.
3. 접수 때 `idempotencyKey`를 항상 넣습니다. 응답을 받지 못했으면 같은 값으로 다시 보냅니다.
4. 가입 상태는 `APPROVED`나 `REJECTED`가 될 때까지, 예약 상태는 `REJECTED`, `CANCELLED`가 되거나 `endAt`이 지날 때까지 주기적으로 조회합니다. 승인은 사람이 하므로 1~5분 간격이면 충분합니다. `SLURM_RESERVED` 이후에도 `CANCELLED`로 바뀔 수 있으니 조회를 멈추지 않습니다.
5. 예약 신청 화면에서는 자원 현황과 예약 현황을 보여 주고, `partitionLabel`에는 `reservable`이 `true`인 파티션 이름을 넣습니다. 자원 현황은 30초 이상 간격을 두고 조회합니다.
6. 과거 시각의 예약도 접수는 되지만 Slurm 예약 생성 단계에서 실패할 수 있습니다. 시작 시각은 현재 이후로 보냅니다.
7. 예약이 승인되면 사용자는 Desk에 로그인해 `slurmReservationName`을 지정해 작업을 제출합니다. 예약 이름을 지정하지 않은 작업은 예약 자원을 쓰지 못합니다.
8. 승인·거절 API를 쓰는 연동처는 호출 응답의 `status`로 결과를 바로 확인합니다. 응답을 받지 못했으면 다시 호출하지 말고 먼저 조회 API로 상태를 확인합니다(이미 처리됐으면 `409`가 나옵니다). 관리자 화면에서도 처리할 수 있으므로 주기적 조회는 그대로 둡니다.

## 9. 변경 이력

| 날짜 | 내용 |
|---|---|
| 2026-12-01 | v1 최초 제공(접수, 단건·목록 조회). |
| 2026-12-02 | 접수 확인 메일 추가. `notificationEmail` 필수화(없으면 `400`), 조회 응답에 `notificationEmail`·`notificationStatus` 추가, 상태 `CANCELLED`와 `cancellationReason`·`cancelledAt` 추가. |
| 2026-12-03 | 연동 흐름도와 자원 예약 화면 예시 추가(docx). |
| 2026-12-08 | v1.2. 가입 신청 API(3장)와 자원 현황 조회 API(7장) 추가. 예약 요청 본문 변경: `requestedCpuCores`·`requestedMemoryGb` 필수, `requestedGpuCount`·`requestedDiskGb` 추가, `requestedGpuNodes` 사용 중지, `partitionLabel`에 Slurm 파티션 이름 사용, `requesterUsername`은 승인된 계정만. 예약 조회 응답에 `requestedGpuCount`·`requestedDiskGb`·`slurmFailureMessage` 추가. 오류 코드 `409`·`502` 추가. |
| 2026-12-21 | v1.3. 승인 권한을 받은 연동처용 가입 승인·거절(3.4), 예약 승인·거절(5.4) API 추가. 권한은 Insight 설정(`EXTERNAL_API_APPROVERS`)으로 주며 기본은 꺼져 있음. 오류 코드 `400`·`403`·`409`에 해당 경우 추가. |

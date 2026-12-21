# HPC / LLM 납품 설정

2026-11-26 Insight 납품: `MONITORING_SCOPE=insight`는 GPU/Server/Job/Power를 활성화하고 제품명은 TSlurm Insight, 첫 화면은 `/ops/server`입니다.
Network는 `SNMP_URL`이 있을 때만, 가입신청·승인 관리는 `SIGNUP_ENABLED=true`일 때만, 자원예약은 `RESOURCE_RESERVATIONS_ENABLED=true`일 때만 메뉴·직접 경로·API가 함께 열립니다.
가입 비밀번호 저장 방식은 `DESK_PASSWORD_SCHEME`(기본 `ssha`, 선택 `argon2`)로 고르며 DB 스키마는 그대로입니다.
2026-12-01 외부 연동 API: `/api/external/v1/resource-reservation-requests`에 접수(POST)와 상태 조회(GET 단건·목록)를 추가했습니다. `EXTERNAL_API_KEYS=이름=키,...`로 연동처별 키를 두고, 키로 정해진 이름을 `sourceSystem`으로 강제해 연동처끼리 서로의 요청을 보거나 중복 방지 키가 겹치지 않게 합니다. 기존 `/api/external/td/`와 `TD_API_KEY`는 변경 없이 유지하며 `resource_reservations` 기능 가드를 함께 씁니다. DB 스키마 변경은 없습니다.
2026-12-01 결과 메일: `MAIL_ENABLED=true`와 `SMTP_*`, `MAIL_FROM`을 넣으면 가입신청·자원예약의 승인/반려 결과를 신청자에게 메일로 보냅니다(표준 smtplib, 새 의존성 없음, 기본 꺼짐). 실패해도 처리는 유지하고 자원예약은 `notification_status`에 결과를 남기며 `POST /api/admin/resource/reservation-requests/{id}/resend-notification`으로 다시 보냅니다. DB 스키마 변경은 없습니다.
2026-12-01 Desk 사용자 관리: `signup` 기능 아래에 `/ops/users` 화면과 `PATCH /api/v1/users/{id}`(성·이름·이메일·연락처·소속), `PUT /api/v1/users/{id}/password`를 추가했습니다. 승인된 사용자만 대상이며 아이디·UID·그룹은 바꿀 수 없습니다. 가입과 변경 비밀번호는 8~128자이고, 비밀번호가 실린 요청의 검증 오류는 입력값 없이 고정 문구로 응답합니다. LDAP에 실리는 값이 바뀌면 승인 때와 같은 LSC 명령을 실행하며, 기존 계정 갱신 여부는 현장 lsc.xml 설정에 달려 있습니다.
2026-12-02 연락처·이메일 필수: 가입신청의 생년월일을 연락처(`phone`, `010-0000-0000`)로 바꾸고 이메일과 함께 필수로 했습니다. `desk_users.users`에 `phone VARCHAR(20)` 열이 기동 때 자동으로 추가되며(DB 스키마 변경), 그 시점의 기존 계정에는 `010-1234-5678`을 한 번 채웁니다. `birth_date` 열은 남기되 쓰지 않습니다. `/api/external/v1` 접수는 `notificationEmail`이 없거나 형식이 틀리면 400으로 거절하고, 조회 응답에 `notificationEmail`·`notificationStatus`를 추가했으며 목록 `status` 필터에 `CANCELLED`를 받습니다. `/api/external/td/`는 접수를 유지하고 주소 형식 오류를 검증 실패로 남깁니다.
2026-12-02 접수 확인 메일: 가입신청과 자원예약 요청(`/api/external/td`, `/api/external/v1`)이 새로 접수되면 신청자에게 접수 메일을 보냅니다. 응답 뒤에 백그라운드로 보내 접수 처리에 영향을 주지 않으며, 검증 오류·중복 접수에는 보내지 않고 `notification_status`에도 남기지 않습니다. `MAIL_ENABLED=false`면 보내지 않습니다. DB 스키마 변경은 없습니다.
2026-12-02 Desk 계정 삭제: `POST /api/v1/users/{id}/delete`(사유 필수)와 사용자 관리의 계정 삭제를 추가했습니다(`signup` 기능 가드). 행을 지우지 않고 `approval_status='deleted'`로 남겨 UID와 아이디가 재발급되지 않게 하며, `desk_users.users`에 `deleted_at`·`deleted_by`·`deletion_reason` 열과 ENUM 값 `deleted`가 기동 때 추가됩니다(DB 스키마 변경). 정리되지 않은 자원 예약이 있으면 409로 거부하고, 끝나지 않은 Slurm 작업은 수를 알린 뒤 `terminate_jobs=true`로 다시 요청해야 종료 후 삭제합니다. 삭제 뒤 LSC 명령을 실행하고 삭제 메일을 보냅니다. 홈 폴더는 지우지 않습니다.
LSC 연동은 기본으로 닫혀 있고, `configure --lsc-db`로 가입 DB 포트와 읽기 전용 계정을 열고 `runtime/secrets/`의 SSH 키로 승인 시 동기화를 실행합니다.
Kubernetes와 터미널은 이 범위에서 제공하지 않습니다. `SIGNUP_ENABLED`는 다른 범위에서는 무시되므로 기존 EICN·KAC 납품의 가입 API는 계속 404입니다.
관제 화면 주소는 `/grafana/d/...` 같은 같은 출처 상대 경로도 받습니다. HTTPS 8443·사설 CA 설치는
[delivery/insight/README.md](../delivery/insight/README.md)를 따릅니다. 번들은 Insight·MariaDB·Nginx만 담고,
Grafana·Prometheus는 서버에 따로 올린 것을 Nginx가 `/grafana/`로 연결합니다.

2026-10-16 한국공항공사: `MONITORING_SCOPE=kac`는 LLM Dashboard/Observability/Time Trace/User Trace와 GPU/Server를 활성화합니다.
LLM Dashboard/GPU/Server는 단일 Grafana URL을, 복구된 세 화면은 기존 `VLLM_OBSERVABILITY_URL`/`TRACE_URL`/`USER_TRACE_URL`을 사용합니다.
시연 채팅은 기존 `DEMO_CHAT_ENABLED` 설정으로 별도 제어합니다. 백엔드 포트는 `deploy/.env`의 `BACKEND_PORT`로 지정합니다.
[한국공항공사 설정 안내](kac-dashboard-urls.md)를 따릅니다. 아래 EICN 및 기존 1대용 납품 설명과 구분합니다.

2026-09-30 추가: DCGM 1대/8 GPU + LLM Dashboard의 폐쇄망 납품 도구는
[delivery/offline/README.md](../delivery/offline/README.md)를 따릅니다.
`MONITORING_SCOPE=gpu_llm`일 때 두 기능만 활성화합니다. 아래의 기존 EICN 작업 범위 설명과 별도이며,
실제 이미지 tar와 OS 설치 파일은 아직 생성/인수 검증되지 않았습니다.

현재 기본 납품은 `PRODUCT_PROFILE=llm`, 제품명은 **T-LLM Observability**다.
기본 제품 프로필은 백엔드 환경 설정으로 선택한다. 현재 EICN 납품에서는 가입·승인·자원예약을 별도로 주석 처리해 비활성화했다.
운영 프론트 배포는 사용자가 진행한다. 로컬 빌드 검증은 운영 배포와 별개다. 이번 작업은 배포 실행, 이미지 생성, Helm 또는 폐쇄망 패키징을 포함하지 않는다.

## 기능 인벤토리와 납품 구성

관제 화면은 `frontend/src/pages/sub_pages/`의 iframe 컴포넌트다.
경로·메뉴 순서·컴포넌트는 `frontend/src/config/monitoring.tsx`, 활성 기능과 제품명은
`backend/app/core/product.py`에 정의한다. 아래 경로는 `/ops/` 기준이다.

| 기능 키 | 경로 / 화면 파일 | 백엔드 환경변수 | HPC | LLM |
|---|---|---|---|---|
| hpc_dashboard | dashboard / Dashboard.tsx | OVERVIEW_URL | 미완성, 비활성 | 비활성 |
| kubernetes | k8s / k8s.tsx | K8S_URL | 활성 | 비활성 |
| gpu | gpu / GPU.tsx | GPU_URL | 활성 | 활성 |
| server | server / Node.tsx | NODE_URL | 활성 | 활성 |
| job | job / Job.tsx | JOB_URL | 활성 | 비활성 |
| power | power / Power.tsx | POWER_URL | 활성 | 비활성 |
| network | network / Snmp.tsx | SNMP_URL | 활성 | 비활성 |
| vllm | vllm / vLLM.tsx | VLLM_URL | 비활성 | 활성 |
| vllm_observability | vllm-observability / VllmObservability.tsx | VLLM_OBSERVABILITY_URL | 비활성 | 활성 |
| trace | trace / Trace.tsx | TRACE_URL | 비활성 | 활성 |
| user_trace | user-trace / UserTrace.tsx | USER_TRACE_URL | 비활성 | 활성 |

- HPC: TSlurm Insight, 첫 화면 `/ops/k8s`. 메뉴 Kubernetes → GPU → Server → Job → Power → Network.
- LLM: T-LLM Observability, 첫 화면 `/ops/vllm`. LLM 그룹(Dashboard, Observability, Time Trace, User Trace) → GPU → Server. Kubernetes와 Network는 LLM 기능 목록에서 주석 처리되어 메뉴·직접 경로가 차단되고 config API에서 해당 URL이 제외된다.
- EICN 납품: 가입신청·승인·알림을 비활성화했습니다. `/register`, `/api/v1/auth/register`, `/api/v1/users*`는 차단하며 관리자 로그인은 유지합니다.
- EICN 납품: 자원 예약 feature 활성화를 주석 처리하여 메뉴·직접 URL·관리/외부 API를 차단합니다. `RESOURCE_RESERVATIONS_ENABLED=true`여도 비활성입니다.
- 터미널은 두 프로필에서 기존 직접 경로 및 stub 동작 유지, 사이드 메뉴는 기존대로 숨김. `TERMINAL_ENABLED=false`로 화면과 `/api/v1/terminals/targets`, `/api/v1/ws/term/{target_key}`를 차단한다. 실제 SSH 터미널 구현은 이번 범위가 아니다.
- 사용자 승인 시 기존 LSC SSH 동기화 코드가 존재한다(`backend/app/api/v1/endpoints/users.py`, `services/lsc_sync.py`). 제품 프로필로 변경하지 않는다. 납품 환경에서 기존 `LSC_SYNC_*` 설정을 별도로 확인한다.
- DB는 `insight_admin`과 `desk_users`; 초기 SQL은 `deploy/mariadb/init/01-init.sql`, 애플리케이션 모델은 `backend/app/models/`에 있다. DB 스키마 변경 없음.
- 배포 근거: `deploy/docker-compose.yml`의 `backend`, `mariadb`, `backend/Dockerfile`. 관제 수집기·LLM 추론 서버·외부 대시보드 배포 정의나 Helm chart는 확인되지 않았다. 별도 Log/APM/Report 화면도 확인되지 않았으며 Trace를 임의로 해당 제품으로 분류하지 않았다.

## 적용 방법

1. 새 백엔드 코드를 배포한다. 기존 이미지에는 새 config API가 없으므로 **프론트만 업데이트하면 안 된다**.
2. 로컬 실행은 `backend/.env`, Compose 실행은 `deploy/.env.backend`에 설정한다.

   ```dotenv
   PRODUCT_PROFILE=llm
   RESOURCE_RESERVATIONS_ENABLED=true
   TERMINAL_ENABLED=true
   ```

3. 같은 파일에 위 표의 관제 URL을 설정한다. 현재 작업 환경은 기존 `frontend/.env`의 관제 URL을 두 백엔드 env 파일로 복사해 두었다. 이 env 파일들은 Git 추적 대상이 아니므로 다른 서버에는 별도로 전달해야 한다. 민감한 값은 문서나 커밋에 넣지 않는다.
4. 사용자가 프론트를 빌드하고 배포한다. API는 기본적으로 같은 origin의 `/api` 프록시를 사용한다. `VITE_API_BASE_URL` / `VITE_WS_BASE_URL`은 기존 연결 방식대로 빌드 설정에 남아 있다.
5. 백엔드 환경변수 변경을 적용한다. Compose의 `env_file` 변경은 단순 restart로 반영되지 않으므로 컨테이너를 재생성해야 한다. 현재 로컬 Compose 빌드 방식의 예시는 아래와 같다(이번 작업에서 실행하지 않음).

   ```bash
   cd deploy
   docker compose up -d --build --force-recreate backend
   ```

   폐쇄망에서는 별도 환경에서 빌드한 공통 이미지를 반입하고 해당 이미지로 재생성한다. 기존 Dockerfile은 apt/pip 네트워크 접근이 필요하므로 폐쇄망에서 직접 빌드하는 방식은 납품 절차로 확정하지 않는다.

6. 브라우저를 새로고침한다. 이미 열린 세션은 설정을 다시 읽도록 새로고침해야 한다.

이후 HPC 납품은 `PRODUCT_PROFILE=hpc`와 고객사 URL을 설정하고 백엔드를 재시작/재생성하면 된다. 프론트의 API 연결 주소가 같다면 프론트 재빌드는 필요 없다. 지원하지 않는 프로필 값은 서버 설정 검증에서 실패한다.

## 설정 API와 차단 동작

### GPU / Server / LLM Dashboard 대상 선택

EICN 메뉴 구조와 14개 URL 목록은 [EICN 대시보드 URL 입력 안내](eicn-dashboard-urls.md)를 따릅니다.
복사 가능한 설정 템플릿은 `docs/eicn-dashboard-urls.env.example`입니다.
기존 `GPU_URL`, `NODE_URL`, `VLLM_URL`의 단일 URL/JSON 배열 형식을 그대로 사용합니다.

### API 계약

- `GET /api/v1/config/product`: 인증 전 제품명·축약명·첫 화면·기능 이름만 공개. 관제 URL과 DB/인증 정보는 포함하지 않는다.
- `GET /api/v1/config/frontend`: 활성 관리자 인증 후 위 정보와 활성 관제 URL·터미널 목록 제공. 기존 dashboards/terminals 필드는 유지하고 제품 필드를 추가했다.
- `dashboard_targets`는 `gpu_url`, `node_url`, `vllm_url`별 `{id, name, url}` 목록이다. 기존 `dashboards`의 해당 필드는 첫 대상 URL(없으면 null)을 유지해 기존 프론트와 호환된다. 비활성 기능의 대상 목록은 빈 배열이며 공개 `/config/product`에는 포함되지 않는다.
- 설정 로딩 실패 시 재시도 화면을 표시한다. 임의 프로필이나 과거 VITE 관제 URL로 되돌아가지 않는다.
- 비활성 화면은 직접 URL을 입력해도 iframe을 마운트하지 않고 403 안내를 표시한다. 클라이언트 화면 차단은 외부 대시보드 자체의 인증을 대체하지 않는다.
- 비활성 기능의 관제 URL은 config API에서 null로 반환한다. 외부 iframe 서비스의 직접 접근은 해당 서비스/프록시에서 별도로 통제해야 한다.
- URL이 누락된 활성 화면은 주소 미설정 안내를 표시한다.
- `frontend/.env`의 관제 `VITE_*_URL`은 이전 설정 참고용이며 더 이상 화면에서 읽지 않는다.

## 검증

프론트 빌드 없이:

```bash
cd frontend
npm run lint
./node_modules/.bin/tsc --noEmit -p tsconfig.app.json
```

백엔드(테스트 도구 httpx 필요):

```bash
cd backend
.venv/bin/python -m compileall -q app
.venv/bin/python -m unittest discover -s tests -v
```

`tests/test_product_profiles.py`는 실제 DB·외부 서버를 호출하지 않고 두 프로필, 비활성 URL 제외, 인증, 예약 API 전체 및 터미널 HTTP/WS 차단을 검사한다. pytest가 있는 환경에서는 동일 파일을 pytest로 실행해도 된다.

수동 납품 확인: 두 프로필의 제품명/메뉴/첫 화면, 비활성 경로 직접 접근, 활성 iframe 연결, `/register` 및 가입신청·승인 API 차단을 확인한다. 실제 외부 관제 연결과 운영 환경의 로그인은 별도 검증이 필요하다.

후속 TODO: 운영 부가 기능 포함 정책 확정, 단일 Helm values 설계, 폐쇄망 패키지 manifest 및 설치 절차. 라이선스·Helm·납품 패키징은 아직 구현하지 않는다.
2026-12-21 연동처 승인 API: `/api/external/v1`에 가입 승인·거절(`signup-requests/{id}/approve|reject`)과 예약 승인·거절(`resource-reservation-requests/{id}/approve|reject`)을 추가했습니다. `EXTERNAL_API_APPROVERS=이름,...`에 적힌 연동처만 쓸 수 있고(기본은 비어 있어 모두 403), 자기가 접수한 신청만 처리합니다. 처리는 관리자 화면과 같은 서비스 함수를 타며 처리자는 `api:이름`으로 남습니다. `signup`·`resource_reservations` 기능 가드를 그대로 따릅니다. DB 스키마 변경은 없습니다.

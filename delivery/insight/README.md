# TSlurm Insight 납품 번들

Insight 화면·API, MariaDB, Nginx를 서버 한 대에 Docker Compose로 올립니다.
밖으로 여는 포트는 **HTTPS 8443 하나**입니다.

Grafana와 Prometheus는 이 번들에 **들어 있지 않습니다.** 서버에 따로(systemctl) 올리고, Nginx가 같은 주소의 `/grafana/` 경로를 그 Grafana로 넘깁니다. 그래서 대시보드도 HTTPS로 열리고 Insight 화면 안(iframe)에서 막히지 않습니다.

| 항목 | 값 |
|---|---|
| 접속 주소 | `https://<서버 IP 또는 도메인>:8443` |
| Grafana 주소 | `https://<서버 IP 또는 도메인>:8443/grafana/` |
| 메뉴 | GPU, Server, Job, Power, (주소를 넣으면) Network, 가입신청 관리, 사용자 관리, 자원 예약 현황 |
| 초기 계정 | Insight `admin` / `admin` — 첫 로그인 후 바로 변경 |
| 인증서 | 설치 때 만드는 사설 CA(10년)와 서버 인증서(825일, 자동 재발급) |
| 포함 이미지 | Insight web(Nginx), Insight backend, MariaDB 11.4.5 |

## 서버 준비물

Docker Engine 20.10 이상, Docker Compose v2 플러그인, `python3`, `openssl`.
Grafana, Prometheus, 익스포터는 따로 설치합니다.

## Grafana 쪽에서 고칠 한 줄

Grafana 설정 파일(예: `/opt/grafana/conf/defaults.ini`)의 `[server]` 항목에서 `root_url` 끝에 `grafana/`를 붙이고 Grafana를 다시 시작합니다.

```ini
root_url = %(protocol)s://%(domain)s:%(http_port)s/grafana/
serve_from_sub_path = true
```

- 아래 값도 필요합니다. 기존 설정에 이미 들어 있으면 그대로 둡니다: `allow_embedding = true`, `[auth.anonymous]`의 `enabled = true`와 `org_role = Viewer`, `http_addr = 0.0.0.0`.
- 고친 뒤 Grafana에 직접 들어갈 때 주소는 `http://<서버 IP>:3000/grafana/` 입니다.
- Grafana가 3000번이 아니면 `configure`에 `--grafana 3001`처럼 포트를 알려 줍니다. 다른 서버에 있으면 `--grafana 10.0.0.20:3000`.

## 설치

번들 폴더에서 순서대로 실행합니다.

```bash
python3 insight.py load
python3 insight.py configure --host 10.0.0.10
python3 insight.py up
python3 insight.py check
python3 insight.py renew-cert --install-cron
```

- 도메인으로 접속하려면 `configure`에 `--domain insight.example.com`을 추가합니다. 접속 PC에서 그 이름이 서버 IP로 풀려야 합니다(사내 DNS 또는 hosts 파일).
- 포트를 바꾸려면 `--port`를 씁니다. IP·도메인·포트·Grafana 위치가 바뀌면 `configure`와 `up`을 다시 실행합니다. 기존 데이터와 현장 설정은 유지됩니다.
- Grafana는 Insight보다 늦게 올려도 됩니다. `check`가 Grafana 연결 상태를 한 줄로 알려 줍니다.

## 접속 PC의 인증서 경고 없애기

`runtime/certs/ca/ca.crt` 파일을 PC로 복사해 한 번만 신뢰 등록합니다. `ca.key`는 서버 밖으로 내보내지 않습니다.

- Windows: 파일 더블클릭 → 인증서 설치 → 로컬 컴퓨터 → **신뢰할 수 있는 루트 인증 기관**
- macOS: 키체인 접근에 추가 → 더블클릭 → 신뢰 → 항상 신뢰
- Firefox: 설정 → 인증서 → 가져오기

등록하지 않은 PC도 접속은 되지만 브라우저 경고가 뜹니다. 서버 인증서는 `renew-cert`가 만료 30일 전에 재발급하며, CA는 그대로라서 PC에서 다시 등록할 필요가 없습니다.

## 현장에서 고치는 파일

`runtime/site.env` 하나입니다. `configure`를 다시 실행해도 덮어쓰지 않습니다. 고친 뒤 `python3 insight.py up`을 실행하고 브라우저를 새로고침합니다.

- 관제 화면 주소는 Grafana 주소창의 `/d/<uid>/<이름>` 앞에 `/grafana`를 붙이고 뒤에 `?orgId=1&kiosk`를 붙여 적습니다. 예: `JOB_URL='/grafana/d/abc123/job?orgId=1&kiosk'`. 접속 주소가 바뀌어도 그대로 동작합니다.
- GPU, Server 주소는 기존 Grafana 대시보드(uid `dcgm`, `rYdddlPWk`) 기준으로 미리 채워져 있습니다. uid가 다르면 고칩니다.
- Network 메뉴는 `SNMP_URL`을 넣으면 나타나고 비우면 사라집니다.
- 가입·자원예약·LSC 스위치와 slurmrestd 연결도 이 파일에 있습니다.
- 자원예약 승인은 `SLURM_RESERVATION_PARTITION`에 적은 Slurm 파티션에 예약을 만듭니다. `sinfo`의 PARTITION 이름을 끝의 `*` 없이 적습니다. 비워 두면 `bridge_1`로 보내므로 현장 파티션 이름이 다르면 승인이 실패합니다. 이미 접수된 신청에는 접수 당시 값이 남습니다.
- 가입 비밀번호는 기본으로 `{SSHA}`(SHA-1)로 저장됩니다. `DESK_PASSWORD_SCHEME=argon2`로 바꾸면 `{ARGON2}`로 저장되며, OpenLDAP 2.5 이상에 `argon2` 모듈이 로드돼 있어야 그 계정으로 로그인됩니다. 바꾸기 전에 가입한 사람의 해시는 그대로입니다.
- 가입과 비밀번호 변경은 8~128자만 받습니다. 그보다 짧은 비밀번호로 이미 가입한 계정은 그대로 로그인됩니다.

## 가입신청과 LSC(OpenLDAP) 연동

가입신청 화면은 `https://<서버>:8443/register` 입니다. Desk 로그인 화면의 가입신청 버튼을 `https://<서버>:8443/register?redirect=<Desk 로그인 주소>`로 겁니다. 관리자는 Insight의 "가입신청 관리"에서 승인합니다. 두 메뉴는 오른쪽 위 계정 메뉴에 있고 `SIGNUP_ENABLED=true`일 때만 보입니다.

LSC를 붙이면 승인 즉시 OpenLDAP 계정이 만들어집니다. 기본은 꺼져 있고, LSC를 구축한 뒤 아래 순서로 켭니다.

1. **LSC가 가입 DB를 읽게 열기** — LSC가 이 서버에 있으면 `127.0.0.1`, 다른 서버에 있으면 이 서버의 IP로 엽니다.

   ```bash
   python3 insight.py configure --lsc-db 127.0.0.1:13306
   python3 insight.py up
   ```

   읽기 전용 계정(`lsc_reader`, `desk_users` 조회만 가능)이 만들어지고 접속 정보가 `runtime/lsc-db.env`에 적힙니다. 이 값을 LSC 설정(lsc.xml)의 DB 연결에 넣습니다. 닫을 때는 `--lsc-db off`.

2. **LSC가 읽을 내용** — `desk_users.users` 표에서 `approval_status = 'approved'`인 행만 동기화합니다.

   | DB 칼럼 | LDAP 속성 |
   |---|---|
   | `username` | `uid` |
   | `password_hash` | `userPassword` (`{SSHA}...` 값을 그대로) |
   | `surname` / `given_name` | `sn` / `cn` |
   | `uid_number` | `uidNumber` (승인 때 10005부터 발급) |
   | `group_name` | `gidNumber` 로 변환 |
   | `email` | `mail` |
   | `gecos` | `gecos` |

3. **승인 때 LSC를 실행할 SSH 키** — Insight가 LSC 서버에 접속할 개인키를 `runtime/secrets/lsc_sync_key`에 두고 `chmod 600` 합니다. 짝이 되는 공개키는 LSC 서버 계정의 `authorized_keys`에 넣습니다.

4. **켜기** — `runtime/site.env`에서 `LSC_SYNC_ENABLED=true`로 바꾸고 `LSC_SSH_HOST`, `LSC_SSH_PORT`, `LSC_SSH_USER`, `LSC_SSH_KEY_PATH`의 `#`을 지워 채운 뒤 `python3 insight.py up`.

5. **확인** — `python3 insight.py check`의 `LSC SSH:` 줄이 `정상`이면 접속이 되는 것입니다. 이 점검은 접속만 확인하고 동기화 스크립트는 실행하지 않습니다.

- 승인 때 실행되는 명령은 LSC 서버의 `/usr/local/bin/lsc-sync-now.sh && /usr/local/bin/make_home.sh` 입니다. 다르면 `LSC_SYNC_COMMAND`로 바꿉니다.
- 동기화가 실패해도 승인은 유지되고, 승인 화면에 실패 사유가 표시됩니다.
- 이미 LDAP에 있는 계정의 `uidNumber`가 10005 이상이면 새로 발급되는 번호와 겹칠 수 있으니 먼저 확인합니다.

### 외부 연동 API

포탈 같은 다른 시스템이 가입과 자원 예약을 신청하고, 결과와 자원 현황을 조회할 때 쓰는 경로입니다. 항목별 형식은 연동 API 정의서(v1.3, `docs/external-api-v1.md`)에 있습니다. 기존 Desk 연동(`/api/external/td/`, `TD_API_KEY`)은 그대로 동작합니다.

| 호출 | 내용 |
|---|---|
| `POST /api/external/v1/resource-reservation-requests` | 예약 요청 접수 |
| `GET /api/external/v1/resource-reservation-requests/{requestId}` | 요청 하나의 상태 조회 |
| `GET /api/external/v1/resource-reservation-requests` | 자기 요청 목록 (`externalTicketId`, `status`, `limit`, `offset`) |
| `POST /api/external/v1/signup-requests` | 가입 신청 접수 (Desk 가입신청으로 들어가고 승인은 가입 승인 화면에서 합니다) |
| `GET /api/external/v1/signup-requests/{signupRequestId}` | 가입 신청 하나의 상태 조회 |
| `GET /api/external/v1/signup-requests` | 자기 가입 신청 목록 (`externalUserId`, `username`, `status`, `limit`, `offset`) |
| `GET /api/external/v1/resources` | 파티션·노드별 CPU·메모리·GPU 현황 |
| `GET /api/external/v1/reservations` | 진행 중·예정 예약의 시간대와 자원 |
| `POST /api/external/v1/signup-requests/{signupRequestId}/approve`, `/reject` | 가입 승인·거절 (승인 권한을 준 연동처만) |
| `POST /api/external/v1/resource-reservation-requests/{requestId}/approve`, `/reject` | 예약 승인·거절 (승인 권한을 준 연동처만) |

- 연동처마다 키를 따로 발급해 `runtime/site.env`의 `EXTERNAL_API_KEYS=이름=키,이름=키`에 적습니다. 키는 `openssl rand -hex 24`처럼 24자 이상으로 만들고, 호출할 때 `X-API-Key` 헤더(또는 `Authorization: Bearer`)로 보냅니다.
- 이름이 그 연동처의 출처(`sourceSystem`)가 됩니다. 연동처는 자기가 접수한 요청만 조회할 수 있고, 관리자 메모·처리자·Slurm 오류 원문은 응답에 나가지 않습니다.
- 통신은 Insight의 HTTPS 8443 포트 하나만 쓰며, `RESOURCE_RESERVATIONS_ENABLED=false`이면 예약·자원 현황 호출이, `SIGNUP_ENABLED=false`이면 가입 신청 호출이 차단됩니다.
- 연동처가 보낸 예약 요청의 `requesterUsername`은 가입이 승인된 계정이어야 합니다. 아니면 "검증 실패"로 접수되어 승인할 수 없습니다. Desk 경로에는 이 확인을 하지 않습니다.
- 승인·거절 API는 기본으로 닫혀 있습니다. `runtime/site.env`에 `EXTERNAL_API_APPROVERS=axportal`처럼 연동처 이름을 적고 `python3 insight.py up`을 다시 해야 열립니다. 이름은 `EXTERNAL_API_KEYS`에 적은 것과 글자까지 같아야 합니다. 적힌 연동처는 자기가 접수한 신청만 처리할 수 있고, 처리자 칸에는 `api:이름`으로 남습니다. 예약 회수와 계정 삭제는 관리자 화면에서만 합니다.
- 연동처로 들어온 가입과 예약은 관리자 화면 목록의 "신청 경로" 칸에 연동처 이름으로 표시됩니다.
- 자원 현황은 Slurm(slurmrestd)에서 읽습니다. 처음 연결한 뒤 `resources` 응답의 CPU·GPU 수를 `sinfo` 결과와 한 번 대조해 주세요.
- 연동처 이름을 바꾸면 이전 이름으로 접수된 요청은 조회되지 않습니다.
- 접수 본문의 `notificationEmail`(결과를 받을 주소)은 필수입니다. 없거나 주소 형식이 아니면 `400`으로 거절하고 저장하지 않습니다. 기존 Desk 경로는 접수는 하되 "검증 실패"로 남깁니다.
- 조회 응답에는 `notificationEmail`과 메일 발송 결과 `notificationStatus`(`SENT`·`FAILED`·`SKIPPED`, 아직 보낼 일이 없었으면 `null`)가 들어갑니다. 예약을 삭제(회수)한 요청의 상태는 `CANCELLED`이고 `cancellationReason`, `cancelledAt`이 함께 나갑니다.

### 접수·결과 메일

가입신청과 자원예약이 접수됐을 때, 그리고 승인하거나 반려했을 때 신청자 이메일로 안내를 보낼 수 있습니다. 기본은 꺼져 있고, 고객사 SMTP 서버가 있을 때 `runtime/site.env`에서 켭니다.

```
MAIL_ENABLED=true
SMTP_HOST=<SMTP 서버>
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=<계정, 인증이 없으면 비움>
SMTP_PASSWORD=<비밀번호>
MAIL_FROM=<보내는 주소>
```

- `SMTP_SECURITY`는 `starttls`(보통 587), `ssl`(보통 465), `none`(보통 25) 중 서버에 맞는 것을 고릅니다. Insight 서버에서 SMTP 서버의 그 포트로 나가는 통신이 열려 있어야 합니다.
- 암호화 접속은 SMTP 서버 인증서를 검증합니다. 사설 인증서를 쓰는 서버면 접속이 실패하므로 `none`으로 내부망 포트를 쓰거나 서버 인증서를 공인 인증서로 맞춥니다.
- 메일이 실패해도 승인·반려는 그대로 처리되고, 화면에 실패 사유가 표시됩니다.
- 접수 확인 메일은 가입신청과 자원예약 요청(Desk, 외부 연동 API 모두)이 새로 접수됐을 때 한 번 보냅니다. 응답을 돌려준 뒤에 보내므로 메일 서버가 느리거나 실패해도 접수는 그대로 되고, 실패는 백엔드 로그에만 남습니다. 검증 오류가 있는 예약 요청과 중복 접수에는 보내지 않으며, 요청 상세의 "결과 메일" 기록에는 포함되지 않습니다.
- 자원예약은 Slurm 예약이 만들어졌을 때 승인 메일을, 거절했을 때 사유와 함께 반려 메일을 보냅니다. 발송 결과는 요청 상세의 "결과 메일"에 남고, 같은 자리에서 다시 보낼 수 있습니다.
- Slurm 예약 이름은 티켓 번호에서 만듭니다. Desk 티켓 `OOD-2026-XXXXXX`의 예약 이름은 `DESK-2026-XXXXXX`이고, 티켓 번호는 받은 그대로 보관합니다.
- 만들어진 예약은 "자원 예약 조회"와 "승인/거절" 탭의 **예약 삭제**로 회수합니다. 사유가 필수이며 신청자에게 취소 메일로 전달됩니다. 그 예약으로 제출된 작업이 남아 있으면 작업 수를 보여 주고, 한 번 더 확인해야 작업을 강제 종료한 뒤 예약을 지웁니다. Slurm에서 직접 만든 예약(출처 "Slurm 수동")과 이미 종료된 예약은 대상이 아닙니다.
- 가입신청은 승인 메일에 아이디와 `DESK_LOGIN_URL`(적어 둔 경우)을 넣고 비밀번호는 넣지 않습니다. LSC 동기화가 실패한 승인은 아직 로그인할 수 없으므로 메일을 보내지 않습니다. 거절하면 신청 내용이 지워져 메일을 다시 보낼 수 없습니다.
- 이메일 주소가 없는 신청(이메일이 필수가 되기 전에 만든 계정·요청)은 메일을 건너뛰고 화면에 그 사실을 알립니다. 기존 계정은 "사용자 관리"에서 이메일을 넣어 둡니다.

### 승인된 사용자 관리

"사용자 관리"는 승인된 사용자 전체를 보여 줍니다. 행을 누르면 성·이름, 이메일, 연락처, 소속과 비밀번호를 바꿀 수 있습니다. 아이디, UID, 그룹은 바꿀 수 없습니다.

- 비밀번호는 새 값과 재확인을 함께 넣어야 하고 8자 이상이어야 합니다.
- 가입신청에서 이메일과 연락처(휴대폰, `010-0000-0000`)는 필수입니다. 연락처는 Insight DB에만 보관하고 OpenLDAP·메일·로그에는 넣지 않습니다.
- 연락처를 받기 전 버전에서 올린 서버는 첫 기동 때 `users` 표에 `phone` 열이 자동으로 추가되고, 그때 있던 계정에는 임시 번호 `010-1234-5678`이 들어갑니다. 실제 번호는 이 화면에서 고칩니다. 예전 생년월일 값은 DB에 남지만 화면과 응답에는 나오지 않습니다.
- 바꾼 값은 먼저 `desk_users` DB에 저장됩니다. 비밀번호나 성·이름·이메일이 바뀌면 승인 때와 같은 LSC 명령을 바로 실행하고, 연락처·소속만 바뀌면 실행하지 않습니다.
- **Desk 로그인은 OpenLDAP을 보므로, LSC가 기존 계정의 `userPassword`, `sn`, `cn`, `mail`도 덮어쓰도록 설정돼 있어야 변경이 로그인에 반영됩니다.** 새 계정만 만드는 설정이면 화면에 "동기화 완료"가 떠도 예전 비밀번호가 그대로 쓰입니다. 납품 전에 시험 계정의 비밀번호를 바꾼 뒤 Desk에 새 비밀번호로 로그인되는지 확인합니다.
- LSC가 꺼져 있거나 동기화가 실패해도 DB 변경은 유지되고, 화면에 "실행하지 않았습니다" 또는 실패 사유가 표시됩니다. 이때는 OpenLDAP에 직접 반영해야 합니다.
- 누가 어느 사용자의 무엇을 바꿨는지는 백엔드 로그에 남습니다. 비밀번호 값은 남기지 않습니다.

#### 계정 삭제

사용자 관리에서 사용자를 열고 맨 아래 **계정 삭제**를 누릅니다. 사유가 필수이며 본인에게 메일로 전달됩니다.

- 삭제하면 승인 때와 같은 LSC 명령이 실행되어 OpenLDAP 계정이 지워지고 Desk 로그인이 막힙니다. LSC 동기화 명령에 정리(clean) 단계(`lsc ... -c userSync`)가 들어 있어야 지워지므로, 현장의 `lsc-sync-now.sh`에서 확인합니다. LSC가 꺼져 있거나 실패하면 화면에 그 사실이 표시되며, OpenLDAP에서 직접 지워야 합니다.
- DB의 행은 지우지 않고 "삭제됨"으로 남깁니다. 그래서 그 아이디와 UID는 다른 사람에게 다시 발급되지 않고, 같은 아이디로는 다시 가입할 수 없습니다. 연락처와 비밀번호 해시는 지우고 이름·이메일·소속·삭제자·삭제 시각·사유는 남깁니다.
- **홈 폴더는 지워지지 않습니다.** 필요하면 Desk 서버에서 직접 지웁니다. Slurm 계정(`sacctmgr`)을 따로 등록해 쓰는 현장이면 그것도 직접 지웁니다.
  - Slurm 계정을 자동으로 지우려면, 리눅스 계정이 없어진 Slurm 사용자를 지우는 스크립트를 현장에서 만들어 `LSC_SYNC_COMMAND` 맨 뒤에 붙입니다. 이 스크립트는 LDAP 조회가 잠깐 실패했을 때 모든 사용자를 지우지 않도록 한 번에 지우는 수를 제한하고, 항상 0으로 끝나야 합니다(0이 아니면 화면에 "LSC 동기화 실패"로 표시됩니다).
- 승인 대기·처리 중·생성 실패 상태의 예약 신청이나 아직 끝나지 않은 예약이 있으면 삭제를 거부합니다. 자원 예약 화면에서 예약을 삭제하거나 신청을 거절한 뒤 다시 시도합니다.
- 실행·대기 중인 Slurm 작업이 있으면 작업 수를 보여 주고, 한 번 더 확인해야 작업을 강제 종료한 뒤 계정을 지웁니다. Slurm에 연결하지 못해 작업을 확인할 수 없으면 삭제하지 않습니다. Slurm 연동 계정(`SLURM_REST_USER_NAME`)이 아예 없는 구성에서는 작업을 확인하지 않고 지우며 화면에 그 사실을 알립니다.
- 처음 올릴 때 `users` 표에 `deleted_at`, `deleted_by`, `deletion_reason` 열이 추가되고 승인 상태 값에 `deleted`가 더해집니다.

## Grafana 화면이 안 나올 때

| `check` 출력 | 볼 곳 |
|---|---|
| 연결되지 않습니다 | `systemctl status grafana`, Grafana 포트와 `--grafana` 값, 방화벽 |
| `/grafana/` 경로로 제공되지 않습니다 | 위 `root_url` 한 줄과 Grafana 재시작 |

방화벽(ufw, firewalld)을 쓰는 서버는 Docker 대역에서 Grafana 포트로 들어오는 연결을 허용해야 합니다. 예: `ufw allow from 172.16.0.0/12 to any port 3000 proto tcp`.

## 주의

- `docker compose down -v`는 Insight DB를 지웁니다. 중지는 `docker compose -f runtime/compose.json stop`을 씁니다.
- `runtime/`에는 DB 비밀번호, JWT 키, CA 개인키가 있습니다. 통째로 복사하거나 공유하지 않습니다.
- 번들을 새 폴더에 다시 풀어 설치할 때는 이전 폴더의 `runtime/`을 새 폴더로 옮긴 뒤 `configure`를 실행합니다. 옮기지 않으면 DB 비밀번호가 새로 만들어져 기존 DB에 접속하지 못합니다.

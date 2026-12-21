# TSlurm Insight

TSlurm 클러스터를 운영하는 관리자용 웹 콘솔입니다. Grafana 등의 관제 화면을 한곳에 모아 보여 주고, Desk 가입 신청과 자원 예약 신청을 받아 관리자가 승인합니다.

React + FastAPI + MariaDB로 되어 있고, 현장에는 Docker 이미지 묶음(번들)으로 납품합니다.

## 주요 기능

| 기능 | 내용 |
|---|---|
| 관제 화면 | GPU, Server, Job, Power, Network 등 Grafana 대시보드를 iframe으로 표시 |
| 가입 신청·승인 | `/register`로 받은 Desk 가입 신청을 관리자가 승인·거절. 승인 시 LSC로 OpenLDAP에 동기화(선택) |
| 사용자 관리 | 승인된 사용자의 정보·비밀번호 변경, 계정 삭제 |
| 자원 예약 | Desk나 외부 포탈이 보낸 예약 신청을 승인하면 Slurm 예약 생성. 조회·회수 |
| 외부 연동 API | 포탈 같은 다른 시스템이 가입·예약을 신청하고 결과와 자원 현황을 조회 (`/api/external/v1`) |
| 결과 메일 | 접수·승인·반려·삭제를 신청자에게 메일로 안내(선택) |

어떤 기능이 켜지는지는 코드 브랜치가 아니라 **백엔드 환경변수**로 정합니다. 꺼진 기능은 메뉴, 직접 주소, API가 함께 막힙니다. 자세한 내용은 [납품 설정](docs/delivery-profiles.md)을 봅니다.

## 구성

```
[브라우저]
   │ HTTPS
   ▼
 Nginx ── 정적 화면 (frontend 빌드 결과)
   ├── /api      → FastAPI (backend)
   │                ├── MariaDB insight_admin  관리자 계정, 자원 예약 신청
   │                ├── MariaDB desk_users     가입 신청, Desk 사용자
   │                ├── Slurm (slurmrestd)     예약 생성·조회
   │                └── LSC 서버 (SSH)         OpenLDAP 동기화
   └── /grafana/ → 서버에 따로 설치한 Grafana
```

| 폴더 | 내용 |
|---|---|
| [frontend/](frontend/) | React 19 + Vite + TypeScript + Ant Design 화면 |
| [backend/](backend/) | FastAPI + SQLAlchemy API 서버 |
| [delivery/insight/](delivery/insight/) | TSlurm Insight 납품 번들 도구 (현재 납품 방식) |
| [delivery/offline/](delivery/offline/) | GPU 1대 + LLM Dashboard 폐쇄망 반입 도구 |
| [deploy/](deploy/) | 사내 서버용 Docker Compose (MariaDB + backend) |
| [docs/](docs/) | 납품 설정, 연동 API 정의서, 현장별 안내 |

## 로컬에서 실행하기

Python 3.11 이상, Node 22 이상, MariaDB가 필요합니다.

### 1. DB 준비

Docker가 있으면 Compose로 MariaDB를 띄웁니다. 비밀번호가 들어가는 파일은 저장소에 없으므로 예시 파일을 복사해 비밀번호를 바꿉니다.

```bash
cd deploy
cp mariadb/init/01-init.sql.example mariadb/init/01-init.sql
cp .env.db.example .env.db
cp .env.backend.example .env.backend
docker compose up -d mariadb
```

MariaDB는 호스트의 13306 포트로 열립니다. `.env.backend`는 여기서는 Compose가 설정 파일을 읽기 위해서만 필요합니다(없으면 오류). 직접 설치한 MariaDB를 쓴다면 `insight_admin`, `desk_users` 두 DB를 만듭니다.

### 2. 백엔드

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m app.serve
```

- `.env`의 `ADMIN_DATABASE_URL`, `USER_DATABASE_URL`을 위 DB에 맞게 고칩니다.
- 기본 포트는 18000이고 `BACKEND_PORT`로 바꿉니다.
- 첫 실행 때 테이블과 초기 관리자 계정이 만들어집니다.
- 확인: `http://127.0.0.1:18000/docs`, `http://127.0.0.1:18000/api/v1/health`

### 3. 프런트엔드

```bash
cd frontend
npm install
npm run dev
```

`http://localhost:5173`에서 열립니다. 개발 서버가 `/api` 요청을 `127.0.0.1`의 백엔드 포트(기본 18000, `deploy/.env`의 `BACKEND_PORT`)로 넘기므로 따로 설정할 것은 없습니다. 관제 화면 주소는 프런트가 아니라 백엔드 `.env`의 `GPU_URL`, `NODE_URL`, `JOB_URL` 등에 넣습니다.

## 검사

변경한 뒤 아래를 실행합니다. PR을 올리면 GitHub Actions가 같은 검사를 자동으로 돌립니다([.github/workflows/ci.yml](.github/workflows/ci.yml)).

```bash
# 프런트엔드
cd frontend
npm run lint
npm run build
node --test tests/*.test.mjs
```

```bash
# 백엔드 (pytest는 requirements.txt에 없으므로 따로 설치: pip install pytest)
cd backend
python -m compileall -q app
python -m pytest -q
```

```bash
# 납품 도구 (저장소 최상위에서)
python -m pytest -q delivery
```

## 형상관리 규칙

### 브랜치

- 기본 브랜치는 `inseok`입니다. 여기에 직접 push하지 않습니다.
- 작업은 `feature/...`, `fix/...` 브랜치에서 하고 PR로 병합합니다.
- 납품 구성(edition)이나 현장마다 브랜치를 만들지 않습니다. 차이는 설정으로 둡니다.

### 커밋 메시지

`종류: 한 줄 요약` 형식으로 씁니다.

| 종류 | 쓰는 경우 |
|---|---|
| `feat` | 기능 추가·변경 |
| `fix` | 버그 수정 |
| `docs` | 문서만 변경 |
| `chore` | 설정, 의존성, 정리 |
| `ci` | CI 설정 |

### 저장소에 넣지 않는 것

- 실제 비밀번호·키가 든 파일: `.env`, `deploy/.env.backend`, `deploy/.env.db`, `deploy/mariadb/init/01-init.sql`, 납품 `runtime/`
- 빌드 결과와 납품물: `dist/`, 이미지 tar, `delivery/*/output/`

설정이 필요한 파일은 `*.example` 예시 파일만 저장소에 둡니다.

## 납품

### 번들 만들기

TSlurm Insight 번들은 [delivery/insight/insight.py](delivery/insight/insight.py)로 만듭니다. 인터넷과 Docker가 필요합니다.

```bash
cd delivery/insight
python3 insight.py bundle --output output/tslurm-insight-<이미지 날짜>-r<번호>
```

만들어진 폴더를 tar로 묶어 현장에 전달합니다. 현장 설치 방법은 [delivery/insight/README.md](delivery/insight/README.md)에 있습니다.

### 납품 버전과 태그

번들 이름은 `tslurm-insight-<이미지 날짜>-r<번호>`입니다. 이미지 날짜는 [delivery/insight/images.json](delivery/insight/images.json)의 태그이고, `r<번호>`는 번들을 새로 만들 때마다 1씩 올립니다.

**번들을 만든 커밋에는 번들 이름과 같은 git 태그를 찍습니다.** 현장에 나간 버전이 어느 코드인지 추적하는 유일한 근거입니다.

```bash
git tag -a tslurm-insight-2026-12-01-r16 -m "울산 납품 번들 tslurm-insight-2026-12-01-r16"
git push origin tslurm-insight-2026-12-01-r16
```

- 커밋하지 않은 변경이 있는 상태로 번들을 만들지 않습니다.
- 현장에서 급한 수정이 필요하면 해당 태그에서 브랜치를 만들어 고치고, 같은 수정을 `inseok`에도 반영합니다.

### 납품 이력

| 번들 | 현장 | 커밋 |
|---|---|---|
| `tslurm-insight-2026-12-01-r12` | 울산 | `74a68ba` |
| `tslurm-insight-2026-12-01-r14` | 울산 | `84b8035` |
| `tslurm-insight-2026-12-01-r15` | 울산 | `b1db63c` |
| `tslurm-insight-2026-12-01-r16` | 울산 | `a6e7764` |
| `tslurm-insight-2026-12-01-r17` | 울산 | `73271d3` |

r1~r11과 r13은 빌드한 커밋의 기록이 남아 있지 않아 태그가 없습니다.

## 문서

| 문서 | 내용 |
|---|---|
| [ONBOARDING.md](ONBOARDING.md) | 새로 합류한 사람을 위한 코드 안내와 주의할 설계 |
| [AGENTS.md](AGENTS.md) | 작업 원칙과 납품 구성(edition) 전략 |
| [docs/delivery-profiles.md](docs/delivery-profiles.md) | 납품 구성별 활성 기능, 설정 방법, 변경 이력 |
| [docs/external-api-v1.md](docs/external-api-v1.md) | 자원 예약 연동 API 정의서 (v1.2) |
| [delivery/insight/README.md](delivery/insight/README.md) | TSlurm Insight 번들 현장 설치·운영 |
| [delivery/offline/README.md](delivery/offline/README.md) | GPU 1대 + LLM 폐쇄망 반입 도구 |
| [backend/README.md](backend/README.md) | 백엔드 실행과 API 개요 |
| [docs/demo-chat.md](docs/demo-chat.md) | 시연 채팅 설정 |
| [docs/kac-dashboard-urls.md](docs/kac-dashboard-urls.md), [docs/eicn-dashboard-urls.md](docs/eicn-dashboard-urls.md) | 현장별 대시보드 주소 설정 |

## 보안 원칙

- 비밀번호는 해시로만 저장하고, 로그·응답·화면에 평문으로 내보내지 않습니다.
- 꺼진 기능은 메뉴만 숨기지 않고 직접 주소와 API도 막습니다.
- 프런트 `VITE_*` 값은 브라우저에 그대로 노출되므로 비밀값을 넣지 않습니다.

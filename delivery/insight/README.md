# TSlurm Insight 납품 번들

Insight 화면·API, MariaDB, Grafana, Prometheus, Nginx를 서버 한 대에 Docker Compose로 올립니다.
밖으로 여는 포트는 **HTTPS 8443 하나**이고, Grafana는 같은 주소의 `/grafana/` 경로로 접속합니다.

| 항목 | 값 |
|---|---|
| 접속 주소 | `https://<서버 IP 또는 도메인>:8443` |
| 메뉴 | GPU, Server, Job, Power, (주소를 넣으면) Network, 가입신청 관리, 자원 예약 현황 |
| 초기 계정 | Insight `admin` / `admin`, Grafana `admin` / `admin` — 첫 로그인 후 바로 변경 |
| 인증서 | 설치 때 만드는 사설 CA(10년)와 서버 인증서(825일, 자동 재발급) |
| 포함 버전 | Grafana 12.4.16, Prometheus 3.13.5, MariaDB 11.4.5 |
| 포함 대시보드 | GPU(NVIDIA DCGM), Server(Node Exporter Full) — 설치 직후 메뉴에 연결됨 |

## 서버 준비물

Docker Engine, Docker Compose 플러그인, `python3`, `openssl`. 익스포터(node_exporter, dcgm-exporter, Slurm exporter, ipmi_exporter)는 각 노드에 따로 설치합니다.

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
- 포트를 바꾸려면 `--port`를 씁니다. IP·도메인·포트가 바뀌면 `configure`와 `up`을 다시 실행합니다. 기존 데이터와 현장 설정은 유지됩니다.

## 접속 PC의 인증서 경고 없애기

`runtime/certs/ca/ca.crt` 파일을 PC로 복사해 한 번만 신뢰 등록합니다. `ca.key`는 서버 밖으로 내보내지 않습니다.

- Windows: 파일 더블클릭 → 인증서 설치 → 로컬 컴퓨터 → **신뢰할 수 있는 루트 인증 기관**
- macOS: 키체인 접근에 추가 → 더블클릭 → 신뢰 → 항상 신뢰
- Firefox: 설정 → 인증서 → 가져오기

등록하지 않은 PC도 접속은 되지만 브라우저 경고가 뜹니다. 서버 인증서는 `renew-cert`가 만료 30일 전에 재발급하며, CA는 그대로라서 PC에서 다시 등록할 필요가 없습니다.

## 현장에서 고치는 파일

모두 `runtime/` 아래에 있고 `configure`를 다시 실행해도 덮어쓰지 않습니다.

| 파일 | 내용 | 반영 방법 |
|---|---|---|
| `site.env` | 관제 화면 주소, 가입·자원예약·LSC 스위치, slurmrestd 연결 | `python3 insight.py up` 후 브라우저 새로고침 |
| `targets/node.yml` 등 | 익스포터 수집 대상 `IP:포트` 목록 | 저장하면 1분 안에 자동 반영 |
| `prometheus.yml` | 수집 job 정의 | `python3 insight.py up` |
| `dashboards/*.json` | Grafana 대시보드 | 넣으면 30초 안에 자동 등록 |
| `provisioning/datasources/prometheus.yaml` | 데이터소스 이름·uid | `python3 insight.py up` |

- 관제 화면 주소는 `/grafana/d/<uid>/<이름>?orgId=1&kiosk` 같은 상대 경로로 적습니다. 접속 주소가 바뀌어도 그대로 동작합니다.
- GPU, Server 주소는 포함된 대시보드로 미리 채워져 있습니다. Job, Power 는 대시보드를 `dashboards/`에 넣은 뒤 `JOB_URL`, `POWER_URL`에 주소를 적습니다.
- 수집 job 이름은 `node exporter`, `dcgm exporter`, `slurm`, `ipmi` 입니다. 대상에는 `hostname` 라벨을 함께 적습니다(파일 안 예시 참고).
- Network 메뉴는 `SNMP_URL`을 넣으면 나타나고 비우면 사라집니다.
- 가져온 대시보드의 패널이 비어 있으면 대시보드 JSON이 가리키는 데이터소스 uid와 `prometheus.yaml`의 `uid`가 같은지 확인합니다.
- Grafana는 로그인 없이 보기 전용입니다. 편집은 `https://<주소>:8443/grafana/login`에서 관리자로 로그인합니다.

## 주의

- `docker compose down -v`는 DB, Grafana, 수집 데이터를 모두 지웁니다. 중지는 `docker compose -f runtime/compose.json stop`을 씁니다.
- `runtime/`에는 DB 비밀번호, JWT 키, CA 개인키가 있습니다. 통째로 복사하거나 공유하지 않습니다.
- Prometheus 데이터는 30일 보관합니다.

# TSlurm Insight 납품 번들

Insight 화면·API, MariaDB, Nginx를 서버 한 대에 Docker Compose로 올립니다.
밖으로 여는 포트는 **HTTPS 8443 하나**입니다.

Grafana와 Prometheus는 이 번들에 **들어 있지 않습니다.** 서버에 따로(systemctl) 올리고, Nginx가 같은 주소의 `/grafana/` 경로를 그 Grafana로 넘깁니다. 그래서 대시보드도 HTTPS로 열리고 Insight 화면 안(iframe)에서 막히지 않습니다.

| 항목 | 값 |
|---|---|
| 접속 주소 | `https://<서버 IP 또는 도메인>:8443` |
| Grafana 주소 | `https://<서버 IP 또는 도메인>:8443/grafana/` |
| 메뉴 | GPU, Server, Job, Power, (주소를 넣으면) Network, 가입신청 관리, 자원 예약 현황 |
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

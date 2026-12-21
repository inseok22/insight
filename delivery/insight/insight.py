#!/usr/bin/env python3
"""TSlurm Insight delivery tooling: HTTPS 8443, private CA, Insight behind Nginx in one Compose project.

Grafana and Prometheus are installed on the server separately (systemd); Nginx forwards /grafana/ to that Grafana.

Only `bundle` accesses image/package registries. Everything else works from the bundle directory.
"""
import argparse
import base64
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
SERVICES = {'web', 'backend', 'mariadb'}
# Grafana runs on the server itself; containers reach the server through this name.
SERVER = 'host.docker.internal'
GRAFANA_PORT = 3000
# Read-only database account for LSC; it exists only while configure --lsc-db opens the port for it.
LSC_DB_USER = 'lsc_reader'
CA_DAYS = 3650
# Apple platforms reject server certificates valid for more than 825 days.
SERVER_DAYS = 825
RENEW_BEFORE_DAYS = 30
CRON_MARK = '# tslurm-insight-cert'
DOMAIN = re.compile(r'^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$')

SITE_ENV = """\
# 현장 설정 파일입니다. configure 를 다시 실행해도 덮어쓰지 않습니다.
# 수정 후 반영: python3 insight.py up   (브라우저는 새로고침)
# 값에 & ? $ 가 들어가므로 작은따옴표로 감쌉니다.

# 관제 화면 주소. 서버에 따로 올린 Grafana를 같은 주소의 /grafana/ 로 보여 줍니다.
# Grafana 주소창의 /d/<uid>/<이름> 앞에 /grafana 를 붙이고 뒤에 ?orgId=1&kiosk 를 붙입니다.
# GPU, Server 는 기존 Grafana 대시보드(uid dcgm, rYdddlPWk) 기준입니다. uid가 다르면 고칩니다.
GPU_URL='/grafana/d/dcgm/gpu?orgId=1&kiosk'
NODE_URL='/grafana/d/rYdddlPWk/server?orgId=1&kiosk'
JOB_URL=''
POWER_URL=''
# Network: 주소를 넣으면 메뉴가 나타나고, 비우면 메뉴와 직접 경로가 함께 닫힙니다.
SNMP_URL=''

# 가입신청·승인 관리
SIGNUP_ENABLED=true
# 가입 비밀번호 저장 방식. 기본은 {SSHA}(SHA-1)이고, argon2 가 더 강합니다.
# argon2 는 OpenLDAP 2.5 이상에 argon2 모듈이 로드돼 있어야 로그인됩니다. 바꾼 뒤 가입한 사람부터 적용됩니다.
#DESK_PASSWORD_SCHEME=argon2
# 승인 시 LSC(OpenLDAP) 동기화. LSC 구축 후 true 로 바꾸고 아래 네 줄의 # 을 지워 채웁니다.
# 승인하면 Insight가 LSC 서버에 SSH로 접속해 LSC_SYNC_COMMAND 를 실행합니다.
LSC_SYNC_ENABLED=false
# LSC가 이 서버에 있으면 host.docker.internal, 다른 서버면 그 서버의 IP
#LSC_SSH_HOST=host.docker.internal
#LSC_SSH_PORT=22
#LSC_SSH_USER=root
# 개인키 파일은 runtime/secrets/lsc_sync_key 에 둡니다 (chmod 600). 아래 경로는 그대로 둡니다.
#LSC_SSH_KEY_PATH=/secrets/lsc_sync_key
#LSC_SYNC_COMMAND='/usr/local/bin/lsc-sync-now.sh && /usr/local/bin/make_home.sh'

# 자원예약. slurmrestd 주소·계정·JWT 토큰이 있어야 조회/예약이 동작합니다.
RESOURCE_RESERVATIONS_ENABLED=true
#SLURM_REST_BASE_URL='http://<slurm서버>:6820'
#SLURM_REST_API_VERSION=v0.0.44
#SLURM_REST_USER_NAME=
#SLURM_REST_USER_TOKEN=
# 승인한 예약을 만들 Slurm 파티션. sinfo 의 PARTITION 이름 (끝의 * 는 빼고 적습니다).
#SLURM_RESERVATION_PARTITION=
# Desk 연동 API 키 (연동할 때만)
#TD_API_KEY=
# 그 밖의 연동처용 API 키 (/api/external/v1). 이름=키 를 쉼표로 이어 적고, 키는 24자 이상으로 만듭니다.
# 예: openssl rand -hex 24
#EXTERNAL_API_KEYS=axportal=<키>
# 자기가 접수한 가입·예약 신청을 API 로 승인·거절할 수 있는 연동처 이름 (쉼표로 구분). 비워 두면 승인은
# 관리자 화면에서만 합니다. 여기 적힌 연동처는 키만으로 계정과 예약을 만들 수 있으니 계약에 있을 때만 켭니다.
#EXTERNAL_API_APPROVERS=axportal

# 승인·반려 결과 메일 (가입신청, 자원예약). 고객사 SMTP 서버가 있을 때만 켭니다.
MAIL_ENABLED=false
#SMTP_HOST=
#SMTP_PORT=587
# starttls(보통 587) / ssl(보통 465) / none(보통 25)
#SMTP_SECURITY=starttls
#SMTP_USERNAME=
#SMTP_PASSWORD=
#MAIL_FROM=
# 가입 승인 메일에 적을 Desk 로그인 주소 (비우면 적지 않습니다)
#DESK_LOGIN_URL=
"""

def run(args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as output:
        output.write(value)
    path.chmod(0o600)


def write_public(path, value):
    """Containers run as other users (nginx, mysql): do not depend on the host umask."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    path.chmod(0o644)
    path.parent.chmod(0o755)


def public_json(path, data):
    write_public(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def private_json(path, data):
    write_private(path, json.dumps(data) + '\n')


def password_hash(password):
    """Same portable administrator hash format as the API backend; plaintext is never written."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('utf-8'), 600000, dklen=32)
    return f'pbkdf2_sha256$600000${salt}${base64.b64encode(digest).decode("ascii")}'


def read_manifest(path):
    data = json.loads(path.read_text())
    if data.get('platform') not in ('linux/amd64', 'linux/arm64') or set(data.get('images', {})) != SERVICES:
        raise ValueError('Manifest requires platform linux/amd64 or linux/arm64 and exactly the web, backend and mariadb images')
    for name, image in data['images'].items():
        if not isinstance(image, str) or any(c.isspace() for c in image) or image.startswith('-'):
            raise ValueError(f'{name}: invalid image reference')
        if ':' not in image.rsplit('/', 1)[-1] or image.endswith(':latest'):
            raise ValueError(f'{name}: use an explicit version tag (or digest)')
    return data


def site_names(host, domains):
    """Addresses users type in the browser; they become certificate SANs."""
    host = str(ipaddress.IPv4Address(host))
    cleaned = []
    for domain in domains or []:
        domain = domain.strip().lower().rstrip('.')
        if not DOMAIN.match(domain) or domain.replace('.', '').isdigit():
            raise ValueError(f'Invalid domain name: {domain!r}')
        if domain not in cleaned:
            cleaned.append(domain)
    return host, cleaned


def grafana_upstream(value):
    """Where Nginx forwards /grafana/: a bare port is Grafana on this server, or IPv4:port for another one."""
    value = str(value or GRAFANA_PORT).strip().lower()
    address, _, port = value.rpartition(':')
    if address in ('', 'localhost', '127.0.0.1', SERVER):
        address = SERVER  # inside the container, localhost would be Nginx itself
    else:
        try:
            address = str(ipaddress.IPv4Address(address))
        except ValueError:
            raise ValueError(f'Grafana 주소는 포트 또는 IPv4:포트 로 적습니다: {value!r}') from None
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f'Grafana 포트가 올바르지 않습니다: {value!r}')
    return f'{address}:{int(port)}'


def lsc_db_address(value):
    """Host address:port where MariaDB is published for LSC; nothing is published without it."""
    value = str(value or '').strip().lower()
    if value in ('', 'off', 'none'):
        return None
    address, _, port = value.rpartition(':')
    try:
        address = str(ipaddress.IPv4Address(address))
    except ValueError:
        raise ValueError(f'--lsc-db 는 IPv4:포트 로 적습니다 (예: 127.0.0.1:13306): {value!r}') from None
    if not port.isdigit() or not 1024 <= int(port) <= 65535:
        raise ValueError(f'--lsc-db 포트는 1024~65535 입니다: {value!r}')
    return f'{address}:{int(port)}'


def native_hash(password):
    # MariaDB accepts mysql_native_password hashes, so SQL never carries a DB password in plaintext.
    return '*' + hashlib.sha1(hashlib.sha1(password.encode()).digest()).hexdigest().upper()


def openssl(*args):
    if not shutil.which('openssl'):
        raise ValueError('openssl 명령이 필요합니다 (예: apt install openssl / dnf install openssl)')
    # Key material and openssl diagnostics are never echoed.
    run(['openssl', *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def issue_ca(folder, host):
    """Long-lived private CA. Client PCs trust ca.crt once; ca.key never leaves certs/ca."""
    ca = folder / 'certs/ca'
    if (ca / 'ca.crt').exists() and (ca / 'ca.key').exists():
        return False
    ca.mkdir(parents=True, exist_ok=True)
    ca.chmod(0o700)
    config = ca / 'ca.cnf'
    config.write_text(
        '[req]\ndistinguished_name = dn\nx509_extensions = v3_ca\nprompt = no\n'
        f'[dn]\nO = TSlurm Insight\nCN = TSlurm Insight Private CA ({host})\n'
        '[v3_ca]\nbasicConstraints = critical, CA:TRUE, pathlen:0\n'
        'keyUsage = critical, keyCertSign, cRLSign\nsubjectKeyIdentifier = hash\n')
    previous = os.umask(0o077)
    try:
        openssl('req', '-x509', '-new', '-newkey', 'rsa:3072', '-nodes', '-sha256', '-days', str(CA_DAYS),
                '-config', str(config), '-keyout', str(ca / 'ca.key'), '-out', str(ca / 'ca.crt'))
    finally:
        os.umask(previous)
    (ca / 'ca.key').chmod(0o600)
    (ca / 'ca.crt').chmod(0o644)
    return True


def issue_server(folder, host, domains):
    """Server certificate signed by the private CA; replaced atomically so nginx can simply reload."""
    ca, server = folder / 'certs/ca', folder / 'certs/server'
    server.mkdir(parents=True, exist_ok=True)
    server.chmod(0o755)
    names = [f'DNS:{name}' for name in [*domains, 'localhost']] + [f'IP:{host}', 'IP:127.0.0.1']
    config = ca / 'server.cnf'
    config.write_text(
        '[req]\ndistinguished_name = dn\nprompt = no\n'
        f'[dn]\nO = TSlurm Insight\nCN = {domains[0] if domains else host}\n'
        '[v3_server]\nbasicConstraints = critical, CA:FALSE\n'
        'keyUsage = critical, digitalSignature, keyEncipherment\nextendedKeyUsage = serverAuth\n'
        f'subjectAltName = {", ".join(names)}\n'
        'subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid\n')
    key, crt, csr = server / 'server.key.new', server / 'server.crt.new', ca / 'server.csr'
    previous = os.umask(0o077)
    try:
        openssl('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-sha256', '-config', str(config),
                '-keyout', str(key), '-out', str(csr))
        openssl('x509', '-req', '-in', str(csr), '-CA', str(ca / 'ca.crt'), '-CAkey', str(ca / 'ca.key'),
                '-CAcreateserial', '-days', str(SERVER_DAYS), '-sha256',
                '-extfile', str(config), '-extensions', 'v3_server', '-out', str(crt))
        openssl('verify', '-CAfile', str(ca / 'ca.crt'), str(crt))
    finally:
        os.umask(previous)
    key.chmod(0o600)
    crt.chmod(0o644)
    os.replace(key, server / 'server.key')
    os.replace(crt, server / 'server.crt')


def expires_within(certificate, days):
    if not shutil.which('openssl'):
        raise ValueError('openssl 명령이 필요합니다')
    result = subprocess.run(['openssl', 'x509', '-in', str(certificate), '-noout',
                             '-checkend', str(days * 86400)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode != 0


def render(folder, manifest, host, domains, admin_hash, port=8443, grafana=None, lsc_db=None):
    host, domains = site_names(host, domains)
    grafana = grafana_upstream(grafana)
    lsc_db = lsc_db_address(lsc_db)
    if not 1024 <= port <= 65535:
        raise ValueError('Web port must be between 1024 and 65535')
    folder.mkdir(parents=True, exist_ok=True)
    names = [*domains, host]
    origins = [f'https://{name}:{port}' for name in names]
    # Reconfiguration preserves credentials, DB volumes and every site-owned file.
    secret_file = folder / 'credentials.json'
    if secret_file.exists():
        credentials = json.loads(secret_file.read_text())
    else:
        credentials = {key: secrets.token_hex(32) for key in ('root', 'db', 'jwt')}
    if 'lsc' not in credentials:
        credentials['lsc'] = secrets.token_hex(24)
    private_json(secret_file, credentials)
    env = {
        'PRODUCT_PROFILE': 'hpc', 'MONITORING_SCOPE': 'insight',
        'TERMINAL_ENABLED': 'false', 'DEMO_CHAT_ENABLED': 'false',
        'SECRET_KEY': credentials['jwt'], 'INITIAL_ADMIN_USERNAME': 'admin',
        'INITIAL_ADMIN_PASSWORD_HASH': admin_hash, 'CORS_ORIGINS': ','.join(origins),
        'ADMIN_DATABASE_URL': f"mysql+pymysql://insight:{credentials['db']}@mariadb:3306/insight_admin?charset=utf8mb4",
        'USER_DATABASE_URL': f"mysql+pymysql://insight:{credentials['db']}@mariadb:3306/desk_users?charset=utf8mb4",
    }
    # Generated values are loaded after site.env, so a site edit cannot change the delivery scope or secrets.
    write_private(folder / 'backend.env', ''.join(f"{k}='{v}'\n" for k, v in env.items()))
    write_private(folder / 'db.env', f"MARIADB_ROOT_PASSWORD={credentials['root']}\n")
    if not (folder / 'site.env').exists():
        write_private(folder / 'site.env', SITE_ENV)
    db_hash = native_hash(credentials['db'])
    write_public(folder / 'init.sql',
                 "CREATE DATABASE IF NOT EXISTS insight_admin CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
                 "CREATE DATABASE IF NOT EXISTS desk_users CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
                 f"CREATE USER IF NOT EXISTS 'insight'@'%' IDENTIFIED BY PASSWORD '{db_hash}';\n"
                 "GRANT ALL ON insight_admin.* TO 'insight'@'%';\nGRANT ALL ON desk_users.* TO 'insight'@'%';\n")

    # LSC: SSH private key for the approval-time sync, and connection details of the read-only DB account.
    (folder / 'secrets').mkdir(exist_ok=True)
    (folder / 'secrets').chmod(0o700)
    if lsc_db:
        address, _, db_port = lsc_db.rpartition(':')
        write_private(folder / 'lsc-db.env',
                      '# LSC가 Insight 가입 DB(desk_users.users)를 읽을 때 쓰는 읽기 전용 계정입니다.\n'
                      f'LSC_DB_HOST={address}\nLSC_DB_PORT={db_port}\nLSC_DB_NAME=desk_users\n'
                      f"LSC_DB_USER={LSC_DB_USER}\nLSC_DB_PASSWORD={credentials['lsc']}\n"
                      f'LSC_DB_JDBC_URL=jdbc:mariadb://{address}:{db_port}/desk_users\n')
    else:
        (folder / 'lsc-db.env').unlink(missing_ok=True)
    write_public(folder / 'nginx.conf', (ROOT / 'nginx.conf').read_text().replace('__GRAFANA__', grafana))

    prior = json.loads((folder / 'site.json').read_text()) if (folder / 'site.json').exists() else {}
    created = issue_ca(folder, host)
    if created or [prior.get('host'), prior.get('domains')] != [host, domains] \
            or not (folder / 'certs/server/server.crt').exists():
        issue_server(folder, host, domains)

    def service(name, **kwargs):
        return {'image': manifest['images'][name], 'platform': manifest['platform'],
                'pull_policy': 'never', 'restart': 'unless-stopped', **kwargs}
    services = {
        'mariadb': service('mariadb', env_file=['db.env'],
            command=['--character-set-server=utf8mb4', '--collation-server=utf8mb4_unicode_ci'],
            volumes=['db:/var/lib/mysql', './init.sql:/docker-entrypoint-initdb.d/01-init.sql:ro'],
            healthcheck={'test': ['CMD', 'healthcheck.sh', '--connect', '--innodb_initialized'],
                         'interval': '5s', 'timeout': '5s', 'retries': 30},
            # Published only when LSC needs to read the signup DB, and only on the configured address.
            **({'ports': [f'{lsc_db}:3306']} if lsc_db else {})),
        'backend': service('backend', env_file=['site.env', 'backend.env'],
            # LSC sync key (runtime/secrets/lsc_sync_key); an LSC on this server is reached through SERVER.
            volumes=['./secrets:/secrets:ro'], extra_hosts=[f'{SERVER}:host-gateway'],
            depends_on={'mariadb': {'condition': 'service_healthy'}},
            healthcheck={'test': ['CMD', 'python', '-c',
                "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/v1/health', timeout=3)"],
                'interval': '5s', 'timeout': '5s', 'retries': 30}),
        # The only port reachable from outside the server.
        'web': service('web', ports=[f'{port}:8443'],
            volumes=['./nginx.conf:/etc/nginx/conf.d/default.conf:ro', './certs/server:/etc/nginx/certs:ro'],
            # /grafana/ is forwarded to the Grafana installed on the server; it may start later than this stack.
            extra_hosts=[f'{SERVER}:host-gateway'],
            depends_on={'backend': {'condition': 'service_healthy'}}),
    }
    public_json(folder / 'compose.json', {'name': 'tslurm-insight', 'services': services, 'volumes': {'db': {}}})
    private_json(folder / 'site.json', {'host': host, 'domains': domains, 'port': port, 'grafana': grafana,
                                        'lsc_db': lsc_db,
                                        'admin_hash': admin_hash})


def compose(folder, *args, **kwargs):
    return run(['docker', 'compose', '-f', str(folder / 'compose.json'), *args], **kwargs)


def site(folder):
    path = folder / 'site.json'
    if not path.exists():
        raise ValueError('먼저 configure 를 실행하세요')
    return json.loads(path.read_text())


def configure(args):
    manifest = read_manifest(args.manifest)
    prior = json.loads((args.runtime / 'site.json').read_text()) if (args.runtime / 'site.json').exists() else {}
    host = args.host or prior.get('host') or input('관제 서버 IPv4 (VPN 접속 후 브라우저에 입력하는 주소): ').strip()
    domains = args.domain if args.domain is not None else prior.get('domains', [])
    if args.admin_password_prompt:
        password = getpass.getpass('Insight admin 초기 비밀번호: ')
        if not password or password != getpass.getpass('비밀번호 확인: '):
            raise ValueError('Passwords must match and not be empty')
        admin_hash = password_hash(password)
    else:
        # 초기 계정 admin/admin. 해시만 저장하며, 최초 로그인 후 변경해야 한다.
        admin_hash = prior.get('admin_hash') or password_hash('admin')
    render(args.runtime, manifest, host, domains, admin_hash, args.port or prior.get('port', 8443),
           args.grafana or prior.get('grafana'),
           args.lsc_db if args.lsc_db is not None else prior.get('lsc_db'))
    compose(args.runtime, 'config', '--quiet')
    data = site(args.runtime)
    print('설정 생성 완료.')
    for name in [*data['domains'], data['host']]:
        print(f"  접속 주소: https://{name}:{data['port']}")
    print(f"  PC에 한 번 신뢰 등록할 CA 인증서: {args.runtime / 'certs/ca/ca.crt'}")
    print(f"  /grafana/ 연결 대상: {data['grafana'].replace(SERVER, '이 서버')}  (Grafana root_url 은 /grafana/ 로 끝나야 함)")
    print(f"  현장 설정: {args.runtime / 'site.env'}")
    if data.get('lsc_db'):
        print(f"  LSC용 DB 포트: {data['lsc_db']}  (읽기 전용 계정 접속 정보: {args.runtime / 'lsc-db.env'})")


def inspect_image(ref, platform):
    """Engines with the containerd image store need the platform named; older engines lack the option."""
    for extra in (['--platform', platform], []):
        result = subprocess.run(['docker', 'image', 'inspect', *extra, ref], capture_output=True, text=True)
        if result.returncode == 0:
            info = json.loads(result.stdout)[0]
            if f"{info.get('Os')}/{info.get('Architecture')}" == platform:
                return info
    raise ValueError(f'{ref}: {platform} 이미지가 없습니다')


def fingerprint(info):
    # Image IDs differ between image stores (config digest vs. index digest); layer content does not.
    return hashlib.sha256('\n'.join(info['RootFS']['Layers']).encode()).hexdigest()


def checksum(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


BUNDLE_FILES = ('insight.py', 'nginx.conf', 'README.md')


def bundle(args):
    manifest = read_manifest(args.manifest)
    repo = ROOT.parents[1]
    out = args.output.resolve()
    if out.exists():
        raise ValueError('Choose a new output directory; existing bundles are never overwritten')
    run(['docker', 'info'], stdout=subprocess.DEVNULL)
    out.mkdir(parents=True)
    try:
        # An allowlist prevents copying local .env, DB files, existing delivery credentials or customer data.
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            for name in ('frontend/src', 'frontend/public', 'backend/app'):
                shutil.copytree(repo / name, stage / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            # The image builds are shared with the other deliveries; only runtime configuration differs.
            for name in ('frontend/package.json', 'frontend/package-lock.json', 'frontend/index.html',
                         'frontend/tsconfig.json', 'frontend/tsconfig.app.json', 'frontend/tsconfig.node.json',
                         'frontend/vite.config.ts', 'backend/requirements.txt',
                         'delivery/offline/Dockerfile.web', 'delivery/offline/Dockerfile.backend',
                         'delivery/offline/nginx.conf'):
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(repo / name, target)
            for name in ('web', 'backend'):
                run(['docker', 'buildx', 'build', '--load', '--provenance=false', '--platform', manifest['platform'],
                     '-f', str(stage / f'delivery/offline/Dockerfile.{name}'),
                     '-t', manifest['images'][name], str(stage)])
        for name in sorted(SERVICES - {'web', 'backend'}):
            run(['docker', 'pull', '--platform', manifest['platform'], manifest['images'][name]])
        manifest['image_ids'] = {name: fingerprint(inspect_image(ref, manifest['platform']))
                                 for name, ref in manifest['images'].items()}
        public_json(out / 'images.json', manifest)
        refs = list(manifest['images'].values())
        # Export only the delivery platform; engines without the option hold a single platform anyway.
        if subprocess.run(['docker', 'save', '--platform', manifest['platform'], '-o', str(out / 'images.tar'), *refs],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
            run(['docker', 'save', '-o', str(out / 'images.tar'), *refs])
        for name in BUNDLE_FILES:
            shutil.copyfile(ROOT / name, out / name)
        public_json(out / 'SHA256.json', {p.relative_to(out).as_posix(): checksum(p)
                                          for p in sorted(out.rglob('*')) if p.is_file()})
        print(f'납품 묶음 생성: {out}')
    except BaseException:
        (out / 'INCOMPLETE').write_text('Bundle generation failed. Do not deliver.\n')
        raise


def verify_bundle(folder):
    if (folder / 'INCOMPLETE').exists():
        raise ValueError('Incomplete bundle')
    checks = json.loads((folder / 'SHA256.json').read_text())
    if not {'images.json', 'images.tar', *BUNDLE_FILES} <= set(checks):
        raise ValueError('Bundle checksum manifest is incomplete')
    for name, expected in checks.items():
        parts = Path(name).parts
        if Path(name).is_absolute() or '..' in parts or len(parts) > 2 or checksum(folder / name) != expected:
            raise ValueError(f'Checksum mismatch: {name}')


def check_host(manifest, allow_emulation=False):
    run(['docker', 'compose', 'version'], stdout=subprocess.DEVNULL)
    engine = run(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], capture_output=True).stdout.strip()
    kind, _, machine = engine.partition('/')
    arch = {'x86_64': 'amd64', 'amd64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(machine)
    if not allow_emulation and (kind != 'linux' or manifest['platform'] != f'linux/{arch}'):
        raise ValueError(f"서버 Docker({engine})와 번들 이미지({manifest['platform']})의 CPU 종류가 다릅니다")


def check_images(manifest):
    for name, ref in manifest['images'].items():
        if fingerprint(inspect_image(ref, manifest['platform'])) != manifest.get('image_ids', {}).get(name):
            raise ValueError(f'{name}: image differs from the bundle, run load first')


def load(args):
    verify_bundle(ROOT)
    manifest = read_manifest(args.manifest)
    # Only permit the manifest protected by the bundle checksum.
    if args.manifest.resolve() != (ROOT / 'images.json').resolve():
        raise ValueError('Load requires the bundled images.json')
    check_host(manifest, args.allow_emulation)
    run(['docker', 'load', '-i', str(ROOT / 'images.tar')])
    check_images(manifest)
    print('이미지 적재 완료.')


def fetch(folder, path, seconds=120):
    """Request through the published HTTPS port, verifying the certificate against the private CA."""
    data = site(folder)
    context = ssl.create_default_context(cafile=str(folder / 'certs/ca/ca.crt'))
    deadline = time.monotonic() + seconds
    while True:
        try:
            with urllib.request.urlopen(f"https://127.0.0.1:{data['port']}{path}", timeout=5, context=context) as response:
                return json.load(response)
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise ValueError(f'{path}: 제한 시간 안에 응답하지 않았습니다 (docker compose ps / logs 확인)') from None
            time.sleep(2)


def sync_lsc_account(folder):
    """Create the read-only LSC account while the DB port is opened for it, and remove it otherwise."""
    account = f"'{LSC_DB_USER}'@'%'"
    if site(folder).get('lsc_db'):
        password = native_hash(json.loads((folder / 'credentials.json').read_text())['lsc'])
        sql = (f"CREATE USER IF NOT EXISTS {account} IDENTIFIED BY PASSWORD '{password}';\n"
               f"ALTER USER {account} IDENTIFIED BY PASSWORD '{password}';\n"
               f"GRANT SELECT ON desk_users.* TO {account};\n")
    else:
        sql = f'DROP USER IF EXISTS {account};\n'
    try:
        compose(folder, 'exec', '-T', 'mariadb', 'sh', '-c', 'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD"',
                input=sql, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        raise ValueError('LSC용 DB 계정을 준비하지 못했습니다 (docker compose logs mariadb 확인)') from None


def lsc_status(folder):
    """LSC is optional: report the DB port opened for it and whether the approval-time SSH would connect."""
    data, lines = site(folder), []
    if data.get('lsc_db'):
        lines.append(f"LSC DB: {data['lsc_db']} 에서 읽기 전용 계정({LSC_DB_USER})으로 접속 가능")
    code = ("from app.services.lsc_sync import check_lsc_connection as check; r = check(); "
            "print(('꺼짐 - ' if r.skipped else '정상 - ' if r.ok else '주의 - ') + r.detail)")
    result = subprocess.run(['docker', 'compose', '-f', str(folder / 'compose.json'), 'exec', '-T', 'backend',
                             'python', '-c', code], capture_output=True, text=True)
    answer = result.stdout.strip().splitlines()
    lines.append('LSC SSH: ' + (answer[-1] if result.returncode == 0 and answer else '점검하지 못했습니다'))
    return lines


def grafana_status(folder):
    """Grafana is outside this bundle: report how it answers through /grafana/ instead of failing Insight."""
    data = site(folder)
    target = data.get('grafana', f'{SERVER}:{GRAFANA_PORT}').replace(SERVER, '이 서버')
    context = ssl.create_default_context(cafile=str(folder / 'certs/ca/ca.crt'))
    try:
        with urllib.request.urlopen(f"https://127.0.0.1:{data['port']}/grafana/api/health",
                                    timeout=5, context=context) as response:
            if json.load(response).get('database') == 'ok':
                return f'Grafana: 정상 ({target})'
    except urllib.error.HTTPError as error:
        if error.code in (502, 504):
            return (f'Grafana: 주의 - {target} 에 연결되지 않습니다. '
                    'systemctl status grafana, 포트, 방화벽(Docker 대역 -> 서버)을 확인하세요.')
    except (OSError, ValueError):
        pass
    return ('Grafana: 주의 - 응답은 오지만 /grafana/ 경로로 제공되지 않습니다. '
            'Grafana 설정의 root_url 이 /grafana/ 로 끝나는지, serve_from_sub_path = true 인지 확인하세요.')


def up(args):
    manifest = read_manifest(args.manifest)
    check_host(manifest, args.allow_emulation)
    check_images(manifest)
    compose(args.runtime, 'config', '--quiet')
    compose(args.runtime, 'up', '-d', '--force-recreate', '--no-build', '--pull', 'never', '--remove-orphans')
    fetch(args.runtime, '/api/v1/health', seconds=240)
    sync_lsc_account(args.runtime)
    data = site(args.runtime)
    print(f"서비스 기동 완료: https://{([*data['domains'], data['host']])[0]}:{data['port']}  (점검: python3 insight.py check)")
    print(grafana_status(args.runtime))


def check(args):
    compose(args.runtime, 'ps')
    product = fetch(args.runtime, '/api/v1/config/product', seconds=20)
    features = set(product.get('features', []))
    allowed = {'gpu', 'server', 'job', 'power', 'network', 'signup', 'resource_reservations'}
    if product.get('product_name') != 'TSlurm Insight' or not {'gpu', 'server', 'job', 'power'} <= features \
            or not features <= allowed:
        raise ValueError('Unexpected product configuration')
    print('기능:', ', '.join(sorted(features)))
    print(grafana_status(args.runtime))
    for line in lsc_status(args.runtime):
        print(line)
    certificate = args.runtime / 'certs/server/server.crt'
    if expires_within(certificate, 0):
        print('주의: 서버 인증서가 만료되었습니다. renew-cert 를 실행하세요.')
    elif expires_within(certificate, RENEW_BEFORE_DAYS):
        print(f'주의: 서버 인증서가 {RENEW_BEFORE_DAYS}일 안에 만료됩니다. renew-cert 를 실행하세요.')
    print('PASS: HTTPS, Insight API 응답 확인. 브라우저 로그인과 대시보드 화면은 직접 확인합니다.')


def renew_cert(args):
    data = site(args.runtime)
    if args.install_cron:
        quote = shlex.quote
        command = (f'17 3 * * 1 cd {quote(str(ROOT))} && {quote(sys.executable)} insight.py '
                   f'--runtime {quote(str(args.runtime))} renew-cert '
                   f'>> {quote(str(args.runtime / "renew-cert.log"))} 2>&1 {CRON_MARK}')
        current = subprocess.run(['crontab', '-l'], capture_output=True, text=True)
        lines = [line for line in current.stdout.splitlines() if CRON_MARK not in line] if current.returncode == 0 else []
        run(['crontab', '-'], input='\n'.join([*lines, command]) + '\n')
        print('매주 월요일 03:17 에 만료 여부를 확인하도록 등록했습니다 (crontab -l 로 확인).')
        return
    certificate = args.runtime / 'certs/server/server.crt'
    if not args.force and certificate.exists() and not expires_within(certificate, RENEW_BEFORE_DAYS):
        print(f'서버 인증서 유효기간이 {RENEW_BEFORE_DAYS}일 넘게 남아 있어 그대로 둡니다.')
        return
    if expires_within(args.runtime / 'certs/ca/ca.crt', SERVER_DAYS):
        print('주의: CA 인증서 만료가 가까워 서버 인증서 수명이 CA보다 깁니다. CA 재발급과 PC 재등록을 계획하세요.')
    issue_server(args.runtime, data['host'], data['domains'])
    # nginx reads the bind-mounted directory again on reload; a stopped stack picks it up at the next start.
    reloaded = subprocess.run(['docker', 'compose', '-f', str(args.runtime / 'compose.json'),
                               'exec', '-T', 'web', 'nginx', '-s', 'reload'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    print('서버 인증서를 재발급했습니다.' + (' Nginx에 반영했습니다.' if reloaded else ' 다음 기동 때 반영됩니다.'))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest', type=Path, default=ROOT / 'images.json')
    p.add_argument('--runtime', type=Path, default=ROOT / 'runtime')
    p.add_argument('--allow-emulation', action='store_true',
                   help='시험용: Docker CPU 종류가 번들과 달라도 진행합니다')
    sub = p.add_subparsers(dest='command', required=True)
    c = sub.add_parser('configure', help='현장 설정·인증서·Compose 파일 생성')
    c.add_argument('--host', help='서버 IPv4')
    c.add_argument('--domain', action='append', help='접속에 쓸 도메인 (여러 번 지정 가능)')
    c.add_argument('--port', type=int)
    c.add_argument('--grafana', help='서버에 올린 Grafana 포트 (기본 3000). 다른 서버면 IPv4:포트')
    c.add_argument('--lsc-db', help='LSC가 가입 DB를 읽도록 MariaDB를 열 주소 (예: 127.0.0.1:13306). 닫으려면 off')
    c.add_argument('--admin-password-prompt', action='store_true', help='초기 admin 비밀번호를 직접 입력')
    b = sub.add_parser('bundle', help='이미지 빌드·내려받기 후 납품 묶음 생성 (인터넷 필요)')
    b.add_argument('--output', type=Path, required=True)
    for name, text in (('load', '번들 이미지 적재'), ('up', '기동 또는 설정 반영'), ('check', '동작 점검')):
        sub.add_parser(name, help=text)
    r = sub.add_parser('renew-cert', help='만료가 가까운 서버 인증서 재발급')
    r.add_argument('--force', action='store_true')
    r.add_argument('--install-cron', action='store_true', help='주 1회 자동 확인을 crontab에 등록')
    args = p.parse_args()
    args.runtime = args.runtime.resolve()
    try:
        globals()[args.command.replace('-', '_')](args)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        # Subprocess output may contain credentials: do not print captured stdout/stderr.
        print(f'ERROR: {error if not isinstance(error, subprocess.CalledProcessError) else "command failed; check service status"}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

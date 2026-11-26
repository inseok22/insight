#!/usr/bin/env python3
"""TSlurm Insight delivery tooling: HTTPS 8443, private CA, Grafana and Prometheus in one Compose project.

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
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent
SERVICES = {'web', 'backend', 'mariadb', 'grafana', 'prometheus'}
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

# 관제 화면 주소. 같은 서버 Grafana는 접속 주소가 바뀌어도 되도록 상대 경로를 씁니다.
# 예: GPU_URL='/grafana/d/<uid>/<이름>?orgId=1&kiosk'
# GPU, Server 는 번들에 포함된 대시보드(dashboards/gpu.json, server.json)를 가리킵니다.
GPU_URL='/grafana/d/dcgm/gpu?orgId=1&kiosk'
NODE_URL='/grafana/d/rYdddlPWk/server?orgId=1&kiosk'
JOB_URL=''
POWER_URL=''
# Network: 주소를 넣으면 메뉴가 나타나고, 비우면 메뉴와 직접 경로가 함께 닫힙니다.
SNMP_URL=''

# 가입신청·승인 관리
SIGNUP_ENABLED=true
# 승인 시 LSC(OpenLDAP) 동기화. 구축 후 true 로 바꾸고 접속 정보를 채웁니다.
LSC_SYNC_ENABLED=false
#LSC_SSH_HOST=
#LSC_SSH_PORT=22
#LSC_SSH_USER=root
#LSC_SSH_KEY_PATH=/secrets/lsc_sync_key

# 자원예약. slurmrestd 주소·계정·JWT 토큰이 있어야 조회/예약이 동작합니다.
RESOURCE_RESERVATIONS_ENABLED=true
#SLURM_REST_BASE_URL='http://<slurm서버>:6820'
#SLURM_REST_API_VERSION=v0.0.44
#SLURM_REST_USER_NAME=
#SLURM_REST_USER_TOKEN=
# Desk 연동 API 키 (연동할 때만)
#TD_API_KEY=
"""

PROMETHEUS = """\
# 현장 설정 파일입니다. configure 를 다시 실행해도 덮어쓰지 않습니다.
# 수집 대상은 targets/ 아래 파일에 적습니다. 이 파일을 고친 경우에만 재시작이 필요합니다:
#   python3 insight.py up
global:
  scrape_interval: 15s

scrape_configs:
%s"""

PROMETHEUS_JOB = """\
  - job_name: '{job}'
    scrape_interval: {interval}
    file_sd_configs:
      - files: [/etc/prometheus/targets/{name}.yml]
        refresh_interval: 1m
"""

# target file -> (job name, exporter, default port, scrape interval).
# node/dcgm job names and intervals follow the monitoring setup the bundled dashboards were built on.
EXPORTERS = {'node': ('node exporter', 'node_exporter', 9100, '15s'),
             'dcgm': ('dcgm exporter', 'dcgm-exporter', 9400, '60s'),
             'slurm': ('slurm', 'Slurm exporter', 8080, '15s'),
             'ipmi': ('ipmi', 'ipmi_exporter', 9290, '60s')}
# Dashboards exported from that setup reference this Prometheus datasource uid.
DATASOURCE_UID = 'cf187kgi2k4xsd'

TARGETS = """\
# {exporter} 수집 대상. 저장하면 1분 안에 자동 반영됩니다 (재시작 불필요).
# 기본 포트는 {port} 이며 실제 설치한 포트로 적습니다.
# 이 서버 자신을 수집할 때는 localhost 가 아니라 서버 IP 또는 host.docker.internal 을 씁니다.
#
# - targets: ['10.0.0.11:{port}']
#   labels:
#     hostname: GPU
# - targets: ['10.0.0.12:{port}']
#   labels:
#     hostname: CPUNode1
[]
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
    """Containers run as other users (grafana 472, prometheus 65534): do not depend on the host umask."""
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
        raise ValueError('Manifest requires platform linux/amd64 or linux/arm64 and all five images')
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


def render(folder, manifest, host, domains, admin_hash, port=8443):
    host, domains = site_names(host, domains)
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
    # MariaDB accepts mysql_native_password hashes, so no DB user password in the init SQL.
    db_hash = '*' + hashlib.sha1(hashlib.sha1(credentials['db'].encode()).digest()).hexdigest().upper()
    write_public(folder / 'init.sql',
                 "CREATE DATABASE IF NOT EXISTS insight_admin CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
                 "CREATE DATABASE IF NOT EXISTS desk_users CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
                 f"CREATE USER IF NOT EXISTS 'insight'@'%' IDENTIFIED BY PASSWORD '{db_hash}';\n"
                 "GRANT ALL ON insight_admin.* TO 'insight'@'%';\nGRANT ALL ON desk_users.* TO 'insight'@'%';\n")

    if not (folder / 'prometheus.yml').exists():
        write_public(folder / 'prometheus.yml', PROMETHEUS % ''.join(
            PROMETHEUS_JOB.format(name=name, job=job, interval=interval)
            for name, (job, _, _, interval) in EXPORTERS.items()))
    for name, (_, exporter, default_port, _) in EXPORTERS.items():
        if not (folder / f'targets/{name}.yml').exists():
            write_public(folder / f'targets/{name}.yml', TARGETS.format(exporter=exporter, port=default_port))
    datasource = folder / 'provisioning/datasources/prometheus.yaml'
    if not datasource.exists():
        # Site-owned: change uid here if imported dashboards reference another datasource uid.
        public_json(datasource, {'apiVersion': 1, 'datasources': [{
            'name': 'prometheus', 'uid': DATASOURCE_UID, 'type': 'prometheus', 'access': 'proxy',
            'url': 'http://prometheus:9090', 'isDefault': True, 'editable': False}]})
    public_json(folder / 'provisioning/dashboards/provider.yaml', {'apiVersion': 1, 'providers': [{
        'name': 'insight', 'type': 'file', 'allowUiUpdates': True, 'updateIntervalSeconds': 30,
        'options': {'path': '/var/lib/grafana/dashboards'}}]})
    # Empty plugins/alerting folders keep Grafana from logging missing-directory errors at startup.
    for name in ('provisioning', 'provisioning/plugins', 'provisioning/alerting', 'dashboards', 'targets'):
        (folder / name).mkdir(exist_ok=True)
        (folder / name).chmod(0o755)
    # Bundled dashboards are copied once; later edits or replacements in runtime/dashboards are kept.
    for source in sorted((ROOT / 'dashboards').glob('*.json')):
        if not (folder / 'dashboards' / source.name).exists():
            write_public(folder / 'dashboards' / source.name, source.read_text())
    write_public(folder / 'nginx.conf', (ROOT / 'nginx.conf').read_text())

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
                         'interval': '5s', 'timeout': '5s', 'retries': 30}),
        'backend': service('backend', env_file=['site.env', 'backend.env'],
            depends_on={'mariadb': {'condition': 'service_healthy'}},
            healthcheck={'test': ['CMD', 'python', '-c',
                "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/v1/health', timeout=3)"],
                'interval': '5s', 'timeout': '5s', 'retries': 30}),
        # The only port reachable from outside the server.
        'web': service('web', ports=[f'{port}:8443'],
            volumes=['./nginx.conf:/etc/nginx/conf.d/default.conf:ro', './certs/server:/etc/nginx/certs:ro'],
            depends_on={'backend': {'condition': 'service_healthy'}, 'grafana': {'condition': 'service_started'}}),
        'grafana': service('grafana', environment={
            'GF_SERVER_ROOT_URL': f'{origins[0]}/grafana/', 'GF_SERVER_SERVE_FROM_SUB_PATH': 'true',
            'GF_SECURITY_ALLOW_EMBEDDING': 'true', 'GF_SECURITY_COOKIE_SECURE': 'true',
            # 로그인 없이 보기 전용. 편집·가져오기는 /grafana/login 의 관리자 계정으로 한다.
            'GF_AUTH_ANONYMOUS_ENABLED': 'true', 'GF_AUTH_ANONYMOUS_ORG_ROLE': 'Viewer',
            'GF_USERS_ALLOW_SIGN_UP': 'false',
            'GF_ANALYTICS_REPORTING_ENABLED': 'false', 'GF_ANALYTICS_CHECK_FOR_UPDATES': 'false',
            'GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES': 'false'},
            volumes=['grafana:/var/lib/grafana', './provisioning:/etc/grafana/provisioning:ro',
                     './dashboards:/var/lib/grafana/dashboards:ro']),
        # Loopback only, for `check` and on-server troubleshooting.
        'prometheus': service('prometheus', ports=['127.0.0.1:19090:9090'],
            command=['--config.file=/etc/prometheus/prometheus.yml', '--storage.tsdb.path=/prometheus',
                     '--storage.tsdb.retention.time=30d'],
            extra_hosts=['host.docker.internal:host-gateway'],
            volumes=['./prometheus.yml:/etc/prometheus/prometheus.yml:ro',
                     './targets:/etc/prometheus/targets:ro', 'metrics:/prometheus']),
    }
    public_json(folder / 'compose.json', {'name': 'tslurm-insight', 'services': services,
                                          'volumes': {'db': {}, 'grafana': {}, 'metrics': {}}})
    private_json(folder / 'site.json', {'host': host, 'domains': domains, 'port': port, 'admin_hash': admin_hash})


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
    render(args.runtime, manifest, host, domains, admin_hash, args.port or prior.get('port', 8443))
    compose(args.runtime, 'config', '--quiet')
    data = site(args.runtime)
    print('설정 생성 완료.')
    for name in [*data['domains'], data['host']]:
        print(f"  접속 주소: https://{name}:{data['port']}")
    print(f"  PC에 한 번 신뢰 등록할 CA 인증서: {args.runtime / 'certs/ca/ca.crt'}")
    print(f"  현장 설정: {args.runtime / 'site.env'}, 수집 대상: {args.runtime / 'targets'}/")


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
        shutil.copytree(ROOT / 'dashboards', out / 'dashboards')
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


def up(args):
    manifest = read_manifest(args.manifest)
    check_host(manifest, args.allow_emulation)
    check_images(manifest)
    compose(args.runtime, 'config', '--quiet')
    compose(args.runtime, 'up', '-d', '--force-recreate', '--no-build', '--pull', 'never', '--remove-orphans')
    fetch(args.runtime, '/api/v1/health', seconds=240)
    fetch(args.runtime, '/grafana/api/health', seconds=120)
    data = site(args.runtime)
    print(f"서비스 기동 완료: https://{([*data['domains'], data['host']])[0]}:{data['port']}  (점검: python3 insight.py check)")


def check(args):
    compose(args.runtime, 'ps')
    product = fetch(args.runtime, '/api/v1/config/product', seconds=20)
    features = set(product.get('features', []))
    allowed = {'gpu', 'server', 'job', 'power', 'network', 'signup', 'resource_reservations'}
    if product.get('product_name') != 'TSlurm Insight' or not {'gpu', 'server', 'job', 'power'} <= features \
            or not features <= allowed:
        raise ValueError('Unexpected product configuration')
    if fetch(args.runtime, '/grafana/api/health', seconds=20).get('database') != 'ok':
        raise ValueError('Grafana is not healthy')
    with urllib.request.urlopen('http://127.0.0.1:19090/api/v1/targets?state=active', timeout=10) as response:
        targets = json.load(response)['data']['activeTargets']
    jobs = {}
    for target in targets:
        counts = jobs.setdefault(target['labels'].get('job', '?'), [0, 0])
        counts[0 if target.get('health') == 'up' else 1] += 1
    print('기능:', ', '.join(sorted(features)))
    for name, (job, *_) in EXPORTERS.items():
        up_count, down = jobs.get(job, [0, 0])
        print(f'수집 {job}: 정상 {up_count}, 실패 {down}'
              + ('' if up_count + down else f'  (targets/{name}.yml 이 비어 있음)'))
    certificate = args.runtime / 'certs/server/server.crt'
    if expires_within(certificate, 0):
        print('주의: 서버 인증서가 만료되었습니다. renew-cert 를 실행하세요.')
    elif expires_within(certificate, RENEW_BEFORE_DAYS):
        print(f'주의: 서버 인증서가 {RENEW_BEFORE_DAYS}일 안에 만료됩니다. renew-cert 를 실행하세요.')
    print('PASS: HTTPS, Insight API, Grafana 응답 확인. 브라우저 로그인과 대시보드 화면은 직접 확인합니다.')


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

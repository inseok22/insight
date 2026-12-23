import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('insight', ROOT / 'insight.py')
insight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(insight)

OPENSSL = shutil.which('openssl')


def text(*args):
    return subprocess.run(['openssl', *args], check=True, capture_output=True, text=True).stdout


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / 'runtime'
        self.manifest = {'platform': 'linux/amd64', 'images': {key: f'example/{key}:1' for key in insight.SERVICES}}
        self.hash = insight.password_hash('test-only-password')
        for name in ('issue_ca', 'issue_server'):
            patcher = patch.object(insight, name, return_value=True)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def render(self, host='10.2.3.4', domains=(), port=8443, grafana=None, lsc_db=None):
        insight.render(self.folder, self.manifest, host, list(domains), self.hash, port, grafana, lsc_db)
        return json.loads((self.folder / 'compose.json').read_text())

    def env(self, name='backend.env'):
        return dict(line.split('=', 1) for line in (self.folder / name).read_text().splitlines()
                    if line and not line.startswith('#'))

    def test_only_https_port_is_published_outside_the_server(self):
        services = self.render()['services']
        self.assertEqual(set(services), insight.SERVICES)
        self.assertEqual(services['web']['ports'], ['8443:8443'])
        for name in ('mariadb', 'backend'):
            self.assertNotIn('ports', services[name])
        self.assertEqual(self.render(port=9443)['services']['web']['ports'], ['9443:8443'])
        nginx = (self.folder / 'nginx.conf').read_text()
        self.assertIn('listen 8443 ssl;', nginx)
        self.assertNotRegex(nginx, r'listen\s+80\b')
        # The CA key directory must never be mounted into a container.
        self.assertNotIn('certs/ca', json.dumps(services))
        self.assertIn('./certs/server:/etc/nginx/certs:ro', services['web']['volumes'])

    def test_backend_scope_is_generated_last_and_holds_no_plaintext_password(self):
        services = self.render(domains=['insight.example.test'])['services']
        self.assertEqual(services['backend']['env_file'], ['site.env', 'backend.env'])
        env = self.env()
        self.assertEqual(env['MONITORING_SCOPE'], "'insight'")
        self.assertEqual(env['PRODUCT_PROFILE'], "'hpc'")
        self.assertEqual(env['TERMINAL_ENABLED'], "'false'")
        self.assertEqual(env['DEMO_CHAT_ENABLED'], "'false'")
        self.assertEqual(env['CORS_ORIGINS'], "'https://insight.example.test:8443,https://10.2.3.4:8443'")
        self.assertNotIn('INITIAL_ADMIN_PASSWORD', {key for key in env if not key.endswith('_HASH')})
        everything = ''.join(p.read_text() for p in self.folder.rglob('*') if p.is_file())
        self.assertNotIn('test-only-password', everything)
        for name in ('backend.env', 'db.env', 'site.env', 'credentials.json', 'site.json'):
            self.assertEqual((self.folder / name).stat().st_mode & 0o777, 0o600, name)

    def test_site_defaults_enable_signup_and_reservations_but_not_lsc(self):
        self.render()
        env = self.env('site.env')
        self.assertEqual((env['SIGNUP_ENABLED'], env['RESOURCE_RESERVATIONS_ENABLED'], env['LSC_SYNC_ENABLED']),
                         ('true', 'true', 'false'))
        for key in ('JOB_URL', 'POWER_URL', 'SNMP_URL'):
            self.assertEqual(env[key], "''")
        # GPU/Server open the existing Grafana dashboards through a same-origin path, whatever the access address.
        self.assertEqual(env['GPU_URL'], "'/grafana/d/dcgm/gpu?orgId=1&kiosk'")
        self.assertEqual(env['NODE_URL'], "'/grafana/d/rYdddlPWk/server?orgId=1&kiosk'")
        # Commented defaults must not override backend defaults with empty values.
        self.assertFalse({'TD_API_KEY', 'SLURM_REST_USER_TOKEN', 'SLURM_REST_BASE_URL', 'SLURM_RESERVATION_PARTITION',
                          'DESK_PASSWORD_SCHEME', 'LSC_SSH_HOST', 'LSC_SSH_PORT', 'LSC_SYNC_COMMAND'} & set(env))
        self.assertIn('#SLURM_RESERVATION_PARTITION=', (self.folder / 'site.env').read_text())
        self.assertIn('#DESK_PASSWORD_SCHEME=argon2', (self.folder / 'site.env').read_text())

    def test_grafana_and_prometheus_are_not_part_of_the_bundle(self):
        compose = self.render()
        self.assertEqual(set(compose['services']), {'web', 'backend', 'mariadb'})
        self.assertEqual(compose['volumes'], {'db': {}})
        for name in ('prometheus.yml', 'targets', 'dashboards', 'provisioning'):
            self.assertFalse((self.folder / name).exists(), name)
        self.assertFalse((ROOT / 'dashboards').exists())

    def test_grafana_path_is_forwarded_to_the_server_installation(self):
        web = self.render()['services']['web']
        self.assertEqual(web['extra_hosts'], ['host.docker.internal:host-gateway'])
        self.assertEqual(set(web['depends_on']), {'backend'})
        for value, upstream in ((None, 'host.docker.internal:3000'), ('3001', 'host.docker.internal:3001'),
                                ('localhost:3001', 'host.docker.internal:3001'),
                                ('127.0.0.1:3000', 'host.docker.internal:3000'), ('10.0.0.5:3000', '10.0.0.5:3000')):
            with self.subTest(value=value):
                self.render(grafana=value)
                nginx = (self.folder / 'nginx.conf').read_text()
                self.assertIn(f'proxy_pass http://{upstream};', nginx)
                self.assertNotIn('__GRAFANA__', nginx)
                self.assertEqual(json.loads((self.folder / 'site.json').read_text())['grafana'], upstream)
        # The value lands in the Nginx configuration: nothing but a port or IPv4:port is accepted.
        for value in ('grafana.example.test:3000', '10.0.0.5', '10.0.0.5:0', '10.0.0.5:70000',
                      '3000; return 200', '10.0.0.5:3000/x', 'http://10.0.0.5:3000', '[::1]:3000'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.render(grafana=value)

    def test_lsc_database_port_is_closed_unless_requested(self):
        services = self.render()['services']
        self.assertNotIn('ports', services['mariadb'])
        self.assertFalse((self.folder / 'lsc-db.env').exists())
        # The sync key folder is root-only on the server and read-only in the container.
        self.assertIn('./secrets:/secrets:ro', services['backend']['volumes'])
        self.assertEqual((self.folder / 'secrets').stat().st_mode & 0o777, 0o700)
        self.assertEqual(services['backend']['extra_hosts'], ['host.docker.internal:host-gateway'])

        services = self.render(lsc_db='127.0.0.1:13306')['services']
        self.assertEqual(services['mariadb']['ports'], ['127.0.0.1:13306:3306'])
        self.assertNotIn('ports', services['backend'])
        details = (self.folder / 'lsc-db.env').read_text()
        self.assertEqual((self.folder / 'lsc-db.env').stat().st_mode & 0o777, 0o600)
        credentials = json.loads((self.folder / 'credentials.json').read_text())
        self.assertIn('LSC_DB_USER=lsc_reader', details)
        self.assertIn(f"LSC_DB_PASSWORD={credentials['lsc']}", details)
        self.assertIn('jdbc:mariadb://127.0.0.1:13306/desk_users', details)
        # LSC never receives the application or root database passwords.
        for key in ('root', 'db', 'jwt'):
            self.assertNotIn(credentials[key], details)
        self.assertEqual(len({credentials[key] for key in ('root', 'db', 'jwt', 'lsc')}), 4)
        self.assertNotIn(credentials['lsc'], (self.folder / 'compose.json').read_text())
        self.assertNotIn(credentials['lsc'], (self.folder / 'init.sql').read_text())

        self.assertNotIn('ports', self.render(lsc_db='off')['services']['mariadb'])
        self.assertFalse((self.folder / 'lsc-db.env').exists())
        for value in ('13306', 'localhost:13306', '127.0.0.1:80', '127.0.0.1:70000', '127.0.0.1:13306:3306',
                      '127.0.0.1:13306; x', 'db.example.test:13306'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.render(lsc_db=value)

    def test_lsc_account_is_read_only_and_removed_when_the_port_is_closed(self):
        calls = []
        with patch.object(insight, 'compose', side_effect=lambda *a, **k: calls.append((a, k))):
            self.render(lsc_db='127.0.0.1:13306')
            insight.sync_lsc_account(self.folder)
            self.render(lsc_db='off')
            insight.sync_lsc_account(self.folder)
        opened, closed = (call[1]['input'] for call in calls)
        credentials = json.loads((self.folder / 'credentials.json').read_text())
        self.assertIn("GRANT SELECT ON desk_users.* TO 'lsc_reader'@'%'", opened)
        self.assertNotRegex(opened, r'GRANT (ALL|INSERT|UPDATE|DELETE)|insight_admin')
        # Only the password hash travels to the database client, never the password itself.
        self.assertIn(insight.native_hash(credentials['lsc']), opened)
        self.assertNotIn(credentials['lsc'], opened)
        self.assertNotIn(credentials['lsc'], json.dumps([str(call[0]) for call in calls]))
        self.assertEqual(closed.strip(), "DROP USER IF EXISTS 'lsc_reader'@'%';")

    def test_reconfigure_preserves_site_files_and_credentials(self):
        self.render()
        credentials = (self.folder / 'credentials.json').read_text()
        edited = {'site.env': "GPU_URL='/grafana/d/a/gpu'\n"}
        for name, value in edited.items():
            (self.folder / name).write_text(value)
        self.render(host='10.9.9.9', domains=['new.example.test'])
        for name, value in edited.items():
            self.assertEqual((self.folder / name).read_text(), value, name)
        self.assertEqual((self.folder / 'credentials.json').read_text(), credentials)
        self.assertIn('https://new.example.test:8443', self.env()['CORS_ORIGINS'])

    def test_server_certificate_is_reissued_only_when_names_change(self):
        (self.folder / 'certs/server').mkdir(parents=True)
        self.issue_ca.return_value = False
        self.render()
        self.assertEqual(self.issue_server.call_count, 1)
        (self.folder / 'certs/server/server.crt').write_text('placeholder')
        self.render()
        self.assertEqual(self.issue_server.call_count, 1)
        self.render(domains=['insight.example.test'])
        self.assertEqual(self.issue_server.call_count, 2)
        self.assertEqual(self.issue_server.call_args.args[1:], ('10.2.3.4', ['insight.example.test']))

    def test_invalid_addresses_and_ports_are_rejected(self):
        for host, domains, port in (('not-an-ip', [], 8443), ('10.2.3.4', ['bad domain'], 8443),
                                    ('10.2.3.4', ['-bad.example'], 8443), ('10.2.3.4', ['10.2.3.5'], 8443),
                                    ('10.2.3.4', ['a.example;rm'], 8443), ('10.2.3.4', [], 443),
                                    ('10.2.3.4', [], 70000)):
            with self.subTest(host=host, domains=domains, port=port):
                with self.assertRaises(ValueError):
                    self.render(host=host, domains=domains, port=port)

    def test_manifest_requires_pinned_images(self):
        path = Path(self.tmp.name) / 'images.json'
        for images in ({**self.manifest['images'], 'web': 'example/web:latest'},
                       {**self.manifest['images'], 'web': 'example/web'},
                       {key: value for key, value in self.manifest['images'].items() if key != 'mariadb'},
                       {**self.manifest['images'], 'grafana': 'grafana/grafana:12.2.0'}):
            path.write_text(json.dumps({'platform': 'linux/amd64', 'images': images}))
            with self.assertRaises(ValueError):
                insight.read_manifest(path)
        self.assertEqual(insight.read_manifest(ROOT / 'images.json')['platform'], 'linux/amd64')


@unittest.skipUnless(OPENSSL, 'openssl is required')
class CertificateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_private_ca_signs_a_server_certificate_for_every_access_name(self):
        self.assertTrue(insight.issue_ca(self.folder, '10.2.3.4'))
        insight.issue_server(self.folder, '10.2.3.4', ['insight.example.test'])
        ca, server = self.folder / 'certs/ca', self.folder / 'certs/server'
        self.assertEqual(sorted(p.name for p in server.iterdir()), ['server.crt', 'server.key'])
        self.assertEqual((ca / 'ca.key').stat().st_mode & 0o777, 0o600)
        self.assertEqual((server / 'server.key').stat().st_mode & 0o777, 0o600)
        subprocess.run(['openssl', 'verify', '-CAfile', str(ca / 'ca.crt'), str(server / 'server.crt')],
                       check=True, capture_output=True)
        details = text('x509', '-in', str(server / 'server.crt'), '-noout', '-text')
        for name in ('DNS:insight.example.test', 'DNS:localhost', 'IP Address:10.2.3.4', 'IP Address:127.0.0.1'):
            self.assertIn(name, details)
        self.assertIn('TLS Web Server Authentication', details)
        self.assertIn('CA:FALSE', details)
        self.assertIn('CA:TRUE', text('x509', '-in', str(ca / 'ca.crt'), '-noout', '-text'))
        self.assertFalse(insight.expires_within(server / 'server.crt', insight.SERVER_DAYS - 2))
        self.assertTrue(insight.expires_within(server / 'server.crt', insight.SERVER_DAYS + 2))

    def test_renewal_keeps_the_ca_and_replaces_only_the_server_certificate(self):
        insight.issue_ca(self.folder, '10.2.3.4')
        insight.issue_server(self.folder, '10.2.3.4', [])
        ca_before = (self.folder / 'certs/ca/ca.crt').read_bytes()
        server_before = (self.folder / 'certs/server/server.crt').read_bytes()
        self.assertFalse(insight.issue_ca(self.folder, '10.2.3.4'))
        insight.issue_server(self.folder, '10.2.3.4', [])
        self.assertEqual((self.folder / 'certs/ca/ca.crt').read_bytes(), ca_before)
        self.assertNotEqual((self.folder / 'certs/server/server.crt').read_bytes(), server_before)
        subprocess.run(['openssl', 'verify', '-CAfile', str(self.folder / 'certs/ca/ca.crt'),
                        str(self.folder / 'certs/server/server.crt')], check=True, capture_output=True)


if __name__ == '__main__':
    unittest.main()

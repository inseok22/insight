import importlib.util
import json
from pathlib import Path
import re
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

    def render(self, host='10.2.3.4', domains=(), port=8443):
        insight.render(self.folder, self.manifest, host, list(domains), self.hash, port)
        return json.loads((self.folder / 'compose.json').read_text())

    def env(self, name='backend.env'):
        return dict(line.split('=', 1) for line in (self.folder / name).read_text().splitlines()
                    if line and not line.startswith('#'))

    def test_only_https_port_is_published_outside_the_server(self):
        services = self.render()['services']
        self.assertEqual(set(services), insight.SERVICES)
        self.assertEqual(services['web']['ports'], ['8443:8443'])
        self.assertEqual(services['prometheus']['ports'], ['127.0.0.1:19090:9090'])
        for name in ('mariadb', 'backend', 'grafana'):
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
        # GPU/Server open the bundled dashboards through a same-origin path, whatever the access address.
        self.assertEqual(env['GPU_URL'], "'/grafana/d/dcgm/gpu?orgId=1&kiosk'")
        self.assertEqual(env['NODE_URL'], "'/grafana/d/rYdddlPWk/server?orgId=1&kiosk'")
        # Commented defaults must not override backend defaults with empty values.
        self.assertFalse({'TD_API_KEY', 'SLURM_REST_USER_TOKEN', 'SLURM_REST_BASE_URL'} & set(env))

    def test_grafana_is_view_only_under_the_same_origin_subpath(self):
        grafana = self.render(domains=['insight.example.test'])['services']['grafana']['environment']
        self.assertEqual(grafana['GF_SERVER_ROOT_URL'], 'https://insight.example.test:8443/grafana/')
        self.assertEqual(grafana['GF_SERVER_SERVE_FROM_SUB_PATH'], 'true')
        self.assertEqual((grafana['GF_AUTH_ANONYMOUS_ENABLED'], grafana['GF_AUTH_ANONYMOUS_ORG_ROLE']),
                         ('true', 'Viewer'))
        self.assertEqual(grafana['GF_SECURITY_COOKIE_SECURE'], 'true')
        self.assertNotIn('GF_SECURITY_ADMIN_PASSWORD', grafana)
        for name in ('datasources', 'dashboards', 'plugins', 'alerting'):
            self.assertTrue((self.folder / 'provisioning' / name).is_dir(), name)

    def test_prometheus_reads_target_files_and_keeps_thirty_days(self):
        prometheus = self.render()['services']['prometheus']
        self.assertIn('--storage.tsdb.retention.time=30d', prometheus['command'])
        config = (self.folder / 'prometheus.yml').read_text()
        for name, job in (('node', 'node exporter'), ('dcgm', 'dcgm exporter'), ('slurm', 'slurm'), ('ipmi', 'ipmi')):
            self.assertIn(f"job_name: '{job}'", config)
            self.assertIn(f'/etc/prometheus/targets/{name}.yml', config)
            target = self.folder / f'targets/{name}.yml'
            self.assertEqual(target.read_text().splitlines()[-1], '[]')
            self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_bundled_dashboards_match_the_datasource_and_menu_addresses(self):
        self.render()
        datasource = json.loads((self.folder / 'provisioning/datasources/prometheus.yaml').read_text())['datasources'][0]
        self.assertEqual((datasource['uid'], datasource['url']), (insight.DATASOURCE_UID, 'http://prometheus:9090'))
        env = self.env('site.env')
        for name, key in (('gpu.json', 'GPU_URL'), ('server.json', 'NODE_URL')):
            shipped = (ROOT / 'dashboards' / name).read_text()
            self.assertEqual((self.folder / 'dashboards' / name).read_text(), shipped)
            dashboard = json.loads(shipped)
            self.assertIn(f"/grafana/d/{dashboard['uid']}/", env[key])
            # Every fixed Prometheus reference in the export must resolve to the provisioned datasource.
            fixed = {uid for uid in re.findall(r'"type": "prometheus", "uid": "([^"$]+)"', json.dumps(dashboard))}
            self.assertLessEqual(fixed, {insight.DATASOURCE_UID})

    def test_reconfigure_preserves_site_files_and_credentials(self):
        self.render()
        credentials = (self.folder / 'credentials.json').read_text()
        edited = {'site.env': "GPU_URL='/grafana/d/a/gpu'\n", 'prometheus.yml': '# edited\n',
                  'dashboards/gpu.json': '{"uid": "dcgm", "title": "edited"}\n',
                  'targets/node.yml': "- targets: ['10.0.0.9:9100']\n",
                  'provisioning/datasources/prometheus.yaml': '{"edited": true}\n'}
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
                       {key: value for key, value in self.manifest['images'].items() if key != 'grafana'}):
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

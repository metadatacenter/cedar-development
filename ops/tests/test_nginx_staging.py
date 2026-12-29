"""Run the staging host's own nginx files and check what reaches a service and what reaches a browser.

CEDAR_NGINX_STAGING_CONFIG names another copy of /etc/nginx to test, such as one fetched from the host.
"""
import concurrent.futures
import http.client
import http.server
import json
import os
import pathlib
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

from test_nginx_rate_limits import BURST, LIMITED, ORIGIN, UNLIMITED, Server

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIG = pathlib.Path(os.environ.get('CEDAR_NGINX_STAGING_CONFIG', ROOT / 'os-mirror/staging-ubuntu/etc/nginx'))
SERVICES = ('artifact', 'bridge', 'group', 'messaging', 'monitor', 'open', 'repo', 'resource', 'terminology', 'user', 'worker')
FORGED = {
    'Forwarded': 'host=forged.example;proto=http',
    'X-Forwarded-Host': 'forged.example',
    'X-Forwarded-Port': '8081',
    'X-Forwarded-Proto': 'http',
    'X-Forwarded-Server': 'forged.example',
}
SECURITY_HEADERS = {
    'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'SAMEORIGIN',
    'Referrer-Policy': 'strict-origin-when-cross-origin',
    'Cache-Control': 'no-store',
}


class Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if 'unreachable' in self.path:
            self.close_connection = True
            return
        body = json.dumps([[name.lower(), value] for name, value in self.headers.items()]).encode()
        self.send_response(502 if self.path == '/refused' else 200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_OPTIONS = do_GET

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        return reservation.getsockname()[1]


class StagingFilesTest(unittest.TestCase):
    def test_every_service_outwaits_a_blocked_save(self):
        # nginx.conf, which Puppet owns, stops waiting at 90 seconds. A blocked save fails at about 90.
        snippet = (CONFIG / 'snippets/cedar-api.conf').read_text()
        for directive in ('proxy_read_timeout', 'proxy_send_timeout'):
            with self.subTest(directive=directive):
                timeout = re.search(rf'^{directive}\s+(\d+)s;', snippet, re.M)
                self.assertIsNotNone(timeout)
                self.assertGreaterEqual(int(timeout.group(1)), 180)
        for service in SERVICES:
            with self.subTest(service=service):
                site = (CONFIG / f'sites-enabled/server-{service}.inc.conf').read_text()
                self.assertRegex(site, r'\n\s*include\s+snippets/cedar-api\.conf;')


@unittest.skipUnless(shutil.which('nginx') and shutil.which('openssl'), 'requires the local nginx and openssl executables')
class StagingProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix='cedar-nginx-staging-')
        cls.addClassCleanup(cls.directory.cleanup)
        root = pathlib.Path(cls.directory.name).resolve()
        etc, srv = root / 'nginx', root / 'srv'
        shutil.copytree(CONFIG, etc)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=staging.test',
                        '-keyout', root / 'key.pem', '-out', root / 'cert.pem'], check=True, capture_output=True)
        backend = Server(('127.0.0.1', 0), Echo)
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        cls.addClassCleanup(backend.server_close)
        cls.addClassCleanup(backend.shutdown)
        cls.port, plain = free_port(), free_port()
        (etc / 'mime.types').write_text('types { text/html html; }\n')
        (etc / 'modules-enabled').mkdir(exist_ok=True)
        for path in etc.rglob('*'):
            if not path.is_file():
                continue
            text = path.read_text()
            text = text.replace('/etc/nginx/', f'{etc}/').replace('/srv/cedar/', f'{srv}/').replace('/var/log/nginx/', f'{root}/')
            text = re.sub(r'/etc/letsencrypt/\S+/fullchain\.pem', f'{root}/cert.pem', text)
            text = re.sub(r'/etc/letsencrypt/\S+/privkey\.pem', f'{root}/key.pem', text)
            text = re.sub(r'(\blisten\s+)443', rf'\g<1>127.0.0.1:{cls.port}', text)
            text = re.sub(r'(\blisten\s+)80\b', rf'\g<1>127.0.0.1:{plain}', text)
            text = re.sub(r'(\bserver\s+)127\.0\.0\.1:\d+', rf'\g<1>127.0.0.1:{backend.server_address[1]}', text)
            text = re.sub(r'^user .*$', '', text, flags=re.M).replace('/var/run/nginx.pid', f'{root}/nginx.pid')
            path.write_text(text)
            for log in re.findall(rf'(?:access|error)_log\s+({re.escape(str(root))}[^\s;]+)', text):
                pathlib.Path(log).parent.mkdir(parents=True, exist_ok=True)
        for checkout in ('cedar-shared-data', 'cedar-swagger-ui'):
            (srv / checkout / '.git').mkdir(parents=True)
            (srv / checkout / '.git/HEAD').write_text('ref: refs/heads/main\n')
            (srv / checkout / 'index.html').write_text(checkout)
        shutil.copytree(ROOT / 'static-content/localhost', srv / 'cedar-development/static-content/localhost')
        command = ['nginx', '-p', str(root), '-c', str(etc / 'nginx.conf')]
        check = subprocess.run([*command, '-t'], capture_output=True, text=True)
        if check.returncode:
            raise AssertionError(check.stderr)
        process = subprocess.Popen([*command, '-g', 'daemon off;'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(process.wait, 10)
        cls.addClassCleanup(process.terminate)
        deadline = time.monotonic() + 5
        while True:
            try:
                socket.create_connection(('127.0.0.1', cls.port), timeout=.2).close()
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise AssertionError('the isolated nginx did not start')
                time.sleep(.02)

    def get(self, name, path='/', headers=None, method='GET'):
        context = ssl._create_unverified_context()
        host = f'{name}.staging.metadatacenter.org'
        client = http.client.HTTPSConnection('127.0.0.1', self.port, timeout=5, context=context)
        # Sends the name in the handshake, as every browser does. nginx has only that name to choose the site by when
        # it cannot read the request.
        client.sock = context.wrap_socket(socket.create_connection(('127.0.0.1', self.port), timeout=5), server_hostname=host)
        try:
            client.request(method, path, headers={'Host': host, **(headers or {})})
            response = client.getresponse()
            return response, response.read().decode()
        finally:
            client.close()

    def test_a_service_never_sees_the_address_a_client_claims(self):
        for name in (*SERVICES, 'auth'):
            with self.subTest(service=name):
                _, body = self.get(name, headers=FORGED)
                seen = json.loads(body)
                self.assertNotIn('forged.example', body)
                self.assertEqual([], [value for header, value in seen if header == 'forwarded'])
                host = f'{name}.staging.metadatacenter.org'
                for header, expected in (('x-forwarded-host', host), ('x-forwarded-server', host),
                                         ('x-forwarded-port', str(self.port)), ('x-forwarded-proto', 'https')):
                    self.assertEqual({expected}, {value for key, value in seen if key == header}, header)

    def test_every_service_answers_with_the_security_headers(self):
        for service in SERVICES:
            for path in ('/', '/refused'):
                with self.subTest(service=service, path=path):
                    response, _ = self.get(service, path)
                    for header, expected in SECURITY_HEADERS.items():
                        self.assertIn(expected, response.headers.get_all(header, []), header)

    def test_every_service_refuses_an_unreadable_request_as_json(self):
        for service in SERVICES:
            for expected, path, headers in ((414, '/?q=' + 'q' * 9000, {}), (431, '/', {'Authorization': 'q' * 9000})):
                with self.subTest(service=service, status=expected):
                    response, body = self.get(service, path, {'Origin': ORIGIN, **headers})
                    self.assertEqual((expected, 'application/json', '*'), (response.status, response.headers['Content-Type'],
                                                                           response.headers['Access-Control-Allow-Origin']))
                    self.assertEqual((expected, 'invalidInput'), (json.loads(body)['statusCode'], json.loads(body)['errorKey']))

    def test_a_checkout_is_served_without_its_git_folder(self):
        for name, prefix, checkout in (('shared', '', 'cedar-shared-data'), ('resource', '/api', 'cedar-swagger-ui')):
            with self.subTest(site=name):
                self.assertEqual(404, self.get(name, f'{prefix}/.git/HEAD')[0].status)
                response, body = self.get(name, f'{prefix}/index.html')
                self.assertEqual((200, checkout), (response.status, body))

    def burst(self, name, path, count=45, method='GET'):
        with concurrent.futures.ThreadPoolExecutor(count) as pool:
            return list(pool.map(lambda _: self.get(name, path, {'Origin': ORIGIN}, method), range(count)))

    def test_an_address_is_refused_past_the_burst_of_a_limited_route(self):
        for service, paths in LIMITED.items():
            time.sleep(BURST[service] / 10 + .3)  # the tests share one nginx, so let its allowance fill again
            with self.subTest(service=service):
                answers = self.burst(service, paths[0])
                admitted = [response.status for response, _ in answers].count(200)
                self.assertTrue(BURST[service] + 1 <= admitted <= BURST[service] + 15, admitted)
                response, body = next(answer for answer in answers if answer[0].status == 429)
                for header, expected in SECURITY_HEADERS.items():
                    self.assertEqual([expected], response.headers.get_all(header), header)
                self.assertEqual(('1', ORIGIN, 'application/json'), tuple(
                    response.headers[header] for header in ('Retry-After', 'Access-Control-Allow-Origin', 'Content-Type')))
                self.assertEqual((429, 'address'), (json.loads(body)['statusCode'], json.loads(body)['parameters']['policy']))
            for path in paths[1:]:
                with self.subTest(service=service, path=path):
                    self.assertIn(429, [response.status for response, _ in self.burst(service, path)])

    def test_preflights_and_other_routes_are_not_limited(self):
        for service, paths in LIMITED.items():
            for path, method in ((paths[0], 'OPTIONS'), *((path, 'GET') for path in UNLIMITED[service])):
                with self.subTest(service=service, path=path):
                    self.assertEqual({200}, {response.status for response, _ in self.burst(service, path, 60, method)})

    def test_a_limited_route_keeps_the_answer_for_a_service_that_is_down(self):
        time.sleep(2.3)
        expected = (ROOT / 'static-content/localhost/errors/502.json').read_text()
        for service, path in (('user', '/unreachable'), ('terminology', '/bioportal/search?q=unreachable'), ('bridge', '/ext-auth/unreachable')):
            with self.subTest(service=service):
                response, body = self.get(service, path)
                self.assertEqual((502, expected), (response.status, body))


if __name__ == '__main__':
    unittest.main()

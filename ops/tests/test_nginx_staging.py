"""Run the staging host's own nginx files and check what reaches a service and what reaches a browser.

The Workspace and Designer sites are also run from the CentOS mirror, which holds no nginx.conf of its own.

CEDAR_NGINX_STAGING_CONFIG names another copy of /etc/nginx to test, such as one fetched from the host.
"""
import concurrent.futures
import gzip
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
CENTOS = ROOT / 'os-mirror/staging-centos/etc/nginx'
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
# The passive sign-in callback below has a narrower policy than the normal browser pages.
FRONTEND_SECURITY_HEADERS = {
    'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'SAMEORIGIN',
    'Referrer-Policy': 'strict-origin-when-cross-origin',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
    'Content-Security-Policy': "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'",
}
SSO_PATH = '/silent-sso-return.html'
SSO_HEADERS = {
    **FRONTEND_SECURITY_HEADERS,
    'Referrer-Policy': 'no-referrer',
    'Cache-Control': 'no-store',
    'Content-Security-Policy': "default-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'",
}
del SSO_HEADERS['X-Frame-Options']  # Firefox warns when this duplicates frame-ancestors in a frame.
FRONTEND_SNIPPET = 'snippets/cedar-security-headers-frontend.conf'
COMPRESSION_SNIPPET = 'snippets/cedar-compression.conf'
MACOS_FRONTEND_HEADERS = ROOT / 'os-mirror/development-macos/opt/homebrew/etc/nginx/cedar/inc/security-headers-frontend.conf'

BUNDLE = 'main-ABCD2345.js'
IMMUTABLE = 'public, max-age=31536000, immutable'
# Each application's payload and what its site must answer: path, status, Cache-Control, the file served.
FRONTENDS = {
    'workspace': ('cedar-workspace/app', (SSO_PATH[1:], 'workspace-build/index.html', 'workspace-build/polyfills.js', f'workspace-build/{BUNDLE}'), (
        ('/workspace-build/index.html', 200, 'no-store', 'workspace-build/index.html'),
        ('/workspace-build/polyfills.js', 200, 'no-cache', 'workspace-build/polyfills.js'),
        ('/workspace-build/missing.js', 404, 'no-cache', None),
        (f'/workspace-build/{BUNDLE}', 200, IMMUTABLE, f'workspace-build/{BUNDLE}'),
    )),
    'designer': ('cedar-template-designer/app', ('scripts/host.mjs',), (
        ('/scripts/host.mjs', 200, 'no-cache', 'scripts/host.mjs'),
        ('/scripts/missing.mjs', 404, 'no-cache', None),
        ('/templates/edit/some-id?folderId=x', 200, 'no-store', 'index.html'),
    )),
}
SHARED_FILES = ('index.html', 'favicon.ico', 'config/build-info.json', BUNDLE, 'styles-ABCD2345.css', 'scripts/main.js')
SHARED_ANSWERS = (
    ('/', 200, 'no-store', 'index.html'),
    ('/index.html', 200, 'no-store', 'index.html'),
    ('/some/deep/link', 200, 'no-store', 'index.html'),
    ('/config/build-info.json', 200, 'no-store', 'config/build-info.json'),
    ('/config/missing.json', 404, 'no-store', None),
    (f'/{BUNDLE}', 200, IMMUTABLE, BUNDLE),
    ('/styles-ABCD2345.css', 200, IMMUTABLE, 'styles-ABCD2345.css'),
    # A deleted bundle is neither the entry page nor a 404 that a browser would keep for a year.
    ('/main-ZYXW7654.js', 404, None, None),
    ('/favicon.ico', 200, 'no-cache', 'favicon.ico'),
    ('/scripts/main.js', 200, 'no-cache', 'scripts/main.js'),
)

# Every browser application's site on staging, by the name its file carries: the host name it answers to, and
# its payload.
FRONTEND_SITES = {
    'bridging': ('bridging', 'cedar-bridging/cedar-bridging-dist'),
    'content': ('content', 'cedar-content-distribution'),
    'designer': ('designer', 'cedar-template-designer/app'),
    'main': ('cedar', 'cedar-template-editor/app'),
    'monitoring': ('monitoring', 'cedar-monitoring/cedar-monitoring-dist'),
    'openview': ('openview', 'cedar-openview/cedar-openview-dist'),
    'shared': ('shared', 'cedar-shared-data'),
    'workspace': ('workspace', 'cedar-workspace/app'),
}
# A file long enough to compress, and where each site serves one: as a script, a stylesheet, a drawing and data
# wherever the site has a place for them, and as the entry page of the site that serves nothing else.
LARGE = 'export const value = "a browser application ships text like this";\n' * 200
EVERYWHERE = (f'/large-{BUNDLE[5:]}', '/large.css', '/large.svg', '/config/large.json')
COMPRESSED = {
    'bridging': EVERYWHERE,
    'content': ('/index.html',),
    'designer': (*EVERYWHERE, '/components/large.js', '/scripts/large.mjs'),
    'main': EVERYWHERE,
    'monitoring': EVERYWHERE,
    'openview': EVERYWHERE,
    'shared': ('/large.json',),
    'workspace': (*EVERYWHERE, '/workspace-build/large.js'),
}
# A font is compressed already, so a site sends one as it is, whatever its length.
FONT = '/fonts/large.woff2'

# The requests that reach each location a site declares, one that finds a file and one that does not where the
# location can answer both. A location missing here fails the header test, so a new one cannot go unchecked.
LOCATION_PATHS = {
    '= /': ('/',),
    '= /index.html': ('/index.html',),
    '^~ /config/': ('/config/build-info.json', '/config/missing.json'),
    r'~ "-[A-Z2-7]{8}\.(js|css)$"': (f'/{BUNDLE}', '/main-ZYXW7654.js'),
    r'~* \.mjs$': ('/scripts/host.mjs', '/scripts/missing.mjs'),
    '= ' + SSO_PATH: (SSO_PATH,),
    '= /workspace-build/index.html': ('/workspace-build/index.html',),
    '/workspace-build/': ('/workspace-build/polyfills.js', '/workspace-build/missing.js'),
    '/': ('/', '/favicon.ico', '/some/deep/link'),
}


def blocks(text, name=''):
    """Each block of an nginx file, as its opening words and the directives it holds itself."""
    own, start, depth, inner = [], 0, 0, None
    quoted = None
    for at, character in enumerate(text):
        if quoted:
            quoted = None if character == quoted else quoted
        elif character in '"\'':
            quoted = character
        elif character == ';' and not depth:
            own.append(' '.join(text[start:at].split()))
            start = at + 1
        elif character == '{':
            depth += 1
            if depth == 1:
                opening, inner = ' '.join(text[start:at].split()), at + 1
        elif character == '}':
            depth -= 1
            if not depth:
                yield from blocks(text[inner:at], opening)
                start = at + 1
    yield name, own


def site_blocks(site):
    """The blocks of one browser application's site, comments left out."""
    text = (CONFIG / f'sites-enabled/frontend-{site}.inc.conf').read_text()
    return list(blocks(re.sub(r'^\s*#.*$', '', text, flags=re.M)))


def frontend_payloads(srv):
    """Write each application's files, each holding its own path."""
    for _, root in FRONTEND_SITES.values():
        for name in SHARED_FILES:
            path = srv / root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'{root}/{name}')
    for root, files, _ in FRONTENDS.values():
        for name in (*SHARED_FILES, *files):
            path = srv / root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'{root}/{name}')
    for site, (_, root) in FRONTEND_SITES.items():
        for name in COMPRESSED[site]:
            path = srv / root / name.lstrip('/')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(LARGE)
    font = srv / FRONTEND_SITES['workspace'][1] / FONT.lstrip('/')
    font.parent.mkdir(parents=True, exist_ok=True)
    font.write_text(LARGE)


class Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if 'unreachable' in self.path:
            self.close_connection = True
            return
        body = json.dumps([[name.lower(), value] for name, value in self.headers.items()]).encode()
        self.send_response(502 if self.path == '/refused' else 200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        # A service names the revision it read, and a save sends the name back as If-Match.
        self.send_header('ETag', '"1"')
        self.end_headers()
        self.wfile.write(body)

    do_OPTIONS = do_GET

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        return reservation.getsockname()[1]


class Sites:
    """Requests to an isolated nginx that serves staging's sites."""

    def get(self, name, path='/', headers=None, method='GET'):
        response, body = self.read(name, path, headers, method)
        return response, body.decode()

    def read(self, name, path='/', headers=None, method='GET'):
        """The answer and its body as sent, which is not text when the answer is compressed."""
        context = ssl._create_unverified_context()
        host = f'{name}.staging.metadatacenter.org'
        client = http.client.HTTPSConnection('127.0.0.1', self.port, timeout=5, context=context)
        # Sends the name in the handshake, as every browser does. nginx has only that name to choose the site by when
        # it cannot read the request.
        client.sock = context.wrap_socket(socket.create_connection(('127.0.0.1', self.port), timeout=5), server_hostname=host)
        try:
            client.request(method, path, headers={'Host': host, **(headers or {})})
            response = client.getresponse()
            return response, response.read()
        finally:
            client.close()

    def check_frontend_delivery(self):
        for name, (root, _, answers) in FRONTENDS.items():
            for path, status, cache, file in (*SHARED_ANSWERS, *answers):
                with self.subTest(site=name, path=path):
                    response, body = self.get(name, path)
                    self.assertEqual(status, response.status)
                    self.assertEqual([cache] if cache else [], response.headers.get_all('Cache-Control', []))
                    if file:
                        self.assertEqual(f'{root}/{file}', body)
                    if path.endswith('.mjs') and status == 200:
                        self.assertEqual('application/javascript', response.headers['Content-Type'])


def start_nginx(test, root, configuration, port):
    """Test the configuration, then serve it until the test class ends."""
    # Neither configuration names a log for the main process, and the compiled-in one belongs to root where nginx runs as root.
    log = f'error_log {root}/main-error.log;'
    command = ['nginx', '-p', str(root), '-c', str(configuration)]
    check = subprocess.run([*command, '-g', log, '-t'], capture_output=True, text=True)
    if check.returncode:
        raise AssertionError(check.stderr)
    process = subprocess.Popen([*command, '-g', f'{log} daemon off;'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    test.addClassCleanup(process.wait, 10)
    test.addClassCleanup(process.terminate)
    deadline = time.monotonic() + 5
    while True:
        try:
            socket.create_connection(('127.0.0.1', port), timeout=.2).close()
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise AssertionError('the isolated nginx did not start')
            time.sleep(.02)


def certificate(root):
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=staging.test',
                    '-keyout', root / 'key.pem', '-out', root / 'cert.pem'], check=True, capture_output=True)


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

    def test_every_browser_site_is_checked(self):
        files = {path.name for path in (CONFIG / 'sites-enabled').glob('frontend-*.inc.conf')}
        self.assertEqual({f'frontend-{site}.inc.conf' for site in FRONTEND_SITES}, files)

    def test_every_block_that_sets_a_header_includes_the_security_headers(self):
        # nginx gives a block that declares add_header none of the headers declared around it.
        for site in FRONTEND_SITES:
            for name, directives in site_blocks(site):
                if name == 'server' or any(directive.startswith('add_header ') for directive in directives):
                    with self.subTest(site=site, block=name):
                        if site == 'workspace' and name == 'location = ' + SSO_PATH:
                            for header, value in SSO_HEADERS.items():
                                self.assertEqual(1, directives.count(f'add_header {header} "{value}" always'))
                        else:
                            self.assertEqual(1, directives.count(f'include {FRONTEND_SNIPPET}'))

    def test_silent_callback_has_the_same_policy_in_all_workspace_sites(self):
        sites = [CONFIG / 'sites-enabled', MACOS_FRONTEND_HEADERS.parent.parent / 'domains']
        docker = ROOT.parent / 'cedar-docker-build/cedar-infra-nginx/config'
        if docker.is_dir():
            sites.append(docker)
        for directory in sites:
            with self.subTest(directory=directory):
                config = (directory / 'frontend-workspace.inc.conf').read_text()
                body = config.split('location = ' + SSO_PATH + ' {', 1)[1].split('}', 1)[0]
                values = re.findall(r'add_header (\S+) "([^"]*)" always;', body)
                self.assertCountEqual(SSO_HEADERS.items(), values)

    def test_every_browser_site_compresses_and_no_service_does(self):
        # nginx weakens the ETag of an answer it compresses, and a save needs the strong one as If-Match.
        for site in FRONTEND_SITES:
            with self.subTest(site=site):
                server = next(directives for name, directives in site_blocks(site) if name == 'server')
                self.assertEqual(1, server.count(f'include {COMPRESSION_SNIPPET}'))
        others = [path for path in (CONFIG / 'snippets').glob('*.conf') if path.name != pathlib.Path(COMPRESSION_SNIPPET).name]
        for path in (*(CONFIG / 'sites-enabled').glob('*.conf'), *others):
            if not path.name.startswith('frontend-'):
                with self.subTest(file=path.name):
                    self.assertNotRegex(path.read_text(), r'gzip|cedar-compression')

    def test_staging_and_development_send_the_same_browser_headers(self):
        def headers(path):
            return dict(re.findall(r'^add_header (\S+) "([^"]*)" always;$', path.read_text(), re.M))
        self.assertEqual(FRONTEND_SECURITY_HEADERS, headers(CONFIG / FRONTEND_SNIPPET))
        self.assertEqual(FRONTEND_SECURITY_HEADERS, headers(MACOS_FRONTEND_HEADERS))


@unittest.skipUnless(shutil.which('nginx') and shutil.which('openssl'), 'requires the local nginx and openssl executables')
class StagingProxyTest(Sites, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix='cedar-nginx-staging-')
        cls.addClassCleanup(cls.directory.cleanup)
        root = pathlib.Path(cls.directory.name).resolve()
        etc, srv = root / 'nginx', root / 'srv'
        shutil.copytree(CONFIG, etc)
        certificate(root)
        backend = Server(('127.0.0.1', 0), Echo)
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        cls.addClassCleanup(backend.server_close)
        cls.addClassCleanup(backend.shutdown)
        cls.port, plain = free_port(), free_port()
        (etc / 'mime.types').write_text('types { text/html html; text/css css; application/javascript js; '
                                        'application/json json; image/svg+xml svg; font/woff2 woff2; }\n')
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
        shutil.copytree(ROOT / 'static-content/localhost', srv / 'cedar-development/static-content/localhost')
        frontend_payloads(srv)
        for checkout in ('cedar-shared-data', 'cedar-swagger-ui'):
            (srv / checkout / 'index.html').write_text(checkout)
        start_nginx(cls, root, etc / 'nginx.conf', cls.port)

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

    def test_workspace_and_designer_follow_the_cache_policy(self):
        self.check_frontend_delivery()

    def test_every_location_of_every_browser_site_answers_with_the_security_headers(self):
        for site, (host, _) in FRONTEND_SITES.items():
            for block in (name for name, _ in site_blocks(site) if name.startswith('location ')):
                for path in LOCATION_PATHS[block.removeprefix('location ')]:
                    with self.subTest(site=site, location=block, path=path):
                        response, body = self.get(host, path)
                        self.assertIn(response.status, (200, 404))
                        headers = FRONTEND_SECURITY_HEADERS
                        if site == 'workspace' and path == SSO_PATH:
                            self.assertEqual((200, 'cedar-workspace/app' + SSO_PATH), (response.status, body))
                            self.assertIsNone(response.headers.get('X-Frame-Options'))
                            headers = SSO_HEADERS
                        for header, expected in headers.items():
                            self.assertEqual([expected], response.headers.get_all(header, []), header)

    def test_every_browser_site_compresses_what_it_serves(self):
        for site, (host, _) in FRONTEND_SITES.items():
            for path in COMPRESSED[site]:
                with self.subTest(site=site, path=path):
                    plain, body = self.get(host, path)
                    self.assertEqual((200, None, LARGE), (plain.status, plain.headers['Content-Encoding'], body))
                    response, sent = self.read(host, path, {'Accept-Encoding': 'gzip'})
                    self.assertEqual((200, 'gzip', 'Accept-Encoding'), (
                        response.status, response.headers['Content-Encoding'], response.headers['Vary']))
                    self.assertEqual(LARGE, gzip.decompress(sent).decode())
                    self.assertLess(len(sent), len(LARGE) // 10)
                    for header in ('Cache-Control', 'Content-Type', *FRONTEND_SECURITY_HEADERS):
                        self.assertEqual(plain.headers.get_all(header), response.headers.get_all(header), header)

    def test_a_short_script_and_a_font_are_sent_as_they_are(self):
        for path, expected in (('/scripts/main.js', 'cedar-workspace/app/scripts/main.js'), (FONT, LARGE)):
            with self.subTest(path=path):
                response, body = self.read('workspace', path, {'Accept-Encoding': 'gzip'})
                self.assertEqual((200, None, expected), (response.status, response.headers['Content-Encoding'], body.decode()))

    def test_a_browser_still_learns_that_its_compressed_copy_is_current(self):
        # The Designer's editors file carries no hash in its name, so a browser asks about its copy on every load.
        asking = {'Accept-Encoding': 'gzip'}
        response, _ = self.read('designer', '/components/large.js', asking)
        again, body = self.read('designer', '/components/large.js', {**asking, 'If-None-Match': response.headers['ETag']})
        self.assertEqual((304, b''), (again.status, body))

    def test_no_service_compresses_an_answer(self):
        # A long request makes the service's answer, which repeats it, long enough to compress.
        for service in SERVICES:
            with self.subTest(service=service):
                response, body = self.read(service, '/', {'Accept-Encoding': 'gzip', 'X-Padding': 'p' * 2000})
                self.assertGreater(len(body), 2000)
                self.assertEqual((200, None, '"1"'), (response.status, response.headers['Content-Encoding'], response.headers['ETag']))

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


@unittest.skipUnless(shutil.which('nginx') and shutil.which('openssl'), 'requires the local nginx and openssl executables')
class CentosFrontendTest(Sites, unittest.TestCase):
    """The CentOS mirror's Workspace and Designer sites, under a minimal nginx.conf that supplies what they include."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix='cedar-nginx-centos-')
        cls.addClassCleanup(cls.directory.cleanup)
        root = pathlib.Path(cls.directory.name).resolve()
        srv = root / 'srv'
        certificate(root)
        cls.port = free_port()
        (root / 'conf.d').mkdir()
        (root / 'conf.d/letsencrypt_ssl').write_text(f'ssl_certificate {root}/cert.pem;\nssl_certificate_key {root}/key.pem;\n')
        for name in FRONTENDS:
            site = (CENTOS / f'sites-enabled/frontend-{name}.inc.conf').read_text()
            (root / f'{name}.conf').write_text(re.sub(r'(\blisten\s+)443', rf'\g<1>127.0.0.1:{cls.port}', site.replace('/srv/cedar/', f'{srv}/')))
            (srv / f'log/frontend-{name}').mkdir(parents=True)
        frontend_payloads(srv)
        (root / 'nginx.conf').write_text(f'''pid {root}/nginx.pid;
error_log {root}/error.log;
events {{}}
http {{
    types {{ text/html html; }}
    access_log off;
    map $status $loggable {{ default 1; }}
    {' '.join(f'include {root}/{name}.conf;' for name in FRONTENDS)}
}}
''')
        start_nginx(cls, root, root / 'nginx.conf', cls.port)

    def test_workspace_and_designer_follow_the_cache_policy(self):
        self.check_frontend_delivery()


if __name__ == '__main__':
    unittest.main()

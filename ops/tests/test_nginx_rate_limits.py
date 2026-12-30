"""Exercise the edge limits of the native and Docker nginx configurations against a stand-in service."""
import concurrent.futures
import contextlib
import http.client
import http.server
import json
import pathlib
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
NATIVE = ROOT / 'os-mirror/development-macos/opt/homebrew/etc/nginx/cedar'
DOCKER = ROOT.parent / 'cedar-docker-build/cedar-infra-nginx/config'

DESCENDANTS = '/bioportal/ontologies/DOID/classes/http%3A%2F%2Fpurl.obolibrary.org%2Fobo%2FDOID_1909/descendants'
LIMITED = {
    'terminology': ['/bioportal/search?q=heart', '/bioportal/integrated-search', '/bioportal/integrated-retrieve',
                    '/bioportal/validate-term', DESCENDANTS + '?limit=1',
                    # Spellings the service routes to the same resources.
                    '/bioportal/search/?q=heart', '/bioportal/search;a=b?q=heart', '/bioportal;a=b/search?q=heart',
                    DESCENDANTS + ';a=b', '/bioportal/ontologies/DOID/classes/urn%3Aa%0Ab/descendants'],
    'bridge': ['/ext-auth/orcid/search-by-name?q=smith', '/ext-auth/ror/verify', '/ext-auth;a=b/orcid/0000-0001'],
}
UNLIMITED = {
    'terminology': ['/search', '/bioportal/ontologies', '/bioportal/ontologies/DOID/classes/urn%3Aa/children',
                    '/value-constraints/expand'],
    'bridge': ['/datacite/dois'],
}
# How many requests past the first each service's limit admits at once.
BURST = {'terminology': 14, 'bridge': 20}
ORIGIN = 'https://workspace.metadatacenter.orgx'


class Service(http.server.BaseHTTPRequestHandler):
    """Answers 200, or refuses as a service's own shared limit does when asked to."""
    protocol_version = 'HTTP/1.1'

    def answer(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        own_refusal = 'X-Refuse' in self.headers
        body = b'{"from":"the service"}'
        self.send_response(429 if own_refusal else 200)
        if own_refusal:
            self.send_header('Retry-After', '7')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_OPTIONS = answer

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def free_port():
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        return reservation.getsockname()[1]


@contextlib.contextmanager
def nginx(tree, service):
    """The shipped global file and vhost, with only addresses, certificates and log paths replaced."""
    vhost = (tree / 'domains' if (tree / 'domains').is_dir() else tree) / f'server-{service}.inc.conf'
    with Server(('127.0.0.1', 0), Service) as backend, tempfile.TemporaryDirectory(prefix='cedar-nginx-rate-') as directory:
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        path, port = pathlib.Path(directory), free_port()
        shutil.copytree(tree / 'inc', path / 'cedar/inc')
        shared = re.sub(r'^error_log\s[^;]+;', '', (tree / 'config-cedar-global.inc.conf').read_text(), flags=re.M)
        text = vhost.read_text()
        upstream = re.sub(r'server\s+[^;{]+;', f'server 127.0.0.1:{backend.server_address[1]};',
                          re.search(r'upstream\s+\S+\s*\{.*?\n\}', text, re.S).group(0))
        block = text[text.rindex('\nserver {'):]
        block = re.sub(r'^\s*(ssl_certificate(_key)?|error_log|access_log|server_name)\s[^;]+;', '', block, flags=re.M)
        block = re.sub(r'^\s*include\s+cedar/inc/ssl-common.conf;', '', block, flags=re.M)
        block = re.sub(r'listen\s+(?:443|8443) ssl;', f'listen 127.0.0.1:{port} backlog=128;', block)
        config = path / 'nginx.conf'
        config.write_text(f'daemon off; master_process off; pid {path}/pid; error_log {path}/error.log error;\n'
                          f'events {{ worker_connections 512; }}\nhttp {{ access_log off;\n{shared}\n{upstream}\n{block}\n}}\n')
        process = subprocess.Popen(['nginx', '-p', directory, '-c', str(config)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=.2):
                        break
                except OSError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        process.kill()
                        raise AssertionError('isolated nginx did not start: ' + process.communicate()[1])
                    time.sleep(.02)
            yield port
        finally:
            process.terminate()
            process.communicate(timeout=5)
            backend.shutdown()


def request(port, path, method='GET', **headers):
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    try:
        client.request(method, path, headers={'Origin': ORIGIN, **headers})
        response = client.getresponse()
        return response.status, response.headers, response.read()
    finally:
        client.close()


def burst(port, count, path, method='GET'):
    with concurrent.futures.ThreadPoolExecutor(count) as pool:
        return list(pool.map(lambda _: request(port, path, method), range(count)))


@unittest.skipUnless(shutil.which('nginx'), 'requires the local nginx executable')
class NginxRateLimitTest(unittest.TestCase):
    def deployments(self):
        for name, tree in (('native', NATIVE), ('docker', DOCKER)):
            if not tree.is_dir():
                continue
            for service in LIMITED:
                with self.subTest(configuration=name, service=service):
                    yield tree, service

    def test_every_spelling_of_a_limited_route_is_refused_past_its_burst(self):
        for tree, service in self.deployments():
            for path in LIMITED[service]:
                with self.subTest(path=path), nginx(tree, service) as port:
                    statuses = [status for status, _, _ in burst(port, 45, path)]
                    self.assertEqual({200, 429}, set(statuses))
                    # The burst and the request it follows, plus the few slots freed while the 45 arrive.
                    self.assertTrue(BURST[service] + 1 <= statuses.count(200) <= BURST[service] + 15, statuses.count(200))

    def test_the_limited_routes_of_a_service_share_one_allowance(self):
        for tree, service in self.deployments():
            with nginx(tree, service) as port:
                self.assertIn(429, [status for status, _, _ in burst(port, 45, LIMITED[service][0])])
                self.assertEqual(429, max(request(port, path)[0] for path in LIMITED[service][1:]))

    def test_a_browser_on_another_origin_can_read_when_to_retry(self):
        for tree, service in self.deployments():
            with nginx(tree, service) as port:
                refusals = [(headers, body) for status, headers, body in burst(port, 45, LIMITED[service][0]) if status == 429]
                self.assertTrue(refusals)
                headers, body = refusals[0]
                self.assertEqual('1', headers['Retry-After'])
                self.assertEqual(ORIGIN, headers['Access-Control-Allow-Origin'])
                self.assertIn('Retry-After', headers['Access-Control-Expose-Headers'])
                self.assertEqual('no-store', headers['Cache-Control'])
                self.assertEqual('nosniff', headers['X-Content-Type-Options'])
                self.assertEqual('application/json', headers['Content-Type'])
                error = json.loads(body)
                self.assertEqual((429, 'rateLimitExceeded', 1),
                                 (error['statusCode'], error['errorKey'], error['parameters']['retryAfterSeconds']))
                time.sleep(int(headers['Retry-After']))
                self.assertEqual(200, request(port, LIMITED[service][0])[0], 'the stated wait is long enough')

    def test_preflights_and_other_routes_are_not_limited(self):
        for tree, service in self.deployments():
            with nginx(tree, service) as port:
                self.assertEqual({200}, {status for status, _, _ in burst(port, 60, LIMITED[service][0], 'OPTIONS')})
                for path in UNLIMITED[service]:
                    self.assertEqual({200}, {status for status, _, _ in burst(port, 60, path)}, path)

    def test_a_refusal_the_service_sends_reaches_the_caller_unchanged(self):
        for tree, service in self.deployments():
            with nginx(tree, service) as port:
                status, headers, body = request(port, LIMITED[service][0], **{'X-Refuse': '1'})
                self.assertEqual((429, '7', b'{"from":"the service"}'), (status, headers['Retry-After'], body))


@unittest.skipUnless(shutil.which('nginx'), 'requires the local nginx executable')
class NginxRequestTooLongTest(unittest.TestCase):
    """A request nginx can not read is refused by nginx, and its own answer is an HTML page."""

    def test_every_service_refuses_an_unreadable_request_as_json(self):
        for name, tree in (('native', NATIVE), ('docker', DOCKER)):
            if not tree.is_dir():
                continue
            vhosts = sorted((tree / 'domains' if (tree / 'domains').is_dir() else tree).glob('server-*.inc.conf'))
            services = [vhost.name.removeprefix('server-').removesuffix('.inc.conf') for vhost in vhosts]
            for service in set(services) - {'auth'}:  # Keycloak answers there, and its clients expect no CEDAR error
                with self.subTest(configuration=name, service=service), nginx(tree, service) as port:
                    long = 'q' * 9000
                    for expected, answer in ((414, request(port, f'/search?q={long}')),
                                             (431, request(port, '/search', Authorization=f'Bearer {long}'))):
                        status, headers, body = answer
                        self.assertEqual((expected, 'application/json', '*', 'nosniff'), (status, headers['Content-Type'],
                                         headers['Access-Control-Allow-Origin'], headers['X-Content-Type-Options']))
                        error = json.loads(body)
                        self.assertEqual((expected, 'invalidInput'), (error['statusCode'], error['errorKey']))
                    served = 404 if service == 'artifact' else 200  # The artifact server takes no external request.
                    self.assertEqual(served, request(port, f'/search?q={"q" * 7900}', Authorization='Bearer ' + 'q' * 7900)[0])
                    self.assertEqual(404, request(port, '/errors/address-too-long')[0], 'the answer has no address of its own')


if __name__ == '__main__':
    unittest.main()

"""Exercise the native proxy's upstream cache against a 30-second backend idle timeout."""
import http.client
import pathlib
import os
import re
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIG = pathlib.Path(os.environ.get('CEDAR_NGINX_TEST_CONFIG', ROOT / 'os-mirror/development-macos/opt/homebrew/etc/nginx/cedar/domains/server-terminology.inc.conf'))


class Backend(socketserver.ThreadingTCPServer):
    daemon_threads = True
    connections = 0


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.server.connections += 1
        self.request.settimeout(30)
        try:
            while self.rfile.readline():
                length = 0
                while (line := self.rfile.readline()) not in (b'\r\n', b'\n', b''):
                    if line.lower().startswith(b'content-length:'):
                        length = int(line.split(b':', 1)[1])
                self.rfile.read(length)
                self.wfile.write(b'HTTP/1.1 400 Bad Request\r\nContent-Length: 2\r\n\r\n{}')
                self.wfile.flush()
        except (TimeoutError, ConnectionError):
            pass


@unittest.skipUnless(shutil.which('nginx'), 'requires the local nginx executable')
class UpstreamIdleTest(unittest.TestCase):
    def test_all_managed_backends_expire_before_jetty(self):
        services = ('artifact', 'group', 'messaging', 'monitor', 'open', 'repo', 'resource', 'terminology', 'user', 'worker', 'bridge')
        for service in services:
            text = CONFIG.with_name(f'server-{service}.inc.conf').read_text()
            timeout = re.search(r'keepalive_timeout\s+(\d+)s;', text)
            with self.subTest(service=service):
                self.assertIsNotNone(timeout)
                self.assertLess(int(timeout.group(1)), 30)

    def test_proxy_outwaits_a_blocked_save(self):
        # A save blocked on a graph lock takes about 90 seconds to fail. nginx gives up at 60 by default.
        settings = CONFIG.parents[1].joinpath('config-cedar-global.inc.conf').read_text()
        for directive in ('proxy_read_timeout', 'proxy_send_timeout'):
            with self.subTest(directive=directive):
                timeout = re.search(rf'^{directive}\s+(\d+)s;', settings, re.M)
                self.assertIsNotNone(timeout)
                self.assertGreaterEqual(int(timeout.group(1)), 180)

    def test_proxy_retires_idle_connection_before_backend_closes_it(self):
        upstream = re.search(r'upstream\s+cedar-backend-terminology\s*\{(.*?)\}', CONFIG.read_text(), re.S).group(1)
        with Backend(('127.0.0.1', 0), Handler) as backend, tempfile.TemporaryDirectory(prefix='cedar-nginx-idle-') as directory:
            threading.Thread(target=backend.serve_forever, daemon=True).start()
            upstream = re.sub(r'server\s+[^;]+;', f'server 127.0.0.1:{backend.server_address[1]};', upstream)
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
            path = pathlib.Path(directory)
            config = path / 'nginx.conf'
            config.write_text(f'''daemon off; master_process off; pid {path}/pid; error_log {path}/error.log warn;
events {{ worker_connections 128; }}
http {{ access_log off; upstream fixture {{{upstream}}}
server {{ listen 127.0.0.1:{port}; location / {{ proxy_pass http://fixture;
proxy_http_version 1.1; proxy_set_header Connection ""; }} }} }}''')
            process = subprocess.Popen(['nginx', '-p', directory, '-c', str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=.2): break
                    except OSError:
                        if time.monotonic() >= deadline: self.fail('isolated nginx did not start')
                        time.sleep(.02)
                client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                def post():
                    client.request('POST', '/bioportal/validate-term', '{}')
                    response = client.getresponse()
                    self.assertEqual(400, response.status)
                    self.assertEqual(b'{}', response.read())
                try:
                    post(); post()
                    self.assertEqual(1, backend.connections, 'active requests should reuse the upstream connection')
                    # This is well before Jetty's 30-second close and after the proxy's 15-second cache expiry.
                    time.sleep(16)
                    post()
                    self.assertEqual(2, backend.connections, 'the proxy must replace its idle connection before the upstream close boundary')
                finally:
                    client.close()
                self.assertNotIn('upstream prematurely closed', (path / 'error.log').read_text())
            finally:
                process.terminate()
                process.communicate(timeout=5)
                backend.shutdown()


if __name__ == '__main__': unittest.main()

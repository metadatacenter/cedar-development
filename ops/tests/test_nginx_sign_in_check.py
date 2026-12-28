"""Run each sign-in host's site and check how it serves the first page of Keycloak's cookie check."""

import http.client
import http.server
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
SITES = {
    'macOS': ROOT / 'os-mirror/development-macos/opt/homebrew/etc/nginx/cedar/domains/server-auth.inc.conf',
    'staging': ROOT / 'os-mirror/staging-ubuntu/etc/nginx/sites-enabled/server-auth.inc.conf',
    'Docker': ROOT.parent / 'cedar-docker-build/cedar-infra-nginx/config/server-auth.inc.conf',
}
CHECK = '/realms/CEDAR/protocol/openid-connect/3p-cookies/step1.html'
MOVE = 'window.location = "step2.html";'
REPLACE = 'window.location.replace("step2.html");'
PAGE = f'<!doctype html><script type="module">document.cookie = "a=b"; {MOVE}</script>'


class Keycloak(http.server.BaseHTTPRequestHandler):
    """Answers every path with the page that moves on, and says which host it was asked for."""

    def do_GET(self):
        body = PAGE.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html;charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Asked-For', self.headers.get('X-Forwarded-Host', ''))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *arguments):
        pass


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def location_of(site):
    """The lines that serve the check, with the address of the service they pass it to."""
    found = re.search(r'^\s*location ~ \S*3p-cookies.*?^\s*}', site, re.S | re.M)
    return found.group(0) if found else ''


@unittest.skipUnless(shutil.which('nginx'), 'nginx is not installed')
class SignInCheckTest(unittest.TestCase):
    def serve(self, site):
        """Run nginx with the site's own rule for the check in front of a stand-in for Keycloak."""
        keycloak = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Keycloak)
        threading.Thread(target=keycloak.serve_forever, daemon=True).start()
        self.addCleanup(keycloak.server_close)
        self.addCleanup(keycloak.shutdown)
        folder = pathlib.Path(tempfile.mkdtemp(prefix='cedar-nginx-sign-in-'))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        port = free_port()
        address = f'http://127.0.0.1:{keycloak.server_address[1]}'
        rule = re.sub(r'https?://cedar-backend-auth-https?', address, location_of(site))
        (folder / 'logs').mkdir()
        (folder / 'nginx.conf').write_text(f"""
daemon off; pid {folder}/nginx.pid; error_log {folder}/logs/error.log warn;
events {{ worker_connections 64; }}
http {{
  access_log off; client_body_temp_path {folder}/body; proxy_temp_path {folder}/proxy;
  fastcgi_temp_path {folder}/fastcgi; uwsgi_temp_path {folder}/uwsgi; scgi_temp_path {folder}/scgi;
  proxy_set_header X-Forwarded-Host $host;
  server {{
    listen 127.0.0.1:{port};
    add_header Permissions-Policy "camera=()" always;
    {rule}
    location / {{ proxy_pass {address}; }}
  }}
}}
""", encoding='utf-8')
        process = subprocess.Popen(['nginx', '-p', str(folder), '-c', str(folder / 'nginx.conf')],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        for _ in range(100):
            try:
                socket.create_connection(('127.0.0.1', port), timeout=0.2).close()
                return port
            except OSError:
                time.sleep(0.05)
        self.fail((folder / 'logs/error.log').read_text(encoding='utf-8'))

    def get(self, port, path):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        self.addCleanup(connection.close)
        connection.request('GET', path, headers={'Host': 'auth.example.org', 'Accept-Encoding': 'gzip'})
        response = connection.getresponse()
        return response, response.read().decode()

    def test_the_check_replaces_its_first_page_and_nothing_else_changes(self):
        for name, file in SITES.items():
            with self.subTest(site=name):
                if not file.is_file():
                    self.skipTest('cedar-docker-build is not beside cedar-development')
                site = file.read_text(encoding='utf-8')
                self.assertTrue(location_of(site), 'the site has no rule for the check')
                port = self.serve(site)
                response, page = self.get(port, CHECK)
                self.assertEqual(response.status, 200)
                self.assertEqual(page, PAGE.replace(MOVE, REPLACE))
                # The rule keeps what the server sets for every request and every answer.
                self.assertEqual(response.getheader('X-Asked-For'), 'auth.example.org')
                self.assertEqual(response.getheader('Permissions-Policy'), 'camera=()')
                self.assertEqual(self.get(port, CHECK.replace('step1', 'step2'))[1], PAGE)


if __name__ == '__main__':
    unittest.main()

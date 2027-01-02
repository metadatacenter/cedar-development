#!/usr/bin/env python3
"""Static guard requiring forwarded-header trust on every microservice and authority sanitization in nginx."""

import re
import unittest
from pathlib import Path


CEDAR_HOME = Path(__file__).resolve().parents[3]
SERVER_REPOSITORIES = sorted(CEDAR_HOME.glob("cedar-*-server"))
NGINX_GLOBAL_INCLUDES = [
    CEDAR_HOME / "cedar-docker-build/cedar-infra-nginx/config/config-cedar-global.inc.conf",
    CEDAR_HOME / "cedar-development/os-mirror/staging-centos/etc/nginx/sites-enabled/cedar-global-settings.inc.conf",
    CEDAR_HOME / "cedar-development/os-mirror/development-macos/opt/homebrew/etc/nginx/cedar/config-cedar-global.inc.conf",
    CEDAR_HOME / "cedar-development/os-mirror/virtualbox-ubuntu/etc/nginx/cedar/config-cedar-global.inc.conf",
]

APPLICATION_CONNECTORS = re.compile(r'^(?P<indent>\s*)applicationConnectors:\s*$', re.MULTILINE)
HTTP_CONNECTOR = re.compile(r'^(?P<indent>\s*)-\s*type:\s*http\s*$', re.MULTILINE)
REQUIRED_NGINX_DIRECTIVES = (
    (re.compile(r'^\s*proxy_set_header\s+Forwarded\s+"";\s*$', re.MULTILINE), 'proxy_set_header Forwarded "";'),
    (re.compile(r'^\s*proxy_set_header\s+X-Forwarded-Host\s+\$host;\s*$', re.MULTILINE), 'proxy_set_header X-Forwarded-Host $host;'),
    (re.compile(r'^\s*proxy_set_header\s+X-Forwarded-Port\s+\$(?:server_port|cedar_forwarded_port);\s*$', re.MULTILINE), 'proxy_set_header X-Forwarded-Port $server_port;'),
    (re.compile(r'^\s*proxy_set_header\s+X-Forwarded-Server\s+\$host;\s*$', re.MULTILINE), 'proxy_set_header X-Forwarded-Server $host;'),
    (re.compile(r'^\s*proxy_set_header\s+X-Forwarded-Proto\s+\$scheme;\s*$', re.MULTILINE), 'proxy_set_header X-Forwarded-Proto $scheme;'),
)


def _line_number(text, offset):
    return text.count("\n", 0, offset) + 1


def _indented_block(text, start, parent_indent, allow_same_indent_sequence=False):
    lines = text[start:].splitlines()
    block = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped:
            continue
        indentation = len(line) - len(stripped)
        if indentation < parent_indent:
            break
        if indentation == parent_indent and not (allow_same_indent_sequence and stripped.startswith("-")):
            break
        block.append(line)
    return "\n".join(block)


def connector_violations(text):
    """Every HTTP applicationConnector in a Dropwizard config must enable useForwardedHeaders: true."""
    section = APPLICATION_CONNECTORS.search(text)
    if not section:
        return [(1, "missing applicationConnectors section")]
    section_indent = len(section.group("indent"))
    section_body = _indented_block(text, section.end(), section_indent, allow_same_indent_sequence=True)
    connectors = list(HTTP_CONNECTOR.finditer(section_body))
    if not connectors:
        return [(_line_number(text, section.start()), "applicationConnectors defines no http connector")]
    violations = []
    for match in connectors:
        body = _indented_block(section_body, match.end(), len(match.group("indent")))
        if not re.search(r'^\s*useForwardedHeaders:\s*true\s*$', body, re.MULTILINE):
            line = _line_number(text, section.end()) + 1 + section_body.count("\n", 0, match.start())
            violations.append((line, "applicationConnector does not set useForwardedHeaders: true"))
    return violations


def nginx_global_violations(text):
    """Every nginx global include must clear Forwarded and overwrite X-Forwarded-* authority headers."""
    violations = []
    for pattern, directive in REQUIRED_NGINX_DIRECTIVES:
        if not pattern.search(text):
            violations.append(f"missing {directive}")
    return violations


class BackendForwardedHeadersPolicyTest(unittest.TestCase):

    def test_every_microservice_config_enables_forwarded_headers(self):
        present = [repo for repo in SERVER_REPOSITORIES if repo.is_dir()]
        if not present:
            self.skipTest(f"no cedar-*-server repositories beside cedar-development under {CEDAR_HOME}")
        violations = []
        missing = []
        for repo in present:
            configs = sorted(repo.glob("cedar-*-server-application/src/*/resources/*config.yml"))
            if not configs:
                missing.append(repo.name)
            for path in configs:
                text = path.read_text(encoding="utf-8")
                for line, message in connector_violations(text):
                    violations.append(f"{path.relative_to(CEDAR_HOME)}:{line}: {message}")
        self.assertEqual([], missing, "microservice repositories missing Dropwizard config.yml files")
        self.assertEqual(
            [],
            violations,
            "Every CEDAR microservice sits behind HTTPS nginx and must enable useForwardedHeaders: true "
            "on its applicationConnectors so pagination, Location and apiDocs links retain HTTPS:\n"
            + "\n".join(violations),
        )

    def test_every_nginx_global_include_sanitizes_forwarded_headers(self):
        present = [path for path in NGINX_GLOBAL_INCLUDES if path.is_file()]
        if not present:
            self.skipTest("no versioned nginx global includes present")
        violations = []
        for path in present:
            text = path.read_text(encoding="utf-8")
            for message in nginx_global_violations(text):
                violations.append(f"{path.relative_to(CEDAR_HOME)}: {message}")
        self.assertEqual(
            [],
            violations,
            "Trusted nginx global includes must clear Forwarded and overwrite X-Forwarded-* headers:\n"
            + "\n".join(violations),
        )

    def test_policy_rejects_missing_or_disabled_forwarded_headers(self):
        missing = """server:
  applicationConnectors:
  - type: http
  adminConnectors:
  - type: http
"""
        disabled = """server:
  applicationConnectors:
  - type: http
    useForwardedHeaders: false
"""
        enabled = """server:
  applicationConnectors:
  - type: http
    useForwardedHeaders: true
  adminConnectors:
  - type: http
"""
        self.assertEqual([(3, "applicationConnector does not set useForwardedHeaders: true")], connector_violations(missing))
        self.assertEqual([(3, "applicationConnector does not set useForwardedHeaders: true")], connector_violations(disabled))
        self.assertEqual([], connector_violations(enabled))

    def test_policy_rejects_incomplete_nginx_forwarded_headers(self):
        incomplete = "proxy_set_header X-Forwarded-Proto $scheme;\n"
        complete = "\n".join([
            'proxy_set_header Forwarded "";',
            "proxy_set_header X-Forwarded-Host $host;",
            "proxy_set_header X-Forwarded-Port $server_port;",
            "proxy_set_header X-Forwarded-Server $host;",
            "proxy_set_header X-Forwarded-Proto $scheme;",
        ])
        self.assertEqual(4, len(nginx_global_violations(incomplete)))
        self.assertEqual([], nginx_global_violations(complete))


if __name__ == "__main__":
    unittest.main()

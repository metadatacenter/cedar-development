"""Static regression checks for CEDAR NGINX TLS, security headers, and path-normalization hardening."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CEDAR_HOME = ROOT.parent
DOCKER_NGINX = CEDAR_HOME / "cedar-docker-build" / "cedar-infra-nginx" / "config"
MACOS_NGINX = ROOT / "os-mirror" / "development-macos" / "opt" / "homebrew" / "etc" / "nginx" / "cedar"


class NginxSecurityConfigTest(unittest.TestCase):
    def test_docker_ssl_common_uses_modern_tls_without_legacy_protocols_or_3des(self):
        if not DOCKER_NGINX.is_dir():
            self.skipTest("cedar-docker-build not present beside cedar-development")
        ssl_conf = (DOCKER_NGINX / "inc" / "ssl-common.conf").read_text(encoding="utf-8")
        self.assertNotIn("TLSv1 ", ssl_conf)
        self.assertNotIn("TLSv1.1", ssl_conf)
        self.assertNotIn("DES-CBC3", ssl_conf)
        self.assertIn("TLSv1.2", ssl_conf)
        self.assertIn("TLSv1.3", ssl_conf)

    def test_server_tokens_off_in_global_configs(self):
        configs = [MACOS_NGINX / "config-cedar-global.inc.conf"]
        if DOCKER_NGINX.is_dir():
            configs.append(DOCKER_NGINX / "config-cedar-global.inc.conf")
        for cfg in configs:
            with self.subTest(config=str(cfg)):
                self.assertRegex(cfg.read_text(encoding="utf-8"), r"server_tokens\s+off;")

    def test_security_header_and_dotfile_includes_define_required_directives(self):
        roots = [MACOS_NGINX / "inc"]
        if DOCKER_NGINX.is_dir():
            roots.append(DOCKER_NGINX / "inc")
        for inc_dir in roots:
            with self.subTest(inc_dir=str(inc_dir)):
                fe = (inc_dir / "security-headers-frontend.conf").read_text(encoding="utf-8")
                api = (inc_dir / "security-headers-api.conf").read_text(encoding="utf-8")
                dot = (inc_dir / "block-dotfiles.conf").read_text(encoding="utf-8")
                for directive in (
                    "Strict-Transport-Security",
                    "X-Content-Type-Options",
                    "X-Frame-Options",
                    "Referrer-Policy",
                    "Permissions-Policy",
                    "Content-Security-Policy",
                    "frame-ancestors 'self'",
                ):
                    self.assertIn(directive, fe)
                for directive in (
                    "Strict-Transport-Security",
                    "X-Content-Type-Options",
                    "X-Frame-Options",
                    "Referrer-Policy",
                    "Permissions-Policy",
                    'Cache-Control "no-store"',
                ):
                    self.assertIn(directive, api)
                self.assertIn("well-known", dot)
                self.assertIn("return 404", dot)

    def test_vhosts_include_security_headers_block_dotfiles_and_avoid_bare_api_alias(self):
        vhost_sets = [MACOS_NGINX / "domains"]
        if DOCKER_NGINX.is_dir():
            vhost_sets.append(DOCKER_NGINX)
        for vdir in vhost_sets:
            for conf in sorted(vdir.glob("frontend-*.inc.conf")):
                if conf.name == "frontend-redirect.inc.conf":
                    continue
                with self.subTest(vhost=str(conf)):
                    text = conf.read_text(encoding="utf-8")
                    self.assertIn("security-headers-frontend.conf", text)
                    self.assertIn("block-dotfiles.conf", text)
            for conf in sorted(vdir.glob("server-*.inc.conf")):
                with self.subTest(vhost=str(conf)):
                    text = conf.read_text(encoding="utf-8")
                    self.assertIn("block-dotfiles.conf", text)
                    if conf.name != "server-auth.inc.conf":
                        self.assertIn("security-headers-api.conf", text)
                    else:
                        self.assertIn("Strict-Transport-Security", text)
                        self.assertIn("Permissions-Policy", text)
                    self.assertIsNone(
                        re.search(r"location /api\s*\{\s*alias\s+[^;]+[^/];", text),
                        f"bare non-slash /api alias in {conf}",
                    )


if __name__ == "__main__":
    unittest.main()

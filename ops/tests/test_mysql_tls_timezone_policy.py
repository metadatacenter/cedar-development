"""Keep MySQL TLS verification on by default and connection timezone profile-controlled.

cedar-main.yml must not hardcode useSSL, allowPublicKeyRetrieval=true, or a fixed legacy timezone.
The native server profile keeps VERIFY_CA and allowPublicKeyRetrieval=false; the native develop
and Docker Compose profiles document and apply the REQUIRED developer exception for self-signed
local MySQL CAs while keeping TLS encryption enabled and public-key retrieval off.
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


CEDAR_HOME = Path(__file__).resolve().parents[3]
MAIN = Path("cedar-config-library/src/main/resources/cedar-main.yml")
DB_SECTIONS = ("messagingServer", "dbLogging")
EXPECTED_PROPERTIES = {
    "sslMode": "${CEDAR_MYSQL_SSL_MODE:-VERIFY_CA}",
    "allowPublicKeyRetrieval": "${CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL:-false}",
    "serverTimezone": "${CEDAR_MYSQL_SERVER_TIMEZONE:-UTC}",
    "trustCertificateKeyStoreUrl": "${CEDAR_MYSQL_TRUSTSTORE_URL:-}",
    "trustCertificateKeyStorePassword": "${CEDAR_MYSQL_TRUSTSTORE_PASSWORD:-}",
    "trustCertificateKeyStoreType": "${CEDAR_MYSQL_TRUSTSTORE_TYPE:-}",
}
FORBIDDEN_KEYS = {"useSSL"}
MONITORED_KEYS = set(EXPECTED_PROPERTIES) | FORBIDDEN_KEYS


class UniqueKeysLoader(yaml.SafeLoader):
    """A duplicate section or property must not hide a setting in either parser."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"duplicate YAML key in mapping starting at line {node.start_mark.line + 1}")
        return mapping


def yaml_mysql_props(node, path=()):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in MONITORED_KEYS:
                yield path + (key,), value
            else:
                yield from yaml_mysql_props(value, path + (str(key),))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from yaml_mysql_props(item, path + (str(index),))


def resource_violations(path, text):
    """Check cedar-main.yml and any other production YAML/properties resources."""
    if path.suffix == ".properties":
        found = {}
        for line in re.sub(r"\\\n[ \t]*", "", text).splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "!")):
                continue
            parts = re.split(r"\s*[:=]\s*|\s+", stripped, maxsplit=1)
            key = parts[0]
            if key in MONITORED_KEYS:
                found[(key,)] = parts[1] if len(parts) == 2 else ""
    else:
        try:
            loaded = yaml.load(text, Loader=UniqueKeysLoader)
        except (yaml.YAMLError, ValueError) as error:
            return [f"{path}: {error}"]
        found = dict(yaml_mysql_props(loaded))

    errors = []
    if path == MAIN:
        for section in DB_SECTIONS:
            for key, expected in EXPECTED_PROPERTIES.items():
                location = (section, "properties", key)
                actual = found.pop(location, None)
                if actual != expected:
                    errors.append(f"{path}: {'.'.join(location)} must be {expected!r}, got {actual!r}")

    for location, value in found.items():
        key = location[-1]
        if key in FORBIDDEN_KEYS:
            errors.append(f"{path}: {'.'.join(location)} must not hardcode {key}; use sslMode")
        elif key == "allowPublicKeyRetrieval" and str(value).lower() == "true":
            errors.append(f"{path}: {'.'.join(location)} must not hardcode allowPublicKeyRetrieval=true")
        elif key == "serverTimezone" and str(value) == "America/Los_Angeles":
            errors.append(f"{path}: {'.'.join(location)} must not hardcode America/Los_Angeles")
        elif key == "sslMode" and str(value).upper() in ("DISABLED", "PREFERRED"):
            errors.append(f"{path}: {'.'.join(location)} must not disable or weaken TLS ({value!r})")
    return errors


def production_violations(home):
    required = {MAIN}
    errors = []
    repositories = [home / "cedar-config-library", home / "cedar-microservice-libraries",
                    *home.glob("cedar-*-server")]
    for repo in repositories:
        for root in [repo / "src/main/resources", *repo.glob("*/src/main/resources")]:
            if "cedar-test-support-library" in root.relative_to(repo).parts:
                continue
            for file in sorted(root.rglob("*")):
                if file.suffix not in (".properties", ".yml", ".yaml"):
                    continue
                if "assets" in file.relative_to(root).parts or not file.is_file():
                    continue
                path = file.relative_to(home)
                if file == root / MAIN.name and path != MAIN:
                    errors.append(f"{path}: can shadow {MAIN} on the classpath")
                text = file.read_text(encoding="utf-8")
                if text.strip():
                    required.discard(path)
                errors.extend(resource_violations(path, text))
    return errors + [f"{path}: missing or empty production resource" for path in sorted(required)]


def profile_violations(profile, mode):
    """Evaluate a checked-in profile in an isolated disposable CEDAR_HOME."""
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        for name in ("set-env-external.sh", "set-env-internal.sh"):
            (home / name).touch()
        script = home / "cedar-development/bin/templates" / profile.name
        script.parent.mkdir(parents=True)
        shutil.copyfile(profile, script)
        util = home / "cedar-development/bin/util"
        util.mkdir()
        for name in ("set-env-generic.sh", "set-dev-aliases.sh", "set-infra-aliases-osx.sh",
                     "set-infra-aliases-centos.sh", "set-infra-aliases-ubuntu.sh"):
            shutil.copyfile(CEDAR_HOME / "cedar-development/bin/util" / name, util / name)
        probe = r'''
            source "$1" >&2
            printf 'SSL_MODE=%s\n' "${CEDAR_MYSQL_SSL_MODE-<UNSET>}"
            printf 'PKR=%s\n' "${CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL-<UNSET>}"
            printf 'TZ=%s\n' "${CEDAR_MYSQL_SERVER_TIMEZONE-<UNSET>}"
            printf 'OPTS=%s\n' "$CEDAR_JAVA_OPTS $JAVA_TOOL_OPTIONS $JDK_JAVA_OPTIONS $_JAVA_OPTIONS"
        '''
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-ec", probe, "profile", str(script)],
            cwd=home, env={"HOME": directory, "CEDAR_HOME": directory, "CEDAR_PROFILE": mode,
                           "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=10)
    if result.returncode:
        return [f"{profile} ({mode}): could not evaluate isolated profile"]
    values = {}
    for line in result.stdout.splitlines():
        key, _, val = line.partition("=")
        values[key] = val

    errors = []
    ssl_mode = values.get("SSL_MODE")
    pkr = values.get("PKR")
    opts = values.get("OPTS", "")

    if mode == "server":
        if ssl_mode != "<UNSET>":
            errors.append(f"{profile} (server): CEDAR_MYSQL_SSL_MODE must stay unset (inherits VERIFY_CA), got {ssl_mode!r}")
        if pkr != "<UNSET>":
            errors.append(f"{profile} (server): CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL must stay unset (inherits false), got {pkr!r}")
        for prop in ("sslMode", "useSSL", "allowPublicKeyRetrieval"):
            if prop in opts:
                errors.append(f"{profile} (server): remove JVM override of {prop}")
    else:
        if ssl_mode != "REQUIRED":
            errors.append(f"{profile} ({mode}): CEDAR_MYSQL_SSL_MODE developer exception must be REQUIRED, got {ssl_mode!r}")
        if pkr != "<UNSET>":
            errors.append(f"{profile} ({mode}): CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL must stay unset (false), got {pkr!r}")
    return errors


class MysqlTlsTimezonePolicyTest(unittest.TestCase):

    def test_production_resources_enforce_mysql_tls_and_profile_timezone(self):
        errors = production_violations(CEDAR_HOME)
        self.assertFalse(errors, "\n".join(errors))

    def test_native_server_keeps_verify_ca_and_dev_profiles_use_required(self):
        templates = CEDAR_HOME / "cedar-development/bin/templates"
        for mode in ("server", "develop", "docker"):
            with self.subTest(mode=mode):
                name = "docker" if mode == "docker" else "native"
                errors = profile_violations(templates / f"cedar-profile-{name}.sh", mode)
                self.assertFalse(errors, "\n".join(errors))

    def test_developer_exception_and_overrides_are_documented(self):
        dev_root = CEDAR_HOME / "cedar-development"
        native = (dev_root / "bin/templates/cedar-profile-native.sh").read_text(encoding="utf-8")
        docker = (dev_root / "bin/templates/cedar-profile-docker.sh").read_text(encoding="utf-8")
        internal = (dev_root / "bin/templates/set-env-internal.sh").read_text(encoding="utf-8")
        runbook = (dev_root / "ops/BACKEND-RUNBOOK.md").read_text(encoding="utf-8")

        self.assertIn("VERIFY_CA", native)
        self.assertIn("CEDAR_MYSQL_SERVER_TIMEZONE", native)
        self.assertIn("self-signed", native.lower())
        self.assertIn("self-signed", docker.lower())
        self.assertIn("cedar-infra-mysql", docker)

        for var in (
            "CEDAR_MYSQL_SSL_MODE",
            "CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL",
            "CEDAR_MYSQL_SERVER_TIMEZONE",
            "CEDAR_MYSQL_TRUSTSTORE_URL",
            "CEDAR_MYSQL_TRUSTSTORE_PASSWORD",
            "CEDAR_MYSQL_TRUSTSTORE_TYPE",
        ):
            with self.subTest(var=var):
                self.assertRegex(
                    internal,
                    re.compile(rf"^#export {var}=", re.MULTILINE),
                    f"set-env-internal.sh must document {var}",
                )

        for token in ("VERIFY_CA", "allowPublicKeyRetrieval", "CEDAR_MYSQL_SSL_MODE", "CEDAR_MYSQL_SERVER_TIMEZONE"):
            with self.subTest(token=token):
                self.assertIn(token, runbook)


class MysqlTlsTimezoneFixturesTest(unittest.TestCase):
    CONFIG = """\
messagingServer:
  properties:
    serverTimezone: "${CEDAR_MYSQL_SERVER_TIMEZONE:-UTC}"
    sslMode: "${CEDAR_MYSQL_SSL_MODE:-VERIFY_CA}"
    allowPublicKeyRetrieval: "${CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL:-false}"
    trustCertificateKeyStoreUrl: "${CEDAR_MYSQL_TRUSTSTORE_URL:-}"
    trustCertificateKeyStorePassword: "${CEDAR_MYSQL_TRUSTSTORE_PASSWORD:-}"
    trustCertificateKeyStoreType: "${CEDAR_MYSQL_TRUSTSTORE_TYPE:-}"
dbLogging:
  properties:
    serverTimezone: "${CEDAR_MYSQL_SERVER_TIMEZONE:-UTC}"
    sslMode: "${CEDAR_MYSQL_SSL_MODE:-VERIFY_CA}"
    allowPublicKeyRetrieval: "${CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL:-false}"
    trustCertificateKeyStoreUrl: "${CEDAR_MYSQL_TRUSTSTORE_URL:-}"
    trustCertificateKeyStorePassword: "${CEDAR_MYSQL_TRUSTSTORE_PASSWORD:-}"
    trustCertificateKeyStoreType: "${CEDAR_MYSQL_TRUSTSTORE_TYPE:-}"
"""

    def test_valid_config_passes(self):
        self.assertEqual([], resource_violations(MAIN, self.CONFIG))

    def test_hardcoded_insecure_values_or_legacy_timezone_fail(self):
        for section in DB_SECTIONS:
            for key, bad_value in (
                ("sslMode", "DISABLED"),
                ("sslMode", "REQUIRED"),
                ("allowPublicKeyRetrieval", "true"),
                ("serverTimezone", "America/Los_Angeles"),
            ):
                with self.subTest(section=section, key=key, bad_value=bad_value):
                    doc = yaml.safe_load(self.CONFIG)
                    doc[section]["properties"][key] = bad_value
                    errors = resource_violations(MAIN, yaml.safe_dump(doc))
                    self.assertTrue(errors)
                    self.assertIn(f"{section}.properties.{key}", "\n".join(errors))

            with self.subTest(section=section, key="useSSL"):
                doc = yaml.safe_load(self.CONFIG)
                doc[section]["properties"]["useSSL"] = "false"
                errors = resource_violations(MAIN, yaml.safe_dump(doc))
                self.assertTrue(errors)
                self.assertIn("useSSL", "\n".join(errors))

    def test_server_profile_must_not_relax_tls(self):
        profile = Path(self.enterContext(tempfile.TemporaryDirectory())) / "native.sh"
        develop = 'if [ "$CEDAR_PROFILE" = develop ]; then export CEDAR_MYSQL_SSL_MODE="${CEDAR_MYSQL_SSL_MODE:-REQUIRED}"; fi\n'
        for bad_line in (
            'export CEDAR_MYSQL_SSL_MODE="REQUIRED"',
            'export CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL="true"',
            'export CEDAR_JAVA_OPTS="-Dcedar.config.dbLogging.properties.sslMode=DISABLED"',
        ):
            with self.subTest(bad_line=bad_line):
                profile.write_text(develop + bad_line + "\n", encoding="utf-8")
                self.assertTrue(profile_violations(profile, "server"))


if __name__ == "__main__":
    unittest.main()

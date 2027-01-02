"""Keep all 11 microservices on INFO default logging with unified bounded file rotation.

Every shipped config.yml must set org.metadatacenter to ${CEDAR_LOG_LEVEL:-INFO}, carry no
package-wide DEBUG/TRACE/ALL loggers, and enforce one rotation and retention policy across all 22
file appenders (application dropwizard.log and request access.log per server).
"""

import re
import unittest
from pathlib import Path

import yaml


CEDAR_HOME = Path(__file__).resolve().parents[3]
SERVERS = (
    "artifact",
    "bridge",
    "group",
    "messaging",
    "monitor",
    "openview",
    "repo",
    "resource",
    "terminology",
    "user",
    "worker",
)
EXPECTED_PACKAGE_LEVEL = "${CEDAR_LOG_LEVEL:-INFO}"
FORBIDDEN_LEVELS = {"DEBUG", "TRACE", "ALL"}
EXPECTED_FILE_POLICY = {
    "archive": True,
    "maxFileSize": "100MiB",
    "totalSizeCap": "2GiB",
    "archivedFileCount": 30,
}


class UniqueKeysLoader(yaml.SafeLoader):
    """A duplicate YAML key must not hide a logger or appender setting."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"duplicate YAML key in mapping starting at line {node.start_mark.line + 1}")
        return mapping


def config_path(home, server):
    repo = f"cedar-{server}-server"
    return home / repo / f"{repo}-application/src/main/resources/config.yml"


def _check_file_appenders(path, section_name, appenders):
    errors = []
    file_count = 0
    if not isinstance(appenders, list):
        return 0, [f"{path}: {section_name} must be a list"]
    for idx, appender in enumerate(appenders):
        if not isinstance(appender, dict) or appender.get("type") != "file":
            continue
        file_count += 1
        label = f"{path}: {section_name}[{idx}] ({appender.get('currentLogFilename', 'unknown')})"
        for key, expected in EXPECTED_FILE_POLICY.items():
            actual = appender.get(key)
            if actual != expected:
                errors.append(f"{label}: {key} must be {expected!r}, got {actual!r}")
        pattern = appender.get("archivedLogFilenamePattern", "")
        if not isinstance(pattern, str) or "%i" not in pattern or "%d" not in pattern or not pattern.endswith(".log.gz"):
            errors.append(
                f"{label}: archivedLogFilenamePattern must contain %d and %i and end with .log.gz, got {pattern!r}"
            )
    if file_count != 1:
        errors.append(f"{path}: {section_name} must define exactly 1 file appender, found {file_count}")
    return file_count, errors


def config_violations(path, text):
    try:
        doc = yaml.load(text, Loader=UniqueKeysLoader)
    except (yaml.YAMLError, ValueError) as error:
        return 0, [f"{path}: {error}"]
    if not isinstance(doc, dict):
        return 0, [f"{path}: expected YAML mapping"]

    errors = []
    logging = doc.get("logging")
    if not isinstance(logging, dict):
        return 0, [f"{path}: missing logging block"]

    root_level = str(logging.get("level", "")).upper()
    if root_level != "INFO":
        errors.append(f"{path}: logging.level must be 'INFO', got {logging.get('level')!r}")

    loggers = logging.get("loggers")
    if not isinstance(loggers, dict):
        errors.append(f"{path}: logging.loggers must be a mapping")
    else:
        pkg_level = loggers.get("org.metadatacenter")
        if pkg_level != EXPECTED_PACKAGE_LEVEL:
            errors.append(
                f"{path}: logging.loggers['org.metadatacenter'] must be {EXPECTED_PACKAGE_LEVEL!r}, got {pkg_level!r}"
            )
        for name, level in loggers.items():
            if str(level).strip().upper() in FORBIDDEN_LEVELS:
                errors.append(f"{path}: logger {name!r} must not default to {level!r}")

    app_files, app_errors = _check_file_appenders(path, "logging.appenders", logging.get("appenders"))
    errors.extend(app_errors)

    request_log = (doc.get("server") or {}).get("requestLog") if isinstance(doc.get("server"), dict) else None
    req_appenders = request_log.get("appenders") if isinstance(request_log, dict) else None
    req_files, req_errors = _check_file_appenders(path, "server.requestLog.appenders", req_appenders)
    errors.extend(req_errors)

    return app_files + req_files, errors


class LoggingPolicyTest(unittest.TestCase):

    def test_all_eleven_servers_exist_and_comply(self):
        discovered = sorted(
            p.parents[4].name.removeprefix("cedar-").removesuffix("-server")
            for p in CEDAR_HOME.glob("cedar-*-server/cedar-*-server-application/src/main/resources/config.yml")
        )
        self.assertEqual(list(SERVERS), discovered, "expected all 11 CEDAR server config.yml files")

        total_file_appenders = 0
        errors = []
        for server in SERVERS:
            path = config_path(CEDAR_HOME, server)
            self.assertTrue(path.is_file(), f"missing {path}")
            count, server_errors = config_violations(path.relative_to(CEDAR_HOME), path.read_text(encoding="utf-8"))
            total_file_appenders += count
            errors.extend(server_errors)

        self.assertFalse(errors, "\n".join(errors))
        self.assertEqual(22, total_file_appenders, "expected 22 bounded file appenders across 11 servers")

    def test_logging_policy_and_override_are_documented(self):
        dev_root = CEDAR_HOME / "cedar-development"
        internal = (dev_root / "bin/templates/set-env-internal.sh").read_text(encoding="utf-8")
        runbook = (dev_root / "ops/BACKEND-RUNBOOK.md").read_text(encoding="utf-8")
        log_queue = (dev_root / "ops/LOG-QUEUE-RUNBOOK.md").read_text(encoding="utf-8")

        self.assertRegex(internal, re.compile(r'^#export CEDAR_LOG_LEVEL="INFO"$', re.MULTILINE))
        for token in ("CEDAR_LOG_LEVEL", "100MiB", "2GiB", "archivedFileCount: 30", ".%i.log.gz"):
            with self.subTest(token=token):
                self.assertIn(token, runbook)
        self.assertIn("dropwizard-%d.%i.log.gz", log_queue)
        self.assertNotIn("five archives kept", log_queue)


class LoggingPolicyFixturesTest(unittest.TestCase):
    VALID = """\
server:
  requestLog:
    appenders:
      - type: file
        currentLogFilename: ${CEDAR_HOME}/log/cedar-demo-server/access.log
        archive: true
        archivedLogFilenamePattern: ${CEDAR_HOME}/log/cedar-demo-server/access-%d.%i.log.gz
        archivedFileCount: 30
        maxFileSize: 100MiB
        totalSizeCap: 2GiB
        timeZone: UTC
logging:
  level: INFO
  loggers:
    org.metadatacenter: "${CEDAR_LOG_LEVEL:-INFO}"
    org.metadatacenter.server.neo4j.proxy.AbstractNeo4JProxy: INFO
  appenders:
    - type: console
      threshold: ALL
      timeZone: UTC
      target: stdout
    - type: file
      currentLogFilename: ${CEDAR_HOME}/log/cedar-demo-server/dropwizard.log
      threshold: ALL
      archive: true
      archivedLogFilenamePattern: ${CEDAR_HOME}/log/cedar-demo-server/dropwizard-%d.%i.log.gz
      archivedFileCount: 30
      maxFileSize: 100MiB
      totalSizeCap: 2GiB
      timeZone: UTC
"""

    def test_valid_config_passes(self):
        count, errors = config_violations(Path("config.yml"), self.VALID)
        self.assertEqual(2, count)
        self.assertEqual([], errors)

    def test_debug_package_or_missing_env_default_fails(self):
        for bad in (
            self.VALID.replace('"${CEDAR_LOG_LEVEL:-INFO}"', "DEBUG"),
            self.VALID.replace('"${CEDAR_LOG_LEVEL:-INFO}"', "INFO"),
            self.VALID.replace("AbstractNeo4JProxy: INFO", "AbstractNeo4JProxy: DEBUG"),
        ):
            with self.subTest(bad=bad):
                _, errors = config_violations(Path("config.yml"), bad)
                self.assertTrue(errors)

    def test_unbounded_or_mismatched_appender_fails(self):
        for old, new in (
            ("maxFileSize: 100MiB", "maxFileSize: 500MiB"),
            ("totalSizeCap: 2GiB", "totalSizeCap: 10GiB"),
            ("archivedFileCount: 30", "archivedFileCount: 5"),
            ("dropwizard-%d.%i.log.gz", "dropwizard-%d.log"),
            ("access-%d.%i.log.gz", "access-%d.log.gz"),
        ):
            with self.subTest(old=old, new=new):
                _, errors = config_violations(Path("config.yml"), self.VALID.replace(old, new, 1))
                self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()

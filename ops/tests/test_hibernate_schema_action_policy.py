"""Keep Messaging, Monitor and Worker on schema validation on native servers.

The service hibernate.properties files still say update. They are safe together with the
cedar-main.yml overrides, the native profile and the applications selecting those overrides
through CedarHibernateBundle. The bundle's Java tests own the transfer to Dropwizard.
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
SERVICES = {"messaging": "getMessagingServerConfig", "monitor": "getDBLoggingConfig",
            "worker": "getDBLoggingConfig"}
AUTO = "hibernate.hbm2ddl.auto"
DEFAULT = "${CEDAR_MYSQL_SCHEMA_ACTION:-validate}"
# Even 'none' can displace Hibernate's validate when a JPA action is specified.
JPA_ACTIONS = {f"{prefix}.persistence.schema-generation.{target}.action"
               for prefix in ("jakarta", "javax") for target in ("database", "scripts")}
ACTIONS = {AUTO} | JPA_ACTIONS


def application(service):
    repo = f"cedar-{service}-server"
    return Path(repo) / f"{repo}-application/src/main"


FALLBACKS = {application(service) / "resources/hibernate.properties" for service in SERVICES}


class UniqueKeysLoader(yaml.SafeLoader):
    """A duplicate section or property must not hide a setting in either parser."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"duplicate YAML key in mapping starting at line {node.start_mark.line + 1}")
        return mapping


def yaml_actions(node, path=()):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ACTIONS:
                yield path + (key,), value
            else:
                yield from yaml_actions(value, path + (str(key),))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from yaml_actions(item, path + (str(index),))


def resource_violations(path, text):
    """Only the two actual properties maps can supply the development opt-in."""
    if path.suffix == ".properties":
        # Java accepts '=', ':' or whitespace, and joins continued lines.
        actions = {}
        for line in re.sub(r"\\\n[ \t]*", "", text).splitlines():
            parts = re.split(r"\s*[:=]\s*|\s+", line.strip(), maxsplit=1)
            key = parts[0]
            if key in ACTIONS:
                if (key,) in actions:
                    return [f"{path}: duplicate {key}"]
                actions[(key,)] = parts[1] if len(parts) == 2 else ""
    else:
        try:
            actions = dict(yaml_actions(yaml.load(text, Loader=UniqueKeysLoader)))
        except (yaml.YAMLError, ValueError) as error:
            return [f"{path}: {error}"]

    errors = []
    if path == MAIN:
        for section in ("messagingServer", "dbLogging"):
            location = (section, "properties", AUTO)
            if actions.pop(location, None) != DEFAULT:
                errors.append(f"{path}: {'.'.join(location)} must be {DEFAULT}")
    for location, value in actions.items():
        if location[-1] in JPA_ACTIONS:
            errors.append(f"{path}: {'.'.join(location)} competes with {AUTO}, remove the JPA action")
        elif value not in ("validate", "none") and not (path in FALLBACKS and value == "update"):
            errors.append(f"{path}: {'.'.join(location)} must not enable automatic DDL, use validate")
    return errors


def production_violations(home):
    # Require the known files in the scan itself. A sparse or missing checkout must fail.
    required = {MAIN, *FALLBACKS, *(path.with_name("config.yml") for path in FALLBACKS)}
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
                # CedarConfig asks the class loader for this name. A second copy could
                # hide both overrides even if it declares no schema action of its own.
                if file == root / MAIN.name and path != MAIN:
                    errors.append(f"{path}: can shadow {MAIN} on the classpath")
                text = file.read_text(encoding="utf-8")
                if text.strip():
                    required.discard(path)
                errors.extend(resource_violations(path, text))
    return errors + [f"{path}: missing or empty production resource" for path in sorted(required)]


def wired_to_database(java, getter):
    # Require construction with the right database and registration of that same bundle.
    code = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', " ", java, flags=re.DOTALL)
    match = re.search(r"\b(\w+)\s*=\s*new\s+CedarHibernateBundle\s*<[^>]*>\s*\(\s*"
                      rf"cedarConfig\s*\.\s*{getter}\s*\(\s*\)\s*,", code)
    return match is not None and re.search(
        rf"\bbootstrap\s*\.\s*addBundle\s*\(\s*{match[1]}\s*\)", code[match.end():]) is not None


def profile_violations(profile, mode):
    """Run only the checked-in profile and its versioned helpers in a clean disposable home."""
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
        # No inherited BASH_ENV, user dotfiles, installation credentials or action. Inspect
        # the exported action and JVM options only, without logging the profile's environment.
        probe = r'''
            source "$1" >&2
            printenv CEDAR_MYSQL_SCHEMA_ACTION || echo validate
            echo "$CEDAR_JAVA_OPTS $JAVA_TOOL_OPTIONS $JDK_JAVA_OPTIONS $_JAVA_OPTIONS"
        '''
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-ec", probe, "profile", str(script)],
            cwd=home, env={"HOME": directory, "CEDAR_HOME": directory, "CEDAR_PROFILE": mode,
                           "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=10)
    action, separator, options = result.stdout.partition("\n")
    if result.returncode or not separator:
        return [f"{profile} ({mode}): could not evaluate isolated profile"]
    expected = "validate" if mode == "server" else "update"
    if action != expected:
        return [f"{profile} ({mode}): CEDAR_MYSQL_SCHEMA_ACTION must be {expected}"]
    if mode == "server":
        return [f"{profile} (server): remove JVM override of {key}" for key in ACTIONS if key in options]
    return []


class HibernateSchemaActionPolicyTest(unittest.TestCase):

    def test_production_resources_require_schema_validation(self):
        errors = production_violations(CEDAR_HOME)
        self.assertFalse(errors, "\n".join(errors))

    def test_services_register_the_bundle_for_their_configured_database(self):
        bundle = Path("cedar-microservice-libraries/cedar-server-utils-dropwizard-library/"
                      "src/main/java/org/metadatacenter/cedar/util/dw/CedarHibernateBundle.java")
        source = (CEDAR_HOME / bundle).read_text(encoding="utf-8")
        self.assertRegex(source, r"\bclass\s+CedarHibernateBundle\b", f"{bundle}: missing shared bundle")
        for service, getter in SERVICES.items():
            with self.subTest(service=service):
                path = (application(service) / "java/org/metadatacenter/cedar" / service
                        / f"{service.title()}ServerApplication.java")
                java = (CEDAR_HOME / path).read_text(encoding="utf-8")
                self.assertTrue(wired_to_database(java, getter),
                                f"{path}: register CedarHibernateBundle with cedarConfig.{getter}() "
                                "so cedar-main.yml overrides hibernate.properties")

    def test_native_server_validates_and_development_profiles_opt_in(self):
        templates = CEDAR_HOME / "cedar-development/bin/templates"
        for mode in ("server", "develop", "docker"):
            with self.subTest(mode=mode):
                name = "docker" if mode == "docker" else "native"
                errors = profile_violations(templates / f"cedar-profile-{name}.sh", mode)
                self.assertFalse(errors, "\n".join(errors))


class SchemaActionFixturesTest(unittest.TestCase):
    CONFIG = """\
messagingServer:
  properties:
    hibernate.hbm2ddl.auto: "${CEDAR_MYSQL_SCHEMA_ACTION:-validate}"
dbLogging:
  properties:
    hibernate.hbm2ddl.auto: "${CEDAR_MYSQL_SCHEMA_ACTION:-validate}"
"""

    def test_both_maps_need_the_exact_default_and_opt_in(self):
        self.assertEqual([], resource_violations(MAIN, self.CONFIG))
        for section in ("messagingServer", "dbLogging"):
            for value in ("update", "validate", "${OTHER:-validate}", "${CEDAR_MYSQL_SCHEMA_ACTION:-create}"):
                with self.subTest(section=section, value=value):
                    config = yaml.safe_load(self.CONFIG)
                    config[section]["properties"][AUTO] = value
                    errors = resource_violations(MAIN, yaml.safe_dump(config))
                    self.assertIn(f"{section}.properties.{AUTO}", errors[0])

    def test_a_comment_wrong_path_or_duplicate_cannot_supply_validation(self):
        for text in (self.CONFIG.replace(AUTO, "# " + AUTO, 1),
                     self.CONFIG.replace("properties:", "wrong:", 1),
                     self.CONFIG.replace("properties:", "properties:\n    hibernate.hbm2ddl.auto: update", 1),
                     self.CONFIG + "dbLogging: {}\n"):
            with self.subTest(text=text):
                self.assertTrue(resource_violations(MAIN, text))

    def test_jpa_actions_compete_even_alongside_the_correct_default(self):
        for key in ("jakarta.persistence.schema-generation.database.action",
                    "javax.persistence.schema-generation.database.action",
                    "jakarta.persistence.schema-generation.scripts.action"):
            with self.subTest(key=key):
                errors = resource_violations(MAIN, self.CONFIG + f'    "{key}": none\n')
                self.assertIn(key, errors[0])
                for path in FALLBACKS:
                    self.assertIn(key, resource_violations(path, f"{AUTO}=update\n{key}: drop-and-create")[0])

    def test_only_the_existing_update_fallbacks_are_exempt(self):
        for path in FALLBACKS:
            with self.subTest(path=path):
                self.assertEqual([], resource_violations(path, f"! {AUTO}=create\n{AUTO} = update"))
                for setting in ("create-drop", "drop", "create", "unknown", f"update\n{AUTO}=update"):
                    self.assertTrue(resource_violations(path, f"{AUTO}={setting}"))
        self.assertEqual([], resource_violations(Path("other.properties"), f"{AUTO}=validate"))

    def test_scan_requires_every_input_and_excludes_test_resources(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def write(path, text):
            file = home / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")

        missing = production_violations(home)
        for path in {MAIN, *FALLBACKS}:
            self.assertIn(str(path), "\n".join(missing))
        write(MAIN, self.CONFIG)
        for path in FALLBACKS:
            write(path, f"{AUTO}=update")
            write(path.with_name("config.yml"), "server: {}")
        write(application("worker").parent / "test/resources/hibernate.properties", f"{AUTO}=create")
        self.assertEqual([], production_violations(home))

        extra = Path("cedar-monitor-server/cedar-monitor-server-core/src/main/resources/hibernate.properties")
        write(extra, "hibernate.hbm2ddl.\\\n  auto update")
        other = MAIN.with_name("additional.yaml")
        write(other, "properties: {hibernate.hbm2ddl.auto: create}")
        shadow = application("messaging") / "resources/cedar-main.yml"
        write(shadow, "messagingServer: {}")
        empty = application("worker") / "resources/config.yml"
        write(empty, "")
        errors = "\n".join(production_violations(home))
        for path in (extra, other, shadow, empty):
            self.assertIn(str(path), errors)

    def test_register_the_bundle_that_received_the_right_database(self):
        java = """db = new CedarHibernateBundle<>(
                    cedarConfig.getDBLoggingConfig(), Entity.class);
                  bootstrap.addBundle(db);"""
        self.assertTrue(wired_to_database(java, "getDBLoggingConfig"))
        self.assertFalse(wired_to_database(java, "getMessagingServerConfig"))
        self.assertFalse(wired_to_database(java.replace("(db)", "(other)"), "getDBLoggingConfig"))
        self.assertFalse(wired_to_database(f"/* {java} */", "getDBLoggingConfig"))

    def test_server_overrides_fail_even_if_develop_still_works(self):
        profile = Path(self.enterContext(tempfile.TemporaryDirectory())) / "native.sh"
        develop = 'if [ "$CEDAR_PROFILE" = develop ]; then export CEDAR_MYSQL_SCHEMA_ACTION=update; fi\n'
        for override in ('export CEDAR_MYSQL_SCHEMA_ACTION="update"',
                         'export CEDAR_JAVA_OPTS="-Dcedar.config.dbLogging.properties.hibernate.hbm2ddl.auto=create"'):
            with self.subTest(override=override):
                profile.write_text(develop + override, encoding="utf-8")
                self.assertEqual([], profile_violations(profile, "develop"))
                self.assertTrue(profile_violations(profile, "server"))


if __name__ == "__main__":
    unittest.main()

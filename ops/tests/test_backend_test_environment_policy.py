#!/usr/bin/env python3
"""Static guard against backend tests that read CEDAR variables from the process environment.

A backend suite resolves every CEDAR variable through CedarEnvironmentSource, whose override
cedar-test-support-library installs at the start of each test JVM. The override holds
CedarTestEnvironment's fabricated values and nothing from the process environment, so a suite
passes alike under a developer's profile, in a CI job and in a bare shell. A test that reads
System.getenv itself, or clears the override, sees whatever the surrounding shell exports
instead. It passes where the profile is sourced and fails under a plain ./mvnw verify. So does a
test in a module that builds a configuration without the test-support library on its test class
path, because no baseline is installed there and every read falls through to the process
environment.

The integration suites named *IT.java are exempt. They run only under -Popensearch-it, against
the OpenSearch the CI job starts, and read its address from the process environment by design.
So are the stand-in programs a test launches as a JVM of its own. Such a program reads the
environment its launcher built for the child process, which the test controls, and reading it is
how the test observes what the code under test passed on.
"""

import re
import tempfile
import unittest
from pathlib import Path


CEDAR_HOME = Path(__file__).resolve().parents[3]
# The servers, the shared libraries, and the command-line tools that build a CEDAR configuration.
# cedar-config-library is left out. It owns CedarEnvironmentSource, whose tests exercise the
# process environment as the default source and run without the test-support library.
BACKEND_REPOSITORIES = sorted(CEDAR_HOME.glob("cedar-*-server")) + [
    CEDAR_HOME / "cedar-microservice-libraries",
    CEDAR_HOME / "cedar-admin-tool",
    CEDAR_HOME / "cedar-cadsr-tools",
    CEDAR_HOME / "cedar-keycloak-event-listener",
]

# The baseline is derived from System.getenv() and keeps only the variables outside the CEDAR
# namespace. CedarTestBaselineTest holds that no CEDAR value of the process environment reaches it.
BASELINE_SOURCE = "CedarTestBaseline.java"

# Stand-in programs a test runs as a separate JVM, by path from CEDAR_HOME. Each reads the child
# process's own environment rather than the test JVM's.
CHILD_PROCESS_PROGRAMS = frozenset({
    # CandidateRunner starts it in place of the ingest worker. It checks whether the runner passed
    # CEDAR_BIOPORTAL_API_KEY to the worker for a BioPortal source, and withheld it otherwise.
    "cedar-terminology-server/cedar-terminology-server-core/src/test/java/org/metadatacenter/"
    "terms/ingest/RefreshCandidate.java",
})

RULES = (
    (re.compile(r'System\s*\.\s*getenv\s*\(\s*"CEDAR_'),
     "reads a CEDAR variable from the process environment"),
    (re.compile(r'System\s*\.\s*getenv\s*\(\s*CedarEnvironmentVariable\b'),
     "reads a CEDAR variable from the process environment"),
    (re.compile(r'System\s*\.\s*getenv\s*\(\s*\)'),
     "reads the whole process environment"),
    (re.compile(r'CedarEnvironmentSource\s*\.\s*clearOverride\s*\(\s*\)'),
     "clears the environment override, so later reads fall through to the process environment"),
    (re.compile(r'CedarEnvironmentSource\s*\.\s*setOverride\s*\(\s*null\s*\)'),
     "clears the environment override, so later reads fall through to the process environment"),
)

# The ways a module builds a configuration from the environment.
CONFIGURATION_ENTRY = re.compile(
    r'\b(?:CedarEnvironmentVariableProvider|CedarEnvironmentSource'
    r'|CedarConfig\s*\.\s*(?:getInstance|buildForEnvironment))\b'
)
TEST_SUPPORT_DEPENDENCY = re.compile(
    r'<dependency>(?:(?!</dependency>).)*<artifactId>\s*cedar-test-support-library\s*</artifactId>',
    re.DOTALL,
)
XML_COMMENT = re.compile(r'<!--.*?-->', re.DOTALL)

COMMENT_OR_LITERAL = re.compile(
    r'//[^\n]*|/\*.*?\*/|"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'',
    re.DOTALL,
)


def _line_number(text, offset):
    return text.count("\n", 0, offset) + 1


def _without_comments(text):
    """Blanks out comments and keeps string literals, preserving every offset. A string literal is
    matched only so that a comment marker inside it, as in "http://", does not start a comment."""
    def blank(match):
        token = match.group(0)
        if token.startswith("//") or token.startswith("/*"):
            return re.sub(r'[^\n]', " ", token)
        return token
    return COMMENT_OR_LITERAL.sub(blank, text)


def environment_violations(path, text):
    if path.name.endswith("IT.java") or path.name == BASELINE_SOURCE:
        return []
    code = _without_comments(text)
    violations = []
    for pattern, message in RULES:
        for match in pattern.finditer(code):
            violations.append((_line_number(code, match.start()), message))
    return sorted(violations)


def builds_a_configuration(module):
    """Whether any Java source of the module, main or test, builds a configuration from the
    environment."""
    return any(CONFIGURATION_ENTRY.search(_without_comments(path.read_text(encoding="utf-8")))
               for path in (module / "src").rglob("*.java") if path.is_file())


def carries_the_baseline(pom_text):
    return TEST_SUPPORT_DEPENDENCY.search(XML_COMMENT.sub("", pom_text)) is not None


def modules_without_the_baseline(repository):
    """The modules of one repository whose tests can build a configuration but whose test class
    path lacks cedar-test-support-library, which installs the baseline."""
    missing = []
    for pom in sorted(repository.glob("**/pom.xml")):
        module = pom.parent
        if "target" in module.relative_to(repository).parts:
            continue
        if module.name == "cedar-test-support-library" or not (module / "src" / "test").is_dir():
            continue
        if builds_a_configuration(module) and not carries_the_baseline(pom.read_text(encoding="utf-8")):
            missing.append(module)
    return missing


def backend_test_sources(repository):
    """The Java files the policy reads in one backend repository: its test trees, and for the shared
    libraries also the test-support library's main tree, which installs the baseline."""
    source_roots = list(repository.glob("**/src/test"))
    if repository.name == "cedar-microservice-libraries":
        source_roots.append(repository / "cedar-test-support-library" / "src" / "main")
    return [path for source_root in source_roots for path in source_root.rglob("*.java")
            if path.is_file()]


class BackendTestEnvironmentPolicyTest(unittest.TestCase):

    def test_backend_tests_do_not_read_the_process_environment(self):
        present = [repository for repository in BACKEND_REPOSITORIES if repository.is_dir()]
        if not present:
            # A checkout of cedar-development alone has no backend repository beside it. Passing
            # there would report a scan that never happened.
            self.skipTest(f"no backend repository beside cedar-development under {CEDAR_HOME}")
        violations = []
        empty = []
        for repository in present:
            sources = backend_test_sources(repository)
            if not sources:
                empty.append(repository.name)
            for path in sources:
                if path.relative_to(CEDAR_HOME).as_posix() in CHILD_PROCESS_PROGRAMS:
                    continue
                text = path.read_text(encoding="utf-8")
                for line, message in environment_violations(path, text):
                    violations.append(f"{path.relative_to(CEDAR_HOME)}:{line}: {message}")

        self.assertEqual([], empty, "backend repositories present without test sources to scan")
        self.assertEqual(
            [],
            violations,
            "Backend tests must take every CEDAR value from CedarEnvironmentSource, whose test "
            "baseline holds CedarTestEnvironment's values. Add a missing value to "
            "CedarTestEnvironment, set a test's own values with CedarEnvironmentSource.setOverride, "
            "and restore the previous override afterwards rather than clearing it:\n"
            + "\n".join(violations),
        )

    def test_modules_that_build_a_configuration_carry_the_baseline(self):
        present = [repository for repository in BACKEND_REPOSITORIES if repository.is_dir()]
        if not present:
            self.skipTest(f"no backend repository beside cedar-development under {CEDAR_HOME}")
        missing = [str(module.relative_to(CEDAR_HOME))
                   for repository in present for module in modules_without_the_baseline(repository)]
        self.assertEqual(
            [],
            missing,
            "A module whose sources build a configuration from the environment must declare "
            "cedar-test-support-library as a test dependency, so its tests read the test baseline "
            "rather than the process environment:\n" + "\n".join(missing),
        )

    def test_a_module_is_judged_by_its_sources_and_its_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            repository = Path(folder) / "cedar-example-server"
            module = repository / "cedar-example-server-core"
            source = module / "src/main/java/Example.java"
            source.parent.mkdir(parents=True)
            (module / "src/test/java").mkdir(parents=True)
            pom = module / "pom.xml"
            pom.write_text("<project><!-- <dependency><artifactId>cedar-test-support-library</artifactId>"
                           "</dependency> --></project>\n")

            source.write_text("// CedarConfig.getInstance(environment)\nclass Example {}\n")
            self.assertEqual([], modules_without_the_baseline(repository), "a comment builds nothing")

            source.write_text("class Example { Object c = CedarConfig.getInstance(environment); }\n")
            self.assertEqual([module], modules_without_the_baseline(repository),
                             "a commented-out dependency is not a dependency")

            pom.write_text("<project><dependencies><dependency><groupId>org.metadatacenter</groupId>"
                           "<artifactId>cedar-test-support-library</artifactId><scope>test</scope>"
                           "</dependency></dependencies></project>\n")
            self.assertEqual([], modules_without_the_baseline(repository))

    def test_each_kind_of_process_environment_read_is_reported(self):
        java = """String host = System.getenv("CEDAR_NEO4J_HOST");
String key = System.getenv(CedarEnvironmentVariable.CEDAR_HOST.getName());
Map<String, String> all = new HashMap<>(System.getenv());
CedarEnvironmentSource.clearOverride();
CedarEnvironmentSource.setOverride(null);
"""
        self.assertEqual(
            [(1, "reads a CEDAR variable from the process environment"),
             (2, "reads a CEDAR variable from the process environment"),
             (3, "reads the whole process environment"),
             (4, "clears the environment override, so later reads fall through to the process environment"),
             (5, "clears the environment override, so later reads fall through to the process environment")],
            environment_violations(Path("ServerTest.java"), java),
        )

    def test_permitted_reads_are_not_reported(self):
        java = """String temporary = System.getenv("TMPDIR");
CedarEnvironmentSource.setOverride(previous);
String url = "http://example.org"; CedarEnvironmentSource.clearOverride();
"""
        self.assertEqual(
            [(3, "clears the environment override, so later reads fall through to the process environment")],
            environment_violations(Path("ServerTest.java"), java),
        )

    def test_comments_are_not_code(self):
        java = """// System.getenv("CEDAR_HOST") is never read here.
/* Nor is System.getenv(),
   nor CedarEnvironmentSource.clearOverride(). */
String host = "unchanged";
"""
        self.assertEqual([], environment_violations(Path("ServerTest.java"), java))

    def test_the_opensearch_suites_and_the_baseline_are_exempt(self):
        java = 'String host = System.getenv().getOrDefault("CEDAR_OPENSEARCH_HOST", "127.0.0.1");\n'
        self.assertEqual([], environment_violations(Path("IndexedSearchOpenSearchIT.java"), java))
        self.assertEqual([], environment_violations(Path(BASELINE_SOURCE), java))
        self.assertEqual([(1, "reads the whole process environment")],
                         environment_violations(Path("IndexedSearchOpenSearchTest.java"), java))

    def test_only_java_sources_in_test_trees_are_scanned(self):
        with tempfile.TemporaryDirectory() as folder:
            repository = Path(folder) / "cedar-example-server"
            main = repository / "cedar-example-server-application/src/main/java/Example.java"
            main.parent.mkdir(parents=True)
            main.write_text("class Example {}\n")
            config = repository / "cedar-example-server-application/src/test/resources/test-config.yml"
            config.parent.mkdir(parents=True)
            config.write_text("server: {}\n")
            self.assertEqual([], backend_test_sources(repository))
            test = repository / "cedar-example-server-application/src/test/java/ExampleTest.java"
            test.parent.mkdir(parents=True)
            test.write_text("class ExampleTest {}\n")
            self.assertEqual([test], backend_test_sources(repository))


if __name__ == "__main__":
    unittest.main()

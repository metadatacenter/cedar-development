"""Validate CEDAR Semgrep rules and (when semgrep is installed) run `semgrep --test`."""

from pathlib import Path
import re
import shutil
import subprocess
import unittest

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - stdlib fallback when PyYAML is absent
    yaml = None


SEMGREP_DIR = Path(__file__).resolve().parent / "semgrep"
REQUIRED_RULE_KEYS = {"id", "languages", "severity", "message"}
PATTERN_KEYS = {"pattern", "patterns", "pattern-either", "pattern-regex"}
VALID_SEVERITIES = {"INFO", "WARNING", "ERROR"}


def _parse_rules_stdlib(text: str) -> list[dict]:
    """Minimal stdlib parser for top-level Semgrep rule blocks when PyYAML is unavailable."""
    rules: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        m_id = re.match(r"^\s*-\s+id:\s*([A-Za-z0-9_.-]+)\s*$", line)
        if m_id:
            if current is not None:
                rules.append(current)
            current = {"id": m_id.group(1)}
            continue
        if current is None:
            continue
        m_key = re.match(r"^\s{4}([A-Za-z0-9_-]+):\s*(.*)$", line)
        if m_key:
            current[m_key.group(1)] = m_key.group(2).strip()
    if current is not None:
        rules.append(current)
    return rules


class SemgrepRulesTest(unittest.TestCase):
    def test_rule_files_are_valid_and_have_unique_ids(self):
        rule_files = sorted(SEMGREP_DIR.glob("*.yml"))
        self.assertTrue(rule_files, "Expected at least one Semgrep rule file")

        seen_ids = set()
        for rule_file in rule_files:
            with self.subTest(rule_file=rule_file.name):
                text = rule_file.read_text(encoding="utf-8")
                if yaml is not None:
                    data = yaml.safe_load(text)
                    self.assertIsInstance(data, dict)
                    rules = data.get("rules")
                    self.assertIsInstance(rules, list)
                else:
                    rules = _parse_rules_stdlib(text)
                self.assertTrue(rules, f"{rule_file.name} defines no rules")

                fixture_candidates = [
                    p for p in SEMGREP_DIR.glob(f"{rule_file.stem}.*") if p.suffix != ".yml"
                ]
                self.assertTrue(
                    fixture_candidates,
                    f"Missing semgrep --test fixture for {rule_file.name}",
                )
                fixture_text = "\n".join(
                    p.read_text(encoding="utf-8") for p in fixture_candidates
                )

                for rule in rules:
                    missing = REQUIRED_RULE_KEYS - set(rule.keys())
                    self.assertFalse(missing, f"Rule missing keys {missing} in {rule_file.name}")
                    self.assertTrue(
                        PATTERN_KEYS & set(rule.keys()),
                        f"Rule {rule['id']} has no pattern clause",
                    )
                    self.assertIn(rule["severity"], VALID_SEVERITIES)
                    self.assertNotIn(rule["id"], seen_ids, f"Duplicate rule id {rule['id']}")
                    seen_ids.add(rule["id"])
                    self.assertRegex(
                        fixture_text,
                        rf"ruleid:\s*{re.escape(rule['id'])}\b",
                        f"Fixture for {rule_file.name} must exercise ruleid: {rule['id']}",
                    )

    def test_semgrep_cli_fixtures_when_installed(self):
        semgrep = shutil.which("semgrep")
        if not semgrep:
            self.skipTest("semgrep CLI not installed locally; executed in sast-semgrep.yml CI")
        proc = subprocess.run(
            [semgrep, "--test", "--metrics=off", str(SEMGREP_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"semgrep --test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()

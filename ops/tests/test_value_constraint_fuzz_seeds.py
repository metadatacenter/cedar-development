"""The first byte selects the reader. The remaining bytes must still be a complete document."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "testing"))
from cedar_java_fuzz import TARGETS, seed_corpus


class StandaloneSeedTest(unittest.TestCase):
    def test_positive_and_negative_seeds_reach_the_standalone_case(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "cedar-test-artifacts/contracts/value-constraints/definitions"
            source.mkdir(parents=True)
            (source / "text.yaml").write_text("type: value-constraint\\ndatatype: xsd:string\\n")
            (source / "text.json").write_text('{"_valueConstraints":{"datatype":"xsd:string"}}')
            for target, selector, suffix in (("yaml-reader", 4, ".yaml"), ("json-reader", 4, ".json"),
                                             ("validator", 3, ".json")):
                with self.subTest(target=target):
                    out = home / target
                    self.assertEqual(2, seed_corpus(home, TARGETS[target], out))
                    good, bad = [file.read_bytes() for file in sorted(out.iterdir())]
                    self.assertEqual(bytes([selector]) + (source / ("text" + suffix)).read_bytes(), good)
                    self.assertEqual(selector, bad[0])
                    if suffix == ".json":
                        self.assertEqual("unknown", json.loads(bad[1:])["_valueConstraints"]["datatype"])
                    else:
                        self.assertIn(b"datatype: unknown", bad[1:])

import json
from pathlib import Path
import sys
import unittest

OPS_TERM_DIR = Path(__file__).resolve().parents[1] / "terminology"
if str(OPS_TERM_DIR) not in sys.path:
    sys.path.insert(0, str(OPS_TERM_DIR))

import build_open_standard_codesystems as mod  # noqa: E402


class TestBuildOpenStandardCodeSystems(unittest.TestCase):
    def test_build_ucum_merges_essence_nlm_and_extra(self) -> None:
        essence = """<?xml version="1.0" encoding="utf-8"?>
        <root xmlns="http://unitsofmeasure.org/ucum-essence" version="2.3" revision-date="2026-12-08">
          <prefix Code="m"><name>milli</name></prefix>
          <base-unit Code="m"><name>meter</name></base-unit>
          <unit Code="g"><name>gram</name><name>gramme</name></unit>
        </root>"""
        nlm_pages = [[1, ["mg/dL"], {"name": ["milligram per deciliter"], "category": ["Mass Concentration"]}]]
        cs = mod.build_ucum_codesystem(essence, nlm_pages, {"mm[Hg]": "millimeter of mercury", "g": "ignored dup"})
        self.assertEqual(cs["url"], "http://unitsofmeasure.org")
        self.assertEqual(cs["version"], "2.3")
        by_code = {c["code"]: c for c in cs["concept"]}
        self.assertEqual(set(by_code), {"g", "m", "mg/dL", "mm[Hg]"})
        self.assertEqual(by_code["g"]["display"], "gram")
        self.assertEqual(by_code["g"]["designation"], [{"value": "gramme"}])
        self.assertEqual(by_code["mg/dL"]["display"], "milligram per deciliter")

    def test_build_bcp47_marks_deprecated_and_merges_extras(self) -> None:
        reg = """File-Date: 2026-08-01
%%
Type: language
Subtag: en
Description: English
%%
Type: language
Subtag: iw
Description: Hebrew
Deprecated: 1989-01-01
%%
Type: region
Subtag: US
Description: United States
"""
        cs = mod.build_bcp47_codesystem(reg, {"en-US": "English (United States)"})
        self.assertEqual(cs["url"], "urn:ietf:bcp:47")
        self.assertEqual(cs["version"], "2026-08-01")
        by_code = {c["code"]: c for c in cs["concept"]}
        self.assertEqual(set(by_code), {"en", "en-US", "iw"})
        self.assertEqual(by_code["iw"]["property"], [{"code": "status", "valueCode": "deprecated"}])

    def test_build_bcp13_parses_templates_and_obsolete(self) -> None:
        app_csv = "Name,Template,Reference\nfhir+json,application/fhir+json,[HL7]\nold-type (OBSOLETE),application/old-type,[RFC]\n"
        cs = mod.build_bcp13_codesystem({"application": app_csv}, {"text/fhirpath": "FHIRPath"})
        by_code = {c["code"]: c for c in cs["concept"]}
        self.assertIn("application/fhir+json", by_code)
        self.assertIn("text/fhirpath", by_code)
        self.assertEqual(by_code["application/old-type"]["property"], [{"code": "status", "valueCode": "deprecated"}])

    def test_build_iso3166_and_iso4217(self) -> None:
        iso3166 = json.dumps({"3166-1": [{"alpha_2": "US", "alpha_3": "USA", "numeric": "840", "name": "United States"}]})
        cs3 = mod.build_iso3166_codesystem(iso3166)
        self.assertEqual({c["code"] for c in cs3["concept"]}, {"US", "USA", "840"})

        iso4217 = '<ISO_4217 Pblshd="2026-09-17"><CcyTbl><CcyNtry><Ccy>USD</Ccy><CcyNm>US Dollar</CcyNm></CcyNtry><CcyNtry><Ccy>USD</Ccy><CcyNm>US Dollar</CcyNm></CcyNtry></CcyTbl></ISO_4217>'
        cs4 = mod.build_iso4217_codesystem(iso4217)
        self.assertEqual(cs4["version"], "2026-09-17")
        self.assertEqual(len(cs4["concept"]), 1)
        self.assertEqual(cs4["concept"][0]["code"], "USD")

    def test_build_cvx_strips_bom_and_marks_inactive(self) -> None:
        cvx = "\ufeff54 |adenovirus|adenovirus vaccine||Inactive|False|2010/05/28\n19 |BCG|BCG vaccine||Active|False|2020/01/02\n"
        cs = mod.build_cvx_codesystem(cvx)
        self.assertEqual(cs["version"], "2020-01-02")
        by_code = {c["code"]: c for c in cs["concept"]}
        self.assertEqual(by_code["54"]["property"], [{"code": "status", "valueCode": "inactive"}])
        self.assertNotIn("property", by_code["19"])

    def test_build_nucc_constructs_two_level_hierarchy(self) -> None:
        nucc = (
            "Code,Grouping,Classification,Specialization,Definition,Notes,Display Name,Section\n"
            "122300000X,Dental Providers,Dentist,,Dentist def,,Dentist,Individual\n"
            "1223G0001X,Dental Providers,Dentist,General Practice,GP def,,General Practice Dentistry,Individual\n"
        )
        cs = mod.build_nucc_codesystem(nucc, "26.1")
        self.assertEqual(cs["count"], 2)
        self.assertEqual(len(cs["concept"]), 1)
        root = cs["concept"][0]
        self.assertEqual(root["code"], "122300000X")
        self.assertEqual(len(root["concept"]), 1)
        self.assertEqual(root["concept"][0]["code"], "1223G0001X")


if __name__ == "__main__":
    unittest.main()

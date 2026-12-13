#!/usr/bin/env python3
"""Tests for ops/terminology/cedar_research_index.py using synthetic fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

TERMINOLOGY_DIR = Path(__file__).resolve().parents[1] / "terminology"
TOOL_PATH = TERMINOLOGY_DIR / "cedar_research_index.py"
if str(TERMINOLOGY_DIR) not in sys.path:
    sys.path.insert(0, str(TERMINOLOGY_DIR))

import cedar_research_index as cri  # noqa: E402


def _canonical_run_id(manifest: dict[str, Any]) -> str:
    canonical = json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _write_run(
    run_dir: Path,
    fields: list[dict[str, Any]],
    evaluations: list[dict[str, Any]],
    *,
    manifest_body: dict[str, Any] | None = None,
    summary: dict[str, Any] | None = None,
    newline: str = "\n",
) -> dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    fields_bytes = "".join(
        json.dumps(row, ensure_ascii=False, allow_nan=False) + newline
        for row in fields
    ).encode("utf-8")
    evals_bytes = "".join(
        json.dumps(ev, ensure_ascii=False, allow_nan=False) + newline
        for ev in evaluations
    ).encode("utf-8")

    (run_dir / "fields.jsonl").write_bytes(fields_bytes)
    (run_dir / "evaluations.jsonl").write_bytes(evals_bytes)

    manifest = manifest_body or {
        "corpus": "synthetic-cedar-corpus",
        "inputScope": {"templates": ["template-A", "template-B", "template-C"]},
        "policy": {"floatingDefault": "included", "maxDepth": 3},
        "sources": [
            {"acronym": "TEST", "before": "v1", "after": "v2"},
            {"acronym": "ALT", "before": "v1", "after": "v2"},
        ],
    }
    run_id = _canonical_run_id(manifest)
    report = {
        "run": run_id,
        "manifest": manifest,
        "results": {
            "fields.jsonl": hashlib.sha256(fields_bytes).hexdigest(),
            "evaluations.jsonl": hashlib.sha256(evals_bytes).hexdigest(),
        },
        # Intentionally include mismatched summary counts to ensure build derives counts from data.
        "summary": summary
        if summary is not None
        else {"fields": 999999, "evaluations": 888888, "note": "opaque-summary"},
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return report


def _make_proof(
    iri: str,
    *,
    label: str = "Assay",
    acronym: str = "TEST",
    ordinal: int = 0,
    resolved: str = "v1",
    root: str = "https://example.org/R",
    path: list[str] | None = None,
    obsolete: bool = False,
    replaced_by: str | None = None,
) -> dict[str, Any]:
    return {
        "source": {
            "kind": "branch",
            "ordinal": ordinal,
            "acronym": acronym,
            "declared": None,
            "resolved": resolved,
            "target": root,
            "maxDepth": 2,
        },
        "path": path if path is not None else [root, iri],
        "label": label,
        "obsolete": obsolete,
        "replacedBy": replaced_by,
    }


def _empty_side(
    *,
    status: str = "complete",
    sources: list[dict[str, Any]] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    checks: dict[str, Any] | None = None,
    coverage: Any = None,
    members: dict[str, list[dict[str, Any]]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    side: dict[str, Any] = {
        "status": status,
        "sources": [] if sources is None else sources,
        "diagnostics": [] if diagnostics is None else diagnostics,
        "checks": {} if checks is None else checks,
        "coverage": coverage,
        "members": {} if members is None else members,
    }
    if extra:
        side.update(extra)
    return side


def _build_rich_fixture(run_dir: Path) -> dict[str, Any]:
    """Create a rich synthetic fixture covering all contract features."""
    fp_shared = "a" * 64
    fp_partial = "b" * 64
    fp_unavail = "c" * 64
    fp_case_uni = "d" * 64

    iri_t1 = "https://example.org/T1"
    iri_t1_lower = "https://example.org/t1"
    iri_pct = "https://example.org/A%20B"
    iri_space = "https://example.org/A B"
    iri_pct_lower = "https://example.org/A%2fB"
    iri_pct_upper = "https://example.org/A%2FB"
    iri_uni_e = "https://example.org/caf\u00e9"
    iri_uni_high = "https://example.org/\U0001f9ec-gene"
    iri_uni_pua = "https://example.org/\ue000-pua"
    iri_label_decoy = "https://example.org/decoy-member"
    iri_only_after = "https://example.org/AddedOnly"

    proof_t1_p1 = _make_proof(iri_t1, label="Assay Primary", ordinal=0, resolved="v1")
    proof_t1_p2 = _make_proof(
        iri_t1,
        label="Assay Secondary",
        acronym="ALT",
        ordinal=1,
        resolved="v1",
        path=["https://example.org/R2", "https://example.org/Mid", iri_t1],
    )
    proof_t1_after = _make_proof(iri_t1, label="Assay Renamed", ordinal=0, resolved="v2")
    proof_added = _make_proof(iri_only_after, label="New Term", ordinal=0, resolved="v2")

    # fp_shared: shared by fields 42 and 105; T1 present on both sides with multiple paths before.
    ev_shared = {
        "fingerprint": fp_shared,
        "before": _empty_side(
            status="complete",
            sources=[
                {"acronym": "TEST", "ordinal": 0, "resolved": "v1"},
                {"acronym": "ALT", "ordinal": 1, "resolved": "v1"},
            ],
            diagnostics=[{"code": "INFO_ORDER", "message": "kept order"}],
            checks={"depthExceeded": False, "cycles": 0},
            coverage={"expanded": 2, "total": 2},
            members={
                iri_t1: [proof_t1_p1, proof_t1_p2],
                iri_pct: [_make_proof(iri_pct, label="Encoded Space")],
            },
            extra={"unknownSideProp": {"nested": [1, 2, 3]}, "sourceTag": "before-verbatim"},
        ),
        "after": _empty_side(
            status="complete",
            sources=[{"acronym": "TEST", "ordinal": 0, "resolved": "v2"}],
            diagnostics=[],
            checks={"depthExceeded": False},
            coverage={"expanded": 2, "total": 2},
            members={
                iri_only_after: [proof_added],
                iri_t1: [proof_t1_after],
            },
            extra={"unknownSideProp": "after-extra"},
        ),
        "difference": {
            "status": "complete",
            "added": [iri_only_after],
            "removed": [iri_pct],
            "shared": [iri_t1],
            "labelsChanged": [iri_t1],
            "metadataChanged": [],
            "pathsChanged": [iri_t1],
        },
    }

    # fp_partial: before complete has T1; after is partial with T1 absent (cannot establish loss!)
    # and another member present.
    ev_partial = {
        "fingerprint": fp_partial,
        "before": _empty_side(
            status="complete",
            members={iri_t1: [_make_proof(iri_t1, label="Partial Before")]},
        ),
        "after": _empty_side(
            status="partial",
            diagnostics=[{"code": "TIMEOUT", "source": "TEST"}],
            checks={"truncated": True},
            coverage={"ratio": 0.4},
            members={
                iri_label_decoy: [
                    # Label looks exactly like iri_t1, but the member key is iri_label_decoy!
                    _make_proof(iri_label_decoy, label=iri_t1, resolved="v2")
                ]
            },
        ),
        "difference": {
            "status": "partial",
            "added": [iri_label_decoy],
            "removed": None,
            "shared": [],
            "labelsChanged": [],
            "metadataChanged": [],
            "pathsChanged": [],
        },
    }

    # fp_unavail: before complete, after unavailable, all six difference arrays null.
    ev_unavail = {
        "fingerprint": fp_unavail,
        "before": _empty_side(
            status="complete",
            members={
                iri_t1_lower: [_make_proof(iri_t1_lower, label="Lowercase t1")],
            },
        ),
        "after": _empty_side(
            status="unavailable",
            diagnostics=[{"code": "OFFLINE", "message": "source unavailable"}],
            checks={},
            coverage=None,
            members={},
        ),
        "difference": {
            "status": "unavailable",
            "added": None,
            "removed": None,
            "shared": None,
            "labelsChanged": None,
            "metadataChanged": None,
            "pathsChanged": None,
        },
    }

    # fp_case_uni: tests exact case, escaping, Unicode, and Python sorted() ordering across pages.
    case_uni_members = {
        iri_uni_high: [_make_proof(iri_uni_high, label="Supplementary Emoji")],
        iri_uni_pua: [_make_proof(iri_uni_pua, label="PUA")],
        iri_uni_e: [_make_proof(iri_uni_e, label="Café")],
        iri_space: [_make_proof(iri_space, label="Raw Space")],
        iri_pct: [_make_proof(iri_pct, label="Pct Space")],
        iri_pct_lower: [_make_proof(iri_pct_lower, label="Pct Lower Slash")],
        iri_pct_upper: [_make_proof(iri_pct_upper, label="Pct Upper Slash")],
        iri_t1_lower: [_make_proof(iri_t1_lower, label="Lowercase")],
        iri_label_decoy: [_make_proof(iri_label_decoy, label=iri_t1)],
    }
    ev_case_uni = {
        "fingerprint": fp_case_uni,
        "before": _empty_side(status="complete", members={}),
        "after": _empty_side(status="complete", members=case_uni_members),
        "difference": {
            "status": "complete",
            "added": sorted(case_uni_members.keys()),
            "removed": [],
            "shared": [],
            "labelsChanged": [],
            "metadataChanged": [],
            "pathsChanged": [],
        },
    }

    # Deliberately out-of-ID order to verify original file order is preserved!
    fields = [
        {
            "field": 42,
            "key": "template-A",
            "name": "Assay",
            "pointer": "/properties/Assay",
            "sha256": "1" * 64,
            "status": "bibo:draft",
            "floating": 1,
            "fingerprint": fp_shared,
            "change": "membership",
            "default": "included -> excluded",
            "extraFieldProp": {"keep": True},
        },
        {
            "field": 7,
            "key": "template-B",
            "name": "Sample",
            "pointer": "/properties/Sample",
            "sha256": "2" * 64,
            "status": "bibo:published",
            "floating": 0,
            "fingerprint": fp_partial,
            "change": "unresolved",
            "default": None,
        },
        {
            "field": 105,
            "key": "template-B",
            "name": "Assay Copy",
            "pointer": "/properties/AssayCopy",
            "sha256": "3" * 64,
            "status": "bibo:draft",
            "floating": 1,
            "fingerprint": fp_shared,
            "change": "metadataOrPath",
            "default": "unchanged",
        },
        {
            "field": 12542,
            "key": "template-A",
            "name": "Offline Field",
            "pointer": "/properties/Offline",
            "sha256": "4" * 64,
            "status": "bibo:draft",
            "floating": 1,
            "fingerprint": fp_unavail,
            "change": "pinned",
            "default": "pinned",
        },
        {
            "field": 9,
            "key": "template-C",
            "name": "Unicode & Escaping",
            "pointer": "/properties/Unicode",
            "sha256": "5" * 64,
            "status": "bibo:published",
            "floating": 0,
            "fingerprint": fp_case_uni,
            "change": "unchanged",
            "default": None,
        },
    ]
    evaluations = [ev_shared, ev_partial, ev_unavail, ev_case_uni]
    report = _write_run(run_dir, fields, evaluations)
    return {
        "report": report,
        "fields": fields,
        "evaluations": evaluations,
        "iris": {
            "t1": iri_t1,
            "t1_lower": iri_t1_lower,
            "pct": iri_pct,
            "space": iri_space,
            "pct_lower": iri_pct_lower,
            "pct_upper": iri_pct_upper,
            "uni_e": iri_uni_e,
            "uni_high": iri_uni_high,
            "uni_pua": iri_uni_pua,
            "decoy": iri_label_decoy,
            "only_after": iri_only_after,
        },
        "fingerprints": {
            "shared": fp_shared,
            "partial": fp_partial,
            "unavail": fp_unavail,
            "case_uni": fp_case_uni,
        },
    }


def _run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(TOOL_PATH), *args],
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        check=False,
    )


class ResearchIndexContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run"
        self.db_path = self.root / "index.sqlite"
        self.fixture = _build_rich_fixture(self.run_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_counts_permissions_schema_and_opaque_manifest(self) -> None:
        built = cri.build(self.run_dir, self.db_path)
        self.assertEqual(
            built,
            {
                "run": self.fixture["report"]["run"],
                "fields": len(self.fixture["fields"]),
                "evaluations": len(self.fixture["evaluations"]),
            },
        )
        # Counts must be derived from imported data, not copied from manifest.summary.
        self.assertNotEqual(built["fields"], self.fixture["report"]["summary"]["fields"])

        if os.name == "posix":
            mode = stat.S_IMODE(self.db_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

        # Verify schema version, opaque manifest preservation, and deduplicated evidence storage.
        conn = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version;").fetchone()[0], cri.SCHEMA_VERSION)
            meta = conn.execute(
                "SELECT run_id, field_count, evaluation_count, manifest_json FROM run_meta WHERE id = 1"
            ).fetchone()
            self.assertEqual(meta[0], self.fixture["report"]["run"])
            self.assertEqual(meta[1], 5)
            self.assertEqual(meta[2], 4)
            self.assertEqual(json.loads(meta[3]), self.fixture["report"])

            # Shared fingerprint (used by fields 42 and 105) stores T1 evidence only once per side.
            fp_shared = self.fixture["fingerprints"]["shared"]
            t1 = self.fixture["iris"]["t1"]
            stored_count = conn.execute(
                "SELECT COUNT(*) FROM member_evidence WHERE fingerprint = ? AND iri = ?",
                (fp_shared, t1),
            ).fetchone()[0]
            self.assertEqual(stored_count, 2)  # once for before, once for after
        finally:
            conn.close()

    def test_shared_fingerprints_multiple_paths_both_sides_partial_and_null_diffs(self) -> None:
        cri.build(self.run_dir, self.db_path)
        iris = self.fixture["iris"]
        evals = {ev["fingerprint"]: ev for ev in self.fixture["evaluations"]}

        # Exact term lookup for T1:
        # - Field 42 (fp_shared): matches both sides (2 paths before, 1 after) -> returned ONCE.
        # - Field 7 (fp_partial): matches before, after is partial with empty paths -> preserved!
        # - Field 105 (fp_shared): shares fingerprint with 42 -> returned in original file order.
        # - Field 12542 (fp_unavail): has lowercase t1 only -> MUST NOT match.
        # - Field 9 (fp_case_uni): has decoy member whose label == T1 -> MUST NOT match.
        res = cri.inspect(self.db_path, term=iris["t1"])
        self.assertEqual(res["run"], self.fixture["report"]["run"])
        self.assertEqual(res["term"], iris["t1"])
        self.assertEqual(res["total"], 3)
        self.assertEqual([f["field"] for f in res["fields"]], [42, 7, 105])

        f42, f7, f105 = res["fields"]
        self.assertEqual(f42["extraFieldProp"], {"keep": True})
        self.assertEqual(f42["evidence"]["before"]["status"], "complete")
        self.assertEqual(
            f42["evidence"]["before"]["paths"],
            evals[f42["fingerprint"]]["before"]["members"][iris["t1"]],
        )
        self.assertEqual(len(f42["evidence"]["before"]["paths"]), 2)
        self.assertEqual(f42["evidence"]["after"]["status"], "complete")
        self.assertEqual(
            f42["evidence"]["after"]["paths"],
            evals[f42["fingerprint"]]["after"]["members"][iris["t1"]],
        )

        # Shared fingerprint gives identical evidence for field 105, as an independent object.
        self.assertEqual(f105["evidence"], f42["evidence"])
        self.assertIsNot(f105["evidence"]["before"]["paths"], f42["evidence"]["before"]["paths"])

        # Partial after-side preserves status='partial' and empty paths=[].
        self.assertEqual(f7["evidence"]["before"]["status"], "complete")
        self.assertEqual(len(f7["evidence"]["before"]["paths"]), 1)
        self.assertEqual(f7["evidence"]["after"], {"status": "partial", "paths": []})

        # Case-sensitive, escaping-sensitive, and Unicode-exact matching.
        res_lower = cri.inspect(self.db_path, term=iris["t1_lower"])
        self.assertEqual([f["field"] for f in res_lower["fields"]], [12542, 9])
        self.assertEqual(res_lower["fields"][0]["evidence"]["after"], {"status": "unavailable", "paths": []})

        res_pct = cri.inspect(self.db_path, term=iris["pct"])
        self.assertEqual([f["field"] for f in res_pct["fields"]], [42, 105, 9])

        res_space = cri.inspect(self.db_path, term=iris["space"])
        self.assertEqual([f["field"] for f in res_space["fields"]], [9])

        res_pct_lower = cri.inspect(self.db_path, term=iris["pct_lower"])
        self.assertEqual([f["field"] for f in res_pct_lower["fields"]], [9])

        res_pct_upper = cri.inspect(self.db_path, term=iris["pct_upper"])
        self.assertEqual([f["field"] for f in res_pct_upper["fields"]], [9])

        res_uni = cri.inspect(self.db_path, term=iris["uni_high"])
        self.assertEqual([f["field"] for f in res_uni["fields"]], [9])

        # Decoy label that looks like an IRI does not falsely match; searching the actual decoy IRI does.
        res_decoy = cri.inspect(self.db_path, term=iris["decoy"])
        self.assertEqual([f["field"] for f in res_decoy["fields"]], [7, 9])

        # Members drill-down on unavailable side preserves all 6 null change counts & side metadata.
        m_unavail = cri.inspect(self.db_path, field=12542, side="after")
        self.assertEqual(m_unavail["run"], self.fixture["report"]["run"])
        self.assertEqual(m_unavail["field"], self.fixture["fields"][3])
        self.assertEqual(m_unavail["side"], "after")
        self.assertEqual(m_unavail["status"], "unavailable")
        self.assertEqual(
            m_unavail["diagnostics"],
            [{"code": "OFFLINE", "message": "source unavailable"}],
        )
        self.assertEqual(m_unavail["checks"], {})
        self.assertIsNone(m_unavail["coverage"])
        self.assertEqual(
            m_unavail["changes"],
            {
                "added": None,
                "removed": None,
                "shared": None,
                "labelsChanged": None,
                "metadataChanged": None,
                "pathsChanged": None,
            },
        )
        self.assertEqual(m_unavail["total"], 0)
        self.assertEqual(m_unavail["members"], {})

        # Partial difference preserves null removed count while reporting integer lengths for arrays.
        m_partial = cri.inspect(self.db_path, field=7, side="after")
        self.assertEqual(m_partial["status"], "partial")
        self.assertEqual(
            m_partial["changes"],
            {
                "added": 1,
                "removed": None,
                "shared": 0,
                "labelsChanged": 0,
                "metadataChanged": 0,
                "pathsChanged": 0,
            },
        )
        self.assertEqual(m_partial["total"], 1)

        # Verbatim expansion properties (including unknown properties) and source order survive.
        m_before_42 = cri.inspect(self.db_path, field=42, side="before")
        self.assertEqual(
            m_before_42["sources"],
            [
                {"acronym": "TEST", "ordinal": 0, "resolved": "v1"},
                {"acronym": "ALT", "ordinal": 1, "resolved": "v1"},
            ],
        )
        self.assertEqual(m_before_42["unknownSideProp"], {"nested": [1, 2, 3]})
        self.assertEqual(m_before_42["sourceTag"], "before-verbatim")
        self.assertEqual(
            m_before_42["changes"],
            {
                "added": 1,
                "removed": 1,
                "shared": 1,
                "labelsChanged": 1,
                "metadataChanged": 0,
                "pathsChanged": 1,
            },
        )
        self.assertNotIn("status", m_before_42["changes"])

    def test_pagination_concatenation_and_intersecting_filters(self) -> None:
        cri.build(self.run_dir, self.db_path)
        expected_fields = self.fixture["fields"]

        # Concatenate pages of fields (limit=2) and compare against original file order.
        collected: list[dict[str, Any]] = []
        for offset in (0, 2, 4, 6):
            page = cri.inspect(self.db_path, offset=offset, limit=2)
            self.assertNotIn("term", page)
            self.assertEqual(page["total"], len(expected_fields))
            collected.extend(page["fields"])
        self.assertEqual(collected, expected_fields)
        # Page past the end is empty but preserves total.
        past_end = cri.inspect(self.db_path, offset=100, limit=5)
        self.assertEqual(past_end["total"], len(expected_fields))
        self.assertEqual(past_end["fields"], [])

        # Intersecting filters: key + change + term.
        t1 = self.fixture["iris"]["t1"]
        r_key = cri.inspect(self.db_path, key="template-B")
        self.assertEqual([f["field"] for f in r_key["fields"]], [7, 105])

        r_change = cri.inspect(self.db_path, change="metadataOrPath")
        self.assertEqual([f["field"] for f in r_change["fields"]], [105])

        r_key_term = cri.inspect(self.db_path, key="template-B", term=t1)
        self.assertEqual(r_key_term["total"], 2)
        self.assertEqual([f["field"] for f in r_key_term["fields"]], [7, 105])

        r_all_three = cri.inspect(
            self.db_path, key="template-B", change="metadataOrPath", term=t1
        )
        self.assertEqual(r_all_three["total"], 1)
        self.assertEqual([f["field"] for f in r_all_three["fields"]], [105])

        # Empty result set.
        r_empty = cri.inspect(self.db_path, key="template-C", term=t1)
        self.assertEqual(r_empty["term"], t1)
        self.assertEqual(r_empty["total"], 0)
        self.assertEqual(r_empty["fields"], [])

        r_missing_term = cri.inspect(self.db_path, term="https://example.org/NEVER_PRESENT")
        self.assertEqual(r_missing_term["total"], 0)
        self.assertEqual(r_missing_term["fields"], [])

        # Concatenate member pages for field 9 (Unicode, PUA, supplementary plane, escaping, case)
        # and prove exact Python sorted(members) order!
        expected_members = self.fixture["evaluations"][3]["after"]["members"]
        expected_keys = sorted(expected_members.keys())
        collected_keys: list[str] = []
        collected_members: dict[str, Any] = {}
        for offset in range(0, len(expected_keys) + 3, 3):
            page = cri.inspect(self.db_path, field=9, side="after", offset=offset, limit=3)
            self.assertEqual(page["total"], len(expected_keys))
            collected_keys.extend(page["members"].keys())
            collected_members.update(page["members"])

        self.assertEqual(collected_keys, expected_keys)
        self.assertEqual(collected_members, expected_members)

    def test_invalid_arguments_and_unknown_field(self) -> None:
        cri.build(self.run_dir, self.db_path)

        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, offset=-1)
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, offset=True)  # type: ignore[arg-type]
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, limit=0)
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, limit=251)
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, limit=False)  # type: ignore[arg-type]
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, change="bogus")
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, side="both")
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, field=42, term=self.fixture["iris"]["t1"])
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, field=True)  # type: ignore[arg-type]
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, field="42")  # type: ignore[arg-type]
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path, field=999999)

    def test_cli_json_and_concise_errors(self) -> None:
        # Build via CLI.
        p_build = _run_cli("build", "--run-dir", str(self.run_dir), "--output", str(self.db_path))
        self.assertEqual(p_build.returncode, 0, p_build.stderr)
        self.assertEqual(p_build.stderr, "")
        self.assertEqual(
            json.loads(p_build.stdout),
            {"run": self.fixture["report"]["run"], "fields": 5, "evaluations": 4},
        )

        # Fields query via CLI.
        p_fields = _run_cli(
            "fields",
            "--db",
            str(self.db_path),
            "--change",
            "membership",
            "--offset",
            "0",
            "--limit",
            "25",
        )
        self.assertEqual(p_fields.returncode, 0, p_fields.stderr)
        parsed_fields = json.loads(p_fields.stdout)
        self.assertEqual(parsed_fields["total"], 1)
        self.assertEqual([f["field"] for f in parsed_fields["fields"]], [42])

        # Term + key query via CLI.
        p_term = _run_cli(
            "fields",
            "--db",
            str(self.db_path),
            "--term",
            self.fixture["iris"]["t1"],
            "--key",
            "template-A",
        )
        self.assertEqual(p_term.returncode, 0, p_term.stderr)
        parsed_term = json.loads(p_term.stdout)
        self.assertEqual(parsed_term["term"], self.fixture["iris"]["t1"])
        self.assertEqual([f["field"] for f in parsed_term["fields"]], [42])

        # Members query via CLI.
        p_members = _run_cli(
            "members",
            "--db",
            str(self.db_path),
            "--field",
            "42",
            "--side",
            "before",
            "--offset",
            "0",
            "--limit",
            "10",
        )
        self.assertEqual(p_members.returncode, 0, p_members.stderr)
        parsed_members = json.loads(p_members.stdout)
        self.assertEqual(parsed_members["field"]["field"], 42)
        self.assertEqual(parsed_members["side"], "before")
        self.assertEqual(parsed_members["total"], 2)

        # CLI error: unknown field -> nonzero, concise stderr, no traceback.
        p_err = _run_cli("members", "--db", str(self.db_path), "--field", "77777")
        self.assertNotEqual(p_err.returncode, 0)
        self.assertEqual(p_err.stdout, "")
        self.assertNotIn("Traceback", p_err.stderr)
        self.assertIn("77777", p_err.stderr)

        # CLI error: invalid limit -> nonzero, concise stderr, no traceback.
        p_bad_limit = _run_cli("fields", "--db", str(self.db_path), "--limit", "251")
        self.assertNotEqual(p_bad_limit.returncode, 0)
        self.assertEqual(p_bad_limit.stdout, "")
        self.assertNotIn("Traceback", p_bad_limit.stderr)

        # CLI error on malformed JSONL must not echo raw input record content.
        bad_run = self.root / "bad_run"
        shutil.copytree(self.run_dir, bad_run)
        secret_marker = "RAW_RECORD_SHOULD_NOT_LEAK_12345"
        (bad_run / "fields.jsonl").write_text(f'{{"broken": "{secret_marker}"\n', encoding="utf-8")
        p_malformed = _run_cli(
            "build", "--run-dir", str(bad_run), "--output", str(self.root / "bad.sqlite")
        )
        self.assertNotEqual(p_malformed.returncode, 0)
        self.assertNotIn("Traceback", p_malformed.stderr)
        self.assertNotIn(secret_marker, p_malformed.stderr)

    def test_field_lookup_cannot_escape_a_filter(self) -> None:
        cri.build(self.run_dir, self.db_path)
        expected = cri.inspect(self.db_path, field=42)
        self.assertEqual(expected, cri.inspect(self.db_path, field=42, key="template-A", change="membership"))
        for criteria in (dict(key="other"), dict(change="unresolved"), dict(offset=2**64)):
            with self.assertRaises(cri.ResearchIndexError):
                cri.inspect(self.db_path, field=42, **criteria)

    def test_duplicate_nested_key_rejected_even_with_correct_digest(self) -> None:
        fields = self.run_dir / "fields.jsonl"
        text = fields.read_text().replace("{", '{"nested":{"value":1,"value":2},', 1)
        fields.write_text(text)
        path = self.run_dir / "manifest.json"
        report = json.loads(path.read_text())
        report["results"]["fields.jsonl"] = hashlib.sha256(fields.read_bytes()).hexdigest()
        path.write_text(json.dumps(report))
        with self.assertRaisesRegex(cri.ResearchIndexError, "malformed JSON"):
            cri.build(self.run_dir, self.db_path)

    def test_incomplete_side_cannot_claim_a_complete_difference(self) -> None:
        ev = self.fixture["evaluations"][0]
        ev["after"]["status"] = "partial"
        bad = self.root / "bad"
        _write_run(bad, [self.fixture["fields"][0]], [ev])
        with self.assertRaisesRegex(cri.ResearchIndexError, "incomplete side"):
            cri.build(bad, self.db_path)

    def test_tampering_each_input_file_fails(self) -> None:
        # 1. Tamper manifest.json (alter manifest body without updating run ID).
        run_m = self.root / "tamper_manifest"
        shutil.copytree(self.run_dir, run_m)
        m = json.loads((run_m / "manifest.json").read_text(encoding="utf-8"))
        m["manifest"]["corpus"] = "tampered"
        (run_m / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_m, self.root / "m.sqlite")

        # 2. Tamper fields.jsonl (valid JSON, digest mismatch).
        run_f = self.root / "tamper_fields"
        shutil.copytree(self.run_dir, run_f)
        raw_f = (run_f / "fields.jsonl").read_text(encoding="utf-8")
        (run_f / "fields.jsonl").write_text(raw_f.replace("Assay", "Assay!"), encoding="utf-8")
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_f, self.root / "f.sqlite")

        # 3. Tamper evaluations.jsonl (valid JSON, digest mismatch).
        run_e = self.root / "tamper_evals"
        shutil.copytree(self.run_dir, run_e)
        raw_e = (run_e / "evaluations.jsonl").read_text(encoding="utf-8")
        (run_e / "evaluations.jsonl").write_text(
            raw_e.replace("Assay Primary", "Assay Tampered"), encoding="utf-8"
        )
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_e, self.root / "e.sqlite")

        # 4. Line ending change alters exact byte hash and must fail.
        run_crlf = self.root / "tamper_crlf"
        shutil.copytree(self.run_dir, run_crlf)
        (run_crlf / "fields.jsonl").write_bytes(
            (run_crlf / "fields.jsonl").read_bytes().replace(b"\n", b"\r\n")
        )
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_crlf, self.root / "crlf.sqlite")

    def test_duplicate_and_unmatched_references_with_recomputed_hashes(self) -> None:
        base_fields = self.fixture["fields"]
        base_evals = self.fixture["evaluations"]

        # Duplicate field ID with recomputed hashes.
        dup_field_run = self.root / "dup_field"
        dup_field_row = dict(base_fields[0], name="Duplicate ID")
        _write_run(dup_field_run, [*base_fields, dup_field_row], base_evals)
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(dup_field_run, self.root / "dup_field.sqlite")

        # Duplicate evaluation fingerprint with recomputed hashes.
        dup_eval_run = self.root / "dup_eval"
        _write_run(dup_eval_run, base_fields, [*base_evals, base_evals[0]])
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(dup_eval_run, self.root / "dup_eval.sqlite")

        # Dangling field -> evaluation reference with recomputed hashes.
        dangling_run = self.root / "dangling_field"
        dangling_row = dict(base_fields[0], field=888, fingerprint="f" * 64)
        _write_run(dangling_run, [*base_fields, dangling_row], base_evals)
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(dangling_run, self.root / "dangling.sqlite")

        # Orphan / unreferenced evaluation with recomputed hashes.
        orphan_run = self.root / "orphan_eval"
        orphan_eval = {
            "fingerprint": "e" * 64,
            "before": _empty_side(),
            "after": _empty_side(),
            "difference": {
                "status": "complete",
                "added": [],
                "removed": [],
                "shared": [],
                "labelsChanged": [],
                "metadataChanged": [],
                "pathsChanged": [],
            },
        }
        _write_run(orphan_run, base_fields, [*base_evals, orphan_eval])
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(orphan_run, self.root / "orphan.sqlite")

    def test_failed_rebuild_preserves_existing_index_and_cleans_temp_files(self) -> None:
        cri.build(self.run_dir, self.db_path)
        original_bytes = self.db_path.read_bytes()
        before_entries = set(self.root.iterdir())

        bad_run = self.root / "bad_rebuild_run"
        shutil.copytree(self.run_dir, bad_run)
        (bad_run / "evaluations.jsonl").write_bytes(b'{"fingerprint":"x"}\n')

        with self.assertRaises(cri.ResearchIndexError):
            cri.build(bad_run, self.db_path)

        # Previous index is completely intact and still queryable.
        self.assertEqual(self.db_path.read_bytes(), original_bytes)
        res = cri.inspect(self.db_path, term=self.fixture["iris"]["t1"])
        self.assertEqual(res["total"], 3)

        # No leftover temporary sibling files in output directory.
        after_entries = set(self.root.iterdir()) - {bad_run}
        self.assertEqual(after_entries, before_entries)

    def test_prevent_overwriting_source_files(self) -> None:
        for target in (
            self.run_dir,
            self.run_dir / "manifest.json",
            self.run_dir / "fields.jsonl",
            self.run_dir / "evaluations.jsonl",
        ):
            with self.assertRaises(cri.ResearchIndexError):
                cri.build(self.run_dir, target)

        if os.name == "posix":
            link_path = self.root / "link_to_fields"
            link_path.symlink_to(self.run_dir / "fields.jsonl")
            with self.assertRaises(cri.ResearchIndexError):
                cri.build(self.run_dir, link_path)

    def test_queries_work_after_inputs_moved_away_and_readonly(self) -> None:
        cri.build(self.run_dir, self.db_path)
        moved_dir = self.root / "moved_elsewhere"
        self.run_dir.rename(moved_dir)
        shutil.rmtree(moved_dir)
        self.assertFalse(self.run_dir.exists())

        # Make the database file read-only to confirm read-only query mode works without writes.
        if os.name == "posix":
            os.chmod(self.db_path, 0o400)
        try:
            f_res = cri.inspect(self.db_path, term=self.fixture["iris"]["t1"])
            self.assertEqual(f_res["total"], 3)
            m_res = cri.inspect(self.db_path, field=42, side="after")
            self.assertEqual(m_res["total"], 2)
        finally:
            if os.name == "posix":
                os.chmod(self.db_path, 0o600)

    def test_reverse_lookup_query_plan_uses_index(self) -> None:
        cri.build(self.run_dir, self.db_path)
        conn = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            plan_rows = conn.execute(
                "EXPLAIN QUERY PLAN "
                "WITH matched_fingerprints AS ("
                "  SELECT DISTINCT me.fingerprint "
                "  FROM member_evidence AS me "
                "  WHERE me.iri = ?"
                ") "
                "SELECT f.fingerprint, f.row_json "
                "FROM matched_fingerprints AS mf "
                "JOIN fields AS f ON f.fingerprint = mf.fingerprint "
                "ORDER BY f.row_order ASC LIMIT ? OFFSET ?",
                (self.fixture["iris"]["t1"], 25, 0),
            ).fetchall()
            details = [str(row[-1]) for row in plan_rows]
            joined = "\n".join(details)

            # Verify reverse lookup uses the IRI index without depending on exact wording.
            self.assertTrue(
                any("idx_member_evidence_iri" in line for line in details),
                f"Expected index usage in query plan, got:\n{joined}",
            )
            self.assertFalse(
                any(
                    "SCAN" in line.upper()
                    and "member_evidence" in line
                    and "INDEX" not in line.upper()
                    for line in details
                ),
                f"Unexpected full table scan on member_evidence:\n{joined}",
            )
        finally:
            conn.close()

    def test_empty_run_and_crlf_valid_run(self) -> None:
        # Valid empty run (0 fields, 0 evaluations).
        empty_run = self.root / "empty_run"
        empty_db = self.root / "empty.sqlite"
        report = _write_run(empty_run, [], [])
        self.assertEqual(
            cri.build(empty_run, empty_db),
            {"run": report["run"], "fields": 0, "evaluations": 0},
        )
        self.assertEqual(
            cri.inspect(empty_db),
            {"run": report["run"], "total": 0, "fields": []},
        )

        # Valid CRLF-encoded run verifies exact byte hashes including CRLF.
        crlf_run = self.root / "crlf_run"
        crlf_db = self.root / "crlf.sqlite"
        crlf_report = _write_run(
            crlf_run,
            self.fixture["fields"][:1],
            self.fixture["evaluations"][:1],
            newline="\r\n",
        )
        self.assertEqual(
            cri.build(crlf_run, crlf_db),
            {"run": crlf_report["run"], "fields": 1, "evaluations": 1},
        )

    def test_invalid_or_wrong_schema_database_rejected(self) -> None:
        # Non-SQLite file.
        junk = self.root / "not_a_db.sqlite"
        junk.write_text("not sqlite", encoding="utf-8")
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(junk)

        # Wrong PRAGMA user_version.
        cri.build(self.run_dir, self.db_path)
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA user_version = 99;")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(cri.ResearchIndexError):
            cri.inspect(self.db_path)

    def test_special_uri_characters_in_db_path_and_zero_field_id(self) -> None:
        # Ensure SQLite URI read-only opening handles #, ?, %, and spaces safely,
        # and field ID 0 is handled without falsy-value bugs.
        special_dir = self.root / "dir with spaces #1 ?q %20"
        special_db = special_dir / "index #2.sqlite"
        zero_run = self.root / "zero_field_run"
        zero_row = dict(self.fixture["fields"][0], field=0)
        _write_run(zero_run, [zero_row], self.fixture["evaluations"][:1])

        cri.build(zero_run, special_db)
        res = cri.inspect(special_db, field=0, side="before")
        self.assertEqual(res["field"]["field"], 0)
        self.assertEqual(res["total"], 2)


if __name__ == "__main__":
    unittest.main()

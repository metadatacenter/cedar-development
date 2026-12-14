"""End-to-end Python-to-Java regression tests for large branch and value-set release impact.

Uses exclusively synthetic SQLite catalogs/snapshots, synthetic template corpora, and
synthetic observation fixtures. Runs offline against the sibling terminology server shaded JAR.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_large_branch_impact as large_impact
import cedar_observations as obs
import cedar_research_index as research_index
import cedar_research_inspect as research_inspect
import cedar_research_replay as replay
import cedar_staged_impact as staged
import cedar_usage_index as usage
from cedar_usage_index import digest, encoded, file_digest


CATALOG_SCHEMA = """
CREATE TABLE ontology (
  iri  TEXT PRIMARY KEY,
  name TEXT NOT NULL
);
CREATE TABLE ontology_source (
  acronym        TEXT PRIMARY KEY,
  iri            TEXT REFERENCES ontology(iri),
  name           TEXT NOT NULL,
  source_iri     TEXT,
  default_format TEXT,
  raw_namespace  TEXT,
  kind           TEXT NOT NULL DEFAULT 'ontology'
);
CREATE TABLE snapshot (
  version_id       TEXT NOT NULL,
  acronym          TEXT NOT NULL REFERENCES ontology_source(acronym),
  declared_version TEXT,
  released_at      TEXT,
  ingested_at      TEXT NOT NULL,
  format           TEXT NOT NULL,
  hierarchy_status TEXT NOT NULL,
  class_count      INTEGER,
  edge_count       INTEGER,
  file_path        TEXT NOT NULL,
  file_hash        TEXT NOT NULL,
  license_tier     TEXT NOT NULL,
  backend          TEXT DEFAULT 'bioportal',
  submission_id    INTEGER,
  source_date      TEXT,
  PRIMARY KEY (version_id, acronym)
);
CREATE TABLE version_tag (
  acronym    TEXT NOT NULL REFERENCES ontology_source(acronym),
  tag        TEXT NOT NULL,
  version_id TEXT NOT NULL,
  PRIMARY KEY (acronym, tag),
  FOREIGN KEY (version_id, acronym) REFERENCES snapshot(version_id, acronym)
);
CREATE TABLE ingest_event (
  id               TEXT PRIMARY KEY,
  acronym          TEXT NOT NULL,
  version_id       TEXT,
  kind             TEXT NOT NULL,
  status           TEXT NOT NULL,
  backend          TEXT,
  submission_id    INTEGER,
  declared_version TEXT,
  released_at      TEXT,
  source_date      TEXT,
  started_at       TEXT NOT NULL,
  retrieved_at     TEXT,
  completed_at     TEXT NOT NULL,
  raw_file_path    TEXT,
  raw_file_hash    TEXT,
  error_type       TEXT
);
"""

SNAPSHOT_SCHEMA = """
CREATE TABLE concept (
  id          INTEGER PRIMARY KEY,
  iri         TEXT NOT NULL UNIQUE,
  pref_label  TEXT,
  obsolete    INTEGER NOT NULL DEFAULT 0,
  replaced_by TEXT
);
CREATE TABLE edge (
  child_id    INTEGER NOT NULL,
  parent_id   INTEGER NOT NULL,
  source_pred TEXT,
  PRIMARY KEY (child_id, parent_id)
) WITHOUT ROWID;
CREATE INDEX idx_edge_parent ON edge(parent_id);
CREATE TABLE closure (
  ancestor_id   INTEGER NOT NULL,
  descendant_id INTEGER NOT NULL,
  PRIMARY KEY (ancestor_id, descendant_id)
) WITHOUT ROWID;
CREATE INDEX idx_closure_desc ON closure(descendant_id);
CREATE TABLE root (concept_id INTEGER PRIMARY KEY);
CREATE TABLE relation (
  subject_id INTEGER NOT NULL,
  predicate  TEXT NOT NULL,
  object_id  INTEGER NOT NULL,
  PRIMARY KEY (subject_id, predicate, object_id)
) WITHOUT ROWID;
CREATE TABLE label (
  concept_id INTEGER NOT NULL,
  property   TEXT NOT NULL,
  lang       TEXT NOT NULL DEFAULT '',
  value      TEXT NOT NULL,
  PRIMARY KEY (concept_id, property, lang, value)
) WITHOUT ROWID;
CREATE TABLE definition (
  concept_id INTEGER NOT NULL,
  property   TEXT NOT NULL,
  lang       TEXT NOT NULL DEFAULT '',
  value      TEXT NOT NULL,
  PRIMARY KEY (concept_id, property, lang, value)
) WITHOUT ROWID;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def find_shaded_jar() -> Path | None:
    target_dir = (
        Path(__file__).resolve().parents[3]
        / "cedar-terminology-server"
        / "cedar-terminology-server-application"
        / "target"
    )
    if not target_dir.is_dir():
        return None
    matches = sorted(
        p for p in target_dir.glob("cedar-terminology-server-application-*.jar")
        if not p.name.startswith("original-") and p.is_file()
    )
    return matches[-1] if matches else None


def write_snapshot(
    path: Path,
    concepts: list[tuple[str, str | None, int, str | None]],
    edges: list[tuple[str, str, str]],
    *,
    flat_direct_closure: bool = False,
) -> tuple[int, int]:
    """Create a valid SnapshotStore SQLite database in one transaction."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA synchronous = OFF")
        db.execute("PRAGMA journal_mode = OFF")
        db.executescript(SNAPSHOT_SCHEMA)
        db.executemany(
            "INSERT INTO concept(id, iri, pref_label, obsolete, replaced_by) VALUES(?,?,?,?,?)",
            [(idx, iri, label, obsolete, replaced) for idx, (iri, label, obsolete, replaced) in enumerate(concepts, 1)],
        )
        id_by_iri = {iri: idx for idx, (iri, _, _, _) in enumerate(concepts, 1)}
        edge_rows = [(id_by_iri[c], id_by_iri[p], pred) for c, p, pred in edges]
        db.executemany("INSERT OR IGNORE INTO edge(child_id, parent_id, source_pred) VALUES(?,?,?)", edge_rows)
        if flat_direct_closure:
            db.execute("INSERT OR IGNORE INTO closure(ancestor_id, descendant_id) SELECT parent_id, child_id FROM edge")
        else:
            db.execute(
                """
                WITH RECURSIVE anc(a, d) AS (
                  SELECT parent_id, child_id FROM edge
                  UNION
                  SELECT e.parent_id, anc.d FROM edge e JOIN anc ON e.child_id = anc.a
                )
                INSERT OR IGNORE INTO closure(ancestor_id, descendant_id) SELECT a, d FROM anc
                """
            )
        db.execute("INSERT OR IGNORE INTO root(concept_id) SELECT id FROM concept WHERE id NOT IN (SELECT child_id FROM edge)")
        db.commit()
    return len(concepts), len(edge_rows)


def register_snapshot(
    catalog_db: sqlite3.Connection,
    acronym: str,
    version_id: str,
    rel_file_path: str,
    *,
    kind: str = "ontology",
    name: str | None = None,
    source_hash: str = "src-hash",
    submission_id: int = 1,
    released_at: str = "2026-01-01T00:00:00Z",
    class_count: int = 0,
    edge_count: int = 0,
    set_latest: bool = False,
    raw_file_path: str | None = None,
    raw_file_hash: str | None = None,
) -> None:
    iri = f"http://example.org/ontology/{acronym}"
    catalog_db.execute("INSERT OR IGNORE INTO ontology(iri, name) VALUES(?, ?)", (iri, name or acronym))
    catalog_db.execute(
        "INSERT OR IGNORE INTO ontology_source(acronym, iri, name, source_iri, default_format, raw_namespace, kind) "
        "VALUES(?, ?, ?, ?, 'OWL', ?, ?)",
        (acronym, iri, name or acronym, iri, f"http://example.org/{acronym}/", kind),
    )
    catalog_db.execute(
        "INSERT INTO snapshot(version_id, acronym, declared_version, released_at, ingested_at, format, "
        "hierarchy_status, class_count, edge_count, file_path, file_hash, license_tier, backend, submission_id, source_date) "
        "VALUES(?, ?, ?, ?, ?, 'OWL', 'complete', ?, ?, ?, ?, 'open', 'bioportal', ?, ?)",
        (
            version_id, acronym, version_id, released_at, released_at,
            class_count, edge_count, rel_file_path, source_hash, submission_id, released_at[:10],
        ),
    )
    if set_latest:
        catalog_db.execute(
            "INSERT OR REPLACE INTO version_tag(acronym, tag, version_id) VALUES(?, 'latest', ?)",
            (acronym, version_id),
        )
    catalog_db.execute(
        "INSERT INTO ingest_event(id, acronym, version_id, kind, status, backend, submission_id, "
        "declared_version, released_at, source_date, started_at, retrieved_at, completed_at, raw_file_path, raw_file_hash) "
        "VALUES(?, ?, ?, 'ingest', 'succeeded', 'bioportal', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"evt-{acronym}-{version_id}", acronym, version_id, submission_id,
            version_id, released_at, released_at[:10], released_at, released_at, released_at,
            raw_file_path, raw_file_hash or source_hash,
        ),
    )


def snapshot_tree_digests(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            result[p.relative_to(root).as_posix()] = file_digest(p)
    return result


def build_observations_db(
    obs_path: Path,
    usage_db_path: Path,
    answers_by_field_name: dict[str, list[tuple[int, str, int, str | None, str]]],
    *,
    override_scope: str | None = None,
) -> Path:
    """Create a scoped cedar_observations.py SQLite database bound to usage_db_path."""
    with closing(usage.open_index(usage_db_path)) as udb:
        corpus, info_raw, summary_raw = udb.execute("SELECT id, manifest, summary FROM corpus").fetchone()
        info = json.loads(info_raw)
        summary = json.loads(summary_raw)
        rows = udb.execute(
            "SELECT f.field, f.revision, f.pointer, f.name, f.fingerprint "
            "FROM field_occurrence f JOIN artifact_revision r USING(revision) "
            "WHERE r.kind='template' ORDER BY f.field"
        ).fetchall()

    with closing(sqlite3.connect(obs_path)) as odb:
        odb.executescript(obs.SCHEMA)
        obs_info = dict(inventory=summary["logicalDigest"], scope=override_scope or info["scope"])
        odb.execute(
            "INSERT INTO metadata VALUES(?, ?, ?, ?)",
            ("obs-synthetic-1", corpus, encoded(obs_info), encoded(dict(unresolvedJoins=0))),
        )
        field_id_by_name: dict[str, int] = {}
        for field_id, revision, pointer, name, fp in rows:
            odb.execute(
                "INSERT INTO coded_field VALUES(?, ?, ?, ?, ?)",
                (field_id, revision, pointer, "[]", fp),
            )
            field_id_by_name[name] = field_id

        seen_records: set[int] = set()
        for fname, entries in answers_by_field_name.items():
            fid = field_id_by_name[fname]
            for rec_id, ctx, ordinal, iri, status in entries:
                if rec_id not in seen_records:
                    odb.execute("INSERT INTO record VALUES(?, ?, ?, ?)", (rec_id, f"sha-{rec_id}", 1, "joined"))
                    seen_records.add(rec_id)
                odb.execute(
                    "INSERT INTO answer VALUES(?, ?, ?, ?, ?, ?)",
                    (rec_id, fid, ctx, ordinal, iri, status),
                )
        odb.commit()
    obs_path.chmod(0o600)
    return obs_path


class LargeBranchImpactEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.jar = find_shaded_jar()
        if cls.jar is None:
            raise unittest.SkipTest("Shaded cedar-terminology-server-application JAR not built")
        cls.scripts_dir = Path(__file__).resolve().parents[1] / "terminology"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _run_py(self, script_name: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-B", str(self.scripts_dir / script_name), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
        if check and proc.returncode != 0:
            self.fail(f"{script_name} failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def test_small_fixture_differential_parity_and_backward_compatibility(self) -> None:
        """Default replay vs --large-branches matches 100% across tricky graph/pin/action/valueSet cases."""
        store_dir = self.root / "store"
        store_dir.mkdir()
        catalog = store_dir / "catalog.sqlite"

        cl_ns = "http://purl.obolibrary.org/obo/"
        # CL v1: epithelial cell (CL_0000066) surviving root, descendant CL_0000082 (will be lost),
        # CL_MOVED (will move outside branch), CL_LABEL (label changes), CL_OBS (becomes obsolete + replaced_by),
        # CL_PATH (reparented within branch), diamond (CL_DIA via MID1 & MID2), cycle (CL_CYC_A <-> CL_CYC_B),
        # genus edge (CL_GENUS has both MID1 and equivalentClass:genus -> root), alt root (CL_ALT) sharing CL_SHARED_ALT,
        # CL_MASKED deleted by action, CL_MOVE_SRC added via move action.
        cl_v1_concepts = [
            (cl_ns + "CL_0000066", "epithelial cell", 0, None),
            (cl_ns + "CL_MID1", "mid branch 1", 0, None),
            (cl_ns + "CL_MID2", "mid branch 2", 0, None),
            (cl_ns + "CL_0000082", "epithelial cell of lung", 0, None),
            (cl_ns + "CL_MOVED", "migrating cell", 0, None),
            (cl_ns + "CL_LABEL", "old label", 0, None),
            (cl_ns + "CL_OBS", "active term", 0, None),
            (cl_ns + "CL_PATH", "path mover", 0, None),
            (cl_ns + "CL_DIA", "diamond cell", 0, None),
            (cl_ns + "CL_CYC_A", "cycle A", 0, None),
            (cl_ns + "CL_CYC_B", "cycle B", 0, None),
            (cl_ns + "CL_GENUS", "defined genus cell", 0, None),
            (cl_ns + "CL_ALT", "alternative root", 0, None),
            (cl_ns + "CL_SHARED_ALT", "shared alt child", 0, None),
            (cl_ns + "CL_MASKED", "masked child", 0, None),
            (cl_ns + "CL_OUTSIDE", "outside root", 0, None),
            (cl_ns + "CL_MOVE_TARGET", "moved in target", 0, None),
        ]
        cl_v1_edges = [
            (cl_ns + "CL_MID1", cl_ns + "CL_0000066", "rdfs:subClassOf"),
            (cl_ns + "CL_MID2", cl_ns + "CL_0000066", "rdfs:subClassOf"),
            (cl_ns + "CL_0000082", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_MOVED", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_LABEL", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_OBS", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_PATH", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_DIA", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_DIA", cl_ns + "CL_MID2", "rdfs:subClassOf"),
            (cl_ns + "CL_CYC_A", cl_ns + "CL_MID2", "rdfs:subClassOf"),
            (cl_ns + "CL_CYC_B", cl_ns + "CL_CYC_A", "rdfs:subClassOf"),
            (cl_ns + "CL_CYC_A", cl_ns + "CL_CYC_B", "rdfs:subClassOf"),
            (cl_ns + "CL_GENUS", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_GENUS", cl_ns + "CL_0000066", "equivalentClass:genus"),
            (cl_ns + "CL_SHARED_ALT", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_SHARED_ALT", cl_ns + "CL_ALT", "rdfs:subClassOf"),
            (cl_ns + "CL_MASKED", cl_ns + "CL_MID1", "rdfs:subClassOf"),
        ]
        # CL v2: CL_0000082 removed completely, CL_MOVED moved under CL_OUTSIDE, CL_LABEL renamed,
        # CL_OBS deprecated+replaced_by, CL_PATH moved from MID1 -> MID2, CL_SHARED_ALT loses edge under MID1
        # (retained via CL_ALT in union field!), CL_NEW added under MID2.
        cl_v2_concepts = [
            (cl_ns + "CL_0000066", "epithelial cell", 0, None),
            (cl_ns + "CL_MID1", "mid branch 1", 0, None),
            (cl_ns + "CL_MID2", "mid branch 2", 0, None),
            (cl_ns + "CL_MOVED", "migrating cell", 0, None),
            (cl_ns + "CL_LABEL", "new label", 0, None),
            (cl_ns + "CL_OBS", "obsolete term", 1, cl_ns + "CL_NEW"),
            (cl_ns + "CL_PATH", "path mover", 0, None),
            (cl_ns + "CL_DIA", "diamond cell", 0, None),
            (cl_ns + "CL_CYC_A", "cycle A", 0, None),
            (cl_ns + "CL_CYC_B", "cycle B", 0, None),
            (cl_ns + "CL_GENUS", "defined genus cell", 0, None),
            (cl_ns + "CL_ALT", "alternative root", 0, None),
            (cl_ns + "CL_SHARED_ALT", "shared alt child", 0, None),
            (cl_ns + "CL_MASKED", "masked child", 0, None),
            (cl_ns + "CL_OUTSIDE", "outside root", 0, None),
            (cl_ns + "CL_MOVE_TARGET", "moved in target", 0, None),
            (cl_ns + "CL_NEW", "newly added cell", 0, None),
        ]
        cl_v2_edges = [
            (cl_ns + "CL_MID1", cl_ns + "CL_0000066", "rdfs:subClassOf"),
            (cl_ns + "CL_MID2", cl_ns + "CL_0000066", "rdfs:subClassOf"),
            (cl_ns + "CL_MOVED", cl_ns + "CL_OUTSIDE", "rdfs:subClassOf"),
            (cl_ns + "CL_LABEL", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_OBS", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_PATH", cl_ns + "CL_MID2", "rdfs:subClassOf"),
            (cl_ns + "CL_DIA", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_DIA", cl_ns + "CL_MID2", "rdfs:subClassOf"),
            (cl_ns + "CL_CYC_A", cl_ns + "CL_MID2", "rdfs:subClassOf"),
            (cl_ns + "CL_CYC_B", cl_ns + "CL_CYC_A", "rdfs:subClassOf"),
            (cl_ns + "CL_CYC_A", cl_ns + "CL_CYC_B", "rdfs:subClassOf"),
            (cl_ns + "CL_GENUS", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_GENUS", cl_ns + "CL_0000066", "equivalentClass:genus"),
            (cl_ns + "CL_SHARED_ALT", cl_ns + "CL_ALT", "rdfs:subClassOf"),
            (cl_ns + "CL_MASKED", cl_ns + "CL_MID1", "rdfs:subClassOf"),
            (cl_ns + "CL_NEW", cl_ns + "CL_MID2", "rdfs:subClassOf"),
        ]

        vs_ns = "http://example.org/VS/"
        vs_v1_concepts = [(vs_ns + "SET", "Set", 0, None), (vs_ns + "A", "A", 0, None), (vs_ns + "B", "B", 0, None)]
        vs_v1_edges = [(vs_ns + "A", vs_ns + "SET", "skos:broader"), (vs_ns + "B", vs_ns + "SET", "skos:broader")]
        vs_v2_concepts = [(vs_ns + "SET", "Set", 0, None), (vs_ns + "A", "A", 0, None), (vs_ns + "C", "C", 0, None)]
        vs_v2_edges = [(vs_ns + "A", vs_ns + "SET", "skos:broader"), (vs_ns + "C", vs_ns + "SET", "skos:broader")]

        comp_ns = "http://example.org/COMP/"
        comp_concepts = [(comp_ns + "X", "Comp X", 0, None)]

        c1, e1 = write_snapshot(store_dir / "CL-v1.sqlite", cl_v1_concepts, cl_v1_edges)
        c2, e2 = write_snapshot(store_dir / "CL-v2.sqlite", cl_v2_concepts, cl_v2_edges)
        vc1, ve1 = write_snapshot(store_dir / "VS-v1.sqlite", vs_v1_concepts, vs_v1_edges, flat_direct_closure=True)
        vc2, ve2 = write_snapshot(store_dir / "VS-v2.sqlite", vs_v2_concepts, vs_v2_edges, flat_direct_closure=True)
        cc1, ce1 = write_snapshot(store_dir / "COMP-c1.sqlite", comp_concepts, [])

        with closing(sqlite3.connect(catalog)) as db:
            db.executescript(CATALOG_SCHEMA)
            register_snapshot(db, "CL", "v1", "CL-v1.sqlite", class_count=c1, edge_count=e1, set_latest=True)
            register_snapshot(db, "CL", "v2", "CL-v2.sqlite", class_count=c2, edge_count=e2, submission_id=2)
            register_snapshot(db, "VS", "v1", "VS-v1.sqlite", kind="value_set_collection", class_count=vc1, edge_count=ve1, set_latest=True)
            register_snapshot(db, "VS", "v2", "VS-v2.sqlite", kind="value_set_collection", class_count=vc2, edge_count=ve2, submission_id=2)
            register_snapshot(db, "COMP", "c1", "COMP-c1.sqlite", class_count=cc1, edge_count=ce1, set_latest=True)
            db.commit()

        # Synthetic template corpus covering every required constraint shape.
        drafts = self.root / "drafts"
        drafts.mkdir()
        template = {
            "@id": "http://example.org/templates/parity",
            "properties": {
                "epithelial_branch": {
                    "schema:name": "epithelial_branch",
                    "_valueConstraints": {
                        "branches": [{"acronym": "CL", "uri": cl_ns + "CL_0000066"}],
                        "defaultValue": {"termUri": cl_ns + "CL_0000082"},
                    },
                },
                "union_and_actions": {
                    "schema:name": "union_and_actions",
                    "_valueConstraints": {
                        "branches": [
                            {"acronym": "CL", "uri": cl_ns + "CL_0000066"},
                            {"acronym": "CL", "uri": cl_ns + "CL_ALT"},
                        ],
                        "classes": [{"source": "http://example.org/ontologies/COMP", "uri": comp_ns + "X", "version": "c1"}],
                        "actions": [
                            {"termUri": cl_ns + "CL_MASKED", "action": "delete", "source": "CL"},
                            {"termUri": cl_ns + "CL_MOVE_TARGET", "action": "move", "source": "CL", "to": 0},
                        ],
                    },
                },
                "depth_one_branch": {
                    "schema:name": "depth_one_branch",
                    "_valueConstraints": {
                        "branches": [{"acronym": "CL", "uri": cl_ns + "CL_0000066", "maxDepth": 1}],
                    },
                },
                "pinned_string": {
                    "schema:name": "pinned_string",
                    "_valueConstraints": {
                        "branches": [{"acronym": "CL", "uri": cl_ns + "CL_0000066", "version": "v1"}],
                    },
                },
                "pinned_object": {
                    "schema:name": "pinned_object",
                    "_valueConstraints": {
                        "branches": [{"acronym": "CL", "uri": cl_ns + "CL_0000066", "version": {"id": "v1"}}],
                    },
                },
                "small_whole_ontology": {
                    "schema:name": "small_whole_ontology",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "CL"}],
                    },
                },
                "value_set_field": {
                    "schema:name": "value_set_field",
                    "_valueConstraints": {
                        "branches": [{"acronym": "CL", "uri": cl_ns + "CL_MID2"}],
                        "valueSets": [{"vsCollection": "http://example.org/collections/VS", "uri": vs_ns + "SET"}],
                    },
                },
                "missing_companion": {
                    "schema:name": "missing_companion",
                    "_valueConstraints": {
                        "branches": [
                            {"acronym": "CL", "uri": cl_ns + "CL_0000066"},
                            {"acronym": "NO_SUCH", "uri": "http://example.org/NO_SUCH/root"},
                        ],
                    },
                },
                "malformed_def": {
                    "schema:name": "malformed_def",
                    "_valueConstraints": {
                        "branches": [{"acronym": "CL", "uri": cl_ns + "CL_0000066"}, {"acronym": "CL"}],
                    },
                },
            },
        }
        (drafts / "t1.json").write_text(json.dumps(template), encoding="utf-8")
        usage_out = self.root / "usage"
        usage.build(usage_out, "synthetic-parity", folder=drafts)
        usage_db = usage_out / "active.sqlite"

        store_before = snapshot_tree_digests(store_dir)
        usage_before = file_digest(usage_db)

        for policy in ("DESCENDANTS", "INCLUSIVE"):
            for upgrade_pins in (False, True):
                out_default = self.root / f"out_default_{policy}_{upgrade_pins}"
                out_large = self.root / f"out_large_{policy}_{upgrade_pins}"
                out_comp = self.root / f"out_comp_{policy}_{upgrade_pins}"

                common_args = [
                    "--database", str(usage_db),
                    "--catalog", str(catalog),
                    "--jar", str(self.jar),
                    "--acronym", "CL",
                    "--baseline", "v1",
                    "--candidate", "v2",
                    "--policy", policy,
                    "--fixed", "VS", "v1",
                    "--fixed", "COMP", "c1",
                ]
                if upgrade_pins:
                    common_args.append("--upgrade-baseline-pins")

                res_default = json.loads(
                    self._run_py("cedar_research_replay.py", *common_args, "--output", str(out_default)).stdout
                )
                res_large = json.loads(
                    self._run_py(
                        "cedar_research_replay.py", *common_args, "--output", str(out_large),
                        "--large-branches", "--java-max-heap", "256m",
                    ).stdout
                )
                res_comp = json.loads(
                    self._run_py(
                        "cedar_research_replay.py", *common_args, "--output", str(out_comp),
                        "--large-branches", "--companion-evidence", "--java-max-heap", "256m",
                    ).stdout
                )

                # Core summary counts and classifications must match exactly.
                for key in (
                    "definitions", "fields", "byChange", "simulatedPinFields",
                    "distinctArtifacts", "artifactsByChange", "defaults",
                    "distinctChangedTerms", "complete",
                ):
                    self.assertEqual(res_default[key], res_large[key], f"Mismatch on {key} ({policy}, upgrade={upgrade_pins})")
                    self.assertEqual(res_default[key], res_comp[key], f"Mismatch on {key} companion ({policy}, upgrade={upgrade_pins})")

                # Default vs --large-branches (without companion) must produce 100% identical fields.jsonl and evaluations.jsonl!
                def_dir = out_default / res_default["run"]
                lrg_dir = out_large / res_large["run"]
                cmp_dir = out_comp / res_comp["run"]

                def_fields = [json.loads(line) for line in (def_dir / "fields.jsonl").read_text().splitlines()]
                lrg_fields = [json.loads(line) for line in (lrg_dir / "fields.jsonl").read_text().splitlines()]
                self.assertEqual(def_fields, lrg_fields)

                def_evals = {r["fingerprint"]: r for r in (json.loads(l) for l in (def_dir / "evaluations.jsonl").read_text().splitlines())}
                lrg_evals = {r["fingerprint"]: r for r in (json.loads(l) for l in (lrg_dir / "evaluations.jsonl").read_text().splitlines())}
                self.assertEqual(def_evals, lrg_evals, f"Evaluations diverged for {policy}, upgrade={upgrade_pins}")

                # Check epithelial cell default check explicitly.
                epi_row = next(r for r in def_fields if r["name"] == "epithelial_branch")
                self.assertEqual("membership", epi_row["change"])
                self.assertEqual("included -> excluded", epi_row["default"])
                if not upgrade_pins:
                    self.assertEqual("pinned", next(r for r in def_fields if r["name"] == "pinned_string")["change"])
                    self.assertEqual("pinned", next(r for r in def_fields if r["name"] == "pinned_object")["change"])
                else:
                    self.assertEqual("membership", next(r for r in def_fields if r["name"] == "pinned_string")["change"])
                    self.assertEqual("membership", next(r for r in def_fields if r["name"] == "pinned_object")["change"])
                self.assertEqual("unresolved", next(r for r in def_fields if r["name"] == "missing_companion")["change"])
                self.assertEqual("unresolved", next(r for r in def_fields if r["name"] == "malformed_def")["change"])

                # Unmodified cedar_research_index.py + cedar_research_inspect.py must work on companion run.
                if policy == "DESCENDANTS" and not upgrade_pins:
                    idx_path = self.root / "parity_index.sqlite"
                    research_index.build(cmp_dir, idx_path)
                    fields_page = research_index.inspect(idx_path, change="membership")
                    self.assertGreaterEqual(fields_page["total"], 3)
                    epi_members = research_index.inspect(idx_path, field=epi_row["field"], side="before")
                    self.assertIn(cl_ns + "CL_0000082", epi_members["members"])
                    inspected = research_inspect.inspect(cmp_dir, field=epi_row["field"])
                    self.assertEqual(3, inspected["changes"]["removed"])

                    # Companion CLI verify + summary + changes + explain
                    v_out = json.loads(
                        self._run_py(
                            "cedar_large_branch_impact.py", "verify",
                            "--jar", str(self.jar),
                            "--run-dir", str(cmp_dir),
                            "--field", str(epi_row["field"]),
                            "--catalog", str(catalog),
                            "--verify-jsonl",
                        ).stdout
                    )
                    self.assertTrue(v_out["valid"])
                    self.assertTrue(v_out["sourceInputsChecked"])

                    s_out = json.loads(
                        self._run_py(
                            "cedar_large_branch_impact.py", "summary",
                            "--jar", str(self.jar),
                            "--run-dir", str(cmp_dir),
                            "--field", str(epi_row["field"]),
                        ).stdout
                    )
                    self.assertTrue(s_out["defaultCheck"]["defaultLostUnderSurvivingRoot"])
                    self.assertEqual(1, s_out["changeBreakdown"]["removedLostFromVocabulary"])
                    self.assertEqual(2, s_out["changeBreakdown"]["removedPresentOutsideBranch"])

                    union_row = next(r for r in def_fields if r["name"] == "union_and_actions")
                    u_out = json.loads(
                        self._run_py(
                            "cedar_large_branch_impact.py", "summary",
                            "--jar", str(self.jar),
                            "--run-dir", str(cmp_dir),
                            "--field", str(union_row["field"]),
                        ).stdout
                    )
                    self.assertEqual(1, u_out["changeBreakdown"]["sharedRetainedAlternativeSource"])

                    ex_moved = json.loads(
                        self._run_py(
                            "cedar_large_branch_impact.py", "explain",
                            "--jar", str(self.jar),
                            "--run-dir", str(cmp_dir),
                            "--field", str(epi_row["field"]),
                            "--iri", cl_ns + "CL_MOVED",
                        ).stdout
                    )
                    self.assertEqual("removed", ex_moved["membership"])
                    self.assertEqual("present_outside_branch", ex_moved["changeAnalysis"]["cause"])
                    self.assertTrue(ex_moved["changeAnalysis"]["afterVocabularyPresence"])

                    ex_unknown = json.loads(
                        self._run_py(
                            "cedar_large_branch_impact.py", "explain",
                            "--jar", str(self.jar),
                            "--run-dir", str(cmp_dir),
                            "--field", str(epi_row["field"]),
                            "--iri", cl_ns + "NEVER_SEEN",
                        ).stdout
                    )
                    self.assertEqual("excluded", ex_unknown["membership"])
                    self.assertEqual("excluded", ex_unknown["before"]["decision"])
                    self.assertEqual("excluded", ex_unknown["after"]["decision"])
                    self.assertEqual("unknown", ex_unknown["changeAnalysis"]["vocabularyPresence"])

        # All original inputs must remain byte-for-byte unchanged with zero sidecars (-wal/-shm).
        self.assertEqual(store_before, snapshot_tree_digests(store_dir))
        self.assertEqual(usage_before, file_digest(usage_db))

    def _build_large_staged_fixture(self, n_leaves: int = 26_000) -> dict[str, Path | str]:
        """Build a synthetic baseline catalog + isolated staged refresh directory with >25,000 members."""
        store_dir = self.root / "large_store"
        store_dir.mkdir()
        catalog = store_dir / "catalog.sqlite"
        refresh_dir = store_dir / "catalog.sqlite.refresh"
        work_cand = refresh_dir / "candidates" / "work"
        work_cand.mkdir(parents=True)

        ex_ns = "http://example.org/EX/"
        vs_ns = "http://example.org/VS/"
        groups = 26
        per_group = n_leaves // groups  # 1,000 leaves per mid-group => 26,000 leaves + 26 mids = 26,026 descendants

        # EX v1: root -> 26 mids -> 26,000 leaves + outside_root + outside_term
        v1_concepts: list[tuple[str, str | None, int, str | None]] = [
            (ex_ns + "root", "Root", 0, None),
            (ex_ns + "outside_root", "Outside Root", 0, None),
            (ex_ns + "outside_term", "Outside Term", 0, None),
        ]
        v1_edges: list[tuple[str, str, str]] = [
            (ex_ns + "outside_term", ex_ns + "outside_root", "rdfs:subClassOf"),
        ]
        for g in range(groups):
            mid = f"{ex_ns}mid_{g:02d}"
            v1_concepts.append((mid, f"Mid {g:02d}", 0, None))
            v1_edges.append((mid, ex_ns + "root", "rdfs:subClassOf"))
            for i in range(per_group):
                leaf = f"{ex_ns}leaf_{g:02d}_{i:04d}"
                v1_concepts.append((leaf, f"Leaf {g:02d} {i:04d}", 0, None))
                v1_edges.append((leaf, mid, "rdfs:subClassOf"))

        # EX v2:
        # - leaf_00_0000 removed completely (lost_from_vocabulary) -> also used as field defaultValue!
        # - leaf_00_0001 moved under outside_root (present_outside_branch)
        # - leaf_00_0002 label changed
        # - leaf_00_0003 reparented from mid_00 to mid_01 (pathsChanged)
        # - leaf_new added under mid_25 (new_in_vocabulary)
        v2_concepts: list[tuple[str, str | None, int, str | None]] = [
            (ex_ns + "root", "Root", 0, None),
            (ex_ns + "outside_root", "Outside Root", 0, None),
            (ex_ns + "outside_term", "Outside Term", 0, None),
            (ex_ns + "leaf_new", "Leaf New", 0, None),
        ]
        v2_edges: list[tuple[str, str, str]] = [
            (ex_ns + "outside_term", ex_ns + "outside_root", "rdfs:subClassOf"),
            (ex_ns + "leaf_new", f"{ex_ns}mid_{groups - 1:02d}", "rdfs:subClassOf"),
        ]
        for g in range(groups):
            mid = f"{ex_ns}mid_{g:02d}"
            v2_concepts.append((mid, f"Mid {g:02d}", 0, None))
            v2_edges.append((mid, ex_ns + "root", "rdfs:subClassOf"))
            for i in range(per_group):
                if g == 0 and i == 0:
                    continue  # lost from vocabulary
                leaf = f"{ex_ns}leaf_{g:02d}_{i:04d}"
                label = "Leaf 00 0002 Renamed" if (g == 0 and i == 2) else f"Leaf {g:02d} {i:04d}"
                v2_concepts.append((leaf, label, 0, None))
                if g == 0 and i == 1:
                    v2_edges.append((leaf, ex_ns + "outside_root", "rdfs:subClassOf"))
                elif g == 0 and i == 3:
                    v2_edges.append((leaf, f"{ex_ns}mid_01", "rdfs:subClassOf"))
                else:
                    v2_edges.append((leaf, mid, "rdfs:subClassOf"))

        # Ultra-wide direct-child value set VS: 26,000 direct children
        vs_v1_concepts = [(vs_ns + "set", "Wide Value Set", 0, None)] + [
            (f"{vs_ns}item_{i:05d}", f"Item {i:05d}", 0, None) for i in range(n_leaves)
        ]
        vs_v1_edges = [(f"{vs_ns}item_{i:05d}", vs_ns + "set", "skos:broader") for i in range(n_leaves)]
        vs_v2_concepts = (
            [(vs_ns + "set", "Wide Value Set", 0, None)]
            + [(f"{vs_ns}item_{i:05d}", f"Item {i:05d}", 0, None) for i in range(1, n_leaves)]
            + [(vs_ns + "item_added", "Added Item", 0, None)]
        )
        vs_v2_edges = (
            [(f"{vs_ns}item_{i:05d}", vs_ns + "set", "skos:broader") for i in range(1, n_leaves)]
            + [(vs_ns + "item_added", vs_ns + "set", "skos:broader")]
        )

        c1, e1 = write_snapshot(store_dir / "EX-v1.sqlite", v1_concepts, v1_edges)
        vc1, ve1 = write_snapshot(store_dir / "VS-v1.sqlite", vs_v1_concepts, vs_v1_edges, flat_direct_closure=True)
        vc2, ve2 = write_snapshot(store_dir / "VS-v2.sqlite", vs_v2_concepts, vs_v2_edges, flat_direct_closure=True)

        with closing(sqlite3.connect(catalog)) as db:
            db.executescript(CATALOG_SCHEMA)
            register_snapshot(
                db, "EX", "v1", "EX-v1.sqlite",
                source_hash="ex-raw-v1", submission_id=10,
                class_count=c1, edge_count=e1, set_latest=True, raw_file_hash="ex-raw-v1",
            )
            register_snapshot(
                db, "VS", "v1", "VS-v1.sqlite", kind="value_set_collection",
                source_hash="vs-raw-v1", submission_id=1,
                class_count=vc1, edge_count=ve1, set_latest=True,
            )
            register_snapshot(
                db, "VS", "v2", "VS-v2.sqlite", kind="value_set_collection",
                source_hash="vs-raw-v2", submission_id=2,
                class_count=vc2, edge_count=ve2, set_latest=False,
            )
            db.commit()

        # Isolated staged refresh candidate for EX@v2 (never activated in live catalog)
        c2, e2 = write_snapshot(work_cand / "EX-v2.sqlite", v2_concepts, v2_edges)
        (work_cand / "raw.owl").write_bytes(b"synthetic-ex-v2-archive")
        raw_v2_hash = file_digest(work_cand / "raw.owl")
        with closing(sqlite3.connect(work_cand / "catalog.sqlite")) as sdb:
            sdb.executescript(CATALOG_SCHEMA)
            register_snapshot(
                sdb, "EX", "v2", "EX-v2.sqlite",
                source_hash=raw_v2_hash, submission_id=11,
                class_count=c2, edge_count=e2, set_latest=True,
                raw_file_path="raw.owl", raw_file_hash=raw_v2_hash,
            )
            sdb.commit()

        fp = digest(
            "\n".join(
                [
                    "EX", "v1",
                    file_digest(work_cand / "catalog.sqlite"),
                    file_digest(work_cand / "EX-v2.sqlite"),
                    raw_v2_hash,
                ]
            ).encode()
        )
        staged_cand_dir = work_cand.rename(work_cand.with_name(fp))
        entry = dict(
            source=dict(acronym="EX", version="v1", provider="bioportal", rawHash="ex-raw-v1", submission=10, format="OWL"),
            result=dict(status="Review", candidate="v2", upstream="11", approval=None),
        )
        with closing(sqlite3.connect(refresh_dir / "state.sqlite")) as rdb:
            rdb.execute("CREATE TABLE checks(acronym PRIMARY KEY, entry)")
            rdb.execute("INSERT INTO checks VALUES('EX', ?)", (json.dumps(entry),))
            rdb.commit()

        # Usage corpus containing: large branch (>25k), large direct-child value set (>25k), unsupported whole ontology (>25k)
        drafts = self.root / "large_drafts"
        drafts.mkdir()
        tpl = {
            "@id": "http://example.org/templates/large",
            "properties": {
                "large_branch": {
                    "schema:name": "large_branch",
                    "_valueConstraints": {
                        "branches": [{"acronym": "EX", "uri": ex_ns + "root"}],
                        "defaultValue": {"termUri": ex_ns + "leaf_00_0000"},
                    },
                },
                "large_whole_ontology": {
                    "schema:name": "large_whole_ontology",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "EX"}],
                    },
                },
                "large_value_set": {
                    "schema:name": "large_value_set",
                    "_valueConstraints": {
                        "valueSets": [{"vsCollection": "http://example.org/collections/VS", "uri": vs_ns + "set"}],
                    },
                },
            },
        }
        (drafts / "large.json").write_text(json.dumps(tpl), encoding="utf-8")
        usage_out = self.root / "large_usage"
        usage.build(usage_out, "synthetic-large", folder=drafts)
        usage_db = usage_out / "active.sqlite"

        # Scoped synthetic observation SQLite DB with repeated answers, moved-outside, outsideBoth, absentFromBothSources, uncoded
        obs_db = build_observations_db(
            self.root / "large_obs.sqlite",
            usage_db,
            {
                "large_branch": [
                    # Record 1 repeats the lost term twice + one retained term => 1 distinct losing record, 2 lost occurrences
                    (1, "[]", 0, ex_ns + "leaf_00_0000", "coded"),
                    (1, "[]", 1, ex_ns + "leaf_00_0000", "coded"),
                    (1, "[]", 2, ex_ns + "leaf_00_0005", "coded"),
                    # Record 2 uses term moved outside branch (lost)
                    (2, "[]", 0, ex_ns + "leaf_00_0001", "coded"),
                    # Record 3 uses term in ontology outside both expansions => outsideBoth
                    (3, "[]", 0, ex_ns + "outside_term", "coded"),
                    # Record 4 uses IRI absent from both snapshots => absentFromBothSources
                    (4, "[]", 0, ex_ns + "never_existed_anywhere", "coded"),
                    # Record 5 has uncoded answer
                    (5, "[]", 0, None, "uncoded"),
                ],
                "large_whole_ontology": [
                    (6, "[]", 0, ex_ns + "leaf_00_0005", "coded"),
                ],
            },
        )

        return dict(
            store_dir=store_dir,
            catalog=catalog,
            staged_cand_dir=staged_cand_dir,
            usage_db=usage_db,
            obs_db=obs_db,
            fingerprint=fp,
            ex_ns=ex_ns,
            vs_ns=vs_ns,
        )

    def test_large_branch_and_value_set_staged_candidate_and_bounded_heap(self) -> None:
        """Handles >25,000 branch & value-set releases under -Xmx256m with staged candidate, observations & check."""
        fx = self._build_large_staged_fixture(26_000)
        store_dir = Path(fx["store_dir"])
        catalog = Path(fx["catalog"])
        staged_cand_dir = Path(fx["staged_cand_dir"])
        usage_db = Path(fx["usage_db"])
        obs_db = Path(fx["obs_db"])
        ex_ns = str(fx["ex_ns"])

        store_before = snapshot_tree_digests(store_dir)
        usage_before = file_digest(usage_db)
        obs_before = file_digest(obs_db)

        # 1. Default replay (no --large-branches) hits 25,000 ceiling on both large branch and large value set.
        overlay_cat = self.root / "default_overlay.sqlite"
        large_impact.staged_overlay(catalog, staged_cand_dir, "EX", "v1", "v2", overlay_cat)
        out_def_ex = self.root / "out_def_ex"
        res_def_ex = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(overlay_cat),
                "--jar", str(self.jar),
                "--output", str(out_def_ex),
                "--acronym", "EX", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
            ).stdout
        )
        self.assertEqual({"unresolved": 2}, res_def_ex["byChange"])
        self.assertFalse(res_def_ex["complete"])

        out_def_vs = self.root / "out_def_vs"
        res_def_vs = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(out_def_vs),
                "--acronym", "VS", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
            ).stdout
        )
        self.assertEqual({"unresolved": 1}, res_def_vs["byChange"])

        # 2. Opt-in --large-branches --companion-evidence --staged-candidate --observations under -Xmx256m (EX branch).
        out_lrg_ex = self.root / "out_lrg_ex"
        replay_cmd = [
            "cedar_research_replay.py",
            "--database", str(usage_db),
            "--catalog", str(catalog),
            "--jar", str(self.jar),
            "--output", str(out_lrg_ex),
            "--acronym", "EX", "--baseline", "v1", "--candidate", "v2",
            "--policy", "DESCENDANTS",
            "--large-branches", "--companion-evidence",
            "--staged-candidate", str(staged_cand_dir),
            "--observations", str(obs_db),
            "--java-max-heap", "256m",
        ]
        res_lrg_ex = json.loads(self._run_py(*replay_cmd).stdout)
        # Branch resolved completely (membership), whole ontology (>25k) explicitly unresolved!
        self.assertEqual({"membership": 1, "unresolved": 1}, res_lrg_ex["byChange"])
        self.assertEqual({"added": 1, "removed": 2}, res_lrg_ex["distinctChangedTerms"])
        self.assertEqual({"included -> excluded": 1, "none": 1}, res_lrg_ex["defaults"])
        self.assertEqual({"inline": 2}, res_lrg_ex["inlineModes"])

        # Verify exact observation counts (distinct records vs repeated occurrences, outsideBoth vs absentFromBothSources)
        # Because large_whole_ontology (>25,000) is unresolved and has an observed record (rec 6),
        # confirmedLosingRecords is 2 while total distinctLosingRecords is honestly null (partial).
        obs_sum = res_lrg_ex["observations"]
        self.assertEqual("unresolved", obs_sum["status"])
        self.assertTrue(obs_sum["vocabularyPresenceChecked"])
        self.assertIsNone(obs_sum["distinctLosingRecords"])
        self.assertEqual(2, obs_sum["confirmedLosingRecords"])
        self.assertEqual(3, obs_sum["occurrenceCounts"]["lost"])  # rec 1 (2x) + rec 2 (1x)
        self.assertEqual(1, obs_sum["occurrenceCounts"]["retained"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["outsideBoth"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["absentFromBothSources"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["uncoded"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["unresolved"])  # rec 6 on unresolved whole ontology

        # Idempotent retry must return the exact same run ID and pass consistency check!
        res_lrg_ex_retry = json.loads(self._run_py(*replay_cmd).stdout)
        self.assertEqual(res_lrg_ex["run"], res_lrg_ex_retry["run"])

        # Unmodified cedar_research_index.py must index the 26,026-member run cleanly!
        run_dir = out_lrg_ex / res_lrg_ex["run"]
        idx_db = self.root / "large_run_index.sqlite"
        research_index.build(run_dir, idx_db)
        rows = [json.loads(l) for l in (run_dir / "fields.jsonl").read_text().splitlines()]
        branch_row = next(r for r in rows if r["name"] == "large_branch")
        whole_row = next(r for r in rows if r["name"] == "large_whole_ontology")
        self.assertEqual("membership", branch_row["change"])
        self.assertEqual("unresolved", whole_row["change"])
        self.assertEqual(26_026, branch_row["counts"]["before"])
        self.assertEqual(26_025, branch_row["counts"]["after"])
        self.assertEqual(1, branch_row["counts"]["added"])
        self.assertEqual(2, branch_row["counts"]["removed"])
        self.assertEqual(1, branch_row["counts"]["labelsChanged"])
        self.assertEqual(1, branch_row["counts"]["pathsChanged"])

        page = research_index.inspect(idx_db, field=branch_row["field"], side="before", limit=10)
        self.assertEqual(26_026, page["total"])
        self.assertEqual(10, len(page["members"]))

        # Companion CLI verify + summary + changes + explain
        verify_out = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "verify",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(branch_row["field"]),
                "--verify-jsonl",
            ).stdout
        )
        self.assertTrue(verify_out["valid"])

        changes_removed = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "changes",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(branch_row["field"]),
                "--category", "removed",
                "--limit", "10",
            ).stdout
        )
        self.assertEqual(2, changes_removed["total"])
        by_iri = {item["iri"]: item for item in changes_removed["items"]}
        self.assertEqual("lost_from_vocabulary", by_iri[ex_ns + "leaf_00_0000"]["cause"])
        self.assertEqual("present_outside_branch", by_iri[ex_ns + "leaf_00_0001"]["cause"])

        # 3. Ultra-wide 26,000 direct-child value set via --large-branches --companion-evidence
        out_lrg_vs = self.root / "out_lrg_vs"
        res_lrg_vs = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(out_lrg_vs),
                "--acronym", "VS", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                "--large-branches", "--companion-evidence",
                "--java-max-heap", "256m",
            ).stdout
        )
        self.assertEqual({"membership": 1}, res_lrg_vs["byChange"])
        self.assertEqual({"added": 1, "removed": 1}, res_lrg_vs["distinctChangedTerms"])
        self.assertTrue(res_lrg_vs["complete"])
        vs_run_dir = out_lrg_vs / res_lrg_vs["run"]
        vs_row = json.loads((vs_run_dir / "fields.jsonl").read_text().strip())
        self.assertEqual(26_000, vs_row["counts"]["before"])
        self.assertEqual(26_000, vs_row["counts"]["after"])
        self.assertEqual(25_999, vs_row["counts"]["shared"])

        # 4. End-to-end cedar_staged_impact.py analyze --large-branches --companion-evidence + check
        staged_out = self.root / "staged_out"
        staged_res = json.loads(
            self._run_py(
                "cedar_staged_impact.py", "analyze",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(staged_out),
                "--acronym", "EX",
                "--policy", "DESCENDANTS",
                "--observations", str(obs_db),
                "--large-branches", "--companion-evidence",
                "--java-max-heap", "256m",
            ).stdout
        )
        receipt_path = staged_out / f"{staged_res['receipt']}.json"
        self.assertTrue(receipt_path.is_file())
        self.assertEqual(2, staged_res["observations"]["confirmedLosingRecords"])
        self.assertIsNone(staged_res["observations"]["distinctLosingRecords"])
        self.assertIn("attachment", staged_res["observations"])

        # Verify receipt & companion digests pass cedar_staged_impact.py check
        checked = json.loads(
            self._run_py(
                "cedar_staged_impact.py", "check",
                "--catalog", str(catalog),
                "--receipt", str(receipt_path),
            ).stdout
        )
        self.assertEqual(staged_res["run"], checked["run"])

        # Tampering with a companion artifact must fail cedar_staged_impact.py check!
        staged_run = staged_out / "runs" / staged_res["run"]
        ev_added = next((staged_run / "evidence").glob("*/added.jsonl"))
        ev_added.write_text('"tampered"\n', encoding="utf-8")
        tamper_proc = self._run_py(
            "cedar_staged_impact.py", "check",
            "--catalog", str(catalog),
            "--receipt", str(receipt_path),
            check=False,
        )
        self.assertNotEqual(0, tamper_proc.returncode)
        self.assertIn("digest mismatch", tamper_proc.stderr.lower())

        # All original inputs (live catalog, snapshots, staged candidate, refresh state, usage DB, obs DB) untouched!
        self.assertEqual(store_before, snapshot_tree_digests(store_dir))
        self.assertEqual(usage_before, file_digest(usage_db))
        self.assertEqual(obs_before, file_digest(obs_db))

    def test_tier3_companion_stub_and_limit_exceeded_modes(self) -> None:
        """Above --inline-member-limit: companion stub preserves honesty; without companion reports limit_exceeded."""
        fx = self._build_large_staged_fixture(5_200)
        catalog = Path(fx["catalog"])
        staged_cand_dir = Path(fx["staged_cand_dir"])
        usage_db = Path(fx["usage_db"])
        obs_db = Path(fx["obs_db"])

        # A. With --companion-evidence and --inline-member-limit 2000 -> Tier 3 companion stub mode
        out_stub = self.root / "out_stub"
        res_stub = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(out_stub),
                "--acronym", "EX", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                "--large-branches", "--companion-evidence",
                "--staged-candidate", str(staged_cand_dir),
                "--observations", str(obs_db),
                "--inline-member-limit", "2000",
                "--java-max-heap", "256m",
            ).stdout
        )
        # In this fixture 6,000 + 26 = 6,026 < 25,000, so both large_branch (6,026) and large_whole_ontology (6,029)
        # succeed cleanly in companion stub mode!
        self.assertEqual({"companion": 2}, res_stub["inlineModes"])
        self.assertEqual({"membership": 2}, res_stub["byChange"])
        self.assertTrue(res_stub["complete"])

        stub_run = out_stub / res_stub["run"]
        # evaluations.jsonl stays tiny (< 50 KB) even though 6,026+ members were compared!
        self.assertLess((stub_run / "evaluations.jsonl").stat().st_size, 50_000)

        # Unmodified cedar_research_index.py indexes stub cleanly without fabricating 0 counts
        stub_idx = self.root / "stub_idx.sqlite"
        research_index.build(stub_run, stub_idx)
        rows = [json.loads(l) for l in (stub_run / "fields.jsonl").read_text().splitlines()]
        branch_row = next(r for r in rows if r["name"] == "large_branch")
        members_view = research_index.inspect(stub_idx, field=branch_row["field"], side="before")
        self.assertEqual("partial", members_view["status"])
        self.assertIsNone(members_view["changes"]["added"])
        self.assertIn("companionEvidence", members_view)
        self.assertEqual(5_226, members_view["companionEvidence"]["memberCount"])

        # Unmodified cedar_observations.py MUST NOT fabricate 0 losses on partial inline stub!
        legacy_obs_out = self.root / "legacy_obs_out"
        legacy_impact = obs.impact(obs_db, stub_run, legacy_obs_out)
        self.assertEqual(0, legacy_impact["recordsLosingChoices"])
        self.assertGreater(legacy_impact["values"].get("unresolved", 0), 0)
        self.assertEqual(0, legacy_impact["values"].get("outsideBoth", 0))

        # Meanwhile large-branch observations_impact.json reports exact counts!
        self.assertEqual(2, res_stub["observations"]["distinctLosingRecords"])
        self.assertEqual(1, res_stub["observations"]["occurrenceCounts"]["outsideBoth"])
        self.assertEqual(1, res_stub["observations"]["occurrenceCounts"]["absentFromBothSources"])

        # B. Without --companion-evidence and --inline-member-limit 2000 -> explicit limit_exceeded (unresolved)
        out_nolim = self.root / "out_limit_exceeded"
        res_nolim = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(out_nolim),
                "--acronym", "EX", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                "--large-branches",
                "--staged-candidate", str(staged_cand_dir),
                "--inline-member-limit", "2000",
                "--java-max-heap", "256m",
            ).stdout
        )
        self.assertEqual({"limit_exceeded": 2}, res_nolim["inlineModes"])
        self.assertEqual({"unresolved": 2}, res_nolim["byChange"])
        self.assertFalse(res_nolim["complete"])
        nolim_run = out_nolim / res_nolim["run"]
        self.assertFalse((nolim_run / "evidence").exists())
        eval_lines = [json.loads(l) for l in (nolim_run / "evaluations.jsonl").read_text().splitlines()]
        for ev in eval_lines:
            self.assertEqual("unavailable", ev["before"]["status"])
            self.assertEqual("unavailable", ev["difference"]["status"])
            self.assertNotIn("companionEvidence", ev["before"])

    def test_negative_security_validation_and_failure_cleanup(self) -> None:
        """Rejects bad flags, cross-scope observations, non-private output dirs, and unverified presence claims."""
        fx = self._build_large_staged_fixture(260)
        catalog = Path(fx["catalog"])
        staged_cand_dir = Path(fx["staged_cand_dir"])
        usage_db = Path(fx["usage_db"])
        ex_ns = str(fx["ex_ns"])

        # 1. Large-branch-only flags refused without --large-branches
        for extra in (
            ["--companion-evidence"],
            ["--staged-candidate", str(staged_cand_dir)],
            ["--java-max-heap", "256m"],
            ["--max-members", "1000"],
        ):
            proc = self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(self.root / "bad_flag_out"),
                "--acronym", "EX", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                *extra,
                check=False,
            )
            self.assertNotEqual(0, proc.returncode)

        # 2. Invalid --java-max-heap rejected cleanly
        for bad_heap in ("0m", "256m -XX:Evil", "abc"):
            with self.assertRaises(ValueError):
                large_impact.validate_heap(bad_heap)

        # 3. Non-owner-only output directory rejected cleanly
        world_dir = self.root / "world_out"
        world_dir.mkdir(mode=0o755)
        world_dir.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            replay.run(
                usage_db, catalog, self.jar, world_dir, "EX", "v1", "v2", "DESCENDANTS", "template", [],
                large_branches=True, staged_candidate=staged_cand_dir,
            )

        # 4. Cross-scope observation SQLite DB rejected cleanly without leaving published output or temp dirs
        wrong_scope_obs = build_observations_db(
            self.root / "wrong_scope_obs.sqlite",
            usage_db,
            {"large_branch": [(1, "[]", 0, ex_ns + "leaf_00_0000", "coded")]},
            override_scope="other-scope",
        )
        scope_out = self.root / "scope_out"
        with self.assertRaisesRegex(ValueError, "another corpus or scope"):
            replay.run(
                usage_db, catalog, self.jar, scope_out, "EX", "v1", "v2", "DESCENDANTS", "template", [],
                large_branches=True, companion_evidence=True, staged_candidate=staged_cand_dir,
                observations=wrong_scope_obs,
            )
        self.assertEqual([], list(scope_out.iterdir()))

        # 5. Batch observation scoring WITHOUT catalog explicitly reports outsideExpansionVocabularyPresenceUnknown
        good_out = self.root / "good_out"
        res = replay.run(
            usage_db, catalog, self.jar, good_out, "EX", "v1", "v2", "DESCENDANTS", "template", [],
            large_branches=True, companion_evidence=True, staged_candidate=staged_cand_dir,
        )
        run_dir = good_out / res["run"]
        rows = [json.loads(l) for l in (run_dir / "fields.jsonl").read_text().splitlines()]
        branch_row = next(r for r in rows if r["name"] == "large_branch")
        ev_dir = run_dir / "evidence" / branch_row["fingerprint"]

        obs_stream = self.root / "stream.jsonl"
        obs_stream.write_text(
            "\n".join([
                encoded(dict(recordKey="r1", fieldKey="f1", parentContext="[]", ordinal=0, status="coded", code=ex_ns + "outside_term")),
                encoded(dict(recordKey="r2", fieldKey="f1", parentContext="[]", ordinal=0, status="coded", code=ex_ns + "not_in_vocab")),
            ]) + "\n",
            encoding="utf-8",
        )
        batch_no_cat = large_impact.evaluate_batch_observations(self.jar, {"f1": ev_dir}, obs_stream, None)
        self.assertFalse(batch_no_cat["vocabularyPresenceChecked"])
        self.assertEqual(2, batch_no_cat["occurrenceCounts"].get("outsideExpansionVocabularyPresenceUnknown", 0))
        self.assertEqual(0, batch_no_cat["occurrenceCounts"].get("outsideBoth", 0))

        with self.assertRaisesRegex(ValueError, "fingerprint"):
            large_impact.resolve_evidence_dir(run_dir, fingerprint="../evidence")
        with self.assertRaisesRegex(ValueError, "not part"):
            large_impact.resolve_evidence_dir(run_dir, fingerprint="0" * 64)
        wrong_index = self.root / "altered.sqlite"
        shutil.copyfile(usage_db, wrong_index)
        with closing(sqlite3.connect(wrong_index)) as altered:
            altered.execute("UPDATE field_occurrence SET fingerprint='../other'")
            altered.commit()
        with self.assertRaisesRegex(ValueError, "inventory"):
            replay.run(wrong_index, catalog, self.jar, good_out, "EX", "v1", "v2", "DESCENDANTS",
                       "template", [], large_branches=True, staged_candidate=staged_cand_dir)
        self.assertEqual([run_dir], list(good_out.iterdir()))

        # 6. Tampered existing published run causes failed retry WITHOUT corrupting/overwriting existing output or leaving temp dirs
        manifest_path = run_dir / "manifest.json"
        original_manifest_bytes = manifest_path.read_bytes()
        (run_dir / "fields.jsonl").write_text("tampered\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Inconsistent result"):
            replay.run(
                usage_db, catalog, self.jar, good_out, "EX", "v1", "v2", "DESCENDANTS", "template", [],
                large_branches=True, companion_evidence=True, staged_candidate=staged_cand_dir,
            )
        self.assertEqual(original_manifest_bytes, manifest_path.read_bytes())
        self.assertEqual([run_dir], list(good_out.iterdir()))


if __name__ == "__main__":
    unittest.main()

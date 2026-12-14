#!/usr/bin/env python3
"""Synthetic inputs for cedar_context_cases.py.

Writes a scope-bound snapshot archive of synthetic templates and instances, builds the usage
index and the coded observations from it with the existing importers, and writes verified replay
runs and reviewed group maps beside them. Terms sit under https://example.org/synthetic/ and
accessions carry the SYNTH prefix, so no real record, accession or term appears. A seed and the
record counts determine every byte.

Two template families are generated. A BioSample-like family in two reviewed revisions pairs a
tissue with a cell type and carries accessions, which the importer turns into accession
blocks. An assay panel nests assays inside repeated samples and records a multi-valued
readout with context at the record, sample and assay levels. Its records belong to reviewed
studies, some studies to reviewed projects, and some records to duplicate families.

  python3 cedar_case_synthetic.py OUTPUT [--biosamples N] [--assays N] [--seed S]
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass, field as dataclass_field
import io
import json
from pathlib import Path
import random
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cedar_observations as observations  # noqa: E402
import cedar_usage_index as usage  # noqa: E402
from cedar_usage_index import digest, encoded, file_digest, open_index  # noqa: E402

SCOPE = "synthetic-context-cases"
BASE = "https://example.org/synthetic/"
TEMPLATE_FIELD = "https://schema.metadatacenter.org/core/TemplateField"
TEMPLATE_ELEMENT = "https://schema.metadatacenter.org/core/TemplateElement"
RELEASES = dict(before="2025-01-01", after="2026-01-01")
BIOSAMPLE = (BASE + "templates/biosample-v1", BASE + "templates/biosample-v2")
ASSAY = BASE + "templates/assay-panel"
UNRELATED = BASE + "templates/unrelated"


def _terms(prefix, count):
    return [f"{BASE}{prefix}_{i:07d}" for i in range(1, count + 1)]


CL = _terms("CL", 12)
# These two terms order differently by code point and by UTF-16 code unit, so equal counts of them
# break ties differently in the two orders.
TIES = [BASE + "CL_Ａ", BASE + "CL_\U0001f600"]
UBERON = _terms("UBERON", 8)
TAXON = _terms("TAXON", 4)
DOID = _terms("DOID", 6)
OBI = _terms("OBI", 5)
EFO = _terms("EFO", 10)
OUT_OF_SET = {name: f"{BASE}{name}_9999999" for name in ("CL", "UBERON", "TAXON", "DOID", "OBI", "EFO")}
# Acronym: (root, members before, members after). The before side lacks the last two cell types
# and both tie terms.
VOCABULARIES = {
    "CL": (BASE + "CL_0000000", CL[:-2], CL + TIES),
    "UBERON": (BASE + "UBERON_0000000", UBERON, UBERON),
    "TAXON": (BASE + "TAXON_0000000", TAXON, TAXON),
    "DOID": (BASE + "DOID_0000000", DOID, DOID),
    "OBI": (BASE + "OBI_0000000", OBI, OBI),
    "EFO": (BASE + "EFO_0000000", EFO, EFO),
}


def _field(acronym, multiple=False):
    leaf = {"@type": TEMPLATE_FIELD, "_valueConstraints": {"branches": [
        {"acronym": acronym, "uri": VOCABULARIES[acronym][0], "name": acronym + " root", "maxDepth": 0}]}}
    return {"type": "array", "items": leaf} if multiple else leaf


def _text():
    return {"@type": TEMPLATE_FIELD, "_valueConstraints": {"requiredValue": False}}


def _element(properties, multiple=False):
    node = {"@type": TEMPLATE_ELEMENT, "properties": properties}
    return {"type": "array", "items": node} if multiple else node


def templates():
    """The synthetic template revisions, by key."""
    v1, v2 = BIOSAMPLE
    return {
        v1: {"@id": v1, "schema:name": observations.DEMO, "pav:version": "1.0.0",
             "properties": dict(tissue=_field("UBERON"), cell_type=_field("CL"), biosample_accession=_text())},
        v2: {"@id": v2, "schema:name": observations.DEMO, "pav:version": "2.0.0", "pav:previousVersion": v1,
             "properties": dict(sample_tissue=_field("UBERON"), cell_type=_field("CL"),
                                biosample_accession=_text())},
        ASSAY: {"@id": ASSAY, "schema:name": "Synthetic Assay Panel", "pav:version": "1.0.0", "properties": dict(
            organism=_field("TAXON"), condition=_field("DOID", multiple=True),
            samples=_element(dict(tissue=_field("UBERON"), assays=_element(dict(
                platform=_field("OBI"), readout=_field("EFO", multiple=True)), multiple=True)), multiple=True))},
        UNRELATED: {"@id": UNRELATED, "schema:name": "Synthetic Unrelated Template", "pav:version": "1.0.0",
                    "properties": dict(marker=_field("CL"))},
    }


@dataclass
class Instance:
    """One synthetic instance and the reviewed facts a curator would record about it."""
    key: str
    template: str | None
    body: object
    study: str | None = None
    project: str | None = None
    duplicate: str | None = None
    facts: dict = dataclass_field(default_factory=dict)

    def raw(self):
        return self.body if isinstance(self.body, bytes) else encoded(self.body).encode()


def _pick(rng, weights):
    return rng.choices(range(len(weights)), weights=weights)[0]


def biosamples(count, seed):
    """Tissue-to-cell-type records. Four records share an accession block, a tissue and a fold.
    One tissue belongs to block 1 alone, so its held-out fold has no training support for it."""
    rng = random.Random(f"biosample:{seed}")
    rare = len(UBERON) - 2
    out = []
    for r in range(count):
        block = r // 4
        if r % 4 == 0:
            drawn = rng.randrange(len(UBERON) - 1)
            tissue = rare if block == 1 else drawn + (drawn >= rare)
            version = int(rng.random() < 0.25)
        clean = tissue == len(UBERON) - 1
        if clean:
            answer = TIES[r % 2]
        else:
            weights = [1] * len(CL)
            for offset, weight in ((0, 9), (1, 4), (4, 2)):
                weights[(tissue + offset) % len(CL)] += weight
            answer = CL[_pick(rng, weights)]
        key = BIOSAMPLE[version]
        body = {"@id": f"{BASE}instances/biosample-{r}", "schema:isBasedOn": key,
                "schema:name": f"synthetic biosample {r}",
                ("sample_tissue" if version else "tissue"): {"@id": UBERON[tissue]},
                "cell_type": {"@id": answer},
                "biosample_accession": {"@value": f"SYNTH{100000 + block * 1000 + r % 4}"}}
        noise = None if clean else rng.random()
        tissue_key = "sample_tissue" if version else "tissue"
        if noise is None:
            pass
        elif noise < 0.03:
            del body["cell_type"]
        elif noise < 0.05:
            body["cell_type"] = {"@value": "free text cell description"}
        elif noise < 0.06:
            body["cell_type"] = "a bare string"
        elif noise < 0.07:
            body["cell_type"] = {"@id": " " + answer}
        elif noise < 0.09:
            body["cell_type"] = {"@id": OUT_OF_SET["CL"]}
        elif noise < 0.11:
            del body[tissue_key]
        elif noise < 0.12:
            body[tissue_key] = {"@id": OUT_OF_SET["UBERON"]}
        elif noise < 0.13:
            body[tissue_key] = {"@value": "free text tissue description"}
        elif noise < 0.15:
            del body["biosample_accession"]
        out.append(Instance(body["@id"], key, body, facts=dict(block=block)))
    return out


def _readouts(rng, platform, tissue):
    weights = [1] * len(EFO)
    weights[(2 * platform) % len(EFO)] += 8
    weights[(2 * platform + 1) % len(EFO)] += 3
    if tissue is not None:
        weights[tissue % len(EFO)] += 2
    first = _pick(rng, weights)
    if rng.random() < 0.3:
        second = _pick(rng, weights)
        return sorted({first, second})
    return [first]


def assay_records(count, seed):
    """Assay panels: repeated samples hold repeated assays, each with one or two readouts."""
    rng = random.Random(f"assay:{seed}")
    out = []
    for r in range(count):
        body = {"@id": f"{BASE}instances/assay-{r}", "schema:isBasedOn": ASSAY,
                "schema:name": f"synthetic assay record {r}"}
        duplicate = None
        if r % 10 == 5:
            # A near-duplicate of the previous record, filed under another study.
            body.update({k: v for k, v in out[-1].body.items() if k not in body})
            duplicate = f"family-{r}"
            out[-1].duplicate = duplicate
        else:
            if rng.random() < 0.9:
                body["organism"] = {"@id": TAXON[rng.randrange(len(TAXON))]}
            body["condition"] = [{"@id": DOID[rng.randrange(len(DOID))]} for _ in range(_pick(rng, [3, 5, 2]))]
            samples = []
            for _ in range(1 + _pick(rng, [5, 3, 2])):
                sample = {}
                tissue = rng.randrange(len(UBERON)) if rng.random() < 0.9 else None
                if tissue is not None:
                    sample["tissue"] = {"@id": UBERON[tissue]}
                assays = []
                if rng.random() >= 0.04:
                    for _ in range(1 + _pick(rng, [5, 3, 2])):
                        platform = rng.randrange(len(OBI))
                        assay = {"readout": [{"@id": EFO[i]} for i in _readouts(rng, platform, tissue)]}
                        if rng.random() < 0.95:
                            assay["platform"] = {"@id": OBI[platform]}
                        noise = rng.random()
                        if noise < 0.03:
                            assay["readout"] = []
                        elif noise < 0.04:
                            assay["readout"] = [{"@value": "free text readout"}]
                        elif noise < 0.05:
                            assay["readout"].append({"@id": OUT_OF_SET["EFO"]})
                        assays.append(assay)
                sample["assays"] = assays
                samples.append(sample)
            body["samples"] = samples
        study = None if r % 20 == 19 else f"study-{r // 5}"
        project = f"project-{r // 15}" if study and (r // 5) % 4 != 3 else None
        out.append(Instance(body["@id"], ASSAY, body, study=study, project=project, duplicate=duplicate))
    return out


def noise_records():
    """Instances no task should join: an unrelated template, unknown templates and broken bodies."""
    out = [Instance(f"{BASE}instances/unrelated-{i}", UNRELATED,
                    {"@id": f"{BASE}instances/unrelated-{i}", "schema:isBasedOn": UNRELATED,
                     "marker": {"@id": CL[i]}}) for i in range(5)]
    out += [Instance(f"{BASE}instances/unknown-{i}", None,
                     {"@id": f"{BASE}instances/unknown-{i}", "schema:isBasedOn": BASE + "templates/missing"})
            for i in range(3)]
    out += [Instance(f"{BASE}instances/broken-{i}", None, b"{not json") for i in range(2)]
    return out


def write_archive(path, instances, missing=2, bodies=None):
    """A snapshot archive as cedar_snapshot.Snapshot reads it. Returns local record numbers by key:
    instances without a body are numbered first, then members in archive order."""
    entries, members = [], []
    for i, (key, body) in enumerate((templates() if bodies is None else bodies).items()):
        raw = encoded(body).encode()
        entries.append(dict(type="template", id=key, status=200, sha256=digest(raw), member=f"template/t{i}.json"))
        members.append((f"template/t{i}.json", raw))
    for i in range(missing):
        entries.append(dict(type="instance", id=f"{BASE}instances/missing-{i}", template=ASSAY, status=404))
    numbers = {}
    for i, instance in enumerate(instances):
        raw = instance.raw()
        entry = dict(type="instance", id=instance.key, status=200, sha256=digest(raw), member=f"instance/i{i}.json")
        if instance.template is not None:
            entry["template"] = instance.template
        entries.append(entry)
        members.append((entry["member"], raw))
        numbers[instance.key] = missing + i + 1
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in [("manifest.json", encoded({"formatVersion": 1}).encode()),
                           ("index.jsonl", "".join(encoded(e) + "\n" for e in entries).encode()), *members]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    subprocess.run(["zstd", "-qq", "-f", "-o", str(path)], input=buffer.getvalue(), check=True, capture_output=True)
    return numbers


def _label(iri):
    return "synthetic " + iri.rsplit("/", 1)[-1]


def side(acronym, which, members=None):
    """One complete inline side, shaped like a research replay evaluation."""
    root, before, after = VOCABULARIES[acronym]
    members = (before if which == "before" else after) if members is None else members
    source = dict(kind="branches", ordinal=0, acronym=acronym, declared=None, resolved=RELEASES[which],
                  target=root, maxDepth=0)
    return dict(status="complete", sources=[source], diagnostics=[], checks={}, coverage=None,
                memberCount=len(members),
                members={iri: [dict(source=source, path=[root, iri], label=_label(iri), obsolete=False,
                                    replacedBy=None)] for iri in members})


def write_run(directory, usage_db, acronym, *, edit_evaluation=None, edit_field=None, manifest_edit=None):
    """A verified replay run over every field the usage index constrains to `acronym`.

    The edit hooks change rows before digests are taken, so a variant stays verified."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(open_index(usage_db)) as db:
        corpus, raw_manifest, raw_summary = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        columns = ("key", "status", "sha256", "field", "pointer", "name", "fingerprint", "floating")
        rows = [dict(zip(columns, row)) for row in db.execute("""
            SELECT r.key,r.status,r.sha256,f.field,f.pointer,f.name,f.fingerprint,
                EXISTS (SELECT 1 FROM constraint_source p WHERE p.field=f.field AND p.acronym=?
                        AND p.binding!='declared') floating
            FROM field_occurrence f JOIN artifact_revision r USING(revision)
            WHERE r.kind='template' AND f.field IN (SELECT field FROM constraint_source WHERE acronym=?)
            ORDER BY f.fingerprint,r.key,f.pointer""", (acronym, acronym))]
    _, before, after = VOCABULARIES[acronym]
    change = "membership" if set(before) != set(after) else "unchanged"
    fields, evaluations, seen = [], [], set()
    for row in rows:
        row.update(change=change, default="none")
        fields.append(edit_field(row) if edit_field else row)
        if row["fingerprint"] not in seen:
            seen.add(row["fingerprint"])
            evaluation = dict(fingerprint=row["fingerprint"], before=side(acronym, "before"), after=side(acronym, "after"),
                              difference=dict(status="complete", added=sorted(set(after) - set(before)),
                                              removed=sorted(set(before) - set(after)),
                                              shared=sorted(set(before) & set(after)), labelsChanged=[],
                                              metadataChanged=[], pathsChanged=[]))
            evaluations.append(edit_evaluation(evaluation) if edit_evaluation else evaluation)
    results = {}
    for name, items in (("fields.jsonl", fields), ("evaluations.jsonl", evaluations)):
        data = "".join(encoded(item) + "\n" for item in items).encode()
        (directory / name).write_bytes(data)
        results[name] = digest(data)
    manifest = dict(corpus=corpus, input=json.loads(raw_manifest), inventory=json.loads(raw_summary),
                    kind="template", acronym=acronym, policy="DESCENDANTS", before={acronym: RELEASES["before"]},
                    after={acronym: RELEASES["after"]}, snapshots=[], evaluator="synthetic", runner="synthetic",
                    scenario=None)
    if manifest_edit:
        manifest = manifest_edit(manifest)
    report = dict(run=digest(encoded(manifest).encode()), manifest=manifest, results=results,
                  summary=dict(fields=len(fields), definitions=len(evaluations)))
    (directory / "manifest.json").write_text(encoded(report) + "\n", encoding="utf-8")
    return report["run"]


def write_map(path, observations_db, unit, pairs, **overrides):
    """A reviewed map in the shape cedar_context_cases.py and the engine read."""
    with closing(open_index(observations_db)) as db:
        identity, corpus = db.execute("SELECT id,corpus FROM metadata").fetchone()
    obj = dict(observations=identity, database=file_digest(observations_db.resolve()), corpus=corpus, unit=unit,
               groups=sorted([record, digest(group.encode())] for record, group in pairs))
    obj.update(overrides)
    path.write_text(encoded(obj) + "\n", encoding="utf-8")
    return path


@dataclass
class Workspace:
    root: Path
    archive: Path
    usage: Path
    observations: Path
    runs: dict
    maps: dict
    numbers: dict
    instances: list


def build(root, *, biosample_count=240, assay_count=240, seed=7, edit=None, edit_templates=None, missing=2):
    """Generate a complete workspace under `root`. `edit` may change or reorder the instance list
    and `edit_templates` the template revisions before the archive is written, which keeps every
    derived input consistent with the change."""
    root = Path(root)
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    observations.private(root)
    instances = biosamples(biosample_count, seed) + assay_records(assay_count, seed) + noise_records()
    if edit is not None:
        instances = edit(instances)
    bodies = templates() if edit_templates is None else edit_templates(templates())
    archive = root / "archive.tar.zst"
    numbers = write_archive(archive, instances, missing, bodies)
    usage.build(root / "usage", SCOPE, archive=archive, kinds=("template",))
    observations.build(root / "usage" / "active.sqlite", archive, root / "observations")
    usage_db, obs_db = root / "usage" / "active.sqlite", root / "observations" / "active.sqlite"
    runs = {acronym: root / "runs" / acronym for acronym in VOCABULARIES}
    for acronym, directory in runs.items():
        write_run(directory, usage_db, acronym)
    (root / "maps").mkdir(mode=0o700, exist_ok=True)
    maps = {}
    for unit, wire, attribute in (("study", "study", "study"), ("project", "project", "project"),
                                  ("duplicates", "duplicateCluster", "duplicate")):
        pairs = [(numbers[i.key], getattr(i, attribute)) for i in instances if getattr(i, attribute)]
        maps[unit] = write_map(root / "maps" / f"{unit}.json", obs_db, wire, pairs)
    return Workspace(root, archive, usage_db, obs_db, runs, maps, numbers, instances)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("--biosamples", type=int, default=240)
    parser.add_argument("--assays", type=int, default=240)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    if args.output.exists() or args.output.is_symlink():
        parser.error("Choose a new directory for synthetic data")
    workspace = build(args.output, biosample_count=args.biosamples, assay_count=args.assays, seed=args.seed)
    with closing(open_index(workspace.observations)) as db:
        coded = db.execute("SELECT count(*) FROM answer WHERE status='coded'").fetchone()[0]
        records = db.execute("SELECT count(*) FROM record").fetchone()[0]
    print(encoded(dict(records=records, codedObservations=coded, runs=sorted(workspace.runs),
                       maps=sorted(workspace.maps))))
    return 0


if __name__ == "__main__":
    sys.exit(main())

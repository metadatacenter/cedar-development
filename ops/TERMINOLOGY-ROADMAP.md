# CEDAR Terminology — Roadmap

Forward-looking plan for CEDAR's terminology platform — the local content-addressed store,
multi-authority ingestion, versioned value constraints, cross-ontology search and ranking, shadow
selection telemetry, `cedar-embeddable-term-picker` (CETP) and
[research and analytics](#research-and-analytics). Operating any of it — the store,
ingest, ranking signal refresh, telemetry, server, and picker — is in
[TERMINOLOGY-RUNBOOK.md](TERMINOLOGY-RUNBOOK.md).
Before proposing an experiment, check the [research lessons](TERMINOLOGY-LESSONS.md)
for prior decisions and evidence gaps.

This document supersedes the former `VERSIONING-ROADMAP.md` as the single roadmap for terminology
work across `cedar-terminology-server` and `cedar-embeddable-term-picker`. Keeping the store,
versioning model, search/ranking pipeline, and picker together avoids splitting the authoring UI
from the server and constraint model it serves. The numbered items track only what remains, in two
buckets: **Pending** (to build) and **Future** (deferred / needs a decision / speculative). Items are
numbered continuously.

The sections after the numbered items are architecture notes and findings rather than plans, and
stay put: [The Search API](#the-search-api), what [the term picker](#the-term-picker) replaces and
has built, the running [ingestion tracker](#ingestion-tracker-ongoing), the
[BioPortal reconciliation issues](#bioportal-reconciliation-issues) log that motivated the model, and
the [survey of ingesting from other repositories](#ingesting-from-other-repositories). What the store
captures and serves for multilingual labels is part of the model rather than a plan, and lives in
[Multilingual labels](#10-multilingual-labels). Item 13 below is the open question about it.

## Where the Code Is, and How It Is Switched On

**The store is off unless something turns it on, and BioPortal is the shipped default.**
`cedar-main.yml` carries an empty `catalogPath`, so the local store serves nothing until the
`terminologyStore.*` system properties supply one, and the server logs which mode it is in at
startup. The catalog path is the switch, and as of 2026-08-12 it is set only by a profile: the
generic environment used to declare it, which turned the store on in every environment that
inherited it, including ones carrying no catalog at all. Two levers govern it — whether the store is used at all, and whether a locally-served
ontology may fall back to BioPortal when it cannot answer. Both are described in
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md), under the local terminology store; they are operational
rather than plan, so they are not restated here.

One consequence belongs with the plan rather than the runbook. Fallback is on in normal operation,
so a gap in the local store is quietly covered by BioPortal. That is the right default for serving
and the wrong one for measuring: it means a green suite says nothing about how complete the store
is, and the reconciliation and equivalence work below is what does.

**Currently the containerized server runs on BioPortal**, with the catalog mounted read-only and the
path left blank, so switching back is one profile line.

## Goal

Serve fast, reproducible, multi-authority terminology lookup locally wherever we can, make every
published template and filled instance reproducible against pinned vocabulary versions, rank terms,
branches, and ontologies transparently across sources without size bias, and offer a minimal,
accessible embeddable term picker (`cedar-embeddable-term-picker`).

The versioning **backend (freeze-on-publish, catalog, resolution) and the compact-YAML dialect are
code-complete** (version-aware YAML published as preview pending production). The **core ranking
pipeline and shadow telemetry** are also shipped across Terms folds, Branches folds, Ontologies tab,
minimal narrowing-panel sort / imported-provenance cues, and `POST /search/selections` (weighted at
`0.0` until calibrated). The remaining major gaps are
[instance-level capture](#5-instance-level-version-capture-design-decision-documented),
post-release store and FHIR CodeSystem propagation (item 1), remaining caDSR mapping policy
decisions (item 2), and the remaining ranking calibration and host preference items (items 33–35).

## The Model

What versioning *is* here, and why it is that rather than something else. The numbered items
above and below are the plan; this is what they rest on.

A source-explicit, content-addressed version model for value constraints, grounded in a survey of
the 1,214 ingested BioPortal ontologies (2026-07-29). The divergences that motivated it are in
[BioPortal reconciliation issues](#bioportal-reconciliation-issues).

Its numbered sections are cited from older code comments as `VERSIONING-ROADMAP "The Model" §N` (now
`TERMINOLOGY-ROADMAP "The Model" §N`), so section numbers here are preserved as stable handles.
Renumbering one means fixing what cites it.

### Decision Ledger

| Decision | Status |
|---|---|
| Identity = content hash | **settled** |
| `effectiveDate` = source publication (upload) date; fallback ingest timestamp | **settled** |
| Stored pin = the triple `{id, effectiveDate, declaredVersion}`, `id` authoritative | **settled** |
| Open authorities (ORCID/DOI/RRID) are not versioned; value captured in the instance | **settled** |
| Constraint shape is source-explicit and additive; `sourceSystem`, not `source` | **settled** |
| `ontology.iri` = identity (mandatory, precedence-derived), `acronym` = presentation label | **settled** |
| Published templates freeze `latest` → the triple | **settled** |
| Canonical `iri` form — normalized namespace (OBO → `obo/doid`; others → namespace, trailing separator stripped) | **settled** (§6.4) |
| Hash over raw bytes vs normalized extracted model | **settled** — normalized, incl. labels (§4.3); shipped |
| When to promote `iri` to the ontology key across sources | OPEN (roadmap) |

### 1. The Problem

A CEDAR template is published as *immutable*, but the vocabulary its fields point at is not. Terms
are fetched live from BioPortal, which serves whatever submission is current. When an ontology is
revised, the same field silently resolves to a different set of terms — no record, no way to
reproduce the original. Removing that drift, letting a template pin the exact vocabulary state it was
authored against, is the grant's core thesis.

Two obstacles: the current value-constraint spec **assumes BioPortal** (the ontology reference is a
BioPortal URL; source unnamed; no version), and — more fundamental — **there is no dependable version
to attach**.

### 2. What BioPortal Actually Gives Us

The self-declared `version` string is present but unreliable, and does not identify a distinct upload.

| Self-declared `version` | Share | Examples |
|---|--:|---|
| semver-like | 40% | `2.8.19`, `3.92.0` |
| date-like | 18% | `2026-06-08` |
| free-text | 17% | `2026_2025_08_15`, `releases/2021-10-26` |
| empty | 17% | — |
| bare integer | 7% | `281` (LOINC) |

**Decisive finding — the declared version does not identify a state.** BioPortal keeps every upload
as a numbered `submissionId`, but the version string is frequently stale and repeated across
genuinely different uploads. UBERON submissions #352–#355 (uploaded 2025-10-17, 2025-12-05,
2026-04-01, 2026-06-23) are **all** labeled `version = "2023-07-25"`; INCENTIVE #5/#6/#7 all say
`0.1.3`. A label missing 17% of the time and ambiguous much of the rest cannot be a reproducible pin.

**Which date?** Three diverge: the version-string's self-claimed date (UBERON: `2023-07-25` forever),
and `released`/`creationDate` — the BioPortal upload date, present on 100% of submissions and the
honest "when this state entered circulation." The only fully reliable BioPortal primitives are the
monotonic `submissionId` and the bytes.

**Is the ontology's own date better?** No. Across 250 sampled raw files: `owl:versionInfo` 42% (often
a string, not a date), `owl:versionIRI` 22%, a clean dated `/releases/YYYY-MM-DD/` IRI only **11%**,
Dublin Core dates 12%. **There is no canonical source date.**

### 3. Prior Art

Every community that solved this separates the identity of a frozen state from the labels describing
it. **FHIR** splits a `ValueSet` *definition* (may float) from its **expansion** (immutable,
timestamped, own identity) — our per-submission snapshot. **Content-addressing** (Git, Nix, OCI
digests, lockfiles): identity = content hash, the human name rides alongside. **Dated releases**
(SNOMED `effectiveTime`, UMLS `2023AA`, LOINC `2.74`, OBO `versionIRI`) work when maintained — most
don't. **BioPortal/OntoPortal** version by `submissionId` and retain history, so they *are* pinnable,
just not via the version string. Nobody uses the self-declared version as identity.

### 4. The Definition

> A **version** is the identity of an immutable, reproducible snapshot of a value space, denoted by a
> **content hash** of its ingested contents. Human-facing labels (declared version, release/upload
> date, source submission id) are descriptive metadata that a request may resolve *to* a content
> hash; none is the identity, because each is variously missing, malformed, or repeated across
> genuinely distinct states.

Three separated concerns:

| Concern | What it is | Role |
|---|---|---|
| **Identity** | content hash (`version_id`) | backend-agnostic, exact; what a published template pins |
| **Metadata** | declared version, dates, submission id, backend | version picker + ordering; never load-bearing alone |
| **Resolution** | how `version` maps to an identity | hash (exact), or a label/date resolving to a hash at serve time |

#### 4.1 The Triple

| Field | Source | Job |
|---|---|---|
| `id` (content hash) | hash of the ingested snapshot | **identity** — resolution uses only this |
| `effectiveDate` | source publication date (BioPortal `released`); fallback ingest timestamp | **ordering** — anchors `latest` and date-pins |
| `declaredVersion` | the source's self-declared string | **label** — display only; may be empty/ambiguous; never resolves alone |

#### 4.2 Why `effectiveDate` = the Source Upload Date (the "Arbitrary" One)

It is complete (100% of submissions, vs 11–22% for the self-date) and **orders states correctly even
for backfilled history**: ingesting INCENTIVE's six historical submissions today gives one ingest
date and `0.1.3` on three of them — only the source publication date (2022/2023/2024) recovers the
true order. The self-claimed date is sparse and provably stale; kept as a display label only.

#### 4.3 Identity: Raw Bytes vs Normalized Content — SETTLED (Normalized, Incl. Labels; Shipped)

Originally `version_id` was `sha256` of the raw downloaded file, tying identity to the *serialization*: the
same release from BioPortal vs an OBO PURL, or OWL vs OBO form, gives different bytes and different
ids for content served identically — source and format leak into identity.

The alternative hashes the **normalized extracted model** (sorted concept IRIs, edges, labels,
obsolete flags). Same served hierarchy → same id regardless of source or serialization; genuinely
different content (e.g. an `obo2owl` transform changing the tree) → different id, which is correct.
For a hierarchy service this matches what "version" means to a consumer. **Settled and shipped:
normalized-content hash, including labels.** The canonical form is over IRIs (never row ids): every
concept (`iri`, `obsolete`, `prefLabel`, `replacedBy`), every subsumption edge, every typed relation,
sorted and sha256'd. Measurement over the 7 multi-version ontologies (76 snapshots) decided the
labels knob: raw hashing over-split 2 snapshots (byte-different re-uploads of identical content), and
structure-only vs +labels never diverged, so labels are in at zero observed cost. The cutover
recomputed every `version_id` from the on-disk snapshots (no re-download), kept the raw hash as
`file_hash` provenance, and merged the 2 duplicates (INCENTIVE 6→5, MODSCI 3→2). Existing snapshot
files keep their raw-hash names (`file_path` is authoritative); new ingests name files by the content
hash and compute identity from the extracted model.

Property extraction extends that same canonical model with property IRIs and kinds, labels,
obsolete flags, literal annotations, and asserted superproperty edges. Classes and properties share
one snapshot and one ontology version identity. Enriching an older class-only snapshot creates a
new combined version; the original snapshot remains readable for existing pins. The extraction
coverage marker distinguishes an ontology with no properties from a snapshot whose properties
have not been extracted. See [the property backfill procedure](TERMINOLOGY-RUNBOOK.md#versioned-properties-in-ontology-snapshots).

#### 4.4 Both Date-Ish Members Must Stay Quoted in YAML

`id` is safe to write bare and the other two are not, and the reason is the same one that makes `id`
authoritative: CEDAR mints it, so its form is fixed, while a publisher writes `declaredVersion` and a
source's upload clock writes `effectiveDate`. Measured against all 114 snapshots in the store on
2026-08-17:

| Field | Store column | Distinct | Unsafe as a plain YAML scalar |
|---|---|---:|---:|
| `id` | `version_id` | — | 0 — a 64-character hex content hash, never all digits |
| `effectiveDate` | `released_at` | 113 | **113, all of them** — every value reads back as a datetime |
| `declaredVersion` | `declared_version` | 48 | **36 (75%)** — three separate ways |

`declaredVersion` is the one that matters, because it fails silently rather than loudly. **18 values
read as numbers** — CL and ENVO version themselves `1.30`, `1.40`, `1.41`, and ELD declares plain
`4` — so `1.40` comes back `1.4`, a different version string with no error and no warning. **17 read
as dates**, the OBO convention (`2011-06-03`, `2026-06-30`). One is the empty string, which reads as
null. Only 12 survive, and by accident of form rather than by rule: `releases/2016-02-12` is a path,
`5.0.16` has three components, `20AA_250902F` and `unknown` are neither number nor date.

So a pin exists to preserve a version string exactly, and writing these two bare would silently
rewrite the thing being preserved. Whatever the YAML writer does elsewhere, these two are quoted.
The settled artifact-wide quoting policy is in [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md), under
"YAML is a native artifact format". It likewise keeps timestamps and identifiers quoted; the artifact
corpus does not exercise these ontology-version keys, so their measurements remain separate.

### 5. Source Taxonomy

Naming the source explicitly unifies every case; the source discriminates what a constraint means.

| Field kind | `sourceSystem` | `ontology.iri` | `version` |
|---|---|---|---|
| BioPortal ontology | BioPortal | `obo/doid` | triple |
| Same ontology, other backend | OLS / OBO-PURL | `obo/doid` (same) | triple (own hash) |
| Enumerable dataset | e.g. EPA PFAS method panels | collection IRI | triple (CEDAR snapshot) |
| **Open authority / live resolver** | ORCID, DOI, RRID | the authority | **absent** |

**ORCID falls out naturally:** an open authority is not a versioned value space (infinite, validated
live). Nothing to snapshot; reproducibility comes from recording the chosen value (iD + label) in the
instance, which CEDAR already does. PFAS method panels fit row 3; a live chemical resolver fits row 4.
An enumerable API need not offer immutable upstream releases: CEDAR can retain its retrieved content
and identify each snapshot by normalized content hash, with retrieval time recorded separately.

Every row has a base `iri`, including the open authorities: ORCID → `https://orcid.org/`. An EPA
method collection has its own collection IRI; its chemical members keep CompTox DTXSID page IRIs.
For ontology sources these are derived (§6.4); for open
authorities the backend adapter declares them as a constant.

### 6. The Value-Constraint Shape

Purely additive: the outer `_valueConstraints` object is unchanged; each entry gains optional fields.
An entry answers three questions — *which* value space (`iri` identity, `acronym`/`name` labels),
*where* it lives (`sourceSystem`), *which* state (`version`).

**Current (verbatim):**
```json
"_valueConstraints": {
  "ontologies": [
    { "uri": "https://data.bioontology.org/ontologies/DOID",
      "acronym": "DOID", "name": "Human Disease Ontology", "numTerms": 18055 }
  ],
  "valueSets": [], "classes": [], "branches": [], "requiredValue": false
}
```

**Evolved — pinned** (same wrapper; new fields marked):
```jsonc
"ontologies": [
  { "uri": "https://data.bioontology.org/ontologies/DOID",  // kept — legacy routing url
    "acronym": "DOID",                                      // kept — PRESENTATION label
    "name": "Human Disease Ontology", "numTerms": 18055,    // kept
    "iri": "http://purl.obolibrary.org/obo/doid.owl",       // NEW — canonical IDENTITY
    "sourceSystem": "BioPortal",                            // NEW — absent ⇒ BioPortal
    "version": {                                            // NEW — the triple
      "id": "e1dc041e…",                                    //   content hash = identity
      "effectiveDate": "2023-11-23", "declaredVersion": "0.1.3" } }
]
```

**Evolved — latest** (the default; no `version` key):
```jsonc
"ontologies": [
  { "uri": "https://data.bioontology.org/ontologies/DOID",
    "acronym": "DOID", "name": "Human Disease Ontology", "numTerms": 18055,
    "iri": "http://purl.obolibrary.org/obo/doid.owl",
    "sourceSystem": "BioPortal" }
    // no "version" key ⇒ latest: resolve the newest snapshot at serve time
]
```

`version` is polymorphic: **absent** → latest · **`"latest"`** → latest ·
**`{id, effectiveDate, declaredVersion}`** → pinned. `"latest"` is another spelling of absent, not a
separate state. Both model libraries read either as unpinned and write an unpinned entry with no
`version`, so a round trip drops an explicit `"latest"`, and nothing that reads a stored constraint may
treat the two differently. The term picker's host contract is narrower. Its `ControlledTermSet` input
states an unpinned constraint by leaving `version` out, and `validateConstraints` refuses the string
`"latest"`. A host holding a stored constraint that says `"latest"` reads it through a model library
first, which drops the key.
Branch/class entries evolve identically, and
there `iri` is derivable for free from the target `uri` (`DOID_4` → `obo/DOID_`).

**Naming landmine:** `branches`/`classes` already carry a `source` field — a free-text display string
(`"Human Disease Ontology (DOID)"`, `"undefined (ADO)"`), not a backend. Do **not** reuse `source`;
the backend field is `sourceSystem`.

#### 6.4 Deriving `ontology.iri` — Mandatory, Always Populatable

`iri` is not optional. Survey of the corpus: a declared `owl:Ontology` IRI is extractable for only
~57–64% of ontologies, but a base IRI is **derivable for 100%** (1,213 of 1,214; the sole exception
is the empty LC-CARRIERS). So `iri` is a mandatory identity field, filled by precedence:

1. **Declared `owl:Ontology` IRI** from the header, where present and clean (~57–64%).
2. **Acronym-keyed own-namespace** — reuse `SnapshotStore.ownIdspaces` (the roots-prune logic).
   This is the 100% workhorse. The naive "dominant concept namespace" is **wrong** for import-heavy
   ontologies (OBI and DOID both resolve to `obo/CHEBI_`, CL to `ensembl/`); the acronym-keyed
   own-namespace correctly yields `obo/OBI_`, `obo/DOID_`, `obo/CL_`, `nif/nifstd/`, etc.
3. **Adapter-declared de facto base** for open authorities with no concepts to sample: ORCID →
   `https://orcid.org/`, EPA CompTox → the DTXSID namespace. A constant the backend supplies.

**Canonical form.** The derived value is a term-ID namespace (`http://purl.obolibrary.org/obo/DOID_`,
trailing `_`), not a polished ontology IRI. Normalize `iri` to a clean namespace base, uniformly:

- **OBO** term-prefix → drop the trailing `_` and lowercase the id:
  `http://purl.obolibrary.org/obo/DOID_` → `http://purl.obolibrary.org/obo/doid` (the OBO Foundry
  ontology IRI).
- **Other** namespace → strip the trailing separator (`/` or `#`), preserve case:
  `http://purl.bioontology.org/ontology/MESH/` → `…/MESH`; `http://www.ebi.ac.uk/efo/` → `…/efo`.

The declared `owl:Ontology` IRI (where present) and the raw term-namespace are kept as recorded
provenance — useful, but not the identity.

| acronym | canonical `iri` | provenance (declared) |
|---|---|---|
| DOID | `http://purl.obolibrary.org/obo/doid` | `…/obo/doid.owl` |
| OBI | `http://purl.obolibrary.org/obo/obi` | `…/obo/obi.owl` |
| MESH | `http://purl.bioontology.org/ontology/MESH` | (same) |
| EFO | `http://www.ebi.ac.uk/efo` | `…/efo/efo.owl` |
| NIFDYS | `http://uri.neuinfo.org/nif/nifstd` | `…/NIF-Dysfunction.ttl` (file URL) |

### 7. Lifecycle — Latest and freeze-on-publish

| State | `version` | Resolution |
|---|---|---|
| Draft | absent, or `"latest"` | newest at serve time |
| **Published** | the triple | fixed `id` (hash), forever |

Freezing is **not** a terminology-server operation. The terminology server exposes one capability —
*resolve current → triple* for an entry. The publish pipeline (template editor + artifact/resource
servers) walks the constraints and stamps the frozen triple. That walk is cross-repo.

### 8. Persistence & API — No Re-Ingest

The core is already persisted and served. The `snapshot` table holds identity + ordering, populated
for all 1,221 snapshots, with a `(acronym, released_at)` index for date resolution; `/versions`
already returns `{versionId, version, released, latest}`.

| Model concept | Column | Status |
|---|---|---|
| identity (content hash) | `version_id` | present, 100% |
| effectiveDate | `released_at` | present, 100% (indexed) |
| declaredVersion | `declared_version` | present, 83% |
| source / submission id / self-date | — | additive `ALTER TABLE`; backfill from metadata, not content |

The only new *behavior* is resolution: accept, beyond a hash and `latest`, a **date** (`released_at ≤
D`, newest — uses the existing index) and a **declaredVersion** (newest match; ambiguity → newest +
warn). Precedence: `hash → tag → date → declaredVersion → latest`. Pure logic over existing columns —
no schema change for the core, no re-ingest. The exception is §4.3 (normalized hash), which recomputes
ids from on-disk snapshots.

### 9. Backward Compatibility

- `sourceSystem` absent → **BioPortal**.
- `version` absent → **latest** (every legacy template is already "latest").
- `iri` absent → fall back to `acronym`; derive from the target `uri` for branch/class, backfill for
  bare ontologies.
- Readers tolerate both shapes; the editor emits the richer shape only for new/edited fields.
- The legacy `source` display string is left untouched.

### 10. Multilingual Labels

A concept in a source ontology can be named in several languages, and with several synonyms. The
terminology store historically kept only one name per concept — the single label it serves — and
discarded the rest at ingest. For a multilingual ontology that threw away real content: a French or
Japanese label, an exact synonym, a hidden search term. This records how BioPortal handles language,
what the store now captures, and how the existing snapshots were backfilled.

#### How BioPortal Serves Language

BioPortal (through the OntoPortal layer) stores every language variant of a name and chooses per
request. The same class answers four ways:

| Request | `prefLabel` |
|---|---|
| default | `"water"` |
| `?lang=en` | `"water"` |
| `?lang=fr` | `"eau"` |
| `?lang=all` | `{"en": "water", "fr": "eau"}` |

- One label by default: a single string, the submission's declared `naturalLanguage`, English
  otherwise.
- `lang=<code>` (alias `language=`) narrows every label-valued property to that BCP-47 language.
- `lang=all` turns each into a `{lang: value}` hash; untagged literals bucket under `"none"`.
- Search indexes all languages: a query in any language matches, presentation is language-scoped.

#### What the Store Captures

Identity is the point of leverage. A snapshot's `version_id` is the normalized content hash, and that
hash reads only the concept's single served `pref_label`, its obsolete flag and replacement, the
subsumption edges, and the typed relations. So a second table that the hash never reads sits outside
identity by construction.

The `label` table holds every name literal with its language tag:

```
label(concept_id, property, lang, value)   -- lang '' = untagged (BioPortal's "none")
```

captured for the label proper (`rdfs:label`, `skos:prefLabel`) and the synonym properties BioPortal
serves (`skos:altLabel`, `skos:hiddenLabel`, and the OBO-in-OWL synonym scopes
`hasExactSynonym`/`hasRelatedSynonym`/`hasBroadSynonym`/`hasNarrowSynonym`/`hasSynonym`). Both
extraction paths capture — the OWL/OBO extractor and the relation (SKOS) extractor.

The change is strictly additive: the single `pref_label` is chosen exactly as before (English, then
untagged, then any other language; `rdfs:label` over `skos:prefLabel`), so `version_id` is unchanged.
A store test asserts that adding labels moves neither the structure-only nor the label-sensitive
content hash.

#### Backfilling the Existing Snapshots

The discarded labels live only in the source files, which are not cached — so backfill re-fetches and
re-parses from source. `IngestJob --backfill-labels` walks the catalog and, for each snapshot:
re-fetches its submission (by recorded submission id, else the source's current latest), re-extracts
into a throwaway store, and **only if the recomputed `version_id` equals the snapshot's** copies the
captured labels into the existing snapshot file. The version-id gate makes it fail-safe: a snapshot is
enriched in place with identity-preserving labels, or left untouched, never rewritten with different
content. A durable `meta` marker records completion, so the run is resumable and idempotent (a
label-less ontology is marked done rather than reprocessed). The catalog is never mutated, and a
SQLite busy timeout lets the write land while the live server is reading the same snapshot.

**Content drift is the coverage limit.** Most snapshots recorded no submission id, so backfill re-fetches
the source's current latest. Where the ontology has changed since it was ingested, the re-extraction
hashes differently and the snapshot is skipped — its exact original bytes are no longer retrievable.
Those snapshots keep their single served label; capturing their languages needs a fresh ingest of the
current release (a new `version_id`), which is a catalog update, not a label backfill.

#### Coverage

Run against the served catalog on 2026-08-01 (`ops/label-coverage`-style aggregate over every
snapshot):

Of 1,281 served BioPortal snapshots, **1,142 were backfilled** (967 with at least one real label;
the rest are genuinely label-less, named only by IRI fragment, and marked done). **127 are
multilingual** (more than one language). **134 were skipped as content-drift** (BioPortal has a newer
release than the one ingested), and **5 failed** on a BioPortal-side HTTP 422 (retired `OCDAR*`/`OCDO`
acronyms). Structure and identity were untouched throughout, and the live server kept serving.

**14,058,647 label literals** captured, across more than 30 languages:

| Language | Rows | | Property | Rows |
|---|--:|---|---|--:|
| (untagged) | 12,491,357 | | `rdfs:label` | 5,906,158 |
| en | 1,224,055 | | `oboInOwl:hasExactSynonym` | 3,173,105 |
| fr | 197,422 | | `skos:altLabel` | 1,748,748 |
| de | 66,216 | | `oboInOwl:hasRelatedSynonym` | 1,663,113 |
| es | 21,279 | | `skos:prefLabel` | 1,201,926 |
| it | 19,903 | | `oboInOwl:hasNarrowSynonym` | 254,944 |
| pt | 15,481 | | `oboInOwl:hasBroadSynonym` | 75,727 |
| ja | 10,416 | | `skos:hiddenLabel` | 21,431 |
| + ~25 more (zh, nl, ar, el, da, …) | | | `oboInOwl:hasSynonym` | 13,495 |

Synonyms — never stored before this work — account for ~5.2 M of the rows. Method: aggregate every
snapshot's `label`/`meta` tables ([label-coverage.py](terminology/label-coverage.py)).

#### Serving the Languages

The local read path now serves the captured names:

- **Search recall** — a non-empty query matches any captured name, in any language or a synonym, not
  only the served `pref_label`. Searching "réseau" returns a concept whose default label is the English
  "Health Network"; an empty-query browse is unchanged.
- **Synonyms** — class detail returns the captured altLabels and OBO synonym scopes.
- **`lang=<code>`** — the class endpoint (`GET .../classes/{id}?lang=fr`) and integrated-search
  (`POST /bioportal/integrated-search?lang=fr`) return labels in the requested language, falling back to
  the default when a concept has none. Only the returned page slice is re-labelled. Verified live:
  searching "occupational" with `lang=fr` returns "professionnel" / "ergothérapie".

`lang=` is honored on the local path; a BioPortal-proxied ontology returns BioPortal's own default label.

**Still deferred (by decision):** `lang=all` (the `{lang:value}` hash), `lang=` on the public
`search`/tree output, and honoring the submission's `naturalLanguage` for the default (it stays
English-preferred).

Whether the served `pref_label` is the right thing to fold into content identity is
an open question, not a settled one — see item 4, whether the content-identity label choice is correct.

## Pending

- **1. Propagate the refreshed `skos:notation` / `oboInOwl:id` + `source_system` + FHIR CodeSystem store after the next release.**
   **Target: immediately after the next release** (do **not** copy `catalog.sqlite` or
   `search-index.sqlite` onto hosts running pre-release code — the store carries both
   `source_system` composite-key schema changes from `24b07dd6` and `term.notation` from
   `8d077674`/`aac9ba79`). Individual snapshot `.sqlite` files are additive and backwards-compatible
   and may be pre-synced ahead of the cutover window to keep restart downtime brief.

   **Code complete** (`cedar-terminology-server` `24b07dd6`, `3b2cd8de`, `4461826b`, `8d077674`,
   `aac9ba79`, `c35c6fef`, `3df78fe9`, `6e77168f`; `cedar-model-library` `2c9ec9e`;
   `cedar-artifact-library` `a4853f93`; `cedar-resource-server` `fcf27924`;
   `cedar-embeddable-term-picker` `baf77f8`; E2E fixture rebuilt in `0ed49a2d` and `ae06a726`):
   - **Notations:** extractors capture `skos:notation` and `oboInOwl:id` into an additive `notation`
     table outside `normalizedContentHash` (preserving `version_id` pins; preferring `skos:notation`
     over `oboInOwl:id` with deterministic tie-break). `IngestJob` supports
     `--backfill-notations-from-raw [--current-only]` (`meta.notationsBackfilled`) with fast byte
     pre-scan and notation-only extraction. `SearchIndexStore` indexes `term.notation`
     (`term_by_notation`) for exact case-insensitive identifier matching across `search`,
     `searchLabelPage`, `searchLabelPages`, `matchCount`, and `vocabularyFacet`; `SnapshotStore`
     does the same for pinned/unindexed snapshots and `label_trigram` reads. `notation` is served on
     `OntologyClass`, `SearchResult`, `ClassHit`, `BranchHit`, `HierarchyResponse`, and
     `HierarchyResponse.Child`.
   - **Authoritative CodeSystem registry & FHIR NPM package ingestor:** Tier 1 curated mapping table
     (`registry.json`, 37 biomedical/OBO authorities) ships inside `cedar-terminology-server-core.jar`
     and deploys automatically with the release; Tier 2 resolves any ingested catalog CodeSystem via
     `CatalogStore.listSourcesByIri` (with `GET /code-systems` and `POST /code-systems/resolve`
     serving bidirectional FHIR ↔ CEDAR resolution without downgrading unheld release pins).
     `IngestJob --source fhir-package --package <tgz> [--set-latest]` ingests HL7/FHIR NPM `.tgz`
     packages under `source_system = "fhir"`, `backend = "fhir"` (verified against all 5 pinned HL7
     packages in temp catalogs: 1,301 complete CodeSystems, 0 failures).

   **Laptop (`raw/` archive) — done (2026-12-18):** fast batched backfill (1,260/1,267 current
   releases, 0 OOMs), rebuilt `search-index.sqlite` (15,332,618 terms, **5,785,685 with notation /
   37.7%**, `SCHEMA_CHECK=3`, `label_order` built), swapped, restarted, and live-verified `E11.9`,
   `LA10-4`, `CHEBI:102166`, and `/search/hierarchy`.

   **Post-release propagation checklist** (pre-sync schema check in
   [TERMINOLOGY-RUNBOOK.md](TERMINOLOGY-RUNBOOK.md#moving-the-store-to-another-host) must print `3`
   for `term.definition`, `term.notation`, and `name.ont`):
   - **Pre-manifest catalog preparation on the laptop** (no other ingest/index job running, no
     `.sqlite-journal`):
     1. Run `IngestJob --backfill-source-systems` once if any non-BioPortal OntoPortal snapshots
        (AgroPortal/EcoPortal) were previously ingested under `bioportal`.
     2. Ingest the pinned HL7 FHIR `.tgz` packages (`hl7.fhir.r4.core@4.0.1`,
        `hl7.fhir.r5.core@5.0.0`, `hl7.fhir.us.core@7.0.0`,
        `hl7.fhir.uv.genomics-reporting@3.0.0`, `hl7.fhir.uv.ips@2.0.0`) via
        `IngestJob --source fhir-package --package <tgz> --set-latest` so the Tier 2 `fhir/*`
        CodeSystem snapshots ride along in the same serving transfer.
     3. Generate `serving-snapshots.txt` and `serving-manifest.sha256`.
   - **Primary workstation & other dev machines** — pull/update to the release (or `develop` with
     `cedar-model-library`, `cedar-artifact-library`, `cedar-resource-server`,
     `cedar-terminology-server`), rebuild/install jars and `ingest-cp.txt`, confirm
     `terminologyStore.localOntologies` includes `fhir:*` (or wildcard) if serving FHIR CodeSystems,
     `rsync` the serving set + manifest from the laptop, verify `sha256sum --quiet -c`, restart
     native `terminology`, and smoke-test `GET /code-systems?include_catalog=true` and
     `POST /code-systems/resolve`.
   - **Staging (before production)** — verify ≥75 GB free, `rsync` snapshots then `catalog.sqlite`,
     `search-index.sqlite`, and `serving-manifest.sha256`, verify `sha256sum --quiet -c`, confirm
     `terminologyStore.localOntologies` profile setting (`fhir:*` / wildcard) if serving FHIR
     CodeSystems, deploy and restart the new `cedar-terminology-server` release, and smoke-test
     exact notation lookup, `/search/hierarchy`, `GET /code-systems`, `POST /code-systems/resolve`,
     and `search-index` health.
   - **Production** — repeat the staging sync + checksum verification + profile check, roll out the
     new `cedar-terminology-server` release and restart, verify exact notation lookup,
     `GET /code-systems`, `POST /code-systems/resolve`, and `search-index` health, and confirm
     existing pinned `version_id` constraints still resolve.

   **Follow-ups:**
   1. Remove laptop rollback backups once propagation is verified (`catalog.sqlite.bak-pre-notation-20261218`
      and `search-index.sqlite.bak-pre-notation-20261218`, ~9.7 GB).
   2. Add `NCIT`'s local code property (`NHC0`) to `NotationProperties` (bump `NOTATION_REVISION`)
      and re-backfill `NCIT` (currently 0 notations under `skos:notation`/`oboInOwl:id`).
   3. Backfill historical pinned releases (`--backfill-notations-from-raw` without `--current-only`)
      and resolve the 6 remaining current-release failures (5 multi-file zip archives missing
      `archive_master_file`: `AAT`, `ICPS`, `OCDARWN`, `OCDARWNE`, `OCRE`; 1 duplicate ontology IRI
      in OWLAPI: `QUDT2-1`) plus 1 `no-matching-raw`.

- **2. Resolve remaining unmappable released caDSR CDEs.**
  Follow-up to item 17 from the 2026-12-18 full-catalog rehearsal against the `2026-07-01` caDSR
  bulk export (`60,301` released CDEs: `59,769` converted under default options, `132` mapped via
  native `xsd:duration` for `ISO21090PQTIMEv1.0` domain `2848092v1`, and `357` recoverable via
  `--separate-code-meanings` across `131` ambiguous-code domains). Decide policy and add mappings
  where faithful for the remaining **43 released CDEs** (`19` domains):
  - **Enumerated by Reference (16 CDEs, 9 domains):** external vocabularies where caDSR XML only
    ships 1–5 placeholder/fallback rows rather than the authoritative list — Uberon
    (`11365369v1`, 7; `14864421v1`, 1), NCI Thesaurus (`14905524v1`, 2; `14912947v1`, 1),
    ICD-10-CM (`11344532v1`, 1; `17265470v1`, 1), NCBI Taxonomy (`12136510v1`, 1), OBIB
    (`12114297v1`, 1), and HGNC (`12461466v1`, 1). Evaluate mapping these to CEDAR
    ontology/branch value constraints backed by the local terminology store, with an explicit policy
    for any bundled fallback rows.
  - **Temporal display-format and datatype gaps (20 CDEs, 6 domains):**
    - Unrecognized `rr` (AM/PM) time formats (`8` CDEs): `7169246v1` (`hh:mm:rr`, 5) and
      `3412599v1` (`hh:mm:ss:rr`, 3) — mappable to `xsd:time` at minute/second granularity with
      12-hour clock presentation.
    - Variable-precision `HL7TSv3` (`7` CDEs): `5332931v1` ("Point in Time Type") — admits date,
      date-time, or reduced-precision timestamps; needs a decision on whether reduced-precision
      temporal constraints or explicit refusal is preferred.
    - Temporal datatypes carrying quantity metadata (`4` CDEs): `2719039v1` (`TIME` with unit
      `min`, 3 — semantically a duration in minutes) and `2178085v1` (`DATETIME` with `decimals=0`,
      1).
    - Conflicting display format (`1` CDE): `10428052v1` (`DATE/TIME` with `hh:mm`).
  - **Floating-point with character length limits (4 CDEs, 2 domains):** `7771543v1` (3) and
    `15099152v1` (1) — currently refused, whereas length limits on other numeric datatypes are
    downgraded to warnings (`1,851` occurrences). Decide whether to align policy.
  - **Contradictory source bounds (3 CDEs, 3 domains):** `minLength > maxLength` (`3134663v1`,
    10 > 4; `6835333v1`, 200 > 1) and `minValue > maxValue` (`2429797v1`, 4 > 1) — genuinely
    invalid upstream caDSR definitions to keep refused (or report upstream).
  - **Additional policy decisions:** whether to enable `--separate-code-meanings` by default for
    production re-ingest (`357` released CDEs), and whether unreleased-only domain families
    (`java.lang.Boolean`, `UMLUriv1.0`, `java.util.Date`, `binary`, empty enumerations) ever need
    live binding support if promoted to released status.

- **3. Label the OntoPortal authority on the snapshot — Code complete (2026-12-18).**
   Composite `(source_system, acronym)` addressing (`SourceKey`), OntoPortal authority derivation
   from `--base-url` in `BioPortalDownloader`, `--backfill-source-systems` in `IngestJob`,
   `source_system` query parameter and response propagation across version/tree/property/search
   routes, freezer propagation, and CETP forwarding are shipped (`cedar-terminology-server`
   `24b07dd6`, `cedar-model-library` `2c9ec9e`, `cedar-artifact-library` `a4853f93`,
   `cedar-resource-server` `fcf27924`, `cedar-embeddable-term-picker` `baf77f8`, E2E fixture
   `ae06a726`). Only the one-time `--backfill-source-systems` catalog pass (if non-BioPortal
   OntoPortal snapshots exist on the canonical catalog) remains, folded into item 1's pre-transfer
   checklist above.

## Future

### 4. Is the Content-Identity Label Choice Correct?

`version_id` is `normalizedContentHash` with labels included, which folds in each concept's single
`pref_label`, plus the IRI-fragment fallback for label-less classes. The OWL extractor picks
`rdfs:label` over `skos:prefLabel`, then English over untagged over any other language, then a
single-line name over a list. The SKOS extractor reads `skos:prefLabel` alone, and prefers English to
any other language and a single-line name to a list. Among equally ranked labels, both take the one
that comes first in the source file. Positions are counted within each document. The loaded document
comes before its imports, and imports are ordered by document IRI, because OWLAPI does not keep the
order of import declarations. Where no position is recorded, the smaller name in Unicode code-point
order wins. One release extracted twice is therefore served under one label.
Now that every language variant and synonym is captured, folding in one label looks narrow on two
counts. *Blindness:* two releases that differ
only in a French label, or only in a synonym, hash identically and collapse to one snapshot — a real
content change invisible to identity. *Arbitrariness:* identity turns on an English-first tie-break and on
synthetic IRI-fragment fallbacks, not on the vocabulary's own naming. Three directions: keep the
single-label hash (stable, but label-blind beyond the English pick); hash the full captured label set
(identity reflects all names in all languages, but any translation or synonym edit mints a new version);
or go structure-only (`includeLabels=false`) and treat all labels as display (most stable, but a pure
relabeling is then not a new version). The question is what "same version" should mean for a multilingual,
synonym-rich vocabulary. Off the current reproducibility path — freeze pins by the content-hash id
whatever it folds in — but a foundational identity decision, and now newly relevant because the labels
exist.

### 5. Instance-Level Version Capture (Design Decision Documented)

Freeze pins the *constraint* to a vocabulary version; this pins the *filled value*. When a user picks a
term, the instance should record which term **and which version it came from**, so a filled instance is
reproducible even when the constraint said `latest`, and so unversioned-authority values carry provenance.

**Why it matters — three cases:** (1) an unfrozen (`latest`) constraint — capture records the version
current at fill time, else "latest" drifts and the value's label/hierarchy can't be reproduced;
(2) open authorities (ORCID/ROR/RRID) have no version to freeze, so the instance is where `sourceSystem`
plus the captured identifier live; (3) audit — verify a value was resolved against the pinned snapshot.

**Proposed value shape (self-identifying):**

```json
{
  "@id": "http://purl.obolibrary.org/obo/DOID_9351",
  "rdfs:label": "diabetes mellitus",
  "sourceSystem": "bioportal",
  "sourceIri": "http://purl.obolibrary.org/obo/doid",
  "version": { "id": "63ef56df…", "effectiveDate": "2026-07-01", "declaredVersion": "2026-06-30" }
}
```

**What actually pins the value:** `@id` (the term) + `sourceIri` (its ontology's canonical identity) +
`version.id` (the content hash of that ontology's exact snapshot; within it `@id` resolves to one concept
state — label, parents, obsolete flag). The rest is provenance/display: `rdfs:label` is a display cache
and consistency check, `effectiveDate` / `declaredVersion` are human labels, `sourceSystem` says where to
fetch it.

**Why `sourceIri` is needed, not just `@id` + `version.id`:** `version.id` is unique only *within* an
ontology — snapshots are partitioned by ontology identity, and two ontologies can share a content hash
(byte-identical downloads). So `version.id` is not globally unique; today you would infer the owning
ontology from `@id`'s namespace, which breaks for generic-base ontologies (the de-confliction case).
`sourceIri` (the canonical, source-independent ontology identity) *is* that partition: `sourceIri` +
`version.id` names one exact snapshot, using the same `source*` vocabulary as the constraint side. (The
physical catalog keys snapshots on `(version_id, acronym)` because BioPortal is acronym-addressed;
`acronym` is the addressing handle that stands in for the `sourceIri` identity.)

**The hard limit — uniqueness ≠ resolvability:** `sourceIri` + `version.id` *names* one snapshot, but the
term's actual state is retrievable only while that snapshot is *archived* (the local store, or a
reproducible re-ingest). The pin is reproducible for as long as the snapshot is retained.

**Open decisions:** (a) shape — inline additive fields on the value object (recommended; additive,
tolerant-reader-compatible) vs a sidecar provenance structure; (b) granularity — per-value (a field can
hold values from different versions) vs per-field vs one per-instance; (c) when — always (best for audit)
vs only when the constraint was `latest`; (d) whether versioned vocabularies and unversioned authorities
share one shape (`sourceSystem` always, `version` when versioned). **Recommendation:** inline additive
`sourceSystem`/`sourceIri`/`version`, per-value, captured whenever the value comes from a source, one
shape for both.

**Cross-cutting:** the model representation (instance schema + tolerant readers) is backend; the capture
happens at fill time in the editor/CEE, reading the version from the terminology server's resolve-current
response.

### 6. Compact Term Exclusions and Ordering in the Picker

Design a compact way to author term exclusions and result-position actions without
adding a permanent toolbar or pushing search results down. Keep term-result ordering
distinct from rearranging constraint entries. Restore constraint-list reordering only
with a clear, space-efficient interaction. Preserve imported actions unchanged while
these authoring controls are deferred; deleting a selection removes only that constraint.
The controls wait on the backend meaning of both actions, which item 7 settles.

### Other Deferred Backend Work

- **7. Revisit controlled-term result actions: define scalable semantics, narrow them, or delete
   them.** Exclusion and `move` actions are stored beside a field's complete constraint set and apply
   to the result after all ontology, branch, class and value-set constraints have been combined. They
   are not customizations of one constraint row. Before the picker exposes authoring controls, state
   what each action means for a single large ontology, multiple branches, multiple sources, pinned
   releases and query-ranked results.

   Neither path that serves integrated search offers that contract yet. Both apply a field's actions
   the same way, through `ResultActions`: the results are read into a window of up to 1,000 per
   source, sorted where the path sorts them, and every action is applied to the whole window before
   it is paged (`TerminologyService.integratedSearch`, `RoutingTerminologyService`,
   `IntegratedSearchWindow`). Within the window an exclusion leaves no hole, pages stay full and the
   total is correct, and a move puts its term at position N of the window's order. The window is also
   the limit. A source with more than 1,000 results is truncated and the answer says `countCapped`,
   and the order a position refers to is the window's order for one query. So “move this term to
   position N” is still not a stable global order over a 100,000-term ontology, nor the same position
   across two queries. On the local path, a moved term the constraint does not return is looked up in
   the store's latest release even when the field pins an older one, so its label can come from the
   wrong release.

   Keep exclusion if it stays applied before pagination on both paths, with full pages and correct
   totals regardless of which constraint admitted the term, as it now is within the window. For
   ordering, choose one of two explicit products: replace arbitrary moves with a small ordered set of
   preferred terms whose interaction with query matching is defined, or remove move actions from the
   supported authoring model. Preserve imported actions while deciding, and provide a migration or
   compatibility rule for existing actions before changing their stored shape or execution.

   Prove the chosen contract with a large locally served ontology and with overlapping branches from
   more than one source. Paging, exclusions and moves within the window are tested on both paths
   (`IntegratedSearchPagingTest`, `LocalResultActionsTest`, `TerminologyPagingResourceTest`); what
   is not yet tested is pinned releases, duplicate terms admitted by multiple constraints, and a large
   locally served ontology with overlapping branches. The terminology picker should expose a table-level
   result-customization UI only once the chosen contract is proven. The picker's presentation is
   tracked under
   [Compact Term Exclusions and Ordering in the Picker](#6-compact-term-exclusions-and-ordering-in-the-picker).
   This item owns the backend meaning and the scale limit.

- **8. Finish the ontology constraint's identity: retire `sourceUri`, and backfill `iri` and
   `sourceSystem` onto what is already stored.** One item because they are one change seen from two
   ends — what a constraint should carry, and what the constraints already written carry.

   *The code half.* YAML names a BioPortal ontology by its acronym and states `sourceUri` only for an
   address outside BioPortal. Not every stored address is derivable. Two production templates address
   an ontology by its OBO PURL, which no acronym gives. What remains is the model marking `uri`
   required and the JSON Schema still carrying it. Retiring it needs those addresses given a home of
   their own or repaired, the model field made optional or the JSON side deriving it too, and the
   editor to stop writing it.

   *The data half.* A migration over published templates rather than a code change, and not required
   for function: tolerant readers already default a constraint with no `sourceSystem` or `iri` to
   BioPortal with acronym-derived resolution. `sourceSystem` is a no-op, since absent already means
   BioPortal everywhere it is read, the router included. `iri` — the canonical `sourceIri` — is the
   substantive part, and needs a tool that walks each stored template's controlled-term constraints,
   looks up the acronym's canonical IRI from the terminology catalog (`ontologyIri(acronym)`, the
   only place that mapping lives) and rewrites where derivable, leaving the rest to defaults. The
   value is self-description: a constraint carrying its canonical identity is immune to acronym
   ambiguity and to future cross-source resolution. Dry-run with zero mutations first, reporting
   coverage and the non-derivable acronyms, before any run against the live template store.

   The data half is a defect in stored artifacts rather than in code, so it is also a production
   patch item, under the production-data item on
   [BACKEND-ROADMAP.md](BACKEND-ROADMAP.md) — patch what is stored before
   requiring the new shape of anything that reads it.

- **9. Lookup-coverage tail (replace-BioPortal track, orthogonal to versioning).** Improve display for the
   ~200 IRI-fragment-only ontologies (measured 2026-08-03 against the served catalog: ~240 snapshots serve
   the IRI code as the label, less ~40 false positives whose local names are real words — PROVO, RDFS, …)
   where a real label is recoverable. Dominated by HOOM (135k, `HP:` codes), XREF-FUNDER-REG (45k, numeric),
   SCHEMA (SNOMED numeric), GALEN, ICD-O-3, MCCL, DERMLEX, HORD. *The 4 quality-deferred cases are resolved:*
   BSAO and EHDAA reclaimed (the extractor now treats obo2owl's `TEMP#is_a` — an OBO `relationship: is_a` —
   as subsumption, and EHDAA is configured as a `part_of` partonomy; re-ingested and re-allowlisted), DDSS
   was already healthy (807k labelled classes), and EO1 stays BioPortal-served (its SKOS source is broken —
   `skos:broader` values are string literals, not IRIs).

   **NCBITAXON identifier compatibility is a cutover prerequisite for serving it locally.** Existing
   templates and instances use BioPortal IRIs such as
   `http://purl.bioontology.org/ontology/NCBITAXON/561`, while the OBO snapshot uses
   `http://purl.obolibrary.org/obo/NCBITaxon_561`. Establish a source-backed mapping or ingest a
   compatible representation; numeric suffix equality alone is not verification. Keep NCBITAXON on
   BioPortal until class lookup, branch expansion, tree navigation and constraint membership preserve
   those existing identifiers together. Include the production-snapshot identifier inventory in
   regression acceptance, and define pinned-release behavior before re-enabling either local allowlist.
   The [cutover comparison](TERMINOLOGY-RUNBOOK.md#legacy-picker-cutover-comparison--2026-12-04)
   records the measured exposure and acceptance cases.

   **Catalog freshness must preserve the legacy picker's offered-term contract.** Retain upload-only
   submissions outside compatibility promotion and preserve explicit source provenance. Keep intended
   result additions explicit when assessing production cutover readiness.
   Preserve reviewed per-version identities in subsequent catalog merges and production promotion;
   require the identity-aware runtime alongside `snapshot_identity`, and gate historical pins.
   Resolve the source-comment display policy before declaring picker definition parity: TRANS
   ACAS, Community_Nurses and Family, like GEO's contiguous land mass, expose `rdfs:comment`
   through BioPortal's definition field while local search/details omit that text. Decide whether
   and where to expose these source annotations without treating every comment as a definition;
   retain the measured comparison flags until that policy is explicit. Reconcile the local stack's
   source/build mismatches before claiming a full-stack smoke pass. Preserve current DCAT 3 and
   official IDO coverage rather than substituting the older/ambiguous BioPortal candidates. Review
   BIBFRAME's publisher release, including its two retired title classes and misspelled class reference,
   before promotion. Schedule the verified local FLOPO candidate for staging acceptance (item 16).
   Treat BioPortal differences as diagnostic evidence, not a requirement to reproduce its behavior.
   Address the remaining catalog freshness/provenance gaps measured in the runbook; matching
   submission IDs alone do not prove extraction correctness. Define a refresh/fallback policy so
   BioPortal-backed Values search cannot offer terms that local detail and membership refuse as
   upstream releases advance. Preserve explicit version resolution when defining fallback; the
   existing global allowlists also gate pinned requests. Gate each subsequent promotion with the
   seven missing-class probes and paired membership checks in `cedar_picker_matrix.py`, plus probes
   appropriate to the newly promoted sources. The
   [promotion procedure](TERMINOLOGY-RUNBOOK.md#verified-snapshot-promotion-local--staging--production)
   records the comparison scope, measured gaps and deployment acceptance requirements.

   **Part of the tail was ours, found 2026-08-14.** An ontology can assert `rdfs:label ""` beside the
   real one, and both extractors ranked the blank literal like any other and kept whichever came
   first. A concept that lost the toss counted as unlabeled, so it drew the IRI-fragment fallback
   meant for genuinely unlabeled classes: ABD's "White pine blister rust" is stored, served and
   indexed as `?id=118`. The extractors now skip blank literals. A snapshot already written keeps
   the wrong label — a version id is a hash over `pref_label`, so correcting one in place would
   change the release's identity rather than repair it — so the repair is a re-ingest, which mints
   a new version id.

   *Repaired 2026-08-14* by re-ingesting the 161 candidate ontologies (160 succeeded, EMI skipped
   for want of a recorded source URL) and rebuilding their slice of the
   search index in 65 seconds. **The repair recovered 157 concepts across 23 ontologies**, measured
   by diffing each ontology's previous snapshot against its new one: ABD 32, ACGT-MO 24, NEMO 21,
   G-PROV 16, AERO 14, and a tail of one to seven apiece.

   The candidate list came from a proxy that overstated the problem by two orders of magnitude, and
   the proxy is worth naming so it is not reused: terms whose `pref_label` is a suffix of their own
   IRI, of which the index holds 795,379, with 45,230 also carrying another name. That catches every
   ontology that mints IRIs from labels — OCHV's 27,758, MEPO's 5,672 and GNO's 3,761 are all of
   that kind, and none of them was ever mislabeled. A defect of this shape can only be counted by
   comparing snapshots before and after, which is what the 157 is.

   **The signature that does count it, arrived at 2026-08-15 after three that do not:** a concept
   whose stored `pref_label` is none of the non-blank `rdfs:label` or `skos:prefLabel` values its
   source gave it. Not "the label equals its IRI fragment", which is every ontology that mints IRIs
   from labels — HOOM's 122,733 and MIDO's 41,558 are that, and correct. Not "a blank label sits
   beside a real one", which also catches a concept carrying two real labels. Not "the fallback
   fired while some non-blank label exists", which catches a concept whose only names are synonyms,
   for which the fallback is right. Swept over every current snapshot, the store holds **1,450 such
   concepts in 10 ontologies**, led by FAST-EVENT-SKOS (865), FAST-FORMGENRE (250) and
   FAST-GENREFORM (245).

   **Those are a second defect, not a remnant of this one.** FAST-EVENT-SKOS was re-ingested with
   the blank-literal fix and still stores `1055909` for a concept whose `rdfs:label` is
   "Peacekeeping forces". The SKOS extractor names a concept from `skos:prefLabel` alone
   (`RelationHierarchyExtractor.recordLabel`) while storing `rdfs:label` rows in the label table, so
   a SKOS vocabulary that names its concepts with `rdfs:label` gets no name at all and draws the
   IRI-fragment fallback. Fixing it is an extractor change and a re-ingest of those ten.

   **A fifth, fixed 2026-08-16, was not a label defect at all but read as one.** A hierarchy read
   from a snapshot took the first fifty children by IRI and sorted those fifty by label, so a large
   node's list was an arbitrary subset presented as the alphabetical head of its children. ABD's
   "Disease" has 280, and the fifty that came back skipped "African horse sickness" while showing
   "African swine fever" two rows below it — so pinning a release appeared to lose a term the
   release does hold. The current release is served by the search index, which orders by label and
   limits afterwards, so the two disagreed and only the pinned path was wrong. Ordering and limiting
   now happen in one query on both paths. The picker also states what a node is not showing; a
   capped list that looks complete is what turned this into a report of a lost selection.

   **A third, fixed in the extractors 2026-08-16 and awaiting a re-ingest.** 465 concepts in 36
   ontologies store a label running over several lines, led by BIBFRAME (214) and ABD (86). ABD
   packs a list into one `rdfs:label` literal beside the real name, and the extractor kept whichever
   came first, so a class asserting the plain label "Meningitis" was served, indexed and offered by
   the picker as "Bacterial meningitis Meningococcal meningitis Viral meningitis Fungal meningitis
   Parasitic meningitis Non infectious meningitis" — the entries run together, because a display
   collapses the line breaks.

   A fourth travels with it and is far more widespread: **9,044 labels carry leading or trailing
   whitespace**, led by METABUS (4,876), ONTOPSYCARE (1,296), FGNHNS (489) and JFO (486), with a
   long tail reaching NCIT's 12. Padding is invisible where it is served and significant where the
   label is compared, so it is a defect that only ever shows up as a false difference.

   Both are now one rule, in `Names`: a name is a single line of text, so a literal is reduced to
   its first non-blank line, trimmed, and the lines below it become names in their own right. Where
   a concept asserts both a plain label and a list, language decides first — BioPortal's choice of
   language must not shift — and the plain literal wins among equals. Nothing is invented and
   nothing is lost: each entry becomes findable on its own, where the run-on could only be matched
   by a query spanning two of them. Only the pick and the label table changed; the hierarchy did not.

   The repair is a re-ingest, for the same reason the blank-literal one was: a version id is a hash
   over `pref_label`, so correcting a label in place would change the release's identity rather than
   repair it.

   *Both repaired.* The 36 line-break ontologies on 2026-08-16, and the 69 holding a padded label on
   2026-08-17 — all 69 succeeded, 595,873 terms and 934,329 names reindexed in 55 seconds. Swept
   over the whole index afterwards, labels carrying a line break and labels carrying stray
   whitespace both stand at **zero**.
- **10. Term ordering in search: what BioPortal does, and what the local store can do instead
   (replace-BioPortal track).** Make ranking consistently aware of the matched name across the
   snapshot, index and cross-source merge paths. Snapshot synonym-only hits are still ordered by
   their preferred labels, and `Util.sortByClosestMatch` orders cross-source results by preferred
   label containment and Levenshtein distance (`SearchResultComparator`). Neither uses the matched
   synonym's quality or an ontology demand signal. The current per-store rules and remaining
   ontology-discovery ordering gap are recorded in [the runbook](TERMINOLOGY-RUNBOOK.md#checking-ontology-filter-completeness).

   Give ontology discovery's default relevance order a whole-word name-match tier before term-only
   matches. `disease ontology` should recognize the name `Human Disease Ontology`, without changing
   the separate `ontologyOrder: "matches"` contract that ranks narrowing choices by term count.

   BioPortal's model, documented only in its source, has two halves. Solr edismax field boosts — ids
   at `^100`, `prefLabelExact^90`, `prefLabel^70`, `synonymExact^50`, `synonym^10`, plus an additive
   `bq=idAcronymMatch:true^80` — and a multiplicative ontology-level prior, `boost=sum(ontologyRank,1)`,
   where `ontologyRank` is `0.5 × log10-normalised BioPortal page visits over a trailing 12 months
   + 0.5 × (1 if the ontology is in the UMLS group)`, recomputed by cron into Redis and pushed into the
   term index (`ontologies_api/helpers/search_helper.rb`, `ontologies_linked_data` `Ontology.rank`,
   `ncbo_cron/lib/ncbo_cron/ontology_rank.rb`). Neither the `/search` API documentation nor the 2025
   NAR BioPortal paper mentions any of it.

   Choose a demand signal before adding an ontology-level prior. The earlier ordering experiment
   found that ontology size, hierarchy depth, submission count and recency do not recover BioPortal's
   ordering among exact-label matches. Usage and UMLS membership influence that order, and licensed
   ontologies absent from the local store prevent exact reproduction even with the same prior.

   **What to do.** Implement the field half properly and make it synonym-aware: exact preferred label,
   then preferred label, then exact synonym, then synonym, each with a length norm, so a hit's *match
   reason* orders it rather than its preferred label's edit distance. Give the result a deterministic
   total order. Do not invent a structural prior — it is worse than none on the head of the list. If a
   prior is wanted it has to be a *demand* signal, the local analogue of page visits: per-ontology usage
   counts harvested from production templates with `ops/terminology/cedar_ontology_usage.py`, or per-term pick counts
   recorded at fill time. Two facts BioPortal's own prior uses are cheap to capture at ingest and worth
   storing either way: UMLS-group membership and the source's submission count.
- **11. Backfill releases for the ontologies templates actually constrain to.** *2026-08-15, three
   runs, 2,486 submissions ingested:* four recent releases apiece for the twelve mainstays
   (`ops/terminology/backfill-releases.sh`), then the next tier and the value-set collections, then every
   ontology under 50k classes (`ops/terminology/backfill-tail.sh`, 1,048 of them, 2,369 ok, 131 failed, 55 with
   no history to fetch). The store went from 1,343 snapshots to 2,460, and from 1,149 ontologies
   holding one release to **573**.

   *2026-08-16, the 50k–200k band:* those 30 ontologies, **77 submissions ingested**, 3 failed and 3
   with no history to fetch.

   *2026-08-16, depth rather than breadth:* four releases apiece exercises the release list and
   freeze, but not a term moving parents or being deprecated across years, and BioPortal holds 150
   submissions of NCIT alone. The store held four, all from 2026, so the release list had nothing
   interesting to show. Ingesting **19 NCIT releases, one per year from 2007 to 2026** (submissions
   146, 142, 140, 124, 112, 100, 86, 71, 58, 46, 42, 37, 23, 11, 9, 7, 5, 3, 1) gives the first
   history long enough for a term to visibly move between two pins. Run bulk drivers sequentially:
   each ingest holds an ontology in memory and shares the same BioPortal API quota.

   **The first four of those releases were ingested before the whitespace fix and the rest after**,
   because the ingest classpath was rebuilt under a running driver. NCIT holds 12 padded labels, so
   a diff across that boundary shows 12 label changes that never happened. The re-ingest the label
   fix already requires resolves it; until then, do not read a release diff spanning submission 124.
   The lesson generalises: **do not build into the ingest classpath while an ingest is running.**

   *2026-08-17, the 260k–400k band:* four releases apiece attempted for BERO, PR, RH-MESH and CCO —
   **9 ingested, 5 failed**, and the failures are the sources rather than the ingest: BERO's
   submission 1 is HTTP 404, PR's 93 dropped the connection mid-download, and CCO's 3, 4 and 5 are
   served as HTML rather than RDF (`Content is not allowed in prolog`). CCO's own count is unchanged
   at one release, its newest submission hashing to the snapshot already held — the same content
   under a second submission id, which is content identity working.

   What remains is the top of the range: DDSS 807k, GAZ 669k and NCBITAXON at 2.85M. Each needed its
   own heap and download timeout when first ingested — GAZ a 90-minute window, NCBITAXON 40g and 82
   minutes — so they want attention rather than an overnight queue.

   The 131 failures are informative rather than alarming: 31 produced 0 classes and the guard
   refused to overwrite a good snapshot, 17 were HTTP 404 on a submission BioPortal lists but will
   not serve, and the rest are old submissions that no longer parse.

- **12. Ingest ontologies from more sources.** *Shipped:* `--source url` (`DirectUrlSubmissionSource` —
   any URL) and `--source bioportal --base-url` (any OntoPortal instance: AgroPortal, EcoPortal, …).
   Proven across five serializations (RDF/XML, OBO, Turtle, gzipped OWL, SKOS) and nine authorities, with
   source-, serialization-, and host-independent content-hash identity confirmed on real data (BFO
   identical from OBO PURL `.owl`/`.obo` and AgroPortal REST; UNESCO identical from `.ttl`/`.rdf`). Running
   tally in the **Ingestion tracker (ongoing)** below; survey and method under
   [Ingesting from other repositories](#ingesting-from-other-repositories). A constraint that names one of these sources
   already resolves correctly (serve locally or report unavailable). *Version currency (done):* the served
   prod catalog's OBO ontologies were refreshed to their current OBO Foundry release via
   `ops/terminology/harvest-obo-ingest.sh` (155/158, 49 genuinely-newer refreshes — logged in the tracker), and GAZ
   ingested once its download timeout was raised to 90 min (commit `f66b1bb`), with NCBITaxon following on
   2026-08-06 (82 min at 40g, server stopped — a 3.7× expansion, see the tracker). *Remaining:*
   bulk-harvest OLS `fileLocation`s, and OGG, whose PURL still 404s upstream (the 2026-07-29 snapshot
   stands). Labelling the OntoPortal authority moved out of this item to item 3, where being a dependency
   of the version-aware search puts it.

   **Restore failed ontology refreshes.** Keep each current version available until its replacement
   passes the [searchable-release checks](TERMINOLOGY-RUNBOOK.md#searchable-release-refresh-workflow).
   Preserve historical pins and verify the new ingest event and indexed version in Monitoring.

   - **AAT** — Check [Getty’s data downloads](https://data.getty.edu/vocabularies/docs/#data-downloads)
     when the new bulk exports are available. Verify whether the Linked Art JSON-LD or CSV distribution
     preserves identifiers, multilingual labels and hierarchy before adapting the importer. The legacy
     ZIP endpoint times out.
   - **GEMET** — Retry the [EEA export](https://www.eionet.europa.eu/gemet/en/exports/rdf/) after
     the service disruption. Both the latest and versioned downloads returned HTTP 503. Verify a
     complete multilingual SKOS export before switching.
   - **CPONT** — Obtain a public release or authorized direct download from the publisher.
     Both the canonical OWL URL and the 2024-05-21 version IRI redirect to GitLab sign-in HTML
     with HTTP 200. The [OLS record](https://www.ebi.ac.uk/ols4/api/ontologies/cpont) lists 9,119
     terms. Check the actual file and content identity before recording a new ingest.
   - **PR direct transfer** — Resolve the repeated cutoff near 1 GiB with BioPortal. Confirm that
     the service returns actual file bytes for range requests before attempting resume. Compare a
     complete 1,279,414,670-byte submission 94 with the reviewed publisher file and retain distinct
     provenance for each source.

- **13. Remaining multilingual read-side options (deferred by decision).** Done and in the "Built" list:
   capture, serving (search recall, synonyms, `lang=<code>` on the class and integrated-search endpoints),
   and the label backfill — `--backfill-labels-from-raw` (re-extract from the retained local raw matched by
   `file_hash`, no version-id gate since labels key by IRI) added +5.6M labels across the served catalog.
   Residual data gap is item 16 (9 raw-less ontologies). Still open here, *by decision not blockers:*
   `lang=all` (the `{lang:value}` hash), `lang=` on the public `search`/tree output, and honoring the
   submission's `naturalLanguage` for the default (stays English-preferred).
- **14. Extend the value-constraint YAML to express a term's language.** A controlled-term constraint
   currently says nothing about language; a field always renders (and searches) labels in the served
   default. Add a key naming the language the field should present its terms in — `termLanguage`, or
   `termDefaultLanguage` if a field may hold values in several languages and the key only sets the default
   (name to be decided). On the read side it maps to the `lang=` the editor/CEE already sends to the
   terminology server (item 13); mostly a spec + editor addition, orthogonal to
   [the identity question](#4-is-the-content-identity-label-choice-correct). Once the key exists, the
   term picker sends its language as `lang`.
- **15. Name the title-less ontologies in the picker (low priority, cosmetic).** The ingest now takes an
   ontology's display name from BioPortal's metadata, then from its own `owl:Ontology` header title, then
   the acronym — and never downgrades a set name back to the acronym on re-ingest. That leaves the
   ontologies whose source declares no header title at all still showing the bare acronym in the picker:
   13 as of 2026-08-03 — VODANANIGERIA, MCHVODANATERMS, DSIP_FL_7, ETHANC, M4M-CHAR, OCDARREUSE, OCDARV1,
   OCDARWN, OCDARWNE, OCDO, RDL, REGN_BRO, STY1 (mostly VODAN/OCDAR/test/project artifacts). No automatic
   source exists, so each needs a hand-assigned title written to `ontology_source.name`. Cosmetic — the
   picker also shows the acronym — and cheap once the correct names are supplied; low priority.
- **16. Promote the reviewed FLOPO release with history and browse coverage intact.** Merge the
   local candidate into staging's own catalog baseline, retain its historical snapshots and the
   RO/TRANS per-version identities, rebuild the FLOPO index slice, and verify indexed/snapshot search,
   browse, selection and old-version pins. Use the exact source/content/hierarchy review and bundle
   in the [December 5 assessment](TERMINOLOGY-RUNBOOK.md#held-releases-and-provider-exceptions-local-review-2026-12-05).
   Keep imported-identifier retirements explicit in the comparison report; do not force the new
   source to match BioPortal counts or the old root count. Production promotion remains a separate
   decision after staging acceptance.

- **17. Reingest all caDSR CDEs using first-class CEDAR value constraints.** Schedule this after
   reusable definitions and exact field bindings pass whole-stack acceptance. All caDSR CDEs in
   CEDAR come from the scripted import. Update [cedar-cadsr-tools](https://github.com/metadatacenter/cedar-cadsr-tools)
   as a separate work package. Generate shared definitions directly from the caDSR export.
   Remove OWL dependencies, ontology generation, upload and reload actions, BioPortal credentials
   and lookups from ingestion, including indirect form lookups. Verify with only the export and
   CEDAR accessible. Preserve permissible codes separately from labels and related concept IRIs.
   Reconcile historical answer IDs using the existing domain and value mapping.
   Rerun the full import, including unchanged CDEs and non-enumerated domains. Account for every
   imported CDE by caDSR public ID and version. Check the new mapping even when the source hash matches.

   Map each supported value domain by its own public ID and version to a published `value-constraint`
   revision. Reuse that revision across CDE fields sharing the domain. Bind fields by exact CEDAR ID
   and version. Preserve field identities, wording, categories, permissible values and codes, numeric
   bounds, units and text rules. Report unsupported mappings and retain the existing rules. Keep
   legacy `CADSR-VS` references resolvable in existing templates and leave saved records unchanged.

   Rehearse the full import on staging. Reconcile the source and destination inventories, compare
   effective rules and validate existing answers. Review missing or retired CDEs separately from
   conversion failures. A second run on identical input must create no duplicate artifacts or
   revisions. Repeat the verified import for the production catalog.

### Open Questions (Authorities That Don't Fit the Version Model)

- **18. ORCID / ROR / RRID (and DOI): not versionable per se.** A constraint names the *authority*; the
   value is a stable identifier captured in the instance — no snapshot, no current-version. The spec
   already covers the shape (`sourceSystem` set, `version` omitted). Open question: how the editor and
   instance model represent authority-typed, value-captured, unversioned fields distinctly from a
   versioned controlled term. (The instance is where these land — see
   [Instance-level version capture](#5-instance-level-version-capture-design-decision-documented).)
- **19. Extend targeted EPA PFAS coverage when the study requires it.** Reconcile SRS's draft Method
   1633 list with the final EPA Method 1633A analyte panel before offering it. Assess further panels
   individually rather than exposing the full CompTox list catalog. Define a reviewed refresh policy
   and a membership-change report before automating updates; preserve published template pins and
   distinguish a CEDAR retrieval date from an EPA release. Operational details for importing method
   lists are in [the versioning runbook](./TERMINOLOGY-RUNBOOK.md#targeted-epa-pfas-value-sets).
- **20. Cache the CompTox substance registry locally (bridge server, infra).** On every start the bridge
   server rebuilds its registry by fetching roughly 14,700 substances from the external CompTox API in
   batches of a thousand, holding the result in a `ConcurrentHashMap` that dies with the process
   (`SubstanceRegistry`, driven by the `Managed` `SubstanceRegistryLoader`). Three costs follow: the load
   takes around ninety seconds, during which `/healthcheck` returns 500 and every redeploy shows the
   service as UNHEALTHY; startup depends on a third party being reachable and on the API key being valid
   at that moment; and each restart re-fetches a slowly-changing reference dataset. Persist it instead,
   refreshing on a schedule or when the local copy is stale rather than on every boot, so the server
   serves from the cache immediately. SQLite fits and is already in the stack (`org.xerial:sqlite-jdbc`,
   pinned in `cedar-parent` for the terminology local store). Split readiness from liveness in the health
   check alongside, so a warming server reports as such rather than as failed. Related to item 19: both
   concern how CompTox content enters and is held by the stack.

- **21. Make a missing catalog say so, instead of reporting a store that serves nothing.** The server
   does not check that the catalog file is there. `CatalogStore.openFile` hands the path straight to
   the SQLite driver, so a path into a directory that exists but holds no catalog creates the file,
   `initSchema` builds the tables, and startup logs the store *enabled* for its full allowlist while
   holding nothing. Every lookup then finds the ontology unavailable and proxies, so with fallback on
   it looks like a working store and behaves like BioPortal; under `localOnly` it would refuse
   everything while claiming to be ready. A path into a *missing* directory is the well-behaved case:
   opening fails, the failure is caught, and the server logs an error and serves via BioPortal.
   Measured on 2026-08-12 across all three shapes. Check the file exists and carries the schema before
   opening it, and log the store as enabled only once it can name what it serves.

## The Picker, the Designer and Cutover

The numbered items continue here: the work that
remains on the surface an author authors a versioned constraint through, on the server behind it,
and on retiring what it replaces.

### The Template Designer

Later work, and deliberately after the component stands on its own. Embedding turns every open
question about the picker into a question about the Workbench as well, and none of the three items
here can be finished without the component being finished first.

- **22. Make the overlay behave in a host's own layers.** The designer's overlay is a modal now —
   focus moves in when it opens, Tab and Shift+Tab cannot leave it, and Escape closes it and gives
   focus back to the button that opened it, all asserted against the real picker. What that leaves is
   the part only a host can answer: `z-index: 50` inside a shadow root is a bet about a page nobody
   has seen, and an embedder whose own layers sit above it gets a dialog behind its chrome. Escape
   also closes without asking, which is wrong for an author midway through choosing constraints.

- **23. Show the pinned version in the field's configuration panel.** The panel already lists
   everything constraining a field, one repeat per kind over `_valueConstraints`, and it keeps
   that job — the picker adds one constraint and closes, as it does today. What the panel does not
   show is the version, which becomes visible state the moment constraints can be pinned: a field
   constrained to two branches of DOID at different versions looks identical there to one pinned
   at neither.
- **24. Order across ontologies (core shipped; follow-ups in items 33–37).** *Shipped 2026-12-11:*
   additive signal, prefix, and prior tables in `catalog.sqlite` (`ontology_signal`,
   `ontology_base_prefix`, `ontology_prior`, `signal_fetch_run`), populated by
   `RefreshRankingSignalsJob` from BioPortal trailing 24-month `/analytics`, OBO Foundry registry +
   Dashboard metrics, snapshot-intrinsic structure/definitions, and CEDAR usage counts weighted at
   `0.0`. Terms folds rank by defining-ontology match, `prior + 0.12 * has_def`, and inter-label
   consensus tie-breaking (`COUNT(DISTINCT t.acronym) DESC`); Branches folds add a capped
   logarithmic breadth bonus (`0.15 * min(1, log10(descendants)/3)`, `0.06` definition bonus) and
   `descendantCount DESC` polyhierarchy tie-breaking; the Ontologies tab uses `OntologyRankingComparator`
   (exact-acronym tier, prior-ranked prefix tier, native-adjusted BM25 + whole-word title boost
   multiplied by `0.25 + 0.75 * prior`); CETP adds a minimal narrowing sort control
   (`Most matches | Recommended | A–Z`), dim `· imported` provenance cues on non-defining fold rows,
   and fire-and-forget shadow telemetry to `POST /search/selections` (`telemetry.sqlite`, WAL mode).
   Operational procedures live in
   [Ontology Ranking Signals and Shadow Telemetry](TERMINOLOGY-RUNBOOK.md#ontology-ranking-signals-and-shadow-telemetry).
   See items 33–35 for calibration and preferences and [Term Ranking](#term-ranking) for source quality.
- **25. Proxy the ontologies the store cannot hold.** `proxied` is a designed state the server never
    produces: a source not served locally is reported unavailable, including the UMLS-licensed
    ones — SNOMEDCT, MEDDRA, RCD, ICPC2P — that BioPortal could answer for at latest. Reporting
    them as proxied while returning none of their terms would be the silent wrong answer this
    endpoint exists to prevent, so the state waits until something fills it.
- **26. Fill in the definitions the backfill could not reach.** *Built 2026-08-17:* definitions are
    captured at ingest under four standard properties and the two NCIT mints for itself, held in a
    table beside the labels and **outside content identity** — a test asserts that a snapshot with
    definitions and one without hash identically, which is what keeps 2,635 pins meaning what they
    meant. The index carries the one definition a row shows (English first, a definition proper
    ahead of an alternative reading) and migrates itself rather than needing a full rebuild. The
    picker leads the panel with it. `--backfill-definitions-from-raw` fills snapshots already
    written from the raw each was built from, so nothing is re-downloaded.

    *What remains is the reach of that backfill.* Run over DOID, GENEPIO and BAO it added **36,581
    definitions across 9 snapshots**, and left **11 with no matching raw**. That matters more than
    the count suggests: the raw retained is the raw of *some* snapshot, not necessarily the current
    one. GENEPIO's definitions landed on `5f2f174ffcf7` while the index serves `ea798c755474`, so
    its three "disease" rows — the case that motivated this — still show none. The fallback is the
    source-refetch path `--backfill-labels` already uses; without it, an ontology whose current
    snapshot has no retained raw stays undefined until its next ingest.

- **27. Keep the index fresh.** A re-ingest moves an ontology's current version and the index does
    not follow until `SearchIndexJob` runs again. It is incremental and takes seconds for a few
    ontologies, but nothing runs it, and an index behind the catalog reports the version it holds
    rather than the one that exists — correctly, and confusingly. Decide what triggers a rebuild.

- **28. One release, one identity — the remaining ways an extraction can diverge from itself.**
    *Fixed 2026-08-21:* a class asserting several `IAO:0100001` replacements had one of them chosen by
    axiom iteration order, so identical bytes extracted twice produced different `replaced_by` values
    and different content hashes. ICTV surfaced it — 19 of its retired virus names name more than one
    successor, and its two snapshots agreed on every concept, edge, relation and label while disagreeing
    on identity. The smallest asserted value now wins, with a test that extracts one ontology four times
    and asserts a single hash. *Open:* nothing else in the extractors is known to depend on iteration
    order, and nothing checks. Content identity is what pinning, freeze-on-publish and cross-source
    dedup all rest on, so it deserves a standing guard rather than a fix per instance found: extract a
    handful of representative ontologies twice in the suite and assert the hashes match. Worth auditing
    the other single-valued fields chosen from a multi-valued annotation the same way.

- **29. Select historical releases and budget retention.** Decide how many intervening releases
    to acquire for rapidly changing sources and which unpinned snapshots to keep. Extend discovery
    to additional OntoPortals. Automate archival of superseded staging evidence only after checking catalog
    references, active approvals, historical pins and review requirements.
    See [Keeping Up With Sources That Move](#keeping-up-with-sources-that-move).

### Cutover

- **30. Ship behind a flag for one release, then delete what it replaces.** The new component is the
    default from the day it lands, with the old picker reachable behind a flag so a blocking gap
    found in real use has a way back. The AngularJS directives, controllers and templates under
    `cedar-template-editor/app/scripts/controlled-term/` come out the release after, together with
    the flag — carrying both indefinitely means two pickers writing constraints in two ways, which
    is worse than either. Set the date the old one goes when the flag goes in, rather than leaving
    it to be noticed.

### Shared resource resolution

- **31. Unify resource-reference validation with the CEDAR constraint model.** Define the reduced
    identity projection used by resource lookup directly from the core constraint vocabulary, instead
    of maintaining its reference schema independently. Preserve existing YAML `values` and JSON
    `_valueConstraints` compatibility, with labels, depth and selection rules remaining in core
    constraints. Keep Java and TypeScript readers and validators aligned. Do not add another version
    category or provider-specific link keywords.

- **32. Measure public link freshness at scale.** Check revision negotiation and 304
    responses through deployed proxies. Measure requests and latency when reopening
    large artifacts with mixed providers and multiple pins. Decide when separate embedded
    fields should share polls without crossing access contexts. Review reuse in
    consumers outside CEE, especially where several providers or releases could describe
    the same identifier. Preserve that ambiguity, the stored label and the original
    selection. Decide separately whether a CEDAR-hosted fallback landing page is useful.
    See [resource descriptions and public links](./TERMINOLOGY-RUNBOOK.md#resource-descriptions-and-public-links).

### Ontology Ranking & Telemetry

Remaining ranking work after the initial Terms, Branches, Ontologies, minimal CETP UI, and shadow
telemetry rollout (item 24):

- **33. Empty-query catalog browse and multi-authority calibration.** Revisit
    `CatalogStore.listOntologies()` (`ORDER BY acronym`): keep `A–Z` available for known-acronym
    lookup, and evaluate a `Recommended / Popular` default or toggle when browsing the full catalog.
    Verify with configured API keys whether `https://data.agroportal.eu/analytics` and
    `https://data.ecoportal.lifewatch.eu/analytics` return populated monthly counts. Once multiple
    populated authorities run side by side (`bioportal`, `agroportal`, `ecoportal`, `obofoundry`),
    inspect whether within-authority normalization leaves systematic imbalances and experiment with
    Reciprocal Rank Fusion (`sum(w_r / (60 + rank_r))`) across heterogeneous signal lists if needed.
    Add Bioregistry cross-walking and/or capture `rdfs:isDefinedBy` at snapshot extraction time only
    if error analysis shows meaningful gaps in `ontology_base_prefix` or cross-source IRI linkage.

- **34. Host-configured ontology preferences in CETP.** Because CETP embeds into different domain
    portals (clinical, HuBMAP, agricultural, etc.), allow the host application to pass an optional
    list of preferred/boosted sources through CETP and `SearchRequest` so domain context can cleanly
    override global priors without maintaining per-host server weight tables. Start with a silent
    boost (keeping CETP's minimal look) and add a subtle marker only if hosts ask for one.

- **35. Evaluate and enable CEDAR's own usage signals (`w_cedar > 0`).** Once
    `cedar_template_count`, `cedar_author_count`, and shadow-logged `POST /search/selections`
    (`telemetry.sqlite` → `cedar_pick_count`) reach sufficient coverage, run an offline calibration
    pass comparing CEDAR signals against external analytics and the golden evaluation suites
    (`tools/ranking/eval_ranking.py`, `tools/ranking/eval_ontology_ranking.py`). Use stored
    `shownRank` (and unnarrowed / pre-ranking baselines) to adjust for position bias (e.g., inverse
    propensity weighting) before treating selection counts as relevance labels, and monitor
    concentration / Gini metrics to avoid locking in a Matthew effect. Ramp `w_cedar` above `0.0`
    conservatively under a bumped `formula_version`, keeping external adoption and snapshot-intrinsic
    hygiene in the blend for cold-start ontologies and newly added authorities.

### Term Ranking

- **36. Resolve gaps in indexed definitions.** Prioritise the 82 sources referenced by CEDAR
    among the 460 with no indexed definitions in the 12 December 2026 audit. Start with
    NCBITAXON, ICD10CM and CEDARVS. Distinguish missing publisher text from unavailable
    originals, unsupported formats, extraction errors and stale indexes. Check each candidate
    definition against the exact release and concept IRI. Exclude repeated labels, placeholders
    and editorial notes. Follow the [backfill and verification procedure](TERMINOLOGY-RUNBOOK.md#safe-signal-refresh-and-prior-materialization)
    and verify that the picker displays the selected text and older pins remain unchanged.

- **37. Verify publisher status and resolve conflicting M4M identifiers.** Seek explicit
    status evidence for the 58 BioPortal sources with unknown status. Start with the seven
    referenced by CEDAR — COGPO, ACGT-MO, BRO, BP, MCBCC, PMA and RNPRIO. Record the
    publisher submission ID with each confirmed status. Leave blank responses and missing
    submissions unknown so they cannot trigger a retirement penalty.

    Ask the GFF-M4M and M4M-CHAR publishers to clarify ownership of the 416 shared IRIs,
    415 of which have conflicting labels. Keep source, release and IRI together. Verify
    that source filters and version pins resolve `http://purl.org/m4m/1000` to “institution”
    in GFF-M4M and “project descriptor” in M4M-CHAR. A catalog containing only one
    of these sources must still leave ownership of the shared identifiers unknown.

### Performance

Prioritise how quickly the terminology picker shows useful suggestions as the user types.
Measure server time from request receipt to response completion. Measure both picker targets
from the last keystroke, including debounce, network transfer and rendering.

| Search completion milestone | Latency target |
| --- | ---: |
| Typical queries on the server, median | <50 ms |
| Broad queries such as `cell` on the server, median | <100 ms |
| Server completion across a representative query mix, 95th percentile | <150 ms |
| First useful suggestions visible in the picker | <250 ms |
| Full results page visible with counts | <500 ms |

The 250 ms debounce alone consumes the first-suggestion budget. Keep it unchanged while
testing the backend, then evaluate it separately against the picker targets and request volume.

- **38. Evaluate interactive typing under load.** Pair the [controlled picker builds](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs)
    with server timings and CPU counters for simultaneous users. Measure how much work
    continues after a cancellation. Compare burst, paste and deletion sequences on real
    releases in all three browsers with representative network delays. Rotate the builds
    and collect enough independent sessions for a credible 95th percentile. Decide on
    a delay policy using request amplification, stale responses and visibility budgets.

- **39. Protect search relevance.** Determine which non-OBO compact forms have an
    authoritative, release-specific expansion. Test conflicting prefix claims and avoid
    assigning an owner from a matching suffix. Extend the
    [completion controls](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) with
    independently reviewed tasks across communities. Compare a proposed fast path against
    full search for missed targets, preferred ordering, group rank and within-group position.

- **40. Determine where short-query indexes pay off.** Measure changes in
    `terminology.search.pinnedLabels` counters (`one`, `two`, `three`, `longer`) over a
    representative period, excluding test traffic and accounting for restarts. Extend
    the [paired snapshot trial](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) to multiple
    releases with dense synonyms, large taxonomies, cold opens and concurrent reads.
    Investigate fallbacks when few branches match, and compare incremental disk and
    rebuild costs to the measured short-query savings before selecting releases.

- **41. Test index maintenance and historical growth.** Model a tenfold increase in stored
    versions while keeping the current corpus roughly stable. Measure catalog latency, cold
    historical lookups, storage, backup and restore time. Compare incremental grouping-key
    maintenance with offline rebuilds across representative ontology replacements. Measure
    write costs and full refresh throughput, then verify pins and results against the same
    corpus using the [index rebuild benchmark](TERMINOLOGY-RUNBOOK.md#index-rebuild-performance).

- **42. Assess sharing work across different pages.** Measure how frequently requests
    for the same query and scope overlap at different offsets in ordinary use. Use the
    [offline and HTTP controls](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) to estimate
    avoidable CPU at that frequency. Test whether sharing grouping work across
    offsets is worthwhile at the observed concurrency. Preserve ranking, group membership,
    counts, page boundaries, pins and field constraints.

### Value Constraints & FHIR-Grade Capabilities

#### FHIR implementation priorities

Use the [pinned coverage experiment](TERMINOLOGY-RUNBOOK.md#fhir-coverage-experiment) to
prioritize R50 work. Track three outcomes separately for each canonical URL and business
version. Can both models preserve the rule? Does it yield the publisher's members on the same
releases? Can CEDAR export the complete FHIR resource? The [coverage study](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/020-fhir-coverage.md)
and [capability matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md)
give the method and limits.

For rule preservation, use **1,880 of 2,188 (85.9%)** as the experimental baseline with
reversible test identifiers. Track the 166 conditional branch cases, 135 unsupported definitions
and seven reader refusals separately. Require a production mapping and independent membership
checks before counting any of these as operationally supported. Report the implementation guides
separately because the flat baseline there is only **38 of 84**.

Work in the following order. The counts overlap across features. Each projected gain assumes
the necessary terminology releases can be resolved.

| Implementation order | Next decision and acceptance check |
| --- | --- |
| Code system identity and releases (items 1 and 49) | Replace test IRIs with reversible system, version and code mappings. Resolve missing packaged sources for 343 flat definitions. Test all 13 definitions that pin a source release, including 11 blocked only by that pin. Handle seven rejected `system\|version` URIs and two relative identifiers without losing version or scope. |
| Hierarchy semantics (item 44) | Require search, browse and validation to agree on the root. Test 166 inclusive cases, 15 strict or mixed cases and 23 root-only exclusions. The projected ceiling from this change alone is **2,084 of 2,188 (95.2%)** for rules. Rewrite subtraction as strict descendants only when no other operand can admit the root. |
| Composition (item 43) | Prioritize the 32 definitions blocked only by references. Test all 41 referencing definitions, 33 with subtraction and nine with intersections. Detect missing and cyclic dependencies and preserve the scope of each operation. |
| Property filters (item 44) | Cover the 36 definitions with other filter operators, starting with the 26 blocked by those filters alone. Exercise combined LOINC predicates and exclusions. |
| Selection policy (items 44 and 52) | Preserve the 858 exact matches among 866 comparable HL7 expansions and explain the eight differences. Test both the 178 extra flagged occurrences and the 38 flagged occurrences HL7 retained before adopting any removal policy. |
| Provenance and archival expansions (items 5, 45 and 48) | Close the native resource gap across all 2,188 definitions. Preserve publisher, attribution, designations, external versions and expansion parameters. Use the 38 of 215 comparable R4/R5 pairs with unchanged rules but changed members to test release pinning and archival replay. |
| Operational verification (item 52) | Seek matched independent expansions for the 1,322 untested definitions. Report unresolved cases and evaluate authorized VSAC collections separately from teaching examples. |

#### Implementation tasks

- **43. Ship coded set composition (`intersection`, `reference`, field-wide `exclude`).**
    Implement the drafted composition contract (`cedar-test-artifacts/contracts/value-constraints/composition/`)
    across Java and TypeScript model libraries, validation, and `cedar-terminology-server`
    (`integrated-search`, `integrated-retrieve`, `validate-term`) for both standalone definitions and
    inline controlled-term fields. Require explicit caller verification of operator support before
    dispatching composite rules so older servers never silently degrade an intersection or exclusion
    to a union. See section 2 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#2-coded-selection--set-composition-compose).

- **44. Add explicit branch-root, traversal-relation, `includeInactive`, and property-filter semantics.**
    Resolve the retrieval-versus-verification root split by making branch-root and traversal operators
    explicit in coded rules (`is-a` root-inclusive, `descendent-of` strict, `child-of`,
    `descendent-leaf`, plus non-`is_a` relations such as `part_of`). Add an explicit `includeInactive`
    membership rule enforced uniformly across search, retrieval, expansion, and validation (rather than
    ranking alone). Extend `CodedRules` and the terminology store to support property-based intensional
    filters (`=`, `in`, `not-in`, `regex`, `exists`, LOINC axes, OBO `inSubset`/slims) and a transitive
    `lockedDate` for as-of-date evaluation across composed graphs. See section 2 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#2-coded-selection--set-composition-compose).

- **45. Expose first-class expansions, archival snapshots, semantic diffing, and `$subsumes`.**
    Promote `ConstraintEvaluator` into terminology/resource endpoints for bounded live expansion
    (`$expand`-style parameters: `activeOnly`, `displayLanguage`, `includeRoot`, filter, paging) and
    release/version semantic diffing (`added`, `removed`, `labelsChanged`, `pathsChanged`,
    `metadataChanged`). Support persisted, self-contained archival expansion snapshots (members,
    parameters, provenance, `inactive`, and non-selectable `abstract` grouping flags) for long-term
    longitudinal reproducibility without live terminology lookups, alongside an explicit `$subsumes`
    check. See section 3 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#3-expansions-validation--terminology-operations).

- **46. Extend field binding semantics: binding strength, null flavors, local narrowing, and upgrade workflows.**
    Extend `_valueConstraintRef` / `constraint` with FHIR-style binding strength (`required`,
    `extensible`, `preferred`, `example`) so fields can accept out-of-set ontology terms or free text
    with explicit policy when a curated vocabulary lags behind new concepts. Separate orthogonal
    null-flavor / data-absent-reason policies (`Unknown`, `Not Applicable`, `Not Reported`, `< LOD`)
    so they attach cleanly to coded, numeric, temporal, and duration fields without polluting domain
    value sets. Add controlled local narrowing (e.g., tightening bounds on a shared numeric domain),
    R5-style additional bindings (`starter`/`candidate` UI subsets), and impact-previewed assisted
    rebinding across consuming templates. Complements instance-level provenance in item 5. See
    section 4 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#4-field-binding-semantics-elementdefinitionbinding).

- **47. Expand non-coded and hybrid value domains.**
    Add standalone literal enumerations (`values: [{label}]`) alongside structured permissible-value
    semantics (code, display, definition, concept meaning, and ordinal score for caDSR/CDISC/Likert
    scales). Upgrade numeric constraints with UCUM/QUDT-backed units, allowed unit sets, exclusive
    bounds (`>` / `<`), and `step`/`multipleOf`. Add `min`/`max` and relative bounds to temporal
    constraints, registry-aware open-authority identifier constraints (DOI, ORCID, ROR, RRID, CURIEs;
    building on item 18), and hybrid/union domains (e.g., `xsd:decimal` or coded qualifier). See
    section 5 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#5-non-coded--hybrid-value-domains-beyond-fhir-valueset).

- **48. Add governance metadata, deprecation lifecycle, and contextual designations.**
    Adopt the [common RDF-based provenance model for all CEDAR artifacts](BACKEND-ROADMAP.md#shared-artifact-provenance)
    for value constraints. Reuse ORCID, ROR and RRID lookup for contributors, organizations and
    research resources. Preserve these identities and their roles in FHIR exchange through
    references, extensions or linked `Provenance` records where the base `ValueSet` carries only
    a name or contact details.
    Extend `ValueConstraintArtifact` beyond `draft`/`published` with `deprecated`/`retired` status,
    `replacedBy: {id, version}`, structured change rationale / release notes, `steward`/`publisher`
    (distinct from technical owner), `purpose`, `license`/`copyright` (required for SNOMED/LOINC/BioPortal
    redistribution), maturity/endorsement markers, and typed multi-identifiers (FHIR canonical URL,
    VSAC OID, caDSR Public ID). Support context-specific multilingual designations per constraint
    member alongside `termLanguage` (item 14). See sections 1 and 3 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#1-identity-lifecycle--governance).

- **49. Build canonical `CodeSystem` mapping, FHIR/BioPortal exchange, and `ConceptMap` crosswalks.**
    Maintain an authoritative registry mapping CEDAR/BioPortal term IRIs to canonical FHIR
    `(system URI, version, code)` tuples (using captured snapshot notations from item 1 where declared). Implement lossless FHIR R4/R5 `ValueSet` import/export and a
    FHIR-compatible terminology API facade (`$expand`, `$validate-code`, `$subsumes`) so external NIH
    tools can consume CEDAR-authored constraints directly. Add bidirectional publication/sync of
    published `value-constraint` artifacts to BioPortal (with licensing, documentation, and version
    metadata), and introduce first-class crosswalks (FHIR `ConceptMap` / SSSOM) for v1 → v2 migration
    and cross-study harmonization. See section 6 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#6-discovery-crosswalks--interoperability).

- **50. Enable content- and similarity-based value-constraint discovery.**
    Promote the explicit-answer `[pv]` OpenSearch projection (validated offline in
    [finding 017](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/017-constraint-search.md))
    into live permission-scoped constraint search. Extend discovery with exact/subset/Jaccard set
    overlap, numeric range and unit matching, ontology-branch overlap, and empirical template-reuse
    ranking derived from the authoritative dependency graph. See section 6 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#6-discovery-crosswalks--interoperability).

- **51. Build collaborative value-constraint authoring, review, and promotion UI.**
    Once the composition, governance, and expansion/diff contracts stabilize, deliver dedicated
    Workspace authoring tools for creating, versioning, semantically diffing, deprecating, and
    promoting inline field rules into standalone `value-constraint` artifacts with multi-role
    steward/curator review workflows, while keeping CED, CEE, and CETP lean per
    [TERMINOLOGY-LESSONS.md](TERMINOLOGY-LESSONS.md). See section 6 of the
    [feature matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md#6-discovery-crosswalks--interoperability).

## Research and analytics

- **52. Verify published FHIR ValueSets through the production import and export path.**
  Replace the [coverage experiment's](TERMINOLOGY-RUNBOOK.md#fhir-coverage-experiment) test
  identifiers with authoritative CodeSystem and release mappings. Test publication, retrieval,
  validation and export in both models. Verify external versions, governance, designations and
  source pins independently of membership. Require an explicit verdict for unsupported rules.

  Compare root inclusion and selection policy with an independent FHIR service on the same
  releases, including HPO and Sequence Ontology. Resolve the differences involving retired,
  deprecated and non-selectable concepts without removing codes a publisher includes. Add
  matched reference expansions for untested definitions and report partial and unresolved cases
  separately. Repeat the paired R4/R5 comparison after each mapping change. Keep authorized VSAC
  data and confirmed operational uses separate from published examples.


See [terminology lessons](TERMINOLOGY-LESSONS.md) and the private
[research notebook](https://github.com/metadatacenter/cedar-research/tree/develop/research)
for the lessons retained from the December 2026 investigations before proposing new
R50 terminology or value-set experiments.

## The Search API

The request and response shapes of `POST /search` and `GET /search/hierarchy`, the endpoints the
picker is built against, keyed to the versioned value-constraint naming.

`POST /search` on the terminology server: search the vocabulary corpus at a named version or
the current one, across the kinds a controlled-term field can be constrained to, in one call.

It exists because `/bioportal/search` takes no version. An author who pins a constraint to an
older ontology and then searches is searching the current one, and can select a term the pinned
version does not contain — which manufactures the irreproducibility the versioning work removes.
`integrated-search` is version-aware and answers the other half of the question: given a
constraint, what may fill it. This answers the authoring half.

Why it is being built and how it is sequenced are the numbered items above.

### Naming

Every key naming a source, a term or a version is the key the versioned value-constraint
specification uses — `type`, `sourceSystem`, `sourceAcronym`, `sourceName`, `sourceIri`,
`termIri`, `termLabel`, `termType`, `termBaseIri`, `termBaseLabel`, `termCount`, and the
`version` object with `id`, `effectiveDate` and `declaredVersion`.

This is not tidiness. **A hit is a constraint entry plus the evidence for choosing it.** Take a
class hit, drop the evidence, add the version from the envelope, and the result is the entry
that goes into the template. Any renaming between the two would be a translation layer with
nothing to translate, and translation layers are where a `label` quietly becomes a `prefLabel`.

The specification is at
[Versioned value constraints](https://metadatacenter.readthedocs.io/en/latest/yaml-spec/appendices/versioned-value-constraints/).
Note the four constraint types are `ontology`, `branch`, `class` and `valueSet` — so the picker's
"terms" tab searches for `class` entries, and its tabs are the constraint types rather than a
vocabulary of their own.

### The Request

```json
POST /search
{
  "query": "melanoma",
  "types": ["ontology", "branch", "class", "valueSet"],
  "sources": [
    { "sourceSystem": "bioportal", "sourceAcronym": "DOID", "version": { "id": "63ef56df1a…" } },
    { "sourceAcronym": "NCIT" },
    { "sourceSystem": "agroportal", "sourceAcronym": "AGROVOC" }
  ],
  "lang": "fr",
  "limit": 20
}
```

A request pages each type's block by `limit` and `offset`: a limit of 100 when none is sent, and
at most 500. The picker sends an `offset` only past the first page, so this request asks for the
first twenty. Each block of the answer states the page it holds by `limit` and `offset` in its
`request`, and by `currentOffset`, which the example below leaves out.

A source may be named once. A hit carries the addressing pair and no version of its own, so the
same acronym at two versions would leave every hit from it unable to say which one answered; the
request is refused rather than collapsed.

`sources` does two jobs at once, which is why it is one list rather than a scope and a pin. It
narrows the search to the named sources, and it says which version each is searched at. Omit it
and the whole served corpus is searched at latest, through the index described below. Omit
`version` on an entry, or write
`"version": "latest"`, and that source is searched at latest — the same spelling the constraint
spec uses for an unpinned entry.

**An acronym only means something inside a system.** `sourceSystem` and `sourceAcronym` are the
pair that addresses a source, and BioPortal is one system among several: the store ingests from
any OntoPortal instance, from OBO PURLs and from any URL. An absent or blank `sourceSystem`
means BioPortal, which is both the constraint spec's default and what
`RoutingTerminologyService` already implements.

`types` omitted means all four. `lang` is the preferred display language and does not narrow the
search: recall already spans every language and synonym the store holds, and `lang` chooses which
label comes back.

Paging applies to every type in the request, which is what makes one call answer four tabs. To
page inside one tab, ask for that type alone.

### The Response

```json
{
  "query": "melanoma",
  "sources": [ … ],
  "results": {
    "ontology": { "totalCount": 0,    "countCapped": false, "collection": [] },
    "branch":   { "totalCount": 412,  "countCapped": false, "collection": [ … ] },
    "class":    { "totalCount": 9572, "countCapped": false, "collection": [ … ] },
    "valueSet": { "totalCount": 13,   "countCapped": false, "collection": [ … ] }
  }
}
```

`countCapped` distinguishes a count from a ceiling. When it is true, `totalCount` is the cap
rather than the number of matches, and a client that renders it as an exact figure is lying on
the server's behalf.

### `GET /search/hierarchy` — Where a Term Sits

A search names a term. Whether it is the right term is a question about its neighbourhood, and a
label cannot answer it: ACESO labels a class "Disease" three times over, once per vocabulary it
merges, and the three are told apart by what is above them and nothing else.

```
GET /search/hierarchy?source_acronym=DOID&term_iri=http://purl.obolibrary.org/obo/DOID_1909
```

```json
{
  "sourceSystem": "bioportal",
  "sourceAcronym": "DOID",
  "source": { "…": "the same source block a search returns" },
  "path": [
    { "termIri": "http://purl.obolibrary.org/obo/DOID_4", "termLabel": "disease" },
    { "termIri": "http://purl.obolibrary.org/obo/DOID_14566", "termLabel": "disease of cellular proliferation" },
    { "termIri": "http://purl.obolibrary.org/obo/DOID_162", "termLabel": "cancer" },
    { "termIri": "http://purl.obolibrary.org/obo/DOID_0050687", "termLabel": "cell type cancer" }
  ],
  "termIri": "http://purl.obolibrary.org/obo/DOID_1909",
  "termLabel": "melanoma",
  "children": [
    { "termIri": "…", "termLabel": "amelanotic melanoma", "hasChildren": true, "descendantCount": 3 }
  ],
  "childCount": 15,
  "descendantCount": 42
}
```

`version_id` is optional and names the release to read. Without it, the release read is the one an
unpinned search of the source reads: the release the index holds, or the catalog's current release
where the index holds none. Either way the answer comes from that release's snapshot, because a
hierarchy belongs to a release. Measured on 2026-11-11, NCIT's Melanoma has 18 children and 253
descendants at 24.01e, and 20 and 321 at 26.07d.

`source_acronym` and `term_iri` are required: an IRI addresses a term only within a source, and OBO
terms are imported across ontologies. `path` runs root first and is absent where the term is a root of its
ontology — 1.8 million of the index's 13.9 million terms are. `children` is alphabetical and paged
by `limit` and `offset`, 100 children by default and at most 500, with `childCount` saying how many
there are in all.

`type` names the constraint type the term is asked about. `class` and `branch` read the same tree,
and so does a request without it. `valueSet` asks about a value set, whose children are its values.
The source must then be a value-set collection, and the release must hold the IRI with values below
it, because a value of the collection and a class of an ontology are terms a release holds as well.
The picker asks this of a value set pinned to a release before it records the pick, as it checks a
pinned class or branch against the tree it reads.

The index is never read for a tree. It holds one parent a term, which is enough for the step a
search row names, and a tree drawn from it left a term with several parents out of every parent but
one. In DOID's 2026-06-30 release "disease of anatomical entity" has 9,161 descendants and 13
children, and the index gave it none. The path is the chain the branch results walk, bounded at
thirty-two steps because a broader/narrower cycle would otherwise never end. A term the store does
not hold, whether in a proxied source, an unheld one or a release that never contained it, is a 404
rather than an empty hierarchy.

The children are the release's direct subclasses, less one kind of edge. The extractor draws an
edge to the named genus of every `owl:equivalentClass` definition, which is the only parent OBI's
defined assays have. Most defined classes also assert where they belong, and then the genus edge
repeats an ancestor: DOID defines 189 classes as "disease and has_location some X" and files each
under its organ system, so "disease" listed 197 children where DOID asserts 8. A genus edge is left
out of every read of direct edges when another parent of the class sits below the genus. It stays in
the snapshot, because edges enter the content hash, and leaving it out at extraction would change
the identifier of every release that has one.

### Sources Are Described Once

The envelope describes sources; hits describe matches and name their source with the
`sourceSystem` and `sourceAcronym` pair. Whether a term can be pinned is a property of its
ontology within a request — every SNOMEDCT hit is unpinnable for one reason — so saying it on
each hit would state one fact a hundred times and let the copies disagree.

```json
{
  "sourceSystem": "bioportal",
  "sourceAcronym": "DOID",
  "sourceName": "Human Disease Ontology",
  "sourceIri": "http://purl.obolibrary.org/obo/doid.owl",
  "served": "local",
  "pinnable": true,
  "version": { "id": "63ef56df1a…", "effectiveDate": "2026-07-01", "declaredVersion": "2026-06-30" }
}
```

`served` is `local`, `proxied` or `unavailable`, and `pinnable` follows from it. A locally served
source reports the exact snapshot it was searched at, which is the answer an author who pinned a
version needs confirmed rather than assumed, and which no client can derive from the hits.

**Which of the three a source can be depends on its system.** Proxying means falling back to
BioPortal, so only a BioPortal source has it available: anything else is served from the local
store or reported unavailable, never answered with another system's content. That rule is not
new here — `RoutingTerminologyService` already refuses to proxy a non-BioPortal source. What is
new is saying so. Today that path returns an empty result set, which a caller cannot tell apart
from an honest absence of matches, and ending exactly that confusion is what the source block is
for.

| `sourceSystem` | `served` can be |
|---|---|
| `bioportal`, or absent | `local`, `proxied`, `unavailable` |
| anything else | `local`, `unavailable` |

A proxied source is one the store cannot hold — the UMLS-licensed ontologies, SNOMEDCT, MEDDRA,
RCD and ICPC2P among them. It is served from BioPortal at whatever BioPortal currently holds, so
it carries no content hash and can never be pinned:

```json
{
  "sourceSystem": "bioportal",
  "sourceAcronym": "SNOMEDCT",
  "sourceName": "SNOMED CT",
  "served": "proxied",
  "pinnable": false,
  "version": { "declaredVersion": "2026-03-01" }
}
```

An unavailable source is reported in its own block and the rest of the results are returned:

```json
{
  "sourceSystem": "agroportal",
  "sourceAcronym": "AGROVOC",
  "served": "unavailable",
  "pinnable": false,
  "reason": "versionNotHeld",
  "requestedVersion": { "id": "aa11bb22…" }
}
```

`reason` is `versionNotHeld`, `sourceNotServed` or `sourceUnknown`. `integrated-search` fails the
whole request in this situation and should keep doing so: it resolves a single constraint so a
field can be filled, there is no partial answer worth having, and serving latest in place of a
pin would corrupt an instance. A search across sources does have a partial answer. Both obey one
rule — latest is never served as though it were pinned.

**A client has to render an unavailable source**, or its absence from the results reads as "this
ontology has no matches" when it means "this ontology was not searched".

**The endpoint requires the local store.** With no catalog configured it reports unavailable
rather than falling back to BioPortal for everything, so a caller is never handed unpinnable
results in the belief that pinning was available.

### Searching Everything

A snapshot is a self-contained file, which is what makes a version reproducible and what makes a
corpus-wide query impossible to serve by iteration: 1,215 current snapshots, 13.9 million concepts,
24.3 million captured names, 8.2 GB, measured 2026-08-13. A query naming no source is answered from
a cross-snapshot index instead — one SQLite file, 5.4 GB, built in 196 seconds by `SearchIndexJob`
and rebuilt per ontology as each is re-ingested.

**It holds the current version of each ontology and no other**, which is a property of the question
rather than a limitation of the answer. A corpus-wide search cannot be pinned: there is no one
version to pin it to, only a version per ontology. So searching everything is searching what is
current, and a search that pins names its sources and reads their snapshots directly.

The source blocks then report **the version the index holds**, which is not always the catalog's
current one. An ontology re-ingested since the index was last built was searched at the older
snapshot, and saying otherwise would credit results to a version that did not produce them. That
report is the corpus-wide contract only. A search that names its sources without pinning them is
answered from the index only when the index holds, for every named source, the version the catalog
serves; behind a re-ingest, or for a served source the index has never held, the request reads the
named snapshots instead — a named source has the escape the corpus does not.

Three things differ from a source-scoped search, and a client can tell which it got:

- **Matching is by token prefix, not substring.** The index is FTS5, so "melano" reaches melanoma
  while it is still being typed, and "elanoma" reaches nothing. A snapshot's `LIKE` does the
  opposite. Reconciling the two belongs with the search-ordering work.
- **Diacritics are folded**, so `aquifere` finds `aquifère` — which the snapshot cannot do, since
  SQLite folds ASCII case only.
- **A branch row carries its descendant count but no path or examples**, and `lang` does not choose
  the label. Both need the snapshot. Absent rather than wrong, and narrowing to the source returns
  them.

Value sets are reached through the collection that holds them, which the index does not record, so
a corpus-wide request searches every collection the catalog knows instead. That is one, CEDARVS,
across the whole served catalog — a bounded set, and not something an author should have to name to
be shown what is in it.

**A corpus-wide query needs at least two characters.** A single character matches a large fraction
of 24 million names, and the cost is in reaching the cap rather than in the cap itself: "a" took
18.6 seconds where "melanoma" takes 0.16. Naming a source lifts the limit, because that path reads
one snapshot.

### Counts Come from Facets, Not from the Page

A page is capped before it is counted, so counting it reports the cap. The counts are separate
aggregate queries over the same match, exact below ten thousand and "more than" above it:

| query | terms | distinct labels | branches | whole response |
|---|---|---|---|---|
| melanoma | 5,439 | 2,552 | 1,313 | 0.16s |
| blood pressure | 3,019 | 1,601 | 912 | 0.09s |
| cell | 10000+ | 10000+ | 10000+ | 1.03s |

`distinctLabelCount` is the second count, and it exists because the first is not a usable badge: a
query anyone types saturates any cap on terms, while the collapsed count varies — 2,552 against
1,601 — and is the number of rows a client that collapses identical labels will actually render. It
is computed for the terms results only, since each facet is another pass over the match.

### Hits

One shape per constraint type. In each, the keys the constraint spec defines for that type come
first; everything after them is evidence, which a client uses to choose and drops when it writes
the constraint.

A hit carries the pair that addresses its source, `sourceSystem` and `sourceAcronym`, and joins
the rest from the source block. The split is between a key and an attribute rather than between
short values and long ones: `sourceSystem` and `sourceAcronym` are how a hit says which source
it came from, while `sourceName`, `sourceIri` and `version` are things that source has, stated
once and copied by a client when it writes the constraint.

### `class` — A Specific Term

```json
{
  "type": "class",
  "sourceSystem": "bioportal",
  "sourceAcronym": "DOID",
  "termIri": "http://purl.obolibrary.org/obo/DOID_1909",
  "termType": "class",
  "termLabel": "melanoma",

  "definition": "A cell type cancer that has_material_basis_in abnormally proliferating cells …",
  "matchType": "synonym",
  "matchedLabels": [{ "label": "mélanome malin", "language": "fr" }],
  "obsolete": false,
  "replacedBy": null,
  "hasChildren": true,
  "descendantCount": 42,
  "path": [
    { "termIri": "http://purl.obolibrary.org/obo/DOID_4", "termLabel": "disease" },
    { "termIri": "http://purl.obolibrary.org/obo/DOID_14566", "termLabel": "disease of cellular proliferation" }
  ]
}
```

`path` is what tells two classes of one label apart, and a label repeats within an ontology as
often as across them: ACESO merges three vocabularies and labels a class "Disease" in each, under
"Clinical finding", "disposition" and "Disease, Disorder or Finding". A hit from the index carries
the one step above it, which is what the index holds; a hit resolved against a snapshot carries the
chain from a root. The step is the one the release's own path takes, the first parent by IRI less a
genus edge another parent implies, so the chain a hit names is the chain its tree draws.

`matchType` is `identifier` for an exact stored IRI or a numeric OBO spelling such as
`CL:0000066` or `CL_0000066`. Literal keys preserve case, escaping and leading zeroes.
The index checks the literal and, for either numeric spelling, the canonical OBO IRI.
It makes no inference about ownership from the selected acronym. Every eligible source
holding that IRI can contribute its own hit, including an importing source. Normal lifecycle
flags and replacement information remain visible. No synonym explanation is invented.

An identifier and a name matching the same term in one source contribute once. The index
merges both paths before counting terms and vocabularies, filtering branch leaves and paging
whole label groups. A group with an exact identifier precedes groups matching names alone.
Inside that group exact identifiers precede name-only alternatives, with usual source ranking
among ties. A pinned request uses the selected snapshot and retains its term-based pagination
and broader local-identifier matching. A suffix alone does not establish an exact IRI.

For name matches, `matchType` is `termLabel` or `synonym`, and `matchedLabels` carries what actually matched, in
the language it matched. Together they are what stops a synonym hit reading as a defect: a row
labelled *melanoma* found by a French search needs to say so. Today's `/bioportal/search`
supplies `matchType` and `matchedSynonyms` but no language, and ignores `lang` on its output
entirely — measured 2026-08-13, where GEMET returns identical labels with and without it.

`matchedLabels` is present only when the served label does not already carry the query, which is
what makes it readable as an explanation. A search reaches a concept through every name captured
for it, so a term whose preferred label answers a query answers it through the synonyms too:
reporting one of those against a row that reads *melanoma* explains a row needing no explanation,
and picks an arbitrary synonym to do it with. Matching folds diacritics, so a label can answer a
query it does not contain — `aquifere` reaches `aquifère`, which is reported.

`obsolete` and `replacedBy` are recorded by the ingest and served by nothing today.
`replacedBy` is `{ "termIri": …, "termLabel": … }` when the source names a replacement.

`hasChildren` and `descendantCount` are what make the branch results computable without a call
per row.

### `branch` — Everything at or Below a Term

```json
{
  "type": "branch",
  "sourceSystem": "bioportal",
  "sourceAcronym": "DOID",
  "termBaseIri": "http://purl.obolibrary.org/obo/DOID_1909",
  "termBaseLabel": "melanoma",

  "descendantCount": 42,
  "matchType": "termLabel",
  "obsolete": false,
  "path": [
    { "termIri": "http://purl.obolibrary.org/obo/DOID_4", "termLabel": "disease" },
    { "termIri": "http://purl.obolibrary.org/obo/DOID_14566", "termLabel": "disease of cellular proliferation" }
  ],
  "examples": [
    { "termIri": "http://purl.obolibrary.org/obo/DOID_6689", "termLabel": "amelanotic melanoma" }
  ]
}
```

The branch results are the class results that have descendants, expressed as branch entries.
`path` runs root-first and is what separates *disease* in DOID from *disease* in an upper
ontology; `examples` are what tell an author whether the subtree is the one they pictured.

`termMaxDepth` is absent deliberately. The constraint carries it, and the author chooses it when
writing the constraint; a search has no view on how deep the field should reach.

### `ontology` — A Whole Vocabulary

```json
{
  "type": "ontology",
  "sourceSystem": "bioportal",
  "sourceAcronym": "DOID",
  "termCount": 14203,

  "matchType": "sourceName"
}
```

Thin, because everything else about an ontology is in its source block — which the response
carries for every ontology hit, or the acronym would arrive with no way to learn its name.
`matchType` says why it surfaced, and the tab answers two questions in one list. A name match comes
first — `sourceAcronym` or `sourceName` — and then, for a corpus-wide query, the vocabularies the
query actually landed in, `matchType: terms`, each carrying `matchCount`: how many of its terms
matched. `termCount` remains the vocabulary's size as the constraint spec defines it; `matchCount`
is evidence about this query and never becomes part of a constraint.

Both halves are needed because most queries answer only one. Measured 2026-08-13: "melanoma" finds
MELO by name and then NCIT (950 terms), BERO (782), PR (238); "blood pressure" and "aspirin" name no
vocabulary at all, and answer with LOINC (790) and with DDSS (861), DRON (858), RXNORM (663). A tab
that only matched names would be empty for the second kind, which is most of what a picker sees.

The vocabulary half is a group-by over the match rather than a tally of the page, and the difference
is not small: "melanoma" is in 113 vocabularies where its first thousand hits come from 88.

### `valueSet` — A Curated List

```json
{
  "type": "valueSet",
  "sourceSystem": "bioportal",
  "sourceAcronym": "HRAVS",
  "termBaseIri": "https://…/analyte-class",
  "termBaseLabel": "Analyte class",
  "termCount": 37,

  "matchType": "member",
  "matchedTerms": [{ "termIri": "https://…/protein", "termLabel": "protein" }]
}
```

`matchType` is `termBaseLabel` or `member`, and `matchedTerms` names the values that matched. A
value set is small and enumerable, so this is the one type where a row can carry enough for an
author to decide without opening anything.

### What Is Not Here, on Purpose

Collapsing identical labels across vocabularies, the match-reason chip, ordering the ontology
results, and everything about how a version is stepped through belong to a client. An endpoint
shaped around one UI is a liability the first time a second consumer wants it, and the picker is
one consumer of a general capability.

### Open

**`sourceSystem` is not yet truthful for OntoPortal instances.** The ingest reaches any
OntoPortal — AgroPortal, EcoPortal — through `--source bioportal --base-url`, and the backend
records `bioportal` for all of them regardless of which instance answered. So the pair that
addresses a source cannot currently distinguish AgroPortal's AGROVOC from a BioPortal ontology
of the same acronym, and this endpoint can only report what the store recorded. Labelling the
authority on the snapshot is already an open item on
[TERMINOLOGY-ROADMAP.md](./TERMINOLOGY-ROADMAP.md), and it is a dependency of this design rather
than an improvement to it: until it lands, `sourceSystem` distinguishes BioPortal from a direct
URL ingest and no finer.

`sourceIri` remains the canonical, source-independent identity and stays in the source block.
The addressing pair is what a hit carries because it is short and stable; if two systems ever
collide within one response despite the above, the block is where an explicit key would go.

**Ordering.** Terms folds, Branches folds, and Ontologies-tab discovery now apply cross-ontology
ranking from materialized priors in `catalog.sqlite` (item 24), with non-PII selection telemetry
captured asynchronously via `POST /search/selections` and `imported: true` provenance emitted on
non-defining `ClassHit` and `BranchHit` rows. Multi-authority calibration, host-configured
preferences, and turning on CEDAR's own signal weight (`w_cedar > 0`) remain open in items 33–35.

**A single letter beside a common word is still expensive.** `t cell` across the corpus takes
1.7 s and `protein c` 2.7 s, measured one statement at a time on 2026-11-10, and a search for
`t cell` runs several statements and takes about 7 s. Both forms are expensive there. The index intersects two broad prefixes, and holding the letter back reads more
than a million names to check each. A two-letter token without a long word beside it, as in `cell ca`, is in the
same position. A remedy needs the index's own term statistics or a prefix index, and the
[versioning runbook](TERMINOLOGY-RUNBOOK.md#when-a-lookup-is-slow) records what has been tried.

## The Term Picker

What the picker is, what it replaces and what it has built. Findings rather than plans,
like the sections that follow: the work still open is in the numbered items above.

### What It Replaces, and Why

The Workbench picker (`cedar-template-editor/app/scripts/controlled-term/`, about 3,600
lines of JavaScript and a 32 KB template) asks an author to choose a search mode before
searching: a term, an ontology to explore, or a value set. The author finds out whether
that mode had anything to offer only afterwards, and switching modes restarts the search.

The new component inverts that. One query runs against every kind at once, and the author
picks the kind from what the query actually found. An author filling a field usually knows
which kind they want before they open the picker, and the ones who do not are better served
by seeing all four answers than by guessing.

### Decisions Taken

**The picker searches four kinds: ontologies, branches, terms and value sets.** Searching for
an existing CEDAR field to reuse was considered and dropped. Every kind the picker returns is
therefore a value constraint on the field, which keeps the result contract to one shape, keeps
the component to one server, and leaves field reuse to whatever surface in the Template
Designer owns it.

**The Template Designer is the only host.** The picker belongs to template authoring, where
constraints are written; CEE is the metadata viewing and entry surface and does its own
value lookup at fill time. The two never load on one page, so the picker ships as a custom
element rather than a library some other component imports, and the Angular runtime it
carries is paid once by the page that uses it. CEE's fill-time term lookup stays where it
is and is not a consumer of this component.

The host being the AngularJS Template Designer has a consequence worth stating: the
integration is DOM-level, setting properties and listening for events on the element, with
no framework interop between AngularJS and Angular 22 in either direction.

**The picker assembles the field's constraint set.** In `constraints` mode the host
supplies `constraintSet`, and `constraintsSelected` returns the complete draft on
Apply. Individual selections add to the draft; replacement and removal target one
entry. The picker displays the set and separate term exclusion/result-position
actions in compact tables. Cancelling leaves the host's original unchanged. The
single-selection `constraint` mode remains available to existing hosts, while
`term` mode selects a default for the host to validate against the full set.

**Latest is the default, and choosing it writes nothing.** Freeze-on-publish resolves an
unpinned constraint at publish time, so latest keeps meaning latest until the template is
published. A `version` appears on a constraint only when the author steps off latest.

**Version selection is per constraint.** Each constraint carries its own version, which is
how the backend already stores and freezes them, so nothing has to be reconciled across the
constraints on one field.

**The bar is half search, half what has been found.** The search takes the left half and a phrase
for the selection takes the right: the kind of constraint, the thing it names, its ontology, and the
release — "Every term in Mondo Disease Ontology · MONDO · latest". A row is dense with the evidence
for choosing it and says nothing about the choice itself; this is the other half.

An unpinned selection says "latest", not the release latest currently resolves to. The constraint
records no version at all and freeze-on-publish resolves it at publish time, so naming today's
release there would describe something the template will not say. A pinned one states all three
things it does record — declared version, effective date and content hash — because that triple is
the constraint: "Disease or Disorder · NCIT · 26.06e · 2026-07-02 · ac54fb1c612a".

A class says no kind. "The term" before a label named the tab it was found on; an ontology and a
branch keep theirs, because "Every term in" and "Everything under" say what the constraint covers
rather than what it is.

Nothing is shown until something is selected, rather than an empty frame reading as a selection of
nothing. Both halves keep their width either way, so selecting does not move the input. The dismiss
sits in the panel's corner rather than in the bar's flow, where it was centred against a bar as tall
as the search field and left floating in the middle of the panel.

**Marking a row opens what it is offering.** The rows under a folded label are a shortlist; the
marked one is the row an author is deciding about, and the decision is a term IRI written into a
template. So the panel is that IRI, the chain above the term, the other names the source records
for it, what matched where the label did not, and what replaces it where it is deprecated. Which
IRI depends on the kind: a class or branch constraint records the term's, an ontology constraint
the ontology's, and the panel shows whichever the row would write. Every kind opens it, the
ontologies tab included. It is the same two acts as choosing: a click opens it, a second confirms.

Nothing else is on it. The ontology's name, its acronym, its release and the size of the subtree
are all on the row already, and repeating them under the row spent the panel on what the author
had just read.

**The panel draws a tree the author can walk.** The chain above the term, the term, and what hangs
below it, every node opening where it stands. ACESO's three classes called "Disease" become three
different answers: one under "Clinical finding", opening onto Developmental disorder, Drug-related
disorder, Mental disorder and Substance abuse, and each of those opening in turn. A click on any
node selects it and the bar says so; a double click takes it, so a term found by browsing is chosen
the same way as a term found by searching.

That needs two pieces of state rather than one: the row whose panel is open, and the thing selected.
Selecting inside a tree leaves the panel where it is — the tree is where the term was found, and
closing it would take the context away at the moment an author is using it.

**A selected term is carried across a change of release.** An author reading a term deep in one
release and stepping to another means to see that term there, not to be returned to the row they
started from, so the same IRI is looked for in the new release and the tree opened down to it. A
release that does not contain it — a term added since, or removed — falls back to the row's own
term, which every release of the ontology has.

**The tree is of the release the row is reading.** It sits under the release list rather than above
it, because that is the order of the two decisions: a release, and then a shape within it. Stepping
an ontology back re-asks rather than redrawing what the current release happens to look like — the
picker keys a held hierarchy by release as well as by term, and passes `versionId`. The difference
is real: NCIT's Melanoma has 20 children at 26.06e and 14 at 26.07d. The descendant count beside a
branch row is the pinned release's too, and so is the parent that tells a row from a same-labelled
twin in its own ontology. The search read the current release, so a row of a pinned source that
shows either reads its own release as its group opens.

Nodes read their children as they open, from `GET /search/hierarchy`, one node at a time: a
hierarchy is a tree, SNOMED's clinical findings run to hundreds of thousands of concepts, and an
author opens the handful on their way down. What a node needs before it opens — whether it has
children at all, and how much is beneath it — comes from its parent's answer, so a closed tree
fetches nothing.

The chain itself never collapses. Closing an ancestor hides what stands beside the path, not the
path: a tree that collapsed to its root would lose the term the panel is about. This is what the
Workbench picker does by re-rooting a flat list of children on every click, which loses where you
have been.

Many chains are one step or none: AD-CDO labels a class Disease and declares it a root, with no
parent edge in its snapshot, and 1.8 million of the index's 13.9 million terms are roots of their
ontology. A term with several parents appears under each of them as they open, but its own chain
follows one of them, the first by IRI. That is why a chain is "a" path rather than "the" path.

**The other names come from the index, in one query for the page.** They are what says whether a
concept is the one an author meant, and they are worth nothing at a round trip a row. Shown eight
at a time and then a count, because a source decides what a synonym is and some decide oddly: BPT
records "Description: Melanoma is the most aggressive form of skin cancer…" and a URL as exact
synonyms of Melanoma, twenty-one names in all.

What is still missing is a definition. The ingest captures labels and synonyms and no definition at
all — the index holds ten name properties, `prefLabel` and `rdfs:label` through the four
`oboInOwl:has*Synonym` — so a definition is an ingest change and a re-run across 1,215 ontologies,
not a display one.

**A term row carries nothing about the subtree beneath the term.** It showed a descendant count,
which answers the branches tab's question: a class constraint is that term, and what sits under it
changes nothing about the constraint. The same label appearing on the branches tab is where the
subtree becomes the decision.

**A term row names the step above it only where that is what distinguishes it.** A label repeats
within one ontology as readily as across several — ACESO merges three vocabularies and labels a
class "Disease" in each, so two of its rows carry the same acronym, the same name and the same
release. Saying the parent on every row was noise; saying it on none left two rows an author cannot
tell apart, which is what a fold of 245 ontologies makes of ACESO, BAO and BBO. So it is said where
a fold holds more than one row from an ontology, and nowhere else.

**The narrowing strip is chips and nothing else.** Adding an ontology and removing one are the same
kind of act on the same strip, so the way in wears the shape of what it adds — a dashed chip reading
"+ ontology", outlined rather than filled so the row reads as the ontologies chosen plus one empty
slot. "Search everything" is gone: removing the last chip already does it. What is left of it is a
bulk reset in plain text beside the chips, shown only while something is narrowed, because it is
worth having once several ontologies are on and worth nothing before that.

**A term's other names are tags, not chips.** The tint marks a selection everywhere in the picker,
and a row of tinted synonyms read as eight things an author had chosen. They are outlined and muted.

**Narrowed to one ontology, the terms tab draws that ontology's tree.** Folding by label answers a
corpus-wide question — two hundred vocabularies offering one label — and inside a single ontology it
says nothing while a flat list hides what an ontology is for. So the matches are drawn where they
sit, rooted, with the ones the query found in the heading colour and their ancestors muted as
context.

It costs no extra call. A search naming one source returns each hit's whole ancestry rather than the
one step the index holds, so the union of those chains is a tree rooted by construction: no request
for the roots, and no walk down from them to find where the matches are. The chains cost a recursive
query a hit, which is affordable at a page of them and is not at a corpus-wide page touching a
hundred ontologies — which is why the whole chain is what a scoped search gets and the one step is
what everything else gets.

**Branches order by what they hold, within how well they matched.** A branch constraint is
"everything under this", so size is the thing being chosen between — but size alone is only right
for a generic query. Measured 2026-08-15 over the live store: ordering branches by descendant count
alone puts "disease, disorder or finding" (50,839 beneath) at the head of a search for *disease*,
which is the branch an author means, and "melanoma ontology" (526) and "malignant skin neoplasm"
(421) at the head of a search for *melanoma*, above "melanoma" itself (321), which is not. Ranking
by match first and by size within a rank leads with the exact branch in every case and still orders
the rest by weight, so that is what ships.

**A branch row counts branches, not positions.** A folded row says "179 branches in 149
ontologies", the extra thirty being ontologies that place one concept at several points in their
own tree. It carried the range of descendant counts across the fold too, and that came off: it
could not be a total — the branches in a fold are the same idea drawn by different ontologies, and
summing them would count the same concepts many times over — and as a range it was a figure with
no decision attached, since the decision is made against the per-ontology counts inside the fold.

**A branch hit is a class hit that has descendants.** The Branches tab answers the same
query as the Terms tab, filtered to hits with something beneath them and framed as
"constrain to everything under this". The tab strip therefore keeps its promise that one
query answers every tab.

**Every settled keystroke queries all four kinds**, debounced and with superseded requests
cancelled, so a badge never describes a query the author has moved on from.

**A tab badge shows an exact count when it is small and a capped one when it is not**, and for the
terms tab the count is of distinct labels rather than of hits. Measured 2026-08-13, a hit count is
not a badge: every query anyone types saturates any cap on terms, so it would read the same for
"melanoma" as for "aspirin". The collapsed count is what the author will actually see once identical
labels are folded into one row, and it varies — melanoma 2,552, blood pressure 1,601, diabetes
3,107, aspirin 1,720, against hit counts of 5,439, 3,019, 5,824 and 3,122. Counting stops at ten
thousand and says "more than" above it, which is where a broad query lands and where no number is
actionable anyway.

**A query matches preferred labels, synonyms and labels in any language.** The local store
already serves that recall, and taking it is the difference between an author finding a
term by the name they know and not finding it at all.

**An author can narrow a search to named ontologies, and the narrowing applies to every
tab.** One filter constrains terms, branches and value sets together, which is also the
cheapest way to make a query with hundreds of thousands of hits usable.

**Provisional term and value-set creation is retired.** The old picker offers it from its
first screen; the new one does not, and the capability leaves the authoring surface with it.
Retiring creation does not retire the data — provisional terms already referenced by
templates have to keep resolving — so the retirement is a decision about the picker, not
about the terminology server's provisional endpoints.

**The repository publishes itself**, as CEE and the TypeScript model library do. Its version
moves when the component changes rather than with the platform release run. `cedar-cli` has
no entry for it and needs none: `skip_from_release` filters repos that are already
registered, so a repository the CLI does not know is excluded already. Registering it later
would buy the estate-wide checkout, pull and status commands, which run over the unfiltered
list, and the entry would carry `skip_from_release` to stay out of the release run.

**The component renders in shadow DOM** and exposes a small set of CSS custom properties for
the host to theme it through, which is the contract CEE arrived at.

**It takes CEE's design values, by copying them.** `_cee-tokens.scss` and the three embedded
Roboto weights are copied into the picker verbatim, under CEE's filenames and with its `$cee-`
prefixes, so a `diff` against the original is one command. CEE publishes only a built bundle to
npm, so consuming the values from the package is not available, and a shared package is the
thing to consider the first time a value has to change in both rather than work to do now. The
controls themselves stay ours: Angular Material would make the two genuinely match, at the cost
of a large dependency, and CEE's own M2-to-M3 migration is still open.

**The neutrals are gathered rather than copied.** CEE has no neutral palette: its greys are
literals written where each is used. So `_cedar-neutrals.scss` collects the recurring ones from
what CEE renders — `#777` for a control border, `#555` for secondary text, `#f5f5f5` for a panel,
`#d7e0df` for the tinted rule under its header — with each value's source noted. Body text is
`rgba(0, 0, 0, 0.87)`, which CEE renders by inheriting Material's default rather than by stating
it. That file is picker-owned and has nothing upstream to diff against. Consolidating these back
into CEE would improve both and is not this repository's to do.

Still open is spacing, which neither repository has as a scale. Embedding all three font weights
also costs about 184 kB, most of the bundle; what that does to the budget is in
[TERMINOLOGY-RUNBOOK.md](./TERMINOLOGY-RUNBOOK.md).

**Terms is the tab the picker opens on**, every time, so the landing place never moves under
an author who is typing.

**Search ordering is a prerequisite, not a parallel track.** The picker rests on an author
reading the first handful of hits and recognizing one, so it does not ship on ordering that
leaves the head of the list arbitrary.

**The picker requires the local store, and says so when it is missing.** An earlier decision
had it degrade instead — searching through BioPortal with the version controls simply absent —
and the endpoint below supersedes that: it reports unavailable when no catalog is configured,
and the picker tells the author the search service is unavailable rather than quietly serving
unpinnable results. This forces the open production question rather than working around it:
either production carries a catalog or it has no term picker.

**The terminology server gains a version-aware authoring search**, and the picker is built
against it rather than against `/bioportal/search`. Being able to search *at a version* is the
reason, and it is a correctness matter rather than a feature: `/bioportal/search` takes no
version, so an author who steps back to an older DOID would be searching the current one and
could pin a constraint to a term that does not exist in the version they pinned — manufacturing
the irreproducibility this whole effort exists to remove. `integrated-search` is version-aware
and shaped for the wrong moment, since it takes a constraint and asks what may fill it.

Four things settled about it:
- **A new root path, `POST /search`**, the first resource in the service outside `/bioportal`.
  That namespace exists because CEDAR proxied BioPortal, and this is not a BioPortal client.
  POST rather than GET because the request carries a version per source alongside the kinds and
  the scoping, which is the same reason `integrated-search` is a POST.
- **It replaces `/bioportal/search` once its consumers move.** The old route stays while CEE and
  the Template Designer still use it, and then goes. Ordering, obsolete and language work land
  once, in the new endpoint, rather than being maintained in two places that quietly diverge.
- **The local store is assumed.** No catalog, no answer — the endpoint reports unavailable
  instead of falling back to BioPortal for everything.
- **Per-ontology proxying survives, at latest only.** An ontology the store cannot hold — the
  UMLS-licensed ones, SNOMEDCT, MEDDRA, RCD, ICPC2P — is still served from BioPortal, and can
  never be pinned. Without somewhere for that to be said, an author pins a SNOMEDCT constraint
  and finds out at publish time, when freeze raises `PinnedVersionUnavailableException` as a 422
  — the failure landing a long way from the mistake.
- **That is said once per source, in the response envelope, not on every hit.** The fact is a
  property of an ontology within a request, not of an individual term: every SNOMEDCT hit is
  unpinnable for the same reason, and repeating it a hundred times would state it a hundred
  times and let the copies disagree. Hits already carry `source`, so the client joins.

  The block earns its place beyond pinnability, because it is the natural home for what a
  version-aware search has to report and today's has no way to say: **which version each source
  was actually searched at.** Served locally at a named version, or proxied at whatever
  BioPortal currently holds — an author who pinned a version needs the answer confirmed rather
  than assumed, and a client cannot derive it from the hits.

Work on it is on the `version-aware-search` branch of `cedar-terminology-server`.

**The picker holds the author's own credentials and uses them everywhere.** One credential
for terminology search and for the ontology list, which means the terminology server has to
accept a user credential where it expects an API key today.

**Property search and relation-type selection are retired**, on the same terms as
provisional creation: the picker keeps to the four kinds it advertises.

**Ontologies are found by name first, then by the vocabularies the query landed in.** Name and
acronym matches lead, ordered by match quality and then alphabetically. After them come the
vocabularies whose terms the query actually matched, each with how many — which is a group-by over
the same search, not a tally of the page.

This revises an earlier decision to match on names alone, and the evidence is what revised it.
Measured against the built index on 2026-08-13: "melanoma" finds MELO by name and then NCIT (950
terms), BERO (782), PR (238); "blood pressure" and "aspirin" name no vocabulary at all while
matching terms in 164 and 97 of them. A name-only tab is empty for most of what a picker sees, and
"which vocabulary should this field draw from" is the authoring question that the same query already
answers.

Ranking by CEDAR's own use of an ontology — how many templates already reference it, which
`ops/terminology/cedar_ontology_usage.py` can harvest — remains dropped, and the count is not shown. It would
have entrenched what authors already chose, and it would have made the tab depend on a number
somebody has to keep current.

**Identical labels collapse into one row.** A corpus-wide query for "melanoma" leads with the exact
string from VALUESETS, IRAEO, MDM, NCIT, CSEO and RH-MESH, measured against the index on 2026-08-13; the author's question at that point is which vocabulary,
not which of thirty near-identical rows. One row per distinct label, expanding to the
vocabularies offering it.

**Obsolete terms are shown, marked and demoted**, never hidden and never excluded. An author
sometimes needs a deprecated term deliberately, to match data that already uses it.

**Constraints written by the old picker are not migrated.** An absent `sourceSystem` already
means BioPortal, and the acronym derives the rest, which is how the backend reads them
today. The canonical-IRI backfill on the versioning roadmap stays a robustness improvement
rather than something this work depends on.

### What Each Tab Shows

The four kinds are one question at three scales plus a fourth thing. How much of a vocabulary
may this field draw from — all of it, a subtree, a single concept? A value set answers
something else: whether somebody has already written the list by hand.

Two of the tabs are views over one search. Terms and branches come from a single class query,
branches being the hits that have descendants, so their counts are related rather than
independent. Ontologies filter a list cached once per session, and value sets are their own
corpus.

**Terms — which concept, and whose.** One row per distinct preferred label, expanding to the
vocabularies that offer it. A row carries the label, the ontology, a definition snippet, and a
match-reason chip wherever the reason is not the label on screen: *matched synonym "cutaneous
melanoma"*, *matched French label*. The search response carries `matchType` and `matchedLabels`,
so the chip needs no new backend work. Without it a synonym hit reads as a defect rather than as
recall — and on a row whose own label answers the query, the chip is the noise it exists to
prevent, which is why the server withholds it there.

**An ontology row shows what matched rather than labelling it.** A vocabulary is on the tab because
its name matched, its acronym matched, or its terms did, and the first two mark the part that
matched in the name and in the acronym. A row with nothing marked is there for its terms, and its
count is the whole of the reason. The row said "named ·" before the count, which named the reason a
second time and named it for the rows that needed it least.

**Ontologies — which vocabulary this field draws from.** Name and acronym matching over the
cached list, ordered by how well the name matches, with the ontology's size and its current
version on the row. The tab answers a different question from the others and returns far less:
"melanoma" finds one ontology, MELO, against 90 DOID terms (measured 2026-08-13), and a query
naming no vocabulary finds none. Its empty state therefore has to do real work — say that nothing is named this, and point at
where the query did find something — or the tab reads as broken on exactly the queries the
picker is best at.

**Branches — which part of a vocabulary.** Only hits with descendants, and the row has to
answer what an author would be capturing: the class label, its ontology, its path from the
root as a breadcrumb, the descendant count, and two or three example descendants inline. The
breadcrumb is what separates *disease* in DOID from *disease* in an upper ontology, and the
examples are what tell an author whether the subtree is the one they pictured.

**Value sets — whether the list already exists.** The tab stays, though CEDARVS is the only
value-set collection in the served catalog: a value set is a distinct constraint kind with its own
shape. The [caDSR reingest](#future) will bind imported fields to reusable CEDAR constraints. A
search naming no source looks in every collection the catalog knows, so an author is shown what is
there without having to name it.

It is the one tab where showing contents is cheap,
because value sets are small and enumerable. The row gives the name, its collection, how many
values it holds, which of its values matched the query, and the first few values inline. An
author can usually decide without opening anything, which is not true of the other three.

### What Is Built

The component runs against the live corpus and the four tabs answer. `POST /search` on the
terminology server backs it, on the `version-aware-search` branch, and a cross-snapshot index
backs corpus-wide queries.

**The endpoint.** A query at a named version or the current one, across the four constraint
types, in one call. Per-source blocks say which snapshot answered, whether it can be pinned, and
— for a source that could not be searched — why, rather than letting its absence read as an
absence of matches. A source may be named once per request, because a hit carries the addressing
pair and no version of its own.

**The index.** 1,215 ontologies, 13,939,470 terms, 24,278,806 names, built in 226 seconds into
5.4 GB, answering a corpus-wide query in about a quarter of a second. It holds each ontology's
current version and no other, which is a property of the question: a corpus-wide search cannot be
pinned, since there is no one version to pin it to. Matching is FTS5 — token prefixes, folded
diacritics, so `aquifere` finds `aquifère`. Ranking happens in SQL because the cap truncates
before a caller can reorder; ordering by label length alone filled it with coded vocabularies'
numeric ids and dropped the terms named after the query.

**Exact identifiers lead, then active terms, then obsolete terms.** An exact match on a
retired label or synonym stays below every active text match. Within each group, the index
ranks exact preferred labels ahead of exact synonyms, other exact names, whole words and
prefixes. Hidden labels come last within the group. For example, searching for `melanoma`
puts *Malignant melanoma* above *obsolete_melanoma* even though the retired class has
`melanoma` as an exact synonym. Searching for its full IRI still finds it directly.

**A version reads as its ontology declares it.** No synthesised `v`, which was wrong about the
string as often as not: the catalog holds `V2`, `v1.0.0`, `2026-07-06` and `latest`, rendered as
`vV2`, `vv1.0.0` and `vlatest`. Declared means arbitrary — `owl:versionInfo` is free text, and of
the 998 snapshots that fill it, 915 are 20 characters or fewer while the longest is 782 characters
of prose, newlines and a table of HTML. The row elides from the middle at 20 and carries the whole
string in its title, so a version that is prose costs a hover rather than the layout. A row with
more than one release says how many, and that count opens the whole history beneath the row.

The count carries a caret and the primary colour, because the mechanism was there and unreachable
without them: muted grey beside a muted version, it read as another figure rather than the one
thing on the row that opens. The panel keeps a sticky heading that names the hash column and says
how many releases there are, and shows a thin track rather than one appearing only once an author
is already scrolling.

**The history is the release list, and it replaced the step arrows.** A `‹` and a `›` moved an
ontology one release without saying which release it reached, and asked an author to recognise the
glyphs first; the panel says both in one click, so the arrows are gone and the row is two cells
narrower. Every release gets its own line: the declared version, the effective date, and the
content hash that makes a pin reproducible. It scrolls rather than growing — DOID has fifteen
releases and nothing bounds what an ontology accumulates — and it marks the one the row is reading.
Choosing the newest unpins rather than writing today's version, so a constraint records a version
only where the author chose one. A release declaring no version says so; of the 1,215 ontologies
the store holds, some declare a file path where a version belongs, so the panel shows the string as
it is and lets the date and the hash identify the release.

**The rows of a tab share one set of columns.** Counts, versions and the release count sit in
tracks the whole list declares, through CSS subgrid, so a row keeps its own box — it tints when
marked and rules off from its neighbours — while its trailing cells line up with every other row's.
A row with one release emits an empty cell rather than nothing, since a row emitting fewer cells
than its neighbours shifts every cell after it. Counts run right against their column, so the
repeated words align rather than starting wherever a number ends.

**Dismissal is a glyph.** The bar's ✕ emits `cancelled` and nothing else, so a host that closes on
it closes with the field's constraints as they were. Spelling it "Close" gave the one control that
answers nothing the weight of a choice, beside the field where the choices are made.

**A row is chosen in two acts.** A click marks it, which opens its detail, and a double click
emits it. Enter marks as a click does, and the detail it opens carries a "Use this term" button
that emits — so a keyboard reaches the hierarchy, the synonyms and the IRI before committing to
them, which for a while only a mouse could. The button sits after the detail rather than before it,
where the reading ends. The per-row buttons are gone: a "Use" on every line spent the width the
names need, and the narrowing button duplicated the filter panel above the tabs, which is where
narrowing belongs. One click no longer decides anything, which matters when the rows are a line
tall and adjacent.

**The rows and tabs say what they are.** A row is an option that reports whether it is selected and
whether its detail is open, the scopes are a tablist of tabs reporting which is current, a group
header reports whether it is expanded, and the searching line and the notice announce themselves as
they change. Without them a screen reader read the panel as a run of unlabelled buttons, unable to
say which scope was in force or whether a search was still running.

**Both list tabs page by distinct label**, not by hit, and carry every hit of the labels on the
page. Paging by hit made folding impossible to do honestly — a page of twenty-five hits for a
common word is one label — so a row could only ever claim a count "on this page". Terms fold
across ontologies; branches fold across and within, because a thesaurus can place one concept
several times in its own tree.

**A theming contract of ten custom properties**, and a discipline about what is missing from it.
A host sets the brand, the text and surface colours, the border, the warning colour, and the font
family and base size; row geometry, control padding and the meaning of a colour stay with the
component, because a host able to re-point those could make an obsolete term look ordinary. The
type scale moves with the base and the tint is mixed from the brand, so neither is left behind by
a host that changes one. Escape leaves the picker.

**Twenty-nine browser tests drive the built bundle**, with the terminology server stubbed, so the
suite is hermetic and says what the component does with an answer rather than whether the answer
was good. They hold the faults this work found by hand, which is every fault it found: a fold that
swallowed a group, a panel that cleared the list an author was choosing from, rows reading "BERO
BERO", a row three times the height of its neighbours. They drive the production bundle over a
static server rather than `ng serve`, because a build that breaks the bundle while leaving the dev
server working is the failure worth catching.

**Narrowing.** One filter serves every tab, chosen from a panel ranked by how much of the query
each ontology holds — a different order from the ontologies tab, which leads with a vocabulary
named after the query. For melanoma that is the difference between MELO, aptly named and holding
38 terms, and NCIT with 950. Narrowing keeps the index rather than dropping to the snapshots, so
the same search runs over less rather than a different search running.

**One list per tab, extended by scrolling.** The results box scrolls, and reaching within a
screenful of the end fetches the next page of that type alone and appends it. Page numbers were
the wrong shape for the data: a count that stops at its cap reads "page 1 of 400+", which asks an
author to navigate a list whose length nobody knows. A page that comes back short is the end, and
the only signal there is — so the list says "no more matches" rather than counting to it. A first
page too short to scroll fetches on by itself, since scrolling is what asks and there would be
nothing to scroll. Source blocks accumulate as later pages name ontologies the first did not.

**The rows.** One line each, folding what an author cannot choose between and opening onto what
they can. A long label folds from the middle, keeping both ends, because LOINC puts a whole
question in the label and its axis codes after it. A row leads with the name that matched when the ontology's label is a bare code. A
branch shows its parent, since a label does not always identify a class. An ontology row ranks
name matches and term matches together, because segregating them spent the first page
alphabetically and never reached the vocabularies that hold the terms.

**Choosing a release.** Rows for the pinnable kinds carry `of 8 ⌄` where the store holds more than
one release, opening the history described above. Choosing the newest unpins rather than pinning to
today's version, so a constraint records a version only when the author chose one.

Three things the work measured that the plan below rests on:

- A corpus-wide query needs at least two characters. One matched a large fraction of 24 million
  names and took 18.6 seconds where "melanoma" takes 0.11.
- Counting stops at ten thousand. Counting every match of a broad query is a deduplication of much
  of the corpus — "cell" takes 3.2 seconds unbounded and 40 milliseconds capped — and nobody acts
  on the difference between ten thousand rows and three hundred thousand.
- These figures came from a server carrying the catalog and the index. That was a second instance
  when they were taken, because 9004 ran storeless; 9004 serves the store itself since
  `CEDAR_TERMINOLOGY_STORE_CATALOG` and `CEDAR_TERMINOLOGY_STORE_INDEX` went into the profile, so
  a figure read from it now is the store's. A server without them reports the version-aware
  endpoints unavailable rather than answering from BioPortal, which is what makes the difference
  visible instead of silent.


## Ingestion Tracker (Ongoing)

An **iterative** task: updated each time more ontologies are ingested from other repositories (item 12).
Identity is the content hash, so the same release from multiple sources/serializations collapses to one
snapshot — the distinct-hash count is the true store size. Method/findings under
[Ingesting from other repositories](#ingesting-from-other-repositories).

**As of 2026-08-01: 63 ontologies · 65 snapshots · 62 distinct content identities · 10 source systems**
(plus AgroPortal via the REST path, ingested in a separate run; plus EMI live in the served dev catalog).

| Source system | Access | Ontologies | Snapshots |
|---|---|---|---|
| EBI OLS `fileLocation`s | `--source url` | 40 | 40 |
| OBO PURL / GO release server | `--source url` | 8 | 10 |
| W3C (`w3.org`) | `--source url` | 5 | 5 |
| w3id.org | `--source url` | 3 | 3 |
| UNESCO (SKOS) | `--source url` | 2 | 2 |
| schema.org · id.loc.gov (LCSH, SKOS) · GitHub raw · FOAF · vendor | `--source url` | 5 | 5 |
| AgroPortal | `--source bioportal --base-url` | 1 | 1 |

Serializations exercised: RDF/XML, OBO, Turtle, gzipped OWL, SKOS, N-Triples input. Version pairs (same
ontology, distinct content hashes): GO-basic (2024-01-17 vs 2025-06-01), PATO (2022-12-15 vs 2024-03-28).

**Iterations**
- 2026-08-01 — first batch: 18 ingested (format/host/version matrix + AgroPortal), source-independence
  proven (BFO ×3 authorities, UNESCO ×2 serializations → one hash each).
- 2026-08-01 — +46 (40 small OLS ontologies via their fileLocations; FOAF/SSN/SOSA/HP; GO-basic ×2 for a
  version pair). 3 external failures: GEMET (SSL cert-chain), FOAF-from-LOV (502), schema.org v20 (404) —
  source-side, not the ingester.
- 2026-08-01 — served-store proof: EMI (backend=url) ingested into the live dev catalog + allowlist; the
  running server serves it locally, unpinned and pinned (frozen read), verified over REST.
- 2026-08-03 — OBO **currency** pass over the **served prod catalog** (distinct from the expansion store
  above): `ops/terminology/harvest-obo-ingest.sh` pulled the current release of every active OBO Foundry ontology from
  its canonical PURL, mapping each id to the acronym prod already uses and skipping ones already current.
  190 active → 32 already current, 158 due → **155 ingested** (prod 1284→1333 snapshots, 1262→1310
  hashes = **49 genuinely-newer refreshes**: GO, UBERON, MP, OBI, ECO, PO, FOODON, RO, RXNO, EMAPA, …; the
  rest merged content-identical). 3 failed: OGG (PURL 404, upstream), GAZ + NCBITaxon (too RAM/time-heavy —
  deferred to a giant-run with the server stopped). New `latest` snapshots serve after a terminology restart.
- 2026-08-04 — GAZ ingested (download timeout raised to 90 min, commit `f66b1bb`), and the served catalog's
  multilingual labels were backfilled from retained local raws (`--backfill-labels-from-raw`, +5.6M labels
  across 77 snapshots incl. giants MESH/BERO/DDSS/LOINC/EFO — item 13). Residual re-fetch tracked as item 16.
- 2026-08-06 — targeted pass over the served prod catalog: item 16's label re-fetch (all ten, closing it)
  plus the ingests deferred from the 2026-08-03 OBO pass (prod 1332→1343 snapshots, 1309→1320 hashes,
  1214→1215 acronyms).
  **NCBITaxon is the headline** — the refresh that was deferred as too RAM/time-heavy ran in 82 min at
  40g with the terminology server stopped, and BioPortal's submission turns out to have been badly
  truncated: **761,814 → 2,854,537 classes** (2,854,485 edges), roots *down* 63 → 3 (`NCBITaxon_1` plus the
  two TAXRANK meta-classes), and +3,354,524 labels. 2.1 GB snapshot; verified serving live. Also **NCIT**
  from BioPortal (206,628 → 206,860 classes, roots unchanged at 18, +206,860 labels), **MS** and **RS**
  (structure unchanged or marginally better, +4,619 and +14,611 labels), and **GEMET** newly ingested
  (5,609 concepts via `skos:broader`, +202,276 labels — its 2026-08-01 failure is resolved, see below), and
  item 16's five non-OBO stragglers from BioPortal (DOVES, MIXS, MOLSIM, NAMO, SSTIM — 81 s for all five).
  **FLOPO refreshed and reverted** — see item 16; the store keeps both snapshots.
  *GEMET's failure was never the remote end.* It fails under Java with `SSLHandshakeException: PKIX path
  building failed` because `eionet.europa.eu` serves a chain JDK 17's truststore will not build a path to.
  `curl` succeeds against the same URL using the system trust store, so a curl reachability check does not
  predict whether the ingester can fetch it. Ingested instead by downloading with curl and serving the dump
  over loopback http, which needs no truststore edit and costs nothing in provenance: the catalog records
  the ontology's canonical IRI read from its own content plus the `--backend` label, never the download URL.
  **GEMET is now served** (both allowlists, 2026-08-07): 5,609 concepts, 148 roots, 37 languages, every
  concept carrying an English label and 5,461 of 5,609 a parent. Verified live on all four paths — search
  (249 hits for "water"), `lang=fr` on the same query (chaudière / ruissellement / eau usée / aquifère),
  `/classes/roots` returning exactly the snapshot's 148, and class detail under `lang=de`
  (`concept/518` → Grundwasserträger). Store load went 1212/1211 → 1213/1212 ontologies.
  *An ontology BioPortal does not carry cannot be gated, and this is structural, not a gap.* The gate is a
  differential against recorded BioPortal goldens; BioPortal has no GEMET (`/ontologies/GEMET` → 404), so
  there is nothing to record and `cedar_term_gate.sh` has no opinion to offer. The same holds for EMI and
  for every future `--source url` / non-BioPortal-OntoPortal ingest. Two consequences worth keeping in
  mind: such an ontology is admitted on local verification alone (structure, language coverage, and a live
  REST check of all four paths — the checklist GEMET just ran), and because `sourceSystem` routing never
  proxies it, the allowlist is not an optimisation but the only thing making it reachable at all — before
  allowlisting, a GEMET search returned HTTP 404 rather than falling back to anything.

- 2026-08-20 — the widest non-BioPortal pass so far, over the **served prod catalog**, in four stages.
  **OLS**: 46 new ontologies (45 clean; DMBA timed out connecting), among them FBBT, MBA, HCAO, ADDICTO,
  GOLD, PRIDE, COVOC and SEMAPV. **Curated thesauri**: UNESCO (4,595 concepts) and Getty AAT, each under
  its own authority; LCSH failed, `id.loc.gov/authorities/subjects.rdf.gz` extracting to 0 concepts in
  15 s so the empty-extraction guard refused it; AGROVOC ingested but is *unusable* — see below.
  **OBO currency**: 50 ontologies from their canonical PURLs, +2 ontologies and +2 releases, 7 moved to a
  genuinely newer release than BioPortal's newest submission. **OLS vs BioPortal**: re-ingesting 120
  ontologies from OLS yielded 8 snapshots — GEO, CAO, REX, COVOC, VARIO, FBBI, MCRO, FIX — the only ones
  where the two repositories serve different bytes; 7 `latest` tags were recorded and put back, so those
  8 are pinnable without changing what resolves today. Net: non-BioPortal went 73 → 135 versions and 4 →
  7 named authorities; 115 ontologies are now carried by more than one source. Prod holds 1,265
  ontologies · 2,697 versions, index 1,265 ontologies · 14.86M terms.

  Two defects surfaced, both mine to have caused and both now recorded. Every driver **repainted the
  source label** of any snapshot its download merged into: 123 BioPortal and OBO Foundry releases were
  relabelled `ols` across the two runs; the restoration procedure is in the
  [runbook](./TERMINOLOGY-RUNBOOK.md#restoring-provenance-from-a-catalog-backup). And a sweep for
  unlabelled ontologies flagged 11 of the 46 by comparing each label against its IRI's local name, which
  is **wrong for a whole family of vocabularies**: schema.org, OWL, PROV, SKOS and REPRODUCE-ME label
  their terms with the CamelCase local name on purpose, and DHBA, HBA, EC and LIPIDMAPS carry proper
  names for most classes. Probing the file through OWLAPI settled it — `rdfs:label` of
  `schema.org/AMRadioChannel` is the string `"AMRadioChannel"`, read correctly. All ten went back into
  the allowlist. **AGROVOC is the one real case**: `agrovoc_core.nt` carries the concept scheme and the
  `skos:broader` hierarchy but no labels at all, which live in separate per-language files, so its
  41,841 concepts are stored under names like `c_b49cb549`. It stays out of the allowlist until a
  distribution carrying labels is ingested in its place.

- 2026-08-21 — **MEDGEN and ICTV from GitHub releases**, the two largest GitHub-hosted ontologies OLS
  lists and the term cap had skipped: MEDGEN 468,671 classes / 235,204 edges (10.5 min), ICTV 195,344 /
  195,329 (5 min), both properly labelled ("Pingueculitis", "Samektorquevirus hominid17"), indexed and
  allowlisted. Index now 1,266 ontologies · 15.33M terms.

  ICTV arrived as a *second* snapshot beside the one the OLS harvest had taken from the same URL, which
  should have been impossible: identical bytes (`file_hash` equal) ought to merge. They agreed on every
  concept, every edge, every relation and all 300,922 labels, and still hashed differently — because 19
  retired virus names assert more than one `IAO:0100001` replacement and the extractor took whichever
  the axiom iteration reached first. Content identity was therefore not a function of content. Fixed
  under item 28, with the finding worth keeping: the two ICTV snapshots are the evidence, and the same
  bytes now extract to one identity.

**Next iterations** are one command — `ops/terminology/harvest-ols-ingest.sh` (source expansion) and
`ops/terminology/harvest-obo-ingest.sh` (OBO release currency), both `<catalog> <snapshotDir> [--max N]`, idempotent,
skipping already-current acronyms and logging/skipping failures. Release history from GitHub is a
third — `ops/terminology/harvest-github-releases.sh`, taking a plan of `acronym repo asset-pattern` and bounded by
`--max-releases` / `--since`. Which sources can be followed rather than merely re-read is set out under
[Keeping Up With Sources That Move](#keeping-up-with-sources-that-move).

Ordered for the next unattended run, cheapest and most certain first. The catalog is
`$CEDAR_HOME/cedar-term/catalog.sqlite`; back it up before any write, and re-check roots and edges
after every refresh rather than class count alone (this is what caught FLOPO).

1. **Promote and verify FLOPO on staging.** Use the reviewed local candidate and source evidence
   described in item 16; preserve history and test browse, search, selection and old-version pins.
   Retain production unchanged until separately authorized after staging acceptance.
2. **Settle DDSS.** The catalog shows 807,061 classes and 800,850 edges as of 2026-07-29, contradicting
   the "re-ingest timed out; unresolved" note in reconciliation issue 12 — it is in neither allowlist. If
   the snapshot really is healthy this is a free promotion; the work is a browse/search check, not an
   ingest.
3. **Bulk-harvest the remaining OLS `fileLocation`s** (`ops/terminology/harvest-ols-ingest.sh --max N`). Open-ended, so
   bound it. Note these arrive unserved: a BioPortal-carried ontology still needs the differential gate,
   and one BioPortal lacks cannot be gated at all and is admitted on local verification (GEMET above).
4. **Add another OntoPortal instance** (EcoPortal, IndustryPortal — each needs its own API key).
5. **Grow version pairs** from dated OBO/GO release URLs, for diff coverage.

Not worth retrying: **OGG**, whose PURL still 404s upstream (checked 2026-08-06; the 2026-07-29 snapshot
stands), and **EO1**, deferred by decision (item 9 — its SKOS source declares `skos:broader` as string
literals).

## BioPortal Reconciliation Issues

A living log of every way the local terminology replica diverges from BioPortal, why, and what
we did about it. Compiled from the corpus-wide differential gate over the 1,214 ingested
ontologies (goldens + snapshots under `$CEDAR_HOME/cedar-term/gate-all/`). Kept for later review; append
new findings as they surface.

**Overarching finding.** Where the local replica and BioPortal disagree, the cause is far more
often a BioPortal artifact (or a place where our extraction is *more* correct) than a local defect.
BioPortal's `/classes/roots` in particular is not reproducible by any clean local rule, because it
reflects which `owl:imports` BioPortal happened to resolve at its own ingest time — inconsistent
across ontologies.

### Status Legend

- **BP-ARTIFACT** — BioPortal is wrong or inconsistent; local is equal-or-better. No local fix.
- **LOCAL-BETTER** — local is more complete/correct than BioPortal.
- **FIXING** — a local change is in progress.
- **OPEN** — needs a decision or further work.
- **EXTERNAL** — source-data / provenance issue, not something the extractor can fix.

---

### 1. Root Over-Reporting: Unresolved-Import Dangling References  — FIXED (Data), SERVING-BLOCKED

Import-heavy ontologies list far more roots than BioPortal (CL 250 vs 66; UBERON 53 vs 9). The
extras are classes an ontology *mentions* in an axiom (e.g. a restriction filler) but whose
defining ontology was not loaded, so they arrive **unlabeled and parentless** and look like roots.

- **Evidence.** CL's 184 extra roots are CHEBI (169), BFO (10), COB (2), PCL (1), all unlabeled;
  its agreed roots (ncbigene 38, CLM 25) are all labeled. `250 − 184 = 66` = BioPortal exactly.
- **Fix.** Suppress a root iff it is **unlabeled AND foreign-namespace AND has no labeled
  descendant** — a pure dead-end dangling reference that can hide nothing useful. Validated safe:
  CL 250→77, UBERON 53→7; **zero** roots removed from DOID/OBI/GO/CHEBI/MONDO/NCIT/ABA-AMB; CL keeps
  the 11 unlabeled entry points that lead to real content (no orphaning).
- **Note.** This makes us *cleaner than* BioPortal, not a match — a deliberate philosophy choice
  (2026-07-29): serve a clean tree rather than reproduce BioPortal's inconsistent root set.
- **Implemented (2026-07-29).** `SnapshotStore.pruneDeadEndImportRoots(acronym)` (+ unit test),
  called by `IngestJob` for new ingests; `PruneRootsBackfill` backfilled all 1,214 existing snapshots
  (14,532 roots pruned across 318 ontologies; root table is derived data, so version ids unchanged).
  Verified end-to-end in a `localOnly` instance: CL 250→77, UBERON 53→7, ABD 392→338, DOID 15
  unchanged; no locally-labeled or content-bearing root removed.
- **Serving live (2026-07-29).** Two follow-ons landed. (1) A wiring bug in
  `TerminologyServerApplication.buildTerminologyService` gated browse on the *search* provider's
  allowlist, silently requiring roots ⊆ search; fixed by resolving the provider over the union of
  the search and browse sets and gating each endpoint on its own allowlist. (2) The browse allowlist
  was **re-derived from the pruned snapshots**: browse-ready = misses no
  genuine own-namespace labeled BioPortal root and has a non-empty tree; label form/language
  differences (issue #7) do NOT exclude. Result: **1,145 browse-served** (from 806), including the
  import-heavy set. Verified live: CL 77, UBERON 7, GO 3, MONDO 4, ABD 338 all served local with
  zero outbound BioPortal calls; the 26 real-gap ontologies (BTO-EMMO, NDDO, …) correctly proxy.

### 2. Zero-Label Ontologies Emptied by the Root Prune  — FOLLOW-UP

Twenty ontologies carry no `rdfs:label`/`skos:prefLabel` at all (e.g. ACGT-MO: 1,754 concepts, 1,732
edges, **0 labeled**). Because every root is then unlabeled with no labeled descendant, the dead-end
prune (issue #1) removes *all* of them, leaving 0 roots — unbrowsable — so they are excluded from
the browse allowlist and proxy to BioPortal (which shows their unlabeled roots). Refinement worth
doing: `pruneDeadEndImportRoots` should never prune an ontology to zero roots (keep the originals
when the prune would empty it), so a label-less-but-structured ontology still browses locally.

### 3. Source Data Contains OWLAPI Parse-Error Artifacts  — EXTERNAL

Some ontologies' source files fail to parse cleanly, and OWLAPI emits placeholder classes in the
{@code http://org.semanticweb.owlapi/error#ErrorN} namespace. BioPortal ingests and displays these
(labeled "ErrorN"); our extractor also captures them, where they surface as unlabeled foreign roots.
Example: ABD has 54 such error roots (BioPortal shows all 392 roots including them; our prune drops
them, serving 338). Issue #1's prune removes them from the tree; the underlying source-file parse
failure is upstream and not fixable at ingest.

### 4. Root Over-Reporting on BioPortal's Side: Foreign / Meta Vocabulary  — BP-ARTIFACT

BioPortal roots external vocabulary that we correctly exclude: RDF/RDFS (`Datatype`, `Resource`,
`List`), FOAF (`Organization`), Dublin Core (`Agent`), SKOS (`Collection`), OWL-Time
(`TemporalEntity`), Protégé (`PAL-CONSTRAINT`), BIBO (`ThesisDegree`), and imported upper-ontology
IDs (`BFO_0000001`, `GO_0008150`, `NCBITaxon_1`, `OMIM_000000`).

- **Evidence.** Across the 25 pure-subset ontologies, 126 of 176 missing roots are these foreign
  classes; e.g. PO's only "gap" is `obo/NCBITaxon_1` ("root"), NIFSTD's is `obo/OMIM_000000`.
- **Verdict.** BioPortal artifact; local is cleaner. No fix.

### 5. BioPortal Misses Real subClassOf Edges We Captured  — LOCAL-BETTER

BioPortal reports a class as a root that in fact has a genuine `rdfs:subClassOf`/genus parent our
OWLAPI extraction captured.

- **Evidence.** One disease branch: BioPortal returns 197 direct children where 8 is correct (it
  dropped a `subClassOf` edge and dumped the orphans under the root). 50 such cases across the
  subset/mixed ontologies (e.g. BCIO `CHEBI_50906` → "realizable entity", JFO allergen → food
  allergy).
- **Verdict.** Local is more correct. The gate's directional invariant ("every BioPortal root is
  also a local root") holds for 1,099/1,191 (92%).

### 6. BioPortal Root Set Is Not Rule-Reproducible  — BP-ARTIFACT / OPEN

No clean local rule reproduces BioPortal's roots, because BioPortal resolves some imports and not
others, inconsistently. "Roots must be labeled" wrongly drops 433 ontologies to subset (BioPortal
roots legitimate unlabeled classes in ABA-AMB, ABD, …); "unlabeled AND foreign" still mismatches
because BioPortal roots unlabeled-foreign classes where it *didn't* resolve the import.

- **Verdict.** Matching BioPortal exactly would require downloading each import closure (heavy,
  offline-fragile, snapshot-ballooning). Rejected in favor of issue #1's cleaner-tree approach.

### 7. Genuine Own-Content Root Gaps  — EXTERNAL (Only 2 Across the Corpus)

Triage (2026-07-29) of the 26 ontologies the re-derivation excluded for "missing a genuine
own-namespace labeled BioPortal root". Their 490 missing roots break down as **480 "we captured a
`subClassOf`/genus parent BioPortal missed"** (BP over-roots; we correctly file the class under its
parent — the class is present and reachable, just not a root, so our tree is *more* correct),
7 foreign/artifact IRIs the own-namespace heuristic misread as own, 1 obsolete locally, and
**3 genuinely-absent own-content classes** across 3 ontologies: BTO-EMMO, NDDO (`NDDO_20000841`
"unclassified"), and OCRE (`.../OCRe/statistics.owl#OCRE200072` "Statistical concept"; OCRe is
multi-module and the statistics.owl module classes are not all ingested). Each looks like a
source-module/provenance quirk; all three are now in `task_9ea65cb1` (OCRE folded in 2026-07-29).

NIFDYS was flagged a fourth time but was a **false positive** of the own-namespace heuristic, now
fixed. NIF-Dysfunction is 34% imported GO / 31% PATO / 18% UBERON, its own `uri.neuinfo.org/nif/nifstd/`
only 4%, so the old dominant-namespace fallback wrongly called `obo/GO_` "own" and its 3 "absent" GO
roots looked like own-content gaps — and it wrongly *excluded* NIFDYS from browse (and mis-pruned its
snapshot). **Fixed (2026-07-29):** `SnapshotStore.ownIdspaces` now falls back to the dominant namespace
**among non-imports** (a curated upper/reference-ontology denylist), so imported content is never
mistaken for own. The 22 ontologies whose own-namespace changed
were re-backfilled (re-materialize + re-prune) to correct their snapshots. NIFDYS now serves its own
nifstd tree locally (10 roots). Genuine gaps stand at **3** (BTO-EMMO, NDDO, OCRE); **browse-served
1,187**.

The "we're more correct" classification was spot-verified against the raw source for
JFO (`allergen subClassOf food_allergy`), BCO, ICF, COSTART, and O3 — in every case the source
asserts the edge BioPortal dropped.

**Consequence for the browse allowlist (applied).** The gap test was refined to count only
own-content roots **absent** locally, not ones present-with-a-parent. That returned the 22
"more-correct" ontologies (HL7, MESH, JFO, GDMT, …) to browse-ready: **browse-served 1,164 → 1,186**,
verified serving trees more correct than BioPortal. Only BTO-EMMO, NDDO, NIFDYS, OCRE stay excluded
as genuine gaps.

#### Earlier Note (Superseded by the Triage Above): BTO-EMMO, NDDO  — EXTERNAL

Two ontologies genuinely miss a few of their *own* top classes: BTO-EMMO (4 EMMO classes:
Temporally/Spatially Fundamental/Redundant) and NDDO (1: "unclassified"). Only real own-content
gaps across all 1,191 gated (5 classes).

- **Status.** A separate session investigated (see memory `roots-gate-genuine-gaps-are-artifacts`):
  concluded these are source-data / provenance artifacts, not extractor bugs — the extractor
  already handles axiom-only class declarations. Spawned task `task_9ea65cb1`.

### 8. Un-Gatable Ontologies: BioPortal Roots 404/500  — BP-ARTIFACT

23 ingested ontologies could not be gated because BioPortal's own `/classes/roots` returned 404 or
500 for them (e.g. ADALAB-META, BFLC, BIBFRAME, BMT, CST). BioPortal-side gaps.

### 9. Label Disagreements Below the 98% Bar  — OPEN (Minor)

16 ontologies are root-set-equal to BioPortal but labels agree < 98% (e.g. AIDENTIFYAGE 75%, HECON
75%, NLN 80%). Cause is language / label-form differences (which of several labels is "the" label).
Not structural; revisit if it blocks specific ontologies.

### 10. Search Gate Not Feasible Corpus-Wide  — OPEN

The differential search gate replays specific usage targets; the broad corpus has none, and the
only generic probe (enumerate a whole ontology from BioPortal) is infeasible for giants
(NCBITaxon 762k classes). Corpus-wide gating is roots-only; search remains gated over the ~260
CEDAR-used ontologies with real usage atoms.

---

### 11. Label-Less Ontologies: Name Is the IRI Fragment  — FIXABLE (A9)

179 of the 1,214 ingested ontologies carry no `rdfs:label`/`skos:prefLabel`; the human-readable name
is the IRI fragment (ACGT-MO `#3DRadiotherapyPlanning`, APADISORDERS `#AIDS_(Attitudes_Toward)`,
BIOPAX `#BindingFeature`). BioPortal falls back to displaying the fragment, so its search/browse work;
we store `null` and return empty local search — so these correctly defer to BioPortal for now (found
while widening search-serving, roadmap A8: search local 186 → 1,034, these 179 excluded).

**Fix (A9):** when no label exists, derive one from the fragment (URL-decode, `_`→space, split
CamelCase) and store it in `pref_label`. Backfillable by UPDATE over existing concept IRIs (no
re-download); add to the extractor for new ingests. Unlocks the 179 for both search and browse
(→ ceiling ~1,213) and fixes their unlabeled browse trees.

### 12. QA Pass of the Locally-Served Corpus  — MOSTLY CLEAN; ~6 Genuinely Broken

After widening search+browse to ~1,213 (issues #1, #11), a quality pass checked whether the
newly-served ontologies serve *worse* than BioPortal. Method: local structural flags (opaque/code
labels; 0-edge "flat" hierarchies) then classification against the recorded BioPortal **goldens**
(roots + labels) to separate genuine extraction failures from legitimately flat/code ontologies —
no new BioPortal calls.

**Result: the corpus is mostly clean.** ~1,005 ontologies clearly good; ~34 flagged for opaque
labels and ~31 for 0 edges, but the golden comparison shows **most of those are fine**:
- Many 0-edge ontologies are *legitimately flat* — SKOS code lists (ISO639-1, MARC-LANGUAGES, …)
  where BioPortal also returns 0 roots. Keep serving.
- Many opaque-label ontologies are genuinely code-based; BioPortal is no better. Keep serving.

**Genuinely worse than BioPortal (golden-confirmed): ~6**, mixed causes/formats —
- no hierarchy where BioPortal has one: **EHDAA** (OBO, 2314/0 vs BP 1 root), **BSAO** (OBO, 104/0
  vs BP 8), **EO1** (SKOS, 25/0 vs BP 3);
- code labels where BioPortal has words: **FAST-GENREFORM** (SKOS), **DDSS** (OWL, 807k), **PECO**
  (OBO — hierarchy is fine, labels opaque).

**Root-cause probe (OBO `import:`):** a raw OBO with `import:` stanzas makes OWLAPI's obo2owl
converter fetch each import with a hardcoded loader config, so `MissingImportHandlingStrategy.SILENT`
is ignored and a server-error response (PECO's envo import → HTTP 520) throws
`UnloadableImportException`, aborting the parse. `IngestJob.stripOboImports` fixes this — verified:
stripped `peco.obo` → 3,163 classes, 3,356 subClassOf, 9,921 label annotations (vs 0/opaque stored).
But only **2 of 105 OBO** are 0-edge, so this is not widespread in the current corpus; the broken
snapshots are **stale** (ingested before the strip was effective), not a current-code bug.

**Caveat surfaced:** the A9 IRI-fragment fallback (#11) can *mask* a real label-extraction failure by
filling codes — so "has labels" ≠ "good labels." The golden comparison is the check.

**Action taken (re-ingest of the 6 with current code):**
- **Fixed → kept local:** PECO (own-class labels recovered — "plant exposure" etc. — + 3,356 edges)
  and FAST-GENREFORM (edges + real labels; some leaf LCSH `sh…` codes remain).
- **Still worse than BioPortal → deferred to BioPortal** (dropped from both allowlists, now
  **1,209 / 1,209**): EHDAA, BSAO, EO1 (still 0 edges after a fresh re-ingest — BioPortal has real
  labels + a tree we don't extract, likely a different/flattened source submission), and DDSS
  (807k — re-ingest **timed out** at the 600s cap; unresolved).

**Follow-ups:**
- DDSS: re-ingest with the big-heap/long-timeout retry harness (32g / 45min).
- EHDAA / BSAO / EO1: extractor investigation — why 0 edges from their OBO/SKOS source when
  BioPortal has a hierarchy (submission/serialization mismatch or an is_a/broader extraction gap).

The differential-as-quality-flag approach (serve local by default; goldens flag the few genuine
offenders; re-ingest or defer them) is validated: of ~1,214 held, only ~4 end up deferred for
quality, and BioPortal stays the fallback exactly where it is genuinely better.

### 13. Production Targets Reachable Only Through Imports  — OPEN (Deferred to BioPortal)

The paired constraint gate of 2026-12-08 resolved every distinct target of the 16 November
production snapshot on production and staging. Six classes and three branch roots that production
resolves are absent from staging's snapshots of CCONT, CHEAR, HHEARP, NDDO and DINTO, and templates
and elements reference them 13 times. None of them occurs in the retained raw source. Eight arrive
through the source's `owl:imports`, which BioPortal merged into its submission: CCONT imports EFO,
which supplies OBI `organism`; CHEAR imports COGAT and SIO; HHEARP imports HASCO; NDDO imports its
external module, which supplies `NCBITaxon_9606`. The ninth is DINTO's `owl:Thing`, which BioPortal
exposes as a class and CEDAR does not. One template also roots an OBI branch at `owl:Thing`, which
BioPortal answers with all of OBI. The first gate run missed it because production answered 503.

In an instance, a failed membership is a quality finding and does not block saving. In a template,
`controlledTermMembership` does block saving, and the picker's detail view answers 404 for these
terms. These five sources and COGAT (issue 14) are therefore served from BioPortal, as issue 12 does
for sources that serve worse than BioPortal. Issue 6 rejected fetching whole import closures. The
open choice is between ingesting only the imported classes that production constraints use and
leaving these sources on BioPortal. While they stay there, no constraint can pin a version of them.

### 14. Relative IRIs Resolved Against the Ingest Machine's Path  — LOCAL DEFECT (Open)

COGAT submission 8 declares its classes with relative IRIs such as `#trm_50b65ef129e23` and has no
`xml:base`. BioPortal resolved them against its own repository file, producing
`file:/srv/ncbo/repository/COGAT/8/cogat.owl#trm_50b65ef129e23`, and production artifacts store those
identifiers. CEDAR's ingest resolved them against the downloaded file's local path, so 4,051 of the
4,053 concepts in the served COGAT snapshot are identified as
`file:/Users/martin/CEDAR/cedar-term/prod/snapshots/COGAT/raw/…`. Older COGAT versions carry a
different path again (`/Users/martin/tmp/…`). An identifier that depends on where a file was
downloaded is never correct, and a term picked from this snapshot would store a workstation path in
an artifact. The three production COGAT targets fail on staging for this reason. CARRE's and
ALLERGYDETECTOR's `file:` IRIs are different: their publishers wrote those paths into the source, so
they are legitimate source content. Which base relative IRIs should resolve against, BioPortal's
published identifiers for a BioPortal-distributed submission or a retrieval URL, is a decision that
must precede re-ingesting COGAT.

### 15. SKOS Annotation Properties Served as Concepts  — LOCAL DEFECT (Fixed)

HRAVS is a SKOS vocabulary. Besides its `skos:Concept` value sets and values, the source declares 238
of its own identifiers as `owl:AnnotationProperty`, each describing a HuBMAP metadata field, such as
`HRAVS_1000010` with the preferred label `sample_id`. BioPortal does not serve them as classes and
answers 404 for each. The relation extractor made a concept of every subject with a
`skos:prefLabel`, so the snapshot of submission 215 held every field as a concept with no parent, and
staging returned 349 HRAVS roots where BioPortal returns 111. A term picked from them would store a
property in an artifact as a value.

The defect was not confined to HRAVS. On 2026-12-09, 27 of the 129 SKOS and relation-extracted
snapshots the local store serves held concepts that their source declares as annotation, object or
data properties, 1,081 in all. Besides HRAVS, they include GDMT and FDC-GDMT (139 each), DHMO (137),
HMIS033B (all 66 of its concepts), OPDRE (58) and about twenty VODANA-family vocabularies. BioPortal
answered 404 for every sampled identifier, no production constraint targets any of them, and every
one was already stored as a property. AAT was not measured, because its archive cannot be read
without a named main file.

The extractor now excludes a declared property unless the source also types it `skos:Concept`.
`PropertyConceptRepairJob` removed these concepts from copies of the 27 served snapshots, changing
nothing else. Staging has served the copies since 2026-12-09, and production since its switch to the
store the same day. Before that switch, HRAVS returned the same 111 roots and labels on staging as on
BioPortal-backed production, and 110 of its 111 value sets returned the same members. The remaining
one, "Sequencing reagent kit" (`HRAVS_1001081`), lacks `HRAVS_0000520` on staging because
BioPortal received a newer submission on 2026-12-08, which is source evolution rather than a defect.
The 421 production lookups that use the 27 sources show no regression.

One difference from BioPortal is deliberate. HIVHPVSCHISTOSOM places five districts under "District",
which its source declares as a property. Locally they are now roots. BioPortal keeps the edge but
answers 404 for "District", so its tree does not reach them.

Release 3.0.4 carries the extractor change and the repair job, so a new ingest no longer produces
the defect.

### Gate Outcome Snapshot (2026-07-29, Roots)

- Gated: 1,191 (23 un-gatable, issue #6).
- Raw exact-match ready: 791 → 806 → **browse-served live: 1,145** (re-derived from pruned snapshots).
- Excluded from browse: 26 real own-content gaps (issue #5), 20 zero-label empties (issue #10),
  23 un-gatable (issue #6).
- Import-heavy ontologies (CL, UBERON, GO, …) now serve clean pruned trees locally.

## Ingesting from Other Repositories

An investigation into ingesting ontologies from repositories beyond BioPortal and OBO Foundry, with a
new ingestion primitive and real, verified ingests across formats, serializations, versions, and
authorities. Everything below was run against live sources on 2026-08-01; the terminology server's
content-hash identity makes the *source* of an ontology irrelevant to its identity, and that is what the
results confirm on real data.

### What Was Added

Two small, tested additions to `IngestJob` generalize ingestion beyond the two hardcoded sources:

- **`DirectUrlSubmissionSource`** — downloads an ontology from *any* URL. `--source url --url <URL>
  [--format OWL|SKOS] [--backend <name>]`. It reports one synthetic submission and treats the content as
  public; identity stays the normalized content hash, so the same release from a different host or
  serialization merges rather than duplicating. This is the right primitive because the major registries
  (OLS, OntoPortal) are *discovery* layers that point at a file elsewhere — see below.
- **`--base-url`** — points `--source bioportal` at any OntoPortal instance (AgroPortal, EcoPortal,
  IndustryPortal, EarthPortal) instead of BioPortal. They run the same OntoPortal REST codebase, so the
  existing `BioPortalDownloader` works unchanged; each instance needs its own `BIOPORTAL_API_KEY`.

Both are covered by unit tests; the ingest module suite stays green (53 tests).

### What Was Proven (Real Ingests)

**19 snapshots of 18 ontologies from 9 distinct authorities**, spanning five serializations and both
extractors, with zero code changes per source after the two additions above.

| Serialization | Extractor | Examples (host) |
|---|---|---|
| RDF/XML OWL | OWLAPI | DUO, BFO, RO (OBO PURL); PROV-O (W3C); MAMO (GitHub); VARIO (vendor) |
| OBO | OWLAPI | BFO, PATO (OBO PURL) |
| Turtle | OWLAPI | EMI, BIOLINK (w3id); DCAT, W3C-Time (W3C); schema.org |
| gzipped OWL | OWLAPI | ROR (w3id) — `.owl.gz`, decompressed transparently |
| SKOS (Turtle + RDF/XML) | SKOS | UNESCO thesaurus; LCSH (id.loc.gov) |

Hosts exercised: OBO PURL, GitHub raw, W3C, w3id.org, schema.org, id.loc.gov, UNESCO, a vendor site, and
the AgroPortal REST API. The OWLAPI extractor auto-detects the serialization from content, so the
`--format` hint only chooses between the OWL and SKOS extractors.

#### Content-Hash Identity Is Source-, Serialization-, and Host-Independent

The headline result. The *same ontology content* produces the *same* `version_id` no matter where or how
it was fetched:

- **BFO across three authorities and two serializations → one hash (`5ddbbc94…`):** OBO PURL `bfo.owl`
  (RDF/XML), OBO PURL `bfo.obo` (OBO), and AgroPortal's REST download all extracted to the identical
  35-class model and merged to a single snapshot.
- **UNESCO thesaurus, two serializations → one hash (`14d6cd54…`):** the 4,595-concept SKOS thesaurus
  from `unesco-thesaurus.ttl` and from `unesco-thesaurus.rdf` produced the same `version_id`.

#### Versions Merge and Diff Correctly on Real Releases

Three dated PATO `.obo` releases were ingested as one ontology:

- 2022-12-15 and 2023-05-18 → the *same* `version_id` (`3ef9a582…`): byte-different files, identical
  extracted content, merged to one snapshot.
- 2024-03-28 → a *different* `version_id` (`d4aa8644…`).
- The `SnapshotDiff` of 2022 → 2024 reported `~3 changed concepts` and `+2 added edges` (with the
  `-[rdfs:subClassOf]->` predicate) — exercising the content-complete diff (changed concepts + edge
  predicates) on real version drift. A label-only change like this is exactly what an IRI/edge-only diff
  would have missed.

### The Repository Landscape

The registries that *look* like ontology hosts are mostly discovery layers; the real files live upstream.

**EBI OLS4** (`https://www.ebi.ac.uk/ols4/api`) — 282 ontologies, but **does not host downloadable
files**: `allowDownload` is `false` for every one, and the `/download` route serves the web app shell.
The real download is each ontology's `config.fileLocation`, which points at an OBO PURL, a GitHub raw
URL, or a w3id/vendor URL. OLS exposes only the currently loaded version (no history). So OLS is a
*catalogue* — harvest its `fileLocation`s and fetch them with `DirectUrlSubmissionSource`.

**OntoPortal instances** — AgroPortal, EcoPortal, IndustryPortal, EarthPortal, MatPortal run the same
REST API as BioPortal (`/ontologies`, `/ontologies/{ACR}/submissions`, `/download`), with real dated
submissions (proper version history). Each needs its own API key; a BioPortal key does not authenticate
elsewhere. AgroPortal has moved to `data.agroportal.eu` (260 ontologies) — reachable now via
`--base-url`. This is the one source type with first-class version history beyond BioPortal.

**Ontobee** — its `?format=owl|rdf|turtle` parameter is a dead end: it returned the ontology's HTML home
page, not the file (the extractor correctly rejected the non-ontology HTML). A different download route
is needed; not usable as-is.

**Linked Open Vocabularies (LOV)** — archives dated versions as files, e.g.
`lov.linkeddata.es/dataset/lov/vocabs/foaf/versions/2014-01-14.n3`. A clean small multi-version source.

**SKOS thesauri** (all direct-download, all ingest via `--format SKOS`):

| Thesaurus | URL | Serialization |
|---|---|---|
| UNESCO | `vocabularies.unesco.org/exports/thesaurus/latest/unesco-thesaurus.{ttl,rdf}` | Turtle / RDF-XML (small) |
| LCSH (LoC) | `id.loc.gov/authorities/subjects.rdf.gz` (full); single-concept `…/{id}.skos.rdf` (tiny) | RDF-XML |
| GEMET (EEA) | `www.eionet.europa.eu/gemet/latest/gemet.rdf.gz` | RDF-XML, gzipped |
| AGROVOC (FAO) | `agrovoc.fao.org/latestAgrovoc/agrovoc_core.nt.zip` | N-Triples, ~95 MB |
| Getty AAT | `aatdownloads.getty.edu/VocabData/full.zip` | N-Triples, large |
| EuroVoc | EU Vocabularies "Downloads" tab (versions 4.7–4.24) | handler-generated, not a static URL |

**W3C / community OWL** (small, direct): schema.org (`/version/latest/schemaorg-current-https.{ttl,rdf}`,
dated at `/version/N/`), PROV-O (`www.w3.org/ns/prov-o.owl`, `prov.ttl`), Time (`www.w3.org/2006/time.ttl`),
SKOS (`www.w3.org/2009/08/skos-reference/skos.rdf`), FOAF, Dublin Core Terms.

**GO release server / OBO PURL / Zenodo** — dated OBO releases at
`release.geneontology.org/{date}/ontology/go-basic.obo`; OBO PURLs (`purl.obolibrary.org/obo/{x}/releases/{date}/{x}.owl`)
are the reliable versioned front door. Zenodo blocks headless downloads (403); prefer the PURL for the
same artifact.

**GitHub releases** — the second source of first-class version history, and the only one that reaches
ontologies no OntoPortal carries. Of the 279 OLS ontologies with a downloadable location, 208 sit
behind an OBO PURL and **24 are served straight from GitHub** (`raw.githubusercontent.com` or a
release asset). A `raw` URL on a branch is worth no more than any other current-file URL, but a
*release* is dated, immutable, and carries named assets whose URLs never move, and the whole list
comes back from one API call. Measured 2026-08-20:

| Ontology | Repository | Releases | Span |
|---|---|---|---|
| MEDGEN | `monarch-initiative/medgen` | 100+ (API page cap) | 2024-09 → 2026-08, weekly |
| EDAM | `edamontology/edamontology` | 30 | 2014-06 → 2026-06 |
| ICTV | `EVORA-project/ictv-ontology` | 19 | 2025-07 → 2026-07 |
| PREFER | `Multiomics-Analytics-Group/prefer_ontology` | 8 | 2025-10 → 2026-07 |
| SRAO | `FAIRsharing/subject-ontology` | 6 | 2019-09 → 2025-06 |
| COVOC | `EBISPOT/covoc` | 3 | 2020-08 → 2022-10 |

Not every repository releases: GOLD publishes none and SIO's last was 2015, so for those a branch URL
is all there is.

### Recommendations / Next Steps

- **Two ingestion modes cover the field.** `--source url` for anything with a stable file URL (OLS
  `fileLocation`s, W3C, SKOS dumps, LOV dated versions); `--source bioportal --base-url` for OntoPortal
  instances, which additionally give real submission history. These map onto roadmap item 12.
- **Harvest OLS as a catalogue**: read `fileLocation` from `/api/ontologies?size=300` and feed each to
  `--source url`. (Skip the two `file:///nfs/...` entries; they are not downloadable.)
- **SKOS is fully supported** end to end, including serialization-independent identity — the thesaurus
  world (AGROVOC, UNESCO, GEMET, LCSH, EuroVoc) is ingestable today.
- **Small gaps worth a follow-up:** the `--backend` provenance label applies only to `--source url`; a
  `--source bioportal --base-url agroportal` snapshot still records backend `bioportal` (the
  `declared_version` and base-url distinguish it, but the authority is not labelled). And Ontobee needs a
  working download route if it is ever wanted.
- **Version history** beyond BioPortal comes from three places: OntoPortal submissions, dated OBO/GO
  release URLs, and GitHub releases. OLS and most direct-download vocabularies expose only the current
  release, so an ontology reached through a `fileLocation` gives one snapshot however often it is
  harvested.

### Keeping Up with Sources That Move

Every harvest so far has been a one-off: a driver run by hand, against whatever the source held that
day. That is enough to *acquire* an ontology and not enough to *follow* it, and the two differ in what
they cost. Acquiring is a download; following means knowing when the source has moved, which nothing
in the store currently asks.

Three properties decide how a source can be followed, and they cut across the repositories rather than
along them.

**A source that enumerates its versions can be followed exactly.** BioPortal and the other OntoPortals
list submissions; GitHub lists releases. In both cases one API call returns every version with its
date, and comparing that list against the catalog says precisely what is missing. This is the only
kind of source where "up to date" is a question with an answer.

**A source that serves one file can only be re-read.** An OLS `fileLocation`, a w3id URL, a thesaurus
dump, a `raw.githubusercontent.com` path on a branch: each serves whatever it holds now, with no way
to ask what it held before or whether this differs from last time without fetching it. Content-hash
identity makes the re-read cheap in storage — identical bytes merge into the snapshot already held —
but it costs the download every time, and it can never recover a version that passed unobserved.

**A source with dated addresses can be followed backwards.** OBO PURLs take a release date, and the GO
release server is a directory of them, so history is reachable by asking for dates rather than by
being told which exist. Useful for filling in, unhelpful for noticing a change.

The strategy follows from the split. For the enumerable sources, poll the version list on a schedule
and ingest what the catalog lacks — cheap, exact, and the only ongoing work worth automating.
`harvest-github-releases.sh` does the GitHub half of this and `backfill-tail.sh` the BioPortal half;
neither runs on a timer yet, which is what item 29 is for. For the single-file sources, re-read on a
much slower cadence and accept that the yield is a snapshot only where the file has changed since the
last pass — the OLS re-ingest of 2026-08-20 measured that yield at **8 ontologies out of 120**, which
sets the expectation for how often a re-read is worth its download.

Two costs are worth stating before any of this runs on a schedule.

A poll that ingests everything it finds will bury the store in near-duplicates. MEDGEN releases weekly,
so following it from 2024 is 100 snapshots of one ontology, most differing in a handful of concepts.
`--max-releases` and `--since` exist for that reason, and the useful default is the newest few plus
whatever specific older releases a template actually pins.

Ingesting from a second source also moves the `latest` tag, which repoints what production serves.
Where the point is currency — the OBO Foundry refresh, whose whole purpose is that BioPortal's newest
submission lags the real release — that move is correct. Where the point is a copy to compare against,
it is not, and the tags have to be recorded and put back. The OLS re-ingest did exactly that: 7 tags
restored, so 8 new snapshots became available to pin without changing what anything resolves to today.
Nothing in the tooling distinguishes these two intentions; the operator does, and gets it wrong
silently.

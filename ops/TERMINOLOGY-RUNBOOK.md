# CEDAR Terminology — Runbook

Operating CEDAR's terminology platform: the local content-addressed store, multi-authority ingestion,
ontology ranking signal refresh and shadow selection telemetry, the terminology server that serves
it, and `cedar-embeddable-term-picker` (CETP). Open work, design models, and API contracts live in
[TERMINOLOGY-ROADMAP.md](./TERMINOLOGY-ROADMAP.md) — including
[The Model](./TERMINOLOGY-ROADMAP.md#the-model) and
[The Search API](./TERMINOLOGY-ROADMAP.md#the-search-api).

Sibling runbooks:

- [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md) — running the CEDAR stack the terminology server sits
  in, and the port map.
- [FRONTEND-RUNBOOK.md](./FRONTEND-RUNBOOK.md#cee) — the CEDAR Embeddable Editor, the other Angular Web Component
  in the estate and the setup the picker follows.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Inspect the catalog and snapshot identities | [The store](#the-store) |
| Check a running deployment's inventory, storage and index coverage | [Terminology in Monitoring](#terminology-in-monitoring) |
| Schedule checks, stage and approve releases | [Server-managed release checks](#server-managed-release-checks) |
| Ingest or rebuild | [Ingestion](#ingesting), [publication and interruption](#publication-interruption-and-cleanup), [index rebuilding](#index-rebuild-performance) |
| Serve or relocate the store | [Serving](#serving-the-store), [host migration](#moving-the-store-to-another-host) |
| Refresh ontology ranking signals, evaluate priors, or roll up shadow telemetry | [Ontology ranking and telemetry](#ontology-ranking-signals-and-shadow-telemetry) |
| Diagnose search results or latency | [Store routing](#which-store-answers), [ontology filters](#checking-ontology-filter-completeness), [slow lookups](#when-a-lookup-is-slow) |
| Verify a term against constraints | [Exact membership](#exact-identifier-membership-verification) |
| Review prior terminology research lessons | [Terminology lessons](TERMINOLOGY-LESSONS.md) |
| Build or verify the offline FHIR ValueSet corpus | [FHIR ValueSet corpus](#fhir-valueset-corpus) |
| Enrich older snapshots or migrate a catalog | [Versioned properties](#versioned-properties-in-ontology-snapshots), [catalog conversions](#one-time-catalog-conversions) |
| Develop and distribute the term picker | [Run](#running-the-picker), [build and test](#building-and-testing-the-picker), [release](#releasing-the-picker) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## Research and analytics

Start with [terminology lessons](TERMINOLOGY-LESSONS.md) for prior decisions, evidence limits
and the conditions for repeating a study, and the private
[research notebook](https://github.com/metadatacenter/cedar-research/blob/main/NOTEBOOK.md)
for the preserved December 2026 findings.

Keep the public repositories limited to methods, source code and tests with synthetic examples.
Keep raw captures, instance rows, credentials and machine registrations outside Git.

### FHIR ValueSet corpus

For the terminology store, ingest the five pinned packages into a fresh candidate in order
(`hl7.fhir.r4.core@4.0.1`, `hl7.fhir.r5.core@5.0.0`, `hl7.fhir.us.core@7.0.0`,
`hl7.fhir.uv.genomics-reporting@3.0.0`, `hl7.fhir.uv.ips@2.0.0`). Check the package digests
with `FhirPinnedCorpusVerificationTest`. This set yields 1,299 nonempty canonical sources
and 1,351 distinct snapshots. R4 and R5 `message-events` and R4 `v3-policyHolderRole`
declare complete content without publishing any concepts. The 3.0.10 ingester can register
two empty snapshots from these entries. Use the corrected ingester and run `--verify --deep`
before activation. Replaying into a populated catalog alone cannot remove a previously
registered empty snapshot. Inventory any references before reconciling historical entries.

Use [the shared contract](https://github.com/metadatacenter/cedar-test-artifacts/tree/develop/contracts/fhir)
and [fhir_corpus.py](terminology/fhir_corpus.py) with Python 3 and curl. From `$CEDAR_HOME` run

```sh
python3 cedar-development/ops/terminology/fhir_corpus.py fixtures
python3 cedar-development/ops/terminology/fhir_corpus.py build
python3 cedar-development/ops/terminology/fhir_corpus.py verify
```

`fixtures` checks the synthetic definitions offline. The release tooling CI suite exercises
these and disposable test archives. Only `build` downloads missing packages. Use `build --offline`
to reconstruct a snapshot from cached archives. `verify` reads the pinned archives locally,
recreates the expected bytes and checks every file, selected case and inventory count.
All commands accept `--contract DIR` and `--cache DIR` for isolated checkouts and runs.

The default cache is `$CEDAR_HOME/.cedar/corpora/fhir`. Store archives under `packages/<sha256>.tgz`.
Use the snapshot path printed by the tool. Each manifest gets a separate directory under
`snapshots/`. Read `indexes/value-sets.jsonl` relative to that directory. Each row gives the
canonical and business version, package key, original resource SHA-256 and relative `path`
under `value-sets/`. Look up package metadata in `indexes/packages.json`. An optional
`expansion_path` points to the embedded expansion copied under `expansions/`. These are
publisher-supplied results. The tool never calls a terminology service.

On a digest mismatch, keep the suspect archive for diagnosis and try an isolated cache.
Review the source release before changing a pin. Update selected cases and expected counts
together, run the three commands against a clean cache and repeat verification offline.
Keep licensed and authenticated collections such as VSAC separate from the public download.

### FHIR coverage experiment

After verifying the corpus, use the built Java 17 artifact library with dependencies, validator
classes, terminology application JAR and TypeScript CommonJS distribution. Run from
`$CEDAR_HOME` with Python 3.10 or later and Node. Use a fresh output directory for each run.

```sh
out=$(mktemp -d "$CEDAR_HOME/.cedar/reports/fhir-coverage.XXXXXX")
for release in 4 5; do
  curl --fail --location --output "$out/r$release-expansions.tgz" \
    "https://hl7.org/fhir/R$release/hl7.fhir.r$release.expansions.tgz" || exit 1
done
python3 cedar-development/ops/terminology/fhir_coverage.py "$out" &&
python3 cedar-development/ops/terminology/fhir_members.py "$out" &&
python3 cedar-development/ops/terminology/fhir_report.py "$out"
```

The first pass tests direct membership rules through both JSON-LD and YAML libraries. Test IRIs
encode code identities reversibly. Never publish these artifacts. The second checks both expansion
archive digests and uses the offline Java evaluator with isolated code systems and read-only local
snapshots. The workstation must have HP, SO, NCIT, LOINC and DCM. Compare recorded pins in
`membership.jsonl` before comparing runs. The final pass writes `verdicts.csv` and `summary.json`.
Keep all output outside Git. A flat verdict describes a rule's structure. Only the HL7 column
compares actual members to a published expansion. The local column uses the same ontology data
for both computations. See the [research notebook](https://github.com/metadatacenter/cedar-research/blob/main/NOTEBOOK.md)
for the cohort limits.

### Controlled terms in the designer and editor

In the designer, choose **Constraints → Edit** on a controlled field to open CETP.
**Selected terms** lists the draft constraints. Use the search below it to add
individual terms, branches, ontologies or value sets. **Done** returns the draft
to CED, which checks the existing default and asks before clearing one that would
be lost. **Cancel** leaves the field unchanged.

To check data entry, open the field in CEE and search for an expected answer.
Record the release and branch depth when reporting a result. Search and exact
membership verification answer different questions. A search result, a membership
verdict, a recorded answer and a scientifically appropriate answer are four
different observations.

CEE searches the controlled-term field's constraints without using answers from
other fields to promote choices. Remove `config.contextualSuggestions` from host
configuration when upgrading. The updated editor ignores that key. CEE 2.0.48
and development builds that included the feature retain it until replaced.

## Exact identifier membership verification

`POST /bioportal/validate-term` accepts `{ "termIri": "…", "valueConstraints": { … } }` using the
field's complete `_valueConstraints`, including source identity, release pins, ontology/class/branch/
value-set constraints and actions. Do not submit a label query or a reduced list of acronyms. The
HTTP 200 response carries `status`, `code`, `message` and the unchanged `iri`; malformed requests
return 400. Verification status is `passed`, `failed`, `notChecked` or `unavailable`.

The verifier checks exact identifiers against the declared source/release and hierarchy depth. It
applies the same delete/move membership effects as integrated search. A pinned release never falls
back to the current remote release. All declared sources must be checkable for a positive verified
result; partial coverage remains unavailable. With no membership constraint, existence has not been
checked. Bounded remote hierarchy traversal also reports unavailable when it cannot finish. These
facts are independent of save policy: failed instance membership is quality, while a known failed
template default cannot be saved.

Remote replies must establish both the exact identifier and requested ontology identity. Provisional
fallback cannot substitute a term from another ontology. A regular lookup outage followed by a
provisional 404 remains unavailable; only a wholly definitive absence can fail membership. Malformed
class or hierarchy responses are unavailable evidence, not empty result sets.

The local SQLite branch search and integrated retrieval honor finite `maxDepth` values and omit
the branch root. Exact membership can accept the root. Check each operation independently and
use a genuinely permitted term when a journey expects all quality findings to clear.

Integrated-search move actions use the constraint source's release when a term needs a fallback
lookup. A term absent from that snapshot is omitted, even if latest contains it. A missing release
or conflicting releases for the same fallback source returns 422 `pinnedVersionUnavailable`.
The result's identifier and label come from the selected snapshot, so a moved value cannot escape
that pin merely because it did not match the query. Unpinned fallback keeps latest behavior.

## Integrated Retrieval Windows

`POST /bioportal/integrated-retrieve` pages the ordered concatenation of explicit classes,
ontologies, branches and value sets. The offset is relative to the complete concatenation, so
an upstream page may begin before the requested window. Retrieval retains that page's internal
offset and fills only the remaining requested capacity. `totalCount` covers all sources, and
terms appearing in multiple sources remain repeated; pagination does not deduplicate overlaps.
The HTTP offset adapter accepts unaligned offsets and returns the requested offset/limit metadata.

For a branch with positive `maxDepth`, integrated retrieval walks child levels to identify
eligible descendants, then retains their upstream descendant order before counting or paging.
Depth 1 includes direct children; depth 2 also includes grandchildren. Omitted or zero depth
retains unlimited traversal. The branch root remains excluded. The same filtered population
supplies counts and result windows, including when mixed with other sources. Child and parent
lookups encode the full IRI, so fragment-bearing identifiers also work in membership verification.
This retrieval contract does not change the separate integrated-search candidate behavior above.

Explicit `version` pins on retrieval sources resolve only that local snapshot. This includes
ontology, branch, value-set and enumerated-class sources. A missing release, an unavailable local
backend or one that cannot honor pins returns 422 `pinnedVersionUnavailable`; retrieval never
substitutes the latest release. Pinned explicit classes absent from their release are omitted.
Unpinned sources retain their existing backend. Mixed pinned/unpinned requests keep source order,
overlaps, depth limits and the same global offset/count contract.

## Term Identifiers in JSON and Transport

Term identifiers in JSON are raw absolute IRIs: `+`, `%2B`, `%25` and `%2F` retain their literal
spelling. A raw `http://example/term+` and `http://example/term%2B` identify different terms.
Search, moved-term fallback and pinned retrieval preserve that distinction. For compatibility,
a fully encoded identifier such as `http%3A%2F%2Fexample%2Fterm%252B` is decoded exactly once;
it identifies the raw IRI ending in `%2B`. Outbound path construction encodes the raw identity.

The class HTTP path requires transport encoding of the entire IRI. The current Jetty connector
rejects encoded percent signs before dispatch, so class GET for an IRI with a literal percent
escape is still a separate limitation; JSON lookup paths and direct service lookups support it.

## Local Class Lookup Responses

`GET /bioportal/ontologies/{acronym}/classes/{id}` returns the class object for an existing
locally served term. A missing term in a known local ontology returns 404 with the standard
`CedarError` JSON envelope (`status`, `statusCode`, `errorKey`, and `message`). Encode the full
term IRI as one path segment, including fragments and embedded slashes. The HTTP boundary
translates absence; internal service lookups may still return null. Store failures and upstream
errors retain their existing error handling and must not be interpreted as missing terms.

## The Store

The store is `$CEDAR_HOME/cedar-term`. Four parts of it answer or record requests:

- `catalog.sqlite` — every ontology the store knows, every snapshot of each, the `latest` tag, and
  additive ontology ranking tables (`ontology_signal`, `ontology_base_prefix`, `ontology_prior`,
  `signal_fetch_run`). Its `ingest_event` table records retrievals separately from snapshot identity.
- `search-index.sqlite` — the cross-snapshot full-text index, one current version an ontology,
  rebuilt from the catalog rather than authored.
- `snapshots/<ACRONYM>/<version-id>.sqlite` — one file a release, holding its concepts, labels,
  edges and closure.
- `telemetry.sqlite` — separate WAL-mode append-only SQLite file beside `catalog.sqlite` storing
  non-PII picker selection events (`POST /search/selections`, table `picker_selection`) via a
  bounded non-blocking async queue so UI writes never contend with `catalog.sqlite` readers.

The ingest also keeps what it downloads. Each ontology's `snapshots/<ACRONYM>/raw/` holds every
source file under its content hash, as `<hash>.gz` when the ingest compressed it or `<hash>.raw`
when the source served it already compressed. These originals are the only copy of a release that
BioPortal may since have withdrawn, and re-extracting a release, as the property backfill does,
reads them. Beside each original the ingest writes an uncompressed working copy for the parser,
`<hash>.gz.expanded` or `<hash>.raw.expanded`, occasionally with a further `.noimports` variant.
Nothing reads a working copy once its ingest has finished, and the next ingest of that release
writes it again, so working copies can be deleted.

Measured on 2026-10-07, the store held 1,266 ontologies and 5,400 catalogued snapshots in 133 GB, of
which about 59 GB answers requests:

| Part | Size | Answers requests |
|---|---|---|
| Catalogued snapshots | 47.4 GB | yes |
| Search index | 11 GB | yes |
| Catalog | 4 MB | yes |
| Working copies | 62.6 GB | no |
| Original downloads | 4.5 GB | no |
| Snapshot files the catalog does not record | 2.7 GB | no |

A snapshot file the catalog does not record cannot be served. Those on disk in October 2026 were
left by runs in August.

Delete the working copies while no ingest is running. The command removes a working copy only when
its original is beside it:

```bash
find $CEDAR_HOME/cedar-term/snapshots -path '*/raw/*' -type f -name '*.expanded*' \
  -exec sh -c 'for f; do [ -e "${f%%.expanded*}" ] && rm -- "$f"; done' sh {} +
```

Keep the catalog, the catalogued snapshots and the originals in a backup off the workstation. The
index is derived and rebuilds in minutes, so a backup can leave it out.

### Snapshot identity and ingest history

The catalog keeps one snapshot per `(source system, acronym, content hash)`. Ordinary ingestion only inserts a
snapshot: encountering the same hash preserves both its catalog metadata and its existing file,
including link metadata outside the content hash. It returns the catalog's existing file path even
when the new invocation requested another output directory. A missing catalogued file is an error
requiring restoration; a later download must not silently replace the original observation.

Every completed shared-ingester attempt appends an `ingest_event`. A successful event points to its
snapshot; a failed attempt has no snapshot pointer and retains any archive that was successfully
downloaded before the failure. Each event records the backend, submission selector, declared version
and source release date separately from its start, download-completion and completion timestamps.
`raw_file_path` is catalog-relative and `raw_file_hash` identifies the original download bytes
before archival compression. Multiple events can point to one snapshot and one raw archive, or to
different raw archives that normalize to the same snapshot. Success history, snapshot registration
and tag changes commit together. Error types are retained without error messages or credential-bearing
request URLs. An abrupt process termination can leave a raw archive but no completed event; the
history is a record of completed attempts, not a scheduler or a crash-recovery journal.

Offline property extraction appends a `reextract` event referring to the retained archive, with no
new retrieval timestamp. Other explicit maintenance backfills remain separate operator repairs.
The audit API only appends events. Historical identifiers remain as recorded even if an operator
explicitly retires a snapshot or runs the old identity-cutover tool.

Schema initialization migrates older catalogs once: each existing snapshot contributes one event
marked `kind=legacy, status=unknown`, containing only the provenance still in that row. It does not
invent retrieval times or raw paths, nor reconstruct overwritten earlier ingests. Snapshot rows,
files, version hashes and tags are unchanged. Back up the catalog before upgrading it.

Inspect a source's history with SQLite (or `CatalogStore.ingestHistory`, which resolves raw paths):

```bash
sqlite3 -header -column "$CEDAR_HOME/cedar-term/catalog.sqlite" \
  "SELECT kind, status, version_id, backend, released_at, retrieved_at, completed_at, raw_file_path
   FROM ingest_event WHERE acronym='EPA-PFAS' ORDER BY completed_at, rowid;"
```

Source release dates may be absent. `released_at` is never filled with a local retrieval date.
The existing constraint `effectiveDate` convention remains the source release day, falling back to
the snapshot's first-observed ingest day when no source release is known. That fallback is a CEDAR
observation date, not an upstream publication claim, and repeated retrievals no longer move it.
No additional version or presentation keywords are needed in constraint JSON/YAML.

### Release Pins, Code Mappings and Backfills

The behavior below is implemented and tested in the working tree of `cedar-terminology-server` and
`cedar-resource-server`. It is not yet released, so no host runs it.

**A pin resolves exactly.** A stored `version.id` names one release of one source. Search,
retrieval, hierarchy, descriptions, properties, membership, expansion, code verification and
code-system translation either serve that release or report it as not held. None falls back to a
tag, a date, a declared version or `latest` that reads the same. A bare string typed into a lookup
can still name a tag, a date or a declared version. A declared version seen only on an ingest event
resolves to the snapshot that event registered.

**A code carries its mapping.** Every code resolution and verification returns
`resolution.codeMapping`: the release, the digest of its notation map, whether its notations were
captured, the case setting, the policy revision and the derivation rule, under one identifier. To
check a stored answer again, send the mapping back as `codeMapping`, either its identifier or the
whole object, with the code. The answer is then given under that mapping or reported
`unavailable`; it is never given under another. `notationsCaptured: false` means only the IRI the
code system derives was checked, so a code not found is not an authoritative negative. A code that
names several terms fails with `controlledTermCodeAmbiguous` and lists each candidate with its own
verdict. Send the IRI of the term meant. The resource server forwards `codeMapping` unchanged.

**Every raw-file backfill verifies its archive.** `--backfill-labels-from-raw`,
`--backfill-definitions-from-raw`, `--backfill-notations-from-raw` and `PropertyBackfillJob` accept
a retained download only when its bytes, or one archival gzip layer of them, give the snapshot's
`file_hash`. A file with the expected name and other bytes is skipped in favor of one that matches,
and with none the snapshot is counted as a rejected archive and left untouched. Rows and the
completion marker commit together. The marker records `revision:file_hash`, so a revision bump
reprocesses populated snapshots. Every source system is reached: select one source with
`SYSTEM:ACRONYM` or every system's source of an acronym with the bare acronym. A snapshot whose
identity covers every name never receives labels in place. A notation backfill archives the map it
replaces, so an earlier `codeMapping` still replays. The summary separates sources, filled,
reprocessed, already current, asserting none, no matching download and failures, with rejected
archives among the failures. A fresh ingest records every marker as current, so a backfill skips it. A
backfill re-extracts the download under the document base the snapshot recorded, with the imports
its ingest archived. A snapshot from before import manifests whose document imports something it
does not bundle is refused and counted under `unarchivedImports`, because its ingest fetched that
import and the result could differ. `--legacy-live-imports` fetches such imports again; that gives
an answer, not a reproduction, so use it only when re-ingesting is impossible.

**Deep verification covers every release.** `IngestJob CATALOG SNAPSHOTS --verify --deep`
recomputes the identity of every snapshot that holds concepts or properties, the same rule ingest
applies, in the canonical form the snapshot names. It reports property-only releases separately and
counts the snapshots identified in the length-prefixed form. It also reports any notation map whose
rows no longer give its recorded digest.

**A refresh of identical content keeps the served snapshot.** When a candidate's identity equals
the served release, activation keeps the retained file and builds the index from it. A clean index
rebuild then reproduces the activated index. The FHIR package ingester likewise never replaces a
held file.

**New snapshots are identified in the length-prefixed form.** Every ingest, refresh, FHIR
extraction and property enrichment names `CEDAR-content-v2` in `meta['content_hash_format']` before
computing the identity. A snapshot without that key keeps its original (v1) identity, which still
verifies. The [pre-release cutover](#pre-release-content-form-cutover) gives every held release a v2
identity as well.

**No local path becomes a document base.** A document that writes a relative IRI takes its concepts'
IRIs from the base it is read under. Ingest reads each download under its retrieval URL, under a
distributor's published base where one is listed, or, with no URL, under
`cedar-ingest:/<sourceSystem>/<acronym>/<fileHash>`. COGAT submission 8 is listed under
`file:/srv/ncbo/repository/COGAT/8/cogat.owl`, the base its identifiers were published under.

**Ingest archives the imports it fetches.** An import is read from the download's own archive when
it bundles one. Otherwise ingest fetches it over `http` or `https` only, with timeouts, at most 10
redirects and at most 4 GiB, and keeps it gzip-compressed as `snapshots/<ACRONYM>/raw/imports/<sha256>.gz`.
A capture that fetched or missed an import also writes a manifest beside it,
`<rawFileHash>-<sha256>.json`. A replay reads only the archive, checks each document's SHA-256 and
keeps a recorded miss missing, so it needs no network. Back up `raw/imports/` with the originals. A
refresh candidate carries its imports and activation publishes them before the catalog changes.

**New snapshots record how they were extracted.** `meta['extraction_provenance']` names the
extractor and its configuration, the label policy revision, the OWLAPI and RDF4J releases, the document IRI
with the rule that chose it (`basePolicy`), and how many concepts resolved under the `file` scheme.
`meta['extraction_imports']` lists each import read, with its document, origin and SHA-256, the
manifest a replay reads, and each import that could not be read, with the reason.
`meta['root_policy']` records the browse-root rule, and `meta['content_v1_framing_hazards']` counts
values holding a tab, line feed or NUL. Older snapshots carry none of these keys.

The development ingest uses OWLAPI 5.5.1 and RDF4J 5.0.2. Build the matching
`cedar-parent` before the terminology server. Label policy `label-choice-2` uses
Unicode code-point order for tied labels in Manchester Syntax because the parser
delivers axioms in an unordered batch. Document order still applies where recorded.
To reproduce an older extraction, keep the matching toolchain, source bytes,
document base and import archive. A changed projection gets its own content ID.
Retain the original snapshot for existing pins.

New RDF and OBO extractions record `propertyPolicy` as `owl-properties-2` in
`extraction_provenance`. OWLAPI includes `owl:sameAs` and `owl:differentFrom` in
the signature of SWRL identity tests. Those tests alone do not make either IRI a
selectable object property. A declaration, property atom or ordinary property axiom
still counts. Earlier snapshots lack this policy field. Preserve their stored rows.

When changing parser dependencies, test JSON-LD discovery on the packaged ingest
classpath. RDF4J 5.0.2 names the GlassFish provider in its service descriptor.
Removing that provider can break format detection even on non-JSON input. Check
for duplicate classes and run the archived replay after adjusting exclusions.

**Review ownership before freezing a fresh capture.** Follow the [source review procedure](#reviewing-source-identifiers)
on all retained submissions before filtering the catalog. A freeze copies the binding in the
catalog, including any error in it.

**Identities can be frozen for every release.** `IngestJob CATALOG SNAPSHOTS
--freeze-snapshot-identities [--apply]` records the current name, IRI and namespace of every release
that has no `snapshot_identity` row and whose source has an IRI, in one transaction. It changes no
answer, and a second run freezes nothing. A release whose source has no IRI yet keeps reading its
source, because the first IRI set for a source fills in every release. Clearing an IRI now freezes
the earlier releases first.

**Raw identity in the report.** `ContentHashReport` reads raw identity from `file_hash` and the raw
hashes of successful ingest events, and prints, per ontology, the number of releases, raw identities,
stored identities, structure-only and full recomputations, merges and drift.

### Pre-Release Content-Form Cutover

Before versioned terms are released, the store moves to the length-prefixed canonical form
(`CEDAR-content-v2`), so that every pin published from then on uses it. New snapshots are already
identified in that form. The cutover gives each held release its v2 identity without rewriting any
v1 file: it preflights the source, prepares and deeply verifies the candidate copy (both v1 and v2
identities, non-empty content, notation-map digests, and concept/property counts) **before**
entering the catalog transaction or moving `latest`, preserves original `ingested_at` so as-of-date
ordering and undated `effectiveDate` display never shift with conversion order (`latest-first` and
`all-first` agree completely), records the v1→v2 pairing in `snapshot_content_cutover` so v1 and v2
count as one logical release in discovery without double-counting, and writes a deterministic
`CEDAR-content-cutover-v1` mapping classifying each entry as `format_equivalent` or
`review_required`. Every v1 identity remains resolvable. The commands are implemented and verified
on isolated copies, not yet run against staging or production.

Rehearse on a disposable copy of the entire store and a matching isolated Mongo restore.
Build the release classpath as in [Ingesting](#ingesting). Stop services and freeze all writers.
Checkpoint SQLite and check for pending WALs. Take a tested database backup and a full store
backup including raw files, manifests, every snapshot and the index. Keep the originals offline.
Supply the absolute paths and verified isolated Mongo target below. Keep credentials out of logs.
Use Bash with a private backup root outside both stores.

```bash
set -euo pipefail
umask 077
: "${STORE:?isolated store}" "${BACKUP_ROOT:?external backups}" "${MONGO_URI:?isolated Mongo}" "${DB:?database}"
STORE=$(cd "$STORE" && pwd -P)
BACKUP_ROOT=$(cd "$BACKUP_ROOT" && pwd -P)
case "$STORE/" in "$CEDAR_HOME/cedar-term/"*) exit 1 ;; esac
case "$BACKUP_ROOT/" in "$STORE/"*|"$CEDAR_HOME/cedar-term/"*) exit 1 ;; esac
RUN=$(mktemp -d "$BACKUP_ROOT/pin-cutover.XXXXXXXX")
JOB=org.metadatacenter.terms.ingest.IngestJob
CP="$CEDAR_HOME/cedar-terminology-server/cedar-terminology-server-ingest/target/classes:$(cat "$STORE/ingest-cp.txt")"
TOOL="$CEDAR_HOME/cedar-development/ops/artifacts/cedar_version_pin_cutover.py"
CAT="$STORE/catalog.sqlite"
INGEST=(java -Xmx10g -cp "$CP" "$JOB" "$CAT" "$STORE/snapshots")
PINS=(python3 "$TOOL" --mongo "$MONGO_URI" --db "$DB" --catalog "$CAT")
cp -pR "$STORE" "$RUN/before"
cmp "$CAT" "$RUN/before/catalog.sqlite"
"${INGEST[@]}" --prune-orphans
"${PINS[@]}" --inventory-only --json "$RUN/before.json"
```

Use the CLI with PyMongo, a local `mongod` for the disposable tests and Python 3.10 or newer.
Reconcile `templates`, `template-elements`, `template-fields`, `template-instances` and
`value-constraints` counts against the database backup, including published versions.
Require five collection UUIDs and a nonempty inventory. Verify any zero count independently.
Use `before.json` to identify every pinned source. Unmapped pins are expected before conversion.
Investigate unscoped, ambiguous and conflicting identities and reconcile caches with definitions.
Retain baseline tags, historical selectors and file checksums.

Before running any cutover or cleanup, verify catalog reference accounting (`--prune-orphans`
dry-run). Routine `catalog.sqlite.refresh/` directories are ignored without disabling protection
for sibling and `backups/` catalogs; reconcile every reported file before considering deletion and
never delete files merely to make verification pass.

**1. Re-ingest COGAT and the sources whose extraction fetches imports.** These run first so that the
release each source serves carries its document base and its archived imports. Run after the
cutover, a re-ingest of unchanged content would find the cutover copy under the same identity and
keep it, without the capture. A re-ingest of unchanged content run first has the identity the cutover
computes, and the cutover pairs the old release with it instead of copying (flagging any reused
destination whose `fileHash`, notation-map state, or frozen IRI differs as `review_required`). The
re-ingests need network access and the BioPortal key.

```bash
BIOPORTAL_API_KEY=$CEDAR_BIOPORTAL_API_KEY java -Xmx10g -cp "$CP" $JOB \
    "$STORE/catalog.sqlite" "$STORE/snapshots" COGAT
```

While BioPortal's current COGAT submission is 8, it is read under BioPortal's repository file and
`latest` moves to it. If a newer submission is current, it is read under its retrieval URL. In that
case also ingest submission 8 with `--submission 8`, which leaves `latest` where it is. No served
COGAT concept should name a local directory, so this query prints `0`:

```bash
f=$(sqlite3 -readonly "$STORE/catalog.sqlite" "SELECT s.file_path FROM version_tag t JOIN snapshot s
    USING (source_system, acronym, version_id) WHERE t.tag='latest' AND t.source_system='bioportal' AND t.acronym='COGAT'")
test -n "$f"
count=$(sqlite3 -readonly "$STORE/$f" "SELECT count(*) FROM concept
    WHERE iri GLOB 'file:/*' AND iri NOT GLOB 'file:/srv/ncbo/repository/COGAT/*'")
printf '%s\n' "$count"
test "$count" = 0
```

The 2026-12-20 probe of the workstation's latest releases lists the 217 BioPortal sources whose
documents request a remote import (`$CEDAR_HOME/.cedar/reports/owl-import-audit-20261220/probe-report.json`).
Re-ingest each and stop promotion if the source list is missing or any required re-ingest fails:

```bash
: "${CENSUS:?verified import census for this store}" "${EXPECTED_IMPORTS:?reconciled count}"
python3 - "$CENSUS" "$EXPECTED_IMPORTS" > "$RUN/import-sources.txt" <<'PY'
import json, re, sys
with open(sys.argv[1]) as stream:
    names = sorted({x["acronym"] for x in json.load(stream)["rows"]})
if not names or len(names) != int(sys.argv[2]) or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", n) for n in names):
    sys.exit("Missing, unexpected or invalid import sources")
print(*names, sep="\n")
PY
while IFS= read -r acronym; do
  BIOPORTAL_API_KEY=$CEDAR_BIOPORTAL_API_KEY "${INGEST[@]}" "$acronym" </dev/null
  printf '%s\n' "$acronym" >> "$RUN/import-completed.txt"
done < "$RUN/import-sources.txt"
cmp "$RUN/import-sources.txt" "$RUN/import-completed.txt"
```

Check the census digest and exclusions against the inputs. The earlier count is host-specific.
Check successful events, archived imports and tags against the approved submissions, including
COGAT. Missing raw input, a failed event or an incomplete capture stops the run.

Each re-ingest keeps the source's imports under `raw/imports/` and records them in the new snapshot.
A changed import or a newer submission gives a new identity, so compare each new release with the
one it replaced (concepts, edges, properties, labels, defaults, and exclusions) before patching
artifacts. Concept and edge counts are the first check:

```bash
sqlite3 -readonly -header -column "$STORE/catalog.sqlite" "SELECT acronym, version_id, submission_id,
    class_count, edge_count, ingested_at FROM snapshot WHERE source_system='bioportal'
    AND acronym IN ($(sed "s/.*/'&'/" "$RUN/import-sources.txt" | paste -sd, -))
    ORDER BY acronym, ingested_at DESC;"
```

**2. Convert the required sources.** Combine the historical pin inventory and the re-ingest
list, including COGAT, in `$RUN/all-sources.txt`. Use one held `SYSTEM:ACRONYM` per line. Check
that this list covers every historical pin. The second pass covers every latest. Earlier space
estimates were 10.5 GB for latest and 54.9 GB for full history.

```bash
test -s "$RUN/all-sources.txt"
ALL=()
while IFS= read -r key || [[ -n "$key" ]]; do
  [[ "$key" == ?*:?* && "$key" != -* ]] || exit 1
  ALL+=("$key")
done < "$RUN/all-sources.txt"
(( ${#ALL[@]} > 0 )) || exit 1
cutover_scope() {
  local name=$1
  shift
  "${INGEST[@]}" --content-format-cutover "$@" --mapping "$RUN/$name-dry.json"
  "${INGEST[@]}" --content-format-cutover "$@" --mapping "$RUN/$name.json" --apply
  cmp "$RUN/$name-dry.json" "$RUN/$name.json"
  "${INGEST[@]}" --content-format-cutover "$@" --mapping "$RUN/$name-repeat.json" --apply
  cmp "$RUN/$name.json" "$RUN/$name-repeat.json"
}
cutover_scope all --all-releases "${ALL[@]}"
cutover_scope latest
```

Stop on any failure. Earlier successful pairs may already be committed. A differing registered
copy is held for review and cannot advance `latest`. Check every retained v1 tag. Compare both
scopes with the inventory, including every historical release of a source whose latest moved
during re-ingestion. Verify the v1 and v2 identities, auxiliary rows, map archives, source IRI
and file provenance. Review every `review_required` pair separately. A workstation identifier
requires an identifier migration. Compare the before and after `version_tag` tables explicitly.
A workstation IRI warning can appear even when the conversion advanced a tag on the copy.
Keep the copy isolated until the identifier changes have been reviewed.

**3. Freeze every release's source identity.** Run it dry, then with `--apply`. On a copy of the
workstation's catalog it froze 5,479 of 5,827 releases and left 348 whose source has no IRI yet.

```bash
java -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" --freeze-snapshot-identities
java -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" --freeze-snapshot-identities --apply
```

**4. Backfill notations on the served releases.** Verify each intended v2 tag first. After
reassigning a legacy source, retain the verified raw input in its source-qualified directory
on the ingest machine. For example, a legacy `snapshots/EPA-PFAS/raw` download belongs under
`snapshots/epa/EPA-PFAS/raw` for replay. Check the uncompressed digest against `file_hash`
for gzip-wrapped legacy inputs. Keep the original. Both search and roots allowlists must
include `epa:EPA-PFAS` for the qualified key. Test a saved member and an absent pin through
the running server, since a catalog lookup alone does not exercise the allowlists. Raw backfills
preflight every target read-only before opening a writer, refuse missing/damaged files and
unarchived imports without mutating rows or markers, and exit non-zero on any failure. A copy keeps
its original's completion markers, so a release already filled is skipped.

```bash
java -Xmx10g -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" \
    --backfill-notations-from-raw --current-only
```

**5. Verify and rebuild the index.** Deep verification must be clean (`0` failures, `0`
hash mismatches, `0` notation-map mismatches, `0` unresolvable `latest`, `0` unexpected orphans).
The index lists each source's `latest`, which the cutover moved, so rebuild it whole before search
offers the v2 identities.

```bash
java -Xmx10g -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" --verify --deep
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    "$STORE/catalog.sqlite" "$STORE/search-index.sqlite" --force
```

**6. Revalidate conversion and inventory before artifact writes.** Source freezing or notation
backfill can change a verification receipt. Regenerate both mappings on the final files, review
differences against the earlier pass and verify the tags still match the rebuilt index. Rebuild
again if any tag moved. Keep catalog and snapshots frozen from this point.

```bash
cutover_scope verified-all --all-releases "${ALL[@]}"
cutover_scope verified-latest
MAPS=(--mapping "$RUN/verified-all.json" --mapping "$RUN/verified-latest.json")
"${PINS[@]}" "${MAPS[@]}" --strict --json "$RUN/inventory.json"
```

The tool joins on `(sourceSystem, acronym, oldVersionId)` and refuses conflicts, missing pairs
and stale file receipts. Reconcile both mapping sets, collection counts and every category in
`inventory.json`. Resolve `review_required`, `workstation_term_iri`, `malformed_pin`, `unmapped`,
`unscoped_pin`, `ambiguous_source_iri` and `source_iri_conflict` before proceeding. A blocker
quarantines the whole artifact and linked caches. Check every `blocked_dependency`. Strict mode
aborts before replacing any document. A limited inventory cannot authorize an apply.

```bash
RECOVERY=(--catalog-backup "$RUN/before/catalog.sqlite")
"${PINS[@]}" "${MAPS[@]}" --strict --apply "${RECOVERY[@]}" \
    --backup-dir "$RUN/journal" --json "$RUN/apply.json"
"${PINS[@]}" "${MAPS[@]}" --strict --apply "${RECOVERY[@]}" \
    --backup-dir "$RUN/repeat" --json "$RUN/repeat.json"
```

Require verified documents to equal modified documents and repeat rewrites to be zero. Protect the
journal as private data. It stores the plan, exact pre-images, expected post-images and progress.
Recover any interrupted pass before retrying. A second journal cannot restore the first pass.
Reopen staging to controlled validation only after reconciliation.

**7. Deployed staging gate (required before production approval).** With authorization,
deploy the tested services on staging, confirm binary versions and validate the migrated copy.
1. Run `cedarcli test e2e` against the deployed stack.
2. Verify that both a retained v1 pin and its rewritten `newVersionId` resolve to the same concepts,
   labels, edges, and properties, and that an absent exact pin, `"latest"` object pin, unknown
   `codeMapping`, and conflicting `sourceIri` fail closed across terminology and resource endpoints.
3. Run targeted persisted replay: verify a submitted code via `POST /value-constraints/{id}/validate-term`,
   record `resolution.codeMapping`, change the notation map on an isolated staging fixture and
   show the saved mapping still reproduces the original verdict. Test both ID and complete object.
   Require a negative control with a mapping the server does not hold.
4. Repeat the rollout checks in the [roadmap's rollout item](TERMINOLOGY-ROADMAP.md#release-and-rollout).
Keep production gated until all staging checks pass with zero unexplained discrepancies.

**Joint recovery rehearsal.** Keep services stopped and freeze all writes. Verify the original
backup checksums, all affected files, the database and the journal before starting. If multiple
passes changed documents, reverse them in order from newest to oldest, restoring the original
catalog with the first pass. In the procedure above the repeat must have made zero changes.

```bash
"${PINS[@]}" --rollback --backup-dir "$RUN/journal" "${RECOVERY[@]}"
cmp "$CAT" "$RUN/before/catalog.sqlite"
```

The journal binds the observed Mongo hosts, database and collection UUIDs or the exact file-tree
root, mapping inputs,
catalog and backup. Stop on any changed or deleted document, target mismatch or invalid backup.
Resolve drift and rerun the same recovery. The tool rejects `--force` to protect later edits. Reconcile the restored BSON
bytes and revisions with the independent backup. The journal restores documents and catalog only.

Restore the full pre-run snapshot tree, including in-place enrichments and retained raw inputs,
from `$RUN/before`. Preserve the displaced files separately for investigation. Compare file
checksums and historical selectors, run `--verify --deep` and `--prune-orphans` in report mode,
then rebuild the search index with the command in step 5. Compare indexed source IDs, release
IDs, counts and latest tags against the baseline. Recheck pins and saved answers before resuming
traffic. Require a successful recovery rehearsal on staging before authorizing production.

### Terminology in Monitoring

Open **Monitoring → Terminology** (`/terminology`) with `MONITOR_READ`. This page is read-only.
**Reload** reads the report again. The timestamp shows when Terminology measured it. Requests
within five minutes reuse the measurement, including file sizes. No request contacts an upstream
publisher or starts an ingestion.

- **Inventory** lists catalog source acronyms. Several acronyms can identify one ontology.
  Collections have their own count. A release counts once per source file hash, while each retained
  extraction counts as a snapshot. Choose the acronym to see the current tag, version hashes,
  snapshot dates, class and edge counts, sizes and recorded attempts. Last ingest uses only successful
  `ingest` events. An unknown value can coexist with a dated legacy snapshot.
- **Storage** shows logical bytes in decimal units for the configured databases and their sidecars,
  referenced snapshot files, and other files under the catalog's sibling `snapshots/` directory.
  A hash-named SQLite file there without a catalog reference is reported separately. Another catalog
  or an in-progress ingest may still need it. The report counts aliases of a file once. Use the
  [cross-catalog dry run](#publication-interruption-and-cleanup) to check ownership before cleanup.
  Backups elsewhere and filesystem free space are outside this total.
- **Health** compares the active index's version IDs with the catalog's `latest` tags, checks for
  missing files and shows the latest failed attempts that have no later successful ingest.
  Local routing reflects the configured search and browse lists. **Current** means the index matches
  the local tag and the file and ingestion checks found no outstanding issue. It makes no claim
  about newer releases upstream or the integrity of a snapshot's contents.

Monitor relays `GET /terminology-report` and `GET /terminology-report/{acronym}` to the same
paths on Terminology with the caller's credential. Both services require `MONITOR_READ`.
The first response contains the complete inventory so the browser can sort, filter and page it
locally. The second loads a single source's history. An unknown source returns 404. An unavailable
local store returns 503. If just the index is unavailable the report still answers with
`indexAvailable: false` and the UI marks index measurements unavailable.

### Restoring provenance from a catalog backup

Match a historical catalog to the current one by `(acronym, version_id)`, and verify the normalized
content hash of each current snapshot before restoring any metadata. Require agreement on the
catalog's class count, edge count, hierarchy status and license tier. Extractor-reported counts can
differ from the normalized tables' counts; retain those recorded counts and use the content hash as
the identity check. Verify retained download bytes against their recorded raw hashes: decompress
archives created as `.gz`, but hash `.raw` files exactly as downloaded.

Restore original snapshot provenance from the evidenced earlier row: declared version, release date,
first ingest time, format, raw hash, backend, submission selector and source date. Keep its current
file path, content hash and content counts. A later property-enriched snapshot is a distinct version:
correct its inherited source metadata only when its lineage and identical raw-file hash establish
the connection, retaining its own creation time, raw hash and content identity. A different archive
does not establish the same upstream release metadata merely because the earlier class graph matched.

The local restoration on 2026-10-28 recovered all 116 original records overwritten by the August OLS
harvest, using `catalog.sqlite.bak-before-ols-harvest-20260820`. All 116 original archives and all 116
later archives verified. Of their 116 property-enriched descendants, 61 also needed source-metadata
correction and used identical original archives; 23 already had correct source metadata; 32 used
different archives and retained their own provenance. All 177 affected snapshot content hashes were
verified, and every snapshot file remained byte-identical through the repair. Tags, index files and
unrelated catalog tables were unchanged.

The repair appended 177 `legacy` history entries carrying the restored metadata and verified archive
references. It preserved all existing history, including the overwritten states. Retrieval times
remain unknown; completion times come from the recorded historical ingest/creation timestamps.
No new retrieval or upstream publication was invented.

The local evidence bundle is `$CEDAR_HOME/.cedar/reports/provenance-restore-20261028/`: the immutable
repair plan, source/byte-hash checks, guarded Python repair script, pre-repair catalog backup,
rehearsal and concurrent-change refusal results, and `restoration-result.json`. Applying holds the
catalog writer reservation and commits all updates and audit inserts together. It refuses a row
that differs from the planned before-state; a repeated apply makes no changes. Preserve the bundle
with the store backup. A plan belongs to the catalog it was checked against and must not be reused
against a different deployment.

### Catalog tag integrity

A tag references a snapshot by both vocabulary acronym and version hash. Schema initialization
detects the older `version_tag.version_id REFERENCES snapshot(version_id)` declaration and migrates
it transactionally to the composite foreign key. It preserves tag values and row IDs, custom indexes
and triggers, and the connection's previous foreign-key enforcement setting. Migration refuses an
invalid source/snapshot reference or an unexpected table shape, leaving the original tag table intact.
It does not choose another release or drop a bad reference. Repeated initialization does not rebuild
an already-correct table. Ordinary `CatalogStore.setTag` writes also check the scoped target in the
same SQL statement, including on connections with SQLite foreign-key enforcement disabled.

The local catalog was migrated on 2026-10-28 after a backup and a full-copy rehearsal. All 1,267 tags,
5,401 snapshot records and 5,579 ingest-history records remained unchanged. Both SQLite's integrity
check and its full foreign-key check pass. The historical provenance-restoration report retains the
pre-migration diagnostic; the current verification is in
`$CEDAR_HOME/.cedar/reports/tag-foreign-key-20261028/`. A clean foreign-key check prints no rows:

```bash
sqlite3 -readonly "$CEDAR_HOME/cedar-term/catalog.sqlite" 'PRAGMA foreign_key_check;'
```

### Search index

The index file carries three SQL indexes, `term_by_acronym`, `term_by_iri` and `name_by_term`, and
`SearchIndexJob` creates all three. A file built before `term_by_iri` existed does not have it, and
nothing reports the absence. A corpus-wide search fetches the names of a page of hits by IRI alone,
because hits drawn from the whole corpus carry no acronym to narrow by, and without `term_by_iri`
that lookup scans all 15.3 million terms. It runs twice a request, once for classes and once for
branches. Measured 2026-08-25, adding the index took a corpus-wide search for "disease" from 32
seconds to 1.8 seconds. Confirm a store has it, and add it to one that predates it with the
terminology server stopped. Building it takes a few seconds and about 0.8 GB.

```bash
sqlite3 $CEDAR_HOME/cedar-term/search-index.sqlite \
  "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='term';"
sqlite3 $CEDAR_HOME/cedar-term/search-index.sqlite \
  "CREATE INDEX IF NOT EXISTS term_by_iri ON term(iri);"
```

Each indexed term records one parent: the one its release's own path runs through, which is the
first of its direct parents by IRI, leaving out a genus edge another parent implies. A search row
names the chain that parent starts, and the tree the row opens draws the same chain. An index built
before 2026-10-23 recorded whichever parent a scan of the snapshot reached first, which follows
internal row ids, so some of its rows name a chain their tree does not draw. In the workstation's
index, 225,153 of 15,333,667 terms in 250 ontologies carried such a parent, 346 of them in DOID and
3,823 in UBERON. A full rebuild took eleven minutes on 2026-10-23. Rebuild an older index whole,
with a classpath built for the current version (see [Ingesting](#ingesting)), and copy it to any
host that serves it:

```bash
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    $CEDAR_HOME/cedar-term/catalog.sqlite $CEDAR_HOME/cedar-term/search-index.sqlite --force
```

A snapshot's identity is a content hash over its own concepts, labels and edges, so correcting a
snapshot in place changes the release's identity rather than repairing it. Re-ingesting is the
repair, and it mints a new version id. **The file name is not the identity** — 219 of the 5,400
catalogued snapshots are named something other than their `version_id`, written under an older
rule, and the catalog's `file_path` is what resolves a snapshot.

```bash
sqlite3 $CEDAR_HOME/cedar-term/catalog.sqlite \
  "SELECT n AS releases, COUNT(*) AS ontologies
     FROM (SELECT acronym, COUNT(*) n FROM snapshot GROUP BY acronym)
    GROUP BY n ORDER BY n;"
```

## Ingesting

`IngestJob` takes one ontology from BioPortal, an OBO PURL or a URL; `SearchIndexJob` rebuilds the
index from what the catalog holds. Both need a runtime classpath, kept beside the store rather than
in `/tmp`, which is swept:

```bash
cd $CEDAR_HOME/cedar-terminology-server
mvn -q -pl cedar-terminology-server-ingest -am install -DskipTests
mvn -pl cedar-terminology-server-ingest dependency:build-classpath \
    -Dmdep.outputFile=$CEDAR_HOME/cedar-term/ingest-cp.txt -DincludeScope=runtime
```

A missing classpath file leaves only the classes directory, and every ingest then dies on
`NoClassDefFoundError` in under a second — which reads as a thousand failures rather than as one
missing file. The drivers below refuse to start without it.

```bash
CP="$CEDAR_HOME/cedar-terminology-server/cedar-terminology-server-ingest/target/classes:$(cat $CEDAR_HOME/cedar-term/ingest-cp.txt)"
BIOPORTAL_API_KEY=$CEDAR_BIOPORTAL_API_KEY java -Xmx10g -cp "$CP" \
    org.metadatacenter.terms.ingest.IngestJob \
    $CEDAR_HOME/cedar-term/catalog.sqlite $CEDAR_HOME/cedar-term/snapshots DOID
```

`--submission <id>` takes one named release rather than the current one, `--all` takes every release
a source offers, `--valuesets` files the acronym as a value-set collection, and `--source
obofoundry|url` draws from somewhere other than BioPortal. Ingest is idempotent on the content hash
and refuses to overwrite a good snapshot with an empty extraction, so a re-run costs a download.

### Resource descriptions and public links

The four CEDAR controlled-term constraint kinds (ontology, branch, class and value set) accept the
same optional `links` object in core JSON and YAML. Instances continue to record only the selected
identifier and label. Selecting two sets writes two constraints, each with its own links.

```yaml
links:
  landingPage: https://comptox.epa.gov/dashboard/chemical/details/DTXSID8031865
  icon: https://registry.example/assets/source.svg
```

`landingPage` is the human-facing page for that particular constraint resource or selected term.
`icon` is an image URL, not a provider name or rendering token. Both are optional; omit `links` if
neither is known. The object is closed to these two keys and accepts only absolute HTTP(S) URLs
without credentials. There are no provider-specific members. The example icon above is illustrative;
the EPA adapter currently supplies landing pages without an icon. The normal fallback link icon
remains available. A failed image falls back to that link treatment.

Version remains in the existing top-level constraint `version` object; links carry no separate
version category. A public site may show its current record even when CEDAR uses a pinned snapshot.
The page does not assert which release the selected constraint uses. Canonical `sourceIri`, service
`sourceUri` (JSON `uri` for an ontology), and term identifiers retain their existing meanings and
spelling. A landing page is never substituted for any of them.

The canonical links schema is
`cedar-model-validation-library/schema/valueConstraintsLinksFieldContent.json`. All four constraint
items reference it. The Java validator validates stored artifacts; the Java artifact library reads,
writes and validates the links value. The TypeScript model uses a generated runtime validator from
the same schema, not merely a compile-time interface. Both libraries preserve links through JSON and
YAML. CETP validates incoming links using that TypeScript validator, and the designer preserves them
when converting the picker result to core constraints. Java integrated-search DTOs use the core
`ConstraintLinks` reader even when their surrounding mapper accepts legacy constraint fields.

`POST /resources/description` resolves one identity reference without expanding a constraint or
changing a selection. It still takes a reduced API reference: `type` (`class`, `branch`, `ontology`,
`valueSet`, or `property`), `sourceAcronym`, optional `sourceSystem` and canonical `sourceIri`,
`termIri` for a class/property or `termBaseIri` for a branch/value set, and optional `version`.
The pin uses the existing `id`, optional `effectiveDate`/`declaredVersion`, or `"latest"`.
Ontology references have no term field. This projection is validated by the endpoint's JSON Schema;
it is not the complete core artifact constraint. Consolidating that reference projection is tracked
in the roadmap.

The response contains `constraint` (the resolved reference) and optional `links`. Search hits,
source blocks and hierarchy entries carry `links` directly. Source blocks retain `authorityLabel`
for their existing repository display. Missing links are omitted, not serialized as `{}`. Missing
sources, resources or exact pins return 404; invalid references return 400. A missing pin is never
substituted with latest. Unpinned legacy BioPortal references outside the store retain their public
link convention; that link does not assert membership or remote availability.

For multiple visible references, `POST /resources/describe` accepts one to 100 items
in at most 256 KiB. Each item has a unique, nonblank `key` of at most 128 UTF-16 units
and a `reference` with the single-resource shape. For example, send
`{"items":[{"key":"source","reference":{"type":"ontology","sourceAcronym":"NCIT"}}]}`.
A successful response contains `results` in request order. Each echoes its key with either
`description` or a CEDAR `error`. Check each result even on HTTP 200. A duplicate key
invalidates the envelope. A missing release affects only its reference. The server bounds
the response at 512 KiB and shares a resolved release for repeated lookups within a batch.

CEE keeps stored labels readable while resolving links. It deduplicates references, limits
concurrent requests to four, retries smaller batches on HTTP 413 and uses the single route
when the batch route returns 404, 405 or 501. HTTP 401 or 403 clears the editor's cache and
cancels outstanding lookups. A per-item refusal removes only that description.

Clients can request `application/vnd.cedar.resource-revision+json` on the existing batch
route. For a server that issues validators, send each validator alongside its original
reference using the negotiated request type. Only the matching cached description can
satisfy an unchanged result. `GET /resources/revision?source=NCIT&source=CL` accepts up to
100 distinct sources and supports `If-None-Match`. CEE checks visible sources about once a
minute, pauses background work on hidden pages and rechecks descriptions after a source
change. A validated description expires after 15 minutes even without a source signal.
This bounds staleness for presentation edits on older pins. With legacy servers, successful
floating descriptions expire after one minute and pins after five minutes. Description
resolution establishes neither field membership nor scientific suitability.

The endpoint schema is
`cedar-terminology-server-core/src/main/resources/contracts/terminology-links.schema.json`.
Its links definition is checked against the core model fragment, and generated client types import
`ConstraintLinks` from the TypeScript model. Regenerate or check the API types from `$CEDAR_HOME`:

```bash
python3 cedar-terminology-server/tools/generate-terminology-types.py \
  cedar-embeddable-editor/src/app/modules/shared/models/generated/terminology-links.ts \
  cedar-embeddable-term-picker/src/app/search/generated/terminology-links.ts
# Add --check to verify both copies.
```

Adapters supply `SourcePresentation` during ingestion. This internal link-template configuration is
stored as `resource_presentation_v1` in snapshot metadata and excluded from the semantic content
hash: correcting a public URL must not mint a vocabulary release. BioPortal and EPA adapters supply
profiles; other sources can implement that hook or pass `--presentation <file.json>` to `IngestJob`.
This operator input is JSON; the artifact constraints themselves support both JSON and YAML.

```json
{
  "sourceSystem": "example-registry",
  "authorityLabel": "Example Registry",
  "links": {
    "class": {"landingPage":"https://registry.example/record?iri={termIri}","icon":"https://registry.example/icon.svg"}
  },
  "resourceLinks": {
    "urn:example:set:one": {"landingPage":"https://registry.example/lists/one"}
  }
}
```

The backend expands `{sourceAcronym}`, `{sourceIri}` (ontology pages), `{termIri}`, `{termBaseIri}`
and `{version.id}` as URL-encoded components. `{termIriRaw}` is available when an adapter declares
that the identifier is its public page. A version placeholder requires a resolved version. Only
absolute HTTP(S) URLs without credentials are emitted, with international paths encoded for transport.
Per-resource overrides replace type defaults; an empty override suppresses the inherited links.
Profiles contain public URLs, not API credentials. Stored profiles must use the current object shape;
the server does not translate old link arrays, icon tokens, resource-type aliases or placeholder names.
Update any older stored profile explicitly before deploying this reader. Only the profile metadata
may change: vocabulary tables, catalog versions and tags must remain intact. This metadata is excluded
from the content hash, so correcting its format does not require a new vocabulary version.
Snapshots without profiles emit no links. The reader has no provider-specific URL defaults, and
an unheld source or version returns 404 from the description endpoint. Search remains available
when link metadata is absent. BioPortal URL patterns belong to its ingest adapter, just as EPA's do.
The existing BioPortal image is served publicly at `/resources/icons/bioportal.png`, and its absolute
URL is supplied by the backend like any other icon. `{serviceBase}` uses the public HTTPS terminology
host derived from `CEDAR_HOST`, not the private inter-service HTTP address.

For a store ingested before profiles were recorded, back up the catalog and snapshots, then use the
offline backfill below. Its default is a read-only report. Applying inserts the adapter's current
profile only where catalog provenance is `bioportal` and the metadata key is absent, across every
held release. It never replaces an existing profile, changes vocabulary tables, registers a version,
or moves a tag. Other providers remain untouched. No API key, network access or index rebuild is needed.

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.BioPortalLinksBackfill \
  $CEDAR_HOME/cedar-term/catalog.sqlite
cedarcli native stop microservice terminology
java -cp "$CP" org.metadatacenter.terms.ingest.BioPortalLinksBackfill \
  $CEDAR_HOME/cedar-term/catalog.sqlite --apply /path/to/bioportal-links-journal.jsonl
cedarcli native start microservice terminology
```

Build the ingest classpath as above. Applying holds the same catalog writer reservation as ingestion
and cleanup, and commits each snapshot's single metadata insert separately. The append-only JSONL
journal records the exact file, catalog version, absent previous value and inserted value before each
write, then records its commit. A rerun skips completed snapshots and resumes missing ones. If the
process is interrupted, finish the backfill before starting the read-only server; do not run ingestion
concurrently. Preserve the journal with the backup. To undo a recorded insert, first confirm the stored
value still equals that journal entry's value, then delete only that metadata key; never overwrite a
later correction or change vocabulary/version records.

CEE consumes `links` in the existing source and selected-value link slots. Embedded links are used
when available; otherwise the resolver uses the template's source identity and exact pin. It keeps
stored labels visible, coalesces identical in-flight reads and bounds its memory cache. Batch reads
and cross-surface invalidation remain in the roadmap. Multiple selected sets keep separate links;
integrated search computes and deduplicates their union. A new provider using supported interactions
requires an adapter or configuration and ingestion. A new interaction requires an agreed shared
frontend enhancement.

### Targeted EPA PFAS value sets

`EPA-PFAS` is a native EPA collection, with `sourceSystem: "epa"` and canonical collection IRI
`https://metadatacenter.org/terminology/value-sets/epa-pfas`. It appears in the existing picker's
**Value sets** results. Choose either method list for an ordinary controlled-term field, or select
both lists on the same field to accept their union. Each selected list retains its own EPA SRS
link in the specification; no combined page or PFAS-specific authoring controls are needed.
Publishing the template freezes the sets to the current snapshot;
the populated instance keeps the chemical's CompTox IRI and label. The existing broad bridge-backed
PFAS field remains available.

The initial collection contains EPA Method 533, EPA Method 537.1, and their union. The live import
on 2026-10-27 contained 25, 18 and 29 distinct substances respectively. Membership comes from the
[EPA SRS method lists](https://cdxapps.epa.gov/oms-substance-registry-services/), not PFASSTRUCT or
the broader CompTox drinking-water list: the latter includes additional ammonium salts. The UCMR5
list also includes lithium, so it is not itself a PFAS-only set.

After building the ingester and its classpath above, source the normal native profile and run:

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.IngestJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" \
    "$CEDAR_HOME/cedar-term/snapshots" EPA-PFAS --source epa-pfas
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" \
    "$CEDAR_HOME/cedar-term/search-index.sqlite" --acronyms EPA-PFAS --force
cedarcli native restart microservice terminology
```

The source reads `CEDAR_COMP_TOX_API_KEY` from the profile. It sends that key only to CompTox;
SRS requests are unauthenticated. It checks list identity and count, resolves each current CAS
number to exactly one CompTox DTXSID, checks populated SRS cross-references, and fetches chemical
details and synonyms in batches. Missing synonym records are tolerated; incomplete membership,
missing details, ambiguous identities and conflicting cross-references fail the import before
publication. SRS method list IDs are 477 and 475; a changed or renamed list requires review.

Every chemical keeps its canonical CompTox page as its IRI, for example
[PFOA](https://comptox.epa.gov/dashboard/chemical/details/DTXSID8031865). The selected value links
there in CEE's read-only view and through the existing link-out button while editing. Search accepts
names, retained aliases, CAS numbers and DTXSIDs within the selected set. Deleted CompTox synonyms
and its lower-quality `other` group are excluded, as are inactive SRS names.

EPA's APIs provide current data, not a retrievable immutable release. Each import retains the exact
API response bodies and retrieval time in a key-free JSON archive under the usual raw content hash.
The normalized snapshot hash includes membership, labels and all searchable names; timestamps and
response ordering do not affect it. An unchanged re-import preserves the version ID, and changed
names or membership produce a new version while old pins remain resolvable. EPA snapshots opt into
name hashing without changing the identities of existing BioPortal snapshots. Refresh is manual;
an EPA retrieval date is not an EPA-issued release identifier. `EPA-PFAS` must be in both local
allowlists on a host serving these sets; the shared native configuration includes it.
EPA therefore supplies neither a declared release nor `released_at`. Its synthetic submission
selector `1` is an adapter implementation detail, not an EPA release number. The shared ingest
history records each completed retrieval and its raw-response archive independently of the pin.

Older EPA ingests incorrectly put the capture timestamp in `snapshot.released_at`. For such a
catalog, back it up and run schema initialization first so the legacy row is retained as audit
evidence, then clear that field explicitly with the terminology service stopped:

```sql
UPDATE snapshot SET released_at = NULL
WHERE acronym = 'EPA-PFAS' AND backend = 'epa'
  AND format = 'EPA-PFAS-JSON' AND declared_version IS NULL;
```

Keep the snapshot hash, ingest timestamp, file, and tags unchanged. Ordinary re-ingest deliberately
does not repair existing metadata. The local catalog's single EPA row was corrected on 2026-10-28;
its snapshot bytes and version pin were verified unchanged before and after a real repeat ingest.

### Bulk ingest drivers

Five drivers wrap it for bulk work, each writing a `results.tsv` and carrying on past a failure. Two
draw from BioPortal:

| script | what it does |
|---|---|
| `backfill-releases.sh` | ingests named submission ids a line, for a short list worked out in advance |
| `backfill-tail.sh` | plans each ontology as it reaches it, for lists of hundreds |

and three draw from elsewhere:

| script | what it does |
|---|---|
| `harvest-ols-ingest.sh` | reads each EBI OLS ontology's `config.fileLocation` and ingests it |
| `harvest-obo-ingest.sh` | pulls each OBO Foundry ontology's current release from its canonical PURL |
| `harvest-github-releases.sh` | ingests an ontology's release history from GitHub, one snapshot a release |

The GitHub driver takes a plan naming, per ontology, the repository and a pattern for the asset to
take from each release:

```
MEDGEN	monarch-initiative/medgen	^medgen\.ttl\.gz$	OWL
EDAM	edamontology/edamontology	^EDAM_[0-9.]+\.owl$	OWL
```

The pattern is per-repository because release assets are named however a project names them, and a
project can rename them between releases: EDAM's older releases carry `EDAM_1.25.owl` and its newer
ones do not, so a pattern that matches both is worth checking with `--dry-run` before a long run.
`--max-releases` bounds how far back each ontology goes and `--since` cuts off by date; without both,
a weekly-releasing repository plans hundreds of downloads. `GITHUB_TOKEN` raises the API rate limit
from 60 requests an hour to 5,000, though one request per ontology means the anonymous limit covers
any plan a night can ingest.

`backfill-tail.sh` asks BioPortal what an ontology has at the moment it gets there and skips
submissions the catalog already records. Over a thousand ontologies that matters twice: a planning
pass would be a thousand API calls before the first ingest, and roughly a quarter of the tail has
one submission or none, which is only discoverable by asking.

Back the catalog up first — `cp catalog.sqlite catalog.sqlite.bak-<what>-<date>` — and rebuild the
index for whatever was touched when the run ends. The index is derived, so rebuilding a slice of it
is safe:

```bash
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    $CEDAR_HOME/cedar-term/catalog.sqlite $CEDAR_HOME/cedar-term/search-index.sqlite \
    --acronyms DOID,NCIT --force
```

On a new or older index, `SearchIndexJob` builds the grouping tables after indexing. SQLite
triggers then maintain each term’s grouping key and ranking flags in the transaction that
changes the term. A slice rebuild reuses those tables. Grouping stays current even for writes
from other SQLite connections. Use the normal indexing job for changes to terms and names
so the full-text postings and version metadata stay in sync too.

The initial build assigns a short key to each distinct folded label. New labels carry their
folded text after the preceding key, so they sort correctly without renumbering existing
labels. A full refresh of the keys is optional after extensive label churn. Readers still
accept the earlier numeric keys and use label text for missing or invalidated tables.

The server's startup adds the index's columns but not these tables, which take the better part of
a minute over the full corpus. To add them to an existing index or refresh just the grouping keys,
run this on a private offline copy with the current ingest and store classes on the classpath.

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    --build-label-order "$STORE/search-index.sqlite.candidate"
```

Allow temporary space for the sort and rollback journal. At 15.3 million terms the two
tables used 727 MiB in total. The upgrade added 396 MiB to an index that already had numeric
keys and took about 46 seconds locally. Check SQLite integrity, ontology versions and
response equivalence before atomically replacing the index. Retain the previous file for
rollback and restart `terminology` to reopen the replacement.

Historical measurements recorded ~300–530 classes a second and 500–1,100 bytes on disk a class.
An earlier full index rebuild of 1,215 ontologies took about four minutes; a slice of 989 took
83 seconds. Those rebuild timings predate publication hardening; use the current benchmark below
when budgeting a full rebuild.

### Publication, interruption and cleanup

Run the read-only reference check with the [current ingest classpath](#ingesting).

```bash
STORE="$CEDAR_HOME/cedar-term"
java -cp "$CP" org.metadatacenter.terms.ingest.IngestJob \
  "$STORE/catalog.sqlite" "$STORE/snapshots" --prune-orphans
```

The output separates files referenced by the selected catalog, files protected by other catalogs
and files with no reference found. Both `--verify` and `--prune-orphans` inspect SQLite files
(`.sqlite`, `.sqlite3`, `.db` and their suffixed backups) beside the catalog and snapshot directory
and in each immediate `backups/` directory. All snapshot rows count, including untagged versions.
Relative paths are checked against the catalog's own location and the store roots so a relocated
backup still protects the files needed to restore it. Add `--protect-catalog /path/to/file` once
per additional catalog outside those locations or with other names. Unpack compressed backups
separately and include them explicitly. No automatic discovery can account for an offline copy.

Before considering `--apply`, review the reported paths and include every catalog sharing the
directory. Stop catalog creation, relocation and replacement during cleanup. Ingestion and property
enrichment build a private `.sqlite.tmp` file, then publish and register it under a SQLite writer
reservation. Applying cleanup takes a writer reservation on every participating catalog, reads
references under those reservations and rechecks the set of catalog files before deletion.
It also opens every candidate snapshot read-only and checks for a readable concept table before
deleting any files. An unexpected database, unreadable catalog, unavailable reservation or
changed catalog set stops the operation.
Retry after the writer finishes or the catalog is restored. Dry runs require no schema migration
and make no deletion. Manual deletion bypasses these checks.

Each ontology's classes, names/full-text postings, properties and version markers publish in
one search-index transaction. Full-text postings are deleted in a batch before the old content rows
are removed, then inserted in a batch after the new names exist. An interrupted update leaves the
previously committed version usable; a retry replaces it. An older snapshot without property
extraction clears the prior release's property results instead of serving them under the new release.

The server opens every snapshot and the search index read-only. A job that writes one of them in
place, `SearchIndexJob` or a property backfill, and dies mid-write leaves a hot journal beside the
file, and a read-only connection cannot roll it back. Every lookup against that file then fails
with `SQLITE_READONLY_ROLLBACK`. Rerun the interrupted job: opening the file to write rolls the
journal back, and the run then finishes the write.
Catalog and index writes roll back on unchecked failures as well as SQL failures. Bulk loading
retains the 200 MB cache but uses rollback
journaling and full synchronization. The large-corpus benchmark below measures the cost of the
complete publication change and separately probes the durability settings.

Deploy the matching store and ingest libraries together, and finish or stop old ingest/index/cleanup
jobs before using the new protocol. Schema initialization removes the previous per-name full-text
triggers; the matching writer maintains postings in batches instead. Do not run an older index writer
after this migration. The command still finishes with its full-text rebuild for repair and legacy
schema migration. These changes prevent new inconsistencies; they do not restore snapshot files
already removed by an older cleanup or automatically reconcile an index left inconsistent by an
older interrupted job.

`TerminologyPublicationTest`, `SnapshotPruneConcurrencyTest`, `IndexRollbackMatrixTest` and
`IndexPublicationMatrixTest` run in the ordinary Maven build. They cover transactional rollback,
legacy/index upgrades, full-text consistency, ingest/cleanup interleavings, page-cache spill and
child-JVM termination during publication, using temporary stores without an ontology service.
Performance probes are separate from these correctness tests.

Run the focused matrix from `cedar-terminology-server`, with Java 17 and the native profile loaded:

```bash
./mvnw -o -pl cedar-terminology-server-ingest -am test \
  -Dtest=TerminologyPublicationTest,SnapshotPruneConcurrencyTest,IndexRollbackMatrixTest,IndexPublicationMatrixTest \
  -Dsurefire.failIfNoSpecifiedTests=false
```

### Index rebuild performance

Measured on 2026-10-13 using 1,266 current ontology snapshots: 15,333,667 terms, 44,627,568 stored
names and 246,639 properties. The comparison compiled the store and indexing sources from
`56fcca7` (before publication hardening), `e764738` (per-name triggers), and the subsequent batched
writer against the same dependencies, including SQLite JDBC 3.53.4.0. All ran with Java 17,
a 10 GiB heap and the 200 MB SQLite cache on
the same 16-CPU, 64 GiB macOS workstation. Each wrote a fresh temporary index from a frozen copy
of the catalog and read the original immutable snapshots; the served catalog and index were untouched.

The harness calls the production `indexOntology` for every ontology in acronym order, then
`rebuildFullText` and `optimize`, matching the CLI's build stages. These are indexing times;
additional consistency checks are timed separately.

| Stage | Before hardening | Per-name triggers | Batched postings |
|---|---:|---:|---:|
| Read snapshots and publish each ontology | 284.623 s | 754.804 s | 375.512 s |
| Final full-text rebuild | 62.425 s | 111.005 s | 67.321 s |
| Optimization and planner statistics | 44.235 s | 68.925 s | 37.567 s |
| Total, including initialization | **392.621 s (6:33)** | **935.069 s (15:35)** | **481.395 s (8:01)** |

The initial publication hardening took **2.38 times as long**, an additional nine minutes. Its two
runs indexed every ontology without a skip or failure, passed SQLite `quick_check` and the FTS5
external-content integrity check, and produced the same row counts and 9,714,892,800-byte index size.
All 1,266 class-version markers, 1,264 property-version markers and match counts for eight representative
full-text queries agreed.

A control used DOID, NCIT and CHEBI: 464,398 terms and 1,495,211 stored names. Each configuration
ran twice, in forward then reverse order, on fresh indexes:

| Configuration | Indexing time, two runs |
|---|---:|
| Old code and old bulk settings | 12.370 s / 12.510 s |
| Old code with only `journal_mode=DELETE` and `synchronous=FULL` changed | 11.822 s / 12.466 s |
| Per-name triggers and durable settings | 28.961 s / 30.391 s |

On this subset, durability settings alone cost less than the observed run-to-run variation. The
large increase appeared with the per-name publication implementation, which maintained full-text
postings through a trigger for every stored name and still rebuilt them all at the end. This
points to per-name full-text maintenance as the main cost, including its
interaction with journaling; it is not a full-corpus isolation of every implementation change.
The batched writer keeps both FTS changes in the ontology transaction using `INSERT ... SELECT`.
In a fresh forward/reverse subset comparison, triggers took 29.121/29.758 seconds and batching took
15.895/16.257 seconds. On the full corpus, batching reduced total indexing time by **48.5%**, while
retaining `journal_mode=DELETE`, `synchronous=FULL`, combined class/property publication and the final
rebuild. These measurements do not test omitting that final stage, including any work that might
move into optimization. The batched full run also passed SQLite and FTS5 consistency checks and
produced the same row counts and index size; its class-version markers and the eight sampled full-text
match counts agreed with the baseline.

Replacement was measured separately on populated copies of the three-ontology subset. Two forced
passes took **86.794/88.490 seconds with triggers versus 15.556/15.213 seconds with batches**: about
82% less time. These timings cover ontology replacement alone, excluding the CLI's final global
rebuild and optimization. Each pass passed FTS5 external-content integrity checking **without** a
global rebuild, and both resulting indexes agreed on versions and sampled search counts.

These are manual performance probes, outside Maven's normal tests. Full-corpus timings use one
fresh build per implementation. The trigger/before-hardening comparison ran in that order; the
batched writer ran subsequently against the same frozen corpus. Idle sleep was prevented and each
run has continuous ten-second heartbeat records. Filesystem caches were not flushed and normal
desktop services remained active; use the numbers as workstation measurements, not a production-host
guarantee. The harness, frozen catalog, source revisions, logs and timing records are retained locally
under
`$CEDAR_HOME/.cedar/benchmarks/terminology-index-20261013/`.

## Serving the Store

Configure the catalog and index paths in this installation's `set-env-internal.sh`:

```bash
export CEDAR_TERMINOLOGY_STORE_CATALOG="${CEDAR_HOME}/cedar-term/catalog.sqlite"
export CEDAR_TERMINOLOGY_STORE_INDEX="${CEDAR_HOME}/cedar-term/search-index.sqlite"
```

The native controller passes them only to Terminology as `terminologyStore.*` JVM properties.
Docker supplies the same properties through `CEDAR_JAVA_OPTS` and mounts the store from the host;
use container-visible paths there. Restart/recreate the service after changes.

The local service requires a catalog and a nonempty `localOntologies` search allowlist. Without
either, or if opening the catalog fails, legacy lookups use BioPortal and local version-aware
endpoints are unavailable. Without a search index, the catalog still serves local legacy lookups,
but `POST /search` and `GET /search/hierarchy` cannot use the cross-snapshot index.

`localRootsOntologies` independently selects local tree browsing; blank means use the search
allowlist. Search-only ontologies browse through BioPortal, and browse-only entries are supported.
The profile variables are `CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES`,
`CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES` and `CEDAR_TERMINOLOGY_LOCAL_ONLY`.

Confirm from the startup log rather than from the port answering:

```bash
grep -E "terminology store enabled|Cross-snapshot search index" $CEDAR_HOME/log/cedar-terminology-server.log | tail -2
```

At startup the server brings an older index to the current schema, as it does the catalog: a brief
writing open adds any missing column, and the server then holds the index read-only. An index already
current is not written, so a read-only mount serves it. An index that needs a change it cannot
receive, because its file or mount is read-only, is not opened. The server then serves without
corpus-wide search, and its health report says so: the `search-index` check stays healthy, because
every search that names its sources still works, and its message names the index and the error.
Monitoring shows that message.

`localOnly=false` permits BioPortal fallback when a routed local operation is unsupported;
`true` makes that operation fail instead, which the equivalence harness needs. Ontologies outside
the applicable local allowlist still route remotely. A green fallback-enabled suite therefore does
not prove local coverage. UMLS-licensed sources (SNOMEDCT, MEDDRA, RCD, ICPC2P) remain remote and
cannot be pinned in this store.

Corpus-wide `POST /search` uses the search allowlist too: an indexed source must be allowed and
its indexed content hash must resolve to a snapshot file the server can read. Excluded sources do
not contribute class or branch hits, counts, label groups, or ontology facets. Filtering precedes
pagination, including when no indexed sources are eligible. Source blocks report the indexed
version that was actually searched; a held older version stays pinnable, while an absent version
is not offered as local. Ingesting or indexing a source alone does not enable it for serving.

### The Fresh Docker Stack's Store

A fresh Docker stack starts with an empty `cedar-term`, so the whole-stack smoke installs a small
store of its own. `ops/terminology/terminology_fixture.py build` makes it from the workstation's
store and writes it to `ops/e2e/fixtures/cedar-term-fixture.tar.gz`. Docker mounts the store
read-only, so the server cannot migrate it. A schema change that the archive predates therefore
stops both the catalog and the index from opening, and the stack serves no local release. The
native stack never shows this, because its store is writable and migrates at startup.

`E2eTermFixtureServingTest`, in the terminology server's store module, holds the archive to the
current schema. It unpacks the archive, makes every file and directory read-only, and opens the
catalog and the index as the server does. It fails when either open fails or changes a file. The
terminology server's CI checks out `cedar-development` at `develop` and gives the test the archive
there, so a schema change the archive predates turns that CI red. The build train's CI gate then
refuses the change before any Docker verification. A workstation build reads the archive from the
`cedar-development` checkout beside the server, and skips the test only when there is none.

When the test fails, rebuild the archive in this order:

1. Install the terminology server with the new schema and restart the native one. The archive's
   catalog is copied from the workstation's, which the restart migrates.
2. Regenerate `$CEDAR_HOME/cedar-term/ingest-cp.txt` with the command in
   [Ingesting](#ingesting). The archive's index is written through that classpath, and a file kept
   from an earlier version names an older store library, whose index predates the schema too. The
   build refuses such a file, as `reindex.sh`, `backfill-releases.sh`, `backfill-tail.sh` and
   `harvest-github-releases.sh` do, through `ops/terminology/ingest_classpath.py`. It compares
   each terminology-server jar the file names with the version in the server's `pom.xml`.
3. Run `ops/terminology/terminology_fixture.py build`, record the digest it prints as the script's
   `SHA256`, and commit both files.
4. Rerun the terminology server's CI, which does not run again on its own when only `cedar-development`
   changes.

## Ontology Ranking Signals and Shadow Telemetry

Cross-ontology ranking reads materialized priors, base prefixes, and cached ontology size stats from
`catalog.sqlite` (reloaded in memory at most every 60 s when `ontology_prior.computed_at` advances)
and records shadow picker selections into a separate WAL-mode `telemetry.sqlite` beside the catalog.

### Safe Signal Refresh and Prior Materialization

Never mutate a live served `catalog.sqlite` in place. Copy to a candidate file, refresh signals and
priors offline, verify integrity and benchmarks, then swap atomically and restart `terminology`:

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
STORE="${CEDAR_HOME}/cedar-term"
set -eo pipefail
umask 077
WORK=$(mktemp -d "${STORE}/refresh.XXXXXXXX")
CAND="${WORK}/catalog.sqlite"
sqlite3 -readonly "${STORE}/catalog.sqlite" ".backup '${WORK}/reference.sqlite'"
cp "${WORK}/reference.sqlite" "$CAND"

cd "${CEDAR_HOME}/cedar-terminology-server"
./mvnw -q -pl cedar-terminology-server-ingest -am package -DskipTests
./mvnw -q -pl cedar-terminology-server-ingest dependency:build-classpath -Dmdep.outputFile="$WORK/ingest.cp"
CP="cedar-terminology-server-ingest/target/classes:cedar-terminology-server-store/target/classes:$(cat "$WORK/ingest.cp")"
JOB=org.metadatacenter.terms.ingest.ranking.RefreshRankingSignalsJob

# Supply BIOPORTAL_API_KEY via the profile or secret store. Keep shell tracing off.
test -n "$BIOPORTAL_API_KEY"
java -cp "$CP" "$JOB" --catalog "$CAND" --bioportal-url https://data.bioontology.org --obo
# Record current source status separately so its ranking effect can be isolated.
java -cp "$CP" "$JOB" --catalog "$CAND" --bioportal-status
java -cp "$CP" "$JOB" --catalog "$CAND" --index "$STORE/search-index.sqlite" --snapshot-stats
# Optional zero-weight inputs, only when the files exist
# java -cp "$CP" "$JOB" --catalog "$CAND" --cedar-usage-tsv "$WORK/usage.tsv"
# java -cp "$CP" "$JOB" --catalog "$CAND" --telemetry-db "$STORE/telemetry.sqlite"
java -cp "$CP" "$JOB" --catalog "$CAND" --compute-priors

for db in "$WORK/reference.sqlite" "$CAND"; do
  sqlite3 -readonly -header "$db" <<'SQL'
PRAGMA integrity_check;
PRAGMA foreign_key_check;
SELECT collector,status,rows_written,completed_at,error_type FROM signal_fetch_run
 ORDER BY completed_at DESC LIMIT 4;
SELECT authority,signal_kind,count(*),count(DISTINCT acronym),min(period),max(period),
 min(fetched_at),max(fetched_at) FROM ontology_signal GROUP BY 1,2;
SELECT formula_version,count(*),min(prior_score),max(prior_score),min(computed_at),max(computed_at)
 FROM ontology_prior GROUP BY 1;
SELECT count(*) AS uncovered FROM version_tag LEFT JOIN ontology_prior USING(acronym)
 WHERE tag='latest' AND prior_score IS NULL;
SQL
done
python3 tools/ranking/eval_ranking.py --catalog "$CAND" --index "$STORE/search-index.sqlite" --def-bonus 0.12
python3 tools/ranking/eval_ranking.py --catalog "$CAND" --index "$STORE/search-index.sqlite" \
  --branches --def-bonus 0.06 --branch-breadth-bonus 0.15
python3 tools/ranking/eval_ontology_ranking.py --catalog "$CAND" --index "$STORE/search-index.sqlite"
```

The analytics fetch admits the current UTC month and the preceding 24 months. Upserts retain
older rows. The prior calculator selects its own usable months. For offline recomputation omit
`--bioportal-url`, `--bioportal-status` and `--obo`. Record the age of the saved evidence.

`--bioportal-status` requests the latest submissions from the fixed BioPortal endpoint with
redirects disabled. It reads `BIOPORTAL_API_KEY` or the native profile's `CEDAR_BIOPORTAL_API_KEY`
from the environment. The analytics collector requires the first name. Never pass a key on the
command line. The status collector writes paired `portal_retired` and `portal_status_submission`
signals for recognized BioPortal sources only. Match the current publishing authority when
computing the prior. This is source-level evidence. It leaves held releases, pins and individual
concept obsolescence unchanged. A missing or unfamiliar status is unknown. Age alone cannot
establish retirement.

Check the `bioportal_status` run, both row counts and the actual changed sources. The collector
rejects malformed submission identities, duplicate eligible sources, less than 90% recognized
coverage, a missing previously recorded status or a backwards submission ID. Investigate a
rejection with the reference intact. Never relax that check to get a deployment through.

```bash
sqlite3 -readonly -header "$CAND" <<'SQL'
SELECT r.acronym, s.value AS submission, r.fetched_at
FROM ontology_signal r LEFT JOIN ontology_signal s
 ON s.authority=r.authority AND s.acronym=r.acronym
 AND s.signal_kind='portal_status_submission' AND s.period=r.period
WHERE r.authority='bioportal' AND r.signal_kind='portal_retired' AND r.value=1
ORDER BY r.acronym;
SQL
```

Discard a candidate on any failed command or non-ok collector. Missing previously observed
in-window visit keys, OBO metrics or dashboard prefixes require review even for legitimate
publisher removals. Examine changes in coverage and periods manually too, especially on a first
fetch or a new month. Require fresh expected runs, integrity `ok`, no foreign key failures, full
prior coverage, scores in [0,1], expected formula, advanced `computed_at` and acceptable replays.
Keep the index and snapshot selection fixed throughout. A definition-only backfill needs a private
copy of the snapshots and index too. Use `IngestJob CATALOG SNAPSHOTS --backfill-definitions-from-raw
--current-only NCIT UBERON` twice, check the second skips, then `SearchIndexJob CATALOG INDEX
--acronyms NCIT,UBERON --force` before snapshot stats. The normal version check skips unchanged IDs.

For a multi-file change, run the following checks with private paths for the frozen reference
and the candidate store. List only reviewed sources whose current snapshots gained definitions.

```bash
python3 -B tools/ranking/verify_candidate.py "$REFERENCE_STORE" "$CANDIDATE_STORE" NCIT UBERON
```

Recompute snapshot stats and priors against the **candidate** index. Keep the original serving
allowlist for comparison. Replay the same requests before repairs, after repairs and after the
status refresh. See [the release comparison](../../cedar-terminology-server/tools/ranking/README.md#review-a-release-candidate).
Check displaced specialist choices, explicit source narrowing, older pins, page boundaries
and conflicting labels for shared identifiers. Compare source, version and IRI together.
Metadata repairs can change both a source's prior and the definition bonus for individual hits.

For a native promotion, stop writers and verify that the live file hashes still match the frozen
reference. Stop only terminology with `cedarcli native stop microservice terminology`. Keep an
intact rollback set of its binary, affected snapshots, index and catalog. Replace the files
on the same filesystem with the service stopped, catalog last. Keep telemetry separate.
Run `cedarcli native start microservice terminology`, check `cedarcli native status`, confirm
the startup log and compare actual HTTP responses with the scoped replay. On failure stop
the service, restore the matching set, restart and repeat the checks. Validate each deployment
against its own source selection and release procedure. A development store can contain
private evidence and is unsuitable for distribution.

For a catalog-only refresh, after acceptance and with concurrent writers stopped, verify the
reference still matches the selection, then promote on the same filesystem. Keep the backup for
rollback and repeat the restart after restoring it.

```bash
mv "$CAND" "$STORE/catalog.sqlite"
bash "$CEDAR_HOME/cedar-cli/cli.sh" native restart microservice terminology
```

### Runtime Toggles and Rollback

All ranking and telemetry knobs are JVM system properties on `cedar-terminology-server`:

| Property | Default | Purpose |
| --- | --- | --- |
| `terminologyStore.rankingEnabled` | `true` | Master kill-switch; `false` restores legacy alphabetical folds and raw `matchCount DESC` ontology search. |
| `terminologyStore.rankingDefinitionBeforePrior` | `false` | When `true`, ranks defined concepts strictly ahead of `ontology_prior`. |
| `terminologyStore.rankingDefinitionBonus` | `0.12` | Soft additive bonus on Terms folds when a concept carries a non-blank definition. |
| `terminologyStore.rankingBranchDefinitionBonus` | `0.06` | Soft additive definition bonus on Branches folds. |
| `terminologyStore.rankingBranchBreadthBonus` | `0.15` | Capped `log10(descendants) / 3` breadth bonus on Branches folds (saturates at 1,000 descendants). |
| `terminologyStore.telemetryEnabled` | `true` | Enables anonymous `POST /search/selections` shadow capture. |
| `terminologyStore.telemetryPath` | `<catalogDir>/telemetry.sqlite` | Overrides path to the separate WAL-mode telemetry SQLite file. |

### Inspecting Shadow Telemetry

`POST /search/selections` accepts `{query, surface, authority, sourceAcronym, termIri, shownRank, foldSize, offset, narrowed, sessionId}` (camelCase `surface`: `termFold`, `branchFold`, `ontologyTab`, `narrowingPanel`), enriches omitted `isDefining` and `formulaVersion` from the active ranking snapshot, and returns `202 Accepted`. Events drop cleanly if the in-memory queue (4,096) fills, so telemetry never blocks `/search`.

```bash
sqlite3 "${CEDAR_HOME}/cedar-term/telemetry.sqlite" \
  "PRAGMA journal_mode; SELECT period, surface, COUNT(*) FROM picker_selection GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC;"
```

## Moving the Store to Another Host

A staging or production host that serves the picker needs only the parts of the store that answer
requests. Ingest can stay on the workstation that keeps the originals, and the serving host then
receives copies of the files it writes. Give every host the same copy. A version identifier is a
hash of its snapshot's content, so a pin recorded on one host resolves on every host that holds the
same snapshot. Hosts that ingest separately can hold different snapshots and tag different ones
`latest`.

On 2026-10-28 the serving set was 61 GB: 5,401 catalogued snapshots totalling 50.9 GB, a 9.7 GB
search index and a 4.5 MB catalog. The catalogued snapshots had grown by 3.5 GB since 2026-10-07.
Put the copy on a data volume with room to grow, not on a small system partition. On app-05, `/var`
is 4 GB. A later copy writes each changed file in full beside the old one before replacing it, so
updating the index takes a further 10 GB while it runs. Plan for at least 75 GB free.

Every host keeps the store in `$CEDAR_HOME/cedar-term`, which is `/srv/cedar/cedar-term` on the
staging and production hosts. `<store>` below names that directory on the serving host.

Copy only what the catalog records, while no ingest or index job runs, since both write the store.
The store uses SQLite's rollback journal, so an unfinished write leaves a file ending in
`.sqlite-journal` beside the database it writes, never a `-wal` file. Wait for a running job to
finish. An interrupted job leaves the same file behind, and rerunning the job is the repair, as
[Publication, interruption and cleanup](#publication-interruption-and-cleanup) describes. A
`.sqlite.tmp-journal` belongs to an ingest's private working file, which is never copied.

Confirm too that the index is current before copying it. An index built before 2026-08-25 lacks two
columns (`term.definition`, `name.ont`), and an index built before `term.notation` was added lacks a
third. A serving host opens the index read-only and cannot add them, so corpus-wide search starts off
there. A current index prints 3.

Then build the list of files to copy and a manifest of their checksums. Keep both beside the store,
because `/tmp` is swept. `shasum` reports any snapshot the catalog records and the workstation
lacks. On 2026-10-07 the catalog recorded two FBBI snapshots, one of them `latest`, that were not
on disk.

```bash
cd $CEDAR_HOME/cedar-term
find . -name '*.sqlite-journal'
sqlite3 -readonly search-index.sqlite \
  "SELECT (SELECT count(*) FROM pragma_table_info('term') WHERE name = 'definition')
        + (SELECT count(*) FROM pragma_table_info('term') WHERE name = 'notation')
        + (SELECT count(*) FROM pragma_table_info('name') WHERE name = 'ont')"
sqlite3 -readonly catalog.sqlite "SELECT file_path FROM snapshot" > serving-snapshots.txt
{ cat serving-snapshots.txt; echo catalog.sqlite; echo search-index.sqlite; } |
  tr '\n' '\0' | xargs -0 shasum -a 256 > serving-manifest.sha256
```

The snapshot files go first and the catalog, index and manifest last, so the host's catalog never
records a file the host lacks. `--partial-dir` keeps a partly sent file apart from the file it will
replace. An interrupted copy then leaves the host's file intact, and a rerun does not send the
arrived part again. Plain `--partial` would leave the truncated file in place of a good one. The
originals and the working copies never go to the serving host.

```bash
rsync -a --partial-dir=.rsync-partial --files-from=serving-snapshots.txt . <host>:<store>/
rsync -a --partial-dir=.rsync-partial catalog.sqlite search-index.sqlite serving-manifest.sha256 <host>:<store>/
```

Before serving from the copy, check it against the manifest on the host. The check prints nothing
when every file matches the workstation's, and names each file that is missing or differs.

```bash
cd <store>
sha256sum --quiet -c serving-manifest.sha256
```

Name the store in the host's `set-env-internal.sh` only once that check passes. The server does not
check that the catalog exists. A path into a directory that holds no catalog makes SQLite create an
empty one, and the server then reports the store enabled while serving nothing from it.

```bash
export CEDAR_TERMINOLOGY_STORE_CATALOG="${CEDAR_HOME}/cedar-term/catalog.sqlite"
export CEDAR_TERMINOLOGY_STORE_INDEX="${CEDAR_HOME}/cedar-term/search-index.sqlite"
```

The host's file sets only these paths. `CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES` and
`CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES`, which select the ontologies the store answers for, are
declared once for every environment in
[`bin/util/set-env-generic.sh`](../bin/util/set-env-generic.sh). The profile sources that file after
`set-env-internal.sh`, so a list set on the host would be overwritten.

Re-source the environment, restart the terminology server, and confirm the store from the startup
log as [Serving the Store](#serving-the-store) shows. Then ask for a search. A host without a
catalog answers 503 with "Version-aware search needs the local terminology store, and no catalog is
configured."

```bash
curl -s -X POST http://localhost:9004/search -H 'Content-Type: application/json' \
  -d '{"query":"melanoma"}' | head -c 300
```

After a later ingest, repeat the whole procedure in the same order, manifest included, and restart
the terminology server. `rsync` replaces each file it updates, and a running server keeps reading
the files it opened until it restarts.

## What a Lookup Costs

`cedar_term_bench.py` times the lookup paths against whatever the server is serving, drawing its
query strings from the index so that every lookup matches something. Run it against a warm server
and against nothing else: a benchmark and the e2e smoke sharing one deployment turned a 30-second
smoke into a 78-second one, which reads as a regression until you notice what else was running.

```bash
python3 $CEDAR_HOME/cedar-development/ops/terminology/cedar_term_bench.py 30
```

For broad `POST /search` queries, benchmark a single client, simultaneous requests for the same
page and simultaneous requests for different pages separately. The read-only index can share
an in-progress grouping query when scope, match rules and pagination agree. Each caller still
applies its own ranking and result cap. Completed pages are never cached here. Different offsets
each pay for grouping and exact counts, even beyond the last page. Record both client latency
and server CPU time per batch to distinguish waiting from repeated computation.

Use the [offline page comparison](../../cedar-terminology-server/tools/ranking/README.md#concurrent-page-costs)
and [native HTTP comparison](../../cedar-terminology-server/tools/ranking/README.md#local-http-page-measurements)
in the sibling terminology server checkout. Compare each concurrent response to the entire
serial page, then verify repeated workloads and recalculate the CPU and latency summaries.
Keep results from the two transports separate. Neither establishes how frequently offsets
overlap in ordinary use.

Use the [interactive picker timing procedure](../../cedar-terminology-server/tools/ranking/README.md#interactive-picker-timing)
on the idle native stack to measure dispatch, HTTP and decoding, the first visible target
and the complete page with counts. Record the picker bundle digest, Chromium version, client
count and actual request overlap. The delayed-response check is a correctness control and
stays outside the timed samples. Compare identical prompts, scopes and releases.

For controlled typing trials, use the [timing harness](../../cedar-terminology-server/tools/ranking/typing/README.md)
from the terminology checkout. Its gate builds isolated variants against the sibling
picker, checks their asset digests, and exercises slow responses, selection and recovery
in Chromium, Firefox and WebKit. The synthetic timing report includes waits supplied by
the fixture. Repeat the comparison on the idle native service using the
[variant directory argument](../../cedar-terminology-server/tools/ranking/README.md#interactive-typing-harness)
and compare the bundle digests, intended release, visible target, counts and requests
per completed query. Keep the shipped picker unchanged during the experiment.

Run the [first-suggestion and identifier controls](../../cedar-terminology-server/tools/ranking/README.md#first-suggestions-and-exact-identifier-controls)
before evaluating completion changes. Keep the query file, index, catalog, picker folding
script and JAR fixed. Inspect exact source and IRI ranks separately from a matching label.
For identifier misses, compare the named unpinned source with the same release explicitly
pinned. Use `identifier_paths.py STORE RESPONSES --require-first` for a regression check.
It fails for a missing or repeated target, wrong source or release, a lower rank or a
misleading match explanation. Without the switch it can measure the earlier behavior.
For branch and class requests, [identifier matching](TERMINOLOGY-ROADMAP.md#class--a-specific-term)
uses the existing IRI and name indexes. A rebuild of the terminology store is unnecessary.
Run the [catalog sample](../../cedar-terminology-server/tools/ranking/README.md#exact-identifiers-across-the-catalog)
to check branch and class retrieval across sources. Report exclusions and coverage alongside
the number verified. The optional offline point lookup remains separate from the full service.

An ontology-constrained `integrated-search`, the shape the authoring UI asks for, is answered from
one of two places, and which one decides what it costs.

A pinned snapshot can use an embedded FTS5 trigram index or a verified companion in
`.label-index/`. A query without usable trigrams can still require a scan. Check both
the index and its verification state before interpreting measurements. With an
unindexed snapshot the earlier scan benchmark took 3 ms for UO's 574 terms, 10 ms
for DOID's 19,578 and 61 ms for NCIT's 206,860. Those figures describe that scan.

To inspect historical index coverage without changing it, run the following against
the local catalog with the shaded application JAR. The planner uses selectable
releases and the 100,000-class threshold. Leave the apply switch off when measuring
an existing installation.

```bash
STORE="$CEDAR_HOME/cedar-term"
java -cp "$JAR" org.metadatacenter.terms.store.SnapshotLabelIndex --history "$STORE/catalog.sqlite" NCIT MESH
```

`check existing files` means an index file or manifest exists but the reader did not
accept the pair. Check the two digests in the companion's `.sha256` file against the
snapshot and the companion, in that order. An unchanged companion can be stale after
a snapshot gets extra metadata. Use the full version ID with the
[maintenance CLI](../../cedar-terminology-server/cedar-terminology-server-store/README.md).

```bash
java -cp "$JAR" org.metadatacenter.terms.store.SnapshotLabelIndexCli inspect \
  --catalog "$STORE/catalog.sqlite" --acronym NCIT --version "$VERSION"
```

An exit code of 3 flags repairable or orphaned files. `repair` with the same arguments
is a dry run. Rehearse on a private copy with its own catalog and snapshot paths.
Only a deliberate `repair --apply --expected-source-sha256 "$SOURCE_SHA"` with the
inspected `sourceSha256` can replace that release's derived pair. The two file moves
are separate and a failed validation triggers rollback. Retain any reported recovery
directory. Reinspect the pair, check scan parity and reopen cached readers before
measuring results. Never edit the digests by hand.

The cross-snapshot index costs what the query matches instead, bounded by the ontology because the
ontology is indexed alongside the text. Past about a quarter of a million terms that is much the
cheaper, so an ontology above [the routing threshold](#which-store-answers) is answered from the
index. Measured 2026-08-26 through the same request, with a pinned version forcing the snapshot for
comparison:

| ontology | terms | from the index | from its snapshot |
|---|---|---|---|
| NCBITAXON | 2,854,537 | 103 ms | 905 ms |
| GAZ | 668,838 | 71 ms | 268 ms |
| MESH | 355,402 | 177 ms | 381 ms |
| LOINC | 297,723 | 108 ms | 252 ms |
| CCO | 264,891 | 73 ms | 132 ms |

Below the threshold the exchange reverses and the snapshot stays quicker. DOID answers in 9 ms from
its snapshot against 42 from the index, which is why this is a threshold rather than a switch.

A lookup is answered on the calling thread's own connection to each store it reads. That is worth
knowing when changing one: a store opened to write keeps the single connection its transactions
belong to, and only the three places that open a store to serve ask for the other mode. Sharing one
connection is what the server used to do, and it answered one lookup at a time however many arrived
— 16 requests a second whether one was in flight or sixteen, with latency climbing to 995 ms.
Throughput now rises with concurrency to about 98 requests a second and latency holds near 70 ms.

What a serving process holds open is bounded twice over, because a connection costs more than a file
handle — SQLite gives each one its own page cache. A snapshot untouched for a minute is closed once
more than sixty-four are open, the store just handed to a caller never among them; a minute because
a lookup reads its store after the resolution returns, and the slowest measured is about a second.
Snapshot reading connections are capped at 96 across every snapshot rather than a snapshot, since a
per-store limit multiplies by the number of snapshots cached. Past the cap a thread reads on its
store's first connection and waits, as it did before per-thread connections existed. Raise either
where a deployment wants more, with `-Dcedar.terminology.openSnapshots.max`,
`-Dcedar.terminology.openSnapshots.quietMillis` and `-Dcedar.terminology.readConnections.total`.

The catalog and the search index are outside that cap, because a process holds one of each and
every lookup reads one or both. Each opens up to 64 connections of its own. Counted with the
snapshots and limited to eight, they left most worker threads sharing the index's first connection,
where a quick lookup waited behind whichever query held it, and a corpus-wide search holds it for
seconds. Measured on 2026-11-10 with the REST terminology profile at sixteen users, one run before
and four after with different seeds, the change took the server from 51 requests a second to
between 105 and 194. A corpus-wide search went from a median of 2.9 s to between 0.3 and 0.6 s, a
scoped search from 463 ms to between 130 and 266 ms, and an exact lookup in a small ontology from a
p95 of about 350 ms to at most 32 ms. Resident memory rose from 1.9 GB to 2.5 GB with 28
connections to each of the two stores.

A connection belongs to the thread it was opened for, and a server's worker pool retires idle
threads. A new thread therefore takes over the connection of a thread that has finished. Without
that, each allowance ends up held by threads that no longer exist, and every living thread shares
the first connection again.

## Which Store Answers

An ontology uses the cross-snapshot index only when it is locally enabled, has at least 250,000
terms, has no explicit version constraint, and the index's release matches the catalog's current
release. Otherwise it uses its snapshot or, outside the local allowlist, BioPortal. A pinned release
always uses its snapshot; pin the current catalog version to compare both paths.

Integrated search honours a pin only when the store serves every source the field names. Each
constraint is then answered from its own release at its own branch depth, and the field is offered
the union. When a pinned source is not served locally, or the store does not hold the pinned
release, the request fails with HTTP 422 and the error key `pinnedVersionUnavailable`. It never
falls back to the newest release or to BioPortal. A source outside BioPortal that the store does not
serve is reported unavailable rather than proxied. A class constraint names one term, so its pin is
recorded but does not change what integrated search offers. The pinned-branch journey in `ops/e2e`
follows a pin from Designer's term picker through Editor's searches to the server's verdict on the
saved value. [FRONTEND-RUNBOOK.md](FRONTEND-RUNBOOK.md#modern-split-workspace) describes it.

The index keeps one release per ontology. Version constraints and catalog/index agreement prevent
it from attributing terms to the wrong release after a re-ingest.

The paths differ in matching, ranking and totals:

| Behavior | Cross-snapshot index | Snapshot |
| --- | --- | --- |
| Matching | Whole-token prefixes | Every query word anywhere in one preferred label or captured name |
| Ranking | Exact names, then whole-word matches, then prefixes; preferred names lead within each tier and hidden labels come last | Exact preferred labels, then whole-word matches, then word parts; synonym-only matches come last |
| Obsolete terms | After all active text matches, except exact identifiers | After all active text matches, except exact identifiers |
| Large totals | Capped; MESH reported 10,000 | Exact; the same query reported 21,297 |

Measured comparisons returned 4,392 versus 4,509 PR hits and 6,101 versus 6,120 LOINC hits.
For GAZ `acid`, the index returned 2 versus 25: substring-only matches included `Lake Placid`,
`Almonacid de Toledo`, `Villacidro` and `Saint-Placide`. Both retained `Acid Factory Brook` and
`Municipality of Acidara`; `placid` still finds Lake Placid. These are examples, not proof of
identical result sets. Exact counting was slower than snapshot lookup in the DDSS experiment.

## Legacy Picker Cutover Comparison — 2026-12-04

Read-only requests compared production (reported deployment 3.0.0, BioPortal backend) with staging
(reported 3.0.1, local store enabled). The legacy Template Editor's authoring picker calls
`GET /bioportal/search`, not the `POST /bioportal/integrated-search` route used by constrained value
entry and the spreadsheet-validator investigation. Its field-type mode asks for `scope=classes`;
its ordinary field-value search asks for `scope=classes,values`. Both ask for the first 500 results.

The router sends single-local-ontology, class-only searches to SQLite. Unscoped, multi-ontology and
mixed class/value searches still use BioPortal. All 11 sampled `classes,values` searches had identical
returned collections and totals between deployments, as did the sampled unscoped, two-ontology and
SNOMEDCT class searches. This agreement demonstrates fallback, not local search equivalence.

For single-ontology `scope=classes`, observed totals included:

| Ontology and query | Production | Staging |
| --- | ---: | ---: |
| UBERON `heart` | 458 | 191 |
| UBERON `cardiac muscle` | 2,047 | 104 |
| NCIT `melanoma` | 1,619 | 951 |
| DOID `diabetes` | 98 | 89 |
| HP `heart` | 310 | 92 |
| NCBITAXON `Escherichia` | 40 | 9,206 |

These totals alone are not defect counts: different releases, captured content, token matching and
ranking can legitimately differ. Comparisons of returned windows do not establish full-set recall
when either total exceeds 500. The released 3.0.1 code already matches multiple query words in any
order and ranks preferred-label matches ahead of synonym-only matches; the workstation checkout
examined during this investigation did not contain those released ranking changes. Diagnose the
deployed release rather than assuming the current checkout describes it.

The following observations distinguish compatibility risks from mere count changes:

1. **Legacy NCBITAXON identifiers cease resolving.** Production's Escherichia identifier is
   `http://purl.bioontology.org/ontology/NCBITAXON/561`; staging serves
   `http://purl.obolibrary.org/obo/NCBITaxon_561`. The former resolves on production, returns 404 on
   staging, and changes from `passed` to `failed` under `POST /bioportal/validate-term` with the same
   NCBITAXON ontology constraint. The converse holds for the OBO identifier. The same production-IRI
   failures were reproduced for human (`9606`), cellular organisms (`131567`) and viruses (`10239`).
   An integrated-search branch rooted at the production Escherichia IRI returns 10 descendants on
   production and HTTP 200 with zero results on staging. Tree lookup still falls back successfully;
   it does not prove class-detail or membership compatibility. Mixed-scope search can therefore offer
   a BioPortal result whose class detail the same staging server refuses.
2. **Identifiers that still exist are not searchable locally.** UBERON `UBERON:0000948` and its full
   IRI both put heart first in production class search but return zero staging hits; exact class GET
   succeeds on both. Integrated search for the CURIE likewise returns one production hit and zero
   staging hits. Searching numeric suffixes or NCIT `C3224` is not a useful positive BioPortal
   baseline: those production searches also fail to reliably identify the intended term.
3. **Synonym coverage and ranking both matter.** Production UBERON `cardium` returns only heart;
   staging returns 89 hits and puts heart 63rd. Its result carries no matched-synonym explanation.
   NCIT `cancer` puts Malignant Neoplasm (`C9305`) second on production and omits it from staging's
   first 500. Exact lookup finds the concept on both, but staging reports no synonyms. The local
   snapshot with the exact version hash reported by staging contains only its `rdfs:label`, whereas
   production class detail supplies Cancer and other synonyms. Re-ranking alone cannot restore
   synonyms absent from the snapshot.
4. **Legacy detail responses lose definitions.** UBERON heart and NCIT Malignant Neoplasm carry
   definitions on production and null definitions on staging. The released SQLite adapter constructs
   these legacy responses without definitions. Later direct inspection also found no definitions in
   the current local UBERON or NCIT snapshots; those need data enrichment as well as the adapter fix.
   GO, DOID and HP do contain captured definitions. Catalog equality alone does not verify snapshot bytes.

An offline scan of the 2026-11-16 production snapshot found legacy BioPortal NCBITAXON IRIs in
91 templates, 40 elements, 7 fields and 877 instances, across 107 distinct IRIs. These are textual
reference counts, not counts of artifacts proved invalid or currently used. They establish existing
data exposure; the live probes above establish failures for four identifiers.

A cutover acceptance bar should preserve existing identifier resolution and constraint membership,
distinguish unresolved branches from valid empty sets, find exact labels/known synonyms/identifiers,
keep exact matches prominent, and preserve the legacy response information used by the picker.
Whole-result equality with BioPortal is not required. Keep affected sources on BioPortal until
their compatibility is established; removing a source from one search allowlist alone is not proof
that browse, class lookup, integrated search and membership all route consistently.

Local evidence is under `$CEDAR_HOME/.cedar/reports/terminology-comparison-2026-12-04/`:
paired request cases and responses, `comparison-summary.json`, and `snapshot-taxon-usage.json`.
The retained batches contain 124 read-only requests, including six initially malformed integrated
requests rejected with 422 and subsequently corrected; those rejections are harness mistakes, not
server defects. Keys were read from the user-provided files into authorization headers and are absent
from retained records. No deployment or artifact was changed. This is targeted API investigation,
not full-corpus acceptance or a rendered-browser review.

### Compatibility candidate and staging acceptance

The December 4 candidate restores exact IRI/local-code/CURIE search, puts exact synonyms ahead of
partial names, returns captured definitions through the legacy adapter, and rejects unresolved
branch/value-set roots with HTTP 404 while preserving successful empty results for known leaves.
Membership verification respects the same local-search eligibility as result lookup. NCBITAXON is
excluded from both default local allowlists until its BioPortal identifiers are supported consistently;
its stored OBO snapshots are retained, and existing artifacts are not rewritten.

NCIT extraction now recognizes `P90`/`FULL_SYN` names and `P97`/`P325` definitions. Extracting NCIT
names opts the snapshot into the existing all-names identity format so enriched content gets a distinct
version. The verified retained submission 150 (26.07d, raw SHA-256
`1ca65f029c195b7bb4af585387a0f49772f1ce35cd8b08b35c6d8ce088fdcc07`) yields 206,860 classes,
242,234 edges and 891,553 names. The enriched version is
`d491ba8fb9fb0dd9558ca1aea518d7832410a265e97972f3e4e2de8bd7570e92`; the original
`097b60dce16b37d640ae780bd9fa7dc99312072bc2f0d673a473e01f5ca7729a` remains available for pins.
The candidate's class/property content before opting into all-names hashing exactly reproduces the
original version hash. “Cancer” is captured for Malignant Neoplasm (`C9305`) and finds it within ten hits.

UBERON's definition backfill uses its verified retained raw source
`938f51e7c3fc9fcbe5a2863eb346da8033737e568af5836958891c4c6bfb1192` supplies 22,072 definitions,
including heart. The candidate enriches a separate copy; the original file remains untouched.
Definitions are outside the existing content-identity format, so this enrichment retains version
`76b16427bc4e25aa2fa23b070df9f2f533d4012d9850c51c255a2a714d9848ce`. The candidate catalog
selects that copy, and the UBERON index was refreshed with it. Identifier, preferred-label and
hierarchy identity is verified unchanged. This follows the existing additive definition-backfill
contract, whereas NCIT's newly captured names require a distinct version.

The companion spreadsheet-validator change carries an explicit `constrained` flag in its generated
column schema. A successful empty terminology set rejects nonempty inputs; unconstrained text stays
free. A failed terminology request fails schema generation. Existing nonempty permissible lists remain
constrained even if an older caller omits the flag.

Run the read-only deployment regression against staging with a user key:

```bash
python3 ops/terminology/cedar_picker_compatibility.py \
  --key-file ~/.cedar-staging-martin-key \
  --output "$CEDAR_HOME/.cedar/reports/terminology-fixes-20261204/staging-acceptance.json"
```

An omitted branch operator defaults to `is-a`, which includes the root. A known leaf therefore
returns itself. Use `descendant-of` to test an empty page and distinguish it from a missing root.
The script also checks exact identifier and synonym ranking, definitions, stable pagination, old NCIT pins,
missing-versus-empty branches, unpinned BioPortal retrieval and legacy NCBITAXON lookup/membership. Whole-result equality with
BioPortal is deliberately not an assertion. Run it only after the candidate code, NCIT snapshot/index
and routing exclusions are deployed together; the original staging release is expected to fail it.

Preparation and verification evidence is under
`$CEDAR_HOME/.cedar/reports/terminology-fixes-20261204/`. The isolated staging preparation directory is
`/srv/cedar/.cedar/terminology-compat-20261204/`; `prepare.log` must end in
`STAGING_CANDIDATE_READY`, and `finalize.log` must end in `STAGING_FINALIZED` before deployment.
Finalization incorporates the UBERON definition copy, rebuilds its index entry, checks SQLite integrity,
and records candidate checksums. Keep checksum guards, original source/jar/config backups,
and the original catalog/index beside their candidates. The guarded deployment and rollback scripts
accept only the staging hostname and the `cedar` account. The deployed terminology jar SHA-256 is
`3adaf266ea3087f999e22972134d026c728873332a83128f3c4e078b080679e8`. All 31 live staging
requests and their compatibility assertions passed after deployment, recorded in
`staging-acceptance-final.json`. The final Java suite passed 1,336 terminology tests; spreadsheet
tests had 17 passes plus one pre-existing disabled integration test. Additional checks passed against the real NCIT/UBERON candidate data through the
packaged adapter, including both snapshot and index routing, preserved pins and missing/empty roots.
The packaged spreadsheet validator passed against both local and staging terminology HTTP services;
the standalone spreadsheet service itself was not redeployed.
Deployment simulations cover checksum refusal and automatic rollback after startup failure; rollback
also passes after each of the five catalog/index rename states, including repeated invocation.
The live checks exposed an additional BioPortal response shape: a known leaf's descendants can be
the bare array `[]`. The adapter now maps only that empty shape to a successful empty page, retaining
errors for malformed/nonempty arrays. A regression covers direct descendants and unpinned integrated
retrieval; the final staging check exercises the latter against BioPortal.
The final candidate's local whole-stack smoke passed. Safari verification also passed in the staging
legacy designer: UBERON CURIE and synonym searches returned heart with its definition; NCIT cancer
ranked C9305 first through the class-only SQLite route. Selection produced the expected NCIT type
and UBERON value-constraint IRIs in the visible draft JSON schema. The unsaved test draft was
discarded. Evidence is in `safari-*.json` beside the API results. Production has not been changed.

### Small UI search comparison matrix

`ops/terminology/cedar_picker_matrix.py` compares the old production server and new staging server
using GET searches/lookups and read-only `POST /bioportal/validate-term` membership checks.
It uses the actual legacy UI shapes: authoring Type uses `scope=classes`,
authoring Values uses `scope=classes,values`, and ontology-constrained metadata entry adds
`suggest=true`. The UI requests a 500-result window; first-ten visibility is measured separately.
Keys stay in request headers and are not saved. Run from `cedar-development`:

```bash
python3 ops/terminology/cedar_picker_matrix.py --fail-on-regression \
  --output "$CEDAR_HOME/.cedar/reports/terminology-fixes-20261204/picker-matrix.json"
```

The matrix contains 54 paired searches: 16 cases in both authoring modes, two fallback controls,
six metadata-entry autocomplete cases and seven catalog-freshness probes in both authoring modes.
All seven freshness targets also receive paired ontology-membership checks.
`--section authoring|autocomplete|freshness` runs one part.
The cases span UBERON, NCIT, DOID, GO, HP, OBI and NCBITAXON; exact names, capitalization, synonyms,
CURIEs, full IRIs, multiword/reordered queries, typed prefixes and a no-match sentinel. Unscoped
and multiple-ontology searches act as fallback controls. It records total counts, top-ten overlap,
retention of production's leaders within staging's returned window, target ranks, definitions,
and selected-class resolution. It flags failed freshness-target membership, HTTP failures, lost known targets, exact preferred-label
results lost or demoted past ten, missing definitions on shared leading results, and changed
fallback identifier ordering. Count differences and arbitrary rank changes are diagnostic, not
automatic failures. A retained first-500 window cannot establish whole-ontology recall.

The December 4 post-fix run found no compatibility flags in 40 paired searches or 11 paired class
lookups. All 18 mixed-scope/unscoped/multiple-source fallback controls had the same ordered
identifiers. Representative differences were:

| UI route and query | Old server | New staging server | Interpretation |
| --- | --- | --- | --- |
| Type: UBERON `UBERON:0000948` | 16,756 hits; heart first | 1 hit; heart first | Exact identifier lookup removes unrelated broad matches. |
| Type: UBERON `cardium` | 1 hit; heart first | 89 hits; heart first | Wider name matching, preserved exact-synonym prominence. |
| Type: NCIT `cancer` | C9305 second | C9305 first | Enriched synonym retained; 3/10 shared leaders, all old top ten remain within the new first 500. |
| Type: GO `biological process` | 24,590 hits | 14 hits | Broad property matching differs; counts are not interchangeable. |
| Autocomplete: UBERON `cardium` | No hits | Heart first | Improved synonym findability. |
| Autocomplete: NCIT `cancer` | C9305 at rank 425 | C9305 first | Exact synonym becomes immediately visible; other leading suggestions differ. |

GO follow-up checked `biological regulation` (GO_0065007) and `biological phase` (GO_0044848),
which production includes among its top ten for `biological process` and staging omits. Both class
lookups succeed on both deployments; both rank first when searched by their own names. Their
definitions contain the original query words while their names/synonyms do not. This supports a
matching-policy explanation for those examples, not missing classes. It does not explain every
one of the 24,590 production hits. Staging retains the primary definition for both; BioPortal also
returns an additional explanatory comment as a definition for biological phase.

The evidence is `picker-comparison-matrix.json` (authoring plus eight GO follow-up GETs) and
`picker-autocomplete-matrix.json` in the compatibility report directory. These are API comparisons
of UI request shapes; the separate Safari checks above establish rendered search and selection
for the targeted UBERON and NCIT cases. This matrix does not cover every ontology, branch/value-set
constraint, property search, obsolete-class policy or modern picker route. Before cutover, preserve
the exact-term/selection contracts and explicitly accept the broad-search matching/ranking changes;
do not substitute identical result counts for that decision.

### Broad-search cutover review: hold for catalog freshness

The initial 40-case pass was insufficient to approve cutover. The five-source staging refresh below
now resolves the seven confirmed missing targets; broader catalog readiness remains open. A deeper
December 4 review sampled
33 old results absent from staging's first 500: for each applicable query/mode it took the first
two omissions and the middle omission, rather than choosing only familiar terms. Twenty-nine
resolve on staging and rank first when searched by their own labels. Fifteen of those contain the
original query words in a captured name, consistent with ranking beyond the initial window;
fourteen do not, consistent with broader BioPortal matching. Ten of those fourteen contain the
query words in their definitions. The remaining four broader matches are not fully attributed
to a particular BioPortal field or analyzer. This is a targeted sample, not an estimated failure rate.

Four sampled terms were genuinely absent from the pre-refresh staging snapshots:

| Source | Term | Identifier |
| --- | --- | --- |
| NCIT | Mismatch Repair Cancer Syndrome 2 | C229035 |
| NCIT | Melanoma-Associated Antigen D2 | C228112 |
| DOID | microcephaly, epilepsy, and diabetes syndrome | DOID_0070829 |
| DOID | microcephaly, epilepsy, and diabetes syndrome 2 | DOID_0070831 |

The freshness run's additional leading-result lookups found three more production-200/staging-404
gaps: NCIT C229034 and C229036 (Mismatch Repair Cancer Syndromes 1 and 3), and DOID_0070830
(microcephaly, epilepsy, and diabetes syndrome 1). Thus at least seven lookup gaps are confirmed;
the original four have the explicit mixed-scope search and membership reproductions below.

Before the refresh, all four resolved on production and ranked first in production exact-name
searches, but returned 404 on staging with no staging exact-name match. Staging's mixed-scope Values search offered all four
through BioPortal, but ontology membership changes from `passed` on production to `failed` on
staging. Safari also confirms the Values picker displays and selects C229035 with an enabled Add
control (`safari-freshness-gap.json`); no artifact was saved. The failed membership check uses an
ontology constraint, not an explicit class whitelist. This inconsistent search/detail/ontology-membership
contract is a blocker, regardless of whether the original difference came from a newer upstream
release or an ingestion omission.

The pre-refresh staging catalog held NCIT **26.07d** (206,860 classes), re-extracted December 4 from
its July submission; production's BioPortal metadata reports **26.11e** (208,345 classes, released
December 2). Staging DOID is **2026-06-30** (19,578 classes); production reports **2026-11-30**
(19,875 classes). Direct read-only queries of both staging snapshot files confirm the four IRIs
are absent. Re-extracting an older source improved names/definitions without making that source
current. Equal local and staging catalog files never established equality with live BioPortal.

**Recommendation:** accept differing counts, deterministic reordering and name/synonym-focused
matching for term selection. Do not reproduce BioPortal's broad property matches merely to equalize
totals: exact intended targets improve, and all 29 present sampled terms remain discoverable by name.
Treat loss of definition-only discovery as an explicit search-contract difference, not semantic-search
equivalence. Partial `melan` autocomplete still puts Melanoma at rank 12, versus 60 on production;
improving that ranking is useful future work but not a cutover regression.

**Do not infer catalog-wide production readiness from the five-source refresh.** The verified
NCIT/DOID update below resolves these seven missing targets while preserving historical pins.
Other stale sources need verified refreshes or consistent BioPortal routing across search, detail,
expansion and membership.
Retain NCBITAXON's existing fallback. Re-run freshness and selection checks after mitigation and
check freshness across the intended locally served catalog, since two stale sources do not establish
that others are current. A freshness/fallback policy is needed to prevent recurrence as BioPortal
moves forward; silently ignoring missing local membership is not a repair.

The original `freshness` run captured four exact-name failures and seven failed selected-class
lookups and exited nonzero under `--fail-on-regression`. The current matrix explicitly covers all
seven targets and their ontology membership; the post-refresh run passes. Evidence: `broad-search-review-cases.json`, `broad-search-review.json`,
`broad-review-ontology-metadata.json`, `broad-review-selection-gaps.json`, and
`picker-freshness-matrix.json` in the compatibility report directory. Production was queried
read-only and remains unchanged. No mitigation deployment is implied by this review.

### Verified snapshot promotion: local → staging → production

Prepare a candidate catalog locally, ingest current upstream submissions into new immutable snapshot
files, and build an index for the selected sources. Do not replace a deployment's entire catalog with
the workstation catalog: merge the selected snapshot and provenance rows, move only their `latest`
tags, and preserve every prior snapshot and non-latest tag. Rebuild the corresponding index entries
on a copy of the deployment index. Check content hashes, old-pin resolution, exact-name recall,
definitions, membership and identifier removals before swapping the catalog/index under a stopped
terminology service. Keep the previous pair for rollback. Promote the same checked snapshot bytes
and manifest to production only after staging acceptance and explicit production authorization.

The December 4 refresh candidate covers NCIT submission 154 (26.11e), DOID 678 (2026-11-30),
UBERON 357, GO 1836 and HP 628. UBERON's submission metadata still declares `2023-07-25`,
but the downloaded OWL's version IRI identifies the `2026-11-05` release; use submission identity
and content checks rather than that metadata label alone. Local checks
restore all seven missing NCIT/DOID targets on both snapshot and indexed search paths, including
lookup and ontology membership. Cancer synonym recall, heart definitions and the original NCIT pin
also pass. The 51 identifiers removed across these five candidates all return 404 from current
BioPortal. This establishes agreement on those removals, not compatibility with every stored
unpinned reference. Historical snapshots remain available for pinned constraints.

OBI submission 67 is **excluded**: six imported identifiers in the older local snapshot still resolve
in BioPortal but are absent from the downloaded OWL, which has no `owl:imports`. The identifiers
are CHMO_0000087, CHMO_0000089, CHMO_0000102, CHMO_0000701, NCBITaxon_11050 and NCBITaxon_197562.
The searchable-release investigation below resolves this discrepancy: use submission 66 for
compatibility and keep upload-only 67 out of promotion.

The read-only `cedar_catalog_freshness.py` audit of 1,213 enabled sources found 821 matching latest
BioPortal submission IDs, 279 behind, 30 with unverified local provenance, 67 from other providers,
and 16 whose upstream metadata could not be verified. These are pre-refresh counts. Matching a
submission proves source freshness, not extraction correctness. Different-provider and unavailable
metadata cases are not automatically stale. Updating these five addresses three of the 279 behind
sources and two of the other-provider cases; it does not settle catalog-wide readiness. Removing
sources from existing global allowlists is not a safe blanket remedy: those gates also affect pinned
requests. Any fallback policy must preserve explicit version resolution.

Evidence and the five-source promotion bundle are under
`$CEDAR_HOME/.cedar/reports/terminology-refresh-20261204/`: `bundle-manifest.json`,
`ontology-refresh.tar.gz`, `catalog-freshness-before.json`, and `removed-iri-upstream-check.json`.
**Staging deployment and live acceptance passed on December 4.** Deployed catalog, index and
snapshot hashes match the verified package; the terminology application jar is unchanged from the
previous tested fix (`3adaf266…679e8`). All historical catalog rows remain and the other 1,262 indexed
sources are unchanged. The candidate passed 59 explicit checks. The live expanded matrix passed
54 paired searches, 17 paired class lookups and seven paired ontology-membership checks with zero
review flags; all 31 compatibility smoke requests passed, including historical NCIT/UBERON pins,
empty/missing branches, definitions, pagination and NCBITAXON fallback.

Safari verified NCIT C229035 in the ontology-filtered Type picker and DOID_0070831 in the Values
picker: both appeared first, displayed definitions, enabled confirmation and placed the correct IRIs
in the draft JSON schema. The unsaved draft was discarded; no artifact was saved. Evidence is
`picker-matrix.json`, `staging-compatibility.json`, `deployed-verification.json`, `safari-*.json` and
`verification-checkpoint.json` in the refresh report directory. The matrix measures a first-500
window and first-ten visibility, not exhaustive recall or identical matching semantics.

Production remains unchanged. OBI was excluded from this five-source deployment. The initial
upload-based audit flagged 276 additional sources; the searchable-release audit below supersedes
that count and explains the OBI discrepancy. Submission lag is not itself evidence that a particular
term is missing. The broader refresh/fallback policy must preserve historical pins before a general
production switch.

### Server-managed release checks

The terminology server owns its timer and workers. Both checking and ingestion default to off.
For native deployments, put a YAML overlay named `cedar-terminology.yml` beside the configured
catalog. An explicit `-Dcedar.config.terminology.policyFile=/absolute/path/to/file.yml` on that
JVM wins. Keep the policy, worker classpath and staged files writable only by trusted operators
and the service account. Restart terminology to change settings. Start with checks alone.

```yaml
refresh:
  enabled: true
  checkEvery: 5m
  maxConcurrentChecks: 3
  pollEvery: 7d
providers:
  bioportal:
    pollEvery: 24h
ontologyOverrides:
  NCIT:
    pollEvery: 12h
  AAT:
    enabled: false
```

For a first discovery pass on a development machine with no overlay yet, copy
[the discovery policy](terminology/cedar-terminology-discovery.yml) beside the catalog as
`cedar-terminology.yml` with mode 0600. Run `cedarcli native restart microservice terminology`.
It admits three checks per two-second tick while the initial queue drains. The normal provider
intervals still apply to completed checks. Remove `checkEvery` after the initial pass to return
to five-minute sweeps. Leave ingestion disabled until release changes and transfer costs have
been reviewed. Expect one entry in `checks` per routed source with a snapshot. Compare the
terminology and monitor reports and inspect the retry time for any failed check.

The server considers the union of local search and browse routes with a current catalog snapshot.
One writer owns the lock in `<catalog filename>.refresh/` beside the catalog. Its `state.sqlite`
persists the last check, next check, failure count and result per source. A changed version or
provenance invalidates the previous result. The server spreads due work over ticks. Failed checks
retry after one hour, doubling up to one day or the configured interval, whichever is shorter.
A slow publisher occupies one worker. Each tick can schedule other sources within the concurrency
and queue limits. A source already queued or running cannot be submitted twice. Run one scheduler
per store. Pause it before offline catalog work. The writer lock coordinates scheduler instances only.

BioPortal requires the newest parsed and indexed submissions to agree. Check the reason in
Monitoring for missing local provenance, processing errors or a mismatch between submissions.
Publisher checks use GitHub's SHA-256 for an exact latest release asset when present. For a Zenodo
deposit, the server verifies the retained local archive against its catalog SHA-256 and compares
its length and transport checksum with the completed deposit. A mismatch, missing evidence or
unavailable metadata falls back to streaming the complete publisher file. This can consume
significant bandwidth. Staging always checks the actual downloaded bytes before accepting them.
The core module's `refresh-sources.properties` records reviewed URLs and acronym aliases.
OBO defaults to the lowercase acronym PURL. GitHub uses the latest release asset.
EPA-PFAS needs the specialized ingest worker and CompTox key to compare normalized content.
Without a usable adapter a check reports Unsupported. A changed file can be older than the
local one. Review dates and provenance before approving it.

Monitoring → Terminology → Inventory keeps local health separate from upstream status. Use Show
to filter changes or failed and unverified checks, then open a source for UTC times and details.
The read-only `GET /terminology-report` adds `refreshEnabled` and `checks` keyed by acronym.
Reload reads the current check map alongside the cached inventory. It never initiates an ingest.

**Review changed releases before widening staging.** If an earlier batch retained a working
catalog, raw archives, snapshots and per-source checks, compare them with current server decisions.
Run from `cedar-development` with the paths to the live catalog and the retained batch.

```bash
python3 ops/terminology/cedar_refresh_review.py --catalog "$catalog" \
  --candidate "$batch/store/work.sqlite" --checks "$batch/checks" --output "$batch/review.json"
```

The report binds each source to its served version and exact BioPortal submission or publisher
digest. It rechecks file hashes and counts losses before carrying forward the recorded review
reasons. Missing or mismatched evidence yields an unverified row and a nonzero exit. A match
identifies an earlier extraction, so a new same-ID upload still requires direct verification.
The report never approves a release.

**Staging.** Build the current Java modules with `cedarcli build java`. From the native development
profile with Java 17, prepare an absolute classpath for the isolated worker and test it offline.
The worker and the server must come from the same build. For packaged deployments supply the
corresponding ingest and dependency JARs on the server host.

```bash
cd "$CEDAR_HOME/cedar-terminology-server"
work=$(mktemp -d)
./mvnw -pl cedar-terminology-server-ingest dependency:build-classpath   -DincludeScope=runtime -Dmdep.outputFile="$work/deps"
printf '%s:%s\n' "$PWD/cedar-terminology-server-ingest/target/classes" "$(cat "$work/deps")" > "$work/worker.cp"
server=$(find "$PWD/cedar-terminology-server-application/target" -name 'cedar-terminology-server-application-*.jar' -print -quit)
java -cp "$server:$(cat "$work/worker.cp")"   "$CEDAR_HOME/cedar-development/ops/terminology/RefreshLifecycleGate.java" "$work" "$work/worker.cp"
```

The gate starts a loopback provider in a temporary store, changes its version, checks refusal of
a wrong approval and verifies the approved switch, historical pin and search marker on restart.
Install the tested classpath file at a stable absolute path and add this section to the overlay.

```yaml
ingestion:
  enabled: true
  classpathFile: /absolute/path/to/worker.cp
  stageOnly: [BP-METADATA, OBI]
  heapMiB: 2048
  timeoutMinutes: 10
  maxStagingMiB: 1024
  minFreeMiB: 8192
  abandonedAfterDays: 7
  approvals: {}
```

This pilot permits exactly two acronyms while discovery continues for all routed sources.
An omitted or empty `stageOnly` allows every routed source when ingestion is enabled.
Approvals outside a nonempty list are rejected at configuration time. Remove approvals and set
`ingestion.enabled` to false after a trial. Restart terminology to apply the change. The saved
checks and any staged review evidence remain available.

**Storage and retention.** The packaged staging budget is 16 GiB across candidates with 4 GiB
reserved free. The example limits the pilot to 1 GiB with 8 GiB reserved. The server checks
available space and logical file sizes before launch, every 250 ms during staging and before
retaining a candidate. A worker can temporarily exceed the budget between samples. A
`StagingLimitExceeded` failure leaves existing candidates alone. Check free space, inspect
retained directories and adjust limits before retrying. Use filesystem quotas where a hard
limit on transient writes is needed.

A failed or timed-out job discards its private work. Before staging again, the server expires
marked `.pending-*` directories older than `abandonedAfterDays` only when the recorded worker
PID is gone. It never automatically removes completed candidates, including approved and
superseded releases. Keep them for review. When retiring evidence, pause ingestion, verify the
candidate is unreferenced by the policy, current checks and all catalogs, then archive it
outside the candidates directory before freeing space. Never prune served or pinned files.

A single child JVM at a time builds a separate candidate catalog, snapshots, raw archive and
search index under `<catalog filename>.refresh/candidates/`. Checks cover normalized identity,
class counts, indexed labels, identifiers, properties, definition loss, loss of the full hierarchy,
ontology IRI and license. OWLAPI parse-error identifiers require review even when the candidate
hash matches the current version. Placeholder numbers can change between parses of identical
bytes. A changed validation revision invalidates older Ready results and approvals. Only a fresh
check with the new rules can issue an approval ID. Review holds cannot be approved through this
workflow. Follow the compatibility procedure below for held releases. The automated checks do not replace a review
of semantic changes, actual template targets or upstream licensing.

**Activation.** Inspect the Ready directory named by the approval ID. Verify release provenance,
constraint compatibility and storage headroom. Back up the catalog and index together. Set
`ingestion.approvals` to a mapping from exact acronym to the quoted 64-character approval ID
from Monitoring, distinct from the candidate version hash. Keep checking and staging enabled.
Restart the single writer, then verify the current and indexed versions and history and remove
the approval from the policy. A mismatched ID cannot select a different candidate.
The worker checks the fingerprint against the prior version and staged files and uses a single
SQLite transaction across the catalog and index. Both require DELETE journaling and FULL sync.
A failure leaves the previous tag and index intact. An interrupted attempt can leave unreferenced
files. Keep them until ownership has been checked. If a published release needs to be reversed,
stop terminology, restore the backed-up pair together, remove approvals and restart.

### Searchable-release refresh workflow

**OBI's discrepancy is a release-selection problem, not a missing-import extractor defect.**
BioPortal submission 67 is `UPLOADED` only. Submission 66 is parsed (`RDF`) and searchable
(`INDEXED`). The class API resolves the latest parsed submission, as shown by
[BioPortal's resolver](https://github.com/ncbo/ontologies_api/blob/master/helpers/application_helper.rb#L445).
An explicit `ontology_submission_id=66` lookup of CHMO_0000087 returns 200; submission 67 returns
404 because it is unparsed. The ordinary latest class lookup returns 200. Submission 66's downloaded
OWL contains all six disputed identifiers. Its extracted snapshot is
`2d601a753f1050ee174ef102724dd43475d08400771606c1435df5c0866fc64c` (5,239 classes), and all six
pass packaged-server lookup, IRI search, label search and ontology-membership checks locally.
Both submissions declare `2026-07-27`, so the declared version string cannot distinguish them.
The generic ingester's highest-upload behavior remains useful for acquiring new material; a
compatibility refresh must instead select an explicit searchable submission.

`cedar_catalog_freshness.py` now records latest uploaded, parsed and indexed IDs separately. It
selects a compatibility target only when the latest parsed and indexed IDs agree. Missing status,
parsing/label/search-index errors or graph/index disagreement require review. `ERROR_DIFF` and
`ERROR_ANNOTATOR` remain recorded warnings because those processing jobs are separate from class
search. Matching submission IDs does not prove extraction correctness.

The corrected December 4 audit, against a local baseline with staging's five refreshed latest tags,
found 810 matching searchable submissions, 267 behind, 41 unverified upstream statuses, 30 with
unverified local provenance and 65 from another provider. Of the previous 276 stale classifications,
three now match the searchable release and six lack sufficient processing status. OBI is the one
explicitly investigated other-provider source included in the refresh plan; the other 135 review
cases are excluded. Audit evidence is in
`$CEDAR_HOME/.cedar/reports/terminology-refresh-tail-20261204/searchable-freshness.json`.

`ops/terminology/cedar_refresh_batch.py` provides three phases:

1. `plan` accepts only the searchable-release audit, records exact submission IDs, baseline snapshot
   identities and hashes, and lists excluded sources. `--include-reviewed OBI` includes the
   specifically investigated provider comparison; it is not a blanket other-provider override.
2. `run --apply` copies the baseline to a separately named candidate catalog beside it. It refuses
   `catalog.sqlite` or the baseline as its output. Each ingest uses `--submission ID`, which does not
   move `latest`; only a passing gate moves the candidate's latest tag. It retains raw downloads,
   provenance and all old snapshots. Each attempt must produce a new successful `ingest` event
   for the exact source and submission, even when the content hash stays the same. Start,
   retrieval and completion timestamps must be present and ordered. Resume skips completed
   sources and continues pending ones.
   Failed or held cases require investigation and a separate retry plan.
3. `bundle` refuses unfinished batches, checks that historical snapshot rows, old files and non-latest
   tags are unchanged, and verifies that held sources still point to their baseline. It exports only
   validated snapshot/provenance/source rows and exact snapshot/raw bytes, plus a checksum manifest
   and an excluded-source list. It never exports a replacement catalog or deploys anything.
   The bundle checks the baseline event history and compares the selected event with its complete
   candidate row. Carry that event ID and the original timestamp strings through promotion even
   when a snapshot already exists. Preserve the snapshot's first-observed date. Candidate-only
   attempts do not establish when the active deployment last ingested a source.

For a refresh with known CEDAR constraint targets, pass the stored-target inventory to
`plan --stored-targets /path/to/stored-target-checks.json`. The input is a JSON array with
one record per check, for example `{"acronym":"HL7","iri":"urn:example:target","present":true}`.
Use the inventory measured against the baseline. The plan freezes the distinct previously
resolving IRIs for each exact acronym. A missing target keeps the release under review and
appears in `lostConstraintTargets`. Packaging recomputes the intersection from both snapshots
and refuses the loss even if the publisher confirms retirement or a content review approves it.
Resolve affected fields and measure a new baseline before replanning. Omitting the file leaves
this extra check inactive. Checks marked `present: false` are pre-existing gaps.

Different catalogs can share a snapshot directory. A new snapshot whose default path is occupied
gets a separate path beneath its acronym directory. The catalog records the selected path.
Always read `snapshot.file_path` when copying or verifying a version. This also protects names
such as `FBBI` and `FBbi` on a case-insensitive volume. Publication uses a same-filesystem hard
link for the normal path, so the snapshot filesystem must support hard links.

The per-source gate checks SQLite integrity and immutable content identity; nonempty class content;
nonblank labels (unchanged snapshot bytes retain a visible pre-existing-quality warning); retained definitions; every removed identifier (up to 20) against current BioPortal;
and five deterministic active-term probes through the packaged terminology service. A removal that
still resolves, an HTTP/rate-limit failure, more than 20 removals or any failed service probe holds the
candidate. A hierarchy-edge decline greater than 25% also requires review, even when every class
survives; packaging rechecks this guard. It is a coarse loss detector, not proof of hierarchy
equivalence. Probe paths cover class lookup, ontology membership, exact IRI and preferred-label recall.
A held change can be accepted after a separate recorded review verifies every removed identifier
returns 404 and every lost definition is also absent from the current BioPortal class response,
with the selected searchable submission unchanged. A positive definition control must pass.
The existing definition policy deliberately excludes `rdfs:comment`; do not silently broaden it to
match BioPortal's fallback. The December 4 OBA/ZP/EFO/UPHENO review checked all 554 affected source classes:
their captured definition annotations were removed, while BioPortal substitutes comments for 449
(21 OBA, 87 ZP, one EFO, 340 UPHENO). Those cases can be reviewed as an expected policy difference only with exact
source-annotation/API evidence and a visible warning; identifier-removal checks still apply.
The default 600-second per-source timeout bounds a stuck importer; failure preserves the previous
latest tag. These are bounded compatibility gates, not exhaustive ontology equivalence. Empty class
candidates need separate acceptance rather than weakening the class-picker gate.

LC-MEDIA submission 18 illustrates why the content gate is separate from submission freshness: its
metadata declares SKOS, while its downloaded N-Triples contain ten `owl:Class` assertions, MADS
authoritative labels and no `skos:Concept` assertions. The SKOS extractor produces no classes.
BioPortal's class listing also returns an empty collection despite reporting 29 entries, and all seven
old class lookups return 404. Retain the previous snapshot pending format-specific review; a parsed
and indexed status alone is insufficient acceptance evidence.

Multi-file ontology ZIPs require a retained import-resolution review before promotion.
`Submission.masterFileName` now carries BioPortal's declared root into `OntologyArchive`, which
preserves the ZIP tree and maps bundled imports through XML catalogs, ontology header IRIs and
unambiguous filenames (including historical workstation `file:` imports). It refuses ambiguous
roots, unsafe member paths and catalog targets outside the archive. Single-document ZIPs remain
supported without a declared root. New snapshots retain the root in `archive_master_file` metadata
for offline backfill; older multi-document archives without that metadata require explicit review
rather than guessing the largest member. OBO-import detection streams the source instead of
retaining every line of a potentially gigabyte-sized OWL download in memory.

The December 4 fixed-ingester verification recovered ICPS submission 7 as 397 classes and OFL
submission 5 as 2,992. ICPS covers all 398 listed BioPortal identifiers except the intentionally
excluded `owl:Thing`; OFL covers all 2,967 enumerated identifiers (the API advertises 2,968).
All 3,364 non-Thing listed identifiers pass packaged-service lookup, membership and indexed IRI
search. All nine differing BioPortal preferred labels still find the correct identifier through
both direct and indexed search. OFL's 25 additional classes are explicitly declared in its bundled
`imports/cob.owl`; all seven lost hierarchy links between surviving terms are also absent upstream.
The corrected OFL snapshot has no definition losses against its baseline. Evidence lives under
`$CEDAR_HOME/.cedar/reports/terminology-exclusions-20261204/` (`zip-coverage.json`,
`zip-search-check.log`, `ofl-extra-source-proof.json`, `ofl-edge-review.json`).

A reviewed archive or hierarchy exception is accepted by `bundle` only with a checksum-bound review
record naming the exact acronym, snapshot version, snapshot file hash and raw download hash. All
review checks must pass and all referenced evidence must retain its recorded checksum. Missing,
failed, stale or mismatched reviews leave the guards in force; `run` never approves them automatically.
Reviewing an expected difference does not authorize changing the extractor's general hierarchy or
label policy. The 1,341-test terminology suite and 39 refresh-workflow tests cover the implementation
and review guards; source-level verification remains separate from these offline suites.

KTAO submission 21 needs a hierarchy compatibility decision before promotion. All 75 currently
confirmed lost child links still served by BioPortal are explained by the explicit equivalence of
CHEBI_36080 and PR_000000001: BioPortal expands equivalent parents, whereas the extractor retains
asserted subclass edges and deliberately omits named-class equivalence edges. This affects branch
browsing and membership, not just presentation. `ktao-edge-review.json` and `ktao-source-review.json`
retain the API and source evidence. Do not waive this discrepancy based solely on disappearing
identifiers or on a matching class count.


CHEBI remains held: its parsed graph is submission 229 while its search index remains on 227.
Replan only after those IDs agree. PR's BioPortal download was truncated twice near 1.07 GB of the
advertised 1,279,414,670 bytes; its range endpoint returned JSON iterator metadata rather than file
bytes. Do not append those responses to a partial file.

BioPortal downloads require a complete HTTP 200 response. The downloader stages bytes in the
destination directory and replaces the target atomically after checking the transfer. The PR
submission 94 endpoint ignored gzip negotiation. Range probes on PR and the smaller BIN submission
2 returned HTTP 206 with JSON range metadata instead of the requested bytes. Never concatenate
those responses with an interrupted download.

PR was recovered from the publisher's complete compressed source at
`https://proconsortium.org/download/current/pro_reasoned.owl.gz`. Its gzip integrity, expanded byte
count and the entire 1,074,749,440-byte available BioPortal prefix were verified; a complete BioPortal
raw-file hash is **not** claimed. The source itself declares version 73.1 while BioPortal submission
94 is labeled 73.0. The candidate records backend `proconsortium`, publisher version 73.1 and
submission ID 0, with BioPortal 94 retained separately as the compatibility reference. All 332,990
current BioPortal class identifiers **and preferred labels** match the publisher snapshot exactly;
all 87,356 removed baseline identifiers are absent from the complete current listing. There are no
blank labels or lost definitions. Packaged-service lookup, membership and search probes pass.
The raw compressed download and its explicit alternate-source review are retained alongside the
new immutable snapshot `7449ae5d92fefb5bc18ba80bfcdafc2aff0c8cb97ec969e529bdac9c324b342d`.
Evidence is `pr-publisher-verification.json`, `pr-upstream-coverage.json`, `pr-upstream-classes.json`
and `PR.content-review.json` in the exclusions report directory.


Example (source the normal profile before scripts outside `cedarcli`):

```bash
python3 ops/terminology/cedar_refresh_batch.py plan \
  --audit "$REPORT/searchable-freshness.json" --catalog "$STORE/catalog-refresh-tail.sqlite" \
  --include-reviewed OBI --output "$REPORT/refresh-plan.json"
# Compile RefreshSnapshotGate.java against the current packaged terminology server into $GATE_CLASSES.
python3 ops/terminology/cedar_refresh_batch.py run --apply \
  --plan "$REPORT/refresh-plan.json" --candidate "$STORE/catalog-refresh-work.sqlite" \
  --output "$REPORT/run" --classpath "$STORE/ingest-cp-refresh.txt" \
  --ingest-classes "$CEDAR_HOME/cedar-terminology-server/cedar-terminology-server-ingest/target/classes" \
  --server-jar "$SERVER_JAR" --gate-classes "$GATE_CLASSES"
python3 ops/terminology/cedar_refresh_batch.py bundle \
  --plan "$REPORT/refresh-plan.json" --state "$REPORT/run/state.json" --output "$REPORT/bundle"
```

The December 4 local refresh and exclusion review accepted all **268** selected candidates:
171 changed normalized content and 97 retained identical content with newer submission provenance.
Every one of CTCAE's 4,049 and RXNORM's 3,226 removed identifiers returned 404 from current BioPortal,
with a positive control and unchanged searchable-release IDs. KTAO's 3,214 removed identifiers are
also absent from the current listing.

KTAO submission 21 uses an ontology-specific named-equivalence expansion. Equivalent named classes
share parents and children without introducing alias cycles; other ontologies retain their existing
extraction policy. All 177 added edges are returned by BioPortal. The 75 previously missing links
pass direct-child and depth-one branch checks; all 177 pass descendant, membership and search checks
against the packaged server. Its snapshot is
`349a82e40637418320807184d3586d655f43f646e667a0d8b0bbcd626a166afc`.
The complete upstream class listing is covered except the deliberately excluded `owl:Thing`.
All 18 differing BioPortal preferred labels still find their expected identifiers. This does not
claim complete definition parity: 491 old definitions disappeared, of which 490 are empty upstream
and one is an editorial `rdfs:comment` excluded by the existing definition policy. Other existing
comment-as-definition differences remain outside this hierarchy repair.

LC-MEDIA submission 18 declares SKOS but contains MADS. The extractor selects members of
`http://id.loc.gov/vocabulary/mediaTypes`, captures authoritative labels and definition notes, and
retains the SKOS path for older sources. All ten source-declared members and labels match the
snapshot; the publishing organization is excluded and all seven old identifiers survive.
Snapshot: `db3b7f1224ceb1b1ebbd83a6d19d5ecf42730358e85cca28c88cda24a0c73836`.
BioPortal still advertises 29 classes but enumerates none. Source-backed local results therefore
cannot be described as equivalent to that unavailable upstream listing.

CHEBI's parsed and indexed submissions now agree at 229, version 258. Its snapshot
`c7ba091bed2c52a875ec65fd82e6f44e6bec6887e0477c7022ed55a11b4a7895` contains exactly the 238,658
identifiers in BioPortal's current listing. The one removed identifier is absent upstream; the one
lost definition is empty upstream too. Thirty-two BioPortal preferred labels retain backslash-escaped
quotation marks; local labels use readable quotes, exactly as in the previous local snapshot. The
readable names pass search checks. The data-only deployment still missed verbatim escaped queries;
the subsequent query compatibility package below addresses that behavior without changing snapshots.

ENVS_VARIABLES, NEIC-ONTO and IDEM each retain one pre-existing blank preferred label on a namespace
IRI in identical snapshot bytes. These remain visible quality warnings requiring separate review.
The separate 135 status/provenance/provider audit cases remain outside this batch.

All 268 accepted compatibility submissions passed the final live readiness check. The 1,345
terminology tests and 39 refresh-workflow tests passed. The isolated index passed 1,326 IRI/label
query pairs across 268 sources and 2,244,274 terms. ZIP verification additionally covered every one
of the 3,364 enumerated non-Thing ICPS/OFL identifiers and all nine differing legacy labels. PR's
332,990-term identifier and preferred-label comparison had zero differences. These checks do not
establish complete hierarchy or ranking equivalence with BioPortal.

All 537 bundle members were checked against their hashes. All 5,408 baseline snapshot records and
historical tags were preserved; the live local catalog and six original snapshot files retained
their recorded hashes. The original KTAO, LC-MEDIA and CHEBI pins also pass content-identity and
packaged-service search checks. Current evidence is under
`$CEDAR_HOME/.cedar/reports/terminology-final-sync-20261204/`. The approved
`bundle/ontology-refresh.tar.gz` is 763,002,790 bytes, SHA-256
`d62e80ee3a3432e6278904c05d657b8ed27d22e9f8d21b86f54a29d27e505b59`.
Earlier evidence remains in `terminology-exclusions-20261204/` and
`terminology-refresh-tail-20261204/`. The staging candidate is prepared under
`/srv/cedar/.cedar/terminology-final-sync-20261204/` and is now active on staging.
The staging runtime independently passed all 1,326 indexed query pairs, the 177 KTAO branch checks,
and original KTAO/CHEBI/LC-MEDIA pin checks. Its 5,407 historical snapshot records are retained;
171 latest pointers change and 268 provenance events are added. All 13,063,240 unselected term rows
and 37,395,280 unselected name rows are identical, covering 999 unselected ontologies out of 1,267
indexed sources. The guarded deployment keeps the existing runtime jar and swaps only the checked
catalog/index pair, with rollback copies. All 538 deployed catalog/index/snapshot/archive files match
the candidate checksum manifest; both rollback files match the previous running data. Terminology
health checks pass and the runtime jar is unchanged. The running local catalog and production remain
unchanged; local refreshed data remains in the verified candidate and immutable snapshot store.

The data-only deployment comparison, before the query fixes below, is recorded in
`final-verification.json` in the final-sync report:

| Check | Result and scope |
| --- | --- |
| General legacy picker matrix | 54 paired Type, Values, autocomplete and freshness searches; no compatibility flags. |
| Refreshed-source matrix | 51 paired searches across KTAO, LC-MEDIA, CHEBI, ICPS, OFL, PR and OBI; flags fell from 10 to zero. |
| Selection and membership | 34 paired class lookups, seven paired membership checks, four KTAO branch-search/membership pairs; all staging checks pass. The targeted selection failures fell from five to zero. |
| Runtime compatibility | 31 requests covering synonyms, identifiers, pagination, pins, taxonomy and empty descendants; all assertions pass. |
| CHEBI quoting | All 32 readable labels find their terms; all 32 verbatim escaped BioPortal labels miss. The readable labels are identical to the previous local snapshot, and all 32 escaped queries miss against that old snapshot too. |
| Safari Type flow | LC-MEDIA `microscopic` changes from no result to a selectable term and reaches the unsaved schema; CHEBI `water` resolves with its identifier and definition. |
| Safari navigation and Values | KTAO protein expands to a restored child whose details load; ICPS `Air mattress` is added to the unsaved field's controlled-value constraints with its exact identifier. |
| Browser cleanup | Test draft discarded; workspace returns to its original three artifacts. No artifacts saved. |

At that point, zero comparison flags did not mean identical counts or ranking, nor did it erase the
quoting and LC-MEDIA differences. Both BioPortal-backed Values searches returned zero for LC-MEDIA
`audio` and `microscopic`, while local Type search returns the corresponding source-declared term.
The 135 separate audit cases and three inherited blank namespace labels remain outside this batch.

The staging environment check also reports pre-existing infrastructure drift: MySQL 8.0.46 versus
8.4, Redis 7.0.15 versus 7.2.7, OpenSearch 2.15.0 versus 2.19.1 and Keycloak 22.0.4 versus 26.8.2;
Neo4j version detection reports missing although the live Neo4j health check passes. No infrastructure
versions were changed. The unprivileged `sunid` status view reports terminology healthy with zero log
errors but does not expose its PID/Binary columns; runtime-file identity is verified separately by
checksum. Environment conformance is separate work from this terminology-data promotion.

The subsequent **search compatibility package** is retained in
`$CEDAR_HOME/.cedar/reports/terminology-search-fallback-20261204/`. Its local build passes 1,356
terminology tests, including HTTP regression tests, and all 32 real escaped CHEBI label probes.
After local redeployment, `cedarcli test e2e` reports whole-stack PASS, including 2,893 REST checks
and 1,766 implemented search checks (the search suite retains its declared coverage gaps), with no
cleanup errors. The run records the dirty working trees; it is functional runtime evidence, not
a qualifying committed-source train gate.
`SqliteTerminologyService` accepts an isolated backslash-escaped double quote in label text across
legacy class search and integrated snapshot/index search, including pinned releases. URI/CURIE
queries and other backslashes retain their existing spelling; stored labels and identifiers are
unchanged. The normalization does not rewrite snapshot content or version identity.

For a single locally served source, a legacy `scope=classes,values` query first retains the existing
remote answer. Only a complete empty remote result (`totalCount=0`, empty collection, no next page
or capped count) allows a local classes-only fallback. Nonempty remote answers, empty pages of a
nonempty result, remote failures, values-only/all scopes, branch searches and multi-source searches
keep their existing behavior. This makes LC-MEDIA's source-declared terms selectable in Values
without replacing remote value results. Strict local-only mode remains strict.

The reusable `cedar_picker_matrix.py` now includes 60 paired searches: the earlier 54 plus LC-MEDIA
`audio`/`microscopic` and one real escaped CHEBI label in both Type and Values. The two LC-MEDIA
cases accept only their exact expected singleton addition after a complete empty BioPortal answer;
wrong, missing or extra results still flag a regression. The two expected upstream LC-MEDIA detail
404s are retained and accepted only alongside exact successful local identifiers, labels and class
types. Five harness regressions verify these rules.
The package adds a separate live gate for all 32 CHEBI labels in readable/escaped Type/integrated
queries (128 requests), all ten LC-MEDIA terms in Type/Values and membership, pagination and negative
controls. The existing compatibility and refreshed-source matrices remain required.

Deployment status: **deployed and verified on staging**, with the package and rollback jar retained
under `/srv/cedar/.cedar/terminology-search-fallback-20261204/`. The served runtime SHA-256 is
`8eb1e465c66b452b068b41ff06ad79a7b40355b5f389f33127bcc136321531f1`.
All five deployed source files and the rollback jar match their manifests; terminology health passes.
The privileged controller reports the terminology binary `current` with zero log errors. Its broader
build-age warnings are not a whole-estate build certification; this package is identified by its
checksum and recorded local build inputs. The native frontend ports were already down before this
deployment, while the staging HTTPS application passes the Safari checks below.
The refreshed catalog/index hashes are unchanged. Production was read only for comparison and was
not modified.

| Post-deployment check | Result |
| --- | --- |
| General comparison | 60 paired searches, 22 paired detail lookups and seven paired membership checks pass acceptance. Two LC-MEDIA detail additions are explicit: BioPortal returns 404 and staging resolves the correct source-declared class. The original raw report retains these differences; `picker-matrix-accepted.json` records their classification. |
| Refreshed-source comparison | 51 paired searches, 17 paired detail lookups and four KTAO branch-search/membership pairs pass; no unexplained search differences. |
| CHEBI quoting | All 128 readable/escaped Type/integrated query probes find their expected identifiers. |
| LC-MEDIA fallback | All ten terms are found in Type and Values and pass selected-term membership; paging has no gaps. No-match controls remain empty. Values-only `microscopic` retains the same 1,144 remote results and ordered first ten as production. |
| Runtime compatibility | All 31 existing requests/assertions pass, including synonyms, identifiers, pins, taxonomy and empty descendants. |
| Safari selection | The previously empty LC-MEDIA Values query `microscopic` now adds `http://id.loc.gov/vocabulary/mediaTypes/p` to the unsaved field constraints. Pasting the escaped CHEBI label finds/selects `CHEBI_224836` with its readable label and exact IRI in the unsaved schema. Both rendered results were inspected. |
| Browser cleanup | Verification draft discarded; the workspace returns to its original three artifacts. Nothing saved. |

The explicit values-only control caught an incorrect harness assumption: this legacy scope overrides
ontology filters and searches value collections. Its positive results were compared with production,
not changed to satisfy an empty-result assertion. This remains separate from the UI's mixed
`classes,values` request. Evidence and the acceptance rollup are in `final-verification.json` under
the search-fallback report directory. These checks cover the stated compatibility cases; they do not
certify every ontology. The catalog assessment below supersedes the three blank-label warnings;
future refresh/fallback policy and the held catalog differences remain separate work.

For staging promotion, merge only the approved manifest rows into a copy of staging's catalog, preserving staging's additional
history. Require every selected staging `latest` to match the manifest's `baselineVersions` before
merging; stop and reconcile any changed baseline. Use a new staging task directory and an explicit
manifest allowlist: the earlier five-source preparation script intentionally has a fixed allowlist
and must not be rerun unchanged for this batch. Copy the exact snapshot bytes, rebuild staging's corresponding index slice, verify checksums
and pins, and use the guarded staging-only swap/restart procedure above. Run the paired picker matrix
and targeted newly refreshed sources before considering production promotion.

### Catalog exceptions and blank labels: local assessment, 2026-12-04

The follow-up assessed all 135 exceptions against current BioPortal, and scanned 151,842 schema
artifacts in the November 16 production snapshot. Fifty of those sources occur in stored constraints;
ENVS_VARIABLES is an additional used source among the three blank-label warnings. These counts are
from that dated snapshot, not a complete inventory of artifacts created since then. Evidence is in
`$CEDAR_HOME/.cedar/reports/terminology-catalog-exceptions-20261204/`.

| Assessment | Sources | Interpretation |
| --- | ---: | --- |
| Verified searchable release; no missing identifiers among the first five upstream class samples | 84 | Bounded recall evidence only. Local-to-upstream probes can still expose additions or retired terms; this is not full equivalence. |
| Verified searchable release; at least one sampled upstream identifier missing locally | 10 | ATC, DCAT, FLOPO, GEO, IDO, NCRO, OMO, RO, RXNO, TRANS require content or identity work. |
| Searchable release cannot be established | 41 | 23 lack matching parsed/indexed submissions, 16 return HTTP 422, and two selected releases report processing errors. These are upstream/provenance exceptions, not 41 proven extraction defects. |

After retrying transient responses, class listings returned 200 for 100 sources and 404 for 35.
FAST-CHRONO, PCMO and ROCKNROLLTEST returned empty collections despite reported totals. Among the 41
unverifiable sources, BIBFRAME, ELD, MCCL and ROCKNROLLTEST appear in the snapshot's constraints;
retain their current local coverage until their source and search behavior can be verified.
`exception-classification.json` contains each source's probes and production-use count.

Of 366 distinct explicit class/branch constraint shapes, 349 resolve in the candidate catalog.
The other 17 shapes name 16 distinct source/IRI pairs; all 16 also return 404 from production's legacy
terminology server. They are existing stored-data/source-availability problems, not demonstrated
SQLite cutover regressions. Do not invent identifier aliases or repair the artifacts from numeric
suffixes. The missing identifiers span ATC, BERO, CLO, GSSO, HASCO, HL7, LOINC, ROCKNROLLTEST and SCDO.

**RO is a concrete production-switch blocker.** All nine observed RO constraint occurrences explicitly
name **Radiomics Ontology**. The baseline catalog's RO is **OBO Relations Ontology**, a different ontology.
The BioPortal submission 6 candidate has 458 classes; all 58 baseline identifiers return 404 from
BioPortal RO, while five candidate probes resolve on production. TRANS has the analogous collision:
local **Pathogen Transmission Ontology** versus BioPortal **Nurse Transitional**. All 35 old identifiers
return 404 there; no TRANS constraints were found in the dated snapshot. Matching an acronym does not
establish source identity. Both candidates remain held because changing `latest` alone would retain
the old provider's canonical IRI/namespace. Resolve source identity and preserve historical pins before
promotion; do not turn a content-loss review into an implicit ontology rename.

The isolated local catalog `cedar-term/catalog-exceptions-work.sqlite` retains the baseline's history
and latest tags for every held source. The refresh tool now restores a held source's display/identity
metadata as well: an explicit-submission ingest can change its name even without moving `latest`.
Packaging rejects held-source metadata changes. A regression test covers a same-acronym name/IRI
collision and retention of the rejected snapshot for review.

Eight candidates passed the content and packaged-service gates:

| Source | Submission | Classes | Change |
| --- | ---: | ---: | --- |
| ENVS_VARIABLES | 2 | 12 | Namespace concept fallback label `variables` |
| NEIC-ONTO | 5 | 22 | Namespace concept fallback label `https://neic.no/neic-ahm2023-onto` |
| IDEM | 2 | 38 | Namespace concept fallback label `idem` |
| OMO | 1 | 33 | Restores the missing upstream class sample |
| GEO | 3 | 328 | Restores the five missing upstream class samples |
| RXNO | 41 | 1,074 | Restores the two missing upstream class samples |
| NCRO | 12 | 11,882 | Restores the five missing upstream class samples |
| ATC | 27 | 7,132 | Restores `ATC/L04AL01` (efgartigimod alfa) |

The namespace-label fix follows BioPortal's
[last_iri_fragment implementation](https://github.com/ncbo/ontologies_linked_data/blob/master/lib/ontologies_linked_data/utils/triples.rb):
split on `#` if present, otherwise `/`, ignoring trailing empty parts. It preserves the identifier and
creates new immutable snapshot hashes. All three exact labels match production. Definitions and
hierarchy are unchanged after comparing by IRI rather than internal SQLite row IDs. ENVS_VARIABLES
also incorporates the already-corrected synonym extractor: one source-declared chemical synonym
containing commas replaces five incorrect fragments; the retained raw source verifies this change.

The runtime passes **1,357 tests**; the refresh tooling passes **22 tests**. The eight-source isolated
index passes 40 IRI/label pairs, with the three repaired namespace labels additionally checked through
snapshot lookup, membership, snapshot search and indexed search. All 349 previously resolving stored
constraint shapes still resolve. Every sampled upstream identifier for the eight refreshed sources is
present. The bundle preserves historical snapshot bytes and non-latest tags and excludes all five
held sources. Evidence: `local-verification.json`, `blank-label-verification.json`,
`bundle/bundle-manifest.json`, and the service-check logs.

DCAT remains held for 44 removals, six lost definitions and substantial hierarchy loss; IDO for 271
removals, one lost definition and hierarchy loss; FLOPO for 5,972 removals. RO and TRANS remain held for
the identity collisions described above. No staging or production mutation was performed for this
assessment. The eight-source bundle is a local candidate, not deployment acceptance: staging must
still merge the approved rows, rebuild the index slice, verify historical pins and rerun paired picker
searches before any production switch.

### Eight-source staging promotion and reviewed identity repair, 2026-12-04–05

The eight-source bundle above is deployed on staging through
`/srv/cedar/.cedar/terminology-eight-sync-20261204/deploy.sh`. That data promotion used runtime
`8eb1e465c66b452b068b41ff06ad79a7b40355b5f389f33127bcc136321531f1`; the identity deployment below
supersedes it. The deployed catalog/index and
snapshot checksums, rollback files and health checks passed. All 1,259 unselected indexed sources
remain unchanged: exact row digests cover 15,296,203 term rows and 45,385,729 name rows. All eight
original snapshot pins still pass packaged-service search and live membership checks.

Post-deployment comparisons comprise 60 general and 51 targeted paired searches, 39 paired detail
lookups, 24 paired membership checks and eight staging-only historical pins. The general matrix has
no acceptance flags. Every targeted staging selection, membership and pin passes. One targeted
search flag is explicitly retained and classified: for GEO's `contiguous land mass`
(`GEO_000000335`), BioPortal presents an `rdfs:comment` as a definition. The comment matches the
retained source text exactly; both the pre-refresh and refreshed local snapshots contain no
definition for that class. This is a pre-existing annotation-policy difference, not information lost
by the refresh. Do not manufacture a definition or change the gate merely to equalize servers.
Ranking, counts and additional source-backed terms remain diagnostic differences.

Safari's legacy Type picker finds and selects `ATC/L04AL01` (efgartigimod alfa), and the Values picker
shows the previously blank ENVS_VARIABLES namespace as `variables` with its exact trailing-slash IRI.
Both selections were verified in the unsaved schema. The namespace row and details were visually
inspected; the verification draft was discarded and the workspace returned to its original three
artifacts. Nothing was saved.

Evidence is in `$CEDAR_HOME/.cedar/reports/terminology-eight-sync-20261204/`, including
`picker-matrix-after.json`, `targeted-after.json`, `geo-definition-review.json` and
`staging-evidence/deployed-verification.json`. Production was only read for comparisons.

The reviewed RO/TRANS repair is deployed on staging on **2026-12-05**. Its local candidate remains
`cedar-term/catalog-source-identity-work.sqlite`; staging was promoted from its own catalog baseline,
preserving its distinct historical/provenance rows. Staging’s RO latest is Radiomics (458 classes),
and TRANS latest is Nurse Transitional (45 classes).
The OBO Relations and Pathogen Transmission snapshots remain held and addressable by their original
hashes and tags. All eight historical versions were reviewed individually using provider provenance,
snapshot namespaces and retained source evidence; existing BioPortal versions were already among
that history, so it would be wrong to label every historical version as OBO/OLS.

`snapshot_identity(acronym,version_id,name,iri,raw_namespace)` retains reviewed identity per version.
Versioned search, ontology-name matching, resource descriptions and membership checks use the
resolved version's identity. Catalogs without this additive table remain readable without migration;
ordinary unreviewed versions retain the current-source fallback. `promoteReviewedIdentity` requires
an unchanged latest version and complete historical coverage, rejects conflicting recorded identity,
and atomically records identities, current metadata and latest while preserving snapshots and pins.
An ordinary cross-provider ingest cannot automatically promote a different canonical ontology IRI;
an explicit candidate ingest also cannot rename the currently served source.

The local repair workflow has no CLI front end. Compile the two bridges against the verified packaged
terminology runtime, then run:

```bash
java -cp "<gate-classes>:<terminology-jar>" RepairSourceIdentity \
  <review-plan.json> <new-candidate.sqlite>
java -cp "<gate-classes>:<terminology-jar>" RepairSourceIdentity \
  <review-plan.json> <new-candidate.sqlite> --apply
java -cp "<gate-classes>:<terminology-jar>" org.metadatacenter.terms.SourceIdentityGate \
  <new-candidate.sqlite> <review-plan.json>
python3 ops/terminology/cedar_identity_retention.py \
  <baseline.sqlite> <new-candidate.sqlite> <review-plan.json>
```

Sources are `ops/terminology/RepairSourceIdentity.java` and `SourceIdentityGate.java`. The dry run
checks the baseline, every snapshot's bytes/provider/namespace and retained evidence. Apply creates
a new catalog beside the baseline and refuses `catalog.sqlite` or an existing candidate. An altered
snapshot review was verified to fail before creating a candidate. It never rewrites snapshot files.
Before any deployment, retain the historical-row/file checks and build the candidate's index slice;
the eight-source staging script is **not** an identity-table promotion procedure.
The independent `cedar_identity_retention.py` gate compares every catalog table and permits only
the reviewed source metadata, latest tags and per-version identities. It retains existing identities,
all historical snapshot/provenance rows, non-latest tags and unrelated sources; regression tests
reject collateral changes and incomplete reviews. Run it against the deployment’s own baseline,
not a local catalog substituted for that baseline.

The final runtime suite passes **1,363 tests**. The real RO/TRANS candidate passes search, descriptions
and membership for all eight historical identities, plus ten indexed IRI/label pairs for its current
sources. Snapshot files, historical catalog rows and non-latest tags remain unchanged. Local
terminology was redeployed, and authenticated HTTP checks verify pinned search, membership and
rejection of a wrong canonical identity against the unchanged local catalog. Full-stack smoke was
attempted but refused by the CLI's prerequisite gate because other local services/dependencies
predate the current source versions; this is not a whole-stack smoke pass. Evidence and the exact
review plan are in `$CEDAR_HOME/.cedar/reports/terminology-source-identity-20261204/`.


### RO/TRANS staging verification, 2026-12-05

Staging uses the reviewed identity-aware runtime, catalog and index deployed through
`/srv/cedar/.cedar/terminology-identity-20261205/deploy.sh`. Its application SHA-256 is
`5d53b37e872a93be518eab8f518666121a4a5855d904666d9fd92f51d1400994`. The five runtime source files
from terminology commit `48dae81e` were compiled against staging's existing 3.0.1 runtime:
21 compiled classes were replaced, while all 50,595 other jar entries remained byte-identical. This retains
staging's dependency baseline; the full current-source suite above and the exact deployment-jar
checks are distinct evidence. `runtime-manifest.json` records source, class and artifact hashes.

The deployment package passed real packaged-service checks for all eight reviewed historical
identities and ten current indexed IRI/label pairs. Its catalog was derived from staging's own
baseline: all 5,579 snapshot rows, 5,861 ingest-event rows and unrelated catalog records were
preserved. The independent retention gate permits only the reviewed identity/current-source/latest
changes. All 1,265 unrelated indexed sources remain unchanged, including exact digests over
15,316,631 term rows and 45,427,333 name rows. Post-deployment verification checked 31 candidate
files, source/runtime bytes, rollback runtime/data and service health.

Live acceptance covers **90 paired searches, 32 paired class lookups, 17 paired membership checks,
and all eight historical identities**. The historical checks include 32 positive assertions and
48 negative assertions: wrong canonical identities and missing pins cannot resolve as current.
Legacy integrated search explicitly rejects an unavailable pin with HTTP 422 and
`pinnedVersionUnavailable`; it does not silently substitute latest. Historical file paths are taken
from the catalog, since older snapshot filenames need not equal their content version IDs.
The 60-case general matrix has no review flags. All ten current RO/TRANS selection/membership
probes and all historical assertions pass. Before deployment, `GLCM_JointAverage` in RO and `ACAS`
in TRANS returned zero Type results while Values returned one; both now return their exact target
first through both picker search modes.

**Six targeted comparison flags remain, covering three TRANS terms:** ACAS, Community_Nurses and
Family, each queried by label and IRI. BioPortal returns source `rdfs:comment` text as a definition;
the retained OWL source matches that text exactly. Both held Nurse Transitional snapshots have
no definition rows for these terms. This is the same annotation-policy difference observed for GEO,
not text removed by the identity promotion. Values search can show the BioPortal comment while
local class details omit it. The flags remain in `targeted-after.json`; the targeted script exits
nonzero for them. `trans-definition-review.json` records the source and historical-snapshot evidence.
Deciding whether/how to expose comments remains a cutover follow-up, not a claim of full definition
parity or permission to treat every annotation as a definition.

Safari's legacy picker selected `RO/60VM` (GLCM_JointAverage) as a Type and
`transitional.owl#ACAS` as a TRANS Value. Their exact IRIs were verified in the unsaved schema.
The selected TRANS row/details were visually inspected; the verification draft was discarded and
the original three workspace artifacts remained. Nothing was saved. Production was only read for
comparisons and remains unchanged.

Evidence is retained under `$CEDAR_HOME/.cedar/reports/terminology-identity-staging-20261205/`:
`final-verification.json`, the two matrices, `deployed-verification.json`, catalog/index/runtime
retention reports, source-comment review, and Safari selection/draft/cleanup evidence. These checks
do not replace the outstanding whole-stack smoke gate described above.

### Held releases and provider exceptions: local review, 2026-12-05

**BioPortal is not canonical.** It is evidence of legacy CEDAR behavior and one distribution
channel among several. A difference alone is not a defect. Diagnose against retained source bytes,
publisher identity/version, extraction rules and actual CEDAR lookup/selection/membership behavior.
Do not downgrade richer, correct content, reproduce inconsistent provider counts, invent aliases,
or discard historical identifiers merely to match BioPortal. Compatibility tests identify differences
for classification; they do not make BioPortal's answer the acceptance criterion.

This review changes only local candidates and tooling. Staging remains at the verified RO/TRANS
deployment above; production remains unchanged. Evidence is under
`$CEDAR_HOME/.cedar/reports/terminology-held-review-20261205/`.

| Source | Decision | Source evidence |
| --- | --- | --- |
| DCAT | Retain current DCAT 3; reject the proposed downgrade | Current source declares DCAT 3. BioPortal submission 2 is the 2014 vocabulary: 15 candidate classes versus 53 retained, 44 removals (including five DCAT classes), six lost definitions and hierarchy loss. Its seven explicitly declared RDF classes plus referenced classes explain the candidate. |
| IDO | Retain current official OBO release | A fresh GET of `https://purl.obolibrary.org/obo/ido.owl` redirects to the publisher's 2017-11-03 release and exactly matches retained raw SHA `de5d35114bb65b7475551388e8a7899d202c4d69672bd9e39466605119fafb50`. The BioPortal candidate removes 271 identifiers, 243 IDO-owned, and carries an IDO-COVID-19 scope comment despite the IDO ontology IRI. Do not substitute this ambiguous candidate. |
| FLOPO | Verified local candidate; deployment still pending | The 2026-11-24 source preserves all 24,693 old FLOPO-owned identifiers and adds 3,809. All 5,972 removals are imported identifiers absent from the new source, not dropped by extraction. Historical snapshots remain available. |
| BIBFRAME | Retain current; isolate publisher update for further review | The Library of Congress 3.0.1 source removes `InstanceTitle` and `WorkTitle`, and contains the misspelled range `MediumComponentQualifer` beside declared `MediumComponentQualifier`. No silent alias or source correction was made. All 13 distinct BIBFRAME target IRIs in the dated production inventory survive. |

Full available class-page enumerations match the DCAT/IDO/FLOPO candidate identifier sets exactly.
BioPortal nevertheless reports 362 IDO classes while returning 361, and 33,436 FLOPO classes while
returning 33,434; both returned sets agree with their source declarations. These discrepancies remain
recorded as provider-count limitations, not missing local classes or proof of complete equivalence.

The FLOPO candidate is `cedar-term/catalog-held-review-work.sqlite`, derived from
`catalog-source-identity-work.sqlite`. Only FLOPO's latest tag changes; all other catalog rows,
including the eight RO/TRANS identities, are retained. The active local `catalog.sqlite` is unchanged.
New FLOPO version `468a58de0cdb888b7fda2b301b6f6f6141ccbc3322c874d211819631222e7ff6` has 33,434
concepts, 64,309 stored edge pairs, five browse roots, 41,943 label rows and 31,249 definition rows.
The catalog's extraction edge counter is 64,435; do not confuse that with distinct stored pairs.
Every non-obsolete FLOPO-owned concept is reachable from a browse root. The only two non-obsolete
unreachable classes are unlabeled NCBITaxon references with only `owl:Thing` as source parent;
the existing foreign dead-end root policy excludes them from browse roots but retains their IDs.
The old snapshot has 47,686 stored edge pairs and 23 roots; root-count equality is not the goal.

`FLOPO-content-review.json` binds exact baseline/candidate hashes and retained evidence. The bundle
under `bundle/` includes FLOPO only and excludes DCAT/IDO. The isolated index passes five IRI/label
pairs; a removed imported identifier still resolves through the old FLOPO pin. All eight RO/TRANS
historical identity checks pass. All 349 previously resolving explicit production constraint shapes
still pass target membership and IRI search; the 17 pre-existing unresolved shapes remain separate.
These are target-lookup checks, not exhaustive branch-depth or whole-stack UI acceptance.

Packaging now recomputes content retention from the hash-verified snapshots rather than trusting a
recorded `validated` status or old counts. Losses need an explicit review bound to both the baseline
and candidate, with intact evidence hashes. Regression tests reject stale definition/removal counts,
wrong baseline reviews and changed evidence. All 25 refresh-tool tests pass (commit `4006d63a`).
No runtime source changed in this review; the earlier 1,363-test runtime result is historical evidence,
not a newly executed suite. The outstanding full-stack smoke prerequisite is unchanged.

All 41 provider-status exceptions were rechecked. Their retained SQLite snapshots pass integrity
and class-count checks and have no blank labels. This establishes storage health, not semantic
completeness. Thirty-five class-list endpoints return 404; ELD, HOOM, MCCL, FAST-CHRONO, PCMO and
ROCKNROLLTEST return 200, but the latter three still return empty samples despite nonzero totals.
ELD and MCCL larger pagination attempts fail with HTTP 500, so their inventories are incomplete.
Only four of these sources occur in the November 16 production snapshot: BIBFRAME (98 constraint
occurrences), ELD (3), MCCL (3), ROCKNROLLTEST (6). Preserve their current coverage. ROCKNROLLTEST's
requested `GeologicProperty` is absent from its retained incomplete test vocabulary and already
fails on legacy production; repairing that requires source/artifact-owner evidence, not a guessed IRI.

The separately ingested publisher BIBFRAME snapshot is held in
`cedar-term/catalog-publisher-review-work.sqlite`; latest still points to the retained BIBFRAME.
Its new version is `4bbfa94aec173f1afccd31aae35e342bd504f3d8904148abb99899a30c8029fe`, with
227 signature classes (224 declarations, two referenced FOAF classes and the misspelled range),
136 edges and no lost definitions or blank labels. The source header says 3.0.1 although this direct
URL ingest records no declared version; the review retains the header evidence without rewriting
immutable first-observed metadata. Neither publisher candidate nor local catalog replaces staging's
catalog wholesale. Any future promotion must derive from that deployment's own baseline, preserve
its history/identities, rebuild the affected index slice and rerun live picker checks.

### Release 3.0.2 Staging Acceptance, 2026-12-08

The release redeploy on 2026-12-08 replaced only staging's terminology jar, with
`cedar-terminology-server-application-3.0.2.jar` (SHA-256
`e6ad5e7717843da6b8698e98f36107d3490668d793f7875aebeb3eaccf785162`). Its catalog
(`11b148d2…`) and index (`8c96af58…`) are byte-identical to the verified candidate of the RO/TRANS
identity deployment above. The service runs with `localOnly=false` and 1,213 local ontologies, and
other sources route to BioPortal. Staging therefore rehearses exactly the release runtime with the
reviewed SQLite data. RO still resolves as Radiomics, TRANS as Nurse Transitional, and DCAT, IDO and
BIBFRAME keep their reviewed latest releases. FLOPO is still the old release.

The 3.0.2 server refuses the withdrawn `parameterObject` integrated-search body with HTTP 400, on
staging and on production. The CEE bundle both deployments serve sends the flat body, as does every
caller on `origin/develop`. Only stale local checkouts still contain the old shape.

Three read-only checks compare staging with production. `cedar_picker_matrix.py` passes all 60
paired searches and all seven membership checks. All 24 of its class lookups resolve on staging.
Production fails three: the two documented LC-MEDIA additions, and CHEBI_224836, which BioPortal
answers 404 while it reprocesses a CHEBI resubmission. `cedar_picker_compatibility.py` passes all
31 requests. `cedar_constraint_gate.py` resolved 7,164 distinct targets of the 16 November
production snapshot on both servers: 4,789 pass on both, 35 resolve only on staging and 2,328 fail on both. The last
group is mostly ad hoc `cedar.metadatacenter/terms/…` classes and caDSR value sets BioPortal no
longer serves. The 12 regressions are eight imported classes, DINTO's `owl:Thing` and three COGAT
identifiers, tracked as the import-only targets and COGAT relative-IRI items in [TERMINOLOGY-ROADMAP.md](TERMINOLOGY-ROADMAP.md). The gate covers every class, branch,
ontology and CEDARVS/NLMVS value set, plus a fixed sample of 1,500 of the 12,165 caDSR value sets.

In the browser, the legacy Values picker found UBERON `heart` with an UBERON filter, showed its
details and tree, and wrote `http://purl.obolibrary.org/obo/UBERON_0000948` with source UBERON into
the unsaved schema. The draft was discarded and the workspace kept its three artifacts. The same
picker's default search, which names no source, failed for `UBERON:0000948` with HTTP 500 on staging
and production alike. BioPortal omits `matchType` from two of its 67 hits, and the search result
conversion dereferenced it. The fix is committed locally on `develop` and on a branch from
`release-3.0.2`, where the full terminology suite passes 1,367 tests; it is not deployed. The
picker matrix now includes this unscoped CURIE search.

Evidence is in `$CEDAR_HOME/.cedar/reports/terminology-staging-303-20261208/`: `picker-matrix.json`,
`picker-compatibility.json`, `production-usage-matrix.jsonl` and `constraint-gate.jsonl`. Run the gate
again with:

```bash
python3 ops/terminology/cedar_constraint_gate.py \
  --matrix <production-usage-matrix.jsonl> --output <new-report.jsonl> --value-set-sample 1500
```

It refuses an existing output file, so earlier evidence is never replaced.

The same evening the shared profile's two local lists lost CCONT, CHEAR, COGAT, DINTO, HHEARP and
NDDO, so staging serves those six from BioPortal. The jar, catalog and index are unchanged. The
guarded package, with its rollback, is in
`/srv/cedar/.cedar/terminology-defer-six-20261208/`. The terminology service restarted at 21:21 with
1,207 local ontologies. Rerun against production, all 12 regressions pass and nothing in the six
sources fails that passed before. The picker matrix passes its 60 earlier searches. The two rows it
flags are its new unscoped CURIE search, which still answers HTTP 500 on both servers until the
`matchType` fix is deployed. All 31 compatibility requests pass.

The full rerun found one regression the first run had hidden. A template named "Test" roots an OBI
branch at `owl:Thing`, which production answers with all of OBI and staging refuses. In the first run
production's search answered 503, so the row read as failing on both servers. The gate now reports a
row as `unavailable` when one server failed with a server error or no response and the other
answered, and counts it for review. Reclassified, the rerun's only other `unavailable` rows are five
GSSO, ELD and ITO lookups that production cannot answer because BioPortal returns 502, and that
staging serves locally. Evidence: `constraint-gate-after-deferral.jsonl`,
`constraint-gate-six-after-deferral.jsonl`, `picker-matrix-after-deferral.json` and
`picker-compatibility-after-deferral.json`.

### Release 3.0.4 Staging Acceptance, 2026-12-09

The release redeploy replaced staging's terminology jar with
`cedar-terminology-server-application-3.0.4.jar` (SHA-256 prefix `70c46aada0ba6ff9`). The catalog
(`245676e8…`) and index are those of the property-concept repair described next. The release's
shared profile serves CCONT, CHEAR, COGAT, DINTO, HHEARP and NDDO from BioPortal, so the service
runs with 1,207 local search ontologies, 1,206 browse ontologies and `localOnly=false`.

`cedar_constraint_gate.py` resolved all 7,164 distinct targets of the 16 November production
snapshot on staging and production. 4,801 pass on both, 30 resolve only on staging and 2,327 fail on
both. The 12 regressions of the six deferred sources now pass. One regression remains: the OBI branch
rooted at `owl:Thing` in the template named "Test", which production answers with all of OBI and
staging refuses. Five rows are `unavailable` because production's BioPortal answered HTTP 502 to a
GSSO, ELD or ITO search that staging serves locally.

The picker matrix agrees on all 24 class lookups. Staging resolves three that production answers 404:
the two documented LC-MEDIA additions and CHEBI_224836. The unscoped `UBERON:0000948` searches, which
failed with HTTP 500 on both servers before, now answer on staging with 138,655 hits. They are
flagged only because production, on an earlier release, still fails them. `cedar_picker_compatibility.py`
passes all 31 requests. Evidence is in `$CEDAR_HOME/.cedar/reports/terminology-staging-304-20261209/`.

### Production Switch, 2026-12-09

Production (`cedr-prd-app-07`) has served the SQLite store since 2026-12-09, on release 3.0.4,
whose jar has the same contents as staging's. The store sits on its own 250 GB volume at
`/srv/sqlite/cedar-term`, and `/srv/cedar/cedar-term` links to it. `/srv/cedar/set-env-internal.sh`
names the catalog and index through that link, and the shared profile's lists select 1,207 search
and 1,206 browse ontologies. The store holds the same catalog (`245676e8…`), index and snapshots
as staging. Production already held a copy from 2026-10-28, so the switch added only the 206
snapshots it lacked, 2.2 GB, with the catalog and index, copied directly from staging and checked
against staging's checksums for all 5,607 files the catalog records.

The guarded package is in `/srv/sqlite/cedar-term/.switch-20261209/`. `prepare.sh` reads only, and
recorded the profile, catalog and index it found. `deploy.sh` runs as `cedar`, checks that nothing
changed since, moves the files into place within the volume, appends the two path lines to the
profile, restarts terminology and confirms the store from the startup log and a search. The previous
catalog and index are kept as `catalog-switch-before.sqlite` and `search-index-switch-before.sqlite`.
`rollback.sh` restores the saved profile and restarts terminology on BioPortal, and the store files
stay in place unread.

A baseline taken just before the switch compared production, still on BioPortal, with staging:
4,801 targets passed on both, 30 resolved only on staging, 2,327 failed on both, five could not be
compared because production's BioPortal answered HTTP 502, and one regressed, the accepted OBI
branch rooted at `owl:Thing`. After the switch, production and staging answer all 7,164 targets
identically: 4,836 pass on both, 2,328 fail on both, and the picker matrix needs no review. The only
target production answered before and fails now is that OBI branch. Before the switch, a rebuilt
local stack with the store enabled passed `cedarcli test e2e` (digest `1804ff2d0049dfd7`). Evidence is
in `$CEDAR_HOME/.cedar/reports/terminology-prod-switch-20261209/`.

### Property Concept Repair on Staging, 2026-12-09

Staging runs `cedar-terminology-server-application-3.0.3.jar`. On 2026-12-09 its catalog and index
were replaced with versions in which 27 SKOS and relation-extracted vocabularies no longer serve the
properties their sources declare as concepts. Reconciliation issue 15 in the versioning roadmap
describes the defect. The candidate was built on the workstation from a checksum-verified copy of
staging's own catalog (`11b148d2…`) and staging's own copies of the 27 served snapshots, so HRAVS kept
staging's newer submission 215. `PropertyConceptRepairJob` removed 1,082 concepts. The new catalog
differs from the old by 27 snapshot rows, 27 `reextract` events and 27 moved `latest` tags.

On staging, `prepare.sh` installed the 27 new snapshot files beside the served ones and rebuilt the
index for those acronyms alone, with the job's classes and the 3.0.3 jar on the classpath. Its gate
confirmed that the index changed for none of the other 1,240 sources and holds none of the removed
identifiers. The live catalog is now `245676e8…`. The terminology service restarted at 12:59 and its
health checks pass. The replaced files are kept as `catalog-property-concepts-before.sqlite` and
`search-index-property-concepts-before.sqlite`, and `rollback.sh` restores them. The package is in
`/srv/cedar/.cedar/terminology-property-concepts-20261209/`.

Its deploy script calls `cedarcli native stop` and `start`, and run through `sudo su - cedar -c` it
twice failed with `OSError: [Errno 25] Inappropriate ioctl for device` before stopping anything. That
command runs without a controlling terminal while standard input is still the terminal, and the CLI's
process runner asked the terminal for its foreground process group. The script rolled back both
times and staging was unchanged. Redirecting standard input from `/dev/null` avoids the fault. A `cedar-cli`
change, not yet released, makes the process runner treat such a terminal as non-interactive.

Against production, HRAVS returns the same 111 roots with the same labels. 110 of its 111 value sets
return the same members. "Sequencing reagent kit" lacks one member on staging because BioPortal
holds a newer submission. `cedar_constraint_gate.py` resolved the 421 production lookups that use the
27 sources: 277 pass on both servers, 144 fail on both, and none is a regression. The picker matrix
agrees on all 24 class lookups. Its only failures are the two unscoped `UBERON:0000948` searches,
which answer HTTP 500 on both servers until the `matchType` fix is deployed. Evidence is in
`$CEDAR_HOME/.cedar/reports/terminology-hravs-20261209/`: `hravs-compare.json`,
`constraint-gate-affected-after.jsonl`, `picker-matrix-after.json` and the repair reports.

## Snapshot Branch Search Limits

An empty or omitted `query` with explicitly named sources browses their snapshots. This applies
to class and branch requests even when the index contains the same current release, so indexed,
fallback and pinned requests use the same bounded browsing and offset pagination. A source outside
the serving allowlist contributes no terms. Empty corpus-wide searches remain rejected.

Pinned sources and named sources whose current release is absent from the index use snapshot
search. For `POST /search` with `types: ["branch"]`, the snapshot applies the matching and
has-children conditions before retaining up to 1,000 branches per source. Matching leaves do not
consume the branch window. One additional branch is read to establish whether truncation occurred;
`countCapped` stays false when all matching branches fit, including exactly 1,000. The response's
`totalCount` counts the retained branches across sources, and `countCapped: true` means at least one
source has more. Offset pagination walks that retained window without gaps or duplicate branches.

## Checking Ontology Filter Completeness

An ontology-discovery check on staging 3.0.0 and local development on 2026-12-03 put DOID twelfth
for `disease ontology`, but first for `human disease`. Default relevance gives a strong tier only
to matching acronyms and names beginning with the query. `Human Disease Ontology` contains the
first query without beginning with it, so DOID falls into the term-count tier: LOINC (11), VRD (4),
then MI, NCIT and SCDO (1 each) precede the zero-count names sorted by acronym. The discovery order
would benefit from a whole-word name-match tier ahead of term-only matches, with shorter name
matches first. Preserve `ontologyOrder: "matches"` for the filter's separate count-based purpose.
No ontology-ranking behavior was changed by this investigation.

Value-set discovery uses `VersionAwareSearchService.valueSetHits` and snapshot `searchByLabel`,
not the cross-snapshot FTS index. On staging 3.0.0, `Study Type` found no value sets while
`Study_Type` found CEDARVS's set. Current development's multi-word snapshot matching finds both
`Study_Type` and `Study_File_Type` for `Study Type`, because each query word is a substring of the
same name. `_` is still absent from `SnapshotStore.WORD_SEPARATORS`: it is escaped literally in
LIKE, and is not a whole-word ranking boundary. Treating underscores as word breaks would make
word ranking consistent with their use in these machine-style labels; preserve the stored labels
and IRIs. The observed missing-result case needs the current snapshot-search code deployed, not
an index rebuild or data rename.

The **Ontologies** filter makes a separate `POST /search` request with
`types: ["ontology"]`, `ontologyOrder: "matches"` and a `limit` of 200.
The picker loads subsequent pages, by `offset`, until a short page ends the list. A query can
match more than 1,000 ontologies; the filter must retain every page.

`SearchIndexStore.vocabularyFacet` counts distinct matching term IDs before joining
them to their ontologies. It applies no term or ontology limit. Synonyms do not
inflate an ontology's count, and matching uses the same token prefixes, residual
short tokens and diacritic folding as term search. The service merges term-bearing
ontologies with ontology-name matches, sorts the complete list, and then pages it.
Ontology `totalCount` is exact and `countCapped` is false, including above 1,000.
The separate bounds on term-result counts still apply.

A missing ontology should be checked against this request, not just the main term
results. The older implementation sampled 10,000 matched terms before grouping and
could discard entire ontologies according to index order. For `organ`, it omitted
UBERON despite returning `UBERON_0000062` in the main results. Searching **Uber
Anatomy Ontology** before applying the filter reaches UBERON on an older deployment;
it is unnecessary with complete ontology discovery.

Local verification on 2026-11-03 returned:

| Query | Ontologies (including name matches) | Pages of at most 200 | UBERON matching terms |
| --- | ---: | ---: | ---: |
| `organ` | 735 | 4 | 719 |
| `pro` | 1,025 | 6 | 2,843 |

Both walks returned every reported ontology exactly once with stable totals and
`countCapped: false`. In the local Designer, searching `organ`, opening **Ontologies**,
selecting UBERON and opening its `organ` branch reached `UBERON_0000062` directly.
Regression suites cover more than 10,000 earlier matching terms, more than 1,000
ontologies, synonym deduplication, re-ingestion and selection past the fifth page.

Warm local API pages took 274–345 ms for `organ` and 1.37–1.45 s for `pro`; the first
`pro` page took 10.3 s. These are diagnostic observations, not a controlled benchmark.
A broad prefix still scans many matching names, and disk-cache state matters. Measure
with an idle stack and distinguish first-use from warm timings before tuning.

## When a Lookup Is Slow

Check the query, selected source and active store before tuning the server. `POST /search` uses
prefix matches. Short tokens can match millions of names: `"d"*` matched seven million, while
`"mannitol"*` matched 2,398. Punctuation can split chemical or strain names into broad tokens.
The query planner holds short tokens back when a longer token can narrow the search, so
`D-mannitol` costs about as much as `mannitol`; broad queries without a useful narrow token remain
expensive.

A token held back is checked against the names the rest of the query matches, by the same folding
the index applies, so `e` reaches `échoendoscopie`. Two rules decide what is held back. A token of
one or two characters waits whenever some token has at least eight. A single letter also waits
beside a shorter word, while the rest of the query matches at most 50,000 names in the scope asked
for. One count against the index decides that, and the server remembers the answer for each
expression. A possessive is the common case, because the index splits on the apostrophe.
`Crohn's disease` asks for `crohn`, `s` and `disease`. Past 50,000 names the query is put to the
index whole, since reading every candidate name then costs more than the index pays to intersect
the letter. `t cell` across the corpus is such a query, and so is any single letter beside a common
word.

Measured on 2026-11-10 against the served index, one statement at a time, each form on a
connection of its own. The typed queries are short ones of the kind an author types, such as
`crohn's disease`, `vitamin d` and `t cell`:

| Queries | Scope | Whole form, median and maximum | With the rule, median and maximum |
| --- | --- | ---: | ---: |
| 60 sampled labels the rule changes | One ontology | 1,029 ms, 5,847 ms | 32 ms, 637 ms |
| The same labels | Corpus | 1,048 ms, 6,262 ms | 70 ms, 787 ms |
| 24 typed queries | One ontology | 824 ms, 2,461 ms | 47 ms, 369 ms |
| The same queries | Corpus | 1,017 ms, 2,715 ms | 559 ms, 2,829 ms |

The rule held the letter back for all of the scoped queries and for 10 of the 24 corpus-wide ones.
The other 14 ran as before and paid for the count once, up to 400 ms. Three queries
became slower with the letter held back, by 45 to 93 ms: `vitamin k` and `x ray` across the corpus,
and one strain name. Over 453 queries drawn from six ontologies, every plan returned the page, the
counts and the vocabulary list of the whole form. Of 300 labels sampled evenly, the rule changes
five.

A `POST /search` runs several such statements. Through the server, three requests each, before and
after the rule:

| Query | Within DOID, before | Within DOID, after | Corpus, before | Corpus, after |
| --- | ---: | ---: | ---: | ---: |
| `Crohn's disease` | 6.5–7.4 s | 0.12–0.38 s | 7.9–8.4 s | 0.30–0.47 s |
| `Gaucher's disease` | 6.2–6.5 s | 0.13–0.14 s | 7.8–8.2 s | 0.25–0.33 s |
| `Wilson's disease` | 5.7–6.7 s | 0.10–0.11 s | 14.8–24.1 s | 0.22–0.27 s |
| `vitamin d` | 6.6–8.5 s | 0.12–0.13 s | 9.6–13.0 s | 1.5–2.2 s |
| `e coli` | 2.4–2.7 s | 0.10–0.11 s | 3.6–4.2 s | 3.7–3.9 s |
| `t cell` | 4.8–5.3 s | 0.52–0.61 s | 6.8–11.0 s | 6.9–8.5 s |
| `Crohn disease` | 0.14–0.24 s | 0.12–0.13 s | 0.31–0.49 s | 0.25–0.29 s |

`e coli` and `t cell` across the corpus are put whole, so they are unchanged. `Crohn disease` has
no short token and is here for comparison.

Corpus-wide label ranking groups all matching names before selecting the best 25 labels. A small
page therefore does not make a query matching 1.7 million names cheap. Selecting one source limits
the search to that ontology and commonly reduces latency to tens of milliseconds. The picker
requires at least three characters for an unscoped search; scoped searches permit shorter codes.

Check the match count:

```bash
sqlite3 $CEDAR_HOME/cedar-term/search-index.sqlite \
  "SELECT COUNT(*) FROM name_fts WHERE name_fts MATCH '\"ce\"*';"
```

A count in the millions identifies a broad query; it does not by itself rule out server pressure.
For Docker memory checks, see [VM sizing](DOCKER-RUNBOOK.md#sizing-dockers-virtual-machine).

Retain these August 2026 experiments when evaluating another optimization:

| Experiment | Measurement and limitation |
| --- | --- |
| Select tokens by FTS5 vocabulary counts | Across 300 labels from six ontologies, tested thresholds matched the shipped rule at best and made 29–39 queries over 50% slower. Doclist size alone did not predict intersection cost. |
| Bound rows before grouping | The earlier slower verdict is invalid: one comparison used incorrectly bound parameters. Remeasure before drawing a conclusion. |
| Use FTS5 relevance ordering | 2–3 times faster, but led `disease` with `disease-disease association` and `acid` with `acidipropionibacterium`. |
| Memory-mapped reads and a larger page cache | On 2026-11-10, over 16 statements on connections of their own against a warm file, `mmap_size` of 16 GB took 4% off a first run and 7% off its repeat. With a 256 MB page cache as well it took 7% and 10%. Not adopted for a gain that small: SQLite cannot catch an I/O error on a mapped file, which reaches the process as a signal. |
| Fill from prefix labels first | `cell` fell from 5,609 to 148 ms and `acid` from 850 to 28 ms for the same 25 labels. Withdrawn on 2026-08-26 because switching to full ranking on later pages duplicated four `leukaemia` labels. |

The prefix experiment requires consistent ordering across pages. Computing the shortest-matching-name
tie-break over every match restores the work it tried to avoid. A prefix-first composite order
excluding earlier labels from later pages remains unverified. The first harness incorrectly bound
parameters and reported only 9/25 matching results where all 25 agreed; implausibly fast queries
must be checked for empty matches.

Historical typing measurements were 4,200 ms for `ce`, 2,512 ms for `cel` and 539 ms for `cellu`.
Longer queries reduce cost but do not eliminate corpus-wide ranking. Open optimization work belongs
in [TERMINOLOGY-ROADMAP.md](TERMINOLOGY-ROADMAP.md).

## Versioned Properties in Ontology Snapshots

Classes and properties belong to the same ontology release and the same snapshot SQLite file.
`ontology_property`, `property_literal` and `property_parent` hold object, datatype and annotation
properties, their literal annotations (including language-tagged labels and definitions), and every
asserted superproperty. Property hierarchy queries preserve multiple parents and terminate cycles.
Extraction reads the retained source itself; imports are not fetched from the network.
Turtle/NTriples inputs use two streaming passes to retain the property subgraph before OWLAPI
interprets it. This avoids loading all class annotations (MEDGEN expands to about 2.9 GB).
RDF/XML uses OWLAPI's native reader to preserve annotation whitespace. OBO and OWL/XML
also use their native parsers. Those formats can still need a large
heap. The corpus run uses `-Xmx24g` on a 64 GB workstation; smaller runs can use `-Xmx12g`.
OWLAPI's automatic illegal-punning repair is disabled, retaining asserted property kinds and
avoiding the expensive whole-signature repair encountered with DDSS.

For BIN submission 2 and DRMO submission 1, the streaming Turtle parser rejects a date-only
version literal and a malformed annotation respectively. On a parse error, the property extractor
checks the expanded file length and SHA-256 against those two reviewed documents before using
the native OWL reader on the original bytes. A changed file gets no exception. To verify a retry,
compare classes, labels, definitions, hierarchy, property kinds, literals and parents with the
previous snapshot. Identical content keeps its version and adds a successful ingest event.

A snapshot's content hash includes its property content once extraction has been performed. An
older snapshot without property extraction retains its original identifier and remains readable by
class pins. The offline backfill copies its existing class data, adds properties, writes a new
content-addressed snapshot, and registers it alongside the original. It moves `latest` only when
`latest` still points at the snapshot being enriched. `snapshot_property_enrichment` in the catalog
records the old-to-new relationship so reruns resume. This creates an enriched representation of a
retained release, not a newly downloaded release. No separate property database or property-version
namespace is used.

Build the terminology ingest module before running the commands below. The classpath must be
regenerated after a version change; an old `ingest-cp.txt` can name an older store library.

```bash
cd $CEDAR_HOME/cedar-terminology-server
mvn -pl cedar-terminology-server-ingest dependency:build-classpath \
    -Dmdep.outputFile=$CEDAR_HOME/cedar-term/ingest-cp.txt -DincludeScope=runtime
CP="cedar-terminology-server-ingest/target/classes:cedar-terminology-server-store/target/classes:$(cat $CEDAR_HOME/cedar-term/ingest-cp.txt)"
# Report retained archives whose bytes match the catalog hash; no database writes.
java -Xmx12g -cp "$CP" org.metadatacenter.terms.ingest.PropertyBackfillJob \
    $CEDAR_HOME/cedar-term/catalog.sqlite OBI RO
# Apply to these sources. Omit the acronym arguments to process every catalog snapshot.
java -Xmx12g -cp "$CP" org.metadatacenter.terms.ingest.PropertyBackfillJob \
    $CEDAR_HOME/cedar-term/catalog.sqlite --apply OBI RO
```

Back up the catalog before applying a corpus backfill. Preserve original snapshots: existing class
pins still name them. The report distinguishes missing archives, successful enrichments, already
processed versions and failures. A hash mismatch never substitutes the current BioPortal download.
The catalog may have merged source submissions with identical class content before property
extraction existed; the backfill can associate properties only with the retained source hash that
catalog entry actually records.

Rebuild the existing cross-snapshot index with `SearchIndexJob` after enrichment. Its property
search tables live in the same `search-index.sqlite` as the class index; they are derived data.
Future ingests extract properties before calculating the ontology version automatically.

The local-only API is unauthenticated, like version-aware class search:

- `POST /properties/search`: `query`, optional `sources: [{sourceAcronym, versionId}]`, optional
  `kinds` (`object`, `datatype`, `annotation`), and `limit` and
  `offset`. Unscoped search uses the index; a scoped request reads the requested ontology
  snapshot. Every hit reports the ontology version that answered, including when the corpus index is
  behind the catalog.
- `GET /properties?source_acronym=...&version_id=...&property_iri=...&kind=...`: one property and its
  literal annotations and parent IRIs. `version_id` is the same ontology version used for classes;
  omitted means `latest`.
- `GET /properties/hierarchy` with those parameters and optional `limit` and `offset`: the selected
  property, its ancestor graph's nodes and a page of its direct children.
- `GET /properties/roots?source_acronym=...&version_id=...&kind=...` with optional `limit` and
  `offset`: a page of roots.
- `GET /properties/versions?source_acronym=...`: ontology releases with `propertiesAvailable`, so
  a pre-extraction version is distinguishable from one that contains zero properties.

By default a page of a hierarchy, of roots or of a search holds 100 properties. No page holds more
than 500, the most the ontology store reads at once, and a request for more is refused with a 400
that names the range.

A missing release or property is 404; a release whose properties were not extracted, an unbuilt
corpus property index, or an unconfigured local store is 503. A snapshot that cannot be read is 500,
with a message and an `errorId` under which the database exception is logged. None of these paths
calls BioPortal.

## One-Time Catalog Conversions

Three jobs in the ingest module bring a catalog built under older rules up to the current ones.
Ingest has applied each rule itself since it was introduced, so a catalog built since then needs
none of them. All three read only what is on disk and download nothing, and all run with the
classpath built above.

`ContentHashCutover` moves each snapshot's identifier from the hash of its downloaded file to the hash
of its normalized content, the identity ingest has used since 2026-07-30. Two uploads whose bytes
differ but whose content is the same, such as a same-day re-upload, then share one identifier, so the
job keeps one of them, preferring the one `latest` points at, and removes the others' rows and files.
The downloaded file's hash stays in `file_hash` as provenance. The job reports by default and writes
only under `--apply`. Back up the catalog first, because a merge cannot be undone. The job computes the
same hash ingest does, and that hash leaves a snapshot taken before property extraction exactly as it
was, so on a converted catalog the report shows no identifier changing and no merge.

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.ContentHashCutover $CEDAR_HOME/cedar-term/catalog.sqlite
java -cp "$CP" org.metadatacenter.terms.ingest.ContentHashCutover $CEDAR_HOME/cedar-term/catalog.sqlite --apply
```

#### Reviewing source identifiers

These commands describe the development build after 3.0.10. The 3.0.10
`DeriveOntologyIriBackfill` **writes to its input**. Confirm the jar revision before running
the procedure. Keep capture, candidate and served stores separate. Never serve the capture.

1. Review the **complete fresh capture** with one current release per source, retained
   originals and the matching snapshot files. Run with the ingest classpath and the
   matching store jar, which supplies the same registry the code-system service reads.

   ```bash
   java -cp "$CP" org.metadatacenter.terms.ingest.DeriveOntologyIriBackfill \
     "$CAPTURE/catalog.sqlite" > "$REPORT/source-ownership.json"
   ```

   The command reads the catalog and verifies and expands the retained archives in temporary
   storage. It fails for missing evidence and multiple releases. Optional source keys filter
   the output only. Check command success and complete JSON before using any row.
   Functional and Manchester Syntax use native OWLAPI readers with imports disabled.
   Compare the full list against the previous review. Keep any previously observed
   competing claim open if the new reader cannot parse its root.
2. Match each claim's authority, acronym, version and file hash to the intended release.
   Check its declaration, proposed IRI, reason and competing sources. Review any name that
   looks local, provisional or unrelated to the publisher. A null IRI excludes the release.
   A non-null IRI answers only the ownership question. Verify publisher and distribution,
   complete archived imports and independent offline reproduction separately. Retain all
   failures, including contradictory retries.
3. Assemble a separate candidate with **only** the reviewed releases. Check that each selected
   identity matches the review. Freeze once, confirm every selected release has the expected
   frozen row and check a second pass proposes no changes. Compare current and exact lookups
   with a valid term and a deliberately wrong source IRI. Exercise both directions of the
   code-system registry, including aliases. Run deep verification and rebuild the index from
   the selection. Compare all source keys, release IDs and term counts before staging.
4. For a catalog with history, use `IriDeconfliction CATALOG` to report shared current or
   frozen identifiers per authority. It refuses `--apply`. Preserve established bindings and
   use a reviewed history repair for a real change of identity. Do not copy a fresh decision
   over a previously published pin.

Ingest reads the root declaration independently of the dominant term namespace. A fresh
single-release claim stays provisional until reviewed and frozen. A competing unregistered
claim withdraws the matching unfrozen provisional assignments. This leaves the evidence in
the capture. A previously frozen identity survives a new claimant. The refresh path checks
the proposed IRI, current source and prior release, including peer aliases, again at activation.
The remaining admission checks still apply to equal-content refreshes.

`IngestJob CATALOG SNAPSHOTS --backfill-header-iri` can fill an absent current binding in a
single-release capture. It reads the retained submissions, inspects all peers before filtering
targets and leaves the snapshot files alone. It writes the catalog. Use the read-only review
above first. Do not use this command to change an established binding.

`PropertyConceptRepairJob` removes from a relation-extracted vocabulary the concepts its source
declares as properties. Ingest made a concept of every subject with a `skos:prefLabel` until
2026-12-09, so a SKOS source that describes its metadata fields as annotation properties, as HRAVS
does, had each field served as a root. The job reads the declared properties from the retained
download whose hash the catalog records for the `latest` snapshot, and writes a copy of that snapshot
without them, with their names, definitions, edges and relations. A kept concept whose only parent
was removed becomes a root, and the copy is otherwise identical. The copy's identifier is its content
hash, as for any snapshot.

As a cross-check the job also re-extracts the download with the current extractor. Label rules have
changed since some snapshots were built, so a re-extraction can differ in other ways as well, and the
job reports those differences without acting on them. Where it differs in no other way, its
identifier and roots must equal the copy's, or the job fails. The job reports by default. Under
`--apply` it registers each copy, moves `latest` to it if `latest` still names the snapshot it
replaces, and records a `reextract` event. Earlier snapshots stay in the catalog. Rebuild the search
index for the same acronyms afterwards.

```bash
java -Xmx14g -cp "$CP" org.metadatacenter.terms.ingest.PropertyConceptRepairJob $CEDAR_HOME/cedar-term/catalog.sqlite HRAVS GDMT
java -Xmx14g -cp "$CP" org.metadatacenter.terms.ingest.PropertyConceptRepairJob $CEDAR_HOME/cedar-term/catalog.sqlite --apply HRAVS GDMT
```

## Running the Picker

CETP is one `<cedar-embeddable-term-picker>` element with five selectable types:
`class`, `branch`, `ontology`, `valueSet`, and `property`. The `termTypes` JavaScript
property accepts any subset as an array; omitted enables all five. The optional
positive integer `maximumTerms` caps the combined selection table. Trying to add
another entry at the cap displays an error until an entry is removed. Omitting it
leaves the table unlimited. Done emits `constraintsSelected` with the whole draft.
The `language` property or attribute selects `en` (the default) or `hu`, and can change at any
time; any other value falls back to `en`. Each element keeps its own language, and both translation
maps in `src/assets/i18n` are compiled into the script. `npm test` also runs a guard that fails on a
user-visible string written outside those maps; deliberate exceptions go in `i18n-allowlist.json`
with a reason.

Properties use the local `/properties` API above, and their selected entries carry
`sourceType: 'ontology-property'`, `propertyKind`, property IRI and an exact ontology
`version.id`. The Properties tab supports parent/child navigation and release
selection. CED's vocabulary constraint editor explicitly enables the original four
types; property selections must not be serialized as class value constraints.
The legacy `selectionMode = 'constraint'` and `selectionMode = 'term'` single-pick
flows remain available. Explicit `termTypes` or `maximumTerms` selects the table
workflow. The default is the table workflow with all types.


The picker's repository is `$CEDAR_HOME/cedar-embeddable-term-picker`, and work lands on
`develop`. GitHub's default branch is `main`, which receives `develop` only through a release's
pull request, so Dependabot, which reads `main`, keeps an alert open until the next release
carries its fix. The picker builds and runs on Node 24.22.1, the version `.nvmrc` pins.

```bash
npm --prefix $CEDAR_HOME/cedar-embeddable-term-picker install
npm --prefix $CEDAR_HOME/cedar-embeddable-term-picker start
```

That serves the development host on port 4500 — `src/index.html`, a page standing in for the
Template Designer, which sets the element's `query` and `selection-mode="constraints"` attributes and listens
for `constraintsSelected` and `cancelled`. `?mode=constraint` exercises the legacy
single-selection contract.
Nothing on that page ships. `proxy.conf.json` sends `/search` to the terminology server on 9004,
which keeps the call same-origin and CORS out of the picture.

**The proxy target is read once, at startup.** Changing it, or restarting the server it points at on
a different port, needs the dev server restarted too — otherwise every search returns 502 with
nothing wrong in the code.

For CED integration, assign `constraintSet = { constraints, actions }` and use
`selectionMode = 'constraints'`. The picker edits a draft and emits the entire set
on Done; `constraintsChanged` invalidates a host's pending validation, and Cancel
leaves the original intact. Branch depth is editable in each branch's details.
A bin icon removes an individual constraint or saved action. Exclusion and reordering controls are
deferred to the roadmap; retained actions are preserved unchanged. `selectionMode = 'term'` retains single-term output
for defaults. CED's default dialog assigns the field's set to `fieldConstraints`, and the picker then
searches only within it, through `bioportal/integrated-search`, showing one chip for each constraint.
Without `fieldConstraints`, multiple fixed `sources` appear in a vocabulary/release selector so two
pins of the same acronym are searched and browsed separately.

The details pane follows the active result tab. A tab with no selected row shows no details;
returning to a tab restores its selected term, branch, ontology, value set or property. A term
reached inside a branch tree belongs to the Branches tab. New search results clear the selections
on every tab. The compact desktop picker keeps its full-width search and reserved details space,
so hiding details does not move the Ontologies filter, tabs or results. On a phone, the empty
pane takes no space, matching the initial unselected layout.

The picker validates the supplied draft as well as edits before Done. Its central
report identifies invalid identifiers, releases, depths, actions, duplicate entries,
disabled types and limits by row. Invalid rows remain removable; invalid depth edits
remain errors until corrected. Requests belong to their query, endpoint, scope and
release, so late search, history and nested hierarchy replies cannot replace newer
state. A pinned term remains unselectable until that release is verified. Failed
tree reads can be retried, and cyclic paths cannot recurse indefinitely.
`picker-state-matrix.spec.ts` covers response ordering, invalid incoming data,
nested release changes, paging and correction; the browser state-coordination tests
exercise the same recovery controls in the built component.

## What the Picker Reads

`POST /search` answers all four constraint types at once, at a named version or the current one, and
describes every source it searched. `GET /search/hierarchy` answers where one term sits, at a named
release or the current one. Both are designed in
[The Search API](./TERMINOLOGY-ROADMAP.md#the-search-api).

```bash
curl -s -X POST http://localhost:9004/search -H 'Content-Type: application/json' \
  -d '{"query":"melanoma","limit":25}' | python3 -m json.tool | head -40
```

Naming no source searches the whole corpus through the index; naming one searches its snapshot, can
pin a version, and gets each hit's whole ancestry rather than the one step the index holds.
`includeVersions` asks a source block for the releases it can be pinned to, which is what the row's
release list shows — fetched when a row first opens it rather than with every search, since a
corpus-wide query touches a hundred sources and an author opens one.

The picker does not ask for everything it could. A query of fewer than three characters naming no
source is declined in the component rather than sent, because those are the queries that cost most
and mean least — the characters an author passes through on the way to a word. It says so instead,
after a pause long enough that someone still typing never sees it. Narrowing lifts the floor, since
a search naming a source is answered in tens of milliseconds. Two consequences worth knowing when
reading the server's logs: a picker session shows no request for the first two characters typed, and
the server's own refusal below two characters is no longer what an author is shown.

Both endpoints are unauthenticated, like `integrated-search`. That is deliberate, and it is also the
one thing the server is inconsistent about: `/bioportal/ontologies` and
`/ontologies/{acronym}/versions` refuse without an API key, which is why the picker takes version
histories through the search response rather than calling the versions endpoint.

## Building and Testing the Picker

The picker consumes `@org.metadatacenter/cedar-design-tokens` through Sass and shared font helpers.
Use the package's [README](../../cedar-design-tokens/README.md) for the design vocabulary and
[Font Registration](#font-registration) for the default and host-fonts bundles.

| Command | What it does |
|---|---|
| `npm run build:production` | builds the default and host-fonts variants under `dist/`, recording source fingerprints |
| `npm test` | unit tests through the Angular CLI's Vitest builder, followed by i18n guards |
| `npm run lint` | ESLint over the picker's TypeScript and templates, the browser suite and the build scripts, with Prettier's rule on the TypeScript and JavaScript and the rules on unhandled promises on the TypeScript |
| `npm run format:check` | Prettier over every file except the copies, generated files and lockfiles `.prettierignore` lists, which adds the Markdown, JSON, YAML and HTML; `npm run format` rewrites them |
| `npm run typecheck` | `tsc` over every file under `src/`, including ones no build or test reaches, and over the browser suite |
| `npm run test:ci` | lint, formatting, types, units/i18n, Unicode and packaging checks, both builds, bundle-size checks, browser tests and npm staging |
| `npm run test:browser` | builds, then drives the bundle in Chromium, Firefox and WebKit with the terminology server stubbed |
| `npm run test:visual` | separate pinned-container pixel comparison after a current bundle has been built; required after `test:ci` by both reactor and CI |
| `npm run audit:prod` | advisories against what actually ships |
| `npm run dist` | builds, bundles, checks sizes and stages both npm variants |

The browser tests live in their own workspace, `browser/`, with their own Playwright config and a
twenty-line static server — they drive `dist/` rather than `ng serve`, because a build that breaks
the bundle while leaving the dev server working is the failure they exist to catch. Every
terminology response is a fixture, so they need no server and no catalog. A stub answers only the
page it was asked for: the list appends what comes back and keeps asking until a page arrives short,
so a stub returning its one fixture for every page would have the list append that fixture to
itself.

`.github/workflows/test.yml` runs the gate on push and pull request, on the Node version `.nvmrc`
pins, then the separate visual-baseline and production-audit steps. `audit:prod` remains outside
`test:ci` so an advisory failure is distinguishable from a source regression; it still fails CI.

Three details of the setup are worth knowing before they surprise you.

**The build is zoneless.** Angular 22 generates a project without `zone.js`, and this one keeps it
that way. Change detection runs on signals, so a view updates on a microtask after the signal is set
rather than synchronously: a test or a console probe that reads the DOM in the same tick as the
change sees the old value. `await fixture.whenStable()` is the fix in a spec.

**`ng test` uses the Angular CLI's Vitest builder** for the full component suite. CEVCD's
`vitest.config.mts` selects the portable draft, reference identity and expansion suites for
direct Vitest and targeted Stryker runs. Keep the Angular and browser checks for rendered
component behavior. See the [CEVCD test commands](../../cedar-embeddable-value-constraint-designer/docs/development.md).

**The production bundles are unhashed**, because host pages load them by name. `npm run bundle`
produces the default script and `cedar-embeddable-term-picker.host-fonts.js`, each with its own
SHA-256/size manifest. `npm run check:size` measures the shipped scripts' raw and gzip sizes;
`angular.json` also gates the matching raw build budgets. The authoritative limits are in
[`scripts/check-bundle-size.mjs`](../../cedar-embeddable-term-picker/scripts/check-bundle-size.mjs)
and [`angular.json`](../../cedar-embeddable-term-picker/angular.json). Change corresponding limits
together only after reviewing measured growth; do not treat an old measured bundle size as a budget.

<a id="fonts-and-why-there-is-a-component-that-renders-nothing"></a>

## Font Registration

The default bundle's `FontRegistrar` calls the design-token package's
`registerFontFaces(document, nonce)`. It registers CEDAR Roboto 400 and 500 in the document head
once, shared by components on that page. Font faces inside a shadow root are not registered;
the helper avoids copying unused font bytes into those roots.

The host-fonts variant registers no faces. Its host must load the token package's Sass `fonts`
export or compiled `fonts.css` at document level. Load only one picker variant: both register the
same custom element. The [picker embedding guide](../../cedar-embeddable-term-picker/README.md)
describes the two scripts and manifests. Global token styles in `angular.json` do not replace
font registration for an embedded host.

## Internal Boundaries

Each picker provides its own `TerminologyClient`; its property-detail child uses
that same instance. Multiple pickers can name different servers without sharing
endpoint state. Destruction cancels the search timer and outstanding node-page
requests.

`search/constraint-table` owns the selected-constraints presentation and emits
editing intents. The picker owns its draft, application and cancellation.
`constraint-presentation.ts` names the kinds, labels and identifiers;
`hierarchy-rows.ts` projects loaded hierarchy state into visible rows without
Angular or HTTP. Keep those domain operations outside the component.

## Class Names Are a Shared Namespace

The picker renders into one shadow root, so a class name means one thing across the whole component.
Three defects have come from forgetting that, each looking like a layout bug: `empty` on a spacer
picked up the empty-state paragraph's padding and stood every ontology row at 41px; `label` on a
tree node picked up the search caption's `text-transform: uppercase`; and the tree's own rules,
nested inside the detail panel's block, left a second tree elsewhere with no styling at all. Check
what a name already means before reusing it.

## Releasing the Picker

To build current picker sources into the local frontends, run `cedarcli build frontends`.
The local SNAPSHOT workflow includes uncommitted changes and needs no publication, pin update
or follow-up approval. The procedure here publishes registry dependencies for other installs.

The picker publishes development packages to CEDAR Nexus as
`@org.metadatacenter/cedar-embeddable-term-picker`; the split Designer consumes an exact npm alias.
Run its gate, then use the CLI's declared `cetp` component to plan and apply publication:

```bash
PORT=4607 npm run test:ci
cedarcli publish components --component cetp
cedarcli publish components --component cetp --apply
```

The source must be clean and at its pushed `develop` head. The CLI derives the immutable version,
rebuilds the staged package, publishes it and updates declared consumer pins for review; it commits
nothing. With an active local reactor, it leaves installed and served packages intact. See
[Recording a Pin](FRONTEND-RUNBOOK.md#recording-a-pin) for publication and activation rules.
`PORT` keeps browser tests off the CED demo's default 4599.

Build trains also publish and verify the picker from captured sources, with their own isolated
versions and consumer wiring; see [BUILD-RUNBOOK.md](BUILD-RUNBOOK.md).

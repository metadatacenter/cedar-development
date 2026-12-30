# CEDAR Terminology Runbook

Operating CEDAR's terminology platform: the local content-addressed store, multi-authority ingestion,
searchable-release refresh and promotion, ontology ranking signal refresh and shadow telemetry, the
terminology server that serves it, and `cedar-embeddable-value-constraint-designer` (CEVCD, shipping
`<cedar-embeddable-value-constraint-designer>` and `<cedar-embeddable-term-picker>`). See the
[roadmap](TERMINOLOGY-ROADMAP.md) for open work and the [reference](TERMINOLOGY-REFERENCE.md)
for the model, search API and picker design. Prior research decisions and evidence
limits live in [TERMINOLOGY-LESSONS.md](./TERMINOLOGY-LESSONS.md).

Sibling runbooks:

- [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md) — running the CEDAR stack the terminology server sits
  in, and the port map.
- [FRONTEND-RUNBOOK.md](./FRONTEND-RUNBOOK.md#cee) — the CEDAR Embeddable Editor (CEE/CEF),
  component pin rules, and frontend reactor builds.
- [NPMJS-RELEASE-RUNBOOK.md](./NPMJS-RELEASE-RUNBOOK.md) — public npmjs releases for the TypeScript
  model library, CEE, CED, and CEVCD.
- [TESTING-RUNBOOK.md](./TESTING-RUNBOOK.md) — cross-system testing layers and gates.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Inspect the catalog, snapshot identity, and ingest history | [The Store](#the-store), [Snapshot identity and ingest history](#snapshot-identity-and-ingest-history) |
| Understand release pins, `codeMapping` replay, backfills, and cutover | [Release Pins, Code Mappings and Backfills](#release-pins-code-mappings-and-backfills), [Pre-Release Content-Form Cutover](#pre-release-content-form-cutover) |
| Backfill or query versioned ontology properties | [Versioned Properties in Ontology Snapshots](#versioned-properties-in-ontology-snapshots) |
| Ingest sources, EPA PFAS sets, or bulk harvests | [Ingesting](#ingesting), [Targeted EPA PFAS value sets](#targeted-epa-pfas-value-sets), [Bulk ingest drivers](#bulk-ingest-drivers) |
| Build or rebuild the cross-snapshot search index | [Building and Rebuilding the Search Index](#building-and-rebuilding-the-search-index), [Index rebuild performance](#index-rebuild-performance) |
| Clean up orphans or recover from an interrupted write | [Publication, interruption and cleanup](#publication-interruption-and-cleanup) |
| Schedule server checks, stage candidates, and approve releases | [Server-managed release checks](#server-managed-release-checks) |
| Refresh searchable releases and promote verified snapshots | [Searchable-release refresh workflow](#searchable-release-refresh-workflow), [Verified snapshot promotion: local → staging → production](#verified-snapshot-promotion-local--staging--production) |
| Review source ownership, repair per-version identities, or restore provenance | [Reviewing source identifiers](#reviewing-source-identifiers), [Restoring provenance from a catalog backup](#restoring-provenance-from-a-catalog-backup), [One-Time Catalog Conversions](#one-time-catalog-conversions) |
| Serve, monitor, or relocate the store (native or Docker) | [Serving the Store](#serving-the-store), [The Fresh Docker Stack's Store](#the-fresh-docker-stacks-store), [Moving the Store to Another Host](#moving-the-store-to-another-host), [Terminology in Monitoring](#terminology-in-monitoring) |
| Check routing, membership, retrieval, links, filters, or `lang=` behavior | [Serving Contracts and Routing](#serving-contracts-and-routing), [Exact identifier membership verification](#exact-identifier-membership-verification), [Resource descriptions and public links](#resource-descriptions-and-public-links) |
| Refresh ontology ranking signals, tune toggles, or inspect shadow telemetry | [Ontology Ranking Signals and Shadow Telemetry](#ontology-ranking-signals-and-shadow-telemetry), [Safe Signal Refresh and Prior Materialization](#safe-signal-refresh-and-prior-materialization) |
| Benchmark lookups, inspect companion label indexes, run differential tests, or diagnose slow queries | [What a Lookup Costs](#what-a-lookup-costs), [Companion Label Indexes](#companion-label-indexes), [Terminology Differential Testing Corpus](#terminology-differential-testing-corpus), [When a Lookup Is Slow](#when-a-lookup-is-slow) |
| Run, build, test, and publish CEVCD and the term picker | [Value Constraint Designer and Term Picker (CEVCD)](#value-constraint-designer-and-term-picker-cevcd), [Building and Testing the Picker](#building-and-testing-the-picker), [Releasing the Picker](#releasing-the-picker) |
| Build, ingest or import the FHIR ValueSet corpus, or run its coverage study | [Research and analytics](#research-and-analytics), [FHIR ValueSet corpus](#fhir-valueset-corpus), [FHIR coverage experiment](#fhir-coverage-experiment) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## The Store

The local terminology store lives at `$CEDAR_HOME/cedar-term`. Four parts answer or record requests:

- `catalog.sqlite` — every ontology the store knows, every snapshot of each, the `latest` tag,
  per-version identity and cutover tables (`snapshot_identity`, `snapshot_content_cutover`,
  `snapshot_property_enrichment`), and additive ontology ranking tables (`ontology_signal`,
  `ontology_base_prefix`, `ontology_prior`, `signal_fetch_run`). Its `ingest_event` table records
  retrievals separately from snapshot identity.
- `search-index.sqlite` — the derived cross-snapshot full-text and property index, one current
  release per ontology, rebuilt from the catalog rather than authored.
- `snapshots/<ACRONYM>/<version-id>.sqlite` — one immutable SQLite file per release holding its
  concepts, labels, definitions, notations, edges, closure, and properties.
- `telemetry.sqlite` — separate WAL-mode append-only SQLite file beside `catalog.sqlite` storing
  non-PII picker selection events (`POST /search/selections`, table `picker_selection`) via a
  bounded non-blocking async queue so UI writes never contend with `catalog.sqlite` readers.

A snapshot's identity is a content hash over its normalized concepts, labels, edges, and (when
extracted) properties, so modifying a snapshot in place changes the release's identity rather than
repairing it. Re-ingesting is the repair, and it mints a new `version_id`. **The file name is not
the identity**: older snapshots and shared-directory collisions can carry filenames other than their
`version_id`, so always resolve files through `snapshot.file_path`. Snapshot publication uses a
same-filesystem hard link for the normal path, so the snapshot filesystem must support hard links.

The ingest host also keeps what it downloads under `snapshots/<ACRONYM>/raw/`:

- Original downloads under their content hash (`<hash>.gz` when ingest compressed the file, or
  `<hash>.raw` when the source served it already compressed). These originals are the only copy of a
  release that an upstream portal may later withdraw, and offline backfills read them.
- Archived remote imports under `snapshots/<ACRONYM>/raw/imports/<sha256>.gz` with paired manifests
  `<rawFileHash>-<sha256>.json`.
- Uncompressed parser working copies beside originals (`<hash>.gz.expanded`, `<hash>.raw.expanded`,
  and occasional `.noimports` variants). Nothing reads a working copy once ingest finishes, and a
  subsequent ingest writes it again.

The serving subset (`catalog.sqlite`, catalogued snapshots, and `search-index.sqlite`) is roughly
60+ GB; originals and disposable parser working copies stay on the ingest host. Delete working
copies only while no ingest is running, removing a working copy only when its original sits beside
it:

```bash
find "$CEDAR_HOME/cedar-term/snapshots" -path '*/raw/*' -type f -name '*.expanded*' \
  -exec sh -c 'for f; do [ -e "${f%%.expanded*}" ] && rm -- "$f"; done' sh {} +
```

Back up `catalog.sqlite`, the catalogued snapshots, `raw/` originals, and `raw/imports/` off the
workstation. `search-index.sqlite` is derived and rebuilds in minutes, so backups can exclude it.

Inspect the catalog's release distribution per ontology:

```bash
sqlite3 -readonly "$CEDAR_HOME/cedar-term/catalog.sqlite" \
  "SELECT n AS releases, COUNT(*) AS ontologies
     FROM (SELECT acronym, COUNT(*) n FROM snapshot GROUP BY acronym)
    GROUP BY n ORDER BY n;"
```

### Snapshot identity and ingest history

The catalog keeps one snapshot per `(source system, acronym, content hash)`. Ordinary ingestion only
inserts a snapshot: encountering the same hash preserves both its catalog metadata and its existing
file, including link metadata outside the content hash. It returns the catalog's existing file path
even when the new invocation requested another output directory. A missing catalogued file is an
error requiring restoration; a later download must not silently replace the original observation.

Every completed shared-ingester attempt appends an `ingest_event`. A successful event points to its
snapshot; a failed attempt has no snapshot pointer and retains any archive downloaded before the
failure. Each event records the backend, submission selector, declared version, and source release
date separately from its start, download-completion, and completion timestamps. `raw_file_path` is
catalog-relative and `raw_file_hash` identifies the original download bytes before archival
compression. Multiple events can point to one snapshot and one raw archive, or to different raw
archives that normalize to the same snapshot. Success history, snapshot registration, and tag
changes commit together. Error types are retained without error messages or credential-bearing
request URLs. An abrupt process termination can leave a raw archive with no completed event; the
history is a record of completed attempts, not a scheduler or a crash-recovery journal.

Offline property extraction appends a `reextract` event referring to the retained archive, with no
new retrieval timestamp. Other explicit maintenance backfills remain separate operator repairs. The
audit API only appends events. Historical identifiers remain as recorded even if an operator retires
a snapshot or runs a catalog conversion tool.

Schema initialization migrates older catalogs once: each existing snapshot contributes one event
marked `kind=legacy, status=unknown`, containing only the provenance still in that row. It does not
invent retrieval times or raw paths, nor reconstruct overwritten earlier ingests. Snapshot rows,
files, version hashes, and tags are unchanged. Back up the catalog before upgrading it.

Inspect a source's history with SQLite (or `CatalogStore.ingestHistory`, which resolves raw paths):

```bash
sqlite3 -readonly -header -column "$CEDAR_HOME/cedar-term/catalog.sqlite" \
  "SELECT kind, status, version_id, backend, released_at, retrieved_at, completed_at, raw_file_path
   FROM ingest_event WHERE acronym='EPA-PFAS' ORDER BY completed_at, rowid;"
```

Source release dates may be absent. `released_at` is never filled with a local retrieval date. The
constraint `effectiveDate` convention remains the source release day, falling back to the snapshot's
first-observed ingest day when no source release is known. That fallback is a CEDAR observation
date, not an upstream publication claim, and repeated retrievals no longer move it. No additional
version or presentation keywords are needed in constraint JSON or YAML.

### Release Pins, Code Mappings and Backfills

Exact release-pin resolution, `codeMapping` replay, archive-verified raw backfills,
`--verify --deep`, identical-content refresh preservation, `CEDAR-content-v2`, document-base rules,
import archiving, extraction provenance, and `--freeze-snapshot-identities` **shipped in CEDAR
`3.0.10`** and await the [pre-release store cutover](#pre-release-content-form-cutover) and rollout
onto staging and production. CEDAR `3.0.11` includes OWLAPI 5.5.1 and RDF4J 5.0.2
(`label-choice-2`, `owl-properties-2`) and the read-only source-ownership review.
A server upgrade alone leaves previously selected releases in their stored form.

**A pin resolves exactly.** A stored `version.id` names one release of one source. Search,
retrieval, hierarchy, descriptions, properties, membership, expansion, code verification, and
code-system translation either serve that release or report it as not held. None falls back to a
tag, a date, a declared version, or `latest` that reads the same. A bare string typed into a lookup
can still name a tag, a date, or a declared version. A declared version seen only on an ingest event
resolves to the snapshot that event registered.

**A code carries its mapping.** Every code resolution and verification returns
`resolution.codeMapping`: the release, the digest of its notation map, whether its notations were
captured, the case setting, the policy revision, and the derivation rule, under one identifier. To
check a stored answer again, send the mapping back as `codeMapping`, either its identifier or the
whole object, with the code. The answer is then given under that mapping or reported `unavailable`;
it is never given under another. `notationsCaptured: false` means only the IRI the code system
derives was checked, so a code not found is not an authoritative negative. A code that names several
terms fails with `controlledTermCodeAmbiguous` and lists each candidate with its own verdict. Send
the IRI of the term meant. The resource server forwards `codeMapping` unchanged.

**Every raw-file backfill verifies its archive.** `--backfill-labels-from-raw`,
`--backfill-definitions-from-raw`, `--backfill-notations-from-raw`, and `PropertyBackfillJob` accept
a retained download only when its bytes, or one archival gzip layer of them, give the snapshot's
`file_hash`. A file with the expected name and other bytes is skipped in favor of one that matches,
and with none the snapshot is counted as a rejected archive and left untouched. Rows and the
completion marker commit together. The marker records `revision:file_hash`, so a revision bump
reprocesses populated snapshots. Every source system is reached: select one source with
`SYSTEM:ACRONYM` or every system's source of an acronym with the bare acronym. A snapshot whose
identity covers every name never receives labels in place. A notation backfill archives the map it
replaces, so an earlier `codeMapping` still replays. The summary separates sources, filled,
reprocessed, already current, asserting none, no matching download, and failures, with rejected
archives among the failures. A fresh ingest records every marker as current, so a backfill skips it.
A backfill re-extracts the download under the document base the snapshot recorded, with the imports
its ingest archived. A snapshot from before import manifests whose document imports something it
does not bundle is refused and counted under `unarchivedImports`, because its ingest fetched that
import and the result could differ. `--legacy-live-imports` fetches those imports again.
Use that option only on an isolated comparison copy when re-ingesting is impossible.
For explicit code assertions follow the [separate mapping procedure](#qualifying-codes-when-original-imports-are-missing).

**Deep verification covers every release.** `IngestJob CATALOG SNAPSHOTS --verify --deep` recomputes
the identity of every snapshot that holds concepts or properties, using the same rule ingest
applies, in the canonical form the snapshot names. It reports property-only releases separately and
counts the snapshots identified in the length-prefixed form. It also reports any notation map whose
rows no longer give its recorded digest.

Use `--verify` on an existing catalog and snapshot directory, separately from
write operations. The verifier opens the catalog read-only. A historical
`bioportal` source may omit its `latest` tag only if it has retained snapshots
and the approved `bioportal-current` source with the same acronym has a
selected snapshot containing concepts that passes the requested checks.
All historical files are checked individually. A dangling tag always fails.
The 3.0.11 verifier reports the deliberately absent tags for GAZ and HHEARVS
as errors. Use the corrected verifier to check this configuration. Restoring
those tags would redirect floating requests to the historical releases.

**A refresh of identical content keeps the served snapshot.** When a candidate's identity equals the
served release, activation keeps the retained file and builds the index from it. A clean index
rebuild then reproduces the activated index. The FHIR package ingester likewise never replaces a
held file.

**Observation bindings on development builds.** Rebuild older staged candidates that
lack an explicit `ingest_event_mapping` row. Even an observation without codes needs the
digest of its empty map. Do not manufacture a binding from another release or change a
historical default. Verify the rows in the file that will serve the observation. An
equal-content refresh can reuse a file whose archived notations differ from the candidate.

**Development builds after 3.0.11.** When activating a refresh, check each new observation’s
notation map against the exact file that will serve it. Activation refuses a missing or
damaged map before moving the tag. Prepare a reviewed copy containing the required archived
map and repeat the checks. Preserve the observation’s mapping when transferring the event.

For `bioportal:NCIT`, notation revision 2 recognizes the two exact predicates
`http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#NHC0` and
`http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#code`. Other sources keep their existing
revision, even if they import NCIT. On an isolated copy, scope a trial to
`--backfill-notations-from-raw bioportal:NCIT`. Record all refusals. A failed run can have
completed other releases. Repeat to confirm that completed releases stay unchanged.
Recompute identities with `--verify --deep`, rebuild affected index slices, and test
current, content ID and declared-version requests in both FHIR directions. Replay saved
`codeMapping` IDs and objects. A declared version bound to a prior map keeps that binding.

When choosing a ZIP document, the development importer excludes a paired AppleDouble v2
metadata file under `__MACOSX/` only after checking its header and entry bounds. Supply
`masterFileName` for an archive containing multiple real ontology documents. An unarchived
import still blocks offline replay.

**New snapshots are identified in the length-prefixed form.** Every ingest, refresh, FHIR
extraction, and property enrichment names `CEDAR-content-v2` in `meta['content_hash_format']` before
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
redirects, and at most 4 GiB, and keeps it gzip-compressed as
`snapshots/<ACRONYM>/raw/imports/<sha256>.gz`. A capture that fetched or missed an import also
writes a manifest beside it, `<rawFileHash>-<sha256>.json`. A replay reads only the archive, checks
each document's SHA-256, and keeps a recorded miss missing, so it needs no network. Back up
`raw/imports/` with the originals. A refresh candidate carries its imports and activation publishes
them before the catalog changes.

**New snapshots record how they were extracted.** `meta['extraction_provenance']` names the
extractor and its configuration, the label policy revision, the OWLAPI and RDF4J releases, the
document IRI with the rule that chose it (`basePolicy`), and how many concepts resolved under the
`file` scheme. `meta['extraction_imports']` lists each import read, with its document, origin, and
SHA-256, the manifest a replay reads, and each import that could not be read, with the reason.
`meta['root_policy']` records the browse-root rule, and `meta['content_v1_framing_hazards']` counts
values holding a tab, line feed, or NUL. Older snapshots carry none of these keys.

**Identities can be frozen for every release.** `IngestJob CATALOG SNAPSHOTS
--freeze-snapshot-identities [--apply]` records the current name, IRI, and namespace of every
release that has no `snapshot_identity` row and whose source has an IRI, in one transaction. It
changes no answer, and a second run freezes nothing. A release whose source has no IRI yet keeps
reading its source, because the first IRI set for a source fills in every release. Clearing an IRI
now freezes the earlier releases first.

**Raw identity in the report.** `ContentHashReport` reads raw identity from `file_hash` and the raw
hashes of successful ingest events, and prints, per ontology, the number of releases, raw
identities, stored identities, structure-only and full recomputations, merges, and drift.

**Parser and ownership changes in `3.0.11`**

- Development ingest uses OWLAPI 5.5.1 and RDF4J 5.0.2. Build the matching `cedar-parent` before
  `cedar-terminology-server`. Label policy `label-choice-2` uses Unicode code-point order for tied
  labels in Manchester Syntax because the parser delivers axioms in an unordered batch; document
  order still applies where recorded. To reproduce an older extraction, keep the matching toolchain,
  source bytes, document base, and import archive. A changed projection gets its own content ID;
  retain the original snapshot for existing pins.
- New RDF and OBO extractions record `propertyPolicy` as `owl-properties-2` in
  `extraction_provenance`. OWLAPI includes `owl:sameAs` and `owl:differentFrom` in the signature of
  SWRL identity tests; those tests alone no longer make either IRI a selectable object property,
  while declarations, property atoms, and ordinary property axioms still count. Earlier snapshots
  lack this policy field; preserve their stored rows.
- When changing parser dependencies, test JSON-LD discovery on the packaged ingest classpath. RDF4J
  5.0.2 names the GlassFish provider in its service descriptor; removing that provider can break
  format detection even on non-JSON input. Check for duplicate classes and run archived replay after
  adjusting exclusions.
- Review source ownership before freezing a fresh capture using the
  [source review procedure](#reviewing-source-identifiers) on all retained submissions before
  filtering the catalog. A freeze copies the catalog's binding, including any error in it.

#### Checking class pins at publication

Install the terminology update before the resource server update. The old
terminology endpoint rejects a request containing both a source acronym and
a term IRI. A new resource server will then stop publication of a template
with an unpinned class. Reverse the service order on rollback.

Use `GET /versions/current` with `source_system`, `source_acronym` and
`term_iri` together. URL-encode each value separately. The source defaults
to BioPortal when `source_system` is omitted. Verify the following on staging.

- Select a class present in two different sources. Confirm that each request
  returns the release ID of the selected source and the exact class occurs in
  that release. Check the stored pin after publishing a disposable template.
- For a negative control, select a source missing the class. Expect 404 from
  the combined lookup and a refused publication with the draft unchanged.
  Use CCONT with `EFO_0001794` and NDDO with `OGMS_0000024` where the
  selected sources are still unavailable. A successful term-only lookup
  does not qualify either source.
- Reopen an exact historical pin under its original source. Check an explicitly
  unversioned selection separately. The two reviewed distributions remain
  unpinned. Check bound constraints and the standalone class publication rules.

Count stored mismatches separately from what a new publication would produce.
Compare the complete template before proposing any repair. Verify the source
selection and catalog on the target host because a different selection changes
the set of affected templates.

### Reviewing parser error replacements

Use a development ingest build that contains `ParserErrorRepairJob` and a
quiescent copy. Supply the exact release of one source and an unused output path.

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.ParserErrorRepairJob \
  "$COPY/catalog.sqlite" "bioportal:$ACRONYM" "$CONTENT_ID" "$REVIEW/new.sqlite"
```

Retain the original snapshot for pin resolution. The job checks the old content
ID and notation maps, removes only OWLAPI error concepts on a copy and computes
a new content ID. It refuses a change to genuine transitive relationships, the
reachable classes (including the active-only walk), or declared codes. It
does not register a release. Check affected roots and publisher assertions
before assembling a separate catalog. Test the active index and pinned
snapshot paths, browse the new roots, then restore the old catalog and rebuild
the index from that selection. Verify rollback with the same queries.

### Reviewing constraint IRIs

Use a development build containing the `--selected` and `--output` options,
including the matching store registry. Work on an independent catalog copy
with the selected files and matching retained downloads beside each snapshot.
Use a new output path. Do not filter the review by acronym.

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.DeriveOntologyIriBackfill \
  "$COPY/catalog.sqlite" --selected --output "$REVIEW/identities.json"
python3 cedar-development/ops/artifacts/cedar_artifact_patch.py \
  --items 31 --catalog "$COPY/catalog.sqlite" --source-review "$REVIEW/identities.json" \
  --local-ontologies "$LOCAL_KEYS" --tree "$ARTIFACT_DIRECTORY"
```

Set `LOCAL_KEYS` to the target service’s effective comma-separated local source
keys. Keep reports private. Check the complete refusal list and publisher
evidence, including declarations the reader could not parse. The selected
review retains failures, unlike the strict single-release capture review.
Rule 31 checks the authority, case-sensitive acronym, content ID and download
hash. Floating references need agreement with the current catalog. An exact
pin requires its own reviewed release and matching frozen IRI. Preserve
declared `.owl` suffixes. Leave current-only sources, bound caches, value
sets, conflicting keys and shared IRIs untouched. Recount after any change
to a release, identity, artifact or local source list. Review the diff,
round-trip validation and rollback separately before authorizing writes.

### Qualifying codes when original imports are missing

Keep the ordinary offline backfill blocked for each affected snapshot. A later
capture of the same import IRI can serve as a comparison input only. Keep the
following experiment in a separate directory on independent copies.

1. Verify the root file hash, archive entry point, source key and document base.
   Record the selected release, the original mapping and the default lookup verdicts.
2. Enumerate explicit RDF literals for the source’s approved notation predicates.
   Compare the triples with OWLAPI offline, first with external imports refused
   and then with a separately identified set of verified comparison inputs.
   Record every import request. Investigate any difference before using a map.
3. Restrict subjects to concept IRIs present in the release. Report missing codes,
   multiple codes for one concept and codes shared by concepts. Keep ambiguous
   cases out of automatic conversion.
4. For BioPortal NCIT, ICD10CM and LOINC, run the development ingest tool
   below on an isolated catalog copy. The verified download must match the
   snapshot. NCIT uses its explicit `code` or `NHC0` literals in RDF/XML.
   ICD10CM and LOINC use `skos:notation` in Turtle. The only expected omitted
   import is Protégé for NCIT or SKOS for the other two. Check every map
   digest against the independent extraction. The new file retains the
   current mapping and records a separate map with the original file hash
   and omitted import. The command leaves the catalog unchanged.

   ```bash
   java -cp "$CP" org.metadatacenter.terms.ingest.DeclaredCodeMapJob \
     "$COPY/catalog.sqlite" "bioportal:$ACRONYM" "$CONTENT_ID" "$RAW" "$REVIEW/new.sqlite"
   ```

5. In a disposable test catalog, serve the new file for that exact content
   ID and call `POST /code-systems/resolve`. In `cedarToFhir` send the
   source system, acronym, `versionId` and `includeCodeMappings: true`
   without a term. Inspect `availableCodeMappings`, the row count, `current`
   and the origin `root-assertions-v1`. Record the returned mapping and its ID.
   For reverse conversion send the same source, `versionId`, `termIri` and
   `codeMapping` as either the ID or complete object. For an exact code lookup
   send `system`, `version`, `code` and `codeMapping` in `fhirToCedar`.
   Verify the term, notation and returned mapping in both directions.
   Ordinary text search uses the default index. It does not search an
   alternate code map. Compare default requests before and after, then test
   a wrong release, missing map, ambiguous code and unheld source.

This procedure qualifies a candidate for review. Do not attach the comparison
manifest to a historical observation, change a default mapping, or move a tag
as part of the experiment. For a proposed replacement release, compare removed
IRIs, membership, labels and obsolete flags against saved constraints and answers.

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
`review_required`. Every v1 identity remains resolvable. The commands shipped in `3.0.10` and are
verified on isolated copies, not yet run against staging or production.

Rehearse on a disposable copy of the entire store and a matching isolated Mongo restore. Build the
release classpath as in [Ingesting](#ingesting). Stop services and freeze all writers. Checkpoint
SQLite and check for pending WALs. Take a tested database backup and a full store backup including
raw files, manifests, every snapshot, and the index. Keep the originals offline. Supply the absolute
paths and verified isolated Mongo target below. Keep credentials out of logs. Use Bash with a
private backup root outside both stores.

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

Use the CLI with PyMongo, a local `mongod` for the disposable tests, and Python 3.10 or newer.
Reconcile `templates`, `template-elements`, `template-fields`, `template-instances`, and
`value-constraints` counts against the database backup, including published versions. Require five
collection UUIDs and a nonempty inventory. Verify any zero count independently. Use `before.json` to
identify every pinned source. Unmapped pins are expected before conversion. Investigate unscoped,
ambiguous, and conflicting identities and reconcile caches with definitions. Retain baseline tags,
historical selectors, and file checksums.

Before running any cutover or cleanup, verify catalog reference accounting (`--prune-orphans`
dry-run). Routine `catalog.sqlite.refresh/` directories are ignored without disabling protection
for sibling and `backups/` catalogs; reconcile every reported file before considering deletion and
never delete files merely to make verification pass.

**1. Re-ingest COGAT and the sources whose extraction fetches imports.** These run first so that the
release each source serves carries its document base and its archived imports. Run after the
cutover, a re-ingest of unchanged content would find the cutover copy under the same identity and
keep it, without the capture. A re-ingest of unchanged content run first has the identity the
cutover computes, and the cutover pairs the old release with it instead of copying (flagging any
reused destination whose `fileHash`, notation-map state, or frozen IRI differs as
`review_required`). The re-ingests need network access and the BioPortal key.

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

Check the census digest and exclusions against the inputs. The earlier count is host-specific. Check
successful events, archived imports, and tags against the approved submissions, including COGAT.
Missing raw input, a failed event, or an incomplete capture stops the run.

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

**2. Convert the required sources.** Combine the historical pin inventory and the re-ingest list,
including COGAT, in `$RUN/all-sources.txt`. Use one held `SYSTEM:ACRONYM` per line. Check that this
list covers every historical pin. The second pass covers every latest. Earlier space estimates were
10.5 GB for latest and 54.9 GB for full history.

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

Stop on any failure. Earlier successful pairs may already be committed. A differing registered copy
is held for review and cannot advance `latest`. Check every retained v1 tag. Compare both scopes
with the inventory, including every historical release of a source whose latest moved during
re-ingestion. Verify the v1 and v2 identities, auxiliary rows, map archives, source IRI, and file
provenance. Review every `review_required` pair separately. A workstation identifier requires an
identifier migration. Compare the before and after `version_tag` tables explicitly. A workstation
IRI warning can appear even when the conversion advanced a tag on the copy. Keep the copy isolated
until the identifier changes have been reviewed.

**3. Freeze every release's source identity.** Run it dry, then with `--apply`. On a copy of the
workstation's catalog it froze 5,479 of 5,827 releases and left 348 whose source has no IRI yet.

```bash
java -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" --freeze-snapshot-identities
java -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" --freeze-snapshot-identities --apply
```

**4. Backfill notations on the served releases.** Verify each intended v2 tag first. After
reassigning a legacy source, retain the verified raw input in its source-qualified directory on the
ingest machine. For example, a legacy `snapshots/EPA-PFAS/raw` download belongs under
`snapshots/epa/EPA-PFAS/raw` for replay. Check the uncompressed digest against `file_hash` for
gzip-wrapped legacy inputs. Keep the original. Both search and roots allowlists must include
`epa:EPA-PFAS` for the qualified key. Test a saved member and an absent pin through the running
server, since a catalog lookup alone does not exercise the allowlists. Raw backfills preflight every
target read-only before opening a writer, refuse missing/damaged files and unarchived imports
without mutating rows or markers, and exit non-zero on any failure. A copy keeps its original's
completion markers, so a release already filled is skipped.

```bash
java -Xmx10g -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" \
    --backfill-notations-from-raw --current-only
```

**5. Verify and rebuild the index.** Deep verification must be clean (`0` failures, `0` hash
mismatches, `0` notation-map mismatches, `0` unresolvable `latest`, `0` unexpected orphans). The
index lists each source's `latest`, which the cutover moved, so rebuild it whole before search
offers the v2 identities.

```bash
java -Xmx10g -cp "$CP" $JOB "$STORE/catalog.sqlite" "$STORE/snapshots" --verify --deep
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    "$STORE/catalog.sqlite" "$STORE/search-index.sqlite" --force
```

**6. Revalidate conversion and inventory before artifact writes.** Source freezing or notation
backfill can change a verification receipt. Regenerate both mappings on the final files, review
differences against the earlier pass, and verify the tags still match the rebuilt index. Rebuild
again if any tag moved. Keep catalog and snapshots frozen from this point.

```bash
cutover_scope verified-all --all-releases "${ALL[@]}"
cutover_scope verified-latest
MAPS=(--mapping "$RUN/verified-all.json" --mapping "$RUN/verified-latest.json")
"${PINS[@]}" "${MAPS[@]}" --strict --json "$RUN/inventory.json"
```

The tool joins on `(sourceSystem, acronym, oldVersionId)` and refuses conflicts, missing pairs, and
stale file receipts. Reconcile both mapping sets, collection counts, and every category in
`inventory.json`. Resolve `review_required`, `workstation_term_iri`, `malformed_pin`, `unmapped`,
`unscoped_pin`, `ambiguous_source_iri`, and `source_iri_conflict` before proceeding. A blocker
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
journal as private data. It stores the plan, exact pre-images, expected post-images, and progress.
Recover any interrupted pass before retrying. A second journal cannot restore the first pass.
Reopen staging to controlled validation only after reconciliation.

**7. Deployed staging gate (required before production approval).** With authorization, deploy the
tested services on staging, confirm binary versions, and validate the migrated copy:

1. Run `cedarcli test e2e` against the deployed stack.
2. Verify that both a retained v1 pin and its rewritten `newVersionId` resolve to the same concepts,
   labels, edges, and properties, and that an absent exact pin, `"latest"` object pin, unknown
   `codeMapping`, and conflicting `sourceIri` fail closed across terminology and resource endpoints.
3. Run targeted persisted replay: verify a submitted code via
   `POST /value-constraints/{id}/validate-term`, record `resolution.codeMapping`, change the
   notation map on an isolated staging fixture, and show the saved mapping still reproduces the
   original verdict. Test both ID and complete object. Require a negative control with a mapping the
   server does not hold.
4. On each target, verify catalog and index compatibility with the installed binaries.
   Run `--verify --deep` on an isolated consistent copy. Compare the selected manifest,
   source systems, index health and existing pinned `version_id` lookups. Verify AgroPortal,
   EcoPortal and EPA under their own source keys. Check that the local allowlist covers
   the FHIR CodeSystems being served.
5. Test exact notation lookup for `E11.9`, `LA10-4` and `CHEBI:102166` in the intended
   releases. Check `/search/hierarchy`, `GET /code-systems` and `POST /code-systems/resolve`.
   Require a missing 64-character ID to remain unavailable. Compare with the
   [target store](#moving-the-store-to-another-host) before changing any production selection.

Keep production gated until all staging checks pass with zero unexplained discrepancies.

**Joint recovery rehearsal.** Keep services stopped and freeze all writes. Verify the original
backup checksums, all affected files, the database, and the journal before starting. If multiple
passes changed documents, reverse them in order from newest to oldest, restoring the original
catalog with the first pass. In the procedure above the repeat must have made zero changes.

```bash
"${PINS[@]}" --rollback --backup-dir "$RUN/journal" "${RECOVERY[@]}"
cmp "$CAT" "$RUN/before/catalog.sqlite"
```

The journal binds the observed Mongo hosts, database and collection UUIDs or the exact file-tree
root, mapping inputs, catalog, and backup. Stop on any changed or deleted document, target mismatch,
or invalid backup. Resolve drift and rerun the same recovery. The tool rejects `--force` to protect
later edits. Reconcile the restored BSON bytes and revisions with the independent backup. The
journal restores documents and catalog only.

Restore the full pre-run snapshot tree, including in-place enrichments and retained raw inputs, from
`$RUN/before`. Preserve the displaced files separately for investigation. Compare file checksums
and historical selectors, run `--verify --deep` and `--prune-orphans` in report mode, then rebuild
the search index with the command in step 5. Compare indexed source IDs, release IDs, counts, and
latest tags against the baseline. Recheck pins and saved answers before resuming traffic. Require a
successful recovery rehearsal on staging before authorizing production.

### Versioned Properties in Ontology Snapshots

Classes and properties belong to the same ontology release and the same snapshot SQLite file.
`ontology_property`, `property_literal`, and `property_parent` hold object, datatype, and annotation
properties, their literal annotations (including language-tagged labels and definitions), and every
asserted superproperty. Property hierarchy queries preserve multiple parents and terminate cycles.
Extraction reads the retained source itself; imports are not fetched from the network.
Turtle/NTriples inputs use two streaming passes to retain the property subgraph before OWLAPI
interprets it, avoiding loading all class annotations (MEDGEN expands to about 2.9 GB). RDF/XML uses
OWLAPI's native reader to preserve annotation whitespace; OBO and OWL/XML also use their native
parsers. Those formats can still need a large heap: corpus runs use `-Xmx24g` on a 64 GB
workstation, while smaller runs can use `-Xmx12g`. OWLAPI's automatic illegal-punning repair is
disabled, retaining asserted property kinds and avoiding expensive whole-signature repair.

For BIN submission 2 and DRMO submission 1, the streaming Turtle parser rejects a date-only version
literal and a malformed annotation respectively. On a parse error, the property extractor checks the
expanded file length and SHA-256 against those two reviewed documents before falling back to the
native OWL reader on the original bytes. A changed file gets no exception. To verify a retry,
compare classes, labels, definitions, hierarchy, property kinds, literals, and parents with the
previous snapshot; identical content keeps its version and adds a successful ingest event.

A snapshot's content hash includes its property content once extraction has been performed. An older
snapshot without property extraction retains its original identifier and remains readable by class
pins. The offline backfill copies its existing class data, adds properties, writes a new
content-addressed snapshot, and registers it alongside the original. It moves `latest` only when
`latest` still points at the snapshot being enriched. `snapshot_property_enrichment` in the catalog
records the old-to-new relationship so reruns resume. This creates an enriched representation of a
retained release, not a newly downloaded release; no separate property database or property-version
namespace is used.

Build the current ingest classpath as in [Ingesting](#ingesting), back up the catalog before a
corpus run, and keep original snapshots because existing class pins still name them:

```bash
# Report retained archives whose bytes match the catalog hash; no database writes.
java -Xmx12g -cp "$CP" org.metadatacenter.terms.ingest.PropertyBackfillJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" OBI RO
# Apply to these sources. Omit the acronym arguments to process every catalog snapshot.
java -Xmx12g -cp "$CP" org.metadatacenter.terms.ingest.PropertyBackfillJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" --apply OBI RO
```

The report distinguishes missing archives, successful enrichments, already-processed versions, and
failures. A hash mismatch never substitutes a fresh upstream download. The catalog may have merged
source submissions with identical class content before property extraction existed; the backfill can
associate properties only with the retained source hash that the catalog entry records. After
enrichment, rebuild the affected index slice (see
[Building and Rebuilding the Search Index](#building-and-rebuilding-the-search-index)); property
search tables live in the same derived `search-index.sqlite`. Future ingests extract properties
automatically before calculating the ontology version.

The local-only property API is unauthenticated, like version-aware class search, and never calls
BioPortal:

- `POST /properties/search` — `query`, optional `sources: [{sourceAcronym, versionId}]`, optional
  `kinds` (`object`, `datatype`, `annotation`), and `limit` / `offset`. Unscoped search uses the
  index; a scoped request reads the requested ontology snapshot. Matches are ranked by how well the
  label fits the query, then by its length. Every hit reports the ontology
  version that answered, including when the corpus index is behind the catalog, and the ontology's
  name as `sourceName` where the catalog holds one.
- `GET /properties?source_acronym=...&version_id=...&property_iri=...&kind=...` — one property with
  its literal annotations and parent IRIs. `version_id` is the same ontology version used for
  classes; omitted means `latest`.
- `GET /properties/hierarchy` — same parameters plus optional `limit` and `offset`; returns the
  selected property, its ancestor graph's nodes, and a page of direct children.
- `GET /properties/roots?source_acronym=...&version_id=...&kind=...` — optional `limit` and
  `offset`; returns a page of roots.
- `GET /properties/versions?source_acronym=...` — ontology releases with `propertiesAvailable`,
  distinguishing a pre-extraction version from one that contains zero properties.

Pages default to 100 properties and cap at 500; a larger `limit` returns HTTP 400 naming the range.
A missing release or property returns 404; a release whose properties were not extracted, an unbuilt
corpus property index, or an unconfigured local store returns 503; an unreadable snapshot returns
500 with a message and an `errorId` logged alongside the database exception.

## Ingesting

`IngestJob` ingests one ontology from BioPortal, an OBO PURL, a URL, or a specialized adapter;
`SearchIndexJob` rebuilds the cross-snapshot search index from the catalog. Both need a runtime
classpath generated by Maven and kept beside the store rather than in `/tmp` (which is swept). The
Maven-derived classpath includes OWLAPI's HTTP and JAXB dependencies; hand-assembled classpaths fail
with `NoClassDefFoundError` on import-heavy ontologies. Regenerate it after every terminology-server
version bump:

```bash
cd "$CEDAR_HOME/cedar-terminology-server"
mvn -q -pl cedar-terminology-server-ingest -am install -DskipTests
mvn -pl cedar-terminology-server-ingest dependency:build-classpath \
    -Dmdep.outputFile="$CEDAR_HOME/cedar-term/ingest-cp.txt" -DincludeScope=runtime
```

A missing classpath file leaves only the classes directory and makes every ingest fail immediately
on `NoClassDefFoundError`. The bulk drivers and `terminology_fixture.py` verify `ingest-cp.txt`
against `cedar-terminology-server/pom.xml` via `ops/terminology/ingest_classpath.py` before
starting.

```bash
CP="$CEDAR_HOME/cedar-terminology-server/cedar-terminology-server-ingest/target/classes:$(cat "$CEDAR_HOME/cedar-term/ingest-cp.txt")"
BIOPORTAL_API_KEY=$CEDAR_BIOPORTAL_API_KEY java -Xmx10g -cp "$CP" \
    org.metadatacenter.terms.ingest.IngestJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" "$CEDAR_HOME/cedar-term/snapshots" DOID
```

Common `IngestJob` flags:

- `--submission <id>` — ingest one named BioPortal submission without moving `latest`.
- `--all` — ingest every release a source offers.
- `--source obofoundry|url|epa-pfas` — draw from a source other than BioPortal.
- `--presentation <file.json>` — supply a `SourcePresentation` JSON profile for public resource
  links (see [Resource descriptions and public links](#resource-descriptions-and-public-links)).

**Fresh MONDO selection on development.** For a new BioPortal-keyed capture use `IngestJob
CATALOG SNAPSHOTS MONDO` with the default latest options. This downloads the full OWL edition
from [OBO Foundry](https://obofoundry.org/ontology/mondo.html) over HTTPS, records
`obofoundry` as the backend and checks for the exact declaration
`http://purl.obolibrary.org/obo/mondo.owl`. The root's dated version IRI supplies the release
date when available. Explicit provider choices, `--all` and specific submission requests retain
their provider semantics. Keep MONDO Simple pins resolvable in their original store. Review the
new identity and changed hierarchy before switching any existing installation.

**Choosing a publisher for a fresh catalog.** An unqualified latest request for
`MARC-LANGUAGES` uses [Library of Congress SKOS](https://id.loc.gov/vocabulary/languages.rdf)
with backend `loc`. Require its single declared language scheme
`http://id.loc.gov/vocabulary/languages`. For `VIVO` the same route uses
[tagged Core 1.8.0](https://github.com/vivo-ontologies/vivo-ontology/releases/tag/vivo-ontology-1.8.0)
with backend `vivo-core`. This is the reviewed tag. Check the Core declaration and
the file digest pinned in `IngestJob`. Review any replacement tag, digest, declaration
and branch changes together. An unqualified publisher-only batch such as
`IngestJob CATALOG SNAPSHOTS MARC-LANGUAGES VIVO` needs no BioPortal credentials.
These choices apply to the BioPortal source keys. Explicit providers, historical
submissions and other authorities keep their own routes. Direct submission numbers
are local to the provider. Preserve older observations and pins.

**Checking OWL import receipts.** Work on an isolated capture. Compare
`extraction_imports.requests` to `loaded` by requested document IRI, origin,
member where applicable and SHA-256. Investigate any mismatch. OWLAPI can merge
a direct anonymous leaf into the root and remove its import declaration. Accept
a merged row only with `verification=anonymous-leaf-v1`, the expected `mergedInto`
document IRI and matching evidence on a fresh offline extraction. The reader
requires verified bytes, a nonempty anonymous parse with no ontology annotations
or further imports, equal axiom sets on an independent parse and every axiom
present in the root. An unconfirmed document is reported in `missing`. Keep an
incomplete release out even if the best-effort capture succeeded. Verify the
originals, manifest, complete dependency closure, ownership and stored identity
separately before selecting it.

Ingest is idempotent on the content hash and refuses to overwrite a good snapshot with an empty
extraction, so a re-run costs only a download. A new version does not make older snapshots
disposable: pinned constraints can still reference them. Never delete snapshot rows or files merely
because `latest` moved; use the catalog-aware cleanup under
[Publication, interruption and cleanup](#publication-interruption-and-cleanup).

### Targeted EPA PFAS value sets

`EPA-PFAS` is a native EPA collection with `sourceSystem: "epa"` and canonical collection IRI
`https://metadatacenter.org/terminology/value-sets/epa-pfas`. It appears in the picker's **Value
sets** results. Choose either method list for an ordinary controlled-term field, or select both lists
on the same field to accept their union. Each selected list retains its own EPA SRS link in the
specification. Publishing the template freezes the sets to the current snapshot; the populated
instance keeps the chemical's CompTox IRI and label. The broader bridge-backed PFAS field remains
available.

The collection contains EPA Method 533, EPA Method 537.1, and their union. Membership comes from the
[EPA SRS method lists](https://cdxapps.epa.gov/oms-substance-registry-services/) (list IDs 477 and
475; a changed or renamed list requires review), not PFASSTRUCT, the broader CompTox drinking-water
list (which adds ammonium salts), or UCMR5 (which includes lithium).

With the ingest classpath built and the native profile sourced, run:

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.IngestJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" \
    "$CEDAR_HOME/cedar-term/snapshots" EPA-PFAS --source epa-pfas
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" \
    "$CEDAR_HOME/cedar-term/search-index.sqlite" --acronyms EPA-PFAS --force
cedarcli native restart microservice terminology
```

The adapter reads `CEDAR_COMP_TOX_API_KEY` from the profile and sends it only to CompTox; SRS
requests are unauthenticated. It verifies list identity and count, resolves each current CAS number
to exactly one CompTox DTXSID, checks populated SRS cross-references, and fetches chemical details
and synonyms in batches. Missing synonym records are tolerated; incomplete membership, missing
details, ambiguous identities, and conflicting cross-references fail the import before publication.

Every chemical keeps its canonical CompTox page as its IRI (for example
[PFOA](https://comptox.epa.gov/dashboard/chemical/details/DTXSID8031865)), which CEE links to in
read-only view and through the link-out button while editing. Search accepts names, retained
aliases, CAS numbers, and DTXSIDs within the selected set. Deleted CompTox synonyms, CompTox's
lower-quality `other` group, and inactive SRS names are excluded.

**Bridge registry on development builds.** For persistence set `compToxCacheFile`
in the bridge configuration to a private, writable file path outside the checkout.
Set `compToxRefreshHours` to a positive number for scheduled refreshes. Zero disables
scheduling and a positive interval requires the cache file. Test a successful load,
an unavailable provider, a restart with a verified cache and a failed refresh. Inspect
the CompTox health details independently of process health. Expect `ready` and
`servedFrom` (`live`, `cache` or `none`). Use `retrievedAt` for cache age. EPA supplies
no publication date through this mechanism. Bridge refreshes do not activate new
EPA-PFAS snapshots in the terminology catalog.

EPA's APIs serve current data rather than retrievable immutable releases. Each import archives the
exact key-free API response bodies and retrieval time under the usual raw content hash. The
normalized snapshot hash includes membership, labels, and all searchable names (opting into
all-names hashing without affecting BioPortal snapshot identities); timestamps and response ordering
do not affect it. An unchanged re-import preserves the version ID, while changed names or membership
produce a new version and keep old pins resolvable. Refresh is manual. EPA supplies neither a
declared release nor `released_at` (its synthetic submission selector `1` is an adapter detail, not
an EPA release number); `ingest_event` records each completed retrieval independently of the pin.
Both local allowlists must include `EPA-PFAS` and `epa:EPA-PFAS` on any host serving these sets; the
shared native profile includes them. A catalog that predates source ownership files the collection
under BioPortal. The snapshot records that it is EPA's, so a constraint naming `epa` still reaches
it. `--backfill-source-systems --apply` files it under `epa`.

### Bulk ingest drivers

Five scripts under `ops/terminology/` wrap `IngestJob` for bulk work, each writing a `results.tsv`
and continuing past individual failures:

| Script | Source and behavior |
| --- | --- |
| `backfill-releases.sh` | BioPortal: ingests named submission IDs one per line, for a short pre-planned list |
| `backfill-tail.sh` | BioPortal: queries each ontology on demand and skips submissions already catalogued, for lists of hundreds |
| `harvest-ols-ingest.sh` | EBI OLS: reads each ontology's `config.fileLocation` and ingests it |
| `harvest-obo-ingest.sh` | OBO Foundry: pulls each ontology's current release from its canonical PURL |
| `harvest-github-releases.sh` | GitHub: ingests an ontology's release history, one snapshot per release |

`harvest-github-releases.sh` takes a tab-separated plan naming, per ontology, the repository, an
asset filename regex, and the format:

```text
MEDGEN	monarch-initiative/medgen	^medgen\.ttl\.gz$	OWL
EDAM	edamontology/edamontology	^EDAM_[0-9.]+\.owl$	OWL
```

Check asset regexes with `--dry-run` before long runs, since projects rename assets across releases
(for example `EDAM_1.25.owl` vs newer unversioned names). Bound runs with `--max-releases` and
`--since` so weekly-releasing repositories do not queue hundreds of downloads. `GITHUB_TOKEN` raises
the GitHub API limit from 60 to 5,000 requests/hour.

`backfill-tail.sh` avoids an upfront thousand-call planning pass by querying BioPortal as it reaches
each ontology and skipping sources that have zero or one submission.

Before any bulk run, back up the catalog (`cp catalog.sqlite catalog.sqlite.bak-<what>-<date>`), and
rebuild the affected index slice afterward.

### Building and Rebuilding the Search Index

`SearchIndexJob` builds or updates `search-index.sqlite` from the catalog's `latest` snapshots.
Pinned searches read snapshots directly because the index holds only one current release per
ontology. Using the canonical `$CP` from [Ingesting](#ingesting):

```bash
# Full rebuild:
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" "$CEDAR_HOME/cedar-term/search-index.sqlite" --force

# Targeted slice rebuild (safe because the index is derived):
java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    "$CEDAR_HOME/cedar-term/catalog.sqlite" "$CEDAR_HOME/cedar-term/search-index.sqlite" \
    --acronyms DOID,NCIT --force
```

`--acronyms A,B` restricts work to named sources; `--force` reindexes unchanged version IDs.

**Transactional publication and parent canonicalization.** Each ontology's classes, names, FTS5
postings, properties, and version markers publish in one SQLite transaction: full-text postings are
deleted in a batch before old content rows are removed, then inserted in a batch (`INSERT ...
SELECT`) after new names exist. An interrupted update leaves the prior version usable and a retry
replaces it. An older snapshot without property extraction clears the prior release's property rows
instead of serving them under the new release. Each indexed term records its release's canonical
first direct parent by IRI (omitting implied genus edges) so search-row ancestry agrees with the
hierarchy tree. Rebuild an index whole if upgrading from a pre-canonical index.

**Label grouping tables.** On a new or older index, `SearchIndexJob` builds the label-grouping
tables after indexing, and SQLite triggers maintain each term's grouping key and ranking flags on
subsequent writes. A slice rebuild reuses existing grouping tables. New labels append folded text
after the preceding short key so they sort without renumbering existing labels; a full key refresh
is optional after heavy label churn. Server startup adds missing schema columns but does **not**
build the grouping tables. To add or refresh grouping keys on an existing index, run against a
private offline copy:

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.SearchIndexJob \
    --build-label-order "$STORE/search-index.sqlite.candidate"
```

Verify SQLite integrity, ontology versions, and response equivalence before atomically replacing the
index; keep the previous file for rollback and restart `terminology`.

**Required columns and SQL indexes.** Verify a search index carries the three current columns
(`term.definition`, `term.notation`, `name.ont` — query must print `3`) and all three SQL indexes
(`term_by_acronym`, `term_by_iri`, `name_by_term`):

```bash
sqlite3 -readonly "$CEDAR_HOME/cedar-term/search-index.sqlite" \
  "SELECT (SELECT count(*) FROM pragma_table_info('term') WHERE name = 'definition')
        + (SELECT count(*) FROM pragma_table_info('term') WHERE name = 'notation')
        + (SELECT count(*) FROM pragma_table_info('name') WHERE name = 'ont');"
sqlite3 -readonly "$CEDAR_HOME/cedar-term/search-index.sqlite" \
  "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='term';"
```

Without `term_by_iri`, corpus-wide searches scan every row in `term` twice per request. For an index
predating `term_by_iri`, add it with `terminology` stopped (takes a few seconds and ~0.8 GB):

```bash
sqlite3 "$CEDAR_HOME/cedar-term/search-index.sqlite" \
  "CREATE INDEX IF NOT EXISTS term_by_iri ON term(iri);"
```

### Index rebuild performance

Operating budget measured on a 16-CPU, 64 GiB workstation with Java 17, `-Xmx10g`, a 200 MB SQLite
cache, `journal_mode=DELETE`, and `synchronous=FULL` against ~1,266 current ontologies (15.3 million
terms, 44.6 million stored names, 247,000 properties; ~9.7 GB index):

| Operation | Typical time | Notes |
| --- | --- | --- |
| Full index rebuild (`SearchIndexJob --force`, batched postings) | ~8 min (481 s) | ~376 s snapshot read/publish, ~67 s FTS5 rebuild, ~38 s optimize/analyze; passes SQLite `quick_check` and FTS5 external-content integrity |
| Large slice replacement (3 ontologies: DOID/NCIT/CHEBI, 464K terms) | ~15–16 s | Replacement pass alone (excluding final global rebuild/optimize); keeps FTS5 consistent without a global rebuild |
| Label-grouping table build (`--build-label-order`) | ~46 s | ~727 MiB total (~396 MiB net growth over numeric keys); allow extra temporary disk space for sort and rollback journal |
| Per-ontology ingestion | ~300–530 classes/s | ~500–1,100 bytes on disk per class |

Batching FTS5 updates inside each ontology's transaction (`INSERT ... SELECT`) eliminates the 2.38×
penalty of per-name FTS triggers while preserving full crash durability (`DELETE` journaling and
`FULL` sync). Treat these workstation figures as budgeting guidance rather than a production-host
guarantee.

### Publication, interruption and cleanup

Run the read-only orphan check with the [current ingest classpath](#ingesting):

```bash
STORE="$CEDAR_HOME/cedar-term"
java -cp "$CP" org.metadatacenter.terms.ingest.IngestJob \
  "$STORE/catalog.sqlite" "$STORE/snapshots" --prune-orphans
```

The report separates files referenced by the selected catalog, files protected by other catalogs,
and files with no reference found. Both `--verify` and `--prune-orphans` inspect SQLite files
(`.sqlite`, `.sqlite3`, `.db`, and suffixed backups) beside the catalog and snapshot directory and
in each immediate `backups/` directory. All snapshot rows count, including untagged versions.
Relative paths resolve against both the catalog's location and the store roots so a relocated backup
still protects the files it needs. Add `--protect-catalog /path/to/file` once per additional catalog
outside those locations or with non-standard names. Unpack compressed backups separately and pass
them explicitly; automatic discovery cannot see offline copies.

Before passing `--apply`, review every reported path and stop catalog creation, relocation, and
replacement. Ingestion and property enrichment write a private `.sqlite.tmp` file, then publish and
register it under a SQLite writer reservation. `--prune-orphans --apply` acquires a writer
reservation on every participating catalog, rechecks references and the catalog file set under those
reservations, and opens each candidate snapshot read-only to confirm a readable `concept` table
before deleting anything. An unexpected database, unreadable catalog, unavailable reservation, or
changed catalog set aborts the cleanup; retry after the writer finishes or the catalog is restored.
Dry runs require no schema migration and delete nothing. Manual deletion bypasses all of these
protections.

**Interrupted writes (`SQLITE_READONLY_ROLLBACK`).** The serving process opens snapshots and the
search index read-only. If `SearchIndexJob` or an in-place backfill dies mid-write, it leaves a hot
rollback journal (`.sqlite-journal`) beside the database, and read-only connections cannot roll it
back — lookups against that file fail with `SQLITE_READONLY_ROLLBACK`. Rerun the interrupted job:
opening the file read-write rolls the journal back and completes the write. Catalog and index writes
roll back on unchecked exceptions as well as SQL failures. (A `.sqlite.tmp-journal` belongs to an
ingest's private staging file and does not affect served files.)

Deploy matching store and ingest libraries together, and finish or stop older ingest/index/cleanup
jobs before upgrading. Schema initialization drops legacy per-name full-text triggers in favor of
batched postings; never run an older index writer against a migrated index.

Run the focused publication correctness suite from `$CEDAR_HOME/cedar-terminology-server` with Java
17 and the native profile loaded (offline; uses temporary stores):

```bash
./mvnw -o -pl cedar-terminology-server-ingest -am test \
  -Dtest=TerminologyPublicationTest,SnapshotPruneConcurrencyTest,IndexRollbackMatrixTest,IndexPublicationMatrixTest \
  -Dsurefire.failIfNoSpecifiedTests=false
```

## Refresh, Promotion and Catalog Maintenance

### Server-managed release checks

The terminology server owns its release-check timer and staging worker. Both checking and ingestion
default to off. For native deployments, place a YAML overlay named `cedar-terminology.yml` beside
the configured catalog; an explicit `-Dcedar.config.terminology.policyFile=/absolute/path/to/file.yml`
on the Terminology JVM overrides it. Keep the policy, worker classpath, and staged files writable
only by trusted operators and the service account. Restart `terminology` to apply settings. Start
with checks alone:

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

For an initial discovery pass on a development machine with no overlay yet, copy
[cedar-terminology-discovery.yml](terminology/cedar-terminology-discovery.yml) beside the catalog as
`cedar-terminology.yml` (mode `0600`) and run `cedarcli native restart microservice terminology`. It
admits three checks per two-second tick while the initial queue drains while preserving normal
provider intervals for completed checks. Remove `checkEvery` after the initial pass to return to
five-minute sweeps. Leave ingestion disabled until release changes and transfer costs are reviewed.
Expect one entry in `checks` per routed source with a snapshot; compare the terminology and monitor
reports and inspect retry times for any failed check.

The server checks the union of local search and browse routes that have a current catalog snapshot.
One writer owns the lock in `<catalog filename>.refresh/` beside the catalog, and `state.sqlite`
persists last check, next check, failure count, and result per source. A changed version or
provenance invalidates the previous result. Failed checks retry after one hour, doubling up to one
day or the configured interval, whichever is shorter. A slow publisher occupies one worker while
other sources continue within concurrency and queue limits; a queued or running source cannot be
submitted twice. Run one scheduler per store and pause it before offline catalog work (the writer
lock coordinates scheduler instances only).

Provider-check behavior:

- **BioPortal:** requires the newest parsed (`RDF`) and indexed (`INDEXED`) submissions to agree.
  Inspect Monitoring for missing local provenance, processing errors, or submission mismatches.
- **GitHub:** uses GitHub's SHA-256 for an exact latest release asset when present.
- **Zenodo:** verifies the retained local archive against its catalog SHA-256 and compares length
  and transport checksum with the completed deposit; a mismatch, missing evidence, or unavailable
  metadata falls back to streaming the complete publisher file (which can use significant
  bandwidth). Staging always verifies downloaded bytes before acceptance.
- **OBO / reviewed URLs:** `refresh-sources.properties` in the core module records reviewed URLs and
  acronym aliases; OBO defaults to the lowercase acronym PURL.
- **EPA-PFAS:** requires the specialized ingest worker and CompTox API key to compare normalized
  content.
- Sources without a usable adapter report `Unsupported`. A changed file can be older than the local
  snapshot; always review dates and provenance before approving.

**Monitoring → Terminology → Inventory** keeps local health separate from upstream status. Use
**Show** to filter changes or failed/unverified checks, then open a source for UTC timestamps and
details. `GET /terminology-report` includes `refreshEnabled` and `checks` keyed by acronym;
**Reload** reads the current check map alongside the cached inventory without initiating ingestion.

**Review changed releases before widening staging.** When an earlier batch retained a working
catalog, raw archives, snapshots, and per-source checks, compare them with current server decisions
from `cedar-development`:

```bash
python3 ops/terminology/cedar_refresh_review.py --catalog "$catalog" \
  --candidate "$batch/store/work.sqlite" --checks "$batch/checks" --output "$batch/review.json"
```

The report binds each source to its served version and exact BioPortal submission or publisher
digest, rechecks file hashes, and counts losses before carrying forward recorded review reasons.
Missing or mismatched evidence yields an unverified row and exits non-zero. The report never
approves a release.

**Staging.** Build the current Java modules with `cedarcli build java`. With Java 21 and the native
profile loaded, generate an absolute classpath file for the isolated worker (must come from the same
build as the server) and verify it offline with `RefreshLifecycleGate.java`:

```bash
cd "$CEDAR_HOME/cedar-terminology-server"
work=$(mktemp -d)
./mvnw -pl cedar-terminology-server-ingest dependency:build-classpath -DincludeScope=runtime -Dmdep.outputFile="$work/deps"
printf '%s:%s\n' "$PWD/cedar-terminology-server-ingest/target/classes" "$(cat "$work/deps")" > "$work/worker.cp"
server=$(find "$PWD/cedar-terminology-server-application/target" -name 'cedar-terminology-server-application-*.jar' -print -quit)
java -cp "$server:$(cat "$work/worker.cp")" "$CEDAR_HOME/cedar-development/ops/terminology/RefreshLifecycleGate.java" "$work" "$work/worker.cp"
```

The gate starts a loopback provider in a temporary store, changes its version, verifies refusal of a
wrong approval, and checks the approved switch, historical pin, and search marker on restart.
Install the verified classpath file at a stable absolute path and add `ingestion:` to the overlay:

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

`stageOnly` restricts staging to listed acronyms while discovery continues across all routed
sources; omitting or emptying it allows all routed sources. Approvals outside a nonempty `stageOnly`
list fail configuration validation. After a pilot, clear approvals, set `ingestion.enabled: false`,
and restart `terminology`; saved checks and staged evidence remain intact.

**Storage and retention.** Default staging limits are 16 GiB across candidates with 4 GiB reserved
free (the pilot example above uses 1 GiB / 8 GiB). The server checks free space and logical sizes
before launch, every 250 ms during staging, and before retaining a candidate. A
`StagingLimitExceeded` failure leaves existing candidates intact; use filesystem quotas when hard
limits on transient writes are needed. Failed or timed-out jobs discard their private work, and
marked `.pending-*` directories older than `abandonedAfterDays` expire only once the recorded worker
PID is gone. Completed candidates (including approved and superseded ones) are never deleted
automatically; to retire evidence, pause ingestion, confirm the candidate is unreferenced by the
policy, checks, and all catalogs, archive it outside `candidates/`, and then free space. Never prune
served or pinned files.

One child JVM at a time builds a private candidate catalog, snapshots, raw archive, and index under
`<catalog filename>.refresh/candidates/`. Automated checks cover normalized identity, class counts,
indexed labels, identifiers, properties, definition loss, full hierarchy loss, ontology IRI, and
license. OWLAPI parse-error placeholder identifiers require review even when the candidate hash
matches the current version (placeholder numbers can vary across parses of identical bytes). A
changed validation revision invalidates earlier Ready results and approvals. Review holds cannot be
approved through the automated policy; follow the
[searchable-release workflow](#searchable-release-refresh-workflow) for held releases. Automated
checks do not replace semantic review, template-target checks, or upstream license review.

**Activation.** Inspect the Ready directory named by the approval ID, verifying provenance,
constraint compatibility, and storage headroom. Back up `catalog.sqlite` and `search-index.sqlite`
together. Set `ingestion.approvals` to map the exact acronym to the quoted 64-character approval ID
shown in Monitoring (distinct from the candidate version hash), keep checking and staging enabled,
and restart the single writer. Verify current/indexed versions and history, then remove the approval
from the policy. A mismatched ID cannot select another candidate. The worker checks the fingerprint
against the prior version and staged files and commits catalog and index in one SQLite transaction
(both require `DELETE` journaling and `FULL` sync). Failure leaves the previous tag and index
intact; if an interrupted attempt leaves unreferenced files, keep them until ownership is checked.
To roll back an activated release, stop `terminology`, restore the backed-up catalog/index pair
together, remove approvals, and restart.

### Searchable-release refresh workflow

**BioPortal is not canonical.** It is evidence of legacy CEDAR behavior and one distribution channel
among several. A difference alone is not a defect. Diagnose differences against retained source
bytes, publisher identity and version, extraction rules, and actual CEDAR lookup, selection, and
membership behavior. Never downgrade richer, correct content, reproduce inconsistent provider
counts, invent aliases, or discard historical identifiers merely to match BioPortal.

**Select searchable submissions, not upload-only ones.** BioPortal's class API resolves the latest
parsed (`RDF`) submission, not a newer `UPLOADED`-only submission (which returns 404 on class
lookups even when it carries the same declared version string). `cedar_catalog_freshness.py` records
latest uploaded, parsed, and indexed submission IDs separately and selects a compatibility target
only when the latest parsed and `INDEXED` IDs agree. Missing status, parsing/label/search-index
errors, or graph/index disagreement require review; `ERROR_DIFF` and `ERROR_ANNOTATOR` are recorded
as warnings because those jobs are separate from class search. Matching submission IDs never proves
extraction correctness on its own.

`ops/terminology/cedar_refresh_batch.py` runs batch refreshes in three phases (source the native
profile before running scripts outside `cedarcli`):

Work only on a disposable copy of the entire store. A separate candidate catalog
shares its snapshot directory with the local baseline. Reobserving held content
can archive a new notation map in that directory. Preserve the untouched original
and compare every reused file, event mapping and import before promotion.

In the development tools, the freshness audit uses bare and `bioportal:` selections
and binds each tag and event to the BioPortal source. The batch plan records only
an acronym. A foreign or shared acronym is held as `ambiguous_source_system`, even
with `--include-reviewed`. Recheck older plans before resuming or bundling. Keep the
current distributions and EPA in their own refresh paths. The bundle compares
latest tags across all authorities, including newly added tags.

1. **`plan`** — reads a `cedar_catalog_freshness.py` searchable-release audit, records exact
   submission IDs and baseline snapshot identities/hashes, and lists excluded sources.
   `--include-reviewed <ACRONYM>` opts in an explicitly investigated other-provider comparison (not
   a blanket override).
   Pass `--stored-targets /path/to/stored-target-checks.json` (a JSON array of records such as
   `{"acronym":"HL7","iri":"urn:example:target","present":true}` measured against the baseline) to
   freeze every previously resolving CEDAR constraint target per exact acronym. A lost target holds
   the release under `lostConstraintTargets`, and `bundle` recomputes the intersection and refuses
   the loss even if upstream confirms retirement — resolve affected fields and re-measure the
   baseline before replanning (`present: false` rows are pre-existing gaps).
2. **`run --apply`** — copies the baseline to a separately named candidate catalog (refusing
   `catalog.sqlite` or the baseline itself). Each ingest passes `--submission ID`, leaving `latest`
   untouched until the gate passes. Every attempt must record a new successful `ingest` event for
   the exact source and submission with ordered start/retrieval/completion timestamps, even when the
   content hash is unchanged. Resume skips completed sources; failed or held sources require
   investigation and a separate retry plan. If a candidate is held, the tool restores its source
   display/identity metadata as well (since an explicit-submission ingest can update `ontology_source`
   even without moving `latest`).
3. **`bundle`** — refuses unfinished batches, verifies historical snapshot rows, old files,
   non-latest tags, and held sources remain untouched, and recomputes content retention directly
   from hash-verified snapshots rather than trusting cached status. It exports only validated
   snapshot/provenance/source rows and exact snapshot/raw bytes plus a checksum manifest and
   excluded-source list, never a wholesale replacement catalog. Carry the selected event ID and
   original timestamp strings through promotion even when a snapshot already exists, preserving its
   first-observed date.

```bash
python3 ops/terminology/cedar_refresh_batch.py plan \
  --audit "$REPORT/searchable-freshness.json" --catalog "$STORE/catalog-refresh-baseline.sqlite" \
  --output "$REPORT/refresh-plan.json"
# Compile ops/terminology/RefreshSnapshotGate.java against the current packaged terminology jar into $GATE_CLASSES.
python3 ops/terminology/cedar_refresh_batch.py run --apply \
  --plan "$REPORT/refresh-plan.json" --candidate "$STORE/catalog-refresh-work.sqlite" \
  --output "$REPORT/run" --classpath "$STORE/ingest-cp.txt" \
  --ingest-classes "$CEDAR_HOME/cedar-terminology-server/cedar-terminology-server-ingest/target/classes" \
  --server-jar "$SERVER_JAR" --gate-classes "$GATE_CLASSES"
python3 ops/terminology/cedar_refresh_batch.py bundle \
  --plan "$REPORT/refresh-plan.json" --state "$REPORT/run/state.json" --output "$REPORT/bundle"
```

**Per-source gates and exception rules:**

- **Content and service gate:** checks SQLite integrity, immutable content hash, nonempty classes,
  nonblank labels (unchanged snapshot bytes keep a visible pre-existing-quality warning), retained
  definitions, up to 20 removed identifiers against current BioPortal, and five deterministic
  active-term probes (class lookup, ontology membership, exact IRI, and preferred-label recall)
  through the packaged terminology service. A surviving removed identifier, an HTTP/rate-limit
  failure, more than 20 removals, a failed probe, or a hierarchy-edge decline greater than 25% holds
  the candidate (`bundle` rechecks the edge guard). The default per-source timeout is 600 s; failure
  leaves the previous `latest` tag intact.
- **Reviewed content-loss exceptions:** `bundle` accepts a held archive, hierarchy, or content-loss
  exception only with a checksum-bound review record naming the exact acronym, baseline and
  candidate snapshot versions, snapshot file hashes, and raw download hashes, with all referenced
  evidence files matching their recorded digests. `run` never approves exceptions automatically.
- **Definition policy:** CEDAR deliberately excludes `rdfs:comment` from captured definitions; do
  not silently broaden extraction to match BioPortal's comment fallback. An accepted definition loss
  requires exact source-annotation and current BioPortal API evidence plus a passing positive
  definition control.
- **Multi-file ontology ZIPs:** `Submission.masterFileName` passes BioPortal's declared root into
  `OntologyArchive`, which preserves the ZIP tree and resolves bundled imports via XML catalogs,
  ontology header IRIs, and unambiguous filenames while refusing ambiguous roots, unsafe member
  paths, and targets outside the archive. New snapshots record `archive_master_file` in metadata for
  offline backfill; older multi-document archives without it require explicit review rather than
  guessing the largest member. OBO-import detection streams the source rather than buffering
  gigabyte files in memory.
- **BioPortal downloads:** require a complete HTTP 200 response staged in the destination directory
  and replaced atomically. BioPortal range endpoints can return HTTP 206 containing JSON range
  metadata instead of file bytes — never concatenate range responses onto an interrupted download.
- **Acronym collisions:** matching an acronym does not establish source identity. Never turn a
  same-acronym ontology change into an implicit rename; resolve per-version identity under
  [Reviewing source identifiers](#reviewing-source-identifiers) before promoting.

### Verified snapshot promotion: local → staging → production

Prepare and verify refresh candidates locally, then promote the checked bundle to staging before
requesting production authorization. **Never replace a deployment's entire catalog with the
workstation catalog:**

1. Derive the candidate from the target deployment's own catalog baseline, requiring every selected
   `latest` tag to match the bundle manifest's `baselineVersions` (stop and reconcile if any
   baseline moved).
2. Merge only the approved snapshot, source, and provenance rows, moving only the selected `latest`
   tags while preserving every prior snapshot row, snapshot file, and non-latest tag.
3. Copy the exact checked snapshot bytes, rebuild only the corresponding slice on a copy of the
   deployment's `search-index.sqlite`, and verify checksums, historical pins, exact-name recall,
   definitions, membership, and removed-IRI checks.
4. Stop `terminology`, swap the verified catalog and index on the same filesystem while retaining
   rollback copies, restart `terminology`, and run the live read-only acceptance gates below.
5. Promote the same checked snapshot bytes and manifest to production only after staging acceptance
   and explicit production authorization.

**Read-only deployment verification tools** (all keep API keys in request headers and never write
artifacts or mutate deployments):

- **Runtime compatibility smoke (`cedar_picker_compatibility.py`)** — verifies exact IRI/CURIE and
  synonym ranking, definitions, stable pagination, historical pins, missing-vs-empty branches,
  unpinned BioPortal retrieval, and legacy NCBITAXON fallback. An omitted branch operator defaults
  to `is-a` (including the root, so a leaf returns itself); use `descendant-of` to test an empty
  leaf page and distinguish it from HTTP 404 on a missing root:

  ```bash
  python3 ops/terminology/cedar_picker_compatibility.py \
    --key-file ~/.cedar-staging-key \
    --output "$REPORT/staging-compatibility.json"
  ```

- **Paired legacy UI comparison matrix (`cedar_picker_matrix.py`)** — compares two deployments across
  35 paired searches covering authoring (`scope=classes`), metadata-entry autocomplete
  (`suggest=true`), and catalog-freshness targets with paired class lookups and `POST /bioportal/validate-term` membership checks. Use
  `--section authoring|autocomplete|freshness` to run one subset. Count and rank differences are
  diagnostic; HTTP failures, lost known targets, exact preferred-label results lost or demoted past
  top 10, missing definitions on shared leaders, failed freshness membership, and changed fallback
  ordering fail under `--fail-on-regression`:

  ```bash
  python3 ops/terminology/cedar_picker_matrix.py --fail-on-regression \
    --output "$REPORT/picker-matrix.json"
  ```

- **Production constraint target gate (`cedar_constraint_gate.py`)** — resolves every distinct
  class, branch, ontology and value-set target from a production usage matrix on both deployments. One-sided server or network errors are
  classified as `unavailable` for review. Refuses an existing output file so prior evidence is never
  overwritten:

  ```bash
  python3 ops/terminology/cedar_constraint_gate.py \
    --matrix "$REPORT/production-usage-matrix.jsonl" \
    --output "$REPORT/constraint-gate.jsonl"
  ```

**Sources kept on BioPortal.** The shared profile [`bin/util/set-env-generic.sh`](../bin/util/set-env-generic.sh)
keeps three groups outside the local allowlists:

- **UMLS-licensed sources:** `SNOMEDCT`, `MEDDRA`, `RCD`, `ICPC2P` (cannot be held or pinned locally).
- **`NCBITAXON`:** excluded until BioPortal legacy IRIs (`http://purl.bioontology.org/ontology/NCBITAXON/…`)
  and OBO IRIs (`http://purl.obolibrary.org/obo/NCBITaxon_…`) are served compatibly across lookup,
  branch expansion, tree browsing, and membership.
- **Six import/root-dependent BioPortal sources:** `CCONT`, `CHEAR`, `COGAT`, `DINTO`, `HHEARP`,
  and `NDDO` (deferred pending import-only target and COGAT base-URI resolution).

Keep routing exclusions consistent across search, browse, class lookup, expansion, and membership.
Removing a source from global allowlists also blocks explicit local pins for that source; verify
pin impact before changing allowlists.

### Reviewing source identifiers

The read-only `DeriveOntologyIriBackfill` review flow below requires `3.0.11` or later. **The `3.0.10` `DeriveOntologyIriBackfill` writes to its input** —
confirm the jar revision before running. Keep capture, candidate, and served stores separate, and
never serve a capture catalog directly.

1. Review the **complete fresh capture** with one current release per source, retained originals,
   and matching snapshot files. Run with the ingest classpath and matching store jar (which supplies
   the same registry the code-system service reads):

   ```bash
   java -cp "$CP" org.metadatacenter.terms.ingest.DeriveOntologyIriBackfill \
     "$CAPTURE/catalog.sqlite" > "$REPORT/source-ownership.json"
   ```

   The command reads the catalog and verifies and expands retained archives in temporary storage,
   failing on missing evidence or multiple releases. Optional source keys filter output only. Check
   command exit status and complete JSON before using any row. Functional and Manchester Syntax use
   native OWLAPI readers with imports disabled. Compare the full list against the prior review and
   keep any previously observed competing claim open if the new reader cannot parse its root.
2. Match each claim's authority, acronym, version, and file hash to the intended release. Inspect
   its declaration, proposed IRI, reason, and competing sources; review any name that looks local,
   provisional, or unrelated to the publisher. A null IRI excludes the release; a non-null IRI
   answers only the ownership question (verify publisher, archived imports, and offline reproduction
   separately, retaining all failures including contradictory retries).
3. Assemble a separate candidate with **only** the reviewed releases. Confirm every selected
   identity matches the review, freeze once (`--freeze-snapshot-identities --apply`), verify every
   selected release has the expected frozen row, and confirm a second pass proposes no changes.
   Compare current and exact lookups with a valid term and a deliberately wrong source IRI, exercise
   both directions of the code-system registry (including aliases), run `--verify --deep`, rebuild
   the index from the selection, and compare all source keys, release IDs, and term counts before
   staging.
4. For a catalog with history, run `IriDeconfliction CATALOG` to report shared current or frozen
   identifiers per authority (it refuses `--apply`). Preserve established bindings and use the
   reviewed per-version repair below for a real identity change; never copy a fresh decision over a
   previously published pin.

An `approvedBinding` decision reserves an exact source declaration for one key within its
authority. Verify the publisher distribution and the exact case of the key, including `FBbi`.
A competing key remains unavailable even when the owner is absent. A missing or changed
declaration still needs review. This decision confers no FHIR alias or code prefix.

The development reader tolerates an unused relative Turtle prefix and rejects statements that
depend on its diagnostic base. Repeated XML namespace entities have a bounded allowance only
for a complete, restricted internal subset. Leave parser limits in place. If a root still fails,
retain the failure and any earlier claims for the next review.

Ingest reads the root declaration independently of the dominant term namespace. A fresh
single-release claim stays provisional until reviewed and frozen; a competing unregistered claim
withdraws matching unfrozen provisional assignments while leaving evidence in the capture. A
previously frozen identity survives a new claimant. The refresh path rechecks proposed IRI, current
source, and prior release (including peer aliases) at activation, and all admission checks still
apply to equal-content refreshes.

`IngestJob CATALOG SNAPSHOTS --backfill-header-iri` can populate an absent current binding in a
single-release capture (inspecting all peers before filtering targets, leaving snapshot files
untouched, and writing the catalog). Always run the read-only review above first, and never use
`--backfill-header-iri` to alter an established binding.

**Per-version identity repair (`snapshot_identity`).** When one acronym genuinely maps to different
ontologies across historical releases, `snapshot_identity(acronym,version_id,name,iri,raw_namespace)`
stores the reviewed identity per version. Versioned search, ontology-name matching, resource
descriptions, and membership checks read the resolved version's identity while catalogs without the
table remain readable and unreviewed versions fall back to the current source.
`promoteReviewedIdentity` requires an unchanged `latest` version and complete historical coverage,
rejects conflicting recorded identities, and atomically updates identities, current source metadata,
and `latest` while preserving all snapshots and pins. An ordinary cross-provider ingest cannot
automatically promote a different canonical ontology IRI, and an explicit candidate ingest cannot
rename the currently served source.

Compile `ops/terminology/RepairSourceIdentity.java` and `ops/terminology/SourceIdentityGate.java`
against the verified packaged terminology jar, then run dry-run, apply, gate, and independent
retention verification against the target deployment's own baseline:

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

The dry run verifies the baseline, every snapshot's bytes/provider/namespace, and retained evidence.
`--apply` writes a new candidate catalog beside the baseline (refusing `catalog.sqlite` or an
existing candidate) and never rewrites snapshot files. `cedar_identity_retention.py` compares every
catalog table against the deployment's own baseline and permits only the reviewed source metadata,
`latest` tags, and per-version identities, rejecting collateral edits or incomplete reviews. Rebuild
the affected index slice before deploying.

### Restoring provenance from a catalog backup

Match a historical catalog backup to the current catalog by `(acronym, version_id)`, and verify the
normalized content hash of each current snapshot before restoring any metadata. Require agreement on
the catalog's class count, edge count, hierarchy status, and license tier. Extractor-reported counts
can differ from normalized table counts; retain the recorded counts and use the content hash as the
identity check. Verify retained download bytes against their recorded raw hashes: decompress
archives stored as `.gz`, and hash `.raw` files exactly as downloaded.

Restore original snapshot provenance from the evidenced earlier row — declared version, release
date, first ingest time, format, raw hash, backend, submission selector, and source date — while
keeping the current file path, content hash, and content counts untouched. A later property-enriched
snapshot is a distinct version: correct its inherited source metadata only when its lineage and
identical raw-file hash establish the connection, retaining its own creation time, raw hash, and
content identity. A different archive never establishes the same upstream release metadata merely
because the earlier class graph matched.

Apply provenance repairs under the catalog writer reservation in a single transaction alongside the
corresponding `legacy` audit inserts, refusing any row whose current state differs from the planned
before-state so repeated runs are no-ops. Keep the pre-repair catalog backup and repair plan beside
the store backup; a plan belongs solely to the catalog it was verified against and must never be
reused on another deployment.

### One-Time Catalog Conversions

Two legacy repair jobs in the ingest module plus a catalog foreign-key integrity check bring older
catalogs up to current rules. All read only local files, download nothing, and run with the
classpath from [Ingesting](#ingesting). Back up `catalog.sqlite` before applying any conversion.

**1. `ContentHashCutover`** — migrates pre-2026-07-30 snapshots whose `version_id` was the raw
download hash to normalized content-hash identities. Uploads whose bytes differed but whose
normalized content is identical merge into one snapshot (preferring the row `latest` points at) and
remove duplicate rows and files; the download hash remains in `file_hash`. Reports by default and
writes only under `--apply` (merges cannot be undone). On an already-converted catalog, the report
shows zero changes:

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.ContentHashCutover "$CEDAR_HOME/cedar-term/catalog.sqlite"
java -cp "$CP" org.metadatacenter.terms.ingest.ContentHashCutover "$CEDAR_HOME/cedar-term/catalog.sqlite" --apply
```

**2. `PropertyConceptRepairJob`** — removes concepts declared as properties from pre-2026-12-09
relation/SKOS snapshots (where any subject carrying `skos:prefLabel`, such as metadata fields in
HRAVS, was extracted as a root concept). Reads declared properties from the retained download
matching the `latest` snapshot's `file_hash` and writes a new content-addressed copy without those
concepts (promoting any kept concept whose only parent was removed to a root), cross-checking
against current re-extraction and failing if an otherwise identical re-extraction disagrees on
identifier or roots. Reports by default; `--apply` registers the new snapshot, moves `latest` if
still pointing at the replaced version, records a `reextract` event, and preserves earlier
snapshots. Rebuild the search index slice for the repaired acronyms afterward:

```bash
java -Xmx14g -cp "$CP" org.metadatacenter.terms.ingest.PropertyConceptRepairJob "$CEDAR_HOME/cedar-term/catalog.sqlite" HRAVS GDMT
java -Xmx14g -cp "$CP" org.metadatacenter.terms.ingest.PropertyConceptRepairJob "$CEDAR_HOME/cedar-term/catalog.sqlite" --apply HRAVS GDMT
```

**3. Catalog tag foreign-key integrity.** A `version_tag` references a snapshot by both acronym and
`version_id`. Schema initialization transactionally migrates legacy single-column `version_id`
foreign keys to the composite foreign key without altering tag rows, custom indexes, or triggers,
refusing invalid references rather than dropping them. `CatalogStore.setTag` also enforces the
scoped target even when SQLite foreign-key enforcement is off. Confirm integrity (clean check prints
no rows):

```bash
sqlite3 -readonly "$CEDAR_HOME/cedar-term/catalog.sqlite" 'PRAGMA foreign_key_check;'
```

## Preparing GAZ and HHEARVS for unversioned service

Only these two reviewed distributions are eligible. Both require explicit activation. The
ordinary BioPortal keys still identify historical pins. A different provider, a failed
download or a missing version never authorizes substitution. Before activation, verify
serving rights for the actual files, inventory live uses and bound caches, and retain
the input receipts, extraction settings, import results and archived answers privately.
See [outstanding coverage questions](TERMINOLOGY-ROADMAP.md#unversioned-sources).

1. Build the matching terminology ingest, store and server modules. Start with **a new,
   offline copy** of the candidate catalog and matching search index, including all
   snapshots needed for historical pins. Use real copies or copy-on-write clones.
   Checkpoint SQLite files first. Do not use hard links or a running store. Check
   absolute snapshot paths against the destination. The installer refuses a conflicting
   ordinary latest or an existing current distribution. Reconcile those selections
   separately. An empty directory is useful for an isolated two-source test only.
2. Supply a private Java properties file with one set of four keys per acronym.
   For GAZ use `GAZ.file` (reviewed, checkpointed SQLite extraction relative to the
   manifest or absolute), `GAZ.sqliteSha256` (digest of those exact SQLite bytes),
   `GAZ.raw` (original input digest) and `GAZ.content` (normalized v2 digest).
   Repeat for `HHEARVS`. Use lowercase, 64-character hexadecimal digests from the
   independent review. Keep these receipts private. Never use them as public pins.
3. With the ingest classpath from the ingestion procedure, run the following once.
   On any error discard the candidate and begin with a fresh copy.

   ```bash
   java -Xmx4g -cp "$CP" org.metadatacenter.terms.ingest.UnversionedCatalog \
     --offline-copy "$candidate" "$review"
   ```

   Expect 668,838 GAZ terms and 10,430 HHEARVS terms. Verify catalog, index and
   file counts against the pre-install inventory. Confirm all old pins still open.
   Transfer the complete candidate together. Never overlay files in an active store.
4. Deploy compatible server and UI builds to staging. During a maintenance pause,
   retain the previous binaries, store, profile and artifact backups. Point both store
   paths below at the verified copy and set
   `export CEDAR_TERMINOLOGY_CURRENT_DISTRIBUTIONS=true` in `set-env-internal.sh`.
   The generic profile appends `bioportal-current:GAZ` and
   `bioportal-current:HHEARVS` to both allowlists. Restart terminology and verify
   the active paths, both keys and health before reopening writes.
5. For each key check `GET /versions/current?source_system=bioportal-current&source_acronym=GAZ`
   with the corresponding acronym. Require `mode: unversioned`, the exact key, a
   warning and no release ID. Check scoped and global search, hierarchy and selection.
   The history must be empty. A missing exact pin must stay unavailable. For
   each retained ordinary BioPortal pin, sign in and check
   `GET /bioportal/ontologies/{acronym}/versions?source_system=bioportal&version_id={id}`.
   Require exactly that ID, even for an older extraction of the same submission.
   Without `version_id`, the list shows just one extraction per publisher file.
   Verify that unpinned legacy BioPortal requests only route here in the absence of an ordinary
   latest. Exercise mixed template and reusable constraint publication, reopen and
   save an instance, and verify all source notices, saved IRIs and labels. Only
   versioned sources gain pins. Confirm publication stops on a resolver outage.
6. Verify GAZ branches follow subclass links only. For partial HHEARVS data, an
   uncertain membership result must say unavailable and leaf-only rules must be
   refused. Test known terms with each source in isolation and in combination.
   For a field combining GAZ and HHEARVS, membership in GAZ alone cannot certify the
   entire rule if the partial HHEARVS copy cannot answer. Check the saved definition
   and its bound field. Neither distribution supplies a verified code mapping or a complete
   reproducible expansion. Run the whole-stack smoke and review evidence before
   production approval.

To roll back, pause writers and inventory artifacts written with `bioportal-current`.
Preserve those writes. Restore a mutually compatible artifact state, store, profile
and binaries together, reconciling new writes before reopening. Never shift a saved
current key to the ordinary BioPortal provider. Test pins, saved answers, both
publication paths and search again. Disabling the flag alone makes existing current
dependencies unavailable. Repeat the review on every refresh.

## Serving the Store

Cutover is per-endpoint and controlled through the environment profile. Configure only the
host-specific database paths in this installation's `set-env-internal.sh` (unset them to revert to a
pure BioPortal proxy):

```bash
export CEDAR_TERMINOLOGY_STORE_CATALOG="${CEDAR_HOME}/cedar-term/catalog.sqlite"
export CEDAR_TERMINOLOGY_STORE_INDEX="${CEDAR_HOME}/cedar-term/search-index.sqlite"
```

The ontology allowlists and fallback mode are declared once for every environment in
[`bin/util/set-env-generic.sh`](../bin/util/set-env-generic.sh) (sourced *after*
`set-env-internal.sh`, so host-level overrides to these variables are overwritten):

- `CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES` — sources served locally for search, integrated search, class
  lookup, and membership.
- `CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES` — independent allowlist for local tree browsing (roots
  and class trees). Blank falls back to `CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES`; search-only sources
  browse through BioPortal, and browse-only entries are supported.
- `CEDAR_TERMINOLOGY_LOCAL_ONLY` — `false` permits BioPortal fallback when a routed local operation
  is unsupported; `true` makes unsupported routed operations fail instead (used by equivalence
  harnesses).

The native controller injects these variables only into Terminology as `terminologyStore.*` JVM
properties. Docker passes the same properties through `CEDAR_JAVA_OPTS` and mounts the store from
the host using container-visible paths. Restart or recreate `terminology` after changes.

On staging and production hosts, `$CEDAR_HOME/cedar-term` is `/srv/cedar/cedar-term`. Production
(`cedr-prd-app-07`) keeps the store on its own 250 GB volume at `/srv/sqlite/cedar-term` with
`/srv/cedar/cedar-term` symlinked to it, and `/srv/cedar/set-env-internal.sh` points through that
symlink.

**Requirements and allowlist behavior.** Local serving requires a valid catalog and a nonempty
`localOntologies` allowlist. Without either — or if opening the catalog fails — legacy lookups use
BioPortal and local version-aware endpoints are unavailable. Without a search index, local legacy
and scoped lookups still work, while corpus-wide `POST /search` and `GET /search/hierarchy` cannot
use the cross-snapshot index. Sources outside the applicable allowlist still route remotely (even
with `localOnly=true`, so a fallback-enabled suite does not prove local coverage). UMLS-licensed
sources (`SNOMEDCT`, `MEDDRA`, `RCD`, `ICPC2P`), `NCBITAXON`, and the six BioPortal-deferred
ontologies (`CCONT`, `CHEAR`, `COGAT`, `DINTO`, `HHEARP`, `NDDO`) remain remote.

Corpus-wide `POST /search` also enforces `localOntologies`: an indexed source must be allowed and
its indexed content hash must resolve to a readable snapshot file. Excluded sources contribute no
class or branch hits, counts, label groups, or ontology facets, and filtering precedes pagination.
Source blocks report the indexed version actually searched; a held older version stays pinnable,
while an absent version is not offered as local. Ingesting or indexing a source alone does not
enable serving it.

Confirm local serving from the startup log rather than the HTTP port answering:

```bash
grep -E "terminology store enabled|Cross-snapshot search index" "$CEDAR_HOME/log/cedar-terminology-server.log" | tail -2
```

At startup the server brings an older catalog or index to the current schema via a brief write open,
then holds the index read-only. A current index is never written, so a read-only mount serves it. If
an outdated index sits on a read-only mount and cannot be migrated, the server skips opening it and
serves without corpus-wide search: the `search-index` health check remains healthy (named-source
searches still work) while its message — visible in Monitoring — names the index and error.

On development builds after 3.0.11, check both `terminology-store` and `search-index`
in the health report. A configured catalog must supply a readable, nonempty release for
a selected source. The index must offer usable search content for a release in that
catalog. An unavailable catalog fails health when `terminologyStore.localOnly=true`.
Otherwise the diagnostic records the failure while eligible BioPortal operations remain
available. The index check is informational. These checks stop at the first usable source.
Run the offline deep verifier and compare all expected current IDs and index slices
before switching a store.

### The Fresh Docker Stack's Store

A fresh Docker stack starts with an empty `cedar-term`, so the whole-stack smoke installs a compact
store built by `ops/terminology/terminology_fixture.py build` into
`ops/e2e/fixtures/cedar-term-fixture.tar.gz`. Docker mounts the store read-only, so the server
cannot migrate it at startup: a schema change that the archive predates prevents both catalog and
index from opening. Native stacks hide this because their writable store migrates on boot.

`E2eTermFixtureServingTest` in the terminology server's store module unpacks the archive, makes
every file and directory read-only, opens catalog and index as the server does, and fails if either
open fails or modifies a file. Terminology CI checks out `cedar-development` at `develop` to feed
the test, turning red before Docker verification when the fixture lags a schema change. (Local
builds read the sibling `cedar-development` checkout and skip only if none exists.)

When `E2eTermFixtureServingTest` fails, rebuild the fixture in this order:

1. Install `cedar-terminology-server` with the new schema and restart native `terminology` (migrating
   the workstation catalog that the fixture copies from).
2. Regenerate `$CEDAR_HOME/cedar-term/ingest-cp.txt` as in [Ingesting](#ingesting). Both the fixture
   builder and the ingest drivers validate `ingest-cp.txt` via `ops/terminology/ingest_classpath.py`
   against `cedar-terminology-server/pom.xml` and refuse stale classpaths.
3. Run `python3 ops/terminology/terminology_fixture.py build`, record the printed digest as the
   script's `SHA256`, and commit both files in `cedar-development`.
4. Rerun `cedar-terminology-server` CI (which does not trigger automatically when only
   `cedar-development` changes).

### Moving the Store to Another Host

Serving hosts need only the serving subset (`catalog.sqlite`, catalogued snapshots, and
`search-index.sqlite`); originals and parser working copies stay on the ingest host. Give every
serving host the same copy so content-hash pins resolve identically across environments.

Place `<store>` (`$CEDAR_HOME/cedar-term`, i.e., `/srv/cedar/cedar-term` or its data-volume target)
on a data volume with headroom for snapshot growth plus at least one extra full copy of
`search-index.sqlite` during atomic `rsync` replacement (plan for at least 75+ GB free for a ~60 GB
serving set; never use a small system partition such as `/var`).

On development builds, use the catalog spelling of every path. A case-insensitive
volume can put files for `FBbi` and `FBBI` in one directory. Copying the directory tree
can then strand one spelling on Linux. The source check reports spelling differences
and emits a file list using the catalog names. It refuses missing files, symlinks,
duplicated files, unsafe paths, SQLite sidecars, dangling tags and an index whose
selected releases differ from the catalog. Require exact names at the destination.
Keep the receiving directory inactive until every check passes.

Prepare the file list and checksum manifest while no ingest or index job is running. The store uses
rollback journaling, so an unfinished or interrupted write leaves `.sqlite-journal` (never `-wal`);
resolve any hot journal before copying (ignore private `.sqlite.tmp-journal` files, which are never
copied). Confirm the index schema check prints `3` (read-only hosts cannot migrate an older index),
and keep the file list and manifest beside the store rather than in `/tmp`:

```bash
cd "$CEDAR_HOME/cedar-term"
find . -name '*.sqlite-journal'
sqlite3 -readonly search-index.sqlite \
  "SELECT (SELECT count(*) FROM pragma_table_info('term') WHERE name = 'definition')
        + (SELECT count(*) FROM pragma_table_info('term') WHERE name = 'notation')
        + (SELECT count(*) FROM pragma_table_info('name') WHERE name = 'ont');"
python3 "$CEDAR_HOME/cedar-development/ops/terminology/cedar_serving_paths.py" --source . > serving-snapshots.txt || exit 1
{ cat serving-snapshots.txt; echo catalog.sqlite; echo search-index.sqlite; } |
  tr '\n' '\0' | xargs -0 shasum -a 256 > serving-manifest.sha256
```

`shasum` fails immediately if the catalog references any snapshot missing from disk. Copy snapshots
first and catalog, index, and manifest last so the remote catalog never references an absent file.
Use `--partial-dir=.rsync-partial` (never plain `--partial`, which would leave a truncated file in
place of a good one):

```bash
rsync -a --partial-dir=.rsync-partial --files-from=serving-snapshots.txt . <host>:<store>/
rsync -a --partial-dir=.rsync-partial catalog.sqlite search-index.sqlite serving-manifest.sha256 <host>:<store>/
```

Verify every file on the destination before enabling the store. With the same revision of the\nchecker available on that host, run without `--source` to require exact names.

```bash
cd <store>
python3 "$CEDAR_HOME/cedar-development/ops/terminology/cedar_serving_paths.py" . || exit 1
sha256sum --quiet -c serving-manifest.sha256
```

Configure `CEDAR_TERMINOLOGY_STORE_CATALOG` and `CEDAR_TERMINOLOGY_STORE_INDEX` in the host's
`set-env-internal.sh` (see [Serving the Store](#serving-the-store)) **only after** checksum
verification succeeds: pointing SQLite at an empty path creates a blank catalog file, and the server
will report the store enabled while serving nothing. Re-source the profile, restart `terminology`,
confirm the startup log, and test a search (a host without a catalog returns HTTP 503 with
`"Version-aware search needs the local terminology store, and no catalog is configured."`):

```bash
curl -s -X POST http://localhost:9004/search -H 'Content-Type: application/json' \
  -d '{"query":"melanoma"}' | head -c 300
```

After subsequent ingests, repeat the full manifest and transfer sequence in the same order and
restart `terminology` so it opens the replaced files.

### Terminology in Monitoring

Open **Monitoring → Terminology** (`/terminology`) with `MONITOR_READ`. The page is read-only;
**Reload** triggers a fresh measurement, while requests within five minutes reuse cached
measurements (including file sizes). No request contacts an upstream publisher or starts ingestion.

- **Inventory** lists catalog source acronyms (several acronyms can identify one ontology;
  collections have their own count). A release counts once per source file hash while each retained
  extraction counts as a snapshot. Opening an acronym shows current tag, version hashes, snapshot
  dates, class and edge counts, sizes, and recorded attempts (`Last ingest` uses successful `ingest`
  events only; an unknown value can coexist with a dated legacy snapshot).
- **Storage** reports logical bytes (decimal units) for configured databases and sidecars,
  referenced snapshots, and other files under the sibling `snapshots/` directory. Unreferenced
  hash-named SQLite files are separated (another catalog or active ingest may still need them);
  aliases count once. Run the [cross-catalog dry run](#publication-interruption-and-cleanup) before
  cleaning anything up. External backups and free space are excluded.
- **Health** compares active index version IDs against catalog `latest` tags, checks for missing
  files, and shows latest failed attempts without a subsequent success. Local routing reflects
  configured search and browse allowlists. **Current** means index, tag, file, and ingest checks
  passed locally — it makes no claim about upstream releases or snapshot content integrity.

Monitor relays `GET /terminology-report` and `GET /terminology-report/{acronym}` to Terminology with
the caller's credential (both require `MONITOR_READ`). The first returns the complete inventory for
client-side sorting/filtering/paging; the second loads one source's history (404 for unknown
source). An unavailable local store returns 503; if only the index is unavailable, the report still
answers with `indexAvailable: false`.

## Serving Contracts and Routing

### Which Store Answers

An ontology query routes to the cross-snapshot index only when all four conditions hold:

1. The source is in the local search allowlist.
2. It holds at least 250,000 terms.
3. The request carries no explicit version pin.
4. The index's release matches the catalog's current `latest` release.

Otherwise it reads its snapshot directly (or routes to BioPortal outside the local allowlist). A
pinned release always reads its snapshot; pin the current catalog version to compare both paths.

Integrated search honors a pin only when the store serves every source the field names; each
constraint is answered from its own release at its own branch depth, and the field receives their
union. When a pinned source is not served locally or the pinned release is absent, the request fails
with HTTP 422 and error key `pinnedVersionUnavailable` — never falling back to `latest` or
BioPortal. An unserved non-BioPortal source is reported unavailable rather than proxied. A class
constraint names one term, so its pin is recorded without altering what integrated search offers.
(See [Modern Split Workspace](FRONTEND-RUNBOOK.md#modern-split-workspace) for the end-to-end
pinned-branch journey.)

The two local read paths differ in matching, ranking, and totals:

| Behavior | Cross-snapshot index | Snapshot |
| --- | --- | --- |
| Matching | Whole-token prefixes | Every query word anywhere in one preferred label or captured name |
| Ranking | Exact names, then whole-word matches, then prefixes; preferred names lead within each tier, hidden labels last | Exact preferred label, exact name, whole words, label prefix, word prefixes, word parts, then other names |
| Obsolete terms | After all active text matches, except exact identifiers | After all active text matches, except exact identifiers |
| Large totals | Capped (for example 10,000 on broad MESH queries) | Exact |

Because snapshot matching allows substrings inside words (for example GAZ `acid` finding `Lake
Placid`) whereas the index matches whole-token prefixes, totals are not interchangeable across
paths.

**Legacy picker compatibility behavior.** `SqliteTerminologyService` accepts an isolated
backslash-escaped double quote in label text across legacy class search and integrated
snapshot/index search (including pinned releases) without altering URI/CURIE queries, other
backslashes, or stored labels. `GET /bioportal/search` accepts the scopes `classes` and `all`. Both
search ontology classes, and any other scope answers 400.

**Value sets.** The terminology server answers a value set only from its own store. The EPA lists
are the ones it holds. A constraint naming a value set it does not serve is refused with 422 by
integrated search and retrieval, and membership checks report it as unavailable. BioPortal is never
asked for one.

### Exact identifier membership verification

`POST /bioportal/validate-term` accepts `{ "termIri": "…", "valueConstraints": { … } }` using the
field's complete `_valueConstraints`, including source identity, release pins,
ontology/class/branch/value-set constraints, and actions. Never submit a label query or a reduced
list of acronyms. HTTP 200 returns `status` (`passed`, `failed`, `notChecked`, or `unavailable`),
`code`, `message`, and the unchanged `iri`; malformed requests return 400.

The verifier checks exact identifiers against the declared source/release and hierarchy depth,
applying the same delete/move membership effects as integrated search. A pinned release never falls
back to the current remote release. Every declared source must be checkable for a positive verified
result; partial coverage stays `unavailable`. With no membership constraint, status is `notChecked`.
Bounded remote hierarchy traversal also reports `unavailable` when it cannot complete. Verification
facts are independent of save policy: failed instance membership is a quality finding, whereas a
known failed template default blocks saving.

Remote replies must establish both the exact identifier and requested ontology identity; provisional
fallback cannot substitute a term from another ontology. A regular lookup outage followed by a
provisional 404 stays `unavailable` — only a wholly definitive absence can produce `failed`.
Malformed class or hierarchy responses are `unavailable` evidence, not empty result sets.

Local SQLite branch search and integrated retrieval honor finite `maxDepth` values and omit the
branch root, whereas exact membership can accept the root. Verify each operation independently and
pick a genuinely permitted term when tests expect quality findings to clear.

Integrated-search move actions use the constraint source's pinned release when a moved term needs a
fallback lookup. A term absent from that snapshot is omitted even if `latest` holds it; a missing
release or conflicting releases for the same fallback source returns HTTP 422
`pinnedVersionUnavailable`. The returned identifier and label come from the selected snapshot so a
moved value cannot escape its pin. Unpinned fallback keeps `latest` behavior.

### Integrated Retrieval Windows

`POST /bioportal/integrated-retrieve` pages the ordered concatenation of explicit classes,
ontologies, branches, and value sets. `offset` is relative to the complete concatenation, so an
upstream page may start before the requested window; retrieval retains that page's internal offset
and fills only the remaining requested capacity. `totalCount` covers all sources, and overlapping
terms across sources remain repeated without cross-source deduplication. The HTTP offset adapter
accepts unaligned offsets and echoes requested offset/limit metadata.

For a branch with positive `maxDepth`, integrated retrieval walks child levels to identify eligible
descendants (depth 1 = direct children; depth 2 = children + grandchildren; omitted/0 = unlimited),
retaining upstream descendant order before counting or paging. The branch root stays excluded. Child
and parent lookups encode the full IRI so fragment-bearing identifiers work in membership
verification as well.

Explicit `version` pins on retrieval sources (ontologies, branches, value sets, and enumerated
classes) resolve only that local snapshot; a missing release, unavailable local backend, or backend
unable to honor pins returns HTTP 422 `pinnedVersionUnavailable` and never substitutes `latest`.
Pinned explicit classes absent from their release are omitted. On the development build,
ordinary unpinned BioPortal requests still use BioPortal. An explicit different authority
requires its exact local source. Test a listed GAZ class with `sourceSystem=bioportal-current`
for `mode=unversioned`, a warning and no version. An unserved `agroportal:GAZ` returns 422.
Mixed retrieval preserves order, overlaps, depth limits and global offsets and counts.
Retrieval rejects delete actions with 400. A stored move has no effect on unordered retrieval.

### Term Identifiers in JSON and Transport

Term identifiers in JSON are raw absolute IRIs: `+`, `%2B`, `%25`, and `%2F` keep their literal
spelling, so `http://example/term+` and `http://example/term%2B` identify different terms across
search, moved-term fallback, and pinned retrieval. For compatibility, a fully encoded identifier
such as `http%3A%2F%2Fexample%2Fterm%252B` is decoded exactly once (yielding the raw IRI ending in
`%2B`), and outbound path construction encodes raw identities.

The class GET HTTP path requires transport-encoding the full IRI as one path segment. The current
Jetty connector rejects encoded percent signs before dispatch, so `GET .../classes/{id}` for an IRI
containing a literal `%` escape remains a separate transport limitation; JSON lookup paths and
direct service lookups support such IRIs.

### Local Class Lookup Responses

`GET /bioportal/ontologies/{acronym}/classes/{id}` returns the class object for an existing locally
served term. A missing term in a known local ontology returns HTTP 404 with the standard
`CedarError` JSON envelope (`status`, `statusCode`, `errorKey`, `message`). Encode the full term IRI
as one path segment, including fragments and embedded slashes. The HTTP boundary translates absence
(internal service calls may still return `null`); store failures and upstream errors keep their own
error handling and must never be treated as missing terms.

### Snapshot Branch Search Limits

An empty or omitted `query` with explicitly named sources browses their snapshots for both class and
branch requests even when the index holds the same current release, giving indexed, fallback, and
pinned requests identical bounded browsing and offset pagination. Sources outside the serving
allowlist contribute no terms, and empty corpus-wide searches remain rejected.

Pinned sources and named sources absent from the index use snapshot search. For `POST /search` with
`types: ["branch"]`, snapshot search applies matching and `has-children` filters before retaining up
to 1,000 branches per source (matching leaves do not consume the branch window). Reading one extra
branch detects truncation: `countCapped` stays `false` when all matching branches fit (including
exactly 1,000), `totalCount` counts retained branches across sources, and `countCapped: true` means
at least one source has more. Offset pagination walks that retained window without gaps or
duplicates.

### Resource descriptions and public links

All four CEDAR controlled-term constraint kinds (ontology, branch, class, and value set) accept the
optional `links` object in core JSON and YAML (instances still record only the selected identifier
and label; multiple selected sets keep separate constraints and separate links):

```yaml
links:
  landingPage: https://comptox.epa.gov/dashboard/chemical/details/DTXSID8031865
  icon: https://registry.example/assets/source.svg
```

`landingPage` is the human-facing page for that constraint resource or selected term; `icon` is an
image URL (not a provider name or rendering token). Both are optional; omit `links` when neither is
known. The object is closed to these two keys, accepts only absolute HTTP(S) URLs without
credentials, and carries no provider-specific members. A failed icon image falls back to the normal
link icon. (The EPA adapter currently supplies `landingPage` without `icon`.)

Version identity stays in the top-level constraint `version` object; a public landing page may show
a publisher's current record even when CEDAR pins an older snapshot. Canonical `sourceIri`, service
`sourceUri` (JSON `uri` for an ontology), and term identifiers keep their existing meanings and
spelling — never substitute a landing page for any of them.

The canonical schema is `cedar-model-validation-library/schema/valueConstraintsLinksFieldContent.json`,
referenced by all four constraint items. Both the Java artifact/validation libraries and the
TypeScript model library (via a generated runtime validator) validate and preserve `links` across
JSON and YAML; CEVCD validates incoming links with that validator, CED preserves them on conversion,
and Java integrated-search DTOs use `ConstraintLinks`.

**Description and revision endpoints:**

- **`POST /resources/description`** — resolves one identity reference without expanding constraints
  or altering selections. Takes a reduced reference (`type`: `class`, `branch`, `ontology`,
  `valueSet`, or `property`; `sourceAcronym`; optional `sourceSystem` and canonical `sourceIri`;
  `termIri` for class/property or `termBaseIri` for branch/valueSet; optional `version` with `id`,
  optional `effectiveDate`/`declaredVersion`, or `"latest"`). Returns `constraint` and optional
  `links` (omitted when absent, never `{}`). Missing sources, resources, or exact pins return 404
  (never falling back to `latest`); invalid references return 400. Unpinned legacy BioPortal
  references outside the store retain their public link convention (without asserting membership or
  remote availability). Search hits, source blocks (which retain `authorityLabel`), and hierarchy
  entries carry `links` directly.
- **`POST /resources/describe`** — batch lookup for 1 to 100 items in at most 256 KiB. Each item has
  a unique nonblank `key` (at most 128 UTF-16 units) and a single-resource `reference`, e.g.
  `{"items":[{"key":"source","reference":{"type":"ontology","sourceAcronym":"NCIT"}}]}`. Returns
  `results` in request order, each echoing `key` with either `description` or a CEDAR `error`
  (inspect every item even on HTTP 200; duplicate keys fail the envelope; a missing release affects
  only its item). Responses cap at 512 KiB and share resolved releases across repeated lookups in a
  batch. Clients may negotiate `application/vnd.cedar.resource-revision+json` to send per-item
  validators alongside original references; only matching cached descriptions satisfy unchanged
  results.
- **`GET /resources/revision?source=NCIT&source=CL`** — accepts up to 100 distinct sources and
  supports `If-None-Match` for change detection.

**CEE link-resolution behavior.** CEE renders embedded `links` when present and otherwise resolves
using the template's source identity and exact pin, keeping stored labels readable throughout. It
deduplicates references, coalesces identical in-flight reads, bounds memory caching, limits
concurrency to four requests, retries smaller batches on HTTP 413, and falls back to
`/resources/description` when `/resources/describe` returns 404, 405, or 501. HTTP 401 or 403 clears
the cache and cancels outstanding lookups; per-item refusals clear only that description. CEE polls
`GET /resources/revision` for visible sources roughly once a minute (pausing on hidden tabs) and
expires validated descriptions after 15 minutes even without a source signal (bounding staleness for
presentation edits on older pins). Against legacy servers without revision validators, floating
descriptions expire after one minute and pins after five minutes. Multiple selected sets keep
separate links while integrated search computes and deduplicates their union. Description resolution
establishes neither field membership nor scientific suitability. Consolidating the reduced API
reference projection and cross-surface invalidation remain tracked in
[TERMINOLOGY-ROADMAP.md](TERMINOLOGY-ROADMAP.md).

**Regenerating client link types.** The endpoint schema is
`cedar-terminology-server-core/src/main/resources/contracts/terminology-links.schema.json`.
Regenerate or check (`--check`) both frontend copies from `$CEDAR_HOME`:

```bash
python3 cedar-terminology-server/tools/generate-terminology-types.py \
  cedar-embeddable-editor/src/app/modules/shared/models/generated/terminology-links.ts \
  cedar-embeddable-value-constraint-designer/src/app/search/generated/terminology-links.ts
```

**Ingest presentation profiles (`resource_presentation_v1`).** Adapters supply `SourcePresentation`
during ingestion (BioPortal and EPA adapters provide built-in profiles; other sources can implement
the hook or pass `--presentation <file.json>` to `IngestJob`). Profiles are stored in snapshot
metadata under `resource_presentation_v1` and excluded from the semantic content hash so correcting
a URL never mints a vocabulary release:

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

The backend expands `{sourceAcronym}`, `{sourceIri}`, `{termIri}`, `{termBaseIri}`, and
`{version.id}` as URL-encoded components (`{termIriRaw}` when an adapter declares the identifier is
its public page; `{serviceBase}` uses the public HTTPS terminology host derived from `CEDAR_HOST`,
not the internal HTTP address). A version placeholder requires a resolved version. Only absolute
HTTP(S) URLs without credentials are emitted, with international paths encoded for transport.
Per-resource overrides replace type defaults; an empty override suppresses inherited links. Stored
profiles must use the current object shape (no legacy array/alias translation); update older stored
profiles in place without touching vocabulary tables, versions, or tags. Snapshots without profiles
emit no links, while search remains available. BioPortal's icon is served publicly at
`/resources/icons/bioportal.png`.

**Offline BioPortal profile backfill.** For stores ingested before presentation profiles existed,
back up catalog and snapshots, build `$CP` as in [Ingesting](#ingesting), and run
`BioPortalLinksBackfill` (read-only report by default; `--apply` inserts the adapter's current
profile only where catalog provenance is `bioportal` and the metadata key is absent, across every
held release, without touching existing profiles, vocabulary tables, versions, or tags, and needing
no API key, network, or index rebuild):

```bash
java -cp "$CP" org.metadatacenter.terms.ingest.BioPortalLinksBackfill \
  "$CEDAR_HOME/cedar-term/catalog.sqlite"
cedarcli native stop microservice terminology
java -cp "$CP" org.metadatacenter.terms.ingest.BioPortalLinksBackfill \
  "$CEDAR_HOME/cedar-term/catalog.sqlite" --apply /path/to/bioportal-links-journal.jsonl
cedarcli native start microservice terminology
```

Applying holds the catalog writer reservation, commits each snapshot's metadata insert separately,
and logs an append-only JSONL journal recording pre-state and commit per file. Reruns resume cleanly
after interruption (finish before restarting `terminology`; never run concurrently with ingest).
Keep the journal with the backup; to undo an entry, verify the stored value still equals the
journaled value and delete only that metadata key.

### Checking Ontology Filter Completeness

The picker's **Ontologies** filter issues a dedicated `POST /search` request with
`types: ["ontology"]`, `ontologyOrder: "matches"`, and `limit: 200`, paging by `offset` until a
short page terminates the list (a broad query can match over 1,000 ontologies).

`SearchIndexStore.vocabularyFacet` counts distinct matching term IDs before joining ontologies, with
no term or ontology cap. Synonyms do not inflate counts, and matching shares the same token
prefixes, residual short tokens, and diacritic folding as term search. The service merges
term-bearing ontologies with ontology-name matches, sorts the full list, and pages it; ontology
`totalCount` is exact and `countCapped` is `false` even above 1,000 (separate term-result caps still
apply). Always diagnose a missing ontology against this `types: ["ontology"]` request rather than
the main term page. Broad prefixes still scan many matching names and depend strongly on filesystem
cache state; separate cold and warm timings on an idle stack before tuning.

Value-set discovery uses `VersionAwareSearchService.valueSetHits` and snapshot `searchByLabel`
rather than the cross-snapshot FTS index. Multi-word snapshot queries match when each word occurs as
a substring of the same name; `_` is currently escaped literally in `LIKE` rather than treated as a
word separator in `SnapshotStore.WORD_SEPARATORS`.

### Multilingual Labels and Synonyms (`lang=`)

For locally served ontologies, the store captures every language variant of every name and every
synonym at ingest (and via label backfill; see
[Multilingual labels](TERMINOLOGY-REFERENCE.md#10-multilingual-labels)). The read path serves them:

- **Search recall:** queries match labels in any captured language or synonym, not only the served
  `pref_label` (empty-query browsing is unchanged).
- **Synonyms:** returned on class detail (`GET /bioportal/ontologies/{acronym}/classes/{id}`).
- **`lang=<bcp47>`:** request a language on class detail or integrated search:
  - `GET /bioportal/ontologies/{acronym}/classes/{id}?lang=fr`
  - `POST /bioportal/integrated-search?lang=fr`

  Returns the label in that language, falling back to the default (English-preferred) when none
  exists. Honored only on the local path; BioPortal-proxied ontologies return BioPortal's default.
  `lang=all`, `lang=` on public search/tree endpoints, and honoring a submission's `naturalLanguage`
  remain deferred by decision.

Quick check (integrated search accepts anonymous callers and expects the flat JSON body — the old
`parameterObject` wrapper is rejected with HTTP 400):

```bash
curl -s -X POST 'http://localhost:9004/bioportal/integrated-search?lang=fr' \
  -H 'Content-Type: application/json' \
  -d '{"valueConstraints":{"ontologies":[{"acronym":"ONTOPARON"}],"branches":[],"valueSets":[],"classes":[]},"inputText":"occupational","limit":3}' \
  | python3 -c 'import sys,json;[print(c["prefLabel"]) for c in json.load(sys.stdin)["collection"]]'
```

## Ontology Ranking Signals and Shadow Telemetry

Cross-ontology ranking reads materialized priors, base prefixes, and cached ontology size stats from
`catalog.sqlite` (reloaded in memory at most every 60 s when `ontology_prior.computed_at` advances)
and records anonymous picker selections into a separate WAL-mode `telemetry.sqlite` beside the
catalog.

### Safe Signal Refresh and Prior Materialization

Never mutate a live served `catalog.sqlite` in place. Copy to a private candidate, refresh signals
and priors offline using `$CP` built as in [Ingesting](#ingesting) (add
`cedar-terminology-server-store/target/classes` ahead of the runtime dependencies if running from
uninstalled module builds), verify integrity and evaluation benchmarks, then swap atomically:

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 21)
STORE="${CEDAR_HOME}/cedar-term"
set -eo pipefail
umask 077
WORK=$(mktemp -d "${STORE}/refresh.XXXXXXXX")
CAND="${WORK}/catalog.sqlite"
sqlite3 -readonly "${STORE}/catalog.sqlite" ".backup '${WORK}/reference.sqlite'"
cp "${WORK}/reference.sqlite" "$CAND"

cd "${CEDAR_HOME}/cedar-terminology-server"
CP="cedar-terminology-server-ingest/target/classes:cedar-terminology-server-store/target/classes:$(cat "$STORE/ingest-cp.txt")"
JOB=org.metadatacenter.terms.ingest.ranking.RefreshRankingSignalsJob

# Supply BIOPORTAL_API_KEY via the profile or secret store. Keep shell tracing off.
test -n "$BIOPORTAL_API_KEY"
java -cp "$CP" "$JOB" --catalog "$CAND" --bioportal-url https://data.bioontology.org --obo
# Record current source status separately so its ranking effect can be isolated.
java -cp "$CP" "$JOB" --catalog "$CAND" --bioportal-status
java -cp "$CP" "$JOB" --catalog "$CAND" --index "$STORE/search-index.sqlite" --snapshot-stats
# Optional zero-weight inputs, only when the files exist:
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

**Collector rules and guards:**

- The analytics fetch admits the current UTC month and preceding 24 months while retaining older
  rows via upsert; `--compute-priors` selects its own usable months. For offline recomputation omit
  `--bioportal-url`, `--bioportal-status`, and `--obo`, and record the age of saved evidence.
- `--bioportal-status` fetches latest submissions from the fixed BioPortal endpoint with redirects
  disabled, reading `BIOPORTAL_API_KEY` or `CEDAR_BIOPORTAL_API_KEY` from the environment (the
  analytics collector requires `BIOPORTAL_API_KEY`; never pass keys on the command line). It writes
  paired `portal_retired` and `portal_status_submission` signals for recognized BioPortal sources
  only, matching the current publishing authority when computing priors without altering held
  releases, pins, or concept obsolescence. Unknown or missing status stays unknown; age alone never
  establishes retirement.
- Inspect the `bioportal_status` run's row counts and changed sources. The collector rejects
  malformed submission IDs, duplicate eligible sources, <90% recognized coverage, a missing
  previously recorded status, or a backwards submission ID — investigate with the reference intact
  and never relax these checks:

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

- Discard a candidate on any failed command or non-`ok` collector. Review missing in-window visit
  keys, OBO metrics, dashboard prefixes, and coverage/period shifts manually. Require fresh expected
  runs, `integrity_check` `ok`, zero foreign-key failures, zero uncovered `latest` priors, scores in
  `[0,1]`, expected `formula_version`, advanced `computed_at`, and acceptable replay benchmarks.

**Multi-file candidate (with definition backfill).** Keep index and snapshot selection fixed during
a catalog-only refresh. If also running a definition-only backfill, work on private copies of
snapshots and index too: run `IngestJob CATALOG SNAPSHOTS --backfill-definitions-from-raw
--current-only <ACRONYMS>` twice (confirming the second skips), rebuild the index slice with
`SearchIndexJob ... --acronyms <ACRONYMS> --force`, recompute `--snapshot-stats` and
`--compute-priors` against the **candidate** index, and verify before/after replay (see
[review a release candidate](../../cedar-terminology-server/tools/ranking/README.md#review-a-release-candidate)):

```bash
python3 -B tools/ranking/verify_candidate.py "$REFERENCE_STORE" "$CANDIDATE_STORE" NCIT UBERON
```

Keep the original serving allowlist for comparison, checking displaced specialist choices, explicit
source narrowing, older pins, page boundaries, and conflicting labels for shared identifiers.

**Promotion and rollback.** Verify live file hashes still match `$WORK/reference.sqlite` with
concurrent writers stopped, keep an intact rollback backup, and keep `telemetry.sqlite` separate:

- **Catalog-only refresh:** promote atomically on the same filesystem and restart `terminology`:

  ```bash
  mv "$CAND" "$STORE/catalog.sqlite"
  cedarcli native restart microservice terminology
  ```

- **Multi-file swap (snapshots + index + catalog):** stop only `terminology` with `cedarcli native
  stop microservice terminology`, replace files on the same filesystem (catalog last), run `cedarcli
  native start microservice terminology`, check `cedarcli native status` and startup logs, and
  compare live HTTP responses with the scoped replay. On failure, stop `terminology`, restore the
  matching rollback set, restart, and re-verify. Never distribute a development store containing
  private evidence.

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

`POST /search/selections` accepts `{query, surface, authority, sourceAcronym, termIri, shownRank,
foldSize, offset, narrowed, sessionId}` (camelCase `surface`: `termFold`, `branchFold`,
`ontologyTab`, `narrowingPanel`), enriches omitted `isDefining` and `formulaVersion` from the active
ranking snapshot, and returns `202 Accepted`. Events drop cleanly if the 4,096-item in-memory queue
fills, so telemetry never blocks `/search`.

```bash
sqlite3 -readonly "${CEDAR_HOME}/cedar-term/telemetry.sqlite" \
  "PRAGMA journal_mode; SELECT period, surface, COUNT(*) FROM picker_selection GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC;"
```

## Performance, Differential Testing and Diagnostics

### What a Lookup Costs

`cedar_term_bench.py` benchmarks lookup paths against whatever the server is serving, drawing query
strings from the index so every lookup matches. Run it against a warm server on an otherwise idle
stack — competing with `cedarcli test e2e` inflates smoke timings and distorts latency readings:

```bash
python3 "$CEDAR_HOME/cedar-development/ops/terminology/cedar_term_bench.py" 30
```

**Targeted search and picker benchmarks** (in the sibling `cedar-terminology-server` checkout):

- **Broad `POST /search` concurrency:** benchmark single-client, simultaneous same-page, and
  simultaneous different-page traffic separately. The read-only index shares an in-progress grouping
  query when scope, match rules, and pagination agree (each caller still applies its own ranking and
  cap); completed pages are not cached, and distinct offsets each pay for grouping and exact counts
  even past the last page. Record client latency and server CPU separately using the
  [offline page comparison](../../cedar-terminology-server/tools/ranking/README.md#concurrent-page-costs)
  and [native HTTP comparison](../../cedar-terminology-server/tools/ranking/README.md#local-http-page-measurements),
  comparing every concurrent page to its full serial page and keeping transport results separate.
- **Interactive picker and typing timing:** use the
  [interactive picker timing procedure](../../cedar-terminology-server/tools/ranking/README.md#interactive-picker-timing)
  and [typing harness](../../cedar-terminology-server/tools/ranking/typing/README.md) (plus the
  native [variant directory argument](../../cedar-terminology-server/tools/ranking/README.md#interactive-typing-harness)),
  recording bundle digests, browser version, client count, request overlap, visible targets, and
  counts while keeping the shipped picker unchanged and delayed-response controls outside timed
  samples.
- **First-suggestion and exact-identifier controls:** run the
  [first-suggestion controls](../../cedar-terminology-server/tools/ranking/README.md#first-suggestions-and-exact-identifier-controls)
  and [catalog sample](../../cedar-terminology-server/tools/ranking/README.md#exact-identifiers-across-the-catalog)
  with fixed query file, index, catalog, folding script, and JAR. Use
  `identifier_paths.py STORE RESPONSES --require-first` for regression gating (fails on missing or
  repeated target, wrong source/release, lower rank, or misleading match explanation). Branch and
  class [identifier matching](TERMINOLOGY-REFERENCE.md#class--a-specific-term) uses existing IRI and
  name indexes without requiring a store rebuild.

**Index vs snapshot latency crossover.** An ontology-constrained `integrated-search` answers either
from the snapshot (cost proportional to ontology size; unindexed scans measured ~3 ms on UO's 574
terms, ~10 ms on DOID's 19,578, ~61 ms on NCIT's 206,860) or from the cross-snapshot index (cost
proportional to matched terms, bounded by ontology). Above the 250,000-term
[routing threshold](#which-store-answers), the index wins substantially; below it, the snapshot
stays faster (for example DOID answered in 9 ms from its snapshot vs 42 ms from the index):

| Ontology | Terms | From the index | From its snapshot |
| --- | ---: | ---: | ---: |
| NCBITAXON | 2,854,537 | 103 ms | 905 ms |
| GAZ | 668,838 | 71 ms | 268 ms |
| MESH | 355,402 | 177 ms | 381 ms |
| LOINC | 297,723 | 108 ms | 252 ms |
| CCO | 264,891 | 73 ms | 132 ms |

**Per-thread read connections and tuning.** Read-only serving opens one connection per calling
thread (write jobs still keep a single transactional connection), raising concurrent throughput from
~16 req/s (single serialized connection) to ~98–194 req/s depending on query mix. Open resources are
bounded to control per-connection SQLite page-cache memory:

- Snapshot files unused for 60 s close once more than 64 are open (excluding the store just handed
  out), and snapshot read connections cap at 96 across all snapshots combined (overflow threads share
  that store's first connection). Tune with `-Dcedar.terminology.openSnapshots.max`,
  `-Dcedar.terminology.openSnapshots.quietMillis`, and `-Dcedar.terminology.readConnections.total`.
- `catalog.sqlite` and `search-index.sqlite` sit outside the snapshot cap with up to 64 connections
  each so fast scoped/exact lookups never queue behind slow corpus-wide searches (typical resident
  memory ~2.5 GB at 28 connections each).
- When worker pool threads retire, new threads reclaim terminated threads' connections so the pool
  never leaks its connection budget back onto the first connection.

### Companion Label Indexes

A pinned snapshot can accelerate label search via an embedded FTS5 trigram index or a verified
companion index in `.label-index/` (queries without usable trigrams still scan). Check index
presence and verification state before interpreting snapshot latency.

Inspect historical companion-index coverage without writing (planner uses selectable releases and a
100,000-class threshold; run against the shaded application JAR):

```bash
STORE="$CEDAR_HOME/cedar-term"
java -cp "$JAR" org.metadatacenter.terms.store.SnapshotLabelIndex --history "$STORE/catalog.sqlite" NCIT MESH
```

`check existing files` means a companion file or manifest exists but failed reader verification —
for instance when a snapshot gained metadata after the companion was built. Check the two digests in
the companion's `.sha256` file (snapshot digest, then companion digest) using
`SnapshotLabelIndexCli` (see the
[store maintenance README](../../cedar-terminology-server/cedar-terminology-server-store/README.md)):

```bash
java -cp "$JAR" org.metadatacenter.terms.store.SnapshotLabelIndexCli inspect \
  --catalog "$STORE/catalog.sqlite" --acronym NCIT --version "$VERSION"
```

Exit code `3` flags repairable or orphaned files. `repair` with the same arguments is a dry run.
Rehearse on a private copy with its own catalog and snapshot paths. Only an explicit
`repair --apply --expected-source-sha256 "$SOURCE_SHA"` (supplying the inspected `sourceSha256`)
replaces that release's derived pair; the two file moves are separate and validation failure rolls
back. Retain any reported recovery directory, reinspect the pair, verify scan parity, and reopen
cached readers before measuring. Never edit `.sha256` digests by hand.

### Terminology Differential Testing Corpus

`ops/terminology/cedar_ontology_usage.py` inventories which ontologies CEDAR templates and elements
reference by walking their `_valueConstraints` via the resource server API. It takes a runtime
read-scoped API key (never hard-coded) and streams CSV safely on interruption:

```bash
export CEDAR_API_KEY=…
python3 ops/terminology/cedar_ontology_usage.py --out usage.csv     # templates + elements
python3 ops/terminology/cedar_ontology_usage.py --limit 50          # quick sample
```

Because `/search` is permission-scoped, the walk inventories only what the key can read; for a
complete instance-wide census, aggregate `_valueConstraints` directly in MongoDB.

Passing `--emit-constraints PATH` also writes every controlled-term field's `_valueConstraints` as
JSONL — trimmed to the shape `POST /bioportal/integrated-search` accepts (all four lists
`ontologies`, `branches`, `classes`, `valueSets` present, empty when absent) — with provenance.
`ops/terminology/cedar_usage_matrix.py` reduces that raw harvest to the **atomic-target usage
matrix**: one row per distinct `(kind, acronym, target)` lookup (`ontology`, `branch`, `class`, or
`valueSet`), with no sampling. Each row records `seenIn` fields, `nArtifacts` artifacts, branch
`maxDepth`s, example provenance, and a minimal runnable single-target `valueConstraints` block.
Display-name sources ending in a parenthesized acronym (e.g. `BioAssay Ontology (BAO)`) normalize to
the acronym so ontologies do not split across rows:

```bash
export CEDAR_API_KEY=…  # production key, read-only
python3 ops/terminology/cedar_ontology_usage.py --server https://resource.metadatacenter.org \
    --emit-constraints raw.jsonl
python3 ops/terminology/cedar_usage_matrix.py --in raw.jsonl --out matrix.jsonl --tsv matrix.tsv
```

`ops/terminology/cedar_termdiff.py` replays that matrix against `POST /bioportal/integrated-search`
in record-then-replay fashion (because BioPortal is slow and drifts) to compare a strict local-store
instance against recorded BioPortal goldens:

```bash
# 1) Record BioPortal goldens (resumable: one file per atom; failures stay unrecorded to retry)
python3 ops/terminology/cedar_termdiff.py record --matrix matrix.jsonl --goldens goldens \
    --server https://terminology.metadatacenter.org --ontology DOID GO HP --kinds branch class

# 2) Verify a strict local-store instance (localOntologies set, terminologyStore.localOnly=true)
python3 ops/terminology/cedar_termdiff.py verify --matrix matrix.jsonl --goldens goldens \
    --server http://localhost:9004 --ontology DOID GO HP --kinds branch class --report readiness.json
```

For enumeration (`inputText=""`), the equivalence bar is set-equality on result IRIs plus
preferred-label agreement (ordering and BioPortal-only metadata are ignored). Because the endpoint
serves at most 500 rows per request, the harness pages by `offset` until `totalCount`; sets larger
than `--max-results` are marked truncated and excluded from the gate. `verify` writes a per-ontology
readiness report; 100% set-equality with zero errors qualifies an ontology for `localOntologies`.

**One-command gate (`cedar_term_gate.sh`).** `ops/terminology/cedar_term_gate.sh verify` stands up a
throwaway strict `localOnly` instance (all ingested ontologies) on the `19xxx` test ports, runs both
integrated-search and `--roots` differential gates against recorded goldens, prints ready sets, and
tears the instance down. If startup fails within the wait window, it exits `1` before running either
differ and points to `$TERM_REPORT_DIR/term-gate-instance.log`. `cedar_term_gate.sh record`
refreshes BioPortal goldens (a monthly cadence is ample at BioPortal's ~0.03%/day additive drift).
Default paths live under `$CEDAR_HOME/cedar-term/{catalog.sqlite,goldens,goldens_roots,matrix.jsonl}`
and can be overridden with `TERM_*` environment variables.

### When a Lookup Is Slow

Inspect the query, selected source, and active store before tuning server settings. `POST /search`
uses prefix matches, so short tokens can match millions of names (`"d"*` matched ~7 million while
`"mannitol"*` matched 2,398), and punctuation splits chemical or strain names into short tokens.

**Short-token holdback rules.** The query planner holds short tokens out of FTS5 intersection and
filters them against candidate names (using the index's folding, so `e` still matches
`échoendoscopie`) under two rules:

1. Any 1- or 2-character token waits whenever another token in the query has at least 8 characters
   (so `D-mannitol` costs roughly the same as `mannitol`).
2. A single-character token also waits beside a shorter word when the remaining tokens match at most
   50,000 names in the requested scope (decided by one cached count query). Possessives are the
   common case because tokenization splits on apostrophes (`Crohn's disease` → `crohn`, `s`,
   `disease`). Above 50,000 names, the whole query runs through FTS5 because scanning all candidate
   names costs more than intersecting the letter (`t cell` and `e coli` corpus-wide stay whole).

In measured server runs, holding back single-letter tokens cut scoped typed-query medians from ~824
ms to ~47 ms (for example `Crohn's disease` within DOID from 6.5–7.4 s to 0.12–0.38 s, and
`Wilson's disease` corpus-wide from 14.8–24.1 s to 0.22–0.27 s) with identical pages, counts, and
vocabulary facets across 453 checked queries, while queries exceeding the 50,000-name cutoff (such
as corpus-wide `e coli` and `t cell`) remained unchanged.

Corpus-wide label ranking groups all matching names before picking the top 25 labels, so a small
page limit never makes a query matching millions of names cheap (historical typing timings: ~4.2 s
for `ce`, ~2.5 s for `cel`, ~0.54 s for `cellu`). Narrowing to a single source typically drops
latency to tens of milliseconds. The picker enforces a 3-character floor for unscoped searches while
allowing shorter codes once a source is selected.

Check a token's raw FTS5 match count:

```bash
sqlite3 -readonly "$CEDAR_HOME/cedar-term/search-index.sqlite" \
  "SELECT COUNT(*) FROM name_fts WHERE name_fts MATCH '\"ce\"*';"
```

A count in the millions confirms a broad query (without ruling out host memory pressure — for Docker
sizing see [VM sizing](DOCKER-RUNBOOK.md#sizing-dockers-virtual-machine)).

**Negative and rejected experiments** — check these before re-testing an optimization:

| Experiment | Measurement and limitation |
| --- | --- |
| Select tokens by FTS5 vocabulary counts | Across 300 labels from six ontologies, tested thresholds matched the shipped rule at best and made 29–39 queries >50% slower. Doclist size alone did not predict intersection cost. |
| Bound rows before grouping | Earlier slower verdict was invalid due to incorrectly bound parameters; remeasure before drawing conclusions. |
| Use FTS5 relevance ordering | 2–3× faster, but ranked `disease-disease association` above `disease` and `acidipropionibacterium` above `acid`. |
| Memory-mapped reads (`mmap_size=16 GB`) and 256 MB page cache | Cut warm latency by only 4–10% across 16 concurrent statements. Rejected because SQLite cannot catch I/O errors on mapped files (which terminate the JVM via signal). |
| Fill from prefix labels first | Cut `cell` (5,609 → 148 ms) and `acid` (850 → 28 ms) for page 1, but withdrawn because switching to full ranking on later pages duplicated labels (`leukaemia`). A consistent cross-page prefix-first order remains unverified. |

Implausibly fast benchmark queries must always be verified for non-empty matches and correct
parameter binding. Open optimization work lives in [TERMINOLOGY-ROADMAP.md](TERMINOLOGY-ROADMAP.md).

## Value Constraint Designer and Term Picker (CEVCD)

`$CEDAR_HOME/cedar-embeddable-value-constraint-designer` (CEVCD) builds one zoneless Angular 22 Web
Component bundle registering both `<cedar-embeddable-value-constraint-designer>` and
`<cedar-embeddable-term-picker>`. Development lands on `develop`; GitHub's default branch is `main`,
which receives `develop` only via release PRs (so Dependabot alerts on `main` stay open until the
next release). Node is pinned by `.nvmrc` (`26.15.1`).

For component-internal APIs, host callbacks (`searchValueConstraints`, `loadValueConstraint`,
`openValueConstraint`), coordinated host builds (`integration.mjs`), and portable Vitest/Stryker
commands, see [CEVCD's README](../../cedar-embeddable-value-constraint-designer/README.md) and
[development guide](../../cedar-embeddable-value-constraint-designer/docs/development.md).

**Controlled terms in Designer and Editor:**

- In CED, choose **Constraints → Edit** on a controlled field to open the picker. **Selected terms**
  lists the draft constraints; search below to add classes, branches, ontologies, or value sets.
  **Done** emits `constraintsSelected` back to CED (which checks the existing default and asks
  before clearing one that would be lost); **Cancel** leaves the field unchanged.
- In CEE, search within a field's constraints without cross-field suggestion promotion. Remove
  `config.contextualSuggestions` from host configuration when upgrading (ignored by current CEE;
  CEE `2.0.48` and older dev builds kept it). When reporting a data-entry issue, record release and
  branch depth and keep the four observations separate (search result, exact membership verdict,
  recorded answer, and scientific suitability; see [TERMINOLOGY-LESSONS.md](TERMINOLOGY-LESSONS.md)).

**Term picker runtime contract.** `<cedar-embeddable-term-picker>` supports five selectable types
(`class`, `branch`, `ontology`, `valueSet`, `property`) via the `termTypes` JS property (omitted
enables all five; CED enables the original four so property selections are never serialized as class
constraints). Optional positive integer `maximumTerms` caps the combined selection table. The
`language` property/attribute selects `en` (default) or `hu` at runtime per element (unknown values
fall back to `en`). Property selections use the local `/properties` API and carry
`sourceType: 'ontology-property'`, `propertyKind`, property IRI, and exact ontology `version.id`.

For CED integration, pass `constraintSet = { constraints, actions }` with
`selectionMode = 'constraints'` (`constraintsChanged` invalidates pending host validation; legacy
single-pick `selectionMode = 'constraint'` and `selectionMode = 'term'` remain available). CED's
default dialog assigns the field's set to `fieldConstraints`, restricting search through
`bioportal/integrated-search` with one chip per constraint; without `fieldConstraints`, multiple
fixed `sources` appear in a vocabulary/release selector so two pins of the same acronym stay
separate. The picker validates supplied drafts and edits before Done (flagging invalid IDs,
releases, depths, actions, duplicates, disabled types, and caps per row while keeping invalid rows
removable) and scopes in-flight search, version-history, and hierarchy requests so stale replies
never overwrite newer state.

**What the picker reads.** `POST /search` answers all constraint types at once (current or pinned
release) and describes every searched source; `GET /search/hierarchy` returns ancestry for one term
(full schemas live in [The Search API](./TERMINOLOGY-REFERENCE.md#the-search-api)):

```bash
curl -s -X POST http://localhost:9004/search -H 'Content-Type: application/json' \
  -d '{"query":"melanoma","limit":25}' | python3 -m json.tool | head -40
```

Omitting sources searches the corpus via the index; naming a source reads its snapshot, accepts a
pin, and returns full ancestry. `includeVersions` is requested lazily when a row opens its release
list rather than on every corpus search. Both `POST /search` and `GET /search/hierarchy` are
deliberately unauthenticated (unlike `/bioportal/ontologies` and `/ontologies/{acronym}/versions`,
which require an API key — which is why the picker fetches release histories via `/search`). The
picker suppresses unscoped requests shorter than three characters client-side (lifting the floor
when narrowed to a source), so server logs show no requests for the first two typed characters of an
unscoped search.

### Running the Picker

```bash
npm --prefix "$CEDAR_HOME/cedar-embeddable-value-constraint-designer" install
npm --prefix "$CEDAR_HOME/cedar-embeddable-value-constraint-designer" start
```

Serves the development host on port `4500` (`src/index.html`, standing in for Template Designer;
`?mode=constraint` exercises the legacy single-selection contract). `proxy.conf.json` proxies
`/search`, `/bioportal`, and `/properties` to `http://localhost:9004` to keep requests same-origin.

**The proxy target is read once at startup.** Changing the target or restarting the terminology
server on another port requires restarting `ng serve` as well; otherwise every search returns 502.

### Building and Testing the Picker

CEVCD consumes `@org.metadatacenter/cedar-design-tokens` via Sass and shared font helpers (see
[`cedar-design-tokens/README.md`](../../cedar-design-tokens/README.md)). Full npm script tables,
fingerprint freshness checks (`npm run check:fresh`), zoneless `fixture.whenStable()`, portable
Vitest/Stryker runs, and i18n guard details live in
[CEVCD's development guide](../../cedar-embeddable-value-constraint-designer/docs/development.md).

Core operational gates (run inside `$CEDAR_HOME/cedar-embeddable-value-constraint-designer`):

```bash
PORT=4607 npm run test:ci     # lint, format, typecheck, unit+i18n, Unicode, packaging, builds, sizes, Playwright browsers, npm staging
npm run test:visual           # pinned ARM Linux Docker pixel baselines (run after test:ci / dist; required by reactor and CI)
npm run audit:prod            # production dependency advisories (kept outside test:ci, still fails CI)
```

Setting `PORT=4607` keeps the browser suite off the CED demo's default port `4599`. The browser
suite in `browser/` drives the built scripts under `dist-bundle/` with stubbed terminology fixtures
(no running stack needed; stubs must answer only the requested page because scrolling appends until
a short page arrives). `.github/workflows/test.yml` runs `test:ci`, `test:visual`, and `audit:prod`
on every push and PR.

Production bundles are unhashed because host pages load them by fixed name:
`cedar-embeddable-value-constraint-designer.js` and
`cedar-embeddable-value-constraint-designer.host-fonts.js`, each with a SHA-256/size manifest.
Authoritative size limits live in
[`scripts/check-bundle-size.mjs`](../../cedar-embeddable-value-constraint-designer/scripts/check-bundle-size.mjs)
and [`angular.json`](../../cedar-embeddable-value-constraint-designer/angular.json); update matching
limits together only after reviewing measured growth. Because the component renders into one shadow
root, CSS class names form a single shared namespace — check existing rules before reusing generic
names such as `empty` or `label`.

### Font Registration

The default bundle's `FontRegistrar` calls `@org.metadatacenter/cedar-design-tokens`'s
`registerFontFaces(document, nonce)` to register CEDAR Roboto 400 and 500 once in the document head
for all components on the page (avoiding duplicate font bytes inside shadow roots).

The `host-fonts` variant registers no faces; its host must load the token package's Sass `fonts`
export or compiled `fonts.css` at document level (global styles in `angular.json` do not replace
document-level font registration in an embedded host). Load only one bundle variant per page — both
register the same custom elements. See
[CEVCD's README](../../cedar-embeddable-value-constraint-designer/README.md) for script and manifest
details.

### Releasing the Picker

For local frontend development, run `cedarcli build frontends`: the local reactor incorporates
uncommitted CEVCD changes directly without registry publication or pin updates.

**Development package publication (CEDAR Nexus).** CEVCD publishes development snapshots to CEDAR
Nexus as `@org.metadatacenter/cedar-embeddable-value-constraint-designer`, consumed via exact npm
aliases by `cedar-workspace` and `cedar-template-designer`. With a clean tree at pushed
`origin/develop`, run the gate and publish via the declared `cevcd` component:

```bash
PORT=4607 npm run test:ci
npm run test:visual
cedarcli publish components --component cevcd
cedarcli publish components --component cevcd --apply
```

The CLI derives the immutable dev version, rebuilds the staged package, publishes it, and updates
declared consumer pins for review without committing; with an active local reactor, it leaves
installed and served packages intact. Follow [Recording a Pin](FRONTEND-RUNBOOK.md#recording-a-pin)
for publication and activation rules.

**Public npmjs releases and build trains.** Public npmjs releases of
`cedar-embeddable-value-constraint-designer` run through `cedarcli release npm` — see
[NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md). Build trains also build, publish, and verify
CEVCD from captured commits with isolated versions and consumer wiring — see
[BUILD-RUNBOOK.md](BUILD-RUNBOOK.md).

## Research and analytics

Start with [TERMINOLOGY-LESSONS.md](TERMINOLOGY-LESSONS.md) for prior decisions, evidence limits,
and conditions for repeating a study, and the private
[research notebook](https://github.com/metadatacenter/cedar-research/blob/main/NOTEBOOK.md) for
preserved investigation findings.

Keep public repositories limited to methods, source code, and synthetic-example tests. Keep raw
captures, instance rows, credentials, and machine registrations outside Git.

### Checking public resource references

From `cedar-development` run `python3 ops/terminology/resource_reference_contract.py --check`
with the model, terminology and browser repositories beside it. This derives the reduced
reference from the shared constraint schema, checks the API definition and runs the
browser type check. Keep the endpoint’s URI restrictions and explicit aliases when
comparing the shapes. Run the editor’s resource reference round trips for JSON and YAML,
including pins, then the coordinator suite for retry, tab visibility and account changes.
Measure request and response bytes independently when evaluating conditional requests.

### Inventory of legacy value sets

Run `python3 ops/terminology/cedar_legacy_value_sets.py /path/to/SNAPSHOT.tar.zst` from
`cedar-development` on a trusted local snapshot. Keep the aggregate JSON with the private
audit. The inventory reads available templates, elements and fields, including inline
constraints, cached rules and other references to the legacy collections. Independently
check standalone definitions and saved answers. Exit 0 means the scan found no gaps,
1 indicates incomplete coverage and 2 means the archive could not be read. A successful
scan can still find dependencies. Compare the actual members and revisions whenever
counts disagree and before treating equal counts as equal choices.

For caDSR reconciliation, append `--plan /private/plan.json --review /private/NEW.json`.
Keep the review file private. It contains individual field locations and must be a new
file. Compare conflicting counts with the matching public ID and version. Check the
domain IRI, members and defaults even if one stored count matches. Review retired CDEs
separately from unsupported domains. An unreadable child schema leaves coverage
incomplete even when the parent was read. Resolve those locations before removal.

### FHIR ValueSet Corpus

The public HL7 FHIR ValueSets can be offered as published value constraints under
`Community Folders / FHIR`. They come from eight `CC0-1.0` HL7 packages, pinned by digest in
[the shared contract](https://github.com/metadatacenter/cedar-test-artifacts/tree/develop/contracts/fhir):

| Key | Package | FHIR | ValueSets |
| --- | --- | --- | ---: |
| `tho` | `hl7.terminology@7.5.0` | R5 | 2,540 |
| `r4` | `hl7.fhir.r4.core@4.0.1` | R4 | 1,316 |
| `r5` | `hl7.fhir.r5.core@5.0.0` | R5 | 788 |
| `extensions` | `hl7.fhir.uv.extensions@5.4.1` | R5 | 80 |
| `uscore` | `hl7.fhir.us.core@7.0.0` | R4 | 29 |
| `ips` | `hl7.fhir.uv.ips@2.0.0` | R4 | 36 |
| `genomics` | `hl7.fhir.uv.genomics-reporting@3.0.0` | R4 | 19 |
| `mcode` | `hl7.fhir.us.mcode@4.0.0` | R4 | 103 |

Together they hold 4,911 ValueSets under 3,763 canonical URLs. A deployment receives them in three
steps. The corpus is built and verified on disk, the code systems the ValueSets draw on are
ingested into the terminology store, and the ValueSets are imported as value constraints. The
[import summary](https://github.com/metadatacenter/cedar-research/blob/main/FHIRImport.md) in the
research notebook gives the counts per package and the reason for every ValueSet left out.

#### Building and Verifying the Corpus

Run [fhir_corpus.py](terminology/fhir_corpus.py) with Python 3 and `curl` from `$CEDAR_HOME`:

```bash
python3 cedar-development/ops/terminology/fhir_corpus.py fixtures
python3 cedar-development/ops/terminology/fhir_corpus.py build
python3 cedar-development/ops/terminology/fhir_corpus.py verify
```

`fixtures` checks synthetic definitions offline (also run by release-tooling CI). Only `build`
downloads missing packages; use `build --offline` to reconstruct a snapshot from cached archives.
`verify` reads pinned archives locally, recreates expected bytes, and verifies every file, selected
case, and inventory count. All commands accept `--contract DIR` and `--cache DIR` for isolated runs.

The default cache is `$CEDAR_HOME/.cedar/corpora/fhir`, storing archives under
`packages/<sha256>.tgz` and manifest builds under `snapshots/`. Read `indexes/value-sets.jsonl`
relative to the printed snapshot directory (each row gives canonical and business version, package
key, original resource SHA-256, relative `path` under `value-sets/`, and optional `expansion_path`
pointing to publisher-supplied expansions under `expansions/`); package metadata lives in
`indexes/packages.json`. The tool never calls a terminology service.

#### Ingesting the Code Systems

The importer accepts a ValueSet only when the terminology server holds every code system it
draws on, so ingest those first. Two sources supply them: the CodeSystems bundled in the HL7
packages, and seven open standards that no package carries. Ingest both into a candidate catalog
and promote it as any other ingest, through [staged promotion](#verified-snapshot-promotion-local--staging--production).

The bundled CodeSystems go in with `IngestJob --source fhir-package`, one package archive at a
time. Ingest the five packages `FhirPinnedCorpusVerificationTest` replays in its order (`r4`, `r5`,
`uscore`, `genomics`, `ips`), then `tho`, `extensions` and `mcode`. The test covers only those
five, so the other three are checked by their digests alone. Build `CP` as in
[ingesting](#ingesting), and set `CATALOG` and `SNAPSHOTS` to the
candidate:

```bash
MANIFEST="$CEDAR_HOME/cedar-test-artifacts/contracts/fhir/packages.json"
for key in r4 r5 uscore genomics ips tho extensions mcode; do
  sha=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["packages"][sys.argv[2]]["sha256"])' "$MANIFEST" "$key")
  java -Xmx10g -cp "$CP" org.metadatacenter.terms.ingest.IngestJob "$CATALOG" "$SNAPSHOTS" \
      --source fhir-package --set-latest \
      --package "$CEDAR_HOME/.cedar/corpora/fhir/packages/$sha.tgz" || break
done
```

Each package prints how many CodeSystems it ingested and reused. A CodeSystem identical to one
already held is reused rather than stored again. The five original packages yield 1,299 nonempty
canonical sources and 1,351 distinct snapshots. THO then added 316 and reused 603, the Extensions
Pack added 45 and reused 7, and mCODE bundles none. R4 and R5 `message-events` and R4
`v3-policyHolderRole` declare complete content without publishing any concepts. The `3.0.10`
ingester can register two empty snapshots from those entries, and replaying into a populated
catalog cannot remove one. Inventory any references to such a snapshot before reconciling it.

The open standards are UCUM, BCP 47, BCP 13, ISO 3166, ISO 4217, CVX and the NUCC provider
taxonomy, served as `external:*`. [build_open_standard_codesystems.py](terminology/build_open_standard_codesystems.py)
fetches each from an open authoritative release, writes it as a FHIR CodeSystem, and with `--ingest` runs
`IngestJob --source fhir-codesystem --source-system external --set-latest`. The
`--augment-from-fhir-packages` option adds the compound units, regional language tags and media
types the HL7 packages enumerate, without replacing the publishers' displays:

```bash
python3 cedar-development/ops/terminology/build_open_standard_codesystems.py \
    --augment-from-fhir-packages "$CEDAR_HOME/.cedar/corpora/fhir/packages" \
    --ingest --catalog "$CATALOG" --snapshots-dir "$SNAPSHOTS" --ingest-classpath "$CP"
```

Two traps arise when the candidate starts from a deployment's own catalog rather than a full
local store. The catalog records each new snapshot at the path the ingest was given, so run
`IngestJob` from the candidate directory with relative `catalog.sqlite` and `snapshots` arguments,
or the catalog names files on the machine that built it. A CodeSystem the catalog already holds is
reused by opening its snapshot file, so put copies of the deployment's held `snapshots/fhir` files
beside the candidate before ingesting `tho` or `extensions`. Reuse can also archive the new
release's notation map inside a held file. Those files change, and the promotion must install them
with the catalog.

Run `IngestJob CATALOG SNAPSHOTS --verify --deep` on the candidate before activating it.
`fhir:*` and `external:*` are already in `CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES` (see
[serving the store](#serving-the-store)), so restarting `terminology`
on the promoted store is enough to serve them.

#### Importing the ValueSets Into Community Folders

[import_fhir_valuesets.py](terminology/import_fhir_valuesets.py) creates the `FHIR` Community
Folder, shared read-only with Everybody, and one subfolder per package. It also creates a `FHIR`
category with one child per package. It then runs the artifact library's
`FhirValueSetDirectoryImporter` on each package in dependency order and publishes every ValueSet it
accepts, attached to both categories. ValueSets that use SNOMED CT or AMA CPT are always left out,
and `--exclude-system` leaves out another code system. The script takes the newest
`cedar-artifact-library` jar with dependencies under `target/`. Build it with
`./mvnw package -DskipTests` in that repository, or pass `--jar`.

The script has three modes. `--offline` plans against the terminology server alone and writes
nothing. `--dry-run` also reads the deployment, still writing nothing, and plans a package whose
subfolder does not yet exist as `--offline` does. `--apply` creates the folders and categories and
imports and publishes the value constraints. Always plan before applying, with the same work
directory:

```bash
WORK="$CEDAR_HOME/.cedar/fhir-import/$(date +%Y%m%d)"
python3 cedar-development/ops/terminology/import_fhir_valuesets.py --dry-run --work-dir "$WORK"
python3 cedar-development/ops/terminology/import_fhir_valuesets.py --apply --work-dir "$WORK"
```

The admin key comes from `--api-key`, `CEDAR_API_KEY` or `CEDAR_ADMIN_USER_API_KEY`. The service
addresses default to the local `.orgx` stack. For another deployment, pass `--terminology-url`, `--resource-url`,
`--user-url` and `--group-url`, and add `--insecure` only for local certificates. The Community
Folder flag is set through Neo4j's HTTP endpoint, by default on `127.0.0.1:7474` with
`CEDAR_NEO4J_USER_PASSWORD`. Against a remote deployment, run the script where that endpoint is
reachable, or pass `--skip-community-mark` and set the flag afterwards as `cedar` on the host, with
`MATCH (f:Folder {_id: $id}) SET f.specialFolder = 'community'`.

The account that owns the key owns everything the import creates. The `FHIR` folder goes in that
account's home folder unless `--parent-folder` gives the identifier of another folder; production
keeps it at `/Shared/HL7/FHIR`. The account must also be able to create categories under `FHIR`.
Only the owner of the root category, CEDAR Admin, can create a top-level category. When another
account runs the import, have CEDAR Admin create the `FHIR` category first and grant that account
the editor role on it. The script finds the category by name and creates the package categories
beneath it.

The work directory keeps `published-refs.json`, which records each published ValueSet by canonical
URL and by canonical URL with business version. A ValueSet that includes another resolves the
reference through it, across packages, and a rerun with the same work directory publishes nothing
twice. Keep the directory for as long as the imported value constraints exist. Each package's
plan and results are under its key, and `overall-summary.json` totals them.

The 28 December 2026 import on a local stack published 4,440 of the 4,911 ValueSets and left out
471, 301 of them for SNOMED CT or CPT. Staging and production reached the same 4,440 on
29 December, once their stores held the code systems of all eight packages and the open standards.
Compare a new run with those counts and with the import summary. Then
check that a sample of value constraints downloads in both FHIR versions through
`GET /value-constraints/{id}/download?format=fhir-r4` and `format=fhir-r5`.

#### Changing a Pin

On a digest mismatch, retain the suspect archive for diagnosis and retry in an isolated cache.
Review the upstream release before changing a pin, update selected cases and expected counts
together, and rerun all three commands against a clean cache plus offline verification. Keep
licensed and authenticated collections such as VSAC separate from the public download.

### FHIR coverage experiment

After verifying the corpus, use the built Java 21 artifact library with dependencies, validator
classes, terminology application JAR, and TypeScript CommonJS distribution from `$CEDAR_HOME` with
Python 3.10+ and Node, writing each run to a fresh output directory:

```bash
out=$(mktemp -d "$CEDAR_HOME/.cedar/reports/fhir-coverage.XXXXXX")
for release in 4 5; do
  curl --fail --location --output "$out/r$release-expansions.tgz" \
    "https://hl7.org/fhir/R$release/hl7.fhir.r$release.expansions.tgz" || exit 1
done
python3 cedar-development/ops/terminology/fhir_coverage.py "$out" &&
python3 cedar-development/ops/terminology/fhir_members.py "$out" &&
python3 cedar-development/ops/terminology/fhir_report.py "$out"
```

The first pass exercises direct membership rules through both JSON-LD and YAML libraries using
reversible test IRIs (never publish these artifacts). The second verifies both expansion archive
digests and runs the offline Java evaluator with isolated code systems and read-only local snapshots
(the workstation must hold `HP`, `SO`, `NCIT`, `LOINC`, and `DCM`; compare recorded pins in
`membership.jsonl` before comparing runs). The final pass writes `verdicts.csv` and `summary.json`
(keep all outputs outside Git). A flat verdict describes rule structure; only the HL7 column
compares actual members to a published expansion, while the local column uses the same ontology data
for both computations. See the
[research notebook](https://github.com/metadatacenter/cedar-research/blob/main/NOTEBOOK.md) for
cohort limits.

## Planning refreshes

On development builds, generate a read-only due report before scheduling any provider
requests. Use an idle copy of `catalog.sqlite` and the matching `catalog.sqlite.refresh/`
directory with its `state.sqlite`. Run from `cedar-development` with a new output path.
These example intervals make publisher file checks less frequent than version list checks.
Choose intervals separately for the deployment and check quotas first.

```bash
python3 ops/terminology/cedar_catalog_freshness.py \
  --catalog /private/copy/catalog.sqlite --output /private/NEW.json \
  --due-at 2026-12-23T04:42:00Z --version-list-interval 1d --single-file-interval 30d \
  --publisher-files ../cedar-terminology-server/cedar-terminology-server-core/src/main/resources/refresh-sources.properties
```

The due report does not contact a provider or move a tag. Inspect excluded sources
and use the existing review and activation procedures for any refresh.

Check tag movements on the copy with the following query. A catalog that predates
the first recorded movement can lack `version_tag_event`. Do not create the table
during an audit or infer earlier activation dates from snapshot dates.

```sql
SELECT id, source_system, acronym, tag, previous_version_id, version_id, reason, recorded_at
FROM version_tag_event ORDER BY id;
```

An initial selection has no previous version. Removal has no new version. Compare
the history and final selections before and after each operation. Record each move in
the transaction that changes the tag. A repeated observation of identical content
can leave the tag unchanged. Use `recorded_at` for the operation and the publisher's
release metadata for publication dates.

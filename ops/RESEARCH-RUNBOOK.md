# Terminology runbook appendix · Research commands

Read the [terminology lessons](TERMINOLOGY-LESSONS.md) before repeating an investigation.

Run read-only terminology experiments over an immutable generation of the usage index. The Python tools below are offline analysis utilities without a cedarcli command. The evaluator lives in the terminology server's Java core. The Java process opens the local catalog and snapshots read-only. No production handlers, editor settings or approval state change.

Start with the [terminology runbook](TERMINOLOGY-RUNBOOK.md#research-and-analytics).
Open work belongs in the [terminology roadmap](TERMINOLOGY-ROADMAP.md#research-and-analytics).
See the [testing runbook](TESTING-RUNBOOK.md) for the verification layers.

## Scope and inputs

Use a single authorized local user. The permission scope is the scope of the captured archive. The index retains definitions and defaults. The reports contain identifiers, names and paths. Work in owner-only directories outside Git. The [research data rules](TERMINOLOGY-RUNBOOK.md#research-and-analytics) apply when packaging approved outputs. A scope string records provenance and does not enforce current permissions. Never serve these files on a shared endpoint. Recheck authorization before any reuse.

Start at `$CEDAR_HOME` with Java 17, Python 3.11 or later, and zstd. Use the exact archive name instead of a moving symlink. The examples use the local pilot inputs. Adjust paths to suit another authorized capture.

```bash
cd "$CEDAR_HOME"
umask 077
TOOLS=cedar-development/ops/terminology
WORK=.cedar/research
ARCHIVE=.cedar/snapshots/production/2026-11-16T0828Z.tar.zst
CATALOG=cedar-term/catalog.sqlite
python3 -B "$TOOLS/cedar_usage_index.py" build "$WORK/hubmap" \
  --folder HuBMAP --scope local-hubmap
python3 -B "$TOOLS/cedar_usage_index.py" build "$WORK/november" \
  --archive "$ARCHIVE" --kinds template element field --scope private-november
```

Each build writes an immutable SQLite generation with the corpus ID as filename, verifies it, then replaces `active.sqlite` atomically. Running the same import again checks the digest of logical rows against the previous generation. A failed import leaves the old pointer alone. A complete traversal can yield a **partial** inventory when individual artifacts are missing or malformed. Inspect the diagnostics before interpreting a denominator. Retain the named generation with the runs it supports.

### Query in either direction

```bash
INDEX="$WORK/hubmap/active.sqlite"
ROOT='https://purl.humanatlas.io/vocab/hravs#HRAVS_1000401'
python3 -B "$TOOLS/cedar_usage_index.py" query "$INDEX" --target "$ROOT" --summary
python3 -B "$TOOLS/cedar_usage_index.py" query "$INDEX" --target "$ROOT" --definitions
python3 -B "$TOOLS/cedar_usage_index.py" query "$INDEX" --key 4i.json
python3 -B "$TOOLS/cedar_usage_index.py" query "$WORK/november/active.sqlite" \
  --artifact-kind template --kind branch --acronym HRAVS --status bibo:published --summary
sqlite3 -readonly "$WORK/november/active.sqlite" \
  'SELECT artifact_kind,binding,count(*) FROM usage GROUP BY 1,2'
sqlite3 -readonly "$WORK/november/active.sqlite" \
  'SELECT kind,reason,count(*) FROM diagnostic JOIN artifact_revision USING(revision) GROUP BY 1,2'
```

`usage` has one row per declared terminology source. Match exact, case-sensitive identifiers. The original entry preserves source metadata and structured pins. `unpinned` includes omitted and blank legacy strings, `floating` means explicit latest, `declared` means a version token exists, and `invalid` needs review. Only a matching exact version ID establishes a fixed release for replay. Count distinct revisions and field occurrences separately. Standalone fields are independent artifacts. Query `field_occurrence` for literal-only fields. JSON Pointers address the source schema including nested array items. Fingerprints hash the full constraint object, including order and default values. Field numbers are local to a generation.

### Survey version bindings

Run this on an authorized inventory captured after the rollout to measure adoption. An older
inventory is useful as a control. Keep the aggregate output private.

```bash
python3 -B "$TOOLS/cedar_pin_survey.py" --database "$INDEX" --catalog "$CATALOG"
```

The survey verifies the logical rows, reports missing bodies, and partitions the indexed
references by artifact kind and publication status. `catalogId` requires the exact acronym
and version ID in the selected catalog. It measures a catalog match only. It does not test
the snapshot bytes, source authority or field membership. A declared token that fails this
test stays separate from floating, omitted and invalid versions. Each field contributes once
to its coverage bucket even when it names several sources.

Optionally add `--prior PATH` for an earlier inventory of the same input type, artifact kinds
and permission scope. Verify the capture order and authorization separately. The comparison
requires the same artifact key and nonempty identifier, field pointer and field ID (if
present), source kind, ordinal and entry apart from version. A draft-to-published change from
absent, null or textual latest to a matching version object is consistent with the current
freezer. Blank strings and structured latest objects do not meet that rule. Neither this
pattern nor a pin already visible in a draft identifies its author. Without an earlier capture,
the transition counts are null.

## Replay a change

Build the shaded application JAR from the same checkout as the core evaluator. The focused repository verification under the normal CEDAR development profile is `(cd cedar-terminology-server && ./mvnw verify)`. Use `cedarcli build java` for the complete estate. Select the resulting application JAR explicitly, excluding any original unshaded or stale version.

```bash
JAR=cedar-terminology-server/cedar-terminology-server-application/target/cedar-terminology-server-application-3.0.8-SNAPSHOT.jar
sqlite3 -readonly "$CATALOG" \
  "SELECT submission_id,version_id,released_at,file_path FROM snapshot WHERE acronym='HRAVS' ORDER BY submission_id"
A=362b96a031ed3105b34de21accc15639cf8add0a786cfd7cf9c678050d38aeb7
B=cc2ee268d0fadcbb598f4137ad20f9668a6087235772471eb61b3a5b7670350b
C=9e46b74d0bd94a821e5e25dbf40982f6d614e8d09814aa424fd416ac18a5bd27
python3 -B "$TOOLS/cedar_research_replay.py" --database "$INDEX" --catalog "$CATALOG" \
  --jar "$JAR" --output "$WORK/runs" --acronym HRAVS --baseline "$A" --candidate "$C" --policy DESCENDANTS
```

Use A→B and B→C to separate the two historical changes. Dates and publisher submission IDs may identify multiple local snapshots. The examples choose one exact ID per date explicitly. Each manifest identifies the SQLite bytes as well as the upstream source hash. Supply `--fixed ACRONYM VERSION_ID` once for each companion vocabulary with floating or unpinned references. Exact companion pins resolve independently and enter the manifest even when there is no floating assignment. Missing bindings and unavailable pins make an evaluation unresolved. Keep the same fixed versions across the comparison. Repeating the command verifies the saved results. The manifest includes the corpus scope, runner and JAR hashes. Preserve the actual JAR to repeat an exact run after rebuilding.

- The simulation substitutes only unpinned and floating sources. Author-declared pins stay intact. The observed artifact never changes. An unpinned field's original historical version remains unknown.
- For a separate adoption experiment, pass `--upgrade-baseline-pins` to the offline replay. Only pins matching both the selected acronym and the exact baseline version move to the candidate. Other pins remain fixed. Compare `simulatedPinFields` and the manifest with the ordinary run. A simulated upgrade preserves the declared release and the original floating flag. It requires a JAR that understands `upgradePinsFor`.
- `DESCENDANTS` omits a branch root. `INCLUSIVE` admits it. Direct value-set children exclude their root in both modes. Scalar classes match exact identifiers. Branch depth is measured in edges, with omitted or zero meaning unlimited. Duplicate paths through a union retain per-source evidence and count once. Each source supplies a deterministic shortest path. Actions affect membership. The original definition retains presentation order.
- The default evaluator guards against cycles and bounds expansion at 25,000 evidence entries with a separate cumulative path budget. It reads whole ontologies in pages of 512 IRIs within the budget. Oversized expansions, unknown pins, absent targets and unsupported constraints produce diagnostics. Never interpret an incomplete comparison as an empty difference. Metadata and path changes are reported independently of additions and removals.
- The Java adapter `org.metadatacenter.terms.research.ResearchReplay` accepts one JSON object per line with `constraints`, `before`, optional `after`, `policy`, optional `probes` and optional `observations` (an array of records, each an array of IRIs). Supply the catalog and allowed acronyms as process arguments. Results separate research decisions from exact verifier statuses. Observation codes absent from every selected snapshot are unresolved. For multivalued records, exclusion takes precedence over unresolved, then missing, then included. No picker lookup or scientific judgment is implied.
- The bulk comparison groups by fingerprint within the current run. `fields.jsonl` maps results back to each occurrence. `evaluations.jsonl` holds one result per fingerprint. `manifest.json` contains checksums and counts. Artifact totals by change category may overlap. Default checks use coded `termUri` values. Bulk comparisons do not infer recorded-answer coverage.

### Compare large branches and direct-child value sets

Use `--large-branches` for disk-backed traversal. Add `--companion-evidence` to keep each definition's SQLite evidence and change lists. The same switches work with [retained candidates](#compare-a-retained-refresh-candidate) on `cedar_staged_impact.py analyze`. Keep the explicit companion bindings and root policy fixed. To measure recorded answers, add `--observations "$OBS"` with the [observation index](#observation-index-and-saved-impact) from the same scope, corpus and usage inventory.

```bash
python3 -B "$TOOLS/cedar_research_replay.py" --database "$INDEX" --catalog "$CATALOG" \
  --jar "$JAR" --output "$WORK/runs" --acronym HRAVS --baseline "$A" --candidate "$C" \
  --policy DESCENDANTS --large-branches --companion-evidence --java-max-heap 256m
```

Choose the run ID from the result and a numeric `field` from its `fields.jsonl`. For a staged analysis use `$WORK/staged/runs/$RUN` and recheck the receipt with `cedar_staged_impact.py check`. The temporary staged catalog is discarded. For an ordinary replay, add `--catalog "$CATALOG"` to `verify` to check the source files as well.

```bash
RUN_DIR="$WORK/runs/$RUN"
python3 -B "$TOOLS/cedar_large_branch_impact.py" verify --jar "$JAR" \
  --run-dir "$RUN_DIR" --field "$FIELD" --verify-jsonl
python3 -B "$TOOLS/cedar_large_branch_impact.py" changes --jar "$JAR" \
  --run-dir "$RUN_DIR" --field "$FIELD" --category removed --limit 25
python3 -B "$TOOLS/cedar_large_branch_impact.py" explain --jar "$JAR" \
  --run-dir "$RUN_DIR" --field "$FIELD" --iri "$IRI"
```

The defaults allow two million source witnesses per side, depth 256, ten minutes and a 2 GiB working budget per definition. Allow additional space for cached inputs, retained results and observation processing. Above 100,000 members on either side, read the companion evidence for details. Without that evidence the field comparison is unresolved. A missing list or null count cannot establish an empty difference. The default whole-ontology limit is 25,000 concepts.

For a larger ontology in a field, pass `--large-branches --large-ontologies --companion-evidence` to replay or staged analysis. Both sides use the same disk-backed evaluator. Budget for every source witness, including duplicate support for one IRI across multiple sources. A term removed from one ontology may remain permitted through another branch, value set or exact class. Review the field's actual change lists and witnesses before counting losses. The source-only comparison below is useful for an independent check. It cannot establish the change in a mixed field by itself.

Read `observations_impact.json` separately. A coded occurrence, a distinct record and a field are different units. Report confirmed losses alongside unresolved slots and joins. A null total means the exact number is unknown. All retained evidence inherits the inventory's privacy requirements.

### Compare very large whole vocabularies

For a whole-ontology source above the evaluator's expansion limit, stream the two exact releases in binary IRI order. Use a matching private template inventory and observation generation. This example chooses specific NCIT snapshots for submissions 150 and 154.

```bash
python3 -B "$TOOLS/cedar_ontology_delta.py" --catalog "$CATALOG" \
  --database "$WORK/november/active.sqlite" --observations "$WORK/observations/active.sqlite" \
  --output "$WORK/deltas" --acronym NCIT \
  --baseline 1342959bd4c8b66cd67720199d83c9c2fffff5cf249d8aef822deea8d1426ed0 \
  --candidate b8d0c740da33ea43983d9d3e8787136d21fe784659e94ad8eef40514564f6afb
```

The comparison directory contains `summary.json` and `changes.jsonl`. Shared concepts appear in the change stream only when a preferred label, obsolete flag or replacement changes. The merge keeps one row per input in memory. The observation pass uses exact point lookups in each snapshot. Compare the eligible field count with all fields directly referencing the whole vocabulary. Only a single unmodified floating ontology can inherit the whole-source delta. Pinned sources, unions, actions and ambiguous identities are excluded and counted. The comparison uses its own output format and cannot stand in for a fully expanded field replay.

#### Mixed fields and controls

For a floating whole ontology combined with other sources or actions, add `--mixed-jar "$JAR"`
and one `--fixed ACRONYM VERSION` per available companion to the preceding command. Validate the
exact release IDs first. Preserve the selection across runs. For example, prepare the common
arguments and supply each reviewed companion in a shell array.

```bash
common=(--catalog "$CATALOG" --database "$WORK/november/active.sqlite"
  --observations "$WORK/observations/active.sqlite" --output "$WORK/deltas" --acronym NCIT
  --baseline 1342959bd4c8b66cd67720199d83c9c2fffff5cf249d8aef822deea8d1426ed0
  --candidate b8d0c740da33ea43983d9d3e8787136d21fe784659e94ad8eef40514564f6afb)
fixed=(--fixed LOINC "${LOINC_VERSION:?supply the reviewed release ID}")
python3 -B "$TOOLS/cedar_ontology_delta.py" "${common[@]}"
python3 -B "$TOOLS/cedar_ontology_delta.py" "${common[@]}" --mixed-jar "$JAR" \
  --policy DESCENDANTS "${fixed[@]}"
python3 -B "$TOOLS/cedar_delta_controls.py" --catalog "$CATALOG" --jar "$JAR" \
  --reference "$WORK/deltas/$REFERENCE" --mixed "$WORK/deltas/$MIXED"
```

Set `REFERENCE` and `MIXED` to the two printed comparison IDs before the control command.
Each saved mixed summary records its full `inputs.sources.fixed` map. Unspecified companion
versions stay unresolved. Declared pins remain fixed. The Java adapter accepts `membershipOnly`
with both version maps and a bounded array of IRIs. The response gives `included` only within
that batch. An unresolved side returns null. Do not combine this mode with expansion options.

Since the changing whole source contributes every concept it contains, only its added or
removed IRIs can change union membership when all other releases stay fixed. The tool checks
them in batches of 512 against the original constraints, including actions. It also checks
target existence when no membership changed. Each fingerprint has separate counts for net
additions and removals, removals preserved through another source, already available additions,
and terms excluded on both sides. The source stream retains label and metadata changes.
Defaults and observed codes are checked independently, even outside the change stream.
The field result remains unknown when the evaluator cannot resolve a source or a branch exceeds
its limit. Inspect `confirmedLosingRecords` alongside unresolved coded values. A null
`losingRecords` means the complete count is unknown.

The controls compare every eligible single-source result against the independent SQLite point
lookups. On a release pair with membership changes, they also test real changed IRIs on
synthetic fields with both releases pinned alongside the floating source and with deletions.
These controls do not assert that any author created such a field.

### Inspect results

Set `RUN` to the run ID printed by the replay. Query by changed field, file key or expanded member. `--field` takes a numeric occurrence from the first command. Use `--side before` or `--side after` to page its members. The inspector verifies result hashes and reads saved output only.

```bash
python3 -B "$TOOLS/cedar_research_inspect.py" "$WORK/runs/$RUN" --change membership --limit 5
python3 -B "$TOOLS/cedar_research_inspect.py" "$WORK/runs/$RUN" --term 'https://identifiers.org/RRID:SCR_016388' --limit 2
python3 -B "$TOOLS/cedar_research_inspect.py" "$WORK/runs/$RUN" --field "$FIELD" --side after --offset 0 --limit 10
```

### Trace missing targets and default failures

Use a saved bulk replay and an owner-only output directory. This investigation is offline.
For example, for the historical HRAVS comparison supply a separately verified NCIT snapshot.

```bash
python3 -B "$TOOLS/cedar_release_review.py" --run "$WORK/runs/$RUN" \
  --catalog "$CATALOG" --output "$WORK/reviews" --history \
  --reference NCIT 1342959bd4c8b66cd67720199d83c9c2fffff5cf249d8aef822deea8d1426ed0
```

`--history` checks every catalogued snapshot of the changing source. Repeat `--reference`
to check specific exact releases, including other vocabularies. The tool verifies the replay
in a temporary index and records the bytes of each snapshot inspected. A retained candidate
outside the catalog contributes its saved verdict only. Check its receipt separately before
treating it as current. The original comparison remains unchanged.

The command prints aggregate counts. The private file named by `review` groups field numbers
by definition with both sides' diagnostics, source routes and default checks. One field may
have several reasons. Multiple source routes for the same missing target remain ambiguous.
`exactMatches` uses zero-based indices into `inputs.releases`. The history, reference-only
and no-match counts partition distinct IRIs. The all, some and none counts partition fields
with missing targets by how many of their missing identifiers were found anywhere in the
selected snapshots. A match elsewhere, even for every target, cannot establish membership in
the field. Check the original source, version, scope, obsolescence and steward intent before
proposing changes. Catalog options for unassigned companions are leads for a new simulation.

### Repeated queries on a saved comparison

Build one derived SQLite file per verified run. Keep the files in a private directory outside source control. Use the inspector above as the reference reader.

```bash
DB="$WORK/indexes/$RUN.sqlite"
python3 -B "$TOOLS/cedar_research_index.py" build --run-dir "$WORK/runs/$RUN" --output "$DB"
python3 -B "$TOOLS/cedar_research_index.py" fields --db "$DB" --change membership --limit 5
python3 -B "$TOOLS/cedar_research_index.py" fields --db "$DB" --term 'https://identifiers.org/RRID:SCR_016388'
python3 -B "$TOOLS/cedar_research_index.py" members --db "$DB" --field "$FIELD" --side after --limit 10
```

The builder verifies both input hashes as it streams the files, rejects duplicate JSON keys and unmatched references, checks foreign keys and replaces the destination only on success. The version-1 schema stores the original report, field rows, side metadata, nullable difference counts and one evidence array per fingerprint, side and exact IRI. For raw difference arrays retain the original run. A reverse hit on a partial side is evidence of a match in one source. It cannot establish loss from the whole union. Each query opens the selected database read-only. The index remains historical when the source changes. Recheck the original receipt and verify the expected index digest before sharing any result.

For a replay that put large membership sets in companion files, explicitly import
the evidence with the trusted shaded terminology application JAR and Java 17.
Without this option the inline reader preserves the incomplete stubs. A missing
inline member cannot be interpreted as evidence that a term was lost.

```bash
python3 -B "$TOOLS/cedar_research_index.py" build --run-dir "$WORK/runs/$RUN" \
  --output "$DB" --companion-jar "$JAR" --java-max-heap 256m \
  --max-temp-bytes 2147483648 --timeout-seconds 600
```

The publisher verifies the file inventory, digests, definitions and side counts
and records the exporting JAR digest separately from the replay identity. The
published index is self-contained. Allow space for the old index, the new staging
file and SQLite temporary work. The staging limit defaults to 2 GiB. Each Java
export has a separate timeout. Retain the verified source run for audit and the
original change lists. Rebuild into a separate location when changing import
options. Never replace a live writable SQLite database.

### BioSample coverage fixture

Use the same archive and index. The fixture locates the single Human Package demo revision with 120,012 instance bodies, checks the input digests and selects records containing both coded identifiers and the lung IRI. It sends cell-type IRIs to the local evaluator and prints aggregate results. It retains no instance bodies or accessions.

```bash
python3 -B "$TOOLS/cedar_biosample_coverage.py" --database "$WORK/november/active.sqlite" \
  --archive "$ARCHIVE" --jar "$JAR" --catalog "$CATALOG" \
  --version b7f8737b79453d6e5736901ff74362e6b0918e27ad285a2fb1d07669dec9979b
python3 -B -m unittest discover -s cedar-development/ops/tests -p test_research_usage.py -v
```

For an unchanged fixture expect 1,113 coded lung records. The root, descendants and union should cover 338, 9 and 347 respectively. Unknown codes require separate mapping review. No one should use these counts as evidence that a broader field is scientifically preferable.

### Live branch offers

To check what the local terminology API actually returns, run the following on a development host with a healthy terminology service on port 9004. This is the one live probe in the research tools. Only a branch, version and query are sent over loopback. Use public examples and keep generated output private.

```bash
python3 -B "$TOOLS/cedar_branch_offers.py" --catalog "$CATALOG" --jar "$JAR" \
  --acronym CL --version b7f8737b79453d6e5736901ff74362e6b0918e27ad285a2fb1d07669dec9979b \
  --root http://purl.obolibrary.org/obo/CL_0000066 --query 'epithelial cell' --depth 0
```

Repeat at depth 1. Inspect the ordered identifiers from integrated retrieval and typed search, the root verdict from exact verification and the two offline expansions. The typed response depends on query text. A missing search match alone says nothing about eligibility. The probe rejects changing page counts, offsets and duplicate identifiers on a single branch. Capped or oversized responses leave absence unknown. These API results do not establish which options a browser displayed or a researcher chose.

For the rendered control, run `node tools/check-picker.mjs` from the private application
checkout with the local service up. The probe verifies the installed Workspace editor bundle
digest, uses the sibling CEE controlled-term fixture and passes the pin as a template version
object. It checks the first search page, selectable labels, clicked IRI in emitted metadata
and exact membership with the actual outgoing constraints. Repeat with the root explicitly
listed as a class. A synthetic selection measures what the client can record. It is separate
from what a scientist chose historically and what they should choose for a given experiment.

## Observation index and saved impact

Use the variables from the usage and replay sections. The observation index is a private derivative of the same inventory generation and archive. Run these commands outside Git with the output directories below set to owner-only.

```bash
DATABASE="$WORK/november/active.sqlite"
OBS="$WORK/observations/active.sqlite"
python3 -B "$TOOLS/cedar_observations.py" build --database "$DATABASE" \
  --archive "$ARCHIVE" --output "$WORK/observations"
python3 -B "$TOOLS/cedar_observations.py" impact --observations "$OBS" \
  --run "$WORK/runs/$RUN" --output "$WORK/impacts"
```

For `impact`, use a template run computed from that exact November inventory. A HuBMAP local-draft run has a different corpus and must be refused. Impact is a separate attachment keyed to the saved result digests and observation index so the original run is preserved.

- For each captured instance, match the exact `schema:isBasedOn` key to one captured template revision, cross-checking the archive index. An exact join describes the captured pair. It cannot recover earlier edits made in place to an unversioned draft. Missing, conflicting or ambiguous inputs count separately.
- `record` uses a local sequence number. `answer` stores exact coded identifiers by record, field, parent repetition indices and value ordinal. The `frequencies` view counts records separately from occurrences. Missing values, literals without a code and cardinality mismatches have separate states. No free text, original instance bodies or raw accession values enter these tables. Coded observations remain sensitive.
- Paired observations require sibling fields in one revision, the same parent repetition and single answers. The BioSample demo uses a hashed accession prefix and numeric block for folding. This is a proxy for nearby accessions. It is neither de-identification nor evidence that studies are independent.
- Ordinary observation impact includes `distinctRecords` for each state in each field and in the summary. Summary counts deduplicate across fields. A record with repeated answers can contribute several occurrences in one state and one record to each of several states. Read `summary.observedRecords` for the union. Never sum the states to estimate that denominator. Keep unavailable support in older attachments unknown. Recompute from the matching observation index for a new registration. Restrict access to the entire cohort even when small counts are suppressed.
- `lost` means an exact identifier is inside the baseline expansion and outside the candidate. `outsideBoth` means neither expansion contains the IRI. That alone cannot distinguish a wrong vocabulary, missing mapping and a true exclusion. `unresolved` marks an incomplete comparison. Do not infer safety from zero confirmed losses with incomplete evidence. Count distinct affected records across fields.

### Reconcile missing bodies and unexpected shapes

```bash
python3 -B "$TOOLS/cedar_observation_audit.py" --database "$DATABASE" --observations "$OBS" \
  --archive "$ARCHIVE" --compare .cedar/snapshots/production/2026-10-25T0237Z.tar.zst
```

Repeat `--compare` for other authorized captures of the same deployment. The audit reproduces malformed slots from archive bodies and groups them by the first failing parent or leaf in the same repeated context. It compares explicit previous versions separately from earlier captures at the same logical keys. The report distinguishes absent entries, 404 responses and changed bytes. Equal cardinality at a path does not prove equivalence between versions. No value is normalized.

### Review exact and mapped lung coverage

Run against the same demo generation used for the coverage fixture. Supply each additional vocabulary by exact version to look up original IRIs. Keep the result private. It contains the original codes, reference vocabulary labels, counts, obsolete flags and any replacement pointers. The recorded text stays out of the report.

```bash
python3 -B "$TOOLS/cedar_biosample_review.py" --database "$DATABASE" --observations "$OBS" \
  --archive "$ARCHIVE" --catalog "$CATALOG" --jar "$JAR" \
  --cl b7f8737b79453d6e5736901ff74362e6b0918e27ad285a2fb1d07669dec9979b \
  --fixed EFO b5eea11a140f75a5ae27eeea411a570b7afc730b264394c315a640d287ad792e \
  --fixed BTO 5a52f18d177cb04053b4ec957719e5857ba1e2e04660981624c0b53874ce7707
```

The result's `exact` counts use only CL. Presence in another vocabulary or a matching label never substitutes an identifier. With no review, `mapped` is null. To simulate reviewed equivalences, supply `--decisions PATH` containing the original `selection` object and a `decisions` array. Each entry requires `original`, `target`, `decision` equal to `equivalent`, and a nonempty `evidence` reference. Only unresolved originals and active targets under the pinned CL cell branch are eligible. The tool checks the input binding and structure. The scientific judgment and evidence review remain the curator's responsibility.

## Compare a retained refresh candidate

Use `cedar_staged_impact.py` for an on-demand advisory report. The example operates on OBI if a unique matching candidate exists. Add one `--fixed ACRONYM VERSION_ID` for each companion vocabulary whose release is known. Keep unassigned components explicit. A complete example with exact companion versions is in the private local investigation report.

```bash
python3 -B "$TOOLS/cedar_staged_impact.py" analyze --catalog "$CATALOG" \
  --database "$DATABASE" --observations "$OBS" --jar "$JAR" \
  --acronym OBI --policy DESCENDANTS --output "$WORK/staged"
python3 -B "$TOOLS/cedar_staged_impact.py" check --catalog "$CATALOG" \
  --receipt "$WORK/staged/$RECEIPT.json"
python3 -B "$TOOLS/cedar_staged_impact.py" candidates --catalog "$CATALOG" \
  --acronym OBI --compare-content
python3 -B "$TOOLS/cedar_research_inspect.py" "$WORK/staged/runs/$RUN" --change membership --limit 10
```

Use the receipt and run IDs from `analyze`. Recheck the receipt before treating a saved report as current. The inspector alone reads historical output. The check compares the active tag and source provenance, re-derives the worker's fingerprint from catalog, snapshot and raw source bytes, checks the refresh decision and checksums the results. Any discrepancy requires a new analysis. Changing a candidate does not erase historical evidence.

The analyzer reads `Ready` and `Review` entries. For `Ready` only the worker's exact approval fingerprint can match. For `Review`, use `candidates` to list verified copies. The optional `--compare-content` scans both the baseline and the copies, hashing concept identifiers with preferred labels, obsolete flags and replacements, and separately hashing asserted edges with predicates. The hashes ignore local numeric keys and SQLite layout. Equal hashes say nothing about definitions, synonyms, licensing or approval.

If more than one copy matches, supply the full `--fingerprint` from the list to `analyze` after reviewing its provenance. This selects a copy for the simulation only. The receipt remembers that choice and fails rechecking if the selected copy stops matching. Without a selection any ambiguity blocks analysis. A `collision` with the baseline or history always blocks replay because a single catalog cannot distinguish these snapshots for a pinned reference. A private catalog copy contains absolute references to read-only snapshots. Neither refresh state nor the live catalog, search index, approval or activation paths are modified. The analyzer does not run as a request handler or background scheduler.

### Reconcile a retained-candidate queue

Use one private output directory per cohort, policy and watch list. Pass the **same** arguments on every call. Append repeated `--acronym` options for additional watched sources and `--fixed` pairs for companion releases. A companion cannot also be watched in that queue. The example leaves companions unassigned, so fields that depend on them remain unresolved.

```bash
queue_args=(--catalog "$CATALOG" --database "$DATABASE" --observations "$OBS" --jar "$JAR"
  --output "$WORK/queue" --scope private-november --acronym OBI --policy DESCENDANTS)
python3 -B "$TOOLS/cedar_research_queue.py" poll "${queue_args[@]}"
python3 -B "$TOOLS/cedar_research_queue.py" work "${queue_args[@]}"
python3 -B "$TOOLS/cedar_research_queue.py" current "${queue_args[@]}"
```

For large mixed constraints, add `--large-branches --large-ontologies --companion-evidence` to `queue_args` for all three commands. The latter two switches require `--large-branches`. Changing the mode, retained evidence setting or evaluator invalidates the current decision. When observations are selected, the queue also checks the saved detail against the attachment and the exact observation index.

For an explicitly selected copy add `--select ACRONYM FINGERPRINT` to the queue arguments on every call. Each selection must name a watched source. If that copy disappears, the queue blocks until the selection is reviewed. It never substitutes another copy.

Polling reads the latest retained state. Intermediate events replaced between polls are skipped. A worker reconciles first, processes at most one pending item and verifies the result before publication. A second worker fails immediately. Interrupted jobs are retryable. Repeated checks of the same decision do not requeue it. Review blocked entries for ambiguous candidates, invalid ready revisions or changed source bytes. No scheduler is installed.

Always read via `current`. The queue file alone is a record of the last check. The command fails unless every selected job still verifies against the current candidate, baseline, companion releases, scoped input generations, policy, code and output checksums. Historical receipts survive invalidation. Checking the selected scope does not authorize access. Keep this work off the interactive search path.

## Compare frequency baselines

```bash
python3 -B "$TOOLS/cedar_context_replay.py" --database "$DATABASE" --observations "$OBS" \
  --catalog "$CATALOG" --jar "$JAR" --output "$WORK/experiments" \
  --cl b7f8737b79453d6e5736901ff74362e6b0918e27ad285a2fb1d07669dec9979b \
  --uberon fa30536bdf8fc85b7a9fab75a3c936e1f570c96784e3ad17b8363e4c43e314d9
python3 -B -m unittest discover -s cedar-development/ops/tests -p 'test_research*.py' -v
```

The research subset requires the tissue identifier in the chosen UBERON release and the recorded cell type under CL_0000000, descendants only. Both methods see the same eligible cases. The saved template can allow a wider union. Five folds keep each accession block together. Train on the other four folds, rank positive counts by decreasing frequency and exact IRI for ties, and use global ranks when tissue support falls below five. Unseen or unranked answers contribute zero to top-three recovery and reciprocal rank. The output includes the fold assignment digest and counts of excluded, unseen and fallback cases. This protocol measures recovery of historical choices before typing.

Use `--seed`, `--folds` and `--support` for sensitivity tests. The `abstain` method withholds the list below training support. Its primary rates retain every eligible case in the denominator. The conditional rates use issued lists only and remain null if none were issued. The paired table compares tissue with fallback against global frequency. Record-level splitting is a sensitivity check. `overlap.exposedCases` counts held-out examples with another member of their reference group in training.

To hold out reviewed groups, pass `--group-map PATH` with a private JSON object containing `observations` and `database` from the input manifest, a `unit` of `study`, `project` or `templateFamily`, and `groups` as an array of pairs `[localRecordNumber, opaqueGroupDigest]`. Supply one lowercase 64-hex group token per assigned record. Use authorized group assignments. No raw accessions or group names are needed. The primary analysis uses whole reviewed groups. Both comparison splits use the same cases. Unassigned eligible records are counted and excluded everywhere. The demo uses one template, so family-level validation needs a broader cohort. Never substitute random groups when the requested split cannot be formed.

## Compile and replay contextual tasks

Use a private working directory. Run the following synthetic example from `CEDAR_HOME` in Bash
after preparing the offline Java 17 engine per `cedar-research/context-engine/README.md`.
The optional engine checkout is the private terminology repository. The compiler itself uses
the existing usage and observation imports. The generated scenario and fixtures need no
deployment or database credentials.

```bash
umask 077
CASES=$(mktemp -d "$WORK/cases.XXXXXXXX")
python3 -B "$TOOLS/cedar_case_synthetic.py" "$CASES/input"
compiler=(python3 -B "$TOOLS/cedar_context_cases.py")
inputs=(--usage "$CASES/input/usage/active.sqlite" --observations "$CASES/input/observations/active.sqlite"
        --run "$CASES/input/runs/CL" --run "$CASES/input/runs/UBERON")
"${compiler[@]}" keygen --output "$CASES/key"
"${compiler[@]}" pin --task "$TOOLS/../tests/fixtures/context_cases/tissue_cell_type.json" \
  "${inputs[@]}" --output "$CASES/task.json"
inputs+=(--task "$CASES/task.json")
"${compiler[@]}" validate "${inputs[@]}"
"${compiler[@]}" build "${inputs[@]}" --key "$CASES/key" --output "$CASES/builds"
builds=("$CASES"/builds/*)
"${compiler[@]}" verify --build "${builds[0]}" "${inputs[@]}" --key "$CASES/key"
"${compiler[@]}" inspect --build "${builds[0]}"
"${compiler[@]}" replay --build "${builds[0]}" --engine cedar-research/context-engine/replay.sh \
  --output "$CASES/results"
```

Start a fresh workspace per experiment and keep its private key for reproducible groups.
Use a reviewed task and matching inputs for a real cohort. Specify each exact template
revision, field pointer, repeated parent, and context available before the answer.
`pin` records the resolved constraints, scope, generations, releases, side and branch policy
in a new task file. Read the pinned task before proceeding. Use `--study-map`,
`--project-map` or `--duplicate-map` at each binding step when the plan requires one.
The assay fixture demonstrates multiple contexts and repeated measurements.

`verify` without inputs checks the local files and manifest for changes. Supply all inputs
as above to check freshness and reproduce the bytes. The manifest alone cannot authenticate
the original data. Only complete inline expansions qualify. Companion-only evidence, a
missing release, an ambiguous revision mapping or an unavailable primary split stops the
experiment. Read the exclusion counts and unavailable comparison splits in the ledger before
interpreting recovery. A held-out recorded answer establishes neither what was offered nor
what a scientist should choose. Keep all generated files and results private. The editor
does not load experiment data.

## Standalone demonstration

The private application repository is `metadatacenter/cedar-terminology`. These commands assume
the local checkout is named `cedar-research`. Use its README for prerequisites. From the checkout
root run `npm ci`, `npm run build`, `npm run build:server`, then `npm test`. Run `npm start` to
inspect the demo on loopback port 4397. Restart any older demo process before checking a new
build. The Maven host inherits the CEDAR parent. It generates Swagger JSON and YAML from
Jakarta REST resources and the OpenAPI base. Keep both generated copies with their source.
Playwright checks the served contract and rejects direct requests for private data.

The seven read-only evidence operations are protected separately from the demonstration.
The local host has an empty registry and default-deny policy. An anonymous call to
`/api/research/evidence/runs` must return 401 with no-store headers. Never mount the test
principal in the web application.

For an approved offline comparison use `python3 -B tools/prepare-evidence.py` in that checkout.
Add `--output ../pilot-indexes` to rebuild from the compressed evidence into a new local
directory with a local registration file. Run
`python3 -B tools/check-evidence.py ../pilot-indexes/registration.json` to compare the
Java test driver with the original JSON Lines and generated OpenAPI schemas in memory.
Only bundled demonstration data is served. Keep
the observation database, staged reports and private field identities outside the browser build.

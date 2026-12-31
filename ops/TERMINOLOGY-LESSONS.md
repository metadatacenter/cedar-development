# CEDAR terminology lessons

Read this before proposing an investigation. Use the [roadmap](TERMINOLOGY-ROADMAP.md) for open implementation work and the [runbook](TERMINOLOGY-RUNBOOK.md) for procedures. Authorized collaborators can follow the [private research notebook](https://github.com/metadatacenter/cedar-research/blob/main/NOTEBOOK.md) for the studies, sample sizes, counterexamples and evidence behind these decisions.

## What a field means

**Check the namespace on each route.** A local search result and successful membership
check can coexist with a remote class tree or an unpinned expansion using different IRIs.
Probe both branch and whole-ontology retrieval, pinned and current releases, the selected
path and mixed-source fields. Keep incompatible identifiers local through failures.
See the [organism vocabulary cutover](TERMINOLOGY-RUNBOOK.md#organism-vocabulary-cutover).

**Check the parent ontology before retiring a module.** Some modules reuse the parent’s identifiers. An existing branch in a module field can identify the candidate root. Test answers against each source separately and against the combined rule, including fields with no answers. Similar term counts cannot establish that two releases contain the same choices.

**Read every answer at a candidate path.** A vocabulary can import another vocabulary's hierarchy. Filtering answers by the expected identifier prefix misses selections from that hierarchy. Compare the original and proposed roots, active descendants and labels. A direct binding to the imported vocabulary can preserve a category, whereas a field asking for a species may need a taxon. Replaying saved answers tests existing data. Establish the scope of future choices separately.

**Migrate an identifier with its field rule.** A TaxID can resolve in another release while the field's branch root disappears. Check each stored selection against its converted field, including companion sources. Distinguish an unavailable operand from an excluded answer. The same IRI prefix can occur in a module, a link field or a type declaration. Give each a separate scope.

**Check each copy before repairing a choice list.** A field identifier can occur at different paths with different selection rules. Target the parent and exact path together. The editor’s handling of competing defaults tells us what a new form displays. Recover the intended default from the source and matching copies where possible. Preserve every distinct answer and its order, check saved instances, and verify both YAML forms before tightening validation.

**Keep the resolution rule on each term occurrence.** An IRI can be a choice defined by one list and a vocabulary term in another field. Preserve the stored type, source string and any vocabulary binding separately. When testing a conversion, compare explicit choices, exclusions, actions and bound copies separately. Check that a default still resolves under the complete field. A successful JSON round trip alone cannot establish that a vocabulary is available. A list-defined answer with a release or binding attached needs explicit review before YAML export. Silently changing it into an ontology term changes which answers the field admits.

**A surviving target is a weak refresh check.** A branch can retain its root while gaining descendants or losing an imported default. Compare the complete field before and after, including pinned companions, unions and actions. Verify defaults separately. Then ask which recorded answers would be affected. Keep missing sources and unresolved joins visible. Zero confirmed losses has limited meaning when part of the comparison is unknown.

**Count the thing the reader cares about.** Evaluate a shared definition once, trace it to every field occurrence, then count distinct affected templates. For observations, distinguish coded occurrences from distinct records. A repeated field or a template that uses two changed branches can otherwise inflate impact. A floating constraint does not identify the release used at entry.

**Look for reusable constraints in ordinary fields.** A branch or an explicit list can encode a community convention even when nobody has published a standalone value constraint. Report whether repetition means multiple fields, revisions or independent families. Check purpose, order, release bindings and ownership before treating equal membership as evidence that a shared constraint would work.

**Keep four questions separate.**

| Question | Evidence |
|---|---|
| What is offered? | Query, release, page, rendered options and the submitted IRI |
| What is permitted? | Exact membership under the complete field definition and explicit root policy |
| What was observed? | Recorded identifiers in the authorized cohort, with unresolved values separated |
| What is scientifically justified? | Protocol, sample evidence and informed judgment |

A branch root can pass verification yet be absent from a descendants list. Test both behaviors before changing policy. Adding a broad parent can increase historical coverage and reduce required specificity. The author needs to see that trade-off.

## What a ranking should optimize

**Inspect every step of an ancestor query.** When versioned search is slow on deep hierarchies,
check SQLite’s recursive join as well as the final lookup. Keep the recursive row first so
each step uses the IRI index. A VM instruction budget catches repeated source scans without
depending on wall-clock speed. Verify the ancestor order, depth limit and source scope too.

**Label, source and answer are different decisions.** An author searching for a term first sees grouped labels, then sources within a label. Distinct sources can carry the same IRI, and one source can supply several matching IRIs. Measure the exact row as well as the ontology. In CEE a scientist is choosing a permitted answer for a particular sample. A common source gives little evidence for that answer.

**Protect historical lookup.** Prefer active text results while retaining the exact identifier path for obsolete terms. Test that a mixed constraint can retrieve the identifier before testing its rank. Preserve source and release identity. A missing candidate cannot be repaired by changing its score.

**Measure below the winner.** A ranker can move a disease above a pathway without changing first place. Check how many changed pairs were actually judged. Report gains, losses, ties and unjudged changes. Weight queries equally as a sensitivity check. A single topic with many judgments can dominate an average. Use independent review on fresh topics after using regressions to design a rule.

**Context needs a control.** Compare matching context with plausible alternatives for the same query. Repeated imports can share one assertion. Related templates can share design conventions. Hold out connected families, isolate shared creators where possible and freeze historical preferences before scoring. Separate candidate generation, prediction and scoring in offline replay.

## Decisions from the December 2026 investigation

| Status | Practical consequence | Evidence that would change the decision |
|---|---|---|
| Established | Compare the whole field, default and observations separately. Bind every conclusion to a release and scope. | Repeat contract checks when branch policy, actions or retrieval change. |
| Promising | Retain history with sibling fallback as the offline source-ranking comparator. Keep the current picker independent of the experiment. | Prospective choices from unseen families with the alternatives actually displayed. |
| Promising | Test optional suggestions on an empty field. Preserve ordinary search and deliberate selection. | Reviewed tasks comparing time, inappropriate selections and corrections across independent studies. |
| Inconclusive | Treat qualifier and contextual label changes as candidates. Keep general relevance claims open. | Independent judgments of ambiguous queries under stated user intent. |
| Parked | Avoid further hierarchy weighting, mapping expansion or confidence threshold tuning on the same samples. | Independent semantic evidence, reviewed identifier transitions or a new prospective cohort. |

**Confidence is a hypothesis.** A high general relevance score can suppress a useful specialist source. Compare against the strongest simpler rule and remove individual signals to identify what contributed. A label such as “high confidence” needs calibration before it can communicate risk to a user.

## Migrating caDSR constraints and bindings

**Follow the references before filtering an import.** Check workflow on the CDE and the exact domain revision separately. A released field can refer to an older or draft definition. Filtering the source before planning can renumber later CEDAR revisions without changing their rules. A definition unused by the new import can still be bound in a template, element or standalone field. Verify existing bindings, saved answers and predecessor links independently before retiring anything.

**Evaluate classification links separately from CDE eligibility.** A released CDE can be used by a training scheme. Even same-day caDSR exports can omit a referenced scheme or item. Compare the exact versioned paths against the source tree and verify that CEDAR loaded it. Keep valid assignments and report missing paths separately from failed writes. Matching on a label can attach a field to the wrong branch. Recheck unresolved keys on refresh because the importer attaches categories when creating a field.

**Test reference vocabularies with source examples.** Compare the returned identifiers with the required namespace and check that the source's own examples belong to the proposed branch. An ontology can include imported classes, and a named anatomical system can have parts outside its subclass hierarchy. Check the requested exported code or name separately, including character limits. Preserve explicit caDSR fallback answers alongside a confirmed branch.

**Check the served release before publication.** A local snapshot and a valid branch definition can coexist with a routing policy that excludes the release. Query the exact version through the destination service and test membership there. Treat an unavailable release separately from a rejected term. Preserve an unverified draft and its ledger so publication can resume.

**Check who created a list.** Match the resource ID to its import or conversion ledger. Filtering by an answer namespace can hide other choices and make two different lists appear identical.

**Distinguish the list publisher from the code system.** A list can enumerate codes from several vocabularies, and a newer import can mint different addresses. Trace the old set identifier and field path through the conversion receipts. Preserve the exact member IRIs and compare the complete offered set before binding to a replacement. Count saved selections by template, field path and IRI so that a different field using the same code does not inflate the impact.

**Established.** A caDSR domain identifier can appear on multiple fields with different stored term counts. An identifier or count alone cannot establish that the permitted answers agree. Compare the versioned source domain and its codes with the imported definition and each bound field. Where some rules still depend on unexpanded external vocabularies, report the comparison as unverifiable until the corresponding expansion is available.

**Established for the direct importer.** A reusable temporal definition supplies the datatype. Each field supplies its own granularity on creation. Check year-only and month-only inputs explicitly. Treat unknown clock formats, durations and quantities as unresolved until the source semantics are clear. An offline import plan alone cannot verify the initial request. Publish a sample through the API, read the fields back and replay it with both the original and a fresh ledger.

**Established for the audited caDSR exports.** Count repeated codes within a domain revision, then count affected fields separately. Combine current rows for an exact code only when their labels agree ignoring case and their complete ordered concept mappings match. Keep distinct groups as separate choices. Preserve the underlying rows. Withhold a domain if any code remains ambiguous. Never use a shared label or a matching count as proof of the meaning of an earlier answer. Exercise a fresh import and both forms of replay against isolated stores.

**Test simpler grouping rules against the whole catalog.** Matching codes and labels can hide choices with incomplete mappings. Require positive evidence for every concept and its origin and order. Compare the resulting groups to the current crosswalk and check stability with reversed input. A deterministic representative does not establish a preferred definition.

**Test answer identity separately from display.** Check both directions of the code-to-meaning mapping within every domain revision. Compare meaning metadata and membership separately across revisions. Preserve the exact submitted code and test URL normalization with a code consisting of a single period. Keep the source version in the crosswalk even when it does not distinguish answers.

**Preserve the revision when migrating answers.** The [direct importer](../../cedar-adapters/cadsr/docs/direct-cadsr-import.md#repeated-codes-in-one-domain-revision) uses the domain ID, the lowest numeric meaning ID in each group and the exact code for every answer IRI. A code alone can name several choices. A historical code-based IRI can resolve to different meaning IDs across revisions. Use the original domain public ID and version together with the full historical IRI, and withhold uncertain matches. Compare revision histories as well as rules. An earlier revision becoming eligible can shift later publication numbers in an empty destination.

**Established for duration text.** A clock reading cannot express elapsed time such as
`1 day, 2 hours`. The [duration text trial](https://github.com/metadatacenter/cedar-cadsr-tools/blob/develop/docs/direct-cadsr-import.md#experimental-duration-text)
preserves written units. A pattern mismatch marks a value invalid while still allowing a save.
Test both verdicts. Generic instance readers can preserve a typed `xsd:duration` literal, but that
round trip alone establishes neither a field type nor an enforceable value constraint. Check which
units survive conversion and whether a compound answer retains its meaning before migrating data.

**Check both directions before updating a FHIR reader.** The same generated
rules can hide changes to release diagnostics, canonical URIs and mapping
extensions. Replay the package plans, then export the eligible rules. Include
OID aliases and systems the selected catalog does not hold.

**Measure filtering separately from membership.** A short code can match
thousands of display labels. Check later pages and the ceiling flag before
treating a missing first-page result as a lost answer. For a known IRI, use
exact membership verification. When optimizing expansion, compare whole pages,
order, totals and diagnostics against the same catalog.

## Finding reusable constraints

**Established for explicit lists.** A name or description can omit every answer someone searches for. Distinguish finding a definition by its metadata, finding one that lists several answers, and verifying that it permits exactly those answers. A list can contain additional choices or different codes with the same display label. For an exact set, compare distinct answer identities within a revision. Evaluating branches, exclusions or ranges also requires the effective rules and any applicable terminology release.

**Established for listed answers.** Search indexes the labels and identifiers of the answers that a value constraint or a field lists in its own document. A query reaches them only through `[pv]`, so an ordinary search returns what it returned before. The [offline search comparison](https://github.com/metadatacenter/cedar-microservice-libraries/tree/257d0324340c35839b7f942895cce8b0272c7efb#value-constraint-search-comparison) measured the cost of the index. Count value constraints separately from bound fields, because each bound field holds a copy of its list. Each resource matches under its own permissions, including counts, so a match on a readable field does not disclose a private source.

## What a Release Pin Reproduces

**Verify a saved ID against the exact snapshot.** Release discovery groups extractions
of the same publisher bytes. An older extraction may still be the one a template
names. Verify that the source permits that ID and that the server can open its file.
Keep the picker grouped. Test a saved pin after a re-extraction, after removal of the
latest tag and with the file missing.

**Check the hierarchy behind a saved branch.** A complete list of codes can still
lose most of its parent links during conversion. FHIR CodeSystems can nest concepts,
declare a parent or child property under a local name, or use both forms. Read the
declaration URI, preserve multiple parents and compare the resulting edges with the
source. Check transitive descendants separately from active choices returned by the
server. An inactive ancestor can still lead to active descendants. Rebuilding the
hierarchy can change the snapshot ID without changing the declared release. Replay
the saved constraint against its exact pin before accepting a migration.

**Check the choices returned by the whole definition.** Compare complete sets of term
IRIs before and after a catalog change. Apply each referenced rule's inactive policy,
intersect simultaneous filters, combine inclusions and subtract exclusions. An empty
branch can coexist with choices from another inclusion. A repaired branch can also
change definitions that refer to it indirectly. For an empty result, repeat the
calculation with inactive terms included to separate retired choices from disjoint
filters and exclusions. Keep that diagnostic separate from the published rule.
When a server caps its results, check the changed terms individually and report the
limit on full-set verification.

**Compare the parsed assertions as well as the stored rows.** A stable concept count and
two matching replays can still conceal intermittent loss of a property label. Repeat the
same input in a different batch order. When a replay disagrees, preserve the failure, compare
assertions before storage and test the reader with order tracking disabled.

**Resolve source ownership before freezing a new release.** A vocabulary can reuse another
vocabulary's term namespace. Read the publisher's root declaration and check it against peer
distributions and registry aliases. A declaration can be a scheme in a vocabulary file.
A parser limitation, a missing declaration and a shared declaration require different follow-up. In an offline rehearsal, reversing the
order of the same inputs changed current source identities while preserving the content IDs.
Test both orders and an unchanged retry. On a fresh single-release catalog, verify the same
term with the current and frozen IRIs under both latest and exact selection. Test both
directions of system lookup separately. Preserve historical pins when a source genuinely changes.

**Established for the tested code and a paired sample of four releases. Not yet deployed.** A
content hash over the extracted model identifies what was extracted, not every input that decides
an answer. Test each operation promised as reproducible on its own: checking a stored identifier,
resolving a code, searching and browsing can each depend on different inputs. An unchanged identity
cannot validate a refresh, so compare search, pinned lookup and a clean index rebuild after one.

Give an excluded input that decides an answer an identity of its own, and return it with the answer.
Code resolution now does this with a code mapping: replaying every code of the sample under the
mapping it was first resolved with reproduced every verdict after a notation backfill that changed
most of them. When a pinned input is not held, report the answer as unavailable rather than give it
under another. Report a code that names several terms as ambiguous instead of choosing one.

Treat the document's location, imports fetched at extraction time, the parser release and ties
broken by document position as extraction inputs, and record them with each snapshot. Fix an input
before extraction where possible: read a document under a published base rather than its local path,
and archive every import an ingest fetches so that a replay reads the same bytes without the network.
In a local measurement, most releases that request a remote import extracted differently without it. Before relying
on a historical measurement, check which of its files still exist and whether the claim holds for
the current corpus.

**Prove what happened to each import.** An OWL reader can merge an anonymous
document into its parent. A missing entry in the final list of named documents
then needs investigation. Verify the archived digest, observe the parser consuming
that document and compare its axioms with a separate offline parse under the same
document IRI. Check that the parent retained every axiom and account for annotations
and further imports. Reject damaged copies in a negative test. Keep the release
on hold when this evidence is missing. Equal counts can conceal changed subjects
or a change from a property assertion to an ontology annotation.

**Review a branch as a set of permitted terms.** A namespace move may preserve
the entire named hierarchy under a branch. Test its root, descendants, edges
and filled values at the field's actual depth. Another publisher may retain the
familiar label on two unrelated classes. Compare the publisher's migration data
and old children against each candidate. Count newly allowed choices as well as
losses. For a narrower rule, verify both the permitted and excluded terms against
an exact version. Keep such changes separate from admitting the source.

**Compare the preferred label and replacement IRI separately.** A complete
match on label assertions can hide a change in the preferred spelling or
language. A source can also assert several `dcterms:isReplacedBy` values.
A deterministic choice among them does not establish publisher preference.
Compare the individual values by IRI and test the projected columns separately
on a disposable copy before approving a replacement.

**Compare parser upgrades at two boundaries.** Recompute historical IDs from their archived
rows and separately re-extract the same source bytes under each parser. Even a changed property
label can change the identifier while every class and edge stays the same. Check projections
for generated named identifiers, reverse the order of OBO terms sharing names with qualifiers,
and test identifiers that become indistinguishable after conversion. A parser warning can occur
without a placeholder reaching a stored row. Check the rows before drawing that conclusion.
Compare the full import closure and the root-only property pass separately. Check ontology
annotations as well as axioms. A parser can move a statement between the two and preserve
the projected rows even though its logical interpretation changes. Inspect the referencing
axioms before treating a new signature entry as a selectable property. A SWRL equality
test alone can introduce such an entry.
Check that insertion callbacks preserve source order before using them for label ties.
The Manchester reader can deliver the same labels in a different order from the file.
Review the complete set of competing source declarations again. For changed projections,
resolve both explicit versions on either side of a latest-tag switch and after rollback.

Verify every candidate and reused destination before moving a live tag, and preflight every
backfill target read-only before opening a writer so failures leave files, rows and markers
byte-identical. Preserve original ingestion timestamps across format migrations so historical
as-of-date selections and undated effective dates never shift with conversion order (`latest-first`
versus `all-first`). Separate format-equivalent pin migrations from identifier migrations (such as
workstation `file:` IRIs) so automated rewriters never touch unreviewed records, reconcile all
adjacent and backup catalogs before treating unreferenced files as orphans, and rehearse joint
store-plus-artifact rollback before touching staging or production.

Treat a format conversion as one logical release across both identities. Exercise tied dates,
competing publisher aliases, interrupted conversions and independently populated destinations.
Validate both members together before changing a tag. Recheck eligibility after enrichment.
An aggregate artifact count can hide an omitted collection or a skipped source. Reconcile both
mapping scopes and verify the expected post-image, including its revision, on every replacement.
Rehearse interrupted recovery on the actual database engine as well as an exported tree.
A catalog restore alone cannot undo in-place enrichment. Restore the original files and compare
the rebuilt index against the baseline.

## Current distributions and historical releases

**Established for the two reviewed sources.** Check the tag row, its target and
the retained files separately. Joining tags to snapshots hides a dangling
reference. A missing ordinary latest tag can be intentional when an explicitly
approved current distribution serves new requests. Verify the selected
distribution and test old pins under their original source key.

Count distinct IRIs, fields and instances before changing a hierarchy. An
explicit class alongside a branch can preserve the field's intended scope
when many answers use one class. A partial branch can still make the whole
rule unverifiable. Replay the full field with positive and negative examples
and obtain the owner's interpretation before changing what the field permits.

**Verify the source of a new pin.** A term IRI can appear in several ontologies.
The release found by looking up that IRI alone may belong to another ontology.
Check the exact ID under the selected source and confirm the term there before
attaching it. Include imported classes in publication tests and verify the
result again under the original source. Exercise explicit unversioned rules
separately, including mixed fields, unavailable sources and old pins.

**Separate stored pins from republication risk.** Count published templates,
explicit class entries and distinct source and term pairs separately. A floating
entry can have no stored error and still receive an incorrect ID on its next
publication. Replay the whole template because another unresolved entry may
stop publication first. Compare results under the actual source configuration.

## Qualifying a store and its callers

- **Preserve identity at each lookup.** A class constraint can carry a full ontology
  URL in `source`. Extract the acronym while retaining `sourceSystem`. Check both orders
  of an ordinary release and a current distribution sharing an acronym. A warning belongs
  only to the current distribution.
- **Check the relationship between a release and its codes.** NCIT has used two IRIs
  for its local code predicate. A predicate on a property can describe the property
  itself. Count codes on actual concepts and check the source of imported classes.
  A changed notation table can leave the content ID unchanged. Test the declared
  version, content ID and saved mapping independently.
- **Treat missing imports as missing evidence.** A later capture of a SKOS dependency
  can support a new release. It cannot establish the exact graph seen by an older
  extraction. A ZIP metadata companion that happens to end in `.owl` needs format
  and pairing checks before it can be excluded from document selection.
- **A startup check proves only that the server has something usable.** Compare the
  selected catalog with search and property slices. Test historical IDs and absent
  latest tags. Account separately for sources outside the serving selection.
- **Inventory more than the list field.** Look for classes, branches and cached rules
  that still mention a legacy collection. A disagreement in stored term counts is a
  reason to compare members. Equal counts alone also leave membership unresolved.
- **Exercise dismissal from the host.** Escape inside a picker and Escape from a
  surrounding dialog's header can take different paths. Test both before treating
  unsaved table edits as protected.

## Parser placeholders in a retained hierarchy

A retained snapshot can contain classes in the OWLAPI error namespace and still
pass the deep identity check. Search the original concept rows and the selected
index for `http://org.semanticweb.owlapi/error#*`. Keep those releases out of new
admissions. Test a replacement on a copy with a new identity. Compare the
complete sets of reachable concepts before and after removing placeholders,
including a second pass that omits obsolete classes. Preserve existing roots
and add a browse root only for a previously reachable, active class that lost
its last parent. QUDT explicitly describes `qudt:Concept` as its root class.
Adding it to the browse roots requires no new `rdfs:subClassOf` assertion.
Making every parentless class a root can expose previously hidden branches.
Check reachability, immediate edges and transitive closure independently.

Inspect the publisher file before attributing a placeholder to the local
parser. EMI explicitly declares an OWLAPI error IRI as a class and uses it as
the domain of a datatype property. Excluding the IRI from a picker cannot tell
us which class the publisher intended.

## Codes in an incomplete archive

An RDF literal asserted in a verified root document can establish a code even
when the historical import closure is unknown. Compare the exact subject,
predicate and literal with a second extraction. Restrict the result to concept
IRIs held by that release. A property can carry its own code. Test the resulting
[separate mapping](TERMINOLOGY-RUNBOOK.md#qualifying-codes-when-original-imports-are-missing)
against the default and every saved mapping before considering use. A later
copy of an import cannot establish what the original parser read.

An ontology can reuse many NCIT class IRIs without declaring the NCIT ontology
IRI. Resolve each ontology declaration under the document base, check competing
claims and keep disputed IRIs unassigned. Test unpinned conversion separately
from a request that already names the right release.

## Verifying the identity of the root document

Check the ontology IRI declared by the root against the IRI chosen by the
OWL parser. In QUDT 2.1.8 the ontology has an `rdfs:isDefinedBy` annotation
whose value is its own IRI. OWLAPI 5 can exclude this IRI when choosing among
the root and the targets of `owl:imports`. The result can be a collision
with an imported ontology, even if the import contains no axioms. Disabling
the import can hide the exception while leaving the wrong ontology IRI.
Test the IRI, version IRI, annotation and import set independently. Any parser
workaround needs its own scope, provenance and replay tests. Keep the normal
admission checks for missing imports and generated terms.

An archive can hold several legitimate entry points. A small utility ontology
may reproduce one historical release exactly while the main ontology describes
a different graph. Compare exact sets of class IRIs per release. A matching
count alone cannot establish the root, and a current distribution cannot
supply the missing context of an older extraction.

## Keeping the record useful

Preserve negative results and the reason to revisit them. Update the relevant decision when new evidence changes it, linking the earlier and later findings in the private notebook. Keep this page useful without private access. It contains general methods and conclusions only. See [research procedures and data boundaries](TERMINOLOGY-RUNBOOK.md#research-and-analytics).

## Replaying a source and moving the store

**Check every asserted successor.** A SKOS concept may have several
`dcterms:isReplacedBy` objects. A deterministic ordering can change whether the
selected replacement belongs to the vocabulary. Preserve the alternatives for review
and require evidence before redirecting saved answers. Compare preferred labels,
language tags and replacement IRIs independently.

**Check the selected document before changing definition extraction.** Join literal
annotations to the exact concept IRI. Compare predicate, language and normalized
text. Count blank literals, comments and imports separately. If the document supplies
no definitions, identify a source for them before changing the parser.

**Reconcile answers and targets before counting a source as compatible.** A larger
release can have millions of shared classes while losing most identifiers stored by
a field. Compare exact IRIs and complete branch expansions. A field that mentions
several sources can admit the same answer through another operand.

**Separate observations from tag changes.** Rechecking identical content can produce
a different code map. Verify that the retained file supports the observed mapping.
Record the reason for a tag change with the change itself. A publication date cannot
establish when an operator selected the release.

**Check path spelling after transfer.** Read the catalog's relative paths, transfer
using that list and check the destination one component at a time. A successful
local restore on a case-insensitive volume says little about portability to a
case-sensitive server. Check index selections, historical IDs and representative
search results as well as file digests.

**Verify the actual members before rebinding a constraint.** Equal counts can
hide different members. Conflicting counts can refer to the same domain. Verify
the canonical domain IRI, public ID, version, defaults and exclusions. Keep a
retired data element separate from a missing or unsupported domain.

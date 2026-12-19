# CEDAR Terminology — Roadmap

CEDAR serves terminology from a local, content-addressed store of ontology releases, and authors
constrain fields to terms, branches, ontologies and reusable value constraints. This roadmap tracks
the work that remains across that platform: the store and its ingest, search and ranking, the
embeddable term picker (`cedar-embeddable-term-picker`, CETP) and value-constraint designer
(`cedar-embeddable-value-constraint-designer`, CEVCD), and the value-constraint model they write.
Operating any of it is described in [TERMINOLOGY-RUNBOOK.md](TERMINOLOGY-RUNBOOK.md). Before
proposing an experiment, check the [research lessons](TERMINOLOGY-LESSONS.md) for earlier decisions
and evidence gaps.

The numbered items track only open work. The numbers exist for conversation and change when an item
is finished and removed. After the items, three reference sections describe what the work rests on:
[the model](#the-model) of versioned value constraints, [the Search API](#the-search-api), and [the
term picker's](#the-term-picker) agreed design. The investigations that shaped the model, including
the BioPortal reconciliation log, the ingestion tracker and the survey of other repositories, are
kept as a [research
finding](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/021-bioportal-reconciliation-and-ingest-sources.md)
in the private research notebook.

## Goal

Serve fast, reproducible, multi-authority terminology locally. Make every published template and
filled instance reproducible against pinned vocabulary releases. Rank terms, branches and
ontologies transparently across sources without favoring large vocabularies. Give authors a
minimal, accessible picker, and give curators value constraints they can compose, inspect, govern
and exchange with FHIR without CEDAR becoming a FHIR server.

## Release and Rollout

1. **Roll out the store with notations, source systems and FHIR CodeSystems after the next
   release, then move legacy `valueSets` onto value constraints.** The store now carries `skos:notation` and `oboInOwl:id` codes, the `source_system`
   key, and FHIR CodeSystem snapshots. The laptop's catalog and index were refreshed on
   2026-12-18. Do not copy `catalog.sqlite` or `search-index.sqlite` onto a host running
   pre-release code, because both schemas changed. Individual snapshot files are additive and can be
   synced ahead of the cutover to shorten the restart.

   Prepare the catalog on the laptop with no other ingest or index job running:
   1. Run `IngestJob --backfill-source-systems` once if any AgroPortal or EcoPortal snapshots were
      ingested under `bioportal`.
   2. Ingest the five pinned HL7 FHIR packages (`hl7.fhir.r4.core@4.0.1`, `hl7.fhir.r5.core@5.0.0`,
      `hl7.fhir.us.core@7.0.0`, `hl7.fhir.uv.genomics-reporting@3.0.0` and `hl7.fhir.uv.ips@2.0.0`)
      with `IngestJob --source fhir-package --package <tgz> --set-latest`.
   3. Generate `serving-snapshots.txt` and `serving-manifest.sha256`.

   Then move the store to the workstation and other development machines, to staging, and to
   production, in that order, following
   [Moving the Store to Another Host](TERMINOLOGY-RUNBOOK.md#moving-the-store-to-another-host). The
   schema check must print `3` on each host. Where FHIR CodeSystems are served, confirm that
   `terminologyStore.localOntologies` includes `fhir:*` or a wildcard. On each host, verify exact
   notation lookup (`E11.9`, `LA10-4`, `CHEBI:102166`), `/search/hierarchy`, `GET /code-systems`,
   `POST /code-systems/resolve` and index health. On production, also confirm that existing pinned
   `version_id` constraints still resolve.

   Three follow-ups remain once the rollout is verified:
   1. Add NCIT's local code property (`NHC0`) to `NotationProperties`, bump `NOTATION_REVISION`
      and re-backfill NCIT, which has no notations under `skos:notation` or `oboInOwl:id`.
   2. Backfill historical releases with `--backfill-notations-from-raw` without `--current-only`.
      Resolve the six current releases that failed: five multi-file archives with no
      `archive_master_file` (AAT, ICPS, OCDARWN, OCDARWNE, OCRE), the duplicate ontology IRI in
      QUDT2-1, and one release with no matching raw.
   3. Remove the laptop's rollback copies (`catalog.sqlite.bak-pre-notation-20261218` and
      `search-index.sqlite.bak-pre-notation-20261218`, about 9.7 GB).

   <a id="legacy-value-set-migration"></a>Once value constraints are deployed and enabled on staging
   and production, move every legacy BioPortal value set onto them, then retire `valueSets`. The
   2026-11-16 production snapshot holds 40,741 artifacts with non-empty `valueSets` (40,606 fields,
   112 templates and 23 elements): 41,086 `CADSR-VS`, 48 `CEDARVS` (37 by acronym, 11 by full IRI)
   and 12 `NLMVS` occurrences. Removing `valueSets` from the schemas before the migration would
   invalidate all of them.
   1. Delete the `CADSR-VS`-backed caDSR CDEs and recreate them through `cedar-cadsr-tools`, as
      value constraints holding explicit term lists and, where they apply, numeric and text rules.
      Item 17 settles the mapping and rehearses the import on staging; verify that existing answers
      stay valid before repeating it on production.
   2. Inventory every template, element and field still holding `CEDARVS` or `NLMVS` value sets,
      convert each value set into a value constraint with its list of terms, and migrate the
      schemas that use it, on staging and then on production.
   3. Confirm on a fresh snapshot of staging and of production that no stored template, element,
      field or value constraint carries `valueSets`.
   4. Then remove `valueSet` and `valueSets` from the meta-schemas
      (`value-constraint-meta-schema.json`, `template-meta-schema.json`,
      `element-meta-schema.json`, `iri-field-meta-schema.json`,
      `multi-instance-field-meta-schema.json` and `literal-field-meta-schema.json`), from the YAML
      readers, writers and documentation (`cedar-mkdocs`, `cedar-artifact-library`,
      `cedar-model-typescript-library` and `cedar-model-validation-library`), and from
      `cedar-terminology-server`, `cedar-embeddable-term-picker` and `cedar-embeddable-designer`.
      Update the remaining `CADSR-VS` and `CEDARVS` fixtures in `cedar-test-artifacts` and the
      Designer corpus.

Besides the rollout, the release carries the value-constraint work its first users need, a
whole-stack check of composition, and the work that would otherwise leave stored artifacts, instances or published pins
needing repair. None of it is a follow-up.

2. **Record where a filled term came from, starting with the release.** A published constraint pins
   the vocabulary release; the filled value does not. When an author picks a term, the instance
   should record which term and which release it came from, so that a value stays reproducible when
   its constraint said `latest`, and so that values from unversioned authorities such as ORCID, ROR
   and RRID carry their source. The recommended shape adds `sourceSystem`, `sourceIri`,
   `skos:notation` and a `version` (`id`, `effectiveDate`, `declaredVersion`) beside `@id` and
   `rdfs:label` on each value, whenever the value comes from a source:

   ```json
   {
     "@id": "http://purl.obolibrary.org/obo/DOID_9351",
     "rdfs:label": "diabetes mellitus",
     "sourceSystem": "bioportal",
     "sourceIri": "http://purl.obolibrary.org/obo/doid",
     "version": { "id": "63ef56df…", "effectiveDate": "2026-07-01", "declaredVersion": "2026-06-30" }
   }
   ```

   `@id`, `sourceIri` and `version.id` pin the value. `sourceIri` is needed because a content hash is
   unique only within one ontology. The pin can be resolved only while its snapshot is retained.
   Settle the open choices (inline fields or a separate provenance structure; per value, per field
   or per instance; always, or only under `latest`) in the instance schema and both libraries'
   tolerant readers, then capture the version at fill time in CEE from the terminology server's
   resolve-current response.
   Provenance not captured at fill time cannot be recovered later: every instance filled before
   capture starts stays unreproducible wherever its constraint said `latest`.

3. **Restore linking a field to a published value constraint in the designer.** The designer shows
   a bound field's provenance strip (view, change version, detach), but an unbound field has no way
   to bind: the "Use published value constraint…" trigger and its dialog were removed from
   `value-constraint-binding.component.html`, while `openPicker()` and `selectCandidate()` remain in
   the component. Restore the flow for every compatible field family, and check the field's default
   value against the chosen constraint. The binding picker must offer only compatible constraints,
   so make `/search?resource_types=value-constraint&publication_status=bibo:published` return
   `datatype` or filter by family. Add CEVCD to `cedar-component-demo` alongside. Item 1 moves
   legacy `valueSets` onto value constraints.

4. **Retire `uri` from the ontology constraint, backfill `iri`, and decide when `iri` becomes the
   key.** YAML names a BioPortal ontology by its acronym and states `sourceUri` only for an address
   outside BioPortal, but the Java model still requires `uri` (`OntologyValueConstraint`), the
   TypeScript builder requires it, the field schema requires `uri`, and the standalone
   value-constraint schema requires `sourceUri`. Two production templates address an ontology by its
   OBO PURL, which no acronym yields, so retiring `uri` needs those addresses repaired or given a
   home of their own, the model field made optional, and the editors to stop writing it.

   The stored half is a production repair rather than a code change. Readers already treat a
   missing `sourceSystem` as BioPortal and derive the rest from the acronym, so only `iri` adds
   anything. Rule 31 of `ops/artifacts/cedar_artifact_patch.py` (`detect_constraint_iri`) already
   looks up each acronym's canonical IRI in the terminology catalog and writes it where it can be
   derived. Run it against a production snapshot as a report first, listing coverage and the
   acronyms and `classes` entries with no derivable IRI, then apply it through the repair route
   under the production-data work on [BACKEND-ROADMAP.md](BACKEND-ROADMAP.md). Separately, decide when the
   canonical `iri`, rather than the acronym, becomes an ontology's key across sources.
   Every standalone value constraint published in the release stores this field, so settle its
   shape before the release rather than migrating it afterwards.

5. **Decide whether content identity should fold in one label or all of them.** `version_id` is a
   hash over the normalized model including each concept's single preferred label, chosen by a
   deterministic English-first rule, with the IRI fragment for unlabeled classes. Now that every
   language variant and synonym is captured, two releases that differ only in a French label or a
   synonym hash identically, and identity turns on a tie-break rather than on the vocabulary's own
   naming. There are three directions. Keep the single-label hash, which is stable but blind beyond
   the chosen label. Hash the full label set, so that any translation or synonym edit mints a new
   version. Or hash structure only (`includeLabels=false`) and treat labels as display, so that a
   pure relabeling is no longer a new version. Freeze-on-publish works under any of them; the
   question is what "the same release" should mean for a multilingual, synonym-rich vocabulary.
   Published templates already store these ids, and production has resolved them against the local
   store since 2026-12-09. Changing what the hash covers after more pins accumulate would need a
   mapping from every old id to its new one, so decide before the release, even if the decision is
   to keep the current rule and record why.

6. **Guard content identity against nondeterministic extraction.** Pinning, freeze-on-publish and
   cross-source deduplication all rest on one release extracting to one hash. Fixes so far have been
   made one case at a time, on synthetic fixtures. Add a standing test that extracts a handful of
   representative real ontologies twice and asserts equal hashes. Audit the other single-valued
   fields chosen from multi-valued annotations, as `replaced_by` was.
   A release that extracts to two hashes would split one set of pins across two ids.

7. **Name SKOS concepts that carry only `rdfs:label`.** The SKOS extractor takes a concept's name
   from `skos:prefLabel` alone (`RelationHierarchyExtractor.recordLabel`), while it stores
   `rdfs:label` values only as additional names. A SKOS vocabulary that names its concepts with
   `rdfs:label` therefore gets IRI-fragment names: 1,450 concepts in 10 ontologies, led by
   FAST-EVENT-SKOS (865), FAST-FORMGENRE (250) and FAST-GENREFORM (245). Fix the extractor and
   re-ingest those ten. A re-ingest mints new version ids, which is correct because the stored
   labels are part of each release's identity. Picked terms store their label in artifacts and
   published templates pin these releases, so until the fix lands every pick from them writes a code
   where a name belongs.

8. **Drop moves from controlled-term result actions.** A field's actions apply to the combined
   result of all its constraints. Exclusion stays: per-source exclusions on ontology and value-set
   constraints are honored across search, retrieval and membership, and standalone value constraints
   use a top-level `exclude` instead. A move ("put this term at position N") cannot mean what it
   says. Both search paths read up to 1,000 results per source into a window
   (`IntegratedSearchWindow`), apply the actions, then page, so a position refers to one query's
   window rather than to the ontology, and differs between two queries. On the local path, a moved
   term that the constraint does not return is looked up in the latest release even when the field
   pins an older one. FHIR has no equivalent: it orders only an explicitly enumerated list of
   concepts and leaves the order of an expansion to the server.

   Remove the move action from authoring: CEVCD's term picker offers a "move" mode that writes
   `{action: 'move', to: N}`, and that mode goes, leaving delete. Readers in both libraries keep
   accepting stored moves and write them back unchanged, so no stored artifact becomes invalid.
   Audit the production snapshot for how many fields carry moves, then stop applying them to search
   and retrieval results. Where an author needs a fixed order, they enumerate the terms, and the
   order of the explicit class entries is the order the field presents. A short list of preferred
   terms shown ahead of query results can follow if authors ask for one. Every field saved with a
   move before the release adds to what stays behind as dead data, so this lands with the release.

9. **Cover composition in the value-constraint journey.** Both servers evaluate `reference`,
   `intersection` and a top-level `exclude`, and their suites test it, but no whole-stack journey
   does. Extend `ops/e2e/value-constraint-journey.mjs` to publish a constraint that references
   another, intersects and excludes, then check search, retrieval and membership through the
   running stack, that the referenced constraint cannot be deleted while it is referenced, and that
   a private constraint referenced from a public one is served from its snapshot rather than
   exposed. The journey then runs on every release instead of once by hand.

## Value Constraints

A value constraint is a reusable, versioned artifact that defines what a field may hold: coded rules
over classes, branches and ontologies, or a string, numeric, temporal, duration or boolean domain.
CEDAR takes the strongest ideas from FHIR `ValueSet`, VSAC, caDSR and ontology tooling and exchanges
FHIR JSON at the file boundary, without aiming for full FHIR conformance. CEDAR already goes beyond
`ValueSet` in content-addressed release pins, numeric branch depth, access control and
reference-safe deletion, and in non-coded domains. Against the five-package HL7 corpus, the flat
rules CEDAR could already express covered 1,880 of 2,188 ValueSets (85.9%); the [coverage
study](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/020-fhir-coverage.md)
and [capability
matrix](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/018-fhir-cedar-value-constraint-matrix.md)
give the method and limits. Prefer one rule across inline and standalone constraints to special
cases kept for compatibility.

10. **Show what a value constraint resolves to, and what changed between versions.**
    - **Expansion.** Expose `ConstraintEvaluator` as a stateless `POST /value-constraints/expand` on
      the terminology server, which lets CEVCD preview an unsaved draft, and as
      `GET /value-constraints/{id}/expand` (with an `/open` variant for OpenView) on the resource
      server, which enforces access and resolves references. Support `filter`, paging up to 200,
      `activeOnly` and `lang`. Return each member's IRI, code, display, system, version and inactive
      flag, with a total that says when it is capped. Evaluate local snapshots only, and report other
      sources as unavailable.
    - **Preview.** Add a paged "Preview expanded terms" view to CEVCD and OpenView, with a text
      filter, the total, and a bounded CSV or JSON download that says when it is truncated.
    - **Membership.** Extend `TermMembershipVerifier` to composite rules, and accept a
      `(system, code)` pair as well as a term IRI, resolved through the CodeSystem registry. Add
      `POST /value-constraints/{id}/validate-term` on the resource server.
    - **Diff.** Expose `ConstraintEvaluator.compare` as `POST /value-constraints/diff` and
      `GET /value-constraints/{id}/diff?against={otherId}`. Show added, removed and newly obsolete
      terms, and label changes, in CEVCD's Version tab and in the Workspace.

11. **Add stewardship, governance and a deprecation lifecycle.** Extend draft and published with
    `deprecated` and `retired`, a `replacedBy` link to a successor's ID and version, and a change
    note. Show deprecation and the replacement in the Workspace, CEVCD, OpenView and the designer.
    Adopt the [shared artifact provenance](BACKEND-ROADMAP.md#shared-artifact-provenance) for
    publisher or steward and contact (distinct from `pav:createdBy`), purpose, license and copyright
    (needed for SNOMED CT, LOINC and redistribution), and ORCID, ROR and RRID links. Expose these in
    CEVCD's Metadata and Version tabs and in OpenView.

12. **Add standalone permissible-value lists.** A literal enumeration whose entries carry a code,
    a display, a definition, an optional concept IRI and an optional ordinal value would cover
    CEDAR's 522 recurring literal lists, caDSR and CDISC permissible values, Likert scales and small
    local code lists.

13. **Separate missing-value reasons from domain values.** Let a field attach a standard
    missing-value policy (Unknown, Not Applicable, Not Reported, below the limit of detection,
    aligned with HL7 `DataAbsentReason`) to a coded, numeric, temporal or duration field, instead of
    mixing "unknown" into the value set, as 1,669 caDSR constraints do.

14. **Add binding strength.** An optional `bindingStrength` (`required`, the default, `extensible`
    or `preferred`) on a field's binding would let an author accept out-of-set terms or free text,
    with an explicit warning in CEE and in instance validation, when a curated vocabulary lags new
    science.

15. **Find value constraints by the values inside them.** Promote the explicit-answer `[pv]`
    OpenSearch projection, validated offline in
    [finding 017](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/017-constraint-search.md),
    into live, permission-scoped search.

16. **Import and export FHIR R4 and R5 `ValueSet` JSON.** Convert between FHIR `ValueSet` (`compose`
    and core metadata) and CEDAR value constraints in `cedar-artifact-library` and
    `cedar-model-typescript-library`, using the CodeSystem registry. Translate CEDAR's spellings
    (`descendant-*` and FHIR's `descendent-*`; `descendant-of` with depth 1 and `child-of`; explicit
    `compose.inactive`), report unsupported rules and systems instead of dropping them, and keep
    CEDAR-only details such as content-hash pins in documented extensions. Add FHIR JSON to CEVCD's
    import and export, OpenView's downloads and `?format=fhir` on
    `/value-constraints/{id}/download`. Verify import, expansion, validation and export on a curated
    set of real HL7, US Core, IPS, Genomics Reporting and VSAC ValueSets, using authoritative
    CodeSystem and release mappings rather than the coverage experiment's test identifiers. Keep
    authorized VSAC data separate from published examples.

17. **Settle the caDSR mapping gaps, then run the import.** `cedar-cadsr-tools` now imports caDSR
    CDEs directly as versioned value-constraint bindings, without OWL, BioPortal or terminology
    calls. A full-catalog rehearsal against the 2026-07-01 export left 43 released CDEs in 19 domains
    without a faithful mapping:
    - **Enumerated by reference** (16 CDEs, 9 domains). caDSR ships only placeholder rows for
      external vocabularies: Uberon, NCI Thesaurus, ICD-10-CM, NCBI Taxonomy, OBIB and HGNC. Map them
      to ontology or branch constraints on the local store, with a policy for the bundled rows.
    - **Temporal formats and datatypes** (20 CDEs, 6 domains). The `rr` (AM/PM) time formats in
      `7169246v1` and `3412599v1`; variable-precision `HL7TSv3` in `5332931v1`; `TIME` with unit
      `min` in `2719039v1`, which is a duration; `DATETIME` with `decimals=0` in `2178085v1`; and
      `DATE/TIME` with `hh:mm` in `10428052v1`. Check whether the recent `hh:mm:rr` handling already
      clears the first.
    - **Floating-point values with length limits** (4 CDEs, 2 domains: `7771543v1` and
      `15099152v1`). These are refused, while length limits on other numeric types become
      warnings. Decide whether to align the two.
    - **Contradictory bounds** (3 CDEs, 3 domains). `3134663v1`, `6835333v1` and `2429797v1` are
      invalid upstream; keep refusing them, and report them to caDSR.

    Decide whether `--separate-code-meanings`, which recovers 357 released CDEs, becomes the default.
    Then rehearse the import on staging: reconcile source and destination inventories by caDSR
    public ID and version, compare effective rules, validate existing answers, review retired CDEs
    apart from conversion failures, and confirm that a second run on identical input creates
    nothing. Repeat it for production as part of the
    [legacy value-set migration](#legacy-value-set-migration) in item 1.
    Settle permissible-value lists and missing-value reasons (items 12 and 13) before the import, so
    the thousands of constraints it creates are written in their final shape rather than repaired
    afterwards.

### Deferred Until There Is Demand

These are left out of the core plan because they are complex, specific to FHIR, or of low return.
Nothing above blocks adding them later.

- **Traversal relations other than `is_a` on branch rules**, such as `part_of` for anatomy, evaluated
  over the snapshot's relation table.
- **Non-selectable grouping concepts**, captured outside content identity so that trees show them as
  headers while search and validation reject them.
- **Property filters** (`=`, `in`, `not-in`, `regex`, `exists`) over LOINC axes and OBO subsets.
- **`lockedDate`**, resolving unpinned dependencies as of a date. CEDAR already freezes exact pins
  on publish.
- **Archival expansion snapshots.** Content-addressed snapshots already reproduce an expansion.
- **A read-only FHIR terminology facade** (`$expand`, `$validate-code`, `$subsumes`), only if
  external FHIR clients need it.
- **Verification across the whole 2,188-definition FHIR corpus** against an independent FHIR
  server.
- **Typed external identifiers and versions**: FHIR canonical URL, VSAC OID, caDSR public ID, and
  business versions such as `4.0.1-ballot`.
- **Per-member designations and a constraint-level term language** (see item 32).
- **Richer non-coded domains**: UCUM or QUDT units and allowed unit sets, exclusive bounds, `step`,
  temporal and relative bounds, and hybrid domains such as a decimal or a coded qualifier.
- **Similarity-based discovery**: set overlap, numeric range and unit matching, and branch overlap.
- **Promoting a field's inline rules to a standalone value constraint**, in one action in the
  designer.
- **Assisted upgrade across templates**, combining a constraint's references with its diff to create
  drafts and rebind fields in bulk.
- **Local narrowing of a shared constraint** on one field, and R5-style additional bindings.

Some capabilities are out of scope. SNOMED CT ECL and description-logic reasoning need a dedicated
engine, so an import reports them as unsupported. CEDAR consumes code systems rather than authoring
them, so it does not author CodeSystems, supplements or `NamingSystem`s, and small local code lists
use permissible-value lists instead. FHIR XML, RDF and a full FHIR REST server, `FHIRPath`
invariants and profile slicing, contained CodeSystems, and `ConceptMap` authoring with `$translate`
are also outside value-constraint management.

## Store, Ingest and Identity

18. **Make NCBITAXON's identifiers compatible before serving it locally.** Existing templates and
    instances use BioPortal IRIs such as `http://purl.bioontology.org/ontology/NCBITAXON/561`, while
    the OBO release uses `http://purl.obolibrary.org/obo/NCBITaxon_561`. Establish a source-backed
    mapping or ingest a compatible representation; equal numeric suffixes alone are not verification.
    Keep NCBITAXON on BioPortal until class lookup, branch expansion, tree navigation and membership
    all preserve the existing identifiers, include the production identifier inventory in acceptance,
    and define pinned-release behavior first. The
    [cutover comparison](TERMINOLOGY-RUNBOOK.md#legacy-picker-cutover-comparison--2026-12-04)
    records the measured exposure.

19. **Decide how to serve terms that arrive only through imports.** Six classes and three branch
    roots that production resolves are absent from the local snapshots of CCONT, CHEAR, HHEARP, NDDO
    and DINTO, and templates and elements reference them 13 times. Eight arrive through the source's
    `owl:imports`, which BioPortal merged into its submission; the ninth is DINTO's `owl:Thing`,
    which BioPortal exposes as a class. One template also roots an OBI branch at `owl:Thing`. In a
    template, `controlledTermMembership` blocks saving on these terms, so these sources stay on
    BioPortal, where no constraint can pin a version of them. Fetching whole import closures was
    rejected. Choose between ingesting only the imported classes that production constraints use and
    leaving these sources on BioPortal.

20. **Resolve relative IRIs against a published base, not the ingest machine's path.** COGAT
    submission 8 declares its classes with relative IRIs and no `xml:base`. BioPortal resolved them
    against its repository file (`file:/srv/ncbo/repository/COGAT/8/cogat.owl#…`), and production
    artifacts store those identifiers. The ingest resolved them against the downloaded file's local
    path, so 4,051 of COGAT's 4,053 concepts carry a workstation path, and a term picked from that
    snapshot would store it in an artifact. Decide which base applies, BioPortal's published
    identifiers for a BioPortal-distributed submission or the retrieval URL, then re-ingest COGAT.
    CARRE's and ALLERGYDETECTOR's `file:` IRIs are different: their publishers wrote them into the
    source.

21. **Keep the served catalog consistent with what search offers.** Define a refresh and fallback
    policy so that BioPortal-backed search cannot offer terms that local detail and membership refuse
    as upstream releases advance, while preserving explicit version resolution. Decide whether and
    where to show source comments that BioPortal serves as definitions (TRANS, ACAS,
    Community_Nurses and Family, GEO), without treating every comment as a definition. Review
    BIBFRAME's publisher release, including its two retired title classes and a misspelled class
    reference, before promoting it. Gate each promotion with the missing-class probes and paired
    membership checks in `cedar_picker_matrix.py`, following the
    [promotion procedure](TERMINOLOGY-RUNBOOK.md#verified-snapshot-promotion-local--staging--production).
    Treat BioPortal's differences as evidence, not as behavior to reproduce.

22. **Promote the reviewed FLOPO release with its history and browse coverage intact.** Merge the
    local candidate into staging's catalog, keep its historical snapshots and the RO and TRANS
    per-version identities, rebuild FLOPO's slice of the index, and verify search, browse, selection
    and old-version pins. The source, content and hierarchy review is in the
    [December 5 assessment](TERMINOLOGY-RUNBOOK.md#held-releases-and-provider-exceptions-local-review-2026-12-05).
    Keep imported-identifier retirements explicit in the comparison, and do not force the new
    release to match BioPortal's counts. Production promotion is a separate decision after staging
    accepts it.

23. **Ingest from more sources, and restore the refreshes that failed.** Bulk-harvest the remaining
    OLS `fileLocation`s with `ops/terminology/harvest-ols-ingest.sh --max N`, and add another
    OntoPortal instance such as EcoPortal or IndustryPortal, each of which needs its own API key.
    Keep each current release served until its replacement passes the
    [searchable-release checks](TERMINOLOGY-RUNBOOK.md#searchable-release-refresh-workflow). Four
    sources are blocked:
    - **AAT.** The legacy ZIP endpoint times out. When Getty publishes its
     [new bulk exports](https://data.getty.edu/vocabularies/docs/#data-downloads), check whether the
     Linked Art JSON-LD or CSV distribution keeps identifiers, multilingual labels and hierarchy
     before adapting the importer.
    - **GEMET.** Both the latest and the versioned
     [EEA exports](https://www.eionet.europa.eu/gemet/en/exports/rdf/) returned HTTP 503. Retry, and
     verify that the multilingual SKOS export is complete before switching.
    - **CPONT.** The canonical OWL URL and the 2024-05-21 version IRI both redirect to a GitLab
     sign-in page with HTTP 200. Obtain a public release or an authorized download from the
     publisher.
    - **PR.** BioPortal's direct transfer cuts off near 1 GiB. Confirm that the service returns real
     bytes for range requests before attempting a resumed download, and compare a complete
     1,279,414,670-byte submission 94 with the reviewed publisher file, keeping each source's
     provenance distinct.

24. **Backfill releases for the largest ontologies.** Every ontology under 400,000 classes now
    holds several recent releases, and NCIT holds one per year from 2007. DDSS (807,000 classes),
    GAZ (669,000) and NCBITAXON (2.85 million) hold two to four apiece. Each needs its own heap and
    download timeout; NCBITAXON took 40 GB and 82 minutes. Run them one at a time with the server
    stopped, and never rebuild the ingest classpath while an ingest is running.

25. **Follow sources that move, and set a retention budget.** Every harvest so far has been run by
    hand. For sources that list their versions (BioPortal and other OntoPortals, GitHub releases),
    poll the list on a schedule and ingest what the catalog lacks, using
    `harvest-github-releases.sh` and `backfill-tail.sh`. Re-read single-file sources such as OLS
    `fileLocation`s far less often: the 2026-08-20 OLS pass found new content in 8 of 120. Decide how
    many intervening releases to keep for fast-moving sources (MEDGEN releases weekly), and which
    unpinned snapshots to drop. Make the tooling distinguish an ingest meant to move `latest` from
    one meant only to add a comparable release; today the operator restores tags by hand. Automate
    archival of superseded staging evidence only after checking catalog references, approvals,
    historical pins and review requirements.

26. **Give the title-less ontologies a name.** Thirteen ontologies declare no header title and still
    show their acronym in the picker: VODANANIGERIA, MCHVODANATERMS, DSIP_FL_7, ETHANC, M4M-CHAR,
    OCDARREUSE, OCDARV1, OCDARWN, OCDARWNE, OCDO, RDL, REGN_BRO and STY1. No source supplies one, so
    each needs a hand-assigned title written to `ontology_source.name`. This is cosmetic and low
    priority.

27. **Index a manual re-ingest automatically.** The server's refresh pipeline indexes a candidate
    and publishes the catalog and index together. A re-ingest run directly with `IngestJob` still
    leaves the index behind the catalog until `SearchIndexJob` runs. Either make every re-ingest go
    through the refresh pipeline, or have `IngestJob` update the index slice it changed.

28. **Refuse to serve an empty catalog as an enabled store.** The server now opens a missing
    catalog read-only and falls back with an error. An existing file that is empty or carries no
    schema still has `initSchema` applied and is served empty, and the startup log reports the
    store as enabled from the allowlist rather than from what the catalog holds. Check the schema
    before opening, and log what the store actually serves.

29. **Proxy the ontologies the store cannot hold.** `proxied` is a designed availability state the
    server never produces. A source the store does not hold, including the UMLS-licensed SNOMEDCT,
    MEDDRA, RCD and ICPC2P, is reported unavailable. Reporting it as proxied while returning none of
    its terms would be the silent wrong answer the state exists to prevent, so the state waits until
    something fills it.

30. **Extend targeted EPA PFAS coverage when a study needs it.** Reconcile SRS's draft Method 1633
    list with the final EPA Method 1633A analyte panel before offering it, and assess further panels
    one at a time rather than exposing the whole CompTox list catalog. Define a reviewed refresh
    policy and a membership-change report before automating updates. Preserve published pins, and
    keep a CEDAR retrieval date distinct from an EPA release. The import procedure is in
    [Targeted EPA PFAS Value Sets](TERMINOLOGY-RUNBOOK.md#targeted-epa-pfas-value-sets).

31. **Persist the CompTox substance registry.** The bridge server rebuilds its registry of about
    14,700 substances from the CompTox API on every start, in batches of a thousand, into memory
    (`SubstanceRegistry`). The load takes about ninety seconds, depends on the third party and the
    API key at that moment, and repeats a download of slowly changing data. The health check no
    longer fails during the load, and PFAS requests answer 503 with `Retry-After`, but this is not a
    readiness check. Persist the registry, for example in SQLite as the terminology store does,
    refresh it on a schedule or when stale, and separate readiness from liveness.

32. **Decide the remaining multilingual options.** Capture, serving with `lang=<code>` on the class
    and integrated-search endpoints, and the label backfill are in place. Three options were deferred
    by decision: `lang=all` returning a `{lang: value}` map, `lang=` on the public search and tree
    output, and honoring a submission's `naturalLanguage` as the default instead of preferring
    English. A field cannot yet say which language it presents terms in. A key such as
    `termLanguage` in the value-constraint YAML would map onto the `lang=` the editors already send,
    and the picker would send it too.

## Search and Ranking

33. **Order terms by why they matched, on every path.** The search index orders an exact preferred
    label ahead of an exact synonym, other exact names, whole words and prefixes. Two paths do not.
    The snapshot path, which serves pinned releases, still places synonym-only matches last and
    orders them by preferred label. The cross-source merge (`Util.sortByClosestMatch`) still orders
    by preferred-label containment and edit distance (`SearchResultComparator`). Give both the
    index's match-reason order and a deterministic total order. Decide whether the bounded
    whole-word title boost in `OntologyRankingComparator` satisfies ontology discovery's need to
    rank *Human Disease Ontology* for `disease ontology` above ontologies that match only by terms,
    or whether discovery needs a separate tier. Do not add a structural prior: size, depth,
    submission count and recency did not recover BioPortal's order. If a prior is wanted, use
    demand, which item 36 measures.

34. **Recommend ontologies when browsing the catalog.** `CatalogStore.listOntologies()` orders by
    acronym. Keep A–Z for looking up a known acronym, and evaluate a recommended default or toggle
    for browsing the whole catalog.

35. **Calibrate ranking across authorities.** Verify with configured API keys whether AgroPortal's
    and EcoPortal's `/analytics` return populated monthly counts. Once several authorities run side
    by side, check whether normalizing within each authority leaves systematic imbalances, and
    experiment with Reciprocal Rank Fusion across the signal lists if it does. Add Bioregistry
    cross-walking, or capture `rdfs:isDefinedBy` at extraction, only if error analysis shows real
    gaps in `ontology_base_prefix` or cross-source IRI linkage.

36. **Evaluate CEDAR's own usage signals and raise `w_cedar` above zero.** Template counts, author
    counts and the shadow-logged selections from `POST /search/selections` are collected and weighted
    at `0.0`. Once coverage is sufficient, calibrate offline against external analytics and the
    evaluation suites (`tools/ranking/eval_ranking.py`, `tools/ranking/eval_ontology_ranking.py`).
    Correct for position bias with the stored `shownRank` before treating selections as relevance,
    and watch concentration so the signal does not lock in early winners. Raise the weight
    conservatively under a new `formula_version`, keeping external adoption and snapshot hygiene in
    the blend for new ontologies and authorities.

37. **Let a host prefer sources.** The picker embeds in clinical, HuBMAP, agricultural and other
    portals. Let a host pass a list of preferred sources through the picker and `SearchRequest`, so
    that domain context can override global priors without per-host weight tables on the server.
    Start with a silent boost, and add a visible marker only if hosts ask for one.

38. **Fill gaps in indexed definitions.** The 12 December 2026 audit found 460 sources with no
    indexed definitions, 82 of them referenced by CEDAR. Start with NCBITAXON, ICD10CM and CEDARVS,
    and check GENEPIO, whose backfilled definitions landed on an older snapshot than the one served.
    Distinguish missing publisher text from unavailable originals, unsupported formats, extraction
    errors and stale indexes. Check each candidate definition against the exact release and concept
    IRI, and exclude repeated labels, placeholders and editorial notes. Follow the
    [refresh and verification procedure](TERMINOLOGY-RUNBOOK.md#safe-signal-refresh-and-prior-materialization),
    then verify that the picker shows the selected text and that older pins are unchanged.

39. **Verify publisher status and resolve conflicting M4M identifiers.** Seek explicit status
    evidence for the 58 BioPortal sources whose status is unknown, starting with the seven CEDAR
    references: COGPO, ACGT-MO, BRO, BP, MCBCC, PMA and RNPRIO. Record the publisher's submission ID
    with each confirmed status, and leave blank or missing answers unknown so that they cannot
    trigger a retirement penalty. Ask the GFF-M4M and M4M-CHAR publishers who owns the 416 IRIs they
    share, 415 of them with conflicting labels. Verify that source filters and pins resolve
    `http://purl.org/m4m/1000` to "institution" in GFF-M4M and to "project descriptor" in M4M-CHAR,
    and that a catalog holding only one of them still leaves ownership unknown.

40. **Retire `/bioportal/search`.** `POST /search` was built to replace it, so that ordering,
    obsolete-term and language work land in one endpoint rather than two that drift apart. The old
    route still exists. Find its remaining consumers, move them or let them go with the legacy
    Template Editor, then remove the route.

### Performance

The goal is how quickly the picker shows useful suggestions while the user types. Server time is
measured from request receipt to response completion. Picker time is measured from the last
keystroke, including debounce, transfer and rendering.

| Search completion milestone | Latency target |
| --- | ---: |
| Typical queries on the server, median | <50 ms |
| Broad queries such as `cell` on the server, median | <100 ms |
| Server completion across a representative query mix, 95th percentile | <150 ms |
| First useful suggestions visible in the picker | <250 ms |
| Full results page visible with counts | <500 ms |

The 250 ms debounce alone consumes the first-suggestion budget. Keep it unchanged while testing the
backend, then evaluate it separately against the picker targets and request volume. The harnesses
these items use are described in [What a Lookup Costs](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs).

41. **Measure typing under load.** Pair the controlled picker builds with server timings and CPU
    counters for simultaneous users, and measure how much work continues after a cancellation.
    Compare burst, paste and deletion sequences on real releases in all three browsers with
    representative network delays. Collect enough independent sessions for a credible 95th
    percentile, then choose a delay policy from request amplification, stale responses and the
    visibility budgets.

42. **Protect search relevance in any fast path.** Determine which non-OBO compact forms have an
    authoritative, release-specific expansion. Test conflicting prefix claims, and never assign an
    owner from a matching suffix. Extend the completion controls with independently reviewed tasks
    across communities, and compare a proposed fast path with full search for missed targets,
    ordering, group rank and position within a group.

43. **Make short queries cheap where it pays.** A single letter beside a common word is expensive:
    `t cell` took 1.7 s and `protein c` 2.7 s per statement across the corpus on 2026-11-10, because
    the index intersects two broad prefixes. Measure the `terminology.search.pinnedLabels` counters
    (`one`, `two`, `three`, `longer`) over a representative period, excluding test traffic. Extend
    the paired snapshot trial to several releases with dense synonyms, large taxonomies, cold opens
    and concurrent reads. Compare disk and rebuild costs with the measured savings before choosing
    where short-query indexes go. [When a Lookup Is
    Slow](TERMINOLOGY-RUNBOOK.md#when-a-lookup-is-slow) records what has been tried.

44. **Test index maintenance under historical growth.** Model a tenfold increase in stored releases
    with the current corpus roughly stable. Measure catalog latency, cold historical lookups,
    storage, and backup and restore time. Compare incremental grouping-key maintenance with offline
    rebuilds across representative ontology replacements, then verify pins and results with the
    [index rebuild benchmark](TERMINOLOGY-RUNBOOK.md#index-rebuild-performance).

45. **Decide whether to share work across result pages.** Measure how often requests for the same
    query and scope overlap at different offsets in ordinary use, estimate the avoidable CPU at that
    frequency, and test sharing grouping work across offsets at the observed concurrency. Preserve
    ranking, group membership, counts, page boundaries, pins and field constraints.

## The Designer and Shared Resource Resolution

46. **Make the picker overlay behave in a host's own layers.** The designer's overlay is a modal
    whose layer comes from the shared `--cedar-layer-modal` property, which a host can set. It still
    sits inside the host element's stacking context and has not been tried against a real
    embedder's layers. Escape also closes it and discards the author's picks without asking, which
    is wrong midway through choosing constraints.

47. **Show the pinned version in the field's configuration panel.** The panel shows a field's
    constraints as a read-only preview of the field, which carries no version. A field constrained
    to two branches of DOID at different releases looks the same there as one pinned to neither.

48. **Derive the resource-reference projection from the constraint model.** Public-link
    descriptions share one `links` schema with the core model, but `POST /resources/description`
    still validates a reduced reference against a schema of its own. Define that projection from the
    core constraint vocabulary. Keep YAML `values` and JSON `_valueConstraints` compatible, leave
    labels, depth and selection rules in the core constraints, and keep the Java and TypeScript
    readers and validators aligned.

49. **Measure public-link freshness at scale.** Revision negotiation and polling are built. Measure
    304 responses through the deployed proxies, and requests and latency when reopening large
    artifacts with mixed providers and several pins. Decide when separate embedded fields should
    share a poll without crossing access contexts, review reuse in consumers outside CEE, and decide
    separately whether a CEDAR-hosted fallback landing page is useful. See
    [Resource Descriptions and Public Links](TERMINOLOGY-RUNBOOK.md#resource-descriptions-and-public-links).

## The Model

What versioning *is* here, and why it is that rather than something else. The numbered items
are the plan; this is what they rest on.

A source-explicit, content-addressed version model for value constraints, grounded in a survey of
the 1,214 ingested BioPortal ontologies (2026-07-29). The divergences that motivated it are in
the [BioPortal reconciliation log](https://github.com/metadatacenter/cedar-research/blob/develop/research/findings/021-bioportal-reconciliation-and-ingest-sources.md).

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
| When to promote `iri` to the ontology key across sources | OPEN (item 4) |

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
an open question, not a settled one — see item 5, whether content identity should fold in one label or all of them.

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

## The Term Picker

What the picker is, what it replaces and how it behaves. This is the agreed design, not a plan;
the work still open is in the numbered items.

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
today. The canonical-IRI backfill in item 4 stays a robustness improvement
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
shape. The caDSR import (item 17) binds imported fields to reusable CEDAR constraints. A
search naming no source looks in every collection the catalog knows, so an author is shown what is
there without having to name it.

It is the one tab where showing contents is cheap,
because value sets are small and enumerable. The row gives the name, its collection, how many
values it holds, which of its values matched the query, and the first few values inline. An
author can usually decide without opening anything, which is not true of the other three.

### How It Behaves

The component runs against the live corpus. `POST /search` on the terminology server backs it,
and a cross-snapshot index backs corpus-wide queries.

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

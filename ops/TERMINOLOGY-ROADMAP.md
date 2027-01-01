# CEDAR Terminology Roadmap

[Engineering](#engineering) covers implementation, investigation, deployment
checks and CEDAR product and policy decisions. [Decisions](#decisions) covers
choices, evidence and permissions needed from field owners, publishers and
providers. Check each source against its exact release.

<a id="the-model"></a>
<a id="the-search-api"></a>
<a id="the-term-picker"></a>

See the [runbook](TERMINOLOGY-RUNBOOK.md) for procedures, the
[lessons](TERMINOLOGY-LESSONS.md) for evidence and the reference for the
[model](TERMINOLOGY-REFERENCE.md#the-model), [search API](TERMINOLOGY-REFERENCE.md#the-search-api),
[picker](TERMINOLOGY-REFERENCE.md#the-term-picker) and
[deferred scope](TERMINOLOGY-REFERENCE.md#deferred-scope).

## Engineering

<a id="content-format-migration"></a>

1. **Complete the production migration to `CEDAR-content-v2`.** Inventory v1
   pins across all five production artifact collections, including cached rules
   on bound fields. Identify the releases that still need v2 IDs under the
   fresh ontology baselines. Use the inventory to inform the
   [migration scope decision](#migration-scope).

   Apply the [cutover](TERMINOLOGY-RUNBOOK.md#pre-release-content-form-cutover)
   to the approved releases. Preserve historical source identities and rewrite
   only `format_equivalent` pins. Exclude `review_required` cases from automatic
   rewrites. Verify both ID generations, effective dates, code mappings and index
   selections. Keep the store and artifacts recoverable together.

### Terminology Source Issues

2. **Complete offline OWLAPI 5 replay.** Recover the original entry points, bases
   and complete import graphs per release, including archive-only dependencies for
   ICPS and OCRE. Resolve generated QUDT2-1 class IRIs, parser failures and competing
   or missing declarations. Compare language variants and
   [multiple asserted successors](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#skos-labels-and-replacement-iris)
   before replacing a SKOS, AAT or OCDARWN projection.

3. **Extend source coverage and history.** Keep OLS and authorized OntoPortal
   sources distinct. Backfill DDSS, GAZ and NCBITAXON within measured resource
   limits. Keep GAZ history separate from the current distribution. Verify the
   [OBO cutover](TERMINOLOGY-RUNBOOK.md#organism-vocabulary-cutover) on each destination
   before enabling the new routes.

### Value Constraints

Coordinate the [YAML cutover and caDSR reimport](TERMINOLOGY-YAML-ROADMAP.md).
Rehearse on each local installation before staging and production.

<a id="cadsr-binding-maintenance"></a>

4. **Protect existing caDSR bindings and review the [remaining CDE mappings](TERMINOLOGY-REFERENCE.md#cadsr-direct-import-scope).**
   Check bindings, saved answers and predecessor links before removing definitions
   from an existing catalog. Verify each external branch against the served
   release. Confirm the remaining Uberon, OBIB and ICD-10-CM scopes and examples.
   Decide how to export requested codes and names within their length limits.
   Confirm clock formats and ambiguous temporal types with the source. Report
   contradictory bounds to caDSR. Check whether a reused answer IRI has changed
   meaning across domain versions.

<a id="external-value-constraint-sources"></a>

5. **Evaluate additional value-constraint sources and exchange formats.** Assess
   candidate external codelists, CDE registries and schema-constraint formats for
   offline adapter support in [`metadatacenter/cedar-adapters`](https://github.com/metadatacenter/cedar-adapters)
   via [`CEDAR-VOCAB-JSON` v1](TERMINOLOGY-RUNBOOK.md#neutral-vocabulary-files)
   and versioned value constraints, keeping domain adapters out of CEDAR core:

   - **Priority targets:** CDISC Controlled Terminology from NCI EVS (NCIt-backed
     codelists and extensibility flags), LinkML schemas and dynamic enums
     (starting with GSC MIxS and NMDC), EPA WQX domain values and NEMI analytical
     methods alongside audited CC-BY NORMAN suspect lists, and non-coded
     foundational libraries (Bioregistry identifier regexes, UCUM/QUDT unit
     subsets and open reference lists such as SPDX, DataCite, IANA, ISO/EU
     Authority Tables and GA4GH DUO).
   - **Broader domain corpora:** NIH CDE Repository beyond NCI caDSR (NINDS,
     PhenX, HEAL, RADx), NLM VSAC and CDC PHIN VADS, additional open FHIR IGs
     (SDC, Gravity, Vulcan, eCR), OMOP/OHDSI concept sets, NERC Vocabulary Server
     (NVS/BODC), OECD Harmonised Templates, DDI/CESSDA and SDMX codelists, and
     TDWG/Darwin Core controlled vocabularies.
   - **Neutral-model and license checks:** verify offline archive reproducibility
     and copyright or redistribution allowlists per source (especially for PhenX,
     VSAC and Athena/OMOP), evaluate extracting existing OBO `oboInOwl:inSubset`
     slims and SKOS `skos:Collection` subsets as value constraints, check JSON
     Schema and Frictionless constraint exchange, and feed permissible-value,
     null-flavor and binding-strength requirements back into the model decisions
     below.

<a id="external-authority-fields"></a>

### External Authorities

6. **Evaluate additional cross-domain external authority fields.** Assess
   candidate live entity registries beyond biomedicine for bridge-backed `ext-*`
   fields, keeping the boundary clear against the terminology store and
   [value-constraint sources](#external-value-constraint-sources): reserve
   external authorities for large, flat or fast-changing instance registries
   with canonical PIDs and open live search/resolve APIs, while keeping OWL
   ontologies and small controlled vocabularies (such as ChEBI, Getty AAT, SPDX
   licenses and ISO code lists) in versioned value constraints:

   - **Priority cross-domain targets:** GeoNames (places and geography),
     Wikidata (universal cross-domain entities), PubChem CIDs or generalizing
     the EPA CompTox adapter beyond PFAS (broad chemistry), non-NIH grants and
     projects (Crossref Grant DOIs, NSF Awards, CORDIS, OpenAlex or RAiD;
     Crossref Funder Registry is merging into ROR), and IGSN (physical samples
     and specimens).
   - **Broader domain registries:** Marine Regions (`MRGID`) and Getty TGN
     (marine and cultural/historical geography), PIDINST / Instrument DOIs
     (scientific instruments), re3data (research data repositories), SWHID
     (Software Heritage source artifacts), arXiv and ISSN / OpenAlex Sources
     (non-biomedical literature and serials), VIAF, LCNAF and ISNI (historical
     figures, cultural heritage and non-academic creators), Materials Project
     and COD (materials and crystallography), GBIF Backbone, Catalogue of Life
     and WoRMS (biodiversity, ecology and marine taxonomy), and non-ontology
     life-science registries if expanding there (ClinicalTrials.gov, UniProt,
     NCBI Gene / Ensembl, PDB, INSDC / BioSample / BioProject).
   - **Architecture and admission checks:** decide whether typed slices of
     existing PID registries (IGSN, PIDINST instruments, Grant DOIs, arXiv and
     Zenodo software under DataCite/Crossref DOIs, or class-scoped Wikidata
     lookups) should use scoped parameters on one authority rather than
     multiplying `ext-*` input types; verify canonical resolvable IRIs, open
     search and resolve API reliability, rate limits and licensing terms under
     the bridge circuit-breaker and descriptor model before adding any field.

<a id="store-ingest-and-identity"></a>

### Store Operations

7. **Publish manual re-ingests consistently.** Isolate candidate writes and
   publish updated index slices with every manual re-ingest. Check the complete
   import archive and all observation bindings during promotion. Exercise
   interrupted transfers and rollback across the entire serving manifest.

8. **Qualify a larger release history.** Repeat the [catalog index comparison](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#restoring-the-serving-files)
   with cold caches, representative traffic and deployment storage. Measure
   backup and restore of a larger physical store. Compare incremental grouping
   with a full rebuild and verify historical pins and current search.

### Search and Ranking

9. **Measure end-to-end picker latency.** Compare concurrent typing, cancellation,
   short queries, page reuse, facets and whitespace variants across browsers
   against the [latency targets](TERMINOLOGY-REFERENCE.md#search-performance-targets).
   Check relevance, ordering, counts, pins, disk cost and request volume before
   changing caching or debounce. Use the results to inform
   [search ordering](#search-order) and [recommendation policies](#recommendations).

<a id="deployment-verification"></a>

<a id="publication-and-source-selection"></a>

### Publication and Catalog Checks

10. **Qualify EPA coverage and availability.** Verify registry startup, scheduled
    refresh, outage recovery, cache age and readiness on staging. Compare the
    Method 1633 and final 1633A panels before any requested switch, report membership
    differences and preserve historical EPA pins.

11. **Verify class pins at publication.** Deploy terminology before resource
    and run the [publication checks](TERMINOLOGY-RUNBOOK.md#checking-class-pins-at-publication)
    on staging. Repeat the [published template inventory](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-published-template-class-pins)
    against the selected catalog. Preserve published IDs, confirm exact historical
    lookup and check every saved answer before republishing an affected template.
    For [publisher corrections](#replacement-classes), check current references,
    defaults and hierarchy before offering new class IRIs. Test GFF-M4M and
    M4M-CHAR separately, together and under pins.

12. **Qualify each unversioned distribution before refresh.** Inventory live GAZ
    and HHEARVS uses and bound caches. On staging, use a signed-in non-admin to
    verify authority, unversioned warnings, rejection of unavailable sources and
    both publication paths. Check historical pins and joint rollback of the store
    and artifacts using the [distribution procedure](TERMINOLOGY-RUNBOOK.md#preparing-gaz-and-hhearvs-for-unversioned-service).
    Use the [field owners’ decisions](#unversioned-sources) as the expected results.
    If the extra GAZ class is approved, verify exactly 71 choices, retaining every
    prior choice and excluding similarly named places. For HHEARVS, review the
    disconnected concepts and imports, check the 46 narrower concepts before
    accepting a broader relationship, retest all 13 branches and mixed fields,
    and make incomplete coverage clear to users.

13. **Deploy the corrected store verifier.** Include it in the next ingest release.
    Run read-only deep verification on the selected staging and production stores.
    Check exact file paths on the destination, historical pins and dangling tags.
    Keep unversioned sources free of a historical `latest` tag. On staging, verify startup
    reporting, upgrades from earlier catalogs and rollback.

14. **Qualify ICD10CM, LOINC and NCIT releases.** Compare [candidate releases](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#release-comparison-and-branch-membership)
    with live answers, reusable elements and complete rules, including exclusions,
    actions and bound caches. Check whole-ontology fields with the matching licensed
    SNOMEDCT edition. Apply [owner decisions](#release-decisions) before switching.
    On staging combine corrected NCIT ownership with prior pins and events.
    Verify search, detail, hierarchy, validation, declared versions,
    saved mappings and rollback before moving a production tag.

15. **Test explicit code maps on staging.** Select each of the
    [28 separate mappings](TERMINOLOGY-RUNBOOK.md#qualifying-codes-when-original-imports-are-missing)
    by ID and full object, preserve defaults and leave uncoded imports unresolved.
    Check historical system IRIs, SNOMED editions, expansions and validation
    results. Confirm that a mapping for a different release is refused or reported
    as unavailable, never answered under another mapping.

16. **Qualify the cleaned hierarchies on staging.** Compare the [replacement selections](TERMINOLOGY-RUNBOOK.md#reviewing-parser-error-replacements)
    for ABD, BP-METADATA, EMI, MSV, OCRE, OGI, OGSF, QUDT, QUDT2 and QUDT2-1 with
    the live catalog. Verify the signed-in picker, branch expansion, search index,
    historical pins and rollback before changing shared selections. Check EMI
    against the [publisher’s domain declaration](#publisher-corrections).

<a id="release-and-rollout"></a>

<a id="ontology-iri-repairs"></a>

### Ontology Identity and Migration

17. **Qualify ontology IRI repairs on each target.** Compare the catalog, effective
    service allowlist and [Rule 31 report](TERMINOLOGY-RUNBOOK.md#reviewing-constraint-iris).
    Check shortened OBO IRIs, AIO and MONDO. Correct source metadata in a fresh
    capture while preserving frozen identities, exact acronym spelling and declared
    `.owl` suffixes. Test round trips and rollback before applying eligible repairs.
    Use authority and acronym for shared, missing or disputed IRIs. Reconsider an
    IRI as a cross-source key only with [ownership evidence](#source-ownership).

18. **Qualify FLOPO and BIBFRAME for promotion.** Verify FLOPO’s imported retirements,
    browse roots, prior pins and RO and TRANS identities. Resolve BIBFRAME’s retired
    title classes and spelling discrepancy. Compare picker, detail and membership
    results through [staged promotion](TERMINOLOGY-RUNBOOK.md#verified-snapshot-promotion-local--staging--production).

### Value Constraints and Editors

19. **Qualify turning value constraint writes off.** Production accepts definition and
    binding writes. Test on staging what authors and saved fields experience when
    either switch is turned off again while bound fields exist. Confirm that
    configuration management on the production host preserves the setting.

20. **Verify pending selections in deployed hosts.** Exercise the picker and designer
    together with nested overlays, touch layouts, keyboard navigation, explicit
    cancellation and unapplied edits. Coordinate the [component pin checks](FRONTEND-RUNBOOK.md#component-staleness)
    and [independent UI review](FRONTEND-RUNBOOK.md#independent-ui-review) with the
    frontend release.

21. **Verify public resource links in deployed hosts.** Exercise background tabs,
    account changes and retries. Measure conditional requests on large mixed-provider
    artifacts with real response times and permissions. Require access isolation
    before sharing polls and establish a need before adding a fallback page.

### CEDAR Product and Policy Decisions

<a id="migration-scope"></a>

22. **Which historical releases need v2 identifiers?** Use the
    [production pin inventory](#content-format-migration) to decide whether to
    convert all eligible historical releases or only those still needed alongside
    the fresh baselines. Preserve existing v1 lookups in either case.

23. **Which sources should offer explicit unversioned BioPortal search?** Decide
    separately for CCONT, CHEAR, DINTO, HHEARP and NDDO. Compare a curated
    import with explicit remote discovery using the
    [saved targets](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#saved-targets-and-candidate-releases).
    Require a named source, bounded requests, private credentials, no artifact
    data and a visible “BioPortal · Unversioned” notice. Never send ordinary
    queries or substitute a remote result for a missing pin or failed lookup.

    Resolve CHEAR’s missing `DocumentTitle` and CCONT’s root-only branch. Test
    imported terms, exact IRIs, complete branches, defaults, translations,
    mixed rules, publication, save and reopen. Surface unsupported leaf rules,
    incomplete results, throttling and timeouts before allowing selection.
    Trace external callers and migrate the legacy Template Editor before
    retiring `/bioportal/search`. Keep validation and integrated search separate.

24. **Which labels and descriptions should users see?** Decide when to show
    comments, how fields, search and hierarchy choose a language and when to
    display all translations. Specify how to present multiple asserted successors.
    Investigate SKOS predicate declarations, empty labels and acronym-only
    titles. Identify authoritative sources for
    [absent definitions](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#definitions-in-the-selected-files).

25. **How should CEDAR represent permissible values and missing data?** Decide whether
    the answers a value constraint lists itself carry definitions, optional concept
    IRIs and ordinals. Agree on a missing-value policy for coded, numeric, temporal
    and duration fields.

26. **What stewardship and retirement information is required?** Decide which
    [shared provenance](BACKEND-ROADMAP.md#shared-artifact-provenance) fields
    to require for steward, contact, purpose, license, copyright and identifiers.
    Specify how Workspace, the designers and OpenView should show change notes,
    deprecation, retirement and versioned successors.

27. **How should binding strength affect validation?** Keep required membership
    as the default. Define when extensible and preferred bindings allow other
    terms or free text and when editors and instance validation should warn.

28. **How often should sources refresh and how long should history be kept?**
    Choose intervals, quotas, retry limits and a schedule using the
    [due report](TERMINOLOGY-RUNBOOK.md#planning-refreshes). Keep history
    imports separate from tag activation. Account for saved pins, evidence
    and rollback before pruning backups or archives.

<a id="search-order"></a>

29. **Which matches should rank first?** Decide when a whole word in a synonym
    outranks a preferred-label prefix and when a bare local identifier can
    lead results. Compare indexed, pinned and combined queries with real
    titles, translations and compact identifiers. Check exact matches on
    secondary notations and accented capitals across all paths.

<a id="recommendations"></a>

30. **Should usage or host preferences affect recommendations?** Preserve
    alphabetical browsing. Compare provider analytics with CEDAR usage after
    correcting for position bias. Use a varied held-out sample and evidence of
    which results users saw at each position to measure concentration and
    effects on new ontologies before changing the ranking formula.

## Decisions

<a id="external-dependencies"></a>

### Field Owner Decisions

<a id="replacement-classes"></a>

31. **Confirm replacement classes for publication.** Ask the field owners to review
    ENVTHES 5.0.15 for the draft copy and supply the intended IRI for the missing
    ZONMW-CONTENT generic class.

<a id="release-decisions"></a>

32. **Decide which branch changes to accept.** Ask owners of the four published
    templates using `LP31426-7` whether to pin LOINC 281 or accept the changed
    choices in 283. Obtain replacements for draft branches using LOINC `LP32737-6`,
    LOINC `LP21223-0` or retired NCIT `C168548`. Include affected reusable elements.

<a id="unversioned-sources"></a>

33. **Confirm the scope of the GAZ field.** Use the [field replay](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-retained-history-and-field-exceptions)
    to ask whether the owner wants the single affected class alongside the
    `GAZ_00000448` branch. Ask separately whether the field should include
    geographic containment through `located_in`. Require a distinct publisher identity
    before considering versioned service.

34. **Confirm HHEARVS institution membership.** Ask owners to identify the four
    intended institutions and the publisher to supply three missing concepts,
    labels and the disconnected concept’s parent. Never infer a parent locally.
    Request publisher clarification of the 942 disconnected concepts and the
    HHEAR and TopBraid imports or obtain a self-contained public SKOS release.

### Publisher Evidence and Access

<a id="class-iri-mappings"></a>

35. **Obtain authoritative class IRI mappings.** Request a public base IRI and a
    mapping for COGAT submission 8 `file:` IRIs, corrected percent escapes for
    the ELD and NCOD burns concepts and a verified BioPortal-to-OBO mapping for
    NCBITAXON. Review the unrelated MeSH selection in a taxonomy field separately.
    Repeat the [organism vocabulary cutover](TERMINOLOGY-RUNBOOK.md#organism-vocabulary-cutover)
    on each outstanding installation. Verify conditional writes, permissions,
    indexing, editor behavior and rollback on a populated copy before production.

<a id="source-ownership"></a>

36. **Confirm source ownership and publisher status.** Obtain evidence for the
    MSR and MAMO-SCR-ONTO claim and the shared OCDARWN and OCDARWNE declaration.
    Obtain submission evidence for the [seven referenced sources](TERMINOLOGY-REFERENCE.md#source-review)
    before applying retirement penalties. Resolve GFF-M4M and M4M-CHAR’s conflicting
    labels with the publishers.

<a id="publisher-corrections"></a>

37. **Obtain corrections to source assertions.** Ask EMI’s publisher for the
    intended domain of `emi:hasIonization` and OCDARWNE’s publisher for corrected
    literals typed as `xsd:anyURI`.

38. **Recover missing historical files.** Seek the matching FLOPO download, the
    outstanding ICPS, OCRE and OFL dependencies and the four QUDT2-1 imports.
    Require contemporaneous import records before treating a recovered code map
    as evidence of what a historical extraction read.

39. **Secure distributions and serving rights.** Obtain and verify Getty’s AAT
    distribution, GEMET’s multilingual export, a public CPONT release and a
    complete PR transfer. Confirm rights and scope for GAZ and HHEARVS before
    each refresh and for each BioPortal discovery source before enabling it.
    Review licensed sources separately, including access to the matching SNOMEDCT
    edition for mixed fields.

## Out of Scope

Adapters for external standards do not belong in CEDAR core.
[`metadatacenter/cedar-adapters`](https://github.com/metadatacenter/cedar-adapters) is their unified
home. The repository is offline-only and outside the core release train:

- `common/` holds the code the adapters share.
- `fhir/` covers FHIR exchange, CodeSystem mapping and ValueSet tooling.
- `comptox/` covers EPA and CompTox vocabularies.
- `cadsr/` covers the caDSR import, category and form tools.
- `ubkg/` exports templates to the Unified Biomedical Knowledge Graph.

The adapters reach `cedar-terminology-server` only through the neutral
[`CEDAR-VOCAB-JSON` v1](TERMINOLOGY-RUNBOOK.md#neutral-vocabulary-files) ingest format. Core
contains no FHIR, CompTox or caDSR ingest code, and the adapters have no presence in the CEDAR
user interface.

The last commits that contain the FHIR code removed from core are:

- `cedar-artifact-library@08087e1d`
- `cedar-model-typescript-library@c8acd574`
- `cedar-resource-server@e1db1ac5`
- `cedar-microservice-libraries@898c7d10`
- `cedar-terminology-server@4c29726d`
- `cedar-test-artifacts@d0cd675`
- `cedar-development@102f6834`
- `cedar-mkdocs@8d307d4`

# CEDAR terminology roadmap

Open work is grouped by the decision or change it needs. Numbers change as work closes.
Use the [runbook](TERMINOLOGY-RUNBOOK.md) for procedures and the
[lessons](TERMINOLOGY-LESSONS.md) for evidence and limits.

<a id="the-model"></a>
<a id="the-search-api"></a>
<a id="the-term-picker"></a>

The [model](TERMINOLOGY-REFERENCE.md#the-model), [search API](TERMINOLOGY-REFERENCE.md#the-search-api),
[picker design](TERMINOLOGY-REFERENCE.md#the-term-picker) and
[deferred scope](TERMINOLOGY-REFERENCE.md#deferred-scope) are in the terminology reference.

<a id="publication-and-source-selection"></a>

## Terminology Source Issues

1. **Roll out source checks for class pins.** Deploy terminology before resource
   and verify publication on staging using [the class pin checks](TERMINOLOGY-RUNBOOK.md#checking-class-pins-at-publication).
   Review missing ZONMW-CONTENT and ENVTHES entries with field owners before
   republishing affected templates. Repeat the [published template inventory](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-published-template-class-pins)
   against the selected catalog before production rollout. Preserve published IDs
   and confirm exact historical release lookup.

2. **Decide whether to offer explicit BioPortal search.** Assess CCONT, CHEAR, DINTO,
   HHEARP and NDDO separately for discovery. Require a named source, serving rights,
   bounded requests and a visible “BioPortal · Unversioned” notice. Keep ordinary queries,
   credentials and artifacts private. Never substitute a remote result for a missing pin
   or a failed local request. Review licensed sources separately.

   Before enabling selection, confirm exact IRIs, defaults, translations, full branches,
   mixed rules, both publication paths and save and reopen behavior. Resolve CHEAR’s
   missing `DocumentTitle`, check the CCONT branch returning only its root, and test
   imported terms against the named source. Keep unsupported leaf rules, partial
   responses, timeouts and throttling explicit. Compare a curated import with remote
   service where coverage differs.

3. **Obtain stable class IRIs for COGAT.** Ask the publisher for a public base IRI and
   a mapping from BioPortal’s submission 8 `file:` IRIs. Compare classes, defaults and
   hierarchy before offering new choices. Protect existing identifiers during review.

<a id="unversioned-sources"></a>

Use the [field replay](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-retained-history-and-field-exceptions)
and its private case list for owner review.

4. **Confirm the scope of the GAZ location field.** Ask the owner whether to add
   the single affected class alongside the `GAZ_00000448` branch. If approved, verify
   exactly 71 choices, all prior choices retained, and similarly named places excluded. Evaluate
   `located_in` separately if the owner wants containment. Require a distinct publisher
   identity before considering versioned service.

5. **Resolve HHEARVS institution membership.** Confirm the four intended institutions
   with the field owners. Ask the publisher for three missing concepts, labels and the
   intended parent of the disconnected concept. Check its 46 narrower concepts
   before accepting any broader relationship. Never infer a local parent.

   Review the 942 disconnected concepts and the HHEAR and TopBraid imports or obtain
   a self-contained public SKOS release. Retest all 13 branches and mixed fields.
   Check that owners understand when incomplete coverage leaves membership unavailable.

6. **Qualify each current distribution before refresh.** Reconfirm rights and scope,
   inventory live uses and bound caches, and test warnings and both publication paths
   with a signed-in non-admin on staging. Verify historical pins and joint rollback
   of the store and affected artifacts using the [distribution procedure](TERMINOLOGY-RUNBOOK.md#preparing-gaz-and-hhearvs-for-unversioned-service).

<a id="release-and-rollout"></a>

7. **Deploy the corrected store verifier.** Include it in the next ingest release and
   run read-only deep verification on the selected staging and production stores.
   Check historical pins and reject dangling tags without creating an ordinary latest
   tag for an unversioned source.

8. **Restore code lookup across releases.** Prioritize ICD10CM and LOINC, add NCIT’s
   `NHC0` with a new notation revision, and backfill eligible historical releases.
   Recover the missing raw file, identify archive entry points for AAT, ICPS, OCDARWN,
   OCDARWNE and OCRE, and resolve the QUDT2-1 ontology IRI collision. Rebuild the
   [five FHIR packages](TERMINOLOGY-RUNBOOK.md#fhir-valueset-corpus), review empty
   releases and prove that archived code mappings still replay.

9. **Reproduce the OWLAPI 5 baseline offline.** Archive complete import graphs,
   including bundled and archive-only dependencies. Reconcile original files, base
   IRIs, missing declarations and competing claims across all sources, including
   parser failures. Review changed projections and the seven SKOS re-ingests before
   selecting any replacement.

10. **Migrate eligible releases and pins to `CEDAR-content-v2`.** Review and freeze
    historical source identities before changing IRIs. Rehearse the [full cutover](TERMINOLOGY-RUNBOOK.md#pre-release-content-form-cutover)
    across all five collections, including bound caches. Keep `review_required`
    cases out of automatic rewrites. Verify both ID generations, effective dates,
    code replay, the selected index and joint rollback on staging before production.

11. **Backfill verified ontology IRIs.** Scope Rule 31 by source system, acronym and
    selected release. Recount missing or disputed claims, reject local paths and
    preserve declared `.owl` IRIs. Check both OBO PURL drafts, legacy acronym spelling,
    local service coverage and publisher evidence before any write. Retain the
    source pair as the lookup key until shared and absent IRIs can be resolved.

<a id="store-ingest-and-identity"></a>

12. **Preserve NCBITAXON identifiers.** Verify a publisher-backed mapping from
    BioPortal to OBO or ingest a compatible representation. Check saved identifiers,
    trees, branches, membership and pins before changing routing. Never infer
    equivalence from a shared numeric suffix.

13. **Review FLOPO and BIBFRAME for promotion.** Verify FLOPO’s imported retirements,
    browse roots, prior pins and the RO and TRANS identities. Resolve BIBFRAME’s
    retired title classes and spelling discrepancy. Compare picker, detail and
    membership results through [staged promotion](TERMINOLOGY-RUNBOOK.md#verified-snapshot-promotion-local--staging--production).

14. **Recover failed downloads and expand coverage.** Verify Getty’s AAT distribution,
    GEMET’s multilingual export, a public CPONT release and a complete PR transfer.
    Extend OLS and authorized OntoPortal coverage with distinct source systems and
    backfill DDSS, GAZ and NCBITAXON history within measured resource limits.
    Keep historical GAZ work separate from its current distribution.

15. **Improve EPA substance coverage and availability.** Compare Method 1633 with the
    final 1633A panel when requested, report membership changes and preserve old pins.
    Persist the CompTox registry, schedule updates and distinguish readiness from
    process health. Keep retrieval and publisher dates separate.

16. **Improve definitions, titles and language support.** Audit missing definitions
    starting with NCBITAXON, ICD10CM, CEDARVS and GENEPIO. Check text against the exact
    release, decide how to show comments, and review untitled sources. Decide how fields,
    search and hierarchy choose a language and whether to return all translations.

17. **Verify publisher status and conflicting identifiers.** Start with the [seven referenced
    sources](TERMINOLOGY-REFERENCE.md#source-review) whose status is unknown. Require submission
    evidence before applying retirement penalties and resolve GFF-M4M and M4M-CHAR’s conflicting labels with
    their publishers. Test each source alone, together and under pins.

## Value constraints

18. **Qualify definition and binding writes separately.** Exercise authorized and
    denied writes, reference integrity, publication, failure recovery and rollback
    on staging before enabling either production switch.

19. **Model permissible values and missing data.** Support standalone lists with
    codes, displays, definitions, optional concept IRIs and ordinals. Define a separate
    missing-value policy for coded, numeric, temporal and duration fields, aligned
    with HL7 `DataAbsentReason`.

<a id="legacy-value-set-migration"></a>

20. **Migrate caDSR constraints.** Resolve the [mapping exceptions](TERMINOLOGY-REFERENCE.md#legacy-value-set-inventory)
    and decide how to represent separate code meanings. Rehearse versioned `CADSR-VS`
    bindings by public ID and version on staging. Compare rules and saved answers,
    distinguish retired CDEs from failed mappings, and require an unchanged rerun
    before migrating production.

21. **Retire legacy value sets.** Convert `CEDARVS` and `NLMVS` lists and migrate
    their consumers. Require fresh staging and production inventories with no remaining
    `valueSets` before removing singular and plural forms from schemas, Java and
    TypeScript libraries, services, editors, fixtures and documentation.

22. **Define stewardship and retirement.** Adopt [shared provenance](BACKEND-ROADMAP.md#shared-artifact-provenance)
    for steward, contact, purpose, license, copyright and identifiers. Show change
    notes, deprecation, retirement and versioned successors in Workspace, the designers
    and OpenView.

23. **Define binding strength.** Keep required membership as the default and specify
    how extensible and preferred bindings handle other terms, free text and warnings
    consistently in editors and instance validation.

24. **Make constraints discoverable by their values.** Validate the explicit-answer
    OpenSearch projection under real permissions and test that restricted constraints
    cannot leak through hits or counts.

25. **Exchange FHIR R4 and R5 ValueSets.** Align Java and TypeScript import and export,
    the designer, OpenView and downloads. Check inactive terms, hierarchy operators,
    code systems, metadata, unsupported rules and pin extensions against real HL7,
    US Core, IPS, genomics and authorized VSAC examples. Compare expansions and verdicts.

## Store operations

26. **Schedule refreshes and track tag history.** Poll version lists, check single-file
    sources less often, and distinguish adding history from moving `latest`.
    Record each tag change, time and reason so publication dates and historical
    selections can be queried independently. Set a retention budget and retire
    superseded backups and evidence only after reviewing pins, references and rollback needs.

27. **Keep the catalog and index consistent.** Validate schema and usable content
    before announcing readiness, refuse empty stores, and publish changed index
    slices with every manual re-ingest. Compare the serving manifest with search,
    detail, hierarchy and validation before switching.

28. **Test tenfold growth in release history.** Measure cold lookups, catalog latency,
    backup and restore costs and incremental grouping against full index rebuilds.
    Verify historical pins and current search results after each replacement.

## Search and ranking

29. **Use consistent match ordering.** Apply the same deterministic label, synonym,
    whole-word and prefix ordering to indexed, pinned and combined searches. Check
    ontology title matches and source-specific compact identifiers against full search.

30. **Evaluate recommendations and host preferences.** Keep alphabetical browsing.
    Compare authority analytics and CEDAR usage with position bias corrected before
    weighting selections. Test host preferences, concentration and effects on new
    ontologies. Change the ranking formula only with a measured gain.

31. **Measure and improve picker latency.** Compare concurrent typing, cancellation,
    short queries and page reuse across browsers against the [latency targets](TERMINOLOGY-REFERENCE.md#search-performance-targets).
    Check relevance, ordering, counts, pins, disk cost and request volume before
    changing indexes, caching or debounce.

32. **Retire `/bioportal/search` safely.** Inventory remaining clients and migrate
    them only when the replacement supports their required sources and operations.
    Keep legacy validation and integrated search separate from this decision.

## Designer and resource links

33. **Protect in-progress picker selections.** Check overlay stacking in real hosts
    and prevent Escape from silently discarding an unfinished selection.

34. **Align public links with the constraint model.** Derive the reduced resource
    reference schema from the shared model and check Java, TypeScript, YAML and JSON
    agreement. Measure conditional requests and reopening large mixed-provider
    artifacts before sharing polls within an access context or adding a fallback page.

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
   Ask the field owners to review ENVTHES 5.0.15 for the draft copy
   and obtain the intended IRI for ZONMW-CONTENT’s missing generic class.
   Check every saved answer before republishing affected templates. Repeat the [published template inventory](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-published-template-class-pins)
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
   with a signed-in non-admin on staging. Confirm that retrieval uses the requested
   authority, shows the unversioned warning and rejects unavailable sources.
   Verify historical pins and joint rollback
   of the store and affected artifacts using the [distribution procedure](TERMINOLOGY-RUNBOOK.md#preparing-gaz-and-hhearvs-for-unversioned-service).

<a id="release-and-rollout"></a>

7. **Deploy the corrected store verifier.** Include it in the next ingest release and
   run read-only deep verification on the selected staging and production stores.
   Check historical pins and reject dangling tags without creating an ordinary latest
   tag for an unversioned source.

8. **Review changed LOINC choices before switching releases.** Decide
   whether to pin LOINC 281 in the four published templates that use `LP31426-7`
   or accept the change in branch membership. Recheck the [candidate releases](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#release-comparison-and-branch-membership)
   against live answers and complete rules, including exclusions, actions and
   bound caches. Check whole-ontology fields separately, especially combinations
   with SNOMEDCT. Obtain replacements from the owners of draft branches using
   LOINC `LP32737-6`, LOINC `LP21223-0` or retired NCIT `C168548`. Check reusable
   elements as well as templates. On staging combine corrected NCIT ownership
   with all prior pins and events. Verify ICD10CM, LOINC and NCIT search, declared
   versions, both FHIR directions, saved mappings and rollback before moving
   any production tag.

9. **Qualify historical code maps for deployment.** Review the [separate code maps](TERMINOLOGY-RUNBOOK.md#qualifying-codes-when-original-imports-are-missing)
   on staging under explicit selection. Preserve the default and leave uncoded
   imports unresolved. Require contemporaneous import evidence for historical replay.
   Find the matching FLOPO download. Confirm ICPS and OCRE entry points and missing
   imports. Review [preferred labels and replacement IRIs](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#qudt-and-the-archive-entry-points)
   for AAT and the two preferred labels for OCDARWN. Find the missing OFL import
   and obtain corrected OCDARWNE literals. Recover the four QUDT2-1 imports
   and resolve generated class IRIs. Before installing a rebuilt FHIR catalog,
   check the target for earlier pins to systems omitted by empty package entries.

10. **Qualify the cleaned hierarchy on staging.** Obtain the intended domain of
    `emi:hasIonization` from EMI’s publisher. Compare [replacement selections](TERMINOLOGY-RUNBOOK.md#reviewing-parser-error-replacements)
    for ABD, BP-METADATA, EMI, MSV, OCRE, OGI, OGSF, QUDT, QUDT2 and QUDT2-1
    with the live catalog. Check the signed-in picker, branch expansion, index,
    historical pins and rollback before changing any shared selection.

11. **Obtain corrected concept IRIs for ELD and NCOD.** Request a publisher
    mapping for the malformed percent escape in each burns concept. Verify current
    references and retain the old identifiers for existing answers.

12. **Reproduce the OWLAPI 5 baseline offline.** Archive complete import graphs,
    including bundled and archive-only dependencies. Reconcile original files, base
    IRIs, missing declarations and competing claims across all sources, including
    parser failures. Review changed projections and the seven SKOS re-ingests before
    selecting any replacement.

13. **Migrate eligible releases and pins to `CEDAR-content-v2`.** Review and freeze
    historical source identities before changing IRIs. Rehearse the [full cutover](TERMINOLOGY-RUNBOOK.md#pre-release-content-form-cutover)
    across all five collections, including bound caches. Keep `review_required`
    cases out of automatic rewrites. Verify both ID generations, effective dates,
    code replay, the selected index and joint rollback on staging before production.

14. **Reconcile ontology IRIs before writing artifacts.** Verify the catalog,
    effective service allowlist and [Rule 31 report](TERMINOLOGY-RUNBOOK.md#reviewing-constraint-iris)
    together on each target. Review differing declarations, including shortened
    OBO IRIs, AIO and MONDO. Require ownership evidence for MSR and MAMO-SCR-ONTO,
    and for the shared OCDARWN and OCDARWNE declaration. Correct source metadata
    in a new capture and preserve frozen identities and exact acronym spelling.
    Validate round trips and rollback for eligible repairs. Keep authority and
    acronym as the lookup key for disputed, shared and missing IRIs.

<a id="store-ingest-and-identity"></a>

15. **Preserve NCBITAXON identifiers.** Verify a publisher-backed mapping from
    BioPortal to OBO or ingest a compatible representation. Check saved identifiers,
    trees, branches, membership and pins before changing routing. Never infer
    equivalence from a shared numeric suffix.

16. **Review FLOPO and BIBFRAME for promotion.** Verify FLOPO’s imported retirements,
    browse roots, prior pins and the RO and TRANS identities. Resolve BIBFRAME’s
    retired title classes and spelling discrepancy. Compare picker, detail and
    membership results through [staged promotion](TERMINOLOGY-RUNBOOK.md#verified-snapshot-promotion-local--staging--production).

17. **Recover failed downloads and expand coverage.** Verify Getty’s AAT distribution,
    GEMET’s multilingual export, a public CPONT release and a complete PR transfer.
    Extend OLS and authorized OntoPortal coverage with distinct source systems and
    backfill DDSS, GAZ and NCBITAXON history within measured resource limits.
    Keep historical GAZ work separate from its current distribution.

18. **Improve EPA substance coverage and availability.** Compare Method 1633 with the
    final 1633A panel when requested, report membership changes and preserve old pins.
    Persist the CompTox registry, schedule updates and distinguish readiness from
    process health. Keep retrieval and publisher dates separate.

19. **Improve definitions, titles and language support.** Compare NCBITAXON,
    ICD10CM and CEDARVS with the publisher files for the selected releases. Check
    GENEPIO’s remaining gaps, SKOS predicate declarations and empty preferred
    labels. Decide how to show comments and review sources titled only by acronym. Decide how fields,
    search and hierarchy choose a language and whether to return all translations.

20. **Verify publisher status and conflicting identifiers.** Start with the [seven referenced
    sources](TERMINOLOGY-REFERENCE.md#source-review) whose status is unknown. Require submission
    evidence before applying retirement penalties and resolve GFF-M4M and M4M-CHAR’s conflicting labels with
    their publishers. Test each source alone, together and under pins.

## Value constraints

21. **Qualify definition and binding writes separately.** Exercise authorized and
    denied writes, reference integrity, publication, failure recovery and rollback
    on staging before enabling either production switch.

22. **Model permissible values and missing data.** Support standalone lists with
    codes, displays, definitions, optional concept IRIs and ordinals. Define a separate
    missing-value policy for coded, numeric, temporal and duration fields, aligned
    with HL7 `DataAbsentReason`.

<a id="legacy-value-set-migration"></a>

23. **Migrate caDSR constraints.** Resolve the [mapping exceptions](TERMINOLOGY-REFERENCE.md#legacy-value-set-inventory)
    and decide how to represent separate code meanings. Rehearse versioned `CADSR-VS`
    bindings by public ID and version on staging. Review conflicting term counts
    using [the offline inventory](TERMINOLOGY-RUNBOOK.md#inventory-of-legacy-value-sets).
    Compare rules and saved answers,
    distinguish retired CDEs from failed mappings, and require an unchanged rerun
    before migrating production.

24. **Retire legacy value sets.** Convert `CEDARVS` and `NLMVS` lists and migrate
    their consumers, including references outside `valueSets` and in cached rules.
    Resolve unreadable schema locations. Require fresh staging and production
    inventories with no remaining dependencies before removing singular and plural forms from schemas, Java and
    TypeScript libraries, services, editors, fixtures and documentation.

25. **Define stewardship and retirement.** Adopt [shared provenance](BACKEND-ROADMAP.md#shared-artifact-provenance)
    for steward, contact, purpose, license, copyright and identifiers. Show change
    notes, deprecation, retirement and versioned successors in Workspace, the designers
    and OpenView.

26. **Define binding strength.** Keep required membership as the default and specify
    how extensible and preferred bindings handle other terms, free text and warnings
    consistently in editors and instance validation.

27. **Make constraints discoverable by their values.** Validate the explicit-answer
    OpenSearch projection under real permissions. Check totals and continuation pages
    after revocation with delayed index updates. Keep answer search disabled until
    hits, counts and pagination respect current access.

28. **Exchange FHIR R4 and R5 ValueSets.** Align Java and TypeScript import and export,
    the designer, OpenView and downloads. Check inactive terms, hierarchy operators,
    code systems, metadata, unsupported rules and pin extensions against real HL7,
    US Core, IPS, genomics and authorized VSAC examples. Check historical system IRIs,
    SNOMED edition mismatches, expansions and verdicts on staging.

## Store operations

29. **Schedule refreshes and track tag history.** Poll version lists, check single-file
    sources less often, and distinguish adding history from moving `latest`.
    Capture tag changes from the first refresh activation, batch SQL, manual ingest,
    source reassignment and cutover. Isolate candidate snapshot writes from
    the baseline and include every event mapping and archived import in promotion
    checks. Record reasons and times separately from
    publication dates. Test upgrades from earlier catalogs and rollback. Set a retention budget and retire
    superseded backups and evidence only after reviewing pins, references and rollback needs.

30. **Keep the catalog and index consistent.** Confirm startup reporting on staging
    and test partial failures across the complete serving manifest. Publish changed
    index slices with every manual re-ingest. Verify that each refresh observation’s
    code map is available before activation. Compare search, detail, hierarchy,
    validation and saved code mappings before switching.

31. **Test tenfold growth in release history.** Repeat cold lookups, backup
    and restore on deployment-sized storage. Compare the three-column snapshot
    index with the current schema under representative traffic and measure
    incremental grouping against full index rebuilds.
    Verify historical pins and current search results after each replacement.

## Search and ranking

32. **Use consistent match ordering.** Decide how a whole word in a synonym
    compares with a preferred-label prefix and when a bare local identifier can
    lead the results. Replay indexed, pinned and combined queries on real releases,
    including ontology titles, translations and compact identifiers.

33. **Evaluate recommendations and host preferences.** Keep alphabetical browsing.
    Compare authority analytics and CEDAR usage with position bias corrected before
    weighting selections. Test host preferences, concentration and effects on new
    ontologies. Change the ranking formula only with a measured gain.

34. **Measure and improve picker latency.** Compare concurrent typing, cancellation,
    short queries and page reuse across browsers against the [latency targets](TERMINOLOGY-REFERENCE.md#search-performance-targets).
    Measure concurrent facet requests and query variants that differ only in
    whitespace. Compare relevance, ordering, counts, pins, disk cost and request
    volume before changing caching or debounce.

35. **Retire `/bioportal/search` safely.** Trace deployed and external callers
    and verify legacy Template Editor class search, including remote-only sources,
    before migrating its callers or removing the route.
    Keep legacy validation and integrated search separate from this decision.

## Designer and resource links

36. **Protect in-progress picker selections.** Verify the updated picker and
    designer together in deployed hosts, including nested overlays, touch layouts,
    keyboard navigation, explicit cancellation and edits left unapplied.

37. **Align public links with the constraint model.** Derive the reduced resource
    reference schema from the shared model and check Java, TypeScript, YAML and JSON
    agreement. Check background-tab recovery and measure conditional requests
    when reopening large mixed-provider artifacts before sharing polls within an access context or adding a fallback page.

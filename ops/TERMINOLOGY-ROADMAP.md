# CEDAR terminology roadmap

Use [engineering](#engineering) to choose implementation and investigation work,
[deployment verification](#deployment-verification) to plan rehearsals and rollout,
and [external dependencies](#external-dependencies) to find decisions, access or
source material CEDAR needs from others. Check each source against its exact release.

<a id="the-model"></a>
<a id="the-search-api"></a>
<a id="the-term-picker"></a>

See the [runbook](TERMINOLOGY-RUNBOOK.md) for procedures, the
[lessons](TERMINOLOGY-LESSONS.md) for evidence and the reference for the
[model](TERMINOLOGY-REFERENCE.md#the-model), [search API](TERMINOLOGY-REFERENCE.md#the-search-api),
[picker](TERMINOLOGY-REFERENCE.md#the-term-picker) and
[deferred scope](TERMINOLOGY-REFERENCE.md#deferred-scope).

<a id="content-format-migration"></a>

1. **Complete the production migration to `CEDAR-content-v2`.** Determine which
   existing releases still need v2 identifiers given the fresh ontology baselines.
   Inventory v1 pins across all five production artifact collections, including
   cached rules on bound fields. Preserve historical source identities and keep
   `review_required` cases out of automatic rewrites.

   Apply the [cutover](TERMINOLOGY-RUNBOOK.md#pre-release-content-form-cutover)
   to eligible releases and rewrite only `format_equivalent` pins. Verify that
   old and new IDs resolve correctly, effective dates and code mappings are
   preserved, and the search index matches the selected releases. Keep the
   store and artifacts recoverable together.

## Engineering

### Terminology Source Issues

2. **Resolve the legacy search dependency.** Trace external callers of `/bioportal/search`
   and migrate the legacy Template Editor before retiring the route. Keep validation
   and integrated search separate. For CCONT, CHEAR, DINTO, HHEARP and NDDO, compare
   a curated import with explicit remote discovery using the [saved targets](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#saved-targets-and-candidate-releases).
   Require a named source, bounded requests, private credentials, no artifact data
   and a visible “BioPortal · Unversioned” notice. Never send ordinary queries or
   substitute a remote answer for a missing pin or failed local lookup.

   Resolve CHEAR’s missing `DocumentTitle` and CCONT’s root-only branch.
   Test imported terms, exact IRIs, complete branches, defaults, translations,
   mixed rules, publication, save and reopen. Surface unsupported leaf rules,
   incomplete results, throttling and timeouts before allowing selection.

3. **Complete offline OWLAPI 5 replay.** Recover the original entry points, bases
   and complete import graphs per release, including archive-only dependencies for
   ICPS and OCRE. Resolve generated QUDT2-1 class IRIs, parser failures and competing
   or missing declarations. Decide how to display language variants and represent
   [multiple asserted successors](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#skos-labels-and-replacement-iris)
   before replacing a SKOS, AAT or OCDARWN projection.

4. **Extend source coverage and history.** Keep OLS and authorized OntoPortal
   sources distinct. Backfill DDSS, GAZ and NCBITAXON within measured resource
   limits. Keep GAZ history separate from the current distribution. Obtain a
   compatible NCBITAXON representation or a verified IRI mapping. Compare all
   saved identifiers, trees, branches, membership and pins before changing routing.

5. **Improve labels and descriptions.** Investigate SKOS predicate declarations,
   empty labels and acronym-only titles. Identify authoritative sources for
   [absent definitions](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#definitions-in-the-selected-files).
   Specify when to show comments, how fields, search and hierarchy choose a
   language and when to show all translations.

### Value constraints

6. **Model permissible values and missing data.** Support standalone lists with
   codes, displays, definitions, optional concept IRIs and ordinals. Define a
   missing-value policy for coded, numeric, temporal and duration fields aligned
   with HL7 `DataAbsentReason`.

<a id="legacy-value-set-migration"></a>

7. **Resolve caDSR conversion exceptions.** Decide how to represent separate code
   meanings. Use the [offline inventory](TERMINOLOGY-RUNBOOK.md#inventory-of-legacy-value-sets)
   to reconcile conflicting counts against actual members, recover mismatched
   domains and review [mapping exceptions](TERMINOLOGY-REFERENCE.md#legacy-value-set-inventory)
   with the owners of the affected fields. Check whether a reused answer
   IRI has changed meaning across domain versions and resolve conflicting
   retirement status or damaged labels before publication.

8. **Retire legacy value sets.** Convert `CEDARVS` and `NLMVS` lists and migrate
   consumers, including references outside `valueSets` and in cached rules.
   Resolve unreadable schema locations. After [migration verification](#value-set-rollout),
   remove singular and plural forms from schemas, Java and TypeScript libraries,
   services, editors, fixtures and documentation.

9. **Implement stewardship and retirement.** Adopt [shared provenance](BACKEND-ROADMAP.md#shared-artifact-provenance)
   for steward, contact, purpose, license, copyright and identifiers. Show change
   notes, deprecation, retirement and versioned successors in Workspace, the designers
   and OpenView.

10. **Define binding strength.** Keep required membership as the default and specify
    how extensible and preferred bindings handle other terms, free text and warnings
    consistently in editors and instance validation.

11. **Exchange FHIR R4 and R5 ValueSets.** Align Java and TypeScript import and
    export, the designer, OpenView and downloads. Cover inactive terms, hierarchy
    operators, systems, metadata, unsupported rules and pin extensions with HL7,
    US Core, IPS, genomics and authorized VSAC examples. Distinguish an
    exact round trip from one that needs an accompanying `codeMapping`.
    Test systems with no publisher version, a reused version or identical
    content across R4 and R5. Make any loss of pin precision explicit.

<a id="store-ingest-and-identity"></a>

### Store operations

12. **Schedule polling and budget retention.** Choose provider intervals, quotas,
    retry limits and a polling schedule using the [due report](TERMINOLOGY-RUNBOOK.md#planning-refreshes).
    Keep history imports separate from tag activation. Budget for saved pins,
    evidence and rollback before pruning any backup or archive.

13. **Publish manual re-ingests consistently.** Isolate candidate writes and
    publish updated index slices with every manual re-ingest. Check the complete
    import archive and all observation bindings during promotion. Exercise
    interrupted transfers and rollback across the entire serving manifest.

14. **Qualify a larger release history.** Repeat the [catalog index comparison](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#restoring-the-serving-files)
    with cold caches, representative traffic and deployment storage. Measure
    backup and restore of a larger physical store. Compare incremental grouping
    with a full rebuild and verify historical pins and current search.

### Search and ranking

15. **Set search order across query paths.** Decide when a synonym containing
    a whole word should outrank a preferred-label prefix and when a bare local
    identifier can lead results. Replay indexed, pinned and combined queries
    with real titles, translations and compact identifiers. Check exact matches
    on secondary notations and accented capitals across all paths.

16. **Evaluate recommendations and host preferences.** Preserve alphabetical browsing.
    Compare authority analytics with CEDAR usage after correcting for position bias.
    Measure concentration, host preferences and effects on new ontologies before
    changing the ranking formula. Include a held-out set with varied sources
    and evidence of what users could see at each position.

17. **Measure end-to-end picker latency.** Compare concurrent typing, cancellation,
    short queries, page reuse, facets and whitespace variants across browsers
    against the [latency targets](TERMINOLOGY-REFERENCE.md#search-performance-targets).
    Check relevance, ordering, counts, pins, disk cost and request volume before
    changing caching or debounce.

## Deployment verification

The [production hash migration](#content-format-migration) takes priority over the checks below.

<a id="publication-and-source-selection"></a>

### Publication and catalog checks

18. **Qualify EPA coverage and availability.** Verify registry startup, scheduled
    refresh, outage recovery, cache age and readiness on staging. Compare the
    Method 1633 and final 1633A panels before any requested switch, report membership
    differences and preserve historical EPA pins.

19. **Verify class pins at publication.** Deploy terminology before resource
    and run the [publication checks](TERMINOLOGY-RUNBOOK.md#checking-class-pins-at-publication)
    on staging. Repeat the [published template inventory](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-published-template-class-pins)
    against the selected catalog. Preserve published IDs, confirm exact historical
    lookup and check every saved answer before republishing an affected template.
    For publisher corrections, check current references, defaults and hierarchy
    before offering new class IRIs. Test GFF-M4M and M4M-CHAR separately, together
    and under pins.

20. **Qualify each unversioned distribution before refresh.** Inventory live GAZ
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

21. **Deploy the corrected store verifier.** Include it in the next ingest release.
    Run read-only deep verification on the selected staging and production stores.
    Check exact file paths on the destination, historical pins and dangling tags.
    Keep unversioned sources free of a historical `latest` tag. On staging verify startup reporting, upgrades
    from earlier catalogs and rollback.

22. **Qualify ICD10CM, LOINC and NCIT releases.** Compare [candidate releases](https://github.com/metadatacenter/cedar-research/blob/main/findings/025-terminology-replay.md#release-comparison-and-branch-membership)
    with live answers, reusable elements and complete rules, including exclusions,
    actions and bound caches. Check whole-ontology fields with the matching licensed
    SNOMEDCT edition. Apply [owner decisions](#release-decisions) before switching.
    On staging combine corrected NCIT ownership with prior pins and events.
    Verify search, detail, hierarchy, validation, declared versions, both FHIR
    directions, saved mappings and rollback before moving a production tag.

23. **Test explicit code maps and FHIR replay on staging.** Select each of the
    [28 separate mappings](TERMINOLOGY-RUNBOOK.md#qualifying-codes-when-original-imports-are-missing)
    by ID and full object, preserve defaults and leave uncoded imports unresolved.
    Check historical system IRIs, SNOMED editions, ValueSet expansions and validation
    results. Include a batch with one mapping for a different release.
    Verify the invalid item cannot suppress valid responses in either direction.
    Before installing a rebuilt FHIR catalog, look for existing pins to
    systems omitted by empty package entries.

24. **Qualify the cleaned hierarchies on staging.** Compare the [replacement selections](TERMINOLOGY-RUNBOOK.md#reviewing-parser-error-replacements)
    for ABD, BP-METADATA, EMI, MSV, OCRE, OGI, OGSF, QUDT, QUDT2 and QUDT2-1 with
    the live catalog. Verify the signed-in picker, branch expansion, search index,
    historical pins and rollback before changing shared selections. Check EMI
    against the [publisher’s domain declaration](#publisher-corrections).

<a id="release-and-rollout"></a>
<a id="ontology-iri-repairs"></a>

### Ontology identity and migration

25. **Qualify ontology IRI repairs on each target.** Compare the catalog, effective
    service allowlist and [Rule 31 report](TERMINOLOGY-RUNBOOK.md#reviewing-constraint-iris).
    Check shortened OBO IRIs, AIO and MONDO. Correct source metadata in a fresh
    capture while preserving frozen identities, exact acronym spelling and declared
    `.owl` suffixes. Test round trips and rollback before applying eligible repairs.
    Use authority and acronym for shared, missing or disputed IRIs. Reconsider an
    IRI as a cross-source key only with [ownership evidence](#source-ownership).

26. **Qualify FLOPO and BIBFRAME for promotion.** Verify FLOPO’s imported retirements,
    browse roots, prior pins and RO and TRANS identities. Resolve BIBFRAME’s retired
    title classes and spelling discrepancy. Compare picker, detail and membership
    results through [staged promotion](TERMINOLOGY-RUNBOOK.md#verified-snapshot-promotion-local--staging--production).

### Value constraints and editors

27. **Qualify definition and binding writes separately.** Exercise authorized and
    denied writes, reference integrity, publication, failure recovery and rollback
    on staging before enabling either production switch.

<a id="value-set-rollout"></a>

28. **Rehearse value-set migrations.** Bind `CADSR-VS` by public ID and version on
    staging. Resolve conflicting member lists and check all legacy defaults.
    Compare rules and saved answers and require an unchanged rerun before
    production migration. Obtain fresh staging and production inventories with no
    remaining dependencies before removing legacy value-set support.

29. **Verify permissions for answer search.** Test the OpenSearch index of explicit
    answers under real permissions, including revocation with delayed index updates.
    Enable discovery by value only when hits, totals and continuation pages respect
    current access.

30. **Verify pending selections in deployed hosts.** Exercise the picker and designer
    together with nested overlays, touch layouts, keyboard navigation, explicit
    cancellation and unapplied edits. Coordinate the [component pin checks](FRONTEND-RUNBOOK.md#component-staleness)
    and [independent UI review](FRONTEND-RUNBOOK.md#independent-ui-review) with the
    frontend release.

31. **Verify public resource links in deployed hosts.** Exercise background tabs,
    account changes and retries. Measure conditional requests on large mixed-provider
    artifacts with real response times and permissions. Require access isolation
    before sharing polls and establish a need before adding a fallback page.

## External dependencies

### Field owner decisions

32. **Confirm replacement classes for publication.** Ask the field owners to review
    ENVTHES 5.0.15 for the draft copy and supply the intended IRI for the missing
    ZONMW-CONTENT generic class.

<a id="release-decisions"></a>

33. **Decide which branch changes to accept.** Ask owners of the four published
    templates using `LP31426-7` whether to pin LOINC 281 or accept the changed
    choices in 283. Obtain replacements for draft branches using LOINC `LP32737-6`,
    LOINC `LP21223-0` or retired NCIT `C168548`. Include affected reusable elements.

<a id="unversioned-sources"></a>

34. **Confirm the scope of the GAZ field.** Use the [field replay](https://github.com/metadatacenter/cedar-research/blob/main/findings/022-ontology-hash-audit.md#update-22-december-2026-retained-history-and-field-exceptions)
    to ask whether the owner wants the single affected class alongside the
    `GAZ_00000448` branch. Ask separately whether the field should include
    geographic containment through `located_in`. Require a distinct publisher identity
    before considering versioned service.

35. **Confirm HHEARVS institution membership.** Ask owners to identify the four
    intended institutions and the publisher to supply three missing concepts,
    labels and the disconnected concept’s parent. Never infer a parent locally.
    Request publisher clarification of the 942 disconnected concepts and the
    HHEAR and TopBraid imports or obtain a self-contained public SKOS release.

### Publisher evidence and access

36. **Obtain authoritative class IRI mappings.** Request a public base IRI and a
    mapping for COGAT submission 8 `file:` IRIs, corrected percent escapes for
    the ELD and NCOD burns concepts and a BioPortal-to-OBO mapping for NCBITAXON
    if needed. Require mappings that preserve existing identifiers for saved answers.

<a id="source-ownership"></a>

37. **Confirm source ownership and publisher status.** Obtain evidence for the
    MSR and MAMO-SCR-ONTO claim and the shared OCDARWN and OCDARWNE declaration.
    Obtain submission evidence for the [seven referenced sources](TERMINOLOGY-REFERENCE.md#source-review)
    before applying retirement penalties. Resolve GFF-M4M and M4M-CHAR’s conflicting
    labels with the publishers.

<a id="publisher-corrections"></a>

38. **Obtain corrections to source assertions.** Ask EMI’s publisher for the
    intended domain of `emi:hasIonization` and OCDARWNE’s publisher for corrected
    literals typed as `xsd:anyURI`.

39. **Recover missing historical files.** Seek the matching FLOPO download, the
    outstanding ICPS, OCRE and OFL dependencies and the four QUDT2-1 imports.
    Require contemporaneous import records before treating a recovered code map
    as evidence of what a historical extraction read.

40. **Secure distributions and serving rights.** Obtain and verify Getty’s AAT
    distribution, GEMET’s multilingual export, a public CPONT release and a
    complete PR transfer. Confirm rights and scope for GAZ and HHEARVS before
    each refresh and for each BioPortal discovery source before enabling it.
    Review licensed sources separately, including access to the matching SNOMEDCT
    edition for mixed fields.

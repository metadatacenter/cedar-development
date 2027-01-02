# Controlled-Term YAML Cutover and caDSR Reimport

[Contract and migration examples](TERMINOLOGY-REFERENCE.md#naming) ·
[Testing guide](TESTING-RUNBOOK.md) · [Direct importer](../../cedar-adapters/cadsr/docs/direct-cadsr-import.md)

## Before Enabling New Writers

1. Record the Java source revision, refresh the TypeScript concordance locks from
   that revision and require `cedarcli check concordance`. Release matching readers,
   services, editors, MCP servers and importers together. Convert authoring examples,
   automation and private YAML archives before switching clients. Restart MCP clients
   after replacing their jars. Test rollback of the whole set, including any new
   writes. An older service may interpret a named list as a vocabulary.
2. Repeat the [offline snapshot audit](TESTING-RUNBOOK.md) with the release binaries.
   Check full and compact YAML across both readers, explicit JSON kinds, bindings,
   publication, saved IRIs and search. Verify that an unavailable vocabulary still
   fails verification while an answer defined by the list works without it.
   Review any JSON `Value` carrying `iri` or `sourceIri`, `sourceSystem` or a release.
   Resolve the intended role with the owner before patching. Keep the original JSON.
   Rescan each destination for duplicate literal labels and competing selections
   in single-choice fields before rollout. Resolve any new cases by document
   and path, preserving every distinct answer and checking linked instances.
3. Compare generated search documents, codes, labels and aliases against the
   current index. Reindex changed documents after the switch and check access as
   both a reader and a user without access. Verify listed answers, vocabulary
   lookups and mixed fields on fresh and saved forms. Exercise default values,
   exclusions, pinned branches, editing, download and a saved answer round trip.

## caDSR Rehearsal and Cutover

Settle the YAML contract before starting caDSR reingestion or deciding on FHIR reimports.

4. **Verify the standalone importer.** Record the separate `cedar-adapters`
   revision and build it with Java 21. From the CEDAR workspace run
   `python3 cedar-test-artifacts/contracts/value-constraints/coverage/connected/check.py "$CEDAR_HOME" --cadsr "$CEDAR_HOME/cedar-adapters/cadsr"`.
   Require a successful publication, unchanged bindings on repeat imports and
   no terminology calls for listed values. Confirm the exact NCIT, HGNC and
   NCBITAXON pins through the destination versions API before applying. Decide
   whether to defer the taxonomy CDE where the reviewed OBO release is unavailable.
   Check the deployed writers before
   applying any plan. Updating the core build alone does not update the adapter.
5. **Inventory each destination.** Record the server, folder IDs, owners,
   permissions, categories, source export checksum and importer version. Suspend
   scheduled imports during the change. Keep a separate private ledger, pending
   journal, plan, crosswalk and preimages per installation. Take a restorable
   backup of content and graph state and test restoration. Include the search
   rebuild procedure and retained versions. Never reuse plan digests across hosts.
6. **Map dependencies before deleting anything.** Enumerate every CDE field,
   published domain revision, template and element copy, bound snapshot,
   reference and saved answer. Join by CDE and domain public ID plus version and
   compare the full answer IRI and exact submitted code. Separate importer-owned
   assets from user edits, shared constraints and unrelated historical lists.
   A folder, IRI prefix or the text `LOCAL` alone is insufficient evidence.
   Keep historical collections frozen. Review unsupported domains and collisions.
   Build the answer crosswalk by old IRI and upstream domain revision. An old
   IRI can have multiple targets across revisions. Hold answers with unknown
   revisions for review. Both the new IRIs and the change from `LOCAL` to
   `caDSR` affect the rule digest.
   The importer refuses different rules for the same public ID and domain version.
   Retain a referenced revision and its ledger on that conflict. Compare a clean
   import in a separate destination and plan any successor bindings explicitly.
   Never erase the ledger to bypass a conflict or invent an upstream version.
7. **Rehearse locally on S1, S2 and L, in order.** Run the direct importer's
   connected dry run on the existing installation. Compare in-place revision and
   replacement plans. Rehearse a clean import in isolated local folders with a fresh
   ledger and a pinned export. Refresh categories first. Where a clean reset is
   required, remove only reviewed disposable fields first, then unreferenced
   constraints in reverse dependency order. Preserve referenced published IDs.
   The importer never deletes resources. Treat deletion as a distinct reviewed
   operation and stop when any incoming reference is unexplained.
8. **Reingest and prove equivalence.** Dry-run against the actual target folders
   after any inventory change. Review `plan.json`, `crosswalk.json`, omissions,
   retirements, collisions and proposed successors. Apply only the matching
   digest. Publish domain definitions before binding fields. Compare all codes,
   labels, display labels, ordering, defaults, actions, permission sets, category
   assignments, revision bindings and existing answers. `source: caDSR` must
   produce JSON `Value` or `termType: value`. Require zero lost or remapped
   answers and no unexpected changes on a repeat dry run. Exercise interruption
   recovery with the journal. Restore and repeat before promoting the procedure.
9. **Rehearse on staging, then schedule production separately.** Use a new
   destination-specific inventory, backup, dry run, digest and approval on each.
   Prefer new revisions or successors for anything referenced. Keep the old
   resources accessible through verification and retire only proven orphans.
   Recheck permissions, search, bindings, sample forms and the complete automated
   comparison before reopening writes. Production also requires `--allow-production`.
   Stop on any unexpected change, missing binding, failed publication or answer
   mismatch. Preserve the journal, restore touched drafts, undo only unreferenced
   creations in reverse order and use the tested backup for a destructive reset.
   Rebuild the affected index and repeat the checks before resuming imports.

## FHIR Decision

10. Inventory the FHIR vocabulary bindings and release pins at each destination.
    Confirm the terminology service can resolve each source and exact release.
    The standalone adapter can exchange a ValueSet even when a deployment lacks
    the code system that would verify its concepts. Restore missing vocabulary
    content or review the affected bindings before changing any definition.
11. Replay representative and pinned FHIR ValueSets with `cedar-adapters/fhir`
    in each rehearsal. Compare code system, canonical URI, version, code,
    expansion, exclusions and exported compose rules. Leave matching definitions
    in place. Investigate a difference at its source before proposing a targeted
    reimport. Keep a separate inventory and rollback plan for any affected data.

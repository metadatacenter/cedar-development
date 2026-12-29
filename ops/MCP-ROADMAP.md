# CEDAR MCP Servers — Roadmap

Open work across the four MCP servers under `$CEDAR_HOME/mcp`. Building, configuring and testing
them is in [MCP-RUNBOOK.md](./MCP-RUNBOOK.md).

Everything open lives here, whether it spans the servers or sits inside one of them. Each
repository keeps a DESIGN.md for the principles that govern it and a README for the tool surface
it offers.

Item numbers are contiguous and change as work leaves the document. Refer to the concrete change
by name in commits.

## Across the Servers

- **1. Build and release the MCP servers with everything else.** Four repositories, none part of
  `cedarcli build java`, and until now unmentioned by [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md) or
  [RELEASE-RUNBOOK.md](./RELEASE-RUNBOOK.md). The three Maven servers run `mvn verify` in CI on every
  push to `main`, which covers a change made in their own repository. Nothing builds them when
  `cedar-artifact-library` moves, and `bioportal-term-mcp` has no workflow at all.

  What that costs is particular to an MCP. **A tool's description is the only documentation the
  calling model ever reads, and it ships inside the jar.** `cedar-artifact-rest-mcp` once ran a
  30 July jar whose descriptions had been rewritten on 9 August, so a client spent a fortnight
  reading a surface that no longer described the tools — and a wrong description is followed, not
  ignored. A stale MCP jar is worse than a stale service jar.

  Deliver:

  - Build the three Maven servers with the rest. When `cedar-artifact-library` advances, bump its
    two MCP consumers in the same delivery and build them after the declared library release, so a
    signature break fails before a client sees it. The REST smoke's `mcp` suite already refuses a
    `cedar-artifact-rest-mcp` jar older than its sources, and until the build produces that jar, a
    smoke run needs a manual `mvn package` first.
  - Decide whether they join the train-backed release or stay outside it, as CEE and the
    TypeScript model library do. Dependency resolution no longer decides that question:
    `cedar-artifact-rest-mcp` resolves from Maven Central alone, while `cedar-artifact-mcp` and
    `cedar-cee-mcp` resolve a released `cedar-artifact-library` from the BMIR Nexus.
  - Make a running server state which CEDAR it talks to. `ping` reports the build and deliberately
    contacts nothing, so the target is invisible — and it is fixed when the process spawns, so
    editing a client's configuration changes nothing until the server restarts. That combination let
    a server go on writing to whatever it was started against after its configuration had been
    pointed elsewhere, which is a hazard when one of the two is production.

  Two obstacles this item used to carry are gone. The artifact and CEE MCPs once pinned a local
  `cedar-artifact-library:2.8.4-SNAPSHOT` while Maven attempted an obsolete Sonatype repository;
  both now pin a released version from the BMIR Nexus, and the REST MCP has no artifact-library
  dependency. Separately, a rebuild produced a jar that would not start at all, from a
  `json-schema-validator` conflict between the MCP SDK and `CedarValidator`; library 3.0.5 resolved
  it, as the runbook describes.

  Both are the same shape, and a third arrived the same way: moving the artifact MCP off 2.9.3
  broke its build twice on `jackson-annotations`, because each library release brings a newer
  databind that reaches for the annotations release of its own line, and a hand-picked version
  satisfies that only until the next one. Neither server picks a Jackson version by hand now —
  annotations follows databind, and a library bump is one property rather than three. Each surfaced
  when somebody happened to rebuild. The repositories' own CI now catches such a break when the
  bump is committed there, but a library release that nobody bumps them to still goes unnoticed.

- **2. Track the CEE bundle a client actually serves.** `cedar-cee-mcp` pins the CEE by version and
  hash and refuses a mismatch, so what a build produces is known. What a *client* is running is not:
  the jar is loaded when the process spawns, and a rebuilt jar takes effect only after a restart
  nobody is prompted to perform. `ping` reports the MCP's own version and says nothing about the
  bundle inside it.

  The CEE also publishes dev releases faster than anyone bumps a pin, and each one may narrow the
  configuration surface again: 2.0 dropped nine of the fourteen keys this server sent. Nothing
  compares the keys the server sends with a CEE release until somebody moves the pin to it.

- **3. Give the servers a shared release note surface.** Each repository has a README, a DESIGN
  and a CLAUDE.md, and the four sets restate the same conventions — how a jar is built and
  named, that descriptions are documentation, that secrets come from the environment. The
  duplication is mild and mostly harmless, but a convention that changes has four homes to visit.
  Consider whether the shared half belongs here, in the runbook, with each repository keeping only
  what is true of itself.

- **4. Extract the plumbing the three Java servers copy.** Version-resource loading, the `ping`
  tool and its handler, `RegisteredTool`, and the success and error result helpers are copied
  verbatim across the three Java servers. A small `cedar-mcp-common` module in the shared reactor
  would hold them. Do the extraction inside the shared-build change of item 1, so the module is
  built and versioned atomically with its consumers; a separately released dependency is not worth
  creating while these servers still build independently.

## cedar-artifact-mcp

<a id="property-iri-authoring"></a>

- **5. Enforce child property IRIs in both artifact libraries after production coverage recheck.**
  MCP authoring (`cedar-artifact-mcp`), CEE YAML handoffs (`cedar-cee-mcp`), and REST handoff
  descriptions (`cedar-artifact-rest-mcp`) now assign and preserve child property IRIs
  automatically on ordinary fields and elements (while leaving static fields and attribute-value
  groups un-minted and rejecting conflicting `@context` identities), and the multi-call authoring
  to REST workflow and Java/TypeScript byte-identical YAML + matching JSON key-order parity have
  been verified.

  Remaining library-side rollout:

  - Recheck production coverage before rollout and reconcile any remaining missing or conflicting
    child property mappings in stored templates/elements.
  - Require valid property IRIs on ordinary child fields and elements in both
    `cedar-artifact-library` (Java) and `cedar-model-typescript-library` (TypeScript) JSON and YAML
    readers, including compact and expanded exchange forms.
  - Advance MCP library dependencies, rebuild, and restart affected MCP consumers together once
    the stricter library releases land.

- **6. Decide whether one render-if-present YAML form replaces compact and expanded.** Mutating
  tools return the expanded exchange form, and `compact` survives only on the render tools. Whether
  the distinction can disappear altogether is open. A render-if-present form would emit provenance
  — status, version, modelVersion, created and modified — only where it is set, an absent key
  meaning omitted and a present one meaning shown and round-tripped, which leaves the default view
  lean with no lossy compaction.

  The prerequisite carries the cost. That lean default arrives only if `version`, `status` and
  `modelVersion` stop being injected as defaults, both here and in `cedar-artifact-library`'s
  builder and readers, which default them deliberately today. The change reaches CEDAR server
  tooling and the CLI, so it takes coordinating rather than an edit in one server. The asymmetry
  between what the reader defaults and what the builder defaults is written down in neither
  repository and needs describing before any of this can be picked up. One tradeoff to weigh: a
  single form can no longer hide provenance that does exist, such as a server-loaded artifact's
  timestamps, which `compact: true` can.

## cedar-artifact-rest-mcp

- **7. Support the draft-to-publish lifecycle.** `/command/create-draft-artifact`,
  `/command/publish-artifact` and an artifact's `PATCH` with `{"isOpen": …}` carry that
  workflow. They mutate, and publishing is partly irreversible, so take them deliberately rather
  than as part of a CRUD sweep.

## cedar-cee-mcp

- **8. Serve successive calls from one persistent browser tab.** A single tab receiving show and
  fill calls over SSE or polling, in place of a tab per session, would suit repeated
  demonstrations. Tab-per-call is adequate meanwhile, so this waits on the ergonomics mattering.

- **9. Render the editor inside the chat client.** The MCP extension for `ui://` tool-result
  resources would put the editor in the conversation. Revisit when client support is broad and the
  sandbox and CSP story accommodates a 2 MB component bundle that needs network access to the
  terminology service. The localhost-tab approach works in every client today, terminal ones
  included.

## bioportal-term-mcp

- **10. Move BioPortal client to async only if latency becomes a real concern.** TTL caching in
  `_bioportal_get`, RFC 3987 absolute IRI syntax validation in `_require_iri`, and `page`
  pagination on `find_class` and `find_ontology` are in place. Moving to async remains deferred
  until latency warrants it.

- **11. Put a recommender in front of the ranked candidates.** `find_class` ranks by BioPortal's
  string relevance and `find_ontology` by acronym and name overlap. Both surface candidates and
  neither judges which term fits a field, so several related terms searched one at a time can each
  land in whichever ontology matched lexically rather than in one coherent set. Choosing well —
  the right ontology, the right granularity, the intended sense — takes a recommender in the loop,
  either BioPortal's Recommender service or an LLM-scored shortlist over these candidates, scoring
  ontologies and terms for a whole field at once. It belongs in a separate component, not in
  ranking heuristics bolted onto identifier resolution.

## Out of Scope

- **Documenting the tool surface.** What each server offers, and how each tool is worded, belong
  to its README; the principles that govern them belong to its DESIGN.md.
- **The CEE itself.** Building, testing and releasing the web component is
  [FRONTEND-RUNBOOK.md](./FRONTEND-RUNBOOK.md#cee) and [FRONTEND-ROADMAP.md](./FRONTEND-ROADMAP.md#cee); this pair covers only
  how `cedar-cee-mcp` consumes a published bundle.
- **The CEDAR server surface the REST MCP calls.** Endpoint behaviour, validation and content
  negotiation are backend work, in [BACKEND-ROADMAP.md](./BACKEND-ROADMAP.md).

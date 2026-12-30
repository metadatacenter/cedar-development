# CEDAR MCP Servers — Roadmap

Open work across the four MCP servers under `$CEDAR_HOME/mcp`. Building, configuring and testing
them is in [MCP-RUNBOOK.md](./MCP-RUNBOOK.md).

Everything open lives here, whether it spans the servers or sits inside one of them. Each
repository keeps a DESIGN.md for the principles that govern it and a README for the tool surface
it offers.

Item numbers are contiguous and change as work leaves the document. Refer to the concrete change
by name in commits.

## Across the Servers

- **1. Extract the plumbing the three Java servers copy.** A small `cedar-mcp-common` module can
  hold the code that `cedar-artifact-mcp`, `cedar-artifact-rest-mcp` and `cedar-cee-mcp` each carry.
  Publishing comes first. Each repository builds by itself in GitHub Actions, and
  `cedar-artifact-rest-mcp` resolves from Maven Central alone. A dependency that exists only on a
  workstation, or only on the BMIR Nexus, breaks its CI.

  Shared code, by class:

  | Code | Where it is now | Difference between the copies |
  |---|---|---|
  | `ToolSchemas` | all three | the package, and `public` in `cedar-artifact-mcp` |
  | `loadVersion()`, which reads `/<server>.version` | `ArtifactMcpServer`, `CedarRestMcpServer`, `CedarCeeMcpServer` | the resource name, and one more caught exception in `CedarCeeMcpServer` |
  | `ping` definition and handler | all three | the REST server adds its target, redacted; the CEE server adds the bundle identity |
  | `RegisteredTool` | `ArtifactCrudTools`, `CeeTools` | none; `cedar-artifact-mcp` passes the SDK's `SyncToolSpecification` instead |
  | `success`, `text` and `error` result helpers | `ArtifactCrudTools`, `ValidateArtifactTool`, `CeeTools`, and about 38 tool classes in `cedar-artifact-mcp` | names and overloads |
  | Handler guard that turns an unexpected exception into an error result | `ToolSafetyNet` in `cedar-artifact-mcp`, `ToolGuard` in `cedar-artifact-rest-mcp` | `ToolGuard` redacts; `cedar-cee-mcp` has no guard |
  | `StdioGuard`, which answers an undecodable line without ending the session | `cedar-artifact-mcp` | the other two servers lack it |
  | Startup, keep-alive and shutdown hook in `main` | all three | the services each one starts |
  | `ToolCalls` test helper | all three | the package |
  | `nullaway` profile | all three POMs | the annotated packages |

  `CedarConfig`, the REST server's redaction rules and `CeeBundleIdentity` describe one deployment or
  one bundle and stay in their servers.

  Deliver:

  - Create the repository, with its own version, tests and CI, and publish a release to Maven
    Central. The BMIR Nexus is enough for the other two servers and not for
    `cedar-artifact-rest-mcp`.
  - Move the consumers to that release one at a time. Confirm each one's GitHub Actions run before
    the next.
  - Give every server both guards as it moves.

## cedar-artifact-mcp

<a id="property-iri-authoring"></a>

- **2. Advance MCP consumers to the stricter child-property-IRI library releases.**
  MCP authoring (`cedar-artifact-mcp`), CEE YAML handoffs (`cedar-cee-mcp`), and REST handoff
  descriptions (`cedar-artifact-rest-mcp`) assign and preserve child property IRIs automatically on
  ordinary fields and elements (while leaving static fields and attribute-value groups un-minted
  and rejecting conflicting `@context` identities), and production coverage (`121,397/121,397`
  ordinary fields and `18,352/18,352` child elements) plus strict enforcement across both
  validators (`CedarValidator`, `SchemaArtifactValidator`), both JSON readers (`JsonArtifactReader`,
  `JsonContainerArtifactReader`), and both expanded/full YAML readers (leaving compact YAML
  read-only display exempt) are now in place and verified on the full production corpus.

  Remaining rollout step (coordinate with item 4):

  - Advance MCP library dependencies, rebuild, and restart affected MCP consumers together once
    the stricter `cedar-artifact-library` 3.0.16 and `cedar-model-typescript-library` releases land.
    `cedar-artifact-mcp` and `cedar-cee-mcp` already pin `3.0.16-SNAPSHOT`. Their GitHub Actions
    runs fail until the release, because their only extra repository holds releases.

- **3. Decide whether one render-if-present YAML form replaces compact and expanded.** Mutating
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

- **4. Align `cedar-artifact-mcp` temporal vocabulary and parameter with `cedar-artifact-library` 3.0.16.**
  `cedar-artifact-library` 3.0.16 replaces `inputTimeZone` with `timezoneEnabled` in YAML (matching
  `create_value_constraint`, which already exposes `timezone_enabled`). When bumping
  `cedar-artifact-library.version` in `cedar-artifact-mcp/pom.xml` to `3.0.16` (once released to
  BMIR Nexus), update `YamlVocabulary.java` (`inputTimeZone` → `timezoneEnabled`),
  `CreateFieldTool.java` + `README.md` (`input_time_zone` → `timezone_enabled`), and
  `CreateFieldToolTest.java` (`yaml.get("timezoneEnabled")`). Both `cedar-artifact-mcp` (383 tests)
  and `cedar-cee-mcp` (56 tests) are already verified green against `3.0.16-SNAPSHOT`.

## cedar-cee-mcp

- **5. Serve successive calls from one persistent browser tab.** A single tab receiving show and
  fill calls over SSE or polling, in place of a tab per session, would suit repeated
  demonstrations. Tab-per-call is adequate meanwhile, so this waits on the ergonomics mattering.

- **6. Render the editor inside the chat client.** The MCP extension for `ui://` tool-result
  resources would put the editor in the conversation. Revisit when client support is broad and the
  sandbox and CSP story accommodates a 2 MB component bundle that needs network access to the
  terminology service. The localhost-tab approach works in every client today, terminal ones
  included.

## bioportal-term-mcp

- **7. Move BioPortal client to async only if latency becomes a real concern.** TTL caching in
  `_bioportal_get`, RFC 3987 absolute IRI syntax validation in `_require_iri`, and `page`
  pagination on `find_class` and `find_ontology` are in place. Moving to async remains deferred
  until latency warrants it.

- **8. Put a recommender in front of the ranked candidates.** `find_class` ranks by BioPortal's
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

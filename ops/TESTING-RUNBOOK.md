# CEDAR Testing Runbook

Start here when choosing verification for a CEDAR change or interpreting its results. This guide
maps the framework across backend services, model libraries, browser applications, embeddable
components, MCP servers and the tooling that tests them. Detailed commands, setup and diagnosis
remain in the linked area runbooks. Paths follow the [command conventions](../README.md#command-conventions).

## Choose Checks for the Change

Combine the applicable rows. Use focused checks while iterating, then complete the gates required
by the change and the requested build or release. A focused pass establishes only its own scope.

| Change or question | Verification and completion | Detailed procedure |
| --- | --- | --- |
| Java logic, persistence or authorization | Focused unit/embedded integration regressions; `cedarcli build java` is the complete Java build, with tests and coverage gates. Opt into `-Perror-prone` for static bug analysis and `-Pnullaway` for compile-time null-safety on annotated packages (`cedar-parent/pom.xml`). | [Java environment](BACKEND-RUNBOOK.md#default-test-environment), [integration matrix](BACKEND-RUNBOOK.md#integration-coverage-matrix) |
| Inter-service HTTP, validation or startup wiring | Build current Java sources, redeploy affected services, verify health/current binaries, then `cedarcli test e2e` against the current frontend selection. | [Runtime acceptance](#runtime-acceptance), [native controller](BACKEND-RUNBOOK.md#the-controller-cedarcli-native) |
| Artifact reading, writing, serialization or validation | Exercise the shared corpus and Java/TypeScript concordance. Validation changes must also pass the production-snapshot audit with `--fail-on-disagreement`; redeploy and smoke affected runtime paths. | [Model agreement](#model-agreement-and-production-data) |
| Search queries, filters, pagination or permission visibility | Run the affected OpenSearch integration suites; use `cedarcli test search --live --tier all` for focused corpus work, then the complete E2E gate. Worker recovery/index-rebuild behavior needs the separate explicit `--maintenance` lane. | [OpenSearch setup](BACKEND-RUNBOOK.md#default-test-environment), [search corpus](BACKEND-RUNBOOK.md#search-corpus-tests) |
| Frontend behavior or shared component integration | Focused units/domain/coordinator/browser regressions, then `cedarcli test frontends` for source verification or `cedarcli build frontends` for the full build, deployment and smoke request. | [Frontend verification](#frontend-verification), [reactor contract](FRONTEND-RUNBOOK.md#the-reactor) |
| Layout, styling, interaction or shared design tokens | Run affected functional, layout, accessibility and pixel checks. Build/deploy, capture affected applications and independently review them. Use `--app all` for shared components/tokens; include touch captures for phone/tablet layout changes. | [Screens and review](#screens-accessibility-and-independent-review), [token verification](FRONTEND-RUNBOOK.md#local-verification-of-unpublished-token-changes) |
| Design-token vocabulary, recipes, icons or shared browser checks | Run the token package/checker/browser suites and strict adoption policy; candidate-consumer and token-reader workflows verify cross-repository use. Confirm those runs cover the current consumer heads. | [Shared design contracts](#shared-design-contracts), [token maintenance](../../cedar-design-tokens/README.md#checks-and-maintenance) |
| Keyboard, focus, announcements or accessibility semantics | Run browser accessibility/keyboard/layout cases and assess the affected criteria. Changes requiring assistive-technology evidence also need the manual protocol. | [Accessibility assessment](FRONTEND-RUNBOOK.md#accessibility-conformance), [screen-reader protocol](FRONTEND-RUNBOOK.md#ced-screen-reader-protocol) |
| Embedding API, package exports, bundle or consumer dependencies | Verify the real distributable and sibling integration. CEE embedding changes trigger the framework-consumer gate; `cedarcli test cee-demos` forces Angular, React and Ember. Test the final staged CEE release candidate with `--cee-package`. | [Consumer demos](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates), [npm release gates](NPMJS-RELEASE-RUNBOOK.md#the-route) |
| Dependency or toolchain update | Run affected consumer gates and the configured dependency audits; check the toolchain and CI environment policies. Advisory results and functional test results answer different questions. | [Dependency checks](BACKEND-RUNBOOK.md#the-dependency-graph-and-dependabot), [CEE shipped-package audit](FRONTEND-RUNBOOK.md#cee-auditing-what-ships), [picker audit](TERMINOLOGY-RUNBOOK.md#building-and-testing-the-picker) |
| Timing, races, state transitions or uncertain saves | Add deterministic order/ownership regressions; exercise the affected seeded histories and browser journeys. Extend generated runs or shuffle journey order when investigating combinations. | [Generated histories](#generated-histories-and-fuzzing), [journey reliability](BACKEND-RUNBOOK.md#journey-contracts-diagnostics-and-reliability) |
| Tests pass but may assert too little | Inspect coverage and run a targeted PIT or Stryker investigation in a scratch copy (`cedarcli test mutate`). Retain useful survivors as behavioral regressions. Mutation runs are outside ordinary gates. | [Coverage](#coverage-and-assertion-strength), [mutation testing](#mutation-testing) |
| Latency, throughput, contention or data-size scaling | Use REST k6, large-store, frontend full-stack or paired-bundle measurements as appropriate. Keep builds and unrelated load idle; compare recorded sources and inputs. | [Performance investigations](#performance-investigations) |
| Terminology store/search behavior or picker changes | Run offline backend/stubbed picker gates; use recorded terminology differential checks for equivalence and the benchmark for cost. Live BioPortal availability is outside release smoke. | [Picker gate](TERMINOLOGY-RUNBOOK.md#building-and-testing-the-picker), [terminology differential](BACKEND-RUNBOOK.md#terminology-differential-testing-corpus), [lookup cost](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) |
| MCP tool, packaging or CEE session behavior | Run server-specific unit/contract checks and, for Java servers, packaged-stdio integration. CEE MCP also needs its production-browser gate; REST smoke exercises REST MCP against the live stack. | [MCP tests](MCP-RUNBOOK.md#test) |
| CLI, reactor, runner, reporter, audit or release controller | Run affected tooling/harness suites. For committed-source CI evidence, use `cedarcli ci run <repo>` and check registry coverage. A harness pass does not verify the product it will test. | [Testing the tooling](#testing-the-tooling), [local CI](BACKEND-RUNBOOK.md#local-ci) |
| Train, release or Docker acceptance | Dispatch/release require passing CI and qualifying source smoke. The hosted train also requires fresh-stack page/component acceptance and every Docker smoke tier to pass against its verified images before publishing completion. | [Release and Docker evidence](#ci-trains-and-release-evidence), [Docker acceptance](DOCKER-RUNBOOK.md#rest-acceptance-gate) |
| Investigate failures or inspect previous results | Read retained diagnostics, first attempts, source identities and scope; use `cedarcli test ui-review-board` for Tests and review triage. Synchronize history only when needed. | [Evidence and history](#evidence-and-history) |

## What Each Layer Proves

The framework uses several independent checks of correctness. Coverage of one layer cannot be
inferred from a pass at another. Counts come from current inventories and reports, not dated
measurements in a runbook.

| Layer | A pass establishes | Boundary |
| --- | --- | --- |
| Static contracts | Lint, types, import boundaries, generated-schema drift, packaging rules and configured size budgets hold. | No executed user behavior. |
| Dependency audits | The configured scanners checked the selected dependency graph for known advisories. | Audit scope and advisory availability limit the result; this is not proof of application security. |
| Static security, image and secret scans | CodeQL, Semgrep, Trivy, gitleaks, `-Perror-prone` and `-Pnullaway` checked source, Dockerfiles/images and git history for bug patterns, null dereferences, CVEs and leaked secrets. | Rulesets have false positives and blind spots; findings require triage and do not replace runtime or authorization tests. |
| Unit/domain | The exercised calculations, handlers, validators and model transitions satisfy their assertions. | Simulated dependencies and domain data do not establish real rendering or service integration. |
| Coordinator/component | Real framework templates and coordination preserve input, state and event contracts. | TestBed/jsdom is not the distributed application. |
| Config, boot and route surface | Configuration loads, an application starts and the declared routes answer as expected. | A protected route returning 401 does not prove its authenticated business behavior. |
| Embedded integration and matrices | Artifact CRUD, graph permissions/inheritance/moves/categories/revocation, sharing/ownership, lifecycle and JSON/YAML negotiation work with real embedded persistence or explicit fakes. | No deployed topology or external-provider availability. |
| Model concordance | Java and TypeScript agree on corpus reading, writing and validation, including the editor's save decision. | A corpus has finite coverage; production snapshots and generated probes extend it. |
| Generated histories | Reproducible operation combinations preserve independent state/ownership invariants. | Bounded generated exploration is not exhaustive. |
| Packaged consumer | The tarball/bundle loads through its public entry points and works in its supported hosts. | Importing source directly cannot supply this evidence. |
| Component browser | The production bundle behaves correctly in the configured browser engines, with controlled fixtures/providers. | Stubbed service responses do not establish live REST correctness. |
| REST acceptance | Real service contracts, authentication, permissions, persistence, protocol behavior and selected OpenAPI response-schema checks satisfy the required inventory. | No browser interaction evidence. |
| Browser journeys | User workflows work through real sign-in, assembled applications and service writes/reads. | Only the declared scenarios and engines are covered. |
| Search acceptance | The shared corpus satisfies exact REST results and browser search scenarios, including permission changes and pagination. | Its declared exclusions remain exclusions. |
| Search maintenance | Worker recovery and reindexing preserve the selected search contracts on the local native stack. | Explicit opt-in; ordinary search/E2E does not exercise service interruption. |
| Pixel/layout/accessibility automation | The selected rendered states match approved baselines and satisfy measured geometry, semantics and accessibility rules. | A pixel match cannot approve a design; axe cannot settle every accessibility criterion. |
| Independent UI review | A reviewer assessed the captured screens/interactions with evidence, declared coverage and calibrated review handling. | Capture success alone is not a review; a reviewed packet is not release certification. |
| Mutation investigation | Tests detect selected deliberate code changes, exposing behavior with weak assertions. | A survivor may be equivalent; a score is not a verdict on correctness. |
| Performance | The recorded workload's latency, loading, error and contention behavior was measured under identified conditions. | Reporting-only timing measurements are not release budgets. |
| Harness/controller tests | Selection, fixtures, scheduling, evidence, cleanup and verdict handling behave as specified. | They do not run or approve the product journey itself. |
| Operational canaries | The selected build-isolation, publication-target, source-CI or snapshot-freshness contract still holds. | Each checks a specific operational boundary, not product correctness as a whole. |

## Run the Right Sources

Use `cedarcli` first. It resolves the selected environment; `cedarcli env status` identifies its
mode, profile and host. Use Java 17 and the repository-pinned Node/toolchain versions. Direct
commands that need CEDAR variables follow the [environment procedure](BACKEND-RUNBOOK.md#environment-select-the-native-mode-first).
The ordinary Java test suites supply their own test environment and need no sourced profile.

Development frontend builds accept uncommitted inputs. `cedarcli build frontends` builds local
producers and consumers together, verifies them, redeploys, checks served bytes and runs whole-stack
smoke. `cedarcli test frontends` performs the source build and checks without deployment or
whole-stack smoke. Neither requires publication, tracked pin changes or a clean checkout.
Narrow selectors still include their required local producers. See the [reactor contract](FRONTEND-RUNBOOK.md#the-reactor)
for completion, conditional gates, reuse, worker budgets and failure recovery.

Record source fingerprints and artifact hashes, not just displayed package versions. A reused
passing result answers only for matching inputs. `--no-reuse` on the frontend build forces its
checks again; otherwise do not repeat an unchanged passing gate without a reason. A previous
runtime left available after a failed build remains diagnostic evidence for that previous build.

## Java and Embedded Integration

`cedarcli build java` builds the parent, combined library/server reactor and clients in dependency
order, and runs unit and embedded integration tests by default. `--skip-tests` explicitly selects
compilation/install only. For iteration, use the affected repository's Maven suite and the documented
test/tag selection.

The full CLI build also requires `$CEDAR_HOME/cedar-test-artifacts/artifacts`. The artifact
library's `corpus-verifiers` profile checks fixture acceptance, YAML round trips and YAML keys in
Maven's `verify` phase. That profile activates only when the sibling corpus exists: a bare
repository `mvn test`, or `mvn verify` without that corpus, does not establish the same coverage.
The [planner](../../cedar-cli/org/metadatacenter/planner/BuildPlanner.py) enforces the prerequisite;
the [artifact-library POM](../../cedar-artifact-library/pom.xml) owns the executions.

The test-support library supplies in-memory authentication and embedded Neo4j, Mongo and MariaDB;
BioPortal and DataCite use local fakes. Test listeners bind `127.0.0.1` on OS-assigned ports.
The `integration` tag distinguishes suites that start applications, stores or socket servers;
the default build includes both tagged and untagged tests. OpenSearch `*IT` suites are the
separate `-Popensearch-it` lane, run by CI against a disposable engine.

Use the [default test environment](BACKEND-RUNBOOK.md#default-test-environment) for fixtures,
isolation, tags and OpenSearch setup, the [integration matrix](BACKEND-RUNBOOK.md#integration-coverage-matrix)
for per-service coverage, and [anonymous contracts](BACKEND-RUNBOOK.md#anonymous-service-contracts)
for unauthenticated behavior. The [sequence regression inventory](BACKEND-RUNBOOK.md#backend-sequence-audit-reproducers)
identifies the maintained suites for deterministic concurrency checks.

## Frontend Verification

The reactor supplies current local packages to every consumer. The individual component gates
remain useful for diagnosis and package-specific work. Its executable source of truth is the
`surfaces` array in [frontend-train.json](build/frontend-train.json): setup, optional package production,
verification, explicit exemptions and final payload budgets. Prebuilt gate variants consume the
preceding producer's output; they are not a substitute for building changed sources.

| Surface | Gate and detailed checks |
| --- | --- |
| Design tokens | Package tests (`npm test`), Python checker tests and `npm run test:browser`; hosted CI also runs `npm run format:check`. [Token checks](../../cedar-design-tokens/README.md#development-and-publishing). |
| TypeScript model | `npm run test:ci`: fixtures, coverage, lint/types, JSON/YAML parity, Java defaults, real package consumer and browser-policy checks; [model procedure](FRONTEND-RUNBOOK.md#cee-building-the-model-library). |
| CEE/CEF | `npm run test:ci`: unit, real-template coordinator, domain, browser/visual and package verification; [complete gate](FRONTEND-RUNBOOK.md#cee-running-the-complete-test-gate), [domain harness](FRONTEND-RUNBOOK.md#cee-running-the-domain-test-harness). |
| CED/CEFD | `npm run test:ci` includes Java authoring conformance, units, lint/types, boundaries, packaging, distribution, container pixels and then functional browsers. [Gate implementation](../../cedar-embeddable-designer/scripts/test-gate.mjs), [detailed checks](FRONTEND-RUNBOOK.md#ced-testing). |
| Term picker | `npm run test:ci`: lint/types, units/i18n, Unicode/packaging, builds, size, browser and staging checks. Run `npm run test:visual` afterward for the separate pixel gate, as both reactor and CI do. [Picker procedure](TERMINOLOGY-RUNBOOK.md#building-and-testing-the-picker). |
| Modern host applications | Their registered reactor checks and production-browser suites; [three-engine policy](FRONTEND-RUNBOOK.md#default-three-engine-coverage). |
| Legacy Template Editor | Karma/ChromeHeadless units after URL/version/model preparation, plus `test/*.test.cjs` controller/service regressions; both appear in the [reactor inventory](build/frontend-train.json) and [CI](../../cedar-template-editor/.github/workflows/ci.yml). |
| Static Content application | Build/package delivery checks; the reactor records an explicit exemption because there is no unit-test script. Deployed page/module checks provide additional delivery evidence. |
| Angular, React and Ember consumers | `cedarcli test cee-demos` always runs, using the demos' checked-out pins by default. `--cee-package <directory-or-tarball>` selects a candidate; the reactor supplies its just-built CEE automatically. [Consumer procedure](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates). |

A component's `test:ci` script is not necessarily its whole hosted workflow. CEE, CED and the
picker run `npm run audit:prod` as an additional **blocking** CI step, outside `test:ci`. CEE's
workflow also checks the complete visual-shard inventory and framework demos; CED's has separate
real-sibling jobs. CEE, CED and the Designer host invoke paired performance workflows. Those do
not impose timing budgets, but loading/measurement failures still fail their jobs. Read each
workflow's `needs`, conditions and additional steps before claiming CI equivalence.

Functional, accessibility, layout and shared-style cases in the eight modern frontend suites run
in Chromium, Firefox and WebKit by default, subject to the explicit exceptions in the browser
policy. Pure pixel comparisons retain the browser, viewport and pinned Linux environment that
define their baselines. Browser execution counts and distinct user requirements are different
quantities. Preserve the existing engine coverage when changing a suite.

Real-sibling integration requires the reactor's CEE/CEF and picker inputs. A designer suite run
without those inputs can skip that integration and cannot establish it. See [reactor evidence](FRONTEND-RUNBOOK.md#reading-reactor-evidence)
and [sibling integration](FRONTEND-RUNBOOK.md#ced-running-it-with-its-siblings).
CED's hosted [integration jobs](../../cedar-embeddable-designer/.github/workflows/test.yml) fetch
the released sibling versions named by the workflow; the development reactor instead supplies
current local source artifacts. Report which composition was tested.

### Shared Design Contracts

The token package owns value/contrast/icon tests, Python adoption-checker tests and browser tests
of the shared layout helpers. `cedarcli check design-tokens --strict` checks source adoption;
`--runtime --strict` additionally checks the selected reactor evidence, not the deployed responses.
The reactor preflight uses local token sources, while standalone/CI adoption also validates the
tracked dependency pins. Consumer browser suites exercise the generated surface/layout contracts.

The token [Consumer contracts workflow](../../cedar-design-tokens/.github/workflows/consumers.yml)
installs a candidate tarball over each consumer's locked dependencies and runs its configured
checks. [Token readers](../../cedar-design-tokens/.github/workflows/token-readers.yml) checks shared
use across consumers. These runs answer for the consumer heads they checked out. `cedarcli check ci`
requires fresh passing cross-repository runs; `--dispatch-stale-contracts` starts missing/stale
ones. See [train preflight](BUILD-RUNBOOK.md#create-a-train) and the
[token maintenance guide](../../cedar-design-tokens/README.md#checks-and-maintenance).

## Model Agreement and Production Data

The Java and TypeScript libraries must agree on reading, writing and validation. The arbiter is
`cedar-model-validation-library`, applied to server writes. CEE's save decision must agree with
that verdict; schema save decisions matter for CED too. Fix disagreement in the responsible
library, rather than changing stored data to accommodate a reader defect.

The [shared-corpus and concordance procedures](BACKEND-RUNBOOK.md#comparing-the-two-model-libraries)
cover generated matrices, JSON/YAML parity, editor-written instances, fixture generation and
revision locks. `cedarcli check concordance` checks the recorded Java source identity. Fixture
refresh is an explicit operation; do not silently regenerate expectations to hide disagreement.
For a disputed artifact, use the [canonical Java validation check](FRONTEND-RUNBOOK.md#cee-checking-output-against-the-cedar-model).

CED also runs `npm run test:conformance` inside its ordinary gate. It feeds authored artifacts
and negative controls to the real Java validator/reader and TypeScript validators/readers, and
checks schema digests. Its [Java oracle](../../cedar-model-typescript-library/tools/conformance/java-oracle.mjs)
requires Java 17 and Maven dependency resolution; it needs no running CEDAR service. This checks
actual authoring outputs in addition to the shared model corpus.

Validation changes must pass both the corpus gate and
`ops/artifacts/cedar_snapshot_read_audit.py --fail-on-disagreement` against a production snapshot.
The [snapshot read audit](BACKEND-RUNBOOK.md#reading-every-artifact-with-both-libraries) checks
reader acceptance, schema/instance verdicts, and both libraries' full/compact YAML round trips.
It contacts no deployment. Read the shared compressed [snapshot](BACKEND-RUNBOOK.md#keeping-a-snapshot-of-production)
offline instead of fetching a private test cache anew.
The production-snapshot pass is an explicit local acceptance step; ordinary hosted model CI does
not fetch that private population. Record the snapshot and the Java/TypeScript build identities.

Other evidence answers different questions: [stored-artifact validation](BACKEND-RUNBOOK.md#validating-every-stored-artifact-with-the-library),
[served schema conversion](BACKEND-RUNBOOK.md#comparing-both-schema-libraries-over-the-full-stored-corpus),
[instance YAML write viability](BACKEND-RUNBOOK.md#round-tripping-every-instance-through-yaml),
[RDF export comparison](BACKEND-RUNBOOK.md#comparing-titanium-and-cee-rdf-export), and
[offline compatibility replay](BACKEND-RUNBOOK.md#offline-compatibility-replay).
These audits have explicit input/toolchain requirements and distinguish invalid stored data from
library failures. Their findings do not authorize a production repair.

## Runtime Acceptance

Changes to inter-service HTTP, validation or startup wiring require a rebuild, redeploy and smoke
run. `cedarcli native status` must show healthy managed applications with `current` binaries after
redeployment; `cedarcli native health` provides the failing exit status for unhealthy applications.
Binary status alone is insufficient: the built jars and frontend packages must represent the
sources being accepted. The smoke preflight checks additional source and runtime provenance.

`cedarcli test e2e` runs four required tiers:

| Tier | Scope and inventory |
| --- | --- |
| `rest` | Real service contracts; [required REST checks](e2e/rest/expected-checks.json). Includes REST MCP's packaged-stdio/live-stack path. |
| `browser` | The combined/legacy application's real Keycloak and artifact workflow. |
| `split` | Modern Workspace, Designer and related user journeys; [scenario inventory](e2e/journey-scenarios.json). |
| `search` | Shared-corpus REST and browser search acceptance; [search procedure](BACKEND-RUNBOOK.md#search-corpus-tests). |

The implementation's [tier registry](../../cedar-cli/org/metadatacenter/smoke_gate.py) is authoritative.
`cedarcli build frontends` already deploys and runs the full smoke gate. A later standalone E2E run
reuses that runtime only while its source fingerprints, dependency selection and served bytes
still match. It does not rebuild the dependency graph. See [the reactor](FRONTEND-RUNBOOK.md#the-reactor)
and [smoke setup](BACKEND-RUNBOOK.md#end-to-end-smoke-test-opse2e).

Direct `ops/e2e` commands select a diagnostic scope. `npm run smoke` is the legacy browser tier,
not the complete gate. Focused journey commands, shuffled ordering and independent reruns are
documented under [journey contracts](BACKEND-RUNBOOK.md#journey-contracts-diagnostics-and-reliability).
Missing, duplicated, unexpected or reordered required scenarios fail even if executed assertions
pass. Keep fixture ownership, cleanup, source checks, locks and timeout handling intact.

The search command defaults to offline work: `--plan` lists the matrix, `--check` tests the harness
and `--validate` validates fixtures with an existing Java artifact. Live acceptance requires
`--live`. A fixture-validation pass does not establish live search correctness.
`--live` alone defaults to the REST selection; use `--tier all` to include browser scenarios.
`cedarcli test search --live --tier all --maintenance` additionally stops/restores the local native
worker and exercises recovery/index rebuilding. It is outside ordinary E2E, requires an appropriate
idle local stack, and retains its own ledger/cleanup evidence. Check the search report's declared
gaps rather than interpreting the ordinary matrix as all possible search behavior.

Release smoke excludes live BioPortal catalog/pagination/term-selection dependencies; offline
terminology contracts remain required. The explicit `npm run smoke:rest:live-catalogs` check
validates live catalog response schemas outside that gate; see [REST response contracts](BACKEND-RUNBOOK.md#rest-response-contracts).
Docker acceptance uses the same tiers against the train's
verified image digests; see [Docker gates](DOCKER-RUNBOOK.md#rest-acceptance-gate) and
[train execution](BUILD-RUNBOOK.md#create-a-train). Both page acceptance and complete Docker smoke
are required by the hosted train; see [CI and release evidence](#ci-trains-and-release-evidence).

### Reusable value constraints

Definition writes, binding writes and composition are enabled by default, so the standard REST
suites exercise the value-constraint lifecycle on every run. Each can be turned off in an emergency
through its deployment switch, `CEDAR_VALUE_CONSTRAINTS_DEFINITION_WRITES`,
`CEDAR_VALUE_CONSTRAINTS_BINDING_WRITES` or `CEDAR_VALUE_CONSTRAINTS_COMPOSITION`. A write that a
disabled switch covers is refused with 403 and the reason `definitionWritesDisabled`,
`bindingWritesDisabled` or `compositionDisabled`, and the standard suites fail. Run the standard
gate with every switch on.
Existing local stores need the [index and permission upgrade](PROD-DEPLOY-RUNBOOK.md#first-deployment-with-standalone-value-constraints)
before these checks can pass. For an existing catalog, verify the
[reference backfill](PROD-DEPLOY-RUNBOOK.md#backfill-value-constraint-references) before
timing `/references`. A 403 with `permissionMissing` means authorization stopped the
request before any value-constraint check. Run `cedarat userProfile-upgradeValueConstraintPermissions`
to count pending accounts.

Run the additional checks below on a local candidate. Use an isolated catalog and index, local
Keycloak and current Workspace, Designer and metadata editor builds. Source the native development
profile before running npm directly. Run the commands separately from `cedar-development/ops/e2e`
and keep `CEDAR_VALUE_CONSTRAINT_JOURNEY` scoped to each command.

```bash
npm run test:journey-harness
npm run test:rest-harness
npm run test:search-harness
npm run test:rest-perf
CEDAR_VALUE_CONSTRAINT_JOURNEY=1 npm run smoke:rest:value-constraints
npm run smoke:search
CEDAR_VALUE_CONSTRAINT_JOURNEY=1 npm run smoke:value-constraints
npm run smoke:journey -- value-constraint value-constraint@firefox value-constraint@webkit
CEDAR_VALUE_CONSTRAINT_JOURNEY=1 npm run smoke:journey -- duration
npm run perf:rest:value-constraints -- --duration=60s --vus=2
npm run perf:rest:value-constraints:contention -- --rounds=3 --contention-writers=4
```

The [REST inventory](e2e/rest/value-constraint-checks.json) covers creation, validation,
conditional writes, publication, exact-version reads, successor drafts, binding, sharing,
revocation and deletion. The standard REST suites run the same cases. Standalone validation must
refuse a definition whose reference does not resolve, with the status a create of that definition
returns. A passing validation then means the definition can be stored. An exact read through
`?exact_version=` must return the published revision at that version and answer 304 to its own
`If-None-Match`. A draft, another version, and a blank, malformed or repeated selector must each
return 404. A field bound to a draft or to a version nobody published must be refused.

A successor draft created through `POST /command/create-draft-artifact` with a caller-supplied
`draftId` must take that identity. The version history, `GET /value-constraints/{id}/versions`,
must then list the successor before its source. A repeat of the request must be refused with 409
and `nodeAlreadyPresent` and must write nothing. An anonymous expansion of a closed definition must
answer 401 whatever its parameters, both through the resource server's `/open` route, which also
sends `Cache-Control: no-store`, and through OpenView. The artifact checks in the standard suites
also require a 304 for a conditional read of each template, element, field and instance. The
[search cases](e2e/rest/search/value-constraints.mjs) check result identities, the datatype a
definition's result carries, type filters and visibility before and after permission and deletion
changes. All 46 checks are required in the ordinary REST and full search tiers, including the
denied known-ID response and immediate revocation. The journey-only selection excludes them.

The [registered journey](e2e/value-constraint-journey.mjs) checks Workspace, edits the bound field
and template in Designer, then enters an invalid and a valid answer in the metadata editor. It
saves and reopens the record and checks the stored reference, effective rules and untouched data.
In Workspace it also creates a successor draft of a second published definition from the action
menu. The successor must take the identity Workspace sent as `draftId`, appear in the folder, and
follow its source in the version history. The field journey starts unbound, selects the published
revision, reloads the stored binding, switches to a successor with different rules and detaches.
Each step checks the effective rules and reverse uses. OpenView must download both formats and
keep the entire Download focus outline visible after Escape at 375 and 1500 pixels. The UI
review catalog records draft, invalid, published and expansion states, picker and binding
dialogs, reverse usage and the keyboard menu at the paired widths.

Run the [connected test](../../cedar-test-artifacts/contracts/value-constraints/coverage/connected/README.md)
from the CEDAR workspace with
`python3 cedar-test-artifacts/contracts/value-constraints/coverage/connected/check.py "$CEDAR_HOME" --seed 20261220`.
Its isolated services check refusal after revocation and generate bounded publication, binding,
expansion and membership sequences. No generated writes target the shared stack.

The journey then composes coded definitions over the ISSVA release the local terminology store
serves. It publishes a base definition and a second definition that references the base at its
exact version, intersects two partly overlapping branches and excludes two terms. The expected
terms are derived from each branch's own expansion. The journey checks the expansion,
`validate-term`, the semantic diff in both directions, and the search and verification that a
bound controlled-term field drives. Deleting the referenced base must return 409. A private
definition is then referenced from one shared with everybody and opened in OpenView. The second
test user and an anonymous OpenView reader must both be able to evaluate the shared definition,
and neither may read, expand or verify against the private one directly. Designer's standalone
value-constraint editor must show the composition and preview exactly its expansion without a
page or console error. The journey finally deletes these fixtures in reverse dependency order. A
local store that does not serve ISSVA fails the journey with a message that says so.

The value-constraint journey needs no switch. The split browser tier runs it on every run, and the
whole-stack gate requires its scenarios in the [scenario inventory](e2e/journey-scenarios.json).
In the split browser run, `CEDAR_VALUE_CONSTRAINT_JOURNEY` adds the Duration and Boolean journeys,
whose [opt-in scenarios](e2e/journey-scenarios-opt-in.json) are verified separately.

The [Duration journey](e2e/duration-journey.mjs) creates a field in Designer, binds it through
the API and reopens it in Designer. Check that the field's unit settings are editable before
binding and locked afterward. The journey saves and reopens compound, repeated and signed
answers in the metadata editor and reads them back as JSON and YAML. It also checks that an
unrelated edit preserves an answer the permitted units cannot express exactly. To save screenshots
of the synthetic examples, set `CEDAR_UI_SCREENSHOTS` to a private directory for that command.

The [Boolean journey](e2e/boolean-journey.mjs) uses the same disposable local setup. Keep
`cedar-test-artifacts/contracts/boolean` and the TypeScript model checkout with its installed
`yaml` dependency beside this repository. From `ops/e2e`, run the offline contract check first.
The guarded REST command above includes [Boolean writes](e2e/rest/boolean.mjs), validation,
permission changes, rollback checks and nested repeats. Run the browsers sequentially.

```bash
node --test --test-concurrency=2 boolean-contract.test.mjs rest/boolean.test.mjs rest-perf/test/boolean-model.test.mjs
CEDAR_VALUE_CONSTRAINT_JOURNEY=1 npm run smoke:journey -- boolean boolean@firefox boolean@webkit
```

Designer creates the field and edits its defaults. The API publishes the definition, binds the
field, publishes the template and seeds the nested example. Workspace opens the three saved
specimens. Check the editor's No, Yes and blank states against the PUT body, JSON and both YAML
downloads. Check that exact search for the published template revision and `/Frozen` returns
one specimen each for Yes, No and unanswered, and two for answered. Text containing `false`
in a different field must leave those results unchanged.
For separate screenshots, run one engine at a time with its own `CEDAR_UI_SCREENSHOTS` directory.

Run `npm run perf:rest:boolean -- --duration=60s --vus=2` separately on an idle candidate with
the k6 prerequisites below. Each user creates and deletes a bound field and updates the middle
of three answers cyclically through false, blank and true. The other two stay false, so exact
No search must return the specimen once on every cycle. Compare errors, throughput, median
and p95 per route with matching users, duration, hardware and initial index state. Verify cleanup
before ordinary smoke.

The [browser journey](e2e/value-constraint-smoke.mjs) creates a private folder, publishes a
string definition and saves a field with an exact reference through the local API. Playwright
checks the Workspace list, accessible type, shared icon, information panel and action menus, then
creates a successor draft of a second published definition from the action menu.
The REST checks cover a second user before, during and after a viewer grant, JSON and YAML reads,
and the conflict when deleting a definition in use. The journey removes its own resources in
dependency order and checks that they are gone. It refuses non-loopback destinations.

The [k6 profile](e2e/rest-perf/cedar-rest.k6.js) needs k6 on PATH, the local Keycloak
administrator settings and `CEDAR_PERF_USER_PASSWORD`. By default it provisions two persistent
performance identities. For a separate pool on a restored catalog, use a distinct test domain
and inventory file, for example `--domain=rehearsal.test --users-file=reports/rest-perf/rehearsal.json`.
Keep the same domain and file on repeated runs. The runner resets the performance users' passwords.

Setup publishes one definition and binds one field. Timed requests read the two artifacts as
their owner and as an unrelated reader. Check the stored reference, version and effective rules,
the denied responses, and each route's latency. Setup and cleanup writes are outside the timed
read workload. Recheck latency on an idle machine before using it for capacity planning.
The contention profile sends a batch of PUTs with one revision to a fresh draft in each round.
Require one successful update, a precondition failure for each stale writer and a readback of
the winning revision. Inspect the k6 thresholds and cleanup report before accepting a run.

These checks supplement the value-constraint cases the normal smoke run already includes.

For a generated case failure, copy the reported base seed into `CEDAR_VC_FUZZ_SEED` and
run `npx --no-install jest ValueConstraintGenerated.spec.ts --runInBand` from the TypeScript
model library. The suite derives a different input for each case from that seed and its group.
The MongoDB tests in `ValueConstraintConcurrencyTest` run as part of the template operations
library suite and include a reproducible sequence of competing edits and deletions.

For mutation testing, select `ValueConstraintResolver.ts` and `ValueConstraintReference.ts`
in the TypeScript library. Target `StrictValueConstraintFreezer`, `MapValueConstraintResolver`,
`ValueConstraintBindings` and `SourceExclusions` in the artifact library. In the resource
server application module, select `SchemaBindingWrite`, `ValueConstraintLifecycle`,
`ValueConstraintCommandSource` and `ValueConstraintPublicationRecovery`.
Record surviving changes and uncovered lines separately. See [Mutation testing](#mutation-testing).

When rehearsing a restore, record the populations for archive preflight, restore, and search
rebuild separately. Confirm that the resource service handling the reindex request is connected
to the restored stores. A database port override on the admin client alone cannot redirect the
running service. Wait for the queued job's terminal status. Legacy caDSR references require the
historical ontology in both indexing processes, as described in the
[backend runbook](BACKEND-RUNBOOK.md#a-rebuild-that-answers-409-and-taking-the-index-back).
An index built from a subset can verify the new bindings but cannot establish legacy coverage.

## Screens, Accessibility and Independent Review

Pixel regressions compare against an approved rendering. Run them in their prescribed container,
inspect changed PNGs, and accept only intended differences. `ops/testing/review-visual-baselines.mjs`
helps classify/crop changes; it cannot approve a design. See [visual execution](FRONTEND-RUNBOOK.md#cee-running-the-visual-baseline)
and [baseline inspection](FRONTEND-RUNBOOK.md#pixel-baseline-checks).

Accessibility evidence combines axe, semantic/keyboard/focus/announcement tests, layout resilience,
and manual assessment. A passing axe scan is not full conformance, and a reduced viewport is not
native zoom or screen-reader evidence. Follow the [conformance report and protocols](FRONTEND-RUNBOOK.md#accessibility-conformance).

Independent UI review has a separate evidence lifecycle:

1. Build and deploy the current sources, then [capture](FRONTEND-RUNBOOK.md#capturing) the affected
   application states with `cedarcli test ui-review --app <application> --output <new-directory>`.
   `cedarcli test ui-review-inventory` and `cedarcli test ui-review-coverage --capture <directory>`
   expose known-state and rendered-component coverage. A complete
   packet means its recorded catalog was captured, not every possible UI.
2. Give the packet to a fresh reviewer without the implementation narrative. The reviewer inspects
   actual evidence and distinguishes defects, design proposals and uncertainty. The optional
   [coordinator](FRONTEND-RUNBOOK.md#coordinated-review) reviews an existing application capture.
3. [Seal the application review, then calibrate](FRONTEND-RUNBOOK.md#sealing-and-calibration) without
   exposing the calibration answers. Validate the review against the immutable evidence.
4. Use the [review board](FRONTEND-RUNBOOK.md#triaging-retained-reviews) to triage findings and record
   answers. A correction requires a new build and fresh evidence; retain the old report.

The [review result contract](FRONTEND-RUNBOOK.md#reviewing) distinguishes `REVIEWED`, `FINDINGS`,
`DESIGN_REVIEW` and `INCOMPLETE`. A successful capture is not a passed review. Automatic post-build
capture prepares evidence and its failure is reported without failing the frontend build;
independent review remains separate. Diagnostic captures of older deployed bytes cannot accept
current source. Inspect ordinary fresh/unchanged/editing screens as well as failure states.
Review findings and regenerated baselines do not authorize an unrequested redesign.

`ui-review` defaults to Designer and Chromium/mouse. `--app all` means the catalog's Designer,
Field Designer, Workspace, Metadata Editor and OpenView collectors; it does not include Monitoring
or Bridging, whose affected screens need separate inspection. `--profile webkit-touch` creates a
separate touch packet. Use `--plan` and the [catalog](e2e/ui-review/catalog.mjs) to verify application,
profile and state coverage before capture.

## Generated Histories and Fuzzing

Bounded, repeatable histories already run in ordinary gates for CED, CEE, Workspace, the term
picker, the TypeScript model and the Java validation library (`CedarValidatorPropertyTest`). They explore edit/serialization sequences, nested occurrences,
host assignments, delayed terminology replies, save acknowledgements, validation invariants and ownership/isolation.
Independent reference models and explicit invariants check the result.

For a larger investigation, follow [seeded history commands](FRONTEND-RUNBOOK.md#seeded-history-tests).
`CEDAR_FUZZ_RUNS` increases exploration and `CEDAR_FUZZ_SEED` replays a seed. Failures report a
reduced command sequence; preserve that seed and turn the useful small case into a regression.
Shrinking is a debugging aid, not a proof of a globally minimal reproduction. Preview-answer carry
tests retain their own `CARRY_FUZZ_RUNS`/`CARRY_FUZZ_RUN` controls.

Generated histories use controlled time and simulated responses. Live concurrency, browser
rendering and service behavior still need their integration/journey checks.

Two standalone fuzzing harnesses extend coverage beyond fixed corpora without adding permanent
dependencies to product builds: [cedar_openapi_fuzz.py](testing/cedar_openapi_fuzz.py) drives
Schemathesis OpenAPI contract fuzzing against local service specs/endpoints, and
[cedar_java_fuzz.py](testing/cedar_java_fuzz.py) runs coverage-guided Jazzer fuzzing against the
Java YAML/JSON readers and validators in a disposable scratch harness. The corpus includes a
standalone definition and a deliberately invalid datatype. A leading byte selects the target
before the rest of each document is decoded as UTF-8. Turn any reproducible crash
or contract failure into a deterministic unit or integration regression.

The artifact server answers its business routes only to an internal caller, which proves itself
with the installation's artifact service key. Without that key the OpenAPI pass gets 401 from
nearly every artifact route and tests none of their logic. Pass
`--artifact-service-key-file $CEDAR_HOME/.cedar/secrets/artifact-service.sh`, the file
`cedarcli env artifact-key init` writes. The harness sends the key to the artifact server alone and
redacts it from the plan it records, and Schemathesis masks it in its own output. The nightly
whole-stack smoke passes it, and reaches the artifact server at its container address, since the
Docker stack publishes no host port for that server's REST API.

CI fuzzes with the Schemathesis in the acceptance harness image, which installs it from
[schemathesis-requirements.txt](build/schemathesis-requirements.txt). That file pins Schemathesis
and every package it imports, Hypothesis among them, with hashes, so the fuzzer CI runs changes
only when the file does. To adopt another release, run the command in the file's header with
the new version. The harness image's tag hashes the file, so the change builds a new image.

## Coverage and Assertion Strength

Java's JaCoCo reports distinguish a module's own tests, its repository's tests and any test in the
reactor. Module line/branch floors and the full-build recorded coverage gate measure different
things; use [coverage rules and reports](BACKEND-RUNBOOK.md#code-coverage) when interpreting or
changing them. Frontend gates apply their own targeted floors, including CEE's
[domain and coordinator coverage](FRONTEND-RUNBOOK.md#cee-coverage).

Coverage says which code ran. Assertions say what behavior was checked. Preserve non-vacuous
inventories: `PermissionMatrix` refuses an empty matrix and `RouteSurface` refuses an empty route
set. Do not weaken floors, skip cases or refresh visual/concordance expectations merely to make a
run pass. A deliberate coverage change needs its reason and the actual revised scope recorded.

## Mutation Testing

Mutation testing deliberately changes code and asks whether tests detect it. A failing test kills
the mutant; a survivor identifies a candidate assertion gap. Some survivors change nothing a
caller can observe, so inspect them before deciding a test is missing. Compare before/after
reports when strengthening a module's tests.

Java uses [PIT](BACKEND-RUNBOOK.md#mutation-testing); TypeScript uses
[Stryker](FRONTEND-RUNBOOK.md#mutation-testing). Both are deliberate investigations, outside normal
build, CI and release gates. `cedarcli test mutate` runs diff-scoped PIT or Stryker against a
scratch copy of a repository (supports `--plan`, `--target` and `--since`), leaving the checkout's
dependencies and POMs unchanged. Follow the language-specific procedures for runner versions,
targets, coverage selection and reports; do not introduce permanent dependencies to perform a run.

PIT's child JVMs need the documented integration-suite properties and store lifecycle handling.
Inspect leftover embedded stores with `cedarcli test status`; `cedarcli test cleanup` removes
test-owned orphaned Mongo processes. Never replace this with a broad process kill.
The cleanup command's `--all` option also stops processes owned by running tests, including another
session's; leave it off for routine orphan cleanup.

## Performance Investigations

| Workload | Entry point and interpretation |
| --- | --- |
| REST load/concurrency | [k6 profiles](BACKEND-RUNBOOK.md#rest-performance-testing) exercise bounded read/write/churn/contention workloads, with correctness and profile-specific latency/error guardrails. Separate from REST smoke. |
| Production-scale graph/index | [Large store](BACKEND-RUNBOOK.md#the-large-store) replays a private production snapshot locally to expose data-size costs. Follow its isolated-volume and switch-back procedure; record engine versions as well as data identity. |
| Full-stack frontend | `cedarcli test frontend-performance`; [reporting-only suite](FRONTEND-RUNBOOK.md#reporting-only-performance-suite). Timings are advisory; broken loading, behavior or cleanup makes a report incomplete/failing. |
| Before/after standalone bundles | `cedarcli test frontend-performance-paired`; [paired measurements](FRONTEND-RUNBOOK.md#paired-standalone-performance-checks) freeze/hash production inputs and alternate baseline/candidate runs without a backend. |
| Terminology lookup | [Lookup benchmark](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) measures paths against the served index; [differential checks](BACKEND-RUNBOOK.md#terminology-differential-testing-corpus) separately compare answers to recorded goldens. |

Run benchmarks on an otherwise idle stack, with a recorded source/artifact, dataset, browser,
machine and workload. A smoke run or concurrent build changes the measurement. Keep failed attempts
visible and out of successful timing medians. Historical timings are measurements, not guarantees.

The same measurement machinery also runs in hosted CI: paired component/host comparisons,
fixed-reference calibration, and the scheduled full-stack report/readiness review. The build
train uses one normal-profile full-stack pass as blocking **page/loading acceptance**, with timing
values still advisory. See [hosted measurements](FRONTEND-RUNBOOK.md#hosted-full-stack-measurements)
and [train acceptance](BUILD-RUNBOOK.md#create-a-train); a successful timing report and a complete
deployment acceptance record have different requirements.

## Testing the Tooling

`cedar-development` tests the REST/search/journey runners, fixture ownership, UI capture and review,
performance harnesses, repairs, build/train/release controllers, and policy enforcement. Its
[Release tooling CI workflow](../.github/workflows/release-tooling-ci.yml) is the executable inventory.
The [E2E package scripts](e2e/package.json) expose focused Node/browser harness suites; Python
suites use `ops/testing/run_unittest.py` for retained individual results. Some harness cases need browser
binaries or Java artifacts, even when they need no live stack.

`cedar-cli` has its own [pytest and platform checks](../../cedar-cli/.github/workflows/ci.yml).
Use `cedarcli ci coverage` to discover what local CI implements and whether its registry has drifted;
`cedarcli ci run cedar-development` or `cedarcli ci run cedar-cli` verifies the selected committed
source through its own workflows. These commands do not test uncommitted edits. For an edit under
development, run the affected working-tree suite before claiming its fix.

The three Java MCP servers use `./mvnw verify` for unit and packaged-stdio JSON-RPC integration
tests. The Python BioPortal MCP instead runs `uv run --frozen pytest` against recorded answers.
The CEE MCP browser gate additionally tests the served production session in three engines. Its
client application's own UI and live providers need separate evidence. Follow
[MCP verification](MCP-RUNBOOK.md#test), including stale-jar checks.

### Scheduled and Operational Verification

These workflows supplement per-change suites. Use their selected source/train and recorded result;
a scheduled check of an existing artifact does not verify uncommitted work.

| Workflow | What it verifies |
| --- | --- |
| [Nightly source CI](../.github/workflows/nightly-source-ci.yml) | Runs `cedarcli check ci` at the captured development heads; checks existing CI evidence rather than rerunning every suite. |
| [Snapshot freshness](../.github/workflows/snapshot-freshness.yml) | Compares published Java snapshots with source heads; catches delivery lag independently of green tests. |
| [Publication preflight](../.github/workflows/publication-preflight-canary.yml) | Read-only Nexus/Maven/npm/Docker access and repository-shape checks. |
| [Angular build isolation](../.github/workflows/angular-build-isolation-canary.yml) | Keeps a real development server/cache live while compiling an isolated copy, on Linux and macOS. |
| [Whole-stack smoke](../.github/workflows/whole-stack-smoke.yml) | Repeats the four tiers plus a bounded read-only Schemathesis OpenAPI fuzzing pass (`not_a_server_error`) against the current completed Docker train; a failure fails this standalone workflow. |
| [Maven dependency audit](../../cedar-parent/.github/workflows/dependency-audit.yml) | Scheduled and POM-change OSV scan of managed dependencies, separate from Maven verification. |
| [Java CodeQL](../../cedar-project/.github/workflows/codeql.yml) | Weekly compiled `security-extended` CodeQL analysis across the Java reactor; non-Java repositories use GitHub CodeQL Default Setup (`extended`). |
| [Java Error Prone](../../cedar-project/.github/workflows/error-prone.yml) | Daily full-reactor `-Perror-prone` compile across all 22 Java repositories (20 blocking bug classes) plus `-Pnullaway` compile-time null-safety on `cedar-model-library`, `cedar-core-library`, `cedar-config-library`, `cedar-model-validation-library`, `cedar-artifact-library`, `cedar-microservice-libraries`, all eleven microservices and the Keycloak event listener. A push to a sibling repository does not run it, so `cedarcli check ci` requires a run that started after every sibling head was pushed; see [Create a Train](BUILD-RUNBOOK.md#create-a-train). The three Java MCP servers run the same check in their own CI. |
| [Java Parser Fuzzing](../.github/workflows/java-fuzz-jazzer.yml) | Weekly bounded Jazzer coverage-guided fuzzing of `YamlArtifactReader`, `JsonArtifactReader` and `CedarValidator`, seeded from `cedar-test-artifacts`. |
| [CEDAR Semgrep SAST](../.github/workflows/sast-semgrep.yml) | Weekly custom CEDAR Java and frontend security ruleset scan across repositories; rule fixtures are checked by `ops/checks/test_semgrep_rules.py`. |
| [Secret scanning](../.github/workflows/secret-scan.yml) | Weekly `gitleaks` estate scan with CEDAR allowlists (`ops/checks/gitleaks.toml`), complementing GitHub native Secret Scanning and Push Protection on public repositories. |
| [Docker image CVE scan](../../cedar-docker-build/.github/workflows/trivy-scan.yml) | Weekly and Dockerfile-change Trivy misconfiguration and base-image vulnerability scan. |
| [Performance calibration](../.github/workflows/frontend-performance-calibration.yml), [full-stack measurement](../.github/workflows/frontend-performance-full-stack.yml), [readiness review](../.github/workflows/frontend-performance-review.yml) | Fixed-reference controls, deployed measurements and evidence-readiness checks; timing results remain reporting-only. |

The [realm-seed check](../.github/workflows/realm-seed-hardening.yml) runs on relevant pushes/PRs;
release-tooling CI also has a separate conversion-audit job that builds Java/TypeScript inputs and
exercises the YAML audit end to end. These checks can require tools or live local processes even
though ordinary harness units need no shared stack. The workflows own their schedules, path filters
and platform matrices.

## Evidence and History

Every result has a subject: source, artifact, runtime, selected inventory, environment and attempt.
Retain these alongside the verdict. A green label without its subject cannot establish that the
current change passed. Report failed, skipped, reused, incomplete and unrun work explicitly.

### Where Evidence Lives

| Evidence | Location or procedure |
| --- | --- |
| Frontend graph and runtime selection | `.reactor/builds/<SHA256>.json` and `.reactor/runtime.json`; [record fields](FRONTEND-RUNBOOK.md#reading-reactor-evidence). |
| Whole-stack acceptance | `ops/e2e/reports/smoke-gate/`, including tier reports and source/runtime identities. |
| Journey attempts and failures | `ops/e2e/reports/journey-history/` and retained `reports/evidence-*` diagnostics; [traces, retries and reliability](BACKEND-RUNBOOK.md#journey-contracts-diagnostics-and-reliability). |
| Java coverage | Module `target/site/jacoco/` and `jacoco-it/`, plus `$CEDAR_HOME/.cedar/coverage/`; [coverage procedure](BACKEND-RUNBOOK.md#code-coverage). |
| Local CI | `~/.cedar/local-ci/evidence/<repository>/<commit>.json`, with job logs/artifacts; [local CI](BACKEND-RUNBOOK.md#local-ci). |
| Individual test observations | `$CEDAR_HOME/.cedar/reports/test-monitor/`; runner `test-reports/` files are collected before isolated workspaces disappear. |
| UI captures and reviews | `$CEDAR_HOME/.cedar/reports/ui-review/` and `ui-review-coordinator/`, or the explicit output path; [review evidence](FRONTEND-RUNBOOK.md#evidence). |
| Consumer-demo gates | `$CEDAR_HOME/.cedar/cee-demos/runs/`, with command logs, stages, browser results and failure traces. |
| Audits and performance | The chosen output directories; preserve their input identities, reports and limitations. |

Reactor paths above are relative to `$CEDAR_HOME`; `ops/` paths use `cedar-development`.
Diagnostic browser traces can hold artifact content and credentials; keep them local and out of
Git. Use the supported sanitized history exchange instead of uploading raw failure directories.

### Review Board and Nexus Sharing

`cedarcli test ui-review-board` opens the local review/Tests board. Tests exposes suite runs,
individual configurations, attempts, failures, source identities and retained diagnostics. Known
tests are configurations observed in retained history, not a current source inventory. A latest
recorded pass does not prove today's checkout; a targeted run does not erase other tests.

| Exchange | Commands | What moves and what it means |
| --- | --- | --- |
| Test history | `cedarcli test history` for local status; `--sync` exchanges with Nexus. | Authenticated immutable `v1/<machine>/<checksum>.json.gz` bundles carry observations, source/machine identities and redacted diagnostics. Raw HTTP reports, artifacts, workspaces and screenshots stay local. |
| Review metadata | `cedarcli test review-history`; `--enable --sync` opts this machine in. | Separate immutable `review-v1/` revisions exchange decisions and answers. Captures, screenshots, inspection notes and raw reports stay local. |

Both use the private `cedar-test-history` repository. Each machine keeps its own identity and
credentials; never copy `machine.json` to another computer. Builds, local CI and the supported test
commands trigger background test-history exchange. The board exchanges on startup and periodically;
offline synchronization failures do not change test verdicts. Pending uploads remain queued.
Nexus's 30-day test-history cleanup applies to `v1/`, leaving review revisions alone; machines keep
their retained local/downloaded observations. See [test history operation](FRONTEND-RUNBOOK.md#triaging-retained-reviews)
for reporters, retention and caches, and [review metadata sharing](FRONTEND-RUNBOOK.md#sharing-review-decisions-and-answers-across-machines)
for conflicts and resolution.

Shared metadata resolves against locally verified capture identities. Receiving another machine's
decision does not mean its screenshots were inspected locally, and a provisional conflict value
is not approval. The board's derived SQLite cache can be rebuilt; retained reports are the evidence.

### CI, Trains and Release Evidence

`cedarcli check ci` evaluates CI at the heads a train would capture. Local CI runs a repository's
workflows at exact commits and records dependencies, toolchains, jobs and registry identity;
eligible records/statuses can satisfy the same gates as hosted CI. Inspect `cedarcli ci coverage`
before assuming a job is locally supported. See [local CI semantics](BACKEND-RUNBOOK.md#local-ci).
`cedarcli ci run <repo>` defaults to `origin/develop`, not the working tree or necessarily local
HEAD. Select another commit with `--revision <repo>=<commit>`. It posts a `cedar/local-ci` commit
status by default; `--no-status` retains the evidence locally without posting it. A local run does
not publish the workflow's Maven/npm artifacts, so passing CI and registry freshness remain separate.

Train dispatch and release planning require complete passing smoke evidence for the exact captured
heads and committed inventories, with clean sources during the qualifying run. Records do not
expire with time; a later commit, including documentation, needs a new qualifying run. This is a
release rule, not a clean-tree prerequisite for development frontend builds. Unhealthy/stale
services or a missing tier cannot be waived into acceptance.

The hosted train then boots its verified images from empty volumes and requires complete fresh-stack
page/component acceptance plus passing REST, browser, split and search smoke. A failed smoke command
stops completion. [docker_acceptance.py](build/docker_acceptance.py) independently judges the retained
report against the captured sources and verified image identities before writing either acceptance
record; missing, failed or mismatched evidence leaves the completion file unchanged. A successful
record has `wholeStackSmoke.status: passed` and `blocking: true`. The nightly Docker-smoke workflow
also fails when smoke fails. Neither run replaces dispatch/release's qualifying source-smoke gate.

Older completion records can still contain `blocking: false` or `advisory-failed`; their historical
completion does not prove Docker smoke passed. Read the actual acceptance record and test-source
identity, especially when diagnosing an older train with a corrected harness.

Use the [build runbook](BUILD-RUNBOOK.md#create-a-train), [platform release procedure](RELEASE-RUNBOOK.md)
and [npm release procedure](NPMJS-RELEASE-RUNBOOK.md) for their additional gates. A build train's
Java assembly deliberately skips tests because CI evidence is checked separately; frontend/package
gates and fresh-stack acceptance execute separately. Do not call assembly a test run.

### Failure Investigation

Start with the failed assertion and its source/runtime identity. Separate product behavior,
fixture/harness failure, environment/setup, missing coverage and cleanup failure before choosing
the next check. Preserve the original record and any partial evidence.

Journey reruns are explicit and can link to the failed attempt with `--retry-of`; a changed source
or runtime is a new observation. A passing retry never rewrites the first failure. Shuffled-order
journeys, the [Java class-order reproducer](BACKEND-RUNBOOK.md#reproducing-a-flake-that-depends-on-class-order)
and [browser timing diagnosis](FRONTEND-RUNBOOK.md#investigating-intermittent-browser-timing-failures)
help isolate failures. Mixed-source history or failure-only archives cannot establish an unbiased
flake rate. Fix the cause rather than enabling retries or weakening inventories to hide it.

## Extending the Framework and Maintaining These Guides

Add a regression at the lowest layer that can express the user-visible contract, plus the
integration/journey evidence its boundary needs. Assert persisted results, refusal/no-write
behavior and ownership where relevant. For UI changes include the ordinary fresh and unchanged
states as well as recovery. Use independent expectations instead of reproducing the implementation
inside the test. Keep generated failures as small explicit regressions.

Register new REST checks, journeys and scenarios in their committed inventories; update capture
catalogs for new UI states and the applicable engine selections. Preserve fixture isolation,
cleanup, non-vacuous coverage and structured per-test reporting. Verify a reporter change on both
success and failure, and keep vendored reporters aligned with their canonical ops sources.

This runbook owns the cross-system map, check-selection rules and evidence interpretation. Area
runbooks own component setup, detailed commands, troubleshooting and measurements; link to them
instead of copying their procedures here. `AGENTS.md` retains the mandatory collaboration and
completion contracts and routes arriving agents here. When adding/changing a gate, entry point,
reporter or evidence contract, update this map and its owning procedure together. Keep current
inventories in code, dated measurements with their provenance, and unfinished work in the relevant
roadmap. No separate testing roadmap is needed merely because this guide exists.

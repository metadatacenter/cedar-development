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
| Java logic, persistence or authorization | Focused unit/embedded integration regressions; `cedarcli build java` is the complete Java build, with tests and coverage gates. | [Java environment](BACKEND-RUNBOOK.md#default-test-environment), [integration matrix](BACKEND-RUNBOOK.md#integration-coverage-matrix) |
| Inter-service HTTP, validation or startup wiring | Build current Java sources, redeploy affected services, verify health/current binaries, then `cedarcli test e2e` against the current frontend selection. | [Runtime acceptance](#runtime-acceptance), [native controller](BACKEND-RUNBOOK.md#the-controller-cedarcli-native) |
| Artifact reading, writing, serialization or validation | Exercise the shared corpus and Java/TypeScript concordance. Validation changes must also pass the production-snapshot audit with `--fail-on-disagreement`; redeploy and smoke affected runtime paths. | [Model agreement](#model-agreement-and-production-data) |
| Search queries, filters, pagination or permission visibility | Run the affected OpenSearch integration suites; use `cedarcli test search` for focused corpus work, then the complete E2E gate. | [OpenSearch setup](BACKEND-RUNBOOK.md#default-test-environment), [search corpus](BACKEND-RUNBOOK.md#search-corpus-tests) |
| Frontend behavior or shared component integration | Focused units/domain/coordinator/browser regressions, then `cedarcli test frontends` for source verification or `cedarcli build frontends` for the full build, deployment and smoke request. | [Frontend verification](#frontend-verification), [reactor contract](FRONTEND-RUNBOOK.md#the-reactor) |
| Layout, styling, interaction or shared design tokens | Run affected functional, layout, accessibility and pixel checks. Build/deploy, capture affected applications and independently review them. Use `--app all` for shared components/tokens; include touch captures for phone/tablet layout changes. | [Screens and review](#screens-accessibility-and-independent-review), [token verification](FRONTEND-RUNBOOK.md#local-verification-of-unpublished-token-changes) |
| Keyboard, focus, announcements or accessibility semantics | Run browser accessibility/keyboard/layout cases and assess the affected criteria. Changes requiring assistive-technology evidence also need the manual protocol. | [Accessibility assessment](FRONTEND-RUNBOOK.md#accessibility-conformance), [screen-reader protocol](FRONTEND-RUNBOOK.md#ced-screen-reader-protocol) |
| Embedding API, package exports, bundle or consumer dependencies | Verify the real distributable and sibling integration. CEE embedding changes trigger the framework-consumer gate; `cedarcli test cee-demos` forces Angular, React and Ember. Test the final staged CEE release candidate with `--cee-package`. | [Consumer demos](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates), [npm release gates](NPMJS-RELEASE-RUNBOOK.md#the-route) |
| Dependency or toolchain update | Run affected consumer gates and the configured dependency audits; check the toolchain and CI environment policies. Advisory results and functional test results answer different questions. | [Dependency checks](BACKEND-RUNBOOK.md#the-dependency-graph-and-dependabot), [CEE shipped-package audit](FRONTEND-RUNBOOK.md#cee-auditing-what-ships), [picker audit](VERSIONING-RUNBOOK.md#building-and-testing-the-picker) |
| Timing, races, state transitions or uncertain saves | Add deterministic order/ownership regressions; exercise the affected seeded histories and browser journeys. Extend generated runs or shuffle journey order when investigating combinations. | [Generated histories](#generated-histories-and-fuzzing), [journey reliability](BACKEND-RUNBOOK.md#journey-contracts-diagnostics-and-reliability) |
| Tests pass but may assert too little | Inspect coverage and run a targeted PIT or Stryker investigation in a scratch copy. Retain useful survivors as behavioral regressions. Mutation runs are outside ordinary gates. | [Coverage](#coverage-and-assertion-strength), [mutation testing](#mutation-testing) |
| Latency, throughput, contention or data-size scaling | Use REST k6, large-store, frontend full-stack or paired-bundle measurements as appropriate. Keep builds and unrelated load idle; compare recorded sources and inputs. | [Performance investigations](#performance-investigations) |
| Terminology store/search behavior or picker changes | Run offline backend/stubbed picker gates; use recorded terminology differential checks for equivalence and the benchmark for cost. Live BioPortal availability is outside release smoke. | [Picker gate](VERSIONING-RUNBOOK.md#building-and-testing-the-picker), [terminology differential](BACKEND-RUNBOOK.md#terminology-differential-testing-corpus), [lookup cost](VERSIONING-RUNBOOK.md#what-a-lookup-costs) |
| MCP tool, packaging or CEE session behavior | Run server unit and packaged-stdio integration suites; CEE MCP also needs its production-browser gate. REST MCP is exercised against the live stack in REST smoke. | [MCP tests](MCP-RUNBOOK.md#test) |
| CLI, reactor, runner, reporter, audit or release controller | Run affected tooling/harness suites. For committed-source CI evidence, use `cedarcli ci run <repo>` and check registry coverage. A harness pass does not verify the product it will test. | [Testing the tooling](#testing-the-tooling), [local CI](BACKEND-RUNBOOK.md#local-ci) |
| Train, release or Docker acceptance | Require passing CI and complete smoke evidence for the captured sources; Docker smoke additionally checks verified image digests. Local working-tree passes do not substitute for release evidence. | [Release evidence](#ci-trains-and-release-evidence), [Docker acceptance](DOCKER-RUNBOOK.md#rest-acceptance-gate) |
| Investigate failures or inspect previous results | Read retained diagnostics, first attempts, source identities and scope; use `cedarcli test ui-review-board` for Tests and review triage. Synchronize history only when needed. | [Evidence and history](#evidence-and-history) |

## What Each Layer Proves

The framework uses several independent checks of correctness. Coverage of one layer cannot be
inferred from a pass at another. Counts come from current inventories and reports, not dated
measurements in a runbook.

| Layer | A pass establishes | Boundary |
| --- | --- | --- |
| Static contracts | Lint, types, import boundaries, generated-schema drift, packaging rules and configured size budgets hold. | No executed user behavior. |
| Dependency audits | The configured scanners checked the selected dependency graph for known advisories. | Audit scope and advisory availability limit the result; this is not proof of application security. |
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
| Pixel/layout/accessibility automation | The selected rendered states match approved baselines and satisfy measured geometry, semantics and accessibility rules. | A pixel match cannot approve a design; axe cannot settle every accessibility criterion. |
| Independent UI review | A reviewer assessed the captured screens/interactions with evidence, declared coverage and calibrated review handling. | Capture success alone is not a review; a reviewed packet is not release certification. |
| Mutation investigation | Tests detect selected deliberate code changes, exposing behavior with weak assertions. | A survivor may be equivalent; a score is not a verdict on correctness. |
| Performance | The recorded workload's latency, loading, error and contention behavior was measured under identified conditions. | Reporting-only timing measurements are not release budgets. |
| Harness/controller tests | Selection, fixtures, scheduling, evidence, cleanup and verdict handling behave as specified. | They do not run or approve the product journey itself. |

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

`cedarcli build java` builds parent, libraries and servers in dependency order and runs unit and
embedded integration tests by default. `--skip-tests` explicitly selects compilation/install only.
For iteration, use the affected repository's Maven suite and the documented test/tag selection.

The test-support library supplies in-memory authentication and embedded Neo4j, Mongo and MariaDB;
BioPortal and DataCite use local fakes. Test listeners bind `127.0.0.1` on OS-assigned ports.
The `integration` tag distinguishes suites that start applications, stores or socket servers;
the default build includes both tagged and untagged tests. OpenSearch `*IT` suites are the
separate `-Popensearch-it` lane, run by CI against a disposable engine.

Use the [default test environment](BACKEND-RUNBOOK.md#default-test-environment) for fixtures,
isolation, tags and OpenSearch setup, the [integration matrix](BACKEND-RUNBOOK.md#integration-coverage-matrix)
for per-service coverage, and [anonymous contracts](BACKEND-RUNBOOK.md#anonymous-service-contracts)
for unauthenticated behavior. The [sequence audit records](BACKEND-RUNBOOK.md#backend-sequence-audit-reproducers)
explain deterministic concurrency regressions; their historical results do not certify current code.

## Frontend Verification

The reactor supplies current local packages to every consumer. The individual component gates
remain useful for diagnosis and package-specific work:

| Surface | Gate and detailed checks |
| --- | --- |
| TypeScript model | `npm run test:ci`: fixtures, coverage, lint/types, JSON/YAML parity, Java defaults, real package consumer and browser-policy checks; [model procedure](FRONTEND-RUNBOOK.md#cee-building-the-model-library). |
| CEE/CEF | `npm run test:ci`: unit, real-template coordinator, domain, browser/visual and package verification; [complete gate](FRONTEND-RUNBOOK.md#cee-running-the-complete-test-gate), [domain harness](FRONTEND-RUNBOOK.md#cee-running-the-domain-test-harness). |
| CED/CEFD | `npm run test:ci` and its separate container pixel gate; [unit, boundary, packaging, README, browser and accessibility checks](FRONTEND-RUNBOOK.md#ced-testing). |
| Term picker | `npm run test:ci`: lint/types, units, Unicode/packaging, builds, size, browser and staging checks; [picker procedure](VERSIONING-RUNBOOK.md#building-and-testing-the-picker). |
| Modern host applications | Their registered reactor checks and production-browser suites; [three-engine policy](FRONTEND-RUNBOOK.md#default-three-engine-coverage). |
| Angular, React and Ember consumers | `cedarcli test cee-demos`; [conditional reactor gate and explicit candidate verification](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates). |

Functional, accessibility, layout and shared-style cases in the eight modern frontend suites run
in Chromium, Firefox and WebKit by default, subject to the explicit exceptions in the browser
policy. Pure pixel comparisons retain the browser, viewport and pinned Linux environment that
define their baselines. Browser execution counts and distinct user requirements are different
quantities. Preserve the existing engine coverage when changing a suite.

Real-sibling integration requires the reactor's CEE/CEF and picker inputs. A designer suite run
without those inputs can skip that integration and cannot establish it. See [reactor evidence](FRONTEND-RUNBOOK.md#reading-reactor-evidence)
and [sibling integration](FRONTEND-RUNBOOK.md#ced-running-it-with-its-siblings).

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

Validation changes must pass both the corpus gate and
`ops/cedar_snapshot_read_audit.py --fail-on-disagreement` against a production snapshot.
The [snapshot read audit](BACKEND-RUNBOOK.md#reading-every-artifact-with-both-libraries) checks
reader acceptance, schema/instance verdicts, and both libraries' full/compact YAML round trips.
It contacts no deployment. Read the shared compressed [snapshot](BACKEND-RUNBOOK.md#keeping-a-snapshot-of-production)
offline instead of fetching a private test cache anew.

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

Release smoke excludes live BioPortal catalog/pagination/term-selection dependencies; offline
terminology contracts remain required. The explicit `npm run smoke:rest:live-catalogs` check
validates live catalog response schemas outside that gate; see [REST response contracts](BACKEND-RUNBOOK.md#rest-response-contracts).
Docker acceptance uses the same tiers against the train's
verified image digests; see [Docker gates](DOCKER-RUNBOOK.md#rest-acceptance-gate) and
[train execution](BUILD-RUNBOOK.md#create-a-train).

## Screens, Accessibility and Independent Review

Pixel regressions compare against an approved rendering. Run them in their prescribed container,
inspect changed PNGs, and accept only intended differences. `ops/review-visual-baselines.mjs`
helps classify/crop changes; it cannot approve a design. See [visual execution](FRONTEND-RUNBOOK.md#cee-running-the-visual-baseline)
and [baseline inspection](FRONTEND-RUNBOOK.md#pixel-baseline-checks).

Accessibility evidence combines axe, semantic/keyboard/focus/announcement tests, layout resilience,
and manual assessment. A passing axe scan is not full conformance, and a reduced viewport is not
native zoom or screen-reader evidence. Follow the [conformance report and protocols](FRONTEND-RUNBOOK.md#accessibility-conformance).

Independent UI review has a separate evidence lifecycle:

1. Build and deploy the current sources, then [capture](FRONTEND-RUNBOOK.md#capturing) the affected
   application states with `cedarcli test ui-review`. `cedarcli test ui-review-inventory` and
   `cedarcli test ui-review-coverage` expose known-state and rendered-component coverage. A complete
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

## Generated Histories and Fuzzing

Bounded, repeatable histories already run in ordinary gates for CED, CEE, Workspace, the term
picker and the TypeScript model. They explore edit/serialization sequences, nested occurrences,
host assignments, delayed terminology replies, save acknowledgements and ownership/isolation.
Independent reference models and explicit invariants check the result.

For a larger investigation, follow [seeded history commands](FRONTEND-RUNBOOK.md#seeded-history-tests).
`CEDAR_FUZZ_RUNS` increases exploration and `CEDAR_FUZZ_SEED` replays a seed. Failures report a
reduced command sequence; preserve that seed and turn the useful small case into a regression.
Shrinking is a debugging aid, not a proof of a globally minimal reproduction. Preview-answer carry
tests retain their own `CARRY_FUZZ_RUNS`/`CARRY_FUZZ_RUN` controls.

Generated histories use controlled time and simulated responses. Live concurrency, browser
rendering and service behavior still need their integration/journey checks.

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
build, CI and release gates. Run in a scratch copy of an identified commit, leaving the checkout's
dependencies and POMs unchanged. Follow the language-specific procedures for runner versions,
targets, coverage selection and reports; do not introduce permanent dependencies to perform a run.

PIT's child JVMs need the documented integration-suite properties and store lifecycle handling.
Inspect leftover embedded stores with `cedarcli test status`; `cedarcli test cleanup` removes
test-owned orphaned Mongo processes. Never replace this with a broad process kill.

## Performance Investigations

| Workload | Entry point and interpretation |
| --- | --- |
| REST load/concurrency | [k6 profiles](BACKEND-RUNBOOK.md#rest-performance-testing) exercise bounded read/write/churn/contention workloads, with correctness and profile-specific latency/error guardrails. Separate from REST smoke. |
| Production-scale graph/index | [Large store](BACKEND-RUNBOOK.md#the-large-store) replays a private production snapshot locally to expose data-size costs. Follow its isolated-volume and switch-back procedure; record engine versions as well as data identity. |
| Full-stack frontend | `cedarcli test frontend-performance`; [reporting-only suite](FRONTEND-RUNBOOK.md#reporting-only-performance-suite). Timings are advisory; broken loading, behavior or cleanup makes a report incomplete/failing. |
| Before/after standalone bundles | `cedarcli test frontend-performance-paired`; [paired measurements](FRONTEND-RUNBOOK.md#paired-standalone-performance-checks) freeze/hash production inputs and alternate baseline/candidate runs without a backend. |
| Terminology lookup | [Lookup benchmark](VERSIONING-RUNBOOK.md#what-a-lookup-costs) measures paths against the served index; [differential checks](BACKEND-RUNBOOK.md#terminology-differential-testing-corpus) separately compare answers to recorded goldens. |

Run benchmarks on an otherwise idle stack, with a recorded source/artifact, dataset, browser,
machine and workload. A smoke run or concurrent build changes the measurement. Keep failed attempts
visible and out of successful timing medians. Historical timings are measurements, not guarantees.

## Testing the Tooling

`cedar-development` tests the REST/search/journey runners, fixture ownership, UI capture and review,
performance harnesses, repairs, build/train/release controllers, and policy enforcement. Its
[Release tooling CI workflow](../.github/workflows/release-tooling-ci.yml) is the executable inventory.
The [E2E package scripts](e2e/package.json) expose focused Node/browser harness suites; Python
suites use `ops/run_unittest.py` for retained individual results. Some harness cases need browser
binaries or Java artifacts, even when they need no live stack.

`cedar-cli` has its own [pytest and platform checks](../../cedar-cli/.github/workflows/ci.yml).
Use `cedarcli ci coverage` to discover what local CI implements and whether its registry has drifted;
`cedarcli ci run cedar-development` or `cedarcli ci run cedar-cli` verifies the selected committed
source through its own workflows. These commands do not test uncommitted edits. For an edit under
development, run the affected working-tree suite before claiming its fix.

MCP suites test real packaged JSON-RPC over stdio; the CEE MCP browser gate additionally tests the
served production session in three engines. Its client application's own UI and live providers
need separate evidence. Follow [MCP verification](MCP-RUNBOOK.md#test), including stale-jar checks.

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

Train dispatch and release planning require complete passing smoke evidence for the exact captured
heads and committed inventories, with clean sources during the qualifying run. Records do not
expire with time; a later commit, including documentation, needs a new qualifying run. This is a
release rule, not a clean-tree prerequisite for development frontend builds. Unhealthy/stale
services or a missing tier cannot be waived into acceptance.

Use the [build runbook](BUILD-RUNBOOK.md#create-a-train), [platform release procedure](RELEASE-RUNBOOK.md)
and [npm release procedure](NPMJS-RELEASE-RUNBOOK.md) for their additional gates. A build train's
Java assembly deliberately skips tests because CI evidence is checked separately; frontend/package
gates and final Docker smoke have their own execution stages. Do not call assembly a test run.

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

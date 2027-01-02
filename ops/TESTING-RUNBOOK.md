# CEDAR Testing Runbook

Start here when choosing verification for a CEDAR change or interpreting its results. This guide
maps the framework across backend services, model libraries, browser applications, embeddable
components, MCP servers and the tooling that tests them. Detailed commands, setup and diagnosis
remain in the linked area runbooks. See the [runbook index and command conventions](../README.md#find-a-runbook).

## Choose Checks for the Change

Combine the applicable rows. Use focused checks while iterating, then complete the gates required
by the change and the requested build or release. A focused pass establishes only its own scope.

| Change or question | Verification and completion | Detailed procedure |
| --- | --- | --- |
| Java logic, persistence or authorization | Focused unit/embedded integration regressions; `cedarcli build java` is the complete Java build, with tests and coverage gates. Opt into `-Perror-prone` for static bug analysis and `-Pnullaway` for compile-time null-safety on annotated packages (`cedar-parent/pom.xml`). Run `ops/testing/cedar_bola_replay.py` against a live stack when changing authorization or multi-tenant boundaries. | [Java environment](BACKEND-RUNBOOK.md#default-test-environment), [integration matrix](BACKEND-RUNBOOK.md#integration-coverage-matrix), [adversarial checks](#generated-histories-and-fuzzing) |
| Inter-service HTTP, validation or startup wiring | Build current Java sources, redeploy affected services, verify health/current binaries, then `cedarcli test e2e` against the current frontend selection. | [Runtime acceptance](#runtime-acceptance), [native controller](BACKEND-RUNBOOK.md#the-controller-cedarcli-native) |
| Artifact reading, writing, serialization or validation | Exercise the shared corpus and Java/TypeScript concordance. Validation changes must also pass the production-snapshot audit with `--fail-on-disagreement`; redeploy and smoke affected runtime paths. | [Model agreement](#model-agreement-and-production-data) |
| RDF conversion, Designer property mappings or export | Run the [offline Java/CEE gate](BACKEND-RUNBOOK.md#running-the-rdf-comparison) with the candidate sources. The REST validation suite saves a record and compares the conversion, read and download graphs against independent expectations. | [Runtime acceptance](#runtime-acceptance) |
| Search queries, filters, pagination or permission visibility | Run the affected OpenSearch integration suites; use `cedarcli test search --live --tier all` for focused corpus work, then the complete E2E gate. A change to query parsing or totals also needs [search on an empty stack](#search-on-an-empty-stack). Worker recovery/index-rebuild behavior needs the separate explicit `--maintenance` lane. | [OpenSearch setup](BACKEND-RUNBOOK.md#default-test-environment), [search corpus](BACKEND-RUNBOOK.md#search-corpus-tests) |
| Frontend behavior or shared component integration | Focused units/domain/coordinator/browser regressions, then `cedarcli test frontends` for source verification or `cedarcli build frontends` for the full build, deployment and smoke request. | [Frontend verification](#frontend-verification), [reactor contract](FRONTEND-RUNBOOK.md#the-reactor) |
| Layout, styling, interaction or shared design tokens | Run affected functional, layout, accessibility and pixel checks. Build/deploy, capture affected applications and independently review them. Use `--app all` for shared components/tokens; include touch captures for phone/tablet layout changes. | [Screens and review](#screens-accessibility-and-independent-review), [token verification](FRONTEND-RUNBOOK.md#local-verification-of-unpublished-token-changes) |
| Design-token vocabulary, recipes, icons or shared browser checks | Run the token package/checker/browser suites and strict adoption policy; candidate-consumer and token-reader workflows verify cross-repository use. Confirm those runs cover the current consumer heads. | [Shared design contracts](#shared-design-contracts), [token maintenance](../../cedar-design-tokens/README.md#checks-and-maintenance) |
| Keyboard, focus, announcements or accessibility semantics | Run browser accessibility/keyboard/layout cases and assess the affected criteria. Changes requiring assistive-technology evidence also need the manual protocol. | [Accessibility assessment](FRONTEND-RUNBOOK.md#accessibility-conformance), [screen-reader protocol](FRONTEND-RUNBOOK.md#ced-screen-reader-protocol) |
| Embedding API, package exports, bundle or consumer dependencies | Verify the real distributable and sibling integration. CEE embedding changes trigger the framework-consumer gate; `cedarcli test cee-demos` forces Angular, React and Ember. Test the final staged CEE release candidate with `--cee-package`. | [Consumer demos](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates), [npm release gates](NPMJS-RELEASE-RUNBOOK.md#the-route) |
| Dependency or toolchain update | Run affected consumer gates and the configured dependency audits; check the toolchain and CI environment policies. Advisory results and functional test results answer different questions. | [Dependency checks](BACKEND-RUNBOOK.md#the-dependency-graph-and-dependabot), [CEE shipped-package audit](FRONTEND-RUNBOOK.md#cee-auditing-what-ships), [picker audit](TERMINOLOGY-RUNBOOK.md#building-and-testing-the-picker) |
| Timing, races, state transitions or uncertain saves | Add deterministic order/ownership regressions; exercise the affected seeded histories and browser journeys. Extend generated runs or shuffle journey order when investigating combinations. | [Generated histories](#generated-histories-and-fuzzing), [journey reliability](BACKEND-RUNBOOK.md#journey-contracts-diagnostics-and-reliability) |
| Tests pass but may assert too little | Inspect coverage and run a targeted PIT or Stryker investigation in a scratch copy (`cedarcli test mutate`). Retain useful survivors as behavioral regressions. Mutation runs are outside ordinary gates. | [Coverage](#coverage-and-assertion-strength), [mutation testing](#mutation-testing) |
| Latency, throughput, contention or data-size scaling | Use REST k6, large-store, frontend full-stack or paired-bundle measurements as appropriate. Keep builds and unrelated load idle; compare recorded sources and inputs. | [Performance investigations](#performance-investigations) |
| Terminology store/search behavior or picker changes | Run offline backend/stubbed picker gates; use recorded terminology differential checks for equivalence and the benchmark for cost. Live BioPortal availability is outside release smoke. | [Picker gate](TERMINOLOGY-RUNBOOK.md#building-and-testing-the-picker), [terminology differential](TERMINOLOGY-RUNBOOK.md#terminology-differential-testing-corpus), [lookup cost](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) |
| MCP tool, packaging or CEE session behavior | Run server-specific unit/contract checks and, for Java servers, packaged-stdio integration. CEE MCP also needs its production-browser gate; REST smoke exercises REST MCP against the live stack. | [MCP tests](MCP-RUNBOOK.md#test) |
| CLI, reactor, runner, reporter, audit or release controller | Run affected tooling/harness suites. For committed-source CI evidence, use `cedarcli ci run <repo>` and check registry coverage. A harness pass does not verify the product it will test. | [Testing the tooling](#testing-the-tooling), [local CI](BACKEND-RUNBOOK.md#local-ci) |
| Database, index or permission migration, Keycloak upgrade, recovery relay or sign-in change | Run the matching rehearsal on a disposable Docker stack, from a train that contains the change. | [Rehearsals](#rehearsals-on-a-disposable-stack) |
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
mode, profile and host. Use Java 21 and the repository-pinned Node/toolchain versions. Direct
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

`cedarcli build java` builds the parent, combined library/server reactor, clients and the Java MCP
servers cloned on the host in dependency order, and runs unit and embedded integration tests by
default. `--skip-tests` explicitly selects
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
| CED/CEFD | `npm run test:ci` includes Java authoring conformance, units, lint/types, boundaries, packaging, distribution, the standalone application, container pixels and then functional browsers. [Gate implementation](../../cedar-embeddable-designer/scripts/test-gate.mjs), [detailed checks](FRONTEND-RUNBOOK.md#ced-testing). |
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
requires Java 21 and Maven dependency resolution; it needs no running CEDAR service. This checks
actual authoring outputs in addition to the shared model corpus.

The [RDF comparison workflow](../.github/workflows/rdf-comparison.yml) runs on Java validator,
editor and designer changes and on changes to the comparison itself. It builds the checked-out
Java converter and CEE source, checks both against the independent fixture graphs and compares
their exports of fresh editor and Designer documents. Run the `validation` REST suite against a
local development stack to exercise the deployed converters. Its required checks include both
successful graph comparisons and explicit refusals where conversion would lose data.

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

Definition writes, binding writes and composition are enabled by default and exercised by the
standard REST, search and split-browser suites (including ISSVA coded composition over the local
terminology store). Disabling any emergency deployment switch
(`CEDAR_VALUE_CONSTRAINTS_DEFINITION_WRITES`, `CEDAR_VALUE_CONSTRAINTS_BINDING_WRITES`,
`CEDAR_VALUE_CONSTRAINTS_COMPOSITION`) refuses covered writes with 403 (`definitionWritesDisabled`,
`bindingWritesDisabled`, `compositionDisabled`) and fails the standard gate. Existing catalogs
require the [index and permission upgrade](PROD-DEPLOY-RUNBOOK.md#first-deployment-with-standalone-value-constraints)
and [reference backfill](PROD-DEPLOY-RUNBOOK.md#backfill-value-constraint-references) beforehand
(403 `permissionMissing` indicates pending profile upgrades).

Additional candidate checks — isolated connected sequences, opt-in Duration and Boolean journeys
(`CEDAR_VALUE_CONSTRAINT_JOURNEY=1`), k6 read/contention/Boolean load profiles, generated seed
replay (`CEDAR_VC_FUZZ_SEED`), targeted PIT/Stryker mutation classes and backup/restore reindex
rehearsals — are documented in [Reusable Value Constraint Verification](BACKEND-RUNBOOK.md#reusable-value-constraints).

## Rehearsals on a Disposable Stack

The smoke tiers start from empty volumes and healthy dependencies. Four rehearsals cover what that
leaves out: an existing installation moving to a new release, a dependency that fails while people
are writing, sign-in through another issuer, and search on a stack that holds no other data. Each
one replaces and abandons a whole Docker stack, so
[cedar_stack_rehearsal.py](testing/cedar_stack_rehearsal.py) refuses any host without the file
`/etc/cedar-disposable-host`.

On a workstation, [disposable_docker_host.py](testing/disposable_docker_host.py) starts a second
Docker inside a container and runs the rehearsals there. The native stack, its ports and its volumes
are untouched. Allow 16 GB of memory for Docker, and 60 GB of disk for the images of two trains.

```bash
cd "$CEDAR_HOME/cedar-development"
python3 ops/testing/disposable_docker_host.py rehearse upgrade --output ~/rehearsals/upgrade
python3 ops/testing/disposable_docker_host.py rehearse faults --output ~/rehearsals/faults
python3 ops/testing/disposable_docker_host.py rehearse --keep identity --output ~/rehearsals/identity
python3 ops/testing/disposable_docker_host.py rehearse search --local --output ~/rehearsals/search
python3 ops/testing/disposable_docker_host.py down
```

`--keep` uses the stack the previous rehearsal left running. Without it, a rehearsal starts from
empty volumes. `--train` selects a completed train other than the current one, and `down` discards
the host with its images.

The [scheduled workflow](../.github/workflows/stack-rehearsal.yml) runs the upgrade, outage and
identity rehearsals on separate runners every week and on request. GitHub schedules and dispatches a
workflow from `main` only, so a change to it takes effect with the next release. No pull request or
train waits for the rehearsals.

### Upgrade

The rehearsal starts the newest train of the previous release and seeds users, a group, nested
folders, every kind of artifact, version chains, grants, an ownership transfer, categories and an
open artifact. Two of the users share a first and last name, so the home folder of the second has a
number after the name. It then stops the worker, changes a permission so that the event stays queued, and
replaces the containers with the target train's while keeping every volume. Next it runs the steps
in [upgrade-migrations.json](testing/upgrade-migrations.json), which name the [production
runbook](PROD-DEPLOY-RUNBOOK.md) sections they rehearse. Add a release's admin-tool steps to that
file in the change that documents them.

Two inventories decide the result. Documents, grants, versions, memberships, accounts, credentials,
search results, anonymous access and the home folders of the two users who share a name must be equal,
and the stores must agree with each other.
`comparison.json` lists what the release added, such as indexes, columns and categories. The
rehearsal then edits, publishes and drafts from seeded artifacts and signs in with an account from
before the upgrade. `--e2e` finishes with `cedarcli test e2e`, and `--from-train` selects another
starting train. Nexus removes a train's images
[after seven days](BUILD-RUNBOOK.md#train-retention-and-cleanup), so an older starting train works
only on a host that already holds them.

### Outages

Six clients create, update, delete and share artifacts while one container is paused or killed for
eight seconds. Two rules decide what may be stored afterwards. An acknowledged write must hold, and
a refused write must have changed nothing. A write that failed or never answered may have either
outcome, but Neo4j, MongoDB and OpenSearch must agree on which. The scenario also requires empty
queues, no stuck recovery record and no container that failed without being interrupted. Search must
list each share the graph holds.

A record that is still polling is reported and passes, because a create whose reply was lost is
checked for thirty minutes by design. `--scenario` selects from the list in
[faults.mjs](e2e/rehearsal/faults.mjs), and `--seed` repeats a run's choices. Request timing still
varies between runs.

### Identity

Wrong-issuer tokens carry a signing key that the CEDAR realm publishes, so the issuer is the only
thing wrong with them. Every service must refuse them and accept the same token under the right
issuer. A second realm of the same Keycloak serves as the external provider for sign-in,
provisioning, refresh, single sign-on and sign-out. An external account must not take over a CEDAR
account that has the same address, and a second person of the same name must get a home folder.

The sign-in and registration pages are compared with the approved images in
`e2e/rehearsal/baselines`. Fonts differ between hosts, so take a new baseline from the captures in a
rehearsal's evidence and never from a workstation's browser. A changed baseline needs the same
approval as any other [design change](#screens-accessibility-and-independent-review).

### Search on an Empty Stack

On a stack that holds other data, the search tier adds a marker to every query and cannot check a
search as a person types it. This rehearsal runs the tier with `--isolated` on a stack that holds
only the search corpus. Queries carry no marker, and every result set and total must be exact. The
harness refuses to start if search returns any artifact, and checks again after its cleanup. The
value-constraint cases keep the marker, so no other definition can enter their results.

`--local` tests code that no train contains yet. It builds the infrastructure and server images from
the checkouts under `$CEDAR_HOME`, uncommitted tooling changes included, and takes the frontend
images from the current train. It uses the jars the checkouts already hold, so run
`cedarcli build java` after changing Java code. The rehearsal refuses a jar whose stamp does not name
the checkouts' commits. A run on a new host takes about 12 minutes. Without `--local` the rehearsal
runs the current train.

## Screens, Accessibility and Independent Review

For a feature audit, start with the [UI review runbook](UI-REVIEW-RUNBOOK.md).
It explains how to find friction during ordinary browser tasks and turn confirmed problems
into focused regressions and journey checks.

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
picker, the TypeScript model, the Java validation library (`CedarValidatorPropertyTest`) and the Java
artifact library (`ArtifactRoundTripPropertyTest`). They explore edit/serialization sequences, nested occurrences,
host assignments, delayed terminology replies, save acknowledgements, validation invariants and ownership/isolation.
Independent reference models and explicit invariants check the result.

For a larger investigation, follow [seeded history commands](FRONTEND-RUNBOOK.md#seeded-history-tests).
`CEDAR_FUZZ_RUNS` increases exploration and `CEDAR_FUZZ_SEED` replays a seed. Failures report a
reduced command sequence; preserve that seed and turn the useful small case into a regression.
Shrinking is a debugging aid, not a proof of a globally minimal reproduction. Preview-answer carry
tests retain their own `CARRY_FUZZ_RUNS`/`CARRY_FUZZ_RUN` controls.

`ArtifactRoundTripPropertyTest` generates whole templates, elements, fields, template instances and
element instances. They cover every field type and its settings, and names that a serialization could
misread. Each artifact is written as JSON, YAML, fully quoted YAML and compact YAML, then read back. It
must equal the original and be written the same way again. Compact YAML leaves out what a repository
records, so there only the document must match. YAML must also preserve the JSON the artifact renders,
and `CedarValidator` must accept every generated template, element and field. Fields bound to a
published value constraint are not generated.

Each property runs 200 seeds in the ordinary build, which takes about three seconds. A failure prints
its seed and a reduced artifact. From `cedar-artifact-library`, replay a seed with:

```bash
CEDAR_FUZZ_SEED=9 ./mvnw test -Dtest=ArtifactRoundTripPropertyTest
```

Set `CEDAR_FUZZ_RUNS` instead to try more seeds. Raise it after changing a reader, a renderer or a
model record. A seed builds the same artifact only while the generator is unchanged, so keep the reduced
artifact as a named regression test and not the seed. When a field type gains a setting, add it to
`SchemaGenerator`. The generator's comments list what it leaves out and why.

In the TypeScript library, `SchemaSerializationFuzz.spec.ts` generates templates that hold every field
type and its settings. It checks each stated setting against the document written, then the same round
trips and validity. `test/support/schema-generator.ts` is its generator, and a new setting belongs there
too. `InstanceSerializationFuzz.spec.ts` generates instances over a smaller set of field types.

Generated histories use controlled time and simulated responses. Live concurrency, browser
rendering and service behavior still need their integration/journey checks.

Two standalone fuzzing harnesses extend coverage beyond fixed corpora without adding permanent
dependencies to product builds: [cedar_openapi_fuzz.py](testing/cedar_openapi_fuzz.py) drives
Schemathesis OpenAPI contract fuzzing against local service specs/endpoints, and
[cedar_java_fuzz.py](testing/cedar_java_fuzz.py) runs coverage-guided Jazzer fuzzing against ten
Java parser, validator and query-builder targets in a disposable scratch harness (`yaml-reader`,
`json-reader`, `validator`, `jsonld-rdf`, `terminology-constraints`, `terminology-search`,
`log-query`, `yaml-excel-roundtrip`, `rest-parsers`, and `search-parsers`). On the TypeScript side,
`cedar-model-typescript-library/test/security/AdversarialParserFuzz.spec.ts` and
`ReaderCrashRegressions.spec.ts` run deterministic seeded JSON/YAML mutation fuzzing, prototype-pollution,
alias-amplification, nesting-depth, and hostile round-trip checks on every `npm test`. The corpus
includes shared artifacts from `cedar-test-artifacts` (including standalone value-constraint
definitions and invalid datatypes) plus target-specific seeds. Turn any reproducible crash or
contract failure into a deterministic unit or integration regression.

`cedar_openapi_fuzz.py` defaults to read-only methods (`GET`/`HEAD`/`OPTIONS`). Against a
disposable stack (never against a stack holding data you want to keep), pass `--include-mutations`
to also fuzz `POST`/`PUT`/`PATCH`/`DELETE` across Schemathesis's `examples`, `coverage`, `fuzzing`
and `stateful` phases (or override with `--phases`), where identifiers returned by earlier responses
are chained into follow-up requests. Pass `--exclude-bioportal` (with `--mode positive`) to fuzz all
local-store routes on `cedar-terminology-server` without calling BioPortal, or `--exclude-path-regex`
for custom skips. Run with both an ordinary user key and `CEDAR_ADMIN_USER_API_KEY` so admin-only
commands and `/logs/*` routes are exercised; run an advisory pass with
`--checks status_code_conformance,response_schema_conformance` to catch OpenAPI spec drift. Because
the artifact server requires the installation's service key on its business routes, pass
`--artifact-service-key-file "$CEDAR_HOME/.cedar/secrets/artifact-service.sh"` (created by
`cedarcli env artifact-key init`); the harness sends the key only to the artifact server and redacts
it from plans and output. CI installs pinned, hash-verified Schemathesis/Hypothesis packages from
[schemathesis-requirements.txt](build/schemathesis-requirements.txt); update versions using the
command in that file's header.

Seven adversarial security and concurrency harnesses complement OpenAPI fuzzing:

- **[cedar_bola_replay.py](testing/cedar_bola_replay.py)** (cross-tenant BOLA/IDOR, privilege
  escalation, group revocation and MCP replay): mints disposable private User 1 fixtures (folder,
  field, element, template, instance, value constraint, group, API key, message) with current ETags
  plus a dedicated `viewer` (read-only)-shared set and a group-revocation set, replays
  object-addressed and privileged routes across all eleven microservices — including indirect
  private-template instantiation/validation, VIEWER→EDITOR escalation probes, cross-tenant
  value-constraint reference/binding probes, group-membership revocation, and direct artifact-server
  boundary checks — as User 2 and anonymously, and deletes all fixtures afterward. Pass
  `--check-mcp` (and optional `--mcp-jar`) to also drive `mcp/cedar-artifact-rest-mcp` over stdio
  JSON-RPC as User 2 against User 1's private and viewer-shared resources. Any 2xx to an
  unauthorized caller fails as a BOLA finding, any secret-marker disclosure fails as a `leak`, and
  any 5xx fails as a server error. Use `--insecure-tls` against local `.orgx` certificates or
  `--plan` to inspect the probe inventory offline.
- **[cedar_zap_baseline.py](testing/cedar_zap_baseline.py)** (OWASP ZAP passive baseline, NGINX edge
  and `cedar-cee-mcp` checks): combines deterministic HTTP checks across the seven frontend vhosts,
  ten API vhosts, `auth`, and the closed `artifact` vhost (HSTS, `X-Content-Type-Options`,
  `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, API `Cache-Control: no-store`,
  frontend `Content-Security-Policy` including `frame-ancestors`/`form-action`, `server_tokens off`,
  blocked dotfiles such as `/.git/HEAD` and `/api/.git/HEAD`, and path-normalization edge cases)
  with `ghcr.io/zaproxy/zaproxy:stable` `zap-baseline.py` governed by
  [zap-baseline-rules.tsv](testing/zap-baseline-rules.tsv). Pass `--include-auth-zap` to also scan
  Keycloak (`auth.<host>`), `--auth-user` (with `CEDAR_AUTH_PASSWORD` and optional `--auth-zap`) for
  authenticated API/frontend header and `Cache-Control` checks, and `--cee-mcp-url` to verify a live
  `mcp/cedar-cee-mcp` session server (CSP, headers, loopback `Host`, cross-origin submit/WebSocket
  and traversal guards). Static NGINX config drift is additionally gated offline by
  [test_nginx_security_headers.py](tests/test_nginx_security_headers.py), and the anonymous request
  limits by [test_nginx_rate_limits.py](tests/test_nginx_rate_limits.py). For staging's files,
  [test_nginx_staging.py](tests/test_nginx_staging.py) checks both, and requests every location of every
  browser site to confirm that all six headers arrive.
- **[cedar_adversarial_http.py](testing/cedar_adversarial_http.py)** (SSRF, YAML/JSON parser DoS,
  URL smuggling and JWT/API-key forgery across all eleven services): runs 302 probes covering remote
  JSON-LD `@context`/`@import` SSRF against a local ephemeral canary server (asserting zero outbound
  hits), YAML 8^8 alias bombs, 1,100-level deep JSON nesting, and 24 MiB oversized strings (asserting
  bounded refusal within 10s), proxy/outbound URL smuggling (`../`, `%2e%2e`, `?`, `#`, `@`, `%0d%0a`),
  and a full authentication-forgery matrix (`alg:none`, `alg:NONE`, HS256-with-realm-pubkey confusion,
  tampered signature/payload, stripped signature, expired token, scheme confusion, and API-key
  mint → use → revoke → replay across all eleven services, verifying sub-second invalidation via
  the Redis `cedar:auth:api-key-cache:invalidate` pub/sub bus with default `--revocation-wait 1.0`).
  Use `--insecure-tls` against local `.orgx` certificates, `--plan` offline, and
  `--canary-bind`/`--canary-host` against a Docker stack.
- **[xss-browser.mjs](e2e/security/xss-browser.mjs)** (Playwright real-browser stored and DOM XSS):
  stores six script/markup/URI vectors across disposable folder, template (text, link, rich-text
  fields, labels, help text) and instance fixtures, opens Workspace (listing, info panels, search),
  Designer, Metadata Editor/CEE, anonymous OpenView, and (with `--cee-mcp-jar`) `cedar-cee-mcp`
  session pages in Chromium, and asserts every page renders expected text with zero script execution,
  zero dialogs, zero payload-induced CSP violations, and zero live handler/script/`javascript:` DOM
  or shadow-DOM sinks.
- **[xss-extended.mjs](e2e/security/xss-extended.mjs)** (extended Monitoring, Bridging, CEVCD/term-picker
  XSS and Bridge SSRF/smuggling): seeds hostile request paths and `CEDAR-Global-Request-Id` headers
  and verifies escaping in Monitoring's Live Log Explorer, request trace, and Resource Info; drives
  101 SSRF/URL-smuggling/header-injection probes against `cedar-bridge-server` (`/ext-auth/*` and
  `/datacite/*`) with a local canary listener; renders intercepted untrusted external-authority
  payloads and `javascript:` IRIs in Bridging; and exercises CEVCD and `<cedar-embeddable-term-picker>`
  (including Shadow DOM) with rewritten/synthetic hostile terminology responses without requiring live
  BioPortal access. Use `--allow-upstream-5xx` in CI when external registries may return WAF 403/502
  or transient 5xx responses, and `--only <part>` to target a single surface.
- **[cedar_etag_race.py](testing/cedar_etag_race.py)** (concurrent optimistic-locking and
  publish-race stress): verifies `428` missing-`If-Match` and `412` stale-`If-Match` enforcement
  across ten conditional-write endpoints, barrier-synchronized N-way concurrent `PUT` races across
  folders, fields, elements, templates, instances, value constraints, permissions, groups and group
  memberships (asserting exactly one `200`, `N-1` `412`s, zero `5xx` and stored-state consistency),
  staggered `PATCH /*/publication` vs `PUT` races (both orderings plus post-publish immutability),
  double-publish races, and `DELETE` vs `PUT` races.
- **[cedar_multi_race.py](testing/cedar_multi_race.py)** (multi-resource & two-store concurrency
  race stress): verifies refusal of self-move and descendant-move commands (`400`), barrier-synchronized
  `move(A→B)` vs `move(B→A)` folder-cycle races (asserting zero cycles in Neo4j), `DELETE folder` vs
  concurrent `POST` child-creation and `move-into-folder` races (asserting zero orphaned children and
  zero `5xx`), and 4-way competing moves of the same artifact (asserting exactly one `200` and three
  `412`s).

All four MCP servers under `mcp/` also carry dedicated adversarial security suites in their own
CI workflows (`cedar-artifact-mcp`: `ArtifactFileSecurityTest`, `StdioGuardTest`, `ToolSafetyNetTest`,
`ToolArgumentRobustnessTest`; `cedar-artifact-rest-mcp`: `CedarRestSecurityTest`; `bioportal-term-mcp`:
`tests/test_security.py`; `cedar-cee-mcp`: host/origin/CSP/traversal checks plus `--cee-mcp-url`
and `--cee-mcp-jar` live probes).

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
dependencies and POMs unchanged. In an Angular repository it runs chosen specs for each mutant, so
read its score with [that list](FRONTEND-RUNBOOK.md#angular-repositories). Follow the
language-specific procedures for runner versions, targets, coverage selection and reports; do not
introduce permanent dependencies to perform a run.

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
| Terminology lookup | [Lookup benchmark](TERMINOLOGY-RUNBOOK.md#what-a-lookup-costs) measures paths against the served index; [differential checks](TERMINOLOGY-RUNBOOK.md#terminology-differential-testing-corpus) separately compare answers to recorded goldens. |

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

A push to `develop` that changes only documents or the train manifests gets a short check instead of
every suite. `ops/checks/ci_changed_paths.py` decides this from every file changed since the last commit
whose run passed. A new push cancels the run before it, so the files of a cancelled or failed run count
until a later run has tested them. Local CI does not look for that commit and runs every job.

`cedar-cli` has its own [pytest and platform checks](../../cedar-cli/.github/workflows/ci.yml).
Use `cedarcli ci coverage` to discover what local CI implements and whether its registry has drifted;
`cedarcli ci run cedar-development` or `cedarcli ci run cedar-cli` verifies the selected committed
source through its own workflows. These commands do not test uncommitted edits. For an edit under
development, run the affected working-tree suite before claiming its fix.

The three Java MCP servers use `./mvnw verify` for unit and packaged-stdio JSON-RPC integration
tests, and `cedarcli build java` runs them. The Python BioPortal MCP instead runs
`uv run --frozen pytest` against recorded answers.
The CEE MCP browser gate additionally tests the served production session in three engines. Its
client application's own UI and live providers need separate evidence. Follow
[MCP verification](MCP-RUNBOOK.md#test), including stale-jar checks.

### Scheduled and Operational Verification

These workflows supplement per-change suites. Use their selected source/train and recorded result;
a scheduled check of an existing artifact does not verify uncommitted work.

Each failing workflow has one open issue in `cedar-development`. Snapshot freshness and publication
preflight open their own. [Scheduled failure issue](../.github/workflows/scheduled-failure-issue.yml)
opens the others, adds each further failure, and closes an issue when its workflow passes. Schedules
run the workflow files on `main`, so a workflow fixed on `develop` keeps failing at night until a
release carries the fix to `main`. Dispatch it from `develop` to check the fix before then.

| Workflow | What it verifies |
| --- | --- |
| [Nightly source CI](../.github/workflows/nightly-source-ci.yml) | Runs `cedarcli check ci` at the captured development heads; checks existing CI evidence rather than rerunning every suite. |
| [Snapshot freshness](../.github/workflows/snapshot-freshness.yml) | Compares published Java snapshots with source heads; catches delivery lag independently of green tests. |
| [Publication preflight](../.github/workflows/publication-preflight-canary.yml) | Read-only Nexus/Maven/npm/Docker access and repository-shape checks. |
| [Angular build isolation](../.github/workflows/angular-build-isolation-canary.yml) | Keeps a real development server/cache live while compiling an isolated copy, on Linux and macOS. |
| [Whole-stack smoke](../.github/workflows/whole-stack-smoke.yml) | Repeats the four tiers plus expanded cross-tenant BOLA/IDOR + MCP replay (`cedar_bola_replay.py --check-mcp`), OWASP ZAP baseline + Keycloak + authenticated API/frontend edge checks (`cedar_zap_baseline.py --include-auth-zap --auth-user`), adversarial HTTP checks (`cedar_adversarial_http.py`), concurrent ETag/publish-race stress (`cedar_etag_race.py`), multi-resource folder-cycle/delete/move race stress (`cedar_multi_race.py`), Playwright real-browser stored/DOM XSS (`ops/e2e/security/xss-browser.mjs`) and extended Monitoring/Bridging/CEVCD XSS + Bridge SSRF checks (`ops/e2e/security/xss-extended.mjs --allow-upstream-5xx`), regular-user and admin stateful mutation Schemathesis fuzzing across all eleven services (`cedar_openapi_fuzz.py --include-mutations --exclude-bioportal`, `not_a_server_error`), and an advisory OpenAPI conformance report against the current completed Docker train; a failure in the blocking checks fails this standalone workflow. The checks come from the `cedar-development` commit the train captured, and each runs whatever the ones before it found. Hosted stacks run with DataCite off, so the access-control replay lists the DataCite routes as switched off. They hold no ORCID, EPA or SciCrunch credential either, and a `5xx` that identifies such a registry passes. The run keeps its failure screenshots and the last 20,000 log lines of each container. |
| [Stack rehearsal](../.github/workflows/stack-rehearsal.yml) | Weekly in-place upgrade from the previous release followed by every smoke tier, container outages during live writes, and issuer, external-provider and sign-in page checks, each on its own runner. See [Rehearsals on a Disposable Stack](#rehearsals-on-a-disposable-stack). |
| [Maven dependency audit](../../cedar-parent/.github/workflows/dependency-audit.yml) | Scheduled and POM-change OSV scan of managed dependencies, separate from Maven verification. |
| [Java CodeQL](../../cedar-project/.github/workflows/codeql.yml) | Weekly compiled `security-extended` CodeQL analysis across the Java reactor; non-Java repositories use GitHub CodeQL Default Setup (`extended`). |
| [Java Error Prone](../../cedar-project/.github/workflows/error-prone.yml) | Daily full-reactor `-Perror-prone` compile across all 22 Java repositories (20 blocking bug classes) plus `-Pnullaway` compile-time null-safety on `cedar-model-library`, `cedar-core-library`, `cedar-config-library`, `cedar-model-validation-library`, `cedar-artifact-library`, `cedar-microservice-libraries`, all eleven microservices and the Keycloak event listener. A push to a sibling repository does not run it, so `cedarcli check ci` requires a run that started after every sibling head was pushed; see [Create a Train](BUILD-RUNBOOK.md#create-a-train). The three Java MCP servers run the same check in their own CI. |
| [Java Parser Fuzzing](../.github/workflows/java-fuzz-jazzer.yml) | Weekly bounded Jazzer coverage-guided fuzzing across ten targets (`yaml-reader`, `json-reader`, `validator`, `jsonld-rdf`, `terminology-constraints`, `terminology-search`, `log-query`, `yaml-excel-roundtrip`, `rest-parsers`, `search-parsers`), seeded from `cedar-test-artifacts` and target-specific corpora. |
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

Both exchanges use the private Nexus raw repository
`https://nexus.bmir.stanford.edu/repository/cedar-test-history/` (authenticated via
`BMIR_NEXUS_USERNAME`/`BMIR_NEXUS_PASSWORD`, falling back to `bmir-nexus-releases` in
`~/.m2/settings.xml`; anonymous read excludes this repository). Each machine keeps its own
`$CEDAR_HOME/.cedar/reports/test-monitor/` directory (`machine.json`, `runs/`, `outbox/`,
`shared/`, `published.json`, `sync.json`); **never copy `machine.json` to another computer**.

- **Sync and retention:** `cedarcli build ...`, `cedarcli ci run ...`, `cedarcli test frontends`,
  `cedarcli test e2e` and `cedarcli test cee-demos` launch a background sync even on failure. While
  running, the board syncs on startup and every 15 minutes (keeping well below Nexus's 100,000
  daily request cap) and rereads local files every minute; **Refresh records** waits for a Nexus
  sync and fresh index. Offline sync failures never change test verdicts and retry from `outbox/`.
  On a new machine, run `cedarcli test history --machine-label "Laptop" --sync`. Nexus policy
  `cedar_raw_30day_test_history_purge` expires `v1/` bundles after 30 days while preserving
  `review-v1/`; machines keep their local/downloaded copies and never re-upload expired bundles.
  Do not delete `machine.json` or caches to retry a sync.
- **Derived SQLite cache:** The board indexes retained runs into a disposable, checksummed SQLite
  cache under `$CEDAR_HOME/.cedar/cache/test-history/` and rebuilds automatically on source,
  parser or bundle changes (deleting the cache while stopped is safe; never delete `runs/` or
  `shared/`).
- **Reporters and observation rules:** CLI commands and local CI collect structured per-test
  results from runner `test-reports/` directories before disposable workspaces vanish (JUnit XML
  for Java, Node test runner, pytest and Ember/Testem; Playwright JSON; incremental JSONL for
  Vitest, Jest, Karma and Python unittest), plus `ops/e2e/reports/smoke-gate/` and journey
  history. Java results are labelled unit or integration from the `integration` tag in the
  sources. Records made before that labelling take the label of the class's newest labelled run.
  Keep vendored reporters identical to `ops/testing/reporters/vitest.mjs`
  (`scripts/test-monitor-vitest.mjs` in consumers) and `ops/testing/run_unittest.py`. Failure
  counts use up to 20 recorded first attempts (linked retries stay visible without inflating the
  denominator); historical failure-only bundles and mixed sources cannot establish an unbiased
  flake rate.
- **UI review board & conflicts:** Shared review metadata resolves against locally verified
  capture identities; receiving another machine's decision does not mean its screenshots were
  inspected locally, and a provisional conflict value is not approval. See
  [UI review board triage](FRONTEND-RUNBOOK.md#triaging-retained-reviews) and
  [review metadata sharing](FRONTEND-RUNBOOK.md#sharing-review-decisions-and-answers-across-machines).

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

The hosted train boots its verified images from empty volumes and requires complete fresh-stack
page/component acceptance plus all four Docker smoke tiers before writing completion (see
[train execution](BUILD-RUNBOOK.md#create-a-train)). [docker_acceptance.py](build/docker_acceptance.py)
independently verifies the report against captured sources and image digests; a successful record
has `wholeStackSmoke.status: passed` and `blocking: true`. Older completion records can still hold
`blocking: false` or `advisory-failed` and do not prove Docker smoke passed — inspect the actual
acceptance record and test-source identity. Neither the hosted train nor the nightly Docker-smoke
workflow replaces dispatch/release's qualifying source-smoke gate.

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

# CEDAR Frontend — Runbook

Running, building, testing and releasing CEDAR's browser applications, embeddable editor (CEE/CEF),
designer (CED/CEFD), and TypeScript model library. Commands in each component section run from
that repository unless stated otherwise. See the
[runbook index and command conventions](../README.md#find-a-runbook) for shared setup.

Start with the [testing decision table](TESTING-RUNBOOK.md#choose-checks-for-the-change) to select
checks. The [reactor contract](#the-reactor) defines development build completion and recovery;
the component sections below own their detailed verification procedures.

Use [FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md) for open work across these components
and the main browser applications. Shared design values belong in
[`cedar-design-tokens`](../../cedar-design-tokens/README.md).

## Find the Procedure

| Area | Start here |
| --- | --- |
| Testing layers, evidence and review | [Testing runbook](TESTING-RUNBOOK.md) |
| Development SNAPSHOT build | [The reactor](#the-reactor); `cedarcli build frontends` |
| CEE/CEF setup and development | [Node](#cee-node-versions--read-this-first), [running](#cee-running-the-app), [build](#cee-building-the-web-component) |
| CEE/CEF tests | [Complete gate](#cee-running-the-complete-test-gate), [domain harness](#cee-running-the-domain-test-harness), [visual baselines](#cee-running-the-visual-baseline) |
| Model library | [Build and package](#cee-building-the-model-library), [validate output](#cee-checking-output-against-the-cedar-model) |
| CEE release and host adoption | [Release](#cee-release), [local frontend bundles](#cee-getting-a-local-build-into-the-frontends) |
| CED development | [Requirements](#ced-requirements), [running](#ced-running), [building](#ced-building) |
| CED tests and distribution | [Tests](#ced-testing), [packaging](#ced-packaging-and-release) |
| CED with CEE/CEF and the term picker | [Embedding](#ced-embedding-it), [sibling integration](#ced-running-it-with-its-siblings) |
| Main browser applications and local stack | [Backend runbook](BACKEND-RUNBOOK.md), [production deployment](PROD-DEPLOY-RUNBOOK.md), [Docker operation](DOCKER-RUNBOOK.md) |
| Public npmjs releases | [Npmjs release runbook](NPMJS-RELEASE-RUNBOOK.md) |
| Term-picker operation | [Versioning runbook](TERMINOLOGY-RUNBOOK.md) |
| What a host serves against its components | [Component staleness](#component-staleness) |
| Page load and interaction performance | [Paired standalone checks](#paired-standalone-performance-checks), [full-stack reporting suite](#reporting-only-performance-suite) |
| How each component measures against WCAG 2.2 | [Accessibility conformance](#accessibility-conformance) |
| Inspect shared styling and validation contracts | [Surface inventory](#surface-inventory-and-token-coverage), [text policies](#shared-text-policies-in-browser-consumers) |

<a id="component-staleness"></a>

## Component Staleness

A component change reaches a host only after the host resolves and serves the new package.
A passing host suite alone does not prove that its component is current.

```shell
cedarcli check components            # report findings
cedarcli check components --strict   # also fail on advisory freshness findings
cedarcli check components --all      # show every comparison
```

The check compares source commits, locked package bytes and the custom elements the host creates.

| Finding | Default result |
| --- | --- |
| Served bytes inconsistent with the lock, an element absent from locked bundles, or a pin unexplained by source history | Failure |
| Host behind a published component, explicit local bundle override, or version without a recoverable source commit | Advisory; fails with `--strict` |

Train and release preflights use the default severity. They exclude local staged overrides because
both build isolated copies from locks. Use strict checks for a served payload, and the reactor's
source/package/runtime evidence for current-development acceptance.

### Advancing a Pin

For a local snapshot build, run `cedarcli build frontends` directly (or `cedarcli test frontends`
for the source build and checks). Both use current working-tree components automatically,
including uncommitted changes. They require no commit, push, CI publication or manual pin update.
The registry workflow below is for recording dependencies that standalone installs will use.

npm consumers keep exact immutable versions in manifests and lockfiles; `npm ci` does not follow a
moving dist-tag. To advance tracked registry pins, use [Recording a Pin](#recording-a-pin).
The local reactor instead wires packages built from current sources into isolated consumers,
leaving tracked pins unchanged. Both routes must verify the installed and served bytes.

The token inventory also names optional local checkouts under `workspaceConsumers`.
Only a matching private npm package that lists the dependency in `cedarWorkspacePins`
participates in registry pin updates. The standard publication command updates its
manifest and lock in isolation with scripts disabled. Review the plan before applying
or pushing it. An absent checkout has no effect. These tools are outside the frontend
reactor, build trains and deployments. A pin without a matching registration remains
an error in `cedarcli check components`.

### The Reactor

**Mandatory: a frontend reactor build and every development E2E acceptance run must use packages
built from the current development sources of ALL CEDAR components in every consumer. No component is exempt.**
This includes the TypeScript model library, design tokens, CEE/CEF, CED/CEFD and CETP, their
transitive CEDAR dependencies, and any components added later. It applies to all hosts, including
the combined editor, Workspace, Designer, OpenView, Bridging and the component demos.

“Latest development” means the current development sources, including the edits under test,
built together in dependency order. Ordinary local builds do not fetch or switch branches. If the
request explicitly includes updating from remote development heads, do that while preserving local
work before the build; do not make it a prerequisite for testing local edits. A registry
`dev` tag, a version containing `dev`, a matching pair of displayed versions, or a healthy process
does not prove freshness. The selected package must match the current source fingerprint, and
every installed and served copy must match that selected artifact.

The local reactor selects immutable local artifact hashes and records resolved dependency locks,
leaving tracked registry pins unchanged. **Every** consumer must resolve and serve that fresh
selection. Registry publication is a separate delivery workflow. An old
checked-in pin must never determine the component used by a development E2E run.

**Fail closed on stale, missing or unverified components.** Do not restore old pins or an old
`.reactor/runtime.json`, remove the active selection, substitute a stable release, disable a
freshness/integration gate, or skip a failing component to obtain a green build or smoke result.
After a failure, the previous runtime may remain available for diagnosis; it cannot be accepted
as the latest development build. Fix the failure, rebuild affected consumers, redeploy and verify
the complete selection before rerunning all smoke tiers.

`cedarcli test e2e` does not itself rebuild the frontend dependency graph or establish that all
components came from the latest sources. A standalone passing smoke result is therefore
insufficient. First complete `cedarcli build frontends`, which includes deployment and smoke,
or reuse its verified runtime only while all relevant source fingerprints, resolved pins and
served artifacts still match. If sources change, rebuild before accepting another E2E run.
Retain the reactor build record and runtime selection alongside the smoke report so freshness
and test success can both be checked. These requirements also apply to direct `ops/e2e` commands.

**“Full frontend reactor” means `cedarcli build frontends`.** The agreed completion contract is:

1. Build all frontend libraries, embeddable components and browser applications from their
   current local sources in dependency order, including the working-tree changes being tested.
2. Make every downstream consumer use the components produced by that build. This is the
   development equivalent of Maven SNAPSHOT resolution. The CLI builds and wires local packages
   automatically, including for narrow frontend targets. No registry publication, manual pin
   change, Git action or follow-up approval is needed.
3. Run the applicable component, integration and visual regression checks, or reuse a result
   that passed for exactly the same inputs. Review intentional visual changes before updating
   baselines; do not accept failed screenshots automatically.
4. Redeploy all local frontends, verify the bundles actually served match the selected build,
   and run the whole-stack smoke tests. Preserve that selection across restarts and dependency
   reinstalls so old pins cannot silently restore an earlier component.
5. Report completion only when the full sequence passes. Identify any unfinished stage precisely;
   compilation alone does not fulfill a request for a full frontend reactor.

After the smoke passes, the build captures UI review evidence if the Designer, Workspace, CEE, CED,
the term picker, OpenView or the design tokens changed since the last complete capture. The packet
lands under `$CEDAR_HOME/.cedar/reports/ui-review/automatic/`, which keeps the five most recent,
and waits there for an independent review. The capture never fails the build: an incomplete packet
is reported with its path, and the next build tries again. `--no-ui-review` skips the step. A
capture is evidence, not a review, so it neither accepts nor rejects the interface.

The frontend build guard checks the frontend source repositories and CLI tooling. Within
`cedar-development`, it checks `bin/`, `ops/build/frontend-train.json`, `ops/runtime/cedar-services.sh`
and `ops/runtime/frontend_reactor_runtime.py`:
profiles and frontend build/runtime configuration. Concurrent edits or commits to backend audits,
repairs and documentation do not invalidate a frontend build. A guard failure means tracked inputs
changed during the run; it does not establish that the build itself changed them.

This contract does not require a release, a production deployment, or a Git commit/push.
Registry delivery and release-version changes have their own workflows. Commit/push remains
subject to the user’s instruction.

Before anything else, the command brings the backend to the code it should serve, because the
whole-stack smoke at the end refuses a stale backend. `cedarcli build java` installs new service
jars without restarting a service, so a reactor started straight after it would otherwise build and
verify for half an hour and then refuse at its smoke. A microservice whose process predates its jar
is restarted. When Keycloak runs an event listener other than develop's, the command installs the
built listener, restarts Keycloak, waits for its CEDAR realm to answer and then restarts every
microservice, in the order `cedarcli release follow-through` uses. These restarts need the local
stack. When another process holds it, the command restarts nothing and stops at once, naming the
stale services. The command also stops within seconds, before it restarts anything, when the
backend shows a finding no restart repairs, such as a jar built from a commit other than its
repository's head or a service that is down, and names the commands that repair it. A service that is still starting is left to the smoke's own wait. When a
passing smoke record already covers the current heads, the smoke will not run, so the command still
restarts what is stale but refuses nothing. `cedarcli test frontends` neither checks nor restarts
the backend.

After that, and still before it builds anything, the command runs the strict design-token style
policy over every token consumer's checkout. Consumers in the reactor resolve the vocabulary from the local token
source: a token added there need not be published and pinned before consumers can build with it.
The report retains registry-pin findings separately; standalone `cedarcli check design-tokens --strict`
and CI still validate those pins. Missing declarations, mismatched locks, style violations and
missing/stale baselines still fail. Vendored copies such as MCP keep their byte and pin checks.
The subsequent producer/consumer build and runtime verification prove the selected package bytes.
`cedarcli build all` runs the same source-aware preflight unless `--skip-tests` is given.

Deployment refreshes a live frontend's dependencies when they are absent or older than its
lockfile, then installs the selected local reactor components. Isolated verification does not
populate those live `node_modules` trees, so this also handles a first deployment without a
separate npm command or approval. Unchanged installed dependencies are retained.

A repository whose inputs match an earlier passing result is not verified again. Each passing
repository leaves a record in `.reactor/results/`, keyed by source contents, exact commands,
resolved CEDAR package bytes, integration bundles, Node/npm/platform, installed Playwright
container image identities, relevant environment and reactor tooling. CLI runtime sources and
frontend inputs in `cedar-development` count; CLI tests, documentation and separately executed
smoke/search gates do not. Ignored local `.env*` and `.npmrc` configuration also counts.
Worker allocations, scratch paths and time do not. Environment values are stored as hashes.
The hit is checked before copying source or installing dependencies. A component package must
still exist and match its SHA-256. Reused build evidence retains the manifests and resolved locks
from the actual earlier install, including sibling browser packages; it does not substitute the
checkout's development lock.

Task records under `.reactor/task-results/` handle edits within a repository. CEE, CED, the model,
Workspace, Monitoring, Bridging and OpenView have explicit build/check boundaries. Their keys
include applicable source groups, actual resolved locks, runtime/tooling and, for browser checks,
the built bundles they consume. Builds retain their declared outputs in checksummed archives;
a hit verifies and restores those outputs into the disposable copy before dependent checks run.
Missing or malformed records, missing outputs and damaged archives cause execution again.
Successful stage logs are retained beside the records. Reports print each reused task or gate
stage, its key and original pass time.
The JavaScript gate bounds each optional cache subprocess to one minute. A timeout is reported
as unavailable cache evidence: the executed check keeps its actual result, and the build continues.
It never turns a failed check into a pass or saves an incomplete cache entry as passing evidence.

A unit specification edit in Workspace reuses its production build and browser result. A browser
specification edit keeps the build and unit result, then runs the browser suite. Shared fixtures,
configuration, scripts and ordinary production sources remain conservative inputs. CED's own
build-provenance rules still apply. Source edits that affect runtime behavior rerun relevant
verification; this is not individual-test selection. Other frontend repositories retain whole
repository reuse until their outputs and task boundaries are declared. Installs still use private
`node_modules` with the shared npm download cache. Workspace's disposable copies omit old staged
hashed bundles, leaving the live checkout intact. CEE's second identical packaging step reuses the
first verified package when its inputs have not changed.

A browser success that required retries is not saved as reusable task or repository evidence.
Completed tasks stay private until the repository source guard passes, so editing a checkout while
it builds cannot publish new stage results from the invalidated run. A failed later check can still
leave earlier clean stages reusable when the source guard passes. Stage candidates from a cancelled
build are discarded with its workspace. `.reactor/stage-results/` is the older, conservative
failure-resume store; new declared tasks use `.reactor/task-results/`.

For the edit/test loop, use `cedarcli test frontends`. It builds current local sources, runs the
same component/application checks and conditional consumer-demo gate, and reuses matching evidence.
It does not activate a runtime, restart applications or record a whole-stack smoke pass.
`cedarcli build frontends` retains the full deployment and acceptance contract. A compilation
failure leaves the previous runtime selection intact; a deployment or smoke failure leaves the
new selection available for diagnosis and does not report completion.

Both commands accept `--no-reuse` to execute every repository and stage again. That option disables
both reading and writing passing-result caches; it still records the build graph and command
timings. After changing an external input such as a Java conformance JAR, a subsequent normal run
must populate the new cache entry before another unchanged run can reuse it. To discard local
verification evidence, remove `.reactor/results/`, `.reactor/task-results/` and
`.reactor/stage-results/`; missing evidence is rebuilt automatically. Concurrency options follow
`test frontends` and precede `frontends` under `build`. Development still consumes the latest local
sources automatically; caching does not change SNAPSHOT resolution or release requirements.

All eight modern frontend suites run without retries. Workspace Firefox retains failure traces
by default, including action timings, DOM snapshots and network records, but omitting the screenshot
filmstrip and source copies. Passing traces are discarded. The other engines and suites keep full
failure traces opt-in. For full first-attempt diagnosis, run
`CEDAR_TEST_TRACE=on cedarcli test frontends` or set that variable on the owning npm visual command.
Screenshots retain zero allowed differing pixels and a 0.02 color threshold.
Workspace and CEE Chromium projects disable partial rasterization (`--disable-partial-raster`): each
changed tile is painted completely. Reusing partially painted tiles can retain stray pixels after
selection clears the information panel, even when the DOM and consecutive screenshots are stable.
Keep this browser setting when updating Playwright; it requires no application CSS or baseline change.

Whole-command timing reports live under `.cedar/build-reports/frontend-runs/`, separately from
the dependency graph reports. They record preflight, build/checks, consumer demos, deployment,
served-bundle verification and whole-stack smoke, including a failing phase. Gate stage timings
also record granted workers and seconds waiting once a stage is queued, so worker
contention is visible separately from execution. A graph-only timing is not a complete reactor time.

An isolated build runs an install once more when npm drops an optional dependency. npm drops
one whose download or install fails, records the drop only in its debug log, and leaves the
partial package on disk until the install scripts have run. A platform binary truncated by a
failed download then fails esbuild's postinstall with `Unknown system error -88`, or rolldown
reports `Cannot find native binding` once the build loads it. A second drop fails the install
and names the package, even when npm itself reports success. The debug log names the dropped
package but not the error behind the drop. In the build report, each install run in which npm
dropped a package carries `droppedOptionalDependencies`, and the run after it shows whether
installing again recovered.

Before a failed isolated frontend build is cleaned up, the CLI retains its command log,
npm's debug logs, and available `test-results`, `playwright-report`, `surefire-reports`,
`failsafe-reports`, and `coverage` files under
`$CEDAR_HOME/.cedar/build-reports/failures/`. The failure prints the exact directory.
npm writes its debug logs into a directory the build owns, outside the copied repository, and a
bundle keeps them under `npm-logs/`. The command log and the task cache's configuration and
pending results also stay outside the copy, in the build's `build-state/` directory. A check that
reads the whole copy, such as `prettier --check .`, therefore reads only the repository's files.
Each bundle is capped at 250 MiB of copied files;
`manifest.json` lists retained files and files omitted for size. Within the cap, named
Playwright traces, screenshots and error contexts are copied before temporary recordings, so the
cap cannot discard the failure's own evidence. Dependencies, Git metadata and symlinks are
excluded.
Successful builds do not retain these diagnostic copies. Remove old bundles when no
longer needed; the cap is per failure, not a total retention quota.

`cedarcli build diagnostics` previews age/size retention (14 days and 1024 MiB by
default). Set `--days` and `--max-mib` to choose a policy; add `--apply` to delete
the selected bundles. Only completed bundles carrying the CLI's diagnostic marker
are eligible. Older unmarked reports, interrupted captures, unrelated directories and
symlinks are preserved. A preview does not delete anything or alter release evidence.

For a compile-only estate build, `cedarcli build all --skip-tests` skips both Java
and frontend verification suites while retaining dependency-ordered frontend builds.
It does not claim full reactor verification or run the frontend deployment/smoke sequence.
`cedarcli build frontends` always retains its verification and completion contract.

The TypeScript model's reactor checks read the corpus vendored inside its isolated
checkout. Their child-process `CEDAR_HOME` points there, so a server's `/srv/cedar`
does not redirect those checks to an absent or stale sibling `cedar-test-artifacts`.
The Java-defaults parity check also needs Java implementation declarations. The reactor snapshots
`cedar-artifact-library/src/main/java/org/metadatacenter/artifacts/model/core` beside that vendored
corpus, records its content digest as a test dependency, and rejects sources changing during the
build. Changing those declarations invalidates a reused model verification result; the corpus
location remains unchanged.

#### Bounded parallel builds and test gates

The Angular, React and Ember CEE consumer demos are a separate conditional gate,
not ordinary reactor applications. `cedarcli build frontends` (and test-enabled
`build all`) omits their installs/builds from the main graph, then checks all three
against the exact CEE tarball just built when their embedding inputs have changed.
The first run also checks them. A successful fingerprint under `.cedar/cee-demos/`
covers CEE's public declarations, custom-element registration/bootstrap, host wrappers
and configuration, packaging scripts/manifests, every declared CEE consumer manifest
and lock, and demo sources/tooling. Internal field-rendering changes alone do not
invalidate it. Missing, corrupt or failed evidence never suppresses a check.
Failures stop completion before runtime activation. Deployment, served-byte checks
and whole-stack smoke remain required.

Force all three demos with `cedarcli test cee-demos`. By default this verifies their
checked-out pins. To test a release candidate, use
`cedarcli test cee-demos --cee-package /absolute/path/to/staged-package-or.tgz`.
Both modes lint, integration-test and production-build all three in disposable copies;
candidate pins/locks are rewritten only in those copies. The explicit command always
runs, even when a matching local check exists. Consumer-demo CI checks its pins on
push/PR; CEE CI checks every newly staged candidate, including release-preparation
PRs, before dev publication. Build trains and platform release verification retain
all three demo surfaces. Before publishing a public CEE release, explicitly test
the final staged package as described in the npmjs release runbook.

The demo gate reserves one allocation from the shared host pool, divides it between at most
three concurrent framework builds, then gives the allocation to one Playwright matrix over their
production output. A twelve-worker allocation means three builds with four workers each, followed
by up to twelve browser workers. Angular, React and Ember each run three consumer contracts in
Chromium, Firefox and WebKit: object inputs/configured rendering, change-event and serialized-value
agreement, and a fresh mount after navigation. All 27 cases must pass without skips or retries.
The gate checks the report's nine framework/engine projects before recording success. A forced
failure removes previous passing evidence. Browser sources and lockfile plus Node/npm/platform
identity participate in reuse; scheduling changes do not. Command logs, per-stage timings, browser
results and failure traces remain under `.cedar/cee-demos/runs/`, outside the disposable copies.
Consumer CI runs all three engines per framework; CEE candidate CI runs the complete matrix.

On the 16-core macOS workstation, the pinned-package gate took 42.2 seconds and the local
reactor-candidate gate took 37.7 seconds (2026-11-13, warm npm/browser caches, twelve workers).
Both passed all 27 browser cases on the first attempt; the browser stage took 7.8–7.9 seconds.
Unchanged candidate reuse took 0.38 seconds. Swap usage did not increase in either full run.
These are complete demo-gate wall times, including installs, framework checks and production
builds; they are not estimates for a cold CI runner.

In GitHub Actions on 2026-11-13, the consumer repository's three concurrent jobs took 94–141
seconds, including 51–68 seconds installing browser tools/engines and 17–19 seconds exercising
each framework in all three engines. CEE's complete candidate-consumer job took 154 seconds,
versus 98 seconds before the browser gate. It remained below the existing visual suite's critical
path: in the preceding passing CEE run, visual shard 1 took 803 seconds while the other three took
363–533 seconds. See the [consumer run](https://github.com/metadatacenter/cedar-component-demo/actions/runs/43385904749),
[CEE candidate run](https://github.com/metadatacenter/cedar-embeddable-editor/actions/runs/43385934102)
and [preceding CEE run](https://github.com/metadatacenter/cedar-embeddable-editor/actions/runs/43340276452).

On hosts with at least 16 logical cores, `cedarcli build frontends` defaults to three
repository jobs and twelve workers per repository, the same as
`cedarcli build --jobs 3 --workers 12 frontends`. The shared pool still bounds total workers
to the host CPU count. Smaller hosts retain two jobs and half their cores (up to eight)
per repository. The full reactor uses four REST smoke workers with the twelve-worker budget. With reuse, most builds run only the
repositories that changed, and a repository running on its own gains most from more workers.
Measured on 2026-10-24 UTC on the 16-core M4 Max with 64 GB RAM, using the 3/12 defaults
and a warm npm download cache. These are whole `test frontends` command timings, including
input guards and the conditional demo gate; deployment and whole-stack smoke are outside this scope.

| Edit/run | Before or control | Task/output caching | Savings |
| --- | --- | --- | --- |
| Nothing changed | 32.8 s | 21.8 s | 34% |
| Workspace unit specification only | 101.9 s | 36.4 s | 64% |
| Workspace browser specification only | 101.9 s | 88.9 s | 13% |
| Workspace production source | 101.9 s | 98.9 s | All checks correctly rerun; normal timing variation |

The Workspace control disables only its task cache; the unchanged comparison uses the earlier cache
implementation. Unit edits rerun units while reusing the build and browser checks; browser edits
rerun browser checks; production edits rerun all three. These are
single workstation measurements, not a deployment/E2E speedup claim. Full cold verification in the
same investigation took roughly 8–10 minutes. Evidence is retained under
`.cedar/build-reports/frontend-runs/`, including `20261024T084129Z-0092f32b.json` (control),
`20261024T084246Z-8c35726e.json` (unit), `20261024T084443Z-f945dcd8.json` (browser), and
`20261024T084730Z-3ddd3320.json` (production source). Use the current command's timing report for
capacity planning; older scheduling and pre-cache measurements used different verification inputs.

`cedarcli build --jobs 2 --workers 2 frontends` runs at most two isolated frontend
repositories at once, with two workers per repository. The defaults above choose 3/12 on
the 16-core workstation; 2/2 is an explicit lower-resource override. Put
build options before the target; `--jobs 1 --workers 1` provides a serial comparison.
The scheduler reads dependencies from nested package manifests (including npm aliases)
and the inventory's integration bundle inputs. A consumer waits for its current-source
producers' immutable local artifacts. Other build commands remain exclusive barriers, and
deployment and the smoke tiers run after all frontend checks pass. A failed producer blocks
its consumers, including in continue mode.

Every frontend build on the machine shares one pool of workers, as many as the host has cores, so
concurrent builds started by different sessions share it as well. `--workers` caps what one
repository uses, and the pool caps what every build uses together, so a third job or a second
build fills idle cores without oversubscribing busy ones. A command takes its workers from the pool
when it starts and returns them when it ends. An npm script asks for the repository's whole budget,
and an install or a browser download asks for one. The model library's, CEE's and CED's gate
scripts take workers stage by stage instead. Requests are served in the order they arrive, and
each starts once at least half of what it asked for is free, so a stage that needs several workers
is never overtaken by smaller ones. The log names any command or stage that started with fewer
workers than it asked for.

The pool is the directory `$CEDAR_HOME/.cedar/worker-pool`, named to each command in
`CEDAR_WORKER_POOL`. It holds a `size`, one `slot-<n>` subdirectory per worker in use and a `queue`
of waiting requests. Each slot and request records its process and the boot that process started
in. It is taken back once that process has exited, once the machine has restarted, or after twelve
hours, longer than any command holds a slot. A pool found idle with another size, as after moving
an estate to a new machine, takes the host's core count. Removing the directory while no build
runs resets it.

Plain Playwright and `npm --prefix browser test` invocations do not acquire reactor worker leases.
Use `cedarcli test frontends` for bulk verification across sessions. Keep focused direct runs within
the workers left free on the host, and run timing comparisons without another uncoordinated browser
suite. A reactor staying within its own pool does not bound processes a separate runner starts.

A surface in `frontend-train.json` may declare a `package` phase between `setup` and
`verify`: the commands that build and stage what it publishes. The model library and CEE
declare one. When that phase passes, the reactor stores the artifact and starts the
consumers waiting for it, while the producer's own checks continue in the same job slot.
Such an artifact is offered only to the consumers in this build. When the producer's checks
pass, its package is packed again and must match the stored artifact byte for byte. Only
then is it advertised in `.reactor/refs/`, and a consumer built on it is advertised only
after that. If the producer's checks fail, its waiting consumers are blocked, any already
running finish, the build fails, and nothing built on that artifact is advertised. Trains
and every other runner of a surface's commands run setup, the package phase and verify in
that order. Each task in the build report carries a `timeline`: the seconds into the build
at which it started, packaged and passed or failed.

The CEE gate overlaps independent build, domain, unit, lint and type-check stages within
`CEDAR_TEST_WORKERS`. The Angular build and coordinator tests remain ordered because they
share a cache. The domain harness has its own Vite cache and `harness/coverage/`
reports, so it cannot clear another tier's output. Visual checks follow those stages; packaging follows the visual gate.
The reactor builds, bundles and stages CEE's package first, as its package phase, and then
runs `test:ci:prebuilt` against those built bytes.
`test:ci`, `test:ci:prebuilt` and `test:ci:nonvisual:prebuilt` retain their original checks.
Direct npm gate invocations use the same CPU-based worker default. Each stage prints its elapsed time.

The model's `test:ci` gate overlaps lint, types, coverage, YAML parity, JSON parity,
default-value parity and the packaged-consumer smoke. Default-value parity reads the Java
artifact library's sources from `$CEDAR_HOME/cedar-artifact-library` where `CEDAR_HOME` is
set, and from the sibling checkout otherwise, so the gate fails where neither exists. Jest receives most of the worker budget rather
than being forced into `--runInBand`; pretest fixture generation still completes
once before any of the checks start (parity reads the same generated module). Each parity invocation owns its temporary output tree,
and only packaging writes `dist/`. In the reactor, `npm run build` first produces the package
its consumers receive. The gate's packaging stage rebuilds `dist/`, and that rebuild must
match the package already given out byte for byte.

The designer's `test:ci` overlaps unit, lint, formatting, types, import-boundary, packaging and
conformance checks. Its Angular unit tests and distribution build remain ordered because they
share a cache. The unit stage, in the gate and in CI, is `npm run test:unit:ci`: the unit tests
with coverage of `src/app`, spec files, `.testing.ts` helpers and the development host left out.
`angular.json` holds the floors they must clear, each a whole number just under what the suite
measured on 2026-11-15: statements 82%, branches 76%, functions 83% and lines 84%. A change that
lowers one below its floor fails the stage.
The short container pixel gate then takes two workers when the budget is at least six, one
otherwise. After it passes, the browser suite receives the full worker budget. Playwright fixes
its worker count at startup: the earlier simultaneous split left two workers unused for most of
the expanded browser suite. Cached pixel evidence still releases the browser stage, and a pixel
failure prevents it from starting. CEE gives its domain/unit tiers two workers each when the
budget permits, and fixture opening waits for finite animations instead of an unconditional
300 ms delay. No screenshot tolerance, baseline, browser project or integration input is removed.

The designer's complete functional gate runs Chromium, Firefox and WebKit; the shared recipe
installs all three. Workspace builds before running its whole three-engine browser suite and
original Chromium pixel baselines in the pinned container. OpenView builds before its hermetic
three-engine surface checks. These checks run in the reactor and train as well as each application's CI. CED, CETP and Workspace use the
same 0.02 per-pixel colour threshold as CEE, with zero differing pixels allowed.

The CLI passes the worker budget into Angular builds and the component browser suites.
CEE's Vitest suites also honor it. The component gates pass `VITEST_MAX_WORKERS`
explicitly into Angular's Vitest runner as well as bounding Angular build workers.
Container browser dependencies use private anonymous volumes removed with
`--rm`, so concurrent reactor copies cannot race through `npm ci`. Reports and generated
fixtures stay in each isolated copy. This does not make two runs against the same checkout
safe: use separate reactor copies for concurrent runs. The browser image, architecture,
snapshot tolerances and baseline files are unchanged.

Every actual CLI build writes command durations, task dependency edges and exit codes to
`.cedar/build-reports/<timestamp>-<id>.json`, including failed/interrupted runs. Independent
running jobs drain after a test failure; Ctrl-C cancels owned subprocess groups. Increase
one concurrency setting at a time and compare elapsed times and failures before increasing
both. The shared pool bounds the workers running at once, so a larger `--jobs` no longer
multiplies them.

On a 16-core M4 with 64 GB RAM (2026-09-24), `--jobs 2 --workers 8` completed the
full frontend build and test gates in 320.8 seconds, before deployment and whole-stack
smoke. CEE's gate took 123.2 seconds, including 645 passing visual/browser checks.
These are measured elapsed times; no serial frontend comparison was recorded.

A subsequent component comparison on that machine used isolated copies with
installed dependencies, the same source/dependency inputs on both sides, and no
baseline updates. Before used eight workers and the older gate scheduling:

| Complete component gate | Before | New gate, 8 workers | New gate, 12 workers |
| --- | ---: | ---: | ---: |
| TypeScript model (all six checks) | 39.2 s | 20.0 s | 21.4 s |
| CEE (including visual and packaging) | 130.5 s | 103.3 s | 88.2 s |
| Designer (including browser integration) | 88.0 s | 78.4 s | 59.4 s |

The model comparison used committed source because unrelated working-tree model
changes failed the initial baseline. Its unchanged 3,529-test coverage suite also
passed with Jest's cache disabled: 26.2 s serial, 11.0 s at four workers, 10.3 s at
eight. CEE retained all 645 browser/visual checks; the designer retained 368 browser
checks and its existing one skip, with its separate 15-baseline visual gate passing.
The designer browser stage alone measured 64.5 s at eight workers, 45.6 s at twelve,
and 42.7 s at sixteen, so twelve captured most of the available gain.

These are component timings, not a full-reactor before/after result: dependency
installation, deployment and whole-stack smoke are outside the comparison, and
build/transform caches were warm except in the explicitly uncached Jest sweep.
Twelve is therefore the setting for this M4, and eight remains the portable default.
Preserve all gates when comparing.

After aligning designer expectations with the model's derived-title policy, the
current-source reactor at two jobs and twelve workers passed in 332.2 seconds for
builds and test gates, or 612.1 seconds including local deployment, served-component
verification and both smoke tiers. REST smoke passed 1,063 assertions in 81.4 seconds;
browser smoke also passed. This successful total uses newer sources than the component
comparison above and is not a controlled end-to-end speedup measurement.

#### Current artifact transport

`cedarcli build java` never consults a pin: it builds the repositories in dependency order,
installing each into `~/.m2`, so every consumer compiles against the sibling that came out of the
working tree a moment earlier. `cedarcli build frontends` now does the same, with no flag to ask
for it, because the pinned build belongs to the train rather than to a developer command.

npm has no moving coordinate to borrow, so each CEDAR dependency is rewritten to a local path in
the copy being built. That path is the sibling's published package, which is not its checkout: the
model library builds a `dist/` whose package.json is `package-dist.json`, CEE and the two Web
Components stage under `dist-npm/`, and the design tokens publish their root. Each repository
declares which it is. After it builds, `npm pack --ignore-scripts` packages that output using
npm's published file selection. The tarball is stored under its SHA-256 in
`$CEDAR_HOME/.reactor/artifacts`, with an atomically updated reference under `refs/`.
Consumers install the immutable tarball; they do not link to a shared directory or rerun a
producer's `prepare` script. Missing or invalid package output and packing or storage failures
fail the producer task.

`npm ci` becomes `npm install` for the same build, since a rewritten manifest no longer matches the
lock, and the resolved manifests and locks are retained as evidence before the copy is discarded. A development build is therefore not
lockfile-reproducible, which is why the pinned build stays the release path.

Every development frontend plan starts with an empty package selection and supplies its own
producers' outputs, including results reused for identical source and dependency fingerprints.
Narrow selectors (`build this`, `split-frontends` and `server-frontends` without `--server-payload`)
automatically include their transitive local producers. Missing source, an unregistered CEDAR
producer or a failed producer stops the build; neither an older local reference nor a registry pin
is a fallback. There is no development option to select registry pins instead. Third-party
dependencies retain their declared constraints. Concurrent builds cannot change another build's
selection or installed bytes. Old directory entries from the earlier store format are
ignored; rebuilding the producers populates the tarball store. Keep immutable artifacts while
builds are active; removing the whole `.reactor` cache is safe when no build is using it.

`ops/build/frontend-train.json` owns the shared `surfaces` inventory: source directories,
reactor identities, setup and verification commands, release build commands, and
integration bundle inputs. The reactor, npm train and release preparation read those
recipes. Every declared producer and consumer must have verification commands or an
explicit `verificationExemption`; missing coverage fails preflight. Add new surfaces
there alongside their dependency wiring, rather than editing separate gate lists.

A successful `cedarcli build frontends` records its exact component selection in
`.reactor/runtime.json`. Local `cedarcli native start|restart` in the develop profile installs
those tarballs with `npm install --no-save` before starting each frontend, retaining the
application lock for other dependencies. Existing verified installs are reused. A failed full
build leaves the previous selection intact, and concurrent producer refs cannot change a
completed selection. The runtime checker verifies the selected tarball hash, install provenance
and served bytes, so no publication is needed for local smoke tests.

An npm hidden lock can name the selected tarball while installed package bytes still belong to
an older build. The runtime installer compares the actual package files and removes only a
selected package proved stale before reinstalling it; otherwise npm can report an up-to-date
installation and retain the mismatch. Verification remains read-only and refuses that state.

The compilation stage leaves running frontends alone; after compilation and component checks,
`build frontends` restarts them to serve the selected build. Its local-tarball transport
does not publish to a registry or modify tracked manifests or locks: the build rewrite happens
in the throwaway copy. Registry publication and tracked pin updates are separate delivery work.
An explicitly selected server payload builds in place
and still installs its locks, and the train resolves exact Nexus aliases in its own checkouts, so
neither sees the reactor.

Because development no longer exercises the locks, the pinned composition is checked elsewhere:
each repository's CI runs `npm ci` on every push, and `cedarcli check components` with the release
and train preflights judge the composition. The isolated compilation stage proves the sources compose. Completing the local reactor
contract also requires runtime verification and smoke; release and train gates still verify
the separately pinned shipping composition.

#### Reading reactor evidence

`cedarcli check design-tokens --runtime --strict` combines source adoption with a
read-only comparison of token sources and consumers against the selected reactor.
It verifies the build-record digest, selected artifact hashes, dependency edges and
current source fingerprints, including uncommitted inputs. `--json` includes a
separate `runtime` result; `--repo` narrows consumers while still checking tokens.
Missing, corrupt or stale evidence fails with `--strict`. It does not contact a
deployment or replace the build's served-byte verification and smoke. Source-only
CI omits `--runtime`; the flag cannot be combined with baseline/helper writes.

`.reactor/runtime.json` names the selected package hashes and its `build` record under
`.reactor/builds/<SHA256>.json`. That immutable record contains each built source's Git revision,
fingerprint of tracked and nonignored source files (including uncommitted changes), executed
commands, local dependency edges, integration-test sibling hashes, and resolved manifests and locks.
All source fingerprints are captured before the first task, checked before each copy is built, and
checked again when the graph is recorded. The disposable copy holds exactly the files the
fingerprint covers, so an ignored file in the checkout, such as a `dist/` an earlier local build
left, never reaches the build. The copy is fingerprinted as soon as it is made and must match the
recorded fingerprint, since an edit made after the first check and reverted before the last would
otherwise be built and recorded under the original source. Package version labels are
not source identities: a package compiled today can retain an older development version string.
Use the source fingerprint and artifact hash to identify what was built.

The train never searches this machine for a previous reactor. It captures committed sources and
builds its own graph, publishing immutable packages before wiring their consumers. A local reactor
can therefore test uncommitted work, but a train requires committed, pushed sources and smoke
evidence for those commits. Finish controller changes and runbook updates before the final smoke
and train capture; moving a captured head invalidates release eligibility.

A fresh model can expose failures hidden by an older checked-in pin. In particular, the model's
empty-string description default requires new designer child deployments to use the built
child's effective schema description rather than assuming an absent value is always null. Otherwise YAML restores `""` where JSON omitted the override, and the
designer's loss-detection guard refuses valid exports. Preserve the loss-detection guard and align
the producer/consumer default; do not bypass the gate or restore an older library to make it green.

The designer's browser suite conditionally enables real-sibling tests through `CEF_BUNDLE` and
`PICKER_BUNDLE`. The reactor supplies both from its selected immutable packages and records their
hashes. A test suite passing with these inputs absent does not prove the CEE/picker/designer
integration, because those cases are ignored or skipped.
Keep the extracted test bundles beside the isolated checkout, outside its source tree. Tailwind
scans local JavaScript: placing them inside the designer added 1,772 bytes of sibling-only CSS and
tripped its raw bundle limit. Moving the test inputs out restored the original output without
raising either size budget.

CEE's container visual gate mounts the local reactor artifact directory read-only at its original
absolute path. Without that mount, the host can install a `file:` dependency while the container
cannot resolve the same generated lock. The mount exposes only immutable tarballs.

### Recording a Pin

This updates checked-in registry dependencies. It is not a prerequisite for a local snapshot build.
The commit/CI requirements in this section apply to this publication command only.

```shell
cedarcli publish components                # report what would move
cedarcli publish components --apply        # publish, repoint, re-stage
cedarcli publish components --component ced
cedarcli publish components --apply --push --settle   # after a release: every pass, committed
```

Each component is declared in `cedar-development/ops/build/frontend-train.json` under `components`. A
declaration names the repository, the published package, the package it stages, the command that
builds it, and every consumer whose pin follows it. The design tokens publish from their checkout
root and declare `"."`; the term picker and the designer stage under `dist-npm/`. A published
component is built from its checkout and named after its pushed `develop` head, so the checkout must
stand at that head. One left on another branch, or whose `develop` is not pushed, is held back with
the reason in the report.

A component that something else publishes is followed instead: `publish components` never builds
or publishes it, and only its declared pins move. The model library and CEE are the two. Each one's
CI publishes a development package from every push to `develop` and names it
`<base>-dev.<date>.<sha7>` after the commit it built, so the command derives that name from the
component's `develop` head and asks Nexus whether it holds the package. The model library is
declared under `components` with `publishedBy` and `followsHead`, and its consumers are CEE and the
designer. A run that repoints CEE's model pin also repoints its visual suite's, which the
configuration records under `cee.additionalModelConsumers`. CEE's consumers are not declared under
`components`: they are the inventory a release pins the public CEE into, each frontend's
`ceeConsumer` and the `additionalCeeConsumers`, so the two lists cannot disagree. A declaration can
instead name a `reference` consumer whose pin gives the version to follow, and nothing uses that form
now.

A followed component's consumers take the package CI built from its pushed `origin/develop` head,
fetched when the command runs, as a Maven build takes the newest snapshot. Unpushed commits and
uncommitted edits in the local checkout do not hold them back, because a development build takes
those from the checkout. They stay where they are, and the plan says why, only while that head is a
release-preparation commit or names a package Nexus does not hold yet. A run that moves one of
the component's own pins, such as CEE's design tokens, skips
it, because its CI package predates that change: commit and push it, let its CI publish, and run the
command again. After a release, this is the only command that moves the consumers from the public
CEE to the newest development package. The build train publishes and wires its own model, CEE and
shared-component versions in disposable checkouts and changes no source checkout, so do not use this
command as evidence that a reactor's complete dependency graph was published.

Applying it derives the component's development version from its pushed `develop` head,
`<base>-dev.<commit date>.<head>`, and publishes it unless the registry already holds that version.
It writes the version into the component's manifest and lock only while it runs the dist command and
publishes the staged package under the `dev` tag, then restores both files. Nothing is left to
commit in the component itself: a committed stamp would be a new head, which the next run would
publish again. It then repoints each consumer's manifest, moves its lock, and re-stages its served
bundles. A component whose pins moved earlier in the same run is not published from a head that
lacks them: commit and push it, then run the command again. A consumer that names the published
package itself gets a plain version. One that knows the package by another name gets npm's alias
form, as every CEE consumer does: it names `cedar-embeddable-editor`, and the development package is
scoped.

When a development reactor is active, pin updates only change manifests and locks
(`npm install --package-lock-only --ignore-scripts`): they leave installed packages and served
bundles intact and skip consumer restaging. Publishing must not roll a running local frontend back
to its older registry pins. Component publication itself starts with `npm ci`, so it builds against
the declared dependencies even when a local reactor installation differs. Use `cedarcli build frontends` and the native frontend restart to activate a new development
composition; verify served
bundle identities again after any packaging or publication work.

Reporting is the default because an npm version once taken cannot be republished. Every repository it would write to must be clean in its tracked
files first, so the diffs left behind are its own. By default nothing is committed.

`--commit` commits each repository's moves, with a subject naming the pins it moved and a body
listing each package and version. A later pass amends the command's own commit while that commit is
unpushed, so a consumer takes one commit however many passes move it. `--push` commits and pushes.
`--settle`, which needs `--push`, runs the passes a release's aftermath takes. A pass that moves a
component's own pins pushes that component, waits up to thirty minutes for CI to publish what its
consumers follow, and passes again until nothing moves, at most four times. Consumers are pushed
after the last pass. After release 2.9.35 this took two passes, with CEE's CI publishing in
between.

Run the consumers' suites before committing what a run moved. A library change that passes its own
CI can still fail a consumer whose fixtures or size budgets it tightens, because a consumer's CI runs
only when the consumer is pushed. On 2026-10-26 a run moved every consumer to a model library that
refuses a field written on its own that says it is required, and CEE and the designer stayed red on
`develop` until their fixtures and size ceilings followed. `cedarcli test frontends` builds and tests
every consumer against the local sources, which are the commits the new pins name, so it settles
the question before anything is pushed.

The train captures the term picker and the designer, so a train's recorded source names their
`develop` heads and its preflight asks the same questions of them as of every other source
repository.

`cedarcli build frontends` builds both components with `npm ci && npm run dist`, which is what
makes it produce a bundle and a staged package rather than only installed dependencies. Measured on
a development workstation with the stack running, the dist runs cost 4s for the term picker and 6s
for the designer, against 5s each for the `npm ci` that precedes them either way. A cold
`.angular/cache` made no appreciable difference: these are web components of 435 kB and 1.37 MB, and
Angular's own build reports 1.6s and 3.2s.

The check reads the workspace rather than the repository registry, so a component counts
as one as soon as a sibling installs it.

## Browser Metadata Editing

Workspace and the combined Template Editor use CEE exclusively for creating and editing
metadata. Settings has no editor-selection toggle; older stored editor-selection preferences
are ignored. The split Template Designer hosts CED/CEFD for template, element and field
authoring, while metadata population is handled by CEE in Workspace. The legacy metadata widgets, pagination, spreadsheet
view and their supporting modules are no longer part of any of these applications.

The combined Template Editor's Permissions dialog reads its resource report, existing grants and
principal directory independently. Existing grant rows resolve their principal from the loaded
grant when the user/group directory has not arrived yet. Waiting for that unrelated directory
previously let an enabled role selection change on screen without sending its permissions PUT;
the faster graph-read path exposed it in the two-user smoke. The controller test holds the
directory response and verifies both user and group updates. The smoke uses an ordinary role
selection, allowing Playwright to wait for the control to be enabled, rather than forcing it.

## Modern Split Workspace

`cedar-workspace` serves a standalone Angular 22 application on `/`, `/dashboard`,
`/instances/create/:templateId`, `/instances/edit/:id`, `/profile`, `/settings`, `/groups`
and `/privacy`. These routes load no AngularJS; logout also runs in Angular without requiring a profile API response. Messaging has been removed;
its retired URL returns to the dashboard.

The Workspace uses shared design tokens, a table-only resource list, search, folder
navigation, collapsible side panels and Info/Version tabs. Category, latest-version and
type filters are intentionally absent. Artifact/folder menus use existing REST operations
and server capabilities; lifecycle actions come from resource reports, not listing summaries.

The Details tab names the artifact a resource was derived from, and an instance's template with its
version and status, and it says when a template has no instances or none the user can read. The
Version tab describes the selected artifact alone, and its Status line marks the latest version.
Below that the tab names the latest version, the next version and the previous versions, each as a
linked name with its version, status and a copy button. Publish and Create Draft check the version
as it is entered. They refuse anything below 0.0.1, and Create Draft also refuses anything not
later than the published version. Both confirm with Ok and close without a discard prompt. Create Draft asks only for the version and the
destination folder, and the draft keeps the published version's sharing. Returning from an editor
reselects the artifact it opened, through a `selected` parameter added to the dashboard address
without re-encoding the rest of it.

The metadata editor lists CEE's findings above the form. Errors refuse Save, and Save says
so when the pointer rests on it. Warnings, which are an unfilled requirement or a list short
of its minimum, leave Save available. Each finding is a link that asks CEE to `reveal` its field, which turns
the page and moves each repeating element to the entry that holds it. A repeated element
or field in the label carries that entry's number, as in "Author 2 · Email". Server
validation findings join that report for the submitted draft, with the original
location and message retained when a location cannot be mapped to a form control.

The selection toolbar exposes the shared bin as an icon-only button in both grid and list views;
its accessible name retains **Delete (N)** for assistive technology.
Dragging items onto that bin opens the same confirmation; the drop itself never deletes them.
The drag hint reads “Drag onto a folder or the trash icon” without a leading icon.
The bin highlights during a drag and previews “Drop to confirm deletion” on hover. Items with
delete permission can use this target even without move permission; folder drops still require
move permission for every dragged item. Cancelling restores focus to the bin and keeps selection.
When no folders are selected, it opens a compact confirmation asking “Do you want to delete these
N items?” with Cancel and Delete. Permission/revision checks still run before Delete is enabled;
failures show their explanation and allow another check. Selections containing folders open the
detailed confirmation with selected names, distinct recursive counts and the complete inventory. Selected descendants are covered by their selected ancestor, so they are counted and
deleted once. Folder operations retain their server-issued inventory tokens; individual artifacts
use freshly read capabilities and content ETags. Any known blocker disables the entire selection.
Each folder remains a separate deletion boundary: template references outside that folder block
it, even if the instances are also selected. Individually selected templates with reported instances
are refused before writes; the backend retains the authoritative reference check.
Execution stops at the first failure and displays confirmed progress, without claiming rollback or
retrying automatically. Refresh prepares only the remaining selection after confirmed successes;
an uncertain result may require closing the dialog and selecting the remaining items afresh.
The combined confirmation uses the existing shared dialog/table recipes and destructive color roles.
`selection-deletion.spec.ts` and `browser/tests/selection-deletion.spec.mjs` cover overlap,
permissions, conditional writes, cancellation/focus, partial failure and desktop/phone presentation.

The eye preview opens artifacts read-only. **Try out**, beside the close button, remounts
CEE/CEF in editable mode with an isolated copy of the artifact. Trial entries are never saved;
**Back to preview** or closing the dialog discards them. Downloads remain disabled. The
Workspace browser preview suite exercises all four artifact kinds with the real editor bundle
in Chromium and WebKit and checks that no artifact writes occur.

The artifact and folder menu's **Permissions…** dialog follows the legacy access layout.
It shows the owner and direct user/group grants to any reader, with searchable principals
and immediately saved Viewer/Editor/Manager roles for callers with `manageGrants`.
The caller's own access is shown separately from those direct assignments, using the resource
report's role, ownership and capabilities. Missing information stays unknown. Role help is
visible to readers as well as managers; removing a direct role is explained without promising
to revoke access supplied by groups or containing folders. Group sharing requires no membership
in the group. The ownership confirmation warns that the former owner may lose access entirely.
Everyone is Viewer-only. Ownership transfer is a separate, confirmed user-only action,
gated by `transferOwnership`. Each write uses the permissions ETag; a stale write displays
the failed change and requires an explicit reload. Capabilities refresh after each successful
write, including self-demotion; a successful ownership transfer closes the dialog and refreshes
the workspace, since the former owner may lose access. The modern Workspace smoke covers
read-only viewing, role changes, Everyone, stale permissions, and two-user revocation.

Profile provides account details and masked API-key create/regenerate/delete operations.
Settings saves the account date preference used by Workspace. Groups has a standalone
legacy-style Manage/Create layout with searchable group and member selectors, using shared
design tokens instead of the account-page navigation. It uses independent
group and membership ETags, restricts administration to group administrators and protects
the last administrator. Privacy retains the existing policy wording in the Angular account
shell. In `ops/e2e`, run `npm run smoke:account:all` for all four pages, or
`npm run smoke:account -- profile` (also `settings`, `groups`, `privacy`) for one page.
The journeys remove their temporary keys/groups and restore the original date preference.
Groups includes a second user's non-member, member and removed-member views and a real stale-write conflict.
The selected group distinguishes “You are not a member” from membership without administrator
access. An authorized roster supplies the caller's own status when available; otherwise Workspace
reads `GET /groups/{id}/membership/me`. Missing endpoints on older servers, failed requests and
malformed responses leave status unknown and show neutral viewing guidance. They never imply
non-membership. Status refreshes on selection/reload and from confirmed membership writes,
including self-removal or self-demotion. Roster visibility and administrative controls retain their
existing restrictions. The Everyone group keeps its built-in membership explanation.

Start it with `cedarcli native start frontend workspace`. With the native profile sourced,
run `npm run build` in `cedar-workspace` after changing `src/`. `npm run build:deployment` configures and assembles the native server payload.
`npm start` performs that preparation and serves the app with a dependency-free Node server
in develop mode; server mode exits after assembly. Workspace no longer uses Gulp or live reload.
`cedarcli build frontends` runs its Angular build in an isolated checkout;
`cedarcli build split-frontends` retains the explicit native deployment path. Angular builds outside the served tree;
assets are copied before the entry document is atomically replaced. Staging keeps the assets of
the build it replaces, so a page opened before the swap can still load that build's lazy chunks,
and removes every older file. It records each build's files in
`app/workspace-build/staged-files.json` for the next staging, and a tree with no record loses
nothing on its first staging. Staging also publishes the build's entry document as
`app/index.html`, which a server returns for every route. Unknown routes return to the dashboard.

The entry document carries Workspace's Content Security Policy in a `meta` element of
`src/index.html`, so every host that serves the static tree applies it without server
configuration. Scripts may come from Workspace's own origin and from Google Analytics, which a
deployment may configure. No inline script or event handler runs, so markup that reaches the page
cannot run script of its own. CEE evaluates field patterns in a worker it starts from a `blob:`
address and has no other way to evaluate them, so the policy allows `worker-src blob:`. The build
inlines no critical CSS, whose loader would be an inline script. Workspace's body is empty until
the application starts, so that CSS would have nothing to paint early. Keycloak's silent sign-in
check loads `silent-check-sso.html` in a frame, and its script is a file of its own,
`silent-check-sso.js`, so a policy delivered as a header can refuse inline scripts there as well.
The AngularJS shell, controllers, services, templates, styles and Karma harness are removed.
Bower vendors, legacy icon fonts, RequireJS and obsolete npm build/test dependencies are
also removed. The Keycloak adapter and bundle are plain JavaScript used by Angular.

The metadata routes use a modern Angular CEE host. It loads the staged CEE bundle
on demand, settles read-only permissions before configuration, saves with content
ETags and preserves the editor across saves. Its dirty guard covers field/name edits,
exact reverts, browser unload and edits made during a pending save. The host's central
coordinator combines CEE findings with the server's structured validation report.
Explicit severity takes precedence; older CEE reports treat missing required values
and minimum counts as warnings, and other problems as errors. Errors block Save;
warnings remain saveable. Server JSON Pointer locations map to CEE paths and nested
occurrences, including escaped property names and controls that show all choices.
Server findings belong to the submitted draft and retire when it changes; late
rejections cannot attach old findings to a newer draft. Unmapped findings retain
both path and message. Failed loads offer Retry. Conflicts and missing revisions
retain edits and require an explicit reload, with confirmation before discarding
changes. An incomplete create acknowledgement blocks another create until its outcome is
settled. Lost replies and server errors report an unconfirmed save for both creates and updates;
they do not claim the server accepted the write. A create is a PUT to an instance identity the
editor minted and journaled before sending, so **Check save status** settles an unconfirmed
create by reading that identity, as [settling a create or version write](#create-outcome-recovery)
explains. For an unconfirmed update to an existing instance, Check save status reads the artifact
and its permission report without replacing CEE. The same opened revision and content permit
another conditional write; a different revision matching the submitted content acknowledges
that snapshot and keeps newer edits. New element IDs are accepted only at template-declared
element positions, then bound through CEE's captured save snapshot. Existing element IDs and
term IRIs must match. A failed read, lost permission, missing revision or unexplained content
change keeps the draft and the write guard.
An existing write refused with 401/403 offers **Recheck access**. Restored permission enables
saving only if the opened content and revision still match; neither a successful permission
check nor a similar-looking submission permits adopting a different revision.
Token-refresh refusal is a session failure, not an uncertain create. The modern Workspace
smoke commits a real instance update before dropping its response and verifies that the form
retains its input and cannot repeat the write without a successful status check. The
`uncertain-create` journey does the same for creates. The host retains the instance
description across field edits, including the description inherited on creation. Sparse save
acknowledgements supplement the submitted snapshot rather than dropping metadata they omit.
CEE's save snapshot binds submitted element occurrences to their working objects. When a save
assigns new element identifiers, Workspace reads the stored document at the write's returned
revision (including equivalent gzip-suffixed ETags) and acknowledges those IDs without remounting
or replacing newer input. Reordered entries
retain their own identities; deleted entries are not restored and new entries are not assigned
another entry's ID. Failed readback, a changed revision or an invalid acknowledgement retains
the draft and blocks further saves with an explicit message that the write succeeded.
For an existing update, Check save status can retry verification after failed identity readback
or a successful reply missing its ETag. It requires the saved content to match the captured
submission before adopting the current revision and acknowledging IDs; an old opened revision
cannot unblock a write already known to have succeeded. Newer input remains in the same form.
Confirmed creates still require reload when their identity acknowledgement cannot complete.
The modern smoke compares complete stored documents after a description edit in CED/CEFD and
a field-value edit in CEE; only the intended change and root update provenance may differ.
Schema fixtures include identifiers and annotations authored outside the description control.
It also imports a library element, checks that later library edits leave the imported snapshot
unchanged, and checks that edits to the imported element leave the library source unchanged.
The reusable-source-failure journey selects a field and an element while the parent has an
unsaved description. Search outages and refused, missing or unreachable element loads retain
the selection and parent draft; a mixed batch cannot partially import its successfully loaded
field. Retrying after recovery imports each definition once, saves the retained description and
reopens both children without changing the library sources. The failures are injected at the
browser request boundary; recovery and writes use the real services. Run
`npm run smoke:journey -- reusable-source-failure`; the checks also run in the modern smoke.
The resulting instance's second save must preserve its nested element identifiers.
`metadata-state-matrix.spec.ts`
and the browser state-coordination suite cover these transitions. First save replaces the create URL through Angular routing; it does
not remount the editor. The combined Template Editor and its AngularJS smoke remain unchanged.

`npm test` runs Angular/Vitest tests and the Node tests for the retained plain-JavaScript
Keycloak adapter, deployment configuration, atomic staging and npm package contents.
`groups.spec.ts`, `permissions-dialog.spec.ts`, `access-views.spec.ts` and the Workspace
action tests carry forward the legacy group/share controller, directive, permission-model
and conditional-request contracts. They exercise rendered controls as well as request
shapes, independent revisions, pending-write guards, failed/cancelled changes, late reads,
last-administrator protection, direct-user ownership transfer and read-only access.
Bootstrap visibility and asynchronous confirmation mechanics are replaced by native-dialog
and confirmation-event tests. Failed writes retain the last saved state and the failed
intent; stale revisions block further writes until an explicit recovery read completes.
Configuration and CEE assets finish writing before the development server starts.
Workspace's operation coordinator owns listing, detail, menu, destination, description
and preview requests by scope. Replacing a selection or closing its owner invalidates
old replies, including failures and component callbacks. Folder navigation retains the
last successful destination until a complete new listing arrives; malformed listings
cannot become selectable. `workspace-state-matrix.spec.ts`,
`preview-state-matrix.spec.ts` and the browser state-coordination suite cover reply
ordering, permission loss, disposal, malformed responses and recovery.
Use `npm run copy:cee` to refresh only the staged editor.
Workspace participates in `cedarcli check design-tokens` and the shared CI adoption gate;
its initial baseline records existing typography and layout debt.
In `cedar-development/ops/e2e`, run
`npm run smoke:workspace:modern:full` against the running native stack. It exercises the
modern Workspace and split CED/CEFD hosts with real login, folder operations, authoring,
sharing between two users, CEE metadata entry, versioning, OpenView and conditional writes.
It runs its journeys in parallel lanes, which the
[backend runbook](BACKEND-RUNBOOK.md#what-the-suites-actually-cover) describes, and
`-- --lanes=1` runs them one after another.
Its two-user access journeys revoke edit permission while Designer and Editor contain unsaved
input, verify that saving is refused and the stored document is unchanged, and cancel the
reload confirmation to verify that the local draft remains intact.
The group-access journey creates a group and changes its membership through the Groups page,
with access to the template and metadata instance granted only through that group. Removing
the member while either editor is open refuses saving and preserves both the local draft and
stored content. Restoring membership does not silently retry the save: **Recheck access**
verifies restored permission and the unchanged stored artifact, then enables saving the same
refused draft without reload. Checking while access is still denied also preserves input.
The journey restores the original artifact permissions and removes its temporary group.
Run `npm run smoke:journey -- access-recheck` for this focused two-user check.
The release smoke's authoring and metadata fixtures use text fields, so live BioPortal selection
and lookup recovery do not hold up a release. Controlled-term interactions and failure handling
remain covered by the components' hermetic browser and unit suites. The full stack still exercises
real artifact writes, permissions, publication, metadata preservation and recovery.
The initial-load journey injects both HTTP 503 and connection failures into Designer's artifact,
permission-report and component-manifest reads, and Editor's metadata, permission-report,
template, configuration and component-script reads. Neither surface enables Save or shows an
editable partial document; its existing retry control opens the intact stored artifact once
the fault is removed. Whole-document comparisons and request observation verify that no write
occurs. Run these focused cases with `npm run smoke:journey -- initial-load`; they also run in
the modern Workspace smoke. Faults are page-scoped and fixtures are removed after the run.
The validation-rejection journey supplies server-only findings at the HTTP response boundary,
then uses real components and conditional server writes for correction and resubmission.
Designer retains the rejected description and links the finding to its control. A nested regex
finding opens the correct field through a repeated element and focuses its pattern setting;
editing clears the obsolete report, and correction saves without changing sibling content.
Editor follows a finding into the second occurrence of a repeated element, focuses its field,
and preserves every other answer and nested identity when the correction is saved and reopened.
Run `npm run smoke:journey -- validation-rejection` for this focused check. It verifies host
handling of a rejection, not the validator that generates it.
The save-status journey interrupts existing template, element, standalone-field and metadata
updates both before a write and after an actual commit. It first fails the status read, then
holds a successful read while more input arrives, checks the appropriate baseline/revision,
and saves and reopens again. Editor adds a repeated element before the lost reply; recovery
and the following save retain its minted identity. Additional Designer and Editor cases commit
the first request after an unchanged status check, proving the stale retry receives 412 and
keeps newer input. Run `npm run smoke:journey -- save-status`; all ten checks also run in the
modern Workspace smoke. These checks cover open-page recovery of existing updates, not
restoration after reload or an authoritative result lookup for a create.
Run `npm run smoke:journey -- confirmed-save-recovery` for successful-update replies with a
missing ETag in Designer's template, element and field editors and in Editor, plus Editor's
failed identity readback. All five cases fail the first status check, retain input typed during
a later check and save and reopen successfully; the metadata cases also preserve assigned
element IDs. They also run in the modern smoke.
The recovery-element-edits journey changes repeated metadata entries while a status read is
held after a real committed save loses its reply. One case removes an earlier occurrence and
copies the submitted one; another removes the submitted occurrence and adds a replacement.
Acknowledgement binds minted IDs to surviving submitted objects, does not resurrect deleted
entries or assign their IDs to replacements, and retains the current values. The next save
mints a distinct replacement ID; whole-document comparison and reopening verify the result.
Run `npm run smoke:journey -- recovery-element-edits`; both cases run in the modern smoke.
The current-template-constraint journey changes a text regex through another REST client while
Editor holds the earlier template. Its save must receive a real server 400 with `/Code/@value`,
retain all local answers and preserve stored content and its ETag. Clicking the finding focuses
Code; correction saves with the existing instance revision and reopens with other content intact.
The reopened Editor enforces the new regex locally before another write can be submitted.
Run `npm run smoke:journey -- current-template-constraint`; it also runs in the modern Workspace
smoke. Unlike the injected report checks above, this exercises deployed server validation.
The pinned-branch journey follows a terminology release from authoring to a saved value. In
Designer, the real term picker pins OBOREL's "independent continuant" branch to release 2025-03-05,
and the saved template must record that release. Editor must then offer the branch as 2025-03-05
holds it, with "container" and without "processed material entity", the reverse of the newest
release, 2025-12-17, and every search it sends must name the pin. OBOREL is small enough that a
fresh Docker stack's store can be given both releases, which `ops/terminology/terminology_fixture.py` builds. The chosen term saves, the server verifies it against the pinned
release, and the record reopens with it. Publishing keeps the author's release, and a record of the
published template reads the branch at that release too. The journey first asks the terminology
server whether the local store still tells the two releases apart, and fails with a message about
the store when it does not. Run `npm run smoke:journey -- pinned-branch`; it also runs in the modern
Workspace smoke. The REST tier's `term-search` suite checks the server's answers to the picker's
other searches, for ontologies, value sets and properties, against the rule the picker applies.
The duplication journey copies templates, elements, standalone fields and metadata through
Workspace's Copy dialog, then edits and reopens both the copy and the original independently.
It compares content, checks derivation and fresh draft-series identity, and verifies that neither
editing direction changes the other artifact. Copies regenerate name-derived schema text and
creation timestamps, and omit the original's external identifier; those are explicit assertions,
not losses hidden by a normalization save. Untouched typed metadata answers remain intact.
Run `npm run smoke:journey -- duplication` for the focused check.
The template-evolution journey keeps unsaved metadata open in a second tab while Designer
removes a field already used by that record. Cancelling the version dialog retains both drafts
without changing storage; confirming publishes the original schema and creates a revised draft.
The open record can then save and reopen its answer against the original template, while a new
record created from the revised draft has only the remaining field. Run
`npm run smoke:journey -- template-evolution`. This verifies structural changes through the
supported Designer versioning path, not arbitrary in-place template changes by external clients
or conversion between field types.
The draft-sharing journeys check that a new draft is shared as the version it was drafted from.
Workspace's Create Draft and Designer's Create new draft each draft three templates. The second
test user holds no grant on the first, can view the second and can edit the third. As that user,
the journey checks server reads and writes, how Designer opens each draft and what Shared with Me
lists. The editor saves a change, the viewer sees the draft read only, and the user without a
grant can neither read nor open it. Each draft keeps its owner and carries exactly its original's
grants, the original's grants stay unchanged, and the folder grants nothing, so no access comes
from it. Run
`npm run smoke:journey -- draft-sharing-workspace draft-sharing-designer`; both also run in the
modern Workspace smoke. They sign in as the second user, so they belong with the other two-user
journeys rather than alongside single-user ones.
The uncertain-create journeys lose real replies to creates and new versions at the browser's
request boundary and check that each outcome is settled by the identity its client minted, never
by repeating the write. `uncertain-create` creates a template, an element and a standalone field
in Designer and an instance in the metadata editor, each in three series. In the first, the reply
is lost after the server stored the artifact, and a reload and the restored draft's Check save
status open it at its edit address. In the second, the write never reaches the server and an
injected 401 refuses the first check for the session. Sign in again returns through the SSO cookie
or the login form, the restored draft's check finds nothing, and Save sends the same identity
again. In the third, a check in the open tab finds nothing, and the original request then commits
late, modelled by a REST PUT of the body the browser sent. The next Save is refused as occupied,
and the check adopts what was stored. Designer keeps the newer edit on screen but requires a
reload, which discards it, before the next save. The metadata editor keeps it as an unsaved change
that saves conditionally. `uncertain-workspace-create` loses the replies to New folder, Copy,
Create Draft and Publish, committed or not, and settles each through the dialog's Retry. One Copy
is reopened after a reload and takes up the retained identity and values. `uncertain-version`
loses the reply to Designer's Create new draft, committed or not, and settles it after a reload.
Every case ends with exactly one result: one artifact, folder, copy, successor or publication.
Where Designer or the metadata editor created the artifact, a conditional edit follows, and the
reopened page offers no control to restore retained changes or to check a save. Run
`npm run smoke:journey -- uncertain-create uncertain-workspace-create uncertain-version`. All three
also run in the modern Workspace smoke, and none signs in as another user.
The partial-version journeys check that Designer's Create new draft stores nothing when the server
refuses it, and that a corrected retry creates exactly one successor. In
`partial-version-definition`, a page-scoped rewrite removes the `oslc:modifiedBy` declaration from
the submitted definition, and the server's validator refuses it with 400 before publication.
Designer lists the findings, and editing the definition retires them. In `partial-version-draft`,
the author owns the template, but the second test user owns its folder and has made the author a
viewer of it, so the server refuses the draft with 403. The refusal survives a reload, a restored
draft and an access recheck, which reads only the template's own permissions. Once the second user
restores the editor grant, the retry succeeds. In both journeys the source stays the draft that was
opened, at the same ETag and with one version, until the corrected retry. `partial-version-draft`
uses the second user by REST token and never signs that user in to a browser. It writes in that
user's home folder, so it belongs with the two-user journeys. Run
`npm run smoke:journey -- partial-version-definition partial-version-draft`. Both also run in the
modern Workspace smoke.
The content-deletion journey uses temporary templates and metadata to check cancellation of
populated-element deletion in Designer, removal of fields/elements and their parent references,
and middle/last occurrence deletion in Editor. It compares whole stored documents apart from
root update provenance, preserving surviving definitions, values, order and element-instance
identities. Reopening and explicitly discarding the retained recovery draft restores unsaved
deletions; reopening after a successful save preserves deletions, including empty optional lists. The stored Designer fixtures are compared
directly, without an initial normalizing save.
Neither surface currently offers deletion Undo; explicitly discarding the recovery draft after
reopening the saved artifact is the recovery tested here, and does not preserve other unsaved work.
Run this check alone with `npm run smoke:journey -- content-deletion`.
The older-artifact journey opens legacy-shaped templates, elements and standalone fields,
edits each description twice, and verifies that unrelated schema shapes, constraints,
annotations and identities survive saving and reopening. Editor also renames and reopens
older metadata without losing typed answers or existing context declarations; its writer
adds the standard `pav:derivedFrom` context declaration if absent. An unsupported historical
field type is injected only into a GET response to verify that Designer refuses to open it,
keeps Save disabled and sends no artifact writes. Repairing arbitrary invalid or unsupported
artifacts is not established by these focused checks.
The partial-selection deletion journey commits two deletes and drops the second response.
It verifies that only the first is reported as confirmed, later items remain untouched, and
the author can finish from a fresh selection without repeating the uncertain request.
Hermetic bulk-delete recovery journeys extend this to a confirmed recursive-folder deletion,
an uncertain individual delete, and an unattempted remaining record. Repeated HTTP 503 or
disconnected inventory/listing reads retain confirmed counts and leave deletion disabled.
Restored inventory reads recheck permissions and revisions; a revoked permission blocks the
whole remaining selection, and recovery requires explicit confirmation using fresh ETags.
If the uncertain item returns 403 or 404, neither response proves deletion: its count stays
unconfirmed and the old selection stays blocked. Close the dialog, refresh Workspace after
service recovery, and review a new selection of remaining items before confirming deletion.
`npm --prefix browser test -- bulk-delete-recovery.spec.mjs` exercises these paths in Chromium
and WebKit against a built Workspace. This is unit and hermetic browser coverage of the
existing workflow; combined deletion outage cases still need live-stack verification.
The partial-move journey refuses one grouped move at the HTTP boundary while two others
commit at the real server. Workspace reports the two successes and the refusal, retains only
the remaining item in its selection, and can move that item after the refusal clears without
repeating successful moves. All stored artifact content is compared before and after. Run
`npm run smoke:journey -- partial-move`.
The uncertain-move journey lets all three moves commit, then drops one response. Workspace
reports only the two confirmed successes alongside the error and refreshes the source listing,
removing the already-moved items from selection. Opening the destination finds all three with
their entire artifact content unchanged, and no move is replayed. Run
`npm run smoke:journey -- uncertain-move`; the full modern smoke includes it too. This covers
recovery through a successful listing refresh, not an outage that prevents checking placement.
Workspace also preserves unresolved move selections through repeated listing failures and shows
the refresh error alongside individual move failures. An explicit retry first checks every
selected resource's current placement, capabilities and revision. A resource already directly
inside the requested destination is confirmed without another move request; selected descendants
stay with their selected ancestor. Unavailable or malformed placement reports prevent all writes.
Hermetic Chromium and WebKit journeys cover lost replies both before and after commit, repeated
listing failures, placement-check failure, and recovery without replaying confirmed moves.
Run `npm --prefix browser test -- bulk-move-recovery.spec.mjs` against a built Workspace.
These outage combinations have unit and hermetic browser coverage; live-stack verification is
still pending. The isolated test build does not redeploy the shared Designer or Editor.
The main smoke registers copies by the collection in their canonical identity, since copy
responses are artifact documents without `resourceType`; this ensures non-template copies
are removed from the correct collection during cleanup.
The Workspace menu omits artifact downloads and clipboard identifier actions; its smoke pins the
current action names and order. JSON/YAML/compact-YAML downloads for all artifact kinds are covered
by the REST download suite, and the main browser smoke exercises CEE download controls.
Each Workspace run removes its fixtures. Its result and failure screenshots, including open
second-user pages, go to a directory of the run's own: under the split tier, the evidence directory
its report names, and otherwise a new `cedar-e2e-evidence-*` directory in the system's temporary
directory, which the smoke prints.
`npm run smoke:workspace:modern` runs just the Workspace journey; the full command also
runs the CED host's stale-save and breaking-template-change scenarios, all account journeys,
and logout/retired-route checks (`npm run smoke:workspace:lifecycle`).
The existing `npm run smoke` remains the AngularJS journey for `cedar.metadatacenter.*`.
Its script and legacy variants are retained unchanged; they are not the modern route's gate.
See the Workspace README for the boundary, request contracts and direct build procedure.

### Chrome automation and staging sign-in

The 2026-12-10 recheck used Chrome 158.0.8127.109 and the ChatGPT extension
1.26.1207.11233 in the connected “Your Chrome” profile; the installed extension was under Chrome's
`Default` profile. Staging served Workspace 3.0.5 at
`7cbbfdcc07bf3bb089923faefa42d7902e41cf1b`, with bundle SHA-256
`99acee23ffa0c0c6bfa54b142062329c46b1ab12d4f49681ed21d53901100d59`.
Its deployed handler uses the npm Keycloak adapter, `check-sso`, the silent-check redirect and
S256 PKCE.

A new tab controlled by Browser Use from its first navigation reached the normal staging sign-in
form. A separate public, credential-free loopback probe then observed each frame's load event and
an expected `postMessage` from that frame and origin:

| Frame | Load | Expected reply | Reply time |
| --- | ---: | --- | ---: |
| Immediate local child | 16 ms | `ready` | 17 ms |
| Local child with a two-second server delay | 2,022 ms | `ready` | 2,023 ms |
| Staging Keycloak `step1.html`, navigating to `step2.html` | 151 ms | `supported` | 151 ms |
| Staging Keycloak `step2.html` directly | 112 ms | `supported` | 112 ms |

The probe reported all four frames loaded and replied, with no captured console errors. Its tab
was closed and its loopback server stopped. The user then confirmed that this was the original
failing Chrome profile and completed sign-in manually. At 21:04 PST, Browser Use verified the
authenticated Home dashboard at `/dashboard?sort=name`: navigation and resource controls were
available, the workspace listed three items and displayed “Displaying 1–3 of 3”, and the captured
console contained no errors. No credentials were read or entered by the agent. This completes the
original-profile acceptance; it does not establish the cause of the older iframe failure.

The earlier investigation recorded staging child documents left at `about:blank` after
`Fetch.requestPaused`, causing Keycloak's 10-second initialization timeout. It identified an
extension path that released a held response only after `Fetch.continueResponse` succeeded and
silently discarded a rejection; the trigger for a rejected continuation was never demonstrated.
The current source still releases after a successful continuation, but that alone does not prove
that the original failure persists. Do not infer a current defect from the old source inspection.

A separate connection problem during this recheck showed “Unable to check browser extension” in
the desktop app. The user enabled the app's Google Chrome access in macOS **System Settings →
Privacy & Security → Files & Folders**, then selected **Retry** in the app's Chrome settings.
Chrome became available to the browser tools afterward. This repairs local access for the recheck;
it does not identify the cause of the November iframe failure.

Retained evidence is under `$CEDAR_HOME/.cedar/reports/signin-automation-20261210/`:
`recheck.json` preserves the earlier interrupted attempt; `retry.json` records the connected retry;
`iframe_probe.py` is the bounded loopback-only reproducer. Run the probe with Python, open the
printed loopback URL through the connected Chrome tool, and select **Run iframe checks**. It
collects only frame load/message status and timings, never credentials or account data. Stop the
server and close the diagnostic tab afterward. The original November evidence directory named in
older reports was absent from this checkout; recover it from the original workstation if a
regression needs comparison.

## Bundle Sizes and Duplicated Code

The 2026-11-05 measurements below use the reactor's production output after modular model
packaging, with Angular's `--stats-json` and packaged custom-element scripts measured at gzip
level 9. The host rows count all emitted JavaScript,
including lazy chunks and polyfills, but exclude CSS and separately copied components. They are
not first-navigation transfer measurements. Decimal kB below means 1,000 bytes.

| Surface | JavaScript, kB | gzip-9, kB | Additional component loading |
| --- | ---: | ---: | --- |
| Workspace | 856.4 | 239.7 | CEE loads when metadata editing is opened; the editor route is lazy too |
| OpenView | 578.4 | 163.1 | CEE loads on artifact pages or preview, host-font variant |
| Monitoring | 1,104.6 | 280.7 | None |
| Bridging | 630.5 | 179.6 | CEE loads when a DOI form opens, host-font variant |
| CEE standalone / host fonts | 2,237.8 / 2,115.1 | 607.1 / 514.4 | Includes its Angular runtime and model library |
| CED standalone / host fonts | 1,982.3 / 1,859.6 | 473.5 / 380.3 | Includes its Angular runtime, model library and schema validator |
| Term picker standalone / host fonts | 506.2 / 383.5 | 202.9 / 109.4 | Includes its Angular runtime and narrow policy entry |

Workspace, OpenView, Bridging, Monitoring and the Template Designer register CEDAR Roboto 400/500
through `fonts-hosted.css` from the design-token package. Its content-hashed WOFF2 files contain
exactly the embedded faces; the browser selects the unicode subsets each page uses. Both Latin
weights total 22,100 bytes, with another 15,412 bytes when Latin Extended is needed, instead of
carrying all 89,452 font bytes as base64 in every host stylesheet. The four Angular hosts' initial
CSS falls by 118,368 raw bytes (about 90 kB gzip). External font files stay in the total payload
budget, and missing references fail the size gate. Browser checks cover subset requests and
unchanged visual baselines; standalone CEE and CED scripts remain byte-identical.

Hosts select component host-fonts bundles, which omit embedded fonts, or their coordinated
integration modules. Standalone components retain their existing embedded fonts and require no
additional font requests. Template Designer's staging falls back to embedded `fonts.css` when an
older token package has no hosted-font stylesheet.

The build graphs contain one installation of each contributing npm package per application;
Angular's compiler, Moment and Lodash do not contribute to these seven modern bundles. CEE's
unused grid-list, toolbar, list and clipboard NgModule imports retain only 594 bytes of module
definitions, not the full controls. Removing imports based on their names alone would therefore
overstate the savings. Its RDF processors and sanitizer are used by export and rich-text rendering.

The model package exposes a modular ESM tree through `module: esm/index-namespace.js`, with browser
mappings for `/policy` and `/schema` into the same tree. A minified esbuild consumer exposing only
`TextPolicy` retains 661 bytes (385 gzip), compared with 527,102 bytes through the old single-file
entry under the same esbuild options. The separate modules let a consumer discard unrelated readers,
writers, YAML and validation code. YAML's browser modules are vendored with their license; the generated AJV
validators retain their rules and share the ESM policy classes. CommonJS, UMD and the copyable
single-file `*.esm.js` outputs remain available at their established paths. The ESM entry wrappers
preserve the default namespace export as well as named exports, including Vite's CommonJS interop.

`npm run test:package` builds consumers from the actual tarball, checks narrow-import size
ceilings and browser subpath resolution, and compares readers, writers, validation and exact-number
handling across CommonJS, native ESM, bundled ESM and UMD. `npm run build:watch` rebuilds all
formats together so an incremental change cannot leave the modular tree stale.

Separate self-contained elements each carry their own Angular and shared-library code. The
Template Designer builds CEE, the term picker and CED into one coordinated runtime graph,
3,443,265 raw bytes in the 2026-11-06 source build. Each keeps its own application injector.
Its extra schema script is a fallback for old CED bundles without `validateArtifact`, so it is
not another normal-path download. See the CED integration section for the identity checks.

The legacy Template Editor requests CEE through RequireJS when an instance editor opens. Its
full model UMD loads only for a YAML preview or copy; validation keeps using the narrow policy
entry. CKEditor and its original AngularJS adapter load when a rich-text field is opened, with
the same toolbar and model handling. A failed load can retry when reopened; YAML copying starts
the clipboard operation within the click so its first library download does not lose user
activation. Against the installed model package, these optional tools total 1,034,573 raw /
268,386 gzip-9 bytes; their initial loaders add 5,199 / 1,808 bytes. The thin `ng-flow` adapter
uses the single Flow.js dependency. Retired RDF preview processing is absent; JSON Schema
preview and YAML actions remain available.

OpenView folder listings and Bridging's landing page defer CEE too; loading failures use their
existing error states, and a later OpenView preview can retry. The Template Designer uses CEE
for ordinary field summaries and default editors as well as previews.

Workspace loads profile, settings, groups, privacy and logout as route chunks; Monitoring loads
its diagnostic screens as a lazy module. Dashboard navigation therefore avoids those downloads,
while direct links keep their existing guards and behavior. The 2026-11-06 production comparison
reduced Workspace's initial graph by 63,764 raw / 13,369 gzip-9 bytes and Monitoring's by
204,100 / 41,363 bytes. Browser tests assert that the deferred chunks are absent on the dashboard
and requested when their routes open; the existing account and diagnostic journeys still apply.

Files merely present on disk, such as Moment's tests, source maps and superseded hashed bundles,
are not evidence of browser downloads.

`cedarcli check frontend-sizes` checks the built Workspace, OpenView, Bridging and Monitoring
payloads. Use `--surface openview --root /path/to/cedar-openview-src --report /tmp/payload.json`
for an isolated build. The same gate runs after each host's build and browser verification in
both the frontend reactor and immutable trains. Limits live in `ops/build/frontend-train.json`.

The initial count follows script/stylesheet tags and static imports in `browser-stats.json`;
dynamic imports and copied component scripts also count toward the total emitted JavaScript/CSS.
Workspace's separately served config, authentication scripts and copied components are mounted
into this inventory. Assets are counted once per URL, with raw bytes, gzip-9 bytes and SHA-256 in
the report. The total is a deployment inventory, not a claim that a visitor downloads every file:
Workspace stages both CEE variants, for example. Missing assets, external script/style URLs and
exceeded limits fail the command. Fonts embedded in scripts or CSS count with those files.

Measured complete payloads for those same builds, in decimal kB:

| Host | Initial, raw / gzip-9 | Total inventory, raw / gzip-9 |
| --- | ---: | ---: |
| Workspace | 1,016.6 / 339.9 | 5,419.9 / 1,474.8 |
| OpenView | 725.8 / 257.9 | 2,840.9 / 772.3 |
| Bridging | 783.4 / 275.1 | 2,898.5 / 789.5 |
| Monitoring | 1,273.1 / 377.7 | 1,273.1 / 377.7 |

| Host | Initial limit, raw / gzip-9 bytes | Total limit, raw / gzip-9 bytes |
| --- | ---: | ---: |
| Workspace | 1,200,000 / 360,000 | 6,200,000 / 1,700,000 |
| OpenView | 850,000 / 320,000 | 3,200,000 / 900,000 |
| Bridging | 930,000 / 350,000 | 3,300,000 / 950,000 |
| Monitoring | 1,400,000 / 450,000 | 1,400,000 / 450,000 |

CEE's packaged limits are separate: standalone 2,400,000 raw / 660,000 gzip bytes and host-fonts
2,280,000 / 560,000. Its Angular initial budget is 2.3 MB warning / 2.4 MB failure; OpenView's
is 800 / 850 kB, and Bridging's is 900 / 930 kB. These limits must not be raised to accommodate
unexplained growth.

To repeat the analysis, build isolated source copies with the normal production prerequisites
and add `--stats-json` to their Angular build invocation. Angular 22 writes `browser-stats.json`;
sum `outputs[*].inputs[*].bytesInOutput` by package, not the original input-file sizes. Measure
packaged custom elements separately and trace script tags and runtime loaders, since Angular's
`initial` budget excludes copied assets. The local audit evidence is under
`$CEDAR_HOME/.cedar/audits/frontend-bundles-20261105/`, including production graphs, packed-package
measurements, the narrow-import probe and host-font rendering comparisons. These diagnostics do
not deploy a frontend or replace the reactor's source/runtime acceptance evidence.

The full reactor, all three consumer demos, local deployment, served-byte verification and
whole-stack smoke passed for this source composition on 2026-11-05. Its immutable build record is
`01e070e087da8c3fbe8469cf0821f5de487b7eef56522b5f65abe642bc090303`; selected package SHA-256 prefixes
are model `a3ce971ab7af`, CEE `4b30e2d83ab8`, CED `185e277ba3eb` and term picker `dc2f855979a2`.
The full identities and source fingerprints are in `$CEDAR_HOME/.reactor/builds/<build>.json`.
Frontend builds and native start/restart resolve the pinned Node and Java toolchain before
invoking their workers. The native controller preserves that PATH and passes it, with JAVA_HOME,
into launchd children. A native frontend launched on 2026-11-06 was verified against its actual
executable at Node 24.22.1, even though the shell's unversioned Node was 26.

## Seeded history tests

See the [generated-history overview](TESTING-RUNBOOK.md#generated-histories-and-fuzzing) for its
role in ordinary gates. The table and commands below identify each implementation and how to
extend or replay its exploration.

| Repository | Generated histories and their independent checks |
|---|---|
| `cedar-embeddable-designer` | Tree edits, moves, copies, deletes, defaults and serialization; compare against a plain adjacency model and check old snapshots remain unchanged. Deferred terminology replies check field intent ownership, recovery, dirty state and save blocking through edits, moves, reloads and read-only transitions. |
| `cedar-embeddable-editor` | Nested occurrence and attribute operations; compare values, counts and pager positions against plain data. Host assignments check claims, atomic rejection, owned input snapshots and isolation between editors. Controlled-term and external-authority lookup histories combine timed queries, out-of-order replies, nested paging, template replacement, selection and destruction. |
| `cedar-model-typescript-library` | Nested schema and instance serialization; compare authored content and JSON/YAML stability. Instance YAML deliberately omits context and unfilled field slots, so that lane checks the documented payload rather than exact JSON equality. |
| `cedar-workspace` | Metadata create/edit histories compare the current draft, acknowledged baseline, revision and recovery requirements with a plain reference model. Saves, further edits, delayed responses, remote changes, discard confirmations and host recreation must preserve unsaved input and prevent duplicate uncertain creates. |
| `cedar-embeddable-term-picker` | Search and hierarchy histories mix response ordering, paging, release selection, source/endpoint changes, constraint replacement, selection and component recreation. Plain result lists, tree pages and constraint identities check ownership, duplicate prevention, pinned-term verification and immutable host inputs. |

Run larger explorations from the respective repository, after loading the native
profile as for other direct npm commands:

```bash
# CED: 2,000 editing histories
CEDAR_FUZZ_RUNS=2000 npm test -- --watch=false --include='**/editing-history.fuzz.spec.ts'

# CED: 2,000 histories with manually scheduled terminology responses
CEDAR_FUZZ_RUNS=2000 npm test -- --watch=false --include='**/terminology-history.fuzz.spec.ts'

# CEE: occurrence, attribute and host-assignment histories, which the domain suite runs
CEDAR_FUZZ_RUNS=2000 npm run test:domain -- src/app/modules/shared/util/occurrence-history.fuzz.spec.ts src/app/modules/shared/util/host-input-history.fuzz.spec.ts

# CEE: 2,000 histories each for controlled terms and external authorities
CEDAR_FUZZ_RUNS=2000 npm test -- src/app/modules/input-types/components/lookup-history.fuzz.spec.ts

# Workspace: 2,000 histories each for metadata creation and editing
CEDAR_FUZZ_RUNS=2000 npx ng test --watch=false --include='**/metadata-history.fuzz.spec.ts'

# Term picker: 2,000 versioned search, hierarchy and selection histories
CEDAR_FUZZ_RUNS=2000 npx ng test --watch=false --include='**/picker-history.fuzz.spec.ts'

# Model library: 1,000 instance cases and 1,000 schema cases
CEDAR_FUZZ_RUNS=1000 npm test -- --runInBand SerializationFuzz
```

`CEDAR_FUZZ_SEED=1214` selects one seed instead of the run count. A failure prints
its seed and a reduced command list: the test deletes commands while retaining
the original assertion-message signature. This is a debugging aid, not a proof
of the smallest possible reproduction. Each replay starts with fresh state.
The asynchronous histories use deferred promises (CED) and a fake clock with
controlled response streams (CEE), so response order and debounce boundaries are
repeatable without network calls or sleeps. CED's async shrinker awaits each replay
and also preserves the assertion site. Both suites use two editors to check
isolation. CEE exercises real handlers, nested pager state, registry updates and
autocomplete subscriptions; actual browser rendering and live network behavior
remain the browser/integration suites' responsibility.

Workspace's metadata histories exercise the real host with CEE's public boundary,
HTTP and confirmation replies simulated; they do not replace CEE's own instance
tests. The picker histories exercise the real component and replace only its
terminology client. Both use fake clocks and awaited shrinking. Explicit histories
pin save/edit acknowledgement and release-switching races alongside the generated
cases. The default gates run 100 metadata histories per mode and 100 picker
histories; extended counts apply to each mode independently.

The preview-answer carry tests have their own existing `CARRY_FUZZ_RUNS` and
`CARRY_FUZZ_RUN` controls; they do not use the history-test variables above.

## Mutation Testing

Use Stryker for TypeScript under the shared [mutation-testing policy](TESTING-RUNBOOK.md#mutation-testing).
The procedure below owns scratch setup, runner settings and reports; Stryker is outside ordinary
gates. Java uses the backend runbook's [PIT procedure](BACKEND-RUNBOOK.md#mutation-testing).

### Running Stryker in a Scratch Copy

Stryker runs in a scratch copy of a repository, never in the checkout, and no repository declares
it as a dependency. `git archive` makes the copy from a commit, so the run has a known source and
the working tree stays untouched. Install the repository's own dependencies in the copy, then
Stryker 10.1.1 and the runner that matches the repository's test framework, with `--no-save` so
that the copy's manifest and lock file stay as committed:

```bash
SCRATCH=$(mktemp -d)
git -C "$CEDAR_HOME/cedar-model-typescript-library" archive HEAD | tar -x -C "$SCRATCH"
cd "$SCRATCH"
npm ci
npm install --no-save @stryker-mutator/core@10.1.1 @stryker-mutator/jest-runner@10.1.1
```

The model library tests with Jest. CEE's domain harness and CED test with Vitest, and take
`@stryker-mutator/vitest-runner@10.1.1` in place of the Jest runner.

A `stryker.config.json` in the copy names the files to mutate and the settings that govern the
run. A run is most useful when `mutate` names the files under study rather than the whole source
tree:

```json
{
  "testRunner": "jest",
  "jest": { "projectType": "custom", "configFile": "jest.stryker.config.js" },
  "mutate": ["src/org/metadatacenter/model/cedar/template-instance/InstanceValidator.ts"],
  "coverageAnalysis": "perTest",
  "ignoreStatic": true,
  "incremental": true,
  "incrementalFile": "reports/stryker-incremental.json",
  "concurrency": 14,
  "timeoutMS": 30000,
  "reporters": ["json", "html", "clear-text", "progress-append-only"]
}
```

Run it from the copy, with its output redirected to a file:

```bash
npx stryker run > stryker.log 2>&1
```

The report is written to `reports/mutation/`. `mutation.html` shows each file's source with its
surviving mutants marked, and `mutation.json` records every mutant with its status.

### Stryker Settings That Matter

Four settings account for most of what a run costs.

- **`coverageAnalysis: "perTest"`** makes Stryker record, during its initial run, which tests cover
  each mutant, and then run only those tests for that mutant. Without it each mutant runs the whole
  suite. The model library's suite holds about 12,600 tests, and its validator mutants were each
  covered by about 600 of them.
- **`ignoreStatic: true`** leaves out static mutants, those in code that runs once when a module
  loads, such as a top-level constant. No test can be credited with covering one, so Stryker would
  otherwise run the whole suite for each of them. Ignored mutants do not count toward the score.
- **`incremental: true`** keeps each mutant's result in `incrementalFile`. A later run in the same
  copy tests again only the mutants whose code or covering tests changed, which makes the run after
  a round of new tests far cheaper than the first. `npx stryker run --force` tests every mutant
  again.
- **`concurrency`** sets the number of test-runner processes. Each runner is a test process of its
  own, so the repository's own worker count must drop to one, or the runners compete for the same
  cores. On the 16-core workstation 14 runners leave room for Stryker itself.

The repository's test configuration needs one further change in the copy. The model library's Jest
configuration adds `scripts/test-monitor-reporter.cjs`, which writes a record of every test result
to `test-reports/`. Under Stryker it would write one file per runner for every mutant. A
configuration of the copy's own, which the Jest runner reads through `jest.configFile`, removes the
reporter and sets the worker count to one:

```js
// jest.stryker.config.js
const base = require('./jest.config.js');
module.exports = { ...base, reporters: ['default'], maxWorkers: 1 };
```

On 2026-11-30 a full Stryker run over the model library's 15 validator and policy files, 4,662
mutants, took 118 minutes on 14 runners. Its initial run of 12,651 tests took 75 seconds.

<a id="cee"></a>

## Embeddable Editor (CEE/CEF)

Build, run and test **CEE** (`cedar-embeddable-editor`) locally. Check the repository's CI
configuration for its toolchain and consumer manifests/lockfiles for installed versions.
Verify deployed identity by the served bundle's SHA-256; a displayed version is insufficient.

Sibling runbooks:
- [FRONTEND-ROADMAP.md](./FRONTEND-ROADMAP.md#cee) — where CEE currently is, and the open
  work.
- [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md) — running the full CEDAR
  stack locally.

> CEE is a standalone Angular web component. It does **not** need the CEDAR
> stack running — none of the commands below depend on the microservices.

---

<a id="cee-node-versions--read-this-first"></a>

<a id="node-versions--read-this-first"></a>

### Node Version

CEE builds, runs and tests on one Node version, and `.github/workflows/test.yml`
is the source of truth for which.

| What | Node | Why |
|---|---|---|
| Everything in CEE — `ng serve`, `npm run test:ci`, `harness/` and `visual/` alone | **24.22.1** | Angular 22 requires `^22.22.3 \|\| ^24.15.0 \|\| >=26`. 24 is the active LTS where 22 is in maintenance. Pinned by CI. |
| `cedar-model-typescript-library` | 24.22.1 | Uses the same Node version as CEE. |

CEE and the model library use the same Node version for development, builds and tests.

`cedarcli` provisions that exact version itself when no installed Node is 24.22.1. It downloads
the archive nodejs.org publishes, checks it against the SHA-256 the CLI pins, and keeps it under
`$CEDAR_HOME/.cedar/toolchains`. Homebrew's `node@24` serves only while its patch is the pinned one.
For `npm` and `ng` run outside the CLI, put the provisioned Node in front. On Apple silicon:

```bash
export PATH="$CEDAR_HOME/.cedar/toolchains/node-v24.22.1-darwin-arm64/bin:$PATH"
```

An Intel Mac uses `darwin-x64` in that path, and Linux uses `linux-x64` or `linux-arm64`. Any
`cedarcli build frontends` run provisions the directory if it is missing.

Verify with `node -v` before blaming anything else: a version outside Angular's
range fails in ways that read as unrelated breakage.

Nothing here needs Java. The one exception is the canonical validator, which
needs **JDK 17** specifically — see
[Checking output against the CEDAR model](#cee-checking-output-against-the-cedar-model).

---

<a id="cee-running-the-app"></a>

### Running the App

CEE's standalone dev mode serves everything it needs from this repository, so
one command runs it.

```bash
export PATH="$CEDAR_HOME/.cedar/toolchains/node-v24.22.1-darwin-arm64/bin:$PATH"
npm install && npx ng serve
```

Then open `http://localhost:4400/`.

The developer app fetches its demo template and instance from CEE's own assets,
`src/assets/cee-demo/demo/template.json` and `metadata.json`, and hands both to
the component together so the form is built with the instance already read. The
template is the nested fixture the visual suite renders as `18-real-nested`: 23
field types over two pages, every temporal granularity, both choice and both
list cardinalities, the static widgets, the authority fields, and single and
multi-instance elements inside two wrappers.

Until 2026-08-15 it instead pulled samples over the network from a second
repository, `cedar-component-distribution`, cloned and served in a terminal of
its own and located by a `sampleTemplateLocationPrefix` key. That was the only
path on which CEE reached the network for an artifact. A host fetches its own
artifacts, and the developer app is a host like any other, so the key, the
second repository and the second terminal are all gone.

Below the form the same page renders the `cedar-embeddable-field` element on its
own, with a picker for the field it shows and a readout of what it reports. The
fields are `src/assets/cee-demo/demo/fields.json`, one artifact per input type,
extracted from the demo template beside it. It is the only place a widget can be
looked at without a form around it, and it exercises reassigning `fieldObject`,
which is what a designer does as an author changes a field's type.

The rest of dev-mode configuration remains in `src/app/app.component.dev.ts` —
the terminology and bridge base URLs, the offered languages, the read-only flag.
It is TypeScript, not JSON, and is compiled in.

<a id="cee-the-two-elements"></a>

### The Two Elements

The bundle registers two custom elements from one bootstrap.
`cedar-embeddable-editor` renders a template as a form, and `cedar-embeddable-field`
renders one field from its artifact. Editable CEF supplies the bare value control
for hosts such as CED's default-value editor. Read-only CEF owns the complete field
presentation: label, type, description and applicable constraints, choices, sources
and declared defaults. A supplied value remains visible and read-only.

`CedarFieldPresentationComponent` owns the shared label, description and content
layout for CEE fields and read-only CEF. CEE projects its occurrence pager into the
same presentation. `CedarFieldWidgetComponent` owns the control/static-content routing
and the read-only choice between a value and its specification; editable CEF uses
that bare widget directly. Empty specifications do not draw empty boxes. Workspace
preview dialogs supply artifacts and dialog controls, not field descriptions.

Registering them together is deliberate. `defineCustomElementOnce` takes a name and
`bootstrap-once.ts` still claims one page-wide slot, so two copies of the bundle
cannot both start Angular and a page cannot take the editor from one version and
the field element from another — they describe values in the same model classes.

A field artifact is not a template, so the element wraps it in a synthetic one-field
template before CEE builds anything from it (`util/single-field-template.ts`). The
wrapping states no cardinality, so the value the element acquires is single. A field
written on its own states no requirement either, because only a template or an element
requires the field it places. The strict reader refuses a field that says otherwise. A host
that places the field as required sets the element's `required` configuration key, and
the wrapping states it on the field's deployment. The field is then marked, and an empty
value reported as missing, exactly as in a form, unless the host sets
`suppressEmptyFieldErrors`. The wrapper template carries the
URN `urn:cedar:cee:single-field-template` as its `@id` — a template with none is
reported, and no repository holds this one.

The value crosses the boundary as a discriminated union rather than as text
(`CedarEmbeddableFieldValue` in `cee-public-api.ts`): a literal, a number, an ISO
temporal literal, an IRI with a label, a list of literals, or an attribute-value
field's named slots. An attribute-value field is read but not written — its slots are named
by the control that creates them. A standalone page break is described by its label
and type without creating form pagination.

<a id="cee-where-the-design-values-come-from"></a>

### Where the Design Values Come From

CEDAR's font stack, type scale, brand palettes and neutrals are published from
`cedar-design-tokens` as `@org.metadatacenter/cedar-design-tokens`, and its README is the reference
for them. Import the values with `@use '@org.metadatacenter/cedar-design-tokens/tokens' as tokens`.
Keep `node_modules` on the Sass load path, which `stylePreprocessorOptions.includePaths` declares beside
`src`. What stays in `src/_cee-layout.scss` is CEE's own — the trailing slot in a title row, the
card's inline gutter, and the size and gap of a toolbar control — because those measure a card no
other component draws.

The package must stay a `devDependency` that the published manifest never names. The reason is in
[NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md), under the release contract: the scope resolves
only from Nexus, which an embedding application installing public CEE from npmjs cannot reach.

The Material adapter uses M3 `mat.theme()` with explicit light color roles from
the package: primary 500, secondary primary 700, tertiary rust 500, pale brand
containers and shared neutrals. All typography roles use the shared px scale and
namespaced font stack. Supported component override mixins preserve 36px compact
controls, 48px comfortable fields and 28px editable choice rows with hit areas
contained within each row. Attribute name/value inputs have 16px of padding above
their form so floating labels clear the occurrence pager.
The system is emitted at each CEE/CEF shadow host so overlays inherit it too.
`THEMING.md` records the visual contract and `STYLING.md` the public compact-control
properties; Material's `--mat-*` variables remain private. The M3 browser suite
checks sentinel host overrides and overlays under a host root-font reset.

<a id="cee-building-the-web-component"></a>

### Building the Web Component

This is the real deliverable — a single JS file embeddable in any page.

```bash
export PATH="$CEDAR_HOME/.cedar/toolchains/node-v24.22.1-darwin-arm64/bin:$PATH"
npm run build:production
npm --prefix visual run bundle
```

The second step writes `visual/public/cedar-embeddable-editor.js` and a sidecar
manifest recording its sha256 and byte count, which the freshness guard and the
size gate both read rather than re-deriving.

The editor and the single field render into shadow roots that take the same
stylesheet, `src/app/modules/shared/directives/shadow-root.scss`. Declared as each
component's own style, it reached the bundle twice, because Angular keeps a
component's styles in that component's definition. `build:production`, `build`,
`start` and `test:coordinator` therefore first run
`scripts/compile-shadow-root-styles.mjs`, which compiles it once into
`dist-styles/shadow-root-css.ts`. The compilation repeats the one Angular's builder
gives a component stylesheet, so the text is what Angular embedded. `build` and `start`
pass `--development`, which leaves it unminified with an inline source map, as
Angular's development build leaves a component stylesheet. Every build
configuration in `angular.json` substitutes that module for an empty placeholder, and
the `ShadowRootStyles` host directive inserts it into each root, where Angular put a
component's own styles. Build through the npm scripts. A bare `ng build` uses whatever
an earlier run left in `dist-styles/`, and stops when nothing is there.

Do not join the build's output by hand. This used to read
`cat dist/cedar-embeddable-editor/{runtime,polyfills,main}.js`, and those are
Angular 14's filenames: the esbuild builder that arrived at Angular 17 stopped
emitting that set, so the command silently produced a truncated or empty bundle
rather than failing. `visual/resolve-build-output.mjs` decides what the build
actually emitted, and whether joining is even the right operation for it.

`cedarcli build this --wd "$PWD"` and `cedarcli build frontends` run this same pipeline, plus
the two installs and the staging step, from `build_command_list` on CEE's entry in
`cedar-cli/org/metadatacenter/config/ReposFactory.py`. Until August 2026 the CLI
instead reassembled the output itself with that hardcoded `cat`, which by then
truncated `dist-npm/cedar-embeddable-editor/cedar-embeddable-editor.js` to zero
bytes on every run — the redirection emptied the staged file before `cat` failed
on the missing inputs. The CLI has no separate copy of the packaging rules now,
so that class of drift cannot recur.

`cedarcli` selects the shared Node toolchain, provisioning it when no installed Node is the
pinned version, and verifies the actual interpreter against the repository requirement before
installing or compiling. The current baseline is 24.22.1.

`resolve-build-output.mjs` decides between two operations, and the difference is
scope rather than filenames. Webpack wraps each chunk in an IIFE, so joining them
shares nothing — note that `polyfills.js` alone carries a `"use strict"` prologue
ahead of its wrapper, which a self-containment test has to skip. The
`application` builder emits ES modules whose top-level names are only kept apart
by module scope; concatenating those into one classic script makes them global,
where they collide, and the file loads, runs, and fails inside Angular with
`Cannot read properties of undefined (reading 'lFrame')`. So `concat` requires
proof that every input wraps itself, and everything else is flattened through
esbuild instead.

<a id="cee-running-the-complete-test-gate"></a>

### Running the Complete Test Gate

CEE's tooling override pins `minimatch@>=7 <11.0.10` to `11.0.10`. Version 11.0.7 fixes
GHSA-cf2h-pxjq-68xw but remains affected by two newer advisories, so it is not the safe floor.
The December 1 update (`6e072377`) passed clean installs, production builds, lint, type checking,
1,325 unit tests, 7,180 domain tests and 116 coordinator tests. The audit has no remaining
`minimatch` advisory and no production vulnerability. Evidence is retained under
`.cedar/reports/cee-minimatch-20261201/`. Browser suites were not rerun for this tooling-only patch.

The subsequent `cross-spawn` lockfile update to 7.1.2 (`f1997991`) stays within ESLint's
existing compatible dependency range and fixes GHSA-ghv9-86vm-4v8m. Clean installation,
production builds and the same nonvisual gate passed on macOS (1,325 unit, 7,180 domain and
116 coordinator tests, plus lint and type checking). The full npm audit reports zero vulnerabilities,
including development dependencies. Evidence is under `.cedar/reports/cee-cross-spawn-20261201/`.
The Windows-specific security repair is supplied by the upstream package; Windows execution and
browser suites were not rerun for this lockfile-only update.


The canonical, non-interactive verification command is run from the CEE
repository root:

```bash
export PATH="$CEDAR_HOME/.cedar/toolchains/node-v24.22.1-darwin-arm64/bin:$PATH"
npm run test:ci
```

`scripts/test-gate.mjs` schedules independent stages within a bounded worker budget. The full
gate runs production build, lint, the three TypeScript programs, Vitest units with coverage and
the domain coverage harness. The real-template Angular/TestBed coordinator tier waits for the
build because they share Angular's cache. After all those stages pass, `test:visual:prebuilt`
runs the container browser/pixel suite against the built output, then `package:npm:prebuilt`
stages and verifies those same bytes. A failed stage fails the gate and stops scheduling further
work; stages already running may finish.

The final package stage leaves `dist-npm/` present and current. That directory is what a consumer
can be pointed at to try an unpublished build, by symlinking its
`node_modules/cedar-embeddable-editor` at it — described under "Getting a Local
Build Into the Frontends". A fresh clone has no `dist-npm/` until something stages
it, so **run the gate, or `npm run package:npm:prebuilt` alone, before expecting a
symlinked consumer to serve CEE.** Use `cedarcli check components` and the reactor selection
to identify each consumer's installed source; do not infer it from a historical release label.

`dist-npm/` used to be committed, and the stage used to be a drift check
(`check:staged`) rather than a staging step. That arrangement cost more than it
paid: the committed copy went stale the moment source changed and only caught up
when somebody deployed — three commits behind before one deploy, two before the
next — and once the label was bumped without a rebuild, one version named two
different bundles. Since the files are generated and the build is reproducible,
the copy in git was a second source of truth that could disagree with the first.
It is now ignored, and staging is what the gate runs.

Verification is still a byte comparison, which needs the build to be
reproducible: two clean builds of the same source were verified byte-identical
before this was wired in. It also needed the manifest to stop carrying a build
timestamp — that field made every rebuild differ even when the bundle did not,
which is precisely what let the old drift hide.

The domain fixtures are vendored under `harness/fixtures/`. Neither
`cedar-artifact-library` nor `cedar-test-artifacts` needs to be cloned or
checked out.

<a id="cee-getting-a-local-build-into-the-frontends"></a>

#### Getting a Local Build into the Frontends

For a complete current-source build, use [the reactor](#the-reactor). The symlink procedure below
is a focused edit loop; it does not replace reactor acceptance and must not overwrite an active
reactor selection. To publish an installable package, see
[Releasing a dev snapshot locally](#cee-releasing-a-dev-snapshot-locally).

Point the consumer at `dist-npm/cedar-embeddable-editor` — `ln -s` over its
`node_modules/cedar-embeddable-editor` — and staging is then necessary but not
sufficient. The symlink means a consumer *resolves* the freshly staged bundle, but
every consumer **copies** it into its own served output, so each needs a second
step:

```bash
# Angular Workspace — copy the installed CEE bundle
cd $CEDAR_HOME/cedar-workspace && npm run copy:cee

# Production monolith while migration is in progress
cd $CEDAR_HOME/cedar-template-editor && npx gulp copy:cee

# OpenView and Bridging — the copy happens during the Angular build
cd $CEDAR_HOME/cedar-openview/cedar-openview-src && npx ng build
```

**Verify the served bytes after changing a package or symlink.** A running development server
may retain an earlier copied asset. Restart it after staging; if it still serves stale bytes,
clear its Angular build cache and restart:

```bash
cd $CEDAR_HOME/cedar-openview/cedar-openview-src && rm -rf .angular/cache
cedarcli native restart frontend openview
```

The cache is gitignored and rebuilds itself, so deleting it costs a slower first
compile and nothing else. Do not trust the restart on its own: check the hash.

A stale bundle can look like a styling defect: an older OpenView-served CEE once lacked the font,
type scale and field icons present in Workspace. Compare served hashes before changing styles.

Ask what each host actually serves before believing anything about appearance:

```bash
curl -s http://localhost:4220/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.host-fonts.js | shasum -a 256
shasum -a 256 $CEDAR_HOME/cedar-openview/cedar-openview-src/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.host-fonts.js
curl -s http://localhost:4200/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
curl -s http://localhost:4201/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
shasum -a 256 $CEDAR_HOME/cedar-embeddable-editor/dist-npm/cedar-embeddable-editor/cedar-embeddable-editor.js
```

Compare each response with the same bundle variant in its installed package. The standalone and
host-font scripts intentionally have different hashes; Workspace's loader may select host fonts too.

Matching each served hash to its selected package proves which CEE build the host runs.
For the same component source, appearance can still differ with host configuration. OpenView sets
`readOnlyMode: true`, for instance, so it legitimately shows no bound hints and no
clear buttons. `window.cedarEmbeddableEditorVersion` names the build in a page
that is already open, but it reports the label rather than the contents: a staged
bundle keeps the version from its last release until one is cut, so two different
builds can both call themselves the same dev version. The hash is what
distinguishes them.

<a id="cee-releasing-a-dev-snapshot-locally"></a>

#### Publishing a Registry Dev Package

This procedure publishes a package for other installations to consume. Ordinary development
uses `cedarcli build frontends` (or `cedarcli test frontends` for checks only), which automatically
uses current local source without publication, version changes or pin updates. A development
build request requires no follow-up approval. Use the procedure below only for registry delivery.

Publish snapshots scoped to `@org.metadatacenter` on Nexus, never unscoped: Nexus's old unscoped
CEE lineage can outrank current releases in semver ranges. `scripts/npm-package.mjs` selects the
channel from `-dev.` in the version. Pass `--tag dev` explicitly because npm 11 ignores
`publishConfig.tag`; dry-run the same command first and verify the registry's dist-tags afterwards.

A snapshot is a real published version, so every frontend can name it and install
it, and anyone can fetch it later. Reads from Nexus are anonymous; only publishing
needs the credential already in `~/.npmrc`.

Version it `<next>-dev.<date>.<sha>`, where the commit is the one whose content
ships and the date is *that commit's*. Bump `package.json` and the two root
entries in `package-lock.json` — take care, since a dependency may legitimately
also be at the version being replaced — and set the load-trace stamp to
`'<YYYY-MM-DD HH:MM> <sha>'` naming the same commit. `check:npm-package` compares
the two and fails if they disagree. Then run the gate, stage, and publish with the
tag stated explicitly:

```bash
npm run test:visual && npm run package:npm:prebuilt
cd dist-npm/cedar-embeddable-editor && npm publish --tag dev
```

Each frontend then names the snapshot through an npm alias, because npm routes by
scope and this is the only package taken from Nexus:

```json
"cedar-embeddable-editor": "npm:@org.metadatacenter/cedar-embeddable-editor@<next>-dev.<date>.<sha>"
```

All seven manifests already carry the `@org.metadatacenter:registry` line an alias
needs. Install, then get the bundle into what each host serves:

| Host | Install | Then |
|---|---|---|
| `cedar-workspace` | plain | `npm run copy:cee` |
| `cedar-template-editor` | plain | `npx gulp copy:cee` (needs the profile sourced) |
| `cedar-bridging` | plain | restart the server |
| `cedar-openview` | plain | restart the server; publication alone materializes `cedar-openview-dist` |
| `cedar-component-demo` (Angular) | plain | nothing to deploy — it is not served here |
| `cedar-component-demo` (Ember, React) | plain | nothing — they run from source |

The three framework demos verify that `showDownloadMenu` reaches CEE by finding its
accessible Download button. Assert the control rather than a Material icon ligature:
CEE uses SVG icons, whose `mat-icon` text is empty. A correct rendered control can
therefore fail an old assertion for `file_download`. Run each demo's own tests after
advancing its public CEE pin; component checks and compilation do not cover those assertions.

The install is what places the new bytes for openview and bridging. Neither imports
CEE: each declares an asset glob that copies `cedar-embeddable-editor.js` out of
`node_modules`, and loads it through a script tag in `index.html`. A **running `ng
serve` still serves what it started with**, because a `node_modules` swap is not a
source change, so `ui-openview` and `ui-bridging` need restarting and the restart is
the deploy; the same `.angular/cache` caveat above applies to openview. The native
Workspace server and the monolith's Gulp server need no restart — each serves the file
`copy:cee` wrote, so there the copy is the deploy. A Workspace preview image must
instead be rebuilt and recreated because its CEE bundle was copied into the image.

`cedarcli build this` deploys nothing to any of them. It builds in an isolated
workspace and leaves the repository's own `dist/` untouched, so reach for it to prove
a host still compiles against the new bundle, not to put one in front of a server.

```bash
cedarcli native restart frontend openview
cedarcli native restart frontend bridging
```

Compilation is seconds, not minutes: `ng serve` reports `Compiled successfully` in
the frontend log — `$CEDAR_HOME/log/frontend-<name>.log` — and 400ms is typical for
an incremental rebuild. If a check still shows the old bundle after that, the
build is not what is behind; look at what is being fetched.

Then confirm, and **ask each host at the path it actually serves** — they differ,
and checking the wrong file reads exactly like a failed deploy:

| Host | Where the bundle is |
|---|---|
| Extracted Workspace (`cedar-workspace`) | `/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js` |
| Production monolith (`cedar-template-editor`) | `/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js` |
| openview | `/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js` |
| bridging | `/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js` |

Every host serves the bundle as a file, so compare sha256 against the staged one in
each case. That holds for the distributions too: a build copies the same file to the
same path rather than folding it into `main.<hash>.js`.

Compare the hash rather than the version, because a dev snapshot's two versions
differ by design. CEE stamps the bundle with the commit it was last versioned at, so
the snapshot published as `2.0.12-dev.20260913.96b2097` carries the stamp
`2.0.12-dev.20260911.448b9d2e`, and a check reading the stamp against the version
npm resolved fails a correct deploy. A bare semver is weaker still: the bundle holds
every dependency's version, so a `2.0.3` in it may belong to something else entirely.

```bash
# The four running servers. All four answer with the staged bundle's hash.
curl -s http://127.0.0.1:4220/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
curl -s http://127.0.0.1:4340/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
curl -sk https://cedar.metadatacenter.orgx/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
curl -sk https://workspace.metadatacenter.orgx/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
```

The committed distribution directories are a separate question, and asking them this
after a local deploy invites the false alarm this section exists to prevent. A train
or a publication writes `cedar-bridging-dist` and `cedar-openview-dist`; nothing done
locally does, so each keeps the CEE of the last one until then and answers with an
older hash while every running server is correct.

```bash
shasum -a 256 $CEDAR_HOME/cedar-bridging/cedar-bridging-dist/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js
```

<a id="cee-first-time-setup"></a>

#### First-Time Setup

CEE resolves the model library from
`@org.metadatacenter/cedar-model-typescript-library` on the BMIR Nexus, so no
sibling checkout is needed. Only that one package comes from Nexus; everything
else resolves from npmjs.org, and reads need no credentials.

```bash
cd ../cedar-embeddable-editor
npm ci
npm --prefix harness ci
```

The visual suite needs no install of its own: it runs in Playwright's container,
which carries the browsers, and installs its dependencies there against a named
volume. It does need Docker running.

The gate should report 0 lint problems and, on 26 August 2026, at least 223 unit tests,
2,897 domain tests and 473 Playwright tests.

Read those as floors rather than as targets. Their only use is catching a suite that
silently ran nothing — a filter matching no file, a project that failed to start —
so what matters is the order of magnitude, and a count well below one of these is
worth explaining before it is written down as the new figure. A count *above* it
needs no explanation and is not a reason to edit this line.

The Git history already carries three warnings about doing that anyway. It
once carried a Karma figure years after the move to Vitest; the numbers above
replaced a set that had drifted in both directions at once, low on unit and
Playwright and high on domain, because removing four snapshot recordings that
compared minted identifiers took the domain count *down*; and the Playwright figure
disagreed with the one in
[Running the visual baseline](#cee-running-the-visual-baseline) by 42. Prefer citing a date
and a floor to maintaining an exact number in more than one place.

Use the complete gate before pushing or opening a pull request. The focused
commands below are faster feedback while working on one layer.

<a id="cee-auditing-what-ships"></a>

#### Auditing What Ships

```bash
npm run audit:prod
```

`npm audit --omit=dev --audit-level=high`, and CI runs it as its own step after the
gate. `--omit=dev` because only runtime dependencies reach the bundle an embedder
downloads — the Angular CLI's tree is a hazard to a developer's machine, not to a
consumer. `--audit-level=high` because a moderate advisory against build tooling is
not worth stopping a release for, and the value of the step is that a failure means
something.

Deliberately **not** part of `test:ci`. It is the one check that can start failing
without anyone having changed anything, because it fails on a disclosure rather than
on a commit. Inside the gate it would break an unrelated pull request with an error
its author cannot fix there, and would teach people to expect a red gate for reasons
that are not theirs.

The supported frontend toolchain uses Node **24.22.1** and Angular **22.3.0** throughout: CLI,
build, core, CDK and Material. Angular's 22.3.0 builder selects Vite 8.3.8. The
development-server advisories against the Vite 8.3 line are fixed from 8.3.3, so no project
overrides Vite.

Every Angular frontend takes `@ngx-translate/core` 18.1. Release 18.1.0 deletes a language's
stored map before `reloadLang` fetches it again, and announces the deletion as a change to an
empty map. CEE therefore never calls `reloadLang`. When a host names a new language map source
after CEE has loaded its maps, CEE fetches each language through its translation loader and
stores it with `setTranslation`, which replaces the map and announces it once. OpenView,
Bridging and Monitoring register the service through its provider functions, and none of them
selects a language at run time.

On 2026-11-25 every registered modern frontend lock records no audit findings at any severity,
including development dependencies. The six low findings the TypeScript model library
used to carry came from GHSA-gcqx-w48m-w2h4, against `deepmerge` 4.3.1, which GitHub withdrew on
2026-11-16. Every one of the 24
registered frontend locks matches its reviewed baseline. The registered locks include the
Playwright test packages in the `browser/` directories of
Workspace, the Template Designer host, OpenView, Monitoring, Bridging, CETP and CED. Each
declares an empty `allowScripts` policy, because none of them locks a package with an
install script, and the train holds them to it as it holds every other registered lock.
The legacy Template Editor, whose npm dependencies are frozen, is separate from that result,
and its baseline records the findings its frozen tree carries.

The modern tool trees lift `minimatch` to 11.0.10, which fixes GHSA-3924-r96c-gp9w and every
advisory before it. CEE, CETP, CED and the TypeScript model library override
`minimatch@>=7 <11.0.10`, and the Ember and React demos override `minimatch@>=7 <11.0.8`, both
to 11.0.10. Workspace and the Angular demo carry no `minimatch` override, because their trees
resolve 11.0.10 without one. The model library also overrides `glob@>=9 <14.0.6`
to 14.0.6, and the Ember demo overrides it to 14.0.7. Each override leaves unaffected older API
majors in place. Remove an override when its upstream consumers select a patched version
themselves.

This toolchain passed the full frontend reactor, all three framework consumer demos,
local deployment, served-bundle verification and whole-stack smoke on 2026-10-29.
The existing visual baselines, test skips and declared search-coverage gaps were unchanged.

The security lock refresh selects `fast-uri` 3.1.9 throughout the modern frontend and
E2E tooling, `body-parser` 2.4.0 in the Ember demo, and a patched Zod 4.6.x in the React
demo. Review fresh audit details, including advisory identifiers and affected paths; a
matching severity count does not prove that the same advisories were reviewed. After
changing locks, run `cedarcli publish baselines --refresh` and review the resulting
`ops/build/frontend-train.json` diff. This updates train evidence; it does not publish packages.

The reactor, the in-place server-payload builds and the CEE demo gate install with
`NPM_CONFIG_STRICT_ALLOW_SCRIPTS=true`, as the train and every frontend CI workflow do. npm
then refuses a locked package with an install script that the package's `allowScripts` policy
does not cover. Each approval names an exact version, so a lock refresh that moves such a
package fails the next reactor run until its approval moves too. Compare the new release's
install script with the approved one (`npm view <package>@<version> scripts`) before moving
the approval. When the reactor substitutes a locally packed CEDAR package, it also denies that
package's scripts in the rewritten manifest. npm counts the design tokens' `prepare` script as an
install script of a file dependency, though a registry install never runs it.

Dependency rounds and lock refreshes leave the legacy Template Editor's npm tooling as it
is until the Workbench retires. On 2026-11-04 its lock reported 9 critical and 32 high
advisories, all in its Gulp and Karma build and test tooling, and a plain `npm update`
would have downgraded some of its packages, among them `request` and `tough-cookie`. The
CEDAR development packages it consumes still move with the other consumers. No npm audit
covers its vendored Bower assets.

**Never run `npm audit fix --force` here.** npm's idea of fixing the Angular
tooling is to walk it backwards: it proposed `@angular/cli@21.0.4` and
`@angular-devkit/build-angular@0.1002.1`, which is the *Angular 10* numbering —
adding 1,253 packages, removing 302, and undoing the upgrade march to silence
warnings about build tooling an embedder never downloads.

**Time a dependency bump against the release calendar, not against the advisory.**
A CEDAR platform release proves the CEE its train built byte-equivalent to the public
npmjs package. Until 2.0.30 the browser bundle embedded the root `package.json`, so a
changed range reached the shipped bytes even for a test-time dependency that never
runs in a host page, and the proof read it as an undeclared difference. Patching
vitest between a CEE release and the train that would consume it cost a second
public release, 2.0.9, carrying no code change at all. The bundle now embeds CEE's
version alone, so a range change alone no longer reaches it. A bump that changes
code the bundle compiles still does. Land such a patch after a release rather than
before one, or expect to cut the package again.

`npm audit fix` also declines a patch it could take. The advisory against vitest was
fixed in 4.1.11, inside the declared `^4.1.10`, and `npm audit fix` reported "fix
available" while changing nothing, because the newest candidate it saw was the 5.0.0
major and `--force` is forbidden here. Install the patched version by name when that
happens.

That is also why a failure here is not automatically a release blocker. Read the
advisory and ask whether CEE reaches the vulnerable path — when `lodash-es` 4.17.21
was flagged for `_.template`, `_.unset` and `_.omit`, CEE called only `cloneDeep`
and no advisory described anything it could reach. Upgrade anyway if a fix exists,
because a flagged package is one every embedder would otherwise have to reason about
alone; but the reasoning belongs in the commit message, not in a version bump made
on reflex.

<a id="cee-what-ci-runs"></a>

#### What CI Runs

`.github/workflows/test.yml` runs the same release gate on every pull request and
on pushes to `main`, `develop` and the `cee-angular-**` branches. It is split for
latency, not semantics: `prepare` builds once, verifies the staged npm package and
uploads `dist`; `gates` runs lint, type checking, unit, coordinator and domain coverage
and the runtime dependency audit concurrently with the build. Four `visual` jobs restore
that exact build and run Playwright with `--shard=1/4` through `--shard=4/4`. A shard
failure fails the gate, and `fail-fast` is off so one failure does not hide results
from the other three.

CEE's `visual/shards/reporter.ts` assigns the complete discovered inventory using Playwright's
public preprocessing hook. The longest estimated cases go to the least-loaded shard; the estimates
are mean durations per browser project/spec in `visual/shards/durations.json`. New cases always
enter the plan, using an existing group's estimate or a fallback. Stable test identities break ties,
and tests keep their normal project order inside each shard so workers reuse browsers. The suite
remains fully parallel; do not spread a shared-state serial journey across separate test cases.

Every shard retains its inventory hash, selected cases and execution results. The `visual-coverage`
job checks all four reports: their union must equal the complete discovered inventory exactly once,
with matching duration profiles and no failed or retried execution. Playwright reports a skipped
case as passed, so the check counts a skip as run only when `visual/shards/allowed-skips.json`
names the case, by project, file and title, with the reason it may be skipped. Any other skip fails
the check. The file names no case today, so every visual case must run. Publication depends on this
check as well as the four shards. CEE now uses zero retries locally and in CI; CI captures failure
screenshots, while `CEDAR_TEST_TRACE=on` enables full failure traces when investigating. Neither
the screenshot thresholds nor test assertions are relaxed. Reports and failure evidence remain
in the `cee-visual-shard-*` workflow artifacts for fourteen days. To refresh estimates deliberately,
download all four reports from one passing run, validate them with `visual/shards/check-results.mjs`,
then run `visual/shards/update-durations.mjs` over those reports. The visual README gives the commands.

The 2026-11-13 inventory comparison proved all 2,630 original cases occur exactly once in the new
plan, with every project and baseline unchanged. At four containers with two workers each on the
16-core workstation, two count-based controls took 489 and 493 seconds; the balanced runs took 366
and 373 seconds. Mean matrix wall time fell from 491.4 to 369.1 seconds, **24.9%**, without adding
workers. The old shard spreads were 243 and 247 seconds; the balanced spreads were 22 seconds in
both runs. All 10,520 executions passed without retries or skips, used the same production bytes
and pinned Linux image, and added no swap usage. Nineteen scheduler/inventory/worker-pool checks
also passed. These local observations include container setup and dependency installation; they
are separate from the hosted CI measurements. Raw reports, input identities, inventory proofs and
timing samples are under `.cedar/audits/2026-11-13-cee-shards/`.

Hosted [run 43398079163](https://github.com/metadatacenter/cedar-embeddable-editor/actions/runs/43398079163)
passed all gates at `3a260e23`, including the exact 2,630-case union with no skips or retries.
Its four visual jobs took 565, 563, 577 and 559 seconds: the longest fell to 577 seconds from
777 and 803 seconds in the two preceding measured controls, a **27.0%** reduction against their
790-second mean. The spread fell from 392/440 seconds to 18 seconds. The full workflow, including
the new twelve-second inventory gate and development publication, took 691 seconds versus
880 and 901 seconds before (**22.4%** below their mean). These hosted observations include runner
setup and artifact transfer, and comprise two historical controls and one balanced run; the four
local matrices above provide the repeated same-host comparison. The controls are
[43385934102](https://github.com/metadatacenter/cedar-embeddable-editor/actions/runs/43385934102) and
[43340276452](https://github.com/metadatacenter/cedar-embeddable-editor/actions/runs/43340276452).
The local CI registry also includes `test.yml:visual-coverage`, so local CI checks the same union.

The local `npm run test:ci` runs the same checks with a bounded stage scheduler;
`CEDAR_TEST_WORKERS=1` serializes it. Two of CI's
choices are deliberate and expensive to rediscover.

**The runner is `ubuntu-24.04-arm`, and the visual suite runs in a container.**
Screenshot baselines record a machine's text rasterisation as much as the
application's rendering, so recording on a laptop and checking on a runner
compares two things that were never going to agree. Measured on 2026-08-16, that
boundary moved 7 of 106 baselines by 124 to 393 pixels, and a `maxDiffPixels`
budget of 120 had been papering over it. `visual/run-in-container.sh` puts both
sides in Playwright's own image, so the baselines are `-linux`, the budget is
zero, and a diff can only mean CEE draws something different.

Two consequences worth knowing before changing either. The runner must be arm64,
because the script asks for `linux/arm64` and an x86_64 runner would rasterise
differently and put the problem back without saying so. And the image tag in that
script can move every baseline at once, so treat a bump the way an OS upgrade used to
be treated. Run every container suite on the new image first, and re-record only what
it moves, deliberately. The move from `v1.63.0-noble` to `v1.64.1-noble` on 19 October
2026 moved none of the 247 CEE, CED, CETP and Workspace baselines, and the move from
`v1.64.1-noble` to `v1.66.0-noble` on 10 December 2026 likewise moved zero baselines across
all four container suites while clearing the `1.65.1` WebKit pointer-event regression on CETP
and Monitoring.

This was `macos-15`, pinned so a runner bump would not move the macOS baselines,
and specifically not `macos-14`, where Playwright served a WebKit frozen at v2251
against a driver expecting v2336 — `Page.overrideSetting: PushAPIEnabled` is
unimplemented there and every `newPage()` in the webkit-smoke project failed.
Linux builds are current, so that constraint left with the runner. macOS runners
cannot host a Linux container either way.

**One Node version, 24.22.1, for the whole job.** It used to change midway —
build on 16.20.2, switch to 20.20.2, reinstall, then test the already-built
`dist` — because Angular 14's toolchain and the Playwright the suite needs did
not accept the same version. Angular 15 onwards do, so the split went at that
hop, and the dist that ships is now produced on the same Node that exercised it.

Lint runs first, as the opening stage of `test:ci` rather than as a separate CI
step, so the gate has one definition locally and in CI. Warnings do not fail the
build. Lint covers source and visual TypeScript; `typecheck` runs strict, no-emit
programs for source, the domain harness and the visual suite. Playwright transpilation
is not the visual suite's type checker.
The toolchain matches the framework — `angular-eslint` 22, `typescript-eslint` 8,
ESLint 10, flat config in `eslint.config.mjs`.

**Four Angular rules are off, and three of them are decisions rather than debt.**
Angular 22's rule set reported 413 errors, of which 411 were `prefer-control-flow`
(203), `prefer-inject` (118), `prefer-standalone` (47) and
`prefer-on-push-component-change-detection` (43). Each asks for an architectural
rewrite that is tracked elsewhere or placed out of scope, and a gate nobody can
pass gets ignored rather than fixed. The OnPush one is not deferred but wrong for
CEE: the coordinator mutates model objects in place and the component tree reads
them under eager change detection, so OnPush would stop parts of the view updating.
Obeying it would undo by hand the Angular 22 migration that stamped `Eager` onto all
46 components. Moving to OnPush means moving to immutable updates or signals first.

**A lint upgrade proves nothing until the gate is shown to still fail.** Before the
toolchain moved, deliberate violations of `eqeqeq`, `banana-in-box`,
`no-unused-vars` and `prettier/prettier` were each confirmed caught under the old
`@angular-eslint` 14 — which was enforcing Angular 14's rules correctly on a
TypeScript three majors past what its parser declared support for. The same four
probes pass now. Re-run them after any future toolchain move.

After every required gate passes, development commits publish their staged scoped package to
Nexus. Public npmjs releases remain a separate procedure — see [Release](#cee-release) below.

<a id="cee-running-the-domain-test-harness"></a>

### Running the Domain Test Harness

The harness depends on the published model library, resolved from Nexus like
CEE's own dependency, so no local build of it is needed.

```bash
export PATH="$CEDAR_HOME/.cedar/toolchains/node-v24.22.1-darwin-arm64/bin:$PATH"
npm run test:domain
```

Expect **over 5,800 passing** on `develop`, 5,821 on 28 October 2026. For watch
mode, run `npm --prefix harness run test:watch`.

A green run here means CEE agrees with itself. For whether its output is
actually a valid CEDAR instance, see
[Checking output against the CEDAR model](#cee-checking-output-against-the-cedar-model).

<a id="cee-coverage"></a>

#### Coverage

```bash
npm run test:domain:coverage
```

Over `shared/factory`, `shared/handler`, `shared/util` and `shared/validation` —
the domain layer the harness actually targets — expect roughly **95%
statements**. The rest of `shared/` is Angular services, REST response models
and pipes, which the harness does not load and should not, so the headline
number for all of `shared/` is meaningless.

Coverage is enforced by directory rather than against that misleading
aggregate. All four carry a 90% statement and 85% branch floor. These grouped
thresholds are part of `npm run test:ci`, so a domain regression fails CI even
when every test assertion still passes.

The broad floors are backed by focused tripwires where churn is most dangerous.
The domain harness holds `ActiveComponentRegistryService` at 75% statements / 65%
branches and `TemplateRepresentationFactory` at 95% / 95%. The root unit suite
holds the artifact-input coordinator at 90% statements / 85% branches, the config
coordinator at 95% / 95%, and the wrapper at 70% / 60%. Do not replace those with
one global percentage: a heavily covered serializer can otherwise conceal an
untested artifact transition or widget-sync branch.

Branches sit below statements because Vitest has counted them differently since
version 4, not because the suite is weaker. Version 4 replaced the old V8 mapping
with AST-aware remapping and offers no way back, and source that cleared 90%
everywhere under Vitest 1 measured 86.6 to 91.5 under 4. No test was removed and no branch
stopped being exercised — branches the old mapping never counted are now in the
denominator.

Read the *never-called-function* list rather than the percentage. That is what
found the attribute-value hole in August 2026 — three functions no test had ever
entered, one of them the widget's delete button — and, right after it, a bug
that had been losing everything inside an element on reload.

To run one file (note: paths are relative to the repo root, not `harness/`,
because `vitest.config.ts` sets `root` to the repo):

```bash
npm --prefix harness run test -- harness/test/controlled-terms.spec.ts
```

<a id="cee-reading-a-template-from-yaml"></a>

#### Reading a Template from YAML

CEE parses templates through the CEDAR Model TypeScript Library, which reads
YAML into the same model it reads JSON into — so a template written either way
produces the same form. `harness/test/format-independence.spec.ts` checks that
over all 37 corpus templates, and `harness/test/instance-output.spec.ts` checks
the same for the instance CEE emits.

If either starts failing after a change to the parser or the emitter, the
question to ask is which of the two formats the new code is quietly assuming.

<a id="cee-opening-a-legacy-production-instance"></a>

#### Opening a Legacy Production Instance

Some stored instances predate repository minting for element occurrences and
carry `"@id": ""` on an occurrence. CEE deliberately gives only that legacy
shape a compatibility path. At its input boundary it clones the host's object,
uses the model reader's node classification to distinguish occurrence
containers from link and controlled-term values, and changes a blank occurrence
identifier to `null`. It never mutates the object supplied by the host. The
ordinary server PUT then recognizes the defect in the stored instance and mints
the repository identifier; the same blank introduced against a clean stored
instance is rejected.

Do not widen this exception. A blank root artifact identifier, a blank link or
term identifier, and a blank value in a new instance remain errors. Strict model
readers also continue to reject a blank occurrence identifier. The February
2024 TypeScript compatibility reader is the matching library path: it opens the
legacy occurrence with a warning and writes `null`. The regression contract is
in `harness/test/occurrence-identity.spec.ts`.

Deserialization failure at the custom-element boundary is fail-closed. CEE sends
an actionable error through `eventHandler`, renders no replacement empty form,
and does not spend the instance's set-once claim; the host may correct the value
through the same input. This applies to both `instanceObject` and the instance
inside `templateAndInstanceObject`. The browser regression is in
`visual/tests/render.spec.ts`, beside the other set-once input tests.

A successful first form render calls `eventHandler.ready()` exactly once for the
element. A rejected artifact calls no readiness callback, and attaching a handler
after rendering does not replay one; hosts that use it register the handler before
the artifact. The visual host still waits for fonts and layout after that signal,
because screenshot stability is a stronger condition than editor readiness.

Artifact intake has one owner: `ArtifactInputCoordinator` in the wrapper. It parses
an instance and builds a candidate `DataContext` / `HandlerContext` before publishing
anything, then advances one artifact revision. A rejected candidate changes neither
the live state nor the set-once claims. The inner editor receives those completed
contexts plus the revision and must not deserialize the raw host inputs again.
`WrapperConfigCoordinator` owns the independent configuration lifecycle and reapplies
the one accepted config whenever artifact intake publishes a replacement context.
Keep those responsibilities separate: artifact arrival order must not become config
state, and the renderer must not become a second parser.

Model-to-widget synchronization has one owner: the wrapper-scoped
`RenderSchedulerService`. Artifact input, multi-instance paging and mutation, and
page-break navigation update model state synchronously and schedule their registry
push with Angular's `afterNextRender`. Each schedule advances a generation and
cancels the previous one, so rapid inputs cannot apply stale state to a newer
component tree. Destroying the editor scope cancels pending work. Do not introduce a
local `setTimeout` to wait for a widget; schedule the whole post-render transition
through this service instead.

Model-to-host mutation reporting also has one owner: `HandlerContext` reports a
successful field or multi-instance operation to the wrapper, and the wrapper compares
the serialized instance and quality report with the last state it published before emitting a
composed, bubbling `change`. This is a model contract, not forwarded browser traffic:
focus, blur, paging, read-only controls and a no-op write emit nothing. The detail is
`CeeChangeDetail` and carries the operation, component path, value, validity, full
data-quality report, title and description. Field mutations also invoke the optional
`eventHandler.valueChanged(path, value)` callback. Unfinished edits can change validity without
changing serialized metadata, and must also notify the host. Keep the state comparison
at the wrapper boundary; reporting directly from widgets will miss non-native controls
and will duplicate events when control implementations change.

CEE deliberately does not own a dirty flag. The CEDAR workspace knows when persistence
succeeded, so `CeeDirtyTrackerService` in `cedar-template-editor` snapshots
`cee.currentMetadata` after load and after a successful create/update, then structurally
compares that baseline after every CEE model-change event. An edit therefore marks the
workspace dirty, an exact revert clears it, and a successful save establishes the new
baseline. The service's unit spec pins those three transitions and defensive copying;
the CEE browser suite's `host change notifications` group pins text, Material choice,
controlled-term, temporal, multi-instance, paging and read-only behavior in both viewport
projects. It lives in `visual/tests/host-change.spec.ts`, separate from the broad rendering
matrix, and uses the typed driver in `visual/tests/support/host.ts`; extend it whenever a
new mutation path is added rather than putting host API assertions back into
`render.spec.ts`.

Initialization is part of that contract. A canonical loaded instance emits no change.
If rendering has to normalize an existing temporal value to the field's declared storage
granularity, the serialized instance really did change, so CEE emits the corresponding
`valueChanged` event during initialization. A host that wants to observe that must install
its listener before assigning the artifact. The runtime assertion covers every required
`CeeChangeDetail` member, while the shipped custom-element declaration gives
`addEventListener('change', ...)` a `CustomEvent<CeeChangeDetail>` parameter. The legacy
`eventHandler.message` member has never been emitted and is deprecated until the next
major version removes it.

Shared Angular subscriptions use `takeUntilDestroyed` with the component's
`DestroyRef`; do not add component-local `Subscription.EMPTY` or `destroy$`
variants. The coordinator tier creates and destroys the real editor repeatedly and
requires its scoped widget registry to return to zero on every cycle. Add equivalent
teardown assertions when a new scoped registry, overlay owner or scheduler is added.
This rule includes delayed widget work: external-authority and controlled-term lookup
debounces, autocomplete panel-closing subscriptions, deferred panel opens and transient
revert/clear hints all terminate with the field. Their direct unit specs destroy the
injection scope while each kind of work is pending.

`harness/test/view-sync.spec.ts` is the model-to-widget contract. Its table covers
editable and read-only rendering for text, numeric, temporal, link, external
authority, controlled-term and checkbox values across a multi-element occurrence
whose next child is missing. `harness/test/pagination-invariants.spec.ts` enumerates
every content/page-break sequence through six children, including leading, trailing
and consecutive breaks. Extend those matrices when adding a new value shape or
navigation state; a one-off happy-path spec is not a replacement.

Multi-instance navigation state also has one owner:
`HandlerContext.multiInstanceObjectService`. `DataContext` owns the template and the
instance document; it does not keep a second reference to the navigation tree. The
tree alternates deliberately between two typed shapes: a `MultiInstanceInfo`
container maps child component names to their state, and each
`MultiInstanceObjectInfo` holds that component's cursor plus one child container per
element occurrence. Containers use an internal `Map`; component names are not
dynamic properties on a class. Occurrence counts remain derived from the live
instance, while cursors remain UI state. Rebuilding records the exact
template/instance pair so the inner editor does not reconstruct the same tree after
`DataContext.setInputTemplate` has already done so.

The data quality report never reads those cursors. It walks the instance itself,
entry by entry, so the page and the entries on screen cannot change what it reports,
and each problem records the entry taken at each repeating field or element along its
path, outermost first, as `occurrences`. That is the location `reveal` consumes, and
the same bad value in two entries is two problems. Each existing containing element
must satisfy a required field; one filled element cannot satisfy an empty sibling.
The counters count declarations, with a declaration complete only when all its
containing elements satisfy it. A repeating field needs at least one answer within
each containing element. An omitted optional repeatable list can represent an empty answer;
an absent property required by the artifact structure is a `missingProperty` error. Raw input is
checked before export completion can supply empty slots. The location contract is in
`harness/test/report-locations.spec.ts`.

`HandlerContext.validation` owns validation coordination. Loads and mutations rebuild
the report before notifying the host. Stored data is checked by the pure report walk
and `FieldValueValidator`; unfinished date/time and attribute-name drafts are keyed
by their actual occurrence node, so paging cannot relocate them, copying duplicates
them independently, and deleting a branch removes its issues. Attribute deletion
uses the accepted name and removes its sibling value before publishing a change.
Required answers, minimum counts, provisional unnamed attribute rows and well-formed values outside
their constraints carry `severity: warning`. Malformed typed values, malformed stored attribute names,
missing structural properties and inconsistent template constraints carry `severity: error`.
Both affect `isValid`; the common instance policy supplies `canSave`, `structurallyValid` and
`blocksSave` for hosts, while the template policy blocks inconsistent defaults.

JSON input recovery preserves malformed field IRIs and well-shaped numeric,
temporal and IRI defaults for correction instead of rejecting the entire form.
Malformed element atoms are reported at their occurrence and replaced only when a
user edits a child field. Envelope identifiers still use the model reader's strict
boundary; unsupported shapes can require a corrected input. An instance naming a
different template remains invalid. The YAML parser retains the model library's
strict default validation.

`harness/test/validation-state-matrix.spec.ts` crosses depth 0/1/3/6, read-only/editable
loads, all seven numeric types, bounds, malformed identifiers/defaults and repair/reload.
`validation-state.coordinator.spec.ts` uses real Angular widgets for draft navigation,
copy/delete and recovery; the browser matrix checks the shipped bundle and host events.

<a id="cee-running-against-the-old-template-parser"></a>

#### Running Against the Old Template Parser

**Historical.** The hand-written JSON walk was kept alongside the
library-backed parser during the migration so the whole suite could be run
against either, which is what caught most of the defects. Both walks were
deleted once the swap had settled, and `CEE_TEMPLATE_PARSER` /
`CEE_INSTANCE_READER` no longer exist. On `develop` — before the migration —
the walk is the only implementation:

```bash
CEE_TEMPLATE_PARSER=json-walk npm test
```

Expect the same count either way. Four rendered list fields across the corpus
genuinely differ — `multipleChoice` normalised against the property's
cardinality rather than copied verbatim — and `harness/test/corpus.spec.ts`
names them one by one, so a difference that stops happening fails as loudly as a
new one. Run this before and after anything that touches
`factory/model-library-template-parser.ts`.

<a id="cee-checking-output-against-the-cedar-model"></a>

### Checking Output Against the CEDAR Model

Everything above checks CEE against itself. This checks it against the model.

The distinction is not academic. In August 2026 the harness had 1,488 passing
tests, including a pair that compare CEE's JSON output against its YAML output
and find them equivalent — and **zero** of the 37 instances CEE produced
validated against the template it built them from. The tests all agreed with
each other. None of them asked the model.

<a id="cee-why-a-template-can-validate-its-own-instances"></a>

#### Why a Template Can Validate Its Own Instances

A CEDAR template *is* a JSON Schema (draft-04) for its instances. Not a
description of one — the document itself, `properties` and `required` and all.
That is exactly how `cedar-model-validation-library` validates an instance:
`CedarValidator.validateTemplateInstance(instanceNode, schemaNode)` hands the
template to a JSON Schema validator as the schema.

So there is nothing to derive and no mapping to trust. Any draft-04 validator
can answer the question.

<a id="cee-the-canonical-check--cedar-model-validation-library"></a>

#### The Canonical Check — cedar-model-validation-library

`cedar-model-validation-library` is the arbiter. When it and anything else
disagree, it wins.

It needs **JDK 17** — the POM enforces `[17,18)` and will refuse 21 or 23 with
`RequireJavaVersion` — and its parent POM `org.metadatacenter:cedar-parent`,
which resolves only against the CEDAR nexus. Clone and `./mvnw install`
`cedar-parent` first if you have not; the public repos return 402 for it.

```bash
cd ../cedar-model-validation-library && export JAVA_HOME=$(/usr/libexec/java_home -v 17) && ./mvnw test
```

Expect **220 passing, 7 skipped**.

Its own fixtures are the thing to read: `src/test/resources/instances/*.jsonld`
paired with `src/test/resources/templates/*.json`, and
`TemplateInstanceValidationTest`, which is nine `shouldFail` cases each deleting
one required key. That list is the definition of the instance envelope.

The `scripts/validate-*.sh` wrappers do not currently run — they call `python`
rather than `python3`, want a `jsonschema` module that is not installed, and
point at a `template-schema.json` that is generated rather than committed.

<a id="cee-running-the-gate-on-one-artifact"></a>

#### Running the Gate on One Artifact

**This is the gate production artifacts have to pass**, so being able to point it
at an arbitrary file matters more than the test suite passing. You do not need to
add a fixture to the Java suite to do that: the library already ships runnable
entry points under `org.metadatacenter.model.validation.exec`, and
`ops/artifacts/cedar_validate.sh` wraps them.

```bash
ops/artifacts/cedar_validate.sh instance path/to/template.json path/to/instance.jsonld
```

```bash
ops/artifacts/cedar_validate.sh template path/to/template.json
```

`element` and `field` take one file the same way. The first run resolves and caches
the dependency classpath under `target/`; after that a check is about 0.3s, fast
enough to loop over a directory of artifacts. The library is compiled again whenever
a file under its `src/main`, or its POM, is newer than the last compile, so a verdict
never comes from classes older than the checkout.

**Exit status is the point:** `0` valid, `1` invalid, `2` could not run. The
library's own mains print `Instance is invalid` and still exit `0`, which is
useless in a pipeline, so the script re-derives the verdict from the output. Check
the status rather than grepping the text.

It locates `cedar-model-validation-library` via `$CEDAR_HOME`, then
`CEDAR_VALIDATION_LIB`, then the sibling checkout, and needs the same JDK 17 as
above — which it will find itself if `JAVA_HOME` is unset.

What a real rejection looks like. The location is a JSON pointer into the
instance, which is what makes it actionable:

```
Instance is invalid. Found 1 error(s)
[ERROR]: object has missing required properties (['@id']), location: /
```

<a id="cee-the-same-check-in-the-harness"></a>

#### The Same Check, in the Harness

Running Maven is not something to do per-edit, so the domain harness runs the
corresponding checks on every `npm run test:domain` and `npm run test:ci`.
`harness/src/instance-conformance.ts` keeps the two validators explicit and
independent:

- `validateWithModel` parses the template and instance through the TypeScript
  model library and runs `InstanceValidator` over the result.
- `validateWithRawSchema` runs the exact emitted JSON-LD against the untouched
  Draft-04 template with `ajv-draft-04`, before a model reader can normalize a
  legacy shape or repair a contradiction.

The two specs that exercise those adapters are:

```bash
npm --prefix harness run test -- \
  harness/test/instance-conformance.spec.ts \
  harness/test/instance-schema-population.spec.ts
```

`instance-conformance.spec.ts` builds fresh and populated instances across the
field/cardinality matrix and builds an empty instance for each of the **37 corpus
templates**. Every corpus template must report **zero model errors**. There is no
exception list and no partial-pass corpus contract; the populated matrix separately
pins the expected incomplete-state errors for part-filled choice fields.

`instance-schema-population.spec.ts` is the complementary saveability gate. It
populates every value-bearing field through the real CEE handler, crosses
single/multiple field cardinality with all seven root and one-/two-level element
placements, and requires **zero errors from both validators**. Both verdicts are
needed: in August 2026 the model-only path hid stored multi-select fields whose
widget semantics emitted arrays while their raw JSON Schema still required an
object; the resource server rejected those instances on save. The exact captured
nested template and all five placements from that incident are permanent
regressions in the same file. `template-consistency.spec.ts` separately scans
the independent, HuBMAP, and visual corpora for any checkbox, attribute-value,
or `multipleChoice: true` list field not declared as an array.

<a id="cee-where-the-java-tie-break-is-recorded"></a>

#### Where the Java Tie-Break Is Recorded

The harness does not mirror the Java library's fixtures or maintain an ajv/Java
agreement suite. When the two TypeScript-side checks leave a model question in
doubt, run the canonical library through `ops/artifacts/cedar_validate.sh` and record the
measured verdict in the focused regression whose behavior depends on it. The
comments and paired cases in `harness/test/cardinality.spec.ts` are the current
examples: they name the artifact mutation, the Java command and the distinct
verdicts for an omitted element and an empty array.

That keeps the Java decision beside the CEE behavior it settles without vendoring
another repository's conformance fixtures into this one. `ajv-draft-04` remains
an independent server-facing check, not a substitute for the canonical validator.

<a id="cee-when-to-run-which"></a>

#### When to Run Which

Change the emitter, the envelope, or `data-object-builder.handler.ts` →
run both conformance specs above, which the domain and unified gates run anyway.

Upgrade the model library, take a new CEDAR release, or find yourself arguing
with the harness about what the model requires → run Maven. Use
`ops/artifacts/cedar_validate.sh` for the disputed artifact and write the Java verdict into
the focused regression it settles.

About to put an artifact into production, or holding one artifact whose verdict you
actually need → `ops/artifacts/cedar_validate.sh`. This is the gate itself rather than an
approximation of it, so when the question is "will this be accepted", it is the
only answer that counts. Reach for it in preference to reasoning from the schema:
a draft-04 validator agreeing with it is evidence, not proof, and the two have
diverged before.

<a id="cee-running-the-visual-baseline"></a>

### Running the Visual Baseline

Screenshot and browser-behaviour regression against the production bundle. The
focused root command builds a fresh `dist/`, prepares the visual fixtures and
runs Playwright:

```bash
export PATH="$CEDAR_HOME/.cedar/toolchains/node-v24.22.1-darwin-arm64/bin:$PATH"
npm run test:visual
```

For first-time installation, including the Chromium browser binary, use the
[complete gate setup](#cee-first-time-setup). If running from `visual/` directly,
the equivalent commands after a production build are:

```bash
cd visual
npm run prepare:all && npm test
```

Expect **over 770 passing** in about a minute and a half — 774 on 2 October 2026,
497 on 3 September. The count grows as tests are added; treat a *fall* as something to
explain. `prepare:all` re-concatenates the
bundle from `../dist` and regenerates the template fixtures; run it after any
rebuild.

The browser files are divided by contract. `render.spec.ts` owns the broad visual,
layout and remaining integration matrix; `temporal.spec.ts` owns the time-picker and
temporal-normalization behavior; `host-change.spec.ts` owns the public mutation event.
Shared host operations belong in the typed `tests/support/host.ts` driver. Keep new tests
with the contract they extend instead of growing `render.spec.ts` back into the only suite.

`npm test` refuses to run when `../dist` is newer than the prepared bundle in `public/`.
External-authority and BioPortal tests also check each widget's typing, blur and selection
behavior, which screenshots and the domain harness cannot establish.

To accept an intentional visual change:

```bash
npm run update:visual
```

That re-records inside the container, which is the only place a baseline means
anything. `npm --prefix visual run update` still exists and writes baselines for
whatever machine you are sitting at — on a laptop that is a `-darwin` file no CI
run will ever read.

Review every changed PNG before committing — a baseline update asserts the new
rendering is correct.

<a id="cee-when-a-baseline-passes-and-is-still-wrong"></a>

<a id="when-a-baseline-passes-and-is-still-wrong"></a>

#### Reviewing Visual Baselines

##### Independent application UI review

Browser suites establish behavior. They cannot say whether a rendered screen serves the person
using it. The independent UI review supplies that judgment from a reviewer who has not seen the
implementation. `cedarcli test ui-review` captures every state in a maintained catalog from the
current local build, a fresh reviewer inspects the evidence and writes a review, and the command
validates that review against the evidence. A successful capture means the evidence is ready for
review. It does **not** mean the interface passed.

###### Capturing

`cedarcli test ui-review --app designer|field-designer|workspace|metadata-editor|openview|all --plan` prints the
catalog and the browser profiles. The default application is `designer`. Capture against the current local
frontend build:

```bash
cedarcli test ui-review --app all --output /absolute/path/to/new-run
```

Capture holds the shared local-stack lock from the provenance check through collector cleanup.
It waits for reactor deployments, whole-stack smoke and load tests that use that lock, and prevents
a coordinated deployment from replacing the interface midway through capture. Native lifecycle
commands currently bypass this lock: finish capture and smoke before invoking `cedarcli native
start`, `stop` or `restart`. The backend roadmap tracks this coordination gap. Planning, sealing, validation
and coordinated review of existing evidence remain offline and do not take the stack lock.

`all` collects the five applications in turn, keeping each application's evidence in its own
subdirectory. The root `index.html`, `summary.json` and `coverage.json` link and summarize the
packets, and a failure in one application does not skip the others. Together they cover the
Designer with CED, CEE in its Preview and the term picker, Workspace, the Metadata Editor and
OpenView. Monitoring and Bridging have no collector, so review their pages separately after a
design-token change. Capture runs Chromium
with a mouse by default. `--profile webkit-touch` captures the same catalog in WebKit as a touch
device, where nothing can hover and every activation is a tap. Each packet records its profile and
the browser engine that ran, and capture stops if the two disagree.

Collectors also isolate independently initialized journeys within an application. If one fails,
its failed and unreached states remain incomplete; subsequent independent journeys can still
contribute screenshots. Recovery releases held responses and temporary request faults, leaves the
failed document, then releases any pressed pointer. The context's fixture-write guard remains in
force. A failed cleanup stops that application's collector instead of continuing with an unknown
request state. Dependent steps within the failed journey are not resumed or claimed as captured.

Run the affected application's capture after a UI change has been built and deployed. Use
`--app all` for shared-component and design-token changes and before accepting a cross-application
UI batch, and capture the touch profile after changes to phone or tablet layouts, reviewing it as a
packet of its own. CI runs the harness tests only. It does not launch the local stack or appoint a
reviewer, so capture, review, seal and calibration stay explicit steps.

The command requires a current reactor selection. Run `cedarcli build frontends` when product
source **content** has changed. A commit of already-built bytes needs no new build, since
provenance reports revision and dirty-state changes separately. Capture checks source content and
the selected build before and after, verifies installed packages and served bytes, and requires
stable inputs throughout. `--diagnostic` permits capturing the previously deployed runtime while
sources are newer. Such a packet can hold useful findings but can never receive an acceptance pass,
so do not use it to claim current-source verification. `--plan`, sealing and review validation do
not build, deploy, sign in or create fixtures.

The 27 November 2026 catalog captured 827 Chromium states in 997 collector seconds (about
16.6 minutes), and 816 touch states in 809 seconds (about 13.5 minutes). These are the sums of the
successful application captures, excluding preflight, calibration generation and unsuccessful
attempts. Allow additional time for those steps; building and independent review are separate.

| Application | Chromium seconds | Touch seconds |
| --- | ---: | ---: |
| Designer | 352 | 278 |
| Field Designer | 84 | 65 |
| Workspace | 177 | 150 |
| Metadata Editor | 295 | 235 |
| OpenView | 80 | 61 |

###### Known-state inventory

`cedarcli test ui-review-inventory --output /tmp/state-inventory.json` reports known visual
conditions separately from browser/width variants. Add repeated `--capture PATH` arguments to
measure available evidence. It reads local source anchors and frozen files only; it does not build,
start browsers, contact services or publish anything. A condition is `captured` only when every
catalogued variant has complete, current-at-capture source/served evidence, unchanged evidence
hashes and calibration images. Failed packets stay `blocked`; absent evidence stays `not-captured`
or `partially-captured`. This is not a current-deployment attestation or independent review.

`ops/e2e/ui-review/state-inventory.mjs` combines catalogued conditions with explicit source-backed
missing conditions and existing journey references. Width suffixes are collapsed only when they
match the catalog's declared width; field types and other content differences remain distinct.
The latest validated inventory (November 30) has **573 captured conditions**, **2,091 required
browser/width variants**, and **zero unimplemented conditions in the known inventory**. The review
board displays **1,052 Chromium and 1,041 WebKit touch images**: 2,093 in total, including one
supplemental Workspace image per profile. Width/browser variants are not independent workflows,
and these counts do not enumerate every possible application state.

| Application | Known conditions | Chromium required | WebKit touch required |
| --- | ---: | ---: | ---: |
| Designer | 207 | 302 | 300 |
| Field Designer | 83 | 141 | 139 |
| Workspace | 94 | 222 | 219 |
| Metadata Editor | 151 | 299 | 297 |
| OpenView | 38 | 87 | 85 |
| Total | 573 | 1,051 | 1,040 |

The recovery/access expansion adds 99 conditions to the earlier 474: 50 in Designer, 16 in Field
Designer, and 33 in Metadata Editor. Shared behavioral journeys capture outages, lost save replies,
expired SSO and real credential entry/refusal, retained-draft restoration, permission loss/regrant,
denied create destinations, and real same-tab account switching. Both widths (1440 and 375) and
both profiles exercise the new checkpoints. Each checkpoint retains behavioral assertions and links
to the other states in its flow. Fixture writes pass through the capture ledger and browser mutation
guard; permission changes use the real backend. Capture rejects a nonempty password control before
writing any evidence, including a failed checkpoint's diagnostic screenshot.

The latest refresh captures all ten application/profile packets against runtime graph
`7287f88d748b56f6b9a38a2e549b8d1ea2cf3a8a625f27c85822afc1e5224932` under
`.cedar/reports/ui-review/editor-layout-20261130/{chromium,webkit-touch}/APP`.
The current selection and complete validation are in
`.cedar/reports/editor-layout-20261130/{selected,validated-packets,final-inventory}.json`.
Every selected packet has zero incomplete states, unexpected runtime errors and cleanup errors,
with verified source/served identity, frozen-file hashes and calibration. This is current-at-capture
evidence, not an ongoing deployment attestation.

These packets await independent review. Automatic check groups (Chromium/touch) are:
Designer 0/0, Field Designer 0/0, Metadata Editor 11/12, Workspace 0/0, OpenView 0/0.
Repeated groups across profiles are not separate underlying defects. The refreshed Designer
packets verify the current header alignment, equal control heights and centred single-line textareas.
The Metadata groups remain raw scroll-edge findings: controls partly obscured by the sticky bars,
not blanket exceptions to the target-size check. Revealing each probed control clears its size/spacing
warning and gives it an unobscured pointer/touch target. The host also reveals an obscured focused
control, including focus moves within CEE's shadow root that do not reach a document listener.
It leaves visible fields, modal controls and the ordinary layout unchanged.

Run the focused regression from the native profile with
`npm --prefix "$CEDAR_HOME/cedar-development/ops/e2e" run smoke:metadata-targets -- --output=/absolute/new-directory`.
It refuses to overwrite evidence and retains raw findings. The latest run passes 32 states and 32
target rechecks across both browser profiles at 1440 and 375 pixels, including number-input and DOI scroll-edge
reproductions. The latest proof is
`.cedar/reports/editor-layout-20261130/final-all-targets/results.json`; the earlier failing probes
remain beside it. Normal desktop Metadata screenshots are byte-identical in both profiles before
and after the focus correction (`normal-screen-comparison.json`). Full frontend build, deployment
and whole-stack smoke passed for the same runtime graph (`smoke-shadow-final.json`): 2,781 REST
checks, 29 core browser steps, 360 split smoke checks and 1,730 search cases, with the search
suite's declared gaps retained. The earlier interrupted probe's exact temporary fixtures were
removed and recorded in `interrupted-probe-cleanup.json`.

Reusable-draft recovery is also required in the regular Chromium, Firefox and WebKit smoke selection.
Its waits use `waitForState` to poll synchronous page state from Node: WebKit can return the page's
Zone-patched Promise from `waitForFunction` before the condition settles, causing assertions and
teardown to overtake an in-flight route. The pending-create case checks its actual 201 response,
and reopening no longer waits for the visible Version-tab lookup to finish. Designer cancels
page-owned GET requests during an unguarded `beforeunload`, with `pagehide` as a fallback; waiting
until `pagehide` alone was too late for WebKit's network teardown. A cancelled unsaved-work
navigation keeps reads available, and dispatched writes retain their existing outcome handling.
Actual network failures remain errors. Host lifecycle tests cover these cases in Chromium, Firefox
and WebKit, with unit coverage for response-body cancellation and reads waiting for token refresh.

The earlier full build/deployment/smoke proof is
`.cedar/reports/webkit-reusable-20261130/full-smoke.json` (374 split checks, with all other tiers passing).
That directory retains the 20-scenario focused proof, the original failure and verified cleanup
of the interrupted diagnostic runs. The history-departure investigation is retained under
`.cedar/reports/designer-history-20261201/`: `reproduction-summary.json` records the original
failure, the insufficient pagehide-only candidate and five passing repetitions with cancellation
at the earlier departure boundary. Those candidate trials injected the staged host bundle. The
separate `deployed-all-engines.json` verifies all seven scenarios against the deployed host in
Chromium, Firefox and WebKit, without a bundle override or settling the history lookup before
reopening; `deployed-webkit-2.json` and `deployed-webkit-3.json` retain two further passing WebKit
repetitions. The host's 656 unit and 2,286 browser checks pass. Build graph
`71d3aa86a63b881059dda481595d14efc1e82408f0ad37d60031cdd10b646926` was deployed and its served
bundles verified. `full-smoke-source-changed.json` retains passing test tiers (2,781 REST checks,
29 core browser steps, 374 split checks and 1,766 search cases with declared gaps); its overall
record is failed because concurrent development and term-picker edits changed sources during the
run. Passing tiers do not override that source-stability failure. The subsequent coordinated run
is retained as `full-smoke.json`: all four tiers pass with the same counts and no source changes
during the run, against deployed graph
`cc63654e55b519eb276738b40bba0555fc4a640f3e8130a22573ea7eae6fe033`.
That run includes the same Designer cancellation sources and the concurrent term-picker fix;
its passing record is shared by both investigations.

The shared sign-in language, form-link contrast and horizontal-overflow findings remain absent in
all six editor packets. Its focused check covers initial and invalid-password states at five widths
in both profiles (20 states), plus real sign-in, keyboard order and link hover/focus contrast; see
`.cedar/reports/signin-theme-20261130/final-confirmed/results.json`.
The [Keycloak theme deployment procedure](BACKEND-RUNBOOK.md) covers the versioned stylesheet
URL and persistent compressed CSS cache.

The capture expansion exposed and verified a Metadata/CEE integration correction: CEE configuration
is assigned once. A fresh editable element restores the live retained draft when permission returns;
ordinary save-outcome checks keep the existing form. The focused Metadata recheck captured all 66
new Chromium variants without runtime or cleanup errors after the correction. Normal and restored
screens retain their existing design, with recovery controls absent when no recovery is needed.

Verification passed 115 review-harness tests, 88 journey-harness tests, 2,356 Workspace unit tests,
103 Workspace tooling tests and 2,653 Workspace browser tests. The final whole-stack smoke passed
2,781 REST checks, 29 core browser steps, all 118 split units and all 1,248 implemented search cases
(the search suite retains its declared coverage gaps). Its retained report is
`cedar-development/ops/e2e/reports/smoke-gate/23ee331e44b0a88a.json`. The initial smoke failure from
an obsolete reusable-child wording assertion was corrected against the current interface before
the full passing rerun; it did not require a product design change.

The preceding post-release refresh remains under
`.cedar/reports/ui-review/current-release-refresh-20261130/`, with its selected-packet record in
`.cedar/reports/current-release-refresh-20261130/`. Its failed touch Metadata retries are retained:
four dashboard-departure access-control errors and one separate NetworkError coincident with
cancelled YouTube startup resources. Capture setup observes completion of the template reports for
every displayed dashboard row before departure. A generic network-idle lifecycle wait is insufficient
after an SPA transition. Delayed report batches and HTTP refusal are tested in Chromium and WebKit;
refusals still fail readiness. Static-media collection also waits for the static document's initial
network-idle checkpoint. Errors remain unsuppressed; setup readiness does not establish that the
application handles arbitrary departure while background requests remain pending.

The departure paths now have explicit request lifetimes, without changing the rendered interface.
Workspace retires its background report batch at `beforeunload`, before WebKit can tear down its
network context; `pagehide` remains the fallback and a persisted `pageshow` reloads enrichment
without losing selection. The new early-boundary unit regression fails on the former pagehide-only
implementation. Six browser cases use a real HTTP fixture in Chromium, Firefox and WebKit to
verify cancellation before pagehide, ordinary full-page navigation and Back restoration. The
Workspace unit/tooling suites pass 2,363 and 103 tests respectively.

CEE unsubscribes pending controlled-term HTTP requests and debounce timers on departure rather
than turning their transport cancellation into a lookup error. A cancelled navigation leaves the
query stream usable; pagehide suspends it and a bfcache return reads the current query again.
Real failures still use the existing failure notice and permit a subsequent retry. Four lifecycle
regressions fail before the change; the complete CEE unit suite passes 1,325 tests, and nine real
HTTP browser cases pass across the three engines. These cover real page departure, explicitly
dispatched cancelled-navigation and persisted-page lifecycle events, and a genuine service failure
followed by a successful retry. The persisted-page tests prove the lifecycle handlers, not that a
browser chose to admit the page to bfcache. No status-zero
error filter or browser-error suppression is used. Evidence, including failing-before results and
fixture setup diagnostics, is retained in `.cedar/reports/navigation-cancellation-20261201/`;
`focused-verification.json` summarizes the checks. The earlier incomplete capture packets remain
historical evidence rather than being relabelled as passing.

The combined frontend reactor then passed in 1,978.9 seconds, including consumer demos, local
deployment, served-bundle verification and whole-stack smoke. The immutable build is
`461316a84b6428f6eb7ca230be41de3f6b1c6c14a00abdfbe98ee046721cd43f`; it includes Workspace
`683aa899` and CEE `05dbcb90` (the latter includes the cancellation fix `ab4a9ede`). Smoke source
digest `2d7341c9d7ed2146` covers 41 clean, unchanged source heads: 2,781 REST checks, 29 core
browser steps, 374 split-journey checks and 1,766 search checks passed. Search retains its declared
maintenance/isolated-stack coverage gaps. `full-smoke.json`, `reactor-timings.json` and `reactor.log`
in the same evidence directory retain the result. The broad browser suites also passed: Workspace
2,656, CEE 4,782, CED 3,546, Template Designer 2,286, OpenView 1,137 and Bridging 693. The separate
UI-review capture was explicitly skipped; this verification does not claim a new capture packet.

The preceding nine-condition expansion packets are under
`.cedar/reports/ui-review/nine-missing-20261130/{chromium,webkit-touch}/{workspace,designer}`.
Workspace took 194/158 seconds and Designer 350/283 seconds for Chromium/touch respectively.
All four have complete states, successful calibration, verified frozen evidence, and no runtime
or cleanup errors. The full review harness passed 105 tests. Focused runs also exercised each
new condition at both widths and in both profiles, with screenshot inspection of narrow layouts.

`.cedar/reports/nine-missing-20261130/final-inventory.json` validates all ten selected packets;
`selected.json` records their identities. Field Designer, Metadata Editor and OpenView reuse their
previous complete evidence. This is current-at-capture evidence, not a fresh runtime attestation
for those three applications or an independent LLM review.

The group-member captures exposed axe's critical `aria-required-children` finding on
`.groups-member-list`. The November 30 correction supplies the list role and accessible label
only when members exist; restricted, loading and empty rosters retain their original text and
layout without claiming an empty ARIA list. Populated rosters retain their labelled list/items.
The rendered component regression covers populated, restricted, empty and restored member states.
Workspace passed 2,356 unit tests, 103 tooling tests and 2,653 browser tests.

Fresh Workspace packets are under
`.cedar/reports/ui-review/group-list-fix-20261130/{chromium,webkit-touch}/workspace`:
222/222 Chromium and 219/219 touch required states, in 193/159 seconds, with zero automatic
findings, incomplete states, runtime errors or cleanup errors. Both have successful calibration
and verified source/served evidence. Eight same-page comparisons (administrator/restricted,
wide/narrow, both profiles) produced identical screenshot bytes with the fixed attributes and
with the former role/label restored temporarily, after rendering settled. This isolates the
attributes' visual effect; it is not a comparison to a separately deployed old build. Evidence:
`.cedar/reports/group-list-fix-20261130/visual-proof.json`. That directory's `final-inventory.json`
and `selected.json` validate all ten selected packets: coverage remains 474 captured conditions
and 1,695 variants. The other eight packets retain their previous evidence; independent review
is still separate.

The frontend reactor built and deployed graph
`a52805ff864ea0c69e5ac1db7c66ce5ac481d7cd1bf3131c4aae70ff658e5caf`, with Workspace source hash
`88b2dbbd3d52d095b1d4cb52e53454c4f79096ebdd0e932e5e0e34665658ce81` (uncommitted at capture).
Build checks, deployment and served verification passed, but whole-stack smoke failed on an
unrelated `designer-order` timeout waiting for `.cdk-drag-preview`. The focused rerun passed both
root and nested ordering; it does not supersede the failed full run. Retained reports:
`.cedar/build-reports/frontend-runs/20261130T164304Z-d761b307.json`,
`ops/e2e/reports/smoke-gate/d2b45955e6c7ef6d.json`, and
`ops/e2e/reports/evidence-Ky2a6q/journeys.json`.

The retained failed trace identifies a backwards wall-clock step during nested reordering:
monotonic trace time advanced from 139155.824 to 139207.873 ms while browser wall time fell
from 1796056769174 to 1796056769137 ms. CDK compares `Date.now()` with its drag-start timestamp,
so this cancels a drag even with the default zero start delay. The smoke helper in
`ops/e2e/designer-drag.mjs` records the clock at pointer events and retries once only if it
observes a backwards step, no preview appears and the complete artifact is unchanged after
releasing the pointer. Normal preview failures do not retry; repeated clock cancellation or any
artifact change fails. It always releases the pointer and removes its observation listeners.
This changes test gesture handling only; application behavior, appearance and time remain unchanged.

The journey harness passes 88 tests, including four browser regressions for clock recovery,
ordinary missing previews, changed artifacts and repeated clock rollback. A diagnostic browser-only
clock rollback also exercised real CDK root and nested reordering, saving, reopening and metadata
binding. Three subsequent runs across Chromium, Firefox and WebKit passed all 18 scenarios without
clock recovery. Retained logs, the diagnostic injection and the 52-repository post-release source
inventory are in `.cedar/reports/designer-drag-fix-20261130/`. The diagnostic injection is not part
of ordinary smoke and never changes the machine clock.

Post-release verification pulled all 52 local repositories to their upstream heads, rebuilt Java
successfully (`.cedar/build-reports/20261130T170215Z-82c9e4fb.json`), redeployed all 11 microservices
and the Keycloak listener, and rebuilt/deployed frontend graph
`eb028ed1c89aad4c413513540c582889c2c4af51e828d8ed0a41ca4bc99e8a6f`.
The first frontend attempt exposed a separate Firefox delete-element surface setup race. That
appearance test now waits for its child field and uses the established `clickCentred` handler helper;
real pointer deletion remains covered by the element and focus-return journeys. Its 60 repeated
checks (both widths, three engines) and the full Designer suite (3,537 browser checks) passed.

The first smoke on that deployment exposed a separate legacy-sharing setup race: the visible
modal still had users/groups/permissions reads pending, so entering a name queried an empty roster.
The smoke now waits for Angular's outstanding requests to settle before entering the name, then
waits for a real selected principal or an available autocomplete option instead of ignoring a
one-second option timeout. A complete browser smoke with eight deliberately delayed roster reads
passed. Neither correction changes product code, styles or interaction behavior.

The final `cedarcli test e2e --rest-workers 4` passed in 445.4 seconds: 2,781 REST checks, both browser
smoke scripts, 84 split journeys (including both Designer reorder scenarios), and all 1,248 implemented
search checks. Every tier's evidence is valid and `changedDuringRun` is empty. The source edits were
uncommitted during verification and are recorded as such; this is development evidence, not a release
certificate. Report: `ops/e2e/reports/smoke-gate/54e80d31cbc5cc5e.json`. The retained directory
`.cedar/reports/designer-drag-fix-20261130/` holds a copy of this final report, the earlier failed
sharing run, the delayed-read diagnostic and the verification logs.


The initial November 29 inventory has 461 catalogued conditions (1,643 browser/width variants)
and 11 additional known missing conditions. Four areas still need discovery: authentication,
Monitoring, Bridging and supported legacy paths. No application-wide coverage percentage is claimed.
API-key creation is explicitly excluded from confirmation coverage because it has no confirmation;
regeneration and deletion do. A purported import-preview failure remains a discovery question:
the import dialog implements search and selected-artifact loading, with no separate preview.

The baseline report is `.cedar/reports/state-inventory-20261129/before.json`. References are
checked by the harness suite, so a missing source anchor or journey cannot quietly remain in the
inventory. When adding a condition to the catalog, use its inventory identifier: the missing entry
then merges with the implemented variants rather than becoming a duplicate coverage claim.

The publication capture adapter reuses `publicationJourney` rather than reproducing its navigation.
Its optional `checkpoint` callback runs after behavioral assertions; `createFixture` routes setup
through the review ledger, and `activate` preserves mouse versus touch input. The ordinary journey
runner exercises the same refusal and recovery path without taking screenshots. Two temporary
ownership transfers provoke real owner-only refusals, verify the version inputs and unchanged stored
artifact, then restore the original permissions before confirming the same form. New draft identities
remain subject to the review browser's pre-write registration guard. Recovery checkpoints scroll
the exact resulting artifact's version/status into view and assert that its complete cell fits
the viewport; an offscreen result cannot pass merely because the listing loaded.

The catalog adds publication refusal/recovery and draft refusal/recovery at 1440 and 375 pixels:
eight states per profile, bringing Workspace to 208 Chromium and 205 WebKit-touch states. Across the
five applications this is 835 and 824 variants, representing 465 implemented conditions plus nine
known missing conditions (474 known in total). These counts describe the catalog; the inventory's
evidence statuses establish whether the corresponding captures are available and valid.

The November 29 shared-workflow expansion is verified in
`.cedar/reports/ui-review/workflow-coverage-framed-20261129/{chromium,webkit-touch}/workspace`.
The complete runs captured 208/208 and 205/205 required states in 177 and 144 seconds, respectively,
with no automatic findings, incomplete states, runtime errors or cleanup errors. Calibration and
frozen evidence hashes passed. The focused checks also captured all eight new checkpoints in each
profile; the review harness passed 104 checks and the journey harness passed 84. This is capture
and behavioral evidence, not an independent LLM review.

`.cedar/reports/state-inventory-20261129/after.json` validates all ten selected packets, with
`selected.json` naming them. It reports 465 captured conditions and nine known unimplemented
conditions, across 1,659 required variants. Workspace is freshly recaptured; the other applications
use their existing complete packets, including older touch evidence. The board selects these
packets automatically and shows 836 Chromium and 825 touch images: each profile includes one
supplemental Workspace pagination image beyond its required catalog. Current-at-capture evidence
must not be described as a fresh verification of every application in today's deployment.

Group captures include a real refused roster mutation after administrator rights are revoked,
followed by the non-administrator member view. The private roster's expected 403 is asserted;
unexpected browser errors remain failures, and the original administrator roster is restored.
API-key confirmation captures create uniquely named temporary keys, keep their values masked,
and cancel both dialogs. `keyFixtures` journals descriptions before creation and identities after;
cleanup reconciles lost replies by the unique description and never records key values or removes
pre-existing keys. The focused account runs exercise both widths and browser profiles.

Ownership-result captures transfer a temporary template through Workspace, verify the acknowledged
new owner, and reopen permissions as the former owner with a direct viewer grant. Parent-folder
permissions may still supply management access, but ownership transfer controls must be disabled.
The original ownership and grants are restored in `finally`. Recursive-delete refusal uses a real
instance outside the target folder: the inventory must refuse deletion and the existing dialog
must display the outside-reference reason with Delete disabled. No deletion is submitted.

Designer captures the default-term chooser from the Constraints tab of a corpus-backed controlled
term field, with the configured ontology visible and no selection saved. The import-load failure
selects a real review-owned field, refuses connectivity only for the subsequent fetch, and asserts
that the dialog retains its selection/error without importing a child. Both checkpoints run at
1440 and 375 pixels in Chromium and WebKit touch; no product UI or baselines are changed.

###### What the Catalog Covers

The versioned catalog in `ops/e2e/ui-review/catalog.mjs` currently requires **827 states** under the Chromium profile and 816 under the touch profile:

| Application | Required states | Coverage |
| --- | ---: | --- |
| Designer | 198 | Empty/populated forms, Overview and Preview transitions, six settings tabs, long and required names, repeated/nested content, keyboard traversal, save/reopen and interrupted-save recovery, the retained draft offered after a reload and restored, the field-type picker open, and a template address no artifact has; desktop, tablet and phone layouts. Trailing creation controls are inspected at rest, with the pointer, reached by Tab and activated by both pointer and Enter, after panel toggles, with nested content and after enabling multiple values at 1100 pixels. At 1440 pixels, a card with its settings open for each of the 25 types the field picker offers, and each type in Preview except Rich Text and Page Break, which Preview shows only once given content or as its page selector. At 1440 and 375 pixels, the controlled-term picker opened, during a deliberately held initial search, after that query settles, searched, with a term inspected, on its Branches and Ontologies tabs, and closed. Follow-ups scroll to and activate source release controls on each tab; attempt edits and record normal Tab entry into both read-only Attribute Value controls; check disabled reorder activation, nested pointer reveal and activation, settings footers, Preview top reachability, and phone authoring scroll restoration. Further states verify DOI and break-setting footer reachability, the 900-pixel Property IRI row, the Page Break chooser tile, the settled card header after Overview selection, initial search feedback without delayed responses, first/last release rows and return to search. The retained-draft offer is also captured at 375 × 667 pixels. At 1440 pixels: the preferences and preset-definitions dialogs, the field library sidebar its preference turns on, the dialog that imports reusable fields and elements, an element's settings with its labels, a type entered by IRI, and a property found in the term picker and opened to its detail. Root elements use their real standalone host at 1440 and 375 pixels: empty, populated, all four root-settings tabs, save with backend readback, and reopen. At both widths, import search with resource connections refused and the settled populated results after repeating that search with connectivity restored. |
| Field Designer | 109 | The real authenticated standalone-field host: type chooser open and dismissed, empty/invalid/corrected names, expanded validation, collapsed settings, all five Text-field tabs, save/backend readback/reopen, interrupted-save recovery, retained-draft offer and restore, and long names at 1440 and 375 pixels. Presentation settings for all 25 field types at 1440 pixels; all 22 available Constraints or Content panels at both widths. No parent Configuration tab. Includes two Chromium text-size states; the touch profile requires 107 states. |
| Workspace | 200 | Empty/populated list and grid, a folder holding one resource of each type in list and grid and filtered to templates, each dialog a row's actions open (Rename, Copy, Move, Permissions, Publish, Delete and folder deletion) left unconfirmed, real next/previous pages, row actions, details open/close, every panel arrangement, the New menu and new-folder dialog, type and last-modified filters, sort, breadcrumbs, reload, template details, search, the home folder, keyboard traversal, short/long/nested Preview and try-out/return at 1440, 768 and 375 pixels. At one width only: new-folder dialog keyboard traversal and Escape, the last type choice checked at its displayed position, both tablet panels and displayed-position paging. At 1440 and 375 pixels: the next listing page while its responses are held, the previous page with the CEDAR servers unreachable, and a rename the server refuses as overtaken by another save. Also at 1440 and 375 pixels: a description being edited and then saved with its toast, the selection's deletion dialog, sharing with the second test account by name and the saved share, the confirmation that cancelling an edited dialog asks for, a new folder whose reply is lost and the recheck that follows, and the profile, settings, groups and privacy pages. Under Chromium alone, a template dragged over a folder. User and Actions menus, the empty and named Create group form, and the Delete group tab at 1440 and 375 pixels; those initial forms remain unsubmitted. Temporary owned groups also cover selection, description save/readback, member search/add/remove, administrator confirmation and grant/readback, and deletion confirmation (cancelled). The ownership-transfer confirmation is captured and cancelled. Real publication at version 1.0.0, the published Version panel, creation of draft 1.1.0 and its previous-version chain are captured at both widths, with backend readback and journalled cleanup. |
| Metadata Editor | 233 | 0/1/2/5/6/12 occurrences, last/previous pages, short/long and nested fields, keyboard traversal, edit/save/backend readback/reopen, adding, copying and deleting occurrences, collapse-all, the download menu, Workspace's read-only preview, a new record saved without a required value and its warning list, a generated name for an empty record name, and empty templates at 1440, 768 and 375 pixels. At 1440 pixels, a new record with each input type centred, a value the email, phone and link types refuse, the single-select list and the date picker open, the static types on both pages of their template, and an attribute-value field. At 1440 and 375 pixels: a record opening while its responses are held, a save with the CEDAR servers unreachable, and a save the server refuses as overtaken by another save, and the confirmation that leaving with unsaved edits asks for. At 1440 pixels: the time and offset controls of corpus template 010, a stored record with fewer list entries than its template asks for, and a saved link and the choice fields in Workspace's read-only preview. At 1440 and 375 pixels: retained-draft offer and restoration with the recovered field value asserted, and the UTC-offset menu open. Input-type targets must be visible and intersect the viewport before capture. |
| OpenView | 87 | An open template from top to end, an open record and its repeated field, an open element, field and folder, the corpus template holding every input type from top to end, a template that is not open and an identifier no artifact has, at 1440, 768 and 375 pixels. At 1440 and 375 pixels: a folder row's preview, and the spinner while a page waits for its artifact. An empty public folder, Try out with an entered Subject, and return to read-only preview at 1440 and 375 pixels. |

The populated-state extension adds 102 Metadata Editor states and 42 OpenView states, at 1440
and 375 pixels. A separate stored specimen holds long text, multiline notes, contact values,
selected radio/checkbox/list options, seven labelled authority identifiers, a number, date and
controlled term. Every field is captured in the editable form, Workspace's saved read-only preview
and anonymous OpenView. These are separate from the original empty-input states. Authority labels
are explicitly fixture data, not a claim that an external authority resolved them during capture.
The editor still performs its ordinary semantic checks. In the November 26 capture, the stored NIH
identifier was not found and the DOI was outside DataCite’s coverage; both warnings remain visible.
They do not block saving or invalidate the fixture’s structure, and are not suppressed by the harness.

Additional paired-width journeys open a populated multi-select and change its selection, show and
correct inline email validation, select melanoma from real local terminology suggestions and clear
it, and enter an attribute name with a long value before saving and inspecting its read-only
counterpart. Saves read back the selected list/term value where those interactions persist it.
Each width edits its own registered temporary record. Related editing/reading and before/after
states are linked for targeted reviews.

The authored-content fixture includes formatted rich text with a heading, list and link, and an
embedded SVG collection diagram with a caption. The ordinary CEE widgets render the content; no
network response or screenshot is substituted. Capture checks that the named target is visible
and that the image actually loaded. These states do not establish external video playback or
caption quality.

Populated-state verification evidence is retained under `$CEDAR_HOME/.cedar/reports/ui-review/`:

| Profile | Metadata Editor | OpenView |
| --- | --- | --- |
| Chromium | `rich-states-metadata-20261126-d` — 227/227, 281 seconds | `rich-states-openview-20261126-a` — 81/81, 82 seconds |
| WebKit touch | `rich-states-metadata-touch-20261126-c` — 225/225, 227 seconds | `rich-states-openview-touch-20261126-a` — 79/79, 59 seconds |

These packets have no missing states, runtime errors or cleanup errors, and their coordinator
plan checks verify the evidence files. They await independent assessment; the retained automatic
target-size findings are not accepted design. A separate terminology lookup error from an earlier
WebKit diagnostic packet remains tracked in the frontend roadmap. A focused check of the final term-picker
positioning also passed at both widths in both browsers.

The November 26 target-size follow-up (WCAG 2.2 criterion 2.5.8) is retained under
`$CEDAR_HOME/.cedar/reports/target-size-triage-20261126/`. The read-only Open link and authority
page actions use 24 × 24 click targets, and the BioPortal link uses 60 × 24, while retaining the
16 × 16 action icons and 60 × 20 BioPortal artwork. The extra clickable area occupies existing
padding; compensated margins preserve row height and wrapping. A wrapped identifier's line box
must not intercept the badge's edge, and the targets must not cover the identifier's rectangle.
`visual/tests/readonly-targets.spec.ts` checks all four edges at 375 and 1440 pixels in Chromium,
Firefox and WebKit. `visual-comparison/` retains six pixel-identical before/after screenshots:
the populated input-types, controlled-term and authority fixtures at both widths, with the original
CSS restored in the same browser for comparison. No screenshot baseline was regenerated.
`source-provenance.json` records the tested working-tree source and bundle hashes and Playwright
browser distribution.

The `cedar-editable-target-probe/` evidence checks the reported editable controls fully in view in
Chromium and touch WebKit at both widths. The CEE header logo is 40 or 50 pixels high, toolbar actions
are 30 × 30, choice-clear is 28 × 28, and the RRID, PubMed, PFAS and DOI open/clear actions are
36 × 36. Their reports concern portions clipped by the current scroll position. In particular,
the 271 × 21 input reported in the phone's cleared-term state is the **numeric input above it**,
partly under the sticky toolbar, not the controlled-term input. `cedar-input-target-probe/`
identifies that element and shows its target-size findings disappear when it is centered, in both
browser profiles. Clicking the controlled field's surrounding padding also focuses its input.
These observations do not suppress any automatic rule: original packets and scroll-edge findings
remain available, and a new finding still requires inspection in its actual layout.

The latest complete 27 November coverage is **827/827 Chromium and 816/816 touch states**.
Under `$CEDAR_HOME/.cedar/reports/ui-review/`, use these exact packets:

- Chromium: `automatic/20261127T182613Z-ccec56fd/` for all five applications.
- Touch: `capture-reliability-touch-20261127/` for Designer, Field Designer, Workspace and OpenView;
  `state-coverage-touch-20261127/metadata-editor` for the retained clean Metadata Editor packet.

All ten selected packets have every required state, verified file hashes, and no runtime or cleanup
errors. Nine were freshly captured against the current build. The retained Metadata Editor touch
packet has exactly the same served asset digests as the current deployment; the comparison is in
`$CEDAR_HOME/.cedar/reports/capture-reliability-20261127/metadata-touch-served-comparison.json`.
Two fresh Metadata Editor attempts are retained as incomplete, as described below.
Workspace retains one supplemental paging image per profile,
so the board shows 828 mouse and 817 touch images; supplemental images do not increase the
required-state counts. The workflow expansion adds 36 required states per profile: four import
search failure/recovery states, eighteen group-administration states, two ownership confirmations
(cancelled), and twelve publication/draft/version-chain states. Group membership, publication and
draft changes use real backend writes and readback; their temporary fixtures are removed and
verified absent. The final phone member screenshots dismiss the existing success notification
before capture so it cannot cover the changed member controls.

Workspace and Designer have no automatic findings in either selected profile. The preceding
`workflow-coverage-{mouse,touch}-20261127/designer` packets had one
`scrollable-region-focusable` group per profile, affecting the empty selected-items table in the
phone import failure and recovery screens. The keyboard fix and its replacement evidence are
described below; the original findings remain in their frozen packets. Metadata Editor retains
11 Chromium and 13 touch target-size groups; Field Designer and
OpenView have none. The two PFAS targets additionally grouped in the touch cleared-term state are
each 36 × 36 pixels, partly under the sticky warnings bar with 7.5 pixels exposed. Their comparison
remains in `$CEDAR_HOME/.cedar/reports/state-coverage-20261127/touch-target-size-comparison.json`.

`$CEDAR_HOME/.cedar/reports/capture-reliability-20261127/` holds `final-evidence-audit.json`,
`component-coverage.json`, `reviewer-preparation.json` and the board screenshots. All ten packets
pass independent-review preparation, including their 16 calibration cases; this is not an LLM
assessment. Plans are retained under `ui-review-coordinator/capture-reliability-20261127/`.
The board selects the complete replacement packets. Earlier diagnostic packets remain retained:
import recovery initially captured before the search settled, and an empty-results assumption was
incorrect; the final collector waits for a successful search response and rendered result rows.
The `workflow-import-touch-20261127` run also hit an execution-context loss while checking the
missing-template screen. Its replacement passes, without establishing the cause of that isolated
navigation failure. The earlier `state-coverage-touch-20261127/workspace` packet failed during
Chromium calibration screenshot generation despite capturing its application states; use the
complete replacements above. These reliability failures remain distinguishable from completed
state evidence. The new packets await independent human/LLM assessment.

The fresh `capture-reliability-touch-20261127/metadata-editor` packet and the focused
`capture-reliability-metadata-touch-20261127` recheck captured all 231 states and completed
calibration/cleanup, but both remain incomplete because WebKit emitted four uncaught report-fetch
access-control errors. The timestamped recheck places them on Workspace's dashboard 5 ms before
navigation into the next editing journey, after confirming departure at 1440px and before the
375px draft-restoration journey. It also reproduces the previously tracked terminology error:
a cancelled `POST /bioportal/integrated-search` at 19:03:00.380 UTC is followed 1–2 ms later by
CEE's `terminology lookup failed for "null"` and an HTTP status-0 error, immediately after the phone
cleared-term capture. This is retained evidence for follow-up, not a suppressed error or a claim
that navigation teardown is fixed. Both diagnostic packets have 12 target-size groups; their
cleared-term state reports the RRID link and Clear button with 36 × 16.5 pixels exposed, rather than
the earlier packet's clipped PFAS pair. The board keeps the clean, byte-identical baseline and
retains the incomplete attempts for diagnosis.

The import selected-items region is now keyboard-focusable when empty or saving, and arrow keys
scroll the focused region in Safari as well as Chromium and Firefox. Populated selections retain
the existing row controls without an extra region Tab stop. Arrow-key reordering retains focus
and announces the moved row through the existing move-button path. No layout or styles changed.
The Designer's 17,132 unit tests, 3,516 browser cases and 25 unchanged visual baselines passed,
as did framework consumers, deployment, served-bundle verification and whole-stack smoke for build
`ccec56fdbefd2d9c716048a0c9121b27c003b26c8b44a93c16426ee8eed73654`.
Its CED package identity is `740a9b9c7450b345e3dcced3aee576b5055081e7213f36760d709a125e49c60d`.
The replacement Chromium Designer packet is `automatic/20261127T182613Z-ccec56fd/designer`:
198/198 states and zero automatic findings. The deployed keyboard probe under
`import-keyboard-fixed-20261127/{chromium,webkit-touch}` verifies focus and actual horizontal
scrolling, with no runtime or cleanup errors. All eight normal import failure/recovery screenshots
are pixel-identical to their pre-fix counterparts (`pixel-comparison.json` beside those profiles). The added keyboard regression covers empty,
populated, reordered and emptied selections in all three browser engines. The phone heading's
axe contrast uncertainty is settled by live contrast measurement and character-level visibility
checks; deliberate low contrast and partial occlusion still fail the gate.

Readiness polling stays in Node so Angular's patched promises cannot report a false ready state.
If navigation destroys the evaluated document, the next read checks the replacement document
within the original deadline; predicate errors and closed pages still fail immediately. Session
records include main-frame navigation and uncaught-page-error timestamps with the current action;
recorded document/navigation URLs have credentials, queries and fragments removed. Browser regressions deliberately destroy the context in Chromium,
Firefox and WebKit, then prove the helper waits for the destination's actual readiness condition.

Calibration screenshots wait for fonts and two rendered frames. Only Chromium's specific
`Page.captureScreenshot: Unable to capture screenshot` error gets one further screenshot attempt,
on the same page after another paint check. No action or calibration case is replayed. Changed
DOM, input values, selected options, geometry, focus or scroll state prevents that retry. Readiness has a
5-second deadline and each screenshot a 10-second deadline. The first failure and recovery or
final failure are retained in `$CEDAR_HOME/.cedar/ui-review-keys/diagnostics/`, keyed by the SHA-256
of the absolute calibration directory and carrying its path and browser version. They stay outside
the reviewer packet, alongside the concealed keys. A successful retry does not establish the
underlying native Chromium cause.

Before calibration starts, `capture.json` carries a pending calibration blocker; failure leaves an
explicit failed blocker while preserving all captured application states. Only completed calibration
removes that blocker. The board therefore cannot treat an interrupted or failed calibration as a
complete packet. The coverage report, HTML index and reviewer brief are republished with the final
capture digest. All 100 capture-harness tests pass, including injected screenshot failures, no-action-
replay and changed-state guards, persistent operator diagnostics, and pending/failed packet status.

The reactor timing report is
`.cedar/build-reports/frontend-runs/20261127T184303Z-0fc5f472.json`: the full command took
2,581.7 seconds, including 1,011.6 seconds of automatic review capture. The root-element captures
also verify save/backend readback/reopen at both widths. An unsaved root element keeps its local
identity separate from its stable export identity, so opening Version before the first save does
not request nonexistent repository history.

Each Chromium count includes two text-size states per application, at 1440 and 375 pixels, which
every collector records last. They set Chromium's default text size to 32 pixels, twice the usual
16, as a user does in the browser's settings: text sized in rem, em or percentages follows it and
text fixed in pixels does not, which is what the states show. Playwright reaches that setting only
in Chromium, so the touch profile's catalog omits them, and the catalog hash differs by profile.
On macOS, WebKit uses Option-Tab to include every control under Safari's default keyboard
settings. Designer's touch catalog retains all six trailing-creation keyboard states; only the
two Chromium-specific default-text-size states are omitted, giving 196 touch states. Workspace's drag state needs a pointer that can press and move, which Playwright's touch screen cannot, so the touch profile omits it.

The repeated-field counts cover zero, one, several, the page boundary, one past it and several
pages, because a review that only ever shows two occurrences never displays a paginator. The
Workspace search state waits until the review's root folder is searchable through the REST search
before searching for it in the page, and records whatever the first page of results holds. The
Metadata Editor's type states upload three templates from a `cedar-test-artifacts` checkout beside
`cedar-development`: 038 holds one field per input type that takes a value, 009 the static types
and 022 an attribute-value field. Their declared defaults are removed, so a new record starts
empty and no default needs a live authority lookup. OpenView's collector opens its own template, record, element,
field, corpus template and folder through the open commands, waits until OpenView's server answers
an anonymous read of each, and browses without a CEDAR session.

`coverage.json` separates **captured**, **blocked** and **omitted** scenarios. Inspection remains
`null` until a review is supplied, and is then the reviewer's attestation rather than an inference
from screenshot existence. Validation checks required states even when a collector forgets to list
a missing one as incomplete. Each capture records the hash of the catalog it was collected against,
and validation refuses a packet whose catalog differs from the current one, so a catalog change
always needs a new capture. Extend the catalog and its collector together when adding a user
journey, in the same change as the workflow it covers. Add a behavior regression for a fixed
defect, and keep fresh visual review for judgments a regression cannot establish. Geometry
regressions compare related controls and identities, such as shared centers, text and control
collisions and page boundaries, not only individual dimensions. Do not remove a scenario because it
fails.

Every state is one a user reaches in ordinary use of a correct deployment. A collector may hold or
drop a request where that reproduces what users meet, such as a slow first search or a connection
lost during a save. An overtaken write is sent with the revision before the one the page read, so
the server answers with the refusal it gives when someone else saved first, and nothing is written.

Each such state's note says the harness caused the condition, so the reviewer judges how the
product handles it rather than its cause. A collector must not answer a request with a response the product prevents, such as a
server refusal of a save the client's own validation accepts. A review of such a screen judges
behavior no user sees, and its findings mislead the triage that follows.

Metadata loading captures hold only the intended record's GET and begin after that request is
intercepted. An unrelated request left over from the previous screen must not satisfy this wait:
WebKit may still be completing the new document's authentication redirect, and an audit started
then can lose its execution context. The regression reproduces the competing background read in
both Chromium and WebKit. Live WebKit diagnosis reproduced audit failures in five of eight trials
with the broad wait and none of eight with the record-specific wait. The sanitized traces are in
`$CEDAR_HOME/.cedar/reports/ui-review-diagnostics/webkit-loading-20261126/`.
The full touch capture `webkit-record-loading-fixed-20261126` reached 225/225 states in
222 seconds with no runtime or cleanup errors; its coordinator plan verified the packet.

`session.json` retains console-error timestamps, the preceding action and action count, document
and source location, and allowlisted error-object metadata such as HTTP status. `networkFailures`
records transport cancellations/failures and HTTP responses of 400 or greater with the same action
context. These are diagnostic records, not new acceptance exemptions: unexpected console errors
still count as runtime errors, and a cancellation does not itself prove the application failed.
The added metadata excludes request/response bodies, headers, URL credentials, queries and
fragments. If navigation destroys an error object before it can be read, the record says unavailable.

New captures retain a readable title, category and scenario description with each state. These
describe the intended setup, not an assertion that the rendered interface is correct. The board
labels this text “Scenario setup”; the coordinator passes it separately from the collector's notes,
recorded actions and observed evidence. Field-type descriptions distinguish authoring settings,
read-only Preview, invalid input and an open input picker. Older packets keep their original
metadata; they are never rewritten to add descriptions. Descriptive wording is sealed by the
collector and evidence hashes but does not change the catalog's required-state denominator.

###### Measuring What the Captures Show

The catalog says which states a capture must hold, but not what those states leave out. Every
capture therefore also records two measures, neither of which costs model tokens. Both files are
written after `capture.json`, so neither enters the evidence a reviewer is given.

- `component-census.json` lists, for each state, the custom elements the page renders, shadow roots
  included, and those on screen. An element is on screen when it, or something it holds, has a
  size, is not hidden and lies at least partly in the viewport, so a dialog host with no box of its
  own counts once its dialog is open.
- `code-coverage.json`, under Chromium alone, gives the share of each served script the capture
  ran, from V8's block coverage. The served bundles carry no source maps, so the share is per
  bundle rather than per source file. OpenView's figure comes from its development server's
  unminified bundles, and is not comparable with the others. The profiler is drained and restarted
  every 25 captures, with a garbage-collection checkpoint to reclaim unreachable instrumentation
  and audit allocations during large catalogs. Execution masks are
  unioned across samples for identical source hashes; changed script versions remain distinct.

`cedarcli test ui-review-coverage --capture DIR [--capture DIR ...] [--output report.json]` holds
the censuses of any set of captures against every component the sources declare: the Angular
element selectors in Workspace, CEE, CED, the term picker and OpenView, outside tests. A package that
registers custom elements renders its root components under those elements' tags, and
`COMPONENT_SOURCES` in `ops/e2e/ui-review/ui-coverage.mjs` lists each tag with the selector it
stands for. The inventory refuses a listed tag the source no longer registers. For each repository
the report gives the components shown in at least one state, those rendered but never on screen,
and those never rendered. Attribute selectors name no element and are counted apart.
Some declared components no capture can show, and `UNCAPTURABLE` in `ui-coverage.mjs` lists each
with its reason. The report names them apart from its count. The three font registrars render
nothing of their own. The standalone field designer is mounted by the authenticated Designer host
and is included in its own collector; the earlier census incorrectly excluded it. Workspace's sign-out
page shows only while the browser navigates to the authentication server, and a page cannot be read
during a navigation. OpenView's root page sends the browser to the CEDAR home page as soon as it
loads.

The census works at the level of components, not states. A component on screen in one state may
still have states no capture shows, such as a dialog's editing or failure state, and a region that
is always on screen, such as the toast's, counts as shown whether or not it holds a message.
Measuring costs browser time. The Designer's Chromium capture took 319 seconds with it, against 260
without.

The 27 November census covers the ten complete packets listed above: five applications in
both browser profiles. It shows all **113 capturable components** in the indexed packages. The
standalone field designer is included in the Designer package's 31; its former exclusion was
incorrect. This does not measure every state of those components or applications outside the
five collectors, including authentication, Monitoring, Bridging and legacy-editor fallbacks.

| Repository | Shown | Not capturable |
| --- | ---: | ---: |
| `cedar-workspace` | 26 of 26 | 1 |
| `cedar-embeddable-editor` | 39 of 39 | 1 |
| `cedar-embeddable-designer` | 31 of 31 | 1 |
| `cedar-embeddable-term-picker` | 4 of 4 | 1 |
| `cedar-openview` | 13 of 13 | 1 |

The Chromium captures ran 68.3% of the Designer's 3.5 MB of served script, 44.7% of Field
Designer's 3.5 MB, 17.6% of Workspace's 3.0 MB, 56.3% of Metadata Editor's 3.0 MB, and 78.0%
of OpenView's 11.8 MB development bundles. These are V8 executed-byte measurements, not UI-state
coverage percentages. The report separately lists 16 attribute selectors that are not counted.

###### Fixtures, Lock and Cleanup

The collectors use the local test account under a shared lock at
`$CEDAR_HOME/.cedar/locks/ui-review-user1`, so keep other sessions off that account during
collection. Every fixture identifier is confirmed absent and persisted **before** its create
request, so a lost reply still leaves a cleanup identity. Records the Metadata Editor creates from a
review-owned template are registered the same way before the write. In the Designer, supplemental
sessions must name a template `UI review pilot <unique suffix>` before saving. The helper blocks
writes to other names or to existing identifiers it does not own and logs the reason, which is
harness protection and not a product failure. Cleanup runs in reverse order with conditional
deletion against the current ETag, verifies that each GET returns 404, and restores and reads back
every original account preference group after the browser closes. A cleanup or restoration failure
prevents acceptance.

Workspace’s group fixtures have server-assigned identities. Their unique, verified-absent names
are journalled before creation; cleanup reconciles a lost creation reply by that exact name, then
conditionally deletes and verifies absence. Browser group mutations are restricted to those
owned identities. New drafts must originate from an owned artifact, target an owned folder, and
supply a local identity verified absent and journalled before the command is released. Ownership
confirmation in the sharing gallery is cancelled. The shared publication refusal journey temporarily
transfers its own template to the second test user through REST, verifies a real owner-only refusal,
and restores ownership and the original grants in `finally` before fixture cleanup.

Ctrl-C allows up to 60 seconds for cleanup. A force-killed or otherwise interrupted process may
leave the lock and its persisted fixture ledger behind. Confirm that the owner PID in the lock's
`owner.json` is no longer running, read that run's `session.json`, remove only its registered
identities and restore its recorded preferences, then remove the abandoned lock. Never delete an
unrelated artifact or discard a lock a live collector holds.

###### Evidence

Each application directory holds screenshots, Designer card crops, accessibility snapshots, control
geometry with labels and approximate intrinsic text widths, automatic check results, action records, cleanup results, an HTML
evidence index, a coverage matrix, the collector identity, the duration and `reviewer-brief.md`.
The collector identity in `collector.json` hashes every review module and every local module it
imports, records the Playwright release, and hashes the corpus templates the fixtures upload.
Before capturing, the command checks that the frontends serve the selected reactor build: each
host's installed packages carry the stamps of the sources the build names, every component copy it
serves is those packages' bytes, and a host's recorded build identity names the selected revision
and the tree it serves. A host that fails refuses an acceptance capture, and a diagnostic capture
records the findings. The capture then compares the bytes the browser receives with those trees:
Workspace's whole build, and the Designer's components and every file of its host.
Screenshots and crops show the viewport only, so below-fold content needs explicit, recorded
scrolling. OpenView runs under Angular's development server locally, so its own bundles can only be
fingerprinted, while the CEE bundle it serves is compared with the installed one. That server's
live-reload client tries a socket the local proxy does not carry, and its console messages are kept
as expected, with that reason, rather than counted as browser errors. Every keyboard stop logs the focused control and, when it lies in the viewport, keeps a
crop of it with its focus indicator, named `<state>-focus-<n>.png`. A stop outside the viewport is
logged without a crop.

Each application declares the page regions whose geometry capture records, in `REGIONS` in the
catalog. A declared region that matches no element in any state leaves the capture incomplete, so a
renamed product class cannot silently thin the evidence. All three collectors click at a control's
displayed position, checkbox changes included, and log the element that receives the pointer there
as a "Displayed pointer target" action. A covered or disabled control fails its state instead of
being scrolled clear or clicked through, since scrolling a control into view can remove the very
obstruction under review. Capture preserves hover and focus, so collectors perform a user's ordinary
hover, scroll and focus preconditions before interacting. On phone widths the Designer collector
switches views explicitly and waits for the intended pane before inspecting or editing. An
automation timeout alone does not establish a product defect, and capture is not a design verdict.

Workspace row selection uses `selectWorkspaceRow`, which waits for the row's rendered
`aria-selected` state before the next action. At tablet widths, selection also opens the default
Details panel. Reading the toggle before that render can decide to open a closed panel, then
click the now-open panel's **Collapse information** control. The 3 December capture timeout at
`details-open-768` had that exact action sequence. The collector waits for selection instead of
adding a delay or retrying a toggle; a delayed-render browser regression covers automatic panel
opening and an explicitly closed panel in Chromium, Firefox and WebKit.
The corrected collector captured all 222 required Workspace states with zero automatic findings,
runtime errors or cleanup errors, with served bytes verified and preferences restored. Its packet is
`.cedar/reports/ui-followup-2026-12-03/workspace/`; the focused collector suites passed 16 tests.
This completes the capture gap, not an independent assessment of all 222 screens.

###### Automatic Checks

Some defects need no judgment to find. After recording each state, capture checks the page with axe
and with layout checks, and writes the results beside the state as `<state>.checks.json`. axe
applies every rule it tags for WCAG 2.0, 2.1 and 2.2 at levels A and AA, as the application suites
do, so colour contrast and the 24-pixel target size are included. The layout checks cover what axe
does not test:

- a page wider than its viewport, which scrolls sideways
- text its own box cuts off without an ellipsis or a line clamp
- a control the viewport cuts off, unless the region holding it scrolls sideways
- text drawn over other text, unless something opaque covers the lower text

Three more measure only the Designer, inside its shadow root, because they read the Designer's own
markup. A model reviewing a reduced screenshot misses each by a few pixels:

- a one-row text area holding one line whose line sits more than a pixel from its box's centre
- one-line boxes of differing heights in one settings tab
- a header's type off the line of the Name and Version labels, or of the field's name, beside it

A click on a tab moves the pointer away once the tab has opened, so the tab's hover state does not
read as a second open tab in the next capture. Every other pointer action leaves the pointer where
it was, because the hover it produces may be the state under review.

The checks run once the screenshot, accessibility snapshot and geometry are written, and move
neither pointer, focus nor scroll position. Before the screenshot, capture lets finite animations
finish, those inside shadow roots included, for at most 1.5 seconds, so neither the evidence nor the
checks catch a tooltip or message halfway through fading in. Text is compared only where it is
visible, so the part an ellipsis or an overflowing ancestor hides is cut away before any comparison.
axe leaves out Keycloak's sign-in frames and every frame from another origin, inside shadow roots
too. Neither is CEDAR's interface. The YouTube player that CEE's static YouTube field embeds is
YouTube's markup, and its violations would otherwise count against the capture.

`capture.json` groups the results under `automaticChecks` by rule and element across states, since
one defect seen at three widths is one problem to fix. The capture's summary line reports the number
of open groups, and `index.html` lists each with the states it appears in.

Each open group counts toward the verdict without a reviewer. A packet holding one validates as
`FINDINGS`, never `REVIEWED`. A result that is wrong about the interface goes into
`ops/e2e/ui-review/check-exceptions.mjs` with the application, rule, element and reason, and later
captures record its group as excepted. A real defect stays open until the product is fixed.
Reviewers do not repeat a group as a finding, and name one they judge mistaken under `limitations`.

The checks roughly double capture time: all four applications take about seven minutes instead of
three.

The targeted review of the 11 Metadata Editor `target-size` groups in
`$CEDAR_HOME/.cedar/reports/ui-review/rest-api-migration-20261129/metadata-editor/` is retained under
`$CEDAR_HOME/.cedar/reports/designer-ci-followup/`. All 16 occurrences came from controls at the
sticky header's scroll boundary while the collector centered another field. Replaying those states
and scrolling each flagged control fully into view cleared its finding without changing the UI:
the toolbar targets are 30 × 30, logo 216.8 × 40, choice-clear 28 × 28, and identifier actions and
numeric clear 36 × 36. The numeric input remains 271 × 21 and passes axe's spacing check when fully
visible. Restoring its captured y-coordinate of 148.5 reproduces both phone-width findings exactly.
`target-review/review.json` and `number-captured-position/review.json` retain the measurements,
screenshots and rescan results; the browser-session records retain fixture cleanup.

This is a disposition of the reported groups, not an independent review of all 233 captured states.
The sealed packet remains unchanged. No selector-wide exception was added: it would also suppress
a future genuinely undersized or obstructed control. A fresh review must still inspect the captured
state and distinguish an off-center scroll-boundary fragment from the control being used.

The same 11 groups in the 3 December 2026 automatic packet
`automatic/20261203T195719Z-da641f44/metadata-editor/` were rechecked against that day's
`da641f440907119728052d4a20cafb5fe320d257176aafff7765d585261350e2` runtime. The documented
`smoke:metadata-targets` regression passed all 32 states and 32 target rechecks across Chromium
and WebKit touch at 1440 and 375 pixels. Each revealed target passed axe size/spacing and received
the pointer; focus revealed each target above the sticky bars. Both sessions restored preferences
and cleaned their fixtures without runtime or cleanup errors. Evidence is retained in
`.cedar/reports/ui-followup-2026-12-03/metadata-targets/`. This resolves those reported groups as
scroll-boundary observations, preserving the original checks and adding no blanket exception.

###### Reviewing

Give the brief and evidence to a fresh reviewer context, without the implementation narrative or a
list of expected defects. The reviewer inspects the actual images and interactions, may explore
further in a separate directory with `session.mjs` (`openSession`) for the Designer or
`browser-session.mjs` (`openBrowserSession(directory, app)`) for the other applications, and
writes `review.json`. The review distinguishes observed defects from design proposals and
uncertainty, explains user impact, names its evidence, reports acceptable behavior and discloses
missing coverage. Each finding captions every file it cites in `evidenceCaptions`, saying what that
file shows for the finding to a reader who has not seen the capture, and a finding that leaves a
cited file uncaptioned fails validation. It may not change product code or baselines, and it does
not authorize a redesign. Each review assesses grouping, hierarchy, wrapping and use of space under
`composition`, because readability and containment alone do not establish good composition. A claim
that wrapping is necessary must rest on the actual contents, control and text widths, spacing and
available width. A narrow viewport alone is not evidence, and the review states its uncertainty when
fit cannot be established.

Validate the completed review with:

```bash
cedarcli test ui-review --app workspace --output /absolute/path/to/run/workspace --review /absolute/path/to/run/workspace/review.json
# Or validate all three: each APP directory must contain its own review.json and calibration-review.json.
cedarcli test ui-review --app all --output /absolute/path/to/run --review /absolute/path/to/run
```

`review-result.html` and `review-result.json` keep the assessment. `FINDINGS` exits 1 for reported
defects or open automatic check groups, and `DESIGN_REVIEW` also exits 1 when only design proposals
or uncertainty remain.
`INCOMPLETE` exits 2 for missing states or evidence, changed captures, stale sources, unverified
served assets, browser errors or failed fixture cleanup. `REVIEWED` exits 0: a complete review with
no unresolved findings, not release certification or proof of exhaustive coverage. Capture coverage
and file hashes are checked mechanically, while inspection coverage is the reviewer's attestation.
Validation does not rebuild or rerun the frontend suites.

Review evidence is immutable. A correction gets a new build and a fresh reviewer, and an earlier
sealed report remains evidence of its own build. Optional design proposals need agreement before
they are implemented, and they neither authorize a redesign nor block an otherwise accepted fix.

###### Coordinated Review

`cedarcli test ui-review-coordinate` reviews an **existing application capture** of the Designer,
Workspace, the Metadata Editor or OpenView with Codex or Claude, naming the captured application in
its instructions, scope and report. It does not capture the live stack, change product code,
replace baselines, or run as part of a frontend build. The input is the directory containing the
application's `capture.json`, not the parent of an `--app all` capture. The output must be a new,
separate directory.

```bash
cedarcli test ui-review-coordinate --capture /absolute/path/to/capture/designer \
  --output /absolute/path/to/designer-assessment --plan
cedarcli test ui-review-coordinate --capture /absolute/path/to/capture/designer \
  --output /absolute/path/to/designer-assessment
# Continue exactly the same packet, rules and model selection after interruption:
cedarcli test ui-review-coordinate --capture /absolute/path/to/capture/designer \
  --output /absolute/path/to/designer-assessment --resume
```

The plan verifies file hashes and assigns **every captured state**, supplemental states included.
It performs no model calls and writes nothing. Execution copies the evidence into the review output;
the original packet stays unchanged. Legacy calibration packets without image hashes must be
replaced by a new capture. The matching calibration key must be available locally.

`--reviewer` chooses the reviewer: `codex`, the default, or `claude` for Claude Code. Either must be
installed and signed in. Claude Code is found on `PATH` or at the path `CEDAR_UI_REVIEW_CLAUDE`
names, and the coordinator refuses to start while `claude auth status` reports no sign-in.
Execution sends the screenshots, crops, accessibility snapshots, visible geometry, recorded actions
and approved layout rules to the reviewer's service. Each reviewer works in an isolated directory
outside `CEDAR_HOME`, receives no project instructions, and gets every image attached explicitly.
Codex runs with its command, browser, plugin and image-loading tools disabled. Claude Code runs in
safe mode with no settings, MCP servers or slash commands and no tool besides its structured answer,
and the coordinator refuses a turn that used any other. The provider still receives the evidence. A
local runner is not offline inference. `--model` chooses a model, and omission uses the reviewer's
default. For comparable repeated assessments, specify the same reviewer and model. Each reviewer
keeps its own session records, so calibration can resume the session whose assessment it tests.
Claude Code keeps a transcript under `~/.claude/projects` and a copy of every image it receives,
about 1.3 GB over a full Designer review. The coordinator deletes them, with the session's
directory, after the session's last turn: calibration, or the single consolidation turn. A session
whose calibration has not completed is kept so a resumed run can finish it. The review directory
keeps every turn's prompt, image digests, events and answer either way.

A Claude review uses far more tokens than its assessments alone. The review of the 178-state
Designer touch capture on 24 November used about 23.8 million tokens and took about 35 minutes with
three workers: 9.6 million for its 26 review jobs and 14.1 million for its 33 verification jobs.
Fourteen of those verification jobs were split to one candidate each because their combined evidence
exceeded the reviewer's limits, and each split job carries its candidate's complete evidence again.
Calibration accounted for 12.9 million of the total. Its turn adds 24 labelled images, some 50
content blocks, so the prompt cache's lookup no longer reaches the cached conversation, and the turn
writes the whole conversation again.

With a claude.ai sign-in those tokens count against the plan's 5-hour and weekly limits. Once a
limit is reached, further use draws on the account's extra usage where that is enabled, and extra
usage is billed. Claude Code also reports a `total_cost_usd`, about $195 for this run, which is an
estimate at API list prices and not a charge. Check the plan's usage before a large run.

For a focused follow-up, repeat `--state ID` to select captured states. The coordinator adds
their linked before/after sequences, retains calibration and independent verification, and lists
every excluded state in the plan and report. Use `--plan` first to see the scope without model
calls. A successful focused assessment is labelled `TARGETED_REVIEWED` (or `TARGETED_FINDINGS`
and `TARGETED_DESIGN_REVIEW`), never full-application acceptance. Original capture blockers still
apply, and automatic findings still cover the whole packet. The board distinguishes targeted
reviews from full reviews. Resume requires the same selection. Full capture remains independent
of model review; use full reviews at milestones and focused follow-ups between them.

The default partitions eight states per reviewer with two concurrent jobs. `--batch-size` accepts
1–12, `--workers` accepts 1–4, and `--timeout` bounds each model turn (900 seconds by default).
A partition whose evidence exceeds the reviewer's limits, 900,000 characters for either reviewer and
100 images for Claude, is refused before any call, and a smaller `--batch-size` avoids it.
Verification splits its candidates to stay within the same limits.
Every supplied state and crop requires an explicit assessment. Every image a finding cites carries
one caption in `evidenceCaptions` saying what it shows for that finding, and an answer that leaves
one uncaptioned is refused. One state per partition is reviewed
independently a second time, and reported candidates receive independent verification. Each of these
reviewers' assessments is sealed before that same session sees the concealed calibration cases.
Its calibration answer must answer each case exactly once, and the answer schema names every case.
A verdict must follow the observation or reason behind it, because a verdict written first cannot be
revised by the reasoning that follows. On 25 November, Workspace's touch review missed a planted
defect four times with reasons such as "the issue flag should be true". Listing the verdict last
within each object does not secure that order. Within a small object a reviewer writes the short
verdict first: in the review of 30 November it wrote an aspect's status before its observation in
5,016 of 5,148 assessments, and a calibration flag before its reason in 2,959 of 3,373. It keeps the
order of an object's larger members, so the reviewer answers with its reasoning in one member and
its verdicts in a later one, named so that they also sort in that order: `observations` then
`verdicts` for an assessment's aspects and for calibration, and `assessments` then `verdicts` for
verification. The reviewer names a calibration verdict with the word `concern` or `acceptable`
rather than a bare flag. Read apart from its reason, `true` can mean "correct", and on 1 December two
reviewers that described a case as correct answered its issue flag true. The coordinator joins the two by identifier into the shape it stores, validates and
scores, so a verdict that is missing, repeated or names no case still fails validation. Codex's
answer as written is kept in `answer.json`; Claude's is in `events.jsonl`. Each calibration fixture also proves its premise by a
clear margin, since a layout that holds by a few pixels is one a careful reviewer can measure the
other way.
An answer that skips or repeats one has not been scored, so the same session is asked once more;
a second such answer leaves the job incomplete, with its session kept for a resumed run.
Failed calibration remains a blocker on resume; it is not rerolled until it passes. Infrastructure
failures may resume without rerunning completed jobs. A forced termination can leave
`.coordinator-lock/owner.json`; confirm its PID is no longer running before removing that lock.

Validator corrections may revalidate saved answers without rerolling them. The output records each
coordinator revision in `coordinator-history.json`; each job still checks its exact prompt, schema,
images and sealed response. Tighter validation schemas recheck existing responses; a changed review
prompt requires a new review directory. A structurally invalid assessment that has not been sealed
or exposed to calibration gets one fresh attempt, with the original retained as `invalid-assessment`.
Integrity failures and sealed or calibrated answers never receive that retry.
Findings from reviewers that failed calibration are explicitly provisional, even when another
reviewer agreed with them; the report remains incomplete.

The capture can link before/after sequences through each state's `relatedStates`. Every reference
must name a captured state. Independent verification receives those related states even when they
belong to another primary batch, so a follow-up outcome can settle an earlier uncertainty. These
links carry no verdict and do not substitute for the follow-up state's own primary assessment.
Geometry is sent as column/value tables with original row indices. This retains every supplied
value while reducing the size of related-state verification requests; it does not
trim controls or replace screenshot evidence. The exact submitted text remains in each job's prompt.
If combining candidates would exceed 900,000 characters, each candidate gets its own verification
job with all its referenced and related states. An oversized single-candidate request then shares
repeated values through an indexed table; recursively expanding those references reproduces the
original evidence exactly. Requests that already fit retain their original prompt bytes, so sealed
reviews can still be resumed. A request that still exceeds the limit remains an explicit blocker;
evidence is never truncated to force a request through.

Supplemental card crops intersect the viewport and every clipping ancestor, including ancestors
outside a shadow host. Cards hidden behind a scrolling pane cannot become blank crops, and capture
never scrolls to make a crop. Each new state's `cropBounds` records the exact visible portion and
the coordinator supplies that scope to its reviewer. A partial crop is not a full-card screenshot;
explicitly recorded scrolling supplies below-fold evidence.

`report.html` presents grouped actionable findings and design decisions, with uncertainty explicit.
An additional text-only consolidation groups repeated findings without changing their verdicts or
wording. It must retain every occurrence exactly once, cannot mix defects with design proposals or
uncertainty, and chooses its representative from the existing findings. Its prompt and receipt are
retained under `consolidation/`; it does not claim another visual review or calibration pass.
`report.json` retains all occurrences, verifier dismissals and blockers. `coverage.json` holds every
state's assessment, image hashes and link to the runner receipt. `jobs/` retains structured responses,
sealed digests, prompts, image-delivery receipts, event logs and individual calibration scores.
Missing assessments, changed evidence, tool use, failed calibration and original capture blockers
make the report `INCOMPLETE` (exit 2). Confirmed defects or automatic findings produce `FINDINGS`
(exit 1); design proposals or uncertainty produce `DESIGN_REVIEW` (exit 1); otherwise it is
`REVIEWED` (exit 0). Image delivery and assessment coverage are mechanically accounted for, but model
attention and the absence of missed defects cannot be proved. A historical packet's verdict concerns
that packet, not today's deployment.

The coordinator's report is separate from the single-reviewer `review.json` format and does not
replace a prior sealed review. Its offline tests use a protocol stand-in, which proves orchestration
and failure handling rather than visual quality.

###### Triaging Retained Reviews

A review ends with findings that still need a person's answer. `cedarcli test ui-review-board`
serves a local board for giving them. It reads every coordinated review under
`.cedar/reports/ui-review-coordinator` and every single-reviewer `review.json` under
`.cedar/reports/ui-review`, newest first and grouped by application. Each finding appears with its
verifier's decision and reasoning, its severity, whether a reviewer behind it failed calibration,
and the screenshots it cites, each beside the reviewer's caption where the review has one. Reviews
made before captions were required show the screenshots alone. Screens shows the review's per-state
assessments.

```bash
cedarcli test ui-review-board --plan
cedarcli test ui-review-board
```

`--plan` lists the reviews and decisions the board would show and serves nothing. Otherwise the
board listens on port 47831 of the loopback interface only. `--port` chooses another port, and 0
lets the system choose one. `--reports` names another report root. The page lists its keyboard
shortcuts in its header.

The **Tests** area reads retained journey history, local CI artifacts and job logs, frontend
failure bundles, and build command summaries. Latest suite runs shows category totals and each
suite's latest recorded outcome. Known tests means distinct named configurations ever observed,
not a current source-code inventory. Category counts use each known test’s latest observation,
so a later targeted run does not erase the other tests. Suite rows show their latest execution,
which may be a subset. Unavailable counts and reused summaries are shown separately.
Recent failures keeps current failures and recurring failures visible even after a later pass.
All tests supports repository/name/category filtering and pages of 100 tests, with numbering
across the filtered result. Run history exposes source identity and
retained diagnostics. Refresh records reads newly completed runs.

The board keeps a searchable test index separate from complete per-test evidence. Selecting a test
loads its full history against the same snapshot as its row and moves focus and the viewport to
the existing detail heading. Each row shows the latest recorded result and its date. Imported
failure-bundle results are labeled **Historical failure**, and a latest pass is labeled
**Passing — latest recorded**, including when repeated earlier failures keep it in Recent failures.
The attention summary separates these cases from other latest recorded failures. These are
recorded executions, not verification of today's source. The first-attempt counts, last-ten
outcomes, and forty-row detail view remain unchanged. No observations or retries
are discarded. The original full-inventory API remains available. Index and detail responses are
compressed when the browser supports it; an unchanged refresh transfers only synchronization status.

The board builds the index from every retained run, which with about 150,000 known tests takes 40
to 90 seconds. It keeps the last index in a disposable SQLite cache under
`$CEDAR_HOME/.cedar/cache/test-history/`, scoped to the home, report and local-CI roots. Opening
Tests, choosing a machine and the minute's reread show the last index at once, including after a
restart. A cache written by an earlier version of the board's history code is not used, so the
first reading after such a change waits for a build.

The board compares the files actually read, the report-discovery directories, the machine identity,
the shared bundles and its parser implementation with those the cache recorded. Edits (including
restored modification times), additions, deletions, atomic replacements and changed log targets
require a rebuild. The board rebuilds in the background, and the next minute's reread shows the
result. **Refresh records** waits for an index of the evidence as it then stands. Shared bundles
count by their content. Each bundle's name is the checksum of its bytes, so an upload that moves
one from the outbox to the shared folder requires no rebuild, while damage to one does.
Synchronization status changes alone do not rebuild the index. Parsed local runs also survive
restart, so a new remote bundle does not require reparsing unchanged local logs.

Each generation prepares all known machine indexes using the same run observations. Complete
per-test histories are stored once and decoded only when selected; a machine selection filters
that complete history using the same verdict/recovery rules as the original inventory. Cache rows
have checksums, cache files have private permissions, and publication uses atomic replacement.
Missing, obsolete or damaged caches rebuild from retained evidence; a cache write failure leaves
the in-memory view available. The cache is local derived data, never synchronized or authoritative.
Deleting it with the board stopped is safe and causes a rebuild on the next request; do not delete
the retained reports or shared history bundles.

The board retains four recent row/detail snapshots, including open SQLite readers across a cache
replacement, and reloads an expired or damaged selection automatically. Open source disclosures
and run evidence survive automatic refresh, and pending loads are not overlapped by minute ticks.
Automatic Nexus exchange runs in the same separate process used after CLI commands, with the
board's resolved profile passed to it; parsing old reports cannot hold the HTTP server's Python
interpreter lock. Stopping the board stops scheduling exchanges; an exchange already launched
can finish and retains its normal offline outbox/retry behavior.

On BMIR-GY0CVQ2Q96 on 30 November 2026, the persistent-cache comparison covered 6,261 runs,
94,285 configurations and 1,856,652 observations without evidence differences, including every
complete test history and both machine views. A newly started board with a valid derived cache
became visible in Chromium in 0.85 seconds (previously about 26 seconds). First machine selections
took 0.16 and 0.24 seconds (previously up to 5.6 seconds). Manual refresh took 93 ms and an unchanged
automatic refresh 33 ms / 211 bytes. Complete selected evidence still loaded in about 2 ms.

Creating the cache from scratch took about 40 seconds and 223 MiB on that archive, including all
machine indexes and durable evidence. A missing/invalid cache or genuinely changed source snapshot
can therefore still require a rebuild; restart timings are not empty-cache rebuild timings. These
measurements are not latency guarantees. Evidence and the full comparison are under
`.cedar/reports/history-cold-performance/` on that machine; earlier transfer/refresh measurements
are under `.cedar/reports/history-performance/`.

Test history is shared through the Nexus raw repository
`https://nexus.bmir.stanford.edu/repository/cedar-test-history/`. Both reads and uploads require
Nexus authentication. The CLI uses
`BMIR_NEXUS_USERNAME` / `BMIR_NEXUS_PASSWORD`, falling back to the `bmir-nexus-releases` server
in `~/.m2/settings.xml`. Each machine needs its own existing credentials; no credential file is
shared. The anonymous user’s `cedar-public-repository-read` role grants reads to the 20 existing
public repositories explicitly, excluding test history; new public repositories need a read
privilege added to that role. The legacy wildcard role is no longer assigned to the anonymous user.
Authenticated users still need appropriate repository permissions. Uploaded records include test
names, outcomes, timestamps, source identities, machine labels and failure diagnostics. Credential-shaped diagnostic values are redacted. Raw HTTP
reports, stored artifacts, workspaces and screenshots are not uploaded.

After `cedarcli build ...`, `cedarcli ci run ...`, `cedarcli test frontends`, `cedarcli test e2e`
and `cedarcli test cee-demos`, a background process uploads new observations and downloads other
machines' observations, including when the command fails. While the review board is running it
exchanges test and review history on startup and every 15 minutes, listing the repository once for
both. Each exchange costs requests in proportion to the history it lists, and Nexus Community
Edition allows 100,000 requests a day, so a shorter interval would approach that limit as history
grows. The visible Tests area rereads local records every minute, which costs no Nexus requests.
Its **Refresh records** button exchanges with Nexus first, waits for the exchange, about 30
seconds, and then waits for an index that includes what the exchange brought.
Offline failures never change a build/test verdict. Retained local results and downloaded history
remain available, and pending uploads retry on the next command or board synchronization.
The machine filter applies to counts and repeated-failure history; **All machines** combines them.
Suite rows, run rows and per-test history show the originating machine. Category totals count a
test configuration once across machines, while each machine's executions contribute to its history.

On another machine, update `cedar-cli` and the reporter-bearing repositories, then run:

```bash
cedarcli test history --machine-label "Laptop" --sync
cedarcli test ui-review-board
```

`cedarcli test history` shows local synchronization status without contacting Nexus. `--sync`
performs an immediate exchange and reports an error if it cannot finish. `--machine-label` changes
the friendly name without changing the machine's identity. The default label is its hostname.
The board shows the last successful synchronization and exposes failures under Evidence limitations.

The local `.cedar/reports/test-monitor/` directory holds `machine.json` (a generated stable UUID),
`runs/` (original observations), `outbox/` (durable pending uploads), `shared/` (verified downloaded
bundles), `published.json` (queued revisions), and `sync.json` (exchange status). Keep `machine.json`
local: do not copy it onto another computer. Historical records without origin metadata are labeled
as collected on the importing machine, rather than asserting where the original test executed.
Nexus stores compressed, immutable bundles under `v1/<machine UUID>/<SHA-256>.json.gz`, with
redeployment disabled. Each bundle is checksum-verified before use. A new version of an observation
replaces that observation in the view; retries of an upload and local/downloaded copies do not
increase the test count. There is no shared index to overwrite.

Nexus deletes test history after 30 days. The cleanup policy `cedar_raw_30day_test_history_purge`
on `cedar-test-history` removes `v1/` bundles published more than 30 days ago, and the daily
Cleanup service task applies it. The policy's asset-name rule, `^/?v1/.*`, leaves review history
under `review-v1/` untouched. Without it, the repository would gain about 200 files a day without
limit, and every exchange lists the whole repository. Each machine keeps its local and downloaded
copies, and never uploads an expired bundle again.
A lost upload acknowledgement is recovered by verifying the stored bytes. A damaged local bundle
is downloaded again. Do not delete the local identity or cache as a way to retry synchronization.

CLI shell test commands retain fresh individual results in
`.cedar/reports/test-monitor/runs/` before isolated workspaces are removed, on both success and
failure. Maven's sibling reactor modules are collected under their own repositories. The supported
formats are JUnit XML (Java, Node's test runner, pytest and Ember/Testem), Playwright JSON, and
incremental JSONL (Vitest, Jest, Karma and Python unittest). These reporters supplement the normal
console output without changing test verdicts. Playwright and Vitest retain individual retries;
Jest retains each invocation, with retry diagnostics where Jest supplies them. The board exposes
attempt details and recovery counts while counting each named configuration once per execution.
Repeated attempts preserve a failure even if a later repeat passes.

New reports live under each runner's `test-reports/`, separate from Playwright's disposable
`test-results/`. Local CI copies fresh reports after **every shell step**, including failed steps,
before later steps can overwrite them or the container disappears. It also keeps a run-scoped
`test-monitor-record.json`, so another execution of the same commit does not overwrite its history.
Job configurations remain separate; a second artifact copy is not a second observation.
GitHub test jobs upload structured results on success and failure, with 90-day artifact retention.
The local board reads local CI evidence; it does not fetch remote GitHub artifacts automatically.
The framework-consumer gate also copies each command’s reports before deleting its disposable
Angular, React or Ember workspace, retaining them beside its run logs.
The canonical Vitest reporter is `ops/testing/reporters/vitest.mjs`, vendored as
`scripts/test-monitor-vitest.mjs` beside each consumer. The canonical unittest runner is
`ops/testing/run_unittest.py`, vendored into standalone repositories that run Python tests; invoke it with
the usual unittest arguments. Keep vendored copies identical when changing either implementation.

The monitor also reads existing immutable REST and search check reports under
`ops/e2e/reports/smoke-gate/`, as well as journey history. REST checks, search checks and whole-stack
journeys have distinct suite names. Search's declared coverage gaps remain attached to run evidence.
Fixtures, stored artifacts and HTTP request bodies are not imported into test history.

These observations do not alter gate verdicts or permit retries. Direct commands outside cedarcli
produce the runner's report files; persistent monitor history is captured by cedarcli or local CI.
Old aggregate-only summaries remain visible with unavailable individual counts: individual results
cannot be reconstructed from those summaries. Historical failure-only bundles cannot establish
unbiased failure rates. Failure counts use up to twenty recorded first attempts; linked retries
remain visible without increasing that denominator. Different sources are shown explicitly, so
mixed results do not by themselves establish a flaky test.

All screens prefers the newest complete, verified-at-capture packet for each application and
profile. If none exists, it shows the newest available packet with its limitations. The capture
selector also exposes partial and older packets. Completeness is relative to the catalog recorded
with that packet, not today's catalog; the displayed build and date identify historical evidence,
not a check of the current deployment. Missing states, collection errors and diagnostic images
remain visible. A successful capture says nothing about whether the interface passed review.
Coverage overview shows required, captured and human-inspected states by category and viewport
width, with a category linking straight to its screens. The denominator is the packet's catalog;
supplemental and diagnostic images do not inflate it. It is not an inventory of every possible
product state.
Search matches names, identifiers, notes and categories. Category and viewport-width filters
narrow the list, and optional thumbnails give it a visual overview. The browser remembers the
profile, filters and selected state. Enlarge offers fit-to-window and actual-image-size viewing;
arrow keys step through the filtered list. These browsing choices do not alter evidence or answers.
The change filter compares each screenshot with the preceding complete capture of the same
application and browser profile. It distinguishes new, changed, byte-identical, missing and
no-longer-catalogued states; it is not a semantic layout comparison, so changing fixture text
can count as changed. Expand the comparison to see both images. Identical-image hiding affects
browsing only and never removes states from capture or review coverage.

Mark inspected, Needs attention, Bookmark and free-text notes work before a model review exists.
They are stored separately in `.cedar/reports/ui-review-board/screen-notes.json`, keyed by the
state and its screenshot, accessibility, geometry, checks and crop identities. Changed evidence
has no inherited inspection. Missing images cannot be marked inspected. An inspection is a
person's record, never an automatic acceptance verdict.

The board writes nothing in a review. Answers are kept in
`.cedar/reports/ui-review-board/answers.json`. Every review identifies its findings afresh, so the
same problem reported by two runs carries two identifiers. An answer therefore belongs to an issue.
The board opens an issue when a finding is first answered and numbers it within its application, as
in `designer-0001`. A later finding joins the issue when it is linked to it, and from then on shows
and shares its answer. Unlink detaches it again, and an issue with no linked finding is dropped. A
design decision and a captured state keep their own identifiers, which are already stable.

For an unlinked finding the board suggests up to three answered issues it resembles, best first,
and `l` links it to the first. Wording is compared by cosine similarity and captured states by
overlap, each weighted by inverse frequency, since a word or state most findings share says little
about which problem a finding describes. Suggestions start at a score of 0.5 and count as likely from
0.65, thresholds set by scoring every pair of findings across six retained Designer runs. A
suggestion can miss. Two findings worded differently on different states may describe one problem
and score lower.

The design decisions put to a person live in `decisions.json` beside the answers. A decision is
only worth a person's time if a real user reaches its situation in ordinary use, so check that
before writing one. A behavior seen only on a failure path the capture stages, or only in a
development build, is not a decision. Every decision takes the same form, which the board
checks:

- `summary` asks one question, ending in a question mark.
- `background` says how a user reaches the situation and what is going on there, in terms a
  person who has not read the review can follow.
- `steps` walks through the screens in order. Each step has a `path` to a screenshot relative to
  the report root, a short `title`, and a `caption` saying what that screen shows and why it
  matters. Look at every screenshot before captioning it.
- `options` offers at least two numbered choices, each with a `label` and a `detail`, and at most
  one marked `recommended`.

A decision that departs from this form is marked "Not ready to decide" on the board with what it
lacks, and `cedarcli test ui-review-board --plan` lists it and exits 1.

On page load, design-decision screenshots automatically follow the newest complete,
verified-at-capture packet for the original application's browser profile. Matching uses the
capture's state ID, including its viewport variant, rather than a filename guess. The original
step path stays in `decisions.json`; neither capture packets nor answers are rewritten or copied.
Historical review findings continue to show the exact evidence their reviewers assessed.
Set `followLatest: false` on a decision step to keep that step explicitly pinned.

An identical image keeps its reviewed caption. A changed image uses its new capture's note or
description, with the capture date and profile, and the existing "Not ready to decide" message
asks for the question and background to be checked again. A recorded answer remains the person's
answer to that design question; it is not acceptance of a newer screenshot. After inspecting the
new evidence, update the step path and caption to establish a new reviewed reference. If the newest
complete packet no longer contains the state, or its image checksum is missing or invalid, the
board labels the original image as historical and explains the limitation. A newer partial or
unverified packet never replaces complete evidence. Legacy images without state metadata remain
pinned. Selection happens when the page loads, so an open image or note is not replaced mid-review.

This selection adds no screenshot copies, periodic capture jobs or model calls. Existing screenshots
account for most retained storage; decision text and answers are small JSON files. Retention and
capture cleanup remain separate from selecting which image a decision displays.

#### Sharing review decisions and answers across machines

Review metadata sharing is separate from test-history sharing and is opt-in on each machine:

```bash
cedarcli test review-history --enable --sync
cedarcli test review-history                 # local status, including conflicts and pending uploads
cedarcli test review-history --sync          # exchange now
cedarcli test ui-review-board               # exchange at startup and every 15 minutes while open
```

Use each computer's own existing test-history machine identity and Nexus credentials. Do not copy
`machine.json`. Metadata uses immutable `review-v1/<machine>/<checksum>.json.gz` revisions in the
existing private `cedar-test-history` Nexus repository. Only `decisions.json` and `answers.json`
are exchanged. Screenshot bodies, capture packets, screen-inspection notes, raw reports and
credentials stay local. The original metadata files are backed up once under
`ui-review-board/sharing/original/`; immutable revisions retain subsequent values and deletions.
The journal and pending outbox are under `ui-review-board/sharing/`. Repeating an unchanged
synchronization adds no revision. Offline edits remain available and queued for retry.

Shared decision steps carry application, browser profile, state ID and reference-image checksum.
Each machine resolves those identifiers against its own verified captures. If it has no matching
capture, the existing evidence-limitation message explains the absence; sharing metadata does not
claim that another machine's screen was inspected locally. Reload the page after synchronization
to see received metadata, without replacing an image or note during an ongoing review.

Decision slugs and their answers are shared identifiers. Answers and links for machine-specific
review findings carry a machine namespace, so two local `designer-0001` issues cannot overwrite
one another. Received issues appear in the existing answer list and can be linked to local
findings; original findings remain tied to their local evidence.

Revisions name the prior revisions the edit was based on. Concurrent differing values are retained
and reported as conflicts; every machine selects the same provisional value using revision order,
with an explicit conflict note in the existing decision/evidence area. This is not automatic
approval. Inspect the competing revisions named by `cedarcli test review-history`. Recording the
intended answer again resolves an answer conflict against all received revisions. For a decision
definition, edit the local definition as needed and confirm its reported key:

```bash
cedarcli test review-history --resolve decision/<slug> --sync
```

Never resolve an unseen revision by copying one computer's entire metadata directory over another.
Setup and verification on one computer do not establish that any other physical computer has
enabled sharing or synchronized.

A review produced outside the coordinator appears on the board once it is stored in the
coordinator's format. `designer-claude-mouse-20261124` holds a Claude review of the final November
Designer mouse capture this way, with its method and its departures from the coordinator in
`method.json`.

###### Sealing and Calibration

Keep `calibration/packet.json` and its images out of the reviewer's first pass. Once the
application assessment is complete, freeze it before exposing calibration:

```bash
cedarcli test ui-review --app workspace --output /absolute/path/to/run/workspace --seal-review
# --app all seals review.json independently in each application directory.
```

Sealing writes `review-seal.json`, and final validation rejects an application assessment changed
after it. Only then give the reviewer the calibration packet, never its answer key or fixture
sources. The key is written outside the packet, under `$CEDAR_HOME/.cedar/ui-review-keys/` and
named by the hash of `calibration/packet.json`. Validation looks it up there, so a packet changed
after capture, or one whose key is missing, cannot be scored. The packet records the digest of each
image it shows, and scoring refuses a case whose image is missing or changed, since a reviewer judged
the images and not the packet. The calibration assessment names every
case as `{id, issue, reason}` under `cases` in `calibration-review.json` beside the application
review. `--review` scores it and leaves acceptance incomplete if a concern is missed or an
acceptable control is flagged. Findings from the application remain useful even when calibration
prevents acceptance.

Each capture draws its own sixteen miniature interfaces, eight behavior cases and eight composition
cases. Every probe can render either a concern or an acceptable control. Behavior probes cover an
overview toggle, cancellation, a save action that enables on input, a clipped action label and a
covered pointer target. Composition probes cover overlapping identity text, clipped setting labels,
overlapping input controls, and aligned or misaligned row controls, with acceptable fitting/wrapped
identities and wide/narrow settings as controls. The identity and input-overlap probes assert
rectangle intersections in the browser, and clipped labels must overflow their visible boxes.
Short stacked identities, detached labels and interrupted settings groups are no longer scored
as defects. Each family holds every probe at least once and between two and six concerns, and each case's polarity, wording set,
identifier and position are random. Neither the set of probes nor the number of concerns therefore
reveals an answer, and a reviewer who has seen an earlier packet holds no answers to the next.
Composition misses and false alarms are scored separately from behavior. The generator proves each
fixture's layout or behavior premise in the browser before exposing the packet, so an invalid
fixture cannot score a reviewer. The seal prevents later revisions to the application verdict.
Compliance with the blind-review instructions, not the seal, establishes that answers were not seen
early. One small synthetic run does not establish production recall or general design judgment, and
the fixtures are never injected into an application.

###### Harness Tests

The harness tests run in release-tooling CI and locally with
`npm --prefix ops/e2e run test:ui-review` from `cedar-development`. They validate evidence and
verdict handling, not the product's visual quality. A dry run of each collector against an inert
browser stand-in checks, without a stack, that it records exactly its catalog states. The browser
tests need only Playwright's Chromium. They check evidence capture, focus and card crops on
scrolled pages, touch taps, and every calibration probe variant in every wording set.

###### Agreed Layout Behavior

Reviews settled the following layout behavior with the user. Preserve it unless a change is agreed.

In the Designer:

- Below 600 pixels of component width, the Preview toggle switches between full-width authoring
  and full-width Preview. The editor stays mounted with its scroll position and settings, and
  covered authoring controls are inert and hidden from the first frame after a resize. Closing
  Preview, Escape or opening Overview returns to editing. The switch follows the embedded
  component's width, not the browser viewport, and wider components keep the side-by-side layout.
- Field headers wrap according to their contents rather than at a fixed pane width, and keep the
  name, type, occurrence range, validation feedback and actions available.
- Designer Preview opts into CEE's default-off `wrapFieldNames`, so complete names wrap together
  with their required marker while occurrence ranges and property controls stay available.
  `previewMode`, which hides CEE's identity header, is separate. The Designer keeps that header,
  and ordinary read-only embeds keep their layout unless they opt in.
- Settings tabs wrap with a 4-pixel row gap, 16-pixel horizontal spacing and 36-pixel targets.
- Minimum and Maximum share a row at the 210-pixel intermediate Configuration width and stack at
  the 125.5-pixel phone width, keeping full labels and keyboard order.
- The two Property IRI actions form one group that wraps as a unit. Its place follows the width of
  the Configuration pane, not the viewport. It sits beside the IRI value when both fit on one row
  and moves beneath the full-width value when they do not, as with both panels open at 1024 and
  900 pixels. In the narrowest pane the actions wrap within the group. Both controls and the
  complete IRI stay available throughout.
- In an overflowing annotation table, keyboard focus brings the removal button and its focus ring
  fully into view, and the table keeps its ordinary horizontal scrolling.
- The Designer updates or retires its own validation-count announcement when the issue set changes,
  preserving queued action feedback and newer unrelated announcements.
- On a device that cannot hover, the actions between two cards show above the selected card, and
  tapping a card selects it. Their full wrapped height is reserved above the card, so they do not
  cover its identity, Delete action or the preceding card. Escape dismisses them without collapsing
  that space; selecting another card moves the reserved row to that card and ends the dismissal.
  Keyboard focus or pointer hover on an insertion row also reserves its height on these devices,
  and the row keeps that space while its field picker is open. Mouse devices keep
  their existing hover/focus overlay behavior.

In Workspace:

- Wrapped breadcrumbs stay above the filters, and each separator stays with the complete folder
  name that follows it.
- The listing viewport shrinks rather than pushing paging off the screen. With both tablet panels
  open and long paths, the breadcrumbs, filters and listing scroll together in a region above
  paging, and paging keeps a strip of its own, so it never covers the toolbar or the table heading.
- At tablet width with the information panel closed, the list's name column gives way first, down
  to 160 pixels, so every column, each row's actions and Sort options stay inside the listing. With
  the information panel open there is no such room, so the table keeps its 570-pixel minimum and
  scrolls sideways beneath its last column. That column, holding each row's actions and Sort
  options, stays at the listing's right edge and continues its row's colour and outline. On phones
  the whole table scrolls sideways.
- On phones, explicitly opening information focuses and scrolls to it, and closing it returns to the
  selected row. Ordinary selection does not jump.
- The List/Grid switch and the grid Sort control form one wrapping group.
- Read-only Preview shows CEE's complete field and element names, and Try Out keeps its editing
  configuration.
- Report enrichment stops on listing changes, page hide and destruction, and resumes after a
  back/forward-cache return without replacing the listing or selection. A transport interruption
  ends the batch before another starts, and ordinary HTTP refusals stay specific to their item.

In the Metadata Editor and CEE:

- The Metadata Editor opts into full field names and template descriptions. A generated saved name
  appears in the name input, and edits made during the save stay unsaved.
- CEE wraps complete element identities in hosts that opt into full names, and separates
  repeated-element controls from headings when their rendered contents collide. Paginated
  occurrence controls share the existing action height and move beneath a field identity on
  collision.
- Insets are proportional up to a 400-pixel local component width. The shared inset recipes use
  container units, so heading, content and pager align against the same width. Phone nesting insets
  are unchanged by agreement.
- CEE remeasures paragraph controls after host width changes.
- A link an author writes in rich text takes the strong primary colour rather than the browser's, and
  keeps its underline. Authors set rich text on light tints, and the ordinary primary falls below
  4.5:1 on a grey such as #e8e8e8, where the strong shade keeps 5.6:1. A colour the author set on
  the link still wins.

In every application, text is sized in pixels by agreement. A larger browser default text size
therefore leaves it unchanged, while browser zoom enlarges it; the text-size states record that
behavior rather than a defect.

###### Retained Evidence

Review packets are kept under `$CEDAR_HOME/.cedar/reports/ui-review/`, outside version control.
Each directory's `review-result.html` or assessment page records what was reviewed and found.

The 2026-11-23 follow-up passed 687 term-picker browser cases, 4,764 CEE cases, 3,492 CED
cases and 2,235 Designer-host cases. Forty repeated focus checks and twelve lower-concurrency
Firefox validation checks passed without retries. The frontend reactor deployed and verified its
served packages; whole-stack smoke refused the backend binaries because newer backend commits
were not deployed. Those services were left untouched. Capture readiness polls from Node, since
Angular-patched browser promises can otherwise let WebKit continue while the screen is still
loading or saving; the harness's 39 unit and 16 browser checks pass.

The subsequent diagnostic review assessed all 318 captured states (163 mouse and 155 touch).
Delivery receipts, assessment image lists and SHA-256 checks agree for all 564 state images/crops.
This is assessment coverage, not acceptance: only 139 mouse and 48 touch primary states have
passing calibration, and both reports remain `INCOMPLETE`. The touch packet predates restoration
of six Safari keyboard creation states; the restored catalog then required 161. The complete
recapture attempt (`designer-independent-fixes-touch-diagnostic-20261123-04/`) stopped before its
first state because the profile service returned 503. Services were not restarted.

Follow-up source fixes keep a phone branch's release count beside its version, contain the nested
results grid's excess outer scroll range, and preserve a full-strength focus ring on an unavailable
Overview move button while keeping its arrow muted. These pass 33 picker and 21 Overview browser
checks across Chromium, Firefox and WebKit, but are not in the deployed capture above. Future
calibration packets also show readable rows after the acceptable paging action and use a narrow
settings example whose labels demonstrably require stacking in every wording set. Existing sealed
review answers and calibration scores were not changed or rerolled.

The later offline touch update reserves the full insertion row and keeps it stable through
focus-to-pointer transitions, picker opening and Escape dismissal. Its final targeted run passes
36 browser cases across Chromium, Firefox and WebKit, including 15 new phone/tablet/split-pane,
nested-destination and short-phone insertion checks. Another 189 read-only cases pass; the broader
insertion/keyboard/header/reorder run passed 231 cases, with its three touch-expansion failures
resolved and included in the final 36-case run. The Designer's 17,129 unit tests and coverage gate,
source lint, typecheck and production build pass. The review harness passes 55 checks, and the CLI
review/coordinator suite passes 49 tests plus three subtests. Rendered evidence, the tested bundle
manifest and logs are retained in `$CEDAR_HOME/.cedar/reports/designer-touch-offline-20261123/`.
These are isolated component checks, not a backend capture or a new AI acceptance review.

The fresh 2026-11-23 review uses deployed graph
`337272cb68f0980bda160a6007af8d101b3b5f25dca5b35d544387ec7ba53c56`. Both profiles have
complete catalogue coverage: 163 Chromium states and 161 WebKit touch states, all assessed and
calibrated. All 582 state screenshots/crops match the capture hashes, delivery receipts and sealed
assessment image lists. All 80 primary, duplicate-audit and finding-verification reviewer sessions
pass calibration; both reports are `FINDINGS`, with no review-completeness blockers. The captures
have no automatic findings, browser errors or cleanup errors. Infrastructure-interrupted jobs were
resumed without changing completed sealed reviews, and earlier summary groupings were retained
before regrouping the recovered findings. The combined proof is
`$CEDAR_HOME/.cedar/reports/ui-review-coordinator/designer-fresh-20261123-summary/coverage-audit.json`;
the reports are in the sibling `designer-fresh-mouse-20261123/` and
`designer-fresh-touch-20261123/` directories. This proves delivery and recorded assessment coverage,
not absence of missed defects or coverage of interactions outside the catalogue. Outstanding
presentation choices and focused evidence gaps remain on the frontend roadmap.

| Directory | Contents |
| --- | --- |
| `designer-independent-fixes-diagnostic-20261123/` | 163/163 mouse-profile states on frontend graph `83a9ba4b253203632103c5dda0d2cd449642a6b21b48daf13eb30e9c1b598164`, with zero automatic findings or cleanup errors and one unattributed browser 404. Includes real Tab entry with fully visible Attribute Value labels, the missing Configuration footers and multiple-value creation controls. Diagnostic: another session committed a test-mock update after deployment, so source-freshness acceptance is blocked. The matching coordinator directory uses the same name. |
| `designer-independent-fixes-touch-diagnostic-20261123-03/` | All 155 captured touch states assessed on the same deployed graph; six additional keyboard creation states are required by the current 161-state catalog. No runtime or cleanup errors. Eight grouped automatic target-size findings require verification, including field names, delete actions and validation badges. The coordinator directory is `designer-independent-fixes-touch-diagnostic-20261123/`. |
| `designer-confirmed-fixes-20261122-03/` | 154/154 Designer states assessed, with 279 state images/crops and no automatic findings, runtime errors or cleanup errors. The matching coordinator directory is `designer-confirmed-fixes-20261122-02/`; its report remains `INCOMPLETE`: 22 of 36 reviewer sessions passed calibration, while 14 rejected the same short-identity stacking probe. All image hashes match the capture; 114 primary states have passing calibration. No reviewer was rerolled. |
| `designer-confirmed-fixes-20261122-02/` | 154 Designer states and 279 state images/crops after the initial presentation fixes. The matching coordinator directory `designer-confirmed-fixes-20261122/` assessed all 154 states but remains `INCOMPLETE`: one reviewer missed calibration and four verification requests exceeded the runner's text limit. This packet and those answers are retained unchanged. |
| `designer-calibration-behaviors-20261122-03/` | 139 Designer states, including trailing creation controls reached and activated by pointer and keyboard, a post-deletion save refusal and successful correction, and initial term search loading/settled outcomes at desktop and phone widths. Includes the corrected calibration fixtures. Coordinated results are under `$CEDAR_HOME/.cedar/reports/ui-review-coordinator/designer-calibration-behaviors-20261122/`. |
| `20261115-designer-pilot/` | The first Designer review, with `pilot-assessment.html`; `reviewer-audit.json` records a withdrawn pointer finding. |
| `20261115-rubric-comparison/` | The same screenshot regions reviewed under the original and the revised rubric. |
| `20261115-designer-integrated-review/` and `20261115-designer-current-review/` | Sealed Designer reviews; each has its assessment in the matching `-assessment/` directory. |
| `20261116-layout-refinements/` | The approved settings-tab and Property IRI changes. |
| `20261116-phone-layout-final-review/` | The first `REVIEWED` Designer packet. |
| `20261116-workspace-metadata-acceptance-review/` | The Workspace and Metadata Editor review that found the tablet listing, repeated-element overlap and phone nesting defects. |
| `20261117-responsive-final-review/` | Reviews of the responsive corrections, including the open long-path tablet layout proposal and the smoke runner correction under `runner-correction/`. |
| `20261117-approved-layout-review/` | Focused acceptance of the List/Grid grouping and read-only Preview names. |
| `20261118-maintained-verified/` | The first capture by the maintained collectors, never reviewed, and collected against an earlier catalog that validation now refuses. |

The 23 November Designer follow-up used reactor graph
`e80d4ed7da06d4917513a1235678fae2901eb697888c9e545d189271f6362e6f`.
The frontend gates and served-bundle verification passed, including 3,477 Designer browser checks,
25 visual comparisons, 17,071 Designer unit tests, 4,756 CEE browser checks, 678 term-picker checks,
2,235 Designer-host checks and the three framework consumer demos. Whole-stack smoke stopped at
backend freshness: the running services used `cedar-microservice-libraries` source `42085c06`
while the checkout was `5e9e1592`. No backend redeployment was performed for this UI follow-up.
The build report is `.cedar/build-reports/frontend-runs/20261123T134648Z-909aedd6.json`.

The final coordinated report retains four grouped findings and six design/uncertainty groups.
Two findings concern hidden loaded ontology release history and abbreviated phone source details;
each includes an occurrence with both primary and verifier calibration passing. The other two
request visible creation or result-disclosure cues. Treat those as design decisions, not permission
to add UI. The retained loading-state evidence in the preceding capture also shows a temporary
“0 releases” heading while releases are being read; the final capture waits for loaded rows and
does not supersede that observation. Its follow-up belongs with the remaining term-picker work.
The complete review remains unqualified despite full assessment coverage: all 14 calibration
failures concern the same readable two-line identity, which the answer key requires on one line.
These responses and their scores remain unchanged. The frontend roadmap tracks the remaining
product findings, evidence gaps and design/calibration decisions.

##### Final Designer Verification on 23 November (24 November UTC)

The expanded catalogue has 180 Chromium states and 178 WebKit touch states. The complete
coordinated review of graph `065ecb914b666ab80ce803335e4f39b06172094696e5a9a42c29f3518d2e2770`
assessed and calibrated all 358 states: 100% of that catalogue. All 47 primary, duplicate-audit
and finding-verification jobs passed calibration. The 625 state screenshots/crops match the
capture hashes, delivery receipts and sealed assessments. Three oversized related-state
verification requests were recovered using lossless evidence-value sharing; completed answers
were preserved, not rerolled. The capture has no automatic findings, runtime or cleanup errors.
The proof is `$CEDAR_HOME/.cedar/reports/designer-verification-followup-20261123/coverage-audit.json`;
the full reports are under `.cedar/reports/ui-review-coordinator/designer-verified-fixes-{mouse,touch}-20261123/`.

The added states record ordinary scroll reachability for DOI and break settings, the 900-pixel
Property IRI action row, the Page Break creation choice, the settled Overview-selected card header,
initial search feedback without delayed responses, first/last release rows, restored search
scrolling, and phone validation and retained-draft screens. The capture remains a finite catalogue,
not a claim to cover every possible document or interaction.

Subsequent fixes align wrapped validation bullets with their first line, prevent a touch Save
from leaving a hover tooltip over its failure message, and clip supplemental card crops to the
portions actually visible through their scrolling ancestors. A fresh 31-state follow-up on graph
`df0640ed9cfd50765e50c886f87e999d233abcd1bc7aba772270251aa2d10458` reviewed every state rendering
the affected finding links, plus normal, collapsed, draft and touch failure controls. Each state
received two independent assessments; all eight jobs passed calibration. Its proof is
`designer-verification-followup-20261123/targeted-alignment-audit.json` under the reports root.

That review identified one further defect: inactive field and element reorder grips remained
full-strength during retained-draft recovery. Both now use the existing disabled opacity only
while the component is inert. Six engine/width regression cases fail against the prior deployed
bundle at the grip check and pass against the correction, also checking normal and restored editing.
The final reactor passed 3,507 Designer and 2,273 host browser checks, with one declared Firefox
case skipped because touch coverage runs in Chromium and WebKit. Build, deployment, served-byte
verification and whole-stack smoke passed. The timing record is
`.cedar/build-reports/frontend-runs/20261124T072737Z-32cdbaad.json`.

Fresh final captures contain all 358 states and 1,075 viewport/card images on graph
`bdf6eef742425749f2ee6e2d888d1c8e07265666d3b43eb842073fb385a1c34f`, with no automatic findings,
runtime or cleanup errors. The final grip follow-up independently reviewed six states per profile
twice: empty, single, nested, desktop/phone draft offered, and draft restored. All four jobs passed
calibration; image hashes, sealed answers, delivery receipts and same-thread calibration agree.
Its proof is `designer-verification-followup-20261123/targeted-grip-audit.json` under the reports root;
the reports are in `ui-review-coordinator/designer-grip-final-targeted-{mouse,touch}-20261123/`.
This is focused verification of the final change, not a second whole-catalogue review.

No confirmed defect remains in this scoped follow-up. The mouse reviewers repeated a question
about hidden resting creation controls; the agreed mouse hover/focus behavior and recorded
activation evidence already settle it. Preserve that design. The phone toolbar also preserves its
existing wrap: its contents and required gap need 352.94–353.02 pixels in a 351-pixel space.
The remaining six product choices are in the frontend roadmap and
`designer-verification-followup-20261123/design-decisions.json`. Raw review answers remain intact;
`final-triage.json` beside that file records the disposition separately.

##### Investigating intermittent browser timing failures

The 18 November investigation is retained under
`$CEDAR_HOME/.cedar/reports/startup-stalls/20261117/` (the directory uses the UTC start date).
`investigation.json` hashes the original evidence and distinguishes confirmed defects, controlled
reproductions and unresolved attribution. Its isolated CEE and CED probes use the selected immutable
reactor bundles; the Workspace probe uses the deployed build bytes. It preserves the existing
30-second test/navigation and 20-second CEE readiness deadlines and uses no retries.

The November 26 target-size reactor also recorded a 30-second Firefox timeout in Workspace's
`double-clicking any part of a instance grid card opens its editor` test. Its original failure is
retained at `.cedar/build-reports/failures/20261127T061420Z-e7cc4cd0/`. Three focused repetitions
with traces pass at the original deadline, under
`.cedar/reports/target-size-triage-20261126/workspace-firefox-repeats/`. The complete rerun also
passes all 2,653 Workspace browser tests. These passing runs do not establish the timeout's cause;
no navigation assertion, timeout or retry policy changed.

The follow-up evidence is under `.cedar/reports/firefox-navigation-20261126/`. Its source and
deployed-bundle hashes are in `provenance.json`. At 12 workers in the normal Linux Playwright
container, 48 repetitions of the four grid-card editor cases and all 884 Firefox cases pass at
the existing deadlines. The instrumented explorer cases record browser lifecycle/heartbeat,
requests and worker event-loop delay alongside server timing/resource measurements and full
traces. The isolated copy's initial missing build-statistics/CEE-fixture failures are collector
errors, retained separately; they are not reproductions of the navigation timeout.

The original failure has no trace, so even the action that consumed its deadline is unknown.
Workspace now retains Firefox failure traces by default. DOM snapshots must stay enabled because
Playwright also uses that option to enable network recording; the default omits the screenshot
filmstrip and source copies, and discards passing traces. `CEDAR_TEST_TRACE=on` still enables the
full trace in every engine. A deliberately blocked navigation proves that the default retains the
timed-out `goto`, its error, DOM snapshots and 15 network records in a 105,704-byte trace, while a
passing navigation leaves no trace (`retention-check.json`). This verifies evidence retention,
not the historical timeout's cause. Product navigation and the browser test assertions, deadlines
and zero-retry policy are unchanged. The full-trace override retains the filmstrip and source files
(`full-trace-override.json`), and all 2,653 Workspace browser cases pass with the new default and
the temporary diagnostic hooks removed (`all-browser-verification.log`).

The November 29 trace in `.cedar/build-reports/failures/20261129T140651Z-58b25e8d/`
identifies a separate grid-card setup race: reloading beneath the previous target's stationary
pointer opens its name tooltip over the next date click. Each target case now moves the pointer
outside the card before reloading. Sixty repetitions across Chromium, Firefox and WebKit pass
against the current source-built Workspace bundle, with the same assertions and deadlines and no
retries. The bundle identity and focused result are retained under
`.cedar/reports/search-performance-20261129/frontend-checks/`. This focused result does not replace
the full reactor or establish the cause of the earlier script-termination failure.

The CED Firefox failure in `.cedar/build-reports/failures/20261129T142851Z-0c001d81/`
occurred in the combined published-field/read-only accessibility test. Eight isolated repetitions
with full traces exhausted the deadline during axe scans after field interactions had completed;
the traces are in the same evidence directory's `ced-readonly-before/`. The eight accessibility
states now have independent tests, as the editable-field tabs already do, and each tab test also
checks the complete tab inventory. The accessibility rules, assertions, deadlines and zero-retry
policy are unchanged. The field-insertion scroll test also waits for the picker's opening scroll
before resetting its starting position. These nine cases pass three repetitions in each engine
(81 executions). This identifies the reproduced scan-budget problem, not the cause of every
historical settings-tab timeout.

The subsequent full reactor, `20261129T144539Z-e22720cb`, passed 1,635 CED browser cases before
Firefox's palette-close assertion failed. Its screenshot and context are retained in
`.cedar/build-reports/failures/20261129T150053Z-023e2311/`; the full trace was not enabled.
The failing browser stage used native macOS Firefox. Twelve isolated repetitions of the unchanged
case pass in the Linux Playwright container with failure tracing enabled, at the same deadlines and
with no retries. Their result is `ced-palette-close-repeats.log` under the search-performance
evidence directory's `frontend-checks/`. The different platform and focused workload do not rule
out the failure or establish its cause. The full reactor stopped before redeployment and
whole-stack smoke.

The failing case is `browser/tests/focus-return.spec.ts`,
`adding > closing the palette with its Close button returns focus to Add field`. Native macOS
Firefox reproduces it under load. With twelve busy processes beside 16 test workers, one of 150
repetitions failed with a full trace; forty repetitions at eight workers on an idle machine all
passed. The palette fades in with a short slide, and `FieldTypePickerComponent`'s first render
scrolls the designer list smoothly, over about 650 ms, to bring the palette into view. In the
failing trace Playwright pressed Close about 110 ms after the palette appeared, at a point 47 px
below where Close comes to rest. Its stability check compares two animation frames, and a stalled
scroll frame satisfied it. Instrumented runs show what follows. The press lands on Close, the
release lands on the moving palette, and the browser sends the `click` to their common ancestor,
so `close()` never runs. A controlled press during a scroll reproduces this every time. The
original failure screenshot shows the pointer resting on the Temporal tile below Close.

The palette-close tests now record the list's scrolling before opening the palette and wait for
the slide to finish and the list's `scrollend` before pressing Tab. The wait precedes the Tab
because moving focus interrupts the smooth scroll without a `scrollend` in Chromium and cancels it
in WebKit. The real click, assertions, deadlines and zero-retry policy are unchanged, and the
product needs no change. Under the same load, 300 Firefox and 450 three-engine repetitions pass.
The reproduction trace, instrumented recordings and repetition logs are under
`.cedar/reports/ced-palette-close-20261129/`. The full reactor at fix `b0efbde`, with four
term-picker test races fixed beside it, then passed all 3,537 CED browser cases, redeployment,
served-bundle verification and every whole-stack smoke tier, recorded as
`ops/e2e/reports/smoke-gate/e279a8d5a59f5913.json`.

The five CED unit timeouts in `20261129T140957Z-6d3519c0` have not recurred. The cases normally
cost 0.05 to 0.7 s, roughly fifty times the cases beside them, and two of the failure stacks end in
a bundled module's one-time initialization. In the failing reactor the unit stage ran 17,103 tests
in 160 s, 109 s of it test execution. After a restart of the workstation, the same gate at the same
allocation (9 unit workers in a 12-worker pool, with coverage) ran them in 16.6 s, about 10 s of it
test execution. The failing run's tests therefore ran about ten times slower, and a 0.5 s case
reaches the 5-second deadline under that slowdown. Before the restart, the workstation held a load
average near 100 with the CPU mostly idle, `launchservicesd` at about 150% CPU and about 12 GB in
the memory compressor. These observations point to host starvation, not to the tests, but no
measurement taken during the failing run confirms it. The gate's output and load samples are under
`.cedar/reports/ced-unit-timeouts-20261129/`. A local checkout has warm lint and type caches that
the reactor's fresh copy lacks, so a checkout gate loads the unit stage less than the reactor does.

The original CEE readiness trace contains successful asset responses and a rendered form, but one
simple browser evaluation took about 39.5 seconds. The other CEE failure reports slow document/helper
requests and a navigation deadline. These are browser-side timings, not measurements of server work.
Workspace's earlier trace contains successful document/assets, but no API/config request before
navigation completes during teardown around 42 seconds. Its log has no matching server exception.
The old CED log instead identifies settings-tab visibility after outline navigation, when the app
was already interactive. The old retention order omitted its named trace. These observations do
not establish a common cause or demonstrate that competing Java builds caused them.

With 12 workers, 36 unchanged CED Firefox interaction repetitions pass. The CEE baseline's 24
fixture starts and 12 empty-page controls pass; the slowest measured fixture start is 1,003 ms.
After correcting the server defect below, 36 Workspace starts across Chromium, Firefox and WebKit
pass, with a maximum of 864 ms. The probes collect navigation/resource timings, browser heartbeat
and available long-task measurements, server request/event-loop timings, and Linux CPU/memory/I/O
pressure and cgroup counters. The retained `probe-monitor.mjs`, startup probe specs and JSON reports
make the observations inspectable. Use a complete isolated copy and record exact bundle hashes;
a missing fixture directory is a collector error, not an application startup failure.

A deliberate 0.5-CPU Docker limit with 12 workers produces a 30-second page-setup deadline before
CEE loads; the measured setup lasts about 40.7 seconds under scheduling delay. CPU throttling is
recorded, and maximum server event-loop delay rises from 36 to 602 ms. This is a positive control
for resource starvation, not a reproduction proving the cause of the historical stalls. The
original failures lack simultaneous resource/server measurements, and passing repetitions do not
settle their cause. Capture those signals alongside a retained Playwright trace on recurrence.

The isolated Workspace probe omitted its image directory and exposed a concrete harness defect:
`browser/serve.mjs` committed HTTP 200 before awaiting a file read. A missing asset then attempted
HTTP 404, threw `ERR_HTTP_HEADERS_SENT`, killed the server and caused other workers' navigation to
receive connection refusal. The server now reads before committing headers and returns 404 while
remaining available. A regression sends concurrent missing-font/image and valid document/bundle
requests and checks a later successful navigation. It runs in the existing tooling gate, which
passes 103 tests. This correction changes no product UI and is not attributed to the original
Workspace stall without matching evidence.

The pre-fix server also crashes in a separate uninstrumented reproduction, retained in
`server-before/`. The full corrected reactor build is
`3fde096c732225605e08d1e0fb372b6fd099a1ff6103f9b060c35a3834f147b9`, with Workspace source content
`b58fec63e77c56bd6e4b5e205998ed3c7ad1db99236a7d0315123725b162c7e6`.
It passes 2,348 unit, 103 tooling and 2,626 browser cases, deployment, served-byte verification and
all four whole-stack smoke tiers. Its reactor report is
`.cedar/build-reports/frontend-runs/20261117T231730Z-6587ddf6.json`. The search tier retains its
declared coverage gaps. No application UI, assertion, timeout or retry policy was changed.

On December 1, Workspace added `window:beforeunload` enrichment cancellation before page teardown
(`683aa899`) and switched `workspace icon controls expose prompt localized help` onto Playwright's
browser clock (`ea9961f2`) after two WebKit 700 ms tooltip failures on `7dfdaeae`. Commit
`1c787f6c` moved the remaining hover-delay and focus-immediacy assertions in
`browser/tests/tooltip.spec.mjs` onto the same browser-clock helpers (90/90 passing across
Chromium, Firefox and WebKit with `--repeat-each=3`), removing the remaining sub-second wall-clock
timeouts. Following the December 9–10 performance and hardening changes across CEE (`ad78d4d5`,
`7584bd48`), CED (`6cfbd35`, `bf9ba9f`, `db0b029`, `9978ef6`) and Workspace (`d317a394`, `febee0b6`,
which also delegates `TooltipController` outside `NgZone` and isolates `ExplorerRows`/`ExplorerRow`),
`test-monitor` records from November 30 through December 10 show zero recurrences of the historical
CEE readiness/navigation stalls (48 runs; December 10 max single case 7.38–7.81 s), Workspace
double-click timeouts (49 runs; December 10 max 2.78–3.49 s vs 10.1–16.7 s on December 1–2),
Workspace tooltip failures after December 1 (46+ runs), CED read-only settings-tab timeouts
(52 runs; December 10 max 1.55–4.29 s) or CED 5-second unit timeouts (53 runs; December 10 max
0.81–0.82 s), and full frontend reactors pass through redeployment and whole-stack smoke
(for example `.cedar/build-reports/frontend-runs/20261211T004909Z-d01a6d5a.json`). The pruned
November 29 failure bundles (`20261129T114026Z-f429fb19`, `20261129T105125Z-a8e33e54` and
`20261129T140957Z-6d3519c0`) are no longer on disk.

If an intermittent browser timing stall recurs, preserve existing deadlines, assertions and the
zero-retry policy, and apply these checks before changing application code or tests:

- Before attributing a stall of about 900 seconds, read `pmset -g log`: idle maintenance sleep on
  macOS freezes every process for 900 seconds at a time while the workstation is unattended.
- Capture correlated browser responsiveness, server request/event-loop timings, host/container CPU
  and memory pressure, and a full Playwright trace (`CEDAR_TEST_TRACE=on`; Workspace Firefox already
  retains traces by default). Do not attribute stalls to competing Java builds from coincidence
  alone, and treat controlled resource-starvation experiments only as diagnostic validation rather
  than proof of an earlier failure's cause.
- For CED read-only settings-tab stalls after outline navigation, retain the click/scroll/settings
  state sequence and distinguish a stalled interaction from accessibility scans exhausting a shared
  test deadline.

##### Pixel baseline checks

The containerized screenshot suite permits **zero differing pixels**. Do not restore a percentage
budget: on a 1280×4418 page, 1% permits about 56,000 changed pixels and can hide localized defects.
When the suite switched to an absolute budget, fourteen stale baselines differed by 557–8,837
pixels, including typography, occurrence-chip sizing and UTC-offset alignment.

A matching screenshot proves agreement with the baseline, not approval of the design. Review every
changed image against the requested behavior before accepting it. If a legacy tolerance lets an
old baseline pass, Playwright may leave it untouched during an update. Remove the specific baseline
and regenerate through the container command:

```bash
rm visual/tests/render.spec.ts-snapshots/07-timezone-*.png
npm run update:visual
npm run test:visual:prebuilt
```

A shared change, such as a token value, can re-record a hundred images at once, and a small
unrelated difference among them is easy to miss by eye. After re-recording, and before committing,
run the review tool from the repository root:

```bash
node $CEDAR_HOME/cedar-development/ops/testing/review-visual-baselines.mjs --crops /tmp/baseline-crops .
```

It works the same way in CEE, CED, CETP and Workspace. The tool compares every changed PNG in the
working tree with the committed version, or with the revision that `--base` names, and sorts the
images into groups. A tone shift is a change in which neutral pixels are only drawn darker, or only
drawn lighter. Images with any other change come first, as mixed changes, each listed with the
region that holds most of its colour changes. Images whose only change is a tone shift follow. A
colour change found in more than one image is listed once at the top. A token change that darkens
an outline therefore appears as a few colour changes at the top and a long list of tone shifts
below, and an image it does not explain appears among the mixed changes.

With `--crops`, the tool writes an enlarged crop of the first three regions of each image. Each
crop shows the region three ways: as committed, as re-recorded, and faded with the changed pixels in
magenta. `--json` prints the
same findings for a script. The tool narrows the review without replacing it. Look at every mixed
change and at one image of each tone shift, and do not accept an unrelated difference merely
because regeneration produced a passing comparison.

A dependency patch can move baselines too. Angular Material 22.2.3 doubled the block margin of
every chip in a chip set and gave each chip a 48px touch target, which made each occurrence pager
8px taller and failed fourteen screenshots. CEE keeps its layout instead: `src/_cee-material-theme.scss`
switches the touch target off and `src/styles-own.scss` restores the 4px margin. Adopting
Material's spacing would be a design change, and it also breaks the narrow-header layout test, so
it needs a decision of its own. The same upgrade moved the select panel's right edge by one pixel.
Material 22.2.1 made the panel's opening animation fill `forwards`, which keeps the open panel on
its own compositing layer. That baseline was re-recorded, because only the rasterisation changed.

<a id="cee-running-the-angular-unit-tests"></a>

### Running the Angular Unit Tests

```bash
npm run test:unit:ci
```

This is the headless, single-run form included in `npm run test:ci`. The root
`npm test` runs the same specs through Vitest, and `test:watch` is the
interactive form. It enforces the focused artifact/config/wrapper thresholds named
under domain coverage above, plus the input-widget floors, per source file. A widget
with no covered code fails even when other widgets keep the pooled total high.
The coverage-policy tests exercise that refusal through the installed provider.
The unit layer is small; do not treat it as a substitute
for the domain and browser stages.

The coordination layer has a separate Angular-aware tier:

```bash
npm run test:coordinator
```

This is Angular's native Vitest builder, not the root hand-written Vitest config.
It initializes `TestBed`, compiles component templates and styles, and renders the
real wrapper → editor → renderer tree. It also tests scheduler supersession,
pending-work cancellation, and repeated wrapper teardown with an empty scoped
registry after every cycle. Coverage is deliberately limited to those coordinator
files and fails below 45% statements, 35% branches, 55% functions, or 45% lines. The
root runner excludes `*.coordinator.spec.ts`; adding a TestBed spec anywhere else is therefore
a configuration error rather than an accidentally half-working test.

<a id="cee-which-stage-sees-a-widget-defect"></a>

#### Which Stage Sees a Widget Defect

The stages divide by what they can observe, and a defect is only caught by a
stage that can see the layer it lives in. A read-write audit in September 2026
found thirteen defects in the widgets, every one of them in a layer no stage was
watching, so the division is worth stating.

The domain harness sees pure functions and model shapes, and sees them
thoroughly — `ClockTime`, `CedarTemporalValue`, `narrowByQuery`, what an
unanswered field records. What it cannot see is the widget that calls them.
`clock-time.spec.ts` proved the arithmetic of a 12-hour face while the picker
above it recorded midnight for a field nobody had entered a time into.

The root unit suite sees a widget's own decisions, constructing it directly with
stub collaborators. This is where a widget belongs, and where most of the
thirteen were caught once asked. It sees nothing of the template.

The coordinator tier sees rendered Angular markup and bindings. It can answer
whether a widget projects its feedback — a required checkbox group had a validator
deciding its fate and no `mat-error` to state the verdict, which every other
stage reports as working. A widget check that is genuinely about markup goes
here, as `checkbox-required-notice.coordinator.spec.ts` does.

The browser tier exercises the production bundle, including read-only specification
boxes, declared defaults versus supplied values, repeated-field paging, authority links,
accessible temporal names, read-only event suppression, and runtime configuration.
`harness/test/field-spec.spec.ts` and `harness/test/read-only.spec.ts` cover the pure
specification and read-only decisions; `component-render-decision.spec.ts` covers the
render choice. Use browser or coordinator checks for template behavior and the
harness for pure decisions.

The source panels have been replaced by downloads. `harness/test/download-content.spec.ts`
checks serialization; the browser suite checks menu contents, template-only read-only
exports, actual downloaded JSON/YAML bodies and filenames. Extend these contracts
when adding an export.

Three rules follow, each of them written after a defect that ignored it.

**Drive the widget the way the browser does.** Angular and Material semantics are
where these hid: `FormGroup.get` splits a name on `.`, so a `Dr.` option
registered a control that could never be looked up again; `addControl` keeps the
control already registered rather than replacing it; a form control bound to a
text input coerces an array through `String`; Material's checkbox writes its own
value during `click`, before the `input` handler overwrites it. None of that is
reachable by calling a method and asserting on a field. Send the event.

**A stub has to be a stub of what production builds.** The clearest failure in
the set was a green test: `widget-validators.spec.ts` handed `atLeastOneChecked`
a `{ Alpha: false, Beta: true }` that no widget produces, and passed for years
over a required field that could never be satisfied. Coverage does not help
here — the validator was covered.

**State an invariant once, across the family.** The widgets are copies of each
other, and a fix reaching one of them is the recurring shape: `performItemAdd`
was hardened and its two siblings kept the assertion it was hardened against;
`narrowByQuery` was written for seven authority fields and the eighth kept the
rule it replaced; seven widgets built a form group around a control they then
replaced. Five specs under `input-types/components/` are table-driven for that
reason, one invariant each: the group a widget binds holds the control it
validates (`input-control-binding.spec.ts`); emptying a field records nothing,
never an empty string (`emptying-a-field.spec.ts`); a required field emptied by
the user reports the requirement (`required-field-emptied.spec.ts`); an event a
read-only widget can still receive writes nothing (`read-only-events.spec.ts`);
and a widget shown two occurrences in turn shows only the second
(`paging-between-occurrences.spec.ts`). A new widget joins each table rather
than copying a spec. A second audit the next day found seven more defects in the
same layer. The three newer tables pin three of them — the authority clear
action wiping the requirement it had just raised, the attribute-value field
writing on a read-only blur, and the text field carrying one occurrence's ORCID
link onto the next — and the specs of the widgets they sat in pin the rest, with
two coordinator specs for the two that were claims about markup: the numeric
field's verdict reaching a `mat-error`, and the text field's link giving way to
an input.

A value that breaks a constraint shows its error as soon as the widget holds it,
whether the user typed it or a stored instance supplied it. `holdsConstraintError`,
in `edited-field-error-state-matcher.ts`, is the rule every widget's error-state
matcher shares. An empty required field waits until the user edits it or a host
reveals it, and a reveal marks the controls a widget names in `revealedControls()` as
touched. The problems no control can find are stated under the field by
`app-cedar-field-problems`, from the report: a stored choice outside the options, a
term missing its label or IRI, an authority identifier that is not an IRI, a list
longer than its maximum, and, once the user has been taken to it, a list shorter than
its minimum. A new problem code needs a widget's `mat-error` or an entry among that
component's notices; with neither, the report lists the problem and the field says
nothing. `visual/tests/stored-problems.spec.ts` loads a fixture holding a bad value of
every kind, and a new code belongs in it.

---

<a id="cee-troubleshooting"></a>

### Troubleshooting

**`ng` refuses to run, or `npm install` fails with engine errors**
Check your Node version first — CEE is on 24.22.1 throughout, and a version
outside Angular 22's range fails in ways that look like something else.

**Harness: `SyntaxError: Invalid or unexpected token` pointing at line 1 of a
CEE source file**
The transform left `@Injectable()` in place, or the file was externalized and
never transformed at all. Both are handled in `harness/vitest.config.ts` — the
`oxc` block and the `TRANSFORM` patterns respectively. CEE sets
`experimentalDecorators` in `tsconfig.base.json`, but the transform reads the
nearest `tsconfig.json`, where it is absent.

Since Vitest 4 the settings live under `oxc`, not `esbuild`: Vite 8 transforms
with oxc and ignores an `esbuild` block, announcing that it has done so and then
failing every spec that imports a decorated class. `decorator.legacy` is
`experimentalDecorators`; `useDefineForClassFields: false` needs both
`assumptions.setPublicClassFields` and
`typescript.removeClassFieldsWithoutInitializer`.

**Harness: `No handler function exported from …/vitest/dist/worker.js`**
The root and the harness are on different Vitest versions. `harness/vitest.config.ts`
sets `root` to the repository, so the harness resolves the root's worker. Upgrade
both together.

The root `vitest.config.mts` intentionally has no `server.deps.inline` compatibility
list. That block existed for RxJS 6's package shape and named dependencies removed from
CEE years ago; RxJS 7 and the current Angular packages resolve without it. Do not restore
the block unless a current package demonstrates a concrete resolver failure.

**Harness: a suite reports "no tests" but exits green**
`deps.inline` is matching too broadly and has inlined `vitest` itself, giving
the spec files a second copy of `describe`/`it` that the runner never sees. Keep
the `TRANSFORM` patterns narrow. This failure mode looks exactly like success —
check the test count, not the exit code.

**Harness: `Failed to load url lodash-es`**
Resolution from `../src` walks up to a repo root with no `node_modules`. The
`ceeStubs` plugin in `vitest.config.ts` maps bare deps to the harness's copy;
add any new one there.

**A model library change reaches the harness but not the built app**
The harness consumes `dist/` through Node's CommonJS entry; the Angular build takes
the modular `esm/index-namespace.js` entry. Both come out of `npm run build` in the library.
The separate copyable `index.esm.js` still needs webpack's named library exports.
The packed-consumer gate checks each format, browser mappings and shared policy identities;
the browser and visual gates prove the application using the modular output runs correctly.

**Model library changes aren't visible to the harness**
Running a harness directly from an existing checkout uses that checkout's installed package.
For development against current model sources, use the reactor:

```bash
cedarcli test frontends
```

It builds the model and supplies the exact package to CEE's root, harness and visual checks in
isolated copies. Use `cedarcli build frontends` to deploy and smoke the same source composition.
No publication, version bump, pin update or symlink is required. Registry publication belongs to
the [package release procedure](NPMJS-RELEASE-RUNBOOK.md).

**A test asserts something that looks wrong**
Check whether it sits in a "known defects (characterized, not endorsed)" block.
Those assert what CEE *does*, deliberately. [FRONTEND-ROADMAP.md](./FRONTEND-ROADMAP.md#cee) carries what is open.

---

<a id="cee-building-the-model-library"></a>

### Building the Model Library

The development [reactor](#the-reactor) builds the model from local sources and supplies its exact
package to consumers. For focused library work, run its complete gate from
`cedar-model-typescript-library` using the Node version pinned by `.nvmrc` and CI.
The corpus and reference templates are vendored under `cedar-test-artifacts/`; Java-default
verification also reads the Java source checkout selected by the gate/CI configuration.

```bash
npm ci
npm run test:ci
```

The gate prepares fixtures, then runs coverage, lint, types, JSON/YAML parity, Java-default
verification and the real package-consumer check. Browser-policy checks run against the package
output. The executable stage graph is `scripts/test-gate.mjs`; use the individual package scripts
for focused diagnosis. Browser checks require the Playwright engines and system dependencies that
the repository configuration selects.

`test:package` builds the real tarball, installs it into a throwaway project outside the repository,
and imports it through CommonJS, through ESM, and against the shipped declarations. Unit tests
import from `src/` and cannot catch a missing export map entry, a declaration that does not resolve,
or a dependency that was only ever a devDependency.

`npm run build` synchronizes the version into `package-dist.json` before webpack runs. That file
also supplies the published name: scoped for a development package on Nexus, unscoped for a release
on npmjs. The repository itself is always `cedar-model-typescript-library`; see the channel table
below.

`.github/workflows/test.yml` verifies pushes and pull requests to `develop` and `main`.
Its separate browser job restores the gated distributable and checks regex conformance and
bounded browser execution in the pinned Playwright container. Both jobs must pass before a
`develop` push can publish a scoped development package to Nexus; public-name release-preparation
commits do not publish through that job. Local `npm run test:ci` publishes nothing.

An immutable build train runs its captured-source gates, stamps a train-owned version and
publishes the scoped package before building CEE. See [build trains](BUILD-RUNBOOK.md) and
[public package releases](NPMJS-RELEASE-RUNBOOK.md) for those separate workflows.

#### Immutable core ownership

Model constructors, factories, builders and readers publish immutable graphs. Nested constraints,
deployments, annotations, arrays and collection contents are protected at runtime, including when
JavaScript callers or TypeScript casts bypass `readonly`. Mutable inputs are copied rather than
frozen in place. Finished immutable children retain their identity when shared by another model.

Use `artifact.withChanges(changes)`, `ModelCopies.withChanges(value, changes)` and
`container.withChild(child, deployment)` for replacement models. Builders remain mutable and reusable;
each `build()` publishes a snapshot. An editor that needs imperative updates owns a
`ModelDrafts.copyOf(model)` and publishes it with `ModelDrafts.finish(draft)`. Scratch containers can
be created inside the synchronous `ModelDrafts.create(() => ...)` scope. Legacy mutation methods
operate on drafts and throw on completed models; callers must migrate before adopting this API.
`InstanceInflater.inflate` and `inflated` both return a completed copy: always use their return value.

CEE keeps instance editing in an owned draft, while parsed template models stay immutable. CED keeps
its editable designer state separate from cached model snapshots. Reader ordering and validation
evidence survive copies, and JSON exports remain independent documents. The library's
`test/ModelImmutability.spec.ts` covers ownership, builder reuse, collection protection, structural
sharing and pure instance completion. Consumer regressions also cover CED export ownership, CEE
notice refresh after correction, and CETP marking and source-metadata cache invalidation.

<a id="cee-the-two-channels-and-the-name-that-selects-them"></a>

#### The Two Channels, and the Name That Selects Them

The library publishes to two places, and **the package name is what decides
which**. npm routes by scope, so this is not a flag or a registry setting on the
command line:

| Channel | Name in `package-dist.json` | Goes to |
|---|---|---|
| Release | `cedar-model-typescript-library` | public npmjs, where `latest` is currently 0.8.0 |
| Dev snapshot | `@org.metadatacenter/cedar-model-typescript-library` | Stanford Nexus, `@org.metadatacenter:registry` in `~/.npmrc` |

**A dev release to Nexus is scoped; a release to npmjs is not.** The name is held
by hand in `package-dist.json`, which `npm run build` copies to
`dist/package.json` — the manifest that publishes. Nothing derives the channel
from the version, so cutting a release leaves the manifest unscoped and the next
dev publish will aim at npmjs unless the name is put back. That has happened:
"Prepare release 1.0.0" dropped the scope, and the dev publish after it was
caught only by reading the dry run.

So read the **last line** of `npm publish --dry-run --tag dev` every time. It
names the registry, and it is the only check between a snapshot and public npmjs:

```
npm notice Publishing to https://nexus.bmir.stanford.edu/repository/npm-cedar/ with tag dev
```

`npm run test:package` takes the expected name from `package-dist.json` for the
same reason, so it exercises whichever tarball the build is set to ship.

<a id="cee-publishing-a-model-library-dev-build"></a>

#### Publishing a Model Library Dev Build

For local development, run `cedarcli build frontends` or `cedarcli test frontends`: the model's
current source, including uncommitted edits, automatically flows into CEE and every other
consumer. No publication or pin update is required. A narrow `cedarcli build this` also brings
in its local component producers. The procedure below is only for explicitly publishing a
registry package. For an immutable cross-machine build train, `cedarcli publish train` publishes
and records the captured model source and wires that exact artifact into CEE.

Version is `<next>-dev.<YYYYMMDD>.<sha>`, naming the commit whose content is
published and *that commit's* date — so the bump commit carries a version naming
its parent, as CEE's own dev versions do. Three files hold it by hand:
`package.json`, `package-lock.json` (two spots) and `package-dist.json`.
`package-dist.json` is also synchronised from `package.json` by
`scripts/sync-package-version.js`, which `npm run build` runs first, so editing it is
belt and braces rather than required.

From the library repository, on the Node its `.nvmrc` names:

```bash
npm run lint && npm run typecheck && npm run test:coverage
npm run test:package   # builds dist/ and installs the real tarball as a consumer
cd dist && npm publish --tag dev
```

Check the name before the version: a dev publish needs the scoped one, per the
channel table above.

`npm publish` is run **from `dist/`**, not the repository root: `npm run build`
writes `package-dist.json` to `dist/package.json`, and that is the manifest
carrying the published name — the scoped one for a dev snapshot. The root
manifest is always named `cedar-model-typescript-library` and is not what
publishes, so its name says nothing about where a build is going.

Neither manifest declares a registry. The target comes from the **scope**:
`@org.metadatacenter:registry` in `~/.npmrc` points at Nexus, so npm routes the
scoped name there. Confirm it before publishing, and check the dry run names the
registry you expect:

```bash
npm config get @org.metadatacenter:registry
cd dist && npm publish --dry-run --tag dev
```

`--tag dev` matters. Without it npm would move `latest`, and the dev tag is what
identifies the current dev build; consumers pin exact versions regardless, so a
tag move reaches nobody by itself. What is on Nexus can be read without
authentication, which is the quickest way to confirm a publish landed —
`npm view` against this registry returns nothing useful, so query it directly:

```bash
curl -s "https://nexus.bmir.stanford.edu/repository/npm-cedar/@org.metadatacenter%2Fcedar-model-typescript-library" \
  | python3 -c "import json,sys; d=json.load(sys.stdin); print(sorted(d['versions'])); print(d['dist-tags'])"
```

A published version cannot be replaced, so the dry run is the check that matters.
Then bump the dependency in **both** CEE manifests that declare it — `package.json`
and `visual/package.json` — and run the full gate. A skew between them means the
domain tests and the bundle disagree about what the model is. The harness declares
none of its own: it imports `cedar-model-typescript-library` and resolves it from
the root install, so the root manifest is what it reads.

Both spell the dependency as an alias, `cedar-model-typescript-library:
npm:@org.metadatacenter/cedar-model-typescript-library@<version>`, which is how the
imports keep the unscoped name while the install comes from Nexus. A bare
`"cedar-model-typescript-library": "<version>"` resolves against public npmjs
instead, where the dev versions do not exist.

<a id="cee-release"></a>

<a id="cee-prerequisites--registry-auth"></a>
<a id="cee-1--bump-the-version"></a>
<a id="cee-2--test-and-stage-the-package"></a>
<a id="cee-3--publish"></a>
<a id="cee-4--commit-tag-the-release-and-draft-its-notes"></a>
<a id="cee-5--advance-development"></a>
<a id="cee-6--propagate"></a>
<a id="cee-gotchas"></a>

### Release

The [npmjs release runbook](NPMJS-RELEASE-RUNBOOK.md) owns stable model-library, CEE, CED and CETP
releases, which `cedarcli release npm` carries out. It prepares and gates each package on `develop`,
merges it through green CI, publishes the gated tarball from `main`, tags the merge commit, and
returns `develop` to development. Never publish by hand.

| Task | Authoritative procedure |
| --- | --- |
| Credentials and toolchain | [Prerequisites](NPMJS-RELEASE-RUNBOOK.md#prerequisites) |
| Versions, model pin and release notes | [Choosing the inputs](NPMJS-RELEASE-RUNBOOK.md#choosing-the-inputs) |
| What a release does, stage by stage | [The route](NPMJS-RELEASE-RUNBOOK.md#the-route) |
| A release that waits or fails | [Where the route stops](NPMJS-RELEASE-RUNBOOK.md#where-the-route-stops) |
| Update consumer pins and train baselines | [Propagate CEE](NPMJS-RELEASE-RUNBOOK.md#propagate-a-stable-cee-release) |
| Adopt public CEE, CED and CETP in a CEDAR release | [Train-backed release](NPMJS-RELEASE-RUNBOOK.md#use-the-public-packages-in-a-train-backed-cedar-release) |
| Write the announcement | [Release notes](NPMJS-RELEASE-RUNBOOK.md#release-notes) |
| Publish a registry development package | [Registry dev packages](#cee-releasing-a-dev-snapshot-locally) |



Publishing alone changes no running frontend. Rebuild each served host, verify bundle hashes,
and invalidate its caches using [production deployment](PROD-DEPLOY-RUNBOOK.md#6--verify-and-rebuild-every-cee-host-to-the-intended-version).
For local bundle staging, see [Getting a Local Build into the Frontends](#cee-getting-a-local-build-into-the-frontends).

<a id="ced"></a>

## Embeddable Designer (CED)

CED is a UI component. The embedding host owns artifact persistence, authentication,
permissions, server validation requests, publishing, version allocation and provenance.
CED edits supplied documents, reports changes and local validation, and renders the
editing state supplied by its host. Reusable-field and preference storage also belongs
to the host. Keep future integrations within that boundary.

Running, building, testing and packaging `cedar-embeddable-designer` (CED), the
Web Component for authoring CEDAR templates and elements.

CED is the authoring half of a pair. The [CEDAR Embeddable Editor](FRONTEND-RUNBOOK.md#cee)
renders a template as a form and produces instances; CED produces the templates
CEE renders. It is a different component from the AngularJS Template Designer
that serves `/templates/edit/...` in production, which it is meant to replace.
What CED still needs before it can stand in for that designer is in
[FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#ced).

<a id="ced-where-the-design-values-come-from"></a>

### Where the Design Values Come From

The designer imports `@org.metadatacenter/cedar-design-tokens/custom-properties.css` in
`src/styles.css`. Tailwind's `@theme` reads those custom properties, so this consumer uses the
compiled stylesheet rather than the Sass partial. Keep shared scales and colors in the token
package; its [README](../../cedar-design-tokens/README.md) defines the vocabulary.

<a id="ced-requirements"></a>

### Requirements

Node 24.22.1, which `.nvmrc` pins and CI runs — the same version CEE and
`cedar-embeddable-term-picker` use. Nothing here needs Java or a running CEDAR stack, except
controlled-term search, which needs a terminology server.

```shell
nvm use
npm install
```

`npm install` reaches the CEDAR Nexus for one dependency,
`@org.metadatacenter/cedar-model-typescript-library`. Nexus being down is
therefore a broken install and a red CI run, with everything after the install
step unaffected.

<a id="ced-running"></a>

### Running

```shell
npm start
```

For the full debugging fixture, open `http://localhost:4200/?example=all-fields`
(or the port selected with `npm start -- --port <port>`). The development host
loads `public/examples/all-fields-nested.json`, a snapshot of the local template
`https://repo.metadatacenter.orgx/templates/5e68d921-fd5d-4d05-9a6d-a81714cbd2c5`.
It includes every palette type, numeric and temporal variants, and NIH Grant ID
and DOI in the single and repeated nested collections. The host does not save
edits back to that server template. Its status bar links to the fixture.

Serves a development host on port 4200. That page is a host page: it embeds
`<cedar-embeddable-designer>` and configures it, rather than rendering the editor
directly, so `ng serve` exercises the same contract an embedder uses. A
regression in the element shows up during development rather than in someone
else's page.

For the standalone bundle demo, run `npm run demo:prepare`, then serve
`dist-bundle/` with a static HTTP server. This stages the versioned
`demo/index.html` and the current CETP and CEE bundles together; rerun it after
rebuilding either sibling.

<a id="ced-building"></a>

### Building

There are two builds, because there are two things to produce.

| Command | What it produces |
|---|---|
| `npm run build` | the element: `main.js` and `polyfills.js`, no `index.html`, no global stylesheet |
| `npm run build:app` | the standalone host page `npm start` serves |
| `npm run dist` | the distribution: one script, its declaration, and a staged npm package |

`npm run build` compiles `src/main.ts`, which registers the custom element and
bootstraps nothing. The element carries its own styles into its shadow root,
which is why they are listed on the element component rather than in
`angular.json` — a stylesheet in the document head does not cross into a shadow
root.

`npm run dist` flattens Angular's module output into one classic script with
esbuild, holds it to a size ceiling, and stages the package from those exact
bytes. Concatenating the module output instead would produce a file that loads
and then fails inside Angular, because two modules that never shared a scope
would suddenly be sharing one.

<a id="ced-internal-boundaries"></a>

### Internal Boundaries

`EditorSession` owns the authoring document, active container and `EditorAccess`
policy. Access distinguishes definition edits from parent-owned placement edits;
host read-only and root publication block both. Commands and controls share that
policy. Tabs, expansion, outline selection and read-only preview remain available.
Permission changes close editing dialogs and cancel outstanding edits without
reviving them when access returns; existing unsaved input is retained. The host
reserves `inert` for loading, failed loads and saving. See the designer README's
read-only access table and its access, command and browser matrices.

Every document
update passes synchronously through `ValidationCoordinator`, which owns pending
settings edits, syntax errors, asynchronous checks, error visibility and the public
validation report. It validates edits against their own node, retries related drafts
together, and drops drafts whose node or setting no longer exists. Controls retain
input buffers and read shared verdicts instead of caching model errors. Rejected
default buffers and malformed settings groups survive control recreation in the
coordinator. Native number controls hide malformed text from JavaScript, so the
coordinator retains the invalid control's identity and the rest of its settings group;
an unrelated edit or remount cannot silently accept the resulting empty value.
Asynchronous checks and recovery actions belong to the current node, editing intent
and editability revision. A newer rejected edit also invalidates an old recovery.
Cancellation aborts the lookup, and terminology requests have a 30-second deadline.
Pending-only edits count as dirty; read-only sessions cannot save.
Saveable documents must also pass structural validation of the actual JSON emitted by the adapter,
including standalone field roots. The shared TypeScript library compiles those rules from the six
canonical Java meta-schemas; its vendored schema hashes identify the rules in use. Occurrence limits
must fit Java's nonnegative 32-bit integer range. The settings probes retain their existing precise
feedback, and structural findings use the same summary and nested setting paths.

`npm run test:conformance`, included in CED's mandatory gate and CI, drives real coordinator edits,
all field types, standalone roots, nested and repeated elements, and deterministic edit histories.
It also sends every parameter case the two field matrices set, one parameter at a time, from
`src/app/core/model/field-parameter-cases.testing.ts`: in a template, in an element two levels down,
and as a standalone field where no parent records the parameter. Every saveable output must pass the real Java validator, Java artifact reader and TypeScript strict
reader/value checks. Negative controls prove invalid inputs are refused. Java 17 and Maven are
required, and the gate fails if Java's loaded schema hashes differ from the browser library's.
CED and the host declare `cedarJavaConformance` in their manifests. Their reactor result keys include
the Java runtime and every resolved oracle JAR, so a Java-only or transitive dependency change reruns
their checks even if no frontend source or meta-schema changed. Missing dependency evidence permits
no cached success.

CED refuses one shape that Java accepts, by decision. A choice field can store a default in
`_valueConstraints.defaultValue` that names one option while a different option is marked
`selectedByDefault`, so the artifact states two defaults. The Java validator accepts it, and
`template-038.json` in CED's vendored corpus holds one. CED keeps the stored default, reports the
conflict on the field and refuses Save until the author chooses one default or clears it.
`src/app/core/services/choice-default.spec.ts` and the corpus spec pin the refusal. Do not relax it
to match Java, and record here any other refusal of an artifact Java accepts.

`TemplateService` coordinates commands and UI navigation;
`core/model/document-validation.ts` validates a document snapshot and pending
settings drafts without Angular state. Reconciliation compares structured validation
rules, independent of translated wording. `TerminologyEditCommands` owns membership,
recovery and atomic default/constraint changes; views display their outcomes.
Field settings are probed independently so
one imported defect cannot hide another; container annotations use the same rules
as field annotations. The JSON authoring reader retains numeric and temporal
defaults that the model's strict reader would otherwise reject before editing.
The default/constraint matrices cover template and element roots, single and
repeated children, depths 0/1/3/6, relocation, repair order and serialization.
Ownership/lifecycle matrices cover host mutation, editability changes, late success,
denial and failure after cancellation or replacement, and control recreation.
Public artifact snapshots are isolated from the live document and other event channels.
Cards, the outline, the library sidebar and
the save gate use the same report. An unserializable document clears the preview
until repaired.
`core/model/cedar-template.ts` is the public facade of the model adapter. Its
implementation under `core/model/cedar-model/` separates capabilities, metadata,
terminology, reading and field/container writing. Import checks enforce the boundary
and reject cycles, including cycles through local dependencies. Presentation
colors come from CSS tokens, never from the document service.

The shared package README describes design ownership and host styling. CED's
native compact controls retain the API in CEE's `STYLING.md`.

### Reused Artifact Versions

CED's Version tab reports each field or element as local, linked to a published
artifact, copied from an origin, or contained in a linked element. Publication status,
version, derivation and previous-version metadata are on that tab; the template and
element headers display versions read-only. Importing a draft creates an editable copy
with a new identity. Upgrades and replacements select published releases only; a newer
draft is never a replacement target. Parent placement survives replacement.

The host supplies optional `childSource.versions`, `compatibility`, `save` and `open`
methods; their contract and example are in the designer's README, **Versions of Reused
Children**. Each compatibility assessment belongs to the complete document snapshot.
Editing a child, sibling or placement retires it, and an active Version tab checks again.
A refresh reloads the candidate, and replacement uses the exact assessed content. A
breaking assessment needs an explicit nonnegative integer instance count; missing,
malformed or contradictory answers cannot authorize replacement. An explicit zero
permits a breaking replacement; a positive count requires a new template version.
Hosts without a compatibility method can offer manual replacements without a verdict,
but those replacements never enter Upgrade all compatible. Server writes must enforce
the instance policy independently of these component checks.

`browser/tests/version-upgrade-journeys.spec.ts` crosses field/element and linked/copy
states with assessment outcomes, verifies parent and sibling preservation through
replacement and reopen, and exercises draft exclusion, edited copies and late replies.
The split Designer host supplies authenticated history, compatibility, reusable saves and
opening originals. Compatibility receives the complete before/after parent and applies the
same preservation rules as Save. Identical validation shapes prove compatibility conservatively;
otherwise the result is unknown, and only an explicit zero stored-instance count permits manual
replacement. Unknown changes with existing records are withheld, never labelled compatible or
reported as an invented invalidated count. Unknown replacements never enter Upgrade all compatible.

Reusable saves journal a stable identity before creation and track publication separately in
the tab's account/deployment-scoped session storage. Retry reads that identity and resumes the
same operation. A confirmed child survives a discarded parent edit; the parent still needs its
own Save. Draft results are editable derived copies, and published results are links. No recovery
control is added to ordinary screens. A failed operation uses the Version tab's existing error
and action. Original versions open in another Designer tab.

`npm run smoke:journey -- pull-versions reusable-publication` in `ops/e2e` exercises published
selection, copied/linked fields and elements, nested/repeated placement, creation/publication,
lost creation/publication replies and parent save/reopen against real REST.
`npm run smoke:journey -- version-source-access version-source-deletion reusable-changed-draft`
adds sources the author cannot read, sources deleted during assessment and parents changed while
a reusable save is uncertain. Each journey first opens an untouched fixture of its own, which must
show no failure and no exceptional control and write nothing. `npm run smoke:rest -- pull-versions`
directly exercises the final write guard, skipped assessments, records arriving after assessment,
unchanged revisions on refusal and published immutability. The artifact server's embedded race
tests also pause actual instance creation across a replacement. Broader compatibility proofs,
legacy provenance and remaining lifecycle work are in the
[pull version-management work](FRONTEND-ROADMAP.md#pull-version-management).

<a id="ced-testing"></a>

### Testing

| Command | What it covers |
|---|---|
| `npm test` | unit tests, through the Angular CLI's Vitest builder |
| `npm run test:boundaries` | properties of the source no type can express: its import rules, and `autocomplete="off"` on every text box |
| `npm run test:packaging` | the publish-channel rule, under `node --test` |
| `npm run format:check` | Prettier's formatting of every file `.prettierignore` leaves in |
| `npm run test:conformance` | authored artifacts and negative controls against the real Java validator/reader and TypeScript validators/readers; requires Java 17 and Maven |
| `npm run test:browser` | builds the distribution, then drives it in a real browser |
| `npm run test:browser:prebuilt` | the browser suite, refusing a bundle that is not the code |
| `npm run test:browser:flake-hunt` | that suite twenty times over, or `RUNS=n` |
| `npm run test:visual` | the screenshot baselines, in the container they are taken in |
| `npm run check:readme` | the README's examples, against the package that ships |
| `npm run test:ci` | bounded unit/static/conformance checks, distribution, container pixels and then functional browsers; includes `test:visual` |
| `npm run audit:prod` | advisories against what an embedder downloads |

The browser suite is the one that matters most, and it is the only one that can
see the failures this component has actually had: an element that never
registered on a page without `<app-root>`, a lookup that searched the document
instead of the shadow tree, menus that closed on their own opening click, a view
that silently stopped updating under OnPush, an image the package does not carry.

It drives the built single-file bundle in a host page whose own CSS is chosen to
be as intrusive as possible, and it is hermetic: no test reaches a terminology
server, and the one covering `<cedar-embeddable-term-picker>` registers a stub element in
the page.

`accessibility.spec.ts` runs axe-core over each state the suite can reach: fresh,
nested, published, read-only, narrow, showing host findings, both settings dialogs,
and every field type's settings tabs. Any violation of axe's rules for WCAG 2.2
levels A and AA fails it, and the same rules gate Workspace, the term picker and CEE.
axe-core's rule for WCAG 2.1's Label in Name is experimental, and a tag selection leaves it
out, so each of the four gates runs it by name. CED and CEE enable it beside the tags in a
single scan and assert that it ran. Workspace and the term picker run it in a second scan. CEE
checks every rule at desktop width and, at 480 px, only contrast, target size and scrollable
regions, the rules that read the layout. Audited at both widths on 2026-10-20, 239 states
agreed on every other rule.
Axe cannot judge focus order, focus return or announcements, so three specs cover
them:

- `keyboard-order.spec.ts` pins the Tab order of each surface, naming every stop by
  role and accessible name.
- `focus-return.spec.ts` checks where focus lands after each action. A deleted
  card gives focus to its next sibling, else its previous one, else its container's
  Add field. A closed dialog or menu returns focus to the control that opened it.
- `announcements.spec.ts` reads the designer's one polite live region after each
  announced event: an applied constraint set, a cleared default, a chosen default
  term, a new or cleared set of host findings, and a move in the Overview. The
  validation summary speaks through the same region, but only for an issue that no
  visible alert or host announcement has already said, and
  `error-announcements.spec.ts` asserts that each error is said once.

None of the three can say what a screen reader actually speaks, so a release that
changes these surfaces also gets the [screen-reader protocol](#ced-screen-reader-protocol).
`semantics.spec.ts` asserts the roles, names and states axe accepts without
checking, such as the Preferences radio group and its pressed presets, and
`layout-resilience.spec.ts` runs the layout check every component shares.

Axe leaves some contrast and target-size checks undecided. The spec's `SETTLED`
list names each one, with the value measured, and measures it again on every scan,
so an undecided result the list does not name fails the gate. The native dropdowns
draw their chevron as a background gradient, which hides their text's contrast from
axe. The text is 87% black on white, about 16:1. The template and element settings
toggles are 36 by 14px, under WCAG 2.2's 24px minimum, but the header beside each
opens the same settings and is the larger equivalent target criterion 2.5.8 allows.
A field card's toggle is the same size, and its field header is at least 24px tall
for the same reason. `SETTLED` measures that header on every scan.

`test:browser:prebuilt` serves `dist-bundle/`, so a source change that has not
been through `npm run dist` is not the thing under test. That used to be a
sentence here and nothing more; `check:fresh` now refuses the run, comparing the
bundle against the build beside it by timestamp, by the files it was made from,
and by hash. A checkout that never built is not what it refuses — testing a
distribution someone handed you is legitimate — only a bundle a build contradicts.

The two source properties are the ones a compiler cannot state: `ced-public-api.ts`
must stay import-free, or the declaration the package ships names paths that are
not in it, and the CEDAR model library must be reached through
the `core/model/cedar-model/` adapter module, exposed through
`core/model/cedar-template.ts`, which keeps its vocabulary out of the components.
The adapter's local dependency graph must also remain acyclic.

`check:readme` compiles the README's TypeScript examples against the staged
declaration, and checks that every `npm run` a reader is told to type is a script
this project has. The second half exists because documentation here has named a
command that did not exist.

<a id="ced-what-the-machine-decides"></a>

#### What the Machine Decides

Two kinds of check measure the rendered page rather than the model, and both
depend on the machine that rendered it. `browser/run-in-container.sh` runs them
inside the Playwright image matching the version this repository resolves —
`visual` for the baselines, `behaviour` for everything else — and CI runs the same
image on an arm64 Linux runner so that neither side emulates the other.

The screenshot baselines are the obvious case: a baseline records a machine's
glyph rasterisation as much as the application's rendering, and CEE measured 7 of
its 106 differing by antialiasing alone across the laptop-to-CI boundary. Because
the container removes that boundary, the budget for a difference here is zero
pixels rather than a tolerance wide enough to hide a real change.

The layout invariants are the case that is easy to miss. They measure real boxes,
and a box's width depends on the fonts available — so a row with no slack fits on
a developer's Mac and overflows on the runner. An option row's delete button sat
31 pixels outside its card on CI and nowhere else, and the suite was red for three
commits before anyone ran it where CI runs it.

<a id="ced-screen-reader-protocol"></a>

#### Screen-Reader Protocol

The browser suite shows that focus lands where it should and that the live region
holds the right text. It cannot show that a screen reader speaks either, or in what
order. This protocol checks that by hand, with VoiceOver and Safari on macOS and with
NVDA and Firefox on Windows.

Build the distribution and serve the fixture pages:

```sh
cd "$CEDAR_HOME/cedar-embeddable-designer"
npm run dist
node browser/serve.mjs
```

Open `http://localhost:4598/host.html?picker=stub`. The stub term picker applies a
fixed term, so the constraint steps need no terminology server. Start the screen
reader (Command-F5 for VoiceOver, Control-Alt-N for NVDA) and work through each
step from the keyboard alone. Each step says what should be heard.

1. Tab into the designer. The toolbar, the Overview, the template header and each
   field card follow in that order, and each card is read as a group named after
   its field.
2. On a card, press the down arrow. Focus moves to the next card, which is read by
   name.
3. Open a field's settings, move between its tabs with the arrow keys, and Tab
   through a panel. Each control is read with its label.
4. Delete a field with its Delete button. The next card is read, or the previous
   one when the field was last.
5. Press Add field, Tab into the palette and press Escape. The palette closes and
   Add field is read again. Open it again and choose Text. The new field's name box
   is read.
6. Press Import fields and elements. The picker's search box is read. Press Escape,
   and Import is read again.
7. Add a Controlled Terms field, open its constraint dialog with Edit and pick the
   term. After the Edit button, "Disease now has 1 constraint." is heard, with the
   field's own name in place of Disease.
8. Open the constraint dialog again and press Escape. It closes and Edit is read.
9. Open Edit default term and pick the term. After the Edit default term button,
   "Default set to cancer." is heard, then "Validation issues (1)", because the
   stub picker's term cannot be verified.
10. In the browser console, set
    `document.querySelector('cedar-embeddable-designer').validationFindings` to
    `[{ location: '/schema:description', message: 'Explain this study', severity: 'error' }]`.
    "The host reported 1 error." is heard and focus does not move. Set it to `[]`,
    and "The host's reported issues are cleared." is heard.
11. In the Overview, focus a Reorder button and press the down arrow. "Title moved
    to position 2 of 3." is heard.
12. Open Preferences from the user menu. The dialog is read by its title, Tab stays
    inside it, and Escape returns focus to User Menu, which is read.
13. Open the user menu and press Escape. The menu closes and User Menu is read.
14. Set `document.querySelector('cedar-embeddable-designer').language = 'hu'` and
    repeat step 11. The message is read in Hungarian.

Record the screen reader's and the browser's versions, the date and every step that
fails. A failure becomes an item on the [frontend roadmap](FRONTEND-ROADMAP.md).

<a id="ced-packaging-and-release"></a>

### Packaging and Release

Which registry a package belongs to is derived from its version rather than
passed at publish time. A version carrying `-dev.` is a snapshot and names the
CEDAR Nexus under `@org.metadatacenter`; anything else is a release for public
npmjs, unscoped. A snapshot therefore cannot reach npmjs by forgetting a flag,
and the rule has tests of its own because publishing to npmjs is not an action
anyone can take back.

The first Nexus snapshot was
`@org.metadatacenter/cedar-embeddable-designer@0.1.0-dev.20260916.2593d382`. CED's
CI publishes nothing. `cedarcli publish components --apply` builds and publishes a
development package from each pushed `develop` head, and each build train publishes
the one it tests. A release reaches npmjs through `cedarcli release npm`, which
gates the package, publishes it from `main` and tags it, as the
[npmjs release runbook](NPMJS-RELEASE-RUNBOOK.md) describes. CETP is published the
same way. Publish neither channel by hand.

The published declaration is emitted from `src/app/ced-public-api.ts` alone,
which is written without imports so its declarations stand alone. Adding an
import to that file breaks the declaration build rather than shipping a `.d.ts`
that names paths only the repository has.

<a id="ced-embedding-it"></a>

### Embedding It

A host loads one script and then has the element. This example uses two of its
properties and one of its events, and CED's README documents the complete contract.

```html
<cedar-embeddable-designer id="designer"></cedar-embeddable-designer>
<script src="cedar-embeddable-designer.js"></script>
<script>
  const designer = document.getElementById('designer');
  designer.config = { terminologyBaseUrl: 'http://localhost:9004/' };
  designer.addEventListener('templateChange', (event) => console.log(event.detail));
</script>
```

`templateChange` carries the template as CEDAR JSON-LD — the same document the
artifact server accepts, written by the CEDAR model library rather than by CED.
`currentTemplate` offers the same value as a property, for a host that would
rather read than listen. Assigning `template` opens one, as JSON or YAML.

There is no default terminology endpoint. Unset, controlled-term search is off
and the panel says which key is missing, because an embedder should reach a CEDAR
service because it asked to rather than because a component it loaded had an
address compiled into it.

`language` selects the interface language, `en` (the default) or `hu`, as a property
or an attribute, and can change at any time; any other value falls back to `en`.
Each designer element keeps its own language, and both translation maps are compiled
into the bundle. CED passes the language on to the term picker and to the CEE and CEF
elements it embeds. The Template Designer host sets it from the browser's preferred
language. `npm test` runs a guard that fails on a user-visible string written outside
the maps; deliberate exceptions go in `src/app/i18n/i18n-allowlist.json` with a reason.

`preferences` reads and replaces an author's preferences together with the preset
definitions, and `preferencesChange` carries the complete state after each change the
author makes. CED keeps preferences in memory for one element. It sends no event at
startup or for a host's own assignment, so a host can store each value it receives and
assign the latest to the next element. An assignment may come at any time. An omitted key
takes its default, `null` restores every default, and a value CED cannot use is named in a
console warning and ignored. Preferences change the controls CED offers and never the
document. The field designer has no preferences. The Template Designer host stores them, as
[CED in the Split Designer Host](#ced-in-the-split-designer-host) describes.
`src/app/core/services/preference-exchange.ts` converts between the
designer's state and the stored value, and `browser/tests/preferences.spec.ts` runs the
exchange through a host page in all three engines.

### CED in the Split Designer Host

Workspace's template and element links open `cedar-template-designer` on the
Designer hostname. That repository is a thin authenticated CED host; the combined
`cedar-template-editor` retains its separate authoring implementation.

For development and E2E, run `cedarcli build frontends` to build and activate the latest
development pins of CED, CEE/CEF, CETP and their dependencies under
[the reactor contract](#the-reactor). A standalone `npm ci` uses the host's registry lock;
that installation alone does not satisfy the development freshness requirement. With a verified
reactor selection active, `cedarcli native restart frontend designer` reinstalls that selection
and prepares the served bundles. Server payloads use their separately captured package locks.

The host verifies each installed bundle against its published SHA-256, and
`app/components/manifest.json` records each package's name, version and digest.
`npm run prepare:components` refreshes the served copies; `npm pack` includes
them through its prepack hook. Explicit local bundle-path overrides remain
available for development, but server payloads reject them. See the host README
for the override names. [`cedarcli check components`](#component-staleness) measures
what is served against what is pinned. The frontend train updates Designer's CEE pin alongside
its other CEE consumers; CED and CETP remain explicit immutable package pins.

`npm start` runs `scripts/designer.mjs`, which writes `app/config`, stages the bundles, and in
develop mode serves `app/`, answering a route with `index.html` and a missing asset with 404. In
server mode it stops after staging, and the native payload build and the Docker image run it that
way. The host has no Gulp build.

The host owns SSO, repository child search, permission checks, dirty navigation,
ETag saves and the instance-aware template version confirmation. Its central
`DesignerCoordinator` combines readiness, permissions, CED validation, the submitted
snapshot and server findings in one save report. Create checks the destination folder's
capabilities; edit checks the loaded artifact and its report. Invalid or unnamed nested
drafts block Save even before CED discloses their errors. Failed startup and loads offer
Reload; script loading and asynchronous element registration both have bounded waits.
Malformed repository child lists and update assessments cannot authorize an operation.

The host keeps the author's CED preferences in the browser's `localStorage`, under
`cedar.designer.preferences:` followed by the deployment's resource API and the account. They
therefore apply to every template and element that account opens in that browser. The host
stores each value `preferencesChange` carries, and assigns the stored value to `preferences`
before it connects the designer, so the first render uses it. Storage that is unavailable,
full or holding something else costs the preferences alone: the author works in CED's
defaults, and the page says nothing. The exchange needs a CED later than 0.1.3. An earlier
designer ignores the assignment and announces nothing. `browser/tests/preferences.spec.mjs`
covers the host's half with the stand-in designer. Its last case runs the whole exchange with
the installed designer, and is left out, with that reason, while the installed designer
predates the interface.

For an existing artifact, the coordinator retains both the loaded document and the
component's initial JSON projection. Saving applies changes relative to that projection
to the loaded document, so normalization by the component does not rewrite untouched older
schema branches. When a child key changes, a unique definition identity carries its stored
branch to the new key; property IRIs distinguish reused definitions that share an identity.
Key swaps follow the same correspondence, while a newly added copy does not inherit hidden
content from another placement. Changing a field between single and repeated cardinality moves
its stored definition into or out of the array wrapper without replacing it with the normalized
projection; simultaneous definition edits still apply. Explicit deletions and changes still reach
storage; changed JSON arrays use the component's complete authored value. The stored and projected
snapshots advance together only after a confirmed save, while newer edits remain dirty. The write still uses the ETag
from the loaded representation; this preservation step does not reconcile concurrent edits.

`npm run smoke:journey -- older-key-rename` verifies a real key rename on a legacy-shaped
field, comparing its full stored definition, annotations, identifiers, provenance and sibling
content after save and reopen. The server also follows unambiguous child identities when
preserving provenance, so changing a placement key does not turn an existing field into a new creation.

The host validates the final merge, including untouched retained branches, with the shared raw-schema
and value checker before enabling Save. Local blocking findings use the existing validation disclosure;
advisory semantic findings remain with the component. Immediately before a create, update or new-version
write, `saveArtifact` prepares storage metadata and identity, then sends that exact body to
`POST /command/validate?resource_type=...`. The server's verdict includes its mandatory Java reader.
Missing, malformed, negative, timed-out and stale responses cannot authorize a write. The immutable
attempt binds both the CED projection and merged body; only a successful current verdict permits
journaling and sending the write. A failed preflight has not sent a write and cannot create uncertain
creation recovery. The write endpoint still validates again after its own normalization.

The host's mandatory browser suite loads the real packaged designer and checks the final submitted
bodies with the same Java oracle and TypeScript reader. Its partial-artifact orchestration fixtures
explicitly stub those external verdicts; the payload and conformance suites exercise the real checks.

Designer freezes editing and disables Save while a write is pending. Unlike Editor's
continued-typing workflow, its controls cannot receive focus or keyboard input until the
request settles. `npm run smoke:journey -- designer-pending-save` delays real successful
PUT replies for templates, elements and standalone fields, verifies that freeze, then checks
that acknowledgement retains the open component and enables editing. A second conditional
save and reopening prove adoption of the new revision and preservation of the complete stored
document apart from the authored description and root update provenance. These checks concern
existing identities; first-create and version-creation recovery have separate contracts.

Structured server findings retain their nested location and message, belong to the
submitted snapshot and retire when it changes. Errors block Save, while server warnings
remain advisory. The host forwards them through CED/CEFD's `validationFindings` input as
`{location, message, severity}` rows. CED gives them `source: 'host'`, maps recognized JSON
Pointers through nested and repeated definitions to settings, and joins them to its existing
summary and inline errors. Both the component summary and host disclosure can navigate to
the affected control; `revealValidationFinding(location)` reports whether a path is mapped.
Unknown paths remain visible as text. Warnings neither mark controls invalid nor block Save.
An accepted document edit or replacement retires the supplied snapshot; invalid pending
settings remain intact. Hosts must discard late reports about an older submitted snapshot.
Conflicts and missing revision tokens preserve edits and block another write. Workspace's metadata
editor provides no version comparison or merge. **Reload metadata** opens the latest saved record
after confirmation to discard unsaved edits; cancelling preserves the draft and the save guard.
Designer also requires a confirmed reload to discard working changes after a conflict.
A refused existing-artifact save (401/403), including
an update assessment refused before writing, offers **Recheck access**. Both hosts read the
artifact and permissions separately from the working draft; only restored update permission
and unchanged opened content/revision enable saving again. A different revision remains blocked
even if its values resemble the attempted submission. Failed checks keep the draft and can
be repeated. Clean read-only openings and denied create destinations also offer an access recheck,
as described below. A lost response, server error, timeout or acknowledgement without an artifact identifier blocks another write and reports
that saving could not be confirmed. An uncertain create or publish/create-draft operation
also hides Reload, so it cannot repeat the write. Its outcome is settled by the identity the
write carried, as [settling a create or version write](#create-outcome-recovery) explains.
An unconfirmed existing-identity update offers a save check separately from Reload: Designer's
**Check whether it saved** and the metadata editor's **Check save status**. Designer's Reload reads
**Discard changes and reopen** while the Designer holds unsaved changes, and **Reload designer**
otherwise.
The host reads the artifact and its permission report without calling `loadArtifact`. Matching
the opened content and revision permits a conditional retry; matching the submitted content
at a new revision advances the saved baseline and ETag while keeping newer edits. The
comparison ignores only root update provenance: child identities and provenance, values,
annotations, order and unknown content still count. Server normalization that cannot be
reconciled exactly leaves Save blocked. Failed reads and denied access preserve the draft and
allow another check; they do not claim the artifact was deleted. A late first commit after an
unchanged read makes the retry stale, so the server refuses it rather than overwriting it.
A successful existing-identity update whose reply omits its ETag also offers the save check.
The retained opened revision and exact submitted body allow a matching newer stored snapshot
to restore saving without replacing CED or CEFD, losing newer input or repeating the write.
Because the update is known to have succeeded, an old opened revision cannot release this
guard. A missing revision, changed content or denied permission keeps Save blocked and the
check retryable.
A failed update assessment can be retried because it has not written an artifact. The CED
host smoke commits real updates before dropping their replies to verify this distinction.
Retained drafts never authorize overwriting a changed record or adopting its newer revision.
Both hosts retain unfinished work in the tab's `sessionStorage`, scoped to the deployment,
signed-in account, artifact kind and identity, or the destination folder for a new artifact.
The component APIs `captureDraft()` and `restoreDraft()` preserve unfinished control input,
validation gates and accepted content separately from a server-saveable artifact. Reload offers
the retained changes after fresh artifact, template and permission reads, through Designer's
**Restore changes** and the metadata editor's **Restore draft**. It never silently replaces
the latest document or grants the retained draft's former permissions. Neither host displays
recovery-file download or import controls. Server errors and
warnings retain their submitted-content key in that envelope: restoring the same rejected content
retains its findings and save gate, while changing the content retires the report.
Closing the tab ends automatic retention.

A clean read-only opening, or an initial 401/403 refusal, offers **Recheck access** and
**Sign in again**. Recheck reloads content and permissions together; it cannot replace local
work or attach a fresh revision to an older draft. Create routes recheck their destination
folder. Retry after a failed opening preserves retained work. Once deployment and account are
known, existing-record and explicit-destination drafts can be offered even if
profile loading fails. Restore stays disabled until the component/configuration prerequisites
are available. A create route using an unresolved default home folder waits for profile recovery
before selecting its draft scope. If Designer configuration fails before authentication identifies
the account, the host retains browser storage but cannot expose a scoped draft yet; Reload after
configuration recovery offers it. Editor configuration failures occur after scope selection;
restoration waits for its prerequisites. Unavailable and malformed JSON
configuration responses follow the same recovery path.


The hosts journal before dispatching a write. Pending submissions and unresolved create/version
outcomes survive reload, and an uncertain creation cannot be discarded to enable
a second create. Existing-update status checks restore saving only after comparing authoritative
content and revisions. **Sign in again**, offered with access recovery, persists the draft before
redirecting; a storage failure keeps the author on the page. A restored form
whose access is later granted becomes editable after the fresh access check. Explicit ordinary
discard and a clean acknowledged save remove the retained draft. Storage failures are visible.

<a id="create-outcome-recovery"></a>

A create or version write carries an identity its client chose, so a lost reply can be settled
by reading that identity rather than by inspecting Workspace. Before the first attempt, the host
mints `https://repo.<domain>/<collection>/<random UUID>` on the deployment base it already uses
for short addresses, and records the identity in the tab's journal. Every attempt reuses it
until the outcome is settled. A create is `PUT /<collection>/<identity>?folder_id=<folder>`
without `If-Match`. Designer's **Create new draft** sends the draft's identity as the `draft_id`
query parameter, and its journal also keeps the submitted definition, the source identity and the
opened ETag. A create attempt answered 412 or 428 means only that the identity is occupied. The
outcome stays unresolved until a check settles it, and is reported as neither success nor failure.

After an uncertain create or version write, the alert names the save check, and that
control appears in this state as well as for existing-identity updates. The check reads the
identity and settles the outcome as one of three:

- Committed: the identity exists. A new draft must also name the source as `pav:previousVersion`
  and hold the submitted definition. The host opens the artifact at its edit address and keeps
  later edits as unsaved changes.
- Not committed: the identity answers 404. For a new draft, the source must also still be the
  draft that was opened. The alert says the work was not saved, and Save is enabled again with
  the same identity.
- Unresolved: any other answer. Save stays blocked and the check can be repeated. A check refused
  for the session offers **Sign in again**.

Discard stays refused until the outcome is settled. A journal written before hosts recorded an
identity carries none, so its uncertain create stays blocked without a save check.

Workspace's resource dialogs settle their writes the same way. New folder creates by
`PUT /folders/<identity>`. Copy sends the copy's identity as `copyId`, and Create Draft sends the
draft's as `draftId`. Publish creates no artifact, so its outcome is read from the source. In a
dialog's uncertain state, **Retry** checks the outcome instead of resending the request. A folder
is committed when it exists in the requested parent, a copy when it exists with `pav:derivedFrom`
naming the source, a draft when it exists with `pav:previousVersion` naming the source, and a
publication when the source is published at the requested version. A committed outcome completes
the dialog as a success would. When the identity answers 404, or the source of a publication is
still the draft that was opened, the dialog enables submit again with the same identity and
values. Any other answer leaves the dialog uncertain, and Retry can be repeated. The tab's
`sessionStorage` keeps the identity and values per deployment, account, action, item and
destination, so reopening the same action on the same item and destination after a reload reuses
them.

A lookup cannot tell an identity that was never created from one that was created and then
deleted. If the artifact is deleted while its author's tab still holds the unresolved outcome,
the check reports it as not saved, and a retried create recreates it under the same identity.

`npm run smoke:journey -- draft-recovery metadata-conflict` exercises the deployed component
APIs and real stored artifacts: reload after an outage or lost committed reply, full sign-in,
restoration, authoritative status checks, subsequent conditional saves and readback, plus a real
metadata conflict that retains the draft through reload and restoration, keeps stale saves blocked,
and opens the newer record only after confirmed discard. It also verifies that normal, edited and
conflicted metadata screens have no comparison controls. The regular Workspace stack smoke includes
these journeys too. Fixtures are removed when the run ends.

CEE configuration is assigned once per mounted element. Ordinary Metadata save-outcome and access
checks retain the existing element. If a restored draft opened read-only and a fresh permission
check grants editing, the host captures the live draft, configures a fresh editable element once,
and restores that draft before replacing the old form. A failed restoration leaves the old form
intact and saving blocked. The draft API carries unfinished input as well as accepted values;
changing permissions must not serialize through only the accepted metadata or assign configuration
a second time. The Metadata recovery test double enforces this one-assignment contract.

Additional focused checks, also included in the regular modern smoke:

- `opening-permissions`: real viewer-to-editor grants for clean existing records and denied
  create destinations in both hosts, including fresh content and a subsequent conditional save.
- `signin-permissions`: retain a refused draft through full sign-in while real permissions are
  reduced to viewer; restoration and rechecks do not write, and saving resumes only after a new
  edit grant and explicit save.
- `startup-recovery`: inject profile, component, artifact and destination-folder outages while
  drafts exist; retain work during failure, Retry, restore and save without losing input,
  with no recovery-file controls in the opening, failed or restored form.
- `tab-isolation`: separate tabs keep independent drafts; another account with the prior account's
  retained storage cannot discover or restore the draft.
- `numeric-constraint`: tighten both numeric bounds through another REST client; the real server
  retains well-formed answers with quality findings, the warnings locate both controls, and exact
  boundaries clear the warnings after save and reopen while preserving all unrelated content.
- `mixed-move`: combine a permission refusal, a pre-commit disconnect and a lost committed reply;
  fresh listing keeps only unmoved items selected and retry never repeats completed moves.
- `restored-validation`: inject a server-only finding for templates, elements, fields and metadata;
  reload and restore, verify the save gate and finding navigation, then correct, conditionally save
  and compare the complete stored document on reopening.
- `repeated-schema`: wrap older field definitions in arrays, change their occurrence bounds and
  unwrap them again in templates and elements; compare all content except update provenance on
  the edited field and root, including legacy constraints, annotations, identities and siblings.
- `configuration-draft`: fail configuration with 503 and malformed JSON while Designer has an
  inverted occurrence range or Editor has a fractional value typed as an integer; retain the exact input,
  recover configuration, restore, correct and explicitly save.
- `scalar-roundtrip`: preserve exact decimal text, integers beyond JavaScript's safe integer range,
  signed zero, leap dates and fractional/offset timestamps through unrelated edits; numeric edits
  also retain their lexical value after saving and reopening.
- `account-switch`: perform real logout and alternate two accounts in the same tab; each keeps its
  own draft, reduced permissions are freshly enforced on return, and saving resumes only after a
  new access grant and explicit save.
- `combined-delete`: combine a confirmed recursive deletion and an uncertain artifact deletion
  with 503/disconnected listing and inventory reads; retain confirmed counts, prevent automatic
  retries, and delete only remaining resources using refreshed revisions after recovery.
- `uncertain-create`: lose the reply to Designer and metadata creates that committed, did not
  commit, or committed late, across reload, sign-in and the open tab. The save check adopts the
  artifact or re-enables Save under the same identity, and each create series leaves exactly one
  artifact.
- `uncertain-workspace-create`: lose the reply to New folder, Copy, Create Draft and Publish.
  Retry settles each by the identity it created, or Publish by the state of its source, and no
  action takes effect twice. One Copy is reopened after a reload and settled there.
- `uncertain-version`: lose the reply to Designer's Create new draft. After a reload, Check save
  status adopts the committed draft or re-enables Save with the same draft identity.
- `partial-version-definition`: a definition the real validator refuses is rejected before
  publication. The source stays the opened draft, and the corrected retry creates one successor.
- `partial-version-draft`: a parent folder the author may no longer create in refuses Create new
  draft before publication, through reload and access rechecks, until the grant returns. It uses
  the second test account by REST token only.
- `unresolved-version`: lose the reply to Designer's Create new draft. Discard is refused until a status
  check settles the version. When another client has edited the committed draft, or published the
  source of an uncommitted one, the check keeps the edit and the save guard, adopts nothing and
  sends no second version command.
- `version-source-access`: the second test account, acting by REST token only, owns the sources.
  The Version tab never offers or attaches a release the author cannot read. It reports an
  unreadable origin and offers only Detach, and the parent still saves its own edit with the link.
- `version-source-deletion`: delete a source through REST while the Version tab's request for it
  is held. A release deleted after the history listed it is answered 404 and offered for no
  upgrade, and an origin deleted while its history is read is reported as unreadable.
- `reusable-changed-draft`: edit the parent while Save as reusable draft is pending, after a lost
  reply whose readback also fails, and after a create that never reached the server, for a field
  and an element. The result is never attached to the changed parent. Repeating the action
  attaches one stored artifact under the identity first sent.
- `restored-control-shapes`: restore an inverted text-length range in a Designer template, an
  incomplete regular expression in a Designer element and a malformed IRI in a metadata link
  field. Each returns exactly, blocks Save with its own explanation and writes nothing until it
  is corrected.
- `restored-newer-edits`: lose the reply to a committed save, reload, restore and type while the
  status check is held, for templates, elements, fields and metadata. The check accepts the
  server's normalization of the lost save, and the next conditional save stores the newer input.

Run any subset with `npm run smoke:journey -- <names>`. Failure injection tests the hosts' handling
of the specified HTTP outcome; fixture creation, successful writes, readback and permission
changes use the running services. Every journey removes its isolated fixtures.


Changes while an update assessment or version confirmation is pending cancel
the write. A successful save stays in Designer. After a create or a new draft, the host
reads the stored artifact back, opens it and moves to its edit address, so the next
update starts from the identity and version metadata the server assigned. Saving an
existing artifact keeps the open document. Only Designer's Workspace control returns to
Workspace. Changes arriving after the write starts remain open after acknowledgement;
the next update uses the returned ETag. If the write created a new artifact identity,
Reload is required to adopt its server-owned version metadata before another save.
The version confirmation's Discard choice restores the last saved baseline and keeps
the designer open. Standalone
field-document routes use CEFD from the same CED bundle; fields inside templates
and elements use the same field controls. During development, explicitly stage
the local CED bundle with `CEDAR_CED_BUNDLE` until a CEFD-containing Nexus snapshot
is pinned. The host fails clearly if the pinned bundle lacks CEFD, and
[`cedarcli check components`](#component-staleness) reports the same condition before a build.

Version creation requires the original ETag in `If-Match`, and the host sends the draft's
minted identity as `draft_id`. The resource server conditionally publishes that exact source
snapshot, creates the draft and applies the submitted definition as one operation, which
either does all three or changes nothing. A missing validator returns 428. A concurrent change
or an occupied draft identity returns 412, a parent folder the author may not create in returns
403, and a definition the validator refuses returns 400 with the validator's report. Each of
these is refused before publication, so the opened ETag stays valid and a corrected retry
creates exactly one draft. A step that still fails after publication, through an outage or a
race, is undone, and the command answers with that step's status, or 503 when none came.

Run `npm test` in the host repository for the host contract suite, including
`test/host-state-matrix.test.mjs`. `npm run test:browser` covers create/edit across
template, element and field routes, nested reports, delayed saves, reload recovery and
the existing visual surface contracts. Run
`npm run smoke:ced-host` in `ops/e2e` for real browser create and update without leaving
Designer, stale-save rejection, instance-aware versioning and the return to Workspace.
The older `login-smoke-test.mjs` still targets
the combined editor's authoring UI; its legacy selectors do not exercise CED.

<a id="ced-running-it-with-its-siblings"></a>

### Running It with Its Siblings

The designer uses sibling web components the host loads, and none is bundled.
A field's constraint set is assembled with
[`<cedar-embeddable-term-picker>`](TERMINOLOGY-RUNBOOK.md), and Preview renders the template
with [`<cedar-embeddable-editor>`](FRONTEND-RUNBOOK.md#cee), the same renderer that will
show the form to whoever fills it in.

```shell
npm --prefix ../cedar-embeddable-term-picker run dist
npm --prefix ../cedar-embeddable-editor run build:production
npm --prefix ../cedar-embeddable-editor/visual run bundle
npm run dist
cp ../cedar-embeddable-term-picker/dist-bundle/cedar-embeddable-term-picker.js dist-bundle/
cp ../cedar-embeddable-editor/visual/public/cedar-embeddable-editor.js dist-bundle/
```

CEE's single-file bundle is built in two steps and lands under `visual/`, which is
where its own visual suite serves it from; `dist-npm/` holds a staged copy that
only a package build refreshes.

Serve `dist-bundle/` and load a page that pulls in all three scripts. Each
absence is reported where it would have been used: without the picker the
constraint panel reports editing unavailable and retains the saved set, and without CEE the
preview panel says so.

`npm start` stages both siblings into `public/` and the development host loads
them, so the served designer offers the same two surfaces an embedder gets. A
sibling that has not been built is named and skipped rather than failing the
start, and the copies are the neighbouring repositories' build output rather than
this one's, so they are not committed. The host names a terminology server on
`localhost:9004` for the reason below.

Reuse `<cedar-embeddable-field>` (CEF) for field rendering and value acquisition
whenever its public API supports the workflow. This applies to editable values,
defaults, and read-only field specifications. Prefer extending a missing CEF
capability in CEE over duplicating its rendering or input controls in CED. Keep
authoring commands such as Edit alongside the component, and keep serialization
in the TypeScript model library.

CEF's `readOnlyMode: true` renders a supplied value, or the field's accepted-value
specification when `value` is `{ kind: 'none' }`. CED uses this for the compact
controlled-term summary; the term picker remains the constraint authoring surface.

CED starts with the **Modular** profile. To test reusable artifact search as local
`test1@test.com`, run `npm run demo:prepare` followed by `npm run demo:serve` in CED,
then open `http://localhost:4599/`. This loopback-only host reads Keycloak on 8080
and the resource server on 9007; credentials and renewable access tokens stay in
the demo server. Its API exposes reads only. The published component has no default
repository or account. The whole-stack smoke tests the real search: its Template
Designer journey imports, through CED, an element the run created.

**Add Child** keeps the standard field palette and adds **Select existing fields and elements**.
Its dialog stages multiple first-class artifacts above a searchable, paginated results table,
with name, type, creation/modification dates, version and status. Bins remove staged rows;
Done inserts the complete batch at the selected position and Cancel discards it.
The embedding host supplies `childSource.search` and `childSource.load`; see CED's README
and `CedChildSource` public type for the callback contract. The host owns authentication
and permission filtering. Without that input, repository search reports unavailable.
Imported definitions retain their identifiers, provenance and descendants. Each imported
child takes its name as its key and its name and description as its display name and
description. A key that clashes with a sibling's or is reserved is reported at once, and
the child keeps a usable key until the author chooses one.

Field settings start collapsed behind the grey chevron centered at the bottom of each card.
Expanding it reveals underline tabs: Configuration, Presentation, Constraints or Content
where the type takes them, Annotations and Metadata. An element's settings have
Configuration, Presentation, Annotations and Metadata. Configuration opens first. It
holds how the child's parent places it, in rows. The display name and a wider display
description come first. The requirement select follows with Hidden and Continue previous
line. Allow multiple sits above the minimum and maximum, which share a row with the key, and
the property IRI comes last. The display name and description are the parent's
`_ui.propertyLabels` and `_ui.propertyDescriptions` entries, and the card header shows and
edits the display name. A nested element's header gives its name input the accessible name
Element display name. Each control appears only on a child that can carry it. A static field
has no requirement, multiplicity or Continue previous line, and an element has no
requirement, Hidden or Continue previous line. The bounds stay visible and disabled until
Allow multiple is on. A profile that hides Required or Allow multiple hides that control
here, and a field that is already multiple then still shows its bounds. A field edited in
the Field Designer has no parent and so no Configuration tab. Its header edits its own name.

**Presentation** edits the child's own name and description, its `schema:name` and
`schema:description`, under the labels Field name and Field description or Element name and
Element description. CEE shows a field's own description as its help. Every profile offers
both. While the author first names a new child, its display name and its name are one value,
so an edit from the header, Configuration or Presentation writes both. Once the name first
loses focus, an edit to the display name changes only the display name, and the child's name
and key stay as they are. Its display description and description are one value in the same
way, until the description first loses focus. An imported or library child takes its display
name and display description from its own once and keeps each pair apart from the start. A
label repeating the child's name or key is the writers' filler, not a different display name,
as CEE and the Java library read it. A parent that shows a child as itself therefore shows it
by its own name, and an edit from Presentation changes what the parent shows too. A named
child's display name cannot be cleared. While its input is blank, the header reports that a
display name is required, as it reports a blank name, and the template keeps the previous
display name. A parent that already shows the child differently keeps doing so, and each side
then edits its own value. The designer does not write
`skos:prefLabel`, except that one only repeating the name moves with a rename, so CEE does
not go on showing the old name.

A new child's key is its name as written. It follows the name until the name first loses
focus and is the author's after that. A key must be unique among its siblings and must not
be a reserved name; an invalid key shows its error below the input and is not saved, and
the child keeps a usable key in the meantime. Switching tabs or collapsing the panel retains
incomplete input; valid settings update immediately without Apply buttons. Identity and
provenance appear under Metadata. Imported labels, identifiers, annotations and
property IRIs remain preserved in the model.

A published field or element keeps its own definition: its Presentation, value, Annotations
and metadata controls are disabled, and its card says so. Its parent still places it, so its
header name and description, its Configuration, its position and its removal stay available.
Everything inside a published element is part of its published content and is locked,
placement included, and the element offers no place to add a child.
**Presentation** includes a Language selector for templates, standalone and nested elements,
and all fields (including static fields). Its default, **Not specified**, leaves language
unset; clearing a choice removes the explicit language. The bundled fixed list uses
ISO 639-1 codes and English names from the [Library of Congress](https://www.loc.gov/standards/iso639-2/ISO-639-2_utf-8.txt),
retrieved 2026-09-15. Imported tags outside the list remain available as the current
value, without rewriting them. Published field controls remain disabled.

The bottom of **Presentation** on non-static fields contains **Alternate questions**.
Enter a question and select **Add question** to save it as an alternate label.
Blank or whitespace-only questions and duplicates (ignoring surrounding whitespace)
are rejected only on Add. The table is read-only;
its bin actions remove questions. Published field controls are disabled, and questions
are preserved in JSON/YAML round trips.

The **Annotations** tab is available on templates, standalone and nested elements,
and fields. An entry row above the shared table accepts an annotation name, value
type and value; **Add annotation** validates and inserts the entry, then clears the
form. Partial entry shows no error until Add is selected. The table displays saved annotations as read-only text with a bin action to
remove an entry; replace a value by removing it and adding the replacement.
Names must be nonempty and unique, values must contain non-whitespace text,
and IRI values must be absolute identifiers.
Invalid additions remain in the entry form without changing the artifact;
valid additions and removals update the artifact immediately. Published field annotation controls
are disabled. Annotation value types and other metadata survive unrelated edits
and artifact round trips.

The card-level Save field to library action has been removed; import and reuse
remain available through Field Designer.

The root template header has a settings chevron. **Presentation** offers full-width
Header and Footer controls. **Metadata** lists identity and provenance, ending with
**Types**. An element's **Metadata** also offers Types, including a standalone element. Types uses CEF's read-only controlled-term summary and CETP with
`termTypes = ['class']`, without `maximumTerms`. Done writes the allowed instance
class IRIs into both `properties.@type.oneOf` enum branches; cancellation retains
the saved set. These are allowed alternatives, not a requirement to assign all
selected types. The serialized model retains the IRIs; picker labels and pins are
session selection details.

CED uses the model library for multi-type and paragraph length constraints. Local reactor builds
supply the current model source automatically; standalone installs use CED's declared lock.
New child placements explicitly
carry their effective display labels and descriptions so JSON and the model's YAML
reconstruction agree; absent imported overrides remain absent. Java's artifact
library also preserves the full set of instance types through JSON and YAML; its
`instanceJsonLdTypes()` API returns the list, while `instanceJsonLdType()` retains
the single-type compatibility view.

Paragraph Values settings expose minimum and maximum character lengths, including
zero; clearing either control removes that bound. Invalid limits or defaults remain
unsaved drafts with local validation feedback. JSON and YAML preserve the limits
through nested and repeated fields. Regular expressions are available only for text
fields.

The Overview shows each field's type icon and a right-aligned reorder handle.
Dragging reorders siblings within the Overview; the document and main editor update
only when the field is dropped. Focused handles also support Arrow Up/Down.
Element chevrons and the Overview's Expand all/Collapse all icon buttons share
collapse state with the central designer. Selecting an element scrolls its header
below the toolbar with clearance. Field type icons are labels only: changing an
existing field to another type or replacing it with a library field is not offered.

All default-capable fields use `<cedar-embeddable-field>` from the same CEE bundle.
Every preset shows a field's default-value control. CED and CEE take typed
defaults and JSON/YAML serialization from the model library each of them pins.
Imported numeric constraints and temporal settings are retained;
temporal values are converted between the default's declared precision and CEF's
complete instance literal without shifting timezones. Choices are stored with
`selectedByDefault` on options, including multiple checkbox/list selections.

Numeric authoring validates minimum, maximum and defaults against the datatype,
finite-number limits, bound ordering and decimal precision. Integer datatypes accept
only whole numbers and zero or unspecified decimal places. Byte, short and int use
their datatype ranges, including the full signed 64-bit range for long. Exact numeric
text and shared decimal comparison preserve bounds and defaults beyond native-number precision.
Float checks overflow and nonzero underflow. Invalid
and incomplete numeric input stays in the panel until corrected and does not replace
the saved settings.

Rebuild CEE and refresh the sibling copy when testing defaults: an older CEE
bundle may omit email, phone, link and authority defaults from its preview even
when CED's output contains them. `npm start` refreshes the development host's
copies; a manually served `dist-bundle/` needs the copy commands above again.

The display name and description apply to the child's deployment in this template. CEE
gives them precedence over the child's own labels and description, and falls back to the
artifact when the parent states no override. The preferred label remains part of the
reusable field's metadata. Annotation authoring is tracked in the designer roadmap.

Configuration (for dynamic fields and elements) holds a compact Property IRI box and **Edit**.
They invoke CETP with `termTypes = ['property']` and `maximumTerms = 1`. Done
applies the selected property IRI to the child placement in its parent JSON-LD
context; cancellation preserves the existing IRI. The picker starts an empty
replacement selection because an imported property IRI has no ontology/version
provenance. The placement stores the IRI only; the ontology release chosen while
browsing is not a versioned value constraint. The property IRI is the parent's, so a
published child keeps it editable; inside a published element it is locked.

Controlled defaults use the current `<cedar-embeddable-term-picker>` bundle's term-only mode,
then verify membership through the configured terminology server's
`bioportal/integrated-search`. A vocabulary constraint is required first. Several sources or version pins appear
in a vocabulary/release selector; membership checks still receive the entire field
constraint set and its actions. Constraint edits retain a permitted default and
require explicit clearing before an invalid default's replacement set is applied.

CED uses the picker's `selectionMode = 'constraints'`, `termTypes = ['ontology', 'class', 'branch', 'valueSet']`, `constraintSet` input and
`constraintsSelected` event. The picker owns draft assembly, individual entry
removal and branch depth. To change a selection, remove it and add the desired one. Exclusion and reordering authoring controls
are deferred; imported term actions remain intact. Done returns the entire set; cancellation leaves the original intact.
Constraint arrays and actions retain their order within each model array. A
constraint's service URI, canonical IRI, source system and version pin remain
separate identities.

The host supplies `bridgeBaseUrl` for the seven external authority lookups; the development
host names the local bridge. Missing sibling controls are reported as unavailable,
and saved defaults remain intact.

CI also runs the `CED with real CEE and CEF` job on every push and pull request.
It builds both distributions and supplies `CEF_BUNDLE` to the complete browser
suite, including default editing, CEE preview, style parity and delayed CEF
registration. The CEE checkout is pinned to a full commit in CED's
`.github/workflows/test.yml`; update that pin when adopting a new CEE/CEF revision.
The job prints both source revisions and bundle hashes and retains failure traces.
The combined real term-picker test still needs `PICKER_BUNDLE` separately.

Each designer element owns one `EditorSession`, preferences and endpoint
configuration; the field library remains shared. The session contains one immutable
`ContainerDraft` tree and a selected container ID. Fields and elements are child
nodes with separate reusable definitions and parent placements. Editor IDs are
session identities, independent of artifact IRIs. Navigation changes no artifact and
does not mark it dirty. The root document drives serialization and host events.

`ContainerEditorComponent` renders the root and recursively renders each nested
container inline, using the same header and field layout. Field mutations resolve
the owning container from the node ID, so simultaneous root and nested editors do
not depend on the last selected container. The selected container still determines
the target of the shared field sidebar. `ContainerOutlineComponent` scrolls to a
field or element and expands its ancestors. All CEDAR model reads, builds and writes
remain in `core/model/cedar-template.ts`.

The embedding host supplies standalone elements through the public artifact input.
CED offers no file import/export controls or separate Add Element/Import Element buttons.
Existing nested content remains visible under every profile. Elements start expanded;
the chevron in their template-style header collapses or expands their children without
discarding input or changing the artifact. **Element settings** edits the placement's
property name, display labels, property IRI, requirement, cardinality and layout, and
contains duplicate, remove and move actions. The reusable-child selector within each element
targets that container. The Element settings move selector transfers whole element subtrees;
cycles, duplicate property names and page breaks inside elements are refused. On
narrow screens the outline is hidden; nested sections remain editable inline.

Selecting a reusable element creates an independent local copy retaining source artifact
identity. Its destination is captured when the selector opens, so later navigation
cannot redirect it. **Duplicate Element** creates new draft identities throughout
the subtree, records each source with `pav:derivedFrom`, and clears publication and
creation/update provenance. Neither operation creates a live server reference.

The `artifact` input accepts JSON objects, JSON strings and full YAML for templates
or elements. `currentArtifact` and `artifactChange` expose the complete root artifact.
`template`, `currentTemplate` and `templateChange` remain compatible aliases.
Imports preserve lifecycle, annotations, container metadata, ordering and descendants;
failed imports leave the current document intact. JSON and YAML share the model
codec. YAML export is refused when the model's round trip cannot retain every property.

CEE preview receives the root template, or a temporary template wrapping a root
element. The wrapper never reaches exports or host events. Leaf default controls
continue to use CEF. Field views retain identity while their nodes are unchanged,
so asynchronous terminology checks survive unrelated rendering and reject replies
for fields that were actually replaced.

The default browser suite uses a CEF contract stub. To include the real widgets
and the combined controlled-term picker test, after building all siblings:

```shell
CEF_BUNDLE="$PWD/../cedar-embeddable-editor/visual/public/cedar-embeddable-editor.js" \
PICKER_BUNDLE="$PWD/../cedar-embeddable-term-picker/dist-bundle/cedar-embeddable-term-picker.js" \
npm --prefix browser test
```

The preview mode selector offers Read-only (the default) and Editable, one at a
time. Read-only shows what each field accepts; Editable lets an author try filling
in the form. Preview answers do not change the template. Changing preview mode or
loading a different template identifier resets them. Edits retaining the identifier
carry compatible answers, unfinished widget drafts and occurrence cursors into the
new form. Defaults follow the edited template until the reader changes them;
explicit clearing and deletion survive subsequent edits. Occurrence history follows
insertions and copies, so a coincidental default change does not take ownership of
a reader's answer. Rejected values are repaired individually. A new configuration
defect in an optional added element removes the smallest removable occurrence rather
than clearing unrelated answers. Temporal conversion never promotes storage padding
to precision the reader did not supply. The recursive operation and conversion
matrices live in `carried-answers.matrix.spec.ts`; the actual datetime widget and
original audit regressions live in `carried-answers.audit.spec.ts`. The domain gate
also runs the framework-free migration suites and their seeded fuzz checks.
CEE applies configuration once, so a mode change replaces
the preview element; ordinary template updates reuse it. It also asks CEE to drop
its Expand All and Collapse All buttons, through
`showExpandCollapseAll`, because the designer has its own controls over the same
template beside the preview; each section still opens and closes on its own
header. That key arrived in CEE 2.0.4-dev. An older bundle reports it as one it
does not know and drops that key alone, so the preview still renders read-only and
still shows the two buttons.

CEE accepts a new template while no instance is loaded, so the designer reassigns
the one preview element once the template settles; a burst of typing costs one
rebuild, not one per keystroke.

The preview follows the designer's selection, one way. Selecting a field or element
asks CEE to `reveal` it by the property keys the written template holds it under
(`TemplateService.previewPath`), with `focus: false`, so the author keeps typing in
the designer. It asks again after each rebuild, so a field just added is found in the
first form that contains it. CEE gained `reveal` in `2.0.19-dev.20261002.84b6c0ea`,
and an older bundle leaves the preview where it is. The CI job's CEE pin has to be
`d9b5347a` or later for the same reason: against an older CEE, the test that follows
a field onto the second page fails.

**The picker needs a local terminology server.** It reads the version-aware
`/search`, which production does not serve — `POST
https://terminology.metadatacenter.org/search` answers 404. Point
`terminologyBaseUrl` at a local store, which answers on port 9004 and already
sends the right CORS headers. Bringing that store up is in
[TERMINOLOGY-RUNBOOK.md](TERMINOLOGY-RUNBOOK.md).

<a id="ced-ports"></a>

### Ports

| Port | What |
|---|---|
| 4200 | `npm start`, the development host page |
| 4598 | the browser suite's static server, over `dist-bundle/` |
| 9004 | the terminology server the picker reads, when run locally |

<a id="ced-the-things-that-bite"></a>

<a id="the-things-that-bite"></a>

### Troubleshooting CED

**Nexus is a hard dependency of `npm install`.** One package comes from it. An
outage is a broken install and a red CI run at the install step; nothing after it
is implicated.

**A stale bundle looks like a passing test.** The browser suite serves
`dist-bundle/`, not `dist/`. `npm run bundle` after `npm run build`, or use the
commands that chain them.

**jsdom cannot parse the stylesheet the element ships.** Tailwind 4 uses
`@layer`, `oklch()` and `@property`, none of which jsdom's parser knows.
`src/test-setup.ts` filters that one message so it cannot bury a real failure;
anything else jsdom says still reaches the console.

**jsdom also lacks layout observation and modal dialog methods.** The shared
`src/test-setup.ts` supplies an inert `ResizeObserver` and dialog open/close state
for unit tests. Responsive unit tests install their own observer callbacks and
restore the shared fallback afterwards. Browser suites remain responsible for
real layout, focus and top-layer behavior; these substitutes do not ship in CED.

**Coverage mode gives test files virtual locations.** Corpus imports use a
workspace-root `import.meta.glob('/src/...')` path, as the other corpus suites do.
A relative glob can silently load no fixtures in coverage mode even when an ordinary
unit run loads them. Keep the explicit 38-template inventory assertion in the
container-codec suite so this cannot turn into a passing run with missing cases.

**A template's top-level `required` is JSON Schema's**, naming every property an
instance must carry, including the provenance keys. The author's required flag is
`_valueConstraints.requiredValue` on the field. Reading the first as the second is
a mistake worth remembering.

### Shared Component Defaults and Configuration

Every modern frontend consumes `cedar-design-tokens` at build time: CEE/CEF, CED/CEFD,
CETP, Workspace, OpenView, Monitoring, Bridging and the Template Designer host. Two
further consumers sit outside that set. The MCP session page in `mcp/cedar-cee-mcp`
vendors compiled stylesheets under a checksum manifest, which the adoption check
verifies. The legacy Template Editor loads compiled stylesheets and the icon sprite
outside the adoption check. The package owns the whole vocabulary of 54 tokens. They
cover the font stack, four type sizes and two weights, the theme colour, three text
colours, two rules, three surfaces, the status pairs, the two control densities, the
4/8/12/16/24px spacing scale, one corner radius and a pill, one shadow, motion and
layers. The package also owns the embedded Roboto sources. Its README lists the tokens, and
`tools/retired-tokens.json` names the replacement for every retired name. Material remains inside CEE's adapter; CED uses CSS
properties and its native-control adapter. Geometry unique to one component stays
local.

CEE/CEF default to 36px compact controls. `density="authoring"` selects 32px height,
12px text, 18px line height and the shared 4px corner. CED/CEFD native settings and embedded
CEF use that authoring profile. Both profiles consult public `--cedar-control-*`
host overrides first. Components must not assign those public properties internally;
token defaults use separate names such as `--cedar-control-height-authoring`.
The tokens package tests that its generated CSS cannot shadow the override names.

Error text and borders use `status-error-text` (#b42318), advisory text uses
`status-warning-text`, and advisory backgrounds use `status-warning-surface`. Material's
red is no longer a CEDAR colour anywhere. The shared `fonts` Sass export
contains 14 embedded font faces, Roboto 400 and 500, and no selectors or external font requests.
Font registrars import it outside shadow DOM. Sharing the source preserves
self-contained bundles rather than introducing a runtime font download.

Modern Workspace, CEE/CEF, CED/CEFD, CETP, OpenView, Monitoring and Bridging use the
tokens package's `icons` export: curated Lucide SVGs behind CEDAR semantic names, shared 16/20/24px sizes
and a 2-unit stroke. Thin Angular adapters render that registry; CEE uses a
`cedarIcon` directive on Material hosts and no longer ships an icon font.
Icon-only controls retain accessible names while SVGs are decorative.
Brand assets and authored content are separate. The legacy AngularJS shells
are excluded. `cedarcli check design-tokens --strict` also rejects local icon
geometry, icon-font markup and unknown static names; icon findings cannot be
waived with baseline allowances. Consumer unit tests exercise the registry
adapters, browser tests check meanings and dimensions, and CEE/CED screenshot
baselines use their pinned Linux ARM containers with zero pixel tolerance.

Interface typography uses regular 400 and medium 500, with a 12px minimum for
small labels and count badges. Every page, artifact and dialog title, OpenView's
included, takes the shared artifact-title role. Material's per-level letter spacing
is not used. Local builds adopt current token sources automatically. For registry consumers,
advance pins after publishing a new immutable snapshot; a consumer that
references a retired token fails `cedarcli check design-tokens --strict`, which names
the replacement.

CEE's production build also emits `cedar-embeddable-editor.host-fonts.js` and
`bundle-manifest.host-fonts.json`. This entry point uses the shared Lucide registry and
expects the host to register `CEDAR Roboto` 400/500 globally. CEE 2.0.21 and earlier
name those faces `CEE Roboto`, so their host-font variant draws its text in the system
stack beside a host that registers the shared faces. The default bundle
continues to embed its fonts for standalone CEE/CEF use. Workspace copies and
selects the host-font variant when its installed CEE package includes it, falling
back to the default entry point for older package pins. The shared token source
exports `fonts/regular` and `fonts/medium`; Workspace's existing snapshot uses the
same partials via Sass's configured include path. Verify both bundle variants and
publish CEE before advancing Workspace's pin; source changes alone do not change
what an older installed CEE package contains.

CED and CETP ship the same pair: `cedar-embeddable-designer.host-fonts.js` and
`cedar-embeddable-term-picker.host-fonts.js`, each beside a `bundle-manifest.host-fonts.json`
and held to its own size ceiling, which is the default bundle's less the embedded faces. The
tokens package also publishes the faces as compiled `fonts.css`, for a host without Sass. The
Template Designer page prefers `fonts-hosted.css` with hashed WOFF2 subsets and falls back
to embedded `fonts.css` for older token packages. When staging separate component scripts,
`stage-components.mjs` chooses each host-fonts bundle under the component's usual file name.
A package without a host-fonts bundle, or a tokens package without `fonts.css`, is staged
self-contained. Sharing the faces saves about 180 kB of compressed transfer.

### Template Designer Shared Runtime

CEE, CED and CETP also package `integration.mjs`, an AOT-compiled host-fonts module whose
Angular, RxJS, translation and model dependencies remain external. CEE also names its exact
`jsonld` and `n3` runtimes and imports them only when exporting RDF. This is an explicit host-build
input; the default package entry and standalone scripts remain self-contained. The component
production builds generate both standalone variants and the integration module. Packaging verifies
the module's source fingerprint, bytes and runtime identities against `integration-manifest.json`.

The Template Designer combines a complete integration cohort with Angular's production linker,
then flattens the eager module graph into `cedar-editors.js`. It bundles just the RDF processor
exports CEE uses into two hashed `cedar-rdf-*.js` modules, loaded on the first RDF download.
Older CEE integration packages with embedded processors retain their original single-script path.
Standalone CEE still includes its processors in one script; its embedding contract is unchanged.
Each component keeps its application
injector, per-element state and configuration. Registration waits for CEE, then CETP, then CED;
the host downloads the shared script once. Exact dependency versions must match the component
manifests. The model may cross public and development package identities only when its ESM files
and package metadata match after removing `name`, `version` and `publishConfig`. The manifest's
`runtimeSha256` records that comparison; its original `sha256` still records the exact build input.
Older manifests without `runtimeSha256` retain the exact-version and exact-content rule.
A code, resolver-metadata or other dependency mismatch fails staging.
The build checks its module graph for duplicate runtime copies.

`cedarcli build frontends` supplies these modules from current source automatically. No registry
pin changes or publication are required. Older registry cohorts without integration modules and
explicit local standalone overrides retain the separate-script path. The host's browser suite runs
`shared-editors.spec.mjs` unless a `CEDAR_CED_BUNDLE`, `CEDAR_CEE_BUNDLE` or `CEDAR_CETP_BUNDLE`
override stages a standalone bundle. Only such an override leaves the spec out, and the run then
prints a line naming it. Any other standalone staging runs the spec, whose first test fails and
names the editors staged standalone. `CEDAR_REQUIRE_SHARED_EDITORS=1` runs the spec in every case. Runtime upgrades require
rebuilding the coordinated cohort. The manifests record both compiled input identities and the
combined script's digest and deferred asset hashes and sizes; `cedarcli check components` verifies
the installed input modules and every served delivery file. Cached builds also verify those files
before reuse. The hash in the script URL
changes whenever its bytes change. Third-party notices travel beside the shared output.

The host's `npm run check:size` runs during preparation and native startup. It counts each
manifest delivery once, host JavaScript, imported CSS, deferred font subsets and RDF processors,
and the deferred schema-validator fallback.
`app/components/page-size.json` records raw and gzip sizes by file and phase. Browser coverage
checks that observed JavaScript/CSS/font requests belong to that inventory. Shared delivery limits
are 4,000,000 raw / 1,000,000 gzip initially and 4,500,000 / 1,150,000 including the fallback.
Older standalone cohorts have separate 5,200,000 / 1,300,000 and 5,700,000 / 1,450,000 limits.
`dist/editors/browser-stats.json` contains the build graph for investigating growth.

Measured on 2026-11-07 against the same sources before RDF deferral, the shared script falls
from 3,443,265 to 3,263,429 raw bytes. The whole page's initial JavaScript/CSS falls from
3,652,610 raw / 813,417 gzip to 3,472,774 / 762,665: 179,836 raw / 50,752 gzip bytes deferred.
Including all deferred assets, the page is 4,260,507 raw / 946,714 gzip, against 4,261,173 /
946,429 before. Both RDF formats are covered by a real shared-host download test, alongside
the assertion that normal summaries, editing and preview do not fetch the processors.
Standalone CEE is 2,237,932 raw / 607,133 gzip, only 147 raw / 65 gzip bytes above that baseline;
its host-font variant is 2,115,274 / 514,514. Neither requires additional processor files.

Workspace, OpenView and Bridging retain separate on-demand CEE scripts. Sharing their runtime
would increase their initial dashboard or landing-page transfer, so their delivery prioritizes
the smaller initial page. The Template Designer already loads all three components on opening.

The host checks every save payload with the meta-schema validator CED carries, through
`designer.validateArtifact`, rather than importing its own copy. Against a CED built before that
method, the host imports its staged `cedar-schema-validation.mjs` instead, so that file is still
staged.

CED and CEFD use one set-once configuration coordinator per component. It diagnoses
unknown keys and wrong types, normalizes both service bases, and hands the same
accepted configuration to terminology and embedded CEF. Malformed non-object
configurations do not consume the first assignment. CEE/CEF's existing direct-host
contract still requires trailing slashes; the designer coordinator supplies them.
Read-only and document lifecycle contracts remain component-specific.

#### Shared interaction and layout roles

The tokens package also owns keyboard focus geometry, enabled hover/pressed and
disabled states, paired semantic status colors, dialog/menu surfaces, form rhythm,
table density, motion durations and overlay layers. Use its opt-in Sass recipes
through thin adapters; keep component behavior, host override contracts and unique
layout local. Semantic status text/surface pairs have automated contrast checks.
Default table rows accommodate 36px controls with 8px vertical gutters; authoring
rows accommodate 32px controls with 4px gutters. Row heights can grow for content.

Include the shared reduced-motion recipe once per document or shadow root.
JavaScript-driven animation must honor the preference separately. Layer roles
are ordered within the host stacking context; they do not supersede native dialog
top layers. CED browser checks exercise menu/modal layers and both motion modes.
The read-only live `ops/e2e` command `npm run smoke:ui-unification` checks Groups
keyboard focus and disabled, hover and pressed states, plus the CEE-derived white
surfaces and title roles across Workspace, account pages and resource dialogs at
desktop and phone widths. `CEDAR_UI_SCREENSHOTS=/tmp/cedar-ui` saves review captures.
The full `npm run smoke:workspace:modern` journey also checks editable and read-only
Permissions dialogs, including visible role/ownership controls on phones; it accepts
the same screenshot directory. These live checks need the authenticated local stack.
CETP's `npm run test:visual` compares two zero-tolerance desktop/phone baselines in
Playwright 1.66.0's ARM Linux container, matching its CI runner. Build first; update
with `npm run test:visual -- --update-snapshots` only after reviewing the render.
CEE's existing read-only and editable visual baselines remain the design reference.

#### Local Verification of Unpublished Token Changes

Run `cedarcli test frontends` for current-source verification, or `cedarcli build frontends` for
deployment and whole-stack smoke as well. Both build the token package and wire all consumers
automatically. Their preflight uses the local token vocabulary; a new token or export needs no
registry publication or pin update first.

The manual procedure below is only for diagnosing a single consumer in an isolated scratch copy.
It is not a prerequisite for either development command and must not replace a running reactor's
selected packages. Registry CI still requires published dependencies before consumers are pushed.

CEE and CED install the shared control, spacing and font exports from their
exact Nexus snapshot pins when installed standalone. In that separate registry workflow, before pushing consumers that need
new exports, publish a new immutable token snapshot, update their package and
lockfile pins, and prove a clean `npm ci` build. Never overwrite a published
version. With the native profile sourced, the scratch-copy diagnostic is:

```sh
cd "$CEDAR_HOME/cedar-design-tokens"
npm test
npm pack --pack-destination /tmp
mkdir -p /tmp/cedar-tokens && tar -xzf /tmp/<token-tarball>.tgz -C /tmp/cedar-tokens
# In each consumer, install its lock, then replace only the token package:
cd "$CEDAR_HOME/cedar-embeddable-editor"
npm ci
rm -rf node_modules/@org.metadatacenter/cedar-design-tokens
cp -R /tmp/cedar-tokens/package node_modules/@org.metadatacenter/cedar-design-tokens
```

Replace the package rather than installing the tarball. `npm install --no-save
--package-lock=false` resolves every dependency again from its range, so a consumer
silently builds against newer packages than its lock names. On 2026-09-30 it moved
CEE from Angular 22.2.0 to 22.2.1, which shifted overlay text by a fraction of a pixel
and changed a screenshot the source change had not touched. The token package has no
dependencies, so replacing it leaves the rest of the locked graph exact, as the
consumer CI does.

Build CEE/CEF first, then use its built bundle as `CEF_BUNDLE` for the CED browser
gate. Tests cover both profiles, inherited host overrides in all four elements,
CEF nested in CED/CEFD, invalid/focused controls, narrow hosts, configuration
normalization and malformed inputs. CEE screenshot checks use the pinned Linux
container; macOS screenshots must not replace those baselines. Reinstalling with
`npm ci` restores the published token pin. Local-tarball success is not a clean
CI result: verify again after publishing and pinning the snapshot. CED's real-CEF
integration workflow must pin a CEE source revision that implements the profiles
its tests exercise.

#### Monitoring token adoption

Run `cedarcli check design-tokens` for Workspace, CEE/CEF, CED/CEFD, CETP,
OpenView, Monitoring, Bridging, the Template Designer host and the MCP session page,
`--strict` to gate new color/typography, spacing, control geometry, layers and
motion drift, `--json` for an archived report, and `--repo <name> --prune-baseline`
after removing existing findings. Policy 2 includes Angular styles, inline templates,
style bindings and utility classes. Unknown shared properties cannot be baselined.
CI rejects increased allowances against the trusted base revision, and `--strict` fails
while a baseline keeps allowances its code no longer needs. Policy 3 adds focus outlines,
single-corner radii, opacity, easing, `color-mix()` and negative lengths; policy 4 adds
Material's theme inputs and the routes around the template scan, such as host metadata,
Tailwind's arbitrary properties and SVG text attributes. The offline
scanner reads versioned sources and needs no npm build. It compares each pin with the
version the local token checkout's head publishes under, not with the latest Nexus
publication, and fails when the pinned package lacks a token the repository reads. This complements `cedarcli check components`;
it does not prove which bundle a host serves. The token repository's README owns
the scanner scope, exact-declaration exceptions, CI base-revision comparison and
rollout order. Review baseline changes as code; do not regenerate debt to pass CI.
The reactor applies the same style policy against the local token source for consumers in its
build graph. Registry-pin findings remain visible without blocking adoption of that source.

The tokens package exports opt-in `patterns` Sass recipes for titles, menus, dialogs,
forms, required marks, tabs, breadcrumbs, resource cards, table cells and empty states.
Its `UI-CONTRACTS.md` records required behavior and the suites that verify it. Workspace,
Groups and Permissions consume these recipes, OpenView's folders share Workspace's
breadcrumb and card recipes, and every tab row in Workspace, CED and CETP uses the tab
recipe. A component in its own shadow root declares the shared properties on its host with
`custom-properties.declare`; CETP does, and re-points the shared roles at its `--cetp-*`
host properties. The strict adoption check rejects a consumer that redefines a shared token
and fails when a token has no consumer.

Token pull requests and develop pushes run `Consumer contracts` across all eight
consumers. Each job records both source SHAs and the packed candidate hash, installs
the consumer's locked graph, and replaces only the dependency-free token package.
Every packed file is compared byte for byte. All eight consumers build; CEE, CED,
CETP and Workspace run their existing pinned Linux ARM64 visual suites without
updating baselines. OpenView, Monitoring, Bridging and the Template Designer host
run their browser contracts against the candidate as well. Monitoring and
Bridging's reactor verification installs their locked browser test packages and
Chromium, builds the application before the browser suite, and honors
`CEDAR_TEST_WORKERS`. Their final build step remains in place for release output
recording. Isolated nested applications retain their repository layout, including
the sibling `browser/` package and surface registry; the source fingerprint covers
that whole repository so changes to those checks invalidate reused results.
Failed-build diagnostics retain the sibling browser reports before cleanup.
This complements each consumer's own CI and catches shared
changes before publication. It does not install repository approval rules.

Workspace imports the token package's scoped `native-choices.css` at its application
root. The same stylesheet draws native single-select chevrons and date picker
indicators from the icon registry. The source adoption gate verifies both the import
and the root class, and browser contracts compare checkbox/radio colours with the live
token roles in Groups, Permissions, filters and draft sharing. These checks include disabled
states, keyboard focus and host colour overrides. The legacy Groups page keeps
its own local brand palette; it does not participate in this token contract.

Workspace's remaining adoption baseline preserves local layout dimensions: avatar
and checkbox sizes, header/viewport calculations, screen-reader clipping, and the
existing Groups/Permissions offsets and padding. Privacy prose keeps its existing
line spacing. Review these in context rather than substituting a same-valued token
with a different meaning or changing approved geometry just to reduce the count.
Exact shared control-height and standard-spacing matches use tokens instead.

Workspace's `npm run test:visual` runs its built Angular application in the pinned
Playwright container, covering desktop/375px screenshots, Axe accessibility, keyboard
menus, modal focus/return, nested Escape handling, stale/duplicate saves, field errors,
unsaved edits, destructive cancellation and URL navigation state. Fixtures mock HTTP,
authentication and the CEE SDK boundary; the real-component and live-stack suites
remain necessary. `npm run smoke:workspace:modern` in `ops/e2e` exercises the live
services and actual CEE/CED components. See `cedar-workspace/browser/README.md`.

For a side-by-side manual comparison, build CEE and CED using the procedures above,
stage the current CEE bundle beside CED's bundle, then start CED's fixture server
with the native profile sourced:

```sh
cd "$CEDAR_HOME/cedar-embeddable-designer"
cp ../cedar-embeddable-editor/visual/public/cedar-embeddable-editor.js dist-bundle/
node browser/serve.mjs
```

Open `http://localhost:4598/style-comparison.html`. It renders all four real
components, displays the shared semantic status pairs, and supports
compact/authoring entry density, narrow hosts, inherited
overrides and the supported read-only modes. Use keyboard focus and invalid
field values to inspect those states. The page shows a missing-bundle message
instead of substituting mock components. Its browser test joins the existing
real-CEE/CEF gate when `CEF_BUNDLE` is supplied.

#### CED token coverage audit (2026-10-04)

Passing the new-drift gate does not mean that CED's presentation is centrally
enforced. `cedarcli check design-tokens --strict --all --repo cedar-embeddable-designer`
lists the existing findings that remain. They are source findings, development
surfaces included, not demonstrated visual defects. Resolved baseline allowances are
pruned rather than retained as permission for drift to return.

The same check counts CED's registered surfaces and rendered contracts, and reports
any recorded difference. The authoring label, control and table-cell contracts run at
desktop and 375px widths on representative surfaces: the annotation entry row, a
field's metadata, a field's constraint select, an element's metadata, a nested
field's constraints, a default-value label beside real CEF, and a field's metadata
under a host override of the shared type size. CED's own browser suites cover the
field-type matrix, every field type in every settings tab. A central contract
compares each property with a single token, so it cannot express select-arrow
clearance, which is a sum of two tokens, or controlled-term default-row alignment,
which is a relation between boxes. CED's browser tests check both. The dialog
contract checks only surface color and corner radius.

Shared values live in `cedar-design-tokens/scss/_tokens.scss`; native authoring recipes
live in `scss/_authoring.scss`, alongside general `_patterns.scss` and `_controls.scss`.
CED imports authoring recipes directly. `src/authoring.scss` selects the applicable
surfaces for both designer elements without copying recipe declarations. Component
styles own content-specific layout. Preferences and Presets use the central
settings-dialog structure; field cards, the palette and sidebar use semantic
text, surface, border and theme roles rather than independent gray/green palettes.
Do not reintroduce local control/table recipe
copies or corrective authoring geometry in `src/styles.css`.

This is not complete adoption: utility styling and component overrides remain,
including the field-settings stylesheet that the element card also loads. Token references
do not prevent an omitted recipe or cascade override from changing presentation.

For this class of regression, review the computed properties on the actual
standalone and nested authoring surfaces, with real CEF loaded, at desktop and
375px widths and with supported host overrides. Check label weight/style,
control/value weight, row density, the final table rule, select trailing space and
empty/populated default-row alignment. A same-valued token substitution is not
proof that the correct semantic role or shared recipe is used. Baselines must
remain tied to approved presentation, not regenerated to accept unexpected output.

CEE's existing findings are legacy debt, not approved exceptions.
`cedarcli check design-tokens --strict --all --repo cedar-embeddable-editor` lists them.
CEE's `STYLING.md` records ownership by surface; CED's README
records the corresponding boundary. Read-only specification boxes, separators and
links share central recipes, including standalone defaults and supported host
overrides. The CED property, type and default-term dialogs use the central surface
recipe rather than documented radius deviations.

The gate admits no exceptions. It refuses any change to a repository's recorded
exceptions, on a push as on a pull request, and no frontend records one. Local
content geometry, framework-adapter arithmetic and deliberate host fixtures
therefore leave the baseline only through a shared role or recipe, or a size named
for their component in the `spacing` export. Otherwise they remain recorded debt.
Ordinary labels, controls, state colors and dialog surfaces remain shared design
work. Prune resolved baseline entries.

Tokens also cannot enforce validation timing, save-state terminology or separation
of selected values from defaults. Those require application-state tests. Finally,
source adoption, installed package pins and served component bytes are separate
checks: retain all three alongside the reactor and smoke evidence. By decision, CED's
baseline keeps the field library's two section heights, which its divider sets as it
is dragged. No stylesheet can name a value that exists only at runtime, so both stay
as recorded debt.

#### Cross-consumer token audit (2026-10-23)

The local audit found no new source-adoption violations or rendered-contract drift
in the eight modern frontends. `cedarcli check design-tokens --strict --all --json`
passed across those frontends and the MCP session page: 853 source files, 105
existing findings, no stale allowances, missing token references or unused tokens.
The eight modern consumers pin `0.1.0-dev.20261021.c0dd06d3`. Their installed
Sass, compiled assets and icon files match the central checkout byte for byte,
including installations whose package version labels are older reactor labels.

| Consumer | Existing source findings | Passing browser checks |
| --- | ---: | ---: |
| CED / CEFD | 2 | 83 |
| CEE / CEF | 33 | 8 |
| CETP | 14 | 12 |
| Workspace | 18 | 125 |
| OpenView | 6 | 26 |
| Monitoring | 31 | 40 |
| Bridging | 1 | 10 |
| Template Designer host | 0 | 11 |
| MCP session page | 0 | Not run |

All **315 browser checks passed**, including registered surfaces at 1440px and
375px, CED authoring under host overrides and its default-value surface with real
CEF. The runs used the existing `surfaces.spec` suites, plus CED's
`shared-surfaces.spec`; no screenshot or allowance was updated. CED, CETP,
Workspace and Monitoring test outputs were rebuilt. This is computed-style and
fixture evidence, not a production audit, a complete pixel-baseline run or a
whole-stack smoke run. Legacy AngularJS Template Editor remains outside these
adoption and rendered-contract gates.

The findings distinguish existing local values from new drift. CED's two are the
runtime-resized library sections retained by decision. CEE keeps comfortable-mode
Material sizing/outline values, a local time-picker line height and other geometry;
CETP keeps its host-derived selection tint, local line heights, a 22px constraint
action height and 0.4 disabled opacity. Workspace and the other applications also
retain layout or categorical-color debt. Comparing recorded source allowances
with the end of 2026-10-04 found no increases in the eight modern frontends; CED
fell from 23 to 2 and the Template Designer host from 1 to 0. These counts do not
justify substituting same-valued tokens with different meanings or changing
approved geometry.

The audit also exposed limits in the evidence:

- Monitoring's old local `dist` failed 20 checks for a retired monospace font and
  two for an outdated health-check fixture state. Rebuilding current source made
  all 40 pass without a source change. A passing source scan cannot certify an
  arbitrary existing build directory.
- The original adoption report counted only contract `debt`, omitting
  `scaleDebt`. The report now counts both and shows their breakdown: two CETP
  selection-tint allowances and five Monitoring categorical-color/toast
  allowances. The retained audit JSON predates this reporting correction; browser
  enforcement and the registries are unchanged.
- The audit found Monitoring and Bridging browser suites missing from the central
  token workflow and reactor verification. Both now install and run those suites
  against built output, as their own CI already did. A new build precedes the
  browser checks so an old local distribution cannot stand in for current source.
- The MCP manifest is nine token commits behind, but all three vendored
  stylesheets match current compiled bytes. This is version lag without observed
  stylesheet drift. `check components --all --strict` separately reports the
  Template Designer host's CED and CETP pins one commit behind, both for a model
  library pin update; that is not a token-style difference.

The follow-up fixes passed both exact verification recipes in isolated repository
copies: dependency installation, unit tests, fresh application builds and all 191
Monitoring / 42 Bridging browser tests. The strict adoption check still passes and
now reports the seven recorded color allowances. Checker, inventory, isolation,
cache-invalidation and diagnostic-retention regressions pass. These targeted runs
do not constitute a full frontend reactor or a GitHub Actions run.

Local raw evidence is retained under
`$CEDAR_HOME/.cedar/audits/2026-10-23-design-tokens/`: `summary.json`,
`source-adoption.json`, `component-freshness.txt`, build logs and browser logs,
including both Monitoring runs. Source styling, shared values, package pins and
baselines were unchanged by this audit.

#### Cross-consumer token re-audit (2026-11-10)

The re-audit found no new source-adoption violations or rendered-contract drift after
the frontend splits. The strict adoption gate scanned **872 source files** across
the eight modern frontends and the MCP session page. It found 103 existing source
allowances, no stale allowances, no missing or unknown token references, and no
unused or single-reader tokens. Against the retained October 23 report, no consumer
added a source allowance; CETP and OpenView each removed one. The current surface
registries contain 166 entries, including 152 rendered contracts, with seven unchanged
scale allowances: two CETP selection tints and five Monitoring categorical colors
and toast colors.

| Consumer | Existing source findings | Passing browser checks |
| --- | ---: | ---: |
| CED / CEFD | 2 | 83 |
| CEE / CEF | 33 | 8 |
| CETP | 13 | 19 |
| Workspace | 18 | 125 |
| OpenView | 5 | 32 |
| Monitoring | 31 | 42 |
| Bridging | 1 | 10 |
| Template Designer host | 0 | 11 |
| MCP session page | 0 | Not run |

All **330 browser checks passed without retries**, at desktop and 375px widths,
including CED's nested authoring surfaces, real CEF default-value rendering, host
overrides, and the registered text, disabled-state, motion and focus checks. The
central package's **151 tests passed**. CED, CETP, Workspace, OpenView, Monitoring
and Bridging test outputs were rebuilt; the Template Designer host was restaged.
CEE's existing test bundle passed its source/configuration/dependency freshness
check before use. The successful runs used the pinned Node 24.22.1. Initial sandbox
attempts could not launch local servers or Chromium and are retained separately;
they were execution restrictions, not style verdicts.

All eight modern consumers pin `0.1.0-dev.20261109.a4da5115`. Their installed Sass,
compiled token assets, fonts and icon registry match the current central package
byte for byte, even where an installed package retains an older version label.
The MCP manifest is 19 token commits behind, but its three vendored stylesheets
also match current compiled bytes. The separate `check components --all` reports
24 of 24 comparisons current; this is its configured inventory, not verification
of every deployed stylesheet.

The remaining source allowances include CEE's Material sizing and local line
heights, CETP's local sizing and selection tint, Monitoring's categorical colors,
and application-specific layout. CED's two runtime-resized library sections remain
by decision. These findings do not authorize changing approved presentation or
substituting a token with a different semantic role merely because its value matches.
Legacy AngularJS remains outside the adoption and rendered-contract gates. This
audit is local source, package and computed-style evidence; it is not a production
visual audit, the full screenshot suites, or whole-stack smoke.

Evidence, source revisions, package comparisons, exact commands and build/browser
logs are retained under `$CEDAR_HOME/.cedar/audits/2026-11-10-design-tokens/`.
No application source, token values, dependency pins or baselines changed.

<a id="token-debt-review"></a>

#### Token debt review (2026-11-10)

The incremental review is complete: all 13 presentation decisions are implemented.
The strict gate retains 59 reviewed source allowances: CEE/CEF 21, CED/CEFD 2,
CETP 3, Workspace 13, OpenView 5, Monitoring 14 and Bridging 1; the Template
Designer host and MCP session page have none. These retain approved component
sizes, layout/brand/chart geometry, local stacking and CED's runtime-resized
sections. They must not borrow unrelated roles simply to reduce the count.
The formerly seven rendered-color allowances are selector-scoped recipe contracts:
CETP's host-derived tints and Monitoring's opt-in categories and copy feedback are
compared with their owning Sass recipes, including host overrides. An unrelated
element cannot reuse their allowance, and an unexercised selector fails. Remaining
literal rendered allowances fail when no longer exercised by the fixture. The
global vocabulary remains 54 CSS tokens.

The first appearance-preserving cleanup reduced source allowances from 103 to 81. It
uses focus recipes for focused segmented controls, a dashed variant of the selection
outline for eligible drop targets, shared default-control sizing and compact padding,
and an occurrence-action size derived from that action's existing icon and inset.
Relative text lines derive their ratio from the corresponding text and line roles;
they retain inherited-font scaling. CETP now passes hierarchy depth to the finite
indentation recipe instead of calculating padding in its templates. No token is
reassigned to a different semantic category, and the 54-token vocabulary is unchanged.

| Consumer | Source allowances before | Source allowances remaining |
| --- | ---: | ---: |
| CEE / CEF | 33 | 25 |
| CED / CEFD | 2 | 2 |
| CETP | 13 | 6 |
| Workspace | 18 | 14 |
| OpenView | 5 | 5 |
| Monitoring | 31 | 28 |
| Bridging | 1 | 1 |
| Template Designer host and MCP session page | 0 | 0 |

That first pass left 81 findings with an explicit disposition: 32 needed a presentation
decision before substitution; 47 are component layout, content/brand geometry,
alignment or local stacking with no matching shared role; and two are CED's
runtime-resized library sections. These are review categories, not new baseline
exemptions. The seven rendered-color allowances remain unchanged. The approved
presentation contracts are recorded below; local geometry must not be disguised
as a control, spacing or icon role to reduce a count.

Compiling the 28 stylesheets containing recorded source debt and the affected
property-tree stylesheet produces identical compressed CSS in 27 of the 29.
The only differences are the hierarchy-padding declarations added to the
two CETP stylesheets. All other substitutions preserve emitted values, selectors
and declaration order, including public host overrides. The hierarchy browser
checks verify indentation before and after expansion and pagination at 16px and
10px document roots with a 16px component font override.

Verification passed: the strict adoption gate, all 156 token-package tests, package
formatting, and `cedarcli test frontends --jobs 3 --workers 12`. The reactor built
the edited local package and supplied it to every consumer. Its existing CEE,
CETP, Workspace and CED screenshot gates passed without baseline changes, alongside
the browser, integration and unit gates. The initial reactor attempt stopped at
visual gates because Docker Desktop was not running; starting Docker and repeating
the command completed verification. No runtime was activated or restarted, and
this check-only run does not claim whole-stack smoke or deployment.

The verified token artifact is
`68fd9f4035904d5e43bc96c4aaea0661d2a8f47230bd376add3ff52d352ec5f1`.
The complete source/dependency/artifact record is
`$CEDAR_HOME/.reactor/builds/502d0b7a9ef3f5ee7682538d5eee2d4bf19ccfe2d346b0b1d4b3e6d76b0e8e66.json`.

Local evidence is under `$CEDAR_HOME/.cedar/audits/2026-11-10-token-debt/`:
`before-adoption.json`, `after-adoption.json`, `changes.json`, `remaining-debt.json`,
the before/after compiled stylesheets and verification logs. `remaining-debt.json`
gives every remaining declaration its location and disposition. Only resolved
source allowances were pruned; no rendered allowance or screenshot was refreshed.

#### Comfortable-control contract (2026-11-10)

CEE and CEF retain the optional 48px comfortable profile. Its Material fields use
the shared resting control outline, `control-border-default`, with the existing
`--cedar-control-border` host override. Hover, focus and validation colors retain
their independent Material states. The 36px default and 32px authoring profiles
are unchanged. The comfortable height is an intentional control-profile value;
it does not authorize reusing a control role for headers or paginators.

The approved outline change removes the black-outline allowance: CEE has 24 source
allowances and the estate has 80. Build, lint, type checking and strict token adoption
passed. The containerized browser/visual suite passed 1,608 checks with 104 existing
skips, including empty and populated comfortable CEE/CEF controls, inherited border
overrides, focus and invalid states at desktop and narrow widths. No screenshot
baseline was changed. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-cee-comfortable-outline/`.

#### Clock text contract (2026-11-10)

CEE and CEF clock digits and colons use the shared 21px body line in comfortable
and default density, and the 18px authoring line in authoring density. Compact and
authoring colons follow the same `--cedar-control-line-height` host override as the
digits. The control boxes remain 48px, 36px and 32px respectively; clock widths,
font sizes, AM/PM action sizes, precision and formatting are unchanged.

The two local 22px line-height occurrences are removed from the baseline: CEE has
22 source allowances and the estate has 78. Build, lint, type checking and strict
adoption passed. The full browser/visual run passed 1,618 checks and reported two
expected screenshot differences confined to clock colons, with 104 existing skips.
The desktop and narrow nested-form images were reviewed and refreshed, then both
checks passed again without updating snapshots. The added CEE/CEF cases cover all
three densities, empty and populated clocks, AM/PM sizes and inherited overrides.
Evidence is under `$CEDAR_HOME/.cedar/audits/2026-11-10-cee-clock/`.

#### Expansion-panel body text (2026-11-10)

CEE's expansion-panel bodies use the existing shared 21px body line. Nested field
labels remain 14px; panel headings retain their 24px text line and 48px header
height. Editable control dimensions are independent of this body line. The
approved extra space is one pixel per inherited line: the small nested fixture
grows by 3px, and the large nested page by 138px. In the narrow comfortable
read-only case, wrapped specification boxes also grow by 2–4px and the large
page grows by 230px. These are accepted presentation changes, not regressions
to compensate with smaller margins or other token categories.

CEE has 21 source allowances and the estate has 77. Build, lint, type checking
and strict adoption passed. All 24 measured combinations of fixture, width,
density and read-only state match the approved preview exactly. The full
browser/visual run passed 1,614 checks with six expected nested-form screenshot
differences and 104 existing skips. The six reviewed baselines were refreshed;
all six checks then passed again without snapshot updates. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-cee-panels/`.

#### CEE chip and pagination label contract (2026-11-10)

Occurrence chips retain their 26px height and 12px type, with their label line
moving from Material's 20px to the shared compact 18px line. Template page chips
retain their 32px height and 14px type, with a shared body line of 21px instead of
20px. Occurrence-range text uses the shared 18px line instead of 20px. The 32px
occurrence actions, pagination bars, arrow sizes and responsive alignment keep
their existing geometry. Component geometry stays explicitly owned by CEE; it
does not borrow row, icon or control tokens solely because a number matches.

The full browser/visual gate passed 1,624 checks with 104 existing skips and no
baseline changes. All 18 measured combinations of pager kind, width and density
match the approved preview exactly. Checks cover read-only and editable paging,
including selecting an occurrence on the second page. Build, lint, type checking
and strict token adoption pass. The source allowance counts remain 21 for CEE
and 77 estate-wide: this decision overrides previously implicit Material text
defaults and explicitly retains the component sizes. CEE's pending token design
review is closed; its retained geometry remains visible in the adoption baseline.
Evidence is under `$CEDAR_HOME/.cedar/audits/2026-11-10-cee-chips/`.

#### CETP constraint action target (2026-11-10)

The constraint remove button uses `spacing.$target-size-minimum` for its minimum
height. Its target is now 24×24px instead of 24×22px; the 20px glyph, text, colors
and 24px width are unchanged. Short rows grow from 28px to 29px to accommodate
the target, compact cell insets and table rule. Wrapped and expanded rows keep
their existing height. All 18 measured combinations of width, host font and
expansion state match the approved preview exactly.

Build, lint, type checking and strict token adoption pass. The browser suite
passed 185 checks; its old 28px row assertion was updated to the approved 29px,
and that check passed on rerun. All four container screenshot checks passed
without baseline changes. The rebuilt bundles are byte-identical before and
after the assertion update. One resolved source allowance was pruned, leaving
five in CETP and 76 estate-wide. Other target-size findings in the accessibility
roadmap concern different controls and remain open. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-cetp-target/`.

#### CETP expanded detail text (2026-11-10)

The constraint details use `patterns.relative-text-line` for their body text.
The shared 21px body line divided by the 14px body font gives a unitless 1.5,
replacing the local 1.35. A host's 16px font therefore gets a 24px line and a
20px font gets a 30px line. Font sizes, content, icons, targets and collapsed
row geometry stay unchanged. In the reviewed sample, the expanded row grows
by about 6px in a wide host and 70px at 375px before the responsive detail
layout described below is applied.

Build, lint, type checking and strict token adoption pass. All 186 browser
checks and four container screenshot checks pass without baseline changes.
All 18 measured combinations of width, host font and expansion state match
the approved preview exactly. Removing the resolved line-height allowance
leaves four in CETP and 75 estate-wide. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-cetp-body-line/`.

#### CETP responsive constraint details (2026-11-10)

Each expanded constraint's detail container follows its cell width. At 14em
or narrower, labels stack above their values and use the existing shared
spacing between groups. Wider cells retain the two-column layout. The em
threshold follows host font size; it is component layout, not a borrowed
control or spacing token. Text, icons, 24px action targets, table columns and
the existing scroll region retain their contracts.

At a 375px viewport with the default font, the reviewed identifier gains
width from about 20px to 121px and the expanded row shrinks from 901px to
432px. At the same width with a 20px Georgia host font, the row shrinks from
2,782px to 666px. Default 540px and wide layouts are unchanged. All 24 measured
cases match the approved preview exactly. Browser checks cover English and
Hungarian labels, font overrides and returning from narrow to wide layouts.

Build, lint, type checking and strict token adoption pass. All 188 browser
checks and four container screenshot checks pass without baseline changes.
Source allowances remain four in CETP and 75 estate-wide. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-cetp-narrow-implementation/`.

#### CETP host-derived surface roles (2026-11-10)

Selected states retain the existing 12% host-primary blend over white through
`patterns.selection-tint`. Search-match marks and matched-name chips use
`search-match-tint`; hovered tree actions use `action-hover-tint`; the property
release-history panel uses `term-picker-release-panel-tint`. These independently
owned recipes currently emit the same blend. They do not alias selection or
borrow the fixed `surface-selected` role. CETP's private surface properties
keep the roles separate through its shadow tree. Default teal, purple and blue
host palettes retain their rendered colors and geometry.

The package is `0.1.0-dev.20261110.c8930a66`, published to the development
registry with all nine declared token consumer pins updated. Existing compiled
stylesheets, fonts, icons and other package assets are byte-identical to the
previous package; the additions are opt-in Sass functions and documentation.
The active local reactor and its served bundles were preserved.

The shared package's 157 tests, CETP lint/type checks, strict estate adoption,
all 189 CETP browser checks against the published package, and all four container
screenshot checks pass. No visual baseline changed. The browser gate checks
both host-palette preservation and independent selection, search-match, hover
and panel roles. A preliminary tree-accessibility timeout passed on rerun and
in the final complete suite. One source allowance was pruned, leaving three
in CETP and 74 estate-wide. The two rendered tint allowances record the approved
host-derived colors, which intentionally differ from the fixed shared surface.
Evidence is under `$CEDAR_HOME/.cedar/audits/2026-11-10-cetp-tint/`.

#### Workspace drag-selection overlay (2026-11-10)

The drag rectangle uses `patterns.drag-selection-tint`: 13% of the host primary
over transparency. It is an independent overlay role, not an alias for an opaque
selected surface. Workspace retains the 1px primary outline, rectangle geometry,
pointer behavior and selection interaction. Content remains readable beneath it.

The token package is `0.1.0-dev.20261110.9e8d8c2e`, published to the development
registry with all nine declared consumer pins updated. Its compiled stylesheets,
fonts, icons and other assets are unchanged; only the package version, opt-in Sass
recipe and documentation differ. The active reactor's served bundles are preserved.

The shared package's 157 tests, Workspace lint/build, strict estate adoption and
all 18 targeted Chromium/WebKit selection checks pass. The published-package build
emits byte-identical Workspace CSS, and its drag screenshot matches the approved
preview byte for byte. No visual baseline changed. Removing the resolved allowance
leaves 13 in Workspace and 73 estate-wide. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-workspace-selection-implementation/`.

#### Monitoring category and masked-secret roles (2026-11-10)

The opt-in central `monitoring` Sass module owns HTTP method colors, request/Cypher
trace text and bars, and masked secret text independently. Their defaults preserve
Monitoring's existing palette. PUT/PATCH and DELETE no longer borrow warning and
error roles; GET and request spans no longer borrow the primary-action role.
Equal purple defaults for POST and Cypher text are independent roles. Dedicated
`--cedar-monitor-*` overrides can change one category without changing another.
The 54-token global vocabulary is unchanged. The four rendered categorical-color
allowances identify these approved opt-in defaults rather than unowned literals.

The central package's 157 tests and all 211 Monitoring browser checks pass; one
lazy-route check required the isolated build's own metadata before its successful
rerun. Method, trace and secret screenshots are byte-identical to the reviewed
preview. Build and strict adoption pass. All nine development pins follow the
published package. Five source allowances were removed, leaving 23 in Monitoring
and 68 estate-wide. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-monitoring-tokens/category/`.

#### Monitoring copy-confirmation colors (2026-11-10)

`monitoring.copy-toast-colors` preserves the copy toast's dark surface and white
text with dedicated, independent overrides. Copying still triggers the toast;
ordinary screens have no toast and the existing 1.5-second dismissal remains.
Repeated radius and weight declarations in the log stylesheet are grouped under
their original selectors, keeping the stylesheet at 9.68 kB within its unchanged
10 kB error budget. The default screenshots remain byte-identical at 1440px and
375px, including fresh logs, copy feedback, methods, traces and masked values.

The 157 central tests, 42 rendered surface checks, two role checks and both
presentation walkthroughs pass. The clock test installs its timers before Angular
initialization so dismissal is deterministic. Build and strict adoption pass;
the published package and all nine pins are committed separately from the source
change. Two source allowances were removed, leaving 21 in Monitoring and 66
estate-wide. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-monitoring-tokens/toast/`.

#### Monitoring informational emphasis (2026-11-10)

`monitoring.state-opacity` owns five independent roles: active filter removal
(0.55), unreachable services (0.6), unavailable build data (0.6), empty values
(0.6), and count notes (0.75). Each has its own optional override; none borrows
disabled-control opacity. Filter removal remains enabled and reaches full opacity
on hover. Ordinary, populated, empty and unavailable views keep their presentation.

All measurements and 22 state screenshots at 1440px and 375px are identical to
the pre-change build. The 157 central tests, 42 surface checks, three role checks,
build and strict adoption pass. The log stylesheet remains within its unchanged
10 kB error budget. The published package is followed by all nine development
pins. Five source allowances were removed, leaving 16 in Monitoring and 61
estate-wide. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-monitoring-tokens/emphasis/`.

#### Monitoring shared text lines (2026-11-10)

Environment matrix cells use the shared body ratio: their 14px text has a 21px
line instead of 18.2px. Drift-tooltip prose uses the shared small-text ratio:
12px text has an 18px line instead of 17.4px. Both ratios follow inherited font
size. Text, font sizes, widths, wrapping and horizontal scrolling are preserved.
At both 1440px and 375px, the sample matrix grows from 446.5px to 455.5px and the
tooltip from 77.5625px to 80px. The 18 unaffected state screenshots are identical.

All 213 Monitoring browser checks pass against the published token package
`0.1.0-dev.20261110.a17fffab`, along with the 157 central tests, build and strict
estate adoption. The package's existing compiled stylesheets, icons, fonts and
other assets are unchanged; only its manifest, README and new opt-in Monitoring
module differ from the preceding Workspace package. All nine consumer pins are
pushed. No visual baseline was changed or runtime deployed. Two resolved source
allowances were removed, leaving 14 in Monitoring and 59 estate-wide. No design
decision remains from this review. Evidence is under
`$CEDAR_HOME/.cedar/audits/2026-11-10-monitoring-tokens/text/`.

## Immutable model and cache verification (2026-12-10)

The immutable TypeScript core and consumer migrations were verified from the working trees in
frontend graph `721f59ff5cd3d7fad0b344ab32a72c8306ca63b4e461b9785d2028d653fbd4a0`.
The exact packages are model `cfba1b557a40`, CEE `f82d230f615c`, CED `b720664cfaa9` and
CETP `f1b4e1f903c5`; full hashes and source identities are retained under
`$CEDAR_HOME/.cedar/reports/immutable-core-20261210/`. No registry pins or visual baselines changed.

The model gate passed 14,595 tests plus declarations, package consumers, Java defaults, shared-corpus
JSON/YAML concordance and browser checks. The offline production snapshot audit passed all 302,441
artifact verdict comparisons, with no validator-accepted read, render or cross-library YAML failures.
Its exact model package is the one deployed by the reactor. The subsequent Java 3.0.6-SNAPSHOT
rollover changed only the artifact/validation libraries' POM versions relative to the audited Java
implementations. The complete current Java build passed before the local services and Keycloak
listener were refreshed.

The frontend reactor passed the component/consumer gates, all three CEE framework demos, local
deployment, served-byte verification and whole-stack smoke. Smoke evidence is
`ops/e2e/reports/smoke-gate/4ceae4a8f41189ac.json`; the completed frontend command is recorded in
`.cedar/build-reports/frontend-runs/20261210T202645Z-f42b01d6.json` under `CEDAR_HOME`.

After the reactor finished, five sequential alternating baseline/candidate pairs per scenario
measured the exact pre-change optimized bundles against the deployed candidates. Both 5-field and
100-field fixtures ran cold and warm under the constrained profile, using Node 24.22.1. All 80
samples completed; all 24 readiness, blocking-time and CLS assessments were within the existing
advisory tolerances, with no inconclusive rows or retries of measured comparisons.

| 100-field scenario | Baseline readiness median (ms) | Immutable readiness median (ms) | Paired median increase (ms) |
|---|---:|---:|---:|
| CEE cold | 4260.0 | 4282.8 | 23.7 |
| CEE warm | 500.9 | 509.5 | 11.2 |
| CED cold | 3495.4 | 3544.7 | 50.6 |
| CED warm | 633.6 | 638.2 | 2.5 |

The largest paired blocking-time increase was 29 ms (CED cold); CLS was unchanged in every row.
The measurements preserve the recent gains within the existing tolerances rather than claiming
zero overhead. Reports, sample metrics, screenshots and frozen inputs are in `performance-cee/`
and `performance-ced/` beneath the evidence directory. The two earlier Node preflight refusals
produced no measurements and are retained separately.

The optional automatic UI capture is not a completed independent UI review. Its packet is
`.cedar/reports/ui-review/automatic/20261210T201017Z-721f59ff` under `CEDAR_HOME`.
Designer, Field Designer, Workspace and OpenView retain the preceding capture's automatic findings;
OpenView also retains the same six configuration errors. Metadata Editor reaches two additional
states and reports 15 target-size groups alongside the five existing Keycloak findings. Several
affected controls retain their dimensions but move under the sticky warning region at different
scroll positions and authority-warning responses. No findings were waived. The capture comparison
is retained in `ui-capture-comparison.json`; fixture isolation, accessibility, target-size assessment
and the ineffective OpenView configuration remain in the frontend roadmap.

## Metadata Editor scroll-pane target-size resolution (2026-12-10)

All 15 grouped axe `target-size` findings (20 occurrences) in
`.cedar/reports/ui-review/automatic/20261210T201017Z-721f59ff/metadata-editor/capture.json` — and
the four `RRID`/`PubMed` groups seen in `20261210T081005Z-27dcd8c7` — were reproduced live and
traced to controls scrolling partway beneath the full-width sticky `<summary>` in `.metadata-issues`
(`y = 69..106px` at 1440px, `y = 121..158px` at 375px). No control was undersized: the CEE logo is
211 × 40px, header toolbar buttons 30 × 30px, choice-clear 28 × 28px, authority open/clear buttons
36 × 36px, and the `rich-term-cleared-375` findings (`#mat-input-13` and `button[_ngcontent-*]`)
identify `spinbutton "Number"` (a 21px `<input>` centered inside a clickable 36px
`.mat-mdc-text-field-wrapper`) and `app-cedar-input-numeric`'s 36 × 36px `Clear` button. The 23px
shift between `27dcd8c7` and `721f59ff` came solely from whether `NIH grant identifier` rendered
its 23px inline authority-not-found warning, not from a layout regression.

With design agreement, `cedar-workspace` commit `fb273d05` converts `cedar-metadata-page` to a
full-viewport flex column with `.metadata-toolbar` and `.metadata-issues` fixed above a dedicated
`.metadata-scroll` (`overflow-y: auto`) pane matching the Designer host, and replaces `PinBelow`
with `RevealFocus` so keyboard focus inside CEE's shadow root reveals the full enclosing
`.mat-mdc-text-field-wrapper` (preserving the top focus outline on 21px native inputs). Ordinary
warning-free editing screens and all visual baselines remain unchanged; when errors or warnings are
present, `.metadata-issues` sits flush beneath `.metadata-toolbar` above the scrolling form.

Verification and retained evidence (`$CEDAR_HOME/.cedar/reports/metadata-target-size-20261210/`):

- `cedar-workspace` passed lint, 81 Angular unit test files + 115 Node tool tests, design-token
  preflight (0 new gated), visual baselines, and all 2,797 cross-browser Playwright cases
  (Chromium, Firefox, WebKit), including new regressions for scroll-pane target-size isolation at
  1440px and 375px and full-wrapper shadow-root focus reveal.
- `npm --prefix "$CEDAR_HOME/cedar-development/ops/e2e" run smoke:metadata-targets`
  (`smoke-metadata-targets/results.json`) passed all 32 states across Chromium and touch WebKit at
  1440px and 375px with **0 `target-size` findings**, zero runtime or cleanup errors, verified
  full-wrapper focus reveal on `spinbutton "Number"`, `app-cedar-input-numeric` `Clear`, and
  `Open the DOI page`, and verified click-to-focus inside the 36px numeric wrapper padding.
- Diagnostic Metadata Editor UI-review recapture (`ui-review-metadata-editor/capture.json`,
  282/299 states, zero runtime/cleanup errors) reports **0 `target-size` groups** (down from 15
  groups / 20 occurrences), leaving only the five unrelated Keycloak sign-in findings. Rendered
  screenshots of ordinary editing and warning screens (`occurrences-0-1440.png`,
  `save-warning-1440.png`, `warning-expanded-1440.png`, `rich-term-cleared-375.png`) were inspected
  directly, and the original captures (`20261210T081005Z-27dcd8c7`, `20261210T201017Z-721f59ff`) and
  review records under `ui-review-board/` remain intact.

## Paired standalone performance checks

`cedarcli test frontend-performance-paired` compares prebuilt standalone CEE/CED JavaScript bundles, or two staged
Template Designer `app/` directories with `--component designer`, without backend services, Keycloak, accounts or repository fixtures.
The command does not build, deploy or publish anything. Use the normal reactor/CI production output;
never pass a development-server bundle. Finish builds and other tests before measurement.

```bash
cedarcli test frontend-performance-paired --component cee \
  --baseline /path/to/before/cedar-embeddable-editor.js \
  --candidate /path/to/after/cedar-embeddable-editor.js \
  --output /path/to/new-report --samples 5
# Use --component ced with the standalone cedar-embeddable-designer.js bundle.
```

The runner freezes and hashes both inputs, uses the same fixed 5/100-field fixtures and
readiness/editing checks as the full-stack suite, and records browser, Node, machine, suite
and artifact identities. Five sequential pairs alternate baseline/candidate order and rotate
fixture order. Each version has a fresh browser context, cold then warm cache, with the
constrained profile (4× CPU, 1.6 Mbit/s down, 150 ms latency). The static HTTPS server uses
gzip and browser caching without Playwright routing. Unknown hostnames fail DNS; unexpected
origins are failures. There are no backend writes or cleanup credentials.

Missing assets, failed requests, duplicate script requests, pending requests at the observation
cutoff, broken rendering/editing, uncaught errors or incomplete coverage fail the command.
Reports contain all attempts; failed samples cannot improve a median. Existing output directories
are refused. `report.json`, `summary.md` and screenshots are retained; the local directory also
keeps frozen inputs. CI uploads only reports/screenshots, not ephemeral TLS keys.

The lab pins its temporary certificate's public key in Chromium. Merely allowing certificate
errors in a Playwright context is insufficient: Chromium does not write those responses to its
HTTP cache, so a warm navigation may download the component again when the renderer's memory
cache does not survive. This produced a 3.75-second component download in every warm large-host
candidate sample of Designer run `46238924405`, while its baseline reused the bundle. The lab
test now closes the cold page and opens a new one before checking the warm script's cache hit and
zero transferred bytes; it fails with the previous certificate-error behavior. An unrelated
certificate still fails. Historical reports retain their actual transfer counts; compare those
before treating an older warm result as a rendering regression. The fixed reference artifacts and
timing budgets are unchanged. See Chromium's
[HTTP-cache certificate handling](https://chromium.googlesource.com/chromium/src/net/+/39d75d5f2f9d1df0f9ed2d18ec0ac081e8dc747a/http/http_cache_transaction.cc).

Designer host `222fd583` passed all 48 paired rows on the first attempt in
[run 46246981073](https://github.com/metadatacenter/cedar-template-designer/actions/runs/46246981073),
with no inconclusive rows. CED `f45584c9` avoids JavaScript name-sizing measurements where native
field sizing is available; model library `ca464bc` avoids per-character URI separator checks and
ASCII transport allocations without changing validation verdicts. The 100-field warm equivalent
CEF row improved by a paired 183.5 ms against the push base and remained within tolerance against
the unchanged fixed reference (181.7 ms, about 6.2%). Host warm CLS was 0.0002 at both document
sizes. Budgets and reference artifacts were unchanged. Reports are retained under
`$CEDAR_HOME/.cedar/reports/designer-ci-followup/identifier-ci/`.

The model change passed 12,655 tests and the offline production snapshot: Java and TypeScript
agreed on all 302,441 validation verdicts, with no YAML round-trip failures for validator-accepted
artifacts. The 15 accepted
artifacts not read by both libraries exactly match the previous audit's findings. The audit is
retained under the same follow-up directory in `identifier-snapshot/`. The broader local reactor
has separate Workspace browser failures tracked in the frontend roadmap; this CI result does not
claim a completed local redeployment or whole-stack smoke.

A timing regression requires the median paired increase to exceed both 10% and 100 ms for
readiness, or both 15% and 50 ms for blocking time over 50 ms. A CLS regression is an increase
above 0.02. Fewer than five pairs, missing metrics or median absolute deviation above the
tolerance produce an explicit inconclusive assessment. In CI, a complete but inconclusive
comparison gets one further full paired run. Both attempts are retained, with the second
selected; persistent noise stays explicitly inconclusive. Broken loading or incomplete coverage
never retries into a pass. A clear regression does not rerun to seek a faster result.

Some of these rules are budgets that fail the CI comparison, and the rest are advisory. A
comparison has two points: the pull-request or push base, and the fixed reference.
`ops/e2e/frontend-perf/budgets.mjs` lists the budgeted metrics for each component at each point:

| Component | Budgeted against the base | Budgeted against the fixed reference |
|---|---|---|
| CEE | readiness, blocking time, CLS | readiness, blocking time, CLS |
| CED | readiness, blocking time, CLS | readiness, blocking time, CLS |
| Designer and equivalent CEF | readiness | readiness |

A regression in a budgeted metric fails the job with an error annotation. Any other regression is
a warning, and an inconclusive row never fails the job. Load and measurement failures always fail
it. The local `cedarcli test frontend-performance-paired` command and the daily calibration
measure without budgets.

These budgets were set on 2026-11-27 from the hosted readiness review's first cohorts, 14 daily
identical-input controls per component. On the worst day of that window, no CEE or CED increase
used more than 42% of its threshold, and Designer readiness used 55%. Designer blocking time
used 87% of its threshold, so ordinary noise could fail an unchanged pull request. Designer CLS
remains advisory while the shipped Designer still carries the warm-load shift that the CED
zero-width fix removes. Review both once the Designer's component pin carries that fix and a
further 14 daily controls exist.

Identical-input controls measure noise, not the distance between a current build and the fixed
reference. CED's comparison against the reference was advisory until 2026-12-07, because CED had
become slower than its 2026-11-08 reference on warm loads of the large document. In 8 of the 11
pushes up to 2026-11-27, readiness rose 150 to 250 ms against limits of 145 to 220 ms, and
blocking time also exceeded its limit in 8. CED's large-template validation and rendering work of
2026-12-06 removed that slowdown. In the five pushes from `8d330401` to `ac527acb`, every reference
row stayed within tolerance: warm large-document readiness ran 79 to 171 ms faster than the
reference and cold readiness 315 to 560 ms faster. The comparison now blocks. CEE's budgeted
rows stayed below 70% of their limits against both points in its last 8 pushes. The Designer
inherited the CED slowdown through its component pin, and its readiness against the reference
recovers only when that pin carries the CED fix.

This measures standalone rendering, not sign-in, production latency, host integration, field
INP or Lighthouse TBT. Bare CED uses fallback summaries; it cannot substitute for the
Designer-equivalent CED+CEF measurement. The existing raw/gzip build budgets remain enforced
independently. Run the full-stack suite below for authenticated hosts and real APIs.

The Designer selection measures both the real host and the equivalent bare page with its
exact shared CEE/CEF/CETP/CED bundle. Both wait for every real CEF summary. Only copied runtime
configuration and the session boundary change; the shipped host JS/CSS/markup and components
remain byte-identical. Fixed HTTP API responses have real deployment-shaped resource origins,
ETags, CORS and no-store caching. Unknown API reads and every write are refused. This excludes
real SSO/API latency; it must not be compared as an application speedup against the full-stack
Designer results. Normal-load checks require recovery controls to remain absent and deferred
RDF/compatibility-validator code to remain unloaded.

The equivalent page's cross-origin fonts now receive CORS headers from the lab server. The
2026-11-07 equivalent-page measurements below predate this correction: font requests failed and
fallback fonts could render. Their within-fixture comparisons remain recorded, but they are not
font-equivalent comparisons with Designer. Host and standalone CEE/CED measurements are
unaffected. Use fresh pairs with this lab for equivalent-renderer comparisons.

A corrected control on 2026-11-08 completed 80/80 Designer/equivalent measurements, with both
inputs pointing to the same staged app. All loading, editing and normal-screen checks passed;
all paired results were within advisory tolerances. Constrained warm medians were approximately
0.62/1.40 s for the equivalent 5/100-field pages and 1.02/1.79 s for the fixture-backed Designer.
These validate the new benchmark and do not represent an optimization to product code.

The CEE and CED `Test` workflows and Designer's `Build and package` workflow call the pinned reusable
`.github/workflows/frontend-performance-paired.yml`. Pull requests compare their base SHA
with the tested merge candidate; pushes compare the previous branch head with the candidate.
The existing candidate build artifact is reused. The comparison also builds the fixed source
reference in `ops/e2e/frontend-perf/references.json`, so small regressions cannot disappear by
merging them one at a time. The reference never advances automatically: changing it requires
an explicit reviewed source change and matching harness-pin updates. Byte-identical reference
and PR-base outputs share measurements while both source revisions remain recorded.

A rebuild of an old commit installs the packages its locks name, and Nexus deletes development
packages a few days after publishing them. Two inputs are therefore read from published packages
by `ops/e2e/frontend-perf/published-bundle.mjs` rather than rebuilt. A base that carries a release
version, as `main` does on a CEE or CED release pull request, is measured from the bundle npmjs
serves for that version. A reference listed under `published` in `references.json` is measured
from the release whose code its commit carries. The CEE reference is the commit that advanced CEE
after release 2.0.33, so it is read from `cedar-embeddable-editor@2.0.33`. The CED and Designer
references install only packages `npm-cedar-releases` retains, and are still built from source.
The calibration workflow reads its control the same way. All
comparison builds/installations finish before Chromium starts. Both versions are measured
sequentially on the same Ubuntu 24.04 runner with the harness lockfile's Chromium.
No performance job runs inside the development reactor, and no package pins are rewritten.

Loading failures fail the CI job; CEE dev publication also waits for that job. Timing/CLS
warnings and inconclusive assessments appear in the job summary and workflow annotations.
Reports, every retry and screenshots are retained for 30 days. `comparison.json` records the
selected attempts and source references; each attempt retains its complete `report.json`. A baseline that cannot build is a setup
failure, never a passing comparison. To update the harness, update both the reusable-workflow
SHA and its `harness-ref` input together. The release-tooling CI tests measurement/failure
semantics without a CEDAR stack on Linux and macOS.

The initial local control check on 2026-11-08 ran 40 measurements for CEE and 40 for CED,
comparing each production bundle with itself. All loads and editing checks passed; every
paired readiness/blocking/CLS result was within its advisory tolerance. CEE's bundle SHA-256
was `ae1034b229734c180136573898c06c40f05ea1d6e8776ebda1aaa43d909ab485` and CED's was
`cf5f6442c5dd5720f88a0c5f03343f1a6bdfd0fe679a92372d8f6771b6147731`.
This validates the comparison machinery, not a speed improvement or a Linux CI budget.

The daily `Frontend performance calibration` workflow runs at 02:17 UTC on GitHub-hosted
Ubuntu 24.04 runners. It pins the validated harness and source references, builds each input
once, then compares identical bytes for standalone CEE, standalone CED and Designer/equivalent
CEF. Each control retains every observation, including noisy results, without retrying. Reports
and screenshots are retained for 30 days. The workflow must exist on the default branch,
`main`, for GitHub's schedule to run; its identical file also lives on `develop` so release
integration does not lose it. The pinned harness checkout keeps default-branch scheduling
independent of the release source tree.

Collect at least 14 distinct daily controls per stable platform/browser/suite/artifact cohort
before reviewing hard timing limits. Inspect paired differences, noise, false warnings and
host integration results together; a passing control alone does not approve a budget. Keep
reviewed limits and reference updates explicit, with retained evidence. Browser, Node, platform
or harness changes start a new cohort rather than silently mixing distributions.

The runner's CPU model does not start a new cohort. GitHub-hosted Ubuntu 24.04 jobs land on at
least seven CPU models, so a cohort keyed on CPU took a share of the days for each and none reached
14 dates in 20 days of runs. A control measures its baseline and candidate on one machine, and the
paired changes stay small across models even though absolute readiness does not: warm loads of the
large Designer document ranged from 7.0 to 9.1 s across CPUs in November 2026, while each day's
median paired change stayed within 200 ms. Each control still records its CPU, and the review
reports false warnings, inconclusive rows and the largest paired readiness change per CPU, so noise
confined to one runner type stays visible.

### Hosted readiness review and notifications

`Frontend performance readiness review` runs entirely on GitHub-hosted Ubuntu runners after
calibration or full-stack measurement workflows complete, daily at 05:47 UTC as a fallback, and on manual dispatch. Its
workflow lives identically on `main` and `develop` and checks out a pinned, tested review
implementation. It never executes downloaded artifact contents as code. Updating the implementation
requires updating that pin on both branches, keeping release integration consistent.

The review counts one earliest complete successful control per UTC date, separately for each
component and comparable platform, browser, Node, suite, reference artifact and measurement
settings. Failed/missing/expired reports, incomplete coverage and duplicate same-day runs cannot
inflate the count. Noisy successful controls count and remain in the review. CEE, CED and Designer/
equivalent CEF can reach readiness independently; full-stack results are reviewed separately
from these paired component controls.

After 14 dates, a fixed rolling window of the latest 14 daily controls is assessed for readiness,
blocking and CLS. It reports paired median changes, ranges, median absolute deviation, baseline
ranges, false warnings and inconclusive rows. Zero false warnings and zero inconclusive rows in
that window support reviewing the existing provisional thresholds; otherwise the result needs
investigation and collection continues. This is a conservative automated screen, not a statistical
guarantee, human approval or automatic activation of timing gates.

The first eligible cohort opens a GitHub issue assigned to and mentioning `@martinjoconnor`.
Subsequent newly eligible or newly stable cohorts comment on that issue once per milestone;
daily unchanged results do not send duplicate issue notifications. GitHub delivers those through
the account's notification settings. The issue includes the assessment and links to source runs.
Every run also has a job summary and machine-readable `review.json`.

`performance-calibration-history` retains compact measurement reports, exact cohort identities,
source run/artifact IDs and canonical source-report digests for 90 days. Each successful default-
branch review restores the prior archive and carries it forward, preserving collected evidence
beyond raw reports' 30-day retention. Download/API failures fail the review instead of pretending
there is no history. If the review itself stops for longer than artifact retention, missing evidence
must be collected again. Repository code, package pins and gate settings are never modified by the
review. The earlier app-based review is superseded by this hosted workflow.

`full-stack-performance-history` separately retains complete hosted full-stack reports and carries
its archive forward on each successful default-branch review. A usable day requires all 340 samples
(17 scenarios × two profiles × cold/warm × five repetitions), successful setup and verified fixture
cleanup. Train images, standalone package sources, CLI/deployment tooling, suite, CPU, browser, Node
and resource limits define a cohort; newly generated runtime configuration does not split it.
The earliest complete run per UTC day counts, including slow observations. After 14 comparable
dates, the review notifies the same GitHub issue that full-stack variability is ready for human
review. Per-scenario daily medians, ranges, within-run and between-day median absolute deviations
are retained in `full-stack-review.json`. These daily measurements are unpaired: they do not
establish a false-positive rate or automatically approve timing thresholds.

## Reporting-only performance suite

`cedarcli test frontend-performance` runs a separate performance laboratory, outside the local
frontend reactor and whole-stack smoke. The hosted train also invokes it with verified deployment
inputs and one normal-profile repetition for blocking fresh-stack page/loading acceptance; see
[train acceptance](BUILD-RUNBOOK.md#create-a-train). No timing budget fails either use.
A broken page, failed/pending asset request, duplicate script request, unexpected external
origin, unavailable account or failed fixture cleanup does produce a nonzero exit and an explicitly
incomplete report; failed measurements never enter medians.
Browser operations have a 90-second availability timeout, and sign-in setup has 60 seconds.
Workspace and Bridging landing pages must keep the standalone editor deferred. Designer and
the equivalent CED+CEF page must keep RDF and compatibility validation code deferred. These
loading contracts cover every modern scenario in the full-stack sweep; they do not impose
machine-dependent timing budgets. The old equivalent-page font CORS defect is fixed by the
shared lab server and now fails the suite if it returns. Chromium marks successful HTTP 204
iframe responses as canceled; these no-content responses are accepted, while interrupted
asset downloads still fail. A 2026-11-08 verification covered all 17 modern scenarios with
normal/constrained profiles and cold/warm loads: 68/68 passed, with no setup or cleanup errors.
This one-repetition run verifies coverage and loading contracts, not timing budgets.

Use the pinned Node version and a running local `.orgx` backend/Keycloak stack. Run it while
builds, smoke tests and other benchmarks are idle. It neither restarts nor redeploys the stack.

```bash
cedarcli test frontend-performance --plan
cedarcli test frontend-performance --check
cedarcli test frontend-performance --samples 5
# A shorter investigation of the standalone components:
cedarcli test frontend-performance --samples 3 --scenarios cee-standalone-small,cee-standalone-large,ced-standalone-small,ced-standalone-large
```

### Hosted full-stack measurements

`Full-stack frontend performance` runs daily at **03:17 UTC** and on manual dispatch. Its
identical workflow lives on `main` (required for GitHub scheduling) and `develop`, with a pinned
harness checkout independent of release source changes. It provisions a fresh Ubuntu 24.04
GitHub-hosted runner and runs all modern scenarios against real Docker-hosted CEDAR APIs and
Keycloak. It consumes the completed immutable train `2.9.33-dev.20261107.2016`; image digests and
standalone CEE/CED/term-picker tarball hashes are verified before measuring. The train’s resource
image omitted its fresh-database
bootstrap admin-tool JAR; CI mounts the matching train JAR read-only, verifies its pinned SHA-256,
and records that dependency separately. New image builds fail if that JAR is missing or corrupt.
CI also mounts the corrected Designer entrypoint from the pinned Docker tooling: it verifies
the published page inventory and only generates runtime configuration, without recompiling UI
assets. The train image’s older entrypoint attempted a build without the source lockfile. Both
bootstrap additions are recorded as calibration inputs; train image tags remain unchanged.
This is a fixed calibration baseline, not a moving develop build. Updating the train or pinned
tooling intentionally starts a new comparable cohort.

The job generates private ephemeral datastore/service credentials and a fresh read-only monitoring
identity, uses only synthetic fixtures, and contacts no production CEDAR deployment. It uses the
existing Nexus image credentials to pull published images. No self-hosted runner, workstation
session, local monitoring account or open application is needed. Fixed text-field scenarios need
no production terminology corpus and do not benchmark external BioPortal searches.

Published application assets are copied from the verified containers into the existing HTTPS
performance lab, with real SSO/API calls still reaching the isolated stack. Standalone bundles come
from the same train's verified npm completion record. `--deployment-manifest` selects these inputs
without a local reactor build; the default developer command continues to use local sources.
All resource ceilings, source identities, image digests, browser/Node versions and machine metadata
are recorded. OpenView, Monitoring and Bridging in this train compile the production domain into
one environment literal rather than reading the container's domain setting. The lab verifies the
captured bytes first, changes only that literal to `.orgx` in its copy, and records before/after
hashes. Chromium blocks production `.org` hostnames before authentication; this DNS guard preserves
HTTP caching, unlike request interception. Java services have 512 MiB heaps / 768 MiB limits,
OpenSearch and Neo4j 512 MiB heaps / 1536 MiB limits, and Keycloak a 512 MiB heap / 1024 MiB limit.
These are CI fixture settings, not production sizing guidance. Shared hosted hardware can be
noisy; timings stay reporting-only.

Reports, CSV, screenshots and immutable input evidence are retained as `full-stack-performance`
for 90 days, sanitized service diagnostics for 14 days. The readiness review archives compact
measurements beyond individual artifact retention. The job stops its stack even after failures;
GitHub disposes of the runner and its temporary volumes. Broken pages, loading contracts and
fixture cleanup still fail the job; timing values alone do not.

Manual dispatch accepts five repetitions for calibration or one for a coverage check. A single-
repetition run has 68 samples and never counts toward the 14-day full-stack review.

The [initial hosted baseline](https://github.com/metadatacenter/cedar-development/actions/runs/42497465804)
on 2026-11-08 passed all 340 samples with verified fixture cleanup. Its
[automatic review](https://github.com/metadatacenter/cedar-development/actions/runs/42499993039)
retained the evidence as the first comparable daily run. Hosted and workstation measurements are
separate cohorts; their timings are not a before/after comparison.

The fixed baseline's executable inputs are retained in place under narrow Nexus cleanup
exceptions: all 27 images of this exact train, its three standalone CEE/CED/term-picker packages,
and its matching admin-tool component. Their URLs and bytes remain unchanged, preserving the
existing calibration cohort. Both the seven-day and thirty-day policies exclude these inputs;
the same exceptions retain the fixed isolated CEE control's exact model and design-token
dependencies. The isolated CED and Designer controls already resolve their internal dependencies
from the retained npm registry.
Downloads alone do not extend ordinary artifact retention. The reviewed policy changes and
server-side preview evidence are in [frontend-performance-retention.json](testing/frontend-performance-retention.json).
That record names the former three-day policies. Their replacements, `cedar_docker_7day_prerelease_purge`,
`cedar_maven_7day_snapshot_purge` and `cedar_npm_7day_prerelease_purge`, carry the same exemption
patterns.
The previews simulated all artifact ages and proved that every other cleanup selection remained
unchanged. Retire these exceptions explicitly when this baseline is no longer needed; do not
remove them merely because individual reports have been archived. A future baseline requires
equivalent input retention before it begins collecting comparable daily runs.

### Optional workstation scheduling

The unattended sweep uses hosted CI; the former workstation LaunchAgent is removed. The local
CLI remains available for explicitly requested workstation investigations. If deliberately
installed again, its sweep runs at **03:30 Europe/Madrid**, with DST handled
explicitly. Install or inspect it through the CLI:

```bash
cedarcli test frontend-performance-schedule --install
cedarcli test frontend-performance-schedule --status
cedarcli test frontend-performance-schedule --check
# Stop future scheduled runs:
cedarcli test frontend-performance-schedule --remove
```

The macOS user LaunchAgent checks hourly at minute 30 but runs measurements only during the
03:30–03:39 Madrid window. It does not wake the machine or catch up outside that window.
The user must be logged in and the local stack running. No GitHub self-hosted runner is installed.
`--check` only reports the time/activity decision; it does not measure or modify state.

A sweep needs ten minutes without keyboard/mouse input, other processes using at most 60% of
one logical CPU, the local stack lock available, clean relevant source trees, current component
bytes, the existing private monitoring account, and 10 GiB free disk space. It never stashes,
pulls, deploys, publishes, starts the stack or changes permissions. It performs the normal
isolated production preparation and five repetitions of all 17 modern scenarios (340 loads).
Clean trees are an unattended measurement safeguard, not a prerequisite for development builds.

Activity is checked every 15 seconds, excluding this sweep's own descendants. If work resumes,
activity becomes unreadable or measurements reach 45 minutes, the suite is interrupted gracefully:
preparation stops, Chromium closes and temporary fixtures are deleted and verified. Cleanup
is allowed to finish. An unverified completion or cleanup error blocks later sweeps pending
investigation; do not remove that guard without checking `fixtures.json` against the local stack.

Evidence lives under `.cedar/reports/frontend-performance/scheduled/`: `latest.json` records the
latest decision, `last-run.json` preserves the last started run and its cleanup status, and each
`nightly-*` directory holds the report and `scheduled.json`. Skipped hours cannot erase an
unverified run. `latest.log` records the latest sweep; `launchd.log` records scheduler invocations.
Owned reports are retained for 30 days and their frozen lab files for seven days. Cleanup-failure
evidence is retained for investigation. The LaunchAgent contains no credentials; the existing
mode-0600 monitoring account file is read only into the child process environment.

### Measurement coverage and method

The default covers Workspace's dashboard and metadata editor, Template Designer, OpenView
template pages, Bridging and Monitoring dashboards, the content index, standalone CEE and
CED, and the standalone term picker. Editor pages use fixed 5-field and 100-field text
templates. OpenView's root redirects away, so the suite measures useful artifact pages
instead. No legacy application is opened. The term-picker measurement ends when its empty
search control is usable; external terminology searches and DOI submissions are outside
this baseline. Editing measurements type an answer or change a displayed field label;
they do not save to the server.

The suite copies the staged production Workspace and Template Designer into its report
directory. OpenView, Monitoring, Bridging and Content are built there with their production
configuration and existing dependencies. The only source adjustment in those disposable
copies is the deployment domain, from `.org` to `.orgx`. Standalone components come from the
hash-verified packages selected by `.reactor/runtime.json`. If application sources have
changed since the last development build, refresh them with `cedarcli build frontends`
before measuring. `lab/artifacts.json` records checkout revisions/status, the reactor
selection and SHA-256/size of every served file, plus the measurement-suite files.
In the copied Workspace/Designer `config/version.js`, `cedarDevelopmentMode` is set to false
to select server cache behavior; otherwise native development's per-navigation URL cache
busting would invalidate the warm measurement. These lab-only adjustments are recorded.

A Chromium-private host mapping serves those files over an isolated loopback HTTPS/HTTP/1.1 server;
normal local APIs and SSO still go through nginx. HTML uses `no-store`; assets use gzip when
appropriate and a one-hour cache. These are explicit laboratory delivery settings, not a
measurement of production nginx/CDN/TLS latency. Browser request interception is not used,
because it disables the HTTP cache. Sign-in happens before measurement and its credentials
stay in memory. Subsequent silent SSO and redirects count toward page readiness.

Monitoring requires an account with `MONITOR_READ`. The suite never changes roles. To use
an existing authorized local account, provide `CEDAR_PERF_MONITOR_LOGIN` and
`CEDAR_PERF_MONITOR_PASSWORD` in the invocation environment; it gets a separate browser
session. Otherwise Monitoring uses the ordinary test account. A denial is reported as missing
coverage, and the other pages continue. See the backend runbook's read-only Monitor access
procedure before granting access.

The local baseline uses the dedicated `frontend-perf-monitor@test.com` identity with
`normal` plus `monitorViewer`, leaving existing users unchanged. Its generated password is
stored only in `$CEDAR_HOME/.cedar/secrets/frontend-perf-monitor.json` (owner read/write,
mode 0600), with `username` and `password` keys; load those values into the two invocation
environment variables above for subsequent runs. Never commit that file or include its
contents in a report. The local realm required the documented `monitorViewer` role setup;
CEDAR's stored permissions were then updated for this account alone using its existing
permission-expansion/user-service libraries. The added permission was exactly
`permission_monitor_read`, and the protected `/healthcheck/monitor` endpoint returned 200.

Each repetition starts with a fresh browser context and cleared HTTP cache. It measures a
cold navigation, leaves the page, then measures a warm navigation in the same tab. Interaction
measurements follow the warm load only, so retained editing drafts cannot change the next
load's content. Repetitions rotate scenario/profile order and run sequentially. Temporary
local templates live in a dedicated folder and are deleted, with GET verification, at the
end; `fixtures.json` records their identities and cleanup outcome. An interrupt closes the
browser and still attempts cleanup.
Workspace's dashboard opens that controlled two-template folder rather than a test user's
changing home-folder contents.

The default now includes two `ced-integrated-small` / `ced-integrated-large` scenarios
(17 scenarios, 340 samples at five repetitions). These load the exact hash-verified shared
CEE/CEF, term-picker and CED bundle from Designer's staged component manifest, plus its host
fonts, into a minimal standalone page. They do not authenticate or fetch a repository artifact.
Both integrated CED and Designer wait for every real CEF field summary through the components'
shadow roots. Bare `ced-standalone-*` remains unchanged and exercises CED's lightweight fallback
summaries without CEE. Use the integrated comparison to separate host overhead from richer
field rendering; the bare comparison alone cannot establish wrapper cost. Capture a fresh
before/after pair when changing this readiness predicate, rather than mixing earlier timings.

| Profile | CPU | Network |
| --- | --- | --- |
| Normal | No slowdown | No artificial network limits |
| Constrained | 4× slowdown | 1.6 Mbit/s download, 0.75 Mbit/s upload, 150 ms latency |

The CPU multiplier is relative to the recorded machine, not a calibrated phone model.
Reports include browser/Node versions, viewport, machine identity and load samples.
They report median and min–max, rather than estimating population percentiles from five runs.
Readiness/action probes target the fixture's input elements directly. CPU profiling found
that broad accessible-name queries in the original baseline walked all 100 fields and
contributed their own long tasks. Compare optimization results only against a rerun using
the same direct probes; a lower measurement after changing the probe is not an application
speedup. The original baseline below remains historical evidence, including that overhead.

Workspace dashboard readiness also waits for the two fixture templates' action-report responses.
The listing's `aria-busy` clears before that background enrichment finishes, so listing readiness
alone can truncate real requests on a cold deployment. The probe waits for completed Resource
Timing entries, retaining failures for missing, failed or unfinished requests; it does not add a
fixed delay or suppress loading errors. Do not compare this readiness value with the earlier
listing-only probe as an application speed change. The pinned daily calibration harness remains
unchanged and retains its existing cohort.

Outputs default to `.cedar/reports/frontend-performance/<timestamp>/`: `report.html`,
`report.json`, `samples.csv`, first-run screenshots and build/fixture evidence. `--output`
selects an **empty** directory; earlier measurements are never overwritten. JSON retains
per-request transfer/cache/timing information without URL query strings, layout-shift and
long-task entries, and failures. Paint and layout metrics cover the final top-level document
through one second after controls and fonts are ready. CEDAR readiness includes navigation
and any redirects. LCP can describe an early header rather than an editor becoming usable,
so always read it alongside readiness. `blockingOver50Ms` is the sum of long-task duration
beyond 50 ms in that window, **not Lighthouse TBT**. Scripted action completion and observed
Event Timing entries are **not real-user INP** or proof of Core Web Vitals compliance.
The [Web Vitals reference](https://web.dev/articles/vitals) describes the real-user targets
and their 75th-percentile assessment; these five-run laboratory distributions are diagnostic.
In particular, the lab's HTTP/1.1 connection behavior can differ from a production HTTP/2 or
HTTP/3 delivery. Compare identical lab settings, and verify deployment timings separately.

<a id="frontend-performance-baseline"></a>

### Baseline — 2026-11-07

Across two runs, the baseline contains **300 valid samples covering all 15 scenarios**:
two profiles × two cache states × five repetitions per scenario. All temporary templates
and their folders were deleted and GET-verified absent.

The 12:53–13:08 UTC run collected 280 samples for 14 scenarios. Its original report remains
explicitly incomplete (exit 1): the ordinary test account lacked `MONITOR_READ`, and no denial
page was counted as a fast dashboard. The separate **13:29–13:30 UTC Monitoring supplement**
used the authorized dedicated account described above and collected the remaining 20 samples.
It completed with exit 0, no setup/sample failures and no cleanup errors. Original reports
are preserved separately rather than rewriting the first run's coverage or source identity.

Evidence is under `$CEDAR_HOME/.cedar/reports/frontend-performance/baseline-20261107/`:
`report.html`, `report.json`, `samples.csv`, `fixtures.json` and `lab/artifacts.json`.
Measurement code: `cedar-development@10387aaf`; CLI: `cedar-cli@323f7d0`.
The machine was an Apple M4 Max, 16 logical CPUs, 64 GiB RAM, macOS/Darwin 25.6.0,
Chromium 156.0.8078.4 and Node 24.22.1, at 1440×1000. Desktop applications remained running;
a backup process used roughly one CPU before the run. One-minute load was 4.32 at the start
and 3.35 at the end. No other build or test was launched by this suite during measurement.

Monitoring evidence is under
`$CEDAR_HOME/.cedar/reports/frontend-performance/monitoring-20261107/`, with the same report,
CSV, fixture and artifact files. It used the same machine, browser, Node, viewport and
measurement profiles; one-minute load was 2.99 at the start and 3.77 at the end.
Measurement code: `cedar-development@26fd9500`; CLI: `cedar-cli@323f7d0`.
Monitoring source was clean at `e24c81139f55bd399ef451e1b2e0788e2b8f012c`; the served output
inventory SHA-256 is `71318f25d754d6bf55e8f876ab89f375520f787c25195c3ab298f61d29e9884d`.
All 20 Monitoring samples recorded CLS 0. The dashboard screenshot confirms the useful page,
and the protected Monitor endpoint returned 200 for the dedicated account before measurement.

The selected reactor graph was
`3ac338512087a00bed874724072406fe24f705785a0c5ef2f270fce888bd6771`.
Standalone CEE used package `52517b1ad7f885f4ec7cc5e0b89b3e860ff609737ad7db3e9e86afcc649b3d5b`;
standalone CED used `f5580c287bc35e90a65621ebf3069778309e89c49234986b24df55c9ff97e847`.
Workspace's staged reactor input was base `6a43eede` with source digest `cf092c45c6e8`,
and Designer's was base `040db154` with source digest `0b3b2fa6c43b`; both reactor inputs
included uncommitted edits when built. The retained output inventories identify the measured
bytes, and the report separately records checkout heads at capture. Standalone components
remain the self-contained package variants, including their fonts.

**Page readiness, seconds: median (minimum–maximum).** Small means five text fields;
large means 100. These are full navigations to the page, not an in-app route transition.
Readiness includes useful controls and font readiness, with the exact predicate in the report.

| Page | Normal, cold | Normal, warm | Constrained, cold | Constrained, warm |
| --- | --- | --- | --- | --- |
| Workspace dashboard | 0.32 (0.31–0.34) | 0.26 (0.24–0.27) | 3.67 (3.65–3.73) | 2.14 (2.13–2.21) |
| Monitoring dashboard (supplement) | 0.34 (0.34–0.34) | 0.24 (0.22–0.33) | 3.63 (3.62–3.69) | 2.05 (2.05–2.07) |
| Bridging dashboard | 0.24 (0.24–0.24) | 0.24 (0.21–0.24) | 3.21 (3.20–3.23) | 2.03 (2.03–2.04) |
| Content index | 0.04 (0.04–0.04) | 0.04 (0.04–0.04) | 0.38 (0.37–0.39) | 0.22 (0.21–0.22) |
| Standalone term picker | 0.07 (0.07–0.09) | 0.06 (0.05–0.06) | 1.53 (1.50–1.53) | 0.25 (0.23–0.26) |
| Standalone CEE, small | 0.14 (0.14–0.17) | 0.07 (0.07–0.07) | 3.93 (3.92–3.94) | 0.49 (0.48–0.49) |
| Standalone CEE, large | 0.21 (0.21–0.21) | 0.12 (0.12–0.12) | 4.18 (4.16–4.20) | 0.69 (0.66–0.69) |
| Standalone CED, small | 0.17 (0.17–0.21) | 0.12 (0.11–0.12) | 3.38 (3.35–3.40) | 0.61 (0.58–0.62) |
| Standalone CED, large | 0.51 (0.51–0.52) | 0.42 (0.42–0.44) | 4.73 (4.70–4.76) | 1.90 (1.88–1.93) |
| Template Designer, small | 0.94 (0.94–0.96) | 0.84 (0.84–0.86) | 10.23 (10.09–10.24) | 2.75 (2.71–2.77) |
| Template Designer, large | 1.12 (1.09–1.12) | 0.92 (0.91–0.96) | 12.49 (12.32–13.24) | 4.92 (4.86–4.96) |
| Workspace metadata editor, small | 0.87 (0.82–0.91) | 0.34 (0.34–0.37) | 7.85 (7.80–7.88) | 2.53 (2.51–2.54) |
| Workspace metadata editor, large | 0.96 (0.84–0.98) | 0.84 (0.36–0.86) | 8.11 (8.03–8.14) | 3.17 (3.11–3.22) |
| OpenView template, small | 0.19 (0.17–0.26) | 0.09 (0.09–0.24) | 4.88 (4.85–4.89) | 0.52 (0.51–0.53) |
| OpenView template, large | 0.26 (0.24–0.26) | 0.14 (0.14–0.16) | 5.01 (5.00–5.03) | 0.67 (0.63–0.68) |

The original constrained medians identified these costs (historical findings, addressed below):

- **Designer loading/layout:** small/large readiness is 10.23/12.49 s cold and 2.75/4.92 s
  warm. Recorded CLS is 0.884 for both sizes and cache states. The largest shift happens
  before editing, changing a nearly unstyled 1424×55 rectangle at (8,8) into a 1440×1000
  rectangle at (0,0). The host inserts its stylesheet dynamically and imports further
  stylesheets; late styling is a candidate to trace, not a proved sole cause. An early
  header can become LCP while the editor is still loading.
- **Large-form CPU work:** standalone CED records 1,292 ms of long-task time over 50 ms cold
  and 1,005 ms warm; the Designer host records 2,476/2,148 ms. Standalone CEE records
  380/145 ms. These are the explicitly defined observation-window diagnostics, not TBT.
  Warm scripted action medians are 395 ms for typing and blurring the CEE answer, 543 ms
  for the CED label edit, 613 ms for the hosted Designer label edit and 578 ms for the
  Workspace answer sequence. They cover different whole gestures, not comparable INP values.
- **OpenView layout:** the small/large template records CLS 0.097/0.134 in both cold and
  warm constrained loads. Capture the contributing render transitions before choosing a fix.
- **An avoidable Workspace request:** every metadata-editor sample requests
  `/assets/i18n-cee/en.json`, receives 404 and falls back to CEE's built-in English map.
  This also returns 404 on the normally served local Workspace. The failed request takes
  a median 163 ms under the constrained profile; its contribution to the critical path
  needs tracing. The configured prefix should either name a real override or be omitted
  when built-in translations are intended.

The [measured optimization comparison](#frontend-performance-optimizations) records the fixes
and corrected before/after measurements. None of these figures is a production SLA or a field
Core Web Vitals verdict.

<a id="frontend-performance-optimizations"></a>

### Measured optimizations — 2026-11-07

Four changes preserve the existing completed pages and independent standalone CEE/CED use:

- Workspace uses CEE's built-in translations directly, retaining language selection and
  fallback without requesting the nonexistent external map.
- Designer registers its versioned stylesheet in the document head before the body paints,
  fetches independent startup modules concurrently, and shares one versioned core/state/
  translation module graph. It retains the existing shared-editor delivery arrangement.
- CED creates each field's settings controls when first opened, then retains their DOM and
  unfinished input through collapse/reopen. Validation can reveal an unopened panel;
  standalone field-document mode still starts expanded. Card summaries and previews remain.
- OpenView reveals the footer after content or its existing error state is ready. This
  approved change affects loading presentation only; the final footer layout and content
  stay the same, including error pages.

The corrected **before** run, `2026-11-07T13:35:28.456Z` to `2026-11-07T13:47:04.058Z`,
contains 200 valid samples for the ten editor/form scenarios. The **after** run,
`2026-11-07T14:24:25.041Z` to `2026-11-07T14:38:45.993Z`, contains 300 valid samples for all
15 modern scenarios. Both use five repetitions, both profiles, both cache states, the same
machine/browser/viewport and the same direct probes. No build or test ran alongside either
measurement loop. Both runs completed without sample/setup failures or cleanup errors;
temporary fixtures were deleted and GET-verified absent. Legacy pages are excluded.

Evidence directories under `$CEDAR_HOME/.cedar/reports/frontend-performance/` are
`optimization-before-20261107/` and `optimization-after-20261107/`, each containing
`report.html`, `report.json`, `samples.csv`, screenshots and `lab/artifacts.json`.
The measurement-suite inventory is identical:
`41b21f4e255e8a28a4657fb9469165aeddf861cdffaf6cfadbf4efd8f6158801`
(`cedar-development@dcc395cb`; the before capture recorded its then-uncommitted probe change).
For the five unchanged landing/picker pages, the comparison below uses the original baseline
and Monitoring supplement described above: their probes were unchanged by that correction.
Thus those five rows compare separate earlier captures, not the ten-scenario corrected run.
The report files retain every range and request rather than just the medians below.

| Application | Verified and pushed change |
| --- | --- |
| Workspace | `6bcb6757` |
| Standalone CED and its host consumers | `9f3ad3d` |
| Template Designer host | `aa9173a9` |
| OpenView | `101c676` |

The before reactor graph is `3ac338512087a00bed874724072406fe24f705785a0c5ef2f270fce888bd6771`;
the after graph is `5ac9a38f46b3134d7239e4d9b4fcabdb4242b5f226bc0ed38905a0426ada4e02`.
The standalone CED package changed from
`f5580c287bc35e90a65621ebf3069778309e89c49234986b24df55c9ff97e847` to
`90265f601eb3032b83e8db1d77610acd5576733f1fb842fb45abe181238403b5`.
Standalone CEE is byte-for-byte the same package,
`52517b1ad7f885f4ec7cc5e0b89b3e860ff609737ad7db3e9e86afcc649b3d5b`.
The reactor captured the application edits before their commits; its input/output hashes
identify the tested bytes. The after report records the clean committed application heads.

**Constrained page readiness, seconds: before → after medians.**

| Page | Cold | Warm |
| --- | --- | --- |
| Workspace dashboard | 3.67 → 3.65 | 2.14 → 2.15 |
| Monitoring dashboard | 3.63 → 3.62 | 2.05 → 2.05 |
| Bridging dashboard | 3.21 → 3.20 | 2.03 → 2.03 |
| Content index | 0.38 → 0.37 | 0.22 → 0.22 |
| Standalone term picker | 1.53 → 1.52 | 0.25 → 0.25 |
| Standalone CEE, 5 fields | 3.95 → 3.93 | 0.48 → 0.48 |
| Standalone CEE, 100 fields | 4.18 → 4.19 | 0.68 → 0.68 |
| Standalone CED, 5 fields | 3.39 → 3.29 | 0.60 → 0.51 |
| Standalone CED, 100 fields | 4.50 → 3.68 | 1.66 → 0.85 |
| Template Designer, 5 fields | 10.08 → 8.14 | 2.71 → 2.62 |
| Template Designer, 100 fields | 12.40 → 9.33 | 5.00 → 3.80 |
| Workspace editor, 5 fields | 7.83 → 7.82 | 2.52 → 2.52 |
| Workspace editor, 100 fields | 8.10 → 8.03 | 3.17 → 3.15 |
| OpenView, 5 fields | 4.88 → 4.90 | 0.52 → 0.52 |
| OpenView, 100 fields | 5.06 → 5.08 | 0.68 → 0.68 |

**Normal page readiness, seconds: before → after medians.**

| Page | Cold | Warm |
| --- | --- | --- |
| Workspace dashboard | 0.32 → 0.27 | 0.26 → 0.24 |
| Monitoring dashboard | 0.34 → 0.32 | 0.24 → 0.24 |
| Bridging dashboard | 0.24 → 0.24 | 0.24 → 0.21 |
| Content index | 0.04 → 0.04 | 0.04 → 0.04 |
| Standalone term picker | 0.07 → 0.07 | 0.06 → 0.06 |
| Standalone CEE, 5 fields | 0.14 → 0.16 | 0.07 → 0.07 |
| Standalone CEE, 100 fields | 0.21 → 0.21 | 0.12 → 0.12 |
| Standalone CED, 5 fields | 0.17 → 0.16 | 0.11 → 0.09 |
| Standalone CED, 100 fields | 0.46 → 0.26 | 0.37 → 0.17 |
| Template Designer, 5 fields | 0.93 → 0.89 | 0.36 → 0.34 |
| Template Designer, 100 fields | 1.06 → 0.89 | 0.86 → 0.59 |
| Workspace editor, 5 fields | 0.87 → 0.86 | 0.34 → 0.34 |
| Workspace editor, 100 fields | 0.94 → 0.92 | 0.40 → 0.39 |
| OpenView, 5 fields | 0.19 → 0.19 | 0.09 → 0.09 |
| OpenView, 100 fields | 0.24 → 0.24 | 0.14 → 0.14 |

**Constrained large-form CPU observation, milliseconds over 50 ms: median (minimum–maximum).**

| Page | Cold before | Cold after | Warm before | Warm after |
| --- | --- | --- | --- | --- |
| Standalone CEE, 100 fields | 411 (397–505) | 416 (376–619) | 155 (142–219) | 153 (145–272) |
| Standalone CED, 100 fields | 1360 (1353–1411) | 586 (522–764) | 1054 (1026–1132) | 304 (301–431) |
| Template Designer, 100 fields | 2691 (2525–2797) | 1569 (1473–2087) | 2416 (2294–2884) | 1396 (1212–1793) |

**Constrained CLS medians (the cold and warm values agree).**

| Page | Before | After |
| --- | --- | --- |
| Template Designer, 5 fields | 0.884 | 0.013 |
| Template Designer, 100 fields | 0.884 | 0.013 |
| OpenView, 5 fields | 0.097 | 0.000 |
| OpenView, 100 fields | 0.134 | 0.000 |

Large standalone CED warm readiness fell 49%, with 71% less observed long-task time beyond
50 ms. Large hosted Designer readiness fell 25% cold and 24% warm. Its remaining loading and
preview work is still included in these timings. Standalone CEE has no product change;
variation in its timings is a useful
control when interpreting small differences elsewhere. Workspace's improvement is removal
of the failed request, not a demonstrated general load-time speedup.

All 40 after samples for the Workspace editor omit `/assets/i18n-cee/en.json`; there is no
fallback 404. Designer's real-browser gate verifies one request each for its core, state,
i18n module and both language maps. OpenView records zero CLS in all 40 after samples.
Its readiness timings remain broadly comparable; the intended gain is layout stability.

The authoritative frontend reactor passed build/checks, local redeployment, served-bundle
verification and every whole-stack smoke tier. CED passed 14,454 unit tests, 1,137 browser
tests (one existing skip), and all 25 unchanged visual baselines. Designer passed 633 unit
and 404 browser tests; OpenView passed 283 unit and 186 browser tests. Workspace's existing
unit/browser checks passed too. No screenshot baseline was updated. Comparing the ten
before/after performance screenshots found nine pixel-identical images; standalone CED's
small image differed only at ten antialiased border pixels. Manual review also confirmed
the normal forms and footer retain their appearance. Tests cover retained unfinished input,
validation opening a lazy panel, and OpenView's delayed success and failure presentations.

The suite remains reporting-only. These are local laboratory measurements under the stated
network/CPU profiles, not production load times, Lighthouse TBT or real-user INP.

<a id="designer-equivalent-performance"></a>

### Designer startup and equivalent rendering — 2026-11-07

The bare standalone CED page uses fallback summaries; Designer loads real CEF summaries,
CEE preview and the term picker. The `ced-integrated-*` benchmark uses Designer's exact
shared component bundle and fonts without authentication or repository reads. Comparing
this page with Designer separates host startup from richer field rendering. Both wait for
all five or 100 real summaries, so these results use a fresh matched baseline rather than
reusing the earlier Designer readiness measurements.

| Piece | Pushed source |
| --- | --- |
| Equivalent benchmark and large-only authenticated scenario selection | `cedar-development@0fa20014` |
| Component download alongside SSO; authenticated artifact/permission reads alongside profile | `cedar-template-designer@ac958e8a` |
| One bundled host module and stylesheet, including translations, with content-based cache identities | `cedar-template-designer@f9365046` |
| Independent CEE/CEF translation roots, avoiding sibling language broadcasts | `cedar-embeddable-editor@299265b2` |

The startup overlap preserves the authorization boundary: no private API reads before
sign-in, and the designer stays hidden/inert until access is known. Early rejected work is
observed and still reaches the existing error handling. Bundling preserves stylesheet
order, existing hashed font URLs, deferred validation/RDF loading and host interactions.
No tracked registry pin or release version changes are needed for the local reactor.

The language change also fixes a demonstrated embedding defect. In the frozen before bundle,
creating an English CEF followed by a Hungarian CEF changed the English instance to Hungarian
(`en → hu`). The same probe against the after bundle leaves it English (`en → en`), while
the second instance remains Hungarian. Browser tests also cover independent CEE and CEF
instances together. Their public embedding inputs and standalone packaging remain intact.

Evidence under `$CEDAR_HOME/.cedar/reports/frontend-performance/`:

- `designer-equivalent-before-20261107/`: 160 valid samples, eight editor scenarios,
  `2026-11-07T14:52:25.148Z`–`2026-11-07T15:00:31.714Z`.
- `designer-equivalent-after-20261107/`: 340 valid samples, all 17 modern scenarios,
  `2026-11-07T15:29:35.525Z`–`2026-11-07T15:45:14.003Z`.
- `designer-overlap-after-20261107/`: intermediate diagnostic after startup overlap alone;
  18 samples, three repetitions under the constrained profile, with unchanged component
  bytes. Small/large Designer cold medians were 6.61/7.86 seconds. This shorter capture
  isolates that piece but is not the final five-repetition comparison.
- `designer-equivalent-profile-before-20261107/` and
  `designer-equivalent-profile-after-20261107/`: warm CPU profiles and the language-isolation
  probe against the respective frozen bundles; collected outside timing loops.

Both main runs use five repetitions, normal/constrained profiles and cold/warm cache states,
Chromium 156.0.8078.4 on the same Apple M4 Max, 1440×1000 viewport, and identical measurement
suite `0fa20014` (inventory SHA256
`fd9a3b4ab6d51c02d7bf9879a5fdf7c1dbe9e5fe6fbba2e3a173d6f86d1686ba`).
No builds or tests ran during measurement. All samples passed; both runs completed with no
setup failures or cleanup errors, and temporary fixtures were deleted and GET-verified absent.
Reports retain per-sample ranges, requests, source identities and screenshots. Legacy pages
are excluded from this performance suite.

**Constrained readiness, seconds: before → after medians.**

| Page | Cold | Warm |
| --- | --- | --- |
| Standalone CEE, 5 fields | 3.93 → 3.97 | 0.48 → 0.49 |
| Standalone CEE, 100 fields | 4.15 → 4.18 | 0.68 → 0.68 |
| Bare standalone CED, 5 fields | 3.28 → 3.28 | 0.52 → 0.52 |
| Bare standalone CED, 100 fields | 3.62 → 3.63 | 0.85 → 0.84 |
| Equivalent CED with CEF, 5 fields | 4.56 → 4.56 | 0.63 → 0.62 |
| Equivalent CED with CEF, 100 fields | 5.45 → 5.36 | 1.45 → 1.40 |
| Template Designer, 5 fields | 8.13 → 5.54 | 2.63 → 2.14 |
| Template Designer, 100 fields | 9.29 → 6.65 | 3.62 → 3.18 |

**Normal readiness, seconds: before → after medians.**

| Page | Cold | Warm |
| --- | --- | --- |
| Standalone CEE, 5 fields | 0.14 → 0.14 | 0.07 → 0.07 |
| Standalone CEE, 100 fields | 0.21 → 0.21 | 0.12 → 0.12 |
| Bare standalone CED, 5 fields | 0.16 → 0.16 | 0.09 → 0.09 |
| Bare standalone CED, 100 fields | 0.24 → 0.24 | 0.17 → 0.17 |
| Equivalent CED with CEF, 5 fields | 0.21 → 0.21 | 0.12 → 0.12 |
| Equivalent CED with CEF, 100 fields | 0.42 → 0.41 | 0.32 → 0.31 |
| Template Designer, 5 fields | 0.89 → 0.36 | 0.84 → 0.35 |
| Template Designer, 100 fields | 0.91 → 0.57 | 0.84 → 0.55 |

Designer cold readiness fell 32% for five fields and 28% for 100; warm readiness fell 19%
and 12%. Cold requests fell from 46 to 24 (warm 43 to 21). Large cold transfer fell from
832,293 to 805,670 bytes, so eliminating request chains and overlapping work accounts for
more of the gain than the roughly 27 KB transfer reduction. Cold constrained Designer CLS
is now zero; warm CLS remains approximately 0.013.

For 100 fields, constrained observed blocking time beyond 50 ms fell from 1,579 to 1,462 ms
cold and 1,219 to 1,067 ms warm in Designer. Equivalent CED fell from 1,183 to 1,105 ms cold
and 878 to 824 ms warm. The equivalent renderer's readiness change is small and its sample
ranges overlap (warm before 1,433–1,578 ms; after 1,384–1,618 ms); this is not evidence of a
large rendering speedup. Bare CED and standalone CEE remain essentially unchanged. Real CEF
DOM/style construction still costs more than fallback summaries; the host additionally
performs SSO and repository/permission reads. The page is therefore not just a negligible
wrapper around the bare benchmark.

The other nine modern scenarios were rerun as coverage/control measurements. Their after
constrained cold/warm medians, in seconds, are Workspace dashboard 3.71/2.19, Monitoring
3.67/2.05, Bridging 3.20/2.04, content index 0.39/0.22, term picker 1.53/0.25, Workspace editor
5 fields 7.84/2.52 and 100 fields 8.12/3.20, OpenView 5 fields 4.88/0.52 and 100 fields
5.08/0.68. These have no newly captured matched before run in this comparison. All 40
OpenView samples retain zero CLS. All 40 Workspace editor samples omit the missing external
translation request and record no network failures.

The after reactor graph is
`a7e1b8ce31b1685f4746891131fcff6704f5424cec974b12466fe0bf5f9a08f0`, compared with before
`5ac9a38f46b3134d7239e4d9b4fcabdb4242b5f226bc0ed38905a0426ada4e02`.
CEE package SHA256 changed from
`52517b1ad7f885f4ec7cc5e0b89b3e860ff609737ad7db3e9e86afcc649b3d5b` to
`a405e3844f8a25fe3c7cff33384c7a32106c4dd88630a015d157879d34088265`.
Bare CED remains the identical package
`90265f601eb3032b83e8db1d77610acd5576733f1fb842fb45abe181238403b5`.
The report's artifact inventory identifies the host output and shared component bytes too.

The full reactor passed build/checks, all three CEE framework consumer demos, deployment,
served-bundle verification and every whole-stack smoke tier. Designer passed 634 unit and
406 browser tests; CEE passed 1,265 unit, 5,825 domain, 100 coordinator and 1,600 browser/visual
tests (104 existing skips). CED passed 14,454 unit, 1,137 browser tests (one existing skip) and
25 unchanged visual baselines. The benchmark's eight checks passed, including large-only
authenticated selection. No visual baseline was updated. Five of eight matched performance
screenshots are pixel-identical, including both Designer pages and both standalone CEE pages;
the other three CED images differ only at 2, 10 and 14 border pixels by one colour level.
Manual inspection confirms the same completed layout, controls and summaries. Measurements
remain reporting-only local laboratory results, not production timings or real-user INP.

<a id="cef-summary-performance"></a>

### CEF summary initialization — 2026-11-07

`cedar-embeddable-editor@8797a77e` removes a second model read from single-field
initialization. CEF still strictly reads the supplied field, constructs its one-field
template, and retains the canonical JSON source for validation. It passes the already-read
model through the same model-to-component mapper used by ordinary templates, instead of
reading its own serialized wrapper again. Each field still gets its own model, instance,
validation state and translation service. Public embedding inputs, UI, styles and ordinary
standalone CEE template parsing are unchanged.

This is a small initialization saving, not a major page-load reduction. Five paired
repetitions of frozen before/after builds show the following constrained medians:

| 100-field page | Cold readiness, seconds | Warm readiness, seconds |
| --- | --- | --- |
| Standalone CEE | 4.152 → 4.151 | 0.667 → 0.668 |
| Bare standalone CED | 3.617 → 3.619 | 0.835 → 0.835 |
| Equivalent CED with real CEF summaries | 5.385 → 5.321 | 1.402 → 1.364 |
| Template Designer | 6.619 → 6.584 | 3.183 → 3.114 |

Equivalent CED is about 2.7% faster warm, and Designer about 2.2%. All five pairs favor the
optimized path for both pages, cold and warm. Equivalent CED warm savings per pair are
31–83 ms; Designer's are 16–122 ms. Unchanged standalone controls remain stable. These five
observations do not establish population percentiles or production latency.

Observed constrained blocking time beyond 50 ms also falls:

| 100-field page | Cold, milliseconds | Warm, milliseconds |
| --- | --- | --- |
| Equivalent CED with CEF | 1122 → 1067 | 824 → 789 |
| Template Designer | 1447 → 1406 | 1089 → 1017 |

**Why the paired replay matters.** Fresh ordinary before and after runs each completed 160
valid samples: five repetitions of eight editor scenarios, both profiles and cache states.
Other browser activity coincided with the after capture; unchanged bare CED warm readiness
shifted from 0.83 to 1.00 seconds and standalone CEE from 0.67 to 0.77 seconds. Equivalent CED
shifted 1.39 → 1.56 seconds and Designer 3.17 → 3.22 seconds in those separate runs. Those
comparisons cannot isolate this source change. All original samples are retained; none were
removed as outliers.

The supplemental replay alternates the frozen before/after artifact roots within each
scenario/repetition, reverses version order on alternate repetitions, and rotates scenario
order. It uses the existing suite's HTTPS/gzip server, real SSO/backend fixtures, readiness,
font settling, instrumentation and action probes. Every version gets a fresh browser context,
a cold navigation and then a warm navigation. Four large-form scenarios × five pairs × two
versions × two cache states give 80 valid samples. No build, test or second benchmark ran
alongside either ordinary capture or the paired replay. Paired controls settled near their
original baselines. All three runs completed without sample or cleanup errors; temporary
backend fixtures were deleted and GET-verified absent.

Evidence under `$CEDAR_HOME/.cedar/reports/frontend-performance/`:

- `cef-summary-before-20261107/`: 160 samples,
  `2026-11-07T15:52:23.257Z`–`2026-11-07T15:59:51.553Z`.
- `cef-summary-after-20261107/`: 160 samples,
  `2026-11-07T16:17:12.871Z`–`2026-11-07T16:24:54.552Z`.
- `cef-summary-paired-20261107/`: 80 samples,
  `2026-11-07T16:25:20.084Z`–`2026-11-07T16:31:18.082Z`; `report.json`, `report.html`,
  `samples.csv`, version-specific screenshots, full before/after artifact inventories,
  fixture cleanup ledger, and `replay.mjs` retain the paired method and results.
- `cef-summary-profile-before-20261107/`: stylesheet instrumentation and a diagnostic
  alternating eight-pair clone experiment against the previous frozen integrated bundle.
  Cloning a cached `<style>` node did not help: warm medians were 1,086 ms unchanged and
  1,128 ms with cloning in that probe. No stylesheet change was adopted. This probe omits
  the standard font/frame settling and is not directly comparable to readiness above.
- `cef-summary-profile-after-20261107/`: CPU profiles of frozen bare/equivalent CED and a
  language-isolation probe; English stays English after a Hungarian sibling is created.

The ordinary suite inventory remains
`fd9a3b4ab6d51c02d7bf9879a5fdf7c1dbe9e5fe6fbba2e3a173d6f86d1686ba`
(`cedar-development@4f1ab150`). Both ordinary runs use Chromium 156.0.8078.4, the same M4 Max
and 1440×1000 viewport. The paired replay uses that same browser, viewport and constrained
profile. It adds no performance gate and excludes legacy pages.

The reactor graph changes from
`a7e1b8ce31b1685f4746891131fcff6704f5424cec974b12466fe0bf5f9a08f0` to
`405dcf9e20f5cb6e6a379478913afc914f945b2221dc69cb21426f6060965dc2`.
CEE package SHA256 changes from
`a405e3844f8a25fe3c7cff33384c7a32106c4dd88630a015d157879d34088265` to
`2f490c30da8c290a2922ddc1d0aca04ad526288b6e75d4ad524f8b97d6e48d75`.
CED remains the identical package
`90265f601eb3032b83e8db1d77610acd5576733f1fb842fb45abe181238403b5`;
Designer host source remains `f9365046`. The reactor captured the optimized working-tree
sources before their commit; its hashes identify the actual built and measured bytes.

The full reactor passed build/checks, all three CEE framework consumer demos, deployment,
served-bundle verification and whole-stack smoke. CEE passed 1,265 unit, 5,926 domain,
100 coordinator and 1,600 browser/visual tests (104 existing skips). The 101 new domain
cases compare all 25 field kinds in required/optional and editable/read-only modes, including
rendered metadata, instance data, validation reports and source immutability, plus independent
instances sharing a supplied field object. The targeted single-field suite passes 231 tests.
CED passed 14,454 unit, 1,137 browser tests (one existing skip), and 25 unchanged visual
baselines; Designer passed 634 unit and 406 browser tests. No visual baseline was updated.
Six of eight ordinary before/after screenshots are pixel-identical, including both Designer
pages and all four standalone CEE/CED pages. The two equivalent-CED images differ only at 6 and 10
border pixels by one colour level. Manual review confirms the same controls, field summaries,
labels and layout. The retained cost includes real field rendering and stylesheet insertion;
no further stylesheet optimization was established by this investigation.

<a id="accessibility-conformance"></a>

## Accessibility Conformance

Each component's axe gate reports whether axe's rules pass in the states its suite scans. Those
rules settle only part of WCAG, so a passing gate cannot say how accessible a component is. A
conformance report measures that instead. It takes every WCAG 2.2 success criterion at levels A
and AA, 55 in all, and records for each component what evidence settles it.

CED, CEE, the term picker and Workspace were assessed on 2026-10-19, from their source and tests,
and reassessed on 2026-10-20 after three rounds of fixes, at CED `7bf2a79`, CEE `313d7ceb`, the
term picker `8ed2d81` and Workspace `0323655a`. On 2026-10-21 the criteria a fourth round touched
were reassessed at CED `7317f29`, CEE `2c882afa`, the term picker `ef5fac9` and Workspace
`bc2401e8`. On 2026-10-27 the criteria a fifth round touched, 1.4.1 and 1.4.11, were reassessed at
CED `dd034da`, CEE `fed2441c`, the term picker `1c4a4e9` and Workspace `69d64fe9`. On 2026-10-28
1.4.11 was reassessed twice more, after a sixth and a seventh round, last at CED `0bb2eb7`, CEE
`1461488f`, the term picker `ee2d479` and Workspace `eaa99ea2`. On 2026-11-04 the criteria an
eighth round touched, 1.4.1, 2.2.1 and 2.5.8 in CEE and 2.4.3 in Workspace, were reassessed at CEE
`d394026f` and Workspace `c6cb1227`. On 2026-11-09 the criteria a ninth round touched, 2.1.1 and
2.5.7 in CED and 4.1.3 in Workspace, were reassessed at CED `46977b0` and Workspace `720bd319`.
Later that day the term picker's 2.1.1 and 4.1.2 were reassessed after a tenth round, at the term
picker `20d1523`, CED's 2.4.3 and 2.4.7 after an eleventh, at CED `c9f410d`, and CEE's 3.1.2 after a twelfth, at
CEE `63d13ee2`. On 2026-11-11 the criteria a thirteenth round touched were reassessed at CED
`cb5d44a`, CEE `0e6f0eb8`, the term picker `45a5e22` and Workspace `b4afc4c4`. The assessment
read code and tests. Nobody ran a screen reader, and only the
English text was judged, not the Hungarian translations. Reflow and text spacing are measured by each suite's layout check. The reduced-viewport
check is a proxy for zoom, not evidence of native browser zoom; the 2026-11-12 reassessment below
corrects that distinction.

A criterion counts as met only when every part of it is evidenced. Three kinds of evidence count:

- an automated gate that passes in CI;
- a spec that asserts the behaviour;
- a review of all the source the criterion concerns, used only where source can settle it, such as
  the absence of time limits, flashing or an orientation lock.

Each criterion takes one of six statuses:

- **Met:** every part is evidenced.
- **Partial:** some parts are evidenced, and the rest need a test or a person.
- **Fails:** the component has a known failure, whether a gate exception, a roadmap finding or a
  defect the assessment found.
- **Unverified:** nothing in the tests or the source settles it.
- **Host:** the criterion belongs to the page that embeds the component, such as its title, its
  language or its sign-in.
- **N/A:** the component has none of the content the criterion governs, such as audio or links.

### Scores

A component's score is the share of the criteria that apply to it which are met. Host and N/A
criteria do not apply.

| Component | Met | Partial | Fails | Unverified | Host or N/A | Score |
| --- | --- | --- | --- | --- | --- | --- |
| CED | 25 | 14 | 0 | 0 | 16 | 25 of 39, 64% |
| CEE | 28 | 13 | 1 | 5 | 8 | 28 of 47, 60% |
| Term picker | 27 | 12 | 0 | 0 | 16 | 27 of 39, 69% |
| Workspace | 30 | 17 | 0 | 0 | 8 | 30 of 47, 64% |

CEE's five Unverified criteria are media-content checks. The 2026-11-12 source review establishes
that 1.3.5 fails when a form collects covered personal information; it does not establish the
quality or availability of a particular video's captions or alternatives. The review below records
that distinction and the author/host responsibilities.

On 2026-10-19 the four scored 41%, 34%, 51% and 43%, with 39 failures between them. The first round
of fixes cut the failures to 26. Most of the criteria it touched moved from Fails to Partial rather
than to Met, because a criterion is met only when every part of it is evidenced. The second and
third rounds moved more to Met, but the failures stood at 27 after them, because the layout check
and the wider scans found new ones as fast as others were fixed. The fourth round moved CED's 1.4.13
from Fails to Met and Workspace's 3.1.2 from Partial to Met. CEE's wider layout check then found
long read-only values cut short at 200% zoom and under text spacing, and CED was found to leave
focus on a hidden control, so the failures stood at 29. The fifth round darkened the shared control
outline to 3.2:1 and gave every state that a tint alone had marked a second cue. That moved 1.4.11
in all four components, and 1.4.1 in CED, the term picker and Workspace, from Fails to Partial
rather than to Met, because no test covers every boundary and every use of colour. CEE's 1.4.1
still fails on its warnings, which differ from errors only by colour. The sixth round added a check
of every field boundary as the browser draws it. A white field keeps its fill under its border, so
on a panel its outline was drawn over white and seen against the panel, at 2.99:1, in CED's
settings and the term picker's constraint details. The term picker's depth field also drew its
border in the rule colour, at 1.24:1. The outline darkened to 0.45 and the depth field took it, so
every boundary now measures at least 3:1 as drawn. A seventh round measured icons, focus indicators
and selection marks as drawn too. It found that a selected CED field card showed no focus ring, that
CEE's current page chip was marked by a tint alone, and that the term picker drew its tree's twists
and its close button white on white. With each fixed, 1.4.11 moved from Partial to Met in all four
components. The failures stood at 22 after it. An eighth round marked every CEE warning with the
word Warning, gave CEE's link-out icon a 4px gap and kept its cleared and reverted notices until
the next edit. In Workspace it asked before removing access and closed menus when focus leaves
them. That moved CEE's 1.4.1 from Fails to Partial, its 2.2.1 and 2.5.8 from Fails to Met, and
Workspace's 2.4.3 from Fails to Partial. Workspace's 3.3.4 stays Partial, because no assessment
has covered its other irreversible actions. The failures stood at 18 after it. A ninth round gave
CED's sidebar divider a keyboard route, and Workspace's metadata review panel was removed with
metadata reconciliation. No status moved. CED's 2.1.1 still fails on the sidebar's field list and
its narrow layouts, and its 2.5.7 on the moves that need a drag or the arrow keys. Workspace's 4.1.3
stays Partial. A tenth round made the term picker's result tabs one Tab stop, moved between by the
arrow keys and Home and End, and made the result list the shown tab's panel. No status moved there
either. The term picker's 2.1.1 stays Partial, and its 4.1.2 still fails on its result rows. An eleventh
round stopped CED leaving focus on insertion actions nobody could see. An Escape that hides them now
moves focus to the card below, and an action used from the keyboard keeps them shown. That moved CED's
2.4.7 from Fails to Partial, and its 2.4.3 stays Partial. The failures stood at 17 after it. A
twelfth round named each of CEE's boxes, and the group a read-only term is drawn as, from a hidden
element that marks the field's label with the template's language, so the box keeps its value's
language and the label is read in the template's. That moved CEE's 3.1.2 from Partial to Met. The
failures stood at 17 after it, and each needed a visible change.

A thirteenth round made each of those changes, as agreed on 2026-11-10. Every layout check now
passes with no recorded exception, which moved 1.4.4 and 1.4.10 in CED, CEE and the term picker,
and 1.4.12 in CEE and Workspace, from Fails to Met. Every target now measures at least 24px, or
has a larger equivalent target, which moved 2.5.8 in CED and the term picker from Fails to Met.
CED's reordering and resizing take single clicks, which moved its 2.5.7 from Fails to Met. The
keyboard now reaches CED's sidebar field list and its narrow Overview, CEE's element marks and
Workspace's Save during validation, which moved 2.1.1 in those three from Fails to Partial. The
term picker's results became a list of rows whose names are buttons, and CED's child-picker
results a grid, which moved the picker's 1.3.1 and 4.1.2 and CED's 4.1.2 from Fails to Partial.
Workspace's listing became a grid whose rows state their selection, and a repeated notice is
announced again, but its 1.3.1, 4.1.2 and 4.1.3 stay Partial, because no screen reader has
confirmed them. No criterion failed in that thirteenth-round assessment. The later input-purpose
review below records a known failure in CEE when personal-information fields apply.

The gates now scan hover and focus states, open menus, overlays and dialogs, and they settle each
of axe's undecided contrast and target-size results by measurement, so an undecided result nobody
has measured fails the gate. Each suite also runs `layout-resilience.spec`, which imports one
shared checker the design-token package generates for every frontend and tests against fixture
pages that must fail: reflow at 320 CSS pixels, a 640 by 400 viewport as a proxy for 200% zoom, WCAG's text
spacing at 1280 pixels, the contrast of every placeholder, and the contrast of every field boundary,
icon, focus indicator and selection mark against what it is drawn on. OpenView, Bridging,
Monitoring and the Template Designer host run the same axe gate and layout check over their own
pages; their full criterion assessment appears below. A finding that needs a visible change is recorded in the
spec as a named exception, and an exception that stops occurring fails it. The design-token adoption
check refuses an exception the base revision does not record, whether a list entry, an axe rule
switched off or a template accessibility lint rule disabled, so the recorded exceptions can only
shrink.

### CEE Media and Input-Purpose Review

The 2026-11-12 review covers the current CEE/CEF source and public embedding contract, excluding
legacy code. It resolves what the code establishes without treating a stubbed external player as
content verification. Five media criteria remain Unverified; 1.3.5 moves from Unverified to Fails
for forms collecting the current user's covered personal information. No Met count rises from this
review. Inherited host failures are the same component limitation, not three additional defects.

| Criterion | Evidence in the current implementation | Verdict and remaining verification |
| --- | --- | --- |
| 1.2.1 Audio-only and Video-only (Prerecorded) | Static rich text can carry an adjacent transcript or link. The default sanitizer does not admit native audio/video markup. A YouTube field can still contain audio-only or silent video. | Unverified: review the actual media and the completeness of its alternative. |
| 1.2.2 Captions (Prerecorded) | The standard YouTube iframe is retained; CEE does not provide caption tracks, validate them or retain supplied player query parameters. | Unverified: check that accurate synchronized captions are available in the deployed player. |
| 1.2.3 Audio Description or Media Alternative (Prerecorded) | Adjacent descriptive text or a link can be authored, and an already described video can be embedded. | Unverified: assess whether the alternative conveys the whole presentation, including relevant visual information. |
| 1.2.4 Captions (Live) | The video-ID parser accepts `/live/` URLs; live synchronized content is supported in principle. | Unverified, not N/A: verify live captions for each live use. |
| 1.2.5 Audio Description (Prerecorded) | CEE can embed a video with description in its soundtrack; it exposes no separate description-track contract or content check. | Unverified: listen to the actual soundtrack or identified described version. A transcript alone does not meet this AA criterion. |
| 1.3.5 Identify Input Purpose | Text, email and phone templates set `autocomplete="off"`. The public config and runtime config schema provide no purpose mapping; the text-input harness enforces the off attribute. | Fails when covered user-information fields apply. An explicit declaration must distinguish the current user from another person before purpose tokens can be rendered. |

Source evidence in `cedar-embeddable-editor`: `cedar-static-youtube.component.ts/html`,
`youtube-video-id.ts`, `template-markup-policy.ts`, `cee-public-api.ts`, `config-reader.ts`,
`config-validation.ts`, the `cedar-input-text/email/phone` templates, and
`harness/test/text-inputs.spec.ts`. The YouTube case in
`visual/tests/cross-browser-smoke.spec.ts` intercepts the iframe with a blank document: its title,
URL and sizing assertions cannot establish captions, audio descriptions or the real player's
keyboard operation. The field description renders as ordinary text below the iframe.
`trustTemplateRichText: true` bypasses the default sanitizer and expands the host's review scope.

The [CEE README](https://github.com/metadatacenter/cedar-embeddable-editor/blob/develop/README.md#accessibility-responsibilities)
gives the author checklist. The distinctions follow W3C's
[Identify Input Purpose](https://www.w3.org/WAI/WCAG22/Understanding/identify-input-purpose.html) and
[Audio Description](https://www.w3.org/WAI/WCAG22/Understanding/audio-description-prerecorded.html)
guidance. YouTube's [player parameters](https://developers.google.com/youtube/player_parameters)
describe available player controls; they do not establish that an individual video has the required
tracks. A future media assessment must record the actual video, language, alternatives, player and
review outcome before any of these five ratings can become Met.

### Browser Coverage and Native Zoom

Every modern frontend runs dedicated accessibility and layout projects in Chromium, Firefox and
WebKit. Focus and keyboard specs join those projects where the repository has them; pixel
baselines stay in their original projects. CI, the frontend reactor and the design-token consumer
gate install the required engines. The shared layout checker itself runs its 70 regression fixtures
in all three engines (210 passing tests), including shadow-root hit testing and controls covered by
overlays. A browser-specific undecided axe result still needs a reviewed, measured explanation;
this does not waive a violation or lower a contrast threshold.

The expanded browser inventory adds **3,824 project cases**: CEE 598, CED 512, term picker 212,
Workspace 448, OpenView 392, Bridging 370, Monitoring 626 and Template Designer host 666. The
application suites total 9,895 cases, with the shared checker's 210 regressions counted separately.
These are test executions across configured projects, not distinct WCAG criteria or defects.

Keyboard-order fixtures use explicit host-boundary markers where Playwright cannot reliably Tab
out to browser chrome and back. They verify application control order and modal behavior; they do
not claim to verify the browser toolbar. The Firefox limitation was also reproduced on plain HTML
and is tracked in [Playwright issue 39268](https://github.com/microsoft/playwright/issues/39268).
Native Firefox scroll containers remain reachable while the tests compare application controls.

The broader gates exposed and drove fixes to term-picker placeholder contrast, Material menu
focus contrast, CEE clock/version/property glyph clipping, CED identity clipping, Firefox modal
navigation and native-dialog Escape handling, narrow Monitoring rebuild tables, Bridging notice scroll alignment, repeated Workspace
save announcements, and the Designer host's nested-route module startup in WebKit. The header
line boxes retain the existing logo, text, gap and width; rendered checks verify the alignment.
No new UI controls or browser-failure waivers were introduced.

The 2026-11-12 full frontend reactor passed, including the three framework consumer demos,
local deployment, served-component verification and every whole-stack smoke tier. The deployed
build graph is `03865aa0a6082fcfbb74841dd8ab32c4305eca0a422419e1b458c0564eb19e2b`;
smoke covers 41 sources with digest `f2a766f073e924a7`. This records the tested working-tree
sources and artifacts, not release/train eligibility for a later committed head. The eight updated
designer visual baselines differ only in the header identity's 72px-wide text area; every pixel
outside it is unchanged, and all 25 visual cases pass.

**Resize Text (1.4.4) is Partial in all eight scorecards.** A 640×400 viewport does not enlarge
text and does not prove browser-menu zoom. The score correction reflects missing evidence, not a
newly observed application regression. On 2026-11-12 Workspace was visually checked at Safari's
native 200% page zoom, but that single screen does not settle every workflow. Native Firefox zoom
was not verified. Reflow at 320 CSS pixels and WCAG text spacing remain separate automated checks.

For native zoom verification, use the browser's own page-zoom control and confirm its displayed
percentage. Start at 100%, visit intermediate levels through 200%, and check ordinary editing,
long values, menus, errors and nested content. Use the browser's full keyboard navigation (Option-Tab/Option-Shift-Tab under Safari's default
Mac settings, Tab/Shift+Tab with full keyboard navigation enabled) and activation keys to reach and
operate every control, scroll to the end, and check that no content or function is clipped or
covered. Check component embeds as well as host chrome. Record browser/version, OS, page/state,
zoom setting and outcome; retain screenshots for findings, then restore 100%. Repeat with browser
text-only zoom where supported. Also check native 400% page zoom from a 1280px-wide window for
Reflow (1.4.10), recording the resulting CSS viewport and any permitted two-dimensional content.
Device scale factors, CSS zoom and viewport resizing do not
substitute for this record. Spoken focus and live-region behavior require the separate screen-reader
protocol. Safari's navigation keys are documented in the
[Apple keyboard reference](https://support.apple.com/en-gb/guide/safari/cpsh003/27.0/mac/27).

### Functional Browser Coverage and Test Cost

The measurements below record the earlier selected-project expansion. The
[default three-engine policy](#default-three-engine-coverage) supersedes those selections and counts.

Dedicated `firefox-functional` and `webkit-functional` projects extend selected component and host
contracts beyond the existing Chromium coverage. They share each Playwright invocation's worker
budget and `fullyParallel` scheduling. Pixel baselines keep their original projects. Workspace's
additional WebKit selection excludes specifications its earlier WebKit project already covers.

| Surface | Selected functional contracts | Additional engine cases |
| --- | --- | ---: |
| CEE/CEF | Bootstrap, host notifications, nested validation and stored data, temporal fields, authorities, language isolation and quiet previews | 178 |
| CED | Editing, embedding, instance isolation, read-only behavior, validation, reordering, CEF parity, imports and version upgrades | 386 |
| Term picker | Selection, properties, stale responses, hierarchy paging and language changes | 150 |
| Workspace | Routing, permissions, publication, save/conflict/draft recovery, bulk actions and account state | 118 |
| OpenView | Response states and translations | 286 |
| Bridging | DOI response and recovery states | 68 |
| Monitoring | Response states, unavailable stores and denied access | 248 |
| Template Designer host | Opening/access, saves and uncertain outcomes, draft recovery, overlapping requests and shared editors | 764 |
| **Total** | | **2,198** |

The additional engine executions are about 22% of the previous 9,937 application browser cases.
Two Chromium executions also cover a new delayed-artifact readiness guard. CEE's 90 fixture-state
scans, CED's twenty controlled-term scans and the picker's ten property-detail scans are partitioned
into independently scheduled cases; all scans remain, without increasing a timeout. Partitioning adds
196, 51 and 15 executions respectively. Partitioning itself adds no coverage; correcting CEE's
fixture associations additionally exercises the two previously missed instances. The configured application total is
**12,399**, including CED's real CEF/picker integration inputs. The shared layout checker's 210 regressions and CED's 25 containerized
pixel cases are separate. Counts mean executions, not distinct requirements or accessibility criteria.

CEE associates instances with templates through `schema:isBasedOn`, with a guard that every instance
has exactly one template. Filename matching had treated the markup instance as a template and missed
the date-format instance. Both now run editable and read only against their templates. The synthetic
empty image carrying the markup sanitization probe declares `alt=""`; the security check still proves
its event handler is removed and its authored decorative alternative survives. This does not verify
alternatives in user-authored rich text, which remains part of the manual content audit.

Browser waits also need to survive an embedded component patching the page's `Promise`. With the
installed Playwright and CEE bundle, a `waitForFunction` predicate that was always false returned a
thenable in about 10 ms in Firefox and WebKit; Chromium correctly reached its 500 ms timeout.
Component and host readiness checks now use `expect.poll` from the runner. Shared stack helpers use
locator waits or runner polling, and native async wrapping where they await animation frames. The
100 repeated Firefox/WebKit readiness cases passed without retries, including a deliberately delayed
artifact; the stack harness also proves waits remain blocked with a non-native page Promise in all
three engines. Keep this distinction when adding another browser to an existing test.

A later full Designer host repeat exposed an additional startup race: one WebKit opening case
passed only on retry, so the cache refused to retain that run. A focused repeat reproduced the same
destroyed-context error in Firefox after 48 passes. The two startup helpers now wait for the new
document's editor element to attach before polling its sign-in callback. All 450 subsequent
repetitions passed without retries across the three engines at twelve workers, in 1.9 minutes.
The complete 2,169-case host suite then passed without retries in 2.7 minutes.
Waiting for the intended document and waiting for its application state are separate barriers.

Workspace, the Template Designer host, Bridging and the term picker run tagged WCAG rules and
Label in Name in one axe analysis per state. They explicitly enable the experimental rule and assert
that it ran. This replaces two sequential analyses, preserving exclusions, undecided-result checks
and contrast measurements. A negative-fixture comparison in Chromium, Firefox and WebKit evaluated
the same 64 rules with identical verdicts and caught the deliberately mismatched control name.

A paired native macOS Firefox measurement uses the same fixed picker bundle, the same 29
accessibility cases and four workers. Alternating single/double/double/single helper runs all passed
without retries. The single-analysis helper took 16.3 and 16.5 seconds; the double-analysis helper
took 20.7 and 20.4 seconds: about 20% less command time for this project. This is a measured suite
improvement, not an end-to-end reactor speedup claim.

Worker counts must be compared on complete projects as well as repeated expensive states. Three
48-case Monitoring Firefox runs at each setting all passed without retries: median command time was
12.5 seconds at four workers and 21.4 seconds at twelve. The complete 124-case functional project,
however, took 16.5 seconds at four and 13.8 seconds at twelve. Browser startup costs weigh more
heavily in the smaller repeated sample. The picker’s 24 repeated WebKit property-detail cases passed
twice at each setting: 6.4–7.1 seconds at twelve workers and 10.3 seconds at four. CEE’s complete
348-case Firefox accessibility project passed without retries in the pinned Linux container at both
settings: 50.3 seconds with twelve workers and 127.8 seconds with four. The provisional project ceilings were removed; projects share the
existing invocation budget, and the reactor retains three concurrent repositories, up to twelve
workers per invocation and the sixteen-slot host pool.

On 2026-11-13, all 12,399 application browser executions passed twice without retries. The first
run used the normal twelve-worker ceiling; the second forced all checks with an eight-worker
ceiling. Actual allocations depended on other active stages:

| Application browser suite | Normal ceiling: workers / elapsed | Eight-worker ceiling: workers / elapsed |
| --- | --- | --- |
| CEE | 12 / 4.9 min | 8 / 7.7 min |
| CED | 10 / 10.0 min | 6 / 12.3 min |
| Term picker | 12 / 53.9 s | 6 / 1.6 min |
| Workspace | 12 / 2.0 min | 5 / 5.2 min |
| OpenView | 6 / 4.2 min | 8 / 3.3 min |
| Bridging | 6 / 4.0 min | 8 / 3.0 min |
| Monitoring | 12 / 2.3 min | 8 / 2.9 min |
| Template Designer host | 12 / 3.4 min | 8 / 3.3 min |

Build and verification took 25.7 and 27.6 minutes respectively. These are not a controlled
whole-reactor A/B: the first reused unchanged producer/check results; the second reran them all
after a full Java build refreshed the conformance oracle. The controlled project measurements
above and these actual allocations support retaining the existing twelve-worker ceiling. Live
owner-PID sampling reached sixteen reserved slots and never exceeded that host pool in either run.

The forced run completed the full deployment contract in 33.3 minutes: local deployment 27.8 s,
served-bundle verification 1.0 s and whole-stack smoke 296.2 s. Its build graph is
`1863d503dd992e1abe09744c5fe59f8b0b5ee5c5089dfb41ef8b5ccb7bdb061d`, and its smoke covers
41 working-tree sources under digest `5d21767e70c4a1bb`. The six-lane split tier took 137 s;
the fifteen-check authoring chains took 16.9 s in Chromium, 25.3 s in Firefox and 29.4 s in
WebKit, with fixture cleanup passing in each. The initial run's smoke had stopped before journeys
because backend JARs predated their source commits; rebuilding Java and redeploying all eleven
microservices resolved that prerequisite. Neither run changed Java sources.

The final unchanged `cedarcli test frontends --jobs 3 --workers 12` took **28.6 seconds**
wall clock (28.3 s reported by the CLI), reusing all twelve repository results and the unchanged
consumer-demo result. Cache preparation had correctly rerun CED and its host after the Java build:
their only changed cache-input group was `javaConformance`, containing the three rebuilt CEDAR
library JARs. The forced `--no-reuse` run had not written replacement cache entries. The host's
retrying startup run was also correctly excluded; the final measurement reused its clean pass
after the navigation fix. Worker allocations are not cache inputs.

Logs, inventories, paired measurements and live-pool samples are retained under
`$CEDAR_HOME/.cedar/audits/2026-11-12-cross-browser-functional/`; reactor phase and command
reports are under `.cedar/build-reports/`. The two complete application matrices and focused
repetitions establish observed repeatability, not a guarantee that no future run can flake.

Early interrupted runs and runs during a system-wide slowdown are not throughput baselines. The
picker’s otherwise unchanged 324 unit tests passed in 15.4 seconds when repeated in isolation. Load
average alone is not CPU utilization: the slowdown included high load readings alongside substantial
idle CPU. When measuring the worker pool, count reservations whose owner PID is alive; cancelled
holders can leave stale directories until the next claimant reclaims them. No abandoned browser
containers remained. CEE stopped on the first failure with zero retries; CED then stopped after
its configured retry. The default three-engine policy below now uses zero retries in every suite.

The expanded checks require explicit language metadata on the term picker's shadow-tree roots:
engines differ in inherited `:lang()` behavior when a host's language changes. The attributes preserve
the interface and descendant language overrides. This is the only application source change in the
functional expansion: the picker bundle grew by 177 bytes, or 30 bytes with gzip at level 9;
no application polling, network requests or scheduling were added. CEE's test host waits for the public ready callback
before DOM/font settling, and inline text clipping checks distinguish inline spans from boxes with
client widths. The picker pagination test uses the native scroll event rather than also dispatching
a second one, and its property-detail fixture waits for configuration and search completion before
opening results. These fixes keep the assertions and eliminate avoidable timing assumptions.

The [whole-stack queue](BACKEND-RUNBOOK.md#end-to-end-smoke-test-opse2e) runs the selected authoring
chain in all three engines while retaining the existing lane count. Functional checks do not settle
native browser zoom, spoken screen-reader output, accessible authentication, authored media or
translation quality. The remaining criterion-level work stays in the single
[Accessibility roadmap item](FRONTEND-ROADMAP.md#accessibility); these additional functional cases
do not change its conformance ratings.

### Default Three-Engine Coverage

All functional, accessibility, layout and shared-style cases in the eight modern frontend suites
run in Chromium, Firefox and WebKit by default. A newly added spec enters all three engines without
maintaining an inclusion list. Pure pixel comparisons keep the browser, viewport and pinned Linux
image that define their existing baselines; mixed tests run their functional assertions in every
engine and take screenshots only in their original environment. No baseline comparison or original case/engine
pairing or accessibility state was removed; combined scans are explicitly mapped to their new independent cases.

The 2026-11-13 `playwright test --list --reporter=json` inventory contains **16,750 executions**,
**5,414 distinct cases**, and **5,348 cases selected in all three engines**. The engine expansion
adds 3,914 executions (31.5%) to the earlier 12,424; splitting independent CEE scan states adds
another 412 separately scheduled executions without adding or removing scan coverage. Monitoring includes native-control and environment-row focus regressions, Workspace a rapid-selection
regression, and CED a modal navigation regression, each in all three engines. A distinct case is identified by its file and full parameterized
title. Selection counts do not establish passing results, WCAG conformance or distinct user journeys.

| Surface | Executions | Distinct cases | All three engines | Explicit exceptions |
| --- | ---: | ---: | ---: | --- |
| CEE/CEF | 4,442 | 1,294 | 1,254 | 40 pure pixel cases, both original Chromium viewports |
| CED | 3,415 | 1,155 | 1,130 | 25 pure pixel cases in their separate container gate |
| Term picker | 654 | 218 | 218 | None |
| Workspace | 2,554 | 852 | 851 | One Chromium CDP finger-scroll test |
| OpenView | 1,137 | 379 | 379 | None |
| Bridging | 687 | 229 | 229 | None |
| Monitoring | 1,644 | 548 | 548 | None |
| Template Designer host | 2,217 | 739 | 739 | None |
| **Total** | **16,750** | **5,414** | **5,348** | **65 pixel cases and one CDP case** |

Browser configurations use zero retries. Traces are opt-in for diagnosis and screenshots are retained
on failure, avoiding successful-run recording overhead. Local suites share the existing sixteen-slot
host pool; `--jobs` and `--workers` bound repository and stage concurrency. CEE retains four hosted
shards with two workers each. Workspace, Monitoring and the Designer host build once, then share the
production artifact with three parallel engine jobs, each fixed at two workers. CED shares its build
between six ordinary browser shards (two per engine); its real CEE/CEF/CETP integration gate builds
those pinned components once and runs three parallel engine jobs. The ordinary gate has 3,111
executions and the integration gate 921: their union is the 3,390 functional executions in the table,
with 642 intentional overlaps retained. The 25 pixel cases remain separate. Local CI follows the
hosted allocations. The Designer host starts its paired performance comparison alongside its browser
jobs. No hosted job's browser worker count was raised.

Tests account for engine serialization, native controls and input events without changing application
styling: font-family quoting is canonicalized while family order remains significant; native select
corners are compared with an unstyled control in the same browser; custom off-scale corners still
fail. Focus-visible fixtures use actual keyboard navigation, wheel-independent geometry checks use
native scrolling, and screenshot contrast probes wait for scrolling to paint. Geometry comparisons
allow less than 0.001px of floating-point representation error; they do not allow a one-pixel layout
change. macOS WebKit uses the existing Option-Tab helper when a test needs every control in the tab
order. Focus retention is checked under keyboard activation, separately from Safari's native choice
not to focus buttons on pointer clicks. The row-reordering test exercises both activation paths. Reviewed undecided axe
results are scoped to macOS where Linux WebKit already resolves them; new findings still fail.

WebKit on Linux focuses a button, checkbox or radio button that a pointer presses, as Chromium and
Firefox do. Safari on macOS focuses none of them and moves focus to the nearest focusable element
around the pressed control, or to the page. Hosted CI and the reactor run the Workspace and CEE
browser suites in a Linux container, so a popover that closes when focus leaves it can pass there
and fail in Safari. Each suite's shared `page` fixture therefore gives WebKit on Linux Safari's
pointer focus for those controls. Workspace's is in `browser/tests/fixtures.mjs`. CEE's is in
`visual/tests/support/test.ts`, and CEE's lint requires every visual spec to import `test` from it.
Links and draggable elements keep the engine's own, because suppressing it would also suppress
dragging. The page still sees a press nobody cancelled, so Workspace's own Safari compensation in
`focus-return.ts` runs as it does in Safari. CEE's suite also runs natively in WebKit on macOS,
where its fixture sends a key a spec presses as Safari expects it under the default keyboard
settings. Tab becomes Option-Tab, because Tab alone moves only between text fields. In a text
field, Home and End become Command-Left and Command-Right, because Home and End scroll the page
there. Workspace's fixture sends Tab the same way. Both suites' WebKit runs pass natively on macOS
and in the Linux container.

The expansion exposed a real CED interaction defect: opening or closing term details recentered the
default-term dialog between clicks, so Firefox and WebKit could miss double-click selection. The
approved fix preserves its initial position while open and constrains subsequent growth to the
available viewport. Initialization retains the original centering; capture listeners anchor the
position before the first interaction changes the content, then remove themselves. There is one
geometry measurement per opening, no polling, timer or resize listener. The ordinary editing and
initial dialog screenshots match the previous bundle pixel for pixel. Fifteen repeated selections
passed across all three engines; nine further repetitions also verified reaching the existing
selection button by scrolling at 375×500.

The same expansion found Safari's ordinary Tab escaping the term-picker overlay onto the covered
page. The approved shared modal trap now moves Tab and Shift-Tab explicitly through reachable
controls across shadow roots. It retains radio-group arrow navigation and respects an inner widget
that has handled the key; inert, hidden, disabled and negative-tabindex controls stay out of the
order. An empty/loading modal retains focus until it closes. Sixty focused repetitions passed on
macOS and sixty on Linux across all three engines, including ordinary Tab, Option-Tab where
applicable, nested widgets, default-term selection and focus return. The final bundle's ordinary
editing and initial-dialog captures both have zero changed pixels against the original bundle.

Workspace's group picker also had a real render race: input and Enter before a render could select
the group while leaving the search text visible. Clearing the underlying form control alongside its
bound query now preserves the existing clear-on-pick behavior, without emitting another selection
or search. The regression reproduces the old failure in all three engines, and unit assertions hold
the selected identifier and event sequence unchanged.

Monitoring's derived environment-value rows were also being replaced on ordinary Angular change
detection: the grouping getters create new objects, and the template tracked those objects by
identity. This discarded keyboard focus when expanding a long value, and could replace a text node
between the contrast probe's two captures. The template now tracks each variable by name and each
value group by its distinct value, retaining unchanged DOM without changing the report. A keyboard
regression reproduced focus loss in all three engines on the previous bundle; it checks Enter/Space
expansion, collapse, full text, retained row identity and focus on the current bundle. Accessibility
scans also wait for fonts and layout observers before judging scroll-region attributes.

CED's option-removal validation journey names the newly added third option explicitly and verifies
that the named second option survives. Previously a last-button locator could resolve before Angular
rendered the added row: the hosted failure retained `First` and an empty option after deleting
`Second`. The accessibility scan also waits for insertion-zone opacity to reach an endpoint after
scrolling, because scrolling beneath a stationary pointer can start another hover transition. A
hosted scan reported contrast on an insertion button that was hidden by the failure capture; the
original focused state passed 20 repetitions, so that isolated failure does not establish a lasting
color defect. The scan retains its rules and thresholds and now includes axe's full failure explanation.
The revised scan and the radio/checkbox/list removal journeys passed 120 repetitions across all three
engines in 117.0 seconds, with two workers, no retries and unchanged application bytes.

CEE now uses full-tile Chromium rasterization, as Workspace already did. The old capture alternated
five threshold-crossing phone-icon pixels in the minimum-length error state (11 of 20 repeated
captures differed); full-tile painting was consistent in 20 of 20. The minimum-length and email-error
desktop baselines were corrected for that paint difference: 52 and 54 raw edge pixels respectively,
each in a 1,152,000-pixel image, with no CSS or threshold change. The full 1,728-case Chromium sweep
found no other baseline discrepancy, and both corrected cases passed 80 repeated captures across
their original viewports without retries.

The Designer host's opening-access tests now wait for the new document when activating the existing
recheck action. The action reloads the page; the old assertion could match the old page's error text,
then change the API fixture before that reload completed. This was a test synchronization defect,
not a change to the recheck interaction. All 240 repeated opening-access cases passed across the
three native engines, followed by the complete hosted matrix. Its separate native-dialog focus-ring
fixture uses macOS WebKit's Option-Tab path to reach every button; plain Tab missed the middle
button in three isolated repetitions. All 60 corrected repetitions passed across the three engines
in 30.3 seconds, retaining every focus, outline style/color/width/offset assertion. This is a test
navigation correction: application markup, styles and modal behavior are unchanged.

Bridging's surface fixtures now use the existing opening-request helper and await the lazy editor's
`customElements.whenDefined` event before starting the unchanged five-second form-render assertion.
The previous fixture counted authentication, the opening response and script startup against that
render deadline; the source-gate failure showed the header and an empty main region. Controlled
6.5-second response and script delays each reproduced the old timeout in all three engines. The
correction preserves response bodies, success/error assertions and the existing overall test deadline;
it changes test synchronization only. The final fixture passed all 18 positive, draft and already-existing
DOI surface cases across all three engines with each delay: 36 checks, no retries, four workers.
Delays belong to the isolated diagnostic fixture, not the suite.
The final revision `9783c5cb` passed its complete hosted build in 582 seconds, including all
687 browser executions (7.7 minutes, two workers) and 302 application-rendering unit checks;
design-token adoption also passed.

CEE's accessibility scan waits for rendered Material hint/error opacity as well as the animation
API. WebKit could report no running animation while a hint was still fading, producing a transient
1.87:1 contrast finding. Hidden read-only controls have no rendered geometry and do not participate
in that wait. The scan's rules, contrast thresholds and final-state assertions remain unchanged.
The contrast helper also returns immediately when there are no undecided text targets to measure,
avoiding a full-page screenshot and PNG decoding that could not contribute an assertion. In the
56-case all-engine input-types diagnostic, this skipped 96 empty measurements while retaining all
48 nonempty measurements covering 152 text targets; every case passed without retries.
Forty-eight combined field-presentation, density, calendar, hover/focus, search and overlay tests
now schedule their 151 existing states separately. All 151 scans remain; the calendar cases also retain the complete
month-to-multi-year-to-year navigation and focus-ring assertions. Each state can use any free worker, removing the long serial tail. The accessibility spec has a 60-second instrumentation
deadline: under concurrent local load two individual cases required 46.3 and 47.4 seconds, even after
partitioning. Browser actions and navigation keep a 30-second maximum and existing UI expectations
keep their original deadlines. There are no browser retries. The inventory proof records every old case's successor
states and confirms all original engine selections survive. The first partition's 576-case focused run passed
in 6.3 minutes with two workers, across Firefox, WebKit and both original Chromium viewports,
without retries; it covers its separated states and the focused-menu journey. The subsequent 32-case
search/select/menu run passed in 159.8 seconds with two workers and the explicit instrumentation
budget, retaining both sides of each transition.

CEE's expanded 4,030-execution inventory was also measured twice with count-based shards and twice
with its calibrated duration profile, using four ARM64 containers, two workers and a four-CPU cap
per container (eight leased browser workers in total). Every run passed every case once, without
skips or retries; the merged identities exactly matched discovery.

| Assignment | Command wall time | Slowest browser shard | Spread between browser shards |
| --- | ---: | ---: | ---: |
| Count-based, first run | 550.7 s | 540.8 s | 100.8 s |
| Duration-balanced, first run | 510.9 s | 499.6 s | 16.5 s |
| Duration-balanced, second run | 548.1 s | 541.4 s | 24.8 s |
| Count-based, second run | 867.8 s | 860.8 s | 182.9 s |

The last control also had much higher host load (36.8 versus 11.4–14.0); it remains in the record,
so the evidence supports more even shards, not a precise universal speedup. These measurements
use the retained `cee-fresh-source` snapshot before the final Material animation-wait correction.
Hosted runs provide the separate current-source result. Several one-runner local source gates and
a four-runner/single-container experiment timed out at different browser setup, screenshot or
multi-state test steps; those failures remain in the audit. High macOS load often coincided with
substantial idle CPU and stable swap, so neither CPU saturation nor memory exhaustion was established
as the cause. The unsuccessful per-project caps and single-container runner were not retained.

The final CEE source at `9a7c313b` passed all four hosted shards and the exact-union inventory gate,
plus source/domain checks, framework consumers and paired performance. The four shard jobs took
782/810/771/823 seconds, a 52-second spread including job setup; the shared build took 73 seconds.
The build-plus-slowest-shard path was 896 seconds (14m56s), excluding queue gaps and the subsequent
11-second inventory join. All 4,442 executions passed without retries. This current-source run is
separate from the controlled 4,030-case scheduling comparison above. The subsequent canonical local
source gate also passed all 4,442 executions without retries in 10.6 minutes with eight workers
(643.6 seconds for its complete visual stage).

The CED split passed every hosted job at `e54dee79`: the shared build took 225 seconds, ordinary
Chromium/Firefox/WebKit critical jobs 610/886/848 seconds, and real-component jobs 426/562/559
seconds after a single 117-second producer build. Previously Chromium took 1,170 seconds and
WebKit 1,404 seconds, while Firefox exceeded 25 minutes and the combined integration gate exceeded
20 minutes. The new build-plus-browser critical path is about 18m31s, excluding runner queue gaps.
These are observed hosted runs, not a same-runner benchmark; extra parallel jobs trade aggregate
runner time for a shorter wall clock without removing executions. The final test-synchronization
revision `0a7a4767` also passed every hosted job: shared build 228 seconds, ordinary engine critical
jobs 589/853/795 seconds, integration jobs 441/591/528 seconds after one 79-second producer build,
and paired performance 482 seconds. Its build-plus-slowest-browser path was 18m01s. The smaller
difference between these two split runs is ordinary observed variation, not an attributed speedup.
The subsequent scheduler revision `0dd0396b` passed every hosted job too: a 229-second shared
build and 871-second slowest browser shard give an 18m20s path; its paired performance job emitted
no advisory metric warnings. The scheduler change affects local worker allocation, not the hosted matrix.

At `5f7a7b28`, the Designer host's hosted build took 33 seconds; its browser jobs took 244/467/427 seconds
and its parallel performance job 1,144 seconds. The build-plus-slowest-job path was about 19m37s,
versus 35m44s in the earlier combined-package workflow. Of that difference, 811 seconds came from
shortening the package job; performance-job duration also varied by 156 seconds. Monitoring's
shared build plus slowest browser job took 625 seconds (10m25s). Both complete matrices passed
without browser retries. At the final host revision `b9e1a4de`, all jobs passed again: build 33
seconds, browser jobs 239/367/456 seconds and performance 1,190 seconds, giving a 20m23s path.
The difference from the preceding split run is observed timing variation.

CED's pure-pixel fixture builder uses the existing `clickCentred` helper to invoke the same delete,
add and type-selection handlers while constructing each scene. This avoids repeated pointer
positioning during smooth insertion scrolling. Pointer interaction contracts remain in the functional
suite. All 25 existing baseline comparisons passed with the unchanged zero-pixel budget. Two
alternating before/after comparisons used the same final bundle, pinned image and two workers:
the old fixture setup took 27.9/28.1 seconds and the new setup 21.6/22.4 seconds (about 21% faster
on average). Command wall time fell from 29.6/29.9 to 23.3/24.0 seconds. All four runs passed every
baseline without retries; no image, screenshot threshold or test was removed. Host load stayed
between 3.9 and 5.0 and swap usage was unchanged. An earlier new-helper run under higher load
passed in 37.4 seconds; it is retained separately rather than used as a timing control.

The expanded CED browser suite also changed the best local allocation. With an eight-worker
ceiling, the old gate started six browser workers beside two pixel workers; those two workers
then remained unused after the short pixel run. Revision `0dd0396b` finishes the pixel gate first
and gives all eight workers to the browser suite. The same component bundle, all 3,390 browser
cases and all 25 zero-budget pixel comparisons passed in both profiles, without retries.

| CED local stage | Simultaneous 6 + 2 workers | Pixels first, then 8 browser workers |
| --- | ---: | ---: |
| Browser stage | 975.0 s | 743.7 s |
| Pixel stage | 27.3 s, overlapping | 24.9 s, preceding |
| Combined browser/pixel critical path | 975.0 s | 768.6 s |
| Complete CED gate | 1,010.7 s | 809.0 s |

That is an observed 21.2% reduction in the browser/pixel path and 20.0% for the complete gate,
without increasing the worker ceiling. Both runs kept swap usage at 909.12 MB. Fourteen scheduler
checks cover budgets, ordering, pool cleanup, cached pixels and pixel failures. This is one complete
before/after pair, separate from the repeated pixel-fixture comparison above. Each reactor was
intentionally stopped after the completed component result so its scheduler change could be
committed before the final combined verification; neither interrupted command is reported as a
passing full reactor. The retained component results remain valid inputs to that final run.

The final canonical `cedarcli test frontends --jobs 1 --workers 8` passed at the committed source
heads in 462.3 seconds, including 99.7 seconds for the Angular, React and Ember consumer gates
(lint, integration tests, production builds and Chromium/Firefox/WebKit consumer checks). It
reused passing results whose complete inputs matched; Bridging's 687 browser executions ran in
67.6 seconds and OpenView's 1,137 in 233.3 seconds. This is a successful cached completion, not a
cold-reactor timing benchmark. All original case/state/engine selections remain in the final
inventory, and the local-CI registry covers all nine affected frontend/design-token repositories.
The source/package graph is retained as
`.reactor/builds/3387c6479d052f8c934212d96c7f9fde7cd73df78d43624204ada4a1adebc4a6.json`,
with command timings in `.cedar/build-reports/frontend-runs/20261113T172522Z-4ad06353.json`.
This checks-only command did not redeploy or run whole-stack acceptance.

The final run leased at most eight workers and kept swap usage at 909.12 MB. Peak macOS load
was 130.9; one sample during OpenView showed 61% idle CPU with 12 GB unused memory. The earlier
two-repository/eight-worker-per-repository attempt leased sixteen slots and reached load 210.1.
Those measurements justify retaining a bounded local workload, but do not establish a CPU or
memory exhaustion cause for the fixture failures. No abandoned Playwright process was found in
the post-failure inspection; only long-lived Apple-system WebKit processes remained in that sample.

The performance audit distinguishes test scheduling from application rendering. CED's approved
modal fixes add 593 compressed bytes (0.12%), leaving 35,416 bytes below its bundle ceiling; the
final bundle is `f280f1829565b9878d10647c822905e455a2514bd80b348ac8a0083b4da83f98`.
Its paired hosted comparison completed all 24 metric rows against the preceding bundle and fixed
reference within the current advisory tolerance, with no rerun. Readiness changes against the
preceding bundle ranged from −5.5 to +20.1 ms, and CLS was unchanged. These are controlled 5/100-field,
cold/warm fixture measurements, not calibrated performance budgets or backend/sign-in timings.

The Designer host's comparison at `5f7a7b28` completed all 48 metric rows. All readiness/blocking rows
were within advisory tolerance, but the fixed reference comparison flagged warm small-document CLS:
0.5083 versus 0.0127. Four of five candidate samples measured 0.5083; the identical immediate
before/after bundles both show the same high shift. This is an existing fixed-reference warning,
not a regression from the latest test-only commit. The remaining investigation is tracked in
[performance calibration](FRONTEND-ROADMAP.md#modern-frontend-performance-gates); a green advisory
job does not mean the warning is resolved. The final host run at `b9e1a4de` repeated all 48 rows
without a rerun: the same fixed-reference CLS warning recurred in all five candidate samples,
while the immediate before/after medians remained equal and all readiness/blocking rows stayed
within tolerance. Reports are retained in `host-performance-ci/`, `host-current-performance/` and
`ced-performance-ci/` beneath the audit directory below.

The warning comes from CED, not from the harness. CED sizes its layout from a `ResizeObserver` on
its root, and on a warm load that observer can first report a width of zero, before the root has
been laid out. CED read the zero as a narrow host: it removed the Overview and laid the canvas out
200 pixels wide. About 120 ms later the real 1440-pixel width arrived, CED restored the wide layout,
and the canvas moved and widened to 872 pixels, scoring 0.508. The race is bimodal and depends on
the platform. At `932f5099`, hosted Ubuntu CI recorded it on most warm loads of both document sizes.
The same bundle in the harness's Playwright 1.64.1 Linux image shifted on seven of eight warm loads,
while headless Chromium on macOS never did in eight. Cold loads were unaffected, and readiness was
the same in shifted and unshifted samples. CED now keeps its last width when the observer reports
zero, and `phone-layout.spec.ts` holds that. The same bundle with only that change applied measured
at most 0.0005 on all 16 warm loads in the Linux image. The Designer's hosted comparison confirms the
fix once its component pin carries a CED build with it.

Machine-readable inventories, exact bundle identities, logs and timing samples are retained under
`.cedar/audits/2026-11-13-browser-default/`. The shared layout checker's 210 cases, live-stack journeys,
framework consumer demos, MCP session page, separate Unicode-policy gate, performance checks and
unit/model suites (including Vitest rendering tests that use Chromium) retain their documented gates
and are outside the table. Legacy code is excluded from this coverage expansion. Native browser zoom, mobile touch/keyboard behaviour and actual screen-reader speech
remain separate from engine selection; the [Accessibility roadmap item](FRONTEND-ROADMAP.md#accessibility)
tracks the remaining conformance work.

### Failures Several Components Share


The component-level 1.3.5 failure also applies to hosts embedding CEE for personal-information
entry. Earlier visual failures had three shared causes, each fixed where its cause lives. Every
target is at least 24px tall, from the shared minimum target size, or has a larger equivalent target,
as CED's field header is for its settings toggle. Text inputs draw their
boundary in `control-border-default`, which now measures 3.35:1 on white and 3.09:1 where a white
field sits on a panel. A selection tint of about
1.2:1 is never a selection's only mark. A selected item takes `patterns.selected-outline` or, where
the focus ring needs the outline, `patterns.selected-frame`. CEE's calendar gives the focused date
the focus ring, and CED's errored settings tab carries the warning icon.

The layout check records no exception in any component. What no browser suite can settle is what a
screen reader speaks, which the
[frontend roadmap's accessibility item](FRONTEND-ROADMAP.md#accessibility) tracks.

### By Criterion

The table gives each component's status for every criterion. Reassess a criterion after a change
that touches it, and update the assessment date and commits with it.

CED's 3.3.2 stays Partial. Since 2026-11-30 a field card's name box carries no caption, by the
user's decision: the box is the card's title, its placeholder labels it while it is empty, and its
accessible name stays "Enter field name" once it holds text. The option boxes and the library
search keep their visible labels, and `persistent-labels.spec.ts` holds all three.

| Criterion | Level | CED | CEE | Term picker | Workspace |
| --- | --- | --- | --- | --- | --- |
| 1.1.1 Non-text Content | A | Met | Met | Met | Met |
| 1.2.1 Audio-only and Video-only (Prerecorded) | A | N/A | Unverified | N/A | N/A |
| 1.2.2 Captions (Prerecorded) | A | N/A | Unverified | N/A | N/A |
| 1.2.3 Audio Description or Media Alternative (Prerecorded) | A | N/A | Unverified | N/A | N/A |
| 1.2.4 Captions (Live) | AA | N/A | Unverified | N/A | N/A |
| 1.2.5 Audio Description (Prerecorded) | AA | N/A | Unverified | N/A | N/A |
| 1.3.1 Info and Relationships | A | Partial | Met | Partial | Partial |
| 1.3.2 Meaningful Sequence | A | Met | Partial | Met | Met |
| 1.3.3 Sensory Characteristics | A | Met | Met | Met | Partial |
| 1.3.4 Orientation | AA | Met | Met | Met | Met |
| 1.3.5 Identify Input Purpose | AA | N/A | Fails | N/A | N/A |
| 1.4.1 Use of Color | A | Partial | Partial | Partial | Partial |
| 1.4.2 Audio Control | A | N/A | Met | N/A | N/A |
| 1.4.3 Contrast (Minimum) | AA | Met | Met | Met | Met |
| 1.4.4 Resize Text | AA | Partial | Partial | Partial | Partial |
| 1.4.5 Images of Text | AA | Met | Met | Met | Met |
| 1.4.10 Reflow | AA | Met | Met | Met | Met |
| 1.4.11 Non-text Contrast | AA | Met | Met | Met | Met |
| 1.4.12 Text Spacing | AA | Met | Met | Met | Met |
| 1.4.13 Content on Hover or Focus | AA | Met | Partial | Met | Met |
| 2.1.1 Keyboard | A | Partial | Partial | Partial | Partial |
| 2.1.2 No Keyboard Trap | A | Partial | Partial | Met | Met |
| 2.1.4 Character Key Shortcuts | A | Met | Met | Met | Met |
| 2.2.1 Timing Adjustable | A | Met | Met | Met | Partial |
| 2.2.2 Pause, Stop, Hide | A | Met | Met | Met | Partial |
| 2.3.1 Three Flashes or Below Threshold | A | Met | Met | Met | Met |
| 2.4.1 Bypass Blocks | A | Host | Host | Host | Met |
| 2.4.2 Page Titled | A | Host | Host | Host | Met |
| 2.4.3 Focus Order | A | Partial | Partial | Partial | Partial |
| 2.4.4 Link Purpose (In Context) | A | N/A | Met | N/A | Met |
| 2.4.5 Multiple Ways | AA | Host | Host | Host | Partial |
| 2.4.6 Headings and Labels | AA | Met | Partial | Partial | Met |
| 2.4.7 Focus Visible | AA | Partial | Partial | Partial | Partial |
| 2.4.11 Focus Not Obscured (Minimum) | AA | Partial | Partial | Partial | Partial |
| 2.5.1 Pointer Gestures | A | Met | Met | Met | Met |
| 2.5.2 Pointer Cancellation | A | Met | Met | Met | Met |
| 2.5.3 Label in Name | A | Met | Met | Met | Met |
| 2.5.4 Motion Actuation | A | Met | Met | Met | Met |
| 2.5.7 Dragging Movements | AA | Met | Met | Met | Partial |
| 2.5.8 Target Size (Minimum) | AA | Met | Met | Met | Met |
| 3.1.1 Language of Page | A | Host | Host | Host | Met |
| 3.1.2 Language of Parts | AA | Partial | Met | Met | Met |
| 3.2.1 On Focus | A | Partial | Met | Met | Met |
| 3.2.2 On Input | A | Met | Met | Met | Met |
| 3.2.3 Consistent Navigation | AA | Host | Host | Host | Met |
| 3.2.4 Consistent Identification | AA | Met | Met | Partial | Partial |
| 3.2.6 Consistent Help | A | Host | Host | Host | Met |
| 3.3.1 Error Identification | A | Met | Met | Met | Met |
| 3.3.2 Labels or Instructions | A | Partial | Partial | Met | Met |
| 3.3.3 Error Suggestion | AA | Partial | Partial | Partial | Partial |
| 3.3.4 Error Prevention (Legal, Financial, Data) | AA | Host | Host | Host | Partial |
| 3.3.7 Redundant Entry | A | Met | Met | Met | Met |
| 3.3.8 Accessible Authentication (Minimum) | AA | Host | Host | Host | N/A |
| 4.1.2 Name, Role, Value | A | Partial | Partial | Partial | Partial |
| 4.1.3 Status Messages | AA | Partial | Met | Partial | Partial |

### Modern Host Application Assessment

Assessed on 2026-11-12 against the source and browser suites of OpenView, Bridging, Monitoring
and the Template Designer host. This extends the four component scorecards above; their older
zero-failure result preceded the Monitoring findings and follow-up below. These scores use the same
55 criteria and statuses. They describe the tested application journeys, not a production-wide
conformance claim or a screen-reader assessment.

The scope includes OpenView's folder, artifact, preview, try-out and error pages; Bridging's DOI
opening, draft save, creation and failure paths; Monitoring's registered reports, log explorer,
trace and rebuild paths; and the Template Designer host's opening, editing, validation, save,
version, recovery and access-change paths. Legacy Template Editor is excluded.

An embedded component is not exempt because the host's axe scan excludes its shadow root. OpenView
and Bridging inherit CEE's applicable limits; the Template Designer host inherits CED, CEE/CEF and
CETP limits. The host suites prove their boundary and state transitions, and the component suites
prove their own controls. Their separate green runs do not prove integrated keyboard order or spoken
announcements, which remain Partial. Template-authored media inherits CEE's five Unverified
verdicts. Personal-information entry inherits its 1.3.5 failure when applicable; the host scorecards
conservatively include that supported use rather than assuming every template asks only about
specimens or other people. Monitoring has no media or personal-data entry. OpenView's try-out does
not write data, so 3.3.4 is N/A there; Monitoring's report/reindex controls do not edit user-authored
records, so it is N/A there too. DOI creation and Designer saves require further error-prevention
review and remain Partial.

The real Keycloak login, password-manager/paste behavior, session expiry and recovery are outside the
fixture suites: Bridging and Monitoring stub Keycloak; the Designer host supplies a fixture user;
OpenView's login action leaves the public viewer. Authentication is therefore **Unverified**, not
N/A, for all four complete journeys, and timing stays Partial. A signed-in fixture does not prove
accessible authentication.

| Application | Met | Partial | Fails | Unverified | N/A | Score |
| --- | --- | --- | --- | --- | --- | --- |
| OpenView | 27 | 20 | 1 | 6 | 1 | 27 of 54, 50% |
| Bridging | 27 | 21 | 1 | 6 | 0 | 27 of 55, 49% |
| Monitoring | 28 | 18 | 0 | 1 | 8 | 28 of 47, 60% |
| Template Designer host | 26 | 22 | 1 | 6 | 0 | 26 of 55, 47% |

Across all eight scorecards, 383 criterion/application ratings apply: **218 Met, 137 Partial,
4 Fails and 24 Unverified**. The other 57 ratings are 24 Host and 33 N/A. These are ratings, not
independent defects: the four failures are CEE's input-purpose limitation counted in CEE and its
three hosts. The aggregate is not a conformance certification or
a like-for-like comparison with the earlier four-component release assessment.

#### Evidence and limits

The 2026-11-12 frontend reactor build `d280f4dc47ebb6f8fa836f164dd72ee6dc821c62571341f0dc62102c4ba0c632`
passed the four host browser suites: OpenView 379, Bridging 229, Monitoring 532 and Template Designer
739 tests. It also passed deployment and served-bundle verification. The graph retains exact source
digests and component artifacts, including the uncommitted Bridging and Monitoring fixes assessed
here. Bridging's ordinary form and returned-DOI notice were rendered and visually reviewed; the
normal page has no notification, and the result retains the existing layout and Dismiss control.
Whole-stack smoke subsequently passed for all 41 captured sources (digest `707fbf3d4da2e1df`),
after rebuilding and restarting the local terminology service to match its current source. This
checks the working tree; the dirty-source record is not release/train eligibility evidence.

Paths below are relative to the named repository. Each application has `browser/tests/accessibility.spec.mjs`
and `browser/tests/layout-resilience.spec.mjs`. Their scans cover names, roles, labels, text contrast
and target size; the shared layout checks cover reflow, resize, spacing, placeholders, boundaries and
indicators. Those are evidence for 1.1.1, 1.4.3–1.4.12, 2.5.3 and the measured targets in 2.5.8.
The resize check is a viewport proxy for zoom; actual browser zoom remains a separate verification.

| Evidence | Criteria it informs and remaining limits |
| --- | --- |
| OpenView `browser/tests/folder-cards.spec.mjs`, `translations.spec.mjs`, `response-matrix.spec.mjs`; `cedar-openview-src/src/app/app.component.{ts,html}` | Preview opening, Escape and focus return; translated page language/title and marked English-only fragments; load/refusal states; main landmark. Informs 2.4.1–2.4.4, 3.1.1–3.1.2, 3.3.1 and 4.1.3. Template content and speech still need review. |
| Bridging `browser/tests/doi-matrix.spec.mjs`, `notices.spec.mjs`; `cedar-bridging-src/src/app/modules/shared/components/doi-{requester,saver}/` | Both DOI actions, server answers, persistent live regions, retained success DOI, dismissal and focus return. The five-second success timeout is removed by agreement; session timing remains Partial. Creation's prevention/reversibility is not established by a successful POST. |
| Monitoring `browser/tests/response-matrix.spec.mjs`, `store-unavailable.spec.mjs`, `no-access.spec.mjs`, `accessibility.spec.mjs`, `monitoring-interactions-accessibility.spec.mjs`; `cedar-monitoring-src/src/app/modules/resources/pages/` | Refusals, unavailable reports, named tables and scroll regions; copy and query status, rebuild state/error/progress semantics; keyboard cell/row actions, native trace dialog, cancellable report refresh. Actual speech and every dynamically updated report still need review. |
| Template Designer `browser/tests/host-states.mjs`, `opening-access.spec.mjs`, `save-matrix.spec.mjs`, `save-recovery.spec.mjs`, `save-uncertainty.spec.mjs`, `draft-recovery.spec.mjs`; `app/index.html` | Named native version dialog, persistent status/error regions, retained drafts, uncertain writes, access changes and version confirmation. Embedded editing and real sign-in retain the limits described above. |
| All four application templates, event handlers and styles | Document order, landmarks, titles/language, shared navigation and explicit click activation; no orientation lock, motion activation, multipoint gestures, character-only shortcuts or application-authored flashing. Gives source evidence for the applicable Met rows. Arbitrary embedded media is covered separately by the media rows. |

#### Monitoring Follow-up

The 2026-11-12 implementation resolves the four failures identified in the host assessment:

- **2.1.1 Keyboard — Partial:** row carets and copyable cells are native buttons, retaining the
  existing table and pointer behavior. Enter and Space work; full values remain available in the
  title and clipboard. Keyboard journeys reach the trace, whose native modal contains focus and
  restores it on Escape or Close. Closing a loading trace cancels the read, so a late answer cannot
  reopen it. Complete report journeys and assistive-technology operation still need review.
- **2.2.2 Pause, Stop, Hide — Met:** Health Checks, Queue Counts and Search Index have the approved
  Reload button and refresh checkbox, using the existing Worker Lag/JVM pattern. Intervals remain
  5, 2 and 3 seconds. Unchecking cancels pending reads and freezes the displayed report; rechecking
  fetches current data immediately. Reload fetches once while paused. Pausing never stops a server
  rebuild. Worker Lag and JVM Insight also cancel in-flight reads when paused or destroyed, while
  retaining their previous defaults and intervals. Only one refresh chain runs per report.
- **4.1.2 Name, Role, Value — Partial:** native cell/row buttons expose their action and expansion
  state, and Request trace is a named modal dialog. Actual spoken names and states, and controls
  outside these journeys, still need review.
- **4.1.3 Status Messages — Partial:** persistent query status/error regions expose loading,
  result count, page, approximation and API failures. Repeating a query passes through Loading
  before repeating its result. Trace loading/results/errors and copy confirmations remain inside
  the active modal; status changes do not move focus. Unchanged rebuild polling does not mutate
  the status message. Actual speech remains unverified.

The normal log table and trace retain their existing visual design. The three new refresh-control
rows are the agreed visible change. Screenshots of the ordinary reports, log table and trace were
reviewed separately from functional checks; no trace or failure controls appear on an ordinary
closed report. Monitoring retains Partial target-size, keyboard/focus, color-cue and error-suggestion
ratings where the complete application has not been established by the covered journeys.

Verification passed **299 Monitoring unit tests and 1,200 browser cases**, including 42 new
interaction cases across Chromium, Firefox and WebKit. The full frontend reactor completed with
build graph `47332a596a5b50a000d90e34fd45f3af60e3708900cf3389175151cbc936d21c` and Monitoring source
digest `6bb45710a95a3541206c0c739d31e8c8ee3706c8fd124252f0fcf2321502ee02`. Consumer integration gates,
local deployment, served-bundle verification and whole-stack smoke passed; the smoke record covers
41 sources with digest `a94353f32553cd4c`. These are working-tree results, including uncommitted
changes, rather than release/train eligibility evidence.

The full build also exposed a Bridging fixture that started its form-render deadline before mocked
authentication and the opening DOI read had finished. Its helper now waits for that read to settle.
The final Bridging gate completed 599 cases, with four timeout cases passing on retry; OpenView's
771 cases passed after reducing concurrent browser workers. No accessibility assertion was relaxed.
Logs and rendered-review screenshots are retained locally under
`.cedar/audits/2026-11-12-monitoring-accessibility/` at the CEDAR workspace root.

<a id="monitoring-screen-reader-protocol"></a>

##### Monitoring Screen-Reader Protocol

Run with VoiceOver/Safari and NVDA/Firefox against the built Monitoring application, with a user
allowed to read reports. Record browser and reader versions, report state, expected/actual speech
and focus. Browser fixtures can supply deterministic query failures and delayed trace responses;
they do not verify real sign-in. This protocol has not yet been run with either reader.

1. Open Live Log Explorer. Hear Loading and then the result count/page once, without focus moving.
   Repeat Reload with the same results and confirm the result is announced again. Return an API
   failure, hear its message, then retry successfully and confirm the old error is no longer read.
2. Navigate the table by row and column. Hear each cell as table content and its button's copy
   instruction. Activate a cell with Enter and Space; check the full copied value and confirmation.
   Expand and collapse a row and hear its name and expanded state.
3. Reach Open trace using Tab. Hear Request trace as a modal, with focus on Close. Navigate its
   waterfall table and copy the request ID; the confirmation must be heard inside the modal.
4. Tab and Shift-Tab stay inside the trace. Escape and Close each return to the invoking Open trace
   button. Close a delayed trace and verify that its eventual response neither reopens it nor speaks.
5. On Health Checks, Queue Counts and Search Index, hear the refresh checkbox's interval and state.
   Uncheck during an active read: values stay fixed. Reload updates once while it remains unchecked;
   rechecking immediately fetches current data. Repeat pause on Worker Lag and JVM Insight.
6. Pause while a search rebuild is running. The display stays fixed while the server keeps working;
   resuming reports current progress or completion. Unchanged polls must not repeatedly announce
   the same state. Check failures and recovery as well as successful reads.

The [accessibility roadmap](FRONTEND-ROADMAP.md#accessibility) retains this manual verification and
all other incomplete criterion evidence.

#### Host Applications by Criterion

| Criterion | Level | OpenView | Bridging | Monitoring | Template Designer host |
| --- | --- | --- | --- | --- | --- |
| 1.1.1 Non-text Content | A | Met | Met | Met | Met |
| 1.2.1 Audio-only and Video-only (Prerecorded) | A | Unverified | Unverified | N/A | Unverified |
| 1.2.2 Captions (Prerecorded) | A | Unverified | Unverified | N/A | Unverified |
| 1.2.3 Audio Description or Media Alternative (Prerecorded) | A | Unverified | Unverified | N/A | Unverified |
| 1.2.4 Captions (Live) | AA | Unverified | Unverified | N/A | Unverified |
| 1.2.5 Audio Description (Prerecorded) | AA | Unverified | Unverified | N/A | Unverified |
| 1.3.1 Info and Relationships | A | Partial | Partial | Partial | Partial |
| 1.3.2 Meaningful Sequence | A | Partial | Partial | Met | Partial |
| 1.3.3 Sensory Characteristics | A | Partial | Partial | Partial | Partial |
| 1.3.4 Orientation | AA | Met | Met | Met | Met |
| 1.3.5 Identify Input Purpose | AA | Fails | Fails | N/A | Fails |
| 1.4.1 Use of Color | A | Partial | Partial | Partial | Partial |
| 1.4.2 Audio Control | A | Met | Met | N/A | Met |
| 1.4.3 Contrast (Minimum) | AA | Met | Met | Met | Met |
| 1.4.4 Resize Text | AA | Partial | Partial | Partial | Partial |
| 1.4.5 Images of Text | AA | Met | Met | Met | Met |
| 1.4.10 Reflow | AA | Met | Met | Met | Met |
| 1.4.11 Non-text Contrast | AA | Met | Met | Met | Met |
| 1.4.12 Text Spacing | AA | Met | Met | Met | Met |
| 1.4.13 Content on Hover or Focus | AA | Partial | Partial | Partial | Partial |
| 2.1.1 Keyboard | A | Partial | Partial | Partial | Partial |
| 2.1.2 No Keyboard Trap | A | Partial | Partial | Partial | Partial |
| 2.1.4 Character Key Shortcuts | A | Met | Met | Met | Met |
| 2.2.1 Timing Adjustable | A | Partial | Partial | Partial | Partial |
| 2.2.2 Pause, Stop, Hide | A | Met | Met | Met | Met |
| 2.3.1 Three Flashes or Below Threshold | A | Met | Met | Met | Met |
| 2.4.1 Bypass Blocks | A | Met | Met | Met | Met |
| 2.4.2 Page Titled | A | Met | Met | Met | Met |
| 2.4.3 Focus Order | A | Partial | Partial | Partial | Partial |
| 2.4.4 Link Purpose (In Context) | A | Met | Met | Met | Met |
| 2.4.5 Multiple Ways | AA | Partial | Partial | Partial | Partial |
| 2.4.6 Headings and Labels | AA | Partial | Partial | Partial | Partial |
| 2.4.7 Focus Visible | AA | Partial | Partial | Partial | Partial |
| 2.4.11 Focus Not Obscured (Minimum) | AA | Partial | Partial | Partial | Partial |
| 2.5.1 Pointer Gestures | A | Met | Met | Met | Met |
| 2.5.2 Pointer Cancellation | A | Met | Met | Met | Met |
| 2.5.3 Label in Name | A | Met | Met | Met | Met |
| 2.5.4 Motion Actuation | A | Met | Met | Met | Met |
| 2.5.7 Dragging Movements | AA | Met | Met | Met | Met |
| 2.5.8 Target Size (Minimum) | AA | Met | Met | Partial | Met |
| 3.1.1 Language of Page | A | Met | Met | Met | Met |
| 3.1.2 Language of Parts | AA | Partial | Partial | Met | Partial |
| 3.2.1 On Focus | A | Met | Met | Met | Partial |
| 3.2.2 On Input | A | Met | Met | Met | Met |
| 3.2.3 Consistent Navigation | AA | Met | Met | Met | Met |
| 3.2.4 Consistent Identification | AA | Partial | Partial | Partial | Partial |
| 3.2.6 Consistent Help | A | Met | Met | Met | Met |
| 3.3.1 Error Identification | A | Met | Met | Met | Met |
| 3.3.2 Labels or Instructions | A | Partial | Partial | Met | Partial |
| 3.3.3 Error Suggestion | AA | Partial | Partial | Partial | Partial |
| 3.3.4 Error Prevention (Legal, Financial, Data) | AA | N/A | Partial | N/A | Partial |
| 3.3.7 Redundant Entry | A | Met | Met | Met | Met |
| 3.3.8 Accessible Authentication (Minimum) | AA | Unverified | Unverified | Unverified | Unverified |
| 4.1.2 Name, Role, Value | A | Partial | Partial | Partial | Partial |
| 4.1.3 Status Messages | AA | Partial | Partial | Partial | Partial |

## Surface inventory and token coverage

The modern UI hierarchy is generated from `.ui-surfaces.json` in Workspace, CED,
CEE, the Template Designer host and OpenView. These registries own surface names, stable
IDs, hierarchy and the links to source and rendered contracts; the Markdown preview
is generated output. Keep CEE/CEF as opaque entries and register their exposed
menus/dialogs separately.

OpenView's registry is at `cedar-openview/.ui-surfaces.json`; its application source
is under `cedar-openview-src`. CI checks that nested source for unregistered
menus/dialogs and literal Angular routes, and checks registered source anchors.
`browser/` is a Playwright suite that serves the built application and answers the
open API from fixtures. It checks every page as rendered: the folder and the empty
folder, the template, element, field and instance pages, and the not-found, not-open
and template-not-open error cards. Run it with `npm ci && npm test` in `browser/`
after `npm run build` in `cedar-openview-src`. CEE stays opaque and shares CEE's
existing registrations.

`cedarcli check design-tokens --strict` checks registration coverage alongside
source-style adoption. `--sync-surfaces` refreshes generated browser helpers from
`cedar-design-tokens`; `--surface-inventory <path.md>` generates the hierarchy.
Each owning repository's ordinary browser suite includes `surfaces.spec.*`, which
opens registered surfaces at desktop/narrow widths and attaches measured style
values. The offline CLI check does not run those browser cases.

Add/change/remove registrations with the source change. Existing measured visual
debt is exact and cannot grow in a feature PR; resolved debt must be removed.
See `cedar-design-tokens/README.md`, “Maintained surface registry”, for the schema,
central contracts, discovery limitations, generated helpers and maintenance steps.

### Give a user or LLM the current surface hierarchy

For requests such as “Show me the modern UI surface hierarchy”, use the registries
to regenerate the list; do not reconstruct it from memory or hand-edit the output.
From `$CEDAR_HOME`, run:

```bash
cedarcli check design-tokens --surface-inventory "$CEDAR_HOME/output/modern-workspace-ui-inventory.md"
```

If the shell has no `cedarcli` alias, use
`bash "$CEDAR_HOME/cedar-cli/cli.sh"` in its place. The command needs the sibling
`cedar-design-tokens`, `cedar-workspace`, `cedar-embeddable-designer`,
`cedar-embeddable-editor`, `cedar-template-designer` and `cedar-openview` checkouts. It validates the
registries before generating the hierarchy and does not require a running stack.
Resolve reported registration errors before presenting the list as current.

Read the generated Markdown and, in Codex, open that file with `open_in_codex` for
in-app preview. Return names and nesting only unless the user asks for detail.
Keep the registered category order and opaque embedded-component entries; menus
and dialogs exposed by those components appear in their registered shared sections.
Change names or hierarchy in the owning `.ui-surfaces.json`, then regenerate.
The output file is a disposable local view; the committed registries are the
maintained source of truth.

### Printable surface checklist (PDF)

When asked for a surface summary, surface checklist or full surface inventory as a
PDF, produce the **complete checklist on one landscape page**, with **one separate,
initially unchecked checkbox for every entry** in the freshly generated hierarchy.
This is a sheet for checking each surface individually, not a condensed summary.
Use the inventory command above first and resolve registration errors before
rendering. Include all registered sections across Workspace, CED, CEE, the Template
Designer host and OpenView unless the user explicitly requests a narrower scope.

Preserve the generated names, category order and nesting. Do not merge entries
(for example, Copy and Move), replace children with a parent checkbox, remove
repeated names in different contexts, or omit entries to fit the page. Keep opaque
component entries and their separately registered exposed menus/dialogs. Retain
labels that are already combined in the maintained registry; do not invent a
different hierarchy in the PDF.

Use landscape US Letter, four columns, readable text of at least 9 points and
checkboxes large enough to tick on paper. Wrap full labels, keep headings with
their first entries, and mark continued sections at column breaks. The checkboxes
should also be interactive PDF fields. Include the generation date, reviewer line
and total checkbox count. If future inventory growth prevents a readable one-page
Letter layout, use a larger landscape sheet and state its paper size; never silently
drop or collapse entries.

Save the PDF on the user's Desktop as `CEDAR-Workspace-Surface-Checklist.pdf`,
unless another destination is requested. Before delivery, verify that it has
exactly one landscape page, that every generated inventory entry appears in order
with its own checkbox, and that the PDF field/widget counts match the inventory
entry count with every checkbox unchecked. Render and visually inspect the final
page for clipping, overlaps, orphan headings and legibility. Deliver the full PDF;
a Markdown hierarchy or an abbreviated checklist does not satisfy this request.


## Shared text policies in browser consumers

CEE/CEF and CED import `TextPolicy`, `IdentifierPolicy` and display helpers from the main
model package they already use, so a second policy bundle is not included. CETP imports the
lightweight `cedar-model-typescript-library/policy` entry. The legacy template editor copies
`policy.umd.js` and the full `index.umd.js` bundle from its pinned dependency with
`gulp copy:model`. It exposes them as the AMD modules `CedarValidationPolicy` and
`CedarModelTypescriptLibrary`, and loads the full bundle only when an author opens or copies a
YAML representation. The reactor inventories all of these model consumers in
`ops/build/frontend-train.json`.

The position-specific rules and corpus update procedure are in the backend runbook's
“Shared text and identifier contract”. Keep display grapheme counts separate from JSON Schema
code-point lengths. Searching and highlighting may derive folded text, while selection,
attribute keys, labels and identifiers retain the original strings. Manual input padding is
an explicit ASCII-only affordance; it is not a reader or writer normalization step.

CETP's `npm run test:unicode` loads the actual packaged UMD policies in Chromium, Firefox
and WebKit, under English and Turkish browser locales. Its normal CI gate includes this
check and installs all three engines. The model package gate also checks CJS, ESM, UMD and
TypeScript consumption of the lightweight entry and caps that bundle at 23 KB, including the shared finding/save-policy contract.

The 2026-10-18 Unicode adoption passed the full frontend reactor, consumer demos, local
redeployment, served-component verification and whole-stack smoke (source digest
`8c87abdf5e294c08`). REST smoke passed 2,076 checks with eight declared skips; the search tier
passed its implemented cases with its declared gaps. CED's browser gate ran 747 cases and
CEE's visual gate passed 1,035 with 104 existing skips. An independent rendered review covered
the fresh legacy designer, fresh CED, and ordinary CED editing; existing layout and controls
were retained. This evidence covers text-policy adoption, not later parser or numeric changes.


### Exact values and bounded validation in browser hosts

Workspace, the authenticated designer host, OpenView and Bridging use the lightweight policy entry
at their artifact HTTP boundaries. Workspace and the designer host also use it for saved drafts and
uncertain-save comparisons; an exact numeric atom is a scalar during comparison.
OpenView preserves it when cloning artifact previews. The designer host stages the pinned ESM policy
with a separate version/hash manifest in `app/components`; the legacy editor stages the UMD policy.
All direct consumers are recorded in `ops/build/frontend-train.json`, so the reactor supplies current model
sources and retained artifacts to them together. No registry publication is required for this loop.

CEE/CEF preserve exact input text for numeric values and CED preserves raw bound/default input until
it is valid. The shared decimal grammar is broader than CEE's established instance input grammar:
instance widgets still reject exponent spelling and redundant leading zeroes and count typed trailing
fractional zeroes toward decimal places. That compatibility rule is explicit. Datatype bounds and
comparison use exact decimal/integer operations. Invalid precision configuration is a template error;
it cannot construct an arbitrarily large browser regex.

Regex checks are asynchronous worker operations shared through `RegexChecks`. CEE, CEF and CED
report pending validation through their existing reports/events; hosts keep Save unavailable until
the current draft settles. Timeout, unavailable worker, invalid pattern and mismatch remain distinct.
Draft changes cancel obsolete checks, and the final result belongs only to the current state. No
permanent controls or new recovery panels are introduced. Validate normal unchanged screens as well
as failure paths, using the existing visual baselines and whole-stack journeys.

The backend runbook's shared policy section defines source parsing, explicit provenance timestamps,
regex semantics, exact-number ownership and offline replay. Run `cedarcli build java`, redeploy the
microservices, and run `cedarcli build frontends` for the complete consumer/package/browser/reactor,
served-bundle and whole-stack verification contract. Focused unit gates do not replace that final run.

### Instance quality and template consistency

The TypeScript model library's main entry exposes `FieldValuePolicy`, `TemplateValueValidator`, and
`InstanceValidator.validateReport`. The lightweight `/policy` entry also exposes `ValidationPolicy`
and the finding/report types. The common categories and JSON Pointer paths are defined in the backend
runbook's validation contract. Editor adapters supply field metadata and map locations into the
existing controls; hosts consume the resulting `blocksSave`, `canSave` and `structurallyValid` facts.
Legacy severity-only reports remain supported; modern Workspace also uses the common policy when a
legacy report omits severity.

The legacy Workbench removes its established `$$` transport bookkeeping at the exact-JSON boundary
before presenting an artifact to CEE. The host retains its original ETag for conditional writes;
genuine undeclared artifact properties remain visible to structural validation.

CEE/CEF report malformed structure as errors and well-formed constraint/completeness failures as
quality warnings. `isValid` remains stricter than `canSave`: an out-of-range answer can be saved while
its quality report is invalid. Required structural properties must exist even when an answer is empty.
Reading `currentMetadata` must not repair the live model or clear a structural finding. Validate loaded
and imported data before export completion, and clear a retained source defect only after its actual
node is corrected. Existing field diagnostics, report rows and host Save controls display the results.
CEE uses its existing amber styling for saveable constraint findings. Standalone CEF retains its
existing invalid-value styling because CED also uses it to edit template defaults; the host applies
the appropriate save policy to the common facts.

CED applies the template policy to defaults and definitions. It checks imported defaults as well as
interactive selections. Controlled-term verification submits the exact identifier and complete
version-aware constraints; label search is not membership evidence. Authority verification uses the
existing bridge authority routes. Async results belong to the current field, identifier and constraint
snapshot, so stale results cannot validate a later edit. Passed, failed, not checked and unavailable
checks remain distinct. Known failures block defaults. Unverified defaults permit saving with the
existing verification warning, consistently for interactive selection, loaded/imported definitions
and server writes. An unknown result never counts as successful verification.

Semantic evidence is cached by identifier and the complete constraint snapshot. Passed/failed results
expire after five minutes; unavailable/not-checked results expire after thirty seconds. A subsequent
validation or host report/save check refreshes expired evidence, without background polling or new
controls. Pending work is shared, and changing the field cancels obsolete work.

The full frontend reactor is the final gate for library, CEE/CEF, CED, legacy Workbench and modern
Workspace changes. Run their targeted suites first, then `cedarcli build frontends` after the Java
reactor and local backend redeployment. It verifies packages, applicable browser/visual gates, served
component bytes and whole-stack behavior. No new interface controls or visual baselines are implied
by adopting these validation facts.

CED's shipped-bundle ceilings are 1,550,000 bytes raw and 443,000 bytes gzip. The shared validation
integration measures 1,545,424 and 441,188 bytes respectively. This adds the common
default/configuration rules and document verification through the existing
model adapter, without another runtime dependency or a duplicate main/`policy` import.
The standalone host's initial JavaScript measures 1,530,588 bytes against a 1,535,000-byte
Angular budget; `npm run build:app` checks that separate entry point in CI.

CED document checks block while a semantic lookup is pending. A settled unavailable/not-checked
default is a warning (`valid: false`, `canSave: true`). Interactive controlled-term selection uses
the same shared template save policy; document checks retain the warning after selection and reload.
CEF authority edits also accept unknown-only results when all local problems are verification
findings. Structural defects and confirmed default constraint failures remain blocking.

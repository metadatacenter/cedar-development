# CEDAR Frontend Runbook

Running, building, testing and releasing CEDAR's browser applications, embeddable editor (CEE/CEF),
designer (CED/CEFD), value-constraint designer / term picker (CEVCD) and TypeScript model library.
Commands in each component section run from that repository unless stated otherwise. See the
[runbook index and command conventions](../README.md#find-a-runbook) for shared setup.

Start with the [testing decision table](TESTING-RUNBOOK.md#choose-checks-for-the-change) to select
checks. The [reactor contract](#the-reactor) defines development build completion and recovery;
the component sections below own their detailed verification procedures. Use
[FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md) for open work across these components and the main
browser applications.

> **Toolchain baseline (read once):** All modern frontend repositories run **Node 26.15.1** and
> **Angular 22.3** (framework 22.3.4, CLI and build tool 22.3.2 with Vite 8.3.8, CDK and
> Material 22.3.6). `cedarcli` provisions Node 26.15.1
> automatically under `$CEDAR_HOME/.cedar/toolchains` (verified by SHA-256) and puts it on `PATH`
> for builds and native frontend starts. When running `npm` or `ng` directly outside `cedarcli`,
> prepend it yourself (use `darwin-x64`, `linux-x64` or `linux-arm64` on other platforms):
>
> ```bash
> export PATH="$CEDAR_HOME/.cedar/toolchains/node-v26.15.1-darwin-arm64/bin:$PATH"
> ```
>
> Verify with `node -v` before blaming anything else. Nothing in ordinary frontend work requires
> Java except canonical model validation and CED authoring conformance, which require **JDK 21**.

## Find the Procedure

| Area | Start here |
| --- | --- |
| Testing layers, evidence and review | [Testing runbook](TESTING-RUNBOOK.md) |
| Development SNAPSHOT build & worker pool | [The reactor](#the-reactor); `cedarcli build frontends` |
| What a host serves against its components | [Component staleness](#component-staleness) |
| Advancing tracked Nexus/registry pins | [Recording a pin](#recording-a-pin) |
| Browser metadata editing & Modern Split Workspace | [Browser metadata editing](#browser-metadata-editing), [Modern split workspace](#modern-split-workspace) |
| Bundle size limits, seeded histories & mutation testing | [Bundle sizes](#bundle-sizes-and-duplicated-code), [Seeded history tests](#seeded-history-tests), [Mutation testing](#mutation-testing) |
| CEE/CEF setup, build, tests & validation | [Embeddable Editor (CEE/CEF)](#cee), [Complete gate](#cee-running-the-complete-test-gate), [Domain harness](#cee-running-the-domain-test-harness), [Model validation](#cee-checking-output-against-the-cedar-model) |
| CEE visual baselines, local staging & release | [Visual baselines](#cee-running-the-visual-baseline), [Local frontend bundles](#cee-getting-a-local-build-into-the-frontends), [Release](#cee-release) |
| Independent UI review, capture, coordinator & board | [Independent UI review](#independent-ui-review), [Capturing](#capturing), [Coordinated review](#coordinated-review), [Review board](#triaging-retained-reviews) |
| TypeScript model library | [TypeScript model library](#cee-building-the-model-library) |
| CED development, testing, host & siblings | [Embeddable Designer (CED)](#ced), [Testing](#ced-testing), [Split Designer host](#ced-in-the-split-designer-host), [Sibling integration](#ced-running-it-with-its-siblings) |
| Design tokens, shared styles & surface inventory | [Design tokens](#design-tokens-and-surface-inventory), [Local token verification](#local-verification-of-unpublished-token-changes), [Token adoption](#monitoring-token-adoption), [Surface inventory](#surface-inventory-and-token-coverage) |
| Page load and interaction performance | [Paired standalone checks](#paired-standalone-performance-checks), [Reporting-only performance suite](#reporting-only-performance-suite) |
| Three-engine browser policy & WCAG 2.2 conformance | [Default three-engine coverage](#default-three-engine-coverage), [Accessibility conformance](#accessibility-conformance) |
| Shared text, numeric & validation policies | [Shared text policies](#shared-text-policies-in-browser-consumers) |
| Main browser applications & local stack | [Backend runbook](BACKEND-RUNBOOK.md), [Production deployment](PROD-DEPLOY-RUNBOOK.md), [Docker runbook](DOCKER-RUNBOOK.md) |
| Public npmjs releases | [Npmjs release runbook](NPMJS-RELEASE-RUNBOOK.md) |
| Term-picker & value-constraint designer (CEVCD) operation | [Terminology runbook](TERMINOLOGY-RUNBOOK.md) |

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
It reads the workspace rather than the repository registry, so a component counts as one as soon
as a sibling installs it.

| Finding | Default result |
| --- | --- |
| Served bytes inconsistent with the lock, an element absent from locked bundles, or a pin unexplained by source history | Failure |
| Host behind a published component, explicit local bundle override, or version without a recoverable source commit | Advisory; fails with `--strict` |

Train and release preflights use the default severity. They exclude local staged overrides because
both build isolated copies from locks. Use strict checks for a served payload, and the reactor's
source/package/runtime evidence for current-development acceptance.

### Advancing a Pin

For a local SNAPSHOT build, run `cedarcli build frontends` (or `cedarcli test frontends` for
builds and checks without deployment or smoke). Both use current working-tree components
automatically, including uncommitted changes, with no commit, push, CI publication or manual pin
update required.

npm consumers keep exact immutable versions in manifests and lockfiles; `npm ci` does not follow a
moving dist-tag. To advance tracked registry pins for standalone installs and CI, use
[Recording a Pin](#recording-a-pin). The local reactor instead wires immutable local tarballs into
isolated consumers and leaves tracked pins unchanged. Both routes must verify installed and served
bytes.

### The Reactor

This section is the detailed operational contract behind the collaboration summary in
`AGENTS.md`.

**Mandatory: a frontend reactor build and every development E2E acceptance run must use packages
built from the current development sources of ALL CEDAR components in every consumer. No component
is exempt.** This includes `cedar-model-typescript-library`, `cedar-design-tokens`, CEE/CEF,
CED/CEFD and CEVCD (`cedar-embeddable-value-constraint-designer`), their transitive CEDAR
dependencies, and any components added later. It applies to all hosts, including the combined
editor, Workspace, Template Designer, OpenView, Monitoring, Bridging and the component demos.

"Latest development" means current local development sources, including edits under test, built
together in dependency order. Ordinary local builds do not fetch or switch branches. A registry
`dev` tag, a version containing `dev`, a matching pair of displayed versions, or a healthy process
does not prove freshness: the selected package must match the current source fingerprint, and every
installed and served copy must match that selected artifact.

**Fail closed on stale, missing or unverified components.** Do not restore old pins or an old
`.reactor/runtime.json`, remove the active selection, substitute a stable release, disable a
freshness/integration gate, or skip a failing component to obtain a green build or smoke result.
Fix the failure, rebuild affected consumers, redeploy and verify the complete selection before
rerunning all smoke tiers.

`cedarcli test e2e` (and direct `ops/e2e` runs) does not rebuild the frontend dependency graph. A
standalone passing smoke result is insufficient unless it runs against a current verified
`cedarcli build frontends` runtime whose source fingerprints, resolved pins and served bytes still
match.

**"Full frontend reactor" means `cedarcli build frontends`.** Its completion contract is:

1. Build all frontend libraries, embeddable components and browser applications from their current
   local sources in dependency order, including working-tree edits.
2. Wire every downstream consumer to the local immutable packages produced by that build (the
   development equivalent of Maven SNAPSHOT resolution) with no registry publication, manual pin
   edit, Git action or follow-up approval.
3. Run applicable component, integration and visual regression checks, or reuse passing evidence
   for identical inputs. Review intentional visual changes before updating baselines; never accept
   failed screenshots automatically.
4. Redeploy all local frontends, verify served bundles match the selected build, and run all
   whole-stack smoke tiers. Preserve that selection across restarts and reinstalls so old pins
   cannot silently restore an earlier component.
5. Report completion only when the full sequence passes. Identify any unfinished stage precisely;
   compilation alone does not satisfy a full reactor request.

This contract does not require a release, production deployment, or Git commit/push.

#### Lifecycle, guards, caching and diagnostics

- **Automatic backend freshness preflight:** Before building, `cedarcli build frontends` ensures
  the running local backend matches its built jars (restarting stale microservices, or installing
  an updated Keycloak event listener, restarting Keycloak and then every microservice in release
  order). It refuses immediately if another process holds the stack lock or if a finding requires
  a rebuild (e.g. jar built from a different commit, or a service down). If a passing smoke record
  already covers current heads, stale services are still restarted without refusing. `cedarcli test
  frontends` neither checks nor restarts the backend.
- **Source-aware design-token preflight:** Before building, the reactor runs strict design-token
  style policy against the local token checkout so newly added tokens need not be published first.
  Registry-pin findings are reported separately (standalone `cedarcli check design-tokens --strict`
  and CI still enforce pins); missing declarations, style violations, vendored MCP checksums and
  missing/stale baselines still fail. `cedarcli build all` runs the same preflight unless
  `--skip-tests` is passed.
- **Frontend build input guard:** Checks frontend source repos and CLI tooling; inside
  `cedar-development`, only `bin/`, `ops/build/frontend-train.json`,
  `ops/build/frontend_inventory.py`, `ops/build/frontend_payload.py`,
  `ops/build/build-native-split-frontend.sh`, `ops/build/write-native-frontend-build-info.mjs`,
  `ops/runtime/cedar-services.sh`, `ops/runtime/frontend_reactor_runtime.py` and
  `ops/runtime/frontend_ready.py` invalidate a build. Concurrent edits to backend
  audits, repairs or docs do not invalidate a frontend build.
- **Automatic post-smoke UI capture:** After smoke passes, `build frontends` captures UI review
  evidence if Designer, Workspace, CEE, CED, CEVCD, OpenView or design tokens changed since the
  last complete capture, keeping the five newest packets under
  `$CEDAR_HOME/.cedar/reports/ui-review/automatic/`. Capture never fails the build; `--no-ui-review`
  skips it. A capture is evidence, not a review.
- **Edit/test loop (`cedarcli test frontends`):** Runs the same builds, component/application
  checks and conditional consumer-demo gate with evidence reuse, without activating a runtime,
  restarting frontends or running whole-stack smoke. In `cedarcli build frontends`, a compilation
  failure leaves the previous runtime intact; a deployment or smoke failure leaves the new
  selection active for diagnosis without reporting completion.
- **Compile-only build (`cedarcli build all --skip-tests`):** Skips Java and frontend test suites
  while preserving dependency-ordered builds; does not claim reactor verification or deploy/smoke.
- **Repository & task result reuse:** Passing repo records live in `.reactor/results/` keyed by
  source contents, exact commands, resolved CEDAR package bytes, integration bundles,
  Node/npm/platform, Playwright container image identities, hashed environment variables, local
  `.env*`/`.npmrc`, and reactor tooling (worker allocations, scratch paths and time are excluded).
  Fine-grained task records in `.reactor/task-results/` cover explicit build/check boundaries for
  CEE, CED, the model library, Workspace, Monitoring, Bridging and OpenView (e.g. a Workspace unit
  spec edit reuses the production build and browser result). Optional cache subprocesses time out
  after 1 minute without turning failures into passes. Results requiring browser retries are never
  cached. Pass `--no-reuse` to bypass reading and writing caches; remove `.reactor/results/` and
  `.reactor/task-results/` to discard cached evidence.
- **Browser execution defaults:** All eight modern frontend suites run with **zero retries**, zero
  allowed differing screenshot pixels and a 0.02 color threshold. Workspace Firefox retains failure
  traces by default (action timings, DOM snapshots and network records; filmstrip and source copies
  omitted; passing traces discarded). Set `CEDAR_TEST_TRACE=on` for full first-attempt failure
  traces on any engine. Workspace and CEE Chromium disable partial rasterization
  (`--disable-partial-raster`) so partially painted tiles cannot retain stray pixels when selection
  clears; keep this flag across Playwright upgrades.
- **Lock refreshes:** `npm update` moves two packages that must stay where they are. Keep Vite at the
  version `@angular/build` pins. Otherwise the lock holds a second Vite for Vitest alone, and
  installing Monitoring with `--legacy-peer-deps`, as the reactor does, leaves it out. The unit tests
  then fail to compile with `Cannot find module 'vite/module-runner'`. Keep Playwright at the version
  in `toolchain.json`, which `cedarcli check toolchain` compares with every lock.
- **Angular updates:** Template Designer refuses a CEE, CED or CEVCD package built with a different
  version of Angular, the CDK, Material or the model library. After any of these moves, its CI fails
  with `requires the same … runtime it was built with` until rebuilt component packages are published
  and its pins move to them. A local reactor run passes, because it supplies the components it has
  just built.
- **Optional-dependency recovery:** If npm silently drops an optional platform binary (producing
  esbuild `Unknown system error -88` or rolldown `Cannot find native binding`), an isolated build
  retries the install once; a second drop fails the install and names the package (recorded under
  `droppedOptionalDependencies` in the build report).
- **Failure diagnostics and retention:** Failed isolated builds retain command logs, npm debug logs
  (`npm-logs/`), `test-results`, `playwright-report`, `surefire-reports`, `failsafe-reports` and
  `coverage` under `$CEDAR_HOME/.cedar/build-reports/failures/` (250 MiB cap per failure, prioritizing
  named Playwright traces/screenshots/error contexts, excluding `node_modules`, `.git` and symlinks;
  build state and logs stay outside the copied repo so whole-tree checks like `prettier --check .`
  see only repo files). Whole-command timing reports (including worker wait vs execution time) live
  under `.cedar/build-reports/frontend-runs/`. Prune old failure bundles with:
  ```bash
  cedarcli build diagnostics                  # preview retention (14 days / 1024 MiB default)
  cedarcli build diagnostics --days 7 --max-mib 512 --apply
  ```
- **Model library vendored inputs:** The model library's isolated reactor checks point `CEDAR_HOME`
  at the vendored corpus inside its checkout and snapshot
  `cedar-artifact-library/src/main/java/org/metadatacenter/artifacts/model/core` beside it for
  Java-defaults parity, hashing those declarations into the cache key.
- **Deployment dependency refresh:** Live deployment refreshes a frontend's `node_modules` when
  absent or older than its lockfile, then installs the selected local reactor tarballs while
  retaining unchanged third-party packages.

#### Bounded parallel builds and test gates

**Conditional CEE consumer-demo gate:** The Angular, React and Ember CEE demos
(`cedar-component-demo`) are checked automatically after the main graph whenever CEE's embedding
inputs change (public declarations, custom-element registration/bootstrap, host wrappers/config,
packaging scripts/manifests, declared CEE consumer manifests/locks, or demo sources/tooling) or on
a first run; passing fingerprints live under `.cedar/cee-demos/`. Internal field-rendering edits
alone do not invalidate it. Force all three demos explicitly with:

```bash
cedarcli test cee-demos                                              # checked-out pins
cedarcli test cee-demos --cee-package /abs/path/to/staged-or.tgz     # staged release candidate
```

The demo gate reserves one allocation from the shared worker pool, splits it across up to three
concurrent framework builds, then gives the full allocation to one Playwright matrix across all
three production outputs: 4 consumer contracts × 3 frameworks × 3 engines (**36 cases**, zero skips
or retries). Logs, timings, results and traces stay under `.cedar/cee-demos/runs/`. Test the final
staged CEE tarball explicitly before any public npmjs release.

**Concurrency and shared worker pool:**

- On hosts with ≥16 logical cores, `cedarcli build frontends` defaults to `--jobs 3 --workers 12`
  (with 4 REST smoke workers). Smaller hosts default to `--jobs 2` and half their cores (up to 8)
  per repository. Put `--jobs`/`--workers` **before** the target on `build` (`cedarcli build --jobs 2
  --workers 2 frontends`) and **after** `test frontends` (`cedarcli test frontends --jobs 1 --workers 8`).
- Every frontend build on the machine shares one worker pool sized to the host's core count at
  `$CEDAR_HOME/.cedar/worker-pool` (`CEDAR_WORKER_POOL`), with FIFO queuing that starts a request
  once at least half its requested slots are free. Stale slots/requests are reclaimed automatically
  when their owner PID exits, on reboot, or after 12 hours; removing the directory while idle resets
  it.
- Plain `npx playwright test` and `npm --prefix browser test` do **not** lease from this pool; use
  `cedarcli test frontends` for bulk verification and leave headroom when running direct suites.
- **Pipelined `package` phase:** Surfaces declaring a `package` phase in `frontend-train.json`
  (currently the model library and CEE) pack and hand their candidate tarball to waiting consumers
  while their own `verify` stage finishes. Once `verify` passes, the tarball is repacked and must
  match byte for byte before being advertised in `.reactor/refs/`. If `verify` fails, downstream
  consumers are blocked and nothing built on the candidate is advertised.
- **Worker propagation & isolation:** The CLI passes `CEDAR_TEST_WORKERS` into Angular builds,
  Vitest (`VITEST_MAX_WORKERS`) and Playwright suites. Container browser runs use private anonymous
  volumes (`--rm`) so concurrent isolated copies cannot race on `npm ci` (never run two concurrent
  builds against the same checkout). Every CLI build writes task edges, timelines and durations to
  `.cedar/build-reports/<timestamp>-<id>.json`. Ctrl-C cancels owned subprocess groups; independent
  jobs drain after a test failure.

Per-component `test:ci` stage scheduling is documented in each component's own section:
[CEE/CEF](#cee-running-the-complete-test-gate), [TypeScript Model Library](#cee-building-the-model-library),
and [CED](#ced-testing).

#### Current artifact transport

Like `cedarcli build java` with `~/.m2`, `cedarcli build frontends` always builds from current
local sources with no flag to fall back to registry pins. In each disposable copy, CEDAR
dependencies are rewritten to immutable local tarballs packed from each producer's published output
(`dist/` for the model library, `dist-npm/` for CEE/CED/CEVCD, checkout root for design tokens)
with `npm pack --ignore-scripts` and stored by SHA-256 in `$CEDAR_HOME/.reactor/artifacts` with
atomic refs in `refs/`. Because rewritten manifests no longer match locks, the isolated copy runs
`npm install` and retains the resolved manifests/locks as evidence.

- Every development plan starts with an empty selection and automatically includes transitive local
  producers even for narrow selectors (`cedarcli build this --wd "$PWD"`, `split-frontends`, and
  `server-frontends` without `--server-payload`). Missing or failed producers fail closed.
- `ops/build/frontend-train.json` owns the shared `surfaces` inventory (source directories, reactor
  identities, setup/verify/release commands, integration bundle inputs). Every surface must declare
  verification commands or an explicit `verificationExemption`. Add new surfaces there.
- A successful `cedarcli build frontends` records its exact selection in `.reactor/runtime.json`.
  `cedarcli native start|restart` in the `develop` profile installs those tarballs with
  `npm install --no-save`, comparing actual installed files against the selected tarball and
  removing stale copies first (because npm's hidden lock can name the new tarball while leaving old
  bytes on disk). Verification stays read-only and refuses mismatches.
- Explicitly selected server payloads and immutable build trains install from their committed locks
  and Nexus aliases; neither reads `.reactor/`. Pinned lock composition is verified by each
  repository's CI (`npm ci`) and by `cedarcli check components` / train preflights.

#### Reading reactor evidence

```bash
cedarcli check design-tokens --runtime --strict    # source adoption + read-only reactor comparison
cedarcli check design-tokens --runtime --json --repo cedar-workspace
```

- `.reactor/runtime.json` points to the active immutable build record `.reactor/builds/<SHA256>.json`,
  which stores each repo's Git revision, tracked/non-ignored source fingerprint (including uncommitted
  edits), executed commands, local dependency edges, integration-test sibling hashes, and resolved
  manifests/locks. Disposable copies contain only fingerprinted files (ignored `dist/` directories
  never leak in) and are re-fingerprinted after copying. Identify builds by source fingerprint and
  artifact SHA-256, never by version string.
- Build trains never read local `.reactor/` state: they capture committed, pushed heads and publish
  their own immutable packages.
- **Integration-bundle gotchas:**
  - CED's browser suite enables real-sibling tests via `CEF_BUNDLE` and `PICKER_BUNDLE`; the reactor
    supplies both from its selected immutable packages and keeps extracted bundles **outside** CED's
    checkout, so a sibling's bundle cannot enter CED's build inputs.
  - CEE's container visual gate mounts `$CEDAR_HOME/.reactor/artifacts` read-only at its exact host
    path so `file:` tarballs in the generated lock resolve inside Docker.
  - Fresh model changes can surface mismatches hidden behind older pins (e.g. aligning producer/consumer
    empty-string description defaults so YAML round-trips pass CED's loss-detection guard). Always
    fix the mismatch rather than bypassing the guard or reverting a pin.

### Recording a Pin

This updates checked-in registry dependencies for standalone installs and CI. It is **not** a
prerequisite for a local SNAPSHOT build (`cedarcli build frontends`).

```shell
cedarcli publish components                            # dry-run report of what would move
cedarcli publish components --apply                    # publish, repoint, re-stage
cedarcli publish components --component ced
cedarcli publish components --apply --push --settle    # after a release: all passes, committed
```

Before writing any changes, each apply pass resolves and verifies the build Node version.
Publication, lockfile updates (including isolated installs), retries and restaging all inherit
that Node selection. A dry run or a pass with no changes needs no Node installation.

Components are declared under `components` in `cedar-development/ops/build/frontend-train.json`:

- **Published by CLI (`tokens`, `cevcd`, `ced`):** Built via `npm ci && npm run dist` from clean
  checkouts standing at pushed `origin/develop`, versioned `<base>-dev.<commit-date>.<sha7>`, and
  published to Nexus under `--tag dev` (manifest/lock are temporarily stamped during build and
  restored afterward so nothing is left to commit in the component itself).
- **Followed from CI (`model`, CEE):** Never built or published by `publish components`. Each repo's
  CI publishes `<base>-dev.<date>.<sha7>` on `develop` pushes. CEE's CI writes that version into the
  sources before it builds, so the form's header names the package it came in. The CLI checks Nexus and moves
  declared consumers (`cee.additionalModelConsumers` for model, `ceeConsumer` +
  `additionalCeeConsumers` for CEE). If a run moves a followed component's own pins (e.g. CEE's
  design tokens), it skips following that component until those pin changes are pushed and CI
  publishes the new package.
- **Active-reactor safeguard:** While a local development reactor is active, pin updates use
  `npm install --package-lock-only --ignore-scripts` and skip consumer restaging so running local
  frontends are never rolled back to older registry pins. Activate new local builds with
  `cedarcli build frontends`.
- **Commit/push flags:** Tracked files in target repos must be clean before `--apply`. `--commit`
  commits pin moves (amending unpushed pin commits across passes); `--push` pushes; `--settle`
  (requires `--push`) runs up to 4 passes, waiting up to 30 minutes for CI publication between
  passes after a release.
- **Verify before pushing:** Run `cedarcli test frontends` before committing/pushing moved pins—a
  library change that passes its own CI can tighten rules or size budgets in downstream consumers.
  Build trains also capture CEVCD and CED `develop` heads directly.

## Browser Metadata Editing

Workspace and the combined Template Editor use CEE exclusively for creating and editing metadata
(Settings has no editor-selection toggle; legacy metadata widgets, pagination and spreadsheet views
are removed). The split Template Designer hosts CED/CEFD for template, element and field authoring.

In the combined Template Editor, the Permissions dialog reads its resource report, existing grants
and group directory independently, resolving existing grant principals from the loaded grant
without blocking on the directory response so enabled role controls always send their permissions
`PUT`. Its picker and the Groups page find users with `GET /users?q=` as a name is typed.

## Modern Split Workspace

`cedar-workspace` serves a standalone Angular 22 application on `/`, `/dashboard`,
`/instances/create/:templateId`, `/instances/edit/:id`, `/profile`, `/settings`, `/groups`,
`/categories` and `/privacy`. AngularJS, Bower vendors, RequireJS, Gulp, Karma and Messaging are removed; unknown and
retired URLs return to the dashboard.

### Capabilities and UI contracts

- **Dashboard & navigation:** Table/grid resource listing, search, folder navigation, collapsible
  side panels and Details/Version tabs. Lifecycle actions come from resource reports, not
  listing summaries. Returning from an editor reselects the resource via `?selected=`.
- **Listing filters:** Type, Last modified and version narrow a folder, a search and the shared
  views. More filters adds any of 18 more, each as a chip that stays while it is set. The address
  holds every filter, and the profile keeps each choice except Folder.
  - Inside a folder, a filter from More filters turns the listing into a search of that folder and
    everything below it, and a Folder chip says so. Clearing the last of them returns the listing to
    the folder's own contents.
  - `src/app/more-filters.ts` lists the filters and holds the rules for which of them `/search`
    accepts together. A change to those rules on the server changes that file too. The menu gives the
    reason for a filter it cannot offer.
  - A chip names a person from what they own or made. It says "unknown" for someone with nothing there
    that the viewer can see, because Workspace never reads the directory of every user.
  - On a phone or at 200% zoom a chip can stand low in the window. Opening its popover then scrolls
    the page up as far as the popover needs. `fitPopover` in `src/app/resource-filters.ts` does that.
  - Verify the live flow in `ops/e2e` with `npm run smoke:journey -- <journey>`. Four journeys cover
    the filters: `workspace-more-filters`, `workspace-resource-filters`, `workspace-answer-filters`
    and `workspace-filter-link`. The `search-filters` REST suite asks the server the same questions
    without a browser.
  - The journeys and the suite search the artifacts of `ops/e2e/filter-fixtures.mjs`, which has one on
    each side of every filter. A new filter needs a fixture it finds and one it leaves out, a case in
    the suite, a journey scenario and a state in `ops/e2e/ui-review/filter-definitions.mjs`.
- **Categories:** Details ends with a read-only list of the artifact's categories, each named by its
  path. An artifact without categories shows no such entry. Workspace has no control to attach or
  detach a category. `POST /command/attach-categories` and `/command/detach-categories` do that.
  The Categories page manages the categories themselves and their roles.
  A category belongs to the stored artifact and not to its definition, so no designer shows it.
  Verify the live flows in `ops/e2e` with:
  ```bash
  npm run smoke:journey -- category-tagging category-kinds
  npm run smoke:rest -- categories
  ```
- **Version, Publish & Create Draft:** The Details tab shows derivation and template version/status;
  the Version tab shows latest/next/previous chains with copy buttons. Publish and Create Draft
  validate versions (`>= 0.0.1`; Create Draft strictly later than the published version), confirm
  with Ok without a discard prompt, and preserve the published version's sharing and categories on
  new drafts.
- **Selection deletion & drag-to-bin:** The icon-only bin button retains accessible name
  `Delete (N)`. Dropping onto the bin opens the confirmation dialog (never deletes on drop).
  Selections without folders open a compact confirmation; selections with folders show recursive
  counts and complete inventories using server-issued inventory tokens and fresh content ETags.
  Selected descendants are counted/deleted once under their ancestor; outside template references
  block deletion of that folder. Execution stops at the first failure without claiming rollback or
  auto-retrying; uncertain items require closing, refreshing and re-selecting remaining items.
- **Preview & Try out:** The eye preview opens read-only CEE/CEF; **Try out** remounts editable
  CEE/CEF on an isolated copy whose entries are never saved and are discarded on **Back to preview**
  or close. Downloads remain disabled in Workspace preview (covered by REST downloads and CEE
  controls).
- **Permissions dialog:** Shows owner, direct user/group grants and the caller's own access
  separately. Everyone is Viewer-only; ownership transfer is a separate confirmed user-only action
  gated by `transferOwnership`. Writes use permissions ETags; stale writes display the failure and
  require explicit reload. Capabilities refresh after writes (including self-demotion); ownership
  transfer closes the dialog and refreshes the workspace.
- **User pickers:** The Permissions dialog, the Groups page and the Categories page read every group
  and no users when they open. The picker searches `GET /users?q=` once typing pauses, cancels a
  superseded search and reads further pages when the people already present leave too few to list.
  "No matches" appears only after the search has answered, and a failed search shows an alert.
- **Categories page:** Reached from the actions menu. It shows the whole category tree to every user
  and offers only what the reader's capabilities on the selected category allow: its details,
  deletion, a category beneath it, its roles and its owner. The role choices are Classifier, Editor
  and Manager, and only Classifier for Everyone. A Viewer role already stored is shown and kept. Only
  administrators can add a top-level category, by selecting All categories.
- **Account pages:** Profile (masked API-key create/regenerate/delete), Settings (date preference),
  Groups (standalone Manage/Create layout with independent group and membership ETags, last-admin
  protection, and `GET /groups/{id}/membership/me` fallback leaving status unknown rather than
  implying non-membership on errors), and Privacy. The Groups address keeps the open group in
  `groupId` and the tab in `tab`, so a refresh, Back and a shared link return to them. Clicking the
  empty search box lists the person's own groups from `GET /groups/membership/me`. Leaving the page
  or opening another group asks before it drops unsaved edits. A member who does not administer the
  open group sees its administrators' names and can leave it. Members who share a name are listed
  with their email addresses. A group that was named "Everyone" before the server reserved the name
  is marked as not the built-in group wherever groups are chosen.
- **Operation coordinator:** Owns listing, detail, menu, destination, description and preview
  requests by scope; replacing a selection or closing its owner invalidates late replies and
  failures. Folder navigation retains the last valid destination until a complete new listing
  arrives.

### Metadata Editor host contract

The metadata routes mount CEE on demand, settle read-only permissions before configuration, save
with content ETags and preserve the mounted editor across saves.

- **Layout and focus:** `cedar-metadata-page` uses a full-viewport flex column keeping
  `.metadata-toolbar` and `.metadata-issues` fixed above a dedicated `.metadata-scroll`
  (`overflow-y: auto`) pane, and uses `RevealFocus` so keyboard focus inside CEE's shadow root
  scrolls the full enclosing `.mat-mdc-text-field-wrapper` clear of the sticky header and warning
  summary without triggering scroll-edge target-size clipping.
- **Validation & reveal:** Errors block Save; warnings (missing required values, lists short of
  minimum) remain saveable. Clicking a finding asks CEE to `reveal` its field across pages and
  repeating occurrences. Server JSON Pointer findings join the submitted draft's report and retire
  as soon as the draft changes; unmapped locations retain path and message.
- **Conflicts, access loss & unconfirmed saves:** Conflicts and missing revisions retain edits and
  require explicit confirmed **Reload metadata** (no merge/comparison UI). A 401/403 refusal on an
  existing write offers **Recheck access** (re-enabling Save only if permission returned and the
  opened content/revision still match). Unconfirmed creates settle by the client-minted identity
  via **Check save status** (see [settling a create or version write](#create-outcome-recovery)).
  Unconfirmed updates check the stored artifact/permissions without remounting CEE: an unchanged
  opened revision allows retry; a newer revision matching the submitted snapshot (with new element
  IDs only at template-declared positions) adopts the revision and acknowledges IDs while keeping
  newer edits. Failed identity readback or missing-ETag replies keep newer input and allow retrying
  **Check save status** (blocking writes until verified; confirmed creates with failed identity
  readback still require reload). First save replaces the create URL via Angular routing without
  remounting CEE.
- **No reload draft retention:** Tab-reload `sessionStorage` draft retention, component
  `captureDraft()` / `restoreDraft()` APIs, and **Restore draft** banners have been removed from
  both Workspace Metadata Editor and Template Designer (see [FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#ced)).
  In-session recovery state stays in memory while the page remains open.

### Build, CSP, staging and verification

```bash
cedarcli native start frontend workspace     # native stack server
# Direct build commands in cedar-workspace (with native profile / Node 26.15.1):
npm run build                                # Angular production build
npm run build:deployment                     # configure + assemble native server payload
npm run copy:cee                             # refresh only the staged CEE bundle
npm test                                     # Angular/Vitest + plain-JS Keycloak/staging/package Node tests
npm --prefix browser test                    # hermetic Chromium/Firefox/WebKit browser suite
```

- **Atomic staging:** Angular builds outside the served tree, copies new assets, retains only the
  immediately preceding build's assets (tracked in `app/workspace-build/staged-files.json`) so open
  tabs can load lazy chunks, removes older files, and atomically replaces `app/index.html`.
  `cedarcli build split-frontends` retains the explicit native deployment path.
- **CSP:** `src/index.html` embeds the Content Security Policy via `<meta>`: scripts restricted to
  same-origin (plus configured Google Analytics), zero inline scripts or event handlers (no inline
  critical CSS), and no workers. During staging, `tools/keycloak-silent-sso.mjs` adapts only the
  silent iframe transport in the pinned Keycloak client. Its script-free `/silent-sso-return.html`
  allows the parent to read the response in a sandbox without script permission. Keycloak still
  validates the response. On an adapter upgrade review its silent check and the source digest
  before staging. Keep `silent-check-sso.html` and its external script for older clients.
  A CEE built with a model library before 1.0.42 starts a pattern worker, so it cannot check patterns here.
- **Design tokens:** Participates in `cedarcli check design-tokens --strict` and CI adoption gates.
- **Live-stack E2E commands** (run from `cedar-development/ops/e2e` against a running native stack;
  see `ops/e2e/journey-scenarios.json` for the complete registered scenario inventory and
  [BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md#what-the-suites-actually-cover) for lane architecture and
  coverage):

  ```bash
  npm run smoke:workspace:modern:full                # Workspace + CED host + account + lifecycle journeys (parallel lanes; add `-- --lanes=1` for serial)
  npm run smoke:workspace:modern                     # Workspace journey alone
  npm run smoke:ced-host                             # split CED/CEFD host journey
  npm run smoke:account:all                          # Profile, Settings, Groups, Privacy (or `npm run smoke:account -- profile|settings|groups|privacy`)
  npm run smoke:workspace:lifecycle                  # logout and retired-route checks
  npm run smoke:journey -- <scenario-names...>       # focused registered journeys (e.g. access-recheck, save-status, uncertain-create, pinned-branch)
  npm run smoke:metadata-targets -- --output=/abs/new-dir  # Metadata Editor scroll-pane target-size & focus-reveal check
  npm run smoke                                      # legacy AngularJS journey for cedar.metadatacenter.*
  ```

  For hermetic bulk-delete and bulk-move outage recovery matrices against a built Workspace, run in
  `cedar-workspace`:

  ```bash
  npm --prefix browser test -- bulk-delete-recovery.spec.mjs bulk-move-recovery.spec.mjs
  ```

  Each smoke run removes its isolated fixtures and writes failure screenshots/logs to its run
  evidence directory (printed at completion). See `cedar-workspace/README.md` for request contracts
  and direct build details.

## Bundle Sizes and Duplicated Code

`cedarcli check frontend-sizes` verifies built payloads for Workspace, OpenView, Bridging and
Monitoring (and runs automatically in the reactor and immutable trains after browser checks):

```bash
cedarcli check frontend-sizes
cedarcli check frontend-sizes --surface openview --root /path/to/cedar-openview-src --report /tmp/payload.json
```

Each application has a limit on its initial download and on its total download, raw and at gzip
level 9. They live under `payloadBudget` in `ops/build/frontend-train.json`. Initial counts follow
`<script>`/`<link>` tags and static imports in `browser-stats.json`; total inventory includes dynamic
imports and copied component scripts (assets counted once per URL; missing files, external URLs or
exceeded limits fail the gate). Workspace's total covers the two component bundles it serves, CEE and
CEVCD, so its gate copies both before measuring. Angular also enforces the `initial` budget in each
application's `angular.json` when it builds.

Each packaged component enforces raw and gzip ceilings of its own, for its standalone and host-fonts
bundles. They live in `cedar-embeddable-editor/visual/check-bundle-size.mjs`,
`cedar-embeddable-designer/scripts/check-bundle-size.mjs` and
`cedar-embeddable-value-constraint-designer/scripts/check-bundle-size.mjs`. Never raise limits to
accommodate unexplained growth.

**Key packaging rules that keep bundles within budget:**

- **Hosted WOFF2 fonts vs standalone bundles:** Workspace, OpenView, Bridging, Monitoring and
  Template Designer register `CEDAR Roboto` 400/500 via `fonts-hosted.css` (content-hashed WOFF2
  unicode subsets) and load component `*.host-fonts.js` bundles (or coordinated integration modules)
  that omit embedded base64 fonts. Standalone component bundles retain embedded fonts for zero-setup
  external embedding. Missing font subset files fail the size gate.
- **Modular ESM model tree:** `cedar-model-typescript-library` exposes `module: esm/index-namespace.js`
  with browser mappings for `/policy` and `/schema` so tree-shakers drop unused readers/writers/YAML
  code. `npm run test:package` enforces narrow-import size ceilings and format parity across CJS,
  ESM and UMD; `npm run build:watch` rebuilds all formats together.
- **Lazy routes and deferred components:** Workspace defers CEE and lazy-loads Profile, Settings,
  Groups, Privacy and Logout; Monitoring lazy-loads diagnostics; OpenView folder listings and
  Bridging's landing page defer CEE; legacy Template Editor loads CEE, CKEditor and the full model
  UMD on demand. Template Designer combines CEE, CEVCD and CED into one coordinated runtime graph
  with RDF processors deferred (see [Template Designer Shared Runtime](#template-designer-shared-runtime)).
- **Inspecting growth:** Build an isolated production copy with `--stats-json` (Angular 22 emits
  `browser-stats.json`) and sum `outputs[*].inputs[*].bytesInOutput` by package, not raw input file
  sizes. Files merely present on disk (source maps, superseded hashed bundles) are not browser
  downloads.

## Seeded history tests

See the [generated-history overview](TESTING-RUNBOOK.md#generated-histories-and-fuzzing) for how
bounded histories fit into ordinary gates. The table and commands below identify each suite and how
to scale or replay explorations.

| Repository | Generated histories and independent checks |
| --- | --- |
| `cedar-embeddable-designer` | Tree edits, moves, copies, deletes, defaults and serialization against a plain adjacency model with immutable snapshot checks; deferred terminology replies checking intent ownership, recovery, dirty state and save blocking. |
| `cedar-embeddable-editor` | Nested occurrence and attribute operations against plain data; host assignments checking claims, atomic rejection, owned snapshots and editor isolation; timed controlled-term and external-authority lookup histories. |
| `cedar-model-typescript-library` | Nested schema and instance serialization checking authored content and JSON/YAML stability (instance YAML intentionally omits context and unfilled slots). |
| `cedar-workspace` | Metadata create/edit histories comparing draft, acknowledged baseline, revision and recovery requirements against a plain reference model. |
| `cedar-embeddable-value-constraint-designer` | Search and hierarchy histories mixing response order, paging, release selection, source/endpoint changes, constraint replacement, selection and recreation. |

Run extended explorations from the owning repository (with the native profile / Node 26.15.1):

```bash
# CED: editing histories & manually scheduled terminology replies
CEDAR_FUZZ_RUNS=2000 npm test -- --watch=false --include='**/editing-history.fuzz.spec.ts'
CEDAR_FUZZ_RUNS=2000 npm test -- --watch=false --include='**/terminology-history.fuzz.spec.ts'

# CEE: occurrence/attribute/host-assignment histories (domain suite) & lookup histories (unit suite)
CEDAR_FUZZ_RUNS=2000 npm run test:domain -- src/app/modules/shared/util/occurrence-history.fuzz.spec.ts src/app/modules/shared/util/host-input-history.fuzz.spec.ts
CEDAR_FUZZ_RUNS=2000 npm test -- src/app/modules/input-types/components/lookup-history.fuzz.spec.ts

# Workspace: metadata creation and editing histories (100/mode by default)
CEDAR_FUZZ_RUNS=2000 npx ng test --watch=false --include='**/metadata-history.fuzz.spec.ts'

# CEVCD / term picker: search, hierarchy and selection histories (100 by default)
CEDAR_FUZZ_RUNS=2000 npx ng test --watch=false --include='**/picker-history.fuzz.spec.ts'

# Model library: instance and schema serialization cases
CEDAR_FUZZ_RUNS=1000 npm test -- --runInBand SerializationFuzz
```

`CEDAR_FUZZ_SEED=<n>` replays a single seed. A failure prints the seed and a shrunk command list
preserving the assertion-message signature (a debugging aid, not a proof of global minimality).
Async suites use deferred promises / fake clocks and two editors for isolation. Preview-answer
carry tests use their own `CARRY_FUZZ_RUNS` and `CARRY_FUZZ_RUN` variables.

## Mutation Testing

Use `cedarcli test mutate <repo>` under the shared
[mutation-testing policy](TESTING-RUNBOOK.md#mutation-testing) (`--since`, `--target`, `--plan`
run diff-scoped or targeted Stryker for TypeScript or PIT for Java in an isolated scratch copy;
Java details are in [BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md#mutation-testing)). Stryker is outside
normal build, CI and release gates, and no repository declares it as a dependency.

### Angular Repositories

Workspace, CED, CEVCD, OpenView, Monitoring and Bridging run their unit suites through `ng test`,
which compiles the specs and starts Angular's test environment. Stryker's Vitest runner does neither, so `cedarcli test mutate`
gives Stryker the `ng test` command to run for each mutant. Stryker then learns only whether the
command passed, and cannot choose the tests that cover a mutant.

The command chooses the specs instead. By default each mutant runs every spec that imports a target
directly. When no spec imports one of the targets, each mutant runs the whole suite, which takes far
longer. `--plan` lists the specs, and `--spec` replaces them:

```bash
cedarcli test mutate cedar-workspace --target src/app/listing-filters.ts --plan
cedarcli test mutate cedar-workspace --target src/app/resource-filters.ts:38-48
cedarcli test mutate cedar-workspace --target src/app/category-tree.ts --spec 'src/app/categor*.spec.ts'
```

A score from chosen specs is a lower bound, since a spec outside the list could catch a survivor.
Each mutant costs a build and a test run, about seven seconds for one Workspace spec, so target the
lines under study.

OpenView, Monitoring and Bridging run their specs in headless Chromium. A page cannot read the
environment variable in which Stryker names the active mutant, so the command puts it in the page
through a Vitest configuration of its own. Name these repositories as usual and give targets relative
to their `-src` directory:

```bash
cedarcli test mutate cedar-monitoring --target src/app/resource-address.ts
```

A run that catches no mutant exits non-zero as inconclusive. Either the specs check nothing in the
targets, or they never ran the changed code.

### Specs That Render No Component

An Angular spec that renders no component can run in plain Vitest, where Stryker sees which tests
cover each mutant and runs only those. On CED's `core/model` code, a run of 1,517 mutants
took about eight minutes that way, against an estimated ninety through `ng test`. Work in a
[scratch copy](#running-stryker-manually-in-a-scratch-copy), install
`@stryker-mutator/vitest-runner@10.1.1`, and give Stryker a Vitest configuration that lists the
specs:

```js
// vitest.plain.mjs
export default {
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: ['plain-setup.ts', 'src/test-setup.ts'],
    include: ['src/app/core/model/**/*.spec.ts', 'src/app/core/services/template.service.spec.ts'],
    maxWorkers: 4,
  },
};
```

```ts
// plain-setup.ts starts the test environment that `ng test` starts itself.
import '@angular/compiler';
import { getTestBed } from '@angular/core/testing';
import { BrowserTestingModule, platformBrowserTesting } from '@angular/platform-browser/testing';
getTestBed().initTestEnvironment(BrowserTestingModule, platformBrowserTesting());
```

CEVCD has no `src/test-setup.ts`, so leave that entry out there. A spec that renders a component
fails with "is not resolved", because plain Vitest does not load its template and styles. Leave such
a spec out, and before treating a survivor as a gap, check whether a spec you left out covers the
file.

### CEE's Two Suites

CEE tests its logic in the unit suite and in the domain harness, and `cedarcli test mutate` runs only
the unit suite. Mutate the serializer, the deserializer, carried answers and validation in a scratch
copy with both, and count a mutant as caught when either suite catches it. Three details make the
harness run there:

- Name the scratch directory `cedar-embeddable-editor`, since the harness configuration matches paths
  on that name.
- Set `"inPlace": true` in `stryker.config.json`, and `"vitest": { "configFile":
  "harness/vitest.config.ts" }` for the harness run.
- Link `harness/node_modules/vitest` to `../../node_modules/vitest`, so that the runner and the specs
  load one copy of Vitest.

### Running Stryker Manually in a Scratch Copy

When you need custom `stryker.config.json` tuning outside `cedarcli test mutate`, archive a clean
commit into a temporary directory and install Stryker 10.1.1 with `--no-save`:

```bash
SCRATCH=$(mktemp -d)
git -C "$CEDAR_HOME/cedar-model-typescript-library" archive HEAD | tar -x -C "$SCRATCH"
cd "$SCRATCH"
npm ci
npm install --no-save @stryker-mutator/core@10.1.1 @stryker-mutator/jest-runner@10.1.1
# For CEE's domain harness, use @stryker-mutator/vitest-runner@10.1.1.
# Angular repositories take no runner package.
```

Write `stryker.config.json` targeting the specific files under study:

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

Run `npx stryker run > stryker.log 2>&1`. Reports land in `reports/mutation/` (`mutation.html` and
`mutation.json`).

### Stryker Settings That Matter

- **`coverageAnalysis: "perTest"`:** Records which tests cover each mutant during the dry run and
  runs only those tests per mutant instead of the whole suite.
- **`ignoreStatic: true`:** Skips top-level static mutants that no single test can be credited with
  covering; ignored mutants do not count toward the score.
- **`incremental: true`:** Reuses unchanged mutant results via `incrementalFile`; pass `--force` to
  re-evaluate every mutant.
- **`concurrency`:** Number of runner processes (e.g. 14 on the 16-core workstation). Always drop
  the underlying test runner's own workers to 1 so runners do not oversubscribe cores.
- **Jest reporter override (`jest.stryker.config.js`):** The model library's `jest.config.js`
  enables `scripts/test-monitor-reporter.cjs`, which would write a report per mutant per runner.
  Override it in the scratch copy:
  ```js
  const base = require('./jest.config.js');
  module.exports = { ...base, reporters: ['default'], maxWorkers: 1 };
  ```

<a id="cee"></a>

## Embeddable Editor (CEE/CEF)

Build, run and test **CEE** (`cedar-embeddable-editor`) locally. CEE is a standalone Angular web
component and does **not** require the CEDAR stack running (commands below run on Node 26.15.1;
only canonical Java validation requires JDK 21). Verify any deployed CEE copy by its served
bundle's SHA-256 rather than its displayed version label. See
[FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#cee) for open CEE work and
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md) for running the full local stack.

### Running the App

```bash
npm install && npx ng serve
```

Open `http://localhost:4400/`. The developer app loads bundled fixtures from
`src/assets/cee-demo/demo/template.json` and `metadata.json` (`18-real-nested`, covering 23 field
types across two pages) and renders `<cedar-embeddable-field>` below the form using
`src/assets/cee-demo/demo/fields.json` so individual widgets and `fieldObject` reassignment can be
inspected without a surrounding form. Dev-mode settings (terminology/bridge URLs, offered
languages, read-only flag) live in `src/app/app.component.dev.ts`.

### The Two Elements

One bundle registers two custom elements from one bootstrap (`defineCustomElementOnce` and
`bootstrap-once.ts` claim a single page-wide slot so two versions cannot coexist):

- `<cedar-embeddable-editor>` renders a template as a form.
- `<cedar-embeddable-field>` renders a single field artifact by wrapping it in a synthetic
  one-field template (`util/single-field-template.ts`, URN `urn:cedar:cee:single-field-template`).
  Editable CEF exposes the bare widget (`CedarFieldWidgetComponent`); read-only CEF owns the full
  field presentation (`CedarFieldPresentationComponent`: label, type, description, constraints,
  choices, sources, defaults and supplied values). Because standalone field artifacts cannot declare
  `requiredValue`, hosts pass `required` in configuration (and `suppressEmptyFieldErrors` to mute
  empty-field errors). Values cross the boundary as the `CedarEmbeddableFieldValue` discriminated
  union in `cee-public-api.ts` (attribute-value fields are read-only at this boundary).

### Styling and Material Adapter

CEE consumes `@org.metadatacenter/cedar-design-tokens` via `@use
'@org.metadatacenter/cedar-design-tokens/tokens' as tokens` (see
[Design Tokens and Surface Inventory](#design-tokens-and-surface-inventory)); `src/_cee-layout.scss`
keeps only CEE-specific card geometry. Keep `@org.metadatacenter/cedar-design-tokens` in
`devDependencies` so the published npmjs manifest never names a Nexus-only scope (see
[NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md)).

The Material adapter uses M3 `mat.theme()` with explicit light color roles and shared px typography,
emitted at each CEE/CEF shadow host so overlays inherit it. Override mixins preserve 36px compact
controls, 48px comfortable fields, 28px editable choice rows and 16px top padding on attribute
name/value inputs. `THEMING.md` documents the visual contract and `STYLING.md` the public
`--cedar-control-*` properties (`--mat-*` remains private).

### Building the Web Component

```bash
npm run build:production
npm --prefix visual run bundle
```

`npm run build:production` runs `scripts/compile-shadow-root-styles.mjs` first so the shared
`shadow-root.scss` is compiled once into `dist-styles/shadow-root-css.ts` and injected by
`ShadowRootStyles` rather than duplicated into both element definitions (never run bare `ng build`,
which skips this step). `npm --prefix visual run bundle` runs `visual/resolve-build-output.mjs` to
flatten Angular's ESM chunks via esbuild into `visual/public/cedar-embeddable-editor.js` plus a
sidecar SHA-256/byte manifest (never concatenate ES module chunks with `cat`: colliding top-level
names fail at runtime with `Cannot read properties of undefined (reading 'lFrame')`).

<a id="cee-running-the-complete-test-gate"></a>

### Running the Complete Test Gate

First-time setup installs root and harness dependencies (the model library resolves anonymously
from BMIR Nexus; visual tests run inside Playwright's Docker image with no local browser install):

```bash
npm ci
npm --prefix harness ci
```

Run the canonical non-interactive verification gate from the CEE repository root:

```bash
npm run test:ci
```

`scripts/test-gate.mjs` overlaps independent build, domain, unit, lint and type-check stages within
`CEDAR_TEST_WORKERS` (giving domain and unit tiers two workers each when the budget permits). The
Angular build and `test:coordinator` remain ordered because they share Angular's cache; the domain
harness uses its own Vite cache and `harness/coverage/`. Once those stages pass,
`test:visual:prebuilt` runs the container browser/pixel suite against the built bytes, followed by
`package:npm:prebuilt`, which stages `dist-npm/` and verifies byte-for-byte reproducibility. In the
reactor, CEE builds, bundles and stages in its `package` phase and then runs `test:ci:prebuilt`
against those exact bytes (`test:ci:nonvisual:prebuilt` omits only the visual stage;
`CEDAR_TEST_WORKERS=1` serializes execution). Domain fixtures are vendored in `harness/fixtures/`.

<a id="cee-getting-a-local-build-into-the-frontends"></a>

#### Getting a Local Build into the Frontends

For a complete current-source build across all hosts, use [the reactor](#the-reactor)
(`cedarcli build frontends`). For a focused single-host edit loop, stage `dist-npm/` with
`npm run package:npm:prebuilt`, symlink the consumer's `node_modules/cedar-embeddable-editor` to
`$CEDAR_HOME/cedar-embeddable-editor/dist-npm/cedar-embeddable-editor` (do not overwrite an active
reactor selection), and refresh the host's served copy:

| Host | Refresh step after swapping package/symlink | Served path to verify |
| --- | --- | --- |
| `cedar-workspace` | `npm run copy:cee` (no restart needed in native dev) | `/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js` (or `.host-fonts.js`) |
| `cedar-template-editor` | `npx gulp copy:cee` (with native profile sourced) | `/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js` |
| `cedar-openview` | `cedarcli native restart frontend openview` (or `npx ng build`) | `/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.host-fonts.js` |
| `cedar-bridging` | `cedarcli native restart frontend bridging` | `/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js` (or `.host-fonts.js`) |

A running `ng serve` does not pick up a `node_modules` swap without a restart; if OpenView still
serves stale bytes after restarting, clear its Angular cache (`rm -rf cedar-openview-src/.angular/cache`)
and restart again. Always verify the served bytes by SHA-256 against the matching variant in
`dist-npm/` (standalone and `.host-fonts.js` intentionally differ; `window.cedarEmbeddableEditorVersion`
reports only the version label, not content identity). In a reactor build the headers of CEE and CED
show the base version and `-local`, as in `2.0.54-local`, because the package's own version carries
the date and commit of the last published build:

```bash
curl -s http://localhost:4220/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.host-fonts.js | shasum -a 256
curl -s http://localhost:4340/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
curl -s http://localhost:4200/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
curl -s http://localhost:4201/third_party_components/cedar-embeddable-editor/cedar-embeddable-editor.js | shasum -a 256
shasum -a 256 $CEDAR_HOME/cedar-embeddable-editor/dist-npm/cedar-embeddable-editor/cedar-embeddable-editor*.js
```

Note that committed `cedar-openview-dist` and `cedar-bridging-dist` directories are only updated by
a train or release publication, so checking them after a local deploy will show an older hash while
the live servers are current.

**Registry dev packages:** CEE's CI automatically publishes scoped development snapshots
(`@org.metadatacenter/cedar-embeddable-editor@<next>-dev.<date>.<sha>`) to Nexus on green pushes
to `develop`, and `cedarcli publish components` advances consumer pins (see
[Recording a Pin](#recording-a-pin)). If you ever must publish a dev snapshot manually, `scripts/npm-package.mjs`
selects the Nexus scope from `-dev.` in the version, always dry-run first and pass `--tag dev`
explicitly (npm 11 ignores `publishConfig.tag`), and never publish unscoped to Nexus. When advancing
pins in `cedar-component-demo`, run each demo's own tests (they assert the accessible Download
button rather than Material icon ligatures, since CEE renders SVG icons).

<a id="cee-auditing-what-ships"></a>

#### Auditing What Ships

```bash
npm run audit:prod
```

This runs `npm audit --omit=dev --audit-level=high` as a separate CI step after `test:ci`—not
inside `test:ci`, so a newly disclosed upstream advisory cannot break unrelated PRs.

- **Install-script policy:** The reactor, server-payload builds, consumer-demo gate, train and
  frontend CI all install with `NPM_CONFIG_STRICT_ALLOW_SCRIPTS=true`. Any locked package carrying
  an install script must be explicitly approved at its exact version in `allowScripts` (inspect
  `npm view <pkg>@<ver> scripts` before updating an approval). After lockfile changes, run
  `cedarcli publish baselines --refresh` and review the `ops/build/frontend-train.json` diff.
- **Never run `npm audit fix --force`:** npm's forced resolution downgrades Angular tooling by
  major versions. When `npm audit fix` declines a semver-compatible patch because a newer major
  exists, install the patched version explicitly by name.
- **Reachability and release timing:** Evaluate whether CEE reaches a flagged code path and record
  the reasoning in the commit message. Because dependency changes that alter compiled bundle bytes
  require a fresh public release to stay byte-equivalent with the train, time non-urgent bumps
  against the release calendar rather than mid-release.
- **`@ngx-translate/core` 18.1 gotcha:** Never call `reloadLang`, which clears the stored map and
  emits an empty map before fetching. Fetch via the translation loader and replace via
  `setTranslation` so the map updates once.

#### What CI Runs

`.github/workflows/test.yml` runs `prepare` (build, package check, upload `dist`), concurrent
`gates` (lint, strict no-emit `typecheck` across source/harness/visual, unit, coordinator, domain
coverage and `audit:prod`), four balanced `visual` shards (`--shard=1/4`..`4/4`, `fail-fast: false`,
zero retries, failure screenshots retained 14 days, `CEDAR_TEST_TRACE=on` for full traces), and
`visual-coverage`.

- **Balanced sharding & union gate:** `visual/shards/reporter.ts` assigns cases by mean duration in
  `visual/shards/durations.json`. `visual-coverage` verifies that the four shards cover the exact
  discovered inventory once with zero unapproved skips (`visual/shards/allowed-skips.json`, empty
  today) and zero retries. Refresh duration estimates from four passing shard reports using
  `visual/shards/check-results.mjs` and `visual/shards/update-durations.mjs`. Keep visual specs
  fully parallel (no shared-state serial journeys across cases).
- **Containerized ARM64 baselines:** CI runs on `ubuntu-24.04-arm` and invokes
  `visual/run-in-container.sh` (`linux/arm64` Playwright image) so laptop and CI share identical
  glyph rasterization with a zero-pixel diff budget. An x86_64 runner or Playwright image upgrade
  can move baselines simultaneously; run all four container suites (CEE, CED, CEVCD, Workspace)
  before accepting any Playwright image bump.
- **Lint policy:** ESLint 10 flat config (`eslint.config.mjs`, `angular-eslint` 22,
  `typescript-eslint` 8) runs inside `test:ci`. Four Angular rules are intentionally off:
  `prefer-control-flow`, `prefer-inject`, `prefer-standalone`, and
  `prefer-on-push-component-change-detection` (CEE mutates model objects in place under `Eager`
  change detection; enabling OnPush would break view updates). After any lint toolchain upgrade,
  re-verify with deliberate probes that `eqeqeq`, `banana-in-box`, `no-unused-vars` and
  `prettier/prettier` still fail.

<a id="cee-running-the-domain-test-harness"></a>

### Running the Domain Test Harness

```bash
npm run test:domain                                           # full domain suite
npm --prefix harness run test:watch                           # watch mode
npm --prefix harness run test -- harness/test/controlled-terms.spec.ts  # single file (paths relative to repo root)
```

<a id="cee-coverage"></a>

#### Coverage

```bash
npm run test:domain:coverage
```

`test:ci` enforces grouped floors over the four domain directories (`shared/factory`,
`shared/handler`, `shared/util`, `shared/validation`: 90% statements / 85% branches; ignore the
whole-`shared/` aggregate, which includes Angular services/pipes outside the harness) plus focused
file tripwires: `ActiveComponentRegistryService` (75%/65%), `TemplateRepresentationFactory`
(95%/95%), and in the root unit suite `ArtifactInputCoordinator` (90%/85%),
`WrapperConfigCoordinator` (95%/95%), and the wrapper (70%/60%). Vitest 4 uses AST-aware branch
remapping, so branches sit below statements; inspect the *never-called-function* list alongside
percentages.

#### Format Independence and Instance Lifecycle Contracts

- **YAML/JSON format independence:** `harness/test/format-independence.spec.ts` and
  `harness/test/instance-output.spec.ts` verify identical forms and emitted instances across all 37
  corpus templates whether read from JSON or YAML.
- **Legacy `"@id": ""` occurrence compatibility:** At the input boundary, CEE clones the host
  object (never mutating caller input) and converts blank element-occurrence `@id` values to `null`
  so a normal server `PUT` can mint repository IDs (`harness/test/occurrence-identity.spec.ts`). Do
  not widen this exception: blank root IDs, link/term IDs, new-instance blanks and strict model
  readers remain errors.
- **Fail-closed intake & single owners:** `ArtifactInputCoordinator` builds candidate
  `DataContext`/`HandlerContext` before advancing the revision; rejected inputs send an error via
  `eventHandler`, render no empty form, and preserve set-once claims. `WrapperConfigCoordinator`
  reapplies the accepted config across replacements. `eventHandler.ready()` fires once on first
  successful render (attach listeners before assigning artifacts). `RenderSchedulerService` owns
  model-to-widget syncing via `afterNextRender` generations—never add local `setTimeout` workarounds.
- **Mutation reporting & dirty tracking:** `HandlerContext` reports mutations to the wrapper, which
  diffs serialized state and quality reports before emitting composed, bubbling `change`
  (`CeeChangeDetail`) and `eventHandler.valueChanged` (`visual/tests/host-change.spec.ts`).
  Canonical loads emit no change; temporal storage normalization does. Hosts own dirty tracking.
- **Teardown, navigation & validation:** Use `takeUntilDestroyed` with `DestroyRef` for Angular
  subscriptions and pending widget work (authority/term debounces, autocomplete closings, hints);
  coordinator tests verify the scoped registry returns to zero on repeated teardown.
  `HandlerContext.multiInstanceObjectService` is the sole owner of cursor state
  (`view-sync.spec.ts`, `pagination-invariants.spec.ts`). `HandlerContext.validation` walks the raw
  instance independent of cursors (`report-locations.spec.ts`, `validation-state-matrix.spec.ts`,
  `validation-state.coordinator.spec.ts`): missing requirements, minimum counts, provisional
  attribute rows and out-of-range well-formed values are `warning`; malformed typed values/attribute
  names, missing structural properties and inconsistent template constraints are `error`. JSON
  recovery preserves malformed field IRIs and defaults for correction while envelope IDs and YAML
  remain strict.

<a id="cee-checking-output-against-the-cedar-model"></a>

### Checking Output Against the CEDAR Model

Domain tests check CEE against itself; conformance checks verify instances against the CEDAR model.
A CEDAR template *is* a Draft-04 JSON Schema for its instances, and
`cedar-model-validation-library` (`CedarValidator.validateTemplateInstance`) is the canonical
arbiter (see [BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md#comparing-the-two-model-libraries) for the
full cross-library concordance workflow).

**Canonical Java check on one artifact (JDK 21):**

```bash
ops/artifacts/cedar_validate.sh instance path/to/template.json path/to/instance.jsonld
ops/artifacts/cedar_validate.sh template path/to/template.json   # also: element, field
```

`cedar_validate.sh` locates `cedar-model-validation-library` via `$CEDAR_HOME`, then
`CEDAR_VALIDATION_LIB`, then the sibling checkout (auto-discovering JDK 21 if `JAVA_HOME` is unset),
recompiles automatically when `src/main` or the POM is newer, caches the classpath under `target/`
(~0.3s/check after first run), and re-derives exit codes reliably (`0` valid, `1` invalid, `2`
could not run—the Java mains exit `0` even when invalid; ignore `scripts/validate-*.sh` inside
`cedar-model-validation-library`, which do not run). Rejection output names the exact JSON Pointer:

```text
Instance is invalid. Found 1 error(s)
[ERROR]: object has missing required properties (['@id']), location: /
```

To run the Java library's own suite: `cd ../cedar-model-validation-library && export JAVA_HOME=$(/usr/libexec/java_home -v 21) && ./mvnw test`.

**Dual-validator harness check (runs in `test:domain` and `test:ci`):**

```bash
npm --prefix harness run test -- \
  harness/test/instance-conformance.spec.ts \
  harness/test/instance-schema-population.spec.ts
```

`harness/src/instance-conformance.ts` runs both `validateWithModel` (TypeScript `InstanceValidator`)
and `validateWithRawSchema` (`ajv-draft-04` against untouched Draft-04 JSON, catching model
normalizations that hide raw schema failures such as array-vs-object mismatches). Both must report
zero errors across all 37 corpus templates and the populated cardinality matrix;
`template-consistency.spec.ts` also checks corpus array declarations. When TypeScript checks leave
a model question in doubt, run `ops/artifacts/cedar_validate.sh` and record the Java verdict beside
the regression (as in `harness/test/cardinality.spec.ts`).

| Situation | Check to run |
| --- | --- |
| Changing emitter, envelope or `data-object-builder.handler.ts` | Harness conformance specs (`test:domain` / `test:ci`) |
| Upgrading model library or resolving a schema dispute | `cedar-model-validation-library` Maven suite + `ops/artifacts/cedar_validate.sh`, recording the tie-break |
| Verifying whether a production artifact will be accepted | `ops/artifacts/cedar_validate.sh` (the authoritative gate) |

<a id="cee-running-the-visual-baseline"></a>

### Running the Visual Baseline

```bash
npm run test:visual                         # build dist/, prepare fixtures, run containerized Playwright
# Or from visual/ after a production build:
cd visual && npm run prepare:all && npm test
```

`npm test` refuses to run if `../dist` is newer than `visual/public/`. Specs are split by contract:
`render.spec.ts` (visual/layout matrix), `temporal.spec.ts` (time-picker/normalization),
`host-change.spec.ts` (public mutation events), and shared host driver `tests/support/host.ts`.

To accept an intentional visual change inside the pinned Linux container (never use host-side
`npm --prefix visual run update`, which records `-darwin` baselines CI ignores):

```bash
npm run update:visual
```

#### Pixel baseline checks

The containerized screenshot suites (CEE, CED, CEVCD and Workspace) permit **zero differing pixels**
at a 0.02 color threshold. Never restore a percentage budget. A passing baseline proves pixel
agreement with the committed PNG, not design approval—review every changed PNG before committing.
If a stale baseline must be forced fresh:

```bash
rm visual/tests/render.spec.ts-snapshots/07-timezone-*.png
npm run update:visual
npm run test:visual:prebuilt
```

After a shared change (such as a design-token update) touches many baselines, triage all changed
PNGs before committing from the owning repository root:

```bash
node $CEDAR_HOME/cedar-development/ops/testing/review-visual-baselines.mjs --crops /tmp/baseline-crops .
```

The tool separates pure neutral **tone shifts** from **mixed changes** (listing mixed changes first
and writing 3-way magenta diff crops when `--crops` is passed; `--json` outputs machine-readable
findings; `--base` selects another revision). Inspect every mixed change and at least one image per
tone shift. Also watch for dependency patches that shift layout (e.g. Angular Material chip touch
targets or overlay animation `fill: forwards`): decide explicitly whether to preserve CEE's layout
overrides (`src/_cee-material-theme.scss`, `src/styles-own.scss`) or re-record a pure rasterization
shift.

For cross-application UI capture, independent LLM/human review and the triage board, see
[Independent UI Review](#independent-ui-review).

### Running the Angular Unit Tests

```bash
npm run test:unit:ci       # headless Vitest units + per-file widget & coordinator coverage floors
npm run test:coordinator   # Angular native Vitest + TestBed real wrapper -> editor -> renderer tree
```

Root `npm test` excludes `*.coordinator.spec.ts`; put `TestBed` specs under `*.coordinator.spec.ts`
(enforces 45% statements / 35% branches / 55% functions / 45% lines on coordinator files).

#### Which Stage Sees a Widget Defect

| Layer | What it observes | Put checks here for |
| --- | --- | --- |
| Domain harness (`harness/`) | Pure functions & model shapes (`ClockTime`, `CedarTemporalValue`, `field-spec`, `read-only`, `download-content`) | Pure value/serialization/model decisions |
| Root unit (`npm test`) | Widget classes with stub collaborators | Widget decision logic & family invariant tables |
| Coordinator (`test:coordinator`) | Compiled Angular markup, bindings & teardown | Template bindings, `mat-error` projection, lifecycle teardown |
| Browser (`test:visual`) | Shipped bundle, shadow DOM, real browser events & downloads | Rendered layout, host events, read-only specs, exports |

Follow three widget-testing rules:
1. **Drive the widget like the browser** (send real events rather than calling internal methods—Angular
   `FormGroup.get` dot-splitting, `addControl` retention and Material checkbox click ordering only
   surface through events).
2. **Stub production shapes faithfully** (a stub with shapes no widget produces hides broken
   validators even at 100% coverage).
3. **State shared invariants once in the table-driven specs** under `input-types/components/`:
   `input-control-binding.spec.ts`, `emptying-a-field.spec.ts`, `required-field-emptied.spec.ts`,
   `read-only-events.spec.ts`, and `paging-between-occurrences.spec.ts`. Add new widgets to every
   table.

Constraint errors display immediately via `holdsConstraintError` (`edited-field-error-state-matcher.ts`),
while empty required fields wait for edit or host `reveal` (`revealedControls()`). Non-control
report problems render in `app-cedar-field-problems`; add any new problem code to
`visual/tests/stored-problems.spec.ts`.

### Troubleshooting

- **`ng` refuses to run or `npm install` fails with engine errors:** Check `node -v`; CEE requires
  Node 26.15.1.
- **Harness `SyntaxError: Invalid or unexpected token` on line 1 of a CEE file:** Check `oxc`
  decorator settings (`decorator.legacy`, `assumptions.setPublicClassFields`,
  `typescript.removeClassFieldsWithoutInitializer`) and `TRANSFORM` patterns in
  `harness/vitest.config.ts`. Vite 8 ignores `esbuild` blocks.
- **Harness `No handler function exported from .../vitest/dist/worker.js`:** Root and `harness/`
  Vitest versions drifted; upgrade both together. Do not restore `server.deps.inline` in root
  `vitest.config.mts` without a concrete resolver failure.
- **Harness exits green with "no tests":** `TRANSFORM` matched too broadly and inlined `vitest`
  itself; check test counts, not just exit code.
- **Harness `Failed to load url lodash-es`:** Add the bare dependency mapping to the `ceeStubs`
  plugin in `harness/vitest.config.ts`.
- **Model library change reaches harness (CJS) but not built app (modular ESM):** Rebuild all
  outputs in `cedar-model-typescript-library`, or run `cedarcli test frontends` to wire current
  local sources cleanly without symlinks or publication.
- **A test asserts seemingly wrong behavior:** Check whether it sits in a `"known defects
  (characterized, not endorsed)"` block; open fixes live in
  [FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#cee).

<a id="cee-release"></a>

### Release

The [npmjs release runbook](NPMJS-RELEASE-RUNBOOK.md) owns stable model-library, CEE, CED and CEVCD
releases via `cedarcli release npm`. Never publish public releases by hand.

| Task | Authoritative procedure |
| --- | --- |
| Credentials and toolchain | [Prerequisites](NPMJS-RELEASE-RUNBOOK.md#prerequisites) |
| Versions, model pin and release notes | [Choosing the inputs](NPMJS-RELEASE-RUNBOOK.md#choosing-the-inputs) |
| Stage-by-stage release flow | [The route](NPMJS-RELEASE-RUNBOOK.md#the-route) |
| Handling a waiting or failed release | [Where the route stops](NPMJS-RELEASE-RUNBOOK.md#where-the-route-stops) |
| Update consumer pins and train baselines | [Propagate CEE](NPMJS-RELEASE-RUNBOOK.md#propagate-a-stable-cee-release) |
| Adopt public CEE, CED and CEVCD in a CEDAR release | [Train-backed release](NPMJS-RELEASE-RUNBOOK.md#use-the-public-packages-in-a-train-backed-cedar-release) |
| Write the announcement | [Release notes](NPMJS-RELEASE-RUNBOOK.md#release-notes) |

Publishing alone changes no running frontend. Rebuild each served host, verify bundle hashes and
invalidate caches using [PROD-DEPLOY-RUNBOOK.md](PROD-DEPLOY-RUNBOOK.md) (Step 6). For local
staging, see [Getting a Local Build into the Frontends](#cee-getting-a-local-build-into-the-frontends).

## Independent UI Review

For a live feature audit, use the [UI review runbook](UI-REVIEW-RUNBOOK.md).
It covers the user's first attempt, exploration and replay. The independent review of
captured evidence follows the procedure below.

Browser suites establish behavior; they cannot say whether a rendered screen serves the person
using it. `cedarcli test ui-review` captures every state in a maintained catalog from the current
local build, a fresh reviewer inspects the evidence without seeing the implementation, and the
command validates the review against immutable evidence. A successful capture means evidence is
ready for review—it does **not** mean the interface passed.

### Capturing

```bash
cedarcli test ui-review --app designer|field-designer|workspace|metadata-editor|openview|all --plan
cedarcli test ui-review --app all --output /absolute/path/to/new-run
cedarcli test ui-review --app all --profile webkit-touch --output /absolute/path/to/new-touch-run
```

- **Default & profiles:** Default app is `designer` and default profile is Chromium with a mouse.
  `--app all` collects Designer, Field Designer, Workspace, Metadata Editor and OpenView into
  separate subdirectories with root `index.html`, `summary.json` and `coverage.json` (a failure in
  one app does not skip the others). Monitoring and Bridging have no collector and must be reviewed
  separately after design-token changes. `--profile webkit-touch` captures the touch catalog (no
  hover; tap activation; Option-Tab on macOS Safari keyboard settings) and verifies the browser
  engine matches the profile.
- **Stack lock & provenance:** Capture holds the shared local-stack lock from provenance check
  through cleanup (`cedarcli native start|stop|restart` shares that lock and waits while capture
  runs; avoid invoking lower-level service scripts directly during capture). Acceptance capture requires a current reactor selection matching
  product source content and verified served bytes before and after. `--diagnostic` allows
  capturing a previously deployed runtime while sources are newer, but a diagnostic packet can
  never receive an acceptance pass. `--plan`, sealing, validation and coordinated review run
  offline without taking the stack lock.
- **Journey isolation:** Collectors isolate independently initialized journeys within an app; if a
  journey fails, recovery releases held responses/faults, leaves the document and releases pressed
  pointers while preserving the fixture-write guard. A failed cleanup stops that collector.
- **When to run:** Capture affected apps after deploying a UI change; use `--app all` for shared
  component/design-token changes, and add `--profile webkit-touch` for phone/tablet changes. CI
  runs only the harness unit/browser tests—capture, review, seal and calibration are explicit steps.

### Catalog, State Inventory and Coverage

Inspect current required state counts and profiles with `--plan` (defined in
`ops/e2e/ui-review/catalog.mjs`; do not rely on static counts in docs):

```bash
cedarcli test ui-review-inventory --output /tmp/state-inventory.json --capture DIR [--capture DIR ...]
cedarcli test ui-review-coverage --capture DIR [--capture DIR ...] [--output report.json]
```

- **State inventory (`ui-review-inventory`):** Reports known visual conditions separately from
  browser/width variants using `ops/e2e/ui-review/state-inventory.mjs`. A condition is `captured`
  only when every catalogued variant has complete, current-at-capture evidence, intact hashes and
  calibration images. When adding a catalog condition, reuse its inventory ID so missing entries
  merge cleanly.
- **Catalog rules:** Chromium captures include two 32px default-text-size states per app (proving
  px-sized text stays unchanged while zoom enlarges it) and Workspace pointer drag; the touch
  profile omits those Chromium-only states, so catalog hashes differ by profile. `coverage.json`
  separates **captured**, **blocked** and **omitted** scenarios; validation refuses packets whose
  recorded catalog hash differs from the current catalog. Extend the catalog and collector in the
  same change as a new user workflow; never remove a scenario because it fails.
- **Ordinary-use rule:** Collectors may hold or drop requests (or send an older ETag for a real
  412 conflict) to reproduce conditions users genuinely meet, noting harness-injected conditions
  for the reviewer. Never fabricate a server response the product itself prevents.
- **Component & code coverage (`ui-review-coverage`):** Every capture writes `component-census.json`
  (rendered/visible custom elements, shadow roots included) and Chromium `code-coverage.json`
  (V8 executed-byte masks per served bundle, drained every 25 captures) after `capture.json` so
  neither enters reviewer prompts. `ui-review-coverage` compares censuses against
  `COMPONENT_SOURCES` and `UNCAPTURABLE` in `ops/e2e/ui-review/ui-coverage.mjs` (refusing stale
  tags).
- **Readiness, calibration reliability & diagnostics:** Readiness polling runs from Node (not
  Angular-patched browser promises) and tolerates document replacement within the deadline.
  Calibration screenshots wait for fonts and two rendered frames, granting a single retry only on
  Chromium's native `Page.captureScreenshot: Unable to capture screenshot` when DOM/geometry/scroll
  are unchanged (diagnostics under `$CEDAR_HOME/.cedar/ui-review-keys/diagnostics/`). `capture.json`
  holds a pending/failed calibration blocker until calibration finishes. `session.json` records
  sanitized console-error and `networkFailures` (>=400 or transport cancellation) metadata with
  action context (no credentials, bodies or query strings); capture refuses nonempty password inputs
  before writing any screenshot. Each state carries a readable title, category and scenario setup
  description sealed by the evidence hash.

### Fixtures, Lock and Cleanup

Collectors use the local test account under `$CEDAR_HOME/.cedar/locks/ui-review-user1` (keep other
sessions off that account during capture). Every fixture identity (and unique group, category or
API-key name) is verified absent and journalled **before** creation so lost replies still clean up
cleanly. Category fixtures sit beneath the root, so the administrator creates them with
`CEDAR_ADMIN_USER_API_KEY` and hands them to the review account. The page itself can change only
those categories, and tag only artifacts the review made.
Designer supplemental writes require the `UI review pilot <suffix>` naming prefix and refuse
unowned writes. Cleanup deletes fixtures in reverse order with conditional ETags, verifies 404,
and restores/reads back account preferences; any cleanup failure blocks acceptance.

Use `reviewFolder` for journey folders in the review account's home and `journeyFixtures` when
adapting a shared journey. Each folder name keeps the journey and viewport and adds the last
12 characters of the ID reserved by the fixture ledger. Artifact titles and nested folder names
stay unchanged. If creation returns 409, fail the journey and check the reserved ID in
`session.json`. Never reuse or delete a folder based on its name.

Ctrl-C allows up to 60 seconds for cleanup. After a force-kill, confirm the PID in
`ui-review-user1/owner.json` is dead, remove only identities listed in that run's `session.json`,
restore its recorded preferences, and then remove the abandoned lock.

### Evidence

Each application directory holds viewport screenshots, clipped Designer card crops, accessibility
snapshots, control geometry (labels + approximate intrinsic text widths), automatic check results,
action records, cleanup results, `index.html`, `coverage.json`, `collector.json` (hashing review
modules, Playwright release and uploaded corpus templates) and `reviewer-brief.md`.

- Pre-capture provenance verifies installed packages and served bytes (OpenView runs under Angular's
  dev server locally, so its bundles are fingerprinted while served CEE bytes are compared directly;
  expected live-reload socket console messages are annotated rather than counted as errors).
- Screenshots cover the viewport only; below-fold content requires recorded scrolling. Keyboard
  stops in the viewport capture focus crops (`<state>-focus-<n>.png`).
- For a checkpoint with a particular subject, name it in
  [capture-subjects.mjs](e2e/ui-review/capture-subjects.mjs). Use a unique locator for the
  actual warning, field, selected value or version. Supply `expectedValue` for an input when
  the value is part of the claim. For a resource minted during the action, pass its scoped
  locator through the fourth argument to `record` as in `recordVersion`. Use fixed labels
  without fixture data. Whole-layout captures can omit subjects.
- Prepare the view through the ordinary controls before capture. For example, Workspace's phone
  list hides version numbers, so publication checkpoints show the matching card and restore the
  list afterward. The check itself never scrolls, dismisses an overlay or moves focus.
- After animations settle, the collector checks each subject immediately before and after the
  screenshot. It requires a single match, a stable rendered box inside the viewport and clipping
  ancestors (0.5 CSS pixel tolerance), and nine hit tests per rendered fragment through open
  shadow roots. Inspect `subjects` in `<state>.json` for both measurements. Hit tests sample
  the surface and can miss overlays that ignore pointer events. Review the image for readability.
- A failed check marks the checkpoint incomplete. Inspect `<state>.subjects.json` for the failing
  phase, label, reason and available geometry. The collector discards the primary PNG and attempts
  a separate `<state>-unreached` capture under the usual credential guard. This diagnostic earns
  no credit for the missing state.
- Every region declared in `REGIONS` must match in at least one state, preventing silent thinning
  after a class rename. Collectors click controls at displayed positions without auto-scrolling
  (logging `"Displayed pointer target"`); covered/disabled controls fail the state. Workspace row
  selection uses `selectWorkspaceRow` to wait for rendered `aria-selected` before reading toggle
  state (preventing tablet auto-open panel races).

### Automatic Checks

After each state is recorded, capture runs axe (WCAG 2.0/2.1/2.2 A & AA, including contrast and
24px target size) and layout checks into `<state>.checks.json` without moving pointer, focus or
scroll (allowing up to 1.5s for finite animations to settle; excluding Keycloak sign-in frames and
cross-origin YouTube iframes; moving the pointer off newly opened tabs so hover does not look like
a second active tab):

- **Universal layout checks:** horizontal overflow beyond viewport; text clipped without ellipsis
  or line clamp; controls clipped by viewport outside horizontally scrollable regions; visible text
  overlapping other text.
- **Designer shadow-root checks:** single-line textarea vertical centering (>1px off); differing
  single-line box heights within one settings tab; header type alignment with Name/Version labels.

`capture.json` groups results under `automaticChecks` by rule and element across states. Any open
group makes validation return `FINDINGS`, never `REVIEWED`. False positives go into
`ops/e2e/ui-review/check-exceptions.mjs` with application, rule, element and reason; never add a
blanket selector exception that could hide genuine defects. Reviewers do not repeat open automatic
groups as findings and note suspected false positives under `limitations`.

### Reviewing

Hand the brief and evidence to a fresh reviewer context without the implementation narrative or an
expected-defect list. Reviewers may explore interactively in a separate directory via
`session.mjs` (`openSession`) for Designer or `browser-session.mjs` (`openBrowserSession`) for
other apps, and write `review.json` distinguishing defects, design proposals and uncertainty,
including `composition` assessments (grounded in actual widths/spacing, not viewport size alone)
and `evidenceCaptions` for every cited file.

```bash
cedarcli test ui-review --app workspace --output /abs/path/to/run/workspace \
  --review /abs/path/to/run/workspace/review.json
cedarcli test ui-review --app all --output /abs/path/to/run --review /abs/path/to/run
```

Validation writes `review-result.html` and `review-result.json`:

| Verdict | Exit code | Meaning |
| --- | ---: | --- |
| `REVIEWED` | `0` | Complete review with passing calibration and no unresolved findings |
| `FINDINGS` | `1` | Reported defects or open automatic check groups |
| `DESIGN_REVIEW` | `1` | Only design proposals or uncertainty remain |
| `INCOMPLETE` | `2` | Missing states/evidence, changed hashes, stale sources, browser/cleanup errors or failed calibration |

Review evidence is immutable: fixes get a new build and a fresh reviewer.

### Coordinated Review

`cedarcli test ui-review-coordinate` reviews one **existing application capture** (the directory
holding `capture.json`, not an `--app all` parent) using Codex (`--reviewer codex`, default) or
Claude Code (`--reviewer claude`, found on `PATH` or `CEDAR_UI_REVIEW_CLAUDE`). Both run offline
against immutable copied evidence into a new output directory.

```bash
cedarcli test ui-review-coordinate --capture /abs/path/to/capture/designer \
  --output /abs/path/to/designer-assessment --plan
cedarcli test ui-review-coordinate --capture /abs/path/to/capture/designer \
  --output /abs/path/to/designer-assessment
cedarcli test ui-review-coordinate --capture /abs/path/to/capture/designer \
  --output /abs/path/to/designer-assessment --resume
```

- **Isolation & flags:** Reviewers run in an isolated directory outside `CEDAR_HOME` with no project
  instructions and no tools other than structured output (sending evidence to the selected provider;
  Claude transcripts under `~/.claude/projects` are deleted automatically once a session's final
  turn completes; check account usage limits before full Claude runs). Use `--model` to pin a model,
  `--batch-size` (1–12, default 8), `--workers` (1–4, default 2), and `--timeout` (default 900s).
- **Focused follow-ups:** Repeat `--state ID` to review selected states plus their linked
  `relatedStates` sequences; verdicts are labelled `TARGETED_REVIEWED`, `TARGETED_FINDINGS` or
  `TARGETED_DESIGN_REVIEW` (never full acceptance), while original capture blockers and automatic
  findings still apply.
- **Verification, sealing & calibration:** One state per partition gets an independent duplicate
  audit, and candidate findings get independent verification (receiving linked `relatedStates` and
  `cropBounds` scope). Each reviewer's assessment is sealed before the same session sees concealed
  calibration cases. Structured schemas place reasoning before verdicts (`observations` then
  `verdicts`; `assessments` then `verdicts`) and use explicit `concern` / `acceptable` calibration
  labels. Prompts respect 900,000-character (and Claude 100-image) limits using column/value
  geometry tables, single-candidate verification splits and lossless indexed value sharing—never
  truncating evidence.
- **Resume & immutability:** Infrastructure failures resume via `--resume` without rerunning
  completed jobs (confirm dead PID in `.coordinator-lock/owner.json` after a forced kill). Failed
  calibration is never rerolled and keeps the report `INCOMPLETE` with provisional findings.
  Validator-only updates can revalidate saved answers (`coordinator-history.json`); changed prompts
  require a new output directory.
- **Outputs:** `report.html`, `report.json`, `coverage.json`, `jobs/` (prompts, receipts, sealed
  digests, calibration scores) and text-only `consolidation/` grouping repeated occurrences without
  altering verdicts or wording.

### Triaging Retained Reviews

`cedarcli test ui-review-board` serves a loopback-only triage board (default port `47831`; `--port`,
`--reports`, `--plan` to validate decisions without serving) reading coordinated reviews in
`.cedar/reports/ui-review-coordinator` and single-reviewer packets in `.cedar/reports/ui-review`:

```bash
cedarcli test ui-review-board --plan
cedarcli test ui-review-board
```

- **Findings & issues:** The board never modifies review packets; answers live in
  `.cedar/reports/ui-review-board/answers.json`. First answering a finding opens a stable per-app
  issue (e.g. `designer-0001`); later findings can link to it (the board suggests up to 3 similar
  issues via inverse-frequency cosine/state similarity at thresholds 0.5 / 0.65; press `l` to link
  the top match). Unlinking drops an issue once no finding remains linked.
- **All Screens & inspection notes:** Prefers the newest complete, verified-at-capture packet per
  app and profile (with selector for older/partial packets), showing Coverage overview, search,
  category/width filters, zoom, keyboard stepping, and a byte-level change filter against the
  preceding complete capture. Manual inspection states (**Mark inspected**, **Needs attention**,
  **Bookmark**, notes) live in `.cedar/reports/ui-review-board/screen-notes.json` keyed by evidence
  hashes so changed screenshots never inherit old inspections.
- **Design decisions (`decisions.json`):** Only escalate situations reachable in ordinary use. Every
  decision requires `summary` (one question ending in `?`), `background`, `steps` (`path`, `title`,
  `caption` written after viewing each image), and at least two numbered `options` (`label`,
  `detail`, at most one `recommended`). Malformed decisions fail `--plan` and show "Not ready to
  decide". Decision steps automatically follow the newest complete packet for their state ID unless
  `followLatest: false` pins them; changed images prompt re-checking before updating the reviewed
  reference.
- **Test History Monitor (`Tests` area):** The board also hosts the estate-wide Test History
  Monitor (per-test runs, flaky/recent failure tracking, derived SQLite index cache, reporter
  formats and Nexus `cedar-test-history` sync). See
  [TESTING-RUNBOOK.md](TESTING-RUNBOOK.md#review-board-and-nexus-sharing) for its commands
  (`cedarcli test history`), retention policy and Nexus sharing procedure.

### Sharing review decisions and answers across machines

Review metadata sharing is opt-in per machine and separate from test-history sync:

```bash
cedarcli test review-history --enable --sync
cedarcli test review-history                    # local status, conflicts and pending uploads
cedarcli test review-history --sync             # exchange now
cedarcli test review-history --resolve decision/<slug> --sync
```

Uses each machine's own local `machine.json` UUID and Nexus credentials (never copy `machine.json`
between computers) to exchange only `decisions.json` and `answers.json` via immutable
`review-v1/<machine>/<checksum>.json.gz` objects in `cedar-test-history` (exempt from the 30-day
`v1/` test-history purge). Screenshots, packets, screen notes and credentials stay local. Original
files are backed up once under `ui-review-board/sharing/original/`. Shared decision steps resolve
locally by app/profile/state ID/checksum; finding issues are machine-namespaced so local
`designer-0001` IDs never collide. Concurrent edits surface as explicit conflicts with a
deterministic provisional value; re-saving an answer resolves an answer conflict, and `--resolve`
confirms a merged decision definition after inspecting competing revisions.

### Sealing and Calibration

Keep `calibration/packet.json` and its images hidden during the first pass. Freeze the application
assessment before exposing calibration:

```bash
cedarcli test ui-review --app workspace --output /abs/path/to/run/workspace --seal-review
```

Sealing writes `review-seal.json`; final validation rejects post-seal edits. Calibration keys live
outside the packet under `$CEDAR_HOME/.cedar/ui-review-keys/` (named by the hash of
`calibration/packet.json`) and every calibration image is SHA-256 verified. Each capture generates
16 randomized miniature probes (8 behavior + 8 composition, 2–6 concerns per family, browser-proven
premises before exposure). The reviewer writes `{id, issue, reason}` entries to
`calibration-review.json`; any miss or false alarm prevents acceptance (`INCOMPLETE`) while keeping
application findings inspectable.

### Harness Tests

```bash
npm --prefix ops/e2e run test:ui-review   # run from cedar-development
```

Validates evidence/verdict handling, collector catalog dry runs, focus/card crops on scrolled
pages, touch taps and every calibration probe variant (needs Playwright's Chromium, no live stack).

### Investigating intermittent browser timing failures

All eight modern suites run with zero retries; Workspace Firefox retains lightweight failure traces
(actions, DOM snapshots, network records) by default, and `CEDAR_TEST_TRACE=on` enables full traces
on any engine. If an intermittent browser timing stall recurs, preserve existing deadlines,
assertions and zero retries, and apply these checks before changing code or tests:

- Before attributing a stall of ~900 seconds, check `pmset -g log`: macOS idle maintenance sleep
  freezes every process for 900 seconds at a time while a workstation is unattended.
- Capture correlated browser responsiveness, server request/event-loop timings, host/container CPU
  and memory pressure, and a full Playwright trace (`CEDAR_TEST_TRACE=on`). Do not attribute stalls
  to competing Java builds from coincidence alone, and treat controlled resource-starvation
  experiments only as diagnostic validation rather than proof of an earlier failure's cause.
- For CED read-only settings-tab stalls after outline navigation, retain the click/scroll/settings
  state sequence and distinguish a stalled interaction from accessibility scans exhausting a shared
  test deadline.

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
- The actions that add a field, an element or an import stay in view below the last card of the
  document, and of an element while it is empty or being edited. Another element shows them on hover
  or keyboard focus.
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

<a id="cee-building-the-model-library"></a>

## TypeScript Model Library

The development [reactor](#the-reactor) builds `cedar-model-typescript-library` from current local
sources and supplies its exact package to all consumers. For focused library work (Node 26.15.1):

```bash
npm ci
npm run test:ci
```

`scripts/test-gate.mjs` generates pretest fixtures once, then overlaps lint, typecheck, Jest
coverage (using most of the worker budget rather than `--runInBand`), JSON parity, YAML parity,
Java-default parity (reading `$CEDAR_HOME/cedar-artifact-library` or sibling checkout—fails if
absent) and `test:package` (each parity task owns its temp tree; only packaging writes `dist/`).
`test:package` packs the real tarball, installs it into a throwaway project, and tests CJS, ESM,
UMD, TypeScript declarations, browser subpath mappings (`/policy`, `/schema`) and narrow-import
size ceilings. In the reactor, `npm run build` produces the `package` phase artifact first, and the
gate's packaging step must reproduce it byte for byte.

`.github/workflows/test.yml` runs this gate plus a separate Playwright container job checking
browser regex conformance and bounded execution before publishing a scoped development snapshot to
Nexus on `develop` pushes (public release-preparation commits do not publish through that job).

### Immutable core ownership

Model constructors, factories, builders and readers publish runtime-immutable graphs (nested
constraints, deployments, annotations, arrays and collections are protected even against JS callers
or `readonly` casts; mutable inputs are copied rather than frozen in place; finished immutable
children keep identity when shared).

- Use `artifact.withChanges(changes)`, `ModelCopies.withChanges(value, changes)` and
  `container.withChild(child, deployment)` for updates.
- Builders remain mutable/reusable and publish a snapshot per `build()`.
- Imperative editors own a `ModelDrafts.copyOf(model)` and publish with `ModelDrafts.finish(draft)`
  (scratch containers via `ModelDrafts.create(() => ...)`). Legacy mutators throw on completed
  models.
- Always consume the return value of `InstanceInflater.inflate` / `inflated`.
- CEE edits instances in an owned draft while keeping parsed templates immutable; CED keeps
  editable designer state separate from cached snapshots (`test/ModelImmutability.spec.ts`).

### Dual-Channel Packaging and Dev Builds

npm routes by package scope, held in `package-dist.json` (copied to `dist/package.json` by
`npm run build`, which also syncs the version from `package.json`):

| Channel | Name in `package-dist.json` | Registry |
| --- | --- | --- |
| Release | `cedar-model-typescript-library` | Public npmjs (`latest`) |
| Dev snapshot | `@org.metadatacenter/cedar-model-typescript-library` | BMIR Nexus (`@org.metadatacenter:registry` in `~/.npmrc`) |

Because nothing derives the channel from the version, cutting a public release leaves
`package-dist.json` unscoped; CI publishes development snapshots automatically on `develop` pushes,
and public releases use `cedarcli release npm` (see [NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md)).
For tracked consumer pin updates, see [Recording a Pin](#recording-a-pin).

If you ever publish a dev build manually, publish from `dist/` (never the root), confirm the scoped
name, and read the **last line** of `npm publish --dry-run --tag dev` to verify it targets Nexus:

```bash
npm run lint && npm run typecheck && npm run test:coverage && npm run test:package
cd dist && npm publish --dry-run --tag dev   # verify: Publishing to https://nexus.bmir.stanford.edu/repository/npm-cedar/ with tag dev
cd dist && npm publish --tag dev
```

Confirm publication on Nexus directly (`npm view` is unreliable against Nexus):

```bash
curl -s "https://nexus.bmir.stanford.edu/repository/npm-cedar/@org.metadatacenter%2Fcedar-model-typescript-library" \
  | python3 -c "import json,sys; d=json.load(sys.stdin); print(sorted(d['versions'])); print(d['dist-tags'])"
```

Consumers pin dev snapshots using npm aliases (`"cedar-model-typescript-library":
"npm:@org.metadatacenter/cedar-model-typescript-library@<version>"`), updating **both** root
`package.json` and `visual/package.json` in CEE.

<a id="ced"></a>

## Embeddable Designer (CED)

Running, building, testing and packaging `cedar-embeddable-designer` (CED/CEFD), the Web Component
for authoring CEDAR templates, elements and standalone fields (the authoring counterpart to
[CEE](#cee)). Open work lives in [FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#ced).

**Host boundary:** CED is a UI component. The embedding host owns artifact persistence,
authentication, permissions, server validation requests, publishing, version allocation, provenance,
reusable-field storage and preference storage. `src/styles.scss` styles the root of each designer
element. It takes the shared tokens through `custom-properties.inherit`, so a value the page sets on
an ancestor reaches the designer
(see [Design Tokens and Surface Inventory](#design-tokens-and-surface-inventory)).

### Requirements, Running and Building

CED runs on Node 26.15.1 and requires BMIR Nexus reachability for
`@org.metadatacenter/cedar-model-typescript-library` on `npm install` (no local CEDAR stack needed
except for live controlled-term search; `npm run test:conformance` requires JDK 21 and Maven).

```shell
npm install
npm start                       # development host on http://localhost:4200/ (staging siblings into public/)
# Full debugging fixture: http://localhost:4200/?example=all-fields
npm run demo:prepare            # stages demo/index.html + CEVCD + CEE into dist-bundle/
npm run demo:serve              # serves loopback demo host on http://localhost:4599/ (reads local Keycloak 8080 & resource 9007)
```

| Build command | Output |
| --- | --- |
| `npm run build` | Element bundle (`src/main.ts` -> `main.js`, `polyfills.js`; shadow-root styles compiled onto element) |
| `npm run build:app` | Standalone development host page served by `npm start` |
| `npm run dist` | Esbuild-flattened single classic script in `dist-bundle/`, standalone `.d.ts` from `ced-public-api.ts`, size check, and staged npm package in `dist-npm/` |

### Internal Boundaries and Reused Artifact Versions

- **`EditorSession` & `EditorAccess`:** Owns document state, active container and editability
  (distinguishing definition edits from parent-owned placement edits; permission changes close
  editing dialogs and retain unsaved work; host reserves `inert` for loading/saving).
- **`ValidationCoordinator` & `core/model/cedar-model/`:** Synchronously validates document updates
  and pending settings drafts (retaining rejected buffers/invalid native number inputs across
  control recreation), enforces a 30-second terminology deadline and checks structural validity
  against the six canonical Java meta-schemas compiled into the TypeScript model library.
  `core/model/cedar-template.ts` is the sole facade into the model adapter (cycles forbidden).
- **Authoring conformance (`npm run test:conformance`):** Drives real coordinator edits, field
  parameter matrices (`field-parameter-cases.testing.ts`) and deterministic edit histories, proving
  every saveable output passes the real Java validator, Java artifact reader and TypeScript strict
  checks (fails if Java's meta-schema hashes differ from the browser library's). CED and the
  Designer host declare `cedarJavaConformance` in their manifests so reactor cache keys include the
  Java runtime and resolved oracle JARs.
  - **Deliberate refusal vs Java:** CED refuses a choice field declaring conflicting defaults
    between `_valueConstraints.defaultValue` and `selectedByDefault` (which Java accepts, e.g.
    `template-038.json`) until the author picks one or clears it (`choice-default.spec.ts`). Do not
    relax this; record any future intentional divergence here.
- **Unfinished fields (`core/model/unfinished-settings.ts`):** Rules of the designer, not of the model.
  A choice or list field without options, an image address that is not a web address and a maximum of
  0 block Save. Other unfinished settings, such as a controlled-term field without a source, give a
  warning. What a stored artifact already holds is only ever a warning, so it can be opened, edited
  and saved. The report marks each with a code ending in `.unfinished`.
- **Boxes judged once they are left (`shared/after-press.ts`):** An error shown while the pointer is
  down can move the pressed control and lose its click. A name, option or address box therefore
  reports its error when the press that left it has finished. A new box with such a rule takes
  `AfterPress` too.
- **Moving between containers (`features/child-drag/`):** One service holds every drop list, for the
  cards and for the Overview, and decides whether a target accepts a child. A key the target already
  holds is refused, with the reason announced.
- **Reused artifact versions:** CED's Version tab classifies children as local, linked published,
  copied or inside a linked element. Upgrades/replacements target published releases only (never
  drafts) and preserve parent placement. Hosts supply `childSource.versions`, `compatibility`,
  `save` and `open` (see CED's README, *Versions of Reused Children*). Compatibility assessments
  bind to the full document snapshot; breaking replacements require an explicit `0` stored-instance
  count (unknown or positive counts stay withheld from *Upgrade all compatible*). Reusable saves
  journal a minted identity in tab `sessionStorage` so retries resume the same operation. Verify
  live-stack version flows in `ops/e2e` with:
  ```bash
  npm run smoke:journey -- pull-versions reusable-publication version-source-access version-source-deletion reusable-changed-draft
  npm run smoke:rest -- pull-versions
  ```

<a id="ced-testing"></a>

### Testing

| Command | What it covers |
| --- | --- |
| `npm test` | Angular/Vitest unit tests (`npm run test:unit:ci` enforces coverage floors: statements 82%, branches 76%, functions 83%, lines 84%) |
| `npm run test:boundaries` | Import-boundary rules (`ced-public-api.ts` import-free, acyclic `cedar-model/` adapter, `autocomplete="off"`) |
| `npm run test:packaging` | Publish-channel rules (`node --test`) |
| `npm run format:check` | Prettier check |
| `npm run test:conformance` | Java 21 + Maven validator/reader and TypeScript strict authoring conformance |
| `npm run test:browser` | Builds distribution, then drives hermetic Playwright suite in Chromium, Firefox and WebKit (`npm run test:browser:prebuilt` refuses stale `dist-bundle/` via `check:fresh`) |
| `npm run test:browser:flake-hunt` | Repeats browser suite 20× (or `RUNS=n`) |
| `npm run test:visual` | Zero-tolerance screenshot baselines in pinned Linux ARM64 Playwright container (`browser/run-in-container.sh`) |
| `npm run check:readme` | Compiles README TypeScript examples against staged `.d.ts` and verifies named `npm run` scripts |
| `npm run test:ci` | Full gate: overlaps unit (`test:unit:ci`), lint, format, types, boundaries, packaging and conformance (keeping units + build ordered for Angular's cache); then builds the distribution and the standalone application, which has a size budget of its own; then runs the short container pixel gate (2 workers when budget >=6) before giving the full worker budget to the three-engine browser suite |
| `npm run audit:prod` | Runtime dependency advisories |

The browser suite tests the built single-file bundle inside a hostile-CSS host page (hermetic by
default; stubbed term picker). `accessibility.spec.ts` scans all reachable states for WCAG 2.2
A/AA + `Label in Name` in one pass, with explicit measured `SETTLED` entries for axe's undecided
contrast/target checks (such as native select gradient chevrons and 36×14 toggles paired with >=24px
headers). Companion specs cover Tab order (`keyboard-order.spec.ts`), focus return
(`focus-return.spec.ts`), live-region announcements (`announcements.spec.ts`,
`error-announcements.spec.ts`), roles/states (`semantics.spec.ts`), and shared layout checks
(`layout-resilience.spec.ts`). Containerized pixel and layout runs use `browser/run-in-container.sh`
so glyph and box metrics match CI's ARM64 Linux runner.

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

### Packaging, Release and Embedding

Packaging derives the channel from the version string: `-dev.` publishes scoped under
`@org.metadatacenter` to Nexus (via `cedarcli publish components --apply` or a build train); stable
versions publish unscoped to npmjs via `cedarcli release npm` (see
[NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md); never publish by hand). Published types come
exclusively from import-free `src/app/ced-public-api.ts`.

Minimal embedding example (see CED's README for the complete property/event API):

```html
<cedar-embeddable-designer id="designer"></cedar-embeddable-designer>
<script src="cedar-embeddable-designer.js"></script>
<script>
  const designer = document.getElementById('designer');
  designer.config = { terminologyBaseUrl: 'http://localhost:9004/' };
  designer.addEventListener('templateChange', (event) => console.log(event.detail));
</script>
```

- `artifact` / `currentArtifact` / `artifactChange` handle templates and elements (JSON or YAML;
  `template` / `currentTemplate` / `templateChange` remain aliases). No default `terminologyBaseUrl`
  is compiled in.
- `language` selects `en` (default) or `hu` and propagates to embedded CEVCD/term-picker and
  CEE/CEF elements (`npm test` enforces that user-visible strings stay in translation maps unless
  listed in `src/app/i18n/i18n-allowlist.json`).
- `preferences` / `preferencesChange` exchange author preferences and preset definitions (`null`
  restores defaults; never alters the authored document; field designer has no preferences).

### CED in the Split Designer Host

`cedar-template-designer` is the thin authenticated CED/CEFD host opened by Workspace's template,
element and standalone-field links (`npm start` runs `scripts/designer.mjs`—no Gulp build; in
server mode it stops after writing `app/config` and staging bundles).

- **Component activation & staging:** Use `cedarcli build frontends` for development freshness and
  `cedarcli native restart frontend designer` to reinstall an active reactor selection.
  `npm run prepare:components` stages bundles, verifies published SHA-256 digests and writes
  `app/components/manifest.json` (`cedarcli check components` compares served vs pinned; server
  payloads reject local bundle overrides).
- **Coordinator & preferences:** `DesignerCoordinator` owns SSO, child search, permissions, dirty
  navigation, ETag saves, validation preflight and instance-aware versioning. Preferences persist
  in `localStorage` under `cedar.designer.preferences:<resourceApi>:<account>`.
- **Lossless preservation merge & server preflight:** For existing artifacts, the host diffs edits
  against CED's initial JSON projection and merges them onto the loaded document so untouched
  legacy branches, annotations, identifiers and single/repeated array wrappers survive (matching
  renamed child keys by definition identity and property IRI). Immediately before create, update or
  new-version writes, `saveArtifact` sends the exact merged body to
  `POST /artifact-validations/{resource_type}` (mandatory Java reader included); failed/stale
  preflights never send a write or trigger uncertain-create recovery.
- **Pending save, findings & recovery:** Designer freezes editing while a save is pending. Server
  findings pass into CED/CEFD via `validationFindings` (`source: 'host'`) and navigate via
  `revealValidationFinding(location)`; edits retire old server reports. Conflicts require confirmed
  **Discard changes and reopen**; 401/403 refusals offer **Recheck access**; lost/missing-ETag
  update replies offer **Check whether it saved** (matching stored content/revision without calling
  `loadArtifact`). Clean read-only openings and denied create destinations offer **Recheck access**
  and **Sign in again**.
- **Signing in again with unsaved changes:** **Sign in again** opens the sign-in page in a window of
  its own, which ends at `signed-in.html` and closes. The page with the edits takes over the new
  session and keeps them. It refuses the session of another account. With nothing to lose, the page
  itself goes to sign in.
- **Keyboard:** Command-S or Control-S saves. A new template, element or field starts in its name
  box. **Create a new template version?** starts on **Keep editing**.
- **No reload draft retention:** Tab-reload `sessionStorage` draft retention, component
  `captureDraft()` / `restoreDraft()` APIs, and **Restore changes** banners have been removed from
  Designer and the Workspace Metadata Editor (see [FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#ced)).
  In-session recovery state stays in memory while the tab remains open.
- **Atomic version creation:** **Create new draft** sends `If-Match` plus client-minted `draftId`;
  the resource server atomically publishes the source snapshot, creates the successor draft and
  applies the submitted definition (400/403/412/428 refuse before publication so the opened ETag
  stays valid; post-publication failures are rolled back).

<a id="create-outcome-recovery"></a>

#### Settling a create or version write

Before the first create or new-draft attempt, the host mints
`https://repo.<domain>/<collection>/<random UUID>` and keeps it in memory for the open tab, reusing
it on every attempt (`PUT /<collection>/<identity>?folder_id=<folder>` without `If-Match`, or
`draftId` on Create new draft). A 412 or 428 means only that the identity is occupied. After an
uncertain reply, the save check reads that identity and settles one of three outcomes:

- **Committed:** The identity exists (and for a new draft names the source as `pav:previousVersion`
  with the submitted definition). The host opens the edit URL and keeps newer edits as unsaved.
- **Not committed:** The identity returns 404 (and for a new draft the source is still the opened
  draft). Save re-enables with the same identity.
- **Unresolved:** Any other answer leaves Save blocked and the check retryable (401/403 offers
  **Sign in again**).

Workspace's **New folder**, **Copy**, **Create Draft** and **Publish** dialogs settle uncertain
replies the same way through **Retry** (using `PUT /folders/<id>`, `copyId`, `draftId`, or reading
the publication source), keeping the pending identity in tab `sessionStorage` keyed by deployment,
account, action, item and destination so reopening the same dialog after reload reuses it. Note
that a lookup cannot distinguish an uncreated identity from one created and subsequently deleted.

**Host verification commands:**

```bash
# In cedar-template-designer:
npm test                    # host contract suite (including host-state-matrix.test.mjs)
npm run test:browser        # create/edit, nested reports, delayed saves, visual contracts

# In cedar-development/ops/e2e (against running stack; full inventory in journey-scenarios.json):
npm run smoke:ced-host
npm run smoke:journey -- older-key-rename designer-pending-save metadata-conflict uncertain-create uncertain-workspace-create uncertain-version
```

<a id="ced-running-it-with-its-siblings"></a>

### Running It with Its Siblings

CED embeds `<cedar-embeddable-term-picker>` (from `cedar-embeddable-value-constraint-designer` /
CEVCD; see [TERMINOLOGY-RUNBOOK.md](TERMINOLOGY-RUNBOOK.md) for CEVCD and term-picker operation)
for value-constraint and property/type picking, and [`<cedar-embeddable-editor>`](#cee) /
`<cedar-embeddable-field>` (CEE/CEF) for Preview, field summaries and default-value controls. None
of the siblings is bundled into CED's standalone script; missing siblings degrade gracefully where
used.

```shell
# Build siblings and stage manually beside CED's dist-bundle/:
npm --prefix ../cedar-embeddable-value-constraint-designer run dist
npm --prefix ../cedar-embeddable-editor run build:production
npm --prefix ../cedar-embeddable-editor/visual run bundle
npm run dist
cp ../cedar-embeddable-value-constraint-designer/dist-bundle/cedar-embeddable-value-constraint-designer.js dist-bundle/
cp ../cedar-embeddable-editor/visual/public/cedar-embeddable-editor.js dist-bundle/
```

`npm start` stages built siblings into `public/` automatically (skipping any unbuilt sibling). To
run CED's browser suite with the real CEE/CEF and CEVCD bundles instead of the contract stubs:

```shell
CEF_BUNDLE="$PWD/../cedar-embeddable-editor/visual/public/cedar-embeddable-editor.js" \
PICKER_BUNDLE="$PWD/../cedar-embeddable-value-constraint-designer/dist-bundle/cedar-embeddable-value-constraint-designer.js" \
npm --prefix browser test
```

Key sibling integration contracts:

- **CEF reuse:** Reuse `<cedar-embeddable-field>` (editable for default-value inputs;
  `readOnlyMode: true` with `{ kind: 'none' }` for accepted-value summaries) rather than duplicating
  field controls inside CED. Rebuild CEE and refresh copies when testing new default types.
- **CEVCD / term-picker modes:** CED opens `<cedar-embeddable-term-picker>` in `constraints` mode
  (`termTypes = ['ontology', 'class', 'branch']`) for controlled-term constraints,
  `termTypes = ['class']` for root/element Types, `termTypes = ['property']` (`maximumTerms = 1`)
  for Property IRIs, and term-only mode verified via `bioportal/integrated-search` for controlled
  defaults. Point `terminologyBaseUrl` at a terminology server supporting version-aware `/search`
  (locally port `9004`; see [TERMINOLOGY-RUNBOOK.md](TERMINOLOGY-RUNBOOK.md)). Supply
  `bridgeBaseUrl` for external authority lookups and `childSource.search` / `childSource.load` for
  reusable field/element import.
- **Preview & carried answers:** Preview switches between Read-only (default) and Editable
  (re-mounting CEE on mode change because CEE config is set-once, while reusing the element across
  edits and passing `showExpandCollapseAll: false`). Compatible preview answers, unfinished drafts
  and cursors carry across same-ID template edits (`carried-answers.matrix.spec.ts`,
  `carried-answers.audit.spec.ts`). Selecting a field/element calls `cee.reveal(previewPath, {
  focus: false })`.
- **CI integration job:** CED's `cef-bundles` / `cef-integration` jobs fetch the released
  `cedar-embeddable-editor` and `cedar-embeddable-value-constraint-designer` bundles from npmjs
  and run the real-component browser specs with `CEF_BUNDLE` and `PICKER_BUNDLE` against the
  versions pinned in CED's `.github/workflows/test.yml` (update those pins when adopting new
  CEE/CEF or CEVCD capabilities).

### Template Designer Shared Runtime

CEE, CED and CEVCD each also package `integration.mjs`, an AOT-compiled host-fonts module leaving
Angular, RxJS, translation and model dependencies external (CEE also splits `jsonld`/`n3` into
on-demand `cedar-rdf-*.js` chunks loaded only on RDF export; standalone scripts stay self-contained).

- **Delivery graph:** Template Designer fetches its component manifest in parallel with config/SSO,
  links all components against one Angular runtime, loads `cedar-editors.js` (registering CEE
  before CED starts) in parallel with `cedar-terminology-<hash>.js` (registering CEVCD and the term
  picker), and keeps separate injectors/configs per element. Keep matching hashed scripts and
  manifests in the same directory; retain superseded hashed files for open tabs.
- **Dependency identity & verification:** Exact dependency versions must match component manifests;
  the model library may bridge public/dev package names only when `runtimeSha256` proves identical
  ESM content/metadata (any mismatch or duplicate runtime copy fails staging). `cedarcli check
  components` verifies installed integration inputs and every served file.
- **Host tests & size check:** `shared-editors.spec.mjs` runs automatically unless a
  `CEDAR_CED_BUNDLE`, `CEDAR_CEE_BUNDLE` or `CEDAR_CEVCD_BUNDLE` standalone override is active (set
  `CEDAR_REQUIRE_SHARED_EDITORS=1` to force it). `npm run check:size` enforces separate shared vs
  standalone budgets during preparation/startup (`app/components/page-size.json` and
  `dist/editors/browser-stats.json`). Workspace, OpenView and Bridging keep separate on-demand CEE
  scripts to preserve smaller initial dashboard/landing payloads.
- **Meta-schema validation & config:** The host validates save payloads via `designer.validateArtifact`
  (falling back to staged `cedar-schema-validation.mjs` for older CED builds). CED/CEFD use a
  set-once configuration coordinator that normalizes service bases (adding trailing slashes for
  embedded CEF) without consuming the first assignment on malformed non-object inputs.

### Ports and Troubleshooting CED

| Port | Service |
| --- | --- |
| 4200 | `npm start` development host |
| 4598 | Browser suite static server (`dist-bundle/`) |
| 4599 | Authenticated loopback demo (`npm run demo:serve`) |
| 9004 | Local terminology server |

- **Nexus outage breaks `npm install`:** `@org.metadatacenter/cedar-model-typescript-library`
  resolves from Nexus; an install failure during a Nexus outage implicates nothing downstream.
- **Stale bundle looks like a passing test:** Browser tests serve `dist-bundle/`, not `dist/`; run
  `npm run bundle` / `npm run dist` (or use commands that chain them).
- **jsdom stylesheet & layout shims:** jsdom's CSS parser cannot read the designer's `@layer`,
  `@container` and `color-mix()` rules, and jsdom lacks `ResizeObserver` and modal `<dialog>`
  methods; `src/test-setup.ts` filters that CSS noise and provides inert shims (real
  layout/focus/top-layer behavior belongs in Playwright).
- **Coverage-mode globbing:** Use workspace-root `import.meta.glob('/src/...')` for corpus fixtures
  (relative globs can silently load zero fixtures under coverage); keep the explicit 38-template
  count assertion in the container-codec spec.
- **JSON Schema `required` vs field required flag:** Top-level `required` lists JSON Schema
  structural keys (including provenance); author-facing requiredness is
  `_valueConstraints.requiredValue`.

## Design Tokens and Surface Inventory

### Shared Token Vocabulary and Consumer Contract

`cedar-design-tokens` (`@org.metadatacenter/cedar-design-tokens`) owns the 57-token design
vocabulary (font stack, 4 type sizes, 400/500 weights with 12px floor, theme/text/rule/surface
colors, WCAG-checked semantic status pairs such as `status-error-text` `#b42318`, compact 36px and
`density="authoring"` 32px control metrics, 2/4/6/8/12/16/24px spacing, corner radii, shadow, motion,
layers), embedded/hosted Roboto faces, shared Sass recipes and the curated Lucide `icons` SVG
registry (16/20/24px, 2-unit stroke; CEE uses `cedarIcon` and ships no icon font). Its
[README](../../cedar-design-tokens/README.md) is the canonical reference and
`tools/retired-tokens.json` maps retired names.

- **Consumers:** Eight build-time consumers—CEE/CEF, CED/CEFD, CEVCD, Workspace, OpenView,
  Monitoring, Bridging and the Template Designer host—plus two outside that build-time set:
  `mcp/cedar-cee-mcp` (vendors compiled stylesheets under a checksum manifest checked by the
  adoption gate; see [MCP-RUNBOOK.md](MCP-RUNBOOK.md)) and legacy Template Editor (loads compiled
  stylesheets/icon sprite outside the gate).
- **Host overrides & densities:** Public `--cedar-control-*` host properties are consulted first
  and must never be assigned internally by components (token defaults use distinct names like
  `--cedar-control-height-authoring`).
- **Fonts:** Standalone component bundles embed the 14 Roboto 400/500 faces (`fonts` Sass export /
  `fonts.css`); host applications serve `fonts-hosted.css` (hashed WOFF2 unicode subsets) and stage
  component `*.host-fonts.js` variants (or shared integration modules) to avoid duplicating fonts
  (saving ~180 kB compressed across Designer).
- **Interaction, motion, layers & manual comparison:** Include the shared reduced-motion recipe
  once per document/shadow root (JS animations honor `prefers-reduced-motion` separately). Layer
  roles stay within host stacking contexts and never supersede native `<dialog>` top layers. Run
  live style unification checks in `ops/e2e` with `npm run smoke:ui-unification` (optionally
  `CEDAR_UI_SCREENSHOTS=/tmp/cedar-ui`). For side-by-side manual inspection of all four embeddable
  components, stage CEE into CED's `dist-bundle/`, run `node browser/serve.mjs` in CED, and open
  `http://localhost:4598/style-comparison.html`.

### Local Verification of Unpublished Token Changes

Run `cedarcli test frontends` (or `cedarcli build frontends` for deployment and smoke): both build
`cedar-design-tokens` from current source, run source-aware style preflight and wire every consumer
automatically with no registry publication.

For isolated single-consumer diagnosis in a scratch copy (never replacing an active reactor
selection; standalone registry CI still requires a published snapshot pin):

```sh
cd "$CEDAR_HOME/cedar-design-tokens"
npm test && npm pack --pack-destination /tmp
mkdir -p /tmp/cedar-tokens && tar -xzf /tmp/<token-tarball>.tgz -C /tmp/cedar-tokens
# Install the consumer's exact lock, then replace ONLY the dependency-free token package:
cd "$CEDAR_HOME/cedar-embeddable-editor"
npm ci
rm -rf node_modules/@org.metadatacenter/cedar-design-tokens
cp -R /tmp/cedar-tokens/package node_modules/@org.metadatacenter/cedar-design-tokens
```

Always replace the directory rather than running `npm install --no-save --package-lock=false`,
which re-resolves unrelated dependencies from semver ranges and can shift Angular/Material patches
and pixels. Build CEE first and supply `CEF_BUNDLE` to CED's browser gate; use pinned Linux
containers for screenshot checks; run `npm ci` afterward to restore the pinned lock.

### Monitoring token adoption

```bash
cedarcli check design-tokens                               # report findings across all 8 consumers + MCP
cedarcli check design-tokens --strict                      # fail on new style drift, unused/retired tokens, bad icons or stale baselines
cedarcli check design-tokens --json                        # machine-readable report
cedarcli check design-tokens --repo <name> --prune-baseline  # drop resolved allowances after fixes
```

- **Scanner policies (1–4):** Scans versioned sources offline (no npm build) across stylesheets,
  Angular inline templates, style bindings, host metadata, Tailwind arbitrary properties, SVG text
  attributes, Material theme inputs, focus outlines, single-corner radii, opacity, easing,
  `color-mix()` and negative lengths. Unknown shared properties, local icon geometry/icon fonts and
  redefined shared tokens cannot be baselined. CI rejects increased allowances against the base
  revision, and `--strict` fails if a baseline keeps allowances no longer needed. Review baseline
  diffs as code—never regenerate debt to pass CI.
- **Shared recipes & `Consumer contracts`:** Opt-in `patterns` Sass recipes (`UI-CONTRACTS.md`)
  cover titles, menus, dialogs, forms, required marks, tabs, breadcrumbs, resource cards, table
  cells and empty states; shadow-root components take shared properties via
  `custom-properties.inherit`, which keeps the values an ancestor sets. Workspace imports scoped
  `native-choices.css` at its root. Token PRs
  and `develop` pushes run `Consumer contracts` across all eight consumers (byte-exact replacement
  into each locked graph, running pinned ARM64 visual suites for CEE/CED/CEVCD/Workspace and
  browser contracts for OpenView/Monitoring/Bridging/Designer host). Workspace's `npm run
  test:visual` runs desktop/375px baselines, axe and state checks in the pinned container (see
  `cedar-workspace/browser/README.md`).

<a id="surface-inventory-and-token-coverage"></a>

### Surface Inventory and Registries

The modern UI hierarchy is generated from `.ui-surfaces.json` registries in Workspace, CED, CEE,
the Template Designer host and OpenView (`cedar-openview/.ui-surfaces.json`, source under
`cedar-openview-src`, browser suite `npm ci && npm test` in `cedar-openview/browser/` after
building). Keep CEE/CEF as opaque entries and register their exposed menus/dialogs separately.

`cedarcli check design-tokens --strict` checks registration coverage alongside style adoption;
`--sync-surfaces` refreshes generated browser helpers from `cedar-design-tokens`; each owning
repository's `surfaces.spec.*` opens registered surfaces at desktop/narrow widths and verifies
measured styles. Update registrations in the same PR as UI changes; measured visual debt cannot
grow and resolved debt must be removed (see `cedar-design-tokens/README.md`, *Maintained surface
registry*).

#### Give a user or LLM the current surface hierarchy

Never reconstruct the hierarchy from memory or hand-edit generated output. From `$CEDAR_HOME`:

```bash
cedarcli check design-tokens --surface-inventory "$CEDAR_HOME/output/modern-workspace-ui-inventory.md"
```

(Use `bash "$CEDAR_HOME/cedar-cli/cli.sh"` if the `cedarcli` alias is unavailable.) Requires
sibling checkouts of `cedar-design-tokens`, `cedar-workspace`, `cedar-embeddable-designer`,
`cedar-embeddable-editor`, `cedar-template-designer` and `cedar-openview` (no running stack). Fix
any reported registration errors before presenting the output. Return names and nesting only unless
detail is requested, preserving category order and opaque component entries; edit the owning
`.ui-surfaces.json` and regenerate to make changes.

#### Printable surface checklist (PDF)

When asked for a surface summary, checklist or full surface inventory as a PDF, generate the
**complete checklist on one landscape page** with **one separate, initially unchecked interactive
PDF checkbox for every entry** in the freshly generated hierarchy (never condensed, merged,
collapsed or omitted):

- Run `--surface-inventory` first and resolve any registration errors; include all registered
  sections across Workspace, CED, CEE, Template Designer host and OpenView unless scoped.
- Preserve exact generated names, category order, nesting, opaque component entries and separately
  registered exposed menus/dialogs.
- Use landscape US Letter (or a larger landscape sheet, explicitly stating paper size, if growth
  prevents readable layout), 4 columns, >=9 pt text, paper-tickable interactive checkboxes,
  generation date, reviewer line, total checkbox count, wrapped full labels, kept-with-next
  headings and continued-section markers at column breaks.
- Save to `~/Desktop/CEDAR-Workspace-Surface-Checklist.pdf` unless another path is requested.
  Verify exactly one landscape page, exact checkbox/widget count matching the inventory with all
  unchecked, and visually inspect the rendered page for clipping, overlaps or orphan headings.

## Paired standalone performance checks

`cedarcli test frontend-performance-paired` compares two prebuilt standalone CEE/CED bundles—or two
staged Template Designer `app/` directories with `--component designer`—without backend services,
Keycloak, accounts or repository fixtures. Pass production reactor/CI outputs (never dev-server
bundles) on an idle machine.

```bash
cedarcli test frontend-performance-paired --component cee \
  --baseline /path/to/before/cedar-embeddable-editor.js \
  --candidate /path/to/after/cedar-embeddable-editor.js \
  --output /path/to/new-report --samples 5
# Use --component ced for standalone cedar-embeddable-designer.js, or --component designer for staged app/ directories.
```

- **Lab method:** Freezes and hashes both inputs, runs five sequential alternating
  baseline/candidate pairs rotating fixed 5-field and 100-field fixtures, each in a fresh browser
  context (cold then warm cache) under the constrained profile (4× CPU, 1.6 Mbit/s down, 150 ms
  latency) over a static gzip/cached HTTPS server without Playwright request routing. Unknown
  hostnames fail DNS and unexpected origins fail. Missing assets, duplicate/pending requests,
  broken rendering/editing or uncaught errors fail the command; failed samples never enter medians.
  Refuses existing output directories and writes `report.json`, `summary.md` and screenshots.
- **Certificate-pinning rule:** The lab pins its temporary TLS certificate's public key in
  Chromium (with CORS headers for equivalent-page cross-origin fonts). Merely ignoring certificate
  errors prevents Chromium from writing responses to its HTTP cache, silently turning warm loads
  into full downloads; the lab verifies zero transferred bytes on warm script hits in a fresh page.
- **Designer & equivalent CEF:** `--component designer` measures both the staged Designer host
  (against fixed HTTP fixtures with real ETag/CORS/no-store semantics) and an equivalent bare page
  loading the exact same shared CEE/CEF/CEVCD/CED bundle, waiting for every real CEF summary and
  verifying deferred RDF/compatibility code stays unloaded. Bare CED uses fallback summaries and
  cannot substitute for CED+CEF.
- **Regression rules & CI budgets (`ops/e2e/frontend-perf/budgets.mjs`):** A timing regression
  requires a median paired increase exceeding both 10% and 100 ms for readiness, or both 15% and
  50 ms for blocking time over 50 ms; a CLS regression is an increase above 0.02. Fewer than five
  pairs, missing metrics or excessive MAD produce an explicit `inconclusive` verdict (in CI, one
  full rerun is granted for inconclusive noise, retaining both attempts; clear regressions and load
  failures never retry). Local CLI runs and daily calibration run without blocking budgets.

| Component | Budgeted against PR/push base | Budgeted against fixed reference |
| --- | --- | --- |
| CEE | readiness, blocking time, CLS | readiness, blocking time, CLS |
| CED | readiness, blocking time, CLS | readiness, blocking time, CLS |
| Designer and equivalent CEF | readiness | readiness |

- **CI workflow & fixed references:** CEE, CED and Designer workflows call pinned
  `.github/workflows/frontend-performance-paired.yml`, comparing each candidate against both its
  PR/push base and the fixed reference in `ops/e2e/frontend-perf/references.json` (explicitly
  reviewed updates only; never advances automatically). Because Nexus purges old dev packages,
  `ops/e2e/frontend-perf/published-bundle.mjs` reads release bases and references marked
  `published` directly from npmjs rather than rebuilding them. Reports and screenshots are retained
  for 30 days (`comparison.json` + per-attempt `report.json`). Update the reusable workflow SHA and
  `harness-ref` input together.
- **Daily calibration:** `Frontend performance calibration` runs at 02:17 UTC on GitHub-hosted
  Ubuntu 24.04 runners (identical workflow file kept on both `main` and `develop`), comparing
  identical bytes for CEE, CED and Designer/equivalent CEF with no retries. Collect at least 14
  distinct daily controls per stable browser/Node/platform/harness/reference cohort before changing
  budgets; runner CPU model does **not** split a paired cohort (each control records its CPU so
  per-CPU noise stays visible).

### Hosted readiness review and notifications

`Frontend performance readiness review` runs on GitHub-hosted Ubuntu runners after calibration or
full-stack measurement workflows complete (plus daily 05:47 UTC fallback and manual dispatch;
identical workflow on `main` and `develop` using a pinned review checkout).

- Counts the earliest complete successful control per UTC date per cohort (ignoring failed,
  incomplete or duplicate same-day runs; keeping noisy successful controls).
- Once 14 dates accumulate, evaluates a rolling 14-day window for readiness, blocking and CLS: zero
  false warnings and zero inconclusive rows signal eligibility for human threshold review (never
  automatically modifying budgets or pins).
- Opens/updates a GitHub issue assigned to `@martinjoconnor` once per milestone (no daily duplicate
  comments) and archives compact reports in `performance-calibration-history` (paired) and
  `full-stack-performance-history` (hosted full-stack, requiring all 340 samples + verified cleanup
  per day) for 90 days across default-branch runs.

Keep the checkout pinned to a trusted commit containing `ops/testing/run_unittest.py`, the
test fixtures and both review scripts. When moving a script or changing this workflow, run
its test command in a full checkout of that exact commit. A green measurement job can coexist
with a failed review. Confirm that the scheduled copy on `main` uploaded both history archives
and compare the last accepted UTC dates with the latest successful measurements.

### Performance decisions for the December 2026 measurements

The [December 24 review](https://github.com/metadatacenter/cedar-development/actions/runs/51692663587)
uses the reviewers from [CEDAR 3.0.12](https://github.com/metadatacenter/cedar-development/tree/1e09282bd0a5ca3d3a103d8aaf70a1a43bf84088/ops/e2e/frontend-perf).
The question was whether identical builds vary little enough to reject a change on timing alone.
Keep Designer readiness enforced, retain blocking time and cumulative layout shift (CLS) as
measurements, and keep full-stack timing advisory. No reference or threshold change is justified.

**Designer.** The latest 14 dates for Node 24.22.1 and Chromium 156.0.8078.4 (December 11–24 UTC,
cohort `3b7ac9246c72`) cover six CPU models. Across 336 comparisons of identical inputs there
were no false warnings. Readiness and CLS had 112 conclusive comparisons each. One of the 112
blocking-time comparisons was inconclusive. On [December 21](https://github.com/metadatacenter/cedar-development/actions/runs/50765749350)
the large Designer fixture with a warm cache showed a median paired change of −27 ms. The
candidate's five measurements had a median absolute deviation (MAD) of 372 ms, above the
354.6 ms noise limit. Baseline and paired-difference MADs were 126 and 259 ms. This was the
only inconclusive comparison in all 46 usable dates, including four on the affected AMD EPYC
9V45. One such observation cannot establish a CPU effect.

Node 24.24.0 starts a separate cohort (`570aec2ad870`, one date on December 24). Review CLS
and blocking time again after 14 comparable dates, keeping any noisy observations. Inspect
the per-CPU rows before enabling either check. Do not pool Node versions to reach 14 dates. Node 26.15.1 starts another cohort with the
measurement of December 30, 2026, and its 14th date falls on January 12, 2027.

**Full stack.** Only the Intel Xeon 6975P-C group (`22abf140819a`) reached 14 days. Its latest
14 of 16 dates span November 22–December 24 UTC on train `2.9.33-dev.20261107.2016`, with the
same Node 24.22.1 and Chromium versions. The other five groups had 1–11 days each. All 4,760
page loads in the window passed across 17 modern scenarios, two profiles, cold and warm caches
and five repetitions. Each run completed fixture cleanup.

For each page, take the longest completed request to the auth host and separately the longest
to an API host. This avoids adding concurrent requests. The trace includes silent sign-in and
one second of observation after readiness, and excludes initial credential entry. It contains
10,640 timed auth requests and 8,120 timed API requests. Exclude 1,960 canceled auth iframe
responses with HTTP 204 from durations. A page without a request of a given kind contributes
no time for that kind. These are browser timings, including network overhead.

| Median day-to-day variation | Normal | Constrained |
|---|---:|---:|
| Page readiness (34 scenario/cache combinations per profile) | 1.65% | 0.66% |
| Longest auth request (14 combinations) | 4.39% | 0.94% |
| Longest API request (16 combinations) | 7.14% | 0.46% |

Take each day's median of five repetitions per combination, divide the MAD across days by
their median, then report the median percentage across combinations. The constrained profile's
fixed network delay increases the denominator. Lower percentages alone cannot establish that
the backend became more consistent.

The normal, cold-cache small Designer fixture had two distinct readiness ranges. Nine daily
medians fell between 547 and 620 ms, five between 925 and 974 ms. Comparing those groups,
median readiness rose from 578 to 947 ms while the longest auth request stayed near 30 ms
and the longest API request fell from 120 to 107 ms. These summaries cannot isolate the
critical path or explain the split. See the [cold-load investigation](#designer-cold-load-timing-investigation) below.
Use paired runs on the current runtime to estimate false-warning rates before proposing a
full-stack timing limit.

**Reproduce the review.** From `cedar-development`, download the two retained archives
and inspect the Designer CPU and metric rows in `summary.md`. The request analysis reads
the original full-stack artifacts through authenticated `gh`, verifies their source digests,
dates and cohorts, and writes aggregate timings without URLs from the network traces.
Run it within the source artifacts' 90-day retention period. A missing source prevents replay
of request timings even if the compact archive still contains readiness measurements.

```bash
reports=$(mktemp -d)
gh run download 51692663587 --name performance-calibration-history --dir "$reports/paired"
gh run download 51692663587 --name full-stack-performance-history --dir "$reports/stack"
python3 ops/e2e/frontend-perf/request_variability.py \
  "$reports/stack/full-stack-history.json" 22abf140819a > "$reports/requests.json"
```

### Designer cold-load timing investigation

**December 24, 2026.** Does the second timing range come from slower rendering or from
detecting readiness late? The benchmark used Playwright's locator wait for the visible
`Unmodified` status. Its retry intervals grow to 500 ms. A template becoming usable just
after a check could wait nearly half a second for the next observation.

**Hosted evidence.** In the [14 comparable runs](https://github.com/metadatacenter/cedar-development/actions/runs/51692663587)
above, select all 70 normal-profile, cold-cache `designer-small` observations. There were
42 at 512–673 ms and 28 at 918–1,038 ms. Median first contentful paint was 40 ms in both
groups. Median blocking time above 50 ms was 171.5 and 173 ms respectively. The last
long task ended at a median 502.5 and 509.2 ms. These traces support a detection delay, but they did
not record when the status and fields actually became visible.

**Same-page experiment.** On the local signed-in stack, time both checks concurrently
from the same navigation. Independently sample each animation frame after DOM content
loads for visible `Unmodified` status, an enabled first field named `Field 001` in the
model and UI, and all five rendered field summaries. Compare when each check resolves
against that observation, before the common font and two-frame wait. Use cold contexts
with normal CPU and bandwidth, cycling through 0, 10, 15, 20, 25, 30, 35 and 45 ms of
emulated network latency three times. These are controlled probes of the polling boundary,
not a sample of user traffic.

| Median time from navigation | 20 ms latency | 25 ms latency |
|---|---:|---:|
| Visible controls and summaries | 495 ms | 581 ms |
| Locator-based check | 505 ms | 930 ms |
| Frame-based check | 503 ms | 588 ms |

Across 24 loads, the locator check lagged the independent observation by 8–354 ms,
including 12 lags of at least 100 ms. The frame check lagged by 7–12 ms. The browser
was Chromium 156.0.8078.4 with Playwright 1.64.1, matching the hosted run. Both checks
used the current field selector so the local Designer's textarea and the frozen build's
input represent the same field. The experiment establishes a benchmark delay and cannot
attribute every historical slow load to it.

**Decision.** Observe the status and visible field together on animation frames, retaining
the model, value, editability, summary, font and paint checks. Compare
[the two hosted harness revisions](https://github.com/metadatacenter/cedar-development/compare/44b8a1fac3a37d7b0693ed2ea4e811d54ad4fa76...0fecb298338959049ccd1688671809ac331ba413).
The fixed train, browser and application code did not change. Keep results from the new
suite hash separate. If the split returns, capture the independent frame timestamps on
the hosted runner and inspect navigation, silent sign-in and rendering together.

**Repeat locally.** Run `cedarcli test frontend-performance --profiles normal --scenarios designer-small --samples 5`
on the same idle native deployment at the prior harness revision `0416ff5d` and with
the change in `84ad0eba`. Include `designer-large` for a scale check. Verify matching
`outputs.designer.sha256` in the two `lab/artifacts.json` files. On Designer `bf4659cf`
(inventory `5b84110d11f1`) with Chromium 160.0.8195.19, all 20 corrected cold and warm
loads passed, with verified cleanup. The five small cold loads measured 192–218 ms
after the change and 233–831 ms before. Treat these separate runs as a functional check.
The same-page comparison isolates detection delay.

The constrained profile also passed all 16 loads with one pair per scenario and cache
state. One pair checks functionality only. Count paired control dates independently of
the new full-stack suite hash when reviewing limits.

**Hosted verification, December 25, 2026 UTC.** [The corrected run](https://github.com/metadatacenter/cedar-development/actions/runs/51697231972/attempts/2)
passed all 340 loads and verified deletion of all three fixtures. The five normal-profile
`designer-small` cold loads took 801, 631, 714, 613 and 618 ms in order. Compare them with
all nine earlier dates on the same AMD EPYC 9V74 runner model in the
[retained history](https://github.com/metadatacenter/cedar-development/actions/runs/51692663587)
(group `f71730ada1`). The application sources, image digests, browser and profiles matched.

| Normal cold loads | Previous check, 45 loads | Frame check, 5 loads |
|---|---:|---:|
| Median readiness | 1,016 ms | 631 ms |
| Loads above 900 ms | 43 | 0 |
| Median end of last long task | 568 ms | 575 ms |
| Median gap from last long task to readiness | 450 ms | 56 ms |

To reproduce, filter each original `report.json` by scenario, profile and cache as above.
For each load subtract the latest `startTime + duration` in `diagnostics.longTasks` from
`metrics.readyMs`, then take the median. This gap is approximate because the browser and
test runner start their clocks separately. All five gaps were 52–62 ms, including the
801 ms load, whose last long task ended at 739 ms. The 900 ms cutoff describes the old
cluster only. The disappearance of the extra wait is promising. One run cannot exclude
recurrence or establish an application speedup. The CLI and Node version also changed.
Keep collecting distinct dates for the new suite (`8d2fa4e16276`).

Keep the pinned CLI and the workflow's Node version aligned. The original CLI expected
24.22.1 and refused to measure with 24.24.0. The workflow checks the CLI toolchain
manifest before starting Docker. A failed setup can upload only a deployment manifest,
so verify that the archive contains a complete report from the successful attempt.

## Reporting-only performance suite

`cedarcli test frontend-performance` runs a full-stack laboratory outside the local reactor and
whole-stack smoke (timings never fail a run; broken pages, failed/pending/duplicate asset requests,
unexpected external origins, loading-contract violations—such as Workspace/Bridging loading CEE
eagerly or Designer loading deferred RDF/compatibility code—or failed fixture cleanup exit
nonzero). The hosted build train also invokes it with one normal-profile repetition as blocking
fresh-stack page/loading acceptance (see [BUILD-RUNBOOK.md](BUILD-RUNBOOK.md#create-a-train)).
Chromium's canceled HTTP 204 iframe responses are accepted while interrupted asset downloads fail.

Run against a running local `.orgx` stack while builds, smoke tests and other benchmarks are idle:

```bash
cedarcli test frontend-performance --plan
cedarcli test frontend-performance --check
cedarcli test frontend-performance --samples 5
cedarcli test frontend-performance --samples 3 --scenarios cee-standalone-small,cee-standalone-large,ced-standalone-small,ced-standalone-large
```

### Hosted full-stack measurements

`Full-stack frontend performance` runs daily at **03:17 UTC** and on manual dispatch (identical
workflow on `main` and `develop`, pinned harness checkout) on a fresh Ubuntu 24.04 runner against
Docker-hosted CEDAR APIs and Keycloak from the fixed immutable calibration train
`2.9.33-dev.20261107.2016` (verifying all image digests, standalone component tarballs and
bootstrap inputs before measuring; `--deployment-manifest` selects published train inputs instead
of a local reactor).

- Generates private ephemeral datastore/monitoring credentials and synthetic text-field fixtures
  only (no production deployment or BioPortal queries; Chromium DNS-blocks `.org` hostnames).
- Rewrites only the compiled `.org` domain literal in copied OpenView/Monitoring/Bridging assets to
  `.orgx` after verifying original digests. Container heaps/limits (512 MiB Java/OpenSearch/Neo4j/
  Keycloak) are CI fixture ceilings, not production sizing guidance.
- Retains `full-stack-performance` reports/CSV/screenshots for 90 days and sanitized service
  diagnostics for 14 days. Manual dispatch accepts 5 repetitions (340 samples, calibration) or 1
  repetition (68 samples, coverage check; excluded from the 14-day review).
- **Nexus input retention:** The 27 train images, 3 standalone component packages, matching
  admin-tool JAR and isolated CEE control dependencies are explicitly exempted from Nexus's 7-day
  and 30-day cleanup policies (`cedar_docker_7day_prerelease_purge`,
  `cedar_maven_7day_snapshot_purge`, `cedar_npm_7day_prerelease_purge`; preview evidence in
  [frontend-performance-retention.json](testing/frontend-performance-retention.json)). Retire those
  exemptions only when retiring the calibration cohort, and establish equivalent exemptions before
  starting a replacement cohort.

### Optional workstation scheduling

The unattended sweep uses hosted CI (the former workstation LaunchAgent is removed). If explicitly
reinstalled for a local investigation (runs at **03:30 Europe/Madrid**, DST-aware, requiring 10 min
idle, ≤60% of one logical CPU busy, free stack lock, clean trees, current components, monitoring
credentials and 10 GiB free disk):

```bash
cedarcli test frontend-performance-schedule --install   # or --status, --check, --remove
```

Gracefully interrupts and cleans up fixtures if user activity resumes or the run reaches 45
minutes. Evidence lives under `.cedar/reports/frontend-performance/scheduled/` (30-day report /
7-day frozen lab retention); any unverified cleanup blocks future sweeps until reconciled against
`fixtures.json`.

### Measurement coverage and method

Covers 17 modern scenarios (no legacy apps): Workspace dashboard and metadata editor, Template
Designer, OpenView template pages, Bridging and Monitoring dashboards, content index, standalone
CEE/CED/CEVCD, and `ced-integrated-small` / `ced-integrated-large` (loading Designer's exact shared
CEE/CEF/CEVCD/CED bundle and host fonts into a bare page to separate host wrapper cost from real
CEF summary rendering). Editor scenarios use fixed 5-field and 100-field templates; editing probes
type answers or labels without saving.

- **Delivery & auth:** Serves copied production assets (setting `cedarDevelopmentMode = false` so
  warm caching works) over a private loopback HTTPS/HTTP/1.1 server (HTML `no-store`, assets gzip +
  1h cache, no request interception) while real APIs/SSO go through nginx. For Monitoring
  (`MONITOR_READ`), pass `CEDAR_PERF_MONITOR_LOGIN` and `CEDAR_PERF_MONITOR_PASSWORD` (locally
  stored mode `0600` in `$CEDAR_HOME/.cedar/secrets/frontend-perf-monitor.json` for
  `frontend-perf-monitor@test.com`, never committed).
- **Profiles & probes:** Runs sequential rotated repetitions (fresh context -> cold -> warm ->
  interaction; temporary templates deleted and GET-verified in `fixtures.json`):

  | Profile | CPU | Network |
  | --- | --- | --- |
  | Normal | No slowdown | No artificial network limits |
  | Constrained | 4× slowdown | 1.6 Mbit/s down, 0.75 Mbit/s up, 150 ms latency |

  Probes target fixture inputs directly (avoiding slow whole-page accessible-name scans); Workspace
  dashboard readiness also waits for template action-report Resource Timing entries.
- **Outputs & interpretation:** Writes `report.html`, `report.json`, `samples.csv`, screenshots and
  `lab/artifacts.json` to `.cedar/reports/frontend-performance/<timestamp>/` (or an empty
  `--output`). Read LCP alongside CEDAR readiness; `blockingOver50Ms` is **not** Lighthouse TBT,
  scripted actions are **not** real-user INP, and HTTP/1.1 lab timing is diagnostic rather than
  production HTTP/2/3 latency.

## Default Three-Engine Coverage

All functional, accessibility, layout and shared-style cases across the eight modern frontend
suites—CEE/CEF, CED, CEVCD/term picker, Workspace, OpenView, Bridging, Monitoring and the Template
Designer host—run in **Chromium, Firefox and WebKit** by default. Newly added specs automatically
enter all three engines without maintaining an inclusion list. Pure pixel-baseline comparisons stay
in their pinned Linux ARM64 Chromium container; mixed specs run functional assertions in all three
engines and take screenshots only in their baseline environment.

- **Zero retries & failure artifacts:** All eight suites run with zero retries, opt-in traces
  (`CEDAR_TEST_TRACE=on`; Workspace Firefox keeps lightweight failure traces by default) and
  failure screenshots.
- **Hosted CI sharding:** CEE runs 4 duration-balanced shards (2 workers each) plus a
  `visual-coverage` exact-union check; Workspace, Monitoring and Template Designer host share one
  production build across 3 parallel engine jobs (2 workers each); CED runs 6 ordinary shards (2 per
  engine) plus 3 engine jobs for real CEE/CEF/CEVCD integration. Local CI mirrors these
  allocations; local reactor runs share the 16-slot host worker pool.
- **Safari / WebKit input-focus parity:** Linux WebKit focuses buttons/checkboxes/radios on pointer
  press whereas macOS Safari does not. Workspace (`browser/tests/fixtures.mjs`) and CEE
  (`visual/tests/support/test.ts`, enforced by lint) normalize Linux WebKit pointer focus to match
  Safari (keeping native drag behavior on links/draggables), and on macOS map `Tab` -> `Option-Tab`
  and input `Home`/`End` -> `Command-Left`/`Command-Right` under default Safari keyboard settings.
- **Promise-patching waits:** Embedded Angular components patch `window.Promise`, which can cause
  `page.waitForFunction` in Firefox/WebKit to resolve prematurely on a Zone-patched thenable. Use
  Playwright locator waits or runner-side `expect.poll` (and wait for the target document/element
  to attach before polling application state).
- **Single-scan axe (`Label in Name`):** Enable experimental `label-content-name-mismatch` inside
  the single WCAG 2.0/2.1/2.2 A/AA axe call and assert that the rule ran, rather than running a
  second scan per state.
- **Chromium full-tile rasterization:** Workspace and CEE Chromium projects pass
  `--disable-partial-raster` so cleared regions cannot retain stray pixels.
- **Explicit shadow-root `:lang()`:** Shadow-tree components set explicit `lang` attributes on
  their roots because engines differ in inherited `:lang()` resolution across shadow boundaries.

The whole-stack smoke queue also runs its selected authoring chain across all three engines (see
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md#end-to-end-smoke-test-opse2e)). Automated three-engine
suites do not replace native browser zoom, screen-reader speech, real Keycloak authentication,
authored media or translation quality checks.

<a id="accessibility-conformance"></a>

## Accessibility Conformance

Automated axe scans cover only part of WCAG. Conformance is tracked across all **55 WCAG 2.2
Level A and AA criteria** for the four core components and four modern host applications. Open
remediation and manual verification items live in
[FRONTEND-ROADMAP.md](FRONTEND-ROADMAP.md#accessibility).

**Evidence and status definitions:** A criterion is **Met** only when every part is backed by a
passing CI gate, an explicit behavioral spec, or a complete source review (for criteria source can
settle, e.g. no flashing or orientation lock). Remaining statuses are **Partial** (some parts
evidenced; rest needs tests or human/screen-reader/zoom verification), **Fails** (known defect),
**Unverified** (no evidence yet—e.g. authored media or real Keycloak sign-in), **Host** (owned by
embedding page), and **N/A**.

Every modern frontend runs axe WCAG 2.2 A/AA + `Label in Name` (scanning hover/focus, open menus,
overlays and dialogs, and measuring axe's undecided contrast/target items explicitly) plus the
shared `layout-resilience.spec` generated by `cedar-design-tokens` (320px reflow, 640×400 zoom
proxy, 1280px text spacing, placeholder contrast, and drawn boundary/icon/focus/selection
contrast). The design-token adoption check ratchets exceptions against the base revision so
recorded exceptions can only shrink.

### Scores

A surface's score is `Met / (55 - Host - N/A)`. Across all eight scorecards (383 applicable
criterion ratings): **218 Met, 137 Partial, 4 Fails and 24 Unverified** (plus 24 Host and 33 N/A).

| Surface | Met | Partial | Fails | Unverified | Host / N/A | Score |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| CED | 25 | 14 | 0 | 0 | 16 | 25 / 39 (64%) |
| CEE | 28 | 13 | 1 | 5 | 8 | 28 / 47 (60%) |
| CEVCD / Term picker | 27 | 12 | 0 | 0 | 16 | 27 / 39 (69%) |
| Workspace | 30 | 17 | 0 | 1 | 7 | 30 / 48 (63%) |
| OpenView | 27 | 20 | 1 | 5 | 2 | 27 / 53 (51%) |
| Bridging | 27 | 21 | 1 | 6 | 0 | 27 / 55 (49%) |
| Monitoring | 28 | 18 | 0 | 1 | 8 | 28 / 47 (60%) |
| Template Designer host | 26 | 22 | 1 | 6 | 0 | 26 / 55 (47%) |

- **Shared failure (1.3.5):** All 4 `Fails` ratings are the single CEE `Identify Input Purpose`
  limitation (`autocomplete="off"` without purpose tokens) inherited by OpenView, Bridging and
  Template Designer when a template collects the current user's personal information.
- **Inherited limits:** An embedded shadow-root component is not exempt from host conformance:
  OpenView, Bridging and Template Designer inherit CEE's 5 Unverified media criteria and 1.3.5
  failure, and integrated keyboard order / spoken announcements remain Partial until verified end
  to end. The [sign-in check](#sign-in-page-accessibility) covers the local Keycloak pages. No
  deployed sign-in or session recovery has been verified, leaving **3.3.8 Accessible
  Authentication** `Unverified` (and timing `Partial`) on Workspace, Bridging, Monitoring and
  Template Designer.
- **Shared resolved baselines:** Every target is ≥24px (or has a ≥24px equivalent target),
  `control-border-default` measures ≥3.09:1 as drawn, selection never relies on tint alone
  (`patterns.selected-outline` / `patterns.selected-frame`), and layout checks have zero recorded
  exceptions.

### CEE Media and Input-Purpose Review

Source review of `cedar-embeddable-editor` (`cedar-static-youtube.component.ts/html`,
`youtube-video-id.ts`, `template-markup-policy.ts`, `cee-public-api.ts`, `config-reader.ts`,
`cedar-input-text/email/phone`, `harness/test/text-inputs.spec.ts`): stubbed YouTube iframes in
automated tests cannot establish captions, audio descriptions or real player keyboard operation,
and `trustTemplateRichText: true` bypasses the default sanitizer and expands host review scope.
See the [CEE README](https://github.com/metadatacenter/cedar-embeddable-editor/blob/develop/README.md#accessibility-responsibilities)
for the author checklist.

| Criterion | Evidence in current implementation | Verdict and remaining verification |
| --- | --- | --- |
| 1.2.1 Audio-only and Video-only (Prerecorded) | Static rich text can carry a transcript/link; default sanitizer blocks native audio/video tags, but YouTube embeds may hold silent/audio-only media. | **Unverified:** review actual media and alternative completeness. |
| 1.2.2 Captions (Prerecorded) | Standard YouTube iframe; CEE does not supply/validate caption tracks or forward player query params. | **Unverified:** verify accurate synchronized captions in deployed player. |
| 1.2.3 Audio Description or Media Alternative (Prerecorded) | Adjacent descriptive text/link or pre-described video can be authored. | **Unverified:** verify alternative conveys full visual presentation. |
| 1.2.4 Captions (Live) | Video-ID parser accepts `/live/` URLs. | **Unverified** (not N/A): verify live captions for each live use. |
| 1.2.5 Audio Description (Prerecorded) | Supports video with described soundtrack; no separate description-track contract. | **Unverified:** listen to soundtrack (transcript alone does not satisfy AA). |
| 1.3.5 Identify Input Purpose | Text, email and phone inputs set `autocomplete="off"` with no purpose-mapping config. | **Fails** when collecting the current user's personal info; needs explicit declaration distinguishing current user from other subjects. |

### Browser Coverage and Native Zoom

Every modern frontend runs dedicated accessibility and layout projects across Chromium, Firefox and
WebKit (plus the shared layout checker's 70 regression fixtures across all 3 engines). Keyboard
order fixtures use explicit host-boundary markers where Playwright cannot reliably Tab into browser
chrome ([Playwright issue 39268](https://github.com/microsoft/playwright/issues/39268)).

**Resize Text (1.4.4) is Partial in all eight scorecards.** Native page zoom passes through 200%
in Chrome, Firefox and WebKit, and Firefox's text-only zoom passes through 200%. Safari's own zoom
controls and its text-only zoom have not been checked, and neither has a deployed server. The
640×400 viewport in the automated gate remains a layout proxy.

**Native zoom verification protocol:**
1. Use the browser's native page-zoom control (confirming displayed percentage) from 100% through
   intermediate steps to **200%**, checking ordinary editing, long values, menus, errors, nested
   content and embedded components as well as host chrome.
2. Operate every control via full keyboard navigation (`Option-Tab` / `Option-Shift-Tab` under
   default macOS Safari settings, or `Tab` / `Shift-Tab` with Full Keyboard Access), scroll to the
   end, and confirm nothing is clipped or obscured.
3. Repeat with browser **text-only zoom** where supported, and check **400% page zoom** from a
   1280px window for Reflow (1.4.10), recording the resulting CSS viewport and permitted 2D content.
4. Record browser/version, OS, page/state, zoom setting and outcome (with screenshots for findings),
   then restore 100%. Device scale factors, CSS zoom and viewport resizing do not substitute.

**Native zoom results, 2026-12-29 and 2026-12-30.** Each frontend's own `layout-resilience.spec` ran in a real
window on macOS 26.7.3, with the zoom set by the browser rather than by the page. Chrome
159.0.8154.113 and Firefox set it through their extension interface for tabs. Playwright's WebKit
27.2 set it through its page-zoom factor, which is WebKit's own zoom but not Safari's interface.
Firefox was 162.0 for CED, the picker and OpenView, 162.0.1 for CEE, and 157.0 for the other four.
Monitoring's text-only run on the second day used 162.0.1.
A state was measured only after the browser reported the zoom and the CSS viewport matched it. Each
run then tabbed through the state to its end. The text-only column for CED, Workspace and
Monitoring comes from the second day, on those commits with the fixes for text the first day's run
found cut. The page zooms were not repeated, because the fixes apply only while text alone is
enlarged.

| Zoom | Window | CSS viewport |
| --- | --- | --- |
| 150% | 1280×800 | 853×533 |
| 200% | 1280×800 | 640×400 |
| 400% | 1280×900 | 320×225 |
| 400%, Firefox | 1200×900, because Firefox draws it at 375% | 320×240 |
| 200%, Firefox text only | 1280×800 | 1280×800 |

The table counts the states measured at each zoom. They include ordinary editing, long values,
nested content, menus, dialogs, errors and failed loads.

| Surface | Source | 150% and 200%, each engine | 400%, each engine | Text only, Firefox |
| --- | --- | --- | --- | --- |
| CED | `01697cf`, text only `d05403e` with the fix | 15 pass | 18 pass | 15 pass |
| CEE | `a9f10044` | 36 pass | 38 pass | 36 pass |
| Term picker | `143e0a1` | 12 pass | 13 pass | 12 pass |
| Workspace | `0be5fdc2`, text only `972fb08e` with the fix | 25 pass | 25 pass | 25 pass |
| OpenView | `3f9d051` | 31 pass | 31 pass | 31 pass |
| Bridging | `dd7f6ab` | 22 pass | 22 pass, 6 of them by eye in Firefox | 22 pass |
| Monitoring | `9d0d76f`, text only with the fix | 38 pass | 38 pass | 38 pass |
| Template Designer host | `f2c81781` | 37 pass | 37 pass | 37 pass |

Some results need reading with care:

- **Workspace, text only.** The list wraps a name its column cannot hold, as it does on a phone, and
  keeps each row's buttons in view. The version column then lies partly under those buttons, and the
  list scrolls sideways to show it.
- **CED, 150% and text only.** The check reports controls behind Preferences and Define Presets as
  covered. An open dialog is meant to cover them, and the check reports the same at 100%.
- **Bridging, 400% in Firefox.** Six states assert that a notification is wholly in view, and
  Firefox's rounding leaves 99.8% of it there. The captures show it whole.
- **Workspace, 400% in WebKit.** The category description reports 1072 px of content in a 286 px
  box. The figure is four times the width of its text, which wraps and does not scroll sideways.
- **CEE, text only.** One test fails because it expects a long email address to take two lines,
  and the address fits on one in a 1280 px viewport.

**Text-only zoom in the test suites.** A `text-zoom.spec` in the `browser/` directory of Workspace,
CED and Monitoring holds the three fixes. It runs only in the `firefox` project, which starts
Firefox with two preferences: `ui.textScaleFactor` at 200, and `browser.display.os-zoom-behavior` at
2, which applies that factor to text alone. Text doubles, the viewport keeps its size, and an `em` in
a media or container query doubles with the text. A stylesheet can therefore detect enlarged text by
pairing a width in pixels with the same width in `em`. The rules that fix Workspace and CED do so, and
never match at 100% or under page zoom.

Tables in Monitoring and CED scroll sideways inside their own container at 400%, which Reflow
permits. The checker's estimate of a placeholder's width doubles under Firefox's text-only zoom, so
the driver halves it.

The component states ran against each repository's fixtures, not a deployed server. Captures,
per-state records and the driver are in `$CEDAR_HOME/.cedar/reports/native-zoom-20261229/`, and the
second day's captures and records in `native-zoom-20261230/` beside it. To
repeat a run, load `driver/native-zoom.cjs` through `NODE_OPTIONS=--require`, as `driver/run.sh`
does.

Safari 27.2 needs a person: its driver refuses to start until **Allow remote automation** is
enabled in Safari's Developer settings, and it offers no control over zoom. Follow the protocol
with **View > Zoom In**, then hold Option for **Make Text Bigger**.

<a id="sign-in-page-accessibility"></a>

### Sign-In Page Accessibility

Workspace, Bridging, Monitoring and the Template Designer host all sign in through Keycloak's
`cedar-03` theme, which no frontend fixture draws. `smoke:signin-theme` checks the theme that a
running Keycloak serves:

```bash
npm --prefix ops/e2e run smoke:signin-theme -- --widths=1440,375 --output=/absolute/path/to/new/evidence
```

It opens nine states in Chromium and in WebKit with touch: sign-in, a rejected password, recovery,
a recovery error, registration, registration errors, an unknown client, an expired link and a
missing cookie. Each state must state its language, fit its window, draw its links at 4.5:1 or more
and pass axe. Sign-in, recovery and registration fields must carry the `autocomplete` purpose a
password manager reads, and must accept pasted text. The run ends with a real sign-in using pasted
credentials. The check also fails when the theme in the Keycloak image differs from the
`os-mirror` theme it is copied from.

On 2026-12-29 all 36 combinations passed at 1440 and 375 px against Keycloak 26.8.4 on macOS
26.7.3, with captures in `$CEDAR_HOME/.cedar/reports/signin-theme-20261229/after`. The theme now
carries its own copy of Keycloak's recovery template, which gives the username field the purpose
`username`. On 2026-12-30 all 36 combinations passed again with the recovery states held to that
purpose. That run kept no captures.

An earlier capture of a deployed server showed links at 3.87:1, no page language, a 500 px page in
a 375 px window and a video link wider than its container. The capture dates from 2026-12-10, and
`os-mirror` has carried the four fixes since 2026-11-30, so the server had an older copy than the
source. A server running the Keycloak image would show the same, because the image's copy of the
theme lacked the fixes until 2026-12-23. When a deployed page shows one of these again,
compare its theme with `os-mirror` before editing the source.

The check does not reach a staging or production server, follow a mailed recovery link or let a
session expire.

<a id="monitoring-screen-reader-protocol"></a>

### Monitoring Screen-Reader Protocol

Run with VoiceOver/Safari (macOS) and NVDA/Firefox (Windows) against built Monitoring using an
account with `MONITOR_READ` (record browser/reader versions, report state, expected vs actual
speech and focus; browser fixtures can supply deterministic failures/delayed traces but do not
verify real sign-in):

1. **Live Log Explorer:** Hear Loading then result count/page once without moving focus. Repeat
   Reload with identical results and confirm re-announcement. Trigger an API failure, hear the
   error, retry successfully and confirm the old error is no longer read.
2. **Log table:** Navigate by row/column; hear each cell and copy instruction; activate with Enter
   and Space and verify copied value + confirmation. Expand/collapse a row and hear name + state.
3. **Request trace modal:** Tab to *Open trace*; hear *Request trace* as a modal with focus on
   Close. Navigate the waterfall table and copy request ID; hear confirmation inside the modal.
4. **Modal trap & cancellation:** Confirm Tab/Shift-Tab stay inside the trace, Escape and Close
   return focus to *Open trace*, and closing a delayed trace prevents late replies from reopening
   or speaking.
5. **Refresh controls:** On *Health Checks*, *Queue Counts* and *Search Index*, hear refresh
   checkbox interval/state; uncheck during an active read (values stay frozen), press Reload
   (updates once while unchecked), then recheck (fetches immediately). Repeat on *Worker Lag* and
   *JVM Insight*.
6. **Search rebuild:** Pause while a rebuild runs (display freezes while server continues); resume
   and verify progress/completion without redundant announcements on unchanged polls, including
   failure and recovery paths.

### WCAG 2.2 Criterion Matrix

Reassess affected criteria after any change that touches them. Note on CED 3.3.2: by design
decision, a field card's name box carries no visible caption (placeholder when empty; accessible
name `"Enter field name"` when populated), while option boxes and library search retain visible
labels (`persistent-labels.spec.ts`).

| Criterion | Lvl | CED | CEE | Picker | Workspace | OpenView | Bridging | Monitoring | Designer host |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1.1.1 Non-text Content | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.2.1 Audio-only / Video-only | A | N/A | Unverified | N/A | N/A | Unverified | Unverified | N/A | Unverified |
| 1.2.2 Captions (Prerecorded) | A | N/A | Unverified | N/A | N/A | Unverified | Unverified | N/A | Unverified |
| 1.2.3 Audio Desc. / Media Alt. | A | N/A | Unverified | N/A | N/A | Unverified | Unverified | N/A | Unverified |
| 1.2.4 Captions (Live) | AA | N/A | Unverified | N/A | N/A | Unverified | Unverified | N/A | Unverified |
| 1.2.5 Audio Desc. (Prerecorded) | AA | N/A | Unverified | N/A | N/A | Unverified | Unverified | N/A | Unverified |
| 1.3.1 Info and Relationships | A | Partial | Met | Partial | Partial | Partial | Partial | Partial | Partial |
| 1.3.2 Meaningful Sequence | A | Met | Partial | Met | Met | Partial | Partial | Met | Partial |
| 1.3.3 Sensory Characteristics | A | Met | Met | Met | Partial | Partial | Partial | Partial | Partial |
| 1.3.4 Orientation | AA | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.3.5 Identify Input Purpose | AA | N/A | Fails | N/A | N/A | Fails | Fails | N/A | Fails |
| 1.4.1 Use of Color | A | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 1.4.2 Audio Control | A | N/A | Met | N/A | N/A | Met | Met | N/A | Met |
| 1.4.3 Contrast (Minimum) | AA | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.4.4 Resize Text | AA | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 1.4.5 Images of Text | AA | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.4.10 Reflow | AA | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.4.11 Non-text Contrast | AA | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.4.12 Text Spacing | AA | Met | Met | Met | Met | Met | Met | Met | Met |
| 1.4.13 Content on Hover/Focus | AA | Met | Partial | Met | Met | Partial | Partial | Partial | Partial |
| 2.1.1 Keyboard | A | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 2.1.2 No Keyboard Trap | A | Partial | Partial | Met | Met | Partial | Partial | Partial | Partial |
| 2.1.4 Character Key Shortcuts | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 2.2.1 Timing Adjustable | A | Met | Met | Met | Partial | Partial | Partial | Partial | Partial |
| 2.2.2 Pause, Stop, Hide | A | Met | Met | Met | Partial | Met | Met | Met | Met |
| 2.3.1 Three Flashes / Below | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 2.4.1 Bypass Blocks | A | Host | Host | Host | Met | Met | Met | Met | Met |
| 2.4.2 Page Titled | A | Host | Host | Host | Met | Met | Met | Met | Met |
| 2.4.3 Focus Order | A | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 2.4.4 Link Purpose (In Context) | A | N/A | Met | N/A | Met | Met | Met | Met | Met |
| 2.4.5 Multiple Ways | AA | Host | Host | Host | Partial | Partial | Partial | Partial | Partial |
| 2.4.6 Headings and Labels | AA | Met | Partial | Partial | Met | Partial | Partial | Partial | Partial |
| 2.4.7 Focus Visible | AA | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 2.4.11 Focus Not Obscured (Min) | AA | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 2.5.1 Pointer Gestures | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 2.5.2 Pointer Cancellation | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 2.5.3 Label in Name | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 2.5.4 Motion Actuation | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 2.5.7 Dragging Movements | AA | Met | Met | Met | Partial | Met | Met | Met | Met |
| 2.5.8 Target Size (Minimum) | AA | Met | Met | Met | Met | Met | Met | Partial | Met |
| 3.1.1 Language of Page | A | Host | Host | Host | Met | Met | Met | Met | Met |
| 3.1.2 Language of Parts | AA | Partial | Met | Met | Met | Partial | Partial | Met | Partial |
| 3.2.1 On Focus | A | Partial | Met | Met | Met | Met | Met | Met | Partial |
| 3.2.2 On Input | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 3.2.3 Consistent Navigation | AA | Host | Host | Host | Met | Met | Met | Met | Met |
| 3.2.4 Consistent Identification | AA | Met | Met | Partial | Partial | Partial | Partial | Partial | Partial |
| 3.2.6 Consistent Help | A | Host | Host | Host | Met | Met | Met | Met | Met |
| 3.3.1 Error Identification | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 3.3.2 Labels or Instructions | A | Partial | Partial | Met | Met | Partial | Partial | Met | Partial |
| 3.3.3 Error Suggestion | AA | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 3.3.4 Error Prevention | AA | Host | Host | Host | Partial | N/A | Partial | N/A | Partial |
| 3.3.7 Redundant Entry | A | Met | Met | Met | Met | Met | Met | Met | Met |
| 3.3.8 Accessible Authentication | AA | Host | Host | Host | Unverified | N/A | Unverified | Unverified | Unverified |
| 4.1.2 Name, Role, Value | A | Partial | Partial | Partial | Partial | Partial | Partial | Partial | Partial |
| 4.1.3 Status Messages | AA | Partial | Met | Partial | Partial | Partial | Partial | Partial | Partial |

**Host evidence pointers** (each host also runs `browser/tests/accessibility.spec.mjs` and
`layout-resilience.spec.mjs`):
- **OpenView:** `browser/tests/{folder-cards,translations,response-matrix}.spec.mjs` and
  `app.component.{ts,html}` (preview Escape/focus return, language/title, main landmark).
- **Bridging:** `browser/tests/{doi-matrix,notices}.spec.mjs` and `doi-{requester,saver}/`
  (persistent live regions, retained success DOI without auto-dismiss timeout, focus return).
- **Monitoring:** `browser/tests/{response-matrix,store-unavailable,no-access,monitoring-interactions-accessibility}.spec.mjs`
  (native cell/row buttons, modal Request trace with cancellation on close, pause/reload refresh
  controls on Health Checks / Queue Counts / Search Index / Worker Lag / JVM Insight, persistent
  query/rebuild live regions).
- **Template Designer host:** `browser/tests/{host-states.mjs,opening-access,save-matrix,save-recovery,save-uncertainty}.spec.mjs`
  and `app/index.html` (named version dialog, persistent status/error regions, uncertain writes).

## Shared text policies in browser consumers

Position-specific text/identifier rules, exact-number ownership, regex semantics, provenance
timestamps and validation categories are defined in
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md#shared-text-and-identifier-contract). This section covers
only browser consumer wiring and host save-policy behavior.

- **Package entry points:** CEE/CEF and CED import `TextPolicy`, `IdentifierPolicy`,
  `FieldValuePolicy`, `TemplateValueValidator` and `InstanceValidator.validateReport` from the main
  model package they already bundle. CEVCD, Workspace, Template Designer host, OpenView and
  Bridging import the lightweight `cedar-model-typescript-library/policy` entry (capped at 23 KB
  across CJS/ESM/UMD, exposing `ValidationPolicy` and finding/save-policy types). Legacy Template
  Editor copies `policy.umd.js` (`CedarValidationPolicy`) and lazy-loads `index.umd.js`
  (`CedarModelTypescriptLibrary`) via `gulp copy:model` only for YAML preview/copy. All consumers
  are listed in `ops/build/frontend-train.json`.
- **Locale & Unicode gate:** CEVCD's `npm run test:unicode` verifies the packaged UMD policies in
  Chromium, Firefox and WebKit under English and Turkish locales. Keep display grapheme counts
  separate from JSON Schema code-point lengths; folded search text never replaces stored strings.
- **Exact numeric text & `RegexChecks`:** Workspace, Designer host, OpenView and Bridging
  use exact-number comparison at HTTP and uncertain-save boundaries. CEE/CEF retain exact numeric
  text (rejecting exponent notation and redundant leading zeros and counting trailing fractional
  zeros toward decimal places); CED retains raw invalid bound/default inputs until valid. Regex
  evaluation runs asynchronously through `RegexChecks`, with the matcher the Java validator runs: draft
  changes cancel stale runs, hosts disable Save while pending, and a pattern that takes too much work, an
  invalid pattern and a mismatch remain distinct findings.
- **Host save policy (`canSave`, `blocksSave`, `structurallyValid`):**
  - Legacy Workbench strips `$$` transport bookkeeping at the exact-JSON boundary before handing an
    artifact to CEE while keeping its ETag and preserving genuine undeclared properties.
  - CEE/CEF report structural defects as blocking `error` findings and well-formed constraint or
    completeness issues as saveable amber `warning` findings (`isValid` stays stricter than
    `canSave`; reading `currentMetadata` never mutates or clears structural findings).
  - CED applies the template save policy to defaults and definitions, verifying controlled terms
    against exact version-aware constraints and authorities against bridge endpoints. Pending
    lookups block Save; confirmed failures block defaults; settled `unavailable` / `not-checked`
    results remain saveable warnings (`valid: false`, `canSave: true`). Semantic evidence caches by
    identifier + complete constraint snapshot for 5 minutes (passed/failed) or 30 seconds
    (unavailable/not-checked) and cancels on field edits.
- **Final verification:** Changes touching shared text/validation policy require `cedarcli build
  java`, local backend redeployment and `cedarcli build frontends` (serving and smoking all
  consumers together).

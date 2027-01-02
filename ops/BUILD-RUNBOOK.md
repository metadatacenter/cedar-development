# CEDAR Build Runbook

A build train publishes an immutable set of Maven, npm and Docker artifacts from exact source
commits. Versions are changed only in disposable checkouts; native `develop` keeps its ordinary
`<NEXT>-SNAPSHOT` versions. Maven train artifacts use `<NEXT>-dev.YYYYMMDD.HHMM` in Nexus
`cedar-maven-dev`.

For local development, use `cedarcli build frontends` (build, checks, redeploy and smoke) or
`cedarcli test frontends` (build and checks), under the
[SNAPSHOT completion contract](FRONTEND-RUNBOOK.md#the-reactor). The clean, captured-source
requirements below apply to train publication. The explicit
`split-frontends --server-payload` path follows the
[deployment procedure](PROD-DEPLOY-RUNBOOK.md#6--verify-and-rebuild-every-cee-host-to-the-intended-version).

Negative subprocess statuses are Unix signals. The controllers report `SIGABRT`, `SIGKILL` or
`SIGSEGV` and point to macOS Diagnostic Reports or Linux coredumps.

Keep the three identities distinct:

| Identity | Meaning | May its bytes change? |
| --- | --- | --- |
| `<NEXT>-SNAPSHOT` | Native-development convenience version on `develop` | Yes |
| `<NEXT>-dev.YYYYMMDD.HHMM` | One recorded development build train | No |
| `<RELEASE>` | A formal CEDAR release | No |

Operators never type the timestamp for a new train. `cedarcli` allocates it. The only train ID an
operator supplies is an existing one passed to `--resume` or `--train`.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Prepare publication targets | [One-Time Administration](#one-time-administration) |
| Check readiness, rehearse release intent and publish | [Create a Train](#create-a-train) |
| Recover an interrupted or failed publication | [Resume a Failed Train](#resume-a-failed-train), [Failure Diagnosis](#failure-diagnosis) |
| Diagnose Nexus rate limits or probe uploads | [Nexus Failure Budget and Optional Write Probe](#nexus-failure-budget-and-optional-write-probe) |
| Inspect recorded artifacts and state | [What the State Branch Contains](#what-the-state-branch-contains), [Train Timing and State Writes](#train-timing-and-state-writes) |
| Deploy the completed images | [Use a Train for Docker](#use-a-train-for-docker) |
| Check registry availability | [Publication-Target Canary](#publication-target-canary) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## One-Time Administration

The Nexus hosted Maven repository must be named `cedar-maven-dev`, use the **Release** version
policy, and have **Disable redeploy** selected. The two Docker hosted repositories are
`docker-cedar`, for the 25 runtime images, and `docker-cedar-internal`, for the two Java base
images and the pre-baked `cedar-acceptance-harness` image used by `verify-docker-train` and
`whole-stack-smoke` (built automatically via `.github/workflows/acceptance-harness-image.yml` or
self-bootstrapped on pull miss). Both use HTTPS path-based routing and **Disable redeploy**.
Anonymous read access is sufficient for deployments; the GitHub Actions account needs write and
read access.

The `cedar-development` repository needs access to the existing organization secrets
`BMIR_NEXUS_USERNAME` and `BMIR_NEXUS_PASSWORD`. Its Actions workflow also needs permission to
write repository contents. The workflow uses that permission only for the dedicated `build-trains`
state branch.

## Create a Train

A request to run a train authorizes committing and pushing verified fixes needed to pass
its gates. Follow [Release fixes](RELEASE-RUNBOOK.md#release-fixes) without asking again.

Optionally rehearse the side-effect-free local preflight from a configured CEDAR shell:

```bash
cedarcli publish train --dry-run
```

The dry run uses the real local dispatch gate, prints the dispatch command and a prospective ID,
and changes nothing. The ID is not reserved; a real dispatch allocates again. It neither starts
Actions nor publishes artifacts, changes client configuration or writes a manifest.

### Preflight and CI Evidence

Preflight runs two phases and collects every finding within each:

| Phase | Required checks |
| --- | --- |
| Local (seconds) | Maven/npm/27-image configuration; lock baselines; clean, pushed source; component consistency; npmrc key names; clean-archive packing of every published npm surface (`prepack` must work without checkout `node_modules`); CEE's visual and CED's browser suites listed through the train's own Playwright report wrapper (must match each package's config count); the fresh-stack terminology fixture's recorded digest and two stores (`ops/terminology/terminology_fixture.py verify`). |
| Remote (roughly 90 seconds) | GitHub authentication and workflow; exact remote `develop` CI; cross-repository contracts covering their consumers; matching local/remote heads; idle train slot and unused ID; anonymous source access; anonymous access to each MCP server at `main` and green CI at `cedar-artifact-rest-mcp`'s `main` head (`ops/build/docker_acceptance.py probe-smoke-sources`); passing smoke record for those heads; publication-target availability. |

A rehearsal runs both phases whatever the first one finds so long remote repairs can overlap local
fixes. A real dispatch stops after a local refusal.

- **Publication targets.** Preflight checks Nexus service/writable status, the `cedar-maven-dev`
  root, npm's `/-/whoami`, and the Docker Registry v2 token challenge using HTTP reads only (no
  `docker login`/`logout` or credential changes). Credentials come from `BMIR_NEXUS_USERNAME` /
  `BMIR_NEXUS_PASSWORD`, falling back to `bmir-nexus-releases` in `~/.m2/settings.xml`. Because
  `cedar-maven-dev` uses the Release policy, artifact-level `maven-metadata.xml` is not expected
  and is not a valid health probe there.
- **Anonymous source access.** Every source repository (including CEVCD and CED without Maven
  phases, plus each MCP server cloned during Docker smoke) is tested with unauthenticated
  `git ls-remote`, stripping credential helpers, askpass and injected Git configuration. A private
  repository or missing `develop` fails before hosted state is recorded; if discovered after
  dispatch, the ID is spent and recovery needs a new train.
- **Exact-SHA CI and `cedar/local-ci`.** Run `cedarcli check ci` after a release and before a
  train; it lists captured `develop` heads without passing CI, links their runs and prints
  `gh run rerun --failed`. A commit passes on a green GitHub Actions run or a passing
  [local CI](BACKEND-RUNBOOK.md#local-ci) commit status (`cedar/local-ci`). Because the hosted
  runner holds no workstation records, dispatch refuses a commit whose only evidence is a local
  workstation record (such as one created with `--no-status`); publish it first with
  `cedarcli ci status --post`. The hosted train cannot infer the starting commit of a
  repository's push. It accepts local evidence covering all paths under the captured registry
  entry, or a recognized release attestation. If the captured CLI predates push-range checks,
  the train reads Actions results. The exact-SHA probe reads every page and rejects incomplete
  responses. The probe (shared between local and hosted preflight)
  retries only a brief GitHub indexing absence and transient network or 500/502/503/504 errors,
  naming repository, SHA, attempt and delay. Pending (with workflow URL), red, 401/403, malformed
  data and persistently absent runs fail early. Each workflow answers for itself—one whose every
  run at the commit was cancelled blocks until rerun—while a repository with no workflow is named
  and relies on the train's own build gates. When `cedar-artifact-rest-mcp` `main` CI failed on a
  transient download (such as a 429 from Maven Central), `gh run rerun <RUN_ID> --failed` clears it.
- **Release-machinery gates.** `cedar-cli` must have a green `CI` run and `cedar-development` must
  have a green `Release tooling CI` run at their exact captured commits. Both local and hosted
  preflights deliberately exclude the in-progress `Immutable development build train` workflow from
  that decision.
- **Cross-repository contracts.** `cedarcli` treats workflows that check other repositories as
  contracts:
  - `cedar-design-tokens` (`Consumer contracts` and `Token readers`, checking out eight consumers
    at `develop`);
  - `cedar-project` Error Prone (checking out the 22 other Java repositories at `develop`,
    compiling libraries, microservices and the Keycloak event listener with `-Pnullaway` and the
    whole reactor with `-Perror-prone` against twenty high-severity bug classes; ~8 minutes); and
  - `cedar-terminology-server` CI (sparsely checking out `ops/e2e/fixtures` from
    `cedar-development` to open the fresh-stack terminology store read-only; only changes to that
    directory make it stale).

  Because a consumer push does not trigger a contract workflow, `cedarcli check ci` requires the
  newest run of each contract at its `develop` head to be green and started after every consumer
  head was pushed (documentation-only and `pom.xml`-version-only commits are excluded). GitHub's
  daily scheduled Error Prone run runs from `main` and does not count for `develop`. Preflight and
  `--dry-run` refuse a non-green contract, and `cedarcli check unattended` refuses one that is
  stale or red. Dispatch stale contracts before the train with:

  ```bash
  cedarcli check ci --dispatch-stale-contracts
  ```

### Smoke Gate and Inventory Checks

- **Whole-stack smoke.** Dispatch requires the
  [qualifying smoke evidence](TESTING-RUNBOOK.md#ci-trains-and-release-evidence) for the exact
  captured heads and committed inventories, unless `--skip-local-smoke` is passed to rely on the
  clean-room empty-volume Docker smoke run by `verify-docker-train`. `cedarcli test e2e` records
  all four tiers under `ops/e2e/reports/smoke-gate/`, and `cedarcli build frontends` reuses a
  matching passing record unless `--force-smoke` is given. When every frontend repository carries a
  passing exact-SHA `cedar/local-ci` status, `build-train.yml` assembles and verifies clean
  checkouts and payloads without repeating per-repo browser/visual shards; pass `--full-verify`
  (`full_verify=true`) to force every remote shard. See
  [runtime prerequisites and live-provider boundary](TESTING-RUNBOOK.md#runtime-acceptance).
- **Components and CI environment.** `cedarcli check components` runs in preflight (and
  independently) and refuses served bytes absent from a host's lock, custom elements absent from
  locked bundles, or pins unexplained by source history; merely lagging a published component is
  advisory. `cedarcli check ci-env` is advisory, comparing Java workflows with
  `ops/checks/ci-env-block.yml` (`--apply` repairs copies for review and separate commits).
- **Lock baselines, `allowScripts` and npmrc.** `ops/build/frontend-train.json` binds every npm
  install surface to its reviewed lockfile SHA-256 and baseline advisory counts. A changed
  dependency graph stops in preflight and names the repository and lockfile. Use
  `cedarcli publish baselines` to list moved locks and `cedarcli publish baselines --refresh` to
  recompute digests and `npm audit` counts for review and commit in `cedar-development`. Because
  npm's audit service can answer inconsistently right after an advisory lands, query npmjs directly
  when checking a lock's current state:
  `npm audit --package-lock-only --prefer-online --registry=https://registry.npmjs.org/`. This is
  a no-silent-regression gate (CEE's shipped dependency audit remains a separate blocking
  zero-vulnerability gate). Required npm 11 lifecycle scripts must be explicitly pinned in
  `allowScripts`, and both trains and releases enforce `strict-allow-scripts`. Local preflight also
  inspects `~/.npmrc` key names once without reading values: obsolete authentication settings block,
  while harmless future-version author-setting warnings are reported once. Releases automatically
  refresh root lock baselines in `frontend-train.json` when stamping versions.

### Check a Release-Intended Train Before Dispatch

When a train is intended for a release, supply the release targets before spending a train:

```bash
cedarcli publish train \
  --release-version 3.0.11 \
  --next-version 3.0.12-SNAPSHOT \
  --cee-version 2.0.38 \
  --ced-version 0.1.5 \
  --cevcd-version 1.0.2 \
  --dry-run
```

`--release-version`, `--next-version`, and `--cee-version` are required together for release
intent; `--ced-version` and `--cevcd-version` are optional alongside them to rehearse public CED
and CEVCD promotion proofs early. Ordinary development trains need none of these options. Remove
`--dry-run` to dispatch after the checks pass.

The release target must match the train base, and `--next-version` must advance. As `release plan`
does, the check activates Java 21 and Node 26.15.1 on `PATH` when the shell offers other versions
(printing a `Toolchain:` line for each substitution), and validates release credentials, target
refs, registry occupancy, toolchain and source contracts before dispatch.

The same checks rehearse the promotion proofs `release plan` runs once the train exists:

- **CEE** is compared against the development package CEE's CI published for the captured `develop`
  commit. A refusal stops dispatch (release CEE from `develop` or remove the difference first),
  except when CEE's model or design-token pins name commits other than the train's, in which case a
  refusal is advisory until pins are moved.
- **CED and CEVCD** (when `--ced-version` / `--cevcd-version` are supplied) are similarly rehearsed
  against any Nexus development package recording the captured `develop` commit; if no such
  development package exists yet, or a public package is not yet on npmjs, the proof waits for
  `release plan`.

Pre-train checks also survey every release repository's remote `main`/`develop` sources and
required license files. Main-only paths are labeled as declared generated distributions or
source/unclassified files; neither label bypasses review. After reviewing a replacement, repeat
`--accept-main-only <REPOSITORY>` for each accepted repository. That flag requires release intent
and does not carry into `release plan|start`—supply the reviewed acceptance there again.

### Dispatch and Watch

Create the train:

```bash
cedarcli publish train
```

The command repeats preflight, derives the train ID from `cedar-parent` and the UTC minute, and
dispatches the workflow. Follow compact status with:

```bash
cedarcli publish train-status --watch
```

Without an ID this reports the newest dispatched train; an explicit ID selects an older one. It
reports Maven, all three npm stages, the Docker plan, compact completed/running/queued/failed
counts for the 27-image matrix, final verification, and a quiet one-minute heartbeat during long
unchanged stages. Without `--watch`, it prints a one-shot status and recovery decision. For full
GitHub step logs, dispatch prints the run URL and exact `gh run watch` command:

```bash
gh run watch <RUN_ID> --repo metadatacenter/cedar-development --compact --exit-status
```

### Maven and Frontend Stages

The workflow first captures exact `develop` commits for every Java, npm, frontend, Docker, CLI and
orchestration repository. Hosted preflight validates all captured files and cross-repository
configuration, enforces exact-SHA CI and `IMAGE_VERSION == CEDAR_MAVEN_VERSION == <train snapshot>`,
and runs the read-only publication-target probes. Only after hosted preflight passes does it record
the immutable source manifest `trains/<TRAIN_ID>.json`.

Hosted dependency caches are keyed by OS, architecture and committed POM/lockfile content before
stamping or wiring, with stage-specific npm caches. Only npm download content and third-party Maven
dependencies are cached—never checkouts, credentials, test results or build outputs.

After preflight, Maven assembly and the npm chain run independently:

- **Maven assembly.** Builds in reactor dependency order: (1) `cedar-parent`, (2) `cedar-libraries`,
  (3) `cedar-project`, (4) `cedar-clients`, using two threads per phase by default
  (`build_train.py build --threads 1` for serial diagnosis, max eight). Phases install into a
  job-local repository seeded only with cached third-party downloads (CEDAR artifacts excluded) and
  deliberately pass `-DskipTests` (run `cedarcli build java` or verify per-repo CI before
  dispatch). Release-only Maven settings plus two gates—rejecting `-SNAPSHOT` in any stamped POM
  and any `org/metadatacenter/**/**-SNAPSHOT` directory in the job-local repository—prevent mutable
  snapshots from leaking into immutable jars. The train timestamp sets the Maven archive output
  timestamp for reproducible bytes. Publication uploads `org.metadatacenter` files only after all
  phases compile. Under Nexus's no-redeploy rule, an existing destination path is skipped only when
  its bytes match identically; different bytes are a hard failure. After publication, the workflow
  verifies the Nexus inventory required by Docker before writing `completed/<TRAIN_ID>.json` and
  advancing `current.json`.

- **npm chain.** Creates `npm/trains/<TRAIN_ID>.json` and runs model, parallel CEE/CEVCD, then
  frontend jobs. `@org.metadatacenter/cedar-design-tokens` publishes before its consumers per the
  CLI registry (`tests/test_design_tokens_registration.py`). None of the version or dependency
  edits is written back to source repositories; all occur in disposable checkouts and are hashed
  into the plan:
  1. **npm 1/3 · TypeScript model.** Builds, publishes and verifies design tokens under a
     train-owned version, then stamps the model as `<MODEL_NEXT>-dev.YYYYMMDDHHMM.g<SHA12>`, runs
     lint, typecheck, coverage, JSON/YAML parity and the packed-consumer test, publishes to Nexus,
     verifies registry integrity and `gitHead`, and writes `npm/model/completed/<TRAIN_ID>.json`.
  2. **npm 2/3 · CEE and CEVCD.** On Linux ARM64, CEE pins the train model in both root and visual
     lockfiles, wires train tokens, stamps `<CEE_NEXT>-dev.YYYYMMDDHHMM.g<SHA12>`, builds and
     packages once, runs unit/coordinator/domain gates and production audit (four workers default;
     `frontend_train.py publish-cee --workers 1` for serial diagnosis), and transfers the candidate
     to four ARM64 container `--prebuilt` browser/visual shards. Publication checks complete test
     inventory and candidate hashes, verifies the registry bytes, and writes
     `npm/cee/completed/<TRAIN_ID>.json`. CEVCD publishes in a separate parallel ARM64 job; both
     must pass before frontend preparation.
  3. **npm 3/3 · frontends.** Runs on Linux ARM64, installing captured Playwright Chromium
     (`CHROME_BIN` for Karma, `chrome` on `PATH` for Testem) with an AppArmor profile granting user
     namespaces only to that executable and proving a sandboxed launch first. Verifies published
     CEVCD and builds CED (non-browser gates and single build transferred to four browser shards
     plus an ARM64 visual-baseline job; Chromium, WebKit and real CEF/picker enabled; requires full
     test inventory and matching candidate/source/dependency receipts; CED's `prepare` alone is not
     publication evidence). Pins train tokens, model, CED (into Template Designer), CEVCD (into
     Template Designer and Workspace), and exact CEE alias + integrity in all eight embedding
     manifests and lockfiles (five frontends and three demos). Workspace runs on a separate runner
     and the six independent consumer repositories run in isolated parallel matrix jobs alongside
     CED; only Template Designer waits for CED (running non-browser checks once, then four isolated
     Playwright shards including real CED/Java conformance). Remaining serial/local preparation
     uses two concurrent repository jobs and four workers (`frontend_train.py prepare-frontends
     --jobs 1 --workers 1` for serial diagnosis). Components/frontends declaring
     `verificationBuildsPackage` or a verified production build command (CEVCD, CED, OpenView,
     Monitoring, Bridging, Template Designer—transferring `app/components` and `app/host`) clear
     stale output before checks and package those verified bytes without a second build. Bridging,
     Monitoring and OpenView rebuild from wired sources (OpenView receives the verified CEE tarball
     via Docker runtime input).

  Before frontend publication, the final job runs `prod configure-frontends` twice and
  `prod reset-frontends` on temporary Git-backed copies of the assembled OpenView, Monitoring and
  Bridging payloads, requiring exactly one compiled hostname module change, idempotency on repeat,
  and byte- and permission-exact reset (recorded in `frontend-configuration`). Train-prepared
  frontends use the `p4` packaging suffix (unwired committed-source frontends retain `p3`), overlay
  only recorded prepared paths onto `git archive HEAD`, and vendor a normalized
  `npm-shrinkwrap.json` hashed at completion. Existing npm versions are accepted only when `gitHead`
  and integrity match. Downloading and hashing every model, CEE and frontend tarball writes
  `npm/completed/<TRAIN_ID>.json` and advances `npm/current.json`.

### Docker Train and Fresh-Stack Acceptance

Once Maven completes, `docker/backend-trains/<TRAIN_ID>.json` starts the 20 backend/base/infra
images while npm runs. Once npm completes, the 27-image plan binds that backend-plan hash to the
verified npm graph and starts the seven frontend images (`cedar-java` and `cedar-microservice` to
`docker-cedar-internal`; 7 infra, 11 microservices and 7 frontends to `docker-cedar`). Independent
images build in parallel while the two Java bases stay ordered. The verified npm plan overrides
compatibility defaults in `cedar-images-base.sh` (which name retained releases so Docker CI stays
reproducible; release readiness refuses expiring defaults). Every image carries OCI provenance
labels (train, `cedar-docker-build` commit, source-manifest digest, plus backend-plan or
npm/frontend-manifest digest; schema-3 carries both, while verification retains schema-2
compatibility). Frontend image details (embedded `/usr/local/share/cedar-build-manifest.json`,
tarball hash checks, shrinkwrap installs, OpenView CEE extraction, startup config and `.mjs` MIME)
are in [Docker Frontend Images](DOCKER-RUNBOOK.md#frontend-images).

The final job removes local images and pulls all 27 from Nexus with four verification workers
(`docker_train.py verify --workers 1` for serial diagnosis), verifying labels, embedded manifests,
digests and platforms, and keeping the 25 runtime images (`--keep-runtime-images`) loaded for
fresh-stack acceptance (`--pull missing`). It stages `docker/completed/<TRAIN_ID>.json` and
`docker/current.json` locally without publishing either until acceptance and smoke both pass:

1. **Page and component acceptance.** On the same ephemeral Ubuntu runner, checks out captured CLI,
   deployment, Docker-build and test-harness sources and starts the verified images from empty
   volumes with no compatibility mounts. Proves OpenView/Monitoring/Bridging domain configuration
   and byte-exact reset, verifies `.mjs` JavaScript MIME and 404 responses on all six modern
   frontend images, and passes all 17 modern frontend scenarios (34 cold/warm checks)—authenticated
   Workspace, Designer, Monitoring and Bridging, public OpenView, content, and standalone
   CEE/CED/CEVCD—with production DNS blocked and timings reporting-only.
2. **Whole-stack smoke.** `docker_acceptance.py smoke-sources` checks out captured train commits,
   installs CEVCD dependencies and builds the REST MCP jar from `main`, then runs
   `cedarcli test e2e --train <TRAIN_ID> --train-state <workspace>/build-trains`. The run refuses
   or fails if any container runs an image digest other than the verified train's. All four tiers
   are blocking and judged by `smoke_gate`; successful records carry
   `wholeStackSmoke.status: passed` and `blocking: true` (historical `blocking: false` or
   `advisory-failed` records do not prove smoke passed).

The completion record stores `freshStackAcceptance` and `wholeStackSmoke` workflow URLs and report
hashes. The `docker-fresh-stack-acceptance` artifact retains screenshots, smoke reports and
performance reports for 30 days; sanitized diagnostics remain for 14 days. The runner always stops
its stack on exit.

- The internal `docker start all --verified-state <workspace>/build-trains --train <TRAIN_ID>` flag
  lets this GitHub-hosted gate read staged verification records before publication (digest checks
  still apply; rejected on workstations and self-hosted runners).
- `whole-stack-smoke.yml` repeats the same empty-volume smoke nightly and on dispatch against the
  current or a named completed Docker train, retaining reports for 30 days and writing nothing to
  `build-trains` (requires a train whose captured CLI supports `--train`).
- The frozen daily calibration workflow keeps its original train and compatibility adjustments; the
  four optional administration images remain outside the 27-image train pointer.

### Train Retention and Cleanup

Nexus cleanup runs daily at 01:00 Pacific time (09:00 UTC in winter, 08:00 UTC in summer):

- **`npm-cedar`** removes prereleases after 7 days and releases after 30 days. Train completion
  copies the train's design tokens, CEVCD, CED and model tarballs unchanged to
  `npm-cedar-releases` (no cleanup policy, no redeploy) and records them under `retainedPackages`;
  platform releases refuse a train without that evidence. The whole-stack smoke installs the
  picker's locked packages, which can be older than the train. Where Nexus has deleted one,
  `docker_acceptance.py` installs the train's retained build of it instead.
- **`docker-cedar` and `docker-cedar-internal`** remove `-dev.` tags 7 days after upload. Because
  `cedarcli docker start` verifies every selected image's `RepoDigests` against the completion
  record and starts Compose with pulling disabled, a machine can pull a train's images only within
  7 days of the train.
- The fixed hosted performance baseline is explicitly exempted from cleanup; its retained inputs
  and retirement procedure are in
  [Hosted Full-Stack Measurements](FRONTEND-RUNBOOK.md#hosted-full-stack-measurements).

<a id="what-a-train-costs"></a>

<a id="historical-train-timings"></a>

## Train Timing and State Writes

Use `cedarcli publish train-status --watch` and the linked workflow to measure the selected train.
Maven overlaps the npm chain; backend Docker builds start after Maven, while frontend images wait
for npm. Timings from older serial workflows or different image inventories are not estimates for
the current train.

Concurrent state-branch writers rebase independent evidence commits with bounded retries; conflicts
stop the job and are never force-pushed. A `--dry-run` rehearsal repeats the preflight work that
dispatch will perform.

## Resume a Failed Train

Start with the status command. It names the failed job and step when GitHub exposes one, links the
workflow, reports recorded publication completions and prints the recovery decision:

```bash
cedarcli publish train-status <TRAIN_ID>
```

The image count tracks logical images. Each image completes when both its amd64 and arm64 jobs pass.

- **Dispatch pending.** If neither the workflow nor the source record is visible, run
  `cedarcli publish train-status <TRAIN_ID> --watch`. It allows up to 90 seconds for GitHub to
  list the workflow. If it times out, recheck the same ID and the Actions run before dispatching again.
- **Confirmed failure before source capture.** When the workflow has failed or been cancelled
  and no source record exists, publication could not have started. Create a new train ID.
- **Source record with incomplete publication:** resumable when source and train configuration stay
  unchanged. If the fix changes either, commit it and create a new train instead—a train ID always
  means one fixed commit set.
- **Docker completion record:** the train is complete; neither resume nor abandon it. Status also
  reports release eligibility and names repositories whose `develop` has moved.
- **Finishing window:** for a few seconds after the workflow concludes, the completion record is
  still being written; check status again rather than dispatching a resume.

Retries are selected by their last update so a cancelled duplicate does not hide a later successful
retry, and a recorded Docker completion makes status successful regardless of a duplicate run's
conclusion. Train state has no abandon operation; an incomplete ID remains historical evidence and
never blocks a later train.

Inspect and then run the resume:

```bash
cedarcli publish train --resume <TRAIN_ID> --dry-run
cedarcli publish train --resume <TRAIN_ID>
```

Resume requires `trains/<TRAIN_ID>.json` on `build-trains` and repeats local preflight. When GitHub
still holds the failed workflow, the CLI runs `gh run rerun --failed`, preserving successful jobs
and outputs. Otherwise it dispatches a resume workflow against the manifest commits and re-runs
hosted preflight. Already-published artifacts are accepted only when immutable evidence matches:
identical bytes for Maven, matching `gitHead`/integrity/bytes for npm, and matching train and
manifest provenance labels for Docker. Any mismatch is a hard failure. A complete train is never
dispatched again.

## Publication-Target Canary

`publication-preflight-canary.yml` runs the read-only Nexus, Maven, npm and Docker probe every day
and on manual dispatch. Failure opens or updates the issue **Build-train publication preflight is
failing**; recovery closes it. Pull-back verification remains part of every real train (npm
integrity and SHA-256, Maven content bytes, Docker digests and provenance labels). A green canary
proves reachability and authentication, not artifact identity.

## What the State Branch Contains

The `build-trains` branch is machine-owned operational state, separate from normal development:

- `trains/<TRAIN_ID>.json` — source commits, snapshot version, compatibility npm defaults and
  target Maven repository;
- `completed/<TRAIN_ID>.json` — verified Maven Nexus inventory;
- `current.json` — newest completed Maven train;
- `npm/trains/<TRAIN_ID>.json` — planned TypeScript model → CEE/CEVCD → frontend graph;
- `npm/model/completed/<TRAIN_ID>.json` and `npm/cee/completed/<TRAIN_ID>.json` — verified model
  and CEE publications;
- `npm/completed/<TRAIN_ID>.json` — registry integrities, tarball SHA-256 hashes and
  `retainedPackages`;
- `npm/current.json` — newest completed npm graph;
- `docker/backend-trains/<TRAIN_ID>.json` — 20 backend images and provenance;
- `docker/trains/<TRAIN_ID>.json` — complete 27-image publication plan;
- `docker/completed/<TRAIN_ID>.json` — verified image digests, `freshStackAcceptance` and
  `wholeStackSmoke`; and
- `docker/current.json` — newest completed Docker train.

Source manifests are never rewritten, and current pointers advance only after completion. Inspect a
train with `cedarcli publish train-status <TRAIN_ID>`.

## Use a Train for Docker

Follow [Docker Prerequisites](DOCKER-RUNBOOK.md#prerequisites), then
[Start the Docker Deployment](DOCKER-RUNBOOK.md#start-the-docker-deployment):

```bash
cedarcli docker start all --train <TRAIN_ID> --pull missing
```

Starting without `--train` resolves `docker/current.json`; an explicit train must have Docker
completion evidence. For image builds, use the Docker runbook's
[published-Maven path](DOCKER-RUNBOOK.md#completed-build-train-normal-published-artifact-build) or
[explicit local-source path](DOCKER-RUNBOOK.md#checked-out-java-source-explicit-local-build). An
interactive frontend image build uses checkout compatibility pins; pull published images to
reproduce a train's exact frontend graph. Local tags are not proof of published artifact identity.

## Failure Diagnosis

Follow a dispatched workflow and inspect failed logs:

```bash
gh run watch <RUN_ID> --repo metadatacenter/cedar-development --compact --exit-status
gh run view <RUN_ID> --repo metadatacenter/cedar-development --log-failed
```

- **Credentials or state-branch permissions.** A credentials preflight failure means
  `BMIR_NEXUS_USERNAME`/`BMIR_NEXUS_PASSWORD` are not shared with `cedar-development` or lack
  access to `cedar-maven-dev`. A push failure on `build-trains` means Actions lacks repository
  contents-write permission.
- **Dependency keys vs `npm:` aliases.** Use a plain exact version when a dependency key equals its
  published package name (npm canonicalizes a same-name `npm:` alias to a plain version). Renamed
  dependencies (such as the unscoped model key consuming the scoped train package) require an
  alias. Test wiring against real npm as well as mocked lockfiles before dispatch.
- **Component `allowScripts` and audit baselines.** Every train-built component (including tokens,
  CEVCD and CED) requires explicit `allowScripts` decisions and a lock baseline (for example,
  tokens require `@parcel/watcher@2.6.0`). Local installs without strict enforcement can pass while
  hosted `npm ci` refuses them; preflight catches missing entries before spending a train ID.
- **Maven upload HTTP 502.** Uploaders retry transient transport failures with bounded backoff. If
  retries are exhausted after partial uploads, check publication-target health and resume the same
  train ID while source is unchanged—do not replace partially published versions. A source fix
  requires a new smoke-covered train.
- **REST MCP build in Docker verification.** Run the checked-out REST MCP's `./mvnw` for the jar.
  The harness system Maven can be too old for the MCP's build plugins even when the repository's
  own CI passes. Check the wrapper distribution and executable mode when diagnosing startup errors.
  The train's Maven settings query Maven Central before
  Nexus to spare Nexus's daily budget. Its local repository is cached by the MCP `main` head; a
  stalled download times out after two minutes, and failed Central transfers retry twice (after one
  and two minutes). Compilation failures and Nexus 429/500 fail immediately. If Central still fails
  after retries, resume the train—nothing that step builds is published.

### CEE Source CI Cannot Install Its Pinned Model Package

A CEE source check can fail before a train with an npm 404 for an exact
`@org.metadatacenter/cedar-model-typescript-library` development tarball after Nexus cleanup
removes an older train's package. Do not republish bytes under the missing immutable version and do
not replace the dependency with an npm tag.

Read a retained model version from a completed train on `build-trains`:

```bash
gh api \
  -H 'Accept: application/vnd.github.raw+json' \
  'repos/metadatacenter/cedar-development/contents/npm/model/completed/<COMPLETED_TRAIN>.json?ref=build-trains' \
  --jq '.package.version'
```

Pin that version in both dependency surfaces and regenerate both locks with Node 26.15.1:

```bash
cd $CEDAR_HOME/cedar-embeddable-editor
npm install --package-lock-only --ignore-scripts --no-audit --no-fund --save-exact \
  cedar-model-typescript-library@npm:@org.metadatacenter/cedar-model-typescript-library@<RECORDED_MODEL_VERSION>
npm --prefix visual install --package-lock-only --ignore-scripts --no-audit --no-fund --save-exact \
  cedar-model-typescript-library@npm:@org.metadatacenter/cedar-model-typescript-library@<RECORDED_MODEL_VERSION>

NPM_CONFIG_STRICT_ALLOW_SCRIPTS=true npm ci --no-audit --no-fund
NPM_CONFIG_STRICT_ALLOW_SCRIPTS=true npm --prefix visual ci --no-audit --no-fund
```

Review the dependency graphs, refresh CEE's baselines and commit:

```bash
cedarcli publish baselines --refresh --repository cedar-embeddable-editor
git -C $CEDAR_HOME/cedar-development commit -m "Refresh the CEE npm audit baselines" ops/build/frontend-train.json
```

Verify `cedarcli publish train --dry-run` passes lock baselines and push CEE through green CI, then
create a new train ID (do not resume an older train for a source change).

### Nexus Failure Budget and Optional Write Probe

CEDAR's Nexus instance is Community Edition and enforces a rolling 24-hour request budget. When the
budget is exhausted, status endpoints stay healthy and writable while every repository path returns
HTTP 500 (or HTTP 429 without a short `Retry-After`). Because retrying spends more budget and
extends the outage, trains and releases enforce strict stop rules:

- Transient reads and uploads stop after **three** attempts.
- **HTTP 500** stops immediately without retrying.
- **HTTP 429** without a short `Retry-After` (or with a requested delay over 60 seconds) stops
  immediately.
- A possibly accepted `PUT` is reconciled against Nexus's checksum before another `PUT`.

When this signature appears, stop retrying, inspect the Nexus Usage Center, wait for the rolling
24-hour window to recover, and then resume the existing train ID (or `cedarcli release resume`)—do
not allocate a new train to retry the same bytes.

To test publication targets before resuming:

```bash
cedarcli publish probe          # read-only publication endpoint checks
cedarcli publish probe --upload # also writes, reads and deletes a 64 KiB probe
```

`--upload` writes **only** to the dedicated raw repository `cedar-cli-probes` (which must be
provisioned with read, write and delete permissions; the CLI never creates it and never uses a
release repository as scratch space). Cleanup is attempted even after a lost `PUT` response, and
any cleanup failure prints the exact path. Status checks, GET reads and a 64 KiB probe never
guarantee that large uploads or later requests will succeed.

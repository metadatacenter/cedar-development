# CEDAR Release Runbook

Cut a CEDAR release from a completed [build train](BUILD-RUNBOOK.md). For deployment use
[PROD-DEPLOY-RUNBOOK.md](PROD-DEPLOY-RUNBOOK.md); for local operation use
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md). Follow recorded release progress with
`cedarcli release status --watch`; see [Watching and Finishing](#watching-and-finishing).

For an ordinary development frontend build, use `cedarcli build frontends` under the
[SNAPSHOT completion contract](FRONTEND-RUNBOOK.md#the-reactor). The preparation and publication
requirements below apply to releases.

> Replace `<VER>` and `<NEXT>` with the release version and the next development version, for
> example `3.0.11` and `3.0.12-SNAPSHOT`.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Prepare a new release host | [Before the First Release on a New Host](#before-the-first-release-on-a-new-host) |
| Check readiness and plan | [The Route](#the-route), [What Plan Checks](#what-plan-checks) |
| Execute and verify the release | [Running the Release](#running-the-release), [Watching and Finishing](#watching-and-finishing) |
| Resume or abandon after a failure | [If a Phase Fails](#if-a-phase-fails) |
| Write the announcement | [Release Notes](#release-notes) |
| Understand independent package versions | [What Publishes Independently](#what-publishes-independently), [Branch Layout for Publication](#branch-layout-for-publication) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## The Route

A release stamps the completed train's exact commits and verifies that published artifacts match
the train. Create the train using [BUILD-RUNBOOK.md](BUILD-RUNBOOK.md).

### Release fixes

A request to run a train or release includes standing authorization to **commit and push
the changes needed to pass its gates**, from preparation through workstation follow-through.
This includes fixes to flaky tests and incorrect fixtures, CI and tooling repairs, and
coordinated dependency and baseline updates. Do not pause for a separate commit or push
confirmation. A narrower instruction from the requester takes precedence.

1. Reproduce or diagnose the failure on the assigned host. Check the branch, current upstream
   commit and local work. Keep unrelated edits and commits out of the push.
2. Make the smallest correction, verify it and review the diff. Keep the original checks,
   acceptance criteria and product design intact. Commit named paths and push to the appropriate
   development branch. Use the release controller for publication, release branches and tags.
3. Verify the remote commit and rerun affected checks, including smoke on the exact source
   commits. Report the fix, commit and evidence as progress. Respect the [source freeze](#source-freeze).
   A changed source needs a new smoke-gated train before release.

This authorization leaves branch protections in force and excludes unrelated changes, force
pushes, gate waivers and deployment to staging or production. A request to inspect, plan or
dry-run alone does not authorize a push.

<a id="ask-what-the-workspace-can-answer-first"></a>

### Check Workspace Readiness

Run workspace readiness before creating a train so fixes do not invalidate its captured source:

```bash
cedarcli release readiness --version <VER> --next-version <NEXT>
```

It checks consumer inventories, Maven modules/artifacts, npm publication surfaces and version
arithmetic, and packs each surface from a clean commit archive (`prepack` depending on checkout
`node_modules` fails here). Versions are optional; `--skip-packaging` omits packing (~10 seconds).
Registry inventories, digests and public CEE/CED/CEVCD equivalence require the completed train and
remain in `plan`.

For one combined read-only report:

```bash
cedarcli release readiness --full --version <VER> --next-version <NEXT> \
  --model-version <PUBLIC_MODEL> --cee-version <PUBLIC_CEE> \
  --ced-version <PUBLIC_CED> --cevcd-version <PUBLIC_CEVCD> --from-train <TRAIN_ID>
```

This reports public tarball integrity and identity, the model CEE/CED/CEVCD declare, consumer
manifest/lock pins, exact-source CI, matching whole-stack smoke, clean/pushed sources, release
prerequisites, and the train's artifact/equivalence and source-eligibility checks, with a next
action for each gap. Omitting `--from-train`, versions or packing leaves those checks explicitly
`not checked` and exits nonzero. Executable model equivalence still requires the completed train,
and `readiness` never dispatches, publishes, accepts exceptions or replaces `release plan|start`.

### Check Before an Unattended Run

Before scheduling an overnight train and release, run on the target machine as close to scheduled
start as practical:

```bash
cedarcli check unattended --npm
```

This refuses a red head, uncommitted or unpushed changes, a checkout off `develop`, stale/red
cross-repository contracts, a train configuration the train would refuse, such as a stale npm lock
baseline, missing GitHub or Nexus credentials, and (with `--npm`) a missing npmjs sign-in. The train
configuration is read from the checkouts, so run `cedarcli git pull` first. Running CI and an
outdated smoke record are reported without failing (the scheduled run
waits for CI and runs smoke); a checkout behind its remote and untracked files pass because the run
pulls before starting.

### The Plan

Run a read-only plan with six explicit inputs. The CLI owns its immutable manifest under
`~/.cedar/train-releases/`; do not pass a manifest path or infer versions from the train ID:

```bash
cedarcli release plan \
  --version <VER> \
  --next-version <NEXT> \
  --from-train <TRAIN_ID> \
  --cee-version <PUBLIC_CEE_VERSION> \
  --ced-version <PUBLIC_CED_VERSION> \
  --cevcd-version <PUBLIC_CEVCD_VERSION>
```

`plan` changes nothing and must finish with `No changes made.` It validates the completed train,
exact source commits, artifact inventories (including the 27-image Docker plan and registry
digests), explicit versions, and byte-equivalence proofs between the train's development CEE, CED
and CEVCD and the public npmjs packages. Before running the gate, the plan also verifies its own
public-package records: each must carry the tarball, integrity and SHA-256 of its own download and
a proof of its own bundles, with no two proofs identical (printed beside each payload hash).

<a id="nothing-may-land-between-the-train-and-the-release"></a>

### Source Freeze

A release stamps the train's exact commits and refuses any captured repository whose `develop` has
moved; finish CI, tooling and documentation changes before creating the train, or capture a new
smoke-gated train. Use `cedarcli publish train-status` to check eligibility and list moved
repositories. Public and development version bases for CEE, CED and CEVCD need not match:
eligibility depends on the
[package equivalence proof](NPMJS-RELEASE-RUNBOOK.md#use-the-public-packages-in-a-train-backed-cedar-release).

**TypeScript model library exception.** `cedar-model-typescript-library` is the one repository the
release writes to without freezing `develop`. The release never touches its `main`, tags or
packages, and pushes only `develop` and `release/post-<NEXT>`—advancing the two CEDAR Maven
versions in `tools/conformance/pom.xml` to `<NEXT>` on top of `develop` as it stands at
integration. It refuses only if `tools/conformance/pom.xml` changed since the train captured it (or
`develop` no longer contains the train commit), and skips `develop` CI verification on that
repository because `develop` may contain post-train commits.

## What Plan Checks

`plan` and `start` run the same complete gate and print elapsed time for every check. Remote
release-ref availability and dry-run push-permission probes run four repositories concurrently with
a 60-second deadline per probe, preserving repository order and failing closed on timeout (actual
release pushes remain ordered). Neither a release nor a train requires
`cedarcli check versions --strict`, which is for checkout-based deploys.

The plan settles four groups of checks:

- **Machine and toolchain.** Java 21 and Node 26.15.1 are active, `git`, `mvn` and `npm` are on
  `PATH`, Git author name/email and the CEDAR profile are set, and free disk covers the
  manifest-derived estimate for clean checkouts, release/next builds, caches and logs plus
  headroom. When the shell offers another Java or Node, the CLI resolves `/usr/libexec/java_home -v
  21` and Homebrew `node` (or provisions SHA-256-verified Node 26.15.1 under
  `$CEDAR_HOME/.cedar/toolchains`), puts them first on `PATH`, and prints a `Toolchain:` line
  (failing with the required export if unavailable). No leftover `~/.embedmongo` `mongod` may be
  running (`cedarcli test status` inventories them and `cedarcli test cleanup` stops only embedded
  test processes, never native MongoDB). `~/.npmrc` key names are inspected once without printing
  tokens or values: obsolete auth keys such as `always-auth` block, while harmless author metadata
  emits one advisory.
- **Source, CI, smoke and contracts.** Every participating repository (including independent
  repositories whose public wiring is integrated) is clean, pushed, and contains every declared
  wrapper, manifest, lock, build, preserve, version and Docker stamp input:
  - *Exact-SHA CI:* every captured commit defining a workflow must have a green GitHub run or a
    passing [local CI](BACKEND-RUNBOOK.md#local-ci) run (no-workflow commits are advisory). The
    shared probe retries only brief GitHub indexing absence and transient 502/503/504 errors;
    queued/running runs fail immediately with their URL. To accept one genuinely broken run without
    holding up the release, pass `--accept-red-develop <repository>=<run-id>` (recorded in the
    ledger for `resume`; no blanket skip exists).
  - *Whole-stack smoke:* `cedarcli test e2e` must have a passing record in
    `cedar-development/ops/e2e/reports/smoke-gate/` covering all tiers and the committed REST
    inventory for the exact train commits with clean trees. Nothing waives a missing or failed
    smoke; rerun it if flaky.
  - *Components, `allowScripts`, Docker versions and infrastructure:* `cedarcli check components`
    rejects unexplained provenance, lock/served mismatches and missing custom elements (lagging a
    published component is advisory; local overrides are excluded). Every `hasInstallScript`
    dependency in captured lockfiles must have an exact true/false `allowScripts` decision, and
    preparation/builds enforce `NPM_CONFIG_STRICT_ALLOW_SCRIPTS=true`. Docker defaults must have
    `IMAGE_VERSION == CEDAR_MAVEN_VERSION == <train source version>` (both advance together on
    release and next-dev trees). The [infrastructure check](BACKEND-RUNBOOK.md#infrastructure-version-checks)
    (`cedarcli check infrastructure`, reading local Git objects only) must match the captured
    `cedar-cli` toolchain manifest across MongoDB, MySQL, Redis, OpenSearch, Neo4j and Keycloak.
- **Target writes and Nexus authentication.** Nexus reads fall back to anonymous, so env vars alone
  prove nothing. The CLI resolves `BMIR_NEXUS_USERNAME`/`BMIR_NEXUS_PASSWORD` (falling back to
  `bmir-nexus-releases` in `~/.m2/settings.xml`, supporting namespaced and unnamespaced XML; there
  is no `release auth` command), authenticates against a non-anonymous endpoint, and reads retained
  `cedar-parent` release metadata (404 reports a missing read; HTTP 500 with healthy writable
  status signals daily request-budget exhaustion—see
  [Nexus Failure Budget](BUILD-RUNBOOK.md#nexus-failure-budget-and-optional-write-probe)). npm must
  be authenticated for both `npm-cedar` and `npm-cedar-releases`, `<VER>` must be absent from Maven
  and both npm registries, and dry-run pushes must succeed for `main`, `develop`,
  `release/pre-<VER>`, `release-<VER>` and `release/post-<NEXT>` (for the model library, only
  `develop` and `release/post-<NEXT>`). GitHub evaluates no rule against a dry run, so a separate
  check reads [GitHub's rules for `main`](#githubs-rules-for-main).
- **Stampability and `main` divergence.** Every Maven-regenerated version file is declared, every
  `license.txt` has a recognizable copyright line, the model library's `tools/conformance/pom.xml`
  matches the train capture at the source version, and remote `main` holds nothing `develop` lacks
  (branch-specific version stamps excluded). Run `cedarcli check main` before the train; port
  hotfixes to `develop` or, for intentional removals, pass `--accept-main-only <repository>`
  (retained in the ledger for resume).

### GitHub's Rules for `main`

`plan`, `start`, `resume` and a train dispatched for a release read the rules GitHub applies to
`main` in each repository whose `main` the release has still to push. A release pushes an unsigned
merge commit directly, so it cannot satisfy a rule that restricts updates or requires a pull request,
a status check, a deployment, a signature or linear history. The gate refuses such a repository
unless the identity that pushes bypasses the rule. A bypass limited to pull requests does not
count.

A release pushes with the operator's credentials, so the check asks GitHub whether the account signed
in to `gh` bypasses each ruleset. That answer counts only when Git pushes as the same account, which
`gh auth setup-git` arranges for an HTTPS remote. Once a release pushes as a GitHub App, record its ID
as `RELEASE_APP_ID` in `cedar-cli`'s `github_rules.py`. The check then looks for that app among each
ruleset's bypass actors. GitHub returns those actors only to an account that can edit the ruleset.

The gate reports that an answer "could not be determined" when GitHub hides it, when the request fails
or meets a rate limit, when Git may push as another account, and when a rule's effect depends on the
commit's content. It refuses the release in each case. `gh api rate_limit` shows the remaining
requests, and a signed-out `gh` has 60 an hour, which one run can use up.

The gate reads classic branch protection as well as rulesets. GitHub tells any account whether `main` has
it, and returns the settings only to an account with administrative access to the repository. Without that
access the answer "could not be determined", and the release stops. The settings do not bind an
administrator unless the protection includes administrators. The restriction on who can push and the pull
request requirement can also exempt named users, teams and apps. GitHub's answer does not say whether the
protection requires a deployment, so check that setting on the repository's branch settings page.

`cedarcli check main` also reports the repositories without the rulesets that should protect `main`.
One restricts creation, updates and deletion to the release app. Repositories released through
`cedarcli release npm` need one that requires a pull request with no approvals instead. The other
blocks force pushes and has no bypass actors. This report does not affect the command's exit code.

## Running the Release

```bash
cedarcli release start \
  --version <VER> \
  --next-version <NEXT> \
  --from-train <TRAIN_ID> \
  --cee-version <PUBLIC_CEE_VERSION> \
  --ced-version <PUBLIC_CED_VERSION> \
  --cevcd-version <PUBLIC_CEVCD_VERSION>
```

Run in a `cedar` shell inside `tmux` (or under `nohup` with `bash "$CEDAR_HOME/cedar-cli/cli.sh"`
redirected to a log file, which is line-buffered).

**Retries, circuit breaker and concurrency.**
- Bounded automatic retries cover direct connection failures, HTTP 502/503/504 from resumable
  Git/Maven/npm calls, and Git server 5xx. Changed trees, protected-ref refusals, byte mismatches,
  auth errors and Nexus HTTP 500 never retry (see
  [Repeated Nexus Transport Failures](#repeated-nexus-transport-failures)).
- Before snapshot publication, release publication and final acceptance, a Nexus circuit breaker
  makes two cheap probes (writable status and one repository read) before mutating ledgers or
  starting bulk checks (direct connection errors retry; HTTP refusals fail fast).
- New manifests record `buildConcurrency` (default 2 build jobs, 4 frontend workers per job, 2
  Maven threads; override with `--jobs N --workers N --maven-threads N`, retained on resume) and
  `remoteConcurrency` (4 remote integration jobs). Independent repos and release/next-dev variants
  overlap while keeping per-repo order (frontend installs/checks/demos precede Maven builds; Maven
  phases stay ordered; release tests remain on; next-dev snapshot deploy reuses the validated
  next-dev Maven repo). Read-only ref/artifact/checksum checks use up to 4 workers (max 7
  simultaneous Nexus reads), as does branch retirement. Only the coordinator writes evidence; on
  failure it stops scheduling, drains active tasks and preserves completed work for resume. Older
  manifests retain serial behavior.

The release runs ten verified phases:

1. **Clone and wire.** Clone every train commit into isolated workspaces. Pin public CEE in all
   eight frontend consumer manifests and lockfiles, public CED in Template Designer, and public
   CEVCD in Template Designer and Workspace. Pin design tokens and application model-library
   dependencies from the train's retained copies in `npm-cedar-releases`. Check registry tarballs
   and integrities before and after lock generation, refusing locks resolving any other Nexus
   repository.
2. **Stamp.** Stamp `<VER>` and `<NEXT>` from the same source commits and update copyright years in
   `license.txt`, keeping public CEE/CED/CEVCD pins in both variants. On the release tree, rewrite
   `cedar-docker-build/bin/cedar-images-base.sh` to `<VER>` frontends, public CEE and
   `CEDAR_NPM_REGISTRY=npm-cedar-releases`; next development preserves the train's retained
   compatibility defaults (so Docker CI passes on `develop` before release packages publish). On
   next development, advance `cedar-model-typescript-library`'s `tools/conformance/pom.xml` to
   `<NEXT>`.
3. **Build and verify.** Run frontend installs (full train/reactor setup including test packages
   and browsers), demo lint/test suites (Angular, Ember, React against public CEE pins) and
   production frontend builds, followed by release Maven test builds and next-dev Maven builds.
   Byte-inventory generated `dist` trees. Each test-bearing Maven task checks for `.embedmongo`
   leaks before and after running (stopping with PID, listener and `cedarcli test cleanup` if found).
4. **Distributions and local refs.** Replace tracked frontend distributions with byte-inventoried
   production output (retaining package metadata, removing obsolete generated files) and create and
   verify local `release/pre-<VER>`, `release/post-<NEXT>` and `release-<VER>` refs without
   touching working trees. Prove OpenView's distributed CEE bundle matches `--cee-version` with
   only the declared production endpoint normalization.
5. **Deploy next-dev Maven snapshots.** Deploy `<NEXT>` snapshots in dependency order from prepared
   `develop` trees and verify Nexus inventory. Snapshots deploy *before* remote integration so CI
   triggered by advancing `develop` resolves `<NEXT>` immediately. Development frontend npm
   packages remain owned by build trains (`-SNAPSHOT` npm versions are never published here).
6. **Remote integration.** Fetch remotes, refuse if a frozen `develop` moved since the train,
   create integration commits (replacing `main`'s tree; prior main-only content remains reachable
   via first parent), and push release branches, tags, `main` and `develop`. For the TypeScript
   model library, push only `develop` (merging `tools/conformance/pom.xml` onto current `develop`,
   rebuilt if `develop` moves during push) and `release/post-<NEXT>`.
7. **Publish Maven release.** Upload locally validated release bytes to Nexus (accepting an
   existing immutable path only on identical bytes) and verify the required inventory.
8. **Publish stable npm packages.** Pack the eight stable npm surfaces—Template Editor, Workspace,
   Template Designer, OpenView, Content Distribution, Monitoring, Bridging and the Angular CEE
   demo—from exact integrated commits with `gitHead` and declared runtime assets (OpenView's
   `node_modules` CEE/Web Components; demo's byte-inventoried `dist`). Publish identical bytes to
   both `npm-cedar` (30-day retention) and `npm-cedar-releases` (permanent), then download and
   verify integrity, content hash, provenance and runtime-asset hashes from both.
9. **Verify `development` state.** Verify published `<NEXT>` snapshot bytes, next-development
   train/audit configuration, and exact-commit CI on every integrated `develop` commit (excluding
   the model library). Dispatch `cedar-libraries` and `cedar-project` verification only after all
   sibling refs integrate (earlier push runs do not count). Poll pending CI up to 30 minutes.
   Auto-rerun failed jobs (max twice per run, logged in the ledger) *only* when every failed job
   log shows an external fault (GitHub 5xx, download-host failure, Maven checksum error, lost
   runner connection—never Nexus 429/500). If GitHub still cannot answer (reruns spent/refused,
   second start failure, or all runs of a workflow cancelled) and
   [local CI](BACKEND-RUNBOOK.md#local-ci) covers the repo, run local CI at the integrated commit
   and accept its record (local CI never replaces a code failure). Reconcile any uncertain dispatch
   with GitHub before resuming (dispatch on the unchanged `develop` ref if absent). If a check
   fails deterministically at the integrated commit due solely to a broken check rather than the
   released code (which cannot be fixed without moving `develop`), confirm that and accept that one
   run on resume, then fix the check on `develop` afterwards:

   ```bash
   cedarcli release resume --accept-red-development <repository>=<run-id>
   ```

   *(Older ledgers created before the `development` phase retain their original phase contract.)*
10. **Accept.** Prove from outside the ledger that every release tag, remote ref, published
    artifact, consumer pin (all eight CEE consumers, CED in Template Designer, CEVCD in Template
    Designer and Workspace), OpenView CEE distribution/npm bytes, and complete `<NEXT>`
    build-train configuration validator hold.

Nothing reaches a remote until Phase 4 completes, so preparation failures leave remotes untouched.

<a id="what-a-release-costs"></a>

<a id="historical-release-timings"></a>

## Watching and Finishing

```bash
cedarcli release status --watch
```

`start` and `resume` print compact phase/task progress (add `--verbose` for raw logs; full logs
stay in the attempt directory). The controller and watcher emit one-minute heartbeats with elapsed
time, active parallel tasks, Maven file checkpoints (e.g. `Maven files 47/126`), pending CI links,
scheduled retries and terminal failures. Ctrl-C stops only the watcher. One-shot `release status`
inspects the kernel release lock to distinguish a running controller from a stopped one and prints
the exact next safe command.

`start` and `resume` summarize stage timings on completion; read or compare them later with
`cedarcli release timings [--compare <VER>]` (separating execution from CI polling and backoff
sleeps; comparisons require matching workload/concurrency signatures and complete records).

A completed release reports `Release <VER> — COMPLETE` with acceptance at `1/1`. Acceptance
automatically:

- retires superseded `release/pre-*` and `release/post-*` branch pairs (retaining the current pair
  and all tags; a refused delete is recorded under `branchRetirement` without failing acceptance);
- marks the release concluded and frees the active slot (if interrupted between ledger write and
  slot close, `cedarcli release resume` repairs that final bookkeeping step).

After deployment, still run the environment smoke check to prove what the web server serves.

**Post-release workstation follow-through.** Run one command to pull checkouts, return consumers to
development packages (`publish components --apply --push --settle`), refresh/commit/push lock
baselines, dispatch stale design-token contracts, build Java, install the Keycloak event listener,
restart Keycloak (waiting for the CEDAR realm), restart microservices, and run the frontend reactor
and whole-stack smoke:

```bash
cedarcli release follow-through --jobs 3 --workers 12
```

Use `--dry-run` to preview steps or `--from <step>` to resume after fixing a failed step. It
refuses to commit baselines if `ops/build/frontend-train.json` has other uncommitted edits or if an
advisory count moved (requiring dependency review).

**Local state retention.** Only the current release keeps its ledger, attempt tree, caches and logs
under `~/.cedar/train-releases/`. Starting a new release automatically copies the previous ledger's
stage timings into `timings/<version>.json` and prunes the older ledger and attempt tree. Only
`COMPLETE` means released; `ABANDONED` means closed without releasing.

## Release Notes

This guidance applies to platform and public component release notes, including the TypeScript
model library. Lead with what users see and the benefit: faster searches, more reliable sharing, or
edits that are preserved. Describe the affected task and its improved behavior in plain language,
using short paragraphs and benefit-led headings such as “Faster Search and Browsing” and “More
Reliable Sharing”. A release note is a selected account of meaningful improvements, not a commit
inventory or an explanation of how the code works.

For a maintenance release, say so in the introduction and summarize its main performance,
reliability and usability improvements. Platform notes open with the release title, a brief
announcement and that summary, followed by links to the previous platform release and the relevant
component notes. The
[CEDAR 2.9.39 notes](https://github.com/metadatacenter/cedar-project/releases/tag/release-2.9.39)
are the style reference.

Translate implementation changes into observable outcomes. Write “Search results and folder
contents load faster, particularly in large repositories” rather than “Permission checks run in
batches, reducing database queries”. For a fix, explain the action that previously failed and what
now works. Omit internal query strategies, layout measurements, worker deadlines and dependency
plumbing from the platform narrative. Do not turn every low-level fix into a feature section or
claim a visible performance improvement without supporting evidence.

Keep the platform announcement focused on users. Detailed REST API migrations and technical
contracts belong in linked API or upgrade documentation; include a concise compatibility note only
when readers need it to decide or act on an upgrade. Component notes may include the specific
embedding contract, package version or upgrade action an integrator needs, after explaining its
effect. Preserve the distinction between an npm component release and a release of an authoring
application. Honor the agreed editorial scope when revising or publishing notes.

Do not include references to CEDAR's internal artifact collection, shared test corpus, corpus
counts or sizes, or production snapshot validation. Omit snapshot dates, artifact and instance
counts, corpus identifiers, and validation or agreement results measured against those collections.
Keep that evidence in the relevant development runbook.

Describe testing improvements through the browsers, workflows or validation cases covered. Explain
Java/TypeScript compatibility through concrete changes to reading, writing and save behavior.
Public npm packages also follow the
[component release-note format](NPMJS-RELEASE-RUNBOOK.md#release-notes).

## If a Phase Fails

Do not start over. A failure records the reason and retains the attempt under
`~/.cedar/train-releases/attempts/<VER>/` without rolling back or deleting evidence. Preview what
resume will preserve and rerun (ledger-only, no locks or network probes), then resume:

```bash
cedarcli release status
cedarcli release resume --dry-run
cedarcli release resume
```

`resume` automatically runs phase-aware preflight—rechecking only invariants still valid at the
recorded phase (source/toolchain in preparation, refs/permissions in integration, credentials/health/
immutable bytes in publication)—verifies completed evidence, and continues without rebuilding or
duplicating finished work (partial version preparation previews and runs a fresh frontend/version
attempt). Remote ref drift, changed local evidence, or a mismatched immutable registry object is a
hard stop. Never edit a ledger or manifest by hand.

If the immutable train itself must be replaced *and* the release has not progressed past
`local-refs-created`, close the active slot explicitly:

```bash
cedarcli release abandon \
  --version <VER> \
  --reason "superseded by corrected train <TRAIN_ID>"
```

`abandon` is unavailable once snapshot publication may have begun (even before a ledger write,
because Maven may already have mutated Nexus) or once snapshot, integration or publication evidence
exists; beyond that boundary, repair state and use `release resume`.

### Repeated Nexus Transport Failures

A release's automatic retry loop stops after three Nexus transport failures while retaining full
phase, task and artifact evidence for `release resume` (GitHub transport retries keep their
separate allowance). HTTP 500 and throttling refusals stop immediately; see
[Nexus Failure Budget and Optional Write Probe](BUILD-RUNBOOK.md#nexus-failure-budget-and-optional-write-probe)
for recovery and the `cedarcli publish probe --upload` write check.

### Known Failure Signatures

| Signature | Meaning | Recovery |
| --- | --- | --- |
| HTTP 502/503/504 or direct connection failure on `./mvnw deploy` | transient Nexus transport/service failure | `release resume`; bounded retry is automatic |
| Nexus HTTP 500 while status is writable but a repository read fails | likely daily request-budget exhaustion | stop; check Usage Center and wait for the rolling 24-hour window |
| prepared or generated file cannot match the immutable train, before snapshot publication | attempt needs a corrected train rather than a retry | `release abandon --version <VER> --reason "…"`, then plan the corrected train |
| `git pull` hangs at `Username:` | expired PAT with an empty credential store | refresh PAT, re-cache, keep `GIT_TERMINAL_PROMPT=0` set |
| `RPC failed; curl 92 Stream error in the HTTP/2 framing layer` | transient push | `release resume`, or `git config http.version HTTP/1.1` |
| `remote: fatal error in commit_refs` / GitHub HTTP 5xx | transient GitHub backend | `release resume`; bounded retry is automatic |
| protected-branch or immutable-ref refusal | policy or state mismatch, not transport | fix policy/state; never retried automatically |
| `Nexus is missing required … artifacts` | inventory not yet indexed after publisher's bounded wait | `release resume` once Nexus is healthy |
| `embedded Mongo test process(es) remain` | Maven test left a `.embedmongo` child holding an ephemeral port | stop owning test or run `cedarcli test cleanup`, then `release resume` |

## Before the First Release on a New Host

**Auth.** An expired GitHub token makes a private-repo `git pull` hang silently at `Username:`.
Guard against it and fail fast:

```bash
export GIT_TERMINAL_PROMPT=0        # keep set for the whole run
git ls-remote https://github.com/<org>/<a-private-repo>.git HEAD \
  >/dev/null 2>&1 && echo AUTH_OK || echo AUTH_FAIL
```

On `AUTH_FAIL`, refresh the PAT on GitHub (SSO-authorized if required) and run
`cd $CEDAR_HOME/<a-private-repo> && git pull` once to re-cache it (`test -s ~/.git-credentials` is
not enough). Decide `<VER>` and `<NEXT>` deliberately; `release plan` checks the rest.

## What Publishes Independently

Five repositories carry `skip_from_release` in the repository registry (verified by test): the
TypeScript model library, CEE, CED, CEVCD, and `cedar-design-tokens`. Platform releases never
version or publish them and never write their `main` branches or tags (the model library takes only
the `tools/conformance/pom.xml` update on `develop` described in [Source Freeze](#source-freeze)).

- **Public npmjs packages.** `cedarcli release npm` publishes the model library, CEE, CED and CEVCD
  from `main` and restores their development channels; see
  [NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md). Platform releases pin the verified
  `--ced-version` into Template Designer and `--cevcd-version` into Template Designer and
  Workspace, so neither requires separate manual propagation. Publishing CEE is not operationally
  complete until its version is pinned across all eight consumer manifests (five frontends and
  three demos) and committed—gate staging/production frontend payloads with:

  ```bash
  node $CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs --check <CEE_VERSION>
  ```

- **Platform frontends.** Workspace, Template Designer and the Angular CEE demo are ordinary
  platform release repositories (`<VER>` on `main`, `<NEXT>` on `develop`, stable packages on
  Nexus). Publication is still not deployment: native staging/production builds check out approved
  commits and run `cedarcli build split-frontends --server-payload` (no Docker required), while
  containerized deployments follow [DOCKER-RUNBOOK.md](DOCKER-RUNBOOK.md).

- **Standalone Java clients.** The adapters and [MCP servers](MCP-RUNBOOK.md#releases)
  release independently. After `cedar-parent` advances on `develop` and the new library
  snapshots are published, run `cedarcli check java-clients` in a workspace with
  `cedar-adapters`, `mcp/cedar-artifact-mcp` and `mcp/cedar-cee-mcp` cloned. The check
  reports only installed clients. Run `cedarcli check java-clients --apply` to update
  the three standalone `cedar.version` defaults together. Review each diff, run
  `cedarcli check versions` and `cedarcli build java-clients`, then commit and push
  the verified POM changes to each client's usual development branch. Keep the clients'
  own project versions and tags unchanged.

## Branch Layout for Publication

Release repositories publish from `main`, while the four public npmjs repositories build from
`develop` for train work and follow [NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md). The
release controller owns its own isolated checkouts; do not run `cedarcli git checkout main` (a
blanket checkout across all repositories, including the four npmjs ones) to prepare a release.

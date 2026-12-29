# CEDAR npmjs Release Runbook

Four packages reach public npmjs outside the normal CEDAR release, each on a version of its own:

- `cedar-model-typescript-library`, the TypeScript model library
- `cedar-embeddable-editor` (CEE)
- `cedar-embeddable-designer` (CED)
- `cedar-embeddable-value-constraint-designer` (CEVCD)

`cedarcli release npm` publishes them. It records each run in a ledger, carries every package from
its preparation on `develop` to its publication from `main` and back to the next development
version, and stops wherever it cannot prove that a step succeeded. The route alone writes each
repository's `main` and its `release-<version>` tags. CED's `release-2.9.x` tags are older: they
mark CEDAR platform releases from before the package took versions of its own.

For development and test gates, see [FRONTEND-RUNBOOK.md](FRONTEND-RUNBOOK.md#cee) and the
[frontend reactor](FRONTEND-RUNBOOK.md#the-reactor). For the platform release that consumes public
CEE, CED and CEVCD packages, see [RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md).

## Find the Procedure

| Task | Start here |
| --- | --- |
| Understand package versions and dependencies | [Release Contract](#release-contract) |
| Prepare credentials and select versions | [Prerequisites](#prerequisites), [Choosing the Inputs](#choosing-the-inputs) |
| Run or resume publication | [The Route](#the-route), [Where the Route Stops](#where-the-route-stops), [Failure Rules](#failure-rules) |
| Verify publication and update consumers | [After the Route](#after-the-route), [Propagate a Stable CEE Release](#propagate-a-stable-cee-release) |
| Adopt packages in a platform release | [Use the Public Packages in a Train-Backed CEDAR Release](#use-the-public-packages-in-a-train-backed-cedar-release) |
| Describe the published change | [Release Notes](#release-notes) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## Release Contract

The model library, CEE, CED and CEVCD have independent public versions. The route infers none from
another, and it never substitutes the newest public model for one the operator did not name.

A stable build of CEE, CED or CEVCD pins `cedar-model-typescript-library` exactly in every manifest
that names it: CEE's root and visual manifests, and the root manifest of CED and of CEVCD. The
production bundle contains that library; the published manifest does not leave it as a runtime
dependency for the embedding application to resolve. Consequently:

- releasing the model does not change an existing CEE, CED or CEVCD package;
- a component may deliberately embed an older public model version;
- a component release that pins a new model version follows the model's release, in the same run or
  an earlier one;
- the CEDAR platform release needs explicit public CEE, CED and CEVCD versions, not a model-version
  argument; and
- proving each public package executable byte-equivalent to the train's after declared provenance
  substitutions also proves the bundled model code.

The Template Designer serves all three components from one shared build, and that build refuses a
component whose integration manifest records a model runtime other than the one the host installs.
Release CEE, CED and CEVCD against the same public model, therefore, or the Template Designer
cannot take them together.

### The Design Tokens Are a Build-Time Dependency

`@org.metadatacenter/cedar-design-tokens` supplies the shared font, type scale and palette from
CEDAR Nexus, and Sass compiles those values into the bundle. It stays a build-time `devDependency`
because a public package must not require consumers to resolve CEDAR's Nexus registry; the route
refuses a staged manifest listing any `@org.metadatacenter/` runtime dependency.

A release builds with the token version named in the package's lockfile. Because Nexus deletes
development packages after seven days, the route refuses to start when a lock names a missing Nexus
package—move the pin with `cedarcli publish components --apply` (after publishing any required
token changes) and plan again. Build trains enforce token-first ordering automatically.

## Prerequisites

The route needs Node 26.15.1 and Java 21 (for model parity checks); `cedarcli` resolves both onto
`PATH` automatically (provisioning Node 26.15.1 from nodejs.org when absent).

`npm whoami --registry=https://registry.npmjs.org/` must answer `metadatacenter`. Use a granular
access token from `metadatacenter` with read/write permission on all packages and 2FA bypass,
placed in `~/.npmrc` as `//registry.npmjs.org/:_authToken=`. A token without 2FA bypass passes
`whoami` and fails only at publish with `EOTP`; place a bypass token and run
`cedarcli release npm resume` to continue.

Keep npm credentials only in `~/.npmrc` (never in repositories, transcripts, notes or runbooks).
Remove obsolete authentication settings such as `always-auth`, which the route refuses; see the
[shared install policy](RELEASE-RUNBOOK.md#what-plan-checks).

`gh` must be authenticated with write access to every repository a run releases, since the route
opens and merges a pull request, pushes a tag and drafts a GitHub release in each.

## Choosing the Inputs

Name each package to release as `<package>@<version>`, where `<package>` is `model`, `cee`, `ced`
or `cevcd`. Every version is explicit:

- `--next <package>@<base>` — base of each package's next development version (must exceed the
  release version).
- `--model-version <version>` — public model version CEE, CED and CEVCD pin when the run does not
  release the model (when it does, they pin the released model version).
- `--notes <package>=<file>` — bullet lines (optionally grouped under Keep a Changelog headings
  such as `### Added`, and nothing else). Required for CEE, CED and CEVCD (added to `CHANGELOG.md`,
  with heading, date and model-alignment sentence written automatically); optional for the model
  (supplies the GitHub release draft). Example generated CEE entry:

```markdown
## [2.0.33] - 2026-11-07

Aligns with `cedar-model-typescript-library@1.0.27`.

- Defers RDF processors in coordinated host builds and adopts the hosted-font design tokens.
- Isolates editor and field translation state and reuses strictly parsed field models during initialization.
```

`plan` checks every precondition and changes nothing (`start` takes the same arguments and executes
the run):

```bash
cedarcli release npm plan model@1.0.28 cee@2.0.34 ced@0.1.0 cevcd@1.0.0 \
  --next model@1.0.29 --next cee@2.0.35 --next ced@0.1.1 --next cevcd@1.0.1 \
  --notes model=model-notes.md --notes cee=cee-notes.md \
  --notes ced=ced-notes.md --notes cevcd=cevcd-notes.md
```

`plan` refuses when any of the following holds:

- a checkout is not on `develop`, holds uncommitted or untracked files, or differs from
  `origin/develop`;
- `main` holds commits `develop` lacks;
- the release tag already exists, a `develop` → `main` PR is open, or the version is already on
  npmjs or not newer than public `latest`;
- a changelog holds notes under `## [Unreleased]` (move them into `--notes` and remove the section
  on `develop` first);
- a component pins a model version npmjs does not serve and the run does not release it;
- a lock names a Nexus package Nexus no longer serves;
- a component's `develop` does not pin one development model that Nexus still serves (the version
  returned to after release) and `--dev-model-version` names no other; or
- Node, npm, `~/.npmrc` or `gh` fails prerequisites.

## The Route

A request to run a package release authorizes committing and pushing verified fixes needed to pass
its gates. Follow [Release fixes](RELEASE-RUNBOOK.md#release-fixes) without asking again.

The route releases the model first. Once npmjs serves the model, CEE, CED and CEVCD advance in
parallel (each in its own checkout) while the model finishes its remaining stages. Every stage
records evidence in the ledger before the next begins.

The route prepares and checks the release in private Git worktrees based on `develop`.
It records the prepared tree for later stages. If the main checkout has unexpected edits,
preserve them before resuming. A file the route normally writes can also contain a person's
edits. Preparation must never discard them.

1. **prepare** sets the release version via `npm version` (updating the model's `package-dist.json`
   to the unscoped public name). For CEE, CED and CEVCD it pins the public model with
   `npm install --save-exact` in every graph that names it (requiring identical npmjs tarballs),
   adds the changelog entry without altering other lines (keeping `## [Unreleased]` in place for
   platform-release equivalence checks), and for CEE stamps `INNER_VERSION` with the preparation
   time.
2. **gate** runs `npm ci` in every installed directory (including `browser/` for CED and CEVCD),
   then `npm run test:ci`, plus `cedarcli test cee-demos` against the staged package for CEE. The
   tree must stay identical before and after.
3. **commit** commits prepared paths (`Prepare CEE release 2.0.34 with model library 1.0.28` or
   `Prepare TypeScript model library release 1.0.28`).
4. **push** pushes `develop` (refusing if `origin/develop` moved since `plan`).

Through the pull request:

5. **pull-request** opens a PR from `develop` to `main`.
6. **checks** runs [local CI](BACKEND-RUNBOOK.md#local-ci) (`cedarcli ci run`, posting
   `cedar/local-ci`) where covered, and otherwise waits until every push/PR workflow run and PR
   check is green (rerunning runs GitHub failed to start). Local CI runs for one package at a time,
   even while packages otherwise advance in parallel, because concurrent browser/visual suites
   (CEE, CED, CEVCD) starve each other.
7. **merge** merges with a merge commit (refusing if the PR head moved) and proves `origin/main` is
   that merge commit holding the gated tree. If a merge request was interrupted, abandon
   and reprepare must first establish that it did not take effect. Resume when its outcome
   is uncertain. A green PR check cannot replace a cancelled `develop` push.

On `main`:

8. **build-main** checks out the merge commit, runs `npm run test:package` (or `npm run dist` for
   CED and CEVCD), validates the staged manifest (unscoped name, release version, no `private`, no
   `publishConfig`, no Nexus dependency, repository README), packs a tarball, runs CEE framework
   demos against it, and runs a publish dry run targeting npmjs `latest`.
9. **publish** publishes the gated tarball itself (an existing version on npmjs is accepted only if
   its integrity matches the recorded tarball).
10. **verify** downloads the tarball from npmjs (retrying for several minutes while npmjs
    propagates), confirming SHA-512, SHA-256, `latest`, and the registry README title.
11. **tag** tags the merge commit `release-<version>` and verifies `origin` holds it there.
12. **notes** drafts an unpublished GitHub release on the tag linking the npm package.

Back on `develop`:

13. **develop** fast-forwards `develop` to the merge commit (or merges if others pushed, changing
    no tree), sets `<next>-dev.<date>.<sha>` (restoring the model's scoped Nexus name and each
    component's prior development model pin), runs the package's own check, commits
    `Advance <pkg> to the next development version`, and pushes.
14. **development-checks** verifies the advance commit via local CI or green GitHub workflows.
    With Nexus credentials the route can also publish the model and CEE development packages
    from the advance commit. Resume builds in a new private worktree. If CI has already
    published that version, the route reuses it. CED and CEVCD CI publish nothing.

Because **develop** stamps the merge commit's SHA before the advance commit exists, that committed
string is a placeholder. Derive the actual Nexus development version from the advance commit:

```bash
printf '%s-dev.%s.%s\n' \
  "$(node -p "require('./package.json').version.split('-')[0]")" \
  "$(TZ=UTC git show -s --format=%cd --date=format:%Y%m%d HEAD)" \
  "$(git rev-parse --short=7 HEAD)"
```

Once every package finishes, one closing stage runs:

15. **baselines** refreshes released repositories' lock baselines and commits
    `ops/build/frontend-train.json` alone in `cedar-development` (leaving other edits untouched).
    The checkout must have no unrelated local commits. A retry verifies the recorded base,
    commit, file contents and remote tip before concluding. Platform follow-through uses the
    same checks, keeping its pending record in `$CEDAR_HOME/.cedar/follow-through-baselines.json`.
    It waits if a platform release is active. Pass `--defer-baselines` to handle this manually—also
    defer when a build train is waiting to back a platform release that has not started yet.

## Where the Route Stops

Every stage checks whether its outcome already holds before acting, so interruptions (including a
dropped connection after upload) resume cleanly with `cedarcli release npm resume`. Inspect state
with `cedarcli release npm status`; ledgers and logs live under `~/.cedar/npm-releases` (or
`CEDAR_NPM_RELEASE_STATE_DIR`). One run is active at a time.

- **Wait (exit 2):** external precondition still pending (CI running past three hours, npmjs
  propagation, or an active platform release at `baselines`). Resume once the wait ends.
- **Fail (exit 1):** wrong outcome (red gate/CI, moved `develop`/PR head, wrong merge tree, byte
  mismatch). Repair the cause reported in the ledger and resume.

Recovery flags on `cedarcli release npm resume`:

- `--dev-model-version <version>` — supplies the development model to restore if Nexus deleted the
  pre-release pin.
- `--rebase` (optionally with `--notes <package>=<file>`) — re-runs preflight for unstarted
  packages against `develop`'s current head when an earlier package's wait let another's `develop`
  advance.
- `--reprepare <package>` — adopts a fix pushed onto `develop` after a pushed preparation commit
  failed checks for an unrelated reason. Push the fix, check it out, and resume with
  `--reprepare <package>`: accepted only when the new head contains the preparation commit and
  alters none of its prepared paths; reruns the full gate and records the new head (unavailable
  before push or after merge).

`cedarcli release npm abandon --reason "<why>"` closes a run before any package merges to `main`,
listing pushed preparation commits to revert and PRs to close. Once a package has merged to `main`,
it must finish every stage before `abandon` can close remaining unmerged packages (released
packages stay released, and the operator refreshes lock baselines manually).

## After the Route

1. **Publish GitHub release drafts.** Review and publish each draft the route created (see
   [Release Notes](#release-notes); for the model, write notes on the tag if none were supplied).
2. **Update consumer pins according to what comes next:**
   - *Shipping or verifying the stable public CEE now (or staging/production deployment):* run
     [Propagate a Stable CEE Release](#propagate-a-stable-cee-release) to pin the public CEE across
     all eight consumers, commit, and refresh baselines.
   - *Returning `develop` to ongoing development packages* (once CI publishes the advanced
     `develop` heads for the model and CEE to Nexus): run `cedarcli publish components --apply` to
     move CEE and model consumers onto those development packages, build and publish CED and
     CEVCD's advanced heads (which their CI does not publish), and move Template Designer onto CED
     and Template Designer and Workspace onto CEVCD; see
     [Recording a Pin](FRONTEND-RUNBOOK.md#recording-a-pin).
   - Public CED and CEVCD need no manual propagation on `develop` before a platform release:
     `--ced-version` pins CED into Template Designer and `--cevcd-version` pins CEVCD into Template
     Designer and Workspace automatically.
3. **Refresh lock baselines** if the run used `--defer-baselines`.

## Propagate a Stable CEE Release

Publishing CEE does not update any frontend or environment. Pin the exact stable version in all
eight declared consumer manifests and lockfiles (five frontends and three demos, read directly from
`ops/build/frontend-train.json`):

```bash
node "$CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs" --apply <CEE_VERSION>
node "$CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs" --check <CEE_VERSION>
```

Review and commit each owning repository separately, using the same peer-dependency mode as CI
(currently plain installs). Rebuild every deployed CEE host and verify the served bundle hash; see
[FRONTEND-RUNBOOK.md](FRONTEND-RUNBOOK.md#cee-getting-a-local-build-into-the-frontends) and
[PROD-DEPLOY-RUNBOOK.md](PROD-DEPLOY-RUNBOOK.md#6--verify-and-rebuild-every-cee-host-to-the-intended-version).

Because propagation rewrites all consumer lockfiles, refresh and commit the entire baseline set
**before** running smoke (a later commit invalidates the smoke record for the train's source):

```bash
cedarcli publish baselines --refresh
git -C $CEDAR_HOME/cedar-development commit -m "Refresh the npm audit baselines the CEE pin moved" ops/build/frontend-train.json
git -C $CEDAR_HOME/cedar-development push origin develop
```

Review refreshed digests and advisory counts before committing (changed counts require dependency
review; unchanged totals do not prove advisory identities are unchanged). Order: propagate, commit
consumers, refresh and commit baselines, rebuild deployed frontends, then run `cedarcli check ci`
and `cedarcli test e2e`.

## Use the Public Packages in a Train-Backed CEDAR Release

Run `cedarcli release plan` and `cedarcli release start` per
[RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md#the-route), passing explicit `--cee-version`,
`--ced-version`, and `--cevcd-version` targets. Release public packages *before* dispatching the
train: any commit to CEE, CED or CEVCD on `develop` between its npmjs release and train capture
causes `plan` to refuse the package. Development and public version bases need not match (for
example `2.0.4-dev…` vs `2.0.3`); eligibility rests solely on the equivalence proof.

**How equivalence verification works.** For each of CEE, CED and CEVCD, `release plan` verifies
tarball integrities, bundle manifests, identical package file sets, and (for packages shipping
`integration.mjs`) executable parity and model-runtime equivalence (downloading both model tarballs
and checking ESM/resolver metadata and license notices, permitting only the single channel heading
change between `@org.metadatacenter/cedar-model-typescript-library` and
`cedar-model-typescript-library`). It then normalizes only a closed provenance list:

- package name, version, publish channel and root lock identity;
- CEE's single embedded version/load trace (and, where legacy bundles embed root `package.json`,
  its model identity, exact design-token pin and captured `allowScripts` policy), or CED/CEVCD's
  single directional version literal (`cedarEmbeddableDesignerVersion` /
  `cedarEmbeddableValueConstraintDesignerVersion`) and build input/output fingerprints; and
- one dated changelog entry naming the public model version.

Every remaining byte (including compiled CSS and licenses) must match identically—except browser
bundles may differ only in short minified lexical-binding names chosen by esbuild. The CLI's pinned
Acorn and ESLint scope analyzer (`cedar-cli/scripts/javascript/compare-scoped-bundles.cjs`, called
from `cedar-cli/org/metadatacenter/release_support/packages.py`; parser deps install automatically
under `cedar-cli/scripts/javascript/node_modules`) requires every reference to resolve to the same
binding while rejecting property, export, import, global, string, regex, punctuation or longer
identifier changes, as well as direct `eval`. Any extra file, altered older changelog, undeclared
install policy or other JS difference is a hard failure.

On `release start`, the proven public CEE is pinned in all eight declared consumers, public CED in
Template Designer, and public CEVCD in Template Designer and Workspace, replacing the train's
retained development copies. Both the release and next-development Git trees keep those stable
pins; Workspace publishes alongside the other platform frontends. For execution and resume details,
see [RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md#the-route).

## Release Notes

All public package notes follow the
[shared release-note guidance](RELEASE-RUNBOOK.md#release-notes) (benefit-led, user/integrator
outcomes, excluding internal artifact collections, corpus counts and production snapshot
validation). Component-specific rules:

- **Drafts.** The route drafts each GitHub release opening with the npm package link and (for CEE,
  CED and CEVCD) the model-alignment sentence. Edit before publishing.
- **CEE, CED and CEVCD (embedder audience).** Open with the version, npm package link and a short
  summary paragraph (naming a maintenance release explicitly). Use Keep a Changelog headings
  (`Added`, `Changed`, `Removed`, `Fixed`, `Security`) as applicable with selected 1–2 sentence
  bullets (normally 20–30 words) leading with the observable outcome rather than copying the full
  changelog or internal timing/rendering mechanics.
- **TypeScript model library.** Explain what applications can read, write, validate or save more
  reliably, followed by any required compatibility or upgrade action, keeping engine internals in
  developer documentation.
- **Dependency-only releases.** Keep them brief: state the adopted model version and its relevant
  benefit, clarify whether embedding properties/events change, and do not imply new UI features.
  Close with prerelease-build information and the full changelog link.

## Failure Rules

- A version already on npmjs is immutable. Choose a new version; never try to overwrite it.
- Never publish by hand while a run is active. Resume the run so the published bytes stay the ones
  it gated and recorded.
- Never run `npm audit fix --force` during a release. Review dependency updates separately.
- If CEE staging says the browser bundle and manifest differ, resume the run, which rebuilds and
  reruns the gate.
- If a local CEE production build crashes while the exact commit is green in CI, do not publish old
  local output. Diagnose the host, or recover the exact `cee-production-dist` artifact from that CI
  run, regenerate the bundle and package from it, and confirm its SHA-256 matches the green gate
  before publishing.
- Publishing is not deployment. Consumer propagation, rebuild, served-byte verification and cache
  invalidation remain required before an environment runs the release.

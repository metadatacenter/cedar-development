# CEDAR (local dev root)

`$CEDAR_HOME` (`~/CEDAR`) is the container for all CEDAR repos on this machine — the
microservices (`cedar-*-server`), frontends (`cedar-template-editor`, …), libraries, `cedar-cli`,
and `cedar-development` (dev/ops tooling). This guidance applies across all of them. Its canonical,
version-controlled copy is `cedar-development/AGENTS.md`; the tool-specific instruction files at
`$CEDAR_HOME` and in `cedar-development` are symlinks to that one file.

Start multi-repository sessions with `$CEDAR_HOME` as the workspace root so the shared entry point is
discovered before work begins. Paths and Markdown links in this file are written from the
`cedar-development` repository unless they begin with `cedar-development/`.

## Use `cedarcli` (this is the first rule)

`cedarcli` is the control surface for the whole estate: repositories, builds, the stack, certificates,
releases. Reach for it before any script, and before setting an environment variable by hand. It needs only
`CEDAR_HOME` exported; it resolves the mode and sources the right profile itself.

```bash
cedarcli env status            # mode, profile, host — start here when a value is not what you expect
cedarcli cheat                 # the command cheatsheet
cedarcli build java            # authoritative full build; Maven threads default to the CPU count (max 16)
cedarcli native start all      # infra + microservices + frontends, headless
cedarcli native status         # health + BINARY column; every row must read `current` after a redeploy
cedarcli native restart microservice <svc>  # redeploy one service
cedarcli native logs <svc>     # follow one log
cedarcli native health         # exits non-zero unless every managed application is healthy
cedarcli git status            # working-tree state across all repos
cedarcli check versions        # version consistency; --strict also fails a checkout behind its remote or a stale fetch
cedarcli check toolchain       # every JDK, Node, Python, Maven, npm-tool and server version against cedar-cli's toolchain.json
cedarcli check ci              # CI at every develop head a train would capture
cedarcli check unattended --npm # before scheduling an overnight train and release: red heads, local work, sign-ins
cedarcli ci run <repo>         # run a repo's own CI here at origin/develop; gates accept the record
cedarcli ci coverage           # which repos local CI answers for, and the registry's drift check
cedarcli check ci-env          # every Java repository's CI environment block; --apply repairs drift
cedarcli build frontends       # full frontend reactor; `build --jobs 3 --workers 12 frontends` on the 16-core workstation; completion contract below
cedarcli check components      # what each browser application serves against the component sources beside it
cedarcli publish components    # separate registry publication/pin update; never a local build prerequisite
cedarcli test e2e              # every whole-stack smoke tier; records the run the train and release gates require; --rest-workers 4 on the 16-core workstation
cedarcli test cee-demos        # force all three framework consumer gates; --cee-package <path> tests a staged CEE release candidate
cedarcli test mutate <repo>    # diff-scoped or targeted PIT (Java) / Stryker (TS) mutation run in a scratch copy (--since, --target, --plan)
```

The alias sources `cedar-cli/cli.sh`, which activates the CLI's own virtualenv. When an alias is not
available, `bash $CEDAR_HOME/cedar-cli/cli.sh <args>` is the same thing.

Scripts under `ops/` are the implementation behind these commands and may change. Read them to understand a
failure; do not make them the interface. The full command reference is the
[cedarcli Manual](https://metadatacenter.readthedocs.io/en/latest/developer-guide/cedarcli/), and
[CONTRIBUTING.md](CONTRIBUTING.md) covers the contributor path end to end.

## Use the existing checkout on each Mac

**Do not create or use linked Git worktrees in any CEDAR repository.** Use the normal checkout
under `$CEDAR_HOME` for local and remote tasks, including reviews, experiments and unattended jobs.
Check running jobs and `cedarcli git status` first. Keep one writer per checkout. If work needs
isolation, use another available Mac when authorized or run the tasks in sequence. Preserve existing
edits and local commits. See [machine isolation](ops/REMOTE-AGENTS-RUNBOOK.md#machine-isolation).

## Managing the local CEDAR system → read the runbook

Choose the guide by task:

- **Choose tests, understand the layers, inspect evidence or review results:**
  `cedar-development/ops/TESTING-RUNBOOK.md`
- **Audit a UI feature through ordinary tasks in a real browser:**
  [UI review runbook](ops/UI-REVIEW-RUNBOOK.md). Start with the first attempt before reading the worked examples.
- **Delegate to another machine when requested:** read the
  [remote agents runbook](ops/REMOTE-AGENTS-RUNBOOK.md) first. Use the private settings under
  `$CEDAR_HOME/.cedar/remote-agents/` on each host. Verify the target checkout and commit,
  and review the returned diff and tests before integration.
  Keep machine identities, settings, prompts and job output out of Git.
- **Native backend and native stack:** `cedar-development/ops/BACKEND-RUNBOOK.md`
- **Open work for the main browser applications:** `cedar-development/ops/FRONTEND-ROADMAP.md`
- **Maven and Docker build trains:** `cedar-development/ops/BUILD-RUNBOOK.md`
- **Full-Docker and hybrid stacks:** `cedar-development/ops/DOCKER-RUNBOOK.md`
- **Open Docker delivery work:** `cedar-development/ops/DOCKER-ROADMAP.md`
- **Releases:** `cedar-development/ops/RELEASE-RUNBOOK.md`
- **Public npmjs releases (TypeScript model library, CEE, CED and CEVCD):**
  `cedar-development/ops/NPMJS-RELEASE-RUNBOOK.md`
- **Staging and production deployment:** `cedar-development/ops/DEPLOYMENT-RUNBOOK.md` (routine
  checklist) and `cedar-development/ops/PROD-DEPLOY-RUNBOOK.md` (release-specific migrations,
  Keycloak upgrade and cutovers)
- **Application-log backlog or dead letters:** `cedar-development/ops/LOG-QUEUE-RUNBOOK.md`
- **The embeddable template designer:** `cedar-development/ops/FRONTEND-RUNBOOK.md#ced`

Helper scripts are grouped by workflow under `cedar-development/ops/`; the [tooling index](ops/README.md) identifies their callers. `runtime/cedar-services.sh` is the implementation behind
`cedarcli native start|stop|status|watch|restart|logs` — call the CLI, not the script. The analysis tools
below have no CLI front end yet, so call them directly:
- `terminology/cedar_ontology_usage.py` — inventory ontologies referenced by templates/elements. With
  `--emit-constraints` it also harvests each field's `_valueConstraints` as integrated-search-ready
  JSONL, the raw corpus for terminology differential testing.
- `terminology/cedar_usage_matrix.py` — reduce that harvest to the atomic-target usage matrix: one row per
  distinct `(kind, acronym, target)` terminology lookup production performs, for comparing two
  terminology-server implementations (current vs SQLite-backed).
- `artifacts/cedar_artifact_patch.py` — find and repair the defects stored artifacts carry rather than code: an
  empty `pav:derivedFrom` or `@id`, a forbidden `_ui.pages`, an unnamed attribute, a temporal field
  with no `temporalType`, an orphan `@context` term, a legacy constraint shape, a static field the
  schema demands of every instance, a translation key stored as a description. Reads a tree of
  artifact files or a Mongo store, reports by default, writes only under `--apply`.
- `artifacts/cedar_artifact_rest_audit.py` — GET-only, permission-scoped production inventory for the hardened
  identifier and attribute-name rules. Defaults to the template/element schema-safety pass and can
  enumerate all five artifact kinds through `/search-deep` with `--types all`; it streams JSONL
  findings and checkpoints `processed/total` every 300 artifacts. It never writes an artifact and
  never stores or prints the API key.
- `artifacts/cedar_artifact_validation_audit.py` — the same GET-only walk, with the verdict of
  `cedar-model-validation-library` on every template, element, field and instance, each instance
  validated against the template it names. One JVM, `artifacts/bridges/cedar_validation_bridge.java`, stays up for the
  whole pass. It also counts the legacy shapes listed in
  [BACKEND-RUNBOOK.md](ops/BACKEND-RUNBOOK.md#validating-every-stored-artifact-with-the-library) and
  splits each count by verdict, since a valid artifact may still carry one. Each template, element and
  field is also read with `cedar-artifact-library`'s reader, which the artifact server applies on
  write; a valid artifact the reader refuses is counted as stored and openable by nothing. Streams one
  record per artifact, reports progress every 200 artifacts, resumes. `--recheck` re-validates
  exactly the artifacts a repair run reports having written, which is how a repair is proved.
- `artifacts/cedar_yaml_conversion_audit.py` — the same GET-only walk over the schema artifacts alone,
  requesting each one as YAML through the resource server's Accept negotiation and converting it
  back to JSON Schema twice: once with `cedar-artifact-library`, once with
  `cedar-model-typescript-library`. Both renderings are validated by
  `cedar-model-validation-library`, so a lane that fails on its own is the converter's doing and
  not the validator's. Two co-processes stay up for the whole pass,
  `artifacts/bridges/cedar_yaml_convert_bridge.java` and `artifacts/bridges/cedar_yaml_convert_bridge.cjs`. It also says how often the
  two converters render the same document identically. Streams one record per artifact, reports
  progress every 200, resumes, and writes the identifiers of everything that failed to a file of
  their own.
- `artifacts/cedar_instance_roundtrip_audit.py` — the instance counterpart of the conversion audit: a GET-only
  walk over every template instance, asking whether the library reads the YAML the deployment serves
  and reproduces it, whether the instance survives JSON to the model, out as YAML, back, and out as
  JSON again, and whether a YAML write of it would be stored. The last is the one that matters, and
  it runs what the server runs — complete the document against its template, mint the
  element-instance identifiers the repository mints, then validate — because a template-free trip
  reports as damaged an instance the server would write back perfectly. Whether the deployment holds
  the stored document as valid is settled first, so a refusal is attributed either to the data or to
  this path. One JVM, `artifacts/bridges/cedar_instance_roundtrip_bridge.java`, stays up for the pass. It re-reads
  every failed read at the end, because a share of reads fail as a socket timeout rather than an
  answer and asking again settles them. Streams one record per instance, resumes, never writes.
- `artifacts/cedar_snapshot.py` — the same GET-only walk over all five artifact types, keeping every body
  exactly as the deployment served it in one zstd-compressed tar archive under
  `$CEDAR_HOME/.cedar/snapshots/<deployment>/`, with `latest.tar.zst` linking to the newest. A test
  that needs production data reads the archive offline, as a stream, through the module's `Snapshot`
  class rather than fetching a cache of its own. Resumes an interrupted download, and verifies the
  archive against the index it carries before keeping it.
- `artifacts/cedar_snapshot_read_audit.py` — read every artifact in a snapshot with `cedar-artifact-library`
  and with `cedar-model-typescript-library`, and validate each with `cedar-model-validation-library`,
  instances against their templates. A refusal of an artifact the validator accepts is a reader
  defect; a refusal of one the validator rejects is the data's. It also compares the two libraries'
  verdict on every instance, the Java validator's against the TypeScript library's save decision,
  and `--fail-on-disagreement` fails the run on any difference. Every artifact the Java library reads
  is also rendered as JSON and in the full YAML form, and timed, which measures what the server's
  write checks would refuse and what they cost. Each library writes every artifact it reads as YAML,
  full and compact, and both libraries' YAML readers read each rendering back, so a key one writes
  and the other refuses fails the run under `--fail-on-disagreement` too. Several bridges of each kind,
  `artifacts/bridges/cedar_snapshot_read_bridge.java` and `artifacts/bridges/cedar_snapshot_read_bridge.cjs`, take a production snapshot
  in minutes. Contacts no deployment.
- `artifacts/cedar_corpus_instance_verdicts.py` — record the Java validator's verdict on every shared-corpus
  instance that has its template beside it, as the server would store it, into the TypeScript
  library's `itest/resources/concordance/`, where `InstanceVerdictConcordance.spec.ts` holds the
  TypeScript save decision to it in CI. It also records probes: corpus instances with one field's
  value replaced by a shape the corpus holds no example of, such as an unfilled controlled term.
  For each case an editor can save, it also records the document the editor's save writes, produced
  by the TypeScript library's `itest/scripts/write-editor-instances.ts`, and the verdict on that
  document, since the editor judges an instance as the document it writes.
- `artifacts/cedar_content_constraint_survey.py` — what production holds in the fields the meta-schema
  constrains only as strings. Roughly half the string-typed properties it describes carry no
  pattern, format or enumeration, so a rule only one component enforces produces stored data
  nothing rejects until something downstream refuses to read it. Walks a deployment and reports,
  per property, how many artifacts carry it, how many distinct values it takes and how many fail
  the shape the model expects. Its expectations are its own reading and are printed beside each
  row, so a disagreement about one is visible rather than buried. GET-only.
- `repairs/cedar_artifact_repair.py` — carry out a repair the audit has measured, one `PUT ?verbatim=true` at
  a time, so each artifact keeps its identifier, provenance, version and child identifiers. A repair
  is a transform plus an invariant proving nothing else changed; the library validates every body
  before it is written, the stored body is saved first, and the artifact is read back after. Reports
  by default, writes only under `--apply`. Targets come from the audit's records. Its suite and the
  tools that plan a repair sit beside it under `ops/repairs/`: `ctxreq_at_risk.py` weighs which
  templates can take a tightened `@context.required` without invalidating an instance they already
  have, `rename_sheet.py` drafts the field renames a template's instances imply, for an owner to
  confirm, and `plan_from_snapshot.py` runs a chain of instance repairs over a snapshot and lists the
  instances it would finish, with the files an `--apply` run takes.
- `terminology/cedar_term_bench.py` — times the terminology server's lookup paths against whatever it is
  serving, drawing query strings from the served index so every lookup matches something. Reports
  the latency distribution by ontology size, by query breadth and by page size. Give it a warm
  server and an otherwise idle stack: a benchmark competing with the e2e smoke makes each look like
  a regression in the other.

## Ops docs: roadmaps, runbooks and research lessons

The documents under `cedar-development/ops/` include paired roadmaps and runbooks by area: a runbook
says how to run, build, release and deploy. A roadmap tracks open work. Keep operating measurements
with the relevant procedure. Use the research guidance below for findings that inform future decisions.

**A roadmap is forward-looking only.** It says what remains, never what was achieved. When work
finishes, its item leaves the document rather than moving to a summary of what is built: the commits
that did the work are the record of it, and a runbook carries whatever current state an operator
needs. Do not open a roadmap with a paragraph of completed work, and do not preserve a finished
sub-part inside an item that is still open.

Item numbers on a roadmap are for referring to items in conversation, nothing more. They are not
stable handles. **Numbering is contiguous and has no gaps: when an item is removed, renumber the
rest and fix the cross-references that named them.** Number in document order. **Never refer to a
numbered item — or to a phase number — in a commit or check-in message**; describe the concrete
change and the surface it affects.

### Preserve lessons from investigations

Before a substantive investigation, read the area's lessons and prior findings. Check what evidence
would justify reopening a parked question. For terminology, start with
[TERMINOLOGY-LESSONS.md](ops/TERMINOLOGY-LESSONS.md) and, with authorized access, the
[research notebook](https://github.com/metadatacenter/cedar-research/blob/main/NOTEBOOK.md)
in the private `metadatacenter/cedar-research` repository (locally `$CEDAR_HOME/cedar-research/NOTEBOOK.md`).
Use the existing area documentation for other projects that have no notebook.

When completing a substantive experiment or investigation, record the question, hypothesis,
method, evidence, limitations, decision and conditions for reconsidering it. Include the baseline,
sample and exclusions, uncertainty, negative results, code revision, input identities and a way
to repeat the work. Distinguish measured behavior from inference and implementation from deployment.
Routine fixes and test runs do not each need a research note.

Use the notebook's `TEMPLATE.md` for a new question or add a dated update to an existing finding.
Preserve earlier conclusions and link superseding evidence. Update `LESSONS.md` when the decision
or evidence changes. Mark conclusions Established, Promising, Inconclusive or Parked and explain why.
Keep `OPEN-QUESTIONS.md` limited to unanswered research questions. Track engineering work in the
area roadmap. Link each finding from the index and check its links and reported numbers.

Keep general methods and conclusions in the public lessons page. Verify repository visibility
before adding authorized private evidence. Keep raw captures, individual answers, credentials,
access policies and generated indexes outside Git. If private access is unavailable, preserve
the safe public conclusion and report the missing private update.

### Testing across the estate
- [TESTING-RUNBOOK.md](ops/TESTING-RUNBOOK.md) — the cross-system testing entry point: change-to-check
  decisions, frontend/backend layers, model concordance, REST and journeys, captures and independent
  review, fuzzing, mutation and performance investigations, and retained/shared evidence. Detailed
  procedures remain in the area runbooks it links.

The backend — the microservices, the shared Java libraries, the stack itself:
- [BACKEND-RUNBOOK.md](ops/BACKEND-RUNBOOK.md) — architecture, bring-up, the `cedarcli native`
  controller, port map, the expensive gotchas, building and testing (including which integration
  baseline each microservice meets), continuous integration and snapshot publishing, the e2e smoke
  test, and the current framework state.
- [BACKEND-ROADMAP.md](ops/BACKEND-ROADMAP.md) — cross-cutting backend work across the
  microservices, the shared libraries, and the test and ops tooling.
- [BUILD-RUNBOOK.md](ops/BUILD-RUNBOOK.md) — creating, resuming and consuming immutable development
  build trains across Maven artifacts and Docker images, including their Nexus and state-branch
  layout.
- [DOCKER-RUNBOOK.md](ops/DOCKER-RUNBOOK.md) — building and operating the full-Docker and
  native-frontend hybrid container stacks.
- [DOCKER-ROADMAP.md](ops/DOCKER-ROADMAP.md) — remaining registry-backed delivery, promotion,
  rollback, image-verification and persistence work.

The browser applications and embeddable components — `cedar-workspace`,
`cedar-template-designer`, `cedar-openview`, `cedar-monitoring`, `cedar-bridging`,
`cedar-content-distribution`, legacy `cedar-template-editor`,
`cedar-embeddable-editor` (CEE/CEF), and `cedar-embeddable-designer` (CED):
- [FRONTEND-RUNBOOK.md](ops/FRONTEND-RUNBOOK.md) — CEE/CEF and CED setup, builds,
  test gates, visual baselines, packaging, embedding and sibling integration; the
  TypeScript model library's build and release procedures; pointers to browser
  application deployment and stack operation.
- [FRONTEND-ROADMAP.md](ops/FRONTEND-ROADMAP.md) — browser workflows, frontend delivery,
  editor theming and host contracts, authoring and lifecycle, and the model-library
  work those surfaces require.
- [NPMJS-RELEASE-RUNBOOK.md](ops/NPMJS-RELEASE-RUNBOOK.md) — public TypeScript model
  library, CEE, CED and CEVCD releases through `cedarcli release npm`, where that route stops,
  consumer pins, and adoption by a train-backed release.

`cedar-design-tokens` owns the design vocabulary every browser application and embeddable
component shares: the font stack, type scale, colours, control metrics, spacing, motion and
layers. It also owns the shared Sass recipes, the embedded fonts and the icon registry. Its
README is the reference. CEE, CED, CEVCD, Workspace, OpenView, Monitoring, Bridging and the
Template Designer host consume `@org.metadatacenter/cedar-design-tokens` at build time through
the scoped Nexus registry, and `cedarcli check design-tokens --strict` gates all eight. The same
check covers the MCP session page in `mcp/cedar-cee-mcp`, which vendors compiled stylesheets
under a checksum manifest. The legacy Template Editor loads compiled stylesheets and the icon
sprite outside the check. Change shared values in that package and follow the consumer rules in
[FRONTEND-RUNBOOK.md](ops/FRONTEND-RUNBOOK.md) and the terminology runbook.

The terminology platform — the local content-addressed store, multi-authority ingestion, search and
cross-ontology ranking, shadow selection telemetry, versioned constraints, and
`cedar-embeddable-value-constraint-designer` (CEVCD, shipping `<cedar-embeddable-value-constraint-designer>`
and its sibling `<cedar-embeddable-term-picker>`):
- [TERMINOLOGY-LESSONS.md](ops/TERMINOLOGY-LESSONS.md) — decisions, evidence limits and when
  to revisit a research question.
- [TERMINOLOGY-RUNBOOK.md](ops/TERMINOLOGY-RUNBOOK.md) — running it: the store on disk, ingesting
  and rebuilding the index, refreshing ranking signals and shadow telemetry, serving the store from
  the terminology server, and building, testing and running the picker.
- [TERMINOLOGY-ROADMAP.md](ops/TERMINOLOGY-ROADMAP.md) — open decisions and work across
  source admission, the store, value constraints, ranking, the picker and resource links.
- [TERMINOLOGY-YAML-ROADMAP.md](ops/TERMINOLOGY-YAML-ROADMAP.md) — controlled-term YAML cutover,
  caDSR reimport rehearsal and FHIR reimport decisions.
- [TERMINOLOGY-REFERENCE.md](ops/TERMINOLOGY-REFERENCE.md) — the versioning model, constraint
  shape, multilingual labels, search and hierarchy contracts, picker design and comparison
  inventories. The private research notebook records the underlying investigations.

The MCP servers under `$CEDAR_HOME/mcp` — the four that let a language model author, look at,
resolve terms for and store CEDAR artifacts:
- [MCP-RUNBOOK.md](ops/MCP-RUNBOOK.md) — what each server is for, the conventions all four share,
  building them through `cedarcli build java`, their independent releases, configuring them, the
  client-restart rule a rebuilt jar depends on, testing, upgrading the CEE bundle `cedar-cee-mcp`
  serves, and the dependency conflict that leaves a freshly built jar unable to start.
- [MCP-ROADMAP.md](ops/MCP-ROADMAP.md) — open work across the servers, including the code the three
  Java servers copy and what publishing a shared module requires.

The rest:
- [RELEASE-RUNBOOK.md](ops/RELEASE-RUNBOOK.md) — `cedarcli release start` across the ~40
  versioned repos, front and back. The TypeScript model library, CEE, CED and CEVCD release to
  npmjs on versions of their own, as [NPMJS-RELEASE-RUNBOOK.md](ops/NPMJS-RELEASE-RUNBOOK.md)
  describes, and the platform release pins their public packages. The design tokens publish their
  own development packages and take no release commit either.
- [DEPLOYMENT-RUNBOOK.md](ops/DEPLOYMENT-RUNBOOK.md) — routine staging and production deployment
  checklist (`cedarcli deploy` and manual fallback).
- [PROD-DEPLOY-RUNBOOK.md](ops/PROD-DEPLOY-RUNBOOK.md) — release-specific migrations, verification,
  the Keycloak upgrade, split-frontend cutover/rollback and host gotchas.
- [LOG-QUEUE-RUNBOOK.md](ops/LOG-QUEUE-RUNBOOK.md) — diagnosing application-log backlogs, dead
  letters and queue shedding.
- [UI-REVIEW-RUNBOOK.md](ops/UI-REVIEW-RUNBOOK.md) — auditing a UI feature through ordinary browser
  tasks before comparing against implementation details.
- [REMOTE-AGENTS-RUNBOOK.md](ops/REMOTE-AGENTS-RUNBOOK.md) — machine isolation and delegating
  bounded tasks to another authorized Mac over SSH.
- [WORDPRESS-RUNBOOK.md](ops/WORDPRESS-RUNBOOK.md) — the CEDAR WordPress site.

## The four things that bite first (don't skip)

1. **Do not set the environment by hand.** `cedarcli` needs only `CEDAR_HOME`; it resolves the mode and
   sources the profile. One versioned file, `cedar-development/bin/templates/cedar-profile-native.sh`,
   serves every native host, and `CEDAR_PROFILE` selects `develop` for a workstation or `server` for a
   staging or production host. Source it yourself only when running `mvn`, `npm` or a script outside the
   CLI, and export `CEDAR_HOME` and `CEDAR_PROFILE` before you do or its variables come out empty.
2. **Use Java 21.** `export JAVA_HOME=$(/usr/libexec/java_home -v 21)`. The build refuses any other
   major version, and OpenSearch 2.19 and Neo4j 5.26 support nothing newer.
3. **OpenSearch** fails to start under Homebrew's current JDK → point it at 21:
   `launchctl setenv OPENSEARCH_JAVA_HOME "$(/usr/libexec/java_home -v 21)"; brew services restart opensearch`.
4. **Login shows a browser cert error but `curl -sk` works** → the local `.orgx` TLS **leaves expired**
   (~824-day life; the CEDAR CA is fine). Re-issue them with `cedarcli cert domains`, then
   `sudo nginx -s reload` — full sequence in `cedar-development/ops/BACKEND-RUNBOOK.md` ("Browser blocks login with a cert error"). Check with:
   `echo | openssl s_client -connect cedar.metadatacenter.orgx:443 -servername cedar.metadatacenter.orgx 2>/dev/null | openssl x509 -noout -dates`.

## Bring it up

```bash
cedarcli native start all
cedarcli native status
```
`cedarcli native start infra`, `start microservices` and `start frontends` bring up one layer at a time.
Then log in at **https://cedar.metadatacenter.orgx** as `test1@test.com` / `test1`
(also `test2@test.com` / `test2`).

To verify the complete stack, use `cedarcli test e2e` against a current verified frontend selection;
see [runtime acceptance](ops/TESTING-RUNBOOK.md#runtime-acceptance). Direct `npm run smoke` covers
only the legacy browser tier. Release smoke does not require live BioPortal availability.

## Building and testing

Read [TESTING-RUNBOOK.md](ops/TESTING-RUNBOOK.md) before selecting checks or interpreting a pass.
Its decision table maps the change to the required layers and their detailed procedures.

- `cedarcli build java` is the authoritative full build (dependency order: parent → libraries →
  servers → clients → Java MCP servers). It runs every Java repository's unit and embedded
  integration tests by default, so a green build says the stack compiles and those suites pass; use
  `--skip-tests` explicitly for a compile/install-only loop. Build `cedar-parent` before
  consumers, or they pick up stale managed versions and fail quietly. Never pipe `mvn` through
  `head`/`grep -m`: SIGPIPE can kill the reactor mid-build under a clean exit. Redirect to a file.
- Every server suite runs backend-free (in-memory auth + embedded Neo4j/Mongo/MariaDB from
  `cedar-test-support-library`). No suite in the default build needs an external service. The
  terminology suites run against a fake BioPortal, and the OpenSearch integration tests run only
  under `-Popensearch-it`, as CI does.
  Test servers, stubs and embedded stores bind `127.0.0.1` on a port the OS assigns, so neither a
  running dev stack nor a concurrent build collides with them.
  `ops/tests/test_backend_test_port_policy.py` enforces the rule.
  Tests read no CEDAR variable from the shell. The test-support library supplies every one, so a
  plain `./mvnw verify` passes with no profile sourced. `ops/tests/test_backend_test_environment_policy.py`
  enforces that.
- GitHub Actions builds every Java repo on push and PR to `develop`, and a merge to `develop`
  publishes that repo's snapshot to Nexus. Downstream builds and the Docker images resolve CEDAR
  artifacts from Nexus, never from a checkout, so an unpublished snapshot breaks a consumer that
  did not change. Details in the runbook, "Continuous integration".
- Suites verify logic; a **redeploy + `ops/e2e` smoke run verifies reality**. Always redeploy and
  smoke after changes to inter-service HTTP, validation, or startup wiring: real runtime bugs have
  passed green suites. `cedarcli test e2e` runs every smoke tier and records the run against the
  `develop` heads it tested. `cedarcli publish train` and `cedarcli release plan|start` refuse a
  source no passing run covers, and no option skips that gate.
- Full operational, build, test, and dependency-state detail lives in the runbook
  (`cedar-development/ops/BACKEND-RUNBOOK.md`).

### Frontend reactor completion contract

**Development frontend builds have Java/Maven-like SNAPSHOT semantics. No follow-up questions.**
“Build the frontends” or “do a development frontend build” authorizes the complete local build,
dependency resolution, required checks, redeployment and smoke. Handle routine build and dependency
work within that request; do not ask for separate approval of its steps. Use `cedarcli build frontends`
directly: it builds current working-tree sources, including uncommitted edits, and supplies the
resulting packages to consumers automatically. Use `cedarcli test frontends` for the same source
build and checks without deployment or whole-stack smoke. Do not route either request through
`publish components`, ask the user to move pins, or wait for a commit, push, CI publication or
release. Those are requirements of separate registry workflows. If local snapshot resolution
fails, fix or report that concrete build failure; an old checked-in registry pin is not itself
a blocker. Report the built source and artifact identity, not just the package's version label.
Uncommitted edits are valid build inputs. Do not require a clean tree, commit or stash before a
development build; preserve the edits and let the build guard detect inputs changing during the run.
Narrow development selectors also build their required local producers. Earlier local references
and registry packages cannot substitute for a producer in the current source build.
Release/train capture and explicit server-payload builds retain their separate reproducibility
requirements; do not apply those requirements to local SNAPSHOT builds.

“Full frontend reactor” means `cedarcli build frontends`: current local library and component
sources flow into every frontend, followed by applicable integration/visual checks, local
redeployment, served-bundle verification and whole-stack smoke. The CLI supplies local packages
automatically; registry publication and tracked pin updates are not prerequisites. Do not
present npm pins as a blocker to using the sources just built. Registry delivery, release-version
changes and Git commit/push are separate from this contract.

The command runs component verification, records the immutable build graph and runtime selection,
restarts local frontends, verifies their installed component bytes, and runs whole-stack smoke.
When a reviewed frontend source changed, it then captures UI review evidence for a later independent
review; a failed capture is reported and does not fail the build.
A repository whose inputs match an earlier passing result reuses it instead of running its checks
again. `cedarcli build frontends --no-reuse` runs them all.
The Angular, React and Ember consumer demos run as a separate conditional gate when CEE's
embedding API/packaging, consumer pins or demo inputs change, or no passing evidence exists.
`cedarcli test cee-demos` forces all three; CEE release candidates always require that gate.
Tracked development pins remain unchanged: dependency rewrites and resolved locks belong to the
isolated build and its retained evidence. Trains independently build captured committed sources.
See [The Reactor](ops/FRONTEND-RUNBOOK.md#the-reactor) for the completion and failure contract.

## Version locks and framework state

- **Locked: Java 21, and the persistence/infra server versions** (Mongo, MySQL, Neo4j, Redis,
  OpenSearch, Keycloak). Client libraries may move; those servers may not.
- Current framework baseline (Dropwizard version, namespace, what's migrated) lives in the runbook —
  `cedar-development/ops/BACKEND-RUNBOOK.md`, "Dependency and Framework State". Don't restate it here.

## The TypeScript and Java libraries always agree

`cedar-model-typescript-library` and the Java libraries must never differ. For every artifact they read
the same model, write the same document, and reach the same validation verdict. The arbiter is
`cedar-model-validation-library`, which the server applies to every write, so an instance is valid
exactly when it would be stored. CEE decides whether an instance can be saved with the TypeScript
library's `InstanceValidator` and `ValidationPolicy`, so that decision must equal the Java verdict: a
valid instance can always be saved, and an invalid one never can. A difference is a defect to fix, never
a variation to record, and it is fixed in whichever library is wrong rather than by changing the stored
data to suit one of them.

Two gates hold this. The TypeScript library's CI compares both libraries' reading, writing and
instance verdicts over the shared corpus, and `ops/artifacts/cedar_snapshot_read_audit.py --fail-on-disagreement`
compares the instance verdicts over a production snapshot. A change to either library's validation
passes both before it lands.

## Preserve the agreed product design

- Preserve existing visual design, displayed information and interaction behavior by default.
  A request to fix a bug, tidy styling, adopt shared tokens, refactor, or commit/push is not
  permission to redesign the interface.
- Do not silently make substantial design changes beyond the user's request. This includes
  replacing selected names with counts (for example, "Folder, Template" with "2 types"),
  hiding information, changing navigation or selection behavior, and substantially rearranging
  layouts. Technical convenience and passing tests do not authorize these changes.
- If an additional design change appears necessary, explain the concrete before/after behavior
  and why it is needed, then obtain the user's agreement before implementing it. Continue
  independent, already-authorized work while awaiting that decision. Do not ask again for a
  change the user has explicitly requested or already approved.
- Keep design changes visible in progress updates and the final change summary. Check tests
  against the requested and existing user experience; do not rewrite expectations or visual
  baselines merely to legitimize an unapproved redesign.
- Default to no visible change when improving reliability or completing user journeys. Implement
  safeguards through the existing interface wherever possible. Authorization to handle a failure
  or work autonomously through a journey list is not approval to introduce new UI.
- Show exceptional actions only when the relevant condition actually occurs. Recovery, retry and
  diagnostic controls must not become permanent controls on normal pages merely because a failure
  is possible. Automatic retention does not itself justify a visible recovery panel.
- New buttons, banners, dialogs or navigation require the user's agreement to concrete before/after
  behavior before implementation, unless that UI change has already been explicitly requested or
  approved. Inspect existing interaction patterns before proposing a new one.
- Review the normal experience as well as failure paths before calling a UI change complete:
  inspect the rendered fresh, unchanged and ordinary editing screens. Verify that exceptional
  controls are absent when their triggering condition is absent, and include that negative case
  in relevant journey tests.
- Treat functional verification and design review as separate checks. Passing tests establish
  behavior, not whether that behavior belongs in the interface. Review the actual screen against
  the agreed design; tests and screenshots that merely encode a new implementation are not approval.

## Commit and push release fixes

**A request to run a train, a platform release or an npm release explicitly asks you to commit
and push the fixes needed to complete it.** Do this without asking for separate confirmation,
including for intermittent tests, incorrect fixtures, CI, build or release tooling, and the
usual version, consumer pin and lockfile updates. This applies on the assigned Mac through
[post-release follow-through](ops/RELEASE-RUNBOOK.md#watching-and-finishing).

Verify the cause, test the fix, inspect the diff, commit only the relevant paths and verify
the push to the intended branch. Follow the [release procedure](ops/RELEASE-RUNBOOK.md#release-fixes)
and source freeze. Preserve other work, checks, thresholds and product design. Report the
fix and evidence in the next update. A read-only check, plan or dry run alone grants no such
authorization.

## Conventions

- Keep repository roots for README/license files, established guides, agent instructions,
  standard build/tool configuration, package manifests and supported entry points. Put source
  assets, helper scripts and examples in the repository's existing `src/`, `assets/`, `scripts/`,
  `tools/` or `examples/` directories. Update imports, commands and packaging references when
  moving a file; do not leave compatibility copies at the root merely to avoid updating callers.
- Commit and push when asked, including the [standing authorization for trains and releases](#commit-and-push-release-fixes).
  Check `git status` and stage specific files to protect parallel work. Never use blanket `git add -A`.
- `cedarcli` is the control CLI and the first thing to reach for. It runs headless on every platform:
  the Terminal-tab behaviour is gone, and the CLI's own tests assert that no `osascript` reaches a
  command line.

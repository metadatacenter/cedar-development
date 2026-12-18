# CEDAR Backend Runbook

Operating guide for native CEDAR, backend contracts, tests and artifact audits. Open work belongs
in [BACKEND-ROADMAP.md](BACKEND-ROADMAP.md).

Paths beginning `ops/` are relative to `"$CEDAR_HOME/cedar-development"`. See the
[runbook index and command conventions](../README.md#find-a-runbook) for other workflows.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Configure or start a native stack | [Environment](#environment-select-the-native-mode-first), [bring-up](#bring-up-sequence) |
| Restart, inspect health or logs | [Native controller](#the-controller-cedarcli-native), [ports](#port-map), [gotchas](#known-gotchas-and-fixes-the-expensive-ones) |
| Diagnose authorization or queued work | [Artifact routes](#artifact-route-ownership), [permissions](#artifact-and-folder-permissions), [queues](#the-redis-queues-and-where-failed-permission-events-go), [log backlog](LOG-QUEUE-RUNBOOK.md) |
| Build and test | [Build](#building-cedar), [testing decision table](TESTING-RUNBOOK.md#choose-checks-for-the-change), [test environment](#default-test-environment), [whole-stack smoke](#end-to-end-smoke-test-opse2e), [CI](#continuous-integration) |
| Audit or repair stored artifacts | [REST inventory](#auditing-production-artifacts-through-rest), [snapshots](#keeping-a-snapshot-of-production), [validation](#validating-every-stored-artifact-with-the-library), [repair](#repairing-a-defect-across-the-stored-population) |
| Compare Java and TypeScript artifact handling | [Corpus gates](#comparing-the-two-model-libraries), [snapshot audit](#reading-every-artifact-with-both-libraries), [YAML round trip](#round-tripping-every-instance-through-yaml) |
| Docker or hybrid operation | [Docker runbook](DOCKER-RUNBOOK.md) |
| Publish a train, release or deploy | [Build trains](BUILD-RUNBOOK.md), [releases](RELEASE-RUNBOOK.md), [production](PROD-DEPLOY-RUNBOOK.md) |
| Frontends, terminology or MCPs | [Frontend](FRONTEND-RUNBOOK.md), [versioning](TERMINOLOGY-RUNBOOK.md), [MCP](MCP-RUNBOOK.md) |

## Architecture

Three tiers:

- **Infrastructure** — Keycloak (auth), MongoDB, MySQL, Neo4j, Redis, OpenSearch (search index),
  and nginx (TLS termination + reverse proxy for `*.metadatacenter.orgx`). In native-develop these
  are host services managed by the native infrastructure scripts. Docker mode owns containerized
  infrastructure; hybrid mode owns the Docker backend and native frontends. The three supported
  modes deliberately do not include native JVMs over an independently assembled Docker data tier.
- **Microservices** — eleven Dropwizard JVMs, one per `cedar-<name>-server` repo. Each is launched as
  `java -jar cedar-<name>-server-application-<version>.jar server .../config.yml`.
- **Frontends** — the AngularJS monolith (`cedar-template-editor`) is served locally by
  `gulp` on port 4200 and proxied by nginx to `https://cedar.metadatacenter.orgx`. During its
  extraction, Angular Workspace (`cedar-workspace`, 4201) and `cedar-template-designer` (4202)
  run beside it. The auxiliary UIs are OpenView, Monitoring, Bridging and Content. See the
  [frontend runbook](FRONTEND-RUNBOOK.md#modern-split-workspace) for current host implementation
  and the [deployment runbook](PROD-DEPLOY-RUNBOOK.md) for production routing.

## Environment: Select the Native Mode First

Begin by checking which topology owns the machine. If no mode is selected, select `native` once.
That loads and validates the native profile internally, pins Java 17 for its child processes, and
records the selection without starting anything. Later native commands work from a bare shell.
Direct shell scripts still require the profile to be sourced explicitly.

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli mode
```

If the result says no mode is set, select the mode and name the environment this host runs:

```bash
cedarcli mode native --profile develop
```

`--profile` takes `develop` for a workstation or `server` for a staging or production host, and it
is required, because the two differ in ways nothing can safely guess. The choice is recorded beside
the mode in `.cedar/mode.json`, and `cedarcli env status` shows it. A host that selected its mode
before profiles existed adds the missing one with the same command, which records it in place
without stopping anything.

One versioned file serves every native host,
`cedar-development/bin/templates/cedar-profile-native.sh`, read straight from the checkout as the
Docker profile already is. It takes `CEDAR_PROFILE` as its only input and derives everything else
from `CEDAR_HOME`, from this installation's own `set-env-external.sh` and `set-env-internal.sh`,
and from `uname -s` for the infrastructure aliases. `develop` builds the frontends locally, targets
`local`, and bypasses Keycloak TLS verification for the reason below; `server` serves built
payloads, targets `server`, and verifies certificates. Selecting a mode validates what the profile
produced, and refuses a server whose environment carries the bypass or whose credentials are still
the template's `changeme` placeholders.

If it reports `docker` or `hybrid`, stop the components owned by that topology and clear the mode
before selecting native. The complete transition commands are in the
[Docker runbook](./DOCKER-RUNBOOK.md#prerequisites). Do not select a second mode over a running
deployment.

For a direct script, Maven or npm invocation that needs CEDAR variables, load the native profile
into the calling shell after checking `cedarcli env status`. Match the profile recorded for this
host; `develop` below is only for a workstation:

```bash
export CEDAR_HOME=$HOME/CEDAR
export CEDAR_PROFILE=develop  # use server on a staging or production host
source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
```

This prepares the shell; it does not select or change the CLI's persisted mode. CLI commands need
only `CEDAR_HOME` and load the selected profile themselves.

Use JDK 17 for direct Java or Keycloak commands outside `cedarcli`. Newer default JDKs (23/25)
can crash Keycloak with `Failed to start caches … getSubject is supported only if a security
manager is allowed`. On macOS:

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
```

The native controller and `cedarcli` select JDK 17 for managed processes.

**Keycloak TLS verification is secure by default.** Both the bearer-token client that fetches realm
JWKS and the admin client that sends the CEDAR administrator password use the JVM truststore and
hostname verification unless `CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS=true`. That flag is a
development-only escape hatch: the native profile sets it because its locally issued `.orgx` leaves
are not installed in the workstation JVM truststore. The Docker images import the CEDAR development
CA and therefore leave the flag unset. Never set it in staging or production; ensure the JVM
truststore contains the Keycloak issuer CA, leave the flag absent or `false`, and exercise both token
verification and one admin operation after deployment.

**A server never changes its relational schemas at startup.** Messaging, monitor and worker open the
messaging and log databases through Hibernate, and `CEDAR_MYSQL_SCHEMA_ACTION` sets the schema action
Hibernate takes when they start. `cedar-main.yml` defaults it to `validate`. Hibernate then compares
each mapped table and column with the database and issues no DDL. A mismatch stops the service
before it listens, and the log names the missing table or column. The native development profile,
the Docker profile and the test environment set `update`, because they build both schemas from empty
databases. A staging or production host sets nothing, so a schema change reaches it only as reviewed
SQL run before the services start, as [Database Migrations](PROD-DEPLOY-RUNBOOK.md#7--database-migrations)
describes.

### A Configuration Entry Nothing Reads

A setting that nothing reads configures nothing, and an operator who finds it believes it takes
effect. Every place a CEDAR setting can be written is therefore held to a reader, at startup or in a
build.

A service refuses to start when its configuration holds an entry that binds to no property. This
applies to each server's own `config.yml`, which Dropwizard reads strictly, and to the shared
`cedar-main.yml` and `cedar-search.json`, which `CedarConfig` reads strictly as well. A system
property can override an entry of either file: `-Dcedar.config.<path>=<value>` sets the entry of
`cedar-main.yml` at that path, so `-Dcedar.config.host=example.org` replaces `host`, and
`-Dcedar.search.<path>=<value>` sets one of `cedar-search.json`. An override of a path that binds to
nothing stops the service too. The properties a service reads directly, such as the terminology
server's `-Dcedar.terminology.*` limits, fall outside both prefixes and never reach the
configuration. Inside `cedar-search.json`, the index settings and mappings are OpenSearch's own
format, and OpenSearch refuses an unknown setting or mapping parameter when it creates the index.

The environment is checked in the build. `ops/checks/check_profile_env.py` fails on any variable the
profiles under `bin/templates` and `bin/util/set-env-generic.sh` export, commented-out ones
included, that neither the `CedarEnvironmentVariable` registry, cedarcli, the Docker image and compose
sources nor a cedar-development script reads. The tooling CI runs it through its suite in
`ops/tests`. `ops/checks/check_docker_env.py` holds each container's environment to the same rule.
The Template Editor, the Workspace, the Template Designer host and OpenView each have a test that
fails on a configuration key, a `version.js` global or a key of an embedded component's
configuration that nothing reads.

## Bring-Up Sequence

```bash
# cedarcli loads the native profile and starts infrastructure, services, and frontends.
cedarcli native start all
cedarcli native status

# Log in
open https://cedar.metadatacenter.orgx    # test1@test.com / test1   (also test2@test.com / test2)

# After confirming a current frontend reactor selection, run every smoke tier:
cedarcli test e2e
```

`cedarcli native start all` starts infrastructure and applications headlessly. Each application
has a PID file and log. Login and smoke remain separate steps.

If frontend inputs have changed or no verified runtime selection exists, use
`cedarcli build frontends` to build, check, redeploy and smoke them. A standalone smoke run does
not establish component freshness; see the [reactor contract](FRONTEND-RUNBOOK.md#the-reactor).

`start` adopts services already listening. Use `cedarcli native restart all` to redeploy running
applications with fresh binaries.

Start waits for infrastructure, then launches and polls applications together. It reports
`ready <name>` for each success; failed launches are removed and reported with the end of their log.
`CEDAR_START_READY_TIMEOUT` bounds the group wait (default 240 seconds), and
`CEDAR_HEALTH_PROBE_TIMEOUT` bounds one probe (default 5 seconds).

A microservice is ready when its admin health check passes. A frontend is ready only when it serves a
page a browser can load, because every development server opens its port before then. Gulp answers
while its own tasks are still writing the files the page names, and Vite answers the index while its
dependency optimizer still holds the modules the page imports. The wait therefore runs
`ops/runtime/frontend_ready.py`, which requests each page and, with it, every same-origin script, module
preload and stylesheet the page names and the modules those scripts import statically. A start or
restart asks each development server on its own port, because the hybrid topology starts the
frontends before the Docker nginx in front of them. `cedarcli build frontends` asks through nginx
instead, at `https://<name>.$CEDAR_HOST` with the certificate verified against
`$CEDAR_CA_HOME/ca.crt`, because its smoke loads every page that way next. `ui-content` is asked on
its own port either way, because native nginx serves `content.$CEDAR_HOST` from the checkout rather
than from the development server. `CEDAR_FRONTEND_READY_REQUEST_TIMEOUT` bounds one request, read in
full (default 10 seconds). A request still waiting on a compiler or an optimizer runs out, and the
next poll asks again. A frontend that answers its root but never serves its page is reported with the
request that failed and left running for inspection, and the start still fails.

A listening service still booting is `starting`; a health probe that exceeds its deadline is `slow`.
Both fail `cedarcli native health`, and smoke waits for them before refusing. A slow dependency can
cause a probe timeout. Terminology health does not fetch BioPortal's catalogue; a remote provider
outage is reported by the affected API requests rather than by CEDAR process readiness.

## The Containerized Stack

Use the [Docker runbook](DOCKER-RUNBOOK.md) for Docker and hybrid operation. Docker owns
separate data volumes but shares host ports with native services; stop the current topology before
changing modes. The supported hybrid is a Docker backend with native frontends.

| Task | Procedure |
| --- | --- |
| Change topology without port collisions | [Prerequisites](DOCKER-RUNBOOK.md#prerequisites) |
| Build images from current Java sources | [Local build](DOCKER-RUNBOOK.md#checked-out-java-source-explicit-local-build) |
| Run native frontends over Docker | [Hybrid operation](DOCKER-RUNBOOK.md#optional-hybrid-native-frontends-through-docker-nginx) |
| Migrate individual stores for diagnostics | [Legacy diagnostic split](DOCKER-RUNBOOK.md#legacy-diagnostic-split-native-servers-against-containerized-infrastructure) |
| Verify the deployment | [Health](DOCKER-RUNBOOK.md#health-gate), [REST](DOCKER-RUNBOOK.md#rest-acceptance-gate), [browser](DOCKER-RUNBOOK.md#browser-acceptance-gate) |
| Stop or return to native | [Stop and preserve data](DOCKER-RUNBOOK.md#stop-restart-and-preserve-data) |

<a id="running-the-native-frontends-against-the-containerized-backend"></a>
<a id="legacy-diagnostic-split-native-servers-against-containerized-infrastructure"></a>
<a id="the-local-terminology-store-and-the-two-levers-that-govern-it"></a>
<a id="building-an-image-against-your-own-code"></a>

Terminology catalog, index and routing configuration is defined in
[Serving the Store](TERMINOLOGY-RUNBOOK.md#serving-the-store). Docker passes these settings as
`terminologyStore.*` JVM properties through `CEDAR_JAVA_OPTS`; setting environment variables
inside a container without that mapping has no effect. Recreate the service after configuration
changes and confirm its startup log. Do not infer the active store from a healthy port.

## The Controller: `cedarcli native`

Manages the 11 microservices and seven frontends as
background processes: non-restarting submitted `launchd` jobs on macOS and `nohup` children on other
systems. Each logs to `$CEDAR_HOME/log/`, with its PID tracked in `$CEDAR_HOME/log/run/`. The
controller resolves `JAVA_HOME` to a JDK 17 and refuses to start anything on another JDK, puts
`/opt/homebrew/bin` on `PATH` (for `node`/`ng`), and sources the profile itself, so it is safe to run
standalone.

`cedarcli native` is the interface. `ops/runtime/cedar-services.sh` is the controller behind it, and
`NativeWorker` calls that script for every verb below. Reach for the script directly only for the
one case the CLI does not cover, noted after the table.

Native start, stop and restart acquire the same local-stack lock as frontend deployment,
whole-stack smoke and UI capture. A conflicting operation reports the holder's PID and waits
before changing services. This includes infrastructure and Keycloak commands; aggregate start
and stop retain ownership across their infrastructure and application phases. Reactor calls
are reentrant, so deployment can restart services while already holding the lock. Status, health,
watch and logs remain available without waiting. Direct controller scripts do not acquire this
CLI lock; use `cedarcli` for lifecycle operations.

The main browser applications run side by side: `ui-main` is the monolith on 4200,
`ui-workspace` is the extracted Workspace preview on 4201, and `ui-designer` is the extracted
Template Designer preview on 4202. Starting the previews does not change nginx routing or production
traffic. Start the migration comparison set with `cedarcli native start frontend main`, then
`workspace` and `designer`.

Native development must not cache frontend responses: the Gulp and Angular development servers use
stable filenames while their bytes change underneath them. Install the canonical no-store proxy
policy after changing or recreating the local nginx configuration:

```bash
bash $CEDAR_HOME/cedar-development/ops/runtime/install-local-frontend-cache-policy.sh
```

The three AngularJS applications also give each development page load a fresh RequireJS cache key,
so a copied or incomplete proxy configuration cannot silently reuse an old module. Server payloads
use their Git source commit in that key; `CEDAR_VERSION_MODIFIER` remains the explicit discriminator
for two environment-specific payloads built from the same commit. It is not needed merely to make a
new source revision visible.

The remaining four are Angular applications, each run with `ng serve` from its
`cedar-<name>[-src]` source dir (see `fe_dir()`): `ui-openview` (4220), `ui-content` (4240),
`ui-monitoring` (4300) and `ui-bridging` (4340). Every frontend is named `ui-*`, which keeps
`ui-openview` apart from the
`openview` microservice and `ui-monitoring` and `ui-bridging` apart from `monitor` and `bridge`. The
prefix marks the category, not the launcher: `ui-main`, `ui-workspace` and `ui-designer` carry it
too, and will keep it when they stop being AngularJS. Frontends have no Dropwizard `/healthcheck`,
so the controller requests their HTTP root: an Angular compiler failure leaves `ng serve` listening
but returning 404 and is therefore `UNHEALTHY`, not green. `cedarcli native start frontends` starts
all seven through this controller, and the
`cedarcli native`, `start frontend` and `stop frontend` subcommands name a frontend without the
prefix — `main`, `workspace`, `openview` — which the controller receives as `ui-<name>`.

Each managed Angular start clears that checkout's ignored `.angular/cache` before compiling and
uses its project-local Angular CLI when installed (`ui-content` retains its host-CLI fallback). This
matters when an ordinary frontend build ran `npm ci` while the old development server was live: the
server may otherwise persist a module graph observed while `node_modules` was being replaced, then
reuse the invalid graph after a restart even though the completed lock install builds correctly.

A start refuses a frontend whose `node_modules` predates its `package-lock.json`, because that
checkout launches with an error naming a missing builder rather than npm, after which the launcher
waits out its whole readiness budget for a process that died at once. A restart makes the same
check before it stops anything. A frontend it would refuse keeps running its previous process, as
does a microservice with no jar or configuration, and the restart reports it and fails. Stopping
it first turned the refusal into an outage. `--refresh-dependencies` installs past the check
instead of handing the command back:

```bash
cedarcli native start --refresh-dependencies frontends
cedarcli native restart --refresh-dependencies all
```

It stays opt-in because `npm ci` reinstalls each checkout from scratch, which takes minutes, and a
start is not where anyone expects to wait for that unless they asked. Reach for it after a release:
a release rewrites every frontend lockfile at once, so all seven refuse together, and the reactor
build that precedes the restart installs into an isolated workspace rather than the checkouts.

```bash
cedarcli native start all             # infra + microservices + frontends
cedarcli native start infra           # or: backends, microservices, frontends
cedarcli native start microservice <name>   # artifact, bridge, group, resource, …
cedarcli native start frontend <name>       # main, workspace, designer, openview, …
cedarcli native stop all              # same shapes as start
cedarcli native restart all           # managed applications; infrastructure stays up
cedarcli native restart microservice repo
cedarcli native restart microservices
cedarcli native restart frontend openview
cedarcli native restart frontends
cedarcli native status                # one-shot table: PID / port / health / binary / error-count
cedarcli native watch                 # auto-refreshing status
cedarcli native logs <name>           # tail -f a service log
cedarcli native health                # per-service health + summary; exit 0 only if all healthy
```

On a server that serves static frontend payloads through nginx, use
`cedarcli native health --group microservices`; the default `all` group also expects frontend
development processes. Verify served pages separately, following the
[production acceptance checks](PROD-DEPLOY-RUNBOOK.md#verify).

`start`, `stop`, and `restart` name one application through `microservice <name>` or
`frontend <name>`, and accept the `microservices` and `frontends` application groups.
For compatibility, restart also accepts a flat list such as `restart repo ui-openview`.
Use `restart all` for all managed applications; infrastructure remains running.

`cedarcli native status` is the preferred whole-host view. It renders one grouped table for the
managed applications and native infrastructure. Managed rows retain every
controller diagnostic — PID ownership, application port and listener state, health, binary
freshness and cumulative log-error count — instead of printing the controller table followed by a
second, less informative port table. The controller exposes the same rows to the CLI through its
internal tab-separated status action; its ordinary `status` output remains convenient for shell
use and gates such as the `STALE` check below.

It recognizes a native service already listening on its port, including one started in a terminal,
and **reports any service whose jar or configuration is not built/present**. An occupied port is not
treated as proof of ownership: if the listener is not the expected CEDAR jar or frontend process in
the expected source directory, start and stop both fail without signalling it. Backend health uses
the Dropwizard admin `/healthcheck` endpoint (200 = healthy, 500 = unhealthy); frontend health
requires a successful response from the served root. That probe stays cheap because status and
`watch` repeat it. The wait after a start asks for the whole page, as
[Bring-Up Sequence](#bring-up-sequence) explains.

Two columns exist so a green table cannot hide a stale one. Each microservice runs a copy of its jar,
which the controller takes from `target/` as the process starts and keeps in
`$CEDAR_HOME/log/run/jars/`. Maven rewrites the jar in `target/` in place, and a JVM whose jar changes
beneath it fails on every class it has not loaded yet, so a service that ran the build itself broke
whenever its repository was built. A build cannot reach the copy. **BINARY** compares when a process
started against when the jar in `target/` was written. `STALE` means a newer build exists than the one
the service runs, so its health says nothing about your latest code, and a restart runs the new build.
`MISSING` means a process answers while no jar for
the configured `CEDAR_VERSION` exists, which is what a version change leaves running until the new
version is built. Both are warned about under the table, and `cedarcli test e2e` refuses to record a
run while either exists, or while a container rather than the controller serves a service, since
nothing then says which commit it runs.

`current` therefore means the process is not older than its jar, which is narrower than it reads. A
jar can itself have been built before its repository's `develop` head, and every row says `current`
while it is, which is how a stack came to be smoke-tested against commits it did not contain.
cedar-parent therefore stamps every jar with the commit it was built from, at
`META-INF/cedar/<artifactId>.git.properties`, and a shaded server jar keeps the stamp of every CEDAR
module it embeds. A server or a library whose stamp names another commit than its repository's
`develop` head is behind, and so is one built without a stamp, which any build with an earlier
cedar-parent leaves. A server is equally behind when its jar predates the head of `cedar-parent`,
which sets the versions it builds against and is stamped nowhere, or when it embeds a build of a Java
library other than that library's latest local build. The check compares the checksums of the
library's classes in both jars. The time compared with `cedar-parent`'s head is when that head
reached this machine, read from the branch's reflog, rather than the commit's own date. A stamp whose
build saw uncommitted changes marks its repository dirty in the record. The summary under the table names any
microservice or library in that position, and `cedarcli test e2e` refuses to record a run while one
exists. A service that is merely warming is treated differently from one that
is wrong: a stack whose every finding is a warming service is given five minutes and polled rather
than refused. The remedy is `cedarcli build java` followed by `cedarcli native
restart`. For the `ui-main` and `ui-workspace` rows the column
asks the equivalent question of the Embeddable Editor, which each of those frontends takes from npm
and a gulp task copies out of `node_modules` into the tree gulp serves. Those two hops are invisible
to git, because the served copy is ignored, so moving the pin without `npm ci`, or running `npm ci`
without `copy:cee`, keeps the previous editor on screen while `package.json`, the lock and the
release ledger all name the new one. In the develop profile, an installed local reactor artifact also counts as current when its
SHA-256 matches the reactor reference, npm records that exact tarball as its source, and both
the installed and served bundle match the tarball byte for byte. This lets local reactor
deployments pass the same smoke gate without publishing packages or changing release pins.
Otherwise, `STALE` means the served bundle is not the one
`package-lock.json` names, and the remedy the footer prints for each stale frontend is a reinstall
and a recopy in its own checkout rather than a restart:

```bash
(cd $CEDAR_HOME/cedar-template-editor && npm ci && npx gulp copy:cee)
(cd $CEDAR_HOME/cedar-workspace && npm ci && npm run copy:cee)
```

The other frontends read `-`: none of them depends on the Embeddable Editor. **PID** shows `~pid` (a leading tilde) only for a
verified CEDAR process listening without this controller's pidfile — for example, one started in a
terminal. `stop` may safely adopt that verified process, so `restart` brings it onto the current
build. On macOS launchd starts a submitted job again when it exits, under a new PID. The controller
follows the process launchd is running for its own job, so a service whose first attempts failed is
still shown as its own. `docker` in the PID and HEALTH columns means the port belongs to Docker; Artifact is also
recognized through its running container because its application port is intentionally private to
`cedarnet`, and its PORT column reads `internal`. These labels do not claim that a container is
healthy: use `cedarcli docker status`, as the table footer says. `!pid` is reserved for a genuinely
foreign listener. Lifecycle commands refuse to touch either Docker's forwarding process or a foreign
owner. Stale pidfiles are likewise ignored unless the live PID still matches the expected service.
For a native deployment, always confirm `status` shows every service `current`, not merely `healthy`,
before trusting a verification gate.

## How Native Processes Are Managed

`cedarcli native start microservices` and `cedarcli native start frontends` delegate to
`cedar-services.sh`.
Applications run in the background; the CLI never opens iTerm or Terminal. Use `cedarcli native
status`, `cedarcli native watch`, `cedarcli native logs <name>`, or `cedarcli native restart
[name...]` instead of keeping a console open for each process.

## Retired caDSR Form Import Service

The next major release no longer runs `cedar-impex-server`. Its upload and status endpoints have
no replacement: `POST /command/import-cadsr-forms` and `GET /command/import-cadsr-forms-status`.
Ports 9008, 9108 and 9208 are unassigned. Before updating an existing native installation, stop it
with the old CLI (`cedarcli native stop microservice impex`); the new CLI no longer manages it.
For Docker, stop and remove the old `server-impex` container before recreating the microservices.
Retain its existing log volume when removing the container. Remove the old ImpEx nginx virtual
host from an existing installation and reload nginx; new configurations do not generate it.
The CA issuance ledger and existing certificates need no destructive cleanup.

`cedar-admin-tool` still exports and restores complete repositories through `ImpexExportAll` and
`ImpexImportAll`. Their `importExport` directories and configuration remain in place, as do the
resource server's JSON/YAML downloads. An artifact whose document is missing from the artifact store
is exported with JSON null as its document, and the export names it and exits non-zero. The import
reads every resource archive before it empties either store, and refuses such an export without
changing anything. `cedar-cadsr-tools` still owns the standalone form translator
and category updater. The [direct importer](https://github.com/metadatacenter/cedar-cadsr-tools/blob/develop/docs/direct-cadsr-import.md)
publishes CDE fields with value constraint bindings. Remove any installed 02:00 caDSR
job calling the retired combined updater before upgrading. Review the connected import
plan separately. Existing caDSR-derived templates, fields and terminology remain usable.

## Port Map

| Service | app | admin | | Service | app | admin |
|---|---|---|---|---|---|---|
| artifact | 9001 | 9101 | | messaging | 9012 | 9112 |
| repo | 9002 | 9102 | | openview | 9013 | 9113 |
| terminology | 9004 | 9104 | | monitor | 9014 | 9114 |
| user | 9005 | 9105 | | bridge | 9015 | 9115 |
| resource | 9007 | 9107 | | frontend (gulp) | 4200 | — |
| — | — | — | | workspace (Angular) | 4201 | — |
| group | 9009 | 9109 | | designer (Node preview) | 4202 | — |
| worker | 9011 | 9111 | | Keycloak | 8080 / 8443 (https) | |

Admin port = app port + 100; health check at `http://127.0.0.1:<admin>/healthcheck`. The same report
is served on the application port at `/healthcheck`, where it requires the `monitorManager` role and
is what the Monitor's cross-service health page reads.

**Read-only Monitor access.** Every Monitor route needs `MONITOR_READ`, which only the
`monitorManager` role grants. The `monitorViewer` super role maps to that role alone, so it gives a
person the Monitor without any administrative role. It is opt-in, one person at a time, held next to
`normal`, never instead of it. To grant it, add the `monitorViewer` realm role to the user in Keycloak,
then run `cedarat userProfile-updateAll-updatePermissions`: CEDAR materializes permissions on the user
record and recomputes them only then. Remove the realm role and run the task again to revoke it. A
Keycloak that predates the role needs the realm role created once, by hand, with that exact name. The
realm imports under `cedar-infra-keycloak` and `os-mirror` already carry it. Read-only still includes
the Log Explorer and the user and resource info pages, so a monitor viewer can read request logs and
user records.

In Docker only the application port is published to the host. Admin connectors bind loopback inside
their container for the Compose health check and are not host-mapped; do not add `9111:9111` (or any
other admin mapping) to the core Compose stack. Native admin connectors likewise bind `127.0.0.1`.

Frontends (HTTP-root health): `ui-main` 4200 under Gulp; `ui-workspace` 4201 and `ui-designer` 4202
under their Node host scripts; `ui-openview` 4220, `ui-content` 4240, `ui-monitoring` 4300 and `ui-bridging` 4340 under
`ng serve`.

## Folder and artifact request addresses

New clients retain the type in every folder and artifact selector: `folders/<uuid>`,
`templates/<uuid>`, `template-elements/<uuid>`, `template-fields/<uuid>` and
`template-instances/<uuid>`. A REST path already includes its collection, so it is
`/templates/<uuid>`; a query or command body uses the whole selector, such as
`folder_id=folders/<uuid>` or `{"@id":"templates/<uuid>","targetFolderId":"folders/<uuid>"}`.
Encode parameter values normally when constructing a URL.

The microservice resolves these selectors against its configured repository base before resource
lookup and authorization. Nginx does not reconstruct an identity. Existing encoded full-IRI
requests remain supported indefinitely, and legacy browser applications keep using them.
Modern frontends, internal HTTP clients and the artifact REST MCP emit the new addresses for
canonical UUID identities. OpenView accepts both link forms for folders and artifacts.

This is an HTTP addressing contract, not a JSON-LD rewrite: document `@id`, `schema:isBasedOn`
and other stored references retain full IRIs. Clients preserve full `.net` and foreign-host
identities until an explicit data migration has changed the stored identity. Do not manufacture
an `.org` identity for a stored `.net` artifact. Users, groups, categories and vocabulary IRIs
are outside this contract. Both request forms use the same permission and revision checks.

## API-Key Credentials and Management Identifiers

An API key has two identifiers with deliberately different jobs. Its `key` is the credential sent
in `Authorization: apiKey <key>` and must be handled as a secret. Its `id` is a stable, non-secret
management handle returned with the key in the user profile. The profile UI and other management
clients regenerate or delete a key through the user server with that handle:

```text
POST   /users/{user_id}/api-keys/{id}/regenerate
DELETE /users/{user_id}/api-keys/{id}
```

`{user_id}` may be `me`, which names the caller. Never substitute the credential for `{id}` or put
it in a URL. URLs are routinely retained in
nginx access logs, browser history, traces and monitoring. New keys receive an independent UUID when
they are created, and regeneration preserves that ID while replacing only the credential. A key
stored before IDs were introduced is exposed with a deterministic `legacy-<sha256>` management ID;
this keeps it addressable without revealing the credential, and the ID is persisted on the next
profile write. Authentication itself is unchanged and still looks up the secret `key` value.

## Artifact Route Ownership

The target architecture assigns artifact document storage, validation, serialization and revisions to
**artifact**, and public artifact operations and access decisions to **resource**, using the existing
Neo4j permission model. **Repo** preserves identifier dereferencing URLs; **openview** preserves
anonymous presentation and open-artifact URLs. Neither adapter should own artifact storage or an
independent read policy. This is a compatibility migration: preserve public hosts and stored IRIs;
no artifact rewrite or search reindex is required.

Repo's four artifact GET routes now delegate to resource, which checks global read permission and
workspace access before asking artifact for the body. Repo authenticates the request, resolves the
existing bare path identifier to its IRI, and forwards the caller's credentials and request identity.
It requests JSON explicitly and preserves the response bytes, status, Content-Type, ETag and Vary.
It does not retry downstream error responses or fall back to Mongo. Resource failures therefore fail closed; an unavailable
resource service yields a sanitized 503. Repo no longer initializes artifact Mongo services. Its
shared authentication infrastructure still uses Neo4j; removing artifact Mongo access does not make
it independent of that infrastructure.

**Compatibility changes for repo:** an identifier absent from the workspace now receives resource's
404 instead of repo's former 500; error bodies follow resource's contract. An authenticated denial
remains 403. ETag and Vary are now forwarded. The external routes remain JSON-only and keep their
bare-identifier convention. Resource host and HTTP port must be present in repo's environment.

**Deployment boundary:** artifact business routes require `X-CEDAR-Artifact-Service-Key` in addition
to the existing end-user Authorization header. A user API key alone cannot read, list, create,
update or delete a document, even at the direct application port. Resource owns user authorization;
worker's trusted jobs use the same internal credential and retain their existing user/admin request
contexts. The shared client sends the configured key only to the configured artifact origin, refuses
redirects, preserves request identity and conditional-write headers, and never takes the key from an
incoming HTTP request. Index/readiness, operational reports and static API documentation retain
their existing access rules. Every other registered Jersey resource requires the service key.

The credential is shared by the trusted resource and worker services; it does not distinguish them,
grant either one a new user role, or encrypt HTTP. Keep artifact on the private backend network and
use a protected transport across untrusted networks.

OpenView's four artifact reads and its folder listing proxy to resource's JSON-only anonymous
endpoints: GET /open/templates/{id}, /open/template-elements/{id}, /open/template-fields/{id},
/open/template-instances/{id} and /open/folders/{id}. Both bare identifiers and encoded full IRIs
resolve to the same artifact or folder. Resource alone checks explicit or inherited openness; owner
credentials and workspace grants cannot broaden these anonymous reads. The shared anonymous context never resolves supplied
credentials. OpenView sends no Authorization, cookies or service key downstream, follows no
redirects, and returns resource's status and JSON without a Mongo fallback. Both hops use no-store
because openness can change without changing the document revision. The ordinary resource routes
still require authentication.

After proving openness, resource reads artifact using the configured internal service key and its
existing backend administrator identity; it never uses the anonymous HTTP caller's credentials.
OpenView receives only resource host/port and no artifact service credential. Its artifact Mongo
initialization and document-operation dependency are removed, and no OpenView route reads the
workspace graph, and OpenView builds no user-summary cache. It keeps the Neo4j user service, because
the shared insight and server-report routes it serves, which the monitor relays, authorize their
caller through it. It retains the estate's user-details Mongo configuration.

OpenView stays as a relay. Its routes keep the links already published under its host resolving,
while the resource server's `/open` routes are the canonical anonymous reads that a new client
calls.

The folder listing forwards only the parameters its route declares (`resource_types`, `version`,
`publication_status`, `sort`, `limit` and `offset`), never the caller's raw query, and refuses
`page`, `pageSize` and `page_size` before relaying, as every paging route does. Resource builds
the listing's `paging` links from its own URL, so on a 200 OpenView moves each link onto its own
request path and keeps the normalized query resource wrote. Every other answer, refusals included,
is relayed byte for byte.

Deploy the changed config/shared libraries and resource first, verify the new /open reads, then
redeploy OpenView. An OpenView that relays folders answers 404 for every folder against a resource
server without `/open/folders`. Existing public OpenView URLs and successful JSON bodies remain
unchanged.
Errors use resource's common error response; identifiers in those errors are resolved IRIs, and
an unavailable resource hop returns a sanitized 503. Rolling OpenView
back requires its old configuration and document-store connectivity; no stored artifacts need
restoring.

Monitor's `GET /resources/counts` obtains its four `mongo` totals through resource's
`GET /monitor/artifact-counts`, which calls the same path on artifact. Both downstream endpoints
require the caller's `MONITOR_READ` permission; resource preserves that identity and adds the
internal service key. Artifact counts the actual collections, including graphless records. Monitor
never receives the service key and no longer initializes an artifact Mongo client or document
services. Its graph, search, Keycloak and logging reports retain their existing responsibilities;
operational health probes still contact artifact directly. Failed, redirected or malformed count
responses produce a sanitized 503, never zeros or a partial successful report. The existing report
JSON shape is unchanged. The four collection counts are sequential, not an atomic snapshot.

Build the changed shared libraries and artifact, resource and monitor. Restart artifact and resource
before monitor so both count endpoints exist, then verify the Counts page as a monitor-authorized
user. No data migration is needed. Rolling monitor back requires its former document-store
connectivity.

A local warm-loopback measurement on 2026-09-09 alternated 25 reads through each path after five
warmup pairs. Resource's anonymous endpoint measured median 25.18 ms / p95 34.88 ms; OpenView measured
median 33.92 ms / p95 47.47 ms, adding about 8.7 ms at the median on this workstation. All response
bodies matched and the temporary open field was deleted. This is a local hop measurement, not a
production latency bound; repeat on the deployed topology.

Bridge's DOI workflow reads both the source artifact and the DataCite template through resource,
and sends instance validation through resource's existing validation endpoint. These calls preserve
the incoming Authorization and request identity headers; validation does not select a stored user
API key. Resource denials and missing documents stop the workflow before DOI minting, and a failed
HTTP response is never interpreted as an artifact or validation verdict. Bridge still checks DOI
eligibility (edit capability, openness and template publication). It needs resource host/port but no
artifact host/port, and must not receive artifact's internal caller credential. Build config
before bridge, redeploy bridge, and run the smoke tiers; the backend-free bridge suite also checks
these routes against a resource HTTP stub without contacting DataCite. Before rollout, verify that
the configured DataCite template is present in the workspace graph and readable by DOI users: a
Mongo-only template or one they cannot read now produces a 404 or 403 instead of bypassing the ACL.

The internal HTTP callers are resource's CRUD, validation, annotation, copy and durable deletion
completion paths, plus the shared inclusion-subgraph, extraction and instance-clone code used by
resource/worker jobs. Bridge, repo and OpenView call resource and receive no artifact service key. Configuration
startup fails when artifact, resource or worker lacks a valid key; an invalid previous key also stops
artifact startup. No permissive fallback is available.

### Deploying and Rotating the Artifact Service Key

Use `cedarcli env artifact-key init` once per environment. It generates a random 256-bit key in
`$CEDAR_HOME/.cedar/secrets/artifact-service.sh`, with file mode 0600, and never displays its value.
Running init again leaves it unchanged. On the native production application host, use
`cedarcli prod provision-artifact-key`: it performs the same initialization with server-profile checks
and prints the local deployment steps. For the single application-host layout, no copying is needed:
all three services read this installation's file through the launcher on their next start. See the
[production provisioning steps](PROD-DEPLOY-RUNBOOK.md#provision-the-artifact-service-key-before-the-backend-deployment).
Both native and Docker profiles source this installation-local
file. For a deployment spanning hosts, securely distribute the same file to each backend host, or
inject the variables through the deployment's secret manager; do not independently generate a key
on every host. Keep production and development keys separate. The variables are
`CEDAR_ARTIFACT_SERVICE_API_KEY` (artifact, resource and worker only) and
`CEDAR_ARTIFACT_SERVICE_PREVIOUS_API_KEY` (artifact only, optional). Compose passes them only to those
containers; the native launcher removes them before starting unrelated services and frontends.
Configuration/environment reports mask their values. Never bake them into an image,
commit them, or expose them through frontend configuration.

**First deployment order matters:** provision the key everywhere, deploy the bridge migration so it
uses resource, then deploy the upgraded resource and worker callers with the key, and only then
upgrade artifact to enforce it. The prior artifact accepts the extra header, so callers can be
upgraded first. Turning on enforcement before upgrading every caller causes 401s for ordinary reads,
writes, validation and jobs. External scripts which directly call artifact must move through resource;
only deliberately trusted internal tooling may receive this key. No database migration or reindex is
needed. Verify user provenance, resource/repo reads, validation, copy/versioning and jobs, and run
`cedarcli test e2e`; its internal contract probes use the service key, while explicit direct-port
checks omit it and prove ordinary users cannot access any of the four document families.

**Rotation:** run `cedarcli env artifact-key rotate`, securely distribute the resulting current and
previous values, and restart artifact first so it accepts both. Then restart resource and worker so
they send the new key. Verify the callers and smoke suite before `cedarcli env artifact-key retire`,
distribute that state and restart artifact again to stop accepting the old key. A second rotation is
refused while a previous key is retained, so an unfinished rollout cannot silently lose its overlap.
Use `cedarcli native restart microservice <service>` for native deployments; containers must be recreated with the
updated environment. Rotation does not change end-user API keys or login tokens. The previous key
must be retained until every caller has switched, including workers processing queued jobs.

**Rollback:** leave the credentials provisioned. If callers must revert to versions that omit the
header, roll artifact back first or those callers will fail. Returning to an unenforced artifact
restores the earlier trust gap and requires the existing private-network containment. A rollback
requires no database restoration.

For the repo rollout, build the config library before the repo server, redeploy repo, and run the
whole-stack smoke tiers. Also compare repo and resource reads for all four artifact types using an
owner and another user: permitted bodies and ETags must match, private reads must remain denied,
and missing identifiers and downstream outages must not produce successful reads. Keep the previous
repo jar available for rollback; no database rollback accompanies this routing change. Existing
identifier hosts must remain resolvable even if their service processes are eventually retired.

## Artifact and Folder Permissions

Authorization for artifacts and folders uses three cumulative roles. Viewer permits reading a
resource and listing a folder. Editor adds content and metadata updates, creation and copying within
a folder, and deletion. Manager adds grant management, movement and OpenView management. Ownership
is recorded separately; an owner has every Manager capability and alone may transfer ownership.
Every endpoint checks the capability required for its operation rather than treating a generic
write test as authority to perform every mutation.

Resource grants are read and written under the canonical `VIEWER_ROLE`, `EDITOR_ROLE` and `MANAGER_ROLE`
relationship types (and category grants under `VIEWER_ROLE`, `CLASSIFIER_ROLE`, `EDITOR_ROLE` and
`MANAGER_ROLE`), including when a new draft propagates sharing from its published predecessor.
The search index reads and writes cumulative `viewer`, `editor` and `manager` keys. Legacy
`CANREAD`, `CANWRITE`, `CANATTACHCATEGORY` and `CANWRITECATEGORY` relationships and legacy search-index
`read`/`write` keys were migrated on staging and production on 2026-12-09 and their compatibility
readers have been retired. Newly written grants to the built-in
**Everyone** group are restricted to Viewer; legacy Everyone-write data remains readable so an
upgrade cannot silently remove existing access.

Permission request and response objects use only `role`, with the values `viewer`, `editor` and
`manager`. The REST API does not accept the old `permission` property or its `read` and `write`
values; compatibility with those concepts ends at the Neo4j relationship boundary. Resource
summaries expose `role`, `owner` and a `capabilities` array. `role` is the strongest Viewer, Editor
or Manager grant that applies; it does not report Manager merely because the user owns the resource.
`owner` records ownership separately,
and `capabilities` combines the authority supplied by both. The array is specific to the resource
type: for example, an artifact never reports `listFolderContents`, `createInFolder` or
`copyIntoFolder`. A separate `availableActions` array reports operations that are currently possible
after resource type and state are considered, including `copyResource`, `publish`, `createDraft`,
`populate`, `enableOpenView` and `disableOpenView`. Current CEDAR frontends consume these
two arrays.

The former `currentUserRole` and flat `can...` response fields are not part of the REST contract.
Clients use `role`, `owner`, `capabilities` and `availableActions`; in particular, use
`updateResource` for content editing and `manageGrants` for re-sharing.

ACL replacement never changes ownership. Transfer it with:

```text
POST /command/transfer-resource-ownership
If-Match: "<ACL revision>"

{"@id":"<artifact-or-folder-id>","newOwnerId":"<user-id>"}
```

Only the current owner may call this command, and the new owner must be a different existing user.
The operation atomically replaces the `OWNS` relationship, removes any direct role grant held by the
new owner on that resource, and advances the ACL revision. It does not change grants inherited by
either user from groups, **Everyone**, or containing folders. A missing `If-Match` answers 428 and a
stale ACL revision answers 412.

The main conformance gates are `ResourcePermissionModelTest`,
`WorkspacePermissionIntegrationTest`, `WorkspacePermissionInheritanceIntegrationTest`,
`ArtifactPermissionLevelMatrixTest`, `FolderPermissionLevelMatrixTest`, and
`SharingRoundTripTest`. The two workspace suites run in
`cedar-microservice-libraries/cedar-library-integration-tests`. Together they exercise the resource/role/capability/action matrix, direct
user and group grants, folder inheritance and precedence, the **Everyone** restriction, REST
authorization for all artifact types and folders, and ownership-transfer authority and concurrency.

## Authenticated User Rate Limits

Every authenticated request through `CedarMicroserviceResource.buildRequestContext` checks a user
quota after resolving its credential and before entering business logic. The shared Jersey feature
assigns GET, HEAD and OPTIONS to `reads`, and all other methods to `writes`; POST searches therefore
use the write allowance in this first policy. The user total and operation bucket are checked and
charged together atomically. Multiple API keys and refreshed browser tokens for one user share the
same quota across services. Rebuilding a context within the same HTTP request does not charge twice.
Anonymous handlers retain their existing behavior and do not spend an authenticated user quota.

Defaults live in the packaged `cedar-config-library` resource `cedar-main.yml`. Production may set
these variables in `$CEDAR_HOME/set-env-internal.sh`; the template there documents them. The CLI
loads the selected profile. Restart affected microservices to pick up an environment change; a YAML
or Java change also needs rebuilding the config library and consuming services first.

| Variable suffix (after `CEDAR_RATE_LIMIT_`) | Default | Meaning |
|---|---|---|
| `MODE` | `observe` | `off` makes no quota Redis calls; `observe` measures but allows; `enforce` rejects exhausted quotas |
| `TOTAL_PER_MINUTE`, `TOTAL_BURST` | `720`, `40` | Aggregate allowance across read and write requests |
| `READS_PER_MINUTE`, `READS_BURST` | `600`, `30` | Read allowance |
| `WRITES_PER_MINUTE`, `WRITES_BURST` | `120`, `10` | Write allowance |
| `TOTAL_FAILURE_MODE`, `READS_FAILURE_MODE` | `open`, `open` | Allow when Redis cannot check the quota |
| `WRITES_FAILURE_MODE` | `closed` | Reject admission with 503 when Redis cannot check the quota in enforcement mode |
| `REDIS_TIMEOUT_MS` | `100` | Socket/connect timeout and bounded pool-wait timeout, each; these are not one end-to-end deadline |
| `REDIS_PREFIX` | `CEDAR-RATE-LIMIT` | Usage-key namespace; keep identical on participating services |

Rates are refill rates; burst is the full token-bucket capacity, including the first request.
The shipped values are observation starting points, not a measured production capacity commitment.
A Redis failure uses the stricter of the total and selected operation failure policies. Observation
always allows, including during a Redis failure. Enforced exhaustion returns 429 with `Retry-After`,
`Cache-Control: no-store`, and the common `CedarError` JSON envelope. `errorKey` is
`rateLimitExceeded`, with `policy` and `retryAfterSeconds` in `parameters`. Failure to check a
closed policy returns 503 with `errorKey: rateLimitUnavailable` and the same envelope. Cross-origin clients may read `Retry-After`. Neither response requests token refresh or
automatic mutation retries; the existing editor error paths retain edits and re-enable saving.

Usage lives in the existing persistent Redis database under
`CEDAR-RATE-LIMIT:{sha256(user-id)}:<mode>:<policy>`. Redis time drives refill, the two buckets use
one Lua operation, and idle keys expire only after their allowance would be full. No API keys or
bearer tokens are stored. Observation and enforcement use separate buckets, so a rolling mode
change cannot spend the other mode's allowance. This namespace does not isolate Redis outages:
failed RDB persistence can block quota writes just as it blocks queue writes. Never clear work
queues to reset quotas. No Redis server upgrade or nginx change is required.

The artifact server marks a request internal only after its existing service-key authentication
succeeds. Those downstream reads/writes do not spend the user quota again, including worker
reindex reads. Supplying that header to another server does not grant an exemption. Other calls
forwarding ordinary user credentials, such as monitor fan-out, count at each authenticated HTTP
boundary. There is no blanket administrator bypass. User-specific tiers, anonymous-client limits,
job-admission limits and worker throughput limits are not part of this first implementation.

Metrics are per service and policy, with no per-user metric labels and no extra app-log queue
messages. On the loopback admin connector, inspect:

```bash
curl -fsS http://127.0.0.1:9107/metrics |
  jq '.meters | with_entries(select(.key | startswith("cedar.rateLimits.")))'
```

`allowed`, `wouldReject`, `rejected`, `unavailable`, `failedOpen`, and `failedClosed` expose counts
and rates. `internal` counts trusted downstream exemptions. These meters reset on process restart;
Redis allowances are shared and survive a service restart. Inspect all participating services,
including errors, before enabling enforcement. No new app-log event is emitted per quota decision.
The normal backend-free suites select `MODE=off`; dedicated tests use an isolated embedded Redis.

## Bounding Outbound Calls

Every call a CEDAR service makes to something else is bounded by three timeouts and runs in a
connection pool, and which three depends on what kind of call it is. `HttpTimeouts` in
`cedar-server-rest-library` holds the three kinds:

| Class | Which calls | Connect | Lease | Response | Pool (per route / total) |
|---|---|---|---|---|---|
| `INTERACTIVE` | One CEDAR service reaching the next while a user waits | 1 s | 1 s | 20 s | 100 / 200 |
| `BATCH` | A job nobody waits on: an import, a reindex, a bulk clone | 3 s | 5 s | 120 s | 10 / 20 |
| `EXTERNAL` | A registry CEDAR does not operate | 5 s | 2 s | 20 s | 20 / 40 |

The lease timeout is the wait for a connection out of the pool, and it is consulted before the other
two, so a saturated dependency can hold a worker thread for the lease on top of the connect and
response bounds. A pool per class is what stops a bulk job holding every connection an interactive
request needs.

Whether a proxied call is external follows from whether it carries a `CedarRequestContext`. A hop to
another CEDAR service forwards the caller's identity and correlation headers, so it has one; a call
to an outside registry has nobody to forward and takes a plain header map instead. The `ProxyUtil`
overloads without a context are therefore bounded by the external class.

Three clients sit outside these classes on purpose. DataCite uses `java.net.http.HttpClient` with
its own `dataCite.connectTimeout` and `requestTimeout`. BioPortal keeps its own connect and response
timeouts from `terminology.bioPortal`, which are longer than any shared value should be, while
taking the external class's pool, lease and retry policy. OpenSearch uses its own `opensearch:`
settings: 30 connections total and per host, with a one-second lease timeout, one-second connect
timeout and thirty-second socket timeout. Its single configured host can use the full bounded
pool; a smaller per-host cap leaves capacity unavailable during concurrent indexing.

Defaults live in the packaged `cedar-config-library` resource `cedar-main.yml` under `http:`, and
every value has an environment variable. Production may set these in
`$CEDAR_HOME/set-env-internal.sh`. Restart affected microservices to pick up an environment change;
a YAML or Java change also needs rebuilding the config library and consuming services first.

| Variable suffix (after `CEDAR_HTTP_`) | Default | Meaning |
|---|---|---|
| `INTERACTIVE_CONNECT_MS`, `INTERACTIVE_LEASE_MS`, `INTERACTIVE_RESPONSE_MS` | `1000`, `1000`, `20000` | The three bounds on a hop to the next CEDAR service |
| `INTERACTIVE_MAX_PER_ROUTE`, `INTERACTIVE_MAX_TOTAL` | `100`, `200` | That class's pool |
| `BATCH_CONNECT_MS`, `BATCH_LEASE_MS`, `BATCH_RESPONSE_MS` | `3000`, `5000`, `120000` | The three bounds on a call nobody waits on |
| `BATCH_MAX_PER_ROUTE`, `BATCH_MAX_TOTAL` | `10`, `20` | That class's pool |
| `EXTERNAL_CONNECT_MS`, `EXTERNAL_LEASE_MS`, `EXTERNAL_RESPONSE_MS` | `5000`, `2000`, `20000` | The three bounds on a call that leaves the estate |
| `EXTERNAL_MAX_PER_ROUTE`, `EXTERNAL_MAX_TOTAL` | `20`, `40` | That class's pool |
| `ARTIFACT_RESPONSE_MS` | `20000` | The interactive artifact hop's response timeout; batch artifact calls retain the batch class timeout |
| `AUTHORITIES_RESPONSE_MS` | `20000` | The external registries' own response timeout, overriding the external class |

A hop or a registry can override only the connect and response timeouts, which are set on each
request. The lease timeout and the pool belong to the class, so a per-hop value for either would
mean a pool per hop; a hop that genuinely needs its own pool belongs in its own class.

### What Is Retried, and What Is Not

A response is never repeated, whatever its status. A 503 is a real answer, so the dependency read
the request and may have acted on it. A response timeout is the same case: the request arrived, and
the server may still be working on it.

Only a failure that proves nothing was answered is repeated, once. For a GET, HEAD, OPTIONS or TRACE
that is the end of it. A PUT or DELETE repeats only while carrying an `If-Match`, which makes the
repeat conditional on the state the first attempt expected; without one, nothing rules out a server
that read the request, did the work and died before writing. A POST has no deduplication key and
never repeats.

A lease timeout is not treated as answerless even though nothing was answered. It means the pool is
saturated, so an immediate repeat queues against the same full pool and doubles the wait a call site
was promised. Repeating it wants a request deadline to come out of, and there is none.

<a id="the-registries-that-stop-answering"></a>

### External Registry Outages

Each external authority in the bridge server sits behind its own `AuthorityCircuitBreaker`. A
registry that is down does not refuse a connection; it accepts one and never replies, so every
request spends the whole response timeout and holds a worker thread for it. After five answerless
calls in a row that authority is not asked again for thirty seconds, and the route answers 503 with
`Retry-After` — the same answer PFAS gives while its own registry is still loading. One request is
then let through to look; if it fails the wait starts again. A registry that answers, including one
answering 500, is never cut off, and the other six authorities are unaffected. A failure in the
bridge itself, such as a request it cannot build or a RePORTER offset it refuses, neither counts
toward the five nor resets the count, and as the probe it leaves the breaker half-open for the next
request. An identifier that cannot be a DOI or an RRID is answered "not found" without asking the
registry.

Nothing guards a call to another CEDAR service. The artifact server is not optional, so a breaker in
front of it would turn a timeout followed by 503 into an immediate 503 and nothing else, and it
would open during a rolling restart.

### Diagnosing BioPortal Property Responses and Proxy Metadata

BioPortal may add entries to a property's `links`, such as `submission`. Nested reads in
`BpPropertyDeserializer` and `BpTreeNodeDeserializer` use the invoking `DeserializationContext`:
the tolerant upstream read must stay tolerant even when its token stream was created by the strict
mapper. A strict read still rejects unknown nested fields. `BioPortalJsonToleranceTest` exercises
both policies with opposite parser codecs; `FakeBioPortal` includes the extra link in every
property so the HTTP suites cover search, property lists and property children.

The 2026-12-03 staging check found `/bioportal/property-search?q=title` and
`/bioportal/ontologies/RO/properties` returning nginx's static `{"error":"Bad Gateway","code":502}`
with an ETag. The local application returned its structured CEDAR error instead. Every CEDAR vhost
answers a 502 with `/errors/502.json`, and the global include on both hosts,
`/etc/nginx/sites-enabled/cedar-global-settings.inc.conf`, set `proxy_intercept_errors on`, so that
body replaced a 502 the service sent. The versioned includes, in the Docker image and under
`os-mirror`, already set it `off`. On 2026-12-07 the include on staging and on production was
changed to `off` by hand and nginx reloaded, with the previous file kept as
`/root/cedar-global-settings.inc.conf.bak-20261207`. No vhost sets the directive again. A live
upstream 502 now keeps its body. Both hosts are provisioned by Puppet. If Puppet manages that
include, the change belongs in the Puppet configuration, or the next run sets it back to `on`.

The same check found HTTP `apiDocs` links on staging's terminology, user, repo and artifact roots,
and HTTPS links on resource and monitor. Local loopback requests supplying `X-Forwarded-Proto:
https` reproduce the split: only resource and monitor configure `useForwardedHeaders: true` on
their application connector. `CedarMicroserviceIndexResource` uses the request's base URI, so this
is a connector-trust difference, not evidence of different nginx forwarding rules. Before enabling
it elsewhere, verify the trusted proxy overwrites forwarded headers and application ports remain
private, as the deployment runbook requires. The investigation made no proxy or connector changes.

### Where the Durations Are Recorded

Every server's `config.yml` configures `server.requestLog` with a file appender whose format ends in
`%D`, the elapsed milliseconds, so access lines land in `$CEDAR_HOME/log/<server>/access.log`
carrying the time each request took. Before this, the default format recorded no duration, which is
why every timeout above was arithmetic against nginx's 180-second `proxy_read_timeout` rather than a
measured p99. A week of these logs is what a chosen response timeout can come from; the artifact
server's is the one most likely to be wrong, since a large instance write with validation is the
plausible outlier.

### When a Graph Update Does Not Commit

An artifact update writes two stores in sequence: the artifact document, then the graph. When the
second write fails the first has to be undone, and that compensation is durable rather than best
effort. Before the graph update is attempted, `ArtifactRestoreCompletionService` records in Neo4j
what putting the artifact back would take. Preparation, graph completion and restoration share a
per-artifact `CedarArtifactRestoreLock` node that survives deletion of a job. The graph update removes
the job in the same Neo4j transaction as its update. Both the request's restore and the relay take that lock
before sending the conditional PUT, so a fetched job cannot undo a committed graph update or race
an update still in progress. The worker persists `restoreStarted` before sending HTTP; once it has
started restoring, the original graph write is refused even if the HTTP result is uncertain. If the
graph transaction rolls back, the record remains available.

A newer write may supersede an earlier pending job. The oldest pre-image is retained while the
conditional ETag advances; a `CedarArtifactRestoreOutcome` receipt records what happened to the
previous job. The graph API returns an explicit outcome: a superseded write receives `200` without
projecting stale fields or restoring the document; a completed or uncertain restore never receives
that success. Edit, publish and DOI write paths observe the same distinction. The originating
request retires its receipt after observing it, while unfinished compensation remains durable.
Late relay completion does not create a receipt for a finished request; startup removes receipts
older than a day left by interrupted requests. Missing evidence is a failure, not a presumed success.
The relay starts after thirty seconds and retries with a five-second delay between passes, parking
a job after sixty failed attempts or a permanent client error. HTTP duration and other pending jobs
can make this longer than five minutes.

Records created before this transaction protocol have no reliable graph-completion evidence. Startup
parks them with `parkedReason: Legacy job: graph completion is unknown`; they are never replayed
automatically. Inspect the graph and artifact together before repairing or removing such a record.
New writes to an artifact with a legacy record retain that record and log that their compensation
could not be recorded. Deploy the resource server with the matching workspace-operations library;
the graph completion and relay must use the same transaction protocol.

Every restore carries `If-Match` on the ETag of the replacement it is undoing, so repeating one is
safe: a restore that already succeeded, or a document another writer has since changed, answers 412,
and the relay stops rather than overwriting newer content. A parked job stays in the outbox, because
an artifact that could not be put back is one the two stores still disagree about and someone has to
be able to find it. `CedarArtifactRestoreOutbox` nodes are those records.

### When a Graph Write Waits for a Lock

Neo4j lets a transaction wait for a lock without limit unless `db.lock.acquisition.timeout` is set.
With the setting at 30 seconds, a transaction that has waited that long fails with
`Neo.TransientError.Transaction.LockAcquisitionTimeout`. The driver retries a managed transaction
on a transient error for thirty seconds counted from its first failure, and it does not retry an
explicit transaction. A save's graph update is managed. A projection's turn at the lifecycle lock
is explicit, so a turn that cannot take the lock fails its callers and their jobs stay for the
relay.

The workstation's `$CEDAR_NEO4J_HOME/conf/neo4j.conf` and the `cedar-infra-neo4j` image carry the
setting, and so do staging and production, where the [production runbook](PROD-DEPLOY-RUNBOOK.md#neo4j-lock-acquisition-limit)
gives the step. The Community edition reads the setting at start, so a change takes a restart of
Neo4j. Check a running server with:

```cypher
SHOW SETTINGS YIELD name, value WHERE name = 'db.lock.acquisition.timeout' RETURN name, value
```

Measured on the workstation on 2026-11-10, with another transaction holding the lifecycle lock:

| Lock held for | Waiting write | Result |
| --- | --- | --- |
| 50 s | Explicit transaction | Failed after 30 s |
| 45 s | Statement through `cypher-shell` | Succeeded after 44 s, on its retry |
| 100 s | Statement through `cypher-shell` | Failed after 61 s, after one retry |
| 45 s | Template save through nginx | 500 after 44 s, with the document put back and the write without effect |
| 100 s | Template save through nginx | 500 after 90 s |

The save behind the 45-second hold failed on the restore relay's deadline and not on the limit.
The relay puts a document back when its graph update has not committed after thirty seconds, as
[When a Graph Update Does Not Commit](#when-a-graph-update-does-not-commit) describes. After each
hold the next save succeeded and the artifact held that save's content. The limit changes one
thing: a request thread waiting on a lock ends within a minute and a half, where it used to wait
for as long as the lock was held.

The save behind the 100-second hold was first measured behind the workstation's nginx as it then
was, and got nginx's 504 at 60 seconds. That nginx lacked the three timeouts the Docker image's
configuration carries. The workstation's `config-cedar-global.inc.conf` has had
`proxy_connect_timeout 10s`, `proxy_read_timeout 180s` and `proxy_send_timeout 180s` since, and
the table's figure is from after that change. No command installs that file, so a new workstation
copies the three lines from `cedar-docker-build/cedar-infra-nginx/config/config-cedar-global.inc.conf`.

Whether the limit would have ended the wait seen during the 2026-11-10 soak is not established.
That transaction was in the wait loop that checks the limit. Terminating it did not end it, and the
same loop checks for termination.

### Proxy Upstream Idle Connections

The managed Dropwizard connectors close idle HTTP connections after 30 seconds. Each backend
upstream in the native macOS nginx mirror and Docker nginx configuration keeps up to 32 connections,
but expires an idle cached connection after 15 seconds (`keepalive_timeout 15s`). This is the
upstream cache timeout, not the client keepalive timeout or the 180-second response-read timeout.
Active long-running requests keep their existing response deadline.

NGINX 1.29.7 and later enable upstream connection caching by default. Leaving its 60-second idle
cache lifetime above Jetty's 30 seconds can race a backend close: nginx sends a POST on the old
connection and receives EOF before response headers, producing 502 without resource dispatch.
Do not retry a potentially mutating POST to conceal that race. The shorter cache lifetime preserves
reuse during active traffic and retires the connection before the backend's close boundary.
See the [NGINX upstream documentation](https://nginx.org/en/docs/http/ngx_http_upstream_module.html#keepalive_timeout).

Existing native installations must add the two directives from the matching
`os-mirror/development-macos/opt/homebrew/etc/nginx/cedar/domains/server-*.inc.conf` upstream blocks
to their installed backend blocks, then run `sudo nginx -t` and `sudo nginx -s reload`.
No CLI command currently installs or reloads these files. Preserve local hostnames, TLS paths and
other settings. Run `python3 -m unittest discover -s ops/tests -p test_nginx_upstream_idle.py`
for the isolated real-nginx regression: active requests share a backend connection; a request after
16 idle seconds must open a fresh one while the original backend's 30-second timer has not expired.
The fixture binds loopback ephemeral ports and changes no running nginx configuration.

### Graph Transaction Time Limits

Every graph transaction a backend service opens carries a time limit, which Neo4j enforces. The
limits are in `GraphTransactionTimeouts` in `cedar-workspace-operations-library`:

| Transactions | Limit |
| --- | --- |
| Every query a proxy runs, through the helpers in `AbstractNeo4JProxy`, and every transaction of the outboxes, their relays and the version projection | 30 seconds |
| A transaction that holds a lock on its own job while it calls another service: the restore relay's put-back and the create-cleanup relay's delete | 60 seconds |
| The worker's read of every resource a group can see, during a permission recalculation, and the schema statements a service runs at start-up | 10 minutes |

The 30 seconds equal the restore relay's deadline, after which a save whose graph update has not
committed is put back. Production's query log set the rest. From February to November 2026 no write
took longer than 1.2 seconds, and no read longer than 26 seconds apart from two searches and the
worker's read, which took 49 seconds. The outboxes' and the version projection's transactions each
read or write a few nodes found through unique constraints, and finish in milliseconds. The 60
seconds exceed the longest response a call to another CEDAR service waits for, 20 seconds by default,
so the limit cannot end the transaction while its call is still out.

A transaction that calls another service is an explicit transaction rather than a transaction
function. The driver runs a transaction function again after a transient failure to commit, and the
call with it. Once the restore relay has marked a put-back as started, the next pass settles a
put-back whose outcome failed to commit.

A transaction that reaches its limit fails with
`Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration`. That is a client error, so
the driver does not retry it, and the request fails with a 500. The resource server logs `Cypher
query exceeded its transaction time limit` with the query's parameter names. On Neo4j 5.26.32 a
query ended within 1.2 seconds of a 300-millisecond limit.

Two query shapes keep the permission checks behind search within the limit. Production's measurements
set both, as of 2026-11-23: a typical user's groups reach about 112,000 of the store's 310,000
resources.

- **A check on a single resource walks up from it.** The queries that test candidate resources one
  at a time, such as the search for a template's instances, ask whether the user owns the resource or
  a folder above it, or whether the user or one of their groups holds a role there. Written as a path
  from the user, the group check walked down through everything the groups could see once for every
  candidate: a search over a template's 592 instances took 137 seconds. Walking up, it takes 63 ms.
- **A listing walks down from the user once.** The listing behind `GET /search` without a query
  collects what the user owns and what is shared with them, then sorts and pages that set, so its cost
  follows what the user can reach rather than the size of the store. For a user reaching 112,000
  resources a page takes about 0.3 seconds. A user who reads every resource is not walked at all: the
  listing reads the store directly.

The limit is set by the driver, not by `db.transaction.timeout`, which stays unset on every host.
`ops/tests/test_graph_transaction_time_limit_policy.py` fails on any session call in a backend
repository's main sources that names no limit.

### After an Artifact Graph Update Commits

Ordinary saves, DOI writes and inclusion propagation commit a `CedarVersionProjection` job in the
same Neo4j transaction as the graph update and retirement of its compensation record. The job keeps
the document snapshot for inclusion rebuilding; a subsequent save replaces that snapshot. Template
updates also record their instances' reindex jobs in that transaction. OpenView changes and category
attachments/removals record index work with their graph changes.

The request attempts its own artifact immediately; `VersionProjectionService` retries pending jobs
every five seconds, including after restart. It re-reads the current graph and pending snapshot, so a
late callback from an older request cannot replay that request's stale metadata or inclusion list.
Publish, draft and deletion requests attempt their own affected version chain directly, so an older
pending job cannot leave their search actions stale. Deletion captures the affected identifiers
before removing the graph node. The background batch still stops after one failed attempt, limiting
dependency timeouts per pass.
Graph updates and lifecycle transitions take the Neo4j lifecycle lock. A projection takes it twice,
each time briefly: once to read its job together with the artifact state the job describes, and
once to remove the job. It writes the version link, the inclusion edges and the index document
between those two transactions with no graph lock held, so a slow downstream call delays that
artifact's projection and no other graph write. An artifact with no pending job costs neither the
lock nor a write.

Two properties do what holding the lock across those writes used to do. A writer first claims the
job, recording `claim` and `claimedAt` on the node, which leaves one writer for each artifact across
resource-server processes. A second writer that finds a live claim leaves the artifact to its
owner, and a claim older than two minutes is taken over. Every recorded mutation also increments the
job's `generation`, and a writer removes the job only if the generation is the one it read. If a
mutation was recorded during the write, the writer writes the artifact out once more from its
current state, and leaves an artifact that is still moving to the relay. A writer whose artifact
was deleted during the write removes the document it wrote. Every service that records mutations
must run a build that increments the generation, so the services are upgraded together.

Projections share their turns at the lock. Each turn is a transaction and a commit, and all of them
queue on one node, so fifty writers that each claimed and removed a job alone waited for a hundred
commits. The caller at the front takes the lock once, runs the claims and removals of every caller
waiting by then in one transaction, up to 64 of them, and hands out the results after it commits.
If that transaction fails, each caller's work runs in a transaction of its own, so one caller's
failure stays its own. A caller waits two seconds for the one ahead of it and then takes a turn of
its own, so a transaction stuck on the lock holds up one request, as it did before. Turns are
shared within one resource-server process. A save's own graph mutation still takes the lock in a
transaction of its own.

Search replaces the document under its stable identifier without a delete-before-index gap, then
removes legacy generated-ID copies. The durable path makes one index attempt per target instead of
the interactive client's retry loop; a failed rebuild mirror also leaves the job pending.

A successful content/graph save remains successful when inclusion or search is temporarily
unavailable. The job remains pending until every applicable operation has succeeded; the relay
rotates failed jobs and stops that batch after one failure. Replays are
idempotent and queue delivery is at least once: a lost acknowledgement can produce a duplicate
notification. Deletion removes pending update work under the same lock. This is recovery of derived
state after a graph commit; failed-create cleanup is described below.

Inspect `CedarVersionProjection` nodes for `resourceId`, `updatedAt`, `attempts`, `syncPrevious`,
`generation`, `claim`, `claimedAt` and an optional `content` snapshot. A rising attempts count means the resource server's warning log
should identify the unavailable stage. Do not discard a pending job to clear that symptom.
`ArtifactProjectionTransitionTest` exercises reordered requests, downstream outages, lost enqueue
acknowledgements, restart, rollback and delete/recreate against persisted state.
`VersionProjectionServiceTest` holds the lock free during a write, and covers a mutation recorded
during a write, an artifact deleted during one, live and expired claims, and an artifact that keeps
moving. The resource HTTP
suite also verifies that a search outage preserves both the successful save and its recovery job.

Verification on 2026-10-02 added fifteen regression cases. All Maven reactors in `cedarcli build java`
compiled and passed their suites: 5,995 reported cases, six existing skips, no failures or errors.
The CLI's final workspace-invariant check reported concurrent changes in `cedar-embeddable-editor`;
no backend input was reported changed during the build. After redeploying all fifteen microservices,
`cedarcli test e2e --rest-workers 4` passed all 1,063 REST checks and both browser tiers (report
`ops/e2e/reports/smoke-gate/519dcbf2c958e3a2.json`). Every backend reported healthy/current, and the
post-REST lifecycle audit found no schema-history errors and zero pending projections or active
deletions. Three parked deletion records predate this work (September 4 and 16) and remain untouched.

### After an Artifact Create Fails

Ordinary creates, draft creation, copies and worker clones persist a `CedarArtifactCreateCleanup`
record **before** requesting content storage. If recording intent fails, no content request is sent.
A successful content response adds the new artifact's identifier and exact revision condition. The
conditional-write parser normalizes representation validators such as `"1--gzip"` to `"1"`; unknown
or wildcard validators never authorize cleanup. The HTTP recovery tests exercise gzip responses.
Graph registration
checks that cleanup has not started and removes the record in the same Neo4j transaction as creating
the workspace node. A lost graph-commit acknowledgement or a subsequent indexing failure therefore
cannot cause successful content to be deleted.

The request attempts pending cleanup immediately; resource and worker relays resume jobs after thirty
seconds and poll every five seconds. Cleanup commits its registration fence under the shared
lifecycle lock before calling the artifact server. From then on every registration of the record
refuses, so the delete takes only a lock on the record itself while it checks for a workspace node
and issues `DELETE` with the recorded `If-Match`. Other graph changes go ahead while the call is
out. A record whose revision arrived after its fence ran is not deleted on that pass. It is due again
at once, and the next pass fences it first. If the delete succeeds but its acknowledgement is lost,
the fence still prevents a delayed create from registering the missing document. Retrying a missing
artifact (404) finishes the job. A changed or recreated document (412) is retained and the job parked.

A create by `PUT`, a copy with `copyId` and a draft with `draftId` each write at an
identity their caller chose, and each records that identity with its intent. When such a create
loses its answer, the resource server reads the identity back, and a document found there is
recorded with its revision and removed unless the graph registers it. The write can also be stored
after that read found nothing, because the artifact server sets no deadline on a request it has
accepted. The document is then unregistered, and while it remains every create at the identity is
refused with 412 `nodeAlreadyPresent`. The relay therefore reads the identity every thirty seconds
for thirty minutes from the record's creation. That outlasts the 25 minutes the artifact server's
MongoDB timeouts allow an instance create before its insert reaches the database. A document the
graph has not registered is removed with `If-Match` on the revision just read. Before the deletion,
one locked transaction records that revision and fences every record that holds the identity, so
neither the create nor a retry at its identity can register the document being removed. A document
another record holds at that revision is left to that record. Once the thirty minutes have passed
with nothing unregistered at the identity, the record is removed.

An unknown content response, missing validator, existing workspace node, permanent client refusal,
or sixty failed attempts parks the record and logs a warning. A record that holds its identity is
not parked for an unknown response or for a workspace node at the identity. The relay reads the
identity again instead. One whose identity still cannot be read once the thirty minutes have passed
is parked after its sixtieth failed read. Transient failures, including 408 and 429, remain eligible
for retry. A response lost before its generated identifier is recorded, which only a create by
`POST` can suffer, leaves an intent with an unknown artifact identity; it needs inspection, never a
guessed delete. A late
response can supply that evidence while no cleanup has occurred. A create the artifact server never
received leaves no record. The client sends a `POST`, or a `PUT` without `If-Match`, only once, so
when no connection to the artifact server opened, whether refused or timed out, the request cannot
have reached it, and the record is removed as the create fails. Parked records are retained rather
than silently cleared. Inspect them with read-only Cypher:

```cypher
MATCH (j:CedarArtifactCreateCleanup)
RETURN j.jobId, j.resourceId, j.resourceType, j.operation, j.createdAt, j.recheckUntil,
       j.attempts, j.lastStatus, j.cleanupStarted, j.parked, j.parkedReason
ORDER BY j.createdAt
```

A parked record with no identity is settled by comparing the content store with the graph. A document
the graph does not register, created near the record's `createdAt`, is the create's to remove. With
none, the create stored nothing, and the record can be deleted.

Deploy the resource server and worker with the matching workspace/search libraries: producers,
registration transactions and relays share this protocol. A relay built before identities were
recorded parks a record that holds one instead of reading it. Both relays use the same graph lock, so
multiple processes cannot race registration against cleanup. A slow artifact-server call holds that
lock until its configured timeout, as projection recovery does. Tests cover persisted restart,
rollback, lost acknowledgements, delayed registration, later revisions, ownership transfer, a write
stored after its lost answer was read back, and real resource HTTP failures across ordinary
creation, copies and drafts. The cleanup change adds seventeen regression cases.
`ResourceStateRoundTripIT` also exercises publish/draft/delete transitions against a real OpenSearch
index with Redis unavailable, requiring details, folder listings and search to offer the same
actions immediately after each transition.

## The Redis Queues, and Where Failed Permission Events Go

Three persistent queues carry work between services. Their names are set in
`cedar-config-library/src/main/resources/cedar-main.yml` under `queueNames`, and all three live in
the persistent Redis on 6379:

| Queue | Redis key | Carries |
|---|---|---|
| searchPermission | `CEDAR-QUEUE-search-permission` | permission and move events that the search index must follow |
| appLog | `CEDAR-QUEUE-app-log` | application log events |
| cloneInstances | `CEDAR-QUEUE-cloneInstances` | bulk instance-clone requests |

All three consumers use a claim/acknowledge protocol. A claim atomically moves the oldest message to
`<queue>-processing`; only successful handling removes it. On service restart, anything left in the
processing list is restored ahead of newer messages in FIFO order. Each handler retries three times
before atomically moving the raw message to `<queue>-dead-letter`.

The application-log consumer claims the first message, then claims up to 199 more that are already
waiting with one Redis script, and writes them in one transaction. The transaction takes the same
handful of statements whatever the batch holds. One multi-row upsert creates the batch's receipts,
and a locking read returns them. Another upsert and locking read fetch the request rows its
messages touch. One multi-row statement each then writes the request rows, the Cypher rows and the
receipts. A statement that would exceed 4 MB is split. One more script acknowledges the whole
batch. A failed batch is rolled back and its messages are then handled one at a time, each with its
three attempts, so one unwritable message is dead-lettered alone. A message delivered twice finds
its receipt already processed, in a batch as on its own.

On the native stack on 2026-12-07 the consumer drained about 2,450 messages a second from a full
queue. A request logs about a dozen messages, so sustained load still outruns it: the 50-user soak
produces about twice that. The queue therefore stops at a ceiling and counts what it sheds, as the
[log queue runbook](LOG-QUEUE-RUNBOOK.md#4c--shed-messages) describes.

Queue transfers check the types of all participating Redis keys before changing them and append to
the destination before removing the source. Lua excludes other clients, but does not roll back an
earlier command when a later one fails. A wrong-type destination must therefore leave the source
message available for recovery; repairing the key permits the same claim or dead-letter transfer to
be retried.

Clone claims additionally carry a unique receipt in `<queue>:claims`, while pending and processing
lists keep their existing raw JSON payloads. Begin, acknowledgement and dead-letter operations check
that receipt atomically. Recovery assigns a new receipt when the message is claimed again, so an old
consumer cannot start it after its replacement completed, remove the replacement's work, or clear
its execution fence. An obsolete acknowledgement completes as a no-op; an obsolete dead-letter
request does not move anything. The existing `<queue>:executions` fence still parks any recovered
clone whose mutation outcome is uncertain rather than executing it again.

**Deploying clone claim receipts:** fully stop every old worker before starting a worker with this
protocol. Old binaries do not check receipts and cannot safely overlap new consumers. No queue drain
or payload rewrite is needed: raw pending messages and pre-existing execution fences remain readable.
If an old clone handler is still running after the shutdown grace period, establish that it has
terminated before starting the replacement or replaying its uncertain event.

The search-permission queue is the most security-sensitive one, but every worker dead-letter queue
is worth watching. For example:

```bash
redis-cli llen CEDAR-QUEUE-search-permission-dead-letter
```

Zero is the expected reading. A nonzero search-permission value means the search index's permissions
are behind the graph for the resources those events name; the other suffixes mean clone or application
log work needs attention. Nothing retries dead-lettered work on its own.

Resource and group producers first persist each permission event as a
`CedarSearchPermissionOutbox` node in Neo4j, then signal their managed background relay and return.
The request never reads the backlog or waits for Redis. Signals are coalesced; the outbox is the
source of truth. The relay checks at startup and at least every five seconds while idle, and wakes
promptly for new events. It drains full 100-event batches without waiting between them, but backs
off five seconds after a delivery or acknowledgement failure, even if new requests keep arriving.

Redis acceptance permits acknowledgement; each batch deletes only its successfully delivered
prefix in one Neo4j transaction. An event survives a Redis failure or producer restart. Delivery can
repeat if a producer dies after the Redis push but before the Neo4j acknowledgement, which is safe
because permission projection is idempotent. To exercise that boundary against the native local
stack (the command stops and restores Homebrew Redis in a `finally` block):

```bash
cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:permission-outbox -- --manage-homebrew-redis
```

This smoke also measures search convergence within five seconds after a direct ACL revocation,
an inherited folder grant, and a move removing inherited access. It uses current role-based ACL
payloads and conditional mutations with the ETag of the representation being changed. During a
load run, `npm run smoke:permission-outbox -- --convergence-only` measures those transitions plus
the direct grant without stopping Redis.

The permission consumer updates the graph-derived search fields in place: permissions, categories,
node information (including the parent folder), and summary text. Indexed artifact content remains
intact, so a move or ACL event does not fetch and parse the artifact again. A missing canonical
document is rebuilt in full; a resource missing from the graph is removed. The same projection is
mirrored into an active index rebuild, with a full document when that target has not received it yet.
The consumer claims at most 512 immediately available events into Redis's durable processing list,
combines their overlapping resource targets, and projects independent resources in windows of at
most eight workers. It waits for all started work before acknowledging the batch or starting the
next one. A failed batch falls back to individual event retries so an unrelated event is not parked
alongside a poison event. Shutdown leaves unacknowledged claims available for recovery.
Prepared projections use up to four concurrent OpenSearch bulk updates of at most 32 documents,
sharing the existing eight-worker pool, with every result checked before acknowledgement.
OpenSearch's regular refresh makes accepted bulk updates searchable; keep the search index's
one-second refresh interval for prompt visibility. Single-target updates refresh immediately.
Missing canonical documents are rebuilt in full and follow the same single-target or bulk refresh
rule; another item failure fails the batch for retry. A freed preparation slot immediately takes the next resource.
Named roles are materialized with one ancestor traversal for owners, users and groups, replacing
six role-specific reads. The strongest role and the existing Everyone rules are preserved.

Before updating, the consumer counts generated-id legacy copies and removes any it finds, avoiding
an empty scroll/bulk deletion for every modern permission event. Both legacy queries exclude the
canonical id; failed shard inspection or incomplete legacy deletion fails the event for retry.
Ordinary resource deletion still removes the canonical document in real time and sweeps legacy
copies. The opt-in `ElasticsearchPermissionProjectionIT` uses a temporary OpenSearch index with
periodic refresh disabled to verify immediate single-target visibility and bulk visibility after an
explicit refresh, content preservation, replacement of graph fields, legacy cleanup, and the
missing-document signal.

Malformed-record quarantine runs at startup and once a minute per producer, outside the shared
relay mutex. A record missing its outbox id, resource id, event type or creation timestamp, or naming
an unknown event type, is relabelled `CedarSearchPermissionOutboxDeadLetter` with `deadLetterReason`
and `deadLetteredAtTS`; it remains in Neo4j for inspection. Batch selection excludes these records
before its limit, so they cannot block valid events while awaiting maintenance.

Resource and group relay the same outbox. Selection and batch acknowledgement take the
`CedarSearchPermissionOutboxRelayLock` mutex in Neo4j, protected by a unique lock-name constraint;
append does not. Indexes on `outboxId` and `(createdAtTS, outboxId)` support acknowledgement and
ordered batch selection. The relay installs the indexes and mutex lazily, so a database outage does
not fail application construction. Lifecycle coordination does not hold a monitor across relay
I/O: shutdown interrupts the worker, allows five seconds for it to finish, then closes the clients.
Unacknowledged events remain available to the next producer.

Read what is parked before deciding anything. Each entry is the original JSON event, carrying the
resource id, the event type and the time it was created:

```bash
redis-cli lrange CEDAR-QUEUE-search-permission-dead-letter 0 -1
```

The worker log says why each one was parked. Fix that cause first — replaying into a broken
dependency simply parks the events again. Then move them back, oldest first, appending behind
whatever is already queued rather than jumping ahead of it:

```bash
while [ "$(redis-cli llen CEDAR-QUEUE-search-permission-dead-letter)" -gt 0 ]; do redis-cli -e eval "local m = redis.call('LINDEX', KEYS[1], 0); if m then redis.call('RPUSH', KEYS[2], m); redis.call('LPOP', KEYS[1]); end; return m" 2 CEDAR-QUEUE-search-permission-dead-letter CEDAR-QUEUE-search-permission > /dev/null || break; done
```

A message that cannot be parsed is parked on its first failure rather than retried, since retrying
will not make it parse. Such a message will never apply, so drop it once the log has been read
rather than replaying it.

That replay is a Lua script, as the queues themselves are, so that it runs on every Redis CEDAR
deploys to. A consumer claims a message by moving it from the queue to the processing list in one
step, which `LMOVE` does as a single command from Redis 6.2 onwards. Development runs 7.2.7 and
staging runs 6.0.16, so the queue library builds that move out of `EVAL`, available since 2.6,
rather than requiring the newer command. Each server's Redis health check compares the server's
reported version against that minimum and names a server below it, instead of leaving consumers to
retry a command the server will never accept.

When the dead-letter transfer itself cannot reach Redis, the message remains in the processing list
whenever Redis retained the earlier claim and is recovered on the next consumer initialization. The
worker logs the failed transfer; inspect both `-processing` and `-dead-letter` after restoring Redis.

A search hit whose resource the graph no longer holds is removed from the index when a search meets
it, and an offset page that held any is asked for again, up to twice, so it fills and its total
counts what exists. Such documents came from the worker's permission projection, which used to
write a resource's document back when a delete ran between its graph read and its write; it now
reads the graph again after rebuilding a document and removes it if the resource is gone. An index
that collected these documents before that change still holds them until a search meets them, so
rebuild it once after deploying the change.

Every indexed search page resolves existence, effective authority and the resource facts used by the
capability policy in one graph read. The query starts at the page's identifiers and follows their
ancestors, including inherited and group grants; it does not traverse everything a user owns. The
same authority decorates the permitted actions. Graph-backed searches also resolve the readable
page's authorities together. This is a fresh read on every request, including continuation pages,
so it introduces no permission cache or delay in observing a revocation.

Rebuilding the index from the graph fixes permission drift whatever its cause, since the graph is the
source of truth. It reads the resources from the folder server, indexes them into a new index, then
points the `cedar-search` alias at it and deletes the old one:

```bash
curl -s -X POST http://localhost:9007/command/regenerate-search-index -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" -H "Content-Type: application/json" -d '{"force": true}'
```

Call the resource server directly rather than through nginx, which answers an unmatched path with a
200 and an HTML body, so a mistyped route looks like success. It is the heavier instrument, and it
discards the index the alias is serving, so prefer a replay when the dead-letter queue explains the
drift.

A rebuild creates its destination and starts mirroring live writes before listing resources. The
listing follows the immutable identifier through the existing `FileSystemResource(_id)` index:
each page starts strictly after the preceding page's last identifier. It neither skips the earlier
pages nor repeats their count query. The initial count is a progress estimate; an empty page ends
the scan. A create behind the cursor reaches the destination through mirroring.

A graph artifact whose document the artifact server does not hold is left out of the new index, and
the rebuild logs how many it left out and which. A live write indexes such an artifact without its
content, because a deletion in flight passes through that state. Delete an artifact the rebuild
reports through the resource server, which removes its graph node and search document when the
artifact server no longer holds the document.

Each thousand-resource batch reads full materialized permissions, category ancestor identifiers and
parent folder identifiers in three bounded graph transactions. The ACL includes inherited everybody
permissions, named roles and group members; it is not the current caller's access map. Separate
aggregations prevent category and grant rows from multiplying. Eight workers then fetch and extract
artifact content using those facts, and the coordinator writes the thousand-document bulk. A field's
names and value-set references come from the same content fetch. Rebuild
bulk writes create absent documents only, so they cannot overwrite a newer mirrored save. A delete
is recorded before it removes the mirrored document, and each bulk removes anything marked deleted
while that batch was built. The job's status, at `GET /jobs/{id}`, reports the phase and rate.

The rebuild is queued rather than performed, so the command answers `202` with the job it started.
The body carries the job's `jobId` and state, and a `Location` header names the job as
`/jobs/{id}`. Add `-D-` to the call above to see that header. Keep polling while the state is
`QUEUED` or `RUNNING`. It reports the
job this command started rather than whichever job ran last over the index, so a rebuild somebody
started after yours cannot be mistaken for it, and a `FAILED` carries the reason — which the resource
server log has in full.

For phase timings, take a Java 17 Flight Recording of the resource-server process during a search,
finding profile or rebuild. The custom events record phase, duration and resource count without
query text or identifiers. `org.metadatacenter.SearchPhase` records `opensearch`, `assemble`,
`authorize`, `open-folders`, `enumerate`, `rebuild-document` and `rebuild-bulk`. Each
`rebuild-document` also names its resource type. `org.metadatacenter.GraphReadPhase` records
`path`, `folder-list`, `folder-count`, `folder-access`, `report-access`, `report-actions`,
`report-instance-count`, `report-categories`, `report-version-history`, `rebuild-permissions`,
`rebuild-categories` and `rebuild-parents`. A short recording captures listing and a sample of
document construction without retaining an event for every document in a long rebuild:

```bash
"$JAVA_HOME/bin/jcmd" <resource-pid> JFR.start name=search settings=profile duration=180s filename=/tmp/cedar-search.jfr
"$JAVA_HOME/bin/jfr" print --json --events org.metadatacenter.SearchPhase,org.metadatacenter.GraphReadPhase /tmp/cedar-search.jfr
```

Read the file after the recording ends. For an entire finding profile, omit `duration` and finish
with `jcmd <resource-pid> JFR.stop name=search filename=/tmp/cedar-search.jfr`. Measure with no
competing build, smoke or rebuild, and let `CEDAR-QUEUE-app-log` drain between runs. A growing log
backlog consumes Redis memory and continues loading MySQL after the requests have stopped.

### Searching recorded Boolean answers

Use the same parameters on `GET /search` and `GET /search-deep`. Supply the template revision
with `is_based_on`, a structural JSON Pointer in `boolean_path`, and one `boolean_answer` from
`true`, `false`, `answered` or `unanswered`. For example, with a template whose repeated
**Samples** element contains **Frozen**, pass `boolean_path=/Samples/Frozen&boolean_answer=false`
alongside the URL-encoded template identifier. Escape a literal tilde as `~0` and a slash in a key
as `~1` before URL encoding. Omit occurrence indexes. The ordinary `is_based_on` selector keeps its
graph lookup when both Boolean parameters are absent. Keyword search is unchanged.

Each readable instance contributes at most once per query. A record with both answers matches
each value query and counts once as answered. A blank alongside a valid answer contributes no
extra match. A declared field with no occurrences, including an empty repeated parent, is
unanswered. A malformed literal alone, a path outside the template, and an unindexed document
match none of the four states. A field default does not supply a recorded answer.

Check the resource server's published API for both parameters before using this filter.
Older servers can ignore unknown parameters and return the entire template cohort. Before
indexing Boolean instances, verify the destination mapping has `booleanTemplate` as a keyword
and `booleanAnswers` as a nested collection with keyword `path` and Boolean `values`. An ordinary
object mapping cannot keep each answer associated with its path.

Use the standard index rebuild above to regenerate historical records from artifacts and templates.
Copying old index documents does not populate these fields. Before trusting totals, compare
the count and identifiers of instances with matching `info.schema:isBasedOn` and `booleanTemplate`
against the same revision's readable cohort. Check the per-path counts against recorded answers
for that revision. Investigate missing or malformed rows before reporting a fraction. Reindex
affected instances if a template's field declarations change in place. If coverage or the mapping
is incomplete, withhold Boolean totals until rebuilt and verified. Never retry without the filter.

### A Rebuild That Answers 409, and Taking the Index Back

Only one rebuild runs at a time over an index, because each one ends by deleting every index for its
alias but its own: two together leave the alias naming an index that no longer exists. A second
command over a busy index is refused with a 409 that names the job holding it and carries the same
`Location` a 202 would, so a caller refused a rebuild can watch the one already under way.

Every server that runs jobs reports them under `/jobs`, in one document shape whatever the kind of
job. `GET /jobs/{id}` says what became of one job, which is the question to ask about a rebuild you
started. `GET /jobs?kind=search-index` lists the rebuilds the resource server knows, newest first,
so its first job is the one running now or the one that ran last, which is the question to ask
about an index. Jobs are held in memory, so an identifier from before the last restart, or one that
twenty later jobs of its kind have pushed out, is no longer known and answers 404. The rebuild a
restart interrupted is the exception, and answers as `INTERRUPTED`. The same exclusion covers the
value sets ontology import, whose jobs are listed under `kind=value-sets-import` and carry the
`importStatus` of the historical catalog load. The monitor relays both routes at the same paths.

The retired caDSR updater wrote a flat RDF/XML catalog of named value sets, their direct
members and annotations. The search reader supports that format, including older OWLAPI
exports. It skips imports and anonymous expressions. The reader uses Java XML streaming.
Standalone value constraints from the direct importer bypass this catalog entirely.

Possible-value indexing loads `CADSR-VS.owl` lazily in each process that indexes a CADSR-constrained
field, including the resource server and projection worker. Both need the file at
`$CEDAR_CADSR_ONTOLOGIES_FOLDER/CADSR-VS.owl`. A missing/unreadable file fails that projection before
it can replace an existing search document with empty possible values. Fields without CADSR value
sets do not require the file. The loaded immutable snapshot is reused; the explicit ontology-load
command reloads it in the resource process when the file changes. A worker restart loads the new
file on its next relevant projection. Loading alone does not populate already-indexed fields: use
the controlled search rebuild above after verifying the ontology and its required value-set URIs.
The load-command status tracks that administrative command, not every process's lazy snapshot.

A job that throws releases the index whatever it threw. A job that never returns cannot, so a
rebuild's claim is believed while it reports progress and for an hour after its last report, and an
import's for six hours. Past that the status reports it as `overdue`, and the refusal names the job
and the command that takes its claim back:

```bash
curl -s -X POST http://localhost:9007/jobs/<jobId>/reset -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY"
```

The same command takes back a value sets import's claim. A reset names the job because a claim is
held by the job that took it: only the running job of a kind holds one, and a finished job answers
409 with nothing to reset. A reset does not stop the abandoned job, so read the resource server log first and run it only once
that job has stopped making progress; the job it abandons can no longer report, so it cannot say
COMPLETE over the rebuild that follows it. A claim still within its deadline is left alone and
answers 409, and the reset asks for the same permission as the rebuild it unblocks.

The deadline governs the reset alone, not the refusal. A new rebuild is refused whenever a claim is
held, whatever age that claim has reached, so an abandoned one blocks every rebuild until someone
resets it. Nothing expires a claim on a timer, and waiting out the six hours changes only what the
status calls it. The value sets import behaves the same way.

## Identifiers: What a Client Sends, and What the Server Fills

Only the repository assigns an identity. A client says which identifiers it wants assigned rather
than inventing them, and there are two spellings, chosen by what the schema demands rather than by
taste: **`null` where the key is required, absence where it is not.**

| What | A draft writes | Who fills it |
|---|---|---|
| An artifact's own `@id` | `null`, and the key must be there | the server, on create |
| An element occurrence's `@id` | `null`, or the key left out | the server, on create and update |
| — and a template types that key `["string", "null"]`, so the draft validates | | |
| An attribute's `@context` term | nothing — the term is left out | the server, on create and update |
| A template child's property IRI | nothing — the mapping is left out | the server, on create and update |

A draft is checkable before it is sent. A template types an element occurrence's `@id` as
`["string", "null"]`, matching how it has always typed its own instance's, so
`POST /command/validate?resource_type=instance` accepts an instance whose new occurrences carry null
— the identifiers the server is about to assign. Both meta-schemas accept either typing and both model
libraries read either, so a template rendered before this validates and reads exactly as it did;
nothing rewrites a stored artifact, and one is not wrong for predating a rule. Only the renderers
changed, so a stored template starts typing the key the new way when something reads it and writes it
back.

**A YAML body asks the other way round.** The two dialects say "no identifier yet" differently, and
each is refused in the other's form. JSON carries the key with null in it, because the meta-schema
requires the key. YAML has no such requirement and no use for a placeholder, so the authoring form
simply omits `id`, and an explicit `id: null` is refused with *"null is not a valid value; omit the
key if the value is unknown"*. An update over YAML must name the identifier it is updating, as over
JSON. `/command/validate` takes YAML too, so a client that authors in YAML can ask whether its work is valid
before sending it — the same transcode the write routes use, on every artifact kind. A body it cannot
read answers `400`: it is the client's mistake, not the server's. It used to accept JSON alone and
answer `500` from the deserializer, which made it the one write-adjacent route that refused what the
write routes accept. The JSON-only composite body — an instance together with the template to validate
it against — is unaffected.

**Create refuses a body with no `@id` key**, and refuses one carrying a real IRI. The first is
refused because an absent key cannot be told from a forgotten one, and because the meta-schema types
`@id` as `["string", "null"]` and marks it required — so an omitted key was the one body shape that
created here and failed `/command/validate` there. Both refusals answer `400` with `templateNotCreated`
or its sibling for the kind. Nothing else about a create body changed: `@id: null` has always worked,
and it is what the REST MCP, the Template Designer's blueprints and CEE all send.

The filling happens in `LinkedDataUtil` in `cedar-config-library`, which the artifact server calls
before validation on `POST` and on `PUT`. It walks the instance, assigns
`…/template-element-instances/<uuid>` to every element occurrence that asks, and
`…/properties/<uuid>` to every attribute an attribute-value field names and no `@context` term
covers — into the context of the node holding the field, which is the root for a field at the top
level and the occurrence's own context for one inside an element. On a template or an element it
does the same for a child the `@context` block does not map, and lists the child in that block's
`required`, skipping the children no property could name: a static field displays something and
holds nothing, and an attribute-value field's names are mapped in the instance instead.

Two rules keep it honest, and both are load-bearing. **An identifier already there is left alone**,
whoever assigned it: an identifier is worth having because it is stable, so an update returns what it
was given, and the property IRIs the editors minted before this rule stay as they are. **An empty
string is not an absent identifier**: a new request carrying one is invalid, and the ordinary minting
pass does not confuse it with an honest absence. Strict model readers refuse it. The February 2024
TypeScript compatibility reader and CEE make one deliberately narrower concession for production:
an empty `@id` on a legacy element occurrence is opened with a warning and written as `null`, so an
ordinary update can ask the server for the identifier it never received.

**An ordinary update validates inherited defects as submitted.** The server no longer removes
malformed provenance, remints a populated unusable child mapping or occurrence identifier,
restores a missing child `$schema`, or strips reserved, colliding or duplicate attribute names
merely because storage already contains the defect. Correct the submitted body explicitly.
A client may omit an unusable property mapping or replace an unusable occurrence ID with `null`
to request normal minting, and the model writers may restore a missing child declaration before
submission. Blank unnamed draft attribute rows still undergo the normal draft cleanup.
`skip_validation` cannot bypass post-normalization validation, and verbatim writes remain strict.
The [retirement evidence and template-impact procedure](#ordinary-write-normalization-and-template-impact)
record the measured population and the remaining distinction between normalization and contract changes.

Schema-child provenance follows an unambiguous definition identity when its property key changes,
including repeated elements and their nested children. When the same library definition is used
more than once, distinct property IRIs identify its placements. An unchanged definition keeps
its stored creation and modification records; an actual content change keeps creation and updates
modification. Key swaps do not exchange authorship, and an added duplicate does not borrow an
existing placement's creation record. Ambiguous identities retain the existing property-based
comparison rather than selecting an arbitrary sibling. Incoming provenance cannot override a
matched stored counterpart; verbatim writes retain their separate exact-content contract.

**A term whose attribute is gone is removed**, in addition to blank unnamed draft rows. Three questions decide each term, and two of them need the template,
which is why the prune runs where the template is already loaded — fetched to validate against. A name
the template declares is structure and stays, filled in or not: an unfilled child is absent from the
body and its definition still belongs there. A name an attribute-value field still holds is in use and
stays. Anything else goes, and only when the IRI is one the repository assigned — an author who mapped
a child to a term from a real vocabulary chose that IRI, and it is never touched.

Inside the document an orphan and a structural term look identical: a name in the context, mapped to a
`…/properties/…` address, used nowhere in the body. `instances/005` in the shared corpus carries two of
the second kind, which is why the rule that drops whatever the body does not use deletes an author's
work. What is already stored keeps its orphans until something rewrites it, which is a patch item on
[BACKEND-ROADMAP.md](./BACKEND-ROADMAP.md).

**The JSON Schema `title` and `description` follow the name.** A template, element or field is also
a JSON Schema document, and the meta-schemas require both keywords. Nothing reads them but a person
looking at the document, and they have always been generated from `schema:name`. Every ordinary
`POST` and `PUT` rewrites the artifact's own pair before validation. The title is derived outright,
in the canonical form the Java and TypeScript YAML readers compose:
`<name> template schema`, with `element` or `field` for the other kinds. The description is that
title followed by an attribution, and the attribution is the one thing a client keeps. Every
generator signs the document in its description, `generated by the CEDAR Template Editor 2.9.5`
say, identifying which tool wrote a stored artifact. A description with no signature takes the
artifact library's, `generated by the CEDAR Artifact Library`, which is also what an artifact posted
as YAML receives.
The Template Designer used to be the only thing that regenerated the pair, and only while the
artifact was open in it, so a rename from the dashboard rewrote the name and left the pair
describing the old one. An embedded element or field carries a pair of its own, written by whatever
generated that piece, and it is left as sent. A verbatim write stores the pair as given, like
everything else in the document, and what is already stored keeps a stale pair until something
rewrites it.

### One Document per Identifier, Which the Store Enforces

No two documents in an artifact collection may share an `@id`, and every artifact operation
addresses its document by that field: the DAO reads with `find(eq("@id", id))`, replaces with that
filter plus a revision, and deletes the same way. Both properties rest on a unique index on `@id` in
each of the five collections — `templates`, `template-elements`, `template-fields`,
`template-instances` and `value-constraints`. The server does not create it, and until it exists the server has no way to
hold the invariant: a create is a read that finds the identifier absent followed by an insert, so two
concurrent creates of one identifier both succeed, a read returns the first document, and a
conditional delete removes one and leaves the other unreachable through the API. Lookups pay for it
as well, because an unindexed collection answers each one with a full scan.

Two provisioning paths create the index, and each applies once. Natively the admin tool's
`artifactServer-initDB` task does, which `SystemReset` also runs after wiping a store. In Docker the
Mongo image's `create-indices.js` does, on a container's first boot against an empty state volume,
after which the image writes `cedar-mongo-init.done` and consults that flag forever. So a definition
changed in either place reaches no installation that is already up, and a store created outside both
paths — installed by hand, or filled by copying documents, which carry no indexes with them — has
no index at all.

Ask any store which it carries:

```bash
cedarcli check stores
```

It reads counts and index metadata through the installed Mongo shell. A dash in the count
column means the collection is absent. An empty collection has a count of zero. A missing
collection or unique index fails the check. The check creates nothing.

If the store predates standalone constraints, follow the
[first deployment procedure](PROD-DEPLOY-RUNBOOK.md#first-deployment-with-standalone-value-constraints).
The unique identifier check alone does not verify the partial unique predecessor index
required for successor revisions. Use the matching admin tool to provision both indexes.

To check existing collections on a host without the CLI, run

```bash
mongosh "mongodb://$CEDAR_MONGO_APP_USER_NAME:$CEDAR_MONGO_APP_USER_PASSWORD@$CEDAR_MONGO_HOST:$CEDAR_MONGO_PORT/cedar" --quiet --eval 'for (const n of ["templates","template-elements","template-fields","template-instances","value-constraints"]) { const u = db[n].getIndexes().filter(i => i.key["@id"] && Object.keys(i.key).length === 1 && i.unique && !i.partialFilterExpression); print(n, u.length ? "unique index present" : "NO UNIQUE INDEX"); }'
```

**Provisioning a store that has none is two steps, in order.** Count repeated identifiers first,
because a unique build over a collection that already holds one fails:

```bash
mongosh "mongodb://$CEDAR_MONGO_APP_USER_NAME:$CEDAR_MONGO_APP_USER_PASSWORD@$CEDAR_MONGO_HOST:$CEDAR_MONGO_PORT/cedar" --quiet --eval 'for (const n of ["templates","template-elements","template-fields","template-instances","value-constraints"]) { const r = db[n].aggregate([{$group:{_id:"$@id",c:{$sum:1}}},{$match:{c:{$gt:1}}},{$group:{_id:null,ids:{$sum:1},docs:{$sum:"$c"}}}],{allowDiskUse:true}).toArray(); print(n, r.length ? r[0].ids + " duplicated ids across " + r[0].docs + " documents" : "no duplicates"); }'
```

Two documents sharing an identifier are two different artifacts sharing an address, so which one
survives is the owner's decision rather than a repair. With a clean count, build the index:

```bash
mongosh "mongodb://$CEDAR_MONGO_APP_USER_NAME:$CEDAR_MONGO_APP_USER_PASSWORD@$CEDAR_MONGO_HOST:$CEDAR_MONGO_PORT/cedar" --quiet --eval 'for (const n of ["templates","template-elements","template-fields","template-instances","value-constraints"]) { print(n, db[n].createIndex({"@id":1},{unique:true})); }'
```

On the pinned MongoDB 8.0 the build runs online, taking an exclusive lock only briefly at each end, and
a collection of 150,000 small documents takes seconds. `createIndex` returns the index name on
success and raises on a duplicate-key violation, so its output is the proof.

**What the server says about it.** The artifact server reads the five collections' indexes once at
startup and logs the result — `INFO` when every collection carries one, `ERROR` naming the
collections when not — and publishes the same reading as the `artifactIdIndex` health check. The
probe is bounded off the startup thread, so a slow or unreachable store leaves the server starting
normally, and it creates nothing: building an index is a provisioning decision with a failure mode of
its own, and a server that refused to boot over it would turn a latent data defect into an outage.
The health check stays **green** on a missing index and carries the detail, because a missing index is
a provisioning gap rather than a sick process; failing it would stop `cedarcli native health`, and
with it the smoke gate, on a workstation whose store was never provisioned.

**Current state.** Production was measured on 2026-09-18 carrying only the default `_id_` index on
all four collections, having run that way for years: an instance lookup examined all 150,583
documents and took 229 ms, and the store enforced no uniqueness. A duplicate count came back clean
and the four unique indexes were built the same day, after which the same lookup is an `IXSCAN`
examining 0 documents in 1 ms. Staging carries them and always did. The embedded MongoDB the server
suites run against creates them too, so a suite runs against the constraint the deployed stores
enforce.

## Patching Stored Artifacts: `ops/artifacts/cedar_artifact_patch.py`

The rules above govern what the server accepts from now on. They say nothing about what a store
already holds, and several defects are in circulation there: an empty `pav:derivedFrom`, an empty
`@id` on an element occurrence, a `_ui.pages` the meta-schema forbids, an attribute-value field
naming an attribute nobody named, a temporal field declaring no `temporalType`, a `@context` term
whose attribute is gone, controlled-term constraints predating the versioned source fields, an
inherently multiple field deployed as an object rather than an array, a static field the stored
schema demands of every instance, and a description holding the translation key the legacy Template
Designer stored when an author left the description empty. An empty `pav:derivedFrom` stops the
strict Java reader; the TypeScript compatibility reader opens it as absence and omits it on write.
An ordinary server update rejects the unchanged empty value. A blank occurrence `@id` stops strict readers, while CEE
and the February 2024 TypeScript compatibility reader can turn it into `null` to request normal
server minting; an unchanged blank identifier is rejected. The patch is still required for artifacts nobody edits and for
consumers that correctly choose strict reading.

One script finds and repairs all ten. It reports by default and writes only under `--apply`:

```bash
python3 ops/artifacts/cedar_artifact_patch.py --tree ../cedar-test-artifacts/artifacts
```

Two sources are accepted. `--tree` walks a directory of artifact files, which is how the shared corpus
is read; `--mongo` reads a store, one pass over `templates`, `template-elements`, `template-fields` and
`template-instances`:

```bash
python3 ops/artifacts/cedar_artifact_patch.py --mongo mongodb://localhost:27017 --db cedar
```

The Mongo source needs `pymongo`, and the system Python on this machine is externally managed, so give
it a virtual environment rather than `--break-system-packages`:

```bash
python3 -m venv /tmp/cedar-patch && /tmp/cedar-patch/bin/pip install pymongo
```

Four things about a run are worth knowing before trusting its numbers. `--items` narrows it to the
checks you mean, using the stable check numbers printed by the report, which matters because a full
run over a large store reads every artifact. Report mode defaults to all ten checks, but `--apply`
is refused unless `--items` is supplied explicitly and names at least one check. The
`*-original.json` files in a tree are skipped: those are preprod
captures kept beside their corrected copies so a defect stays legible, and `--include-originals` reads
them but cannot be combined with `--apply`. And a repair is offered only where the correction is
settled — a populated `_ui.pages`, an artifact whose own `@id` is empty, an empty attribute name with
something keyed by it, and a constraint whose acronym the terminology catalog cannot resolve are all
reported and left alone, since each needs a decision the script has no grounds to make.

Every Mongo apply creates a new pre-image directory before connecting. By default it is a timestamped
`cedar-artifact-patch-backup-*` directory under the caller's working directory; production work should
name a durable, nonexistent destination explicitly with `--backup-dir`. Each replaced document is
written there as canonical Mongo Extended JSON with its SHA-256. Immediately before replacement the
tool hashes a fresh read and refuses a mismatch; the replacement itself matches the complete original
pre-image atomically and increments `_cedarRevision`. A save that races either check is preserved, the
repair run stops, and the process exits `2`. The backups are tool-side rollback material, but they do
not replace the deployment's ordinary database backup and restore procedure.

Check 32 is the multi-select incident repair. It inspects only field deployments inside templates and
elements; a standalone field artifact is the reusable inner definition and is intentionally left
object-shaped. The rewrite preserves the complete inner schema, moves any settled positive bounds to
the array envelope, supplies an absent `minItems` as zero, and reports without rewriting when
existing bounds contradict each other. Zero is the bound both model libraries read for a checkbox,
multiple-choice list or attribute-value field that states none, whatever its `requiredValue`.
`ops/repairs/cedar_artifact_repair.py` makes the same repair over REST and supplies the same bound.
The Template Designer deliberately does not perform this repair on load: opening an artifact must not
silently change what its next save writes. Audit it alone before considering a write:

```bash
python3 ops/artifacts/cedar_artifact_patch.py --mongo mongodb://localhost:27017 --db cedar --items 32
# only after reviewing the JSON report and taking the ordinary database backup:
python3 ops/artifacts/cedar_artifact_patch.py --mongo mongodb://localhost:27017 --db cedar \
  --items 32 --apply --backup-dir /var/backups/cedar-artifact-patch-<RUN_ID>
```

Check 34 rewrites `schema:description`, which the resource server also keeps on the artifact's graph
node and in the search index. A Mongo write reaches neither copy, so Workspace and search go on
showing the key after the store is repaired. Re-save each repaired artifact through the resource
server with `PUT ?verbatim=true` and the strong ETag of a fresh read. That refreshes both copies and
keeps the artifact's version and provenance.

A corpus run reports one unreadable file, and it is meant to be unreadable. `cee-suite/086` is not
valid JSON and `templates/003` disagrees with its own `_ui.order`; both are named in
`TemplateCorpusReadability.spec.ts` as deliberate failures, so a reader that refuses them is being
tested rather than obstructed. Do not repair either.

Item 30 is the one that needs more than the artifact. A `@context` term naming no key in the instance
may be an orphan or a child the instance does not fill, and only the template says which, so the script
resolves one — by `schema:isBasedOn` against the store, or by the sibling `template-NNN.json` in a
tree — and reports rather than rewrites when it cannot. Run template-blind, the corpus yields four
findings and all four are false positives.

## YAML Is a Native Artifact Format

YAML is a first-class CEDAR representation, not a side format you convert to. Both the resource
server and the artifact server negotiate it on the wire, so reading and writing artifacts as YAML
needs no conversion step: ask for it with `Accept`, send it with `Content-Type`. Two media types
are recognized, `application/yaml` (RFC 9512) and `application/x-yaml`. JSON stays the default when
`Accept` is absent or a wildcard, and an `Accept` naming neither yields `406`. A download negotiates
exactly as a `GET` does.

An artifact the artifact library cannot read has no YAML form, although its stored JSON is still
served. A YAML read of one answers with that JSON when `Accept` also admits JSON, and with a `406`
saying why when it does not.

All four artifact types accept it — `/templates`, `/template-elements`, `/template-fields`,
`/template-instances` — on `GET`, `POST`, and `PUT`, plus `/{id}/download` on the resource server.
Both servers share one implementation, `ArtifactYamlTranscoder` in `cedar-server-rest-library`.

```bash
ID='https%3A%2F%2Frepo.metadatacenter.orgx%2Ftemplates%2F<uuid>'
curl -sk -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" -H 'Accept: application/yaml' \
  "https://resource.metadatacenter.orgx/templates/$ID" -o t.yaml
curl -sk -X PUT -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" -H 'Content-Type: application/yaml' \
  --data-binary @t.yaml "https://resource.metadatacenter.orgx/templates/$ID"
```

Authoring a new artifact needs no id and no provenance — the minimal form is enough, and the server
supplies the rest:

```bash
printf 'type: template\nname: Minimal\n' | curl -sk -X POST -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" \
  -H 'Content-Type: application/yaml' -H 'Accept: application/yaml' --data-binary @- \
  "https://resource.metadatacenter.orgx/templates?folder_id=<encoded-folder-id>"
```

Two things to know before relying on it:

- **`?compact=true` is read-only.** It returns the lean form — on a 23-field template, 40% of the
  full YAML and under a seventh of the JSON — by dropping provenance, version, status, and model
  version while retaining the document-root artifact identifier and dropping nested artifact IDs.
  Writing it back is rejected with a `400` naming the compact form. Write the full form, or omit
  `id` to author minimally. Semantic IDs used as controlled-term or link values are data and remain.
- **Artifact reads and downloads take `?format=` ahead of `Accept`.** Use `jsonld`, `json`,
  `yaml`, or `rdf-nquad`; `compact=true` selects compact YAML. N-Quads is supported for instances;
  schema artifacts return 406 because their JSON Schema terms have no RDF mapping.

Storage stays JSON on both servers: YAML is a request and response representation, transcoded per
request, never a stored form.

Canonical YAML deliberately leaves a small set of structural values unquoted. Both model-library
writers use the same `YamlPlainScalarPolicy`: a scalar is plain only when its mapping key is one of
`type`, `modelVersion`, `status`, `version`, `datatype`, `action`, `granularity`, `termType` or
`inputTimeFormat` **and** its value belongs to that key's CEDAR-controlled vocabulary. Versions must
match `N.N.N`; all other eight positions use the exact values enumerated by the model. Everything
else remains double-quoted, including IRIs, timestamps, user text and `sourceSystem`. This is a writer
style, not a stricter input contract: the readers accept the old quoted form and the new plain form,
so an existing artifact does not need patching merely because of scalar style. CEE metadata YAML and
YAML downloads inherit the policy from the TypeScript writer rather than implementing a third copy.

The 2026-08-18 corpus refresh changed 4,730 scalar spellings across all 389 YAML fixtures without
changing any parsed value. Exhaustive policy tests cover every admitted value and rejection outside
the nine key/value sets. In Java run `mvn test` under Java 17; in TypeScript run `npm test`,
`npm run verify:java-lock:source` and `npm run parity:yaml`. The CEE integration checks are `npm test`,
`npm run typecheck` and `npm run test:domain` against the candidate TypeScript package.

A full-YAML round trip is expected to be lossless. Compact YAML intentionally loses repository
metadata and nested artifact identity, but a compact render/read/render cycle is a fixpoint. The
case that historically was not lossless in full YAML is the `_ui._size`
box on `static-image` and `static-youtube-video` fields: the YAML serialization carries it in the
child's `configuration:` block, and a reader that looked only at the field level dropped it on every
nested static field. `YamlAsymmetryProbeTest` in `cedar-artifact-library` and `YamlNegotiationTest`
in `cedar-artifact-server` both pin it. If a round trip ever loses a setting again, add a probe there
rather than documenting the loss.

### The Meta-Schemas Are Generated

`cedar-model-validation-library/src/main/resources/*-meta-schema.json` are **build output**. Each is
merged by `scripts/generate-meta-schemas.sh` from the fragments in `schema/`, following the manifest
named after it — `schema/template-schemas.yml` for the template meta-schema, and so on. A fragment is
reused across several meta-schemas, so one edit lands in more than one generated file: declaring a
property on `staticTemplateField.json` added it to the static-field, template and element
meta-schemas at once.

**Edit the fragment and regenerate. Never edit the generated file.** A hand edit survives until the
next person runs the generator, which then silently reinstates what the edit removed — that is not
hypothetical. Commit `21bafa6` took the boolean field's value constraints out of the generated
meta-schemas and left them in `schema/literalFieldValueConstraintsContent.json`, so for two weeks
regenerating would have put `nullEnabled`, `labels` and two `defaultValue` branches back for a field
type nothing can author.

Before changing anything, run the generator on a clean tree and confirm it produces no diff. That
proves the fragments and the committed output still agree, so whatever the generator writes
afterwards is your change alone:

```bash
cd cedar-model-validation-library/scripts && bash generate-meta-schemas.sh
cd .. && git status --short src/main/resources/   # must be empty before you start
```

Tightening a rule is subject to the same order as any other: the artifact server validates on write,
and `?verbatim=true` validates too, so a rule that refuses what production already stores makes
those artifacts unsaveable — including through the repair that would fix them. Measure the corpus
with `ops/artifacts/cedar_artifact_rest_audit.py`, repair, and only then tighten.

### Comparing the Two Model Libraries

`cedar-artifact-library` (Java) and `cedar-model-typescript-library` (TypeScript) implement the same
model. JSON and both full and compact YAML match over all 87 corpus artifacts.
Both YAML writers name a BioPortal ontology by its acronym and leave its service address out, and
both readers derive `https://data.bioontology.org/ontologies/{ACRONYM}` for an entry that states
none. A stored BioPortal address may take another form, over `http://` or at
`bioportal.bioontology.org`. It comes back through YAML as the derived address, and the comparison
of JSON written directly and through YAML counts that as its `ontologyAddress` family. The CEE
suite's templates 021, 042, 043, 045 and 071 show it. An address outside BioPortal, such as an
OBO PURL under `purl.obolibrary.org`, is written as `sourceUri` and read back unchanged, and so is
a BioPortal address that names another acronym. Two production templates store an OBO PURL.
Template 029 stores the derived MESH address, so its YAML carries no `sourceUri`. JSON carries the
stored address unchanged. YAML keeps `sourceIri`, the ontology's canonical identity, as a separate
key.
The parity gate permits no current differences and also verifies that the committed
TypeScript fixtures match freshly generated output.

Both JSON writers preserve an explicitly declared attribute-value group's property IRI in the
schema's `properties.@context.properties`, as full YAML already does. These mappings remain
optional: they are excluded from `@context.required` and instance inflation, and a group without
an IRI gets none invented. This differs from the mappings of attributes entered by a form-filler.
`AttributeGroupPropertyIriTest` and `AttributeGroupPropertyIri.spec.ts` cover generated and vocabulary
IRIs, absent mappings, root and nested schemas, JSON/YAML round trips and inflation; the Java test
also validates an inflated instance without a group context entry. Corpus template 039 carries
`https://w3id.org/radx/radmo/auxiliaryMetadataKeyValuePair`. Templates 022 and 029 preserve their
three existing mappings; template 022 has no mapping-loss exception in the round-trip tests.
Production under release 2.9.29 keeps them too. On 2026-10-26 the YAML it serves for each of the
318 templates and elements declaring a mapped group converted back, through both libraries, to JSON
holding all 478 mappings unchanged and outside `@context.required`. The check and its records are
under `$CEDAR_HOME/.cedar/audits/2026-10-26-deployed-writer-check/`.

Template and element instance-type constraints retain an ordered set of IRIs in
both libraries. Java exposes `instanceJsonLdTypes()` and `withInstanceJsonLdTypes`;
the singular accessor returns the first entry, and the singular builder replaces
the set with one entry (or clears it for null). TypeScript exposes
`instanceTypeSpecifications`, retaining its singular compatibility accessor.
JSON writes the full set to the scalar and array `@type` enum branches. YAML
`instanceType` stays a scalar for one IRI and becomes a sequence for multiple IRIs;
no restriction omits the enum/key. The selected types are permitted alternatives,
not a requirement that an instance declare every selected type.

`InstanceTypesConformanceTest` checks Java's live JSON/full-YAML/compact-YAML output,
template and standalone/nested element round trips, collection invariants, and
CEDAR meta-schema validation for 0, 1, 2 and 64 types. It also tests actual instance
type acceptance. `InstanceTypesConformance.spec.ts` reads the Java-generated fixture
and checks TypeScript output and reconstruction against it in all three formats.
The ordinary Maven/Jest suites include these checks. After a deliberate contract
change, regenerate with `mvn -Dtest=InstanceTypesConformanceTest
-DupdateInstanceTypesConformance=true test`, review
`src/test/resources/concordance/instance-types.json`, and copy that file to the
TypeScript library's `itest/resources/concordance/java-instance-types.json`.
The TS test also checks that the two copies match when the Java checkout is present.

Both comparisons live in the TypeScript library, which carries the corpus in-repo, so a plain clone
runs them with nothing cloned or symlinked first:

```bash
npm run parity:yaml
npm run parity:json
```

Each reads as a summary — a case with output on only one side is counted and skipped rather than
thrown — and a green YAML run reports `0 differing` for 18 fields, 6 elements, 23 instances and 40 templates. Full and compact output have independent parity gates, so
unrecorded drift in either representation fails explicitly.

A third comparison holds the TypeScript YAML readers to the JSON source rather than to their own
writer. The YAML reader reference tests round-trip YAML to YAML, so a reader and a writer that agree
on a wrong reading of an absent key pass them. `itest/resources/JsonThroughYaml-references.spec.ts`
instead writes every corpus artifact as JSON twice: once from the model its JSON source yields, and
once after that model has been through the library's own YAML. It runs with `npm test`, in about three
seconds. With the defect of September 2026 restored, in which an absent `description` was read as
null, it fails 119 cases while every YAML reader reference test passes.

The YAML form is known to produce four families of difference, defined in `JsonThroughYaml.ts`. A
schema artifact's JSON Schema text is regenerated. A BioPortal ontology address is rebuilt from its
acronym. A `_ui.propertyLabels` or `_ui.propertyDescriptions` entry the source omits is filled from
the child. An instance is completed against its template, as the server completes a YAML write, so it
loses its empty content and takes its property IRIs and the datatypes of its empty values from the
template. `yamlTripExpectations.ts` names the cases that show each family. A case that shows an
undeclared family fails, and so does one that stops showing a declared one. An instance finds its
template by `schema:isBasedOn`. A CEE suite instance that names none takes the template in its own
case.

The Java library makes the same comparison over the same corpus. `CorpusYamlTripVerifier` runs in its
`./mvnw verify`, and so in its CI, after the fixture check, with the families defined in `YamlTripComparison` and the cases that show
each named in `src/test/resources/concordance/corpus-yaml-trip.json`. It compares 222 cases and
excludes 7. Each exclusion states its reason and how the message of the refusal that stops the case
begins, and the verifier fails a case refused with any other message. CEE suite template 004 is
pinned in `corpus-expected-rejections.json` rather than excluded by text. The Java reader requires
an instance to name its template and itself, so each CEE suite instance that names neither is given
its own case's template and a name first, as a host gives them before storing it. Run it with the
fixture verifier's command, naming `CorpusYamlTripVerifier` as the main class. The template battery's
round-trip tests already compared JSON through YAML for the library's own templates, so this check
extends that comparison to the shared corpus rather than adding a kind of test the library lacked.
`TemplateSourceRenderingTest` holds the battery to its sources in the same way, against the
normalizations `template-source-rendering.json` declares, and `GoldenJsonGenerator` and
`GoldenYamlGenerator` read `src/test/resources/templates` and rewrite only goldens that exist.

Both libraries' completion fills a repeated child to its template's lower bound, whether the instance
omits the child or holds fewer occurrences than the bound, so the two declare the same cases. The one
exception is `cee-instance-004`, which the Java check excludes because the Java reader refuses its
template.

Both libraries confine each setting a parent decides to the children whose `_ui` has room for it.
`literalFieldUIContent` and `iriFieldUIContent` declare `continuePreviousLine` and
`valueRecommendationEnabled`; all three field UI definitions declare `hidden`; a requirement lives in
a field's `_valueConstraints`. An element's `_ui` admits an order, property labels, property
descriptions, a header and a footer, a static field's admits an input type, content, a size and a
hidden flag, and every one of them closes with `additionalProperties: false` — so an element carries
none of the four, and a static field carries only the hidden flag. A rendering that states one
elsewhere is one `cedar-model-validation-library` rejects, so a document that states it there is read
past on both sides and neither writer puts it back. The builders offer each setting only where the
model keeps it, so an artifact carrying one cannot be assembled in the first place; in TypeScript the
parsed model still answers for every child, since a consumer may ask any of them.

`header` and `footer` go the other way: the meta-schemas declare both on an element as well as on a
template, and the metadata editor renders them above and below the element's fields whenever it is
expanded. Neither library kept them until 2026-09-13, so any element either rewrote came back with
its author's instructions deleted. Both now read and write them, in the position a template writes
its own, and the same element renders to byte-identical YAML through either. No authoring tool offers
them yet, so an element gets them by hand-authoring, import or conversion.
`ChildLinePlacementTest` in `cedar-artifact-library` and `ChildLinePlacement.spec.ts` in
`cedar-model-typescript-library` pin that. The corpus cannot: every fixture is generated from a
source JSON the validator accepts, which is a JSON in which the setting cannot appear there at all.

The field concordance matrix complements the corpus with 327 generated cases: all 25 field types
(including both list modes), each metadata feature separately and in combination, supported defaults,
and independent image/YouTube dimensions. Each case exercises standalone and template-child JSON,
full YAML and compact YAML, including each reader's reconstructed JSON. Java asserts the declared
feature values independently before recording output, and verifies the checked-in fixture against
its live implementation during ordinary Maven tests. The TypeScript suite adds 1,963 checks to the
ordinary Jest/coverage gate and verifies a vendored fixture's SHA-256 and Java commit provenance.
Both suites assert the complete field-type roster so new types require matrix coverage. The fixture
records each field type's baseline whole and every other case as the keys and lines it changes, and
Java asserts that each case rebuilds exactly what it wrote.

A second matrix does the same for the values an instance holds. It has 60 cases: twenty value nodes,
literal, IRI and label-only, each with the qualifying keys a value may carry (datatype, language,
label, notation and preferred label), at the root of an instance, inside an element and as a
repeated item. Java requires each node to survive JSON and YAML exactly, except that YAML leaves an
unfilled value out, and records what it writes. TypeScript must write the same JSON and YAML, and
read Java's YAML into the same JSON.

A third covers how many occurrences a child takes, in 212 cases: seven kinds of child (three field
types marked multiple, an element, and the three kinds that are lists by nature), single and with
every combination of stated bounds, in a template and in an element. Java requires the JSON to state
the bound the model starts with and any stated maximum, the YAML to carry both, the inflater to fill
each repeated child to that bound, and the inflated instance to validate. Both libraries refuse a
maximum below the minimum. They also refuse an attribute-value field whose minimum is above zero,
since no inflater can name its attributes. The Template Editor stores a maximum of 0 to mean no upper
bound, which JSON Schema, and so the validator, reads as no items. Both libraries' writers leave a 0
out, and the matrix checks that a template storing one is written as one stating none. The fixture
holds one base template per kind and container and each case's bounds, and every case asserts that
its base with its bounds applied is exactly what Java writes.

A fourth records whether the server would store an instance, for 51 shapes the shared corpus holds
no example of. Among them are an `@context` that is not an object, an `@id` or a
`schema:isBasedOn` of the wrong type, and a provenance or field value of the wrong shape. Each case
changes one stored instance of one template and records the verdict `cedar-model-validation-library`
gives it, with the places it reports errors. The Java test states the verdict it expects of each
case and asserts that the validator gives it. TypeScript must reach the same save decision on each
case, judged as a verbatim write, and where both refuse, one of its blocking findings must lie at, above
or below a place Java reports.

```bash
# In cedar-artifact-library, using the runbook's Java 17 environment:
./mvnw -Dtest=FieldConcordanceMatrixTest -DupdateFieldConcordance=true test
./mvnw -Dtest=InstanceValueConcordanceMatrixTest -DupdateInstanceValueConcordance=true test
./mvnw -Dtest=MultiplicityConcordanceMatrixTest -DupdateMultiplicityConcordance=true test
./mvnw -Dtest=InstanceShapeConcordanceMatrixTest -DupdateInstanceShapeConcordance=true test
# Review and commit the Java implementation, generators and generated fixtures first.
# In cedar-model-typescript-library, alongside that committed Java checkout:
npm run sync:concordance
npm run test:concordance
```

Review the generated fixture diff when updating it. TypeScript CI needs no sibling checkout or JVM;
`sync:concordance` rejects uncommitted Java source/test changes by default so its revision identifies
the actual fixture producer. For an explicitly uncommitted development review, use
`node scripts/sync-concordance.mjs --matrix <name> --working-tree`: the lock records the base commit,
`javaWorkingTree: true`, a hash of all Java source/test bytes, and the fixture hash. It does not claim
those bytes belong to the base commit. Refresh that lock after further Java edits. Ordinary Java tests fail when their generated fixture is stale.
`cedarcli check concordance` fails when the Java repository a TypeScript fixture's lock names has
changed its `src/main` since the lock's commit, as its `develop` head on the remote stands, so a
fixture recorded from Java code that has since changed is reported rather than trusted.

The artifact library's separate `CorpusFixtureVerifier` gate checks the shared
`cedar-test-artifacts` renderings. A `corpus-verifiers` profile runs it and the two other corpus
verifiers in the verify phase whenever `../cedar-test-artifacts/artifacts` exists, each in its own
JVM, so `./mvnw verify` fails on a stale fixture locally as well as in CI. Without the sibling
checkout Maven skips the three verifiers, and `-DskipTests` skips them too. Three historical definitions have inconsistent defaults;
`src/test/resources/concordance/corpus-expected-rejections.json` pins their source SHA-256,
reader exception and sole blocking finding's code/path. The gate must verify each rejection,
and fails for changed or missing sources, unexpected acceptance or any unlisted rejection.
Their old renderings remain historical fixtures and are never regenerated by `--write`.
The deliberately malformed `cee-suite/086/template-086.json` is listed there under `unparseable`.
All accepted corpus artifacts still require current generated output, and the gate fails a readable
case missing any of its three Java renderings.

The gate also checks each collection's case count against
`src/test/resources/concordance/corpus-inventory.json`, so a case added to or removed from the
corpus changes that record in the same commit. It compares every field, element and template source
with its JSON rendering, allowing only the normalizations `corpus-source-rendering.json` declares for
the family that names the case, so a new schema case is added to a family there.

The matrix compares parsed YAML structure (independent of formatting). For standalone attribute-value
fields it compares the field definition inside Java's array wrapper. It pins one precise reader
policy difference: compact YAML omits root lifecycle metadata; Java supplies version `0.0.1` and draft
status while TypeScript preserves their absence. Every other reconstructed JSON property, including
child lifecycle metadata, must agree. Custom JSON Schema titles/descriptions are asserted in JSON;
YAML derives those values from the field name and description, so the matrix checks reader agreement
there rather than claiming preservation of the custom schema text.

The two libraries also have to agree about which field types accept a declared default value and
what shape each one is. Java settles it and states it in five sealed interfaces, whose `permits`
clauses the compiler keeps closed, and `npm run verify:java-defaults` reads those clauses out of the
sibling Java repository rather than restating them:

```bash
npm run verify:java-defaults
```

A green run names each interface with the number of field types it permits — seven take a literal,
eight an IRI, and one each a number, a temporal literal and a term with its label — and checks that
every corresponding builder here accepts one and writes it in the shape Java writes. Attribute value
and the five static types take none, and a `withDefaultValue` appearing on any of them fails the run
too. Corpus template 038 carries one field of every shape, so the parity gates above compare the two
libraries on all nineteen at once. CI runs the check against a clone of the Java commit the lock
records. A local run reads whatever the sibling has checked out.

Each library also holds two properties about itself as tests, so a regression fails a build rather
than waiting for a comparison run. Every scalar returns as the string it went in as, over a few
thousand adversarial strings generated from a fixed seed — `YamlScalarRoundTripTest` in Java,
`YamlScalarRoundTrip.spec.ts` in TypeScript. And the compact form reads back to a stable compact
rendering, keeping only the root identifier and carrying none of the nested artifact identity,
model version, version, status or provenance — `CompactYamlRoundTripTest` and
`CompactYamlRoundTrip.spec.ts`. Reading the compact form
has to be asked for on both sides: the ordinary reader refuses it over the absent model version, and
a reader for it is a separate constructor, `YamlArtifactReader(true)` in Java and
`getStrictForCompact()` in TypeScript.

Declared child names are matched against exact metadata keys, not namespace prefixes. Names such
as `schema`, `schemaValue`, `pavilion` and `schema:custom` are legal; `schema:name` remains metadata.
Readers and JSON/YAML writers preserve the child's property IRI. A template child named for a
fixed instance-context prefix (`schema`, `rdfs`, `xsd`, `pav`, `oslc` or `skos`) uses that existing
namespace binding; a conflicting property IRI is rejected rather than rebinding metadata. Elements
retain their independent context scope and existing local property mappings. The Java and
TypeScript round-trip suites, meta-schema fixtures and stored-instance validation tests cover
these names, including raw and composite validation through the resource-server relay.

Both libraries expose `ReservedNames` for schema children and user-entered attribute names.
JSON-LD names beginning `@`, CEDAR instance metadata keys and `__proto__`, `constructor`,
`prototype` are forbidden. The validator checks declared child names and attribute names against
this policy. Instance readers and model mutation paths enforce the same rule;
TypeScript dictionaries also have null prototypes so an exposed-map write cannot silently lose
`__proto__`. Writers reject forbidden entries introduced through those exposed maps.

The meta-schema alone cannot express every model constraint. For example, an attribute-value
field can pass schema validation with `minItems` above zero, although no template can require
attributes that whoever fills in an instance names. The artifact server therefore also reads every
template, element, field and instance it is asked to store with the artifact library's reader, and
renders the model as JSON and in the full YAML form, the forms it serves. It refuses an artifact the
reader refuses or a renderer cannot write, with the reader's or the renderer's message in the
validation report. Every editor and viewer opens an artifact through that reader or its TypeScript
twin, so the server stores nothing they cannot open or it cannot serve.

The checks run only on an artifact the validator accepts, and an instance is still judged against
its template first, so one defect is reported once and readability never stands in for validation.
They work on a copy of the exact document about to be stored, after the server has assigned what a
write assigns, and the renderings are discarded, so the document stored is the one received. A
verbatim write is checked as supplied, and a repair is never refused because the body it replaces
cannot be read. On the production snapshot of 2026-10-25 they refuse nothing the validator accepts:
every artifact the reader reads renders in both forms, and the 17 instances it refuses are already
invalid. Reading and rendering takes a median 0.07 ms for an instance and 0.7 ms for a template,
1 ms and 12 ms at the 99th percentile, and 29 ms for the slowest instance, one of 735 KB. The
measurement is the snapshot read audit's `rendering` summary, retained under
`$CEDAR_HOME/.cedar/audits/2026-10-26-snapshot-read-render/`.

Both libraries' YAML readers refuse a key they do not read, and report it with its path, so a
misspelled key, or a key the form has only for another field type, is refused rather than dropped.
Each reader counts the keys it asks for in every mapping of the document it is given, whether or not
the mapping holds them, and refuses the first key that none of its reads asked for. A mapping whose
keys the document names itself counts all of them as read: an instance's children, its annotations
and an attribute-value field's attributes. The YAML specification's
[Keys Outside the Form](https://metadatacenter.readthedocs.io/en/latest/yaml-spec/core-structure/#keys-outside-the-form)
states the rule and the few keys earlier writers emitted that both readers read past.

The two readers accept the same documents only while they ask for the same keys, and two gates hold
them to that. `CorpusYamlKeyVerifier` records the keys the Java reader asks for in every mapping of
every YAML document in the shared corpus, in `src/test/resources/concordance/yaml-key-vocabulary.json`,
and the artifact library's `./mvnw verify` fails when the record is stale, locally and in CI. The TypeScript library's
`YamlKeyVocabularyConcordance` spec reads every corpus document with its own reader and compares the
keys it asks for with that record, mapping by mapping, once `npm run sync:concordance` has copied it.
After a change to the Java reader, rewrite the record and commit it before syncing:

```bash
# In cedar-artifact-library, using the runbook's Java 17 environment:
./mvnw test-compile exec:java -Dexec.classpathScope=test \
  -Dexec.mainClass=org.metadatacenter.artifacts.model.reader.CorpusYamlKeyVerifier \
  "-Dexec.args=../cedar-test-artifacts --write"
```

Over production, the snapshot read audit writes every artifact as YAML with each library, full and
compact, and reads each rendering with both libraries' readers. Its `yamlParity` summary counts the
eight lanes by type. On the snapshot of 2026-10-25, every artifact either library reads from its JSON
is read back by both readers in all eight lanes, and `--fail-on-disagreement` fails a run in which a
reader refuses the YAML of an artifact the validator accepts.

Ordinary fields may use YAML scalar spellings (`true`, `null`, `yes`, numeric or date-like names)
and YAML structural keys (`type`, `name`, `children`): writers quote where needed and preserve
those names beneath `children`. Attribute-value group keys occupy the surrounding YAML mapping,
so they additionally reserve that container's metadata. Template groups reserve the template
instance envelope; element groups reserve the union of nested and standalone element envelopes:
`type`, `id`, `children`, `name`, `description`, `createdOn`, `createdBy`, `modifiedOn`, `modifiedBy`.
Template-only keys such as `annotations`, `isBasedOn` and `derivedFrom` remain usable as element
group names. Names entered *inside* a group follow the ordinary reserved-name rule, not the
additional envelope restrictions. These restrictions apply to serialized keys, not display labels.

CED validates field settings in the actual parent container and generates a safe fallback key
before suffixing a display name whose prefix or control characters would stay invalid forever.
CEE checks attribute names using the same model policy. Focused regressions cover reader/model
rejection, lossless ordinary names, both element encodings and the two CED naming paths.

The multiple-datatype repair log at `.cedar/repairs/2026-09-25-multiple-types/apply.json` records
one repaired instance and three `blocked-invalid` instances. Those three still need source repair,
even though both readers now consistently reject their datatype arrays; they remain counted in
the roadmap's 64 outstanding primary findings.

The reserved-name corrections passed 1,228 Java tests and 249 shared fixtures, 3,828 TypeScript
tests and the model CI gates, plus CEE's 3,517 domain, 595 unit and 36 Angular coordinator tests.
CED passed 2,518 unit tests, 306 default browser cases and 72 real-sibling CEE/CEF and picker
browser checks (the latter run explicitly with both sibling bundles). Final Java, TypeScript, CEE
and CED CI runs also passed, including CED's real-sibling integration job.

The approved production group-key migration renamed `name` to `name attributes` and `description`
to `description attributes` in five templates, four reusable elements and seven valid instances.
It preserved display labels, field values, property IRIs, identifiers and provenance. Every change
had an exact inverse, a saved original, a Java-validation gate, a strong-ETag conditional verbatim
PUT and exact readback. A live template-dependency search found 13 instances: the seven repaired
sources and six already-invalid sources left unchanged. All six retained exactly the same validation
errors against the patched template. Three of those six still contain legacy groups in structures
that differ from their template; their repair requires an established field mapping.

For the seven repaired instances, all four Java/TypeScript conversion paths agree on JSON content
and generated key order, and both YAML writers produce identical bytes. Template completion makes
all four results valid. Generated JSON before completion is not identical to the stored source;
these checks do not imply that template-free conversion preserves every stored context/default.
The nine repaired schemas also pass all four conversion paths with matching JSON content/order,
byte-identical YAML and valid generated schemas. Original/proposed/readback bodies, dependent
validation results and conversion evidence are retained under
`.cedar/audits/2026-09-25-reserved-name-review/migration-apply/`. Production libraries were not
redeployed by this data repair.

Both template writers always include the canonical optional instance `_annotations` declaration
and its optional `@nest` context mapping. Neither is a required instance property or a child field.
The declaration follows the existing annotation meta-schema; empty value objects, mixed `@id` and
`@value` objects, and extra properties remain invalid. Legacy templates without these declarations
remain readable and acquire them when rendered. Publishing a library does not modify stored
schemas. The annotation backfill uses the existing conditional JSON `PUT ?verbatim=true` path;
it does not require a production library redeploy. Production's model renders retain them under
release 2.9.29: on 2026-10-26 the YAML served for 503 templates declaring `_annotations`, 300 of
them drawn at random from the 4,823 that do, converted back through both libraries with the
declaration and its `@nest` mapping intact. The same check covered the attribute-value group
mappings.

`ops/repairs/annotation_declarations.py` plans only the two missing root declarations, taking
their shapes from Java output verified against TypeScript. It refuses conflicting declarations
and preserves existing property order, requirements, values and metadata. With closed containers,
the additions only relax validation; open containers require live dependent-instance validation.
Never replace a stored template with a complete model rendering merely to add these declarations.

The 2026-09-26 UTC production pass enumerated 4,834 templates and patched 4,826 with verified
readbacks and Java validation. That pass left seven unchanged-document-DOI/null-graph-DOI refusals
and one indexed 404; the seven refusals were recovered on 2026-09-27 as described below. All five
transient DNS/HTTP500 failures succeeded on a checked retry. No instance was written in that pass. All 2,146 live dependents of 290 open-container templates retained their validation results;
the other 4,543 candidates only relaxed closed containers. A retained scan of 150,580 instances
identified 24 annotation-bearing sources, all freshly checked against production: 13 now validate,
11 retain malformed annotations, and all 24 bodies are unchanged. Their unrelated errors are
unchanged. These targeted checks do not constitute a new full instance census.

The older TS package pinned by CED/CEE reads each candidate into the same model, or raises the same
two pre-existing reserved-name failures. Its extra annotation blueprint diagnostic is trace-only in
CEE and does not gate CED loading; adopting the updated package removes that diagnostic. Production
YAML negotiation also succeeds after the patch. Backups, ETags, proposals, dependency checks,
readbacks, the seven blocked IDs and a detailed report are retained under
`.cedar/repairs/2026-09-26-annotation-backfill/`. The repair helper suite passes 707 tests.

The subsequent mechanical instance pass repaired four sources with conditional verbatim writes:
`5efc4ec1-56e8-4aaf-8644-e9ba695e2a2b`, `cc9a5e8d-f9e6-4508-9f05-ed5165735137`,
`98fc343d-1ab0-43c6-91e9-382eb68d4afa` and `89dc2695-4ebb-43df-bd92-a8ed688c0faa`.
The first three lost only the bogus element-instance identifier at `/_annotations/@id`; the citation
also lost an empty optional `/url/0/@id`, and the last instance lost an empty optional project-website
identifier. All DOI annotations and populated values were preserved. Each exact readback validates,
both YAML writers produce identical bytes, all four conversions agree on JSON content/order, and
all four completed instances validate. At that point the HEAL correction still received
`doiCanNotBeAltered` and its readback was unchanged; its recovery is recorded below. All 14
previously prepared value repairs were freshly rechecked; only the project-website case became writable, leaving 13 blocked by other validation errors.
That pass reduced the retained primary pipeline count to 60. Evidence is in
`.cedar/repairs/2026-09-26-annotation-instance-cleanup/`.

The IDG Genetic Construct template `8d140bd2-32ae-4c64-b29f-33d19b09aa46` was then repaired by
removing only `IDG DNA Construct Specifications` from `/properties/@context/required`. Its actual
child is `IDG Genetic Construct Specifications`; the old DNA mapping declaration remains optional.
The sole live dependent, `b7f62bdf-6f51-4623-88e8-aee3a3f84396`, is unchanged. Before the repair it
validated as stored but failed all four completed conversion paths because completion dropped the
unused required mapping. After the conditional template write, both the source and all four
completed outputs validate, generated JSON content/order agree, and YAML bytes match. The patched
template and all four generated schemas validate too. Backups, ETags, inventory, proposals and exact
readback checks are in `.cedar/repairs/2026-09-26-idg-context-requirement/`.
Three instances whose repeatable link fields each held several URLs in one `@id` were repaired
by splitting them into separate entries: `d30f925b-5b96-467e-a4ce-7d97327824eb` (four links),
`5971b91e-5b77-439b-8845-d1be1688637f` (two) and `f5a13f64-525a-4720-b3e1-e6f12dc6ee9d`
(two). The eight URLs retain their spelling and order; no templates changed. Conditional verbatim
writes were read back exactly. All three stored sources and all four completed conversion paths
validate, generated JSON content/order agree, and YAML bytes match. Evidence is under
`.cedar/repairs/2026-09-26-split-instance-links/`.

The source hyperlink in `F097LBY` (`a354e01e-e6a7-4d2c-a846-821d4f57e36f`) was repaired by
removing embedded wrapping double quotes and trailing whitespace. Only that scalar changed. Its
conditional verbatim write was read back exactly; the stored source and all four completed paths
validate, generated JSON content/order agree, and YAML bytes match. Evidence is under
`.cedar/repairs/2026-09-26-unquote-instance-link/`.

Instance `420a25c3-61c6-45c1-aa56-ef59f59a6043` had its approved `Not Applicable` marker
removed from `/Metadata Location/other_study_websites/0/@id`. Stored JSON retains `[{}]` to
satisfy the template's array minimum. Both CEDAR YAML writers omit the empty field entirely;
all four generated JSON documents agree in content/order, and template completion restores the
empty entry and validates in every path. The conditional write's exact readback validates too.
Originals and evidence are under `.cedar/repairs/2026-09-26-empty-not-applicable-link/`.

A dependency audit for making `Source Hyperlink` repeatable in template
`05ce128b-c631-45c8-bfcf-a229ea1fcce5` found 368 instances requiring object-to-array migration.
That initial pass found 356 valid proposed bodies; 12 retained their existing errors: eight country IRIs and four source
links, two also with numeric literals. The proposed template and target F050TUN
(`c59f4f3f-b271-4aae-b568-b6ace06a2406`) pass all four conversion paths, but no production writes
were made because the full dependent migration cannot validate. Retained sources, proposals,
ETags, error comparisons and pipeline results are under
`.cedar/repairs/2026-09-26-repeatable-source-hyperlink/`.

E106TUN (`69714329-b07d-48cd-b497-b1d9da807346`) was subsequently repaired by replacing its
malformed Guardian AMP URL with the verified direct publisher article URL. Only the hyperlink
scalar changed; the conditional write was read back exactly. Stored validation and all four
completed conversion paths pass, generated JSON content/order agree, and YAML bytes match.
The repaired instance also validates against the proposed repeatable-link template, reducing its
remaining migration blockers to 11 (eight country IRIs and three source links, two with numeric
literals). Refresh the full dependency inventory and proposals before that migration. Evidence is
under `.cedar/repairs/2026-09-26-guardian-source-link/`.

F028TUN (`6dd3f965-8a2a-4bcf-8efd-fc692b05da78`) was repaired by replacing the article title
stored as its hyperlink with the matching Webmanagercenter article URL. The publisher's live
headline and the instance's publisher/date agree. The single-scalar conditional write was read
back exactly and validates; all four completed paths validate, generated JSON content/order agree,
and YAML bytes match. Its repeatable-link migration proposal now validates too, leaving 10
migration blockers (eight country IRIs and two source links, both with numeric literal errors).
Evidence is under `.cedar/repairs/2026-09-26-webmanagercenter-source-link/`.

A147LBY (`a597bf7b-89de-4db9-b4b6-6d58fbeebaf4`) was repaired by removing wrapping quotes
and trailing space from its URL and converting `/Longitude/Arc Seconds/@value` from JSON integer
`0` to string `"0"`, retaining `xsd:double`. The two-property conditional write was read back
exactly. The stored source and all four completed paths validate, generated JSON content/order
agree, and YAML bytes match. Its repeatable-link migration proposal now validates, leaving nine
migration blockers (eight country IRIs and one source link with four numeric-value errors).
Evidence is under `.cedar/repairs/2026-09-26-a147-link-numeric/`.

E052ITA (`7a8d2744-6e4b-40fe-a3f9-025b617f7c99`) had the missing `https` restored in its
Bitly link and four Arc Seconds integer-zero values converted to string `"0"`, preserving their
`xsd:double` datatype. The conditional write was read back exactly. Stored validation and all four
completed paths pass, generated JSON content/order agree, and YAML bytes match. The repaired
body also validates against the proposed repeatable-link template, leaving eight country-IRI
migration blockers. Evidence is under `.cedar/repairs/2026-09-26-e052-link-numeric/`.

The eight remaining Niger identifiers were then checked against retained VODANA-MPA snapshots
and source Turtle. Submission 1 (version 1, 2021-09-14) contains their exact raw U+00A0 spelling;
its percent-encoded spelling is absent. Version 2 uses a different namespace and suffix. U+00A0 is
permitted in IRI paths by RFC 3987, while RDF 1.1 uses simple-string IRI equality without additional
normalization. Encoding the stored identifier would therefore change RDF identity. The original model
readers and validator rejected the raw form and accepted the encoded form, establishing an
IRI/URI acceptance mismatch. Production terminology comparisons returned Cloudflare HTTP 403 /
1010, so no live equivalence was established. No production write was made. Historical lookup
and standard references are under `.cedar/repairs/2026-09-26-niger-term-compatibility/`.

The current Java and TypeScript field readers preserve valid RFC 3987 Unicode identifiers.
Java's `FieldInstanceArtifact.jsonLdIdIri()` supplies the exact lexical identifier; `jsonLdId()`
remains a URI compatibility view and may percent-encode characters Java's URI class cannot hold.
JSON/YAML writers use the lexical identifier, and the controlled-term builder accepts
`withIriValue(String)`. Raw and percent-encoded strings remain distinct RDF identifiers. CEDAR's
legacy Draft-04 `uri` format checker admits those IRI characters without changing stored schemas
or values; generic Draft-04 validators may enforce a narrower URI-only interpretation. Artifact
and element-occurrence identifiers retain their stricter reader rules.

A fresh GET-only replay of all eight Niger instances passes stored validation and all four
completed conversion paths; generated JSON content/order agrees and YAML bytes match. Every
output retains the exact source IRI. A fresh dependency inventory also validates all 368 proposed
repeatable-link migration bodies under the updated validator. That pass still required production
adoption of these libraries. Evidence, classpath, originals and outputs are under
`.cedar/repairs/2026-09-26-unicode-iri-library/`; it changed no production artifacts. The migration
subsequently completed on production 2.9.19 as recorded below.

The `Cell` instance `a20e4a8a-81b2-4cbd-8911-29a439b30ed2` now uses the template's
`Publications_title` field and property mapping. Its malformed nested array exactly duplicated
both existing PMIDs and the two existing titles; removing that array preserved every distinct
value. The ETag-guarded verbatim write returned 200 and read back exactly. Stored validation and
all four completed conversion paths pass, generated JSON content/order agrees, and YAML bytes
match. Originals, invariants and readback evidence are under
`.cedar/repairs/2026-09-26-cell-publication-titles/`.

The amphibian template `6530ee0d-23cc-4680-b368-76881372e514` now makes nested
`Taxonomic Coverage / Species of community interest / SpeciesURL` repeatable. A fresh all-version,
all-publication-state search found one dependent instance, `6c064883-14a5-4e5d-95e0-5939f83a14ba`.
Its comma-joined GBIF identifiers were split into two ordered link objects without changing either
URL. The template and instance candidates passed validation before conditional verbatim writes;
both readbacks matched exactly and passed all four conversion paths, JSON content/order agreement
and byte-identical YAML. Identifiers, provenance and unrelated values were preserved. Evidence is
under `.cedar/repairs/2026-09-26-repeatable-species-url/`. The other multiple-URL migrations are tracked below.

The Proteomics template `dad8dc2b-98f7-46d7-9e01-2655a2b3f7c0` now makes the two
`Proteomics General` statistical-processing link fields repeatable. All five dependent instances
were migrated. Target `175b01b7-3f78-43fd-9c26-da1f28015de4` retains its two and three URLs as
separate ordered link objects, and its two stale CEDAR property mappings now match the same named
children in the current template. Inverse-transform checks preserve all other content. The template
and five instance writes returned exact readbacks and pass validation, four conversion paths,
generated JSON content/order agreement and byte-identical YAML.

The COVID Project Content template `f697ab8d-7b71-4d48-9caf-8c256eb8ee13` now makes the
standards-link field repeatable; all 28 dependent instances were migrated after a fresh inventory
and complete preflight. The two URLs in `93af0ae5-2558-4c1a-994d-37603588c0df` are separate,
ordered link objects. On `2b022b0a-6909-4abc-9570-68e0b72cd085`, the stale element name/context
now matches `ZonMW Project Identifier`, retaining its existing element ID and values; the empty
literal in `Project Focus Area` is an empty IRI field. Entirely empty elements remain omitted in
CEDAR YAML, while the verbatim stored body retains its identifier.

SARSLIVA `4ec33287-55d4-4dcd-aacb-c01169561a15` retains its original description with an appended
paragraph labelled `Sarsliva biobank collection` containing the exact sentence formerly in the
service URL. That URL is empty and omitted in YAML. Nine missing biomaterial element-occurrence
IDs were generated; existing IDs and all entered field values remain unchanged. Inverse-transform
checks constrain every change. The template and all 28 instance writes read back exactly and pass
validation, all four conversion paths, generated JSON content/order agreement and byte-identical
YAML. Evidence is under `.cedar/repairs/2026-09-26-covid-links-migration/covid/`; the earlier blocked
preflight remains under `.cedar/repairs/2026-09-26-repeatable-remaining-links/covid/`.

The MONERIS instance `bb782576-ff22-43cb-b46c-2d44a5fcd492` no longer stores the placeholder
`URL oder nix` as a URL. Its Resource Locator is empty and omitted from YAML. The one-item
publication-date array was unwrapped without changing its null value or `xsd:date` type, and four
root context mappings now match the template's exact property enums. The required bounding-box
array now contains one generated-ID element with its required context and four null coordinates;
no geographic values were invented. Inverse-transform checks constrain these changes, and all
remaining populated values are preserved through the four conversion paths. The conditional
verbatim write returned 200 and read back exactly; stored and completed validation, generated JSON
content/order agreement and byte-identical YAML pass. Evidence is under
`.cedar/repairs/2026-09-26-moneris-placeholder/`. No template was changed.

The CA-CORD instance `1835f14f-1894-4f41-ae0f-df2507b2ae02` now uses `codebook_link` and
`data_collect_ints_soc` with their current template mappings. The approved `See link` and `link`
placeholders were cleared; empty link objects are retained in stored JSON and omitted from YAML.
`qualitative_coding_inst` preserves `N/A` as literal text, and the `project_description` and
`stat_weights` context mappings match the template. Other populated values, including the stored
statistical-weight response `2`, remain unchanged. The exact conditional-write readback passes
stored validation and all four completed paths; generated JSON content/order agrees and YAML is
byte-identical. Actual codebook and measurement-scale URLs remain missing: the template's
`requiredValue: true` constraints were not relaxed, and schema-validation success does not supply
that content. Evidence is under `.cedar/repairs/2026-09-26-cacord-link-placeholders/`.

The Recipe Manifest instance `e151afef-95c5-42cb-bcad-95f3c99f06d3` now retains only the
literal `Meow mix` in `dinner-name`, matching its textfield schema. The approved SNOMED identifier
and its `Text < 256 bytes` label were removed. Missing `dummy-before` and `dummy-after` context
mappings now use the template's property IRIs; their `Before` and `After` values are unchanged.
The conditional production write returned 200 and exact readback passed stored validation and
all four completed paths, with identical generated JSON content/order and byte-identical YAML.
Other populated values are preserved. Originals and verification evidence are under
`.cedar/repairs/2026-09-26-dinner-name-literal/`.

The `MetaData metadata` instance `8ae5c275-8564-4461-8548-2090d28ad590` now stores
`Turkish provinces` as the literal value of its textfield `Province`, replacing the approved
vocabulary identifier, label and null-literal combination. This preserves the displayed text;
it does not identify a specific province. Missing `Hypertension`, `Diabetes` and `Hyperlipidemia`
context mappings now match the template. All other content is unchanged. The conditional
production write returned 200; exact readback passes stored validation and all four completed
paths, with identical generated JSON content/order and byte-identical YAML. Evidence is under
`.cedar/repairs/2026-09-26-province-literal/`.

Four approved mixed-value repairs have exact conditional-write production readbacks:

- DQ-RANGE `579f89bf-a260-49ec-a2ec-f1392ab0e1c6`: the Feminine gender and Female terms are
  in repeatable `REQUIRED CODE`; `REQUIRED FIELD` retains one literal `NONE`, with both mappings
  matching the template.
- DATMM CORD-19 `448ee16e-a2c6-4f4e-9855-7165814d3e22`: `dct:language` and its context entry
  are now `Language`; US English retains its identifier and label without a null literal.
- PATH `b88c57ef-cd84-4a1c-bba5-5aa4ad5716de`: three conflicting Burnout URI literals were
  removed from outcome entries. All selected identifiers and labels remain, including the
  separate Burnout entry and the existing repeated selections.
- DALIA `e51100eb-1b28-4c7d-8a4c-eef210c85f71`: MIT retains its identifier and label without
  the approved `asd` literal. The author's `Name` is now `givenName`, retaining its `asd` text.
  Template context mappings and the missing empty `ValueSet Test` element were added; the new
  element has a persisted UUID and no invented field values.

All four writes returned 200. Each stored body passes validation and all four completed conversion
paths; generated JSON content/order agrees and YAML is byte-identical. Inverse-transform checks
prove unrelated source content is unchanged, and all populated candidate values survive every
path. Originals, candidates, write intents and readbacks are under
`.cedar/repairs/2026-09-26-eight-decisions/`. The three FAIR Workflows migrations and the ambiguous
GENASIS URL remain deferred, preserving their sources.

After the 2026-09-27 DOI recovery and repeatable-link migration, the retained primary pipeline
count under the latest libraries is 27: annotations 7, malformed/empty IRIs 10, mixed values 5,
multiple datatypes 3, numeric literals 2. Of these, 23 have known narrow corrections blocked by
unrelated validation errors and 4 remain deferred for an agreed field migration or URL destination.
These are targeted updates, not a fresh full instance census.

The repeatable-link migration completed on production 2.9.19 on 2026-09-27. A fresh all-version,
all-publication-state inventory found 368 dependents of VODAN-COVID-Migrants-Tunisia
`05ce128b-c631-45c8-bfcf-a229ea1fcce5`. Before any writes, every candidate passed the deployed
validator and all four local Java/TypeScript conversion paths. Only `Source Hyperlink` changed:
the template field became an array with `minItems: 1`; every instance's existing object became
one array entry, except F050TUN (`c59f4f3f-b271-4aae-b568-b6ace06a2406`), whose approved pair of
URLs became two entries. Whole-document inverse checks preserve all other values, context
mappings, identifiers and provenance.

The template and all 368 conditional verbatim writes returned 200 with exact readbacks. The first
instance write exercised a previously blocked Niger Unicode identifier. A final fresh inventory
was unchanged, and every stored instance validated through production against its actual stored
template. All four completed conversion paths validate; generated JSON content/order agrees and
Java/TypeScript YAML is byte-identical for every instance. Production YAML downloads for all eight
Niger instances preserve the exact Unicode country IRI and pass both library readers plus template
completion. No new deployment was required and no DOI or field value was removed.

Private originals, ETags, candidates, remote validation reports, write intents/responses, final
readbacks and conversion outputs are retained under
`$CEDAR_HOME/.cedar/repairs/2026-09-27-repeatable-source-hyperlink/`. The schema declaration backlog
remains 46; the eight Unicode cases no longer await backend deployment verification. Production
terminology access and adoption by other editor consumers are separate checks.

The TypeScript standalone attribute-value writer emits Java's `type: array`, `minItems: 0`, `items`
envelope, while retaining compatibility with the historical unwrapped input. Nested groups keep
one wrapper. Numeric YAML and schema JSON formatting follow Java 17's decimal selection, including midpoint,
subnormal and bounded-integer rounding behavior; simply expanding JavaScript's decimal spelling
is insufficient. A differential check covered 208,072 positive finite bit patterns without a
spelling or value discrepancy. Both libraries test 1,658 retained bit-pattern fixtures with both
signs, including the reported `-1.2345e21` case. The Java fixtures are verified against its live YAML
writer, and the TypeScript fixtures check emitted bytes and numeric readback.

Both readers make the same compatibility concession for `$schema`: an artifact root must carry the
canonical draft-04 URI, while a nested legacy field or element may omit it on input. Both writers put
the canonical declaration back, so a read-render cycle repairs the omission. An explicit wrong or
non-text declaration remains an error. The artifact server requires the wire declaration on both
ordinary and verbatim writes, including inherited omissions. A client can use a model read-render
cycle to restore it before submission.

Two deliberately harmless reader differences remain. A document with `modelVersion` only at its root
and none on its children is accepted by Java and refused by TypeScript; it is a hybrid neither writer
emits, because authoring form is compact throughout and stored form is full throughout. An empty array
inside an instance is classified as an empty multi-instance field by Java and an empty list by
TypeScript, while both emit the same bytes for it.

<a id="known-gotchas-and-fixes-the-expensive-ones"></a>

## Troubleshooting

- **Browser blocks login with a cert error, but `curl` works** → the local TLS **leaf certs
  expired**. The `*.metadatacenter.orgx` sites are served by nginx with self-signed leaves issued by
  the CEDAR CA. The CA lives in `$CEDAR_CA_HOME` (`$HOME/CEDAR/CEDAR_CA`), is valid ~10 years,
  and is already trusted in your login keychain — but the **leaves last only ~824 days** and Chrome
  hard-blocks an expired cert (won't even offer "proceed"). `curl -sk https://cedar.metadatacenter.orgx/`
  still returns 200 because `-k` ignores expiry, which is the tell. Diagnose:

  ```bash
  echo | openssl s_client -connect cedar.metadatacenter.orgx:443 -servername cedar.metadatacenter.orgx 2>/dev/null \
    | openssl x509 -noout -dates
  ```
  Fix — re-issue every subdomain leaf from the existing CA and reload nginx (do **not** regenerate the
  CA itself: `cert ca` would force re-adding it to the keychain; only the leaves expire):

  ```bash
  export CEDAR_HOME=$HOME/CEDAR
  CEDAR_CA_HOME=$CEDAR_HOME/CEDAR_CA
  SSL=/opt/homebrew/etc/nginx/cedar/ssl
  cp -r "$SSL" /tmp/cedar-ssl-backup                          # optional but wise (reversible)
  cedarcli cert setup                                          # safe to repeat; preserves CA state
  cedarcli cert domains --force                                # renew all leaves (SAN preserved, 824 days)
  for d in "$CEDAR_CA_HOME"/certs/*/; do sub=$(basename "$d"); tgt="$SSL/$sub"; [ -d "$tgt" ] || continue;
    crt=$(ls "$d"*.crt | head -1); cp "$crt" "${crt%.crt}.key" "$tgt/"; done   # install into nginx ssl dirs
  sudo "$(brew --prefix)/bin/nginx" -s reload                 # nginx master runs as root → needs sudo
  ```
  Notes: `cedarcli cert domains` writes leaves to `$CEDAR_CA_HOME/certs/<subdomain>/`, but nginx reads from
  `$SSL/<subdomain>/` — hence the copy step. The subdomain dir names match on both sides. Skipping the
  `--force` option protects existing leaves from accidental replacement. Renewal keeps the CA issuance
  history and writes each replacement atomically, so a failed OpenSSL command leaves the prior leaf in
  place. The reload is the only step that needs your password (the master is a root process; there is no
  passwordless sudo).

- **Homebrew refuses to install or start MongoDB** → `Refusing to load formula
  mongodb/brew/mongodb-community@8.0 from untrusted tap mongodb/brew`. The formula comes from
  MongoDB's own tap, which Homebrew loads only once it is trusted, and `@8.0` also loads the
  unversioned `mongodb-community` formula. Trust both, or the whole tap with `brew trust mongodb/brew`:
  ```bash
  brew trust --formula mongodb/brew/mongodb-community@8.0
  brew trust --formula mongodb/brew/mongodb-community
  ```
  Until then `startmongo.sh` starts the installed `mongod` directly, and `stopmongo.sh` stops it.

  A `mongod` whose executable is under `~/.embedmongo` belongs to an embedded test run, not the
  native stack. An abnormally terminated test JVM can leave one behind with its ephemeral loopback
  port still open. On macOS, a later wildcard listener can acquire that same numeric port, so a test
  request aimed at loopback may reach the orphan instead of the intended server. Such an orphan's
  parent is PID 1; a mongod with any other parent belongs to a test still running, perhaps in
  another session. Inspect and remove the orphans with:
  ```bash
  cedarcli test status
  cedarcli test cleanup
  ```
  The detector identifies the executable path and deliberately excludes the native MongoDB.
  `cedarcli test cleanup` stops only orphans, and `--all` also stops the mongods of tests still
  running. Every test-bearing Maven command run by `cedarcli` refuses to start while an orphan
  remains, and after the command finishes it waits only for the stores under its own build
  temporary directory to stop. The release preflight fails on an orphan and warns about the stores
  of tests still running.

- **Keycloak won't start** → wrong JDK. Pin `JAVA_HOME` to 17 with `export JAVA_HOME=$(/usr/libexec/java_home -v 17)`. Symptom: `Failed to start
  caches … getSubject is supported only if a security manager is allowed`.

- **Keycloak startup diagnostics** → `cedarcli native start keycloak` launches it with detached
  input and redirects its console output to `$CEDAR_KEYCLOAK_HOME/log/cedar-console.log`. Read
  that file if port 8080 does not come up. The background JVM must not inherit the CLI's captured
  output pipe: that would keep the command waiting for EOF after the launcher exits and let CLI
  cancellation kill the otherwise healthy service.

- **Legacy core OpenSearch (Homebrew) stuck in `error`, port 9200 closed** → Homebrew upgraded its `openjdk` to
  25, which OpenSearch 2.19 cannot run on (`JvmErgonomics` parse failure, `jdk.incubator.vector`
  warning). Fix — point OpenSearch at JDK 17 in the launchd environment `brew services` inherits:

  ```bash
  launchctl setenv OPENSEARCH_JAVA_HOME "$(/usr/libexec/java_home -v 17)"
  brew services restart opensearch
  # verify: nc -z 127.0.0.1 9200 && curl -s localhost:9200/_cluster/health
  ```
  `opensearch-env` checks `OPENSEARCH_JAVA_HOME` before `JAVA_HOME`. `launchctl setenv` lasts the
  login session; for permanence add it to a login item (editing the brew plist won't stick — brew
  regenerates it).

- **Profile vars empty** → you sourced `cedar-profile-native.sh` before exporting
  `CEDAR_HOME`. Export it first.

- **A microservice shows `down` in status with no jar** → that server was never built. Build it:
  ```bash
  mvn -o -f $CEDAR_HOME/cedar-<name>-server/pom.xml install -DskipTests   # -o = offline; drop it if a dep is missing
  # or: cedarcli build java
  ```
  (Seen unbuilt in this environment: repo, openview, monitor.)
  `resource`/`user`/`artifact`/`terminology`/`group` are the core for login + workspace.

- **A service starts then dies with `no main manifest attribute, in …-application.jar`** → the jar is
  a thin jar (built without the shade/assembly step), so it has no runnable `Main-Class`. Rebuild that
  one server to produce the fat jar, then restart it:
  ```bash
  mvn -o -f $CEDAR_HOME/cedar-<name>-server/pom.xml install -DskipTests
  cedarcli native start microservice <name>
  ```
  (Seen on `repo` in this environment.) Different from the case above: the jar exists, it just isn't
  a runnable artifact.

- **A Maven build "succeeds" but a later step behaves as if code never changed** → the build was
  piped through `head` or `grep -m`. When the reader closes early, the writing `mvn` takes SIGPIPE
  and can die mid-reactor while the shell still reports a clean exit. Never pipe `mvn` through a
  reader that can exit early. Redirect the full output to a file and grep the file afterward.

- **A build seems to "take forever" for a task that should finish in seconds** → suspect the monitor,
  not the build. First estimate the real cost — a single-module or few-module `install -DskipTests`
  is seconds; only the full reactor is minutes — then check the actual state directly (the
  target jar's mtime, `pgrep` for the real `mvn`/`java`) rather than waiting on a loop. Two traps that
  make a finished build look stuck forever: `mvn -q` suppresses the `BUILD SUCCESS`/reactor-summary
  line, so any `until grep "BUILD SUCCESS"` wait can never fire (don't use `-q`; redirect full output
  to a file); and a `pgrep -f` for the build often matches your own wait-loop's command line, so the
  loop sees "still running" and waits on itself. When a wait outlives the estimate by an order of
  magnitude, verify the underlying artifact — do not keep waiting.

- **A test fails with `Failed to bind to 0.0.0.0:90xx` while the dev stack is up** → that test boots
  its server on a real dev port instead of asking the OS for an isolated listener. Every booted test
  must redirect its application and admin ports through
  `CedarEnvironmentSource.setOverride(...)` to `0`; obtain the allocated application port from
  `DropwizardTestSupport.getLocalPort()`. In-process HTTP stubs likewise bind to `127.0.0.1:0`, start,
  and then inject their allocated port. Port `1` is reserved for a dependency that must be
  unavailable and is never a listener.

- **`UnitOfWorkAwareProxyFactory` or other startup code fails only in a non-interactive shell** →
  that shell did not pin `JAVA_HOME` to 17 (the zsh pin is interactive-only), so the build or run
  used the machine default JDK 23/25. Export `JAVA_HOME=$(/usr/libexec/java_home -v 17)` explicitly
  in scripts and background commands. The helper scripts here already do this. The native
  controller refuses rather than running on the wrong JDK, reporting `CEDAR needs JDK 17, and
  <path> reports 23`, so this symptom belongs to `mvn`, `npm` and anything else started outside
  `cedarcli`.

- **A server rebuilt against a stale `cedar-parent` misbehaves subtly** (for example an unshaded jar
  with no `Main-Class`, or an old managed dependency version) → `cedar-parent` was not installed
  before the server was built. Always build in dependency order: `cedar-parent` first, then
  `cedar-microservice-libraries`, then the servers. `cedarcli build java` does this for you.

- **PFAS lookups return `503` and the bridge's `comp-tox` health message says the registry is not
  loaded** → the EPA CTX API is unreachable, and there is nothing to fix locally. The registry loads
  asynchronously from `https://comptox.epa.gov/ctx-api/`, and the loader retries forever with
  exponential backoff up to ten minutes. Confirm it is upstream with the same call the server makes:

  ```bash
  curl -sS -D- -o /dev/null -H 'Accept: application/json' -H "x-api-key: $CEDAR_COMP_TOX_API_KEY" 'https://comptox.epa.gov/ctx-api/chemical/list/chemicals/search/by-listname/PFASSTRUCTV5'
  ```
  An Apache `503 Service Unavailable` in `text/html` is EPA's load balancer with no backend — their
  whole data plane, not just this list, while `https://comptox.epa.gov/ctx-api/docs/chemical.json`
  keeps serving. The API itself has not moved: that spec still declares this exact path, the
  `x-api-key` header, and `https://comptox.epa.gov/ctx-api` as its server.

  The bridge **stays healthy** throughout, deliberately. CompTox is one of its eight resources, the
  other seven are unaffected, and the two PFAS endpoints already answer `503` with a `Retry-After`
  derived from the loader's next attempt — so nothing is hidden. The condition is reported in the
  health *message* instead, which names the attempt count and last error:

  ```bash
  curl -sk http://localhost:9115/healthcheck | python3 -c 'import sys,json;print(json.load(sys.stdin)["comp-tox"]["message"])'
  ```
  This used to fail the check, which meant an EPA outage made `cedarcli native health` exit
  non-zero and blocked the full gate below on a third party. A health check answers "should traffic
  reach this instance", and for a dependency the loader will retry forever the answer is yes.

- **The whole stack is green, but real requests 500 (often with `NoClassDefFoundError`), or a
  service answers as an older build would** → a backend service is **`STALE`**: running a jar older
  than the one on disk, and that jar can be a *broken* build, not merely old code. A parallel
  session or an interrupted `restart` can start a service from a half-written or unshaded jar — one
  whose shade dropped a class, say Guava's
  `com.google.common.cache.RemovalCause` — and it boots and passes `/healthcheck`, then throws on the
  first request that needs the missing class (seen as a 500 on `GET /folders`, which breaks the whole
  dashboard). `health` cannot catch this: a stale service is still healthy. So **confirm no backend
  service is stale before trusting the stack for anything**, not only after your own redeploy — another
  session may have restarted it under you, which is exactly how this happened. The check is one line:

  ```bash
  cedarcli native status | grep STALE \
    || echo "every service current"
  ```
  Restart the offender by name so it loads the current jar, and re-check that its **BINARY** column
  reads `current`:
  ```bash
  cedarcli native restart microservice <name>
  ```
  If you suspect the *current* jar is itself a partial build, confirm it is a sound fat jar before
  restarting into it: `unzip -l <app>.jar | grep -c RemovalCause` should be non-zero, and the jar
  should be ~130 MB, not a few MB (a thin jar has no `Main-Class` and dies at start instead — a
  different, louder failure covered above).

  An old jar can return 200 while behaving differently from current source. Check binary identity
  before debugging that mismatch; a missing expected log line is a clue, not proof by itself.

## Cedarcli (Headless Invocation)

Without the shell alias, use the CLI's shell entry point, which activates its virtualenv. The
selected mode must already be recorded; the CLI loads its profile and JDK internally:

```bash
export CEDAR_HOME=$HOME/CEDAR
bash "$CEDAR_HOME/cedar-cli/cli.sh" <command>
```

The `docker` group covers build, validation, Docker-aware status, per-stack start/stop, one-time
network/certificate setup, and destructive removal. Native `start` and `stop` manage infrastructure
and the application groups without terminal automation. The `native` group exposes application
status, health, logs, restart, and the continuously refreshing status view.

Native restart accepts the same application groups as start and stop: `microservice <name>`,
`microservices`, `frontend <name>`, `frontends`, and `frontend split-frontends`. `restart all`
restarts every managed application while infrastructure stays running. The old no-argument
`restart` and flat service lists (`restart repo ui-openview`) remain compatibility aliases.
Hybrid mode permits only frontend targets. A service that will not stop, such as one whose port
another process holds, is reported and refused again by the start that follows; every other service
is still started, and the command exits non-zero.

## Building CEDAR

`cedarcli build java` is the authoritative full build. It compiles and installs the whole Java
stack in dependency order: parent, then the libraries and the servers in one reactor, then clients. Inside a single repo,
`cedarcli build this --wd "$PWD"` builds just that repo. The CLI loads the selected profile and pins
JDK 17 for these child processes.

**Use the Maven wrapper.** The Java repository wrappers pin `mvnw` to 3.9.16; CI and `cedarcli` use it.
The script downloads Maven into `~/.m2/wrapper` on first use. Use `./mvnw` for direct commands
inside a repository; external `-f` invocations may require `mvn`. Container jar-fetch stages use
`MAVEN_BUILDER_VERSION` from `cedar-images-base.sh`; the build toolchain stays outside runtime images.

If local installs send snapshot metadata to a legacy Sonatype staging URL and report HTTP 402,
check the active repositories in the workstation's Maven settings. A releases repository should
disable snapshots. For an installation with shared personal settings, the native development
profile can instead select the CEDAR repository list for local `clean install` commands. Add the
following to that installation's `$CEDAR_HOME/set-env-internal.sh` if needed.

```bash
if [ "$CEDAR_PROFILE" = develop ] && [ -z "${CEDAR_MAVEN_BUILD_SETTINGS:-}" ]; then
  export CEDAR_MAVEN_BUILD_SETTINGS="$CEDAR_HOME/cedar-parent/.m2/nexus-settings.xml"
fi
```

The file replaces Maven's user settings for those builds, including mirrors, proxies and server
credentials. Choose an absolute path to a suitable local settings file if those are required.
Keep credentials out of source control. Check `cedarcli build java --dry-run` for `--settings`,
then confirm an online install no longer contacts the staging repository. Leaving the variable
unset preserves Maven's default selection. Direct wrapper and publication commands are independent.

The enforcer requires Java `[17,18)` and CI requests major version 17; runtime images pin an exact
Temurin build. Framework/toolchain changes are tracked in the backend roadmap.

The CLI build runs the Java test suites by default: every Java repo is built with
`./mvnw clean install`, so a green `cedarcli build` means its unit and embedded integration suites
passed as well as compiled. `cedarcli build java` and `cedarcli build all` build the libraries and
the servers in one Maven reactor, through cedar-project's `libraries` profile, which adds
cedar-libraries to its modules. With tests, the artifact library's `./mvnw verify` runs its three corpus
verifiers against `$CEDAR_HOME/cedar-test-artifacts`, as its CI does. The build first checks that
the corpus is present and fails if it is not, because Maven would otherwise skip the verifiers
silently. A local build still omits three checks that only CI runs: the
meta-schema regeneration check in `cedar-model-validation-library`, the provided-libraries host
check in `cedar-keycloak-event-listener`, and the `-Popensearch-it` suites. The default suites are backend-free, so nothing needs to be up. The
seven build commands that can reach Java — `this`, `parent`, `libraries`, `project`, `clients`,
`java`, and `all` — accept the paired `--tests` / `--skip-tests` option; use `--skip-tests`
explicitly for a fast compile/install loop. Frontend-only build commands do not expose an inert
Java-test option.

**Bounded parallel Maven builds.** `cedarcli build java` passes Maven one reactor thread per
detected CPU, at least one and capped at sixteen, so a plain build uses the whole machine: `-T 16`
on the 16-core workstation. There the 76 full builds with tests between 2026-10-20 and 2026-11-15
took a median of 274 seconds; the last of them spent 250.5 of its 274.6 seconds in `cedar-project`.
`--jobs N` overrides the count with `-T N`, and `--jobs 1` retains serial execution.
Frontend builds have separate repository and worker budgets: three jobs on hosts with at least
sixteen logical cores, two on smaller hosts, unless `--jobs` overrides it. See
[frontend concurrency](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates).
Maven schedules modules by
its dependency graph inside each reactor. `cedarcli build java` runs three reactors in order,
each in its own Maven process: cedar-parent, then the libraries and the servers together
(`./mvnw clean install -Plibraries` in cedar-project), then cedar-clients. The one reactor lets a
server's library chain start as soon as the core, config and model libraries are installed, rather
than after every library's tests. A cedar-project checkout without the profile is refused, because
Maven 3 would only warn and build the servers against whatever libraries `~/.m2` holds.
`cedarcli build libraries` and `cedarcli build project` still run their own reactors. The
embedded-Mongo guards surround each Maven process. Test classes remain serial
within each test JVM; Maven thread count does not enable JUnit concurrent execution.
Surefire runs `cedar.test.forkCount` test JVMs per module at once, a property `cedar-parent` sets
to 1. Each JVM is reused for the classes Surefire assigns it, so a test class shares the
process-global environment, the service singletons and the embedded stores only with the classes
in its own JVM, and every JVM starts its stores on ports the OS assigns. Any count is therefore
safe, and the choice is one of speed. A module tested on its own gains from more: the artifact
server's suite took 47 seconds in one JVM and 28 in four with `-Dcedar.test.forkCount=4`, all
2,058 tests passing each time. The full build loses: it already tests up to sixteen modules at
once, and took 270 seconds with a quarter of the cores per module against 220 with one (measured
2026-11-24). A test that writes outside the JVM, such as the admin tool's export and import
directories, takes a path of its own per JVM from `${surefire.forkNumber}`. The resource
application sets its own count, as described below.
Embedded MariaDB instances use private extraction and data directories beneath the
executable build scratch space, even when Maven workers share `java.io.tmpdir`.
CLI command timings and exit codes are retained under `.cedar/build-reports/`. Each Maven command's
record also carries a `testSummary`: each module's test totals, each failing class and test with its
message, the goal and module that failed, a fork Surefire killed, and an unmet coverage floor. A
failed build's diagnostics sweep its workspace only when the workspace lies inside the temporary
directory the build was given, and the failure manifest's `workspaceSwept` says whether it did.
The source guard fingerprints build profiles and frontend build tooling within the
mixed-purpose `cedar-development` repository; concurrent audit, repair and documentation
work there does not invalidate a build. Other repository source guards remain in force.

**Resource test JVM isolation.** The resource application distributes test classes over
four reusable Surefire JVMs. Each JVM retains serial JUnit execution, keeping the
process-global CEDAR environment, service singletons and class cleanup isolated. HTTP
fixtures request OS-assigned ports. Each JVM has its own Neo4j store, and every class in that JVM
shares it: `EmbeddedCedarNeo4j` keeps one static harness, seeded once, so data and jobs one class
leaves behind can reach the next class's assertions. Surefire writes
class-specific reports, and each class is assigned to one fork. The module's Maven property
`cedar.resource.test.forks` defaults to four, whatever the host's core count, and takes the place
of `cedar.test.forkCount`; setting it to one restores its serial diagnostic path. Four were chosen on 2026-11-16, when the
module's suite took 83.9 seconds at four forks against 120.5 at two, run back to back on one copy of
the sources, with all 1,354 tests passing both times. `--jobs 1` controls reactor
threads alone and does not override this module property.

A sweep on 2026-09-25 extended these measurements past eight threads, with two resource test
JVMs throughout. The suites have grown since, so the sweep shows how the build scales with threads
rather than how long it takes now:

| Maven threads | Full build seconds | `cedar-project` seconds |
| --- | ---: | ---: |
| 2 | 304.9 | 283.4 |
| 8 | 172.7 | 156.8 |
| 12 | 170.5 | 154.1 |
| 16 | 165.8 | 150.0 |

Every setting passed. The sixteen-thread run's Surefire reports held 495 class summaries and
5,596 tests, with zero failures or errors and 12 skips. Past eight threads the gain is small.
Most of the remaining time lies inside a few long server test modules, which more reactor
threads cannot shorten. Sixteen threads was nonetheless the fastest setting, and it is the
default this workstation now receives. Each setting was measured once, so a difference of a
few seconds is within noise. Reports: `.cedar/build-reports/20260925T142927Z-e311b7bd.json`,
`20260925T143456Z-7b2104dd.json`, `20260925T143833Z-2e8b3674.json` and
`20260925T144130Z-1bb25430.json`.

**Build temporary storage must permit execution.** `cedarcli` creates a private, unique
workspace per Maven task or frontend build under `$CEDAR_HOME/.cedar/build-tmp/`, and probes
execution permission before running it. Isolated frontend copies and their npm debug logs live
there, and `TMPDIR`, `TMP`, and `TEMP` point to its scratch directory. npm's download cache is the
exception: every isolated frontend build shares `$CEDAR_HOME/.cedar/frontend-npm-cache`, so each
package is downloaded once rather than by every build. npm checks each package against its lockfile
hash as it leaves the cache. Deleting the directory is always safe and costs only the next build's
downloads. Maven builds also receive
`java.io.tmpdir` through child-scoped `JAVA_TOOL_OPTIONS`, so Surefire/Failsafe JVMs and embedded
Redis use the same executable storage. This works when system `/tmp` is mounted `noexec` and
does not change the environment of running services. Normal completion, failures and handled
interruptions remove the workspace after subprocess cleanup; a killed CLI or host crash can leave
an orphan directory, which should be removed only after checking that no build owns it.

The workspace also has to be short. A Unix domain socket path cannot exceed 103 characters, and a
build's embedded MariaDB names its socket inside that workspace, so a root longer than 60
characters leaves a Java test unable to start its database. The CLI measures the root it derives,
and places the workspace beside the user's home when `$CEDAR_HOME` is too deep to hold a socket.
A release is the case that reaches this, because it exports its own attempt workspace as
`$CEDAR_HOME`.

If `$CEDAR_HOME` is also on a `noexec` filesystem, set `CEDAR_BUILD_TMPDIR` to an absolute path
on a writable, executable filesystem in the build invocation environment. An explicit override is
taken as given rather than replaced, so the CLI refuses one that resolves beyond that same 60
characters and names the limit. Keep unrelated JVM options; remove competing `-Djava.io.tmpdir`
settings from `MAVEN_OPTS`, `JDK_JAVA_OPTIONS` or `_JAVA_OPTIONS` and use this override instead.
Direct Maven invocations outside `cedarcli` do not receive this configuration. Test reports remain in the repositories' normal `target` directories.

Immutable train assembly and snapshot publication use `-DskipTests`; verify source through the
default CLI build or repository CI. Release validation runs Maven tests for the release variant
and skips them for the next-development variant; see [the release procedure](RELEASE-RUNBOOK.md#running-the-release).

After changing managed dependencies or shared build configuration, install `cedar-parent`, then
libraries, then consumers. Otherwise consumers can compile with stale parent configuration.

When invoking Maven directly, never pipe its output through a reader that can close early (`head`,
`grep -m`). A closing reader sends SIGPIPE to `mvn`, which can end the reactor early while the shell
reports success. Redirect the full log to a file and grep the file.

**Use `clean` when rebuilding a server after a shared-library change.** An incremental shaded jar
can retain old dependency classes despite a successful build, fresh jar timestamp and `current`
binary status. Inspect an affected class inside the jar:

```bash
unzip -l cedar-artifact-server/cedar-artifact-server-application/target/*-SNAPSHOT.jar \
  | grep 'org/metadatacenter/server/jsonld/LinkedDataUtil.class'
```

Shade preserves dependency-entry timestamps, so an unexpectedly old class is a stale-byte clue.
Run `./mvnw clean install` in the consumer. `cedarcli build java` already includes `clean`.

Packaging is centrally managed. The shade plugin configuration lives once in `cedar-parent`'s
`pluginManagement` as the `cedar-shade` execution, guarded by the `cedar.shade.phase` property
("none" by default). A server opts in by setting two properties in its application pom:

```xml
<cedar.shade.phase>package</cedar.shade.phase>
<cedar.shade.main.class>org.metadatacenter.cedar.<name>.<Name>ServerApplication</cedar.shade.main.class>
```

A packaging change is therefore a one-line edit in `cedar-parent`, not eleven edits. To verify a
shaded jar is sound: it holds exactly one merged `META-INF/.../Log4j2Plugins.dat` (~22 KB, not the
~700-byte single-artifact version), a `Main-Class` in its manifest, and `java -jar <jar>` boots with
no `StatusLogger` "Unrecognized format specifier" errors.

Only the deployable modules shade. The shared libraries publish thin jars — as of 2026-08-26,
the two HTTP parameter-constant classes formerly released from `cedar-rest-library` live in
`cedar-model-library`, and the REST library is retired from the build and release trains.
`cedar-config-library` and `cedar-core-library` likewise publish only their own classes. Before the
thin-jar cleanup these libraries declared the shade plugin themselves, so `cedar-config-library`
shipped 12,516 classes, and `createDependencyReducedPom`
dropped the bundled dependencies from the published pom, leaving a consumer to resolve Jackson, Guava
or another CEDAR library out of whichever jar its classpath reached first. Keep a library thin: its
pom should declare what it uses and publish that, so every consumer resolves each dependency from the
artifact that owns it.

## How the REST API Changes

CEDAR ships one version of its REST API. There is no path segment, no media-type parameter and no
version header, and none is planned: a correction to a status code, an error body or a route replaces
the old behaviour for every caller at once, and the clients move in the same release.

That is already the policy in practice. Requiring `If-Match` on artifact updates turned a request that
answered 200 into one that answers 428, and it shipped without an opt-in. Adding a version mechanism
now would describe a caution the estate does not otherwise exercise.

What the policy asks in exchange is that a breaking change is deliberate and swept. A change to what a
client receives moves in one release together with the Template Editor, the embeddable editor, the four
MCP servers under `mcp/`, `cedar-cli`, and the `ops/e2e` suites. The REST smoke's pinned inventory in
`rest/expected-checks.json` names every expected check, so regenerating it with `--update-inventory`
turns the sweep into a diff to read rather than a search to conduct.

Two consequences worth stating. External callers hold API keys and get no migration window, so a
breaking release needs a note that reaches them. And a correction that can be made additively should
be: adding a field to an error body, adding a `GET` alongside an existing `POST`, or sending a
header nobody reads yet costs no caller anything and needs no release to be coordinated around it. A
rename is not additive in this sense, because the [REST Naming Convention](#rest-naming-convention)
deletes the old name in the same change.

The committed `swagger.json` and `swagger.yaml` in each server are the machine-readable side of the
same contract. The shared `NullableEnumSchemaFilter` preserves the enum values and adds JSON null
when the source declares a nullable enum: OpenAPI 3.0 `nullable` alone does not extend an enum.
It runs on both generated copies and changes documentation only. Maven regenerates them from the resource annotations and `src/main/swagger/openapi-base.yaml`
during `process-classes`, writing the same document into `src/main/resources` and onto the classpath,
so the tests and the jar of a build always carry the document that build produced. A source change
and its generated documents belong in one commit. Adding an
OpenAPI-only `@RequestBody`, response `content`, or documentation schema does not change JAX-RS body
binding, content negotiation, Jackson serialization, or an HTTP status. It does change regenerated
client source: an untyped `Object` or `void` result can become a concrete return type, and a formerly
implicit body can become a typed method argument. Treat that as an SDK compatibility change even when
the bytes on the wire did not move. Never add a JAX-RS method parameter merely to make the generator
see a body, and keep open JSON-LD artifacts open with `additionalProperties: true` rather than publishing
a closed schema the server does not enforce. Focused `OpenApiContractTest` classes pin the high-value
request and response schemas in resource, artifact, group, messaging, and worker server CI.
`cedarcli check openapi` also checks that every URL placeholder has a required path parameter and
that every declared path parameter occurs in the URL. It resolves shared parameter references and
operation overrides, so a phantom argument cannot silently enter a generated client.

### REST Naming Convention

Every route follows one set of naming and shape rules, so that a caller who has learned one CEDAR
server can predict the next. The core create, read, update and delete routes already follow them.
A route that does not is moved onto them, and the backend roadmap tracks the routes still to move.

Names follow four layers, each consistent within itself:
- A literal path segment is a lowercase kebab-case noun: `/template-instances`, `/value-sets`,
  `/api-keys`.
- A query parameter is snake_case: `resource_types`, `folder_id`, `source_acronym`. A parameter
  that takes several values takes them comma-separated in one parameter, and a boolean is `true` or
  `false`.
- A JSON body property is camelCase: `folderId`, `uiPreferences`, `notificationStatus`. The JSON-LD
  keys of an artifact belong to the model and are outside this rule.
- A path variable is named for what it holds. `{id}` is the identifier of the resource the path ends
  at, a parent the path passes through is `{<kind>_id}`, as in `/users/{user_id}/api-keys/{id}`, and
  a value that is not an identifier is named for what it is, such as `{acronym}`, `{server}` or
  `{column}`. A path variable's name never travels on the wire, so renaming one changes only the
  OpenAPI document and the argument names of a client generated from it.

One concept has one name everywhere. A term IRI is `term_iri` in a query and `termIri` in a body, a
property IRI is `property_iri` and `propertyIri`, and a version identifier is `version_id` and
`versionId`. A parameter never carries two meanings. Where a path would hold the caller's own
identifier, it also accepts `me`, as `/users/me` and `/membership/me` do.

Methods mean what HTTP defines. `GET` reads, `POST` creates or acts, `PUT` replaces a whole
representation, `PATCH` changes part of one, and `DELETE` removes. A partial update is never a
`PUT`, and a read is a `POST` only when its query outgrows a URL, as `POST /logs/query` and
`POST /search` do. An operation's inputs travel in its body, and query parameters only filter, page
or shape a read.

A change to one resource's state is a `PATCH` on that resource. Making a folder open, for example, is
`PATCH /folders/{id}` with `{"isOpen": true}`. `/command/*` holds only operations that span several
resources or start a job, such as copying, moving and reindexing, and each is a flat verb-noun name
under `/command`.

The rest of a route's shape is fixed as follows:
- Artifact, folder, group and category paths accept the bare UUID, a matching type-qualified selector
  such as `groups/UUID` encoded as one segment, or the full stored IRI encoded as one segment.
  These addresses share the stored identity, authorization and ETag, including group membership and
  category permissions and ownership transfer. A wrong-type selector is a 400. Full IRIs are never
  rewritten to the current host; UUIDs resolve only within the deployment's configured namespace.
  Responses retain full IRIs. The `/categories/root` and `/categories/tree` reads and built-in group
  and root-category protections remain in force. JSON-body identifier contracts are unchanged.
  User routes accept their Keycloak UUID and the caller alias `me`; terminology routes use the
  identifier named by their parameter.
- A listing pages by `limit`, from 1 to 500 with a default of 100, and `offset`, with a default of
  0, and refuses `page`, `pageSize` and `page_size`. A listing that grows while it is read may page by
  `cursor` instead. A limit out of range is refused, never adjusted.
- A time is an ISO-8601 instant. A filter on a field is `<field>_after` and `<field>_before`, as with
  `modified_after`. A window over the data itself is `from`, inclusive, and `to`, exclusive. Bounds
  that are versions rather than times are `from_version` and `to_version`.
- `Accept` chooses an output format. Every artifact read and download also takes
  `?format=jsonld|json|yaml|rdf-nquad`, which overrides `Accept`, including an incompatible header.
  `jsonld` preserves the stored document, `json` omits JSON-LD structure, `yaml` renders YAML, and
  `rdf-nquad` requests N-Quads. Schema artifacts contain JSON Schema terms with no RDF mapping;
  those requests return 406 rather than silently discarding the schema. `compact=true` applies to YAML.
  An unknown or repeated format is a 400. The override applies to reads only; it does not change write-response negotiation.
- A job's start answers 202 with a `Location` header that identifies the job. Each server that runs
  jobs serves `GET /jobs/{id}` for a job's status, in one document shape across job kinds, and
  `GET /jobs?kind=` to list a kind's jobs newest first. Where a job holds a claim that can outlive
  it, `POST /jobs/{id}/reset` clears the claim. The monitor relays the status of the jobs it reports.
- A refusal is a CedarError body. 401 means no valid credential, 403 a credential without the right,
  404 nothing at that address, and 405 a method the route does not take.

A route moves onto the convention in one change. Its CEDAR callers and the `ops/e2e` suites move with
it, the old name is deleted rather than kept as an alias, and the change is listed for the release
notice. A name that a published npm package sends stays until a release of that package sends the
new one and its hosts have taken it. The compatibility exceptions are the term picker's camelCase query
parameters and the `iri` property sent by released CEE/CED term-verification clients. Canonical
queries are `source_acronym`, `version_id`, `property_iri` and `term_iri`; verification bodies use
`termIri`. The server accepts the published spellings until new package releases and host adoption
permit withdrawal. Sending both spellings is a 400. Artifact value-constraint properties, including
an action's `termUri`, remain part of the artifact model and are not REST parameter names.

**Current terminology versions.** `GET /versions/current` accepts exactly one nonblank selector:
`source_acronym` for an ontology, `term_iri` for the ontology owning a class, or `collection` for a
value-set collection. It returns the same local content-hash version triple for all three and
requires authentication. The former `/bioportal/ontologies/{acronym}/versions/current`,
`/bioportal/classes/version-current` and `/bioportal/vs-collections/version-current` routes are
withdrawn. Freeze-on-publish uses this lookup; absent or ambiguous local sources still return 404
and leave the constraint unpinned.

**JSON request and response spelling.** JSON-only mutations require `Content-Type: application/json`;
other media types answer 415. Artifact JSON/YAML writes and explicitly declared merge patches keep
their documented media types. Listing response `request` metadata uses `resourceTypes` and
`isBasedOn`, matching the other camelCase JSON properties; HTTP query parameters remain
`resource_types` and `is_based_on`.

**Principal collections.** Resource `GET /users` and Group `GET /groups` return identifier-ordered
pages with `limit` (default 100, maximum 500), `offset`, `request`, `totalCount`, `currentOffset`
and `paging` links. Follow `paging.next` to populate a complete selector. Group membership
`GET /groups/{id}/users` remains the complete, revisioned membership representation.

**Description patches.** An omitted `schema:description` leaves it unchanged, an empty string
sets empty text, and explicit null removes the property, for groups, folders and artifact patches.
Artifact patches still pass the complete resulting document through the artifact validator: removing
a description that its model requires is refused, while empty text remains available for clearing it.

**Client-visible change: folder replacement.** `PUT /folders/{id}` requires `name` and
`description` for both creation and replacement, as POST does; an empty description clears it.
Creation needs a parent (`folderId` or `path`). A parent supplied on replacement must match the
current parent, and an optional `@id` must match the resolved path identity. Partial changes use
`PATCH` with `schema:name` and/or `schema:description`. Existing-folder replacement still requires
`If-Match`, and a conditional write cannot recreate a deleted folder. Include this in the release notice.

**Client-visible changes: remaining REST route migration.** Include these changes in the release
notice. CEDAR callers move with the server; the old routes are absent.

| Previous request | Current request |
| --- | --- |
| `POST /command/rename-resource` | `PATCH /{collection}/{id}` with `schema:name` and/or `schema:description` |
| `POST /command/transfer-resource-ownership` | `PATCH /{collection}/{id}/permissions` with `newOwnerId` |
| `POST /command/transfer-category-ownership` | `PATCH /categories/{id}/permissions` with `newOwnerId` |
| `POST /command/set-doi` | `PATCH /{collection}/{id}/annotations` with `doi` |
| `POST /command/publish-artifact` | `PATCH /{schema-collection}/{id}/publication` with `newVersion` |
| `POST /command/check-update-template/{id}` | `POST /template-update-checks/{id}` with the proposed template |
| `POST /command/publish-create-draft-template/{id}` | `POST /template-drafts/{id}` with `template`, optional `newFolderName` and `draftId` |
| `POST /command/validate?resource_type={type}` | `POST /artifact-validations/{resource_type}` on resource and artifact |
| `POST /command/convert?format={format}` | `POST /artifact-conversions?format={format}` |
| `POST /command/inclusions-subgraph-preview` | `POST /inclusion-subgraphs/query` |
| `POST /command/inclusions-subgraph-update` | `POST /command/update-inclusions-subgraph` |
| `GET /bioportal/property_search` | `GET /bioportal/property-search` |
| `GET /bioportal/search?source=…&subtree_root_id=…` | `GET /bioportal/search?source_acronym=…&term_iri=…`; `sources` keeps its existing meaning |
| `GET /bioportal/classes/version-current?uri=…` | `GET /versions/current?term_iri=…` |

`collection` is `folders`, `templates`, `template-elements`, `template-fields` or
`template-instances`, as applicable. A DOI annotation is for an artifact, and publication is for a
schema artifact. The path supplies the identifier; mutation bodies no longer carry `@id`. Rename
uses the artifact/folder ETag; ownership uses the permissions ETag. Publication retains its
owner-only rule and DOI annotation retains its immutable, idempotent behavior. The existing
`PATCH {"isOpen": …}` remains a separate body shape: it cannot be mixed with a rename.

The command review retains copying and moving (source and destination), draft creation (source,
new artifact and destination), category attachment/detachment (artifact and categories), user
initialization (user and home-folder state), ontology loading, index generation/regeneration, and
inclusion-subgraph updates (multiple artifacts or jobs). Pure validation/conversion and a large
read query have named operation routes above; single-resource changes use PATCH. Renaming
ontology path variables to `{acronym}` and value-set variables to `{id}` changes the OpenAPI
parameter names only, not request URLs.


**Client-visible change: terminology parameter names.** Versioned GET routes
`/search/hierarchy`, `/properties` and `/properties/*` use `source_acronym`, `version_id`,
`term_iri` and `property_iri` as applicable. Their retired camelCase query aliases return 400,
including when supplied alongside the canonical name. `POST /bioportal/validate-term` requires
`{"termIri":"…","valueConstraints":{…}}`; the old top-level `iri` key returns 400. The response
still names its identifier `iri`. Search request bodies, response models, artifact constraints
and bridge authority-verification bodies keep their existing field names.

Deploy the updated artifact-server caller with terminology. The CEE, CED and CETP sources use
these canonical names; the REST smoke and performance probes do too. External embedding hosts
must adopt component versions with those callers before using the stricter server; local checks
do not establish external host adoption. Include this parameter retirement in the release notice.
The legacy editor's `/bioportal/search`, `/bioportal/property-search` and
`/bioportal/ontologies/{acronym}/properties/*` routes remain until that editor retires.

### Request-body boundaries

`POST /artifact-validations/instance` accepts a raw JSON-LD instance or a JSON composite
`{"schema": <template>, "instance": <instance>}`. The raw document's `@context` or
`schema:isBasedOn` identifies it even when ordinary fields are named `schema` or `instance`.
Only the surrounding composite object unwraps these keys. An omitted or null composite schema
uses the enclosed instance's template reference; a non-object schema or instance is a 400 error.
The resource relay preserves the complete request and validation report. Embedded tests store the
actual template, and the REST validation journey checks valid and invalid raw/composite documents
through both services using isolated local fixtures.

`cedarcli check openapi` requires every object request body to state `additionalProperties`
explicitly. It resolves request-body and schema references and checks composed alternatives and
array payload members. Commands and options are closed (`false`); artifact documents and
preference maps are explicitly open. This is a declaration check, not a replacement for runtime
validation: typed command reads use `JsonMapper.STRICT_MAPPER`, and tree-reading handlers check
the accepted property names. Response and stored-record consumers use `TOLERANT_MAPPER` so new
producer fields do not break them. Configure a copy when a consumer needs custom modules or
handlers; never mutate either shared mapper. Specialized serializers and standalone model/ingest
tools retain their own format-specific mappers.

Artifact bodies pass their template-defined properties through the REST boundary and are checked
by the artifact/model validator, including required content. There is no second generic REST
minimum-content rule for artifacts. User preference updates retain dotted `uiPreferences.*` keys;
the existing profile rules decide which preference paths can be updated.

**Client-visible change:** `PATCH /groups/{id}` rejects `{}` and non-object bodies with 400,
matching its published `minProperties: 1`. Callers must name at least one accepted property.
A nonempty patch whose values already match still returns 200 with the same ETag; explicit null
still removes the description, and cannot remove the name. Include this change in the release
notice to external API callers. Messaging merge patches already require `notificationStatus`.

**Client-visible change:** the routes below were renamed or removed, and every CEDAR caller moved
with them. The production request log from 2026-07-29 to 2026-11-24 holds no API-key call to any of
them. Include them in the release notice to external API callers.
- `POST …/download` for templates, elements, fields and instances is gone. `GET …/download` takes
  the same `Accept` header and `?compact` parameter.
- `POST /command/attach-category` is gone. `POST /command/attach-categories` takes a list of
  category identifiers.
- Messaging's `GET /summary` is now `GET /messages/summary`.
- A profile update is `PATCH /users/{id}`, with the same body and rules. `PUT` answers 405.
- The bridge's `GET /datacite/create-doi` is now `GET /datacite/doi-form`, and
  `GET /datacite/get-doi-metadata/{id}` is now `GET /datacite/doi-metadata/{id}`.
  Registration is `POST /datacite/dois` with a closed JSON body containing `sourceArtifactId`,
  `state` (`draft` or `publish`) and `metadata` (the DataCite metadata instance). The former POST
  path is withdrawn; mutation arguments are no longer query parameters. DataCite workflows answer
  403 to a caller who cannot edit the source artifact.
- The monitor relays search rebuilds at `POST /command/regenerate-search-index`, matching Resource.
- The monitor serves `/healthcheck/{server}`, `/resources/{kind}/{id}` and
  `/resources/lookup?input=` in place of `/health-check/{server}`, `/resource/{kind}?id=` and
  `/command/resource-id-lookup?input=`.
- Every route that pages by `limit` and `offset` refuses `page`, `pageSize` and `page_size` with
  400, and the error names the parameter. Before, only the terminology server refused all three.
- The monitor's structured log query takes a raw-row `limit` from 1 to 2000 and a grouped one from
  1 to 500, and `GET /logs/db-share` takes one from 1 to 500. A limit outside the range answers 400
  instead of a shortened result.

**Client-visible change:** `POST /command/publish-create-draft-template/{id}` takes its inputs in
its body, as `{"template": <definition>, "newFolderName": "…", "draftId": "…"}`, the last two
optional. The `folder_name` and `draft_id` query parameters it took before answer 400 with an error
that names them. `POST /command/annotations/doi` is now `POST /command/set-doi`, with the same body,
and the old path answers 404. The user server accepts `me` wherever a path holds the caller's own
identifier, as in `/users/me` and `/users/me/api-keys`. The resource and user servers' path
variables now follow the naming rule, so a client generated from their OpenAPI documents sees
`{id}` for the resource a path ends at and `{user_id}` for the user an API-key path passes through.
Include these in the release notice to external API callers.

**Client-visible change:** the monitor's request and Cypher explorers take `min_duration_ms`, and its
trace route, now documented as `/logs/trace/{id}`, takes `max_spans`. The old `minDurationMs` and
`maxSpans` answer 400 with an error that names them. Only the monitoring application calls these
routes, and it sends neither old name.

**Client-visible change:** a folder or artifact is made open or not open by a `PATCH` on its own
route, as in `PATCH /templates/{id}` with `{"isOpen": true}` or `{"isOpen": false}`. The body takes
no other property, and a body without a boolean `isOpen` answers 400. The permission, the If-Match
requirement, the statuses and the response are those of the commands it replaces:
`POST /command/make-artifact-open`, `make-artifact-not-open`, `make-folder-open` and
`make-folder-not-open`, which now answer 404. The Template Editor and the Workspace moved with the
change. Include it in the release notice to external API callers.

**Client-visible change:** a job is read at `GET /jobs/{id}` on the server that runs it, and a stuck
claim is taken back with `POST /jobs/{id}/reset`. The commands that start a job are unchanged, and
their 202 `Location` now names `/jobs/{id}`. Every job answers in one `JobStatus` document with
`jobId`, `kind`, `command`, `state`, the timestamps, `deadlineAt`, `overdue` and `failure`, and the
resource server's `GET /jobs?kind=search-index` or `?kind=value-sets-import` lists its jobs newest
first. Worker `GET /jobs?kind=inclusion-subgraph` provides the same paged envelope, restricted to
administrators, over its latest 100 retained jobs; restart clears that history. Both collections
accept `limit` (default 100, maximum 500) and `offset`. A value sets import also carries
`importStatus`. The resource server's
`GET /command/index-job-status[/{jobId}]` and `GET /command/load-valuesets-ontology-status[/{jobId}]`,
its `POST /command/reset-search-index-job` and `POST /command/reset-valuesets-import`, the worker's
`GET /command/regenerate-inclusion-subgraph/{jobId}` and the monitor's `GET /search-index/job-status`
now answer 404. The monitor serves `GET /jobs` and `GET /jobs/{id}` in their place, relaying the
resource server's. The worker's job document renames `id`, `status`, `completedAt` and `error` to
`jobId`, `state`, `finishedAt` and `failure`, and reports a succeeded job as `COMPLETE`. The
monitoring application, the caDSR ingestor and the `ops/e2e` suites moved with the change. Include
it in the release notice to external API callers.

**Client-visible change:** `modified_after` and `modified_before` on folder contents, the contents
extract, `/search` and `/search-deep` take ISO-8601 instants, such as `2026-11-25T00:00:00Z`, in
place of epoch milliseconds. An offset such as `+01:00` may replace `Z`, percent-encoded as `%2B01:00`
in a query string. `modified_after` is inclusive and `modified_before` exclusive, as before. A number,
a date alone or a value given twice answers 400 with an error that names the parameter, and a paging
link carries each bound as an instant in UTC. The terminology server's
`GET /bioportal/ontologies/{id}/versions/diff` takes its two versions as `from_version` and
`to_version`. The old `from` and `to` answer 400 with an error that names them, and so does a
request that leaves out either version. The monitor's `from` and `to` were already instants bounding an
inclusive-exclusive window and are unchanged. The Workspace and the `ops` search tools moved with the
change. Include it in the release notice to external API callers.

## Artifact Versioning Contract

Schema artifacts form linear version series. Normal creation starts an independent Draft `0.0.1`;
normal editing cannot change `pav:version`, `bibo:status` or `pav:previousVersion`. Only the owner can
publish or create the next draft. Publishing retains the identifier and cannot lower its numeric
version; a successor draft gets a new identifier and must have a greater version. Editor access to
the destination folder is required. Copying starts a separate series. Manager access alone does not
confer publication or drafting authority, and instances are not versioned.

A client may choose the new artifact's identifier, so that a lost reply can be settled by reading
it. `POST /command/create-draft-artifact` accepts `draftId`, `POST /command/copy-artifact-to-folder`
accepts `copyId`, and `POST /command/publish-create-draft-template/{id}` accepts `draftId` beside
the `template` definition in its body. Each is a full IRI in the source's collection. A malformed identifier, or one in another
collection, returns 400. One that either store already holds returns 412 with `nodeAlreadyPresent`
and writes nothing. Without one, the server mints the identifier. Registration is the same either
way, and so is cleanup, with one addition for a chosen identity. A create whose answer was lost can
still be stored after the server read the identity back and found nothing. The identity then answers
412 until the [create cleanup](#after-an-artifact-create-fails) removes that unregistered document,
within about thirty-five seconds of its being stored, and a retry after that succeeds.

`publish-create-draft-template` publishes the source, creates its draft and applies the submitted
definition as one operation, which either does all three or changes nothing. Before publishing, it
refuses what a later step would refuse: 403 when the owner may not create in the source's folder,
412 for an occupied `draftId`, and 400 with the validator's report for a definition the artifact
server's PUT would refuse. The definition is judged exactly as that PUT judges the body it stores,
transforms included, without storing anything. A step that still fails after publication, through
an outage or a race, is undone. Any successor the command created is removed from both stores,
guarded by its ETag, and the source's pre-publication document and graph state are restored
conditionally. The command then answers with the failing step's status, or 503 when no answer came.

The graph and search carry three series-wide flags. `isLatestVersion` selects the draft when one
exists, otherwise the newest surviving published version; `isLatestDraftVersion` selects the sole
draft; `isLatestPublishedVersion` selects the newest surviving published version. A status with no
surviving version has no true flag. The UI's Latest selection uses `latest-by-status`, the union of
the draft and published flags. Permissions and folder filters apply afterwards; they never promote
an older accessible version. Numeric versions order each component, rather than comparing strings.

Deletion reconnects each successor to the deleted version's surviving predecessor, or removes its
pointer when there is none. Both the `pav_previousVersion` property and `PREVIOUSVERSION` relationship
change together. Published successors receive the same history maintenance: only their document's
`pav:previousVersion` changes, preserving every other field and provenance timestamp. Existing
instances and embedded definitions remain untouched. Existing reference checks still prevent a
template with stored instances from being deleted.

Deleting the draft promotes the surviving release and permits it to produce a new draft. Deleting
the newest release while a draft exists keeps that draft and promotes the preceding release.
Deleting an older version changes only the history link. Deleting every version leaves no latest.

`VersionChainTransaction` serializes lifecycle graph transitions using a shared Neo4j lock. A draft
creation rechecks the source and successor under that lock and commits the new graph node, optional
direct sharing grants and all series flags together. A losing concurrent request discards its
new document. Publication commits its flags with the status/version graph update; its conditional
compensation record is removed in the same transaction. Deletion uses the existing durable deletion
outbox, and commits reconnection, removal and replacement flags together.

Each transaction also records affected artifacts in `CedarVersionProjection`. The resource server's
`VersionProjectionService` retries document-link and index updates every five seconds, including
after restart. It reads current graph state and serializes projections with lifecycle transitions,
so an older projection cannot overwrite newer lifecycle state. Link updates use the internal artifact
service’s filesystem-administrator-only `PUT /{type}/{id}/version-predecessor` operation with a specific ETag.
It accepts only the predecessor link and preserves all other content and provenance;
an ETag conflict leaves work pending for a fresh read. Pending projections are retained on failure.
This is eventual convergence across stores, not a cross-database transaction. A committed lifecycle
transition is not repeated merely because indexing is temporarily unavailable.

### Audit and Deployment

Run `cedarcli check artifact-versioning` before rollout and retain its JSON report. It scans all graph
schema artifacts, not only the current operator's accessible artifacts. It reports invalid versions
or states, missing predecessors, branches, multiple drafts, a draft with a successor, non-increasing
versions, property/relationship disagreements and incorrect flags. Credentials come from the CLI's
selected profile and are never printed. Active and parked deletion jobs are counted separately;
either keeps the check non-green until reviewed. The command does not change documents or the index.

After deploying, use `cedarcli check artifact-versioning --apply` for unambiguous flag repairs. The
flag writes and projection queue entries commit together under the lifecycle lock. Broken history
requires evidence from documents or backups; do not invent predecessors or choose a branch. Report
those artifacts separately before planning a repair. The source audit does not establish the state
of a production deployment; run the inventory on that deployment as part of rollout.

`VersionChainTransactionTest` covers deleting each chain position with a draft or published tail,
whole-series deletion, rollback, deletion-in-progress and concurrent drafts. `VersionProjectionServiceTest`
checks failed document/index updates and recovery with current state after restart.
`ArtifactLifecycleMatrixTest` covers authorization and state predicates. The REST `versioning` suite
covers all three schema types through real HTTP, verifies reconnecting a published successor changes
only its history pointer, and checks graph Latest listings and indexed Latest search together.
After changing this contract, run `cedarcli build java`, redeploy the affected native services and
run `cedarcli test e2e`.

### Renumbering a Draft by Hand

No command changes a draft's version once the draft exists; the
[backend roadmap](BACKEND-ROADMAP.md) tracks adding one. The version is held twice, as the
document's `pav:version` and as the graph node's `pav_version`, and neither ordinary route reaches
both. An ordinary update refuses the change. A verbatim write replaces the document but updates
only the node's name, description and identifier. Until the command exists, an administrator can
renumber a draft with two writes, graph first. The verbatim write queues the version projection,
which reads the graph, so writing the document first would reindex search from the old version.

1. **Set the node's version under the lifecycle lock.** On production, `cypher-shell` is on the
   `PATH`; the shared profile's `$CEDAR_NEO4J_HOME` names a directory that does not exist there. As
   `cedar`, the profile supplies the connection without the password appearing on a command line:

   ```bash
   NEO4J_USERNAME="$CEDAR_NEO4J_USER_NAME" NEO4J_PASSWORD="$CEDAR_NEO4J_USER_PASSWORD" cypher-shell -a "bolt://$CEDAR_NEO4J_HOST:$CEDAR_NEO4J_BOLT_PORT"
   ```

   Open a transaction with `:begin` and run the statement, substituting the artifact's `@id` and
   both versions. The new version must exceed the published predecessor's, as a draft's always
   does. Finish with `:commit` only if it returns one row carrying the new version, and with
   `:rollback` otherwise:

   ```cypher
   MATCH (lock:CedarVersionLock {id: 'lifecycle'})
   SET lock.revision = coalesce(lock.revision, 0) + 1
   WITH lock
   MATCH (a:Artifact {_id: '<artifact @id>'})
   WHERE a.pav_version = '<old version>' AND a.bibo_status = 'bibo:draft'
     AND NOT EXISTS { MATCH (:Artifact {pav_previousVersion: a._id}) }
   SET a.pav_version = '<new version>'
   RETURN a.pav_version, a.bibo_status;
   ```

2. **Write the document with `PUT ?verbatim=true`,** changing only `pav:version`. Make the write
   conditional on the stored body's ETag, save that body first, and read the artifact back to
   confirm nothing else changed. `RepairClient` in `ops/repairs/cedar_artifact_repair.py`
   performs exactly this write. The key needs `WRITE_ARTIFACT_VERBATIM`, which the
   `artifactPrivilegedAdministrator` role carries.

3. **Verify both stores.** Read the document back, run `cedarcli check artifact-versioning` on the
   deployment without `--apply`, and check the Workspace listing and the version history.

To undo, write the saved body back verbatim and run the statement with the two versions swapped.
On 2026-10-11 this procedure took template `6f7c88e4-3dc6-43e8-bedb-146bff534bef` from 1.0.1 to 2.0.0
in production.

## Artifact Write and Diagnostic Contracts

### Production artifact repair

Use the [repair procedure](#repairing-a-defect-across-the-stored-population), including its semantic
review, conditional writes, durable preimages and full read-back verification. A valid schema alone
does not prove preservation of the original assertions.

### Write Authorization and Immutability

Artifact creation and replacement use different authorization checks even though both can arrive as
`PUT /.../{id}`: an absent id requires that artifact type's `CREATE` permission, while an existing id
requires `UPDATE`. Do not collapse this back to a route-level update check; custom roles need the
distinction even though the default roles normally grant both permissions.

Publication makes an artifact immutable to ordinary editing, and a verbatim write goes through that
guard. The two are different operations: editing changes part of a stored document, while a verbatim
write states the whole of it, stamping no provenance and minting no identifier, and it is how a defect
that lives in the stored representation is corrected. A published artifact would otherwise keep such a
defect permanently, because the only other route mints a new version to record a change nobody
authored. The `WRITE_ARTIFACT_VERBATIM` permission is the whole gate, and the DOI guard is unchanged:
it refuses a *changed* DOI, so a verbatim write under an unchanged one proceeds. Ordinary editing of a
published artifact is still refused, and `TemplatesResourceWriteRejectionTest` pins all three cases.

Deletion is outside that immutability, and deliberately so. A published artifact can be deleted by
anyone holding `DELETE_RESOURCE` on it: the guard that would refuse it stands commented out in
`AbstractResourceServerResource.executeArtifactDelete`, disabled by commit `3f26ee7` (2021, "Allow
users to delete published resources") because refusing the delete strands published artifacts and
the folders holding them with no ordinary cleanup path. A delete still requires the artifact's current
ETag in `If-Match`, so the precondition contract below governs it as it governs an update. The
re-publish guard is a different rule and is enforced.

Every successful artifact create, single-artifact read and update returns a strong revision `ETag`.
The read service derives the public content and revision from the same Mongo document, so the ETag
can never describe a newer replacement than the body it accompanies.
An update of an existing artifact must send that exact value in `If-Match`:

```text
GET /templates/{id}             -> ETag: "7"
PUT /templates/{id} If-Match:"7" -> ETag: "8"
```

A missing `If-Match` returns `428 Precondition Required`; a stale value returns `412 Precondition
Failed`. The Mongo replacement predicates on both `@id` and the internal `_cedarRevision`, so the
check remains atomic when two requests pass the HTTP read check at the same time. Legacy documents
without the internal field read as revision zero and acquire revision one on their first conditional
update. `_cedarRevision` is storage metadata and must never appear in public artifact JSON.

The same route creates an artifact under an identifier the caller chose.
`PUT /{collection}/{id}?folder_id={folder}` without `If-Match`, with the body's `@id` equal to the
identifier in the URL, returns 201 and the new ETag. A body naming a different identifier returns
400. Once the identifier is taken, an unconditional repeat returns 428 or 412 and writes nothing, so
a repeated create can never make a second artifact.
`PUT /folders/{id}` creates a folder the same way from a body of `@id`, `folderId`, `name` and
`description`. An unconditional repeat returns 428 before the body's shape is checked.

Each artifact collection has a companion `<collection>_revision_history` collection, keyed by the
artifact identifier. It records revision high-water marks before mutation and survives both ordinary
and bulk deletion. Recreating an identifier therefore cannot reuse a validator from its previous
incarnation. Include these collections in document-store backups and preserve them during data
maintenance; deleting the ledger defeats that guarantee. Creation responses carry the revision
assigned by insertion, not a later read or an assumed initial value.

The live artifact service coordinates instance writes with template deletion and structural inclusion
updates through `<template-collection>_reference_reservations`. An instance write records its
reservation before checking the template's fence and the exact template revision used for validation.
A delete or guarded inclusion update installs a unique fence, then checks reservations and stored
references before its conditional mutation. Competing attempts cannot remove each other's fences.
The fence is internal metadata and is absent from public JSON. This works on the pinned standalone
MongoDB without depending on a lock in one JVM.

Structural inclusion propagation uses the service-key-protected `PUT /templates/{id}/inclusion`
endpoint, with the target's content ETag. It requires an existing template and refuses both stored
and in-flight instance references. The resource server also checks publication against the target
body read with that ETag. An instance validated before an inclusion update cannot subsequently
commit against the old template revision; it receives 412 and must be validated again.

Ordinary template PUTs use the same fence when child identities or structure change and
validation-shape equivalence cannot be proved. This covers pulled fields and elements without
trusting a browser assessment. Metadata and known presentation changes do not require an empty
instance set. Editing constraints on the same embedded identity retains the established advisory
data-quality policy; administrative verbatim repairs retain their separate contract. A refused
replacement leaves content and ETag unchanged. `check-update-template` includes an explicit
`numberOfInstances: 0` when there are none; its update verdict is not a universal compatibility
proof. `npm run smoke:rest -- pull-versions` exercises the public REST boundary, and
`TemplateDeletionRaceTest` covers writes crossing actual in-flight instance creation.

A write whose database outcome is uncertain retains its reservation and blocks deletion or structural
inclusion updates of that template. Confirm the originating request/process has stopped and inspect
the stored instance before repairing an unresolved reservation; do not remove a live reservation merely because it is old.
Settled reservations and conditional updates that can no longer commit are reaped by a later
guarded mutation.
A new conditional delete can take over an abandoned deletion fence, and a successful template edit
supersedes it by advancing the revision. Raw maintenance services used by imports and test seeding
are outside this live request protocol: run document imports with live writers stopped.


Strong validators must also survive the public reverse proxy. Every Jersey response carrying a
strong ETag receives `Cache-Control: no-transform` from the shared
`StrongEtagResponseFilter`; existing cache directives are preserved. Cloudflare can otherwise
recompress JSON with Brotli and turn `"1"` into `W/"1"`. That weak tag cannot satisfy `If-Match`,
so even a newly created group's first member edit fails with 412. The same failure applies to ACL,
ownership and artifact mutations. Do not strip `W/` in clients or accept weak tags on writes.
[Cloudflare compression rules](https://developers.cloudflare.com/rules/compression-rules/) honor
`no-transform`; retain this header through nginx and any edge response rules. Jetty may still emit
its own strong gzip representation tag, which the revision parser understands.

After deploying this shared library, verify the **public, proxied** group membership and permission
GET responses in a browser: `ETag` must remain strong and `Cache-Control` must include `no-transform`.
Then add/remove members and grants repeatedly, and verify a genuinely stale revision still gets 412.
A direct-origin or local-only check cannot prove the Cloudflare path. The browser smoke checks the
strong validator and `no-transform` headers during its group and permission mutation lifecycle.

The shared AngularJS backend service stores the ETag on each in-memory artifact representation and
adds that representation's value to its later `PUT`. Do not replace this with a URL-global latest
value: two in-page editors can hold different representations of the same URL, and borrowing the
newer editor's ETag would recreate lost updates. Internal server read-modify-write operations must
likewise forward the ETag from their own preceding `GET`; fetching a fresh ETag immediately before
writing would defeat the concurrency guarantee. CORS allows the `If-Match` request header and exposes
the `ETag` response header to browser JavaScript.

Browser mutations also need a synchronous handler guard while a request is pending. A disabled
button alone does not protect an already-open confirmation callback, keyboard submission, or a
second call from another binding. The monolithic frontend and split Workspace guard CEE saves,
group mutations, permissions, rename/move/copy/create dialogs, inclusion updates, publication and
OpenView actions, inline descriptions, and upload submission. The split Designer guards artifact
saves and inclusion updates. Release the guard on both success and failure; do not automatically
retry a 412 with a newly fetched validator.

Workspace deletion tracks pending operations by resource identifier. Separate folder/artifact
rows can be deleted concurrently: each deletion reads and sends its own resource validator, not a
shared folder validator. Completion removes only the matching row and adjusts the count only if
that row is still present, so navigation or another deletion cannot remove a different selection.
Group metadata and group membership likewise have separate validators; permission and ownership
commands use their own representation contracts. A new resource has no prior ETag, so its create
needs a reentrancy guard to prevent duplicate creation. The split Workspace and Designer also create
under an identifier they mint, so a repeated create cannot make a second resource.

`GET /groups/{id}/membership/me` reports only the authenticated caller's own `member` and
`administrator` boolean relationships. It requires the same login and `GROUP_READ` permission as
reading group metadata; an existing group returns 200 even for a non-member, and a missing group
returns 404. Both flags describe graph relationships, independently of system administrator
overrides. The query reads only the caller's relationships, never the group roster. The response
has `Cache-Control: private, no-store`, contains no user identifiers or member counts, and supplies
no ETag for writes. Existing group and roster representations, validators and authorization are
unchanged. Deploy the group service before the new Workspace for immediate membership wording;
Workspace falls back to neutral wording against servers without this additive endpoint.

Template-instance validation is unconditional. `skip_validation=true` remains accepted only for
wire compatibility and does not bypass validation or storage checks. If a privileged bypass is ever
needed again, introduce a separately authorized internal operation rather than reviving the public
query switch.

Template-instance saves enforce structure against the current template. A missing required property,
wrong object/array shape, malformed IRI, or malformed populated numeric/temporal value is refused.
An unanswered literal retains `@value: null` and any required datatype property; omitting that
property is a structural defect. A well-formed answer outside a declared range, pattern, precision,
choice set or terminology constraint is saveable and appears in the quality report. Required-answer
and occurrence shortfalls are completeness findings. Existing answers are preserved without coercion.

`ValidationFinding` and `ValidationPolicy` in `cedar-model-validation-library` define four categories:
`structural`, `constraint`, `completeness`, and `verification`. Findings carry stable codes and RFC 6901
paths, including occurrence indexes and the actual `@value`/`@id` member. `FieldValuePolicy` supplies
local rules; the artifact library delegates constructor/default checks to it. Template definitions
must satisfy their constraints, including default values, datatype bounds, precision and temporal
settings. Invalid template defaults block schema saves even though the corresponding well-formed
instance answer would be saveable.

Reports retain `validates`, `errors` and `warnings` for existing clients and add `canSave`, `isValid`
and `findings`. `canSave` applies the artifact's save policy; `isValid` also reflects quality and
unverified applicable checks. Never use full validity as the instance save gate. The JSON/YAML create,
update, normalization and verbatim paths use the same facts. `skip_validation` remains ineffective.
The current-template revision check and ETag concurrency behavior remain in force. A structurally
refused update leaves both stored content and ETag unchanged.

YAML instance completion reads a private template copy without defaults: completion supplies empty
slots, never default answers. This lets an instance of a legacy template with an inconsistent unused
default follow the same save policy as JSON. The stored template remains unchanged, all other
constraints remain in the copy, and the completed instance is validated against the original template.
Template authoring and template saves still enforce default consistency.

Regex matching uses the existing ECMAScript engine, full-value wrapper and work budget documented
below. A pattern mismatch is a constraint finding; an invalid template pattern is structural;
pending or unavailable evaluation is explicit verification state. Numeric comparisons use exact
arithmetic. Instance numeric lexical rules retain the editor's non-exponent spelling; default and
bound inputs use the shared broader decimal grammar. Temporal empty answers are not populated typed
values; their structural properties are still required where declared.

Artifact-server verification calls `POST /bioportal/validate-term` on terminology with the exact IRI
and complete `_valueConstraints`, or the authority-specific bridge `POST /ext-auth/{authority}/verify`.
Wire field types map to existing bridge routes: `ext-pubmed` → `pmid`, `ext-pfas` → `comp-tox`,
`ext-nih-grant-id` → `nih-grant`; ORCID, ROR, RRID and DOI retain their names. Calls forward caller
authorization and use request-local caching keyed by endpoint and the complete request. Each call may
take five seconds, and a write's checks share thirty seconds and at most 256 unique checks. A call that
fails or runs out of time marks its service unresponsive for the rest of the write, and every later check
of that service is unavailable without a call. A save therefore waits at most five seconds for a service
that does not answer, which is what the terminology service does while BioPortal hangs. There is no
persistent success cache.

The terminology service asks BioPortal about every term whose source the local store does not serve.
Measured against the production snapshot of 2026-11-16 and staging's store, 8% of instances hold such
a term, mostly SNOMEDCT, and a few hold WHO-ART or NDDF terms by the hundred. On 2026-11-23 the
workstation saved three such instances with its terminology server pointed at a BioPortal that
accepted connections and never answered. Each was saved three times and stored every time.

| Instance | Distinct checks | Save time | Checks recorded as unavailable |
|---|---|---|---|
| Four terms from served sources | 4 | 0.11–0.20 s | 0 |
| One SNOMEDCT term among six | 6 | 5.1–5.2 s | 4–5 |
| Largest WHO-ART and NDDF instance | 309 | 5.3 s | 306 |

Before the per-call limit, the last two waited thirty seconds. The unresponsive mark applies to the
terminology service as a whole, not to one vocabulary, so after BioPortal's first timeout the write's
checks of served terms go unasked too. When
BioPortal answers, the cost is small: on staging, which shares BioPortal's campus, the six-term save
took 0.37 s and the 309-check save 13.6 s, falling to 0.17 s and 2.2 s once BioPortal had cached its
answers. That save reached the limit of 256 checks and recorded its other 53 values as unavailable.

The artifact server builds both addresses from `CEDAR_TERMINOLOGY_SERVER_HOST`,
`CEDAR_TERMINOLOGY_HTTP_PORT`, `CEDAR_BRIDGE_SERVER_HOST` and `CEDAR_BRIDGE_HTTP_PORT`, which
`CedarConfigEnvironmentDescriptor` declares for it. Before 2026-11-10 it declared none of them, so
the host was held back, the port took the placeholder 0, and neither service could be requested:
from 2026-10-18 every check answered `unavailable` in every environment, which a save tolerates.
A write whose checks were unavailable logs one warning, which counts those values by service and
reason. The largest instance's save logged this, on the workstation, with BioPortal not answering:

```text
Semantic verification was unavailable for 306 values of this write:
1 because http://127.0.0.1:9004/bioportal/validate-term java.net.http.HttpTimeoutException: request timed out;
252 because http://127.0.0.1:9004/bioportal/validate-term an earlier check of this write found it unresponsive;
53 because http://127.0.0.1:9004/bioportal/validate-term the write reached its limit of 256 distinct checks
```

The warning is one line in the log and is wrapped here at each reason. The validation report the
artifact server logs for the write leaves those values out, and the report returned to the caller
still lists each one. The REST smoke's validation suite saves a DOID term
and requires it to come back verified, and skips that check when the local store does not serve DOID.

Semantic facts distinguish `passed`, `failed`, `notChecked`, and `unavailable`. An outage, missing
pinned release, partial source coverage or exhausted lookup budget cannot prove invalid membership;
an omitted check cannot prove success. Known failed default membership blocks template saves; failed
instance membership is a quality finding. Unverified defaults permit saving with a verification
warning, consistently for interactive selection, loaded/imported definitions and server writes.
Their quality verdict remains invalid until verification succeeds. DOI verification uses the existing
DataCite service, so an absent DataCite record is unavailable coverage rather than proof that a DOI
registered elsewhere does not exist.

The normative `instance-validation.json`, `configuration-validation.json` and `semantic-verification.json` corpora in the Java
validation library are vendored into TypeScript with source/hash locks. They check categories, codes,
paths, accepted endpoint-specific semantic status/code pairs and the two save policies. An unsupported
or contradictory service response becomes unavailable verification, never a structural defect in an
otherwise well-formed answer. Passed evidence is not a quality problem. `CurrentTemplateConstraintTest` and the REST `validation` suite
exercise saveable quality violations in JSON/YAML, invalid defaults, structural refusals, unchanged
content/ETags and corrections. The current-template and numeric browser journeys verify the existing
warning presentation and preservation after saving and reopening.

RRID search and detail responses use SciCrunch's `rrid.curie`, then an explicit RRID in
`item.curie` or `item.identifier`, with qualified legacy identifiers as a fallback. A source-local
number alone does not identify its namespace: Addgene's `114536` needs `RRID:Addgene_114536`,
and NCBI Taxonomy's `1260732` needs `RRID:NCBITaxon_1260732`. CEE opens the returned IRI unchanged.
The bridge's `RegistryRecordReadingTest` covers these record shapes, while CEE's
`visual/tests/authority-links.spec.ts` selects a search result and activates the outbound link by
mouse and keyboard for all seven authorities, and checks direct entry of prefixed RRIDs.
Mouse-down preserves an editing input's focus so wrapping its settled value cannot move the link
before mouse-up; keyboard focus follows the native link. These deterministic tests
stub registry responses and external destinations; they do not establish live provider availability.

On 2026-11-14 SciCrunch's search also returned “coal metagenome” with
`rrid.curie: RRID:NCBITaxon_1260732` and `recordValid: false`, while its JSON resolver returned
404 even for that complete identifier. RRID name searches exclude `recordValid: false` in the
SciCrunch query, before pagination and counting, and discard any explicitly false records still
returned. True, missing and null flags are retained. The name must still match; the validity
filter does not turn the name clauses into optional ranking hints. If the response violates the
filter, CEDAR omits its untrustworthy total rather than reporting an inflated count.
`RegistryRecordReadingTest` covers mixed and all-invalid responses, the query and paging contract,
and unchanged direct identifier resolution. Previously saved values remain unchanged, including
truncated identifiers. They need correction or reselection of an available resource; filtering
search suggestions cannot repair a provider's resolver or make an excluded resource selectable.

**Stored RRID audit, 2026-11-15.** The latest available production snapshot was
`2026-10-25T0237Z.tar.zst`, captured between 02:37 and 05:51 UTC on October 25. Its archive digest
and every body's indexed size and digest were verified. The scan read all 302,414 available bodies,
including 150,585 instances; ten enumerated artifacts had no body because their snapshot reads
returned 404. This is the snapshot's permission-scoped population, not a current production census.
Declared authority fields, older RRID text fields, nested/repeated values and explicit identifiers
elsewhere yielded 592 nonempty candidate values in 587 instances, containing 83 distinct parsed
identifiers. SciCrunch search and authenticated resolver checks were made on November 15.

The audit identified fourteen values in fourteen instances for review. Six lacked a complete namespace, including one
whose matching registry record is explicitly invalid; the other eight are separate review findings.
The `https://identifiers.org/` prefix is abbreviated below where present in the stored value.

| Stored value | Occurrences | Finding |
| --- | ---: | --- |
| `RRID:JAX:000664` | 2 | `RRID:IMSR_JAX:000664` matches the source-local identifier and stored label `C57BL/6J`; the stored form returns 404 and the full form resolves. |
| `RRID:5649640` | 1 | `RRID:MGI:5649640` matches the source-local identifier and stored label `CA`; the stored form returns 404 and the full form resolves. |
| `RRID:1758540` | 1 | `RRID:NCBITaxon_1758540` matches `Plasmid vector pSP189`, but has `recordValid: false`; both forms return 404. A namespace correction alone is insufficient. |
| `RRID:0213`, `1234` | 2 | Unqualified values in antibody fields. The resolver redirects to SurModics and worm strain KR1234 respectively; source-local searches offer other identities, so those redirects do not establish the intended resource. |
| `CVCL_YA72` | 3 | No matching SciCrunch search record; resolver 404. There is no explicit invalidity flag to classify these as registry-invalid. |
| `fdgmkw`, `rrid`, `RRID_aaaaaaa` | 3 | Unrecognized or test-like values requiring owner review. |
| Literal `null`, `Not known` | 2 | Text placeholders, not resource identifiers; decide their treatment under the missing-answer policy. |

None of the exact CURIE matches had `recordValid: false`: fourteen distinct identifiers had an
explicit true flag and 62 had no flag or a null flag, neither treated as invalid. The one false
record above was identified by matching the truncated source-local number and stored label.
No stored occurrence of the reported coal-metagenome RRID was found. The audit itself made no writes.
The scripts, snapshot identity, registry responses, resolver checks, full occurrence inventory and
`findings.csv`/`findings.jsonl` with artifact identifiers and JSON Pointer paths are retained under
`$CEDAR_HOME/.cedar/audits/2026-11-15-rrid-snapshot/`.

On 2026-11-15 all fourteen candidate values were re-read from production and still matched the
snapshot findings. The two `JAX:000664` values and the `5649640` value were corrected to their
full RRIDs using conditional verbatim writes. All three complete candidates validated before
writing; readback confirmed the exact submitted bodies, successful validation and unchanged graph
modification provenance. Only the intended field `@id` changed. Originals and the verified write
records are retained in the audit directory as `repair-apply-preimages/` and `repair-apply.jsonl`.
The other eleven instances were left unchanged because their corrections require further evidence
or an owner decision.

On 2026-11-22 the same inventory was run over the 2026-11-16 snapshot (`2026-11-16T0828Z.tar.zst`,
SHA-256 `88bb3f81…4931c40`), which was captured after these repairs. It read 150,599 instances and
found 592 candidate values with 84 distinct values, the same totals as before. Compared occurrence
by occurrence, the two snapshots differ only in the three repaired values, which appear in their
corrected form. All eleven remaining values are still stored unchanged, and no instance adds a new
case. Five of the eleven bodies changed between the snapshots, through `@context` terms and one
`@type` added by other repairs. The RRID values in them did not change. The rescan and its
`refresh-summary.json` are retained under `$CEDAR_HOME/.cedar/audits/2026-11-22-rrid-refresh/`.
The same day all eleven were re-read live from production. Each still held its snapshot value, and
the reads are retained beside the rescan as `live-reread.jsonl`.

A subsequent authoritative-source review on the same day established no additional unambiguous
repair. Cellosaurus has no current `CVCL_YA72` entry or mapping in its
[deleted-accession register](https://ftp.expasy.org/databases/cellosaurus/cellosaurus_deleted_ACs.txt).
Its KCNT2 search returns the mouse line N11/33, not the UCSF human overexpression line named by
all three instances; the stored UCSF catalogue URL was unreachable. SciCrunch returned 89 KCNT2
name matches with no matching cell line. Its two pSP189 matches, `NCBITaxon_1758540` and
`NCBITaxon_35614`, both carry `recordValid: false`.
[Addgene vector-database entry 4182](https://www.addgene.org/vector-database/4182/) is historical
backbone information, explicitly not a distributed Addgene plasmid, and supplies no replacement RRID.

The remaining five ambiguous/unrecognized entries have absent or test-like identifying context.
The Anti-RuBisCo placeholder has no supplier/catalog identity to distinguish registry antibodies;
the literal-null cell record has no line name or repository URL and is marked In progress.
All eleven values were confirmed unchanged in production, and the earlier three repairs remain
intact. No further writes were issued. Per-artifact assessments and source evidence are retained
in the audit directory under `followup/`.

The eleven values stay as stored, by decision. They sit in old fields that predate the RRID field
type, so no repair is planned.

A green health check means a server's dependencies answer, not that its process is alive. Two
outcomes are available when a probe fails, and `CedarDependencyHealthCheck` names them. A *gating*
dependency is one the server cannot serve requests without, and its failure makes the server
unhealthy. A *reporting* dependency is one whose loss degrades the server without stopping it: the
condition goes into the health message and the result stays healthy. The distinction has a cost
attached, because `cedarcli native health` and `cedarcli docker status` exit nonzero unless every
check passes and both runbooks gate deploys on that. Gating a dependency the server survives without
blocks a deploy for a condition nobody needs to act on, which is the case `CompToxHealthCheck`
argues at length for the Bridge server's view of the EPA registry.

The shared bootstrap probes what every microservice opens. Neo4j is gating: it resolves the caller
of every authenticated request, so a server that cannot reach it can serve nothing. The realm's
signing keys are gating too. Every browser request carries a bearer token, and each server verifies
it against keys it fetches from `https://auth.<host>`, so a server without a usable cached key
cannot authenticate a signed-in user. The Redis application log queue is reporting: enqueueing is best-effort by
design and drops events rather than failing the request that produced them. Every server therefore
carries `neo4j`, `keycloak-signing-keys` and `app-log-queue` in addition to Dropwizard's own
`deadlocks`.

`keycloak-signing-keys` fetches discovery and JWKS through the same Apache HttpClient 5 client
as bearer verification, with 2-second connect/pool-acquisition limits and 5-second socket/response
limits. The health probe always contacts Keycloak; verification may use a known signing key for up
to 24 hours. Unknown keys trigger refresh at most once per ten seconds, including failed fetches.
An unavailable upstream produces 503 when verification needs a fresh key, and the diagnostic names
the failing address. API keys do not depend on this path. Discovery must name the configured issuer
and a JWKS on its origin, redirects are refused, and TLS verification is on unless the explicit
local-development bypass is configured. The bootstrap closes the client on shutdown.

Servers add what they own on top of that. `initMongoServices` builds the document-store probe and
the shared bootstrap registers it, so artifact carries `mongo`; repo, OpenView and monitor proxy document access and no longer register that store probe.
Dropwizard's Hibernate bundle registers `hibernate` wherever a server opens MySQL, which is
messaging, monitor and worker. Resource gates on `opensearch`, because it cannot answer without its
index. Terminology has no live BioPortal health probe. Bridge's `comp-tox` reports the EPA registry's
condition and never fails on it.

Each probe carries its own timeout, and the reason is specific: the Neo4j driver waits 30 seconds to
establish a connection by default, while a container health check gives the whole endpoint 10. An
unbounded probe would not report a slow dependency, it would hang `/healthcheck` itself, and the
container would read as down for a reason no check names. At most one probe runs at a time per
check, so a permanently blocked dependency costs one thread rather than one per poll.

Health polling does not fetch BioPortal's ontology registry. An unavailable or partial BioPortal
answer still fails the affected terminology API request, but it cannot make the CEDAR service
unhealthy or prevent a train or release. Offline HTTP-stub tests and local SQLite integration tests
continue to verify terminology behavior.

Worker health is also work-aware. Its `queue-consumers` check fails when a processor thread stops,
its latest processing attempt remains failed, a dead-letter list is nonempty, or Redis cannot report
dead-letter depth. A green worker means its datastores answer and all three consumers can still make
clean progress.

The report is served on both connectors. Dropwizard serves it on the admin connector, which is bound
to loopback so that `/metrics` and `/threads` stay off the network, and which the container health
check curls on localhost. `CedarHealthCheckResource` serves the same body and status on the
application connector, because under Compose every server is its own host and the Monitor's
cross-service health page could otherwise reach no server but itself. That route is gated on
`MONITOR_READ`, as the insight routes are and for the same reason: nginx proxies the application
connector to a public host, and a health report names every dependency a server holds and quotes the
error text when one is unreachable. Insight endpoints are operationally sensitive in the same way:
`/insight/thread-details` exposes stack and thread state and requires the same role.

Inclusion-subgraph regeneration is a tracked single-flight worker job. An authorized
`POST /command/regenerate-inclusion-subgraph` returns `202 Accepted`, a job document, and a
`Location` header for the worker's `GET /jobs/{id}`. While that job is queued or running, another
POST returns `409 Conflict` in the common `CedarError` envelope, with the active job in
`objects.job` and the same status location.
The job document has the shape the resource server's jobs have. Its `state` is `QUEUED`,
`RUNNING`, `COMPLETE` or `FAILED`, with timestamps and a `failure` for a failed job. A complete job
also lists `unreadableArtifacts`: the templates and elements
the artifact server answered with anything but 200 for, whose arcs the run left as they were rather
than rewriting them from an error body. Check that list before treating a `COMPLETE` job as a
full rebuild. The latest 100 records are retained in worker memory, so a worker restart loses
history and interrupts a running regeneration; resubmit after confirming the old process stopped.

## Testing CEDAR

Use the [testing runbook](TESTING-RUNBOOK.md) for check selection, layer boundaries and evidence
interpretation. This section owns the backend fixtures, integration setup, coverage configuration,
mutation and performance procedures, and journey diagnostics.

<a id="backend-sequence-audit-reproducers"></a>

### Backend sequence audits and regression coverage

Run the maintained regression suites in their owning repositories. The ordinary suites run in
`cedarcli build java`; OpenSearch integration uses the separate profile described below.

| Suite | Sequence it protects |
| --- | --- |
| Artifact `ArtifactRecreationTest` | Delete/recreate the same identifier, then submit an old update or delete. Bulk-delete documents while preserving indexes, then race two recreations and reject old revision tokens; reuse the existing Mongo fixture. |
| Artifact `TemplateDeletionRaceTest` | Create after a zero-reference count, delete or propagate a structural inclusion after validation, and mutate while another service holds a reservation; distinguish a rejected write from a lost acknowledgement. |
| Resource `CrossStoreSequenceTest` | Delay an earlier successful content reply until the next save has updated the graph; remove a copy destination while its content POST is in flight. |
| Resource `Neo4jArtifactRestoreOutboxTest` | Keep the newer revision fence after job completion and outbox restart. |
| Worker `CloneAcknowledgementTest` | False acknowledgements, exceptions before/after Redis removal, and recovery of a begun execution with duplicate delivery. |
| Queue library `QueueRecoveryMatrixTest`; worker `CloneRecoveryOverlapTest` | Failed claim/recovery/dead-letter transfers preserve messages; repaired keys permit retries. Stale clone callbacks cannot mutate replacement claims, including a reused payload; two overlapping processors must not execute the same clone twice. Legacy execution fences remain effective. |
| Search library `IndexRebuildConcurrencyTest` | Force Redis command interleavings around rebuild replacement, cleanup, write/delete tracking and snapshot reads; exercise concurrent clients and the in-memory store, stale cached generations, cap transitions, expiry and Redis failure. Uses bundled Redis on a private port. |
| Search library `CloneInstancesExecutorServiceTest` | Conditionally discard a worker clone that never reaches its destination graph, including an ownership transfer after its document POST. |
| Workspace library `InstanceCloneOwnershipTest` | Transfer the instance or destination folder while a background clone waits; check ownership under graph locks before registration and provenance creation. |
| Resource `InclusionTransitionTest` | Publish or edit an inclusion target, or create its first instance, after propagation preflight. |
| Resource `DraftTransitionTest` | Two draft requests pass preflight together; a successful request loses its client response and is retried. Require one successor and one clone job. |
| Resource `RecursiveDeletionTransitionTest`, `RecursiveFolderDeletionTest` | Interrupt deletion, move a surviving subtree, edit content, add an outside reference, or lose a delete acknowledgement; require fresh confirmation before continuing. |
| Resource `IndexedSearchOpenSearchIT`, `OpenArtifactsResourceTest` | Move a subtree into and out of an open ancestor; revoke a direct grant and deliver an older index write. Search rechecks current graph access while retained direct grants remain usable. |

The rebuild concurrency regressions also run in the normal search-library Maven suite; the artifact
bulk-deletion case runs in the existing recreation suite. They need no scheduled fuzz run. Forced
command-boundary tests assert that their callback ran, so changing Redis commands cannot silently
turn a race regression into an unexercised passing test. Bounded thread races supplement these
controlled schedules.

**API-key cache invalidation matrix (2026-10-12).** A lookup that overlaps a local user mutation
may return its previously read graph snapshot to that in-flight request, but cannot repopulate the
cache after invalidation. Lookup completion carries the cache generation; invalidation advances it
even when the cache is empty. The generation check and insertion are serialized, with graph I/O
outside the cache monitor. Every user mutation, including creation and exceptional completion,
invalidates in `finally`: a thrown completion does not prove that the graph write rolled back.
Other JVMs still use the documented short TTL; this does not add estate-wide immediate revocation.

`ApiKeyInvalidationMatrixTest` runs 32 database-free cases: all eight mutation entry points crossed
with stale positive, negative and permission-bearing lookups, plus uncertain write completion at
each entry point. The original seven-entry-point probe failed all 28 assertions on the old code,
with no test errors. The full user-operations suite passes 52 cases. Its existing expiry test now
uses a controllable monotonic clock instead of sleeping, so the new coverage does not add a database
startup or a long-running fuzz loop. The full Java build and local redeployment passed; whole-stack
smoke passed all 1,471 REST checks and browser tiers on retry after initial navigation/picker
timeouts (smoke digest `42d6e93f00d61631`).

**Application-log persistence coverage.** `LogPersistenceCases` is inherited by
`LogListingPagingTest.Persistence`. It runs in the existing monitor database/server fixture,
with no additional database startup. Run it from
`cedar-monitor-server` with Java 17 selected:

```bash
./mvnw -o -pl cedar-monitor-server-application -am test -Dtest=LogListingPagingTest -Dsurefire.failIfNoSpecifiedTests=false
```

The matrix covers all 24 arrival orders of filter START, handler START, exception and END;
missing-fragment subsets; overlapping aggregators; delayed lower-ID commits; rollback; concurrent
fragments and replay; legacy query messages; and replay after pruning. Small library tests cover
wire identity and canonical legacy identities. Worker tests ensure a batch skipped because another
worker owns its rows uses idle polling instead of spinning.

<a id="application-log-persistence-and-rollout"></a>

**Application-log persistence and rollout.** `log_event_receipt` is a durable, compact replay ledger:
one row per request (a phase mask), one per Cypher execution. The receipt and raw mutation commit
in the same transaction. New query messages carry an execution UUID; queued legacy messages use a
canonical hash of their original payload. Truly identical legacy payloads cannot be distinguished
as separate executions; new UUIDs remove that ambiguity. Receipt rows survive raw-log pruning and
must not be deleted while an old queue message can be replayed. Their storage grows with traffic;
a bounded replay horizon and an explicit receipt-retention policy are separate capacity work.

A request fragment may arrive first and create the raw skeleton. A request phase is applied once;
replays cannot overwrite the first accepted phase or recreate a pruned request. Durations are
recomputed as their endpoints arrive. Live aggregation requires both filter timestamps,
`requestTime` and `endTime`. Handler START and response status are optional: rejected requests and
routes without a request context may never supply them. A missing filter timestamp leaves a request
out of live aggregation; the settle margin alone does not prove completion. A late fragment arriving
after raw pruning is acknowledged without resurrecting that row.

Aggregation uses `FOR UPDATE SKIP LOCKED` and marks only the selected IDs, committing rollups and
markers together. A previously unprocessed fragment arriving after aggregation is merged into the
raw row and logged as a late-fragment warning; the existing rollup is not recomputed. Those rollup
differences need reconciliation, and pre-upgrade writes have no receipt proving whether they
already ran.

Both monitor and worker register the ledger entity. The additive DDL is
`cedar-microservice-libraries/cedar-logging-operations-library/db-migrations/2026-10-12-log-event-receipts.sql`; local Hibernate
schema update creates it as well. For deployment, create/verify the ledger and fully stop old worker
consumers before starting the new worker: old consumers do not honor receipt or aggregation locks.
The producer upgrade may follow because legacy payloads remain supported. Rollback may leave the
ledger in place, but an old consumer forfeits the replay and aggregation guarantees. No existing
raw table or index is dropped. Live aggregation and pruning retain their disabled defaults; this
change is not authorization to enable them or to rewrite production history.

The ordinary suites run in `cedarcli build java`. The OpenSearch case belongs to the existing
`opensearch-it` profile and requires OpenSearch 2.19.9. It creates a UUID-named `cedar-search-it-*`
index, removes only that index, and uses embedded Neo4j plus real resource HTTP. The suite covers
both a refreshed index with an older continuation and a deliberately delayed stale
index write after revocation. Ordinary, offset-based deep, and continuation searches recheck the live
graph before returning indexed hits.

Creation cleanup uses the exact ETag returned by the content POST. Once an artifact reaches the graph,
a later indexing failure must not cause its document to be discarded. Cleanup failure is still logged
for inspection; durable cleanup and ordering of post-graph derived work remain in the roadmap.

A clone execution is fenced in Redis before invoking the non-idempotent handler. An acknowledgement
failure retries acknowledgement alone, including an acknowledgement whose successful reply was lost.
Recovery of an execution that already began moves it to the dead-letter queue for inspection instead
of repeating potentially completed copies. Inspect its folders and instances before manually replaying
it. Claims recovered before execution began retain their normal retry behavior.

Deep-search continuations retain snapshot ordering and counts, but each returned hit is authorized
against the current graph and gets current caller permissions. A page can be empty while carrying a
continuation because denied hits still advance the snapshot position; clients must follow the token
until it is absent. A permissions refresh in OpenSearch is no longer a prerequisite for denying a
revoked grant on a continuation.

### REST response contracts

`CedarResponse` builds native errors as `CedarError`: HTTP status, symbolic `status` and numeric
`statusCode` agree, generated error bodies declare JSON, and internal exception objects are never
serialized. A processing exception constructed from a cause uses a generic public message; its
cause is retained for server logging. Empty successes have no synthetic error envelope. A 204,
205, 304 or informational response discards even an explicitly supplied entity. A creation sets
201 when `created(uri)` is called; a subsequent status wins, and a non-201 drops the creation
location. A null status or a successful/null result passed to the error-only `from(result)` API
is rejected explicitly.

Use `status(int)` when relaying a numeric status. The enum remains a convenient named subset,
not a filter for upstream answers. An unnamed error uses `HTTP_<code>` as its symbolic status.
Jersey exception normalization retains protocol headers, including multiple authentication
challenges, `Allow`, and `Retry-After`; representation headers are regenerated for the new body.
Malformed query-parameter conversion is 400, and a missing route remains 404. A bodyless
exception's message stays out of the body, because Jersey's own exceptions carry generic text or the
text of a failed conversion. Two refusals are answered with a message instead. A parameter Jersey
cannot convert, in the query, the path, a header or a form, is described from the route's
declaration, as in `The query parameter limit must be an integer from -2147483648 to 2147483647`.
A true-or-false parameter takes `true` or `false` in any case. Any other value, the empty one
included, is refused with `The query parameter compact must be true or false` rather than read as
false. `LinkedDataUtil` refuses an identifier a request supplied that it cannot resolve with
`UnresolvableIdentifierException`, which is answered with `invalidInput` and the refusal's message,
such as `Invalid template identifier`. Explicit response entities bypass exception normalization, as
Jersey requires.

Success representations keep their own shapes. So does one answer that is not an error body: a health
report, which a failing check answers with 500. Recursive-folder plans and outcomes also keep their
published operation contract, and the Workspace localizes an outcome by its `FOLDER_DELETE_*` code.
A recursive deletion's refusals use the common envelope. A confirmation refused because the folder
changed or a blocker stops it carries its outcome in `objects.outcome`, as a validation refusal carries
its report in `objects.validationReport`. Four
other refusals carry a payload the same way. An inclusion-subgraph update the artifact server partly
refused answers 502 with its update report in `objects.report`. A regeneration requested while one is
in flight answers 409 with that job in `objects.job`. The bridge answers a DataCite refusal with
`upstreamServerError` and DataCite's own errors in `objects.dataCiteErrors`, keeping DataCite's status
for a refusal of the request itself and answering 502 when DataCite fails, refuses the repository
credentials or limits the deployment's requests. It answers an external registry's refusal of an
authority search or lookup by the same rule, with `upstreamServerError` and the authority's answer in
`objects.authorityAnswer`, where `found` is false and a lookup echoes `requestedId`. On both, a status
that is neither a success nor a refusal answers 502. The authority routes take no credentials, and
none of their answers is a 401. Terminology property
failures and request-quota refusals use the common native envelope. A property route whose ontology
store fails answers 500 with a message and an `errorId`, and the database exception is logged under
that `errorId` rather than returned.

Request logging initializes correlation before authentication and routing. An incoming global ID is
retained and each request receives a fresh local ID. The response event uses the context that emitted
START, even if another filter changes headers; OPTIONS emits neither START nor END. Both the response
filter and an outer servlet scope remove thread-local state, including on failure and short-circuit
paths. `RequestLoggingLifecycleTest` verifies reused workers and failure cleanup;
`RequestLoggingHttpMatrixTest` verifies authentication/routing errors, concurrent requests and paired
IDs through real Jetty with the production registration.

Application relays use `ResponseRelay` for buffered response bytes and metadata. Protocol headers
(`Retry-After`, authentication challenges, `Allow`, `Location`) and repeated representation headers
survive; cookies, transport framing, content coding already decoded by HttpClient, and fields named
by `Connection` do not. Repo and Monitor use that policy directly; OpenView additionally forces
`Cache-Control: no-store` and keeps its JSON-only representation. Authenticated `ProxyUtil` calls
never follow redirects, including when a caller supplies timeout overrides; external registry
adapters retain their separately selected redirect policy.

Regression coverage runs in the normal backend-free Maven suites:

- `ProxyRelayContractTest` checks protocol headers and authenticated redirect refusal.
  `ResponseRelayMatrixTest` crosses statuses, compressed replies and anonymous caching through real
  upstream HTTP and Jetty; service tests verify that Repo and OpenView use the same policy.
- `CedarResponseInvariantTest` exercises builder ordering, numeric statuses, body restrictions and
  invalid inputs. `ResponseContractMatrixTest` uses the production mapper registration through
  real Jetty/Jersey HTTP, including routing, JSON binding, validation, authentication challenges,
  quota errors, HEAD, creation headers and explicit operation responses.
- `ArtifactServerAnswerMatrixTest` crosses command steps with upstream refusals through 429/504
  and lost connections, checking status/reason preservation and unchanged artifact/graph state.
- `LocalStoreResourceTest` checks property-error envelopes against its temporary SQLite fixtures.
  The existing `BioPortalAnswerMatrixTest` and `RegistryAnswerMatrixTest` retain their declared
  external-service policies.

Tests use explicit expected policies rather than consulting production mapping code.
These contracts supplement the redeploy and whole-stack smoke gate; they do not replace it.
`npm run smoke:rest:live-catalogs` additionally validates the three BioPortal catalog responses
against their schemas. It runs explicitly, outside release smoke, because these routes can require
live BioPortal. Non-empty catalog fixtures and incorrect-type controls run in the ordinary REST harness.

### Production search probe, 2026-10-19

`ops/artifacts/cedar_search_readonly_probe.py` performs 68 sequential GETs against `/search` and
`/search-deep`, requesting three sample identifiers per query. It checks case, whitespace,
analyzed punctuation, Boolean count relationships, malformed-query status and returned pagination
URLs. It refuses redirects and sends the key only to the selected HTTPS origin. Run it without
putting the key in the command line:

```bash
python3 ops/artifacts/cedar_search_readonly_probe.py \
  --api-key-file "$HOME/.cedar-admin-key" \
  --out "$CEDAR_HOME/.cedar/reports/search/production-readonly.json"
```

This is a bounded search probe, not a complete content or permissions audit. Counts are live and
permission-scoped; three samples cannot establish complete set equality. An admin probe supplements
the user-scoped browser matrix but does not test ordinary-user permission isolation. Exit 1 means
the report contains findings. The 2026-10-19 production run against 2.9.25 confirmed:

| Surface | Observed production behavior | Corrected behavior |
| --- | --- | --- |
| Quoted single word | `"Rad"` lost its quotes and matched `gradual`, `grade` and `radioactive` in descriptions. | Case-insensitive analyzed word/phrase matching; unquoted `Rad` retains substring matching. |
| Quoted punctuation | `"Moles/volume"` returned 0 versus 166 for `"Moles volume"`; `"2-Dimensional"` returned 0 versus 244 for the spaced phrase. | Preserve the quoted atom and slash before analysis. |
| Escaped wildcard | `rad\*` expanded the star like `rad*`. | Preserve the escape; only unescaped wildcards expand. |
| Field separator spacing | `Sex: Male` returned 102,188 versus 47,721 for `Sex:Male`, including quoted-value variants. | Whitespace after the colon keeps the field-value association. |
| Invalid syntax | Unclosed quote/group returned HTTP 500 on both endpoints. | HTTP 400 survives service exception wrapping. |
| Pagination | Spaces became literal plus signs; following a `"Dried blood spot"` link changed the query to `"Dried+blood+spot"` and returned 0. | Form-decode query parameters before building offset and continuation links. |
| Possible values | `[pv]*` found only three fields; `[pv]Yes` found none despite field CDE 4768151 referencing the two-term Yes No Indicator set. | Load the ontology in each indexing process; rebuild existing projections after checking the deployed file. |
| Public URL scheme | HTTPS requests returned HTTP pagination links. | Resource, Monitor and OpenView honor trusted-proxy forwarding headers on their private application connectors; deploy the proxy header rules described in the production runbook. |

Case variants, Boolean count identities and equivalent existence forms passed the admin probe.
The possible-value observation establishes missing indexed content, while source inspection identifies
the empty process-local ontology as a failure mechanism; the GET-only audit cannot establish the
contents or availability of production's ontology file. Evidence is in
`.cedar/reports/search/production-admin-matrix-20261019.json` and
`.cedar/reports/search/production-api-20261019.jsonl`. The parser and URL corrections have real
OpenSearch and HTTP regression coverage; the full-stack corpus includes the production quote,
punctuation, escape and spacing cases, and checks that pagination links retain the expression.

The deeper post-deployment audit uses `ops/artifacts/cedar_search_matrix_audit.py`:

```bash
python3 ops/artifacts/cedar_search_matrix_audit.py \
  --api-key-file "$HOME/.cedar-admin-key" \
  --out "$CEDAR_HOME/.cedar/reports/search/production-search-matrix.json"
```

It follows only same-origin HTTPS search links, reads sequentially with a delay, caps requests and
complete-set sizes, and checkpoints each response as JSONL. It records identifiers and selected
search metadata, plus constraints from a bounded field sample, not credentials, continuation tokens
or full artifact documents. Use a fresh output path for every run. It refuses redirects and stops on
authorization failure or repeated server failures. This is a functional audit, not a load test.

On 2026-10-19, the post-deployment baseline, expanded matrix and targeted confirmations made 766
GET requests. Both search endpoints agreed on counts across 108 filter combinations; 26 complete
Boolean-set comparisons, 86 bounded complete walks, 21 sort-order checks and 20 returned-title
phrase checks passed. The original quote/punctuation/spacing/HTTPS defects were corrected:
`"Rad"`, `"rad"` and `"RAD"` each found 18 resources, while unquoted `Rad` found 5,217.

The deeper checks exposed these additional defects:

| Surface | Production observation | Regression contract |
| --- | --- | --- |
| Query data in URLs | `"C%2B%2B"` became `"C++"` in links; a `"Rad%22"` first link answered 400 when followed. `"{Rad}"` answered 500. | Treat decoded parameter values as URI-template substitutions so percent escapes and braces remain data. |
| Empty last page | No matches with `limit=1` produced `offset=-1`; following it answered 400. | Empty-result first/last offsets are zero. |
| Equal sort values | Ordinary and deep search ordered identical names differently. Repeated complete walks found no loss or duplicates in this sample. | Both paths use the identifier as the final tie-breaker. |
| Conflicting selectors | A nonexistent template had zero instances, but adding `q=Sex:Male` returned 47,721 unrelated instances because `is_based_on` was ignored. | Refuse `q` together with `is_based_on` as HTTP 400. |
| Identifier pagination | `id=...&offset=1` repeated the one resource. A deep identifier lookup accepted a garbage continuation. | Keep total 1, return an empty page past offset zero, and refuse a continuation the graph lookup cannot resume. |
| Possible-value projections | `[pv]*` still found only three fields. Of 40 selected Indicator fields read from storage, all 13 with nonempty CADSR value sets were absent from that result. The known Yes/No witness also remained absent. | Check the deployed ontology and rebuild projections using the production runbook. Code deployment alone does not populate existing records. |

Positive possible-value witnesses (`White`/`white`/`WHITE`, and the phrase `Stage II`) established
that case folding and exact/phrase matching work for the few populated projections. The GET-only
audit cannot establish whether the production ontology file is present, current or complete.

Raw evidence lives under `.cedar/reports/search/production-postdeploy-baseline-20261019.json`,
`production-hard-matrix-20261019-r2.json`, `production-hard-followup-20261019.json`,
`production-encoding-20261019.json` and `production-hard-confirm-20261019.json`. Raw failed-check
counts are not defect counts: the first pass also challenged empty optional parameters, compact
identifier links, identifier-selector precedence and literal square brackets. These existing
contracts were confirmed and the reusable audit now recognizes them. Empty optionals mean omission;
identifier lookup takes precedence over a text query and does not apply version/publication filters;
square brackets are escaped literal text, not supported range syntax. Admin scope does not establish
ordinary-user permission isolation or exhaustive store/index parity.

### Default test environment

Every server's default test suite runs backend-free: no live Keycloak, Neo4j, Mongo, MySQL, Redis or
OpenSearch. The shared `cedar-microservice-libraries/cedar-test-support-library` supplies in-memory authentication
(`TestAuthUtil` / `InMemoryUserService`, exercising the real API-key path) and embedded backends
(in-process Neo4j via neo4j-harness, Mongo via Flapdoodle, MariaDB via MariaDB4j standing in for
MySQL). The harness runs the Neo4j release the deployments run. Neo4j 5.26 is built against Lucene
9.11, while OpenSearch fixes the test classpath's one Lucene at 9.12, which moved a codec class
Neo4j extends. A module therefore takes the harness through
`cedar-microservice-libraries/cedar-neo4j-harness-library`, which restores that class at its 9.11
name, and never declares `neo4j-harness` itself. The suites that exercise the shared libraries
against those backends, the workspace and permission integration tests, the user-service
contract, the credential and route matrices and the harness's own tests among them, run in `cedar-microservice-libraries/cedar-library-integration-tests`.
That leaf module depends on the test-support library, nothing depends on it, and it is not deployed.
Nor does any suite need an external service. Terminology's BioPortal resource tests run
against a fake BioPortal that each test class starts. Their CEDAR variables must still be set,
because the configuration substitutes them as it loads; a placeholder value is enough. The bridge's
DOI suites call no DataCite. They run against a DataCite fake that keeps what it registers.

A test that starts a Dropwizard application, an embedded store, embedded Redis, OpenSearch or a
local socket server carries the `integration` tag. Every other test is a unit test. No POM excludes
the tag, so the default build runs both kinds. Select one kind with `-Dgroups=integration` or
`-DexcludedGroups=integration`.
A base class that starts a server carries the tag for its subclasses. A test that starts one itself
needs the tag on its own class.
The OpenSearch `*IT` suites carry the tag as well. Their names keep them out of the default build,
because only Failsafe runs `*IT` classes. `cedarcli check test-tags` names every class that starts
one of these without the tag, and `cedarcli build java` refuses to run the tests while one exists.

Search is the deliberate exception in CI. `cedar-microservice-libraries` and
`cedar-resource-server` run `verify -Popensearch-it` against a disposable OpenSearch 2.19.9 service.
The library integration test, `ElasticsearchPermissionEnabledContentSearchingWorkerIT`, executes the
user/everybody permission filter against the engine. It does not run the graph's materialization:
it indexes hand-written `users` keys, re-indexes a document with a grant added or removed, and
checks that searches follow the keys. Its point-in-time continuation walk holds a row only its owner
may read on a continued page, so the walk is checked to keep the permission filter beyond the first
page. The
resource server integration test sends real `/search` and `/search-deep` requests through
Dropwizard to the same engine. For a local reproduction, start the native infrastructure and run
the matching module with the profile; the usual `CEDAR_OPENSEARCH_HOST` and
`CEDAR_OPENSEARCH_REST_PORT` select the engine and default to `127.0.0.1:9200`. Both tests use a
run-unique index and delete only that index afterward, so concurrent runs share the engine but not
index lifecycle or documents.

<a id="search-corpus-tests"></a>

The **artifact search acceptance matrix** lives under `ops/e2e/rest/search/` and is a required
fourth tier of `cedarcli test e2e`. It runs after the browser and split tiers, while the REST tier
may still be running beside them. It runs the full REST
matrix and twenty browser scenarios against one shared corpus. The standalone `cedarcli test search`
command still defaults to an offline inventory. Use the CLI:

```bash
cedarcli test search --plan       # no stack requests: expanded cells, expectations and exclusions
cedarcli test search --check      # offline harness tests; HTTP/TCP connections are blocked
cedarcli test search --validate   # Java 17 validator + reader, using the existing local artifact-server jar
```

Validation neither builds nor resolves dependencies. It checks all 55 materialized artifacts with
`cedar-model-validation-library`, and all 19 schema artifacts with `cedar-artifact-library`'s reader.
The checked-out builders and the already-built validator may represent different revisions; the
validation output identifies its jar. This establishes fixture validity, not server acceptance or
search correctness.

The corpus contains 13 standalone fields, two reusable elements, four templates and 36 instances.
Field names, property keys, preferred labels and UI overrides intentionally differ. Contrasts include
wrong-field values, same-name private twins, absent/null/empty values, literal/linked values, ontology
labels with different URIs, nested/repeated values, typed values, and readable instances of private
templates. The 100 hand-authored queries expand across owner/reader and `/search`/`/search-deep` into
400 exact-result checks. Permissions add 1,188 cells: direct/group/inherited grants at viewer/editor/
manager, plus direct/inherited everybody viewer, crossed with private/granted/revoked, three actors,
name/value queries, both endpoints and all three sharing views. Another 48 cells walk single-row pages
by offset and continuation, including literal percent/braces and empty-result links. Sixteen protocol
cells cover malformed queries, conflicting template selectors, identifier offsets and unusable
continuations; 21 lifecycle
checks cover rename, value and ontology changes, overlapping grants, membership, moves, deletion
and continuation revocation, caller binding and sharing-view binding. Another 73 checks cover
Everyone Editor/Manager refusals without altering existing Viewer grants, administrator visibility,
anonymous refusals, publication/version transitions, category/modification-time intersections and
OpenView transitions. The API permits only Viewer for Everyone; the suite asserts that policy
without changing it. Twenty browser scenarios cover
entry, exact rows, reload/Back, type filtering, opening the intended identity and searching within
both sharing views, separately as owner and reader. Each identity also verifies search rows while
a separate fixture is private, granted Viewer access, and revoked. Those browser-only fixtures
are removed and their absence checked before the fixed REST content inventory runs. The browser module uses the shared search runner; the complete corpus uses
its own fixture lifecycle and retains the same stack lock as the main journey registry.

The standard e2e command creates and cleans up the corpus automatically. For focused work,
an explicit live standalone invocation does the same:

```bash
cedarcli test search --live --tier rest
cedarcli test search --live --tier journey
cedarcli test search --live --tier all
cedarcli test search --live --tier all --workers 1  # serial diagnosis
```

A normal full run creates the 55 core artifacts plus 21 transition instances, two versioned
templates, two categories, 29 folders and one group, plus two short-lived browser permission
fixtures when browser checks are selected. Maintenance adds one further transition instance. It uses the two existing test accounts, an
independent ordinary observer, the configured administrator and anonymous requests. Categories are
created and cleaned up as administrator; artifacts and grants remain confined to this run.
The observer is a reusable local test identity, provisioned on first use through Keycloak with only
the `normal` role. Its account and empty home persist between runs, like test1/test2. Credentials
are retained only in `$CEDAR_HOME/.cedar/test-identities/search-observer.json` with mode 0600,
never in the evidence. Provisioning refuses remote targets and refuses to alter a pre-existing
account not owned by its receipt. Local Keycloak administrator credentials and the CEDAR admin key
are required. Ordinary runs do not rebuild, redeploy, restart services, reset indexes or call
external terminology providers.
Run it after other work using the same test accounts has finished. It shares the split-tier lock
and refuses before authentication if another journey run holds it. Reports and the fixture ledger
default to `.cedar/reports/search/<uuid>.json`; `--report` chooses another path. Requests omit
credentials. Exact set comparisons reject foreign, forbidden, missing and duplicate hits; response
counts, displayed names, resource kinds, current ownership/role capabilities and page unions are
checked. Static queries run once after a proven corpus baseline.
Convergence polling belongs only to setup and transitions, while revocation disclosure is checked
immediately. A missing matrix cell, failed setup, interruption or unsuccessful cleanup cannot pass.
Ambiguous POST outcomes remain recorded for investigation; cleanup never sweeps an unrelated home.

On a shared development stack, expressions are wrapped in `RUN_TOKEN AND (expression)` and fixtures
carry the token in their descriptions. All returned hits are checked, without filtering the answer
down to known IDs. `--isolated` removes the wrapper for a dedicated test stack and must not be used
to claim exact global counts on an occupied stack. Before creating artifacts and again after cleanup,
isolated mode requires zero results and a zero total for the administrator's match-all request on
both `/search` and `/search-deep`. The ledger omits response bodies for these probes. With the core
fixtures loaded, both endpoints must return exactly the allowed IDs and totals for the owner and
reader on unwrapped match-all queries.
Neither mode is a search-engine performance benchmark.

For explicit local operational coverage, use:

```bash
cedarcli test search --live --tier all --maintenance --workers 4
```

Maintenance is restricted to the native `develop` stack and a loopback resource connection. It adds
five checks: revocation while the worker is stopped, recovery of queued changes after the worker
returns, completion of a distinct index-rebuild job, preservation of a write made during that rebuild,
and preservation of permissions. The worker is stopped and restored through `cedarcli native`; a
`finally` block attempts restoration even if a stop or assertion fails. The rebuild is started through
the resource server and polled by its exact job ID; failures and unfinished jobs cannot pass. It
rebuilds the shared derived index, so run this deliberate maintenance pass while the local stack is
otherwise idle. Its worker state and rebuild job are retained in the report. It holds the same
journey lock as normal search runs. The five checks are absent from the ordinary smoke gate, and
the ordinary inventory still reports that limitation. Unwrapped global-count claims additionally
need an empty isolated deployment; passing a scoped maintenance run does not establish them.

On an **empty, dedicated native development stack** with its own worker and stores, run both
sets of checks together. Never empty a shared installation to run this command.

```bash
cedarcli test search --live --tier all --isolated --maintenance --workers 4
```

The combined run reports `PASS` only after the selected matrix, recovery checks and cleanup
succeed with no open contracts or exclusions. Keep its ledger alongside the ordinary scoped
smoke evidence. It does not replace the whole-stack smoke gate. A programmatic test hosting
its own services can supply `runLive(options, { control, prepareContext })` with a worker
controller for that deployment and browser routing to its private ports. This requires isolated
mode, distinct loopback endpoints and a direct resource URL matching the tested service.
The normal CLI path always uses the native controller.

Search defaults to four concurrent independent reads. `--workers 1..4` controls the standalone
runner; `cedarcli test e2e --rest-workers N` controls both the ordinary REST suite pool and the
search read pool. Each permission state drains before the next grant/revocation; lifecycle changes,
provisioning and cleanup stay ordered, and pages within each continuation walk stay ordered.
The four whole-stack tiers run one after another to avoid competing test-account changes. No
cells are sampled, skipped or reused from an earlier run. Successful read checkpoints coalesce
within 500 ms, while fixture intents, created identities, failures and final results force an atomic
report replacement. Each report includes phase timings, request count/maximum concurrency and
checkpoint count/time so future runtime changes can be attributed.

Indexed search applies the sharing view before counting, sorting and pagination. `shared-with-me`
includes caller grants through users, groups and shared-folder descendants, excluding caller-owned
artifacts and anything Everybody may read, whether the public grant is the resource's own or inherited
from a folder that contains it. `shared-with-everybody` includes direct and inherited public grants.
Combining `category_id` with either sharing view uses indexed search even when `q` is absent,
so the category and sharing intersection determines the rows, count and pages. `q=*` preserves
that result set; deep-search continuation tokens also bind the category. Without a category,
the empty-query sharing views still list their shared roots through the graph, and the graph's
Shared with Me listing leaves out inherited public read as the index does, so typing a term never
brings back a resource the listing left out. Workspace preserves
the selected sharing view on search, reload and clearing the expression; continuation tokens bind
the sharing filter as well as the query and caller.

The matrix encodes the user guide's substring, Boolean precedence and public-sharing narrowing
promises even where source inspection suggests a discrepancy; live failures must not be converted
into new expected results just to pass. `resolvedContracts` records the retained search semantics,
and the fixed corpus and continuation lifecycle checks hold them:

- Field selectors match `schema:name` and `skos:prefLabel`. A differing JSON property key and a
  template's `_ui.propertyLabels` display override are not searchable aliases.
- Boolean AND applies across the document. Different repeated element occurrences can satisfy
  different clauses; this syntax does not promise same-occurrence correlation.
- Full HTTP(S) URL syntax targets linked identifiers, including when quoted. A URL stored as literal
  text is searchable by ordinary text tokens, but does not become a linked identifier.
- Continuations retain their original snapshot count after revocation. Every returned hit is still
  checked against current permissions; empty pages can carry a continuation and must be followed.

`openContracts` is empty. The declared limitations concern explicit maintenance coverage and an
empty isolated deployment for unwrapped/global-count checks, not undecided query semantics.
Every plan and report names the applicable gaps. A successful run is labelled
`IMPLEMENTED_CASES_PASS_WITH_DECLARED_GAPS`, never full search
certification. A standalone run alone is not release-gate evidence; the whole-stack gate includes
this matrix, with its declared gaps, alongside the other three required tiers. The source/input
digests accompany every report.

The expanded live run on 2026-10-17 passed **1,156/1,156** checks in 149 seconds, with no missing
cells or cleanup errors: `.cedar/reports/search/sharing-live.json`. This is a run against valid,
synthetic CEDAR artifacts created through real APIs, not a survey of production data. The initial
baseline (`rest-live-02.json`) exposed quoted-value, grouped URL, existence, metadata wildcard,
Boolean-precedence and sharing-filter defects. The fixes also have an OpenSearch matrix using the
shipped mapping (278 integration checks), resource HTTP integration coverage (37 checks), and a
Workspace submit/clear matrix. Two unquoted field-name expectations were corrected to include
`Publisher Name`; findings are resolved against the contract and corpus, never by accepting observed
results as a new oracle. The offline harness has 27 passing self-tests, including concurrency barriers and checkpoint durability.

With checkpoint coalescing in place, consecutive full runs on the same development stack measured
138.8 seconds with one reader and 85.4 seconds with four; both passed the identical 1,156 cells,
with no fatal, browser or cleanup errors. Reports are `.cedar/reports/search/integrated-serial.json`
and `integrated-parallel.json`. The four-reader run observed a maximum of four in-flight requests.

| Search phase | One reader, seconds | Four readers, seconds |
| --- | ---: | ---: |
| Content matrix | 17.2 | 1.6 |
| Paging matrix | 3.3 | 0.3 |
| Access matrix, including ordered setup/transitions | 69.6 | 35.4 |
| Lifecycle | 17.4 | 19.8 |
| Cleanup | 13.8 | 11.7 |
| Complete run, including provisioning/login/readiness | 138.8 | 85.4 |

The complete search tier therefore adds about 85 seconds on this workstation, down from the prior
149-second implementation, without removing any matrix cells. These are harness-runtime observations,
not controlled search-engine benchmarks; index refresh timing and cache warmth vary. Fixture setup,
permission projections and lifecycle transitions now dominate. Report checkpoints fell to 338 writes
and 2.3 seconds in the four-reader run; fixture intents and identities still persist immediately.
The offline harness also runs in development CI and before every standard search smoke tier.

Backend-free Maven tests suppress the application-log queue through the
`cedar.test.suppressAppLogQueue` system property inherited from `cedar-parent`. This is deliberate
test harness behavior: pointing Redis at a dead port while leaving the logger active turns every
request into a connection timeout and can make the HTTP client time out first, producing broken-pipe
failures unrelated to the behavior under test. The queue and logging libraries test Redis delivery,
outage and recovery separately against an embedded real Redis. The property exists only in Maven
test JVMs (Surefire by default and the resource-server OpenSearch Failsafe profile); native and
deployed servers retain the production queue behavior.

The same inherited Surefire configuration pins both CEDAR Redis hosts to `127.0.0.1` and both ports
to the deliberately dead port `1`. Other best-effort queue paths can therefore exercise an absent
Redis without inheriting a developer profile's remote address and waiting for a network timeout.
Dedicated queue tests bypass the CEDAR environment and point their service directly at their
embedded Redis instance.

HTTP write retries remain disabled: Surefire sets `jdk.httpclient.enableAllMethodRetry=false`,
and `TestHttpClient` does not replay failed writes. An empty response does not prove that a server
did not apply a request; retrying can apply it twice. `TestHttpClientTest` covers that boundary.

All microservices install `UnreadRequestBodyFilter` through `CedarMicroserviceApplication` before
the application servlet filters. For HTTP/1, its Jetty response-preparation hook adds
`Connection: close` before the final response headers commit if the request body is still unread
or partially read. This prevents an early authentication, authorization or media-type refusal from
leaving a pooled client with a connection Jetty will close after the response. The hook never waits
for or drains request bytes. Bodyless requests and fully consumed bodies retain connection reuse,
including error responses; HTTP/2 is untouched. The policy is conservative: starting a response
before consuming the body forfeits HTTP/1 reuse even when those bytes are already buffered.
`UnreadRequestBodyFilterTest` holds request bodies back until the response arrives to exercise the
failure deterministically, and also covers chunked bodies, servlet and asynchronous refusals,
partial reads, `100 Continue`, and reuse after consumed bodies. A resource-server failure reading
the next response after an early refusal must be investigated at this boundary,
not hidden by re-enabling write retries.

The 2026-10-18 acceptance run passed the full Java build (8,653 tests reported, six skipped,
no failures or errors), all fourteen deterministic connection-policy cases and the existing
no-replay tests. All fifteen rebuilt service jars contained only Jetty 12.1.13 core/EE10 classes,
verified against the dependency jars, and all fifteen services were healthy/current after local
redeployment. An unauthenticated HTTP/1 probe across two resource-server write routes and four
body-delivery timings found 59 unannounced closures in 80 requests before the change; all 80
responses announced closure afterward. Whole-stack smoke passed, recorded in
`ops/e2e/reports/smoke-gate/0a0a88041cfae3c6.json`; the full build report is
`$CEDAR_HOME/.cedar/build-reports/20261018T170722Z-90e02d85.json`.

Surefire also sets `cedar.test.dependencyTimeoutMillis=1000`. The Mongo and Neo4j client factories
honor that property only when it is present: Mongo server selection/connection and Neo4j pool
acquisition and transaction retry therefore reach the same unavailable-dependency exception paths
in about one second instead of the production drivers' roughly thirty-second defaults. Neo4j keeps
a separate five-second floor for initial Bolt connection establishment; a healthy embedded server's
first handshake exceeded one second on a constrained CI runner, so treating that startup latency as
an outage made the suite flaky. Only the driver `Neo4JProxies` builds keeps that floor. The other
six test-runtime drivers, those of the deletion and restore outboxes, version projection, the
search-permission and create-cleanup outboxes and the DOI store, take the one-second budget for
their first connection too. Mongo's socket read timeout has the same five-second floor for the
same reason: a read from a healthy embedded server is not an outage, and dropping its indexes took
longer than one second while a parallel `cedarcli build java` loaded the machine, failing the admin
tool's provisioning test in two of three builds on 2026-11-15. Local dead ports still refuse immediately, and the outage HTTP tests
carry five-second request deadlines. Normal JVMs have no property and retain the production
timeouts.

Worker processor tests inject short retry intervals directly; the public constructors retain the
production one-second handling retry. This shortens the clock without skipping the queue state
transitions or the retry/dead-letter assertions the tests exist to cover. Blocking Redis consumers retain their one-second idle wait even in tests,
which is what a consumer spends between claims when its queue is empty.

Test servers and in-process HTTP stubs bind to exact `127.0.0.1:0`, letting the OS allocate the
address and port as one listener that does not collide with the native stack or a concurrent Maven
process. Do not use a wildcard address with port `0`: macOS can allocate the same numeric port to a
wildcard and a loopback listener, after which a loopback request may reach the wrong process.
Outage tests keep their allocated listener bound and fail traffic through `TcpFaultProxy`; they do
not stop a dependency and assume its former port remains unused. Redirection goes through
`CedarEnvironmentSource.setOverride(map)`, a process-global test override read by the whole config
layer. A test builds its map by copying `CedarEnvironmentSource.getAll()` and redirecting the stores
it embeds, so whatever that copy holds for the other stores reaches the application it boots.

In a JVM that carries `cedar-test-support-library`, that copy is never the shell's environment. The
library's launcher-session listener installs `CedarTestBaseline` as the override when the JVM's test
session opens. The baseline takes no CEDAR value from the process environment. Every `CEDAR_*`
variable comes from `CedarTestEnvironment`, which holds a complete set for every server component,
and variables outside the CEDAR namespace pass through. A suite therefore behaves the same under a
developer's profile, in a CI job and in a bare shell. The baseline then replaces the addresses: every
`CEDAR_*_HOST` becomes `127.0.0.1`, every server's HTTP, admin and stop port becomes `0`, and every
other `CEDAR_*_PORT` becomes `1`. A store a test does not embed is therefore unreachable rather
than the developer's own, and a server a test boots without choosing its port binds one the OS
assigns. An auto-detected JUnit extension restores the baseline after every test class, so one
class's allocated dependency port never becomes the next class's configuration. Abstract harnesses
reapply their embedded-backend redirect in each inherited `@BeforeAll`. `CedarConfig` rebuilds
whenever the active environment changes, and no reflective `--add-opens` environment mutation is
involved.

The same support library registers a JUnit launcher-session listener that explicitly stops its
shared embedded MongoDB and MariaDB once the suite closes. The JVM shutdown hook remains a fallback
for ordinary shutdown outside a launcher session. A crashed or forcibly killed JVM can leave its
children running. The next CLI preflight refuses to start a test-bearing Maven task while an
orphaned embedded mongod remains, but it does not look for an orphaned embedded MariaDB or Redis
server.

`ops/tests/test_backend_test_port_policy.py` is the static regression guard. It rejects fixed server
environment ports, nonzero test connector ports, wildcard test connectors and wildcard port-zero
socket allocation across the backend repositories and the shared test-support helpers. Embedded
MariaDB port-zero builders must also carry an exact loopback bind argument. Run it from
`cedar-development` with
`python -m unittest ops.tests.test_backend_test_port_policy`.

`ops/tests/test_backend_test_environment_policy.py` guards the baseline the same way. It reports a
test source that reads a CEDAR variable through `System.getenv` or clears the environment override,
and a module that builds a CEDAR configuration without `cedar-test-support-library` on its test class
path, since no baseline is installed there. The OpenSearch `*IT.java` suites are exempt, because
they read the address of the OpenSearch the CI job starts. Run it from `cedar-development` with
`python -m unittest ops.tests.test_backend_test_environment_policy`. Both guards run in the release
tooling CI job.

The suites are JUnit 5. Booted-application tests use `io.dropwizard.testing.DropwizardTestSupport`
started in a static `@BeforeAll` and stopped in `@AfterAll`. Do not use the JUnit 5
`DropwizardAppExtension`: its version bundled with Dropwizard 2.1 is binary-incompatible with the
current JUnit platform.

Suite sizes in a full build of every Java suite on 2026-11-16, 10,413 tests in all, by repository:
artifact-library 1,940, artifact 1,817 (parameterized CRUD over four artifact types on embedded
Mongo), resource 1,452, terminology 849, bridge 650, model-validation 508, core-library 438,
monitor 144, cadsr-tools 139, worker 77, config-library 75, user 43, messaging 38, admin-tool 37 and
group 34. The shared libraries hold 2,123, among them server-rest 480, search-operations 337 and
workspace-operations 273. The repo and OpenView servers run a boot-and-config tier of a dozen tests
each.

### Reproducing a Flake That Depends on Class Order

Test classes share a JVM, so process-wide state can outlive the class that set it. The environment
cleanup above and the Neo4j driver replacement cleanup below address known sources of leakage;
other static state, system properties and test-owned executors still need their own cleanup. Use
this procedure when a failure depends on the preceding tests. The diagnostic does not imply that
the previously fixed leaks remain open.

`-Dsurefire.runOrder=alphabetical` and its `reversealphabetical` counterpart select class order.
Combine either with `-Dtest='Leaker#theMethodThatLeaks,Victim'` to select the suspected leaking
method and the victim class; the `-Dtest` list alone does not specify execution order. Confirm the
actual order in the test output and compare both runs to establish whether the failure depends on it.

Running the whole suspect class first often proves nothing, because state usually escapes from
particular methods rather than from all of them. The job-claim tests show it. Most of their claims
sit at a fixed instant in the past, which any deadline-gated cleanup already clears, and only the
single method claiming at the wall clock leaves a claim that survives one. Name that method rather
than its class, and run both orders after a fix rather than only the order that failed.

Suites that boot an application need the CEDAR variables the CI workflow supplies, and `env:` in a
repository's `.github/workflows/ci.yml` holds them. Sourcing those values runs a suite without a
developer profile's pointers to live services. Each value has to arrive verbatim.
`CEDAR_TRUSTED_FOLDERS` carries backslash-escaped quotes, and `cedar-main.yml` substitutes it into a
double-quoted scalar, so an unescaped quote closes that scalar early. Dropwizard reports the parse
error that follows as `Could not read the CEDAR configuration file cedar-main.yml`, which reads like
a missing file.

<a id="what-the-suites-actually-cover"></a>

### Test Coverage

The shared [layer map](TESTING-RUNBOOK.md#what-each-layer-proves) defines what each kind of pass
establishes. The sections below describe the actual browser workflows and their reliability
contracts; use current reports for execution counts and results.

Browser smoke logs in through Keycloak and verifies request and response headers as part of the
acceptance contract. Use the report for the tested source to establish whether it passed. In Workspace it conditionally renames and deletes a folder, replaces its
permissions twice, updates a group twice, replaces that group's membership twice, and conditionally
deletes the group. It also opens and closes a folder while checking inherited anonymous access,
moves an artifact and a folder through the real destination-picker modal, and enables and disables
OpenView on an artifact; all six commands must send `If-Match` and return an `ETag`. In Designer it
creates a template with two text fields,
saves the same open template twice without reloading, and proves the second `If-Match` is the first
update's returned `ETag`. It then fills and saves an instance, reopens and updates it, checks the JSON
and YAML getters, opens the result anonymously through OpenView, and conditionally deletes the
temporary artifacts through the UI. A failed run can stop before teardown and leave its folder,
template, field, instance, mutation folder or mutation group behind;
`ops/e2e/cleanup-smoke-leftovers.mjs` removes timestamped artifact leftovers, while the smoke's own
catch path removes every fixture whose identifier it acquired before the failure.

`npm run smoke` drives the monolith on its single origin. The split applications are separate
Angular code with a journey of their own, `npm run smoke:workspace:modern:full`, which addresses
Workspace and Designer on their own hostnames, as a native or Docker stack serves them here. It runs
the Workspace journey, the Designer host journey, the account pages and the lifecycle routes. The
Workspace journey covers folders, sharing between two users, ownership transfer in both directions,
CED authoring with two text fields, recovery from an expired token in both applications,
stale-save protection, metadata population, publication and drafts, downloads, OpenView and
conditional deletion. Live BioPortal selection and recovery checks are outside release smoke.

The tier runs these scripts through `split-tier.mjs` in lanes that run at the same time and take
their work from one queue. A unit of that work is one journey or one script. Each process keeps its
own fixtures, browser errors and current step, so a failure in one lane cannot be charged to
another. The core lane first runs the inline chain of the Workspace journey alone, with
`modern-workspace-smoke.mjs --chain-only`. The chain's six steps work on one template, and each
reads what an earlier step made. The general lanes take units from the queue from the start, and the
core lane joins them once its chain has finished. Any lane takes any unit.

The core chain uses Chromium. Two additional queue units run that same dependent chain in Firefox
and WebKit, using `--chain-only --browser=firefox|webkit`. They cover real Keycloak sign-in,
template creation and conditional editing, metadata save/reopen, permissions, uncertain writes,
draft restoration and access-token refresh. They do not repeat the entire independent journey
registry. Each engine uses separate browser contexts and artifacts whose names include the engine
and a random run suffix. Its result records the engine and version. Both additional units use the
existing general lanes, authentication lock, fixture ledger, deadlines and cleanup; they add no
lanes or separate pool of processes.

`journey-engines.mjs` also selects fourteen independent journeys for all three engines: account
switching, tab isolation, sign-in permission changes, draft recovery, metadata and Designer
navigation, metadata and repeated-answer keyboard editing, Designer keyboard editing, Workspace
folder and selection keyboard navigation, the Workspace type filter, metadata return context, and
saving a Designer child as a reusable draft. The type filter is among them because Safari moves
focus out of its popover when a checkbox in it is pressed, and journeys run on macOS, where WebKit
does the same. Their additional 28 units are named `key@firefox` and `key@webkit`; each retains its
canonical scenario inventory, authentication declaration and account-preference mutex. Results and
failure evidence retain the engine, version and canonical journey key. The default tier has 121
units including the core chain, still in six lanes. The one-lane plan includes the same engine
variants.

To reproduce one variant, run `npm run smoke:journey -- account-switch@webkit` from `ops/e2e`.
The focused runner also accepts `--browser=firefox|webkit` with ordinary journey keys. Its worker
launches an engine only when needed, closes the previous engine before switching, and discards its
authentication cookies at that boundary. Initial setup only creates the lane's root folder.

Measured on 2026-11-13 on the 16-core workstation, the previous 94-unit plan passed 300 checks
in 111.6 seconds. With the additional engine variants, the ordinary queue passed all 118 units and
358 checks in 174.5 seconds; a shuffled run passed in 179.6 seconds. Preferring an already-running
engine reduced the ordinary run to 163.0 seconds with the same six lanes and all checks retained.
These are local observations, not a fixed runtime budget. Peak one-minute load was 19.03 during
that run, with no increase in swap used; adding lanes was therefore not the chosen optimization.
The reports and traces are under `.cedar/audits/2026-11-13-browser-boundaries/`.

Keyboard fixtures use platform-appropriate all-control navigation (Option-Tab in macOS WebKit),
reverse Tab to reach Save above a form, and ArrowRight to collapse a text selection at its end.
They neither change system preferences nor replace keyboard activation with a click. State waits
poll synchronous page predicates from Node so embedded Zone.js cannot make a page-side thenable
return early. Login setup requests its list view in the initial URL, avoiding a second navigation
through another lane's temporary grid preference while background report requests are starting.
The error guards and exact saved-value assertions remain active.

An identity unit is a journey that signs in, reauthenticates (including the same user) or logs out,
such as `draft-recovery` and `uncertain-create`, or a script that does so: the account groups page,
the lifecycle routes, the recursive folder deletion smoke and the additional browser chains.
Identity units run at the same time as one another and as every other
unit. Sign-ins contend in Keycloak and in the graph writes each one triggers, so every sign-in, in
any lane, takes the authentication lock described below for the few seconds from the action that
starts it until the signed-in page is ready. A logout ends the single sign-on session of its own
lane, which no other lane shares, and the lane's runner signs in again before its next journey.

A lane that is free prefers the longest available journey using its existing browser engine,
then takes the longest available unit of any kind. This avoids repeated browser launches and
sign-ins without reserving lanes for an engine. Seeded independence runs retain their shuffled
order instead. Each unit's length is its duration in the
newest split report that measured it, cleanup included, and a unit no report has measured counts as
the median of its kind. An unmeasured browser variant borrows its Chromium journey or chain duration for
queue ordering instead, so a long chain does not fall behind short scripts. That estimate is still
marked unmeasured and retains the unmeasured deadline cap until its own successful result exists.
Which lane runs which unit is decided while the tier runs, so the lanes that
would otherwise finish early take a share of everyone else's work. A lane runs its journeys in one
`focused-journey-smoke.mjs --worker` process that stays up until the queue has nothing left for it.
The runner sends that process one journey key at a time over the IPC channel it opened when it
forked the process. Each journey opens a fresh browser context from a clean authenticated baseline,
under a root folder named `Focused journey <stamp> <lane>`. Every context the journey creates is
closed afterward, including secondary-user contexts it forgot to close; cookies, application storage,
routes, listeners and pages cannot carry into the next journey. The browser process stays up. The
worker removes the journey's fixtures and reports the result and its timing. A lane runs each script as a process of its own. Every process signs in through the
login form in a browser context of its own. The core lane starts first, and the others start once it
has made its fixtures, so that its Designer search finds the element it created before the other
lanes' fixtures reach the search index. `node split-tier.mjs --plan` prints the queue, its rules,
each unit's estimate and deadline, and when each lane would finish if every unit took its estimate.

`journey-registry.mjs` lists every journey under its key. A non-null `authentication` reason
makes it an identity unit. The reason is retained in the execution plan. Both
runners enforce this declaration at runtime when a journey calls `withBrowserAuthentication`,
including through shared helpers. An undeclared sign-in fails before its initiating action.

Lane placement alone cannot serialize worker setup, fallback logins or the core chain's second-user
login. `auth-activity.mjs` therefore coordinates explicit browser authentication and REST actor
password grants across processes with `$CEDAR_HOME/.cedar/locks/authentication.lock`. Wrap the
initiating navigation, Sign in again click or logout through authenticated page readiness in
`withBrowserAuthentication`. Ordinary editing and background token refresh remain parallel. The
lock waits up to 60 seconds, names the holder on timeout, releases on exceptions and recovers a dead
owner. Authentication start/end events retain wait duration in the split run's step journal without
credentials. Nested helpers can reuse a held lock. Separate async flows in one process still wait.
`npm run test:journey-runner` exercises cross-process exclusion, crash recovery, classification,
scheduling and scenario inventory without a browser or stack, and runs in CI on Linux and macOS.
`npm run test:journey-harness` runs before the tier. It fails when a journey file exports a journey
the registry does not list, and it drives `split-runner.mjs`, which carries out the plan, through
the queue, the deadlines, the lock, a kill and a signal with stand-in units.

The Designer editing journeys in `designer-editing-journey.mjs` exercise root and nested field
ordering through metadata creation, distant edits in a thirty-five-field template, keyboard card
navigation and Save, authored defaults and constraints consumed by CEE, nested collapse/expand,
and cancel/save/discard navigation. Placement fixtures deliberately use descriptions distinct from
field definitions: draft fields whose descriptions still match are intentionally edited together.
Schema-preservation comparisons treat JSON Schema `required` arrays as sets while checking the
UI order explicitly. Run just this coverage with `npm run smoke:journey -- designer-order
large-designer designer-keyboard designer-default nested-designer designer-navigation`.

The Workspace navigation journeys in `workspace-navigation-journey.mjs` cover nested keyboard
folder traversal, range selection with deletion cancellation and menu focus return, composed type
filters and sorting across reload, listing preferences that follow a folder link and come back
from an account page through the user profile, a fifty-five-resource folder with real paging and
editor return, search-result editing with query/selection/tab restoration, and renamed-ancestor
breadcrumbs. They use the real listing and search APIs; the paging fixture spans the fifty-item
boundary and asserts every identity on both pages. Keyboard selection checks wait for Angular's
rendered frame. Run them with `npm run smoke:journey -- workspace-keyboard-folders
workspace-keyboard-selection workspace-type-filter workspace-listing-preferences
workspace-pagination workspace-search-return workspace-renamed-breadcrumb`.

Workspace opens an address that names no listing preference with the filters, sort and view the
user's profile keeps, and every lane signs in as the same users. The harness therefore opens the
dashboard through `dashboardAddress` in `journey-fixtures.mjs`, which names the default sort and list
view. Listing setup selects its view through the address without writing the account's preferences.
A journey that deliberately chooses a view, filter or sort runs inside `keepingListingPreferences`
and declares `shares: LISTING_PREFERENCES` in the registry, so those journeys run one at a time.
The wrapper records the original preferences before the journey and restores them afterward; the
split runner's sweep restores them if the process is killed first.

#### Journey contracts, diagnostics and reliability

Each journey reports explicit scenario IDs and the user promise it verified. The committed
`ops/e2e/journey-scenarios.json` inventory lists the required scenarios in execution order. A missing,
duplicate, unexpected or reordered scenario fails even when every executed assertion passes. The
focused, parallel and legacy sequential runners enforce the same inventory. A new journey needs a
registry entry and scenarios; a new case inside an existing journey needs its own stable ID.

Each focused worker and the dependent core chain start a Playwright trace for every context they create. A failure retains those
traces, screenshots, page text and accessible control snapshots (including shadow-root input values),
browser errors, recent failed requests, completed
scenarios and cleanup failures in the report's per-journey evidence directory under `reports/evidence-*`.
These directories survive system temporary-file cleanup. A context-close or trace-finalization
failure fails the journey and retains whatever evidence was captured, even if the journey caught
an earlier close rejection. Cleanup still attempts every other context and restores the browser
wrapper. The original assertion and secondary teardown errors are recorded separately. A browser
error arriving during cleanup also fails the journey. Passing journeys remove their evidence. A process forcibly killed before tracing can finish may have no complete
trace; the tier's timeout record, fixture ledger and sweep report still identify it. Evidence contains
test artifact content and can contain session credentials: keep it local and out of Git. Open a
retained trace with `npx playwright show-trace <context-N.zip>` from `ops/e2e`.

In WebKit, a journey page's `goto` and `reload` first wait until the page has had no fetch or XHR
request in flight for 500 ms. A navigation cancels the page's requests, and WebKit reports a
cancelled cross-origin fetch as "Fetch API cannot load … due to access control checks". The Zone.js
copy bundled in the embedded editors raises that as an uncaught browser error, which would fail a
journey whose scenarios had all passed. The quiet period outlasts the Designer's 400 ms pause before
it looks up a child's versions after an edit. A navigation still waiting after 10 s goes ahead, and the
lane log names the requests that were in flight. Chromium and Firefox navigate without the wait.

`draft-recovery` includes explicit `restore-template-expired-sso` and
`restore-metadata-expired-sso` scenarios. They expire the browser's Keycloak SSO cookies without
clearing application storage, require the real username/password form after Sign in again, and
verify restoration, no automatic write replay, conditional save, stored content and a clean reopen.
The ordinary sign-in cases retain coverage of the existing SSO redirect path. Run these together
with `npm run smoke:journey -- draft-recovery`.

Release smoke excludes live BioPortal catalogue, legacy search/class pagination, term selection
and lookup-recovery checks. Browser fixtures use ordinary text fields while preserving the real
artifact, permissions, save, publication and recovery workflows. Terminology's offline route,
local-store, request-validation and version-freezing checks remain. The committed REST inventory
names exactly the remaining checks; no release option skips that inventory gate.

For focused diagnosis and independence checks, after loading the normal native profile:

```bash
npm run smoke:journey -- scalar-roundtrip template-evolution
npm run smoke:journey -- --all --seed=editing-order-1
npm run smoke:journey:verify -- --seed=editing-order-2 --independent scalar-roundtrip template-evolution
npm run smoke:workspace:modern:full -- --seed=editing-order-3
npm run report:journeys
npm run report:journeys -- --json
```

`--all` selects the complete registry. `--seed` gives a reproducible shuffled order; on the parallel
tier it changes queue order while preserving the identity-lane exclusion. Actual lane assignment
still depends on completion times, so the report records both queue order and the executed order.
The verification command first runs the selected journeys in shuffled order, then `--independent`
runs each in a separate process. Omit names to verify the entire registry. The direct focused runner
uses the same machine-wide lock as the tier. `--lanes=1` preserves legacy order and does not accept a
shuffle seed; its individual journeys also use fresh contexts and failure capture.

Every completed focused or split run keeps an immutable record under `ops/e2e/reports/journey-history/`,
including source identity, runtime-selection digest, scenario outcomes, evidence, durations and
failure categories. Reports distinguish first attempts from explicit reruns: pass `--retry-of=<run-id>`
with the same selection and sources to link a retry to the failed attempt. A changed source or runtime
selection is a new observation. The test digest includes nested helpers and fixtures under `ops/e2e`,
including `rest/`, and excludes generated reports, failures, dependencies and saved browser sessions.
The summary reports first-attempt pass rates, recoveries on retry,
successful-run median/p95/max durations, sample counts and failure categories. These categories describe
observed symptoms, not a proven root cause. `--source=<commit-or-test-digest>` filters the summary;
without it the summary spans the retained source versions. Candidate-inventory runs are excluded.
No retry happens automatically, and a passing retry never changes the original failed report.

To deliberately change coverage, record a candidate separately from the committed inventory:

```bash
node focused-journey-smoke.mjs --record-inventory=reports/scenario-candidate <journey-keys>
node journey-inventory.mjs --report=<candidate-report>
node journey-inventory.mjs --report=<candidate-report> --apply
npm run smoke:journey -- <journey-keys>
```

The direct candidate command allows a new registry entry whose scenarios are not committed yet;
the normal npm preflight requires the complete inventory. The first command prints its report path.
The preview lists added and removed IDs. Review that list
and the associated promises before applying it. The updater accepts only a clean candidate report
with no unexecuted journeys, and the resulting inventory must cover the whole registry. Existing
entries outside the selected set are preserved. A candidate run reports `CANDIDATE`, not `PASS`, and
cannot satisfy the full smoke gate; rerun with ordinary inventory enforcement before acceptance.
The full tier also accepts `--record-inventory=<directory>` for a complete inventory migration.

`--lanes=N`, from two to six, sets the number of general lanes beside the core lane. Every lane
drives a browser of its own. The default is five, which the measurements below explain. `--lanes=1`
runs the tier as it ran before lanes existed: all of
`modern-workspace-smoke.mjs`, its chain and then every journey, followed by the other scripts, one
after another, stopping at the first failure.
`cedarcli test e2e --split-lanes N` passes the setting through the gate.

Every unit has a deadline, so a journey or script that hangs cannot hang the gate. The deadline is
three times the unit's newest measured duration plus 30 seconds, at least 60 seconds and at most a
cap of 1,200 seconds. The factor allows for load. A unit of ten seconds or more has taken at most
1.7 times as long in one run as in another, so three times leaves room for a heavier load than any
yet seen. The margin lets a slow unit that is failing report its own failure, since Playwright waits
25 to 30 seconds before an action fails. The floor keeps a unit measured at a second or two from
being judged hung after one such wait. The shorter units have varied by up to 3.7 times, but none
has yet taken more than 18 seconds. A unit no report has measured gets the cap, since nothing says
how long it should take, and the cap also bounds the sequential run's full smoke, which takes about
500 seconds. `--timeout-cap=SECONDS` sets the cap, and
`cedarcli test e2e --split-timeout-cap SECONDS` passes it through the gate. A journey runner has 120
seconds to sign in, and as long again to remove its root at the end.

A unit that overruns its deadline is killed with its process group and every descendant, the
browsers included, which Playwright starts in process groups of their own. The runner then sweeps
what the unit created through REST. A journey's fixtures are all under its lane's root, so the sweep
deletes the root, as one recursive deletion when the server allows it and otherwise item by item. A
journey that makes something in the second user's home names it after the root, and the sweep
removes that too. Every process also notes each fixture it creates in a ledger the runner keeps for
the run, and the sweep removes whatever the ledger holds that neither tree did, which covers what a
killed script made. The failure names the unit, the lane and the elapsed time, the lane takes no
further units, and the other lanes run the units that remain.

Deleting fixtures cannot undo a change to a test user's own account. The profile smoke adds an API
key to the first user's account, so before it adds the key, it notes a restore entry in the same
ledger. The entry identifies the key by the description the smoke gives it, which no other run uses.
The smoke removes the key in its own cleanup and then marks the entry as restored. After a kill, the
sweep applies each unmarked entry through the restoration the smoke itself uses, which reads the
account and deletes only the keys with that description. It never applies a marked entry, so it
never writes over what the smoke put back, and a restoration that finds the key already gone
changes nothing. The sweep's line in the runner's output and its entry in the report list what it
restored, what it found already as it was and what it could not restore. Journeys that change Workspace
listing preferences use the same ledger and restoration mechanism. Each visit has a unique restore
key, so an earlier completed visit cannot hide a later interrupted one. Restoration writes only
`uiPreferences.workspace`, preserving other profile fields. The Settings page writes nothing. Each group the tier creates is a fixture
in the ledger, and each permission and OpenView setting it changes is on a fixture, so the sweep's
deletions remove them.

A lane that fails takes no further units either, and every other lane runs to its end, so one run
names every lane that fails while each unit still runs once. The tier fails when any lane does, or
when a unit is left that no lane could run. A first SIGINT, SIGTERM or SIGHUP stops every lane. A
journey runner closes its browser, which ends the journey in flight, and removes that journey's
fixtures and its root. Any other process dies at once, and the runner sweeps what it created once it
has. The verdict is `INTERRUPTED`, and the exit status is 130. A second signal kills every process
and its browsers at once and forgoes both, which can leave each lane's root folder in the first
user's home.

Only one split tier runs on the machine at a time. Two runs on one stack see each other's fixtures
and contend for the same sign-ins. A run takes a lock at start, the file
`$CEDAR_HOME/.cedar/locks/split-tier.lock`, which holds its PID, start time, command, working
directory and host. Every session on the machine shares that directory, whichever checkout of
`cedar-development` it runs from, while the e2e reports directory belongs to one checkout, so a run
from a worktree would never see a lock kept there. Without `CEDAR_HOME`, the runner uses the
directory that holds its checkout. A second run refuses at once with exit status 75, naming the
holder's PID, start time and command, and writes no report. A lock whose holder is no longer
running, or whose PID now belongs to a process that started after the lock was written, was left by
a run that was killed, and the next run replaces it and says so. The runner releases the lock on
every way out, a signal included. Each run also keeps its fixture ledger and every script's
evidence, its screenshots and result files, in a directory of its own made with `mkdtemp` and named
in the report, so not even a run that bypasses the lock can overwrite another's evidence.

Lanes see one another's fixtures wherever a listing spans folders. Workspace's top search returns
every artifact whose name shares a word with the query, fifty to a page and sorted by name, so a
journey reads every page of a search, as it does of Shared with Me.

On 2026-10-17, on the 16-core workstation with 32.2 of its 33.8 GB of swap in use, a sequential run
took 564 seconds and a run in the default lanes took 120, with the same 186 checks. The queue had
projected 114 seconds. Each lane was busy for 115 to 119 seconds and idle for at most 3.4, and
starting and stopping a lane's journey runner cost it less than 2 seconds. With the lanes fixed in
advance, the same tier had taken 185 seconds, because the general lanes were busy for 182 and 178
seconds while the identity lane finished at 103 and the core lane at 42. The load average peaked at
14.6 in the queued run and at 9.6 in the sequential one.

On 2026-11-11, with the swap nearly empty and 270 checks, two gate runs took 143.5 and 144.8 seconds
under the earlier rule, which ran identity units in a lane of their own, one at a time. That lane was
busy for about 140 seconds, of which its units spent 21.5 holding the authentication lock, while the
other lanes were busy for 133 to 143. Adding general lanes therefore could not shorten the tier. With
identity units free to run in any lane, four general lanes took 122.1 seconds, five took 107.7 and
112.3, and six took 98.9 and 99.9. Every run passed. Each added lane slowed the units a little: the
lanes' combined busy time was 585 seconds with four, 609 and 625 with five, and 635 and 656 with six,
against 566 before. The load average peaked at 13.9, 12.3 and 14.0. Up to five identity units ran at
once, and the longest wait for the authentication lock was 3.8 seconds, against its 60-second limit.

`ops/e2e` holds the two whole-stack tests, and they answer different questions. `npm run smoke:rest`
drives the REST API directly (timings below), and reaches what no unit suite can: the artifact
write path (which proxies, so the per-service suites cannot follow it), publish and create-draft,
whether the graph and the artifact server agree, and the things a real running stack does that an
embedded one cannot. It signs in with a password grant through `cedar-e2e`, the development realm's
client for test scripts, using the credentials already in the profile, so there are no API keys to
keep. CEDAR's web client, `cedar-angular-app`, accepts only the browser's authorization-code flow
with PKCE. Access tokens last five minutes, so the tier renews each user's token shortly before it
expires. A realm created before the test client existed gets it, with the web client's restrictions
and the realm's lifetimes, from `cedarcli dev keycloak-realm`. Run one suite with `npm run smoke:rest -- <name>`;
the suites are `addressing`, `administration`, `apidocs`, `artifacts`, `authentication`, `bodies`,
`categories`, `contract`, `deletion`, `download`, `error-reports`, `errors`, `finding`, `folders`,
`freeze`, `group-sharing`, `groups`, `inclusion`, `mcp`, `messaging`, `negotiation`, `openness`,
`pagination`, `profiles`, `pull-versions`, `search`, `sharing`, `term-search`, `validation` and
`versioning`. The committed
`rest/expected-checks.json` inventory records exact suite/section/check identities; a passing run
must execute that same ordered inventory, so an early return, removed loop or conditional omission is
a failure even when every check that did run passed. Freeze keeps the inventory stable when the local
terminology store is absent by recording its seven checks as skipped rather than silently omitting
them. Only HTTP 404 from version discovery permits that skip; authentication errors, server errors
and malformed successful replies fail. `term-search` follows the same rule for its twelve checks. It
asks the terminology server one search of each kind the term picker makes, for classes, branches,
an ontology, value sets and properties, and holds each answer to the rule the picker applies before
it reads one. The picker's own tests answer from responses written by hand, so this is the one place
a change in the server's answers meets what the picker accepts. The suite keeps its own copy of
the picker's rule, and `rest/term-search.test.mjs` holds that copy to the picker's
`response-validation.ts` from the sibling checkout, case by case, and skips where the picker is not
installed. Cleanup verifies HTTP 404 after deletion; an unsuccessful
read is not evidence of absence. `download` includes JSON / YAML / compact-YAML export and
read-negotiation across all four artifact kinds.

`mcp` starts the built `cedar-artifact-rest-mcp` jar over stdio with the first test user's API key,
read from that user's profile, and takes three canned templates from `cedar-artifact-library`'s test
resources through `validate_artifact`, `create_template`, `get_template` and `delete_template`, and
one template through `update_template`. Each step is confirmed through the resource server. The suite
fails when the jar is missing or older than its sources, so run `mvn package` in
`mcp/cedar-artifact-rest-mcp` first. The report's `mcpSources` records the head commit and
uncommitted state of the four MCP repositories under `$CEDAR_HOME/mcp`, and the REST MCP jar's
SHA-256. Native development smoke accepts an uncommitted REST MCP build when the report
identifies its jar by SHA-256, and marks that evidence development-only. Train smoke and release
gates still require a clean MCP commit; a development result cannot authorize a release.

`errors` sends each server only the kinds of refusal its operations allow, so a server whose
operations take no JSON body gets no malformed-body check. It requires 401 for every operation
asked without credentials. Each such request is otherwise well formed, with an empty JSON body,
the required query parameters and an `If-Match`, so that only the missing credential can refuse it.
An operation that reads its input before it authenticates belongs in the suite's `VALIDATES_FIRST`
table with its reason, and the table is empty. A 5xx answer to a probe that names an identifier,
sends a body or asks for a route fails the run, unless it is a 502 or 503 the suite documents as an
upstream answer.

`administration` asks every server's `/insight/*` routes and every monitor report as the first test
user, who holds no administrative role, and requires 403. It requires 403 for the reset and
regeneration commands as well, which are sent only because each must be refused before it starts.
`profiles` changes one of the first user's preferences and puts it back, and reads the summary only
that user may read. `messaging` sends the second user one message, stamped with the run, and makes
the changes only its recipient may make. The messaging server has no route that deletes a message,
so the message stays in that user's list, read.

`npm run test:rest-harness` runs every `rest/*.test.mjs` file without a running stack. Release tooling
CI runs that same command after installing its dependencies and checking out the eleven servers'
committed OpenAPI schemas. It covers error and success contracts, runner safeguards, freeze
capability checks, cleanup and scheduling.

`pagination` checks fractional, overflowing and nonnumeric paging values, invalid sort and typed
filter values, and the shared error envelope on those refusals. It keeps the bridge's refusals of
an invalid authority-search page, which the bridge makes before it asks a registry. The checks that
page through the live ROR registry run in `npm run smoke:rest:live-authorities`
(`rest/live-authorities.mjs`), which gates nothing, so an outside service cannot fail the tier. Empty optional string filters are
normalized to absent at the HTTP boundary and retain their defaults. `group-sharing` checks direct
Viewer plus group Editor and overlapping Viewer/Editor groups, including immediate loss of write
authority when the stronger grant or group is removed. `sharing` sends a real artifact PUT with an
ETag acquired before revocation, verifies unchanged stored content and revision after refusal, and
retries the same request after access is restored.

The success-response checks in `rest/response-contract.mjs` validate group reads, folder permissions,
folder listings, user summaries and profiles, and Monitor boards and request rows against their committed OpenAPI 3.0 response schemas using Ajv and ajv-formats.
Call sites record fixed checks outside polling loops; there is no environment switch or automatic
check per HTTP call. Required fields, nested references, formats and types are enforced without
coercing responses; extra properties follow each schema's own rule. The error sweep also validates
refusals against each service's `CedarError` schema, including null enums and mixed diagnostic values. This supplements the existing
behavioral assertions and does not replace the model schemas that govern artifact documents.

On the 16-core workstation, run `cedarcli test e2e --rest-workers 4`. The REST runner uses two
workers by default, bounded to one through four, and four is both the ceiling and the fastest
measured setting. Use `--rest-workers 1` for the serial diagnostic path. For an individual REST invocation, the equivalent is
`npm run smoke:rest -- --workers=4` after loading the normal profile. The standalone
REST invocation does not replace the release smoke gate.

Fifteen audited suites may overlap. Each has its own working folder, asynchronous
check context, creation tracking and cleanup registry. The `folders`, `groups`,
`categories`, `authentication`, `pagination`, `contract`, `administration`, `profiles` and
`messaging` suites run exclusively after that parallel batch: their home guards, protected group
operations, category tree, account credentials, global counts, administrative commands, user
profile or message lists require a stable surrounding stack.
New suites default to exclusive execution. One worker preserves the original suite
order. Result merging restores the canonical suite order while preserving the check
order within each suite, so the same exact inventory applies at every worker count.

After all suites drain, independent cleanup registries overlap within the same worker
budget, each retaining its own reverse creation order. The shared parent is deleted
last. A first interrupt stops new suites, drains active work and then cleans up;
a second interrupt forces exit. Preflight, final leftover checks and worker health
checks still surround the entire run. Do not run separate smoke processes or other
fixture-mutating tests simultaneously against the same stack. The gate's own tiers are the
exception. `cedarcli test e2e` runs the REST tier beside the browser, split and search tiers, and
the split tier's lanes run beside one another, each under a root folder of its own. Every sign-in
in those tiers takes one machine-wide authentication lock. The REST tier's two checks of global state
allow for the others: its leftover checks ignore a stamp later than its own run's, which belongs to
work that started after it, and it reads the three services' document counts again until they
agree, at most ten times. Browser work starts only once the REST tier publishes an atomic
signal that its initial inventory and worker checks are done, so that inventory cannot mistake a
group a browser tier has just created for an earlier run's leftover. An absent or malformed signal
makes browser work wait for the REST tier to finish.

Reports include `workers`, `suiteTimings` and `phaseTimings` (setup, suites, teardown
and postflight). Each REST request times out after `CEDAR_REST_REQUEST_TIMEOUT_MS`, 120 seconds by
default, and the runner stops itself after `--deadline`, 1,200 seconds by default, as it does on a
first signal: active suites drain and the teardown runs. `cedarcli test e2e` gives the tier 1,800
seconds and records an overrun as exit 124 with `timedOut` in the gate record.

`npm run test:rest-harness` verifies bounded scheduling, exclusive
barriers, interruption, report attribution, cleanup ordering, partial-inventory refusal and the
success-schema pilot's rejection of malformed responses; it also runs before
every `npm run smoke:rest` invocation.

On the 16-core M4 workstation (2026-09-24), all 1,063 checks passed in 118.6 seconds
with one worker, 72.8 with two and 46.4 with four. Those initial comparisons used the
same isolated fixtures and included cleanup and postflight. Suite-only parallelism
with serial cleanup took 86.7 seconds at two workers; overlapping independent cleanup
registries accounts for the additional reduction. These are local measurements,
not a CI performance guarantee.

Ten subsequent four-worker runs passed on the first attempt, each with 1,063 passes,
zero failures/skips, the exact serial check identities and verdicts, no leftovers and
healthy worker consumers. Mean elapsed time was 51.26 seconds, range 47.3–55.2: about
57% less than the serial baseline. Local logs and JSON reports are retained under
`.cedar/build-reports/rest-repeat-10-20260924T162831Z/`.

In the September baseline, only the REST tier ran concurrently. Five sequential runs of `cedarcli test e2e --rest-workers 4` on 2026-09-25 all passed, and
their wall-clock times ranged from 276 to 284 seconds. The gate records of four of them give the
tier breakdown:

| Tier | Checks | Mean seconds | Range |
| --- | ---: | ---: | --- |
| REST, four workers | 1,063 | 51.6 | 49.2–54.4 |
| Browser smoke | 29 | 144.8 | 141–148 |
| Split-frontend journey | 45 | 76.5 | 74–81 |
| Whole run, as recorded | | 273.4 | 271.3–275.5 |

The two browser tiers run serially and take about 81% of a run, while the REST tier executes more
than nine tenths of its checks in under a fifth of the time. The CLI's own preflight adds about
eight seconds to the recorded time. A gate record is named by the digest of the sources it tested,
so a second run against unchanged sources replaces the first run's record, which is how the third
run's breakdown was lost.

On 2026-11-12, against clean sources and an otherwise idle workstation, a gate that ran the four
tiers in sequence took 363.5 seconds. Two gates that ran the REST tier beside the others took 256.4
and 257.9, about 29% less. All three passed. The REST tier now finishes inside the browser and split
tiers, so a run lasts as long as the browser, split and search tiers end to end, plus the CLI's
preflight. Two gates on 2026-11-11, before the split tier's lanes changed, had taken 412.0 and 416.7
seconds.

| Tier | Checks | In sequence, seconds | REST beside the others, seconds |
| --- | ---: | ---: | --- |
| REST, four workers | 2,332 | 106 | 86, 88 |
| Browser smoke | | 62 | 64, 63 |
| Split-frontend journeys, five general lanes | 270 | 114 | 115, 115 |
| Artifact search matrix | 1,248 | 81 | 77, 80 |
| Whole run, as recorded | | 363.5 | 256.4, 257.9 |

Development E2E requires **packages from the current development sources of ALL components**, including every
frontend library and embedded component in every host. Follow the
[mandatory reactor freshness contract](FRONTEND-RUNBOOK.md#the-reactor) before running this gate.
`cedarcli test e2e` does not rebuild the frontend graph: a green result against old pins is not
acceptable latest-development evidence. Use `cedarcli build frontends` to build, deploy and
verify the complete current-source selection and run smoke; a standalone rerun may reuse that
selection only while its sources, resolved package hashes and served bytes remain verified and unchanged.
The reactor supplies local SNAPSHOT packages automatically, including uncommitted edits. Do not
require registry publication, pin updates, commits or CI waits before this development workflow.
Never restore an older component or runtime selection to make smoke pass. Backend binaries must
likewise be built from the development sources under test and redeployed before acceptance.

`cedarcli test e2e` runs every tier in one command and records the run as the evidence the train
and release preflights require. Before anything runs it reads the controller's status and refuses
while any managed service is unhealthy, stale, or served by a process the controller does not
manage. It also refuses while the frontend reactor's deployed build, which `.reactor/runtime.json`
names, was made from another commit than the `develop` head of any repository it built, since the
frontends then serve code the record would not name. The remedy is `cedarcli build frontends`. A
repository that build took from a tree with uncommitted changes is recorded as dirty, and the record
names the build as `frontendBuild`.

The build record says what the reactor built. Each host serves the packages installed in its checkout
and the tree its own start built there, so the gate also reads what is served. The reactor stamps
every package it stores with the commit, dirty state and content digest of the source it built,
under `cedarBuildInfo` in the package's `package.json`. Each package a host installed from the build
must carry that stamp, and the stamp must name the commit the build record names or the same
content digest. A result the reactor reused from an earlier commit of identical content keeps that
commit's stamp, and the digest identifies it. The Embeddable Editor copies that Workspace and the
Template Editor serve from their own trees must equal the bundle in the installed package. The
Template Designer's `app/components/manifest.json` must give the digests of the installed packages'
files and of the bundle it serves. A development start of Workspace or the Template Designer writes
`/config/build-info.json`, as a server payload does. That file must name the host's `develop` head
and a digest equal to that of the tree the host serves, and a start from a dirty tree marks the host
dirty. A host or package with no stamp, or with a stamp of another commit, stops the run. The remedy
is `cedarcli build frontends`, which stores stamped packages and restarts the hosts.

Some repositories reach the stack without a controller row. Keycloak loads the event listener from
the jar that `cedarcli dev copy-keycloak-listener` copies into `$CEDAR_KEYCLOAK_HOME/providers`. The
gate requires that jar's cedar-parent stamp to name the listener's `develop` head, and Keycloak's
process to have started after the jar was installed. The gate and the tiers run straight from the
cedar-cli and cedar-development checkouts, whose heads and working trees are what ran, so the gate
refuses to run from any other copy of the CLI, such as a worktree. The other train repositories that
neither the Java build nor the frontend reactor deploys put nothing on the native stack, so no run
tests them and the gate checks none of them. They are the Docker recipes, the administration and
caDSR tools, the component demos, and the POM-only projects cedar-clients, cedar-libraries and
cedar-project.

The gate then records the `develop` head of every train repository and clears OpenSearch's query
cache. It starts `npm run smoke:rest`
in the background, runs `npm run smoke`, `npm run smoke:workspace:modern:full` and
`npm run smoke:search` one after another beside it, and writes `reports/smoke-gate/<digest>.json`,
where the digest names the set of heads, beside a `latest.json` copy. The query cache keeps every
query it has cached until it evicts that query by count or by estimated size. Lucene estimates a
compound query at 1 KB, while each wildcard pattern CEDAR's search builds for a `*term*` can hold up
to 180 KB. Across runs these queries can fill the local OpenSearch heap until its circuit breaker
refuses every search and all the tiers fail together. A clear that fails is reported, and the tiers
run anyway. After the last tier it reads
the heads, the working trees, the controller's processes and the deployed frontend build again. A
head that moved, a clean tree that gained changes, a service served by another process or gone stale,
or another frontend build turns the record into a failure that lists each change under
`changedDuringRun`, since some tiers then ran code the record does not name. Restarts do not wait for
the local-stack lock, so restart nothing on the stack while the gate runs. The browser tier is
given, as `CEDAR_EXPECT_CEE_VERSION`, the version `cedar-embeddable-editor` declares at its recorded
head, and fails when the Metadata Editor or OpenView renders any other; the record keeps it as the
tier's `expectedCeeVersion`. An exit code does not say which checks a tier made, so the browser and
split tiers must also show that they ran their whole inventory. Each browser script writes the
steps it completed into the directory `CEDAR_BROWSER_SMOKE_REPORTS` names, and the record requires
them to be exactly the steps `ops/e2e/browser-steps.json` commits. A script that gains a step must
add it there, which `smoke-steps.test.mjs` enforces. The split tier's report must show every unit passed,
nothing left unrun and each journey in `ops/e2e/journey-scenarios.json` run with exactly its
committed scenarios. A tier without that evidence is recorded as failed, and the gate refuses it.
The split and search tiers
cannot overlap, since both hold the split tier's lock. The REST tier's output goes to
`rest-smoke-<digest>-<uuid>.log` beside its report rather than to the terminal, and the gate names
the file when the tier fails. The record names what the stack ran, so a checkout with another
commit than its `develop` head checked out stops the run before it records anything. A modified or
untracked file marks its repository dirty, since the build compiled it, and the gates refuse a dirty
repository. A train repository not checked out here is named, and the gates refuse a train or a
release that captures it. `cedarcli publish train` and `cedarcli release plan` look up the
record for exactly the heads they are about to ship, so a rerun against newer heads never displaces
the record an older train still needs. The REST tier's own report is kept beside it as
`rest-smoke-<digest>-<uuid>.json`, the split tier's as `split-smoke-<digest>-<uuid>.json`, and the search
tier's as `search-smoke-<digest>-<uuid>.json`. Each attempt's evidence has a path of its own, so a
refused or killed run cannot inherit a previous pass or show an earlier attempt's failures. The REST gate independently compares every
check with the committed inventory and requires all suites, consistent counts, completed timestamps
and a passing verdict, even when the process exits zero. It also refuses any skipped check that
`ops/e2e/rest/allowed-skips.json` does not name with the reason the run recorded, because a skipped
check carries the same identity as a passed one and proves nothing about the deployment. The
allowlist holds the skips this workstation cannot avoid, each with its one reason, and the REST
runner fails any other skip itself. It is empty today. No CEDAR operation marks a folder special, so
the pagination and search suites mark a folder of their own in the graph through Neo4j's HTTP
endpoint, with the credentials the profile exports, and a run without them fails those checks. A store without DOID or CEDARVS, or a missing artifact service
key, therefore fails the tier instead of thinning it. Records without validated REST evidence
require a fresh run. The search gate checks every planned cell against the actual checks, requires
all six families (content, access, paging, protocol, lifecycle and browser), and fails
on missing, duplicate, skipped or failing cells, incomplete execution, browser errors or cleanup
errors even if the process exits zero. Older three-tier records cannot satisfy the gate. The split tier's
report says how long each lane and each process took and how it exited, how long each step of the
chain and each journey took, and the machine's load average and swap at start, at peak and at end.
Its schema 2 names every lane with its journeys and scripts, its time, its exit code and the step it
failed in, and lists every failure, while the fields schema 1 had still name the first failing
script and step. Schema 3 keeps every field of schema 2. It adds, for each lane, the units it ran
with their timings and outcomes, its busy, overhead and idle time, any unit that overran its
deadline and what the sweep after that kill removed. At the top it adds the lock's holder, the
deadline settings, every timeout and sweep, the queue's order and the run's evidence directory. The
gate record keeps the lanes with their units, every failure and timeout, a count of what each sweep
removed and the five slowest steps, so a failed run names each place it failed, and it reads a
report of any of the three schemas. A run the lock refused writes no report, and the gate records
it as refused rather than reading whatever file is at the report's path.

Every run writes `reports/rest-smoke.json` by default; `--report=PATH` chooses another file. The JSON
records the selected suites, pass/fail/skip totals, duration, inventory verdict and each individual
check for CI artifact upload. A deliberate coverage change regenerates the inventory only from a
clean pass:

```bash
npm run smoke:rest -- --update-inventory
```

Inventory updates require every suite. A partial selection with `--update-inventory` exits with
code 2 before authentication, fixture creation or report writes; run a selected suite without that
flag for diagnosis. The runner also refuses to replace the inventory after a failure or interruption.
It inventories timestamped smoke folders and categories before and after the run, failing if an earlier run leaked
state or the current teardown did not restore the baseline.

Checks leave the inventory only by name. `rest/retired-checks.json` names every check identity retired
from the inventory, each with the reason it was retired, and an inventory update that would drop an
identity the list does not name is refused. `cedarcli test e2e` applies the same rule to the committed
inventory: when it has lost an identity that the last passing run's inventory held and the list does
not name, the REST evidence is invalid, and the gate record lists the lost identities as
`droppedChecks`.

An interrupted run still cleans up after itself. `SIGINT` or `SIGTERM` stops it at the next suite
boundary, the teardown a finished run performs runs anyway, and the verdict is `INTERRUPTED` with exit
130 rather than a pass covering only the suites that ran. A second signal exits at once and forgoes the
cleanup, which is the way out of a suite that will not return. Before this, a killed run stranded its
whole working subtree. Thirty-two artifacts from one such run sat in the first user's home for thirteen
hours, through several later runs that each cleaned up after themselves and reported success. Tearing
down from inside the signal handler was tried and is the wrong shape: installing a handler suppresses
the default exit, so the run carries on while that cleanup deletes artifacts out from under suites still
using them, which surfaces as a screenful of unrelated failures and a working folder that cannot be
deleted.

Teardown also reports what it was never told about. Every folder and artifact a POST mints is recorded
against the suite that was running, and anything created but never registered for deletion is named,
attributed to that suite, and swept. Every suite registers correctly today, so this reports nothing;
what it buys is that a suite which forgets cannot leak inside a run that passes.

Attributing a leftover starts with the timestamp in its name, and that timestamp is UTC. `REST Suites
2026-08-19T04-27-53` was created at 21:27 the previous evening in Pacific time, seven hours earlier
than it reads, which is enough to credit one run's mess to another.

`ops/e2e/cleanup-smoke-leftovers.mjs` finds and removes them, in the first user's home and in the
second user's, where the suites acting as that user leave what they make. The REST tier's own
leftover checks read both homes, the category tree and the group listing. Run with no arguments the
tool reports what it found and deletes nothing; `--apply` deletes. It keys on that same run stamp, and a stamped folder
carries its whole subtree, so an artifact the suites created inside a working folder without stamping
its own name goes with it. The split tier and the focused journeys name their working folders
`Focused journey <epoch milliseconds> <lane>` instead, and the tool keys on that number too. Until it
did, a run that died before its teardown left its lane folders behind for good, and they filled the
searches of later runs. Deletion follows dependency order: instances before the templates they
populate, elements and fields after the templates that embed them, folders last and deepest first,
since a folder still holding anything cannot be removed. A JSON list of `[type, name, id]` triples
still deletes exactly those, for when a run has already named its casualties.

**It covers the category tree, which sits outside the folder tree.** Two stray categories from that
interrupted run survived a cleanup that walked only folders, and were found the next day in the
Workbench's category filter rather than by anything that reported on the run. Deleting one needs
`CEDAR_ADMIN_USER_API_KEY`, since a category belongs to the administrator who created it, and the
tool refuses rather than half-finishing when the key is absent. Matching is by the stamp in the name
and not by `schema:identifier`: the suite that exercises renaming leaves the parent category's
identifier null.

Anything younger than fifteen minutes is reported and skipped, because a run still in flight names
its working folder exactly as a dead one did and two sessions share this stack. `--min-age=0`
includes it, which is what to pass when the run is known to be over.

### Code Coverage

JaCoCo measures which lines and branches of CEDAR's Java code the suites execute. `cedar-parent`
attaches its agent to every Surefire and Failsafe JVM on every build that runs tests, so a local
build runs its suites exactly as CI does. Each module that runs tests writes its own report:
`target/site/jacoco/` for Surefire suites and `target/site/jacoco-it/` for Failsafe ones. CI
uploads the reports as the `coverage-reports` artifact. `-Djacoco.skip=true` runs one Maven build
without the agent:

```bash
./mvnw verify -Djacoco.skip=true
```

Three properties of the reports matter when reading them.

- **A report credits a module only with its own tests.** JaCoCo reports on the classes a module
  compiles, so library code that a server's suites run counts toward neither the server's report
  nor the library's. A server's report does cover the server itself, because the suites start the
  Dropwizard application inside the test JVM rather than calling a separate process.
- **Only CEDAR's own classes are instrumented.** The embedded Neo4j, MongoDB, Dropwizard and Jersey
  run in the same JVM. Measuring them would cost time and say nothing about CEDAR, so the agent
  instruments only classes under `org.metadatacenter`.
- **Generated classes are excluded.** `cedar-cadsr-tools` compiles xjc output and excludes it in
  its declaration of the JaCoCo plugin.

Because of the first property, `cedarcli build` reports three figures after a build that runs Java
tests. It reads each module's own-test figure from its report. It then merges the execution data of
the test JVMs the build ran and credits each module's classes twice: once with the tests of the
module's own repository, and once with any test that ran them. The repository figure is what the
repository's CI tests before any consumer sees a change. It exceeds the module's own figure where one
module is tested from another in the same repository. `cedar-microservice-libraries` tests its Neo4j
persistence layer, and the test-support library's harness, from `cedar-library-integration-tests`,
and the bridge server's application suites exercise its core module. The test-support library's own
floors therefore count its unit tests alone: on 2026-11-16 they covered 35.7% of its lines and 35.4%
of its branches, against floors of 33%, and the integration suites' share of it counts in the
repository's merged figure. The console shows the three figures in one
line, and `$CEDAR_HOME/.cedar/coverage/<UTC timestamp>.json` holds them per module and per
repository, for lines and for branches. `cedarcli build diagnostics` removes records older than its
`--days`, as it does failed-build bundles. cedar-project's CI job, which runs every server's suites
against the develop libraries in one reactor, runs the same report through
`python -m org.metadatacenter.coverage`. It writes the figures into the job summary and uploads the
JSON as the `coverage-summary` artifact. On 2026-11-04 the estate stood at 75.4% of 58,654 lines by
each module's own tests, 84.3% by each repository's own tests and 88.7% by any test, and at 70.8%,
76.1% and 78.8% of 23,869 branches. The record also lists every module that has no tests, at 0% by
its own tests, among them the messaging core and the permissions operations library.

`cedarcli build java` and `cedarcli build all` hold the repository and any-test figures as a gate.
Each module's line and branch figures by its repository's tests and by any test are recorded in
`cedar-cli/assets/coverage/recorded.json`, and the build fails when one falls more than two points
below its recorded value, when a recorded module goes unmeasured, or when the merged figures cannot
be computed, for instance because the local Maven repository lacks JaCoCo's libraries. Narrower
builds, such as `cedarcli build this`, only report. `cedarcli build record-coverage` previews new
recorded figures from a coverage record and writes them under `--apply`. Commit them with the change
that moved them.

The agent reaches a test JVM through the `argLine` property that `prepare-agent` sets. A module
that configures Surefire's or Failsafe's `<argLine>` itself must begin it with `@{argLine}`.
Otherwise its tests run without the agent, and its report reads zero with no error. No module sets
one today.

Measured on 2026-10-19, the agent's cost is within run-to-run variation. `cedarcli build java`
took 230 seconds with it, against 217 and 227 seconds for the two full builds before it without.
`cedarcli build this` in `cedar-resource-server` took 118 seconds without it and 116 with it.

Each tested module has two floors, which JaCoCo's `check` goal enforces in the `verify` phase of
every build that runs tests. `cedar.coverage.line.minimum` in the module's own POM is the share of its
lines its Surefire suites must cover, and `cedar.coverage.branch.minimum` the share of its branches,
the decisions its code makes. Each was set two points below the figure measured from a clean build,
rounded down. The branch floors were set on 2026-10-26. The line floors were set on 2026-10-19 and
raised on 2026-11-04 in the 19 modules whose coverage then stood more than five points above them.
Where CI measured a module lower
than a local build did, because some of its branches run only on some timings, the floor follows the
lower figure. A comment beside each records the figures. `cedar-parent` defaults both properties to
zero, so a module without a floor of its own has none, and the check skips a module that ran no
tests. The floors use the module's own figure, not the any-test one, so they cannot be met by another
repository's suites. A module tested mainly from a sibling, such as
`cedar-workspace-operations-library` at 40.2% of its branches, is held by its floor only to what its
own tests reach, and by the full build's gate to its repository and any-test figures. To raise a floor after adding tests, set the property to the new figure less two points.
Lowering one is a decision to accept less coverage, and the commit should say why.

### Mutation Testing

Use PIT for Java under the shared [mutation-testing policy](TESTING-RUNBOOK.md#mutation-testing).
The procedure below covers scratch setup, integration JVMs and cleanup; PIT is outside ordinary
build/CI gates. On 2026-11-30, PIT took about 2.5 minutes over `cedar-model-validation-library`
on eight threads.

#### Running PIT in a Scratch Copy

PIT runs in a scratch copy of a repository, never in the checkout. Its plugin is declared only in
the copy's POM. No real POM names PIT, and no commit adds it, so its pinned versions live in the
copy rather than in `cedar-parent`. `git archive` makes the copy from a commit, which leaves the
working tree untouched and gives the run a known source:

```bash
SCRATCH=$(mktemp -d)
git -C "$CEDAR_HOME/cedar-model-validation-library" archive HEAD | tar -x -C "$SCRATCH"
```

Then add the plugin to the copy's `<build><plugins>`. `pitest-maven` 1.30.2 with
`pitest-junit5-plugin` 1.2.3 runs CEDAR's JUnit 5 suites. `targetClasses` selects the classes to
mutate, and a run is most useful when it names the classes under study rather than the whole module:

```xml
<plugin>
  <groupId>org.pitest</groupId>
  <artifactId>pitest-maven</artifactId>
  <version>1.30.2</version>
  <dependencies>
    <dependency>
      <groupId>org.pitest</groupId>
      <artifactId>pitest-junit5-plugin</artifactId>
      <version>1.2.3</version>
    </dependency>
  </dependencies>
  <configuration>
    <targetClasses><param>org.metadatacenter.model.validation.*</param></targetClasses>
    <targetTests><param>org.metadatacenter.*</param></targetTests>
    <threads>8</threads>
    <timestampedReports>false</timestampedReports>
    <outputFormats><param>XML</param><param>HTML</param></outputFormats>
  </configuration>
</plugin>
```

Run it from the copy. The JaCoCo agent adds nothing to a mutation run, so `-Djacoco.skip=true`
leaves it out:

```bash
cd "$SCRATCH"
./mvnw -B -Djacoco.skip=true test-compile org.pitest:pitest-maven:mutationCoverage > pit.log 2>&1
```

The report is written to `target/pit-reports/`. `index.html` shows each class's source with its
surviving mutants marked, and `mutations.xml` lists every mutant with its status and the test that
killed it, which makes a before-and-after comparison a matter of comparing two files.

#### Server and Integration Suites Under PIT

A suite that starts an application or an embedded store needs three further steps.

First, the suite builds its configuration from the CEDAR variables. Source the develop profile, as
for any Maven command run outside `cedarcli`, before starting the run:

```bash
export CEDAR_HOME=$HOME/CEDAR CEDAR_PROFILE=develop
source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
```

Second, PIT starts test JVMs of its own and reads none of Surefire's configuration. The system
properties and environment variables that `cedar-parent` gives every Surefire JVM therefore have to
be repeated in PIT's `jvmArgs` and `environmentVariables`. Without the first property, for example,
the test-support library's class-isolation extension is never registered, and one class's
environment override leaks into the next. Compare the list with the Surefire
`systemPropertyVariables` in `cedar-parent` when either changes:

```xml
<jvmArgs>
  <value>-Djunit.jupiter.extensions.autodetection.enabled=true</value>
  <value>-Dcedar.test.suppressAppLogQueue=true</value>
  <value>-Dcedar.test.dependencyTimeoutMillis=1000</value>
  <value>-Djdk.httpclient.enableAllMethodRetry=false</value>
  <value>-Dcedar.test.embedded.keepAcrossSessions=true</value>
</jvmArgs>
<environmentVariables>
  <CEDAR_REDIS_PERSISTENT_HOST>127.0.0.1</CEDAR_REDIS_PERSISTENT_HOST>
  <CEDAR_REDIS_PERSISTENT_PORT>1</CEDAR_REDIS_PERSISTENT_PORT>
</environmentVariables>
```

Third, the last of those properties keeps the embedded stores alive between test units. The
test-support library's launcher-session listener stops the shared embedded MongoDB and MariaDB when
a launcher session closes. Surefire opens one session for a whole JVM. PIT opens one for each test
unit, so without the property the first unit's close stops the stores and every later integration
test fails. With `cedar.test.embedded.keepAcrossSessions=true`, closing a session leaves the stores
running, and a JVM shutdown hook stops them when the JVM exits. The property is off by default, and
no ordinary build sets it. It requires a `cedar-test-support-library` snapshot built on 2026-12-01
or later.

#### Orphaned Embedded Stores After a Run

PIT ends the test JVM of a mutant that hangs or exceeds its time limit, and a JVM ended that way may
not stop its children. A PIT run can therefore leave embedded mongods running after it finishes.
Every test-bearing Maven command that `cedarcli` runs refuses to start while such an orphan remains.
Stop the orphans after a run, before the next build:

```bash
cedarcli test cleanup
```

### REST Performance Testing

`ops/e2e/rest-perf` is the k6 load harness for the real REST stack. It is deliberately separate from
the REST smoke: the smoke proves the complete contract once, while this harness repeats a bounded
representative workload and records latency, error and concurrency behaviour. Install k6 once on the
development host (`brew install k6` on macOS), source the native profile, and choose a local password
that is not committed:

```bash
export CEDAR_HOME=/Users/martin/CEDAR
CEDAR_PROFILE=develop source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
export CEDAR_PERF_USER_PASSWORD='choose-a-local-password'
cd "$CEDAR_HOME/cedar-development/ops/e2e"
```

Every performance command first ensures the 50-identity pool exists. This idempotent phase creates
`restperf-001@test.com` through `restperf-050@test.com`, assigns the normal realm role, performs a real
password grant through `cedar-e2e`, and waits until CEDAR has created each user, Everybody membership
and home folder. It also repairs a fresh install or system reset and resets the pool to the supplied
password. The phase completes before fixture setup and k6 measurement. `test1@test.com` and
`test2@test.com` remain smoke identities and receive no performance-fixture grants. The generated
non-secret inventory is ignored under `reports/rest-perf/users.json`.

The provisioning command remains useful as a standalone preflight, but is not required before a load
command:

```bash
npm run perf:rest:provision -- --count=50
```

The thirteen load profiles are:

| Command | Default shape | What it exercises |
|---|---:|---|
| `npm run perf:rest:permissions` | Five identities, three complete model rounds | Exact role, ownership and capability reports for fields, folders and categories; direct, group and inherited access; category classification, record, ACL and ownership-transfer boundaries; filesystem moves; and OpenView |
| `npm run perf:rest:quick` | 10 identities, ramp 1 → 5 → 10 → 0 in 4.5 minutes | Artifact reads, folder listings, search, conditional artifact updates, conditional moves, and OpenView toggles |
| `npm run perf:rest:contention` | 20 identities, three complete matrix rounds | Twenty-way compare-and-swap races across artifact content, workspace graph state, ACLs, group records and membership, and categories; update/delete, repeated-delete and wildcard/delete cases use sacrificial fixtures |
| `npm run perf:rest:hotset` | 20 identities and 20 VUs for 10 minutes | Sustained independent GET/conditional-mutation loops over a small shared set of templates, elements, fields, instances, folders, groups and categories; both conflicts and successful forward progress are required |
| `npm run perf:rest:resilience` | 10 identities and 10 VUs for 90 seconds | Independent artifact reads and conditional updates while resource-server is stopped for five seconds and restarted; the run requires an observed outage and at least 20 successful responses after the recovery budget |
| `npm run perf:rest:churn` | 10 identities, two complete lifecycles per second for 5 minutes | Low-rate POST → GET → conditional PUT → conditional DELETE → verified `404` turnover, distributed reproducibly across templates, elements, fields and instances |
| `npm run perf:rest:burst` | 50 identities; 5/s baseline, 40/s burst, then 5/s recovery, 30 seconds each | Reproducible artifact reads and conditional updates across all four artifact kinds; requires no dropped arrivals and post-burst p95 to return near the measured pre-burst baseline; the full pool prevents a brief server stall from exhausting the load generator first |
| `npm run perf:rest:soak` | 50 identities and 50 VUs for 30 minutes | A steady, non-destructive mix across template, element, field and instance reads and conditional updates; folder listing, search, moves and OpenView; artifact and folder ACLs; group records and membership; and category records and ACLs |
| `npm run perf:rest:formats` | 10 identities and 10 VUs for 3 minutes | Every representation the server renders on request: full and compact YAML for all four artifact kinds, n-quads and JSON-LD for instances, and YAML downloads. YAML as a way in: a conditional YAML update of each kind, a YAML create, and the validation command given JSON and YAML |
| `npm run perf:rest:finding` | 20 identities and 20 VUs for 3 minutes | Read-only finding: term search at page sizes 10 and 50, sorted and type-filtered search, a modification-time window, the shared-with-me and by-template views, deep search with a continuation, sorted folder contents and the contents extract, details, report and versions, the category tree, anonymous reads of open artifacts through the resource server and the OpenView server, and the caller's group membership |
| `npm run perf:rest:lifecycle` | 10 identities, one complete lifecycle per second for 3 minutes | A template's life in one folder: created with two instances, published, drafted, edited, published and drafted again, edited, listed by version, copied, and removed with everything else by one recursive folder deletion |
| `npm run perf:rest:authoring` | 10 identities and 10 VUs for 5 minutes | Reads, conditional updates that present new terms, create/read/delete lifecycles and validation of instances whose template has a pattern, numeric bounds, and single and multiple controlled-term fields; and description edits of that template, which has instances |
| `npm run perf:rest:terminology` | 16 identities and 16 VUs for 3 minutes | The terminology server's lookups against sources the local store serves: integrated search by exact label and by prefix, scoped and corpus-wide `POST /search`, the hierarchy of a term, term and branch membership checks, class lookup and children |

`--users=N`, `--vus=N` and `--duration=10s` override those defaults. The permissions profile needs at
least five identities and accepts `--rounds=N`; each round starts from known Viewer grants and ends
with their revocation, so rounds are independent. `--seed=NAME` makes the soak's
per-user schedule reproducible; without it, the run ID is the seed. The contention profile also
accepts `--rounds=N`; its `--duration` is a maximum rather than a steady-state duration.
The resilience profile accepts `--fault-delay=N`, `--fault-downtime=N` and
`--recovery-budget=N`, all in seconds. Its duration must leave at least ten seconds of traffic after
the recovery budget. The package command deliberately supplies `--allow-service-restart=true`; a
direct resilience invocation without that explicit opt-in is refused.

The churn profile accepts `--churn-rate=N` (default 2 and capped at 20 complete artifact lifecycles
per second). Its constant-arrival-rate executor fails the run if the selected VU ceiling cannot keep
up rather than silently reducing the intended pressure. Each dynamic artifact is created inside the
participant's stamped run root and deleted immediately. Teardown recursively inventories every run
root before removing the setup manifest, deleting any dynamic artifact left by an interrupt between
creation and deletion; it never searches or deletes outside those roots.

The burst profile accepts `--baseline-rate=N`, `--burst-rate=N`, `--phase-duration=30s` and
`--recovery-p95-percent=N`. The burst rate must exceed the baseline. Three non-overlapping
constant-arrival-rate phases use the same operation mix, with a five-second graceful boundary between
them. Besides the ordinary correctness and no-drop thresholds, the controller reads the completed
summary and fails unless recovery p95 is at most the greater of the configured percentage of
baseline (150% by default) or baseline plus 100 ms. That relative check distinguishes genuine
post-load degradation from a universally slow or universally fast run.

The lifecycle profile accepts `--lifecycle-rate=N` (default 1 and capped at 10 lifecycles per
second). Like churn, it fails the run when the selected VUs cannot keep up. The authoring profile
accepts `--authoring-instances=N` (default 20), the instances each participant's template starts
with. The finding profile accepts `--finding-artifacts=N` (default 40), the fields each participant
gets so that a search page of 50 is nearly full. The terminology profile accepts `--sources=A,B,C`
(default `UO,EDAM,DOID,MONDO,NCIT,NCBITAXON`, a size ladder from hundreds of terms to millions) and
`--terms-per-source=N` (default 40).

Every profile reports server-wait and client-blocked p95/p99/max components in addition to route
latency. Requests taking at least 500 ms emit a timestamped diagnostic with the operation, status,
timing components, VU and iteration; `--slow-request-ms=N` changes that boundary and
`--slow-request-log-limit=N` caps the output per VU (three by default). These diagnostics distinguish
a backend pause from connection-pool or load-generator delay without turning an ordinary run into a
trace dump.

For a backend concurrency qualification, run contention first, then churn, resilience, burst and the
requested soak, one at a time against an otherwise idle stack. Use a named seed for each recorded run
and keep the default rates unless the purpose is explicitly capacity finding. A green run requires the
correctness and route thresholds, the profile-specific progress/recovery checks, and successful
teardown; a low aggregate p95 does not excuse a failed route or recovery gate. If total latency is
almost entirely `waiting` while `blocked`, connection and TLS time remain near zero, correlate the
timestamp with the native service and datastore before changing a threshold. In particular, Neo4j
transaction-log force latency can hold a resource-server graph update at commit even when resource
and Neo4j GC pauses are negligible. Preserve durability and treat a repeatable phase-level breach as
a storage/backend finding; an isolated maximum that leaves the p95 and recovery gates green is useful
tail evidence, not a reason to fail the run by inspection.

The 2026-08-29 qualification exercised all ETag-enabled artifact kinds and the workspace, ACL,
group, membership and category mutation routes. Churn completed 601 full create/update/delete
lifecycles without interruption; dependency resilience completed 15,927 iterations, including 442
expected outage responses and 10,447 recovered operations, with no unexpected response. The final
burst completed 1,501 iterations with no failed checks or dropped iterations; operation p95 was
170.9 ms, server-wait p99 was 285.5 ms and the recovery p95 remained below its gate. Fixture cleanup
reported no residue. Together with the completed 30-minute soak and 20-minute stress runs, this was
the first native-stack performance baseline. The burst profile's 50-user pool is identity and VU
capacity; it does not mean that fifty requests execute continuously throughout an arrival-rate run.

A run of every profile on 2026-09-25, one at a time with default rates and named seeds, gave these
figures. The app-log queue was emptied after each run, and during the soak whenever Redis
passed 1 GB:

| Profile | Seconds | Requests | Requests/s | HTTP p95 ms | p99 ms | Result |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| permissions | 14 | 284 | 21.0 | 146.6 | 179.6 | Passed |
| quick | 270 | 35,027 | 129.5 | 141.8 | 224.4 | Passed |
| contention | 54 | 1,502 | 27.7 | 1,317.6 | 1,484.6 | Passed |
| hotset | 601 | 153,462 | 255.2 | 247.9 | 1,027.1 | Thresholds passed; 118 checks failed |
| churn | 301 | 3,015 | 10.0 | 224.1 | 277.9 | Passed |
| burst | 105 | 2,122 | 20.2 | 183.8 | 260.4 | Passed; recovery p95 231.5 ms against a 288.6 ms limit |
| resilience | 90 | 14,462 | 159.9 | 206.8 | 298.0 | Passed |
| soak | 1,802 | 515,784 | 286.2 | 1,028.2 | 2,835.8 | Failed three route thresholds |

The hot-set failures were conditional PUTs answered with `500`: 47 field, 30 instance, 25 template
and 16 element writes. These exposed the restore-outbox races described in the compensation
protocol above. The 2026-09-26 requalification, run
`2026-09-26T19-38-44-176Z-a606e3`, passed all 316,024 checks and every threshold over ten minutes
at 20 VUs: 158,032 requests, HTTP p95 219 ms, no resource-server errors and no durability refusals.
The run retains `restore-log-audit.json`, console output and outbox/queue observations. Local
app-log cleanup ran once a minute; no processing or permission queue was cleared.

The 2026-09-26 permission-relay requalification, run
`2026-09-26T20-38-53-369Z-b83da6`, passed every threshold and all 911,588 checks over thirty
minutes at 50 VUs: 617,122 requests, HTTP p95 460 ms and server-wait p99 699 ms. Conditional
artifact moves, artifact ACL updates and folder ACL updates reached p95 309, 305 and 310 ms,
respectively, against their 1,500 ms limits. Five permission-convergence probes during the run
covered direct grants, revocations, inherited grants and moves removing inherited access; all twenty
transitions reached search in 0.97–4.29 seconds. Permission queues remained bounded with no dead
letters; service PIDs remained stable. The run retains the console, outbox/queue observations and
all five freshness reports. Local app-log cleanup ran once a minute. Bulk permission writes rely on
the normal one-second index refresh: forcing a refresh per bulk or per durable batch stalled the
consumer under sustained load, despite passing idle freshness checks. The final Redis-outage
smoke also passed, as did `cedarcli test e2e`: 1,063 REST checks and both browser tiers (source
digest `0d287e8dee0a397a`). The run retains `permission-outage.log` and `whole-stack-smoke.log`.

The earlier soak failed on conditional artifact moves, artifact ACL updates and folder ACL updates,
whose p95 was 3,625, 3,604 and 3,571 ms against a 1.5 s threshold, with maxima near 10 s. Every
check passed, and artifact conditional PUTs stayed near 650 ms. The resource server's access-log
durations showed the same routes at p95 2–5 s from the first minute, when Redis held 150 MB;
the app-log backlog did not cause that latency. The valid 50-VU runs from 2026-09-05 through
2026-09-25 repeated it, scaling from about 170 ms at five VUs to 640 ms at fifteen and 3.8 s at
fifty. Those builds relayed the search-permission outbox on the request thread after every move,
ACL change and group-membership change. The synchronized relay and its shared Neo4j lock
serialized the callers. The asynchronous relay described above removes that request-thread work.

At fifty VUs the soak enqueues about 215,000 app-log messages a minute, about 1 GB of Redis every
five minutes. Left alone it reached 2.44 million messages and 2.6 GB after twelve minutes, and one
Redis snapshot then took 168 seconds. Clearing this local queue before and during testing is
authorized: use `redis-cli del CEDAR-QUEUE-app-log` alone, periodically during sustained load so
retained test logs do not dominate memory. This applies to the local test stack, not production.
`CEDAR-QUEUE-app-log-processing` holds the message the worker is consuming. Deleting it
makes the worker's acknowledgement fail, logs an error and marks the worker unhealthy in
`cedarcli native status`.

A run of all thirteen profiles on 2026-11-10 gave the current figures. It was the first run since
2026-09-26, and it found the soak failing. Each profile ran alone with its default shape and a
named seed, held the local stack lock, and had the app-log queue emptied once a minute. The figures
are from the build that carries the changes described after the table.

| Profile | Seconds | Requests | Requests/s | HTTP p95 ms | p99 ms | Result |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| permissions | 15 | 284 | 19.2 | 187.1 | 223.6 | Passed |
| quick | 271 | 40,793 | 150.7 | 123.2 | 187.5 | Passed |
| contention | 31 | 1,502 | 48.2 | 1,163.0 | 1,439.7 | Passed |
| hotset | 602 | 155,168 | 257.8 | 282.9 | 1,042.5 | Passed |
| churn | 301 | 3,015 | 10.0 | 177.7 | 198.4 | Passed |
| burst | 107 | 2,116 | 19.8 | 165.8 | 205.8 | Passed; recovery p95 180.3 ms against a 267.2 ms limit |
| resilience | 91 | 16,556 | 182.8 | 206.5 | 298.9 | Passed |
| soak | 1,802 | 708,425 | 393.1 | 424.9 | 743.6 | Passed |
| formats | 181 | 36,319 | 201.1 | 214.8 | 316.2 | Passed |
| finding | 181 | 101,159 | 558.0 | 157.3 | 161.9 | Passed |
| lifecycle | 183 | 3,070 | 16.8 | 824.4 | 1,069.1 | Passed |
| authoring | 301 | 33,662 | 111.9 | 297.8 | 417.3 | Passed |
| terminology | 185 | 21,590 | 116.6 | 524.4 | 1,622.2 | Passed |

Every check passed in every profile, the upstream guard found no BioPortal request, and teardown
left no residue. The first pass that night ran the September profiles against the build as it
stood, and three findings came out of it and of the new profiles.

**Writes that project queue on the lifecycle lock.** The first pass completed 322,945 soak
requests where the 2026-09-26 soak completed 617,122. Conditional artifact updates went from a
median of 450 ms to 1,780 ms and a p95 of 850 ms to 5,200 ms, and the OpenView toggle from a p95 of
176 ms to 6,792 ms. A projection held the lifecycle lock while it wrote the index document, and
every graph mutation takes that lock first. Two changes followed, and
[After an Artifact Graph Update Commits](#after-an-artifact-graph-update-commits) describes both.
Releasing the lock during the downstream writes brought the soak to 402,295 requests with an update
median of 1,610 ms and a p95 of 3,700 ms, which still failed five write-route thresholds. A save
then took the lock three times, each turn a commit of its own, and that capped the installation
near 25 artifact writes a second. Sharing the projections' turns at the lock removed the cap. The
soak in the table has an update median of 400 ms and a p95 of 830 to 882 ms, level with
September's 816 to 857 ms, at 15% more requests.

Twenty-five of the soak's 38 timed routes have a lower p95 than in September. Folder listings fell
from 485 ms to 219 ms and moves from 309 ms to 214 ms. The group routes rose from 52–108 ms to
147–200 ms, and no route's p95 is below 147 ms at this load. The cause of that floor is not
established. It did not recur after the stack was restarted. In the next morning's soak the routes
other than conditional updates had a p95 of 44 to 262 ms, and the group routes 44 to 93 ms. The OpenView toggle stays above September's at any load, because since 2026-10-01 it
reindexes the artifact before it answers: its p95 is 837 ms in the soak against 176 ms, and 180 ms
in the quick profile against 31 ms. The burst profile's peak-phase update p95 is 193 to 229 ms,
below September's 222 to 276 ms.

**The terminology server shared one connection to its search index.** The terminology profile is
the first concurrent load that server has had. At sixteen users it answered 51 requests a second,
with a corpus-wide search at a median of 2.9 s and an exact lookup in a 574-term ontology at a p95
of 395 ms. The search index and the catalog were limited to eight reading connections each, and
most worker threads shared the first. The
[versioning runbook](TERMINOLOGY-RUNBOOK.md) describes the change and its measurements. A search
whose text holds a one-letter token and no word of eight letters, such as "Crohn's disease", took
five to seven seconds by itself. The planner now holds such a letter back, and
[When a Lookup Is Slow](TERMINOLOGY-RUNBOOK.md#when-a-lookup-is-slow) gives the rule and the
timings.

**The artifact server could not reach the terminology server.** The authoring profile's first run
found every controlled-term value reported as unavailable, in a build where every profile and
smoke had passed. [Write Authorization and Immutability](#write-authorization-and-immutability)
gives the cause and the fix.

The app-log consumer drained 186 messages a second before it was batched and about 1,460 after.
At 402,295 requests the soak enqueued about 120,000 a minute, 3.6 million over the run. The
rate was not measured again at 708,425.

<a id="opensearch-pit-statistics"></a>

**OpenSearch request statistics and deep search (2026-12-17).** The earlier soak grew the
2.19.1 log to 2.9 GB. We tested whether 2.19.9 still needs the statistics workaround. With
`search.request_stats_enabled=true`, five cycles against the same single-shard native search
index produced 20 new `SearchPhaseName.CREATE_PIT` exceptions on 2.19.1 and zero on 2.19.9.
All ten searches returned 127 hits. Count log entries separately from requests. The errors
came from the phase-start and phase-end listeners, and the search itself succeeded.
A second native host with statistics disabled logged zero on both versions. A disposable
2.19.9 Docker node with one document logged zero in five cycles per setting. This small
regression check establishes the fix on those builds, without measuring sustained load.

To repeat, record the server version, effective setting and log offset. Five times, POST
`/<index>/_search/point_in_time?keep_alive=1m`, POST `/_search` with `size: 0`,
`track_total_hits: true` and the returned ID under `pit.id`, then DELETE
`/_search/point_in_time` with that ID in the `pit_id` array. Check hits, shard failures and
closure each time. Count only new exception lines. In the installed JARs, `javap -c` on
`org.opensearch.action.search.SearchRequestStats` shows 2.19.1 calls `getSearchPhaseName`
directly. Build `6cc7c553` (2.19.9) uses `getSearchPhaseNameOptional` and `ifPresent`, so
unrecognized phases no longer break the listener. Recheck if the warnings return or the
engine changes. See the [deployment check](PROD-DEPLOY-RUNBOOK.md#opensearch-request-statistics).

**The contention profile's medians are not comparable between runs.** It stages a race for one
winner in 35 seconds and about 1,500 requests, so where a route's median falls depends on the
schedule. Across five runs that night the group-record update had a median of 140, 40, 42, 36 and
1,198 ms on builds that differ in nothing that route uses. Its thresholds are on the p95, which
held in every run.

**Neo4j replans constantly on a graph this small.** Its log held 46,743 "Discarded stale query"
lines after the night. Each names a statistic that moved past the divergence threshold, such as an
index selectivity going from 0.0020 to 0.0041. A profile creates and deletes thousands of
artifacts in a graph of 143, so every count doubles and halves within minutes. On a graph of
production size the same writes move the statistics by less than a percent.

During the soak on the first fixed build, one save waited on the lifecycle lock inside Neo4j for
24 minutes with no other transaction open, and its request never returned. Terminating the
transaction did not release it and Neo4j could not stop until its process was killed. Recovery
replayed 3,033 transactions and the graph was intact. The thread dumps are in
`$CEDAR_HOME/.cedar/audits/2026-11-10-neo4j-stuck-lock/`. Every environment has since been given a
30-second limit on a lock wait, which
[When a Graph Write Waits for a Lock](#when-a-graph-write-waits-for-a-lock) describes. Whether
Neo4j 5.26.0 has a defect that fifty writers on one node expose is not established, and neither is
whether the limit would have ended that wait. If such a wait recurs with the limit set, the lock
manager is at fault and the limit is not the remedy.

On 2026-11-22 eight 30-minute soaks ran on 5.26.32, the version staging and production run, on the
same JVM and settings. They completed 2.58 million iterations with no graph transaction open longer
than 60 seconds and no lock wait reaching the limit. The run is in
`$CEDAR_HOME/.cedar/audits/2026-11-22-neo4j-5.26.32-soak/`. This does not show that 5.26.32 fixes
the defect: if the wait struck one 5.26.0 soak in seven, eight clean runs would still occur by
chance about three times in ten. It does show that the wait is not routine on that version.

The soak ran once more that morning with the limit in force and the terminology changes deployed,
after a macOS update had restarted the machine. It completed 765,803 requests with no failed
threshold, and no lock wait reached the limit. Its timings are not comparable with the table.
Conditional updates had a median of 611 ms where the table's run had 400 ms, and reads were twice
as fast. Five three-minute soaks then alternated the limit on and off, with Neo4j restarted before
each. Their update medians were 558, 498, 697, 1,198 and 1,226 ms in the order run, which was on,
off, on, off, on. The runs slowed with time whatever the setting, while Spotlight's indexer used
one to two cores. A sixth run two hours later, with the indexer idle and the limit on, had a
median of 493 ms at 500 requests a second, level with the fastest of the five. Before reading a
write latency as a regression, measure on a machine that has finished its indexing after an
update.

A load run also writes gigabytes that Spotlight then indexes: the logs alone were 7.8 GB after
that night. The workstation has excluded the stack's data from Spotlight since, under System
Settings, Spotlight, Search Privacy: `$CEDAR_HOME/log`, `$CEDAR_HOME/neo4j`,
`$CEDAR_HOME/cedar-term`, `$CEDAR_HOME/cedar-development/ops/e2e/reports` and `/opt/homebrew/var`,
which holds the Mongo, MySQL and OpenSearch data. A workstation used for load runs wants the same
exclusions. The source repositories stay indexed.

A 30-minute soak is the routine qualification gate. Do not run an overnight soak merely to repeat
the same concurrency coverage: contention, churn, resilience and burst create useful failure modes
far more efficiently. Use a six-to-eight-hour soak when investigating a suspected slow heap,
connection, queue or fixture leak; after a material change to caches, pools, asynchronous workers,
storage or deployment topology; or when production telemetry shows latency or resource use drifting
over hours. Such a run needs an otherwise idle host and observation of heap/RSS, garbage collection,
queue and outbox depth, database/storage latency and cleanup residue at both the beginning and end.

`--pool-size=N` can raise the
ensured identity-pool floor above 50, while a larger `--users` value always expands the pool to fit.
A VU count may not exceed the selected identities: independent writers must not accidentally contend
merely because the runner reused an account. The identity ensure phase and initial authentication
happen outside the measured workload; expired tokens are refreshed during a long soak. `412` is
expected only in the contention and hot-set profiles. Category setup and administrator-only ACL mutations use
the administrator key loaded by the native profile; it is never stored in a manifest or summary.
The soak gives every VU its own artifacts, folders, group and category, and executes a 24-operation
mix that is half pure reads/list/search and half conditional mutations. Each complete cycle preserves
that exact mix but shuffles it deterministically by seed, identity and cycle, with a per-identity phase
offset. This avoids synchronized VUs while keeping failures replayable: error lines name the seed, VU
and iteration, and the JSON summary records the seed. ACL operations alternate real Viewer-role
grant and revocation transitions for a paired identity, then verify both the stored role set and
that identity's resulting access. Group membership likewise alternates join and leave against a folder
with a stable group grant, proving that the membership transition changes effective access rather than
merely accepting an unchanged roster. Category ACLs alternate a peer's Manager role and revocation.
The peer retains inherited Viewer access in both states. The check verifies that the peer can change
direct grants only while the Manager role is present. Any semantic mismatch fails the run through a
zero-tolerance invariant metric. The soak deliberately excludes
create/delete churn, update-versus-delete, repeated DELETE and wildcard deletion: those operations
belong to the bounded contention matrix, where exact winner/loser outcomes and cleanup can be asserted
without corrupting the steady-state latency and resource-leak signal.
Mutation bodies are parsed afresh from the wire representation before editing. Do not mutate the
object returned by k6's cached `Response.json()` and assume the outgoing body changed: a replacement
PUT can validly advance the ETag even when that cached object left the serialized body unchanged.

The hot-set profile is the bridge between the finite contention matrix and the long independent soak.
Its users continuously race on seven shared revision domains. Each successful write must return the
submitted state and advance exactly one revision; each loser must receive `412`. The run fails if
fewer than one percent of mutations conflict, because it did not create a hot set, or if at least 95
percent conflict, because the test has stopped demonstrating useful forward progress. It creates no
sacrificial delete fixtures and teardown removes the bounded shared set normally.

The resilience profile is local-only even when ordinary performance runs have been allowed to target
a remote host. A sidecar waits until the declared fault time, stops only resource-server through
`cedar-services.sh`, holds it down for the bounded interval, starts it through the same controller and
waits for the admin health check. k6 accepts gateway failures only from one second before the fault
until the recovery deadline. It requires at least one such response, rejects any that escape that
window, and requires more than 20 successful responses after it. An interrupted sidecar restores
resource-server before exiting; the wrapper waits for that restoration before fixture cleanup.
Gateway failures impose 200–299 ms of deterministic per-VU backoff. Without it, a fast `502` path
turns a small constant-VU test into an accidental retry storm precisely while the service is down.
The aggregate latency guard remains broad (`p95 < 3 s`), but a fast route is not allowed to hide a
slow one. Every route exercised by the selected profile has a p95 threshold: ordinary reads,
preflights and verification requests are capped at 750 ms (2.5 s in the deliberately saturated
contention matrix); mutations are capped at 1.5 s, with 2 s for the quick mix, 2.5 s for shared
hot-set mutations and 5 s for the finite contention races. These are regression guardrails rather
than capacity claims: they sit comfortably above repeated quiet-host measurements while still
failing a several-fold route-specific slowdown.

Every participant gets one stamped root holding source and destination folders plus four templates:
read, mutable, movable and OpenView. Burst and soak runs add independently writable element, field
and instance fixtures. A soak also adds a group and category for each participant; the mutable
template and stamped root serve as that participant's ACL fixtures. A contention run instead creates a separate shared fixture for
each revision domain: all four artifact-content routes, artifact and folder graph records, artifact
and folder ACLs, a group record and membership roster, and a category record and ACL. Three bounded
sacrificial pools cover update-versus-delete, repeated delete and wildcard deletion for templates,
elements, fields, instances, folders, groups and categories. Setup writes every returned ID to
`reports/rest-perf/runs/<run-id>/run.json` immediately, before creating the next resource. k6 writes
its complete summary beside that manifest. In addition to the aggregate trend, each measured route
has its own `cedar_route_*_duration` trend so a fast read cannot hide a slow mutation.

The permissions profile adds fields and folders with direct Viewer, Editor and Manager roles, an
inherited role that is stronger than a direct role, a Viewer role obtained through group membership,
and independent source and destination fixtures for move authorization. It also adds categories with
direct Viewer, Classifier, Editor and Manager roles, an inherited role that is stronger than a direct
role, and a Classifier role obtained through group membership. Category role transitions verify
classification, category-record and ACL boundaries. A separate fixture verifies transfer to a new
owner and transfer back to the original owner. All ACL fixtures use the `role` property.

The formats and finding profiles give each participant an element, a field and an instance beside
the four templates. Finding adds a folder of fields, an artifact shared by the neighbouring
participant, an open template, an open folder holding a template, and a group. The lifecycle profile
creates nothing in setup: each iteration works in a folder of its own under the participant's root
and deletes it, so teardown finds whatever an interrupted iteration left.

The authoring template has one field of each kind the minimal fixtures lack: a text field with a
regular expression, an integer field with bounds, and two fields constrained to DOID, one of them
multiple. `authoring-model.js` builds it, and the same builder serves setup, the load script and the
REST smoke. A write of the minimal fixtures reaches none of the checks a real template pays for,
which is how semantic verification stayed unreachable for three weeks while every profile passed.

**The terminology and authoring profiles never load BioPortal.** The terminology server falls back to
BioPortal, silently, for whatever its local store does not implement, and a source being on the
local allowlist does not settle which lookups stay local. Setup therefore draws its query text from
the served index, tries every kind of lookup once for each source, and reads the terminology
server's own log for the BioPortal addresses it requested. A source that caused one is left out
before k6 starts, and setup prints which and why. After the load, the runner reads the same log
again and fails the run if the server asked BioPortal for anything. Both steps need
`$CEDAR_HOME/log/cedar-terminology-server.log`, or the file `--terminology-log` names. A log that
cannot be read fails the run, because "nothing was requested" would then be unproven. The class
tree is not in the mix for this reason: the local store does not serve it, for any source.

The wrapper checks that k6 exists before setup, then always performs teardown after the load process,
including a failed threshold or first `SIGINT`/`SIGTERM`. Teardown reads the current ETag, deletes in
reverse dependency order, requires the verification GET to return 404, and lists every participating
home folder to ensure the run stamp is absent. A second signal is the explicit emergency exit that
forgoes remaining cleanup.

A machine crash and `kill -9` cannot run `finally`, so the independent janitor searches all 50 home
folders for the exact `CEDAR REST PERF User <n> <timestamp>-<nonce>` convention. It reports only by
default, ignores runs younger than 24 hours, refuses unexpected resource kinds, and deletes only with
`--apply`:

```bash
npm run perf:rest:cleanup
npm run perf:rest:cleanup -- --apply
# A known failed run can be included immediately:
npm run perf:rest:cleanup -- --min-age-hours=0 --apply
```

The Node-side naming, token-subject and concurrency helpers have a fast local gate:

```bash
npm run test:rest-perf
```

Unless `CEDAR_PERF_ALLOW_REMOTE=1` is explicit, both the Node setup and k6 refuse targets outside
localhost and the `.metadatacenter.orgx` development names. Do not use that override casually: the
harness is write-heavy by design.

**The artifact server is addressed on its port, not through a vhost.** Several checks read it directly
to confirm a write reached the datastore, and `artifact.${CEDAR_HOST}` answers 404: the artifact server
authorizes on global roles alone and holds no resource-level ACL, so anything that reaches it can read
or change any artifact in the installation, and both production and this host close that door. The
suites therefore default to `http://localhost:9001`, which is also why they must run beside the stack
rather than against a remote one. `CEDAR_ARTIFACT_BASE` overrides it — needed for the containerized
stack, where that service publishes no port at all and the checks cannot reach it from the host.

Four of them are where the running stack earns its keep, because each pins a defect an embedded suite
could not see:

- **`group-sharing` and `openness`** hold apart the two things "public" can mean. Sharing with
  *everybody* widens a grant to every account and still demands a login; making something *open* lets
  an anonymous caller read it through the OpenView server, no login at all. The suites assert both, and
  assert that neither leaks into the other.
- **`finding`** is the search story, and it is careful because indexing is asynchronous: every negative
  is asserted only after the matching positive has been observed. It is where the graph-versus-index
  split shows — a grant reaches every graph-backed view at once but never reaches term search.
- **`authentication`** is an audit of how credentials are treated, and it is the regression guard for
  the token-signature fix: it forges tokens (from nothing but a public user id, and by altering one
  character of a real token's signature) and asserts every one is refused while a genuine token still
  works. It writes only to throwaway folders on purpose — that discipline dates from when forged writes
  actually succeeded, and an earlier version aimed a permission change at a home folder and reassigned
  it for real.

Several suites carry `KNOWN DEFECT pinned:` assertions — they assert the *current, wrong* behaviour, so
the suite stays green while the defect stands and turns red the day it is fixed, which is the signal to
delete the pin and assert the right behaviour. Each corresponds to a roadmap item.

`npm run smoke` drives the same stack through a browser and is the only thing that covers the editor —
but it is bound to AngularJS markup, so it is the more brittle of the two and the one that will not
survive a frontend replacement. Prefer adding to the REST smoke.

Two smaller browser smokes cover the frontends that one does not reach. `npm run smoke:frontend-cache`
holds all seven origins to their cache policy. A local stack must answer everything `no-store`. A
deployment must answer its entry pages, deep links and `/config/` `no-store`, its hashed bundles
`immutable`, and its other files with `no-cache`, and must refuse a request for a removed bundle
rather than answer it with the entry page. The smoke compares every build identity an origin serves
with the accepted commit, which a deployment names in `CEDAR_ACCEPTED_COMMITS`, and then signs in to
Workspace and saves a reloaded instance twice, each save carrying the ETag the editor last read. Run
from the same `CEDAR_CACHE_SMOKE_PROFILE` before and after a deployment, it shows that a browser
which held the earlier payload now runs the accepted one. `npm run smoke:frontend-app` signs in through Keycloak and
waits for Monitoring and Bridging to render content only their own components produce, failing on the
console errors an application cannot run through. That distinction is the point: the Angular 22 upgrade
left OpenView building clean and dying at bootstrap with an injector error, which every gate then in
place reported as green. Monitoring's dashboard needs `MONITOR_READ`, which the ordinary test users
lack, so the smoke opens it as the local Monitor test account that the frontend runbook's paired
performance checks describe. It reads that account from `CEDAR_PERF_MONITOR_LOGIN` and
`CEDAR_PERF_MONITOR_PASSWORD`, or from `$CEDAR_HOME/.cedar/secrets/frontend-perf-monitor.json`, and
fails when neither holds one. The ordinary test user must then reach Monitoring's no-access page.

Two reusable helpers live in `cedar-test-support-library` and are the right starting point for new
work. `RouteSurface` reflects over a server's JAX-RS classes and asserts every route answers a given
status, honouring `@Consumes` so a probe reaches the auth check instead of being rejected during
content negotiation; it refuses to pass vacuously on an empty route list. `PermissionMatrix` states,
as a table, the status each actor must receive for each operation, collects every failing cell rather
than stopping at the first, and fails on an empty table.

Where the coverage is thin, stated plainly so nobody reads the class count as reassurance:

- **Terminology's BioPortal routes are tested against a fake, not BioPortal.**
  `TerminologyServerApplicationSmokeTest` discovers resources from Jersey's runtime registration
  and probes protected routes for 401, with an explicit public-route exclusion list and a separate
  valid-query probe for property search. `LocalStoreResourceTest` serves synthetic SQLite snapshots
  through the real HTTP application without BioPortal. The BioPortal resource tests and
  `BioPortalSuccessPathsTest` run every BioPortal-backed route against `FakeBioPortal`, a small
  world answering as BioPortal does. No suite asks the real BioPortal.
- **The thin servers have three classes each** — config, boot, routes. That is a real net, and it is
  what caught the media-type 505, but it means "starts and refuses strangers", not "is correct".
- **Dependency coverage is partial but deliberate.**
  The shared proxy, exception mapper, worker queues and health checks are covered, with real HTTP
  dead-port tests for artifact/MongoDB, resource-to-artifact, monitor-to-artifact, user and group
  Neo4j reads, resource OpenSearch reads, the messaging SQL store and the
  Keycloak admin lookup, monitor Redis reads, bridge external-authority HTTP, the resource graph and
  OpenView's resource HTTP boundary. There is no HTTP application-log read: log persistence is an app-log
  worker concern and its retry/dead-letter path is covered. Resource index rebuilds are accepted
  asynchronous jobs whose failed status is covered rather than synchronous requests that can answer
  503.

  The remaining direct clients deliberately do something else. Publishing asks terminology to pin
  controlled-term versions, but the resolver is fail-safe: it leaves that pin absent and increments
  `skippedResolutionCount` when terminology is unavailable. Monitor's Keycloak user detail is a
  diagnostic assembled from several stores, so it logs the Keycloak failure and returns that section
  as unavailable without discarding the other sections. DataCite is covered by the bridge's recovery
  suite rather than a dead-port test. A registration DataCite does not answer is a 502, and the suite
  repeats each interrupted registration against a DataCite fake that keeps what it registers.

  Concurrent edits are covered both over HTTP and directly at the Mongo compare-and-swap boundary.
  Pagination is covered on a folder's contents and search (`pagination` suite); the other paged
  listings are not.

Repeated application boots reuse or replace the shared Neo4j services through
`CedarDataServices.initializeNeo4jServices`. The same configuration reuses the existing proxy set;
a different configuration closes the previous set before replacing it. `Neo4JProxies` owns one
shared driver and closes its connection pool and Netty event-loop threads. The former eight-class
ceiling caused by abandoned drivers is no longer a constraint on adding resource-server tests.
Keep test-owned clients and executors scoped to their fixtures; a resource-exhaustion failure in a
later class still warrants checking what earlier classes left running.

The verification discipline that matters: **the suites verify logic; a redeploy plus the `ops/e2e`
smoke test verifies reality.** Backend-free suites exercise real HTTP against downstream stubs:
`CommandFileSystemResourceTest` checks forwarding of the caller's `If-Match`,
`TemplatesResourceWriteSuccessTest` checks returned ETags, and `ArtifactCountsResourceTest` checks
caller identity and the configured internal service key. These tests verify the caller against a
stub's contract; they do not prove that independently built services agree on that contract, or
exercise the complete deployed authentication and validation path. Whole-stack smoke does not run
in per-repository PR CI. Two dependency migrations (Apache HttpClient 4 to 5 and the JSON Schema
validator swap) passed every suite yet had runtime defects caught by a development-stack redeploy
and smoke run. After any change touching inter-service HTTP, validation, or startup wiring: rebuild,
redeploy, and run `cedarcli test e2e` before trusting green suites.

The full gate, in order:

```bash
cedarcli build java              # authoritative full build
cedarcli native restart all      # all managed applications; infrastructure stays running
cedarcli native health           # exit 0 only if all healthy
cedarcli native status           # every BINARY entry must read current
cedarcli test e2e                # complete smoke gate and recorded evidence
```

Use `restart all` for this local full-stack gate: it restarts the frontend processes as well as
the Dropwizard services. Restarting Java services alone leaves the frontend processes unchanged.
A restart does not rebuild frontend sources; if they changed, complete
`cedarcli build frontends` before accepting smoke. Gate on `health` rather than reading the status
table. A CompTox registry that has not loaded leaves the bridge healthy and reports that condition
in its health message, so an EPA outage does not block the gate (see the PFAS `503` entry above).

A full `restart` can be cut short — a shell timeout,
an interrupt — partway through, leaving some services on the previous build. So after it, run
`status` and confirm the **BINARY** column reads `current` for every service (see the BINARY/`~pid`
explanation above); a `STALE` warning means that service kept its old jar. Restart just the
stragglers with `cedarcli native restart microservice <name>` or
`cedarcli native restart frontend <name>`, then re-check. A `health` gate alone
will not catch this: a stale service is still healthy. This bit more than once during a fix-and-
redeploy pass, where a truncated `restart` left the group and messaging servers a build behind.

### The Large Store

The workstation's own store holds a few hundred artifacts, so every profile above measures an almost
empty graph and index. A cost that grows with the data does not show there: a label scan, a
version-series traversal, a folder with tens of thousands of children, a search page drawn from
300,000 documents. The large store holds a production snapshot instead, so the same profiles can
measure those costs. Run them against it before a release that changes graph queries, search,
lifecycle commands or permissions, when proving a performance fix before and after, and after taking
a new snapshot.

The store lives in three containers, Mongo 5.0.31, Neo4j 5.26.0 and OpenSearch 2.19.9, with the
versions and settings the native stores had when it was built. The native stack has since moved to
MongoDB 8.0.38 and Neo4j 5.26.32. The large store keeps the older engines because its volumes hold
data they wrote. A 5.0 data directory does not open under 8.0, so moving it means loading it
again. For the same reason its Neo4j installs the APOC release built for its own engine rather
than the native one's. Their volumes, `cedar_large_store_mongo`, `cedar_large_store_neo4j` and
`cedar_large_store_opensearch`, belong to the large store alone, so the native data is never
written. The native microservices, Keycloak, MySQL and Redis stay as they are
and serve whichever store is switched in. Production data stays on the workstation: the snapshot
holds private artifacts, so the store is never built in CI or on a shared host.
`ops/e2e/rest-perf/large-store/large_store.py` builds, loads and switches it:

```bash
python3 ops/e2e/rest-perf/large-store/large_store.py build     # snapshot to import tree
python3 ops/e2e/rest-perf/large-store/large_store.py load      # import tree to containers
python3 ops/e2e/rest-perf/large-store/large_store.py serve     # native stack onto the large store
python3 ops/e2e/rest-perf/large-store/large_store.py release   # native stack back onto its own
python3 ops/e2e/rest-perf/large-store/large_store.py status
```

`build` reads the newest snapshot under `$CEDAR_HOME/.cedar/snapshots/production/`, or the archive
`--snapshot` names. It exports the native graph's users, groups and folders through the admin tool's
`impex-exportAll`, which only reads, and writes them with every artifact the snapshot served as an
import tree in the admin tool's format. Production identifiers are rewritten onto the local
repository base. Each version series, and the instances of each template, get one of the fifty perf
identities as owner, chosen from a hash of the identifier, so a rebuild from the same snapshot gives
the same store. Artifacts sit in a `Large store` folder in their owner's home: schema artifacts in
folders of 1,000, and instances in one folder per template of up to 20,000. A body the importer would
refuse, such as one with a duplicated key, is left out and listed in `excluded.json`. The snapshot of
2026-11-16 loads all 302,441 artifacts it served, with none left out, into 1,841 folders.

`load` starts the containers on side ports (Mongo 27018, Neo4j 7475 and 7688, OpenSearch 9201), so
the native stack keeps serving, and imports the tree with `impex-importAll`. The import writes
documents and graph nodes directly, as an export restore does. Nothing is validated or changed on
the way in, so the store holds what production holds, invalid artifacts included. The load of
2026-11-23 took about 95 minutes: 63 for Neo4j to create the 305,087 nodes and 31 for their arcs,
each in a transaction of its own.

Copied documents carry no indexes, and the export carries no categories, so `load` provisions what
an installation normally has. `artifactServer-initDB` builds the unique `@id` index on each artifact
collection. Without it, every lookup by identifier scans its collection, and the first search
rebuild ran at 17 resources a second. `graphDb-createGlobalObjects` creates the root category after
the import, which empties the graph first. Without it, every artifact report answers 500 and the
category tree 404. The importer's last step records each folder's parent, and the graph refuses two
sibling folders whose names differ only in case. Two templates can share a name, so `build` gives
the second instance folder of such a pair a suffix, `[2]`.

`serve` stops the native microservices and the native Mongo, Neo4j and OpenSearch, publishes the
containers on the native ports and starts the microservices against them. The first `serve` after a
load also rebuilds the search index and records the time in `state.json`. `release` reverses the switch and
leaves the large store's volumes as they are, so the next `serve` takes minutes. Both commands stop
and start the microservices, which interrupts anyone else using the stack, so check that no other
session needs it first.

A profile run says which store it measured. `run-rest.mjs` reads `.cedar/large-store/state.json`,
writes the store and its snapshot to the run's `store.json`, and refuses a run whose `--store` does
not match the store being served. `--store=native`, the default, therefore cannot measure the large
store by accident:

```bash
cd ops/e2e && npm run perf:rest:finding -- --store=large
```

The containers have no restart policy, so a Docker Desktop restart stops them and they stay down.
Start them again with `docker compose up -d` from the large-store directory, with the port variables
of whichever side they were on.

The first runs, on 2026-11-23 against the snapshot of 2026-11-16, show where the size of the store
costs. Search costs most. A search for 50 results took 1,259 ms at the 95th percentile against 16 ms
on the native store, and a sorted search 1,242 ms against 15 ms. Searches of 10 results, deep
searches, the shared-with-me search and folder listings took 3 to 23 times as long. The first
finding run after the rebuild, against cold caches, took ten times as long again. Under the 50-user
soak, search, move and OpenView preflights and folder contents took about 3.5 times as long, and
conditional saves about 2.9 times as long, around 3 seconds. Writes whose cost does not depend on
the data hardly moved. Creating templates, instances and folders, copying and publishing all stayed
within about 1.5 times the native figure. So did reading a single artifact. Recursive deletion took
twice as long, and its inventory 3.4 times as long, because both walk the tree.

| Route | Native p95 | Large p95 |
|---|---|---|
| Search of 50 | 16 ms | 1,259 ms |
| Sorted search | 15 ms | 1,242 ms |
| Search in a time window | 16 ms | 598 ms |
| Sorted folder contents | 164 ms | 538 ms |
| Deep search | 22 ms | 328 ms |
| Soak search | 400 ms | 1,490 ms |
| Soak conditional template save | 1,058 ms | 3,121 ms |
| Deletion inventory | 196 ms | 664 ms |
| Recursive deletion | 1,161 ms | 2,211 ms |
| First publish | 201 ms | 263 ms |

The native finding and lifecycle figures come from 2026-11-10 and the native soak from 2026-11-23,
all on the engine versions the large store runs. Every request to the large store also crosses
Docker's port forwarding, which adds a little to each store round trip. Routes that read little,
such as group membership, ran no slower there, so that overhead is not what separates the two
columns. No graph transaction stayed open longer than 5 seconds at any of the samples taken every
20 seconds through the rebuild and all three profiles.

The search comparison of 2026-11-29 used the same large store, twenty concurrent users and the
three-minute finding profile. A complete finding warm-up preceded the final measurement, and its
application-log queue was empty when the run started. All seven search routes passed their 750 ms
p95 threshold; all 44,756 response checks passed and none of the 26,221 requests failed. This is a
closed-loop workload: faster responses let it issue about 144 requests a second, against 76 in the
baseline, rather than holding the arrival rate constant.

| Search route | Before p95 | After p95 |
|---|---|---|
| 10 results | 868 ms | 177 ms |
| 50 results | 3,141 ms | 210 ms |
| Sorted | 3,007 ms | 195 ms |
| Time window | 1,508 ms | 195 ms |
| Deep | 796 ms | 198 ms |
| Shared with me | 353 ms | 225 ms |
| By template | 135 ms | 188 ms |

The whole finding profile still failed three non-search thresholds: sorted folder contents at
1,731 ms, reports at 1,055 ms and details at 802 ms. Its logging also outpaced the consumer: more
than 330,000 application-log events remained during cleanup. Leave the logger enabled when
measuring, and let it drain before the next run. The baseline slowed markedly in its last minute,
so its end-to-end improvement includes changing background pressure; the phase recording separately
identifies the per-hit permission reads as the dominant search cost.

For pages of fifty, the flight recordings put authorization at 680 ms median and 2,975 ms p95
before batching, against 5.4 ms median and 31.3 ms p95 afterwards. OpenSearch itself stayed near
16–17 ms median and 50–56 ms p95. Response assembly stayed near 8 ms median. Those timings separate
the permission-query change from the background pressure in the end-to-end figures.

A separate sixty-second run used twenty concurrent readers and queries that each returned fifty
hits from the copied production artifacts, rather than just the profile's fixtures. Unfiltered
`q=a`, instance-only `q=a`, field-only `q=cell` and sorted `q=a` searches had p95s of 323, 342, 303
and 323 ms respectively. All 10,179 requests succeeded with fifty hits. The earlier baseline was
about 6–6.5 seconds p95; the final run began with the log queue empty and did not leave a backlog.
The exact queries and results are in `broad-final.json` beside the phase recordings.

Cursor enumeration read all 305,087 graph resources in 4.1 seconds, retaining 305,028 indexable
resources; the earlier offset enumeration took fifteen minutes. Its 612 page reads had a 6.2 ms
median and 9.8 ms p95. Median page time across successive quarters was 7.0, 6.9, 5.3 and 5.9 ms.
`PROFILE` at positions 0, 50,000, 150,000 and 300,000 showed 501 index reads for each 500-row page,
with no sort or offset scan. The identifier index already exists, so this requires no migration.

The complete rebuild finished in 47 minutes 36 seconds and promoted a new index containing all
305,028 resources, matching the previous index count. Document construction accounted for almost all
of that time. The historical 52-minute run used the earlier backend, so it is not a controlled
comparison of document-building throughput; the cursor page timings and query plans isolate the
enumeration improvement.

The runs are `2026-11-29-search-baseline` and `2026-11-29-search-final` under
`ops/e2e/reports/rest-perf/runs/`. Source patches, the served jar checksum, phase recordings and
query plans are retained under `$CEDAR_HOME/.cedar/reports/search-performance-20261129/`.

The subsequent graph-read comparison on the same day batches folder-page and breadcrumb access,
reuses the versioned artifact read in details, and shares the path and access facts within each
details/report response. Actions still use the existing capability rules and versioning successor
check; the listing's `isLatestVersion` flag cannot replace that check. No permission cache is added.
All seventeen finding routes then passed their 750 ms p95 budget with twenty concurrent users over
three minutes. All 121,259 response checks passed and none of the 71,003 requests failed.

| Finding route | Before p95 | After p95 |
|---|---|---|
| Sorted folder contents | 1,731 ms | 83 ms |
| Contents extract | 722 ms | 79 ms |
| Details | 802 ms | 72 ms |
| Report | 1,055 ms | 174 ms |

These are closed-loop runs, so throughput rose from about 144 to 392 requests a second. They do
not hold arrival rate constant, and background logging pressure differs. A complete finding
warm-up preceded the measured run. The application-log consumer stayed enabled; at the user's
request its remaining 230,203 warm-up log records were discarded before the final run rather than
waiting for them to drain. No queue was cleared during measured traffic. Queue counts, the
truncation record, flight recordings, source hashes and patches are retained under
`$CEDAR_HOME/.cedar/reports/graph-read-performance-20261129/`. The runs are
`2026-11-29-graph-warmup` and `2026-11-29-graph-final` under
`ops/e2e/reports/rest-perf/runs/`.

The recording separates folder list, count and access decoration: their p95s are 14.7, 13.3 and
13.5 ms. Report access and action projection are 11.6 and 14.0 ms; version history, instance counts
and categories are 25.5, 68.2 and 33.7 ms. These phase samples span fixture setup, measured reads and
cleanup. The final run's application-log backlog peaked at 474,958 records. After cleanup, another
357,936 pending records were discarded under the same request. The consumer remains enabled;
improving read latency has not bounded the log queue or made its consumer keep up.

The three rebuild graph queries were profiled with 1,000 identifiers at four positions in the
large store. Every plan uses an identifier index seek, with 2,000 index hits per thousand inputs;
none scans the resource population. The reported query-memory high-water marks are 6.3 KB for
permissions, 635 KB for categories and 528 bytes for parents. Excluding the first cold compilation,
permission batches took 74–96 ms, category batches 16–20 ms and parent batches 25–33 ms in the
HTTP profiling probe. These are transaction measurements, not estimates of total rebuild speed.

The complete batched rebuild took 627.5 seconds (10 minutes 28 seconds), against the earlier
2,856.2 seconds (47 minutes 36 seconds), with the same eight workers and thousand-document bulk.
It promoted all 305,028 documents. A complete before/after comparison found identical identifiers
and content: 13,297 fields serialize their `PossibleValues` sets in a different order, but every
member and multiplicity matches; every other document field matches exactly. Both compressed
document streams and the strict and set-aware comparisons are retained with the evidence.

Enumeration took 4.1 seconds. Across 306 batches, permissions took 10.7 seconds in total, categories
2.6 seconds and parents 3.8 seconds. Their median batch times were 34.7, 8.2 and 12.2 ms. The 305,028
document-build events had a 1.27 ms median and 3.55 ms p95; these overlap on eight workers, so their
491 seconds of summed duration is not wall time. The 306 serial bulk writes instead took 537.3
seconds, about 86% of the complete rebuild, with a 411 ms median and 3,637 ms p95.

| Resource type | Documents | Span between first and last document event | Documents/second |
|---|---:|---:|---:|
| Folder | 2,126 | 0.44 s | 4,860 |
| Element | 5,366 | 4.58 s | 1,172 |
| Field | 141,753 | 523.74 s | 271 |
| Instance | 150,666 | 81.94 s | 1,839 |
| Template | 5,117 | 5.87 s | 871 |

Each type occupies a contiguous identifier range. These spans include intervening batches but
exclude any final bulk after that type's last document event; use the complete job duration for
overall throughput. The logging backlog peaked at 385,445 records during the fast instance range.
Compact JSON source bodies total 356.3 MB for fields and 539.1 MB for instances, excluding bulk
action metadata; field possible values occupy 22.6 MB, so the bytes written do not account for the
field-heavy cost. `indexed-payload-by-type.json` retains these offline counts.
Graph-backed tests compare batched ACLs, categories and parents with the scalar readers, including
moves, membership changes, revocation and deletion. The rebuild suite also verifies that a move
and revocation after a batch reads its graph facts survive that batch's create-only bulk, alongside
its existing create/save/delete races. The full Java build passed with those tests.

The field cost came from analysis rather than from the documents. `summaryText` was analyzed with an
ngram tokenizer of 2 to 20 characters, and without `token_chars` it cut every substring of the whole
text, spaces included, at about 19 terms a character. A field's summary includes its description, so
a field produced about 4,700 terms against about 690 for an instance, and every field bulk of 1,000
documents took about 3.5 seconds from the first batch to the last. No query read those terms. Search
reads the summary only through `summaryText.raw`, which the standard analyzer indexes. The mapping in
`cedar-config-library` therefore keeps `summaryText` in the source and leaves it out of the index, and
the ngram tokenizer and its analyzers are gone with it. `CedarConfigTest` holds that shape.

A rebuild of the same large store on 2026-12-07, with the same eight workers and thousand-document
bulk, took 135 seconds against 628. The 306 bulk writes took 39.1 seconds in total, against 537.3,
with a 133 ms median and 167 ms p95. The 142 field bulks took 14.1 seconds, a 0.10 s median, against
487 seconds before. The promoted index occupies 405 MB, against 4 GB. Its 305,028 documents match the
index it replaced: 288,098 are byte-identical, and the other 16,930 differ only in the order in which
their `PossibleValues` sets serialize. All 84 searches of a fixed set, by text, phrase, wildcard and
hyphenated code, for fields alone and for all four schema and instance types, returned the same total
and the same first 100 identifiers before and after. The live search smoke passed on the native store.
The document streams, both search records, the flight recording, the phase attribution and the scripts
that produced them are under `$CEDAR_HOME/.cedar/reports/summary-text-mapping-20261207/`.

The finding profile also found a defect that only size exposes. A deep-search walk keeps its
OpenSearch point in time open between requests and releases it on its last page. On the native
store most walks end on their first page. On the large store the profile's walks stop after three
pages of a longer result set, so their contexts stayed open until their keep alive ran out. Within
a minute they reached OpenSearch's limit of 300, and from then on every deep search failed with a
500. The resource server now holds at most 200 walks open. It closes the walk that has gone longest
without a page to make room, and closes expired contexts at once rather than waiting for
OpenSearch's reaper. A closed walk's next page asks the client to start again. Under the same
profile, open contexts peaked at 200 and no deep search failed.

The state, the import tree and the logs of each step are under `$CEDAR_HOME/.cedar/large-store/`.
`discard` removes the containers and their volumes once the store is released. The import tree
stays, so `load` can rebuild the store without another `build`.

### Integration Coverage Matrix

Which integration baseline each CEDAR microservice meets. The baseline is one suite per application
module that boots the real service wiring, exercises a request over HTTP, and pins both a success and
a meaningful failure path, without any external service.

All eleven microservices meet this baseline. Add a row when adding a service.

A suite must run without shared developer infrastructure or a live external API. Use
`cedar-test-support-library` for in-process stores and authentication, bind application and stub
listeners to port `0`, and tag the few tests that genuinely need an external sandbox. Any downstream
service a test can contact must be an allocated in-process stub or the deliberately unavailable port
`1`, never the `9001`–`9015` native service range. Suites must be runnable per repository and together
through `cedarcli build`, with failures attributed to the responsible service rather than disappearing
inside the aggregate reactor output.

### The Matrix

Every service boots its real application through `DropwizardTestSupport` or `DropwizardAppExtension`,
so the "boots" column is uniformly yes and is left out. What varies is how each pins its failure path
and what it needs to run.

| Service | Failure path pinned by | Mechanism | Backend |
|---|---|---|---|
| artifact | `ArtifactRoutesAuthenticationTest`, CRUD suites | runtime-derived route inventory; independent service-key and user-credential 401 probes | embedded Mongo |
| bridge | `BridgeRoutesRespondTest` | `RouteSurface` 401 | none |
| group | `GroupsAuthorizationMatrixTest`, `GroupMembershipAuthorizationMatrixTest` | `PermissionMatrix` | embedded Neo4j |
| messaging | `MessagingRoutesRespondTest` | `RouteSurface` 401 | embedded MariaDB |
| monitor | `MonitorRoutesAndPermissionsTest` | `RouteSurface` 401 + 403, count-hop outage 503 | none |
| openview | `OpenViewProxyTest`, `OpenViewResourceOutageTest` | anonymous JSON/status parity, credential stripping, no fallback | resource HTTP stub + embedded Neo4j for bootstrap |
| repo | `RepoRoutesRespondTest` | `RouteSurface` 401 | none |
| resource | `FoldersAuthorizationMatrixTest` and four peers | `PermissionMatrix` | embedded Neo4j |
| terminology | `TerminologyServerApplicationSmokeTest`, `AnonymousBioPortalRoutesTest` | runtime-derived `RouteSurface` 401 with public-route exceptions, which the spec must mark as taking an optional credential, a separate property-search probe, and the four anonymous BioPortal routes answered without a credential | none; a BioPortal HTTP stub for the anonymous routes |
| user | `UsersResourceTest`, `UsersResourceNeo4jTest` | runtime-derived route inventory with missing/invalid user 401 probes; profile and key-management behaviour | in-memory users / embedded Neo4j |
| worker | `WorkerRoutesRespondTest`, `AdminCommandAuthorizationMatrixTest` | `RouteSurface` 401 + `PermissionMatrix` | embedded Neo4j, MariaDB |

Artifact's count test inserts graphless documents in embedded Mongo and verifies each total rises;
resource's HTTP stub checks caller identity, the configured service key, redirects and failed or
malformed responses. Monitor's bootstrap test asserts it registers no artifact Mongo health probe.
The live REST smoke compares all four document counts across artifact, resource and monitor, and
checks the monitor permission gates while preserving the existing report shape.

Every backend listed is in-process, from `cedar-test-support-library`. No row needs a running CEDAR
stack or a live external API.

### Reading the Mechanism Column

`RouteSurface` enumerates the supplied resource classes' endpoints by reflection and requires each
to answer an expected status. Adding an endpoint to a covered resource extends the assertion
automatically, and an empty surface is an explicit error. A nonempty but incomplete class list can
still omit routes: worker, for example, supplies a manual list. Terminology discovers its classes
from Jersey's runtime registration, so newly registered resources join the probe automatically.
Runtime discovery alone cannot establish that every intended resource was registered; that needs
an independent expected inventory. A 401 probe establishes rejection of an anonymous request, not
successful authenticated behaviour or correct permissions for each role.

`PermissionMatrix` is the heavier form, used where authorization is a grid rather than a gate: it
asserts what each role may do to each artifact at each permission level.

Artifact and user discover business resources from Jersey registration under their respective
`org.metadatacenter.cedar.artifact.resources` and `org.metadatacenter.cedar.user.resources` packages.
Before probing, `ResourceRegistration.assertComplete` independently scans compiled classes in the
same production directory or jar as the application class. Every concrete `@Path` class in the
business package, including subpackages and nested classes, must match Jersey's registrations
exactly. A new resource omitted from application wiring fails with its class name in the missing
list; no manually maintained expected-class list needs updating. Abstract bases, interfaces,
unannotated helpers and classes from test or dependency outputs do not enter the intended inventory.
Inspection does not initialize classes or construct resource instances.

New registered classes and endpoint methods then join the authentication probes automatically.
The inventories reject empty surfaces and duplicate method/path identities, and have no public
business-route exceptions. Shared index, health and diagnostic resources live outside those
packages and retain their separate contracts and tests. A conditional business resource needs an
explicit inventory/configuration decision; it must not be silently omitted to make a test pass.

Artifact's `ArtifactServiceAuthenticationFilter` runs before endpoint user checks. Its route suite
therefore sends four requests per endpoint: missing and invalid service keys with a valid user,
then missing and invalid user credentials with a valid service key. Raw HTTP requests bypass the
base fixture's client filter, which otherwise silently supplies a service key. An authenticated
normal user's count request must reach the permission check and answer 403, while an administrator's
answers 200. User's inventory sends missing and invalid credentials to every business endpoint;
its existing profile and API-key tests cover authenticated success and ownership refusals. These
inventories supplement the per-operation behavioural suites rather than asserting that 401 alone
proves an endpoint correct.

<a id="two-services-have-no-401-to-assert"></a>

### Anonymous Service Contracts

`openview` accepts anonymous requests, so a blanket missing-credential 401 is not its contract.
OpenView strips caller credentials and proxies resource's anonymous artifact responses.
`OpenViewProxyTest` covers success, 401, 404 and upstream failures without fallback;
`OpenViewResourceOutageTest` covers unavailable resource service. `OpenViewFolderProxyTest` covers
the folder relay: only declared parameters travel, paging links point back at OpenView, refusals pass
through unchanged, and page numbers are refused before anything is relayed.

`terminology` answers fifteen routes without a credential, and each handler declares it with
`@AnonymousAccess`:
- the index `GET /` and the BioPortal icon;
- `GET /bioportal/search`, class descendants, integrated search and integrated retrieve;
- the versioned routes `POST /search`, `GET /search/hierarchy` and the five under `/properties`;
- `POST /bioportal/validate-term` and `POST /resources/description`.

The embeddable editor, the embeddable designer and the term picker call these from browsers that
hold no CEDAR session, often on a third party's page, so a login would break every host that embeds
them. Five of them can reach BioPortal on the deployment's key, which is what the edge rate limit
bounds: search, descendants, integrated search, integrated retrieve and `validate-term`.
`AnonymousRouteSetTest` sends every operation in the published document without a credential and
fails if the set that answers changes, or if any route in it lacks the annotation. The first-generation
`/bioportal` class and property routes still require a login.

### Known Gaps

The matrix is maintained manually. The build does not detect a newly added service missing from it;
check the service inventory when updating these rows.

### Regenerating This

The rows come from the test sources, not from a report, so they can be re-derived:

```bash
cd $CEDAR_HOME && for d in cedar-*-server; do
  T=$(find $d -path "*/src/test/java/*" -name "*.java" | grep -v /target/)
  echo "$d: $(echo "$T" | xargs grep -l "RouteSurface\|PermissionMatrix" 2>/dev/null | sed 's|.*/||')"
done
```

The terminology server's BioPortal-backed routes run against a fake BioPortal in the default
build, so none of its tests is excluded.

## Continuous Integration

Every Java repository builds in GitHub Actions from `.github/workflows/ci.yml`, on each push and
pull request to `develop` and on manual dispatch. The workflow is the same everywhere: Java 17 from
temurin, a cache of the Maven repository, the BMIR Nexus credentials from the `BMIR_NEXUS_USERNAME`
and `BMIR_NEXUS_PASSWORD` repository secrets, `./mvnw --update-snapshots verify`, and the Surefire
and JaCoCo reports uploaded whatever the outcome, as the `surefire-reports` and `coverage-reports`
artifacts. [Code Coverage](#code-coverage) describes the reports and the floors enforced at
`verify`, including Monitor. The search-library and
resource-server workflows also upload their Failsafe reports, add the `opensearch-it` profile and
start OpenSearch in a container with `docker run`; other component workflows remain backend-free.
Jobs carry a hard timeout: twenty minutes for a component, thirty for those two OpenSearch jobs,
forty-five for `cedar-project`, which builds sixteen repositories in one reactor.

Two repositories are aggregators over `../` sibling paths that a lone checkout cannot satisfy, so
`cedar-libraries` and `cedar-project` check their component repositories out beside themselves in
the workspace and run Maven from the aggregator directory.

BMIR's Nexus is Community Edition. It refuses uploads while it has answered more than 100,000
requests in the past 24 hours, and a 404 counts as a request, so two choices keep a build's traffic
to it small. `.m2/nexus-settings.xml` lists Maven Central before the two Nexus repositories and asks
each Nexus repository only for the kind of version it holds, so Nexus answers for CEDAR's own
artifacts and little else. Measured on 2026-10-07, resolving `cedar-artifact-server` into an empty
repository asked Nexus 119 times. With Nexus listed first, each of the 1,262 files fetched from
Central had been preceded by two Nexus misses. The cache step falls back to the newest earlier cache
when the POMs change, because a release bumps every version twice and an exact-match cache started
every build from an empty repository. The train's `ops/build/maven-train-settings.xml` and the Docker
images' `config/m2/settings.xml` list Central first for the same reason. The images reach Central
through Nexus's proxy of it, `repository/maven-central`, because about fifteen of them build at
once in a train, and Central answered that with 429 and once with a POM that failed its checksum.
Nexus fetches each file from Central once. An image fetches only its jar and the POMs it descends
from, which cost about 40 Nexus requests an image, or some 500 a train, measured on 2026-12-10.
The train's Maven build and each repository's CI still ask Central directly: from an empty
repository, one server's build fetches about 1,260 files, and through the proxy every repository's
CI would approach the daily limit on a release day. When an upload to Nexus
fails with 502 or 403, read the usage figures on the Nexus dashboard before retrying. A retry cannot
succeed until the 24-hour count falls, and each one adds to it.

Each of those workflows carries the same short block of `CEDAR_` environment entries. A suite takes
its configuration from the test-support library's baseline, which ignores the process environment,
so the block holds only what a CI step still reads from it. `CEDAR_HOME` places the log files
`cedar-cadsr-tools` writes, and the OpenSearch suites that `-Popensearch-it` runs read the cluster's
address from `CEDAR_OPENSEARCH_HOST` and `CEDAR_OPENSEARCH_REST_PORT`. The block lives once, in
`ops/checks/ci-env-block.yml`, and each `ci.yml` carries a copy. `ops/checks/check_ci_env.py` compares every copy
against the block, and `--apply` rewrites the copies that have drifted. It also asks
`CedarConfigEnvironmentDescriptor` through `jshell` which variables the servers declare, and reports
an entry that names a variable no server declares, as a rename or removal leaves behind. Run it after
renaming a variable, and after any change to a workflow's environment:

```bash
cedarcli check ci-env            # report
cedarcli check ci-env --apply    # rewrite the drifted copies
```

Before the baseline ignored the process environment, the block restated all 98 variables the servers
declared, because a suite built its configuration from the process environment and stopped at the
first `getInstance` on a declared variable it did not receive. Twenty-two repositories then held
their own copy, and nothing compared them, so they had diverged. Nothing runs the check in CI yet,
because a check over every repository has no natural home in any one of their workflows. Until it
does, it is a local step.

No workflow runs a service container. Search-library and resource-server CI intentionally start
OpenSearch to verify permission-filter semantics rather than merely the shape of a mocked request.
`cedar-monitor-server`'s suites boot the embedded MariaDB and Neo4j that its other suites share,
with the graph and OpenSearch on dead ports where a test needs neither, so a new dependence on a
running store fails rather than reading the developer's.

The Java suites use the Ubuntu runner's OpenSSL 3 for embedded MongoDB. Flapdoodle 5.0.0
resolved `Version.Main.V8_0` to `mongodb-linux-x86_64-ubuntu2404-8.0.23.tgz` on the
Ubuntu 26.04.1 x86-64 runner. The downloaded `mongod` lists `libssl.so.3` and
`libcrypto.so.3` as required libraries. The old OpenSSL 1.1 installer served MongoDB 5.0.

On 2026-12-17, six manual CI runs passed without the installer on fresh hosted runners.
The [admin tool](https://github.com/metadatacenter/cedar-admin-tool/actions/runs/50203408133),
[artifact server](https://github.com/metadatacenter/cedar-artifact-server/actions/runs/50203406278),
[microservice libraries](https://github.com/metadatacenter/cedar-microservice-libraries/actions/runs/50203410165)
and [backend reactor](https://github.com/metadatacenter/cedar-project/actions/runs/50203405733)
exercise embedded MongoDB. The [repo server](https://github.com/metadatacenter/cedar-repo-server/actions/runs/50203406305)
and [OpenView server](https://github.com/metadatacenter/cedar-openview-server/actions/runs/50203406023)
also passed with the installer removed. Their proxy tests use an unreachable MongoDB port.

Repeat the check when the runner image, Flapdoodle package or selector changes. Dispatch
`ci.yml` on a temporary branch with an empty `~/.embedmongo`. Check `ldconfig -p` before
and after Maven for the absence of `libssl.so.1.1` and `libcrypto.so.1.1`. Confirm the
archive in the Maven download log and inspect `readelf -d` on the extracted `mongod` in
`~/.embedmongo/fileSets`. A package resolution error calls for checking whether Flapdoodle
recognizes the runner release. These results cover the tested Linux build and architecture.

### Local CI

GitHub Actions answers slowly and is not always there. CETP's CI takes about four and a half
minutes on a hosted runner and seventy seconds on the workstation, and 23 GitHub incidents touched
Actions between 4 September and 9 November 2026. `cedarcli ci run` therefore runs a repository's own
push-to-`develop` workflows on the workstation, at an exact commit, and records the result. Every
gate that waits for green CI accepts that record in place of a green GitHub run: `cedarcli check
ci`, the train dispatch preflight, `cedarcli release plan|start`, the release's development
verification and both CI stages of `cedarcli release npm`. The train's hosted preflight runs on
GitHub's runner, where no record exists, and accepts the commit status the run posted. Actions
keeps running beside it. It
still publishes the snapshots and development packages, and its runs remain a second opinion and
the checks on other people's pull requests.

Local CI keeps no copy of what a workflow does. It reads the workflows at the commit and works out
which of them a push to `develop` would start, applying their branch and path filters to the
commit's changes against its first parent. It expands each job's matrix and runs every leg in a
fresh workspace, checking repositories out from the local clones at exact commits. It implements the
few actions the workflows use: checkout, Java, Node and Python setup, caching, which it treats as a
no-op, and artifacts passed from one job to the next. Every `run:` step runs with the workflow's own
condition, environment and working directory. A step's environment holds the toolchain that the
release also resolves, Java 17 and Node 24.22.1, and a home directory, but nothing else from the
shell that started it. Maven resolves into a repository of its own under `~/.cedar/local-ci/maven`,
so a snapshot installed from a working tree can never stand in for the one Nexus serves. Test
servers and embedded stores bind ports the OS assigns, so Maven jobs run in parallel, and so do a
repository's independent jobs, as GitHub schedules them. Only the jobs that start the OpenSearch
container run one at a time, because they share its name and port. That exclusion is a file lock
under `$CEDAR_HOME/.cedar/locks`, so it also holds between concurrent `cedarcli ci run` processes.

`ops/checks/local-ci.json` records only what must differ on this machine, each difference with its reason.
That means the steps local CI skips, such as publication or a Linux-only package install, and the
steps it substitutes, such as an OpenSearch container moved off the native stack's port. It also
records extra environment, what a job requires (Docker), which jobs exclude one another, and a
cleanup that an ephemeral runner would not need. A repository or job the file does not name is one
GitHub still answers for.

`cedarcli ci run cedar-project` runs Maven verification and the estate-wide
`error-prone.yml:analyze` job in separate workspaces. The analysis job uses every workflow
step, including the NullAway compile, Error Prone compile and blocking warning check.
The second compile cleans the first pass's classes so Maven runs both sets of checks
even when the source files have not changed.
Look for `error-prone-reactor-log/error-prone.log` under the run's artifacts. A sibling
checkout comes from its committed `develop` revision, so local edits are outside this run.
The [cross-repository freshness check](BUILD-RUNBOOK.md#create-a-train) still requires a
GitHub run that covers the current sibling commits.

On 2026-12-17, local runs of `cedar-project` at `f3d1c2f4` and `96534fe7` with the same
Java checkouts compared incremental and clean Error Prone compilation after NullAway.
Maven reused 11 of 44 Java modules in the incremental run, which reported 117 warnings.
The clean run compiled all 44 and reported 189 warnings. Both reported zero blocking
findings. To check coverage after a compiler or profile change, compare the modules with
`Compiling` and `Nothing to compile` in the retained Error Prone logs. Exclude aggregator
projects without sources. The warning count alone cannot establish coverage.

A leg that GitHub runs on Linux can run in a Linux container here. A job that names a `container:`
runs in that image, as on GitHub. Any other leg on an Ubuntu runner runs in local CI's runner image,
which the workstation builds from `cedar-cli/assets/local-ci/runner.Dockerfile` for the Ubuntu
release the runner label names. Like GitHub's runner image, it carries a tool cache holding Java 17,
Node 24.22.1 and Python 3.10 and 3.12, along with Maven, Git, the GitHub CLI, `lsof`, a C toolchain
and a `runner` user with passwordless sudo. A leg reaches a container only when the registry's
`linux` entry for its job says why an arm64 container answers for GitHub's runner, which for
`ubuntu-latest` is an x86_64 virtual machine. Without that entry, a job's Ubuntu legs run on macOS,
as the Maven and npm jobs do, and a job container leaves the job to GitHub. A container also gives a
job ports of its own, as a separate runner would: CED's integration job and its test job both serve
on port 4598.

A container keeps its workspace and temporary directory at GitHub's paths on its own file system. A
directory mounted from macOS would differ in case sensitivity, in path length and in how a few
system calls behave. Only the files a step writes its outputs and environment to are mounted from
the workstation. Checkout and the artifact actions run on the workstation and copy what they produce
into the container or out of it, and each step runs as one `docker exec`. The record names the image
and its identifier for every leg that ran in one. A macOS leg that asks setup-python for a version
Homebrew lacks uses the interpreters uv manages, which `uv python install 3.10 3.12` adds.

`cedar-docker-build` is the one repository a train captures that has no entry. It builds every
image, and the workstation would build them for arm64 rather than for the x86_64 of its GitHub
runner. A container that an interrupted run leaves behind carries the label
`org.metadatacenter.local-ci`. This command removes every such container:

```bash
docker rm -f $(docker ps -aq --filter label=org.metadatacenter.local-ci)
```

`cedarcli ci coverage` is the file's drift check. A job is covered only when every step, action,
expression and secret in it is one local CI runs exactly as GitHub would, or one the registry skips
or substitutes. A step whose condition reads only the leg's matrix and runner, and is false for that
leg, never runs on it and is not counted. A workflow change that adds a step that publishes, an
action local CI does not implement, a secret it does not hold, a service, or a job container the
registry has no `linux` entry for leaves that job, and with it the repository, to GitHub. The
command exits non-zero when a repository the registry names has drifted that way. A job the
registry itself declares uncovered is reported with its reason, for example `cedar-parent`'s OSV
audit, which runs on pushes that change a POM.

Each run writes its record to `~/.cedar/local-ci/evidence/<repository>/<commit>.json`. The record
names the commit and its tree, every other commit the jobs checked out, the toolchain, the
fingerprint of the registry entry it ran under, and each job's steps, outcome and log digest. A
record answers only under the registry entry it was made under, so a change to that entry needs a
fresh run. The run also posts a commit status, `cedar/local-ci`, which a pull request shows and a
gate on another machine reads in place of the record. A run made with `--no-status` posts none.
`cedarcli ci status --post` publishes the status of each passing record that GitHub does not hold.
A train needs it wherever GitHub Actions is not green at a commit that passed here.

A gate that reads GitHub no longer takes GitHub's own failures for the code's. A run that concluded
`startup_failure`, or `failure` without any of its jobs failing, never ran the code. `check ci` and
`release plan` report it as pending, with the command that reruns it. The release's development
verification and the npm route rerun it themselves and wait.

```bash
cedarcli ci coverage                                    # which repositories local CI answers for
cedarcli ci run cedar-core-library                      # one repository at origin/develop
cedarcli ci run --all --jobs 3                          # every repository the registry names
cedarcli ci run cedar-workspace --revision cedar-workspace=<commit>
cedarcli ci status                                      # local CI's answer for each develop head
cedarcli ci status --post                               # publish each passing record's commit status
```

### Snapshot Freshness

A merge to `develop` publishes that repository's snapshot to Nexus, and downstream CI and Docker
builds resolve CEDAR artifacts from Nexus rather than from a checkout. Local source reactors build
their sibling dependencies directly. A repository whose commit is on
`develop` but whose snapshot never published is therefore invisible in the place anyone looks: its
branch is green and its source is right, while every consumer builds against the artifact it
replaced.

```bash
cedarcli check snapshots
```

It asks Nexus for each publishing repository's recorded timestamp and GitHub for the time of the
newest commit on `develop` that can change what the repository publishes, and reports a snapshot
that is older than that commit, or absent. A commit that changes only CI configuration under
`.github/`, or Markdown outside the source tree, cannot change an artifact and is passed over.
Without that, `cedar-project`, whose CI verifies the aggregator without publishing it, would read as
behind after every such commit. It exits non-zero on a snapshot that is behind or absent. An unreadable Nexus or GitHub is reported and does not fail the check, because
failing there would blame the estate's source for a fault in the network reaching it. The grace
period is two hours, so a build still running is not a finding; `--grace-hours` moves it.

`.github/workflows/snapshot-freshness.yml` runs the same command daily and opens an issue naming the
repositories, commenting on it while the condition lasts and closing it when every snapshot is
current again. It reports through an issue rather than a red run because a scheduled workflow that
merely goes red notifies whoever last touched it and nobody else.

What it is for happened on 2026-08-29. A Dropwizard upgrade landed in `cedar-parent`, its deploy step
met a Nexus 500, and the snapshot stayed a day old. Every Java repository's CI failed from then on,
resolving a parent that did not manage a dependency the new poms named, and every build train failed
with it. Four unrelated regressions — a Keycloak entrypoint that aborted on its own diagnostic, seven
frontend nginx configs that could not be parsed, stale CEE visual baselines, and the parent snapshot
itself — accumulated behind that one unpublished artifact before anyone compared the two sides. The
repair, when it was finally found, was to re-run the failed deploy.

When the check reports a repository, re-run that repository's failed CI run. If its deploy step is
what failed, the publication needs repeating rather than the source.

### Automated Dependency Updates

The Mend-hosted Renovate GitHub App runs for `cedar-parent` and `cedar-docker-build`. Every other
Java repository and the three Java MCP servers carry a configuration for it as well, which does
nothing until an organization owner adds those repositories to the app's repository access. The hosted
app reads its configuration from the default branch, `main`, while `baseBranchPatterns` is set to
`develop`, so Renovate branches and pull requests must target `develop`, never `main`. A config
change is committed to `develop` like any other change and reaches `main` with the next release.
Until then the hosted app works from the configuration the last release carried, and may keep
offering an update the new rules would hold back.

`cedar-parent` is the Java dependency control point. Its config reads Maven through the CEDAR Nexus
pull-through proxy, avoiding Maven Central's hosted-runner rate limit. It groups the Dropwizard,
Metrics, Jetty, Jersey and Hibernate baseline, and leaves Keycloak and OpenSearch updates behind
dashboard approval. It holds Java at 17, the Jakarta EE APIs with Jersey and Hibernate on their
EE 10 lines, Logback below 1.6 and logback-access below 2.0.14, Netty on 4.1, and the OpenSearch
client on the server's 2.19 line. It offers nothing for the pins that
carry another artifact's choice: Lucene and reactor-core follow OpenSearch, hk2-locator follows
Jersey and protobuf-java follows Connector/J. Nor does it offer the MariaDB
test binaries, whose single version property has to exist for three platforms. Those move by hand.

What the backend repositories have in common is one preset, `renovate-backend.json` in
`cedar-parent`: review-only pull requests against `develop` after the release age, majors behind
approval, Maven lookups through the Nexus proxy, no move of an internal CEDAR version, and the Java
17 hold. It also keeps the Maven wrapper behind approval, because moving Maven is one change across
every repository, and groups a repository's workflow action updates into one pull request. Each
repository's `renovate.json`, the parent's included, extends it as
`local>metadatacenter/cedar-parent:renovate-backend` and adds only its own rules. A repository that
inherits the parent declares no third-party version, so Renovate finds only its workflow actions
and Maven wrapper there.

The MCP servers build outside the parent and work on `main`, so their configurations set `main` as
the base branch and watch the Maven versions each server declares. They look up
`cedar-artifact-library` in the BMIR Nexus releases repository, where every CEDAR release is
deployed. The proxy holds only the CEDAR releases on Maven Central, the newest of which is 2.9.19.
The lookup reads the releases repository's `maven-metadata.xml`. On 2026-10-28 that file, last
written on 2026-08-22, listed nothing after 2.9.2 for any of the five CEDAR artifacts checked,
although every release since is deployed beside it. Until that metadata is rebuilt, Renovate offers
no library update, and any tool that asks the releases repository for its newest CEDAR release gets
2.9.2.

`cedar-docker-build` watches the locked server variables in `bin/cedar-images-base.sh` through its
custom manager as well as ordinary Dockerfile and Actions references. It groups the locked server
updates and keeps platform-changing updates behind approval. Neither repository permits automerge, and both impose a fourteen-day minimum release age.

Each repository has a Renovate **Dependency Dashboard** issue for approving held updates and
retrying or rebasing branches. A scan can also be started from the repository's **Actions → Run
Renovate scan** control at `https://developer.mend.io/github/metadatacenter/<repository>`. The
**Create/Rebase** action discards manual commits on each selected Renovate branch before recreating
it, so select only branches whose edits are intentionally being replaced.

Validate either config with the same current Renovate generation the hosted service runs:

```bash
npm exec --yes --package=renovate@latest -- renovate-config-validator renovate.json
```

Every Renovate pull request runs the repository's normal suite. For `cedar-parent` that suite shows
only that the POM resolves, so a version change still needs `cedarcli build java`, a redeploy and
`cedarcli test e2e` before it merges. In addition,
`ops/checks/check_version_pairing.py` runs in both `cedar-parent` and `cedar-docker-build` CI, checking the
client versions from the parent POM against the locked server images in the Docker manifest. That
check is the invariant Renovate cannot infer: a syntactically valid update is not safe when it moves
only one half of a client/server pair.

### The Dependency Graph and Dependabot

Dependabot alerts come from GitHub's dependency graph, and the graph takes versions only from the
files a repository holds. A CEDAR pom inherits every version from `cedar-parent`, so the graph built
from it lists dependencies without versions, and Dependabot can check none of them. `cedar-parent`'s
own graph holds the versions its `dependencyManagement` names, which is why its alerts were long the
only Java alerts in the organization. An artifact that arrives transitively appeared in no graph at
all. On 2026-11-18 that hid 13 advisories against Bouncy Castle 1.74, which the Keycloak adapter
brings into every server, and one against the org.json release Jedis brings. `cedar-parent` now
manages the fixed releases of both.

Every Java repository that resolves dependencies of its own, the three Java MCP servers included,
therefore carries `.github/workflows/dependency-graph.yml`. It runs GitHub's Maven dependency
submission action, which resolves the complete tree with `depgraph-maven-plugin` and submits it to
the graph. Dependabot reads only the default branch, so the workflow runs on pushes to `main` and on
manual dispatch. In the CEDAR repositories a push to `main` happens at each release, so their alerts
describe what the last release ships, and a fix on `develop` closes its alert only at the next
release. The MCP servers work on `main`, and their graphs follow every push. Four repositories carry
no such workflow. `cedar-parent`'s own graph already holds the versions it manages, `cedar-clients`
declares no dependencies, and `cedar-libraries` and `cedar-project` cannot resolve their sibling
paths from a lone checkout.

A release pushes `main` before it publishes its artifacts to Nexus, so the workflow starts before
the tree it resolves exists. The release publishes one repository at a time in name order. On
2026-11-28 `cedar-admin-tool` reached Nexus four minutes before the `cedar-parent` it inherits. A
missing parent fails the resolution. A missing sibling fails nothing, because the plugin warns,
leaves out that sibling's dependencies and submits an incomplete graph. The CEDAR workflow therefore
resolves the tree with `-U` once a minute until no `org.metadatacenter` artifact is missing, for at
most 30 minutes, and submits it only then. Any other resolution failure stops it at once. A run that
gave up because the release stopped before publishing succeeds when re-run after publication.

A repository without a graph shows no alerts, exactly as a clean one does. Before reading an empty
alert list as clean, check that the workflow's latest run succeeded:

```bash
gh run list -R metadatacenter/<repository> --workflow dependency-graph.yml -L 1
```

To see what a repository resolves before a release reaches the graph, run the action's goal in its
checkout. It writes `target/dependency-graph.json` in each module:

```bash
./mvnw -B --settings .m2/nexus-settings.xml com.github.ferstl:depgraph-maven-plugin:4.0.3:graph -DgraphFormat=json
```

When a transitive artifact carries an advisory, manage its fixed release in `cedar-parent`, as the
parent does for Bouncy Castle and org.json, rather than in the repository that resolves it.

The terminology-server alert review on 2026-12-03 traced Snappy 1.1.10.7 and Neo4j 5.26.32 through
`cedar-test-support-library` and `cedar-neo4j-harness-library`, with Maven `test` scope. Snappy arrives
through Neo4j import utilities and Parquet; the terminology sources call none of its compression
APIs. Neither Snappy, Parquet nor the Neo4j embedded engine is in the shaded application jar.
`cedar-parent` manages Snappy 1.1.10.9 to fix
[typed-array overflow](https://github.com/xerial/snappy-java/security/advisories/GHSA-gwq9-9ffj-mvrv),
[unchecked copy ranges](https://github.com/xerial/snappy-java/security/advisories/GHSA-xqrx-qh46-34m7)
and [unbounded decompression allocation](https://github.com/xerial/snappy-java/security/advisories/GHSA-q233-g92q-qxp6).
The first and third alerts are high severity; the second is moderate.

The low-severity Neo4j log-escaping alert, CVE-2026-1337, lists all versions below 2026.01 in
GitHub's affected range. Neo4j's [5.26 changelog](https://github.com/neo4j/neo4j/wiki/Neo4j-5.26-changelog)
explicitly records its backport in 5.26.31; CEDAR's 5.26.32 already contains it. Retain the locked
server/harness version. Every alert for it was dismissed as inaccurate on 2026-12-09, citing that
changelog entry. Dismiss a new one the same way rather than moving to the newer Neo4j generation.

### Mutable Development Snapshots and Immutable Build Trains

Java repositories with snapshot-publishing workflows deploy to Nexus at the end of a successful build.
The step is gated on a real push to `develop`, so a pull request verifies and stops, and a build
that fails publishes nothing. `cedar-libraries` and `cedar-project` are the exceptions: their
modules are other repositories, which publish themselves, and deploying from the aggregate as well
would give one artifact two publishers.

This matters more than it first appears. Everything downstream resolves CEDAR artifacts from Nexus
rather than from a checkout. Mutable `<NEXT>-SNAPSHOT` artifacts remain a convenience for ordinary
native development, where a developer expects the latest successful `develop` build. They are not
a deployment identity: the bytes behind one snapshot name can change at any time.

Docker and integration deployments use an immutable build train instead. `cedarcli publish train`
allocates a version such as `<NEXT>-dev.YYYYMMDD.HHMM`, captures the exact source commits, builds
parent, libraries, and services in dependency order, and publishes into the no-redeploy
`cedar-maven-dev` repository. Docker consumes that train version, never the mutable snapshot. A
failed job resumes only from its recorded source manifest:

```bash
cedarcli publish train
cedarcli publish train --resume <TRAIN_ID>
```

Create a new train, rather than resuming, when newer source commits must be included. The complete
procedure and Nexus state layout are in [BUILD-RUNBOOK.md](./BUILD-RUNBOOK.md).

The verification asks for fresh snapshots (`--update-snapshots`) for the same reason from the other
direction. Maven checks a snapshot for updates once a day by default and the runner restores a
cached `~/.m2`, so without it a build can compile against a stale CEDAR jar for the rest of the day
after a dependency was republished. The flag costs one metadata check per snapshot dependency, and
when Nexus is unreachable it degrades to a warning and falls back to the cached artifact rather than
failing.

Publishing by hand is still occasionally needed — to seed a layer Nexus never had, or after work
that bypassed CI:

```bash
cd $CEDAR_HOME/cedar-<name> && ./mvnw --batch-mode deploy --settings .m2/nexus-settings.xml
# needs BMIR_NEXUS_USERNAME and BMIR_NEXUS_PASSWORD in the environment
```

The extracted AngularJS frontends publish to the npm repository on Nexus, not through Maven.
Workspace and Template Designer are normal platform release repositories: the release stamps their
versions, builds them, publishes their stable packages, and verifies the downloaded Nexus tarballs.
Build trains continue to publish immutable commit-derived development packages without changing a
working tree. Neither artifact path deploys a running environment. The staging helper accepts all
seven Docker frontend targets when their pinned image inputs need advancing.

To see whether a repository's published snapshot is behind its source, compare the Nexus timestamp
against the commits that touched the build:

```bash
curl -s https://nexus.bmir.stanford.edu/repository/snapshots/org/metadatacenter/<artifact>/<NEXT>-SNAPSHOT/maven-metadata.xml \
  | grep -o '<lastUpdated>[^<]*'
git -C $CEDAR_HOME/<repo> log --since=<that timestamp> origin/develop -- 'src' '*/src' 'pom.xml' '*/pom.xml'
```

The Travis build these workflows replace deployed on every `develop` build, which is why Nexus
carried snapshots at all; publishing stopped silently when Travis was switched off, and the
repositories froze until the Actions workflows took it over.

## Dependency and Framework State

Two things are locked and must not move: **Java 17**, and the **persistence and infrastructure
server versions** (Mongo, MySQL, Neo4j, Redis, OpenSearch, Keycloak). Client libraries that talk to
those servers may move; the servers themselves may not.

Four of those six moved on 2026-08-08, deliberately and as part of containerizing them for
development: Redis to 7.2.7, OpenSearch to 2.19.1, Mongo to 5.0.31 and Neo4j to 5.26.0, each set to
the version already running natively. MySQL and Keycloak have not moved in the images.

Two moved again on 2026-11-23, to the versions production runs: Mongo to 8.0.38 and Neo4j to
5.26.32, on the workstation, in the embedded store the suites start, and in the images. The
MongoDB image needs Docker Desktop 4.93.0 or later, and an existing Docker volume needs migrating,
as the [Docker runbook](DOCKER-RUNBOOK.md#moving-a-mongodb-50-volume-to-80) describes.

**OpenSearch 2.19.9 on Apple Silicon.** The service uses
[`cedar-opensearch.rb`](runtime/cedar-opensearch.rb) from a local Homebrew tap. The formula
takes the shell launchers and portable Java libraries from the checksum-pinned minimal
archive, omits systemd and the Linux JVM, and uses the Mac's Java 17. Keep the existing
`etc/opensearch` configuration and `var/lib/opensearch` data under the Homebrew prefix.
For a new installation with Java 17 available, run the following from `cedar-development`.

```bash
tap="$(brew --repository)/Library/Taps/cedar-local/homebrew-locked/Formula"
mkdir -p "$tap"
cp ops/runtime/cedar-opensearch.rb "$tap/"
brew install cedar-local/locked/cedar-opensearch
brew pin cedar-opensearch
cedarcli check toolchain
```

For an upgrade from Homebrew core, stage the install with `--skip-link`. Record the cluster
UUID, index UUIDs and document counts. Stop the old service and check for a directly launched
fallback before copying the stopped data and configuration. Keep both copies and the old keg
until verification. Run `brew unlink opensearch`, `brew link cedar-opensearch` and
`brew services start cedar-opensearch`. Compare the live version, UUIDs, counts and active primary
shards, then run `cedarcli test search --live --tier all`. A rollback needs the old offline
data copy. Never open upgraded files with an older engine.

The Docker server pin was set to 2.19.1 in `cedar-docker-build` at `26349a3c`. The CLI
manifest at `07317c6` recorded the same patch. The client moved independently to 2.19.9
in `cedar-parent` at `d1abee3`. Docker CI checks major/minor compatibility. For a server
change, update the CLI server lock and image digest, Docker build variable, native formula,
both Java workflows, local CI profile and large-store Compose. Run `cedarcli check toolchain`
with those repositories checked out. It checks local declarations and the native node.
The [release source check](RELEASE-RUNBOOK.md#what-plan-checks) compares the captured
commits offline. Checking a deployed node is a separate operational task.

### Infrastructure version checks

Run `cedarcli check infrastructure` with the train repositories checked out. This reads
source files, including local edits. Release preflight reads the same inputs at the captured
commits, including the lock at `cedar-cli/org/metadatacenter/release_support/toolchain.json`.
Neither check starts a service or contacts a deployment. Use `cedarcli check toolchain` to
check installed binaries separately.

| Server | Checked source declarations beyond Docker build pins, Dockerfiles and Compose |
| --- | --- |
| MongoDB | Homebrew series, Flapdoodle package and Java selectors, large-store image |
| MySQL | Homebrew series, exact Docker patch within that series, MariaDB4j wrapper and database packages |
| Redis | Homebrew service, embedded-redis package |
| OpenSearch | Homebrew formula and archive URL, Dashboards build, both Java workflows, local CI and large-store image with digest |
| Neo4j | Native home, Java harness, large-store community image |
| Keycloak | Native home, listener SPI dependencies, separate Docker archive version and SHA-256 |

The source check searches train repositories for new direct image pins, formula selectors,
server version assignments, MongoDB starts and managed Maven overrides. Add a rule and a
regression test when introducing a new way to select a server. The check does not resolve
transitive dependencies, execute shell scripts or inspect downloaded binaries.

The Docker Keycloak exception is recorded in `dockerImages.differences`. The retained
large-store MongoDB and Neo4j volumes and the embedded MongoDB, SQL and Redis test
providers are scoped separately in `testDifferences`. Each exception records a reason
and the native baseline that must be reviewed on the next upgrade. Test package numbers
need separate interpretation. Flapdoodle 5.0.0 maps `Version.Main.V8_0` to MongoDB 8.0.23.
To verify a package change, inspect the `V8_0` initializer with `javap -c -p` on
`de.flapdoodle.embed.mongo.distribution.Version$Main` in the locked JAR. Inspect the
`redis-server` entries with `unzip -Z1` on the embedded-redis JAR for each platform.
MariaDB4j's database artifacts carry the MariaDB version separately from the wrapper.
Client versions follow their own compatibility checks.

The native workstation stack holds the lock only where Homebrew is told to. MongoDB comes from the
versioned `mongodb-community@8.0` formula, with its data in `/opt/homebrew/var/mongodb-8.0`. MySQL
comes from the versioned `mysql@8.4` formula, the 8.4 LTS line the images pin and the newest line
Keycloak supports. `mongodb-community@8.0`, `redis`, `cedar-opensearch` and `mysql@8.4` are also pinned
with `brew pin`. Check `brew list --pinned` before upgrading Homebrew on a workstation.

A workstation that still runs the unversioned `mysql` formula has whatever Innovation release
Homebrew last installed, and `startmysql.sh` refuses to start it. An 8.4 server cannot open a data
directory a 9.x server has written, so the move to `mysql@8.4` is a dump and restore. Root's
password is `CEDAR_MYSQL_ROOT_PASSWORD` from the profile.

1. Stop Keycloak and the microservices with `cedarcli native stop keycloak` and
   `cedarcli native stop microservices`.
2. Dump `cedar_keycloak` and `cedar_messaging` with `mysqldump --single-transaction --routines
   --triggers --events --hex-blob --set-gtid-purged=OFF`, and `cedar_log` with `--no-data` added.
   The log rows are diagnostics and need not move. Archive them with a full dump through `zstd` if
   they are wanted.
3. Save the three `cedarMySQL*User` accounts as SQL by running `SHOW CREATE USER`, with
   `print_identified_with_as_hex` set, and `SHOW GRANTS` for each. The output keeps each password
   hash, so the profile's passwords keep working.
4. Shut the server down, move `$(brew --prefix)/var/mysql` aside as a backup, and run
   `brew uninstall mysql`.
5. Run `brew install mysql@8.4`, `brew link --force mysql@8.4` and `brew pin mysql@8.4`. The
   install creates an empty data directory whose root account has no password.
6. Start the server with `brew services start mysql@8.4` and set root's password. Load the
   accounts, the two databases and the log schema, and compare row counts table by table before
   starting the stack.

Homebrew's `mysql` 9.6.0 stopped starting on 2026-10-29, when an abseil upgrade removed libraries it
links against. To dump such a server, start `mysqld` directly with `DYLD_LIBRARY_PATH` set to the
`lib` directory of the earlier abseil keg, which stays in the Cellar until `brew cleanup`. Neither
`nohup` nor `mysqld_safe` can pass that variable on, because macOS strips `DYLD_*` variables from
protected system binaries.

**The Keycloak target is 26.8.2, on Java 17.** `cedar-parent` manages `keycloak-core` and the
listener SPIs at 26.8.2 and the separately released `keycloak-admin-client` at 26.0.13. The retired
Java adapter is absent: `KeycloakTokenVerifier` uses Keycloak's `TokenVerifier` and rotating RSA
JWKS, explicitly retaining the subject check removed from Keycloak 26's defaults. The listener's
`keycloak-provider` profile follows the host's versions and exclusions; run
`python3 cedar-keycloak-event-listener/scripts/check_keycloak_platform.py` from `$CEDAR_HOME`
with the native profile loaded to compare its complete provided graph.

The classic `keycloak` parent theme still ships in 26.8.2. `cedar-03` keeps its existing layout;
its login template tests registration availability directly and an empty social-provider list with
`?has_content`. Its `register.ftl` preserves the classic field order and controls instead of inheriting
26's reordered form and added password controls; server-side user-profile validation still applies.
Theme sources live in both platform mirrors under
`os-mirror/{development-macos,virtualbox-ubuntu}/CEDAR_HOME/keycloak/themes/cedar-03/login`.
When deploying a theme edit, stop Keycloak with `cedarcli native stop keycloak`, copy the changed
theme files into `$CEDAR_HOME/keycloak/themes/cedar-03/login`, remove only the generated
`$CEDAR_HOME/keycloak/data/tmp/kc-gzip-cache/*/login/cedar-03/css/login.css.gz` entries, then run
`cedarcli native start keycloak`. Restart alone retains those compressed CSS entries. Bump the
stylesheet query revision in `theme.properties` when CSS changes so an existing browser cache also
fetches the new stylesheet; keep both platform styles and query revisions identical.

The shared template uses Keycloak's resolved `${lang}` value. Form text links retain their blue hue
with sufficient contrast in normal, hover and focus states. The tutorial panel keeps its 500/840px
desktop limits, fits narrower viewports and scales its existing artwork. No form controls, content,
field order or desktop dimensions change.

On the local development stack after deployment, with the native profile loaded, run
`npm --prefix ops/e2e run smoke:signin-theme -- --output=/absolute/path/to/new/evidence` from
`cedar-development`. It verifies the actual served CSS
hash, language, axe checks, horizontal bounds, keyboard order, link interaction contrast and real
sign-in after an invalid password. For the tutorial link, axe cannot determine contrast over the
artwork. The smoke measures the painted background beneath each line and records the minimum
contrast at rest, on focus and on mouse hover in `metrics.tutorialContrast`.
It records initial/refused screenshots at 1440, 840, 768, 375 and
320 pixels in Chromium and WebKit touch. Passwords are cleared before evidence is written. The
November 30 proof is `.cedar/reports/signin-theme-20261130/final-confirmed/results.json`; all 20 states pass.
The retained `before` evidence reproduces the three original findings, and desktop control geometry
and video-panel width match before/after at 1440 pixels in both profiles.

Do not switch it to `keycloak.v2` as part of this upgrade. The native realm seed restores
`nonce` and `session_state` for the three browser clients while the legacy JavaScript adapters remain.
It also excludes `iss` from authentication responses for those legacy adapters, preventing
a failed silent sign-in from contaminating the next redirect URI. Token issuer validation remains
enabled. The Docker realm seed has none of these settings. Its image runs Keycloak 22.0.4, as
production does. That version still puts both claims in its tokens and has neither mapper type.
The settings return with the image's move to 26.8.2. Existing realms need those settings added
separately: importing an updated seed does not update one. Retire the compatibility settings with
the browser-adapter upgrade in the frontend roadmap.
Pin `hostname=https://auth.${CEDAR_HOST}` so direct HTTP and proxied browser requests produce the
same HTTPS issuer. Use `proxy-headers=xforwarded` in place of the removed `proxy=reencrypt` option, keeping the existing
HTTP setting appropriate to nginx's upstream. The image manifest pins the distribution and SHA-256.
`cedarcli native status` probes Keycloak's master-realm discovery endpoint rather than its root,
which 26 redirects to the public admin URL.
The [Keycloak upgrade procedure](./PROD-DEPLOY-RUNBOOK.md#keycloak-22-to-2682) covers existing realms,
production data, verification and backout; the roadmap tracks deployment still outstanding.

On the developer workstation, the 2026-11-26 upgrade uses `cedar_keycloak_upgrade_2682`; the original
`cedar_keycloak` schema and `.cedar/upgrades/keycloak-26.8.2/keycloak-22.0.5` installation are retained.
The migration preserved all 58 original users and credentials and every user identifier. A subsequent
acceptance registration provisioned a CEDAR user and usable home folder; that disposable account is
disabled. The upgrade directory holds the protected dump, non-secret verification reports and visual
comparisons. Both login and registration matched the earlier 1280×900 screenshots byte for byte.
This is local evidence, not verification of production's account history or a promoted Docker image.

Current framework baseline (Jakarta EE 10, all on Java 17): Dropwizard 5.0.2, Jetty 12.1.14, Jersey
3.1.12, Hibernate 6.6.59.Final, Servlet 6, Persistence 3.1 and Jackson 2.22.4. Jetty, Jersey,
Hibernate and Jackson run ahead of the versions the Dropwizard 5.0.2 bundle names, each within the
same line. Recently modernized client libraries: jedis 5.2, Apache HttpClient 5 (the exceptions are
the OpenSearch low-level REST client and the Keycloak event listener, which stay on HttpClient 4
because those external APIs require v4 types), slf4j 2.0 with logback 1.5, swagger-core v3
(OpenAPI 3), mysql-connector-j 9.7, log4j 2.26, commons-lang3.

`cedar-parent` imports both `org.eclipse.jetty:jetty-bom` and
`org.eclipse.jetty.ee10:jetty-ee10-bom` using the single `org.eclipse.jetty.version` property.
Changing that property advances the entire core and EE10 family. Individual overrides previously
advanced only server, HTTP and servlets, leaving IO, utility, security, session and servlet modules
on Dropwizard's older version. The inherited `enforce-jetty-alignment` Maven rule now rejects any
resolved Jetty framework module at a different version, including protocol/WebSocket subgroups,
transitive dependencies and test dependencies.
The `org.eclipse.jetty.toolchain.setuid:jetty-setuid-jna` helper has its own version line and is
outside those two module families.
Neo4j's embedded test harness has its unused Jakarta EE 8 webapp stack, the `org.eclipse.jetty.ee8`
and `org.eclipse.jetty.ee` modules, excluded. The harness uses `withDisabledServer()` and exercises
Bolt without the HTTP stack. Keep those exclusions and the guard when updating the harness. Check
the complete Java build after changing Jetty, followed by a local microservice redeploy and whole-stack smoke. The startup banner's Jetty version
comes from `jetty-util`, so a banner alone is not proof of dependency alignment.

Jersey follows the same pattern. `cedar-parent` imports `org.glassfish.jersey:jersey-bom` at the
`org.glassfish.jersey.version` property, and the inherited `enforce-jersey-alignment` rule rejects
any resolved Jersey module at another version. Until 2026-10-19 the parent managed only
`jersey-container-servlet` and `jersey-hk2`, so `jersey-common`, `jersey-server`, `jersey-client`
and every other Jersey module ran the 3.1.11 that the Dropwizard bundle names, beside those two at
3.1.12.

Metrics follows it too. `cedar-parent` imports `io.dropwizard.metrics:metrics-bom` at the
`dropwizard.metrics.version` property, and the inherited `enforce-metrics-alignment` rule rejects
any resolved Metrics artifact at another version. The BOM and its parent manage Metrics artifacts
and nothing else. Until 2026-11-24 the parent managed only `metrics-annotation` and
`metrics-healthchecks`, so the other ten Metrics artifacts ran the 4.2.39 that Dropwizard 5.0.2
names, beside those two at 4.2.40.

**Every server names Jersey's `RuntimeDelegate`.** Every server carries two JAX-RS
implementations: Jersey for its own resources, and RESTEasy as the Keycloak admin client's
transport. Both register a `jakarta.ws.rs.ext.RuntimeDelegate`, the class behind `Response`,
`UriBuilder`, `Link` and the header delegates. The API consults `ServiceLoader` before a system
property, so without a choice made in code the first line of the shaded jar's merged service file
answers, and that line follows the order of dependency declarations. Until 2026-11-24 RESTEasy's
delegate answered in the artifact, messaging, resource and terminology servers and Jersey's in the
other seven, and the admin tool's jar supplied Jersey's server-side variant. Now
`JaxRsRuntime.useJerseyRuntimeDelegate()` in `cedar-server-rest-library` installs Jersey's, and
both `CedarMicroserviceApplication` and the admin tool's `CedarAdmin` call it in their static
initializers, so the order no longer matters. RESTEasy never installs its own delegate. When the
installed one is not RESTEasy's, its client builds a provider factory of its own, and a heap
histogram of the user and monitor servers showed Jersey's delegate still installed after each had
built the admin client.

**One Jandex.** RESTEasy declares `org.jboss:jandex` 2.4.5 and Hibernate declares
`io.smallrye:jandex` 3.2.0, and both releases hold classes of the same names in `org.jboss.jandex`.
A shaded jar keeps the first copy of each class, so with both present nine servers carried all 120
classes of 2.4.5 together with the 78 that only 3.2.0 has, a mixture neither release ships. The
admin tool and the group and messaging servers carried 3.2.0 with the 5 classes only 2.4.5 has.
Nothing failed because nothing loads Jandex: only RESTEasy's resource scanner and Java SE bootstrap
and Hibernate's bootstrap refer to it, and no running server had loaded a single Jandex class.
RESTEasy needs Jandex only to scan for server resources, which CEDAR never does with it, so the
parent's `cedar-application` profile manages `resteasy-core` with `org.jboss:jandex` excluded.
Every application now carries 3.2.0 alone. The profile is active wherever the Keycloak provider
registration is missing, so a provider module still takes RESTEasy and Jandex at the Keycloak
platform's versions, and the parent no longer pins `org.jboss:jandex` at all.

**The Keycloak event listener follows its host platform.** The service registration file
`META-INF/services/org.keycloak.events.EventListenerProviderFactory` activates the parent's
`keycloak-provider` profile only in provider modules. That profile imports `keycloak-parent` at
`keycloak.version` and overrides the CEDAR properties whose explicit management would otherwise
take precedence. It also preserves Keycloak's Guava exclusions and Jandex relocation. These are
provided libraries: the listener jar contains only its own classes, while Keycloak supplies the
runtime. JUnit, Mockito and build tools retain the estate's versions.

The listener's `scripts/check_keycloak_platform.py` compares its complete provided dependency graph
with a standalone Keycloak platform import. CI runs it after verification and fails on any added,
missing or differently versioned library. Run it locally after installing the parent; evidence is
retained under the listener's `target/keycloak-platform/`. At a Keycloak upgrade, change the
platform version and use this comparison to identify which provider-only overrides must move.

Ordinary CEDAR applications manage `commons-collections4` at 4.6.0, including MariaDB4j's test
tooling; the provider profile uses Keycloak's 4.4. The admin tool and authentication library both
exclude the unused RESTEasy JAXB and multipart providers from the Jakarta admin client, keeping
the older providers and Mime4j out of the application's managed RESTEasy stack. The admin tool's
`enforce-json-only-keycloak-client` Maven rule rejects their reintroduction, including through a
transitive dependency.

`maven-dependency-plugin:analyze-only` lists every declared dependency that no compiled class
references, which makes it the starting point for finding declarations nothing uses. Read that list
as candidates only. A JDBC driver, a
logging backend, a JAXB or JAX-RS implementation, a Jackson module and a test fixture are all found
at run time by name or service lookup, and classes generated into `target/generated-sources` count
as the module's own. The compiler inlines string constants, so a module that takes only constants
from a dependency shows no reference to it. Five server applications use `CedarPathParameters`
from `cedar-server-globals-library` that way, and the list reports the library unused in each. A
declaration can also be the only route by which another module reaches an artifact.
`cedar-server-globals-library` references nothing in `commons-codec`, and
`cedar-auth-operations-library` compiles against it through that declaration alone. The parent sets
`ignoreNonCompile`, so the list covers compile scope and reports nothing for test, runtime or
provided declarations.

Confirm each candidate against sources, generated sources, resources and the jar's
`META-INF/services` before removing it. Do not narrow a declaration to test scope because only
tests import it. A direct declaration's scope overrides the scope the artifact arrives with
transitively, so the jar would leave the runtime classpath and the shaded jar. Compare every
module's `dependency:tree` before and after the change, which shows whether a removal took
anything off another module's classpath. Then run the full build, a redeploy and the e2e smoke.

The same goal lists the artifacts a module's classes use and its POM does not declare. Declaring
one has a cost. A direct declaration moves the artifact, and everything beneath it, to a new place
in the classpath order of every module that consumes it. The first jar on a classpath or in a
shaded jar wins a class or a resource two jars share, and supplies the first provider of a service
two jars register. On 2026-11-10 the list held 465 artifacts across 45 modules. A first trial
declared the 319 whose versions `cedar-parent` already manages, at the end of each POM. It left
every resolved set unchanged and changed the runtime order in 38 modules, 35 of them between jars
that share a class or a service. In the bridge and repo servers it put RESTEasy's
`jakarta.ws.rs.ext.RuntimeDelegate` ahead of Jersey's, and in three applications it changed the
order of `org.jboss:jandex` and `io.smallrye:jandex`, which hold 115 classes of the same name. It
was withdrawn.

A declaration stands when two conditions hold on every module's test classpath, which contains the
runtime one. No resolved artifact, version or scope changes. No two jars whose order decides what
runs change places: two jars that hold the same class or resource, or that register different
providers of a service whose consumers take the first. Jars may change places when they share only
a package, a resource that nothing reads at runtime or that is read as every copy, or a service
whose consumers load every provider. Neo4j's `PublicApi.txt`, Netty's version properties, GraalVM
and ProGuard configuration and Log4j's plugin cache are such resources. Jackson's `JsonFactory` and
`ObjectCodec` registrations are such services: the only classes on any CEDAR classpath that call
`ServiceLoader` and name either type are `ObjectMapper` and `MapperBuilder`, and both load `Module`.
Each declaration sits directly after the dependency that already brought the artifact, which moves
it least.

`ops/checks/cedar_dependency_order_check.py` holds declarations to those conditions. It plans one
declaration per used-undeclared artifact, applies them, compares every module's resolved tree and
classpath with the state before, and blames each violation on the applied declarations that moved
either jar. Withdraw what it blames, apply again from clean POMs, and repeat until nothing is
blamed.

On 2026-11-24 the analysis reported 278 used-undeclared artifacts across 38 modules. The 63 JUnit
artifacts that arrive through the `junit-jupiter` aggregator and the 18 with no version in
`cedar-parent` are not declared. Of the other 197, 158 meet both conditions and are declared. Seven
stayed undeclared because they would change what resolved. The Keycloak adapter and transitional
Jakarta admin client from that measurement have since been replaced. `keycloak-admin-client` and
`neo4j-harness` are declared elsewhere with exclusions that a second declaration would not carry, and `dropwizard-configuration` would move `jakarta.el-api` from
5.0.1 to 5.0.0. The remaining 32 stay undeclared because they would reorder Jersey's and RESTEasy's
`RuntimeDelegate` or `ClientBuilder` registrations, or commons-logging against `jcl-over-slf4j` and
`spring-jcl`. Most of them declare `cedar-config-library` or a Dropwizard or Jersey module. Hold any
new declaration to the same two conditions.

An artifact that modules import but receive only through another dependency gets a version in
`cedar-parent` when it belongs to a family the parent already versions under one property, and
the entry uses that property. The MongoDB driver core and BSON, four OpenSearch artifacts,
`dropwizard-util`, `resteasy-client-api`, `lucene-join`, `mariaDB4j-core`, `hk2-api` and the Neo4j
harness's `neo4j-configuration` and `neo4j-graphdb-api` are managed on that rule, and adding them
changed no resolved artifact, version or scope in any of the 52 reactor modules. An artifact whose
version comes from its owner's POM stays unmanaged, because an entry would be a pin to move by hand
whenever the owner moves. On 2026-11-24 that left nine: `exec` from MariaDB4j, Flapdoodle's
`embed.process` and `reverse` from embedded Mongo, `commons-pool2` from Jedis, `httpasyncclient`
from the OpenSearch client, `hibernate-validator` from Dropwizard, `sesame-model` and
`sesame-rio-api` from the terminology ingest's RDF stack, and `opentest4j` from JUnit. Managing a
version moves no jar on a classpath. Only a declaration does.

The test stack pins Mockito 5.24.0 and manages both `byte-buddy` and `byte-buddy-agent` at
1.18.17-jdk5 in `cedar-parent`. Mockito's own POM names byte-buddy 1.17.7 and Dropwizard Hibernate
names 1.18.8-jdk5. The managed pair is intentional, so that both share one version. Keep the core and
agent together, and verify a change against the full Java build rather than compile alone. The
current pairing passed the full `cedarcli build java` at sixteen threads on 2026-11-04 with no failures or errors.

JSON Schema validation uses the maintained networknt validator, json-schema-validator 3.0.9, not the
abandoned java-json-tools (FGE) fork. networknt's built-in `uri` and `date-time` formats are stricter
than FGE's and would reject valid CEDAR data (relative `@id` references, colon-less timezone offsets),
so `cedar-model-validation-library`'s `FgeCompatFormats` registers FGE-equivalent format checkers in
its Draft-04 dialect to preserve the exact accept boundary. No module depends on the FGE fork.

The 3.x validator reads Jackson 3 trees, while CEDAR's documents and every public API stay on Jackson
2. `Jackson3Trees` copies each document into Jackson 3 at the validator's boundary, node by node, so a
number keeps its type. A schema's copy is read as json-schema-validator 1.5.9 read the original, in
two respects. A `required` entry that is not a string is required by its Jackson 2 text. A subschema
that is not an object is the empty schema, except that `additionalProperties` keeps a boolean and
reads any other value as `false`. Stored templates hold a `_content` property whose schema is null,
and 3.x refuses to build such a schema at all. Report messages still begin with the instance
location, which 3.x no longer prefixes. `Jackson3TreesTest` holds each reading to the verdict 1.5.9
gave.

The **Jakarta EE 10 framework migration (Dropwizard 5) is complete.** `dropwizard-sundial` had no
Dropwizard 4 release and remains retired rather than forked: the worker's schedulers are plain
`Managed` poll loops. CORS uses Jetty's EE10 servlet package. No service accepts a multipart
upload, and `cedar-parent` manages no file-upload library.

Two compatibility settings are deliberate. CEDAR artifact identifiers are IRIs encoded into path
segments and can contain `%2F` and `%25`; Jetty 12 checks those ambiguities at the HTTP connector
and again in the EE10 servlet handler. `CedarMicroserviceApplication` permits
`AMBIGUOUS_PATH_SEPARATOR` and `AMBIGUOUS_PATH_ENCODING` in `UriCompliance` and enables the servlet
handler's ambiguous-URI decoding. A servlet guard rejects encoded percent signs outside the REST
servlet; a request filter admits them only within explicitly `@Encoded` path arguments before
resource dispatch. Static paths, automatically decoded arguments and the admin connector retain
strict percent handling. Other connector URI protections remain enabled. Class, children and
descendant reads preserve literal plus signs and percent escapes after one transport decode.
Hibernate 6.6's grouped JDBC metadata can otherwise match MariaDB system relations with the same name in another catalog, so the messaging
and database-logging bundles set `hibernate.default_catalog` to their configured application
databases. Messaging's physical `user` table is quoted, and its recipient/sender/user
find-or-create paths use one atomic `INSERT ... ON DUPLICATE KEY UPDATE` followed by the connection's
`LAST_INSERT_ID()`; this avoids the repeatable-read miss and concurrent gap-lock deadlock exposed by
the new Hibernate line.

## Auditing Production Artifacts Through REST

`ops/artifacts/cedar_artifact_rest_audit.py` is the read-only counterpart to the Mongo/tree patch tool. Its
default, intentionally short safety pass enumerates every template and element visible to an API key
through `/search-deep`, fetches the full artifacts through their typed resource-server GET endpoints,
and checks the stored documents against the hardened minting and compatibility rules. `--types all`
adds standalone fields, value constraints and instances. Use `--types value-constraint` to
inventory definitions alone. The summary counts field bindings separately under
`valueConstraintBindingsByType`. A binding never schedules a second GET for its definition. Its HTTP client implements
GET only. It never calls validation by POST, never saves a sampled artifact, and never writes to CEDAR.

Keep the key out of shell history and the process list:

```bash
export CEDAR_API_KEY=…
python3 ops/artifacts/cedar_artifact_rest_audit.py \
  --server https://resource.metadatacenter.org \
  --out production-schema-findings.jsonl
```

Use `--types all` for a full four-artifact-type run, or an explicit comma-separated subset such as
`--types template,element,instance`. The template/element default is the pass that detects stored
schema shapes capable of making CEE emit an instance the exact template then rejects.

The key may instead come from a one-line `--api-key-file`, or from a hidden prompt when the script is
run interactively. There is deliberately no `--api-key VALUE` argument. TLS verification is always
on; `--ca-file` adds a private CA, while `--allow-http` exists only for a loopback/local test server.
Redirects are refused so an authorization header cannot be forwarded to another origin.

The script reads the selected `/search-deep` totals, enumerates and deduplicates the selected IDs, and
then fetches the first artifact. Enumeration follows the continuation each page carries instead of
counting offsets, so one page is one request rather than one request plus everything in front of it,
and the whole pass reads a single snapshot of the search index. A server that predates continuations
answers the first page without one while reporting more rows than it returned; the script recognises
that and finishes the pass by offset. Either way the refs manifest and the summary record which ran,
under `paginationByType`. Each terminal checkpoint therefore reports `processed/total` against
the exact unique audit set, percentage, elapsed time and ETA, as well as both batch and cumulative
affected-artifact counts. The JSONL is streamed and flushed after every artifact,
and the adjacent `production-schema-findings-summary.json` is atomically checkpointed every **300
artifacts**. The adjacent `production-schema-findings-refs.jsonl` stores the exact enumerated refs and
an append-only completion record for every processed artifact. All three output files are owner-only,
and the streamed findings and refs paths refuse symlinks.
`--progress-every` changes the interval and `--limit` makes an explicitly labelled sample run. Ctrl-C
and request failures retain partial output. Resume the same audit without re-enumerating or truncating
findings by repeating the original arguments and adding `--resume`:

```bash
python3 ops/artifacts/cedar_artifact_rest_audit.py \
  --server https://resource.metadatacenter.org \
  --out production-schema-findings.jsonl \
  --resume
```

Resume validates the server, selected types, limit, ruleset and exact script SHA against the refs
header. An artifact is finished once its completion record says it was fetched, and resume skips
only those. One whose fetch failed is fetched again. One the run stopped inside, with its findings
written and its completion not, has those findings withdrawn and is audited again, so each artifact
is counted once. A record the stop cut in two, in either file, is dropped. Artifacts with no
findings are still resumable because their completion lives in the refs sidecar.
A complete run normally exits zero even when it finds defects; `--fail-on-findings` makes findings
exit 1, while an incomplete run exits 2.

Every summary carries an audit ruleset version, SHA-256 of the exact script that ran, and the source
revisions whose reader and server behavior the rules mirror. It also separates counts of finding rows
from counts of distinct affected artifacts by rule, risk and artifact type. This prevents a long run
started before a script update from being mistaken for output produced by the updated rules.

Findings say what an ordinary update will do rather than flattening every problem into “invalid”:

- `repair-on-save`: missing child property IRIs, child identifiers normal minting can replace,
  absent/null occurrence IDs in a context-bearing element, `@context.required` entries, blank
  unnamed draft attribute rows, missing attribute property IRIs and repository-minted orphan terms;
- `instance-save-rejected`: a checkbox, attribute-value or multiple-choice list deployment is
  object-shaped, so CEE's correctly emitted array cannot validate against the exact stored template;
- `save-rejected`: unusable root IDs, root/search-ID disagreement, missing or invalid `$schema`,
  populated unusable child property IRIs or occurrence identifiers, unusable `pav:derivedFrom`,
  reserved/colliding/duplicate attribute names, unrecognised child types, malformed multi-instance
  children, child IDs caught in the server's trim-before-test gap, null/non-string value IDs,
  missing instance/occurrence contexts and unusable `schema:isBasedOn`;
- `reader-blocking`: empty link or controlled-term IDs rejected by both JSON readers, and malformed URI
  values rejected by the strict Java reader; these are deliberately outside CEE's occurrence-only
  compatibility adapter;
- `manual-review`: field/element ID-prefix contradictions and existing non-absolute attribute
  mappings, plus relative link/controlled-term IDs. Current readers accept a relative URI reference,
  but it is not an absolute JSON-LD identifier and cannot be repaired without understanding its
  intended namespace;
- `audit-incomplete`: an instance's template could not be resolved, so template-aware occurrence and
  attribute-name checks could not be finished.

Template shapes are retained in reduced form and used to distinguish real attribute-value fields from
arbitrary string arrays. This is what makes the blank/reserved/collision/duplicate checks match
`CedarValidator` rather than guess. A structural occurrence walk runs as a fallback, so bad occurrence
IDs are still found when a template is unavailable.

**“Complete” is intentionally qualified as `COMPLETE_FOR_KEY`.** `/search-deep` and every typed GET
are permission-scoped, so the result covers all artifacts the key can enumerate and read, across all
versions and publication states. It does not prove that an underprivileged key saw the deployment, or
that Neo4j/search and Mongo have not drifted. A complete instance-wide claim still needs a privileged
key plus a store/graph parity check; the Mongo patch tool is the authoritative store-side inventory.
If totals change or pages overlap during the run, the REST audit marks itself partial rather than
claiming a stable snapshot. Against a server that serves continuations the enumeration itself reads
one snapshot, so artifacts created or deleted while it runs no longer move a later page onto rows an
earlier one already returned; a changed total is then a fact about the deployment rather than about
the walk.

## Keeping a Snapshot of Production

Each audit in this runbook reads production over the network, and each used to keep a cache of its
own shape. `ops/artifacts/cedar_snapshot.py` keeps one complete copy that any test can read offline: every
template, element, field, value constraint and instance the key can enumerate, each body exactly as the resource server
served it. A re-encoded copy would lose duplicated keys and the spelling of numbers, which are among
the defects these audits look for.

```bash
python3 ops/artifacts/cedar_snapshot.py download
python3 ops/artifacts/cedar_snapshot.py list
python3 ops/artifacts/cedar_snapshot.py verify
```

`download` uses the REST audit's GET-only client and its `/search-deep` enumeration, so a snapshot is
complete in the same qualified sense, for what the key can read. The key comes from `CEDAR_API_KEY`,
`--api-key-file` or `~/.cedar-admin-key`. Each body goes into a staging database as it arrives, so an
interrupted download continues with `--resume <staging directory>`. A read that gets no answer is
asked again in up to two further passes. A definite answer, such as the 404 for a row the search
index lists and the store no longer holds, is recorded once and kept in the index without a body.

Reads are handed back as they complete rather than in enumeration order. The REST audit's ordered
pool stops reading ahead while one read waits out its retries, and against production that held 24
workers to 25 reads a second; the unordered pool reads about 80 a second with the same workers. On
2026-10-24 enumeration took 46 minutes and reading 55, for 302,424 artifacts: 4,826 templates, 5,310
elements, 141,699 fields and 150,589 instances. Ten rows answered 404, and nothing stayed unread.

Snapshots live in `$CEDAR_HOME/.cedar/snapshots/production/`, readable only by their owner. Each run
leaves `<UTC time>.tar.zst` and a `<UTC time>.json` sidecar that records the counts, the archive's
digest and the tool's commit, and `latest.tar.zst` and `latest.json` link to the newest. The archive
is a tar stream compressed with zstd at level 19 and a 128 MiB window, the largest a decoder accepts
without being told to allow more, so a plain `zstd -d` opens it. The command skips a symbolic link
unless given `-f`, so decompress the dated archive rather than `latest.tar.zst`. The archive begins with `manifest.json` and
`index.jsonl`, which lists every enumerated artifact with its status, digest, ETag and member name,
and continues with one member per body. Instances are ordered by the template they are based on,
which places documents of one shape together. The 1.33 GB of bodies in the 2026-10-24 snapshot pack
into 70 MB in 45 seconds. Stronger settings were measured on the same archive and gain little: level 22
with a 2 GiB window saves a further 12% in seven times as long, and every reader then has to pass
`--long=31`; `xz -9e` saves 4%.

A test reads an archive as a stream, without extracting it:

```python
from cedar_snapshot import Snapshot
for entry, body in Snapshot.latest("production").artifacts(types={"instance"}):
    ...
```

Older four-type archives still stream and verify. The read audit reports
`snapshot.valueConstraintsEnumerated: false` for them. Only a capture that enumerated
`value-constraint` can establish that the key saw zero definitions. A new pack requires all five
enumerations. Resume a four-type staging directory with `download --resume` to add the fifth.

### Reading Every Artifact with Both Libraries

`ops/artifacts/cedar_snapshot_read_audit.py` asks `cedar-artifact-library` and `cedar-model-typescript-library`
to read every artifact in a snapshot, and asks `cedar-model-validation-library` to judge each one,
instances against the template they name. A refusal of an artifact the validator rejects is the
data's defect. A refusal of an artifact the validator accepts is a reader defect, and finding those
is the purpose of the audit.

```bash
python3 ops/artifacts/cedar_snapshot_read_audit.py \
  --java-classpath <cedar-artifact-library>/target/cedar-artifact-library-<version>-jar-with-dependencies.jar \
  --ts-library <cedar-model-typescript-library>/dist/index.js \
  --out "$CEDAR_HOME/.cedar/audits/<date>-snapshot-read" \
  --known <an earlier list of invalid artifacts, as JSONL>
```

Build the exact files supplied to this command immediately before auditing. `cedarcli build java`
refreshes the Java JAR; `npm run build` in `cedar-model-typescript-library` refreshes its root
`dist/index.js`. The frontend reactor builds isolated producer packages and does not establish that
this root bundle is current. Supply `--java-identity` and `--ts-identity` with the built commit or
working-tree identity; the report also hashes each input. A source checkout's HEAD alone cannot
identify an older compiled bundle beside it.

The 2026-12-02 recheck rebuilt Java `4dd32e90` and TypeScript `6069a77` and read all 302,441
artifacts in the 2026-11-16 production snapshot. Both readers accepted every validator-valid artifact,
all instance and schema validation verdicts agreed, and neither reader refused the other's YAML for
a validator-valid artifact. This includes the twelve templates previously reported as strict-reader
refusals. Their open contexts or missing-child requirements produce warnings, not refusals; do not
change stored templates merely to suppress those warnings. Evidence is retained under
`$CEDAR_HOME/.cedar/audits/remaining-fixes/current-snapshot/`. Whether a canonical rewrite preserves
every dependent instance remains a separate question.

Four Java bridges (`cedar_snapshot_read_bridge.java`) and four Node bridges
(`cedar_snapshot_read_bridge.cjs`) receive each body as served. The Java bridge parses it once with
`ArtifactSourceParser`, validates it, and reads it with `JsonArtifactReader`; templates reach it
ahead of the instances based on them. The Node bridge reads with the strict readers, and again with
the `FEBRUARY_2024` behavior whenever the strict readers refuse, because the embeddable editor opens
stored templates with that behavior. Each bridge also writes the artifact it read as YAML, full and
compact, and reads that back. The audit then hands each rendering to the other library's bridge to
read, and its `yamlParity` summary counts the results. A production snapshot takes under three
minutes. `records.jsonl` holds one verdict per artifact, and `summary.json` counts outcomes by type
and groups refusals and validation failures by cause, with quoted values masked.

The Node bridge also judges every template, element and field as stored with the library's
`SchemaArtifactValidator`, whose verdict the embeddable designer's Save follows. The summary's
`schemaValidationParity` holds that verdict to the Java validator's by artifact type, as
`validationParity` holds the instance verdicts, and `--fail-on-disagreement` fails the run on a
difference in either. On 2026-11-15 the validator gained Java's rules for child and attribute-value
field keys, versions and absolute IRIs. The pass over the 2026-10-25 snapshot then found all 4,825
templates, 5,309 elements and 141,695 fields in agreement, with records under
`$CEDAR_HOME/.cedar/audits/2026-11-15-snapshot-read-validators/`.

The 2026-10-24 pass, with both libraries at their develop heads (`c83ed4b` and `02aadf5`), found:

- Every element and field reads in both libraries and validates.
- The 3 templates damaged by the Decimal128 write defect are refused by both libraries. The Java
  reader refuses no other template.
- The strict TypeScript reader refuses 46 templates the validator accepts. Forty-two hold a nested
  element whose `@context` allows URI-valued entries although the element has no attribute-value
  child, a variation the library lists as known. Four leave their children out of `required`; they
  are the templates the child-presence repair left blocked. Under `FEBRUARY_2024` all 46 read.
- 36 instances are refused by one library or both. All of them are invalid, and all were on the
  2026-09-24 list of invalid instances.
- The validator rejects 2,681 instances, 562 of which were on that list. Most of the others fail the
  value rules `cedar-model-validation-library` gained in `dbe0da5`, released in 2.9.25: dates that
  are not `xsd:date`, IRI fields holding a literal, controlled-term labels without an IRI, and
  malformed decimals. Both libraries read them.

The 2026-10-25 pass ran on a snapshot taken after the repairs below, with the same libraries; the
TypeScript library's head had moved to `75a1346`, which changes neither its source nor its runtime
dependencies. The snapshot holds the same 302,424 artifacts. It found:

- Every element and field still reads in both libraries and validates.
- Four templates are invalid and refused by both libraries: the three the Decimal128 defect damaged
  and metaBUS-partial, damaged the same way by the notation round. The strict TypeScript reader still
  refuses the same 46 valid templates, and all of them read under `FEBRUARY_2024`.
- 1,471 instances are invalid, every one of them on the 2026-10-24 lists and none newly so. CEE opens
  all of them and shows each a blocking error, so their owners can correct and save them. Eighteen
  are still refused by one library or both.

The two libraries must agree on every instance's verdict, and on that pass they did not. The Java
validator accepted 9,120 instances that the TypeScript library's `InstanceValidator`, and so the
embeddable editor's Save, refused. The largest kind, 7,022 instances on 15 templates, held an
unfilled controlled-term value written as `{"rdfs:label": null}`, `{"rdfs:label": ""}` or a class
alone in `@type`. TypeScript refused those as an unrecognized value shape or as an IRI field without
`@id`.

TypeScript now judges an IRI field's value as Java does. A value without `@id` is unfilled, whatever
else it holds, and only a controlled term's label without the IRI of its term is refused. A link
field's label without an IRI is accepted, as Java accepts it. A key the field's closed schema does not
declare is refused, as JSON Schema refuses it, so `{"@value": null}` in an IRI field is now refused
where TypeScript had accepted it. The verdict fixture holds twenty probes for these shapes: ten
values, each judged in place of a controlled-term value and of a link value in two corpus cases.
The editor's Save follows the fix once the editor is built against the fixed library.

Measured again with that fix, Java accepted 2,100 instances that TypeScript refused, in four kinds. A
container's stored `required` omitted a field the instance left out, on 1,190 instances of 2
templates. A static field held `{}`, on 674 instances of 71 templates. An empty date or number had no
`@type` where its stored field requires only `@value`, on 180 instances of 34 templates. A container's
stored `additionalProperties` admitted a literal the template does not declare, on 98 instances of 14
templates.

Three of the four kinds come from the stored template, which states these facts differently from how
either library's model writes them, and neither model keeps them. `InstanceValidator.validate` and
`validateReport` therefore take the stored template document as an optional third argument. From it
they read which children a container requires, which further keys a container admits and which
properties a field's value must carry. CEE passes the JSON template its host hands over, and both
gates pass the stored body. A static field's slot is judged by its schema alone, which declares no
property, as Java judges it. The missing-property finding's message no longer renders as
`[object Object]`. Thirteen further probes cover these rules, each patching a corpus case's template
as well as its instance.

The model keeps a null `rdfs:label`, `skos:notation`, `skos:prefLabel` or `@language` as no value, and
both libraries' writers leave it out, as eleven probes confirm. The reader records which of them each
value held as null, and the validator judges the value as stored. A field that requires one is then
satisfied by a stored null and refused where the key is missing, as Java judges it.

After that round, four instances of two templates went the other way. Java refused them for their
`@context`, which TypeScript did not compare with the template's, and earlier refusals had hidden
them. Where the stored template is given, `InstanceValidator` now judges each container's `@context`
against its stored `@context` schema. A declared key must take a value the template admits, an
undeclared one must be admitted by `additionalProperties`, and every required key must be there. The
model keeps the child mappings as stored. The standard prefixes and term definitions are the
writer's, the same for every instance, and the reader records the stored ones on each container, so
those are judged as stored too, and a missing or misstated prefix is refused as Java refuses it. No
production template refuses the standard terms the writer gives an instance.

An attribute-value field's list holds attribute names alone, and an entry holding a value is
refused. Corpus case `cee-suite/046` lists `{"@value": null}` there, which Java refuses too.

CEE saves through `InstanceInflater` and the library's JSON writer. The write maps every child to the
template's property IRI, gives the root the standard terms and leaves out a null optional property,
so the save settles a missing or wrong child mapping and a missing prefix. CEE passes `asWritten`,
and its Save is held to the document that write produces, including any term the template does not
declare, which the write keeps. The gates leave the option unset and judge the stored document. The
corpus gate lists no open defect.

Corpus case `cee-suite/016`, which maps a field to a property IRI its template does not name, already
agreed before the check: its template requires a key that differs from its child's name only in
case, and the stored `required` is honoured. Four probes cover the check.

On the same snapshot the two libraries now agree on every one of the 150,585 instances both read,
and `--fail-on-disagreement` passes. Records are under
`$CEDAR_HOME/.cedar/audits/2026-10-25-validation-parity-context/`.

An editor's save leaves an instance's identity, its provenance and each element occurrence's `@id`
to the host and the server, which write them before validating, so `InstanceValidator` never asked
them of an instance. A stored document lacking them disagreed: Java refused an element occurrence
whose `@id` was absent or blank, and a root without its `@id`, template, name or provenance, and
TypeScript let them through. Production held none on its own, since every such instance had a
further fault both refused. `InstanceValidator` now takes `{ verbatim: true }` for a document judged
exactly as it stands, as a verbatim write stores it. Each container's own keys are then held to the
stored template: required ones must be there, and each must take a value the template admits. The
reader records them as stored, since the model keeps an absent identifier and a null one alike.

Each gate now judges the same document on both sides. The corpus gate gives Java each instance as
the server stores it from an editor's save, and records the identifiers and stamps that completion
adds. The spec judges the editor's instance in the default mode, and the completed document
verbatim. Twenty stored probes change the completed document, the shape only a verbatim write
stores, and are judged verbatim alone. The snapshot gate judges each stored body verbatim.

The timestamp probes found a fault in Java rather than TypeScript. The meta-schemas' `date-time`
format resolves a value leniently. It admits the 30th of February and `24:00:00`, which
`TimestampPolicy`, the Java model's reader and the TypeScript reader all refuse. The format also
refuses some values the model reads, such as a time without seconds. The Java validator now reads
every provenance timestamp the format admits with `TimestampPolicy`, so a stored timestamp must
satisfy both. `TimestampPolicy.matchesFormat` checks the format in TypeScript exactly as Java does.
The two libraries agreed on 145 edge cases and on all 281,810 distinct provenance timestamps in the
production snapshot, every one of which passes both, so no stored artifact changed verdict.
Judged verbatim, the two libraries agree on every one of the snapshot's 150,585 instances, and
`--fail-on-disagreement` passes. Records are under
`$CEDAR_HOME/.cedar/audits/2026-10-25-validation-parity-verbatim/`.

An instance's `@type`, at the root and on an element occurrence, and its `_annotations` are its own,
not the host's or the server's, so every save writes them as the instance holds them. TypeScript did
not judge either, and 22 probes showed ten disagreements. It also dropped `@type` on reading, so a
save through CEE would have removed it from the 2,147 production instances and 4,252 element
occurrences that state one. Java's model kept it, but its JSON renderer wrote neither. Both libraries
now keep and write it, one class as a string and several as a list. `InstanceValidator` holds `@type`
and `_annotations` to the stored template in every mode, as stored or as the writer writes them. Its
schema check gained `oneOf`, `items`, `minItems`, `uniqueItems` and `patternProperties`. Its `uri`
format is now Java's, `IdentifierPolicy.matchesUriFormat`: a relative reference passes, and an
identifier Java requires to be absolute is checked separately. A literal annotation is read as
Java's model reads it, `@value` before `@id`. On the production snapshot the two libraries still
agree on all 150,585 instances. Records are under
`$CEDAR_HOME/.cedar/audits/2026-10-25-validation-parity-types/`.

The template's annotation schema admits more than either model reads: a relative reference as an
annotation's `@id`, and a number, a boolean or null as a literal's `@value`. The `uri` format also
admits a relative reference as an instance's `@type`. The model is the rule. The Java validator now
refuses an annotation `@id` or a class that is not an absolute IRI, and a literal that is not a
string. Both libraries' readers refuse the same, and the TypeScript validator holds a model it did
not read to those rules too. Production holds none, so no stored artifact changed verdict. The
corpus gate has no open defect, and the snapshot still agrees on all 150,585 instances. Records are
under `$CEDAR_HOME/.cedar/audits/2026-10-25-validation-parity-absolute/`.

Neither library's YAML form carried an instance's `@type`, so a trip through YAML dropped it. Both
now write it under `instanceType`, the key a template uses for the classes its instances take: one
class as a string, several as a list, after the identifier, on the instance and on each element
occurrence. An occurrence's classes survive a compact document, and an occurrence stating classes
and nothing else is still written with `type: element-instance`. `instanceType` is reserved among
the instance YAML keys, so no attribute-value field may take it; no production artifact contains the
name. Shared-corpus case `instance-023` states classes on the instance and an element, and both
libraries render it byte for byte alike in JSON, YAML and compact YAML. Three verdict probes cover
an element occurrence's `@type`.

The four instances were invalid in both, and the form cannot edit an instance's `@context`, so their
owners could not clear the error themselves. They were repaired on 2026-10-25 in one write each, with
`drop-unused-instance-context`, `drop-shadowed-instance-context`, `complete-instance-context` and
`align-instance-context-iris` under `--allow-context-migration`. The chain dropped 24 undeclared
terms, added `skos` and `skos:notation` to each, and remapped five child terms to the property IRIs
their template now names. Two of the dropped terms were left by the unused-term rule alone: it judges
an element's `@context` before the nested elements whose same-named terms it then drops, and the
shadowed-term rule removes them. Every write was read back, the Java validator rechecks all four as
valid, their provenance stamps and graph dates are unchanged, and nothing outside their `@context`
blocks moved.

A literal value has no label, yet 2017 templates made text and number fields demand one: `rdfs:label`
sat among the keys every value must carry, which no writer produces. `complete-required-label` had
satisfied the demand in two production instances by stating the label as null. Both libraries' models
keep a null label as no label, so a save through the embeddable editor dropped all nine and the server
refused the result. Two rules undo both halves. `drop-literal-label-demand` takes `rdfs:label` out of
a literal field's `required` and leaves the property declared, as both libraries declare it.
`drop-null-literal-label` then removes a null label from a literal value whose field no longer demands
one, and leaves a label holding text alone. On 2026-10-25 the first rule loosened 115 field schemas in
15 templates and 9 elements, and the second removed the 9 null labels from the 2 instances, the only
instances any of those templates has. A field declaring both `@value` and `@id` was left as it stands.
Every write was read back and every artifact rechecks as valid. Provenance, version, status and
graph dates are unchanged. Each template and element differs from its pre-image only in `required`,
and each instance only in the null labels removed. Both instances now validate as the editor saves
them.

The same 2017 demand sat on IRI fields, where an unanswered value is `{}` and a label cannot be
asked of it. Both libraries write no `required` for an IRI field. `drop-iri-label-demand` removes an
IRI field's `required` where it demands `rdfs:label`, together with any `@id` demand beside it, which
would refuse `{}` as well. `drop-mixed-field-label-demand` takes only the label out of a field that
declares both `@value` and `@id`, since nothing says which shape such a field holds. On 2026-10-25
they removed the 32 label demands in 19 templates and 1 element: 28 IRI-field lists went altogether,
15 of them demanding `@id` too, and 4 mixed fields lost the label alone. All 20 were read back and
recheck as valid, each differs from its pre-image only in `required`, and their 12 instances
validate. Seven IRI fields in the same artifacts demanded `@id` alone, which also refuses `{}`, and
`canonicalise-iri-field-required` removed those lists the same day, from 4 templates and the element.
All 5 were read back, recheck as valid, and differ from their pre-images only in `required`; none of
the 4 templates has an instance.

Three instances of one template could not be opened at all. Inside an element each held a key named
`description`, a reserved instance property, holding an attribute-value list, and the TypeScript
reader refuses such a key. The key sat in two copies of a temporal-coverage element the template has
since replaced by `temporalCoverage - dataset`, whose property IRI and children differ, so nothing
shows a rename and no value could be moved. On 2026-10-25 two of the three were made valid in one
write each. `rename-instance-keys`, with a reviewed mapping to `null`, removed the two old elements
and an undeclared `variableMeasured/name`, eight entered values in each. `wrap-instance-occurrence`
and `unwrap-instance-occurrence` settled list shapes, `complete-instance` added the new element
empty, `restamp-declared-value-type` restated a plain date stored as `xsd:dateTime`, and
`align-instance-context-iris` remapped five or six child terms, under `--allow-context-migration`.
One of the two was written with `--replace-graph-provenance`, its graph date being ahead of its
document's. Both were read back, recheck as valid, keep their provenance stamps, and now open. The
third holds three filled occurrences of `funder`, which the template now declares once. The same
day the template, a draft, was made to let `funder` repeat again: `repeat-template-child`, under a
reviewed `--repeat-children` plan, wrapped the child's schema in a list with `minItems` 1, the form
the template's other repeating children take, and `wrap-instance-occurrence` put the single funder
of the two repaired instances in a list seconds later, since the new template refuses it otherwise.
All three were read back, recheck as valid, keep their stamps, and the instances still open. The
third instance was then written with the planned chain, its three funders kept, and with
`--replace-graph-provenance`, since its graph date was one second ahead of its document's. It was
read back, rechecks as valid, keeps its stamps, its graph now agrees with its document, and it
opens, so all three instances of the template are valid.

A template rebuilt in place can leave instances in a structure no rename reaches. The rebuild mints
new property IRIs, splits one old field into several and drops whole sections, so no key shows
where a value went. `apply-reviewed-instance-mapping` rebuilds such an instance in the template's
current structure, as a reviewed `--instance-mapping-plan` keyed by instance IRI places each value.
Each plan has this form:

```json
{"<instance IRI>": {"template": "<template IRI>",
  "moves": [{"from": "/Data/0/Derivation", "to": "/Dataset/Status"},
            {"from": "/Data/0/Size", "to": "/Dataset/Subject/Count", "write": {"@value": "12", "@type": "xsd:int"}}],
  "drop": ["/Person/Name"],
  "elements": [{"from": "/Data/0", "to": "/Dataset"}]}}
```

A `from` pointer names an entered value in the stored instance, and a `to` pointer names a field of
the rebuilt one. The plan must move or drop every entered value exactly once, or the transform
refuses. A value moves exactly as stored unless `write` gives the rewritten form its owner agreed,
and moves into a repeating field fill it in plan order. Each `elements` pair carries an old
occurrence's identifier to the one current occurrence that continues it, and every other occurrence
gets a fresh identifier. The invariant checks that each destination holds exactly its planned
values and that no other field holds anything. It also checks that carried identifiers match and
that every other identifier is fresh and new. With the values and identifiers set aside, the result
must be the template's empty structure, with the instance's identity, provenance, annotations and
standard `@context` terms unchanged. Because a plan can drop entered values, the rule applies only
under `--allow-value-deletion` with an explicit `--only-ids` scope.

On 2026-10-25 it was applied to the three instances of a template rebuilt in place, which kept 3 of
the 40 property IRIs those instances used. The reviewed plan moved 30 entered values, 3 by property
IRI and the rest by name and meaning, and carried 8 element identifiers in each instance. It dropped
32 values the user agreed to drop: 29 for which the current template has no field, a fractional
subject count its whole-number field cannot hold, and two placeholder words stored as links. One
instance was written with `--replace-graph-provenance`, since its graph date was one second ahead
of its document's. All three were read back, recheck as valid, keep their stamps, have graphs that
agree with their documents, and open and save in CEE. The plan, pre-images and records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-fair-workflows-mapping/`.

The same day five instances of two Project-Admin templates were written with
`normalize-instance-orcid-spacing`, `prefix-bare-orcid` and `complete-instance`. They held ORCIDs
pasted with a space or a line break, one principal investigator's bare iD, and populated element
entries with no `@id`, which `complete-instance` gave fresh identifiers. Four were written with
`--replace-graph-provenance`, since each graph date was one second ahead of its document's. All
five were read back, recheck as valid, keep their stamps, have graphs that agree with their
documents, and open and save in CEE. A sixth, on the Collection-Admin template, holds two IRIs
joined by "; " in three link fields and was left unwritten. The records and pre-images are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-orcid-and-entry-ids/`.

The Data Catalogs instance `94f400a2-4d26-480a-855d-0fa299a243cc` is left invalid by decision, for
its owner. Its first `datasetIdentifier` links to GENASIS with a second `#` inside the fragment,
where GENASIS keeps a project filter, so the link is not a valid IRI. No valid spelling shows the
same view: GENASIS answers the `%23` form with a 404 page, and the link without the project part
opens every project. On 2026-10-25 the user decided to keep the stored link rather than store the
unfiltered one, so no repair should rewrite it.

A GeoExposure instance held a resource URL with the end of a sentence pasted after it, from a
closing quotation mark on, and two links stored as `{"@id": ""}`. On 2026-10-25 it was written with
`cut-link-at-quotation-mark` and `drop-null-iri`, under `--allow-value-deletion`, after the user
read the text and agreed to the cut. The URL before the mark answers with HTTP 200. The graph date
was one second ahead of the document's, so the write used `--replace-graph-provenance`. It was read
back, rechecks as valid, keeps its stamps, its graph agrees with its document, and it opens and
saves in CEE. The record and pre-image are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-geoexposure-link/`.

A 2017 instance of the draft Gene Expression template could not be opened at all. The template was
edited in 2018 and its five children renamed, from `donorID` to `Donor Id` and the like, each
keeping its property IRI. On 2026-10-25 `rename-instance-keys`, with a reviewed `--mapping` taken
from those IRIs, moved the five values to their current names. `drop-null-iri` emptied the
unfilled term field, `drop-unused-instance-context` removed two terms naming children that no
longer exist, and `complete-instance-context` added `skos` and `skos:notation`. The graph already
agreed with the document, so no override was needed. The instance was read back, rechecks as
valid, keeps its stamps, and opens and saves in CEE. The mapping, record and pre-image are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-gene-expression-rename/`.

An instance of the Collection-Admin template held two IRIs joined by "; " in three link fields: two
ORCIDs in a project leader's entry, the same two among its custodians, and two RORs among its
owners. On 2026-10-25 `split-joined-links` gave the custodians and owners one entry each.
`choose-reviewed-joined-link` kept the leader's own iD, the one no other participant entry holds,
as the user chose. `normalize-instance-orcid-spacing` removed pasted spaces from six ORCIDs, and
`complete-instance` gave four participant entries the identifiers they lacked. The write ran under
`--allow-value-deletion`, and under `--replace-graph-provenance`, since the graph date was one
second ahead of the document's. The instance was read back, rechecks as valid, keeps its stamps,
its graph agrees with its document, and it opens and saves in CEE. The choice, record and pre-image
are under `$CEDAR_HOME/.cedar/repairs/2026-10-25-collection-admin-split/`.

Saving a template stored in an older shape can invalidate its instances although nothing was
edited, because the library writes the template as the current model renders it. Over the
2026-10-25 production snapshot, writing each of the 1,532 templates that have instances through the
strict TypeScript writer, as the designer does, would have invalidated 1,824 instances on 74
templates. On 2026-10-26, 1,731 of them were written with `complete-instance`,
`stamp-empty-value-type` and `drop-orphan-instance-context`. 1,222 gained the children the written
template requires, 142 gave their empty numeric or temporal values the declared datatype, and 368
lost a context term that names no child and that nothing in them uses. `plan_from_snapshot.py`
selected them, and a live dry run repeated its checks before the write. 25 graph dates were one
second ahead of their documents, with the same modifier, and those instances were written under
`--replace-graph-provenance`. Every instance was read back, rechecks as valid against its stored
template, and validates against the template as the library writes it. The remaining 93 need their
owners, as the roadmap's production-data item records. The plan, records and pre-images are
under `$CEDAR_HOME/.cedar/repairs/2026-10-25-resave-risk/`.

Of the 46 templates the strict TypeScript reader refused, 42 held a template's or element's
`@context` open to further IRIs without an attribute-value child, and one held an element closed
that has one. Both writers render the `@context` open exactly when the container has an
attribute-value child, and the strict reader compares against that rendering. `settle-context-openness`
sets each container's openness from its children, moving only between `false` and
`{"type": "string", "format": "uri"}`. Every instance of the 42 templates was validated against
each template before and after. 32 templates broke none of their instances, and were written with
their dates unchanged; the strict reader now reads them. The other 10 were held. Their root
`@context` and body are both open, and 61 of their instances, all valid, hold values under keys the
template no longer declares, mapped in the root `@context`. They are fields renamed or removed after
the instances were saved. 87 of the values sit under an old name whose property IRI a current field
still carries, with that field empty: the same property under a new name. The other 72 belong to
fields the template no longer has. Closing a template while its instances hold either would make
them invalid, so the 10 are left until those values are moved or their owners decide. Records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-context-openness/`.

On the user's word, 83 of the renamed values were then moved with `rename-instance-keys` and
`drop-unused-instance-context`. The rename table was built from the property IRIs and keeps a `/` in an
old name escaped as `~1`. The four under `name` in the email message template were left out, since an
instance also holds a value under its new name, `Name`. 41 instances were written with their dates
unchanged, every value intact under its current name. TGCOVID then held no old keys in any of its 998
instances, which all validated against the closed template, so it was closed. The other nine still
hold values under removed fields. CEE blocks saving those instances, which are valid, because it
does not recognise the undeclared keys, so the owners' decision on the removed fields is also what
lets them be saved in CEE. Records are under `$CEDAR_HOME/.cedar/repairs/2026-10-25-renamed-fields/`.

The other four the strict reader refused leave children out of `required`. Both writers list every
child an instance carries there, leaving out static and attribute-value fields, in `_ui.order`'s
order, and `complete-child-required` appends the missing names the same way. On all four its
candidate equals the template rendered by the Java library. On 2026-10-26 every instance of the four
was validated against each template before and after. Chemical Tool's 427 kept their verdicts, 425
valid and 2 invalid with no new error, so it was written with its dates unchanged, and the strict
reader now reads it. Cell, Expression and SWATH-DIA Experimental Specifications each have instances,
4, 14 and 3, already invalid for other reasons and lacking the children the closure would require.
Production refuses to store an invalid instance, so they cannot be completed first, and the three
templates wait for their owners. The nine open-context templates, rechecked the same day, still
break 64 instances. Records are under `$CEDAR_HOME/.cedar/repairs/2026-10-26-close-templates/`.

### Repairing Instance Values the 2.9.25 Rules Refuse

`cedar-model-validation-library` `dbe0da5` (release 2.9.25) added rules about the values an instance
holds, not only its shape, and 2,119 production instances that validated in September fail them. Most
of them break one rule, and most of those breaks have exactly one right answer. The repair tool gained
four transforms for them, and two existing ones learned a further case:

- `write-date-as-iso` writes a date field's spelling of a date as the ISO date it names: a date
  missing its zero padding, a date-time at midnight, a month written as a word, and a numeric date
  whose parts settle which is the day. Where they do not, as in 03/04/2019, `--date-orders` can name
  the order a template writes its dates in. The 2026-10-24 table admits a template only where at
  least five of its instances' dates are unambiguous and all of them agree.
- `restamp-declared-value-type` narrows a stated datatype to the declared one where the value already
  is one: a plain date stamped `xsd:dateTime`, a whole number stamped `xsd:decimal`.
- `write-link-as-iri` writes a link's bare ORCID, only when its check digit holds, and a bare DOI,
  `www.` address or e-mail address, as the IRI each names.
- `empty-placeholder-value` writes a listed placeholder word, such as "NA" or "unknown", as the empty
  value of a date, number or link field. "none" counts only in a date, since in a number it can mean
  zero.
- `empty-import-placeholders` empties, in the templates `--placeholder-templates` lists, every value
  a DataCite import left as the name of the location it read from, such as
  `data_attributes_relatedIdentifiers_0_resourceTypeGeneral`. The import wrote one wherever a record
  had no value, so the name says nothing about the dataset.
- `stamp-instance-value-type` now also stamps a value whose field names its datatype, where the
  validator demands a type although the schema does not list one as required, and
  `settle-instance-term-label` also settles a label stored without its IRI.

`ops/repairs/plan_from_snapshot.py` runs a chain against a snapshot rather than the deployment. A
candidate counts as finished only when it validates, reads in both libraries and keeps its provenance
exactly, and the planner writes the `--only-ids` list and `--from-records` file the apply run takes:

```bash
python3 ops/repairs/plan_from_snapshot.py --ids newly-invalid-ids.json \
  --repair write-link-as-iri,empty-placeholder-value,write-date-as-iso,restamp-declared-value-type,stamp-instance-value-type,complete-empty-literal \
  --date-orders date-orders.json --java-classpath <jar with dependencies> --ts-library <dist/index.js> --out plan/
python3 ops/repairs/cedar_artifact_repair.py --from-records plan/targets.jsonl --condition snapshot-plan \
  --only-ids plan/finished-ids.json --types instance --repair <the same chain> --date-orders date-orders.json --apply
```

On 2026-10-24 the plan finished 750 of the 2,119. The apply run's dry pass held 91 of them, whose graph
records a modification date under a minute later than the document's: a verbatim write copies the
document's date into the graph, so writing them would move the date Workspace shows. The other 659 were
written. Every one reads back identical to its candidate, keeps the modification date and modifier its
graph node and search-index entry held, validates, and reads in both libraries. Pre-images and records
are under `$CEDAR_HOME/.cedar/repairs/2026-10-24-value-spellings/`, and the owner sheets for what no
rule settles are in its `sheets/` folder.

The same day `empty-import-placeholders` emptied 11,440 such names in the 404 instances one November
2021 import wrote, under the same checks. All 404 kept their modification dates and now validate; the
records are under `$CEDAR_HOME/.cedar/repairs/2026-10-24-import-placeholders/`.

The 91 held instances were then written with `--replace-graph-provenance` on the user's decision. In
each, the graph's date moved back exactly one second to the document's, and the tool recorded the date
it replaced. A second snapshot taken that afternoon counts 1,527 invalid instances against the
morning's 2,681: exactly the morning's set without the 1,154 repaired, none of which still fails.

Of what remained, 33 instances break their template's JSON Schema in ways CEE's own validator does not
check, mostly an `@context` that maps names the template does not declare or lacks ones it requires.
CEE shows no problem with them, and a save from CEE writes only 7 of them in a valid form, so the server
would refuse the rest. The existing `drop-unused-instance-context`, `complete-instance-context` and
`complete-instance` repairs finished 14, with every value outside `@context` and every modification
date unchanged; records are under `$CEDAR_HOME/.cedar/repairs/2026-10-24-context-repairs/`. Two more
were written on the user's decision: one whose graph date moved back a second to the document's, and
one whose empty element needed `align-instance-context-iris`, which changes a property IRI and so what
the data means, and runs only with `--allow-context-migration`. One was left alone: its document
names its modifier in the legacy `repo.metadatacenter.net/users/` form, which a verbatim write would
copy into the graph.

The 34 instances left after that, 18 that CEE cannot open and 16 it does not flag, mostly follow an
earlier version of their template. Four narrow repairs were added for the shapes that have one answer.
`complete-required-label` states a null `rdfs:label` where a field requires the key and admits null.
`drop-null-iri` takes a null or empty `@id` out of an IRI field's value and keeps the class beside it.
`drop-null-instance-type` removes a root `@type` stated as null. `drop-unfilled-undeclared-keys` removes,
at every depth, a key its container does not declare that holds nothing anyone entered, together with
its mapping. With the existing repairs they finished 4 of the 34: 3 were written, and one is held for
a one-second date gap. A rule wrapping a single choice in the list a 2017 template's schema declares
was tried and dropped, because its result validates but the Java reader refuses a list there; that
template's schema is what needs repairing. The other 30 need owners: values under keys the template no
longer declares, more than one class as a value's type, annotation blocks carrying an identifier, and
property IRIs the template has since changed. Records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-24-legacy-shapes/`.

The user then decided that values under keys a template no longer declares should go, and that changed
property IRIs should be aligned. `drop-undeclared-keys` removes every undeclared key at every depth,
entered values included, and applies only with `--allow-value-deletion` and an explicit `--only-ids`
scope; `align-instance-context-iris` ran with `--allow-context-migration`. Together they finished 5 of
the remaining 31, all written with every other entered value kept under its field; for four of them,
on the user's decision, the graph date moved back one second to the document's. What still blocks the
rest is not theirs to settle: annotation
blocks carrying an identifier, values as strings where 2017 templates' schemas declare lists, a value
with two classes as its type, and a template whose `@context` requires a mapping for a child it no
longer has.

Two of those blockers were template defects, and the user asked for the templates to be repaired.
`type-choice-value-as-text` retypes a radio, list or checkbox field's `@value` from `["array", "null"]`,
the shape of 2016 and 2017, to the `["string", "null"]` that some 45,000 later choice fields and the
model use. Seven draft templates were retyped. "Work (with Activity)" stopped demanding an `@context`
mapping for a child it no longer has, through the existing `drop-noncanonical-context-demands`.
Before either was written, every instance of the eight templates was checked against the old and the
new template; none was valid before, so none could be broken. All eight kept their modification dates.
Their instances were then repaired: eight finished and were written, and four were held because their
documents name the modifier in the legacy `repo.metadatacenter.net/users/` form. The same two template
defects remained in templates nobody had asked about, and the user then asked for those too. The two
rules, run over every template and element in the snapshot, changed 506. Every one validated and read
in both libraries afterwards and none read worse than before. No instance of the 320 templates among
them went from valid to invalid: 48 were valid against both versions and 83 invalid against both. 465
were written with their modification dates unchanged; 41 were held, every one because its document
names the modifier in the legacy `repo.metadatacenter.net/users/` form. Records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-24-legacy-templates/`.

The user then decided that such modifier IRIs should take the current form. A verbatim write projects
only the modifier and the modification date from the document into the graph, never the creator, so
`restate-modifier-in-current-form` writes a document's `oslc:modifiedBy` as the
`https://metadatacenter.org/users/` IRI its graph node already holds for the same user, read from
`--modifier-forms`. The graph check now compares the graph with the document about to be written
rather than the stored one, so such an artifact agrees and is written. All 46 held artifacts, 5
instances and 41 templates and elements, were repaired with their dates, creators and graph modifiers
unchanged.

The user then asked for every remaining legacy user IRI to be restated. `restate-user-iris-in-current-form`
writes each `pav:createdBy` and `oslc:modifiedBy` in the current form, at the document's root and in
every element and field it embeds. 495 artifacts held 10,672 of them, naming 62 users, every one of
whom the graph already knew in the current form. No production script was needed: every graph node
already held its creator in the current form, and the 35 that held a legacy modifier took the current
one from the write, through `--replace-graph-provenance`, with their dates equal before and after. 441
artifacts were written with their document, graph and search-index dates unchanged. The other 54 are
instances that are invalid for other reasons, which the tool does not write; their legacy IRIs go with
whatever repair makes them valid. Records are under `$CEDAR_HOME/.cedar/repairs/2026-10-24-user-iris/`.

Six instances that CEE opened without complaint still failed the Java validator. For four of them the
template was at fault. Both libraries write a controlled-term field's value schema with
`skos:notation`, text or null, beside `@id` and `rdfs:label`; these 2018 templates name no notation,
so an instance carrying the code of the term it chose was refused. `allow-term-notation` declares the
notation in such fields. It only widens what a value may carry, and it was written to four templates,
one of them published, with their dates, versions and statuses unchanged; all four instances then
validated without a change of their own. Thousands more controlled-term fields across the corpus named
no notation, which matters only where an instance carries one. Both libraries' strict writers give every IRI field,
link and external identifier as well as controlled term, the same value schema with `skos:notation`.
`allow-iri-notation` declares it in any IRI field that lacks it, and on 2026-10-25 it was written to
2,440 artifacts, 977 templates, 833 elements and 630 fields, declaring it in 5,325 field schemas.
Every write was read back, every artifact rechecks as valid, and each differs from its pre-image only
in the notations declared, with stamps, version and status unchanged. Sixteen were held: twelve whose
graph dates differ from their documents', one element holding a fractional number, and the three
templates the Decimal128 defect had made invalid. The last four took the notation on 2026-10-26,
once release 2.9.29 was deployed. Records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-iri-notation/`. The twelve were written the same day
with `--replace-graph-provenance`: six graphs were one second ahead and six were behind, by 37
seconds to 88 days, one naming another modifier. Each graph now agrees with its document, and the
documents' stamps are unchanged. A first pass stopped after 1,292 writes
when a read-back timed out; the write it could not confirm had landed, and a second pass wrote the
remaining 1,148. The other two were instance defects, and
both were repaired. `state-creator-from-graph` wrote into one the `pav:createdBy` its graph node
records, read through `--creators`, rather than inferring a creator from the last modifier.
`drop-shadowed-instance-context` removed from the other a root `@context` mapping whose only use sits
inside an element that maps the same name in its own `@context`.

The user then asked for the notation to be declared across the corpus. 5,905 templates, elements and
fields held 21,574 controlled-term fields without it. Planned against the snapshot, every one of them
validated and read at least as well with the notation declared, and none of the 146,371 instances of
the changed templates went from valid to invalid. 5,765 were written, declaring the notation in 21,369
fields, with their document, graph and search-index dates unchanged. All of them validate, and both
libraries read them as before; the strict TypeScript reader still refuses the 38 among them that it
refused before. 136 were held because the graph's date differs from the document's. In 131 the graph is
one second later. In five draft elements it is earlier, by between 37 seconds and 88 days. The three
templates the Decimal128 defect damaged were left alone until release 2.9.29 was deployed, and took
the notation on 2026-10-26.

The one-second gap comes from an ordinary save, which reads the clock twice. `ProvenanceUtil` stamps
the document's `pav:lastUpdatedOn`, and `updateResourceById` in the workspace operations library
stamps the graph node a few milliseconds later, each to the whole second. A save that straddles a
second boundary leaves the graph one second ahead, as it did for about 2% of the artifacts here, and
the search index holds the graph's date. On the user's word the 131 were then written with
`--replace-graph-provenance`. In every one the graph's date moved back to the document's, the search
index followed it, and the modifier stayed the same in both.

The resource server now gives the graph the stamp the artifact server wrote rather than reading the
clock again. An ordinary update, a publication and a DOI annotation pass the stored document's
`oslc:modifiedBy` and `pav:lastUpdatedOn`, as a verbatim write already did. A create, a new draft, a
copy and a background clone pass its `pav:createdOn` and `pav:lastUpdatedOn` as an
`ArtifactCreationProvenance`. A document that states neither leaves the node to stamp its own.
Release 2.9.29 carries the fix, and production has run it since 2026-10-26. Nodes already a second
ahead stay so until their artifact is next written.

One write damaged a template. Releases 2.9.25 to 2.9.28 stored a fractional number as `Decimal128`
and served it back as `{"$numberDecimal": ...}`, as
[Numbers, timestamps and source parsing](#numbers-timestamps-and-source-parsing) describes, and
metaBUS-partial, a draft, holds two fractional `minValue` bounds. The read-back caught the difference
and stopped the run. The stored values were exact, so release 2.9.29, which carries the rendering
fix, serves the template correctly without a write. The repair tool holds every candidate
containing a fractional number, as `fractional-number-held`, unless `--allow-fractional-numbers` is
given. Production carries the fix, so the option is safe to give there. The hold protects a
deployment still running one of the four releases. One more element was held that way. Records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-24-term-notation-corpus/`.

Release 2.9.29 reached production on 2026-10-26. Afterwards the four damaged templates read in both
libraries and validate without a write. No `$numberDecimal` appears in any of the 466 artifacts
updated since 2.9.25, counting the verbatim repair writes that kept an older date. The held element
then took its notation, and the three templates damaged on 2026-10-21 took the notation both rounds
had held from them, each under `--allow-fractional-numbers`. Each write was read back, each artifact
validates and serves its bounds as plain numbers, and stamps, version and status are unchanged. The
sweep is under `$CEDAR_HOME/prod-validation-2026-10-21/decimal-sweep/`, the element's write is
`fractional-apply.jsonl` beside the corpus round's records, and the templates' writes are under
`$CEDAR_HOME/.cedar/repairs/2026-10-26-after-2.9.29/`.

Thirteen invalid instances could not be opened in CEE at all, and neither library read them. Seven
were saved in June and July 2024 with a DataCite DOI annotation. Until cedar-config-library `bea2911`
(2024-08-27), `LinkedDataUtil.addElementInstanceIds` took every object holding neither `@value` nor
`@id` for an element occurrence and minted an identifier into it, and `_annotations` is such an
object once a DOI annotation is attached. An annotation's value must be an object, so the stray `@id`
made each instance unreadable. `drop-minted-annotation-id` removes it. Production refuses an invalid
instance even on a verbatim PUT, with `invalidData`, and refuses a verbatim write that holds an
element occurrence with a null `@id`, with `verbatimWriteRefused`; an instance therefore becomes
openable only by becoming valid. Two of the seven did, with `restate-instance-literal` writing their
integers in text fields as the same numbers in text. Both were written on the user's word with
`--replace-graph-provenance`, since their graph dates were one second ahead, and CEE now opens them
with nothing to correct. The other eleven keep values only an owner can settle: dateTime fields
holding no dateTime, missing required properties, two `@type` classes on one value, a field holding
both a term and a text value, and values under keys their templates no longer declare. Records are
under `$CEDAR_HOME/.cedar/repairs/2026-10-25-cee-unopenable/`.

The user then had two of the eleven made valid by deleting what blocked them. Both instances predate
revisions of their templates. `drop-term-field-text` empties a term field holding only typed text,
and `drop-unlisted-term-class` takes out of a term value an `@type` naming a class its field's schema
does not list, where the schema does not require one. Each deletes something entered, so each runs
only under `--allow-value-deletion` with an explicit `--only-ids` scope, as `drop-undeclared-keys`
does. The MyFirstTemplate instance was written with its `@context` re-aligned under
`--allow-context-migration`. Its template's choice fields had already been retyped in the
legacy-template round. Both libraries read it, and CEE opens it but flags two shapes the library
accepts: an empty date with no `@type`, and an empty term field that still names a class. The
Migrant-Interviews instance, with `City` and the typed text removed, had its graph date one second
ahead, so it was written with `--replace-graph-provenance` on the user's word; CEE opens it with
nothing to correct. Records are under `$CEDAR_HOME/.cedar/repairs/2026-10-25-last-two-unopenable/`.

Four 2017 instances carried a list of two ontology classes as one value's `@type`. Early in 2017 a
template author could type a field with classes, and the editor stamped all of them into every value
it saved; the model now gives a value one `@type`, so both libraries and CEE refused the instances.
`drop-stamped-class-list` takes such a list out, leaving the value's term or text, and runs under
`--allow-value-deletion` like the other deletions. Two instances of New RDA Demonstration Data Source
Test were written with their dates unchanged, and CEE opens both; one still shows an empty term field
holding a class. A MyFirstTemplate instance was then written on the user's word with its `@context`
re-aligned under `--allow-context-migration`. CEE opens it with the same two flags as its sibling. The
fourth, on MyFirstTest, also held a date spelled other than as an ISO date. It was written once
`write-date-as-iso` had rewritten the date and `restamp-declared-value-type` had restated its datatype,
and CEE opens it with nothing to correct. A Citation instance whose only defects were the minted
identifier and absent fields validated with existing rules. Its graph date was one second ahead, so it
was written with `--replace-graph-provenance` on the user's word, and CEE opens it with nothing to
correct. Records are under `$CEDAR_HOME/.cedar/repairs/2026-10-25-stamped-classes/` and
`$CEDAR_HOME/.cedar/repairs/2026-10-25-two-more/`.

The last four needed a value chosen, and the user chose each. Three Citation instances held a bare
date in the template's `date` field, which is declared as a dateTime to the second.
`write-date-at-midnight` writes such a date as that day's midnight UTC, spelled with `Z` as the
template's other dated instances are. It assumes a time nobody entered, so it runs only under its own
`--allow-assumed-time` with an explicit `--only-ids` scope. All three were written, their `@context`
re-aligned and one graph date moved back one second, each on the user's word. CEE opens them and flags
only the optional dates left empty, which it expects to carry `@type` and the library does not. In the
FAIR-EuMon instance, `drop-text-beside-term` takes out a typed text standing beside a chosen term and
differing from its label, under `--allow-value-deletion`, and `encode-link-spaces` writes the spaces
inside a link's address as `%20`. Its graph date was one second ahead, so it was written with
`--replace-graph-provenance` on the user's word, and CEE opens it with nothing to correct. All thirteen
instances CEE could not open now validate and open. Records are under
`$CEDAR_HOME/.cedar/repairs/2026-10-25-last-four/`.

## Validating Every Stored Artifact with the Library

`ops/artifacts/cedar_artifact_validation_audit.py` answers two questions about a deployment in one read-only
pass. The first is whether each stored template, element, field and instance passes
`cedar-model-validation-library`, the gate nothing enters production without; an instance is
validated against the exact template its `schema:isBasedOn` names. The second is how many artifacts
carry one of the legacy shapes the [backend roadmap's production-data item](./BACKEND-ROADMAP.md)
lists. Those are shapes a valid artifact may still have, so every count is split by verdict. The
walk is the REST audit's: the script imports `cedar_artifact_rest_audit.py` for the GET-only client,
the `/search-deep` enumeration and its minting rules, so the two audits see the same artifact set.

Validation runs in one JVM. `ops/artifacts/bridges/cedar_validation_bridge.java` is launched in Java's source-file
mode on the classpath `cedar_validate.sh classpath` resolves, keeps a bounded cache of templates so
an instance can be checked against the template it names without the template being sent each time,
and answers one JSON line per request. It holds no validation logic of its own; every verdict is the
library's, and a JVM start per artifact would cost more than the network does. A verdict the library
cannot give, because it threw, is recorded as an `error` with the exception, and a bridge that stops
answering is killed and restarted, up to `--bridge-max-restarts` times. JDK 17 and a built library
are required; `cedar_validate.sh` finds both.

```bash
export CEDAR_API_KEY=…
python3 ops/artifacts/cedar_artifact_validation_audit.py \
  --server https://resource.metadatacenter.org \
  --out production-validation.jsonl
```

All four artifact types are the default; `--types template,element` narrows the pass and `--limit`
makes a labelled sample. `--fetch-workers` GETs run ahead of validation, four by default. The key
comes from `CEDAR_API_KEY`, a one-line `--api-key-file`, or a hidden prompt, and is never written.

`--recheck <file>` re-validates exactly the artifacts a JSONL names, and is how a repair is proved.
Both this audit and `repairs/cedar_artifact_repair.py` write one object per artifact carrying its type and
identifier, so a repair's own records are a valid target list. `--recheck-outcome repaired` narrows it
to the artifacts a run actually wrote, and the option is repeatable, since a defect is often cleared
across more than one run:

```bash
python3 ops/artifacts/cedar_artifact_validation_audit.py \
  --server https://resource.metadatacenter.org \
  --recheck cedar-artifact-repair.jsonl --recheck mint-chain.jsonl \
  --recheck-outcome repaired --out repair-verify.jsonl
```

The roadmap's bar for a data repair is that a repeated audit reports none of the condition it cleared.
That is what this answers, over the artifacts that were touched rather than the whole deployment, so
it takes minutes rather than the hours a full pass costs.

After a template has been repaired, `--template <id> --from-records <earlier records>` re-validates
that template and every instance the earlier run attributed to it, against the template as it is
stored now, without walking the search index again. `--limit` samples the instances. This is how
the verbatim repair of the NCBI BioSample template was checked: its 120,012 instances had failed
because a 2022 edit replaced the text field `age` with a numeric field `Age` under a new property
IRI, and a `PUT ?verbatim=true` of the template with that field restored made them valid again
while keeping the template's identifier, provenance and version. A verbatim write needs the
`artifactPrivilegedAdministrator` role; a user record created before that role existed does not
carry it until `cedarat userProfile-updateAll-updatePermissions` regenerates every user's roles and
permissions from the blueprint, so run that task after a release that adds a role.

The run reports progress every 200 artifacts or every minute, whichever comes first: processed
against the unique audit set, percentage, the verdict counts for the batch and cumulatively, how
many artifacts in the batch carry a condition, fetch errors, elapsed time and ETA. Each report also
rewrites `production-validation-summary.json` atomically, so the summary is current whenever the
run is looked at. Four files sit together, named from `--out`:

- `production-validation.jsonl`, one record per artifact: type, identifier, name, the verdict with
  every error message and location the library reported, the conditions found with their JSON
  Pointer paths, and the root `schema:schemaVersion`. Full artifacts are never written.
- `production-validation-summary.json`, the aggregate: verdicts by type, the validator's messages
  folded so like errors count together, the templates whose instances fail most, each condition's
  artifact count, occurrence count and split by verdict, the conditions grouped by roadmap topic,
  the model versions in use, and the inventory boundary.
- `production-validation-refs.jsonl`, the enumerated audit set, and `production-validation-java.log`,
  the JVM's stderr.

Ctrl-C and request failures keep what was written. Repeating the original arguments with `--resume`
reads the refs and the records, treats every fetched artifact as done, retries the ones whose fetch
failed, and rebuilds the summary from the records, so the counts after a resume are those of one
uninterrupted run. Bridge incidents are among them, read from the records they marked. A final record
the stop cut in two is dropped and its artifact validated again. The refs header pins the server, the types, the limit, the model version and the
exact script and bridge that started the run; a change to any of them needs a new run. A complete
run exits zero even when artifacts are invalid, `--fail-on-invalid` makes them exit 1, and an
incomplete run exits 2.

The conditions, by the roadmap paragraph each measures:

| Rule | What it counts |
| --- | --- |
| `inherently-multiple-child-object` | A checkbox, attribute-value or multiple-choice list deployed as an object rather than an array. |
| `title-not-canonical`, `title-not-canonical-nested` | A `title` that is not `"<schema:name> <kind> schema"`, at the root or in an embedded child. The value says whether the two differ only in letter case, which is what the legacy Template Designer produced. |
| `max-items-zero` | `maxItems: 0` on an array deployment, the Designer's spelling of unbounded. |
| `num-terms-zero` | `numTerms: 0` on an ontology or value-set constraint, an unmeasured count written as a quantity. |
| `stray-cardinality-keys` | `minItems` or `maxItems` on an object deployment, where nothing reads them. |
| `annotation-id-null`, `annotation-id-null-with-payload` | An annotation entry whose `@id` is an explicit null, alone or beside other payload. |
| `ui-order-missing-child`, `ui-order-orphan-entry`, `ui-order-duplicate-entry`, `ui-order-absent` | A child under `properties` missing from `_ui.order`, an order entry with no child, a repeated entry, and a container with children but no order list. |
| `ui-order-on-field` | A `_ui.order` on a field, standalone or embedded. A field has no children and the meta-schema forbids the key, so the validator refuses it. The legacy Field Designer added an empty one to every new standalone field until 2026-10-21. |
| `schema-version-absent`, `schema-version-stale`, `schema-version-unparsable`, and their `-nested` forms | The root's `schema:schemaVersion` against the version the libraries write, and the same for embedded children. The summary also lists every version in use, by type. |
| `static-field-required` | A static field named in `required`, `@context.required` or `@context.properties`, which describes an instance no editor will build, so no instance of that container can validate. |
| `standalone-field-requirement` | A field artifact whose own `_valueConstraints` says it is required or recommended. Whether a field is required or recommended is what a template or element says of its child, so a field on its own is neither, and both libraries' readers refuse one that says otherwise. The meta-schema requires every field to state `requiredValue`, which on its own is `false`. |
| `source-system-absent` | A controlled-term constraint entry with no `sourceSystem`; every entry counts, so the occurrence count is the size of the sweep. |
| `constraint-source-uri-legacy`, `constraint-iri-absent`, `constraint-acronym-underivable` | How far a stored value constraint has come towards the versioned shape: the legacy `sourceUri` it still carries, the canonical `iri` it lacks, and the entry that names its ontology only as free text, so no acronym can be derived and nothing can be looked up for it. Deriving the canonical IRI needs the terminology catalog, which the audit does not open, so absence is what is reported. |
| `temporal-type-absent`, `temporal-type-unsettled` | A temporal field that does not say what kind of temporal value it holds, which leaves a slot nobody can fill and which nothing refuses. The two are split by whether the field's own `_ui.temporalGranularity` settles the type: a day or coarser can only be a date, while below that only the stored values decide. |
| the REST audit's rules | Reported under their own names and risks, so the repair-on-save population is counted in the same run. |

An instance whose template the key cannot read is `skipped` as `template-unresolved`, and the
summary lists those templates with how many instances each strands. The inventory boundary is
reported rather than repaired: typed GETs that return 404 for a search row, duplicate search rows,
a search total that changed during the walk. As with the REST audit, `COMPLETE_FOR_KEY` means
complete for what this key can enumerate and read.

## Comparing Both Schema Libraries over the Full Stored Corpus

`ops/artifacts/cedar_schema_matrix_audit.py` caches every enumerated template, element and field, then
checks stored JSON → Java/TypeScript YAML → Java/TypeScript JSON in all four pairings.
It uses the GET-only REST client and the existing conversion bridges. The cache is a local
`corpus.sqlite`: compressed sources, per-artifact verdicts, and complete outputs for failures.
Do not commit this production evidence. It contains artifact content visible to the supplied key.

Run the three resumable stages from `$CEDAR_HOME` with a built Java classpath file and TypeScript
bundle. `--classpath` takes a **file**, unlike the older matrix script's inline classpath argument:

```bash
for stage in enumerate fetch convert; do
  python3 cedar-development/ops/artifacts/cedar_schema_matrix_audit.py \
    --directory .cedar/audits/schema-matrix-full \
    --classpath /path/to/classpath.txt \
    --ts-library cedar-model-typescript-library/dist/index.js \
    --key-file ~/.cedar-admin-key --stage "$stage" --workers 4 || break
done
```

Enumeration checkpoints complete artifact kinds and requires the enumerated count to match the
search total. Fetching resumes missing sources, including previous errors. Conversion resumes
missing results, copies the TypeScript bundle into the evidence directory and records its hash and
repository revisions. After changing a library, rerun conversion with `--reset-results` to recheck
all cached sources; fetching again is unnecessary. Each conversion worker owns its Java and Node
bridges, retries a failed bridge once, and records infrastructure failures separately. Batches keep
memory bounded. The three stages may overlap, but rerun fetching/conversion after enumeration
finishes: each invocation takes the pending IDs available at its start.

`summary.json` and `failures.json` are regenerated after conversion. A concordance pass requires
all four outputs, Java-validator validity, equal JSON content, equal generated JSON key order and
byte-identical YAML. **Every array retains its order**, including `required`; the older
`cedar_stored_json_matrix_audit.py` treats `required` as a set and is not this stricter gate.
The TypeScript bridge returns the writer's original JSON text for the order check: parsing and
re-stringifying it in JavaScript would move numeric field names to the front again.

Source validity, reader diagnostics and exact source equality remain separate measurements.
Converter agreement is not proof that every stored detail survives model normalization. Coverage
is the key's search-visible corpus, and an indexed artifact returning 404 remains an unresolved
inventory entry, not a successful conversion.

The fresh 2026-09-25 rerun rebuilt the current Java model, validation and artifact libraries and
TypeScript bundle, then froze their runtimes for the audit. It enumerated 151,835 schemas and
re-read 151,829 successfully. Every readable source validates, and all four conversions produce
valid, equal JSON with identical generated key order and byte-identical Java/TypeScript YAML.
The 48 remaining source-reader diagnostic IDs exactly match the reviewed residual set: 44
instance-context additional-property cases and four child-required cases. The same six indexed
artifacts still return 404 after retry. One newly indexed template also passes; no new diagnostic
or conversion failure was found. This was GET-only and did not audit or modify instances.

Evidence, fresh sources, runtime revisions and hashes, and final retry results are under
`$CEDAR_HOME/.cedar/audits/2026-09-25-schema-matrix-rerun/`. Only 139 generated documents match
stored JSON content including array order exactly (ignoring object key order); the rest undergo
model normalization. Converter concordance therefore does not settle source-preservation review.

### Repairing missing child property IRIs

`ops/repairs/property_iris.py` supplies pure planning and invariant checks for ordinary child
fields and elements. Inspect every existing instance occurrence, reuse a consistent existing
IRI, and otherwise mint `https://schema.metadatacenter.org/properties/<UUID>`, as
`LinkedDataUtil.addChildPropertyIris` does. Conflicting existing identities stop the plan.
Static fields and attribute-value groups do not require fixed child mappings; actual dynamic
attributes carry their IRIs in the instance context. An explicitly supplied group mapping is
preserved, and a malformed explicit declaration still produces a reader diagnostic.

Validate the complete candidate schemas and dependent instances before writing. Add optional
schema mapping definitions first, so both old and repaired instances validate; patch instance
contexts next; require the new mappings only after every instance passes. Use strong ETags,
retain preimages for each phase, compare exact GET read-backs, and prove entered values unchanged.
Recheck the dependent-instance index before starting and before making the mappings required.

The 2026-09-25 production audit enumerated 10,141 containers and read 10,139; two known indexed
404s remain. Its 112 affected schemas (72 templates, 40 elements) now carry 1,615 generated
property IRIs. All 893 dependent instances validate; 890 needed matching context additions.
The 245-schema conversion recheck, including 133 schemas with only attribute-group diagnostics,
passes all four paths with identical generated JSON order and byte-identical YAML. Evidence and
phase-specific backups are under `$CEDAR_HOME/.cedar/repairs/2026-09-25-property-iris/`.

### Repairing missing child presence requirements

`ops/repairs/child_required.py` plans additive repairs to template and element `required` arrays.
Use the Java JSON → YAML → JSON rendering of each freshly fetched schema as the reference;
append only missing declared child names that Java requires. Preserve existing array order and
all other schema declarations. Embedded elements are traversed independently of their standalone
artifacts because stored templates contain copies.

Enumerate and fetch every dependent instance before tightening a template. Complete absent required
children with the established empty shapes, including minimum repeated occurrences and empty
nested elements; add corresponding context mappings without replacing existing predicates.
Do not change populated values, existing empty values, array lengths or malformed occurrences.
Validate every complete candidate against both the old and proposed template. If any dependent
instance still fails, leave that template and its instances outside the write set.

Write the instance additions first, retaining preimages and using strong ETags with exact GET
readback. Recheck all dependents and the index before writing the stricter schema. A partial run
leaves additional empty structures valid under the old schema; resume only when stored fingerprints
match the reviewed originals or candidates. Re-read schemas and rerun all four conversion paths,
checking generated JSON content and key order separately from byte-identical YAML. The planner
and its independent invariants are covered by `test_child_required.py` in the repair suite.

The 2026-09-25 run checked 528 schemas and 7,010 dependent instances. It repaired 524 schemas
(111 templates, 413 elements) and added empty structures to 4,721 instances; all 5,667 instances
under repaired templates validate. Four templates remain blocked by 24 invalid instances.
All 528 reviewed schema bodies pass the four conversion paths, generated JSON content/order and
YAML byte equality. Plans, preimages, write receipts and the production-verified matrix are under
`$CEDAR_HOME/.cedar/repairs/2026-09-25-child-required/`.

### Stored JSON instance matrix smoke

`ops/artifacts/cedar_instance_matrix_smoke.py` runs a bounded GET-only instance sample through Java and
TypeScript YAML writers and all four JSON reader pairings. Pass `--directory` (a new ignored
local evidence directory), `--classpath` (a classpath file), `--library` (a built TypeScript
bundle), `--java` (Java 17), and optionally `--limit` (default 100). Use `--sources` with a
previous evidence directory to replay its saved instances and templates without HTTP. It samples the first readable
search results, not a random or representative production population. It retains source JSON,
templates, both YAML documents, every JSON result, reader diagnostics and validation findings.

Compare generated JSON content, generated object order and exact YAML bytes separately. Raw
instance YAML conversions omit context and empty structures; their uncompleted JSON validation
is not a repository-write verdict. The audit also completes each result against its fetched
template using Java's `InstanceInflater` and the repository's element-ID completion rule in
memory, then validates it. This tests canonical Java completion for all lanes, not TypeScript's
inflater, and never writes production artifacts.

The shared conservative YAML mapping-key policy leaves a key plain only if it starts with an
ASCII letter or underscore, continues with ASCII letters, digits, underscores, hyphens or
spaces, and does not end in a space. Case-insensitive `y`, `yes`, `n`, `no`, `true`, `false`,
`on`, `off` and `null` are quoted. Every other key is double-quoted and escaped. This policy
applies to all YAML mapping keys, including extension metadata keys; it does not change string
value policy. Java and TypeScript carry identical `yaml-key-quoting.json` test cases and check
both quote decisions and key preservation. TypeScript also checks YAML 1.1 and 1.2 readers.

Use `--random-seed` with `--limit` to sample search-index positions and retain the exact selection
for replay. Sampling is by instance, so a large template family can dominate the sample.
`selected-ids.json` identifies the selected instances separately from spare candidates; sources are
saved under `fetched-sources/`. The runner reserves spare candidates, reports fetch progress and
refuses an undersized sample rather than treating unread candidates as successful conversions.

The September 2026 sample/replay sequence is superseded by the full matrix below and the
[snapshot reader and verdict gate](#reading-every-artifact-with-both-libraries). Its final
1,000-instance replay is retained in
`.cedar/audits/2026-09-25-instance-random-1000-label-confirmation/`; the 10,000-instance notation/order
replay is in `.cedar/audits/2026-09-25-instance-random-10000-notation-order-fixed/`. These are dated
regression evidence, not current production counts. Use a snapshot for routine offline library
regression; a fresh REST audit is for checking what the deployment currently serves.

### Full production instance matrix

`ops/artifacts/cedar_instance_matrix_full.py` audits every key-visible production instance through stored
JSON → Java/TS YAML → Java/TS JSON, with source validation and Java template completion in all
four lanes. It is GET-only. `--directory`, `--classpath` (a file containing the Java classpath),
`--library` (the frozen TS bundle), and `--java` identify the run and runtimes; `--resume` reuses
cached inventory pages, compressed source snapshots, templates, and completed records. It uses
eight concurrent reads, delivers ready reads without waiting for an earlier slow read, and retries
unread instances and failed template fetches at the end. Reconcile `records.jsonl` by the latest
record per artifact ID because retry verdicts are appended. An indexed total changing between
pages or incomplete enumeration stops the run instead of claiming full coverage.

Keep JSON content, generated key order, YAML bytes, source validity and completed-write validity
as separate verdicts. Agreement between libraries does not prove preservation of every stored
value: contexts and unset fields require completion. This read-only audit does not exercise the
production write endpoint or its DOI guard.

`REPORT.md` maps categories to affected instances; `issue-categories.json` groups their IDs,
`findings.json` retains invalid sources and pipeline/completion findings, and `unread.json` holds
persistent read failures. Reconcile indexed 404s against the stores instead of counting them as
converted. Already-invalid sources without parity discrepancies are a separate data-repair concern.

The September 25 full census and frozen runtimes are retained in
`.cedar/audits/2026-09-25-instance-full-matrix-current/` and
`.cedar/audits/2026-09-25-instance-full-runtime/`. Subsequent targeted replays are in
`.cedar/audits/2026-09-25-instance-four-repairs-confirmation/` and
`.cedar/audits/2026-09-25-instance-strict-shapes-replay/`. They supersede the initial discrepancy
counts but are not fresh full censuses. Later snapshot checks are documented under
[Reading Every Artifact with Both Libraries](#reading-every-artifact-with-both-libraries);
remaining source-review work belongs in [BACKEND-ROADMAP.md](BACKEND-ROADMAP.md).

`ops/repairs/repair_instance_values.py` plans schema-checked source corrections and applies only
fully valid, Java-readable candidates. It checks unchanged source/template bodies, uses conditional
verbatim writes, saves originals, and validates exact readbacks. Its pure transform and invariant
live in `instance_values.py`. Retained plans are in `.cedar/repairs/2026-09-25-instance-values/`;
repaired-source conversion evidence is in
`.cedar/audits/2026-09-25-instance-values-repaired-confirmation/`. Recheck candidates against their
current templates before applying a plan; do not remove conflicting populated values to make a
conversion pass.

### Repairing instance-context additional-property declarations

`ops/repairs/context_additional.py` compares stored schema declarations with Java's JSON → YAML →
JSON output. At each template or element container, `properties.@context.additionalProperties`
must be `{"type":"string","format":"uri"}` when that container directly declares an
attribute-value field, otherwise `false`. Descendant containers follow their own children.
The invariant permits only replacement between these two shapes at this exact schema location;
it preserves the schema-owned `@context`, outer `additionalProperties`, field constraints,
required arrays and all instance data.

For tightening or mixed changes, require every dependent instance to validate unchanged against
the candidate. Keep templates with any failing dependent instance out of that write set; extra
context mappings must not be deleted merely to make a narrower rule pass. A separately proven
pure relaxation (`false` → the URI rule everywhere changed) cannot invalidate a previously valid
instance and may proceed despite recorded, unrelated pre-existing instance errors. The complete
schema candidate must validate in either case. Record existing instance failures separately.

Re-fetch dependents and verify their fingerprints and index membership before the schema write.
Use strong ETags, preimages and exact GET readback. No instance write is part of this repair.
Verify the stored schema bodies against a four-path Java/TypeScript matrix with generated JSON
content/order and byte-identical YAML checks. Tests are in `test_context_additional.py`.

The 2026-09-25 run reviewed 709 schemas and 3,294 dependent instances. It repaired 663 schemas
(404 templates, 259 elements), changing 906 declarations without any instance writes. Among
611 dependents of repaired templates, 593 validate; 18 retain unrelated pre-existing errors under
four pure relaxations. Two formerly invalid instances now validate without data edits. All 709
reviewed schema bodies pass the four-path matrix and match fresh production reads. Plans,
preimages, receipts and verification evidence are retained under
`$CEDAR_HOME/.cedar/repairs/2026-09-25-context-additional/`.

The follow-up three-case cleanup used the existing `drop_empty_undeclared_keys` and
`drop_unused_instance_context` transforms with an exact name allowlist. It removed two null-only
undeclared fields with their mappings and two unused mappings from a third instance. All three
instances validate; their 39 template dependents were checked. CEDAR Template and Enhanced Gene
Expression Template 3 could then take canonical context rules. The `test2` instance was cleaned,
but its template remains unchanged because three other instances contain populated extra fields.
Preimages, receipts, readback validation and the three-schema conversion matrix are under
`$CEDAR_HOME/.cedar/repairs/2026-09-25-empty-context-cases/`.

### Namespace-bound schema metadata

Both model libraries retain custom namespace prefixes from a schema's own `@context` and the
schema-root properties qualified by those prefixes. For example, `openminds:schemaVersion`
uses the schema's `openminds` prefix. These are schema metadata, separate from
`properties.@context`, which constrains an instance's context.

In YAML, the same metadata has an explicit block on its template, element or field:

```yaml
extensions:
  prefixes:
    openminds: "https://openminds.om-i.org/vocab/"
  properties:
    openminds:schemaVersion: "latest"
```

Java and TypeScript expose `SchemaExtensions` on schema models and their builders. Full and
compact YAML retain this block; JSON writers restore the prefixes and qualified root properties.
Extension properties must bind to a custom prefix; reserved CEDAR namespaces cannot be overridden.
The prefix and property names are sorted. Nested metadata objects put JSON integer-index keys first,
then other keys in lexical order; arrays retain their order. Opaque extension values retain JSON
null, empty objects and empty arrays. CEDAR's own YAML properties keep their existing omission rules.

The focused 2026-09-25 check uses cached production bodies for all 64 affected schemas:
71 namespace mappings and 201 metadata properties survive all four conversion paths, both full
and compact (512 conversions), with equal JSON content/key order and byte-identical YAML.
Evidence is under `$CEDAR_HOME/.cedar/repairs/2026-09-25-schema-extensions/`.
This check does not establish preservation of unrelated source properties.

## Round-Tripping Every Instance Through YAML

`ops/artifacts/cedar_instance_roundtrip_audit.py` asks three questions about every template instance a key
can read, and it is the instance counterpart of the schema-artifact conversion audit. Can the
library read the YAML the deployment serves, and does it write that document back unchanged? Does
the instance survive a trip through YAML — JSON to the model, out as YAML, back to the model, out
as JSON again — with nothing lost? And would a YAML write of it be stored? Its HTTP client
implements GET only, and it never writes an artifact.

The first two disagree whenever a deployment lags the library. The first answers for whichever jar
production is running; the second for the library as it stands. The third is the one that matters
operationally, and it is not the second.

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
python3 ops/artifacts/cedar_instance_roundtrip_audit.py \
  --classpath "$CEDAR_HOME/cedar-artifact-library/target/classes:$(cat classpath.txt)" \
  --records instance-roundtrip.jsonl
```

One JVM, `ops/artifacts/bridges/cedar_instance_roundtrip_bridge.java`, stays up for the whole pass, launched in
Java's source-file mode so nothing is compiled ahead of time. Build the artifact library and write
its dependency classpath first with `mvn -o dependency:build-classpath`. The bridge sustains
several thousand documents a second, so the pass is bound by reading, not by conversion.

**YAML is lossy on purpose, and the run has to say so.** It carries no JSON-LD context and no field
that holds nothing, and the server completes both against the template when a YAML instance is
written. A comparison that counted those would report every instance as broken. The bridge
therefore classifies each difference and sets aside the benign ones — a context term, a field
holding nothing, an element whose every descendant field holds nothing — counting them without
reporting them. What remains is content the round trip lost, reported with its path and a named
kind.

The run streams one record per instance, including a `"clean": true` record for an instance with
nothing to say, which is what `--resume` reads back to know what is done. Each record names what it
counted, so the summary after a resume covers every recorded instance, as one uninterrupted run's
would. The refs file names the server it enumerated, and a resume against another one is refused. `--limit` makes a sample
run, `--page-size` and `--fetch-workers` tune the walk, and `--timeout` bounds one read.

### Would a YAML Write Be Stored?

The third question is the useful one, and asking it needs the template. A template-free trip loses
everything the template restores, so it reports as damaged an instance the deployment would write
back perfectly: of one whole-corpus run's 607 instances said to lose content, most lost nothing a
write would put back.

So the run performs the sequence the resource server performs. Render the YAML a client would send,
read it back, complete it against its template with `InstanceInflater`, mint the element-instance
identifiers the repository mints, and validate with `cedar-model-validation-library`. Every step
belongs there. Omitting the minting step alone made each element the YAML elided look like a null
identifier and produced refusals the server would never issue — `TemplateInstancesResource` calls
`setProvenanceAndId` before `validateArtifact`, and `LinkedDataUtil` treats a null `@id` on
anything carrying `@context` as an identifier to mint, so `@id: null` is the correct wire form
rather than a defect.

**Whether the deployment holds the stored document as valid is settled first**, because that is
what any later outcome means. Refusing or failing on an instance that is already invalid against
its own template is correct behaviour. Doing either to one the deployment holds as valid is this
path's defect. The tally separates them, and only the second kind reaches the summary's list of
reasons a write would be refused.

Over the oldest two thousand instances, the worst region of the corpus, that separation gives:

```
1773  write-path-accepted
 142  refused, and the stored instance was already invalid
  35  failed to complete, stored already invalid
  18  failed to read, stored already invalid
  33  accepted although stored invalid   (the write path repairs these)
  19  failed to read, though stored valid
   7  refused, though stored valid
   1  failed to complete, though stored valid
```

Twenty-seven of two thousand are this path's own defects. Counting the correct refusals alongside
them, as an earlier pass did, overstates the problem by a factor of seven.

Each distinct template is read once and a template that cannot be read is remembered as such, so
the walk costs one extra read per template rather than per instance. `--no-write-path` skips the
question and the template reads with it.

### A Failed Read Is Not a Finding

A small share of reads fail as a transport error rather than an HTTP response: a socket timeout, or
a name lookup that does not answer. Measured against production, 208 of 301,158 reads (0.069%), and
0.126% under deliberate sustained load. Every one served when asked again. These observations
establish intermittent read failures, not their cause. Enumeration-order buckets do not establish
their distribution in time, and a successful repeat does not rule out intermittent service failure.

The audit therefore re-reads everything that failed, one at a time, at the end of a run. Only the
failures that survive are counted; the transient ones are reported as `unserved-transient` and the
survivors are written to an adjacent `-persistent.json` with both verdicts. `--no-verify` skips
that pass, and then a failure is whatever the first ask returned, which overstates breakage — 43%
of one whole-corpus run's failures were noise.

Two rules hold whatever tool is used against these endpoints. **Do not classify a first-pass read
failure as a stored-artifact defect without verification.** Retain it as a reliability observation
even if a later attempt succeeds. **Distinguish a transport error from an HTTP status**: the 208
failures above had no status, while the observed stored-data rejections returned a 500 naming the
defect. HTTP failures can also be transient; a transport failure while reading a response body can
occur after a status has arrived.

### Diagnosing Intermittent Resource Reads

For a controlled comparison, use the same known-readable artifact identifiers, JSON/YAML
sequence and maximum request-start rate for fresh HTTPS connections and persistent connections.
Keep runs bounded, validate TLS, and record failures without retrying them away. Capture UTC,
connection reuse, local and remote addresses, status if received, and separate DNS, TCP, TLS,
response-header and body durations. Keep API keys, permission-scoped identifiers and raw output
outside Git. The one-off probe used for the investigation below is not maintained in this repository.

Correlate UTC/request ID with **the deployed** nginx and resource logs. Repository staging
configuration puts proxy logs under `$CEDAR_HOME/log/server-resource/nginx-{access,error}.log`,
but does not prove production uses those paths or logs request IDs. Its combined access format
does not include upstream timing. Inspect the active configuration before choosing logs; absence
from an access log written on completion does not prove a connection never arrived. If extra
logging is needed, capture incoming request ID, status, request time, upstream address/status,
and upstream connect/header/response times without Authorization headers or bodies. TCP/TLS
failures may require connection-level evidence at the edge and client, not an application log.
No HTTP request ID reaches the server when TCP/TLS fails; use UTC and connection tuples instead,
allowing for a NAT device rewriting the client's local source port.

DNS failure points to resolution; TCP/TLS failure localizes the fault before application HTTP
handling but does not distinguish the client, network, or accepting endpoint. Header/body delays
need proxy and application correlation. Keep-alive improving reliability narrows the issue toward
connection churn but does not by itself prove the cause. At the original 0.069% rate, zero failures
in 3,000 independent requests has about a 13% probability, so short clean runs do not establish a
healthy path. Compare rates at matched traffic levels and from a second host before changing
service pools, resolver configuration, or proxy limits.

**2026-09-21 investigation.** A rate-capped probe from the audit workstation over 100 previously
clean instances reproduced failures before HTTP was sent. With 64 workers, a cap of 100 starts/s,
fresh connections and a 10-second socket timeout, 4,611 attempts yielded 4,589 HTTP 200 responses,
21 TLS-handshake timeouts and one TCP-connect timeout. The automatic stop triggered at ten
observed transport failures; already running requests brought the final count to 22. DNS completed
in milliseconds. Twenty TLS failures started between 16:45:59.734 and 16:45:59.958 UTC, so this
sample contains a burst that enumeration buckets would conceal. All 13 affected instances then
served both representations sequentially: 26/26 HTTP 200, using a 60-second timeout.

A separate keep-alive run with the same 64 workers, 100 starts/s cap, 10-second timeout and sample
completed 5,000/5,000 HTTP 200 reads; 4,936 actually reused a connection. Median/p95 latency was
42.7/75.4 ms, versus 139.1/213.5 ms for the fresh-connection run. This supports connection reuse
as a mitigation candidate, but the sequential runs do not prove that reuse alone explains the
difference or that the original audit's failures all share this cause.

These failures precede artifact handling but do not yet distinguish the workstation, its network
path, or the TLS-terminating endpoint. The shorter timeout also means this failure rate cannot be
equated with the original audit's rate. Earlier probes at caps of 10 and 40 starts/s completed
800 and 10,000 requests with no failures; those preliminary probes omitted the standard client's
TCP_NODELAY setting, so their latency comparisons are not the final baseline. The corrected probe
matched that setting and recorded its source hash. Raw evidence, preserved original sweep files,
checksums, probe provenance and the exact failed timestamps are retained locally under
`$CEDAR_HOME/.cedar/diagnostics/resource-transport-2026-09-21/`, outside Git.

Read-only production inspection then matched all 20,415 successful first-session reads to nginx
HTTP 200 access records. The resource error log had no writes during the failure window; the
root-owned global error log was not readable by the inspecting account. The configuration on disk
has six running workers, `worker_connections 1024`, `worker_rlimit_nofile 1024`,
`keepalive_requests 100` and `keepalive_timeout 65s`. The 100-request connection lifetime explains
observed reconnects in the persistent lane; it does not establish a fault.

The workstation's route changed from its ordinary network to a tunnel before host inspection.
The first TCP monitor filtered the old client address and therefore could not observe the new
connections. A first tunnel-path run served 3,000/3,000 fresh-connection reads; 800 concurrent
server-loopback HTTPS GETs to `/`, with normal SNI/certificate verification, also passed. Loopback
TLS median/p95/max was 14.5/30.3/62.1 ms. These are controls, not proof of absence of a rare fault.

With the corrected source-address filter, another 2,000 tunnel-path reads produced seven TLS
timeouts. Each followed a roughly 3–4 second TCP connection establishment. Of their seven source
ports, five matched server TCP connections that remained established with only two received
segments and no reported payload bytes throughout the observed stall; another appeared briefly
with 1,332 received bytes, and one was not sampled. This observation is below the application layer:
the server was not receiving a complete TLS exchange on those sockets. During the monitor,
host-wide `ListenOverflows`, `ListenDrops`, `TCPBacklogDrop` and `SyncookiesSent` did not increase;
retransmission counters did increase, but are not specific to these flows. Thus the failure is not
confined to the ordinary external route, and changing Java pools or nginx limits remains
unjustified.

The operator then started overlapping packet-summary captures at the client's tunnel interface
and the production NIC. The controlled 3,000-read run completed without timeout; a separate instance
audit was also active, so this was not an isolated load test. One captured connection beginning
just before the controlled run supplies a concrete explanation for a long TLS delay: the client
sent its initial TLS message as 1,332 bytes followed immediately by 200 bytes, but the server
initially received only the 1,332 bytes. The client saw an acknowledgment covering only that
prefix and retransmitted the missing 200 bytes 6.065 seconds later. At the server, the two segments
arrived 6.056 seconds apart; the first TLS response followed the final segment by 26.7 ms.
These intervals are measured within each capture because the host clock offset was not measured.
TCP sequence numbers, timestamp clocks and window options differ between the two sides, supporting
an intervening TCP proxy/normalizer, without identifying the device responsible for the missing
segment. This packet pair localizes that delay to the path between capture points, before nginx
could receive the complete initial TLS message, rather than to artifact handling or TLS response
processing. Earlier client-only delays around 15 seconds precede the server capture and cannot be
independently localized by this pair.

The concrete next step is a network-operator investigation of the public VIP/tunnel path: identify
the intermediary and inspect packet-drop, retransmission and session/inspection events for the
recorded tuple and time. `packet-correlation-summary.json` and the two short
`matched-flow-54678-{client,server}.txt` excerpts in the local diagnostic directory contain the
exact addresses, sequence ranges, times and checksums. Full captures remain there too; no packet
payload dump was requested. The server capture stopped at its five-minute deadline, and its
process exit was verified. No production service or network configuration was changed. Keep
bounded retries and preserve transient-failure metrics; connection reuse remains a mitigation
candidate, not an established repair of the network fault. The original DNS failures remain a
separate, unreproduced symptom.

### An Artifact Identifier Is Opaque

Instance identifiers live under two hosts. A whole-corpus enumeration in September 2026 named
150,334 under `repo.metadatacenter.org` and 245 under `repo.metadatacenter.net`. Pass the `@id`
that `/search-deep` gives through exactly as it arrives. Rebuilding one from its UUID against the
wrong host returns a correct, repeatable 404, which looks first like an artifact being deleted and
then like the server reporting a present artifact missing.

The `.net` identifiers also fail genuinely far more often — 20 of 245 against 259 of 150,334 — and
three of the four instances absent from the artifact store entirely are among them.

## Comparing Titanium and CEE RDF Export

The Java validation library's `RdfConverter` converts CEDAR instance JSON to N-Quads or Turtle
using Titanium JSON-LD 1.7.0 and JSON-P 2.0.1 on Java 17. `JsonLdDocument.asRdf()` delegates to it,
so the existing artifact/resource `?format=rdf-nquad` paths use the strict converter. The legacy
checked exception remains compatible with those callers. This does not add a backend Turtle route
or change Accept negotiation. CEE has both download formats through `rdf-export.ts`, using
jsonld 9.0.0 and N3 2.7.12.

The Java artifact library exposes `RdfArtifactRenderer.renderNQuads(schema, instance)` and
`renderTurtle(schema, instance)`, with template and element overloads. These complete sparse
instance mappings/types through the existing JSON writer. Standalone elements receive the built-in
context that an embedded element inherits. CEE's download path supplies its parsed template too,
so mapped attribute-value groups can be distinguished from ordinary string arrays.

Both implementations prepare documents independently, leave inputs unchanged, refuse remote
contexts, omit empty fields and structural attribute-name lists, and generate collision-free
aliases for field names JSON-LD interprets as IRIs. They reject multiple-datatype literals,
identifier/value mixtures, null literals with populated metadata, malformed identifiers and
unmapped populated properties. `@index`/`@direction` data is refused rather than silently omitted.
All-empty instances produce an empty dataset. Named graphs work in N-Quads and are explicitly
refused for Turtle. Java emits Turtle's N-Triples subset; CEE emits prefixed Turtle. Their byte
formatting need not match, but their RDF datasets must.

Expanded IRIs are validated and temporarily represented by collision-free absolute tokens during
processor conversion, then restored by exact term lookup. This avoids URI-only processor checks
on valid Unicode IRIs (including U+00A0) and prevents jsonld.js from rewriting string-valued
`xsd:double` lexical forms. Literal text is never substituted. Native JSON numbers retain JSON-LD
numeric serialization. Percent-encoding or numerically equivalent spellings are not RDF identity
normalizations. See the [JSON-LD Object-to-RDF algorithm](https://www.w3.org/TR/json-ld11-api/#object-to-rdf-conversion).

### Measured RDF Comparison, 2026-09-26

`ops/rdf-comparison/` runs the actual Java library and CEE source exporter with independent
preparation. Comparison uses RDFC-1.0 dataset canonicalization, retaining datatype, language, graph
names and blank-node relationships. It ignores only statement order and blank-node labels.
Independently authored expected statements/rejections prevent two converters agreeing on the same
loss from passing. Both Turtle outputs are checked against their N-Quads. Generic JSON-LD boundary
probes do not assert that every such shape is a valid CEDAR instance.

| Input population | Cases | Equal RDF datasets | Both reject | Disagreements |
| --- | ---: | ---: | ---: | ---: |
| Synthetic contract/boundary cases | 82 | 61 | 21 | 0 |
| Stored CEE fixtures | 57 | 52 | 5 | 0 |
| CEE-rendered fixtures | 56 | 56 | 0 | 0 |
| Retained random production sample | 100 | 100 | 0 | 0 |

All 82 authored contracts pass in both implementations. The named-graph fixture's Turtle refusal
is expected. The five invalid stored CEE fixtures are refused by both; the editor-rendered corpus
contains only valid serialized instances. Every successful Turtle output matches its N-Quads.
There are no input mutations or double-literal spelling disagreements in these 295 comparisons.

Implementation verification also passed `cedarcli build java` (unit and embedded integration
suites), all 3,602 CEE domain tests, CEE type checks, touched-source lint and both production bundle
variants. After `cedarcli native restart microservices`, `cedarcli test e2e --rest-workers 4`
passed all 1,063 REST checks (including live RDF conversion) and the browser tiers. Local smoke
evidence is `ops/e2e/reports/smoke-gate/8876cf2538888d08.json`. This verifies the local backend;
production deployment and publishing the updated CEE package are separate release operations.

The production IDs were selected uniformly without replacement, seed `9262026`, from the retained
September 25 inventory of 150,584 distinct instance IDs. All 100 GETs succeeded in the initial
experiment. The implementation comparison replays those bodies without new production access or
writes. This is a sanity sample, not a new full inventory or validity audit.

Before implementation, the 280-case baseline (67 synthetic cases) had six double-literal spelling
disagreements, eight synthetic asymmetric refusals, one stored-fixture asymmetric refusal, and
shared preparation losses. Baseline evidence remains in
`$CEDAR_HOME/.cedar/audits/2026-09-26-rdf-titanium-prod100/`; implementation evidence is in
`$CEDAR_HOME/.cedar/audits/2026-09-26-rdf-implementation-prod100/`.
`sample.json` records the population, seed and selected IDs; `production/` retains private bodies;
`results.jsonl` retains outputs, canonical datasets, errors and oracle results; `runtime.json`
records source, bundle, class/JAR hashes and versions. `summary.json` must say `complete: true`.
Production bodies stay in ignored private evidence, never in the version-controlled test corpus.

### Running the RDF Comparison

After `cedarcli build java`, source the native profile and select Java 17. There is no CLI frontend
for this comparison tool. It uses the installed local validation library and CEE dependencies:

```bash
mvn -B -f "$CEDAR_HOME/cedar-development/ops/rdf-comparison/pom.xml" \
  compile dependency:build-classpath -Dmdep.outputFile=target/classpath.txt
```

From `cedar-embeddable-editor`, export the editor-rendered fixtures while running the RDF tests
(create the private output directory first):

```bash
CEDAR_RDF_CORPUS_OUTPUT="$CEDAR_HOME/.cedar/audits/rdf-check/cee-rendered.json" \
  npm --prefix harness run test -- harness/test/rdf-export.spec.ts
```

From `$CEDAR_HOME`, run local cases and the optional fresh production sample:

```bash
python3 cedar-development/ops/rdf-comparison/compare.py \
  --out .cedar/audits/rdf-check \
  --cee-rendered .cedar/audits/rdf-check/cee-rendered.json \
  --inventory .cedar/audits/2026-09-25-instance-full-matrix-current/inventory.json \
  --sample 100 --seed 9262026 --api-key-file "$HOME/.cedar-admin-key"
```

Omit the sample/inventory/key flags for a local-only run. Add `--replay` to reuse a retained sample
without credentials or network requests. For before/after evidence, use a new output directory and
copy only `sample.json` and `production/` from the earlier run before replaying. Rebuild/install the
Java library and tool after Java changes; CEE's source bundle is rebuilt on each comparison run.

Exit 1 means a disagreement, contract failure, input mutation, or unexpected Turtle refusal.
The named-graph Turtle refusal is an expected contract. Canonicalization errors and the
10,000-iteration/45-second bounds are comparison failures, never successful converter rejections.
The authored corpus in `fixtures.py` is also checked into each library's test resources so their
ordinary suites enforce it without a sibling checkout or production access; keep those copies in
sync when adding cases. This is export parity, not RDF-to-CEDAR reconstruction or a deployed
production-route audit.

## Ordinary Write Normalization and Template Impact

An ordinary write still mints missing repository-owned identifiers and property IRIs, derives
schema titles/descriptions, removes blank unnamed attribute rows left by a draft editor, and
prunes unused attribute mappings. Blank draft-row removal is unconditional existing behavior,
not an inherited-data accommodation. Verbatim writes do none of those normalizations.

The inherited-defect compatibility path is retired. An ordinary PUT now returns 400 when it
carries forward an unusable `pav:derivedFrom`, malformed child property-IRI declaration, missing
child `$schema`, unusable element-occurrence identifier, or reserved, colliding or duplicate
attribute names. Clients can explicitly correct those defects before submitting; missing/null
occurrence identifiers and absent property mappings still request normal server minting.
This changes inherited malformed submissions, not the rules already applied to newly introduced
malformed values. Blank unnamed draft rows retain the cleanup described above.

### Check a Proposed Template Without Writing It

```bash
python3 ops/artifacts/cedar_template_impact.py \
  --api-key-file "$HOME/.cedar-admin-key" \
  --template-id 'https://repo.metadatacenter.org/templates/...' \
  --proposed proposed-template.json --out template-impact.json
```

The checker fetches the stored template, freshly enumerates its visible instances, and uses the
Java validator on each body against both templates. It reports newly invalid, still valid,
already invalid and newly valid instances separately. Wrong identities, unreadable bodies,
validator errors, incomplete enumeration and a template changed during the check cannot produce
an unqualified no-impact result. Exit zero means a complete observed comparison found no new
invalid instances; it never authorizes a save or certifies unseen dependencies. Reads are not
atomic with one another or with a later write, so an integrated save path still needs a concurrency
and permission policy. Supply the exact proposed stored schema, including save-time normalization;
this tool does not mint identities or choose a warning/blocking policy.

`ops/repairs/ctxreq_at_risk.py` uses the same comparison for the context-required repair. Its old
`--records` argument is accepted but ignored: fresh enumeration replaces the stale manifest.
Unreadable or otherwise inconclusive dependencies never enter its `-safe.json` list. An
interrupted run leaves that list empty rather than exposing a previous run's results.

The production smoke comparison used the Tunisia template
`05ce128b-c631-45c8-bfcf-a229ea1fcce5` and all 368 visible instances. The unchanged template
introduced zero failures (367 valid, one already invalid). Making `Source Hyperlink` repeatable
without migrating instances produced exactly 367 newly invalid instances; the already-invalid
one stayed separate. Both proposed bodies and reports are in the evidence directory's `impact/`
subdirectory. These were local comparisons with GET-only production reads.

## Repairing a Defect Across the Stored Population

Run `ops/repairs/cedar_artifact_repair.py` from `cedar-development`. It uses audit records to select
targets and defaults to a dry run. Each transform has an independent invariant that compares the
whole document, including JSON types, and permits only the named changes. Verbatim writes preserve
unrelated identifiers, provenance, versions and publication state; a repair may change an identifier
only when its explicit invariant permits it.

```bash
export CEDAR_API_KEY=…
python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl
python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl --limit 5 --apply
python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl --apply
```

Apply requires `WRITE_ARTIFACT_VERBATIM`. Review the target set and dry-run report before writing.
JDK 17 and the validation-library classpath are resolved by `cedar_validate.sh`; use `--classpath`
with a previously resolved classpath if a cold Maven cache fails or for repeated campaign runs.

### Modification-provenance incident

The September 2026 verbatim-write path preserved Mongo documents but stamped Neo4j modification
metadata with the repair caller and current time. The prevention fix projects the returned
document's modification provenance on verbatim writes; ordinary edits still stamp the caller/time.
Repair verification must compare document, graph and search provenance, as described below.

The incident-specific census, planning and direct-store restoration tools are retired. Their source
is recoverable from `cedar-development` commit `9f0943b2`, under `ops/provenance/`. The associated
operator Cypher query is in `cedar-microservice-libraries` history. Private preimages and execution
journals remain outside Git.

The original October 8 journals were recorded under
`$CEDAR_HOME/.cedar/repairs/2026-10-08-provenance-restoration/` on the production host and are absent
from this workstation. Completion of the remaining metadata-, alias- and log-evidence plans is
unverified here. The later local evidence confirms 46 modifier-form repairs and 441 user-IRI repairs
on October 24, plus 280 graph-provenance repairs on November 17, each with zero unverified writes;
those populations do not establish completion of every October 8 plan. Their reports remain under
`.cedar/repairs/2026-10-24-modifier-forms/`, `.cedar/repairs/2026-10-24-user-iris/` and
`.cedar/repairs/2026-11-17-graph-provenance/`.

### Repair Safety

An applied repair must validate its
complete candidate, save a new durable preimage without overwriting earlier attempts, send the
current strong ETag in `If-Match` with `PUT ?verbatim=true`, and compare the entire read-back body
with the submitted candidate. Also GET the typed `/details` endpoint and verify `oslc:modifiedBy`,
`pav:lastUpdatedOn` (the same instant at graph seconds precision), and numeric `lastUpdatedOnTS`
against the candidate. JSON equality alone does not verify the graph or the browser's metadata.
A verbatim write sets the graph's modification provenance from the document, so the same check
runs before the write as well. Where the graph already disagrees with the document, the artifact
is held as `graph-provenance-held` and not written. The usual cause is a legacy
`https://repo.metadatacenter.net/users/<UUID>` modifier in the document where the graph holds the
current `https://metadatacenter.org/users/<UUID>` for the same user.
An unverified write stops the run; at most one artifact per worker is in flight, and already-running
workers finish and record their outcomes exactly once.
Idempotence is not read-back verification. An artifact for which no transform proposes a change
still needs validation before it can be called clean. Production apply mode rejects `--no-verify`.

Schema validity alone does not establish preservation of meaning. Two equal field values are not
equivalent assertions unless their explicit property IRIs also agree. The duplicate rule permits
only matching simple property mappings and identical typed JSON values. Complex mappings require
review. An IRI-only value is populated; do not mistake its `@id` for an empty element identity.
Many-to-one renames refuse competing populated sources and preserve populated destinations.
`rename_sheet.py` treats spelling and value overlap as proposals, never implicit owner answers.

Changing an existing `@context` property IRI is a semantic migration. Applying
`align-instance-context-iris` requires both `--allow-context-migration` and a reviewed `--only-ids`
scope. Review the old/new predicates and the template history or recorded migration decision.
Preserving provenance timestamps is appropriate for correcting a proven stored defect; it does not
make a substantive migration meaning-preserving.

`drop-empty-undeclared-instance-keys` removes only explicit empty top-level slots and their context
entries. It preserves names referenced by sibling string arrays: attribute-value groups can name
dynamic fields absent from the template's `properties`, even when those fields hold null.
`complete-empty-literal` adds null only to otherwise empty literal slots whose declaration
permits null. Neither supplies an entered term, date, number or other missing required value.
Completion's invariant permits only declared empty shapes, required context additions and fresh
element identities. Run the repair suites with
`python3 -m unittest test_cedar_artifact_repair test_repair_safety` from `ops/repairs`. The
`Release tooling CI` workflow runs every suite under `ops`, `ops/tests` and `ops/repairs` on each
push and pull request. The YAML conversion audit's end-to-end suite needs both Java libraries
compiled, the TypeScript library's `dist` and the shared corpus, so it skips there. A second job
checks those four repositories out at `develop` beside this one, builds them, and runs the suite
with `CEDAR_REQUIRE_CONVERSION_TOOLCHAIN=1`, which fails it if anything it needs is missing rather
than letting it skip.

### Choose the Repair

Use the tool's `REPAIRS` table for the complete inventory. These are the operating constraints:

| Repair | Permitted change and boundary |
| --- | --- |
| `complete-child-required` | Append to a template's or element's `required` every child an instance carries that it omits, in `_ui.order`'s order, leaving out static and attribute-value fields, as both writers list them. A `required` that is absent or not an array is left alone. Every instance must then carry each child, so validate every dependent instance against the candidate before writing; an instance missing a child it cannot be given blocks the template. |
| `complete-schema-bibo-context` | Add `"bibo": "http://purl.org/ontology/bibo/"`, matching Java's model prefix mappings, only to existing schema-owned contexts that omit it. Traverse declared templates, elements and fields (including array items and static fields); preserve existing mappings, annotations, instance-context schemas and required arrays. |
| `drop-reviewed-required-entries` | Remove only Java-confirmed unexpected entries from template/element `required` arrays, using `--required-removals`. Each artifact's plan pins the entire source and candidate SHA-256 and exact before/after arrays. Source drift refuses the write. The independent invariant preserves Java's fixed requirements, every declared child, list order, all properties, instance-context constraints and field values. Removing only parent presence demands cannot invalidate an already-valid instance. |
| `apply-reviewed-schema-shapes` | Use `--schema-shape-plan` with Java-confirmed changes and complete before/after document SHA-256. Only expand schema-owned `properties.@id.type` from `"string"` to `["string", "null"]`, or remove UI-order entries naming no declared property. Preserve surviving order, labels, descriptions, required arrays, values and all other constraints. Source drift refuses the write. |
| `complete-reviewed-context-object-types` | Add only missing `type: object` to the ten standard root instance-context term schemas, using `--context-object-plan`. Pin before/after template hashes and first enumerate/fetch dependent instances and compare Java validation against both templates. Refuse incomplete checks or non-object mappings, including explicit null mappings. The invariant requires the existing datatype definition to match Java and preserves every other property. |
| `restore-null-standard-context` | After explicit approval to restore null metadata context mappings, replace only present null definitions of the ten standard root terms with the datatypes pinned by the template and Java. Preserve populated definitions, custom mappings, field values and metadata. Apply requires `--allow-context-migration` and reviewed `--only-ids`; null term definitions can intentionally disable JSON-LD terms, so this is not a blanket normalization. |
| `repair-unambiguous-instance-structure` | Remove blank attribute-name references only when neither a value nor a context mapping exists for that name. Trim a child key only when the target is declared, absent, and pins exactly the existing property IRI. Replace empty nested element IDs with stable absolute IDs derived from the root instance ID and occurrence path, only where the schema permits an empty identity. Preserve every entered value and existing usable ID. Compose with a context repair when either alone would leave the instance invalid. |
| `remove-reviewed-extra-schema-context` | With `--schema-context-removal-plan`, remove Java-reviewed datatype mappings from static-field schema contexts and unused `xsd`, `skos` or `openminds` prefixes where noncanonical. Plans pin complete before/after fingerprints. Preserve all actual metadata, instance-context schemas and referenced prefixes; inspect keys, values and nested context bindings when checking usage. Compare Java-generated YAML before and after to confirm modeled content is unchanged. |
| `complete-reviewed-standard-context` | With `--standard-context-plan`, append Java-reviewed standard mapping names to a template's instance-context `required` list, or add absent canonical mappings to an instance. Plans pin complete before/after fingerprints. Template writes require complete, conflict-free dependent-instance checks with no instance patches pending. Existing mappings and entered values cannot be overwritten; an instance candidate must fully validate before writing. |
| `rename-reserved-child` | After explicit approval and checking dependent instances, rename a child field stored under a key the artifact library reserves: `@value` to `value`, `@Type` to `Type` and `@xml:lang` to `xml:lang`. Each rename covers the child's context, required-list and UI references, and a label equal to the old key follows it. Preserve the property IRI, identifiers, field constraints and inner literal `@value`; append the child to UI order when absent. Refuse conflicting destinations. |
| `drop-orphan-literal-actions` | After approval, remove only nonempty vocabulary `actions` from literal `textfield` declarations with `@value`, no `@id`, and no active ontology/value-set/class/branch constraints. Preserve regexes, defaults, required flags and every other property. IRI fields and active vocabulary selections are excluded. |
| `empty-derived-from` | Delete empty-string `pav:derivedFrom` at every depth; preserve populated provenance. |
| `clear-standalone-requirement` | Set a field artifact's own `_valueConstraints.requiredValue` from `true` to `false`, and remove a `recommendedValue` of `true`. The key stays, since the meta-schema requires it. A child's requirement is its container's document and is never touched. Run it before deploying a library release that refuses a standalone requirement, or the server refuses writes and YAML reads of those fields. Applied to production on 2026-10-26 to all 144 such fields: each now differs from its pre-image in `requiredValue` alone, keeps its dates and authors, validates, and reads with the stricter readers. The targets came from the 2026-10-25 snapshot. On 2026-10-27 the newest field update in production still dated from 2026-10-23, so the 144 were every such field production held. The pre-images are under `$CEDAR_HOME/.cedar/audits/2026-10-26-standalone-requirement/`. |
| `canonicalise-iri-field-required` | Remove legacy presence requirements only from unambiguous IRI fields. First verify each changed field's Java-rendered counterpart also declares `@id`, not `@value`, and has no `required` list. Preserve `_valueConstraints.requiredValue` and vocabulary constraints; validate the complete template and dependent instances. |
| `drop-unused-instance-context` | Remove only simple, undeclared context mappings unused throughout their container's scope. Preserve references in nested keys, compact IRIs, datatype values, other context definitions, and attribute-group member lists; keep complex definitions. Compare proposed removals with the Java-rendered template before applying. |
| `drop-orphan-instance-context` | Remove a simple context mapping that the template's `@context` declares for no child, does not require, and that nothing in its scope uses. The library drops such a declaration when it writes the template, so the instance would otherwise turn invalid at the template's next save. |
| `drop-noncanonical-context-demands` | Remove context-presence requirements naming absent children or attribute-value groups, only after Java-rendered comparison confirms each removal. Keep the mappings, regular child requirements, namespace requirements and instance data; validate dependent instances. |
| `mint-child-ids` | Replace missing/unusable child IDs with the correct type prefix; do not change property IRIs. |
| `mint-property-iris` | Replace present but unusable property mappings; absent mappings are out of scope. Review every dependent instance and exclude unsafe targets with `--exclude-ids`. |
| `align-instance-context-iris` | Use reviewed template mappings at every element depth. This changes predicates: require the explicit migration scope and decision described above. |
| `drop-static-field-demands` | Remove static children from `required`, `@context.required` and `@context.properties`; static fields hold no instance value. |
| `wrap-inherently-multiple` | Wrap checkbox, attribute-value and multiple-choice children as arrays, lifting cardinality to the envelope. Refuse contradictory bounds. |
| `stamp-model-version` | Stamp the current version only over parseable versions and only when the complete result validates; do not conceal malformed/missing versions. |
| `complete-ui-order` | Append declared children missing from the order, preserving existing order. |
| `drop-unusable-order-entries` | Remove reserved names or stale slash-to-hyphen rename entries; preserve possible evidence of a deleted child. |
| `derive-title` | Derive the root title from its name; preserve descriptions and embedded child titles. |
| `complete-instance` | Add missing empty shapes: list for repeatable children, `{"@value": null}` for literals, `{}` for IRIs, and declared element structure with fresh identity. Give an element entry that has no `@id` a fresh one, whether or not it holds values. Preserve existing values, including malformed populated shapes. |
| `stamp-instance-value-type` | Supply the declared literal datatype, using model defaults where applicable (`xsd:decimal`, `xsd:dateTime`). |
| `stamp-empty-value-type` | Give an empty numeric or temporal value, `{"@value": null}`, the datatype its field declares, as the model writes it. A template stored before `@type` was required admits the untyped form, and the next save of the template rejects it. Values that hold something are `stamp-instance-value-type`'s. |
| `wrap-instance-occurrence` / `unwrap-instance-occurrence` | Match declared cardinality; never choose one value from a list of two or more. |
| `settle-instance-empty-shape` | Normalize only an already-empty value to its declared literal/IRI shape. |
| `drop-keyword-value-type` | Delete `"@type": "@id"` from link and controlled-term values, where the keyword names no class; keep the identifier and label. The audit reports the shape as `value-type-keyword`. |
| `complete-instance-context` | Add template-required context definitions; review changes to existing predicates as semantic migrations. |
| `restate-instance-literal` | Change JSON type only if the original spelling round-trips: `826` / `"826"`, but not `"007"`. |
| `drop-static-field-from-instance` | Remove a static heading/break slot that holds no value. |
| `normalize-instance-orcid-spacing` | Remove a space, tab or line break after `https://orcid.org/`, before the URL or after the iD, only when the unchanged identifier characters pass MOD 11-2; this proves neither registration nor ownership. |
| `prefix-bare-orcid` | Write a bare ORCID iD in an IRI field whose name says it holds an ORCID as `https://orcid.org/<iD>`, only when the iD passes MOD 11-2. The checksum alone cannot tell an ORCID from another identifier of the same shape, so the field's name is required too. |
| `cut-link-at-quotation-mark` | Cut a link field's address at a quotation mark that ends a URL pasted with words after it, only where the text before the mark is an absolute IRI. The words are deleted, so it applies only under `--allow-value-deletion` with an explicit `--only-ids` scope, after a person has read the text. |
| `split-joined-links` | Give each address an entry of its own where an entry of a repeating link field joins several with semicolons, in the order written. Only an entry holding nothing but the joined text is split, and only where every part starts as an `http` or `https` address. |
| `choose-reviewed-joined-link` | Keep the address a reviewed `--joined-link-choices` plan names, exactly as stored, in a single link field that joins several with semicolons. The others are deleted, so it applies only under `--allow-value-deletion` with an explicit `--only-ids` scope. |

### Owner-Reviewed Mappings and Schema Changes

`rename-instance-keys` requires an explicit `--mapping`. `rename_sheet.py` proposes matches from
names and values; equal values do not establish equivalent predicates or owner approval. A mapping
key is a path through declared element names: `DataCite Title/titleLanguage` renames the inner key.
Escape `/` within a segment as in JSON Pointer. After confirming an element rename, rerun the sheet:
its children become available for matching only after the parent mapping is applied.

`settle-instance-term-label` requires `--terms`. Query the field's own `_valueConstraints` through
`POST /bioportal/integrated-search` and review exact label matches; do not choose a near match or
assume an ambiguous label identifies a unique IRI. A mapping to `null` empties the field and needs
an explicit owner decision. Strings such as `"NA"`, `"None"` and `"null"` are populated until such a
decision exists.

`free-controlled-field` requires `--free-fields`: it changes the schema from `@id` to `@value` and
removes ontology/branch/class/value-set constraints together. Check **all** dependent instances,
including valid ones carrying terms. An already-invalid instance still carries assertions that must
be preserved; invalidity does not make its content disposable.

`declare-instance-field` requires `--declare-fields`. First distinguish a genuinely missing field
from a renamed field. Specify its name, term/text kind, multiplicity, own ID and property IRI so
reruns use the same identities. Boilerplate comes from a sibling of the same kind; no such sibling
means refusal. The new declaration requires every dependent instance to carry the slot, so include
previously valid instances in the same campaign and complete their empty structure where permitted.

Before weakening legacy field-level `required: ["@id", ...]` constraints to accept empty IRI shapes,
review the schema change and preserve `_valueConstraints.requiredValue` and ontology constraints.
Never invent missing required terms, dates, numbers or text to make an instance validate.

### Compose, Verify and Resume

Order matters: rename before `drop-superseded-instance-keys`, and run `complete-instance` last.
Duplicate removal requires both matching simple property mappings and identical typed values.
Each stage checks its own invariant against its input; the complete candidate must validate.
Combine repairs when one defect would otherwise prevent a verbatim write:

```bash
python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl \
  --repair mint-child-ids,empty-derived-from --condition child-id-unusable --apply
```

`--condition` narrows a chain's target set; `--types` selects artifact kinds; `--limit` sizes a trial.
Give each run its own `--out` and retain its preimages and ETags. Concurrent writes are refused by
`If-Match`; investigate a `write-failed` result and use `--resume` to re-fetch rather than overwriting.
A resume skips the artifacts the same chain of repairs already repaired or found clean, and tries
every other outcome again. An interrupted parallel run records each write still in flight before
it stops, so no write goes unrecorded, and the summary after a resume describes the whole repair.
A no-change candidate is `already-clean` only after validation.

Outcomes include `repaired`, `would-repair`, `already-clean`, `still-invalid`, `invariant-failed`,
`fetch-failed` and `write-failed`. Preimages are saved durably before each write under the run's
`*-preimages` directory; explicit `--preimages` selects another location. Read-back verification
compares the entire stored body with the submitted candidate, then validates it. `--no-verify` is
not permitted for production writes. A second idempotent pass is not a substitute for readback.
Use the validation audit's `--recheck` to independently validate the recorded written set.

To add a repair, register its transform, independent invariant and target condition in `REPAIRS`.
The invariant must check types as well as values and prove any created value matches the intended
model/server representation. Run both repair suites named above.

### Production Repair Evidence

Evidence and per-write preimages from the September 17 review are under
`$CEDAR_HOME/artifact-repair-review-2026-09-17/`; subsequent owner-reviewed repairs and triage are
under `$CEDAR_HOME/artifact-repair-triage-2026-09-17/`. The latter's `CURRENT-COUNTS.md` and
`remaining-residual-records.jsonl` hold the maintained counts and target IDs. They are scoped
residuals, not a fresh whole-corpus census. Open decisions belong in the backend roadmap.

The review restored populated historical values in instances that already validated. Treat schema
validity and preservation of meaning as separate checks. For a proposed semantic migration, consult
the saved source assertions, template history and owner decisions in those evidence directories.

## `ops/terminology/cedar_ontology_usage.py`

Inventories which ontologies CEDAR templates + elements reference, by walking their
`_valueConstraints` (ontologies / branches / class sources / value-set collections) via the resource
server API. Run-time API key (never hard-coded), partial-safe (streams CSV, always prints a ranked
aggregate even on Ctrl-C):

```bash
export CEDAR_API_KEY=…                                  # read-scoped key is enough
python3 ops/terminology/cedar_ontology_usage.py --out usage.csv     # templates + elements
python3 ops/terminology/cedar_ontology_usage.py --limit 50          # quick sample
```

Caveat: `/search` is permission-scoped, so it inventories what the key can see. For a complete,
instance-wide picture a MongoDB aggregate over the template collection's `_valueConstraints` is faster.

### Terminology Differential-Testing Corpus

`--emit-constraints PATH` makes the same walk also write, as JSONL, every controlled-term field's
`_valueConstraints` — trimmed to the shape the terminology server's `POST /bioportal/integrated-search`
accepts (all four lookup lists `ontologies`/`branches`/`classes`/`valueSets` present, empty when
absent, since that endpoint's validator rejects a null list) — with provenance. This is the raw
corpus for comparing two terminology servers (e.g. the current one against a SQLite-backed one):

```bash
export CEDAR_API_KEY=…                                                  # production key, read-only
python3 ops/terminology/cedar_ontology_usage.py --server https://resource.metadatacenter.org \
    --emit-constraints raw.jsonl                                        # harvest real constraints
python3 ops/terminology/cedar_usage_matrix.py --in raw.jsonl --out matrix.jsonl --tsv matrix.tsv
```

`cedar_usage_matrix.py` reduces the raw per-field harvest to the **atomic-target usage matrix**: one
row per distinct `(kind, acronym, target)` terminology lookup, where `kind` is `ontology` (whole),
`branch` (a class + its descendants), `class` (a picked class), or `valueSet`. It keeps EVERY distinct
target — no sampling — so the matrix covers the full breadth of real usage; each row records how widely
it is used (`seenIn` fields, `nArtifacts` artifacts), branch `maxDepth`s, one example provenance, and a
minimal single-target `valueConstraints` block that POSTs verbatim to `/bioportal/integrated-search`
(auth is disabled there) — so a row doubles as a runnable case. Display-name sources ending in a
parenthesised acronym (`BioAssay Ontology (BAO)`) are normalized to the acronym so an ontology does not
split into two rows.

`cedar_termdiff.py` replays that matrix against `POST /bioportal/integrated-search` and compares a
local, SQLite-backed answer to a BioPortal answer — both obtained through the same endpoint on two
differently-configured instances, so the shapes match. BioPortal is slow and drifts, so it is
record-then-replay:

```bash
# 1) record BioPortal goldens (the slow, standalone run) from a BioPortal-backed instance
python3 ops/terminology/cedar_termdiff.py record --matrix matrix.jsonl --goldens goldens \
    --server https://terminology.metadatacenter.org --ontology DOID GO HP --kinds branch class

# 2) verify a local-store instance (localOntologies set, terminologyStore.localOnly=true) vs the goldens
python3 ops/terminology/cedar_termdiff.py verify --matrix matrix.jsonl --goldens goldens \
    --server http://localhost:9004 --ontology DOID GO HP --kinds branch class --report readiness.json
```

`record` is resumable (one file per atom; already-recorded atoms are skipped, failures left
unrecorded to retry). Equivalence bar for the enumerate path (`inputText=""`): set-equality on result
IRIs plus preferred-label agreement — ordering and BioPortal-only metadata are ignored, since the
snapshot holds hierarchy plus preferred labels. The endpoint serves at most 500 rows a request, so
the harness walks each set by `offset` until it has `totalCount` rows;
sets larger than `--max-results` are marked truncated and excluded from the gate (whole-ontology
enumeration is not a browse test). `verify` emits a per-ontology readiness report; an ontology that is
100% set-equal with no errors is safe to add to `localOntologies`. The migration plan this feeds is
`cedar-terminology-server/ROADMAP.md`.

### Running the Gate, and the Current Cutover State

`ops/terminology/cedar_term_gate.sh verify` is the one-command gate: it stands up a throwaway local-store instance
(all ingested ontologies, strict `localOnly`) on the 19xxx test ports, verifies it against the goldens
on both gates (integrated-search and `--roots`), prints the ready sets, and tears the instance down.
If the throwaway instance does not become healthy within the startup window, the command exits 1
before running either differ and points to `$TERM_REPORT_DIR/term-gate-instance.log` (or its default).
`cedar_term_gate.sh record` re-records the BioPortal goldens (drift refresh) from a BioPortal-proxy
instance — run it on a cadence (BioPortal content drifts; ours is pinned), monthly is ample given the
measured ~0.03%/day, additive pace of change. Paths default to
`$CEDAR_HOME/cedar-term/{catalog.sqlite,goldens,goldens_roots,matrix.jsonl}`; override with
`TERM_*` env vars.

Cutover is **per-endpoint**, set from the profile and injected by `cedar-services.sh` (unset the vars
to revert to a pure BioPortal proxy):

- `CEDAR_TERMINOLOGY_STORE_CATALOG` — the catalog path (host-specific).
- `CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES` — served locally for **search/integrated-search** (the
  gate-proven, high-value path); eligibility is integrated-search equivalence alone.
- `CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES` — the subset that *also* serves the tree-browse endpoints
  (root classes, class tree) locally, i.e. whose roots are proven equivalent too. An ontology on the
  first list but not the second is local for search but browses from BioPortal — no browse regression
  while its local roots still diverge (roots divergence is dominated by BioPortal-endpoint quirks:
  import orphans we drop, Protégé/upper-ontology artifacts BioPortal lists that we drop — not our bug).

### Multilingual Labels & Synonyms (`lang=`)

For locally-served ontologies the store keeps every language variant of every name and every synonym
(captured at ingest, backfilled across the served catalog — see
[Multilingual labels](TERMINOLOGY-ROADMAP.md#10-multilingual-labels)). The read path serves them:

- **Search recall** — a query matches a label in any language or a synonym, not just the served
  `pref_label`; an empty-query browse is unchanged.
- **Synonyms** — returned on class detail (`GET /bioportal/ontologies/{acronym}/classes/{id}`).
- **`lang=<bcp47>`** — request a language on the class endpoint and on integrated-search:
  - `GET /bioportal/ontologies/{acronym}/classes/{id}?lang=fr`
  - `POST /bioportal/integrated-search?lang=fr`

  Returns the label in that language, falling back to the default (English-preferred) when a concept has
  none in it. Honored only on the local path; a BioPortal-proxied ontology returns BioPortal's own
  default. Deferred by decision: `lang=all` (the `{lang:value}` hash), `lang=` on the public
  `search`/tree output, and honoring the submission's `naturalLanguage` for the default.

Quick check (integrated-search serves anonymous callers, so no token is needed):

```bash
curl -s -X POST 'http://localhost:9004/bioportal/integrated-search?lang=fr' \
  -H 'Content-Type: application/json' \
  -d '{"parameterObject":{"valueConstraints":{"ontologies":[{"acronym":"ONTOPARON"}],"branches":[],"valueSets":[],"classes":[]},"inputText":"occupational"},"limit":3}' \
  | python3 -c 'import sys,json;[print(c["prefLabel"]) for c in json.load(sys.stdin)["collection"]]'
# -> professionnel / accident du travail / ergothérapie  (English by default)
```

### Building the Cross-Snapshot Search Index

Use the [versioning ingest/index procedure](TERMINOLOGY-RUNBOOK.md#ingesting), which builds the
runtime classpath from Maven rather than hard-coding a SQLite JDBC jar. Configure the resulting
index using [Serving the Store](TERMINOLOGY-RUNBOOK.md#serving-the-store).
`--acronyms A,B` limits a rebuild; `--force` reindexes unchanged versions. Pinned searches read
snapshots because the cross-snapshot index holds only each ontology's current version.

For sizing and measured rebuild costs, use the
[index rebuild measurements](TERMINOLOGY-RUNBOOK.md#index-rebuild-performance).

### Re-Ingesting an Ontology

Follow [Ingesting](TERMINOLOGY-RUNBOOK.md#ingesting) for the classpath, credentials, source selection
and rebuild commands. The Maven-derived classpath includes OWLAPI's HTTP and JAXB dependencies;
hand-assembled classpaths can fail with `NoClassDefFoundError` on import-heavy ontologies.

A new version does not make older snapshots disposable: pinned constraints can still reference
them. Use the catalog-aware cleanup and writer reservation described under
[Publication, interruption and cleanup](TERMINOLOGY-RUNBOOK.md#publication-interruption-and-cleanup).
Do not delete snapshot rows or files merely because the `latest` tag moved.

## End-to-End Smoke Test: `ops/e2e`

Follow [runtime acceptance](TESTING-RUNBOOK.md#runtime-acceptance) for the four-tier gate and its
current-source prerequisite, and [the reactor contract](FRONTEND-RUNBOOK.md#the-reactor) for frontend
build/deployment. `cedarcli test e2e --rest-workers 4` reruns the complete gate against that verified
runtime. The commands below are diagnostic procedures within it.

One command that proves the whole stack works from the outside, the way users would exercise it.
The Playwright script logs in through the real Keycloak form, uses Workspace and Designer to create
and mutate a template, populates and re-edits an instance in CEE, presents the template anonymously
in OpenView, and conditionally deletes its artifacts. Pass = exit 0; a failure leaves a screenshot
in `ops/e2e/failures/`. The direct commands below run the legacy browser tier for diagnosis;
they do not replace the full CLI smoke gate or its development freshness prerequisite.

The same tiers run against a completed Docker train with `cedarcli test e2e --train <TRAIN_ID>
--train-state <build-trains checkout>`. The record then names the commits the train captured, and the
run is refused unless every container runs an image whose digest the train verified. The train
workflow runs it before it completes a train, and `whole-stack-smoke.yml` repeats it nightly; the
[build runbook](BUILD-RUNBOOK.md) describes both.

```bash
cd ops/e2e
npm install            # once per machine
npx playwright install --with-deps chromium firefox webkit
npm run smoke          # headless, ~60 s
npm run smoke:headed   # watch it in a real browser
```

The concurrency coverage includes two independently loaded Designer pages: the first update wins,
the stale page receives HTTP 412 and visible failure feedback, the stored winner is preserved, and
the stale page reloads and saves successfully with the new revision. The sharing coverage uses a
second authenticated browser context for test user 2: the owner grants read access through the
visible Workspace dialog, the recipient sees read-only controls in **Shared with Me**, the owner
upgrades the grant to write, the recipient edits in Designer, and the owner revokes the grant. The
already-open recipient editor must then receive HTTP 403 without overwriting the stored value, and
the artifact must disappear from the recipient's **Shared with Me** listing. Every permission and
artifact update is also checked for an `If-Match` request header.

Menu capability checks match the exact `link-disabled` CSS class. Angular's
`link-disabled-remove` and `link-disabled-remove-active` animation classes describe an action
being enabled; a substring check misreads them as a continuing permission denial and can exhaust
the sharing poll even after the search index and visible action have updated.

Workspace's graph-command coverage drives all six UI variants: make an artifact open and not open,
make a folder open and not open, and move an artifact and a folder. The visibility checks prove the
corresponding anonymous-access transition; the move checks prove the source loses the resource and
the chosen destination gains it. The browser observes `If-Match` on each command and the fresh
`ETag` on every successful response.

The smoke reads and prints the package version rendered by CEE in both Metadata Editor and
OpenView, fails if those two served surfaces disagree, and includes the version in its final PASS
line. For release acceptance, make the required identity an assertion:

```bash
CEDAR_EXPECT_CEE_VERSION=<CEE_VERSION> npm run smoke
```

The Template Editor's Update Bubbling window has a suite of its own, because the guarantee it makes
is only half backend. Propagation refuses a published target and fails the whole request, and the
window has to say so before a tick is offered rather than after it is refused:

```bash
cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:inclusion:bubbling
```

It builds one element reused by a published template and a draft one, edits the element through the
real editor, and holds the window to three things: the published row cannot be ticked and reads as
greyed rather than merely inert, a click on it never reaches the tree that gets posted, and the draft
beside it still propagates. It then reads both templates back, so a pass means the change landed in
exactly one of them. Fixtures are created and deleted by the run. A failure leaves a screenshot in a
new `ops/e2e/reports/evidence-*` directory, and the smoke prints its
path.

The extracted Workspace and Template Designer also have a fast, credential-free contract smoke.
It checks Workspace's Angular bootstrap, Designer's CED host, the served component bundles,
navigation and Keycloak origins, and the resource service's CORS preflights from both origins:

```bash
cd $CEDAR_HOME/cedar-development
cedarcli native start frontend workspace   # then: designer
cd ops/e2e
npm run smoke:split
```

The defaults target `http://localhost:4201`, `http://localhost:4202`, the profile's auth host, and
the native resource service on port 9007. For a remote preview deployment, set
`CEDAR_WORKSPACE_PREVIEW`, `CEDAR_DESIGNER_PREVIEW`, `CEDAR_AUTH_URL`, and `CEDAR_RESOURCE_API`.
This check intentionally stops at the authentication boundary; it does not enter credentials or
mutate data.

The route-only cutover and rollback can be rehearsed locally before that authorization. Start the
monolith and the two extracted applications on ports 4200-4202 (native development servers or the
local preview images), then run:

```bash
cd $CEDAR_HOME/cedar-docker-deploy/cedar-frontend
./rehearse-routing-switch.sh
```

Disposable nginx gateways prove split ownership and exact HTTP 307 path/query preservation, replace
only the complete canonical route table, and then prove every route is back on the monolith. The
gate also verifies that the three application container IDs or native PIDs and the Designer gateway
do not change. It removes both gateways on exit and deliberately performs no authentication, realm,
hostname, production Compose, or data change.

After the preview origins are authorized in Keycloak, check them with the credential-free
`npm run smoke:split:keycloak` before running the split journey. It asks Keycloak to accept each `/silent-check-sso.html` callback and verifies the token endpoint's
CORS response echoes each exact origin with credentials and POST enabled. A Web Origin is an origin
only (`http://localhost:4201`), never a route wildcard (`http://localhost:4201/*`); the latter looks
similar in the admin console but cannot match the browser's `Origin` header. For non-local hosts,
set `CEDAR_SPLIT_KEYCLOAK_ORIGINS` to a comma-separated list of exact origins.

`npm run smoke:workspace:modern:full` drives Workspace's real **New → Template** gesture, verifies
that Designer receives the complete Workspace `returnTo` URL, stays open after saving and returns to
that URL through its Workspace control, and runs the rest of the split journey. A remote preview
host runs it with `CEDAR_BASE` and `CEDAR_DESIGNER_BASE` set to its Workspace and Designer origins.

For a production-shaped local rehearsal, map `workspace.metadatacenter.orgx` and
`designer.metadatacenter.orgx` to `127.0.0.1`, authorize their exact HTTPS callbacks and Web Origins
in Keycloak, then generate only their two leaves from the already-trusted development CA. Do not
regenerate the CA:

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli cert domains workspace designer --force
bash $CEDAR_HOME/cedar-development/ops/runtime/install-local-split-hostnames.sh
```

The installer verifies each SAN, expiry, and CA signature before copying the leaves and tracked
nginx includes into `/opt/homebrew/etc/nginx/cedar`. It validates the nginx configuration and then
reloads nginx when direct non-interactive sudo is available, otherwise it uses the CEDAR-scoped
stop/start helpers. It adds only the two hostname virtual hosts; the monolith virtual host remains
untouched. Local development can run the two native development servers with
`cedarcli native start frontend split-frontends`. The all-Docker variant uses the normal seven-frontend
stack. Stop native listeners first because both modes publish the same ports:

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli native stop frontends
cedarcli mode --clear
cedarcli mode docker
cedarcli docker build frontends
cedarcli docker start frontends --detach

cd $CEDAR_HOME/cedar-docker-deploy/cedar-infrastructure
docker compose up -d --no-deps --force-recreate nginx

cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:split:hostnames:deployment
npm run smoke:workspace:modern:full
```

This is an intentional coexistence mode, not a routing cutover:

- `https://cedar.metadatacenter.orgx` continues to serve the monolith on port 4200.
- `https://workspace.metadatacenter.orgx` serves the extracted Workspace on port 4201.
- `https://designer.metadatacenter.orgx` serves the extracted Designer on port 4202.

All three use the same Keycloak realm and backend data. Keycloak SSO bridges authentication, while
browser-local AngularJS state remains origin-specific and cross-application return state travels in
the validated `returnTo` URL. Starting or stopping the frontend Compose project changes neither the
backend containers nor stored CEDAR data.

### Can OpenView, Bridging and Monitoring determine the CEDAR domain at runtime?

**Proposed change.** Today these three apps compile `environment.cedarDomain` into tracked
JavaScript. The staging override can block `git pull`, and resetting it temporarily points the
served apps at production. Until a release supports runtime selection, follow the
[staging reset and reconfiguration procedure](DEPLOYMENT-RUNBOOK.md#clear-staging-hostnames-before-pulling).

Resolve the domain once at startup from the browser's `window.location.hostname`, before
initializing Keycloak, API clients or the embedded editor. Match the app's expected prefix
(`openview.`, `bridging.` or `monitoring.`) and preserve the entire deployment suffix. For example,
`openview.staging.metadatacenter.org` must yield `staging.metadatacenter.org`, so the API is
`https://open.staging.metadatacenter.org/`. Use the same value for OpenView's CEE settings and
each app's URL templates. Support approved custom domains and local development explicitly.
On an unknown host, show a configuration error before sending requests. Never default to production.

Retire `cedarcli prod reset-frontends` and `cedarcli prod configure-frontends` for these releases
only after the same unmodified bundles pass browser checks on staging, production and development
origins. Verify API requests, sign-in redirects and editor service URLs stay in the intended
environment, and that all three Git checkouts stay clean across an update and rollback. Update
the [build train](BUILD-RUNBOOK.md#create-a-train) and [Docker startup checks](DOCKER-RUNBOOK.md#frontend-images)
that currently require rewriting the compiled domain. Keep the existing procedure for older bundles.

### Native Staging Payloads (No Docker)

Staging follows the existing monolith deployment model. Build trains and releases publish the npm
packages, but the staging host deploys from approved Git commits. The staging profile must set
`CEDAR_FRONTEND_BEHAVIOR=server`, the normal CEDAR host/REST variables, and the two exact HTTPS
origins:

```bash
export CEDAR_WORKSPACE_FRONTEND_URL=https://<workspace-staging-host>
export CEDAR_TEMPLATE_DESIGNER_FRONTEND_URL=https://<designer-staging-host>

cedarcli git status                 # both checkouts must be clean
cedarcli git pull                   # or check out the exact approved commits/tags
cedarcli build split-frontends --server-payload
```

The last command refuses a dirty source checkout and runs `npm ci` in both repositories. It then
runs Workspace's Angular build and Template Designer's staging script, each of which writes its
`app` tree and exits in `server` mode. Finally it writes a no-store `app/config/build-info.json`
containing the package version, full source commit, version modifier, and SHA-256 of the exact
generated tree. Native nginx serves `$CEDAR_HOME/cedar-workspace/app` and
`$CEDAR_HOME/cedar-template-designer/app` directly, so there is no frontend container and no
long-running development server on staging. Install and validate the two static-root virtual hosts,
certificates, Keycloak entries, and backend CORS list separately; then run the deployment and
authenticated smokes before any route switch.

On a host that also serves the monolith, `cedarcli build server-frontends --server-payload` builds
all three trees with the same checks. The monolith's build runs `npm ci` and Gulp, refreshes the
modification time of `app/config/version.js` so that a browser holding the old file fetches the new
one, and writes its own `build-info.json`.

Without `--server-payload`, `cedarcli build split-frontends` builds Workspace and Template Designer
with their transitive current-source component packages in isolated copies. This local SNAPSHOT
path includes uncommitted edits and needs no publication, pin updates or follow-up approval.
`cedarcli native start|stop frontend split-frontends` is for the local `develop` profile on ports 4201 and
4202, not for a staging static payload.

Workspace is also a mandatory CEE release consumer. After publishing any stable or development CEE
version, propagate and verify all seven consumer manifests rather than updating only the historical
frontends:

```bash
node $CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs --apply <CEE_VERSION>
node $CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs --check <CEE_VERSION>
```

Then regenerate the native Workspace server payload (or rebuild an optional local preview image) and
rerun the deployment and authenticated hostname smokes.
The detailed release, registry, build, and served-hash procedure is in
[FRONTEND-RUNBOOK.md](./FRONTEND-RUNBOOK.md#cee-release).

The shared Dropwizard CORS filter reads `CEDAR_CORS_ALLOWED_ORIGINS` as a comma-separated list of
Jetty origin patterns. An unset or blank value retains the historical `*` default, so introducing
the setting does not silently change an existing environment. The filter sets `allowCredentials`
explicitly: an exact origin list enables credentials, while any list containing the global `*`
forces credentials off. Never combine `*` with credentials or mix it into an exact allowlist; the
entire list will be treated as credentialless. Set the value before starting or restarting the
backend services. Inventory every legitimate browser origin first: do not configure only Workspace
and Designer while the monolith, OpenView, or another browser client is still in use.

The local stack currently retains the backward-compatible wildcard. Its positive preflights from
both local HTTPS origins pass and require no rebuild. Before staging, publish the updated shared
library, rebuild and redeploy the servers, then set an exact environment-specific list. Prove both
positive entries and a negative control:

```bash
export CEDAR_CORS_ALLOWED_ORIGINS='https://workspace.example.org,https://designer.example.org,https://openview.example.org'
# restart the backend services after installing builds that consume the updated shared library

cd $CEDAR_HOME/cedar-development/ops/e2e
CEDAR_WORKSPACE_PREVIEW=https://workspace.example.org \
CEDAR_DESIGNER_PREVIEW=https://designer.example.org \
CEDAR_RESOURCE_API=https://resource.example.org \
CEDAR_CORS_REJECT_ORIGIN=https://not-authorized.example.org \
npm run smoke:split:deployment
```

The smoke fails if either configured frontend loses its exact echoed origin or if the deliberately
unlisted origin receives `Access-Control-Allow-Origin`. Keep paths and trailing slashes out of exact
origin entries. Retain the wildcard only as a temporary compatibility default; an environment is
not allowlist-accepted until the negative control passes.

Every accepted staging payload adds one stronger gate. Native builds and optional preview images
both expose a no-store `/config/build-info.json` containing the full source commit, clean/dirty
marker, and SHA-256 of the exact environment-specific tree nginx serves. Validate both endpoints
and optionally pin the expected commits:

```bash
CEDAR_EXPECT_WORKSPACE_COMMIT=$(git -C "$CEDAR_HOME/cedar-workspace" rev-parse HEAD) \
CEDAR_EXPECT_DESIGNER_COMMIT=$(git -C "$CEDAR_HOME/cedar-template-designer" rev-parse HEAD) \
npm run smoke:split:deployment
```

Record the accepted payloads as a durable JSON deployment artifact:

```bash
CEDAR_DEPLOYMENT_ENVIRONMENT=staging npm run record:split:deployment \
  > "split-frontend-staging-$(date -u +%Y%m%dT%H%M%SZ).json"
```

Set `CEDAR_WORKSPACE_PREVIEW` and `CEDAR_DESIGNER_PREVIEW` for remote hosts. The recorder refuses a
dirty or provenance-unknown image by default; `CEDAR_ALLOW_DIRTY_PREVIEW=1` exists only for informal
local work and is not an acceptance setting. The record's source commits identify the inputs, while
its bundle digests identify what was actually generated and served in that environment. Save the
record with the deployment evidence so cutover and rollback can name exact payloads rather than tags.

Needs the app tier up (frontend, resource, user, group, artifact at least — `cedarcli native
status`). Credentials and base URL come from the profile environment, with the local-dev values
as fallbacks. The UI gestures reuse the selectors verified by the tutorial runner, which now lives
in `cedar-mkdocs/runner` (`cedar-tutorial` is abandoned and its copy is stale).

Two gestures retry, and it is worth knowing what each retry is actually for, because both were
misdiagnosed for a long time and the wrong explanations cost hours.

**Deleting a row.** The sweetalert confirmation binds its click handler as the dialog animates in,
and Playwright clicks as soon as the button is visible, stable and enabled — none of which implies
a handler is attached. The click was being swallowed and the delete never issued. `confirmDelete`
settles before clicking, which fixed it. `deleteRow` also waits for the `DELETE` response rather
than watching the listing, so the three outcomes stay distinct: no request means the gesture never
reached the server and is worth retrying, a non-2xx fails immediately, and a 2xx means the delete
happened so a listing that stays stale is index lag rather than a failed delete. This step used to
fail about a third of runs and was long blamed on the search index lagging the delete; the request
simply was not being sent. If it starts burning retries again, check the Dropwizard access log for a
`DELETE` before suspecting the backend.

## Login

`https://cedar.metadatacenter.orgx` — seeded test users: `test1@test.com` / `test1`,
`test2@test.com` / `test2`. `/etc/hosts` must map the `*.metadatacenter.orgx` names to localhost
(already configured on this machine).


### DOI Records

Minting a DOI takes two writes: DataCite registers the DOI, and then the resource server records it
on the artifact. Either can fail, and either can time out after it took effect. The bridge server
keeps a record of each artifact's DOI so that a request repeated after any of these failures
continues with the same DOI.

Each record is a `CedarDoiRegistration` node in the graph, apart from the artifact's own node, and a
uniqueness constraint on `sourceArtifactId` holds one per artifact. The bridge creates the
constraint the first time it uses the records after it starts, so a schema rebuild that drops every
constraint needs a bridge restart to restore it. A record holds the DOI without its resolver prefix
and the state its registration has reached:

| State | Meaning |
| --- | --- |
| `RESERVED` | The bridge chose the DOI and recorded it. DataCite may or may not hold it. |
| `DRAFT` | DataCite holds the DOI as a draft. |
| `PUBLISHED` | DataCite holds the DOI as findable, and the artifact does not yet carry it. |
| `ATTACHED` | The artifact carries the DOI. |

The bridge chooses each DOI itself, in the suffix form DataCite generates, and records it before it
asks DataCite to register it. A request that times out therefore leaves a DOI the next request reads
from DataCite by its identifier. If DataCite holds it, the next request continues from there, and if
not, the next request registers that same DOI. A published DOI is recorded as `PUBLISHED` before the
resource server is asked to record it on the artifact. When that write fails,
`POST /datacite/dois` with `state: "publish"` answers 502 with `parameters.reconciliationRequired` and the
DOI in `parameters.doi`. Repeating the request records that DOI on the artifact and asks DataCite
nothing. Until then, the form start and a draft save answer 409 with the same two parameters.

A record moves forward only. The one exception is a reservation or draft DataCite turns out not to
hold, which is reserved again: under the same DOI when DataCite has dropped a draft, and under a new
one when the DOI is another artifact's. A replaced DOI is kept in `supersededDois`. An artifact with
no record is looked up as it was before records existed, by asking DataCite for drafts at its
landing page, and the next save records the draft that lookup finds.

Read one record with:

```cypher
MATCH (r:CedarDoiRegistration {sourceArtifactId: $id})
RETURN r.doi, r.state, r.supersededDois, r.createdBy, r.createdAt, r.updatedAt
```

Recording a DOI by hand through `POST /command/set-doi`, as
[Recovering an Existing DOI Attachment](#recovering-an-existing-doi-attachment) does, leaves the
record as it stands until the next DOI request for the artifact. That request finds the artifact
carrying the recorded DOI, answers 409, and moves the record to `ATTACHED`.

### Recovering an existing DOI attachment

When a document already carries a DOI but its graph projection does not, production 2.9.19 can
repair the attachment through `POST /command/annotations/doi`, which later releases serve as
`POST /command/set-doi`, with `@id` set to the full artifact
identifier and `doi` set to the exact stored `_annotations["https://datacite.com/doi"]["@id"]` value.
This endpoint does not mint a DOI or call DataCite. The existing-document branch updates the graph
only; it rejects a different DOI and is idempotent for the same DOI.

First retain the document, its ETag and graph metadata, and verify the existing DOI. The details
response's `pathInfo` entry matching the artifact's `@id` exposes graph `doi`; its absence at the
details response root does not establish a missing DOI. After the command, read both back: require
the exact document and ETag to remain unchanged and the graph DOI to match. Graph modification
provenance advances when its attachment is repaired; document provenance does not change.
Then separately validate any pending content repair, check dependent instances and use the fresh
strong ETag with `PUT ?verbatim=true`. Preserve the DOI and the ordinary immutability guard.

On 2026-09-27 this recovered all eight known write refusals: seven templates and the HEAL instance.
All eight recovery commands returned 200; document bodies and revisions were unchanged. Eight
subsequent conditional repairs returned 200 with exact readbacks and preserved document provenance:

| Repair | Artifacts | Dependent instances checked |
| --- | ---: | ---: |
| Optional annotation declarations and `@nest` mappings | 7 templates | 8 |
| Three nested context `additionalProperties` declarations | 2 of those templates | The same 8 |
| Remove the malformed `/_annotations/@id` | 1 HEAL instance | Its current template checked |

All eight stored artifacts validate. Every dependent instance is unchanged and valid. The four
Java/TypeScript conversion paths agree on JSON content/order and YAML bytes; generated schemas
validate, as does the completed HEAL output in all four paths. No new production code or deployment
was needed. The focused DOI command integration suite passes nine tests, including document-only
DOI recovery, retry without rewriting, and rejection of a conflicting DOI before and after recovery.
Private preimages, exact proposals, command/write intents, readbacks and conversion evidence are
retained under `$CEDAR_HOME/.cedar/repairs/2026-09-27-doi-recovery/`.

This completes the known writable annotation-backfill cohort: 4,833 templates across both passes;
the indexed `.net` template still returns 404. The retained schema strict-reader backlog falls to
46 templates (42 context declarations and 4 missing-child requirements), and the retained instance
pipeline backlog falls to 28. These are targeted updates to prior audits, not a fresh corpus census.
A DOI the bridge published but could not record on the artifact at all is a different case, which
repeating the publish request resolves, as [DOI Records](#doi-records) explains.

### Misplaced annotation identifier: reader rejection and source repair

Both TypeScript annotation readers reject scalar/array/null annotation entries and objects without
a value/id, matching Java instead of silently dropping them. The HEAL instance
`44685302-6d30-41fa-b129-6875fb887912` formerly carried a bogus element-instance identifier at
`/_annotations/@id`. Its template `d01330c7-ccd1-4e99-856a-86e08937347c` had no misplaced identifier;
the 2026-09-26 annotation backfill added its optional instance annotation declarations.

Conditional writes on 2026-09-25 and 2026-09-26 were refused with `doiCanNotBeAltered`: the document
held `https://doi.org/10.82658/aqdn-5e14`, while the graph DOI was null. After recovering that exact
attachment on 2026-09-27, the conditional instance repair succeeded. Only `/_annotations/@id` was
removed. The DOI annotation, field values, provenance and identifiers elsewhere are unchanged.
The stored body validates, both YAML writers emit identical bytes, and all four JSON conversions
agree on content and order and validate after template completion. Earlier refusal evidence remains
under `.cedar/repairs/2026-09-25-stray-annotation-id/`; successful recovery, repair and conversion
checks are under `.cedar/repairs/2026-09-27-doi-recovery/`.

TypeScript's JSON/YAML identifier readers reject raw ASCII spaces and control characters without
trimming or URL auto-encoding, matching Java for the malformed E106TUN link. This is a targeted
identifier-character guard, not a claim of complete Java URI grammar equivalence. Encoded spaces,
Unicode path characters, URNs and relative references remain preserved. The stored bad URL is
rejected in both JSON and YAML. A read check of all 10,000 source snapshots accepts all 9,957 valid
sources and rejects only the two already-invalid URI/annotation cases. Evidence is retained in
`.cedar/audits/2026-09-25-instance-reader-rejection-check/`. TypeScript's 3,764 tests and shared
JSON/YAML parity checks pass. The GeoExposure CASTNET template declares both URL fields as links;
its duplicate `@value` members are not permitted by those field schemas. No production patch
was performed for either URL case.

## Recursive Workspace folder deletion

The Workspace folder-delete dialog uses `GET /folders/{id}/deletion` to prepare a server-owned
inventory, followed by `POST` to the same path with its `token` after explicit confirmation. The
historical `DELETE /folders/{id}` remains empty-folder-only for existing clients.

The inventory traverses the graph without permission, version or publication filters and includes
its root. Only the selected folder's explicit owner may request or execute recursive deletion;
Editor and Manager grants alone are insufficient. Ownership is checked at the start and end of
inventory and before each deletion, so a transfer revokes the former owner's operation. Descendants
need not share that owner. Every descendant still requires delete capability and the user's
type-specific delete permission.
Unreadable descendants still count; their names and identifiers are redacted in the response.
Any item without delete permission blocks deletion. Home and system roots are refused immediately. Protected descendant folders also
block the operation. The dialog lists Folder, Template, Element, Field and Instance counts and offers
the complete readable inventory, with restricted entries represented anonymously.

Template references come from Mongo, through the service-key-protected artifact endpoint
`POST /templates/deletion-references`, rather than search results or the graph's instance count.
An instance is internal only when its exact identifier occurs in the inventoried tree. Every other
reference, including one missing from the graph or invisible to the caller, is external. The response
reports the number of templates with instances, the number with external instances, and the external
instance count. Internal references do not block deletion: all instances run before templates.

Confirmation is bound to the user, root, resource identifiers, topology, content and graph revisions,
permissions and reference identifiers. The server recomputes this inventory before applying it; a
changed or blocked plan deletes nothing. The client cannot supply extra deletion identifiers.
Execution rechecks each item's location, permission and graph revision, uses the recorded content
ETag for artifact deletion, and deletes folders deepest-first only when empty. Instances go first. Among
artifacts, each version goes before the version it was made from, because deleting a version rewrites
its successor's `pav:previousVersion` and moves the successor's content ETag past the recorded one.
It stops on the first
refusal, conflict, unavailable dependency or pending artifact cleanup. The template endpoint retains
its final content-store reference check. A refused artifact request abandons its outbox job; it must
not become an automatic deletion after the blocker later disappears.

This is an optimistic, cross-store operation, not a rollback transaction. Concurrent changes after
execution begins can stop it after some items have been removed. The response reports confirmed
counts, and the UI requires a fresh inventory and another confirmation before continuing. An HTTP
failure can leave completion uncertain; the client refreshes the listing and never automatically
replays the deletion. Existing per-artifact deletion jobs complete content/graph/search cleanup after
failures. Neither the confirmation token nor a folder operation bypasses those artifact safeguards.

An outcome carries a stable `FOLDER_DELETE_*` code. A refusal uses the common error envelope and
keeps the reason's message. Its status, its error key and, for a 409, the presence of an outcome
identify it:

- 400 `invalidInput`: the confirmation carries no token in the form an inventory issues.
- 400 `folderCanNotBeDeleted`, with the reason `userHomeFolder` or `systemFolder`: the folder is a
  home or system folder.
- 403 `folderCanNotBeDeleted`: the caller is not the folder's owner.
- 409 with no key and no outcome: the inventory could not be completed. A confirmation repeats the
  inventory before it deletes anything, so it is refused this way too, having deleted nothing.
- 409 with an outcome, from a confirmation: the folder changed or a blocker stops the deletion. The
  outcome is in `objects.outcome`, and a blocked deletion also carries `folderCanNotBeDeleted`.

Workspace translates outcome codes, refusals and network failures into its bundled English and
Hungarian messages. Raw server messages are not displayed in this dialog.

Verification: `cedarcli test e2e` includes the recursive-delete probe in its modern Workspace tier.
For the focused real-stack check, run `npm run smoke:folder-delete` from `ops/e2e` with the native
profile sourced. It creates disposable resources as both test users and removes only those fixtures.
## Shared text and identifier contract

`cedar-model-validation-library` owns the pure Java `TextPolicy` and `IdentifierPolicy`
APIs. The artifact library delegates to them. The TypeScript model library exposes the
same text rules through its small `cedar-model-typescript-library/policy` entry point;
the main package retains its existing exports and `JavaStrings` compatibility API.
The policy package has CommonJS, ESM and UMD builds; its browser global is
`CedarValidationPolicy`.

The contract is position-specific:

| Position or operation | Contract |
| --- | --- |
| Blank child/attribute names and pinned terminology version IDs | The explicit Java 17 whitespace set in `TextPolicy`. U+001C–U+001F are blank; U+00A0, U+2007, U+202F and U+FEFF are not. This is a presence check, not proof that a version exists. |
| Artifact and terminology identifiers | Absolute IRIs in the spelling Java's `URI` can represent; reject malformed escapes, forbidden Unicode, unpaired surrogates and repeated fragment delimiters. |
| Field-value IRIs | RFC 3987 character rules through `IriReference`; keep the original RDF spelling, including permitted Unicode spaces. Percent encoding for transport must not replace stored identity. Relative-reference compatibility remains position-specific. |
| HTTP(S) addresses entered in editors | In addition to IRI syntax, the existing authoring contract requires an authority/host. URL parsing checks that condition only; its serialization is never stored. |
| Schema string length | Unicode code points. An emoji outside the BMP counts as one; `e` followed by a combining accent counts as two. |
| Display abbreviation and highlight boundaries | Graphemes, through `DisplayText`. Search keys use locale-independent lowercase and NFC on derived text; stored labels and keys keep their spelling. |
| Manual IRI input padding | The explicit authoring affordance removes ASCII space/tab/CR/LF around typed input. Readers and writers never apply it. Unicode characters such as U+FEFF are not discarded. |

Do not replace these with a general `trim`, `\s`, Unicode `White_Space`, locale-sensitive
case conversion or blanket normalization. Different operations have different contracts.
In particular, NFC and NFD object keys are distinct and must not merge; selection and identity
continue to use the original strings even when a search groups equivalent displayed labels.

`src/test/resources/concordance/text-policy.json` in the validation library is the normative
corpus. Java tests also check every Unicode code point against the pinned Java 17 predicate.
The TypeScript repository vendors the same corpus with its SHA-256 and source commit, and
its artifact concordance matrix exercises the name boundaries at every supported position.
After committing the Java changes, run `npm run sync:concordance` in the TypeScript repository,
then `npm run test:concordance`. The default sync refuses dirty Java source; the explicit `--working-tree` review mode described
above records uncommitted source provenance. Do not change expected verdicts to match an observed regression. Model acceptance and preservation are separate
assertions: accepted attribute names must remain both in the attribute list and beside their
values after JSON and YAML round trips.

### Numbers, timestamps and source parsing

`NumericPolicy` in the validation library and the TypeScript policy entry accepts an explicit
ASCII decimal grammar, including signed decimals and exponents. It does not trim input or accept
Java numeric suffixes, hex floats, localized separators, NaN or infinity. Comparison is exact.
Java retains `BigInteger`/`BigDecimal` where needed; TypeScript retains an `ExactDecimal` atom
when a native number would change the value. Use `JsonSourcePolicy.clone` and `stringify` at
artifact ownership and wire boundaries: native JSON and `structuredClone` cannot preserve these
atoms. The JSON token stays a number, not a quoted string or an implementation object. Source
lexical formatting can change; numerical value, string content, key spelling and array order cannot.

The artifact store keeps a fractional number exactly, as a MongoDB `Decimal128`, beside the doubles that
artifacts saved before release 2.9.25 hold. `GenericLDDaoMongoDB` writes either type back as a plain JSON
number. Extended JSON, which a direct Mongo export and the driver's default rendering use, writes a
`Decimal128` as `{"$numberDecimal": "1E-7"}`; that form is refused by the validator and must never reach a
client. Releases 2.9.25 to 2.9.28 served it, so an artifact with a fractional bound saved under them reads
back as an object wherever one of those releases still runs.

`ProvenanceTimestamp` in `cedar-model-library` owns provenance parsing and formatting; core and
validation delegate to it. It requires an explicit offset, checks the calendar, preserves the
original offset and up to nine fractional-second digits, and accepts the historical colonless
offset spelling. Temporal field values retain their separate partial-date and precision rules.
The legacy typed user-record reader intentionally retains its offsetless/system-zone compatibility;
that exception does not apply to artifact provenance. OpenSearch continuation-token decoding also
retains its score-number types rather than changing all untyped floats to decimals.

`JsonSourcePolicy` rejects duplicate decoded keys and trailing values and reads decimal tokens
without binary rounding. `ArtifactSourceParser` is the Java artifact JSON/YAML boundary;
`JsonSourcePolicy` and `YamlSourcePolicy` are its TypeScript counterparts. YAML is one mapping,
with unique scalar string keys and YAML 1.2 core scalar interpretation: `yes`, `on` and dates remain
strings, decimal leading zeroes are not YAML 1.1 octal, and explicit `0o`/`0x` integers are exact.
Custom tags, nonfinite numbers, unsupported key structures, cyclic aliases and excessive expansion
fail. Quoting preserves strings that otherwise resemble numbers, booleans or null. A template
instance's field value is always a string, so the Java reader keeps the text an unquoted number or
boolean was written with: `value: 007` stores `"007"`, and `value: 1e3` stores `"1e3"`. The
TypeScript reader keeps the same text. Readers and writers have separate
acceptance and preservation assertions in the shared source-policy corpus.

### Regex evaluation and compatibility

Field regexes use ECMAScript syntax, no implicit flags, and the established full-value match
`^(?:pattern)$`. Java uses the configured Rhino engine; the corpus includes JavaScript's non-`u`
identity escapes, empty alternatives, line terminators, supplementary characters and invalid syntax.
Do not substitute `java.util.regex` or add `u`/`i` flags silently. Java and TypeScript vendor identical
`regex-policy.json` cases alongside numeric, timestamp, source and text fixtures, with commit/hash
provenance checked by the model package gate.

Browser validation uses `RegexPolicy` workers and `RegexChecks` coordination. A worker receives a
250 ms evaluation budget after startup, with a five-second startup limit, bounded queue/input sizes
and cancellation on superseded work. A timeout terminates the worker. Worker unavailability and
limits are explicit failures; there is no synchronous main-thread fallback. Pending checks block
save, and stale results cannot validate a newer draft. This operational browser limit is distinct
from a semantic regex mismatch and is not a new stored-data rule.

### Offline compatibility replay

`ops/artifacts/cedar_policy_replay.py` reads retained audit caches; it never contacts or writes a deployment.
`extract --schema-db <corpus.sqlite> --instances <sources> --output <directory>` collects distinct
scalar inputs. `sample` takes the same sources and `--output <values.jsonl>` and samples 50 ordinary
and 50 Unicode/pattern documents per artifact kind, plus a precision/Unicode regression document.
`run --values <values.jsonl> --output <directory> --java-classpath <classpath>
--typescript-library <model-library/index.js>` compiles the adjacent Java bridge and runs both
libraries. Use the native profile and Java 17, with the freshly built validation/model classes and
their resolved runtime dependencies on the classpath; use the current TypeScript distribution.
`compare --values <values.jsonl> --java <java.jsonl> --typescript <typescript.jsonl>
--output <summary.json>` can compare completed runs again. Missing output or any disagreement fails.
The source lane checks each language against the original, so identical loss in both cannot pass.

Raw values remain in the requested local directory; console output and comparison summaries contain
aggregate counts and row numbers. The manifest records input/bundle hashes and the Java classpath.
This is a semantic replay of cached JSON: it cannot recover wire duplicates or rounding that occurred
before caching, and it is not a production repair or a replacement for model/YAML round-trip tests.

The 2026-10-18 replay covered 302,409 retained artifacts (4,833 templates, 5,306 elements, 141,690
fields and 150,580 instances), containing 22,734,779 strings. Java and TypeScript agreed on all
1,204,125 distinct scalar inputs: 212,036 text, 709,913 identifier, 281,779 timestamp, 335 numeric
and 62 regex cases. Both rejected the same 243 distinct historical identifiers (390 occurrences).
No identifiers were rewritten. All 401 sampled JSON source round-trips preserved exact values and
string/key identity. Evidence is under `.cedar/audits/2026-10-18-policy-replay/`; these are retained
cache results, not a fresh inventory of the current production deployment.

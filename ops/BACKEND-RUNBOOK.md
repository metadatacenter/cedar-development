# CEDAR Backend Runbook

Operating guide for native CEDAR, backend contracts, builds, CI, tests and stored-artifact audits.
Open work belongs in [BACKEND-ROADMAP.md](BACKEND-ROADMAP.md).

Paths beginning `ops/` are relative to `"$CEDAR_HOME/cedar-development"`. See the
[runbook index and command conventions](../README.md#find-a-runbook) for other workflows.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Configure or start a native stack | [Environment](#environment-select-the-native-mode-first), [bring-up](#bring-up-sequence) |
| Restart, inspect health, ports or logs | [Native controller](#the-controller-cedarcli-native), [ports](#port-map), [troubleshooting](#troubleshooting) |
| Manage artifact routes, permissions or folder deletion | [Artifact routes](#artifact-route-ownership), [permissions](#artifact-and-folder-permissions), [recursive deletion](#recursive-workspace-folder-deletion) |
| Diagnose timeouts, locks, outboxes or queued work | [Rate limits](#authenticated-user-rate-limits), [outbound bounds & locks](#bounding-outbound-calls), [queues & rebuilds](#the-redis-queues-and-where-failed-permission-events-go), [log backlog](LOG-QUEUE-RUNBOOK.md) |
| Check REST API, versioning, writes, health or DOI contracts | [REST contracts](#how-the-rest-api-changes), [versioning](#artifact-versioning-contract), [writes & health](#artifact-write-and-diagnostic-contracts), [DOIs](#doi-records) |
| Inspect identifier, YAML, meta-schema or text/numeric rules | [Identifiers](#identifiers-what-a-client-sends-and-what-the-server-fills), [YAML & model parity](#yaml-is-a-native-artifact-format), [text & identifier contract](#shared-text-and-identifier-contract) |
| Build, run local CI or check dependencies & toolchain | [Building](#building-cedar), [CI & local CI](#continuous-integration), [dependency & framework state](#dependency-and-framework-state) |
| Run unit, integration, search or whole-stack smoke tests | [Testing decision table](TESTING-RUNBOOK.md#choose-checks-for-the-change), [default test environment](#default-test-environment), [search corpus](#search-corpus-tests), [whole-stack smoke](#end-to-end-smoke-test-opse2e) |
| Verify reusable value constraints, coverage or mutation | [Reusable value constraints](#reusable-value-constraints), [code coverage](#code-coverage), [mutation testing](#mutation-testing) |
| Run k6 REST load tests or production-scale benchmarks | [REST performance](#rest-performance-testing), [the large store](#the-large-store), [integration matrix](#integration-coverage-matrix) |
| Audit or snapshot stored production artifacts | [REST inventory](#auditing-production-artifacts-through-rest), [snapshots](#keeping-a-snapshot-of-production), [library validation](#validating-every-stored-artifact-with-the-library) |
| Compare Java and TypeScript artifact handling or RDF export | [Corpus gates](#comparing-the-two-model-libraries), [snapshot audit](#reading-every-artifact-with-both-libraries), [schema matrix](#comparing-both-schema-libraries-over-the-full-stored-corpus), [YAML round trip](#round-tripping-every-instance-through-yaml), [RDF export](#comparing-titanium-and-cee-rdf-export) |
| Check template impact or repair stored defects | [Template impact](#ordinary-write-normalization-and-template-impact), [Mongo/tree patcher](#patching-stored-artifacts-opsartifactscedar_artifact_patchpy), [REST population repair](#repairing-a-defect-across-the-stored-population) |
| Docker or hybrid operation | [Docker runbook](DOCKER-RUNBOOK.md) |
| Publish a train, release or deploy | [Build trains](BUILD-RUNBOOK.md), [releases](RELEASE-RUNBOOK.md), [deployment](DEPLOYMENT-RUNBOOK.md), [production migrations](PROD-DEPLOY-RUNBOOK.md) |
| Frontends, terminology store/differential corpus or MCPs | [Frontend](FRONTEND-RUNBOOK.md), [terminology & differential corpus](TERMINOLOGY-RUNBOOK.md#terminology-differential-testing-corpus), [MCP](MCP-RUNBOOK.md) |

## Architecture

Three tiers:

- **Infrastructure** — Keycloak (auth), MongoDB, MySQL, Neo4j, Redis, OpenSearch (search index),
  and nginx (TLS termination + reverse proxy for `*.metadatacenter.orgx`). In native-develop these
  are host services managed by the native infrastructure scripts. Docker mode owns containerized
  infrastructure; hybrid mode owns the Docker backend and native frontends. The three supported
  modes deliberately do not include native JVMs over an independently assembled Docker data tier.
- **Microservices** — eleven Dropwizard JVMs, one per `cedar-<name>-server` repo. Each is launched as
  `java -jar cedar-<name>-server-application-<version>.jar server .../config.yml`.
- **Frontends** — Angular Workspace (`cedar-workspace`, port 4201, `https://workspace.metadatacenter.orgx`)
  and Template Designer (`cedar-template-designer`, port 4202, `https://designer.metadatacenter.orgx`)
  are the primary CEDAR web applications, alongside OpenView, Monitoring, Bridging and Content (with the
  legacy AngularJS monolith `cedar-template-editor` still on port 4200 in the local reactor). See the
  [frontend runbook](FRONTEND-RUNBOOK.md#modern-split-workspace) for current host implementation
  and the [production runbook](PROD-DEPLOY-RUNBOOK.md) for production routing.

## Environment: Select the Native Mode First

Begin by checking which topology owns the machine. If no mode is selected, select `native` once.
That loads and validates the native profile internally, pins Java 21 for its child processes, and
records the selection without starting anything. Later native commands work from a bare shell;
direct shell scripts still require the profile to be sourced explicitly.

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli mode
```

If no mode is set, select `native` and name the host's environment profile:

```bash
cedarcli mode native --profile develop
```

`--profile` takes `develop` for a workstation or `server` for a staging or production host, and is
required because the two differ in ways nothing can safely guess. The choice is recorded in
`.cedar/mode.json`, and `cedarcli env status` shows it. A host that selected its mode before
profiles existed adds the missing profile with the same command in place without stopping anything.

One versioned file serves every native host,
`cedar-development/bin/templates/cedar-profile-native.sh`, read straight from the checkout. It takes
`CEDAR_PROFILE` as its only input and derives everything else from `CEDAR_HOME`, from this
installation's own `set-env-external.sh` and `set-env-internal.sh`, and from `uname -s` for the
infrastructure aliases. `develop` builds the frontends locally, targets `local`, and bypasses
Keycloak TLS verification for the reason below; `server` serves built payloads, targets `server`,
and verifies certificates. Selecting a mode validates what the profile produced and refuses a server
whose environment carries the TLS bypass or whose credentials are still `changeme` placeholders.

If `cedarcli mode` reports `docker` or `hybrid`, stop the components owned by that topology and
clear the mode before selecting native (see [Docker prerequisites](DOCKER-RUNBOOK.md#prerequisites)).
Do not select a second mode over a running deployment.

For a direct script, Maven or npm invocation that needs CEDAR variables, load the native profile
matching `cedarcli env status` into the calling shell:

```bash
export CEDAR_HOME=$HOME/CEDAR
export CEDAR_PROFILE=develop  # use server on a staging or production host
source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
```

This prepares the shell without changing the CLI's persisted mode. CLI commands need only
`CEDAR_HOME` and load the selected profile themselves.

Use JDK 21 for direct Java or Keycloak commands outside `cedarcli`. The build refuses any other
major version. OpenSearch 2.19 and Neo4j 5.26 support nothing newer than 21. On macOS:

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 21)
```

The native controller and `cedarcli` select JDK 21 for managed processes.

**Keycloak TLS verification is secure by default.** Both the bearer-token client that fetches realm
JWKS and the admin client that sends the CEDAR administrator password use the JVM truststore and
hostname verification unless `CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS=true`. That flag is a
development-only escape hatch: the native `develop` profile sets it because its locally issued
`.orgx` leaves are not installed in the workstation JVM truststore. Docker images import the CEDAR
development CA and leave the flag unset. Never set it in staging or production; ensure the JVM
truststore contains the Keycloak issuer CA, leave the flag absent or `false`, and verify both token
verification and an admin operation after deployment.

**MySQL TLS verification and connection timezone are profile-controlled.** Both `messagingServer`
and `dbLogging` in `cedar-main.yml` default to `sslMode: "${CEDAR_MYSQL_SSL_MODE:-VERIFY_CA}"`,
`allowPublicKeyRetrieval: "${CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL:-false}"`, and
`serverTimezone: "${CEDAR_MYSQL_SERVER_TIMEZONE:-UTC}"`, with optional custom truststore settings
(`CEDAR_MYSQL_TRUSTSTORE_URL`, `CEDAR_MYSQL_TRUSTSTORE_PASSWORD`, `CEDAR_MYSQL_TRUSTSTORE_TYPE`)
when the MySQL or MariaDB server CA is not installed in the JVM's default truststore. A native
`server` profile leaves `CEDAR_MYSQL_SSL_MODE` and `CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL` unset so
servers always verify the database CA and refuse untrusted certificates. **Developer exception:**
both `cedar-profile-native.sh` (`develop` branch) and `cedar-profile-docker.sh` default
`CEDAR_MYSQL_SSL_MODE` to `REQUIRED` because local Homebrew MySQL and `cedar-infra-mysql` generate
self-signed CAs; TLS encryption stays enabled and `allowPublicKeyRetrieval` remains `false`.
Deployments carrying pre-upgrade rows stored in Pacific time set
`CEDAR_MYSQL_SERVER_TIMEZONE="America/Los_Angeles"` in their `set-env-internal.sh` until those
rows are converted. Verify the policy from `cedar-development` with:

```bash
../cedar-cli/.venv/bin/python -m unittest ops.tests.test_mysql_tls_timezone_policy
```

**Unified `INFO` default logging and bounded log files.** All 11 shipped microservice `config.yml`
files set `org.metadatacenter: "${CEDAR_LOG_LEVEL:-INFO}"` with no package-wide `DEBUG` loggers;
override `CEDAR_LOG_LEVEL` temporarily when investigating a service. All 22 file appenders across
the 11 servers (`dropwizard.log` and `access.log`) enforce one size-and-time rolling policy:
`archivedLogFilenamePattern` with `.%i.log.gz`, `maxFileSize: 100MiB`, `totalSizeCap: 2GiB`, and
`archivedFileCount: 30`. Verify the policy from `cedar-development` with:

```bash
../cedar-cli/.venv/bin/python -m unittest ops.tests.test_logging_policy
```

**A server never changes its relational schemas at startup.** Messaging, monitor and worker open the
messaging and log databases through Hibernate, controlled by `CEDAR_MYSQL_SCHEMA_ACTION`.
`cedar-main.yml` defaults it to `validate`: Hibernate compares each mapped table and column with the
database, issues no DDL, and stops startup on any mismatch. The native `develop` profile, Docker
profile and test environment set `update` because they build both schemas from empty databases. A
staging or production host sets nothing, so schema changes reach it only as reviewed SQL run before
services start (see [Database Migrations](PROD-DEPLOY-RUNBOOK.md#7--database-migrations)).

The three applications ship a fallback of `update` in `hibernate.properties`. Each depends on
`CedarHibernateBundle` passing the explicit schema action from `cedar-main.yml` to Dropwizard.
A competing JPA schema action can override that setting. If a check fails, inspect
`messagingServer.properties` for Messaging and `dbLogging.properties` for Monitor and Worker.

Release Tooling CI checks the shared defaults, application resources, bundle registration and
profiles. It runs the profiles in a temporary home with empty installation files. Each service's
inherited configuration test checks its classpath, and `CedarHibernateBundleTest` checks the
properties Dropwizard receives. These tests do not connect to a database or inspect a deployed
host. To run the policy from `cedar-development` with the sibling checkouts present, use

```bash
../cedar-cli/.venv/bin/python -m unittest ops.tests.test_hibernate_schema_action_policy
```

### A Configuration Entry Nothing Reads

Every place a CEDAR setting can be written is held to a reader at startup or in a build:

- **Service YAML and overrides.** A service refuses to start when its `config.yml`, `cedar-main.yml`
  or `cedar-search.json` holds an entry binding to no property. System properties override entries
  strictly too: `-Dcedar.config.<path>=<value>` overrides `cedar-main.yml` (for example
  `-Dcedar.config.host=example.org`), and `-Dcedar.search.<path>=<value>` overrides
  `cedar-search.json`; an unbound override stops startup. Direct JVM properties such as
  `-Dcedar.terminology.*` sit outside both prefixes. Inside `cedar-search.json`, OpenSearch itself
  refuses unknown index settings or mapping parameters at index creation.
- **Environment and frontend checks.** `ops/checks/check_profile_env.py` (run in `ops/tests` CI)
  fails on any variable exported (even commented out) by `bin/templates` or
  `bin/util/set-env-generic.sh` that neither `CedarEnvironmentVariable`, `cedarcli`, Docker sources
  nor a `cedar-development` script reads. `ops/checks/check_docker_env.py` enforces the same rule on
  containers. Template Editor, Workspace, Template Designer host and OpenView each test that every
  configuration key, `version.js` global and embedded component key has a reader.

### CORS Allowed Origins (`CEDAR_CORS_ALLOWED_ORIGINS`)

The shared Dropwizard CORS filter reads `CEDAR_CORS_ALLOWED_ORIGINS` as a comma-separated list of
Jetty origin patterns (no paths or trailing slashes). An unset or blank value retains the historical
`*` compatibility default. The filter sets `allowCredentials` explicitly. A list of exact origins
enables credentials. One entry containing a wildcard, either `*` alone or a pattern such as
`https://*.example.org`, turns credentials off for the whole list, including its exact origins. Keep
wildcards out of a list whose origins need credentials.

Set the variable before starting or restarting backend services, after inventorying every legitimate
browser origin (Workspace, Designer, OpenView, Monitoring, Bridging, and the monolith if still
active). On staging or production, prove both positive origins and a deliberately unlisted negative
control:

```bash
export CEDAR_CORS_ALLOWED_ORIGINS='https://workspace.example.org,https://designer.example.org,https://openview.example.org'
# restart backend services, then verify:
cd "$CEDAR_HOME/cedar-development/ops/e2e"
CEDAR_WORKSPACE_PREVIEW=https://workspace.example.org \
CEDAR_DESIGNER_PREVIEW=https://designer.example.org \
CEDAR_RESOURCE_API=https://resource.example.org \
CEDAR_CORS_REJECT_ORIGIN=https://not-authorized.example.org \
npm run smoke:split:deployment
```

The smoke fails if any configured frontend loses its exact echoed origin or if the unlisted origin
receives `Access-Control-Allow-Origin`.

## Bring-Up Sequence

```bash
# cedarcli loads the native profile and starts infrastructure, services, and frontends.
cedarcli native start all
cedarcli native status

# Log in (/etc/hosts must map *.metadatacenter.orgx to 127.0.0.1)
open https://workspace.metadatacenter.orgx    # test1@test.com / test1   (also test2@test.com / test2)

# After confirming a current frontend reactor selection, run every smoke tier:
cedarcli test e2e
```

`cedarcli native start all` starts infrastructure and applications headlessly, each with a PID file
and log. Login and smoke remain separate steps. If frontend inputs have changed or no verified
runtime selection exists, run `cedarcli build frontends` to build, check, redeploy and smoke them; a
standalone smoke run does not establish component freshness (see
[the reactor contract](FRONTEND-RUNBOOK.md#the-reactor)).

`start` adopts services already listening; use `cedarcli native restart all` to redeploy running
applications with fresh binaries. Start waits for infrastructure, then launches and polls
applications together, reporting `ready <name>` on success or removing failed launches with the tail
of their log. `CEDAR_START_READY_TIMEOUT` bounds the group wait (default 240 s), and
`CEDAR_HEALTH_PROBE_TIMEOUT` bounds one probe (default 5 s).

A microservice is ready when its admin `/healthcheck` passes. A frontend is ready only when
`ops/runtime/frontend_ready.py` loads its page together with every same-origin script, module
preload, stylesheet and static module import (preventing Gulp or Vite from reporting ready while
still writing or optimizing assets). Start/restart queries each dev server on its own port (required
for hybrid mode before Docker nginx is up); `cedarcli build frontends` queries through nginx at
`https://<name>.$CEDAR_HOST` verified against `$CEDAR_CA_HOME/ca.crt` (`ui-content` is always
queried on its own port because native nginx serves `content.$CEDAR_HOST` directly from the
checkout). `CEDAR_FRONTEND_READY_REQUEST_TIMEOUT` bounds one request (default 10 s). A frontend
that answers its root but never serves its page is left running for inspection while start fails.

A listening service still booting reports `starting`; a probe exceeding its deadline reports `slow`.
Both fail `cedarcli native health`, and smoke waits for warming services before refusing.
Terminology health does not fetch BioPortal's catalogue; remote provider outages surface on affected
API calls rather than process readiness.

## The Containerized Stack

Use [DOCKER-RUNBOOK.md](DOCKER-RUNBOOK.md) for Docker and hybrid operation. Docker owns separate
data volumes but shares host ports with native services; stop the current topology before switching
modes. The supported hybrid is a Docker backend with native frontends.

| Task | Procedure |
| --- | --- |
| Change topology without port collisions | [Prerequisites](DOCKER-RUNBOOK.md#prerequisites) |
| Build images from current Java sources | [Local build](DOCKER-RUNBOOK.md#checked-out-java-source-explicit-local-build) |
| Run native frontends over Docker | [Hybrid operation](DOCKER-RUNBOOK.md#optional-hybrid-native-frontends-through-docker-nginx) |
| Migrate individual stores for diagnostics | [Legacy diagnostic split](DOCKER-RUNBOOK.md#legacy-diagnostic-split-native-servers-against-containerized-infrastructure) |
| Verify the deployment | [Health](DOCKER-RUNBOOK.md#health-gate), [REST](DOCKER-RUNBOOK.md#rest-acceptance-gate), [browser](DOCKER-RUNBOOK.md#browser-acceptance-gate) |
| Stop or return to native | [Stop and preserve data](DOCKER-RUNBOOK.md#stop-restart-and-preserve-data) |

Terminology catalog, index and routing configuration — including Docker's `terminologyStore.*`
mapping through `CEDAR_JAVA_OPTS` — are owned by [Serving the Store](TERMINOLOGY-RUNBOOK.md#serving-the-store).
On development builds after 3.0.11 inspect both `terminology-store` and `search-index`.
With fallback enabled a healthy process may still report that its local store is unusable.
Check named-source and unrestricted search independently.

## The Controller: `cedarcli native`

`cedarcli native` manages the 11 microservices and seven frontends as background processes
(non-restarting submitted `launchd` jobs on macOS; `nohup` children elsewhere), never opening iTerm
or Terminal windows. Each process logs to `$CEDAR_HOME/log/` with its PID in
`$CEDAR_HOME/log/run/`. The controller resolves `JAVA_HOME` to JDK 21 (refusing any other JDK),
adds `/opt/homebrew/bin` to `PATH`, and sources the selected profile itself.

`ops/runtime/cedar-services.sh` is the implementation behind `cedarcli native`; call the CLI for
lifecycle operations so they acquire the shared local-stack lock (also shared with frontend
deployment, whole-stack smoke and UI capture). Conflicting operations print the holder's PID and
wait; reactor calls are reentrant; `status`, `health`, `watch` and `logs` never wait.

When the shell alias is unavailable, invoke the CLI headlessly via its shell entry point (which
activates its virtualenv, loads the persisted mode/profile and pins JDK 21):

```bash
export CEDAR_HOME=$HOME/CEDAR
bash "$CEDAR_HOME/cedar-cli/cli.sh" <command>
```

Common lifecycle commands:

```bash
cedarcli native start all                       # infra + microservices + frontends
cedarcli native start infra                     # or: backends, microservices, frontends
cedarcli native start microservice <name>       # artifact, bridge, group, resource, …
cedarcli native start frontend <name>           # main, workspace, designer, split-frontends, openview, …
cedarcli native stop all                        # same shapes as start
cedarcli native restart all                     # managed applications; infrastructure stays running
cedarcli native restart microservice repo
cedarcli native restart microservices
cedarcli native restart frontend openview
cedarcli native restart frontends
cedarcli native status                          # grouped table: PID / port / health / binary / error-count
cedarcli native watch                           # auto-refreshing status
cedarcli native logs <name>                     # tail -f a service log
cedarcli native health                          # exit 0 only if all healthy
cedarcli native health --group microservices    # on servers serving static frontend payloads via nginx
```

For compatibility, `restart` also accepts flat lists (`restart repo ui-openview`) and no-argument
`restart`. Hybrid mode permits only frontend targets. If one service refuses to stop (for example a
foreign port owner), `restart` reports it, refuses its start, starts the remaining services, and
exits non-zero.

**Frontends and dependency freshness.** Frontends carry a `ui-` internal prefix (`ui-main`,
`ui-workspace`, `ui-designer`, `ui-openview`, `ui-content`, `ui-monitoring`, `ui-bridging`) to stay
distinct from microservices (`openview`, `monitor`, `bridge`); `cedarcli native start|stop|restart
frontend <name>` omits the prefix. Starting `workspace` and `designer` beside `main` does not alter
nginx routing. After modifying local nginx configuration, install the canonical `no-store` dev cache
policy so Gulp/Angular dev servers cannot serve stale bytes under stable filenames:

```bash
bash "$CEDAR_HOME/cedar-development/ops/runtime/install-local-frontend-cache-policy.sh"
```

AngularJS apps add a per-load RequireJS cache key in development and use their Git commit in server
payloads (`CEDAR_VERSION_MODIFIER` distinguishes two server builds from the same commit). Each
managed Angular start clears `.angular/cache` and uses its project-local Angular CLI (`ui-content`
retains host-CLI fallback).

Before starting or stopping anything on restart, the controller refuses any frontend whose
`node_modules` predates its `package-lock.json` (and any microservice missing its jar or config),
leaving the old process running rather than causing an outage. After a release rewrites lockfiles,
opt into dependency installation explicitly:

```bash
cedarcli native start --refresh-dependencies frontends
cedarcli native restart --refresh-dependencies all
```

**Reading `cedarcli native status` (`PID` and `BINARY` columns).**

- **Health probe:** Dropwizard admin `/healthcheck` (200 healthy, 500 unhealthy) for microservices;
  HTTP root success for frontends (an Angular compile error returns 404 → `UNHEALTHY`).
- **`PID` ownership:** An occupied port is never assumed owned. `~pid` marks a verified CEDAR
  process started outside the controller (safe for `stop`/`restart` to adopt); `docker` marks a
  Docker container (with `internal` port for private `artifact` — check health with
  `cedarcli docker status`); `!pid` marks a genuinely foreign listener. Lifecycle commands refuse to
  touch `docker` or `!pid` processes. On macOS, the controller follows `launchd` restarts by job.
- **`BINARY` freshness:** Each microservice runs from a copy in `$CEDAR_HOME/log/run/jars/` so
  in-place Maven rebuilds cannot corrupt running JVMs. `STALE` means a newer jar exists on disk than
  the running copy; `MISSING` means no jar exists for the configured `CEDAR_VERSION`.
- **Commit and library stamps:** `cedar-parent` stamps every jar at
  `META-INF/cedar/<artifactId>.git.properties`, and shaded server jars retain every embedded CEDAR
  module's stamp. A jar is behind if its stamp differs from `develop`, lacks a stamp, predates the
  reflog arrival time of `cedar-parent`'s head, or embeds different library class checksums than the
  latest local build (dirty working trees are marked dirty). `cedarcli test e2e` refuses any
  `STALE`, `MISSING`, behind or container-served row (giving purely warming services up to five
  minutes). Remedy: `cedarcli build java` followed by `cedarcli native restart`.
- **CEE bundle freshness (`ui-main` and `ui-workspace`):** In `develop`, a local reactor tarball
  counts as `current` when its SHA-256 matches the reactor reference, npm records that exact
  tarball, and both installed and served bundles match byte for byte. Otherwise `STALE` means the
  served CEE bundle disagrees with `package-lock.json`; reinstall and recopy:

```bash
(cd "$CEDAR_HOME/cedar-template-editor" && npm ci && npx gulp copy:cee)
(cd "$CEDAR_HOME/cedar-workspace" && npm ci && npm run copy:cee)
```

Always confirm every row reads `current` — not merely `healthy` — before trusting a verification
gate.

## Port Map

| Service | app | admin | | Service | app | admin |
|---|---|---|---|---|---|---|
| artifact | 9001 | 9101 | | messaging | 9012 | 9112 |
| repo | 9002 | 9102 | | openview | 9013 | 9113 |
| terminology | 9004 | 9104 | | monitor | 9014 | 9114 |
| user | 9005 | 9105 | | bridge | 9015 | 9115 |
| resource | 9007 | 9107 | | ui-main (gulp) | 4200 | — |
| *(retired impex)* | *(9008)* | *(9108)* | | ui-workspace (Node/Angular) | 4201 | — |
| group | 9009 | 9109 | | ui-designer (Node preview) | 4202 | — |
| worker | 9011 | 9111 | | Keycloak | 8080 / 8443 (https) | — |

Auxiliary Angular frontends (`ng serve`): `ui-openview` 4220, `ui-content` 4240, `ui-monitoring`
4300, `ui-bridging` 4340.

Admin port = app port + 100; health check at `http://127.0.0.1:<admin>/healthcheck`. Admin
connectors bind `127.0.0.1` natively and stay unpublished inside Docker containers (do not publish
`91xx` ports in Compose). The same report is served on each application port at `/healthcheck`,
requiring `monitorManager` for Monitor's cross-service health page.

**Read-only Monitor access.** Every Monitor route needs `MONITOR_READ`, which only the
`monitorManager` role grants. The `monitorViewer` super role maps to that role alone, giving a user
Monitor access without any administrative role. Grant it opt-in alongside `normal` (never instead of
it): add the `monitorViewer` realm role in Keycloak, then run
`cedarat userProfile-updateAll-updatePermissions` so CEDAR materializes the permission onto the user
record. Remove the realm role and rerun the task to revoke it. Older realms need the
`monitorViewer` realm role created once by hand (current realm imports carry it). Read-only access
still includes the Log Explorer and user/resource info pages.

**Browser Category administration (`categoryAdmin`).** Creating top-level categories and managing
any category branch from the browser requires `categoryPrivilegedAdministrator`. The `categoryAdmin`
super role maps to that role alone, giving a human user full Category administration in Workspace
without granting other system-admin roles. Grant it opt-in alongside `normal` (never instead of it):
add the `categoryAdmin` realm role in Keycloak, then run
`cedarat userProfile-updateAll-updatePermissions` so CEDAR materializes the permission onto the user
record. Remove the realm role and rerun the task to revoke it. Older realms need the `categoryAdmin`
realm role created once by hand (current realm imports carry it).

**Retired `cedar-impex-server` and `ImpexExportAll`/`ImpexImportAll`.** `cedar-impex-server` is
retired (ports 9008/9108/9208 unassigned; `POST /command/import-cadsr-forms` removed; see
[PROD-DEPLOY-RUNBOOK.md](PROD-DEPLOY-RUNBOOK.md) for host upgrade cleanup). `cedar-admin-tool`
retains `ImpexExportAll` and `ImpexImportAll` for complete repository export/restore: an artifact
missing from the document store exports with `null` and exits non-zero, and `ImpexImportAll` reads
every archive before emptying either store so it refuses such an export untouched.
The standalone form translator and direct caDSR importer live in
[`cedar-adapters/cadsr`](https://github.com/metadatacenter/cedar-adapters/tree/main/cadsr), outside
the core build and release train.

## Troubleshooting

- **Browser blocks login with a cert error, but `curl` works** → the local TLS **leaf certs
  expired**. The `*.metadatacenter.orgx` sites are served by nginx with self-signed leaves issued by
  the CEDAR CA. The CA lives in `$CEDAR_CA_HOME` (`$HOME/CEDAR/CEDAR_CA`), is valid ~10 years,
  and is already trusted in your login keychain — but the **leaves last only ~824 days** and Chrome
  hard-blocks an expired cert (won't even offer "proceed"). `curl -sk https://workspace.metadatacenter.orgx/`
  still returns 200 because `-k` ignores expiry, which is the tell. Diagnose:

  ```bash
  echo | openssl s_client -connect workspace.metadatacenter.orgx:443 -servername workspace.metadatacenter.orgx 2>/dev/null \
    | openssl x509 -noout -dates
  ```
  Fix — re-issue every subdomain leaf from the existing CA and reload nginx (do **not** regenerate
  the CA itself: `cert ca` would force re-adding it to the keychain; only the leaves expire):

  ```bash
  export CEDAR_HOME=$HOME/CEDAR
  CEDAR_CA_HOME=$CEDAR_HOME/CEDAR_CA
  SSL=/opt/homebrew/etc/nginx/cedar/ssl
  cp -r "$SSL" /tmp/cedar-ssl-backup                          # optional reversible backup
  cedarcli cert setup                                          # safe to repeat; preserves CA state
  cedarcli cert domains --force                                # renew all leaves (SAN preserved, 824 days)
  for d in "$CEDAR_CA_HOME"/certs/*/; do sub=$(basename "$d"); tgt="$SSL/$sub"; [ -d "$tgt" ] || continue;
    crt=$(ls "$d"*.crt | head -1); cp "$crt" "${crt%.crt}.key" "$tgt/"; done
  sudo "$(brew --prefix)/bin/nginx" -s reload                 # nginx master runs as root -> needs sudo
  ```
  Notes: `cedarcli cert domains` writes to `$CEDAR_CA_HOME/certs/<subdomain>/`, while nginx reads
  from `$SSL/<subdomain>/` — hence the copy step. Omitting `--force` protects existing leaves from
  accidental replacement; renewal writes atomically and preserves CA issuance history.

- **Homebrew refuses to install or start MongoDB** → `Refusing to load formula
  mongodb/brew/mongodb-community@8.0 from untrusted tap mongodb/brew`. Trust both formulas (or the
  whole tap with `brew trust mongodb/brew`):

  ```bash
  brew trust --formula mongodb/brew/mongodb-community@8.0
  brew trust --formula mongodb/brew/mongodb-community
  ```
  Until then `startmongo.sh` starts `mongod` directly and `stopmongo.sh` stops it.

- **Orphaned embedded `mongod` processes from aborted Java or PIT test runs** → a `mongod` under
  `~/.embedmongo` with parent PID 1 is an orphan whose ephemeral loopback port can collide with a
  wildcard listener on macOS. Every test-bearing Maven command run via `cedarcli` refuses to start
  while an orphan exists (and release preflight fails on orphans). Inspect and remove orphans
  without touching native MongoDB or live test runs:

  ```bash
  cedarcli test status
  cedarcli test cleanup          # stops orphans only; add --all only to stop live test mongods too
  ```

- **Keycloak won't start, or `UnitOfWorkAwareProxyFactory` fails in non-interactive shells** → wrong
  JDK (machine default JDK instead of 21). Symptom: `Failed to start caches … getSubject is
  supported only if a security manager is allowed`. Export
  `JAVA_HOME=$(/usr/libexec/java_home -v 21)` in scripts and background commands outside `cedarcli`.
  For Keycloak startup errors, inspect `$CEDAR_KEYCLOAK_HOME/log/cedar-console.log` (the launcher
  detaches stdin/stdout there so CLI cancellation cannot kill a healthy Keycloak).

- **Legacy core OpenSearch (Homebrew) stuck in `error`, port 9200 closed** → Homebrew's `openjdk`
  breaks OpenSearch 2.19 (`JvmErgonomics` parse failure). Point launchd at JDK 21 (or move to the
  locked `cedar-opensearch` formula under [Native Infrastructure Pinning](#native-infrastructure-pinning-opensearch-mongodb-mysql)):

  ```bash
  launchctl setenv OPENSEARCH_JAVA_HOME "$(/usr/libexec/java_home -v 21)"
  brew services restart opensearch
  # verify: nc -z 127.0.0.1 9200 && curl -s localhost:9200/_cluster/health
  ```
  `launchctl setenv` lasts the login session; add a login item for permanence (brew regenerates its
  plist).

- **Profile vars empty** → you sourced `cedar-profile-native.sh` before exporting `CEDAR_HOME`.
  Export `CEDAR_HOME` first.

- **Microservice shows `down` with no jar, or dies with `no main manifest attribute`** → either
  never built, or built as a thin jar without the shade step (for example after rebuilding against a
  stale `cedar-parent`). Build in dependency order (`cedar-parent` → `cedar-microservice-libraries`
  → servers) via `cedarcli build java`, or rebuild the one server and start it:

  ```bash
  mvn -o -f "$CEDAR_HOME/cedar-<name>-server/pom.xml" clean install -DskipTests
  cedarcli native start microservice <name>
  ```

- **Maven build "succeeds" but code didn't change, or a wait loop hangs forever** → never pipe `mvn`
  through a reader that closes early (`head`, `grep -m`): SIGPIPE can kill `mvn` mid-reactor while
  the shell exits 0. Redirect full output to a file without `-q` (`-q` hides `BUILD SUCCESS`) and
  grep the file afterward. Avoid `pgrep -f` patterns that match your own wait loop; verify target
  jar mtime directly when a wait outlives its expected cost.

- **Test fails with `Failed to bind to 0.0.0.0:90xx` while the dev stack is up** → every booted
  test must override app/admin ports to `0` via `CedarEnvironmentSource.setOverride(...)` and read
  `DropwizardTestSupport.getLocalPort()`. In-process stubs must bind `127.0.0.1:0`; port `1` is
  reserved for deliberately unavailable dependencies.

- **PFAS lookups return `503` and bridge `comp-tox` health reports registry not loaded** → upstream
  EPA CTX API outage. Confirm with the same call the bridge makes:

  ```bash
  curl -sS -D- -o /dev/null -H 'Accept: application/json' -H "x-api-key: $CEDAR_COMP_TOX_API_KEY" \
    'https://comptox.epa.gov/ctx-api/chemical/list/chemicals/search/by-listname/PFASSTRUCTV6'
  curl -sk http://localhost:9115/healthcheck \
    | python3 -c 'import sys,json;print(json.load(sys.stdin)["comp-tox"]["message"])'
  ```
  The bridge intentionally stays **healthy** (reporting, not gating) while retrying with exponential
  backoff up to ten minutes, and returns `503` with `Retry-After` on the two PFAS endpoints only.

- **Whole stack is green, but real requests 500 (`NoClassDefFoundError`) or behave like older code**
  → a backend service is **`STALE`** (or running a partial/unshaded jar). `health` cannot detect
  stale binaries. Check and restart stragglers:

  ```bash
  cedarcli native status | grep STALE || echo "every service current"
  cedarcli native restart microservice <name>
  ```
  If the jar on disk is suspect, verify it is a full fat jar (~130 MB, `unzip -l <app>.jar | grep -c
  RemovalCause` non-zero) and rebuild with `clean`.

## Folder and artifact request addresses

New clients retain the type in every folder and artifact selector: `folders/<uuid>`,
`templates/<uuid>`, `template-elements/<uuid>`, `template-fields/<uuid>` and
`template-instances/<uuid>`. A REST path already includes its collection (`/templates/<uuid>`); a
query or command body uses the full selector, such as `folder_id=folders/<uuid>` or
`{"@id":"templates/<uuid>","targetFolderId":"folders/<uuid>"}`. URL-encode parameter values
normally.

The microservice resolves selectors against its configured repository base before lookup and
authorization; nginx does not reconstruct identity. Existing encoded full-IRI requests remain
supported indefinitely, and OpenView accepts both forms for folders and artifacts.

This is an HTTP addressing contract, not a JSON-LD rewrite: stored `@id`, `schema:isBasedOn` and
other references retain full IRIs. Preserve full `.net` and foreign-host identities until an
explicit migration changes stored identity — never manufacture an `.org` identity for a stored
`.net` artifact. Users, groups, categories and vocabulary IRIs are outside this contract. Both
request forms use identical permission and revision checks.

## API-Key Credentials and Management Identifiers

An API key has two identifiers with separate roles: its secret `key` (sent in
`Authorization: apiKey <key>`) and its non-secret management handle `id` (returned in the user
profile). Regenerate or delete keys through the user server using the handle only:

```text
POST   /users/{user_id}/api-keys/{id}/regenerate
DELETE /users/{user_id}/api-keys/{id}
```

`{user_id}` may be `me`. Never put the secret `key` in a URL (URLs land in access logs, browser
history, traces and monitoring). New keys receive an independent UUID preserved across regeneration.
Pre-existing keys expose a deterministic `legacy-<sha256>` management ID persisted on the next
profile write. Authentication still looks up the secret `key`.

## Artifact Route Ownership

Artifact document storage, validation, serialization and revisions belong to **artifact**; public
artifact operations and Neo4j ACL enforcement belong to **resource**. **Repo**, **openview**,
**monitor** and **bridge** never access artifact Mongo collections directly and never receive the
internal artifact service key:

- **Repo** delegates its four JSON-only bare-ID artifact GET routes to resource, forwarding caller
  credentials and request identity and preserving response bytes, status, `Content-Type`, `ETag`
  and `Vary`. Absent identifiers return 404; unauthorized reads return 403; resource outages fail
  closed with a sanitized 503. Repo retains Neo4j for shared authentication and requires resource
  host/port configuration.
- **OpenView** relays its four anonymous artifact reads and folder listing to resource's JSON-only
  anonymous endpoints (`GET /open/templates/{id}`, `/open/template-elements/{id}`,
  `/open/template-fields/{id}`, `/open/template-instances/{id}`, `/open/folders/{id}`), accepting
  bare IDs or encoded full IRIs. Resource enforces explicit or inherited openness alone (owner
  credentials and workspace grants cannot broaden `/open` reads). OpenView strips `Authorization`,
  cookies and service keys, follows no redirects, forces `Cache-Control: no-store`, forwards only
  declared folder-listing parameters (`resource_types`, `version`, `publication_status`, `sort`,
  `limit`, `offset`, refusing `page`/`pageSize`/`page_size`), and rewrites 200 `paging` links onto
  its own URL. Resource's `/open` routes are canonical for new clients; OpenView remains a relay
  for published links. OpenView retains Neo4j user services only for shared insight/server-report
  routes.
- **Monitor** obtains Mongo totals for `GET /resources/counts` via resource's
  `GET /monitor/artifact-counts` (which calls artifact with caller `MONITOR_READ` identity plus the
  service key). Counts are sequential (including graphless documents); downstream failures return a
  sanitized 503 rather than zeros. Operational health probes still hit artifact directly.
- **Bridge** reads source artifacts and the DataCite template and validates instances through
  resource using incoming caller authorization (never a stored API key). The configured DataCite
  template must exist in Neo4j and be readable by DOI users.

**Deployment boundary:** Every registered artifact business route requires
`X-CEDAR-Artifact-Service-Key` alongside end-user `Authorization` (only index/readiness,
operational reports and static API docs are exempt). Only **resource** and **worker** hold the
key; startup fails if artifact, resource or worker lacks a valid key (or if artifact has an invalid
previous key). The shared client sends the key only to the configured artifact origin, refuses
redirects, preserves correlation and conditional-write headers, and never accepts the key from an
incoming HTTP request. Keep artifact on the private backend network.

### Deploying and Rotating the Artifact Service Key

Initialize once per environment with `cedarcli env artifact-key init` (or
`cedarcli prod provision-artifact-key` on a native server host; see
[production provisioning](PROD-DEPLOY-RUNBOOK.md#provision-the-artifact-service-key-before-the-backend-deployment)).
It writes a random 256-bit key to `$CEDAR_HOME/.cedar/secrets/artifact-service.sh` (mode `0600`)
without printing it; repeating `init` leaves it unchanged.

- **Variables:** `CEDAR_ARTIFACT_SERVICE_API_KEY` (artifact, resource and worker only) and optional
  `CEDAR_ARTIFACT_SERVICE_PREVIOUS_API_KEY` (artifact only). The native launcher and Compose strip
  them from unrelated services/frontends, and config reports mask them. For multi-host deployments,
  distribute the same secret via your secret manager — never generate independent keys per host,
  never bake into images or commit, and keep production and development keys separate.
- **Rotation:** Run `cedarcli env artifact-key rotate`, distribute current + previous keys, and
  restart **artifact first** so it accepts both. Then restart **resource** and **worker** (recreate
  containers in Docker). After verifying callers and `cedarcli test e2e` — and confirming queued
  worker jobs have switched — run `cedarcli env artifact-key retire`, distribute, and restart
  artifact again. A second rotation is refused while a previous key remains active. Rotation does
  not affect end-user API keys or login tokens.
- **Rollback:** Leave credentials provisioned. If callers must revert to versions omitting the
  header, roll **artifact** back first; no database restoration is needed.

## Artifact and Folder Permissions

Authorization uses three cumulative roles: **Viewer** (read/list), **Editor** (content/metadata
updates, create/copy in folder, delete) and **Manager** (grant management, move, OpenView).
Ownership is tracked separately; an owner holds every Manager capability and alone may transfer
ownership. Every endpoint checks its specific required capability.

Neo4j stores canonical `VIEWER_ROLE`, `EDITOR_ROLE` and `MANAGER_ROLE` relationships for resources
(plus `CLASSIFIER_ROLE` for categories), and OpenSearch stores cumulative `viewer`, `editor` and
`manager` keys (legacy `CANREAD`/`CANWRITE` relationships and `read`/`write` keys are retired).
New grants to **Everyone** on a resource are restricted to Viewer; legacy Everyone-write data stays
readable so upgrades do not silently revoke access. On a category Everyone can also hold Classifier,
which opens that category and its descendants for any user to attach. The root category accepts only
Viewer for Everyone, since a role on the root reaches every category.

Attaching or detaching a category needs `updateResource` on the artifact and `attachCategory` or
`detachCategory` on the category. `GET /categories/tree` states the reader's role, ownership and
capabilities on each category. A new draft keeps the categories of the version it is drafted from; a
copy has none. `category_id` narrows search and `GET /folders/{id}/contents` to the artifacts in a
category or beneath it. Folders have no category, so neither lists one.

REST permission payloads use only `role` (`viewer`, `editor`, `manager`); legacy `permission`
(`read`/`write`) is rejected. Resource summaries expose `role` (strongest applicable grant, not
synthesized from ownership), `owner`, `capabilities` (resource-type-specific, e.g. `updateResource`,
`manageGrants`) and `availableActions` (state-dependent, e.g. `copyResource`, `publish`,
`createDraft`, `populate`, `enableOpenView`, `disableOpenView`). Legacy `currentUserRole` and flat
`can...` fields are removed.

ACL replacement never changes ownership. Transfer ownership (owner-only, to a different existing
user) via:

```text
PATCH /{collection}/{id}/permissions
If-Match: "<ACL revision>"

{"newOwnerId": "<user-id>"}
```

This atomically replaces `OWNS`, removes any direct role grant held by the new owner on that
resource, and advances the ACL revision without changing inherited grants. Missing `If-Match`
returns 428; stale ACL revision returns 412.

Conformance gates: `ResourcePermissionModelTest`, `WorkspacePermissionIntegrationTest`,
`WorkspacePermissionInheritanceIntegrationTest` (in `cedar-library-integration-tests`),
`ArtifactPermissionLevelMatrixTest`, `FolderPermissionLevelMatrixTest` and `SharingRoundTripTest`.

## Recursive Workspace folder deletion

Recursive deletion uses `GET /folders/{id}/deletion` to build a server-owned inventory, followed by
`POST /folders/{id}/deletion` with the returned `token` after explicit confirmation. Historical
`DELETE /folders/{id}` remains empty-folder-only.

- **Inventory and authority:** Traverses the graph without permission, version or publication
  filters (including root). Only the selected folder's explicit **owner** may plan or execute
  deletion (checked at inventory start/end and before each item delete, so ownership transfer halts
  it). Every descendant requires delete capability and type-specific delete permission; unreadable
  descendants are counted and redacted, and any item lacking delete permission or any protected
  home/system folder blocks deletion.
- **Template references:** Checked against Mongo via service-key-protected
  `POST /templates/deletion-references` (not search or graph counts). Instances inside the
  inventoried tree are internal and deleted before their templates; any instance outside the tree
  (even graphless or unreadable) is external and blocks deletion.
- **Confirmation and execution:** The confirmation token binds user, root, resource IDs, topology,
  content/graph revisions, permissions and reference IDs; the server recomputes the inventory before
  deleting anything. Execution deletes instances first, then schema versions newer-before-older (so
  predecessor rewrites cannot invalidate recorded successor ETags), then folders deepest-first when
  empty. This is optimistic across stores (not a rollback transaction): any concurrent change,
  conflict or dependency failure stops execution and returns confirmed counts, requiring a fresh
  inventory before continuing. A refused artifact delete abandons its outbox job rather than
  retrying automatically later.
- **Status and error codes:** Outcomes carry `FOLDER_DELETE_*` codes; refusals use the common error
  envelope: `400 invalidInput` (bad token), `400 folderCanNotBeDeleted` (`userHomeFolder` /
  `systemFolder`), `403 folderCanNotBeDeleted` (not owner), `409` without outcome (inventory could
  not complete), `409` with `objects.outcome` (folder changed or blocked, adding
  `folderCanNotBeDeleted` when blocked).

Verification: `cedarcli test e2e` (split Workspace tier) and standalone
`npm run smoke:folder-delete` from `ops/e2e`.

## Authenticated User Rate Limits

Every authenticated request through `CedarMicroserviceResource.buildRequestContext` checks and
charges the caller's total and operation (`reads` for GET/HEAD/OPTIONS, `writes` for all other
methods, including POST search) buckets atomically across all API keys and browser tokens for that
user. Rebuilding a context within one HTTP request does not double-charge. Anonymous routes spend
no authenticated quota.

Defaults live in `cedar-config-library`'s `cedar-main.yml`; override in
`$CEDAR_HOME/set-env-internal.sh` and restart affected services:

| Variable suffix (after `CEDAR_RATE_LIMIT_`) | Default | Meaning |
|---|---|---|
| `MODE` | `observe` | `off` skips Redis; `observe` measures without rejecting; `enforce` rejects exhausted quotas |
| `TOTAL_PER_MINUTE`, `TOTAL_BURST` | `720`, `40` | Aggregate refill rate and full bucket capacity |
| `READS_PER_MINUTE`, `READS_BURST` | `600`, `30` | Read allowance |
| `WRITES_PER_MINUTE`, `WRITES_BURST` | `120`, `10` | Write allowance |
| `TOTAL_FAILURE_MODE`, `READS_FAILURE_MODE` | `open`, `open` | Behavior when Redis is unavailable in `enforce` mode |
| `WRITES_FAILURE_MODE` | `closed` | Reject with 503 when Redis is unavailable in `enforce` mode |
| `REDIS_TIMEOUT_MS` | `100` | Socket/connect timeout and bounded pool-wait timeout each |
| `REDIS_PREFIX` | `CEDAR-RATE-LIMIT` | Shared Redis key namespace across services |

- **Responses:** Enforced exhaustion returns `429` with `Retry-After` (CORS-exposed),
  `Cache-Control: no-store` and `CedarError` (`errorKey: rateLimitExceeded`, `parameters.policy`,
  `parameters.retryAfterSeconds`). Closed failure returns `503` (`errorKey: rateLimitUnavailable`).
  A Redis failure applies the stricter of the total and operation failure policies; `observe` always
  allows.
- **Storage & exemptions:** Keys live in persistent Redis under
  `CEDAR-RATE-LIMIT:{sha256(user-id)}:<mode>:<policy>` (updated via one Lua script using Redis
  time; separate buckets per mode; never clear work queues to reset quotas). Internal artifact
  requests authenticated with `X-CEDAR-Artifact-Service-Key` are exempt from charging the user quota
  a second time; other multi-hop user calls (e.g. monitor fan-out) count at each boundary, and there
  is no blanket admin bypass.
- **Metrics:** Inspect per-service meters (`allowed`, `wouldReject`, `rejected`, `unavailable`,
  `failedOpen`, `failedClosed`, `internal`) on loopback admin:

```bash
curl -fsS http://127.0.0.1:9107/metrics |
  jq '.meters | with_entries(select(.key | startswith("cedar.rateLimits.")))'
```

Backend-free suites default to `MODE=off`; dedicated tests use embedded Redis.

## Anonymous Request Limits

Some routes ask the caller for no credential and spend one the deployment holds. The embeddable editor and
designer call them from pages that have no credential to give. Two limits bound what those callers spend.

| Routes | Credential |
|---|---|
| Terminology `GET /bioportal/search`, `GET /bioportal/ontologies/{acronym}/classes/{id}/descendants`, `POST /bioportal/integrated-search`, `POST /bioportal/integrated-retrieve` and `POST /bioportal/validate-term` | BioPortal key |
| Bridge `/ext-auth/orcid/*`, `/ext-auth/pmid/*` and `/ext-auth/rrid/*` | ORCID, PubMed and RRID credentials |

**nginx limits each client address.** An address may send 10 requests a second to the five terminology
routes, with 15 admitted at once, and separately 10 a second to every `/ext-auth/` route, with 21 admitted
at once. A CORS preflight is not counted. The refusal is a `429` with `Retry-After: 1`, the CORS headers a
browser needs to read it, and a `CedarError` whose `parameters.policy` is `address`. The zones are in the
global include, the locations are in `server-terminology.inc.conf` and `server-bridge.inc.conf`, and
`inc/rate-limited.conf` holds the answer. Calls between CEDAR servers do not pass through nginx, so this
limit does not see them. On staging the zones are in `cedar-global-settings.inc.conf` and the answer is in
`snippets/cedar-rate-limited.conf`. The first command tests the native and Docker configurations, and the
second tests staging's:

```bash
python3 -m unittest discover -s ops/tests -p test_nginx_rate_limits.py
python3 -m unittest discover -s ops/tests -p test_nginx_staging.py
```

To check a deployed host without spending a credential, send a burst to `GET /bioportal/validate-term` on
terminology and `GET /ext-auth/limit-check` on bridge. The services answer the admitted requests with `405`
and `404` and ask no registry anything.

A host whose visitors arrive through a proxy or load balancer needs nginx's `real_ip` settings first.
Without them every visitor has the proxy's address and they all share one limit. Cloudflare answers for
production's terminology and bridge hosts. There `snippets/cedar-cloudflare.conf` takes the visitor's address
from Cloudflare's header, and only from [Cloudflare's own networks](https://www.cloudflare.com/ips/). Update
that list when Cloudflare changes it. Production counts an IPv6 `/64` network as one address, because one
caller usually controls all of it.

**The application limits all callers of one credential together.** Each request to a route in the table takes
a token from that credential's bucket in persistent Redis. A bridge request that is answered without asking
the registry takes none. Every caller is charged, signed in or not. So are the artifact server's checks
while it saves an artifact and the resource server's evaluation of a value constraint.

| Variable suffix (after `CEDAR_RATE_LIMIT_ANONYMOUS_`) | Default | Meaning |
|---|---|---|
| `MODE` | `observe` | As for the user quotas, and independent of them |
| `PER_MINUTE`, `BURST` | `900`, `15` | Refill rate and capacity of each credential's bucket |
| `FAILURE_MODE` | `open` | Whether `enforce` serves or refuses callers when Redis is unavailable |

The default follows BioPortal's own limit. Of 21 searches sent at once from the workstation on 2026-12-24,
BioPortal answered 15 and refused 6 with 429. Its
[limiter](https://github.com/ncbo/ontologies_api/blob/master/config/rack_attack.rb) counts requests from one
address in windows of one second, and defines no longer window. ORCID, PubMed and RRID use the same setting,
which was not chosen for them.

When BioPortal itself refuses a request, the terminology server answers `429` with `Retry-After: 1`, whatever
the mode. The body has `errorKey: rateLimitExceeded` and `parameters.upstreamService` set to `BioPortal`, and
no `policy`. A term lookup BioPortal refused stops there. It does not go on to the provisional
lookup, whose 404 would report an existing term as missing. Term verification answers `unavailable` instead.

An enforced refusal is the same `429` as a user quota's, with `parameters.policy` set to `anonymous`. The
meters are `cedar.rateLimits.anonymous.<credential>.*`, where the credential is `bioportal` on terminology and
`orcid`, `pmid` or `rrid` on bridge. A meter appears after the first request that uses it.

The embeddable editor, the embeddable designer and the term picker wait for `Retry-After` and send the
request again. They wait longer after each further refusal, and report the failure once another wait would
pass 30 seconds. The components in CEDAR 3.0.12 and earlier do not wait. A form that checks more than 15 terms
at once then reports some of them as not verified. The legacy Template Editor reports a refusal at once.

### Which Limits Apply Where

| Environment | nginx limits | User quotas | Shared anonymous allowance |
|---|---|---|---|
| Native development | On | Counting | Counting |
| Docker | On, in the nginx image | Counting | Counting |
| Staging | On | Counting | Counting once a release carries it |
| Production | On trial, refusing nothing | Counting | Counting once a release carries it |

No profile sets a mode, so every environment runs the defaults. Record a change here when a deployment sets
its own.

**Production's trial** began on 2026-12-25. `limit_req_dry_run on` in the two sites makes nginx log each
request the limit would refuse and answer it as usual. Count those requests by address on the host:

```bash
sudo bash -c "zgrep -h 'limiting requests, dry run' /srv/cedar/log/server-{terminology,bridge}/nginx-error.log*" | grep -oE 'client: [^,]+' | sort | uniq -c | sort -rn | head -20
```

### Proving a Refusal

No environment enforces the application limits, so a running stack never shows one. With the local stack up,
this starts private copies of the user and terminology servers with the limits enforced at low rates, and
checks what a caller over each limit receives:

```bash
export CEDAR_HOME=~/CEDAR CEDAR_PROFILE=develop JAVA_HOME=$(/usr/libexec/java_home -v 21)
source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
cd "$CEDAR_HOME/cedar-development/ops/e2e" && npm run check:rate-limits
```

It covers a user's read and write quotas, the wait `Retry-After` states, a second user left unaffected, writes
refused with `503` while Redis is unreachable, and the shared anonymous allowance. The running services and
their counts are not touched. The copies use free ports, their own logs and a Redis prefix of their own.

## Bounding Outbound Calls

Every outbound HTTP call is bounded by three timeouts and a class-scoped connection pool defined in
`HttpTimeouts` (`cedar-server-rest-library`):

| Class | Which calls | Connect | Lease | Response | Pool (per route / total) |
|---|---|---|---|---|---|
| `INTERACTIVE` | One CEDAR service calling the next while a user waits | 1 s | 1 s | 20 s | 100 / 200 |
| `BATCH` | Background jobs: import, reindex, bulk clone | 3 s | 5 s | 120 s | 10 / 20 |
| `EXTERNAL` | External registries CEDAR does not operate | 5 s | 2 s | 20 s | 20 / 40 |

Lease timeout (waiting for a pool slot) applies ahead of connect and response timeouts; separate
pools prevent bulk jobs from starving interactive requests. `ProxyUtil` overloads carrying a
`CedarRequestContext` are internal; overloads taking a plain header map are `EXTERNAL`. Three
clients intentionally sit outside `HttpTimeouts`: DataCite (`dataCite.connectTimeout` /
`requestTimeout` on `java.net.http.HttpClient`), BioPortal (keeps `terminology.bioPortal` connect
and response timeouts while sharing `EXTERNAL` pool/lease/retry policy), and OpenSearch
(`opensearch:` settings: 30 connections total and per host, 1 s lease, 1 s connect, 30 s socket).

Defaults live in `cedar-main.yml` under `http:`; override in `$CEDAR_HOME/set-env-internal.sh` and
restart affected services:

| Variable suffix (after `CEDAR_HTTP_`) | Default | Meaning |
|---|---|---|
| `INTERACTIVE_CONNECT_MS`, `INTERACTIVE_LEASE_MS`, `INTERACTIVE_RESPONSE_MS` | `1000`, `1000`, `20000` | Interactive service-hop bounds |
| `INTERACTIVE_MAX_PER_ROUTE`, `INTERACTIVE_MAX_TOTAL` | `100`, `200` | Interactive pool limits |
| `BATCH_CONNECT_MS`, `BATCH_LEASE_MS`, `BATCH_RESPONSE_MS` | `3000`, `5000`, `120000` | Background batch bounds |
| `BATCH_MAX_PER_ROUTE`, `BATCH_MAX_TOTAL` | `10`, `20` | Batch pool limits |
| `EXTERNAL_CONNECT_MS`, `EXTERNAL_LEASE_MS`, `EXTERNAL_RESPONSE_MS` | `5000`, `2000`, `20000` | External registry bounds |
| `EXTERNAL_MAX_PER_ROUTE`, `EXTERNAL_MAX_TOTAL` | `20`, `40` | External pool limits |
| `ARTIFACT_RESPONSE_MS` | `15000` | Interactive artifact-hop response override (batch keeps batch timeout). Keep it above the 10 s a write may spend on [semantic checks](#validation-and-semantic-verification) |
| `AUTHORITIES_RESPONSE_MS` | `20000` | External authority response override |
| `INTEGRATED_SEARCH_MS` | `25000` | The whole of one [integrated search or retrieval](#the-integrated-search-and-retrieval-limit) |

Per-hop overrides may change only connect/response timeouts; lease and pool belong to the class.

### The Integrated Search and Retrieval Limit

`POST /bioportal/integrated-search` and `POST /bioportal/integrated-retrieve` read each source of a field
in turn, and each BioPortal call can wait 30 seconds for an answer. `CEDAR_HTTP_INTEGRATED_SEARCH_MS`
limits the whole of either request, 25 seconds by default. When the time runs out, the server cancels the
BioPortal call in progress, reads no further source and answers 503 with the message "The search did not
finish within 25 seconds", or "The retrieval did not finish within 25 seconds". It returns no partial
results. When BioPortal gives no answer at all, both routes also return 503, with the message "BioPortal
did not answer". A server error from BioPortal becomes a 502.

CEE and CEVCD stop waiting after 30 seconds, so keep the limit below that. The server refuses to start
with a value under 100 or over 600000. The limit does not cut off a read of the local store that has
already begun. A request whose last read is local can therefore finish late and still return its
results.

### What Is Retried, and What Is Not

- Any HTTP response (including 503) and any response timeout are **never retried** — the server may
  already have acted on the request.
- Only an answerless transport failure is retried **once**: unconditionally for GET/HEAD/OPTIONS/TRACE,
  and for PUT/DELETE **only** when carrying `If-Match`. POST never retries.
- Pool lease timeouts are never retried (retrying immediately against a saturated pool doubles wait
  time).

### External Registry Outages

Each external authority in bridge sits behind its own `AuthorityCircuitBreaker`. After five
consecutive answerless failures, that authority trips open for 30 seconds and returns `503` with
`Retry-After`, then probes with one request (half-open). Any HTTP answer (even 500) never trips the
breaker, other authorities remain unaffected, bridge-side input errors neither count nor reset the
streak, and syntactically impossible DOI/RRID inputs return "not found" without contacting the
registry. Internal CEDAR-to-CEDAR hops use no circuit breaker.

### Diagnosing BioPortal Property Responses and Proxy Metadata

- **BioPortal JSON tolerance:** `BpPropertyDeserializer` and `BpTreeNodeDeserializer` use the
  invoking `DeserializationContext` so tolerant upstream reads survive added fields (such as
  `links.submission`) even when driven from a strict parser codec (`BioPortalJsonToleranceTest`,
  `FakeBioPortal`).
- **Nginx 502 error passthrough:** Keep `proxy_intercept_errors off` in the nginx global include
  (`cedar-global-settings.inc.conf` / Docker / `os-mirror`) so live upstream 502 responses preserve
  their structured `CedarError` JSON instead of being replaced by static `/errors/502.json`.
- **Over-long requests:** nginx refuses an address or a header line over 8 KB before any service sees
  the request. `inc/request-too-long.conf`, which every service's site includes, answers with a `414` or
  `431` and a `CedarError` instead of nginx's HTML page. On staging the file is
  `snippets/cedar-request-too-long.conf`. The Keycloak site keeps nginx's own answers. Each service reads
  up to 40 KB of address and headers together, so it accepts everything nginx passes on.
  `test_nginx_rate_limits.py` and `test_nginx_staging.py` test these answers.
- **HTTPS link generation:** All eleven microservices enable `useForwardedHeaders: true` on their
  application connectors, paired with the trusted nginx global include clearing `Forwarded` and
  overwriting `X-Forwarded-*` so pagination and `apiDocs` links always emit `https://`.
  On a host whose nginx does not clear and overwrite them, a caller chooses the address in the links of
  the answer they receive. To check a host, send it a forged one. The answer must not contain it:

  ```bash
  curl -s -H 'Forwarded: host=forged.example;proto=http' https://resource.staging.metadatacenter.org/ | grep forged.example
  ```

  The native, Docker, [staging and production](DEPLOYMENT-RUNBOOK.md#staging-and-production-nginx-files)
  configurations all have these settings. Check a host after its nginx files change.

### Proxy Upstream Idle Connections

Dropwizard connectors close idle HTTP connections after 30 s. Every nginx backend upstream block
(native macOS mirror and Docker) sets `keepalive 32` and `keepalive_timeout 15s` so nginx retires
idle upstream connections before Jetty closes them (NGINX 1.29.7+ enables 60 s upstream caching by
default, which otherwise races Jetty's 30 s close and causes 502 EOF on mutating POSTs — never
retry POST to mask this). Staging and production run nginx 1.24, which opens a new connection for each
request unless told otherwise, so they need neither directive until nginx is upgraded. Existing native hosts must copy those two directives from
`os-mirror/development-macos/opt/homebrew/etc/nginx/cedar/domains/server-*.inc.conf` and reload
nginx (`sudo nginx -t && sudo nginx -s reload`). Check the files a host serves, rather than the
repository's copy, by naming one of them:

```bash
CEDAR_NGINX_TEST_CONFIG=/opt/homebrew/etc/nginx/cedar/domains/server-terminology.inc.conf python3 -m unittest discover -s ops/tests -p test_nginx_upstream_idle.py
```

List every other difference between a workstation's files and the repository's copy, apart from paths:

```bash
(cd os-mirror/development-macos/opt/homebrew/etc/nginx/cedar && for f in *.conf inc/*.conf domains/*.conf; do sed "s#/Users/cedar-dev/CEDAR#$CEDAR_HOME#g" "$f" | diff - "/opt/homebrew/etc/nginx/cedar/$f"; done)
```

### The nginx Open-File Limit

Each proxied request holds two files open in nginx. macOS gives a process 256 unless the shell that
starts it asked for more, and a command run over SSH does not ask. A workstation's `nginx.conf`
therefore sets `worker_rlimit_nofile 8192`. Without it, an nginx started over SSH or at login passes
every health check and then fails under the end-to-end tests: connections are reset, static files
answer 500, and a site's `nginx-error.log` under `$CEDAR_HOME/log` says `Too many open files`. Check
the file a host serves:

```bash
grep worker_rlimit_nofile /opt/homebrew/etc/nginx/nginx.conf
```

### Keycloak's Cookie Check and the Back Button

When a page starts, `keycloak-js` opens a hidden frame on the sign-in host to learn whether the browser lets
that host store cookies there. The frame's first page, `3p-cookies/step1.html`, stores one and moves on to
`step2.html`, which reads it back. Keycloak makes that move with `window.location`, so after the application
has loaded it becomes a step in the browser's history, and the next press of Back appears to do nothing.
Every sign-in site therefore serves the first page with `window.location.replace` in its place. The rule is
in `server-auth.inc.conf` for macOS, staging and Docker. A host whose sign-in site is not one of these, such
as production, needs the same `location` block. The rule changes one line of Keycloak's page and does nothing
if a later Keycloak writes that line differently. Check it after a Keycloak upgrade:

```bash
curl -sk https://auth.metadatacenter.orgx/realms/CEDAR/protocol/openid-connect/3p-cookies/step1.html | grep step2.html
```

Where the check finds that nothing can be stored, `keycloak-js` sends the whole page to the sign-in host and
back. Workspace, the Template Designer, Monitoring and Bridging make that trip by replacing the page, so it
adds no step either.

### Where the Durations Are Recorded

Every server's `config.yml` appends `%D` (elapsed milliseconds) to `server.requestLog` in
`$CEDAR_HOME/log/<server>/access.log`. Use these durations when tuning response timeouts against
nginx's 180 s `proxy_read_timeout`.

### When a Graph Update Does Not Commit

Artifact updates write Mongo first, then Neo4j. Before attempting the graph update,
`ArtifactRestoreCompletionService` persists a durable `CedarArtifactRestoreOutbox` pre-image in
Neo4j under a persistent per-artifact `CedarArtifactRestoreLock` node. The graph update deletes the
job in the same Neo4j transaction. Both request-path restore and the background relay take that lock
and persist `restoreStarted` before issuing a conditional `If-Match` PUT to artifact — preventing a
stale job from undoing a committed write or racing an in-flight update.

A newer write may supersede an earlier pending job (retaining the oldest pre-image while advancing
the conditional ETag) and records a `CedarArtifactRestoreOutcome` receipt so superseded writes
return `200` without projecting stale fields or restoring content (startup prunes receipts older
than one day). The relay starts after 30 s, retries every 5 s, and parks jobs after 60 failed
attempts or permanent 4xx (412 means the document already restored or advanced and stops safely).
Pre-protocol legacy records are parked on startup (`Legacy job: graph completion is unknown`) and
require manual inspection of both stores. Always deploy resource server and
`cedar-workspace-operations-library` together.

Each lock records when it was last used, in `lockedAt`. Once an hour the relay removes a lock whose
artifact is deleted, which has no job outstanding and which nothing has used for a day. The delay
keeps the highest prepared revision available to turn away a late save if the identifier is used
again. A lock without `lockedAt` predates the field. The first pass dates it, and it is kept for a day
from then.

### When a Graph Write Waits for a Lock

Neo4j waits indefinitely for locks unless `db.lock.acquisition.timeout` is configured. Every
environment (native `$CEDAR_NEO4J_HOME/conf/neo4j.conf`, `cedar-infra-neo4j`, staging and
production; see [Neo4j lock limit](PROD-DEPLOY-RUNBOOK.md#neo4j-lock-acquisition-limit)) sets
`db.lock.acquisition.timeout = 30s` (Community Edition requires a Neo4j restart to apply). Verify on
a running server:

```cypher
SHOW SETTINGS YIELD name, value WHERE name = 'db.lock.acquisition.timeout' RETURN name, value
```

When a lock wait exceeds 30 s, Neo4j raises `Neo.TransientError.Transaction.LockAcquisitionTimeout`.
The driver retries managed transactions (such as a save's graph update) for up to 30 s from the
first failure, but does not retry explicit transactions (such as a projection's turn at the
lifecycle lock, which leaves its job for the relay). Combined with the restore relay's 30 s
deadline, a blocked save fails cleanly with 500 and restores its document within ~90 s instead of
hanging indefinitely. Ensure workstation nginx carries `proxy_connect_timeout 10s`,
`proxy_read_timeout 180s` and `proxy_send_timeout 180s`, as `os-mirror` and the Docker image do, so
nginx does not cut in with a 504 at 60 s.

### Graph Transaction Time Limits

Every backend Neo4j transaction carries a driver-enforced timeout defined in
`GraphTransactionTimeouts` (`cedar-workspace-operations-library`); server-side
`db.transaction.timeout` stays unset:

| Transactions | Limit |
| --- | --- |
| All `AbstractNeo4JProxy` queries, outbox/relay transactions and version projections | 30 seconds |
| Explicit transactions holding a job lock across an HTTP call (restore put-back, create-cleanup delete) | 60 seconds |
| Worker full-group permission recalculation reads and startup schema statements | 10 minutes |

Transactions that make outbound HTTP calls are explicit (never managed retry functions). Reaching a
limit raises `Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration` (unretried, HTTP
500; resource logs `Cypher query exceeded its transaction time limit` with parameter names). Two
query shapes keep search permission checks within 30 s at production scale: single-resource checks
walk **up** from each candidate resource, while empty-query listings walk **down** from the user
once (bypassing the walk for users who can read every resource).
`ops/tests/test_graph_transaction_time_limit_policy.py` fails on any backend session call omitting a
limit.

### After an Artifact Graph Update Commits

Creates, copies, drafts, clones, ordinary saves, DOI writes, OpenView toggles, category changes and
inclusion propagation commit a `CedarVersionProjection` job in the same Neo4j transaction as the graph
update (template updates also enqueue instance reindex jobs; deletion captures affected IDs before node
removal). The request attempts its own projection immediately; `VersionProjectionService` retries
pending jobs every 5 s (stopping a background pass after one failure) so transient OpenSearch or
inclusion outages never fail an already-committed create or save. The worker indexes its own clones and
removes their jobs, and leaves a clone it could not index to the resource server.

The job of a created, copied, drafted or saved template or element also holds its document in `content`.
The projection reads the included elements and fields from that document and writes the inclusion edges.
A job without `content` leaves the edges as they are.

Folders have no projection job. Creating, renaming or deleting one, or changing its OpenView state,
commits a `CedarSearchPermissionOutbox` event with the change. The request writes the folder's search
document at once and logs a failure, and the worker applies the event.

To avoid holding the shared Neo4j lifecycle lock during slow downstream HTTP writes, a projection
claims its job (`claim` / `claimedAt`, 2-minute takeover expiry) in one short lock turn, writes
version links, inclusion edges and search documents with no graph lock held, and removes the job in
a second short turn only if `generation` is unchanged (re-projecting if a newer mutation incremented
`generation`, or deleting the search doc if the artifact was deleted). Waiting callers within one
resource-server process batch up to 64 claims/removals into a single lifecycle-lock transaction
(2-second wait fallback to an individual turn). Search updates replace the canonical document in
place without a delete gap and clean legacy generated-ID copies.

The resource server and the worker both write search documents. Each reads the document's sequence
number before it reads the graph, and names that number in its write. OpenSearch refuses the write if
the other process changed the document in between, and the writer then starts over from the graph. A
write refused five times in a row counts as a failed projection or a failed event, and is tried again
as one.

All mutating services must be upgraded together to increment `generation`.

Inspect pending projections via `CedarVersionProjection` (`resourceId`, `updatedAt`, `attempts`,
`syncPrevious`, `generation`, `claim`, `claimedAt`, optional `content`). A rising `attempts` count
points to an unavailable downstream stage in resource warnings — never discard pending jobs to mask
it.

### After an Artifact Create Fails

Ordinary creates, drafts, copies and worker clones persist a `CedarArtifactCreateCleanup` record
**before** calling artifact storage; if intent recording fails, no content request is sent. After
content creation, the exact normalized ETag (e.g. `"1--gzip"` → `"1"`; never wildcard/unknown) is
recorded. Graph registration checks that cleanup has not started and removes the record in the same
Neo4j transaction as creating the workspace node.

The request and 5-second resource/worker relays (after 30 s grace) fence registration under the
lifecycle lock, then issue conditional `DELETE` with `If-Match` outside the lifecycle lock. A 404
finishes cleanup; a 412 parks the record without deleting newer content. For caller-chosen IDs
(`PUT` create, `copyId`, `draftId`) whose content reply was lost, the relay polls the identity every
30 s for 30 minutes (exceeding Mongo's 25-minute insert window) and fences/deletes any unregistered
document that appears. Unresolvable `POST` creates (lost reply before an ID was returned), missing
validators, permanent client refusals or 60 failed attempts park the record rather than guessing a
delete; connection failures where no socket opened remove the record immediately. Inspect records
with:

```cypher
MATCH (j:CedarArtifactCreateCleanup)
RETURN j.jobId, j.resourceId, j.resourceType, j.operation, j.createdAt, j.recheckUntil,
       j.attempts, j.lastStatus, j.cleanupStarted, j.parked, j.parkedReason
ORDER BY j.createdAt
```

For a parked record with no identity, compare Mongo and Neo4j around `createdAt` before deleting any
unregistered document or clearing the record. Deploy resource and worker with matching
workspace/search libraries.

## The Redis Queues, and Where Failed Permission Events Go

Three persistent queues live in Redis (port 6379), named under `queueNames` in `cedar-main.yml`:

| Queue | Redis key | Carries |
|---|---|---|
| `searchPermission` | `CEDAR-QUEUE-search-permission` | Permission and move events for OpenSearch |
| `appLog` | `CEDAR-QUEUE-app-log` | Application log events |
| `cloneInstances` | `CEDAR-QUEUE-cloneInstances` | Bulk instance-clone requests |

All three use a claim/acknowledge Lua protocol (built on `EVAL` for Redis 6.0+ compatibility; each
service's Redis health check verifies minimum Redis version). Transfers check key types first and
append to destination before removing source. Claiming moves the oldest item to
`<queue>-processing`; restart restores `-processing` ahead of newer items in FIFO order. Retryable
handlers attempt 3 times before moving the raw message to `<queue>-dead-letter`; unparseable
messages dead-letter on first failure. Search-permission attempts count only while Neo4j and OpenSearch
answer.

- **Application log batching & shedding:** The `appLog` consumer claims up to 200 messages per Lua
  batch and writes them in one MySQL transaction (splitting >4 MB statements and falling back to
  single-message retries on batch failure so one poison message dead-letters alone). Under sustained
  load that outpaces MySQL, the queue caps pending/dead-letter depth and counts shed messages — see
  [LOG-QUEUE-RUNBOOK.md §4C](LOG-QUEUE-RUNBOOK.md#4c--shed-messages) for limits, tuning and
  dead-letter procedures.
- **Clone claim receipts:** Clone claims record a unique receipt in `<queue>:claims` checked
  atomically on begin/ack/dead-letter, alongside `<queue>:executions` which parks recovered
  in-flight clones rather than re-executing non-idempotent copies. When deploying across a protocol
  change, stop all old workers completely before starting new workers.
- **Search-permission outbox & projection:** Resource and group persist permission events to
  `CedarSearchPermissionOutbox` in Neo4j and signal their asynchronous background relay (100-event
  batches, 5 s idle poll / failure backoff, `CedarSearchPermissionOutboxRelayLock` mutex,
  `CedarSearchPermissionOutboxDeadLetter` quarantine for malformed nodes). The signal follows the
  commit, because a relay that looks before it finds no event and waits out the 5 s. A grant that takes
  about 5 s to reach search on an idle stack means the signal is not arriving. The worker claims up to
  512 events, coalesces overlapping targets, projects across up to 8 workers in up to 4 concurrent
  32-document OpenSearch bulks (preserving indexed content while updating graph-derived fields,
  cleaning legacy generated-ID copies, and re-checking Neo4j after full rebuilds so concurrent
  deletes cannot resurrect stale hits). Keep OpenSearch's 1 s refresh interval; single-target
  updates refresh immediately. After a failure the worker asks Neo4j and OpenSearch for a resource that
  does not exist. If either fails to answer, the worker holds what it has claimed, asks again every
  second, and applies the events when both answer. During such an outage its health check fails, the
  queue grows and nothing is dead-lettered. Exercise the Redis-outage boundary locally (stops/restores Homebrew
  Redis in `finally`):

```bash
cd "$CEDAR_HOME/cedar-development/ops/e2e"
npm run smoke:permission-outbox -- --manage-homebrew-redis
npm run smoke:permission-outbox -- --convergence-only   # during load runs, without stopping Redis
```

- **Inspecting and replaying dead letters:** Zero is the expected depth. Read the cause in the
  worker log and fix the dependency before replaying (drop unparseable messages instead of
  replaying):

```bash
redis-cli llen CEDAR-QUEUE-search-permission-dead-letter
redis-cli lrange CEDAR-QUEUE-search-permission-dead-letter 0 -1
# Replay oldest-first behind existing queued items:
while [ "$(redis-cli llen CEDAR-QUEUE-search-permission-dead-letter)" -gt 0 ]; do \
  redis-cli -e eval "local m = redis.call('LINDEX', KEYS[1], 0); if m then redis.call('RPUSH', KEYS[2], m); redis.call('LPOP', KEYS[1]); end; return m" \
    2 CEDAR-QUEUE-search-permission-dead-letter CEDAR-QUEUE-search-permission > /dev/null || break; done
```

- **Live search authorization & index rebuild:** Every indexed search page (and deep-search
  continuation) rechecks existence and effective permissions in Neo4j in one batched query and
  evicts any stale hits missing from the graph (re-requesting offset pages up to twice). To rebuild
  the search index from Neo4j into a fresh index and swap the `cedar-search` alias atomically (call
  resource directly, not through nginx, so a typo cannot return HTML 200):

```bash
curl -s -D- -X POST http://localhost:9007/command/regenerate-search-index \
  -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" \
  -H "Content-Type: application/json" -d '{"force": true}'
```

The command returns `202` with `Location: /jobs/{id}`. Poll `GET /jobs/{id}` while `QUEUED` or
`RUNNING`. Rebuilds mirror live writes immediately, scan Neo4j via cursor on
`FileSystemResource(_id)`, read permissions/categories/parents in 1,000-resource batches, construct
documents across 8 workers using create-only bulk writes (skipping and logging graph nodes whose
Mongo document is missing — delete those via resource), and swap the alias on completion. A bulk write
carries at most about 5 MB, unless a single document is larger, so a small OpenSearch heap can take it.

- **JFR phase profiling:** Capture `org.metadatacenter.SearchPhase` and
  `org.metadatacenter.GraphReadPhase` on an otherwise idle stack (letting `CEDAR-QUEUE-app-log`
  drain between runs):

```bash
"$JAVA_HOME/bin/jcmd" <resource-pid> JFR.start name=search settings=profile duration=180s filename=/tmp/cedar-search.jfr
"$JAVA_HOME/bin/jfr" print --json --events org.metadatacenter.SearchPhase,org.metadatacenter.GraphReadPhase /tmp/cedar-search.jfr
```

### Application-Log Persistence and Rollout

`log_event_receipt` is a compact durable replay ledger (one row per request phase mask; one per
Cypher execution UUID, or canonical payload hash for legacy messages) committed in the same MySQL
transaction as raw log writes. Receipt rows survive raw-log pruning and must not be deleted while
an old queue message could still replay.

Any request fragment may arrive first and create the raw skeleton; each phase applies once (never
overwriting the first accepted phase or resurrecting a pruned row), and durations recompute as
endpoints arrive. Live aggregation requires both filter `requestTime` and `endTime` (handler START
and status are optional) and uses `FOR UPDATE SKIP LOCKED` to commit rollups and markers together;
late post-aggregation fragments merge into the raw row with a warning without recomputing rollups.

Both monitor and worker register the ledger entity. Additive DDL:
`cedar-microservice-libraries/cedar-logging-operations-library/db-migrations/2026-10-12-log-event-receipts.sql`
(local Hibernate `update` creates it automatically). During rollout, apply/verify the DDL and stop
all old worker consumers before starting new workers (producers may upgrade afterward; rollback may
leave the ledger in place, forfeiting replay/aggregation guarantees). Live aggregation and pruning
remain disabled by default.

Regression coverage (`LogPersistenceCases` via `LogListingPagingTest.Persistence`, covering all 24
arrival orders, pruning, replay and locking):

```bash
cd "$CEDAR_HOME/cedar-monitor-server"
./mvnw -o -pl cedar-monitor-server-application -am test -Dtest=LogListingPagingTest -Dsurefire.failIfNoSpecifiedTests=false
```

### A Rebuild That Answers 409, and Taking the Index Back

Only one search rebuild runs at a time; a second request returns `409` naming the active job and
its `Location: /jobs/{id}`. All job-running servers share one `/jobs` contract: `GET /jobs/{id}`
for one job, `GET /jobs?kind=search-index` (and worker `?kind=inclusion-subgraph`) newest first,
relayed by Monitor. History is in memory (last 20 on resource, last 100 on worker; interrupted
rebuilds report `INTERRUPTED` after restart).

**Resetting an overdue claim.** A rebuild claim becomes `overdue` 1 hour after its last progress
report. Claims never expire on a timer. An abandoned job blocks new starts until its claim is reset.
Confirm in the resource log that the job has truly stopped progressing, then release its claim
(requires the same permission as starting the job; returns 409 if still within deadline or already
finished):

```bash
curl -s -X POST http://localhost:9007/jobs/<jobId>/reset -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY"
```

### Searching Recorded Boolean Answers

`GET /search` and `GET /search-deep` execute `is_based_on` (URL-encoded template revision ID, UUID, or
`templates/<uuid>`) uniformly on OpenSearch, composing freely with `q`, `category_id`, `category_match`,
`sharing`, `owned_by`, `created_by`, `created_after`/`created_before`, `modified_after`/`modified_before`,
`folder_id`, `is_open`, and 1 to 10 paired `boolean_path`/`boolean_answer` predicates (ANDed).
`boolean_path` is a structural RFC 6901 JSON Pointer omitting occurrence indexes (escape `~` as `~0`
and `/` as `~1` before URL encoding, e.g. `boolean_path=/Samples/Frozen`) and `boolean_answer` is
`true`, `false`, `answered` or `unanswered`. Incompatible selectors (non-instance `resource_types`,
`id`, `mode`, `datatype`, `value_count`/`min_values`/`max_values`, `term_source`, `source_system`,
`rule_kind`, `min_version`/`max_version`, or non-`all` `version`/`publication_status`) are refused with 400.

Each readable instance counts at most once per query (an instance holding both true and false
matches both value queries and counts once as `answered`; blank alongside a valid answer adds no
match; missing occurrences or empty repeated parents are `unanswered`; malformed literals, unknown
paths and unindexed docs match none; defaults never count as recorded answers).

Before using this filter on a deployment, confirm the published API exposes both parameters and the
OpenSearch mapping defines `booleanTemplate` (`keyword`) and `booleanAnswers` (`nested` with
keyword `path` and boolean `values`). Rebuild the search index to populate historical instances
(and reindex affected instances if a template's declarations change in place), verify cohort counts
against `info.schema:isBasedOn`, and never retry without the filter if coverage is incomplete.

## Answer Search and Unified OpenSearch `/search`

`/search` and `/search-deep` run all search views (`q`, `VIEW_ALL`, `sharing=shared-with-me`,
`sharing=shared-with-everybody`, `sharing=owned-by-me`, `category_id`, `is_based_on`, and all V1
filters) through one OpenSearch pipeline. Only single-resource lookup (`?id=`) and Community
Folders (`?mode=special-folders`) remain on Neo4j. Shallow `/search` enforces the standard 10,000-row
OpenSearch result window uniformly across all search views; clients paging past 10,000 use
`/search-deep?continuation=start`, whose opaque continuation token fingerprints the user, query,
sort, and every active filter.

- **Answer search (`[pv]`):** `q=[pv]Female` finds value constraints and fields whose listed or
  locally expanded (≤ 1,000 terms) answers contain the word, and `q=[pv]=Female` matches an exact
  whole answer, code/CURIE, or IRI. The
  [user guide](https://metadatacenter.readthedocs.io/en/latest/user-guide/finding-resources/) describes
  the syntax. Both `/search` and `/search-deep` accept it.
- **Indexed `possibleValues` metadata & `ResourceSummary` projection:** `ListedAnswers` extracts
  `termSources` (vocabulary acronyms such as `NCIT`, `HP`, `LOINC`), `sourceSystems` (`bioportal`,
  `fhir`, `comptox`), and `ruleKinds` (`enumerated`, `branch`, `ontology`, `value-set`, `reference`,
  `intersection`) directly from `_valueConstraints` operands even when expansion is skipped or exceeds
  the 1,000-term cap, recording `answersExpanded` (`true` when fully enumerated, `false` otherwise) and
  retaining exact uncapped `valueCount` totals above 1,000 when reported by terminology expansion.
  Search hits project `datatype`, `valueCount`, `matchedValues`, `termSources`, and `answersExpanded`
  natively on `ResourceSummary` without post-fetch graph enrichment.
- **V1 REST search filters (both `/search` and `/search-deep`):**
  - `q_fields` (`name`, `description`, `identifier`): restricts plain text terms in `q`.
  - `min_version` / `max_version` (Option A inclusive semantic bounds `M`, `M.m`, or `M.m.p`;
    `M` covers `M.0.0..M.2147483647.2147483647`, `M.m` covers `M.m.0..M.m.2147483647`; excludes
    folders and instances) and `sort=version` / `-version` backed by top-level `versionKey`.
  - `publication_status`: strict — `bibo:draft` and `bibo:published` match only schema artifacts
    carrying that status and exclude non-versioned resources (folders and instances).
  - `created_after` (inclusive) / `created_before` (exclusive): ISO-8601 instants matching
    `modified_after` / `modified_before`.
  - `sharing=owned-by-me` alongside `shared-with-me` and `shared-with-everybody`; plain
    `shared-with-me` and `shared-with-everybody` browse requests (no `q` and no content/advanced
    filters) return only direct sharing roots (via `directUsers` / `info.everybodyPermission`,
    excluding user home folders via `info.isUserHome`) without flattening shared folders, while
    adding `q` (including `q=*`) or any content/advanced filter searches all matching descendants
    via materialized `users` / `computedEverybodyPermission`; `owned_by` and
    `created_by` (up to 20 UUIDs, `users/<uuid>`, `me`, or full user IRIs; OR within param).
  - Multi-`category_id` (repeatable or comma-separated, up to 20 full IRIs) + `category_match=any|all`.
  - `term_source`, `source_system`, `rule_kind` (value constraints and fields; cannot combine with
    `id`, `is_based_on`, or `mode`).
  - `folder_id` (recursive subtree via materialized `ancestorFolderIds`; verifies live
    `READ_RESOURCE` authority on the requested folder before running OpenSearch — missing and
    unreadable folders return identical empty `200` responses without disclosing existence or
    directly shared descendants) and `is_open` (`true`|`false` via `isOpenEffective`, covering
    direct and ancestor-inherited OpenView access).
  - Graph-backed `?id=` and `?mode=special-folders` reject incompatible V1 filters (`q_fields`,
    `min_version`, `max_version`, `created_*`, `owned_by`, `created_by`, `term_source`,
    `source_system`, `rule_kind`, `folder_id`, `is_open`) with `400`; shallow `/search` suppresses
    `next`/`last` paging links whose `offset + limit > 10,000`.
- **Zero-downtime migration & index rebuild:** On startup, both `cedar-resource-server` and
  `cedar-worker-server` call `ensureIndexAndAliasExist(...)`, which runs an idempotent additive
  `PUT /{index}/_mapping` on the existing serving index before live writes land. If a single
  pre-V1 field (typically `info.schema:identifier`, dynamically mapped as `text` by pre-V1 clusters)
  conflicts, the updater falls back to per-property additive updates so all compatible V1 fields
  (`versionKey`, `ancestorFolderIds`, `isOpenEffective`, `directUsers`,
  `info.everybodyPermission`, `info.isUserHome`, `info.schema:description.raw`,
  `info.isLatestPublishedVersion`, `info.isLatestDraftVersion`, and
  `possibleValues.{termSources,sourceSystems,ruleKinds,answersExpanded}`) still install cleanly
  without preventing rolling upgrades. In addition, search reads project `possibleValues.termSources`
  and `possibleValues.answersExpanded` via selective `_source` includes (never fetching the large
  `valueLabels`/`valueConcepts`/`valueCodes`/`valueSynonyms` arrays), so even an un-upgraded index
  with dynamically mapped `termSources` never raises a `fielddata` error. Run
  `POST /command/regenerate-search-index` with `{"force": true}` for a zero-downtime alias swap to
  backfill all historical documents and install the clean `info.schema:identifier` keyword+text
  mapping. Live writes and permission/move projections (`PERMISSION_PROJECTION_SCRIPT`) keep
  top-level body-derived fields intact while updating `directUsers`, `versionKey`,
  `ancestorFolderIds`, and `isOpenEffective`; move outbox events (`RESOURCE_MOVED` / `FOLDER_MOVED`)
  commit atomically in the same Neo4j transaction as the move.

## How the REST API Changes

CEDAR ships a single unversioned REST API. Prefer additive changes; when a breaking change is
required, update all CEDAR callers (Template Editor, Workspace, Designer, CEE, all four `mcp/`
servers, `cedar-cli` and `ops/e2e`) in the same release, regenerate `rest/expected-checks.json`
with `--update-inventory`, and document the change in the release notice for external API-key
callers.

Maven regenerates committed `swagger.json` and `swagger.yaml` during `process-classes` from JAX-RS
annotations, `src/main/swagger/openapi-base.yaml` and `NullableEnumSchemaFilter` (commit source
and generated specs together). Adding OpenAPI-only types changes generated client SDK signatures —
never add dummy JAX-RS parameters for documentation, and keep open JSON-LD artifacts declared with
`additionalProperties: true`. Focused `OpenApiContractTest` suites pin schemas in resource,
artifact, group, messaging and worker CI, and `cedarcli check openapi` verifies path-parameter
alignment and explicit `additionalProperties` on every object request body.

### REST Naming Convention

All routes follow uniform rules:

- **Naming layers:** kebab-case noun path segments (`/template-instances`, `/value-constraints`,
  `/api-keys`); `snake_case` query params (comma-separated lists, literal `true`/`false` booleans);
  `camelCase` JSON body properties (JSON-LD artifact keys excepted); semantic path variables
  (`{id}` at leaf, `{<kind>_id}` on parent, `{acronym}`/`{server}`/`{column}` for non-IDs). Use
  `term_iri`/`termIri`, `property_iri`/`propertyIri`, `version_id`/`versionId`, and `me` for
  caller-owned paths (`/users/me`, `/membership/me`).
- **Methods & commands:** `GET` reads, `POST` creates/acts (or runs large read queries such as
  `POST /logs/query`, `POST /search`, `POST /inclusion-subgraphs/query`), `PUT` replaces whole
  representations, `PATCH` updates part of one resource (`PATCH /folders/{id}` with
  `{"isOpen": true}` or `schema:name`/`schema:description` — never mixed), `DELETE` removes.
  `/command/*` is reserved for multi-resource actions and job starts (copy, move, draft creation,
  category attach/detach, user init, ontology load, index rebuild, inclusion-subgraph update).
- **Addressing:** Artifact, folder, group and category paths accept bare UUID, encoded
  type-qualified selector (`groups/<uuid>`) or encoded full stored IRI (wrong-type selector → 400;
  UUIDs resolve in deployment namespace only; responses always emit full IRIs). User routes accept
  Keycloak UUID or `me`.
- **Paging & ranges:** Paged listings use `limit` (1–500, default 100; monitor log queries allow up
  to 2,000 raw / 500 grouped, and `GET /logs/db-share` takes 1–500) and `offset` (default 0) or
  `cursor`, refusing out-of-range limits and `page`/`pageSize`/`page_size` with 400. Principal
  collections (`GET /users`, `GET /groups`) page by identifier (`GET /groups/{id}/users` returns the
  full revisioned roster). `GET /users?q=` returns the users whose display name, or first and last
  name, contains the text without regard to case or accents, paged by name. A blank `q` lists every user. Every
  signed-in user can read this listing, so it carries no email address. A picker searches with `q`
  as the person types and never reads the whole user collection. A server that predates `q` ignores
  it and answers with every user, so deploy the resource server before a frontend that searches.
  Time filters use ISO-8601 instants (`modified_after`/`created_after` inclusive,
  `modified_before`/`created_before` exclusive; `from` inclusive / `to` exclusive for windows);
  version range filters on `/search` and `/search-deep` use `min_version` and `max_version` (Option A
  inclusive `M`, `M.m`, or `M.m.p`), while terminology version diffs
  (`GET /bioportal/ontologies/{acronym}/versions/diff`) use `from_version` and `to_version`.
- **Formats & media types:** `?format=jsonld|json|yaml|rdf-nquad` overrides `Accept` on artifact
  reads/downloads (`compact=true` for compact YAML; `rdf-nquad` returns 406 on schema artifacts;
  unknown/repeated format → 400). JSON-only mutations require `Content-Type: application/json`
  (else 415). Listing `request` metadata uses `resourceTypes` and `isBasedOn`.
- **Descriptions & folder replacement:** On group, folder and artifact `PATCH`, omitted
  `schema:description` leaves it unchanged, `""` clears it, and explicit `null` removes the property
  (subject to model validation). `PUT /folders/{id}` requires `name` and `description` (plus parent
  `folderId`/`path` on create, matching parent on replace, and `If-Match` on existing folders).
- **Current routes (canonical endpoints):**

| Operation | Canonical route |
| --- | --- |
| Rename / describe resource | `PATCH /{collection}/{id}` (`schema:name`, `schema:description`) |
| Open / close folder or artifact | `PATCH /{collection}/{id}` (`{"isOpen": true\|false}`) |
| Transfer resource / category ownership | `PATCH /{collection}/{id}/permissions`, `PATCH /categories/{id}/permissions` (`newOwnerId`) |
| Attach DOI annotation | `PATCH /{collection}/{id}/annotations` (`doi`) |
| Publish schema artifact | `PATCH /{schema-collection}/{id}/publication` (`newVersion`) |
| Publish + create draft template | `POST /template-drafts/{id}` (`template`, optional `newFolderName`, `draftId`) |
| Check template update impact | `POST /template-update-checks/{id}` |
| Validate / convert artifact | `POST /artifact-validations/{resource_type}`, `POST /artifact-conversions?format={format}` |
| Inclusion subgraph query / update | `POST /inclusion-subgraphs/query`, `POST /command/update-inclusions-subgraph` |
| Artifact download | `GET /{collection}/{id}/download` |
| Attach categories | `POST /command/attach-categories` |
| User profile update & messaging summary | `PATCH /users/{id}`, `GET /messages/summary` |
| DataCite DOI form, metadata & registration | `GET /datacite/doi-form`, `GET /datacite/doi-metadata/{id}` (requires read permission on the owning CEDAR artifact; unowned DOIs return `404 resourceNotFound` and unreadable artifacts return `403 noReadAccessToArtifact` without contacting DataCite), `POST /datacite/dois` (`sourceArtifactId`, `state`, `metadata`; requires edit permission) |
| Jobs & monitor relays | `GET /jobs/{id}`, `GET /jobs?kind=…`, `POST /jobs/{id}/reset`; Monitor `/healthcheck/{server}`, `/resources/{kind}/{id}`, `/resources/lookup?input=`, `/logs/trace/{id}?max_spans=`, `min_duration_ms` |
| Current terminology version | `GET /versions/current` (use `source_acronym`, `term_iri` or both, with optional `source_system`) |
| Terminology versioned routes & term validation | `source_acronym`, `version_id`, `term_iri`, `property_iri` on `/search/hierarchy`, `/properties/*`, `/bioportal/search`, `/bioportal/property-search`; `POST /bioportal/validate-term` with `{"termIri":"…","valueConstraints":{…}}` (retired camelCase/`iri` keys → 400) |

### Request-Body Boundaries

- `POST /artifact-validations/instance` accepts either a raw JSON-LD/YAML instance or JSON
  composite `{"schema": <template>, "instance": <instance>}` (raw documents are recognized by
  `@context` or `schema:isBasedOn`, even when fields are named `schema` or `instance`; omitted/null
  composite `schema` resolves via `schema:isBasedOn`).
- Typed command bodies read with `JsonMapper.STRICT_MAPPER` (closed `additionalProperties: false` in
  OpenAPI); response and stored-record readers use `TOLERANT_MAPPER`. Never mutate either shared
  mapper — configure a copy when custom settings are needed.
- `PATCH /groups/{id}` rejects `{}` and non-object bodies with 400 (`minProperties: 1`); a nonempty
  no-op patch returns 200 with unchanged ETag. Messaging merge patches require `notificationStatus`.
  User profile updates retain dotted `uiPreferences.*` keys.

### REST Response Contracts

- **Error normalization:** `CedarResponse` emits `CedarError` JSON where HTTP status, symbolic
  `status` (or `HTTP_<code>`) and numeric `statusCode` match; internal exceptions are never
  serialized. Empty successes carry no synthetic body; 204/205/304/1xx strip entities. Use
  `status(int)` when relaying numeric upstream statuses. Jersey exception normalization preserves
  protocol headers (`WWW-Authenticate`, `Allow`, `Retry-After`), formats bad typed query/path/header
  parameters and non-boolean flags (`true`/`false` only) cleanly, and maps
  `UnresolvableIdentifierException` to `400 invalidInput`.
- **Operation error payloads (`objects.*`):** Validation refusals carry `objects.validationReport`;
  recursive folder deletion refusals carry `objects.outcome`; partial inclusion-subgraph failures
  answer 502 with `objects.report`; concurrent job starts answer 409 with `objects.job`; bridge
  DataCite/authority refusals answer `upstreamServerError` with `objects.dataCiteErrors` or
  `objects.authorityAnswer` (502 on upstream failure/rate-limit/invalid status); terminology
  SQLite failures answer 500 with an `errorId` logged server-side. Failing health checks retain
  their 500 health-report JSON shape.
- **Correlation & relays:** Request logging initializes correlation (preserving global ID, minting
  local ID) before auth/routing, skips OPTIONS, and clears thread-locals in both response filter
  and servlet scope. `ResponseRelay` forwards buffered bytes, protocol headers and repeated
  representation headers while stripping cookies, hop-by-hop headers and decoded content-encoding.
  Authenticated `ProxyUtil` calls never follow redirects.
- **Verification:** `ProxyRelayContractTest`, `ResponseRelayMatrixTest`,
  `CedarResponseInvariantTest`, `ResponseContractMatrixTest`, `ArtifactServerAnswerMatrixTest`,
  `LocalStoreResourceTest`, `BioPortalAnswerMatrixTest`, `RegistryAnswerMatrixTest`,
  `RequestLoggingLifecycleTest`, `RequestLoggingHttpMatrixTest`; plus optional
  `npm run smoke:rest:live-catalogs` (outside release smoke) to validate live BioPortal catalogs.

## Artifact Versioning Contract

Schema artifacts form linear version series. Normal creation starts Draft `0.0.1`; ordinary edits
cannot modify `pav:version`, `bibo:status` or `pav:previousVersion`. Only the **owner** may publish
(same ID, non-decreasing numeric version) or create a successor draft (new ID, greater version,
Editor access to destination folder); copying starts a separate series; instances are unversioned.

Callers may supply the target identifier (full IRI in the source collection; wrong collection → 400,
already occupied → 412 `nodeAlreadyPresent`) so lost replies can be settled by reading: `draftId`
on `POST /command/create-draft-artifact`, `copyId` on `POST /command/copy-artifact-to-folder`, and
`draftId` alongside `template` and optional `newFolderName` in the body of
`POST /template-drafts/{id}` (an unregistered document from a lost create clears within ~35 s via
[create cleanup](#after-an-artifact-create-fails)).

`POST /template-drafts/{id}` atomically publishes the source, creates its successor draft and
applies the submitted template definition. Preflight checks folder create permission (403), `draftId`
availability (412) and full artifact PUT validation (400) before publishing; any later outage or
race rolls back both the successor (by ETag) and the source's pre-publication document and graph
state, returning the failing status (or 503).

Graph and search track numeric-ordered series flags: `isLatestVersion` (sole draft if present, else
newest published), `isLatestDraftVersion`, `isLatestPublishedVersion`, and UI `latest-by-status`
(union of draft + published flags; permissions/folder filters never promote an older version).
Deleting a version reconnects its successor's `pav_previousVersion` / `PREVIOUSVERSION` (and
document `pav:previousVersion` via internal admin-only `PUT /{type}/{id}/version-predecessor` with
ETag, preserving all other fields/provenance, even on published successors). Templates with stored
instances cannot be deleted.

`VersionChainTransaction` serializes lifecycle transitions under the shared Neo4j lifecycle lock
and records `CedarVersionProjection` jobs for eventual document-link/index convergence.

### Audit and Deployment

Before rollout, confirm the target with `cedarcli env status`, then run
`cedarcli check artifact-versioning`. The default audit is read-only. The selected profile
needs Neo4j HTTP access and a MongoDB shell (prefer `mongosh`) with permission to list and
read the artifact collections. Keep the JSON report private because it names artifacts.

The audit pairs each Neo4j schema node with its MongoDB document by identifier and type,
across all folders and owners. It covers templates, elements, fields and standalone value
constraints. It excludes instances and embedded children. It compares `pav:version`,
`bibo:status` and `pav:previousVersion`. Equivalent numeric spellings such as `1` and `1.0.0`
agree, though graph versions still need three parts. A legacy document predecessor without
an IRI scheme counts as absent when the graph has no predecessor. Actual links must match
exactly. The graph checks also catch malformed versions and states, missing predecessors,
branches, multiple drafts, non-increasing versions, inconsistent edges and incorrect latest flags.

Read `scope.byType` for the node, document, unique pair and match counts. If `complete` is
false, resolve the reported scan, collection or identifier problem and rerun. A complete audit
still exits nonzero for any finding, pending projection, pending deletion or parked deletion.
Because the two reads are separate, repeat the audit once concurrent writes and projections
settle. For a persistent `lifecycle-mismatch`, compare the named field in both stores with
the version history and backups. An `unknown-target` predecessor points outside the scanned
graph. The report alone cannot determine which record to change.

After deployment, `cedarcli check artifact-versioning --apply` takes the lifecycle lock and
repairs only derived latest flags on templates, elements and fields. It skips histories with
conflicting evidence from either store and commits no repairs on an incomplete scan. It leaves
documents, predecessor links and standalone value constraints unchanged. Reindexing is queued
in the same transaction and can keep the exit status nonzero. Rerun the read-only check after
the queue drains.

The server regression suites are `VersionChainTransactionTest`, `VersionProjectionServiceTest`,
`ArtifactLifecycleMatrixTest` and REST `versioning`.

<a id="renumbering-a-draft-by-hand"></a>

### Renumbering a Head Draft

Use the conditional version lifecycle command to change `pav:version` on the head draft of a
template, element, field or value-constraint series without publishing it:

- **Routes:** `PATCH /templates/{id}/version`, `PATCH /template-elements/{id}/version`,
  `PATCH /template-fields/{id}/version`, `PATCH /value-constraints/{id}/version`
- **Headers & body:** `Content-Type: application/json`, required `If-Match: "<etag>"` (the ETag
  from `GET /{collection}/{id}`), and body `{"newVersion": "<major>.<minor>.<patch>"}`.
- **Example:**
  ```bash
  ETAG=$(curl -sSI -H "Authorization: apiKey $CEDAR_API_KEY" \
    "https://resource.${CEDAR_HOST}/templates/${UUID}" | awk -F': ' 'tolower($1)=="etag"{gsub(/\r/,"",$2); print $2}')
  curl -sS -X PATCH \
    -H "Authorization: apiKey $CEDAR_API_KEY" \
    -H "Content-Type: application/json" \
    -H "If-Match: ${ETAG}" \
    -d '{"newVersion":"2.0.0"}' \
    "https://resource.${CEDAR_HOST}/templates/${UUID}/version"
  ```
- **Preconditions and responses:** Returns `200 OK` with the updated `ArtifactRecord` and new
  `ETag`, updating the stored document conditionally (restoring the pre-image if Neo4j fails),
  updating the graph node's `pav_version` and modification provenance, and projecting the change to
  search. Refuses invalid versions, versions not strictly greater than any published predecessor, or
  already-published artifacts (`400`), non-owners or callers lacking update permission (`403`),
  non-head drafts that already have a successor (`409`), stale `If-Match` (`412`), and missing
  `If-Match` (`428`).
- **Clients:** Exposed in Workspace and via `cedar-artifact-rest-mcp`
  (`renumber_template_draft`, `renumber_element_draft`, `renumber_field_draft`,
  `renumber_value_constraint_draft`).

Ordinary updates and verbatim writes still refuse changing `pav:version`, `bibo:status` or
`pav:previousVersion` (`VERBATIM_WRITE_REFUSED`, except canonical respelling such as `1` → `1.0.0`).
Do **not** use the retired two-step graph-then-verbatim manual procedure.

## Artifact Write and Diagnostic Contracts

### Write Authorization, Immutability and ETags

- **Create vs update permissions:** `PUT /{collection}/{id}` requires `CREATE` for an absent ID and
  `UPDATE` for an existing ID; never collapse these to one check.
- **Immutability, verbatim writes & deletion:** Published artifacts reject ordinary edits, while
  `WRITE_ARTIFACT_VERBATIM` permits whole-document verbatim repair writes provided any existing DOI
  is unchanged (`TemplatesResourceWriteRejectionTest`). Published artifacts remain deletable by
  anyone holding `DELETE_RESOURCE` + current `If-Match`.
- **Strong revision ETags & idempotent creates:** Every create, single read and update returns a
  strong revision `ETag` derived from the same Mongo document (`_cedarRevision`, stripped from
  public JSON; legacy docs read as `"0"`). Updates and deletes require `If-Match` (missing → 428,
  stale → 412; enforced atomically in Mongo). `PUT /{collection}/{id}?folder_id={folder}` without
  `If-Match` (matching URL/body `@id`) creates idempotently (201, then 428/412 on repeat);
  `PUT /folders/{id}` behaves identically. Companion `<collection>_revision_history` collections
  preserve revision high-water marks across deletions — always include them in backups and never
  drop them during maintenance.
- **Reference reservations & inclusion fences:** Live instance writes record a reservation in
  `<template-collection>_reference_reservations` before verifying the template fence and exact
  validation revision. Template deletion, service-key-protected `PUT /templates/{id}/inclusion` and
  structural template PUTs (when validation-shape equivalence cannot be proved) install a unique
  fence and refuse stored or in-flight references (an instance validated against an earlier revision
  gets 412). `POST /template-update-checks/{id}` reports `numberOfInstances: 0` when none exist
  (advisory, not a universal proof). Never clear an unresolved reservation merely because it is old
  — confirm the writer stopped and inspect Mongo first. Run bulk imports with live writers stopped.
- **Draft-template update impact guard:** `POST /template-update-checks/{id}` and direct
  `PUT /templates/{id}` share one impact check (`TemplateUpdateImpact`). Both count every dependent
  instance — readable and hidden — and report `numberOfInstances`, `numberOfReadableInstances`, and
  `numberOfHiddenInstances` without leaking hidden instance IDs or contents. Any model or
  effective-schema change on a draft with instances (including additive edits such as adding an
  optional field) is refused by `PUT /templates/{id}` with `409 Conflict` (`errorKey:
  templateNotUpdated`, `errorReasonKey: templateReferencedInInstances`) so callers publish and
  create a new draft (`POST /template-drafts/{id}`). When a save would only canonicalize an older
  stored JSON Schema without changing the model, CEDAR validates stored instances against both
  schemas (bounded at 1,000 instances or 10 seconds, failing closed on `unverifiedInstances`) and
  allows the save if every checked instance stays valid. `?allow_breaking_update=true` overrides
  the resource-server guard for edits to existing fields/elements (`cedar-artifact-server` still
  refuses adding, removing, or replacing a child while instances exist); administrator
  `verbatim=true` writes remain exempt. The REST MCP `update_template` tool forwards
  `allow_breaking_update=true` only when explicitly requested and prompts for a new draft first.
- **Proxy strong-ETag preservation & browser guards:** `StrongEtagResponseFilter` adds
  `Cache-Control: no-transform` to every strong-ETag response so edge proxies (Cloudflare Brotli)
  cannot weaken `"1"` to `W/"1"` and break `If-Match`; verify strong `ETag` + `no-transform` on
  proxied group/ACL responses after shared-library deploys. CORS allows `If-Match` and exposes
  `ETag`. For browser per-representation ETag storage and synchronous reentrancy guards, see
  [FRONTEND-RUNBOOK.md](FRONTEND-RUNBOOK.md).
- **Caller group membership:** `GET /groups/{id}/membership/me` (requires `GROUP_READ`, 404 if
  missing) returns only the caller's own `member` and `administrator` booleans with
  `Cache-Control: private, no-store` and no ETag, without reading the full group roster.
  `GET /groups/membership/me` returns the same two booleans for every group the caller belongs to or
  administers, with the same `Cache-Control`. It includes the built-in group.
- **Leaving a group:** `DELETE /groups/{id}/membership/me` ends the caller's own membership and
  answers 204, also when there was none to end. It takes no `If-Match`, because it changes nobody
  else's entry. The membership revision advances, so an administrator's page read before the member
  left gets 412 and cannot put them back. An administrator gets 409 and must give up the role first.
  The built-in group gets 400.
- **Who runs a group:** `GET /groups/{id}/administrators` returns the administrators' first and last
  names, without identifiers or email addresses. Members and administrators of the group may read it.
  Everyone belongs to the built-in group, so its members get 403.
- **Reserved group names:** Creating a group as "Everybody", "Everyone" or "Mindenki", or renaming one
  to it, is refused with 409 and `groupAlreadyPresent`. The applications show the built-in group by
  those names. The comparison ignores case and surrounding spaces. A group that already has such a
  name keeps it.

### Validation and Semantic Verification

Template-instance validation is unconditional; `skip_validation=true` is accepted for wire
compatibility only and never bypasses validation or storage checks. Structural defects (missing
required properties, wrong shapes, malformed IRIs/numbers/temporals, missing required datatypes on
unanswered literals) block saving and leave stored content/ETag unchanged. Well-formed answers
outside constraints (range, pattern, precision, choice set, terminology) or missing required values
are saveable quality/completeness findings.

`ValidationFinding`, `ValidationPolicy` and `FieldValuePolicy` (`cedar-model-validation-library`)
classify findings into `structural`, `constraint`, `completeness` and `verification` with stable
codes and RFC 6901 paths. Reports retain `validates`/`errors`/`warnings` and add `canSave`,
`isValid` and `findings` — gate instance saves on `canSave`, never `isValid`. Invalid template
defaults block schema saves; YAML instance completion strips template defaults before inflating
empty slots so legacy templates with bad defaults still validate instances like JSON. Normative
corpora (`instance-validation.json`, `configuration-validation.json`, `semantic-verification.json`)
are vendored into TypeScript with source/hash locks.

**Live semantic verification on artifact writes.** Artifact calls
`POST /bioportal/validate-term` on terminology and `POST /ext-auth/{authority}/verify` on bridge
(`ext-pubmed` → `pmid`, `ext-pfas` → `comp-tox`, `ext-nih-grant-id` → `nih-grant`; ORCID, ROR,
RRID and DOI keep their names), configured via `CEDAR_TERMINOLOGY_SERVER_HOST`,
`CEDAR_TERMINOLOGY_HTTP_PORT`, `CEDAR_BRIDGE_SERVER_HOST` and `CEDAR_BRIDGE_HTTP_PORT`. Calls
forward caller authorization and use request-local caching only:

- **Budgets:** 5 s per call, 10 s total per write, max 256 unique checks per write. Any timeout or
  failure marks that target service unresponsive for the remainder of that write (subsequent checks
  become `unavailable` without waiting), so a hung BioPortal adds at most ~5 s to a save. Writes
  with unavailable checks log one summary warning by service and reason while returning every
  finding to the caller.
- **Verdicts:** `passed`, `failed`, `notChecked`, `unavailable`. Outages, missing pinned releases,
  unregistered DataCite DOIs or exhausted budgets yield `unavailable` (never `failed`); failed
  template defaults block schema saves while `unavailable` defaults save with a warning.
- **RRID normalization & filtering:** Bridge resolves RRIDs from SciCrunch `rrid.curie` (then
  `item.curie`/`item.identifier`, preserving required namespace prefixes such as
  `RRID:Addgene_114536`, `RRID:NCBITaxon_1260732`), excludes `recordValid: false` in SciCrunch name
  searches and response filtering, and omits totals if upstream violates the filter
  (`RegistryRecordReadingTest`).

### Service Health Checks

`CedarDependencyHealthCheck` distinguishes **gating** checks (failure → HTTP 500, fails
`cedarcli native health` and `cedarcli docker status`) from **reporting** checks (degraded state
recorded in the health message while remaining HTTP 200). Every probe is single-flight and
individually bounded so a blocked store never hangs `/healthcheck`.

- **Shared on every microservice:** `neo4j` (gating), `keycloak-signing-keys` (gating; 2 s
  connect/lease, 5 s socket, 24 h key cache, 10 s refresh floor on unknown keys, issuer/origin
  check, redirects refused, 503 if fresh fetch fails; API keys do not use this path),
  `app-log-queue` (reporting) and Dropwizard `deadlocks`.
- **Service-specific:** artifact gates on `mongo` and reports `artifactIdIndex` (staying healthy
  while naming collections missing unique `@id` indexes); messaging, monitor and worker gate on
  `hibernate` (MySQL); resource gates on `opensearch`; terminology runs **no** live BioPortal probe;
  bridge reports `comp-tox` (never gating on EPA outages).
- **Worker queue checks:** `queue-consumers` (`WorkerQueueConsumersHealthCheck`) is **gating** — it
  fails only when a consumer thread stops or its latest processing attempt failed without a later
  success. `queue-dead-letter` (`WorkerDeadLetterHealthCheck`) is **reporting, not gating** — it
  stays healthy while reporting live dead-letter depths (or unreadable queues) so parked backlogs
  surface in `/healthcheck` and Monitor without stalling deployments. Clearing a dead-letter queue
  clears the message live without restarting worker; see
  [LOG-QUEUE-RUNBOOK.md §4B](LOG-QUEUE-RUNBOOK.md#4b--dead-lettered-log-messages).
- **Access:** Admin connectors serve `/healthcheck` on loopback only; `CedarHealthCheckResource`
  serves the same report on the application port gated by `MONITOR_READ` (as are `/insight/*` and
  `/insight/thread-details`).

### Worker Inclusion-Subgraph Jobs

`POST /command/regenerate-inclusion-subgraph` starts a tracked single-flight worker job returning
`202 Accepted` with `Location: /jobs/{id}` (or `409 Conflict` carrying the active job in
`objects.job`). `GET /jobs/{id}` reports `QUEUED`, `RUNNING`, `COMPLETE` or `FAILED`, timestamps,
`failure`, and on `COMPLETE` an `unreadableArtifacts` list of templates/elements whose arcs were
left untouched because artifact returned non-200 — inspect that list before treating a run as
complete. Worker retains the latest 100 jobs in memory; restart loses history and interrupts an
active run.

### DOI Records

The bridge stores each artifact's DOI registration in a Neo4j `CedarDoiRegistration` node.
The `cedar_doi_registration_source` constraint makes `sourceArtifactId` unique so retries after
a timeout use the same registration. The bridge checks the constraint on first use.

The admin tool's `graphDb-createIndices` task checks for duplicate source artifact IDs before
removing any constraints or indexes. If it finds duplicates, it reports the source and Neo4j
element IDs and stops without changing the graph. Reconcile those registrations before retrying.

The task recreates the constraint immediately after removing the old schema and verifies its
name, type, label and property. A concurrent write can introduce a duplicate in that interval.
If restoration fails, resolve the reported error and rerun the task before resuming DOI writes.
A successful rebuild needs no bridge restart.

The registration state tells you how far the request progressed.

| State | Meaning |
| --- | --- |
| `RESERVED` | Bridge generated and recorded the DOI suffix before calling DataCite |
| `DRAFT` | DataCite holds the DOI as a draft |
| `PUBLISHED` | DataCite holds the DOI as findable; artifact does not yet carry it |
| `ATTACHED` | Artifact carries the DOI |

If attaching a `PUBLISHED` DOI to the artifact fails, `POST /datacite/dois` (`state: "publish"`)
answers 502 with `parameters.reconciliationRequired` and `parameters.doi` (form start and draft
saves answer 409 with the same fields); repeating the publish request attaches the DOI without
re-calling DataCite. Replaced DOIs are kept in `supersededDois`. Inspect a record with:

```cypher
MATCH (r:CedarDoiRegistration {sourceArtifactId: $id})
RETURN r.doi, r.state, r.supersededDois, r.createdBy, r.createdAt, r.updatedAt
```

Attaching a DOI manually via `PATCH /{collection}/{id}/annotations` leaves `CedarDoiRegistration`
unchanged until the next DOI request reconciles it to `ATTACHED` (answering 409).

**DOI metadata authorization gate (`GET /datacite/doi-metadata/{id}`).** Because this route sends
the deployment's DataCite Basic Auth repository credentials (which can read unpublished drafts),
`DataCiteResource.getDOIMetadata` resolves the owning CEDAR artifact from Neo4j
(`CedarDoiRegistration` or historical artifact `doi`) and verifies `READ_RESOURCE` before calling
DataCite. A signed-in caller without read access to that artifact receives `403 Forbidden`
(`noReadAccessToArtifact`) and an unowned DOI receives `404 Not Found` (`resourceNotFound`), with
zero upstream requests sent to DataCite.

**Gated local stand-in DataCite DOI E2E journey (`datacite-doi`).** Registered in
`ops/e2e/journey-registry.mjs` and `ops/e2e/journey-scenarios.json` so `cedarcli test e2e` runs it
as part of the gated split tier (or standalone via `npm run smoke:datacite-doi` in `ops/e2e`). The
journey starts a loopback-only HTTP stand-in DataCite server (`ops/e2e/datacite-standin.mjs`, bound
to `127.0.0.1:0` — never contacting `api.datacite.org` or `api.test.datacite.org`) and an isolated
temporary `cedar-bridge-server` instance pointed at it, then verifies draft DOI creation and
authorized metadata read, the `403 noReadAccessToArtifact` / `404 resourceNotFound` gate with zero
DataCite calls, findable DOI minting with artifact `_annotations` + graph `doi` projection +
`ATTACHED` registration state, and clean teardown of temporary artifacts, Neo4j registration nodes,
and local processes.

### CompTox PFAS Registry and Vocabulary Adapter

- **Bridge server (`PFASSTRUCTV6`):** `cedar-bridge-server` (`SubstanceRegistry`) loads the pinned
  versioned EPA CompTox list `PFASSTRUCTV6` (21,029 substances; never the floating `PFASSTRUCT`
  alias) into memory (with optional disk cache via `compToxCacheFile` / `compToxRefreshHours` in
  `config.yml`).
- **Offline CompTox vocabulary adapter (`metadatacenter/cedar-adapters`, `comptox/`):** Fetches
  audited EPA SRS and CTX API v1.2.0 collections, archives raw responses with SHA-256 provenance
  (never writing `CEDAR_COMP_TOX_API_KEY` to disk or logs), and emits
  [`CEDAR-VOCAB-JSON` v1](TERMINOLOGY-RUNBOOK.md#neutral-vocabulary-files) for
  `IngestJob --source neutral-file --source-system epa`.
  - **Supported vocabularies (10):** `epa-pfas` (`EPA-PFAS`), `epapfascat` (`EPAPFASCAT`, 112
    category DTXSIDs; per-category child lists deferred pending `USEPA/ccte-api-chemical#10` &
    `#104`), `pfastriv2` (`PFASTRIV2`), `pfoapfoscerclav1` (`PFOAPFOSCERCLAV1`), `pfasdev5`
    (`PFASDEV5`), `cpdat-puc` (`CPDAT-PUC`, 4-level hierarchy), `cpdat-lpt` (`CPDAT-LPT`, 2-level
    hierarchy), `mmdb-media` (`MMDB-MEDIA`), `cpdat-func-use` (`CPDAT-FUNC-USE`, OECD attribution
    recorded in `provenance`), and `toxcast-assays` (`TOXCAST-ASSAYS`).
  - **Beilstein synonym policy:** Defaults to `drop` (`BeilsteinSynonymFilter` drops the
    `beilstein` synonym bucket, `BRN *` registry numbers, and `Beilstein Handbook` references; pass
    `--beilstein keep` explicitly to opt in).
  - **Copyright and licensing allowlist (`ComptoxLicensePolicy`):** Permits only audited
    EPA/federal public-domain lists and approved open-license vocabularies with recorded
    attribution; never trusts CTX `type: "federal"` alone; explicitly refuses restricted third-party
    lists (`DRUGBANK`, `DRUGBANKV2`, `T3DB`, `LIPIDMAPSv2`, `COSMOSDB`, `SWISSLIPIDS2022`) and CC
    BY-SA Wikipedia lists (`WIKIANTISEPTICS`, `WIKIFLAVORS`) before any upstream call or emission.

### Recovering an Existing DOI Attachment

When an artifact document already carries `_annotations["https://datacite.com/doi"]["@id"]` but its
Neo4j projection lacks the DOI (blocking conditional verbatim writes with `doiCanNotBeAltered`),
repair the graph attachment via `PATCH /{collection}/{id}/annotations` with `{"doi": "<exact-doi>"}`
(historical pre-rename deployments exposed `POST /command/annotations/doi` or
`POST /command/set-doi` taking `@id` and `doi`). This does not call DataCite, updates Neo4j only,
rejects any different DOI, and is idempotent for the exact stored DOI.

1. Retain the current document, strong ETag and `/details` output (check graph `doi` on the
   `pathInfo` entry matching the artifact `@id`, not the details root).
2. Issue the annotation patch, then read both back: confirm the document body and ETag are unchanged
   and the graph `doi` matches (graph modification provenance advances; document provenance does
   not).
3. Proceed with any pending conditional `PUT ?verbatim=true` repair using the current strong ETag.

After reconciliation, an ordinary update to a draft template or an editable instance must
preserve the exact DOI annotation. Send the current strong ETag in `If-Match`. A successful
JSON `PUT` returns a resource record whose ETag has a `-resource-record` suffix and identifies
the same new revision as the document ETag. If the update removes or replaces the DOI, the
resource server returns HTTP 400 (`doiCanNotBeAltered`) before forwarding a write. The
document, its ETag and the graph DOI stay unchanged.

Note: both Java and TypeScript annotation readers reject scalar/array/null annotation entries,
empty annotation objects and stray element-instance `@id` keys inside `_annotations`, and reject
raw ASCII spaces/control characters in identifiers without trimming or auto-encoding.

## Identifiers: What a Client Sends, and What the Server Fills

Only the repository assigns identity. Clients request assignment using **`null` where the key is
required, absence where it is not**:

| What | A draft writes (JSON) | Who fills it |
|---|---|---|
| An artifact's own `@id` | `null` (key required) | Server on create |
| An element occurrence's `@id` | `null` or key omitted (templates type it `["string", "null"]`) | Server on create and update |
| An attribute's `@context` term | Omitted | Server on create and update |
| A template child's property IRI | Omitted | Server on create and update |

- **JSON vs YAML authoring:** JSON requires `@id: null` on create (absent `@id` or a populated IRI
  both return `400`). YAML omits `id` for minimal authoring (`id: null` is refused); updates over
  YAML must state `id`. `POST /artifact-validations/{resource_type}` accepts both JSON (including
  composite instance+template bodies) and YAML with the same transcoding rules as write routes
  (unparseable YAML returns `400`).
- **Ordinary write normalization (`LinkedDataUtil`):** Before validation on ordinary `POST`/`PUT`,
  the server mints `…/template-element-instances/<uuid>` for null/omitted occurrence IDs and
  `…/properties/<uuid>` for unmapped named attribute-value members (whether populated or null, in
  the immediate parent's local `@context`, preserving any supplied mapping) and non-static schema
  children (adding children to `@context.required`), strips blank unnamed draft attribute rows,
  prunes orphan repository-minted `@context` terms not declared by the template or used by
  attribute-value fields (preserving author-chosen vocabulary IRIs), and derives JSON Schema `title`
  (`<name> <kind> schema`) and `description` (preserving existing generator attribution, or
  defaulting to `generated by the CEDAR Artifact Library`). Verbatim writes perform none of these
  normalizations: stored and verbatim templates/elements must carry a valid absolute property IRI
  for every ordinary (non-static, non-attribute-value) child field and child element, and stored
  and verbatim instances must carry a valid property IRI in the immediate parent's local `@context`
  for every named attribute-value member at root or any nested single or repeated element, even when
  the member's `@value` is `null` (an ancestor `@context` mapping does not satisfy a nested member).
  `POST /artifact-validations/{template|element}` runs `addChildPropertyIris` only for minimal YAML
  authoring bodies (without `id`) so it matches `POST` writes while validating JSON and full YAML
  strictly.
- **Immutability & strict defect handling:** Existing populated identifiers are never overwritten,
  and empty strings `""` are invalid (strict readers refuse them; the `FEBRUARY_2024` TS
  compatibility reader/CEE maps a legacy empty occurrence `@id` to `null` so an ordinary save can
  request minting). Ordinary updates validate inherited defects as submitted (malformed
  `pav:derivedFrom`, bad child mappings/occurrence IDs, missing child `$schema`, reserved/colliding/
  duplicate attribute names are rejected with 400; `skip_validation` never bypasses checks). See
  [Ordinary Write Normalization and Template Impact](#ordinary-write-normalization-and-template-impact).
- **Schema-child provenance:** When a child's property key changes, provenance follows an
  unambiguous definition identity (using distinct property IRIs when one library definition appears
  multiple times) so unchanged definitions keep creation/modification timestamps without swapping
  authorship; incoming provenance cannot override matched stored provenance.

### One Document per Identifier, Which the Store Enforces

Every artifact operation assumes at most one document per `@id` across all five MongoDB collections:
`templates`, `template-elements`, `template-fields`, `template-instances` and `value-constraints`.
Neither the server nor document copies create indexes automatically; provisioning runs once via
`artifactServer-initDB` (native / `SystemReset`) or `create-indices.js` (Docker first boot).

Verify collections and unique `@id` indexes:

```bash
cedarcli check stores
```

For installations predating standalone value constraints, follow the
[first deployment procedure](PROD-DEPLOY-RUNBOOK.md#first-deployment-with-standalone-value-constraints)
so both the unique `@id` index and the partial unique predecessor index are provisioned. On a host
without `cedarcli`, inspect, verify zero duplicates first, then build online (MongoDB 8.0):

```bash
MONGO_URI="mongodb://$CEDAR_MONGO_APP_USER_NAME:$CEDAR_MONGO_APP_USER_PASSWORD@$CEDAR_MONGO_HOST:$CEDAR_MONGO_PORT/cedar"
COLS='["templates","template-elements","template-fields","template-instances","value-constraints"]'

# 1. Inspect existing unique @id indexes
mongosh "$MONGO_URI" --quiet --eval "for (const n of $COLS) { const u = db[n].getIndexes().filter(i => i.key['@id'] && Object.keys(i.key).length === 1 && i.unique && !i.partialFilterExpression); print(n, u.length ? 'unique index present' : 'NO UNIQUE INDEX'); }"

# 2. Confirm zero duplicate @id values (duplicates need an owner decision, not an automatic merge)
mongosh "$MONGO_URI" --quiet --eval "for (const n of $COLS) { const r = db[n].aggregate([{\$group:{_id:'\$@id',c:{\$sum:1}}},{\$match:{c:{\$gt:1}}},{\$group:{_id:null,ids:{\$sum:1},docs:{\$sum:'\$c'}}}],{allowDiskUse:true}).toArray(); print(n, r.length ? r[0].ids + ' duplicated ids across ' + r[0].docs + ' docs' : 'no duplicates'); }"

# 3. Create unique @id indexes online
mongosh "$MONGO_URI" --quiet --eval "for (const n of $COLS) { print(n, db[n].createIndex({'@id':1},{unique:true})); }"
```

Artifact checks all five collections at startup (off the startup thread), logs `INFO`/`ERROR`, and
publishes the reporting-only `artifactIdIndex` health check (stays green so an unprovisioned
workstation does not block `cedarcli native health`). Embedded test MongoDB creates these indexes
automatically.

## YAML Is a Native Artifact Format

Both resource and artifact negotiate YAML directly on `/templates`, `/template-elements`,
`/template-fields`, `/template-instances` (`GET`, `POST`, `PUT`, and resource `/{id}/download`) via
shared `ArtifactYamlTranscoder` (`cedar-server-rest-library`). Supported media types:
`application/yaml` (RFC 9512) and `application/x-yaml` (JSON remains default when `Accept` is absent
or `*/*`; unsupported `Accept` → 406). Storage remains JSON — YAML is transcoded per request. An
artifact unreadable by the artifact library still serves stored JSON if `Accept` allows JSON, else
406.

```bash
ID='https%3A%2F%2Frepo.metadatacenter.orgx%2Ftemplates%2F<uuid>'
curl -sk -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" -H 'Accept: application/yaml' \
  "https://resource.metadatacenter.orgx/templates/$ID" -o t.yaml
curl -sk -X PUT -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" -H 'Content-Type: application/yaml' \
  --data-binary @t.yaml "https://resource.metadatacenter.orgx/templates/$ID"

# Minimal YAML authoring (no id or provenance required)
printf 'type: template\nname: Minimal\n' | curl -sk -X POST -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" \
  -H 'Content-Type: application/yaml' -H 'Accept: application/yaml' --data-binary @- \
  "https://resource.metadatacenter.orgx/templates?folder_id=<encoded-folder-id>"
```

- **`?compact=true` is read-only:** drops provenance, version, status, modelVersion and nested IDs
  (retaining root ID and semantic data IRIs); writing it back returns `400`. Compact
  render/read/render is a fixpoint; full YAML round trips are lossless (including `_ui._size` on
  nested `static-image` and `static-youtube-video` fields, pinned by `YamlAsymmetryProbeTest` and
  `YamlNegotiationTest`).
- **`?format=` overrides `Accept`** on reads and downloads (`jsonld`, `json`, `yaml`, `rdf-nquad`;
  `rdf-nquad` returns 406 for schema artifacts).
- **Canonical plain scalars (`YamlPlainScalarPolicy`):** Both writers leave scalars unquoted only
  for the nine controlled-vocabulary keys `type`, `modelVersion`, `status`, `version` (`N.N.N`),
  `datatype`, `action`, `granularity` and `inputTimeFormat` when their value belongs to
  that key's model vocabulary; everything else (IRIs, timestamps, user text, `sourceSystem`) stays
  double-quoted. Readers accept both quoted and plain forms.

### The Meta-Schemas Are Generated

`cedar-model-validation-library/src/main/resources/*-meta-schema.json` are generated outputs merged
from `schema/` fragments by `scripts/generate-meta-schemas.sh`. **Always edit fragments and
regenerate; never edit generated files directly.** Verify zero pre-existing drift before editing:

```bash
cd "$CEDAR_HOME/cedar-model-validation-library/scripts" && bash generate-meta-schemas.sh
cd .. && git status --short src/main/resources/   # must be empty before editing
```

Before tightening any meta-schema rule, audit production with
`ops/artifacts/cedar_artifact_rest_audit.py` and repair affected data first — `?verbatim=true`
validates too, so a premature tightening blocks repairs.

### Comparing the Two Model Libraries

`cedar-artifact-library` (Java) and `cedar-model-typescript-library` (TypeScript) implement the same
model and must agree across JSON, full YAML and compact YAML.

- **Corpus parity & JSON-through-YAML gates:** Run from `cedar-model-typescript-library` (self-contained):

```bash
npm run parity:yaml
npm run parity:json
npm run verify:java-lock:source
npm run verify:java-defaults
```

  `JsonThroughYaml-references.spec.ts` (TS `npm test`) and `CorpusYamlTripVerifier` (Java
  `./mvnw verify` under the `corpus-verifiers` profile whenever `../cedar-test-artifacts/artifacts`
  is present, skipped by `-DskipTests`) verify JSON → model → YAML → model → JSON against declared
  normalization families (`yamlTripExpectations.ts` / `corpus-yaml-trip.json`). `CorpusFixtureVerifier`
  checks corpus inventory (`corpus-inventory.json`), source renderings (`corpus-source-rendering.json`)
  and pinned bad fixtures (`corpus-expected-rejections.json`, including `cee-suite/086`).
  `npm run verify:java-defaults` reads Java's five sealed default-value interfaces directly.
- **Concordance matrices (field, instance value, multiplicity, instance shape, instance types,
  YAML key vocabulary):** Java generates normative fixtures; TypeScript vendors them with SHA-256
  and Java commit provenance. `cedarcli check concordance` fails when a fixture's locked Java repo
  has moved `src/main` since the lock commit. Regenerate and sync after intentional Java contract
  changes:

```bash
# In cedar-artifact-library (Java 21):
./mvnw -Dtest=FieldConcordanceMatrixTest -DupdateFieldConcordance=true test
./mvnw -Dtest=InstanceValueConcordanceMatrixTest -DupdateInstanceValueConcordance=true test
./mvnw -Dtest=MultiplicityConcordanceMatrixTest -DupdateMultiplicityConcordance=true test
./mvnw -Dtest=InstanceShapeConcordanceMatrixTest -DupdateInstanceShapeConcordance=true test
./mvnw -Dtest=InstanceTypesConformanceTest -DupdateInstanceTypesConformance=true test
./mvnw test-compile exec:java -Dexec.classpathScope=test \
  -Dexec.mainClass=org.metadatacenter.artifacts.model.reader.CorpusYamlKeyVerifier \
  "-Dexec.args=../cedar-test-artifacts --write"

# Commit Java changes first (or pass --working-tree for uncommitted review), then in cedar-model-typescript-library:
npm run sync:concordance
npm run test:concordance
```

  (`InstanceTypesConformanceTest` writes `src/test/resources/concordance/instance-types.json`,
  copied to TS `itest/resources/concordance/java-instance-types.json`.)
- **Core shared model parity rules:**
  - **Server read+render write check:** After schema validation passes on a write, the artifact
    server reads the exact outgoing document with `cedar-artifact-library` and renders JSON + full
    YAML (discarding outputs), refusing any document readers cannot open or writers cannot serve.
  - **Strict YAML key checking:** Both YAML readers track every key read per mapping and refuse the
    first unrecognized key with its path (enforced across libraries by `CorpusYamlKeyVerifier` and
    `YamlKeyVocabularyConcordance`; see
    [Keys Outside the Form](https://metadatacenter.readthedocs.io/en/latest/yaml-spec/core-structure/#keys-outside-the-form)).
    Reading compact YAML requires explicit opt-in (`YamlArtifactReader(true)` / `getStrictForCompact()`).
  - **Child property IRIs:** Both validators (`CedarValidator`, `SchemaArtifactValidator`), both
    JSON readers (`JsonArtifactReader`, `JsonContainerArtifactReader`), and both expanded/full YAML
    readers (`isCompact = false`) require a valid absolute property IRI on every ordinary child
    field and child element (in JSON `properties.@context.properties.<child>` and YAML
    `configuration.propertyIri`). Static fields and attribute-value groups remain exempt from
    requiring one (explicit attribute-value IRIs are still validated and preserved), compact YAML
    (`isCompact = true`) remains exempt as the read-only display form, and pre-minting server paths
    use `JsonArtifactReader.forAuthoring()`.
  - **Ontology service addresses & attribute-value group IRIs:** The ontology service address (`uri` or `sourceUri` in JSON and `sourceServiceUri` in YAML) is
    optional, preserved verbatim when present and never synthesized when absent. Explicitly mapped
    attribute-value group property IRIs are preserved in `properties.@context.properties` (outside
    `@context.required` and instance inflation). Standalone attribute-value writers emit the
    `type: array`, `minItems: 0`, `items` envelope while remaining compatible with legacy unwrapped
    input.
  - **Instance types & annotations:** `instanceJsonLdTypes` / `instanceTypeSpecifications` preserve
    ordered IRI sets (scalar YAML `instanceType` for one, list for multiple). Both template writers
    always emit canonical optional `_annotations` and its `@nest` context mapping.
  - **Child `_ui`, `header`/`footer`, and cardinality:** `continuePreviousLine`,
    `hidden` and `requiredValue` stay confined to valid container schemas
    (`ChildLinePlacementTest`); elements preserve `header` and `footer`. Both libraries
    refuse `maxItems < minItems` and attribute-value `minItems > 0`, and omit legacy `maxItems: 0`.
    Completion fills repeated children to their declared lower bound.
  - **Reserved names & YAML envelope keys:** `ReservedNames` forbids `@`-prefixed names, CEDAR
    instance metadata keys, and `__proto__`/`constructor`/`prototype` (TS dictionaries use null
    prototypes). Exact key matching permits names like `schema`, `schemaValue`, `schema:custom`
    (fixed prefixes `schema`, `rdfs`, `xsd`, `pav`, `oslc`, `skos` reuse their standard binding).
    Attribute-value group keys additionally reserve their container's YAML envelope keys (elements
    reserve `type`, `id`, `children`, `name`, `description`, `createdOn`, `createdBy`, `modifiedOn`,
    `modifiedBy`; templates reserve the template envelope including `annotations`, `isBasedOn`,
    `derivedFrom`, `instanceType`).
  - **Unicode IRIs (RFC 3987):** Field readers preserve exact lexical Unicode IRIs (including
    U+00A0) without percent-encoding them; Java's `FieldInstanceArtifact.jsonLdIdIri()` and
    `withIriValue(String)` keep exact lexical spelling while `jsonLdId()` stays a `URI` view.
    Artifact and element-occurrence IDs retain stricter rules.
  - **Numeric formatting & `$schema`:** Both libraries write a double with the fewest
    digits that identify it, as Java has since 19 and JavaScript always has. A retained fixture
    holds both to the same spellings.
    Both readers require the canonical draft-04 `$schema` at artifact roots while allowing nested
    legacy fields/elements to omit it on input and restoring it on write (artifact server requires
    it on all wire writes).
  - **Two intentional harmless reader differences:** Java accepts (and TS refuses) hybrid documents
    with `modelVersion` only at root; compact YAML root metadata defaults to Draft `0.0.1` in Java
    while TS preserves absence; empty arrays in instances classify as empty multi-instance field in
    Java vs empty list in TS while emitting identical bytes.

## Shared text and identifier contract

`cedar-model-validation-library` owns pure Java `TextPolicy` and `IdentifierPolicy`;
`cedar-model-typescript-library/policy` (CJS/ESM/UMD, browser global `CedarValidationPolicy`)
exposes identical rules. Contracts are position-specific — never substitute generic `trim`, `\s`,
Unicode `White_Space`, locale-sensitive lowercasing or blanket NFC/NFD normalization:

| Position or operation | Contract |
| --- | --- |
| Blank child/attribute names and pinned terminology version IDs | Explicit Java 17 whitespace set in `TextPolicy` (`U+001C–U+001F` are blank; `U+00A0`, `U+2007`, `U+202F`, `U+FEFF` are not) |
| Artifact and terminology identifiers | Absolute IRIs representable by Java `URI`; reject malformed escapes, forbidden Unicode, unpaired surrogates, repeated `#` |
| Field-value IRIs | RFC 3987 rules via `IriReference`; preserve exact RDF spelling including permitted Unicode spaces; relative-reference rules are position-specific |
| HTTP(S) addresses entered in editors | IRI syntax plus required authority/host; URL serialization is never stored |
| Schema string length | Unicode code points (non-BMP emoji = 1; `e` + combining accent = 2) |
| Display abbreviation & highlight boundaries | Graphemes via `DisplayText`; search keys use locale-independent lowercase + NFC on derived text only (stored keys remain distinct across NFC/NFD) |
| Manual IRI input padding | Authoring affordance strips ASCII space/tab/CR/LF only; readers/writers never trim, and `U+FEFF` is never discarded |

`cedar-model-validation-library/src/test/resources/concordance/text-policy.json` is the normative
corpus, vendored into TypeScript and synced via `npm run sync:concordance` / `npm run test:concordance`.

### Numbers, Timestamps and Source Parsing

- **Numbers (`NumericPolicy`):** Explicit ASCII decimal grammar (signed decimals and exponents; no
  trimming, suffixes, hex floats, localized separators, NaN or infinity) with exact comparison
  (`BigInteger`/`BigDecimal` in Java; `ExactDecimal` in TS — use `JsonSourcePolicy.clone` and
  `stringify` at wire boundaries because native `JSON`/`structuredClone` drops precision). MongoDB
  stores fractional numbers as `Decimal128` beside legacy doubles, and `GenericLDDaoMongoDB` renders
  both as plain JSON numbers (never Extended JSON `{"$numberDecimal": ...}`, which validator refuses
  and releases 2.9.25–2.9.28 erroneously emitted).
- **Timestamps (`ProvenanceTimestamp`):** Requires explicit offset, validates calendar dates,
  preserves offset and up to 9 fractional digits, accepts historical colonless offsets. (Legacy
  typed user records retain offsetless compatibility; OpenSearch continuation tokens retain float
  score types.)
- **Source parsing (`ArtifactSourceParser` / `JsonSourcePolicy` / `YamlSourcePolicy`):** Rejects
  duplicate decoded keys, trailing tokens, custom YAML tags, nonfinite numbers, unsupported key
  structures, cyclic aliases and excessive expansion; reads decimals without binary rounding; uses
  YAML 1.2 core scalars (`yes`, `on`, dates remain strings; leading zeroes are not octal; `0o`/`0x`
  exact; unquoted instance values such as `007` or `1e3` preserve lexical text `"007"` / `"1e3"`).

### Regex Evaluation and Compatibility

Field regexes use ECMAScript syntax, no implicit flags, and full-value wrapping `^(?:pattern)$`
(never substitute `java.util.regex` or a browser's own engine, or add `u`/`i` flags). Both libraries
answer a pattern with one matcher written twice, `PatternMatcher.java` in
`cedar-model-validation-library` and `PatternMatcher.ts` in the TypeScript model library. They take the
same steps in the same order, so they also agree on the pattern that takes too much work, which is any
that needs more than 1,000,000 steps. A change to one is made to the other in the same way.

Normative cases live in `regex-policy.json` in the validation library, each with its answer and its
number of steps. The TypeScript library holds a copy with commit/hash provenance, which
`npm run sync:concordance -- --matrix regex-policy` refreshes. A change that moves any count fails both
suites until the cases are recorded again.

### Offline Compatibility Replay

`ops/artifacts/cedar_policy_replay.py` replays text, identifier, timestamp, numeric, regex and
source-parsing parity across retained offline audit caches without contacting any deployment:

```bash
# Collect distinct scalar inputs & stratified document samples (50 ordinary + 50 Unicode/pattern per kind)
python3 ops/artifacts/cedar_policy_replay.py extract --schema-db <corpus.sqlite> --instances <sources> --output <dir>
python3 ops/artifacts/cedar_policy_replay.py sample --schema-db <corpus.sqlite> --instances <sources> --output <values.jsonl>

# Compile adjacent Java bridge and evaluate both freshly built libraries (Java 21)
python3 ops/artifacts/cedar_policy_replay.py run --values <values.jsonl> --output <dir> \
  --java-classpath <classpath> --typescript-library <model-library/dist/index.js>

# Re-compare saved runs (exit non-zero on missing output or any disagreement)
python3 ops/artifacts/cedar_policy_replay.py compare --values <values.jsonl> \
  --java <java.jsonl> --typescript <typescript.jsonl> --output <summary.json>
```

The source lane checks each library against the original body so identical loss in both cannot pass.

## Building CEDAR

`cedarcli build java` is the authoritative full build: it compiles, tests and installs in dependency
order. The platform takes three Maven processes (`cedar-parent`, then libraries + servers together via
`cedar-project`'s `-Plibraries` reactor profile, then `cedar-clients`). The three Java MCP servers
follow, one process each, for those cloned under `$CEDAR_HOME/mcp`. They build here so that their jars
stay current, and they [release on their own](MCP-RUNBOOK.md#releases). Build a single repository
with `cedarcli build this --wd "$PWD"`, or individual reactors with `cedarcli build libraries`,
`cedarcli build project` and `cedarcli build all`. The CLI loads the selected profile, pins JDK 21
(the enforcer requires Java `[21,22)`), and surrounds each Maven process with embedded-Mongo orphan
guards.

- **Standalone Java clients.** `cedarcli build java-clients` runs Maven verification for the
  cloned adapters, Artifact MCP and CEE MCP. It passes the version from `cedar-parent/pom.xml`
  as `-Dcedar.version` without editing files. The full Java build supplies the same override
  to its two MCP consumers. Build the platform first to test local library edits. A version
  selects a SNAPSHOT line and does not identify a specific build of each library.
  To verify another client, use `cedarcli build java-clients --repo spreadsheet-validator-api`.
  Give each client one root `cedar.version` property, use `${cedar.version}` for all platform
  dependencies and inherit managed versions in modules. Add a regular consumer to
  `CLIENTS` in `cedar-cli/org/metadatacenter/java_clients.py` to include it by default.
  `cedarcli check versions` detects drift. Use `cedarcli check java-clients` to preview
  [post-release updates](RELEASE-RUNBOOK.md) to the standalone defaults.

- **Maven wrapper & settings:** Java repos pin `./mvnw` to 3.10.3 (`mvn` may still be needed for
  external `-f` invocations; container builds use `MAVEN_BUILDER_VERSION` in
  `cedar-images-base.sh`). If shared personal `~/.m2/settings.xml` sends snapshots to a legacy
  Sonatype URL (HTTP 402), point local `develop` installs at the CEDAR Nexus settings in
  `$CEDAR_HOME/set-env-internal.sh` (verify via `cedarcli build java --dry-run`):

```bash
if [ "$CEDAR_PROFILE" = develop ] && [ -z "${CEDAR_MAVEN_BUILD_SETTINGS:-}" ]; then
  export CEDAR_MAVEN_BUILD_SETTINGS="$CEDAR_HOME/cedar-parent/.m2/nexus-settings.xml"
fi
```

- **Tests & CI-only checks:** All Java build commands (`this`, `parent`, `libraries`, `project`,
  `clients`, `java`, `all`) run `./mvnw clean install` with backend-free tests by default (pass
  `--skip-tests` explicitly for a compile/install loop; immutable trains use `-DskipTests`, and
  release validation tests the release variant only). `cedarcli build java` requires
  `$CEDAR_HOME/cedar-test-artifacts` so `cedar-artifact-library`'s three corpus verifiers cannot be
  skipped silently. Three checks run only in CI: `cedar-model-validation-library` meta-schema
  regeneration, `cedar-keycloak-event-listener` provided-platform check, and `-Popensearch-it`.
- **Parallelism & fork isolation:** `cedarcli build java` passes `-T <cpus>` (capped at 16;
  override with `--jobs N`, `--jobs 1` for serial; frontend concurrency is documented in
  [FRONTEND-RUNBOOK.md](FRONTEND-RUNBOOK.md#bounded-parallel-builds-and-test-gates)). Within each
  Surefire JVM, JUnit classes run serially. `cedar.test.forkCount` defaults to `1` (raising it speeds
  single-module builds such as `-Dcedar.test.forkCount=4` on artifact server, while hurting full
  multi-module builds); paths written outside the JVM use `${surefire.forkNumber}`.
  `cedar-resource-server-application` overrides this with `cedar.resource.test.forks=4` (set to `1`
  for serial diagnosis; each fork owns one static `EmbeddedCedarNeo4j`). Build reports and
  `testSummary` diagnostics land under `.cedar/build-reports/`; the `cedar-development` source guard
  fingerprints only build profiles/tooling so concurrent audit or doc edits do not invalidate builds.
- **Executable short temporary storage:** `cedarcli` gives each build a private executable workspace
  under `$CEDAR_HOME/.cedar/build-tmp/` (sharing only `$CEDAR_HOME/.cedar/frontend-npm-cache`, which
  is always safe to delete) and passes `java.io.tmpdir` via `JAVA_TOOL_OPTIONS` (works even when
  `/tmp` is `noexec`). Because embedded MariaDB Unix sockets cannot exceed 103 characters, roots
  longer than 60 characters fall back beside `$HOME`; set `CEDAR_BUILD_TMPDIR` (≤60 chars on an
  executable filesystem, without competing `-Djava.io.tmpdir` flags) if `$CEDAR_HOME` is `noexec`.
- **Clean rebuilds, shading & thin libraries:** Always install `cedar-parent` → libraries →
  consumers after changing shared config or dependencies, and use `clean` after shared-library edits
  (incremental shaded jars can retain stale dependency classes — verify entry timestamps with
  `unzip -l <server-jar> | grep <class>`). Avoid piping `mvn` through early-closing readers (see
  [Troubleshooting](#troubleshooting)). Only deployable servers shade, centrally configured via
  `cedar-shade` in `cedar-parent` (`cedar.shade.phase=package`, `cedar.shade.main.class`); a valid
  shaded jar has one merged ~22 KB `Log4j2Plugins.dat`, a `Main-Class` manifest entry, and boots
  with zero `StatusLogger` errors. Shared libraries (`cedar-config-library`, `cedar-core-library`,
  `cedar-model-library`, etc.) must stay thin jars declaring their own dependencies.

## Continuous Integration

Every Java repository builds in GitHub Actions (`.github/workflows/ci.yml`) on push/PR to `develop`
and manual dispatch using Temurin Java 21, Maven cache (falling back to the newest prior cache
across release version bumps), `BMIR_NEXUS_USERNAME`/`BMIR_NEXUS_PASSWORD`,
`./mvnw --update-snapshots verify`, and uploaded `surefire-reports` + `coverage-reports` artifacts.
`cedar-microservice-libraries` and `cedar-resource-server` also run `-Popensearch-it` against a
disposable OpenSearch 2.19.9 container; `cedar-libraries` and `cedar-project` check out sibling
repos beside themselves. Timeouts: 20 min per component, 30 min with OpenSearch, 45 min for
`cedar-project`.

- **Nexus CE rate limit:** BMIR Nexus Community Edition refuses uploads past 100,000 requests in
  24 h (404s count). `.m2/nexus-settings.xml`, `ops/build/maven-train-settings.xml` and Docker
  `config/m2/settings.xml` list Maven Central ahead of Nexus so Nexus handles CEDAR artifacts only
  (Docker image builds use Nexus's Central proxy to avoid Central 429s during parallel train
  builds). Check Nexus dashboard usage before retrying a 502/403 upload. For immutable build trains
  and Nexus repository layout, see [BUILD-RUNBOOK.md](BUILD-RUNBOOK.md).
- **CI environment block parity:** Because `cedar-test-support-library` ignores process env, every
  Java `ci.yml` keeps only the minimal block (`CEDAR_HOME`, OpenSearch host/port) mirrored from
  `ops/checks/ci-env-block.yml` and verified by `ops/checks/check_ci_env.py`. Check and repair drift
  across repos locally:

```bash
cedarcli check ci-env            # report drift and undeclared variables
cedarcli check ci-env --apply    # rewrite drifted ci.yml blocks
```

- **Embedded MongoDB & OpenSSL 3 on Linux runners:** Flapdoodle 5.0.0 (`Version.Main.V8_0`) uses
  the Ubuntu runner's system OpenSSL 3 (`libssl.so.3`/`libcrypto.so.3`); no OpenSSL 1.1 installer
  is required. When the runner image or Flapdoodle selector changes, dispatch `ci.yml` on a
  temporary branch with empty `~/.embedmongo` and confirm via `ldconfig -p` and `readelf -d` on the
  extracted `mongod` under `~/.embedmongo/fileSets`.

### Local CI

`cedarcli ci run` executes a repository's push-to-`develop` GitHub workflows locally at an exact
commit and records evidence accepted by `cedarcli check ci`, train preflight,
`cedarcli release plan|start`, development verification and `cedarcli release npm` (GitHub Actions
continues publishing snapshots/dev packages and checking PRs).

```bash
cedarcli ci coverage                                    # covered repos + drift check
cedarcli ci run cedar-core-library                      # run one repo at origin/develop
cedarcli ci run --all --jobs 3                          # all registered repos
cedarcli ci run cedar-workspace --revision cedar-workspace=<commit>
cedarcli ci status                                      # local CI verdicts for develop heads
cedarcli ci status --post                               # publish cedar/local-ci commit statuses
```

- **Execution model:** Reads `.github/workflows/*.yml` directly at the target commit (applying
  branch/path filters and matrix legs) into clean workspaces with pinned Java 21, Node 26.15.1,
  Python 3.10/3.12 (`uv python install 3.10 3.12` on macOS if Homebrew lacks them) and an isolated
  Maven repo (`~/.cedar/local-ci/maven`) so working-tree installs never mask Nexus snapshots.
  OpenSearch jobs serialize via `$CEDAR_HOME/.cedar/locks`. `ops/checks/local-ci.json` records
  explicit local differences (skips, substitutions, Docker requirements, `linux` container legs
  built from `cedar-cli/assets/local-ci/runner.Dockerfile`); `cedar-docker-build` stays on GitHub
  because it builds x86_64 images. Clean up containers left by an interrupted run with:

```bash
docker rm -f $(docker ps -aq --filter label=org.metadatacenter.local-ci)
```

- **Push ranges.** Path filters compare the commit before the entire push with the target.
  The parent of the last commit may omit earlier changes in the push. With no matching push
  event or recorded base, local CI includes every potentially triggered workflow and defers
  jobs that need the exact base to GitHub. This can include design-token adoption, the
  dependency scanner and release tooling jobs. `GITHUB` identifies these expected handoffs.
  `DRIFT` means the registry does not explain a difference.
- **Reusing evidence.** A local result records its push base or that it considered all paths.
  A result scoped to a particular base only applies to that same range. Rerun older local
  checks when no current Actions run answers. Posting a pre-range record again cannot
  establish what ran. The two release attestations for verified mechanical changes start
  with `release-v2` and the full commit SHA. Earlier attestations, empty descriptions and
  unrecognized descriptions supply no evidence.
- **Local substitutions:** A registry substitution can override individual step environment
  variables alongside its command. Other variables, conditions and outputs still come from the
  workflow. Template Designer compares with the exact parent locally. If that baseline cannot
  build, use GitHub for the comparison with a proven passing ancestor. The local job receives
  no GitHub token. The three Java MCP servers resolve their dependency trees locally with
  `./mvnw dependency:tree`. Only GitHub submits those trees to the dependency graph.
- **`cedar-project` Error Prone & NullAway:** Pushes changing `pom.xml` or the CodeQL workflow
  require GitHub for the full reactor CodeQL analysis and security report. On other pushes
  `cedarcli ci run cedar-project` runs both Maven
  verification and `error-prone.yml:analyze` (NullAway compile, clean Error Prone compile, blocking
  warning check) against committed `develop` sibling checkouts; inspect
  `error-prone-reactor-log/error-prone.log` (check `Compiling` vs `Nothing to compile` across
  non-aggregator modules when validating compiler changes).
- **Evidence & GitHub runner faults:** Evidence writes to
  `~/.cedar/local-ci/evidence/<repo>/<commit>.json` (fingerprinted to the registry entry) and posts
  the `cedar/local-ci` commit status unless `--no-status` is passed. `cedarcli ci coverage` exits
  non-zero if any registered workflow drifts. Gates treat GitHub `startup_failure` or zero-failed-job
  `failure` runs as pending rather than code failures.

### Snapshot Freshness

Merges to `develop` publish mutable `<NEXT>-SNAPSHOT` artifacts to Nexus (except aggregators
`cedar-libraries` and `cedar-project`). Because downstream CI resolves snapshots from Nexus (using
`--update-snapshots`), an unpublished snapshot silently breaks consumers. Check freshness locally
(2-hour default grace period, `--grace-hours` to adjust; runs daily via
`.github/workflows/snapshot-freshness.yml`):

```bash
cedarcli check snapshots
```

If a repository is behind, rerun its failed CI deploy step, or deploy manually when seeding a layer:

```bash
cd "$CEDAR_HOME/cedar-<name>" && ./mvnw --batch-mode deploy --settings .m2/nexus-settings.xml
# requires BMIR_NEXUS_USERNAME and BMIR_NEXUS_PASSWORD
```

For immutable development build trains (`cedarcli publish train [--resume <TRAIN_ID>]`), npm
development packages and stable release publication, see [BUILD-RUNBOOK.md](BUILD-RUNBOOK.md) and
[RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md).

### Automated Dependency Updates

Mend-hosted Renovate reads its config from `main` while targeting `develop` (`baseBranchPatterns`;
MCP repos build outside `cedar-parent` and target `main`). Config changes land on `develop` and take
effect in hosted Renovate after the next release merges to `main`.

- **Control points & holds:** Backend repos extend `local>metadatacenter/cedar-parent:renovate-backend`
  (review-only PRs, 14-day release age, majors and `mvnw` behind approval, Nexus proxy lookups,
  Java 21 hold). `cedar-parent` groups Dropwizard/Metrics/Jetty/Jersey/Hibernate, holds Jakarta EE
  10 (including RESTEasy `<7.0`), HttpClient `<5.7` / HttpCore `<5.5`, Netty 4.2 (4.1 in the Keycloak
  provider profile), Spring `<7.0`, Shiro `<4.0`, and OpenSearch client 2.19, excludes Byte Buddy
  `-jdk5` artifacts, and disables coupled pins (Lucene, reactor-core, hk2-locator, protobuf-java,
  RDF4J, MariaDB4j platform binaries). `cedar-docker-build` watches locked server vars in
  `bin/cedar-images-base.sh`.
- **Dashboard & validation:** Approve/rebase updates in each repo's **Dependency Dashboard** issue
  or `https://developer.mend.io/github/metadatacenter/<repository>` (note **Create/Rebase**
  discards manual branch commits). Validate config changes before committing:

```bash
npm exec --yes --package=renovate@latest -- renovate-config-validator renovate.json
```

`cedar-parent` PRs require `cedarcli build java`, redeploy and `cedarcli test e2e` before merge.
`ops/checks/check_version_pairing.py` runs in `cedar-parent` and `cedar-docker-build` CI to prevent
client/server pin drift.

### The Dependency Graph and Dependabot

Because child POMs inherit versions from `cedar-parent` and transitive jars do not appear in POM
files alone, every resolving Java repo (including the three Java MCP servers; excluding
`cedar-parent`, `cedar-clients`, `cedar-libraries`, `cedar-project`) runs
`.github/workflows/dependency-graph.yml` on pushes to `main` (and manual dispatch) to submit its
resolved `depgraph-maven-plugin` tree to GitHub's dependency graph (retrying `-U` for up to 30 min
so release pushes wait for Nexus publication).

Before trusting an empty Dependabot alert list, verify the latest graph submission succeeded, or
inspect the resolved graph locally:

```bash
gh run list -R metadatacenter/<repository> --workflow dependency-graph.yml -L 1
./mvnw -B --settings .m2/nexus-settings.xml com.github.ferstl:depgraph-maven-plugin:4.0.3:graph -DgraphFormat=json
```

Fix transitive advisories by managing the fixed version in `cedar-parent` (never in individual
leaf repos). **Known inaccurate alert:** GitHub's range for CVE-2026-1337 (Neo4j log-escaping)
flags all versions `<2026.01`, whereas Neo4j backported the fix in 5.26.31
([5.26 changelog](https://github.com/neo4j/neo4j/wiki/Neo4j-5.26-changelog)); CEDAR's locked
5.26.35 includes it — dismiss new occurrences as inaccurate citing that changelog rather than
upgrading Neo4j.

## Dependency and Framework State

Two baselines are locked and must not move without explicit approval: **Java 21** and the **six
infrastructure servers** — MongoDB 8.0.40, MySQL 8.4 LTS, Neo4j 5.26.35, Redis 7.2.17, OpenSearch
2.19.9 (Docker pin updated alongside CLI/workflow/large-store declarations; client 2.19.9) and
Keycloak 26.8.4, including the [Docker build](DOCKER-RUNBOOK.md#keycloak-in-docker).
See the [MongoDB volume procedure](DOCKER-RUNBOOK.md#moving-a-mongodb-50-volume-to-80)
for Docker upgrades from 5.0 to 8.0.

### Infrastructure Version Checks

Run `cedarcli check infrastructure` with the train repositories checked out to verify all source
declarations against `cedar-cli/org/metadatacenter/release_support/toolchain.json` (release
preflight runs the same offline check at captured commits; use `cedarcli check toolchain` separately
for installed binaries):

| Server | Checked source declarations beyond Docker pins, Dockerfiles and Compose |
| --- | --- |
| MongoDB | Homebrew series, Flapdoodle package and Java selectors, large-store image |
| MySQL | Homebrew series, exact Docker patch within series, MariaDB4j wrapper and DB packages |
| Redis | Homebrew formula and archive URL, embedded-redis package |
| OpenSearch | Homebrew formula and archive URL, Dashboards build, both Java workflows, local CI, large-store image + digest |
| Neo4j | Native home, Java harness, large-store community image |
| Keycloak | Native home, listener SPI dependencies, Docker archive version and SHA-256 |

The check scans train repos for stray image pins, formula selectors, server version assignments and
managed Maven overrides (add a rule + test whenever introducing a new selector). Intentional
image exceptions belong in `dockerImages.differences`, currently empty. Keep the Keycloak image
aligned with the native version. Test exceptions live in `testDifferences` (large-store
Mongo/Neo4j volumes and embedded test providers). To inspect resolved embedded server binaries when
bumping test wrappers:

- Flapdoodle Mongo mapping: `javap -c -p de.flapdoodle.embed.mongo.distribution.Version$Main`
- Embedded Redis binaries: `unzip -Z1 <embedded-redis-jar>`
- MariaDB4j DB artifacts carry the MariaDB version separately from the wrapper.

### Native Infrastructure Pinning (OpenSearch, MongoDB, MySQL, Redis)

Pin Homebrew infrastructure formulas (`mongodb-community@8.0` with data in
`/opt/homebrew/var/mongodb-8.0`, `mysql@8.4`, `cedar-redis`, `cedar-opensearch`) with `brew pin`, and
check `brew list --pinned` before running `brew upgrade`.

- **OpenSearch 2.19.9 on Apple Silicon (`ops/runtime/cedar-opensearch.rb`):** Uses the checksum-pinned
  minimal portable archive with the Mac's JDK 21 while keeping existing `etc/opensearch` and
  `var/lib/opensearch` under `$(brew --prefix)`. Fresh install from `cedar-development`:

```bash
tap="$(brew --repository)/Library/Taps/cedar-local/homebrew-locked/Formula"
mkdir -p "$tap"
cp ops/runtime/cedar-opensearch.rb "$tap/"
brew install cedar-local/locked/cedar-opensearch
brew pin cedar-opensearch
cedarcli check toolchain
```

  To upgrade from Homebrew core `opensearch`: stage with `--skip-link`, record cluster/index UUIDs
  and doc counts, stop the old service, back up config and data, run
  `brew unlink opensearch && brew link cedar-opensearch && brew services start cedar-opensearch`,
  verify UUIDs/counts/shards and `cedarcli test search --live --tier all` (never open upgraded data
  with an older engine).
- **Redis 7.2.17 (`ops/runtime/cedar-redis.rb`):** Homebrew core has no Redis 7.2 formula, so this one
  builds the checksum-pinned release from source. It keeps the existing `etc/redis.conf` and
  `var/db/redis` under `$(brew --prefix)`. `startredis.sh` and `stopredis.sh` use `cedar-redis` when it
  is installed and the core `redis` otherwise. Copy the formula into the tap as for OpenSearch. To move
  from the core formula, install beside it and stop the microservices. Stop the old service by name,
  because `stopredis.sh` now targets `cedar-redis`. Back up `dump.rdb` and `redis.conf`, then switch:

```bash
brew install --skip-link cedar-local/locked/cedar-redis
cedarcli native stop microservices
redis-cli save
brew services stop redis
brew unlink redis
brew link cedar-redis
brew pin cedar-redis
cedarcli native start infra
```

- **MongoDB patch upgrades:** `brew upgrade mongodb-community@8.0` also upgrades `mongosh`, Node and
  their libraries. Stop MongoDB, copy its data directory, then run
  `brew install --ignore-dependencies mongodb-community@8.0` to move the server alone.
- **Migrating an unversioned Homebrew `mysql` (9.x) workstation to `mysql@8.4`:** `startmysql.sh`
  refuses unversioned `mysql`, and 8.4 cannot open 9.x data directories:
  1. Stop Keycloak and microservices (`cedarcli native stop keycloak`,
     `cedarcli native stop microservices`).
  2. Dump `cedar_keycloak` and `cedar_messaging` (`mysqldump --single-transaction --routines
     --triggers --events --hex-blob --set-gtid-purged=OFF`) and `cedar_log` schema (`--no-data`),
     plus save the three `cedarMySQL*User` accounts (`SHOW CREATE USER` with
     `print_identified_with_as_hex` + `SHOW GRANTS`). If an older `mysql` 9.x fails to start after
     an abseil upgrade, invoke `mysqld` directly (not via `nohup`/`mysqld_safe`, which strip
     `DYLD_*`) with `DYLD_LIBRARY_PATH` pointing to the old abseil keg's `lib/`.
  3. Stop MySQL, move `$(brew --prefix)/var/mysql` aside, run `brew uninstall mysql`, then
     `brew install mysql@8.4 && brew link --force mysql@8.4 && brew pin mysql@8.4`.
  4. Start `brew services start mysql@8.4`, set `CEDAR_MYSQL_ROOT_PASSWORD`, reload accounts,
     databases and log schema, and compare table row counts before starting CEDAR.

### Keycloak 26.8.4 and Theme Deployment

Native development and the Docker build use Keycloak 26.8.4 (`keycloak-core`/SPIs 26.8.4,
`keycloak-admin-client` 26.0.13). Development, staging and production run it on Java 21. Check the
[native deployment baseline](PROD-DEPLOY-RUNBOOK.md#native-keycloak-baseline) before selecting
a database for backup or recovery. The two servers use separate upgraded schemas.

`KeycloakTokenVerifier` requires a subject and verifies tokens against the realm's public RSA
keys. It can cache known keys for a day. The signing-key health probe fetches the current JWKS
without replacing that cache. Follow the [rotation checks](PROD-DEPLOY-RUNBOOK.md#realm-key-rotation)
when changing providers. Pin `hostname=https://auth.${CEDAR_HOST}` and `proxy-headers=xforwarded`.
`cedarcli native status` probes master-realm discovery. Verify CEDAR discovery over HTTPS separately.

Keep the classic theme and the [existing client settings](PROD-DEPLOY-RUNBOOK.md#existing-realm-and-server-changes)
for nonce, session state and issuer response handling until the legacy Template Editor retires.

Verify the event listener's complete provided dependency graph against Keycloak 26.8.4 (also run
in CI):

```bash
python3 cedar-keycloak-event-listener/scripts/check_keycloak_platform.py   # from $CEDAR_HOME with profile loaded
```

**Deploying a `cedar-03` theme edit.** Use the complete tree under
`os-mirror/development-macos/CEDAR_HOME/keycloak/themes/cedar-03` on either native server.
The `virtualbox-ubuntu` mirror lacks `login/register.ftl` and has different login templates.
Check the whole theme, including classic registration field order, before copying it.
For a local deployment follow these steps.

1. Stop Keycloak: `cedarcli native stop keycloak`.
2. Copy the changed theme files into `$CEDAR_HOME/keycloak/themes/cedar-03/login`.
3. Remove only the cached compressed CSS files (restart alone retains them):
   `$CEDAR_HOME/keycloak/data/tmp/kc-gzip-cache/*/login/cedar-03/css/login.css.gz`.
4. Bump the stylesheet query revision in `theme.properties` whenever CSS changes so browser caches
   refresh.
5. Start Keycloak: `cedarcli native start keycloak`.
6. Verify served CSS hash, `${lang}`, axe, keyboard order, link/tutorial contrast
   (`metrics.tutorialContrast`), field purposes, paste and sign-in across 1440–320 px viewports in
   Chromium and WebKit. The check also opens the
   [recovery, registration and error pages](FRONTEND-RUNBOOK.md#sign-in-page-accessibility):

```bash
npm --prefix ops/e2e run smoke:signin-theme -- --output=/absolute/path/to/new/evidence
```

### Java Framework, Dependency Alignment and Runtime Rules

- **Baseline (Jakarta EE 10, Java 21):** Dropwizard 5.0.3, Jetty 12.1.16, Jersey 3.1.12, Hibernate
  6.6.59.Final, Servlet 6, Persistence 3.1, Jackson 2.23.1, Jedis 8.1, Apache HttpClient 5
  (OpenSearch REST client and Keycloak listener keep HttpClient 4 for API compatibility), SLF4J 2.0 /
  Logback 1.6, Swagger-Core v3 (OpenAPI 3), MySQL Connector/J 9.7, Log4j 2.26, Mockito 5.25.0 +
  paired `byte-buddy`/`byte-buddy-agent` 1.18.17. `dropwizard-sundial` is retired (worker uses
  plain `Managed` poll loops); no service accepts multipart uploads.
- **BOM & enforcer alignment:** `cedar-parent` imports `jetty-bom` + `jetty-ee10-bom`
  (`org.eclipse.jetty.version`), `jersey-bom` (`org.glassfish.jersey.version`) and `metrics-bom`
  (`dropwizard.metrics.version`), enforced by `enforce-jetty-alignment`, `enforce-jersey-alignment`
  and `enforce-metrics-alignment` (excluding Neo4j harness's unused `org.eclipse.jetty.ee8`/`.ee`
  modules; `jetty-setuid-jna` is outside the BOMs). Startup banners reflect `jetty-util` only — run
  full build + redeploy + smoke after Jetty changes.
- **RuntimeDelegate, Jandex & Keycloak provider isolation:** Every server carries Jersey (own
  routes) and RESTEasy (Keycloak admin client). `JaxRsRuntime.useJerseyRuntimeDelegate()` is called
  in static initializers of `CedarMicroserviceApplication` and `CedarAdmin` so classpath order never
  flips to RESTEasy. `cedar-parent`'s `cedar-application` profile excludes `org.jboss:jandex` from
  `resteasy-core` so applications ship only Hibernate's `io.smallrye:jandex` 3.2.0, while the
  `keycloak-provider` profile (activated by `META-INF/services/org.keycloak.events.EventListenerProviderFactory`)
  follows Keycloak's own versions (including `commons-collections4` 4.5.0 vs app 4.6.0). Admin tool
  and auth library exclude RESTEasy JAXB/multipart (`enforce-json-only-keycloak-client`).
- **POM dependency hygiene (`analyze-only` & classpath order):** Treat
  `maven-dependency-plugin:analyze-only` as candidates only (reflection, SPI, inlined constants and
  transitive API exports look unused; never narrow a runtime dep to `test` scope). Adding a direct
  dependency moves its classpath order; every new declaration must satisfy two invariants verified
  by `ops/checks/cedar_dependency_order_check.py`: (1) zero change to any resolved artifact,
  version or scope, and (2) zero reordering between jars sharing a class, active resource or
  first-wins `ServiceLoader` provider (such as Jersey vs RESTEasy `RuntimeDelegate`/`ClientBuilder`,
  or `commons-logging` vs `jcl-over-slf4j`/`spring-jcl`). Manage family-shared transitive versions
  in `cedar-parent`; leave owner-pinned transitive internals unmanaged.
- **JSON Schema validator (networknt 3.0.9 + `Jackson3Trees`):** Replaces legacy FGE while
  `FgeCompatFormats` preserves Draft-04 `uri`/`date-time` compatibility and `Jackson3Trees` copies
  Jackson 2 trees into Jackson 3 at the validator boundary (preserving numeric types, legacy
  non-string `required`, null `_content` subschemas and location-prefixed messages; pinned by
  `Jackson3TreesTest`).
- **Jetty 12 URI compliance & Hibernate 6.6 catalog rules:** Because encoded artifact IRIs contain
  `%2F` and `%25`, `CedarMicroserviceApplication` enables `AMBIGUOUS_PATH_SEPARATOR` and
  `AMBIGUOUS_PATH_ENCODING` while a servlet guard + request filter admits `%25` only in explicitly
  `@Encoded` REST path parameters (keeping static paths, admin connectors and decoded args strict).
  Messaging and log bundles set `hibernate.default_catalog` to prevent MariaDB cross-catalog
  metadata clashes; messaging quotes physical table `user` and uses atomic
  `INSERT ... ON DUPLICATE KEY UPDATE` + `LAST_INSERT_ID()` to avoid Hibernate 6 gap-lock deadlocks.

## Testing CEDAR

Use [TESTING-RUNBOOK.md](TESTING-RUNBOOK.md) for check selection, layer boundaries and evidence
interpretation. This section owns backend fixtures, integration setup, whole-stack smoke, reusable
value-constraint verification, coverage, mutation, load testing, the large store and the service
integration matrix.

<a id="backend-sequence-audit-reproducers"></a>

### Backend Sequence Audits and Regression Coverage

These deterministic regression suites run in `cedarcli build java` (except the OpenSearch suite,
which uses `-Popensearch-it` against OpenSearch 2.19.9):

| Suite | Sequence it protects |
| --- | --- |
| Artifact `ArtifactRecreationTest` | Delete/recreate same ID, reject old revision tokens; bulk-delete preserving indexes, then race recreations |
| Artifact `TemplateDeletionRaceTest` | Create after zero-ref count, delete/propagate inclusion after validation, mutate under live reservation |
| Resource `CrossStoreSequenceTest` | Delayed content reply arriving after newer graph save; removed copy destination mid-POST |
| Resource `Neo4jArtifactRestoreOutboxTest` | Preserve newer revision fence after job completion and outbox restart |
| Worker `CloneAcknowledgementTest` | False acks, exceptions around Redis removal, recovery of begun execution with duplicate delivery |
| Queue `QueueRecoveryMatrixTest`; Worker `CloneRecoveryOverlapTest` | Failed claim/recovery/dead-letter preserves messages; stale clone callbacks cannot mutate replacement claims; overlapping processors never double-clone; legacy execution fences remain active |
| Search `IndexRebuildConcurrencyTest` | Forced Redis command interleavings around rebuild replacement, write/delete tracking, snapshot reads, cap/expiry/outage (bundled Redis on private port; asserts callback ran) |
| Search `CloneInstancesExecutorServiceTest` | Conditionally discard worker clone never reaching destination graph (including mid-clone ownership transfer) |
| Workspace `InstanceCloneOwnershipTest` | Ownership transfer on instance/destination while background clone waits |
| Resource `InclusionTransitionTest` | Publish/edit inclusion target or create first instance after propagation preflight |
| Resource `DraftTransitionTest` | Concurrent drafts passing preflight + retried lost reply → exactly one successor and one clone job |
| Resource `RecursiveDeletionTransitionTest`, `RecursiveFolderDeletionTest` | Interrupted deletion, moved subtree, edits, outside refs, lost delete ack → requires fresh confirmation |
| Resource `IndexedSearchOpenSearchIT`, `OpenArtifactsResourceTest` | Subtree moved into/out of open ancestor; direct grant revoked with stale index write → live graph recheck immediately denies (including deep-search continuations, which may return empty pages while advancing the cursor) |
| User `ApiKeyInvalidationMatrixTest` | 32 DB-free cases crossing all 8 user mutation entry points with stale lookups and uncertain write completions: generation-checked cache insertion prevents repopulation after `finally` invalidation (other JVMs keep short TTL) |

### Default Test Environment

Every server's default JUnit 5 suite runs backend-free with no live infrastructure or external APIs:

- **Embedded fixtures & test baseline:** `cedar-microservice-libraries/cedar-test-support-library`
  supplies in-memory auth (`TestAuthUtil`/`InMemoryUserService`), embedded Neo4j (via
  `cedar-neo4j-harness-library`, which restores the Lucene 9.11 codec Neo4j 5.26 extends alongside
  OpenSearch's Lucene 9.12 — never declare `neo4j-harness` directly), Flapdoodle MongoDB 8.0 and
  MariaDB4j. Cross-library backend suites live in
  `cedar-microservice-libraries/cedar-library-integration-tests`. Terminology runs against
  `FakeBioPortal`; bridge runs against a DataCite fake. Booted applications use static
  `DropwizardTestSupport` in `@BeforeAll`/`@AfterAll` (never JUnit 5 `DropwizardAppExtension`,
  which is binary-incompatible with current JUnit). `CedarDataServices.initializeNeo4jServices`
  closes replaced Neo4j drivers cleanly across repeated boots.
- **Process-global isolation (`CedarTestBaseline`):** A JUnit launcher-session listener populates
  `CedarEnvironmentSource` solely from `CedarTestEnvironment` (ignoring shell `CEDAR_*` variables),
  sets every `CEDAR_*_HOST` to `127.0.0.1`, server ports to `0`, and every other dependency port to
  `1` (unreachable). An auto-detected JUnit extension restores the baseline after each class, and
  the session listener stops shared embedded MongoDB/MariaDB when the suite closes. Always bind
  test servers and stubs to `127.0.0.1:0` (never wildcard `0.0.0.0:0`, which can collide on macOS)
  and inject faults via `TcpFaultProxy`. Static policy guards (run in Release Tooling CI):

```bash
python3 -m unittest ops.tests.test_backend_test_port_policy
python3 -m unittest ops.tests.test_backend_test_environment_policy
```

- **Tags, timeouts, retries & HTTP/1 connection hygiene:** Every test starting Dropwizard, an
  embedded store, embedded Redis, OpenSearch or a socket server carries `@Tag("integration")`
  (`-Dgroups=integration` / `-DexcludedGroups=integration`; enforced by `cedarcli check test-tags`
  before `cedarcli build java`). Surefire sets `cedar.test.suppressAppLogQueue=true`, dead Redis
  port `1`, `jdk.httpclient.enableAllMethodRetry=false` (`TestHttpClient` never replays writes),
  and `cedar.test.dependencyTimeoutMillis=1000` (with 5 s floors for Neo4j initial Bolt handshake
  and Mongo socket read under parallel build load). All servers install `UnreadRequestBodyFilter`
  to emit `Connection: close` on HTTP/1 responses sent before reading the request body so pooled
  clients never hit silent connection closure after early auth/415 refusals.
- **OpenSearch integration (`-Popensearch-it`):** `cedar-microservice-libraries`
  (`ElasticsearchPermissionEnabledContentSearchingWorkerIT`) and `cedar-resource-server`
  (`IndexedSearchOpenSearchIT`) run against OpenSearch 2.19.9 (`CEDAR_OPENSEARCH_HOST` /
  `CEDAR_OPENSEARCH_REST_PORT`, defaulting to `127.0.0.1:9200`), each using and deleting its own
  UUID-named `cedar-search-it-*` index.

### Search Corpus Tests

The artifact search acceptance matrix (`ops/e2e/rest/search/`) is a required fourth tier of
`cedarcli test e2e` (55 core artifacts: 13 fields, 2 elements, 4 templates, 36 instances; plus 21
transition instances, 2 versioned templates, 2 categories, 29 folders, 1 group, and 20 browser
scenarios). Standalone commands:

```bash
cedarcli test search --plan       # offline: expanded cells, expectations and gaps
cedarcli test search --check      # offline harness tests (HTTP/TCP blocked)
cedarcli test search --validate   # validate all 55 fixtures against existing local artifact-server jar

cedarcli test search --live --tier rest
cedarcli test search --live --tier journey
cedarcli test search --live --tier all [--workers 1..4]
cedarcli test search --live --tier all --maintenance --workers 4             # native develop loopback only
cedarcli test search --live --tier all --isolated --maintenance --workers 4  # empty dedicated stack only
```

- **Accounts & locking:** Uses `test1`, `test2`, admin, anonymous, and a provisioned local observer
  (`$CEDAR_HOME/.cedar/test-identities/search-observer.json`, mode `0600`, created via Keycloak
  with `normal` role only; refuses remote targets). Shares the split-tier lock; reports land in
  `.cedar/reports/search/<uuid>.json` (override with `--report`).
- **Scoped vs isolated & maintenance:** On a shared stack, queries wrap in `RUN_TOKEN AND (...)`;
  `--isolated` drops the wrapper and verifies zero match-all hits before/after on an **empty
  dedicated** stack (never empty a shared stack). The [search
  rehearsal](TESTING-RUNBOOK.md#search-on-an-empty-stack) creates such a stack, runs `--isolated` and
  can be discarded afterwards. `--maintenance` adds 5 checks stopping/restarting
  native worker (`cedarcli native`), verifying queued recovery and running a real search rebuild.
  Ordinary runs pass as `IMPLEMENTED_CASES_PASS_WITH_DECLARED_GAPS`; combined `--isolated
  --maintenance` reports `PASS` with zero open gaps.
- **Search semantics pinned (`resolvedContracts`):** Field selectors match `schema:name` and
  `skos:prefLabel` (not JSON keys or `_ui.propertyLabels`); Boolean AND spans the document (not
  same-occurrence); full `http(s)` URLs target linked IDs; `shared-with-me` holds what the
  caller was given by name or through a group, also where Everyone may read it, and leaves out what
  reaches the caller only through Everyone and what the caller owns in a folder they can open (both
  index and graph listing); `category_id` with
  sharing views uses indexed search even when `q` is absent; continuation tokens bind query,
  caller, category and sharing filter while rechecking live permissions on every hit.

#### Read-Only Production Search Probes

Two GET-only diagnostic tools probe live deployments without writing credentials, continuation
tokens or artifact bodies (refusing redirects; exit 1 on findings):

```bash
# Bounded 68-GET probe (case, quotes, punctuation, escapes, spacing, syntax, pagination links)
python3 ops/artifacts/cedar_search_readonly_probe.py \
  --api-key-file "$HOME/.cedar-admin-key" \
  --out "$CEDAR_HOME/.cedar/reports/search/production-readonly.json"

# Deeper post-deployment matrix (filter/sort/paging/tie-breaker/possible-value checks; use a fresh --out)
python3 ops/artifacts/cedar_search_matrix_audit.py \
  --api-key-file "$HOME/.cedar-admin-key" \
  --out "$CEDAR_HOME/.cedar/reports/search/production-search-matrix.json"
```

Contracts verified: quoted punctuation/phrases preserved; escaped `\*` literal; `Field: Value`
spacing respected; syntax errors and incompatible `is_based_on` combinations (e.g. non-instance
`resource_types` or schema-only filters) return 400 while `q` + `is_based_on` composes; pagination links
URI-template-encode `%`/`{`/`}` and emit `https://` with empty last-page `offset=0`; equal sorts
tie-break on identifier; `id=` takes precedence over `q` and rejects garbage continuations; square
brackets are literal text. Admin probes do not establish ordinary-user isolation.

### Reproducing a Flake That Depends on Class Order

Because test classes share a JVM, isolate suspected static/property/executor leaks with explicit
class order and pinpoint the leaking method (not just the class):

```bash
./mvnw test -Dsurefire.runOrder=alphabetical -Dtest='Leaker#theMethodThatLeaks,Victim'
./mvnw test -Dsurefire.runOrder=reversealphabetical -Dtest='Leaker#theMethodThatLeaks,Victim'
```

Verify actual execution order in Maven output and test both orders after fixing. When reproducing a
booted suite manually outside `cedarcli`, source variables verbatim from `.github/workflows/ci.yml`
— note `CEDAR_TRUSTED_FOLDERS` embeds backslash-escaped quotes substituted into `cedar-main.yml`,
and losing escaping produces a misleading `Could not read the CEDAR configuration file cedar-main.yml`
error.

### End-to-End Smoke Test: `ops/e2e`

`cedarcli test e2e` is the authoritative four-tier whole-stack gate required by build trains and
releases. Before accepting latest development results, ensure backend jars and the complete
frontend component graph are built and deployed from current sources
([the reactor contract](FRONTEND-RUNBOOK.md#the-reactor)):

```bash
cedarcli build java                      # authoritative Java build + tests + coverage gates
cedarcli build frontends                 # build, verify, redeploy and smoke current frontend sources
cedarcli native restart all              # all managed applications (infra stays up)
cedarcli native health                   # exit 0 only if all healthy
cedarcli native status                   # confirm every BINARY entry reads current (never STALE)
cedarcli test e2e --rest-workers 4       # 4 workers on 16-core workstation (--rest-workers 1 for serial)
```

For a completed Docker train, pass `--train <TRAIN_ID> --train-state <build-trains checkout>` (the
gate verifies every running container matches the train's verified image digests; see
[BUILD-RUNBOOK.md](BUILD-RUNBOOK.md)).

**Gate preflight, concurrency and tamper checks.** `cedarcli test e2e` refuses to run while any
managed service is unhealthy, `STALE`, `MISSING`, container-served or behind its `develop` head;
while `.reactor/runtime.json`, installed `cedarBuildInfo` stamps, served CEE bundles, Designer
`app/components/manifest.json` or `/config/build-info.json` disagree with current `develop` heads;
while Keycloak's installed event-listener jar (installed via `cedarcli dev copy-keycloak-listener`
into `$CEDAR_KEYCLOAK_HOME/providers`) is stale or newer than Keycloak's start time; or when
invoked from an alternate CLI worktree. It clears OpenSearch's query cache (preventing wildcard
query-cache heap exhaustion), runs `smoke:rest` in the background beside sequential `smoke`,
`smoke:workspace:modern:full` and `smoke:search`, passes `CEDAR_EXPECT_CEE_VERSION` and
`CEDAR_BROWSER_SMOKE_REPORTS`, verifies committed inventories (`ops/e2e/browser-steps.json`,
`ops/e2e/journey-scenarios.json`, `ops/e2e/rest/expected-checks.json`,
`ops/e2e/rest/allowed-skips.json`, `ops/e2e/rest/retired-checks.json`) and rechecks every
head/tree/process at the end (`changedDuringRun` fails the record — never restart services
mid-gate). Gate evidence writes to `ops/e2e/reports/smoke-gate/<digest>.json` (and `latest.json`)
with per-attempt tier reports.

**Direct diagnostic commands** (from `ops/e2e` with native profile sourced; one-time setup:
`npm install && npx playwright install --with-deps chromium firefox webkit`):

```bash
npm run smoke                                    # legacy monolith browser smoke (~60 s)
npm run smoke:headed                             # watch in a real browser
CEDAR_EXPECT_CEE_VERSION=<ver> npm run smoke     # assert CEE version in Metadata Editor & OpenView
npm run smoke:inclusion:bubbling                 # Update Bubbling modal (published row locked, draft propagates)
npm run smoke:split                              # credential-free split Workspace/Designer + CORS preflight smoke
npm run smoke:split:keycloak                     # verify Keycloak silent-check-sso & exact Web Origins (no /*)
npm run smoke:workspace:modern:full              # split Workspace/Designer parallel lane tier
npm run smoke:frontend-cache                     # verify cache headers & build commits across all 7 origins
npm run smoke:frontend-app                       # Monitoring & Bridging render/console-error smoke
npm run smoke:rest -- --workers=4                # REST suites alone (or pass a single suite name)
npm run test:rest-harness                        # offline REST harness + OpenAPI schema tests
npm run test:journey-runner                      # offline split runner/lock/inventory unit tests
```

Remote preview and smoke environment overrides: `smoke:split` takes `CEDAR_WORKSPACE_PREVIEW`,
`CEDAR_DESIGNER_PREVIEW`, `CEDAR_AUTH_URL` and `CEDAR_RESOURCE_API`; `smoke:split:keycloak` takes
`CEDAR_SPLIT_KEYCLOAK_ORIGINS`; `smoke:workspace:modern:full` takes `CEDAR_BASE` and
`CEDAR_DESIGNER_BASE`; `smoke:frontend-cache` takes `CEDAR_ACCEPTED_COMMITS` and
`CEDAR_CACHE_SMOKE_PROFILE`; `smoke:frontend-app` reads the Monitor account from
`CEDAR_PERF_MONITOR_LOGIN` and `CEDAR_PERF_MONITOR_PASSWORD` (or
`$CEDAR_HOME/.cedar/secrets/frontend-perf-monitor.json`). For local route-only cutover rehearsal
without modifying production configs, run `./rehearse-routing-switch.sh` from
`$CEDAR_HOME/cedar-docker-deploy/cedar-frontend`.

#### What the Suites Actually Cover

- **Monolith browser smoke (`npm run smoke`):** Logs in via Keycloak, tests conditional folder/group/
  ACL/OpenView/move operations (asserting `If-Match` and `ETag`), two-editor 412 concurrency, two-user
  sharing/revocation, Designer authoring, CEE save/reopen, JSON/YAML reads, OpenView anonymous read
  and conditional deletion. Notes: match exact `link-disabled` CSS class (not Angular animation
  classes `link-disabled-remove*`); `deleteRow`/`confirmDelete` settles sweetalert before clicking
  and waits for the `DELETE` HTTP response (check Dropwizard `access.log` before blaming search lag
  if delete retries spike).
- **Split-frontend tier (`split-tier.mjs`):** Runs the dependent core chain (`modern-workspace-smoke.mjs
  --chain-only` in Chromium, plus Firefox and WebKit variants) and 14 cross-engine journeys
  (`journey-engines.mjs`, `@firefox` and `@webkit` variants) alongside all independent journeys in
  6 dynamic lanes (core + 5 general, `--lanes=N` 2–6, `--lanes=1` for legacy sequential). Each
  lane reuses a `focused-journey-smoke.mjs --worker` process with fresh browser contexts per journey
  and prefers the longest unit matching its open browser engine (`node split-tier.mjs --plan`).
  `journey-registry.mjs` declares `authentication` reasons enforced at runtime by
  `withBrowserAuthentication` over `$CEDAR_HOME/.cedar/locks/authentication.lock` (60 s wait, crash
  recovery); journeys mutating Workspace view preferences declare `shares: LISTING_PREFERENCES` and
  run inside `keepingListingPreferences`. Focused suites include `designer-editing-journey.mjs`
  (`designer-order`, `large-designer`, `designer-keyboard`, `designer-default`, `nested-designer`,
  `designer-navigation`) and `workspace-navigation-journey.mjs` (`workspace-keyboard-folders`,
  `workspace-keyboard-selection`, `workspace-type-filter`, `workspace-listing-preferences`,
  `workspace-pagination`, `workspace-search-return`, `workspace-renamed-breadcrumb`).
- **REST smoke (`npm run smoke:rest`):** Authenticates via password grant on `cedar-e2e` (renewing
  5-minute tokens; run `cedarcli dev keycloak-realm` on older realms) and reads artifact directly on
  `http://localhost:9001` (`CEDAR_ARTIFACT_BASE` for Docker). Suites: `addressing`, `administration`,
  `apidocs`, `artifacts`, `authentication` (forged-token rejection), `bodies`, `categories`,
  `contract`, `deletion`, `download`, `error-reports`, `errors` (401 on every protected route;
  empty `VALIDATES_FIRST`), `finding`, `folders`, `freeze`, `group-sharing`, `groups`, `inclusion`,
  `mcp` (runs built `cedar-artifact-rest-mcp` jar over stdio; fails if stale/missing; train/release
  gates require clean MCP commits), `messaging`, `negotiation`, `openness`, `pagination` (live ROR
  paging stays outside release smoke in `npm run smoke:rest:live-authorities`), `profiles`,
  `pull-versions`, `search`, `sharing`, `term-search` (validates answers against term picker's
  `response-validation.ts`), `validation` and `versioning`. `rest/response-contract.mjs` validates
  selected success responses and all `CedarError` responses against committed OpenAPI 3.0 schemas
  via Ajv. Fifteen audited suites overlap across `--workers=1..4` (9 state-sensitive suites run
  exclusively afterward). Update committed check inventory only from a full clean pass:

```bash
npm run smoke:rest -- --update-inventory   # fails on partial runs or unnamed removals (rest/retired-checks.json)
```

- **Known coverage boundaries & verification discipline:** Embedded suites use `RouteSurface` and
  `PermissionMatrix` (`cedar-test-support-library`) against in-process fakes (`FakeBioPortal`,
  DataCite fake, dead ports). Thin servers verify boot and 401. Publication requires verified
  pins or a confirmed unversioned source. An unavailable branch source must leave the draft unchanged.
  **Suites verify logic; redeploy + `cedarcli test e2e` verifies reality.** Always rebuild,
  redeploy, confirm `BINARY=current` and run `cedarcli test e2e` after changing inter-service HTTP,
  validation or startup wiring.

#### Journey Contracts, Diagnostics and Reliability

- **Scenario inventory & traces:** Every journey reports ordered scenario IDs verified against
  `ops/e2e/journey-scenarios.json` (missing, duplicate, unexpected or reordered IDs fail). Workers
  record Playwright traces for every context and retain traces, screenshots, accessible snapshots
  (including shadow roots), browser errors and failed requests under `reports/evidence-*` on
  failure (deleted on pass; keep local/out of Git; inspect with `npx playwright show-trace <zip>`).
  WebKit `goto`/`reload` waits for 500 ms fetch/XHR quiet (10 s cap) so cancelled cross-origin
  fetches do not raise Zone.js errors. `draft-recovery` verifies real Keycloak SSO expiry
  (`restore-template-expired-sso`, `restore-metadata-expired-sso`). Release smoke excludes live
  BioPortal catalogue/selection checks.
- **Focused diagnosis, shuffles, history & inventory updates:**

```bash
npm run smoke:journey -- account-switch@webkit                   # single browser variant
npm run smoke:journey -- scalar-roundtrip template-evolution     # specific journeys
npm run smoke:journey -- --all --seed=editing-order-1            # shuffled registry
npm run smoke:journey:verify -- --seed=editing-order-2 --independent scalar-roundtrip template-evolution
npm run report:journeys [-- --json] [-- --source=<commit-or-digest>]

# Deliberately update committed journey scenario inventory:
node focused-journey-smoke.mjs --record-inventory=reports/scenario-candidate <journey-keys>
node journey-inventory.mjs --report=<candidate-report>           # review diff
node journey-inventory.mjs --report=<candidate-report> --apply
npm run smoke:journey -- <journey-keys>                          # rerun with normal enforcement
```

  Completed runs append immutable records under `ops/e2e/reports/journey-history/` (pass
  `--retry-of=<run-id>` to link explicit retries; no automatic retries).
- **Deadlines, locks, signals & leftover cleanup:** Unit deadline is `clamp(60s, 3×last + 30s,
  timeoutCap)` (default cap 1,200 s; `--timeout-cap` / `cedarcli test e2e --split-timeout-cap`; REST
  per-request timeout `CEDAR_REST_REQUEST_TIMEOUT_MS=120000`, `--deadline=1200`, gate 1,800 s).
  Overruns kill the entire process group and sweep created fixtures plus account-restore entries
  (test API keys and `uiPreferences.workspace`) from the run's ledger. Only one split tier runs per
  machine via `$CEDAR_HOME/.cedar/locks/split-tier.lock` (exit 75 if held; auto-recovers dead PIDs).
  First `SIGINT`/`SIGTERM` drains and cleans up cleanly (exit 130, `INTERRUPTED`); second forces
  exit. To sweep leftovers from killed runs (covers both `test1`/`test2` homes, `Focused journey`
  roots, groups and the administrator-owned category tree; stamps are UTC; skips items `<15 min`
  unless `--min-age=0`):

```bash
node ops/e2e/cleanup-smoke-leftovers.mjs               # dry-run report
node ops/e2e/cleanup-smoke-leftovers.mjs --apply       # delete (requires CEDAR_ADMIN_USER_API_KEY)
```

### Reusable Value Constraints

Definition writes, binding writes and composition are enabled by default and exercised by the
standard REST, search and split-browser suites. Emergency switches
(`CEDAR_VALUE_CONSTRAINTS_DEFINITION_WRITES`, `CEDAR_VALUE_CONSTRAINTS_BINDING_WRITES`,
`CEDAR_VALUE_CONSTRAINTS_COMPOSITION`) return 403 (`definitionWritesDisabled`,
`bindingWritesDisabled`, `compositionDisabled`) when disabled and fail the standard gate. Existing
catalogs require the
[index and permission upgrade](PROD-DEPLOY-RUNBOOK.md#first-deployment-with-standalone-value-constraints)
and [reference backfill](PROD-DEPLOY-RUNBOOK.md#backfill-value-constraint-references) beforehand
(403 `permissionMissing` means pending profile upgrades — run
`cedarat userProfile-upgradeValueConstraintPermissions` to count pending accounts).

#### Retiring many value constraints

Delete referring fields first and process version chains newest first. Send each deletion through
the resource server with the current ETag and keep a journal of confirmed results. HTTP 202 means
the deletion was queued. Check the resource and the deletion outbox before recording completion or
retrying. A later request can still see the resource while the queued deletion is pending.

On one artifact server, concurrent deletions can share the full MongoDB reference scan. Each request
must first fence its own revision and check its own writer reservations. The guard groups up to 64
distinct targets for up to 25 ms, then closes the group before reading stored documents. References
between members still count. Each delete requires its own zero count, revision and fence token.
An unreadable document or a failed scan prevents every member from using the result. The next
group always reads the store again.

Keep concurrency within the resource server's batch connection limits and leave capacity for
other traffic. Measure scans with the change in MongoDB query counts for the referring collections
on an otherwise idle test installation. In a local check, 384 deletions in groups of eight needed
48 field collection scans, down from 384. Arrival times and routing across servers affect grouping.
The embedded MongoDB tests in `ValueConstraintReferenceGuardTest` check the query count and
the individual decisions, including concurrent writes.

#### Candidate checks

Run candidate checks separately from `cedar-development/ops/e2e` with the native `develop` profile
sourced, keeping `CEDAR_VALUE_CONSTRAINT_JOURNEY=1` scoped to each command:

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

- **REST & Search inventory contracts ([`value-constraint-checks.json`](e2e/rest/value-constraint-checks.json),
  [`search/value-constraints.mjs`](e2e/rest/search/value-constraints.mjs)):** All 70 checks are
  required in the standard REST and full search tiers (excluded in journey-only runs). Standalone
  validation must refuse definitions with unresolved references (matching create status).
  `?exact_version=` returns the exact published revision and `304` on matching `If-None-Match`
  (drafts, wrong versions, blank, malformed or repeated selectors each return `404`); binding a
  field to a draft or unpublished version is refused. `POST /command/create-draft-artifact` with
  caller `draftId` preserves that ID, lists the successor before its source in
  `GET /value-constraints/{id}/versions`, and repeats return `409 nodeAlreadyPresent` without
  writing. Anonymous expansion of a closed definition returns `401` on both resource `/open` (with
  `Cache-Control: no-store`) and OpenView. Standard artifact checks also require `304` on
  conditional reads for templates, elements, fields and instances.
- **Connected isolated test:** Run from `$CEDAR_HOME` (isolated services; no writes to shared
  stack; verifies refusal after revocation and bounded publication/binding/expansion/membership
  sequences; see [connected README](../../cedar-test-artifacts/contracts/value-constraints/coverage/connected/README.md)):

```bash
python3 cedar-test-artifacts/contracts/value-constraints/coverage/connected/check.py "$CEDAR_HOME" --seed 20261220
```

- **Registered & browser journeys ([`value-constraint-journey.mjs`](e2e/value-constraint-journey.mjs),
  [`value-constraint-smoke.mjs`](e2e/value-constraint-smoke.mjs)):** Runs by default in the split
  tier ([`journey-scenarios.json`](e2e/journey-scenarios.json)); `CEDAR_VALUE_CONSTRAINT_JOURNEY=1`
  adds the opt-in Duration and Boolean journeys ([`journey-scenarios-opt-in.json`](e2e/journey-scenarios-opt-in.json)).
  Covers Workspace/Designer/Metadata Editor/OpenView (Download both formats, full Download focus
  outline visible after Escape at 375 px and 1500 px), action-menu successor draft (`draftId`),
  unbound → bind → reload → switch successor → detach with effective rules and reverse uses, plus
  coded composition over the local terminology store's ISSVA release (base + exact-version ref +
  branch intersection + 2 exclusions; expansion, `validate-term`, bidirectional semantic diff,
  409 on deleting referenced base, private def referenced by shared/open def usable via shared def
  by `test2`/OpenView while direct read/expand/verify of private def is denied, Designer preview
  without console errors, reverse dependency cleanup; fails explicitly if local store lacks ISSVA).
  `value-constraint-smoke.mjs` refuses non-loopback targets and checks Workspace UI, second-user
  viewer grant transitions, JSON/YAML reads and in-use delete conflict.
- **Duration journey ([`duration-journey.mjs`](e2e/duration-journey.mjs)):** Verifies field unit
  settings are editable before binding and locked afterward; compound, repeated and signed JSON/YAML
  round trips; unrelated edits preserve answers unexpressible in permitted units. Set
  `CEDAR_UI_SCREENSHOTS` to a private directory to capture synthetic screenshots.
- **Boolean journey ([`boolean-journey.mjs`](e2e/boolean-journey.mjs), [`rest/boolean.mjs`](e2e/rest/boolean.mjs)):**
  Requires sibling `cedar-test-artifacts/contracts/boolean` and TS model checkout with installed
  `yaml`. Run offline contract tests first, then browsers sequentially (set per-engine
  `CEDAR_UI_SCREENSHOTS` if saving screenshots), and k6 separately on an idle stack:

```bash
# From ops/e2e:
node --test --test-concurrency=2 boolean-contract.test.mjs rest/boolean.test.mjs rest-perf/test/boolean-model.test.mjs
CEDAR_VALUE_CONSTRAINT_JOURNEY=1 npm run smoke:journey -- boolean boolean@firefox boolean@webkit
npm run perf:rest:boolean -- --duration=60s --vus=2
```

  Verifies Designer defaults, Workspace No/Yes/blank states against PUT/JSON/both YAML downloads,
  exact `/Frozen` search for Yes/No/unanswered/answered unaffected by text containing `false`, and
  (under k6) cyclic false/blank/true updates keeping exact No search returning 1 hit per cycle.
- **k6 value-constraint profiles ([`cedar-rest.k6.js`](e2e/rest-perf/cedar-rest.k6.js)):** Requires
  `k6` on `PATH`, local Keycloak admin settings and `CEDAR_PERF_USER_PASSWORD` (provisions 2
  identities by default; for a separate pool on a restored catalog pass e.g.
  `--domain=rehearsal.test --users-file=reports/rest-perf/rehearsal.json` consistently across runs,
  noting it resets perf users' passwords). Read profile times owner and unrelated reader reads of a
  published definition + bound field; contention profile sends concurrent single-revision PUTs per
  round (requiring 1 winner, stale precondition failures, winning readback and clean teardown).
- **Generated fuzz & concurrency:** Replay a generated failure seed from
  `cedar-model-typescript-library`:

```bash
CEDAR_VC_FUZZ_SEED=<seed> npx --no-install jest ValueConstraintGenerated.spec.ts --runInBand
```

  MongoDB `ValueConstraintConcurrencyTest` runs in `cedar-template-operations-library` for
  competing edits/deletions.
- **Targeted mutation classes:** TS library: `ValueConstraintResolver.ts`,
  `ValueConstraintReference.ts`. Artifact library: `StrictValueConstraintFreezer`,
  `MapValueConstraintResolver`, `ValueConstraintBindings`, `SourceExclusions`. Resource server
  application: `SchemaBindingWrite`, `ValueConstraintLifecycle`, `ValueConstraintCommandSource`,
  `ValueConstraintPublicationRecovery`. Record survivors and uncovered lines separately (see
  [Mutation Testing](#mutation-testing)).
- **Restore rehearsal:** Record archive preflight, restore and search-rebuild populations
  separately; verify the resource server handling reindex actually points at the restored stores
  (overriding DB ports on `cedarat` alone does not redirect running services); and wait for terminal job
  status (see [A Rebuild That Answers 409, and Taking the Index Back](#a-rebuild-that-answers-409-and-taking-the-index-back)).

### Code Coverage

`cedar-parent` attaches the JaCoCo agent to every Surefire and Failsafe JVM (`org.metadatacenter`
classes only; generated xjc classes excluded), writing per-module reports to
`target/site/jacoco/` and `target/site/jacoco-it/` (pass `-Djacoco.skip=true` to omit for one
local run). Any module customizing `<argLine>` must prefix it with `@{argLine}`.

- **Three metrics:** Because JaCoCo credits a module only with its own tests, `cedarcli build`
  merges execution data and reports (1) module own-test coverage, (2) repository-merged coverage,
  and (3) reactor any-test coverage (written to `$CEDAR_HOME/.cedar/coverage/<UTC>.json`; pruned by
  `cedarcli build diagnostics --days`; computed in `cedar-project` CI via
  `python -m org.metadatacenter.coverage`).
- **Two gates:**
  1. Per-module POM floors (`cedar.coverage.line.minimum`, `cedar.coverage.branch.minimum`, set 2
     points below measured clean own-test figures) enforced by JaCoCo `check` during `verify`.
  2. Full-build recorded gate (`cedarcli build java` / `all`) comparing repository and any-test
     figures against `cedar-cli/assets/coverage/recorded.json` (fails on >2-point drop, unmeasured
     module or merge error). Update recorded values with
     `cedarcli build record-coverage [--apply]` and commit alongside the change.

### Mutation Testing

Mutation testing is a deliberate investigation outside normal build/CI gates (see
[TESTING-RUNBOOK.md](TESTING-RUNBOOK.md#mutation-testing)). Use `cedarcli test mutate` for
diff-scoped or targeted PIT (Java) and Stryker (TypeScript) runs in a scratch copy without modifying
any checkout POM:

```bash
cedarcli test mutate <repo> --plan
cedarcli test mutate <repo> --since origin/develop
cedarcli test mutate <repo> --target org.metadatacenter.model.validation.*
```

A Java run leaves out the `*IT` classes, as the default build does. They need an OpenSearch of their own,
and on a workstation they would write to the one the running stack uses.

**Manual PIT scratch reference (when custom configuration is needed):** Export a commit via
`git archive HEAD | tar -x -C "$SCRATCH"`, add `org.pitest:pitest-maven:1.30.2` with
`org.pitest:pitest-junit5-plugin:1.2.3` to the scratch POM, and run
`./mvnw -B -Djacoco.skip=true test-compile org.pitest:pitest-maven:mutationCoverage > pit.log 2>&1`
(reports land in `target/pit-reports/{index.html,mutations.xml}`). For server/integration suites
running outside `cedarcli`, source the `develop` profile + JDK 21 and mirror `cedar-parent`'s
Surefire settings into PIT's `<configuration>` (including `keepAcrossSessions=true` so PIT's
per-unit JUnit sessions do not stop shared embedded stores after the first unit):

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

Because timed-out mutant JVMs can leave embedded `mongod` processes behind, run
`cedarcli test cleanup` after PIT runs (see [Troubleshooting](#troubleshooting)).

### REST Performance Testing

`ops/e2e/rest-perf` is the k6 load harness (`brew install k6` on macOS). Source the native `develop`
profile and set a local password (kept out of Git):

```bash
export CEDAR_HOME=$HOME/CEDAR
CEDAR_PROFILE=develop source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
export CEDAR_PERF_USER_PASSWORD='choose-a-local-password'
cd "$CEDAR_HOME/cedar-development/ops/e2e"
npm run perf:rest:provision -- --count=50   # optional preflight; load commands ensure the 50-user pool automatically
```

Each run ensures `restperf-001@test.com`–`restperf-050@test.com` (`reports/rest-perf/users.json`),
leaving `test1`/`test2` untouched. Remote hosts are refused unless `CEDAR_PERF_ALLOW_REMOTE=1` is
set explicitly (resilience is always local-only). Node harness self-test: `npm run test:rest-perf`.

| Command | Default shape | What it exercises |
|---|---|---|
| `npm run perf:rest:permissions` | 5 users, 3 rounds | Role/ownership/capability checks for fields, folders, categories; moves; OpenView |
| `npm run perf:rest:quick` | 10 users, 4.5 min ramp | Reads, listings, search, conditional updates/moves, OpenView toggles |
| `npm run perf:rest:contention` | 20 users, 3 rounds | 20-way CAS races across artifacts, graph, ACLs, groups, categories + sacrificial deletes |
| `npm run perf:rest:hotset` | 20 users/VUs, 10 min | Sustained GET/PUT races on 7 shared domains (requires 1%–95% conflict rate) |
| `npm run perf:rest:resilience` | 10 users/VUs, 90 s | Stops/restarts resource for 5 s via `--allow-service-restart=true`; requires outage + >20 recovered ops |
| `npm run perf:rest:churn` | 10 users, 2/s, 5 min | Constant-arrival POST → GET → PUT → DELETE → 404 across all 4 artifact kinds |
| `npm run perf:rest:burst` | 50 users, 5→40→5/s (30 s each) | Artifact read/PUT burst; recovery p95 must stay ≤ max(150% baseline, baseline + 100 ms) |
| `npm run perf:rest:soak` | 50 users/VUs, 30 min | Seeded 24-op mix across artifacts, folders, search, ACLs, groups, categories |
| `npm run perf:rest:formats` | 10 users/VUs, 3 min | Full/compact YAML, N-Quads, JSON-LD, downloads, YAML creates/PUTs/validation |
| `npm run perf:rest:finding` | 20 users/VUs, 3 min | Search (10/50/sorted/window/shared/by-template/deep), folder contents, details, report, OpenView |
| `npm run perf:rest:lifecycle` | 10 users, 1/s, 3 min | Template + 2 instances → publish → draft → edit → copy → recursive folder delete |
| `npm run perf:rest:authoring` | 10 users/VUs, 5 min | Regex, numeric bounds, single/multiple DOID terms (`authoring-model.js`), template edits with instances |
| `npm run perf:rest:terminology` | 16 users/VUs, 3 min | Local-store integrated search, `POST /search`, hierarchy, membership, class lookup/children |

- **Common overrides:** `--users=N`, `--vus=N` (`vus <= users`), `--pool-size=N`, `--duration=…`,
  `--rounds=N`, `--seed=NAME`, `--churn-rate=N` (max 20), `--lifecycle-rate=N` (max 10),
  `--baseline-rate=N`, `--burst-rate=N`, `--phase-duration=30s`, `--recovery-p95-percent=N`,
  `--fault-delay=N`, `--fault-downtime=N`, `--recovery-budget=N`, `--authoring-instances=N`,
  `--finding-artifacts=N`, `--sources=UO,EDAM,DOID,MONDO,NCIT,NCBITAXON`, `--terms-per-source=N`,
  `--slow-request-ms=500`, `--slow-request-log-limit=3`.
- **Qualification & operational caveats:**
  - Run `contention` → `churn` → `resilience` → `burst` → `soak` one at a time on an idle stack
    with named seeds (reserve 6–8 h soaks for leak or topology investigations). Route p95
    guardrails cap reads at 750 ms (2.5 s in contention) and mutations at 1.5–5 s depending on
    profile. Contention medians depend on race scheduling; judge contention on p95 and invariants.
  - **Local `app-log` queue:** Sustained 50-VU load enqueues far faster than MySQL drains. On the
    **local test stack only** (never production), periodically clear `redis-cli del CEDAR-QUEUE-app-log`
    — never delete `CEDAR-QUEUE-app-log-processing`, which breaks active worker acks and trips
    `queue-consumers`.
  - **No-BioPortal guard:** `terminology` and `authoring` inspect
    `$CEDAR_HOME/log/cedar-terminology-server.log` (`--terminology-log`) before and after k6 and
    fail if any BioPortal fallback occurred (class tree stays excluded while BioPortal-backed).
  - **macOS Spotlight & small-graph replanning:** Exclude `$CEDAR_HOME/log`, `$CEDAR_HOME/neo4j`,
    `$CEDAR_HOME/cedar-term`, `$CEDAR_HOME/cedar-development/ops/e2e/reports` and
    `/opt/homebrew/var` from Spotlight Search Privacy so indexing does not distort load timings.
    Frequent Neo4j `"Discarded stale query"` messages on the tiny native graph are expected
    statistics churn, not a defect.
  - **Warm services:** A restarted service answers more slowly until the JVM has compiled its busy
    code. On 25 December 2026 the `finding` profile had a 95th percentile of 60.9 ms right after a
    restart and 31.2 ms after 40 seconds of searches. Serving or releasing the large store restarts
    every service. Compare only runs that started in the same state.
  - **Teardown & janitor:** Wrappers clean up automatically (even on failure or first signal). For
    crashed runs, sweep leftover `CEDAR REST PERF User` roots (`--min-age-hours=0` for recent runs):

```bash
npm run perf:rest:cleanup [-- --apply] [-- --min-age-hours=0]
```

#### OpenSearch PIT Statistics

OpenSearch 2.19.1 logged `SearchPhaseName.CREATE_PIT` exceptions when
`search.request_stats_enabled=true` (fixed in OpenSearch 2.19.9 `SearchRequestStats`, which uses
`getSearchPhaseNameOptional`). To re-verify after an engine change: record server version, setting
and log offset; run five cycles of `POST /<index>/_search/point_in_time?keep_alive=1m`,
`POST /_search` (`size: 0`, `track_total_hits: true`, `pit.id`) and `DELETE /_search/point_in_time`;
confirm zero new `CREATE_PIT` exceptions, zero shard failures and clean PIT closure. See
[OpenSearch Request Statistics](PROD-DEPLOY-RUNBOOK.md#opensearch-request-statistics).

### The Large Store

To measure data-size scaling (label scans, large folders, 300k-document search and rebuilds)
without touching native data, `ops/e2e/rest-perf/large-store/large_store.py` loads a private
production snapshot into dedicated Docker volumes (`cedar_large_store_mongo`,
`cedar_large_store_neo4j`, `cedar_large_store_opensearch` — aligned with the native Mongo 8.0.40,
Neo4j 5.26.35 + matching APOC and OpenSearch 2.19.9 engines; never built
in CI or shared hosts):

```bash
python3 ops/e2e/rest-perf/large-store/large_store.py build     # snapshot -> admin-tool import tree
python3 ops/e2e/rest-perf/large-store/large_store.py load      # import tree -> side-port containers (27018/7475/7688/9201)
python3 ops/e2e/rest-perf/large-store/large_store.py serve     # switch native microservices onto large store
python3 ops/e2e/rest-perf/large-store/large_store.py release   # restore native stores (preserves large-store volumes)
python3 ops/e2e/rest-perf/large-store/large_store.py status
python3 ops/e2e/rest-perf/large-store/large_store.py discard   # remove containers & volumes after release (keeps import tree)
```

`build` rewrites production IRIs onto the local base, deterministically assigns each version series
and template cohort to the 50 perf users (`Large store` folders, suffixing `[2]` on case-colliding
template names), and logs any skipped malformed bodies in `excluded.json`. `load` runs
`impex-importAll`, then provisions `artifactServer-initDB` (unique `@id` indexes) and
`graphDb-createGlobalObjects` (root category). First `serve` triggers a search rebuild; state lives
under `$CEDAR_HOME/.cedar/large-store/state.json`. Containers have no restart policy — restart via
`docker compose up -d` from the large-store directory after a Docker Desktop restart. Run profiles
explicitly with `--store=large` (default `--store=native` refuses when large store is served).

`release` starts the native stores as child processes. Under a `launchd` job, macOS stops them when the
job ends, and every service then reports itself unhealthy because Neo4j is down. Run `release` from a
shell instead. To run the load profiles on the large store:

```bash
cd ops/e2e && npm run perf:rest:finding -- --store=large
```

Scale invariants already established on the ~305k-resource large store: single-query batched search
and folder/breadcrumb authorization; cursor-based `FileSystemResource(_id)` rebuild enumeration and
batched permission/category/parent queries; non-indexed `summaryText` (leaving `summaryText.raw`
searchable while shrinking the index from ~4 GB to ~405 MB and full rebuilds to ~2.25 min); and a
200-context cap on active deep-search OpenSearch PIT walks (LRU eviction below OpenSearch's 300
limit).

### Integration Coverage Matrix

Every microservice must meet the baseline: boot real Dropwizard wiring via `DropwizardTestSupport`
with in-process `cedar-test-support-library` backends on port `0` (and port `1` for dead peers),
and pin both a success path and a meaningful failure path over HTTP without external services. All
eleven microservices meet this baseline; add a row whenever adding a service.

#### The Matrix

| Service | Failure path pinned by | Mechanism | Backend |
|---|---|---|---|
| artifact | `ArtifactRoutesAuthenticationTest`, CRUD suites | Runtime-derived route inventory; 4-way service-key & user 401 probes; graphless Mongo count test | Embedded Mongo |
| bridge | `BridgeRoutesRespondTest` | `RouteSurface` 401 | None |
| group | `GroupsAuthorizationMatrixTest`, `GroupMembershipAuthorizationMatrixTest` | `PermissionMatrix` | Embedded Neo4j |
| messaging | `MessagingRoutesRespondTest` | `RouteSurface` 401 | Embedded MariaDB |
| monitor | `MonitorRoutesAndPermissionsTest` | `RouteSurface` 401 + 403, count-hop outage 503, no artifact Mongo probe | None |
| openview | `OpenViewProxyTest`, `OpenViewResourceOutageTest`, `OpenViewFolderProxyTest` | Anonymous JSON/status parity, credential stripping, no fallback | Resource stub + embedded Neo4j |
| repo | `RepoRoutesRespondTest` | `RouteSurface` 401 | None |
| resource | `FoldersAuthorizationMatrixTest` and four peers | `PermissionMatrix` | Embedded Neo4j |
| terminology | `TerminologyServerApplicationSmokeTest`, `AnonymousBioPortalRoutesTest`, `AnonymousRouteSetTest` | Runtime-derived `RouteSurface` 401 + public-route `@AnonymousAccess` set | BioPortal stub + SQLite fixtures |
| user | `UsersResourceTest`, `UsersResourceNeo4jTest` | Runtime-derived route inventory 401 + profile/API-key suites | In-memory / embedded Neo4j |
| worker | `WorkerRoutesRespondTest`, `AdminCommandAuthorizationMatrixTest` | `RouteSurface` 401 + `PermissionMatrix` | Embedded Neo4j, MariaDB |

#### Reading the Mechanism Column

`RouteSurface` reflects JAX-RS classes and requires every endpoint to answer an expected status
(failing on an empty surface). `PermissionMatrix` asserts a full actor × operation × role grid.
Artifact and user verify completeness before probing via `ResourceRegistration.assertComplete`,
scanning compiled `@Path` classes in their business packages against Jersey registrations so an
unwired resource fails automatically. Artifact sends four probes per route (missing/invalid service
key with valid user; missing/invalid user with valid service key) bypassing the fixture's default
client header filter.

#### Anonymous Service Contracts

- **`openview`** accepts anonymous requests, strips caller credentials, and proxies resource's
  `/open/*` endpoints (`OpenViewProxyTest`, `OpenViewResourceOutageTest`,
  `OpenViewFolderProxyTest`).
- **`terminology`** exposes fifteen `@AnonymousAccess` routes for unauthenticated embedded
  components (CEE, CED, term picker): `GET /`, BioPortal icon, `GET /bioportal/search`, class
  descendants, integrated search/retrieve, versioned `POST /search`, `GET /search/hierarchy`, the
  five `/properties` routes, `POST /bioportal/validate-term` and `POST /resources/description`.
  Five of those can reach BioPortal on the deployment key and rely on edge rate limiting.
  `AnonymousRouteSetTest` fails if the anonymous route set drifts or lacks `@AnonymousAccess`.

#### Known Gaps

This matrix is maintained manually; check the service inventory whenever adding a microservice.

#### Regenerating This

```bash
cd "$CEDAR_HOME" && for d in cedar-*-server; do
  T=$(find "$d" -path "*/src/test/java/*" -name "*.java" | grep -v /target/)
  echo "$d: $(echo "$T" | xargs grep -l "RouteSurface\|PermissionMatrix" 2>/dev/null | sed 's|.*/||')"
done
```

## Auditing Production Artifacts Through REST

`ops/artifacts/cedar_artifact_rest_audit.py` is the GET-only REST counterpart to the Mongo/tree
patch tool. By default it enumerates templates and elements via `/search-deep` (following
continuations for single-snapshot enumeration, falling back to offsets on older servers), fetches
each full document via typed GETs, and checks hardened minting and compatibility rules. Pass
`--types all` for all five kinds (`template,element,field,value-constraint,instance`), or
`--types value-constraint` for standalone definitions alone (`valueConstraintBindingsByType` counts
bindings without extra GETs). It never writes, never follows redirects, and never accepts a literal
`--api-key` CLI argument:

```bash
export CEDAR_API_KEY=…    # or --api-key-file, or interactive hidden prompt
python3 ops/artifacts/cedar_artifact_rest_audit.py \
  --server https://resource.metadatacenter.org \
  --out production-schema-findings.jsonl [--resume]
```

Options: `--ca-file`, `--allow-http` (loopback only), `--progress-every` (default 300), `--limit`,
`--fail-on-findings` (exit 1 on findings; exit 2 if incomplete). Owner-only output files refuse
symlinks (`*-summary.json` checkpoints atomically; `*-refs.jsonl` tracks completion for `--resume`
validated against server, types, limit, ruleset and script SHA-256).

Finding risk categories: `repair-on-save` (missing property IRIs, mintable occurrence IDs,
`@context.required`, blank draft attribute rows, repo-minted orphans), `instance-save-rejected`
(object-shaped checkbox/attribute-value/multi-list fields), `save-rejected` (unusable root/child
IDs, missing `$schema`, bad `pav:derivedFrom`, reserved/duplicate attributes, bad `isBasedOn`),
`reader-blocking` (empty/malformed link or term IRIs), `manual-review` (prefix contradictions,
relative link/term IRIs), and `audit-incomplete` (unresolved template). **`COMPLETE_FOR_KEY`**
means complete for what the supplied API key can see; store-wide parity still requires a privileged
key or the Mongo patch tool.

## Keeping a Snapshot of Production

`ops/artifacts/cedar_snapshot.py` captures one offline, verbatim production copy (every body byte-for-byte
as served, preserving duplicate keys and numeric spellings) in a zstd-compressed tar archive
(level 19, 128 MiB window — opens with plain `zstd -d` on the dated archive, not the symlink) under
`$CEDAR_HOME/.cedar/snapshots/production/` (owner-only, `latest.tar.zst` / `latest.json` symlinks):

```bash
python3 ops/artifacts/cedar_snapshot.py download [--resume <staging-dir>]
python3 ops/artifacts/cedar_snapshot.py list
python3 ops/artifacts/cedar_snapshot.py verify
```

`download` uses `CEDAR_API_KEY`, `--api-key-file` or `~/.cedar-admin-key`, enumerates all five
artifact types (including `value-constraint`; older 4-type archives still stream with
`valueConstraintsEnumerated: false`, and `--resume` adds the fifth), retries transient read
failures up to two extra passes, records 404s without bodies, orders instances by template for
compression, and verifies the archive against `manifest.json` and `index.jsonl`. Stream offline
without extracting:

```python
from cedar_snapshot import Snapshot
for entry, body in Snapshot.latest("production").artifacts(types={"instance"}):
    ...
```

### Reading Every Artifact with Both Libraries

`ops/artifacts/cedar_snapshot_read_audit.py` reads every artifact in a snapshot through four Java
(`cedar_snapshot_read_bridge.java`) and four Node (`cedar_snapshot_read_bridge.cjs`) worker bridges,
validates every artifact against `cedar-model-validation-library` and TypeScript's
`SchemaArtifactValidator`/`InstanceValidator`, renders JSON + full/compact YAML in both libraries,
and cross-reads each library's YAML with the other library's reader (`yamlParity`,
`validationParity`, `schemaValidationParity`; `--fail-on-disagreement` fails on any mismatch):

```bash
python3 ops/artifacts/cedar_snapshot_read_audit.py \
  --java-classpath <cedar-artifact-library>/target/cedar-artifact-library-<version>-jar-with-dependencies.jar \
  --ts-library <cedar-model-typescript-library>/dist/index.js \
  --java-identity <commit-or-tree> --ts-identity <commit-or-tree> \
  --out "$CEDAR_HOME/.cedar/audits/<date>-snapshot-read" [--fail-on-disagreement]
```

Always rebuild both inputs immediately before auditing (`cedarcli build java` and `npm run build`
in `cedar-model-typescript-library`; the frontend reactor does not refresh root `dist/index.js`). A
refusal of a validator-valid artifact is a reader defect; a refusal of a validator-invalid artifact
is a data defect. Both readers and validators currently achieve zero disagreements over the full
production snapshot (strict TS issues warnings rather than refusals on legacy open-context or
missing-child-required templates).

**Instance validator & serialization parity contracts:**

- `InstanceValidator.validate` / `validateReport` accept the stored template JSON as an optional
  third argument so TypeScript checks container `required`, `additionalProperties`, field required
  keys, `@context` schemas, `@type` and `_annotations` identically to Java. Pass `asWritten` for
  CEE's `InstanceInflater` save output, or `{ verbatim: true }` to judge a stored document exactly
  as stored (checking root/occurrence IDs, provenance via `TimestampPolicy`, and absolute IRIs via
  `IdentifierPolicy`).
- Both libraries preserve instance and element-occurrence `@type` in JSON and serialize it in YAML
  (full and compact) under `instanceType` (reserved among instance YAML keys).
- For structurally rebuilt templates whose instances no simple key rename can migrate,
  `apply-reviewed-instance-mapping` accepts a reviewed `--instance-mapping-plan` (requires
  `--allow-value-deletion` + `--only-ids`) mapping every entered value once (`moves`/`drop`) and
  carrying element occurrence IDs (`elements`):

```json
{"<instance IRI>": {"template": "<template IRI>",
  "moves": [{"from": "/Data/0/Derivation", "to": "/Dataset/Status"},
            {"from": "/Data/0/Size", "to": "/Dataset/Subject/Count", "write": {"@value": "12", "@type": "xsd:int"}}],
  "drop": ["/Person/Name"],
  "elements": [{"from": "/Data/0", "to": "/Dataset"}]}}
```

## Validating Every Stored Artifact with the Library

`ops/artifacts/cedar_artifact_validation_audit.py` runs one persistent Java 21 JVM
(`ops/artifacts/bridges/cedar_validation_bridge.java`, classpath via `cedar_validate.sh`) over a
GET-only walk to report `cedar-model-validation-library` verdicts (instances against their
`schema:isBasedOn` templates), `cedar-artifact-library` readability, and legacy-shape counts split
by verdict:

```bash
export CEDAR_API_KEY=…
python3 ops/artifacts/cedar_artifact_validation_audit.py \
  --server https://resource.metadatacenter.org \
  --out production-validation.jsonl [--types template,element] [--resume]

# Re-validate only artifacts written by one or more repair runs:
python3 ops/artifacts/cedar_artifact_validation_audit.py \
  --server https://resource.metadatacenter.org \
  --recheck cedar-artifact-repair.jsonl --recheck mint-chain.jsonl \
  --recheck-outcome repaired --out repair-verify.jsonl

# Re-validate a repaired template and all its previously recorded instances:
python3 ops/artifacts/cedar_artifact_validation_audit.py \
  --server https://resource.metadatacenter.org \
  --template <template-id> --from-records production-validation.jsonl --out recheck.jsonl
```

Options: `--fetch-workers` (default 4), `--bridge-max-restarts`, `--limit`, `--fail-on-invalid`
(exit 1 on invalid, exit 2 if incomplete). Outputs beside `--out`: `.jsonl` (verdicts, errors,
JSON Pointers — never full bodies), `-summary.json`, `-refs.jsonl`, `-java.log`. Note: verbatim
repairs require `artifactPrivilegedAdministrator` (run
`cedarat userProfile-updateAll-updatePermissions` after a release that adds a role).

**Legacy-shape rules counted (alongside the REST audit rules):**

| Rule | What it counts |
| --- | --- |
| `inherently-multiple-child-object` | Checkbox, attribute-value or multi-choice list deployed as object instead of array |
| `title-not-canonical`, `*-nested` | `title` != `"<schema:name> <kind> schema"` |
| `max-items-zero`, `num-terms-zero`, `stray-cardinality-keys` | `maxItems: 0` on arrays, `numTerms: 0`, or `minItems`/`maxItems` on objects |
| `annotation-id-null`, `*-with-payload` | Annotation entry with `@id: null` |
| `ui-order-missing-child`, `*-orphan-entry`, `*-duplicate-entry`, `*-absent`, `ui-order-on-field` | `_ui.order` mismatches or forbidden `_ui.order` on a field |
| `schema-version-absent`, `*-stale`, `*-unparsable`, `*-nested` | `schema:schemaVersion` drift |
| `static-field-required` | Static field listed in `required`, `@context.required` or `@context.properties` |
| `standalone-field-requirement` | Standalone field with `requiredValue: true` or `recommendedValue: true` |
| `source-system-absent`, `constraint-source-uri-legacy`, `constraint-iri-absent`, `constraint-acronym-underivable` | Legacy value-constraint source metadata |
| `temporal-type-absent`, `temporal-type-unsettled` | Temporal field missing `temporalType` (split by whether `temporalGranularity` settles it) |

Instances whose template cannot be read are `skipped` as `template-unresolved`.

## Comparing Both Schema Libraries over the Full Stored Corpus

`ops/artifacts/cedar_schema_matrix_audit.py` caches key-visible templates, elements and fields into
a local `corpus.sqlite` (keep out of Git) and checks stored JSON → Java/TS YAML → Java/TS JSON
across all four pairings (`--classpath` takes a classpath **file**):

```bash
for stage in enumerate fetch convert; do
  python3 cedar-development/ops/artifacts/cedar_schema_matrix_audit.py \
    --directory .cedar/audits/schema-matrix-full \
    --classpath /path/to/classpath.txt \
    --ts-library cedar-model-typescript-library/dist/index.js \
    --key-file ~/.cedar-admin-key --stage "$stage" --workers 4 || break
done
```

After changing either library, rerun `--stage convert --reset-results` against the cached SQLite
without re-fetching. Passing concordance requires all four valid outputs, equal JSON content,
identical generated key and array order (including `required`), and byte-identical YAML (exact
source equality and reader diagnostics are tracked separately).

### Stored JSON Instance Matrix Smoke

`ops/artifacts/cedar_instance_matrix_smoke.py` runs a bounded GET-only sample (default `--limit 100`,
optional `--random-seed`, or `--sources <prev-dir>` for offline replay) through both YAML writers
and all four JSON reader pairings, plus in-memory Java `InstanceInflater` completion and validation
(pass `--directory`, `--classpath`, `--library`, `--java`).

Both YAML writers follow the shared conservative mapping-key quoting policy (`yaml-key-quoting.json`):
a key stays plain only if it starts with an ASCII letter or `_`, continues with ASCII letters,
digits, `_`, `-` or space, does not end with a space, and is not a case-insensitive YAML 1.1 boolean/
null keyword (`y`, `yes`, `n`, `no`, `true`, `false`, `on`, `off`, `null`); all other keys are
double-quoted.

### Full Production Instance Matrix

`ops/artifacts/cedar_instance_matrix_full.py` runs the four-lane GET-only matrix across every
key-visible production instance with 8 concurrent reads, end-of-run retries, and `--resume`
(pass `--directory`, `--classpath`, `--library`, `--java`; stops rather than claiming full coverage
if search totals shift). Outputs: `REPORT.md`, `issue-categories.json`, `findings.json`,
`unread.json` and `records.jsonl` (reconcile by latest record per ID). Keep JSON content, key order,
YAML bytes, source validity and completed-write validity separate. For routine offline regression,
prefer the [snapshot read audit](#reading-every-artifact-with-both-libraries).

## Round-Tripping Every Instance Through YAML

`ops/artifacts/cedar_instance_roundtrip_audit.py` (using persistent JVM
`ops/artifacts/bridges/cedar_instance_roundtrip_bridge.java`) tests three GET-only questions per
instance: (1) whether the library reproduces the deployment's served YAML, (2) whether JSON → YAML
→ JSON loses any non-benign content (setting aside omitted JSON-LD context and empty fields/elements),
and (3) whether a YAML write of the instance would actually be stored:

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 21)
python3 ops/artifacts/cedar_instance_roundtrip_audit.py \
  --classpath "$CEDAR_HOME/cedar-artifact-library/target/classes:$(cat classpath.txt)" \
  --records instance-roundtrip.jsonl [--resume] [--limit N] [--page-size N] [--fetch-workers N] [--timeout S]
```

### Would a YAML Write Be Stored?

This simulates the exact resource-server sequence: render YAML → read back → complete against the
fetched template via `InstanceInflater` → mint element-instance IDs via `LinkedDataUtil` → validate
with `cedar-model-validation-library` (`--no-write-path` skips this and template reads). Stored
document validity is checked first so valid refusals of already-invalid instances are tallied
separately from real write-path defects.

### A Failed Read Is Not a Finding

The audit re-reads every failed instance serially at the end (`--no-verify` disables). Transient
transport errors are reported as `unserved-transient`; persistent failures land in
`-persistent.json`. Never classify a first-pass read failure as a stored-artifact defect without
re-verification, and always distinguish transport errors (no HTTP status) from HTTP errors.

### Diagnosing Intermittent Resource Reads

For transport-failure investigations, compare fresh vs keep-alive HTTPS reads over a fixed
readable sample at a matched rate cap, recording UTC, connection reuse, addresses, status and
DNS/TCP/TLS/header/body timings (never retrying away failures), and correlate with active nginx and
resource logs (using UTC + connection tuples for pre-HTTP TCP/TLS stalls). Our 2026-09-21 packet
capture localized intermittent production TLS timeouts to dropped/retransmitted initial TLS
segments across an intervening TCP proxy/normalizer ahead of nginx — not Dropwizard or nginx pools
— while keep-alive reuse reduced reconnect exposure; keep bounded retries, preserve transient-error
metrics, and verify network paths before tuning server pools.

### An Artifact Identifier Is Opaque

Production instances span both `repo.metadatacenter.org` and legacy `repo.metadatacenter.net`.
Always pass the exact `@id` returned by `/search-deep` verbatim — never reconstruct an IRI from a
UUID against a single assumed host.

## Comparing Titanium and CEE RDF Export

Java (`RdfConverter` in `cedar-model-validation-library`, Titanium JSON-LD 2.0.1,
used by `?format=rdf-nquad`, plus `RdfArtifactRenderer.renderNQuads`/`renderTurtle` in
`cedar-artifact-library`) and CEE (`rdf-export.ts`, jsonld 9.0.0 / N3 2.13.12) prepare documents
independently, refuse remote contexts, omit empty fields/attribute-name lists, alias IRI-like field
names, reject multi-datatype/mixed/malformed/@index/@direction shapes, support named graphs in
N-Quads (refusing them for Turtle), and preserve exact RFC 3987 Unicode IRIs and string-valued
`xsd:double` lexical spellings via token substitution.

Titanium 2.0.1 writes only the integer part of a Java `Double`, wraps an integer longer than 64 bits
and lowercases language tags. `RdfConverter` therefore passes each number as text with its datatype,
and replaces each language tag before the conversion and restores it afterwards.

For an instance use `toNQuads` or `toTurtle`, passing the template when available. When supplying
a different JSON-LD processor, prepare the instance first with Java `RdfConverter.prepare` or CEE
`toRdfReady`. A term containing a slash or colon can be read as an IRI even if its context assigns
it a different predicate. The preparation step aliases that term only in the export document.
To export annotations from a schema, pass `schemaAnnotationGraph(schema)` to the converter. It
collects statements on each annotated subject, including repeated definitions, without treating
JSON Schema declarations as data. Each subject needs its own `_annotations` mapping to `@nest`.

A passing validation audit measures storage eligibility. Check export separately. A nonempty
label next to a null literal, an unmapped populated field or a malformed IRI can prevent a
lossless conversion. Inspect the source with its template before planning a repair. Adding
`@nest` alone cannot supply a missing field mapping or establish what a label identifies.

The RDF gate covers 102 synthetic cases, 57 stored CEE instances, 55 instances rendered by CEE
and one instance authored from a Designer template. It compares complete graphs under RDFC-1.0
canonicalization and checks which inputs both converters must refuse. The numeric cases cover
small powers of ten, the magnitude boundary at 10²¹, decimal rounding and the distinction between
numbers and typed strings. A populated literal with a null language tag must fail in both engines. Titanium 1.7.0 also agreed with CEE on 100 sampled production instances.
On 2026-12-24 Titanium 2.0.1 exported 149,906 production instances byte for byte as 1.7.0 did, and
both refused the same 693.

### Running the RDF Comparison

The [RDF comparison job](../.github/workflows/rdf-comparison.yml) runs in the ordinary Java
validation library, CEE and Designer workflows. It tests the calling commit, including the
proposed merge on a pull request, with the other repositories at `develop`. It also runs on
changes to the harness in cedar-development. Java snapshot publication and the CEE development
package depend on this job. The job uses the checked-out Java classes ahead of the Maven
dependencies and bundles CEE's actual export source. No deployment, inventory or API key is used.

From the workspace root in a development checkout with Java 21, Node 26.15.1 and Python 3.12
or later, install the locked dependencies and run the same offline check.

```bash
(cd cedar-embeddable-editor && npm ci && npm --prefix harness ci)
(cd cedar-embeddable-designer && npm ci)
python3 -m unittest discover -s cedar-development/ops/rdf-comparison -v
python3 cedar-development/ops/rdf-comparison/compare.py --gate --out .cedar/audits/rdf-gate
```

The gate checks both committed copies of the authored corpus and requires the stored and
editor-rendered case inventories. CEE cannot render cases 004 and 086, whose templates it
refuses. Their stored instances still run. Case 030 stores an empty repeated element and must
export the empty graph. Four stored documents have invalid contexts and must be refused.
The Designer test also supplies a fresh all-field template and populated instance. Their minted
identifiers vary, so both engines receive the same documents and must agree on all 120 statements.
Inspect `summary.json` and the matching case in `results.jsonl` on failure. `revisions.json` and
`runtime.json` identify the source revisions and compiled inputs.

For the deployed test, run `npm run smoke:rest -- validation` in `ops/e2e` with the local
development profile and the harness dependencies installed. The standard `cedarcli test e2e`
REST tier includes the same checks. The journey creates a template and an instance in the
run's folder. It checks the complete N-Quads dataset returned by conversion, negotiated
read and download, including repeated elements, an attribute assigned on save, typed values
radio and list answers and both forms of annotation. It checks that missing mappings fail.
Creating or updating an instance with a label on an unanswered literal must return HTTP 400
and identify the field. A rejected write and an export must both leave the stored document and
revision unchanged. The runner owns cleanup.

For a separate optional audit after `cedarcli build java` (native profile + Java 21):

```bash
# 1. Build Java comparison classpath
mvn -B -f "$CEDAR_HOME/cedar-development/ops/rdf-comparison/pom.xml" \
  compile dependency:build-classpath -Dmdep.outputFile=target/classpath.txt

# 2. From cedar-embeddable-editor, export editor-rendered fixtures:
mkdir -p "$CEDAR_HOME/.cedar/audits/rdf-check"
CEDAR_RDF_CORPUS_OUTPUT="$CEDAR_HOME/.cedar/audits/rdf-check/cee-rendered.json" \
  npm --prefix harness run test -- harness/test/rdf-export.spec.ts

# 3. From $CEDAR_HOME, run comparison (omit sample/inventory/key flags for local-only; add --replay to reuse sample):
python3 cedar-development/ops/rdf-comparison/compare.py \
  --out .cedar/audits/rdf-check \
  --cee-rendered .cedar/audits/rdf-check/cee-rendered.json \
  --inventory .cedar/audits/2026-09-25-instance-full-matrix-current/inventory.json \
  --sample 100 --seed 9262026 --api-key-file "$HOME/.cedar-admin-key"
```

Exit 1 indicates a disagreement, contract failure, input mutation, canonicalization bound failure
or unexpected Turtle refusal. Keep authored cases in `fixtures.py` synchronized with both
libraries' checked-in test copies.

## Ordinary Write Normalization and Template Impact

Ordinary `POST`/`PUT` writes perform normal identifier minting, title/description derivation, blank
unnamed draft-row cleanup and unused repo-minted term pruning, while rejecting inherited defects as
submitted (see [Identifiers](#identifiers-what-a-client-sends-and-what-the-server-fills)). Verbatim
writes perform none of those normalizations.

### Check a Proposed Template Without Writing It

Evaluate a proposed template edit against all currently visible dependent instances via GET-only
reads and the Java validator before writing:

```bash
python3 ops/artifacts/cedar_template_impact.py \
  --api-key-file "$HOME/.cedar-admin-key" \
  --template-id 'https://repo.metadatacenter.org/templates/...' \
  --proposed proposed-template.json --out template-impact.json
```

Reports newly invalid, still valid, already invalid and newly valid instances separately; exits 0
only on a complete check with zero newly invalid instances (supply the exact post-normalization
proposed schema; reads are non-atomic with later writes). `ops/repairs/ctxreq_at_risk.py` uses the
same fresh-enumeration comparison to build safe target lists for context-required tightening
(ignoring legacy `--records` and leaving `-safe.json` empty on interruption).

## Patching Stored Artifacts: `ops/artifacts/cedar_artifact_patch.py`

Direct file-tree or MongoDB scanner/patcher for ten settled stored-artifact defects (empty
`pav:derivedFrom`, blank occurrence `@id`, forbidden `_ui.pages`, unnamed attribute-value entry,
missing `temporalType`, orphan `@context` term [Item 30, template-aware], legacy constraints,
object-shaped inherently multiple field [Check 32], static field in `required`, and legacy
translation-key `schema:description` [Check 34]). Reports by default; `--apply` requires explicit
`--items`:

```bash
python3 ops/artifacts/cedar_artifact_patch.py --tree ../cedar-test-artifacts/artifacts

# MongoDB mode (use a venv for pymongo on externally-managed Python):
python3 -m venv /tmp/cedar-patch && /tmp/cedar-patch/bin/pip install pymongo
/tmp/cedar-patch/bin/python ops/artifacts/cedar_artifact_patch.py \
  --mongo mongodb://localhost:27017 --db cedar --items 32
# After reviewing report + taking a standard DB backup:
/tmp/cedar-patch/bin/python ops/artifacts/cedar_artifact_patch.py \
  --mongo mongodb://localhost:27017 --db cedar --items 32 --apply \
  --backup-dir /var/backups/cedar-artifact-patch-<RUN_ID>
```

- **Safety:** Skips `*-original.json` captures (`--include-originals` cannot combine with `--apply`).
  Leaves unsettled defects untouched. Mongo `--apply` saves canonical Extended JSON pre-images +
  SHA-256 to a new `--backup-dir`, re-hashes before writing, matches the full pre-image atomically
  and increments `_cedarRevision` (exiting `2` without overwriting on concurrent edits).
- **Special checks:** Check 32 wraps embedded multi-select fields as arrays (leaving standalone
  fields object-shaped, supplying absent `minItems: 0`, refusing contradictory bounds; Designer
  never auto-repairs on load). Check 34 edits `schema:description`, which Neo4j and OpenSearch also
  copy — follow Mongo writes with `PUT ?verbatim=true` through resource to refresh graph and search.
  Item 30 resolves each instance's template to avoid false positives on unfilled template fields.
  Do **not** patch `cee-suite/086` or `templates/003` (deliberate corpus failure fixtures).

## Repairing a Defect Across the Stored Population

`ops/repairs/cedar_artifact_repair.py` applies schema-validated conditional verbatim REST repairs
(`PUT ?verbatim=true` with strong `If-Match`, requiring `WRITE_ARTIFACT_VERBATIM`; dry-run by
default; JDK 21 + validation classpath via `cedar_validate.sh` or `--classpath`):

```bash
export CEDAR_API_KEY=…
# Plan a multi-step repair chain offline against a snapshot first:
python3 ops/repairs/plan_from_snapshot.py --ids target-ids.json \
  --repair write-link-as-iri,empty-placeholder-value,write-date-as-iso,restamp-declared-value-type,stamp-instance-value-type,complete-empty-literal \
  --date-orders date-orders.json --java-classpath <jar-with-deps> --ts-library <dist/index.js> --out plan/

# Trial, then apply via REST:
python3 ops/repairs/cedar_artifact_repair.py --from-records plan/targets.jsonl --condition snapshot-plan \
  --only-ids plan/finished-ids.json --types instance --repair <same-chain> --date-orders date-orders.json --limit 5 --apply
python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl --apply
```

Specialized companion planners under `ops/repairs/` follow the same preimage/ETag/readback/4-path
concordance discipline:

- `ops/repairs/property_iris.py`: phases missing child property IRIs (add optional schema mappings →
  patch instance contexts → make mappings required only after every dependent validates).
- `ops/repairs/child_required.py`: appends missing declared child names to `required` (writes empty
  instance additions first, rechecks dependents, then tightens schema).
- `ops/repairs/context_additional.py`: aligns container `properties.@context.additionalProperties`
  to `{"type":"string","format":"uri"}` iff the container directly declares an attribute-value
  field, else `false` (tightening requires all dependents valid; pure relaxation may proceed past
  pre-existing errors).
- `ops/repairs/annotation_declarations.py`: adds canonical optional root `_annotations` and `@nest`
  declarations only (checking dependents on open containers; never replaces a stored template with
  a full model rendering).
- `ops/repairs/repair_instance_values.py` (`instance_values.py`): schema-checked instance value
  repairs applied only when fully valid and Java-readable.

### Modification-Provenance Incident

In September 2026, verbatim writes preserved Mongo provenance while stamping Neo4j with the repair
caller and current time. Verbatim writes now project the document's `oslc:modifiedBy` and
`pav:lastUpdatedOn` into Neo4j, and ordinary writes/creates pass the artifact server's timestamps
so graph and document stay aligned without a 1-second clock skew. Retired one-off restoration
scripts remain in `cedar-development` commit `9f0943b2` (`ops/provenance/`).

### Repair Safety

- **Pre-write & post-write verification:** Every `--apply` validates the full candidate, writes a
  durable preimage (`*-preimages` / `--preimages`), sends strong `If-Match` with
  `PUT ?verbatim=true`, compares exact read-back JSON against the candidate, and checks typed
  `/details` (`oslc:modifiedBy`, `pav:lastUpdatedOn`, `lastUpdatedOnTS`). Production apply refuses
  `--no-verify` and stops immediately on any unverified write.
- **Explicit safety gates:**
  - `graph-provenance-held`: artifacts whose graph date/modifier already differs from the document
    are skipped unless `--replace-graph-provenance` is passed explicitly.
  - `fractional-number-held`: candidates containing fractional numbers are held unless
    `--allow-fractional-numbers` is passed (guards against deployments still running 2.9.25–2.9.28's
    `Decimal128` rendering bug; safe on 2.9.29+).
  - Semantic/destructive transforms require explicit flags plus `--only-ids`:
    `--allow-context-migration` (predicate IRI changes or null-context restoration),
    `--allow-value-deletion` (removing entered values or undeclared keys), `--allow-assumed-time`
    (assuming midnight UTC on bare dates).
- **Meaning vs schema validity:** Never treat schema validity as proof of semantic preservation.
  Duplicate removal requires identical simple property IRIs and typed JSON values; IRI-only values
  are populated; many-to-one renames refuse competing populated sources; `rename_sheet.py` outputs
  proposals only, never owner approval.
- **Repair test suites:** Run `python3 -m unittest test_cedar_artifact_repair test_repair_safety`
  from `ops/repairs` (CI runs all `ops`, `ops/tests` and `ops/repairs` suites plus the full YAML
  conversion job with `CEDAR_REQUIRE_CONVERSION_TOOLCHAIN=1`).

### Choose the Repair

Consult `REPAIRS` in `ops/repairs/cedar_artifact_repair.py` for the full registry; key transforms
and boundaries:

| Repair | Permitted change and boundary |
| --- | --- |
| `drop-noncedar-schema-extensions` | Remove non-CEDAR `openminds:*` keys/context, Draft-07 `if`/`then`/`dependentRequired`, and unused template `skos` context entries |
| `drop-rejected-term-defaults` | Remove server-rejected controlled-term `defaultValue` entries listed via `--rejected-term-defaults` (`--allow-value-deletion`, `--only-ids`) |
| `drop-legacy-schema-editor-keys` | Remove unrecognised legacy editor keys from schema nodes and array wrappers (element/static default `_valueConstraints`, static `required: ["_content"]`, Angular `_tmp`, non-array element bounds, attribute-value literal boilerplate, wrapper provenance/identifier/altLabel) |
| `drop-csv2cedar-stray-keys` | Remove non-CEDAR top-level and array-wrapper keys emitted by CSV2CEDAR and its copies (`multiValued`, duplicate `schemaIdentifier`, `visibility`, top-level `hidden`, empty container `_valueConstraints`, template `skos:*`, non-array element `minItems`/`maxItems`, wrapper `schema:identifier`/`skos:altLabel`) |
| `complete-child-required` | Append omitted non-static, non-attribute-value children to `required` in `_ui.order` order; validate all dependents first |
| `complete-schema-bibo-context` | Add missing `"bibo": "http://purl.org/ontology/bibo/"` to schema-owned `@context` blocks |
| `drop-reviewed-required-entries` | Remove Java-confirmed stray `required` entries via `--required-removals` (pinned SHA-256) |
| `apply-reviewed-schema-shapes` | Expand `properties.@id.type` to `["string","null"]` or drop orphan `_ui.order` entries via `--schema-shape-plan` |
| `complete-reviewed-context-object-types` | Add missing `type: object` to standard root instance-context term schemas via `--context-object-plan` (check dependents) |
| `restore-null-standard-context` | Restore explicitly null standard root context mappings to template/Java datatypes (`--allow-context-migration`, `--only-ids`) |
| `repair-unambiguous-instance-structure` | Drop empty unreferenced attribute names, trim matching declared keys, replace empty nested element IDs deterministically |
| `remove-reviewed-extra-schema-context` | Remove noncanonical static-field context entries / unused prefixes via `--schema-context-removal-plan` (compare YAML) |
| `complete-reviewed-standard-context` | Add canonical standard context requirements/mappings via `--standard-context-plan` (check dependents) |
| `rename-reserved-child` | Rename approved reserved child keys (`@value`→`value`, `@Type`→`Type`, `@xml:lang`→`xml:lang`) across schema/UI/context |
| `drop-orphan-literal-actions` | Remove nonempty `actions` from literal textfields having no vocabulary constraints |
| `empty-derived-from` | Delete empty-string `pav:derivedFrom` at every depth; preserve populated values |
| `clear-standalone-requirement` | Reset standalone field `_valueConstraints.requiredValue` to `false` and remove `recommendedValue: true` (never touches embedded children) |
| `canonicalise-iri-field-required`, `drop-iri-label-demand`, `drop-literal-label-demand`, `drop-mixed-field-label-demand`, `drop-null-literal-label` | Remove legacy `rdfs:label`/`@id` `required` lists on unambiguous IRI/literal/mixed fields and strip resulting null literal labels |
| `allow-term-notation`, `allow-iri-notation` | Declare optional `skos:notation` in controlled-term or IRI field value schemas (widening only) |
| `type-choice-value-as-text` | Retype legacy 2016–2017 choice field `@value` from `["array","null"]` to `["string","null"]` (check dependents) |
| `settle-context-openness` | Align container `@context.additionalProperties` between `false` and URI schema based on direct attribute-value children |
| `drop-unused-instance-context`, `drop-orphan-instance-context`, `drop-shadowed-instance-context` | Remove unused/orphan/shadowed simple `@context` mappings without touching nested references, compact IRIs or attribute groups |
| `drop-noncanonical-context-demands` | Remove `@context.required` entries for absent children or attribute-value groups after Java-rendered comparison |
| `mint-child-ids`, `mint-property-iris` | Replace unusable child IDs (preserving property IRIs) or unusable property mappings (review dependents; `--exclude-ids`) |
| `align-instance-context-iris` | Align instance context IRIs to template mappings (`--allow-context-migration`, `--only-ids`) |
| `drop-static-field-demands`, `drop-static-field-from-instance` | Remove static fields from schema requirements/context or empty instance slots |
| `wrap-inherently-multiple` | Wrap checkbox/attribute-value/multi-choice children as arrays (refuses contradictory bounds) |
| `stamp-model-version`, `derive-title`, `complete-ui-order`, `drop-unusable-order-entries` | Stamp parseable model version, derive root `title`, append missing UI order entries, or drop reserved/stale order entries |
| `complete-instance`, `complete-instance-context`, `complete-empty-literal`, `complete-required-label` | Add declared empty shapes, fresh missing occurrence IDs, required context definitions or permitted null slots without inventing data |
| `stamp-instance-value-type`, `stamp-empty-value-type`, `restamp-declared-value-type` | Supply or narrow declared literal datatypes (`xsd:decimal`, `xsd:dateTime`, etc.) on populated or empty values |
| `wrap-instance-occurrence`, `unwrap-instance-occurrence`, `repeat-template-child` | Align single/array cardinality (`--repeat-children` for schema); never discard values from multi-item lists |
| `settle-instance-empty-shape`, `drop-keyword-value-type`, `drop-null-iri`, `drop-null-instance-type`, `drop-minted-annotation-id` | Normalize empty shapes, drop `"@type": "@id"`, clear empty/null `@id` or `@type`, remove stray `/_annotations/@id` |
| `restate-instance-literal`, `write-date-as-iso`, `write-link-as-iri`, `encode-link-spaces`, `empty-placeholder-value`, `empty-import-placeholders` | Exact-roundtrip JSON type fixes, unambiguous ISO dates (`--date-orders`), valid ORCID/DOI/`www.`/email IRIs, `%20` encoding, approved placeholder clearing (`--placeholder-templates`) |
| `normalize-instance-orcid-spacing`, `prefix-bare-orcid` | Clean whitespace or prefix bare MOD 11-2-valid ORCIDs in ORCID-named IRI fields |
| `restate-modifier-in-current-form`, `restate-user-iris-in-current-form`, `state-creator-from-graph` | Align legacy `.net` user/modifier IRIs (`--modifier-forms`) or restore `pav:createdBy` from Neo4j (`--creators`) |
| `drop-unfilled-undeclared-keys`, `drop-undeclared-keys`, `drop-term-field-text`, `drop-unlisted-term-class`, `drop-stamped-class-list`, `drop-text-beside-term` | Remove empty undeclared slots; value-deleting variants require `--allow-value-deletion` + `--only-ids` |
| `cut-link-at-quotation-mark`, `split-joined-links`, `choose-reviewed-joined-link`, `write-date-at-midnight`, `apply-reviewed-instance-mapping` | Reviewed link splits/cuts (`--joined-link-choices`, `--allow-value-deletion`), assumed UTC midnight (`--allow-assumed-time`), or full reviewed structure rebuild (`--instance-mapping-plan`, `--only-ids`) |

### Owner-Reviewed Mappings and Schema Changes

- `rename-instance-keys` (`--mapping`): keys are element paths (`DataCite Title/titleLanguage`;
  JSON-Pointer-escape literal `/`); rerun `rename_sheet.py` after confirming parent renames.
- `settle-instance-term-label` (`--terms`): match exact labels via `POST /bioportal/integrated-search`
  against the field's `_valueConstraints`; mapping to `null` requires explicit owner approval.
- `free-controlled-field` (`--free-fields`): converts `@id` to `@value` and drops vocabulary
  constraints — verify **all** dependent instances (valid and invalid) to preserve assertions.
- `declare-instance-field` (`--declare-fields`): supply explicit name, kind, multiplicity, ID and
  property IRI; include all dependent instances in the same campaign to complete the new slot.
- Never invent missing required terms, dates, numbers or text merely to pass validation.

### Replacing Legacy Value Sets

`ops/repairs/retire_value_sets.py` moves every field that lists its answers through
`_valueConstraints.valueSets` to rules CEDAR holds itself, and re-addresses the answers saved
against it. A copied CDE becomes a copy of the published CDE from the direct importer. Other
fields are bound to a published value constraint, or to a new one holding exactly the answers
offered today. In a field that also states classes, branches or ontologies, the set's answers
become classes.

Only BioPortal's sets are legacy. A set whose `sourceSystem` is another authority, such as an
[EPA method list](TERMINOLOGY-RUNBOOK.md#targeted-epa-pfas-branches), is served from CEDAR's own
terminology store and stays. A list of fixed answers matches a term's name alone, so converting an
EPA list would stop people finding a chemical by abbreviation, CAS number or DTXSID.

The plan holds back a field whose set no source lists, because its answers are unknown. Obtain the
list, or decide to make the field plain text. For plain text, remove its vocabulary rules and any
length limit that described the codes, and replace `@id` with `@value`. Check first whether anyone
has filled in the form, because a saved answer would need the same change.

Before converting a deployment:

1. Import caDSR into that deployment. The catalogue reads the importer's `ledger.json` and
   `crosswalk.json`, and the published definitions from the server.
   The import needs `CEDAR_VALUE_CONSTRAINTS_DEFINITION_WRITES` and
   `CEDAR_VALUE_CONSTRAINTS_BINDING_WRITES` on in the artifact and resource servers. Forms that use
   the new CDEs need them on afterwards.
   Add missing NCI categories first, because the plan records each CDE's categories. The category
   updater also changes and deletes categories, so preview those changes before running it. Do not
   restart a server while either tool writes.
   If a write fails, run the dry run again after the import ends. It plans only what is missing, under
   a new digest.
   The importer's folders start private to its account. Give Everybody the viewer role on both, or
   nobody else can find or copy the new CDEs. Text search catches up afterwards: about 14 minutes
   for 77,535 artifacts on staging. Until then, compare the same search from an ordinary account and
   the importer's.
2. Confirm that its terminology and resource servers accept an answer whose source is `LOCAL`.
   Earlier servers refuse a default answer from an imported list and refuse to publish a field
   that mixes such answers with an ontology.
3. Take a fresh snapshot with `cedar_snapshot.py`, and keep the plan and all run files outside Git.

The catalogue also takes two JSON files. `--members` holds the answers of each legacy set, keyed by
the set's address: `{"values": [{"id", "iri", "ownIri", "label", "code", "source"}]}`.
`--legacy-fields` holds the `identifier` and `version` of each field the legacy importer created,
keyed by address.

```bash
python3 ops/repairs/retire_value_sets.py catalogue --ledger ledger.json --crosswalk crosswalk.json \
  --members members.json --legacy-fields legacy-fields.json --server https://resource.example.org \
  --api-key-file key --out catalogue.json
python3 ops/repairs/retire_value_sets.py plan --catalogue catalogue.json --out plan.json
python3 ops/repairs/retire_value_sets.py apply --plan plan.json --catalogue catalogue.json \
  --folder <folder IRI> --server https://resource.example.org --api-key-file key --work run/
```

`apply` reports until `--apply` is given. The key needs `WRITE_ARTIFACT_VERBATIM`, because published
templates change in place. New value constraints are published in `--folder`. Share that folder with
everyone who can read the converted templates.

Read these parts of the plan before writing:

- `held` lists fields whose answers no source gives. They stay on their value set until their owner
  decides.
- `defaultsRemoved` lists defaults the field never offered. The server refuses them.
- `kept` lists fields left on a set another authority maintains. A field that mixes such a set with
  a legacy one is in `held`.
- An answer NCI has dropped stays in the instance as stored. The editor shows a warning on it and
  still saves.

Run `apply` again to resume. A second plan over the converted artifacts must list no changes other
than the held fields. `restore` puts the saved bodies back and skips any document that changed after
its conversion. The new value constraints stay published.

Validate the converted documents with `cedar_snapshot_read_audit.py --fail-on-disagreement`, and
compare each verdict with the one from before the conversion.

Delete the legacy importer's fields only after the conversion and from an approved list. List those
that no template, element, instance or other field identifies in a fresh snapshot, and check again
for documents changed since it. Delete each field under the ETag of a body that still matches the
snapshot, and record every result so that a stopped run can continue. On production, 74,402
deletions with four workers took 32 minutes. Sharing the importer's folders at the same time slowed
them by about a third.

### Compose, Verify and Resume

Order matters: rename before `drop-superseded-instance-keys`, and run `complete-instance` last.
Use `--condition`, `--types`, `--limit`, and a unique `--out` per run:

```bash
python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl \
  --repair mint-child-ids,empty-derived-from --condition child-id-unusable --apply
```

Outcomes: `repaired`, `would-repair`, `already-clean` (only after validation), `still-invalid`,
`invariant-failed`, `fetch-failed`, `write-failed`. `--resume` skips `repaired` and `already-clean`
artifacts for the same repair chain and retries everything else (interrupted parallel runs flush
in-flight writes). Finish every campaign with the validation audit's `--recheck` over the written
records. When adding a new repair to `REPAIRS`, include an independent type-aware invariant and
run both repair unit suites.

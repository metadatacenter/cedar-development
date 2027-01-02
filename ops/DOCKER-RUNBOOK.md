# CEDAR Docker Runbook

This is the operating guide for CEDAR's Docker and hybrid container deployments. Native operation
is covered in [BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md), build-train publication in
[BUILD-RUNBOOK.md](BUILD-RUNBOOK.md), and remaining Docker delivery work in
[DOCKER-ROADMAP.md](DOCKER-ROADMAP.md).

## Find the Procedure

| Task | Start here |
| --- | --- |
| Prepare the host and change topology | [Prerequisites](#prerequisites), [Sizing Docker's Virtual Machine](#sizing-dockers-virtual-machine), [Configure the Deployment Mode](#configure-the-deployment-mode) |
| Obtain images and initialize data | [Build or Obtain the Images](#build-or-obtain-the-images), [One-Time Docker Setup](#one-time-docker-setup) |
| Start and verify | [Start the Docker Deployment](#start-the-docker-deployment), [Health Gate](#health-gate), [REST Acceptance Gate](#rest-acceptance-gate), [Browser Acceptance Gate](#browser-acceptance-gate) |
| Use native frontend development servers | [Optional Hybrid](#optional-hybrid-native-frontends-through-docker-nginx) |
| Upgrade Keycloak or verify a new realm | [Keycloak in Docker](#keycloak-in-docker) |
| Rotate authentication keys | [Keycloak Signing Keys](#keycloak-signing-keys) |
| Stop, restart, back up, restore or upgrade stored data | [Stop, Restart, and Preserve Data](#stop-restart-and-preserve-data), [Persistence, Backup, Restore, and Upgrade Operations](#persistence-backup-restore-and-upgrade-operations), [Moving a MongoDB 5.0 Volume to 8.0](#moving-a-mongodb-50-volume-to-80) |
| Verify reproducible pins, scheduled builds, SBOMs, Trivy exceptions, and image signatures | [Reproducible Builds, Scheduled Checks, and Supply-Chain Verification](#reproducible-builds-scheduled-checks-and-supply-chain-verification) |
| Check supported architectures, minimum versions, and measured resources | [Platform, Versions, and Measured Resources](#platform-versions-and-measured-resources) |
| Promote releases, switch environments atomically, roll back, or prune old releases | [Release Promotion, Atomic Environment Updates, Rollback, and Retention](#release-promotion-atomic-environment-updates-rollback-and-retention) |
| Publish stable releases to Docker Hub and verify anonymous pulls | [Public Docker Hub Publishing and Anonymous-Pull Verification](#public-docker-hub-publishing-and-anonymous-pull-verification) |
| Swap individual data stores for diagnostics | [Legacy Diagnostic Split](#legacy-diagnostic-split-native-servers-against-containerized-infrastructure) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

<a id="current-verdict"></a>

## Supported Deployments

Local Docker and hybrid deployments support completed immutable trains and explicit builds from
checked-out source. Use the health, REST and browser gates in this guide to verify each deployment;
a prior successful run does not establish the current deployment's readiness.

## What Runs

| Tier | Containers | Built images | Host ports |
| --- | ---: | ---: | --- |
| Java base images | — | 2 | — |
| Infrastructure | 7 | 7 | 80/443, 3306, 6379, 7474/7687, 8080/8443, 9200, 27017 |
| Microservices | 11 | 11 | 9002–9015; Artifact's 9001 is intentionally internal only |
| Frontends (`docker` mode) | 7 | 7 | 4200–4202, 4220, 4240, 4300, 4340 |
| Frontends (`hybrid` mode) | 0 containers / 7 host processes | — | Same seven ports |
| Admin tools (optional, excluded from core counts) | 4 | 4 | Environment-configured admin ports |

All-Docker mode runs 25 core containers (7 infra + 11 microservices + 7 frontends); hybrid mode
runs the 18-container backend plus seven native frontend processes. The core published train builds
and verifies 27 images (the 25 runtime images plus two Java base images); `cedarcli docker build
all` adds the four optional admin images for 31 total.

Docker uses named volumes while the native stack uses its own Homebrew/local data. `docker compose
down` retains named volumes and therefore preserves Docker data.

## Prerequisites

- Docker Engine with Compose v2; Compose 5.3 or newer is the known-good version.
- On macOS, Docker Desktop 4.93.0 or later. Its virtual machine runs Linux 7.0.14, and the MongoDB
  image refuses to start on a kernel between 6.19.0 and 7.0.13. Check the kernel with
  `docker run --rm alpine uname -r`.
- For a normal published-image deployment: `cedar-cli`, `cedar-development`, `cedar-docker-build`,
  and `cedar-docker-deploy`. After installing the CLI, `cedarcli git clone docker` retrieves the
  latter three.
- The complete Java source tree only when building microservice images from checked-out source.
  Hybrid mode additionally needs all seven frontend source repositories and their native Node
  toolchains.
- `$CEDAR_HOME/set-env-external.sh` and `set-env-internal.sh` configured for the installation.
- JDK 21 only when compiling Java; pulling and running a published train does not require it.
- Certificate identity and CA password values in `set-env-internal.sh`. First-time setup creates a
  local CA and leaves under `$CEDAR_HOME/CEDAR_CA` when absent; it reuses complete custom
  certificate pairs and refuses partial state.
- At least 32 GB of memory allocated to Docker's virtual machine wherever the terminology server
  reads a local store (see [Sizing Docker's Virtual Machine](#sizing-dockers-virtual-machine)).

The Docker and native backends claim the same infrastructure and `9xxx` ports and cannot run
together; native and containerized frontends likewise cannot share their seven frontend ports.
Check the active topology (`export CEDAR_HOME=$HOME/CEDAR && cedarcli mode`), stop and clear any
conflicting mode as shown in [Configure the Deployment Mode](#configure-the-deployment-mode), and
confirm no backend ports remain bound:

```bash
# Expected: no listeners. Stop any remaining service from its owning controller;
# do not use a broad `pkill java`, which can kill unrelated JVMs.
lsof -nP -iTCP -sTCP:LISTEN | grep -E ':(80|443|3306|6379|7474|7687|8080|8443|9200|9300|27017|90[0-9][0-9])\b'
```

## Sizing Docker's Virtual Machine

Allocate at least 32 GB to Docker Desktop when serving the local terminology store. With 16 GB,
container processes leave little headroom (about 1.4 GB free across a full stack) and an 8.2 GB
index search for `ce` varied from 5.8–77 seconds versus 4.95–5.06 seconds at 32 GB. The extra
memory relieves container processes rather than caching the index, because virtiofs serves the
bind-mounted store from the host's page cache.

Check VM memory when query latency varies sharply:

```bash
docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -u -n -i free -m
```

Changing Docker Desktop's resource settings restarts the daemon and stops containers. Whenever a
container is pinned to a locally built image that `cedarcli docker start all` would replace via
Compose resolution, start the containers back in place in dependency order (waiting for each stage
to become healthy):

```bash
docker start infra-mongo infra-mysql infra-neo4j infra-opensearch infra-redis-persistent \
             infra-keycloak
docker start server-artifact server-repo server-terminology server-user server-resource \
             server-group server-worker server-messaging server-openview \
             server-monitor server-bridge
docker start frontend-main frontend-workspace frontend-template-designer frontend-openview \
             frontend-content frontend-monitoring frontend-bridging infra-nginx
```

## Configure the Deployment Mode

`cedarcli mode` selects one persistent topology (`native`, `hybrid`, or `docker`) before any native
or Docker runtime operation is allowed. It starts nothing: it validates the profile and all four
Compose projects (`docker`/`hybrid`), pins Java 21 for native commands, and records the choice in
`$CEDAR_HOME/.cedar/mode.json` so later commands work from a bare shell without mutating calling
shell variables.

Native and hybrid modes require an explicit `--profile`:

```bash
cedarcli mode native --profile develop   # workstation (local builds, .orgx TLS allowance)
cedarcli mode native --profile server    # staging/prod (served payloads, strict TLS, real secrets)
cedarcli mode hybrid --profile develop   # Docker backend + native frontend dev servers
cedarcli mode docker                     # all-Docker (no native profile)
cedarcli mode                            # report current mode and profile only
```

The CLI reconciles the recorded mode with live processes and Compose projects—refusing conflicting
starts while still permitting cleanup stops on allowed surfaces (for example, `hybrid` allows
`cedarcli docker stop frontends` to remove stale containers). A second selection is refused while a
mode is active. To switch topologies, stop everything owned by the current mode, clear it, then
select the new mode:

| Active mode | Stop owned surfaces before `cedarcli mode --clear` |
| --- | --- |
| `native` | `cedarcli native stop all` |
| `hybrid` | `cedarcli native stop frontends && cedarcli docker stop all` |
| `docker` | `cedarcli docker stop all` |

Stop optional admin containers separately with `cedarcli docker stop admin`. Keep Docker running
until `cedarcli docker stop all` finishes; if Docker was already shut down and will stay off,
`cedarcli mode --clear --force` discards the saved record without stopping containers (refused if
the daemon reports running CEDAR Compose projects).

### Select the Image Registries and Namespaces

The default image prefix is `metadatacenter`. `CEDAR_IMAGE_PREFIX` selects the 25 runtime images
(Compose pulls/starts), and `CEDAR_BASE_IMAGE_PREFIX` selects the two Java bases (`FROM` resolution
and base tags, defaulting to the runtime prefix). `cedarcli docker remove images` covers both. Set
prefixes before calling `cedarcli mode docker|hybrid` so the mode record retains them for bare
shells; use Docker image syntax without `https://`, a tag, or a trailing slash, and run
`docker login` first for private registries:

```bash
# CEDAR Nexus HTTPS path routing:
export CEDAR_IMAGE_PREFIX=nexus.bmir.stanford.edu/docker-cedar
export CEDAR_BASE_IMAGE_PREFIX=nexus.bmir.stanford.edu/docker-cedar-internal

export CEDAR_HOME=$HOME/CEDAR
cedarcli mode docker
```

## Validate Configuration

```bash
cedarcli docker validate
```

This validates all four Compose projects. Infrastructure, microservices and frontend must be `OK`
for all-Docker operation; admin must parse cleanly even though starting it is optional.

## Build or Obtain the Images

Image builds do not require a selected deployment mode: they read the Docker manifest and explicit
registry/train inputs directly. To publish new verified images, use
[Create a Train](BUILD-RUNBOOK.md#create-a-train) (or
[Resume a Failed Train](BUILD-RUNBOOK.md#resume-a-failed-train) for recovery). Only successful
image pull-back verification and fresh-stack acceptance advance `docker/current.json`; Maven
completion alone is not a deployable Docker train.

### Completed Build Train: Normal Published-Artifact Build

An ordinary Docker build reads the completed Maven-train pointer recorded by `cedar-development`,
tags infrastructure and Java images with that train version, and fetches the immutable Maven
artifacts from `cedar-maven-dev`:

```bash
cedarcli docker build infra
cedarcli docker build microservices
# Or reproduce a specific completed train:
cedarcli docker build microservices --train <TRAIN_ID>
```

Do not use an interactive frontend build to claim reproduction of a published train's frontends:
trains inject a verified npm graph and embedded manifest, whereas a shell build uses checkout
compatibility pins. Pull published images for an exact train, or use `--local` below for local
development experiments.

### Checked-Out Java Source: Explicit Local Build

Compile and install the Java reactor (unit and embedded integration suites run by default; use
`--skip-tests` only for a previously verified compile loop), then stage each freshly built fat JAR
into its image with `--local` (which removes staged files after building):

```bash
cedarcli build java
cedarcli docker build infra --local
cedarcli docker build microservices --local
cedarcli docker build frontends --local
```

For a single server, build it before staging (clean-build consuming servers after changing a shared
library so Maven does not re-shade stale cached classes):

```bash
cd "$CEDAR_HOME/cedar-artifact-server"
cedarcli build this --wd "$PWD"
cedarcli docker build artifact-server --local
```

Local builds keep the development version declared in the Docker build manifest and tag images
under `CEDAR_IMAGE_PREFIX`; a local tag does not mean the image was published or represents a
train.

**Builder contract, multi-stage Maven fetch and retries.**
- `cedarcli docker build` is the only supported builder: it builds required CEDAR base images first
  and supplies locked versions from `cedar-docker-build/bin/cedar-images-base.sh`. Compose has no
  `build:` entries, infrastructure Dockerfiles have no version defaults, and
  `ops/checks/check_version_pairing.py` checks server/client compatibility. Targets use the
  repository name without `cedar-`; groups are `infra`, `microservices`, `frontends`, `admin`, and
  `all`.
- Server JARs are fetched in a pinned official Maven builder stage, and only the resulting JAR and
  configuration cross into the UBI runtime image. Runtime server images therefore contain neither
  Maven nor the JDK it pulls in, and avoid installing Maven via `microdnf`—which also avoids
  repeating libdnf's RHEL 9.7 OpenPGP-v6 warning for Red Hat's retained post-quantum signing key
  (the two UBI base builds may still show that upstream warning while Red Hat's multisignature
  plugin is absent in minimal UBI repositories; do not remove the key).
- An image build that fails on an external download (Maven Central or registry 429/5xx, checksum
  mismatch, pull limit, or Nexus proxy 502/503/504 from Central) retries up to twice (after 1 and
  3 minutes), reusing cached Docker layers. Any other error—including CEDAR Nexus HTTP 429 or
  500—stops immediately; see the
  [Nexus failure budget](BUILD-RUNBOOK.md#nexus-failure-budget-and-optional-write-probe).

### Frontend Images

Frontend Dockerfiles, entrypoints and private nginx configs live in `cedar-docker-build`; Compose
topology lives in `cedar-docker-deploy`; source repositories remain Docker-agnostic. For train
publication, verification shards, fresh-stack acceptance and Nexus 7-day/30-day retention, see
[Create a Train](BUILD-RUNBOOK.md#create-a-train).

- **Reproducible packaging.** Each published frontend image embeds
  `/usr/local/share/cedar-build-manifest.json` (train, source-manifest and npm-plan digests,
  commits, integrities and tarball hashes). Train builds verify each downloaded tarball's SHA-256
  before extraction: Main, Workspace and Template Designer install with `npm ci` from the vendored
  shrinkwrap, and OpenView extracts its verified CEE tarball directly without re-resolving npm.
  `--local` compatibility builds may consume older packages without a shrinkwrap and are not
  reproducible trains.
- **Compatibility defaults and registry selector.** `cedar-docker-build/bin/cedar-images-base.sh`
  holds exact package pins as local-shell compatibility defaults (never moving snapshots or
  dist-tags). Releases rewrite them to the released frontends and public CEE on release tags, while
  `develop` retains train-compatible pins. `CEDAR_NPM_REGISTRY` is `npm-cedar` on `develop` and
  `npm-cedar-releases` on release tags so release Dockerfiles remain buildable indefinitely.
- **Asset caching and runtime configuration.** Main, Workspace and Designer pass their exact source
  commit into Gulp so RequireJS URLs bust on source changes; modern Angular apps use content-hashed
  filenames. Private nginx never caches entry/config files, marks content-hashed JS/CSS immutable,
  and revalidates fallback assets. All six modern frontend nginx configs explicitly serve `.mjs` as
  JavaScript and return 404 for missing modules (the base image's MIME table covers only `.js`).
  Empty-volume bootstrap uses the resource image's own admin-tool JAR; Template Designer verifies
  and configures its frozen payload without rebuilding; OpenView, Monitoring and Bridging rewrite
  their single reachable compiled `cedarDomain` setting from `CEDAR_HOST` at startup (idempotent,
  fail-fast on missing/ambiguous settings or invalid suffixes, byte-exact restore on the production
  domain).

## One-Time Docker Setup

Run before the first deployment, or after intentionally recreating the network and certificate
volumes (never under a live stack, since it recreates `cedarnet` at `192.168.17.0/24`). It creates
a local CA and missing leaf pairs under `$CEDAR_HOME/CEDAR_CA` without rotating complete existing
pairs, then populates `cedar_cert` and `cedar_ca` without falling back to keys in
`cedar-docker-deploy`:

```bash
cedarcli docker setup one-time-setup
```

For targeted repair, `cedarcli docker setup` also exposes `create-network`,
`create-certificates-volume`, and `copy-certificates`. Verify:

```bash
docker network inspect cedarnet >/dev/null
docker volume inspect cedar_cert cedar_ca >/dev/null
```

## Start the Docker Deployment

```bash
cedarcli docker start all --pull never
```

Start resolves `docker/current.json` (or `--train <TRAIN_ID>` for an explicit Docker-complete
train, or `--local` for images built with `docker build --local`). Train images are removed from
Nexus 7 days after upload (except the retained hosted performance baseline; see
[Train Retention and Cleanup](BUILD-RUNBOOK.md#train-retention-and-cleanup)), so older trains start
only on hosts that already cache them.

- **Pull policy and deadline.** Use `--pull never` (default safe choice for local builds),
  `--pull missing`, or `--pull always`, and `--timeout SECONDS` to override the 10-minute readiness
  deadline. For published trains, every pull policy runs a fail-closed gate comparing each selected
  tag's `RepoDigests` with `docker/completed/<TRAIN_ID>.json` and then invokes Compose with
  `--pull never` so tags cannot drift between check and start.
- **Staged startup.** Validates all Compose projects, daemon, `cedarnet`, certificate volumes and
  ports; starts infrastructure, microservices and (in `docker` mode) frontends in turn, waiting
  after each stage; on timeout names unhealthy services and prints up to 100 recent log lines each;
  finally verifies backend reachability of Keycloak signing keys and public frontend routes.
  Individual stack commands remain available for troubleshooting (retaining digest, volume
  ownership and hybrid nginx rules, without aggregate preflight/readiness).
- **Non-root runtime and volumes.** All 25 core containers run unprivileged. All 11 Java services
  run as `10001:10001`. Before starting microservices, the CLI migrates log, Resource state and
  Terminology cache named volumes once (marking each `.cedar-owner-10001`) using a brief root
  container with `--pull=never` from an already-selected microservice image; the shared CA stays
  read-only and each service imports it into its user-writable truststore. All seven frontend
  containers and the public TLS edge (`infra-nginx`) run as unprivileged `nginx` (`101:101`) on
  unprivileged ports with `/tmp/nginx.pid` and writable cache/log volumes prepared for `101:101`
  (`.cedar-owner-101`). `infra-nginx` listens on `8080`/`8443` (published on host ports `80:8080`
  and `443:8443`), maps `$server_port` back to `80`/`443` in `X-Forwarded-Port`, and sets
  `port_in_redirect off;` so redirects and backend links never leak `:8443`. In
  `cedar-infrastructure/docker-compose.yml`, `sysctls: net.ipv4.ip_unprivileged_port_start=80`
  allows the unprivileged `nginx` user to also bind `80`/`443` inside `cedarnet` so
  container-to-container callers (microservices JWKS, `admin-tool`, and the in-network REST gate)
  reach `CEDAR_NGINX_HOST:443` directly without host hairpinning, while standalone and routing-rehearsal
  containers run without that sysctl on `8080`/`8443`. `cedarcli docker setup copy-certificates` and
  infrastructure startup keep `cedar_cert` owned by `101:101` (`0755` directories, `0600` private
  keys, `0644` certificates, mounted `:ro` on `infra-nginx`) and `cedar_ca/ca.crt` readable (`0644`).

## Health Gate

```bash
cedarcli docker status
```

`cedarcli docker status` reads the configured mode, reports the active image train, checks Compose
health and acceptance probes, and exits nonzero on any failure. Each row shows Compose health,
image match (`MISMATCH` rejects a healthy container running the wrong train or local tag), ports
and restart count.

Microservices report healthy only when their required dependencies answer (all 11 probe Neo4j, plus
their owned Mongo, MySQL, OpenSearch or Redis stores; details in
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md)). Microservice Compose `depends_on` edges order startup
without waiting on health—staged readiness belongs to `cedarcli docker start`.

Do not use `cedarcli native status` as a container health check (it is rejected in `docker`/`hybrid`
modes, and invoking the lower-level controller directly reports only ownership labels such as
`docker` and `internal`).

**Compose failure inspection:**

```bash
cd $CEDAR_HOME/cedar-docker-deploy/cedar-infrastructure
docker compose ps
docker compose logs --tail 200 <service>

cd $CEDAR_HOME/cedar-docker-deploy/cedar-microservices
docker compose ps
docker compose logs --tail 200 <service>
```

**Optional admin tools** are outside the 27-image train pointer and managed separately:

```bash
cedarcli docker build admin --train <TRAIN_ID>
cedarcli docker start admin --train <TRAIN_ID> --pull never --detach
cedarcli docker stop admin
```

Treat `healthy` as readiness only, not acceptance: it does not prove token verification or
cross-store Resource writes.

## Keycloak in Docker

The source build pins Keycloak 26.8.4 and verifies the distribution SHA-256 against the
shared manifest. Deploy the matching infrastructure Compose file, Keycloak image **and resource
image** together. A previous train can still carry 22. Check the selected image and listener
before startup. When building from source, build Java first, then use
`cedarcli docker build --local keycloak` and `cedarcli docker build --local microservice resource`.
The resource build stages the local admin tool alongside the server. The Keycloak build fetches
the listener for its Maven version. Use a single captured train for promotion.

1. **Preserve the previous deployment.** Stop writers, record image digests and configuration,
   back up the MySQL database and state volumes, and verify a restore into an isolated copy.
   Use separate database users for parallel copies. The entrypoint recreates its configured
   MySQL user. Never let the 22 image open a database touched by 26.
2. **Initialize once.** On first 26 startup a loopback server migrates the database. Supply
   working master admin credentials through the deployment's secret settings. Bootstrap
   credentials cannot reset an existing admin password. The initializer imports the development
   seed only for an absent CEDAR realm with no previous import marker. It checks the two service
   identities, sets issuer exclusion and adds missing nonce and session-state mappers on the
   [three browser clients](PROD-DEPLOY-RUNBOOK.md#existing-realm-and-server-changes). A failed
   check leaves `cedar-keycloak-26.done` unwritten. Check the database selection, permissions and
   client inventory before restarting. Keep the state volume paired with its database.
3. **Check readiness and identity.** The final server exposes readiness inside the container
   at `http://127.0.0.1:9000/health/ready`. Keep the management port unpublished. Confirm
   discovery advertises `https://auth.<host>/realms/CEDAR` even over internal HTTP. Compare
   user IDs, credentials and federated links with the stopped copy. Email registration can
   make the Admin API return an email in `username`. Require one exact server-side username
   match for each of `cedar-admin` and `cadsr-admin` and use the returned ID. Keep email
   registration enabled on fresh installations.
4. **Accept or recover.** Check resource initialization, the caDSR category and user homes.
   Exercise the REST and browser gates above, including actual provisioning, refresh and logout.
   Verify a restart preserves the realm. If reverting before accepting writes, stop 26 and
   restore the matched images, configuration, state and pre-upgrade database together. Reconcile
   any subsequent writes before considering recovery from an older snapshot.

### Full-stack acceptance

The [upgrade rehearsal](TESTING-RUNBOOK.md#rehearsals-on-a-disposable-stack) automates the retained-volume
path. It moves a seeded installation from the previous release's train to the current one, compares
every account and credential, and signs in with an old account, a new registration and an external
account. The procedure here adds the five-application check and the restarts.

Exercise both paths on isolated Docker networks. Use a separate CEDAR home per stack, including
fresh browser sessions, test identity receipts, locks, secrets and reports. The same loopback URL
can refer to two distinct Keycloak databases. Keep the development CA private. For an in-network
runner, point the local hostnames at the runner's loopback proxy to Docker nginx and set
`CEDAR_MICROSERVICE_HOST` to the gateway for that stack's Java services. Never route fixture
traffic through a workstation's native services.

- Start one deployment from empty volumes. For the other, initialize the same development realm
  with 22.0.4, stop it, preserve the original schema and switch to 26.8.4 with the existing
  MySQL and Keycloak state volumes. Compare identifiers before creating new fixtures.
- Require all 25 containers healthy, the resource bootstrap completion marker and no callback
  errors. Run the REST inventory including MCP, the editor and first-save journeys, the full
  split tier and live search. Run `npm run smoke:frontend-app` with a disposable monitor viewer.
  Check Workspace and Designer client origins with `npm run smoke:split:hostnames:keycloak`.
  Run `npm run smoke:split:hostnames` to verify the shells, CEE variant, Designer manifest
  and lazy scripts, navigation and REST preflight. Exercise the shared theme with
  `npm run smoke:signin-theme` from `ops/e2e`.
- In a single browser context, sign in once and open Workspace, Designer, the legacy editor,
  Monitoring and Bridging. Verify the issuer, stable subject, nonce, session state and user
  summary before and after refresh across the three client IDs. Log out, verify a refresh is
  refused and sign in again. Register a disposable Docker user and verify the new profile and
  readable home folder. Restart Keycloak, compare the full set of user IDs and repeat the
  five-application SSO check. [Production acceptance](PROD-DEPLOY-RUNBOOK.md#production-acceptance)
  has separate authorization requirements.

**Local evidence, 2026-12-23.** Both MySQL 8.4.11 paths passed resource bootstrap, registration,
five-application SSO, refresh, logout and re-entry. Migration retained all six fixture identities
and credential records. Each stack passed 3,046 REST checks with no skips, 327 split-browser
checks across 110 test groups, 20 sign-in theme states and 1,812 implemented search checks.
Both restarts preserved all user IDs and passed the SSO checks again. Search used a scoped
corpus and excluded native maintenance and unscoped global totals. Keep train promotion
conditional on the captured images passing their own gates.

**Package selection.** Designer requires the frozen `app/components/page-size.json` inventory,
which the 2.9.32 package lacks. Local compatibility builds use the 3.0.11 release packages.
The current sharing tests require newer user pickers. For the local acceptance run, layer the matching
development Template Editor scripts, Workspace sources and Designer host scripts and translations
over those packages. Build CED and CEVCD against the same TypeScript model as the host and CEE.
Stage their verified packages in the isolated host build and run `npm run prepare:components`
to rebuild the shared editor bundle, host scripts and page inventory. Check the size gate in
the image too. Use the captured frontend packages for a train.

**Account responses.** Check group membership through the public group hostname. The service
returns `Cache-Control: private, no-store` without an ETag. Docker nginx appends another
`no-store` on API responses. The account test accepts either spelling and rejects other directives.

**Existing Neo4j data.** A 403 with `permission_value-constraint_read` when OpenView reads
an open definition can indicate a seeded administrator missing the template creator's grants.
Rebuilding the image leaves existing profiles unchanged. Count affected accounts first.

```bash
docker exec server-resource /cedar/app/cedarat.sh userProfile-upgradeValueConstraintPermissions
```

For a nonzero count follow the [value-constraint migration](PROD-DEPLOY-RUNBOOK.md#first-deployment-with-standalone-value-constraints)
with the matching admin tool, including backup, count review, scoped `--apply`, zero-count
verification and cache refresh. Repeat the anonymous read and download tests.

## Keycloak Signing Keys

The development realm seed contains realm settings and test accounts, but no signing, encryption,
HMAC, or AES key provider material. Keycloak generates unique providers on first realm import. Keep
exported provider material out of both the Keycloak image source and the native `os-mirror` copy;
repository tests reject it in both locations.

Rebuilding the image leaves existing providers in MySQL. The seed distributed before 2026-08-26
contained RSA, HMAC and AES material in public history. Check each long-lived realm against
protected inventory and rotation records. Replace any exposed provider or one whose origin
cannot be established. Follow [Realm key rotation](PROD-DEPLOY-RUNBOOK.md#realm-key-rotation),
restarting the containerized services to invalidate caches. Allow for users to sign in again.
Never copy keys from staging or production into a development realm.

## Optional Hybrid: Native Frontends Through Docker nginx

Docker nginx sets `proxy_read_timeout` and `proxy_send_timeout` to 180 seconds (preventing 504s
from slower upstreams). In hybrid mode, the Docker backend and `infra-nginx` run in containers
while all seven frontend development servers run natively from their checkouts on macOS, reached
via `host.docker.internal`:

```text
browser: https://workspace.metadatacenter.orgx/
  -> /etc/hosts: 127.0.0.1 -> Docker port 443 -> infra-nginx workspace vhost
  -> http://host.docker.internal:4201 -> native Node server ($CEDAR_HOME/cedar-workspace/app)
```

API calls from the browser (`resource.metadatacenter.orgx`, etc.) route inward from `infra-nginx`
over `cedarnet` to the Java containers. Each frontend runs its own Node.js process:

| Public hostname | Controller name | Native source root | Development server | Port |
| --- | --- | --- | --- | ---: |
| `cedar.metadatacenter.orgx` | `frontend` | `cedar-template-editor/app` | Gulp / gulp-connect | 4200 |
| `workspace.metadatacenter.orgx` | `workspace` | `cedar-workspace/app` | Node static server | 4201 |
| `designer.metadatacenter.orgx` | `designer` | `cedar-template-designer/app` | Node static server | 4202 |
| `openview.metadatacenter.orgx` | `ui-openview` | `cedar-openview/cedar-openview-src` | Angular CLI / `ng serve` | 4220 |
| `content.metadatacenter.orgx` | `ui-content` | `cedar-content-distribution` | Angular CLI / `ng serve` | 4240 |
| `monitoring.metadatacenter.orgx` | `ui-monitoring` | `cedar-monitoring/cedar-monitoring-src` | Angular CLI / `ng serve` | 4300 |
| `bridging.metadatacenter.orgx` | `ui-bridging` | `cedar-bridging/cedar-bridging-src` | Angular CLI / `ng serve` | 4340 |

Configure `hybrid`, start the native frontends (bound to `0.0.0.0` with absolute Workspace and
Designer URLs), then start the Docker backend (which stops any Docker frontend project and points
all seven nginx upstreams at `host.docker.internal`; individual infrastructure restarts preserve
these hybrid upstreams):

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli mode hybrid --profile develop
cedarcli native start frontends
cedarcli docker start all --pull never
```

Verify that all 18 backend containers are `healthy`, all seven hostnames return 200, and the split
hostname smokes pass:

```bash
docker ps --filter name=infra- --filter name=server- --format '{{.Names}}\t{{.Status}}' | sort

for host in cedar workspace designer openview content monitoring bridging; do
  curl -sk -o /dev/null -w "$host %{http_code}\n" "https://${host}.metadatacenter.orgx/"
done

cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:split:hostnames:keycloak
npm run smoke:split:hostnames
```

Stop only the native frontends without touching the Docker backend via
`cedarcli native stop frontends`.

| Mode | Where frontends run | How it is started |
| --- | --- | --- |
| Hybrid | 7 native dev-server processes | `cedarcli mode hybrid --profile develop`, `cedarcli native start frontends`, `cedarcli docker start all` |
| All-Docker | 7 frontend containers on `cedarnet` | `cedarcli mode docker`, `cedarcli docker start all` |
| Native-only | 7 native dev-server processes | `cedarcli mode native --profile develop`, `cedarcli native start all` |

### All-Docker Frontend Deployment

Stop and clear `hybrid` (see [Configure the Deployment Mode](#configure-the-deployment-mode)), then
switch to `docker` mode. Starting restores container upstreams in `infra-nginx` and launches all
seven frontend containers without touching backend volumes (see also
`cedar-docker-deploy/cedar-frontend/README.md`):

```bash
cedarcli mode docker
cedarcli docker start all --pull missing
```

For a local compatibility-pin experiment (not a reproducible train):

```bash
cedarcli docker build frontends --local
cedarcli docker start all --local --pull never
```

Verify nginx upstreams, frontend containers and public shells, then run the browser acceptance gate:

```bash
docker exec infra-nginx nginx -T 2>/dev/null | grep -A1 'upstream cedar-frontend'
docker ps --filter 'name=frontend-' --format '{{.Names}}\t{{.Status}}'
for host in cedar workspace designer openview content monitoring bridging; do
  curl -sk -o /dev/null -w "$host %{http_code}\n" "https://${host}.metadatacenter.orgx/"
done
```

## Legacy Diagnostic Split: Native Servers Against Containerized Infrastructure

Unsupported diagnostic mode (not a CLI mode): selected stores run in containers while JVMs stay
native. From a second shell carrying the Docker profile
(`source $CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh` in
`$CEDAR_HOME/cedar-docker-deploy/cedar-infrastructure`), containers publishing host ports intercept
native servers (`CEDAR_NET_GATEWAY=127.0.0.1`) once each native store stops.

- **Redis (`7.2.17`):** `stopredis.sh`, then `docker compose up -d redis-persistent`
  (rollback: `docker stop infra-redis-persistent && startredis.sh`). Expect ~10s of
  queue errors during automatic reconnect; verify with `npm run smoke` and `redis-cli -p 6379 info
  stats` / `info server`.
- **OpenSearch (`2.19.9`):** `brew services stop cedar-opensearch`, `docker compose up -d
  opensearch`, then rebuild with `cedarat search-regenerateIndex` (native profile). `IndexUtils`
  leaves 2.x plugin indices (`.plugins-ml-config`, `top_queries-*`) untouched; verify root counts
  with `match_all` against Neo4j `FileSystemResource` (not `_cat/indices` `docs.count`).
- **MongoDB (`8.0.40`):** Dump `cedar` only (`mongodump --db cedar --out /tmp/cedardump`), stop
  native via `stopmongo.sh` (or `mongosh --quiet --eval 'db.getSiblingDB("admin").shutdownServer()'`),
  start `docker compose up -d mongo`, and restore via `mongorestore --uri
  "mongodb://${CEDAR_MONGO_ROOT_USER_NAME}:${CEDAR_MONGO_ROOT_USER_PASSWORD}@127.0.0.1:27017/?authSource=admin"
  --drop --db cedar /tmp/cedardump/cedar` (never overwrite container `admin`). Verify only Docker
  holds 27017 (`lsof -nP -iTCP:27017 -sTCP:LISTEN`)—native `127.0.0.1` silently beats Docker's
  wildcard bind.
- **Neo4j (`5.26.35`):** Stop native (`$CEDAR_HOME/neo4j/bin/neo4j stop`), run `neo4j-admin
  database dump neo4j --to-path=/tmp/neodump`, load `neo4j` only (preserving `system`) via
  `docker run --rm -v neo4j_data:/data -v /tmp/neodump:/dump --entrypoint sh
  ${CEDAR_IMAGE_PREFIX}/cedar-infra-neo4j:${CEDAR_DOCKER_VERSION} -c 'neo4j-admin database load
  neo4j --from-path=/dump --overwrite-destination=true'`, then `docker compose up -d neo4j`.
- **MySQL 8.4 LTS and Keycloak.** Identify the active local schema from Keycloak configuration.
  Stop writers and dump that schema and `cedar_messaging`, with `--no-data` for `cedar_log`
  subject to retention policy. Omit GTID state. Stop native MySQL with `brew services stop mysql@8.4`
  so launchd cannot reclaim port 3306. Start container MySQL alone, verify its version, restore
  into the configured databases and provision grants for messaging and logging. Only then start
  the compatible [Keycloak image](#keycloak-in-docker). Keep the original data for recovery.
- **Routing gotchas:** Set `CEDAR_AUTH_HOST_TARGET` to `host-gateway` (native nginx on 443) or
  `${CEDAR_NGINX_HOST}` (`infra-nginx`); mismatch breaks `keycloak-signing-keys`
  (`NoRouteToHostException`) and turns valid tokens into HTTP 500 while invalid ones return 401.
  Containerized Keycloak also cannot reach a native resource server unless
  `CEDAR_RESOURCE_SERVER_HOST=host.docker.internal` (affects new-user provisioning callbacks on
  `LOGIN` via `cedar-angular-app` or `cedar.provision-users=true`; treat transport/non-2xx logs as
  provisioning failures). Verify counts and run both acceptance gates after any swap.

## REST Acceptance Gate

Run the REST suites from an ephemeral Node container on `cedarnet` so the test runner reaches the
internal-only Artifact service and tests the backend without any frontend. Because this is a direct
`docker run`, source the Docker profile in the shell first:

```bash
export CEDAR_HOME=$HOME/CEDAR CEDAR_PROFILE=develop
source $CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh
E2E=$CEDAR_HOME/cedar-development/ops/e2e
mkdir -p "$E2E/reports" "$CEDAR_HOME/.cedar/locks"
hosts=()
for name in resource terminology repo user group messaging monitor bridge auth artifact worker openview; do
  hosts+=(--add-host "$name.metadatacenter.orgx:$CEDAR_NGINX_HOST")
done
services=()
for service in ARTIFACT BRIDGE GROUP MESSAGING MONITOR OPENVIEW REPO RESOURCE TERMINOLOGY USER WORKER; do
  services+=(-e "CEDAR_${service}_SERVER_HOST")
done

docker run --rm --network cedarnet "${hosts[@]}" "${services[@]}" \
  -v "$CEDAR_HOME:/cedar:ro" \
  -v "$E2E/reports:/cedar/cedar-development/ops/e2e/reports" \
  -v "$CEDAR_HOME/.cedar/locks:/cedar/.cedar/locks" \
  -w /cedar/cedar-development/ops/e2e \
  -e CEDAR_HOME=/cedar \
  -e CEDAR_RESOURCE_BASE=https://resource.metadatacenter.orgx \
  -e CEDAR_USER_BASE=https://user.metadatacenter.orgx \
  -e CEDAR_GROUP_BASE=https://group.metadatacenter.orgx \
  -e CEDAR_ARTIFACT_BASE=http://server-artifact:9001 \
  -e CEDAR_TERMINOLOGY_BASE=https://terminology.metadatacenter.orgx \
  -e CEDAR_OPENVIEW_BASE=http://server-openview:9013 \
  -e CEDAR_WORKER_BASE=http://server-worker:9011 \
  -e CEDAR_KEYCLOAK_BASE=http://infra-keycloak:8080 \
  -e CEDAR_NEO4J_HOST -e CEDAR_NEO4J_USER_NAME -e CEDAR_NEO4J_USER_PASSWORD \
  -e CEDAR_ADMIN_USER_API_KEY \
  -e CEDAR_ARTIFACT_SERVICE_API_KEY \
  -e CEDAR_FRONTEND_local_USER1_LOGIN \
  -e CEDAR_FRONTEND_local_USER1_PASSWORD \
  -e CEDAR_FRONTEND_local_USER2_LOGIN \
  -e CEDAR_FRONTEND_local_USER2_PASSWORD \
  node:26-alpine node rest-smoke.mjs --exclude=mcp
```

Resource, User, Group and Terminology go through containerized nginx (covering their published API and Swagger
UI routes); Artifact and Worker are addressed directly. Because the MCP suite launches the REST MCP
server with `java` (absent from `node:26-alpine`), run it from the host in the same shell using
published ports:

```bash
cd $CEDAR_HOME/cedar-development/ops/e2e
CEDAR_WORKER_BASE=http://127.0.0.1:9011 CEDAR_KEYCLOAK_BASE=http://127.0.0.1:8080 \
  NODE_TLS_REJECT_UNAUTHORIZED=0 node rest-smoke.mjs mcp
```

Together, the two runs must match `rest/expected-checks.json` and end in `PASS`. The runner refuses
to start if an earlier interrupted run left timestamped fixtures behind—delete them from Workspace
first.

- **Artifact service key.** `CEDAR_ARTIFACT_SERVICE_API_KEY` authenticates this trusted internal
  runner while ordinary-user boundary probes omit it. Provision or rotate it per the backend
  runbook ("Deploying and rotating the artifact service key", upgrading bridge, resource and worker
  before enforcing in artifact), recreate affected containers, and never embed the key in command
  lines or images.
- **Host-side run caveat.** Running `npm run smoke:rest` from the host (with
  `CEDAR_KEYCLOAK_BASE=http://127.0.0.1:8080`, `CEDAR_OPENVIEW_BASE=http://127.0.0.1:9013`,
  `NODE_TLS_REJECT_UNAUTHORIZED=0`) tests published ports and nginx, but `contract` and `freeze`
  fail with `fetch failed` because Artifact's port 9001 stays private to `cedarnet`. Do not publish
  Artifact to satisfy the harness; use the in-network gate above.

## Browser Acceptance Gate

Run the authenticated browser journey from the host after the REST gate:

```bash
export CEDAR_HOME=$HOME/CEDAR
source $CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh
cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:docker
```

Because container bridge addresses are not host-routable on macOS, `smoke:docker` uses published
localhost ports for REST setup/teardown while the browser uses the production-shaped HTTPS
hostnames (do not substitute plain `npm run smoke`). The journey logs in, creates and constrains a
template, populates and re-edits an instance through CEE, verifies JSON and YAML getters, opens it
anonymously through OpenView, and removes its fixtures.

## Stop, Restart, and Preserve Data

Stop the core Docker deployment in reverse dependency order (retaining named volumes):

```bash
cedarcli docker stop all
```

Stop optional admin containers separately with `cedarcli docker stop admin`. Individual stop
commands remain available for partial teardown and bypass ordinary runtime-consistency checks so
mismatched state remains repairable (native stops still verify expected JAR/frontend directories).
If Docker is unavailable, aggregate stop fails once before invoking Compose; start Docker and
rerun, or use `cedarcli mode --clear --force` only to abandon the saved mode when Docker will stay
off.

Do not pass `-v`, run `cedarcli docker remove volumes`, or delete named volumes during an ordinary
restart—those are destructive resets requiring a backup and explicit intent.

To return to native operation once containers are down and ports are free, clear the mode and
select native (never mix native and Docker profile variables in the calling shell):

```bash
cedarcli mode --clear
cedarcli mode native --profile develop
```

## Persistence, Backup, Restore, and Upgrade Operations

### Named Volume Inventory

The four Compose projects declare 36 distinct named volumes (`cedar_ca` is shared between
`cedar-microservices` and `cedar-admin`). Ordinary stop and restart commands never pass `-v` or
`--volumes` and leave every named volume intact; only explicit `cedarcli docker remove volumes` or
`cedarcli docker remove all` deletes them.

| Volume | Compose project | Owning service (UID) | Mount path & data | Classification | Backup / restore strategy |
| --- | --- | --- | --- | --- | --- |
| `mongo_data` | `cedar-infrastructure` | `mongo` (`999`) | `/data/db` — `cedar` artifacts & revision history, plus Mongo auth | Authoritative data | `mongodump` / `mongorestore` (`cedar` DB only) |
| `mongo_configdb` | `cedar-infrastructure` | `mongo` (`999`) | `/data/configdb` — MongoDB internal config metadata | Engine state | Recreated on fresh container; paired with `mongo_data` for cold copy |
| `mongo_state` | `cedar-infrastructure` | `mongo` (`999`) | `/data/state` — one-time user/init marker | Paired state | Recreated automatically on fresh `mongo` start before logical restore |
| `mysql_data` | `cedar-infrastructure` | `mysql` (`999`) | `/var/lib/mysql` — Keycloak realm, `cedar_messaging`, `cedar_log` | Authoritative data | `mysqldump --single-transaction --set-gtid-purged=OFF` (data for Keycloak & messaging; schema for `cedar_log`) |
| `keycloak_state` | `cedar-infrastructure` | `keycloak` (`1000`) | `/opt/keycloak/data/state` — `cedar-keycloak-26.done` marker | Paired state | Archive with `mysql_data` so restore does not re-import realm |
| `neo4j_data` | `cedar-infrastructure` | `neo4j` (`7474`) | `/data` — resource graph, folders, ACLs, groups, user profiles | Authoritative data | Clean shutdown (`docker stop -t 60 infra-neo4j`) + offline `neo4j-admin database dump/load neo4j` |
| `neo4j_state` | `cedar-infrastructure` | `neo4j` (`7474`) | `/state` — `cedar-neo4j-init.done` marker | Paired state | Archive with `neo4j.dump` so restore skips first-run admin seed |
| `redis_data` | `cedar-infrastructure` | `redis-persistent` (`999`) | `/data` — RDB/AOF persistence for queues, caches & counters | Authoritative / operational | `redis-cli BGSAVE` (confirm `LASTSAVE` advances) + archive `redis_data` |
| `opensearch_data` | `cedar-infrastructure` | `opensearch` (`1000`) | `/usr/share/opensearch/data` — `cedar-search` index & plugin state | Derived / rebuildable | Authoritative rebuild via `cedarat search-regenerateIndex`, or flush + cold volume archive |
| `resource_state` | `cedar-microservices` | `server-resource` (`10001`) | `/state` — first-run bootstrap completion marker | Paired state | Archive with `mongo_data`/`neo4j_data`/`mysql_data` |
| `terminology_data` | `cedar-microservices` | `server-terminology` (`10001`) | `/cedar/terminology-data` — shadow picker selection telemetry SQLite | Local telemetry | Optional cold tar archive when retaining telemetry; recreated empty if omitted |
| `cedar_cert` | `cedar-infrastructure` | `nginx` (`101`, `:ro`) | `/usr/local/etc/certificates` — leaf TLS certs (`0644`) & keys (`0600`) | Certificates (external) | Regenerated or repopulated via `cedarcli docker setup copy-certificates` |
| `cedar_ca` | `cedar-microservices`, `cedar-admin` | All 11 JVMs (`10001`), `admin-tool` | `/cedar/ca` — local CEDAR CA certificate (`ca.crt`, `0644`) | Certificates (external) | Repopulated via `cedarcli docker setup copy-certificates` |
| `log_mongo`, `log_neo4j`, `log_opensearch`, `log_redis`, `log_nginx` | `cedar-infrastructure` | Respective infra service (`log_nginx`: `101`) | Service logs | Logs | Exclude from backup; recreated empty on restore |
| `log_artifact`, `log_bridge`, `log_group`, `log_messaging`, `log_monitor`, `log_openview`, `log_repo`, `log_resource`, `log_terminology`, `log_user`, `log_worker` | `cedar-microservices` | Respective Java server (`10001`) | Dropwizard application logs | Logs | Exclude from backup; recreated empty on restore |
| `log_frontend_main`, `log_frontend_content`, `log_frontend_openview`, `log_frontend_monitoring`, `log_frontend_bridging`, `log_frontend_workspace`, `log_frontend_template_designer` | `cedar-frontend` | Respective frontend nginx (`101`) | Frontend nginx logs | Logs | Exclude from backup; recreated empty on restore |

### Backup Procedure (All Five Stateful Stores)

Quiesce writers first so MongoDB, Neo4j, MySQL, Redis, and OpenSearch capture a mutually consistent
point in time, then write all archives outside Git (for example, `BACKUP_DIR=/path/to/backup`).
Source the Docker profile before running these commands:

```bash
export CEDAR_HOME=$HOME/CEDAR CEDAR_PROFILE=develop
source "$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh"
mkdir -p "$BACKUP_DIR"

# 1. Stop writers (frontends, microservices, and Keycloak) while leaving data stores up
cedarcli docker stop frontends
cedarcli docker stop microservices
cedarcli docker stop keycloak

# 2. MongoDB 8.0.40 — logical archive of the cedar database (excludes container admin DB)
docker exec infra-mongo mongodump \
  --uri="mongodb://${CEDAR_MONGO_ROOT_USER_NAME}:${CEDAR_MONGO_ROOT_USER_PASSWORD}@127.0.0.1:27017/?authSource=admin" \
  --db=cedar --archive --gzip > "$BACKUP_DIR/mongo-cedar.archive.gz"

# 3. MySQL 8.4.13 + paired state markers (omit GTID state; log DB schema only)
docker exec infra-mysql mysqldump \
  -u root -p"${CEDAR_MYSQL_ROOT_PASSWORD}" \
  --single-transaction --set-gtid-purged=OFF --routines --triggers \
  --databases "${CEDAR_KEYCLOAK_MYSQL_DB}" "${CEDAR_MESSAGING_MYSQL_DB}" \
  > "$BACKUP_DIR/mysql-cedar.sql"
docker exec infra-mysql mysqldump \
  -u root -p"${CEDAR_MYSQL_ROOT_PASSWORD}" \
  --no-data --set-gtid-purged=OFF \
  --databases "${CEDAR_LOG_MYSQL_DB}" \
  > "$BACKUP_DIR/mysql-cedar-log-schema.sql"
docker run --rm -v keycloak_state:/state:ro -v "$BACKUP_DIR:/backup" alpine \
  tar -czf /backup/keycloak_state.tar.gz -C /state .
docker run --rm -v resource_state:/state:ro -v "$BACKUP_DIR:/backup" alpine \
  tar -czf /backup/resource_state.tar.gz -C /state .

# 4. Redis 7.2.17 — trigger BGSAVE, wait for LASTSAVE to advance, then archive redis_data
LAST_BEFORE=$(docker exec infra-redis-persistent redis-cli LASTSAVE | tr -d '\r')
docker exec infra-redis-persistent redis-cli BGSAVE >/dev/null
until [ "$(docker exec infra-redis-persistent redis-cli LASTSAVE | tr -d '\r')" != "$LAST_BEFORE" ]; do sleep 1; done
docker run --rm -v redis_data:/data:ro -v "$BACKUP_DIR:/backup" alpine \
  tar -czf /backup/redis_data.tar.gz -C /data .

# 5. OpenSearch 2.19.9 — flush and archive volume (alternatively rebuild from Mongo + Neo4j on restore)
curl -sf -X POST http://127.0.0.1:9200/_flush >/dev/null
docker stop infra-opensearch
docker run --rm -v opensearch_data:/data:ro -v "$BACKUP_DIR:/backup" alpine \
  tar -czf /backup/opensearch_data.tar.gz -C /data .

# 6. Neo4j 5.26.35 — clean shutdown with a 60s grace period before offline dump.
#    A short 10s stop can SIGKILL Neo4j and leave an active logical log that
#    neo4j-admin refuses to dump until the database restarts and shuts down cleanly.
docker stop -t 60 infra-neo4j
docker run --rm -v neo4j_data:/data -v "$BACKUP_DIR:/dump" \
  --entrypoint sh "${CEDAR_IMAGE_PREFIX}/cedar-infra-neo4j:${CEDAR_DOCKER_VERSION}" \
  -c 'neo4j-admin database dump neo4j --to-path=/dump --overwrite-destination=true'
docker run --rm -v neo4j_state:/state:ro -v "$BACKUP_DIR:/backup" alpine \
  tar -czf /backup/neo4j_state.tar.gz -C /state .
```

### Restore and Disposable-Stack Verification

Verify every backup by restoring into empty named volumes on a disposable stack (never overwrite a
live deployment in place without a verified copy):

```bash
# 1. Start from empty named volumes and fresh certificates
cedarcli docker stop all
cedarcli docker remove volumes
cedarcli docker setup one-time-setup

# 2. Pre-create Compose-labeled volumes for offline restores
for v in keycloak_state neo4j_data neo4j_state redis_data opensearch_data; do
  docker volume create --label com.docker.compose.project=cedar-infrastructure \
    --label "com.docker.compose.volume=$v" "$v" >/dev/null
done
docker volume create --label com.docker.compose.project=cedar-microservices \
  --label com.docker.compose.volume=resource_state resource_state >/dev/null

# 3. Restore paired state markers, Redis, OpenSearch, and Neo4j offline
docker run --rm -v keycloak_state:/state -v "$BACKUP_DIR:/backup:ro" alpine tar -xzpf /backup/keycloak_state.tar.gz -C /state
docker run --rm -v neo4j_state:/state -v "$BACKUP_DIR:/backup:ro" alpine tar -xzpf /backup/neo4j_state.tar.gz -C /state
docker run --rm -v resource_state:/state -v "$BACKUP_DIR:/backup:ro" alpine tar -xzpf /backup/resource_state.tar.gz -C /state
docker run --rm -v redis_data:/data -v "$BACKUP_DIR:/backup:ro" alpine tar -xzpf /backup/redis_data.tar.gz -C /data
docker run --rm -v opensearch_data:/data -v "$BACKUP_DIR:/backup:ro" alpine tar -xzpf /backup/opensearch_data.tar.gz -C /data
docker run --rm -v neo4j_data:/data -v "$BACKUP_DIR:/dump:ro" \
  --entrypoint sh "${CEDAR_IMAGE_PREFIX}/cedar-infra-neo4j:${CEDAR_DOCKER_VERSION}" \
  -c 'neo4j-admin database load neo4j --from-path=/dump --overwrite-destination=true && chown -R 7474:7474 /data'

# 4. Boot fresh MongoDB and MySQL alone so container init creates root/app users, then load logical dumps
(cd "$CEDAR_HOME/cedar-docker-deploy/cedar-infrastructure" && docker compose up -d --pull never mongo mysql)
# Wait until both infra-mongo and infra-mysql report healthy, then:
docker exec -i infra-mongo mongorestore \
  --uri="mongodb://${CEDAR_MONGO_ROOT_USER_NAME}:${CEDAR_MONGO_ROOT_USER_PASSWORD}@127.0.0.1:27017/?authSource=admin" \
  --drop --nsInclude='cedar.*' --archive --gzip < "$BACKUP_DIR/mongo-cedar.archive.gz"
docker exec -i infra-mysql mysql -u root -p"${CEDAR_MYSQL_ROOT_PASSWORD}" < "$BACKUP_DIR/mysql-cedar.sql"
docker exec -i infra-mysql mysql -u root -p"${CEDAR_MYSQL_ROOT_PASSWORD}" < "$BACKUP_DIR/mysql-cedar-log-schema.sql"

# 5. Start the full restored stack and verify readiness
cedarcli docker start all --pull never
cedarcli docker status
```

To rebuild OpenSearch from the authoritative MongoDB and Neo4j stores instead of (or after)
restoring `opensearch_data`, run:

```bash
docker exec server-resource /cedar/app/cedarat.sh search-regenerateIndex
```

Finish restore verification by confirming restored artifacts, Keycloak login, messaging rows,
Redis state, and OpenSearch hits, then running a targeted in-network REST acceptance gate over
`cedarnet` (`node rest-smoke.mjs authentication profiles groups folders artifacts messaging search
term-search apidocs`, using the container invocation in [REST Acceptance Gate](#rest-acceptance-gate)).

### On-Disk Format Upgrades and Rollback Plan

Any image upgrade that changes an on-disk store format or database schema (such as a MongoDB FCV
step, MySQL major upgrade, Neo4j store-format upgrade, or Keycloak realm schema migration) requires
an explicit migration and rollback plan before touching a shared environment:

1. **Back up before upgrading.** Quiesce writers, record the current image digests, Compose commit,
   and environment files, and take the full five-store backup above (plus paired state volumes).
2. **Rehearse on an isolated copy.** Restore the backup into a disposable stack (or use
   `ops/testing/disposable_docker_host.py`), apply the target image and any required store migration
   steps, and pass the health, cross-store, and targeted REST acceptance gates.
3. **Never downgrade a mutated volume in place.** An older server image must never open a volume
   touched by a newer on-disk format or schema migration. To roll back before accepting post-upgrade
   writes, stop the upgraded stack and restore the matched pre-upgrade images, Compose files, state
   volumes, and database dumps together. Once post-upgrade writes have been accepted, reconcile
   those writes before considering recovery from a pre-upgrade snapshot.
4. **Store-specific runbooks.** Follow [Keycloak in Docker](#keycloak-in-docker) for Keycloak
   22→26 realm migrations and [Moving a MongoDB 5.0 Volume to 8.0](#moving-a-mongodb-50-volume-to-80)
   for sequential MongoDB FCV transitions.

## Moving a MongoDB 5.0 Volume to 8.0

MongoDB 8.0.40 only opens volumes stepped sequentially through 6.0 and 7.0 FCV upgrades. Stop
Docker, back up `mongo_data`, and step through upstream `mongo` images (no `--auth`, no published
ports, CEDAR users preserved; 6.0 rejects `confirm: true`):

```bash
docker run --rm -v mongo_data:/from -v mongo_data_5.0_backup:/to alpine cp -a /from/. /to/
step() {
  docker run -d --name mongo-fcv -v mongo_data:/data/db "mongo:$1" mongod --bind_ip 127.0.0.1
  until docker exec mongo-fcv mongosh --quiet --eval 'db.adminCommand({ping: 1})' >/dev/null 2>&1; do sleep 2; done
  docker exec mongo-fcv mongosh --quiet --eval "db.adminCommand({setFeatureCompatibilityVersion: '$2'$3})"
  docker stop -t 60 mongo-fcv && docker rm mongo-fcv
}
step 6.0 6.0 ''; step 7.0 7.0 ', confirm: true'; step 8.0.40 8.0 ', confirm: true'
```

A later Neo4j 5.26 release opens 5.26.0 volumes directly; large-store volumes remain separate ([BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md)).

## Reproducible Builds, Scheduled Checks, and Supply-Chain Verification

### Base-Image Digest Pinning and OS Package Cadence

Every external `FROM` line across all 31 Dockerfiles in `cedar-docker-build` pins a
multi-architecture manifest-list/OCI-index `@sha256:` digest so both `linux/amd64` and
`linux/arm64` resolve identically on every build:

- Shared base versions remain clean semantic versions (`*_VERSION`) in
  `cedar-docker-build/bin/cedar-images-base.sh` so `ops/checks/check_version_pairing.py` and
  `cedar-cli/org/metadatacenter/release_support/toolchain_manifest.py` continue to compare
  versions cleanly.
- Each shared base declares a matching `*_DIGEST=sha256:...` pin beside its `*_VERSION`, and
  standalone Dockerfiles (`cedar-java`, `cedar-admin-phpmyadmin`) pin `image:tag@sha256:...`
  inline. Both `cedar_server_build_args()` and `cedar-cli`'s `DockerImages.server_versions()`
  forward every `*_VERSION`, `*_DIGEST`, `*_SHA256`, and `*_REGISTRY` declaration automatically.
- No Dockerfile runs blanket OS upgrades (`microdnf update`, `dnf upgrade`, `apt-get upgrade`,
  `yum update`, `apk upgrade`). Operating-system security patches arrive by advancing the pinned
  base-image digest through reviewed PRs (via Renovate or an operator using
  `docker buildx imagetools inspect <image:tag>`) and rebuilding the affected image set.
- Every package installation layer avoids extra weak/recommended packages and clears package-manager
  caches (`rm -rf /var/lib/apt/lists/*`, `microdnf clean all`, `dnf clean all`) in the same `RUN`
  layer. External archive/binary downloads (Keycloak tarball, Node.js Linux tarballs, `gosu`, and
  train frontend tarballs) verify pinned SHA-256 checksums (and GPG signatures for `gosu`) at build
  time.

To inspect or verify all 31 Dockerfiles against their remote upstream base digests locally:

```bash
cd "$CEDAR_HOME/cedar-docker-build"
python3 bin/report_base_digests.py --json-out /tmp/base-digests.json --markdown-out /tmp/base-digests.md --fail-on-error
```

`tests/test_image_reproducibility.py` enforces digest pinning, absence of blanket upgrades, cache
cleanup, download verification, and Renovate regex coverage in CI.

### Scheduled 31-Image Builds

`cedar-docker-build/.github/workflows/scheduled-image-builds.yml` builds all 31 Dockerfiles against
their real upstream bases every two days (and on `workflow_dispatch`):

1. Runs `bin/trivy_exceptions.py validate`, the repository unit tests, and
   `bin/report_base_digests.py`, writing the base-digest table to `$GITHUB_STEP_SUMMARY` and
   uploading `base-image-digests` (JSON + Markdown) for 90 days.
2. Builds all 31 images with `--no-cache` (the Java chain `cedar-java` -> `cedar-microservice` ->
   all 11 `cedar-server-*` + `cedar-admin-tool`, all 7 `cedar-infra-*`, all 7 `cedar-frontend-*`
   including runtime Angular/module checks, and the 3 remaining `cedar-admin-*` images).
3. Fails loudly with a per-image failure-attribution table mapping any failing image to its
   resolved base digest(s) and opens, updates, or closes one deduplicated GitHub issue titled
   `Scheduled 31-image Docker build failed`.

### Trivy Scanning, Vulnerability Exception Policy, SBOMs, Provenance, and Digest Signing

- **Structured exception registry (`cedar-docker-build/security/trivy-exceptions.json`).** Every
  vulnerability exception MUST declare four required fields — `id` (CVE or GHSA), named `owner`
  (no placeholders), plain `justification`, and `expires` (`YYYY-MM-DD` ISO date) — plus optional
  `images` scoping. Validate and render scoped `.trivyignore` files with:

  ```bash
  cd "$CEDAR_HOME/cedar-docker-build"
  python3 bin/trivy_exceptions.py validate
  python3 bin/trivy_exceptions.py render --image cedar-infra-mysql --output /tmp/.trivyignore
  ```

  Any malformed or expired entry fails both `trivy-scan.yml` and `build-train.yml`.
- **Repository security scans (`cedar-docker-build/.github/workflows/trivy-scan.yml`).** Validates
  `security/trivy-exceptions.json`, scans Dockerfiles for misconfigurations, generates CycloneDX
  JSON SBOMs (`os,library`) for all 31 images, uploads SARIF reports for all 31 images, and
  enforces a hard gate on fixable `CRITICAL` vulnerabilities without an active exception across all
  27 core images.
- **Train publication gates (`cedar-development/.github/workflows/build-train.yml`).** Inside
  `verify-docker-train` — after all 27 multi-arch image digests are verified and before
  `docker/current.json` advances — `ops/build/docker_supply_chain.py gate`:
  1. Validates `security/trivy-exceptions.json` from the captured `cedar-docker-build` commit.
  2. Generates CycloneDX JSON SBOMs (`os,library`) for all 27 images.
  3. Runs Trivy OS + application scans with image-scoped `.trivyignore` and blocks publication on
     any unwaived fixable `CRITICAL` finding.
  4. Emits an in-toto / SLSA v1.0 provenance statement (`provenance.json`) mapping every published
     `image@digest` to its train inputs, SBOM SHA-256s, and base-digest attribution report, attested
     via `actions/attest-build-provenance` and uploaded as `docker-supply-chain-evidence` (90 days).
- **Keyless Sigstore digest signing.** Before advancing `docker/current.json`,
  `ops/build/docker_supply_chain.py sign` signs all 27 verified `repository@digest` references using
  `cosign sign --yes` with GitHub Actions OIDC (`id-token: write`) and records
  `docker/signatures/<TRAIN_ID>.json`. Verify any published train image digest with:

  ```bash
  cosign verify \
    --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
    --certificate-identity-regexp "^https://github\\.com/metadatacenter/cedar-development/\\.github/workflows/build-train\\.yml@" \
    "nexus.bmir.stanford.edu/docker-cedar/cedar-server-resource@sha256:<DIGEST>"
  ```

## Platform, Versions, and Measured Resources

Machine-readable declarations live in `ops/build/docker-train.json` (validated alongside
`cedar-cli/org/metadatacenter/release_support/toolchain.json` in `ops/tests/test_docker_promotion.py`):

| Dimension | Supported / Measured Value |
| --- | --- |
| Supported container architectures | `linux/amd64`, `linux/arm64` (multi-arch OCI image indexes) |
| Minimum Docker Engine | `24.0.0+` with Compose v2 plugin |
| Docker Compose | `2.24.0+` minimum (`5.3.0+` known-good) |
| macOS Docker Desktop | `4.93.0+` (Linux VM kernel `7.0.14+` for MongoDB 8.0 compatibility) |
| 18-container backend transfer | `~7.4 GB` compressed |
| 18-container backend disk | `~19.1 GB` unpacked |
| 18-container backend memory (idle) | `~11.3 GiB` RAM |
| Recommended CI acceptance runner | `8 vCPU`, `32 GB RAM`, `300 GB SSD` |
| Recommended Docker Desktop VM RAM | `>= 32 GB` (when serving the local terminology store) |

## Release Promotion, Atomic Environment Updates, Rollback, and Retention

Transient `-dev.` build-train images are purged from Nexus seven days after upload. Release
promotion copies the exact verified manifests into a non-cleanup release repository without
rebuilding, records full provenance, switches environments atomically, supports deterministic
rollback, and enforces bounded retention that protects active environments.

Policy defaults live in `ops/build/docker-release-policy.json`, the byte-exact OCI Distribution v2
client in `ops/build/oci_registry.py`, the controller in `ops/build/docker_promotion.py`, and the
manual GitHub workflow in `.github/workflows/docker-promote.yml`:

1. **Promote a completed train to an immutable release tag (without rebuilding):**
   ```bash
   python3 ops/build/docker_promotion.py promote-release \
     --train 3.0.15-dev.20261229.0835 \
     --release 3.0.15 \
     --state "$STATE_DIR" \
     --compose-commit "<40-hex cedar-docker-deploy SHA>" \
     --routing-ref "release/3.0.15"
   ```
   Copies all 25 tested runtime manifests byte-for-byte (preserving multi-architecture OCI indexes,
   exact `sha256:` digests, and attached Cosign `.sig`/`.att`/`.sbom` artifacts) from the source
   train repository into `nexus.bmir.stanford.edu/docker-cedar-releases` under `<RELEASE>`, verifies
   every destination tag resolves to the exact recorded digest, and writes the immutable promotion
   manifest `docker/releases/<RELEASE>.json` (mapping source train, source commits, Compose/routing
   ref, SBOM/provenance/signature/acceptance evidence, and every pinned `@sha256:` digest).

2. **Promote through environments atomically (`development` -> `staging` -> `production`):**
   ```bash
   python3 ops/build/docker_promotion.py deploy-env \
     --env development --release 3.0.15 --state "$STATE_DIR" --env-dir "$ENV_DIR"
   python3 ops/build/docker_promotion.py deploy-env \
     --env staging --release 3.0.15 --state "$STATE_DIR" --env-dir "$ENV_DIR"
   python3 ops/build/docker_promotion.py deploy-env \
     --env production --release 3.0.15 --state "$STATE_DIR" --env-dir "$ENV_DIR"
   ```
   Enforces stage order (`staging` requires prior `development`, `production` requires prior
   `staging`), verifies all 25 release digests are present in the registry before modifying any
   file, and atomically writes `<ENV_DIR>/<env>/cedar-release.env` and
   `<ENV_DIR>/<env>/active-release.json` via same-directory temp file + `os.fsync` + `os.replace`,
   recording every transition in `<ENV_DIR>/<env>/history.jsonl`.

3. **Deterministic rollback:**
   ```bash
   python3 ops/build/docker_promotion.py rollback-env \
     --env production --state "$STATE_DIR" --env-dir "$ENV_DIR" \
     --reason "Revert regression in staging verification"
   ```
   Selects either an explicit `--to-release` or the immediately preceding verified release from the
   environment's history, re-verifies all 25 image digests in the registry, and atomically switches
   both `active-release.json` and `cedar-release.env` back to that release's pinned digests and
   paired Compose/routing configuration. (For upgrades that mutated on-disk store schemas, follow
   [On-Disk Format Upgrades and Rollback Plan](#on-disk-format-upgrades-and-rollback-plan) before
   reverting.)

4. **Bounded release retention (active-environment safe):**
   ```bash
   # Dry-run plan (default):
   python3 ops/build/docker_promotion.py prune-retention \
     --state "$STATE_DIR" --env-dir "$ENV_DIR" --keep 5 --output /tmp/retention-plan.json
   # Execute deletion of unreferenced manifests:
   python3 ops/build/docker_promotion.py prune-retention \
     --state "$STATE_DIR" --env-dir "$ENV_DIR" --keep 5 --execute
   ```
   Keeps the newest `N` releases (default `5`) **plus** unconditionally protects every release
   currently pinned by `development`, `staging`, or `production`, and never deletes any manifest
   digest still referenced by a retained or active release.

## Public Docker Hub Publishing and Anonymous-Pull Verification

Stable CEDAR releases are published to the public `metadatacenter` namespace on Docker Hub by
`ops/build/docker_hub_publish.py` and `.github/workflows/docker-hub-publish.yml`, governed by
`ops/build/docker-release-policy.json`:

- **Public image inventory policy:**
  - **Public (`25` runtime images):** all 7 `cedar-infra-*`, all 11 `cedar-server-*`, and all 7
    `cedar-frontend-*` images under `metadatacenter/<image>:<VERSION>` (and `:latest`).
  - **Private internal base images (not published to Docker Hub):** `cedar-java` and
    `cedar-microservice` remain build-time internal bases in private Nexus repositories.
  - **Optional administration images (excluded from public core release set):**
    `cedar-admin-kibana`, `cedar-admin-phpmyadmin`, `cedar-admin-redis-commander`, and
    `cedar-admin-tool` remain optional operator tools outside `:latest` gating.
- **Docker Hub retention policy:** Retain the newest `10` immutable releases on Docker Hub and
  never remove the release currently targeted by `:latest`.
- **Digest-preserving copy and strict `:latest` gating:**
  ```bash
  python3 ops/build/docker_hub_publish.py publish \
    --release 3.0.15 --state "$STATE_DIR" --output /tmp/docker-hub-receipt.json
  ```
  Copies all 25 runtime manifests byte-for-byte from the verified release repository (preserving
  multi-arch OCI indexes, exact `sha256:` digests, and attached Cosign artifacts), checks that
  complete release evidence (completion, supply-chain SBOM/provenance, and acceptance records) is
  present, and verifies every single one of the 25 versioned tags by digest. `:latest` moves
  **only** when 100% of versioned tags and release evidence pass verification; if even one image
  is missing, mismatched, or lacks evidence, publication fails hard and leaves `:latest` untouched.
- **Credential-free anonymous-pull smoke harness:**
  ```bash
  python3 ops/build/docker_hub_publish.py verify-anonymous-pull \
    --release 3.0.15 --state "$STATE_DIR" --tag latest \
    --compose-dir "$CEDAR_HOME/cedar-docker-deploy" \
    --smoke-containers cedar-infra-nginx,cedar-frontend-main \
    --output /tmp/anonymous-pull-report.json
  ```
  Runs with an isolated empty `DOCKER_CONFIG` directory (`{"auths": {}}`) and scrubbed registry
  credential environment variables, pulls all 25 advertised public images anonymously, verifies
  every image's `RepoDigests` matches the exact recorded release digest, validates Compose
  alignment across `cedar-infrastructure`, `cedar-microservices`, and `cedar-frontend`, and runs
  startup probes on the pulled containers.

### Picking a Coherent Public Release (Pull and Compose Examples)

Pin an explicit immutable release tag (recommended for production) or follow `:latest`:

```bash
export CEDAR_IMAGE_PREFIX=metadatacenter
export CEDAR_DOCKER_VERSION=3.0.15   # or: latest

# Pull a single image anonymously:
docker pull "${CEDAR_IMAGE_PREFIX}/cedar-infra-nginx:${CEDAR_DOCKER_VERSION}"

# Validate and start the matched Compose release:
cedarcli mode docker
cedarcli docker validate
cedarcli docker start all --pull missing
```

### Public Docker Hub Repository Descriptions

Render the full authoritative table from `ops/build/docker-release-policy.json` at any time with
`python3 ops/build/docker_hub_publish.py render-docs`:

| Repository | Description |
| --- | --- |
| `metadatacenter/cedar-infra-keycloak` | CEDAR Keycloak 26 identity and access management server with realm bootstrap and CEDAR listener. |
| `metadatacenter/cedar-infra-mongo` | CEDAR MongoDB 8.0 document store for templates, elements, fields, and metadata instances. |
| `metadatacenter/cedar-infra-mysql` | CEDAR MySQL 8.4 relational store for Keycloak, messaging, and audit logging schemas. |
| `metadatacenter/cedar-infra-neo4j` | CEDAR Neo4j 5.26 graph store for folders, permissions, groups, and user profiles. |
| `metadatacenter/cedar-infra-nginx` | CEDAR unprivileged TLS edge reverse proxy routing public APIs, Keycloak, and frontends. |
| `metadatacenter/cedar-infra-opensearch` | CEDAR OpenSearch 2.19 search index serving metadata discovery and faceted queries. |
| `metadatacenter/cedar-infra-redis-persistent` | CEDAR Redis 7.2 persistent store for background queues, caches, and counters. |
| `metadatacenter/cedar-server-artifact` | CEDAR Artifact microservice (internal-only) validating and persisting metadata artifacts. |
| `metadatacenter/cedar-server-bridge` | CEDAR Bridge microservice integrating external repositories and data-citation workflows. |
| `metadatacenter/cedar-server-group` | CEDAR Group microservice managing user groups and membership permissions. |
| `metadatacenter/cedar-server-messaging` | CEDAR Messaging microservice storing and serving user notifications and announcements. |
| `metadatacenter/cedar-server-monitor` | CEDAR Monitor microservice serving system health and operational metrics. |
| `metadatacenter/cedar-server-openview` | CEDAR OpenView microservice serving anonymous read-only access to open artifacts. |
| `metadatacenter/cedar-server-repo` | CEDAR Repo microservice supporting external repository submission pipelines. |
| `metadatacenter/cedar-server-resource` | CEDAR Resource microservice orchestrating folders, ACLs, sharing, and search indexing. |
| `metadatacenter/cedar-server-terminology` | CEDAR Terminology microservice providing ontology lookup, hierarchy, and value constraints. |
| `metadatacenter/cedar-server-user` | CEDAR User microservice managing CEDAR user profiles, API keys, and home folders. |
| `metadatacenter/cedar-server-worker` | CEDAR Worker microservice executing asynchronous indexing and background jobs. |
| `metadatacenter/cedar-frontend-content` | CEDAR Content Distribution web application for static documentation and shared assets. |
| `metadatacenter/cedar-frontend-main` | CEDAR legacy Template Editor web application served by unprivileged nginx. |
| `metadatacenter/cedar-frontend-monitoring` | CEDAR Monitoring Angular web application for administrators and read-only viewers. |
| `metadatacenter/cedar-frontend-bridging` | CEDAR Bridging Angular web application for external repository workflows. |
| `metadatacenter/cedar-frontend-openview` | CEDAR OpenView Angular web application for anonymous read-only artifact viewing. |
| `metadatacenter/cedar-frontend-workspace` | CEDAR Workspace web application for browsing, sharing, and managing metadata resources. |
| `metadatacenter/cedar-frontend-template-designer` | CEDAR Template Designer web application hosting the embeddable template and value-constraint designers. |

## Known Limitations

- Current build trains publish multi-architecture (`linux/amd64` and `linux/arm64`) OCI image
  indexes; older single-architecture trains remain `linux/amd64`-only and fall back to emulation on
  Apple Silicon.
- An interactive frontend image build uses compatibility package pins and does not reconstruct the
  verified npm graph of a published train. Use published images for exact reproduction or `--local`
  for an explicitly local experiment.
- Artifact is intentionally private to `cedarnet`; host-only test runners cannot exercise its
  cross-store contract directly.

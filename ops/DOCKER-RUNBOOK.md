# CEDAR Docker Runbook

This is the operating guide for CEDAR's Docker deployment: seven infrastructure containers,
eleven Java microservices, and seven frontend containers. Those 25 containers form the complete
all-Docker runtime. The 18-container backend can also run with seven native frontend development
servers as a supported hybrid. Four admin-tool containers are optional and excluded from both core
counts.

Native operation is covered in [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md). Remaining Docker
delivery work is tracked in
[DOCKER-ROADMAP.md](./DOCKER-ROADMAP.md).

## Find the Procedure

| Task | Start here |
| --- | --- |
| Prepare the host and change topology | [Prerequisites](#prerequisites), [VM sizing](#sizing-dockers-virtual-machine), [mode configuration](#configure-the-deployment-mode) |
| Obtain images and initialize data | [Images](#build-or-obtain-the-images), [one-time setup](#one-time-docker-setup) |
| Start and verify | [Startup](#start-the-docker-deployment), [health](#health-gate), [REST](#rest-acceptance-gate), [browser acceptance](#browser-acceptance-gate) |
| Use native frontend development servers | [Supported hybrid mode](#optional-hybrid-native-frontends-through-docker-nginx) |
| Rotate authentication keys | [Keycloak signing keys](#keycloak-signing-keys) |
| Stop, restart or migrate stored data | [Lifecycle and data retention](#stop-restart-and-preserve-data), [MongoDB migration](#moving-a-mongodb-50-volume-to-80) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

<a id="current-verdict"></a>

## Supported Deployments

Local Docker and hybrid deployments support completed immutable trains and explicit builds from
checked-out source. Use the health, REST and browser gates in this guide to verify each deployment;
a prior successful run does not establish the current deployment's readiness.

`CEDAR_IMAGE_PREFIX` selects the 25 runtime images. `CEDAR_BASE_IMAGE_PREFIX` selects the two
Java base images and defaults to the runtime prefix. Published trains verify all 27 images before
advancing the deployable pointer.

## What Runs

| Tier | Containers | Host ports |
| --- | ---: | --- |
| Infrastructure | 7 | 80/443, 3306, 6379, 7474/7687, 8080/8443, 9200, 27017 |
| Microservices | 11 | 9002-9015; Artifact's 9001 is intentionally internal only |
| Frontends (`docker` mode) | 7 | 4200-4202, 4220, 4240, 4300, 4340 |
| Frontends (alternative hybrid mode) | 0 containers / 7 macOS processes | Same seven ports |
| Admin tools (optional) | 4 | Environment-configured admin ports |

The two estates use different storage. Docker uses named volumes; the native stack uses its own
Homebrew/local data. `docker compose down` retains named volumes and therefore retains Docker data.

## Prerequisites

- Docker Engine with Compose v2; Compose 5.3 or newer is the known-good version.
- On macOS, Docker Desktop 4.93.0 or later. Its virtual machine runs Linux 7.0.14, and the MongoDB
  image refuses to start on a kernel between 6.19.0 and 7.0.13. Check the kernel with
  `docker run --rm alpine uname -r`.
- For a normal published-image deployment: `cedar-cli`, `cedar-development`,
  `cedar-docker-build`, and `cedar-docker-deploy`. After installing the CLI,
  `cedarcli git clone docker` retrieves the latter three.
- The complete Java source tree only when building microservice images from checked-out source.
  Hybrid mode additionally needs all seven frontend source repositories and their native Node
  toolchains.
- `$CEDAR_HOME/set-env-external.sh` and `set-env-internal.sh` configured for the installation.
- A JDK 17 only when compiling Java; pulling and running a published train does not require it.
- The certificate identity and CA password values in `set-env-internal.sh` configured for the
  installation. First-time setup creates a local CA and leaves under `$CEDAR_HOME/CEDAR_CA` when
  they are absent; it reuses complete custom certificate pairs and refuses partial state.
- At least 32 GB of memory allocated to Docker's virtual machine wherever the terminology server
  reads a local store. The reason, and what too small an allocation looks like from the outside,
  are in [Sizing Docker's Virtual Machine](#sizing-dockers-virtual-machine).

The Docker backend and native backend cannot run together: they claim the same infrastructure and
9xxx ports. Native and containerized frontends likewise cannot share their seven frontend ports.
The supported hybrid is deliberate: Docker owns the backend and public nginx while the seven native
frontend servers replace the seven frontend containers.

Begin by asking the CLI which topology currently owns the machine:

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli mode
```

If it reports `native`, stop that stack and clear the selection:

```bash
cedarcli native stop all
cedarcli mode --clear
```

If it reports `hybrid`, stop both owned surfaces before clearing:

```bash
cedarcli native stop frontends
cedarcli docker stop all
cedarcli mode --clear
```

If it reports `docker`, run `cedarcli docker stop all` and then `cedarcli mode --clear`. If no mode
is set, there is nothing to clear. After the selected deployment is stopped, verify that the ports
are actually free:

```bash
# The expected result is no listeners. Stop any remaining service from its owning terminal or
# process controller; do not use a broad `pkill java`, which can kill unrelated JVMs.
lsof -nP -iTCP -sTCP:LISTEN | grep -E ':(80|443|3306|6379|7474|7687|8080|8443|9200|9300|27017|90[0-9][0-9])\b'
```

## Sizing Docker's Virtual Machine

Allocate at least 32 GB to Docker Desktop when serving the local terminology store. In the
2026-08-25 measurement, 29 containers used about 13 GB resident and a 16 GB VM had about 1.4 GB
available. Searching an 8.2 GB index for `ce` took 5.8–77 seconds at 16 GB, versus 4.95–5.06 seconds
over six runs at 32 GB with the same image and data.

The extra memory does not cache the index. A bind mount delivers the store, and virtiofs serves it
from the host's page cache rather than the guest's, so reading all 8.2 GB inside a container leaves
the guest's `buff/cache` where it was. The allocation relieves the container processes instead.

Check VM memory when query latency varies sharply:

```bash
docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -u -n -i free -m
```

Low available memory or swapping warrants checking the allocation against the measured baseline.
Changing Docker Desktop's resource settings restarts the daemon and stops the containers.

Start them again in place rather than through `cedarcli docker start all` whenever a container is
pinned to an image the aggregate start would not choose. That command recreates each container from
Compose, and Compose resolves every image afresh from the configured registry and namespace, so a
locally built image pinned into one service is lost.

```bash
docker start infra-mongo infra-mysql infra-neo4j infra-opensearch infra-redis-persistent \
             infra-keycloak
docker start server-artifact server-repo server-terminology server-user server-resource \
             server-group server-worker server-messaging server-openview \
             server-monitor server-bridge
docker start frontend-main frontend-workspace frontend-template-designer frontend-openview \
             frontend-content frontend-monitoring frontend-bridging infra-nginx
```

Each stage needs the one before it healthy.

## Configure the Deployment Mode

`cedarcli mode` selects one persistent topology before any native or Docker operation is allowed.
It starts nothing. It loads and validates the required profile internally, validates all four
Compose projects for `docker` and `hybrid`, pins Java 17 for native commands, and records the choice
in `$CEDAR_HOME/.cedar/mode.json`. Subsequent commands work from a bare shell; cedarcli supplies the
selected profile to its own child processes rather than changing the calling shell.

The three choices are `native`, `hybrid`, and `docker`. A second selection is rejected. To switch,
stop the selected deployment, run `cedarcli mode --clear`, then configure the new mode. Native mode
rejects every Docker command; Docker mode rejects every native command. Hybrid permits Docker
backend operations and native frontend operations, while rejecting the opposite combinations. The
CLI also reconciles that choice with the runtime: native commands are refused while a recorded or
running CEDAR Compose project exists; Docker starts are refused while verified native applications
or host infrastructure listeners are still running; and hybrid Docker starts allow native frontend
processes but reject native backend processes and leftover Docker frontend containers. Stop commands
on an allowed surface remain available when the selected mode and runtime disagree. In particular,
hybrid permits Docker frontend stops even though it refuses Docker frontend starts, so a stale
frontend project can be removed without changing modes first.

Native and hybrid selections must name the native environment explicitly:

```bash
cedarcli mode native --profile develop   # workstation
cedarcli mode native --profile server    # staging or production host
cedarcli mode hybrid --profile develop   # workstation hybrid stack
cedarcli mode docker                     # no native profile
```

There is no default profile: `cedarcli mode native` or `cedarcli mode hybrid` without
`--profile develop|server` fails without recording a mode. `develop` selects local frontend builds
and the workstation-only TLS allowance for `.orgx`; `server` selects served frontend payloads,
requires certificate verification, and rejects placeholder server secrets. The option chooses the
environment that later native child processes receive; it does not start anything. By contrast,
`cedarcli mode` with no mode argument only reports the recorded mode and profile.

Mode clearing checks the components owned by the selected topology. In native mode, stop the native
applications and infrastructure. In hybrid mode, stop the native frontends and Docker deployment.
In Docker mode, stop the Docker deployment. The CLI refuses to discard the mode while those
components remain because doing so would remove the normal command path used to stop them. If the
optional admin project is running, stop it separately with `cedarcli docker stop admin`; the core
aggregate deliberately does not include it.

Keep Docker running until `cedarcli docker stop all` completes. If Docker was deliberately shut down
first, Compose cannot confirm or perform teardown. In that recovery case only, use `cedarcli mode
--clear --force` to discard the inactive Docker deployment record. It does not stop containers and
is refused when the daemon reports any running CEDAR Compose project.

### Select the Image Registries and Namespaces

The default image prefix is `metadatacenter`. To build and run images in another registry, set the
runtime repository prefix before configuring `docker` or `hybrid`. The mode record retains both
prefixes for later bare-shell commands. Set the internal prefix only when the two Java bases live
elsewhere:

```bash
export CEDAR_IMAGE_PREFIX=<registry-host>:<port>/<namespace>
export CEDAR_BASE_IMAGE_PREFIX=<registry-host>:<port>/<internal-namespace>
```

Use Docker image syntax, not a URL: omit `https://`, an image tag, and a trailing slash. For a
private registry, run `docker login <registry-host>:<port>` first. The runtime prefix controls
Compose pulls and starts. The base prefix controls `FROM` resolution and the tags assigned to
`cedar-java` and `cedar-microservice`. `cedarcli docker remove images` covers both. Changing either
after a build selects a different image set.

The CEDAR Nexus publication uses HTTPS path routing:

```bash
export CEDAR_IMAGE_PREFIX=nexus.bmir.stanford.edu/docker-cedar
export CEDAR_BASE_IMAGE_PREFIX=nexus.bmir.stanford.edu/docker-cedar-internal
```

After setting any installation-specific values, configure the topology. For the complete container
deployment:

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli mode docker
```

## Validate Configuration

```bash
cedarcli docker validate
```

This validates all four Compose projects. Infrastructure, microservices, and frontend must be `OK`
for the complete all-Docker runtime. Admin must also parse cleanly even though starting that stack
is optional.

## Build or Obtain the Images

There are two supported build paths today. Train creation, state, and recovery are described in
[BUILD-RUNBOOK.md](./BUILD-RUNBOOK.md).

Image builds do not require a selected deployment mode: they consume the Docker manifest and their
explicit registry/train inputs without reading a runtime profile. Commands that manage or inspect a
deployment remain gated by the configured `docker` or `hybrid` mode.

Use [Create a Train](BUILD-RUNBOOK.md#create-a-train) to publish new images and
[Resume a Failed Train](BUILD-RUNBOOK.md#resume-a-failed-train) for recovery. After exact-source
capture and preflight, Maven and the npm chain run independently; Docker waits for both to complete.
Only successful image pull-back verification advances `docker/current.json`. Maven completion
alone is not a deployable Docker train.

### Completed Build Train: Normal Published-Artifact Build

An ordinary Docker build reads the completed Maven-train pointer recorded by `cedar-development`.
The infrastructure and Java images receive that train's version as their image tag, and the Java
images download that exact immutable Maven version from `cedar-maven-dev`:

```bash
cedarcli docker build infra
cedarcli docker build microservices
```

Do not use an interactive frontend build to claim reproduction of the frontend portion of a
published train. The central workflow injects the train's verified npm graph and embedded frontend
manifest; a normal shell build instead uses the compatibility package pins in the checked-out
Docker manifest. Pull the published images for an exact train, or use the explicit local path below
for development work.

Select a particular completed train instead of the current pointer when reproducing it:

```bash
cedarcli docker build microservices --train <TRAIN_ID>
```

### Checked-Out Java Source: Explicit Local Build

The Java build installs the parent,
shared libraries, server reactor, and clients in dependency order, running the unit
and embedded integration suites by default. Use `--skip-tests` explicitly only for a previously
verified compile/install loop; the REST gate below remains the deployment acceptance test. `--local`
then stages each newly built fat JAR into its server image and clears the staged file after the
build.

```bash
cedarcli build java
cedarcli docker build infra --local
cedarcli docker build microservices --local
cedarcli docker build frontends --local
```

The local path keeps the development version declared by the Docker build manifest. It does not
claim to reproduce a published train. Both paths tag images locally under `CEDAR_IMAGE_PREFIX`; do
not assume that a local tag means the image was published.

`cedarcli docker build` is the only supported builder: it builds required CEDAR base images
first and supplies the locked versions from `cedar-docker-build/bin/cedar-images-base.sh`.
Compose has no `build:` entries. Infrastructure Dockerfiles intentionally have no version defaults;
`ops/checks/check_version_pairing.py` checks server/client compatibility.

An image whose build fails on a download outside CEDAR is built again, twice at most, after a
pause of one minute and then three. Such a failure is Maven Central or another download host
answering 429 or 5xx, a Maven file failing its checksum, or a registry limiting pulls. Docker
reuses the layers that finished, so another attempt repeats only the failed step. Any other
failure ends the build at once, as does CEDAR's Nexus answering 429 or 500, because those
answers mean its daily request budget is spent. Server images reach Maven Central through
Nexus's proxy of it, so a failure at Central reaches them as Nexus's answer, and only a 502, 503
or 504 from the proxy is built again. The same retry applies to the train's image jobs, which run
this command.

For one server, build it before staging its image:

```bash
cd "$CEDAR_HOME/cedar-artifact-server"
cedarcli build this --wd "$PWD"
cedarcli docker build artifact-server --local
```

After changing a shared library, clean-build consuming servers before staging: Maven can otherwise
re-shade a cached assembly containing old dependency classes even when the JAR timestamp is new.
Image targets use the repository name without `cedar-`; groups include `infra`, `microservices`,
`frontends` and `admin`.

### Frontend Images

All seven frontend images are part of the normal build group. A published train derives an
immutable package version from each captured frontend commit, verifies the corresponding Nexus
tarball, and passes those exact versions into the image build. Each frontend image contains
`/usr/local/share/cedar-build-manifest.json`, which records the train, source-manifest digest, npm
plan digest, package commits, integrity values, and tarball hashes. Publication verifies the file
and its digest label after pushing and pulling the image. During a train build, the Dockerfile also
requires its downloaded application tarball to match the recorded SHA-256 before extracting it.
Main, Workspace, and Template Designer then use `npm ci` with the shrinkwrap vendored into the
published package; OpenView extracts its verified CEE tarball directly. Thus a
rebuild does not re-resolve transitive package versions. The local `--local` compatibility path may
still consume an older package without a shrinkwrap, but it is explicitly not a reproducible train.

Each image also carries its exact application source commit. The Main, Workspace, and Designer
entrypoints pass that identity into Gulp, so RequireJS module URLs change with the source even when
the Maven-style application version does not. Modern Angular production bundles use content-hashed
filenames. Private nginx never stores entry/config responses, marks only content-hashed JavaScript
and CSS immutable, and makes stable fallback assets revalidate.

`cedar-docker-build/bin/cedar-images-base.sh` retains exact package pins as compatibility defaults
for a local shell build. They are not the source of truth for a published train, and neither path
uses a moving npm snapshot or dist-tag. A release rewrites them from the train it consumes, so on
`develop` they name that train's packages and on a release tag they name the released frontends and
the public CEE. `CEDAR_NPM_REGISTRY` names the registry the frontend images download from. It is
`npm-cedar` on `develop` and `npm-cedar-releases` on a release tag, because Nexus removes a package
from `npm-cedar` within thirty days and never removes one from `npm-cedar-releases`.

The full core build inventory is 27 images: seven infrastructure images, two Java bases, eleven
microservices, and seven frontends. `cedarcli docker build all` additionally builds the four
optional admin images, for 31 total.

The train's final verification job also starts a fresh stack on a GitHub-hosted runner and
requires both real modern page/component acceptance with local APIs and SSO and all four
whole-stack smoke tiers (REST, browser, split and search) before publishing completion. A failed
tier or a report that does not match the verified images prevents completion and pointer advancement. See
[build-train acceptance](BUILD-RUNBOOK.md) for coverage and retained evidence. Empty-volume
bootstrap uses the resource image's own admin-tool JAR; Template Designer verifies and configures
its frozen payload without rebuilding it. OpenView, Monitoring and Bridging configure their single
reachable compiled `cedarDomain` setting from `CEDAR_HOST` at startup, including imported chunks.
Missing/ambiguous settings and invalid hostname suffixes stop startup. Repeated configuration is
idempotent, and returning to the production domain restores the original packaged bytes. The six
modern frontend nginx configurations explicitly serve `.mjs` as JavaScript and return 404 for a
missing module; the base image's default MIME table only covers `.js`. Image CI and the train's
acceptance gate check the real HTTP headers and unchanged response bytes, including the existing
JavaScript, CSS and HTML types. This covers Designer's host module and deferred component modules
without changing the packaged UI.

## One-Time Docker Setup

Run this before the first deployment, or after intentionally recreating the CEDAR network and
certificate volumes. It creates `cedarnet` at `192.168.17.0/24`, creates a local CA and any missing
leaf certificate pairs without rotating existing complete pairs, then populates the two external
certificate volumes from that local material. It does not fall back to private keys bundled in
`cedar-docker-deploy`.
It removes an existing `cedarnet` while recreating it, so do not run it under a live CEDAR stack.

```bash
cedarcli docker setup one-time-setup
```

For repair work, the same `docker setup` group exposes the three constituent operations as
`create-network`, `create-certificates-volume`, and `copy-certificates`. The aggregate command is
the normal first-deployment path.

Confirm the network and certificate volumes exist:

```bash
docker network inspect cedarnet >/dev/null
docker volume inspect cedar_cert cedar_ca >/dev/null
```

## Start the Docker Deployment

The configured `docker` mode runs all 25 core containers. Configured `hybrid` mode runs the
18-container backend and routes Docker nginx to the seven frontend development servers on the host.

```bash
cedarcli docker start all --pull never
```

Start resolves the current completed Docker train, which can lag the Maven pointer while images are
still building. Use `--train <TRAIN_ID>` to select an exact Docker-complete train. When the images came
from `docker build --local`, add `--local` to start so Compose selects the development tag instead.
Except for the explicitly retained [hosted performance baseline](FRONTEND-RUNBOOK.md#hosted-full-stack-measurements),
Nexus removes a train's images from both Docker repositories seven days after upload, because every
tag carries the train ID. An older train starts only on a machine that already holds its images.

`--pull never` uses the images already present on the machine and fails if one is absent. This is
the safe choice for locally built development images. Use `--pull missing` to fetch only absent
images, or `--pull always` when the deployment must refresh every image from its configured
registry. Use the separate `admin` target for optional administration containers. Use
`--timeout SECONDS` to change the ten-minute readiness deadline.

For a published train, every pull policy is followed by the same fail-closed gate: the CLI loads
`docker/completed/<TRAIN_ID>.json` and compares each selected tag's `RepoDigests` with the verified
digest in that record. Compose is then forced to `--pull never` so it cannot re-resolve a tag
between verification and start. This also makes resume safe: a pre-existing tag is reused only
when its registry digest matches the completion record.

The eleven Java services run as the fixed non-root identity `10001:10001`. Before starting that
stack, the CLI prepares the log, Resource state, and Terminology cache named volumes once and marks
each migrated volume with `.cedar-owner-10001`. This makes volumes created by older root-running
images safe to reuse without deleting their data. The brief ownership container runs as root with
`--pull=never` from an already selected microservice image (Artifact for aggregate starts); the
service containers themselves remain non-root. The shared CA stays read-only, and each service
imports it into its own user-writable
truststore.

The Java runtime images also carry no build tooling: each server's jar is fetched with Maven in a
build stage the served image never keeps, so neither Maven nor the JDK its package drags in exists
at runtime. The seven frontend containers run nginx as the image's own unprivileged `nginx` user —
every vhost listens on a high port, the start-time writes (the gulp build, the `index.html` host
rewrite) stay inside the app home the image hands that user, and the pid file lives in `/tmp`. The
`log_frontend_*` named volumes predate this and receive no writes; nginx logs go to the container's
stdout. The one nginx still running as root is `infra-nginx`, the TLS edge — converting it moves
its listeners off 80/443 and remaps Compose ports, tracked in
[DOCKER-ROADMAP.md](./DOCKER-ROADMAP.md).

The command validates all Compose projects, checks the Docker daemon, `cedarnet`, certificate
volumes, and published ports, and then starts infrastructure, microservices, and frontends when
selected by the configured mode. It waits after each stage. A timeout names the unhealthy services
and prints at most 100 recent log lines for each. Finally, it verifies that a backend container can
reach Keycloak's signing configuration and checks the public frontend routes in `docker` and
`hybrid` modes. The aggregate deliberately excludes the optional admin project.

Individual stack commands remain available for troubleshooting. Published-train starts retain the
same digest and volume-ownership gates. They preserve the recorded mode when recreating nginx, but
they do not perform the aggregate preflight or readiness sequence.

## Health Gate

The Docker-aware status command reads the configured CEDAR mode, checks the appropriate Compose
inventory and acceptance probes, and exits nonzero when a required container or route is not ready.
It also reports the completed image train recorded by the last successful aggregate Docker start.
`cedarcli native status` is rejected in hybrid and Docker modes because its host-port inventory
would report false backend failures.

```bash
cedarcli docker status
```

A microservice container reads healthy when the dependencies it holds answer, not merely when its
process is alive: every one of the eleven probes Neo4j, and each adds Mongo, MySQL, OpenSearch or
its own Redis queue where it owns one. The `depends_on` edges in the microservice stack order the
start and do not wait on health, so an unreachable database marks one container unhealthy instead of
preventing the containers behind it from starting at all. Staged readiness belongs to
`cedarcli docker start`, which brings up infrastructure, microservices and frontends in turn and
waits between them. What each server probes, and why a dependency is gating rather than reported, is
in [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md).

The command renders one compact table grouped by infrastructure, microservices, and (in full Docker
mode) frontends. Each row shows Compose health, whether the running image matches the configured
image set, published or internal ports, and the container restart count. `MISMATCH` is the Docker
equivalent of a native `STALE` binary: a healthy container is still rejected when its configured
image reference does not match the selected train or local development tag. The summary records
container readiness, acceptance-probe readiness, and the image set in one line; failures are named
below the table instead of being buried in a wide free-form detail column.

Do not use `cedarcli native status` as a container health check. If that lower-level native
controller is run directly, it labels container-owned rows `docker` in both PID and HEALTH, labels
Artifact's unexposed port `internal`, and points back to `cedarcli docker status`. Those labels say
which runtime owns the service; only the Docker-aware command reads Compose health and acceptance
probes.

## Keycloak Signing Keys

The development realm seed contains realm settings and test accounts, but no signing, encryption,
HMAC, or AES key provider material. Keycloak generates a unique set of providers when it imports the
realm for the first time. Keep exported provider material out of both the Keycloak image source and
the native `os-mirror` copy; repository tests reject it in both locations.

Rebuilding the image does not rotate an existing realm because Keycloak stores its providers in
MySQL. That matters beyond copied databases: the seed shipped before 2026-08-26 carried its RSA
signing key, HMAC secret and AES secret in public git history, so **every realm that ever imported
that seed — production, staging, and long-lived local stacks alike — is running on publicly known
keys until its providers are rotated**, and a token such a realm verifies proves nothing. In each
affected realm, create fresh providers, remove the imported ones, and only then treat the
installation as trusted. Rotating providers invalidates tokens signed with the previous key, so
users must sign in again. The strip alone is not the fix; the keys remain recoverable from
history.

Admin tools are optional and managed separately from the aggregate deployment:

```bash
cedarcli docker build admin --train <TRAIN_ID>
cedarcli docker start admin --train <TRAIN_ID> --pull never --detach
cedarcli docker stop admin
```

The four admin images are outside the verified 27-image Docker-train pointer. Build them explicitly
for the train used by the deployment before starting them.

For a hybrid deployment, there must be exactly 18 running backend containers and every one must
report `healthy`:

```bash
docker ps \
  --filter name=infra- \
  --filter name=server- \
  --format '{{.Names}}\t{{.Status}}' | sort
```

Useful failure inspection:

```bash
cd $CEDAR_HOME/cedar-docker-deploy/cedar-infrastructure
docker compose ps
docker compose logs --tail 200 <service>

cd $CEDAR_HOME/cedar-docker-deploy/cedar-microservices
docker compose ps
docker compose logs --tail 200 <service>
```

Treat `healthy` as a readiness check, not the deployment acceptance test. It does not prove that a
valid token can be verified or that a Resource write reaches MongoDB, Neo4j, Redis, and OpenSearch.

## Optional Hybrid: Native Frontends Through Docker nginx

Docker nginx sets `proxy_read_timeout` and `proxy_send_timeout` to 180 seconds; the default
60-second timeout can return 504 while a slower upstream is still working.

The currently proven interactive development topology keeps the full backend and nginx in Docker,
but runs all frontend development servers directly from their source checkouts on macOS. This does
not copy HTML, JavaScript, CSS, fonts, or images into the nginx container. Docker nginx terminates
TLS and streams each frontend response from a native server through `host.docker.internal`.

For example, a Workspace page load follows this path:

```text
browser: https://workspace.metadatacenter.orgx/
  -> /etc/hosts: 127.0.0.1
  -> Docker's published port 443
  -> infra-nginx workspace virtual host
  -> http://host.docker.internal:4201
  -> native Node static server rooted at $CEDAR_HOME/cedar-workspace/app
  -> app/index.html, followed by the scripts, styles, fonts, and images under app/
```

After the browser loads the frontend, API calls use API hostnames such as
`resource.metadatacenter.orgx`. Docker nginx routes those requests inward over `cedarnet` to the
Java containers. The same nginx container therefore proxies frontend assets outward to macOS and
API traffic inward to Docker.

Each frontend has its own Node.js process; there is no shared frontend server:

| Public hostname | Controller name | Native source root | Development server | Port |
| --- | --- | --- | --- | ---: |
| `cedar.metadatacenter.orgx` | `frontend` | `cedar-template-editor/app` | Gulp / gulp-connect | 4200 |
| `workspace.metadatacenter.orgx` | `workspace` | `cedar-workspace/app` | Node static server | 4201 |
| `designer.metadatacenter.orgx` | `designer` | `cedar-template-designer/app` | Node static server | 4202 |
| `openview.metadatacenter.orgx` | `ui-openview` | `cedar-openview/cedar-openview-src` | Angular CLI / `ng serve` | 4220 |
| `content.metadatacenter.orgx` | `ui-content` | `cedar-content-distribution` | Angular CLI / `ng serve` | 4240 |
| `monitoring.metadatacenter.orgx` | `ui-monitoring` | `cedar-monitoring/cedar-monitoring-src` | Angular CLI / `ng serve` | 4300 |
| `bridging.metadatacenter.orgx` | `ui-bridging` | `cedar-bridging/cedar-bridging-src` | Angular CLI / `ng serve` | 4340 |

The three Gulp applications are legacy AngularJS applications. The four `ui-*` applications use
Angular CLI. Both kinds are Node.js processes; the difference is their historical build toolchain.

Configure hybrid once, then start only the seven native frontends. Cedarcli loads the native profile,
binds the frontend servers to `0.0.0.0`, and supplies the absolute Workspace and Designer URLs to
those child processes. Backend-native targets are rejected in this mode.

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli mode hybrid --profile develop
cedarcli native start frontends
```

Start the Docker backend under the same configured mode. The CLI stops any Docker
frontend project, points all seven nginx upstreams at `host.docker.internal`, recreates affected
containers, and waits for the backend and public frontend routes. Docker-frontend targets are
rejected in hybrid mode.

```bash
cedarcli docker start all --pull never
```

To switch from a running Docker deployment, stop it, clear `docker` mode, configure `hybrid`, then
start the native frontends and Docker backend as above. An individual infrastructure restart keeps
the configured hybrid upstreams instead of silently reverting nginx to container addresses.

Verify the public shells, Keycloak origins, navigation origins, and REST CORS:

```bash
for host in cedar workspace designer openview content monitoring bridging; do
  curl -sk -o /dev/null -w "$host %{http_code}\n" "https://${host}.metadatacenter.orgx/"
done

cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:split:hostnames:keycloak
npm run smoke:split:hostnames
```

Expected: all seven hostnames return 200, both split smoke commands pass, and all 18 backend
containers remain healthy.

Stop only the native frontends without touching the Docker backend:

```bash
cedarcli native stop frontends
```

Three frontend deployment modes remain distinct:

| Mode | Where frontend code is served | How it is started |
| --- | --- | --- |
| Hybrid | Seven native development-server processes | `cedarcli mode hybrid --profile develop`, then native frontends and `cedarcli docker start all` |
| All-Docker frontends | Seven containers on `cedarnet` | `cedarcli mode docker`, then `cedarcli docker start all` |
| Native-only stack | Seven native development servers | `cedarcli mode native --profile develop`, then `cedarcli native start all` |

Do not run native and containerized frontends on the same published ports. The normal frontend
Compose stack now contains Template Editor, Workspace, Designer, OpenView, Content, Monitoring, and
Bridging. Each application has its own image and private nginx; infrastructure nginx remains the
single public TLS and routing layer.

### All-Docker Frontend Deployment

The frontend source repositories remain Docker-agnostic. All Dockerfiles, entrypoints, and private
nginx configurations are in `cedar-docker-build`; Compose topology is in `cedar-docker-deploy`.
For package identity, manifests and caching, see [Frontend Images](#frontend-images).
Use a completed published train for a reproducible deployment; the
[build runbook](BUILD-RUNBOOK.md#create-a-train) owns publication and its source requirements.

Stop the hybrid deployment, clear its mode, and configure Docker mode. The aggregate
command starts the frontend containers and restores nginx's container upstreams as part of the same
operation:

```bash
export CEDAR_HOME=$HOME/CEDAR
cedarcli native stop frontends
cedarcli docker stop all
cedarcli mode --clear
cedarcli mode docker
cedarcli docker start all --pull missing
```

The mode switch removes captured `host.docker.internal` upstream values before checking all seven
frontend containers and public routes. Run the browser acceptance gate after switching.

For a one-off image experiment using the compatibility package pins in the checked-out Docker
manifest, use the explicit local path:

```bash
cedarcli docker build frontends --local
cedarcli docker start all --local --pull never
```

A local build is useful for development but is not a completed train and must not be promoted as
one.

```bash
docker exec infra-nginx nginx -T 2>/dev/null | grep -A1 'upstream cedar-frontend'
docker ps --filter 'name=frontend-' --format '{{.Names}}\t{{.Status}}'
for host in cedar workspace designer openview content monitoring bridging; do
  curl -sk -o /dev/null -w "$host %{http_code}\n" \
    "https://${host}.metadatacenter.orgx/"
done
```

To return to hybrid, stop the Docker deployment, clear and reconfigure the mode, then start the
seven native frontends and the Docker aggregate. Backend data volumes are untouched by either mode
switch. The concise Compose routing contract is also in
`cedar-docker-deploy/cedar-frontend/README.md`.

## Legacy Diagnostic Split: Native Servers Against Containerized Infrastructure

This older diagnostic arrangement puts selected data stores in containers while the JVMs remain
native. It is not one of the three CLI modes and is not a supported aggregate deployment. The
procedures below use direct Homebrew, Docker, and maintenance commands intentionally; do not infer
that `native` or `hybrid` mode owns this mixed runtime.

`set-env-generic.sh` derives every infrastructure host from `CEDAR_NET_GATEWAY`, the native profile
sets it to `127.0.0.1`, and the containers publish the selected stores on the same host ports the
servers already read.

**Redis.** Swap it with the native stack running, from a second shell — the stack needs
the Docker profile for the container's pinned address, and the servers keep running under the
native one:

```bash
brew services stop redis                      # frees 6379
export CEDAR_HOME=$HOME/CEDAR
source $CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh
cd $CEDAR_HOME/cedar-docker-deploy/cedar-infrastructure
docker compose up -d redis-persistent
```

To go back, `docker stop infra-redis-persistent && brew services start redis`. `brew services stop`
unloads the launch agent, and the container carries `restart: unless-stopped`, so after the swap
Redis returns on reboot as a container rather than as a Homebrew service.

**Expect about ten seconds of queue errors, then silence.** The servers that poll Redis, such as the
messaging server through its pool validation, log the outage. Each recovers on its own retry
interval once the container answers. No restart is needed, and a server that is still logging Redis
failures a minute later is a real problem rather than the swap.

Verify with `cd "$CEDAR_HOME/cedar-development/ops/e2e" && npm run smoke`, then `redis-cli -p 6379 info stats`. The smoke run drives
a few thousand commands through the store, so a counter still near zero means the servers are
talking to something else. `redis-cli -p 6379 info server` should report `redis_version:7.2.7`.

**OpenSearch.** Use 2.19.1, the version already running natively. Same shape:

```bash
brew services stop opensearch                 # frees 9200
docker compose up -d opensearch               # from cedar-infrastructure, Docker profile
cedarat search-regenerateIndex                # native profile; rebuilds from Mongo + Neo4j
```

Rolling back is `docker stop infra-opensearch && brew services start opensearch`. The native data
directory under `/opt/homebrew/var/opensearch` is never touched by any of this, so the native index
is still there when you go back.

**Regenerate rather than migrate.** The index is derived from Mongo and Neo4j, so rebuilding it is
both the cheapest migration and a correctness check on the store you just stood up. `IndexUtils`
deletes the indices it owns and leaves everything else alone, which matters on 2.x: that image ships
plugins 1.3.6 did not, and they create `.plugins-ml-config` and a `top_queries-*` index of their own.
Expect to see them, and expect the regenerate log to say it is not touching them.

**Do not read `docs.count` as a resource count.** CEDAR indexes nested documents, so `_cat/indices`
inflates. Count root documents with a `match_all` search instead, and compare that against the
`FileSystemResource` nodes in Neo4j.

**Mongo and Neo4j.** Use 8.0.38 and 5.26.32, the versions running natively and in production. These
are the two that carry the source of truth, so each is a real migration rather than a rebuild.

Mongo goes through `mongodump` and `mongorestore`. Restore only the `cedar` database: the container
creates its own users in `admin` on first start, native runs without auth, and restoring native's
`admin` over the container's would take those users away.

```bash
mongodump --db cedar --out /tmp/cedardump                    # while native is still up
# stop native (see the note below), then start the container
docker compose up -d mongo
mongorestore --uri "mongodb://${CEDAR_MONGO_ROOT_USER_NAME}:${CEDAR_MONGO_ROOT_USER_PASSWORD}@127.0.0.1:27017/?authSource=admin" \
  --drop --db cedar /tmp/cedardump/cedar
```

Neo4j goes through `neo4j-admin`, which dumps offline, so the database has to be stopped first. Load
into the volume with a one-off container before starting the service:

```bash
$CEDAR_HOME/neo4j/bin/neo4j stop
$CEDAR_HOME/neo4j/bin/neo4j-admin database dump neo4j --to-path=/tmp/neodump
docker run --rm -v neo4j_data:/data -v /tmp/neodump:/dump --entrypoint sh \
  ${CEDAR_IMAGE_PREFIX}/cedar-infra-neo4j:${CEDAR_DOCKER_VERSION} \
  -c 'neo4j-admin database load neo4j --from-path=/dump --overwrite-destination=true'
docker compose up -d neo4j
```

Load only the `neo4j` database. Neo4j 5 keeps authentication in `system`, so the container's own
credentials survive, which is what you want since both sides use the same ones.

**MySQL and Keycloak migrate together** because the realm is the `cedar_keycloak` schema.
The container uses Docker Official MySQL 8.4 LTS. Rehearse any restore from a newer native
version in a throwaway container and strip `GTID_PURGED` if required by the destination.
Back up every database first. The example migrates Keycloak and messaging and saves the log
schema separately; it does not migrate historical log rows. Retain or migrate those rows according
to the deployment's retention decision, and restore the log schema before resuming logging.

```bash
mysqldump -u root -p --databases cedar_keycloak cedar_messaging --single-transaction > cedar.sql
mysqldump -u root -p --no-data --databases cedar_log | grep -v GTID_PURGED > log-schema.sql
brew services stop mysql@8.4        # see the warning below — mysqladmin shutdown is not enough
docker compose up -d mysql keycloak
docker exec -i infra-mysql mysql -u root -p"$CEDAR_MYSQL_ROOT_PASSWORD" < cedar.sql
docker exec -i infra-mysql mysql -u root -p"$CEDAR_MYSQL_ROOT_PASSWORD" < log-schema.sql
```

**Provision the databases and users by hand in this hybrid.** The containerized estate provisions
itself: `cedar-microservice` carries a `wait-and-init-mysql.py` that creates each server's database
and user from `CEDAR_SERVER_NAME`, and the Keycloak image has its own for the realm database. Native
servers never run either. So a containerized MySQL under native servers gets only what Keycloak's
container creates, and `cedar_log` and `cedar_messaging` need their databases, users and grants
created explicitly — at `@'%'`, since the connection now arrives from outside the container rather
than from `localhost` as it did natively.

**Stopping native MySQL needs `brew services stop mysql@8.4`.** `mysqladmin shutdown` is not enough:
launchd restarts `mysqld_safe`, which restarts `mysqld`, within seconds. Combined with the port trap
below this is genuinely dangerous — native rebinds `127.0.0.1:3306`, wins every connection back from
the container, and nothing reports it. Two full REST runs passed against native MySQL while the
container sat idle and healthy before this was noticed. Check `lsof` and `SELECT VERSION()` after
stopping, not just that the container says healthy.

**Which nginx serves 443 decides what the containers must resolve `auth.<host>` to.** Every server
verifies bearer tokens against the realm behind that name, so `extra_hosts` has to point at whichever
nginx is actually listening — and that is not the same thing as the nginx container's address on
cedarnet. They have separate variables for that reason:

| serving 443 | `CEDAR_AUTH_HOST_TARGET` |
|---|---|
| native nginx (the resting state here) | `host-gateway` |
| the `infra-nginx` container | `${CEDAR_NGINX_HOST}` |

Getting it wrong leaves every server unhealthy, because each one's `keycloak-signing-keys` check
fetches the realm's key set the way token verification does and reports
`NoRouteToHostException`. Requests show the same fault less plainly. The server cannot fetch the
realm's signing keys, so a **valid** token comes back `500` while an invalid one still correctly
returns `401`, and the failure looks like a server bug rather than a routing one.

**The Keycloak container cannot reach a native resource server.** Its event listener posts user
lifecycle events to `CEDAR_RESOURCE_SERVER_HOST`, which under the Docker profile is a
`192.168.17.x` container address that does not exist when the servers are native, so the log fills
with `NoRouteToHostException`. Login, token verification and the whole REST estate are unaffected —
only event propagation is, so new-user provisioning is the thing to watch. Point it at
`host.docker.internal` if that matters to you. The callback runs on a `LOGIN` through
`cedar-angular-app`, or through a client whose `cedar.provision-users` attribute is `true`, such as
the test scripts' `cedar-e2e`. It does not run on Keycloak registration itself, so a later login is
the retry. A
transport failure is logged with its cause; a non-2xx response is logged with status, URL, event
type and user id. Treat either message as a provisioning failure rather than accepting a healthy
login as proof that the CEDAR account exists.

**Stop native Mongo with `stopmongo.sh`.** It stops the Homebrew service, and launchd does not
restart it. When Homebrew refuses MongoDB's tap as untrusted, `startmongo.sh` runs `mongod` directly
instead, and the Homebrew service knows nothing of that process. `stopmongo.sh` stops it as well.
By hand, shut it down through the shell:

```bash
mongosh --quiet --eval 'db.getSiblingDB("admin").shutdownServer()'
```

**A native store and its container can both hold port 27017 and nothing warns you.** Native binds
`127.0.0.1` specifically while Docker binds the wildcard, so both listen, the more specific bind wins,
and every client silently keeps talking to the native server. `docker ps` says healthy throughout.
Check with `lsof -nP -iTCP:27017 -sTCP:LISTEN` and confirm only Docker is there before believing a
swap took.

Verify migrated collection, node, relationship, user and message counts against the source.
Confirm `SELECT VERSION()` identifies the container, then run the REST and browser acceptance
gates below. Container health alone does not prove clients are using the migrated stores.

## REST Acceptance Gate

The repository's REST suites create and clean up their own fixtures. Run them from an ephemeral Node
container on `cedarnet`; this reaches the deliberately unexposed Artifact service and tests the
backend without involving any frontend. This is a direct `docker run`, not a cedarcli command, so
the shell must load the Docker profile to obtain the container addresses used below.

```bash
export CEDAR_HOME=$HOME/CEDAR CEDAR_PROFILE=develop
source $CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh
E2E=$CEDAR_HOME/cedar-development/ops/e2e
mkdir -p "$E2E/reports" "$CEDAR_HOME/.cedar/locks"
hosts=()
for name in resource terminology repo user group messaging monitor bridge auth artifact worker openview schema; do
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
  -e CEDAR_USER_BASE=http://server-user:9005 \
  -e CEDAR_GROUP_BASE=http://server-group:9009 \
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
  node:20-alpine node rest-smoke.mjs --exclude=mcp
```

Resource and Terminology deliberately go through containerized nginx so this also covers their
published API and Swagger UI routes. Artifact stays on its internal service address, and Worker is
addressed directly because its diagnostic-authentication checks have no nginx vhost. The suites
that call a service directly, rather than through its vhost, take its address from the
`CEDAR_<SERVICE>_SERVER_HOST` values the Docker profile records. Several suites read the sibling
repositories under `$CEDAR_HOME`, so the whole tree is mounted, read-only apart from the reports
the run writes and the locks it takes.

The MCP suite starts the REST MCP server with `java`, which the Node image does not have, so this
run leaves it out and the host runs it afterwards, in the same shell. The Docker profile's container
addresses do not route from a macOS host, so the worker and Keycloak are named by their published
ports:

```bash
cd $CEDAR_HOME/cedar-development/ops/e2e
CEDAR_WORKER_BASE=http://127.0.0.1:9011 CEDAR_KEYCLOAK_BASE=http://127.0.0.1:8080 \
  NODE_TLS_REJECT_UNAUTHORIZED=0 node rest-smoke.mjs mcp
```

Between them, the two runs must pass every suite with the committed `rest/expected-checks.json`
inventory and final result `PASS`. The first invocation may pull `node:20-alpine`.

The runner refuses to start on a store holding fixtures an earlier run left behind, which an
interrupted run does. Their names end in that run's timestamp, so they can be found and deleted
from the Workspace before running again.

The artifact service key authenticates this trusted internal test runner. Ordinary-user boundary
probes explicitly omit it. Provision and rotate the key using the backend runbook's
"Deploying and rotating the artifact service key" procedure; the first rollout upgrades bridge,
resource and worker before enforcing the key in artifact. Recreate affected containers when their
key environment changes. Never put the value into the command line or an image.

A host-side run is useful for testing published ports and nginx:

```bash
cd $CEDAR_HOME/cedar-development/ops/e2e
export CEDAR_KEYCLOAK_BASE=http://127.0.0.1:8080
export CEDAR_OPENVIEW_BASE=http://127.0.0.1:9013
export NODE_TLS_REJECT_UNAUTHORIZED=0
npm run smoke:rest
```

On the current Compose topology, the host run cannot reach Artifact on port 9001. Consequently the
`contract` and `freeze` suites end in `fetch failed` even though their public API work passed. Do not
publish Artifact merely to satisfy the harness; use the in-network gate above.

## Browser Acceptance Gate

Run the authenticated browser journey from the host after the REST gate:

```bash
export CEDAR_HOME=$HOME/CEDAR
source $CEDAR_HOME/cedar-development/bin/templates/cedar-profile-docker.sh
cd $CEDAR_HOME/cedar-development/ops/e2e
npm run smoke:docker
```

The Docker profile records container bridge addresses for service-to-service traffic. Those
addresses are not host-routable on Docker Desktop for macOS, so `smoke:docker` deliberately uses the
published localhost ports for its REST setup and teardown while the browser continues through the
production-shaped HTTPS hostnames. Do not replace it with plain `npm run smoke` for this topology.
The journey logs in, creates and constrains a template, populates and re-edits an instance through
CEE, verifies JSON and YAML getters, opens it anonymously through OpenView, and removes everything
created by that run.

## Stop, Restart, and Preserve Data

Stop the core Docker deployment in reverse dependency order:

```bash
cedarcli docker stop all
```

The command does not stop the optional administration stack. Manage that independently with
`cedarcli docker stop admin`. Stopping removes containers and Compose-owned networks but retains
named data volumes, so a subsequent start reuses the data.

Individual stop commands remain available when changing one part of a development deployment, for
example stopping Docker frontends before starting their native replacements. Cleanup commands do
not enforce the ordinary runtime-consistency gate: a mismatched deployment record must not make the
command needed to repair that mismatch unavailable. Native process stops still verify the expected
JAR or frontend source directory before sending a signal.

If Docker is unavailable, aggregate stop fails once before invoking Compose. Start Docker and rerun
the stop normally. If Docker will remain shut down and the intent is only to abandon its saved mode,
use `cedarcli mode --clear --force`; this clears CLI state, not Docker resources.

Do not add `-v`, run `cedarcli docker remove volumes`, or delete named volumes during an ordinary
restart. Those are destructive data-reset operations and need a backup plus explicit intent.

After the Docker projects are down and the ports are clear, clear the Docker mode and select native:

```bash
cedarcli mode --clear
cedarcli mode native --profile develop
```

The CLI supplies the selected profile internally; do not mix native and Docker profile values in the
calling shell.

## Moving a MongoDB 5.0 Volume to 8.0

The MongoDB image moved from 5.0.31 to 8.0.38 on 2026-11-23. A `mongo_data` volume the older image
wrote does not open under 8.0. MongoDB opens data written by the previous major version only, and
only after its feature compatibility version has been raised to that version. The volume therefore
steps through the 6.0 and 7.0 images on the way.

Stop the Docker deployment and copy the volume first:

```bash
docker run --rm -v mongo_data:/from -v mongo_data_5.0_backup:/to alpine cp -a /from/. /to/
```

Then start each upstream image on the volume in turn, raise the feature compatibility version, and
stop it. The upstream images run `mongod` without `--auth`, so the shell needs no credentials, and
the users the CEDAR image created stay in place. The containers publish no ports, so a native stack
can keep running. MongoDB 6.0 rejects the `confirm` field that 7.0 and 8.0 require.

```bash
step() {
  docker run -d --name mongo-fcv -v mongo_data:/data/db "mongo:$1" mongod --bind_ip 127.0.0.1
  until docker exec mongo-fcv mongosh --quiet --eval 'db.adminCommand({ping: 1})' >/dev/null 2>&1
  do sleep 2; done
  docker exec mongo-fcv mongosh --quiet \
    --eval "db.adminCommand({setFeatureCompatibilityVersion: '$2'$3})"
  docker stop -t 60 mongo-fcv && docker rm mongo-fcv
}
step 6.0 6.0 ''
step 7.0 7.0 ', confirm: true'
step 8.0.38 8.0 ', confirm: true'
```

The Neo4j volume needs no such step, since 5.26.32 opens data that 5.26.0 wrote. The large-store
volumes are separate and keep their own engines, as the
[backend runbook](BACKEND-RUNBOOK.md) describes.

## Known Limitations

- Published build-train images currently target `linux/amd64`. Docker Desktop runs them through
  emulation on Apple Silicon; native multi-architecture publication remains roadmap work.
- An interactive frontend image build uses compatibility package pins and does not reconstruct the
  verified npm graph of a published train. Use published images for exact reproduction or `--local`
  for an explicitly local experiment.
- Artifact is intentionally private to `cedarnet`; host-only test runners cannot exercise its
  cross-store contract directly.
- The runtime OpenSearch image is 2.19.1 while `cedar-parent` declares Java clients 2.19.7. This is
  accepted because their compatibility contract is the shared 2.19 line; Docker-build CI enforces
  that major/minor pairing mechanically.

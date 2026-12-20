# CEDAR Production Deploy Runbook

Deploy an already-cut release from `main`: reconcile host edits, build, migrate databases,
restart services and verify served frontend bytes. First cut the release using
[RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md). Local stack operation is covered in
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md).

> Replace `youruser@<prod-app-host>` and `<prod-log-db-host>` with the real prod hosts, and
> `<MODIFIER>` with the deploy's version modifier (see step 3). Never commit real hostnames,
> credentials, or the raw migration SQL into this file.

## Find the Procedure

For routine releases on native hosts serving all three frontend trees, use the
[staging and production checklist](DEPLOYMENT-RUNBOOK.md). Review the release-specific steps
below before pulling. Use one build sequence per deployment.

| Task | Start here |
| --- | --- |
| Review release-specific prerequisites | [Deployment sequence](#the-sequence) — review the migration notes before connecting |
| Connect and reconcile the host | [Connect](#a--connect), [local changes](#1--reconcile-local-changes), [release checkout](#2--pull-the-release-onto-main) |
| Build, stop and deploy | [Build](#4--build-before-stopping-java), [stop/configure](#5--stop-services-and-configure-frontends), [frontend payloads](#6--verify-and-rebuild-every-cee-host-to-the-intended-version) |
| Migrate and restart | [Database migrations](#7--database-migrations), [startup](#8--start-java-and-check-routing) |
| Accept or diagnose the deployment | [Verification](#verify), [gotchas](#gotchas) |
| Change split-frontend routing or undo that change | [Cutover and rollback](#split-frontend-cutover-and-rollback-migration-only) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

<a id="what-a-prod-deploy-actually-is"></a>

## Deployment Model

Production builds released `main` checkouts in place. Build before stopping Java to keep the
outage between `cedarcli native stop microservices` and `cedarcli native start microservices`
short. Rebuild every served CEE host, including Workspace and the monolith during migration.

Plan migrations for both the app database and the separate log database. Log writes are queued
through Redis, so the log migration can precede the application outage; monitor queue and disk
headroom while its consumer is unavailable.

## The Sequence

### Decommission the Schema, Value Recommender and Submission Servers

The first release without `cedar-schema-server`, `cedar-valuerecommender-server` and
`cedar-submission-server` does not stop them. Its CLI no longer manages them, so once step 2 has
pulled it, no `cedarcli native` command stops, starts or reports them, and they go on running the
previous release's jars. Decommission them during that deploy. Each step names the point in the
sequence where it runs.

**Precondition: settle what `schema.metadatacenter.org` answers.** The hostname is also the CEDAR
model's namespace. Artifacts name their types under `https://schema.metadatacenter.org/core/` and
their child properties under `https://schema.metadatacenter.org/properties/`. Production nginx has
no default vhost, so a hostname without a vhost of its own is answered by another CEDAR application
rather than refused. Removing the schema server's vhost would therefore serve an unrelated page for
every identifier under that host. Decide what the hostname should answer, and have that
configuration ready, before the vhost is removed. Until then the vhost stays, and it answers 502
once the server has stopped. The `valuerecommender` and `submission` hostnames fall through to
another application in the same way for as long as DNS resolves them to the host.

**Between steps 1 and 2, stop the three servers with the installed CLI,** which still manages them
until the pull replaces it:

```bash
cedarcli native stop microservice schema
cedarcli native stop microservice valuerecommender
cedarcli native stop microservice submission
cedarcli native status                 # all three read down
```

No browser application calls the three servers, so stopping them changes nothing users see. Until
step 5 stops them, the running resource and worker servers go on
queuing work for the value recommender. The worker cannot deliver it and dead-letters it, so the
worker's health can read unhealthy until then. That work is discarded once the deploy passes
[Verify](#verify). If the host starts any of the three servers outside `cedarcli`, remove that
start as well.

**In step 3, remove their variables from the host's own environment files.** `set-env-external.sh`
and `set-env-internal.sh` in `$CEDAR_HOME` hold this installation's settings. Delete
`CEDAR_NCBI_SRA_FTP_HOST`, `CEDAR_NCBI_SRA_FTP_USER`, `CEDAR_NCBI_SRA_FTP_PASSWORD`,
`CEDAR_NCBI_SRA_FTP_DIRECTORY`, `CEDAR_IMMPORT_SUBMISSION_USER`,
`CEDAR_IMMPORT_SUBMISSION_PASSWORD`, `CEDAR_DATAMED_TEMPLATE_ID`, `CEDAR_DATAMED_GROUP_ID` and
`CEDAR_DATAMED_PERMISSION_TYPE`, and every `CEDAR_SCHEMA_*`, `CEDAR_VALUERECOMMENDER_*` and
`CEDAR_SUBMISSION_*` variable the files set. The versioned profile no longer defines the servers'
hosts and ports. Delete `CEDAR_ANALYTICS_KEY` from `set-env-external.sh` as well. Nothing has read
it since Universal Analytics left the frontends in September 2026. Keep a copy of the deleted lines until the deploy passes Verify, because a
rollback runs the previous release, which needs them. The NCBI and ImmPort accounts behind those
credentials then serve nothing in CEDAR. Retire them with their providers.

**In step 8, retire the affected nginx vhosts.** Find each vhost by its hostname, preserve a
rollback copy outside the active includes and remove the retired vhosts from the configuration.
Then [test and reload nginx](DEPLOYMENT-RUNBOOK.md#when-to-reload-nginx) before verification.

```bash
sudo grep -l -E 'server_name[[:space:]]+(valuerecommender|submission)\.' /etc/nginx/sites-enabled/*
```

Add `schema` to that pattern only once the precondition holds. If configuration management maintains
these files, remove them there as well, or its next run restores them. Delete a certificate issued
for one of the three hostnames alone with its vhost. A certificate shared with other hostnames drops
them when it is next issued. After `cedarcli native start microservices`, confirm that nothing
listens on the servers' application or admin ports:

```bash
ss -ltn | grep -E ':(9003|9006|9010|9103|9106|9110)\b'   # expect no output
```

**Once the deploy passes Verify, drop their data.** Do it no earlier, because a rollback to the
previous release runs the value recommender again, and it recommends from the rules index. Through
the production OpenSearch REST API, list the index the `cedar-rules` alias names with
`GET _alias/cedar-rules`, then delete that index by name with `DELETE <index>`, which removes the
alias with it. In the persistent Redis, record the depth of the value-recommender and NCBI
submission queues and save their contents, then delete their keys. A message still in the NCBI queue
is a submission that was never sent.

```bash
for key in CEDAR-QUEUE-valuerecommender CEDAR-QUEUE-valuerecommender-processing \
           CEDAR-QUEUE-valuerecommender-dead-letter CEDAR-QUEUE-ncbi-submission \
           CEDAR-QUEUE-ncbi-submission-processing CEDAR-QUEUE-ncbi-submission-dead-letter; do
  echo "$key $(redis-cli LLEN "$key")"
  redis-cli LRANGE "$key" 0 -1 > ~/"$key-$(date +%F).json"
  redis-cli DEL "$key"
done
```

The three repositories' checkouts under `$CEDAR_HOME` are then unused. Remove them once no rollback
can need them.

### Read-only Monitor access: the `monitorViewer` realm role

The first release with the `monitorViewer` super role needs that realm role in production Keycloak.
Create it once, in the CEDAR realm, with exactly that name and no composites. Nobody holds it until an
administrator adds it to a user, so the deploy itself changes no one's access. Granting it is in
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md), "Read-only Monitor access": add the realm role to the user,
then run `cedarat userProfile-updateAll-updatePermissions`. Run that task only on a release that has
the role, because an older admin tool doesn't recognize the role and leaves the user without the grant.

### First deployment with standalone value constraints

Existing users have permissions stored on their profiles. Updating the application alone
leaves those profiles unchanged, even when both write switches remain off. Use the admin
tool built from the same release as the services. Keep definition and binding writes off.

1. Pause writers and verify backups of MongoDB and Neo4j. An incomplete artifact export
   cannot serve as the backup. If the exporter rejects old grant labels, review the
   [legacy relationship migration](#neo4j-legacy-role-relationship-migration) separately.
2. Run `cedarat artifactServer-initDB` and check that all five artifact collections pass
   the index checks. Resolve any duplicate identities or predecessor links before continuing.
   For existing catalogs, also [populate the reference indexes](#backfill-value-constraint-references).
3. Run `cedarat userProfile-upgradeValueConstraintPermissions` to count affected accounts.
   Review the count before adding `--apply`. The upgrade gives existing template creators
   the value constraint permissions corresponding to their field permissions. It preserves
   roles and unrelated permissions. Repeat the count and require zero pending accounts.
4. Restart the services to refresh cached permissions. Verify artifact store health and
   check the [disabled-write behavior](TESTING-RUNBOOK.md#reusable-value-constraints) on
   staging. Qualify write-enabled workflows on an isolated catalog before enabling them.
5. On staging, check the failure paths the automated journeys do not reach: revoke a
   permission and confirm the next write is refused, edit one value constraint from two
   sessions and confirm the second save reports the conflict, retry a write whose response
   was lost and confirm it creates nothing twice, and interrupt a publication and confirm it
   recovers. Then restore the MongoDB and Neo4j backups to a scratch environment, rebuild the
   search index, and confirm the value constraints, their bindings and their search results
   match the source.

### Backfill value constraint references

After upgrading an existing store or importing older artifacts, use the admin tool from the
same build as the artifact server. The MongoDB indexes alone cannot populate missing lists.
An OpenSearch rebuild does not populate them either.

1. Confirm the target database and backup. Run `cedarat artifactServer-backfillValueConstraintReferences`
   for a read-only count of eligible and unreadable documents. This reads the full bodies of
   unrecorded fields, elements, templates and value constraints. Schedule it outside peak hours.
2. Run `cedarat artifactServer-backfillValueConstraintReferences --apply`. This creates missing
   indexes and sets only the internal reference list on documents that still have the same MongoDB
   identity, public identifier and storage revision. It never changes instance answers or ETags.
3. Repeat the report and confirm both counts are zero. Retry after an interrupted run or concurrent
   updates. Check server logs for unreadable references and repair the affected artifacts separately.
   They remain on the full-document lookup path. Deletion continues to use the authoritative scan.

### Search fixes: trusted proxy and possible-value data prerequisites

Before deploying the search corrections following 2.9.25, install the forwarding-header rules from
the versioned nginx global include into the active proxy configuration. Resource's application
connector now honors forwarded headers so pagination retains HTTPS after TLS termination. Keep
its application port private to the trusted proxy/internal network. The proxy must clear incoming
`Forwarded`, overwrite `X-Forwarded-Host`, `X-Forwarded-Port`, `X-Forwarded-Server` and
`X-Forwarded-Proto` using its own host/port/scheme, and set the client-address forwarding policy.
Check for location-level `proxy_set_header` directives that override inheritance. Validate with
`nginx -t` before reloading. Do not enable forwarding-header trust behind an unverified proxy.

Verify that both resource and worker can read
`$CEDAR_CADSR_ONTOLOGIES_FOLDER/CADSR-VS.owl`, and that it contains the CADSR value sets required by
the deployment, before rebuilding search. A missing file now fails the affected projection rather
than silently erasing its possible values. After deployment, run the bounded GET-only search probe
in the backend runbook; then use the documented controlled search rebuild to repopulate existing
fields. The probe and code deployment alone do not repair existing index content. Confirm that
`[pv]Yes` finds the known Yes No Indicator field and that pagination URLs retain HTTPS and the exact
decoded query. No artifact-document repair is needed for these search changes.

Run the sequence as `cedar` inside `tmux` so it survives a disconnect. Examples use the profile's
`gocedar` and `goeditor` navigation aliases. Without the `cedarcli` alias, export `CEDAR_HOME` and
use `bash "$CEDAR_HOME/cedar-cli/cli.sh" <args>`; the CLI loads its selected profile itself.

### Neo4j Lock Acquisition Limit

Neo4j lets a transaction wait for a lock without limit unless `db.lock.acquisition.timeout` is set.
Every environment sets it to 30 seconds. On a new host, add this line to `neo4j.conf`:

```
db.lock.acquisition.timeout=30s
```

On staging and production the file is `/etc/neo4j/neo4j.conf`, from the Debian package. Staging has
carried the line since 2026-11-18 and production since 2026-12-07. Both hosts are provisioned by
Puppet. If Puppet manages that file, the line belongs in the Puppet configuration, or the next run
removes it. Neo4j reads the setting at start, so restart it while the microservices are stopped,
during the deployment's outage. Then connect as `cedar`, whose profile supplies the credentials
without the password appearing on a command line:

```bash
NEO4J_USERNAME="$CEDAR_NEO4J_USER_NAME" NEO4J_PASSWORD="$CEDAR_NEO4J_USER_PASSWORD" cypher-shell -a "bolt://$CEDAR_NEO4J_HOST:$CEDAR_NEO4J_BOLT_PORT"
```

Then confirm the setting:

```cypher
SHOW SETTINGS YIELD name, value WHERE name = 'db.lock.acquisition.timeout' RETURN name, value
```

[When a Graph Write Waits for a Lock](BACKEND-RUNBOOK.md#when-a-graph-write-waits-for-a-lock)
describes what a blocked write does once the limit is in force.

### OpenSearch Request Statistics

On each host compare the running server with the approved version. Check the setting before
interpreting the log. A persistent override survives a patch upgrade.

```bash
curl -fsS 'http://localhost:9200/_nodes?filter_path=nodes.*.version'
curl -fsS 'http://localhost:9200/_cluster/settings?include_defaults=true&flat_settings=true' \
  | tr ',' '\n' | grep request_stats_enabled
```

With request statistics enabled, 2.19.1 can log `SearchPhaseName.CREATE_PIT` at both ends of
a search phase. [Local verification](BACKEND-RUNBOOK.md#opensearch-pit-statistics)
on 2.19.9 found no recurrence with either setting. Leave existing settings in place during
the upgrade. Confirm a deep search succeeds and check for new warnings on that host. If
an affected older build still logs the exception, a persistent `search.request_stats_enabled`
value of `false` suppresses the listener without a restart. Recheck the log after the change.

### A · Connect
See [SSH and the service account](DEPLOYMENT-RUNBOOK.md#connect-from-your-mac) for the macOS
Keychain login and the separate sudo prompt.

```bash
ssh youruser@<prod-app-host>
sudo -iu cedar
tmux ls            # reuse an existing session if one is running
tmux               # else start one
gocedar            # cd $CEDAR_HOME
cedarcli mode       # production must report native
```

If this host predates persistent mode selection and reports that no mode is set, run
`cedarcli mode native --profile server` once. The profile is required: it enables certificate
verification, selects served frontend payloads, and refuses placeholder server secrets. Stop if
the existing mode reports `docker` or `hybrid`; do not change a production topology until the
deployment using that mode has been identified and stopped through its own command surface.

<a id="1--reconcile-local-state--revert-any-hot-patches"></a>

### 1 · Reconcile Local Changes
On staging, the three generated domain overrides are expected. Follow the
[staging reset and reconfiguration steps](DEPLOYMENT-RUNBOOK.md#clear-staging-hostnames-before-pulling)
around the checkout and pull in step 2. `cedarcli prod reset-frontends` restores the complete
configuration modules, so preserve any exceptional manual patch first.

Inspect local edits before pulling. Reconcile each known hot-patch with the release; retain a copy
and restore only the paths whose changes are already accounted for. Investigate unexplained edits.
```bash
cedarcli git status                       # any repo showing modified/dirty?
goeditor                                  # cd the template-editor frontend
git diff                                  # inspect the hot-patch
# After preserving and accounting for it: git restore -- <reviewed-path>
gocedar
```

### 2 · Pull the Release onto `main`
```bash
cedarcli git branch                       # see where each repo sits
cedarcli git checkout main                # prod deploys from main
cedarcli git pull
cedarcli git status                        # expect clean
```

### 3 · Choose the Environment Modifier, Then Re-Source the Env
The frontend build automatically incorporates its Git source commit into AngularJS module URLs;
modern Angular production builds use content-hashed filenames. `CEDAR_VERSION_MODIFIER` is an
additional discriminator for payloads that use the same commit but differ because of runtime or
environment configuration. Change it only in that case, not as a substitute for source identity.
```bash
vi set-env-internal.sh
#   export CEDAR_VERSION_MODIFIER="-<MODIFIER>"    # e.g. a dated, incrementing tag like -2026-07-28-1
```
Then **re-source the environment** — exit tmux and start a fresh session so the login shell re-reads
the edited `set-env-internal.sh` *and* any profile/alias/`cedarcli` changes the pull brought in:
```bash
exit               # leaves this tmux; back to the cedar login shell
tmux               # fresh session = fresh env
gocedar

# Certificate and hostname verification must stay enabled outside native development.
test "${CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS:-false}" = false
```

### Provision the Artifact Service Key Before the Backend Deployment

On the production application host, in the same `cedar` shell used above, run:

```bash
cedarcli prod provision-artifact-key
```

This command creates `$CEDAR_HOME/.cedar/secrets/artifact-service.sh` with a random service key,
readable and writable only by its owner (0600). Run it as the `cedar` account that runs the services,
not as root. Running it again on the next release keeps the existing key. It prints the file path
and deployment instructions, never the key. It requires native mode with the server profile and
refuses to create a competing file when an external provider already supplies the key.

Artifact, resource and worker share this installation's secret file; the native launcher passes
the key only to those processes on their next start. The command does not restart them.
Do not paste the key into `set-env-internal.sh`, copy a development key to production or enter it
in a browser.

Use a separate key for staging and production. If these services are split across application hosts,
supply the same environment's key to artifact, resource and worker through the deployment's secret
provider; this command does not copy files over SSH. Do not initialize a different key on each host.
The separate log database host needs no artifact key. Later rotation follows
[the rotation and rollback procedure](BACKEND-RUNBOOK.md#deploying-and-rotating-the-artifact-service-key).

### Next Staging/Production Rollout: Artifact Authentication, Compatibility Reads, Monitor Counts and Search Answers

Rehearse on staging, then deploy the same tested release to production. These instructions assume
native mode with the **server** profile and the `cedar` service account. Check `cedarcli env status`
first. Pull an already-cut release using the sequence above; these changes must reach released
`main` before production deploys them. Include the updated CLI, config/shared libraries, artifact,
resource, worker, bridge, repo, OpenView and monitor. Keep artifact's application port private and
inventory deployment-specific scripts that call it directly: ordinary artifact clients must call
resource. Internal service authentication does not configure a firewall or bind address.

There is **no stored-artifact migration, reindex, or end-user API-key rotation for these changes**.
Other migrations belonging to the release still follow the rest of this runbook.

**Prepare before restarting anything:**

```bash
cedarcli env status
cedarcli prod provision-artifact-key
cedarcli check versions --strict
cedarcli build java
```

Stop if any command fails. Provisioning and building do not restart services.

**Choose one deployment path.** For the normal maintenance-window deployment below, provision the
key first, build the complete release, then stop/start all microservices using that procedure; do
not also perform the rolling sequence. For a rolling backend deployment, restart in this order,
stopping at the first failure. Every caller of artifact must run the new code before artifact starts
enforcing the key, and the callers may restart in any order among themselves. The sequence below
is the one `cedarcli prod provision-artifact-key` prints, with repo added:

```bash
# Move the authenticated callers onto the new boundary first: bridge reads through resource, and
# resource and worker send the service key.
cedarcli native restart microservice bridge
cedarcli native restart microservice resource
cedarcli native restart microservice repo
cedarcli native restart microservice worker

# Artifact can now enforce the service key and expose its monitor count endpoint.
cedarcli native restart microservice artifact
cedarcli native status
```

Before continuing, open a known public template through resource's new anonymous endpoint in a
browser: `https://resource.<environment-domain>/open/templates/<template-UUID>`. Substitute this
installation's domain and the UUID from an existing public template; for the standard production
domain the prefix is `https://resource.metadatacenter.org/open/templates/`. The browser should show
that template's JSON without a login or API key. This checks the new graph → resource → artifact
path before OpenView depends on it. A fabricated identifier returning 404 does not prove that path.

```bash
# These adapters now depend on the upgraded resource and artifact endpoints.
cedarcli native restart microservice openview
cedarcli native restart microservice monitor
cedarcli native status
cedarcli native health --group microservices
```

**Acceptance checks:**

- Every restarted service must be healthy and show a current binary, with no source-age warning.
- Open the same template through its existing OpenView URL. Its document must match the resource
  response. Check both explicitly public and folder-inherited public artifacts, then revoke openness
  on a disposable staging fixture and verify it is no longer readable. A private artifact returns
  401 on the anonymous endpoints even when its owner's credential is supplied; an unknown ID is 404.
- Verify an authenticated workspace read/save and a repo identifier URL. On staging, exercise the
  bridge DOI workflow against its test destination and a worker indexing job. These callers must
  continue to work after artifact starts enforcing its key.
- Run `cedarcli check stores`. Every artifact collection must carry a unique `@id` index: without
  one the store enforces no uniqueness and answers each lookup by identifier with a collection
  scan. A store that has none is provisioned by counting repeated identifiers and then building the
  index, in that order, as the backend runbook sets out; do not build one from a deploy step,
  because a unique build over a collection already holding a repeated identifier fails.
- Open the monitoring application's **Counts** page as a monitor-authorized user. All four Mongo
  totals must appear alongside Neo4j, OpenSearch and Keycloak. The totals are actual document-store
  counts; differences from graph/search counts are diagnostic information, not automatically errors.
- On staging, verify direct artifact business requests with only a user API key return 401, and that
  an ordinary user cannot call resource's `/monitor/artifact-counts` (403). Confirm a stopped count
  dependency produces 503 rather than a successful report containing zeros, then restore it.
- On staging and again on production, search a common term with a full page of results, signed in
  as an ordinary user: `https://resource.<environment-domain>/search?q=metadata&limit=100&version=all`.
  The answer must arrive within seconds and without a 503, and the resource log must show no
  `ContentTooLongException`. A result the user may edit must still offer editing. Search answers no
  longer carry each document's users and groups lists, which name every account for a document
  shared with the Everybody group. On 2026-11-10 production's answers to this search exceeded the
  100 MB the REST client accepts, and the search failed.
- Run `cedarcli test e2e` on staging with its configured smoke accounts and fixtures. Production
  acceptance uses its approved test accounts and disposable fixtures; do not assume development
  test credentials exist there. Repeat the public-read and Counts-page checks on production.

Monitor receives no artifact service key and no longer opens artifact Mongo collections. Repo and
OpenView remain compatibility URLs; stored identifiers and successful artifact JSON are unchanged.

**Rollback:** retain the previous binaries/configuration and the environment's secret file. An old
resource or worker cannot call an enforcing artifact server without the new key, so roll artifact
back to its previous compatible binary before rolling those callers back. Old repo, OpenView and
monitor binaries need their previous document-store configuration/connectivity. Restore a coherent
previous set, then repeat health and read checks. No artifact data needs restoring for this rollout.
Do not rotate or delete the new key merely because a binary rollout is being rolled back.

<a id="4--build-java-still-running--keep-the-downtime-window-short"></a>

### 4 · Build Before Stopping Java
```bash
cedarcli check versions --strict   # expected version and modifier, and no checkout behind its remote
cedarcli build maven clean all
cedarcli build all
```

<a id="5--redeploy-backend--configure-frontends-java-goes-down-here"></a>

### 5 · Stop Services and Configure Frontends
```bash
cedarcli native stop microservices
cedarcli native status                 # confirm Java services are down
cedarcli dev copy-keycloak-listener    # copy the event-listener jar into Keycloak, then kc.sh build
cedarcli prod configure-frontends      # write CEDAR_HOST into each Angular payload's configuration module
cedarcli git status                    # on main, only expected domain overrides on staging
```

`copy-keycloak-listener` refuses when the installed Keycloak is another major release than the one
cedar-parent's `keycloak.version` builds the listener for. Until the
[Keycloak 22 to 26.8.2](#keycloak-22-to-2682) upgrade, production runs 22.0.4 and the listener is
built for 26.8.2, so the refusal is expected: Keycloak keeps the listener it has, and the deploy
continues with the next command.

### 6 · Verify and Rebuild Every CEE Host to the Intended Version

CEE propagation belongs in source control before deployment. The release's consumer commits must
come from the propagation helper. Do not hand-edit a package manifest on the production host.
Verify every consumer declared in [the frontend train](build/frontend-train.json) using the
release's CEE version.

```bash
read -r -p 'CEE version for this release: ' CEDAR_CEE_VERSION
node "$CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs" --check "$CEDAR_CEE_VERSION"
```

Where Template Editor, Workspace and Designer coexist, build all three once with
`cedarcli build server-frontends --server-payload` as in the
[deployment checklist](DEPLOYMENT-RUNBOOK.md#build-while-the-services-are-running).
The server profile must provide the exact HTTPS origins and `CEDAR_FRONTEND_BEHAVIOR=server`.
If the release predates that command, use the older sequence below. On a monolith-only host,
run only the Template Editor commands.

```bash
cd $CEDAR_HOME/cedar-template-editor
npm ci
npx gulp

# Only where Workspace and Designer are also deployed
cedarcli build split-frontends --server-payload
```

If Workspace has not yet been deployed in that environment, its committed pin still must pass the
check; skip only the environment-local split payload build. Once the extracted applications are a
staging or production payload, omitting the native build is a deployment failure. The command runs
`npm ci` and Gulp from clean Git checkouts, writes each no-store build identity, and exits; nginx
serves the two generated `app` trees directly. It uses no Docker. Compare the Workspace-served CEE
bundle hash with the package staged by the CEE release before changing routes.

Before `npm ci`, the build checks that Nexus still serves every tarball the lockfile installs from
it, or that the host's npm cache holds it, and names each one that is neither. Release 2.9.21 and
earlier pin the shared components in `npm-cedar`, which removes a prerelease seven days after
upload. Later releases pin them in `npm-cedar-releases`, which nothing cleans up. To deploy an
earlier release after its pins are gone, copy each named tarball from a machine whose npm cache
still holds it, check that its SHA-512 matches the lockfile's integrity, and run
`npm cache add <file>.tgz` on the host as the building user. `npm ci` then installs it from the
cache without asking Nexus.

### 7 · Database Migrations

Inspect the target schema and the release's migration set before restarting services. Messaging,
monitor and worker only validate their schemas at startup, so every table and column a release maps
has to exist before they start. A service that finds one missing stops before it listens, and its
log names what is missing. Validation does not check indexes, so a missing index slows queries
without stopping anything. Run each change by hand, with its algorithm, locking behavior, disk
headroom and duration established on a production-sized copy. Never export
`CEDAR_MYSQL_SCHEMA_ACTION=update` on a server to get past a validation failure. Hibernate would
then run whatever DDL the mappings imply before Jetty binds, and that once kept monitor and worker
down for the length of a table copy on the log database.
On staging, first check whether the log schema shares a MySQL instance with app, messaging or
Keycloak; migration and backfill load then competes with those services. Leave aggregation,
backfill and pruning disabled until their separate rollout checks pass.

When upgrading a worker that predates `log_event_receipt`, follow the
[application-log ledger rollout](BACKEND-RUNBOOK.md#application-log-persistence-and-rollout):
create and verify the additive table before startup, and fully stop old consumers before the new
worker runs. Keep receipts across raw-log pruning; an old worker used for rollback does not honor
the replay or aggregation guarantees.

**App MySQL — as root, on the app host:**
```bash
# in a root shell: start MySQL if needed, then run the release's migration queries.
# (Keep the actual SQL out of this file — take it from the release's migration set.)
```

The first release that carries cedar-messaging-server `642dd58` adds a unique constraint on
`message_sender.processId`, and its migration set includes
`cedar-messaging-server/cedar-messaging-server-core/db-migrations/2026-11-16-message-sender-process-unique.sql`
for the messaging database (`$CEDAR_MESSAGING_MYSQL_DB`). Production has carried the constraint,
`UK_message_sender_processId`, since the deploy of 2026-11-22, so the file applies only to a
deployment that has not yet taken that release. On such a deployment, run the duplicate query at the
top of the file first. It must return no rows, and the file says how to merge any rows it returns
before running it again. Only then run the `ALTER TABLE`, and finish it before the new messaging
server starts.
**Log DB — on a separate host (no downtime; async worker DB):**
The log DB may **not be reachable from the prod app host**. Use an approved host with access:
```bash
ssh youruser@<prod-log-db-host>        # if refused from prod, hop from the staging host
# run the release's log-DB migration queries here.
```

#### Neo4j Legacy Role Relationship Migration

Staging and production completed this migration on 2026-12-09, and releases after CEDAR 3.0.3 no
longer read legacy `CANREAD`, `CANWRITE`, `CANATTACHCATEGORY` or `CANWRITECATEGORY` relationships.
The procedure below applies only to an older self-hosted deployment upgrading from before 3.0.3:
deploy 3.0.3 first (which writes canonical `VIEWER_ROLE`, `CLASSIFIER_ROLE`, `EDITOR_ROLE` and
`MANAGER_ROLE` relationships while still reading the legacy ones), run this migration once while no
older release is running against that graph, and rebuild the search index before moving to a later
release.

The migration touches only those four legacy relationship types and modifies no nodes, so no offline
Neo4j dump is needed. Take a read-only export of every legacy grant immediately beforehand and write
it to `/srv` (not to the 4 GB `/var` volume):

```bash
cypher-shell -a bolt://localhost:7687 -u neo4j --format plain \
  "MATCH (p)-[r:CANREAD|CANWRITE|CANATTACHCATEGORY|CANWRITECATEGORY]->(t)
   RETURN type(r) AS relType, p._id AS sourceId, t._id AS targetId,
          labels(p) AS sourceLabels, labels(t) AS targetLabels, properties(r) AS props
   ORDER BY relType, sourceId, targetId;" \
  > "/srv/cedar-neo4j-legacy-grants-$(date +%F).tsv"
```

Record the pre-migration relationship counts and any overlap where the same `(p, t)` pair already
holds both the legacy and canonical relationship:

```cypher
MATCH ()-[r:CANREAD|CANWRITE|CANATTACHCATEGORY|CANWRITECATEGORY|VIEWER_ROLE|CLASSIFIER_ROLE|EDITOR_ROLE|MANAGER_ROLE]->()
RETURN type(r) AS relType, count(r) AS count
ORDER BY relType;

MATCH (p)-[r:CANREAD|CANWRITE|CANATTACHCATEGORY|CANWRITECATEGORY]->(t)
WITH type(r) AS legacyType,
     CASE type(r)
       WHEN 'CANREAD' THEN EXISTS { (p)-[:VIEWER_ROLE]->(t) }
       WHEN 'CANWRITE' THEN EXISTS { (p)-[:MANAGER_ROLE]->(t) }
       WHEN 'CANATTACHCATEGORY' THEN EXISTS { (p)-[:CLASSIFIER_ROLE]->(t) }
       WHEN 'CANWRITECATEGORY' THEN EXISTS { (p)-[:MANAGER_ROLE]->(t) }
     END AS alreadyCanonical
RETURN legacyType, count(*) AS total,
       sum(CASE WHEN alreadyCanonical THEN 1 ELSE 0 END) AS alreadyCanonical
ORDER BY legacyType;
```

In `cypher-shell`, rehearse the patch first by ending with `:rollback`, then run it for real and
finish with `:commit` only after the post-patch counts match (`CANREAD`, `CANWRITE`,
`CANATTACHCATEGORY` and `CANWRITECATEGORY` all zero; `VIEWER_ROLE` increased by
`CANREAD.total - CANREAD.alreadyCanonical`; `CLASSIFIER_ROLE` increased by
`CANATTACHCATEGORY.total - CANATTACHCATEGORY.alreadyCanonical`; `MANAGER_ROLE` increased by
`(CANWRITE.total - CANWRITE.alreadyCanonical) + (CANWRITECATEGORY.total - CANWRITECATEGORY.alreadyCanonical)`;
`EDITOR_ROLE` unchanged). Keep the open transaction to seconds because it locks the endpoint nodes:

```cypher
:begin
MATCH (p)-[r:CANREAD]->(t) MERGE (p)-[:VIEWER_ROLE]->(t) DELETE r;
MATCH (p)-[r:CANWRITE]->(t) MERGE (p)-[:MANAGER_ROLE]->(t) DELETE r;
MATCH (p)-[r:CANATTACHCATEGORY]->(t) MERGE (p)-[:CLASSIFIER_ROLE]->(t) DELETE r;
MATCH (p)-[r:CANWRITECATEGORY]->(t) MERGE (p)-[:MANAGER_ROLE]->(t) DELETE r;
MATCH ()-[r:CANREAD|CANWRITE|CANATTACHCATEGORY|CANWRITECATEGORY|VIEWER_ROLE|CLASSIFIER_ROLE|EDITOR_ROLE|MANAGER_ROLE]->()
RETURN type(r) AS relType, count(r) AS count
ORDER BY relType;
-- :rollback   (for rehearsal) or :commit (when counts match)
```

After `:commit`, regenerate the search index from Neo4j (time the staging rebuild first; a
production-sized copy of ~305k resources took ~48 minutes, while search keeps serving the old index
until the rebuild finishes). Verify final role counts and representative direct, group and inherited
access paths for artifacts, folders and categories.

<a id="8--start-java-then-bounce-nginx"></a>

### 8 · Start Java and Check Routing
```bash
cedarcli native start microservices    # end of the downtime window
```

Leave nginx running when the frontend roots, upstream addresses, configuration and certificates
are unchanged. For a routing or certificate change, including vhost retirement, use a separate
SUNet login to [test and reload nginx](DEPLOYMENT-RUNBOOK.md#when-to-reload-nginx). Keep the
`cedar` session open for verification.

## Verify

- `cedarcli native status` — all Java services up on the new build.
- `cedarcli native health --group microservices` — every Java service passes. Production serves
  frontend payloads through nginx and does not run the frontend development processes included in
  the default `all` group; verify those payloads with the browser checks below.
  Each server's `keycloak-signing-keys` check fetches
  the realm's key set the way token verification does, so it fails when the host cannot reach
  `auth.<host>`.
- `cedarcli check versions --strict` — expected version and modifier, with no checkout behind its
  remote. Matching version strings alone do not prove source freshness.
- Confirm `CEDAR_MYSQL_SCHEMA_ACTION` is absent or `validate`, so no service can change a schema
  at startup.
- Confirm `CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS` is absent or `false`. Never use the native-development
  bypass to make a staging or production certificate failure disappear; install the Keycloak issuer
  CA in the JVM truststore and correct the hostname instead.
- Confirm the realm's key providers postdate 2026-08-26 (Keycloak admin console → Realm settings →
  Keys, or `kcadm.sh get keys`). The realm seed shipped before that date carried its signing key in
  public git history, so a realm still holding providers imported from it signs tokens anyone can
  forge; create fresh providers and delete the imported ones before deploying onto that realm. The
  exposure and the rotation procedure are in `DOCKER-RUNBOOK.md`, "Keycloak signing keys".
- With the restarted servers' signing-key cache cold, sign in once through `cedar-angular-app` as a
  designated non-admin acceptance user and call that user's `/users/{id}/summary` endpoint with the
  fresh bearer token. A 200 response exercises both secure paths: bearer verification fetches the
  realm JWKS, and the summary performs a read-only Keycloak admin-client lookup.
- That same login must produce one matching provisioning callback. Confirm the CEDAR account is
  usable, and inspect the Keycloak output for the test interval. Any
  `CEDAR user provisioning callback failed` line or callback transport exception fails deployment;
  Keycloak login success alone is not evidence that CEDAR provisioned the account.
- Load the monolith and, while migration is active, Workspace in fresh/incognito browser sessions;
  confirm both serve the intended CEE hash and can create/edit an instance (a stale bundle means the
  source commit was not embedded, the image was not rebuilt, or the CDN was not purged — see below).

## Keycloak 22 to 26.8.2

Use one direct upgrade; the [upgrading guide](https://www.keycloak.org/docs/latest/upgrading/index.html)
requires no intermediate release. Java 17 remains supported. Expect existing users to sign in again.
Database migrations run forward only: never point Keycloak 22 at a database 26 has opened.

First deploy the adapter-free Java services and verify login, a user-summary admin lookup and token
refresh against 22. This establishes that a Keycloak-only backout works. Build the listener against
the 26.8.2 host platform, including its provided-dependency check, and retain the old listener with
the old installation. Stage the new distribution in a separate directory; copy the existing TLS and
realm configuration and the current `cedar-03` theme, then install the listener and run `kc.sh build`
through `cedarcli dev copy-keycloak-listener` once the selected installation points there.
The image route instead consumes the listener from its captured Maven source; do not combine an
unpublished local listener with an older registry artifact and call that the same build.

### One production-data migration check

Read the actual production Keycloak/MySQL versions, auth nginx vhost and Keycloak configuration.
Take an access-restricted dump of `cedar_keycloak` and load it into an isolated scratch schema,
preserving the source database's exact default character set and collation. Matching table collations
alone is insufficient: migration temporary tables inherit the database default. Grant only the
intended Keycloak account access to the copy. This contains password hashes, emails and signing keys;
keep the dump, schema and any exported identifiers protected and delete the rehearsal copy afterwards.

Before starting the isolated server, remove SMTP configuration from the copy and disable the CEDAR
event listener there (or route callbacks to an isolated CEDAR stack). Otherwise a harmless-looking
login to the copy can call the live user server. Use separate loopback ports and a separate hostname,
and confirm the connection names the scratch schema. Run the target release, time migration and
inspect its log. Compare user, credential and identity-provider-link counts and all user identifiers
before and after. Have designated owners of long-standing accounts verify their own sign-in; do not
collect their passwords. Account-console login suffices for the password-format check.
This is the single data rehearsal; local integration tests and staging smoke are ordinary software
verification, not repeated production-data migrations.

### Existing-realm and server changes

- Set `hostname=https://auth.${CEDAR_HOST}` (the full public URL). A bare hostname in 26 adopts
  the request's scheme and port, so tokens obtained directly over local HTTP otherwise carry an
  issuer the services correctly refuse.
- Replace `proxy=reencrypt` with `proxy-headers=xforwarded`; verify nginx supplies the forwarded
  headers and retain `http-enabled=true` where it uses an HTTP upstream.
- On `cedar-angular-app`, `cedar-frontend-bridging` and `cedar-frontend-monitoring`, add the built-in
  **Nonce backwards compatible** (`oidc-nonce-backwards-compatible-mapper`) and **Session State
  (session_state)** (`oidc-session-state-mapper`) protocol mappers. Enable the session-state claim
  in access tokens, ID tokens, userinfo and introspection. Add each mapper only if missing.
- On those same clients enable **Exclude Issuer From Authentication Response**
  (`exclude.issuer.from.auth.response=true`). Legacy adapters otherwise leave `iss` in the callback
  fragment after a failed silent sign-in, then send that fragment as the next `redirect_uri`, which
  26 correctly refuses. Keep redirect-URI validation enabled. This compatibility option is deprecated;
  retire it when the browser adapters are upgraded, as the frontend roadmap tracks.
- Confirm `sub` is present for every browser client after the automatic `basic` client-scope
  migration. Verify nonce and session-state compatibility with real browser login and refresh.
- Keep admin calls on `admin-cli`; 26.8.2 adds its required `kc-admin-api` scope automatically.
  Verify the actual CEDAR user-summary/admin lookup rather than assuming token issuance proves access.
- Use the updated `cedar-03` theme and compare ordinary login, invalid credentials, registration and
  logout with the existing experience. Keep the classic parent; a redesign is not required.

### Staging acceptance

Use staging's existing realm and designated test accounts. Record the Java build identity, listener
hash, Keycloak version, database version and schema, frontend build identities, and image digest
where applicable; promote these same tested artifacts. First verify the adapter-free service build
against 22, then repeat the following against 26 after applying the existing-realm changes above and
restarting the microservices. The isolated production-data check above remains a separate prerequisite
for production promotion, not another staging software rehearsal.

- In Chromium, Firefox and WebKit, exercise Workspace, the Template Designer, the legacy Template
  Editor, Monitoring and Bridging. Use fresh sessions, silent sign-in without an SSO cookie, sign-in
  with an existing SSO cookie, logout and re-entry. A failed silent sign-in must reach the login form
  without leaving `iss` in the next redirect URI. A refresh must preserve the route and unsaved input
  and retry the interrupted action once. Test expired-session recovery without changing realm-wide
  session policy, and verify a logged-out session cannot refresh.
- For each of the three browser clients, verify `sub`, `nonce` and `session_state` and the canonical
  `https://auth.<host>/realms/CEDAR` issuer. Any token obtained through an internal HTTP route must
  carry the same public issuer. Use only an already-authorized grant; do not enable password grants
  on public clients just to test them. Confirm invalid signatures and wrong issuers receive 401.
- With service clients initially cold, call the acceptance user's `/users/me/summary` on the user
  server through its deployment origin and require 200; repeat after token refresh. Confirm the
  matching login callback reaches CEDAR and no provisioning callback or transport error appears in
  the Keycloak log. Token issuance alone does not prove that the admin API or listener works.
- Compare fresh login, invalid-login and registration screens with the existing design. Register
  a disposable user and prove the CEDAR profile and home folder exist and are accessible. Create,
  save, reopen and clean up a test template and metadata instance; include an existing user's edit.
- Require `cedarcli native health --group microservices` and the deployment's frontend checks to
  pass, with TLS verification enabled. Retain the browser/API results and migration log with the
  build identities. Run `cedarcli test e2e` on the local test stack; do not aim its local credentials
  and fixture inventory at production as a substitute for deployment acceptance.

### Production acceptance

Complete staging acceptance and the production-copy migration check before the production window.
Keep the original installation and database intact and self-registration disabled while accepting
the upgraded copy. Compare all user identifiers and the user, credential and identity-provider-link
counts before opening registration; new acceptance accounts would otherwise obscure the comparison.

Use designated existing non-admin accounts, including a long-standing account, through the real
public frontend URLs. Verify fresh sign-in, SSO between applications, logout/re-entry and token
refresh across all three browser clients; do not shorten global token lifetimes or inject outages
in production. Repeat the user-summary admin lookup and inspect the corresponding CEDAR provisioning
callback. Verify the canonical HTTPS issuer, valid TLS, all microservice health checks and a small
acceptance artifact's save/reopen, then remove that artifact. Inspect the upgrade and application
logs for migration, authentication, admin-client and provisioning failures.

Do not reopen registration with a failed acceptance check. Back out while the original data remains
authoritative if an existing account cannot sign in or its identifier differs; resolve other failed
checks before accepting the deployment. Once these checks pass, reopen registration and verify one
designated new account's login, CEDAR profile and usable home folder. Record the account's fixture
disposition, accepted build/database identities, migration duration and results. A failure after new
accounts have been provisioned requires repair on 26 rather than returning to the old database.

### Cutover, verification and backout

1. Pass [staging acceptance](#staging-acceptance) and the isolated production-data migration check.
2. Stop Keycloak with `cedarcli native stop keycloak`, take the final dump and copy the database into
   a new schema with the original character set/collation. Retain the original schema and installation.
   Point the new installation's `keycloak.conf` `db-url-database` at that copy (or select the database
   through the established deployment profile); do not temporarily export a variable that the CLI
   will replace when it loads its profile.
3. Keep self-registration disabled during the verification window. Select the new installation,
   install its listener, and start it with `cedarcli native start keycloak`. Apply the existing-realm
   mappers above and run `cedarcli native restart microservices` to discard cached admin tokens from
   22, which lack 26.8.2's admin-API scope. Carry out [production acceptance](#production-acceptance),
   including identifier/count comparison, existing-account login, provisioning callback, user summary,
   token refresh and `cedarcli native health --group microservices`.
4. Back out during this window if existing accounts cannot sign in or identifiers differ: stop 26,
   select the untouched 22 installation and original database, and start it. Password/profile changes
   made during the window are lost; no restore into the migrated schema is attempted.
5. After acceptance, reopen registration, verify a disposable registration end to end, and record
   the accepted installation, database and build identities. Once new accounts have been provisioned
   in CEDAR, returning to the old database would orphan them: repair subsequent defects on 26.

## Gotchas

- **System `/tmp` may remain `noexec`.** The CLI's Maven and frontend build tasks use private
  executable workspaces under `$CEDAR_HOME/.cedar/build-tmp`. If that filesystem also forbids
  execution, select an executable location with `CEDAR_BUILD_TMPDIR`; the CLI probes it before
  running the task, and refuses a path that resolves beyond 60 characters, because a build's
  embedded MariaDB could not open its socket under one. Java's forked test JVMs receive the same temporary-directory setting, so
  embedded Redis tests do not require `--skip-tests` merely because `/tmp` is hardened.

- **Cached entry/config responses can outlive a rebuild.** Serve them with `no-store` and purge
  older CDN objects; see [cache invalidation](#cache-invalidation-for-cutover-and-rollback).
- **`cypher-shell` is on the `PATH`, not under `$CEDAR_NEO4J_HOME`.** The shared profile sets
  `CEDAR_NEO4J_HOME=/srv/cedar/neo4j/`, which does not exist on the production host, so
  `$CEDAR_NEO4J_HOME/bin/cypher-shell` fails. Connect as `cedar`, taking the credentials from the
  profile: `NEO4J_USERNAME="$CEDAR_NEO4J_USER_NAME" NEO4J_PASSWORD="$CEDAR_NEO4J_USER_PASSWORD" cypher-shell -a "bolt://$CEDAR_NEO4J_HOST:$CEDAR_NEO4J_BOLT_PORT"`.
- **Finish the app-DB migration before starting microservices.** Build before the outage; monitor
  Redis capacity while the separate log consumer is unavailable.
- **A host must reach its own public names.** Every server fetches the realm's signing keys from
  `https://auth.<host>`, so that request leaves the host and has to come back to it. Staging's load
  balancer, `cedr-stg-web-lb.stanford.edu`, resets any connection from `cedr-stg-app-07` back to
  itself. On that host, `/etc/hosts` therefore points every name on the staging certificate at
  127.0.0.1, where the host's own nginx serves it. Without that entry, a signed-in request needing
  fresh signing keys returns 503 and each server's `keycloak-signing-keys` check reports the
  connection reset. Puppet generates `/etc/hosts` there. The line was added by hand on 2026-10-29 and belongs
  in the host's Puppet configuration, so that a rebuilt host carries it. On any host behind such a
  load balancer, `getent hosts auth.<host>` must print `127.0.0.1`.

## What Each Non-Obvious Command Does

| Command | What it does |
|---------|--------------|
| `gocedar` / `goeditor` | cd to `$CEDAR_HOME` / to the template-editor frontend (profile aliases). |
| `cedarcli check versions --strict` | Verifies every repo reports the expected version (incl. the modifier) and that no checkout is behind its remote. |
| `cedarcli prod provision-artifact-key` | Creates or reuses the private service-key file on the native production application host; the launcher supplies it to artifact, resource and worker on their next start. Does not restart services. |
| `cedarcli dev copy-keycloak-listener` | Copies `cedar-keycloak-event-listener.jar` into Keycloak's `providers/`, then runs `kc.sh build` so Keycloak picks up the provider. |
| `cedarcli prod configure-frontends` | Writes `CEDAR_HOST` into the compiled `cedarDomain` in OpenView, Bridging, and Monitoring, from which each application derives its other URLs. Starts at each payload's single `main-*.js` and follows static and lazy imports: code splitting can move the setting into a shared `chunk-*.js`. Refuses missing imports or anything other than exactly one compiled value in the reachable modules, and changes none until all three payloads pass. Unreferenced old chunks cannot supply configuration. `cedarcli prod reset-frontends` restores the same configuration modules from Git. |
| `propagate-cee-release.mjs --check` | Verifies the CEE release and registry in each configured consumer's manifest and lockfile. |
| `cedarcli build server-frontends --server-payload` | Builds the static Template Editor, Workspace and Template Designer trees and writes their build identities. |
| `cedarcli release start` / `resume` | Versions and publishes Workspace and Designer with the other platform repositories; stable npm tarballs go to CEDAR Nexus. |
| `cedarcli build split-frontends --server-payload` | On a native host, refuses dirty split checkouts, names any locked Nexus tarball that is gone, runs `npm ci` and each application's own payload build, and writes the static payload identities nginx serves. |
| `gulp` (in template-editor) | Copies the pinned CEE bundle and builds that AngularJS host. |

## Split Frontend Cutover and Rollback (Migration Only)

This section applies only while `cedar-workspace` and `cedar-template-designer` are replacing the
production monolith. It does not authorize a cutover. Final hostnames, TLS, Keycloak clients, and the
deployment window must be approved first. The invariant is that **routing is the only cutover
action**: both extracted applications and the known monolith rollback target are already running,
and neither cutover nor rollback rebuilds an application or changes stored data.

### Local Route-Only Rehearsal

Run the automated routing rehearsal before preparing a staging change. It requires the monolith,
Workspace, and Designer to be listening locally on ports 4200-4202; they can be native development
servers or already-built local images.

```sh
cd "$CEDAR_HOME/cedar-docker-deploy/cedar-frontend"
./rehearse-routing-switch.sh
```

The script owns only disposable gateways on ports 4280 and 4282. It first proves Workspace ownership
of the canonical dashboard and instance routes, Designer ownership of its independent origin, and
exact path/query preservation through temporary HTTP 307 redirects for the three design route
families. It then swaps the complete canonical nginx configuration to the monolith and proves all
routes there. The canonical gateway must change identity, the Designer gateway must not, and every
application container ID or native PID must remain unchanged. The gateways are removed on exit.

This is a route-mechanics and rollback gate, not staging acceptance: it has no TLS or authentication
and makes no realm, hostname, production Compose, or data change.

### Evidence Required Before Routing Changes

- Record the monolith commit, version modifier, deployed bundle identity, and current nginx
  configuration as the rollback target.
- Save the accepted split deployment record from
  `cedar-development/ops/e2e/record-split-frontend-deployment.mjs`. Both sources must be clean and
  its source commits must match the commits approved for the window.
- Run `smoke:split:deployment` against the deployed hosts with expected commit variables pinned.
- Run `smoke:workspace:modern:full` with `CEDAR_BASE` and `CEDAR_DESIGNER_BASE` set to the deployed
  Workspace and Designer after the exact Keycloak callbacks and web origins are approved.
- Run `propagate-cee-release.mjs --check <CEE_VERSION>` and verify the Workspace-served CEE sha256
  equals the release artifact accepted for the window.
- Verify both certificates, REST CORS, sharing with both test users, old bookmark behavior, and the
  complete acceptance matrix in the migration plan.
- Keep the monolith process or static payload, its bundle, and its nginx include in place. A deployment
  that deletes or overwrites them is not cutover-ready.

### Route-Only Cutover

1. Generate the accepted native Workspace and Designer static trees and install their nginx virtual
   hosts without changing canonical public routing.
2. Probe their health, build-identity endpoints, and browser journeys directly.
3. Save the active nginx include and obtain its checksum. Prepare a second complete include for the
   split routes; do not edit a live include incrementally during the window.
4. Use temporary `302` or `307` compatibility redirects during migration. A cached `301` can outlive
   rollback and keep browsers pinned to the failed destination.
5. Install the split include, run `nginx -t`, and stop if validation reports anything other than
   success.
6. Reload nginx. Do not stop the monolith and do not rebuild either split application.
7. Purge the CDN entries listed below, then run the public smoke and old-bookmark checks. Record the
   resulting deployment ID and response headers with the window evidence.

### One-Step Rollback

Rollback immediately on authentication failure, an unavailable create/open/save path, incorrect
permissions, a broken exact return, missing production fixes, or any high-impact Workspace resource
operation defect.

1. Restore the saved monolith nginx include as one file.
2. Run `nginx -t`; only after it succeeds, reload nginx.
3. Purge the same canonical entry points and any compatibility redirect responses.
4. Run the ordinary monolith smoke, verify cold authenticated deep links, and confirm the recorded
   monolith source commit and any intended environment modifier are being served.
5. Leave the split payloads and evidence intact for diagnosis. Rollback is a routing reversal, not a
   destructive cleanup.

### Cache Invalidation for Cutover and Rollback

The split images serve `/index.html`, every `/config/` response, and
`/config/build-info.json` with `Cache-Control: no-store`; content-hashed JavaScript/CSS is immutable,
and stable fallback assets revalidate. Keep those policies at the public proxy and CDN. A prior
cached object can survive a header correction, so both cutover and rollback still require an
explicit purge.

Purge each affected public origin at least for `/`, `/dashboard`, `/index.html`,
`/config/version.js`, `/config/url-service.conf.json`, and `/config/build-info.json`, plus every old
route whose redirect target changed. Purge both the origin retaining the `cedar` hostname and any new
Designer origin. The CDN provider and credentials are deployment-environment details and must not be
committed here; record the purge request/result in the window evidence.

After the purge, use a cache-bypassing request and an incognito browser to verify:

- entry/config/build-identity responses carry `no-store` end to end;
- the served source commits and bundle SHA-256 values equal the accepted deployment record;
- no permanent redirect was cached for a migration route; and
- a second cold load returns the same application ownership and version.

# CEDAR Production Deploy Runbook

Release-specific prerequisites, database migrations, post-deploy verification, Keycloak
maintenance, split-frontend cutover/rollback and host gotchas for native staging and production servers.

For the routine staging and production deployment sequence (automated `cedarcli deploy` or manual
pull/build/restart), use [DEPLOYMENT-RUNBOOK.md](DEPLOYMENT-RUNBOOK.md). Cut releases first using
[RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md); local stack operation is in
[BACKEND-RUNBOOK.md](BACKEND-RUNBOOK.md).

> Replace `youruser@<prod-app-host>` and `<prod-log-db-host>` with the target hosts. Never commit
> credentials or raw migration SQL into this file.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Run a routine staging or production release | [Staging and production checklist](DEPLOYMENT-RUNBOOK.md) |
| Review active release-specific prerequisites | [Release-specific prerequisites](#the-sequence) |
| Deploy standalone value constraints and backfill references | [Standalone value constraints](#first-deployment-with-standalone-value-constraints), [reference backfill](#backfill-value-constraint-references) |
| Move NCI caDSR under the CDE category | [CDE category](#nest-nci-cadsr-under-the-cde-category) |
| List older copies and drafts among the artifacts an element affects | [Inclusion links](#rebuild-inclusion-links-after-upgrading-from-3012-or-earlier) |
| Let people search value constraints and fields by a listed answer | [Listed answers](#record-listed-answers-after-upgrading-from-3013-or-earlier) |
| Let people search and sort names without accents | [Names without accents](#search-and-sort-names-without-accents-after-upgrading-from-3013-or-earlier) |
| Stop the Back button from needing two presses | [Keycloak's cookie check](#keep-the-cookie-check-out-of-the-browsers-history) |
| Upgrade Keycloak to the version 3.0.15 starts | [Keycloak 26.8.4](#upgrade-keycloak-to-2684-before-it-next-starts) |
| Verify CEE pins and rebuild host payloads | [CEE host verification and rebuild](#6--verify-and-rebuild-every-cee-host-to-the-intended-version) |
| Run App MySQL, Log DB or log-aggregation rollout steps | [Database migrations](#7--database-migrations), [log aggregation & pruning](#log-aggregation-backfill-and-pruning-rollout) |
| Verify a completed deployment | [Verify](#verify) |
| Check the active database or rotate CEDAR keys | [Native Keycloak baseline](#native-keycloak-baseline) |
| Recover or migrate a retained 22 installation | [Keycloak 22 to 26.8.2](#keycloak-22-to-2682) |
| Switch or roll back split-frontend routing | [Split frontend cutover and rollback](#split-frontend-cutover-and-rollback-migration-only) |
| Check host-specific caveats | [Gotchas](#gotchas) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## Deployment Model

Native servers build released `main` checkouts in place. Build Java and frontend payloads before
stopping Java so the outage between `cedarcli native stop microservices` and
`cedarcli native start microservices` stays short, and rebuild every served CEE host (including
Workspace and the monolith during migration).

Plan migrations for both the app database and the separate log database. Log writes queue through
Redis, so a log-DB migration can precede the application outage; monitor queue and disk headroom
while the worker consumer is paused.

<a id="the-sequence"></a>

## Release-Specific Prerequisites and Migrations

Review every applicable section below before running the
[deployment checklist](DEPLOYMENT-RUNBOOK.md).

### Install JDK 21 Before the First Java 21 Deployment

CEDAR services compiled for Java 21 do not start on Java 17. Each native host therefore needs JDK 21
before its first deployment of a release built for it. Java 17 can stay installed beside it.

1. Install a headless JDK 21, for example `openjdk-21-jdk-headless` on Ubuntu 24.04.
2. Point the `cedar` user's `JAVA_HOME` at it in `~cedar/.bash_profile`. The CLI takes that value as
   the host's choice, and the native controller refuses a value that is not JDK 21. Change the line
   in Puppet where Puppet manages the file.
3. Confirm that the new truststore holds the issuer of the host's Keycloak certificate. A private
   authority imported into the Java 17 truststore is absent from the new one.
4. Start a new login shell and run `cedarcli check toolchain`.

Neo4j 5.26 and OpenSearch 2.19 run on Java 17 or 21 and need no change for this deployment. Keycloak
26.8.2 runs on either too, and the CEDAR event listener is compiled for Java 8. The deployment runs
`kc.sh build` on JDK 21, so start Keycloak on JDK 21 as well. Starting that build on Java 17 is
untested. If Keycloak's service unit sets its own `JAVA_HOME`, change it there.

`cedarat` runs the `java` on `PATH` and ignores `JAVA_HOME`. Where the system `java` is still 17, run
`export PATH="$JAVA_HOME/bin:$PATH"` in the shell before any `cedarat` command.

Rolling back to a release built for Java 17 also needs `JAVA_HOME` moved back.

### First deployment with standalone value constraints

Existing users have permissions stored on their profiles. Updating the application alone leaves
those profiles unchanged, even when write switches remain off. Use the admin tool built from the
same release as the services, and keep definition and binding writes off until verified.

1. Pause writers and verify backups of MongoDB and Neo4j. An incomplete artifact export cannot serve
   as the backup.
2. Run `cedarat artifactServer-initDB` and confirm all five artifact collections pass the index
   checks. Resolve any duplicate identities or predecessor links before continuing. For existing
   catalogs, also [populate the reference indexes](#backfill-value-constraint-references).
3. Run `cedarat userProfile-upgradeValueConstraintPermissions` to count affected accounts, review
   the count, then add `--apply`. The upgrade adds value-constraint permissions matching each
   creator's field permissions without altering roles or unrelated permissions. Repeat the count and
   require zero pending accounts.
4. Restart the services to refresh cached permissions. Verify artifact store health and check the
   [disabled-write behavior](TESTING-RUNBOOK.md#reusable-value-constraints) on staging. Qualify
   write-enabled workflows on an isolated catalog before enabling them.
5. On staging, exercise the failure paths automated journeys do not cover: revoke a permission and
   confirm the next write is refused, edit one value constraint from two sessions and confirm the
   second save reports the conflict, retry a write whose response was lost and confirm it creates
   nothing twice, and interrupt a publication and confirm recovery. Restore the MongoDB and Neo4j
   backups into a scratch environment, rebuild the search index, and confirm value constraints,
   bindings and search results match the source.

### Backfill value constraint references

After upgrading an existing store or importing older artifacts, run the admin tool from the same
build as the artifact server. MongoDB index creation and OpenSearch rebuilds do not populate missing
reference lists.

1. Confirm the target database and backup. Run `cedarat artifactServer-backfillValueConstraintReferences`
   for a read-only count of eligible and unreadable documents (reads full bodies of unrecorded
   fields, elements, templates and value constraints; schedule outside peak hours).
2. Run `cedarat artifactServer-backfillValueConstraintReferences --apply`. This creates missing
   indexes and sets only the internal reference list on documents whose MongoDB identity, public
   identifier and storage revision still match; it never changes instance answers or ETags.
3. Repeat the report and confirm both counts are zero. Retry after an interrupted run or concurrent
   updates. Inspect server logs for unreadable references and repair affected artifacts separately
   (they stay on the full-document lookup path; deletion still uses the authoritative scan).

### Nest NCI caDSR Under the CDE Category

From 3.0.12, CEDAR groups Common Data Element classifications under a top-level `CDE` category, and
`NCI caDSR` belongs beneath it. Deploying the release does not move an existing `NCI caDSR` category.
Categories keep working in the old position, so make this change after the deployment, with the
services running. Use the admin tool from the deployed release, as `cedar`, on JDK 21.

1. Check whether the top level already has a category named `CDE`. The task adopts that category as
   the parent of `NCI caDSR`, so review it with its owner first.
2. Run `cedarat graphDb-createCaDSRObjects`. It creates `CDE` if needed and moves `NCI caDSR` under
   it, keeping that category's identifier and subcategories. It also completes the `cadsr-admin`
   account's CEDAR user record, home folder and manager role. The realm must hold a `cadsr-admin`
   user. Without one the task prints an error and changes nothing. Read the output for `ERROR` as
   well as the exit status, because one account failure still exits with 0. A second run changes
   nothing.
3. Open the category tree and confirm that `NCI caDSR` is under `CDE`.
4. On 3.0.12, first make the checks in
   [Before an Index Rebuild on 3.0.12](#before-an-index-rebuild-on-3012). Then run
   `cedarat search-regenerateIndex`. The index stores each artifact with every category above it,
   so until the rebuild a filter by `CDE` misses artifacts filed under `NCI caDSR` before the move.
   The command returns once the resource server has queued the rebuild. When the rebuild has
   finished, filter by `CDE` and confirm that those artifacts appear.

### Seed the Default Category Hierarchy

Fresh installations create the six-root default category hierarchy (`CDE`, `Curation & Collections`,
`Domain`, `Metadata Scope`, `Programs & Consortia`, and `Standards & Frameworks`) during
`cedarat graphDb-createGlobalObjects`. Upgrading an existing deployment does not add new categories
automatically. To populate them on a running deployment, use the admin tool from the deployed
release, as `cedar`, on JDK 21:

1. Run `cedarat graphDb-seedDefaultCategories`. It creates only missing categories from the
   packaged catalog (`cedar-default-categories.yml`) and grants `Everyone` the Classifier role on
   newly created level-2 open categories (`Domain`, `Metadata Scope`, and `Standards & Frameworks`),
   while leaving level-1 roots and curated branches Viewer-only for `Everyone`. Existing categories
   (including `CDE` and `NCI caDSR`) keep their names, descriptions, owners and permissions. A
   second run reports `0 created` and changes nothing.
2. To add deployment-specific branches (for example consortia under `Programs & Consortia`), pass
   `cedarat graphDb-seedDefaultCategories --file <path>` with a custom YAML catalog.
3. Open Workspace's **Categories** page and confirm the six top-level roots appear with the
   expected roles. Because no existing artifact attachments change, no OpenSearch reindex is needed.

### Rebuild Inclusion Links After Upgrading From 3.0.12 or Earlier

CEDAR lists the templates and elements affected by a change to an element from inclusion links in
Neo4j. Releases up to 3.0.12 record no links for a copy or a draft until its first save, so a change to
an element is not offered to it. Later releases record them at once. Upgrading does not add the missing
links. Rebuild them once, after the upgraded services are running:

1. On the application host, as `cedar`, start the rebuild. It calls the worker directly:

   ```bash
   curl -s -D- -X POST http://localhost:9011/command/regenerate-inclusion-subgraph \
     -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY"
   ```

2. Poll the returned `Location` on the same port with the same header until the job reports `COMPLETE`.
3. Review `unreadableArtifacts` in the answer. The links of those artifacts did not change.

The rebuild reads every template and element and writes only the links. A second run is harmless.

### Record Listed Answers After Upgrading From 3.0.13 or Earlier

A search for `[pv]` and an answer finds the value constraints and fields that list the answer.
Releases up to 3.0.13 record no answers in the search index. They also leave out any artifact whose
description is longer than 32,766 bytes, because OpenSearch refuses the document. The mapping that
corrects both applies only to a new index.

[Rebuild the search index](BACKEND-RUNBOOK.md#the-redis-queues-and-where-failed-permission-events-go) once, after the upgraded services are
running. Then search the value constraints for an answer that a known list holds. Until the rebuild
finishes, an answer search returns only what was saved since the upgrade. Other searches are
unaffected.

### Search and Sort Names Without Accents After Upgrading From 3.0.13 or Earlier

A search for `etude` finds an item named `Étude`, and a list of search results places that name among
the names that start with E. Both need a mapping that applies only to a new index. The rebuild for
[listed answers](#record-listed-answers-after-upgrading-from-3013-or-earlier) covers this too, so one
rebuild is enough. Until it finishes, a search still tells `etude` from `Étude`, and everything else
works.

Start the rebuild only after the resource server has been upgraded. Up to 3.0.13 the rebuild can use
all the memory Neo4j allows for transactions, because finding each item's folder can read the whole
folder tree. The job then ends as `FAILED`, the log names `dbms.memory.transaction.total.max`, and the
old index stays in service. This was seen on a workstation holding 77,000 items.

### Search What Is Shared by Name and with Everyone After Upgrading From 3.0.13 or Earlier

Shared with Me lists what a user was given by name or through a group, also where Everyone may view it.
The listing needs no migration. A search of it reads the role from the search index, and releases up to
3.0.13 leave a Viewer role out of the index where Everyone may view the resource. The rebuild for
[listed answers](#record-listed-answers-after-upgrading-from-3013-or-earlier) records it. Until that
rebuild finishes, a search of Shared with Me misses those resources. It can also return resources that
Everyone was given more than Viewer on, because the old index names every user on them.

### Before an Index Rebuild on 3.0.12

A small OpenSearch heap can stop a search index rebuild on 3.0.12. The fault is corrected in 3.0.13. A
rebuild that stops leaves the old index in service.

The rebuild writes 1,000 documents in one request, which can exceed 40 MB. OpenSearch refuses such a request
when its heap is nearly full, and the resource-server log then shows `circuit_breaking_exception`.
Production's rebuild failed with a 512 MB heap and finished with 2 GB. Check the heap with
`curl -s 'http://localhost:9200/_cat/nodes?h=heap.max'`. To raise it, put `-Xms2g` and `-Xmx2g` in a file
under `/etc/opensearch/jvm.options.d/`, keep that file in Puppet, and restart OpenSearch.

### Provision the Artifact Service Key Before the Backend Deployment

On a new native application host (or when verifying an existing one), run as `cedar`:

```bash
cedarcli prod provision-artifact-key
```

This creates `$CEDAR_HOME/.cedar/secrets/artifact-service.sh` (`0600`) with a random service key, or
keeps the existing key on later runs. It never prints the key, requires native mode with the
`server` profile, and refuses to create a competing file when an external provider supplies the key.
The native launcher passes the key only to artifact, resource and worker on their next start; it
does not restart them. Never paste the key into `set-env-internal.sh`, copy a development key to
production or enter it in a browser.

Use separate keys for staging and production. If artifact, resource and worker run on different
hosts, distribute the same environment's key through your secret provider rather than initializing
different keys per host. The separate log database host needs no artifact key. Later rotation
follows [the rotation and rollback procedure](BACKEND-RUNBOOK.md#deploying-and-rotating-the-artifact-service-key).

### Neo4j Lock Acquisition Limit

Every environment sets `db.lock.acquisition.timeout=30s` in `neo4j.conf` (`/etc/neo4j/neo4j.conf` on
Debian staging/production; both hosts have carried it since late 2026, and Puppet-managed hosts must
keep it in Puppet so it is not overwritten). On a new host, add the line, restart Neo4j during an
outage, and verify as `cedar`:

```bash
NEO4J_USERNAME="$CEDAR_NEO4J_USER_NAME" NEO4J_PASSWORD="$CEDAR_NEO4J_USER_PASSWORD" \
  cypher-shell -a "bolt://$CEDAR_NEO4J_HOST:$CEDAR_NEO4J_BOLT_PORT" \
  "SHOW SETTINGS YIELD name, value WHERE name = 'db.lock.acquisition.timeout' RETURN name, value"
```

See [When a Graph Write Waits for a Lock](BACKEND-RUNBOOK.md#when-a-graph-write-waits-for-a-lock)
for runtime behavior once the limit is active.

### Keep the Cookie Check Out of the Browser's History

A sign-in host set up before 3.0.14 serves Keycloak's cookie check unchanged, and the next press of Back
after a page load can then appear to do nothing. Staging and production have had the fix since 2026-12-29.
Another native host needs one `location` block in its sign-in site. Copy it from
[the repository's copy of staging's site](../os-mirror/staging-ubuntu/etc/nginx/sites-enabled/server-auth.inc.conf)
to the host's own file, above `location /`, with the upstream name that file already uses. Then
[test and reload nginx](DEPLOYMENT-RUNBOOK.md#when-to-reload-nginx). It needs no other part of the release
and can go in at any time. The host has it when this prints `window.location.replace("step2.html");`:

```bash
curl -s https://auth.metadatacenter.org/realms/CEDAR/protocol/openid-connect/3p-cookies/step1.html | grep step2.html
```

[Keycloak's cookie check](BACKEND-RUNBOOK.md#keycloaks-cookie-check-and-the-back-button) explains the rule.

### Upgrade Keycloak to 26.8.4 Before It Next Starts

From 3.0.15 the native controller starts only the Keycloak version that
`cedar-cli/org/metadatacenter/release_support/toolchain.json` declares, 26.8.4. A deployment leaves
Keycloak running, so a host on 26.8.2 still deploys 3.0.15. The next start of Keycloak there is
refused, including the start after a reboot, and every service then fails its `keycloak-signing-keys`
check. Staging and production moved to 26.8.4 on 2026-12-29. Follow these steps on any native host
still on 26.8.2.

The same declaration names MySQL 8.4 and Redis 7.2.17, which neither host runs, so
`cedarcli native start infra` and `cedarcli native start all` refuse on both. Start Keycloak with
`cedarcli native start keycloak`, which checks only Keycloak's version.

The upgrade migrates the realm database in place. On each host it applied one schema change, and
Keycloak started in about 6 seconds. Production's sign-in was down for 16 seconds, because the new
installation was prepared while the old one ran. The schema keeps its name, so `keycloak.conf` needs
no change. Work as `cedar` in a login shell, with `JAVA_HOME` exported as JDK 21 and its `bin` first on
`PATH`:

1. Confirm that `$CEDAR_KEYCLOAK_HOME` holds 26.8.2 and note the schema its `conf/keycloak.conf`
   selects in `db-url-database`.
2. Download `keycloak-26.8.4.tar.gz` from Keycloak's GitHub releases. Stop unless its SHA-256 equals
   `keycloakSha256` in `toolchain.json`.
3. Extract it beside the current installation. Copy `conf/keycloak.conf`, `themes/cedar-03` and
   `providers/cedar-keycloak-event-listener.jar` into it. Compare `conf/cache-ispn.xml` with the new
   default, and stop to review any difference.
4. Stop Keycloak with `cedarcli native stop keycloak` and confirm that its process has exited.
5. Record the counts of users, credentials and identity-provider links in the schema, and a SHA-256
   digest of the sorted user identifiers. Dump the schema with `mysqldump --single-transaction
   --no-tablespaces` as the Keycloak database user, into a file under `$CEDAR_HOME/.cedar/` with mode
   0600.
6. Rename the current installation to `keycloak-26.8.2` and the new one to `keycloak`. The profile
   always selects `$CEDAR_HOME/keycloak`.
7. Run `cedarcli dev copy-keycloak-listener`, then `cedarcli native start keycloak`.
8. Confirm that the console log reports `Keycloak 26.8.4 on JVM`, that `cedarcli check toolchain`
   finds 26.8.4, and that the counts and the digest match step 5. Then run
   `cedarcli native health --group microservices`.

If a step before the rename fails after the stop, restart 26.8.2 with
`$CEDAR_UTIL_BIN/services-generic/startkeycloak.sh`, because the controller refuses to start it.

To back out, stop 26.8.4 and restore the dump into the schema before starting the retained
`keycloak-26.8.2`. Never start 26.8.2 against a schema that 26.8.4 has opened.

### OpenSearch Request Statistics

Compare the running OpenSearch version with the approved version and inspect the current setting
before interpreting logs (a persistent override survives patch upgrades):

```bash
curl -fsS 'http://localhost:9200/_nodes?filter_path=nodes.*.version'
curl -fsS 'http://localhost:9200/_cluster/settings?include_defaults=true&flat_settings=true' \
  | tr ',' '\n' | grep request_stats_enabled
```

With request statistics enabled, OpenSearch 2.19.1 can log `SearchPhaseName.CREATE_PIT` at both ends
of a search phase; [local verification](BACKEND-RUNBOOK.md#opensearch-pit-statistics) on 2.19.9
found no recurrence with either setting. Leave existing settings in place during upgrades, confirm a
deep search succeeds and check for warnings. On an affected older build, setting persistent
`search.request_stats_enabled` to `false` suppresses the listener without a restart.

<a id="6--verify-and-rebuild-every-cee-host-to-the-intended-version"></a>

### Verify and Rebuild Every CEE Host to the Intended Version

CEE pin propagation belongs in source control before deployment (see
[NPMJS-RELEASE-RUNBOOK.md](NPMJS-RELEASE-RUNBOOK.md#propagate-a-stable-cee-release)); never
hand-edit a package manifest on a server. Before building frontends, verify every consumer declared
in [frontend-train.json](build/frontend-train.json) against the release's CEE version:

```bash
read -r -p 'CEE version for this release: ' CEDAR_CEE_VERSION
node "$CEDAR_HOME/cedar-development/ops/release/propagate-cee-release.mjs" --check "$CEDAR_CEE_VERSION"
```

Where Template Editor, Workspace and Template Designer coexist, build all three with
`cedarcli build server-frontends --server-payload` as shown in the
[deployment checklist](DEPLOYMENT-RUNBOOK.md#build-while-the-services-are-running) (requires exact
HTTPS origins and `CEDAR_FRONTEND_BEHAVIOR=server`). On a monolith-only host or a release predating
`server-frontends`, fall back to:

```bash
cd "$CEDAR_HOME/cedar-template-editor" && npm ci && npx gulp
# Only where Workspace and Designer are also deployed:
cedarcli build split-frontends --server-payload
```

Omitting the split payload build on a host that serves Workspace and Designer is a deployment
failure. Compare the served CEE bundle SHA-256 against the release artifact before changing routes.

<a id="7--database-migrations"></a>

### Database Migrations

Inspect the target schema and the release's migration set before restarting services. Messaging,
monitor and worker validate their schemas at startup and refuse to listen if a mapped table or
column is missing (logs name the gap). Validation does not check indexes, so missing indexes slow
queries without stopping startup. Run DDL changes by hand after establishing algorithm, locking
behavior, disk headroom and duration on a production-sized copy.

**Never export `CEDAR_MYSQL_SCHEMA_ACTION=update` on a server** to bypass a validation failure:
Hibernate would run DDL synchronously before Jetty binds and block monitor/worker startup for the
duration of a table copy. On staging, check whether the log schema shares a MySQL instance with app,
messaging or Keycloak so migration/backfill load does not starve those services. Leave log
aggregation, backfill and pruning disabled until their separate rollout checks pass.

- **MySQL / MariaDB TLS trust and timezone (before restarting `messaging`, `monitor`, `worker`):**
  Both `messagingServer` and `dbLogging` default to `sslMode=VERIFY_CA`,
  `allowPublicKeyRetrieval=false`, and `serverTimezone=UTC`. Before restarting those three services:
  1. Confirm the MySQL (`cedar_messaging`) and MariaDB (`cedar_log`) server certificates are valid
     and signed by a CA in the host JVM's default truststore, or configure
     `CEDAR_MYSQL_TRUSTSTORE_URL`, `CEDAR_MYSQL_TRUSTSTORE_PASSWORD`, and
     `CEDAR_MYSQL_TRUSTSTORE_TYPE` in `set-env-internal.sh`. Leave `CEDAR_MYSQL_SSL_MODE` unset
     (or `VERIFY_CA` / `VERIFY_IDENTITY`) and `CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL` unset (or
     `false`).
  2. On deployments carrying pre-upgrade `log_request`/`log_cypher` rows stored in Pacific time,
     confirm `export CEDAR_MYSQL_SERVER_TIMEZONE="America/Los_Angeles"` is set in
     `set-env-internal.sh` so historical timestamps do not shift by 7–8 hours.
- **Application-log receipt ledger:** When upgrading a worker that predates `log_event_receipt`,
  follow the [application-log ledger rollout](BACKEND-RUNBOOK.md#application-log-persistence-and-rollout):
  create and verify the additive table before startup, stop old consumers before starting the new
  worker, and keep receipts across raw-log pruning.
- **App MySQL (on the app host, as root):** start MySQL if needed, then apply the release's
  migration SQL from the release migration set.
- **Log DB (separate host; no app downtime):** the log DB may not be reachable directly from the
  prod app host — connect from an approved host (hopping from staging if needed):
  ```bash
  ssh youruser@<prod-log-db-host>
  # apply the release's log-DB migration SQL here
  ```
- **Pre-3.0.3 self-hosted Neo4j upgrades:** Staging and production completed the legacy role
  relationship migration (`CANREAD`/`CANWRITE`/`CANATTACHCATEGORY`/`CANWRITECATEGORY` →
  `VIEWER_ROLE`/`CLASSIFIER_ROLE`/`EDITOR_ROLE`/`MANAGER_ROLE`) in December 2026, and releases after
  3.0.3 no longer read the legacy types. Older self-hosted installations must upgrade through 3.0.3,
  migrate the four relationship types once with no pre-3.0.3 writers running, and rebuild the search
  index before advancing past 3.0.3.

### Log Aggregation, Backfill and Pruning Rollout

Log aggregation, backfill and pruning run asynchronously inside `cedar-worker-server` against the
separate log database and ship disabled (`CEDAR_LOG_LIVE_AGG_ENABLED`,
`CEDAR_LOG_BACKFILL_ENABLED`, `CEDAR_LOG_PRUNE_ENABLED`; tuning defaults live in
`bin/templates/set-env-internal.sh`). Re-source the profile and restart `worker` after any change.

- **Pre-checks:** Verify log-DB disk headroom (`information_schema.tables` total GB vs `df -h`)
  and confirm retention, replication and PITR obligations before enabling pruning. Keep the
  existing JDBC timezone (`America/Los_Angeles`); do **not** force `hibernate.jdbc.time_zone=UTC`
  on an existing log database or historical queries shift by 7–8 hours. On databases created before
  the `TEXT` column fix, confirm `agg_cypher_query_catalog.runnableSample` and
  `interpolatedSample` are `TEXT` rather than `TINYTEXT` (`ALTER TABLE agg_cypher_query_catalog
  MODIFY runnableSample TEXT, MODIFY interpolatedSample TEXT;`), or queries over 255 characters
  fail aggregation batches.
- **Phase 1 — Live aggregation (`CEDAR_LOG_LIVE_AGG_ENABLED=true`):** Catches up settled
  post-rename days into `agg_*_hourly`, `agg_request_user_hourly`, `agg_cypher_query_catalog` and
  daily top-50 slow/error outlier tables. Live aggregation is a hard prerequisite for pruning,
  because `LogPruneJob` only deletes rows with `aggregatedAt IS NOT NULL`.
- **Phase 2 — Historical backfill (`CEDAR_LOG_BACKFILL_ENABLED=true`):** Use conservative
  production settings (`CEDAR_LOG_BACKFILL_BATCH=1000`, `CEDAR_LOG_BACKFILL_PAUSE_MS=2000`, and an
  off-peak `CEDAR_LOG_BACKFILL_WINDOW_UTC`). The job drains `log_request_pre284` first and
  `log_cypher_pre284` second (never index `*_pre284`), capturing one-time top-500 outliers. After
  each table logs `READY_TO_DROP`, parity-check `rowsIn`, `DROP TABLE` to reclaim OS disk space,
  and turn `CEDAR_LOG_BACKFILL_ENABLED` back off once both finish.
- **Phase 3 — Pruning (`CEDAR_LOG_PRUNE_ENABLED=true`):** Enable only after rollups are verified
  and pre-upgrade parity is settled (conservative settings: `CEDAR_LOG_PRUNE_RETENTION_DAYS=30`,
  `CEDAR_LOG_PRUNE_BATCH=1000`, `CEDAR_LOG_PRUNE_PAUSE_MS=2000`). Check eligible rows first:
  ```sql
  SELECT COUNT(*) AS prunable FROM log_request
  WHERE aggregatedAt IS NOT NULL AND requestTime < DATE_SUB(UTC_TIMESTAMP(), INTERVAL 30 DAY);
  -- log_cypher uses logTime instead of requestTime
  ```
- **InnoDB disk caveat:** Batched `DELETE` returns freed pages to the InnoDB tablespace, **not**
  to the filesystem (`df` does not shrink). Pruning caps future growth; reclaiming OS disk space
  requires `DROP TABLE` (such as `*_pre284`), `OPTIMIZE TABLE`, or future daily-partition drops.

## Verify

Run after [restarting microservices](DEPLOYMENT-RUNBOOK.md#restart-and-verify):

- `cedarcli native status` — all Java services up on `current` binaries.
- `cedarcli native health --group microservices` — every Java service passes (servers serve static
  frontends via nginx and do not run frontend dev servers; each server's `keycloak-signing-keys`
  check fetches `https://auth.<host>` and fails if the host cannot reach it).
- `cedarcli check versions --strict` — expected version/modifier, no checkout behind its remote.
- Confirm `CEDAR_MYSQL_SCHEMA_ACTION` is absent or `validate`.
- Confirm `CEDAR_MYSQL_SSL_MODE` is absent or `VERIFY_CA` / `VERIFY_IDENTITY`, and
  `CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL` is absent or `false`. Confirm `messaging`, `monitor` and
  `worker` health checks pass over verified TLS and (on deployments with pre-upgrade Pacific-time
  log rows) `CEDAR_MYSQL_SERVER_TIMEZONE="America/Los_Angeles"` is active in the profile.
- Confirm `CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS` is absent or `false`. Never enable the dev bypass on a
  server; install the issuer CA in the JVM truststore and fix the hostname instead.
- Check CEDAR provider selection, certificate validity and the private rotation record against
  [Realm key rotation](#realm-key-rotation). Key metadata alone cannot establish provenance.
- With signing-key caches cold, sign in through `cedar-angular-app` as a designated non-admin
  acceptance user and call that user's `/users/me/summary` with the fresh bearer token (200
  proves both JWKS verification and the Keycloak admin-client lookup).
- Confirm the same login triggers one matching provisioning callback and inspect Keycloak logs for
  the test interval: any `CEDAR user provisioning callback failed` line or callback transport error
  fails deployment.
- Load the monolith and (while migration is active) Workspace in fresh incognito sessions; confirm
  both serve the intended CEE hash and can create/edit a disposable instance.

## Native Keycloak baseline

On 2026-12-23 both native deployments moved directly from 22.0.4 to 26.8.2 on Java 17 and
MySQL 8.0.46. CEDAR stayed on 3.0.11. Registration is open on both. Check the selected
installation, its `conf/keycloak.conf` setting `db-url-database`, the running server's database
connection and the schema's migration version before backup, restore or restart. The profile
alone can still identify the old database.

Both deployments [moved to 26.8.4](#upgrade-keycloak-to-2684-before-it-next-starts) on Java 21 on
2026-12-29, on the same schemas, whose names still read 2682. Each keeps 26.8.2 as
`$CEDAR_HOME/keycloak-26.8.2`, and the dump taken before the upgrade under
`$CEDAR_HOME/.cedar/keycloak-2684-upgrade-20261229/`.

| Environment | Active schema | Time to start on the migrated copy | Browser coverage |
| --- | --- | --- | --- |
| Staging | `cedar_keycloak_2682_stg` | 12.6 s | Five applications in Chromium, Firefox and WebKit |
| Production | `cedar_keycloak_2682_prod` | 14.7 s | Five applications in two Chromium sessions |

Production took 26.9 s from stop to discovery. User identifiers and user, credential and
federated-link counts matched on both copies. The isolated production rehearsal passed with
an existing account and its copy was removed. Staging exercised a disposable registration
and disabled the account afterwards. Production checked the form only by operator choice.
Keep untested cases separate from these results in the [backend roadmap](BACKEND-ROADMAP.md).

**Recovery.** Each host retains the original `cedar_keycloak` schema and the 22.0.4 installation
with its matching listener and final SQL dump under the protected upgrade directory. Restrict
the dump to its owner (0600) and keep it outside Git. Prefer repair on 26. Before recovery from
22, stop writes, account for all subsequent registrations, credential changes and identity links,
and review the earlier keys. Restoring that snapshot can reintroduce retired providers. Never
start 22 against a schema opened by 26. Routine deployments must preserve the schema selection.

### Realm key rotation

The December rotation applied to **CEDAR** on each host. Each has one active RS256 signer with
a certificate valid through December 2036. The expired signing certificates were retired.
The inherited HS256 and AES providers differed from the July 2023 export, but their generation
after the August 2026 seed cleanup could not be established. Both were replaced on each host.
HS512 was absent from the stopped 22 snapshots and was retained. The master realm was unchanged.

1. Confirm the target realm and protect a current recovery copy. Inspect active and passive
   providers in Realm settings → Keys or with `kcadm.sh get keys -r CEDAR`. Compare selection
   and provider history with the last trusted inventory. Public JWKS exposes asymmetric public
   keys only. Check the signing certificate's validity separately from nginx TLS.
2. For each affected algorithm, create a generated provider at higher priority. Verify a
   distinct key is active for the intended use. Check RS256 against discovery, JWKS and a
   newly issued, verified token. Check symmetric selection through authenticated realm metadata.
   Never export secrets to prove rotation. Keep identifiers and evidence in protected records.
3. Plan for reauthentication. For routine rollover allow valid tokens to age out before removing
   their verification keys. Retire expired or exposed providers promptly after proving the
   replacement. Recheck selection and the absence of retired providers, including passive ones.
4. Run `cedarcli native restart microservices` to clear cached signing keys and admin sessions.
   The health probe alone leaves verifier caches intact. Run [Verify](#verify) across all eleven
   services. Check fresh login, provisioning callback, summary, refresh, logout and re-entry.
   Save and reopen a disposable instance in Workspace and the legacy editor. Track the returned
   identifier for PUT or POST, delete with the current ETag in `If-Match` and verify a 404.

## Keycloak 22 to 26.8.2

This procedure is for a retained 22 installation. Do not repeat the cutover or production
rehearsal on the [current deployments](#native-keycloak-baseline).

Use one direct upgrade; the [upgrading guide](https://www.keycloak.org/docs/latest/upgrading/index.html)
requires no intermediate release. Java 17 remains supported. Expect existing users to sign in again.
Database migrations run forward only: never point Keycloak 22 at a database 26 has opened.

First deploy the adapter-free Java services and verify login, a user-summary admin lookup and token
refresh against 22. This establishes that a Keycloak-only backout works. Build the listener against
the 26.8.2 host platform, including its provided-dependency check, and retain the old listener with
the old installation. Stage the new distribution in a separate directory; copy the existing TLS and
realm configuration and the current `cedar-03` theme, then install the listener and run `kc.sh build`
through `cedarcli dev copy-keycloak-listener` once the selected installation points there. The image
route instead consumes the listener from its captured Maven source; do not combine an unpublished
local listener with an older registry artifact and call that the same build.

### One production-data migration check

Read the actual production Keycloak/MySQL versions, auth nginx vhost and Keycloak configuration.
Take an access-restricted dump of `cedar_keycloak` and load it into an isolated scratch schema,
preserving the source database's exact default character set and collation. Matching table
collations alone is insufficient: migration temporary tables inherit the database default. Grant
only the intended Keycloak account access to the copy. This contains password hashes, emails and
signing keys; keep the dump, schema and any exported identifiers protected and delete the rehearsal
copy afterwards.

Before starting the isolated server, remove SMTP configuration from the copy and disable the CEDAR
event listener there (or route callbacks to an isolated CEDAR stack). Otherwise a harmless-looking
login to the copy can call the live user server. Use separate loopback ports and a separate
hostname, and confirm the connection names the scratch schema. Run the target release, time
migration and inspect its log. Compare user, credential and identity-provider-link counts and all
user identifiers before and after. Have designated owners of long-standing accounts verify their own
sign-in; do not collect their passwords. Account-console login suffices for the password-format
check. This is the single data rehearsal; local integration tests and staging smoke are ordinary
software verification, not repeated production-data migrations.

### Mixed MySQL collations on a 22 copy

The first staging attempt rolled back at `FK_GROUP_ORGANIZATION`. On both sources 91 of 92
tables used `latin1_swedish_ci` despite a database default of `utf8mb3_general_ci`. The new
`KEYCLOAK_GROUP.ORG_ID` inherited a different collation from `ORG.ID`. Staging also had nine
MyISAM tables, so a transactional dump alone could not ensure consistency. Stop writers first.

For this exact inventory, work on a fresh restored copy only. Preserve database defaults, engines,
column types, defaults, nullability and indexes. Set the table **default** on `KEYCLOAK_GROUP`
to `utf8mb3_general_ci` for new columns. Apply that character set and collation to these
existing columns only after checking the source definitions.

- `USER_ENTITY.ID`, `IDENTITY_PROVIDER.INTERNAL_ID`, `IDENTITY_PROVIDER_CONFIG.IDENTITY_PROVIDER_ID`
- `USER_ID` in `CREDENTIAL`, `FEDERATED_IDENTITY`, `USER_ATTRIBUTE`, `USER_CONSENT`,
  `USER_GROUP_MEMBERSHIP`, `USER_REQUIRED_ACTION` and `USER_ROLE_MAPPING`

Compare the sorted hexadecimal identifier values before and after. Stop on any difference.
Avoid a schema-wide conversion. Discard a partially migrated copy before retrying.

### Existing-realm and server changes

- Set `hostname=https://auth.${CEDAR_HOST}` (the full public URL). A bare hostname in 26 adopts the
  request's scheme and port, so tokens obtained directly over local HTTP otherwise carry an issuer
  the services correctly refuse.
- Replace `proxy=reencrypt` with `proxy-headers=xforwarded`; verify nginx supplies the forwarded
  headers and retain `http-enabled=true` where it uses an HTTP upstream.
- On `cedar-angular-app`, `cedar-frontend-bridging` and `cedar-frontend-monitoring`, add the
  built-in **Nonce backwards compatible** (`oidc-nonce-backwards-compatible-mapper`) and **Session
  State (session_state)** (`oidc-session-state-mapper`) protocol mappers. Enable the session-state
  claim in access tokens, ID tokens, userinfo and introspection. Add each mapper only if missing.
- On those same clients enable **Exclude Issuer From Authentication Response**
  (`exclude.issuer.from.auth.response=true`). Legacy adapters otherwise leave `iss` in the callback
  fragment after a failed silent sign-in, then send that fragment as the next `redirect_uri`, which
  26 correctly refuses. Keep redirect-URI validation enabled. This compatibility option is deprecated;
  retire it when the browser adapters are upgraded, as the frontend roadmap tracks.
- Confirm `sub` is present for every browser client after the automatic `basic` client-scope
  migration. Verify nonce and session-state compatibility with real browser login and refresh.
- Keep admin calls on `admin-cli`; 26.8.2 adds its required `kc-admin-api` scope automatically.
  Verify the actual CEDAR user-summary/admin lookup rather than assuming token issuance proves
  access.
- Use the updated `cedar-03` theme and compare ordinary login, invalid credentials, registration and
  logout with the existing experience. Keep the classic parent; a redesign is not required.

### Staging acceptance

Use staging's existing realm and designated test accounts. Record the Java build identity, listener
hash, Keycloak version, database version and schema, frontend build identities, and image digest
where applicable; promote these same tested artifacts. First verify the adapter-free service build
against 22, then repeat the following against 26 after applying the existing-realm changes above and
restarting the microservices. The isolated production-data check above remains a separate
prerequisite for production promotion, not another staging software rehearsal.

- In Chromium, Firefox and WebKit, exercise Workspace, the Template Designer, the legacy Template
  Editor, Monitoring and Bridging. Use fresh sessions, silent sign-in without an SSO cookie, sign-in
  with an existing SSO cookie, logout and re-entry. A failed silent sign-in must reach the login
  form without leaving `iss` in the next redirect URI. A refresh must preserve the route and unsaved
  input and retry the interrupted action once. Test expired-session recovery without changing
  realm-wide session policy, and verify a logged-out session cannot refresh.
- For each of the three browser clients, verify `sub`, `nonce` and `session_state` and the canonical
  `https://auth.<host>/realms/CEDAR` issuer. Any token obtained through an internal HTTP route must
  carry the same public issuer. Use only an already-authorized grant; do not enable password grants
  on public clients just to test them. Confirm invalid signatures and wrong issuers receive 401.
- With service clients initially cold, call the acceptance user's `/users/me/summary` on the user
  server through its deployment origin and require 200; repeat after token refresh. Confirm the
  matching login callback reaches CEDAR and no provisioning callback or transport error appears in
  the Keycloak log. Token issuance alone does not prove that the admin API or listener works.
- Compare fresh login, invalid-login and registration screens with the existing design. Register a
  disposable user and prove the CEDAR profile and home folder exist and are accessible. Create,
  save, reopen and clean up a test template and metadata instance; include an existing user's edit.
- Require `cedarcli native health --group microservices` and the deployment's frontend checks to
  pass, with TLS verification enabled. Retain the browser/API results and migration log with the
  build identities. Run `cedarcli test e2e` on the local test stack; do not aim its local
  credentials and fixture inventory at production as a substitute for deployment acceptance.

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
checks before accepting the deployment. Once these checks pass, reopen registration and, with explicit approval, verify one
designated new account's login, CEDAR profile and usable home folder. Record the account's fixture
disposition, accepted build/database identities, migration duration and results. A failure after new
accounts have been provisioned requires repair on 26 rather than returning to the old database.

### Cutover, verification and backout

1. Pass [staging acceptance](#staging-acceptance) and the isolated production-data migration check.
2. Stop Keycloak with `cedarcli native stop keycloak`, take the final dump and copy the database
   into a new schema with the original character set/collation. Check
   [mixed collations](#mixed-mysql-collations-on-a-22-copy) before first start. Retain the
   original schema and installation. Point the new installation's `keycloak.conf` `db-url-database` at that copy (or
   select the database through the established deployment profile); do not temporarily export a
   variable that the CLI will replace when it loads its profile.
3. Keep self-registration disabled during the verification window. Select the new installation,
   install its listener, and start it with `cedarcli native start keycloak`. Apply the existing-realm
   mappers above and run `cedarcli native restart microservices` to discard cached admin tokens from
   22, which lack 26.8.2's admin-API scope. Carry out [production acceptance](#production-acceptance),
   including identifier/count comparison, existing-account login, provisioning callback, user summary,
   token refresh and `cedarcli native health --group microservices`.
4. Back out during this window if existing accounts cannot sign in or identifiers differ: stop 26,
   select the untouched 22 installation and original database, and start it. Password/profile
   changes made during the window are lost; no restore into the migrated schema is attempted.
5. After acceptance, reopen registration, record the authorized registration checks, and record
   the accepted installation, database and build identities. Once new accounts have been provisioned
   in CEDAR, returning to the old database would orphan them: repair subsequent defects on 26.

## Gotchas

- **System `/tmp` may remain `noexec`.** The CLI's Maven and frontend build tasks use private
  executable workspaces under `$CEDAR_HOME/.cedar/build-tmp`. If that filesystem also forbids
  execution, set `CEDAR_BUILD_TMPDIR` to an executable path resolving to at most 60 characters (so
  embedded MariaDB can open its socket). Forked Java test JVMs inherit this setting, so embedded
  Redis tests do not need `--skip-tests` merely because `/tmp` is `noexec`.
- **Cached entry/config responses can outlive a rebuild.** Serve them with `no-store` and purge
  older CDN objects; see [cache invalidation](#cache-invalidation-for-cutover-and-rollback).
- **`cypher-shell` is on `PATH`, not under `$CEDAR_NEO4J_HOME`.** On production `/srv/cedar/neo4j/`
  does not exist; invoke `cypher-shell` directly as `cedar` with credentials from the profile:
  `NEO4J_USERNAME="$CEDAR_NEO4J_USER_NAME" NEO4J_PASSWORD="$CEDAR_NEO4J_USER_PASSWORD" cypher-shell -a "bolt://$CEDAR_NEO4J_HOST:$CEDAR_NEO4J_BOLT_PORT"`.
- **Finish app-DB migrations before starting microservices.** Build before the outage; monitor
  Redis capacity while the separate log consumer is unavailable.
- **A host must reach its own public names.** Every server fetches realm signing keys from
  `https://auth.<host>`. Staging's load balancer resets host-to-self connections, so `/etc/hosts`
  must map every name on the staging certificate to `127.0.0.1` (keep this in Puppet so rebuilds
  preserve it). On any host behind such a load balancer, `getent hosts auth.<host>` must return
  `127.0.0.1`, or signed-in requests return 503 and `keycloak-signing-keys` fails.
- **Do not remove the `schema.metadatacenter.org` nginx vhost without a replacement.** Artifacts use
  `https://schema.metadatacenter.org/core/` and `/properties/` as namespace URIs, and production
  nginx has no default vhost — removing that vhost causes requests to fall through to an unrelated
  CEDAR application instead of a deliberate response.

## Split Frontend Cutover and Rollback (Migration Only)

This section applies only while `cedar-workspace` and `cedar-template-designer` are replacing the
production monolith. It does not authorize a cutover. Final hostnames, TLS, Keycloak clients, and
the deployment window must be approved first. The invariant is that **routing is the only cutover
action**: both extracted applications and the known monolith rollback target are already running,
and neither cutover nor rollback rebuilds an application or changes stored data.

### Local Route-Only Rehearsal

Run the automated routing rehearsal before preparing a staging change. It requires the monolith,
Workspace, and Designer to be listening locally on ports 4200-4202 (native development servers or
already-built local images):

```sh
cd "$CEDAR_HOME/cedar-docker-deploy/cedar-frontend"
./rehearse-routing-switch.sh
```

The script owns only disposable gateways on ports 4280 and 4282. It proves Workspace ownership of
canonical dashboard/instance routes, Designer ownership of its origin, exact path/query preservation
across temporary HTTP 307 redirects for the three design route families, and full rollback to the
monolith without changing application container IDs or native PIDs. This is a route-mechanics gate
only (no TLS, authentication or data changes).

### Evidence Required Before Routing Changes

- Record the monolith commit, version modifier, deployed bundle identity and current nginx
  configuration as the rollback target.
- Save the accepted split deployment record from
  `cedar-development/ops/e2e/record-split-frontend-deployment.mjs` (clean sources matching approved
  commits).
- Run `smoke:split:deployment` against the deployed hosts with expected commit variables pinned.
- Run `smoke:workspace:modern:full` with `CEDAR_BASE` and `CEDAR_DESIGNER_BASE` set to the deployed
  Workspace and Designer after exact Keycloak callbacks and web origins are approved.
- Run `propagate-cee-release.mjs --check <CEE_VERSION>` and verify the Workspace-served CEE SHA-256
  matches the accepted release artifact.
- Verify both certificates, REST CORS, sharing with both test users, old bookmark behavior and the
  acceptance matrix. Keep the monolith payload, bundle and nginx include intact.

### Route-Only Cutover

1. Generate the accepted native Workspace and Designer static trees and install their nginx virtual
   hosts without changing canonical public routing.
2. Probe their health, build-identity endpoints and browser journeys directly.
3. Save the active nginx include and record its checksum; prepare a second complete include for the
   split routes (do not edit a live include incrementally during the window).
4. Use temporary `302` or `307` compatibility redirects during migration (a cached `301` can outlive
   rollback).
5. Install the split include, run `nginx -t` and stop on any error.
6. Reload nginx without stopping the monolith or rebuilding either split application.
7. Purge the CDN entries below, run public smoke and old-bookmark checks, and record the deployment
   ID and response headers with the window evidence.

### One-Step Rollback

Rollback immediately on authentication failure, an unavailable create/open/save path, incorrect
permissions, a broken exact return, missing production fixes or any high-impact Workspace defect:

1. Restore the saved monolith nginx include as one file.
2. Run `nginx -t`, and only after it succeeds, reload nginx.
3. Purge the same canonical entry points and compatibility redirect responses.
4. Run ordinary monolith smoke, verify cold authenticated deep links, and confirm the recorded
   monolith commit and environment modifier are being served.
5. Leave split payloads and evidence intact for diagnosis.

### Cache Invalidation for Cutover and Rollback

The split apps serve `/index.html`, `/config/*` and `/config/build-info.json` with
`Cache-Control: no-store`; content-hashed JS/CSS is immutable, and stable fallback assets
revalidate. Keep these policies at the public proxy and CDN, and always run an explicit purge on
both cutover and rollback so older cached objects do not survive.

Purge each affected public origin (both `cedar` and any Designer origin) at least for `/`,
`/dashboard`, `/index.html`, `/config/version.js`, `/config/url-service.conf.json`,
`/config/build-info.json`, and every old route whose redirect target changed. Keep CDN provider
credentials out of Git; record the purge request/result with the window evidence.

After the purge, verify with a cache-bypassing request and an incognito browser that:
- entry/config/build-identity responses carry `no-store` end to end;
- served source commits and bundle SHA-256 values equal the accepted deployment record;
- no permanent redirect was cached for a migration route; and
- a second cold load returns the same application ownership and version.

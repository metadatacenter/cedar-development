# CEDAR Log Queue Runbook

**Symptom:** the monitoring **Queue Counts** page shows *App Log* climbing and not coming back down,
or holding at its ceiling. The ceiling keeps the backlog from exhausting Redis, which search
permissions and caching share, at the cost of the log messages it sheds.

The current queue protocol and replay guarantees are in the
[backend runbook](BACKEND-RUNBOOK.md#the-redis-queues-and-where-failed-permission-events-go).

## Find the Procedure

| Symptom or task | Start here |
| --- | --- |
| Pending queue grows | [Triage](#1--triage-in-four-commands), [drain-rate calculation](#3--draining-the-backlog) |
| Permission work produces a surge | [Permission cascades](#2--permission-cascades) |
| No database progress | [Consumer diagnosis](#4--if-the-consumer-really-is-dead) |
| Messages are parked | [Dead letters](#4b--dead-lettered-log-messages), [dependency outages](#dependency-outages-and-dead-letters) |
| Queue holds at its ceiling, or messages are shed | [Shed messages](#4c--shed-messages) |
| Tune queue ceilings, Cypher filtering, or API-key cache | [Queue and ingestion tuning](#5--queue-and-ingestion-tuning) |
| Redis refuses writes | [MISCONF](#misconf-redis-refusing-writes), [host capacity](#6--check-host-capacity-and-access) |

Run shell diagnostics with this host's native profile loaded; `cedarcli` loads the profile for its
own child processes, not for later `mysql`, `redis-cli` or `curl` commands in the calling shell.
See the [native environment setup](BACKEND-RUNBOOK.md#environment-select-the-native-mode-first)
and the [runbook index](../README.md#find-a-runbook).

---

## 1 · Triage in Four Commands

Measure current arrival and drain rates before changing tuning. Run these on the app host (sample
counts at least 60 seconds apart) to distinguish a producer surge, a blocked consumer, or a
dependency failure.

> Monitor's **Queue Counts** page shows pending, processing and dead-letter depths. Use the shell
> for database progress, message payloads, or when Monitor is unavailable.

```bash
# a. Is the queue growing, and how fast?
redis-cli LLEN CEDAR-QUEUE-app-log; sleep 60; redis-cli LLEN CEDAR-QUEUE-app-log

# b. Is the consumer alive and writing? (run twice, 60s apart; max_id must climb)
mysql -h "$CEDAR_LOG_MYSQL_HOST" -u "$CEDAR_LOG_MYSQL_USER" -p "$CEDAR_LOG_MYSQL_DB" -e "
  SELECT MAX(id) AS max_id, MAX(requestTime) AS newest,
         TIMESTAMPDIFF(SECOND, MAX(requestTime), UTC_TIMESTAMP()) AS lag_seconds
  FROM ${CEDAR_LOG_MYSQL_DB}.log_request;"

# c. Is permission work in flight?
redis-cli LLEN CEDAR-QUEUE-search-permission
redis-cli LLEN CEDAR-QUEUE-search-permission-processing
redis-cli LRANGE CEDAR-QUEUE-search-permission-processing 0 -1

# d. What is actually being queued right now?
redis-cli LRANGE CEDAR-QUEUE-app-log -3 -1
```

**Reading them:**

| observation | meaning |
|---|---|
| (b) `max_id` not moving while request messages are pending | consumer or dependency may be blocked — see §4 |
| (b) `max_id` climbing, queue still growing | arrivals exceed the drain rate — identify the producer and measure both rates |
| (c) processing is nonzero with old `createdAt` values | permission work is pending or in flight; inspect worker logs and the deployed version, §2 |
| (c) pending count static while processing is nonzero | not evidence that the consumer is idle |
| (d) messages are `SERVER_ARTIFACT` / `template-instances` | something is walking the artifact tree |
| (d) `userId` = CEDAR Admin, `authSource` = apiKey | internal machinery **or** a script using the admin key — both look identical |

> `globalRequestIdSource: "new"` does **not** prove an external client. Background jobs have no
> inbound request to propagate from, so they also generate fresh IDs.

---

## 2 · Permission Cascades

Current workers batch permission events and update graph-derived search fields without fetching
existing artifact content; missing index documents still require a full rebuild. Older workers
fetched every reachable artifact during a cascade and could flood the log queue. Check the deployed
binary before applying that diagnosis. See the current
[queue protocol and permission projection](BACKEND-RUNBOOK.md#the-redis-queues-and-where-failed-permission-events-go).

The message records when the event was created, not when handling began:

```json
{"id":"...groups/295c93d3-...","eventType":"GROUP_MEMBERS_UPDATED",
 "createdAt":"2026-09-12T11:16:25-07:00"}
```

Identify the group and its reachable resources before deciding whether to interrupt the work:

```bash
curl -s -H "Authorization: apiKey $CEDAR_ADMIN_USER_API_KEY" \
  "https://group.${CEDAR_HOST}/groups/<url-encoded group id>" | python3 -m json.tool
```

### Stopping One

**Order matters.** The worker holds the in-flight message, and `recoverInFlightMessages()` restores
it from `-processing` on restart — so you must stop the worker and clear **both** keys.

```bash
cedarcli native stop microservice worker
cedarcli native status                        # confirm worker down

# capture first: this is the record of which permission changes were dropped
redis-cli LRANGE CEDAR-QUEUE-search-permission 0 -1  > ~/dropped-search-permission-$(date +%F).json
redis-cli LRANGE CEDAR-QUEUE-search-permission-processing 0 -1 >> ~/dropped-search-permission-$(date +%F).json

redis-cli DEL CEDAR-QUEUE-search-permission
redis-cli DEL CEDAR-QUEUE-search-permission-processing

cedarcli native start microservice worker
```

**Cost:** those permission changes never reach the search index. Search permissions go stale for
whatever the groups touched — people may see resources they should not, or miss ones they should.
**Schedule a full `REGENERATE_SEARCH_INDEX`** to repair it. Get agreement before dropping; this is a
correctness trade, not a cleanup.

---

## 3 · Draining the Backlog

Estimate drain time as `backlog / (consumption rate - arrival rate)`. If consumption does not
exceed arrivals, the queue cannot drain under the measured load.

If the captured messages confirm a cascade-generated backlog and discarding those log records is
approved, purge it **while the worker is stopped**:

```bash
redis-cli LLEN CEDAR-QUEUE-app-log      # record the number first
redis-cli DEL CEDAR-QUEUE-app-log
redis-cli DEL CEDAR-QUEUE-app-log-processing
```

Then verify the fix held:

```bash
cedarcli native start microservice worker
redis-cli LLEN CEDAR-QUEUE-app-log; sleep 60; redis-cli LLEN CEDAR-QUEUE-app-log
```

Verify that the backlog drains and stays bounded under normal traffic.

---

## 4 · If the Consumer Really Is Dead

If request messages are pending but `max_id` does not move, inspect the consumer and its dependencies.
A retrying consumer can remain alive without making progress.

```bash
grep -n 'log queue consumer failed' "$CEDAR_HOME"/log/cedar-worker-server/dropwizard.log | tail -5
zgrep -n 'log queue consumer failed' "$CEDAR_HOME"/log/cedar-worker-server/dropwizard-*.log.gz | tail -5
```

That line appears **only on the first failure**; later ones are collapsed to a count, so search the
whole file, not the tail — and every archive, not just the active file: the appender rolls by day
and size (`dropwizard-%d.%i.log.gz`, `maxFileSize: 100MiB`, `totalSizeCap: 2GiB`, 30 archives kept).
An absent error may have rotated out; it does not prove the consumer is making progress.

`AppLoggerQueueProcessor` logs nothing per message in normal operation, so **silence proves nothing
either way.** Use `max_id` as the liveness signal, not the log.

---

## 4B · Dead-Lettered Log Messages

Read the depths on Monitor's **Queue Counts** page, or use these shell checks:

```bash
curl -s http://127.0.0.1:9111/healthcheck | python3 -m json.tool | grep -A3 queue-dead-letter

for q in app-log search-permission cloneInstances; do
  printf '%-30s ' "$q"; redis-cli LLEN "CEDAR-QUEUE-$q-dead-letter"
done
```

A retryable message lands there after `handleWithRetries` fails **3 times** (`MAX_HANDLING_ATTEMPTS`,
1 s apart). Malformed or explicitly non-retryable messages are parked immediately. The payload is
parked rather than lost, and the depth is the alarm.

`queue-consumers` fails when a consumer stops or fails. `queue-dead-letter` reports parked-message
depths without failing readiness. Inspect nonzero depths even when the worker is healthy; nothing
automatically retries those messages.

Read representative messages and the corresponding exceptions before deciding whether to clear:

```bash
redis-cli LRANGE CEDAR-QUEUE-app-log-dead-letter 0 2
```

Clearing needs **no restart** — the check reads the depth live:

```bash
redis-cli LRANGE CEDAR-QUEUE-app-log-dead-letter 0 -1 > ~/app-log-dead-letter-$(date +%F).json
redis-cli DEL CEDAR-QUEUE-app-log-dead-letter
```

### Dependency Outages and Dead Letters

Correlate dead letters with Redis persistence errors and log-MySQL connection failures before
blaming a message shape. Three attempts one second apart cannot span a database outage. A null
request ID on a background Cypher event does not by itself make that event invalid. Preserve the
messages and confirm the dependency has recovered before choosing replay or approved disposal.

### MISCONF: Redis Refusing Writes

```
MISCONF Redis is configured to save RDB snapshots, but it is currently not able to persist on
disk. Commands that may modify the data set are disabled
```

Check the Redis host's free disk, memory and RDB errors. `stop-writes-on-bgsave-error` turns a failed
snapshot into refused writes, including acknowledgements and moves to the dead-letter list. A
message can therefore remain in processing and be recovered on restart even after MySQL committed.

Current workers commit a `log_event_receipt` with the database mutation, so replay skips a request
phase or Cypher execution already recorded. Keep that ledger when pruning raw logs. Older workers
without receipts could duplicate rows after an acknowledgement failure; pre-upgrade writes have no
receipt proving whether they ran. Verify the deployed worker and ledger before relying on replay
safety. Migration, rollback limits and incomplete-request handling are documented under
[application-log persistence](BACKEND-RUNBOOK.md#application-log-persistence-and-rollout).

### Reading the Reason

`AppLoggerQueueProcessor.deadLetter` writes the exception at ERROR, as does
`QueueServiceWithBlockingQueue.deadLetter` on a failed move. Search `dropwizard.log` and rotated
`dropwizard-*.log.gz` archives (see §4):

```bash
{ grep -h -A60 -E 'dead-letter|unprocessable' "$CEDAR_HOME"/log/cedar-worker-server/dropwizard.log; \
  zgrep -h -A60 -E 'dead-letter|unprocessable' "$CEDAR_HOME"/log/cedar-worker-server/dropwizard-*.log.gz; } \
  > ~/dl-$(hostname -s).txt

# which dependency, and when
awk '/^ERROR \[/{ts=substr($0,8,16)}
     match($0,/java\.net\.ConnectException|CJCommunicationsException|MISCONF/){
       print ts, substr($0,RSTART,RLENGTH)}' ~/dl-$(hostname -s).txt | sort | uniq -c
```

`$CEDAR_HOME` is **not set** in a non-interactive `ssh host '<cmd>'` shell — wrap it in `bash -lc`, or
use the literal path (`/srv/cedar` on prod).

Investigate any renewed growth after recovery.

---

## 4C · Shed Messages

The application log queue stops at a ceiling, so a period in which the stack logs faster than the
worker writes cannot grow Redis without limit. A service that finds the queue full drops the
message it was about to add and adds one to a counter in Redis. The check and the push are one
Redis script, so services enqueueing at once never take the queue past the ceiling. The newest
message is dropped rather than the oldest, because a request's filter START is the oldest of its
fragments, and its later fragments merge into the row that START creates. The dead-letter queue has
a ceiling of its own. A message the worker cannot write while that queue is full is dropped and
counted the same way.

Defaults are `500,000` pending (`CEDAR_LOG_QUEUE_MAX_PENDING`, ~800 MB of Redis at the 2026-08-31
1.6 KB message average) and `50,000` dead-letter (`CEDAR_LOG_QUEUE_MAX_DEAD_LETTER`); unset or
malformed values keep the default with a warning. See [§5 · Queue and Ingestion Tuning](#5--queue-and-ingestion-tuning)
for all active queue and ingestion variables.

Two counters record the drops of every service. Monitor's `/redis/queue-counts` reports them as
`appLogShed` and `appLogDeadLetterShed`. The **Queue Counts** page does not show them. From the
shell:

```bash
redis-cli GET CEDAR-QUEUE-app-log-shed
redis-cli GET CEDAR-QUEUE-app-log-dead-letter-shed
```

A counter that does not exist reads as zero, and nothing resets one, so compare two readings to
get a rate. Each service also logs a warning on its first shed message and on every 10,000th after
it. A pending queue that holds at its ceiling while the shed counter climbs means the worker is
writing as fast as it can and the stack is logging faster.

Shedding is separate from the older drop on the enqueue path. A service that cannot borrow a Redis
connection within 100 ms still drops the message and counts it only in its own log, as "could not be
enqueued". Both mechanisms remain.

A shed message leaves its request incomplete. A request row with no `requestTime` lost its filter
START, and one with no `endTime` lost its END. Live aggregation takes only rows that have both, and
the prune deletes only aggregated rows. These rows therefore stay in `log_request` until someone
removes them, and the hourly rollups do not count their requests. This query counts them, and it
reads the whole table:

```sql
SELECT SUM(requestTime IS NULL) AS no_start, SUM(endTime IS NULL) AS no_end FROM log_request;
```

**Baseline (2026-12-07 local 50-VU soak):** With batched Redis claim/ack and the default ceilings
(500k pending, 50k dead-letter), the worker drained ~2,450 msg/s against ~2,850 msg/s arriving,
peaked at 527 MB Redis with zero dead letters, and emptied the ~485k backlog in 198 s once load stopped.

---

## 5 · Queue and Ingestion Tuning

Profile defaults and comments live in `bin/templates/set-env-internal.sh`. Restart affected services
after changing any of these variables:

| Variable | Read by | Default | Effect |
| --- | --- | --- | --- |
| `CEDAR_LOG_QUEUE_MAX_PENDING` | Every service | `500000` | Pending app-log ceiling before shedding new messages; malformed values keep the default with a warning. |
| `CEDAR_LOG_QUEUE_MAX_DEAD_LETTER` | Worker | `50000` | Dead-letter ceiling before the worker drops instead of parking; malformed values keep the default with a warning. |
| `CEDAR_LOG_CYPHER_EXCLUDED_METHODS` | Every service | unset (auth lookups) | Filters Cypher log messages at `enqueueEvent` (`CypherLogFilter`). Unset excludes `Neo4JProxyUser.findUserByApiKey` and `findUserById` (~1 in 4 log messages); `none` logs all; `*` logs none; comma-separated `Class.method` or bare method names exclude specific callers. |
| `CEDAR_API_KEY_CACHE_TTL_SECONDS` | Every service | `10` | Per-JVM TTL in seconds for `ApiKeyLookupCache` (`0` disables caching and resolves every request from Neo4j). |

- **`CEDAR_LOG_CYPHER_EXCLUDED_METHODS`:** Setting it on the worker alone leaves the other services
  logging excluded queries. Messages whose class and method could not be resolved are always kept;
  suppressed totals log every 10,000. Set `none` temporarily when measuring uncached auth-lookup traffic.
- **`CEDAR_API_KEY_CACHE_TTL_SECONDS`:** Caching is per-JVM with no estate-wide invalidation: a key
  revoked through the user server is refused there immediately (`UserServiceNeo4j` clears its own
  cache on writes) and elsewhere once the TTL lapses. Negative lookups cache on the same terms;
  disabled-key checks still run per call.

---

## 6 · Check Host Capacity and Access

Recheck Redis's memory limit and eviction policy, persistence status and host disk space. Measure
database memory, buffer-pool size, disk headroom and statement latency on the actual log host
before changing tuning (do not copy another host's buffer-pool setting). Note that production's
log host runs MariaDB (no `ANY_VALUE`, `performance_schema` off — inspect long DDL/query progress
via `information_schema.PROCESSLIST.PROGRESS`, and check `wsrep_on` before changing durability
settings).

Confirm the approved SSH route and database grants with the operator. Schema-scoped log credentials
do not authorize server-level configuration changes. Persist approved runtime tuning in the host's
managed configuration so it survives a restart.

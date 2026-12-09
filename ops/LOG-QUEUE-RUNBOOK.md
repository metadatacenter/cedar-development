# Runbook — the app-log queue is growing

**Symptom:** the monitoring **Queue Counts** page shows *App Log* climbing and not coming back down,
or holding at its ceiling. The ceiling keeps the backlog from exhausting Redis, which search
permissions and caching share, at the cost of the log messages it sheds.

Historical capacity measurements are in [LOG-PIPELINE-CAPACITY.md](LOG-PIPELINE-CAPACITY.md).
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
| Redis refuses writes | [MISCONF](#misconf-redis-refusing-writes), [host capacity](#6--check-host-capacity-and-access) |

Run shell diagnostics with this host's native profile loaded; `cedarcli` loads the profile for its
own child processes, not for later `mysql`, `redis-cli` or `curl` commands in the calling shell.
See the [native environment setup](BACKEND-RUNBOOK.md#environment-select-the-native-mode-first)
and the [runbook index](../README.md#find-a-runbook).

---

<a id="0--the-one-thing-to-understand-first"></a>

## 0 · Measure Arrival and Drain Rates

Measure current arrival and drain rates first. Look for a producer surge, a blocked
consumer or dependency failure before changing tuning; the commands below distinguish these cases.

---

## 1 · Triage in Four Commands

Run these on the app host. Sample counts at least 60 seconds apart.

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

<a id="2--most-likely-cause-an-unbounded-permission-cascade"></a>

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
grep -n 'log queue consumer failed' $CEDAR_HOME/log/cedar-worker-server/dropwizard*.log | tail -5
```

That line appears **only on the first failure**; later ones are collapsed to a count, so search the
whole file, not the tail — and every file, not just the current one: the appender rotates daily
(`dropwizard-%d.log`, five archives kept). An absent error may have rotated out; it does not prove
the consumer is making progress.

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

<a id="why-messages-dead-letter-and-it-is-not-the-message"></a>

### Dependency Outages and Dead Letters

Correlate dead letters with Redis persistence errors and log-MySQL connection failures before
blaming a message shape. Three attempts one second apart cannot span a database outage. A null
request ID on a background Cypher event does not by itself make that event invalid. Preserve the
messages and confirm the dependency has recovered before choosing replay or approved disposal.

<a id="misconf-redis-refusing-writes-duplicates-log-rows"></a>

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
`QueueServiceWithBlockingQueue.deadLetter` on a failed move. **The appender rotates daily and keeps five archives**, so
yesterday's errors are in `dropwizard-%d.log`, not `dropwizard.log`, and expire after five more days.

```bash
grep -h -A60 -E 'dead-letter|unprocessable' "$CEDAR_HOME"/log/cedar-worker-server/dropwizard*.log \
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

| Variable | Read by | Default |
| --- | --- | --- |
| `CEDAR_LOG_QUEUE_MAX_PENDING` | every service, when it enqueues | 500,000 messages |
| `CEDAR_LOG_QUEUE_MAX_DEAD_LETTER` | the worker, when it parks a message | 50,000 messages |

An unset or malformed value leaves the default in place and logs a warning, so a mistyped value
cannot stop a service from starting. A message averaged 1.6 KB in the 2026-08-31 backlog, so the
pending default holds the log to about 800 MB of Redis.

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

A soak at 50 virtual users on the native stack on 2026-12-07 shows the scale. The queue grew by
about 2,850 messages a second, reached its ceiling within three minutes and held there. From then
on the services shed about 2,700 messages a second against a worker that drains about 2,450, so
about half the log was lost. Redis peaked at 527 MB, nothing was dead-lettered, and the worker
stayed healthy throughout. Once the load stopped, the worker emptied the 484,817 messages left in
198 seconds. An earlier 30-minute run of the same soak, made before the worker claimed and
acknowledged a batch with one Redis call each, drained about 1,300 messages a second and shed 5.5
million. It added 400,016 request rows, 67,630 of them without `requestTime` and 126,980 without
`endTime`.

---

<a id="5--dead-ends--measured-2026-09-14-do-not-re-try"></a>

## 5 · Incident Measurements (2026-09-14)

The September incident's throughput, tuning experiments and database sizes are retained in
[LOG-PIPELINE-CAPACITY.md](LOG-PIPELINE-CAPACITY.md). They describe the older consumer and host,
not a current capacity limit or a prescribed MySQL setting.

---

<a id="6--escalation-facts-worth-having-to-hand"></a>
<a id="6--historical-host-capacity-and-access"></a>

## 6 · Check Host Capacity and Access

Recheck Redis's memory limit and eviction policy, persistence status and host disk space. Measure
MySQL memory, buffer-pool size, disk headroom and connection latency on the actual log host before
changing tuning. Do not copy the incident's 2 GB buffer-pool setting onto a different host.

Confirm the approved SSH route and database grants with the operator. Schema-scoped log credentials
do not authorize server-level configuration changes. Persist approved runtime tuning in the host's
managed configuration so it survives a restart.

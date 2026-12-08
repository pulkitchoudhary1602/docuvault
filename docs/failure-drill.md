# Failure drill

> **Status:** seven of nine drills were run on 2026-12-08 with the final code, once each. All seven recovered.

What happens when a part of the app fails? We break each one on purpose, under load, and compare what
we see with what we expect. How to run it: [drills/README.md](../drills/README.md).

## Results

All drills were run with `-FailureSeconds 45 -RecoverySeconds 90`: each failure lasted about 45 seconds, and
the app then had up to 90 seconds to recover. (A restart has no failure time of its own.) Meanwhile, there was
a background load of 5 requests per second, and every 5 seconds a probe of each endpoint. Everything ran on one
laptop: see its [environment](load-test.md#environment).

**Recovery time** is from the repair until everything worked, except for `api_restart_under_load`, where it's
from the start of the restart. The script brings the broken service back. The app itself needed no help.

"Observed" is about the time of the failure, with load and probes together, unless it says otherwise.
Latencies from 1 second up are rounded to 0.1 s.

| Drill | Design intent | Observed | Recovery time | Notes |
| --- | --- | --- | --- | --- |
| `worker_stop` | Uploads are accepted and stay `processing`. The queue drains afterwards | No failed requests. Uploads: 201 (9 of 9), p50 145 ms. `ready`: 200 | 1.0 s | All 9 documents were ready at most 17 s after the repair |
| `redis_stop` | Search without the cache. Uploads are accepted, but processed later. `ready` is 200, `degraded` | `ready`: 200, `degraded`. Search: 200 (87 of 87), p50 42 ms; first probe 7.9 s, then 82 to 183 ms. List and download links: 200. Uploads: 201 (8 of 9), 502 (1 of 9); p50 8.1 s, max 15.9 s | 26.4 s | The wait is for the circuit breaker, which stays open for 30 s at a time. The cause of the 502 is unknown |
| `redis_pause` | Slow for a moment, then the circuit breaker opens, and everything is fast except uploads | No failed requests. `ready`: 200, `degraded`. Search: 200 (86 of 86), p50 32 ms; first probe 1.1 s, then 60 to 99 ms. Uploads: 201 (9 of 9), p50 4.3 s, max 6.8 s | 15.7 s | [Before and after](#redis-hangs-before-and-after) |
| `postgres_stop` | Quick errors (503). `health` stays 200, `ready` is 503. Recovers by itself | `health`: 200, max 23 ms. `ready`: 503, p50 2.0 s. Search, list and download links: 503 except for 6 answers, p50 3.9 s, max 6.9 s. Uploads: 503 (9 of 9), p50 4.0 s | 0.9 s | No 500s and no timeouts |
| `postgres_pause` | The same, although Postgres doesn't refuse connections but never answers | `health`: 200, max 15 ms. `ready`: 503, p50 2.0 s. Search, list and download links: 503 except for 11 answers, p50 3.0 s, max 6.0 s. Uploads: 503 (9 of 9), p50 5.5 s | 0.3 s | [Before and after](#postgres-hangs-before-and-after) |
| `storage_stop` | Uploads get 503. Search and list work. Links are created, but the files can't be reached | `ready`: 503, p50 2.0 s. Search and list: 200, p50 17 ms. Uploads: 503 (9 of 9), p50 7.8 s. Download links: 200 (89 of 89). Files: no connection (9 of 9) | 6.6 s | The errors for uploads are right, but slow |
| `api_restart_under_load` | 502 for a short time. WebSockets close with 1012 or 1001, and come back | 502 for nearly all requests until the API was back: 51 failed, sent 0.3 to 7.5 s after the restart began. All 3 WebSockets were connected again after about 8 s | 12.1 s | The probes only run every 5 s, so the real gap was probably shorter. No WebSocket close code was seen: the client reported "connection failed or lost" |
| `beat_stop` | Nothing visible, but the sweepers don't run | Not run | Not run | Shows what nobody would notice: lost work isn't found. Run `.\drills\beat_stop.ps1` |
| `worker_kill_midprocess` | The sweeper queues interrupted documents after `DOCUMENT_STUCK_SECONDS` | Not run | Not run | Shows whether a crash loses documents. Run `.\drills\worker_kill_midprocess.ps1`, about 20 minutes ([how](../drills/README.md#the-sweeper-drill-takes-long)) |

In both Redis drills, "recovered" doesn't include the documents uploaded during the failure: shortly after the
recovery, 7 of 7 (`redis_stop`) and 8 of 9 (`redis_pause`) were still `processing`. They wait for the
[sweeper](../README.md#sweepers), and the drills didn't wait for that.

### Postgres hangs: before and after

| `postgres_pause` | Before the fix | After the fix |
| --- | --- | --- |
| Recovery | **Not within 90 s** | **0.3 s** (about 1 s including the repair command) |
| Failed requests | 948, sent until 168.9 s after the failure | 275, sent until 47.2 s after the failure |
| Failed search, list and download requests during the failure | 500s, and timeouts after 20 s | 503, max 6.0 s |
| `ready` during the failure | 503, max 10.3 s | 503, max 2.0 s |
| `ready` after the repair | 503 or timeout (21 of 21) | 200 (4 of 4) |

Before the fix, requests hung for 60 to 76 seconds, and the API needed about 3 minutes after Postgres was back.
(This was seen at the time, and isn't in the saved reports: their client gives up after 20 seconds.)

**Cause:** nothing on the app's side noticed that Postgres had stopped answering. Waiting requests used up the
database connections and threads, and blocked each other even when Postgres was back. **Fix:** client-side time
limits for the database, a bounded wait for a connection, and a cap on concurrent requests, beyond which the
app answers 503. Details: [Findings and fixes](#findings-and-fixes).

### Redis hangs: before and after

| `redis_pause` | Before the fix | After the fix |
| --- | --- | --- |
| Recovery | 20.4 s | 15.7 s |
| Failed requests | 6, all uploads | None |
| Uploads during the failure | 201 (3 of 9), timeout after 20 s (6 of 9) | 201 (9 of 9), p50 4.3 s, max 6.8 s |

**Cause:** the connection to the task queue had no time limit for answers, so uploads waited for Redis.
**Fix:** broker timeouts (`CELERY_BROKER_TIMEOUT_SECONDS`). The recovery time is not what improved: in both
runs, it was the wait for the circuit breaker to try Redis again.

### Reports

In `drills/results/`:

- After the fix: `worker_stop-20261208-153320.md`, `redis_stop-20261208-153512.md`,
  `postgres_stop-20261208-153733.md`, `storage_stop-20261208-153951.md`,
  `api_restart_under_load-20261208-154141.md`, `redis_pause-20261208-152842.md` and
  `postgres_pause-20261208-153046.md`.
- Before the fix, with wrong names because of a bug: `DOCUMENT_QUEUE_WAIT_SECONDS-20261208-144841.md`
  (`redis_pause`) and `DOCUMENT_QUEUE_WAIT_SECONDS-20261208-145222.md` (`postgres_pause`).

## What each drill proves

### Redis is down (`redis_stop`)

Redis holds the search cache, the rate limits, the notifications and the task queue. The first three are
conveniences, so the app does without them ("fail open"). It even keeps `ready` at 200, because taking the
whole app offline would be worse than having no cache.

The price: an upload can't be queued. Its document is saved, and waits until the
[sweeper](../README.md#sweepers) finds it after `DOCUMENT_QUEUE_WAIT_SECONDS` (30 minutes).

### Redis hangs (`redis_pause`)

This is worse than being down: a closed door is noticed at once, but someone who never answers keeps you
waiting. So every call has a timeout, and the
[circuit breaker](../README.md#circuit-breaker) stops calling after a few failures. The drill shows whether
the app becomes fast again while Redis still hangs.

Celery's connection to the queue is not covered by the breaker, but has a timeout of its own
(`CELERY_BROKER_TIMEOUT_SECONDS`). So look at the uploads here.

### No worker (`worker_stop`)

Uploading and processing are separate, so one can fail without the other. The queue remembers what is to
be done. The recovery time is how long the backlog takes.

### The worker dies while working (`worker_kill_midprocess`)

A crash can happen at any moment, for example when memory runs out. The document then says "processing",
but nobody is processing it. The drill shows that it isn't lost. The recovery time depends on
`DOCUMENT_STUCK_SECONDS` and `SWEEPER_INTERVAL_SECONDS`: with the defaults, 15 to 16 minutes after the
worker started on it. A shorter time would recover faster, but could also start slow documents twice.

### Postgres is down (`postgres_stop`)

Almost nothing works without the database. What counts is that the errors come quickly, that `/health` stays
200 (restarting the API wouldn't help), that `ready` becomes 503, and that the app recovers without a restart.

### Postgres hangs (`postgres_pause`)

The hardest one. `DB_STATEMENT_TIMEOUT_MS` is enforced by Postgres, which can't do it while it's paused. So
the app needs timeouts of its own, and must not let waiting requests pile up. The first run showed that it
did: see [Findings and fixes](#findings-and-fixes).

### Storage is down (`storage_stop`)

Search works on the extracted text in the database, so it doesn't need the files. Uploads do, and must fail
without leaving a document that has no file.

Known limitation: download links are still created, because that needs no storage, but they don't work until
storage is back.

### No sweepers (`beat_stop`)

The most dangerous failures are those that nobody notices. All requests succeed, but the safety net of the
other drills is gone. So watch beat in production.

### The API restarts (`api_restart_under_load`)

This is what every update does. Running requests may finish, and WebSockets are told to come back. With one
API container there's a short gap, and its length is the recovery time. Several containers would avoid it.

## Findings and fixes

These came from the first run. The results table above is from after the fixes.

**When Postgres hung, the app didn't recover.** Even after Postgres was back, requests kept timing out until
well after the load had stopped. Three things came together:

1. Nothing noticed that Postgres didn't answer. The time limit for queries is enforced by Postgres itself.
2. A request needs a thread for each of its steps, and there are 40 threads, but only 15 database connections.
   Requests that had a connection waited for a thread, while all the threads waited for a connection.
3. New requests joined the queue faster than old ones gave up. So the app stayed stuck even though Postgres
   was fine again. This also blocked `/health/ready`, although it has nothing to do with it.

Fixes:

- The app checks that Postgres answers before it uses a connection (`DB_PING_TIMEOUT_SECONDS`), and limits how
  long any answer may take. If the check fails, it replaces all its connections.
- At most `MAX_CONCURRENT_REQUESTS` requests run at the same time, fewer than there are threads. The others wait
  for a short time, and then get a 503. So the two queues can't block each other anymore.
- `/health/ready` and `/metrics` don't need those threads. Each lookup has its own thread and time limit.

A test (`tests/test_hung_services.py`) freezes the connection to Postgres under load. Without the fixes, it
shows the same problem.

**Database errors were 500.** They are now 503 with `Retry-After`, because the client did nothing wrong.

**When Redis hung, uploads timed out.** The connection to the task queue had no time limit for answers. It has
one now. The document then waits for the sweeper, as when Redis is down.

## Known limitations

- **Download links are created even when storage is down.** They are presigned URLs, which the API can make
  without asking storage. The link only fails when it's used.
- **Uploads during `redis_stop` took about 8 seconds.** We suspect DNS lookups of the stopped container's name,
  but this is **not verified**.
- **One upload during `redis_stop` got a 502,** after 13 ms. The cause is unknown.
- **The queue-length metric counts all queued tasks:** documents, webhooks and sweepers. In `worker_stop` it
  reached 14, although only 9 documents had been uploaded.
- **The drills were short** (45 seconds), run once each, with a light load, on one laptop. A longer failure or
  more load could show other problems.
- **`beat_stop` and `worker_kill_midprocess` were not run,** so no drill has yet shown how the sweepers recover
  lost work.

# Failure drill

> **Status:** not run yet. All `TBD` are waiting for real results.

What happens when a part of the app fails? We break each one on purpose, under load, and compare what
we see with what we expect. How to run it: [drills/README.md](../drills/README.md).

| Drill | Failure | Expected | Observed | Recovery time | Notes |
| --- | --- | --- | --- | --- | --- |
| `redis_stop` | Redis is down | Search without the cache. Uploads are accepted, but processed later. `ready` is 200, `degraded` | TBD | TBD | TBD |
| `redis_pause` | Redis hangs | Slow for a moment, then the circuit breaker opens, and everything is fast except perhaps uploads | TBD | TBD | TBD |
| `worker_stop` | No worker | Uploads stay `processing`. The queue grows, and drains afterwards | TBD | TBD | TBD |
| `worker_kill_midprocess` | The worker dies while working | The sweeper queues interrupted documents after `DOCUMENT_STUCK_SECONDS` | TBD | TBD | TBD |
| `postgres_stop` | Postgres is down | Quick errors. `ready` is 503. Recovers by itself | TBD | TBD | TBD |
| `postgres_pause` | Postgres hangs | `ready` is 503. Other requests should fail quickly, but may hang. Recovers by itself | TBD | TBD | TBD |
| `storage_stop` | Storage is down | Uploads get 503. Search and list work. Links are created, but the files can't be reached | TBD | TBD | TBD |
| `beat_stop` | No sweepers | Nothing visible. Lost work isn't found, and old data isn't deleted | TBD | TBD | TBD |
| `api_restart_under_load` | The API restarts | 502 for a short time. WebSockets close with 1012 or 1001, and come back | TBD | TBD | TBD |

Environment (date, git commit, computer, settings that differ from the defaults): TBD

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

Celery's connection to the queue is not covered by the breaker. So look at the uploads here.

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

The hardest one. `DB_STATEMENT_TIMEOUT_MS` is enforced by Postgres, which can't do it while it's paused. The
drill shows what the other timeouts achieve, and whether waiting requests slow down those that don't need
the database.

### Storage is down (`storage_stop`)

Search works on the extracted text in the database, so it doesn't need the files. Uploads do, and must fail
without leaving a document that has no file.

### No sweepers (`beat_stop`)

The most dangerous failures are those that nobody notices. All requests succeed, but the safety net of the
other drills is gone. So watch beat in production.

### The API restarts (`api_restart_under_load`)

This is what every update does. Running requests may finish, and WebSockets are told to come back. With one
API container there's a short gap, and its length is the recovery time. Several containers would avoid it.

## Conclusions

To be written with the results:

- **What worked as designed:** TBD
- **What didn't:** TBD
- **What we changed because of it:** TBD

# Load tests

[k6](https://k6.io) runs in a container and sends requests to `docker-compose.stack.yml`. For the method
and the results, see [docs/load-test.md](../docs/load-test.md).

| Test | What it does |
| --- | --- |
| `search_cached` | A few searches again and again. Most should come from the cache |
| `search_uncached` | Different searches. Nearly all should ask the database |
| `list_documents` | Lists a user's documents |
| `upload_and_process` | A few uploads per minute. Measures the time until a document is ready |
| `mixed` | 70% searches, 20% lists, 5% downloads, 5% uploads |

## Running them

From the main folder. The second command replaces the plain `up -d` of the stack: it
[allows more logins](#rate-limits).

```powershell
docker compose -f docker-compose.stack.yml build
docker compose -f docker-compose.stack.yml -f loadtest/docker-compose.loadtest.override.yml up -d
docker compose -f docker-compose.observability.yml -f docker-compose.observability.stack.yml up -d

.\loadtest\run.ps1 mixed
.\loadtest\run.ps1 search_cached -Vus 10 -Duration 1m -DocsPerUser 5
.\loadtest\run.ps1 mixed -Settings @{ THINK_SECONDS = 0.5; MAX_P95_MS = 300 }
```

If Windows refuses to run scripts: `powershell -ExecutionPolicy Bypass -File loadtest\run.ps1 mixed`.

Each test first creates users and documents, which takes some minutes. Then it warms up, ramps up, holds
(only this phase counts) and ramps down. The summary is in `loadtest/results/`. The exit code is 99 if a
limit (`MAX_...` or `MIN_...`) was exceeded.

Afterwards, restore the normal limits with `docker compose -f docker-compose.stack.yml up -d`.

**The first time,** try a short one: `.\loadtest\run.ps1 mixed -Vus 2 -Users 3 -DocsPerUser 2 -Duration 20s`.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `VUS` | 20 | Virtual users: how many send requests at the same time |
| `WARMUP`, `RAMP`, `DURATION` | 30s, 30s, 3m | Length of the phases. `RAMP` is used twice |
| `THINK_SECONDS` | 1 | Average pause after each request (not in `upload_and_process`) |
| `USERS` | 40 | Accounts. The virtual users take turns with them |
| `DOCS_PER_USER`, `DOC_WORDS` | 15, 800 | Documents per account, and their length |
| `SEED_WAIT` | 10m | How long the worker may take for them |
| `UPLOADS_PER_MINUTE` | 12 | Only for `upload_and_process` |
| `READY_TIMEOUT` | 2m | How long an uploaded document may take |
| `MAX_ERROR_RATE` | 0.01 | Limit: share of failed requests, without 429 |
| `MAX_P95_MS`, `MAX_UPLOAD_P95_MS` | 500, 2000 | Limit: 95% of the requests must be faster |
| `MAX_READY_P95_SECONDS` | 30 | Limit: 95% of the documents must be ready by then |
| `MIN_HIT_RATIO` | 0.8 | Limit for `search_cached`: share from the cache |
| `BASE_URL`, `STORAGE_URL` | http://web:8080, http://rustfs:9000 | Addresses, as seen from k6's container |

The limits are only starting points. Choose your own when you know your computer's numbers.

## Rate limits

k6 has a single IP address, and the app only allows 10 registrations and 10 logins per minute and
address (`AUTH_RATE_LIMIT`). `docker-compose.loadtest.override.yml` raises that. Without it, the tests
work too, but wait a few minutes longer.

The limits per user stay as they are, to keep the test realistic:

- **Searches:** 30 per minute. So 40 users can do 20 searches per second all together, and with the
  default settings, the search tests stay just below that. With more `VUS`, also raise `USERS`.
- **Uploads:** 10 per minute. With more than 10 `DOCS_PER_USER`, the preparation has to wait for the
  next minute.

A 429 is the right answer to too many requests, so it isn't an error, but counted separately
(`rate_limited_429`). It isn't part of the latency either, because it's faster than a real answer.

## Cached or uncached search?

Run both with the same settings, one after the other:

```powershell
.\loadtest\run.ps1 search_cached
.\loadtest\run.ps1 search_uncached
```

Compare `duration_ms` in the summaries. First look at `hit_ratio`: if it isn't high in one and close to 0
in the other, the comparison means nothing. The number of requests per second will be similar, because
of the pauses and rate limits. For the time in the database alone, see "Search database latency p95" in
Grafana.

## Keep in mind

- **k6 and the app share one computer.** They compete for the processor, so a real server would have
  different numbers. Compare the results with each other, not with those of others.
- Plug in the laptop, close other programs, and give Docker Desktop the same resources each time.
- If the processor is at 100%, you are measuring the laptop, not the app. Use fewer `VUS`.
- Run each test three times, and take the middle result. The first one is often slower.
- The data of earlier tests stays, and makes the database larger. That can change the results too.

## Secrets

Passwords are random, and only exist inside k6, like the logins. Neither is printed or saved. One
exception to know: if storage can't be reached, k6 prints the address of the failed download, which is
valid for 5 minutes.

## Resetting the data

Every test adds users (`loadtest-...@example.com`) and documents. To get rid of them:

> **This deletes ALL users and documents of the stack, also your own. It can't be undone.**

```powershell
docker compose -f docker-compose.stack.yml down -v
```

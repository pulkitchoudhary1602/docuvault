# Load test

> **Status:** not measured yet. All `TBD` are waiting for real results.

## Goals

- How fast are search, lists, uploads and downloads with many users at once?
- How much does the search cache help?
- How long until an uploaded document can be searched?
- Does the app stay correct under load: no errors, and 429 for those who send too much?

## Method

k6 sends requests to the whole app in containers, through nginx, like a browser. It runs on the same
computer. Every test has its own new users, each with made-up text documents that are the same every
time.

Virtual users pause for about a second after each request, as people do. So the number of requests per
second follows from the settings, and is **not** the most that the app can do. To find its limit, raise
`VUS` and `USERS` step by step until the latency goes up.

Only the phase in which all virtual users are active counts. The latency is that of successful requests.

## Environment

| | |
| --- | --- |
| Date, git commit | TBD |
| Computer, processor, cores | TBD |
| Memory | TBD |
| Windows version | TBD |
| Docker Desktop version, its CPUs and memory | TBD |
| Plugged in? Other programs running? | TBD |
| Documents in the database before | TBD |
| Settings that differ from the defaults | TBD |

## Running it

See [loadtest/README.md](../loadtest/README.md). In short:

```powershell
docker compose -f docker-compose.stack.yml -f loadtest/docker-compose.loadtest.override.yml up -d
.\loadtest\run.ps1 search_cached
.\loadtest\run.ps1 search_uncached
.\loadtest\run.ps1 list_documents
.\loadtest\run.ps1 upload_and_process
.\loadtest\run.ps1 mixed
```

## Watching the dashboard

In Grafana (http://localhost:3001), "DocuVault Overview":

| Panel | What to look for |
| --- | --- |
| Latency, Latency p95 by route | Flat is good. Rising while the load stays the same means overload |
| Requests in progress | Rising means that requests come in faster than they are answered |
| Responses by status | 429 is fine, 5xx is not |
| Search cache hit ratio, Searches by cache result | High for `search_cached`, close to 0 for `search_uncached` |
| Search database latency p95 | The time that the cache saves |
| Celery queue length (tasks of all kinds) | Should return to 0. If not, the worker is too slow |
| Processing duration p95 | The worker's share of the time to ready |

Its latencies can differ from k6's: Grafana measures inside the API, k6 from outside, with nginx.

## Results

Each number is the middle one of three runs.

| Test | Requests/s | p50 ms | p95 ms | p99 ms | Errors | 429 | Cache hits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `search_cached` | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| `search_uncached` | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| `list_documents` | TBD | TBD | TBD | TBD | TBD | TBD | - |
| `upload_and_process` | TBD | TBD | TBD | TBD | TBD | TBD | - |
| `mixed` | TBD | TBD | TBD | TBD | TBD | TBD | TBD |

Where to find them in the summary: `successful_per_second`, `duration_ms`, `error_rate_without_429`,
`rate_limited_ratio` and `cache.hit_ratio`.

### Mixed, by request

| Request | p50 ms | p95 ms | p99 ms |
| --- | --- | --- | --- |
| Search | TBD | TBD | TBD |
| List | TBD | TBD | TBD |
| Download link | TBD | TBD | TBD |
| Download file | TBD | TBD | TBD |
| Upload | TBD | TBD | TBD |

### Time to ready

From the end of the upload until the document can be searched, checked every half second.

| Uploads per minute | p50 s | p95 s | p99 s | Max s | Became ready |
| --- | --- | --- | --- | --- | --- |
| TBD | TBD | TBD | TBD | TBD | TBD |

### Cached and uncached search

| | Cached | Uncached | Difference |
| --- | --- | --- | --- |
| Cache hits | TBD | TBD | |
| p50 ms | TBD | TBD | TBD |
| p95 ms | TBD | TBD | TBD |
| p99 ms | TBD | TBD | TBD |
| Database p95 ms (Grafana) | TBD | TBD | TBD |

## Interpretation

To be written with the results:

- **The cache:** is it worth its complexity? TBD
- **The bottleneck:** what reaches its limit first (processor, database, worker)? TBD
- **Rate limits:** did they get in the way of normal use? TBD
- **Surprises:** TBD
- **Next:** what would we improve first? TBD

**Limits of this test:** a single computer runs both k6 and the app, the documents are short, there are few
of them, and none needs OCR.

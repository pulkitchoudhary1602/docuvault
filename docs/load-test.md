# Load test

> **Status:** `search_cached` and `search_uncached` were measured on 2026-12-08, once each. The other tests
> were not run. These are single runs on a laptop, and say nothing about production capacity.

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

Only the phase in which all virtual users are active (the "hold") counts. The settings were the same for
both tests:

| Setting | Value |
| --- | --- |
| Virtual users | 10 |
| Accounts | 10 |
| Documents per account | 10, of 800 words each |
| Warm-up, ramp, hold | 30 s, 30 s, 60 s |
| Average pause after each request | 1 s |

**Rate limit:** each user may search 30 times (`SEARCH_RATE_LIMIT`) in 60 seconds
(`RATE_LIMIT_WINDOW_SECONDS`). These are the defaults in `app/core/config.py`. Beyond that, the app answers
429. For 10 accounts, that's 5 searches per second on average, and the test sends almost twice as many, so
many 429s are expected.

A 429 is the right answer to too many requests. So 429s are **counted separately, and are not errors**. The
**latency covers successful requests only**, because a 429 is faster than a real answer and would make the
results look better.

## Environment

| | |
| --- | --- |
| Date | 2026-12-08 |
| Processor | AMD Ryzen 5 7530U with Radeon Graphics, 6 cores, 12 threads |
| Memory | 15.3 GiB, as seen by Windows |
| Operating system | Windows 11 Home Single Language, 64-bit, 10.0.26300 |

**Docker Desktop resources: TO FILL**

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

One run each, with the final code. Numbers are rounded: latencies to 1 ms, requests per second to one
decimal, percentages to 0.1.

| Test | Successful requests/s | p50 ms | p95 ms | p99 ms | 429 rate | Error rate | Cache hit ratio |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `search_cached` | 6.5 | 14 | 61 | 183 | 34.7% (207 of 596) | 0% | 93.1% (362 of 389) |
| `search_uncached` | 7.1 | 61 | 122 | 320 | 25.5% (146 of 573) | 0% | 0% (0 of 427) |
| `list_documents` | Not run | Not run | Not run | Not run | Not run | Not run | - |
| `upload_and_process` | Not run | Not run | Not run | Not run | Not run | Not run | - |
| `mixed` | Not run | Not run | Not run | Not run | Not run | Not run | Not run |

The time until an uploaded document can be searched was not measured, because it needs `upload_and_process`.

Files in `loadtest/results/`: `search_cached-20261208T101517Z.json` and
`search_uncached-20261208T101807Z.json`.

### Cached and uncached search

| | Cached | Uncached | Uncached / cached | Less time with the cache |
| --- | --- | --- | --- | --- |
| p50 ms | 14.0 | 61.5 | 4.4x | 77.2% |
| p95 ms | 60.6 | 121.8 | 2.0x | 50.3% |
| p99 ms | 183.0 | 320.0 | 1.7x | 42.8% |

The ratios were computed from the unrounded numbers.

### Before the resilience fix

> **Not the current results.** These runs were made with the same settings, but before the fix that the
> [failure drills](failure-drill.md#findings-and-fixes) led to.

| Test | Successful requests/s | p50 ms | p95 ms | p99 ms | 429 rate | Error rate | Cache hit ratio |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `search_cached` | 5.1 | 11 | 42 | 127 | 48.9% | 0% | 90.2% |
| `search_uncached` | 6.4 | 35 | 67 | 255 | 34.5% | 0% | 0% |

Files: `search_cached-20261208T090036Z.json` and `search_uncached-20261208T090421Z.json`.

## Interpretation

- **The cache helps most at the median.** An uncached search took 4.4 times as long at p50, but 1.7 times as
  long at p99. The cached test also includes 27 misses, which had to ask the database.
- **Uncached search was slower after the fix, and we don't know why.** Its p50 was about 35 ms before and
  about 61 ms after. A larger database, other load on the laptop, or the overhead of the cap on concurrent
  requests are possibilities, not findings. None was tested.
- **No errors.** Apart from 429s, every request in the four runs succeeded.
- **The requests per second are not the app's limit.** They follow from the pauses and the rate limit. That
  uncached search has the higher number doesn't mean that it's faster: it had fewer 429s. All users' rate
  limit windows start together, at fixed times, so the 429 rate can depend on when a test starts.

**Limits of this test:** each test ran only once, so we don't know how much the numbers vary. k6 and the app
share one laptop and compete for its processor. The p99 rests on about four requests. The documents are short,
there are few of them, and none needs OCR. The results don't show how many users a production server could
handle.

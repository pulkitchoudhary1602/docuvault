# DocuVault

A document storage platform with content search.

## Getting started

Requires Python 3.11+ and Docker Desktop. In PowerShell, from this folder:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env     # then edit .env (see below)

docker compose up -d                        # start Postgres, RustFS and Redis
alembic upgrade head                        # create the database tables
uvicorn app.main:app --reload --port 8001   # start the API on port 8001
```

In a second terminal, start the background worker that extracts text from uploads
(`--pool=solo` is needed on Windows):

```powershell
.\venv\Scripts\Activate.ps1
celery -A app.tasks.celery_app worker --loglevel=info --pool=solo
```

Set these in `.env` before starting:

| Variable | What it is |
| --- | --- |
| `POSTGRES_PASSWORD` | Database password |
| `SECRET_KEY` | Long random string that signs login tokens |
| `S3_ACCESS_KEY` | RustFS user name (at least 3 characters) |
| `S3_SECRET_KEY` | RustFS password (at least 8 characters) |

These have working defaults: `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `MAX_UPLOAD_MB`,
`REDIS_URL`, `MAX_EXTRACTED_PAGES`, `TXT_PAGE_CHARS`.

| Service | Address |
| --- | --- |
| API | http://localhost:8001 |
| Postgres | localhost:5433 |
| Redis (task queue) | localhost:6380 |
| RustFS API (file storage) | http://localhost:9010 |
| RustFS console (web page) | http://localhost:9011/rustfs/console/ |

Check http://localhost:8001/health, or browse the API docs at http://localhost:8001/docs.

## Search

`GET /search?q=...` searches the text of your processed documents, and those shared with you. It needs a login token,
and also takes `limit` (default 10, max 50) and `offset`.

| To find | `q` | Request |
| --- | --- | --- |
| Pages with all the words | `annual report` | `/search?q=annual+report` |
| An exact phrase | `"annual report"` | `/search?q=%22annual+report%22` |
| Either word | `invoice OR receipt` | `/search?q=invoice+OR+receipt` |
| Pages without a word | `invoice -draft` | `/search?q=invoice+-draft` |

```powershell
$headers = @{ Authorization = "Bearer $token" }   # the access_token from /auth/login
Invoke-RestMethod "http://localhost:8001/search?q=annual+report" -Headers $headers
```

All the words have to be on the same page. Likewise, `-word` only excludes pages with that
word, so a document can still match on its other pages.

## Permissions

A document's owner can share it with other users, with `view` or `edit` permission.

| Action | Request | Owner | Edit | View | No access |
| --- | --- | --- | --- | --- | --- |
| See details | `GET /documents/{id}` | yes | yes | yes | 404 |
| Download | `GET /documents/{id}/download` | yes | yes | yes | 404 |
| Find in search | `GET /search` | yes | yes | yes | not in results |
| Rename | `PATCH /documents/{id}` | yes | yes | 403 | 404 |
| Delete | `DELETE /documents/{id}` | yes | 403 | 403 | 404 |
| Share, or change a share | `POST /documents/{id}/shares` | yes | 403 | 403 | 404 |
| List shares | `GET /documents/{id}/shares` | yes | 403 | 403 | 404 |
| Remove someone's share | `DELETE /documents/{id}/shares/{user_id}` | yes | own only | own only | 404 |

`GET /documents` lists the documents you own, and `GET /documents/shared-with-me` the ones
shared with you.

**Why 404 and not 403?** Without access, you get the same 404 as for a document that doesn't
exist. A 403 would reveal that it does. Once a document is shared with you, you already know
it exists, so doing more than you're allowed to gives an honest 403.

## Real-time notifications

Open http://localhost:8001/demo to try it: log in, upload a file, and watch the events.

```
worker or API  --publish-->  Redis pub/sub  --subscribe-->  API  --WebSocket-->  browser
                        (notifications:{user_id})       (/ws/notifications)
```

Redis is in the middle because the worker is a separate process, which can't reach the
browser's connection itself.

| Event | Sent to | When | `data` |
| --- | --- | --- | --- |
| `document.processed` | Owner | Processing ends (ready or failed) | `document_id`, `filename`, `status`, `page_count`, `error_message` |
| `document.shared` | Grantee | Shared, or permission changed | `document_id`, `filename`, `permission`, `shared_by` |
| `document.share_revoked` | Grantee | The owner removes the share | `document_id`, `filename` |

```json
{
  "id": "0b0f5e0e-6f0c-4c1e-9a55-0d8f7d3c2b11",
  "type": "document.processed",
  "timestamp": "2026-01-31T12:00:00.000000+00:00",
  "data": {
    "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "filename": "report.pdf",
    "status": "ready",
    "page_count": 12,
    "error_message": null
  }
}
```

The other events look the same, with different `data`:

```json
{"document_id": "...", "filename": "report.pdf", "permission": "view", "shared_by": "alice@example.com"}
{"document_id": "...", "filename": "report.pdf"}
```

**Logging in.** Browsers can't set an `Authorization` header on a WebSocket, and a token in
the URL would end up in logs. So the client sends the token as its first message, within
5 seconds:

```
client: {"type": "auth", "token": "<access token>"}
server: {"type": "ready", "user_id": "..."}
```

After that, the client can send `{"type": "ping"}` to get `{"type": "pong"}`.

| Close code | Meaning |
| --- | --- |
| 4400 | The client sent something that isn't a JSON object |
| 4401 | Login failed |
| 4429 | Too many connections (5 per user) |
| 1011 | Server error, for example Redis is down |

**Trade-off.** Pub/sub is fire-and-forget: Redis doesn't keep events, so a user who is offline
misses them. After reconnecting, get the current state with `GET /documents` and
`GET /documents/shared-with-me`.

## Caching and rate limiting

Both use Redis (database 1). If Redis is down, they are skipped with a warning in the log.

**Search cache.** Results are kept for a short time under this key:

```
search:{user_id}:v{version}:{sha256 of query, limit and offset}
```

`version` is a counter per user, in `search_version:{user_id}`. When a document
changes (it finishes processing, or is renamed or deleted), the counter goes up by one for
its owner and everyone it's shared with. Changing a share does this for that user. The next
search then uses a new key, so all the old results are ignored, and they expire by themselves.

**Rate limits.** Each request adds one to
`ratelimit:{name}:{user id or IP}:{start of the time window}`. Over the limit, the response
is `429 Too Many Requests`. Uploads and searches are counted per user. Logins and
registrations are counted per IP address, so behind a reverse proxy, configure uvicorn's
`--forwarded-allow-ips`, or all users will share one limit.

| Header | Meaning |
| --- | --- |
| `X-Cache` | `HIT` (from the cache), `MISS` (new result) or `BYPASS` (Redis is down) |
| `X-RateLimit-Limit` | Requests allowed per window |
| `X-RateLimit-Remaining` | Requests left in this window |
| `X-RateLimit-Reset` | When the window ends (Unix time) |
| `Retry-After` | Seconds to wait (only on 429) |

| Setting | Default |
| --- | --- |
| `REDIS_CACHE_URL` | `redis://localhost:6380/1` |
| `SEARCH_CACHE_TTL_SECONDS` | 60 |
| `RATE_LIMIT_ENABLED` | true |
| `RATE_LIMIT_WINDOW_SECONDS` | 60 |
| `UPLOAD_RATE_LIMIT` | 10 |
| `SEARCH_RATE_LIMIT` | 30 |
| `AUTH_RATE_LIMIT` | 10 |

## Tests

Run the tests with `pytest`. The search tests use a separate `docuvault_test` database, and
are skipped if Postgres isn't running (`pytest -m "not postgres"` leaves them out).

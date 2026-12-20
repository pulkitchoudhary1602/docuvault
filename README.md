# DocuVault

[![CI](https://github.com/pulkitchoudhary1602/docuvault/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/pulkitchoudhary1602/docuvault/actions/workflows/ci.yml)

A document storage platform that reads the text of your PDFs, Word files and scans, and lets you search inside them.

**Live demo:** https://app.20-239-202-181.sslip.io

The demo runs on a small cloud VM that is sometimes stopped to save credit. If the link doesn't load,
contact me at pulkitchoudhary1602@gmail.com. Registration needs an invite code, which is available on request.

## Features

- **Upload** PDF, DOCX and TXT files of up to 20 MB, by drag and drop. The type is checked against the file's content.
- **Text extraction** in the background, per page. Scanned pages are read with OCR (Tesseract), with cleanup for photos.
- **Search** in names and contents, with phrases, `OR`, `-word` and results while typing, highlighted matches and
  snippets.
- **Sharing** with other users (`view` or `edit`), and **public links** that work without an account.
- **Activity log** of everything that happened to your documents.
- **Live updates** over WebSockets, and **webhooks** with signed payloads and retries.
- **Operations:** health checks, Prometheus metrics, a Grafana dashboard, rate limits, an invite code for
  registration and a storage quota per user.

## Architecture

```mermaid
flowchart LR
    browser[Browser] -->|HTTPS| caddy[Caddy]
    caddy -->|app.DOMAIN| web["web: nginx + React app"]
    caddy -->|"files.DOMAIN (signed downloads only)"| rustfs[(RustFS)]
    web -->|"/api, WebSocket"| api["API: FastAPI"]
    api --> postgres[(Postgres)]
    api --> redis[(Redis)]
    api --> rustfs
    redis -->|task queue| worker["worker: Celery"]
    beat["beat: Celery"] -->|sweepers, every minute| redis
    worker --> postgres
    worker --> rustfs
    worker -->|events| redis
```

Redis is the task queue, the search cache, the rate limiter's counter and the channel for live updates. Postgres
holds the documents' text and the search indexes. RustFS (S3-compatible) stores the files.

The diagram shows production. Locally, nginx is reached directly, without Caddy.

**From upload to search:**

1. **Upload.** `POST /documents` checks the type, the content's signature, the size and the user's quota. It stores
   the file in RustFS, and then inserts the document (`processing`) and its audit event in one transaction.
2. **Queue.** After the commit, it puts a task in Redis. If Redis is down, the upload still succeeds, and a sweeper
   queues it later.
3. **Claim.** A worker claims the document with a single `UPDATE` that sets `started_at`. If the same task is in the
   queue twice, the second one finds nothing to claim.
4. **Extract.** The worker saves the text page by page. PDF pages with fewer than 20 characters are read with OCR.
   Postgres turns each page into a `tsvector` column, which a GIN index covers.
5. **Notify.** The document becomes `ready`. The search cache of everyone who can see it is invalidated, and an event
   goes to their open WebSockets (through Redis) and to their webhooks.
6. **Search.** `GET /search` matches pages with `websearch_to_tsquery` and names with `pg_trgm`, ranks them, and caches
   the result in Redis for 60 seconds.

## Design decisions and trade-offs

- **Atomic claim and stuck-document sweeper:** a worker claims a document with one conditional `UPDATE`, and a sweeper
  queues documents again that have been started for over 15 minutes, or waited 30 minutes for a worker, at most 3
  times, so a crash or a lost task doesn't lose a document.
- **Per-page `tsvector` with GIN:** the searchable text is a generated column per page, so Postgres keeps it current
  by itself, and a match can point to the page it's on.
- **Versioned search cache:** each user has a version number in the cache key, and any change to a document they can
  see increments it, so outdated results are never served and need no deleting.
- **Row-level locking for quotas:** before a new document is inserted, the user's row is locked (`FOR NO KEY UPDATE`)
  and the total is checked again, so parallel uploads can't exceed the quota together.
- **Append-only audit log:** events are written in the same transaction as the change, and the API can't edit or
  delete them (only the retention job removes them, after 365 days by default).
- **Rate limiting:** fixed windows per user or IP address are counted in Redis, and logins and registrations fall back
  to a count in each process when Redis is down, so a Redis failure doesn't open the door to password guessing.
- **Presigned URLs:** browsers download files straight from storage with links that are valid for 5 minutes, so the
  API never streams file contents, and storage still needs no public access.

## Reliability

**Failure drills.** Scripts break one service at a time under load and measure what users see
([docs/failure-drill.md](docs/failure-drill.md)). Seven of nine drills were run, and all seven recovered without
restarting the app. Recovery times (from the repair until all requests worked): stopped worker 1.0 s, stopped Redis
26.4 s, hanging Redis 15.7 s, stopped Postgres 0.9 s, hanging Postgres 0.3 s, stopped storage 6.6 s, and an API restart
under load 12.1 s.

The drills found a real bug: when Postgres hung, waiting requests used up the database connections and threads, and
blocked each other even after Postgres was back. The fix was client-side time limits, a bounded wait for a connection,
and a cap on concurrent requests with a 503 beyond it.

| Postgres hangs | Before the fix | After the fix |
| --- | --- | --- |
| Recovery | Not within 90 s | 0.3 s |
| Errors during the failure | 500s, and timeouts after 20 s | 503, within 6.0 s |

The first run kept failing for about 169 s and the second only during the 45 s outage, so their numbers of failed
requests aren't comparable: the recovery time and the type of error are the meaningful comparison.

When Redis hung, uploads used to time out (6 of 9). After adding broker timeouts, all 9 were accepted.

**Load test.** Search with 10 virtual users for 60 seconds, measured with k6 ([docs/load-test.md](docs/load-test.md)):

| | With the cache | Without |
| --- | --- | --- |
| p50 | 14 ms | 61 ms |
| p95 | 61 ms | 122 ms |
| p99 | 183 ms | 320 ms |
| Cache hit ratio | 93.1% | 0% |
| Errors (not counting 429) | 0% | 0% |

These are single runs on a laptop that also ran k6, not a measure of production capacity.

## Known limitations

- **English only:** the search uses Postgres's English dictionary, and OCR reads English by default.
- **No typo tolerance:** a misspelled word isn't found.
- **Offset pagination:** pages are counted with `limit` and `offset`, which gets slower deep into a list and can skip or
  repeat items when documents change meanwhile.
- **No password reset and no MFA.**
- **One server:** the deployment has one of each service, so an update or a crash interrupts the app for a few seconds.
- **Public links don't expire:** they work until the owner disables or replaces them.

## Run locally

Requires Docker Desktop (or Docker Engine with Compose 2.24 or newer). In PowerShell, from this folder:

```powershell
Copy-Item .env.example .env     # then set the passwords in .env (see below)
docker compose -f docker-compose.stack.yml up -d --build
```

Open **http://127.0.0.1:8080**. More on this setup: [Running with Docker](#running-with-docker).

To work on the code instead, run the services in Docker and the app on your computer. This requires Python 3.13:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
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

In a third terminal, start beat. It makes the worker look for lost work every minute (see
[Sweepers](#sweepers)). Run only one:

```powershell
.\venv\Scripts\Activate.ps1
celery -A app.tasks.celery_app beat --loglevel=info
```

For the web app, see [Frontend](#frontend).

Set these in `.env` before starting:

| Variable | What it is |
| --- | --- |
| `POSTGRES_PASSWORD` | Database password |
| `REDIS_PASSWORD` | Redis password. Docker Compose doesn't start without it |
| `SECRET_KEY` | Long random string that signs login tokens |
| `S3_ACCESS_KEY` | RustFS user name (at least 3 characters) |
| `S3_SECRET_KEY` | RustFS password (at least 8 characters) |

These have working defaults: `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `MAX_UPLOAD_MB`,
`REDIS_URL`, `MAX_EXTRACTED_PAGES`, `TXT_PAGE_CHARS`, `APP_NAME`, `POSTGRES_USER`, `POSTGRES_DB`,
`POSTGRES_HOST`, `POSTGRES_PORT`, `ALGORITHM` (for login tokens) and `ACCESS_TOKEN_EXPIRE_MINUTES`
(how long a login lasts).

| Service | Address |
| --- | --- |
| API | http://localhost:8001 |
| Postgres | localhost:5433 |
| Redis (task queue) | localhost:6380 |
| RustFS API (file storage) | http://localhost:9010 |
| RustFS console (web page) | http://localhost:9011/rustfs/console/ |

Only your own computer can reach these.

**If you set this up before `REDIS_PASSWORD` existed:** add it to `.env`, run `docker compose up -d`,
and restart the API, the worker and beat. `REDIS_URL` can stay as it is, because the app adds the
password by itself. Letters and digits are best:
`python -c "import secrets; print(secrets.token_hex(24))"`.

Check http://localhost:8001/health, or browse the API docs at http://localhost:8001/docs.

**Tests:** `pytest` for the backend, and `npm test` in `frontend/`. See [Tests](#tests).

## Deployment

[docs/deployment.md](docs/deployment.md) goes from a new Ubuntu 22.04 or 24.04 server (2 processors, 4 GB of memory)
to a working https address. A script prepares the server: Docker, a user without sudo, a firewall that allows only
SSH, HTTP and HTTPS, swap, automatic security updates and SSH with keys only. Another one generates all the secrets
on the server. `docker-compose.prod.yml` adds Caddy to the same containers, which gets the certificates by itself and
is the only service that can be reached from outside. `deploy.sh` updates the app, and `backup.sh` backs up the
database and the files. The address can be your own domain, or a free name like `sslip.io` without one.

## Tech stack

| Part | Technology |
| --- | --- |
| API | Python 3.13, FastAPI, SQLAlchemy 2, Alembic, Pydantic |
| Background jobs | Celery, with Redis as the broker |
| Text extraction | PyMuPDF, python-docx, Tesseract (OCR) |
| Database | PostgreSQL 16: full-text search, `pg_trgm` |
| Cache, rate limits, live updates | Redis 7.4 |
| File storage | RustFS (S3-compatible), through boto3 |
| Frontend | React 19, TypeScript, Vite, Tailwind CSS, TanStack Query |
| Serving | nginx, and Caddy for HTTPS in production |
| Monitoring | Prometheus, Grafana |
| Testing | pytest, Vitest, Testing Library, k6, failure-drill scripts in PowerShell |
| CI | GitHub Actions: tests, migration checks, a Docker smoke test, gitleaks, pip-audit |

## Project layout

| Folder | Contents |
| --- | --- |
| `app/api/` | The HTTP and WebSocket endpoints |
| `app/services/` | The logic: documents, search, sharing, links, audit log, webhooks, storage, OCR |
| `app/tasks/` | Celery tasks: processing, webhook delivery, sweepers |
| `app/core/` | Settings, rate limits, circuit breaker, metrics, logging, error handling |
| `app/models/`, `alembic/` | Database tables, and their migrations |
| `frontend/` | The React app, and its nginx configuration |
| `tests/` | Backend tests |
| `deploy/`, `scripts/deploy/` | Caddy and Prometheus for production, and the server scripts |
| `loadtest/`, `drills/` | k6 load tests, and failure drills |
| `observability/` | Prometheus and Grafana for development |
| `docs/` | [Deployment](docs/deployment.md), [load test](docs/load-test.md), [failure drills](docs/failure-drill.md), [security review](docs/security-review.md) |

# Reference

The rest of this file describes each part in detail.

## Frontend

The web app is in `frontend/` (React, Vite, TypeScript). It needs Node.js, and the API running
on port 8001.

```powershell
cd frontend
npm install
npm run dev
```

Then open http://localhost:5173. The dev server passes on requests to `/api/...` to the API, so
no CORS settings are needed.

| Screen | What it does |
| --- | --- |
| Log in, Create account | Logs you in, and takes you back to where you wanted to go |
| My documents | Upload files (drag them in, or click), and download, rename or delete them |
| Shared with me | Other people's documents. You can rename those you may edit |
| Search | Type in the box at the top to search inside all these documents. The search is in the URL, so you can bookmark it |
| Activity | What happened to your documents, see [Audit log](#audit-log) |
| Public link | What visitors with a [link](#link-sharing) see. Needs no account |

Changes show up by themselves, through [live updates](#real-time-notifications). Only while those
aren't connected, documents that are still processing are checked every 3 seconds.

Run the tests with `npm test`. They don't need the API.

**Where the login token is kept.** In `sessionStorage`, which is a trade-off:

| Place | Survives a page refresh | Risk |
| --- | --- | --- |
| Memory only | No, every refresh logs you out | Lowest |
| `sessionStorage` | Yes, until the tab is closed | Any script on the page can read it |
| `localStorage` | Yes, even after closing the browser | The same, but for longer and in all tabs |

Because scripts can read it, the app must stay free of XSS. So never use `innerHTML` or
`dangerouslySetInnerHTML`.

## Running with Docker

This starts everything in containers, so it only needs Docker Desktop (or Docker Engine with
Compose 2.24 or newer). Create `.env` as under [Run locally](#run-locally), and then:

```powershell
docker compose -f docker-compose.stack.yml build      # build the images
docker compose -f docker-compose.stack.yml up -d      # start, or apply changes
docker compose -f docker-compose.stack.yml ps -a      # what is running
docker compose -f docker-compose.stack.yml logs -f api worker
docker compose -f docker-compose.stack.yml down       # stop. The data stays
```

Open **http://127.0.0.1:8080**. Files are downloaded from port 9020. No other ports are open.

The data is in the volumes `docuvault-stack_postgres_data`, `docuvault-stack_rustfs_data` and
`docuvault-stack_redis_data` (`docker volume ls`). They are separate from those for development, so
the two don't share documents or accounts. **`down -v` deletes them, with all documents.**

| Service | What it does |
| --- | --- |
| `web` | nginx: serves the web app, and passes on `/api/` to `api` |
| `api` | The API. Only `web` can be reached from outside |
| `worker` | Processes documents and sends webhooks |
| `beat` | Starts the [sweepers](#sweepers) |
| `migrate` | Updates the database tables, and then ends |
| `postgres`, `redis`, `rustfs` | Database, task queue and file storage. The app creates the bucket with the first upload |

**Settings** come from `.env`. A few are replaced in `docker-compose.stack.yml`, mostly addresses
like `POSTGRES_HOST`, because containers reach each other by name. These are only used here:

| Setting | Default | Meaning |
| --- | --- | --- |
| `WORKER_CONCURRENCY` | 2 | Tasks that a worker does at the same time, each in its own process |
| `WORKER_MAX_TASKS_PER_CHILD` | 200 | Such a process is replaced after this many tasks, which frees memory |
| `WEB_MAX_BODY_SIZE` | 21m | The largest request. Keep it a bit above `MAX_UPLOAD_MB` |
| `S3_PUBLIC_ENDPOINT_URL` | http://127.0.0.1:9020 | See below |

**Migrations.** With each `up`, `migrate` runs `alembic upgrade head` before the API, the worker and
beat start. If it fails, they don't start: see `logs migrate`. It does nothing if the tables are up
to date.

**Restarting and scaling.**

```powershell
docker compose -f docker-compose.stack.yml restart worker          # doesn't read .env again
docker compose -f docker-compose.stack.yml up -d --scale worker=3
```

Use `up -d` after changing `.env`, and `up -d --build` after changing the code. There can be several
workers, but only one `beat`, or each job runs twice. Stopping a worker waits for its current tasks,
which can take minutes during OCR.

**The public address of storage.** Browsers download files directly from storage, with a signed URL.
The signature includes the hostname, so the URL has to be made for the address that browsers use:
`S3_PUBLIC_ENDPOINT_URL`. The app itself uses `S3_ENDPOINT_URL`. If they are the same, as in
development, leave it empty. On a server, use a subdomain like `https://files.example.com`, with a
reverse proxy that passes requests on to RustFS **with the original `Host` header** (nginx:
`proxy_set_header Host $http_host;`). Otherwise all downloads fail with `SignatureDoesNotMatch`.

**The Redis password** protects the task queue: whoever can write to it can start tasks. It's in
`REDIS_PASSWORD`, and the app adds it to `REDIS_URL` and `REDIS_CACHE_URL`, unless they contain one.

**Why one image for the backend?** The API, the worker, beat and `migrate` need nearly the same code
and packages. With one image, they can't have different versions, and there is only one to build.
The trade-off: the API's image also contains Tesseract, which only the worker needs.

### Production notes

**[docs/deployment.md](docs/deployment.md)** explains step by step how to run it on a small server, with HTTPS. It takes
care of the first four points. For other setups:

- Set `APP_ENV=production`, `DEBUG=false` and `LOG_FORMAT=json`. The app then refuses
  [unsafe settings](#running-in-production), and `METRICS_TOKEN` is required.
- **TLS:** put a reverse proxy with HTTPS in front of port 8080, and of port 9020 for storage. Then
  let nginx know its address, so that rate limits apply to each user and not to the proxy: set the
  environment variable `DOCUVAULT_TRUSTED_PROXY` of `web` to that address, or to its subnet.
- **HSTS:** set the header `Strict-Transport-Security` in that proxy.
- **Its logs:** make it not log the paths `/s/` and `/api/public/`, which contain the tokens of
  [public links](#link-sharing).
- **Backups:** back up Postgres (`pg_dump`) and the files in RustFS, both at about the same time.
  One is useless without the other. Try restoring them. Redis needs no backup.
- **Secrets:** `.env` contains all of them, so only the server's administrator should be able to read
  it. Use different ones than in development, and never commit it. They aren't in the images, but
  whoever may use Docker on the server can see them.
- **Updates:** all versions are fixed, so security updates of packages and images don't arrive by
  themselves. [Dependabot](#dependency-updates) suggests them. Those of the operating systems inside
  our two images are installed by `docker compose -f docker-compose.stack.yml build --no-cache --pull`.

## Search

`GET /search?q=...` searches the names and contents of your documents, and of those shared with
you. It needs a login token.

| Parameter | Meaning |
| --- | --- |
| `q` | What to search for (2 to 200 characters) |
| `scope` | Where: `all` (default), `name` or `content` |
| `limit`, `offset` | Which part of the results (`limit`: default 10, max 50; `offset`: max 100000, as in all lists) |

### Contents

Only documents that have been processed are found by their contents.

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

The last word may be incomplete, for results while typing: `pyth` finds "Python". Pages with the
whole word come first. This isn't done in quotes or after a minus.

### Names

Names are found even while a document is processing, or if that failed. The rules are simpler:

- The name must contain every word. Parts of words count: `mark` finds `sem-marksheet.pdf`.
- A `"quoted phrase"` counts as one word.
- With `-word`, the name must not contain the word. At least one other word is needed.
- `OR` is ignored, so `invoice OR receipt` only finds names with both.
- Upper and lower case are the same, and `%` and `_` have no special meaning.

### Results

Each document appears once, even if both its name and its contents match. Documents whose name
matches come first: an exact match, then names that start with the first word, then the others.
After that, the best content match comes first, and then the newest document.

| Field of a result | Meaning |
| --- | --- |
| `matched_in` | `["name"]`, `["content"]` or both |
| `status` | `processing`, `ready` or `failed` |
| `filename_highlighted` | The name as safe HTML, with `<mark>` around the matches |
| `match_count`, `hits` | The number of matching pages, and the best 3. If only the name matches, they are `0` and `[]` |

**Why pg_trgm?** A normal index, or the full-text one, can't find parts of words. The Postgres
extension `pg_trgm` can, because it indexes every group of three letters. Words of one or two
letters work too, but the index doesn't help with them.

## OCR

A scanned PDF contains pictures of pages instead of text. DocuVault reads them with
[Tesseract](https://github.com/tesseract-ocr/tesseract), so that they can be searched too.

### Installing Tesseract

It's a separate program, which the worker starts:

- **Windows:** install it, then set the full path in `.env`:
  `TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe`
- **Docker (Debian):** install the package `tesseract-ocr`.

If Tesseract or a language is missing, documents that need OCR fail with "OCR is not available
on this server". The worker logs the cause once as an error. It doesn't retry, because waiting
doesn't install a program. Other documents are not affected. Later, the owner can
process a failed document again with `POST /documents/{id}/reprocess`.

### When it runs

Every PDF first goes through the normal extraction. Only pages with fewer than
`OCR_MIN_PAGE_CHARS` characters are then read with OCR, so a document can have both kinds of
pages. Pages that are completely blank are skipped. If OCR finds nothing on a page, the page
keeps the little text it had. If no page has any text, the document fails with "Couldn't read any
text. If this is a scan or photo, try a clearer, straighter, higher-resolution image."

`document_pages.source` says where the text of a page comes from: `text` or `ocr`. Searching
works the same for both. In the API, documents have `ocr_used` (at least one page was read with
OCR) and `ocr_truncated` (more than `OCR_MAX_PAGES` pages needed it, so the last ones were
skipped). The audit log has the method (`text`, `ocr` or `mixed`) and the number of pages.

### How a page is read

Photos of paper are often tilted, badly lit and small. So each page is cleaned up first:

1. If the page is just one image, take that image in its original resolution. Otherwise, render
   the page.
2. Make it gray, and enlarge it to about `OCR_TARGET_DPI`.
3. Remove shadows and tints, noise and blur, and increase the contrast.

Then Tesseract reads it, in up to `OCR_MAX_ATTEMPTS_PER_PAGE` attempts:

| Attempt | Strategy | What it expects |
| --- | --- | --- |
| 1 | `auto` | A normal page |
| 2 | `block` | One block of text. The image is now straight (if tilted by up to 10 degrees), and black and white |
| 3 | `sparse` | Bits of text anywhere, like in a form |
| 4 | `column` | One column of text in different sizes |

If Tesseract isn't sure about the first attempt, it checks whether the page is sideways or upside
down, and the next attempts use a turned image.

Words with a confidence below `OCR_MIN_CONFIDENCE` are dropped, and so is what looks like dirt. The
first attempt that then has `OCR_MIN_PAGE_CHARS` characters wins. If none has, the best one is used, if
it has at least three words, or one that is almost certain. With `OCR_PREPROCESS=false`, there is none
of this: pages are rendered at `OCR_DPI` and read once.

| What | How well it works |
| --- | --- |
| Clean scans | Good |
| Photos | Better than without all this, but not guaranteed. Light, sharpness and resolution matter |
| Handwriting | **Not supported.** Tesseract only knows printed text, so it's dropped or misread |

### Limits

OCR has its own deadlines, because Celery's time limits don't work on Windows or with
`--pool=solo`. Each run of Tesseract has a timeout, after which it's killed. The total time is
checked before each page and each attempt. If it is exceeded, or the first attempt at a page times
out, the whole document fails, and no pages are saved: half a document would look complete in the
search. If a later attempt times out, the page is left with the best one so far.

The [sweeper](#sweepers) queues documents again that have been `processing` for longer than
`DOCUMENT_STUCK_SECONDS`, counted from when the worker started on them. OCR must be done long
before that, or two workers would do the same work. So the app refuses to start if
`OCR_TOTAL_TIMEOUT_SECONDS` is more than half of `DOCUMENT_STUCK_SECONDS`. There's a similar rule
for [all of the processing](#limits-for-requests-and-files).

Large pages are rendered with fewer DPI, to at most 25 million pixels. A page that contains an
image of more than 150 million pixels makes the document fail. Otherwise, a small file could use
up all the memory.

| Setting | Default | Meaning |
| --- | --- | --- |
| `OCR_ENABLED` | true | If false, scanned pages have no text |
| `TESSERACT_CMD` | tesseract | The program, with its path if it's not on `PATH` |
| `OCR_LANGUAGES` | eng | Language packs, like `eng+deu` |
| `OCR_PREPROCESS` | true | Clean up the images, and try several ways to read them |
| `OCR_DPI` | 200 | Resolution of the rendered pages. With `OCR_PREPROCESS`, at least `OCR_TARGET_DPI` |
| `OCR_TARGET_DPI` | 300 | Smaller images are enlarged to this, at most four times |
| `OCR_MIN_CONFIDENCE` | 40 | Words of which Tesseract is less sure are dropped (0 to 100) |
| `OCR_MAX_ATTEMPTS_PER_PAGE` | 3 | 1 to 4. More can't exceed the total time |
| `OCR_MAX_PAGES` | 30 | Pages per document to read with OCR |
| `OCR_PAGE_TIMEOUT_SECONDS` | 60 | For one attempt at a page |
| `OCR_TOTAL_TIMEOUT_SECONDS` | 240 | For all pages of a document |
| `OCR_MIN_PAGE_CHARS` | 20 | A page with fewer characters is treated as an image. Also what OCR must find to be content with an attempt |

### Trade-offs

- **CPU:** a page takes a second or more of full CPU use, and bad ones several times as long, because
  of the attempts. Other tasks wait meanwhile. Busy servers need more workers. A long document of
  bad photos may exceed the total time. More DPI is slower.
- **Accuracy:** OCR makes mistakes, especially with poor scans and tables. Words
  that were misread can't be found.
- **Languages:** each language needs its pack (Debian: `tesseract-ocr-deu`), and each one
  in `OCR_LANGUAGES` makes OCR slower.

## Permissions

A document's owner can share it with other users, with `view` or `edit` permission.

| Action | Request | Owner | Edit | View | No access |
| --- | --- | --- | --- | --- | --- |
| See details | `GET /documents/{id}` | yes | yes | yes | 404 |
| Download | `GET /documents/{id}/download` | yes | yes | yes | 404 |
| Find in search | `GET /search` | yes | yes | yes | not in results |
| Rename | `PATCH /documents/{id}` | yes | yes | 403 | 404 |
| Delete | `DELETE /documents/{id}` | yes | 403 | 403 | 404 |
| Process again (if it failed, else 409) | `POST /documents/{id}/reprocess` | yes | 403 | 403 | 404 |
| Share, or change a share | `POST /documents/{id}/shares` | yes | 403 | 403 | 404 |
| List shares | `GET /documents/{id}/shares` | yes | 403 | 403 | 404 |
| Remove someone's share | `DELETE /documents/{id}/shares/{user_id}` | yes | own only | own only | 404 |

`GET /documents` lists the documents you own, and `GET /documents/shared-with-me` the ones
shared with you.

**Why 404 and not 403?** Without access, you get the same 404 as for a document that doesn't
exist. A 403 would reveal that it does. Once a document is shared with you, you already know
it exists, so doing more than you're allowed to gives an honest 403.

Sharing again with the same permission changes nothing: it sends no event and records nothing.

## Link sharing

The owner of a document can create a link for it. Anyone who has the link can see the
document's name, type, size and date, and download it, without an account.

| Action | Request | Who |
| --- | --- | --- |
| See the link | `GET /documents/{id}/link` | Owner |
| Enable it | `PUT /documents/{id}/link` | Owner |
| Replace it | `POST /documents/{id}/link/regenerate` | Owner |
| Disable it | `DELETE /documents/{id}/link` | Owner |
| Details | `GET /public/links/{token}` | Anyone |
| Download | `GET /public/links/{token}/download` | Anyone |

Others get 403 or 404 on the owner's endpoints, as under [Permissions](#permissions).
Replacing a link that isn't enabled gives 409.

**The token.**

```
key   = HMAC-SHA256(SECRET_KEY, "docuvault-link-v1")
token = link_id + "." + HMAC-SHA256(key, link_id)
```

`link_id` is 16 random bytes, and the only part in the database. The signature can always be
computed again from it, so the owner can look up the link at any time.

- Someone who steals the database learns which documents have a link, but can't open any: for
  the signatures they also need `SECRET_KEY`. With both, they can open all links.
- `SECRET_KEY` alone isn't enough either, because `link_id` can't be guessed.
- Changing `SECRET_KEY` breaks all existing links. The owner's page then shows new ones.

**What a link doesn't do.** Its token works on the two public endpoints only. The document
doesn't show up in anyone's search or "shared with me" list, and can't be changed.

**Turning it off.** After disabling or replacing a link, or deleting the document, the old
token gives a 404, the same as for a token that never existed. Enabling a link again makes a
new token.

**Limits.** Each IP address can make 60 requests per minute. After 10 wrong tokens, it gets
429 for all links until the minute is over, even for the right ones: otherwise it could go on
guessing. Without Redis, each process counts by itself.

**Logs.** The token is part of the URL, so the access log has the route
(`/public/links/{token}`) instead, and anything that looks like a token is replaced by
`[REDACTED]`. Each use is logged with the `document_id` and a `result` (`ok` or `not_found`). A
reverse proxy has its own logs: configure it not to log these paths. Responses have
`Cache-Control: no-store` and `Referrer-Policy: no-referrer`, so that the token doesn't end up
in caches or on other websites.

**Trade-offs.**

- Whoever gets the link can pass it on. There is no password or expiry date. The
  [audit log](#audit-log) shows when it was used, but not by whom.
- There is one link per document, so you can't turn it off for one person only.
- A download URL that was already handed out works for up to 5 more minutes.
- People behind the same IP address share the limits, so one of them can lock out the others.

## Audit log

The audit log shows the owner what happened to their documents, newest first:

| Request | What it shows |
| --- | --- |
| `GET /activity` | Everything. Filter with `document_id`, `action` (can be repeated), `since` and `until` |
| `GET /documents/{id}/activity` | One document, also after it was deleted |

Both have `limit` and `offset`. Times need a time zone, like `2026-01-31T12:00:00Z`. Events from
`since` on and before `until` are included.

```json
{
  "id": "0b0f5e0e-6f0c-4c1e-9a55-0d8f7d3c2b11",
  "created_at": "2026-01-31T12:00:00.000000Z",
  "action": "share.changed",
  "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "filename": "report.pdf",
  "actor_email": "alice@example.com",
  "target_email": "bob@example.com",
  "details": {"old_permission": "view", "new_permission": "edit"}
}
```

| Action | `details` |
| --- | --- |
| `document.uploaded`, `document.deleted` | |
| `document.renamed` | `old_name`, `new_name` |
| `document.downloaded` (by a user) | |
| `document.viewed` (by a user, opened in the browser) | |
| `document.processed` | `page_count`, `method`, `ocr_pages`, `truncated` |
| `document.reprocess_requested` | |
| `document.failed` | `reason` |
| `share.added` | `permission` |
| `share.changed` | `old_permission`, `new_permission` |
| `share.removed` (by the owner), `share.left` | |
| `link.enabled`, `link.regenerated`, `link.disabled` | |
| `link.downloaded` (with a public link) | |
| `link.viewed` (with a public link, opened in the browser) | |

`actor_email` is who did it. It's null for the system (`document.processed`, `document.failed`)
and for `link.downloaded` and `link.viewed`.

**What isn't recorded.** For public links: the token, the IP address and the browser, because
the owner has no right to know who visitors are. Also not recorded: looking at a document's
details, searching, and requests that were refused. A download is recorded when its URL is handed out;
whether the URL is used, and how often, is unknown.

**All or nothing.** An event is saved in the same database transaction as the change. So there
is never a change without its event, or an event for something that didn't happen. Pressing
the same button twice only counts once: enabling a link that is enabled records nothing.

**It can't be changed.** There are no requests to edit or delete events. Emails and filenames
are copies from the time of the event, and there is no foreign key to the document, so the
history stays after the document is renamed or deleted. (Someone with access to the database
could still change it.)

**Who can read it.** Only the owner. Everyone else gets a 404, even those who may edit the
document.

**For how long.** A [sweeper](#sweepers) deletes events after `AUDIT_RETENTION_DAYS` (365). 0
keeps them forever. Once all events of a deleted document are gone, its activity is a 404 too.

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
| `document.processed` | Everyone with access | Processing ends (`ready` or `failed`), or is started again (`processing`) | `document_id`, `filename`, `status`, `page_count`, `error_message` |
| `document.renamed` | Everyone with access | Renamed | `document_id`, `filename` (the new one), `old_filename` |
| `document.deleted` | Everyone who had access | Deleted | `document_id`, `filename` |
| `document.shared` | Grantee | Shared, or permission changed | `document_id`, `filename`, `permission`, `shared_by` |
| `document.share_revoked` | Grantee | The owner removes the share | `document_id`, `filename` |

"Everyone with access" is the owner and the users it's shared with, including the one who did
it. People who only have a [link](#link-sharing) aren't among them.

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
{"document_id": "...", "filename": "new.pdf", "old_filename": "old.pdf"}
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
| 1011 | Server error, for example Redis just went down |
| 1013 | Redis has been down for a while, try again later |

**Trade-off.** Pub/sub is fire-and-forget: Redis doesn't keep events, so a user who is offline
misses them. After reconnecting, get the current state with `GET /documents` and
`GET /documents/shared-with-me`.

## Webhooks

With a webhook, DocuVault sends your events to your own server, as HTTP POST requests.

| Request | What it does |
| --- | --- |
| `POST /webhooks` | Add a webhook: `{"url": "https://...", "events": [...]}` (all events if left out) |
| `GET /webhooks`, `GET /webhooks/{id}` | Show your webhooks |
| `PATCH /webhooks/{id}` | Change `url`, `events` or `is_active` |
| `DELETE /webhooks/{id}` | Remove a webhook |
| `POST /webhooks/{id}/rotate-secret` | Replace the secret |
| `POST /webhooks/{id}/test` | Send a `webhook.test` event |
| `GET /webhooks/{id}/deliveries` | Show what was sent (filter with `?status=failed`) |
| `GET /webhooks/{id}/deliveries/{delivery_id}` | Show one delivery, including its payload |
| `POST /webhooks/{id}/deliveries/{delivery_id}/redeliver` | Send it again |

The secret is only shown when you add the webhook or rotate the secret.

### What you receive

The events are `document.processed`, `document.shared` and `document.share_revoked`, in the
same format as [real-time notifications](#real-time-notifications). (`document.renamed` and
`document.deleted` are only sent as notifications.)

```json
{
  "id": "0b0f5e0e-6f0c-4c1e-9a55-0d8f7d3c2b11",
  "type": "document.shared",
  "timestamp": "2026-01-31T12:00:00.000000+00:00",
  "data": {
    "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "filename": "report.pdf",
    "permission": "view",
    "shared_by": "alice@example.com"
  }
}
```

| Header | Value |
| --- | --- |
| `Content-Type` | `application/json` |
| `User-Agent` | `DocuVault-Webhooks/1.0` |
| `X-DocuVault-Event` | The event type |
| `X-DocuVault-Delivery` | The delivery's id, the same for every attempt |
| `X-DocuVault-Timestamp` | When it was sent (Unix time, in seconds) |
| `X-DocuVault-Signature` | `v1=` and the signature |

### Checking the signature

Anyone can send requests to your URL, so check that they're from DocuVault. The signature is:

```
HMAC-SHA256(key = the secret, including "whsec_",
            message = timestamp + "." + request body)    as lowercase hex
```

Use the exact bytes of the body, before parsing the JSON. Reject timestamps more than
5 minutes off, so that nobody can send you a captured request again later.

```python
import hashlib
import hmac
import time


def verify_signature(secret, header, timestamp, body, tolerance=300):
    try:
        seconds = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - seconds) > tolerance:
        return False
    message = f"{seconds}.".encode() + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"v1={digest}".encode(), header.encode())
```

### Retries

Answer quickly, with any 2xx status, and do slow work afterwards. One attempt may take
`WEBHOOK_TOTAL_TIMEOUT_SECONDS`, from looking up the hostname to the end of your answer. Connecting
and each pause while waiting for data have their own, shorter limits. If any is exceeded, the
attempt counts as a timeout, even if your status was 2xx. At most 4 KB of the response body are
read, and they are ignored.

| Setting | Default | Meaning |
| --- | --- | --- |
| `WEBHOOK_CONNECT_TIMEOUT_SECONDS` | 3 | For connecting |
| `WEBHOOK_TIMEOUT_SECONDS` | 5 | For each pause while waiting for data |
| `WEBHOOK_TOTAL_TIMEOUT_SECONDS` | 10 | For the whole attempt, at most 45 |

| Answer | What happens |
| --- | --- |
| 2xx | Success |
| 5xx, 408, 429, timeout or network error | Retried after 30 seconds, 2 minutes, 10 minutes, 1 hour and 6 hours (plus up to 20%), then failed |
| 3xx or other 4xx | Failed right away (redirects aren't followed) |

After 10 failed deliveries in a row, the webhook is disabled. To enable it again, set
`is_active` to `true`.

**At-least-once delivery.** You may get the same delivery twice, for example if your answer
got lost. Remember the `X-DocuVault-Delivery` ids you've handled, and ignore repeats.

### Security

- **Internal services are off limits.** Otherwise a user could make DocuVault call servers
  that only it can reach (an "SSRF" attack). URLs must use `https`, and every address of the
  hostname must be public. This is checked when you save the URL and again before each
  request, which then goes to exactly the address that was checked.
- **Secrets are stored unencrypted.** Unlike a password, a secret can't be hashed, because
  it's needed to make signatures. So someone who can read the database can forge them. In
  that case, rotate the secrets. Encrypting them would be safer, but needs a key to manage.

### Trade-offs of webhooks

A worker process sends one delivery at a time, and also processes documents. So many slow receivers
still delay everything else, each by up to `WEBHOOK_TOTAL_TIMEOUT_SECONDS` per attempt. With more
worker processes, that matters less. A separate queue with its own worker would keep webhooks
from delaying documents at all.

### Trying it out

1. In `.env`, set `WEBHOOK_ALLOW_PRIVATE_NETWORKS=true` (only for development), and restart
   the API and the worker.
2. Add a webhook with the URL `http://127.0.0.1:9100/`, and copy the secret.
3. Start the receiver, and then call `POST /webhooks/{id}/test`:

```powershell
python scripts/webhook_receiver.py --secret whsec_...
```

`--port` changes the port, and `--fail-rate 0.5` makes half of the answers errors, to see
retries.

### Lost deliveries

If Redis is down when an event happens, its deliveries stay `pending`. A
[sweeper](#sweepers) sends them later, or marks them as failed if the webhook is disabled.

### Settings for webhooks

| Setting | Default | Meaning |
| --- | --- | --- |
| `WEBHOOK_MAX_ENDPOINTS_PER_USER` | 5 | Webhooks a user may have |
| `WEBHOOK_MAX_ATTEMPTS` | 6 | Attempts per delivery |
| `WEBHOOK_RETRY_DELAYS_SECONDS` | [30, 120, 600, 3600, 21600] | Time before each retry |
| `WEBHOOK_DISABLE_AFTER_FAILURES` | 10 | Failed deliveries in a row that disable a webhook |
| `WEBHOOK_SIGNATURE_TOLERANCE_SECONDS` | 300 | Age at which `verify_signature` rejects a request |
| `WEBHOOK_DELIVERY_RETENTION_DAYS` | 30 | Finished deliveries are deleted after this. 0 keeps them forever |

## Caching and rate limiting

Both use Redis (database 1). If Redis is down, they are skipped, except that logins,
registrations and public links are still [limited](#login-limits-without-redis).

**Search cache.** Results are kept for a short time under this key:

```
search:{user_id}:v{version}:{sha256 of query, limit, offset and scope}
```

`version` is a counter per user, in `search_version:{user_id}`. When a document
changes (it is uploaded, finishes processing, or is renamed or deleted), the counter goes up by one for
its owner and everyone it's shared with. Changing a share does this for that user. The next
search then uses a new key, so all the old results are ignored, and they expire by themselves.

**Rate limits.** Each request adds one to
`ratelimit:{name}:{user id or IP}:{start of the time window}`. Over the limit, the response
is `429 Too Many Requests`. Logins,
registrations and public links are counted per IP address, so behind a reverse proxy, configure uvicorn's
`--forwarded-allow-ips`, or all users will share one limit. Everything else is counted per user.

**Failed logins** are also counted per account, whatever the IP address. After
`LOGIN_ACCOUNT_MAX_FAILURES`, logins to it get a 429 until the time window is over, even with the
right password. A successful login sets the count back to 0. Emails without an account are treated
the same, so the limit doesn't reveal which exist. Redis only sees a hash of the email. The
trade-off: someone who knows your email can lock you out for a while.

| Header | Meaning |
| --- | --- |
| `X-Cache` | `HIT` (from the cache), `MISS` (new result) or `BYPASS` (Redis is down) |
| `X-RateLimit-Limit` | Requests allowed per window |
| `X-RateLimit-Remaining` | Requests left in this window |
| `X-RateLimit-Reset` | When the window ends (Unix time) |
| `Retry-After` | Seconds to wait (only on 429) |

| Setting | Default |
| --- | --- |
| `REDIS_PASSWORD` (for all of Redis) | none |
| `REDIS_CACHE_URL` | `redis://localhost:6380/1` |
| `SEARCH_CACHE_TTL_SECONDS` | 60 |
| `RATE_LIMIT_ENABLED` | true |
| `RATE_LIMIT_WINDOW_SECONDS` | 60 |
| `UPLOAD_RATE_LIMIT` | 10 |
| `SEARCH_RATE_LIMIT` | 30 |
| `AUTH_RATE_LIMIT` | 10 |
| `LOGIN_ACCOUNT_MAX_FAILURES` | 10 |
| `LOGIN_ACCOUNT_WINDOW_SECONDS` | 900 |
| `REPROCESS_RATE_LIMIT` | 10 |
| `SHARE_RATE_LIMIT` | 30 |
| `WEBHOOK_RATE_LIMIT` (adding webhooks) | 10 |
| `WEBHOOK_SEND_RATE_LIMIT` (test and redeliver) | 10 |
| `ACTIVITY_RATE_LIMIT` (audit log) | 60 |
| `PUBLIC_LINK_RATE_LIMIT` | 60 |
| `PUBLIC_LINK_FAILURE_LIMIT` (wrong links) | 10 |

## Limits for requests and files

**Requests.** A request body that is too large is answered with `413 Content Too Large`, before the
login is checked. If the client doesn't say how large it is, reading stops at the limit.

**File types.** A PDF file must start with `%PDF-` and a DOCX file like a zip file, or the upload is
answered with `415 Unsupported Media Type`.

**DOCX files** are zip files, and a tiny one can unpack to gigabytes. So each is checked first, by
unpacking it bit by bit without keeping the result. Files that are encrypted, define XML entities or
have more than 3 million XML tags are refused too.

**PDF files.** A page may have at most 20 MB of drawing commands, and the document 20 million
characters of text. Only the first `MAX_EXTRACTED_PAGES` pages are read.

A file that exceeds a limit becomes a failed document with the reason. It's not retried.

| Setting | Default | Meaning |
| --- | --- | --- |
| `MAX_REQUEST_BODY_BYTES` | 1048576 (1 MB) | For all requests except uploads |
| `MAX_UPLOAD_MB` | 20 | For an uploaded file (64 KB more for the whole request) |
| `USER_STORAGE_QUOTA_MB` | 0 (no limit) | For all documents of a user together. More are answered with `413`. Shared documents count for their owner |
| `DOCX_MAX_ENTRIES` | 1000 | Files inside a DOCX file |
| `DOCX_MAX_UNCOMPRESSED_BYTES` | 104857600 (100 MB) | Size of all of them, unpacked |
| `DOCX_MAX_PART_BYTES` | 52428800 (50 MB) | Size of each, unpacked |
| `DOCX_MAX_COMPRESSION_RATIO` | 100 | Unpacked size divided by packed size. Only checked above 1 MB |
| `EXTRACTION_TIMEOUT_SECONDS` | 90 | For reading the text, without OCR |

`EXTRACTION_TIMEOUT_SECONDS` plus `OCR_TOTAL_TIMEOUT_SECONDS` (if OCR is enabled) must be at most three
quarters of `DOCUMENT_STUCK_SECONDS`, or the app refuses to start. The same goes for
`CELERY_TASK_TIME_LIMIT` plus `OCR_TOTAL_TIMEOUT_SECONDS`, which must be less. Otherwise, the
[sweeper](#sweepers) could queue documents again that are still being read.

The time is checked between paragraphs, and between the commands on a PDF page. A single step, like
unpacking a page, can't be interrupted, but its size is limited.

## Operations

### Running in production

```
uvicorn app.main:app --host 0.0.0.0 --port 8001 --timeout-graceful-shutdown 10
celery -A app.tasks.celery_app worker --pool=prefork --concurrency=2 --max-tasks-per-child=200
celery -A app.tasks.celery_app beat
```

[Running with Docker](#running-with-docker) does this for you. For the worker's metrics, set the
environment variable [`PROMETHEUS_MULTIPROC_DIR`](#settings-for-metrics).

With `APP_ENV=production`, the API, the worker and beat refuse to start if:

- a secret is too short or looks like a placeholder (contains `changeme`, `password`, `example` or
  similar). The minimum lengths are 32 for `SECRET_KEY`, 24 for `METRICS_TOKEN` (unless
  `METRICS_ENABLED` is false), 16 for `REDIS_PASSWORD`, 12 for `POSTGRES_PASSWORD` and `S3_SECRET_KEY`, and 8 for
  `S3_ACCESS_KEY`
- `ALGORITHM` is not `HS256`, `HS384` or `HS512`
- `DEBUG` or `WEBHOOK_ALLOW_PRIVATE_NETWORKS` is true
- `RATE_LIMIT_ENABLED` is false
- `REGISTRATION_INVITE_CODE` is set, but shorter than 8 characters
- `REQUEST_QUEUE_TIMEOUT_SECONDS`, `DB_POOL_TIMEOUT_SECONDS`, `DB_PING_TIMEOUT_SECONDS` and
  `DB_CONNECT_TIMEOUT_SECONDS` add up to more than 30

In any environment, they also refuse if the time limits don't fit together: those for
[OCR](#ocr) and [all of the processing](#limits-for-requests-and-files).

The pages `/docs`, `/redoc`, `/openapi.json` and `/demo` are off in production, unless `ENABLE_DOCS`
is true.

### Logs

Logs go to standard output. `LOG_FORMAT=console` is for reading them yourself, and
`LOG_FORMAT=json` (one object per line) for log collection systems:

```json
{"request_id": "5f0c...", "user_id": "7c9e...", "method": "GET", "route": "/documents/{document_id}", "status_code": 200, "duration_ms": 12.3, "timestamp": "2026-01-31T12:00:00.000+00:00", "level": "INFO", "logger": "app.access", "message": "GET /documents/{document_id} 200"}
```

| Field | Meaning |
| --- | --- |
| `timestamp`, `level`, `logger`, `message` | Always there |
| `request_id` | The same for everything one request caused, also in the worker |
| `user_id` | The logged-in user |
| `method`, `route`, `status_code`, `duration_ms` | In the access log (`app.access`): one line per request |
| `exception` | The traceback of an error |

**Finding out what went wrong.** Every response has an `X-Request-ID` header, and a 500 error
also has it in the body. Search the logs for that id. You can send your own `X-Request-ID` (8
to 64 letters, digits, `.`, `_` or `-`).

`route` has the template instead of the real path, so that requests can be counted per
endpoint. Passwords, tokens, secrets and the query strings of full URLs are replaced by
`[REDACTED]`. For the worker, `LOG_LEVEL` applies instead of `--loglevel`.

### Health checks

| Endpoint | Question | If it fails |
| --- | --- | --- |
| `GET /health` (liveness) | Is the process running? | Restart it |
| `GET /health/ready` (readiness) | Can it handle requests now? | Send it no requests until it can |

Liveness doesn't check other services, because restarting the API wouldn't fix a broken
database.

| Readiness | Code | When |
| --- | --- | --- |
| `ok` | 200 | Everything is up |
| `degraded` | 200 | Redis is down |
| `unavailable` | 503 | Postgres or storage is down |
| `shutting_down` | 503 | The API is stopping |

The result is kept for `READINESS_CACHE_SECONDS`, so that many requests don't cause many checks.

The Redis check also has `circuit`, the state of the [circuit breaker](#circuit-breaker).

Redis only makes it `degraded`, because most things work without it, although new uploads
aren't processed until it's back. With a 503, a Redis failure would take the whole API offline.

### Slow storage or database

If storage fails or takes too long, the response is a 503. No database connection is kept busy
while waiting for it, so other requests still work. A deleted document is gone even if its file
can't be deleted: the error is logged, and the file stays in storage.

Postgres stops queries that take longer than `DB_STATEMENT_TIMEOUT_MS`, or
`DB_WORKER_STATEMENT_TIMEOUT_MS` in the worker.

If Postgres is down or hangs, the response is a 503 with `Retry-After`, normally within seconds. Before
using a connection, the app checks that Postgres answers (`DB_PING_TIMEOUT_SECONDS`). A query that is already
running is given up 2 seconds after the time above.

At most `MAX_CONCURRENT_REQUESTS` requests are handled at the same time. Others wait for up to
`REQUEST_QUEUE_TIMEOUT_SECONDS`, and then get a 503 too. Otherwise, requests would pile up while the database
is slow, and [block each other](docs/failure-drill.md#findings-and-fixes) even when it's fast again. It must be
less than the number of threads (40).

### Stopping

**API.** On SIGTERM, uvicorn stops accepting connections, closes the WebSockets and lets
running requests finish, for up to `--timeout-graceful-shutdown` seconds. Then the app's own
cleanup runs, for up to `SHUTDOWN_GRACE_SECONDS`: it marks itself as shutting down, closes any
WebSockets still open (code 1001), and closes the Redis and database connections. Because
uvicorn goes first, WebSocket clients usually see its code, 1012. Clients should reconnect
after either.

**Worker.** On SIGTERM, it finishes the current task and takes no new ones. A task that is
interrupted anyway goes back to the queue, because tasks are only removed when done.

A task that runs longer than `CELERY_TASK_SOFT_TIME_LIMIT` is stopped: the document is marked
as failed, or the webhook is retried. If that doesn't help, the process is killed at
`CELERY_TASK_TIME_LIMIT`. These limits don't work on Windows or with `--pool=solo`.
Processing a document may take `OCR_TOTAL_TIMEOUT_SECONDS` longer, see [OCR](#ocr).

### Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `APP_ENV` | `development` | Or `production` |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `LOG_FORMAT` | `console` | Or `json` |
| `CORS_ORIGINS` | none | Websites that may call the API from a browser, separated by commas |
| `ENABLE_DOCS` | only in development | Whether the API docs and the demo page can be opened |
| `REGISTRATION_INVITE_CODE` | none | If set, only people who know it can [register](#invite-code) |
| `READINESS_CACHE_SECONDS` | 3 | How long `/health/ready` keeps its result |
| `DB_POOL_SIZE` | 5 | Database connections to keep open, per process |
| `DB_MAX_OVERFLOW` | 10 | Extra connections when it's busy |
| `DB_POOL_RECYCLE_SECONDS` | 1800 | Replace connections older than this |
| `DB_POOL_TIMEOUT_SECONDS` | 3 | How long to wait for a free connection |
| `DB_CONNECT_TIMEOUT_SECONDS` | 3 | For opening a connection (whole seconds, at least 2) |
| `DB_PING_TIMEOUT_SECONDS` | 2 | For the check that Postgres answers, before a connection is used |
| `MAX_CONCURRENT_REQUESTS` | 30 | Requests handled at the same time, per process. At most 35 |
| `REQUEST_QUEUE_TIMEOUT_SECONDS` | 3 | How long other requests wait for their turn |
| `CELERY_BROKER_TIMEOUT_SECONDS` | 2 | For connecting to the task queue, and for its answers. More than 1 |
| `DB_STATEMENT_TIMEOUT_MS` | 15000 | How long a query of the API may take |
| `DB_WORKER_STATEMENT_TIMEOUT_MS` | 60000 | The same for the worker and the sweepers |
| `S3_CONNECT_TIMEOUT_SECONDS` | 3 | For connecting to storage |
| `S3_READ_TIMEOUT_SECONDS` | 10 | For each pause while waiting for storage |
| `S3_MAX_ATTEMPTS` | 2 | Attempts per storage request |
| `SHUTDOWN_GRACE_SECONDS` | 10 | Time limit for the app's cleanup |
| `CELERY_TASK_SOFT_TIME_LIMIT` | 120 | Seconds until a task is stopped |
| `CELERY_TASK_TIME_LIMIT` | 150 | Seconds until it's killed |

### Invite code

If `REGISTRATION_INVITE_CODE` is set, `POST /auth/register` needs the same value in `invite_code`. If it's wrong or missing,
the answer is `403`, whether the email is registered or not. Attempts are limited like other registrations
(`AUTH_RATE_LIMIT`). Existing users can log in without it.

`GET /auth/registration` says whether a code is needed (`{"invite_code_required": true}`), so that the web app knows
whether to ask for it.

## Reliability mechanisms

### Circuit breaker

When Redis hangs, every request would wait for a timeout. The circuit breaker notices that
Redis keeps failing, and then skips it for a while.

```
               5 failures in a row
     +--------+ -----------------> +------+
     | closed |                    | open | <--------+
     +--------+                    +------+          |
         ^                             |             |
         |                             | 30 seconds  | the trial
         |                             v             | fails
         |    the trial works    +-----------+       |
         +---------------------- | half_open | ------+
                                 +-----------+
```

| State | Calls to Redis |
| --- | --- |
| `closed` | Go through |
| `open` | Are rejected at once |
| `half_open` | One goes through as a trial, the others are rejected |

While calls are rejected, searches run without the cache (`X-Cache: BYPASS`), notifications
aren't sent, and new WebSockets are closed with code 1013. Each state change is logged once.

- Every process has its own breaker, because they couldn't share one without Redis.
- The breaker doesn't cover the task queue, which Celery connects to by itself.
- Cached searches can't be invalidated while calls are rejected. So after Redis comes back, a
  search may show old results until they expire (`SEARCH_CACHE_TTL_SECONDS`).

### Login limits without Redis

Without Redis, requests can't be counted, and most endpoints then have no rate limit: a
working app matters more. But for logins that would be an invitation to guess passwords, so
logins and registrations are then counted in the process's memory, with the same
`AUTH_RATE_LIMIT`. The same goes for failed logins per account and for public links. With several API processes, each one counts separately, so the real limit
is that many times higher.

### Sweepers

Redis can lose a task, or be down when one should be queued. The database still knows what
should have happened, so two jobs look for lost work there:

| Job | Finds | Does |
| --- | --- | --- |
| `sweep_webhook_deliveries` | Deliveries `pending` for too long, or too late for their retry | Queues them. Marks them as failed if the webhook is inactive or there were too many attempts |
| `sweep_stuck_documents` | Documents that a worker started on but didn't finish, or that have waited for a worker for too long | Queues them, up to `DOCUMENT_MAX_REQUEUES` times. After that, or if they were started and are too old, marks them as failed |

**Claiming.** Two sweepers may run at the same time, but mustn't both queue the same row:

1. `SELECT ... FOR UPDATE SKIP LOCKED` locks the rows. Another sweeper skips locked rows
   instead of waiting for them.
2. In the same transaction, the rows are changed so that they don't look lost anymore. For a
   delivery, `next_attempt_at` is set to a time in the future (the "lease"); for a document,
   `started_at` is cleared and `updated_at` is set to now.
3. Only after the commit are the tasks queued. If the sweeper crashes before that, the rows
   look lost again after some time, and the next sweep finds them.

Normally the worker doesn't send a delivery before its `next_attempt_at`. So the sweeper gives
the lease to the task, and the worker makes an exception if it matches. A lost task that turns
up after all doesn't have the lease, so the delivery isn't sent twice.

**Documents.** When a worker starts on a document, it sets `started_at`. Waiting in a long queue
is normal, so a document only counts as stuck `DOCUMENT_STUCK_SECONDS` after that. One that was
never started may have lost its task, for example because Redis was down during the upload. It's
queued again after `DOCUMENT_QUEUE_WAIT_SECONDS`. Setting `started_at` is also a claim: if the same
task is in the queue twice, the second one does nothing.

Two more jobs delete old rows: `sweep_audit_events` from the [audit log](#audit-log), and
`sweep_old_webhook_deliveries` from the [webhook deliveries](#settings-for-webhooks). They need no
lease: the rows stay locked until they are gone.

### Settings for reliability

| Setting | Default | Meaning |
| --- | --- | --- |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | 0.5 | How long to wait for Redis |
| `REDIS_BREAKER_FAILURE_THRESHOLD` | 5 | Failures in a row that open the circuit |
| `REDIS_BREAKER_OPEN_SECONDS` | 30 | Time until a trial |
| `SWEEPER_INTERVAL_SECONDS` | 60 | How often the sweepers run |
| `SWEEPER_BATCH_SIZE` | 100 | Rows per sweep |
| `WEBHOOK_PENDING_GRACE_SECONDS` | 120 | Age at which an unsent delivery is lost |
| `WEBHOOK_LEASE_SECONDS` | 300 | How late a retry must be to be lost, and how long a claim lasts |
| `DOCUMENT_STUCK_SECONDS` | 900 | Time since a worker started after which a document is stuck |
| `DOCUMENT_QUEUE_WAIT_SECONDS` | 1800 | Time waiting for a worker after which its task is lost |
| `DOCUMENT_MAX_REQUEUES` | 3 | How often to try a stuck document again |
| `DOCUMENT_FAIL_AFTER_SECONDS` | 3600 | Age from which a stuck document isn't tried again |

## Observability

The API and the worker measure what they do. [Prometheus](https://prometheus.io) collects the
numbers every 10 seconds, and [Grafana](https://grafana.com) shows them in a dashboard.

### Running it

Set `GRAFANA_ADMIN_PASSWORD` in `.env`, start the API and the worker, and then:

```powershell
docker compose -f docker-compose.observability.yml up -d
```

| Service | Address |
| --- | --- |
| Grafana (log in as `admin`) | http://localhost:3001 |
| Prometheus | http://localhost:9090 |
| Metrics of the API | http://localhost:8001/metrics |
| Metrics of the worker | http://localhost:9101/metrics |

In Grafana, open Dashboards > **DocuVault Overview**. The route filter at the top applies to the
HTTP panels. If a panel stays empty, look at http://localhost:9090/targets: both targets should
be up.

Prometheus runs in a container and reaches the API and the worker as `host.docker.internal`. With
Docker Desktop that just works. On Linux, programs that listen on 127.0.0.1 can't be reached from
a container, so start uvicorn with `--host 0.0.0.0` and set `METRICS_WORKER_HOST=0.0.0.0`, and
use a firewall to block both ports from outside.

### Settings for metrics

| Setting | Default | Meaning |
| --- | --- | --- |
| `METRICS_ENABLED` | true | If false, nothing is measured and `/metrics` returns 404 |
| `METRICS_TOKEN` | none | If set, `/metrics` requires it. Must be set in production, with at least 24 characters |
| `METRICS_WORKER_HOST` | 127.0.0.1 | Address where the worker shows its metrics |
| `METRICS_WORKER_PORT` | 9101 | Port of the same |
| `PROMETHEUS_MULTIPROC_DIR` | none | For a worker with `--pool=prefork`: a folder for the numbers of its processes. Not in `.env`, but as an environment variable of the worker only |
| `GRAFANA_ADMIN_PASSWORD` | none | Only used when Grafana starts for the first time |

**With Docker.** To measure `docker-compose.stack.yml` instead, start it first, and then:

```powershell
docker compose -f docker-compose.observability.yml -f docker-compose.observability.stack.yml up -d
```

**Authentication.** With `METRICS_TOKEN`, a request to `/metrics` needs the header
`Authorization: Bearer <token>`. For Prometheus, write the token into the file
`observability/metrics_token` (git ignores it) and uncomment the lines about it in
`observability/prometheus.yml` and `docker-compose.observability.yml`.

**The worker** is a separate process with its own numbers, so it has its own endpoint. That one
has no token. Don't make its port reachable from the internet.

### Metrics

All metrics exist in both processes, but the API only changes those marked A, and the worker
those marked W. The others stay at 0, or absent.

| Metric | Labels | | Meaning |
| --- | --- | --- | --- |
| **HTTP** | | | |
| `http_requests_total` | `method`, `route`, `status` | A | Finished requests |
| `http_request_duration_seconds` | `method`, `route` | A | Time until the response was sent |
| `http_requests_in_progress` | | A | Requests being handled |
| **Search** | | | |
| `search_requests_total` | `scope`, `cache` | A | Searches. `cache` is `hit`, `miss` or `bypass` (Redis is down) |
| `search_db_duration_seconds` | `scope` | A | Time of searching in the database, so without hits |
| **Resilience** | | | |
| `rate_limit_rejections_total` | `limiter` | A | Requests answered with 429 |
| `circuit_breaker_state` | `breaker` | A W | 0 closed, 1 half open, 2 open |
| `circuit_breaker_transitions_total` | `breaker`, `to` | A W | Changes of the state |
| `redis_errors_total` | `operation` | A W | Failed Redis commands, without rejected ones |
| **Documents** | | | |
| `documents_processed_total` | `outcome`, `method` | W | `outcome` is `ready` or `failed`; `method` is `text`, `ocr` or `mixed`, or `unknown` if it failed for a reason outside the file |
| `document_processing_duration_seconds` | `method` | W | Without the time in the queue |
| `document_task_retries_total` | | W | Processing tried again after an error |
| `ocr_pages_total` | | W | Pages read with OCR |
| `ocr_page_duration_seconds` | | W | Time of reading one page, with all attempts |
| `ocr_attempts_total` | `strategy` | W | Attempts to read a page: `auto`, `block`, `sparse` or `column` |
| `ocr_page_outcome_total` | `outcome` | W | Pages: `text`, `low_confidence` (too little text) or `empty` |
| `sweeper_requeues_total` | `sweeper` | W | Lost work queued again |
| `celery_queue_length` | | A | Tasks of all kinds waiting for a worker, without those waiting for a retry |
| `documents_in_status` | `status` | A | Documents in the database |
| **WebSockets and webhooks** | | | |
| `websocket_connections` | | A | Open now, after login |
| `websocket_closes_total` | `code` | A | Closed WebSockets. Unusual codes count as `other` |
| `webhook_deliveries_total` | `outcome` | W | Attempts: `success`, `retry` (another follows) or `failed` |
| `webhook_delivery_duration_seconds` | | W | Time of one attempt |
| **Links and audit log** | | | |
| `public_link_requests_total` | `result` | A | `ok`, `not_found` or `rate_limited` |
| `audit_events_total` | `action` | A W | Events added to the audit log |

### Cardinality policy

Prometheus stores a separate time series for every combination of label values. So a label may
only have **a small, fixed set of values**. Never use:

- user ids, emails or IP addresses
- document ids or filenames
- tokens of any kind
- raw URL paths

This is about memory, but also about privacy: everyone who can see the metrics would see these.
A public link, for example, has its secret token in the path. That's why `route` is the template
(`/public/links/{token}`), and `unmatched` if no route fits. The same goes for everything else
that a client can choose: unknown HTTP methods and WebSocket close codes become `other`.

To find out about a single request or document, use the [logs](#logs) or the
[audit log](#audit-log).

### Useful queries

Try them at http://localhost:9090.

```promql
# Cache hit ratio of the search
sum(rate(search_requests_total{cache="hit"}[5m])) / sum(rate(search_requests_total[5m]))

# Database time saved by the cache, in seconds per second
sum(rate(search_requests_total{cache="hit"}[5m]))
  * sum(rate(search_db_duration_seconds_sum[5m])) / sum(rate(search_db_duration_seconds_count[5m]))

# p95 latency by route
histogram_quantile(0.95, sum by (le, route) (rate(http_request_duration_seconds_bucket[5m])))

# Share of requests that failed with 5xx
(sum(rate(http_requests_total{status=~"5.."}[5m])) or vector(0)) / sum(rate(http_requests_total[5m]))

# Tasks waiting for a worker
celery_queue_length
```

### Trade-offs

- **One process each.** The numbers are in the memory of one process. With `uvicorn --workers 4`,
  each scrape would reach a random one of four. Several separate processes are fine, if each has
  its own port and target. The same goes for `--scale worker=3`, where `worker:9101` is a random one.
- **The prefork pool** runs tasks in child processes. With `PROMETHEUS_MULTIPROC_DIR`, they write
  their numbers into files, and the worker's endpoint adds them up. The files of replaced
  processes stay until the worker restarts, or else its counters would go down.
- **Numbers start at 0 after a restart.** `rate()` and `increase()` take care of that. But they
  can miss the very first event of a series, because there is no earlier value to compare with.
- **Scrape-time values.** The queue length and the document counts are looked up when Prometheus
  asks, so short peaks in between are missed. Document counts are kept for 15 seconds. If Redis
  or Postgres doesn't answer, the value is left out, and the graph has a gap.
- **Audit events** are counted before their transaction is committed, so in rare cases one too
  many.
- **No tracing yet.** Metrics show that something is slow, but not where in a single request. The
  `request_id` in the logs helps a little.

## Tests

Run the tests with `pytest` (after `pip install -r requirements-dev.txt`). The search and sweeper tests use a separate `docuvault_test` database, and
are skipped if Postgres isn't running (`pytest -m "not postgres"` leaves them out).

## Continuous integration

GitHub runs `.github/workflows/ci.yml` for every pull request and every push to `main`:

| Job | What it checks |
| --- | --- |
| Backend | Lint (only real mistakes), the migrations, and all tests, with coverage |
| Frontend | Lint, types, tests and build |
| Docker | Builds both images, and runs the smoke test |
| Security | Known vulnerabilities in packages and images, and secrets in the git history |

In CI, no test may be skipped: without Postgres or Tesseract, the tests fail instead.

**The smoke test** starts `docker-compose.stack.yml` with an empty database. Through nginx, it
registers a user, logs in, uploads a text file, waits until it's processed, searches for a word in
it, and downloads it again. So it proves that the containers work together: migrations, API, worker,
Postgres, Redis and storage. It doesn't open a browser.

### Running the checks yourself

```powershell
ruff check .                                          # backend
pytest --cov=app
alembic check                                         # needs an up-to-date database
pip install pip-audit; pip-audit -r requirements.txt --no-deps --disable-pip

cd frontend                                           # frontend
npm run lint; npm run typecheck; npm test; npm run build
npm audit --omit=dev --audit-level=high
```

To make the tests fail instead of skip, set `$env:CI = "true"` first. The smoke test needs Linux or
WSL, with Docker, curl, jq and openssl:

```bash
bash scripts/ci_stack_env.sh     # creates .env, unless there is one
docker compose -f docker-compose.stack.yml up -d --build
bash scripts/ci_smoke_test.sh
```

| Script | What it does |
| --- | --- |
| `scripts/ci_stack_env.sh` | Copies `.env.example` to `.env`, with new random secrets |
| `scripts/ci_smoke_test.sh` | Waits for the stack, and tests it |
| `scripts/ci_pip_audit.sh` | Runs pip-audit, without the vulnerabilities in `.pip-audit-ignore` |
| `scripts/ci_test_report.py` | Shows the test results on GitHub, and fails if tests were skipped |

If gitleaks reports a secret that was never real, add it to `.gitleaks.toml`. A real one has to be
replaced, because it stays in the git history.

### Dependency updates

Every week, Dependabot opens pull requests for new versions of Python and npm packages, Docker images
and GitHub actions. Small updates (minor and patch) are grouped; each major one gets its own. Merge
them when CI passes, but read the release notes of major ones first. Actions are pinned to commits,
which Dependabot updates too.

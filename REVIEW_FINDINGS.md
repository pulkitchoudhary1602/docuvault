# Review findings

Read-only review of the backend, frontend, migrations, tests and docs.

"Reproduced" means the problem was triggered by running the code. All other findings come from reading it.

| Severity | Findings |
| --- | --- |
| Critical | 0 |
| High | 4 |
| Medium | 10 |
| Low | 18 |

## Critical

None.

## High

### H1. Anyone can send request bodies of unlimited size

**Fixed:** a middleware refuses large bodies with 413 before they are read, and counts the bytes while reading.

- **Location:** `app/main.py:22` (no `max_body_size`), `app/services/documents.py:82` (the only size check)
- **Problem:** FastAPI reads the whole body before it runs dependencies. So login, rate limits and `MAX_UPLOAD_MB` are only checked after the upload has been received. Reproduced: an upload of 60 MB without a token was written to a temporary file in full, and only then answered with 401. A 30 MB JSON body to `/auth/register` was read into memory.
- **Impact:** An anonymous client can fill the disk or the memory of the API server.
- **Fix:** Pass `max_body_size` to `FastAPI(...)`, for example 64 KB, and a larger one (`MAX_UPLOAD_MB` plus 1 MB) to the upload route. Also limit it in the reverse proxy.

### H2. A tiny DOCX file can block or crash the worker

**Fixed:** DOCX files are checked before they are opened, and text extraction has size limits and a deadline (in the same process, not a subprocess).

- **Location:** `app/services/extraction.py`, `extract_docx` and `extract_pdf`; `app/tasks/documents.py:116`
- **Problem:** The unzipped size and the number of paragraphs of a DOCX file are not limited. Celery's time limits don't work with `--pool=solo`. Reproduced with files of empty paragraphs:

  | File size | Paragraphs | Result |
  | --- | --- | --- |
  | 37 KB | 200,000 | 8 s |
  | 44 KB | 1,000,000 | 41 s, 329 MB |
  | 69 KB | 4,000,000 | Stopped after 90 s, not finished, 982 MB |

  A file of 20 MB can be hundreds of times worse. PDF text extraction has no time limit on solo either.
- **Impact:** Any registered user can stop all document processing, webhooks and sweepers. If the worker runs out of memory, the sweeper queues the document up to 3 more times.
- **Fix:** Before opening the file, add up `ZipInfo.file_size` and reject more than, say, 100 MB. Stop reading at `MAX_EXTRACTED_PAGES`. Run the extraction in a subprocess with time and memory limits.

### H3. One slow webhook receiver can block the worker

**Fixed:** each attempt has a deadline of 10 s. Webhooks still share a queue with documents (see README).

- **Location:** `app/tasks/webhooks.py:138-182`
- **Problem:** The httpx timeout applies to each single read, not to the whole request. A server that sends one header byte now and then keeps the request open. Reproduced: with a timeout of 2 s, `send()` was still blocked after 15 s. After `CLAIM_SECONDS` (60), the delivery may also be sent a second time. All tasks share one queue.
- **Impact:** Any registered user can stop all background work on a solo worker. A prefork worker loses one process for up to 120 s per attempt.
- **Fix:** Add a deadline for the whole request that is shorter than `CLAIM_SECONDS`. Use a separate queue and worker for webhooks.

### H4. Docker Compose opens Redis without a password, Postgres and storage to the network

**Fixed:** all ports are bound to 127.0.0.1, and Redis requires `REDIS_PASSWORD`.

- **Location:** `docker-compose.yml:10`, `:28-29`, `:43`
- **Problem:** The ports have no `127.0.0.1:` prefix, so Docker publishes them on all interfaces. `docker-compose.observability.yml` does have it.
- **Impact:** Unless a firewall blocks it, anyone on the same network can read cached search results from Redis, add tasks, send fake notifications, reset rate limits or delete everything in it. Postgres and storage are protected only by their passwords.
- **Fix:** Write `"127.0.0.1:6380:6379"` and so on. Give Redis a password (`--requirepass`).

## Medium

### M1. Production validation accepts unsafe settings

**Fixed:** production refuses all of these, with one placeholder list and minimum lengths for all secrets.

- **Location:** `app/core/config.py:164-190`
- **Problem:** These pass with `APP_ENV=production`: `WEBHOOK_ALLOW_PRIVATE_NETWORKS=true`, `RATE_LIMIT_ENABLED=false`, a `METRICS_TOKEN` of one character or a placeholder, an empty `POSTGRES_PASSWORD` or `S3_SECRET_KEY`, and any `S3_ACCESS_KEY` and `ALGORITHM`. Placeholders are only recognized for the passwords if they start with `changeme`.
- **Impact:** A development `.env` used in production can turn off all SSRF protection or all rate limits.
- **Fix:** Reject these values, and use `PLACEHOLDERS` and a minimum length for all secrets. Restrict `ALGORITHM` to HS256, HS384 and HS512.

### M2. A long queue makes the sweeper fail documents that are fine

**Fixed:** added `started_at`, which the task sets when it claims the document. Waiting documents are only queued again after `DOCUMENT_QUEUE_WAIT_SECONDS`.

- **Location:** `app/tasks/sweepers.py:131-158`, `app/tasks/documents.py:102`
- **Problem:** Waiting in the queue counts as being stuck. After 15 minutes a waiting document is queued again (up to 3 times). Once it is an hour old, it becomes "processing timed out". `extract_and_save` only skips `ready` documents, so each duplicate of a *failed* document does all the work again.
- **Impact:** A large upload makes the queue even longer and shows false failures. Some of these turn to "ready" later.
- **Fix:** Add a `started_at` column, and only treat started documents as stuck. Skip documents that aren't `processing`.

### M3. An upload while Redis is down fails for good

**Fixed:** the document stays `processing`, and the sweeper queues it. Added `POST /documents/{id}/reprocess`.

- **Location:** `app/services/documents.py:112-127`
- **Problem:** If the task can't be queued, the document is marked `failed`, although the sweeper would recover it if it stayed `processing`. There's no endpoint to process it again. If queueing worked but still raised an error, this can also overwrite `ready`. No event is sent.
- **Impact:** A short Redis outage forces users to delete their files and upload them again.
- **Fix:** Leave the document as `processing` and only log the error.

### M4. Slow storage can make the whole API unavailable

**Fixed:** short storage timeouts, 503 for storage errors, no transaction during storage calls, and a `statement_timeout`.

- **Location:** `app/services/storage.py:23-33`, `app/services/documents.py:87` and `:217`, `app/db/session.py:8-16`
- **Problem:** The S3 client uses boto3's defaults (60 s timeouts and several attempts). Meanwhile the request keeps a database connection, and a delete also keeps the row lock. Errors become a generic 500. Postgres has no `statement_timeout` (checked: 0).
- **Impact:** A few hanging uploads or deletes use up the connection pool, so requests that don't need storage fail too.
- **Fix:** Set short timeouts and 2 attempts. End the transaction before calling storage. Return 503 for storage errors. Set a `statement_timeout`.

### M5. Sharing reveals who has an account, and can be used for spam

**Fixed:** sharing has a rate limit per user, and sharing again without a change does nothing.

- **Location:** `app/services/shares.py:78-80` and `:121`; `POST /documents/{id}/shares`
- **Problem:** An unknown email gives a 404, and there's no rate limit. Sharing again with the same permission sends another event and webhook every time.
- **Impact:** A user can test any number of emails, and flood another user with notifications.
- **Fix:** Add a rate limit per user. Only send the event if something changed.

### M6. Webhook tests and redeliveries are not limited

**Fixed:** both have a rate limit, the offset is capped, and a sweeper deletes old deliveries.

- **Location:** `app/api/webhooks.py:119` and `:148`
- **Problem:** Neither endpoint has a rate limit. Rows in `webhook_deliveries` are never deleted.
- **Impact:** A user can make DocuVault flood any public HTTPS server, and fill the queue and the database.
- **Fix:** Add rate limits. Delete old deliveries in a sweeper, like audit events.

### M7. Login attempts are only limited per IP address

**Fixed:** failed logins are also counted per account, by a hash of the email.

- **Location:** `app/api/auth.py`, `login`
- **Problem:** There's no limit per account.
- **Impact:** Someone with many IP addresses can keep guessing one password. People who share an IP address can lock each other out.
- **Fix:** Also count failed logins per email (hashed).

### M8. The documented production worker shows no metrics

**Fixed:** with `PROMETHEUS_MULTIPROC_DIR`, the metrics of a prefork worker are added up. `docker-compose.stack.yml` uses it.

- **Location:** `README.md:603` and `:906`
- **Problem:** "Running in production" starts the worker with the default prefork pool. "Observability" says its metrics only work with `--pool=solo`. But solo turns off the time limits (H2, H3).
- **Impact:** In production, the worker's dashboard panels stay at 0.
- **Fix:** Use prefork with the multiprocess mode of `prometheus_client`.

### M9. Dependencies have no versions

**Fixed:** all versions are pinned, and test packages are in `requirements-dev.txt`.

- **Location:** `requirements.txt`, `docker-compose.yml:21`
- **Problem:** No Python package is pinned, and RustFS uses `latest`. Test packages (`pytest`, `fakeredis`, `fpdf2`) are installed in production.
- **Impact:** Each install can give different versions and break without any change in the code.
- **Fix:** Pin versions with a lock file, and move test packages to `requirements-dev.txt`.

### M10. Queries that run all the time have no index

**Fixed:** added in the migration `f2b86d05ce14`.

- **Location:** `app/models`, `alembic/versions`
- **Problem:** Checked in a freshly migrated database. Missing:
  - `documents(status, updated_at)`: sweeper, and the `documents_in_status` metric
  - `webhook_deliveries(status, next_attempt_at)`: sweeper
  - `documents(owner_id, created_at)`: the document list; now only `owner_id`
  - `audit_events(actor_user_id)`: searched when a user is deleted (`SET NULL`)

  Not needed, because another index starts with the same column: the single-column indexes on `document_pages.document_id`, `document_shares.document_id` and `webhook_deliveries.endpoint_id`.
- **Impact:** The sweepers scan whole tables every time they run.
- **Fix:** One migration. Partial indexes (`WHERE status = 'processing'`, `WHERE status = 'pending'`) are enough for the sweepers.

## Low

### L1. Some invalid input gives a 500

**Fixed:** such text and offsets above 100000 give a 422.

- **Location:** `app/api/auth.py` (login, register), `app/api/documents.py:58` (`Offset`), `app/api/webhooks.py:137`
- **Problem:** Reproduced: a NUL character in the login username, a lone surrogate (`\ud800`) in the registration password, and `offset=99999999999999999999` for `/documents`, `/documents/shared-with-me` and `/activity`. The webhook delivery list has the same unlimited offset.
- **Impact:** Noise in the logs and error alerts. No data is exposed.
- **Fix:** Limit `offset` (search already does), and validate these strings.

### L2. Permanent errors are treated as temporary

**Fixed:** neither is retried, and each has its own message.

- **Location:** `app/tasks/documents.py:30-38`
- **Problem:** Reproduced: a page with more than 1 MB of different words makes Postgres raise "string is too long for tsvector", an `OperationalError`. It's retried 3 times and then shown as "Storage or database unavailable". A missing file or denied access in storage (`ClientError`) is also retried.
- **Impact:** Wasted work and a misleading message.
- **Fix:** Treat `ProgramLimitExceeded` and 4xx storage errors as permanent.

### L3. The SSRF check has small gaps

- **Location:** `app/services/webhooks.py:102-127`
- **Problem:** Reproduced: `is_public` accepts the old site-local range `fec0::/10` and `192.88.99.0/24`. Any port is allowed. DNS lookups have no timeout.
- **Impact:** Only matters in networks that still use these ranges.
- **Fix:** Also reject `is_site_local` and `192.88.99.0/24`. Consider allowing only ports 443 and 8443.

### L4. WebSockets outlive their token

- **Location:** `app/api/ws.py:55-96`
- **Problem:** The token and the user are only checked when connecting. The number of connections that haven't logged in is not limited, and messages can be 16 MB (uvicorn's default).
- **Impact:** A stolen token keeps receiving events after it has expired. Many open sockets use memory.
- **Fix:** Close the socket when the token expires. Set `--ws-max-size` and a limit per IP address.

### L5. Long documents are cut off silently

- **Location:** `app/services/extraction.py`, `extract_pdf` and `split_text`
- **Problem:** Text after `MAX_EXTRACTED_PAGES` is dropped. `ocr_truncated` only covers OCR.
- **Impact:** Search misses text, and nobody is told.
- **Fix:** Add a general `truncated` flag and show it.

### L6. File contents are not checked on upload

**Fixed:** uploads that don't start like a PDF or DOCX file give a 415.

- **Location:** `app/services/documents.py:59-66`
- **Problem:** Only the extension and the type sent by the client are compared.
- **Impact:** Small, because downloads are sent as attachments. Wrong files only fail later.
- **Fix:** Check for `%PDF-` and the ZIP signature.

### L7. Redelivering during an attempt can mix up results

- **Location:** `app/services/webhook_endpoints.py:147-149`, `app/tasks/webhooks.py:210`
- **Problem:** Redeliver sets `attempt_count` to 0. The new first attempt then has the same number as a first attempt that is still running.
- **Impact:** The old attempt's result can be saved for the new one.
- **Fix:** Use a random id per attempt instead of the number.

### L8. Files can be left behind in storage

- **Location:** `app/services/documents.py:87-106`
- **Problem:** If the process dies between the upload and the commit, the file has no row. If `storage.delete` fails in the error handler, it hides the original error.
- **Impact:** Storage that is never freed.
- **Fix:** A periodic cleanup, and a `try` around the delete.

### L9. Validation errors repeat the password

**Fixed:** 422 responses no longer contain the values.

- **Location:** FastAPI's default 422 response
- **Problem:** Reproduced: registering with a password that is too short returns it in `input`.
- **Impact:** It only goes back to the sender, but tools that record responses would store it.
- **Fix:** A handler that removes `input`.

### L10. Production exposes more than it needs to

**Fixed:** the pages are off in production, and the readiness result is cached. The headers are left to the reverse proxy.

- **Location:** `app/main.py:22` and `:36`, `app/core/middleware.py`, `app/api/health.py`
- **Problem:** `/docs`, `/redoc`, `/openapi.json` and `/demo` are public. `/health/ready` is public and checks several services on each call. There's no HSTS or CSP header.
- **Impact:** Information for attackers, and a cheap way to create load.
- **Fix:** Turn these pages off in production, cache the readiness result for a few seconds, and set the headers in the reverse proxy.

### L11. Anonymous downloads fill the audit log

- **Location:** `app/api/links.py`, public download
- **Problem:** Each adds a row, up to 60 per minute and IP address.
- **Impact:** Someone with a link can grow the table and bury the owner's other events.
- **Fix:** Count repeated downloads in one row.

### L12. Download URLs use the internal storage address

**Fixed:** download URLs are signed for `S3_PUBLIC_ENDPOINT_URL`.

- **Location:** `app/services/storage.py:25`
- **Problem:** Presigned URLs contain `S3_ENDPOINT_URL`.
- **Impact:** If that is an internal hostname in production, browsers can't download anything.
- **Fix:** Add `S3_PUBLIC_ENDPOINT_URL` for signing.

### L13. README doesn't match the code in places

**Fixed:** updated.

- **Location:** `README.md`
- **Problem:**
  - Line 331: `document.processed` also records `method`, `ocr_pages` and `truncated`.
  - Lines 72-77: the Activity and public link screens are missing.
  - Line 79: "every 3 seconds" is only true without live updates.
  - Lines 607-612: the OCR timeout rule is missing.
  - Not mentioned: `APP_NAME`, `POSTGRES_USER`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `WEBHOOK_TIMEOUT_SECONDS`, `WEBHOOK_MAX_ATTEMPTS`, `WEBHOOK_RETRY_DELAYS_SECONDS`, `WEBHOOK_DISABLE_AFTER_FAILURES`, `WEBHOOK_MAX_ENDPOINTS_PER_USER`, `WEBHOOK_SIGNATURE_TOLERANCE_SECONDS`.
- **Impact:** Readers are misled.
- **Fix:** Update these places.

### L14. Dead and duplicated code

**Fixed:** removed in the backend. `getDocument` in the frontend is unchanged.

- **Location:** `app/api/deps.py:37` (`require_admin`), `frontend/src/api/documents.ts:21` (`getDocument`), `app/api/webhooks.py` and `app/api/documents.py` (both define `CurrentUser` and `Db`)
- **Problem:** The first two are unused in the application, and the aliases are duplicated.
- **Impact:** Small. `require_admin` suggests a feature that doesn't exist.
- **Fix:** Delete the unused code, and move the aliases to `app/api/deps.py`.

### L15. Gaps in the tests

**Fixed:** CI runs all tests and fails if any are skipped, and the missing tests were added. Still open: comparing check constraints and server defaults.

- **Location:** `tests/`
- **Problem:**
  - `tests/conftest.py:156`: without Postgres, its tests are skipped instead of failing. The same goes for real Tesseract tests.
  - Not tested: body size (H1), DOCX bombs (H2), slow receivers (H3), long queues (M2), invalid input (L1).
  - `tests/test_operations.py:452` sleeps for 0.5 s of real time.
  - The model and migration comparison doesn't cover check constraints and server defaults.
  - There's no CI configuration.
- **Impact:** A green run can mean that a lot wasn't tested.
- **Fix:** Fail on skips in CI, and add these tests along with the fixes.

### L16. Small accessibility and robustness gaps in the frontend

- **Location:** `frontend/src`, `frontend/index.html`
- **Problem:** There's no error boundary, so an error while rendering leaves a blank page. The page title never changes. There's no skip link. Error messages disappear after 5 s and are announced politely. `Tabs` has fixed ids.
- **Impact:** Harder to use with a screen reader, and no way to recover from a crash.
- **Fix:** Add an error boundary, titles and a skip link. Keep errors until dismissed, with `role="alert"`. Use `useId`.

### L17. OCR results are not shown

- **Location:** `frontend/src/api/types.ts`
- **Problem:** The API's `ocr_used` and `ocr_truncated` are missing in the frontend.
- **Impact:** Users don't know that text may contain mistakes or be incomplete.
- **Fix:** Show a note on the document.

### L18. The license of PyMuPDF

- **Location:** `requirements.txt` (`pymupdf`)
- **Problem:** It's licensed under the AGPL, or a paid license.
- **Impact:** Running a closed-source service with it needs the paid one.
- **Fix:** Decide whether that's acceptable, or use `pypdfium2`.

## Endpoints

"View", "edit" and "owner" are levels of access to the document, and each includes the ones before it. Without access the answer is 404, and with too little access 403. All rows match the code.

| Method | Path | Login | Who |
| --- | --- | --- | --- |
| GET | `/health`, `/health/ready` | No | Anyone |
| GET | `/metrics` | `METRICS_TOKEN`, if set | Required in production |
| GET | `/demo`, `/docs`, `/redoc`, `/openapi.json` | No | Anyone (L10) |
| POST | `/auth/register`, `/auth/login` | No | Anyone, 10 per minute and IP |
| GET | `/auth/me` | Yes | The user |
| POST, GET | `/documents` | Yes | The user's own |
| GET | `/documents/shared-with-me` | Yes | The user's own |
| GET | `/documents/{id}`, `/documents/{id}/download` | Yes | View |
| PATCH | `/documents/{id}` | Yes | Edit |
| DELETE | `/documents/{id}` | Yes | Owner |
| POST, GET | `/documents/{id}/shares` | Yes | Owner (M5) |
| DELETE | `/documents/{id}/shares/{user_id}` | Yes | Owner, or the user the share is for |
| GET, PUT, DELETE | `/documents/{id}/link` | Yes | Owner |
| POST | `/documents/{id}/link/regenerate` | Yes | Owner |
| GET | `/activity`, `/documents/{id}/activity` | Yes | Owner; everyone else gets 404. Own check instead of the shared helper, on purpose |
| GET | `/search` | Yes | Own and shared documents |
| All | `/webhooks` and everything below | Yes | Owner of the webhook, else 404 (M6) |
| GET | `/public/links/{token}`, `/public/links/{token}/download` | No | Anyone with the link, 60 per minute and IP |
| WebSocket | `/ws/notifications` | Token in the first message | The user's own events (L4) |

## Checked, no issue

- **Access control:** no IDOR or missing owner check; 404 and 403 don't reveal documents
- **Tokens:** JWT algorithm and required claims are fixed when decoding
- **Secrets:** `.env` is not among the tracked files. Not checked: the git history, and the contents of `.env`
- **Logging:** tokens, passwords and links are kept out of logs, audit details and metric labels
- **SQL:** everything is parameterized; LIKE and tsquery input is escaped
- **Webhooks:** redirects are off, the connection uses the checked IP address, and proxies are ignored
- **Files:** no path traversal; decompression limits for PDF streams; pixel limits for OCR
- **XSS:** no `innerHTML`, `dangerouslySetInnerHTML` or `window.open`; links are checked for http(s)
- **Consistency:** audit events are in the same transaction; search cache invalidation, races between shares or links, and sweeper leases are handled
- **Redis failures:** short timeouts and a circuit breaker; rate limits for login fall back to memory
- **Errors:** no stack traces reach the client
- **Migrations:** empty to head, one step down and up, all the way down and up, and `alembic check` (no drift), in `docuvault_review`, which has been dropped. Foreign keys cascade as intended
- **Settings:** all are in `.env.example` with the same default, except `DEBUG` (true there, for development)
- **Frontend:** the token is in sessionStorage; 401 handling is correct; the public page never sends the Authorization header; 274 tests pass without console errors; type check and linter are clean; `npm audit` finds nothing in production packages
- **Tests:** the latest full backend run, before this review, had 774 passed and 0 skipped; no xfail; no order dependence found by reading
- **Leftovers:** no TODO, FIXME or debug prints

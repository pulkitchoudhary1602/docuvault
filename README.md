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

Run the tests with `pytest`.

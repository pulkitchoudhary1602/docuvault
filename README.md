# DocuVault

A document storage platform with content search.

## Getting started

Requires Python 3.11+ and Docker Desktop. In PowerShell, from this folder:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env     # then edit .env and change the password

docker compose up -d                        # start Postgres on port 5433
uvicorn app.main:app --reload --port 8001   # start the API on port 8001
```

Check http://localhost:8001/health, or browse the API docs at http://localhost:8001/docs.

Run the tests with `pytest`.

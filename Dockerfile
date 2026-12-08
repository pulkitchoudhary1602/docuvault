# One image for the API, the worker, beat and the migrations. docker-compose.stack.yml sets the
# command of each.

# --- Install the Python packages ---
FROM python:3.13.5-slim-bookworm AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
COPY requirements.txt .
RUN /opt/venv/bin/pip install -r requirements.txt

# --- The image itself ---
FROM python:3.13.5-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --user-group --no-create-home app

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TESSERACT_CMD=/usr/bin/tesseract

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
COPY alembic.ini .
COPY alembic alembic
COPY app app

USER app
EXPOSE 8000

# For the API. The other services have their own in docker-compose.stack.yml.
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

# --forwarded-allow-ips: believe what the web container says about the client's IP address.
# Nothing else may be able to reach this port.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "10"]

"""OCR tests. Most replace Tesseract; the last ones need the real program."""

import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone

import pymupdf
import pytesseract
import pytest
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.core.config import (
    InsecureSettingsError,
    Settings,
    settings,
    validate_production_settings,
)
from app.core.security import create_access_token
from app.models import AuditEvent, Document, DocumentPage, User
from app.services import ocr, ocr_image
from app.services.extraction import DOCX, PDF, TXT, ExtractionError, extract
from app.tasks import documents as tasks
from app.tasks import sweepers
from app.tasks.documents import process_document
from tests.requirements import skip_or_fail
from tests.test_extraction import make_docx, make_pdf, new_docx

LONG_TEXT = "This page has more than enough text."
NO_TEXT = (
    "Couldn't read any text. If this is a scan or photo, try a clearer, straighter, "
    "higher-resolution image."
)


def make_scan(*pages, size=(595, 842)):
    """Make a PDF. Each page is a text that becomes an image, or ("text", some text)."""
    pdf = pymupdf.open()
    for content in pages:
        page = pdf.new_page(width=size[0], height=size[1])
        if isinstance(content, tuple):
            page.insert_text((72, 100), content[1], fontsize=12)
        elif content:
            with pymupdf.open() as source:
                drawn = source.new_page(width=size[0], height=size[1])
                drawn.insert_text((72, 100), content, fontsize=24)
                page.insert_image(page.rect, pixmap=drawn.get_pixmap(dpi=150))
    return pdf.tobytes()


class FakeTesseract:
    """Replaces pytesseract.image_to_string(). An answer may be an exception."""

    def __init__(self):
        self.answers = []  # in order; after the last one, "ocr text N"
        self.calls = []
        self.after_call = lambda: None

    def __call__(self, image, lang, timeout):
        self.calls.append((image, lang, timeout))
        self.after_call()
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return f"ocr text {len(self.calls)}\n\x0c"


@pytest.fixture(autouse=True)
def enable_ocr(monkeypatch):
    monkeypatch.setattr(settings, "OCR_ENABLED", True)
    monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract")
    ocr.logged_causes.clear()


@pytest.fixture
def tesseract(monkeypatch):
    """Without preprocessing. test_ocr_photos.py tests that."""
    monkeypatch.setattr(settings, "OCR_PREPROCESS", False)
    fake = FakeTesseract()
    monkeypatch.setattr(pytesseract, "image_to_string", fake)
    return fake


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(ocr, "time", clock)
    return clock


@pytest.fixture
def services(monkeypatch, db_sessionmaker, storage, redis_client, bus):
    for module in (tasks, sweepers):
        monkeypatch.setattr(module, "SessionLocal", db_sessionmaker)
    monkeypatch.setattr(tasks, "get_storage", lambda: storage)
    monkeypatch.setattr(tasks, "get_redis", lambda: redis_client)
    monkeypatch.setattr(tasks, "get_event_bus", lambda: bus)


@pytest.fixture
def add(services, db_sessionmaker, storage):
    """Add a document that waits for processing."""

    def add(data, **values):
        id = uuid.uuid4()
        storage.files[str(id)] = data
        with db_sessionmaker.begin() as db:
            db.add(
                Document(
                    id=id,
                    owner=User(email=f"{id}@example.com", password_hash="x"),
                    filename="scan.pdf",
                    content_type=PDF,
                    size_bytes=len(data),
                    storage_key=str(id),
                    **values,
                )
            )
        return id

    return add


@pytest.fixture
def load(db_sessionmaker):
    """Returns the document, its pages and its last audit event."""

    def load(id):
        with db_sessionmaker() as db:
            pages = db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == id)
                .order_by(DocumentPage.page_number)
            )
            pages = [(page.page_number, page.content, page.source) for page in pages]
            event = db.scalars(
                select(AuditEvent)
                .where(AuditEvent.document_id == id)
                .order_by(AuditEvent.created_at.desc())
            ).first()
            return db.get(Document, id), pages, event

    return load


def results(extraction):
    return [(page.text, page.source) for page in extraction.pages]


def extract_error(data):
    with pytest.raises(ExtractionError) as error:
        extract(data, PDF)
    return str(error.value)


# --- Which pages are read with OCR ---


def test_text_pages_are_not_read(tesseract):
    extraction = extract(make_pdf(LONG_TEXT, LONG_TEXT), PDF)

    assert results(extraction) == [(LONG_TEXT, "text")] * 2
    assert (extraction.method, extraction.ocr_pages) == ("text", 0)
    assert not extraction.ocr_truncated
    assert tesseract.calls == []


def test_only_scanned_pages_are_read(tesseract):
    extraction = extract(make_scan("a", ("text", LONG_TEXT), "b"), PDF)

    assert results(extraction) == [
        ("ocr text 1", "ocr"), (LONG_TEXT, "text"), ("ocr text 2", "ocr"),
    ]
    assert (extraction.method, extraction.ocr_pages) == ("mixed", 2)


@pytest.mark.parametrize(("length", "source"), [(19, "ocr"), (20, "text")])
def test_shortest_text(tesseract, length, source):
    [page] = extract(make_pdf("x" * length), PDF).pages

    assert page.source == source


def test_blank_pages_are_skipped(tesseract):
    assert results(extract(make_scan("a", ""), PDF)) == [("ocr text 1", "ocr"), ("", "text")]
    assert len(tesseract.calls) == 1


def test_short_text_is_kept_if_ocr_finds_nothing(tesseract):
    tesseract.answers = [" \n\x0c"]

    extraction = extract(make_pdf("Page 1"), PDF)

    assert results(extraction) == [("Page 1", "text")]
    assert (extraction.method, extraction.ocr_pages) == ("text", 0)


def test_other_file_types_are_not_read(tesseract):
    document = new_docx()
    document.add_paragraph("short")

    assert extract(make_docx(document), DOCX).method == "text"
    assert extract(b"short", TXT).method == "text"
    assert tesseract.calls == []


def test_disabled(tesseract, monkeypatch):
    monkeypatch.setattr(settings, "OCR_ENABLED", False)

    assert extract_error(make_scan("a")) == NO_TEXT
    assert results(extract(make_pdf("short", ""), PDF)) == [("short", "text"), ("", "text")]
    assert tesseract.calls == []


def test_ocr_finds_nothing(tesseract):
    tesseract.answers = ["", " \n\x0c"]

    assert extract_error(make_scan("a", "b")) == NO_TEXT


@pytest.mark.parametrize(("limit", "truncated"), [(2, True), (3, False)])
def test_too_many_pages(tesseract, monkeypatch, limit, truncated):
    monkeypatch.setattr(settings, "OCR_MAX_PAGES", limit)

    extraction = extract(make_scan("a", ("text", LONG_TEXT), "b", "c"), PDF)

    assert extraction.ocr_truncated == truncated
    assert extraction.ocr_pages == limit
    assert len(extraction.pages) == 4
    assert len(tesseract.calls) == limit


def test_ocr_text_is_cleaned(tesseract):
    tesseract.answers = ["a\x00b\ud800c"]

    assert results(extract(make_scan("a"), PDF)) == [("abc", "ocr")]


# --- Limits and problems ---


def test_how_tesseract_is_called(tesseract, monkeypatch):
    monkeypatch.setattr(settings, "TESSERACT_CMD", "C:/x/tesseract.exe")
    monkeypatch.setattr(settings, "OCR_LANGUAGES", "eng+deu")

    extract(make_scan("a"), PDF)

    [(image, lang, timeout)] = tesseract.calls
    assert image.mode == "L"
    assert image.width == pytest.approx(595 / 72 * 200, abs=2)
    assert (lang, timeout) == ("eng+deu", 60)
    assert pytesseract.pytesseract.tesseract_cmd == "C:/x/tesseract.exe"


@pytest.mark.parametrize("size", [(2000, 2000), (14000, 200)])
def test_rendered_size_is_limited(tesseract, monkeypatch, size):
    monkeypatch.setattr(ocr_image, "MAX_PIXELS", 1_000_000)
    monkeypatch.setattr(ocr_image, "MAX_SIDE", 2000)

    extract(make_scan(("text", "x"), size=size), PDF)

    [(image, *_)] = tesseract.calls
    # Rounding up may add one pixel to each side.
    assert (image.width - 1) * (image.height - 1) <= 1_000_000
    assert image.width <= 2001


def test_huge_image_in_page(tesseract, monkeypatch):
    monkeypatch.setattr(ocr, "MAX_IMAGE_PIXELS", 1000)

    assert "too large" in extract_error(make_scan("a"))
    assert tesseract.calls == []


def test_page_timeout(tesseract):
    tesseract.answers = ["fine", RuntimeError("Tesseract process timeout")]

    assert extract_error(make_scan("a", "b")) == "OCR took too long on page 2"


def test_total_timeout_between_pages(tesseract, clock):
    def wait():
        clock.now += 130

    tesseract.after_call = wait

    assert extract_error(make_scan("a", "b", "c")) == "OCR took longer than 240 seconds"
    # The second page only gets the time that's left, if that is less.
    assert [call[2] for call in tesseract.calls] == [60, 60]


def test_total_timeout_during_a_page(tesseract, clock):
    def wait():
        clock.now += 200 if len(tesseract.calls) == 1 else 40

    tesseract.after_call = wait
    tesseract.answers = ["fine", RuntimeError("Tesseract process timeout")]

    assert extract_error(make_scan("a", "b")) == "OCR took longer than 240 seconds"
    assert [call[2] for call in tesseract.calls] == [60, 40]


NOT_AVAILABLE = [
    pytesseract.TesseractNotFoundError(),
    PermissionError("access denied"),
    pytesseract.TesseractError(1, "Error opening data file tessdata/xyz.traineddata"),
]


@pytest.mark.parametrize("error", NOT_AVAILABLE, ids=lambda error: type(error).__name__)
def test_not_available(tesseract, caplog, error):
    tesseract.answers = [error, error]

    for _ in range(2):
        assert extract_error(make_scan("a")) == "OCR is not available on this server"

    [record] = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert str(error) in record.getMessage()


def test_tesseract_fails(tesseract):
    tesseract.answers = [pytesseract.TesseractError(1, "bad image")]

    assert extract_error(make_scan("a")) == "OCR failed on page 1"


def test_missing_program_really(monkeypatch):
    monkeypatch.setattr(settings, "TESSERACT_CMD", "no-such-program-5a1b")

    assert extract_error(make_scan("a")) == "OCR is not available on this server"


# --- Processing a document ---


@pytest.mark.parametrize(
    ("pages", "sources", "method"),
    [
        (["a", "", "b"], [(1, "ocr"), (3, "ocr")], "ocr"),
        (["a", ("text", LONG_TEXT)], [(1, "ocr"), (2, "text")], "mixed"),
        ([("text", LONG_TEXT)], [(1, "text")], "text"),
    ],
)
def test_processing(tesseract, add, load, pages, sources, method):
    id = add(make_scan(*pages))

    process_document(str(id))

    document, saved, event = load(id)
    ocr_pages = sum(source == "ocr" for _, source in sources)
    assert document.status == "ready"
    assert document.ocr_used == (ocr_pages > 0)
    assert document.ocr_truncated is False
    assert [(number, source) for number, _, source in saved] == sources
    assert event.action == "document.processed"
    assert event.details == {
        "page_count": len(pages),
        "method": method,
        "ocr_pages": ocr_pages,
        "truncated": False,
    }


def test_processing_truncated(tesseract, add, load, monkeypatch):
    monkeypatch.setattr(settings, "OCR_MAX_PAGES", 1)
    id = add(make_scan("a", "b"))

    process_document(str(id))

    document, pages, event = load(id)
    assert document.ocr_used and document.ocr_truncated
    assert document.page_count == 2
    assert pages == [(1, "ocr text 1", "ocr")]
    assert event.details["truncated"] is True


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RuntimeError("Tesseract process timeout"), "OCR took too long on page 2"),
        (pytesseract.TesseractNotFoundError(), "OCR is not available on this server"),
        # A subclass of OSError that would be retried if it came from storage
        (TimeoutError(), "OCR is not available on this server"),
    ],
)
def test_processing_fails_without_retry(tesseract, add, load, monkeypatch, error, reason):
    def retry(**kwargs):
        pytest.fail("must not retry")

    monkeypatch.setattr(process_document, "retry", retry)
    tesseract.answers = ["fine", error]
    id = add(make_scan("a", "b"))

    process_document(str(id))

    document, pages, event = load(id)
    assert (document.status, document.error_message) == ("failed", reason)
    assert pages == []
    assert event.action == "document.failed"

    process_document(str(id))  # a duplicate of the task
    document, pages, _ = load(id)
    assert (document.status, pages) == ("failed", [])


def test_processing_past_the_deadline(tesseract, clock, add, load):
    def wait():
        clock.now += 241

    tesseract.after_call = wait
    id = add(make_scan("a", "b"))

    process_document(str(id))

    document, pages, _ = load(id)
    assert document.status == "failed"
    assert document.error_message == "OCR took longer than 240 seconds"
    assert pages == []


def test_api(client, tesseract, services, queued):
    client.post("/auth/register", json={"email": "a@example.com", "password": "password-1"})
    login = client.post(
        "/auth/login", data={"username": "a@example.com", "password": "password-1"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    files = {"file": ("scan.pdf", make_scan("a"), PDF)}
    body = client.post("/documents", headers=headers, files=files).json()
    assert body["ocr_used"] is body["ocr_truncated"] is False

    process_document(body["id"])

    [item] = client.get("/documents", headers=headers).json()["items"]
    one = client.get(f"/documents/{body['id']}", headers=headers).json()
    for found in (item, one):
        assert found["ocr_used"] is True
        assert found["ocr_truncated"] is False


# --- Settings ---


def make_settings(**values):
    return Settings(
        _env_file=None,
        **{"OCR_ENABLED": True, "DOCUMENT_STUCK_SECONDS": 900, **values},
    )


def test_total_timeout_must_be_below_stuck_seconds():
    make_settings(OCR_TOTAL_TIMEOUT_SECONDS=450)
    make_settings(OCR_TOTAL_TIMEOUT_SECONDS=451, OCR_ENABLED=False)
    with pytest.raises(ValidationError, match="OCR_TOTAL_TIMEOUT_SECONDS"):
        make_settings(OCR_TOTAL_TIMEOUT_SECONDS=451)


def test_production_validation():
    unsafe = make_settings(
        APP_ENV="production", SECRET_KEY="k9" * 20,
        POSTGRES_PASSWORD="a-strong-one", S3_SECRET_KEY="a-strong-one",
        METRICS_TOKEN="k9" * 12, REDIS_PASSWORD="k9" * 8,
    )
    validate_production_settings(unsafe)
    unsafe.OCR_TOTAL_TIMEOUT_SECONDS = 451

    with pytest.raises(InsecureSettingsError, match="OCR_TOTAL_TIMEOUT_SECONDS"):
        validate_production_settings(unsafe)


def test_default_settings_fit_together(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("OCR_", "DOCUMENT_")):
            monkeypatch.delenv(name)

    defaults = Settings(_env_file=None)

    assert defaults.OCR_ENABLED
    assert defaults.OCR_TOTAL_TIMEOUT_SECONDS == 240


@pytest.mark.parametrize("languages", ["", "-l", "eng --psm 1", "eng+", "../x"])
def test_invalid_languages(languages):
    with pytest.raises(ValidationError):
        make_settings(OCR_LANGUAGES=languages)


def test_celery_waits_for_ocr():
    extra = tasks.OCR_SECONDS
    assert process_document.soft_time_limit == settings.CELERY_TASK_SOFT_TIME_LIMIT + extra
    assert process_document.time_limit == settings.CELERY_TASK_TIME_LIMIT + extra


# --- With Postgres ---


class OnPostgres:
    # Replaces the SQLite fixture in conftest.py.
    @pytest.fixture
    def db_sessionmaker(self, postgres_engine):
        with postgres_engine.begin() as connection:
            connection.execute(text("TRUNCATE users CASCADE"))
        return sessionmaker(bind=postgres_engine)

    def search(self, client, db_sessionmaker, id, q):
        with db_sessionmaker() as db:
            token = create_access_token(db.get(Document, id).owner_id)
        response = client.get(
            "/search", params={"q": q}, headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200, response.text
        return response.json()["results"]


@pytest.mark.postgres
class TestSweeper(OnPostgres):
    def test_is_not_queued_again_during_ocr(
        self, tesseract, add, load, monkeypatch, db_sessionmaker
    ):
        queue = []
        monkeypatch.setattr(process_document, "delay", queue.append)
        # It waited in the queue for almost too long.
        waited = datetime.now(timezone.utc) - timedelta(
            seconds=settings.DOCUMENT_STUCK_SECONDS - 1
        )
        id = add(make_scan("a"), created_at=waited, updated_at=waited, started_at=None)

        def sweep():
            # Pretend that all of OCR's time has passed.
            with db_sessionmaker.begin() as db:
                db.get(Document, id).started_at -= timedelta(
                    seconds=settings.OCR_TOTAL_TIMEOUT_SECONDS
                )
            sweepers.sweep_stuck_documents()

        tesseract.after_call = sweep
        process_document(str(id))

        document, pages, _ = load(id)
        assert queue == []
        assert (document.status, document.requeue_count) == ("ready", 0)
        assert len(pages) == 1


@pytest.mark.postgres
class TestSearch(OnPostgres):
    def test_finds_text_from_ocr(self, client, tesseract, add, db_sessionmaker):
        tesseract.answers = ["The zeppelin landed safely."]
        id = add(make_scan(("text", LONG_TEXT), "a"))
        process_document(str(id))

        [result] = self.search(client, db_sessionmaker, id, "zeppelin")

        [hit] = result["hits"]
        assert hit["page_number"] == 2
        assert "<mark>zeppelin</mark>" in hit["snippet"]

    def test_source_is_checked(self, db_sessionmaker, tesseract, add):
        id = add(make_scan("a"))
        process_document(str(id))
        with db_sessionmaker() as db, pytest.raises(Exception, match="ck_document_pages_source"):
            db.execute(text("UPDATE document_pages SET source = 'magic'"))


# --- With the real Tesseract ---


def find_tesseract():
    for command in (settings.TESSERACT_CMD, r"C:\Program Files\Tesseract-OCR\tesseract.exe"):
        if shutil.which(command):
            return command
    return None


TESSERACT = find_tesseract()
real = pytest.mark.usefixtures("real_tesseract")


@pytest.fixture
def real_tesseract(monkeypatch):
    if TESSERACT is None:
        skip_or_fail("Tesseract is not installed")
    monkeypatch.setattr(settings, "TESSERACT_CMD", TESSERACT)


@real
def test_real_mixed_document(real_tesseract):
    extraction = extract(make_scan("Invoice for bicycles", ("text", LONG_TEXT)), PDF)

    assert results(extraction) == [("Invoice for bicycles", "ocr"), (LONG_TEXT, "text")]


@real
def test_real_timeout(real_tesseract, monkeypatch):
    monkeypatch.setattr(settings, "OCR_PAGE_TIMEOUT_SECONDS", 0.001)

    assert extract_error(make_scan("a")) == "OCR took too long on page 1"


@real
def test_real_missing_language(real_tesseract, monkeypatch):
    monkeypatch.setattr(settings, "OCR_LANGUAGES", "xyz")

    assert extract_error(make_scan("a")) == "OCR is not available on this server"


@real
@pytest.mark.postgres
class TestRealSearch(OnPostgres):
    def test_scan_becomes_searchable(self, client, real_tesseract, add, db_sessionmaker):
        id = add(make_scan("Nothing here", "Invoice for bicycles"))
        process_document(str(id))

        [result] = self.search(client, db_sessionmaker, id, "bicycle")

        [hit] = result["hits"]
        assert hit["page_number"] == 2
        assert "<mark>bicycles</mark>" in hit["snippet"]

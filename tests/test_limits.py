"""Limits on what clients, files and webhook receivers can make us do."""

import asyncio
import socket
import threading
import time
import zipfile
from io import BytesIO

import pytest
from docx import Document as new_docx
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pydantic import ValidationError

from app.core.body_limit import MULTIPART_OVERHEAD
from app.core.config import Settings, settings
from app.main import app
from app.models import WebhookDelivery, WebhookEndpoint
from app.services import docx_check, extraction
from app.services.extraction import DOCX, PDF, ExtractionError, extract_pages
from app.tasks import webhooks as tasks
from app.tasks.documents import process_document
from tests.test_documents import alice, upload  # noqa: F401
from tests.test_extraction import make_docx, make_pdf
from tests.test_tasks import add_document, get_document, use_test_services  # noqa: F401
from tests.test_webhooks import (  # noqa: F401
    add_delivery,
    add_endpoint,
    load,
    owner_id,
)

# --- Request bodies ---

MB = 1024 * 1024

ROUTES = [
    ("POST", "/auth/login", "application/x-www-form-urlencoded"),
    ("POST", "/auth/register", "application/json"),
    ("POST", "/webhooks", "application/json"),
    ("POST", "/documents", "multipart/form-data; boundary=b"),
]
UPLOAD_START = (
    b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n'
    b"Content-Type: text/plain\r\n\r\n"
)


def send_endless_body(method, path, content_type, content_length=None):
    """Returns the status, the response body and how many bytes the app read."""
    headers = [(b"content-type", content_type.encode())]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "path": path, "raw_path": path.encode(), "root_path": "",
        "scheme": "http", "query_string": b"", "headers": headers,
        "client": ("1.2.3.4", 1), "server": ("testserver", 80),
    }
    read, sent = 0, []

    async def receive():
        nonlocal read
        body = UPLOAD_START if read == 0 else b"x" * 65536
        read += len(body)
        assert read < 100 * MB, "The app keeps reading"
        return {"type": "http.request", "body": body, "more_body": True}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    body = b"".join(message.get("body", b"") for message in sent)
    return sent[0]["status"], body, read


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("content_length", [None, 5], ids=["chunked", "wrong"])
def test_endless_body(client, monkeypatch, route, content_length):
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 2)

    status, body, read = send_endless_body(*route, content_length)

    assert status == 413
    assert body.startswith(b'{"detail":"')
    limit = 2 * MB + MULTIPART_OVERHEAD if route[1] == "/documents" else MB
    assert read <= limit + 65536 + len(UPLOAD_START)


@pytest.mark.parametrize(
    "route", [*ROUTES, ("GET", "/public/links/abc", "application/json")]
)
def test_content_length_is_refused_without_reading(client, route):
    status, body, read = send_endless_body(*route, content_length=10**9)

    assert (status, read) == (413, 0)
    assert body.startswith(b'{"detail":"')


def test_json_body_at_the_limit(client):
    def register(size):
        start, end = b'{"email": "', b'"}'
        body = start + b"a" * (size - len(start) - len(end)) + end
        headers = {"Content-Type": "application/json"}
        return client.post("/auth/register", content=body, headers=headers)

    assert register(MB).status_code == 422  # it's read, and the email is invalid
    response = register(MB + 1)
    assert response.status_code == 413
    assert response.json() == {"detail": "Request body is larger than 1048576 bytes"}
    assert response.headers["X-Request-ID"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_body_limit_setting(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_REQUEST_BODY_BYTES", 10)

    response = client.post("/auth/login", data={"username": "a", "password": "b"})

    assert response.status_code == 413


def test_upload_at_the_limit(client, alice, storage, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 2)

    assert upload(client, alice, content=b"x" * 2 * MB).status_code == 201
    # The first is noticed by the upload itself, the second by the middleware.
    for size in (2 * MB + 1, 3 * MB):
        response = upload(client, alice, content=b"x" * size)
        assert response.status_code == 413
        assert response.json() == {"detail": "File is larger than 2 MB"}
    assert storage.upload_count == 1


# --- DOCX files ---


def edit_docx(replace=None, add=(), compression=zipfile.ZIP_DEFLATED):
    """Make a DOCX file. replace is applied to the XML of the document."""
    document = new_docx()
    document.add_paragraph("hello")
    source = zipfile.ZipFile(BytesIO(make_docx(document)))
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "word/document.xml" and replace:
                assert replace[0] in data
                data = data.replace(*replace, 1)
            target.writestr(name, data)
        for name, data in add:
            target.writestr(name, data)
    return buffer.getvalue()


def set_flag(data, flag):
    """Set a flag of the first file in the archive."""
    data = bytearray(data)
    data[data.index(b"PK\x03\x04") + 6] |= flag
    data[data.index(b"PK\x01\x02") + 8] |= flag
    return bytes(data)


def lie_about_sizes(data):
    """Make all files in the archive claim to be 10 bytes long."""
    data = bytearray(data)
    for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        position = data.find(signature)
        while position != -1:
            data[position + offset:position + offset + 4] = (10).to_bytes(4, "little")
            position = data.find(signature, position + 4)
    return bytes(data)


def dtd(encoding="utf-8"):
    entities = '<!ENTITY a "ha">' + "".join(
        f'<!ENTITY {new} "{f"&{old};" * 10}">' for old, new in zip("abcdefgh", "bcdefghi")
    )
    xml = f'<?xml version="1.0"?><!DOCTYPE x [{entities}]><x>&i;</x>'
    return xml.encode(encoding)


BOMB = (b"<w:body>", b"<w:body>" + b"<w:p/>" * 1_000_000)

UNSAFE = {
    "ratio": (lambda: edit_docx(BOMB), "suspicious compression ratio"),
    "entries": (
        lambda: edit_docx(add=[(f"{n}.xml", b"") for n in range(1000)]),
        "too many parts",
    ),
    "part": (
        lambda: edit_docx(add=[("word/x.xml", b"x" * (50 * MB + 1))]),
        "part that is too large",
    ),
    "total": (
        lambda: edit_docx(add=[(f"{n}.bin", b"x" * 40 * MB) for n in range(3)]),
        # The ratio is noticed first
        "suspicious compression ratio",
    ),
    "wrong sizes": (lambda: lie_about_sizes(edit_docx(BOMB)), "corrupt"),
    "not a zip file": (lambda: b"PK\x03\x04 nonsense", "corrupt"),
    "cut off": (lambda: edit_docx()[:-100], "corrupt"),
    "other compression": (lambda: edit_docx(compression=zipfile.ZIP_BZIP2), "corrupt"),
    "encrypted zip": (lambda: set_flag(edit_docx(), 1), "encrypted"),
    "password in Word": (lambda: docx_check.OLE_SIGNATURE + b"x" * 1000, "encrypted"),
    "entities": (
        lambda: edit_docx(add=[("word/x.xml", dtd())]), "forbidden XML declaration"
    ),
    "entities in UTF-16": (
        lambda: edit_docx(add=[("word/x.xml", dtd("utf-16"))]),
        "forbidden XML declaration",
    ),
    "entities in rels": (
        lambda: edit_docx(add=[("word/_rels/x.rels", dtd())]),
        "forbidden XML declaration",
    ),
}


@pytest.mark.parametrize(("make", "message"), UNSAFE.values(), ids=UNSAFE.keys())
def test_unsafe_docx_fails_without_retry(
    add_document, get_document, use_test_services, monkeypatch, make, message  # noqa: F811
):
    document_id = add_document(make(), DOCX)
    monkeypatch.setattr(process_document, "retry", lambda **_: pytest.fail("retried"))
    start = time.monotonic()

    process_document(str(document_id))

    assert time.monotonic() - start < 5
    document = get_document(document_id)
    assert document.status == "failed"
    assert message in document.error_message


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("DOCX_MAX_ENTRIES", 5, "too many parts"),
        ("DOCX_MAX_UNCOMPRESSED_BYTES", 1000, "too large when unpacked"),
        ("DOCX_MAX_PART_BYTES", 1000, "part that is too large"),
    ],
)
def test_docx_settings(monkeypatch, name, value, message):
    monkeypatch.setattr(settings, name, value)

    with pytest.raises(ExtractionError, match=message):
        extract_pages(edit_docx(), DOCX)


def test_sizes_are_counted_while_reading(monkeypatch):
    # Even if the declared sizes look fine
    monkeypatch.setattr(docx_check, "check_declared_sizes", lambda entries: None)

    with pytest.raises(ExtractionError, match="suspicious compression ratio"):
        extract_pages(edit_docx(BOMB), DOCX)


def test_docx_with_too_many_tags(monkeypatch):
    monkeypatch.setattr(docx_check, "MAX_XML_TAGS", 10)

    with pytest.raises(ExtractionError, match="too complex"):
        extract_pages(edit_docx(), DOCX)


def test_doctype_between_two_chunks(monkeypatch):
    monkeypatch.setattr(docx_check, "CHUNK_SIZE", 7)

    with pytest.raises(ExtractionError, match="forbidden"):
        extract_pages(edit_docx(add=[("word/x.xml", dtd())]), DOCX)


def test_normal_docx():
    assert extract_pages(edit_docx(), DOCX) == ["hello"]
    assert extract_pages(edit_docx(compression=zipfile.ZIP_STORED), DOCX) == ["hello"]


def test_small_parts_may_compress_well():
    data = edit_docx(add=[("word/media/white.bmp", b"\xff" * MB)])

    assert extract_pages(data, DOCX) == ["hello"]


def test_docx_cell_with_billions_of_columns():
    document = new_docx()
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "wide"
    span = OxmlElement("w:gridSpan")
    span.set(qn("w:val"), "2000000000")
    cell._tc.get_or_add_tcPr().append(span)

    assert extract_pages(make_docx(document), DOCX)[0].split() == ["wide"]


def test_docx_cells_merged_vertically():
    document = new_docx()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).merge(table.cell(2, 0)).text = "tall"
    for row in range(3):
        table.cell(row, 1).text = str(row)

    assert extract_pages(make_docx(document), DOCX)[0].split() == ["tall", "0", "1", "2"]


# --- PDF files and time limits ---


@pytest.mark.parametrize(
    ("data", "content_type"), [(make_pdf("hello"), PDF), (edit_docx(), DOCX)]
)
def test_extraction_deadline(monkeypatch, data, content_type):
    monkeypatch.setattr(settings, "EXTRACTION_TIMEOUT_SECONDS", -1)

    with pytest.raises(ExtractionError, match="took longer"):
        extract_pages(data, content_type)


def test_deadline_in_the_middle_of_a_page(monkeypatch):
    checks = []

    def check(self, *args):
        checks.append(args)
        if args:  # called by pypdf, with a command on the page
            raise ExtractionError("over")

    monkeypatch.setattr(extraction.Deadline, "check", check)

    with pytest.raises(ExtractionError, match="over"):
        extract_pages(make_pdf("hello"), PDF)
    assert len(checks) == 2


@pytest.mark.parametrize(
    ("name", "message"),
    [("MAX_PDF_PAGE_BYTES", "too complex"), ("MAX_PDF_TEXT_CHARS", "too much text")],
)
def test_pdf_size_limits(monkeypatch, name, message):
    monkeypatch.setattr(extraction, name, 4)

    with pytest.raises(ExtractionError, match=message):
        extract_pages(make_pdf("hello"), PDF)


def test_timeouts_must_be_below_stuck_seconds():
    def make(**values):
        return Settings(
            _env_file=None,
            DOCUMENT_STUCK_SECONDS=600,
            **{"OCR_ENABLED": True, "EXTRACTION_TIMEOUT_SECONDS": 210, **values},
        )

    make()
    make(EXTRACTION_TIMEOUT_SECONDS=450, OCR_ENABLED=False)
    with pytest.raises(ValidationError, match="EXTRACTION_TIMEOUT_SECONDS"):
        make(EXTRACTION_TIMEOUT_SECONDS=211)
    with pytest.raises(ValidationError, match="WEBHOOK_TOTAL_TIMEOUT_SECONDS"):
        make(WEBHOOK_TOTAL_TIMEOUT_SECONDS=tasks.CLAIM_SECONDS)


# --- Slow webhook receivers ---

OK = b"HTTP/1.1 200 OK\r\n"
ENDLESS = OK + b"Content-Length: 1000000000000\r\n\r\n"


class RawServer:
    """A web server that misbehaves as told."""

    def __init__(self, behave):
        self.behave = behave
        self.connections = 0
        self.stopped = threading.Event()
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}/"
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return  # closed
            self.connections += 1
            with connection:
                try:
                    connection.recv(65536)
                    self.behave(self, connection)
                except OSError:
                    pass  # the client hung up

    def drip(self, connection):
        while not self.stopped.wait(0.05):
            connection.sendall(b"a")

    def close(self):
        self.stopped.set()
        self.socket.close()


def never_answer(server, connection):
    server.stopped.wait()


def drip_headers(server, connection):
    connection.sendall(OK + b"X-Slow: ")
    server.drip(connection)


def drip_body(server, connection):
    connection.sendall(ENDLESS)
    server.drip(connection)


def stall_in_body(server, connection):
    connection.sendall(ENDLESS + b"a")
    server.stopped.wait()


def flood(server, connection):
    connection.sendall(ENDLESS)
    while True:
        connection.sendall(b"a" * 65536)


def normal(server, connection):
    connection.sendall(OK + b"Content-Length: 2\r\n\r\nok")


@pytest.fixture
def start_server(monkeypatch, db_sessionmaker):
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_PRIVATE_NETWORKS", True)
    monkeypatch.setattr(settings, "WEBHOOK_TOTAL_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(tasks, "SessionLocal", db_sessionmaker)
    servers = []

    def start(behave):
        servers.append(RawServer(behave))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def attempt(start_server, add_endpoint, add_delivery, load):  # noqa: F811
    """Attempt a delivery to such a server. Returns the delay and the delivery."""

    def run(behave):
        server = start_server(behave)
        endpoint_id = add_endpoint(url=server.url)
        delivery_id = add_delivery(endpoint_id)
        start = time.monotonic()
        delay = tasks.attempt_delivery(delivery_id)
        assert time.monotonic() - start < 3
        assert load(WebhookEndpoint, endpoint_id).consecutive_failures == 0
        return delay, load(WebhookDelivery, delivery_id), server

    return run


@pytest.mark.parametrize(
    "behave", [never_answer, drip_headers, drip_body, stall_in_body]
)
def test_slow_receiver_is_cut_off(attempt, behave):
    delay, delivery, _ = attempt(behave)

    assert 30 <= delay <= 36  # the normal first delay
    assert (delivery.status, delivery.attempt_count) == ("pending", 1)
    assert delivery.last_error == "The attempt took longer than 0.5 seconds"
    assert delivery.next_attempt_at is not None


def test_timeout_for_a_single_read(attempt, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_TOTAL_TIMEOUT_SECONDS", 10)
    monkeypatch.setattr(settings, "WEBHOOK_TIMEOUT_SECONDS", 0.2)

    delay, delivery, _ = attempt(never_answer)

    assert 30 <= delay <= 36
    assert delivery.last_error.startswith("ReadTimeout")


@pytest.mark.parametrize("behave", [normal, flood])
def test_answer_is_accepted_without_the_whole_body(attempt, monkeypatch, behave):
    monkeypatch.setattr(settings, "WEBHOOK_TOTAL_TIMEOUT_SECONDS", 10)

    delay, delivery, _ = attempt(behave)

    assert delay is None
    assert (delivery.status, delivery.last_status_code) == ("success", 200)


def test_redirect_is_not_followed(
    start_server, add_endpoint, add_delivery, load  # noqa: F811
):
    target = start_server(normal)

    def redirect(server, connection):
        location = f"Location: {target.url}\r\nContent-Length: 0\r\n\r\n"
        connection.sendall(b"HTTP/1.1 307 Temporary Redirect\r\n" + location.encode())

    delivery_id = add_delivery(add_endpoint(url=start_server(redirect).url))

    assert tasks.attempt_delivery(delivery_id) is None

    assert target.connections == 0
    delivery = load(WebhookDelivery, delivery_id)
    assert (delivery.status, delivery.last_status_code) == ("failed", 307)


def test_slow_dns_is_cut_off(attempt, monkeypatch):
    done = threading.Event()
    monkeypatch.setattr(tasks, "validate_webhook_url", lambda url: done.wait())

    delay, delivery, server = attempt(normal)
    done.set()

    assert 30 <= delay <= 36
    assert "hostname took too long" in delivery.last_error
    assert server.connections == 0


def test_client_settings():
    client = tasks.create_client()

    assert client.timeout.connect == 3
    assert client.timeout.read == 5
    assert client.follow_redirects is False

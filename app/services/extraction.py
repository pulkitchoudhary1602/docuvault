"""Turns file contents into text. Nothing here touches the database."""

import codecs
import time
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from itertools import islice
from typing import Literal

from celery.exceptions import SoftTimeLimitExceeded
from docx import Document as open_docx
from docx.table import Table, _Cell
from pypdf import PdfReader

from app.core.config import settings
from app.services import ocr
from app.services.docx_check import UnsafeDocxError, check_docx

PDF = "application/pdf"
TXT = "text/plain"
# Reading a page's drawing commands can't be interrupted, so limit their size.
MAX_PDF_PAGE_BYTES = 20_000_000
MAX_PDF_TEXT_CHARS = 20_000_000  # of the whole document

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


NO_TEXT = (
    "Couldn't read any text. If this is a scan or photo, try a clearer, straighter, "
    "higher-resolution image."
)


class ExtractionError(Exception):
    """The file can't be read. Permanent, so retrying won't help."""

    def __init__(self, message: str, method: Literal["text", "ocr"] = "text") -> None:
        super().__init__(message)
        self.method = method  # what was tried last


@dataclass
class Page:
    text: str
    source: Literal["text", "ocr"] = "text"


@dataclass
class Extraction:
    # Page number N is at index N - 1. PDF pages without text are kept as "" so that the
    # numbering stays correct.
    pages: list[Page]
    ocr_truncated: bool = False  # some pages needed OCR, but there were too many

    @property
    def ocr_pages(self) -> int:
        return sum(page.source == "ocr" for page in self.pages)

    @property
    def method(self) -> Literal["text", "ocr", "mixed"]:
        sources = {page.source for page in self.pages if page.text}
        return "mixed" if len(sources) > 1 else sources.pop()


class Deadline:
    """The time limit. Celery's doesn't work on Windows or with --pool=solo."""

    def __init__(self) -> None:
        self.seconds = settings.EXTRACTION_TIMEOUT_SECONDS
        self.end = time.monotonic() + self.seconds

    def check(self, *args: object) -> None:
        """Raise ExtractionError if it's over. Ignores args, to be usable as a callback."""
        if time.monotonic() > self.end:
            raise ExtractionError(
                f"Reading the file took longer than {self.seconds:g} seconds"
            )


def extract(data: bytes, content_type: str) -> Extraction:
    """Extract the text. Scanned pages of PDFs are read with OCR, if it's enabled."""
    if content_type == PDF:
        texts = extract_pdf(data)
    elif content_type == TXT:
        texts = split_text(clean_text(decode_text(data)))
    elif content_type == DOCX:
        texts = split_text(clean_text(extract_docx(data)))
    else:
        raise ExtractionError("Unsupported file type")

    extraction = Extraction([Page(text) for text in texts])
    use_ocr = content_type == PDF and settings.OCR_ENABLED
    if use_ocr:
        add_ocr(extraction, data)
    if not any(page.text for page in extraction.pages):
        raise ExtractionError(NO_TEXT, "ocr" if use_ocr else "text")
    return extraction


def extract_pages(data: bytes, content_type: str) -> list[str]:
    """Return only the text of each page."""
    return [page.text for page in extract(data, content_type).pages]


def add_ocr(extraction: Extraction, data: bytes) -> None:
    """Use OCR for the pages that have almost no text."""
    numbers = [
        number
        for number, page in enumerate(extraction.pages, start=1)
        if len(page.text) < settings.OCR_MIN_PAGE_CHARS
    ]
    if not numbers:
        return
    extraction.ocr_truncated = len(numbers) > settings.OCR_MAX_PAGES
    try:
        texts = ocr.read_pages(data, numbers[: settings.OCR_MAX_PAGES])
    except ocr.OcrError as exc:
        raise ExtractionError(str(exc), "ocr") from exc
    for number, text in texts.items():
        text = clean_text(text).strip()
        if text:  # otherwise keep the little text that the page has
            extraction.pages[number - 1] = Page(text, "ocr")


def clean_text(text: str) -> str:
    """Remove what Postgres can't store: NUL characters and broken Unicode."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def extract_pdf(data: bytes) -> list[str]:
    deadline = Deadline()
    # Damaged files make pypdf raise many different exceptions, so catch them all.
    try:
        reader = PdfReader(BytesIO(data))
        encrypted = reader.is_encrypted
    except SoftTimeLimitExceeded:
        raise  # the file is fine, just slow
    except Exception as exc:
        raise ExtractionError("The PDF file is corrupt or unreadable") from exc
    if encrypted:
        raise ExtractionError("The PDF file is encrypted")
    try:
        texts = []
        chars = 0
        for page in islice(reader.pages, settings.MAX_EXTRACTED_PAGES):
            deadline.check()
            contents = page.get_contents()
            # "is not None", because it's a dict, and empty.
            if contents is not None and len(contents.get_data()) > MAX_PDF_PAGE_BYTES:
                raise ExtractionError("The PDF file contains a page that is too complex")
            # The callback runs for each command on the page.
            text = page.extract_text(visitor_operand_before=deadline.check)
            deadline.check()  # pypdf ignores some errors, so maybe also ours
            texts.append(clean_text(text).strip())
            chars += len(text)
            if chars > MAX_PDF_TEXT_CHARS:
                raise ExtractionError("The PDF file contains too much text")
        return texts
    except (ExtractionError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:
        raise ExtractionError("The PDF file is corrupt or unreadable") from exc


def extract_docx(data: bytes) -> str:
    deadline = Deadline()
    try:
        check_docx(data)
    except UnsafeDocxError as exc:
        raise ExtractionError(str(exc)) from exc
    try:
        return "\n".join(iter_docx_text(open_docx(BytesIO(data)), deadline))
    except (ExtractionError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:  # python-docx also raises many different exceptions
        raise ExtractionError("The DOCX file is corrupt or unreadable") from exc


def iter_docx_text(container, deadline: Deadline) -> Iterator[str]:
    """Yield the text of each paragraph and table cell, in reading order."""
    for block in container.iter_inner_content():
        deadline.check()
        if not isinstance(block, Table):
            yield block.text
            continue
        # Not row.cells: it lists a merged cell once per column, and a file can claim
        # billions of columns.
        for row in block._tbl.tr_lst:
            for cell in row.tc_lst:
                deadline.check()
                if cell.vMerge != "continue":  # otherwise it belongs to the cell above
                    yield from iter_docx_text(_Cell(cell, block), deadline)


def decode_text(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # common on Windows


def split_text(text: str) -> list[str]:
    """Split text into chunks of at most TXT_PAGE_CHARS characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    chunks: list[str] = []
    start = 0
    while start < len(text) and len(chunks) < settings.MAX_EXTRACTED_PAGES:
        end = find_cut(text, start, settings.TXT_PAGE_CHARS)
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        start = end
    return chunks


def find_cut(text: str, start: int, size: int) -> int:
    """Return where to end the chunk: the last paragraph, line or word break that fits."""
    limit = start + size
    if limit >= len(text):
        return len(text)
    for separator in ("\n\n", "\n", " "):
        # Only look in the second half, so chunks don't get too short.
        position = text.rfind(separator, start + size // 2, limit)
        if position != -1:
            return position + len(separator)
    return limit

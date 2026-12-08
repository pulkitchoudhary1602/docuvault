import time
import tracemalloc
import zipfile
from io import BytesIO

import pytest
from docx import Document as new_docx
from fpdf import FPDF

from app.core.config import settings
from app.services import extraction
from app.services.extraction import DOCX, PDF, TXT, ExtractionError, extract_pages


def make_pdf(*page_texts, password=None):
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    if password:
        pdf.set_encryption(owner_password=password, user_password=password)
    for text in page_texts:
        pdf.add_page()
        if text:
            pdf.cell(text=text)
    return bytes(pdf.output())


def make_docx(document):
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_txt():
    assert extract_pages(b"hello\r\nworld", TXT) == ["hello\nworld"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_txt_encodings(encoding):
    assert extract_pages("café".encode(encoding), TXT) == ["café"]


def test_txt_strips_nul_characters():
    assert extract_pages(b"a\x00b", TXT) == ["ab"]


@pytest.mark.parametrize("separator", ["\n\n", "\n", " "])
def test_txt_is_cut_at_a_break(monkeypatch, separator):
    monkeypatch.setattr(settings, "TXT_PAGE_CHARS", 10)

    text = separator.join(["aaaaaa", "bbbbbb", "cccccc"])

    assert extract_pages(text.encode(), TXT) == ["aaaaaa", "bbbbbb", "cccccc"]


def test_txt_without_breaks_is_cut_at_the_limit(monkeypatch):
    monkeypatch.setattr(settings, "TXT_PAGE_CHARS", 10)

    assert extract_pages(b"x" * 25, TXT) == ["x" * 10, "x" * 10, "x" * 5]


def test_page_cap(monkeypatch):
    monkeypatch.setattr(settings, "MAX_EXTRACTED_PAGES", 2)
    monkeypatch.setattr(settings, "TXT_PAGE_CHARS", 10)

    assert len(extract_pages(b"x" * 100, TXT)) == 2
    assert extract_pages(make_pdf("one", "two", "three"), PDF) == ["one", "two"]


def test_docx_paragraphs_and_tables():
    document = new_docx()
    document.add_paragraph("before")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "merged"
    table.cell(1, 0).text = "left"
    table.cell(1, 1).text = "right"
    document.add_paragraph("after")

    pages = extract_pages(make_docx(document), DOCX)

    assert [page.split() for page in pages] == [
        ["before", "merged", "left", "right", "after"]
    ]


def test_pdf_keeps_page_numbering_for_blank_pages():
    assert extract_pages(make_pdf("first", "", "third"), PDF) == ["first", "", "third"]


@pytest.mark.parametrize(
    ("data", "content_type", "message"),
    [
        (b"not a pdf", PDF, "corrupt"),
        (make_pdf("some text")[:200], PDF, "corrupt"),
        (make_pdf("secret", password="pw"), PDF, "encrypted"),
        (make_pdf(""), PDF, "read any text"),
        (b"not a docx", DOCX, "corrupt"),
        (make_docx(new_docx()), DOCX, "read any text"),
        (b" \n\x00 ", TXT, "read any text"),
        (b"hello", "image/png", "Unsupported"),
    ],
)
def test_unreadable_files(data, content_type, message):
    with pytest.raises(ExtractionError, match=message):
        extract_pages(data, content_type)


def test_docx_with_millions_of_paragraphs(monkeypatch):
    """A file that used to keep the worker busy for minutes, with gigabytes of memory."""
    source = zipfile.ZipFile(BytesIO(make_docx(new_docx())))
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            content = source.read(name)
            if name == "word/document.xml":
                paragraphs = b"<w:p/>" * 4_000_000
                content = content.replace(b"<w:body>", b"<w:body>" + paragraphs)
            target.writestr(name, content)
    data = buffer.getvalue()
    assert 50_000 < len(data) < 100_000
    monkeypatch.setattr(extraction, "open_docx", lambda file: pytest.fail("opened it"))

    tracemalloc.start()
    start = time.monotonic()
    try:
        with pytest.raises(ExtractionError, match="suspicious compression ratio"):
            extract_pages(data, DOCX)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert time.monotonic() - start < 3
    assert peak < 5_000_000


def test_docx_with_thousands_of_paragraphs():
    document = new_docx()
    for n in range(3000):
        document.add_paragraph(f"paragraph {n}")

    text = "\n".join(extract_pages(make_docx(document), DOCX))

    assert "paragraph 0\n" in text
    assert text.endswith("paragraph 2999")

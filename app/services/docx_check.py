"""Checks that a DOCX file is safe to open.

A DOCX file is a zip file full of XML. A tiny one can unpack to gigabytes (a "zip bomb").
"""

import zipfile
from io import BytesIO

from celery.exceptions import SoftTimeLimitExceeded

from app.core.config import settings

CORRUPT = "The DOCX file is corrupt or unreadable"
ENCRYPTED = "The DOCX file is encrypted"
TOO_LARGE = "The DOCX file is too large when unpacked"

# Office wraps files with a password in this older format.
OLE_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")

# Python can't limit how much memory the other methods need. Office doesn't use them.
ALLOWED_METHODS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}

CHUNK_SIZE = 64 * 1024
# Small files may compress extremely well without being dangerous.
RATIO_MIN_BYTES = 1024 * 1024
# Each XML tag needs much more memory than its few bytes in the file.
MAX_XML_TAGS = 3_000_000

# XML may define entities here, which can expand to gigabytes. DOCX files never need it.
DOCTYPES = [
    "<!DOCTYPE".encode(encoding) for encoding in ("utf-8", "utf-16-le", "utf-16-be")
]
MAX_DOCTYPE_LENGTH = max(len(doctype) for doctype in DOCTYPES)


class UnsafeDocxError(Exception):
    """Permanent, so retrying won't help. The message is shown to the user."""


def check_docx(data: bytes) -> None:
    """Raise UnsafeDocxError if it isn't safe to open."""
    if data.startswith(OLE_SIGNATURE):
        raise UnsafeDocxError(ENCRYPTED)
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            check_declared_sizes(archive.infolist())
            check_contents(archive)
    except (UnsafeDocxError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:  # damaged files raise many different exceptions
        raise UnsafeDocxError(CORRUPT) from exc


def check_declared_sizes(entries: list[zipfile.ZipInfo]) -> None:
    """The cheap checks, without unpacking anything."""
    if len(entries) > settings.DOCX_MAX_ENTRIES:
        raise UnsafeDocxError("The DOCX file contains too many parts")
    total = 0
    for entry in entries:
        if entry.flag_bits & 0x1:
            raise UnsafeDocxError(ENCRYPTED)
        if entry.compress_type not in ALLOWED_METHODS:
            raise UnsafeDocxError(CORRUPT)
        total += entry.file_size
        check_sizes(entry, entry.file_size, total)


def check_sizes(entry: zipfile.ZipInfo, size: int, total: int) -> None:
    # For all parts, because XML can hide behind any file extension.
    if size > settings.DOCX_MAX_PART_BYTES:
        raise UnsafeDocxError("The DOCX file contains a part that is too large")
    if total > settings.DOCX_MAX_UNCOMPRESSED_BYTES:
        raise UnsafeDocxError(TOO_LARGE)
    max_ratio = settings.DOCX_MAX_COMPRESSION_RATIO
    if size > RATIO_MIN_BYTES and size > max_ratio * entry.compress_size:
        raise UnsafeDocxError("The DOCX file has a suspicious compression ratio")


def check_contents(archive: zipfile.ZipFile) -> None:
    """Unpack everything bit by bit, because the declared sizes may be wrong."""
    total = tags = 0
    for entry in archive.infolist():
        is_xml = entry.filename.lower().endswith((".xml", ".rels"))
        size = 0
        tail = b""
        with archive.open(entry) as file:
            while chunk := file.read(CHUNK_SIZE):
                size += len(chunk)
                total += len(chunk)
                check_sizes(entry, size, total)
                tags += chunk.count(b"<")
                if tags > MAX_XML_TAGS:
                    raise UnsafeDocxError("The DOCX file is too complex")
                if is_xml:
                    # It may begin in one chunk and end in the next.
                    tail += chunk
                    if any(doctype in tail for doctype in DOCTYPES):
                        raise UnsafeDocxError(
                            "The DOCX file contains a forbidden XML declaration"
                        )
                    tail = tail[-MAX_DOCTYPE_LENGTH:]

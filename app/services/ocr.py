"""Reads the text of scanned PDF pages with Tesseract."""

import logging
import math
import time

import pymupdf
import pytesseract
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image

from app.core import metrics
from app.core.config import settings

logger = logging.getLogger(__name__)

# A PDF can claim to have pages of any size, so limit the memory that one page needs.
MAX_PIXELS = 25_000_000  # of the rendered page; A4 at 200 DPI has 4 million
MAX_SIDE = 20_000  # Tesseract refuses more than 32,767
MAX_IMAGE_PIXELS = 150_000_000  # of an image inside the page

NOT_AVAILABLE = "OCR is not available on this server"
UNREADABLE = "The PDF file is corrupt or unreadable"

pymupdf.TOOLS.mupdf_display_errors(False)  # otherwise it prints them
pymupdf.TOOLS.mupdf_display_warnings(False)


class OcrError(Exception):
    """Permanent, so retrying won't help. The message is shown to the user."""


def read_pages(data: bytes, page_numbers: list[int]) -> dict[int, str]:
    """Return the text of each of these pages of the PDF. The first page is number 1.

    Celery's time limits don't work on Windows, so this has its own deadline.
    """
    deadline = time.monotonic() + settings.OCR_TOTAL_TIMEOUT_SECONDS
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        raise OcrError(UNREADABLE) from exc
    with pdf:
        return {number: read_page(pdf, number, deadline) for number in page_numbers}


def read_page(pdf: pymupdf.Document, number: int, deadline: float) -> str:
    check_deadline(deadline)
    try:
        image = render(pdf[number - 1])
    except (OcrError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:  # PyMuPDF raises many different exceptions
        raise OcrError(UNREADABLE) from exc
    if image is None:
        return ""
    return run_tesseract(image, number, deadline)


def check_deadline(deadline: float) -> float:
    """Return how many seconds are left."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise OcrError(
            f"OCR took longer than {settings.OCR_TOTAL_TIMEOUT_SECONDS} seconds"
        )
    return left


def render(page: pymupdf.Page) -> Image.Image | None:
    """Return the page as a gray image, or None if it's blank."""
    # These are unpacked at full size, however small the rendered page is.
    if any(image[2] * image[3] > MAX_IMAGE_PIXELS for image in page.get_images()):
        raise OcrError("The PDF file contains an image that is too large for OCR")

    width, height = page.rect.width, page.rect.height
    zoom = min(
        settings.OCR_DPI / 72,  # PDF sizes are in 1/72 inch
        math.sqrt(MAX_PIXELS / (width * height)),
        MAX_SIDE / max(width, height),
    )
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False
    )
    if pixmap.is_unicolor:
        return None
    return Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)


def run_tesseract(image: Image.Image, number: int, deadline: float) -> str:
    left = check_deadline(deadline)
    pytesseract.pytesseract.tesseract_cmd = settings.TESSERACT_CMD
    try:
        # pytesseract starts it without a shell. The image travels in a temporary file
        # with a random name, which pytesseract deletes.
        with metrics.timer(metrics.OCR_PAGE_DURATION):
            text = pytesseract.image_to_string(
                image,
                lang=settings.OCR_LANGUAGES,
                timeout=min(settings.OCR_PAGE_TIMEOUT_SECONDS, left),
            )
    except pytesseract.TesseractError as exc:
        # For example if a language pack is missing
        if "tessdata" in exc.message or "language" in exc.message:
            raise not_available(exc) from exc
        raise OcrError(f"OCR failed on page {number}") from exc
    except OSError as exc:  # missing (TesseractNotFoundError) or may not be run
        raise not_available(exc) from exc
    except RuntimeError as exc:  # this is how pytesseract reports a timeout
        check_deadline(deadline)
        raise OcrError(f"OCR took too long on page {number}") from exc
    metrics.inc(metrics.OCR_PAGES)
    logged_causes.clear()
    return text


logged_causes: set[str] = set()


def not_available(cause: Exception) -> OcrError:
    # Once is enough: it would be the same for every document.
    if str(cause) not in logged_causes:
        logged_causes.add(str(cause))
        logger.error("%s: %s", NOT_AVAILABLE, cause)
    return OcrError(NOT_AVAILABLE)

"""Reads the text of scanned PDF pages with Tesseract."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pymupdf
import pytesseract
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image

from app.core import metrics
from app.core.config import settings
from app.services import ocr_image, ocr_text

logger = logging.getLogger(__name__)

# See also the limits in ocr_image.py.
MAX_IMAGE_PIXELS = 150_000_000  # of an image inside the page
# A page counts as a single image if the image covers this much of it, without being cut off.
MIN_IMAGE_SHARE = 0.9

NOT_AVAILABLE = "OCR is not available on this server"
UNREADABLE = "The PDF file is corrupt or unreadable"

pymupdf.TOOLS.mupdf_display_errors(False)  # otherwise it prints them
pymupdf.TOOLS.mupdf_display_warnings(False)


class OcrError(Exception):
    """Permanent, so retrying won't help. The message is shown to the user."""


class PageError(OcrError):
    """Tesseract failed with one image, but might not with another."""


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
        image = load_image(pdf[number - 1])
    except (OcrError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:  # PyMuPDF raises many different exceptions
        raise OcrError(UNREADABLE) from exc
    if image is None:
        return ""
    if not settings.OCR_PREPROCESS:
        with metrics.timer(metrics.OCR_PAGE_DURATION):
            text = run_tesseract(pytesseract.image_to_string, image, number, deadline)
    else:
        with metrics.timer(metrics.OCR_PAGE_DURATION):
            text = try_strategies(image, number, deadline)
    metrics.inc(metrics.OCR_PAGES)
    return text


def check_deadline(deadline: float) -> float:
    """Return how many seconds are left."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise OcrError(
            f"OCR took longer than {settings.OCR_TOTAL_TIMEOUT_SECONDS} seconds"
        )
    return left


def load_image(page: pymupdf.Page) -> Image.Image | None:
    """Return the page as a gray image, ready for OCR, or None if it's blank."""
    # These are unpacked at full size, however small the rendered page is.
    if any(image[2] * image[3] > MAX_IMAGE_PIXELS for image in page.get_images()):
        raise OcrError("The PDF file contains an image that is too large for OCR")
    if not settings.OCR_PREPROCESS:
        return render(page, settings.OCR_DPI)

    image = extract_image(page)
    if image is None:
        image = render(page, max(settings.OCR_DPI, settings.OCR_TARGET_DPI))
    if image is None or not ocr_image.is_readable(image):
        return None
    inches = max(page.rect.width, page.rect.height) / 72
    scale = ocr_image.find_scale(image, inches, settings.OCR_TARGET_DPI)
    return ocr_image.enhance(image, scale)


def render(page: pymupdf.Page, dpi: int) -> Image.Image | None:
    width, height = page.rect.width, page.rect.height
    zoom = ocr_image.fit_scale(width, height, dpi / 72)  # PDF sizes are in 1/72 inch
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False
    )
    if pixmap.is_unicolor:
        return None
    return Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)


def extract_image(page: pymupdf.Page) -> Image.Image | None:
    """If the page is just one image, return it in its original resolution, else None."""
    images = page.get_images()
    if len(images) != 1 or page.first_annot or page.first_widget:
        return None
    xref, mask, width, height = images[0][:4]
    if mask or width * height > ocr_image.MAX_PIXELS:
        return None
    # What is drawn, in order. "ignore-text" is invisible, like the result of someone's OCR.
    drawn = [kind for kind, *_ in page.get_bboxlog() if kind != "ignore-text"]
    while drawn and drawn[0] == "fill-path":  # below the image
        drawn.pop(0)
    if drawn != ["fill-image"]:
        return None
    [info] = page.get_image_info()
    # PyMuPDF doesn't take the rotation of the page into account here.
    placement = pymupdf.Matrix(info["transform"]) * page.rotation_matrix
    box = pymupdf.Rect(0, 0, 1, 1) * placement
    visible = (box & page.rect).get_area()
    if visible < MIN_IMAGE_SHARE * max(page.rect.get_area(), box.get_area()):
        return None
    signs = find_signs(placement)
    if signs not in ROTATIONS:  # tilted or mirrored
        return None

    pixmap = pymupdf.Pixmap(page.parent, xref)
    if pixmap.alpha or pixmap.colorspace is None:
        return None
    if pixmap.colorspace.n != 1:
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, pixmap)
    image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
    rotation = ROTATIONS[signs]
    return image if rotation is None else image.transpose(rotation)


def find_signs(matrix: pymupdf.Matrix) -> tuple[int, ...]:
    values = (matrix.a, matrix.b, matrix.c, matrix.d)
    tolerance = 0.01 * max(abs(value) for value in values)
    return tuple(
        0 if abs(value) <= tolerance else (1 if value > 0 else -1) for value in values
    )


ROTATIONS = {
    (1, 0, 0, 1): None,
    (0, 1, -1, 0): Image.Transpose.ROTATE_270,  # Pillow counts counterclockwise
    (-1, 0, 0, -1): Image.Transpose.ROTATE_180,
    (0, -1, 1, 0): Image.Transpose.ROTATE_90,
}


@dataclass
class Strategy:
    name: str  # a label of a metric
    config: str = ""  # options for Tesseract


# psm is the "page segmentation mode": what Tesseract expects the page to look like.
STRATEGIES = [
    Strategy("auto"),
    Strategy("block", "--psm 6"),  # one block of text
    Strategy("sparse", "--psm 11"),  # as much text as possible, wherever it is
    Strategy("column", "--psm 4"),  # one column, in different sizes
]


def try_strategies(image: Image.Image, number: int, deadline: float) -> str:
    """Return the first acceptable text, or else the best."""
    best = ocr_text.Result()
    attempts = settings.OCR_MAX_ATTEMPTS_PER_PAGE
    for index, strategy in enumerate(STRATEGIES[:attempts]):
        check_deadline(deadline)
        if index == 1:  # for this and all further attempts
            image = ocr_image.binarize(ocr_image.straighten(image))
        metrics.inc(metrics.OCR_ATTEMPTS, strategy=strategy.name)
        try:
            data = run_tesseract(
                pytesseract.image_to_data, image, number, deadline,
                config=strategy.config, output_type=pytesseract.Output.DICT,
            )
        except PageError:
            if index == 0:
                raise
            break  # be content with what we have
        result = ocr_text.read(data, settings.OCR_MIN_CONFIDENCE)
        if result.score > best.score:
            best = result
        if index == 0 and not (is_acceptable(result) and result.is_confident):
            rotation = find_orientation(image, deadline) if attempts > 1 else None
            if rotation is not None:
                image = image.transpose(rotation)
                continue  # what was read sideways is probably nonsense
        if is_acceptable(result):
            best = result
            break
    if is_acceptable(best):
        outcome = "text"
    else:
        outcome = "low_confidence" if best.words else "empty"
    metrics.inc(metrics.OCR_PAGE_OUTCOME, outcome=outcome)
    return best.text if best.is_usable or is_acceptable(best) else ""


def is_acceptable(result: ocr_text.Result) -> bool:
    return bool(result.words) and len(result.text) >= settings.OCR_MIN_PAGE_CHARS


def find_orientation(image: Image.Image, deadline: float) -> Image.Transpose | None:
    """Return how to turn the image if it's sideways or upside down."""
    left = check_deadline(deadline)
    try:
        found = pytesseract.image_to_osd(
            image,
            config="--psm 0 -c min_characters_to_try=10",
            output_type=pytesseract.Output.DICT,
            timeout=min(settings.OCR_PAGE_TIMEOUT_SECONDS, left),
        )
        if float(found["orientation_conf"]) < MIN_ORIENTATION_CONFIDENCE:
            return None
        return TURNS.get(int(found["rotate"]))
    # Too little text, no data file for it, a timeout, or an unexpected answer
    except (pytesseract.TesseractError, OSError, RuntimeError, KeyError, ValueError) as exc:
        logger.debug("Could not detect the orientation: %s", exc)
        return None


MIN_ORIENTATION_CONFIDENCE = 1.5
TURNS = {  # Tesseract counts clockwise
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


def run_tesseract(
    function: Callable[..., Any],
    image: Image.Image,
    number: int,
    deadline: float,
    **options: Any,
) -> Any:
    """Call a function of pytesseract."""
    left = check_deadline(deadline)
    pytesseract.pytesseract.tesseract_cmd = settings.TESSERACT_CMD
    try:
        # pytesseract starts it without a shell. The image travels in a temporary file
        # with a random name, which pytesseract deletes.
        result = function(
            image,
            lang=settings.OCR_LANGUAGES,
            timeout=min(settings.OCR_PAGE_TIMEOUT_SECONDS, left),
            **options,
        )
    except pytesseract.TesseractError as exc:
        # For example if a language pack is missing
        if "tessdata" in exc.message or "language" in exc.message:
            raise not_available(exc) from exc
        raise PageError(f"OCR failed on page {number}") from exc
    except OSError as exc:  # missing (TesseractNotFoundError) or may not be run
        raise not_available(exc) from exc
    except RuntimeError as exc:  # this is how pytesseract reports a timeout
        check_deadline(deadline)
        raise PageError(f"OCR took too long on page {number}") from exc
    logged_causes.clear()
    return result


logged_causes: set[str] = set()


def not_available(cause: Exception) -> OcrError:
    # Once is enough: it would be the same for every document.
    if str(cause) not in logged_causes:
        logged_causes.add(str(cause))
        logger.error("%s: %s", NOT_AVAILABLE, cause)
    return OcrError(NOT_AVAILABLE)

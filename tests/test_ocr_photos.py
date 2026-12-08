"""Tests of preprocessing images for OCR, and of trying several ways to read them."""

import time
from io import BytesIO

import numpy as np
import pymupdf
import pytesseract
import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
from pydantic import ValidationError

from app.core import metrics
from app.core.config import Settings, settings
from app.services import ocr, ocr_image, ocr_text
from app.services.extraction import PDF, extract
from tests.test_ocr import (  # noqa: F401  (fixtures)
    NO_TEXT,
    clock,
    enable_ocr,
    extract_error,
    make_scan,
    real,
    real_tesseract,
)

TEXT = "These words are long enough to be acceptable"
WORDS = (
    "application form applicant surname address village district postal telephone "
    "education university examination mathematics chemistry certificate signature "
    "declaration information residence guardian occupation nationality"
).split()


def draw_words(angle=0):
    """An A4 page with the words, at 200 DPI."""
    image = Image.new("L", (1654, 2339), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(40)
    for index, word in enumerate(WORDS):
        place = (150 + index % 2 * 650, 200 + index // 2 * 150)
        draw.text(place, word, fill=0, font=font)
    return image.rotate(angle, Image.Resampling.BICUBIC, fillcolor=255)


def take_photo(width=600):
    """Like a bad photo of the page: tilted, small, blurred, and with a shadow on tinted paper."""
    image = draw_words(angle=4)
    image = image.resize((width, width * 2339 // 1654), Image.Resampling.LANCZOS)
    image = image.filter(ImageFilter.GaussianBlur(0.6))
    height = image.height
    across = np.linspace(0, 1, width)[None, :]
    down = np.linspace(0, 1, height)[:, None]
    light = 70 + 120 * (0.6 * across + 0.4 * down)
    pixels = light * (0.25 + 0.75 * np.asarray(image) / 255)
    pixels += np.random.default_rng(1).normal(0, 2, pixels.shape)
    tinted = pixels[:, :, None] * [1.0, 0.95, 0.85]
    return Image.fromarray(np.clip(tinted, 0, 255).astype(np.uint8))


def make_pdf(image, size=(595, 842), rotate=0, page_rotation=0, rect=None, **options):
    buffer = BytesIO()
    image.save(buffer, "PNG")
    pdf = pymupdf.open()
    page = pdf.new_page(width=size[0], height=size[1])
    page.insert_image(
        rect or page.rect, stream=buffer.getvalue(), rotate=rotate, keep_proportion=False
    )
    page.set_rotation(page_rotation)
    return pdf.tobytes()


def open_page(data):
    pdf = pymupdf.open(stream=data)
    return pdf[0]


def to_data(text, confidence=90):
    """Like the result of pytesseract.image_to_data()."""
    words = text.split()
    rows = [("", -1), *((word, confidence) for word in words)]
    return {
        "text": [word for word, _ in rows],
        "conf": [value for _, value in rows],
        "block_num": [1] * len(rows),
        "par_num": [1] * len(rows),
        "line_num": [1] * len(rows),
    }


class FakeTesseract:
    """Answers are texts, (text, confidence) or exceptions. After the last one: no text."""

    def __init__(self):
        self.answers = []
        self.rotation = None  # of --psm 0: (degrees, confidence) or an exception
        self.calls = []  # (config, image, timeout)
        self.after_call = lambda: None

    @property
    def configs(self):
        return [config for config, _, _ in self.calls]

    def image_to_data(self, image, lang, timeout, config, output_type):
        self.calls.append((config, image, timeout))
        self.after_call()
        answer = self.answers.pop(0) if self.answers else ""
        if isinstance(answer, Exception):
            raise answer
        return to_data(*answer) if isinstance(answer, tuple) else to_data(answer)

    def image_to_osd(self, image, config, output_type, timeout):
        self.calls.append(("osd", image, timeout))
        self.after_call()
        if self.rotation is None:
            raise pytesseract.TesseractError(1, "Too few characters")
        if isinstance(self.rotation, Exception):
            raise self.rotation
        degrees, confidence = self.rotation
        return {"rotate": degrees, "orientation_conf": confidence}


@pytest.fixture
def tesseract(monkeypatch):
    fake = FakeTesseract()
    monkeypatch.setattr(pytesseract, "image_to_data", fake.image_to_data)
    monkeypatch.setattr(pytesseract, "image_to_osd", fake.image_to_osd)
    monkeypatch.setattr(
        pytesseract, "image_to_string", lambda *a, **k: pytest.fail("the old way")
    )
    return fake


@pytest.fixture(scope="module")
def scan():
    return make_scan("some text")


def read(data):
    return extract(data, PDF).pages[0].text


def count(metric, **labels):
    return metric.labels(**labels)._value.get()


# --- Attempts ---


def test_good_page_needs_one_attempt(tesseract, scan):
    tesseract.answers = [TEXT]

    assert read(scan) == TEXT
    assert tesseract.configs == [""]
    assert count(metrics.OCR_ATTEMPTS, strategy="auto") == 1
    assert count(metrics.OCR_ATTEMPTS, strategy="block") == 0
    assert count(metrics.OCR_PAGE_OUTCOME, outcome="text") == 1
    assert metrics.OCR_PAGES._value.get() == 1


@pytest.mark.parametrize(
    ("answers", "configs"),
    [
        (["", TEXT], ["", "osd", "--psm 6"]),
        (["", "", TEXT], ["", "osd", "--psm 6", "--psm 11"]),
        (["", "", "", TEXT], ["", "osd", "--psm 6", "--psm 11", "--psm 4"]),
    ],
)
def test_order_of_attempts(tesseract, scan, monkeypatch, answers, configs):
    monkeypatch.setattr(settings, "OCR_MAX_ATTEMPTS_PER_PAGE", 4)
    tesseract.answers = list(answers)

    assert read(scan) == TEXT
    assert tesseract.configs == configs
    assert metrics.OCR_PAGES._value.get() == 1


@pytest.mark.parametrize(
    ("limit", "configs"),
    [
        (1, [""]),
        (2, ["", "osd", "--psm 6"]),
        (3, ["", "osd", "--psm 6", "--psm 11"]),
    ],
)
def test_number_of_attempts_is_limited(tesseract, scan, monkeypatch, limit, configs):
    monkeypatch.setattr(settings, "OCR_MAX_ATTEMPTS_PER_PAGE", limit)

    assert extract_error(scan) == NO_TEXT
    assert tesseract.configs == configs
    assert count(metrics.OCR_PAGE_OUTCOME, outcome="empty") == 1


def test_best_result_is_used(tesseract, scan):
    tesseract.answers = ["one two six", "one two three four", "one two"]

    assert read(scan) == "one two three four"
    assert count(metrics.OCR_PAGE_OUTCOME, outcome="low_confidence") == 1


@pytest.mark.parametrize(
    ("answer", "usable"),
    [
        (("ab cd ef", 45), True),
        (("ab cd", 45), False),
        (("hello", 70), False),
        (("hello", 90), True),
    ],
)
def test_few_words(tesseract, scan, answer, usable):
    tesseract.answers = [answer]

    if usable:
        assert read(scan) == answer[0]
    else:
        assert extract_error(scan) == NO_TEXT
    assert count(metrics.OCR_PAGE_OUTCOME, outcome="low_confidence") == 1


def test_words_with_low_confidence_do_not_count(tesseract, scan):
    tesseract.answers = [(TEXT, 39), (TEXT, 40)]

    assert read(scan) == TEXT
    assert tesseract.configs == ["", "osd", "--psm 6"]


def test_first_attempt_may_not_fail(tesseract, scan):
    tesseract.answers = [RuntimeError("Tesseract process timeout")]

    assert extract_error(scan) == "OCR took too long on page 1"
    assert tesseract.configs == [""]


@pytest.mark.parametrize(
    "error", [RuntimeError("timeout"), pytesseract.TesseractError(1, "bad image")]
)
def test_later_attempts_may_fail(tesseract, scan, error):
    tesseract.answers = ["one two three", error]

    assert read(scan) == "one two three"


def test_missing_program_in_a_later_attempt(tesseract, scan):
    tesseract.answers = ["one two three", pytesseract.TesseractNotFoundError()]

    assert extract_error(scan) == "OCR is not available on this server"


@pytest.mark.parametrize("calls_in_time", [1, 2, 3])
def test_deadline_between_attempts(tesseract, scan, clock, calls_in_time):  # noqa: F811
    def wait():
        clock.now += 240 / calls_in_time

    tesseract.after_call = wait

    assert extract_error(scan) == "OCR took longer than 240 seconds"
    assert len(tesseract.calls) == calls_in_time


def test_timeout_of_each_call(tesseract, scan, clock):  # noqa: F811
    def wait():
        clock.now += 55

    tesseract.after_call = wait
    tesseract.answers = ["", "", TEXT]

    assert read(scan) == TEXT
    assert [timeout for _, _, timeout in tesseract.calls] == [60, 60, 60, 60]
    assert 240 - 4 * 55 < 60  # a fifth call would get less


def test_without_preprocessing(scan, monkeypatch):
    calls = []

    def image_to_string(image, **options):
        calls.append((image, options))
        return "ab\n"

    for name in ("enhance", "straighten", "binarize"):
        monkeypatch.setattr(ocr_image, name, lambda *a: pytest.fail("preprocessed"))
    for name in ("image_to_data", "image_to_osd"):
        monkeypatch.setattr(pytesseract, name, lambda *a, **k: pytest.fail("new"))
    monkeypatch.setattr(ocr, "extract_image", lambda page: pytest.fail("extracted"))
    monkeypatch.setattr(pytesseract, "image_to_string", image_to_string)
    monkeypatch.setattr(settings, "OCR_PREPROCESS", False)

    assert read(scan) == "ab"
    [(image, options)] = calls
    assert image.width == pytest.approx(595 / 72 * 200, abs=2)
    assert options == {"lang": "eng", "timeout": 60}


# --- Orientation and skew ---


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_page_is_turned(tesseract, monkeypatch, degrees):
    monkeypatch.setattr(ocr_image, "straighten", lambda image: image)
    upright = draw_words()
    tesseract.rotation = (degrees, 5.0)
    # Pillow counts counterclockwise, so this image needs to be turned clockwise.
    image = upright.rotate(degrees, expand=True)
    size = (842, 595) if degrees != 180 else (595, 842)

    extract_error(make_pdf(image, size=size))

    assert tesseract.configs.count("osd") == 1
    for config, seen, _ in tesseract.calls[2:]:
        seen = np.asarray(seen.resize(upright.size), dtype=int)
        assert np.abs(seen - np.asarray(upright)).mean() < 8, config


@pytest.mark.parametrize(
    "rotation",
    [None, (0, 9.0), (90, 0.5), (45, 9.0), RuntimeError("timeout"), KeyError("rotate"),
     pytesseract.TesseractError(1, "tessdata/osd.traineddata is missing")],
)
def test_orientation_is_not_changed(tesseract, scan, rotation):
    tesseract.rotation = rotation

    assert extract_error(scan) == NO_TEXT
    assert all(image.height > image.width for _, image, _ in tesseract.calls)


def test_orientation_is_checked_if_the_text_is_doubtful(tesseract, scan):
    tesseract.rotation = (180, 5.0)
    tesseract.answers = [(TEXT, 50), "A completely different text"]

    assert read(scan) == "A completely different text"
    assert tesseract.configs == ["", "osd", "--psm 6"]


def test_doubtful_text_is_kept_if_turning_does_not_help(tesseract, scan):
    tesseract.rotation = (180, 5.0)
    tesseract.answers = [(TEXT, 50)]

    assert read(scan) == TEXT
    assert tesseract.configs.count("osd") == 1


def test_skew_is_corrected_once(tesseract, scan, monkeypatch):
    calls = []
    original = ocr_image.straighten

    def straighten(image):
        calls.append(image)
        return original(image)

    monkeypatch.setattr(ocr_image, "straighten", straighten)
    monkeypatch.setattr(settings, "OCR_MAX_ATTEMPTS_PER_PAGE", 4)
    extract_error(scan)

    assert len(calls) == 1
    # All attempts but the first get the same image, in black and white.
    images = [image for config, image, _ in tesseract.calls if config not in ("", "osd")]
    assert len(images) == 3
    assert all(image is images[0] for image in images)
    assert set(np.unique(np.asarray(images[0]))) == {0, 255}


@pytest.mark.parametrize("angle", [-9, -4, -1, 0, 1, 4, 9])
def test_find_skew(angle):
    image = ocr_image.binarize(draw_words(angle))

    assert ocr_image.find_skew(image) == pytest.approx(-angle, abs=0.5)


def test_straight_image_is_not_touched():
    image = draw_words()

    assert ocr_image.straighten(image) is image


# --- Words ---


def test_confidence_and_garbage():
    data = to_data("good | -- ~~ eeee LLLLL 1111 a-b £5 I")
    data["conf"][-1] = 12

    assert ocr_text.read(data, 40).text == "good 1111 a-b £5"


@pytest.mark.parametrize(
    ("text", "confidence", "expected"),
    [
        ("a b c d", 50, ""),
        ("a b c d", 90, "a b c d"),  # for example, letters in the boxes of a form
        ("word a b c word", 50, "word word"),
        ("word a b word", 50, "word a b word"),
        ("1 2 3 4", 50, "1 2 3 4"),
    ],
)
def test_single_letters(text, confidence, expected):
    assert ocr_text.read(to_data(text, confidence), 40).text == expected


def test_lines_and_paragraphs():
    data = to_data("a1 b2 c3 d4")
    data["line_num"] = [0, 1, 1, 2, 1]
    data["par_num"] = [1, 1, 1, 1, 2]

    assert ocr_text.read(data, 40).text == "a1 b2\nc3\n\nd4"


@pytest.mark.parametrize("data", [{}, to_data("")])
def test_no_words(data):
    result = ocr_text.read(data, 40)

    assert (result.text, result.score, result.is_usable) == ("", 0, False)


# --- Images ---


@pytest.mark.parametrize("page_rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_embedded_image_looks_like_the_page(rotate, page_rotation):
    image = Image.new("RGB", (120, 170), "white")
    image.paste("black", (10, 10, 60, 30))
    image.paste("blue", (10, 100, 30, 160))
    size = (600, 850) if rotate % 180 == 0 else (850, 600)
    page = open_page(make_pdf(image, size, rotate, page_rotation))

    extracted = ocr.extract_image(page)
    rendered = ocr.render(page, 72)

    assert sorted(extracted.size) == [120, 170]  # the original resolution
    difference = np.asarray(extracted.resize(rendered.size), int) - np.asarray(rendered)
    assert np.abs(difference).mean() < 4


def add_text(page):
    page.insert_text((72, 100), "Stamp")


def add_line(page):
    page.draw_line((0, 0), (100, 100))


def add_note(page):
    page.add_text_annot((100, 100), "Note")


def add_image(page):
    pixmap = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 20, 20))
    pixmap.clear_with(99)
    page.insert_image((0, 0, 50, 50), pixmap=pixmap)


@pytest.mark.parametrize("change", [add_text, add_line, add_note, add_image])
def test_other_pages_are_rendered(change):
    page = open_page(make_pdf(take_photo()))
    assert ocr.extract_image(page) is not None

    change(page)
    page = open_page(page.parent.tobytes())

    assert ocr.extract_image(page) is None


def test_invisible_text_does_not_matter():
    page = open_page(make_pdf(take_photo()))
    page.insert_text((72, 100), "From another OCR program", render_mode=3)

    assert ocr.extract_image(page) is not None


@pytest.mark.parametrize("rect", [(0, 0, 300, 842), (-900, 0, 595, 842)])
def test_image_must_fill_the_page(rect):
    assert ocr.extract_image(open_page(make_pdf(take_photo(), rect=rect))) is None


def test_text_pages_are_rendered_at_the_target_resolution(tesseract):
    tesseract.answers = [TEXT]

    read(make_scan(("text", "x")))

    [(_, image, _)] = tesseract.calls
    assert image.width == pytest.approx(595 / 72 * 300, abs=2)


@pytest.mark.parametrize(
    ("width", "expected"),
    [(400, 1600), (620, 2480), (1240, 2480), (2480, 2480), (3000, 3000)],
)
def test_scale(width, expected):
    image = Image.new("L", (width, width * 842 // 595))

    for inches in (842 / 72, 100):  # A4, and a nonsensical size
        scale = ocr_image.find_scale(image, inches, 300)
        assert width * scale == pytest.approx(expected, rel=0.01)


def test_size_is_limited(tesseract, monkeypatch):
    monkeypatch.setattr(ocr_image, "MAX_PIXELS", 500_000)

    for width in (400, 1654):  # would be enlarged, and is too large to be extracted
        tesseract.calls.clear()
        extract_error(make_pdf(take_photo(width)))

        assert len(tesseract.calls) == 4
        for _, image, _ in tesseract.calls:
            # Rendering may add one pixel to each side.
            assert (image.width - 1) * (image.height - 1) <= 500_000


def test_turning_does_not_exceed_the_limits(monkeypatch):
    image = draw_words(5)
    monkeypatch.setattr(ocr_image, "MAX_PIXELS", image.width * image.height)

    turned = ocr_image.straighten(image)

    assert turned is not image
    assert turned.width * turned.height <= ocr_image.MAX_PIXELS


def test_largest_image_is_fast_enough():
    image = Image.effect_noise((5000, 5000), 50)
    start = time.monotonic()

    ocr_image.binarize(ocr_image.straighten(ocr_image.enhance(image)))

    assert time.monotonic() - start < 30


@pytest.mark.parametrize("size", [(1, 1), (1, 500), (500, 1), (9, 9)])
def test_tiny_images(tesseract, size):
    image = Image.new("L", size, 255)
    image.putpixel((0, 0), 0)

    assert extract_error(make_pdf(image)) == NO_TEXT
    assert tesseract.calls == []
    for step in (ocr_image.enhance, ocr_image.binarize, ocr_image.straighten):
        step(image)


@pytest.mark.parametrize("shade", [0, 120, 255])
def test_blank_images(tesseract, shade):
    image = Image.new("L", (600, 800), shade)
    noisy = ImageChops.add(image, Image.effect_noise((600, 800), 2), offset=-128)

    for image in (image, noisy):
        assert extract_error(make_pdf(image)) == NO_TEXT
        for step in (ocr_image.enhance, ocr_image.binarize, ocr_image.straighten):
            step(image)
    assert tesseract.calls == []


def test_enhance_removes_the_shadow():
    photo = take_photo().convert("L")
    assert photo.getpixel((5, 5)) < 90

    enhanced = np.asarray(ocr_image.enhance(photo))

    assert (enhanced > 250).mean() > 0.9
    assert (enhanced < 100).mean() > 0.005


def test_enhance_makes_light_text_dark():
    enhanced = np.asarray(ocr_image.enhance(ImageChops.invert(draw_words())))

    assert (enhanced > 200).mean() > 0.9


def test_threshold_separates_dark_from_light():
    image = Image.new("L", (100, 100), 200)
    image.paste(80, (0, 0, 50, 20))

    assert 80 <= ocr_image.find_threshold(image) < 200
    assert set(np.unique(np.asarray(ocr_image.binarize(image)))) == {0, 255}


@pytest.mark.parametrize(
    "values",
    [
        {"OCR_TARGET_DPI": 0},
        {"OCR_MIN_CONFIDENCE": 101},
        {"OCR_MAX_ATTEMPTS_PER_PAGE": 0},
        {"OCR_MAX_ATTEMPTS_PER_PAGE": 5},
    ],
)
def test_invalid_settings(values):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)


# --- With the real Tesseract ---


def found_words(data):
    try:
        text = read(data)
    except Exception as exc:
        assert str(exc) == NO_TEXT
        return 0
    return len(set(WORDS) & set(text.lower().split()))


@pytest.fixture
def attempts(monkeypatch):
    configs = []
    for name in ("image_to_data", "image_to_osd"):

        def call(*args, original=getattr(pytesseract, name), **kwargs):
            configs.append(kwargs["config"])
            return original(*args, **kwargs)

        monkeypatch.setattr(pytesseract, name, call)
    return configs


@real
def test_real_photo(real_tesseract, monkeypatch):  # noqa: F811
    data = make_pdf(take_photo())
    with_preprocessing = found_words(data)
    monkeypatch.setattr(settings, "OCR_PREPROCESS", False)
    without = found_words(data)

    assert with_preprocessing >= 0.7 * len(WORDS)
    assert without <= 0.5 * with_preprocessing


@real
@pytest.mark.parametrize("degrees", [0, 90, 180, 270])
def test_real_scan(real_tesseract, attempts, degrees):  # noqa: F811
    size = (595, 842) if degrees % 180 == 0 else (842, 595)
    image = draw_words().rotate(degrees, expand=True)

    assert found_words(make_pdf(image, size)) >= 0.9 * len(WORDS)
    if degrees == 0:
        assert attempts == [""]


@real
def test_real_blank_page(real_tesseract):  # noqa: F811
    assert extract_error(make_pdf(Image.new("L", (800, 1100), 240))) == NO_TEXT
    dirty = Image.new("L", (800, 1100), 240)
    dirty.paste(90, (100, 100, 106, 105))
    dirty.paste(150, (500, 900, 503, 910))
    assert extract_error(make_pdf(dirty)) == NO_TEXT

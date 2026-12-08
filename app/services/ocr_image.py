"""Prepares images for OCR: photos of paper are tilted, badly lit and small.

The memory and time of each step depend on the number of pixels, which is limited to MAX_PIXELS.
"""

import math

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

# A PDF can claim to have pages of any size, so limit the memory that one page needs.
MAX_PIXELS = 25_000_000  # A4 at 200 DPI has 4 million
MAX_SIDE = 20_000  # Tesseract refuses more than 32,767

MIN_SIDE = 10  # nothing smaller can be read
MAX_UPSCALE = 4
PAPER_INCHES = 11.7  # the longer side of A4

MIN_CONTRAST = 16  # below this difference between the lightest and the darkest, it's blank
BACKGROUND_SHRINK = 8
CHUNK_ROWS = 256

MAX_SKEW = 10.0  # degrees
MIN_SKEW = 0.3
SKEW_SIDE = 1000  # the skew is measured in a small copy


def fit_scale(width: float, height: float, scale: float) -> float:
    """Reduce the scale until the result is within the limits."""
    return min(
        scale, math.sqrt(MAX_PIXELS / (width * height)), MAX_SIDE / max(width, height)
    )


def resize(image: Image.Image, scale: float) -> Image.Image:
    size = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
    return image if size == image.size else image.resize(size, Image.Resampling.LANCZOS)


def is_readable(image: Image.Image) -> bool:
    """False if it's too small or (almost) a single color."""
    if min(image.size) < MIN_SIDE:
        return False
    darkest, lightest = image.filter(ImageFilter.BoxBlur(1)).getextrema()
    return lightest - darkest >= MIN_CONTRAST


def find_scale(image: Image.Image, page_inches: float, target_dpi: int) -> float:
    """Return how much to enlarge the image. page_inches is the page's longer side.

    Some programs make pages of a meter or more from photos. Nobody photographs paper of that
    size, so assume A4 then.
    """
    dpi = max(image.size) / min(page_inches, PAPER_INCHES)
    scale = min(max(target_dpi / dpi, 1), MAX_UPSCALE)
    return fit_scale(*image.size, scale)


def enhance(image: Image.Image, scale: float = 1) -> Image.Image:
    """Return a gray image with dark text on a flat, white background."""
    image = resize(image.convert("L"), scale)
    if has_light_text(image):
        image = ImageChops.invert(image)
    # Contrast only after this: it would make the shadows darker.
    image = flatten_background(image)
    image = image.filter(ImageFilter.MedianFilter(3))  # removes noise
    image = ImageOps.autocontrast(image, cutoff=0.2)
    image = whiten(image)
    return image.filter(ImageFilter.UnsharpMask(radius=2, percent=80, threshold=3))


def has_light_text(image: Image.Image) -> bool:
    """Text covers less than the background, so it's whatever stands out from its surroundings."""
    if find_brightness(image, 0.5) > 128:
        return False
    small = image.copy()
    small.thumbnail((1000, 1000))
    around = small.filter(ImageFilter.GaussianBlur(20))
    difference = np.asarray(small, np.float32) - np.asarray(around, np.float32)
    return float(np.mean(difference**3)) > 0


def find_brightness(image: Image.Image, share: float) -> int:
    """Return the brightness that this share of the pixels doesn't exceed."""
    counts = np.cumsum(image.histogram())
    return int(np.searchsorted(counts, counts[-1] * share))


def whiten(image: Image.Image) -> Image.Image:
    """Make the background white, including its noise, which would look like text."""
    threshold = find_threshold(image)
    paper = find_brightness(image, 0.5)
    noise = find_brightness(image, 0.84) - paper  # about one standard deviation
    white = min(threshold + 0.6 * (paper - threshold), paper - 3 * noise)
    if white < 1:
        return image
    return image.point([min(255, int(value * 255 / white)) for value in range(256)])


def flatten_background(image: Image.Image) -> Image.Image:
    """Remove shadows and tints: divide by a copy that is too blurred to have any text."""
    small = image.reduce(BACKGROUND_SHRINK)
    small = small.filter(ImageFilter.MaxFilter(3))  # thins out the text
    small = small.filter(ImageFilter.GaussianBlur(max(small.size) / 40))
    background = small.resize(image.size, Image.Resampling.BILINEAR)

    pixels, light = np.asarray(image), np.asarray(background)
    result = np.empty_like(pixels)
    for start in range(0, len(pixels), CHUNK_ROWS):  # to save memory
        rows = slice(start, start + CHUNK_ROWS)
        ratio = pixels[rows].astype(np.uint32) * 255 // np.maximum(light[rows], 1)
        result[rows] = np.minimum(ratio, 255)
    return Image.fromarray(result)


def binarize(image: Image.Image) -> Image.Image:
    """Make each pixel of a gray image black or white. It stays in mode "L"."""
    threshold = find_threshold(image)
    return image.point([0] * (threshold + 1) + [255] * (255 - threshold))


def find_threshold(image: Image.Image) -> int:
    """Otsu's method: separate dark and light pixels so that both groups are uniform."""
    counts = np.array(image.histogram(), dtype=np.float64)
    below = np.cumsum(counts)
    above = below[-1] - below
    sums = np.cumsum(counts * np.arange(256))
    with np.errstate(divide="ignore", invalid="ignore"):
        distance = sums / below - (sums[-1] - sums) / above
        variance = np.nan_to_num(below * above * distance**2)
    return int(np.argmax(variance))


def find_skew(image: Image.Image) -> float:
    """Return by how many degrees to turn a black and white image counterclockwise.

    If the lines of text are horizontal, rows of pixels are either full of ink or empty. So try
    some angles, and take the one with the sharpest changes from row to row.
    """
    small = ImageChops.invert(image)
    small.thumbnail((SKEW_SIDE, SKEW_SIDE))

    def sharpness(angle: float) -> float:
        turned = small.rotate(angle, Image.Resampling.BILINEAR)  # the corners become 0
        rows = np.asarray(turned).sum(axis=1, dtype=np.float64)
        return float(np.sum(np.diff(rows) ** 2))

    coarse = max(np.arange(-MAX_SKEW, MAX_SKEW + 1, 1.0), key=sharpness)
    angle = max(coarse + np.arange(-0.75, 1, 0.25), key=sharpness)
    angle = float(np.clip(angle, -MAX_SKEW, MAX_SKEW))
    if abs(angle) < MIN_SKEW or sharpness(angle) < 1.05 * sharpness(0):
        return 0.0
    return angle


def straighten(image: Image.Image) -> Image.Image:
    """Correct a small tilt of a gray image."""
    angle = find_skew(binarize(image))
    if not angle:
        return image
    turned = image.rotate(
        angle, Image.Resampling.BICUBIC, expand=True, fillcolor=255
    )
    return resize(turned, fit_scale(*turned.size, 1))

"""Scan-only italic detection: word-level ink-slant classification.

Tesseract tells us *what* a word says but never what it looks like, so italic
runs on scanned pages are otherwise lost.  This module recovers a coarse style
signal from the pixels: italic stems lean, roman stems stand up straight.

Method (per word box), a one-dimensional deskew search:

1. crop the word from the rendered page, convert to grayscale, binarize ink
   (gray < ``INK_LEVEL``);
2. for each candidate slant *s*, shear the ink points (x' = x - s * y) and
   histogram them into 1 px columns;
3. score the shear by column concentration ``sum(h**2) / n`` — when the shear
   matches the glyph slant, the stems stack into a few tall columns and the
   score peaks;
4. the argmax over a coarse grid, refined on a fine grid, is the word's slant.
   Right-leaning italic gives a negative slope (x shrinks as y grows), roman
   sits at ~0.

A peak alone is not enough: short words made of diagonals ("was", "one") and
antialiased stems can tilt the argmax far from zero on a nearly flat landscape.
So a word only counts as italic when the peak also *beats upright reading* by
``MIN_GAIN`` — that gate is what keeps body text clean.

The measurements below are reproduced by ``tests/test_ocr_enrichment.py``,
which is the source of truth for this classifier: synthetic bar images pin the
mechanics, and a page rendered with real system fonts at 11 pt is scored
end-to-end (the test asserts this threshold sits inside the measured gap
between roman and italic words).  Roman words peak at 0.000-0.02 with gain
1.00-1.08, italic at -0.15 to -0.25 with gain 1.14-1.17.  A per-row
ink-centroid regression was tried first and rejected — the centroid of a whole
word is dominated by which letters have ascenders, not by stem slant, so
upright words scored up to |0.78|.

Words with too little ink (``MIN_INK`` pixels), fewer than ``MIN_ROWS`` usable
rows, or fewer than ``MIN_CHARS`` characters are not measurable and are
reported roman (False): losing the italics of a two-letter word is much cheaper
than italicising body text.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PIL import Image

try:  # optional accelerator; the pure-Python path gives the same answers
    import numpy as _np
except ImportError:  # pragma: no cover - only on numpy-less installs
    _np = None

INK_LEVEL = 128
# Chosen empirically: see module docstring and tests/test_ocr_enrichment.py
SLOPE_THRESHOLD = 0.10
MIN_GAIN = 1.12
MIN_INK = 25
MIN_ROWS = 4
MIN_CHARS = 3
COARSE_STEP = 0.05
COARSE_LIMIT = 0.45
FINE_STEP = 0.01


@dataclass(frozen=True)
class Slant:
    """Ink-slant measurement for one word box."""

    slope: float = 0.0
    gain: float = 1.0
    ink: int = 0
    rows: int = 0

    @property
    def measurable(self) -> bool:
        return self.ink >= MIN_INK and self.rows >= MIN_ROWS

    def is_italic(self, threshold: float = SLOPE_THRESHOLD,
                  min_gain: float = MIN_GAIN) -> bool:
        """The italic rule, in one place: measurable, leaning, and peaking.

        *threshold* is the minimum ``|slope|``; *min_gain* is how much the
        argmax must beat upright reading.  Every caller (``is_italic``,
        ``italic_vote``) goes through here.
        """
        return (self.measurable
                and abs(self.slope) > threshold
                and self.gain >= min_gain)

    @property
    def italic(self) -> bool:
        """``is_italic()`` with the module defaults."""
        return self.is_italic()


def to_gray(img: Image.Image) -> Image.Image:
    """Return an L-mode view of *img* (a no-op, not a copy, when already L)."""
    if img.mode == "L":
        return img
    return img.convert("L")


def _crop(img: Image.Image, box) -> Image.Image | None:
    """Crop *box* = (x, y, w, h) in pixels, clamped to the image; None if tiny."""
    try:
        x, y, w, h = (int(round(float(v))) for v in box)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    iw, ih = img.size
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(iw, x + w), min(ih, y + h)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return img.crop((x0, y0, x1, y1))


def _ink_columns(crop: Image.Image, ink_level: int) -> tuple[Any, Any, int]:
    """Ink pixel coordinates inside *crop* as (xs, ys), plus the crop height in rows.

    With numpy the two coordinate sequences are ndarrays; otherwise plain lists.
    """
    w, h = crop.size
    if _np is not None:
        arr = _np.asarray(crop, dtype=_np.uint8) < ink_level
        ys, xs = _np.nonzero(arr)
        return xs, ys, h
    px = crop.load()
    pts = [(xx, yy) for yy in range(h) for xx in range(w) if px[xx, yy] < ink_level]  # type: ignore[index]
    return [p[0] for p in pts], [p[1] for p in pts], h


def _usable_rows(ys: Any, height: int) -> int:
    """Rows of the crop holding at least two ink pixels."""
    if _np is not None and isinstance(ys, _np.ndarray):
        return int((_np.bincount(ys, minlength=height) >= 2).sum())
    counts = [0] * height
    for y in ys:
        counts[y] += 1
    return sum(1 for c in counts if c >= 2)


def _concentration(xs: Any, ys: Any, slant: float) -> float:
    """``sum(h**2)/n`` for ink sheared by *slant* and binned into 1 px columns.

    *xs*/*ys* are already-arrays on the numpy path; ``asarray`` is a no-op there,
    so the conversion cost is paid once per word, not once per candidate slant.
    """
    n = len(xs)
    if not n:
        return 0.0
    if _np is not None:
        xa = xs if isinstance(xs, _np.ndarray) else _np.asarray(xs)
        ya = ys if isinstance(ys, _np.ndarray) else _np.asarray(ys)
        bins = _np.rint(xa - slant * ya).astype(_np.int64)
        counts = _np.bincount(bins - bins.min())
        return float((counts * counts).sum() / n)
    hist: dict[int, int] = {}
    for x, y in zip(xs, ys):
        k = int(round(x - slant * y))
        hist[k] = hist.get(k, 0) + 1
    return sum(v * v for v in hist.values()) / float(n)


def measure(img: Image.Image, box, ink_level: int = INK_LEVEL) -> Slant:
    """Measure the ink slant of the word inside *box* = (x, y, w, h) in pixels."""
    crop = _crop(to_gray(img), box)
    if crop is None:
        return Slant()
    xs, ys, h = _ink_columns(crop, ink_level)
    ink = len(xs)
    rows = _usable_rows(ys, h)
    if ink < MIN_INK or rows < MIN_ROWS:
        return Slant(0.0, 1.0, ink, rows)
    best_s = 0.0
    best_v = -1.0
    steps = int(round(COARSE_LIMIT / COARSE_STEP))
    for i in range(-steps, steps + 1):
        s = round(i * COARSE_STEP, 4)
        v = _concentration(xs, ys, s)
        if v > best_v:
            best_v, best_s = v, s
    fine = int(round(COARSE_STEP / FINE_STEP))
    for i in range(-fine, fine + 1):
        s = round(best_s + i * FINE_STEP, 4)
        v = _concentration(xs, ys, s)
        if v > best_v:
            best_v, best_s = v, s
    upright = _concentration(xs, ys, 0.0)
    gain = (best_v / upright) if upright > 0 else 1.0
    return Slant(best_s, gain, ink, rows)


def is_italic(img: Image.Image, box, text: str | None = None,
              threshold: float = SLOPE_THRESHOLD, min_gain: float = MIN_GAIN) -> bool:
    """True when the word inside *box* looks italic.  *text* is the OCR'd word."""
    if text is not None and len(text.strip()) < MIN_CHARS:
        return False
    return measure(img, box).is_italic(threshold, min_gain)


def italic_vote(img: Image.Image, words: list[dict],
                threshold: float = SLOPE_THRESHOLD,
                min_gain: float = MIN_GAIN) -> tuple[bool, int, int]:
    """Line-level decision: majority vote over the measurable words.

    *words* entries need ``t`` (text) and ``box`` = (x, y, w, h) in pixels.
    Returns ``(is_italic, italic_votes, measurable_words)``; a line with no
    measurable word is roman.  Short words neither vote nor count.
    """
    italic = 0
    measurable = 0
    for wd in words:
        box = wd.get("box")
        if not box:
            continue
        if len((wd.get("t") or "").strip()) < MIN_CHARS:
            continue
        s = measure(img, box)
        if not s.measurable:
            continue
        measurable += 1
        if s.is_italic(threshold, min_gain):
            italic += 1
    return (measurable > 0 and italic * 2 > measurable), italic, measurable


def line_is_italic(img: Image.Image, words: list[dict],
                   threshold: float = SLOPE_THRESHOLD,
                   min_gain: float = MIN_GAIN) -> bool:
    """Convenience wrapper around :func:`italic_vote`."""
    return italic_vote(img, words, threshold=threshold, min_gain=min_gain)[0]

"""Figure extraction from scanned page renders.

The OCR stage throws the page away once it has the words, so every scanned
plate, drawing and frontispiece upstream of it is lost: a scan has no image
xrefs to extract (the "image" is one background raster covering the whole
page) and the printed illustrations are just ink.

This module finds that ink.  Method, deliberately coarse and cheap:

1. binarise the render (gray < ``FIGURE_INK_LEVEL`` is ink);
2. punch out every tesseract word box, dilated by ``DILATE`` pixels, so the
   remaining ink is ink that no word claimed — drawings, rules, ornaments;
3. bin the rest into a ``CELL``-pixel grid and mark cells whose ink fraction
   clears ``INK_FRACTION`` (isolated scan speckle never fills a cell);
4. flood the marked cells (8-connected) into regions, then merge regions whose
   boxes sit within ``MERGE_GAP`` of each other so the pieces of one drawing
   become one figure;
5. bbox what is left, drop anything under ``MIN_SHARE`` of the page, and crop
   the region out of the render as PNG.

A full-page plate — a frontispiece or colour plate printed to the margins —
comes out as one region covering the page.  Nothing insets a region, so its
crop box is the ink's bounding box and a full-bleed plate crops to the whole
page; that is the point, since :mod:`reflow.layout` keeps ``figure`` on a text
page.  :class:`reflow.model.ImageRef` therefore carries a ``kind`` (``figure``
here, ``substrate`` for a page-wide raster lifted by :mod:`reflow.read`).

Coordinates come back in PDF points (top-left origin), the same convention
:mod:`reflow.read` uses, so :func:`reflow.layout.assemble` can interleave
figures with text lines by y without knowing they came from pixels.
"""
from __future__ import annotations

import io
import math
from collections import deque
from typing import Sequence

from PIL import Image, ImageChops, ImageDraw

from .italics import to_gray
from .model import ImageRef

# Deliberately stricter than italics.INK_LEVEL (128): slant measurement wants
# every antialiased glyph pixel, whereas a figure mask wants solid ink only.
FIGURE_INK_LEVEL = 160  # gray below this counts as ink
DILATE = 3           # px of slack around every word box
CELL = 14            # grid cell, px
INK_FRACTION = 0.06  # share of a cell that must be ink for the cell to count
MERGE_GAP = CELL     # regions closer than this (px) are one figure
MIN_SHARE = 0.02     # smallest figure, as a share of the page area
MAX_REGIONS = 8      # keeps a noisy scan from producing dozens of slivers
# A scan's page-edge shadow — a dark strip down the spine gutter or the outer
# margin — survives the word punch-out as a tall, narrow region hugging one
# side of the page.  Such a band is scene furniture, not art: drop it when it
# touches exactly ONE vertical page edge (a plate that bleeds off both is real)
# and runs at least this share of the page height.  The area ceiling protects
# genuine art printed to one margin: a region covering EDGE_BAND_MAX_SHARE of
# the page is a plate, not a shadow line.
EDGE_BAND_HEIGHT = 0.60     # full-height strip, as a share of page height
EDGE_BAND_MAX_SHARE = 0.30  # above this page share a one-edge region is kept


def find_regions(
    img: Image.Image,
    boxes: Sequence[Sequence[float]],
    *,
    ink_level: int = FIGURE_INK_LEVEL,
    dilate: int = DILATE,
    cell: int = CELL,
    ink_fraction: float = INK_FRACTION,
    merge_gap: int = MERGE_GAP,
    min_share: float = MIN_SHARE,
    max_regions: int = MAX_REGIONS,
) -> list[tuple[int, int, int, int]]:
    """Non-text ink regions of *img*, as pixel boxes ``(x0, y0, x1, y1)``.

    *boxes* are word boxes ``(left, top, width, height)`` in pixels — exactly
    what :func:`reflow.ocr._words_by_line` keeps.  Regions are min-area
    filtered and returned in reading order (top-to-bottom, then left-to-right).
    """
    iw, ih = img.size
    if iw < cell or ih < cell:
        return []
    mask = _ink_outside_boxes(img, boxes, ink_level=ink_level, dilate=dilate)
    cells = _marked_cells(mask, cell=cell, ink_fraction=ink_fraction)
    regions = _regions(cells, cell=cell, merge_gap=merge_gap)

    page_area = float(iw * ih)
    edge_tol = max(1, cell)  # boxes are cell-quantised, so one cell of slack
    kept = []
    for x0, y0, x1, y1 in regions:
        x1, y1 = min(x1, iw), min(y1, ih)
        if (x1 - x0) * (y1 - y0) < min_share * page_area:
            continue
        if _edge_band((x0, y0, x1, y1), iw, ih, tol=edge_tol):
            continue
        kept.append((x0, y0, x1, y1))
    kept.sort(key=lambda b: (b[1] // cell, b[0]))
    if max_regions and len(kept) > max_regions:
        kept = sorted(kept, key=lambda b: -((b[2] - b[0]) * (b[3] - b[1])))[:max_regions]
        kept.sort(key=lambda b: (b[1] // cell, b[0]))
    return kept


def extract_figures(
    img: Image.Image,
    boxes: Sequence[Sequence[float]],
    page_w: float,
    page_h: float,
    page_no: int = 0,
    **kwargs,
) -> list[ImageRef]:
    """Crop the figure regions of a page render into ``kind="figure"`` refs.

    *page_w*/*page_h* are the page size in PDF points; the render is mapped
    back onto them per axis, so the caller's DPI does not have to be exact.
    """
    if img.width <= 0 or img.height <= 0:
        return []
    if not (_usable_size(page_w) and _usable_size(page_h)):
        raise ValueError(
            f"page size must be positive and finite, got {page_w!r} x {page_h!r}"
        )
    page_w = float(page_w)
    page_h = float(page_h)
    sx = page_w / img.width
    sy = page_h / img.height
    refs: list[ImageRef] = []
    for idx, (x0, y0, x1, y1) in enumerate(find_regions(img, boxes, **kwargs)):
        crop = img.crop((x0, y0, x1, y1))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        refs.append(
            ImageRef(
                xref=_figure_xref(page_no, idx),
                ext="png",
                bytes_=buf.getvalue(),
                x0=round(x0 * sx, 2),
                y0=round(y0 * sy, 2),
                x1=round(x1 * sx, 2),
                y1=round(y1 * sy, 2),
                page_no=page_no,
                kind="figure",
            )
        )
    return refs


# ---------------------------------------------------------------- internals

def _usable_size(value: float) -> bool:
    """True for a real, positive, finite page dimension."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(v) and v > 0.0


def _edge_band(box: tuple[int, int, int, int], iw: int, ih: int, *,
               tol: int) -> bool:
    """Is *box* a scan-edge / gutter shadow strip rather than a figure?

    True only for a strip that hugs exactly ONE vertical page edge (left or
    right) and runs at least ``EDGE_BAND_HEIGHT`` of the page.  A plate that
    bleeds off both margins touches both edges and is never a band, and a
    one-edge region covering ``EDGE_BAND_MAX_SHARE`` of the page is kept: that
    is art printed to one margin, not a shadow line.
    """
    x0, y0, x1, y1 = box
    touches_left = x0 <= tol
    touches_right = x1 >= iw - tol
    if touches_left == touches_right:
        return False
    if y1 - y0 < EDGE_BAND_HEIGHT * ih:
        return False
    return (x1 - x0) * (y1 - y0) < EDGE_BAND_MAX_SHARE * iw * ih


def _figure_xref(page_no: int, idx: int) -> int:
    """Negative xref: figure crops have no PDF object, and must not collide."""
    # stride 100 per page, so idx must stay below it; MAX_REGIONS (8) bounds idx
    assert 0 <= idx < 100 and MAX_REGIONS < 100, (idx, MAX_REGIONS)
    return -(page_no * 100 + idx + 1)


def _ink_outside_boxes(
    img: Image.Image,
    boxes: Sequence[Sequence[float]],
    *,
    ink_level: int,
    dilate: int,
) -> Image.Image:
    """Ink mask with every word box (dilated) punched out."""
    gray = to_gray(img)
    ink = gray.point(lambda v: 255 if v < ink_level else 0)
    if not boxes:
        return ink
    claimed = Image.new("L", gray.size, 0)
    draw = ImageDraw.Draw(claimed)
    iw, ih = gray.size
    for box in boxes:
        try:
            left, top, width, height = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        if not all(map(math.isfinite, (left, top, width, height))):
            continue
        if width <= 0 or height <= 0:
            continue
        # Clamp each edge, then drop the rect if clamping inverted it: a box
        # whose near edge is inside the render and whose far edge is outside
        # (e.g. (1560, 60, 280, 18) on a 1538x2300 render) clamps to x1 < x0,
        # and ImageDraw.rectangle raises ValueError on that.
        x0 = max(0, left - dilate)
        y0 = max(0, top - dilate)
        x1 = min(iw - 1, left + width + dilate)
        y1 = min(ih - 1, top + height + dilate)
        if x1 <= x0 or y1 <= y0:
            continue
        draw.rectangle([x0, y0, x1, y1], fill=255)
    return ImageChops.subtract(ink, claimed)


def _marked_cells(mask: Image.Image, *, cell: int, ink_fraction: float) -> set[tuple[int, int]]:
    """Grid cells of *mask* whose mean ink clears *ink_fraction*."""
    cols = (mask.width + cell - 1) // cell
    rows = (mask.height + cell - 1) // cell
    padded = Image.new("L", (cols * cell, rows * cell), 0)
    padded.paste(mask, (0, 0))
    # BOX averaging makes every output pixel the mean of exactly one cell
    grid = padded.resize((cols, rows), Image.Resampling.BOX)
    threshold = ink_fraction * 255.0
    data = grid.tobytes()
    marked: set[tuple[int, int]] = set()
    for r in range(rows):
        base = r * cols
        for c in range(cols):
            if data[base + c] >= threshold:
                marked.add((c, r))
    return marked


def _regions(cells: set[tuple[int, int]], *, cell: int,
             merge_gap: int) -> list[tuple[int, int, int, int]]:
    """Flood 8-connected cells into boxes, then merge boxes that nearly touch."""
    boxes: list[tuple[int, int, int, int]] = []
    unseen = set(cells)
    while unseen:
        start = unseen.pop()
        queue = deque([start])
        c0 = c1 = start[0]
        r0 = r1 = start[1]
        while queue:
            c, r = queue.popleft()
            c0, c1 = min(c0, c), max(c1, c)
            r0, r1 = min(r0, r), max(r1, r)
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    nb = (c + dc, r + dr)
                    if nb in unseen:
                        unseen.remove(nb)
                        queue.append(nb)
        boxes.append((c0 * cell, r0 * cell, (c1 + 1) * cell, (r1 + 1) * cell))
    return _merge(boxes, merge_gap)


def _merge(boxes: list[tuple[int, int, int, int]], gap: int) -> list[tuple[int, int, int, int]]:
    """Union boxes whose edges are within *gap* px of each other."""
    merged = list(boxes)
    changed = True
    while changed:
        changed = False
        out: list[tuple[int, int, int, int]] = []
        for box in merged:
            for i, other in enumerate(out):
                if _near(box, other, gap):
                    out[i] = (min(box[0], other[0]), min(box[1], other[1]),
                              max(box[2], other[2]), max(box[3], other[3]))
                    changed = True
                    break
            else:
                out.append(box)
        merged = out
    return merged


def _near(a: tuple[int, int, int, int], b: tuple[int, int, int, int], gap: int) -> bool:
    return not (a[2] + gap < b[0] or b[2] + gap < a[0]
                or a[3] + gap < b[1] or b[3] + gap < a[1])

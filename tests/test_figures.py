"""Scanned figures: region extraction, kind tagging, layout and EPUB wiring.

Layers:

1. ``reflow.figures`` on synthetic PIL pages — a framed drawing among text
   lines, a text-only page, a speck, a full-page plate, two drawings — so the
   extractor's correctness does not depend on tesseract.
2. ``read`` vs ``figures`` kind tagging and the LAYOUT rule that only
   ``substrate`` is dropped on a text page.  A full-page **figure** must
   survive; the identical box tagged ``substrate`` must not.
3. The OCR stage end to end: a synthetic "scan" PDF (drawn text + an embedded
   drawing) pushed through ``convert(..., force_ocr=True)`` must produce an
   EPUB whose chapter holds an ``<img>`` and whose media is a real PNG.

Run: env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_figures.py
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pymupdf  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from reflow import figures, layout, ocr, read  # noqa: E402
from reflow.model import ImageRef, Line, Page, Span  # noqa: E402
from reflow.pipeline import convert  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {detail}")


# ------------------------------------------------------------------ fixtures

def page_with_text(n_lines: int = 8, w: int = 600, h: int = 800):
    """White page of 'text' bars; returns (image, word boxes)."""
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    boxes = []
    for i in range(n_lines):
        y = 50 + i * 30
        d.rectangle([60, y, 300, y + 12], fill=0)
        boxes.append((60, y, 241, 12))
    return img, boxes


def add_drawing(img: Image.Image, box) -> None:
    """A framed, hatched drawing inside *box* — ink no word box claims."""
    x0, y0, x1, y1 = box
    d = ImageDraw.Draw(img)
    d.rectangle([x0, y0, x1, y1], outline=0, width=5)
    steps = max(2, (y1 - y0) // 22)
    for i in range(steps):
        yy = y0 + 14 + i * (y1 - y0 - 20) // steps
        d.line([x0 + 16, yy, x1 - 16, yy + 6], fill=0, width=3)


def fill(img: Image.Image, box) -> None:
    ImageDraw.Draw(img).rectangle(list(box), fill=0)


# ----------------------------------------------------- 1. region extraction

def test_regions():
    print("[figures: region extraction]")
    img, boxes = page_with_text()
    add_drawing(img, (200, 400, 420, 620))
    regions = figures.find_regions(img, boxes)
    check("one drawing -> exactly one region", len(regions) == 1, str(regions))
    if regions:
        x0, y0, x1, y1 = regions[0]
        check("region covers the drawing", x0 <= 200 and y0 <= 400 and x1 >= 420 and y1 >= 620,
              str(regions[0]))
        check("region does not swallow the text block", y0 > 50 + 8 * 30 - 20, str(regions[0]))
        check("region is not the whole page",
              (x1 - x0) * (y1 - y0) < 0.9 * img.width * img.height, str(regions[0]))

    # text only: every stroke of ink is inside a word box
    clean, clean_boxes = page_with_text()
    check("text-only page: no regions", figures.find_regions(clean, clean_boxes) == [])

    # the boxes are dilated: glyph fringes just outside tesseract's boxes
    # (antialiasing, descender overshoot) stay text.  Isolate the punch-out by
    # dropping MIN_SHARE, so only the dilation can explain an empty result.
    fringe, fringe_boxes = page_with_text()
    fd = ImageDraw.Draw(fringe)
    for i in range(8):
        fd.rectangle([60, 64 + i * 30, 300, 65 + i * 30], fill=0)   # 2 px under each line
    check("dilated boxes claim the ink just outside them",
          figures.find_regions(fringe, fringe_boxes, min_share=0.0) == []
          and figures.find_regions(fringe, fringe_boxes, dilate=0, min_share=0.0) != [],
          str(figures.find_regions(fringe, fringe_boxes, dilate=0, min_share=0.0)))

    # a speck under MIN_SHARE is dropped
    speck, speck_boxes = page_with_text()
    fill(speck, (300, 700, 330, 730))   # 900 px of 480k = 0.2%
    check("speck below MIN_SHARE is dropped", figures.find_regions(speck, speck_boxes) == [])

    # full-page plate: nearly the whole render is ink, no words at all
    plate = Image.new("L", (600, 800), 255)
    add_drawing(plate, (20, 20, 580, 780))
    plate_regions = figures.find_regions(plate, [])
    check("full-page plate -> one region", len(plate_regions) == 1, str(plate_regions))
    if plate_regions:
        px0, py0, px1, py1 = plate_regions[0]
        plate_share = (px1 - px0) * (py1 - py0) / (600 * 800)
        check("plate region covers >=70% of the page (nothing insets it)",
              plate_share >= 0.70, f"{plate_share:.3f}")

    # a full-bleed render has no margin to crop: the region box IS the page box
    bleed = Image.new("L", (600, 800), 0)
    check("full-bleed plate region box equals the page box",
          figures.find_regions(bleed, []) == [(0, 0, 600, 800)],
          str(figures.find_regions(bleed, [])))

    # a word box whose near edge is inside the render but whose far edge is
    # outside (1538x2300 render, box (1560, 60, 280, 18)) used to clamp to
    # x0=1557, x1=1537 and make ImageDraw.rectangle raise ValueError, killing
    # the whole page conversion.
    big = Image.new("L", (1538, 2300), 255)
    fill(big, (200, 1200, 500, 1500))
    try:
        big_regions = figures.find_regions(big, [(1560, 60, 280, 18)])
    except Exception as exc:  # the crash this test exists to prevent
        check("off-page word box does not raise", False, f"{type(exc).__name__}: {exc}")
        big_regions = []
    else:
        check("off-page word box does not raise", True)
    check("extraction continues past an off-page box (region still found)",
          len(big_regions) == 1, str(big_regions))

    # two drawings -> two regions, in reading order (top to bottom)
    two, two_boxes = page_with_text()
    add_drawing(two, (120, 640, 340, 760))
    add_drawing(two, (200, 380, 420, 560))
    two_regions = figures.find_regions(two, two_boxes)
    check("two drawings -> two regions", len(two_regions) == 2, str(two_regions))
    check("regions are in reading order (top first)",
          len(two_regions) == 2 and two_regions[0][1] < two_regions[1][1], str(two_regions))


def test_scan_edge_bands():
    print("[figures: scan-edge shadow bands]")
    # A 1922 scan renders its page-edge shadow as a tall, narrow ink strip down
    # one side of the page (the spine gutter's is wide).  Vision check of the
    # Moby-Dick rebuild: all 253 "figures" were these bands, not art.
    img, boxes = page_with_text()
    add_drawing(img, (180, 400, 420, 620))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 9, img.height - 1], fill=30)                  # left edge
    d.rectangle([img.width - 40, 0, img.width - 1, img.height - 1], fill=30)  # gutter
    regions = figures.find_regions(img, boxes)
    check("edge bands + one drawing -> exactly one region", len(regions) == 1, str(regions))
    if len(regions) == 1:
        x0, y0, x1, y1 = regions[0]
        check("the surviving region is the mid-page drawing",
              x0 >= 100 and x1 <= img.width - 50, str(regions[0]))
        check("the drawing is not stretched to full page height",
              (y1 - y0) < 0.6 * img.height, str(regions[0]))

    # band alone on the page: it is the only ink, and it still is not a figure
    band = Image.new("L", (600, 800), 255)
    ImageDraw.Draw(band).rectangle([594, 0, 599, 799], fill=30)
    check("a lone right-edge shadow band yields no figure",
          figures.find_regions(band, []) == [], str(figures.find_regions(band, [])))

    # ... but a band that covers >= 30% of the page is art to the margins, not
    # shadow: keep it (protects a genuine large plate hugging one edge)
    big = Image.new("L", (600, 800), 255)
    fill(big, (380, 0, 599, 799))   # 36.7% of the page, touching the right edge
    big_regions = figures.find_regions(big, [])
    check("a tall wide one-edge region >= 30% of the page is kept",
          len(big_regions) == 1, str(big_regions))

    # extract_figures applies the same rule, so no PNG payload is built for it
    refs = figures.extract_figures(img, boxes, 600.0, 800.0, page_no=3)
    check("extract_figures returns only the drawing",
          len(refs) == 1, str([(r.x0, r.y0, r.x1, r.y1) for r in refs]))
    check("no ref hugs a page edge",
          all(r.x0 > 0 and r.x1 < 600.0 for r in refs),
          str([(r.x0, r.x1) for r in refs]))


# --------------------------------------------------- 2. ImageRefs from crops
def test_extract_figures():
    print("[figures: ImageRef crops]")
    img, boxes = page_with_text()
    add_drawing(img, (200, 400, 420, 620))
    # page is 300x400 pt, render is 600x800 px -> 0.5 pt/px
    refs = figures.extract_figures(img, boxes, 300.0, 400.0, page_no=7)
    check("one figure ref", len(refs) == 1, str([r.xref for r in refs]))
    if not refs:
        return
    ref = refs[0]
    region = figures.find_regions(img, boxes)[0]
    check("kind is 'figure'", ref.kind == "figure", ref.kind)
    check("png payload", ref.ext == "png" and ref.bytes_[:8] == b"\x89PNG\r\n\x1a\n", ref.ext)
    crop = Image.open(io.BytesIO(ref.bytes_))
    check("crop decodes and matches the region",
          crop.width == region[2] - region[0] and crop.height == region[3] - region[1],
          f"{crop.size} vs {region}")
    check("bbox is in PDF points (0.5 pt/px)",
          abs(ref.x0 - region[0] * 0.5) < 0.01 and abs(ref.y1 - region[3] * 0.5) < 0.01,
          f"{(ref.x0, ref.y0, ref.x1, ref.y1)} vs {region}")
    check("page_no carried", ref.page_no == 7)
    check("figure xref is unique and synthetic (negative)",
          ref.xref < 0 and len({r.xref for r in refs}) == len(refs), str(ref.xref))

    # two pages must not collide in the image store
    other = figures.extract_figures(img, boxes, 300.0, 400.0, page_no=8)
    check("xref differs between pages", bool(other) and other[0].xref != ref.xref,
          f"{ref.xref} vs {other[0].xref if other else None}")

    clean, clean_boxes = page_with_text()
    check("text-only page yields no refs",
          figures.extract_figures(clean, clean_boxes, 300.0, 400.0) == [])

    # a degenerate page size must be rejected, not turned into (0,0,0,0)/NaN
    for bad_w, bad_h in ((0.0, 400.0), (300.0, 0.0), (-1.0, 400.0),
                         (float("nan"), 400.0), (300.0, float("inf"))):
        try:
            figures.extract_figures(img, boxes, bad_w, bad_h, page_no=7)
        except ValueError:
            ok = True
            detail = ""
        except Exception as exc:
            ok, detail = False, f"wrong error {type(exc).__name__}: {exc}"
        else:
            ok, detail = False, "no error raised"
        check(f"degenerate page size {bad_w}x{bad_h} rejected", ok, detail)


# ------------------------------------------------- 3. substrate vs figure

def _text_page_with_image(kind: str, share: float) -> Page:
    page = Page(number=0, width=600.0, height=800.0)
    for i in range(10):
        page.lines.append(Line(spans=[Span(text="body text line " * 3, size=10.0)],
                               x0=72.0, y0=100.0 + i * 20, x1=480.0, y1=112.0 + i * 20,
                               page_no=0))
    side = (share * 600.0 * 800.0) ** 0.5
    page.images.append(ImageRef(xref=-1, ext="png", bytes_=b"x", x0=10.0, y0=10.0,
                                x1=10.0 + side, y1=10.0 + side, page_no=0, kind=kind))
    return page


def test_kind_gate():
    print("[layout: only substrate is dropped]")
    substrate = layout.assemble([_text_page_with_image("substrate", 0.9)])
    check("full-page substrate on a text page is dropped",
          not any(b.kind == "image" for b in substrate),
          str([b.kind for b in substrate]))

    figure = layout.assemble([_text_page_with_image("figure", 0.9)])
    imgs = [b for b in figure if b.kind == "image"]
    check("full-page figure on a text page is KEPT", len(imgs) == 1,
          str([b.kind for b in figure]))
    check("the kept image keeps the page order (before the body text)",
          bool(figure) and figure[0].kind == "image", str([b.kind for b in figure]))

    small_sub = layout.assemble([_text_page_with_image("substrate", 0.1)])
    check("small substrate is still kept (unchanged behaviour)",
          any(b.kind == "image" for b in small_sub),
          str([b.kind for b in small_sub]))


# --------------------------------------- 3b. read.py decides kind by area share

def _pdf_with_image(path: str, image_rect, w: float = 612.0, h: float = 792.0) -> None:
    """A digital PDF: real text + one embedded raster placed at *image_rect*."""
    doc = pymupdf.open()
    page = doc.new_page(width=w, height=h)
    art = Image.new("RGB", (200, 200), (255, 255, 255))
    d = ImageDraw.Draw(art)
    d.rectangle([4, 4, 195, 195], outline=(0, 0, 0), width=4)
    for i in range(6):
        d.line([20, 20 + i * 28, 180, 24 + i * 28], fill=(10, 10, 10), width=3)
    buf = io.BytesIO()
    art.save(buf, format="PNG")
    page.insert_image(pymupdf.Rect(*image_rect), stream=buf.getvalue())
    for i in range(12):
        page.insert_text((72, 110 + i * 22), BODY[:70], fontname="helv", fontsize=10)
    doc.save(path)
    doc.close()


def test_read_kind(tmp: str):
    print("[read: kind comes from the area share, not from provenance]")
    small_pdf = os.path.join(tmp, "small_image.pdf")
    # 188x160 pt of 612x792 = 6.2% of the page: an illustration, not a plate
    _pdf_with_image(small_pdf, (72, 400, 260, 560))
    pages = read.extract_pages(small_pdf)
    check("read: one page parsed", len(pages) == 1, str(len(pages)))
    if not pages:
        return
    page = pages[0]
    check("read: page carries real text", page.text_chars >= 40, str(page.text_chars))
    kinds = [i.kind for i in page.images]
    check("read: a small embedded raster is tagged 'figure'", kinds == ["figure"], str(kinds))
    blocks = layout.assemble(pages)
    check("read: the small illustration survives layout.assemble",
          any(b.kind == "image" for b in blocks), str([b.kind for b in blocks]))

    full_pdf = os.path.join(tmp, "full_image.pdf")
    _pdf_with_image(full_pdf, (0, 0, 612, 792))
    fpages = read.extract_pages(full_pdf)
    check("read: full-page pdf parsed", len(fpages) == 1, str(len(fpages)))
    if not fpages:
        return
    fkinds = [i.kind for i in fpages[0].images]
    check("read: a page-wide raster is tagged 'substrate'", fkinds == ["substrate"], str(fkinds))
    fblocks = layout.assemble(fpages)
    check("read: that substrate is still dropped on a text page",
          not any(b.kind == "image" for b in fblocks), str([b.kind for b in fblocks]))


# ------------------------------------------------------- 4. OCR stage wiring

def _find_font() -> str | None:
    for path in ("/System/Library/Fonts/Supplemental/Georgia.ttf",
                 "/System/Library/Fonts/Supplemental/Arial.ttf",
                 "/System/Library/Fonts/Supplemental/Times New Roman.ttf"):
        if os.path.exists(path):
            return path
    return None


BODY = ("Marley was dead to begin with there is no doubt whatever about that "
        "the register of his burial was signed by the clergyman the clerk the "
        "undertaker and the chief mourner Scrooge signed it and Scrooge's name "
        "was good upon Change for anything he chose to put his hand to")


def build_scan_pdf(path: str, font_file: str) -> None:
    """A 'scan': text drawn as vector glyphs plus one embedded drawing."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    font = pymupdf.Font(fontfile=font_file)
    tw = pymupdf.TextWriter(page.rect)
    y = 90.0
    words = BODY.split()
    line: list[str] = []
    for word in words:
        trial = " ".join(line + [word])
        if font.text_length(trial, fontsize=12) > 460:
            tw.append((72.0, y), " ".join(line), font=font, fontsize=12)
            y += 26.0
            line = [word]
        else:
            line.append(word)
    if line:
        tw.append((72.0, y), " ".join(line), font=font, fontsize=12)
    tw.write_text(page)

    art = Image.new("RGB", (300, 260), (255, 255, 255))
    d = ImageDraw.Draw(art)
    d.rectangle([6, 6, 293, 253], outline=(0, 0, 0), width=5)
    for i in range(9):
        d.line([24, 30 + i * 24, 276, 34 + i * 24], fill=(20, 20, 20), width=4)
    d.ellipse([110, 120, 190, 200], outline=(0, 0, 0), width=5)
    buf = io.BytesIO()
    art.save(buf, format="PNG")
    page.insert_image(pymupdf.Rect(160, 420, 460, 680), stream=buf.getvalue())
    doc.save(path)
    doc.close()


def test_ocr_path(tmp: str, font_file: str):
    print("[ocr stage: figures reach the page]")
    pdf = os.path.join(tmp, "scan_figures.pdf")
    build_scan_pdf(pdf, font_file)

    page = ocr._ocr_one(pdf, 0, ocr.DPI)
    check("ocr: text still recognised", page.text_chars > 100, str(page.text_chars))
    figs = [i for i in page.images if i.kind == "figure"]
    check("ocr: the drawing becomes a figure", len(figs) == 1,
          f"{len(figs)} of {len(page.images)} images")
    if figs:
        fig = figs[0]
        share = fig.area / (page.width * page.height)
        check("ocr: figure is where the drawing was printed (upper-middle page)",
              72.0 < fig.x0 < 300.0 and 350.0 < fig.y0 < 480.0,
              f"{(fig.x0, fig.y0, fig.x1, fig.y1)}")
        check("ocr: figure is a real illustration-sized crop", share > 0.05, f"{share:.3f}")
        check("ocr: figure bbox sits inside the page",
              fig.x0 >= 0 and fig.y0 >= 0 and fig.x1 <= page.width and fig.y1 <= page.height,
              str((fig.x0, fig.y0, fig.x1, fig.y1)))

    # a text-only render must not sprout figures
    ro = os.path.join(tmp, "text_only.pdf")
    doc = pymupdf.open()
    p = doc.new_page(width=612, height=792)
    font = pymupdf.Font(fontfile=font_file)
    tw = pymupdf.TextWriter(p.rect)
    y = 90.0
    for _ in range(12):
        tw.append((72.0, y), BODY[:80], font=font, fontsize=12)
        y += 26.0
    tw.write_text(p)
    doc.save(ro)
    doc.close()
    page_ro = ocr._ocr_one(ro, 0, ocr.DPI)
    check("ocr: text-only page has no figures",
          [i for i in page_ro.images if i.kind == "figure"] == [],
          str([(i.kind, i.x0, i.y0) for i in page_ro.images]))

    # pipeline → EPUB: the crop must land in the chapter and in the media
    epub_path = os.path.join(tmp, "scan_figures.epub")
    convert(pdf, epub_path, title="Scan", force_ocr=True, workers=1)
    with zipfile.ZipFile(epub_path) as z:
        names = z.namelist()
        media = [n for n in names if n.startswith("EPUB/images/") or "/images/" in n]
        check("epub: figure media was written", bool(media), str(names[:6]))
        xhtml = "".join(z.read(n).decode("utf-8", "replace")
                        for n in names if n.endswith(".xhtml"))
        check("epub: chapter carries an <img>", "<img" in xhtml,
              xhtml[:200])
        if media:
            data = z.read(media[0])
            check("epub: media is a PNG", data[:8] == b"\x89PNG\r\n\x1a\n", str(media[0]))
            check("epub: media is the figure crop (not a sliver)", len(data) > 1000,
                  str(len(data)))


def main() -> int:
    test_regions()
    test_scan_edge_bands()
    test_extract_figures()
    test_kind_gate()
    with tempfile.TemporaryDirectory() as tmp:
        test_read_kind(tmp)
    font_file = _find_font()
    if font_file is None:
        check("system font available for the OCR fixture", False, "no truetype found")
    else:
        try:
            import pytesseract
            pytesseract.get_tesseract_version()
        except Exception as exc:  # pragma: no cover - env without tesseract
            check("tesseract available", False, str(exc))
        else:
            print(f"[font: {os.path.basename(font_file)}]")
            with tempfile.TemporaryDirectory() as tmp:
                test_ocr_path(tmp, font_file)
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

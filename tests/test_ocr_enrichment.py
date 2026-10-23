"""Italic recovery from scanned pages: classifier unit tests + OCR end-to-end.

Two layers:

1. ``reflow.italics`` is exercised directly on synthetic PIL images (vertical
   bars vs slanted bars, a solid ink slab for the ``MIN_GAIN`` gate, and a
   two-tone page so a mixed line's vote is tested word-position-independently),
   so the classifier's correctness does not depend on tesseract's OCR quality.
2. A PDF is rendered with real system fonts — interleaved roman and italic
   words, italic tokens distinguishable from roman ones — then pushed through
   the real OCR path (``reflow.ocr._ocr_one`` / ``_words_by_line``) and the
   word-level classification is scored against ground truth.  Precision and
   recall must both clear 0.8, and ``SLOPE_THRESHOLD`` must fall inside the
   |slope| gap the fixture itself measures.  This is the reproducible source for
   the numbers quoted in the ``reflow.italics`` module docstring.

Run: env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_ocr_enrichment.py
"""
from __future__ import annotations

import glob
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pymupdf  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from reflow import italics, ocr  # noqa: E402
from reflow.model import FLAG_ITALIC  # noqa: E402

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


ITALIC_TOKENS = ["IshmaelWhale", "KestrelMoth", "OzymandiasRook", "LarkspurVane"]
ROMAN_TOKENS = ["plainMarker", "steadyColumn", "uprightPost", "levelGround"]


def find_fonts() -> tuple[str, str] | None:
    """(roman, italic) system truetype paths, or None when unavailable."""
    sup = "/System/Library/Fonts/Supplemental/"
    cands = [("Trebuchet MS.ttf", "Trebuchet MS Italic.ttf"),
             ("Times New Roman.ttf", "Times New Roman Italic.ttf"),
             ("Georgia.ttf", "Georgia Italic.ttf"),
             ("Arial.ttf", "Arial Italic.ttf")]
    for ro, it in cands:
        if os.path.exists(sup + ro) and os.path.exists(sup + it):
            return sup + ro, sup + it
    it_glob = glob.glob("/System/Library/Fonts/Supplemental/*Italic*.ttf")
    ro_glob = [p for p in glob.glob("/System/Library/Fonts/Supplemental/*.ttf")
               if "Italic" not in p and "Bold" not in p]
    if it_glob and ro_glob:
        return ro_glob[0], it_glob[0]
    return None


# --------------------------------------------------------------------------
# 1. classifier on synthetic images
# --------------------------------------------------------------------------

def bars_image(slant: float, n: int = 4, w: int = 180, h: int = 48, stroke: int = 3) -> Image.Image:
    """White page with *n* black vertical bars, sheared by *slant* px per row."""
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    for k in range(n):
        cx = 24 + k * (w - 48) / max(1, n - 1)
        for y in range(6, h - 6):
            x = cx + slant * (y - h / 2)
            d.rectangle([x, y, x + stroke - 1, y], fill=0)
    return img


def two_tone_image(left_slant: float, right_slant: float, w: int = 360, h: int = 48,
                   stroke: int = 3) -> tuple[Image.Image, tuple[int, int, int, int],
                                             tuple[int, int, int, int]]:
    """Page whose left half holds bars sheared by *left_slant*, right half by *right_slant*.

    Returns ``(image, left_box, right_box)``; each box covers exactly its half, so
    the two words can be voted on as if they came from one OCR'd line.
    """
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    half = w // 2
    for slant, x0 in ((left_slant, 0), (right_slant, half)):
        n = 4
        for k in range(n):
            cx = x0 + 14 + k * (half - 28) / max(1, n - 1)
            for y in range(6, h - 6):
                x = cx + slant * (y - h / 2)
                d.rectangle([x, y, x + stroke - 1, y], fill=0)
    return img, (0, 0, half, h), (half, 0, w - half, h)


def test_classifier():
    print("[classifier: synthetic bars]")
    upright = bars_image(0.0)
    s_up = italics.measure(upright, (0, 0, 180, 48))
    check("vertical bars: slope near zero", abs(s_up.slope) < 0.05, f"slope={s_up.slope:+.3f}")
    check("vertical bars: classified roman", italics.is_italic(upright, (0, 0, 180, 48)) is False,
          f"slope={s_up.slope:+.3f} gain={s_up.gain:.2f}")

    slanted = bars_image(-0.22)
    s_it = italics.measure(slanted, (0, 0, 180, 48))
    check("slanted bars: slope leans right", s_it.slope < -0.12, f"slope={s_it.slope:+.3f}")
    check("slanted bars: classified italic", italics.is_italic(slanted, (0, 0, 180, 48)) is True,
          f"slope={s_it.slope:+.3f} gain={s_it.gain:.2f}")

    # margin between the two verdicts is comfortably wider than the threshold
    check("threshold sits between the two renders",
          italics.SLOPE_THRESHOLD < abs(s_it.slope) and abs(s_up.slope) < italics.SLOPE_THRESHOLD,
          f"upright={abs(s_up.slope):.3f} italic={abs(s_it.slope):.3f} thr={italics.SLOPE_THRESHOLD}")

    # the gain gate.  A solid slab of ink has no stems to stack, so the argmax
    # wanders to a steep slope on a flat landscape; only MIN_GAIN rejects it.
    slab = Image.new("L", (180, 48), 255)
    ImageDraw.Draw(slab).rectangle([10, 8, 169, 39], fill=0)
    s_slab = italics.measure(slab, (0, 0, 180, 48))
    check("solid slab: slope past the threshold but gain under MIN_GAIN",
          abs(s_slab.slope) > italics.SLOPE_THRESHOLD and s_slab.gain < italics.MIN_GAIN,
          f"slope={s_slab.slope:+.3f} gain={s_slab.gain:.3f}")
    check("solid slab: slope alone is not enough, MIN_GAIN rejects it",
          italics.is_italic(slab, (0, 0, 180, 48)) is False,
          f"slope={s_slab.slope:+.3f} gain={s_slab.gain:.3f}")
    check("solid slab: same box turns italic once the gain gate is relaxed",
          italics.is_italic(slab, (0, 0, 180, 48), min_gain=1.0) is True,
          f"slope={s_slab.slope:+.3f} gain={s_slab.gain:.3f}")
    # the line vote must forward min_gain too: a vote that ignores its own
    # argument would still call the slab roman here.
    slab_word = [{"t": "alpha", "box": (0, 0, 180, 48)}]
    check("solid slab: italic_vote forwards min_gain (relaxed -> italic, default -> roman)",
          italics.italic_vote(slab, slab_word, min_gain=1.0) == (True, 1, 1)
          and italics.italic_vote(slab, slab_word) == (False, 0, 1),
          f"relaxed={italics.italic_vote(slab, slab_word, min_gain=1.0)} "
          f"default={italics.italic_vote(slab, slab_word)}")
    check("slanted bars: gain clears MIN_GAIN, so the gate is not what rejects the slab",
          italics.measure(slanted, (0, 0, 180, 48)).gain >= italics.MIN_GAIN,
          f"gain={s_it.gain:.3f} MIN_GAIN={italics.MIN_GAIN}")

    # RGB input takes the same path as the OCR stage's page image
    rgb = slanted.convert("RGB")
    check("RGB page image classified the same",
          italics.is_italic(rgb, (0, 0, 180, 48)) is True)

    # degenerate boxes / words
    blank = Image.new("L", (60, 40), 255)
    s_blank = italics.measure(blank, (0, 0, 60, 40))
    check("blank box: no ink, roman", s_blank.ink == 0 and not s_blank.measurable
          and italics.is_italic(blank, (0, 0, 60, 40)) is False)
    speck = Image.new("L", (60, 40), 255)
    ImageDraw.Draw(speck).rectangle([10, 10, 13, 14], fill=0)
    s_speck = italics.measure(speck, (0, 0, 60, 40))
    check("too little ink: roman", s_speck.ink < italics.MIN_INK and not s_speck.measurable
          and italics.is_italic(speck, (0, 0, 60, 40)) is False, f"ink={s_speck.ink}")
    check("undersized box: roman", italics.is_italic(slanted, (10, 10, 0, 0)) is False)
    check("two-character word: roman",
          italics.is_italic(slanted, (0, 0, 180, 48), text="of") is False)
    check("box outside the image: roman", italics.is_italic(slanted, (-500, -500, 40, 40)) is False)

    # line-level vote: words as the OCR stage hands them over
    box = (0, 0, 180, 48)
    check("vote: all italic words -> italic",
          italics.line_is_italic(slanted, [{"t": "alpha", "box": box}, {"t": "beta", "box": box}]) is True)
    check("vote: all roman words -> roman",
          italics.line_is_italic(upright, [{"t": "alpha", "box": box}, {"t": "beta", "box": box}]) is False)
    mixed = [{"t": "alpha", "box": box}, {"t": "beta", "box": box},
             {"t": "gamma", "box": box}]
    check("vote: unmeasurable words do not vote",
          italics.italic_vote(upright, mixed)[2] == 3)

    # mixed line: slanted bars on one half, upright on the other, one word each.
    # The decision must be the majority, never "the first word wins".
    def line(img: Image.Image, boxes: list[tuple]) -> list[dict]:
        return [{"t": t, "box": b} for t, b in zip(("alpha", "beta", "gamma"), boxes)]

    ro_it, ro_left, ro_right = two_tone_image(0.0, -0.22)   # roman | italic
    it_ro, it_left, it_right = two_tone_image(-0.22, 0.0)   # italic | roman
    check("two-tone halves measure as drawn",
          italics.is_italic(ro_it, ro_left) is False and italics.is_italic(ro_it, ro_right) is True
          and italics.is_italic(it_ro, it_left) is True and italics.is_italic(it_ro, it_right) is False,
          f"roman|italic={italics.is_italic(ro_it, ro_left)}/{italics.is_italic(ro_it, ro_right)} "
          f"italic|roman={italics.is_italic(it_ro, it_left)}/{italics.is_italic(it_ro, it_right)}")

    check("vote: 2 of 3 italic (italic words first) -> italic",
          italics.line_is_italic(it_ro, line(it_ro, [it_left, it_left, it_right])) is True)
    check("vote: 2 of 3 italic (italic words last) -> italic",
          italics.line_is_italic(ro_it, line(ro_it, [ro_left, ro_right, ro_right])) is True)
    check("vote: 1 of 3 italic (italic word first) -> roman",
          italics.line_is_italic(it_ro, line(it_ro, [it_left, it_right, it_right])) is False)
    check("vote: 1 of 3 italic (italic word last) -> roman",
          italics.line_is_italic(ro_it, line(ro_it, [ro_left, ro_left, ro_right])) is False)
    check("vote: mixed line reports (verdict, italic, measurable)",
          italics.italic_vote(it_ro, line(it_ro, [it_left, it_right, it_right])) == (False, 1, 3),
          str(italics.italic_vote(it_ro, line(it_ro, [it_left, it_right, it_right]))))
    check("vote: a tie is not italic",
          italics.line_is_italic(it_ro, line(it_ro, [it_left, it_right])) is False)


# --------------------------------------------------------------------------
# 2. end-to-end through the OCR path
# --------------------------------------------------------------------------

def build_fixture(path: str, fonts: tuple[str, str], size: float = 11.0) -> None:
    """Interleaved roman/italic words, six lines, real italic font embedded."""
    ro_file, it_file = fonts
    f_ro = pymupdf.Font(fontfile=ro_file)
    f_it = pymupdf.Font(fontfile=it_file)
    doc = pymupdf.open()
    page = doc.new_page()
    tw = pymupdf.TextWriter(page.rect)
    y = 100.0
    for _ in range(6):
        x = 72.0
        for it_tok, ro_tok in zip(ITALIC_TOKENS, ROMAN_TOKENS):
            for tok, fnt in ((ro_tok, f_ro), (it_tok, f_it)):
                tw.append((x, y), tok, font=fnt, fontsize=size)
                x += fnt.text_length(tok, fontsize=size) + 12
        y += size * 2.2
    tw.write_text(page)
    doc.save(path)
    doc.close()


def roman_only_fixture(path: str, fonts: tuple[str, str], size: float = 11.0) -> None:
    ro_file, _ = fonts
    f_ro = pymupdf.Font(fontfile=ro_file)
    doc = pymupdf.open()
    page = doc.new_page()
    tw = pymupdf.TextWriter(page.rect)
    y = 100.0
    for _ in range(4):
        x = 72.0
        for tok in ROMAN_TOKENS:
            tw.append((x, y), tok, font=f_ro, fontsize=size)
            x += f_ro.text_length(tok, fontsize=size) + 12
        y += size * 2.2
    tw.write_text(page)
    doc.save(path)
    doc.close()


def test_ocr_end_to_end(tmp: str, fonts: tuple[str, str]):
    print("[end-to-end: OCR path on a known-italic render]")
    pdf = os.path.join(tmp, "ocr_italics.pdf")
    build_fixture(pdf, fonts)

    img, _pw, _ph, scale = ocr._render_page(pdf, 0, ocr.DPI)
    groups = ocr._words_by_line(img, scale)
    check("ocr: words were found", sum(len(g) for g in groups) > 10,
          f"{sum(len(g) for g in groups)} words")

    italic_set = {t.lower() for t in ITALIC_TOKENS}
    roman_set = {t.lower() for t in ROMAN_TOKENS}
    tp = fp = fn = tn = 0
    roman_slopes: list[float] = []
    italic_slopes: list[float] = []
    for words in groups:
        for w in words:
            low = (w["t"] or "").lower().strip(".,;:!?\"'()[]{}")
            if low not in italic_set and low not in roman_set:
                continue
            truth = low in italic_set
            meas = italics.measure(img, w["box"])
            if meas.measurable:
                (italic_slopes if truth else roman_slopes).append(abs(meas.slope))
            pred = italics.is_italic(img, w["box"], w["t"])
            if truth and pred:
                tp += 1
            elif truth:
                fn += 1
            elif pred:
                fp += 1
                print(f"      FP: {w['t']!r}")
            else:
                tn += 1
    matched = tp + fp + fn + tn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    print(f"    confusion TP={tp} FP={fp} FN={fn} TN={tn} "
          f"precision={precision:.3f} recall={recall:.3f} (matched {matched} words)")
    check("e2e: enough ground-truthed words to score", matched >= 12, f"matched={matched}")
    check("e2e: precision >= 0.8", precision >= 0.8, f"precision={precision:.3f}")
    check("e2e: recall >= 0.8", recall >= 0.8, f"recall={recall:.3f}")

    # the thresholds must sit inside the gap this fixture actually measures:
    # every roman word below SLOPE_THRESHOLD, every italic word above it.
    max_roman = max(roman_slopes, default=1.0)
    min_italic = min(italic_slopes, default=0.0)
    print(f"    measured |slope|: roman max={max_roman:.3f} (n={len(roman_slopes)}), "
          f"italic min={min_italic:.3f} (n={len(italic_slopes)})")
    check("e2e: threshold sits in the measured gap between roman and italic words",
          bool(roman_slopes) and bool(italic_slopes)
          and max_roman < italics.SLOPE_THRESHOLD < min_italic,
          f"roman max |slope|={max_roman:.3f} thr={italics.SLOPE_THRESHOLD} "
          f"italic min |slope|={min_italic:.3f}")

    # the wiring: Line spans must carry FLAG_ITALIC on italic lines
    page = ocr._ocr_one(pdf, 0, ocr.DPI)
    italic_lines = [l for l in page.lines
                    if any(t.lower() in l.spans[0].text.lower() for t in ITALIC_TOKENS)]
    roman_lines = [l for l in page.lines
                   if any(t.lower() in l.spans[0].text.lower() for t in ROMAN_TOKENS)
                   and not any(t.lower() in l.spans[0].text.lower() for t in ITALIC_TOKENS)]
    check("e2e: italic-bearing lines were recognised", len(italic_lines) >= 3, f"{len(italic_lines)}")
    flagged = sum(1 for l in italic_lines if l.spans[0].flags & FLAG_ITALIC)
    check("e2e: dominant-italic lines set FLAG_ITALIC",
          bool(italic_lines) and flagged / len(italic_lines) >= 0.8,
          f"{flagged}/{len(italic_lines)}")
    clean = sum(1 for l in roman_lines if l.spans[0].flags & FLAG_ITALIC)
    check("e2e: roman-only lines stay unflagged", clean == 0, f"{clean} of {len(roman_lines)}")

    # a wholly upright page must stay upright end to end
    pdf_ro = os.path.join(tmp, "ocr_roman.pdf")
    roman_only_fixture(pdf_ro, fonts)
    page_ro = ocr._ocr_one(pdf_ro, 0, ocr.DPI)
    flagged_ro = sum(1 for l in page_ro.lines if l.spans[0].flags & FLAG_ITALIC)
    check("e2e: roman page gets no italic spans", flagged_ro == 0,
          f"{flagged_ro}/{len(page_ro.lines)}")


def main() -> int:
    fonts = find_fonts()
    test_classifier()
    if fonts is None:
        check("system italic font available", False, "no truetype italic found")
    else:
        print(f"[fonts: {os.path.basename(fonts[0])} / {os.path.basename(fonts[1])}]")
        with tempfile.TemporaryDirectory() as tmp:
            test_ocr_end_to_end(tmp, fonts)
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

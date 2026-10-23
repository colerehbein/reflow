"""Footnote separation tests for the LAYOUT pass.

Footnote lines used to be fused into body paragraphs (sometimes mid-sentence
across a page boundary). These fixtures prove the layout pass assigns
Block(kind="footnote") and never lets a note absorb body text.

Run: env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_footnotes.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from reflow.layout import assemble, detect_chapters  # noqa: E402
from reflow.model import Book, Chapter, Line, Page, Span  # noqa: E402
from reflow.write import build_epub  # noqa: E402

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


# page geometry used across the fixtures: 500 x 800pt
W, H = 500.0, 800.0
NOTE_TOP = 700.0          # bottom 709.6 > 0.78 * 800 = 624


def line(text: str, top: float, x0: float = 72.0, size: float = 10.0,
         page: int = 0, width: float = 300.0) -> Line:
    return Line(spans=[Span(text=text, size=size, flags=0)],
                x0=x0, y0=top, x1=x0 + width, y1=top + size * 1.2, page_no=page)


def page_of(number: int, lines: list[Line]) -> Page:
    pg = Page(number=number, width=W, height=H)
    pg.lines = lines
    return pg


def body_page(number: int, note: Line | None = None) -> Page:
    """A normal page of prose, optionally carrying a note at the foot."""
    lines = [
        line("Call me Ishmael. Some years ago, never mind how long precisely,", 300, page=number),
        line("having little or no money in my purse, and nothing particular to", 315, page=number),
        line("interest me on shore, I thought I would sail about a little and", 330, page=number),
        line("see the watery part of the world. It is a way I have of driving", 345, page=number),
        line("off the spleen and regulating the circulation whenever I find", 360, page=number),
    ]
    if note is not None:
        lines.append(note)
    return page_of(number, lines)


def by_kind(blocks, kind):
    return [b for b in blocks if b.kind == kind]


# ------------------------------------------------------------------ fixtures
def test_small_size_note():
    print("- bottom-of-page smaller-size note becomes a footnote block")
    note = line("1 Cf. the whale fishery, chapter 42, for the full account.", NOTE_TOP,
                size=8.0, page=0)
    blocks = assemble([body_page(0, note)])
    notes = by_kind(blocks, "footnote")
    check("note block has kind footnote", len(notes) == 1,
          str([(b.kind, b.text[:30]) for b in blocks]))
    if notes:
        check("note text carried", "Cf. the whale fishery" in notes[0].text, notes[0].text)
        check("note kept out of the paragraph",
              not any("Cf. the whale fishery" in b.text for b in by_kind(blocks, "paragraph")),
              " || ".join(b.text[:50] for b in by_kind(blocks, "paragraph")))
    check("body prose still a paragraph", bool(by_kind(blocks, "paragraph")),
          str([b.kind for b in blocks]))


def test_marker_note_at_body_size():
    print("- body-size line at the foot that opens with a marker is a note")
    note = line("[2] The same passage appears in the 1851 edition.", NOTE_TOP, size=10.0, page=0)
    blocks = assemble([body_page(0, note)])
    notes = by_kind(blocks, "footnote")
    check("marker alone is enough", len(notes) == 1,
          str([(b.kind, b.text[:30]) for b in blocks]))
    if notes:
        check("bracketed marker preserved", notes[0].text.startswith("[2]"), notes[0].text)


def test_no_merge_with_body():
    print("- notes never merge with body paragraphs (same page or next page)")
    note = line("1 See the Appendix on the whale's anatomy and its many uses.",
                NOTE_TOP, size=8.0, page=0)
    p2_body = [
        line("But wherefore do I feel so earnestly about the whale, and why", 300, page=1),
        line("should the sight of him move me so? The answer lies in the sea.", 315, page=1),
        line("It is not down in any map; true places never are, and the men", 330, page=1),
        line("who hunt him know this better than the maps they carry.", 345, page=1),
        line("So we sailed on, and the days turned into weeks of quiet.", 360, page=1),
    ]
    blocks = assemble([body_page(0, note), page_of(1, p2_body)])
    notes = by_kind(blocks, "footnote")
    paras = by_kind(blocks, "paragraph")
    check("exactly one footnote block", len(notes) == 1,
          str([(b.kind, b.text[:30]) for b in blocks]))
    check("note does not contain next-page body",
          not any("wherefore" in b.text or "weeks of quiet" in b.text for b in notes),
          notes[0].text if notes else "none")
    check("body before note stays its own paragraph",
          any(b.text.startswith("Call me Ishmael.") for b in paras),
          " || ".join(b.text[:40] for b in paras))
    check("body after note is a NEW paragraph",
          any(b.text.startswith("But wherefore do I feel") for b in paras),
          " || ".join(b.text[:40] for b in paras))
    check("body paragraph does not swallow the note",
          not any("Appendix on the whale" in b.text for b in paras),
          " || ".join(b.text[:50] for b in paras))
    check("footnote sits between the two paragraphs",
          len(blocks) >= 3 and blocks[-1].kind == "paragraph" and
          any(b.kind == "footnote" for b in blocks[:-1]),
          str([b.kind for b in blocks]))


def test_hyphen_override_cannot_absorb_next_page():
    print("- a note ending in a hyphen cannot pull the next page's body in")
    # the note deliberately ends with a hyphen and the next page's first body
    # line starts lowercase: the hyphen-continuation override would fuse them
    # if the note were still an open block at the page boundary.
    note = line("1 The reading of the word is disputed; see the glossary for whale-",
                NOTE_TOP, size=8.0, page=0)
    p2 = [
        line("and so the voyage began in earnest, with a fair wind behind us,", 300, page=1),
        line("and every man aboard certain of the profit that lay ahead of him.", 315, page=1),
        line("The captain said nothing, but looked long at the eastern horizon.", 330, page=1),
        line("We were, all of us, in the best of spirits, and the ship flew.", 345, page=1),
        line("Nothing in the world could have persuaded us to turn for home.", 360, page=1),
    ]
    blocks = assemble([body_page(0, note), page_of(1, p2)])
    notes = by_kind(blocks, "footnote")
    check("note block(s) present", len(notes) >= 1,
          str([(b.kind, b.text[:30]) for b in blocks]))
    check("hyphenated note does not absorb body text",
          not any("voyage began in earnest" in b.text for b in notes),
          notes[0].text if notes else "none")
    check("next page body opens its own paragraph",
          any(b.kind == "paragraph" and b.text.startswith("and so the voyage began")
              for b in blocks),
          str([(b.kind, b.text[:30]) for b in blocks]))


def test_marker_stays_first():
    print("- marker text stays at the start of the note")
    note = line("3 The white whale is a fiction; the industry was not.", NOTE_TOP, size=8.0, page=0)
    blocks = assemble([body_page(0, note)])
    notes = by_kind(blocks, "footnote")
    check("note text begins with its marker",
          bool(notes) and notes[0].text.startswith("3 The white whale"),
          notes[0].text if notes else "none")
    check("no leading whitespace before marker",
          bool(notes) and notes[0].text == notes[0].text.lstrip(),
          repr(notes[0].text[:12]) if notes else "none")


def test_body_size_bottom_line_is_not_a_note():
    print("- size gate: a body-size text line at the foot is NOT a footnote")
    foot = line("The whale swam onward through the long afternoon light.", NOTE_TOP, size=10.0, page=0)
    blocks = assemble([body_page(0, foot)])
    check("no footnote block", not by_kind(blocks, "footnote"),
          str([(b.kind, b.text[:40]) for b in blocks if b.kind == "footnote"]))
    check("foot line survives as paragraph text",
          any("long afternoon light" in b.text for b in by_kind(blocks, "paragraph")),
          " || ".join(b.text[:50] for b in by_kind(blocks, "paragraph")))


def test_page_number_is_not_a_footnote():
    print("- a bare page numeral at the foot is furniture, not a note")
    num = line("21", NOTE_TOP, x0=250, size=8.0, page=0)
    blocks = assemble([body_page(0, num)])
    check("bare numeral not typed as footnote", not by_kind(blocks, "footnote"),
          str([(b.kind, b.text[:20]) for b in blocks if b.kind == "footnote"]))
    check("numeral line survives somewhere in the output",
          any("21" in b.text for b in blocks),
          "numeral vanished entirely from the block stream")


def test_digit_initial_prose_is_not_a_note():
    print("- digit-initial prose at the foot is NOT a footnote (year / count openers)")
    for text in (
        "1941 was the year the ships went out to the far grounds and came back empty.",
        "42 men were lost that season, and their names were cut into the harbour stone.",
    ):
        blocks = assemble([body_page(0, line(text, NOTE_TOP, size=10.0, page=0))])
        check(f"no footnote block for {text[:9]!r}",
              not by_kind(blocks, "footnote"),
              str([(b.kind, b.text[:40]) for b in by_kind(blocks, "footnote")]))
        check(f"prose survives as paragraph text for {text[:9]!r}",
              any(text.split(",")[0][:25] in b.text for b in by_kind(blocks, "paragraph")),
              " || ".join(b.text[:50] for b in by_kind(blocks, "paragraph")))


def test_marker_forms_still_detect_notes():
    print("- every real note-marker form still opens a footnote at body size")
    cases = [
        ("[2] A note on the 1851 edition and its errata.", "bracketed"),
        ("1 First note about the whale fishery and its profits.", "bare digit + capital"),
        ("2. Another note about the white whale and the industry.", "digit period"),
        ("3) A third note about the crew and their shares.", "digit paren"),
        ("* A starred note about the text as printed.", "asterisk"),
    ]
    for text, label in cases:
        blocks = assemble([body_page(0, line(text, NOTE_TOP, size=10.0, page=0))])
        notes = by_kind(blocks, "footnote")
        check(f"{label} marker opens a note", len(notes) == 1,
              str([(b.kind, b.text[:30]) for b in blocks]))
        check(f"{label} marker kept at the note start",
              bool(notes) and notes[0].text.startswith(text.split()[0]),
              notes[0].text[:20] if notes else "none")


def test_size_boundary_is_strict():
    print("- size gate is strict: exactly body*0.85 is still body text")
    # body size on these pages is 10.0, so 8.5 sits exactly on the threshold
    foot = line("The whale swam onward through the long afternoon light.", NOTE_TOP,
                size=8.5, page=0)
    blocks = assemble([body_page(0, foot)])
    check("exactly 0.85*body is NOT a footnote", not by_kind(blocks, "footnote"),
          str([(b.kind, b.text[:40]) for b in by_kind(blocks, "footnote")]))
    check("exactly 0.85*body stays paragraph text",
          any("long afternoon light" in b.text for b in by_kind(blocks, "paragraph")),
          " || ".join(b.text[:50] for b in by_kind(blocks, "paragraph")))
    # one hair below the threshold it IS a note: the gate really sits at 0.85
    just_under = line("The whale swam onward through the long afternoon light.", NOTE_TOP,
                      size=8.4, page=0)
    blocks = assemble([body_page(0, just_under)])
    check("just under 0.85*body IS a footnote", len(by_kind(blocks, "footnote")) == 1,
          str([(b.kind, b.text[:40]) for b in blocks]))


def test_band_boundary_is_strict():
    print("- band gate is strict: bottom exactly at 0.78*height is NOT a footnote")
    # bottom = 624.0 == 0.78 * 800, with a small size and a marker so only the
    # band gate can keep this line out of the footnotes
    size = 8.0
    text = "1 Cf. the whale fishery, chapter 42, for the full account."
    at_band = line(text, H * 0.78 - size * 1.2, size=size, page=0)
    check("fixture bottom sits exactly on the band",
          abs(at_band.bottom - H * 0.78) < 1e-9, repr(at_band.bottom))
    blocks = assemble([body_page(0, at_band)])
    check("bottom at exactly 0.78*height is NOT a footnote",
          not by_kind(blocks, "footnote"),
          str([(b.kind, b.text[:40]) for b in by_kind(blocks, "footnote")]))
    # just below the band it IS a note
    below = line(text, H * 0.78 - size * 1.2 + 0.5, size=size, page=0)
    blocks = assemble([body_page(0, below)])
    check("bottom just below 0.78*height IS a footnote",
          len(by_kind(blocks, "footnote")) == 1,
          str([(b.kind, b.text[:40]) for b in blocks]))


def test_multiple_pages_of_notes():
    print("- notes on successive pages each stay footnotes")
    n1 = line("1 First note at the foot of page one, small type.", NOTE_TOP, size=8.0, page=0)
    n2 = line("2 Second note at the foot of page two, small type.", NOTE_TOP, size=8.0, page=1)
    blocks = assemble([body_page(0, n1), body_page(1, n2)])
    notes = by_kind(blocks, "footnote")
    check("two separate footnote blocks", len(notes) == 2,
          str([(b.kind, b.text[:25]) for b in blocks]))
    check("notes keep their own markers",
          [n.text[:1] for n in notes] == ["1", "2"],
          str([n.text[:10] for n in notes]))


def test_same_page_consecutive_notes_split():
    print("- two marked notes on one page become two footnote blocks")
    n1 = line("1 First note at the foot of the page, small type.", NOTE_TOP, size=8.0, page=0)
    n2 = line("2 Second note at the foot of the same page, small type.", NOTE_TOP + 12,
              size=8.0, page=0)
    pg = body_page(0)
    pg.lines += [n1, n2]
    blocks = assemble([pg])
    notes = by_kind(blocks, "footnote")
    check("two footnote blocks on one page", len(notes) == 2,
          str([(b.kind, b.text[:25]) for b in blocks]))
    check("each note keeps its own marker",
          [n.text[:1] for n in notes] == ["1", "2"],
          str([n.text[:12] for n in notes]))
    check("no note absorbed body prose",
          not any("Ishmael" in n.text for n in notes),
          " || ".join(n.text[:40] for n in notes))


def test_toc_entries_are_not_footnotes():
    print("- TOC entry lines are not notes, even at note size in the note band")
    # An OCR'd CONTENTS page prints "digit. TITLE ... page-number"; that is
    # marker-shaped, so it used to type as a footnote and sail past the
    # heading/TOC drops into the reading text.
    for text in ("21. THE SHARK MASSACRE. 25",
                 "39. THE JEROBOAM'S STORY 47",
                 "1.  THE CROTCH ........ 300"):
        for size in (8.0, 10.0):
            blocks = assemble([body_page(0, line(text, NOTE_TOP, size=size, page=0))])
            check(f"{text!r} at {size}pt is not a footnote",
                  not by_kind(blocks, "footnote"),
                  str([(b.kind, b.text[:40]) for b in by_kind(blocks, "footnote")]))
    # real notes keep typing as notes
    for text in ("1. First note.", "[1] A note."):
        blocks = assemble([body_page(0, line(text, NOTE_TOP, size=8.0, page=0))])
        check(f"real note {text!r} is still a footnote",
              len(by_kind(blocks, "footnote")) == 1,
              str([(b.kind, b.text[:40]) for b in blocks]))


def test_toc_page_text_does_not_make_a_junk_chapter():
    print("- a numbered TOC page glued to a chapter spawns no junk chapter")
    toc = Page(number=0, width=W, height=H)
    toc.lines = [
        line("PAGE — CHAP.", 90, size=10.0, page=0),
        line("21. THE SHARK MASSACRE. 25", 640, size=8.0, page=0),
        line("22. THE CROTCH. 26", 662, size=8.0, page=0),
        line("23. THE JEROBOAM'S STORY 47", 684, size=8.0, page=0),
        line("24. THE PRAIRIE ........ 300", 706, size=8.0, page=0),
    ]
    chapter = Page(number=1, width=W, height=H)
    chapter.lines = [
        line("CHAPTER 44", 120, x0=200.0, size=14.0, page=1),
        line("The whale is a fish with a warm heart and a cold skin, and he", 160, page=1),
        line("carries his head as a scholar carries his books: carefully,", 178, page=1),
        line("and with an air of having read them all twice over before", 196, page=1),
        line("breakfast on the morning of the great chase. So it was that", 214, page=1),
        line("the Pequod beat on toward the horn of the whale fishery.", 232, page=1),
    ]
    blocks = assemble([toc, chapter])
    chapters = detect_chapters(blocks)
    junk = [c for c in chapters
            if any(s in c.title for s in ("CROTCH", "SHARK", "JEROBOAM", "PRAIRIE"))]
    check("no chapter is spawned from TOC entry text", not junk,
          str([c.title for c in chapters]))
    text = " ".join(b.text for c in chapters for b in c.blocks)
    check("TOC entry text is absent from the reading text",
          not any(s in text for s in ("SHARK MASSACRE", "JEROBOAM", "PRAIRIE", "THE CROTCH")),
          text[:200])
    check("the real chapter survives with its title",
          any(c.title.startswith("CHAPTER 44") for c in chapters),
          str([c.title for c in chapters]))
    check("the real chapter keeps its prose",
          any("Pequod" in b.text for c in chapters for b in c.blocks),
          str([b.text[:40] for c in chapters for b in c.blocks]))


def test_footnote_renders_in_epub():
    print("- footnotes render as <p class=\"footnote\"> with marker intact")
    note = line("[1] A note on the whale fishery and its many uses.", NOTE_TOP,
                size=8.0, page=0)
    blocks = assemble([body_page(0, note)])
    book = Book(title="T", chapters=[Chapter(title="C", blocks=blocks)])
    with tempfile.TemporaryDirectory(prefix="reflow-fn-") as td:
        out = os.path.join(td, "fn_test.epub")
        build_epub(book, out)
        with zipfile.ZipFile(out) as z:
            xhtml = "".join(z.read(n).decode("utf-8") for n in z.namelist()
                            if n.endswith((".xhtml", ".html")))
    check("footnote class rendered", 'class="footnote"' in xhtml, xhtml[:300])
    check("marker intact at the start of the footnote paragraph",
          '<p class="footnote">[1]' in xhtml,
          xhtml[max(0, xhtml.find("footnote") - 20):][:140])
    check("note text present in markup", "[1] A note on the whale fishery" in xhtml,
          "note text missing from epub")


if __name__ == "__main__":
    test_small_size_note()
    test_marker_note_at_body_size()
    test_no_merge_with_body()
    test_hyphen_override_cannot_absorb_next_page()
    test_marker_stays_first()
    test_body_size_bottom_line_is_not_a_note()
    test_page_number_is_not_a_footnote()
    test_digit_initial_prose_is_not_a_note()
    test_marker_forms_still_detect_notes()
    test_size_boundary_is_strict()
    test_band_boundary_is_strict()
    test_multiple_pages_of_notes()
    test_same_page_consecutive_notes_split()
    test_toc_entries_are_not_footnotes()
    test_toc_page_text_does_not_make_a_junk_chapter()
    test_footnote_renders_in_epub()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)

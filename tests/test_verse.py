"""Verse detection and rendering tests.

An indented run of short lines (see `_verse_line` in reflow.layout) must become
Block(kind="verse") with newline-joined text, and the EPUB writer must render
<p class="verse"> with <br/> between the lines.

Run: env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_verse.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from reflow.layout import assemble  # noqa: E402
from reflow.model import Block, Book, Chapter, Line, Page, Span  # noqa: E402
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


W, H = 500.0, 800.0


def line(text: str, top: float, x0: float = 72.0, size: float = 10.0,
         page: int = 0, width: float = 300.0) -> Line:
    return Line(spans=[Span(text=text, size=size, flags=0)],
                x0=x0, y0=top, x1=x0 + width, y1=top + size * 1.2, page_no=page)


def verse_page() -> Page:
    """Prose, then an indented short-line stanza, then prose again."""
    pg = Page(number=0, width=W, height=H)
    pg.lines = [
        line("The ship drew near the whale and every man stood still upon", 300),
        line("the deck, waiting for the word that would send the boats away,", 315),
        line("and nothing was heard but the wash of the sea against the hull.", 330),
        line("Then the old harpooner lifted up his voice and sang these lines:", 345),
        line("and the crew fell silent around him, waiting for the song:", 360),
        # stanza: indented > 1.6em, narrow lines (< 72% of the column)
        line("The breeze is fresh, the sky is clear,", 380, x0=100.0, width=200.0),
        line("the whale is near at hand,", 392, x0=100.0, width=180.0),
        line("and all the crew stand still to hear", 404, x0=110.0, width=190.0),
        line("the singing on the strand.", 416, x0=110.0, width=170.0),
        # prose resumes, back at the margin
        line("And when the song was done they pulled for the whale in silence,", 440),
        line("and the sea kept its own counsel for the rest of that long day.", 455),
    ]
    return pg


def test_verse_block():
    print("- indented short-line run becomes a verse block")
    blocks = assemble([verse_page()])
    verses = [b for b in blocks if b.kind == "verse"]
    check("one verse block", len(verses) == 1,
          str([(b.kind, b.text[:30]) for b in blocks]))
    if not verses:
        return None
    v = verses[0]
    check("verse keeps four lines", len(v.lines) == 4, str(len(v.lines)))
    check("verse text is newline-joined",
          v.text == ("The breeze is fresh, the sky is clear,\n"
                     "the whale is near at hand,\n"
                     "and all the crew stand still to hear\n"
                     "the singing on the strand."),
          repr(v.text))
    check("prose before the stanza is a paragraph",
          any(b.kind == "paragraph" and b.text.startswith("The ship drew near")
              for b in blocks),
          str([(b.kind, b.text[:30]) for b in blocks]))
    check("prose after the stanza is a separate paragraph",
          any(b.kind == "paragraph" and b.text.startswith("And when the song was done")
              for b in blocks),
          str([(b.kind, b.text[:35]) for b in blocks]))
    check("verse does not swallow the following prose",
          "pulled for the whale" not in v.text, v.text)
    return v


def test_verse_renders_with_br(verse: Block | None):
    print("- verse renders as <p class=\"verse\"> with <br/>")
    if verse is None:
        check("verse block available for rendering", False, "no verse block")
        return
    book = Book(title="V", chapters=[Chapter(title="Canto", blocks=[verse])])
    with tempfile.TemporaryDirectory(prefix="reflow-verse-") as td:
        out = os.path.join(td, "verse_test.epub")
        build_epub(book, out)
        with zipfile.ZipFile(out) as z:
            xhtml = "".join(z.read(n).decode("utf-8") for n in z.namelist()
                            if n.endswith((".xhtml", ".html")))
    check("verse class rendered", 'class="verse"' in xhtml, xhtml[:300])
    check("br between verse lines", "<br/>" in xhtml, xhtml[:300])
    check("all four lines present", xhtml.count("<br/>") >= 3,
          f"br count={xhtml.count('<br/>')}")
    vi = xhtml.find('class="verse"')
    body = xhtml[vi:vi + 200] if vi >= 0 else "<verse class missing>"
    check("no newline survives into markup text",
          "The breeze is fresh, the sky is clear," in xhtml and
          "clear,\nthe whale" not in xhtml,
          body[:200])
    check("stanza wrapped in exactly one verse paragraph, no bare <p>",
          xhtml.count('<p class="verse">') == 1 and "<p>" not in xhtml,
          f"verse_p={xhtml.count('<p class=\"verse\">')} bare_p={xhtml.count('<p>')}")


if __name__ == "__main__":
    v = test_verse_block()
    test_verse_renders_with_br(v)
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)

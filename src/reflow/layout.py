"""LAYOUT stage: turn per-page lines into clean reading blocks and chapters.

Handles exactly the defects the reference product advertises fixing:
  * running heads and page numbers removed
  * paragraphs joined across pages (including across the page gutter)
  * line-end hyphens resolved (de-hyphenated when the word continues lowercase)
  * decorated first letters (drop caps) rejoined into their word
  * chapter openings become real TOC entries; TOC pages themselves dropped
  * verse / letters keep line breaks; * * * becomes a scene break
"""
from __future__ import annotations

import re
import statistics
from collections import Counter

from .model import Block, Chapter, ImageRef, Line, Page
from .read import SUBSTRATE_SHARE

ROMAN = r"(?:[ivxlcdm]+)"
PAGE_NUM_RE = re.compile(rf"^\s*[-–—·•*]?\s*(?:{ROMAN}|\d+)\s*[-–—·•*]?\s*$", re.I)
# "chapter"/"chap." may stand alone (…but only when isolated, checked later);
# "part/book/canto/section" demand a numeral so body lines like
# "part of the tail…" or "book of Kings." can never match. The (?![0-9a-z])
# makes the numeral a whole token — without it "chapter it was…" matches
# the roman "i" and gets treated as a heading.
CHAPTER_RE = re.compile(
    r"^\s*(?:(?:chapter|chap\.?)\s*([0-9]+|[ivxlcdm]+)?(?![0-9a-z])\.?"
    r"|(?:part|book|canto|section)\s+([0-9]+|[ivxlcdm]+)(?![0-9a-z]))\s*"
    r"[-–—.:]?\s*(?P<title>.*)$".format(roman=ROMAN),
    re.I,
)
FRONT_MATTER_RE = re.compile(
    r"^\s*(contents|table of contents|preface|foreword|introduction|prologue|epilogue|"
    r"etymology|extracts|appendix|notes|bibliography|index|glossary|acknowledg?ments|"
    r"dedication|epigraph|afterword|postscript|argument|title page|copyright)\s*[:.]?\s*$",
    re.I,
)
FRONT_TOC_RE = re.compile(r"^\s*(contents|table of contents)\s*[:.]?\s*$", re.I)
WATERMARK_RE = re.compile(
    r"^\s*(digitized by (the )?internet archive|in \d{4} with funding from|"
    r"microsoft corporation|internet archive|archive\.org)\s*[:.]?\s*$",
    re.I,
)
SCENE_BREAK_RE = re.compile(r"^\s*([-–—*·•◦○⁂_]\s*){2,}\s*$")
TOC_LINE_RE = re.compile(r"^\s*.{0,70}?[\s.·‧…]{4,}\s*\d+\s*$")
# A numbered CONTENTS entry, straight off an OCR'd TOC page:
#   "21. THE SHARK MASSACRE. 25", "39. THE JEROBOAM'S STORY 47"
# It opens marker-shaped, which is why it used to type as a footnote and slip
# past the heading-run and TOC_LINE drops into the reading text. What marks it
# as TOC and not a note: the title is set in caps and the line ends with the
# printed page number.
TOC_ENTRY_RE = re.compile(
    r"^\s*(?:\d{1,4}|[ivxlcdm]{1,7})[.)]\s+[A-Z0-9][A-Z0-9 ,.'’\-–—&()/]*?\s+\d{1,4}\s*$"
)
# dotted leader: 3+ consecutive dots anywhere in the line
TOC_LEADER_RE = re.compile(r"[.·‧…]{3,}")
DROP_CAP_RE = re.compile(r"^[A-Z0-9('“'\"‘]$|^[A-Z]{1,2}$")

TOP_BAND = 0.10   # share of page height where running heads live
BOTTOM_BAND = 0.12

# Footnotes live below the text block at the foot of a page. Two independent
# signals: smaller type than the body, or a note marker opening the line. The
# band is generous (0.78) because note runs start above the printed footer.
# NOTE: FOOTNOTE_BAND is a threshold from the TOP (line.bottom beyond this
# fraction of page height is note zone) — unlike TOP_BAND/BOTTOM_BAND, which
# are band shares. FOOTNOTE_SIZE_RATIO mirrors write.py's p.footnote 0.85em.
FOOTNOTE_BAND = 0.78
FOOTNOTE_SIZE_RATIO = 0.85
# A bare numeral only marks a note when it is punctuated ("2. ", "3) ") or when
# the word after it is capitalised ("1 Cf. …"), because digit-initial prose sits
# at the foot of pages too: "1941 was the year…", "42 men were lost…". Bracketed
# and symbol markers are unambiguous and stay as they were.
NOTE_MARKER_RE = re.compile(r"^\s*(?:\[\d+\]|[*†‡§]|\d+[.)]|\d+(?=\s+[A-Z]))\s")


# ---------------------------------------------------------------- furniture

def strip_furniture(pages: list[Page]) -> int:
    """Mark running heads / footers / page numbers as dropped. Returns count.

    Running furniture repeats across pages at a stable y with near-identical
    text — but not identical: page numbers and stray OCR markers get glued on
    ("SCHOOLS AND SCHOOLMASTERS 141" vs "…142 2"). Cluster by text prefix +
    vertical position instead of exact text.
    """
    clusters: dict[tuple[str, int], dict] = {}
    numeric: list[Line] = []

    for page in pages:
        for line in page.lines:
            if not line.text:
                continue
            # scan watermarks are furniture wherever they sit
            if WATERMARK_RE.match(line.text):
                numeric.append(line)
                continue
            in_head = line.top < page.height * TOP_BAND
            in_foot = line.bottom > page.height * (1 - BOTTOM_BAND)
            if not (in_head or in_foot):
                continue
            if PAGE_NUM_RE.match(line.text):
                numeric.append(line)
                continue
            # an ALL-CAPS band line carrying digits is a running head with the
            # printed page number glued on ("SCHOOLS AND SCHOOLMASTERS 141"):
            # it can never repeat as a cluster, so drop it directly. Chapter
            # and front-matter lines are exempt — OCR-noised numerals like
            # "CHAPTER LXXXVI1I" contain digits but are structure, not furniture.
            structural = bool(CHAPTER_RE.match(line.text) or FRONT_MATTER_RE.match(line.text))
            if in_head and not structural and re.search(r"\d", line.text) and line.text == line.text.upper():
                numeric.append(line)
                continue
            if structural:
                continue  # never cluster chapter/front-matter lines as heads
            norm = _normalize(line.text)
            # heads are short; body lines almost never share a 12-char prefix
            # across 2+ pages. Word cap keeps prose out of the clusters; y is
            # not part of the key because page geometry varies per section.
            if len(norm.split()) > 8:
                continue
            key = (norm[:12], 0)
            rec = clusters.setdefault(key, {"pages": set(), "lines": []})
            rec["pages"].add(page.number)
            rec["lines"].append(line)

    n_pages = max(1, len(pages))
    min_pages = min(2, max(2, n_pages))
    dropped = 0
    for line in numeric:
        line.kind = "dropped"
        dropped += 1
    for rec in clusters.values():
        if len(rec["pages"]) >= min_pages:
            for line in rec["lines"]:
                if line.kind == "body":
                    line.kind = "dropped"
                    dropped += 1
    return dropped


def _normalize(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"\d+", "#", t)
    t = re.sub(r"\s+", " ", t)
    return t


# ---------------------------------------------------------------- assembly

def body_size_of(pages: list[Page]) -> float:
    sizes = [
        line.max_size
        for page in pages
        for line in page.lines
        if line.kind == "body" and len(line.text) > 40
    ]
    return statistics.median(sizes) if sizes else 10.0


def assemble(pages: list[Page]) -> list[Block]:
    """Join cleaned lines into semantic blocks across the whole book."""
    body_size = body_size_of(pages)
    em = body_size
    body_lines = [l for p in pages for l in p.lines if l.kind == "body" and l.text]
    if not body_lines:
        return []
    # robust column edges: page geometry varies inside a scanned volume (the
    # Moby-Dick 1922 two-volume scan has body columns at different x per
    # section), and footnotes/marginalia skew any book-level statistic. Use
    # each page's own modal line start/end, falling back to the book mode.
    def modal_edge(vals: list[float], step: float = 2.0) -> float:
        bins: Counter[int] = Counter()
        samples: dict[int, list[float]] = {}
        for v in vals:
            b = int(v // step)
            bins[b] += 1
            samples.setdefault(b, []).append(v)
        best = bins.most_common(1)[0][0]
        return statistics.median(samples[best])

    book_left = modal_edge([l.x0 for l in body_lines])
    book_right = modal_edge([l.x1 for l in body_lines])

    def page_edges(page: Page) -> tuple[float, float]:
        lines = [l for l in page.lines if l.kind == "body" and l.text]
        if len(lines) < 5:
            return book_left, book_right
        lft = modal_edge([l.x0 for l in lines])
        rgt = modal_edge([l.x1 for l in lines])
        if rgt <= lft:
            rgt = max(l.x1 for l in lines)
        return lft, rgt

    blocks: list[Block] = []
    cur: list[Line] = []
    cur_kind = "paragraph"
    prev: Line | None = None

    def flush():
        nonlocal cur, cur_kind
        if not cur:
            return
        blocks.append(_make_block(cur, cur_kind, body_size))
        cur = []
        cur_kind = "paragraph"

    for page in pages:
        # reading-order event stream: text lines and real images interleaved by y
        left, right = page_edges(page)
        col_width = right - left
        page_lines = [l for l in page.lines if l.kind == "body" and l.text]
        # verse needs a lookahead: a stanza's FIRST line can only be recognised
        # as verse once the line after it is verse-shaped too (id-keyed because
        # Line carries a list field and is unhashable)
        ordered = sorted(page_lines, key=lambda l: l.top)
        next_text_line = {id(a): b for a, b in zip(ordered, ordered[1:])}
        events: list[tuple[float, int, object]] = [
            (l.top, 1, l) for l in page_lines
        ]
        for img in page.images:
            share = img.area / max(1.0, page.width * page.height)
            if (img.kind == "substrate" and share >= SUBSTRATE_SHARE
                    and page.text_chars >= 40):
                continue  # full-page scan substrate, not a content illustration
            if img.area >= 0.02 * page.width * page.height:
                events.append((img.y0, 0, img))
        events.sort(key=lambda e: (e[0], e[1]))
        for _y, _k, obj in events:
            if isinstance(obj, ImageRef):
                flush()
                blocks.append(Block(kind="image", text=f"img:{obj.xref}"))
                cur_kind = "paragraph"
                prev = None
                continue
            if not isinstance(obj, Line):
                continue
            line = obj
            text = line.text
            # scene break
            if SCENE_BREAK_RE.match(text):
                flush()
                blocks.append(Block(kind="scene_break", text="* * *"))
                prev = line
                continue
            # footnote? Notes are their own blocks and may never join body text.
            if _is_footnote_line(line, page, body_size):
                page_changed = prev is not None and prev.page_no != line.page_no
                m = NOTE_MARKER_RE.match(text)
                marker = m.group(0).strip() if m else None
                open_marker = None
                if cur_kind == "footnote" and cur:
                    m0 = NOTE_MARKER_RE.match(cur[0].text)
                    open_marker = m0.group(0).strip() if m0 else None
                # a line opening with a different marker starts a NEW note
                new_marker = marker is not None and marker != open_marker
                if cur_kind != "footnote" or page_changed or new_marker:
                    flush()  # the prose above the note closes before the note opens
                if not cur:
                    cur = [line]
                    cur_kind = "footnote"
                else:
                    cur.append(line)  # wrap lines of one note stay one block
                prev = line
                continue

            # body text while a note block is open: the note ends here, and the
            # body starts a NEW paragraph (never a continuation of the note)
            if cur_kind == "footnote":
                flush()

            # heading?
            head_kind = _heading_kind(line, body_size, prev, page, em)
            if head_kind:
                flush()
                blocks.append(_make_block([line], head_kind, body_size))
                prev = line
                continue

            same_page = prev is not None and prev.page_no == line.page_no
            gap = (line.top - prev.bottom) if (prev is not None and same_page) else 0.0
            line_h = max(1.0, line.bottom - line.top)
            indent = line.x0 - left
            indented = indent > 0.75 * em  # 1em+ indents; OCR jitter stays under this
            big_gap = same_page and gap > 1.9 * line_h
            # a word split across the boundary can never start a new paragraph
            hyphenated = (
                prev is not None
                and prev.text.endswith(("-", "\u2010", "\u2011", "\u00ad"))
                and text[:1].islower()
            )
            breaks_para = (indented or big_gap) and not hyphenated

            # verse: indented narrow lines that run together (a stanza). The
            # FIRST line is only known to be verse because the next line is
            # verse-shaped too, so look one line ahead on this page.
            verse_here = _verse_line(line, left, col_width, em)
            nxt = next_text_line.get(id(line))
            starts_verse = (
                verse_here
                and nxt is not None
                and _verse_line(nxt, left, col_width, em)
                and not big_gap
            )
            continues_verse = (
                verse_here
                and prev is not None
                and not big_gap
                and (same_page or cur_kind == "verse")
                and _verse_line(prev, left, col_width, em)
            )

            if starts_verse and cur_kind != "verse":
                flush()
                cur = [line]
                cur_kind = "verse"
            elif not cur:
                cur = [line]
                cur_kind = "paragraph"
            elif continues_verse:
                cur.append(line)
            elif breaks_para:
                # paragraph break (indent) or block change (gap)
                flush()
                cur = [line]
                cur_kind = "paragraph"
            else:
                if cur_kind == "verse":
                    flush()
                    cur_kind = "paragraph"
                cur.append(line)
            prev = line
    flush()

    blocks = _join_paragraphs(blocks, body_size)
    blocks = _rejoin_dropcaps(blocks, body_size)
    return blocks


def _is_toc_line(text: str) -> bool:
    """Is this line a CONTENTS entry rather than a note or reading text?

    Three signals, none of which appear in prose or in a real note: a dotted
    leader, TOC_LINE_RE's leader-plus-page-number shape, or the numbered entry
    shape "N. TITLE ... 25". Used both to keep TOC lines out of the footnotes
    and to drop them from the reading text.
    """
    t = text.strip()
    if not t:
        return False
    if TOC_LINE_RE.match(t) or TOC_ENTRY_RE.match(t):
        return True
    return bool(TOC_LEADER_RE.search(t))


def _is_footnote_line(line: Line, page: Page, body_size: float) -> bool:
    """Is this line a note at the foot of its page?

    Two signals, either sufficient inside the bottom band: smaller type than
    the body text, or a line that opens with a note marker ("1", "12.", "[3]",
    "*", "†", "‡", "§"). The band starts at 0.78 of the page height so note
    runs are caught above the printed page number, which strip_furniture has
    usually removed already. Known limitation: roman-numeral note markers
    ("i.", "iv") are not recognised (backlog).
    """
    text = line.text
    if not text or page.height <= 0:
        return False
    if line.bottom <= page.height * FOOTNOTE_BAND:
        return False
    if PAGE_NUM_RE.match(text):
        return False  # a printed folio that furniture stripping missed
    if _is_toc_line(text):
        # a CONTENTS entry printed in the note zone: "21. THE SHARK MASSACRE.
        # 25" is marker-shaped, but a note never ends on a bare page number.
        return False
    if line.max_size < body_size * FOOTNOTE_SIZE_RATIO:
        return True
    return bool(NOTE_MARKER_RE.match(text))


def _verse_line(line: Line, left: float, col_width: float, em: float) -> bool:
    return (line.x0 - left) > 1.6 * em and line.width < 0.72 * col_width


def _heading_kind(line: Line, body_size: float, prev: Line | None, page: Page, em: float) -> str | None:
    text = line.text.strip()
    if not text or len(text) > 90:
        return None
    same_page = prev is not None and prev.page_no == line.page_no
    gap_before = (line.top - prev.bottom) if (prev is not None and same_page) else 0.0
    isolated = gap_before > 1.4 * max(1.0, line.bottom - line.top)

    m = CHAPTER_RE.match(text)
    if m:
        has_numeral = bool(m.group(1) or m.group(2))
        if has_numeral:
            return "heading"
        # bare "CHAPTER"/"CHAP." heading (incl. OCR-noised numerals like
        # "CHAPTER XGIV."). Isolation can't gate these: at a page top the
        # cross-page gap reads 0. Style does the work instead — real openers
        # are centered or all-caps; body lines that start with "chapter" are
        # long sentences ("chapter it was, headed 'Smeer'…").
        if len(text.split()) <= 8:
            centered = line.x0 > 0.22 * page.width
            caps_line = text == text.upper()
            unpunctuated = not text.endswith((".", ",", ";", "!", "?"))
            if unpunctuated or caps_line or centered:
                return "heading"
        return None
    if FRONT_MATTER_RE.match(text):
        return "heading"
    # short isolated line, larger than body (digital) — chapter-ish title.
    # Isolation must hold ON the page: a line merely starting a new page is
    # not a heading (that mistake splits paragraphs at every page break).
    # Body fragments end in sentence punctuation; titles don't.
    bigger = line.max_size >= body_size * 1.08
    caps = text == text.upper() and re.search(r"[A-Z]", text)
    titleish = len(text.split()) <= 8 and len(text) <= 60
    unpunctuated = not text.endswith((".", ",", ";", ":", "!", "?"))
    if isolated and titleish and unpunctuated and (bigger or caps):
        return "heading"
    return None


def _make_block(lines: list[Line], kind: str, body_size: float) -> Block:
    if kind in ("verse", "letter"):
        runs = _join_runs(lines, line_break=True)
    else:
        runs = _join_runs(lines, line_break=False)
    text = "".join(t for t, _ in runs)
    italics = sum(1 for l in lines if l.has_italic) / max(1, len(lines))
    size = max((l.max_size for l in lines), default=body_size)
    return Block(kind=kind, text=text, lines=lines, size=size, italic_ratio=italics, runs=runs)


PULL_PUNCT = ".,;:!?%)]}'’”"
OPEN_PUNCT = "([{/‘“"


def _join_runs(lines: list[Line], line_break: bool = False) -> list[tuple[str, bool]]:
    """Join span runs across lines, carrying italics and the hyphen rules."""
    runs: list[tuple[str, bool]] = []
    for line in lines:
        chunks = [(re.sub(r"\s+", " ", s.text), s.italic) for s in line.spans if s.text.strip()]
        if not chunks:
            continue
        chunks[0] = (chunks[0][0].lstrip(), chunks[0][1])
        chunks[-1] = (chunks[-1][0].rstrip(), chunks[-1][1])
        chunks = [(t, it) for t, it in chunks if t]
        if not chunks:
            continue
        if not runs:
            runs = chunks
            continue
        prev_text, prev_flag = runs[-1]
        first_text, first_flag = chunks[0]
        if prev_text.endswith(("-", "\u2010", "\u2011", "\u00ad")):
            head = prev_text.rstrip("-\u2010\u2011\u00ad").rstrip()
            keep_hyphen = not first_text[:1].islower()
            runs[-1] = (head + ("-" if keep_hyphen else ""), prev_flag)
            runs.extend(chunks)
        elif line_break:
            runs.append(("\n", False))
            runs.extend(chunks)
        elif first_text[:1] in PULL_PUNCT or prev_text[-1:] in OPEN_PUNCT:
            runs.extend(chunks)  # no separator: punctuation attaches
        else:
            if not prev_text.endswith(" ") and not first_text.startswith(" "):
                runs.append((" ", False))
            runs.extend(chunks)
    # drop empty chunks produced by edge trims
    return [(t, it) for t, it in runs if t]


def _join_lines(parts: list[str]) -> str:
    """Join lines into flowing text: hyphen resolution + single spaces."""
    out = ""
    for raw in parts:
        t = raw.strip()
        if not t:
            continue
        if not out:
            out = t
            continue
        if out.endswith(("-", "\u2010", "\u2011", "\u00ad")):
            head = out[:-1]
            if t[:1].islower():
                out = head + t          # de-hyphenate: "Moby-\nDick" stays "Moby-Dick" case
            else:
                out = head + "-" + t    # keep genuine hyphen
        elif t[:1] in ".,;:!?%)]}'’”":
            out += t
        elif out.endswith(("(", "[", "{", "‘", "“", "/")):
            out += t
        else:
            out += " " + t
    return re.sub(r"\s+", " ", out).strip()


def _join_paragraphs(blocks: list[Block], body_size: float) -> list[Block]:
    return blocks  # assembly already joins; kept for pipeline clarity


def _rejoin_dropcaps(blocks: list[Block], body_size: float) -> list[Block]:
    """Rejoin decorated first letters (drop caps) into their word."""
    out: list[Block] = []
    i = 0
    while i < len(blocks):
        b = blocks[i]
        nxt = blocks[i + 1] if i + 1 < len(blocks) else None
        if (
            b.kind == "paragraph"
            and nxt is not None
            and nxt.kind == "paragraph"
            and len(b.text) <= 2
            and DROP_CAP_RE.match(b.text.strip())
            and (b.size >= body_size * 1.15 or len(b.text) == 1)
        ):
            letter = b.text.strip()
            tail = nxt.text
            if tail[:1].islower() or tail[:1].isupper():
                nxt.text = letter + tail
                if nxt.runs:
                    nxt.runs = [(letter + nxt.runs[0][0], nxt.runs[0][1])] + nxt.runs[1:]
                else:
                    nxt.runs = [(letter + tail, False)]
                out.append(nxt)
                i += 2
                continue
        out.append(b)
        i += 1
    return out


# ---------------------------------------------------------------- chapters

def detect_chapters(blocks: list[Block]) -> list[Chapter]:
    """Group blocks into chapters around heading runs.

    Heading-run rules (verified against the Moby-Dick 1922 scan):
      run of 1-2 headings  → one chapter, titles joined with " — "
                             ("CHAPTER LXVI" + "THE SHARK MASSACRE")
      run of >=3 headings  → TOC page or title page, drop the whole run
                             (dotted-leader TOC lines drop separately)

    TOC region: after a "CONTENTS" heading, nothing opens a chapter until a
    real numeral'd chapter heading with body text behind it.
    """
    # pass 1: resolve heading runs
    resolved: list[Block] = []
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.kind != "heading":
            resolved.append(b)
            i += 1
            continue
        run = [b]
        j = i + 1
        while j < len(blocks) and blocks[j].kind == "heading":
            run.append(blocks[j])
            j += 1
        if len(run) >= 3:
            i = j  # TOC/title-page noise: drop the run
            continue
        title = " — ".join(r.text.strip() for r in run if r.text.strip())
        resolved.append(Block(kind="heading", text=title, size=run[0].size))
        i = j

    # pass 2: attach body to chapters, suppressing TOC regions.
    chapters: list[Chapter] = []
    cur: Chapter | None = None
    seen_first_heading = False
    in_toc = False
    for k, b in enumerate(resolved):
        if b.kind == "heading":
            if FRONT_TOC_RE.match(b.text):
                in_toc = True
                continue
            numeral = _numeral_heading(b.text)
            if in_toc and not (numeral and _has_body_ahead(resolved, k)):
                continue  # TOC entry or title page
            if _is_toc_line(b.text):
                continue
            if not _has_body_ahead(resolved, k):
                continue  # TOC entry / title page / end stamp
            in_toc = False
            cur = Chapter(title=b.text.strip() or "Untitled")
            chapters.append(cur)
            seen_first_heading = True
            continue
        if cur is None:
            cur = Chapter(title="Front Matter")
            chapters.append(cur)
        if in_toc:
            continue  # TOC region body: entries and column headers
        if _is_toc_line(b.text):
            continue  # TOC entry that survived the footnote/heading guards
        cur.blocks.append(b)

    if not seen_first_heading and chapters:
        chapters[0].title = "Body"
    chapters = [c for c in chapters if c.blocks]
    return chapters or [Chapter(title="Body", blocks=[b for b in resolved if b.kind != "heading"])]


def _has_body_ahead(blocks: list[Block], k: int, look: int = 6) -> bool:
    """Does real body text follow this heading?

    Numeral'd chapter headings ("CHAPTER 42", "PART II") get the lenient test:
    any paragraph of substance at all, because chapters may open with short
    extracts. Generic caps/title lines get the strict test: substantial text,
    because TOC entries and title pages are followed by short lines only.
    """
    numeral_heading = _numeral_heading(blocks[k].text)
    paras = []
    for b in blocks[k + 1:]:
        if b.kind == "heading":
            break
        if b.kind == "paragraph":
            paras.append(len(b.text))
        if len(paras) >= look:
            break
    if numeral_heading:
        return any(n >= 30 for n in paras)
    return any(n >= 120 for n in paras) or sum(n >= 40 for n in paras) >= 2


def _numeral_heading(text: str) -> bool:
    m = CHAPTER_RE.match(text)
    return bool(m and (m.group(1) or m.group(2)))


def chapterize(blocks: list[Block]) -> list[Chapter]:
    return detect_chapters(blocks)

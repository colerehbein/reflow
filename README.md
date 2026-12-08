# reflow

PDF → clean, reflowable EPUB. Built for small e-ink screens (4.3″ Xteink-class
devices, Kindles, Kobos) where a PDF page becomes unreadable mush but an EPUB
reflows to the font size you pick.

Reverse-engineered reference: **rifflepages.com** (PDF→EPUB service). Recon and
evidence ledger in [`recon/RECON.md`](recon/RECON.md) — REA passive CDP analysis
of their shipped client recovered the full product contract, including the
pipeline's own stage enum (`READING → OCR → LAYOUT → WRITING`) and the conversion
data model. The server-side algorithms remain their trade secret; this project
rebuilds the published behavior spec independently.

## What it fixes (the published contract)

- Scanned PDFs go through **OCR** first (tesseract @ 300 dpi) → real text
- **Running heads and page numbers removed**
- **Paragraphs joined across pages** (and across line-end hyphens)
- **Drop caps rejoined** into their word
- **Chapters become a real TOC** (nav), TOC pages themselves dropped
- **Footnotes separated** from body text (marker/band rules → `p.footnote`)
- **Italics kept** — inline `<i>` runs; scans recover them by ink-slant
- Verse, letters and scene breaks (`* * *`) kept as such
- **Scanned figures extracted** — illustrations cropped out of the page bitmap
- Output is deliberately simple XHTML — stock e-reader software parses it best

## Status of each promise

| promise | born-digital PDFs | scanned PDFs |
|---|---|---|
| OCR text recovery | n/a | tesseract 300 dpi |
| running heads / page numbers | yes | yes |
| paragraphs joined across pages | yes | yes |
| hyphen resolution | yes | yes |
| drop caps rejoined | yes (size-based) | yes (shape-based, best effort) |
| chapter TOC | yes | yes |
| italics kept | yes — inline `<i>` runs | yes — ink-slant classifier (synthetic-render validation: precision & recall 1.0, n=36) |
| footnotes separated | yes (marker/band rules) | yes (same rules; marker-based) |
| verse / scene breaks | yes | yes (indent-based) |
| images kept | yes (embedded figures) | yes — non-text ink regions cropped (Rackham Carol: 9/30 pages, 10 crops, mean area share 0.27) |

Known honest gaps vs the reference product:

- **Footnote detection is rule-based** (marker `[1]`/`1.`/`*†‡§` forms, size
  and bottom-band gates): notes need a marker or smaller type at the foot of
  the page. Roman-numeral markers (`i.`, `iv`) are not recognized, and a
  markerless note set at body size can bleed into the paragraph. Notes render
  as `p.footnote` blocks, not EPUB pop-up links.
- **Scan italics are validated on synthetic renders** (precision & recall 1.0
  against 36 known words) — real-scan accuracy is bounded by that, not equal
  to it; the slant classifier has not been scored on printed books.
- **Figure extraction is heuristic** (ink outside word boxes, ≥2% of page):
  catches plates, vignettes and drawings; art with text woven through it can
  crop imperfectly, and crops are not downsampled.
- **Two-column layouts** are not handled (single-column assumption).
- Small caps not reconstructed on scans (uppercase preserved as-is).

## Use

```bash
# system requirement: tesseract (macOS: brew install tesseract | Debian: apt install tesseract-ocr)
git clone https://github.com/colerehbein/reflow && cd reflow
uv venv && uv pip install -e .        # or: python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/reflow book.pdf -o book.epub
.venv/bin/reflow scan.pdf --json      # machine-readable report
```

No PDF handy? `reflow fixtures/synthetic.pdf -o demo.epub` runs the demo book
(2 chapters with planted defects: running heads, page numbers, drop cap,
hyphenation, scene break, cross-page paragraph).

Options: `--title --author --lang --dpi --workers --max-pages --no-ocr --force-ocr`.

The report mirrors the reference product's conversion model
(`pageCount, ocrPageCount, wordCount, chapterCount, scanned, …`) so outputs are
comparable.

## Layout

```
src/reflow/model.py      data model (spans → lines → pages → blocks → chapters)
src/reflow/read.py       READING: pymupdf text+layout extraction, scan detection
src/reflow/ocr.py        OCR: parallel tesseract, word boxes → lines
src/reflow/italics.py    scan italics: word-crop ink-slant classifier
src/reflow/figures.py    scan figures: non-text ink regions → cropped images
src/reflow/layout.py     LAYOUT: furniture strip, paragraph join, drop caps,
                         footnotes, chapters
src/reflow/write.py      WRITING: EPUB3 (ebooklib), one file per chapter
src/reflow/pipeline.py   READING → OCR → LAYOUT → WRITING + report
tests/                   run_tests + footnote, verse, figure, italics suites
recon/RECON.md           REA evidence ledger for rifflepages.com
```

## Tests

```bash
env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/run_tests.py            # 26
env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_footnotes.py       # 61
env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_verse.py           # 11
env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_figures.py         # 56
env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tests/test_ocr_enrichment.py  # 35
```

189 checks total. Every gap-closure package went through spec and
code-quality review with mutation probes — deleting a gate fails its test.

## License

Apache-2.0 — see [LICENSE](LICENSE). The REA recon artifacts under
`recon/scripts/` are third-party shipped assets kept out of version control
(see `recon/RECON.md`); they are not covered by this license.

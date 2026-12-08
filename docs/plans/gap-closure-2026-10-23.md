# Plan: close the three public gaps before Reddit post (2026-10-23)

Post gate: this plan's acceptance criteria + full suite green + sample pages
vision-checked + pushed. Execution model: subagent-driven development — one
implementer per package, then spec-compliance review, then code-quality review,
all claims verified on disk by the orchestrator.

## Package A — footnote separation + verse proof (correctness)

Owners: `src/reflow/layout.py`, `src/reflow/write.py`, `tests/test_footnotes.py`,
`tests/test_verse.py`. MUST NOT touch `src/reflow/ocr.py`, `tests/run_tests.py`.

Problem: footnote lines are fused into body paragraphs (measured: 0
footnote-class blocks in the 382-page Moby conversion). `Block(kind="footnote")`
exists in the model and the writer renders `p.footnote`, but the layout pass
never assigns it.

Acceptance:
1. TDD: failing tests first in `tests/test_footnotes.py`.
2. A note line is detected by: bottom band of its page (line bottom beyond
   ~0.78 × page height) AND (size < ~0.85 × book body_size OR begins with a
   note marker `[1]`, `2.`/`3)`, `* † ‡ §` — bare digits only with `[.)]` or
   a capitalized following word, so prose like "1941 was the year…" at a page
   bottom can never be a note). Note lines form their own blocks and can
   never merge into a body paragraph across any boundary (page or intra-page);
   a body paragraph resumes as a new block after a note. Consecutive notes
   with different markers form separate footnote blocks.
3. `Block(kind="footnote")` is actually assigned; notes render as
   `<p class="footnote">` in the EPUB with the marker preserved at the start.
4. Verse: add `tests/test_verse.py` proving indented short-line runs render as
   `<p class="verse">` with `<br/>` line breaks (in-memory Lines fixture).
5. All 26 existing tests in `tests/run_tests.py` still pass (run it; do not
   edit it).
6. Commit locally as Cole Rehbein; do NOT push.

## Package B — OCR enrichment: scan italics + scanned figures

Owners: `src/reflow/italics.py` (new), `src/reflow/figures.py` (new),
`src/reflow/ocr.py`, `src/reflow/pipeline.py`, `tests/test_ocr_enrichment.py`.
MUST NOT touch `src/reflow/layout.py`, `src/reflow/write.py`, `tests/run_tests.py`.

Acceptance:
1. Scan italics: word-level ink-slant classifier (word crop from the 300 dpi
   render, binarized; per-row ink centroids vs row regression slope, or
   equivalent) sets `FLAG_ITALIC` on OCR spans. Measured precision/recall
   against a synthetic render with known italic positions must both be >= 0.8;
   report the confusion counts.
2. Scanned figures: on OCR'd pages, ink outside word boxes forms regions;
   regions above ~2% of page area and below full-page are cropped from the
   render and attached as `ImageRef`s in reading order (they already flow into
   the EPUB via image events). Validate on a synthetic "scan" (PDF page with
   text + embedded figure, processed with `--force-ocr`) and on
   `fixtures/christmas_carol.pdf` if present: plates must appear as images.
3. New tests in `tests/test_ocr_enrichment.py`; all 26 existing tests pass.
4. Commit locally as Cole Rehbein; do NOT push.

## Integration gate (orchestrator, after A and B)

- Rebuild Moby-Dick + Christmas Carol EPUBs; calibre round trip.
- Render sample pages to PNG, vision-check before delivery.
- Update README/NOTES claims to measured reality; push; fresh-clone stranger
  re-test.

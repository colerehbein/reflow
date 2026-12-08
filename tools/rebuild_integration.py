"""Integration rebuild: convert the two corpus books with the current pipeline
and report the gap-closure features actually present in the output.

Usage: env -u PYTHONPATH PYTHONPATH=src .venv/bin/python tools/rebuild_integration.py
Writes out/moby1922.epub, out/christmas_carol.epub and out/integration_report.json.
"""
import json
import os
import re
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from reflow.pipeline import convert  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT = os.path.join(ROOT, "out")
os.makedirs(OUT, exist_ok=True)

BOOKS = [
    ("fixtures/moby1922.pdf", "out/moby1922.epub"),
    ("fixtures/christmas_carol.pdf", "out/christmas_carol.epub"),
]


def xhtml_of(epub_path):
    with zipfile.ZipFile(epub_path) as z:
        return "".join(
            z.read(n).decode("utf-8", "replace")
            for n in z.namelist()
            if n.endswith((".xhtml", ".html"))
        ), z.namelist()


def report(pdf_rel, epub_rel):
    pdf = os.path.join(ROOT, pdf_rel)
    epub = os.path.join(ROOT, epub_rel)
    if not os.path.exists(pdf):
        return {"input": pdf_rel, "error": "fixture missing"}
    summary = convert(pdf, epub, force_ocr=True)
    xhtml, names = xhtml_of(epub)
    media = [n for n in names if n.startswith("EPUB/images/")]
    text = re.sub(r"<[^>]+>", " ", xhtml)
    return {
        "input": pdf_rel,
        "output": epub_rel,
        "convert_summary": summary,
        "chapters": len([n for n in names if re.search(r"ch\d+.*\.xhtml$", n)]),
        "words": len(text.split()),
        "footnote_blocks": xhtml.count('class="footnote"'),
        "italic_runs": xhtml.count("<i>") + xhtml.count("<i "),
        "verse_blocks": xhtml.count('class="verse"'),
        "figure_imgs": xhtml.count("<img "),
        "media_files": len(media),
        "epub_bytes": os.path.getsize(epub),
    }


def main():
    results = []
    for pdf_rel, epub_rel in BOOKS:
        print(f"== {pdf_rel} ==", flush=True)
        try:
            r = report(pdf_rel, epub_rel)
        except Exception as e:  # keep going: report the failure honestly
            r = {"input": pdf_rel, "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(r), flush=True)
        results.append(r)
    with open(os.path.join(OUT, "integration_report.json"), "w") as f:
        json.dump(results, f, indent=2)
    print("wrote out/integration_report.json", flush=True)


if __name__ == "__main__":
    main()

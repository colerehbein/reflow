"""Corpus inspection: pages, text layer, images in a PDF.
Run: .venv/bin/python tools/probe_corpus.py fixtures/christmas_carol.pdf
"""
import sys

import pymupdf

pdf = sys.argv[1]
d = pymupdf.open(pdf)
n = len(d)
chars = 0
img_pages = 0
multi_img = 0
for p in d:
    chars += len(p.get_text().strip())
    imgs = p.get_images(full=True)
    if len(imgs) >= 1:
        img_pages += 1
    if len(imgs) >= 2:
        multi_img += 1
print(f"pages: {n} | extractable chars: {chars} | pages with images: {img_pages} | pages with 2+ images: {multi_img}")
for i in (0, 3, min(10, n - 1)):
    print(f"p{i} text sample:", repr(d[i].get_text()[:120]))

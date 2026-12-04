"""Réduit les captures PNG (largeur <= 1100 px, palette 128 couleurs) pour rester sous 300 Ko."""

import sys
from pathlib import Path

from PIL import Image

for p in map(Path, sys.argv[1:]):
    im = Image.open(p).convert("RGB")
    if im.width > 1100:
        im = im.resize((1100, round(im.height * 1100 / im.width)), Image.Resampling.LANCZOS)
    for colors in (128, 96, 64):
        im.quantize(colors, dither=Image.Dither.FLOYDSTEINBERG).save(p, optimize=True)
        if p.stat().st_size <= 300_000:
            break
    print(p, p.stat().st_size)

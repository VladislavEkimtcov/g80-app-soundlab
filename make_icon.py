#!/usr/bin/env python3
"""The launcher icon: a microphone in front of sound waves, white on transparent, 140x140.  make_icon.py data/icon.png"""
import sys

from PIL import Image, ImageDraw

S = 560
im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
W, w = (255, 255, 255, 255), 26
d.rounded_rectangle((220, 90, 340, 310), 60, outline=W, width=w)
d.arc((165, 175, 395, 385), 0, 180, fill=W, width=w)
d.line([(280, 380), (280, 460)], fill=W, width=w)
d.line([(200, 460), (360, 460)], fill=W, width=w)
for r in (60, 130):
    d.arc((130 - r, 200 - r, 130 + r, 200 + r), 130, 230, fill=W, width=w)
    d.arc((430 - r, 200 - r, 430 + r, 200 + r), -50, 50, fill=W, width=w)
im.resize((140, 140), Image.LANCZOS).save(sys.argv[1])

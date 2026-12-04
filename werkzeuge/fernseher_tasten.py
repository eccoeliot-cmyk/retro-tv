"""Erzeugt static/fernseher.jpg aus dem Originalfoto mit leerem Bedienfeld rechts am Gerät.

Beschriftungen, Tasten und Lampe des Fotos werden entfernt; die Fläche wird zeilenweise aus dem Gehäuse
links und rechts davon aufgefüllt (plus Körnung aus einer sauberen Gehäusefläche). Die Tasten setzt die
Oberfläche selbst darauf (static/index.html, .tv-pult).
Start: python werkzeuge/fernseher_tasten.py
"""
import random
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
QUELLE = ROOT / "image_8c4e0db7.jpg"
ZIEL = ROOT / "static" / "fernseher.jpg"
X0, X1, Y0, Y1 = 1214, 1384, 66, 446        # Beschriftungen, Tasten, Lampe

im = Image.open(QUELLE).convert("RGB")
px = im.load()
random.seed(7)
probe = [px[x, y] for x in range(1240, 1350) for y in range(445, 470)]
mittel = [sum(c[i] for c in probe) / len(probe) for i in range(3)]
koernung = [tuple(c[i] - mittel[i] for i in range(3)) for c in probe]
for y in range(Y0, Y1):
    l, r = px[X0 - 3, y], px[X1 + 2, y]
    for x in range(X0, X1):
        t = (x - X0) / (X1 - X0)
        k = random.choice(koernung)
        px[x, y] = tuple(int(max(0, min(255, l[i] * (1 - t) + r[i] * t + k[i] * 0.8))) for i in range(3))
rand = im.crop((X0 - 2, Y0 - 2, X1 + 2, Y1 + 2)).filter(ImageFilter.GaussianBlur(0.7))
im.paste(rand, (X0 - 2, Y0 - 2))
im.save(ZIEL, quality=92)
print("geschrieben:", ZIEL)

"""Symbole für die Tasten am Fernseher: schneidet aus der Symboltafel (8 × 5 Felder, dunkle Linien auf Weiß)
die benötigten Symbole aus und legt sie nebeneinander als Maske in static/tasten.png ab (Deckkraft = Dunkelheit).

Start:  python werkzeuge/tasten_symbole.py [symboltafel.jpg]
Die Reihenfolge in TASTEN ist zugleich die Position --i im CSS (static/index.html, .pt button::after).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent
QUELLE = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "image_5f6f851b.jpg"
ZIEL = ROOT / "static" / "tasten.png"
SPALTEN, ZEILEN, GROESSE = 8, 5, 96

# data-tv-Name → (Zeile, Spalte) in der Symboltafel
TASTEN = [
    ("power", 0, 0), ("info", 0, 1), ("ch+", 1, 0), ("ch-", 1, 1), ("vol+", 1, 2), ("vol-", 1, 3),
    ("kon+", 3, 0), ("kon-", 3, 1), ("farbe+", 4, 0), ("farbe-", 4, 1), ("up", 3, 2), ("down", 3, 3),
    ("skip", 0, 5), ("merken", 0, 7), ("sperren", 4, 7), ("antenne", 2, 5), ("roehre", 1, 6), ("vollbild", 1, 7),
    ("videothek", 2, 6), ("video", 2, 7), ("speichern", 3, 6), ("laden", 3, 5), ("ki", 4, 4), ("tv", 4, 5),
]


def main() -> None:
    tafel = ImageOps.grayscale(Image.open(QUELLE))
    b, h = tafel.size
    fb, fh = b / SPALTEN, h / ZEILEN
    blatt = Image.new("LA", (GROESSE * len(TASTEN), GROESSE), (0, 0))
    for i, (_, z, s) in enumerate(TASTEN):
        feld = tafel.crop((round(s * fb), round(z * fh), round((s + 1) * fb), round((z + 1) * fh)))
        maske = ImageOps.invert(feld).point(lambda v: 0 if v < 40 else min(255, (v - 40) * 2))
        box = maske.getbbox()
        if not box:
            raise SystemExit(f"Feld {z}/{s} ist leer")
        maske = maske.crop(box)
        rand = GROESSE - 8
        f = rand / max(maske.size)
        maske = maske.resize((max(1, round(maske.width * f)), max(1, round(maske.height * f))), Image.LANCZOS)
        symbol = Image.new("LA", maske.size, (0, 0))
        symbol.putalpha(maske)
        blatt.paste(symbol, (i * GROESSE + (GROESSE - maske.width) // 2, (GROESSE - maske.height) // 2))
    blatt.save(ZIEL, optimize=True)
    print(f"{ZIEL}  ({len(TASTEN)} Symbole, {ZIEL.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()

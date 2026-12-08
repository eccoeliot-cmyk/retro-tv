"""Probe Musik-Sender: nur Musikclips nach deinem Geschmack – keine Konzerte, Dokus, Podcasts, Shows, Reaktionen.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen.
Start:  python proben/t_musik.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, musik, sender as sd  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def v(titel, kanal="Kanal", minuten=4.0, topics=("musik",)):
    return {"title": titel, "channel_title": kanal, "duration_s": int(minuten * 60), "topics": list(topics),
            "format": "kurzbeitrag", "published_at": "2020-01-01T00:00:00Z"}


print("1. Clips ja")
for t, k, m in [("The Chemical Brothers - Hey Boy Hey Girl (Official Music Video)", "The Chemical Brothers", 4.8),
                ("MEUTE - Reset", "MEUTE", 6), ("Da Hool - meet her at the Loveparade - Official Video (HQ)", "kosmorecords", 4),
                ("Sting - Russians", "StingVEVO", 4), ("Nena - 99 Luftballons (Offizielles Musikvideo)", "Nena", 4)]:
    pruefe(t[:60], musik.ist_clip(v(t, k, m)))

print("2. Konzerte, Dokus, Reaktionen, Shows nein")
for t, k, m in [("Seeed - Live beim Lollapalooza 2015 in Berlin (HD)", "Seeed", 83),
                ("Nina Chuba feat. Tokio Hotel - Fata Morgana (LIVE Hamburg 2026)", "Nina Chuba", 4),
                ("Pennywise – \"Stand By Me\" live, Vainstream 2026 | Rockpalast", "WDR Rockpalast", 3),
                ("Drummer Reacts to I'm the Only Ghost", "Covers & Commentary", 10),
                ("Rio Reiser: Vom Rebell zum Schlagerstar | Rockpalast", "WDR Rockpalast", 6),
                ("Für Allegra bricht der Poptitan die Regeln | Das Supertalent 2017", "Das Supertalent", 9),
                ("Fabi Rommel - Daheim | Stand Up Comedy | Ganzes Programm", "Fabi Rommel", 70),
                ("MEUTE - Rooftop Session [Full Length]", "MEUTE", 30),
                ("Musik-Podcast: Wie entsteht ein Hit?", "Studio", 8),
                ("Eminem - Lose Yourself (Official Video)", "EminemVEVO", 0.5)]:
    pruefe(t[:60], not musik.ist_clip(v(t, k, m)))

print("3. Sender-Profil")
prof = next(s for s in sd.alle() if s["id"] == "musik")
jetzt = datetime.now(timezone.utc)
pruefe("Clip passt auf den Musik-Sender", sd.passt(v("MEUTE - Reset", "MEUTE", 6), jetzt, prof))
pruefe("Konzert passt nicht", not sd.passt(v("Seeed - Live in Berlin", "Seeed", 8), jetzt, prof))
pruefe("Clip ohne Musik-Thema passt nicht", not sd.passt(v("MEUTE - Reset", "MEUTE", 6, topics=()), jetzt, prof))
pruefe("Clip über das Thema „musikclips“", sd.passt(v("X - Y (Official Video)", "X", 3, topics=("musikclips",)), jetzt, prof))

print("4. Geschmack aus dem Verlauf")
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_musik_"))
try:
    db.db_path = lambda: tmp / "m.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        for t, k, n in [("MEUTE - Reset", "MEUTE", 3), ("MEUTE - Molecular", "MEUTE", 3),
                        ("Da Hool - meet her at the Loveparade - Official Video (HQ)", "kosmorecords", 3),
                        ("Sting - Russians", "Sting", 1), ("Fabi Rommel - Daheim | Stand Up Comedy", "Fabi Rommel", 5),
                        ("Wie funktioniert ein Motor?", "Technikkanal", 9)]:
            c.execute("INSERT INTO watch_history (title, channel_title, times, imported_at) VALUES (?,?,?,?)",
                      (t, k, n, db.now_iso()))
    g = musik.geschmack()
    pruefe(f"Künstler erkannt: {g}", g[:1] == ["MEUTE"] and "Da Hool" in g and "Sting" in g)
    pruefe("Comedy und Sonstiges nicht", "Fabi Rommel" not in g and len(g) == 3)
    pruefe("Suchbegriffe nach Geschmack zuerst", musik.suchbegriffe()[0] == "MEUTE official music video")
    pruefe("Interesse „musikclips“ angelegt", bool(db.one("SELECT 1 AS x FROM interests WHERE id='musikclips'")))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

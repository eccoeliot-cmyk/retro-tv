"""Probe Taste ZUFALL im Regal: nur Spielfilme (keine Serie, keine Doku), Note ab 6,5, noch nicht gesehen;
Genres passend zu den Interessen kommen öfter dran.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen.
Start:  python proben/t_zufall.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, profile, videothek  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


# video_id, titel, genre, imdb, stimmen, gespielt
FILME = [("gut_kom", "Gute Komödie", "Komödie", 7.5, 5000, 0),
         ("gut_hor", "Guter Horror", "Horror", 7.5, 5000, 0),
         ("schwach", "Schwacher Film", "Komödie", 5.9, 5000, 0),
         ("wenig", "Kaum bewertet", "Komödie", 9.0, 10, 0),
         ("gesehen", "Schon gesehen", "Komödie", 8.0, 5000, 1),
         ("doku", "Die Doku über Rom", "Drama", 8.0, 5000, 0)]

tmp = Path(tempfile.mkdtemp(prefix="tv_probe_zufall_"))
try:
    db.db_path = lambda: tmp / "z.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        videothek.init(c)
    with db.tx() as c:
        for vid, titel, genre, note, stimmen, gesp in FILME:
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,5400,1,0,'[]','videothek',"
                      "'probe','','')", (vid, "UC", "Kanal", titel))
            c.execute("INSERT INTO videothek_filme (video_id, titel, genre, wikidata, imdb_note, imdb_stimmen, gespielt, "
                      "kanal, dauer_s, link, aufgenommen) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (vid, titel, genre, "Q" + vid, note, stimmen, gesp, "Kanal", 5400, "", db.now_iso()))

    profile.compute = lambda: profile.Profile(weights={"comedy": 3.0}, learned={}, channel_score={}, completed=set(),
                                              views=0)
    zuege = Counter(videothek.zufall()["id"] for _ in range(400))
    pruefe(f"nur gute, ungesehene Spielfilme ({dict(zuege)})", set(zuege) <= {"gut_kom", "gut_hor"})
    pruefe("Komödie (Interesse comedy) kommt öfter", zuege["gut_kom"] > zuege["gut_hor"] * 1.8)
    pruefe("Horror kommt trotzdem vor", zuege["gut_hor"] > 0)
    with db.tx() as c:
        c.execute("UPDATE videothek_filme SET gespielt=1 WHERE video_id IN ('gut_kom','gut_hor')")
    pruefe("nichts Passendes mehr → None", videothek.zufall() is None)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

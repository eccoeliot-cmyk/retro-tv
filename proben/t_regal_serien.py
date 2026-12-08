"""Probe Videothek-Regal: nur Spielserien und in der Wikipedia geführte Doku-Reihen – keine Shows, unbekannten Dokus.

Ohne Datenbank: serien.alle() und staffelvideos() werden nachgebildet. Auf den Sendern laufen Shows weiter
(dort wird nichts gefiltert) – geprüft wird nur, was als Kassette ins Regal kommt.

Start:  python proben/t_regal_serien.py
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import serien  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def serie(name, kanal="Tschakko", kategorien=None, folgen=5, doku_titel=0):
    return {"schluessel": serien.schluessel(name), "name": name, "kanaele": {kanal}, "kategorien": kategorien,
            "doku_titel": doku_titel, "sender": set(), "themen": Counter(), "formate": Counter({"serie": folgen}),
            "folgen": [{"video_id": f"v{name[:4]}{i}", "staffel": 1, "folge": i, "dauer_s": 2700, "bild": None,
                        "kanal": kanal} for i in range(1, folgen + 1)]}


S = serien.spielserie
print("Spielserien bleiben")
pruefe("Krimiserie ohne Wikipedia", S(serie("Der Kommissar")))
pruefe("Sitcom von Comedy Central", S(serie("Broad City", "Comedy Central Deutschland", {"Comedy-Fernsehserie"})))
pruefe("„Die Zwei“ trotz Folge „Der Tod kommt Live“", S(serie("Die Zwei")))
pruefe("eine Folge „Die Reportage“ reicht nicht", S(serie("Polizeiinspektion 1", doku_titel=1)))
pruefe("Sitcom von Reupload-Kanälen", S(serie("The King of Queens", "Noah Kessler TikToks")))

print("Wikipedia-Doku-Reihe darf ins Regal")
pruefe("Dokumentarreihe aus der Wikipedia", S(serie("Terra X", "ZDF", {"Dokumentarreihe"})))
pruefe("Wikipedia-Kategorie zählt vor Schlagwort im Namen", S(serie("Die Show der Geschichte", "ZDF", {"Dokumentarreihe"})))
pruefe("Wikipedia-Show bleibt draußen", not S(serie("Irgendwas", "RTL", {"Fernsehshow"})))

print("Shows und unbekannte Dokus bleiben draußen")
for name, kanal in [("Wipeout USA", "Wipeout"), ("Takeshi's Castle", "Takeshis Castle Collection"),
                    ("Roast Battle", "Comedy Central Deutschland"), ("John Oliver's New York Stand-Up Show", "CC"),
                    ("Die Idil und Ingmar Show", "Comedy Central Deutschland"), ("Robot Wars", "Robot Wars"),
                    ("Wrestling´s Greatest Rumbles", "CiNENET"), ("Funny Videos - Silent Library", "TrollTV"),
                    ("Der Fall X", "ARD CrimeTime"), ("dm vs. Rossmann", "RTL Doku"), ("Mein Podcast", "Studio")]:
    pruefe(f"{name} [{kanal}]", not S(serie(name, kanal)))
pruefe("meist „Doku“ im Titel (unbekannt)", not S(serie("Die Medici", "S H", folgen=4, doku_titel=4)))

print("Kassetten im Regal")
alt_alle, alt_sv = serien.alle, serien.staffelvideos
try:
    serien.alle = lambda: {s["schluessel"]: s for s in [serie("Der Alte"), serie("Wipeout USA", "Wipeout")]}
    serien.staffelvideos = lambda: [
        {"video_id": "a", "schluessel": "auf achse", "name": "Auf Achse", "staffel": 2, "duration_s": 9000,
         "thumbnail": None, "channel_title": "Fernsehschätze", "title": "Auf Achse Staffel 2 komplett"},
        {"video_id": "b", "schluessel": "takeshis castle", "name": "Takeshi's Castle", "staffel": 1,
         "duration_s": 9000, "thumbnail": None, "channel_title": "Fun", "title": "Takeshi's Castle Staffel 1"},
        {"video_id": "c", "schluessel": "rom doku", "name": "Rom", "staffel": 1, "duration_s": 9000,
         "thumbnail": None, "channel_title": "Geschichte", "title": "Rom – Doku Staffel 1"}]
    import tv.serien as modul
    alt_db = modul.db.rows
    modul.db.rows = lambda sql, p=(): []                   # keine Cover
    namen = {k["serie"] for k in serien.kassetten()}
    modul.db.rows = alt_db
finally:
    serien.alle, serien.staffelvideos = alt_alle, alt_sv
pruefe("Serie im Regal", "Der Alte" in namen)
pruefe("Show nicht im Regal", "Wipeout USA" not in namen)
pruefe("ganze Staffel einer Serie im Regal", "Auf Achse" in namen)
pruefe("ganze Staffel einer Show nicht im Regal", "Takeshi's Castle" not in namen)
pruefe("Staffel-Video mit Doku im Titel nicht im Regal", "Rom" not in namen)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

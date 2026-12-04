"""Probe Taste SPEICHERN: laufende Sendung speichern, Liste, später wieder abspielen (von vorn / ab Stelle), löschen.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen.
Start:  python proben/t_gespeichert.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, gespeichert as gs, planner  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_gespeichert_"))
try:
    db.db_path = lambda: tmp / "g.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        for vid, titel, dauer in (("vidA", "Die Anstalt vom 1. Dezember", 3300), ("vidB", "Laufende Sendung", 1800)):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,?,1,0,'[]','geeignet','probe','','')",
                      (vid, "UCk", "ZDF Satire", titel, dauer))
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, sender) "
                  "VALUES ('vidB','regulaer','Probe','laeuft',?, 'haupt')", (db.now_iso(),))

    print("1. Speichern")
    e = gs.speichern("vidA", 754.4)
    pruefe("Titel, Kanal, Link und Stelle gespeichert", e["titel"] == "Die Anstalt vom 1. Dezember"
           and e["kanal"] == "ZDF Satire" and e["link"] == "https://www.youtube.com/watch?v=vidA"
           and e["link_stelle"] == "https://www.youtube.com/watch?v=vidA&t=754s" and int(e["position_s"]) == 754)
    gs.speichern("vidA", 1200)
    pruefe("nochmal speichern: kein Doppel, neue Stelle", len(gs.liste()) == 1 and int(gs.liste()[0]["position_s"]) == 1200)
    pruefe("am Ende gespeichert → später von vorn", gs.speichern("vidA", 3295)["position_s"] is None)
    gs.speichern("vidA", 754)
    try:
        gs.speichern("gibtsnicht", 1)
        pruefe("Unbekanntes Video abgelehnt", False)
    except ValueError:
        pruefe("Unbekanntes Video abgelehnt", True)

    print("2. Wieder abspielen")
    planner.gespeichert_abspielen("vidA", ab_stelle=True)
    jetzt = db.one("SELECT * FROM program_schedule WHERE status='laeuft'")
    alt = db.one("SELECT status FROM program_schedule WHERE video_id='vidB'")
    pruefe("läuft sofort ab der gespeicherten Stelle", jetzt and jetzt["video_id"] == "vidA" and jetzt["kind"] == "gespeichert"
           and jetzt["start_s"] == 754 and "ab 12:34" in jetzt["reason"])
    pruefe("vorherige Sendung unterbrochen (fortsetzbar)", alt["status"] == "unterbrochen")
    planner.gespeichert_abspielen("vidA", ab_stelle=False)
    jetzt = db.one("SELECT * FROM program_schedule WHERE status='laeuft'")
    pruefe("von vorn", jetzt["video_id"] == "vidA" and not jetzt["start_s"] and "von vorn" in jetzt["reason"])
    pruefe("bleibt in der Liste nach dem Abspielen", len(gs.liste()) == 1)

    print("2b. Kassetten: feste Fächer, erste freie Kassette")
    with db.tx() as c:
        for vid in ("vidC", "vidD"):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,?,1,0,'[]','geeignet','probe','','')",
                      (vid, "UCk", "Kanal", "Titel " + vid, 600))
    fa = gs.speichern("vidB", 10)["fach"]; fc = gs.speichern("vidC", 10)["fach"]
    pruefe("neue Einträge auf die nächsten Kassetten", (gs.eintrag("vidA")["fach"], fa, fc) == (0, 1, 2))
    pruefe("nochmal speichern behält die Kassette", gs.speichern("vidB", 99)["fach"] == 1)
    gs.loeschen(gs.eintrag("vidB")["id"])
    pruefe("gelöschte Kassette wird frei, die anderen bleiben liegen",
           gs.eintrag("vidC")["fach"] == 2 and gs.speichern("vidD", 5)["fach"] == 1)
    for vid in ("vidC", "vidD"):
        gs.loeschen(gs.eintrag(vid)["id"])

    print("3. Löschen und Oberfläche")
    pruefe("löschen", gs.loeschen(gs.liste()[0]["id"]) and gs.liste() == [])
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    server = (ROOT / "server.py").read_text(encoding="utf-8")
    pruefe("Taste SPEICHERN am Gerät mit Leuchtdiode, Liste „Gespeichert“",
           'data-tv="speichern"' in html and 'data-led="speichern"' in html and 'id="gs-liste"' in html)
    pruefe("Taste LADEN und Kassettenstapel mit Handschrift", 'data-tv="laden"' in html and 'id="kassetten"' in html
           and "/static/kassetten.jpg" in html and "Caveat" in html and (ROOT / "static" / "kassetten.jpg").exists())
    pruefe("Server: speichern, abspielen, löschen", all(x in server for x in
           ('"/api/gespeichert"', '"/api/gespeichert/abspielen"', '"/api/gespeichert/loeschen"')))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

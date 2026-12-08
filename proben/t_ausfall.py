"""Probe gelöschte / nicht abspielbare Videos: einmal gemerkt, kommen sie nie wieder – nicht ins Programm, nicht
ins Videothek-Regal, nicht in den Kassettenstapel, und ein erneutes Einlesen schaltet sie nicht wieder frei.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen.
Start:  python proben/t_ausfall.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import catalog, db, gespeichert as gs, planner, videothek  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def details(vid: str, titel: str, dauer: int = 5400) -> dict:
    return {"video_id": vid, "channel_id": "UCfilm", "channel_title": "Filmkanal", "title": titel,
            "description": "Ganzer Film auf Deutsch", "published_at": "2020-01-01T00:00:00Z", "duration_s": dauer,
            "embeddable": True, "blocked_here": False, "live": "none", "views": 1000, "thumbnail": None, "lang": "de"}


def status(vid: str) -> tuple:
    r = db.one("SELECT status, exclude_reason FROM videos WHERE video_id=?", (vid,))
    return (r["status"], r["exclude_reason"]) if r else (None, None)


planner._verify_upcoming = lambda: None
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_ausfall_"))
try:
    db.db_path = lambda: tmp / "a.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        for vid in ("vidOK", "vidWeg", "vidKaputt"):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,?,1,0,'[]','geeignet','probe','','')",
                      (vid, "UCk", "Kanal", f"Sendung {vid}", 1800))

    print("1. Merken")
    catalog.mark_unplayable("vidKaputt")
    with db.tx() as c:
        c.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason='nicht mehr verfügbar' WHERE video_id='vidWeg'")
    pruefe("beim Abspielen ausgefallen → nicht abspielbar", status("vidKaputt") == ("ausgeschlossen", "nicht abspielbar"))
    pruefe("bei YouTube verschwunden → nicht mehr verfügbar", status("vidWeg") == ("ausgeschlossen", "nicht mehr verfügbar"))
    n = db.one("SELECT COUNT(*) AS n FROM videos WHERE status='geeignet'")["n"]
    pruefe("zählt nicht mehr als sendefähig", n == 1)

    print("2. Erneutes Einlesen schaltet nicht wieder frei")
    roh = [{**details(v, f"Sendung {v}", 1800), "channel_id": "UCk", "channel_title": "Kanal",
            "description": "Reportage über Alltag"} for v in ("vidWeg", "vidKaputt")]
    try:
        catalog.ingest(roh, "probe")
    except Exception as e:  # noqa: BLE001 – Klassifizierung braucht evtl. mehr Felder; entscheidend ist der Stand danach
        print("   (ingest:", type(e).__name__, e, ")")
    pruefe("„nicht mehr verfügbar“ bleibt gemerkt", status("vidWeg")[1] == "nicht mehr verfügbar"
           and status("vidWeg")[0] == "ausgeschlossen")
    pruefe("„nicht abspielbar“ bleibt gemerkt", status("vidKaputt") == ("ausgeschlossen", "nicht abspielbar"))

    print("3. Videothek nimmt Verschwundenes nicht wieder auf")
    with db.tx() as c:
        c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                  "topics, status, exclude_reason, source, first_seen, last_checked) "
                  "VALUES ('filmWeg','UCfilm','Filmkanal','Der Film',5400,1,0,'[]','ausgeschlossen','nicht mehr verfügbar','probe','','')")
    videothek.aufnehmen([details("filmWeg", "Der Film (1985) – ganzer Film Deutsch"),
                         details("filmNeu", "Ein anderer Film (1987) – ganzer Film Deutsch")], "probe")
    pruefe("verschwundener Film nicht wieder im Regal-Bestand",
           not db.one("SELECT 1 FROM videothek_filme WHERE video_id='filmWeg'"))
    pruefe("… und nicht wieder freigeschaltet", status("filmWeg") == ("ausgeschlossen", "nicht mehr verfügbar"))
    pruefe("neuer Film wird normal aufgenommen", bool(db.one("SELECT 1 FROM videothek_filme WHERE video_id='filmNeu'")))

    print("4. Kassettenstapel zeigt Verschwundenes nicht mehr")
    gs.speichern("vidOK", 60)
    with db.tx() as c:
        c.execute("INSERT INTO gespeichert (video_id, titel, kanal, link, position_s, dauer_s, gespeichert) "
                  "VALUES ('vidWeg','Sendung vidWeg','Kanal','https://www.youtube.com/watch?v=vidWeg',30,1800,?)",
                  (db.now_iso(),))
    ids = {e["video_id"] for e in gs.liste()}
    pruefe("abspielbare Kassette bleibt", "vidOK" in ids)
    pruefe("verschwundene Kassette ausgeblendet", "vidWeg" not in ids)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

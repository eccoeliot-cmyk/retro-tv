"""Probe Pause bei LINEAR an: Das Programm läuft während der Pause weiter; beim Fortsetzen geht es dort weiter,
wo es inzwischen wäre. Selbst Gewähltes (Film) wartet.

Leere Wegwerf-Datenbank, simulierte Uhr, Planung durch Stellvertreter ersetzt. Keine YouTube-Abfragen.
Start:  python proben/t_pause.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, sender as sd  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


T = [datetime(2026, 12, 3, 20, 7, 0, tzinfo=timezone.utc)]     # 20:07:00 → 7 min nach dem halben Stundenschlag
db.now = lambda: T[0]
db.now_iso = lambda: T[0].isoformat(timespec="seconds")
planner._verify_upcoming = lambda: None

VORRAT = {"haupt": [("h1", 1800), ("h2", 600), ("h3", 1200), ("h4", 900), ("h5", 1500), ("h6", 1500)],
          "doku": [("d1", 2400), ("d2", 3000), ("d3", 2700), ("d4", 1800), ("d5", 1800), ("d6", 1800)]}


def ersatz_fill(now=None, resume_first=False) -> int:
    """Stellvertreter: plant für den aktiven Sender die nächsten Videos aus seinem Vorrat (je höchstens einmal)."""
    sid = sd.aktiv_id()
    schon = {r["video_id"] for r in db.rows("SELECT video_id FROM program_schedule")}
    offen = db.one("SELECT COUNT(*) AS n FROM program_schedule WHERE status IN ('laeuft','geplant')")["n"]
    n = 0
    with db.tx() as c:
        for vid, _ in VORRAT[sid]:
            if offen + n >= 3 or vid in schon:
                continue
            c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, sender) "
                      "VALUES (?, 'regulaer', 'Probe', 'geplant', ?, ?)", (vid, db.now_iso(), sid))
            n += 1
    return n


planner.fill = ersatz_fill


def stand(sid: str | None = None) -> list[dict]:
    q = "SELECT id, video_id, kind, status, start_s, virt_ab, sender FROM program_schedule"
    return db.rows(q + (" WHERE sender=?" if sid else "") + " ORDER BY id", (sid,) if sid else ())


def von(vid: str) -> dict:
    return db.one("SELECT * FROM program_schedule WHERE video_id=? ORDER BY id DESC LIMIT 1", (vid,))


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_pause_"))
try:
    db.db_path = lambda: tmp / "p.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        for liste in VORRAT.values():
            for vid, dauer in liste:
                c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, "
                          "blocked_here, topics, status, source, first_seen, last_checked) "
                          "VALUES (?,?,?,?,?,1,0,'[]','geeignet','probe','','')", (vid, "UCx", "Kanal", vid, dauer))
        c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                  "topics, status, source, first_seen, last_checked) VALUES ('film1','UCf','Kino','Film',5400,1,0,'[]',"
                  "'videothek','probe','','')")
        sd.setzen(c, "haupt")
    planner.fill()
    planner._promote_next()
    planner.fill()
    laeuft = lambda: db.one("SELECT * FROM program_schedule WHERE status='laeuft'")

    print("1. Kurze Pause (5 min) mitten in h1")
    vorher = stand()
    r = planner.pause_nachholen(600.0, 300.0)
    pruefe("h1 läuft weiter, 5 Minuten später (Stelle 900)", r == 900.0 and laeuft()["video_id"] == "h1")
    pruefe("Plan unverändert", stand() == vorher)

    print("2. Sehr kurze Pause (2 s): keine Änderung")
    pruefe("Stelle bleibt", planner.pause_nachholen(600.0, 2.0) == 600.0)

    print("3. Lange Pause (25 min) ab Minute 10 von h1 (30 min)")
    r = planner.pause_nachholen(600.0, 1500.0)
    pruefe("andere Sendung läuft jetzt (Rückgabe None)", r is None)
    pruefe("h1 verpasst", von("h1")["status"] == "verpasst")
    h2 = von("h2")
    pruefe("h2 läuft, 5 Minuten drin (start_s 300)", h2["status"] == "laeuft" and int(h2["start_s"] or 0) == 300)

    print("4. Pause über mehrere Sendungen: h2 Rest 5 min + h3 20 min + 7 min in h4")
    r = planner.pause_nachholen(300.0, 300 + 1200 + 420)
    pruefe("h2 und h3 verpasst", von("h2")["status"] == "verpasst" and von("h3")["status"] == "verpasst")
    h4 = von("h4")
    pruefe("h4 läuft ab Minute 7", r is None and h4["status"] == "laeuft" and int(h4["start_s"] or 0) == 420)
    pruefe("es ist weiter etwas geplant", db.one("SELECT COUNT(*) n FROM program_schedule WHERE status='geplant'")["n"] > 0)

    print("5. Selbst gewählter Film wartet wie ein Videorekorder")
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('film1','film','Probe','laeuft',?,?, 'haupt')", (db.now_iso(), db.now_iso()))
    pruefe("Film: Stelle bleibt", planner.pause_nachholen(1000.0, 3600.0) == 1000.0)
    pruefe("Film läuft weiter", von("film1")["status"] == "laeuft")

    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    server = (ROOT / "server.py").read_text(encoding="utf-8")
    pruefe("Oberfläche meldet die Pause nur bei LINEAR an, Server hat den Endpunkt",
           "LIN.an && program.current) LIN.pause" in html and '"/api/pause/fortsetzen"' in server)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

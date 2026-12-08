"""Probe lineares Umschalten: Der verlassene Sender läuft im Hintergrund weiter; beim Zurückschalten geht es dort
weiter, wo er inzwischen wäre. Ein Sender ohne Verlauf „läuft“ seit dem letzten vollen/halben Stundenschlag.

Leere Wegwerf-Datenbank, simulierte Uhr, die Programmplanung (fill) ist durch einen einfachen Stellvertreter ersetzt.
Keine YouTube-Abfragen.  Start:  python proben/t_linear.py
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

VORRAT = {"haupt": [("h1", 1800), ("h2", 600), ("h3", 1200), ("h4", 900)],
          "doku": [("d1", 2400), ("d2", 3000), ("d3", 2700), ("d4", 1800), ("d5", 1800), ("d6", 1800)]}


def ersatz_fill(now=None, resume_first=False, **_) -> int:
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


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_linear_"))
try:
    db.db_path = lambda: tmp / "l.db"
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
        # Haupt läuft seit 10 Minuten mit h1, danach h2, h3
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('h1','regulaer','Probe','laeuft',?,?, 'haupt')",
                  (db.now_iso(), (T[0] - timedelta(minutes=10)).isoformat(timespec="seconds")))
        for vid in ("h2", "h3"):
            c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, sender) "
                      "VALUES (?, 'regulaer','Probe','geplant',?, 'haupt')", (vid, db.now_iso()))

    print("1. Wegschalten: Haupt läuft linear weiter")
    t0 = T[0]
    planner.umschalten("doku", position=600.0)
    h = {r["video_id"]: r for r in stand("haupt")}
    pruefe("Haupt geparkt (laufende und geplante Sendungen)", all(h[v]["status"] == "geparkt" for v in ("h1", "h2", "h3")))
    pruefe("Sendezeiten fortgeschrieben: h1 seit 10 min, h2 nach dessen Ende, h3 danach",
           h["h1"]["virt_ab"] == (t0 - timedelta(seconds=600)).isoformat(timespec="seconds")
           and h["h2"]["virt_ab"] == (t0 + timedelta(seconds=1200)).isoformat(timespec="seconds")
           and h["h3"]["virt_ab"] == (t0 + timedelta(seconds=1800)).isoformat(timespec="seconds"))
    d = von("d1")
    pruefe("Doku (noch nie gelaufen): Einstieg mitten in der Sendung – 7 min nach dem halben Stundenschlag",
           d["status"] == "laeuft" and int(d["start_s"] or 0) == 420)

    print("2. 25 Minuten später zurück zu Haupt")
    T[0] = t0 + timedelta(minutes=25)
    planner.umschalten("haupt", position=1920.0)
    pruefe("h1 lief inzwischen zu Ende → verpasst", von("h1")["status"] == "verpasst")
    h2 = von("h2")
    pruefe("h2 läuft – genau an der linearen Stelle (5 min drin)", h2["status"] == "laeuft" and int(h2["start_s"] or 0) == 300)
    pruefe("h3 folgt als nächstes", von("h3")["status"] == "geplant")
    pruefe("Doku seinerseits geparkt, d1 mit seiner Sendezeit",
           von("d1")["status"] == "geparkt" and von("d1")["virt_ab"] == (T[0] - timedelta(seconds=1920 - 420)).isoformat(timespec="seconds"))

    print("3. Nach drei Stunden zurück zur Doku: alles Geparkte ist vorbei")
    T[0] = t0 + timedelta(hours=3, minutes=1)
    planner.umschalten("doku")
    pruefe("vergangene Doku-Sendungen verpasst", all(von(v)["status"] == "verpasst" for v in ("d1", "d2")))
    jetzt = db.one("SELECT * FROM program_schedule WHERE status='laeuft'")
    pruefe("es läuft wieder etwas auf Doku", jetzt and jetzt["sender"] == "doku")

    print("4. Selbst gewählter Film läuft nicht im Hintergrund weiter")
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('film1','film','Probe','laeuft',?,?, 'doku')", (db.now_iso(), db.now_iso()))
    planner.umschalten("haupt")
    pruefe("Film unterbrochen (fortsetzbar), nicht geparkt", von("film1")["status"] == "unterbrochen")

    print("5. Gleicher Sender: nichts passiert")
    vorher = stand()
    planner.umschalten("haupt")
    pruefe("unverändert", stand() == vorher)

    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    server = (ROOT / "server.py").read_text(encoding="utf-8")
    pruefe("Oberfläche schickt die Stelle mit, Server reicht sie weiter",
           'api("/api/sender", { id, position:' in html and 'body.get("position")' in server)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

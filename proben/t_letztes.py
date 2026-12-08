"""Probe „Letztes Video“ (Menü OPTIONEN): Link und Stelle werden beim Start und alle 15 Minuten gemerkt; der
Menüpunkt holt das zuletzt gesehene Video (nicht das laufende) zurück – ab der Stelle oder von vorn.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen.
Start:  python proben/t_letztes.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, letztes, planner  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner.nachplanen_spaeter = lambda *a, **k: None       # kein Hintergrund-Nachplanen in der Probe
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_letztes_"))
try:
    db.db_path = lambda: tmp / "t.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        for vid, titel, dauer in (("lv_a", "Erstes Video", 3600), ("lv_b", "Zweites Video", 1800),
                                  ("lv_w", "Werbung", 30), ("lv_c", "Drittes Video", 2400)):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "live, format, topics, status, source, first_seen, last_checked) "
                      "VALUES (?,?,?,?,?,1,0,'none','doku','[]','geeignet','probe',?,?)",
                      (vid, "UCp", "Probe", titel, dauer, db.now_iso(), db.now_iso()))

    print("1. Merken")
    e = letztes.merken("lv_a", 0, "interesse")
    pruefe("beim Start: Link und Zeitstempel", e and e["link"] == "https://www.youtube.com/watch?v=lv_a" and e["ts"])
    e = letztes.merken("lv_a", 900.0, "interesse")
    pruefe("nach 15 Minuten: Stelle im Link", e["position_s"] == 900.0 and e["link"].endswith("&t=900s"))
    pruefe("Werbung wird nicht gemerkt", letztes.merken("lv_w", 10, "werbung") is None and not letztes.eintrag("lv_w"))
    pruefe("unbekanntes Video nicht", letztes.merken("gibtsnicht", 0) is None)
    with db.tx() as c:
        c.execute("UPDATE letzte_videos SET ts='2026-01-01T10:00:00+00:00' WHERE video_id='lv_a'")
    letztes.merken("lv_b", 0, "interesse")

    print("2. Welches ist das letzte?")
    pruefe("das zuletzt gemerkte", letztes.letztes()["video_id"] == "lv_b")
    pruefe("das gerade laufende nicht – dann das davor", letztes.letztes("lv_b")["video_id"] == "lv_a")

    print("3. Ab wo?")
    pruefe("erst angefangen (< 30 s): von vorn", letztes.startstelle({"position_s": 12, "dauer_s": 3600}) is None)
    pruefe("mittendrin: 5 s vor der Stelle", letztes.startstelle({"position_s": 900, "dauer_s": 3600}) == 895)
    pruefe("fast zu Ende: von vorn", letztes.startstelle({"position_s": 3500, "dauer_s": 3600}) is None)

    print("4. Abspielen")
    with db.tx() as c:
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('lv_b','interesse','Probe','laeuft',?,?,'haupt')", (db.now_iso(), db.now_iso()))
    r = planner.letztes_abspielen("lv_b")
    lauf = db.one("SELECT * FROM program_schedule WHERE status='laeuft'")
    alt = db.one("SELECT status FROM program_schedule WHERE video_id='lv_b'")
    pruefe("das vorige Video läuft, ab 14:55", lauf and lauf["video_id"] == "lv_a" and lauf["start_s"] == 895
           and lauf["kind"] == "gespeichert" and "weiter ab 14:55" in lauf["reason"])
    pruefe("laufende Sendung unterbrochen (fortsetzbar)", alt and alt["status"] == "unterbrochen")
    pruefe("Rückgabe nennt Titel und Stelle", r["titel"] == "Erstes Video" and r["start_s"] == 895)
    print("5. Verlauf (30 Tage)")
    from datetime import timedelta
    with db.tx() as c:
        alt_ts = (db.now() - timedelta(days=40)).isoformat(timespec="seconds")
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('lv_c','interesse','Probe','gesendet',?,?,'haupt')", (alt_ts, alt_ts))
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('lv_w','werbung','Werbung','gesendet',?,?,'haupt')", (db.now_iso(), db.now_iso()))
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at, sender) "
                  "VALUES ('lv_b','interesse','Probe','gesendet',?,?,'haupt')", (db.now_iso(), db.now_iso()))
        c.execute("INSERT INTO events (ts, session_id, video_id, type, payload) VALUES (?,?,?,?,?)",
                  (db.now_iso(), "verlauf", "lv_b", "feedback", '{"value": "down", "reason": null}'))
    vl = letztes.verlauf()
    ids = [e["video_id"] for e in vl]
    pruefe("gelaufene Videos, jedes einmal", sorted(ids) == ["lv_a", "lv_b"])
    pruefe("älter als 30 Tage und Werbung nicht", "lv_c" not in ids and "lv_w" not in ids)
    b = next(e for e in vl if e["video_id"] == "lv_b")
    pruefe("zweimal gelaufen, Bewertung 👎, YouTube-Link", b["mal"] == 2 and b["bewertung"] == "down"
           and b["link"] == "https://www.youtube.com/watch?v=lv_b")
    a = next(e for e in vl if e["video_id"] == "lv_a")
    pruefe("gemerkte Stelle für „ab …“", a["ab_s"] == 895)
    r = planner.verlauf_abspielen("lv_b")
    lauf = db.one("SELECT * FROM program_schedule WHERE status='laeuft'")
    pruefe("aus dem Verlauf abspielen: von vorn", lauf["video_id"] == "lv_b" and lauf["start_s"] is None
           and lauf["reason"] == "Verlauf · von vorn")
    planner.verlauf_abspielen("lv_a", ab_stelle=True)
    lauf = db.one("SELECT * FROM program_schedule WHERE status='laeuft'")
    pruefe("… oder ab der gemerkten Stelle", lauf["video_id"] == "lv_a" and lauf["start_s"] == 895)
    from tv.profile import _collect_views, view_signal
    v = next(x for x in _collect_views() if x.video_id == "lv_b" and x.feedback)
    pruefe("👎 aus dem Verlauf zählt im Profil negativ", view_signal(v)[0] < 0)

    with db.tx() as c:
        c.execute("DELETE FROM letzte_videos")
    try:
        planner.letztes_abspielen(None)
        pruefe("ohne Einträge: Meldung", False)
    except ValueError as err:
        pruefe("ohne Einträge: Meldung", "kein letztes Video" in str(err))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

"""Probe Lückenfüller (Taste LINEAR): Endet eine Sendung vor ihrer Sendezeit, behält die nächste geplante Sendung
ihren Beginn – dazwischen laufen passende Sendungen, im Retro-Fernseher 90er-Werbung (abgebrochen zur Sendezeit).
Nach dem Überspringen kommt möglichst nichts unter 15 Minuten.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen; die Auswahl (_candidates,
_choose) ist nachgebildet – geprüft wird die Lückenlogik.
Start:  python proben/t_luecke.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, videothek  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


VIDEOS = {"jetzt": 3600, "danach": 1800, "lang20": 1200, "lang40": 2400, "kurz5": 300, "kurz2": 120, "clip": 50,
          "lang16": 960}
WERBUNG = {"w90a": 1500, "w90b": 600}


def neu_aufbauen(laeuft_seit_min: float) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM program_schedule")
        c.execute("UPDATE videothek_beiwerk SET gespielt=0")
        start = (db.now() - timedelta(minutes=laeuft_seit_min)).isoformat(timespec="seconds")
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at) "
                  "VALUES ('jetzt','regulaer','', 'laeuft', ?, ?)", (start, start))
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at) "
                  "VALUES ('danach','regulaer','', 'geplant', ?)", (db.now_iso(),))


def plan() -> list[dict]:
    return db.rows("SELECT s.video_id, s.kind, s.status, s.start_s, s.laenge_s, v.duration_s FROM program_schedule s "
                   "JOIN videos v ON v.video_id=s.video_id WHERE s.status IN ('laeuft','geplant') "
                   "ORDER BY CASE WHEN s.status='laeuft' THEN 0 ELSE 1 END, s.id")


def kandidaten(*_a, **_k):
    return [{"video_id": v, "channel_id": "UC" + v, "duration_s": d, "topics": [], "format": "doku", "tokens": set(),
             "title": v} for v, d in VIDEOS.items() if v not in ("jetzt", "danach")]


planner._verify_upcoming = lambda: None
planner.fill = lambda *a, **k: 0                       # nur die Lücke prüfen, kein Nachplanen
planner._candidates = kandidaten
planner._choose = lambda pool, *a, **k: (max(pool, key=lambda v: v["duration_s"]), "regulaer") if pool else None
planner._reason = lambda *a, **k: "Test"
planner.compute = lambda: None
planner.load_interests = lambda **k: []

tmp = Path(tempfile.mkdtemp(prefix="tv_probe_luecke_"))
try:
    db.db_path = lambda: tmp / "l.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        videothek.init(c)
    with db.tx() as c:
        for v, d in {**VIDEOS, **WERBUNG}.items():
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,?,1,0,'[]',?,'probe','','')",
                      (v, "UC" + v, "Kanal", v, d, "videothek" if v in WERBUNG else "geeignet"))
        for v, d in WERBUNG.items():
            c.execute("INSERT INTO videothek_beiwerk (video_id, art, titel, dauer_s, aufgenommen) VALUES (?,?,?,?,?)",
                      (v, "werbung", "90er Werbung", d, db.now_iso()))

    print("1. Werbung erkennen")
    d = {"title": "90er Werbung – Werbeblock RTL 1995", "duration_s": 900, "embeddable": True, "blocked_here": False}
    pruefe("„90er Werbung“-Zusammenschnitt", videothek.ist_werbung(d))
    pruefe("„Werbung 1993“", videothek.ist_werbung({**d, "title": "Werbung 1993 Pro7"}))
    pruefe("einzelner Spot (unter 2 Min.) nicht", not videothek.ist_werbung({**d, "duration_s": 40}))
    pruefe("Reaktionsvideo nicht", not videothek.ist_werbung({**d, "title": "Reaktion auf 90er Werbung"}))
    pruefe("heutige Werbung nicht", not videothek.ist_werbung({**d, "title": "Werbung 2024 Compilation"}))

    print("2. LINEAR, übersprungen nach 10 von 60 Min. → 50 Min. Lücke mit Sendungen")
    neu_aufbauen(10)
    planner.advance("uebersprungen", 600, linear=True)
    p = plan()
    ids = [r["video_id"] for r in p]
    pruefe("„danach“ steht weiter hinten (behält seinen Beginn)", ids[-1] == "danach")
    fueller = [r for r in p if r["video_id"] not in ("danach",)]
    summe = sum(r["duration_s"] for r in fueller)
    pruefe(f"Füller passen in die Lücke ({summe // 60} Min. ≤ 50)", 0 < summe <= 50 * 60)
    pruefe("zuerst etwas Langes (ab 15 Min.)", fueller[0]["duration_s"] >= 900)
    pruefe("kein Kurzvideo unter 3 Min.", "clip" not in ids and "kurz2" not in ids)

    print("3. LINEAR + Retro → 90er-Werbung, endet zur Sendezeit")
    neu_aufbauen(50)                                  # noch 10 Min. bis „danach“
    planner.advance("uebersprungen", 3000, linear=True, retro=True)
    p = plan()
    pruefe("Werbung läuft jetzt", p[0]["kind"] == "werbung" and p[0]["status"] == "laeuft")
    pruefe("danach „danach“", p[1]["video_id"] == "danach")
    pruefe("Werbung auf ~10 Min. gekürzt", p[0]["laenge_s"] and 560 <= p[0]["laenge_s"] <= 600)
    v = planner.program_view()
    bis = db.parse_ts(v["current"].get("bis"))
    pruefe("Abbruchzeit = Beginn der nächsten Sendung", bis and abs((bis - db.now()).total_seconds() - 600) < 45
           and v["upcoming"][0]["start"] == v["current"]["bis"])
    pruefe("Programmvorschau rechnet mit der gekürzten Länge", v["current"]["duration_s"] - (v["current"]["start_s"] or 0) <= 600)

    print("4. Werbung überspringen → keine neue Werbung, gleich weiter")
    planner.advance("uebersprungen", 30, linear=True, retro=True)
    p = plan()
    pruefe("„danach“ läuft", p[0]["video_id"] == "danach" and p[0]["status"] == "laeuft")

    print("5. LINEAR aus, übersprungen → kurzes Danach weicht einem langen")
    with db.tx() as c:
        c.execute("DELETE FROM program_schedule")
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at) "
                  "VALUES ('jetzt','regulaer','', 'laeuft', ?, ?)", (db.now_iso(), db.now_iso()))
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at) "
                  "VALUES ('kurz5','regulaer','', 'geplant', ?)", (db.now_iso(),))
    gerufen = {}
    planner.fill = lambda *a, **k: gerufen.update(k) or 0
    planner.advance("uebersprungen", 60, linear=False)
    pruefe("kurzes Danach verworfen", not any(r["video_id"] == "kurz5" for r in plan()))
    pruefe("Nachplanen mit „lang zuerst“", gerufen.get("lang_zuerst") is True)
    pool = kandidaten()
    pruefe("_lang: nur ab 15 Min.", all(v["duration_s"] >= 900 for v in planner._lang(pool, None)))
    pruefe("_lang: bei wenig Zeit bis zum festen Platz alles", len(planner._lang(pool, 600)) == len(pool))

    print("6. Kleine Lücke (unter 90 s) → nichts einschieben")
    planner.fill = lambda *a, **k: 0
    neu_aufbauen(59.5)
    planner.advance("gesendet", 3570, linear=True)
    pruefe("„danach“ läuft sofort", plan()[0]["video_id"] == "danach")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

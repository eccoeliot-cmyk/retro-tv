"""Probe Serien-Kassette aus der Videothek: Weiterschauen dort, wo man aufgehört hat; Folge direkt wählen;
Überspringen zur nächsten Folge zählt nicht als „mag ich nicht“.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen; die Serienliste ist
nachgebildet, das Nachplanen (fill) abgeschaltet.
Start:  python proben/t_kassette_weiter.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, profile, serien  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


KID = "serie:testserie:1"
FOLGEN = [{"video_id": f"tf{i}", "staffel": 1, "folge": i, "dauer_s": 1500} for i in range(1, 7)]
serien.kassette_folgen = lambda kid: ({"schluessel": "testserie", "name": "Testserie"}, FOLGEN)
serien.aus_videothek = lambda *a, **k: None
planner.fill = lambda *a, **k: 0
planner._verify_upcoming = lambda: None


def plan() -> list[dict]:
    return db.rows("SELECT video_id, status, start_s, kind FROM program_schedule WHERE status IN ('laeuft','geplant') "
                   "ORDER BY CASE WHEN status='laeuft' THEN 0 ELSE 1 END, id")


def event(typ, vid, pos=None, payload=None, sitzung="s1", ts=None):
    with db.tx() as c:
        c.execute("INSERT INTO events (ts, session_id, video_id, type, position, duration, payload) VALUES (?,?,?,?,?,?,?)",
                  (ts or db.now_iso(), sitzung, vid, typ, pos, 1500, json.dumps(payload) if payload else None))


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_kassette_"))
try:
    db.db_path = lambda: tmp / "k.db"
    db._initialized = False
    db.init()
    with db.tx() as c:
        for f in FOLGEN + [{"video_id": "normal", "dauer_s": 1500}]:
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,?,1,0,'[\"krimi\"]','geeignet',"
                      "'probe','','')", (f["video_id"], "UCtest", "Kanal", f["video_id"], f["dauer_s"]))
            if f["video_id"] != "normal":
                c.execute("INSERT INTO serien_folgen (video_id, schluessel, name, staffel, folge, aufgenommen) "
                          "VALUES (?,?,?,?,?,?)", (f["video_id"], "testserie", "Testserie", 1, f["folge"], db.now_iso()))

    print("1. Erstes Mal: von Folge 1")
    planner.videothek_abspielen(KID)
    p = plan()
    pruefe("Folge 1 läuft, von vorn", p[0]["video_id"] == "tf1" and p[0]["status"] == "laeuft" and not p[0]["start_s"])
    pruefe("Folgen 2–6 danach", [r["video_id"] for r in p[1:]] == ["tf2", "tf3", "tf4", "tf5", "tf6"])
    pruefe("Folgenauswahl im Programm", (planner.program_view().get("kassette") or {}).get("aktuell") == "tf1")

    print("2. Folge 1 überspringen → Folge 2, kein Urteil")
    event("load", "tf1", payload={"title": "tf1", "schedule_id": 1, "kind": "film"})
    event("skip", "tf1", pos=20)
    planner.advance("uebersprungen", 20)
    p = plan()
    pruefe("Folge 2 läuft", p[0]["video_id"] == "tf2")
    pruefe("restliche Folgen bleiben stehen", [r["video_id"] for r in p[1:]] == ["tf3", "tf4", "tf5", "tf6"])
    v = next(x for x in profile._collect_views() if x.video_id == "tf1")
    pruefe("Überspringen zählt nicht als Ablehnung", not v.skipped and v.umgeschaltet)
    pruefe("Signal neutral", profile.view_signal(v)[0] >= 0)
    event("load", "normal", payload={"title": "n", "schedule_id": 99, "kind": "regulaer"}, sitzung="s2")
    event("skip", "normal", pos=20, sitzung="s2")
    v = next(x for x in profile._collect_views() if x.video_id == "normal")
    pruefe("normales Programm: Überspringen bleibt Ablehnung", v.skipped and profile.view_signal(v)[0] < 0)

    print("3. Folge 2 bis 12:00 gesehen, App aus – am nächsten Tag weiter")
    event("heartbeat", "tf2", pos=720)
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='unterbrochen' WHERE status='laeuft'")
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")
    planner.videothek_abspielen(KID)
    p = plan()
    pruefe(f"Folge 2 ab der Stelle ({p[0]['video_id']} ab {p[0]['start_s']})",
           p[0]["video_id"] == "tf2" and p[0]["start_s"] == 715)
    pruefe("Hinweis „Weiter, wo du aufgehört hast“", "Folge 2 ab 11:55" in (planner.KASSETTE_HINWEIS["text"] or ""))

    print("4. Folge 2 zu Ende gesehen → nächstes Mal Folge 3")
    planner.advance("gesendet", 1500)
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen', started_at=NULL WHERE status IN ('laeuft','geplant')")
    planner.videothek_abspielen(KID)
    p = plan()
    pruefe(f"Folge 3 von vorn ({p[0]['video_id']})", p[0]["video_id"] == "tf3" and not p[0]["start_s"])

    print("5. Folge direkt wählen")
    planner.videothek_abspielen(KID, ab="tf5")
    p = plan()
    pruefe("Folge 5 läuft", p[0]["video_id"] == "tf5" and not p[0]["start_s"])
    pruefe("danach Folge 6", [r["video_id"] for r in p[1:]] == ["tf6"])
    pruefe("zurück zu Folge 1 geht auch", planner.videothek_abspielen(KID, ab="tf1") and plan()[0]["video_id"] == "tf1")
    try:
        planner.videothek_abspielen(KID, ab="gibtsnicht")
        pruefe("unbekannte Folge abgelehnt", False)
    except ValueError:
        pruefe("unbekannte Folge abgelehnt", True)

    print("6. Nach der letzten Folge: Staffel von vorn")
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='gesendet', started_at=? WHERE video_id='tf6' AND status='geplant'",
                  ((db.now() + timedelta(minutes=5)).isoformat(timespec="seconds"),))
    pruefe("Einstieg Folge 1", planner.kassette_einstieg(FOLGEN) == (0, None))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

"""Probe: Serie im Regal angefangen → läuft auf dem Seriensender weiter, täglich zur gewohnten Zeit,
und 12 Stunden später als Wiederholung auf einem passenden anderen Sender (nur wenn noch nicht gesehen).

Arbeitet auf einer Kopie der echten Datenbank (Backup-Schnittstelle, nur lesend auf das Original)
in einem Temp-Ordner. Keine Abfragen ins Netz.

Start:  python proben/t_wunschserie.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, sender as sd, serien  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
ECHT = Path(os.environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
if not ECHT.exists():
    print("keine echte Datenbank – Probe braucht deren Videos")
    sys.exit(0)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_wunsch_"))
ECHT_NOW = db.now
UHR = {"t": None}
db.now = lambda: UHR["t"] or ECHT_NOW()


def lokal(stunde: int, minute: int = 0, tage: int = 2) -> datetime:
    d = datetime.now().astimezone().date() + timedelta(days=tage)
    return datetime.combine(d, time(stunde, minute)).astimezone()


def sehen(vid: str) -> None:
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO sehfortschritt (video_id, zustand, position, dauer, gesehen_s, zuletzt) "
                  "VALUES (?, 'abgeschlossen', 100, 100, 100, ?)", (vid, db.now_iso()))


def leeren() -> None:
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")


def aktiv(sid: str) -> None:
    with db.tx() as c:
        sd.setzen(c, sid)
    sd._aktiv.update(wert=None, bis=0.0)


def geplant(sender: str) -> list[dict]:
    return db.rows("SELECT s.video_id, s.kind, s.reason, v.duration_s FROM program_schedule s JOIN videos v "
                   "ON v.video_id=s.video_id WHERE s.status IN ('laeuft','geplant') AND s.sender=? ORDER BY s.id", (sender,))


def beginn_von(start: datetime, rows: list[dict], vid: str) -> datetime | None:
    t = start
    for r in rows:
        if r["video_id"] == vid:
            return t
        t += timedelta(seconds=r["duration_s"] or 0)
    return None


try:
    p = tmp / "k.db"
    q = sqlite3.connect(f"file:{ECHT}?mode=ro", uri=True)
    z = sqlite3.connect(p)
    q.backup(z)
    q.close()
    z.close()
    db.db_path = lambda: p
    db._initialized = False
    db.init()
    with db.tx() as c:
        c.execute("DELETE FROM sendeverwaltung_meta WHERE schluessel='aktiver_sender'")
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
        for t in ("serien_folgen", "serien_stand", "serien_fertig", "serien_wunsch", "sendeplaetze", "sender_umwidmung"):
            c.execute(f"DELETE FROM {t}")
        for i in range(1, 7):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "live, format, topics, status, source, first_seen, last_checked) "
                      "VALUES (?,?,?,?,?,1,0,'none','serie','[]','serie','probe',?,?)",
                      (f"probe_wk_{i}", "UCprobe", "Probekanal", f"Probewache Staffel 1 Folge {i} | Ganze Folge",
                       45 * 60, db.now_iso(), db.now_iso()))
        c.execute("INSERT OR REPLACE INTO serien_vorschlaege (schluessel, name, jahrzehnt, kategorien, laenge) "
                  "VALUES ('probewache', 'Probewache', 1980, ?, 50000)", (json.dumps(["Kriminal-Fernsehserie"]),))
    sd.neu_laden()
    serien.katalog_auffrischen(erzwingen=True)
    s = serien.alle().get("probewache")
    pruefe("Probeserie mit 6 Folgen im Katalog", s and len(s["folgen"]) == 6)

    print("1. Im Regal angefangen → Seriensender übernimmt")
    T0 = lokal(20, 5)
    UHR["t"] = T0
    aktiv("haupt")
    planner.videothek_abspielen("serie:probewache:1")
    w = db.one("SELECT * FROM serien_wunsch WHERE schluessel='probewache'")
    stand = db.one("SELECT * FROM serien_stand WHERE schluessel='probewache'")
    pruefe("Hinweis nennt den Seriensender", (planner.KASSETTE_HINWEIS["text"] or "").endswith("auf Serien weiter."))
    pruefe("Platz auf dem Seriensender belegt", stand and stand["sender"].startswith("serien#"))
    pruefe("feste Zeit = Anfangszeit auf die Viertelstunde (20:05 → 20:00)", w and w["zeit"] == "20:00")
    pruefe("angefangene Folge für die Wiederholung gemerkt", w and w["vid"] == "probe_wk_1")
    planner.videothek_abspielen("serie:probewache:1")
    pruefe("zweites Mal: nichts Neues (läuft schon)", planner.KASSETTE_HINWEIS["text"] is None
           and db.one("SELECT COUNT(*) AS n FROM serien_stand WHERE schluessel='probewache'")["n"] == 1)
    ser, tc, haupt = sd.profil("serien"), sd.profil("truecrime"), sd.profil("haupt")
    pruefe("am selben Abend kein zweiter fester Termin", serien.wunsch_termin(ser, T0 + timedelta(minutes=10)) is None)

    print("2. Wiederholung 12 Stunden später woanders")
    pruefe("passender Sender für die Wiederholung: True Crime (Krimiserie)", serien.wdh_sender(s) == "truecrime")
    leeren()                                          # Kassette ist vorbei, Folge 1 nicht zu Ende gesehen
    W1 = lokal(20, 0) + timedelta(hours=12)
    t = serien.wunsch_termin(tc, W1 - timedelta(minutes=30))
    pruefe("ungesehen: Wiederholung von Folge 1 auf True Crime", t and t["art"] == "wdh" and t["folge"]["video_id"] == "probe_wk_1")
    pruefe("nicht auf dem Hauptprogramm", serien.wunsch_termin(haupt, W1) is None)
    pruefe("außerhalb der Zeit nichts", serien.wunsch_termin(tc, W1 - timedelta(hours=2)) is None)
    sehen("probe_wk_1")
    pruefe("gesehen: keine Wiederholung", serien.wunsch_termin(tc, W1) is None)

    print("3. Am nächsten Tag zur gewohnten Zeit auf dem Seriensender")
    T1 = lokal(20, 0, tage=3)
    UHR["t"] = T1 - timedelta(minutes=50)
    pruefe("vor dem Zeitfenster nichts", serien.wunsch_termin(ser, UHR["t"]) is None)
    UHR["t"] = T1 - timedelta(minutes=10)
    t = serien.wunsch_termin(ser, UHR["t"])
    pruefe("10 Min. vorher: nächste ungesehene Folge (2)", t and t["art"] == "wunsch" and t["folge"]["video_id"] == "probe_wk_2")
    leeren()
    aktiv("serien")
    planner.fill(UHR["t"])
    plan = geplant("serien")
    pruefe("Seriensender plant Folge 2 als Erstes", plan and plan[0]["video_id"] == "probe_wk_2"
           and plan[0]["reason"].startswith("Serie · Staffel 1, Folge 2"))
    w = db.one("SELECT * FROM serien_wunsch WHERE schluessel='probewache'")
    pruefe("Termin vermerkt (kommt heute nicht noch einmal)", w["vid"] == "probe_wk_2"
           and w["vid_ts"] == serien._utc(T1) and serien.wunsch_termin(ser, T1) is None)
    pruefe("Folge 2 nur einmal im Plan", sum(r["video_id"] == "probe_wk_2" for r in plan) == 1)

    print("4. Wiederholung ersetzt Schwaches auf True Crime")
    W2 = T1 + timedelta(hours=12)
    UHR["t"] = W2 - timedelta(minutes=40)
    leeren()
    aktiv("truecrime")
    planner.fill(UHR["t"])
    plan = geplant("truecrime")
    b = beginn_von(UHR["t"], plan, "probe_wk_2")
    if b is None:                                     # zur Klärung
        print("     Plan:", [(r["kind"], int(r["duration_s"] // 60), r["reason"][:40]) for r in plan])
        print("     Termin:", serien.wunsch_termin(tc, W2), dict(db.one("SELECT * FROM serien_wunsch")))
    pruefe("Folge 2 als Wiederholung eingeplant", any(r["video_id"] == "probe_wk_2" and r["reason"].startswith("Wiederholung · Serie")
                                                     for r in plan))
    pruefe("zu ähnlicher Zeit (spätestens zur Zeit, höchstens 45 Min. früher)",
           b is not None and W2 - timedelta(minutes=45) <= b <= W2 + timedelta(minutes=30))
    pruefe("als Wiederholung vermerkt", db.one("SELECT wdh_vid FROM serien_wunsch WHERE schluessel='probewache'")["wdh_vid"] == "probe_wk_2")
    with db.tx() as c:
        c.execute("UPDATE serien_wunsch SET wdh_vid=NULL")
    sehen("probe_wk_2")
    leeren()
    planner.fill(UHR["t"])
    pruefe("schon gesehen: keine Wiederholung", all(r["video_id"] != "probe_wk_2" for r in geplant("truecrime")))

    print("5. Was ersetzt werden darf")
    pool = [{"_value": x} for x in (0.2, 0.5, 0.8, 0.9)]
    pruefe("unter dem Mittel: schwach", planner._schwach(({"_value": 0.3}, "favorit"), pool))
    pruefe("hoch im Kurs: bleibt", not planner._schwach(({"_value": 0.85}, "favorit"), pool))
    pruefe("Fortsetzung, Nachrichten, Filme bleiben", not any(planner._schwach(({"_value": 0.0}, k), pool)
                                                              for k in ("fortsetzung", "nachrichten", "spielfilm")))

    print("6. Wunsch gilt auch, wenn die Serie sonst nicht auf den Sender passt")
    with db.tx() as c:
        c.execute("UPDATE serien_folgen SET sender='truecrime' WHERE schluessel='probewache'")
        c.execute("DELETE FROM sehfortschritt WHERE video_id IN ('probe_wk_1','probe_wk_2')")
    leeren()
    platz = db.one("SELECT sender FROM serien_stand WHERE schluessel='probewache'")["sender"]
    f = serien.naechste_folge({**ser, "id": platz})
    pruefe("für True Crime gesucht, aber im Regal angefangen: Seriensender zeigt sie weiter", f and f["schluessel"] == "probewache")

    print("7. Seriensender umgewidmet: keine Übernahme")
    with db.tx() as c:
        c.execute("DELETE FROM serien_stand")
        c.execute("DELETE FROM serien_wunsch")
        c.execute("INSERT INTO sender_umwidmung (sender_id, profil, seit) VALUES ('serien', ?, ?)",
                  (json.dumps({"nur_themen": ["musik"]}), db.now_iso()))
    sd.neu_laden()
    aktiv("haupt")
    planner.videothek_abspielen("serie:probewache:1")
    pruefe("kein Hinweis, kein Wunsch", planner.KASSETTE_HINWEIS["text"] is None
           and not db.one("SELECT 1 AS x FROM serien_wunsch"))
finally:
    db.now = ECHT_NOW
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

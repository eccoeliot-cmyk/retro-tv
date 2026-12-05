"""Probe: Freundschafts-Mix – Code und Link, QR-Raster vom Handy, Übernehmen/Dazumischen, feste Plätze im Programm,
Fixieren gegen Ersatz („mal etwas Neues“) und: alles, was kein Mix ist, wird abgelehnt.

Arbeitet auf einer Kopie der echten Datenbank (Backup-Schnittstelle, nur lesend auf das Original)
in einem Temp-Ordner. Keine Abfragen ins Netz (YouTube wird ersetzt).

Start:  python proben/t_freunde.py
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, fernbedienung, freunde, planner, qr, sendeplaetze, youtube, sender as sd  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
ECHT = Path(os.environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
if not ECHT.exists():
    print("keine echte Datenbank – Probe braucht deren Videos")
    sys.exit(0)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_freunde_"))
ECHT_NOW = db.now
UHR = {"t": None}
db.now = lambda: UHR["t"] or ECHT_NOW()
NETZ = {"details": None}
youtube.has_key = lambda: NETZ["details"] is not None


def _kein_netz(ids):
    if NETZ["details"] is None:
        raise AssertionError("Probe darf nicht ins Netz")
    return NETZ["details"](ids)


youtube.video_details = _kein_netz
fernbedienung._melden = lambda *a, **k: None
random.seed(5)


def lokal(stunde: int, minute: int = 0, tage: int = 1) -> datetime:
    d = datetime.now().astimezone().date() + timedelta(days=tage)
    return datetime.combine(d, time(stunde, minute)).astimezone()


def sehen(vid: str) -> None:
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO sehfortschritt (video_id, zustand, position, dauer, gesehen_s, zuletzt) "
                  "VALUES (?, 'abgeschlossen', 100, 100, 100, ?)", (vid, db.now_iso()))


def leeren() -> None:
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
        c.execute("DELETE FROM sendeplaetze")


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


def hexraster(m: list[list[int]]) -> str:
    bits = "".join(str(b) for z in m for b in z)
    bits += "0" * (-len(bits) % 4)
    return f"{len(m)}:" + "".join(f"{int(bits[i:i + 4], 2):x}" for i in range(0, len(bits), 4))


def platz(sender: str) -> dict | None:
    r = db.one("SELECT * FROM sendeplaetze WHERE sender=? AND art='freunde' ORDER BY beginn LIMIT 1", (sender,))
    if r:
        r["info"] = json.loads(r["info"] or "{}")
    return r


def abstand_ok(mix: dict) -> bool:
    for a in mix["eintraege"]:
        for b in mix["eintraege"]:
            if a is not b and a[0] == b[0] and abs(freunde.beginn(mix, a) - freunde.beginn(mix, b)) < freunde.ABSTAND:
                return False
    return True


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
        for t in ("freunde_mix", "sendeplaetze", "sender_umwidmung"):
            c.execute(f"DELETE FROM {t}")
    sd.neu_laden()
    UHR["t"] = lokal(11, 0, tage=1)

    print("1. Mix erstellen")
    mix = freunde.erstellen()
    E = mix["eintraege"]
    pruefe("1 bis 7 eigene Sendungen", 1 <= len(E) <= freunde.EIGENE)
    pruefe("je Tag höchstens eine", len({e[0] for e in E}) == len(E))
    pruefe("abends bzw. am Wochenende nachmittags/abends",
           all((freunde.WOCHENENDE if e[0] >= 6 else freunde.ABENDS)[0] <= e[1] <= (freunde.WOCHENENDE if e[0] >= 6 else freunde.ABENDS)[1] for e in E))
    pruefe("alle von mir (Merker gesetzt)", all(e[4] == 1 for e in E))
    pruefe("alles in der Woche ab heute, nichts in der Vergangenheit",
           all(UHR["t"] <= freunde.beginn(mix, e) < UHR["t"] + timedelta(days=7) for e in E))
    pruefe("kein Mix-Sender ist ein reiner Film-/Seriensender", all(not sd.profil(e[2]).get("nur") for e in E))

    print("2. Code und Link")
    c1 = freunde.code(mix)
    gelesen = freunde.lesen(c1)
    pruefe("Code ist kurz (≈15 Zeichen je Sendung)", len(c1) <= 30 + 15 * len(E))
    pruefe("Code zurückgelesen: gleiche Sendungen, Zeiten, Sender",
           [e[:4] for e in gelesen["eintraege"]] == [e[:4] for e in E] and gelesen["runde"] == 1)
    pruefe("eigener Link wird gelesen", freunde.lesen(freunde.link(c1))["schluessel"] == mix["schluessel"])
    fremd = ["https://example.com/?mix=" + c1, freunde.link(c1) + "&x=1", "javascript:alert(1)//?mix=" + c1,
             "hallo", "", "FM1." + mix["schluessel"], c1.replace("FM1", "FM2"), c1 + "x",
             c1[:-15] + "1960dQw4w9WgXcQ",                # Viertelstunde 96 gibt es nicht
             f"FM1.{mix['schluessel']}.20261340.1.1720dQw4w9WgXcQ",   # kein Datum
             "https://www.youtube.com/watch?v=dQw4w9WgXcQ"]
    abgelehnt = 0
    for t in fremd:
        try:
            freunde.lesen(t)
        except ValueError:
            abgelehnt += 1
    pruefe(f"alles andere abgelehnt ({abgelehnt}/{len(fremd)}: fremde Links, Zusätze, Text, YouTube-Link)",
           abgelehnt == len(fremd))
    try:
        freunde.lesen(".".join(c1.split(".")[:4] + ["1720dQw4w9WgXcQ" * 41]))
        pruefe("mehr als 40 Sendungen abgelehnt", False)
    except ValueError:
        pruefe("mehr als 40 Sendungen abgelehnt", True)

    print("3. QR-Code vom Handy (Raster) – nur Mix wird angenommen")
    lk = freunde.link(c1)
    m = qr.matrix(lk)
    pruefe("Raster → Text", qr.raster_lesen([hexraster(m)]) == lk)
    pruefe("gespiegeltes Raster (Selfie-Kamera) → Text", qr.raster_lesen([hexraster([list(r) for r in zip(*m)])]) == lk)
    kaputt = [z[:] for z in m]
    for i in range(10):
        kaputt[30 + i][40] ^= 1
    pruefe("ein paar falsch gelesene Punkte werden korrigiert", qr.raster_lesen(["21:0", hexraster(kaputt)]) == lk)
    rausch = [[random.randint(0, 1) for _ in range(len(m))] for _ in range(len(m))]
    try:
        qr.raster_lesen([hexraster(rausch), "abc", "25:zz", 7])
        pruefe("Rauschen/Unsinn → kein Code", False)
    except ValueError:
        pruefe("Rauschen/Unsinn → kein Code", True)
    v, st = fernbedienung.mix_vom_handy("", "pruefen", [hexraster(m)])
    pruefe("Fernbedienung: Foto des Mix-Codes → Vorschau", st == 200 and v["sendungen"] == len(E) and v["stand"] == "gleich")
    v, st = fernbedienung.mix_vom_handy("", "pruefen", [hexraster(qr.matrix("https://example.com/gewinnspiel"))])
    pruefe("Fernbedienung: QR-Code einer fremden Seite → abgelehnt", st == 400 and "kein Freundschafts-Mix" in v["error"])
    v, st = fernbedienung.mix_vom_handy("", "pruefen", [hexraster(rausch)])
    pruefe("Fernbedienung: kein Code im Bild → Hinweis", st == 400 and "Kein QR-Code" in v["error"])
    v, st = fernbedienung.mix_vom_handy("", "pruefen", "12:abc")
    pruefe("Fernbedienung: falsches Format → abgelehnt", st == 400)
    v, st = fernbedienung.mix_vom_handy("WhatsApp: schau mal https://example.com", "uebernehmen")
    pruefe("Fernbedienung: eingefügter fremder Text → abgelehnt, nichts gespeichert",
           st == 400 and len(freunde.alle()) == 1)

    print("4. Freund übernimmt und mischt dazu")
    freunde.beenden(mix["schluessel"])                  # wir spielen jetzt den Freund (kennt den Mix noch nicht)
    v, st = fernbedienung.mix_vom_handy(lk, "pruefen")
    pruefe("Vorschau: neu", st == 200 and v["stand"] == "neu")
    r, st = fernbedienung.mix_vom_handy(lk, "mischen")
    m2 = freunde.holen(mix["schluessel"])
    pruefe("übernommen und dazugemischt: Runde 2, mehr Sendungen", st == 200 and m2["runde"] == 2 and len(m2["eintraege"]) > len(E))
    pruefe("die Sendungen des Freundes bleiben unverändert (Zeit, Sender, Video)",
           all(e[:4] in [x[:4] for x in m2["eintraege"]] for e in E))
    pruefe("Merker: eigene = die neuen, die des Freundes nicht",
           all(x[4] == (0 if x[:4] in [e[:4] for e in E] else 1) for x in m2["eintraege"]))
    pruefe("am selben Tag mindestens 90 Minuten Abstand", abstand_ok(m2))
    pruefe("Antwort enthält den Link zum Zurückschicken (Runde 2)", r.get("link") and freunde.lesen(r["link"])["runde"] == 2)
    v, st = fernbedienung.mix_vom_handy(lk, "pruefen")
    pruefe("alter Stand (Runde 1) wird als älter erkannt", v["stand"] == "aelter")
    freunde.uebernehmen(lk)
    pruefe("älteren Stand übernehmen ändert nichts", freunde.holen(mix["schluessel"])["runde"] == 2)
    pruefe("zurückgeschickter Link: gleicher Stand", freunde.vorschau(r["link"])["stand"] == "gleich")

    print("5. Fester Platz im Programm – genau zur Zeit")
    jetzt = db.now()
    ziel = next((e for e in sorted(m2["eintraege"], key=lambda e: freunde.beginn(m2, e))
                 if freunde.beginn(m2, e) > jetzt + timedelta(hours=1)), None)
    pruefe("es gibt eine kommende Mix-Sendung", ziel is not None)
    B = freunde.beginn(m2, ziel)
    UHR["t"] = B - timedelta(minutes=40)
    aktiv(ziel[2])
    leeren()
    planner.fill(UHR["t"])
    pl = platz(ziel[2])
    pruefe("Sendeplatz 'freunde' mit dem Mix-Video vorgemerkt", pl and pl["video_id"] == ziel[3] and pl["status"] == "vorgemerkt")
    plan = geplant(ziel[2])
    b = beginn_von(UHR["t"], plan, ziel[3])
    if not (b and -sendeplaetze.FRUEH_MAX <= b - B <= sendeplaetze.VERSPAETUNG_MAX):
        print("     Plan:", [(r["video_id"], r["kind"], r["duration_s"]) for r in plan], "Soll", B, "Ist", b)
    pruefe("läuft zur Mix-Zeit (höchstens wenige Minuten daneben)",
           b is not None and -sendeplaetze.FRUEH_MAX <= b - B <= sendeplaetze.VERSPAETUNG_MAX)
    pruefe("im Programm als Freundes-Mix gekennzeichnet",
           any(r["video_id"] == ziel[3] and r["kind"] == "freunde" and "Freundes-Mix" in (r["reason"] or "") for r in plan))
    andere = next((p_["id"] for p_ in sd.alle() if p_["id"] != ziel[2] and not p_.get("nur")
                   and not any(e[2] == p_["id"] for e in m2["eintraege"])), None)
    if andere:
        aktiv(andere)
        leeren()
        planner.fill(UHR["t"])
        pruefe("auf einem anderen Sender kein Mix-Platz", platz(andere) is None)

    print("6. Schon gesehen, nicht fixiert → Ersatz: mal etwas Neues")
    sehen(ziel[3])
    aktiv(ziel[2])
    leeren()
    planner.fill(UHR["t"])
    pl = platz(ziel[2])
    orig = db.one("SELECT * FROM videos WHERE video_id=?", (ziel[3],))
    pruefe("das Gesehene läuft nicht noch einmal", all(r["video_id"] != ziel[3] for r in geplant(ziel[2])))
    if pl and pl["video_id"]:
        e = db.one("SELECT * FROM videos WHERE video_id=?", (pl["video_id"],))
        stark = {t for t, _ in sorted(planner.compute().weights.items(), key=lambda x: -x[1])[:3]}
        pruefe("Ersatz ist als solcher markiert", pl["info"].get("ersatz") and pl["info"].get("statt") == orig["title"])
        pruefe("Ersatz: anderes Thema, keins der Lieblingsthemen",
               not (set(json.loads(e["topics"] or "[]")) & (set(json.loads(orig["topics"] or "[]")) | stark)))
        pruefe("Ersatz ungefähr so lang wie das Original",
               0.5 * (orig["duration_s"] or 1800) <= e["duration_s"] <= 1.5 * (orig["duration_s"] or 1800))
        pruefe("Ersatz zur Mix-Zeit im Programm", beginn_von(UHR["t"], geplant(ziel[2]), e["video_id"]) is not None)
    else:
        print("     (kein passender Ersatz im Bestand – Platz bleibt leer)")
        pruefe("ohne Ersatz bleibt der Platz leer", pl and pl["status"] == "leer")

    print("7. Fixiert → das Gesehene bleibt (gemeinsamer Moment geht vor)")
    freunde.fixieren(m2["schluessel"], True)
    leeren()
    planner.fill(UHR["t"])
    pl = platz(ziel[2])
    pruefe("fixiert: Mix-Video trotz gesehen vorgemerkt", pl and pl["video_id"] == ziel[3] and not pl["info"].get("ersatz"))
    pruefe("fixiert: läuft im Programm", any(r["video_id"] == ziel[3] for r in geplant(ziel[2])))
    freunde.uebernehmen(r["link"])
    pruefe("erneutes Übernehmen behält „fixiert“", freunde.holen(m2["schluessel"])["fixiert"])

    print("8. Beenden")
    freunde.beenden(m2["schluessel"])
    leeren()
    planner.fill(UHR["t"])
    pruefe("beendet: kein Mix-Platz mehr", platz(ziel[2]) is None and not freunde.alle())

    print("9. Abgelaufen und unbekannte Videos")
    alt_ab = (UHR["t"].date() - timedelta(days=8)).strftime("%Y%m%d")
    alt = f"FM1.Probe1.{alt_ab}.1.{ziel[0]}{ziel[1]:02d}1{ziel[3]}"
    pruefe("Vorschau: abgelaufen", freunde.vorschau(alt)["abgelaufen"])
    try:
        freunde.uebernehmen(alt)
        pruefe("abgelaufener Mix wird nicht übernommen", False)
    except ValueError:
        pruefe("abgelaufener Mix wird nicht übernommen", True)
    fremdvid = "prbFRvid001"
    neu = f"FM1.Probe2.{UHR['t'].strftime('%Y%m%d')}.1.{ziel[0]}{ziel[1]:02d}1{fremdvid}"
    try:
        freunde.uebernehmen(neu)
        pruefe("ohne YouTube-Schlüssel: verständlicher Hinweis", False)
    except ValueError as e:
        pruefe("ohne YouTube-Schlüssel: verständlicher Hinweis", "YouTube-Schlüssel" in str(e))
    NETZ["details"] = lambda ids: [{"video_id": i, "channel_id": "UCprobeFreund", "channel_title": "Probe",
                                    "title": "Video vom Freund", "duration_s": 1500, "embeddable": True,
                                    "blocked_here": False, "live": "none"} for i in ids]
    freunde.uebernehmen(neu)
    v = db.one("SELECT status FROM videos WHERE video_id=?", (fremdvid,))
    pruefe("Video des Freundes nachgeschlagen, läuft nur auf seinem Mix-Platz (Status 'freunde')", v and v["status"] == "freunde")
    NETZ["details"] = None
    with db.tx() as c:
        c.execute("DELETE FROM videos WHERE video_id=?", (fremdvid,))
        c.execute("DELETE FROM freunde_mix")
finally:
    db.now = ECHT_NOW
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

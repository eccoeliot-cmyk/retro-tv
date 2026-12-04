"""Probe Sendeverwaltung Schritt 5: Hintergrunddienst, Herzschlag-Wache, Sendearchiv, verpasste Sendungen.

Arbeitet nur in einer Wegwerf-Datenbank mit simulierter Uhr; die echte Datenbank wird nicht berührt.

Start:  python proben/t_schritt5.py
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, sehverzeichnis as sz, hintergrunddienst as hd, sendesteuerung as st, uhr, zeitverwaltung as zv  # noqa: E402
from tv.sendeverwaltung import VERSATZ_MAX_S  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


START = datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe5_"))


def neue_db(name: str) -> sqlite3.Connection:
    pfad = tmp / name
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()
    c = sqlite3.connect(pfad)
    for vid, dauer in (("A", 1200), ("B", 600), ("C", 900), ("D", 1800)):
        c.execute("INSERT INTO videos (video_id, title, channel_id, channel_title, duration_s, status, first_seen) "
                  "VALUES (?,?,?,?,?, 'geeignet', ?)", (vid, "Video " + vid, "k", "Kanal", dauer, uhr.iso()))
    return c


def plan(c, laeuft="A", geplant=("B", "C", "D")) -> None:
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at) "
              "VALUES (?, 'regulaer', 'laeuft', ?, ?)", (laeuft, uhr.iso(), uhr.iso()))
    for v in geplant:
        c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at) VALUES (?, 'regulaer', 'geplant', ?)",
                  (v, uhr.iso()))


def tick(c, sek: float, mit_lebenszeichen: bool = True, sichtbar: bool = True) -> dict:
    """sek Sekunden im 5-s-Takt; die Seite meldet sich (oder nicht)."""
    r = {"wachen": [], "verpasst": 0, "archiviert": 0}
    for _ in range(int(sek // 5)):
        uhr.vorspulen(5)
        if mit_lebenszeichen:
            hd.lebenszeichen.melden(sichtbar)
        t = hd.takt(c)
        r["wachen"] += t["wachen"]; r["verpasst"] += t["verpasst"]; r["archiviert"] += t["archiviert"]
    return r


_player_ereignis = hd.player_ereignis


def _wie_server(c, typ, video_id=None, position=None, payload=None):
    """Wie /api/events: erst Sehverzeichnis, dann Sendesteuerung."""
    sz.melden(c, video_id, typ, position, None, uhr.iso())
    return _player_ereignis(c, typ, video_id, position, payload)


hd.player_ereignis = _wie_server

try:
    uhr.simulieren(START)

    print("1. Player-Ereignisse → Sendesteuerung")
    c = neue_db("a.db")
    plan(c)
    hd.lebenszeichen.melden(True)
    pruefe("power_on → bereit", hd.player_ereignis(c, "power_on") == ["einschalten"] and st.zustand(c) == "bereit")
    pruefe("playing → sendet", hd.player_ereignis(c, "playing", "A", 0) == ["start"] and st.zustand(c) == "sendet")
    r = c.execute("SELECT sendung_id FROM sendungsereignisse WHERE art='start'").fetchone()
    pruefe("Sendung wird der laufenden Planzeile zugeordnet", r[0] == 1)
    uhr.vorspulen(5)
    pruefe("normaler Herzschlag: kein Sprung", hd.player_ereignis(c, "heartbeat", "A", 5) == [])
    uhr.vorspulen(5)
    pruefe("Herzschlag weit voraus → sprung", hd.player_ereignis(c, "heartbeat", "A", 300) == ["sprung"])
    pruefe("Vorsprung senkt Versatz nicht unter 0", zv.laden(c).versatz_s == 0)
    uhr.vorspulen(5)
    pruefe("paused → wiedergabepause", hd.player_ereignis(c, "paused", "A", 305) == ["pause"])

    print("2. Wiedergabepause mit Lebenszeichen bleibt Wiedergabepause")
    r = tick(c, 600)
    pruefe("10 min Pause, Seite offen: keine Wache", r["wachen"] == [] and st.zustand(c) == "wiedergabepause")
    pruefe("Versatz 10 min", round(zv.versatz(zv.laden(c))) == 600)
    pruefe("playing → fortsetzen", hd.player_ereignis(c, "playing", "A", 305) == ["fortsetzen"])
    pruefe("Versatz fest 10 min", round(zv.laden(c).versatz_s) == 600)

    print("3. Hintergrund-Tab: längere Frist")
    hd.lebenszeichen.melden(False)
    r = tick(c, 60, mit_lebenszeichen=False)
    pruefe("60 s ohne Zeichen im Hintergrund: noch sendet", r["wachen"] == [] and st.zustand(c) == "sendet")
    hd.lebenszeichen.melden(True)

    print("4. Browser zu → nach 30 s Sendepause")
    r = tick(c, 25, mit_lebenszeichen=False)
    pruefe("25 s: noch sendet", st.zustand(c) == "sendet")
    r = tick(c, 10, mit_lebenszeichen=False)
    pruefe("35 s: herzschlag_fehlt → sendepause", r["wachen"] == ["herzschlag_fehlt"] and st.zustand(c) == "sendepause")
    pruefe("Sendepause im Pausenbuch (Auslöser herzschlag)",
           c.execute("SELECT ausloeser FROM sendepausen WHERE art='sendepause' AND ende IS NULL").fetchone()[0] == "herzschlag")
    r = tick(c, 30, mit_lebenszeichen=False)
    pruefe("Wache feuert nicht doppelt", r["wachen"] == [])

    print("5. Redaktionelle Zeit läuft weiter: verpasste Sendungen")
    # A (1200 s) lief bei Stelle 305 → planmäßig noch ~895 s, dann B 600, C 900, D 1800
    r = tick(c, 900, mit_lebenszeichen=False)
    pruefe("nach 15 min: noch nichts verpasst (A läuft planmäßig noch)", r["verpasst"] == 0)
    r = tick(c, 700, mit_lebenszeichen=False)
    pruefe("dann B verpasst", r["verpasst"] == 1)
    r = tick(c, 1000, mit_lebenszeichen=False)
    pruefe("dann C verpasst", r["verpasst"] == 1)
    arch = c.execute("SELECT video_id, gesehen FROM sendearchiv ORDER BY id").fetchall()
    pool = c.execute("SELECT video_id, stand, pause_id FROM nachholpool ORDER BY id").fetchall()
    pruefe("Archiv: B, C mit gesehen=nein", arch == [("B", "nein"), ("C", "nein")])
    pruefe("Nachholpool: B, C offen, mit Pause verknüpft", [p[:2] for p in pool] == [("B", "offen"), ("C", "offen")]
           and all(p[2] for p in pool))
    pruefe("A nicht verpasst (unterbrochen → Fortsetzung)", not any(a[0] == "A" for a in arch))
    pruefe("Versatz während Sendepause unverändert", round(zv.versatz(zv.laden(c))) == 600)
    pruefe("Programmplan unverändert", c.execute("SELECT GROUP_CONCAT(status) FROM (SELECT status FROM program_schedule ORDER BY id)").fetchone()[0]
           == "laeuft,geplant,geplant,geplant")
    r = tick(c, 60, mit_lebenszeichen=False)
    pruefe("kein doppelter Eintrag", r["verpasst"] == 0 and c.execute("SELECT COUNT(*) FROM nachholpool").fetchone()[0] == 2)

    print("6. Rückkehr")
    pruefe("power_on → rueckkehr", hd.player_ereignis(c, "power_on") == ["rueckkehr"])
    pruefe("Sendepause geschlossen", c.execute("SELECT COUNT(*) FROM sendepausen WHERE ende IS NULL").fetchone()[0] == 0)
    # der Planer (start_session) markiert die laufende Sendung als unterbrochen
    c.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=?, watched_s=305 WHERE id=1", (uhr.iso(),))
    pruefe("playing → anschluss", hd.player_ereignis(c, "playing", "A", 300) == ["anschluss"])
    r = tick(c, 5)
    pruefe("unterbrochene Sendung im Archiv (teilweise)",
           r["archiviert"] == 1 and c.execute("SELECT gesehen FROM sendearchiv WHERE sendung_id=1").fetchone()[0] == "teilweise")
    pruefe("keine verpassten Sendungen ohne Sendepause", tick(c, 60)["verpasst"] == 0)

    print("7. Seite geschlossen (sendBeacon) und Archiv der Endstände")
    pruefe("abort page_closed → ausschalten",
           hd.player_ereignis(c, "abort", "A", 310, {"reason": "page_closed"}) == ["ausschalten"]
           and st.zustand(c) == "sendepause")
    pruefe("ausschalten im Pausenbuch",
           c.execute("SELECT ausloeser FROM sendepausen WHERE ende IS NULL").fetchone()[0] == "ausschalten")
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at, ended_at, watched_s) "
              "VALUES ('D', 'regulaer', 'gesendet', ?, ?, ?, 1800)", (uhr.iso(), uhr.iso(), uhr.iso()))
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at, ended_at, watched_s) "
              "VALUES ('B', 'regulaer', 'uebersprungen', ?, ?, ?, 12)", (uhr.iso(), uhr.iso(), uhr.iso()))
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at) VALUES ('C', 'regulaer', 'verworfen', ?)",
              (uhr.iso(),))
    hd.archivieren(c)
    g = dict(c.execute("SELECT sendung_id, gesehen FROM sendearchiv WHERE sendung_id >= 5").fetchall())
    pruefe("gesendet → ja, nach 12 s übersprungen → nein, verworfen → nicht im Archiv",
           g == {5: "ja", 6: "nein"})
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at, ended_at) "
              "VALUES ('A', 'regulaer', 'unterbrochen', ?, ?, ?)", (uhr.iso(), uhr.iso(), uhr.iso()))
    hd.archivieren(c)
    pruefe("unterbrochen ohne Sehzeit → Stelle aus dem Sehverzeichnis (teilweise)",
           c.execute("SELECT gesehen FROM sendearchiv WHERE sendung_id=8").fetchone()[0] == "teilweise")
    try:
        c.execute("DELETE FROM sendearchiv")
        pruefe("DELETE auf Archiv abgewiesen", False)
    except sqlite3.DatabaseError:
        pruefe("DELETE auf Archiv abgewiesen", True)

    print("8. Versatz-Wache")
    uhr.simulieren(START)
    c = neue_db("b.db")
    plan(c)
    hd.lebenszeichen.melden(True)
    hd.player_ereignis(c, "power_on"); hd.player_ereignis(c, "playing", "A", 0)
    uhr.vorspulen(5); hd.player_ereignis(c, "paused", "A", 5)
    r = tick(c, VERSATZ_MAX_S + 10)
    pruefe("Wiedergabepause > 3 h bei offener Seite → Sendepause wegen Versatz",
           r["wachen"] == ["versatz_ueberschritten"] and st.zustand(c) == "sendepause"
           and zv.laden(c).versatz_s == VERSATZ_MAX_S)

    print("9. Neustart: Lebenszeichen gilt ab Start")
    hd.lebenszeichen.zuletzt = uhr.jetzt()
    pruefe("frisch gestartet: keine sofortige Sendepause", hd.lebenszeichen.luecke() == 0)
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

"""Probe Sendeverwaltung Schritt 2: Zeitverwaltung mit simulierter Uhr.

Arbeitet nur in einer Wegwerf-Datenbank (Temp-Ordner); die echte Datenbank wird nicht berührt.

Start:  python proben/t_schritt2.py
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, uhr, zeitverwaltung as zv  # noqa: E402
from tv.sendeverwaltung import VERSATZ_MAX_S  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


START = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe2_"))
try:
    uhr.simulieren(START)

    print("1. Ohne Pause läuft die Programmzeit mit der Uhr")
    s = zv.Stand()
    pruefe("Versatz 0", zv.versatz(s) == 0)
    pruefe("Programmzeit = Uhrzeit", zv.programmzeit(s) == START)
    uhr.vorspulen(600)
    pruefe("nach 10 min weiter gleich", zv.programmzeit(s) == uhr.jetzt())

    print("2. Wiedergabepause: Programmzeit steht, Versatz wächst")
    s = zv.pause_beginnen(s)
    stand_bei_pause = zv.programmzeit(s)
    uhr.vorspulen(900)
    pruefe("Programmzeit steht still", zv.programmzeit(s) == stand_bei_pause)
    pruefe("Versatz 15 min während der Pause", zv.versatz(s) == 900)
    pruefe("doppeltes Pausieren ändert nichts", zv.pause_beginnen(s) == s)
    s = zv.pause_beenden(s)
    pruefe("nach Fortsetzen fest 15 min", s.versatz_s == 900 and s.pause_seit is None)
    uhr.vorspulen(300)
    pruefe("danach läuft sie wieder mit (Versatz bleibt 15 min)", zv.versatz(s) == 900
           and zv.programmzeit(s) == uhr.jetzt() - timedelta(seconds=900))
    pruefe("Beenden ohne Pause ändert nichts", zv.pause_beenden(s) == s)

    print("3. Sprünge und Nachholungen")
    pruefe("Rücksprung 2 min → +120 s", zv.sprung(s, 500, 380).versatz_s == 1020)
    pruefe("Vorsprung 5 min → −300 s", zv.sprung(s, 100, 400).versatz_s == 600)
    pruefe("Vorsprung nie unter 0", zv.sprung(s, 0, 5000).versatz_s == 0)
    pruefe("Nachholung 10 min angerechnet", zv.anrechnen(s, 600).versatz_s == 300)
    pruefe("Anrechnen nie unter 0", zv.anrechnen(s, 99999).versatz_s == 0)
    pruefe("negatives Anrechnen wird ignoriert", zv.anrechnen(s, -50).versatz_s == 900)

    print("4. Höchstversatz → Sendepause, Versatz eingefroren")
    p = zv.pause_beginnen(s)
    uhr.vorspulen(VERSATZ_MAX_S - 900)                 # genau am Maximum
    pruefe("genau am Maximum noch nicht darüber", not zv.ueber_maximum(p))
    uhr.vorspulen(1)
    pruefe("1 s darüber erkannt", zv.ueber_maximum(p))
    uhr.vorspulen(5 * 3600)                            # Erkennung kam zu spät (Rechner schlief)
    f = zv.einfrieren(p)
    pruefe("eingefroren auf höchstens 3 h", f.versatz_s == VERSATZ_MAX_S and f.pause_seit is None)
    uhr.vorspulen(8 * 3600)
    pruefe("während Sendepause wächst nichts", zv.versatz(f) == VERSATZ_MAX_S)

    print("5. Programmabgleich")
    a = zv.abgleich(f)
    pruefe("Versatz 0, keine Pause", a == zv.Stand())
    pruefe("Programmzeit = Uhrzeit", zv.programmzeit(a) == uhr.jetzt())

    print("6. Anzeige")
    pruefe("unter 1 min = live", zv.beschreibung(59) == "live")
    pruefe("15 min", zv.beschreibung(900) == "zeitversetzt um 15 Min.")
    pruefe("1 h 5 min", zv.beschreibung(3900) == "zeitversetzt um 1 Std. 5 Min.")
    pruefe("genau 2 h", zv.beschreibung(7200) == "zeitversetzt um 2 Std.")

    print("7. Speichern und Laden (Wegwerf-Datenbank)")
    pfad = tmp / "probe.db"
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()
    conn = sqlite3.connect(pfad)
    pruefe("frisch: Stand leer", zv.laden(conn) == zv.Stand())
    s = zv.pause_beginnen(zv.Stand(versatz_s=120))
    zv.speichern(conn, s, "pause")
    conn.commit()
    geladen = zv.laden(conn)
    pruefe("laufende Pause übersteht Neustart", geladen == s)
    uhr.vorspulen(60)
    pruefe("nach Neustart rechnet sie weiter", zv.versatz(geladen) == 180)
    zv.speichern(conn, geladen, "nochmal")             # nichts geändert
    zv.speichern(conn, zv.abgleich(geladen), "abgleich")
    conn.commit()
    ev = [json.loads(r[0]) for r in conn.execute(
        "SELECT daten FROM sendungsereignisse WHERE art='zeitversatz' ORDER BY id")]
    pruefe("zwei Protokolleinträge (unverändertes Speichern protokolliert nicht)", len(ev) == 2)
    pruefe("Abgleich protokolliert 120 → 0 mit Regelversion",
           ev[-1]["anlass"] == "abgleich" and ev[-1]["von_s"] == 120 and ev[-1]["nach_s"] == 0
           and ev[-1]["regelversion"] == zv.REGELVERSION)
    pruefe("Zustand der Sendesteuerung unberührt",
           conn.execute("SELECT zustand FROM programmzeit WHERE bereich='gesamt'").fetchone()[0] == "aus")
    conn.close()

    print("8. Echte Uhr: Mikrosekunden erzeugen keine Scheinänderung")
    uhr.echt()
    conn = sqlite3.connect(pfad)
    s = zv.pause_beginnen(zv.laden(conn))
    zv.speichern(conn, s, "pause")
    vorher = conn.execute("SELECT COUNT(*) FROM sendungsereignisse").fetchone()[0]
    zv.speichern(conn, zv.laden(conn), "gleich")
    pruefe("Laden → Speichern ohne Änderung bleibt still",
           conn.execute("SELECT COUNT(*) FROM sendungsereignisse").fetchone()[0] == vorher)
    conn.close()
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

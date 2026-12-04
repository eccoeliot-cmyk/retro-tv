"""Probe Sendeverwaltung Schritt 1: Datenmodell, Unveränderlichkeit, austauschbare Uhr.

Arbeitet nur in Wegwerf-Datenbanken (Temp-Ordner); die echte Datenbank wird nur über die
Backup-Schnittstelle kopiert und nie verändert.

Start:  python proben/t_schritt1.py
"""

from __future__ import annotations

import builtins
import importlib
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, sendeverwaltung as sv, uhr  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def wirft(conn, sql, params=()) -> bool:
    try:
        conn.execute(sql, params)
    except sqlite3.DatabaseError:
        return True
    return False


NEU = ("wiedergaben", "sehfortschritt", "sendepausen", "programmzeit", "sendearchiv",
       "nachholpool", "redaktionsentscheidungen", "sendungsereignisse")


def tabellen(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def frische_init(pfad: Path) -> None:
    """db.init gegen eine Wegwerf-Datei ausführen."""
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()


tmp = Path(tempfile.mkdtemp(prefix="tv_probe1_"))
try:
    print("1. Leere Datenbank")
    p1 = tmp / "leer.db"
    frische_init(p1)
    c = sqlite3.connect(p1)
    t = tabellen(c)
    pruefe("alle acht neuen Tabellen angelegt", all(n in t for n in NEU))
    pruefe("program_schedule übernimmt die Rolle «sendungen» (keine eigene Tabelle)",
           "program_schedule" in t and "sendungen" not in t)
    pz = c.execute("SELECT bereich, versatz_s, zustand FROM programmzeit").fetchall()
    pruefe("genau eine gemeinsame Programmzeit «gesamt», Versatz 0, aus", pz == [("gesamt", 0.0, "aus")])
    n_ev = c.execute("SELECT COUNT(*) FROM sendungsereignisse WHERE art='schema_angelegt'").fetchone()[0]
    pruefe("Anlage protokolliert (ein Ereignis)", n_ev == 1)
    c.close()

    print("2. Zweites Anlegen ändert nichts (idempotent)")
    frische_init(p1)
    c = sqlite3.connect(p1)
    pruefe("weiter genau ein Anlage-Ereignis",
           c.execute("SELECT COUNT(*) FROM sendungsereignisse WHERE art='schema_angelegt'").fetchone()[0] == 1)
    pruefe("weiter genau eine Programmzeit", c.execute("SELECT COUNT(*) FROM programmzeit").fetchone()[0] == 1)

    print("3. Unveränderlichkeit")
    jetzt = uhr.iso()
    c.execute("INSERT INTO sendearchiv (video_id, ausgestrahlt_beginn, gesehen, erfasst) VALUES ('abc', ?, 'nein', ?)",
              (jetzt, jetzt))
    c.execute("INSERT INTO redaktionsentscheidungen (zeit, bereich, art, entscheidung, begruendung, regelversion) "
              "VALUES (?, 'nachholredaktion', 'probe', 'verworfen', 'Probe', '1')", (jetzt,))
    c.commit()
    for tab in sv.UNVERAENDERLICH:
        pruefe(f"{tab}: Anhängen geht", c.execute(f"SELECT COUNT(*) FROM {tab}").fetchone()[0] >= 1)
        pruefe(f"{tab}: UPDATE abgewiesen", wirft(c, f"UPDATE {tab} SET id=id"))
        pruefe(f"{tab}: DELETE abgewiesen", wirft(c, f"DELETE FROM {tab}"))
    pruefe("veränderliche Tabelle (programmzeit) lässt sich ändern",
           not wirft(c, "UPDATE programmzeit SET versatz_s=10 WHERE bereich='gesamt'"))

    print("4. Prüfregeln der Tabellen")
    pruefe("unbekannter Sehzustand abgewiesen",
           wirft(c, "INSERT INTO sehfortschritt (video_id, zustand, zuletzt) VALUES ('x', 'halb', ?)", (jetzt,)))
    pruefe("bekannter Sehzustand angenommen",
           not wirft(c, "INSERT INTO sehfortschritt (video_id, zustand, zuletzt) VALUES ('y', 'angefangen', ?)",
                     (jetzt,)))
    pruefe("negativer Zeitversatz abgewiesen",
           wirft(c, "UPDATE programmzeit SET versatz_s=-1 WHERE bereich='gesamt'"))
    pruefe("Nachholung «verworfen» ohne Grund abgewiesen",
           wirft(c, "INSERT INTO nachholpool (video_id, verpasst_am, stand, geaendert) VALUES ('v', ?, 'verworfen', ?)",
                 (jetzt, jetzt)))
    pruefe("Nachholung «verworfen» mit Grund angenommen",
           not wirft(c, "INSERT INTO nachholpool (video_id, verpasst_am, stand, grund, geaendert) "
                        "VALUES ('v', ?, 'verworfen', 'ueberholt', ?)", (jetzt, jetzt)))
    pruefe("unbekannte Pausenart abgewiesen",
           wirft(c, "INSERT INTO sendepausen (art, beginn, ausloeser) VALUES ('kaffee', ?, 'nutzer')", (jetzt,)))
    pruefe("unbekannter Bereich in Entscheidungen abgewiesen",
           wirft(c, "INSERT INTO redaktionsentscheidungen (zeit, bereich, art, entscheidung, begruendung, regelversion) "
                    "VALUES (?, 'qwen', 'x', 'x', 'x', '1')", (jetzt,)))
    c.close()

    print("5. Kopie der echten Datenbank (nur über die Backup-Schnittstelle)")
    echt = Path(__import__("os").environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
    if echt.exists():
        p2 = tmp / "kopie.db"
        quelle = sqlite3.connect(f"file:{echt}?mode=ro", uri=True)
        ziel = sqlite3.connect(p2)
        quelle.backup(ziel)
        quelle.close()
        vorher = {n: ziel.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0]
                  for n in ("videos", "events", "program_schedule") if n in tabellen(ziel)}
        ziel.close()
        frische_init(p2)
        c = sqlite3.connect(p2)
        nachher = {n: c.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0] for n in vorher}
        pruefe(f"vorhandene Daten unverändert {vorher}", vorher == nachher)
        pruefe("neue Tabellen in der Kopie vorhanden", all(n in tabellen(c) for n in NEU))
        c.close()
    else:
        print("  (übersprungen: keine echte Datenbank gefunden)")

    print("6. Ohne Modul läuft der Sender weiter")
    p3 = tmp / "ohne.db"
    original_import = builtins.__import__

    def ohne_sv(name, glob=None, loc=None, fromlist=(), level=0):
        if (fromlist and "sendeverwaltung" in fromlist) or name.endswith("sendeverwaltung"):
            raise ImportError("Probe: Modul fehlt")
        return original_import(name, glob, loc, fromlist, level)

    builtins.__import__ = ohne_sv
    try:
        frische_init(p3)
        fehler = None
    except Exception as e:  # noqa: BLE001
        fehler = e
    finally:
        builtins.__import__ = original_import
    c = sqlite3.connect(p3)
    pruefe("db.init ohne Sendeverwaltung ohne Fehler", fehler is None)
    pruefe("übliche Tabellen da, neue nicht", "program_schedule" in tabellen(c) and "sendearchiv" not in tabellen(c))
    c.close()

    print("7. Austauschbare Uhr")
    pruefe("echte Uhr ist UTC", uhr.jetzt().tzinfo is not None and not uhr.ist_simuliert())
    try:
        uhr.vorspulen(10)
        pruefe("vorspulen ohne Simulation abgewiesen", False)
    except RuntimeError:
        pruefe("vorspulen ohne Simulation abgewiesen", True)
    start = datetime(2026, 12, 2, 20, 15, tzinfo=timezone.utc)
    uhr.simulieren(start)
    pruefe("simulierte Uhr steht", uhr.jetzt() == start and uhr.jetzt() == start)
    uhr.vorspulen(3 * 3600)
    pruefe("vorspulen um 3 h", uhr.iso() == "2026-12-02T23:15:00+00:00")
    pruefe("lesen/iso hin und zurück", uhr.lesen(uhr.iso()) == uhr.jetzt())
    uhr.echt()
    pruefe("zurück zur echten Uhr", not uhr.ist_simuliert() and abs((uhr.jetzt() - datetime.now(timezone.utc)).total_seconds()) < 5)
finally:
    uhr.echt()
    importlib.reload(db)
    shutil.rmtree(tmp, ignore_errors=True)

fehl = [n for n, ok in ergebnisse if not ok]
print(f"\n{len(ergebnisse) - len(fehl)}/{len(ergebnisse)} bestanden")
sys.exit(1 if fehl else 0)

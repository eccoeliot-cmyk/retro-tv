"""Sendeverwaltung – Schritt 3: Sendesteuerung (Zustandsmaschine).

Plan: PLAN_SENDEVERWALTUNG.md, Abschnitt 4.1.

    aus ──einschalten──► bereit ──start──► sendet ◄──fortsetzen── wiedergabepause
                                            │  └──pause─────────────────►┘
                                            ├──sendung_ende / sprung / umschalten──► sendet
                                            ├──ausschalten / herzschlag_fehlt / sendeschluss──► sendepause
    sendepause ──rueckkehr──► rueckkehr ──anschluss──► sendet
    wiedergabepause ──versatz_ueberschritten──► sendepause

- Die erlaubten Übergänge stehen in `UEBERGAENGE`. Ein unerlaubter wird abgewiesen und als
  `abgewiesen` protokolliert, nie still ausgeführt.
- Wahrheitsquelle ist das unveränderliche Protokoll `sendungsereignisse`: Der Zustand eines Senders
  ist das `nach_zustand` seines jüngsten Zustandswechsels. `programmzeit.zustand` ist nur ein Spiegel
  (zuletzt geschalteter Sender) und lässt sich jederzeit aus dem Protokoll neu berechnen.
- Die Sendesteuerung wählt nie aus, was gesendet wird. Sie führt die Zeitverwaltung nach
  (Wiedergabepause → Versatz wächst, Übergang zur Sendepause → eingefroren) und trägt Pausen in
  `sendepausen` ein. Den Abgleich auf Versatz 0 macht der Programmabgleich (Schritt 7).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass

from . import uhr, zeitverwaltung as zv
from .sendeverwaltung import PROGRAMMZEIT_GESAMT, SENDER_STANDARD, STEUER_ZUSTAENDE

REGELVERSION = "steuer-1"

UEBERGAENGE: dict[str, dict[str, str]] = {
    "aus": {"einschalten": "bereit"},
    "bereit": {"start": "sendet", "ausschalten": "aus", "herzschlag_fehlt": "aus"},
    "sendet": {"pause": "wiedergabepause", "sendung_ende": "sendet", "sprung": "sendet", "umschalten": "sendet",
               "ausschalten": "sendepause", "herzschlag_fehlt": "sendepause", "sendeschluss": "sendepause"},
    "wiedergabepause": {"fortsetzen": "sendet", "sprung": "wiedergabepause", "umschalten": "sendet",
                        "versatz_ueberschritten": "sendepause", "ausschalten": "sendepause",
                        "herzschlag_fehlt": "sendepause", "sendeschluss": "sendepause"},
    "sendepause": {"rueckkehr": "rueckkehr"},
    "rueckkehr": {"anschluss": "sendet", "ausschalten": "sendepause", "herzschlag_fehlt": "sendepause"},
}
EREIGNISSE = tuple(sorted({e for t in UEBERGAENGE.values() for e in t}))
assert set(UEBERGAENGE) == set(STEUER_ZUSTAENDE)

# Auslöser, unter dem eine Sendepause in `sendepausen` vermerkt wird
_AUSLOESER = {"ausschalten": "ausschalten", "herzschlag_fehlt": "herzschlag",
              "sendeschluss": "sendeschluss", "versatz_ueberschritten": "versatz"}

_lock = threading.Lock()   # Herzschlag-Wache und Anfragen schalten nie gleichzeitig


@dataclass(frozen=True)
class Ergebnis:
    ok: bool
    von: str
    nach: str            # bei Abweisung = von (Zustand bleibt)
    grund: str | None = None


def zustand(conn: sqlite3.Connection, sender: str = SENDER_STANDARD) -> str:
    r = conn.execute("SELECT nach_zustand FROM sendungsereignisse WHERE sender=? AND nach_zustand IS NOT NULL "
                     "ORDER BY id DESC LIMIT 1", (sender,)).fetchone()
    return r[0] if r else "aus"


def erlaubt(von: str, ereignis: str) -> str | None:
    """Zielzustand oder None, wenn der Übergang nicht erlaubt ist."""
    return UEBERGAENGE.get(von, {}).get(ereignis)


def _offene_pause(conn, sender: str, art: str):
    return conn.execute("SELECT id FROM sendepausen WHERE sender=? AND art=? AND ende IS NULL "
                        "ORDER BY id DESC LIMIT 1", (sender, art)).fetchone()


def _pause_schliessen(conn, sender: str, art: str, zeit: str) -> None:
    r = _offene_pause(conn, sender, art)
    if r:
        conn.execute("UPDATE sendepausen SET ende=? WHERE id=?", (zeit, r[0]))


def _pause_oeffnen(conn, sender, art, ausloeser, zeit, sendung_id, video_id, position) -> None:
    if not _offene_pause(conn, sender, art):
        conn.execute("INSERT INTO sendepausen (sender, art, beginn, ausloeser, sendung_id, video_id, position) "
                     "VALUES (?,?,?,?,?,?,?)", (sender, art, zeit, ausloeser, sendung_id, video_id, position))


def ausloesen(conn: sqlite3.Connection, ereignis: str, sender: str = SENDER_STANDARD, *,
              sendung_id: int | None = None, video_id: str | None = None, position: float | None = None,
              daten: dict | None = None) -> Ergebnis:
    """Ereignis auf die Zustandsmaschine anwenden. Schreibt, committet aber nicht (das macht der Aufrufer).

    `daten` für `sprung`: {"von_pos": s, "nach_pos": s}."""
    daten = dict(daten or {})
    with _lock:
        jetzt = uhr.jetzt()
        zeit = uhr.iso(jetzt)
        von = zustand(conn, sender)
        nach = erlaubt(von, ereignis)
        grund = None
        if ereignis not in EREIGNISSE:
            grund = "unbekanntes Ereignis"
        elif nach is None:
            grund = f"«{ereignis}» ist im Zustand «{von}» nicht erlaubt"
        stand = zv.laden(conn)
        if grund is None and ereignis == "versatz_ueberschritten" and not zv.ueber_maximum(stand, jetzt):
            grund = "Versatz liegt noch unter dem Höchstmaß"
        if grund is None and ereignis == "sprung":
            try:
                von_pos, nach_pos = float(daten["von_pos"]), float(daten["nach_pos"])
            except (KeyError, TypeError, ValueError):
                grund = "Sprung ohne gültige Positionen"
        if grund is not None:
            conn.execute(
                "INSERT INTO sendungsereignisse (zeit, sender, art, von_zustand, nach_zustand, sendung_id, video_id, "
                "daten) VALUES (?,?,'abgewiesen',?,NULL,?,?,?)",
                (zeit, sender, von, sendung_id, video_id,
                 json.dumps({"ereignis": ereignis, "grund": grund, "regelversion": REGELVERSION, **daten},
                            ensure_ascii=False)))
            return Ergebnis(False, von, von, grund)

        # Nebenwirkungen auf Zeitverwaltung und Pausenbuch
        neu = stand
        if nach == "wiedergabepause" and von == "sendet":
            neu = zv.pause_beginnen(stand, jetzt)
            _pause_oeffnen(conn, sender, "wiedergabepause", "nutzer", zeit, sendung_id, video_id, position)
        elif von == "wiedergabepause" and nach == "sendet":
            neu = zv.pause_beenden(stand, jetzt)
            _pause_schliessen(conn, sender, "wiedergabepause", zeit)
        elif nach == "sendepause":
            if von == "wiedergabepause":
                neu = zv.einfrieren(stand, jetzt)
                _pause_schliessen(conn, sender, "wiedergabepause", zeit)
            _pause_oeffnen(conn, sender, "sendepause", _AUSLOESER[ereignis], zeit, sendung_id, video_id, position)
        elif von == "sendepause":
            _pause_schliessen(conn, sender, "sendepause", zeit)
        if ereignis == "sprung":
            neu = zv.sprung(neu, von_pos, nach_pos)
        if neu != stand:
            zv.speichern(conn, neu, f"{REGELVERSION}:{ereignis}", jetzt)

        conn.execute(
            "INSERT INTO sendungsereignisse (zeit, sender, art, von_zustand, nach_zustand, sendung_id, video_id, daten) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (zeit, sender, ereignis, von, nach, sendung_id, video_id,
             json.dumps({"regelversion": REGELVERSION, "position": position, **daten}, ensure_ascii=False)))
        conn.execute("UPDATE programmzeit SET zustand=?, zuletzt=? WHERE bereich=?", (nach, zeit, PROGRAMMZEIT_GESAMT))
        return Ergebnis(True, von, nach)


def spiegel_neu_berechnen(conn: sqlite3.Connection) -> str:
    """`programmzeit.zustand` aus dem Protokoll wiederherstellen (jüngster Zustandswechsel)."""
    r = conn.execute("SELECT nach_zustand FROM sendungsereignisse WHERE nach_zustand IS NOT NULL "
                     "ORDER BY id DESC LIMIT 1").fetchone()
    z = r[0] if r else "aus"
    conn.execute("UPDATE programmzeit SET zustand=? WHERE bereich=?", (z, PROGRAMMZEIT_GESAMT))
    return z

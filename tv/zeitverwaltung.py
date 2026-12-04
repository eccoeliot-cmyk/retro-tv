"""Sendeverwaltung – Schritt 2: Zeitverwaltung.

Rechnet die persönliche Programmzeit und den Zeitversatz (Plan: PLAN_SENDEVERWALTUNG.md, Abschnitt 2).

    programmzeit = realzeit − zeitversatz

- Eine **Wiedergabepause** (der Zuschauer hält an) lässt die Programmzeit stehen; der Versatz wächst,
  solange sie dauert.
- Eine **Sendepause** (Sendeschluss, Browser zu, Abwesenheit) lässt den Versatz NICHT wachsen –
  in dieser Zeit wird nicht gesendet. Übersteigt eine Wiedergabepause `VERSATZ_MAX_S`, wird sie
  (von der Sendesteuerung, Schritt 3) zur Sendepause; der Versatz wird dabei eingefroren.
- Rücksprünge im Video vergrößern den Versatz, Vorsprünge und angerechnete Nachholsendungen
  verkleinern ihn – nie unter 0.
- Der **Programmabgleich** (Anschluss ans aktuelle Programm) setzt ihn auf 0.

Die Funktionen sind rein: Sie bekommen einen `Stand` und die Uhrzeit und geben einen neuen `Stand`
zurück. Nur `laden`/`speichern` berühren die Datenbank (Zeile «gesamt» in `programmzeit`, gemeinsam
für alle Sender). Die Zeitverwaltung verwirft nie Sendungen und ändert nie den Zustand der Sendesteuerung.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from . import uhr
from .sendeverwaltung import PROGRAMMZEIT_GESAMT, SENDER_STANDARD, VERSATZ_MAX_S

REGELVERSION = "zeit-1"


@dataclass(frozen=True)
class Stand:
    versatz_s: float = 0.0                 # festgeschriebener Versatz (ohne laufende Pause)
    pause_seit: datetime | None = None     # Beginn einer laufenden Wiedergabepause, sonst None


def _jetzt(jetzt: datetime | None) -> datetime:
    return jetzt or uhr.jetzt()


def _sek(a: datetime, b: datetime) -> float:
    return max(0.0, (b - a).total_seconds())


# --------------------------------------------------------------------------- reine Rechnung

def versatz(stand: Stand, jetzt: datetime | None = None) -> float:
    """Aktueller Versatz in Sekunden, eine laufende Wiedergabepause eingerechnet."""
    v = stand.versatz_s
    if stand.pause_seit is not None:
        v += _sek(stand.pause_seit, _jetzt(jetzt))
    return v


def programmzeit(stand: Stand, jetzt: datetime | None = None) -> datetime:
    """Stelle im Programmplan, an der der Zuschauer steht. Steht während einer Wiedergabepause still."""
    j = _jetzt(jetzt)
    return j - timedelta(seconds=versatz(stand, j))


def pause_beginnen(stand: Stand, jetzt: datetime | None = None) -> Stand:
    """Wiedergabepause beginnt. Läuft schon eine, bleibt alles, wie es ist."""
    if stand.pause_seit is not None:
        return stand
    return replace(stand, pause_seit=_jetzt(jetzt).replace(microsecond=0))   # wird sekundengenau gespeichert


def pause_beenden(stand: Stand, jetzt: datetime | None = None) -> Stand:
    """Wiedergabepause endet: die Pausendauer geht fest in den Versatz ein."""
    if stand.pause_seit is None:
        return stand
    return Stand(versatz_s=versatz(stand, jetzt), pause_seit=None)


def ueber_maximum(stand: Stand, jetzt: datetime | None = None, maximum: float = VERSATZ_MAX_S) -> bool:
    """True, wenn der Versatz das Höchstmaß übersteigt (dann gilt die Pause als Sendepause)."""
    return versatz(stand, jetzt) > maximum


def einfrieren(stand: Stand, jetzt: datetime | None = None, maximum: float = VERSATZ_MAX_S) -> Stand:
    """Übergang Wiedergabepause → Sendepause: der Versatz wächst ab jetzt nicht mehr.
    Er wird auf das Höchstmaß begrenzt, denn alles darüber war schon Sendepause."""
    return Stand(versatz_s=min(versatz(stand, jetzt), maximum), pause_seit=None)


def sprung(stand: Stand, von_pos: float, nach_pos: float) -> Stand:
    """Sprung im laufenden Video: zurück vergrößert den Versatz, vor verkleinert ihn (nie unter 0)."""
    return replace(stand, versatz_s=max(0.0, stand.versatz_s + (von_pos - nach_pos)))


def anrechnen(stand: Stand, sekunden: float) -> Stand:
    """Nachholsendung angerechnet: der Versatz sinkt um `sekunden` (nie unter 0)."""
    return replace(stand, versatz_s=max(0.0, stand.versatz_s - max(0.0, sekunden)))


def abgleich(stand: Stand) -> Stand:
    """Anschluss an das aktuelle Programm: Versatz 0, keine laufende Pause."""
    return Stand()


def beschreibung(versatz_s: float) -> str:
    """Kurztext für die Oberfläche, z. B. «zeitversetzt um 1 Std. 5 Min.»; unter 1 Min. «live»."""
    minuten = int(versatz_s // 60)
    if minuten < 1:
        return "live"
    std, minu = divmod(minuten, 60)
    teile = ([f"{std} Std."] if std else []) + ([f"{minu} Min."] if minu else [])
    return "zeitversetzt um " + " ".join(teile)


# --------------------------------------------------------------------------- Datenbank

def laden(conn: sqlite3.Connection) -> Stand:
    """Stand der gemeinsamen Programmzeit. `stand_zeit` = Beginn einer laufenden Wiedergabepause."""
    r = conn.execute("SELECT versatz_s, stand_zeit FROM programmzeit WHERE bereich=?",
                     (PROGRAMMZEIT_GESAMT,)).fetchone()
    if r is None:
        return Stand()
    return Stand(versatz_s=float(r[0] or 0), pause_seit=uhr.lesen(r[1]))


def speichern(conn: sqlite3.Connection, stand: Stand, anlass: str, jetzt: datetime | None = None) -> None:
    """Stand schreiben. Ändert sich der festgeschriebene Versatz oder die Pause, wird das im
    Ereignisprotokoll vermerkt (art «zeitversatz», mit Anlass und Regelversion)."""
    j = _jetzt(jetzt)
    alt = laden(conn)
    conn.execute(
        "INSERT INTO programmzeit (bereich, versatz_s, stand_zeit, zuletzt) VALUES (?,?,?,?) "
        "ON CONFLICT(bereich) DO UPDATE SET versatz_s=excluded.versatz_s, stand_zeit=excluded.stand_zeit, "
        "zuletzt=excluded.zuletzt",
        (PROGRAMMZEIT_GESAMT, round(stand.versatz_s, 3),
         uhr.iso(stand.pause_seit) if stand.pause_seit else None, uhr.iso(j)))
    if (round(alt.versatz_s, 1), alt.pause_seit) != (round(stand.versatz_s, 1), stand.pause_seit):
        conn.execute(
            "INSERT INTO sendungsereignisse (zeit, sender, art, daten) VALUES (?, ?, 'zeitversatz', ?)",
            (uhr.iso(j), SENDER_STANDARD, json.dumps({
                "anlass": anlass, "regelversion": REGELVERSION,
                "von_s": round(alt.versatz_s, 1), "nach_s": round(stand.versatz_s, 1),
                "pause_seit": uhr.iso(stand.pause_seit) if stand.pause_seit else None,
            }, ensure_ascii=False)))

"""Sendeverwaltung – Schritt 4: Fortschritt und persönliches Sehverzeichnis.

Plan: PLAN_SENDEVERWALTUNG.md, Abschnitte 4.2 und 7.

Je Video (senderübergreifend) steht in `sehfortschritt` die jüngste Stelle, die Dauer, die wirklich
gesehenen Sekunden, der Zustand und die Zahl der Wiederholungen.

Zustände (steigen nur, fallen nie zurück):
- `unbekannt`          noch nie geladen
- `angefangen`         Stelle < 30 s oder < 5 % der Dauer
- `teilweise_gesehen`  dazwischen (die Stelle ist gespeichert)
- `abgeschlossen`      Ereignis `ended`, Stelle ≥ 90 % oder Rest < 60 s
                       (die Rest-Regel erst ab der Hälfte – sonst wäre ein 1-Minuten-Video sofort «gesehen»)

`gesehen_s` zählt nur echtes Abspielen: Zuwachs der Stelle, der zur verstrichenen Zeit passt
(höchstens doppelte Geschwindigkeit, höchstens 120 s je Meldung). Vorspulen und Rücksprünge zählen nicht.
Wird ein abgeschlossenes Video erneut geladen, zählt das als Wiederholung.

Die Tabelle ist abgeleitet: `aus_ereignissen()` rechnet sie aus den Rohereignissen in `events`
vollständig neu. Der Server benutzt dieselbe Schrittfunktion, also kommt dasselbe heraus.
"""

from __future__ import annotations

import sqlite3

from . import uhr
from .sendeverwaltung import (ABGESCHLOSSEN_ANTEIL, ABGESCHLOSSEN_REST_S, ANGEFANGEN_MAX_ANTEIL, ANGEFANGEN_MAX_S,
                              SEH_ZUSTAENDE)

REGELVERSION = "seh-1"
_RANG = {z: i for i, z in enumerate(SEH_ZUSTAENDE)}
MAX_TEMPO = 2.0          # schneller als doppelte Geschwindigkeit = Sprung, zählt nicht als gesehen
TOLERANZ_S = 2.0
MAX_ZUWACHS_S = 120.0    # mehr Zuwachs zwischen zwei Meldungen = Sprung (Hintergrund-Tabs melden ~1×/min)
# Ereignisse des Players, die eine Stelle melden
POSITIONS_EREIGNISSE = {"playing", "paused", "heartbeat", "ended", "skip", "abort", "feedback", "error"}


def _zahl(x) -> float | None:
    """Zahl ≥ 0 oder None (ungültige Meldungen des Players werden ignoriert)."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if f == f and 0 <= f < 1e7 else None


def klassifizieren(position: float | None, dauer: float | None, ended: bool = False) -> str:
    if ended:
        return "abgeschlossen"
    p = max(0.0, float(position or 0))
    d = float(dauer or 0)
    if d > 0:
        if p >= ABGESCHLOSSEN_ANTEIL * d or (p >= d / 2 and d - p < ABGESCHLOSSEN_REST_S):
            return "abgeschlossen"
        if p < ANGEFANGEN_MAX_S or p / d < ANGEFANGEN_MAX_ANTEIL:
            return "angefangen"
        return "teilweise_gesehen"
    return "angefangen" if p < ANGEFANGEN_MAX_S else "teilweise_gesehen"


def hoeher(a: str, b: str) -> str:
    """Der höhere von zwei Zuständen – so steigt der Zustand nur."""
    return a if _RANG[a] >= _RANG[b] else b


def schritt(alt: dict | None, typ: str, position, dauer, zeit: str) -> dict | None:
    """Reine Schrittfunktion: alter Eintrag + Player-Ereignis → neuer Eintrag (None = keine Änderung)."""
    if typ == "load":
        if alt is None:
            return {"zustand": "unbekannt", "position": 0.0, "dauer": None, "gesehen_s": 0.0,
                    "wiederholungen": 0, "zuletzt": zeit}
        if alt["zustand"] == "abgeschlossen":
            return {**alt, "wiederholungen": alt["wiederholungen"] + 1, "zuletzt": zeit}
        return None
    position, dauer = _zahl(position), _zahl(dauer)
    if typ not in POSITIONS_EREIGNISSE or (position is None and typ != "ended"):
        return None
    alt = alt or {"zustand": "unbekannt", "position": 0.0, "dauer": None, "gesehen_s": 0.0,
                  "wiederholungen": 0, "zuletzt": zeit}
    d = dauer or alt["dauer"]
    p = position if position is not None else (d or alt["position"])
    gesehen = alt["gesehen_s"]
    a, b = uhr.lesen(alt["zuletzt"]), uhr.lesen(zeit)
    if a and b:
        wand = max(0.0, (b - a).total_seconds())
        zuwachs = p - alt["position"]
        if 0 < zuwachs <= min(wand * MAX_TEMPO + TOLERANZ_S, MAX_ZUWACHS_S):
            gesehen += zuwachs
    if d:
        gesehen = min(gesehen, d)
    zustand = hoeher(alt["zustand"], klassifizieren(p, d, ended=(typ == "ended")))
    return {**alt, "zustand": zustand, "position": round(p, 2), "dauer": d, "gesehen_s": round(gesehen, 2),
            "zuletzt": zeit}


# --------------------------------------------------------------------------- Datenbank

def _lesen(conn: sqlite3.Connection, video_id: str) -> dict | None:
    r = conn.execute("SELECT zustand, position, dauer, gesehen_s, wiederholungen, zuletzt FROM sehfortschritt "
                     "WHERE video_id=?", (video_id,)).fetchone()
    if r is None:
        return None
    return dict(zip(("zustand", "position", "dauer", "gesehen_s", "wiederholungen", "zuletzt"), tuple(r)))


def melden(conn: sqlite3.Connection, video_id: str | None, typ: str, position=None, dauer=None,
           zeit: str | None = None) -> dict | None:
    """Ein Player-Ereignis ins Sehverzeichnis übernehmen (schreibt, committet nicht)."""
    if not video_id:
        return None
    neu = schritt(_lesen(conn, video_id), typ, position, dauer, zeit or uhr.iso())
    if neu is not None:
        conn.execute(
            "INSERT INTO sehfortschritt (video_id, zustand, position, dauer, gesehen_s, wiederholungen, zuletzt) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(video_id) DO UPDATE SET zustand=excluded.zustand, "
            "position=excluded.position, dauer=excluded.dauer, gesehen_s=excluded.gesehen_s, "
            "wiederholungen=excluded.wiederholungen, zuletzt=excluded.zuletzt",
            (video_id, neu["zustand"], neu["position"], neu["dauer"], neu["gesehen_s"], neu["wiederholungen"],
             neu["zuletzt"]))
    return neu


def aus_ereignissen(ereignisse) -> dict[str, dict]:
    """Sehverzeichnis aus Rohereignissen (Folge von (video_id, typ, position, dauer, zeit)) neu berechnen."""
    stand: dict[str, dict] = {}
    for video_id, typ, position, dauer, zeit in ereignisse:
        if not video_id:
            continue
        neu = schritt(stand.get(video_id), typ, position, dauer, zeit)
        if neu is not None:
            stand[video_id] = neu
    return stand


def neu_berechnen(conn: sqlite3.Connection) -> int:
    """`sehfortschritt` vollständig aus `events` neu aufbauen. Gibt die Zahl der Videos zurück."""
    stand = aus_ereignissen(conn.execute(
        "SELECT video_id, type, position, duration, ts FROM events ORDER BY id"))
    conn.execute("DELETE FROM sehfortschritt")
    conn.executemany(
        "INSERT INTO sehfortschritt (video_id, zustand, position, dauer, gesehen_s, wiederholungen, zuletzt) "
        "VALUES (?,?,?,?,?,?,?)",
        [(v, s["zustand"], s["position"], s["dauer"], s["gesehen_s"], s["wiederholungen"], s["zuletzt"])
         for v, s in stand.items()])
    return len(stand)


def zusammenfassung(conn: sqlite3.Connection) -> dict:
    return {z: n for z, n in conn.execute("SELECT zustand, COUNT(*) FROM sehfortschritt GROUP BY zustand")}


# --------------------------------------------------------------------------- Was gilt als gesehen?

GESEHEN_ZUSTAENDE = ("teilweise_gesehen", "abgeschlossen")
ZAPPEN_S = 120       # beim Umschalten verlassen und kürzer gesehen: nur reingezappt, darf wiederkommen


def gesehen(q) -> dict[str, str]:
    """Wirklich gesehene Videos → wann zuletzt (ISO, UTC). Zählt nur echtes Anschauen: Zustand teilweise
    oder ganz gesehen (bloßes Anspielen < 30 s / < 5 % zählt nicht, nur Eingeplantes auch nicht) und der
    eingefügte eigene YouTube-Verlauf (Zeit unbekannt → ""). Wer beim Umschalten weggeht, hat nur dann nicht
    gesehen, wenn er kürzer als ZAPPEN_S drin war (durchgezappt) – wer zwei Minuten und mehr geschaut hat, hat es
    gesehen, auch wenn er danach umschaltet. `q` = Abfragefunktion (db.rows oder Transaktion)."""
    out = {r["video_id"]: "" for r in q("SELECT video_id FROM watch_history WHERE video_id IS NOT NULL")}
    verlassen = umgeschaltet(q)
    for r in q("SELECT video_id, zustand, zuletzt, gesehen_s FROM sehfortschritt WHERE zustand IN (?,?)",
               GESEHEN_ZUSTAENDE):
        if r["zustand"] != "abgeschlossen" and r["video_id"] in verlassen and (r["gesehen_s"] or 0) < ZAPPEN_S:
            continue                     # nur durchgezappt: kein Urteil, darf wiederkommen
        out[r["video_id"]] = r["zuletzt"] or ""
    return out


ENTSCHEIDUNGEN = ("umschalten", "videothek", "skip", "ended", "abort")


def umgeschaltet(q) -> set[str]:
    """Videos, die zuletzt durch Umschalten (oder einen Film aus dem Regal) verlassen wurden – nicht übersprungen."""
    return {r["video_id"] for r in q(
        f"""SELECT e.video_id, e.type FROM events e JOIN (
                SELECT video_id, MAX(id) AS id FROM events
                WHERE video_id IS NOT NULL AND type IN ({",".join("?" * len(ENTSCHEIDUNGEN))}) GROUP BY video_id
            ) l ON l.id = e.id""", ENTSCHEIDUNGEN) if r["type"] in ("umschalten", "videothek")}

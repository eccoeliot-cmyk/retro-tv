"""Probe Sendeverwaltung Schritt 3: Sendesteuerung – Wahrheitstafel aller Übergänge.

Arbeitet nur in Datenbanken im Arbeitsspeicher; die echte Datenbank wird nicht berührt.

Start:  python proben/t_schritt3.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import sendesteuerung as st, sendeverwaltung as sv, uhr, zeitverwaltung as zv  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    if not ok or "--alle" in sys.argv:
        print(("  ok   " if ok else "  FEHL ") + name)


START = datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc)
SPRUNG = {"von_pos": 300, "nach_pos": 240}


def neue_db() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    sv.init(c, uhr.iso())
    return c


def los(c, ereignis, **kw):
    if ereignis == "versatz_ueberschritten":
        uhr.vorspulen(sv.VERSATZ_MAX_S + 1)
    return st.ausloesen(c, ereignis, daten=SPRUNG if ereignis == "sprung" else None, **kw)


def wege() -> dict[str, list[str]]:
    """Kürzester Ereignisweg von «aus» zu jedem Zustand."""
    weg = {"aus": []}
    q = deque(["aus"])
    while q:
        z = q.popleft()
        for e, n in st.UEBERGAENGE[z].items():
            if n not in weg:
                weg[n] = weg[z] + [e]
                q.append(n)
    return weg


try:
    uhr.simulieren(START)

    print("1. Wahrheitstafel: jeder Zustand × jedes Ereignis")
    weg = wege()
    pruefe("alle Zustände von «aus» erreichbar", set(weg) == set(sv.STEUER_ZUSTAENDE))
    faelle = erlaubt_n = abgewiesen_n = 0
    for z in sv.STEUER_ZUSTAENDE:
        for e in st.EREIGNISSE:
            uhr.simulieren(START)
            c = neue_db()
            for schritt in weg[z]:
                assert los(c, schritt).ok, (z, schritt)
            assert st.zustand(c) == z
            vorher_n = c.execute("SELECT COUNT(*) FROM sendungsereignisse").fetchone()[0]
            r = los(c, e)
            soll = st.UEBERGAENGE[z].get(e)
            faelle += 1
            if soll:
                erlaubt_n += 1
                pruefe(f"{z} --{e}--> {soll}", r.ok and r.nach == soll and st.zustand(c) == soll)
            else:
                abgewiesen_n += 1
                letzte = c.execute("SELECT art, von_zustand, nach_zustand, daten FROM sendungsereignisse "
                                   "ORDER BY id DESC LIMIT 1").fetchone()
                pruefe(f"{z} --{e}--> abgewiesen und protokolliert",
                       not r.ok and st.zustand(c) == z and letzte[0] == "abgewiesen" and letzte[1] == z
                       and letzte[2] is None and json.loads(letzte[3])["ereignis"] == e
                       and c.execute("SELECT COUNT(*) FROM sendungsereignisse").fetchone()[0] > vorher_n)
            c.close()
    print(f"  {faelle} Fälle: {erlaubt_n} erlaubt, {abgewiesen_n} abgewiesen")
    pruefe("unbekanntes Ereignis abgewiesen", not st.ausloesen(neue_db(), "zaubern").ok)

    print("2. Wächter")
    uhr.simulieren(START)
    c = neue_db()
    for e in ("einschalten", "start", "pause"):
        los(c, e)
    uhr.vorspulen(600)
    r = st.ausloesen(c, "versatz_ueberschritten")
    pruefe("Versatz unter Höchstmaß → abgewiesen", not r.ok and "Höchstmaß" in r.grund)
    r = st.ausloesen(c, "sprung", daten={"von_pos": "x"})
    pruefe("Sprung ohne Positionen → abgewiesen", not r.ok and st.zustand(c) == "wiedergabepause")

    print("3. Ablauf mit Zeitverwaltung und Pausenbuch")
    uhr.simulieren(START)
    c = neue_db()
    los(c, "einschalten"); los(c, "start", sendung_id=7, video_id="abc")
    los(c, "pause", sendung_id=7, video_id="abc", position=123.0)
    uhr.vorspulen(900)
    los(c, "fortsetzen")
    pruefe("Pause 15 min → Versatz 900 s", zv.laden(c).versatz_s == 900)
    wp = c.execute("SELECT art, ausloeser, beginn, ende, position, video_id FROM sendepausen").fetchall()
    pruefe("Wiedergabepause im Pausenbuch, geschlossen, mit Position",
           len(wp) == 1 and wp[0][0] == "wiedergabepause" and wp[0][1] == "nutzer" and wp[0][3] is not None
           and wp[0][4] == 123.0 and wp[0][5] == "abc")
    los(c, "sprung")
    pruefe("Rücksprung 60 s → Versatz 960 s", zv.laden(c).versatz_s == 960)
    los(c, "pause")
    uhr.vorspulen(5 * 3600)                            # Rechner schlief, Wache kommt spät
    los(c, "versatz_ueberschritten")
    pruefe("Sendepause: Versatz auf 3 h eingefroren", zv.laden(c) == zv.Stand(sv.VERSATZ_MAX_S, None))
    offen = c.execute("SELECT art, ausloeser FROM sendepausen WHERE ende IS NULL").fetchall()
    pruefe("genau eine offene Pause: Sendepause wegen Versatz", offen == [("sendepause", "versatz")])
    uhr.vorspulen(10 * 3600)
    pruefe("während Sendepause wächst der Versatz nicht", zv.versatz(zv.laden(c)) == sv.VERSATZ_MAX_S)
    los(c, "rueckkehr")
    pruefe("Rückkehr schließt die Sendepause",
           c.execute("SELECT COUNT(*) FROM sendepausen WHERE ende IS NULL").fetchone()[0] == 0)
    los(c, "anschluss")
    pruefe("Anschluss → sendet; Versatz bleibt (Abgleich ist Schritt 7)",
           st.zustand(c) == "sendet" and zv.laden(c).versatz_s == sv.VERSATZ_MAX_S)
    los(c, "herzschlag_fehlt")
    pruefe("Herzschlag fehlt → Sendepause mit Auslöser herzschlag",
           c.execute("SELECT ausloeser FROM sendepausen WHERE ende IS NULL").fetchone()[0] == "herzschlag")

    print("4. Protokoll und Spiegel")
    pruefe("Spiegel programmzeit.zustand = Protokoll",
           c.execute("SELECT zustand FROM programmzeit").fetchone()[0] == st.zustand(c) == "sendepause")
    c.execute("UPDATE programmzeit SET zustand='aus'")
    pruefe("Spiegel lässt sich aus dem Protokoll neu berechnen", st.spiegel_neu_berechnen(c) == "sendepause"
           and c.execute("SELECT zustand FROM programmzeit").fetchone()[0] == "sendepause")
    try:
        c.execute("UPDATE sendungsereignisse SET nach_zustand='sendet'")
        unveraenderlich = False
    except sqlite3.DatabaseError:
        unveraenderlich = True
    pruefe("Protokoll bleibt unveränderlich", unveraenderlich)
    zv_ev = c.execute("SELECT COUNT(*) FROM sendungsereignisse WHERE art='zeitversatz'").fetchone()[0]
    pruefe("Versatzänderungen protokolliert (pause, fortsetzen, sprung, pause, einfrieren)", zv_ev == 5)

    print("5. Sender getrennt, Programmzeit gemeinsam")
    uhr.simulieren(START)
    c = neue_db()
    st.ausloesen(c, "einschalten", "haupt"); st.ausloesen(c, "start", "haupt")
    st.ausloesen(c, "einschalten", "zweiter")
    pruefe("Zustand je Sender", st.zustand(c, "haupt") == "sendet" and st.zustand(c, "zweiter") == "bereit")
    pruefe("unbekannter Sender beginnt bei «aus»", st.zustand(c, "dritter") == "aus")
finally:
    uhr.echt()

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

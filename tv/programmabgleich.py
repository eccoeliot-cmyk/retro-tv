"""Sendeverwaltung – Schritt 7: Programmabgleich und Rückkehrfolge.

Plan: PLAN_SENDEVERWALTUNG.md, Abschnitt 5. Bei der Rückkehr nach einer Sendepause gilt:

1. **Fortsetzung** der unterbrochenen Sendung ab der gespeicherten Stelle minus 5 s Anlauf, falls noch
   sendefähig und nicht abgeschlossen. Welche Sendung fortgesetzt werden darf, bestimmt die vorhandene
   Regel des Planers (`_resumables`: mind. 60 s gesehen, mehr als 3 min übrig, unterbrochen vor < 12 h).
2. **Höchstens zwei Nachholsendungen**, die die Nachholredaktion vorschlägt (ausgewählt nach Nachholwert,
   gesendet in der Reihenfolge, in der sie verpasst wurden).
3. **Aktuelles Programm**: Anschluss an die Sendung, die im alten Plan gerade «läuft». Sie beginnt
   von vorn, wenn weniger als ein Drittel gelaufen ist, sonst kommt die nächste aus dem alten Plan.
   Danach plant die Redaktion wie gewohnt weiter (`planner.fill`).

Der Abgleich legt nur diese Folge an den Anfang der Programmliste. Er wählt keine Inhalte selbst aus
(das tun Planer und Nachholredaktion) und ändert keine bestehenden Planinhalte.
Sobald die erste Sendung des aktuellen Programms beginnt, wird der Zeitversatz auf 0 gesetzt.
Die Folge wird als Redaktionsentscheidung mit Begründung protokolliert; ihr Ansagetext steht dort
für die Oberfläche (Schritt 8).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from . import hintergrunddienst as hd, uhr, zeitverwaltung as zv
from .sendeverwaltung import NACHHOL_MAX

try:
    from . import nachholredaktion
except ImportError:                    # ohne Nachholredaktion: direkt ins aktuelle Programm
    nachholredaktion = None

REGELVERSION = "abgleich-1"
ANLAUF_S = 5
DRITTEL = 1 / 3
MIN_GESEHEN_S = 60            # wie der Planer: erst ab einer Minute lohnt eine Fortsetzung
MIN_REST_S = 180              # … und nur, wenn noch mehr als 3 min übrig sind
RUECKKEHR_FENSTER_S = 600     # so lange nach Ende einer Sendepause gilt ein Einschalten noch als Rückkehr
META_ABGLEICH = "abgleich_ab_sendung"
META_PAUSE = "abgleich_pause"


@dataclass
class Folge:
    pause_id: int
    fortsetzung: dict | None = None           # {video_id, start_s, title}
    nachholungen: list[dict] = field(default_factory=list)   # [{pool_id, video_id, title, verpasst_am}]
    aktuell: dict | None = None               # {video_id, kind, sendung_id, grund}
    zeilen: list[int] = field(default_factory=list)          # neue program_schedule-IDs


def _meta(conn, key: str) -> str | None:
    r = conn.execute("SELECT wert FROM sendeverwaltung_meta WHERE schluessel=?", (key,)).fetchone()
    return r[0] if r else None


def _meta_setzen(conn, key: str, wert: str | None) -> None:
    if wert is None:
        conn.execute("DELETE FROM sendeverwaltung_meta WHERE schluessel=?", (key,))
    else:
        conn.execute("INSERT INTO sendeverwaltung_meta (schluessel, wert) VALUES (?, ?) "
                     "ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert", (key, wert))


def rueckkehr_pause(conn: sqlite3.Connection):
    """Die Sendepause, aus der der Zuschauer gerade zurückkehrt (offen oder eben beendet) – sonst None."""
    p = conn.execute("SELECT id, beginn, ende FROM sendepausen WHERE art='sendepause' ORDER BY id DESC LIMIT 1").fetchone()
    if not p or _meta(conn, META_PAUSE) == str(p[0]):
        return None
    if p[2] is not None and (uhr.jetzt() - uhr.lesen(p[2])).total_seconds() > RUECKKEHR_FENSTER_S:
        return None
    return p


def _titel(conn, video_id: str) -> str:
    r = conn.execute("SELECT title FROM videos WHERE video_id=?", (video_id,)).fetchone()
    return (r[0] if r else None) or video_id


def vorbereiten(conn: sqlite3.Connection, resumables: dict | None = None, videowert=None, saettigung=None) -> Folge | None:
    """Vor dem Neuplanen (der alte Plan ist noch da): Rückkehrfolge bestimmen.
    `resumables` = planner._resumables(now) → {video_id: (start_s, unterbrochen_um)}. Schreibt, committet nicht."""
    p = rueckkehr_pause(conn)
    if not p:
        return None
    jetzt = uhr.jetzt()
    folge = Folge(pause_id=p[0])
    kette = hd.plan_kette(conn, uhr.lesen(p[1]))
    hd.verpasstes_fortschreiben(conn, (p[0], p[1]))           # bis jetzt nachtragen

    # 1) Fortsetzung: zuerst die im alten Plan laufende (persönlich unterbrochene) Sendung,
    #    sonst die jüngste andere fortsetzbare (Regel des Planers, `_resumables`)
    kandidaten: list[tuple[str, float | None, datetime]] = []
    laufend = next((k for k in kette if k["laufend"]), None)
    if laufend:
        kandidaten.append((laufend["video_id"], None, uhr.lesen(p[1])))
    for vid, (start_s, um) in sorted((resumables or {}).items(), key=lambda kv: kv[1][1], reverse=True):
        kandidaten.append((vid, start_s + 10, um))          # _resumables liefert Stelle − 10 s
    for vid, stelle, _ in kandidaten:
        v = conn.execute("SELECT v.status, v.duration_s, f.zustand, f.position FROM videos v "
                         "LEFT JOIN sehfortschritt f ON f.video_id=v.video_id WHERE v.video_id=?", (vid,)).fetchone()
        if not v or v[0] != "geeignet" or v[2] == "abgeschlossen":
            continue
        stelle = v[3] if v[3] is not None else stelle
        if stelle is None or not (MIN_GESEHEN_S <= stelle <= (v[1] or 0) - MIN_REST_S):
            continue
        folge.fortsetzung = {"video_id": vid, "start_s": max(0.0, round(float(stelle) - ANLAUF_S, 1)),
                             "title": _titel(conn, vid)}
        break

    # 2) Nachholsendungen: liegengebliebene Vorschläge einer früheren Rückkehr wieder öffnen, dann vorschlagen
    if nachholredaktion is not None:
        conn.execute("UPDATE nachholpool SET stand='offen', geaendert=? WHERE stand='vorgeschlagen'", (uhr.iso(jetzt),))
        for e in nachholredaktion.vorschlagen(conn, videowert, saettigung)[:NACHHOL_MAX]:
            if folge.fortsetzung and e["video_id"] == folge.fortsetzung["video_id"]:
                continue
            folge.nachholungen.append({"pool_id": e["id"], "video_id": e["video_id"], "title": e.get("title") or e["video_id"],
                                       "verpasst_am": e["verpasst_am"]})

    folge.nachholungen.sort(key=lambda n: n["verpasst_am"])   # gewählt nach Wert, gesendet in verpasster Reihenfolge

    # 3) Anschluss ans aktuelle Programm: was läuft im alten Plan gerade?
    belegt = {folge.fortsetzung["video_id"]} if folge.fortsetzung else set()
    belegt |= {n["video_id"] for n in folge.nachholungen}
    jetzt_k = next((i for i, k in enumerate(kette) if k["start"] <= jetzt < k["ende"]), None)
    if jetzt_k is not None:
        k = kette[jetzt_k]
        dauer = (k["ende"] - k["start"]).total_seconds() or 1
        anteil = (jetzt - k["start"]).total_seconds() / dauer
        wahl, grund = (k, f"läuft seit {anteil:.0%} – von vorn") if anteil < DRITTEL and not k["laufend"] else (None, "")
        if wahl is None:
            wahl = next((x for x in kette[jetzt_k + 1:]), None)
            grund = (f"die laufende Sendung ist zu {anteil:.0%} gelaufen – weiter mit der nächsten"
                     if not k["laufend"] else "die unterbrochene Sendung kommt als Fortsetzung – weiter mit der nächsten")
        if wahl and wahl["video_id"] not in belegt:
            folge.aktuell = {"video_id": wahl["video_id"], "kind": wahl["kind"], "sendung_id": wahl["sendung_id"],
                             "grund": grund, "title": _titel(conn, wahl["video_id"])}
    return folge


def ansage(folge: Folge) -> str:
    teile = []
    if folge.fortsetzung:
        teile.append(f"Weiter mit „{folge.fortsetzung['title']}“")
    n = len(folge.nachholungen)
    if n:
        teile.append(("dann " if teile else "") + ("ein verpasster Beitrag" if n == 1 else f"{n} verpasste Beiträge"))
    teile.append(("danach " if teile else "") + "das laufende Programm")
    text = ", ".join(teile)
    return text[0].upper() + text[1:]


def einplanen(conn: sqlite3.Connection, folge: Folge) -> list[int]:
    """Nach dem Verwerfen des alten Plans: die Folge an den Anfang der Programmliste legen.
    Danach plant der Planer (fill) das aktuelle Programm dahinter. Schreibt, committet nicht."""
    zeit = uhr.iso()
    vorher_max = conn.execute("SELECT COALESCE(MAX(id), 0) FROM program_schedule").fetchone()[0]

    def zeile(video_id: str, kind: str, reason: str, start_s=None) -> int:
        from . import sender as sd
        cur = conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, sender) "
                           "VALUES (?,?,?, 'geplant', ?, ?, ?)", (video_id, kind, reason, zeit, start_s, sd.aktiv_id(conn)))
        return cur.lastrowid

    if folge.fortsetzung:
        f = folge.fortsetzung
        folge.zeilen.append(zeile(f["video_id"], "fortsetzung", f"Fortsetzung · ab Minute {int(f['start_s'] // 60)}",
                                  f["start_s"]))
    for n in folge.nachholungen:
        um = uhr.lesen(n["verpasst_am"])
        folge.zeilen.append(zeile(n["video_id"], "nachholung",
                                  "Nachgeholt · verpasst um " + (um.astimezone().strftime("%H:%M") if um else "?")))
    sequenz_ende = max(folge.zeilen) if folge.zeilen else vorher_max
    if folge.aktuell:
        a = folge.aktuell
        folge.zeilen.append(zeile(a["video_id"], a["kind"] or "regulaer", "Aus dem laufenden Programm"))
    # Versatz → 0, sobald die erste Sendung nach Fortsetzung und Nachholungen beginnt
    _meta_setzen(conn, META_ABGLEICH, str(sequenz_ende))
    _meta_setzen(conn, META_PAUSE, str(folge.pause_id))
    text = ansage(folge)
    conn.execute(
        "INSERT INTO redaktionsentscheidungen (zeit, bereich, art, gegenstand, entscheidung, begruendung, regelversion) "
        "VALUES (?, 'programmabgleich', 'rueckkehrfolge', ?, ?, ?, ?)",
        (zeit, json.dumps({"pause_id": folge.pause_id, "zeilen": folge.zeilen,
                           "fortsetzung": folge.fortsetzung, "nachholungen": folge.nachholungen,
                           "aktuell": folge.aktuell}, ensure_ascii=False, default=str),
         text,
         "; ".join(filter(None, [
             f"Fortsetzung ab {int(folge.fortsetzung['start_s'])} s (gespeicherte Stelle − {ANLAUF_S} s Anlauf)"
             if folge.fortsetzung else "keine fortsetzbare Sendung",
             f"{len(folge.nachholungen)} von höchstens {NACHHOL_MAX} Nachholsendungen (Nachholredaktion)",
             f"Anschluss: {folge.aktuell['grund']}" if folge.aktuell else "Anschluss: neu geplantes Programm",
         ])), REGELVERSION))
    return folge.zeilen


def fortschreiben(conn: sqlite3.Connection) -> list[str]:
    """Im Takt des Hintergrunddienstes: Nachholungen als nachgeholt verbuchen (Versatz anrechnen) und den
    Versatz auf 0 setzen, sobald das aktuelle Programm begonnen hat. Schreibt, committet nicht."""
    getan: list[str] = []
    stand = zv.laden(conn)
    for pid, vid, dauer in conn.execute(
            """SELECT n.id, n.video_id, v.duration_s FROM nachholpool n LEFT JOIN videos v ON v.video_id=n.video_id
               WHERE n.stand='vorgeschlagen' AND EXISTS (SELECT 1 FROM program_schedule s WHERE s.video_id=n.video_id
                     AND s.kind='nachholung' AND s.started_at IS NOT NULL)""").fetchall():
        if nachholredaktion is not None:
            nachholredaktion.nachgeholt(conn, pid)
        stand = zv.anrechnen(stand, float(dauer or 0))
        getan.append(f"nachgeholt:{vid}")
    ab = _meta(conn, META_ABGLEICH)
    if ab is not None and conn.execute("SELECT 1 FROM program_schedule WHERE id > ? AND started_at IS NOT NULL",
                                       (int(ab),)).fetchone():
        vorher = zv.versatz(stand)
        stand = zv.abgleich(stand)
        _meta_setzen(conn, META_ABGLEICH, None)
        conn.execute(
            "INSERT INTO redaktionsentscheidungen (zeit, bereich, art, gegenstand, entscheidung, begruendung, regelversion) "
            "VALUES (?, 'programmabgleich', 'abgleich', NULL, 'Zeitversatz auf 0', ?, ?)",
            (uhr.iso(), f"Anschluss an das aktuelle Programm (vorher {zv.beschreibung(vorher)})", REGELVERSION))
        getan.append("abgleich")
    if getan:
        zv.speichern(conn, stand, f"{REGELVERSION}:{','.join(getan)}")
    return getan


def anzeige(conn: sqlite3.Connection) -> dict:
    """Für die Oberfläche: Zustand, Zeitversatz und – solange die Rückkehrfolge läuft – ihre Ansage."""
    from . import sendesteuerung as st
    stand = zv.laden(conn)
    v = zv.versatz(stand)
    rueckkehr = None
    if _meta(conn, META_ABGLEICH) is not None:
        r = conn.execute("SELECT zeit, entscheidung FROM redaktionsentscheidungen WHERE bereich='programmabgleich' "
                         "AND art='rueckkehrfolge' ORDER BY id DESC LIMIT 1").fetchone()
        if r:
            rueckkehr = {"zeit": r[0], "text": r[1]}
    return {"zustand": st.zustand(conn), "versatz_s": round(v), "anzeige": zv.beschreibung(v), "rueckkehr": rueckkehr}

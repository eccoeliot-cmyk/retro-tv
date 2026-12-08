"""Sendeverwaltung – Schritt 5: Hintergrunddienst, Herzschlag-Wache, Sendearchiv.

Plan: PLAN_SENDEVERWALTUNG.md, Abschnitt 7.

Ein eigener Faden im lokalen Server, Takt 5 s, läuft solange `server.py` läuft (Entscheidung F3):

1. **Herzschlag-Wache**: Meldet sich die Seite länger als 30 s nicht (Lebenszeichen alle 5 s, auch
   während einer Wiedergabepause), wird das zur Sendepause «herzschlag». War die Seite zuletzt im
   Hintergrund (Browser drosseln dort Zeitgeber auf etwa 1×/min), gilt eine längere Frist.
2. **Versatz-Wache**: Wiedergabepause über `VERSATZ_MAX_S` → Sendepause «versatz».
3. **Sendearchiv**: Jede tatsächlich begonnene Sendung kommt nach ihrem Ende ins Archiv, mit
   gesehen ja/teilweise/nein.
4. **Redaktionelle Zeit**: Während einer Sendepause läuft der Plan weiter. Was planmäßig
   zu Ende «gelaufen» wäre, kommt mit gesehen=nein ins Archiv und als `offen` in den Nachholpool.
   Fortgeschrieben wird nur der vorhandene Plan (Jetzt + Vorschau); die Redaktion plant
   in der Abwesenheit nicht weiter.

Außerdem übersetzt `player_ereignis()` die Rohereignisse des Players in Ereignisse der Sendesteuerung
(einschalten, start, pause, fortsetzen, sprung, sendung_ende, ausschalten, rueckkehr, anschluss).

Der Dienst ändert nie den Programmplan (`program_schedule`) und wählt nichts aus.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import traceback
from datetime import datetime, timedelta

from . import sehverzeichnis, sendesteuerung as st, uhr, zeitverwaltung as zv

try:                                    # fehlt die Nachholredaktion, bleibt der Pool einfach unbewertet
    from . import nachholredaktion
except ImportError:
    nachholredaktion = None
from .sendeverwaltung import HERZSCHLAG_LUECKE_S, HERZSCHLAG_S, SENDER_STANDARD

REGELVERSION = "dienst-1"
LUECKE_HINTERGRUND_S = 150      # Seite im Hintergrund: Zeitgeber gedrosselt → längere Frist
SPRUNG_TOLERANZ_S = 10          # Abweichung der Stelle, ab der ein Sprung angenommen wird
BEWERTEN_ALLE_S = 60            # Nachholredaktion: Neubewertung des Pools höchstens so oft
AKTIV = ("bereit", "sendet", "wiedergabepause", "rueckkehr")
ENDSTATUS = ("gesendet", "uebersprungen", "ausgefallen", "unterbrochen")


class Lebenszeichen:
    """Letztes Lebenszeichen der Seite (nur im Speicher – nach einem Neustart gilt der Start als Lebenszeichen)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.zuletzt: datetime = uhr.jetzt()
        self.sichtbar = True
        self.letzte_stelle: tuple[str, float, datetime, str] | None = None   # video, Stelle, Zeit, Typ

    def melden(self, sichtbar: bool | None = None) -> None:
        with self._lock:
            self.zuletzt = uhr.jetzt()
            if sichtbar is not None:
                self.sichtbar = bool(sichtbar)

    def frist(self) -> float:
        return HERZSCHLAG_LUECKE_S if self.sichtbar else LUECKE_HINTERGRUND_S

    def luecke(self) -> float:
        with self._lock:
            return (uhr.jetzt() - self.zuletzt).total_seconds()


lebenszeichen = Lebenszeichen()


# --------------------------------------------------------------------------- Player → Sendesteuerung

def _zahl(x) -> float | None:
    try:
        f = float(x)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def player_ereignis(conn: sqlite3.Connection, typ: str, video_id: str | None = None, position=None,
                    payload: dict | None = None, sendung_id: int | None = None) -> list[str]:
    """Rohereignis des Players auf die Zustandsmaschine abbilden. Gibt die ausgelösten Ereignisse zurück."""
    lebenszeichen.melden()
    pos = _zahl(position)
    if sendung_id is None and video_id:
        r = conn.execute("SELECT id FROM program_schedule WHERE status='laeuft' AND video_id=? ORDER BY id DESC LIMIT 1",
                         (video_id,)).fetchone()
        sendung_id = r[0] if r else None
    kw = {"sendung_id": sendung_id, "video_id": video_id, "position": pos}
    ausgeloest: list[str] = []

    def los(e: str, **extra) -> None:
        if st.ausloesen(conn, e, **kw, **extra).ok:
            ausgeloest.append(e)

    z = st.zustand(conn)
    if typ == "power_on":
        if z == "aus":
            los("einschalten")
        elif z == "sendepause":
            los("rueckkehr")
    elif typ in ("playing", "heartbeat"):
        if z == "aus":
            los("einschalten"); los("start")
        elif z == "bereit":
            los("start")
        elif z == "wiedergabepause":
            los("fortsetzen")
        elif z == "sendepause":
            los("rueckkehr"); los("anschluss")
        elif z == "rueckkehr":
            los("anschluss")
        elif z == "sendet":
            sprung = _sprung(video_id, pos)
            if sprung:
                los("sprung", daten={"von_pos": sprung[0], "nach_pos": sprung[1]})
    elif typ == "paused" and z == "sendet":
        los("pause")
    elif typ in ("ended", "skip") and z == "sendet":
        los("sendung_ende", daten={"ausgang": "vollstaendig" if typ == "ended" else "uebersprungen"})
    elif typ in ("umschalten", "videothek") and z in ("sendet", "wiedergabepause"):
        # Film aus dem Regal gewählt: wie ein Umschalten (laufende Sendung unterbrochen, nicht übersprungen)
        los("umschalten", daten={"von": (payload or {}).get("von"),
                                 "nach": (payload or {}).get("nach") or ("videothek" if typ == "videothek" else None)})
        lebenszeichen.letzte_stelle = None
    elif typ == "abort" and (payload or {}).get("reason") in ("page_closed", "ausschalttimer") and z in AKTIV:
        los("ausschalten")
    if video_id and pos is not None:
        lebenszeichen.letzte_stelle = (video_id, pos, uhr.jetzt(), typ)
    elif typ in ("ended", "skip", "load"):
        lebenszeichen.letzte_stelle = None
    return ausgeloest


def _sprung(video_id: str | None, pos: float | None) -> tuple[float, float] | None:
    """Vergleicht die gemeldete Stelle mit der erwarteten (letzte Stelle + verstrichene Abspielzeit)."""
    alt = lebenszeichen.letzte_stelle
    if not alt or pos is None or alt[0] != video_id:
        return None
    lief = alt[3] in ("playing", "heartbeat")
    erwartet = alt[1] + ((uhr.jetzt() - alt[2]).total_seconds() if lief else 0)
    if abs(pos - erwartet) > SPRUNG_TOLERANZ_S:
        return (round(erwartet, 1), round(pos, 1))
    return None


# --------------------------------------------------------------------------- Wachen

def wachen(conn: sqlite3.Connection) -> list[str]:
    """Herzschlag- und Versatz-Wache. Gibt die ausgelösten Ereignisse zurück."""
    z = st.zustand(conn)
    if z in AKTIV and lebenszeichen.luecke() > lebenszeichen.frist():
        r = st.ausloesen(conn, "herzschlag_fehlt", daten={"luecke_s": round(lebenszeichen.luecke()),
                                                          "sichtbar": lebenszeichen.sichtbar})
        return ["herzschlag_fehlt"] if r.ok else []
    if z == "wiedergabepause" and zv.ueber_maximum(zv.laden(conn)):
        return ["versatz_ueberschritten"] if st.ausloesen(conn, "versatz_ueberschritten").ok else []
    return []


# --------------------------------------------------------------------------- Sendearchiv

def _gesehen(status: str, watched_s, dauer) -> str:
    if status == "gesendet":
        return "ja"
    z = sehverzeichnis.klassifizieren(watched_s, dauer)
    return {"abgeschlossen": "ja", "teilweise_gesehen": "teilweise"}.get(z, "nein")


def archivieren(conn: sqlite3.Connection) -> int:
    """Beendete, tatsächlich begonnene Sendungen ins Archiv (je Sendung genau einmal).
    Ohne gespeicherte Sehzeit (z. B. «unterbrochen» beim Einschalten) gilt die Stelle im Sehverzeichnis."""
    rs = conn.execute(
        f"""SELECT s.id, s.video_id, s.status, s.started_at, s.ended_at,
                   COALESCE(s.watched_s, f.position) AS gesehen_bis, v.duration_s
            FROM program_schedule s LEFT JOIN videos v ON v.video_id=s.video_id
            LEFT JOIN sehfortschritt f ON f.video_id=s.video_id
            WHERE s.started_at IS NOT NULL AND s.status IN ({",".join("?" * len(ENDSTATUS))})
              AND NOT EXISTS (SELECT 1 FROM sendearchiv a WHERE a.sendung_id=s.id)
            ORDER BY s.id""", ENDSTATUS).fetchall()
    jetzt = uhr.iso()
    for sid, vid, status, beginn, ende, watched, dauer in rs:
        conn.execute("INSERT INTO sendearchiv (sendung_id, sender, video_id, ausgestrahlt_beginn, ausgestrahlt_ende, "
                     "gesehen, erfasst) VALUES (?,?,?,?,?,?,?)",
                     (sid, SENDER_STANDARD, vid, beginn, ende, _gesehen(status, watched, dauer), jetzt))
    return len(rs)


def plan_kette(conn: sqlite3.Connection, beginn: datetime) -> list[dict]:
    """Der vorhandene Plan in redaktioneller Zeit ab `beginn` (Beginn der Sendepause):
    erst der Rest der laufenden Sendung (ab der gesehenen Stelle), dann die geplanten Sendungen.
    → [{sendung_id, video_id, kind, start, ende, laufend}]"""
    kette: list[dict] = []
    t = beginn
    laeuft = conn.execute(
        """SELECT s.id, s.video_id, s.kind, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s, f.position FROM program_schedule s
           LEFT JOIN videos v ON v.video_id=s.video_id LEFT JOIN sehfortschritt f ON f.video_id=s.video_id
           WHERE s.status='laeuft' ORDER BY s.id DESC LIMIT 1""").fetchone()
    if laeuft:
        stelle = laeuft[5] if laeuft[5] is not None else (laeuft[3] or 0)
        ende = t + timedelta(seconds=max(0.0, (laeuft[4] or 0) - stelle))
        kette.append({"sendung_id": laeuft[0], "video_id": laeuft[1], "kind": laeuft[2], "start": t, "ende": ende,
                      "laufend": True})
        t = ende
    for sid, vid, kind, start_s, dauer in conn.execute(
            """SELECT s.id, s.video_id, s.kind, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
               LEFT JOIN videos v ON v.video_id=s.video_id
               WHERE s.status='geplant' ORDER BY s.id""").fetchall():
        ende = t + timedelta(seconds=max(0.0, (dauer or 0) - (start_s or 0)))
        kette.append({"sendung_id": sid, "video_id": vid, "kind": kind, "start": t, "ende": ende, "laufend": False})
        t = ende
    return kette


def offene_sendepause(conn: sqlite3.Connection):
    return conn.execute("SELECT id, beginn FROM sendepausen WHERE sender=? AND art='sendepause' AND ende IS NULL "
                        "ORDER BY id DESC LIMIT 1", (SENDER_STANDARD,)).fetchone()


def verpasstes_fortschreiben(conn: sqlite3.Connection, pause=None) -> int:
    """Während einer Sendepause: planmäßig zu Ende gelaufene Sendungen → Archiv (nein) + Nachholpool (offen).
    `pause` = (id, beginn); ohne Angabe die offene Sendepause."""
    p = pause or offene_sendepause(conn)
    if not p:
        return 0
    pause_id = p[0]
    jetzt = uhr.jetzt()
    neu = 0
    for k in plan_kette(conn, uhr.lesen(p[1])):
        if k["ende"] > jetzt:
            break
        if k["laufend"]:            # persönlich unterbrochen → Fortsetzung, nicht verpasst
            continue
        if conn.execute("SELECT 1 FROM sendearchiv WHERE sendung_id=?", (k["sendung_id"],)).fetchone():
            continue
        conn.execute("INSERT INTO sendearchiv (sendung_id, sender, video_id, ausgestrahlt_beginn, ausgestrahlt_ende, "
                     "gesehen, erfasst) VALUES (?,?,?,?,?, 'nein', ?)",
                     (k["sendung_id"], SENDER_STANDARD, k["video_id"], uhr.iso(k["start"]), uhr.iso(k["ende"]),
                      uhr.iso(jetzt)))
        conn.execute("INSERT INTO nachholpool (sendung_id, video_id, pause_id, verpasst_am, stand, regelversion, "
                     "geaendert) VALUES (?,?,?,?, 'offen', ?, ?)",
                     (k["sendung_id"], k["video_id"], pause_id, uhr.iso(k["ende"]), REGELVERSION, uhr.iso(jetzt)))
        neu += 1
    return neu


_letzte_bewertung: list[datetime | None] = [None]


def pool_bewerten(conn: sqlite3.Connection, videowert=None, saettigung=None) -> int:
    """Nachholredaktion laufen lassen (höchstens alle 60 s, nur wenn offene Einträge da sind)."""
    if nachholredaktion is None:
        return 0
    jetzt = uhr.jetzt()
    if _letzte_bewertung[0] and (jetzt - _letzte_bewertung[0]).total_seconds() < BEWERTEN_ALLE_S:
        return 0
    if not conn.execute("SELECT 1 FROM nachholpool WHERE stand='offen' LIMIT 1").fetchone():
        return 0
    _letzte_bewertung[0] = jetzt
    return nachholredaktion.bewerten(conn, videowert, saettigung)["verworfen"]


def takt(conn: sqlite3.Connection, videowert=None, saettigung=None) -> dict:
    """Ein Durchlauf (alle 5 s). Schreibt, committet nicht."""
    verpasst = verpasstes_fortschreiben(conn)
    try:
        from . import programmabgleich
        abgleich = programmabgleich.fortschreiben(conn)
    except ImportError:
        abgleich = []
    return {"wachen": wachen(conn), "verpasst": verpasst, "archiviert": archivieren(conn),
            "verworfen": pool_bewerten(conn, videowert, saettigung), "abgleich": abgleich}


# --------------------------------------------------------------------------- Faden

class Dienst:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self.state = {"laeuft_seit": None, "takte": 0, "letzter": None, "fehler": None}

    def start(self, tx) -> None:
        """`tx` = Kontextmanager für eine schreibende Transaktion (db.tx)."""
        if self._thread is None:
            lebenszeichen.melden()
            self.state["laeuft_seit"] = uhr.iso()
            self._thread = threading.Thread(target=self._loop, args=(tx,), name="sendeverwaltung", daemon=True)
            self._thread.start()

    def _loop(self, tx) -> None:
        while True:
            try:
                with tx() as conn:
                    r = takt(conn)
                self.state["takte"] += 1
                if r["wachen"] or r["verpasst"] or r["archiviert"] or r["verworfen"] or r["abgleich"]:
                    self.state["letzter"] = {"zeit": uhr.iso(), **r}
                    print("Sendeverwaltung:", json.dumps(r, ensure_ascii=False))
            except Exception as e:  # der Faden darf nicht sterben
                self.state["fehler"] = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            time.sleep(HERZSCHLAG_S)


dienst = Dienst()

"""Mehrere Sender (Stufe 5, Variante B): Programmprofile über dasselbe Archiv und dasselbe Interessenmodell.

Die Profile stehen in sender.json (frei editierbar, wird bei Änderung neu gelesen). Ein Profil legt fest,
welche Formate und Längen passen, wie aktuell die Inhalte sein müssen, wie viel Entdeckung vorkommt und
ob das Tagesraster (sendeschema.json) gilt.

Es läuft immer genau ein Sender: Die persönliche Programmzeit und das Sehverzeichnis sind gemeinsam
(Entscheidung F2), die Programmliste gehört dem eingeschalteten Sender. Beim Umschalten wird die
verlassene Sender läuft linear im Hintergrund weiter (planner.umschalten), beim Zurückschalten geht es dort weiter, wo er inzwischen wäre.
Der eingeschaltete Sender steht in der Datenbank (`sendeverwaltung_meta`, Schlüssel `aktiver_sender`).
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime

from . import schedule
from .config import ROOT

PFAD = ROOT / "sender.json"
STANDARD = "haupt"
META = "aktiver_sender"

_FALLBACK = [{"id": STANDARD, "name": "Mein Fernsehen", "taste": "1", "beschreibung": "", "sendeschema": True}]
_cache: dict = {"mtime": None, "sender": _FALLBACK, "original": _FALLBACK, "stand": None}
_umw: dict = {"stand": 0}       # Umwidmungen aus der Datenbank (tv/umwidmung.py); neu_laden() erhöht den Stand
_aktiv: dict = {"wert": None, "bis": 0.0}   # der Planer fragt pro Kandidat – nicht jedes Mal die Datenbank
AKTIV_CACHE_S = 5.0


def neu_laden() -> None:
    """Nach einer Umwidmung: Senderliste beim nächsten Zugriff neu zusammensetzen."""
    _umw["stand"] += 1


def original(sender_id: str) -> dict | None:
    """Profil aus sender.json, ohne Umwidmung."""
    alle()
    return next((s for s in _cache["original"] if s["id"] == sender_id), None)


def alle() -> list[dict]:
    liste = _datei()
    if _cache["stand"] != (_umw["stand"], id(liste)):
        try:
            from . import umwidmung
            neu = umwidmung.ueberschreibungen()
        except Exception:
            neu = {}
        _cache["original"] = liste
        _cache["gemischt"] = [({**neu[s["id"]], "id": s["id"], "taste": s.get("taste")}
                               if s["id"] in neu and s["id"] != STANDARD else s) for s in liste]
        _cache["stand"] = (_umw["stand"], id(liste))
    return _cache["gemischt"]


def _datei() -> list[dict]:
    jetzt = time.monotonic()      # Dateiprüfung höchstens alle 2 s (stat() ist im OneDrive-Ordner teuer)
    if _cache["mtime"] is not None and jetzt < _cache.get("geprueft", 0) + 2:
        return _cache["sender"]
    _cache["geprueft"] = jetzt
    try:
        mtime = PFAD.stat().st_mtime
    except OSError:
        return _FALLBACK
    if _cache["mtime"] != mtime:
        try:
            liste = [s for s in json.loads(PFAD.read_text(encoding="utf-8-sig")).get("sender", []) if s.get("id")]
            if not any(s["id"] == STANDARD for s in liste):
                liste = _FALLBACK + liste
            _cache.update(mtime=mtime, sender=liste)
        except (ValueError, OSError):
            _cache.update(mtime=mtime, sender=_FALLBACK)
    return _cache["sender"]


def profil(sender_id: str | None) -> dict:
    return next((s for s in alle() if s["id"] == sender_id), alle()[0])


def aktiv_id(conn: sqlite3.Connection | None = None) -> str:
    from . import db
    jetzt = time.monotonic()
    if conn is None and _aktiv["wert"] is not None and jetzt < _aktiv["bis"]:
        return profil(_aktiv["wert"])["id"]
    try:
        if conn is not None:
            r = conn.execute("SELECT wert FROM sendeverwaltung_meta WHERE schluessel=?", (META,)).fetchone()
            wert = r[0] if r else None
        else:
            r = db.one("SELECT wert FROM sendeverwaltung_meta WHERE schluessel=?", (META,))
            wert = r["wert"] if r else None
    except sqlite3.Error:
        wert = None
    if conn is None:
        _aktiv.update(wert=wert or STANDARD, bis=jetzt + AKTIV_CACHE_S)
    return profil(wert)["id"]


def aktiv() -> dict:
    return profil(aktiv_id())


def setzen(conn: sqlite3.Connection, sender_id: str) -> dict:
    p = profil(sender_id)
    if p["id"] != sender_id:
        raise ValueError(f"Unbekannter Sender: {sender_id}")
    conn.execute("INSERT INTO sendeverwaltung_meta (schluessel, wert) VALUES (?, ?) "
                 "ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert", (META, sender_id))
    _aktiv.update(wert=None, bis=0.0)
    return p


# --------------------------------------------------------------------------- Raster je Sender

def block_at(dt: datetime, p: dict | None = None) -> dict:
    """Sendeplatz des Senders: das Tagesraster oder – ohne Raster – das Profil rund um die Uhr."""
    p = p or aktiv()
    if p.get("sendeschema", True):
        return schedule.block_at(dt)
    return {"id": p["id"], "name": p.get("name", p["id"]), "beschreibung": p.get("beschreibung", ""),
            "formate": p.get("formate") or {}, "min_min": p.get("min_min", 0), "max_min": p.get("max_min", 120),
            "nachrichten_min": p.get("nachrichten_min", 0), "fortsetzung": p.get("fortsetzung", False),
            "vorzug": p.get("vorzug")}


def theme_at(dt: datetime, p: dict | None = None) -> str | None:
    p = p or aktiv()
    if p.get("sendeschema", True) or p.get("themenabend"):
        return schedule.theme_at(dt)
    return None


def starts_between(a: datetime, b: datetime, p: dict | None = None) -> list:
    p = p or aktiv()
    return schedule.starts_between(a, b) if p.get("sendeschema", True) else []


def rest_of_day(after: datetime, labels: dict[str, str], p: dict | None = None) -> list[dict]:
    p = p or aktiv()
    if p.get("sendeschema", True):
        return schedule.rest_of_day(after, labels)
    ende = schedule.sendeschluss(after)
    return [{"start": ende.isoformat(timespec="seconds"), "block": "sendeschluss", "name": "Sendeschluss",
             "description": "Neuer Sendetag, Regieanweisungen laufen aus"}]


def passt(v: dict, now: datetime, p: dict | None = None) -> bool:
    """Darf das Video auf diesem Sender laufen? (Themen, Formate, Länge, Aktualität)"""
    p = p or aktiv()
    if p.get("nur_themen") and not set(v.get("topics") or []) & set(p["nur_themen"]):
        return False
    # ohne_themen: was zusätzlich so erkannt wird, gehört nicht auf diesen Sender – ein Gespräch über Satire
    # (Interview, Podcast) ist keine Comedy, auch wenn „Satire“ im Titel steht
    if p.get("ohne_themen") and set(v.get("topics") or []) & set(p["ohne_themen"]):
        return False
    if p.get("nur_clips"):                  # Musik-Sender: nur Musikclips, keine Konzerte, Dokus, Gespräche
        from . import musik
        if not musik.ist_clip(v):
            return False
    if p.get("sendeschema", True) and not p.get("nur_formate"):
        return True
    nur = p.get("nur_formate")
    if nur and v.get("format") not in nur:
        return False
    dauer = (v.get("duration_s") or 0) / 60
    if p.get("max_min") and dauer > float(p["max_min"]) * 1.1:
        return False
    if p.get("min_min") and dauer < float(p["min_min"]):
        return False
    if p.get("max_alter_h"):
        from . import db
        pub = db.parse_ts(v.get("published_at"))
        if pub is None or (now - pub).total_seconds() > float(p["max_alter_h"]) * 3600:
            return False
    return True


def themen_bedarf() -> set[str]:
    """Themen, auf die sich ein Sender beschränkt (nur_themen) – für die Suche nach Nachschub."""
    return {t for s in alle() for t in (s.get("nur_themen") or [])}


def uebersicht(aktiv_sender: str | None = None) -> list[dict]:
    a = aktiv_sender or aktiv_id()
    return [{"id": s["id"], "name": s.get("name", s["id"]), "taste": s.get("taste"),
             "beschreibung": s.get("beschreibung", ""), "aktiv": s["id"] == a,
             "umgewidmet": bool(s.get("umgewidmet"))} for s in alle()]

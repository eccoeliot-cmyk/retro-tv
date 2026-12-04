"""Sendeschema: Tagesraster mit Sendeplätzen (Frühprogramm, Hauptsendung 20:15, Nachtprogramm …).

Das Raster steht in sendeschema.json und ist frei editierbar. Jeder Block legt fest, welche Formate
und Längen passen, wie oft Nachrichten kommen und ob ein Themenabend stattfindet.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta

from . import db
from .config import ROOT

SCHEMA_PATH = ROOT / "sendeschema.json"
DAY_START_HOUR = 4            # Sendetag beginnt (und endet) um 4 Uhr

_FALLBACK = [{"id": "programm", "name": "Programm", "start": "00:00", "beschreibung": "",
              "formate": {}, "min_min": 0, "max_min": 120, "nachrichten_min": 60}]
_cache: dict = {"mtime": None, "blocks": _FALLBACK}


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def blocks() -> list[dict]:
    """Blöcke sortiert nach Startzeit; Datei wird bei Änderung neu gelesen."""
    # Dateiprüfung höchstens alle 2 s (der Planer fragt pro Kandidat; stat() ist im OneDrive-Ordner teuer)
    jetzt = time.monotonic()
    if _cache["mtime"] is not None and jetzt < _cache.get("geprueft", 0) + 2:
        return _cache["blocks"]
    _cache["geprueft"] = jetzt
    try:
        mtime = SCHEMA_PATH.stat().st_mtime
    except OSError:
        return _FALLBACK
    if _cache["mtime"] != mtime:
        try:
            data = json.loads(SCHEMA_PATH.read_text(encoding="utf-8-sig"))
            bl = sorted(data.get("bloecke", []), key=lambda b: _minutes(b["start"]))
            for b in bl:
                b["_min"] = _minutes(b["start"])
            _cache.update(mtime=mtime, blocks=bl or _FALLBACK, daten=data)
        except (ValueError, KeyError, OSError):
            _cache.update(mtime=mtime, blocks=_FALLBACK)
    return _cache["blocks"]


def nachrichten_termine(a: datetime, b: datetime) -> list[datetime]:
    """Feste Nachrichtenzeiten (sendeschema.json, nachrichten_zeiten) im Zeitraum [a, b], Ortszeit."""
    blocks()
    zeiten = (_cache.get("daten") or {}).get("nachrichten_zeiten") or []
    la = a.astimezone()
    tag = la.replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for d in range(-1, 3):
        for z in zeiten:
            t = tag + timedelta(days=d, minutes=_minutes(z))
            if la <= t <= b.astimezone():
                out.append(t)
    return sorted(out)


def block_at(dt: datetime) -> dict:
    local = dt.astimezone()
    minute = local.hour * 60 + local.minute
    bl = blocks()
    current = bl[-1]                      # vor dem ersten Block: letzter Block des Vortags
    for b in bl:
        if b.get("_min", 0) <= minute:
            current = b
    return current


def starts_between(a: datetime, b: datetime) -> list[tuple[datetime, dict]]:
    """Alle Blockanfänge im Zeitraum (a, b]."""
    out = []
    la = a.astimezone()
    day = la.replace(hour=0, minute=0, second=0, microsecond=0)
    for d in range(0, 3):
        base = day + timedelta(days=d)
        for blk in blocks():
            t = base + timedelta(minutes=blk.get("_min", 0))
            if la < t <= b.astimezone():
                out.append((t, blk))
    return sorted(out, key=lambda x: x[0])


def next_fixed_start(dt: datetime, within_min: int = 45) -> tuple[datetime, dict] | None:
    """Nächster Block, der pünktlich beginnen soll – falls er bald ansteht."""
    for t, blk in starts_between(dt, dt + timedelta(minutes=within_min)):
        if blk.get("fest"):
            return t, blk
    return None


def sendetag(dt: datetime) -> str:
    return (dt.astimezone() - timedelta(hours=DAY_START_HOUR)).date().isoformat()


def sendeschluss(dt: datetime) -> datetime:
    local = dt.astimezone()
    cut = local.replace(hour=DAY_START_HOUR, minute=0, second=0, microsecond=0)
    if local >= cut:
        cut += timedelta(days=1)
    return cut


# --------------------------------------------------------------------------- Themenabend

def theme_for(day: str, block_id: str) -> str | None:
    r = db.one("SELECT topic FROM day_plan WHERE day=? AND block=?", (day, block_id))
    return r["topic"] if r else None


def ensure_themes(now: datetime, profile, cands: list[dict], blocked_topics: set[str]) -> None:
    """Legt für die Themenabend-Blöcke des Sendetags ein Thema fest (einmal am Tag, stabil).

    Gewählt wird ein starkes, nicht gesättigtes Thema mit genug langen Beiträgen im Archiv,
    das an den beiden Vortagen kein Themenabend war. Ist das Thema inzwischen gesperrt
    („Genug davon“) und der Block noch nicht begonnen, wird neu gewählt.
    """
    day = sendetag(now)
    local_now = now.astimezone()
    for blk in blocks():
        if not blk.get("themenabend"):
            continue
        start = _block_start_on(day, blk)
        current = theme_for(day, blk["id"])
        if current and (current not in blocked_topics or local_now >= start):
            continue
        recent = {r["topic"] for r in db.rows(
            "SELECT topic FROM day_plan WHERE block=? AND day < ? ORDER BY day DESC LIMIT 2", (blk["id"], day))}
        long_cands: dict[str, list[float]] = {}
        for v in cands:
            if v["format"] in ("doku", "reportage"):
                for t in v["topics"]:
                    long_cands.setdefault(t, []).append(v["duration_s"] or 0)
        best, best_score = None, 0.0
        for t, w in profile.weights.items():
            durs = long_cands.get(t, [])
            if w <= 0 or t in blocked_topics or len(durs) < 3 or sum(durs) < 100 * 60:
                continue
            score = w * profile.saturation_factor([t]) * (0.6 if t in recent else 1.0)
            if score > best_score:
                best, best_score = t, score
        if best:
            with db.tx() as conn:
                conn.execute("INSERT INTO day_plan (day, block, topic, created_at) VALUES (?,?,?,?) "
                             "ON CONFLICT(day, block) DO UPDATE SET topic=excluded.topic, created_at=excluded.created_at",
                             (day, blk["id"], best, db.now_iso()))


def _block_start_on(day: str, blk: dict) -> datetime:
    """Startzeit eines Blocks innerhalb eines Sendetags (Blöcke vor 4 Uhr gehören zum nächsten Kalendertag)."""
    base = datetime.fromisoformat(day).replace(tzinfo=datetime.now().astimezone().tzinfo)
    minute = blk.get("_min", 0)
    if minute < DAY_START_HOUR * 60:
        minute += 24 * 60
    return (base + timedelta(minutes=minute)).astimezone()


def theme_at(dt: datetime) -> str | None:
    blk = block_at(dt)
    if not blk.get("themenabend"):
        return None
    return theme_for(sendetag(dt), blk["id"])


# --------------------------------------------------------------------------- Vorschau

def rest_of_day(after: datetime, labels: dict[str, str]) -> list[dict]:
    """Sendeplätze nach dem konkret geplanten Teil bis Sendeschluss („20:15 Hauptsendung“)."""
    end = sendeschluss(after)
    day = sendetag(after)
    out = []
    for t, blk in starts_between(after, end - timedelta(minutes=1)):
        theme = theme_for(day, blk["id"]) if blk.get("themenabend") else None
        out.append({
            "start": t.isoformat(timespec="seconds"), "block": blk["id"], "name": blk.get("name", blk["id"]),
            "description": (f"Themenabend: {labels.get(theme, theme)}" if theme else blk.get("beschreibung", "")),
        })
    out.append({"start": end.isoformat(timespec="seconds"), "block": "sendeschluss", "name": "Sendeschluss",
                "description": "Neuer Sendetag, Regieanweisungen laufen aus"})
    return out

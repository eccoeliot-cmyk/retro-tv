"""Austauschbare Uhr der Sendeverwaltung.

Alle Bereiche der Sendeverwaltung fragen die Zeit nur hier ab (`jetzt()`), nie direkt über
`datetime.now`. So lassen sich Abwesenheiten, Pausen und Sendeschluss in Proben mit einer
simulierten Uhr nachstellen, ohne Stunden zu warten. Im Betrieb ist es die echte Uhr (UTC).
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

_lock = threading.Lock()
_fest: datetime | None = None   # gesetzt = simulierte Uhr, None = echte Uhr


def jetzt() -> datetime:
    """Aktuelle Zeit in UTC (echt oder simuliert)."""
    with _lock:
        if _fest is not None:
            return _fest
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    """Zeitstempel im Speicherformat (UTC, Sekunden)."""
    dt = dt or jetzt()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def lesen(value: str | None) -> datetime | None:
    """Gespeicherten Zeitstempel lesen; ohne Zeitzone gilt UTC."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def simulieren(start: datetime) -> None:
    """Uhr anhalten und auf `start` stellen (nur für Proben)."""
    global _fest
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    with _lock:
        _fest = start.astimezone(timezone.utc)


def vorspulen(sekunden: float) -> datetime:
    """Simulierte Uhr weiterstellen. Fehler, wenn die echte Uhr läuft."""
    global _fest
    with _lock:
        if _fest is None:
            raise RuntimeError("vorspulen() geht nur mit simulierter Uhr (erst simulieren())")
        _fest = _fest + timedelta(seconds=sekunden)
        return _fest


def echt() -> None:
    """Zurück zur echten Uhr."""
    global _fest
    with _lock:
        _fest = None


def ist_simuliert() -> bool:
    with _lock:
        return _fest is not None

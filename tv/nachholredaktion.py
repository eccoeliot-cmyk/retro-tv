"""Sendeverwaltung – Schritt 6: Nachholredaktion.

Plan: PLAN_SENDEVERWALTUNG.md, Abschnitte 4.3 und 8. Reiner Programmcode; ein Sprachmodell darf später
(Schritt 9) nur einen Hinweis beisteuern, nie entscheiden.

Bewertet die verpassten Sendungen im Nachholpool:

    wert = videowert × haltbarkeit(format, alter) × sättigungsfaktor(thema) × (0,7 wenn Thema schon im Programm)

Verwerfen (immer mit Grund, `stand=verworfen`):
- `nicht_mehr_verfuegbar` Video nicht mehr sendefähig (ausgeschlossen, gesperrt, nicht einbettbar)
- `schon_gesehen`         im Sehverzeichnis abgeschlossen
- `ueberholt`             Nachricht älter als 6 h oder durch eine neuere Nachricht zum selben Thema ersetzt
- `zu_alt`                Haltbarkeit des Formats abgelaufen
- `kein_platz`            bei der Rückkehr nicht unter den besten zwei (`vorschlagen`)

Jede Entscheidung (verworfen, vorgeschlagen) landet mit Begründung und Regelversion in
`redaktionsentscheidungen`. Die laufende Neubewertung schreibt nur den Wert in den Pool.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Callable

from . import uhr
from .sendeverwaltung import NACHHOL_MAX

REGELVERSION = "nachhol-1"
STUNDE = 3600.0
# Haltbarkeit je Format in Sekunden (None = praktisch unbegrenzt); dazwischen fällt sie linear auf 0
HALTBARKEIT_S: dict[str, float | None] = {
    "nachricht": 6 * STUNDE,
    "live": 6 * STUNDE,
    "short": 48 * STUNDE,
    "kurzbeitrag": 48 * STUNDE,
    "reportage": 7 * 24 * STUNDE,
    "sonstiges": 7 * 24 * STUNDE,
    "doku": None,
    "ueberlang": None,
}
HALTBARKEIT_STANDARD_S = 7 * 24 * STUNDE
THEMA_IM_PROGRAMM = 0.7

Videowert = Callable[[dict], float]


def ist_nachricht(v: dict) -> bool:
    return v.get("format") == "nachricht" or v.get("kind") == "nachrichten"


def haltbarkeit(v: dict, alter_s: float) -> float:
    """1 = frisch, 0 = abgelaufen."""
    h = HALTBARKEIT_S["nachricht"] if ist_nachricht(v) else HALTBARKEIT_S.get(v.get("format") or "",
                                                                                HALTBARKEIT_STANDARD_S)
    if h is None:
        return 1.0
    return max(0.0, 1.0 - max(0.0, alter_s) / h)


def einfacher_videowert(v: dict) -> float:
    """Ohne Interessenmodell: alle gleich (Plan, Abschnitt 8)."""
    return 1.0


def videowert_aus_profil() -> tuple[Videowert, Callable[[list[str]], float]]:
    """Videowert und Sättigungsfaktor aus dem Interessenmodell (Stufe 3)."""
    from .profile import compute
    p = compute()

    def wert(v: dict) -> float:
        ts = v.get("topics") or []
        basis = sum(p.weights.get(t, 0.5) for t in ts) / len(ts) if ts else 0.6
        kanal = 1.0 + 0.3 * p.channel_score.get(v.get("channel_id") or "", 0.0)
        return max(0.0, basis * kanal)
    return wert, p.saturation_factor


# --------------------------------------------------------------------------- Bewertung

def _eintraege(conn: sqlite3.Connection, staende: tuple[str, ...]) -> list[dict]:
    rs = conn.execute(
        f"""SELECT n.id, n.sendung_id, n.video_id, n.verpasst_am, n.stand, n.wert,
                   v.status AS vstatus, v.embeddable, v.blocked_here, v.format, v.topics, v.channel_id, v.title,
                   v.published_at, s.kind, f.zustand AS seh
            FROM nachholpool n LEFT JOIN videos v ON v.video_id=n.video_id
            LEFT JOIN program_schedule s ON s.id=n.sendung_id
            LEFT JOIN sehfortschritt f ON f.video_id=n.video_id
            WHERE n.stand IN ({",".join("?" * len(staende))}) ORDER BY n.id""", staende).fetchall()
    keys = ("id", "sendung_id", "video_id", "verpasst_am", "stand", "wert", "vstatus", "embeddable", "blocked_here",
            "format", "topics", "channel_id", "title", "published_at", "kind", "seh")
    out = []
    for r in rs:
        e = dict(zip(keys, tuple(r)))
        try:
            e["topics"] = json.loads(e["topics"] or "[]")
        except ValueError:
            e["topics"] = []
        out.append(e)
    return out


def _themen_im_programm(conn: sqlite3.Connection) -> set[str]:
    out: set[str] = set()
    for (t,) in conn.execute("""SELECT v.topics FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                                WHERE s.status IN ('laeuft','geplant')"""):
        try:
            out |= set(json.loads(t or "[]"))
        except ValueError:
            pass
    return out


def _neuere_nachricht(conn: sqlite3.Connection, e: dict) -> str | None:
    """Titel einer neueren Nachricht zum selben Thema (im Pool, Archiv oder Programm) – sonst None."""
    if not e["topics"] or not e["published_at"]:
        return None
    rs = conn.execute(
        """SELECT v.title, v.topics, v.published_at FROM videos v
           WHERE v.video_id != ? AND v.format='nachricht' AND v.published_at > ?
             AND (v.video_id IN (SELECT video_id FROM nachholpool WHERE stand IN ('offen','vorgeschlagen'))
                  OR v.video_id IN (SELECT video_id FROM sendearchiv)
                  OR v.video_id IN (SELECT video_id FROM program_schedule WHERE status IN ('laeuft','geplant')))""",
        (e["video_id"], e["published_at"])).fetchall()
    for title, topics, _ in rs:
        try:
            if set(json.loads(topics or "[]")) & set(e["topics"]):
                return title
        except ValueError:
            continue
    return None


def pruefen(conn: sqlite3.Connection, e: dict, jetzt: datetime) -> tuple[str, str] | None:
    """Verwerfungsgrund (grund, begründung) oder None, wenn der Eintrag im Pool bleibt."""
    if e["vstatus"] != "geeignet" or e["embeddable"] == 0 or e["blocked_here"] == 1:
        return "nicht_mehr_verfuegbar", "Video ist nicht mehr sendefähig"
    if e["seh"] == "abgeschlossen":
        return "schon_gesehen", "im Sehverzeichnis abgeschlossen"
    alter = (jetzt - (uhr.lesen(e["verpasst_am"]) or jetzt)).total_seconds()
    if haltbarkeit(e, alter) <= 0:
        if ist_nachricht(e):
            return "ueberholt", f"Nachricht seit {alter / STUNDE:.1f} h verpasst (Haltbarkeit 6 h)"
        return "zu_alt", f"Haltbarkeit für «{e['format']}» abgelaufen ({alter / STUNDE:.0f} h)"
    if ist_nachricht(e):
        neuer = _neuere_nachricht(conn, e)
        if neuer:
            return "ueberholt", f"neuere Nachricht zum selben Thema: {neuer[:80]}"
    return None


def wert(e: dict, jetzt: datetime, videowert: Videowert, saettigung, im_programm: set[str]) -> float:
    alter = (jetzt - (uhr.lesen(e["verpasst_am"]) or jetzt)).total_seconds()
    w = videowert(e) * haltbarkeit(e, alter) * saettigung(e["topics"])
    if set(e["topics"]) & im_programm:
        w *= THEMA_IM_PROGRAMM
    return round(w, 4)


def _entscheidung(conn, art: str, e: dict, entscheidung: str, begruendung: str, zeit: str) -> None:
    conn.execute(
        "INSERT INTO redaktionsentscheidungen (zeit, bereich, art, gegenstand, entscheidung, begruendung, regelversion) "
        "VALUES (?, 'nachholredaktion', ?, ?, ?, ?, ?)",
        (zeit, art, json.dumps({"pool_id": e["id"], "video_id": e["video_id"], "sendung_id": e["sendung_id"],
                                "titel": (e.get("title") or "")[:120]}, ensure_ascii=False),
         entscheidung, begruendung, REGELVERSION))


def _verwerfen(conn, e: dict, grund: str, begruendung: str, zeit: str) -> None:
    conn.execute("UPDATE nachholpool SET stand='verworfen', grund=?, regelversion=?, geaendert=? WHERE id=?",
                 (grund, REGELVERSION, zeit, e["id"]))
    _entscheidung(conn, "verwerfen", e, f"verworfen: {grund}", begruendung, zeit)


def bewerten(conn: sqlite3.Connection, videowert: Videowert | None = None, saettigung=None) -> dict:
    """Alle offenen Einträge prüfen: Überholtes verwerfen, den Rest neu bewerten. Schreibt, committet nicht."""
    offen = _eintraege(conn, ("offen",))
    if not offen:
        return {"verworfen": 0, "bewertet": 0}
    if videowert is None:
        videowert, saettigung = videowert_aus_profil()
    saettigung = saettigung or (lambda topics: 1.0)
    jetzt = uhr.jetzt()
    zeit = uhr.iso(jetzt)
    im_programm = _themen_im_programm(conn)
    verworfen = bewertet = 0
    for e in offen:
        g = pruefen(conn, e, jetzt)
        if g:
            _verwerfen(conn, e, g[0], g[1], zeit)
            verworfen += 1
            continue
        w = wert(e, jetzt, videowert, saettigung, im_programm)
        if w != e["wert"]:
            conn.execute("UPDATE nachholpool SET wert=?, regelversion=?, geaendert=? WHERE id=?",
                         (w, REGELVERSION, zeit, e["id"]))
        bewertet += 1
    return {"verworfen": verworfen, "bewertet": bewertet}


def vorschlagen(conn: sqlite3.Connection, videowert: Videowert | None = None, saettigung=None,
                anzahl: int = NACHHOL_MAX) -> list[dict]:
    """Bei der Rückkehr: frisch bewerten, die besten (höchstens zwei) vorschlagen, den Rest verwerfen (kein_platz).
    Bei gleichem Wert gewinnt die früher verpasste Sendung (Reihenfolge des Plans)."""
    anzahl = min(anzahl, NACHHOL_MAX)
    bewerten(conn, videowert, saettigung)
    zeit = uhr.iso()
    offen = sorted(_eintraege(conn, ("offen",)), key=lambda e: (-(e["wert"] or 0), e["verpasst_am"], e["id"]))
    gewaehlt = [e for e in offen if (e["wert"] or 0) > 0][:anzahl]
    for i, e in enumerate(gewaehlt, 1):
        conn.execute("UPDATE nachholpool SET stand='vorgeschlagen', regelversion=?, geaendert=? WHERE id=?",
                     (REGELVERSION, zeit, e["id"]))
        _entscheidung(conn, "vorschlagen", e, f"nachholen (Platz {i})", f"Nachholwert {e['wert']:.3f}", zeit)
    grenze = gewaehlt[-1]["wert"] if gewaehlt else None
    for e in offen:
        if e not in gewaehlt:
            _verwerfen(conn, e, "kein_platz",
                       f"Nachholwert {(e['wert'] or 0):.3f} – nicht unter den besten {anzahl}"
                       + (f" (Grenze {grenze:.3f})" if grenze is not None else ""), zeit)
    return gewaehlt


def nachgeholt(conn: sqlite3.Connection, pool_id: int) -> None:
    """Vorgeschlagene Sendung wurde gesendet (der Programmabgleich ruft das auf, Schritt 7)."""
    conn.execute("UPDATE nachholpool SET stand='nachgeholt', geaendert=? WHERE id=? AND stand='vorgeschlagen'",
                 (uhr.iso(), pool_id))

"""Letztes Video – Menüpunkt in OPTIONEN.

Die App merkt sich jedes gestreamte Video: beim Start den Link, danach alle 15 Minuten die Stelle, jeweils mit
Zeitstempel. „Letztes Video“ holt das zuletzt gesehene Video zurück (nicht das gerade laufende) – ab der gemerkten
Stelle, oder von vorn, wenn man erst angefangen hatte oder es fast zu Ende war.
"""
from __future__ import annotations

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS letzte_videos (
    video_id     TEXT PRIMARY KEY,
    link         TEXT NOT NULL,
    titel        TEXT,
    position_s   REAL,
    dauer_s      INTEGER,
    ts           TEXT NOT NULL            -- zuletzt gemerkt (Start oder 15-Minuten-Stand)
);
"""
BEHALTEN = 500                   # so viele Einträge bleiben (Stellen auch für den Verlauf), ältere fallen weg
VON_VORN_S = 30                  # erst angeschaut: von vorn
FAST_ZU_ENDE = 0.95              # fast zu Ende: von vorn
RUECKSPRUNG_S = 5                # ein paar Sekunden vor der Stelle einsteigen
NICHT_MERKEN = ("werbung", "vorspann", "trailer", "eilmeldung")


def init(conn) -> None:
    conn.executescript(SCHEMA)


def merken(video_id: str, position_s: float | None = None, kind: str | None = None) -> dict | None:
    """Beim Start (Stelle 0) und alle 15 Minuten aufgerufen: Link, Stelle und Zeitstempel festhalten."""
    if not video_id or (kind or "") in NICHT_MERKEN:
        return None
    v = db.one("SELECT video_id, title, duration_s FROM videos WHERE video_id=?", (video_id,))
    if not v:
        return None
    from .gespeichert import link
    pos = max(0.0, float(position_s)) if isinstance(position_s, (int, float)) else None
    with db.tx() as conn:
        conn.execute("""INSERT INTO letzte_videos (video_id, link, titel, position_s, dauer_s, ts) VALUES (?,?,?,?,?,?)
                        ON CONFLICT(video_id) DO UPDATE SET link=excluded.link, titel=excluded.titel,
                            position_s=COALESCE(excluded.position_s, letzte_videos.position_s),
                            dauer_s=excluded.dauer_s, ts=excluded.ts""",
                     (video_id, link(video_id, pos), v["title"], pos, v["duration_s"], db.now_iso()))
        conn.execute("DELETE FROM letzte_videos WHERE video_id NOT IN "
                     "(SELECT video_id FROM letzte_videos ORDER BY ts DESC LIMIT ?)", (BEHALTEN,))
    return eintrag(video_id)


def eintrag(video_id: str) -> dict | None:
    r = db.one("SELECT * FROM letzte_videos WHERE video_id=?", (video_id,))
    return dict(r) if r else None


def letztes(ausser: str | None = None) -> dict | None:
    """Das zuletzt gesehene Video, das nicht gerade läuft (und noch abspielbar ist)."""
    r = db.one("""SELECT l.* FROM letzte_videos l JOIN videos v ON v.video_id=l.video_id
                  WHERE l.video_id != ? AND v.embeddable=1 AND v.blocked_here=0
                    AND COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar')
                  ORDER BY l.ts DESC LIMIT 1""", (ausser or "",))
    return dict(r) if r else None


VERLAUF_TAGE = 30


def verlauf(tage: int = VERLAUF_TAGE) -> list[dict]:
    """Was in den letzten `tage` Tagen über die App lief – jedes Video einmal, das zuletzt gesehene zuerst.
    Werbung, Vorspann, Trailer und Eilmeldungen nicht; Ausgefallenes und Verpasstes auch nicht."""
    from datetime import timedelta
    ab = (db.now() - timedelta(days=tage)).isoformat(timespec="seconds")
    rows = db.rows(
        """SELECT s.video_id, MAX(s.started_at) AS zuletzt, COUNT(*) AS mal, MAX(COALESCE(s.watched_s, 0)) AS gesehen_s,
                  v.title, v.channel_title, v.duration_s, l.position_s
           FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
           LEFT JOIN letzte_videos l ON l.video_id=s.video_id
           WHERE s.started_at >= ? AND s.status IN ('gesendet','uebersprungen','unterbrochen','laeuft')
             AND s.kind NOT IN ('werbung','vorspann','trailer','eilmeldung')
           GROUP BY s.video_id ORDER BY zuletzt DESC LIMIT 1000""", (ab,))
    from .gespeichert import link
    import json
    bewertung: dict[str, str] = {}                # letzte Daumen-Bewertung je Video (👍 / 👎)
    ids = [r["video_id"] for r in rows]
    for i in range(0, len(ids), 500):
        teil = ids[i:i + 500]
        for e in db.rows(f"SELECT video_id, payload FROM events WHERE type='feedback' AND video_id IN "
                         f"({','.join('?' * len(teil))}) ORDER BY id", tuple(teil)):
            try:
                wert = json.loads(e["payload"] or "{}").get("value")
            except (json.JSONDecodeError, AttributeError):
                continue
            if wert in ("up", "down"):
                bewertung[e["video_id"]] = wert
    out = []
    for r in rows:
        d = dict(r)
        d["bewertung"] = bewertung.get(d["video_id"])
        st = startstelle({"position_s": d["position_s"], "dauer_s": d["duration_s"]}) if d["position_s"] else None
        d["ab_s"] = st
        d["link"] = link(d["video_id"])
        out.append(d)
    return out


def startstelle(e: dict) -> int | None:
    """Ab wo es weitergeht: None = von vorn."""
    pos, dauer = e.get("position_s") or 0, e.get("dauer_s") or 0
    if pos < VON_VORN_S or (dauer and pos >= dauer * FAST_ZU_ENDE):
        return None
    return int(max(0, pos - RUECKSPRUNG_S))

"""Gespeichert – Taste SPEICHERN am Fernseher.

Merkt sich die gerade laufende Sendung (YouTube-Link, Titel, Kanal und die Stelle, an der gespeichert wurde),
damit man sie später erneut aufrufen kann: von vorn oder ab der gespeicherten Stelle. Einträge bleiben, bis man sie
selbst löscht – auch wenn das Video im Programm längst gelaufen ist.

Jeder Eintrag liegt auf einer festen Kassette (fach 0, 1, 2 …) im Kassettenstapel: ein neuer Eintrag kommt auf die
erste freie Kassette, gelöschte Kassetten werden wieder frei – die übrigen bleiben, wo sie sind.
"""
from __future__ import annotations

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS gespeichert (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id     TEXT NOT NULL UNIQUE,
    titel        TEXT NOT NULL,
    kanal        TEXT,
    link         TEXT NOT NULL,
    position_s   REAL,
    dauer_s      INTEGER,
    gespeichert  TEXT NOT NULL
);
"""


def init(conn) -> None:
    conn.executescript(SCHEMA)
    spalten = {r[1] for r in conn.execute("PRAGMA table_info(gespeichert)")}
    if "fach" not in spalten:
        conn.execute("ALTER TABLE gespeichert ADD COLUMN fach INTEGER")
    ohne = [r[0] for r in conn.execute("SELECT id FROM gespeichert WHERE fach IS NULL ORDER BY id")]
    for eid in ohne:
        conn.execute("UPDATE gespeichert SET fach=? WHERE id=?", (_freies_fach(conn), eid))


def _freies_fach(conn) -> int:
    belegt = {r[0] for r in conn.execute("SELECT fach FROM gespeichert WHERE fach IS NOT NULL")}
    f = 0
    while f in belegt:
        f += 1
    return f


def link(video_id: str, position_s: float | None = None) -> str:
    """Offizieller YouTube-Link, auf Wunsch mit Startzeit."""
    t = int(position_s or 0)
    return f"https://www.youtube.com/watch?v={video_id}" + (f"&t={t}s" if t >= 5 else "")


def speichern(video_id: str, position_s: float | None = None) -> dict:
    """Video speichern (oder einen schon gespeicherten Eintrag auf die neue Stelle setzen)."""
    v = db.one("SELECT video_id, title, channel_title, duration_s FROM videos WHERE video_id=?", (video_id,))
    if not v:
        raise ValueError("Zu dieser Sendung gibt es nichts zu speichern.")
    pos = max(0.0, float(position_s)) if position_s is not None else None
    if pos is not None and v["duration_s"] and pos >= v["duration_s"] - 10:
        pos = None                       # am Ende gespeichert: später von vorn
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO gespeichert (video_id, titel, kanal, link, position_s, dauer_s, gespeichert, fach)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(video_id) DO UPDATE SET position_s=excluded.position_s, gespeichert=excluded.gespeichert,
                 titel=excluded.titel, kanal=excluded.kanal, link=excluded.link""",
            (video_id, v["title"] or video_id, v["channel_title"], link(video_id), pos, v["duration_s"], db.now_iso(),
             _freies_fach(conn)))
    return eintrag(video_id)


def eintrag(video_id: str) -> dict | None:
    r = db.one("SELECT * FROM gespeichert WHERE video_id=?", (video_id,))
    return _aufbereiten(r) if r else None


def _aufbereiten(r) -> dict:
    return {"id": r["id"], "video_id": r["video_id"], "titel": r["titel"], "kanal": r["kanal"],
            "link": link(r["video_id"]), "link_stelle": link(r["video_id"], r["position_s"]),
            "position_s": r["position_s"], "dauer_s": r["dauer_s"], "gespeichert": r["gespeichert"], "fach": r["fach"]}


def liste() -> list[dict]:
    return [_aufbereiten(r) for r in db.rows(
        "SELECT g.* FROM gespeichert g LEFT JOIN videos v ON v.video_id=g.video_id "
        "WHERE COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar') "
        "ORDER BY g.gespeichert DESC")]


def loeschen(eintrag_id: int) -> bool:
    with db.tx() as conn:
        return conn.execute("DELETE FROM gespeichert WHERE id=?", (eintrag_id,)).rowcount > 0

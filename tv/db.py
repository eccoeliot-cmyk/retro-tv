"""SQLite-Datenbank: Schema, Verbindungen, kleine Hilfen."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import SEED_INTERESTS, data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    video_id       TEXT PRIMARY KEY,
    channel_id     TEXT,
    channel_title  TEXT,
    title          TEXT,
    description    TEXT,
    published_at   TEXT,
    duration_s     INTEGER,
    embeddable     INTEGER,
    blocked_here   INTEGER,
    live           TEXT,
    views          INTEGER,
    thumbnail      TEXT,
    format         TEXT,            -- nachricht | kurzbeitrag | reportage | doku | ausgeschlossen-Formate
    topics         TEXT,            -- JSON-Liste von Interessen-IDs (regelbasiert erkannt)
    status         TEXT NOT NULL,   -- neu | geeignet | ausgeschlossen
    exclude_reason TEXT,
    source         TEXT,
    first_seen     TEXT NOT NULL,
    last_checked   TEXT
);
CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_id);

CREATE TABLE IF NOT EXISTS channels (
    channel_id   TEXT PRIMARY KEY,
    title        TEXT,
    status       TEXT NOT NULL,     -- entdeckt | probe | pool | ausgeschlossen
    hits         INTEGER NOT NULL DEFAULT 0,  -- Treffer mit erkanntem Interesse
    first_seen   TEXT NOT NULL,
    last_feed_at TEXT,
    status_by    TEXT               -- auto | nutzer
);

CREATE TABLE IF NOT EXISTS interests (
    id          TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    keywords    TEXT NOT NULL,      -- JSON-Liste
    queries     TEXT NOT NULL,      -- JSON-Liste
    base_weight REAL NOT NULL DEFAULT 1.0,
    current     INTEGER NOT NULL DEFAULT 0,  -- aktualitätsgetrieben (Nachrichten)
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    session_id  TEXT,
    video_id    TEXT,
    type        TEXT NOT NULL,
    position    REAL,
    duration    REAL,
    payload     TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_video ON events(video_id);

CREATE TABLE IF NOT EXISTS quota_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    quota_day TEXT NOT NULL,
    endpoint  TEXT NOT NULL,
    units     INTEGER NOT NULL,
    ok        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS search_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    path        TEXT NOT NULL,      -- interesse | aktuell
    interest_id TEXT,
    query       TEXT NOT NULL,
    results     INTEGER,
    new_videos  INTEGER,
    error       TEXT
);

-- Vollständige Programmgeschichte: verworfene Planungen bleiben nachvollziehbar
CREATE TABLE IF NOT EXISTS program_schedule (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id    TEXT NOT NULL,
    kind        TEXT NOT NULL,      -- regulaer | entdeckung | nachrichten
    reason      TEXT,
    status      TEXT NOT NULL,      -- geplant | laeuft | gesendet | uebersprungen | ausgefallen | unterbrochen | verworfen
                                    -- | geparkt (Sender läuft linear im Hintergrund) | verpasst (lief, während anderswo geschaut)
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    ended_at    TEXT,
    watched_s   REAL
);
CREATE INDEX IF NOT EXISTS idx_sched_status ON program_schedule(status);

CREATE VIEW IF NOT EXISTS broadcast_history AS
    SELECT * FROM program_schedule WHERE started_at IS NOT NULL;

-- Notizzettel: Favoriten (Kanäle, Serien, Filme, Genres, Stichwörter)
CREATE TABLE IF NOT EXISTS favorites (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,      -- kanal | serie | film | genre | stichwort
    text        TEXT NOT NULL,
    channel_id  TEXT,               -- bei Kanälen: aufgelöste Kanal-ID
    note        TEXT,               -- Statusmeldung der Auflösung
    position    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    UNIQUE(kind, text)
);

-- Regieanweisungen der Ebene B (gelten bis zu einem Zeitpunkt)
CREATE TABLE IF NOT EXISTS watch_history (      -- eingefügter eigener YouTube-Verlauf
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    channel_title TEXT NOT NULL,
    duration_s    INTEGER,
    video_id      TEXT,
    times         INTEGER NOT NULL DEFAULT 1,
    imported_at   TEXT NOT NULL,
    UNIQUE (title, channel_title)
);

CREATE TABLE IF NOT EXISTS history_channels (   -- Kanalnamen aus dem Verlauf → YouTube-Kanal
    title       TEXT PRIMARY KEY,
    channel_id  TEXT,
    note        TEXT,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS video_analysis (     -- Einschätzungen des Modells, getrennt von den Metadaten
    video_id   TEXT PRIMARY KEY,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    topics     TEXT,                -- JSON: Interessen-IDs
    machart    TEXT,
    clickbait  REAL,                -- 0 … 1 reißerisch
    depth      REAL,                -- 0 … 1 Tiefe
    summary    TEXT,
    confidence REAL
);

CREATE TABLE IF NOT EXISTS day_plan (
    day        TEXT NOT NULL,       -- Sendetag (beginnt um 4 Uhr)
    block      TEXT NOT NULL,       -- Block-ID aus sendeschema.json
    topic      TEXT,                -- Thema des Themenabends
    created_at TEXT NOT NULL,
    PRIMARY KEY (day, block)
);

CREATE TABLE IF NOT EXISTS directives (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    kind    TEXT NOT NULL,          -- block_topic | block_channel
    target  TEXT NOT NULL,
    label   TEXT,
    until   TEXT NOT NULL,
    active  INTEGER NOT NULL DEFAULT 1
);
"""

MIGRATIONS = [
    # (Tabelle, Spalte, Definition) – werden bei Bedarf per ALTER TABLE ergänzt
    ("channels", "kind", "TEXT"),            # oeffentlich | verlag | unabhaengig | kommentar | erklaer | NULL
    ("channels", "kind_by", "TEXT"),         # auto | nutzer
    ("videos", "duplicate_of", "TEXT"),
    ("videos", "lang", "TEXT"),
    ("interests", "related", "TEXT"),        # JSON-Liste: Umfeld-Suchbegriffe (Brücken zu Nachbarthemen)
    ("interests", "herkunft", "TEXT"),       # auto = aus dem Sehverhalten entstanden (tv/themenwuchs.py)
    ("search_runs", "new_channels", "INTEGER"),
    ("search_runs", "units", "INTEGER"),
    ("program_schedule", "start_s", "REAL"),     # Fortsetzung: Startposition in Sekunden
    ("program_schedule", "sender", "TEXT"),      # Sender, auf dem die Sendung geplant wurde (NULL = haupt)
    ("program_schedule", "block", "TEXT"),       # Sendeplatz aus dem Sendeschema
    ("watch_history", "watched_at", "TEXT"),     # Sehzeitpunkt (nur aus Takeout-Export bekannt)
    ("program_schedule", "ansage", "TEXT"),      # Ansagetext (Modell); leer = Vorlage
    ("program_schedule", "virt_ab", "TEXT"),     # geparkter Sender: wann diese Sendung linear beginnt (Weltzeit)
    ("program_schedule", "halt_s", "REAL"),      # geparkter Sender: Stelle beim Wegschalten (Taste LINEAR aus)
    ("program_schedule", "laenge_s", "REAL"),    # Lückenfüller (90er-Werbung): nur so lange ab start_s, dann Abbruch
]

_lock = threading.RLock()
SENDER_INTERESSEN = [
    {"id": "musik", "label": "Musik & Konzerte", "base_weight": 0.3,
     "keywords": ["konzert", "live konzert", "ganzes konzert", "full concert", "musikvideo", "official music video",
                  "offizielles musikvideo", "unplugged", "live session", "tiny desk", "rockpalast", "live at", "live in concert",
                  "orchester", "philharmonie", "liveauftritt", "live-auftritt"],
     "queries": ["ganzes Konzert live", "Rockpalast Konzert", "Unplugged Konzert", "Live Session Band",
                 "Tiny Desk Concert", "Philharmonie Konzert ganz"],
     "related": ["Musikdoku Band Geschichte", "Musikgeschichte Doku"]},
    # Musik-Sender: Musikclips (Suchbegriffe nach deinem Geschmack ergänzt tv/musik.py)
    {"id": "musikclips", "label": "Musikclips", "base_weight": 0.2,
     "keywords": ["official video", "official music video", "offizielles video", "offizielles musikvideo", "musikvideo",
                  "music video", "videoclip"],
     "queries": ["Official Music Video", "Offizielles Musikvideo", "Musikvideo deutsch"],
     "related": []},
]
_initialized = False


def db_path():
    return data_dir() / "tv.db"


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def tx():
    """Schreibende Transaktion (serialisiert über ein Prozess-Lock)."""
    with _lock:
        conn = connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def rows(sql: str, params=()) -> list[dict]:
    conn = connect()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def one(sql: str, params=()):
    r = rows(sql, params)
    return r[0] if r else None


def now() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


SICHERUNG_ABSTAND_MIN = 60          # stündlich (nur wenn sich seit der letzten Sicherung etwas geändert hat)
SICHERUNGEN_STUENDLICH = 24         # die letzten 24 Sicherungen bleiben immer
SICHERUNGEN_TAEGLICH = 30           # dazu je Tag die letzte – für 30 Tage


def sicherungen_ordner():
    return data_dir() / "sicherungen"


def _aufraeumen(ordner) -> None:
    """Behält die letzten SICHERUNGEN_STUENDLICH Dateien und je Tag die jüngste der letzten SICHERUNGEN_TAEGLICH Tage."""
    dateien = sorted(ordner.glob("tv-*.db"), reverse=True)          # Name tv-JJJJMMTT-HHMMSS.db → neueste zuerst
    behalten = set(dateien[:SICHERUNGEN_STUENDLICH])
    tage = []
    for f in dateien:
        tag = f.name[3:11]
        if tag not in tage:
            tage.append(tag)
            if len(tage) <= SICHERUNGEN_TAEGLICH:
                behalten.add(f)
    for f in dateien:
        if f not in behalten:
            f.unlink(missing_ok=True)
    for f in ordner.glob("tv-*.tmp"):                               # Reste abgebrochener Sicherungen
        f.unlink(missing_ok=True)


def _geaendert_seit_letzter(ordner) -> bool:
    letzte = max(ordner.glob("tv-*.db"), default=None, key=lambda f: f.stat().st_mtime)
    if letzte is None:
        return True
    stand = letzte.stat().st_mtime
    for f in (db_path(), db_path().with_name("tv.db-wal")):
        if f.exists() and f.stat().st_mtime > stand:
            return True
    return False


def sichern(nur_wenn_geaendert: bool = False) -> str | None:
    """Kopie der Datenbank nach <Datenordner>/sicherungen (SQLite-Backup-API, auch im laufenden Betrieb sicher).

    Vor dem Sichern wird die Datenbank geprüft: Eine beschädigte wird nicht gesichert,
    damit sie keine gute Sicherung verdrängt. Jede Sicherung wird nach dem Schreiben selbst geprüft.
    """
    if not db_path().exists():
        return None
    ordner = sicherungen_ordner()
    ordner.mkdir(exist_ok=True)
    if nur_wenn_geaendert and not _geaendert_seit_letzter(ordner):
        return None
    quelle = sqlite3.connect(db_path(), timeout=15)
    try:
        try:
            ok = quelle.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.DatabaseError as e:
            ok = str(e)
        if ok != "ok":
            print(f"WARNUNG: Datenbank beschädigt ({ok}) – keine Sicherung angelegt, ältere bleiben erhalten.")
            return None
        ziel = ordner / f"tv-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
        tmp = ziel.with_suffix(".tmp")
        dst = sqlite3.connect(tmp)
        try:
            quelle.backup(dst)
            pruef = dst.execute("PRAGMA quick_check").fetchone()[0]
        except Exception:
            dst.close()
            tmp.unlink(missing_ok=True)
            raise
        finally:
            dst.close()
    finally:
        quelle.close()
    if pruef != "ok":
        tmp.unlink(missing_ok=True)
        print(f"WARNUNG: Sicherung fehlerhaft ({pruef}) – verworfen.")
        return None
    tmp.replace(ziel)
    _aufraeumen(ordner)
    return str(ziel)


def sicherung_dauerlauf() -> None:
    import time
    while True:
        time.sleep(SICHERUNG_ABSTAND_MIN * 60)
        try:
            sichern(nur_wenn_geaendert=True)
        except Exception as e:
            print(f"Sicherung: {type(e).__name__}: {e}")

def init() -> None:
    global _initialized
    if _initialized:
        return
    with tx() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        for table, col, decl in MIGRATIONS:
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_duration ON videos(duration_s)")
        # Sendeverwaltung (eigenes Kernsystem); fehlt das Modul, läuft der Sender wie bisher
        try:
            from . import sendeverwaltung
        except ImportError:
            sendeverwaltung = None
        if sendeverwaltung is not None:
            sendeverwaltung.init(conn, now_iso())
        from . import eilmeldung, freunde, gespeichert, letztes, sendeplaetze, serien, umwidmung, videothek
        eilmeldung.init(conn)
        umwidmung.init(conn)
        videothek.init(conn)
        gespeichert.init(conn)
        letztes.init(conn)
        serien.init(conn)
        freunde.init(conn)
        sendeplaetze.init(conn)
        seed = json.loads(SEED_INTERESTS.read_text(encoding="utf-8-sig")) if SEED_INTERESTS.exists() else []
        if conn.execute("SELECT COUNT(*) FROM interests").fetchone()[0] == 0:
            for it in seed:
                conn.execute(
                    "INSERT INTO interests (id, label, keywords, queries, related, base_weight, current, active, created_at) "
                    "VALUES (?,?,?,?,?,?,?,1,?)",
                    (it["id"], it["label"], json.dumps(it["keywords"], ensure_ascii=False),
                     json.dumps(it["queries"], ensure_ascii=False), json.dumps(it.get("related", []), ensure_ascii=False),
                     it.get("base_weight", 1.0), int(it.get("current", False)), now_iso()),
                )
        # Themen, die ein Sender braucht (Musiksender) – mit geringem Gewicht, damit das Hauptprogramm kaum wandert
        for it in SENDER_INTERESSEN:
            conn.execute(
                "INSERT OR IGNORE INTO interests (id, label, keywords, queries, related, base_weight, current, active, "
                "created_at) VALUES (?,?,?,?,?,?,0,1,?)",
                (it["id"], it["label"], json.dumps(it["keywords"], ensure_ascii=False),
                 json.dumps(it["queries"], ensure_ascii=False), json.dumps(it["related"], ensure_ascii=False),
                 it["base_weight"], now_iso()))
        # Senderthemen aus dem Themenkatalog (True Crime, Comedy, Podcast, Musik-Talente)
        from . import themenkatalog
        themenkatalog.init(conn)
        # Umfeld-Begriffe für bereits vorhandene Startinteressen nachtragen
        for it in seed:
            conn.execute("UPDATE interests SET related=? WHERE id=? AND (related IS NULL OR related='')",
                         (json.dumps(it.get("related", []), ensure_ascii=False), it["id"]))
    _initialized = True

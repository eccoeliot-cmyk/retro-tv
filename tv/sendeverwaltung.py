"""Sendeverwaltung – Schritt 1: Datenmodell.

Eigenständiges Kernsystem für Sendesteuerung, Sendearchiv, Zeitverwaltung, Nachholredaktion
und Programmabgleich (Plan: PLAN_SENDEVERWALTUNG.md). Reiner Programmcode, kein Sprachmodell.

Die Rolle «sendungen» (geplante Ausstrahlungen) übernimmt die vorhandene Tabelle
`program_schedule` der Programmredaktion – es gibt keine zweite Plantabelle. Die neuen
Tabellen verweisen über `sendung_id` auf `program_schedule.id`.

Unveränderlich (nur anhängen, Trigger verbieten UPDATE und DELETE):
`sendungsereignisse`, `sendearchiv`, `redaktionsentscheidungen`.

Entscheidungen des Nutzers (2026-12-02): eine gemeinsame persönliche Programmzeit für alle
Sender (Zeile «gesamt»), Hintergrunddienst nur solange der Server läuft, Startwerte unten.
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 1

# Startwerte (vom Nutzer bestätigt 2026-12-02)
VERSATZ_MAX_S = 3 * 3600        # längere Wiedergabepause gilt als Sendepause
HERZSCHLAG_LUECKE_S = 30        # so lange ohne Lebenszeichen = Browser zu
HERZSCHLAG_S = 5                # Takt der Fortschrittsmeldung des Players
ABGESCHLOSSEN_ANTEIL = 0.90     # ab diesem Anteil gilt ein Video als gesehen
ABGESCHLOSSEN_REST_S = 60       # oder wenn weniger als das übrig ist
ANGEFANGEN_MAX_S = 30           # darunter (und unter 5 %) nur «angefangen»
ANGEFANGEN_MAX_ANTEIL = 0.05
NACHHOL_MAX = 2                 # höchstens so viele Nachholsendungen je Rückkehr
PROGRAMMZEIT_GESAMT = "gesamt"  # gemeinsame Programmzeit aller Sender

SENDER_STANDARD = "haupt"

# Zustände (die Übergänge regelt Schritt 3, die Zustandsmaschine)
STEUER_ZUSTAENDE = ("aus", "bereit", "sendet", "wiedergabepause", "sendepause", "rueckkehr")
SEH_ZUSTAENDE = ("unbekannt", "angefangen", "teilweise_gesehen", "abgeschlossen")
NACHHOL_STAENDE = ("offen", "vorgeschlagen", "nachgeholt", "verworfen")
NACHHOL_GRUENDE = ("ueberholt", "nicht_mehr_verfuegbar", "schon_gesehen", "zu_alt", "kein_platz")
PAUSEN_ARTEN = ("sendepause", "wiedergabepause")
PAUSEN_AUSLOESER = ("nutzer", "herzschlag", "sendeschluss", "versatz", "ausschalten")
WIEDERGABE_ARTEN = ("live", "fortsetzung", "nachholung", "aktuell")
WIEDERGABE_AUSGAENGE = ("vollstaendig", "abgebrochen", "uebersprungen", "unterbrochen", "fehler")
ARCHIV_GESEHEN = ("ja", "teilweise", "nein")
BEREICHE = ("sendesteuerung", "sendearchiv", "zeitverwaltung", "nachholredaktion", "programmabgleich")

UNVERAENDERLICH = ("sendungsereignisse", "sendearchiv", "redaktionsentscheidungen")


def _liste(werte) -> str:
    return ",".join("'" + w + "'" for w in werte)


SCHEMA = f"""
-- Eine Zeile je tatsächlichem Abspielen (auch Fortsetzungen und Nachholungen)
CREATE TABLE IF NOT EXISTS wiedergaben (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sender      TEXT NOT NULL DEFAULT '{SENDER_STANDARD}',
    sendung_id  INTEGER REFERENCES program_schedule(id),
    video_id    TEXT NOT NULL,
    art         TEXT NOT NULL CHECK (art IN ({_liste(WIEDERGABE_ARTEN)})),
    beginn      TEXT NOT NULL,
    ende        TEXT,
    start_pos   REAL NOT NULL DEFAULT 0,
    end_pos     REAL,
    ausgang     TEXT CHECK (ausgang IS NULL OR ausgang IN ({_liste(WIEDERGABE_AUSGAENGE)}))
);
CREATE INDEX IF NOT EXISTS idx_wiedergaben_video ON wiedergaben(video_id);
CREATE INDEX IF NOT EXISTS idx_wiedergaben_offen ON wiedergaben(ende);

-- Persönliches Sehverzeichnis, senderübergreifend, je Video die jüngste Stelle
CREATE TABLE IF NOT EXISTS sehfortschritt (
    video_id        TEXT PRIMARY KEY,
    zustand         TEXT NOT NULL DEFAULT 'unbekannt' CHECK (zustand IN ({_liste(SEH_ZUSTAENDE)})),
    position        REAL NOT NULL DEFAULT 0,
    dauer           REAL,
    gesehen_s       REAL NOT NULL DEFAULT 0,
    wiederholungen  INTEGER NOT NULL DEFAULT 0,
    zuletzt         TEXT NOT NULL
);

-- Allgemeine Sendepause und individuelle Wiedergabepause
CREATE TABLE IF NOT EXISTS sendepausen (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sender      TEXT NOT NULL DEFAULT '{SENDER_STANDARD}',
    art         TEXT NOT NULL CHECK (art IN ({_liste(PAUSEN_ARTEN)})),
    beginn      TEXT NOT NULL,
    ende        TEXT,
    ausloeser   TEXT NOT NULL CHECK (ausloeser IN ({_liste(PAUSEN_AUSLOESER)})),
    sendung_id  INTEGER REFERENCES program_schedule(id),
    video_id    TEXT,
    position    REAL
);
CREATE INDEX IF NOT EXISTS idx_sendepausen_offen ON sendepausen(ende);

-- Persönliche Programmzeit: gemeinsam für alle Sender (Zeile «{PROGRAMMZEIT_GESAMT}»)
CREATE TABLE IF NOT EXISTS programmzeit (
    bereich      TEXT PRIMARY KEY,
    versatz_s    REAL NOT NULL DEFAULT 0 CHECK (versatz_s >= 0),
    zustand      TEXT NOT NULL DEFAULT 'aus' CHECK (zustand IN ({_liste(STEUER_ZUSTAENDE)})),
    stand_zeit   TEXT,
    zuletzt      TEXT NOT NULL
);

-- Was wann ausgestrahlt wurde (redaktionelle Zeit), auch wenn niemand zusah. Nur anhängen.
CREATE TABLE IF NOT EXISTS sendearchiv (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    sendung_id           INTEGER REFERENCES program_schedule(id),
    sender               TEXT NOT NULL DEFAULT '{SENDER_STANDARD}',
    video_id             TEXT NOT NULL,
    ausgestrahlt_beginn  TEXT NOT NULL,
    ausgestrahlt_ende    TEXT,
    gesehen              TEXT NOT NULL CHECK (gesehen IN ({_liste(ARCHIV_GESEHEN)})),
    erfasst              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sendearchiv_video ON sendearchiv(video_id);

-- Verpasste Sendungen und ihre Bewertung
CREATE TABLE IF NOT EXISTS nachholpool (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    sendung_id         INTEGER REFERENCES program_schedule(id),
    video_id           TEXT NOT NULL,
    pause_id           INTEGER REFERENCES sendepausen(id),
    verpasst_am        TEXT NOT NULL,
    wert               REAL,
    stand              TEXT NOT NULL DEFAULT 'offen' CHECK (stand IN ({_liste(NACHHOL_STAENDE)})),
    grund              TEXT CHECK (grund IS NULL OR grund IN ({_liste(NACHHOL_GRUENDE)})),
    regelversion       TEXT,
    geaendert          TEXT NOT NULL,
    CHECK (stand <> 'verworfen' OR grund IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_nachholpool_stand ON nachholpool(stand);

-- Jede Entscheidung der Redaktion mit Begründung und Regelversion. Nur anhängen.
-- Ein Hinweis des Sprachmodells steht nur in qwen_hinweis, nie in der Begründung.
CREATE TABLE IF NOT EXISTS redaktionsentscheidungen (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    zeit          TEXT NOT NULL,
    bereich       TEXT NOT NULL CHECK (bereich IN ({_liste(BEREICHE)})),
    art           TEXT NOT NULL,
    gegenstand    TEXT,
    entscheidung  TEXT NOT NULL,
    begruendung   TEXT NOT NULL,
    regelversion  TEXT NOT NULL,
    qwen_hinweis  TEXT
);

-- Unveränderliches Ereignisprotokoll der Sendeverwaltung (Zustandswechsel). Nur anhängen.
-- Die Rohereignisse des Players stehen weiter in `events` (Grundlage des Interessenmodells).
CREATE TABLE IF NOT EXISTS sendungsereignisse (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    zeit          TEXT NOT NULL,
    sender        TEXT NOT NULL DEFAULT '{SENDER_STANDARD}',
    art           TEXT NOT NULL,
    von_zustand   TEXT,
    nach_zustand  TEXT,
    sendung_id    INTEGER,
    video_id      TEXT,
    daten         TEXT
);
CREATE INDEX IF NOT EXISTS idx_sendungsereignisse_zeit ON sendungsereignisse(zeit);

CREATE TABLE IF NOT EXISTS sendeverwaltung_meta (
    schluessel  TEXT PRIMARY KEY,
    wert        TEXT NOT NULL
);
"""


def _trigger_sql(tabelle: str) -> str:
    return f"""
CREATE TRIGGER IF NOT EXISTS {tabelle}_kein_update BEFORE UPDATE ON {tabelle}
BEGIN SELECT RAISE(ABORT, '{tabelle} ist unveraenderlich (nur anhaengen)'); END;
CREATE TRIGGER IF NOT EXISTS {tabelle}_kein_delete BEFORE DELETE ON {tabelle}
BEGIN SELECT RAISE(ABORT, '{tabelle} ist unveraenderlich (nur anhaengen)'); END;
"""


def init(conn: sqlite3.Connection, zeit: str) -> None:
    """Tabellen, Trigger und die gemeinsame Programmzeit anlegen (idempotent)."""
    conn.executescript(SCHEMA)
    for tabelle in UNVERAENDERLICH:
        conn.executescript(_trigger_sql(tabelle))
    conn.execute(
        "INSERT OR IGNORE INTO programmzeit (bereich, versatz_s, zustand, stand_zeit, zuletzt) "
        "VALUES (?, 0, 'aus', NULL, ?)", (PROGRAMMZEIT_GESAMT, zeit))
    alt = conn.execute("SELECT wert FROM sendeverwaltung_meta WHERE schluessel='schema_version'").fetchone()
    if alt is None:
        conn.execute("INSERT INTO sendeverwaltung_meta (schluessel, wert) VALUES ('schema_version', ?)",
                     (str(SCHEMA_VERSION),))
        conn.execute(
            "INSERT INTO sendungsereignisse (zeit, sender, art, daten) VALUES (?, ?, 'schema_angelegt', ?)",
            (zeit, SENDER_STANDARD, f'{{"version": {SCHEMA_VERSION}}}'))

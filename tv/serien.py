"""Serien: Folgen im Archiv erkennen (Staffel/Folge im Titel), zu Serien bündeln, je Sender eine Serie
täglich zur festen Zeit Folge für Folge zeigen – und jede Staffel als VHS-Kassette ins Regal stellen.

Eine Folge ist mindestens 25 Minuten lang (kürzer = Ausschnitt) und höchstens 100 Minuten. Eine Serie braucht
mindestens drei verschiedene Folgen.

Woher die Serien kommen: Die deutsche Wikipedia listet Fernsehserien nach Jahrzehnten („Fernsehserie der
1980er Jahre“ …) mit Genre-Kategorien (Kriminal-Fernsehserie, Sitcom …). Daraus entsteht eine Vorschlagsliste,
nach Bekanntheit geordnet (Artikellänge). Auf YouTube wird dann gezielt „<Serie> ganze Folge deutsch“ gesucht –
sparsam, höchstens acht Suchen am Tag – und nach weiteren Folgen der Serien, die gerade laufen.
"""
from __future__ import annotations

import json
import random
import re
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import db, sehverzeichnis

FOLGE_MIN_S = 20 * 60            # kürzer: Ausschnitt, Trailer, Clip (Sitcoms wie Sledge Hammer haben ~23 Min.)
FOLGE_MAX_S = 100 * 60
SERIE_MIN_FOLGEN = 3
STAFFEL_MAX_S = 24 * 3600        # Staffel-Video: eine ganze Staffel in einem Video (länger als FOLGE_MAX_S)
KASSETTE_MIN_FOLGEN = 5          # kleinere Staffeln (Bruchstücke) kommen nicht als Kassette ins Regal
# Videothek-Regal: nur Spielserien – keine Shows, Dokus, Reportagen (auf den Sendern laufen sie trotzdem weiter)
KEINE_SPIELSERIE = re.compile(
    r"(?i)\bshow\b|stand.?up|\broast|wrestling|robot wars|wipeout|takeshi|silent library|funny videos|prank|\bquiz|"
    r"\btalk|interview|magazin|crimetime|podcast|let.?s play|compilation|\blive\b|\bdoku|dokumentation|reportage|"
    r"reisebericht|terra x")
DOKU_TITEL = re.compile(r"(?i)\bdoku|dokumentation|reportage|reisebericht")
SUCHE_ABSTAND_H = 1
SUCHE_ABSTAND_LEER_MIN = 15      # brachte die letzte Suche nichts, kommt die nächste Serie schon bald dran
SUCHEN_PRO_TAG = 20              # 2000 Einheiten
SUCHE_KONTINGENT_MAX = 8000      # keine Seriensuche mehr, wenn das Tageskontingent schon so weit verbraucht ist
KANAL_SEITEN_PRO_TAKT = 4        # Upload-Listen: 1 Einheit je 50 Videos (+1 für die Details)
KANAL_SEITEN_MAX = 40            # höchstens 2000 Uploads je Kanal durchsehen
KANAL_EINHEITEN_PRO_TAG = 600
DEUTSCH_BONUS = 3.0              # deutsche Produktionen sind auf deutschem YouTube viel öfter vollständig
# Ältere Serien stehen oft komplett auf YouTube (Kultserien-Kanäle, Sender-Archive), neue Streaming- und
# US-Serien fast nie (Suchen nach „Barry“, „Grey's Anatomy“, „Umbrella Academy“ brachten nichts)
JAHRZEHNT_FAKTOR = {1960: 3.0, 1970: 3.0, 1980: 2.5, 1990: 1.5, 2000: 0.6, 2010: 0.3}
KANAL_REGEL = 2                  # 2: im Kanal auch weitere Serien mit mindestens SERIE_MIN_FOLGEN Folgen
OHNE_SUCHE = {"Seifenoper", "Zeichentrickserie"}   # tägliche Soaps und Trickserien: selten ganze, lange Folgen
JAHRZEHNTE = (1960, 1970, 1980, 1990, 2000, 2010)
AKTUELL_UNBEKANNT = 1990         # „aktuell_zuerst“: Serie ohne Wikipedia-Jahrzehnt zählt wie eine aus den 90ern
VORSCHLAG_NEU_TAGE = 30          # Wikipedia-Listen monatlich auffrischen
WIKI_KATEGORIEN = ("Kriminal-Fernsehserie", "Sitcom", "Comedy-Fernsehserie", "Actionfernsehserie",
                   "Familienfernsehserie", "Science-Fiction-Fernsehserie", "Abenteuer-Fernsehserie", "Mystery-Fernsehserie",
                   "Dokumentarreihe", "Zeichentrickserie", "Seifenoper", "Westernfernsehserie",
                   "Fernsehserie (Deutschland)", "Fernsehserie (Vereinigte Staaten)")
SUCH_RUHE_TAGE = 7               # derselbe Suchbegriff ruht eine Woche
PLAYLISTS_PRO_SUCHE = 3          # Playlist-Suche: so viele passende Playlists lesen …
PLAYLIST_SEITEN_MAX = 6          # … je höchstens 300 Videos (1 Einheit je 50, dazu die Details)
KATALOG_ABSTAND_S = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS serien_folgen (
    video_id    TEXT PRIMARY KEY,
    schluessel  TEXT NOT NULL,          -- Serienname vereinfacht (klein, ohne Akzente und Satzzeichen)
    name        TEXT NOT NULL,          -- Serienname wie im Titel
    staffel     INTEGER NOT NULL DEFAULT 1,
    folge       INTEGER NOT NULL,
    sender      TEXT,                   -- für diesen Sender gesucht (sonst nach Thema/Format zugeordnet)
    aufgenommen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_serien_folgen_schluessel ON serien_folgen(schluessel);
CREATE TABLE IF NOT EXISTS serien_staffelvideos (  -- ganze Staffel in einem Video: eine Kassette, läuft am Stück
    video_id    TEXT PRIMARY KEY,
    schluessel  TEXT NOT NULL,
    name        TEXT NOT NULL,
    staffel     INTEGER NOT NULL DEFAULT 1,
    aufgenommen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS serien_stand (       -- welche Serie ein Sender gerade zeigt und welche Folge zuletzt lief
    sender      TEXT PRIMARY KEY,
    schluessel  TEXT NOT NULL,
    name        TEXT NOT NULL,
    staffel     INTEGER NOT NULL,
    folge       INTEGER NOT NULL,
    seit        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS serien_wunsch (      -- im Regal angefangen: läuft auf diesem Sender weiter, auch wenn
    schluessel  TEXT PRIMARY KEY,               -- sie dort sonst nicht hinpassen würde (gezielt für einen anderen gesucht)
    sender      TEXT NOT NULL,
    ts          TEXT NOT NULL,
    zeit        TEXT,                           -- tägliche Uhrzeit (Ortszeit HH:MM) – ungefähr, wann sie angefangen wurde
    vid         TEXT,                           -- zuletzt zu dieser Zeit eingeplante Folge …
    vid_ts      TEXT,                           -- … und ihr Termin (UTC); 12 Stunden später: Wiederholung woanders
    wdh_vid     TEXT                            -- zuletzt als Wiederholung eingeplante Folge
);
CREATE TABLE IF NOT EXISTS serien_fertig (      -- zu Ende gezeigt: kommt auf diesem Sender nicht wieder
    sender      TEXT NOT NULL,
    schluessel  TEXT NOT NULL,
    ts          TEXT NOT NULL,
    PRIMARY KEY (sender, schluessel)
);
CREATE TABLE IF NOT EXISTS serien_suchen (
    ts TEXT NOT NULL, sender TEXT, query TEXT NOT NULL, treffer INTEGER, neu INTEGER, fehler TEXT
);
CREATE TABLE IF NOT EXISTS serien_vorschlaege (  -- aus den Wikipedia-Listen „Fernsehserie der 19x0er Jahre“
    schluessel  TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    jahrzehnt   INTEGER,
    kategorien  TEXT,                   -- JSON: Genre-Kategorien der Wikipedia
    laenge      INTEGER,                -- Artikellänge als Maß für die Bekanntheit
    gesucht     TEXT,                   -- zuletzt auf YouTube gesucht
    neu         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS serien_kanaele (      -- Kanäle mit Serienfolgen: Upload-Liste nach weiteren Folgen durchsehen
    channel_id  TEXT PRIMARY KEY,
    schluessel  TEXT,                   -- die Serie, wegen der der Kanal auffiel
    name        TEXT,
    sender      TEXT,
    seite       TEXT,                   -- Kennung der nächsten Seite (NULL = von vorn bzw. fertig)
    seiten      INTEGER NOT NULL DEFAULT 0,
    neu         INTEGER NOT NULL DEFAULT 0,
    fertig      TEXT,                   -- ganz durchgesehen
    seit        TEXT NOT NULL,
    regel       INTEGER                 -- nach welcher Regel durchgesehen (KANAL_REGEL); ältere noch einmal
);
CREATE TABLE IF NOT EXISTS serien_listen (jahrzehnt INTEGER PRIMARY KEY, stand TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS serien_cover (       -- Kassetten-Cover je Staffel (TMDB, sonst Vorschaubild der 1. Folge)
    schluessel  TEXT NOT NULL,
    staffel     INTEGER NOT NULL,
    datei       TEXT,
    quelle      TEXT,
    stand       TEXT NOT NULL,
    PRIMARY KEY (schluessel, staffel)
);
"""


def init(conn) -> None:
    conn.executescript(SCHEMA)
    if "regel" not in {r[1] for r in conn.execute("PRAGMA table_info(serien_kanaele)").fetchall()}:
        conn.execute("ALTER TABLE serien_kanaele ADD COLUMN regel INTEGER")


# --------------------------------------------------------------------------- Titel lesen

_SE = re.compile(r"\bS\s?(\d{1,2})\s?[ .\-]?\s?E\s?(\d{1,3})\b", re.I)
_STAFFEL_FOLGE = re.compile(r"\b(?:staffel|season)\s*(\d{1,2})\W{0,4}(?:folge|episode|ep\.?)\s*(\d{1,3})\b", re.I)
_FOLGE = re.compile(r"\b(?:folge|episode|ep\.)\s*(\d{1,3})\b", re.I)
_TEIL = re.compile(r"\bteil\s*(\d{1,2})\b", re.I)
_STAFFEL = re.compile(r"\b(?:staffel|season)\s*(\d{1,2})\b", re.I)
# keine Serienfolgen: Gespräche, Ausschnitte, Zusammenschnitte, Spiele
NICHT_SERIE = re.compile(r"podcast|talkshow|creepypasta|ganzer film|spielfilm|\b(interview|talk|livestream|stream|reaction|reaktion|trailer|teaser|ausschnitt|"
                         r"clip|clips|highlights?|best of|compilation|zusammenschnitt|let'?s play|gameplay|"
                         r"walkthrough|hörspiel|hörbuch|asmr|tutorial)\b", re.I)
_FUELL = re.compile(r"\b(ganze|komplette|volle)\s+(folgen?|episoden?)\b|\b(in )?(hd|4k|full ?hd|deutsch|german|"
                    r"ganze folge|full episode|neu|neue|serie|tv[- ]serie|staffel\s*\d+|season\s*\d+)\b", re.I)


_STAFFEL_KOMPLETT = re.compile(
    r"\b(?:komplette|ganze|gesamte|volle)\s+(?:staffel|season|serie)\b|\b(?:staffel|season)\s*\d{1,2}\s*(?:komplett|complete|"
    r"am stück|in voller länge)\b|\balle\s+folgen\b|\b(?:folgen?|episoden?)\s*\d{1,3}\s*(?:-|–|bis)\s*\d{1,3}\b|\bmarathon\b", re.I)
_STAFFEL_FUELL = re.compile(r"\b(?:(?:die|der|das)\s+)?(?:komplette|ganze|gesamte|volle)\s+(?:staffel|season|serie)\b|\bkomplett\b|\bcomplete\b|"
                            r"\bam stück\b|\bin voller länge\b|\balle\s+folgen\b|\bmarathon\b|"
                            r"\b(?:folgen?|episoden?)\s*\d{1,3}\s*(?:-|–|bis)\s*\d{1,3}\b", re.I)


def staffel_lesen(titel: str) -> tuple[str, int] | None:
    """(Serienname, Staffel), wenn der Titel eine ganze Staffel in einem Video ankündigt („Staffel 1 komplett“,
    „alle Folgen“, „Folge 1–13“, „Marathon“) – die Länge prüft der Aufrufer."""
    t = titel or ""
    if not _STAFFEL_KOMPLETT.search(t) or NICHT_SERIE.search(t):
        return None
    from .videothek import FILM_UNVOLLSTAENDIG, OHNE_DEUTSCHEN_TON
    low = t.lower()
    if OHNE_DEUTSCHEN_TON.search(low) or FILM_UNVOLLSTAENDIG.search(low):
        return None
    teile = [s for s in re.split(r"\s*[|｜•·]\s*", t) if s.strip()]
    for i, seg in enumerate(teile):
        m = _STAFFEL_KOMPLETT.search(seg) or _STAFFEL.search(seg)
        if not m:
            continue
        st = _STAFFEL.search(t)
        staffel = int(st.group(1)) if st else 1
        st_hier = _STAFFEL.search(seg)
        vorn = seg[:min(m.start(), st_hier.start() if st_hier else m.start())]
        vorn = re.sub(r"(?i)\b(?:die|der|das)\s*$", "", vorn.rstrip())   # „… - die komplette Serie“
        name = _name_aufraeumen(_STAFFEL_FUELL.sub(" ", vorn))
        if len(name) < 3:                             # „Komplette Serie: Pumuckl“ – der Name steht dahinter
            name = _name_aufraeumen(_STAFFEL_FUELL.sub(" ", seg[m.end():]))
        if len(name) < 3 and i > 0:
            name = _name_aufraeumen(_STAFFEL_FUELL.sub(" ", teile[i - 1]))
        if len(name) < 3 and i + 1 < len(teile):
            name = _name_aufraeumen(_STAFFEL_FUELL.sub(" ", teile[i + 1]))
        if len(name) < 3 or not schluessel(name) or staffel < 1:
            return None
        return name, staffel
    return None


def schluessel(name: str) -> str:
    from .videothek import _such_norm
    return _such_norm(name)


def _name_aufraeumen(t: str) -> str:
    t = re.sub(r"[\[(][^\])]*[\])]", " ", t)          # (2007), [FAN], (Doku) …
    t = _FUELL.sub(" ", t)
    t = re.sub(r"#\d+", " ", t)
    t = re.sub(r"^\s*(deutsche\s+)?(doku|dokumentation|reportage)\s*:\s*", "", t, flags=re.I)   # „Deutsche Doku: …“
    return re.sub(r"\s+", " ", t).strip(" -–—:,.;!/\"'„“")


def folge_lesen(titel: str) -> tuple[str, int, int] | None:
    """(Serienname, Staffel, Folge) aus einem Videotitel – oder None, wenn es keine erkennbare Serienfolge ist."""
    t = titel or ""
    if NICHT_SERIE.search(t):
        return None
    from .videothek import FILM_UNVOLLSTAENDIG, OHNE_DEUTSCHEN_TON
    low = t.lower()
    if OHNE_DEUTSCHEN_TON.search(low) or FILM_UNVOLLSTAENDIG.search(low):
        return None
    teile = [s for s in re.split(r"\s*[|｜•·]\s*", t) if s.strip()]
    for i, seg in enumerate(teile):
        m = _STAFFEL_FOLGE.search(seg) or _SE.search(seg)
        if m:
            staffel, folge = int(m.group(1)), int(m.group(2))
        else:
            m = _FOLGE.search(seg) or _TEIL.search(seg)
            if not m:
                continue
            st = _STAFFEL.search(seg)
            staffel, folge = (int(st.group(1)) if st else 1), int(m.group(1))
        vorn = seg[:m.start()]
        st = _STAFFEL.search(vorn)
        if st:
            vorn = vorn[:st.start()]
        name = _name_aufraeumen(vorn)
        if len(name) < 3:                                  # „Folge 7 – Abgrund“: Name steht im Abschnitt davor
            name = _name_aufraeumen(teile[i - 1]) if i > 0 else ""
        if len(name) < 3 and i + 1 < len(teile) and not _FOLGE.search(teile[i + 1]):
            name = _name_aufraeumen(teile[i + 1])
        if len(name) < 3 or not schluessel(name) or folge < 1 or staffel < 1:
            return None
        return name, staffel, folge
    return None


# --------------------------------------------------------------------------- Katalog

_katalog = {"zeit": 0.0}


def katalog_auffrischen(erzwingen: bool = False) -> int:
    """Neue Folgen aus dem Archiv übernehmen (Titel lesen, Länge prüfen). Gibt die Zahl neuer Folgen zurück."""
    if not erzwingen and time.time() - _katalog["zeit"] < KATALOG_ABSTAND_S:
        return 0
    _katalog["zeit"] = time.time()
    bekannt = {r["video_id"] for r in db.rows("SELECT video_id FROM serien_folgen UNION SELECT video_id FROM serien_staffelvideos")}
    neu = 0
    with db.tx() as conn:
        for v in conn.execute(
                "SELECT video_id, title FROM videos WHERE status IN ('geeignet','videothek','serie') AND embeddable=1 "
                "AND blocked_here=0 AND duration_s BETWEEN ? AND ?", (FOLGE_MIN_S, FOLGE_MAX_S)).fetchall():
            if v["video_id"] in bekannt:
                continue
            f = folge_lesen(v["title"])
            if not f:
                continue
            conn.execute("INSERT OR IGNORE INTO serien_folgen (video_id, schluessel, name, staffel, folge, aufgenommen) "
                         "VALUES (?,?,?,?,?,?)", (v["video_id"], schluessel(f[0]), f[0], f[1], f[2], db.now_iso()))
            neu += 1
        schon = {r[0] for r in conn.execute("SELECT video_id FROM serien_staffelvideos").fetchall()}
        for v in conn.execute(
                "SELECT video_id, title FROM videos WHERE status IN ('geeignet','videothek','serie') AND embeddable=1 "
                "AND blocked_here=0 AND duration_s > ? AND duration_s <= ?", (FOLGE_MAX_S, STAFFEL_MAX_S)).fetchall():
            if v["video_id"] in schon:
                continue
            s = staffel_lesen(v["title"])
            if s:
                _staffelvideo_merken(conn, v["video_id"], schluessel(s[0]), s[0], s[1])
                neu += 1
    return neu


def _staffelvideo_merken(conn, video_id: str, k: str, name: str, staffel: int) -> None:
    conn.execute("INSERT OR IGNORE INTO serien_staffelvideos (video_id, schluessel, name, staffel, aufgenommen) "
                 "VALUES (?,?,?,?,?)", (video_id, k, name, staffel, db.now_iso()))


def alle() -> dict[str, dict]:
    """Serien mit mindestens drei abspielbaren Folgen: {schluessel: {name, folgen: [...], sender: {...}, ...}}."""
    rows = db.rows(
        """SELECT f.video_id, f.schluessel, f.name, f.staffel, f.folge, f.sender, v.duration_s, v.topics, v.format,
                  v.thumbnail, v.channel_title, v.views, v.title
           FROM serien_folgen f JOIN videos v ON v.video_id=f.video_id
           WHERE v.embeddable=1 AND v.blocked_here=0 AND v.duration_s BETWEEN ? AND ?
             AND COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar')
             AND v.status IN ('geeignet','videothek','serie')
           ORDER BY f.schluessel, f.staffel, f.folge, v.views DESC""", (FOLGE_MIN_S, FOLGE_MAX_S))
    serien: dict[str, dict] = {}
    for r in rows:
        s = serien.setdefault(r["schluessel"], {"schluessel": r["schluessel"], "namen": Counter(), "folgen": [],
                                                "sender": set(), "themen": Counter(), "formate": Counter(), "_da": set(),
                                                "kanaele": set(), "doku_titel": 0})
        s["kanaele"].add(r["channel_title"] or "")
        if DOKU_TITEL.search(r["title"] or ""):
            s["doku_titel"] += 1
        s["namen"][r["name"]] += 1
        if r["sender"]:
            s["sender"].add(r["sender"])
        for t in json.loads(r["topics"] or "[]"):
            s["themen"][t] += 1
        s["formate"][r["format"] or ""] += 1
        if (r["staffel"], r["folge"]) in s["_da"]:
            continue                                         # dieselbe Folge noch einmal hochgeladen: meistgesehene bleibt
        s["_da"].add((r["staffel"], r["folge"]))
        s["folgen"].append({"video_id": r["video_id"], "staffel": r["staffel"], "folge": r["folge"],
                            "dauer_s": r["duration_s"], "bild": r["thumbnail"], "kanal": r["channel_title"]})
    vorschlaege = {r["schluessel"]: r for r in db.rows("SELECT schluessel, name, kategorien, jahrzehnt FROM serien_vorschlaege")}
    out = {}
    for k, s in serien.items():
        if len(s["folgen"]) < SERIE_MIN_FOLGEN:
            continue
        s["name"] = s.pop("namen").most_common(1)[0][0]
        s.pop("_da")
        vs = vorschlaege.get(k)
        s["kategorien"] = set(json.loads(vs["kategorien"] or "[]")) if vs else None
        s["jahrzehnt"] = vs["jahrzehnt"] if vs else None
        if vs:
            s["name"] = vs["name"]
        out[k] = s
    return out


def spielserie(s: dict) -> bool:
    """Gehört die Serie ins Videothek-Regal? Erzählte Serien und in der Wikipedia geführte Doku-Reihen –
    keine Shows, Spielshows, Stand-up, unbekannten Dokus oder Reportagen."""
    if s.get("kategorien"):                            # aus der Wikipedia bekannt: nur deren Kategorien zählen
        return not any("show" in k.lower() or "reality" in k.lower() for k in s["kategorien"])
    if KEINE_SPIELSERIE.search(" ".join([s.get("name") or "", *sorted(s.get("kanaele") or ())])):
        return False
    folgen = len(s.get("folgen") or ()) or 1
    return s.get("doku_titel", 0) * 2 < folgen          # meist Doku/Reportage im Titel (eine „Die Reportage“-Folge reicht nicht)


def passt(prof: dict, s: dict) -> bool:
    """Gehört die Serie auf diesen Sender? Gezielt gesuchte Serien nur dorthin, sonst nach Thema und Format."""
    if not prof.get("serie"):
        return False
    if s["sender"]:                                   # „serien#2“ = zweiter Serienplatz des Senders „serien“
        return prof["id"].split("#")[0] in {x.split("#")[0] for x in s["sender"]}
    cfg = prof["serie"] if isinstance(prof["serie"], dict) else {}
    if s.get("kategorien") is not None:                  # aus der Wikipedia bekannt: nach Genre-Kategorien
        return passt_kategorien(cfg, s["kategorien"])
    if cfg.get("kategorien") and not (prof.get("nur_themen") or prof.get("nur_formate")):
        return False                                      # Sender will bestimmte Genres, Serie ist unbekannt
    themen = set(s["themen"])
    if prof.get("nur_themen") and not themen & set(prof["nur_themen"]):
        return False
    if prof.get("ohne_themen") and themen & set(prof["ohne_themen"]):
        return False
    if prof.get("nur_formate"):
        haupt = s["formate"].most_common(1)[0][0]
        return haupt in prof["nur_formate"]
    return True


def passt_kategorien(cfg: dict, kategorien: set[str]) -> bool:
    if cfg.get("kategorien") and not kategorien & set(cfg["kategorien"]):
        return False
    return not (cfg.get("ohne_kategorien") and kategorien & set(cfg["ohne_kategorien"]))


def _leser(conn=None):
    """Lesen über die offene Verbindung der Planung (sieht deren noch nicht gespeicherte Einträge) oder neu."""
    if conn is None:
        return db.rows
    return lambda sql, params=(): [dict(r) for r in conn.execute(sql, params).fetchall()]


def _gelaufen(q=db.rows) -> set[str]:
    """Wirklich gesehen (nur Eingeplantes zählt nicht) oder gerade im Programm."""
    im_programm = {r["video_id"] for r in q("SELECT video_id FROM program_schedule WHERE status IN ('laeuft','geplant')")}
    return set(sehverzeichnis.gesehen(q)) | im_programm


def naechste_folge(prof: dict, conn=None) -> dict | None:
    """Die Folge, die dieser Sender als Nächstes zeigt: nach der zuletzt gezeigten weiter, am Ende der Serie
    die nächste passende Serie von vorn. Was schon gesehen wurde, kommt nicht wieder (verpasste Folgen
    schon – nur Eingeplantes zählt nicht als gesehen); erst wenn keine passende Serie mehr ungesehene Folgen hat, wird wiederholt (die am längsten beendete Serie von vorn).
    Ändert nichts – gemerkt wird erst mit folge_vergeben()."""
    if not prof.get("serie"):
        return None
    q = _leser(conn)
    gewuenscht = {r["schluessel"] for r in q("SELECT schluessel FROM serien_wunsch WHERE sender=?",
                                             (prof["id"].split("#")[0],))}
    serien = {k: s for k, s in alle().items() if passt(prof, s) or k in gewuenscht}
    if not serien:
        return None
    stand = next(iter(q("SELECT * FROM serien_stand WHERE sender=?", (prof["id"],))), None)
    gelaufen = _gelaufen(q)
    im_programm = {r["video_id"] for r in q("SELECT video_id FROM program_schedule WHERE status IN ('laeuft','geplant')")}
    woanders = {r["schluessel"] for r in q("SELECT schluessel FROM serien_stand WHERE sender!=?", (prof["id"],))}

    def danach(s: dict, staffel: int, folge: int, wiederholen: bool = False) -> dict | None:
        weg = im_programm if wiederholen else gelaufen
        return next((f for f in s["folgen"] if (f["staffel"], f["folge"]) > (staffel, folge)
                     and f["video_id"] not in weg), None)

    def ergebnis(s: dict, f: dict | None, wiederholung: bool = False) -> dict | None:
        return {**f, "schluessel": s["schluessel"], "name": s["name"], "wiederholung": wiederholung} if f else None

    # noch ungezeigte Folgen irgendwo? (sonst ist Wiederholung erlaubt)
    frei = [s for k, s in serien.items() if k not in woanders and danach(s, 0, 0)]
    if stand and stand["schluessel"] in serien:
        s = serien[stand["schluessel"]]
        f = danach(s, 0, 0)            # erste noch nicht gesehene Folge – auch eine verpasste von vorher
        if f:
            return ergebnis(s, f)
        if not frei:                                   # Wiederholung läuft: in der Reihenfolge weiter
            f = danach(s, stand["staffel"], stand["folge"], wiederholen=True)
            if f:
                return ergebnis(s, f, True)
    frei = [s for s in frei if not stand or s["schluessel"] != stand["schluessel"]]
    # gerade zurückgestellt (Taste PROGRAMM) oder eben beendet: möglichst eine andere Serie
    kuerzlich = {r["schluessel"] for r in q("SELECT schluessel FROM serien_fertig WHERE sender=? AND ts >= ?",
                                            (prof["id"], (db.now() - timedelta(hours=12)).isoformat(timespec="seconds")))}
    frei = [s for s in frei if s["schluessel"] not in kuerzlich] or frei
    if frei:
        # von vorn beginnen können (erste Folge da) und viele Folgen zuerst; „aktuell_zuerst“ (Seriensender):
        # jüngere Serien vor älteren (Jahrzehnt aus der Wikipedia, unbekannt zählt wie die 90er)
        aktuell = isinstance(prof["serie"], dict) and prof["serie"].get("aktuell_zuerst")
        frei.sort(key=lambda s: (-(s["folgen"][0]["staffel"] == 1 and s["folgen"][0]["folge"] <= 2),
                                 -(s.get("jahrzehnt") or AKTUELL_UNBEKANNT) if aktuell else 0, -len(s["folgen"])))
        s = random.choice(frei[:3])
        return ergebnis(s, danach(s, 0, 0))
    # alles lief schon: die am längsten beendete Serie wieder von vorn
    beendet = {r["schluessel"]: r["ts"] for r in q("SELECT schluessel, ts FROM serien_fertig WHERE sender=?", (prof["id"],))}
    kandidaten = [s for k, s in serien.items() if k not in woanders and (not stand or k != stand["schluessel"])]
    if not kandidaten and stand and stand["schluessel"] in serien:
        kandidaten = [serien[stand["schluessel"]]]
    kandidaten.sort(key=lambda s: beendet.get(s["schluessel"], ""))
    for s in kandidaten:
        f = danach(s, 0, 0, wiederholen=True)
        if f:
            return ergebnis(s, f, True)
    return None


def folge_vergeben(sender_id: str, f: dict, conn=None) -> None:
    """Die Folge ist eingeplant: der Sender macht beim nächsten Mal mit der Folge danach weiter."""
    if conn is None:
        with db.tx() as c:
            return folge_vergeben(sender_id, f, c)
    if True:
        alt = conn.execute("SELECT schluessel FROM serien_stand WHERE sender=?", (sender_id,)).fetchone()
        if alt and alt["schluessel"] != f["schluessel"]:
            conn.execute("INSERT OR REPLACE INTO serien_fertig (sender, schluessel, ts) VALUES (?,?,?)",
                         (sender_id, alt["schluessel"], db.now_iso()))
        conn.execute("INSERT INTO serien_stand (sender, schluessel, name, staffel, folge, seit) VALUES (?,?,?,?,?,?) "
                     "ON CONFLICT(sender) DO UPDATE SET schluessel=excluded.schluessel, name=excluded.name, "
                     "staffel=excluded.staffel, folge=excluded.folge, seit=excluded.seit",
                     (sender_id, f["schluessel"], f["name"], f["staffel"], f["folge"], db.now_iso()))


SERIEN_SENDER = "serien"


def aus_videothek(s: dict, erste: dict, conn) -> str | None:
    """Serie im Regal angefangen: Sie läuft auf dem Seriensender weiter – so kommt Abwechslung durch das, was man
    selbst wählt. Läuft sie schon irgendwo, bleibt alles, wie es ist. Sonst übernimmt sie einen freien Platz oder
    den, der am längsten nichts gesendet hat. Die verdrängte Serie gilt nicht als beendet: Sie kommt später an der
    Stelle wieder, an der sie war (Gesehenes kommt nicht wieder). Gibt den Sendernamen zurück oder None."""
    from . import sender as sd
    prof = sd.profil(SERIEN_SENDER)
    if prof["id"] != SERIEN_SENDER or not prof.get("serie"):
        return None                                   # kein Seriensender (z. B. umgewidmet)
    k = s["schluessel"]
    if conn.execute("SELECT 1 FROM serien_stand WHERE schluessel=?", (k,)).fetchone():
        return None                                   # läuft schon auf einem Sender
    cfg = prof["serie"] if isinstance(prof["serie"], dict) else {}
    plaetze = [f"{SERIEN_SENDER}#{i}" for i in range(int(cfg.get("parallel") or 4))]
    belegt = {r["sender"]: r for r in conn.execute(
        f"SELECT * FROM serien_stand WHERE sender IN ({','.join('?' * len(plaetze))})", plaetze).fetchall()}
    frei = [p for p in plaetze if p not in belegt]
    platz = frei[0] if frei else min(plaetze, key=lambda p: belegt[p]["seit"])
    alt = belegt.get(platz)
    if alt:                                           # schon vorgemerkte Folgen der verdrängten Serie fallen weg
        alte_folgen = [r["video_id"] for r in conn.execute("SELECT video_id FROM serien_folgen WHERE schluessel=?",
                                                           (alt["schluessel"],)).fetchall()]
        for i in range(0, len(alte_folgen), 500):
            teil = alte_folgen[i:i + 500]
            conn.execute(f"UPDATE program_schedule SET status='verworfen' WHERE sender=? AND kind='serie' "
                         f"AND status IN ('geplant','geparkt') AND video_id IN ({','.join('?' * len(teil))})",
                         [SERIEN_SENDER, *teil])
    conn.execute("INSERT OR REPLACE INTO serien_stand (sender, schluessel, name, staffel, folge, seit) VALUES (?,?,?,?,?,?)",
                 (platz, k, s["name"], erste["staffel"], max(0, erste["folge"] - 1), db.now_iso()))
    jetzt = db.now()
    zeit = _viertelstunde(jetzt)
    heute = datetime.combine(jetzt.astimezone().date(), _hhmm(zeit)).astimezone()
    # heute läuft sie schon aus dem Regal: die feste Zeit beginnt morgen; die Wiederholung (12 h später) gilt
    # schon für die eben angefangene Folge
    conn.execute("INSERT OR REPLACE INTO serien_wunsch (schluessel, sender, ts, zeit, vid, vid_ts, wdh_vid) "
                 "VALUES (?,?,?,?,?,?,NULL)", (k, SERIEN_SENDER, db.now_iso(), zeit, erste["video_id"], _utc(heute)))
    return prof.get("name") or SERIEN_SENDER


# --------------------------------------------------------------------------- Wunschserien zu festen Zeiten

WUNSCH_FENSTER = timedelta(minutes=45)  # „zu ähnlicher Zeit“: so weit davor darf sie eine schwache Sendung ersetzen
WUNSCH_WDH = timedelta(hours=12)        # Wiederholung woanders, falls die Folge noch nicht gesehen wurde
WUNSCH_SERIENSENDER_VOR = timedelta(minutes=15)   # auf dem Seriensender: ab so kurz vorher ist sie dran


def _hhmm(s: str):
    h, m = s.split(":")
    return datetime.min.replace(hour=int(h), minute=int(m)).time()


def _viertelstunde(dt: datetime) -> str:
    lt = dt.astimezone()
    m = (lt.hour * 60 + lt.minute + 7) // 15 * 15 % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def wdh_sender(s: dict) -> str | None:
    """Wo die Wiederholung läuft: ein anderer Sender mit Serienplatz, zu dem die Serie passt (Genre/Thema) –
    lieber einer mit eigenem Genre als das Hauptprogramm. Reine Film-/Seriensender nicht."""
    from . import sender as sd
    ohne_ziel = {**s, "sender": set()}
    passend = [p for p in sd.alle() if p.get("serie") and not p.get("nur") and p["id"] != SERIEN_SENDER
               and passt(p, ohne_ziel)]
    if not passend:
        return None
    gezielt = [p for p in passend if p["id"] in {x.split("#")[0] for x in s.get("sender") or ()}]
    eigen = [p for p in passend if isinstance(p["serie"], dict) and p["serie"].get("kategorien")]
    return (gezielt or eigen or passend)[0]["id"]


def wunsch_termin(prof: dict, ab: datetime, conn=None, vorschau: timedelta = timedelta(0)) -> dict | None:
    """Steht auf diesem Sender um `ab` eine Wunschserie an? Auf dem Seriensender täglich die nächste Folge zur
    gewohnten Zeit, auf dem passenden anderen Sender 12 Stunden danach dieselbe Folge noch einmal – aber nur,
    wenn sie noch nicht gesehen wurde. Liefert {art: 'wunsch'|'wdh', beginn, folge, stand_id} oder None.
    `vorschau`: auch Termine, die erst so viel später ins Zeitfenster kommen (damit davor nichts drüberläuft)."""
    q = _leser(conn)
    rows = q("SELECT * FROM serien_wunsch WHERE zeit IS NOT NULL")
    if not rows:
        return None
    ab = ab.astimezone()
    gelaufen = None
    for r in rows:
        if prof["id"] == SERIEN_SENDER and prof.get("nur") == "serien":
            for tag in (ab.date() - timedelta(days=1), ab.date(), ab.date() + timedelta(days=1)):
                beginn = datetime.combine(tag, _hhmm(r["zeit"])).astimezone()
                if not (beginn - WUNSCH_FENSTER - vorschau <= ab <= beginn + WUNSCH_FENSTER) or r["vid_ts"] == _utc(beginn):
                    continue
                if r["vid_ts"] and db.parse_ts(r["vid_ts"]) >= beginn:
                    continue
                stand = next(iter(q("SELECT sender FROM serien_stand WHERE schluessel=?", (r["schluessel"],))), None)
                if not stand or not stand["sender"].startswith(SERIEN_SENDER + "#"):
                    continue                          # inzwischen verdrängt: keine feste Zeit mehr
                f = naechste_folge({**prof, "id": stand["sender"]}, conn)
                if f and f["schluessel"] == r["schluessel"] and not f.get("wiederholung"):
                    return {"art": "wunsch", "beginn": beginn, "folge": f, "stand_id": stand["sender"]}
        elif r["vid"] and r["vid_ts"] and r["wdh_vid"] != r["vid"]:
            beginn = db.parse_ts(r["vid_ts"]) + WUNSCH_WDH
            if not (beginn - WUNSCH_FENSTER - vorschau <= ab <= beginn + WUNSCH_FENSTER):
                continue
            s = alle().get(r["schluessel"])
            if not s or wdh_sender(s) != prof["id"]:
                continue
            if gelaufen is None:
                gelaufen = _gelaufen(q)
            if r["vid"] in gelaufen:
                continue                              # schon gesehen (oder läuft gerade): keine Wiederholung
            f = next((x for x in s["folgen"] if x["video_id"] == r["vid"]), None)
            if f:
                return {"art": "wdh", "beginn": beginn, "stand_id": None,
                        "folge": {**f, "schluessel": s["schluessel"], "name": s["name"], "wiederholung": True}}
    return None


def wunsch_vergeben(t: dict, conn) -> None:
    """Termin aus wunsch_termin() ist eingeplant."""
    f = t["folge"]
    if t["art"] == "wunsch":
        folge_vergeben(t["stand_id"], f, conn)
        conn.execute("UPDATE serien_wunsch SET vid=?, vid_ts=? WHERE schluessel=?",
                     (f["video_id"], _utc(t["beginn"]), f["schluessel"]))
    else:
        conn.execute("UPDATE serien_wunsch SET wdh_vid=? WHERE schluessel=?", (f["video_id"], f["schluessel"]))


def titel(f: dict) -> str:
    return f"{f['name']} · Staffel {f['staffel']}, Folge {f['folge']}" + (" (Wiederholung)" if f.get("wiederholung") else "")


# --------------------------------------------------------------------------- Kassetten im Regal

def kassetten() -> list[dict]:
    """Jede Staffel (mindestens fünf Folgen) als eine VHS-Kassette – Folgen in Reihenfolge."""
    covers = {(r["schluessel"], r["staffel"]): r for r in db.rows("SELECT * FROM serien_cover WHERE datei IS NOT NULL")}
    out = []
    for k, s in alle().items():
        if not spielserie(s):
            continue                                  # Show/Doku: läuft auf den Sendern, steht aber nicht im Regal
        staffeln: dict[int, list[dict]] = {}
        for f in s["folgen"]:
            staffeln.setdefault(f["staffel"], []).append(f)
        for st, folgen in sorted(staffeln.items()):
            if len(folgen) < KASSETTE_MIN_FOLGEN:
                continue
            mehrere = len(staffeln) > 1 or st != 1
            out.append({"id": f"serie:{k}:{st}", "titel": s["name"] + (f" – Staffel {st}" if mehrere else ""),
                        "serie": s["name"], "staffel": st, "folgen": len(folgen),
                        "folgen_nr": [f["folge"] for f in folgen], "genre": "Serie", "jahr": None,
                        "cover": f"/api/videothek/cover?id=serie:{k}:{st}" if (k, st) in covers else None,
                        "bild": (folgen[0]["bild"] or "").replace("mqdefault", "hqdefault") or None})
    da = {(k["id"].split(":")[1], k["staffel"]) for k in out}
    for r in staffelvideos():
        if not spielserie({"name": r["name"], "kanaele": {r["channel_title"] or ""},
                           "doku_titel": int(bool(DOKU_TITEL.search(r["title"] or "")))}):
            continue
        if (r["schluessel"], r["staffel"]) in da:
            continue                                  # Folgen einzeln vorhanden: die Kassette mit Folgen genügt
        da.add((r["schluessel"], r["staffel"]))
        kid = f"serie:{r['schluessel']}:{r['staffel']}"
        out.append({"id": kid, "titel": f"{r['name']} – Staffel {r['staffel']}", "serie": r["name"],
                    "staffel": r["staffel"], "folgen": 0, "folgen_nr": [], "staffelvideo": True,
                    "dauer_s": r["duration_s"], "genre": "Serie", "jahr": None,
                    "cover": f"/api/videothek/cover?id={kid}" if (r["schluessel"], r["staffel"]) in covers else None,
                    "bild": (r["thumbnail"] or "").replace("mqdefault", "hqdefault") or None})
    return out


def staffelvideos() -> list[dict]:
    """Abspielbare Staffel-Videos, je Serie und Staffel das meistgesehene."""
    rows = db.rows(
        """SELECT s.video_id, s.schluessel, s.name, s.staffel, v.duration_s, v.thumbnail, v.channel_title, v.title
           FROM serien_staffelvideos s
           JOIN videos v ON v.video_id=s.video_id
           WHERE v.embeddable=1 AND v.blocked_here=0 AND v.duration_s > ? AND v.duration_s <= ?
             AND COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar')
             AND v.status IN ('geeignet','videothek','serie')
           ORDER BY s.schluessel, s.staffel, v.views DESC""", (FOLGE_MAX_S, STAFFEL_MAX_S))
    out, da = [], set()
    for r in rows:
        if (r["schluessel"], r["staffel"]) not in da:
            da.add((r["schluessel"], r["staffel"]))
            out.append(r)
    return out


def kassette_folgen(kassetten_id: str) -> tuple[dict, list[dict]]:
    """Folgen einer Kassette („serie:<schluessel>:<staffel>“) in Reihenfolge."""
    try:
        _, k, st = kassetten_id.split(":", 2)
        st = int(st)
    except ValueError:
        raise ValueError("Diese Kassette gibt es nicht.") from None
    s = alle().get(k)
    folgen = [f for f in (s or {}).get("folgen", []) if f["staffel"] == st]
    if not folgen:                                    # ganze Staffel in einem Video
        r = next((r for r in staffelvideos() if r["schluessel"] == k and r["staffel"] == st), None)
        if r:
            return ({"schluessel": k, "name": r["name"]},
                    [{"video_id": r["video_id"], "staffel": st, "folge": None, "dauer_s": r["duration_s"]}])
        raise ValueError("Diese Kassette gibt es nicht mehr.")
    return s, folgen


def cover_datei(kassetten_id: str):
    from .videothek import cover_ordner
    try:
        _, k, st = kassetten_id.split(":", 2)
        r = db.one("SELECT datei FROM serien_cover WHERE schluessel=? AND staffel=?", (k, int(st)))
    except ValueError:
        return None
    if not r or not r["datei"]:
        return None
    # nur ein schlichter Dateiname im Cover-Ordner; kein resolve(): unter Windows kann der Ordner umgeleitet sein
    # (App-Virtualisierung), dann zeigte resolve() auf einen anderen Pfad und jedes Cover wäre „nicht gefunden“
    name = r["datei"]
    if not re.fullmatch(r"[\w.-]+", name) or name.startswith("."):
        return None
    p = cover_ordner() / name
    return p if p.is_file() else None


COVER_PRO_TAKT = 2
COVER_NEU_TAGE = 30


def cover_takt() -> int:
    """Kassetten-Cover von TMDB (deutsches Staffel- oder Serienplakat) – nur mit TMDB-Schlüssel."""
    from . import videothek as vt
    if not vt.tmdb_aktiv():
        return 0
    grenze = (db.now() - timedelta(days=COVER_NEU_TAGE)).isoformat(timespec="seconds")
    versucht = {(r["schluessel"], r["staffel"]) for r in db.rows(
        "SELECT schluessel, staffel FROM serien_cover WHERE datei IS NOT NULL OR stand >= ?", (grenze,))}
    offen = [(k["id"], k["serie"], k["staffel"]) for k in kassetten()
             if (k["id"].split(":")[1], k["staffel"]) not in versucht][:COVER_PRO_TAKT]
    n = 0
    for kid, name, st in offen:
        k = kid.split(":")[1]
        datei = quelle = None
        try:
            treffer = vt._tmdb("search/tv", {"query": name, "language": "de-DE"}).get("results") or []
            treffer = [t for t in treffer if schluessel(t.get("name") or "") == k
                       or schluessel(t.get("original_name") or "") == k] or treffer[:1]
            if treffer:
                tid = treffer[0]["id"]
                pfad = None
                try:
                    pfad = vt._tmdb(f"tv/{tid}/season/{st}", {"language": "de-DE"}).get("poster_path")
                except Exception:
                    pass
                pfad = pfad or treffer[0].get("poster_path")
                if pfad:
                    quelle = vt.TMDB_BILD + pfad
                    datei = vt._cover_ablegen(f"serie_{k.replace(' ', '_')[:60]}_{st}", quelle)
                    n += 1
        except Exception as e:                    # Netz/TMDB: in 30 Tagen wieder
            print(f"Serien-Cover {name}: {type(e).__name__}")
        with db.tx() as conn:
            conn.execute("INSERT INTO serien_cover (schluessel, staffel, datei, quelle, stand) VALUES (?,?,?,?,?) "
                         "ON CONFLICT(schluessel, staffel) DO UPDATE SET datei=excluded.datei, quelle=excluded.quelle, "
                         "stand=excluded.stand", (k, st, datei, quelle, db.now_iso()))
    return n


# --------------------------------------------------------------------------- Suche auf YouTube

def _faellig() -> bool:
    from . import youtube
    if youtube.quota_used() + youtube.QUOTA_COST["search"] > SUCHE_KONTINGENT_MAX:
        return False
    tag = (db.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    if db.one("SELECT COUNT(*) AS n FROM serien_suchen WHERE ts >= ?", (tag,))["n"] >= SUCHEN_PRO_TAG:
        return False
    letzte = db.one("SELECT ts, neu, fehler FROM serien_suchen ORDER BY ts DESC LIMIT 1")
    if not letzte:
        return True
    abstand = (timedelta(minutes=SUCHE_ABSTAND_LEER_MIN) if not letzte["neu"] and not letzte["fehler"]
               else timedelta(hours=SUCHE_ABSTAND_H))
    return db.now() - db.parse_ts(letzte["ts"]) >= abstand


def _wiki_name(titel: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*$", "", titel).strip()      # „Alf (Fernsehserie)“ → „Alf“


def vorschlaege_auffrischen(holen=None) -> int:
    """Eine fällige Jahrzehnt-Liste aus der deutschen Wikipedia holen (Kategorie „Fernsehserie der 1980er Jahre“)."""
    from . import videothek as vt
    holen = holen or (lambda params: json.loads(vt._hole("https://de.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {**params, "format": "json", "formatversion": "2"}))))
    grenze = (db.now() - timedelta(days=VORSCHLAG_NEU_TAGE)).isoformat(timespec="seconds")
    stand = {r["jahrzehnt"]: r["stand"] for r in db.rows("SELECT * FROM serien_listen")}
    jz = next((j for j in JAHRZEHNTE if (stand.get(j) or "") < grenze), None)
    if jz is None:
        return 0
    params = {"action": "query", "generator": "categorymembers", "gcmtitle": f"Kategorie:Fernsehserie der {jz}er Jahre",
              "gcmlimit": "500", "gcmnamespace": "0", "prop": "info|categories", "cllimit": "max",
              "clcategories": "|".join("Kategorie:" + k for k in WIKI_KATEGORIEN)}
    seiten = []
    for _ in range(10):
        d = holen(params)
        seiten += (d.get("query") or {}).get("pages") or []
        weiter = d.get("continue")
        if not weiter:
            break
        params = {**params, **weiter}
    neu = 0
    with db.tx() as conn:
        for sp in seiten:
            name = _wiki_name(sp.get("title") or "")
            k = schluessel(name)
            if not k:
                continue
            kat = sorted({c["title"].split(":", 1)[1] for c in sp.get("categories") or []})
            cur = conn.execute(
                "INSERT INTO serien_vorschlaege (schluessel, name, jahrzehnt, kategorien, laenge) VALUES (?,?,?,?,?) "
                "ON CONFLICT(schluessel) DO UPDATE SET kategorien=excluded.kategorien, laenge=MAX(laenge, excluded.laenge)",
                (k, name, jz, json.dumps(kat, ensure_ascii=False), sp.get("length") or 0))
            neu += cur.rowcount
        conn.execute("INSERT INTO serien_listen (jahrzehnt, stand) VALUES (?,?) "
                     "ON CONFLICT(jahrzehnt) DO UPDATE SET stand=excluded.stand", (jz, db.now_iso()))
    return neu


def _bekanntheit(v: dict) -> float:
    kat = set(json.loads(v["kategorien"] or "[]"))
    return ((v["laenge"] or 0) * (DEUTSCH_BONUS if "Fernsehserie (Deutschland)" in kat else 1.0)
            * JAHRZEHNT_FAKTOR.get(v.get("jahrzehnt"), 1.0))


def naechste_suche() -> dict | None:
    """Weitere Folgen der laufenden Serien zuerst. Sonst abwechselnd: die bekannteste noch nicht gesuchte Serie
    aus den Wikipedia-Listen (deutsche Produktionen bevorzugt) für einen Sender, zu dem sie passt – und die
    bekannteste für den Sender, der bisher die wenigsten Serien hat."""
    from . import sender as sd
    ruhe = (db.now() - timedelta(days=SUCH_RUHE_TAGE)).isoformat(timespec="seconds")
    kuerzlich = {r["query"] for r in db.rows("SELECT query FROM serien_suchen WHERE ts >= ?", (ruhe,))}
    for st in db.rows("SELECT * FROM serien_stand ORDER BY seit"):
        for art, q in (("playlist", _playlist_query(st["name"])), ("video", f"{st['name']} ganze Folge deutsch")):
            if q not in kuerzlich:
                return {"sender": st["sender"], "query": q, "art": art, "gezielt": st["schluessel"], "name": st["name"]}
    profile = [p for p in sd.alle() if p.get("serie")]
    if not profile:
        return None
    vorhanden = alle()
    profile.sort(key=lambda p: sum(1 for s in vorhanden.values() if passt(p, s)))
    offen = [v for v in db.rows("SELECT * FROM serien_vorschlaege WHERE gesucht IS NULL")
             if v["schluessel"] not in vorhanden and not OHNE_SUCHE & set(json.loads(v["kategorien"] or "[]"))]
    offen.sort(key=_bekanntheit, reverse=True)

    def plan(prof: dict, v: dict) -> dict:
        # zuerst Playlists (dort steht eine Serie oft vollständig und geordnet), brachte das nichts: Einzelvideos
        q = _playlist_query(v["name"])
        art = "playlist" if q not in kuerzlich else "video"
        return {"sender": prof["id"], "query": q if art == "playlist" else f"{v['name']} ganze Folge deutsch", "art": art,
                "gezielt": v["schluessel"], "name": v["name"], "vorschlag": v["schluessel"]}

    def passende(prof: dict, v: dict) -> bool:
        cfg = prof["serie"] if isinstance(prof["serie"], dict) else {}
        return passt_kategorien(cfg, set(json.loads(v["kategorien"] or "[]")))

    if db.one("SELECT COUNT(*) AS n FROM serien_suchen")["n"] % 2 == 0:
        for v in offen[:200]:                     # die bekannteste, für den knappsten Sender, zu dem sie passt
            prof = next((p for p in profile if passende(p, v)), None)
            if prof:
                return plan(prof, v)
    for prof in profile:
        v = next((v for v in offen if passende(prof, v)), None)
        if v:
            return plan(prof, v)
    return None


def _folge_aufnehmen(conn, d: dict, f: tuple, k: str, name: str, sender: str, quelle: str, im_archiv: set[str]) -> None:
    if d["video_id"] not in im_archiv:
        ts = db.now_iso()
        conn.execute(
            """INSERT INTO videos (video_id, channel_id, channel_title, title, description, published_at,
                   duration_s, embeddable, blocked_here, live, views, thumbnail, format, topics, status,
                   source, first_seen, last_checked, lang)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'serie','[]','serie',?,?,?,?)
               ON CONFLICT(video_id) DO NOTHING""",
            (d["video_id"], d.get("channel_id"), d.get("channel_title"), d.get("title"), d.get("description"),
             d.get("published_at"), d.get("duration_s"), int(bool(d.get("embeddable"))),
             int(bool(d.get("blocked_here"))), d.get("live"), d.get("views"), d.get("thumbnail"),
             quelle, ts, ts, d.get("lang") or None))
        im_archiv.add(d["video_id"])
    conn.execute("INSERT OR IGNORE INTO serien_folgen (video_id, schluessel, name, staffel, folge, sender, "
                 "aufgenommen) VALUES (?,?,?,?,?,?,?)",
                 (d["video_id"], k, name, f[1], f[2], (sender or "").split("#")[0] or None, db.now_iso()))


def _als_staffelvideo(d: dict) -> tuple | None:
    """(name, staffel), wenn das Video eine ganze Staffel am Stück ist."""
    from .videothek import _deutsch
    if not (FOLGE_MAX_S < (d.get("duration_s") or 0) <= STAFFEL_MAX_S):
        return None
    if not (d.get("embeddable") and not d.get("blocked_here") and (d.get("live") or "none") == "none"):
        return None
    s = staffel_lesen(d.get("title") or "")
    return s if s and _deutsch(d) else None


def _video_anlegen(conn, d: dict, quelle: str, im_archiv: set[str]) -> None:
    if d["video_id"] in im_archiv:
        return
    ts = db.now_iso()
    conn.execute(
        """INSERT INTO videos (video_id, channel_id, channel_title, title, description, published_at,
               duration_s, embeddable, blocked_here, live, views, thumbnail, format, topics, status,
               source, first_seen, last_checked, lang)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'serie','[]','serie',?,?,?,?)
           ON CONFLICT(video_id) DO NOTHING""",
        (d["video_id"], d.get("channel_id"), d.get("channel_title"), d.get("title"), d.get("description"),
         d.get("published_at"), d.get("duration_s"), int(bool(d.get("embeddable"))),
         int(bool(d.get("blocked_here"))), d.get("live"), d.get("views"), d.get("thumbnail"),
         quelle, ts, ts, d.get("lang") or None))
    im_archiv.add(d["video_id"])


def _als_folge(d: dict) -> tuple | None:
    """(name, staffel, folge), wenn das Video als ganze Serienfolge taugt."""
    from .videothek import _deutsch
    f = folge_lesen(d.get("title") or "")
    if not f or not (FOLGE_MIN_S <= (d.get("duration_s") or 0) <= FOLGE_MAX_S):
        return None
    if not (d.get("embeddable") and not d.get("blocked_here") and (d.get("live") or "none") == "none"):
        return None
    return f if _deutsch(d) else None


def _gehoert_zu(k: str, g: str) -> bool:
    return k == g or k.startswith(g + " ") or f" {g} " in f" {k} "


def _kanal_merken(conn, channel_id: str, k: str, name: str, sender: str) -> None:
    if channel_id:
        conn.execute("INSERT OR IGNORE INTO serien_kanaele (channel_id, schluessel, name, sender, seit, regel) "
                     "VALUES (?,?,?,?,?,?)", (channel_id, k, name, (sender or "").split("#")[0] or None, db.now_iso(),
                                             KANAL_REGEL))


def suchen(youtube) -> str | None:
    if not _faellig():
        return None
    plan = naechste_suche()
    if not plan:
        return None
    treffer = neu = 0
    fehler = None
    try:
        if plan.get("art") == "playlist":
            if not hasattr(youtube, "search_playlists"):
                return None
            treffer, neu = _playlists_lesen(youtube, plan)
            return f"Serien: Playlists „{plan['query']}“ – {treffer} passende, {neu} neue Folgen"
        ids = youtube.search_ids(plan["query"], 50, None, None, "long")
        treffer = len(ids)
        bekannt = {r["video_id"] for r in db.rows("SELECT video_id FROM serien_folgen UNION SELECT video_id FROM serien_staffelvideos")}
        im_archiv = {r["video_id"] for r in db.rows("SELECT video_id FROM videos")}
        ids = [i for i in ids if i not in bekannt]
        details = youtube.video_details(ids) if ids else []
        with db.tx() as conn:
            for d in details:
                f = _als_folge(d)
                if not f:
                    sv = _als_staffelvideo(d)
                    if sv and (not plan.get("gezielt") or _gehoert_zu(schluessel(sv[0]), plan["gezielt"])):
                        k, name = (plan["gezielt"], plan["name"]) if plan.get("gezielt") else (schluessel(sv[0]), sv[0])
                        _video_anlegen(conn, d, f"serie:{plan['sender']}:{plan['query']}", im_archiv)
                        _staffelvideo_merken(conn, d["video_id"], k, name, sv[1])
                        neu += 1
                    continue
                k, name = schluessel(f[0]), f[0]
                if plan.get("gezielt"):          # gezielte Suche: nur Folgen genau dieser Serie, unter ihrem Namen
                    if not _gehoert_zu(k, plan["gezielt"]):
                        continue
                    k, name = plan["gezielt"], plan["name"]
                _folge_aufnehmen(conn, d, f, k, name, plan["sender"], f"serie:{plan['sender']}:{plan['query']}", im_archiv)
                _kanal_merken(conn, d.get("channel_id"), k, name, plan["sender"])   # dort liegen oft alle Folgen
                neu += 1
    except youtube.YouTubeError as e:
        fehler = str(e)
        raise
    finally:
        with db.tx() as conn:
            conn.execute("INSERT INTO serien_suchen (ts, sender, query, treffer, neu, fehler) VALUES (?,?,?,?,?,?)",
                         (db.now_iso(), plan["sender"], plan["query"], treffer, neu, fehler))
            if plan.get("vorschlag") and (neu or plan.get("art") != "playlist"):   # leere Playlist-Suche: noch Einzelvideos
                conn.execute("UPDATE serien_vorschlaege SET gesucht=?, neu=? WHERE schluessel=?",
                             (db.now_iso(), neu, plan["vorschlag"]))
    return f"Serien: „{plan['query']}“ – {treffer} Treffer, {neu} neue Folgen"


def _playlist_query(name: str) -> str:
    return f"{name} komplette Serie"


def _folgentauglich(d: dict, deutsch: bool = False) -> bool:
    """Taugt als ganze Folge (Länge, abspielbar, deutsch) – auch ohne Folgennummer im Titel."""
    from .videothek import _deutsch
    if not (FOLGE_MIN_S <= (d.get("duration_s") or 0) <= FOLGE_MAX_S) or NICHT_SERIE.search(d.get("title") or ""):
        return False
    if not (d.get("embeddable") and not d.get("blocked_here") and (d.get("live") or "none") == "none"):
        return False
    return deutsch or _deutsch(d)


def _playlists_lesen(youtube, plan: dict) -> tuple[int, int]:
    """Playlists zur Serie suchen und lesen: die Reihenfolge der Playlist ist die Folgenreihenfolge. Steht keine
    Folgennummer im Titel, zählt die Stelle in der Playlist (Staffel aus dem Playlist-Titel, sonst 1).
    Rückgabe: (passende Playlists, neue Folgen)."""
    g, name = plan["gezielt"], plan["name"]
    quelle = f"serie:{plan['sender']}:{plan['query']}"
    passend = [p for p in youtube.search_playlists(plan["query"], 10)
               if _gehoert_zu(schluessel(p["title"]), g) and not NICHT_SERIE.search(p["title"])][:PLAYLISTS_PRO_SUCHE]
    bekannt = {r["video_id"] for r in db.rows("SELECT video_id FROM serien_folgen UNION SELECT video_id FROM serien_staffelvideos")}
    im_archiv = {r["video_id"] for r in db.rows("SELECT video_id FROM videos")}
    neu = 0
    for p in passend:
        ids, seite = [], None
        for _ in range(PLAYLIST_SEITEN_MAX):
            teil, seite = youtube.playlist_seite(p["playlist_id"], seite)
            ids += teil
            if not seite:
                break
        details = {d["video_id"]: d for d in (youtube.video_details(ids) if ids else [])}
        st = _STAFFEL.search(p["title"])
        staffel = int(st.group(1)) if st else 1
        deutsch = bool(re.search(r"(?i)deutsch|german", p["title"]))
        stelle = 0
        with db.tx() as conn:
            for vid in ids:
                d = details.get(vid)
                if not d:
                    continue
                f = _als_folge(d)
                if f and not _gehoert_zu(schluessel(f[0]), g):
                    continue                              # andere Serie in derselben Playlist
                if not f:
                    sv = _als_staffelvideo(d)
                    if sv and _gehoert_zu(schluessel(sv[0]), g):
                        if vid not in bekannt:
                            _video_anlegen(conn, d, quelle, im_archiv)
                            _staffelvideo_merken(conn, vid, g, name, sv[1])
                            bekannt.add(vid)
                            neu += 1
                        continue
                    if not _folgentauglich(d, deutsch):
                        continue
                    stelle += 1
                    f = (name, staffel, stelle)
                else:
                    stelle = f[2] if f[1] == staffel else stelle + 1
                if vid in bekannt:
                    continue
                _folge_aufnehmen(conn, d, f, g, name, plan["sender"], quelle, im_archiv)
                bekannt.add(vid)
                neu += 1
            _kanal_merken(conn, p.get("channel_id"), g, name, plan["sender"])
    return len(passend), neu


def kanaele_vormerken() -> None:
    """Kanäle, aus denen schon Folgen bekannter Serien stammen, zur Durchsicht vormerken."""
    with db.tx() as conn:
        # Kanäle, die schon ganze Folgen lieferten, nach der neuen Regel noch einmal durchsehen
        conn.execute("UPDATE serien_kanaele SET seite=NULL, seiten=0, fertig=NULL, regel=? "
                     "WHERE COALESCE(regel, 1) < ? AND neu > 0", (KANAL_REGEL, KANAL_REGEL))
        wiki = _vorschlag_schluessel(conn)
        for r in conn.execute(
                """SELECT v.channel_id, f.schluessel, f.name, f.sender, COUNT(*) AS n FROM serien_folgen f
                   JOIN videos v ON v.video_id=f.video_id WHERE v.channel_id LIKE 'UC%'
                   GROUP BY v.channel_id, f.schluessel""").fetchall():
            if r["schluessel"] in wiki or r["n"] >= SERIE_MIN_FOLGEN:
                _kanal_merken(conn, r["channel_id"], r["schluessel"], r["name"], r["sender"])


def _vorschlag_schluessel(conn=None) -> set[str]:
    q = _leser(conn)
    return {r["schluessel"] for r in q("SELECT schluessel FROM serien_vorschlaege")}


def kanaele_durchsehen(youtube) -> str | None:
    """Ein paar Seiten aus den Upload-Listen vorgemerkter Kanäle: dort stehen Serien oft komplett.
    Aufgenommen werden ganze Folgen der Serie, wegen der der Kanal auffiel, und Folgen anderer Serien aus den
    Wikipedia-Listen (Kanäle wie „Kultserien“ zeigen mehrere). 1 Einheit je Seite plus 1 für die Details."""
    heute = db.one("SELECT COALESCE(SUM(units),0) AS u FROM quota_log WHERE quota_day=? AND endpoint='playlistItems'",
                   (youtube.quota_day(),))["u"]
    if heute >= KANAL_EINHEITEN_PRO_TAG or youtube.quota_used() + 2 > SUCHE_KONTINGENT_MAX:
        return None
    kanal = db.one("SELECT * FROM serien_kanaele WHERE fertig IS NULL ORDER BY seiten, seit LIMIT 1")
    if not kanal:
        return None
    wiki = _vorschlag_schluessel()
    namen = {r["schluessel"]: r["name"] for r in db.rows("SELECT schluessel, name FROM serien_vorschlaege")}
    bekannt = {r["video_id"] for r in db.rows("SELECT video_id FROM serien_folgen UNION SELECT video_id FROM serien_staffelvideos")}
    im_archiv = {r["video_id"] for r in db.rows("SELECT video_id FROM videos")}
    seite, seiten, neu, fertig = kanal["seite"], kanal["seiten"], 0, False
    unbekannt: dict[str, list] = {}               # andere Serien des Kanals: erst ab SERIE_MIN_FOLGEN Folgen
    for _ in range(KANAL_SEITEN_PRO_TAKT):
        ids, seite = youtube.uploads_seite(kanal["channel_id"], seite)
        seiten += 1
        ids = [i for i in ids if i not in bekannt]
        details = youtube.video_details(ids) if ids else []
        with db.tx() as conn:
            for d in details:
                f = _als_folge(d)
                if not f:
                    sv = _als_staffelvideo(d)        # Kanal mit ganzen Folgen: Staffel-Videos dort sind meist echt
                    if sv and len(schluessel(sv[0])) >= 4:
                        k = schluessel(sv[0])
                        k, name = ((kanal["schluessel"], kanal["name"]) if kanal["schluessel"]
                                   and _gehoert_zu(k, kanal["schluessel"]) else (k, sv[0]))
                        _video_anlegen(conn, d, f"serie:kanal:{kanal['channel_id']}", im_archiv)
                        _staffelvideo_merken(conn, d["video_id"], k, name, sv[1])
                        bekannt.add(d["video_id"])
                        neu += 1
                    continue
                k = schluessel(f[0])
                if kanal["schluessel"] and _gehoert_zu(k, kanal["schluessel"]):
                    k, name = kanal["schluessel"], kanal["name"]
                else:
                    g = next((w for w in (k, " ".join(k.split()[:3]), " ".join(k.split()[:2]), k.split()[0] if k else "")
                              if w in wiki and len(w) >= 4), None)
                    if not g:
                        if len(k) >= 4:
                            unbekannt.setdefault(k, []).append((d, f))
                        continue                  # einzelner Titel mit „Folge 3“: eher Doku-Reihe oder Clip
                    k, name = g, namen.get(g, f[0])
                _folge_aufnehmen(conn, d, f, k, name, kanal["sender"], f"serie:kanal:{kanal['channel_id']}", im_archiv)
                bekannt.add(d["video_id"])
                neu += 1
        if not seite or seiten >= KANAL_SEITEN_MAX:
            fertig = True
            break
    with db.tx() as conn:
        for k, liste in unbekannt.items():
            schon = conn.execute("SELECT COUNT(DISTINCT f.staffel || '-' || f.folge) FROM serien_folgen f JOIN videos v "
                                 "ON v.video_id=f.video_id WHERE f.schluessel=? AND v.channel_id=?",
                                 (k, kanal["channel_id"])).fetchone()[0]
            if schon + len({(f[1], f[2]) for _, f in liste}) < SERIE_MIN_FOLGEN:
                continue
            name = Counter(f[0] for _, f in liste).most_common(1)[0][0]
            for d, f in liste:
                _folge_aufnehmen(conn, d, f, k, name, kanal["sender"], f"serie:kanal:{kanal['channel_id']}", im_archiv)
                neu += 1
        conn.execute("UPDATE serien_kanaele SET seite=?, seiten=?, neu=neu+?, fertig=? WHERE channel_id=?",
                     (None if fertig else seite, seiten, neu, db.now_iso() if fertig else None, kanal["channel_id"]))
    if neu:
        katalog_auffrischen(erzwingen=True)
    return f"Serien: Kanal „{kanal['name']}“ durchgesehen – {neu} neue Folgen" if neu else None


def takt(youtube) -> str | None:
    katalog_auffrischen()
    try:
        vorschlaege_auffrischen()
    except Exception as e:                        # Wikipedia nicht erreichbar: beim nächsten Mal
        print(f"Serien-Liste: {type(e).__name__}: {e}")
    try:
        cover_takt()
    except Exception as e:
        print(f"Serien-Cover: {type(e).__name__}: {e}")
    try:
        kanaele_vormerken()
        meldung = kanaele_durchsehen(youtube)
    except youtube.YouTubeError:
        raise
    except Exception as e:
        print(f"Serien-Kanäle: {type(e).__name__}: {e}")
        meldung = None
    return suchen(youtube) or meldung

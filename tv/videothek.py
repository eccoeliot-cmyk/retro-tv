"""Videothek: deutschsprachige Spiel- und Kinofilme, die frei auf YouTube stehen, als VHS-Regal.

- Filme, VHS-Vorspänne (FSK-Ansage) und Trailer werden mit einer eigenen, sparsamen Suche gefunden
  (offizielle YouTube-Schnittstelle; abgespielt wird nur im offiziellen Player).
- Titel, Jahr, Genre und FSK kommen – wenn eindeutig zuzuordnen – aus Wikidata, das Cover aus Wikipedia.
  Das Cover wird lokal abgelegt (nur zur Anzeige im Regal). Ohne Treffer bleibt das YouTube-Vorschaubild.
- Vorspänne und Trailer laufen nie im normalen Programm (Status 'videothek' im Archiv).
Alles regelbasiert, kein Sprachmodell.
"""

from __future__ import annotations

import gzip
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from . import db
from .config import load_config

FILM_MIN_S, FILM_MAX_S = 60 * 60, 4 * 3600
VORSPANN_MIN_S, VORSPANN_MAX_S = 15, 8 * 60
TRAILER_MIN_S, TRAILER_MAX_S = 40, 5 * 60
SUCHE_ABSTAND_MIN = 120          # Normalbetrieb: höchstens eine Videothek-Suche alle 2 Stunden …
SUCHE_ABSTAND_AUFBAU_MIN = 15    # … solange das Regal noch dünn ist, alle 15 Minuten
SUCHEN_PRO_TAG = 12              # höchstens 1 200 Einheiten am Tag
REGAL_ZIEL = 60                  # darunter gilt das Regal als dünn
VORSPANN_ZIEL = 8
SUCH_RUHE_TAGE = 7               # derselbe Suchbegriff ruht eine Woche
ABGLEICH_PRO_MIN = 6             # Wikidata-Abgleich im eigenen Hintergrund-Faden: höchstens so viele Filme pro Minute
ABGLEICH_RUHE_S = 60             # nichts zu tun oder Wikimedia bremst: so lange warten
UA = "personal-tv/0.2 (private Videothek, nicht kommerziell)"

# Suchbegriffe für Filme: Grundform × Zusatz (Genre, Jahrzehnt, Reihe) – über 100 Kombinationen. Jeder Begriff ruht
# nach Gebrauch eine Woche; bei höchstens 12 Suchen am Tag gehen die Begriffe nie aus.
FILM_GRUNDFORMEN = ["ganzer Film deutsch", "Spielfilm deutsch ganzer Film", "Kinofilm ganzer Film deutsch",
                    "ganzer Film auf Deutsch"]
FILM_ZUSAETZE = ["", "Komödie", "Thriller", "Action", "Western", "Horror", "Krimi", "Drama", "Abenteuer",
                 "Science Fiction", "Kriegsfilm", "Familienfilm", "Liebesfilm", "Fantasy", "Mystery", "Katastrophenfilm",
                 "Historienfilm", "Martial Arts", "Heimatfilm", "Edgar Wallace", "Karl May", "60er", "70er", "80er",
                 "90er", "2000er", "Klassiker", "Kultfilm"]
FILM_SUCHEN = [f"{g} {z}".strip() for z in FILM_ZUSAETZE for g in FILM_GRUNDFORMEN]
# Fernsehfilm-Reihen: jede Folge ist ein abendfüllender Film, der Titel sagt aber nie „ganzer Film“
FILM_REIHEN = {"tatort": "Tatort", "schimanski": "Tatort", "polizeiruf 110": "Polizeiruf 110", "polizeiruf": "Polizeiruf 110"}
FILM_SUCHEN += ["Tatort ganze Folge", "Tatort Klassiker", "Tatort 70er", "Tatort 80er", "Tatort 90er", "Schimanski Tatort",
                "Tatort ganze Folge deutsch", "Polizeiruf 110 ganze Folge", "Polizeiruf 110 DDR", "Polizeiruf 110 Klassiker"]
NEU_SUCHE = "ganzer Film deutsch"   # einmal am Tag nach Upload-Datum: frisch hochgeladene Filme
NEU_ABSTAND_H = 24
VORSPANN_SUCHEN = [
    "VHS Vorspann FSK", "FSK 16 VHS Intro", "FSK 12 VHS Vorspann", "FSK 18 VHS Intro", "FSK 6 VHS Vorspann",
    "VHS Intro Freigegeben ab", "VHS Vorspann 80er FSK", "VHS Vorspann 90er FSK",
]
TRAILER_SUCHEN = ["Trailer {jahr} deutsch", "Kinotrailer {jahr} deutsch"]
# 90er-Werbung: füllt im Retro-Fernseher (Röhre + Antenne) die Zeit bis zur nächsten geplanten Sendung
WERBUNG_SUCHEN = ["90er Werbung", "Werbung 90er Jahre", "Werbeblock 90er", "TV Werbung 1990er", "Werbung 1995",
                  "Werbung 1993", "Werbung 1997", "Werbespots 90er", "Werbepause 90er", "Werbung 1991", "Werbung 1999"]
WERBUNG_ZIEL = 12
WERBUNG_MIN_S = 120             # einzelne Spots taugen nicht – gesucht sind Zusammenschnitte
WERBUNG_NICHT = re.compile(r"(?i)reaktion|reagier|reaction|analyse|erklärt|doku|podcast|parodie|verarsche")

FILM_HINWEISE = ("ganzer film", "ganze film", "spielfilm", "kinofilm", "full movie", "film deutsch", "film auf deutsch",
                 "komplettfilm", "in voller länge", "ganzer kinofilm", "film in voller länge")
# Ausschlusswörter: am Wortanfang geprüft („talk“ trifft nicht „Stalker“, „fan“ nicht „Fantasy“)
FILM_NICHT = re.compile(r"\b(doku|dokument|documentary|reportage|hörbuch|hörspiel|trailer|making of|konzert|predigt|"
                        r"gottesdienst|podcast|lesung|compilation|ganze folge|staffel|episode|talk\b|interview|"
                        r"zusammenfassung|erklärt|recap|analyse|kritik|review|reaction|reaktion|live\b|livestream|"
                        r"ki-film|ai film|kurzfilm)")
FILM_NICHT_REIHE = re.compile(FILM_NICHT.pattern.replace("ganze folge|staffel|episode|", ""))
DOKU_TEXT = re.compile(r"\b(doku|dokumentar|documentary|reportage)")      # in der Beschreibung
# Unvollständig: Ausschnitte, Clips, gekürzte Fassungen, in Teile zerlegte Uploads („Teil 1 von 3“, „(1/2)“) –
# Fortsetzungen wie „Der Pate Teil 2“ bleiben erlaubt
FILM_UNVOLLSTAENDIG = re.compile(r"\b(ausschnitt|clip\b|clips\b|filmszene|szenen aus|kurzfassung|gekürzt|preview|vorschau\b|"
                                 r"(?:teil|part)\s*\d+\s*(?:von|of|/)\s*\d+)|\(\s*\d+\s*/\s*\d+\s*\)")
# Kein deutscher Ton: Original mit Untertiteln
OHNE_DEUTSCHEN_TON = re.compile(r"\b(omu|omdu|omeu|ov\b|original ?version|originalfassung|untertitel|subtitles|subbed|"
                                r"english version|englische fassung)")
TRAILER_NICHT = re.compile(r"\b(reaction|reaktion|fan\b|fanmade|fan-made|concept|parodie|parody|review|kritik|ki\b|"
                           r"ai\b|breakdown|analyse|erklärt)")

GENRES = [  # (Erkennungsteil, Anzeige) – in dieser Reihenfolge geprüft
    ("horror", "Horror"), ("western", "Western"), ("science-fiction", "Science-Fiction"), ("science fiction", "Science-Fiction"),
    ("sci-fi", "Science-Fiction"), ("kriegsfilm", "Krieg"), ("krieg", "Krieg"), ("thriller", "Thriller"),
    ("action", "Action"), ("kriminal", "Krimi"), ("krimi", "Krimi"), ("komödie", "Komödie"), ("comedy", "Komödie"),
    ("abenteuer", "Abenteuer"), ("fantasy", "Fantasy"), ("animation", "Animation"), ("zeichentrick", "Animation"),
    ("familie", "Familie"), ("kinderfilm", "Familie"), ("heimatfilm", "Heimatfilm"), ("liebes", "Liebe"),
    ("romanze", "Liebe"), ("romantik", "Liebe"), ("musical", "Musik"), ("musikfilm", "Musik"), ("drama", "Drama"),
]
# Wikidata-Suche nur unter Filmen: Spielfilm, Fernsehfilm, Animationsfilm, Langfilm, 3D-Film
WD_FILMFILTER = "haswbstatement:P31=Q11424|P31=Q506240|P31=Q202866|P31=Q24869|P31=Q229390"
# Köder-Titel: so beschreibt sich kein Verleih – nur Kanäle, die mit Filmen Klicks sammeln
KOEDER = re.compile(r"wird dich|wirst du|du wirst|garantiert|bis zum ende|bis zur letzten|schockier|niemand wusste|"
                    r"keiner wusste|unglaublich|bester film|neuer film auf|film auf deutsch ganzer film|millionen|"
                    r"nie vergisst|fesseln|lässt dich|kaum vom|atemberaubend|epische[rns]? |kompletter film auf deutsch")
FILMKANAL_MIN_ERKANNT = 2       # so viele erkannte Spielfilme (und mindestens die Hälfte) → Filmkanal
KANAL_SEITE_ABSTAND_S = 120      # Upload-Listen der Filmkanäle: höchstens alle 2 Minuten eine Seite (1 Einheit) …
KANAL_SEITEN_PRO_TAG = 150       # … und höchstens 150 Seiten am Tag
KANAL_NEU_ABSTAND_H = 24         # durchgesehene Filmkanäle einmal am Tag auf Neues prüfen
# Bekannte Filmanbieter mit vielen ganzen Spielfilmen: ihre Kanäle (auch Ableger) einmal suchen (100 Einheiten je
# Name) und als Filmkanal Seite für Seite durchsehen
FILMKANAL_NAMEN = ("Moviedome",)
TMDB_API = "https://api.themoviedb.org/3/"
TMDB_BILD = "https://image.tmdb.org/t/p/w342"
TMDB_PRO_TAKT = 4                # deutsche Plakate für schon erkannte Filme nachrüsten: 4 pro Durchlauf
# Filme ohne Cover, deren TMDB-Prüfung vor dieser Regel lag (nur deutsch/schriftlos gesucht), werden erneut versucht
PLAKAT_REGELSTAND = "2026-12-03T14:30:00+00:00"
KANAL_KOEDER_MAX = 2             # ab so vielen Köder-Titeln wird ein Kanal für die Videothek gesperrt
KANAL_UNERKANNT_MAX = 4          # … oder wenn so viele seiner Filme geprüft und keiner als Spielfilm erkannt wurde
FILM_KLASSEN = {"Q11424", "Q506240", "Q24862", "Q202866", "Q229390", "Q24869", "Q93204", "Q1259759", "Q130232",
                "Q20650540", "Q226730", "Q17123180"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS videothek_filme (
    video_id     TEXT PRIMARY KEY,
    titel        TEXT NOT NULL,          -- Anzeigetitel (Wikidata oder bereinigter YouTube-Titel)
    yt_titel     TEXT,
    jahr         INTEGER,
    genre        TEXT,
    fsk          INTEGER,
    cover_datei  TEXT,                   -- lokal abgelegtes Cover (Dateiname im Cover-Ordner)
    cover_quelle TEXT,                   -- URL, von der das Cover stammt
    wikidata     TEXT,
    kanal        TEXT,
    dauer_s      INTEGER,
    link         TEXT,
    aufgenommen  TEXT NOT NULL,
    abgeglichen  TEXT,                   -- Zeitpunkt des Wikidata-Abgleichs (auch ohne Treffer)
    gespielt     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS videothek_beiwerk (
    video_id     TEXT PRIMARY KEY,
    art          TEXT NOT NULL,          -- vorspann | trailer
    titel        TEXT,
    jahr         INTEGER,
    fsk          INTEGER,
    dauer_s      INTEGER,
    aufgenommen  TEXT NOT NULL,
    gespielt     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS videothek_kanaele (   -- was ein Kanal der Videothek bisher geliefert hat
    channel_id   TEXT PRIMARY KEY,
    name         TEXT,
    filme        INTEGER NOT NULL DEFAULT 0,   -- abgeglichene Filme
    erkannt      INTEGER NOT NULL DEFAULT 0,   -- davon als Spielfilm erkannt
    koeder       INTEGER NOT NULL DEFAULT 0,   -- Köder-Titel
    doppelt      INTEGER NOT NULL DEFAULT 0,   -- denselben Film mehrfach hochgeladen
    gesperrt     INTEGER NOT NULL DEFAULT 0,
    grund        TEXT,
    seit         TEXT
);
CREATE TABLE IF NOT EXISTS videothek_wuensche (     -- Suchbegriffe ohne Treffer im Regal → gezielt auf YouTube suchen
    begriff     TEXT PRIMARY KEY,                  -- vereinfacht (klein, ohne Akzente)
    anzeige     TEXT NOT NULL,                     -- wie eingegeben
    erstellt    TEXT NOT NULL,
    versuche    INTEGER NOT NULL DEFAULT 0,
    letzte_suche TEXT,
    neu         INTEGER NOT NULL DEFAULT 0,        -- neue Kandidaten aus den Wunsch-Suchen
    erledigt    TEXT,                              -- Zeitpunkt: Film steht im Regal / alle Versuche durch
    ergebnis    TEXT                               -- „gefunden: Titel“ / „nichts gefunden“
);

CREATE TABLE IF NOT EXISTS videothek_suchen (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    art      TEXT NOT NULL,
    query    TEXT NOT NULL,
    treffer  INTEGER,
    neu      INTEGER,
    fehler   TEXT
);
"""


def init(conn) -> None:
    conn.executescript(SCHEMA)
    spalten = {r[1] for r in conn.execute("PRAGMA table_info(videothek_filme)")}
    if "kanal_id" not in spalten:
        conn.execute("ALTER TABLE videothek_filme ADD COLUMN kanal_id TEXT")
    spalten = {r[1] for r in conn.execute("PRAGMA table_info(videothek_kanaele)")}
    if "cover_tmdb" not in {r[1] for r in conn.execute("PRAGMA table_info(videothek_filme)")}:
        conn.execute("ALTER TABLE videothek_filme ADD COLUMN cover_tmdb TEXT")     # Zeitpunkt der TMDB-Prüfung
    for spalte, typ in (("tmdb_note", "REAL"), ("tmdb_stimmen", "INTEGER"), ("imdb_id", "TEXT"),   # Bewertungen
                        ("imdb_note", "REAL"), ("imdb_stimmen", "INTEGER")):
        if spalte not in {r[1] for r in conn.execute("PRAGMA table_info(videothek_filme)")}:
            conn.execute(f"ALTER TABLE videothek_filme ADD COLUMN {spalte} {typ}")
    for spalte in ("cover_sprache", "cover_sprache_stand"):   # de | de-wiki | ohne | en | haupt | wiki · Prüfzeitpunkt
        if spalte not in {r[1] for r in conn.execute("PRAGMA table_info(videothek_filme)")}:
            conn.execute(f"ALTER TABLE videothek_filme ADD COLUMN {spalte} TEXT")
    for spalte in ("genre_quelle", "genre_stand", "regie", "darsteller", "rollen"):   # Genre-Etiketten, Regelstand, Regie/Darsteller/Rollen (Namen mit „, “)
        if spalte not in {r[1] for r in conn.execute("PRAGMA table_info(videothek_filme)")}:
            conn.execute(f"ALTER TABLE videothek_filme ADD COLUMN {spalte} TEXT")
    if "nachpruefung" not in {r[1] for r in conn.execute("PRAGMA table_info(videothek_filme)")}:
        # 1 = wird erneut abgeglichen und ist beim Kanal schon als geprüft gezählt
        conn.execute("ALTER TABLE videothek_filme ADD COLUMN nachpruefung INTEGER NOT NULL DEFAULT 0")
    for spalte, art in (("filmkanal", "INTEGER NOT NULL DEFAULT 0"), ("seite", "TEXT"), ("seiten", "INTEGER NOT NULL DEFAULT 0"),
                        ("durchsucht", "TEXT"), ("zuletzt", "TEXT")):
        if spalte not in spalten:
            conn.execute(f"ALTER TABLE videothek_kanaele ADD COLUMN {spalte} {art}")


# --------------------------------------------------------------------------- Erkennung

_JAHR = re.compile(r"\b(19[2-9]\d|20[0-2]\d)\b")
_FSK = re.compile(r"fsk\s*[-:]?\s*(0|6|12|16|18)\b|(?:frei)?gegeben\s+ab\s+(0|6|12|16|18)\b|ab\s+(6|12|16|18)\s+jahr")


def _low(d: dict) -> str:
    return (d.get("title") or "").lower()


def _deutsch(d: dict) -> bool:
    t = _low(d)
    if "deutsch" in t or "german" in t:
        return True
    lang = (d.get("lang") or "").lower()
    if lang.startswith("de"):
        return True
    desc = (d.get("description") or "").lower()
    return "deutsch" in desc[:600] or "german" in desc[:300]


def _abspielbar(d: dict) -> bool:
    return bool(d.get("embeddable")) and not d.get("blocked_here") and (d.get("live") or "none") == "none"


def reihe_von(titel: str | None) -> str | None:
    """Gehört der Titel zu einer Fernsehfilm-Reihe (Tatort, Polizeiruf 110)?"""
    t = (titel or "").lower()
    return next((name for teil, name in FILM_REIHEN.items() if re.search(rf"\b{re.escape(teil)}\b", t)), None)


def ist_film(d: dict, filmkanal: bool = False) -> bool:
    """Spielfilm? Bei einem bewährten Filmkanal oder einer Fernsehfilm-Reihe (Tatort …) reichen Länge + Sprache –
    der Titel muss nicht „ganzer Film“ sagen."""
    t = _low(d)
    desc = (d.get("description") or "").lower()[:400]
    reihe = reihe_von(t) is not None
    nicht = FILM_NICHT_REIHE if reihe else FILM_NICHT
    # Film, Länge, deutsch: „Film“/„Movie“ in Titel oder Beschreibung genügt – ob es wirklich ein Spielfilm ist,
    # entscheidet danach Wikidata (nur Erkanntes kommt ins Regal)
    film = filmkanal or reihe or bool(re.search(r"film|movie", t)) or bool(re.search(r"film|movie", desc))
    return (_abspielbar(d) and FILM_MIN_S <= (d.get("duration_s") or 0) <= FILM_MAX_S and film
            and not nicht.search(t) and not DOKU_TEXT.search(desc) and not FILM_UNVOLLSTAENDIG.search(t)
            and not OHNE_DEUTSCHEN_TON.search(t) and _deutsch(d))


def ist_vorspann(d: dict) -> bool:
    t = _low(d)
    if not (_abspielbar(d) and VORSPANN_MIN_S <= (d.get("duration_s") or 0) <= VORSPANN_MAX_S):
        return False
    return ("fsk" in t or "freigegeben ab" in t) and ("vhs" in t or "vorspann" in t or "intro" in t or "ansage" in t)


def ist_werbung(d: dict) -> bool:
    """Zusammenschnitt deutscher Fernsehwerbung aus den 90ern („90er Werbung“, „Werbeblock 1995“ …)."""
    t = (d.get("title") or "").lower()
    return (_abspielbar(d) and (d.get("duration_s") or 0) >= WERBUNG_MIN_S
            and bool(re.search(r"werbung|werbeblock|werbespot|werbepause", t))
            and bool(re.search(r"\b90er|neunziger|\b199\d\b|\b9\d er", t)) and not WERBUNG_NICHT.search(t))


def ist_trailer(d: dict) -> bool:
    t = _low(d)
    return (_abspielbar(d) and TRAILER_MIN_S <= (d.get("duration_s") or 0) <= TRAILER_MAX_S and "trailer" in t
            and not TRAILER_NICHT.search(t) and _jahr(d.get("title")) is not None and _deutsch(d))


def ist_koeder(titel: str | None) -> bool:
    t = titel or ""
    return bool(_EMOJI.search(t) or KOEDER.search(t.lower()))


def _jahr(text: str | None) -> int | None:
    m = _JAHR.search(text or "")
    return int(m.group(1)) if m else None


def _fsk(text: str | None) -> int | None:
    m = _FSK.search((text or "").lower())
    return int(next(g for g in m.groups() if g)) if m else None


def genre_aus_text(text: str) -> str | None:
    t = (text or "").lower()
    return next((name for teil, name in GENRES if teil in t), None)


# Englische Genre-Namen (Wikidata ohne deutsches Label, TMDB ohne Übersetzung) – nur als ganze Wörter
_GENRE_EN = [(re.compile(r"\bwar\b"), "Krieg"), (re.compile(r"\bcrime\b"), "Krimi"), (re.compile(r"\bromance|romantic\b"), "Liebe"),
             (re.compile(r"\badventure\b"), "Abenteuer"), (re.compile(r"\bfamily\b"), "Familie"),
             (re.compile(r"\bmystery\b"), "Thriller"), (re.compile(r"\bmusic\b"), "Musik")]
# Diese Genres prägen einen Film so deutlich, dass sie gewinnen, auch wenn die Quelle sie nicht zuerst nennt
# („Drama, Kriegsfilm“ → Krieg; „Komödie, Horror“ → Horror; „Familie, Animation“ → Animation)
GENRE_PRAEGEND = ("Animation", "Western", "Horror", "Science-Fiction", "Krieg", "Heimatfilm", "Musik")


def genre_eines(label: str) -> str | None:
    """Ein einzelnes Genre-Etikett der Quelle (Wikidata-Label oder TMDB-Genre) auf die Regal-Genres abbilden."""
    t = (label or "").lower().strip()
    if not t or "dokumentar" in t or "documentary" in t or t in ("tv-film", "tv movie"):
        return None
    if t.startswith("familien") and "familienfilm" not in t:
        t = t.replace("familien", "")          # Familiendrama, Familiensaga → kein Familienfilm
    if "mystery" in t:
        return "Thriller"
    g = genre_aus_text(t)
    if g:
        return g
    return next((name for muster, name in _GENRE_EN if muster.search(t)), None)


def genre_waehlen(labels: list[str]) -> str | None:
    """Hauptgenre aus der (geordneten) Genre-Liste der Quelle: ein prägendes Genre, sonst das zuerst genannte –
    Drama nur, wenn nichts anderes dabei ist."""
    genres = [g for g in (genre_eines(l) for l in labels or []) if g]
    if not genres:
        return None
    return (next((g for g in genres if g in GENRE_PRAEGEND), None)
            or next((g for g in genres if g != "Drama"), None) or genres[0])


_TRENNER = re.compile(r"\s*(?:\||｜|–|—| - |\(|\[|«|»|•|\sI\s)\s*")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")
# ab hier ist der Rest eines Titelteils nur noch Werbung für den Film
_SCHNITT = ("ganzer film", "ganze film", "in voller länge", "full movie", "auf deutsch", "kostenlos", "komplett")
_HINWEIS_WORT = re.compile(r"\b(ganzer|ganze|film|spielfilm|kinofilm|deutsch|german|hd|4k|full|movie|kostenlos|"
                           r"in voller länge|voller|länge|auf|komplett|neu|klassiker|kult|und|mit|in)\b", re.I)


def _nur_hinweis(teil: str) -> bool:
    """Besteht ein Titelteil nur aus Hinweisen („HORROR“, „Ganzer Film auf Deutsch“, „1987“)?"""
    low = teil.lower()
    if any(h in low for h in FILM_HINWEISE):
        return True
    rest = _HINWEIS_WORT.sub("", _JAHR.sub("", low))
    for wort, _ in GENRES:
        rest = rest.replace(wort, "")
    for teil in FILM_REIHEN:
        rest = rest.replace(teil, "")
    rest = re.sub(r"\b(folge|nr|teil|ganze)\b", "", rest)
    return len(re.sub(r"[\W\d_]+", "", rest)) < 2


def titel_bereinigen(titel: str) -> str:
    """„Die Bestie (1987) | HORROR | Ganzer Film auf Deutsch“ → „Die Bestie“."""
    for t in _TRENNER.split(_EMOJI.sub(" ", titel or "")):
        t = t.strip(" -–—)],.!?")
        if t and ":" in t:
            links, rechts = t.split(":", 1)
            # „Ganzer Film Deutsch: Das Haus am See“, „Filmklassiker mit Robert De Niro: Casino“
            if _nur_hinweis(links) or re.search(r"\bmit\b|film|klassiker|thriller|komödie|drama|action|horror", links.lower()):
                t = rechts.strip()
        low = t.lower()
        schnitt = [i for i in (low.find(h) for h in _SCHNITT) if i > 0]
        if schnitt:
            t = t[:min(schnitt)].strip(" -–—,.!")
        if t and reihe_von(t):          # „Tatort Reifezeugnis“, „Tatort Folge 233 Reifezeugnis“ → „Reifezeugnis“
            t = re.sub(r"^(?:tatort|schimanski|polizeiruf(?: 110)?)\b[\s:.\-]*(?:folge\s*\d+[\s:.\-]*)?", "", t,
                       flags=re.I).strip(" -–—,.!")
        t = re.sub(r"\s+(?:19[2-9]\d|20[0-2]\d)$", "", t or "")      # angehängtes Jahr: „Reifezeugnis 1977“
        if t and not _nur_hinweis(t):
            return re.sub(r"\s{2,}", " ", t)
    return (titel or "").strip()


# --------------------------------------------------------------------------- Kanäle

def gesperrte_kanaele() -> set[str]:
    return {r["channel_id"] for r in db.rows("SELECT channel_id FROM videothek_kanaele WHERE gesperrt=1")}


def _kanal_zaehlen(conn, channel_id: str | None, name: str | None, **plus) -> None:
    """Zähler eines Kanals fortschreiben und ihn bei Bedarf sperren (Filme von ihm werden künftig ignoriert)."""
    if not channel_id:
        return
    conn.execute("INSERT INTO videothek_kanaele (channel_id, name) VALUES (?,?) ON CONFLICT(channel_id) DO NOTHING",
                 (channel_id, name))
    for feld, n in plus.items():
        conn.execute(f"UPDATE videothek_kanaele SET {feld}={feld}+? WHERE channel_id=?", (n, channel_id))
    k = conn.execute("SELECT * FROM videothek_kanaele WHERE channel_id=?", (channel_id,)).fetchone()
    if k["gesperrt"]:
        return
    if not k["filmkanal"] and k["erkannt"] >= FILMKANAL_MIN_ERKANNT and k["erkannt"] * 2 >= k["filme"]:
        conn.execute("UPDATE videothek_kanaele SET filmkanal=1 WHERE channel_id=?", (channel_id,))
    # Köder sperren nur, wenn sie überwiegen – ein Filmkanal mit vielen echten Spielfilmen bleibt (Netzkino & Co.)
    koeder_sperre = k["koeder"] >= KANAL_KOEDER_MAX and not k["filmkanal"] and k["koeder"] > 2 * k["erkannt"]
    grund = ("Köder-Titel" if koeder_sperre else
             "keine erkennbaren Spielfilme" if k["filme"] >= KANAL_UNERKANNT_MAX and not k["erkannt"] else None)
    if grund:
        conn.execute("UPDATE videothek_kanaele SET gesperrt=1, grund=?, seit=? WHERE channel_id=?",
                     (grund, db.now_iso(), channel_id))
        # Unerkanntes dieses Kanals braucht keinen Abgleich mehr; erkannte Spielfilme bleiben im Regal
        conn.execute("DELETE FROM videothek_filme WHERE kanal_id=? AND wikidata IS NULL", (channel_id,))


# --------------------------------------------------------------------------- Aufnehmen

def aufnehmen(details: list[dict], quelle: str) -> int:
    """Suchergebnisse einsortieren: Film ins Regal, Vorspann/Trailer ins Beiwerk. Gibt die Zahl der Neuen zurück."""
    neu = 0
    ts = db.now_iso()
    gesperrt = gesperrte_kanaele()
    filmkanaele = {r["channel_id"] for r in db.rows("SELECT channel_id FROM videothek_kanaele WHERE filmkanal=1")}
    with db.tx() as conn:
        for d in details:
            if d.get("channel_id") in gesperrt:
                continue
            if conn.execute("SELECT 1 FROM videos WHERE video_id=? AND exclude_reason IN ('nicht abspielbar',"
                            "'nicht mehr verfügbar')", (d["video_id"],)).fetchone():
                continue                         # einmal gelöscht/nicht abspielbar: kommt nicht wieder ins Regal
            if ist_werbung(d):
                art = "werbung"
            elif ist_film(d, d.get("channel_id") in filmkanaele):
                if ist_koeder(d.get("title")):
                    _kanal_zaehlen(conn, d.get("channel_id"), d.get("channel_title"), koeder=1)
                    gesperrt = gesperrte_kanaele() if conn.execute(
                        "SELECT gesperrt FROM videothek_kanaele WHERE channel_id=?", (d.get("channel_id"),)).fetchone()[0] else gesperrt
                    continue
                titel = titel_bereinigen(d.get("title", ""))
                if conn.execute("SELECT 1 FROM videothek_filme WHERE kanal_id=? AND titel=? AND video_id!=?",
                                (d.get("channel_id"), titel, d["video_id"])).fetchone():
                    _kanal_zaehlen(conn, d.get("channel_id"), d.get("channel_title"), doppelt=1)
                    continue                     # derselbe Kanal, derselbe Film noch einmal hochgeladen
                art = "film"
            elif ist_vorspann(d):
                art = "vorspann"
            elif ist_trailer(d):
                art = "trailer"
            else:
                continue
            # ins Archiv (die Programmplanung nimmt nur 'geeignet' – Videothek-Material bleibt draußen)
            conn.execute(
                """INSERT INTO videos (video_id, channel_id, channel_title, title, description, published_at, duration_s,
                       embeddable, blocked_here, live, views, thumbnail, format, topics, status, source, first_seen,
                       last_checked, lang)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'[]','videothek',?,?,?,?)
                   ON CONFLICT(video_id) DO UPDATE SET status='videothek', format=excluded.format""",
                (d["video_id"], d.get("channel_id"), d.get("channel_title"), d.get("title"), d.get("description"),
                 d.get("published_at"), d.get("duration_s"), int(bool(d.get("embeddable"))), int(bool(d.get("blocked_here"))),
                 d.get("live"), d.get("views"), d.get("thumbnail"), "film" if art == "film" else art, quelle, ts, ts,
                 d.get("lang") or None))
            if art == "film":
                cur = conn.execute(
                    "INSERT OR IGNORE INTO videothek_filme (video_id, titel, yt_titel, jahr, genre, fsk, kanal, dauer_s, link, "
                    "aufgenommen, kanal_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (d["video_id"], titel, d.get("title"), _jahr(d.get("title")),
                     genre_aus_text(d.get("title", "")),
                     _fsk(f"{d.get('title', '')} {(d.get('description') or '')[:400]}"), d.get("channel_title"),
                     d.get("duration_s"), f"https://www.youtube.com/watch?v={d['video_id']}", ts, d.get("channel_id")))
            else:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO videothek_beiwerk (video_id, art, titel, jahr, fsk, dauer_s, aufgenommen) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (d["video_id"], art, d.get("title"), _jahr(d.get("title")), _fsk(d.get("title")),
                     d.get("duration_s"), ts))
            neu += cur.rowcount
    return neu


def falsch_gesperrte_freigeben() -> int:
    """Kanäle, die nach der alten (zu scharfen) Köder-Regel gesperrt wurden, obwohl sie überwiegend echte Spielfilme
    haben, wieder freigeben und ihre bereits gefundenen Filme aus dem Archiv neu einsortieren (ohne YouTube-Abruf)."""
    ids = [r["channel_id"] for r in db.rows(
        "SELECT channel_id FROM videothek_kanaele WHERE gesperrt=1 AND grund='Köder-Titel' "
        "AND (filmkanal=1 OR koeder <= 2 * erkannt)")]
    # „keine erkennbaren Spielfilme“ – aber Nachprüfungen wurden früher doppelt gezählt: echte Filmzahl nachzählen
    with db.tx() as conn:
        for k in conn.execute("SELECT channel_id FROM videothek_kanaele WHERE gesperrt=1 "
                              "AND grund='keine erkennbaren Spielfilme'").fetchall():
            echt = conn.execute("SELECT COUNT(*) FROM videos WHERE channel_id=? AND status='videothek' AND format='film'",
                                (k["channel_id"],)).fetchone()[0]
            if echt < KANAL_UNERKANNT_MAX:
                conn.execute("UPDATE videothek_kanaele SET filme=0, erkannt=0 WHERE channel_id=?", (k["channel_id"],))
                ids.append(k["channel_id"])
    if not ids:
        return 0
    marken = ",".join("?" * len(ids))
    with db.tx() as conn:
        conn.execute(f"UPDATE videothek_kanaele SET gesperrt=0, grund=NULL, seit=NULL WHERE channel_id IN ({marken})", ids)
    details = [dict(r) for r in db.rows(
        f"""SELECT video_id, channel_id, channel_title, title, description, published_at, duration_s, embeddable,
                   blocked_here, live, views, thumbnail, lang FROM videos v
            WHERE channel_id IN ({marken}) AND status='videothek'
              AND NOT EXISTS (SELECT 1 FROM videothek_filme f WHERE f.video_id=v.video_id)
              AND NOT EXISTS (SELECT 1 FROM videothek_beiwerk b WHERE b.video_id=v.video_id)""", ids)]
    return aufnehmen(details, "wiederhergestellt")


# --------------------------------------------------------------------------- Suche

def _anzahl(sql: str, args: tuple = ()) -> int:
    return db.one(sql, args)["n"]


def _ruhend() -> set[str]:
    grenze = (db.now() - timedelta(days=SUCH_RUHE_TAGE)).isoformat(timespec="seconds")
    return {r["query"] for r in db.rows("SELECT query FROM videothek_suchen WHERE ts >= ?", (grenze,))}


def naechste_suche() -> dict | None:
    """Was als Nächstes gesucht wird: Vorspänne zuerst (wenige reichen), dann Filme; Trailer passend zu den Filmjahren."""
    ruhe = _ruhend()
    filme = _anzahl("SELECT COUNT(*) AS n FROM videothek_filme")
    vorspann = _anzahl("SELECT COUNT(*) AS n FROM videothek_beiwerk WHERE art='vorspann'")
    film_q = next((q for q in FILM_SUCHEN if q not in ruhe), None)
    grenze = (db.now() - timedelta(hours=NEU_ABSTAND_H)).isoformat(timespec="seconds")
    if filme >= 20 and not db.one("SELECT 1 AS x FROM videothek_suchen WHERE query=? AND ts >= ?",
                                  (f"neu: {NEU_SUCHE}", grenze)):
        return {"art": "film", "query": NEU_SUCHE, "duration": "long", "order": "date", "log": f"neu: {NEU_SUCHE}"}
    if filme < 20 and film_q:                   # erst ein paar Filme ins Regal, dann das Beiwerk
        return {"art": "film", "query": film_q, "duration": "long"}
    if vorspann < VORSPANN_ZIEL:
        q = next((q for q in VORSPANN_SUCHEN if q not in ruhe), None)
        if q:
            return {"art": "vorspann", "query": q, "duration": None}
    if _anzahl("SELECT COUNT(*) AS n FROM videothek_beiwerk WHERE art='werbung'") < WERBUNG_ZIEL:
        q = next((q for q in WERBUNG_SUCHEN if q not in ruhe), None)
        if q:
            return {"art": "werbung", "query": q, "duration": None}
    # Trailer: Jahre der Filme, zu denen es noch keine zwei Trailer (± 2 Jahre) gibt – ab 6 Filmen im Regal
    if filme >= 6:
        jahre = [r["jahr"] for r in db.rows("SELECT jahr, COUNT(*) AS n FROM videothek_filme WHERE jahr IS NOT NULL "
                                            "GROUP BY jahr ORDER BY n DESC")]
        for j in jahre:
            if _anzahl("SELECT COUNT(*) AS n FROM videothek_beiwerk WHERE art='trailer' AND jahr BETWEEN ? AND ?",
                       (j - 2, j + 2)) >= 2:
                continue
            q = next((t.format(jahr=j) for t in TRAILER_SUCHEN if t.format(jahr=j) not in ruhe), None)
            if q:
                trailer_plan = {"art": "trailer", "query": q, "duration": "short"}
                break
        else:
            trailer_plan = None
    else:
        trailer_plan = None
    film_plan = {"art": "film", "query": film_q, "duration": "long"} if film_q else None
    if trailer_plan and (not film_plan or random.random() < 0.4):    # Filme haben Vorrang, Trailer nebenher
        return trailer_plan
    return film_plan


WUNSCH_ABSTAND_MIN = 15         # Wunsch-Suchen: kürzerer Abstand als die Regalpflege (zählen aber zum Tageslimit)
WUNSCH_VERSUCHE = 3              # so viele Anläufe (verschiedene Formulierungen, je einen Tag Abstand)
WUNSCH_PAUSE_H = 24
WUNSCH_OFFEN_MAX = 30            # mehr offene Wünsche werden nicht angenommen
WUNSCH_FORMEN = ["{b} ganzer Film deutsch", "{b} Film deutsch", "{b} Spielfilm deutsch"]


def _such_norm(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFD", t or "")
    t = "".join(c for c in t if unicodedata.category(c) != "Mn").replace("ß", "ss").lower()
    return " ".join(re.findall(r"[a-z0-9]+", t))


def _wunsch_trifft(begriff: str, f: dict) -> bool:
    text = " " + _such_norm(" ".join(x for x in (f.get("titel"), f.get("regie"), f.get("darsteller"), f.get("rollen")) if x)) + " "
    return all(w in text for w in begriff.split())


def wunsch_merken(text: str) -> dict:
    """Erfolglose Suche im Regal merken; der nächste Suchlauf sucht gezielt auf YouTube danach."""
    anzeige = " ".join((text or "").split())[:60]
    begriff = _such_norm(anzeige)
    if len(begriff) < 3:
        return {"gemerkt": False, "grund": "zu kurz"}
    if any(_wunsch_trifft(begriff, f) for f in regal()):
        return {"gemerkt": False, "grund": "steht schon im Regal"}
    alt = db.one("SELECT * FROM videothek_wuensche WHERE begriff=?", (begriff,))
    if alt and not alt["erledigt"]:
        return {"gemerkt": True, "neu": False}
    if not alt and _anzahl("SELECT COUNT(*) AS n FROM videothek_wuensche WHERE erledigt IS NULL") >= WUNSCH_OFFEN_MAX:
        return {"gemerkt": False, "grund": "zu viele offene Wünsche"}
    with db.tx() as conn:
        conn.execute("INSERT INTO videothek_wuensche (begriff, anzeige, erstellt) VALUES (?,?,?) ON CONFLICT(begriff) DO UPDATE "
                     "SET anzeige=excluded.anzeige, erstellt=excluded.erstellt, versuche=0, letzte_suche=NULL, neu=0, "
                     "erledigt=NULL, ergebnis=NULL", (begriff, anzeige, db.now_iso()))
    return {"gemerkt": True, "neu": True}


def wuensche() -> list[dict]:
    return db.rows("SELECT anzeige, erstellt, versuche, letzte_suche, neu, erledigt, ergebnis FROM videothek_wuensche "
                   "ORDER BY erledigt IS NOT NULL, erstellt DESC LIMIT 50")


def wuensche_pruefen() -> int:
    """Offene Wünsche abhaken, sobald ein passender Film im Regal steht (oder alle Versuche erfolglos waren)."""
    offen = db.rows("SELECT * FROM videothek_wuensche WHERE erledigt IS NULL")
    if not offen:
        return 0
    filme = regal()
    n = 0
    with db.tx() as conn:
        for w in offen:
            hit = next((f for f in filme if _wunsch_trifft(w["begriff"], f)), None)
            if hit:
                conn.execute("UPDATE videothek_wuensche SET erledigt=?, ergebnis=? WHERE begriff=?",
                             (db.now_iso(), f"gefunden: {hit['titel']}", w["begriff"]))
                n += 1
            elif w["versuche"] >= WUNSCH_VERSUCHE and w["letzte_suche"] and \
                    db.now() - db.parse_ts(w["letzte_suche"]) >= timedelta(hours=WUNSCH_PAUSE_H):
                conn.execute("UPDATE videothek_wuensche SET erledigt=?, ergebnis=? WHERE begriff=?",
                             (db.now_iso(), "nichts gefunden (kein vollständiger deutscher Film auf YouTube)", w["begriff"]))
                n += 1
    return n


def _naechster_wunsch() -> dict | None:
    grenze = (db.now() - timedelta(hours=WUNSCH_PAUSE_H)).isoformat(timespec="seconds")
    w = db.one("SELECT * FROM videothek_wuensche WHERE erledigt IS NULL AND versuche < ? AND "
               "(letzte_suche IS NULL OR letzte_suche < ?) ORDER BY versuche, erstellt LIMIT 1", (WUNSCH_VERSUCHE, grenze))
    if not w:
        return None
    q = WUNSCH_FORMEN[w["versuche"] % len(WUNSCH_FORMEN)].format(b=w["anzeige"])
    return {"art": "film", "query": q, "duration": "long", "log": f"wunsch: {q}", "wunsch": w["begriff"]}


def _suche_faellig(wunsch: bool = False) -> bool:
    letzte = db.one("SELECT MAX(ts) AS ts FROM videothek_suchen WHERE art != 'kanal'")["ts"]
    heute = (db.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    if _anzahl("SELECT COUNT(*) AS n FROM videothek_suchen WHERE art != 'kanal' AND ts >= ?", (heute,)) >= SUCHEN_PRO_TAG:
        return False
    if not letzte:
        return True
    duenn = _anzahl("SELECT COUNT(DISTINCT wikidata) AS n FROM videothek_filme WHERE wikidata IS NOT NULL") < REGAL_ZIEL
    abstand = WUNSCH_ABSTAND_MIN if wunsch else SUCHE_ABSTAND_AUFBAU_MIN if duenn else SUCHE_ABSTAND_MIN
    return db.now() - db.parse_ts(letzte) >= timedelta(minutes=abstand)


def suchen(youtube) -> str | None:
    """Eine fällige Videothek-Suche ausführen (vom Hintergrunddienst aufgerufen)."""
    plan = _naechster_wunsch()               # gemerkte Wünsche aus dem Regal haben Vorrang
    if not (plan and _suche_faellig(wunsch=True)):
        if not _suche_faellig():
            return None
        plan = naechste_suche()
    if not plan:
        return None
    treffer, neu, fehler = 0, 0, None
    try:
        ids = youtube.search_ids(plan["query"], 50, None, plan.get("order"), plan["duration"])
        treffer = len(ids)
        # schon Abgespeichertes nicht noch einmal abrufen
        bekannt = {r["video_id"] for r in db.rows(
            "SELECT video_id FROM videothek_filme UNION SELECT video_id FROM videothek_beiwerk")}
        ids = [i for i in ids if i not in bekannt]
        if ids:
            neu = aufnehmen(youtube.video_details(ids), f"videothek:{plan['art']}:{plan['query']}")
    except youtube.YouTubeError as e:
        fehler = str(e)
        raise
    finally:
        with db.tx() as conn:
            conn.execute("INSERT INTO videothek_suchen (ts, art, query, treffer, neu, fehler) VALUES (?,?,?,?,?,?)",
                         (db.now_iso(), plan["art"], plan.get("log") or plan["query"], treffer, neu, fehler))
            if plan.get("wunsch"):
                conn.execute("UPDATE videothek_wuensche SET versuche=versuche+1, letzte_suche=?, neu=neu+? WHERE begriff=?",
                             (db.now_iso(), neu, plan["wunsch"]))
    return f"Videothek: „{plan['query']}“ – {treffer} Treffer, {neu} neu"


# --------------------------------------------------------------------------- Wikidata / Cover

_letzter_abruf = [0.0]
_pause_bis = [0.0]
ABRUF_ABSTAND_S = 2.5            # Wikimedia höflich behandeln: höchstens knapp eine Anfrage pro Sekunde


def _hole(url: str, timeout: float = 12) -> bytes:
    warte = _letzter_abruf[0] + ABRUF_ABSTAND_S - time.time()
    if warte > 0:
        time.sleep(warte)
    _letzter_abruf[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 429:        # gedrosselt: so lange Ruhe, wie Wikimedia verlangt (mindestens 2 Minuten)
            try:
                warte = int(e.headers.get("Retry-After") or 0)
            except ValueError:
                warte = 0
            _pause_bis[0] = time.time() + max(120, warte)
        raise


def _wd(params: dict) -> dict:
    return json.loads(_hole("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({**params, "format": "json"})))


def _werte(ent: dict, prop: str) -> list:
    out = []
    for c in ent.get("claims", {}).get(prop, []):
        v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
        if v is not None:
            out.append(v)
    return out


def _wd_jahr(ent: dict) -> int | None:
    jahre = [int(v["time"][1:5]) for v in _werte(ent, "P577") if isinstance(v, dict) and v.get("time", "")[1:5].isdigit()]
    return min(jahre) if jahre else None


# Länge nur grob vergleichen: TV-Fassungen sind geschnitten, Vor- oder Abspann fehlen, Director's Cuts sind länger,
# PAL läuft 4 % schneller. Nur ein krasser Widerspruch (Zusammenschnitt, Doppelfilm) zählt gegen einen Treffer.
LAENGE_MIN_ANTEIL = 0.65
LAENGE_MAX_ANTEIL = 1.4
# Unerkanntes, das vor dieser Regeländerung geprüft wurde, wird einmal neu abgeglichen
ABGLEICH_REGELSTAND = "2026-12-02T21:30:00+00:00"
GENRE_REGELSTAND = "2026-12-03T17:00:00+00:00"   # ältere Einordnungen werden erneuert (ab 15:00 Regie/Besetzung, ab 17:00 Bewertung)
BESETZUNG_MAX = 6                # so viele Hauptdarsteller merken (für die Suche)
GENRE_PRO_TAKT = 4


def laenge_passt(dauer_s: int | None, wd_min: float | None) -> bool | None:
    """None = nicht vergleichbar (eine Länge fehlt), sonst ob die YouTube-Länge grob zur offiziellen passt."""
    if not dauer_s or not wd_min:
        return None
    return LAENGE_MIN_ANTEIL * wd_min * 60 <= dauer_s <= LAENGE_MAX_ANTEIL * wd_min * 60


def unerkannte_neu_pruefen() -> int:
    """Filme, die nach älteren (strengeren) Regeln nicht erkannt wurden, noch einmal in die Warteschlange stellen."""
    with db.tx() as conn:
        return conn.execute("UPDATE videothek_filme SET abgeglichen=NULL, nachpruefung=1 WHERE wikidata IS NULL "
                            "AND abgeglichen IS NOT NULL AND abgeglichen < ?", (ABGLEICH_REGELSTAND,)).rowcount


def _wd_dauer_min(ent: dict) -> float | None:
    for v in _werte(ent, "P2047"):
        try:
            return float(v["amount"])
        except (KeyError, TypeError, ValueError):
            pass
    return None


def wikidata_treffer(titel: str, jahr: int | None, dauer_s: int | None, suche=None, holen=None,
                     zusatz: str = "", jahr_fest: bool = False) -> dict | None:
    """jahr_fest: das Jahr stand in Klammern im Titel („Casino (1995)“) – dann kein Rückfall auf andere Jahre."""
    """Den Film in Wikidata finden – nur wenn er eindeutig passt (Jahr ±1, sonst Titel + grob passende Länge)."""
    suche = suche or (lambda t: [{"id": r["title"], "label": "", "description": r.get("snippet", "")} for r in _wd(
        {"action": "query", "list": "search", "srsearch": f"{t} {WD_FILMFILTER}", "srlimit": 10}).get("query", {}).get("search", [])])
    holen = holen or (lambda ids: _wd({"action": "wbgetentities", "ids": "|".join(ids),
                                       "props": "claims|sitelinks|labels", "languages": "de|en"}).get("entities", {}))
    # mit Jahr gesucht findet „Casino 1995“ den richtigen unter vielen gleichnamigen Filmen
    z = f" {zusatz}" if zusatz else ""
    for anfrage in ([f"{titel} {jahr}{z}", f"{titel}{z}"] if jahr else [f"{titel}{z}"]):
        kand = suche(anfrage)
        if not kand:
            continue
        ents = holen([k["id"] for k in kand])
        treffer = _waehle(kand, ents, titel, jahr, dauer_s)
        if treffer is None and jahr and not jahr_fest:
            treffer = _waehle(kand, ents, titel, None, dauer_s, streng=True)
        if treffer:
            return treffer
    return None


def _norm(t: str) -> str:
    return re.sub(r"[\W_]+", "", (t or "").casefold())


def _titel_passt(titel: str, namen: set[str], locker: bool = False) -> bool:
    """„Nightcrawler“ passt zu „Nightcrawler – Jede Nacht hat ihren Preis“; „Puls“ nicht zu „Heißblütig – Kaltblütig“.
    locker (Jahr stimmt schon): der Titel darf auch nur ein Teil des Namens sein („Die schmutzige Wahrheit“)."""
    t = _norm(titel)
    if len(t) < 2:
        return False
    for n in map(_norm, namen):
        if n == t or n.startswith(t) or t.startswith(n) and len(n) >= 4:
            return True
        if locker and len(t) >= 6 and (t in n or n in t):
            return True
    return False


def _waehle(kand: list, ents: dict, titel: str, jahr: int | None, dauer_s: int | None, streng: bool = False) -> dict | None:
    for k in kand:
        ent = ents.get(k["id"]) or {}
        klassen = {v.get("id") for v in _werte(ent, "P31") if isinstance(v, dict)}
        if not klassen & FILM_KLASSEN and (streng or "film" not in (k.get("description") or "").lower()):
            continue
        if "Q5" in klassen:
            continue
        wj, wd = _wd_jahr(ent), _wd_dauer_min(ent)
        labels = ent.get("labels", {})
        label = (labels.get("de") or labels.get("en") or {}).get("value") or k.get("label", "")
        namen = {(labels.get(sp) or {}).get("value", "").casefold() for sp in ("de", "en")} - {""}
        laenge_ok = laenge_passt(dauer_s, wd)
        namen = namen or {label.casefold()}
        if jahr:      # Jahr ±1 und der Titel muss sich wiederfinden (auch mit deutschem Untertitel)
            ok = wj is not None and abs(wj - jahr) <= 1 and _titel_passt(titel, namen, locker=True)
        elif streng:
            ok = _titel_passt(titel, namen) and laenge_ok is True      # Rückfall nur, wenn auch die Länge passt
        else:         # ohne Jahr: Titel und – falls bekannt – Länge
            ok = _titel_passt(titel, namen) and laenge_ok is not False
        if ok:
            return {"id": k["id"], "label": label, "jahr": wj, "ent": ent}
    return None


def _labels(ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    ents = _wd({"action": "wbgetentities", "ids": "|".join(ids[:40]), "props": "labels", "languages": "de|en"}).get("entities", {})
    return {i: (e.get("labels", {}).get("de") or e.get("labels", {}).get("en") or {}).get("value", "") for i, e in ents.items()}


def _cover_url(ent: dict) -> str | None:
    links = ent.get("sitelinks", {})
    # englische Wikipedia zuerst: dort ist das Seitenbild meist das Kinoplakat, in der deutschen oft nur der Schriftzug
    for wiki, host in (("enwiki", "en"), ("dewiki", "de")):
        titel = (links.get(wiki) or {}).get("title")
        if not titel:
            continue
        data = json.loads(_hole(f"https://{host}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "prop": "pageimages", "titles": titel, "pithumbsize": 400, "pilicense": "any",
             "redirects": 1, "format": "json"})))
        for p in data.get("query", {}).get("pages", {}).values():
            src = (p.get("thumbnail") or {}).get("source")
            if src:
                return src
    return None


# --------------------------------------------------------------------------- TMDB: deutsche Plakate
# „This product uses the TMDB API but is not endorsed or certified by TMDB.“ Der Schlüssel steht nur in
# config.local.json (vom Nutzer in den Einstellungen eingetragen) und wird nie ausgegeben.

def tmdb_aktiv() -> bool:
    return bool(load_config().get("tmdb_api_key"))


def _tmdb(pfad: str, params: dict | None = None) -> dict:
    key = load_config().get("tmdb_api_key", "")
    params = dict(params or {})
    kopf = {"User-Agent": UA, "Accept": "application/json"}
    if key.startswith("eyJ"):            # Lesezugriffs-Token (v4) statt API-Schlüssel (v3)
        kopf["Authorization"] = f"Bearer {key}"
    else:
        params["api_key"] = key
    url = TMDB_API + pfad + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(urllib.request.Request(url, headers=kopf), timeout=12) as r:
        return json.loads(r.read())


DEUTSCH = ("de", "de-wiki")      # Plakat-Sprachen, die als deutsch gelten
PLAKAT_NACHSCHAU_TAGE = 30       # ohne deutsches Plakat: monatlich nachsehen, ob inzwischen eines da ist
PLAKAT_NACHSCHAU_PRO_TAKT = 6
HOCHFORMAT_MIN = 1.25            # Wikipedia-Bild nur als Plakat, wenn es deutlich höher als breit ist (kein Schriftzug/Szenenbild)


def tmdb_plakat_mit_sprache(wikidata_id: str, ent: dict | None = None,
                            tid: int | str | None = None) -> tuple[str | None, str | None]:
    """(URL, Sprache) des besten TMDB-Plakats: deutsch, sonst ohne Sprachangabe, sonst englisch, sonst Hauptplakat."""
    tid = tid or next((v for v in _werte(ent or {}, "P4947") if isinstance(v, str)), None)
    if not tid and wikidata_id.startswith("Q"):
        res = _tmdb(f"find/{wikidata_id}", {"external_source": "wikidata_id"}).get("movie_results") or []
        tid = res[0]["id"] if res else None
    if not tid:
        return None, None
    plakate = _tmdb(f"movie/{tid}/images", {"include_image_language": "de,null,en"}).get("posters") or []
    # deutsch vor schriftlos vor englisch – lieber ein englisches Kinoplakat als gar keins
    for sprache, name in (("de", "de"), (None, "ohne"), ("en", "en")):
        passend = [b for b in plakate if b.get("iso_639_1") == sprache and b.get("file_path")]
        if passend:
            passend.sort(key=lambda b: (-(b.get("vote_average") or 0), -(b.get("vote_count") or 0)))
            return TMDB_BILD + passend[0]["file_path"], name
    # sonst das Hauptplakat des Films (egal welche Sprache)
    haupt = _tmdb(f"movie/{tid}", {"language": "de-DE"}).get("poster_path")
    return (TMDB_BILD + haupt, "haupt") if haupt else (None, None)


def tmdb_plakat(wikidata_id: str, ent: dict | None = None, tid: int | str | None = None) -> str | None:
    """Deutsches Plakat (sonst eines ohne Schrift, sonst englisch) zum Film – nur die URL."""
    return tmdb_plakat_mit_sprache(wikidata_id, ent, tid)[0]


def dewiki_plakat(wikidata_id: str, ent: dict | None = None) -> str | None:
    """Plakat aus der deutschen Wikipedia – nur wenn das Seitenbild Hochformat hat (sonst ist es meist Schriftzug
    oder Szenenbild). Für Filme, zu denen TMDB kein deutsches Plakat hat."""
    if not wikidata_id.startswith("Q") or time.time() < _pause_bis[0]:
        return None
    if ent is None or "sitelinks" not in ent:
        ent = _wd({"action": "wbgetentities", "ids": wikidata_id, "props": "sitelinks"}).get("entities", {}).get(wikidata_id, {})
    titel = ((ent.get("sitelinks") or {}).get("dewiki") or {}).get("title")
    if not titel:
        return None
    data = json.loads(_hole("https://de.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "prop": "pageimages", "titles": titel, "pithumbsize": 400, "pilicense": "any",
         "redirects": 1, "format": "json"})))
    for seite in data.get("query", {}).get("pages", {}).values():
        b = seite.get("thumbnail") or {}
        if b.get("source") and (b.get("height") or 0) >= HOCHFORMAT_MIN * (b.get("width") or 10 ** 6):
            return b["source"]
    return None


def bestes_plakat(wikidata_id: str, ent: dict | None = None, tid=None) -> tuple[str | None, str | None]:
    """Deutsch zuerst: TMDB deutsch → deutsche Wikipedia (Hochformat) → TMDB ohne Sprache/englisch/Hauptplakat."""
    url, sprache = tmdb_plakat_mit_sprache(wikidata_id, ent, tid) if tmdb_aktiv() else (None, None)
    if sprache != "de":
        try:
            de = dewiki_plakat(wikidata_id, ent)
        except Exception:
            de = None
        if de:
            return de, "de-wiki"
    return url, sprache


def _tmdb_regie(d: dict) -> str | None:
    """Regie aus den TMDB-Credits (append_to_response=credits)."""
    namen = []
    for c in (d.get("credits") or {}).get("crew") or []:
        if c.get("job") == "Director" and c.get("name") and c["name"] not in namen:
            namen.append(c["name"])
    return ", ".join(namen[:3]) or None


def _tmdb_werte(d: dict) -> dict:
    """Bewertung bei TMDB (0–10, Stimmen) und die IMDb-Nummer (für die IMDb-Note aus deren Datensatz)."""
    w = {"imdb_id": d.get("imdb_id") or None}
    if d.get("vote_count"):
        w.update(tmdb_note=round(float(d.get("vote_average") or 0), 1), tmdb_stimmen=int(d["vote_count"]))
    return w


def _tmdb_besetzung(d: dict) -> tuple[str | None, str | None]:
    """Hauptdarsteller und ihre Rollennamen (z. B. Schimanski) aus den TMDB-Credits."""
    cast = sorted((d.get("credits") or {}).get("cast") or [], key=lambda c: c.get("order", 99))[:BESETZUNG_MAX]
    namen = [c["name"] for c in cast if c.get("name")]
    rollen = [c["character"] for c in cast if c.get("character")]
    return ", ".join(namen) or None, ", ".join(rollen) or None


def tmdb_treffer(titel: str, jahr: int | None, dauer_s: int | None, jahr_fest: bool = False) -> dict | None:
    """Zweite Quelle, wenn Wikidata den Film nicht kennt: TMDB-Filmsuche (deutsche Titel, Laufzeit, Genres, FSK).
    Dieselben Regeln wie bei Wikidata: Jahr ±1 und Titel – sonst exakter Titel und grob passende Laufzeit."""
    def kandidaten(mit_jahr: bool) -> list[dict]:
        params = {"query": titel, "language": "de-DE", "include_adult": "false"}
        if mit_jahr:
            params["year"] = jahr
        return (_tmdb("search/movie", params).get("results") or [])[:8]

    def details(tid) -> dict:
        return _tmdb(f"movie/{tid}", {"language": "de-DE", "append_to_response": "release_dates,credits"})

    def namen(k: dict) -> set[str]:
        return {(k.get("title") or "").casefold(), (k.get("original_title") or "").casefold()} - {""}

    def k_jahr(k: dict) -> int | None:
        return int(k["release_date"][:4]) if (k.get("release_date") or "")[:4].isdigit() else None

    gewaehlt = None
    if jahr:
        for k in kandidaten(True) + kandidaten(False):
            kj = k_jahr(k)
            if kj and abs(kj - jahr) <= 1 and _titel_passt(titel, namen(k), locker=True):
                gewaehlt = details(k["id"])
                break
    if gewaehlt is None and (not jahr or not jahr_fest):
        for k in kandidaten(False):           # ohne (oder mit falschem Upload-)Jahr: Titel exakt + Laufzeit muss passen
            if _titel_passt(titel, namen(k)):
                d = details(k["id"])
                if laenge_passt(dauer_s, d.get("runtime")):
                    gewaehlt = d
                    break
    if not gewaehlt:
        return None
    fsk = None
    for land in (gewaehlt.get("release_dates") or {}).get("results") or []:
        if land.get("iso_3166_1") == "DE":
            fsk = next((_fsk("fsk " + r["certification"]) for r in land.get("release_dates") or []
                        if (r.get("certification") or "").isdigit()), None)
    return {"id": f"tmdb:{gewaehlt['id']}", "tid": gewaehlt["id"], "label": gewaehlt.get("title") or titel,
            "jahr": k_jahr(gewaehlt), "fsk": fsk,
            "genre": genre_waehlen([g.get("name", "") for g in gewaehlt.get("genres") or []]),
            "genres": [g.get("name", "") for g in gewaehlt.get("genres") or []], "regie": _tmdb_regie(gewaehlt),
            "besetzung": _tmdb_besetzung(gewaehlt), "werte": _tmdb_werte(gewaehlt)}


def _cover_ablegen(video_id: str, url: str, alt: str | None = None) -> str:
    endung = ".png" if url.lower().split("?")[0].endswith(".png") else ".jpg"
    datei = f"{video_id}{endung}"
    (cover_ordner() / datei).write_bytes(_hole(url))
    if alt and alt != datei:
        try:
            (cover_ordner() / alt).unlink()
        except OSError:
            pass
    return datei


def tmdb_takt() -> int:
    """Schon erkannte Filme mit deutschem Plakat nachrüsten (nur mit TMDB-Schlüssel)."""
    if not tmdb_aktiv():
        return 0
    n = 0
    for f in db.rows("SELECT video_id, wikidata, cover_datei FROM videothek_filme WHERE "
                     "(wikidata LIKE 'Q%' AND cover_tmdb IS NULL) OR (wikidata IS NOT NULL AND wikidata != '' "
                     "AND COALESCE(cover_datei, '') = '' AND (cover_tmdb IS NULL OR cover_tmdb < ?)) "
                     "ORDER BY aufgenommen LIMIT ?", (PLAKAT_REGELSTAND, TMDB_PRO_TAKT)):
        felder: dict = {"cover_tmdb": db.now_iso()}
        try:
            wid = f["wikidata"]
            url, sprache = tmdb_plakat_mit_sprache(wid, tid=wid[5:] if wid.startswith("tmdb:") else None)
            if url:
                felder.update(cover_datei=_cover_ablegen(f["video_id"], url, f["cover_datei"]), cover_quelle=url,
                              cover_sprache=sprache, cover_sprache_stand=db.now_iso())
                n += 1
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):     # Schlüssel ungültig: nichts markieren, später erneut
                print("TMDB: Schlüssel wird nicht angenommen")
                return n
        except Exception as e:
            print(f"TMDB {f['video_id']}: {type(e).__name__}")
            return n
        with db.tx() as conn:
            conn.execute(f"UPDATE videothek_filme SET {', '.join(k + '=?' for k in felder)} WHERE video_id=?",
                         (*felder.values(), f["video_id"]))
    return n


def plakat_nachschau(anzahl: int = PLAKAT_NACHSCHAU_PRO_TAKT) -> int:
    """Filme mit Cover, aber ohne deutsches Plakat: nachsehen, ob es inzwischen eines gibt (TMDB deutsch oder deutsche
    Wikipedia). Ein vorhandenes Cover wird nur durch ein deutsches ersetzt. Gibt die Zahl der Ersetzten zurück."""
    grenze = (db.now() - timedelta(days=PLAKAT_NACHSCHAU_TAGE)).isoformat(timespec="seconds")
    n = 0
    for f in db.rows("SELECT video_id, wikidata, cover_datei, cover_sprache FROM videothek_filme WHERE wikidata IS NOT NULL "
                     "AND wikidata != '' AND COALESCE(cover_datei, '') != '' AND (cover_sprache IS NULL OR "
                     "(cover_sprache NOT IN ('de', 'de-wiki') AND (cover_sprache_stand IS NULL OR cover_sprache_stand < ?))) "
                     "ORDER BY cover_sprache IS NOT NULL, aufgenommen LIMIT ?", (grenze, anzahl)):
        wid = f["wikidata"]
        try:
            url, sprache = bestes_plakat(wid, tid=wid[5:] if wid.startswith("tmdb:") else None)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return n
            url, sprache = None, None
        except Exception as e:           # Netz o. Ä.: beim nächsten Mal
            print(f"Plakat-Nachschau {f['video_id']}: {type(e).__name__}")
            return n
        felder = {"cover_sprache_stand": db.now_iso()}
        if url and sprache in DEUTSCH:
            felder.update(cover_datei=_cover_ablegen(f["video_id"], url, f["cover_datei"]), cover_quelle=url, cover_sprache=sprache)
            n += 1
        elif f["cover_sprache"] is None:
            felder["cover_sprache"] = sprache or "unbekannt"     # bisheriges Cover bleibt
        with db.tx() as conn:
            conn.execute(f"UPDATE videothek_filme SET {', '.join(k + '=?' for k in felder)} WHERE video_id=?",
                         (*felder.values(), f["video_id"]))
    return n


def cover_ordner():
    p = db.db_path().parent / "videothek_cover"
    p.mkdir(parents=True, exist_ok=True)
    return p


def abgleichen(video_id: str, nur_tmdb: bool = False) -> bool:
    """Einen Film mit Wikidata abgleichen und das Cover ablegen. Gibt True zurück, wenn er gefunden wurde.
    nur_tmdb (Wikimedia bremst gerade): nur TMDB fragen; nicht Gefundenes bleibt offen für Wikidata später."""
    f = db.one("SELECT * FROM videothek_filme WHERE video_id=?", (video_id,))
    if not f:
        return False
    gefunden = False
    felder: dict = {"abgeglichen": db.now_iso()}
    try:
        reihe = reihe_von(f["yt_titel"])
        fest = bool(re.search(r"[(\[]\s*(?:19[2-9]\d|20[0-2]\d)\s*[)\]]", f["yt_titel"] or ""))
        t = None if nur_tmdb else wikidata_treffer(f["titel"], f["jahr"], f["dauer_s"], zusatz=reihe or "", jahr_fest=fest)
        if t:
            gefunden = True
            ent = t["ent"]
            genre_ids = [v["id"] for v in _werte(ent, "P136") if isinstance(v, dict)][:6]
            fsk_ids = [v["id"] for v in _werte(ent, "P1981") if isinstance(v, dict)][:1]
            regie_ids = [v["id"] for v in _werte(ent, "P57") if isinstance(v, dict)][:3]
            cast_ids = [v["id"] for v in _werte(ent, "P161") if isinstance(v, dict)][:BESETZUNG_MAX]
            lab = _labels(genre_ids + fsk_ids + regie_ids + cast_ids)
            felder["regie"] = ", ".join(lab[i] for i in regie_ids if lab.get(i)) or f["regie"]
            felder["darsteller"] = ", ".join(lab[i] for i in cast_ids if lab.get(i)) or f["darsteller"]
            genre = genre_waehlen([lab.get(i, "") for i in genre_ids])
            felder["genre_quelle"] = "wikidata: " + ", ".join(lab.get(i, "") for i in genre_ids if lab.get(i))
            felder["genre_stand"] = None if tmdb_aktiv() else GENRE_REGELSTAND   # mit TMDB: Note & Co. nachholen
            imdb = next((v for v in _werte(ent, "P345") if isinstance(v, str) and v.startswith("tt")), None)
            if imdb:
                felder["imdb_id"] = imdb
            fsk = _fsk(lab.get(fsk_ids[0], "")) if fsk_ids else None
            titel = t["label"] or f["titel"]
            if reihe and reihe.lower() not in titel.lower():
                titel = f"{reihe}: {titel}"
            felder.update(titel=titel, wikidata=t["id"], jahr=t["jahr"] or f["jahr"],
                          genre=genre or f["genre"] or ("Krimi" if reihe else None), fsk=fsk if fsk is not None else f["fsk"])
            url, sprache = None, None
            try:                             # deutsches Plakat bevorzugt (TMDB, dann deutsche Wikipedia)
                url, sprache = bestes_plakat(t["id"], ent)
                if tmdb_aktiv():
                    felder["cover_tmdb"] = db.now_iso()
            except Exception as e:
                print(f"Plakat {video_id}: {type(e).__name__}")
            if not url:
                url, sprache = _cover_url(ent), "wiki"
            if url:
                felder.update(cover_datei=_cover_ablegen(video_id, url, f["cover_datei"]), cover_quelle=url,
                              cover_sprache=sprache, cover_sprache_stand=db.now_iso())
        elif tmdb_aktiv():          # Wikidata kennt ihn nicht → TMDB als zweite Quelle
            tt = tmdb_treffer(f["titel"], f["jahr"], f["dauer_s"], jahr_fest=fest)
            if tt:
                gefunden = True
                titel = tt["label"]
                if reihe and reihe.lower() not in titel.lower():
                    titel = f"{reihe}: {titel}"
                felder.update(titel=titel, wikidata=tt["id"], jahr=tt["jahr"] or f["jahr"],
                              genre=tt["genre"] or f["genre"] or ("Krimi" if reihe else None),
                              genre_quelle="tmdb: " + ", ".join(tt["genres"]), genre_stand=GENRE_REGELSTAND,
                              regie=tt["regie"] or f["regie"], darsteller=tt["besetzung"][0] or f["darsteller"],
                              rollen=tt["besetzung"][1] or f["rollen"], **{k: v for k, v in tt["werte"].items() if v},
                              fsk=tt["fsk"] if tt["fsk"] is not None else f["fsk"], cover_tmdb=db.now_iso())
                url, sprache = tmdb_plakat_mit_sprache(tt["id"], tid=tt["tid"])
                if url:
                    felder.update(cover_datei=_cover_ablegen(video_id, url, f["cover_datei"]), cover_quelle=url,
                                  cover_sprache=sprache, cover_sprache_stand=db.now_iso())
    except Exception as e:      # Netz weg o. Ä.: später erneut (abgeglichen bleibt leer)
        print(f"Videothek-Abgleich {video_id}: {type(e).__name__}: {e}")
        return False
    if nur_tmdb and not gefunden:
        return False
    with db.tx() as conn:
        conn.execute(f"UPDATE videothek_filme SET {', '.join(k + '=?' for k in felder)} WHERE video_id=?",
                     (*felder.values(), video_id))
        felder_n = {"filme": 0 if f["nachpruefung"] else 1, "erkannt": int(gefunden)}
        conn.execute("UPDATE videothek_filme SET nachpruefung=0 WHERE video_id=?", (video_id,))
        _kanal_zaehlen(conn, f["kanal_id"], f["kanal"], **felder_n)
    return gefunden


_abgleich_sperre = threading.Lock()
_tmdb_versucht: set[str] = set()     # während einer Wikimedia-Pause schon bei TMDB vergeblich gesucht


def abgleich_takt(anzahl: int = 1) -> int:
    """Die nächsten noch ungeprüften Filme abgleichen. Gibt zurück, wie viele geprüft wurden (erkannt oder nicht).
    Bremst Wikimedia gerade (429-Pause), geht es mit TMDB allein weiter."""
    wd_pause = time.time() < _pause_bis[0]
    if (wd_pause and not tmdb_aktiv()) or not _abgleich_sperre.acquire(blocking=False):
        return 0
    try:
        n = 0
        for r in db.rows("SELECT f.video_id FROM videothek_filme f LEFT JOIN videothek_kanaele k ON k.channel_id=f.kanal_id "
                         "WHERE f.abgeglichen IS NULL AND COALESCE(k.gesperrt, 0)=0 ORDER BY f.aufgenommen LIMIT ?",
                         (anzahl + (len(_tmdb_versucht) if wd_pause else 0),)):
            if wd_pause:
                if r["video_id"] in _tmdb_versucht:
                    continue
                if not abgleichen(r["video_id"], nur_tmdb=True):
                    _tmdb_versucht.add(r["video_id"])
            elif time.time() < _pause_bis[0]:
                break
            else:
                abgleichen(r["video_id"])
                _tmdb_versucht.discard(r["video_id"])
            n += 1
            if n >= anzahl:
                break
        if not wd_pause:
            _tmdb_versucht.clear()
        return n
    finally:
        _abgleich_sperre.release()


def _quell_genres(f) -> tuple[list[str], str, str | None, str | None, str | None] | None:
    """Genre-Etiketten und Regie der Quelle zu einem erkannten Film: TMDB (deutsche Namen, Hauptgenre zuerst), sonst Wikidata."""
    wid = f["wikidata"] or ""
    if tmdb_aktiv():
        tid = wid[5:] if wid.startswith("tmdb:") else None
        if not tid and wid.startswith("Q"):
            res = _tmdb(f"find/{wid}", {"external_source": "wikidata_id"}).get("movie_results") or []
            tid = res[0]["id"] if res else None
        if tid:
            d = _tmdb(f"movie/{tid}", {"language": "de-DE", "append_to_response": "credits"})
            namen = [g.get("name", "") for g in d.get("genres") or []]
            if namen:
                return (namen, "tmdb", _tmdb_regie(d), *_tmdb_besetzung(d), _tmdb_werte(d))
    if wid.startswith("Q") and time.time() >= _pause_bis[0]:
        ent = _wd({"action": "wbgetentities", "ids": wid, "props": "claims", "languages": "de|en"}).get("entities", {}).get(wid, {})
        ids = [v["id"] for v in _werte(ent, "P136") if isinstance(v, dict)][:6]
        r_ids = [v["id"] for v in _werte(ent, "P57") if isinstance(v, dict)][:3]
        c_ids = [v["id"] for v in _werte(ent, "P161") if isinstance(v, dict)][:BESETZUNG_MAX]
        lab = _labels(ids + r_ids + c_ids) if ids or r_ids or c_ids else {}
        namen = [lab[i] for i in ids if lab.get(i)]
        regie = ", ".join(lab[i] for i in r_ids if lab.get(i)) or None
        if namen or regie:
            imdb = next((v for v in _werte(ent, "P345") if isinstance(v, str) and v.startswith("tt")), None)
            return namen, "wikidata", regie, ", ".join(lab[i] for i in c_ids if lab.get(i)) or None, None, {"imdb_id": imdb}
    return None


def genre_takt(anzahl: int = GENRE_PRO_TAKT) -> int:
    """Erkannte Filme mit alter Genre-Einordnung neu einordnen. Gibt zurück, wie viele dran waren."""
    if not tmdb_aktiv() and time.time() < _pause_bis[0]:
        return 0
    n = 0
    for f in db.rows("SELECT video_id, wikidata, yt_titel, genre, regie, darsteller, rollen FROM videothek_filme WHERE wikidata IS NOT NULL "
                     "AND wikidata != '' AND (genre_stand IS NULL OR genre_stand < ?) ORDER BY aufgenommen LIMIT ?",
                     (GENRE_REGELSTAND, anzahl)):
        try:
            q = _quell_genres(f)
        except Exception as e:                # Netz o. Ä.: beim nächsten Mal
            print(f"Genre {f['video_id']}: {type(e).__name__}")
            break
        if q and q[0]:
            genre, quelle = genre_waehlen(q[0]), f"{q[1]}: " + ", ".join(q[0])
        else:
            genre, quelle = None, None
        genre = genre or genre_aus_text(f["yt_titel"] or "") or ("Krimi" if reihe_von(f["yt_titel"]) else None)
        regie = (q[2] if q else None) or f["regie"]
        darsteller = (q[3] if q else None) or f["darsteller"]
        rollen = (q[4] if q else None) or f["rollen"]
        werte = {k: v for k, v in ((q[5] if q and len(q) > 5 else None) or {}).items() if v}
        with db.tx() as conn:
            conn.execute("UPDATE videothek_filme SET genre=?, genre_quelle=?, genre_stand=?, regie=?, darsteller=?, rollen=? "
                         "WHERE video_id=?", (genre, quelle, GENRE_REGELSTAND, regie, darsteller, rollen, f["video_id"]))
            if werte:
                conn.execute(f"UPDATE videothek_filme SET {', '.join(k + '=?' for k in werte)} WHERE video_id=?",
                             (*werte.values(), f["video_id"]))
        n += 1
    return n


# --------------------------------------------------------------------------- IMDb-Bewertungen
# IMDb stellt die Bewertungen aller Titel als täglich aktualisierte Datei bereit (frei für private, nicht-kommerzielle
# Nutzung). Einmal am Tag laden (~7 MB), dann ohne weitere Abfragen über die IMDb-Nummer zuordnen.
IMDB_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
IMDB_NEU_LADEN_S = 24 * 3600
IMDB_ABSTAND_S = 3600            # so oft die Noten neu zuordnen (neue Filme), früher nur wenn neue Nummern offen sind
IMDB_OFFEN_ABSTAND_S = 300
_imdb_zuletzt = [0.0]


def imdb_datei():
    return db.db_path().parent / "imdb_ratings.tsv.gz"


def _imdb_laden() -> None:
    ziel = imdb_datei()
    tmp = ziel.with_suffix(".part")
    req = urllib.request.Request(IMDB_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=180) as r, open(tmp, "wb") as out:
        while True:
            block = r.read(1 << 16)
            if not block:
                break
            out.write(block)
    os.replace(tmp, ziel)


def imdb_takt(jetzt: float | None = None) -> int:
    """IMDb-Noten zuordnen. Gibt die Zahl der aktualisierten Filme zurück (0 = nichts zu tun / noch nicht dran)."""
    jetzt = jetzt or time.time()
    offen = _anzahl("SELECT COUNT(*) AS n FROM videothek_filme WHERE imdb_id IS NOT NULL AND imdb_note IS NULL")
    seit = jetzt - _imdb_zuletzt[0]
    if seit < IMDB_OFFEN_ABSTAND_S or (seit < IMDB_ABSTAND_S and not offen):
        return 0
    _imdb_zuletzt[0] = jetzt
    gesucht: dict[str, list[str]] = {}
    for r in db.rows("SELECT video_id, imdb_id FROM videothek_filme WHERE imdb_id IS NOT NULL"):
        gesucht.setdefault(r["imdb_id"], []).append(r["video_id"])
    if not gesucht:
        return 0
    datei = imdb_datei()
    if not datei.exists() or jetzt - datei.stat().st_mtime > IMDB_NEU_LADEN_S:
        try:
            _imdb_laden()
        except Exception as e:           # ohne Netz: mit der alten Datei weiter (falls vorhanden)
            print(f"IMDb-Bewertungen: {type(e).__name__}")
            if not datei.exists():
                return 0
    neu = []
    with gzip.open(datei, "rt", encoding="utf-8") as f:
        for zeile in f:
            tid = zeile[:zeile.find("\t")]
            if tid in gesucht:
                teile = zeile.rstrip("\n").split("\t")
                try:
                    note, stimmen = float(teile[1]), int(teile[2])
                except (IndexError, ValueError):
                    continue
                neu += [(note, stimmen, vid) for vid in gesucht[tid]]
    with db.tx() as conn:
        conn.executemany("UPDATE videothek_filme SET imdb_note=?, imdb_stimmen=? WHERE video_id=?", neu)
    return len(neu)


def abgleich_dauerlauf(stopp: threading.Event | None = None) -> None:
    """Eigener Hintergrund-Faden: gleicht laufend ab (höchstens ABGLEICH_PRO_MIN pro Minute), ohne die Programmplanung
    und Eilmeldungen aufzuhalten. Die Abrufbremse (_hole) und die 429-Pause gelten weiter."""
    stopp = stopp or threading.Event()
    while not stopp.is_set():
        start = time.time()
        try:
            n = abgleich_takt()
        except Exception as e:           # ohne Netz o. Ä.: später erneut
            print(f"Videothek-Abgleich: {type(e).__name__}")
            n = 0
        try:
            g = genre_takt()             # nebenher: alte Genre-Einordnungen erneuern (~1 Film/s, dann Ruhe)
        except Exception as e:
            print(f"Genre-Einordnung: {type(e).__name__}")
            g = 0
        try:
            imdb_takt()                  # IMDb-Noten (einmal am Tag laden, stündlich zuordnen)
        except Exception as e:
            print(f"IMDb-Bewertungen: {type(e).__name__}")
        if g and not n:
            stopp.wait(5)
            continue
        stopp.wait(max(60 / ABGLEICH_PRO_MIN - (time.time() - start), 0) if n else ABGLEICH_RUHE_S)


def kanal_takt(youtube) -> str | None:
    """Filmkanäle Seite für Seite durchgehen (1 Einheit je 50 Uploads), danach einmal am Tag nur die neueste Seite."""
    letzte = db.one("SELECT MAX(ts) AS ts FROM videothek_suchen WHERE art='kanal'")["ts"]
    if letzte and (db.now() - db.parse_ts(letzte)).total_seconds() < KANAL_SEITE_ABSTAND_S:
        return None
    heute = (db.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    if _anzahl("SELECT COUNT(*) AS n FROM videothek_suchen WHERE art='kanal' AND ts >= ?", (heute,)) >= KANAL_SEITEN_PRO_TAG:
        return None
    neu_grenze = (db.now() - timedelta(hours=KANAL_NEU_ABSTAND_H)).isoformat(timespec="seconds")
    k = db.one("""SELECT * FROM videothek_kanaele WHERE filmkanal=1 AND gesperrt=0
                  AND (durchsucht IS NULL OR zuletzt IS NULL OR zuletzt < ?)
                  ORDER BY (durchsucht IS NOT NULL), (seite IS NULL), COALESCE(zuletzt, '') LIMIT 1""", (neu_grenze,))
    if not k:
        return None
    seite = k["seite"] if k["durchsucht"] is None else None     # durchgesehen: nur die neueste Seite
    treffer, neu, fehler, naechste = 0, 0, None, None
    try:
        ids, naechste = youtube.uploads_seite(k["channel_id"], seite)
        treffer = len(ids)
        bekannt = {r["video_id"] for r in db.rows(
            "SELECT video_id FROM videothek_filme UNION SELECT video_id FROM videothek_beiwerk")}
        ids = [i for i in ids if i not in bekannt]
        if ids:
            neu = aufnehmen(youtube.video_details(ids), f"videothek:kanal:{k['channel_id']}")
    except youtube.YouTubeError as e:
        fehler = str(e)
        raise
    finally:
        with db.tx() as conn:
            conn.execute("INSERT INTO videothek_suchen (ts, art, query, treffer, neu, fehler) VALUES (?, 'kanal', ?,?,?,?)",
                         (db.now_iso(), f"kanal:{k['channel_id']}:{k['seiten'] + 1}", treffer, neu, fehler))
            if fehler is None:
                fertig = k["durchsucht"] is not None or naechste is None
                conn.execute("UPDATE videothek_kanaele SET seite=?, seiten=seiten+1, zuletzt=?, durchsucht=? WHERE channel_id=?",
                             (None if fertig else naechste, db.now_iso(),
                              k["durchsucht"] or (db.now_iso() if naechste is None else None), k["channel_id"]))
    return f"Videothek: Filmkanal {k['name'] or k['channel_id']} – {treffer} Uploads, {neu} neu"


def filmkanaele_suchen(youtube) -> str | None:
    """Kanäle der bekannten Filmanbieter (FILMKANAL_NAMEN) einmalig suchen und als Filmkanal vormerken."""
    if not hasattr(youtube, "search_channels"):
        return None
    for name in FILMKANAL_NAMEN:
        q = f"kanalname:{name}"
        if db.one("SELECT 1 AS x FROM videothek_suchen WHERE art='kanalname' AND query=? AND fehler IS NULL", (q,)):
            continue
        treffer, neu, fehler = 0, 0, None
        try:
            kanaele = [k for k in youtube.search_channels(name, 10) if _such_norm(name) in _such_norm(k["title"])]
            treffer = len(kanaele)
            with db.tx() as conn:
                for k in kanaele:
                    neu += conn.execute("INSERT INTO videothek_kanaele (channel_id, name, filmkanal) VALUES (?,?,1) "
                                        "ON CONFLICT(channel_id) DO NOTHING", (k["channel_id"], k["title"])).rowcount
                    conn.execute("UPDATE videothek_kanaele SET filmkanal=1 WHERE channel_id=? AND gesperrt=0",
                                 (k["channel_id"],))
        except youtube.YouTubeError as e:
            fehler = str(e)
            raise
        finally:
            with db.tx() as conn:
                conn.execute("INSERT INTO videothek_suchen (ts, art, query, treffer, neu, fehler) VALUES (?, 'kanalname', ?,?,?,?)",
                             (db.now_iso(), q, treffer, neu, fehler))
        return f"Videothek: Kanäle von {name} – {treffer} gefunden, {neu} neu"
    return None


def takt(youtube) -> str | None:
    meldung = filmkanaele_suchen(youtube)
    if meldung:
        return meldung
    meldung = suchen(youtube)
    meldung = kanal_takt(youtube) or meldung        # Abgleich läuft im eigenen Faden (abgleich_dauerlauf)
    tmdb_takt()
    plakat_nachschau()
    wuensche_pruefen()
    return meldung


# --------------------------------------------------------------------------- Regal und Abspielen

def regal() -> list[dict]:
    """Was im Regal steht: nur Filme, die Wikidata eindeutig als Spielfilm kennt (keine Klick-Köder-Uploads),
    jeder Film einmal, nach Genre und Titel sortiert wie in einer Videothek."""
    rows = db.rows("""SELECT f.video_id, f.titel, f.jahr, f.genre, f.fsk, f.regie, f.darsteller, f.rollen, f.imdb_note, f.imdb_stimmen, f.tmdb_note, f.tmdb_stimmen, f.imdb_id, f.cover_sprache, f.cover_datei, f.wikidata, v.thumbnail, v.views
                      FROM videothek_filme f JOIN videos v ON v.video_id=f.video_id
                      WHERE f.wikidata IS NOT NULL AND v.embeddable=1 AND v.blocked_here=0
                        AND COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar')
                      ORDER BY (f.cover_datei IS NULL), v.views DESC""")
    # Doppelte Uploads: derselbe Film, auch wenn er einmal über Wikidata (Q…) und einmal über TMDB erkannt wurde –
    # die IMDb-Nummer verbindet beide. Der erste (mit Cover, meistgesehen) bleibt.
    gesehen: set[str] = set()
    einmal = []
    for r in rows:
        schluessel = {r["wikidata"]} | ({r["imdb_id"]} if r["imdb_id"] else set())
        if schluessel & gesehen:
            continue
        gesehen |= schluessel
        einmal.append(r)
    rows = einmal
    rows.sort(key=lambda r: ((r["genre"] or "~"), r["titel"].casefold()))
    return [{"id": r["video_id"], "titel": r["titel"], "jahr": r["jahr"], "genre": r["genre"], "fsk": r["fsk"], "regie": r["regie"],
             "darsteller": r["darsteller"], "rollen": r["rollen"], "imdb": r["imdb_note"], "imdb_stimmen": r["imdb_stimmen"],
             "tmdb": r["tmdb_note"], "tmdb_stimmen": r["tmdb_stimmen"], "cover_de": r["cover_sprache"] in DEUTSCH,
             "cover": f"/api/videothek/cover?id={r['video_id']}" if r["cover_datei"] else None,
             "bild": (r["thumbnail"] or "").replace("mqdefault", "hqdefault") or None} for r in rows]


ZUFALL_MIN_NOTE = 6.5
ZUFALL_MIN_STIMMEN = 50          # weniger Stimmen: die Note sagt noch nichts
ZUFALL_NICHT = re.compile(r"(?i)doku|dokumentation|documentary|reportage|making.?of")
# Interessen aus dem Sehverhalten → passende Film-Genres
ZUFALL_GENRES = {"comedy": ("Komödie",), "true_crime": ("Krimi", "Thriller"), "recht_justiz": ("Krimi", "Drama"),
                 "investigativ": ("Thriller", "Krimi"), "militaergeschichte": ("Krieg",), "kalter_krieg": ("Krieg", "Thriller"),
                 "antike": ("Abenteuer",), "anime_sci_fi": ("Science-Fiction", "Animation", "Fantasy"),
                 "wissenschaft": ("Science-Fiction",), "ki_technik": ("Science-Fiction",), "games": ("Action", "Fantasy"),
                 "weltpolitik": ("Drama",), "us_politik": ("Drama", "Thriller")}


def _note(f: dict) -> float | None:
    if f.get("imdb") is not None and (f.get("imdb_stimmen") or 0) >= ZUFALL_MIN_STIMMEN:
        return f["imdb"]
    if f.get("tmdb") is not None and (f.get("tmdb_stimmen") or 0) >= ZUFALL_MIN_STIMMEN:
        return f["tmdb"]
    return None


def zufall() -> dict | None:
    """Taste ZUFALL: ein Spielfilm aus dem Regal (keine Serie, keine Doku), Note ab 6,5, noch nicht gesehen –
    Genres, die zu deinen Interessen und den bisher gesehenen Filmen passen, kommen öfter dran."""
    from . import sehverzeichnis
    from .profile import compute
    filme = regal()
    gesehen = set(sehverzeichnis.gesehen(db.rows))
    gesehen |= {r["video_id"] for r in db.rows("SELECT video_id FROM videothek_filme WHERE gespielt > 0")}
    gewicht: dict[str, float] = {}
    try:
        w = compute().weights
    except Exception:
        w = {}
    for thema, genres in ZUFALL_GENRES.items():
        for g in genres:
            gewicht[g] = gewicht.get(g, 0.0) + (w.get(thema) or 0.0) / len(genres)
    for f in filme:
        if f["id"] in gesehen and f["genre"]:
            gewicht[f["genre"]] = gewicht.get(f["genre"], 0.0) + 0.5
    pool, gew = [], []
    for f in filme:
        note = _note(f)
        if (f["id"] in gesehen or note is None or note < ZUFALL_MIN_NOTE or not f["genre"]
                or ZUFALL_NICHT.search(f["titel"] or "")):
            continue
        pool.append(f)
        gew.append((1.0 + gewicht.get(f["genre"], 0.0)) * (note - 6.0))
    if not pool:
        return None
    f = random.choices(pool, weights=gew)[0]
    return {"id": f["id"], "titel": f["titel"], "jahr": f["jahr"], "genre": f["genre"], "note": _note(f)}


def verlorene_cover_freigeben() -> int:
    """Beim Start: Steht ein Cover in der Datenbank, die Datei fehlt aber (anderer Datenordner, Windows-Virtualisierung,
    von Hand gelöscht), wird es wieder als „ohne Cover“ geführt – die Takte laden es dann neu."""
    ordner = cover_ordner()
    vorhanden = {p.name for p in ordner.iterdir()}
    filme = [r["video_id"] for r in db.rows("SELECT video_id, cover_datei FROM videothek_filme WHERE cover_datei IS NOT NULL")
             if r["cover_datei"] not in vorhanden]
    try:
        staffeln = [(r["schluessel"], r["staffel"]) for r in db.rows(
            "SELECT schluessel, staffel, datei FROM serien_cover WHERE datei IS NOT NULL") if r["datei"] not in vorhanden]
    except Exception:                          # Serien-Tabelle gibt es erst nach dem ersten Serien-Lauf
        staffeln = []
    if filme or staffeln:
        neu_abgleichen = not tmdb_aktiv()      # ohne TMDB kommt das Plakat nur über den Wikidata-Abgleich
        with db.tx() as conn:
            for vid in filme:
                conn.execute("UPDATE videothek_filme SET cover_datei=NULL, cover_tmdb=NULL"
                             + (", abgeglichen=NULL" if neu_abgleichen else "") + " WHERE video_id=?", (vid,))
            for k, st in staffeln:
                conn.execute("UPDATE serien_cover SET datei=NULL, stand=NULL WHERE schluessel=? AND staffel=?", (k, st))
    return len(filme) + len(staffeln)


def cover_datei(video_id: str):
    r = db.one("SELECT cover_datei FROM videothek_filme WHERE video_id=?", (video_id,))
    if not r or not r["cover_datei"]:
        return None
    # nur ein schlichter Dateiname im Cover-Ordner; kein resolve(): unter Windows kann der Ordner umgeleitet sein
    # (App-Virtualisierung), dann zeigte resolve() auf einen anderen Pfad und jedes Cover wäre „nicht gefunden“
    name = r["cover_datei"]
    if not re.fullmatch(r"[\w.-]+", name) or name.startswith("."):
        return None
    p = cover_ordner() / name
    return p if p.is_file() else None


def _wenig_gespielt(rows: list[dict], n: int) -> list[dict]:
    random.shuffle(rows)
    rows.sort(key=lambda r: r["gespielt"])
    return rows[:n]


def beiwerk(film: dict) -> list[dict]:
    """Vorspann (passende FSK, sonst irgendeiner) und zwei Trailer aus der Zeit des Films."""
    ausfall = ('nicht abspielbar', 'nicht mehr verfügbar')
    basis = ("SELECT b.* FROM videothek_beiwerk b JOIN videos v ON v.video_id=b.video_id WHERE b.art=? "
             "AND v.embeddable=1 AND v.blocked_here=0 AND COALESCE(v.exclude_reason,'') NOT IN (?,?)")
    vor = db.rows(basis, ("vorspann", *ausfall))
    passend = [r for r in vor if film.get("fsk") is not None and r["fsk"] == film["fsk"]]
    out = _wenig_gespielt(passend or vor, 1)
    trailer = db.rows(basis, ("trailer", *ausfall))
    jahr = film.get("jahr")
    gewaehlt: list[dict] = []
    for spanne in ((2, 5, 10) if jahr else ()):
        nah = [r for r in trailer if r["jahr"] and abs(r["jahr"] - jahr) <= spanne and r not in gewaehlt]
        gewaehlt += _wenig_gespielt(nah, 2 - len(gewaehlt))
        if len(gewaehlt) >= 2:
            break
    if len(gewaehlt) < 2:
        rest = [r for r in trailer if r not in gewaehlt]
        gewaehlt += _wenig_gespielt(rest, 2 - len(gewaehlt))
    return out + gewaehlt


def werbung(sekunden: float) -> list[dict]:
    """90er-Werbung für eine Lücke von `sekunden`: am liebsten ein Zusammenschnitt, der allein reicht (er wird
    abgebrochen, sobald die nächste Sendung beginnt), sonst mehrere hintereinander. Wenig Gespieltes zuerst.
    → [{video_id, start_s, laenge_s}]"""
    alle = db.rows("SELECT b.video_id, b.gespielt, v.duration_s FROM videothek_beiwerk b JOIN videos v ON v.video_id=b.video_id "
                   "WHERE b.art='werbung' AND v.embeddable=1 AND v.blocked_here=0 "
                   "AND COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar')")
    out: list[dict] = []
    rest = float(sekunden)
    frei = sorted(alle, key=lambda r: (r["gespielt"], random.random()))
    while rest >= 20 and frei:
        lang = [r for r in frei if (r["duration_s"] or 0) >= rest]
        r = lang[0] if lang else max(frei, key=lambda r: r["duration_s"] or 0)
        frei.remove(r)
        dauer = float(r["duration_s"] or 0)
        laenge = min(dauer, rest)
        # mittendrin einsteigen, damit nicht jedes Mal dieselben Spots kommen
        start = random.uniform(0, dauer - laenge) if dauer - laenge > 60 else 0.0
        out.append({"video_id": r["video_id"], "start_s": round(start), "laenge_s": round(laenge)})
        rest -= laenge
    return out


def gespielt(video_ids: list[str]) -> None:
    with db.tx() as conn:
        for vid in video_ids:
            conn.execute("UPDATE videothek_filme SET gespielt=gespielt+1 WHERE video_id=?", (vid,))
            conn.execute("UPDATE videothek_beiwerk SET gespielt=gespielt+1 WHERE video_id=?", (vid,))


def verfuegbarkeit_pruefen(youtube) -> int:
    """Beim Start: alle Videothek-Links bei YouTube nachfragen (1 Einheit je 50) und Verschwundenes entfernen –
    gelöscht, privat, nicht mehr einbettbar oder hier gesperrt."""
    ids = [r["video_id"] for r in db.rows("SELECT video_id FROM videothek_filme UNION SELECT video_id FROM videothek_beiwerk")]
    if not ids:
        return 0
    da = {d["video_id"]: d for d in youtube.video_details(ids)}
    weg = [i for i in ids if not (da.get(i) and da[i]["embeddable"] and not da[i]["blocked_here"])]
    if not weg:
        return 0
    dateien = [r["cover_datei"] for r in db.rows(
        f"SELECT cover_datei FROM videothek_filme WHERE cover_datei IS NOT NULL AND video_id IN ({','.join('?' * len(weg))})", weg)]
    with db.tx() as conn:
        for vid in weg:
            conn.execute("DELETE FROM videothek_filme WHERE video_id=?", (vid,))
            conn.execute("DELETE FROM videothek_beiwerk WHERE video_id=?", (vid,))
            conn.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason='nicht mehr verfügbar', last_checked=? "
                         "WHERE video_id=?", (db.now_iso(), vid))
    for name in dateien:
        try:
            (cover_ordner() / name).unlink()
        except OSError:
            pass
    return len(weg)


def stand() -> dict:
    return {"filme": _anzahl("SELECT COUNT(*) AS n FROM videothek_filme"),
            "erkannt": _anzahl("SELECT COUNT(DISTINCT wikidata) AS n FROM videothek_filme WHERE wikidata IS NOT NULL"),
            "offen": _anzahl("SELECT COUNT(*) AS n FROM videothek_filme WHERE abgeglichen IS NULL"),
            "gesperrte_kanaele": _anzahl("SELECT COUNT(*) AS n FROM videothek_kanaele WHERE gesperrt=1"),
            "tmdb": tmdb_aktiv(),
            "deutsche_plakate": _anzahl("SELECT COUNT(*) AS n FROM videothek_filme WHERE cover_quelle LIKE '%image.tmdb.org%'"),
            "filmkanaele": _anzahl("SELECT COUNT(*) AS n FROM videothek_kanaele WHERE filmkanal=1 AND gesperrt=0"),
            "mit_cover": _anzahl("SELECT COUNT(*) AS n FROM videothek_filme WHERE cover_datei IS NOT NULL"),
            "vorspann": _anzahl("SELECT COUNT(*) AS n FROM videothek_beiwerk WHERE art='vorspann'"),
            "trailer": _anzahl("SELECT COUNT(*) AS n FROM videothek_beiwerk WHERE art='trailer'")}


# --------------------------------------------------------------------------- KI am Regal

KI_SYSTEM = """Du bist ein erfahrener Videothekar, der Film- und Fernsehgeschichte liebt, und plauderst am Regal.
Antworte nur als JSON: {"text": "..."}
Keine Inhaltsangabe! Erzähl etwas, das den Film in seine Zeit stellt – den Blickwinkel gibt dir die Anfrage vor:
die Zeit, in der er entstand (was damals los war, wie man Filme sah), die Schauspieler (wo man sie sonst kannte,
was aus ihnen wurde), die Regie, wie er im Kino lief oder wann und wie er im Fernsehen gezeigt wurde, das Genre
damals, Synchronisation, Videotheken und VHS. Höchstens ein Halbsatz dazu, worum es grob geht – nie Spoiler.
Deutsch, du-Form, 3 bis 5 kurze Sätze, im Plauderton. Nutze nur gesichertes Wissen und die gegebenen Angaben;
erfinde keine Anekdoten, Zahlen, Preise oder Zitate. Weißt du zum vorgegebenen Blickwinkel nichts Sicheres,
nimm einen anderen, über den du Sicheres weißt – oder erzähl allgemein Verlässliches über das Jahr bzw. das
Genre zu der Zeit. Keine Werbesprache, keine Links, keine Emojis."""
KI_BLICKWINKEL = ["die Zeit, in der der Film entstand", "die Schauspieler", "die Regie", "Kino damals",
                  "der Film im Fernsehen", "das Genre in dieser Zeit", "Videothek und VHS-Zeit"]
_KI_TEXTE: dict[str, str] = {}
KI_VERSUCHE = 3


def ki_text(video_id: str) -> str | None:
    """Ein paar Sätze der KI zum Film (gemerkt, solange der Server läuft). None ohne KI oder bei Fehler."""
    if video_id in _KI_TEXTE:
        return _KI_TEXTE[video_id]
    f = db.one("""SELECT f.titel, f.jahr, f.genre, f.fsk, f.regie, f.darsteller, f.rollen, f.imdb_note, f.dauer_s,
                         v.title AS yt_titel, v.description FROM videothek_filme f JOIN videos v ON v.video_id=f.video_id
                  WHERE f.video_id=?""", (video_id,))
    if not f:
        return None
    from . import llm
    angaben = {k: f[k] for k in ("titel", "jahr", "genre", "fsk", "regie", "darsteller", "rollen") if f[k]}
    if f["imdb_note"]:
        angaben["imdb_note"] = f["imdb_note"]
    if f["dauer_s"]:
        angaben["laenge_min"] = round(f["dauer_s"] / 60)
    angaben["youtube_titel"] = f["yt_titel"]
    angaben["blickwinkel"] = random.choice(KI_BLICKWINKEL)
    beschreibung = re.sub(r"https?://\S+", "", f["description"] or "").strip()[:1200]
    if beschreibung:
        angaben["beschreibung_des_uploads"] = beschreibung
    text = None
    for _ in range(KI_VERSUCHE):           # das Modell liefert ab und zu kein sauberes JSON: noch einmal fragen
        r = llm.chat_json(KI_SYSTEM, json.dumps(angaben, ensure_ascii=False), timeout=90)
        text = r.get("text") if isinstance(r, dict) else None
        if isinstance(text, str) and text.strip():
            break
    if not isinstance(text, str) or not text.strip():
        return None
    text = re.sub(r"https?://\S+", "", text).strip()[:1200]
    _KI_TEXTE[video_id] = text
    return text

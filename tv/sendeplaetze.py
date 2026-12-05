"""Feste Sendeplätze: Spielfilme zu festen Zeiten (je Sender versetzt, sonst 10:00, 16:00, 20:30, 22:00, 0:00) und einmal am Tag eine
Serienfolge zur gleichen Zeit – jeweils passend zum Sender (sender.json: „filme“, „film_zeiten“, „serie“).

Die Plätze werden für die nächsten 24 Stunden vorgemerkt (der Film steht damit schon in der Programmvorschau);
die Planung (planner.fill) setzt die Sendung pünktlich an ihren Platz und füllt die Zeit davor passend auf.
Jugendschutz wie im Fernsehen: tagsüber und um 20:30 höchstens FSK 12, ab 22 Uhr FSK 16, ab 23 Uhr FSK 18.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, time, timedelta, timezone

from . import db, sehverzeichnis

FILM_ZEITEN = ("10:00", "16:00", "20:30", "22:00", "00:00")
FILM_MIN_S = 60 * 60
FILM_MAX_S = 200 * 60
# ein gezeigter Film kommt nicht wieder – erst wenn alle passenden Filme liefen (dann der am längsten nicht gezeigte)
VORLAUF = timedelta(minutes=3)   # so früh darf der Platz beginnen, wenn die Sendung davor früher endet
VERSPAETUNG_MAX = timedelta(minutes=20)   # später als das: Platz fällt aus (die Sendung davor lief zu lange)
FRUEH_MAX = timedelta(minutes=12)          # passt nichts mehr davor: so viel früher darf er anfangen
LEER_NEU = timedelta(hours=1)    # kein passender Film/keine Folge: nach einer Stunde noch einmal versuchen
UNBEKANNT_HART = ("Horror", "Thriller", "Krieg", "Action")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sendeplaetze (
    sender      TEXT NOT NULL,
    beginn      TEXT NOT NULL,          -- geplanter Beginn (ISO, UTC)
    art         TEXT NOT NULL,          -- spielfilm | serie
    video_id    TEXT,
    titel       TEXT,
    info        TEXT,                   -- JSON: Jahr/Genre bzw. Serie/Staffel/Folge
    status      TEXT NOT NULL,          -- vorgemerkt | leer | ausgelassen
    stand       TEXT NOT NULL,
    PRIMARY KEY (sender, beginn, art)
);
"""


def init(conn) -> None:
    conn.executescript(SCHEMA)


def _uhrzeit(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def fsk_grenze(beginn: datetime) -> int:
    h = beginn.astimezone().hour
    if h >= 23 or h < 6:
        return 18
    if h >= 22:
        return 16
    return 12


def film_fsk(f: dict) -> int:
    if f.get("fsk") is not None:
        return int(f["fsk"])
    return 16 if (f.get("genre") or "") in UNBEKANNT_HART else 12


def zeiten(prof: dict) -> list[tuple[str, time]]:
    out = []
    if prof.get("filme"):
        out += [("spielfilm", _uhrzeit(z)) for z in prof.get("film_zeiten") or FILM_ZEITEN]
    serie = prof.get("serie")
    if isinstance(serie, dict) and serie.get("zeit"):
        out.append(("serie", _uhrzeit(serie["zeit"])))
    return out


def termine(prof: dict, von: datetime, bis: datetime) -> list[tuple[str, datetime]]:
    """Alle Plätze des Senders zwischen von und bis (Ortszeit-Uhrzeiten, als aware datetimes)."""
    out = []
    lv = von.astimezone()
    tag = lv.date() - timedelta(days=1)
    while tag <= bis.astimezone().date():
        for art, z in zeiten(prof):
            dt = datetime.combine(tag, z).astimezone()
            if von <= dt <= bis:
                out.append((art, dt))
        tag += timedelta(days=1)
    return sorted(out, key=lambda x: x[1])


# Taste PROGRAMM: was bisher geplant war, wird eine Weile gemieden (Video-ID → bis, Unix-Zeit; nur im Speicher)
GEMIEDEN_H = 12
_gemieden: dict[str, float] = {}


def meiden(video_ids, stunden: float = GEMIEDEN_H) -> None:
    import time as _t
    bis = _t.time() + stunden * 3600
    for v in video_ids:
        if v:
            _gemieden[v] = bis


def gemieden() -> set[str]:
    import time as _t
    jetzt = _t.time()
    for v in [v for v, bis in _gemieden.items() if bis <= jetzt]:
        del _gemieden[v]
    return set(_gemieden)


def film_waehlen(prof: dict, beginn: datetime, besetzt: set[str], q=db.rows) -> dict | None:
    """Spielfilm für den Platz: Genre passt zum Sender, FSK zur Uhrzeit, lange nicht gezeigt, gut bewertet."""
    cfg = prof.get("filme") if isinstance(prof.get("filme"), dict) else {}
    genres = set(cfg["genres"]) if cfg.get("genres") else None
    abseits = float(cfg.get("abseits") or 0)        # Anteil Filme außerhalb der Fokus-Genres
    zuletzt = sehverzeichnis.gesehen(q)             # nur wirklich Gesehenes zählt
    gelaufen = set(zuletzt)
    besetzt = set(besetzt) | gemieden() | {r["video_id"] for r in q(   # schon im Programm: nicht noch einmal
        "SELECT video_id FROM program_schedule WHERE status IN ('laeuft','geplant')")}
    rows = db.rows(
        """SELECT f.video_id, f.titel, f.jahr, f.genre, f.fsk, f.wikidata, f.imdb_id, f.imdb_note, f.imdb_stimmen,
                  f.tmdb_note, f.tmdb_stimmen, v.duration_s
           FROM videothek_filme f JOIN videos v ON v.video_id=f.video_id
           WHERE f.wikidata IS NOT NULL AND v.embeddable=1 AND v.blocked_here=0
             AND COALESCE(v.exclude_reason,'') NOT IN ('nicht abspielbar','nicht mehr verfügbar')
             AND v.duration_s BETWEEN ? AND ?""", (FILM_MIN_S, FILM_MAX_S))
    werk_zuletzt: dict[str, str] = {}
    for f in rows:                                   # derselbe Film in anderem Upload zählt als gezeigt
        ts = "9999" if f["video_id"] in besetzt else zuletzt.get(f["video_id"])
        if ts is not None and (f["wikidata"] not in werk_zuletzt or ts > werk_zuletzt[f["wikidata"]]):
            werk_zuletzt[f["wikidata"]] = ts
    grenze = fsk_grenze(beginn)
    pool, wdh = [], []
    for f in rows:
        if f["video_id"] in besetzt:
            continue
        if genres is not None and (f["genre"] or "") not in genres:
            continue
        if film_fsk(f) > grenze:
            continue
        if f["wikidata"] in werk_zuletzt:
            if f["video_id"] in gelaufen and zuletzt[f["video_id"]] == werk_zuletzt[f["wikidata"]]:
                wdh.append(f)                         # Wiederholung nur mit dem Upload, der zuletzt lief
            continue
        pool.append(f)
    if not pool:
        # alle passenden Filme liefen schon: der am längsten nicht gezeigte kommt wieder
        frei = [f for f in wdh if werk_zuletzt[f["wikidata"]] != "9999"]
        if not frei:
            return None
        frei.sort(key=lambda f: werk_zuletzt[f["wikidata"]])
        return {**frei[0], "wiederholung": True}

    def wert(f):
        if f["imdb_note"] is not None and f["imdb_stimmen"]:
            return (f["imdb_stimmen"] * f["imdb_note"] + 2500 * 6.4) / (f["imdb_stimmen"] + 2500)
        if f["tmdb_note"] is not None and f["tmdb_stimmen"]:
            return (f["tmdb_stimmen"] * f["tmdb_note"] + 300 * 6.2) / (f["tmdb_stimmen"] + 300)
        return 5.8
    if abseits and genres is None:
        fokus = fokus_genres(q)
        drin = [f for f in pool if f["genre"] in fokus]
        draussen = [f for f in pool if f["genre"] not in fokus]
        if draussen and (not drin or random.random() < abseits):
            pool = draussen                       # ab und zu etwas anderes: ein Western, ein Musikfilm …
        elif drin:
            pool = drin
    pool.sort(key=wert, reverse=True)
    return random.choice(pool[:15])


# Welche Filmgenres zu deinen Interessen passen (Interessen-ID → Genres der Videothek)
INTERESSE_GENRES = {
    "true_crime": ("Krimi", "Thriller"), "bodycam": ("Krimi", "Action"), "investigativ": ("Thriller",),
    "kalter_krieg": ("Krieg", "Thriller"), "militaergeschichte": ("Krieg",), "ukraine": ("Krieg",),
    "ki_technik": ("Science-Fiction",), "wissenschaft": ("Science-Fiction",), "games_retro": ("Science-Fiction", "Action"),
    "comedy": ("Komödie",), "antike": ("Abenteuer",), "musik": ("Musik",), "musik_talente": ("Musik",),
}
FOKUS_GEWICHT_MIN = 0.6          # schwächere Interessen gehören nicht zum Fokus
FOKUS_GESEHEN_MIN = 2            # ein Genre, von dem du mindestens zwei Filme gesehen hast, gehört dazu


def fokus_genres(q=db.rows) -> set[str]:
    """Filmgenres in deinem Fokus: passend zu deinen stärkeren Interessen und zu den Filmen, die du gesehen hast."""
    fokus = {g for r in q("SELECT id, base_weight FROM interests WHERE active=1")
             if (r["base_weight"] or 0) >= FOKUS_GEWICHT_MIN for g in INTERESSE_GENRES.get(r["id"], ())}
    gesehen = sehverzeichnis.gesehen(q)
    zaehler: dict[str, int] = {}
    if gesehen:
        for r in q("SELECT video_id, genre FROM videothek_filme WHERE genre IS NOT NULL AND genre != ''"):
            if r["video_id"] in gesehen:
                zaehler[r["genre"]] = zaehler.get(r["genre"], 0) + 1
    return fokus | {g for g, n in zaehler.items() if n >= FOKUS_GESEHEN_MIN}


def film_titel(f: dict) -> str:
    return f["titel"] + (f" ({f['jahr']})" if f.get("jahr") else "")


def vormerken(prof: dict, jetzt: datetime | None = None) -> list[dict]:
    """Plätze der nächsten 24 Stunden anlegen (Film bzw. nächste Folge auswählen) und die offenen zurückgeben."""
    from . import freunde, serien
    jetzt = (jetzt or db.now()).astimezone(timezone.utc)      # gespeichert wird in UTC – Textvergleich
    mix = {} if prof.get("nur") else {t["beginn"].astimezone(timezone.utc).isoformat(timespec="seconds"): t
                                      for t in freunde.termine(prof["id"], jetzt - VERSPAETUNG_MAX, jetzt + timedelta(hours=24))}
    if not zeiten(prof) and not mix:
        return []
    da = {(r["beginn"], r["art"]): r for r in db.rows("SELECT * FROM sendeplaetze WHERE sender=? AND beginn >= ?",
                                                     (prof["id"], (jetzt - timedelta(hours=1)).isoformat(timespec="seconds")))}
    besetzt = {r["video_id"] for r in db.rows(
        "SELECT video_id FROM sendeplaetze WHERE status='vorgemerkt' AND art='spielfilm' AND beginn >= ? AND video_id IS NOT NULL",
        ((jetzt - timedelta(hours=4)).isoformat(timespec="seconds"),))}
    plaetze = termine(prof, jetzt - VERSPAETUNG_MAX, jetzt + timedelta(hours=24))
    plaetze = sorted(plaetze + [("freunde", t["beginn"]) for t in mix.values()], key=lambda x: x[1])   # Freundschafts-Mix
    gueltig = {(b.astimezone(timezone.utc).isoformat(timespec="seconds"), a) for a, b in plaetze}
    veraltet = [k for k, r in da.items() if r["status"] == "vorgemerkt" and k not in gueltig
                and db.parse_ts(k[0]) > jetzt]       # Uhrzeiten in sender.json geändert: alte Plätze fallen weg
    if veraltet:
        with db.tx() as conn:
            for b, a in veraltet:
                conn.execute("UPDATE sendeplaetze SET status='ausgelassen', stand=? WHERE sender=? AND beginn=? AND art=?",
                             (db.now_iso(), prof["id"], b, a))
                da[(b, a)] = {**da[(b, a)], "status": "ausgelassen"}
    for art, beginn in plaetze:
        key = (beginn.astimezone(timezone.utc).isoformat(timespec="seconds"), art)
        alt = da.get(key)
        if alt and not (alt["status"] == "leer" and jetzt - db.parse_ts(alt["stand"]) >= LEER_NEU):
            continue
        vid = titel = None
        info: dict = {}
        if art == "freunde":
            f = freunde.belegen(mix[key[0]], prof, besetzt)
            if f:
                vid, titel, info = f["video_id"], f["titel"], f["info"]
                besetzt.add(vid)
        elif art == "spielfilm":
            f = film_waehlen(prof, beginn, besetzt)
            if f:
                vid, titel = f["video_id"], film_titel(f)
                info = {"jahr": f["jahr"], "genre": f["genre"], "fsk": f["fsk"], "dauer_s": f["duration_s"],
                        "wiederholung": bool(f.get("wiederholung"))}
                besetzt.add(vid)
        else:
            if any(a == "serie" and d["status"] == "vorgemerkt" and db.parse_ts(b) > jetzt
                   for (b, a), d in da.items() if (b, a) != key):
                continue                              # nur die nächste Folge vormerken
            f = serien.naechste_folge(prof)
            if f:
                vid, titel = f["video_id"], serien.titel(f)
                info = {k: f[k] for k in ("schluessel", "name", "staffel", "folge", "dauer_s")}
        with db.tx() as conn:
            conn.execute("INSERT INTO sendeplaetze (sender, beginn, art, video_id, titel, info, status, stand) "
                         "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(sender, beginn, art) DO UPDATE SET video_id=excluded.video_id, "
                         "titel=excluded.titel, info=excluded.info, status=excluded.status, stand=excluded.stand",
                         (prof["id"], key[0], art, vid, titel, json.dumps(info, ensure_ascii=False),
                          "vorgemerkt" if vid else "leer", db.now_iso()))
        da[key] = {"beginn": key[0], "art": art, "status": "vorgemerkt" if vid else "leer"}
    return offen(prof, jetzt)


def offen(prof: dict, jetzt: datetime | None = None) -> list[dict]:
    """Vorgemerkte Plätze ab jetzt (abzüglich der erlaubten Verspätung), die noch nicht im Programm stehen."""
    jetzt = (jetzt or db.now()).astimezone(timezone.utc)
    rows = db.rows("SELECT * FROM sendeplaetze WHERE sender=? AND status='vorgemerkt' AND beginn >= ? ORDER BY beginn",
                   (prof["id"], (jetzt - VERSPAETUNG_MAX).isoformat(timespec="seconds")))
    # schon eingeplant = nach dem Vormerken dieses Platzes ins Programm gekommen; dass derselbe Film vorgestern
    # schon einmal gesendet (aber nicht gesehen) wurde, zählt nicht – sonst fiele der Platz stillschweigend aus
    drin: dict[tuple, str] = {}
    for r in db.rows("SELECT video_id, kind, MAX(created_at) AS t FROM program_schedule WHERE kind IN ('spielfilm','serie','freunde') "
                     "AND status != 'verworfen' AND created_at >= ? GROUP BY video_id, kind",
                     ((jetzt - timedelta(days=2)).isoformat(timespec="seconds"),)):
        drin[(r["video_id"], r["kind"])] = r["t"]
    out = []
    for r in rows:
        t = drin.get((r["video_id"], r["art"]))
        if t and t >= (r["stand"] or ""):
            continue
        r["info"] = json.loads(r["info"] or "{}")
        r["beginn_dt"] = db.parse_ts(r["beginn"])
        out.append(r)
    return out


def auslassen(platz: dict, conn=None) -> None:
    if conn is None:
        with db.tx() as c:
            return auslassen(platz, c)
    if True:
        conn.execute("UPDATE sendeplaetze SET status='ausgelassen', stand=? WHERE sender=? AND beginn=? AND art=?",
                     (db.now_iso(), platz["sender"], platz["beginn"], platz["art"]))


def grund(platz: dict) -> str:
    i = platz["info"]
    if platz["art"] == "freunde":
        return "Freundes-Mix" + (" · statt Gesehenem mal etwas Neues" if i.get("ersatz") else "")
    if platz["art"] == "spielfilm":
        return ("Wiederholung · " if i.get("wiederholung") else "") + "Spielfilm · " + " · ".join(x for x in (i.get("genre"), f"FSK {i['fsk']}" if i.get("fsk") is not None else None) if x)
    return f"Serie · Staffel {i.get('staffel')}, Folge {i.get('folge')}"


def anzeige(prof: dict, ab: datetime, bis: datetime) -> list[dict]:
    """Für die Programmvorschau: vorgemerkte Plätze zwischen ab und bis."""
    out = []
    for r in offen(prof):
        if ab <= r["beginn_dt"] <= bis:
            out.append({"start": r["beginn_dt"].isoformat(timespec="seconds"), "block": r["art"],
                        "name": {"spielfilm": "Spielfilm: ", "freunde": "Freundes-Mix: "}.get(r["art"], "Serie: ") + (r["titel"] or ""),
                        "description": grund(r)})
    return out


# --------------------------------------------------------------------------- Dauerprogramm (Film- und Seriensender)

SERIEN_PARALLEL = 4              # so viele Serien wechseln sich auf dem Seriensender ab


def dauerprogramm(prof: dict, beginn: datetime, conn=None) -> dict | None:
    """Nächste Sendung eines reinen Film- oder Seriensenders (sender.json: „nur“: „filme“ | „serien“)."""
    from . import serien
    q = serien._leser(conn)
    if prof.get("nur") == "filme":
        besetzt = {r["video_id"] for r in q(
            "SELECT video_id FROM sendeplaetze WHERE status='vorgemerkt' AND video_id IS NOT NULL AND beginn >= ?",
            ((db.now() - timedelta(hours=4)).isoformat(timespec="seconds"),))}
        f = film_waehlen(prof, beginn, besetzt, q)
        if not f:
            return None
        platz = {"art": "spielfilm", "info": {"genre": f["genre"], "fsk": f["fsk"], "jahr": f["jahr"]}}
        return {"video_id": f["video_id"], "art": "spielfilm", "titel": film_titel(f),
                "grund": ("Wiederholung · " if f.get("wiederholung") else "") + grund(platz), "info": platz["info"]}
    if prof.get("nur") == "serien":
        cfg = prof.get("serie") if isinstance(prof.get("serie"), dict) else {}
        n = int(cfg.get("parallel") or SERIEN_PARALLEL)
        k = q("SELECT COUNT(*) AS n FROM program_schedule WHERE sender=? AND kind='serie'", (prof["id"],))[0]["n"]
        for schritt in range(n):                      # reihum; hat ein Platz keine Folge, der nächste
            platz_id = f"{prof['id']}#{(k + schritt) % n}"
            f = serien.naechste_folge({**prof, "id": platz_id, "serie": cfg or True}, conn)
            if f:
                info = {x: f[x] for x in ("schluessel", "name", "staffel", "folge", "dauer_s")}
                return {"video_id": f["video_id"], "art": "serie", "titel": serien.titel(f),
                        "grund": f"Serie · Staffel {f['staffel']}, Folge {f['folge']}", "info": info, "stand_id": platz_id}
    return None

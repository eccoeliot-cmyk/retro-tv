"""Sender umwidmen: Programme passen sich den Sehgewohnheiten an.

Zwei Anlässe, bei denen der Fernseher fragt, ob ein Sender lieber ein anderes Genre zeigen soll:
  - kaum geschaut: Der Sender hat im letzten Monat weniger als 2 % der Sehzeit bekommen.
  - doppelt: Zwei Sender zeigen überwiegend dasselbe Thema – der weniger geschaute wird vorgeschlagen.
Gefragt wird erst, wenn genug geschaut wurde (15 Stunden im letzten Monat, Nutzung seit drei Wochen), nie zum Hauptprogramm und höchstens zu
einem Sender auf einmal. „Behalten“ ruht 60 Tage, „Später“ drei Tage.

Zur Auswahl stehen deine Themen (auch die von selbst entdeckten), zu denen das Archiv genug Videos hat und die noch
keinen eigenen Sender haben – bei einem umgewidmeten Sender zusätzlich sein ursprüngliches Programm.
Die Umwidmung steht in der Datenbank (nicht in sender.json), damit sie ein Update übersteht; Platz und Taste bleiben.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta

from . import db
from . import sender as sd

FENSTER_TAGE = 30
MIN_SEHZEIT_S = 15 * 3600   # erst fragen, wenn die Gewohnheiten wirklich erkennbar sind
MIN_NUTZUNG_TAGE = 21       # … und der Fernseher seit mindestens drei Wochen läuft
KAUM_ANTEIL = 0.02
DOPPELT_ANTEIL = 0.5
MIN_SENDUNGEN = 10
SCHONFRIST_TAGE = 14        # ein gerade umgewidmeter Sender bekommt Zeit
RUHE_BEHALTEN_TAGE = 60
RUHE_SPAETER_TAGE = 3
MIN_VIDEOS_GENRE = 30
MAX_OPTIONEN = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS sender_umwidmung (
    sender_id TEXT PRIMARY KEY,
    profil    TEXT NOT NULL,          -- JSON: ersetzt das Profil aus sender.json (id und Taste bleiben)
    seit      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sender_nachfrage (
    sender_id TEXT PRIMARY KEY,
    antwort   TEXT NOT NULL,          -- behalten | spaeter | umgewidmet
    ruhe_bis  TEXT NOT NULL
);
"""


def init(conn) -> None:
    conn.executescript(SCHEMA)


def ueberschreibungen() -> dict[str, dict]:
    try:
        return {r["sender_id"]: json.loads(r["profil"]) for r in db.rows("SELECT sender_id, profil FROM sender_umwidmung")}
    except Exception:
        return {}


def _themen_profil(iid: str, label: str, original: dict) -> dict:
    return {"id": original["id"], "taste": original.get("taste"), "name": label[:18],
            "beschreibung": f"{label} – umgewidmet nach deinen Sehgewohnheiten (vorher: {original.get('name')})",
            "sendeschema": False, "nur_themen": [iid], "ohne_themen": [],
            "formate": {"doku": 1.0, "reportage": 1.0, "kurzbeitrag": 0.8, "ueberlang": 0.6, "nachricht": 0.3},
            "min_min": 0, "max_min": 180, "max_alter_h": 0, "entdeckung": 0.2, "nachrichten_min": 0,
            "themenabend": False, "fortsetzung": True, "umgewidmet": iid}


# --------------------------------------------------------------------------- Erkennen

def _sehzeit(seit: str) -> dict[str, float]:
    return {r["s"]: r["t"] or 0.0 for r in db.rows(
        "SELECT COALESCE(sender,'haupt') AS s, SUM(watched_s) AS t FROM program_schedule "
        "WHERE started_at >= ? GROUP BY 1", (seit,))}


def _hauptthemen(seit: str) -> dict[str, tuple[str, float]]:
    """Je Sender: häufigstes Thema der gesendeten Sendungen und sein Anteil."""
    zaehl: dict[str, Counter] = {}
    gesamt: Counter = Counter()
    for r in db.rows("SELECT COALESCE(s.sender,'haupt') AS s, v.topics FROM program_schedule s "
                     "JOIN videos v ON v.video_id=s.video_id WHERE s.started_at >= ?", (seit,)):
        gesamt[r["s"]] += 1
        for t in json.loads(r["topics"] or "[]")[:1]:
            zaehl.setdefault(r["s"], Counter())[t] += 1
    out = {}
    for s, c in zaehl.items():
        if gesamt[s] >= MIN_SENDUNGEN:
            t, n = c.most_common(1)[0]
            out[s] = (t, n / gesamt[s])
    return out


def optionen(sender_id: str) -> list[dict]:
    """Genres, die dieser Sender bekommen könnte."""
    from .catalog import load_interests
    from .profile import compute
    belegt = {t for s in sd.alle() if s["id"] != sender_id for t in (s.get("nur_themen") or [])}
    anzahl: Counter = Counter()
    for r in db.rows("SELECT topics FROM videos WHERE status='geeignet'"):
        anzahl.update(json.loads(r["topics"] or "[]"))
    gewicht = compute().weights
    jetzt = sd.profil(sender_id)
    out = [{"id": it.id, "name": it.label, "videos": anzahl[it.id]}
           for it in load_interests() if it.id not in belegt and anzahl[it.id] >= MIN_VIDEOS_GENRE
           and it.id not in (jetzt.get("nur_themen") or [])]
    out.sort(key=lambda o: -gewicht.get(o["id"], 0))
    out = out[:MAX_OPTIONEN]
    original = sd.original(sender_id)
    if original and jetzt.get("umgewidmet"):
        out.insert(0, {"id": "original", "name": f"Wieder {original.get('name')}", "videos": None})
    return out


def vorschlag() -> dict | None:
    """Höchstens ein Sender, zu dem der Fernseher fragen sollte."""
    now = db.now()
    seit = (now - timedelta(days=FENSTER_TAGE)).isoformat(timespec="seconds")
    zeit = _sehzeit(seit)
    gesamt = sum(zeit.values())
    if gesamt < MIN_SEHZEIT_S:
        return None
    erste = db.one("SELECT MIN(started_at) AS t FROM program_schedule WHERE watched_s > 0")
    erste = db.parse_ts(erste["t"]) if erste else None
    if erste is None or now - erste < timedelta(days=MIN_NUTZUNG_TAGE):
        return None
    ruhe = {r["sender_id"] for r in db.rows("SELECT sender_id FROM sender_nachfrage WHERE ruhe_bis > ?",
                                            (db.now_iso(),))}
    frisch = {r["sender_id"] for r in db.rows("SELECT sender_id FROM sender_umwidmung WHERE seit > ?",
                                              ((now - timedelta(days=SCHONFRIST_TAGE)).isoformat(timespec="seconds"),))}
    namen = {s["id"]: s for s in sd.alle()}
    frei = [s for s in sd.alle() if s["id"] != sd.STANDARD and s["id"] not in ruhe and s["id"] not in frisch]
    kandidaten = []
    for s in frei:
        anteil = zeit.get(s["id"], 0.0) / gesamt
        if anteil < KAUM_ANTEIL:
            kandidaten.append((anteil, s, "kaum", f"Den Sender {s.get('name')} hast du im letzten Monat kaum "
                                                  f"geschaut ({round(anteil * 100)} % deiner Fernsehzeit)."))
    if not kandidaten:
        themen = _hauptthemen(seit)
        from .catalog import load_interests
        label = {it.id: it.label for it in load_interests(active_only=False)}
        for s in frei:
            if s.get("nur_themen") or s["id"] not in themen:
                continue                      # Themensender zeigen ihr Thema mit Absicht
            t, a = themen[s["id"]]
            if a < DOPPELT_ANTEIL:
                continue
            for anderer, (t2, a2) in themen.items():
                if anderer == s["id"] or t2 != t or a2 < DOPPELT_ANTEIL:
                    continue
                if zeit.get(s["id"], 0.0) <= zeit.get(anderer, 0.0):
                    kandidaten.append((zeit.get(s["id"], 0.0) / gesamt, s, "doppelt",
                                       f"{s.get('name')} zeigt inzwischen fast nur {label.get(t, t)} – wie "
                                       f"{namen.get(anderer, {}).get('name', anderer)}."))
                    break
    for _, s, grund, text in sorted(kandidaten, key=lambda k: k[0]):
        opt = optionen(s["id"])
        if opt:
            return {"sender_id": s["id"], "name": s.get("name"), "taste": s.get("taste"), "grund": grund,
                    "text": text, "optionen": opt}
    return None


# --------------------------------------------------------------------------- Antworten

def antworten(sender_id: str, antwort: str) -> None:
    if antwort not in ("behalten", "spaeter"):
        raise ValueError("Antwort: behalten oder spaeter")
    tage = RUHE_BEHALTEN_TAGE if antwort == "behalten" else RUHE_SPAETER_TAGE
    with db.tx() as conn:
        conn.execute("INSERT INTO sender_nachfrage (sender_id, antwort, ruhe_bis) VALUES (?,?,?) "
                     "ON CONFLICT(sender_id) DO UPDATE SET antwort=excluded.antwort, ruhe_bis=excluded.ruhe_bis",
                     (sender_id, antwort, (db.now() + timedelta(days=tage)).isoformat(timespec="seconds")))


def umwidmen(sender_id: str, genre: str) -> dict:
    """Gibt dem Sender ein neues Genre (Thema-ID) oder sein ursprüngliches Programm zurück ("original")."""
    if sender_id == sd.STANDARD:
        raise ValueError("Das Hauptprogramm bleibt, wie es ist")
    original = sd.original(sender_id)
    if not original:
        raise ValueError(f"Unbekannter Sender: {sender_id}")
    erlaubt = {o["id"]: o for o in optionen(sender_id)}
    if genre not in erlaubt:
        raise ValueError("Dieses Genre ist für den Sender nicht verfügbar")
    with db.tx() as conn:
        if genre == "original":
            conn.execute("DELETE FROM sender_umwidmung WHERE sender_id=?", (sender_id,))
        else:
            p = _themen_profil(genre, erlaubt[genre]["name"], original)
            conn.execute("INSERT INTO sender_umwidmung (sender_id, profil, seit) VALUES (?,?,?) "
                         "ON CONFLICT(sender_id) DO UPDATE SET profil=excluded.profil, seit=excluded.seit",
                         (sender_id, json.dumps(p, ensure_ascii=False), db.now_iso()))
        conn.execute("INSERT INTO sender_nachfrage (sender_id, antwort, ruhe_bis) VALUES (?,'umgewidmet',?) "
                     "ON CONFLICT(sender_id) DO UPDATE SET antwort=excluded.antwort, ruhe_bis=excluded.ruhe_bis",
                     (sender_id, (db.now() + timedelta(days=SCHONFRIST_TAGE)).isoformat(timespec="seconds")))
    sd.neu_laden()
    return sd.profil(sender_id)

"""Freundschafts-Mix: ein paar Sendungen zu festen Zeiten einer Woche, die bei allen Beteiligten gleich laufen.

Ein Mix wird einmal per QR-Code/Link ausgetauscht – danach gibt es keine Verbindung mehr. Jede App trägt die
Plätze des Mixes in ihr eigenes Programm ein (sendeplaetze, art 'freunde'); dadurch läuft bei allen zur selben
Zeit auf demselben Sender dasselbe, ohne dass jemand sieht, wer gerade schaut.

Code (alles URL-sicher):  FM1.<schlüssel 6>.<ab JJJJMMTT>.<runde>.<einträge>
Eintrag (15 Zeichen):     <Wochentag 1–7><Viertelstunde 00–95><Sendertaste 0–9><YouTube-ID 11>

Schon Gesehenes: mit „Fixieren“ läuft es trotzdem (der gemeinsame Moment geht vor), sonst kommt an diese
Stelle Ersatz – bewusst ein ganz anderes Thema, kein Favorit, mal etwas Neues.
"""
from __future__ import annotations

import json
import os
import random
import re
import secrets
import string
from datetime import date, datetime, time, timedelta, timezone

from . import db, sehverzeichnis

SCHEMA = """
CREATE TABLE IF NOT EXISTS freunde_mix (
    schluessel  TEXT PRIMARY KEY,
    ab          TEXT NOT NULL,              -- erster Tag der Woche (Ortszeit, JJJJ-MM-TT); gilt 7 Tage
    runde       INTEGER NOT NULL DEFAULT 1, -- wie oft schon dazugemischt wurde (neuere Runde ersetzt ältere)
    eintraege   TEXT NOT NULL,              -- JSON: [[wochentag, viertelstunde, sender_id, video_id, von_mir], …]
    fixiert     INTEGER NOT NULL DEFAULT 0, -- 1: auch Gesehenes bleibt im Programm
    erstellt    TEXT NOT NULL
);
"""

KOPF = "FM1"
EIGENE = 7                      # so viele Sendungen bringt jeder in den Mix ein (eine je Tag)
MAX_EINTRAEGE = 40              # ≈ 620 Zeichen – bleibt ein gut scannbarer QR-Code
ABSTAND = timedelta(minutes=90) # zwei Mix-Sendungen am selben Tag liegen mindestens so weit auseinander
MIN_S, MAX_S = 5 * 60, 90 * 60
ABENDS = (72, 88)               # Viertelstunden: 18:00–22:00
WOCHENENDE = (56, 88)           # 14:00–22:00
_LINK = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?/\?mix=(FM1\.[A-Za-z0-9._-]+)$")
_CODE = re.compile(r"^FM1\.([A-Za-z0-9]{6})\.(\d{8})\.(\d{1,3})\.((?:[1-7]\d\d\d[A-Za-z0-9_-]{11})*)$")


def init(conn) -> None:
    conn.executescript(SCHEMA)


# --------------------------------------------------------------------------- Code

def _taste_zu_sender() -> dict[str, str]:
    from . import sender as sd
    return {str(p.get("taste")): p["id"] for p in sd.alle() if p.get("taste") is not None}


def code(mix: dict) -> str:
    from . import sender as sd
    tasten = {p["id"]: str(p.get("taste")) for p in sd.alle()}
    teile = "".join(f"{e[0]}{e[1]:02d}{tasten.get(e[2], '1')}{e[3]}" for e in mix["eintraege"])
    return f"{KOPF}.{mix['schluessel']}.{mix['ab'].replace('-', '')}.{mix['runde']}.{teile}"


def link(c: str) -> str:
    """Öffnet man ihn am PC mit „Mein Fernsehen“, übernimmt die App den Mix (sonst: in die Fernbedienung einfügen)."""
    return f"http://127.0.0.1:{int(os.environ.get('TV_PORT', '8765'))}/?mix={c}"


def teilen(mix: dict) -> dict:
    from . import qr
    c = code(mix)
    return {"code": c, "link": link(c), "qr": qr.svg(link(c))}


def lesen(text: str) -> dict:
    """Code (oder Link mit ?mix=…) → {schluessel, ab, runde, eintraege}. ValueError, wenn er nicht passt."""
    text = (text or "").strip()
    m = _LINK.match(text)              # nur der eigene Link des Fernsehers, kein fremder
    if m:
        text = m.group(1)
    m = _CODE.match(text)
    if not m:
        raise ValueError("Das ist kein Freundschafts-Mix – nur Mix-Codes werden angenommen.")
    try:
        ab = datetime.strptime(m.group(2), "%Y%m%d").date()
    except ValueError:
        raise ValueError("Das ist kein gültiger Freundschafts-Mix.") from None
    tasten = _taste_zu_sender()
    eintraege = []
    roh = m.group(4)
    for i in range(0, len(roh), 15):
        e = roh[i:i + 15]
        tag, viertel, taste, vid = int(e[0]), int(e[1:3]), e[3], e[4:]
        if viertel > 95:
            raise ValueError("Das ist kein gültiger Freundschafts-Mix.")
        eintraege.append([tag, viertel, tasten.get(taste, "haupt"), vid, 0])
    if not eintraege or len(eintraege) > MAX_EINTRAEGE:
        raise ValueError("Der Mix ist leer oder zu groß.")
    return {"schluessel": m.group(1), "ab": ab.isoformat(), "runde": int(m.group(3)), "eintraege": eintraege}


# --------------------------------------------------------------------------- Speichern und lesen

def _zeile(r: dict) -> dict:
    return {**r, "eintraege": json.loads(r["eintraege"]), "fixiert": bool(r["fixiert"])}


def alle(heute: date | None = None) -> list[dict]:
    """Mixe, die noch laufen oder noch kommen (älteste zuerst)."""
    heute = heute or db.now().astimezone().date()
    grenze = (heute - timedelta(days=6)).isoformat()
    return [_zeile(r) for r in db.rows("SELECT * FROM freunde_mix WHERE ab >= ? ORDER BY ab, erstellt", (grenze,))]


def holen(schluessel: str) -> dict | None:
    r = db.one("SELECT * FROM freunde_mix WHERE schluessel=?", (schluessel,))
    return _zeile(r) if r else None


def _speichern(mix: dict, conn=None) -> None:
    if conn is None:
        with db.tx() as c:
            return _speichern(mix, c)
    conn.execute("INSERT INTO freunde_mix (schluessel, ab, runde, eintraege, fixiert, erstellt) VALUES (?,?,?,?,?,?) "
                 "ON CONFLICT(schluessel) DO UPDATE SET ab=excluded.ab, runde=excluded.runde, "
                 "eintraege=excluded.eintraege",
                 (mix["schluessel"], mix["ab"], mix["runde"], json.dumps(mix["eintraege"]),
                  int(mix.get("fixiert", False)), db.now_iso()))


def _plaetze_neu(conn=None) -> None:
    """Vorgemerkte Mix-Plätze verwerfen – die Planung trägt sie neu ein (z. B. nach Fixieren oder Beenden)."""
    ab = db.now().astimezone(timezone.utc).isoformat(timespec="seconds")
    sql = "DELETE FROM sendeplaetze WHERE art='freunde' AND status IN ('vorgemerkt','leer') AND beginn > ?"
    if conn is None:
        with db.tx() as c:
            c.execute(sql, (ab,))
    else:
        conn.execute(sql, (ab,))


def fixieren(schluessel: str, an: bool) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE freunde_mix SET fixiert=? WHERE schluessel=?", (int(an), schluessel))
        _plaetze_neu(conn)


def beenden(schluessel: str) -> None:
    with db.tx() as conn:
        conn.execute("DELETE FROM freunde_mix WHERE schluessel=?", (schluessel,))
        _plaetze_neu(conn)


# --------------------------------------------------------------------------- Termine

def beginn(mix: dict, e: list) -> datetime:
    """Der Wochentag e[0] liegt genau einmal in den 7 Tagen ab mix['ab'] – Ortszeit, Viertelstunde e[1]."""
    ab = date.fromisoformat(mix["ab"])
    tag = ab + timedelta(days=(e[0] - ab.isoweekday()) % 7)
    return datetime.combine(tag, time(e[1] // 4, e[1] % 4 * 15)).astimezone()


def termine(sender_id: str, von: datetime, bis: datetime) -> list[dict]:
    """Mix-Plätze dieses Senders zwischen von und bis."""
    out = []
    for mix in alle(von.astimezone().date()):
        for e in mix["eintraege"]:
            if e[2] != sender_id:
                continue
            b = beginn(mix, e)
            if von <= b <= bis:
                out.append({"beginn": b, "video_id": e[3], "schluessel": mix["schluessel"], "fixiert": mix["fixiert"]})
    return sorted(out, key=lambda t: t["beginn"])


def belegen(t: dict, prof: dict, besetzt: set[str]) -> dict | None:
    """Video für einen Mix-Platz: das vom Mix – schon gesehen und nicht fixiert: Ersatz."""
    v = db.one("SELECT * FROM videos WHERE video_id=?", (t["video_id"],))
    if not v or not v["embeddable"] or v["blocked_here"]:
        return None
    if t["fixiert"] or t["video_id"] not in sehverzeichnis.gesehen(db.rows):
        return {"video_id": v["video_id"], "titel": v["title"], "info": {"mix": t["schluessel"], "dauer_s": v["duration_s"]}}
    e = ersatz(prof, t["beginn"], v, besetzt)
    if not e:
        return None
    return {"video_id": e["video_id"], "titel": e["title"],
            "info": {"mix": t["schluessel"], "ersatz": True, "statt": v["title"], "dauer_s": e["duration_s"]}}


def ersatz(prof: dict, beginn: datetime, original: dict, besetzt: set[str]) -> dict | None:
    """Statt schon Gesehenem: ein ganz anderes Thema, kein Favorit, mal etwas Neues (ein Kanal, den du kaum
    kennst), ungefähr so lang wie das Original."""
    from . import favorites
    from . import sender as sd
    from .planner import compute
    profil = compute()
    stark = {t for t, _ in sorted(profil.weights.items(), key=lambda x: -x[1])[:3]}
    vorher = set(json.loads(original["topics"] or "[]"))
    gesehen = sehverzeichnis.gesehen(db.rows)
    im_programm = {r["video_id"] for r in db.rows("SELECT video_id FROM program_schedule WHERE status IN ('laeuft','geplant','geparkt')")}
    bekannt = {r["channel_id"] for r in db.rows("SELECT channel_id FROM channels WHERE status IN ('pool','ausgeschlossen')")}
    favs = favorites.matchers()
    laenge = original["duration_s"] or 1800
    # Rangfolge: passt zum Sender und unbekannter Kanal › passt zum Sender › (Themensender wie True Crime haben kein
    # „ganz anderes Genre“) unbekannter Kanal › irgendein anderes Genre
    stufen: list[list[dict]] = [[], [], [], []]
    for v in db.rows("SELECT * FROM videos WHERE status='geeignet' AND embeddable=1 AND blocked_here=0 "
                     "AND live='none' AND duration_s BETWEEN ? AND ?", (max(MIN_S, laenge * 0.5), laenge * 1.5)):
        if v["video_id"] in gesehen or v["video_id"] in im_programm or v["video_id"] in besetzt:
            continue
        v["topics"] = json.loads(v["topics"] or "[]")
        if favorites.match(v, favs):
            continue
        if set(v["topics"]) & (vorher | stark) or profil.channel_score.get(v["channel_id"], 0.0) > 0:
            continue
        stufen[(0 if sd.passt(v, beginn, prof) else 2) + (v["channel_id"] in bekannt)].append(v)
    wahl = next((s for s in stufen if s), None)
    return random.choice(wahl) if wahl else None


# --------------------------------------------------------------------------- Erstellen und Mischen

def _auswahl(anzahl: int, frei: list[tuple[int, int, str, int]] | None = None) -> list[dict]:
    """Die besten noch ungesehenen Sendungen nach deinem Geschmack, aus verschiedenen Kanälen."""
    from . import favorites
    from .catalog import load_interests
    from .planner import compute, video_value
    jetzt = db.now()
    profil = compute()
    interessen = {it.id: it for it in load_interests(active_only=False)}
    gesehen = sehverzeichnis.gesehen(db.rows)
    kanaele = {r["channel_id"]: r for r in db.rows("SELECT channel_id, status, kind FROM channels")}
    favs = favorites.matchers()
    out = []
    for v in db.rows("SELECT * FROM videos WHERE status='geeignet' AND embeddable=1 AND blocked_here=0 "
                     "AND live='none' AND duration_s BETWEEN ? AND ?", (MIN_S, MAX_S)):
        if v["video_id"] in gesehen or (kanaele.get(v["channel_id"]) or {}).get("status") == "ausgeschlossen":
            continue
        v["topics"] = json.loads(v["topics"] or "[]")
        k = kanaele.get(v["channel_id"]) or {}
        v["channel_status"], v["channel_kind"] = k.get("status") or "entdeckt", k.get("kind")
        v["favs"] = favorites.match(v, favs)
        v["_wert"] = video_value(v, profil, interessen, jetzt)
        out.append(v)
    out.sort(key=lambda v: -v["_wert"])
    wahl, kanal = [], set()
    for v in out[:200]:
        if v["channel_id"] in kanal:
            continue
        kanal.add(v["channel_id"])
        wahl.append(v)
        if len(wahl) >= anzahl * 3:
            break
    random.shuffle(wahl)
    return wahl


def _sender_fuer(v: dict, wann: datetime) -> str:
    """Ein Sender mit eigenem Profil, zu dem das Video passt – sonst das Hauptprogramm."""
    from . import sender as sd
    passend = [p["id"] for p in sd.alle() if not p.get("nur") and p["id"] != "haupt" and sd.passt(v, wann, p)]
    return random.choice(passend) if passend else "haupt"


def _zeit_frei(mix: dict, tag: int, viertel: int, sender_id: str, dauer_s: int) -> bool:
    from . import sender as sd
    from .sendeplaetze import zeiten
    b = beginn(mix, [tag, viertel])
    for e in mix["eintraege"]:
        if e[0] == tag and abs(beginn(mix, e) - b) < ABSTAND:
            return False
    ende = b + timedelta(seconds=dauer_s)
    for _, z in zeiten(sd.profil(sender_id)):                  # nicht in feste Film-/Serienplätze hineinlaufen
        fest = datetime.combine(b.date(), z).astimezone()
        if b - timedelta(minutes=30) <= fest <= ende + timedelta(minutes=10):
            return False
    return True


def _einmischen(mix: dict, anzahl: int) -> int:
    """Eigene Sendungen in freie Zeiten der Woche einfügen (je Tag höchstens eine von dir)."""
    rest = MAX_EINTRAEGE - len(mix["eintraege"])
    anzahl = min(anzahl, rest)
    if anzahl <= 0:
        return 0
    jetzt = db.now().astimezone()
    tage = list(range(1, 8))
    random.shuffle(tage)
    vorhanden = {e[3] for e in mix["eintraege"]}
    videos = [v for v in _auswahl(anzahl) if v["video_id"] not in vorhanden]
    n = 0
    for tag in tage:
        if n >= anzahl or not videos:
            break
        von, bis = WOCHENENDE if tag >= 6 else ABENDS
        viertel = list(range(von, bis + 1))
        random.shuffle(viertel)
        for vt in viertel:
            if beginn(mix, [tag, vt]) < jetzt + timedelta(minutes=30):
                continue                                  # heute schon vorbei
            v = next((v for v in videos if _zeit_frei(mix, tag, vt, _sender_fuer(v, beginn(mix, [tag, vt])),
                                                      v["duration_s"] or 0)), None)
            if v:
                s = _sender_fuer(v, beginn(mix, [tag, vt]))
                if not _zeit_frei(mix, tag, vt, s, v["duration_s"] or 0):
                    continue
                mix["eintraege"].append([tag, vt, s, v["video_id"], 1])
                videos.remove(v)
                n += 1
                break
    mix["eintraege"].sort(key=lambda e: beginn(mix, e))
    return n


def erstellen() -> dict:
    """Neuer Mix für die nächsten 7 Tage (ab heute) mit EIGENE Sendungen nach deinem Geschmack."""
    mix = {"schluessel": "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(6)),
           "ab": db.now().astimezone().date().isoformat(), "runde": 1, "eintraege": [], "fixiert": False}
    if not _einmischen(mix, EIGENE):
        raise ValueError("Gerade gibt es keine ungesehenen Sendungen für einen Mix.")
    with db.tx() as conn:
        _speichern(mix, conn)
        _plaetze_neu(conn)
    return mix


def _videos_holen(ids: list[str]) -> None:
    """Unbekannte Videos des Freundes einmal bei YouTube nachschlagen (1 Einheit je 50) – Status 'freunde':
    sie laufen nur auf ihrem Mix-Platz, nicht im übrigen Programm."""
    from . import youtube
    fehlen = [i for i in ids if not db.one("SELECT 1 AS x FROM videos WHERE video_id=?", (i,))]
    if not fehlen:
        return
    if not youtube.has_key():
        raise ValueError("Für einen Mix von Freunden braucht der Sender einen YouTube-Schlüssel (Einstellungen).")
    details = youtube.video_details(fehlen)
    ts = db.now_iso()
    with db.tx() as conn:
        for d in details:
            conn.execute(
                """INSERT INTO videos (video_id, channel_id, channel_title, title, description, published_at,
                       duration_s, embeddable, blocked_here, live, views, thumbnail, format, topics, status,
                       source, first_seen, last_checked, lang)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'', '[]', 'freunde', 'freunde', ?,?,?)
                   ON CONFLICT(video_id) DO NOTHING""",
                (d["video_id"], d.get("channel_id"), d.get("channel_title"), d.get("title"), d.get("description"),
                 d.get("published_at"), d.get("duration_s"), int(bool(d.get("embeddable"))),
                 int(bool(d.get("blocked_here"))), d.get("live"), d.get("views"), d.get("thumbnail"),
                 ts, ts, d.get("lang") or None))


def vorschau(text: str) -> dict:
    """Was ein empfangener Code enthält und wie er zum Bestand steht."""
    neu = lesen(text)
    alt = holen(neu["schluessel"])
    bis = date.fromisoformat(neu["ab"]) + timedelta(days=7)
    return {"schluessel": neu["schluessel"], "ab": neu["ab"], "runde": neu["runde"], "sendungen": len(neu["eintraege"]),
            "abgelaufen": bis <= db.now().astimezone().date(),
            "stand": "neu" if not alt else "neuer" if neu["runde"] > alt["runde"]
            else "aelter" if neu["runde"] < alt["runde"] else "gleich",
            "platz": MAX_EINTRAEGE - len(neu["eintraege"])}


def uebernehmen(text: str, mischen: bool = False) -> dict:
    """Mix eines Freundes übernehmen – auf Wunsch eigene Sendungen dazumischen (neue Runde, zum Zurückschicken)."""
    neu = lesen(text)
    if date.fromisoformat(neu["ab"]) + timedelta(days=7) <= db.now().astimezone().date():
        raise ValueError("Dieser Mix ist schon abgelaufen.")
    alt = holen(neu["schluessel"])
    if alt and alt["runde"] > neu["runde"] and not mischen:
        return alt                                         # wir haben schon einen neueren Stand
    eigene = {e[3] for e in (alt or {}).get("eintraege", []) if e[4]}
    for e in neu["eintraege"]:
        e[4] = int(e[3] in eigene)
    neu["fixiert"] = bool(alt and alt["fixiert"])
    _videos_holen([e[3] for e in neu["eintraege"]])
    if mischen:
        n = _einmischen(neu, EIGENE)
        if not n:
            raise ValueError("Es ließ sich nichts mehr dazumischen (keine freie Zeit oder keine ungesehenen Sendungen).")
        neu["runde"] += 1
    with db.tx() as conn:
        _speichern(neu, conn)
        conn.execute("UPDATE freunde_mix SET fixiert=? WHERE schluessel=?", (int(neu["fixiert"]), neu["schluessel"]))
        _plaetze_neu(conn)
    return holen(neu["schluessel"])


def ansicht(mix: dict) -> dict:
    """Für das Fenster: die Sendungen der Woche mit Titel."""
    from . import sender as sd
    namen = {p["id"]: p for p in sd.alle()}
    titel = {r["video_id"]: r for r in db.rows(
        f"SELECT video_id, title, duration_s FROM videos WHERE video_id IN ({','.join('?' * len(mix['eintraege']))})",
        [e[3] for e in mix["eintraege"]])} if mix["eintraege"] else {}
    gesehen = sehverzeichnis.gesehen(db.rows)
    jetzt = db.now()
    sendungen = []
    for e in sorted(mix["eintraege"], key=lambda e: beginn(mix, e)):
        b = beginn(mix, e)
        p = namen.get(e[2]) or {}
        sendungen.append({"beginn": b.isoformat(timespec="minutes"), "vorbei": b < jetzt, "sender": p.get("name", e[2]),
                          "taste": p.get("taste"), "titel": (titel.get(e[3]) or {}).get("title") or "(unbekannt)",
                          "von_mir": bool(e[4]), "gesehen": e[3] in gesehen})
    bis = date.fromisoformat(mix["ab"]) + timedelta(days=6)
    return {"schluessel": mix["schluessel"], "ab": mix["ab"], "bis": bis.isoformat(), "runde": mix["runde"],
            "fixiert": mix["fixiert"], "sendungen": sendungen, "code": code(mix)}

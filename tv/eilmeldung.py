"""Eilmeldungen und Livestreams (Stufe 5).

Regel aus dem Konzept: Mehrere voneinander unabhängige Nachrichtenkanäle aus dem Pool veröffentlichen
innerhalb weniger Stunden zum selben Thema → es wird umgeplant, gegebenenfalls mit Livestream.
Livestreams laufen nur so – bei außergewöhnlichem Nachrichtenwert – und höchstens LIVE_MAX_MIN Minuten.

Erkennung (regelbasiert, nachprüfbar, ohne Sprachmodell):
- Nachrichtenkanal: im Pool oder auf Probe und öffentlich-rechtlich/Verlag oder mit mindestens
  drei Nachrichten-/Livevideos in den letzten 14 Tagen.
- „Selbes Thema“: ein markantes Titelwort (ohne Füllwörter und Kanalnamen, einige Schreibweisen
  vereinheitlicht: Kiew/Kyiv …), das in den letzten FENSTER_H Stunden bei mindestens MIN_KANAELE
  Kanälen auftaucht.
- Unabhängig: Kanäle, die immer wieder fast gleich betitelte Videos bringen (Ableger, Sammelkanäle
  desselben Betreibers), zählen als eine Quelle.
- Deine Nachrichtenwelt: mindestens ein Beitrag in deiner Sprache und mindestens ein etablierter
  Sender (öffentlich-rechtlich oder Verlag) unter den Berichtenden.
- Gezählt werden nur fertige Beiträge. Live-Übertragungen (oft angekündigte Anhörungen und
  Pressetermine) belegen kein Ereignis; sie kommen nur als Sendeform in Frage.
- „Eil“: dasselbe Wort kam in den VORLAUF_H Stunden davor bei höchstens VORLAUF_MAX Kanälen vor.
  Dauerthemen (Trump, Ukraine …) lösen damit keine Eilmeldung aus, ein plötzliches Ereignis schon.
- Wörter mit weitgehend denselben Videos werden zu einer Meldung zusammengefasst.

Umplanen: nur auf den Sendern in UMPLAN_SENDER, nur wenn eingeschaltet, nicht während einer
Rückkehrfolge, nicht gegen eine Regie-Sperre. Die laufende Sendung läuft zu Ende, die Eilmeldung
kommt als „Danach“, der Rest der Vorschau wird neu geplant. Jede Meldung wird höchstens einmal eingeplant.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from . import db, uhr
from .config import load_config

FENSTER_H = 3
VORLAUF_H = 48
MIN_KANAELE = 3
VORLAUF_MAX = 1
MIN_WOERTER = 2          # die Meldung braucht mindestens zwei gemeinsame markante Wörter
FAMILIE_MIN = 3          # so viele fast gleiche Titel → derselbe Betreiber
GUELTIG_H = 6
LIVE_MAX_MIN = 15
NACHRICHTEN_FORMATE = ("nachricht", "kurzbeitrag", "live")
UMPLAN_SENDER = ("haupt", "aktuell")

SCHEMA = """
CREATE TABLE IF NOT EXISTS eilmeldungen (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    erkannt_am    TEXT NOT NULL,
    aktualisiert  TEXT NOT NULL,
    woerter       TEXT NOT NULL,           -- JSON: die markanten Titelwörter
    titel         TEXT NOT NULL,           -- Überschrift (Titel des passendsten Videos)
    kanaele       TEXT NOT NULL,           -- JSON: Kanalnamen
    videos        TEXT NOT NULL,           -- JSON: Video-IDs
    status        TEXT NOT NULL DEFAULT 'aktiv',   -- aktiv | abgelaufen
    eingeplant_id INTEGER,                 -- program_schedule.id
    hinweis       TEXT                     -- warum (noch) nicht eingeplant
);
"""

_STOP = set("""
aber alle allem auch auf aus bei beim bis dann das dass dem den der des die dies diese diesem dieser doch dort durch ein
eine einem einen einer eines etwa euch für gegen hat hatte heute hier ihr ihre immer ist jetzt kann kein keine mehr
mit nach nicht noch nur oder ohne schon sein seine sich sie sind teil über und uns unter vom von vor war was weil wenn
werden wie wir wird wurde zum zur zwischen doku dokumentation reportage folge ganze deutsch video neue neuen
nachrichten aktuell aktuelle news live stream eilmeldung breaking update updates sendung ganze uhr thema themen
morgen abend mittag vormittag nachmittag woche jahr tage tagen spricht sagt warum wieso erklärt
gehen geht weiter wieder neues erste ersten letzte bisher
the and for with from that this what when where after over into about their they have has will would says said
watch full broadcast today tonight latest report reports video clip exclusive amid against first faces
president minister government news live streaming hearing speaks press conference statement
""".split())
_ALIAS = {"kyiv": "kiew", "kiev": "kiew", "kyjiw": "kiew", "russia": "russland", "russian": "russland",
          "russische": "russland", "russischer": "russland", "russischen": "russland", "ukrainian": "ukraine",
          "ukrainische": "ukraine", "ukrainischen": "ukraine", "israeli": "israel", "israelische": "israel",
          "chinese": "china", "chinesische": "china", "earthquake": "erdbeben", "flood": "hochwasser",
          "floods": "hochwasser", "explosion": "explosion", "attack": "angriff", "attacks": "angriff",
          "nato's": "nato"}
_DEUTSCH_WORT = re.compile(r"\b(?:der|das|und|mit|nach|für|ist|nicht|auf|von|wie|ein|eine|dem|den|des|zum|"
                           r"zur|bei|über|sich|wird|sind|gegen|warum|jetzt)\b", re.I)


def deutsch(titel: str | None) -> bool:
    """Grob: Umlaut/ß oder mindestens zwei typisch deutsche Wörter."""
    t = titel or ""
    return bool(re.search(r"[äöüßÄÖÜ]", t)) or len(_DEUTSCH_WORT.findall(t)) >= 2


def init(conn) -> None:
    conn.executescript(SCHEMA)


def woerter(titel: str, kanal: str = "") -> set[str]:
    weg = {w for w in re.findall(r"\w+", (kanal or "").lower())}
    out = set()
    for w in re.findall(r"\w+", (titel or "").lower()):
        if len(w) < 4 or w.isdigit() or w in weg:
            continue
        w = _ALIAS.get(w, w)
        if w not in _STOP:
            out.add(w)
    return out


def _nachrichtenkanaele(jetzt: datetime) -> set[str]:
    seit = (jetzt - timedelta(days=14)).isoformat(timespec="seconds")
    ids = {r["channel_id"] for r in db.rows(
        "SELECT channel_id FROM channels WHERE status IN ('pool','probe') AND kind IN ('oeffentlich','verlag')")}
    ids |= {r["channel_id"] for r in db.rows(
        """SELECT v.channel_id FROM videos v JOIN channels c ON c.channel_id=v.channel_id
           WHERE c.status IN ('pool','probe') AND v.published_at >= ?
             AND (v.format IN ('nachricht','live') OR v.live IN ('live','upcoming'))
           GROUP BY v.channel_id HAVING COUNT(*) >= 3""", (seit,))}
    return ids


def erkennen(jetzt: datetime | None = None) -> list[dict]:
    """Aktuelle Eilmeldungs-Kandidaten (ohne zu speichern)."""
    jetzt = jetzt or uhr.jetzt()
    kanaele = _nachrichtenkanaele(jetzt)
    if len(kanaele) < MIN_KANAELE:
        return []
    grenze = jetzt - timedelta(hours=FENSTER_H)
    ab = (grenze - timedelta(hours=VORLAUF_H)).isoformat(timespec="seconds")
    ph = ",".join("?" * len(kanaele))
    rs = db.rows(f"""SELECT video_id, channel_id, channel_title, title, published_at, format, live, lang, status
                     FROM videos WHERE channel_id IN ({ph}) AND published_at >= ?
                       AND (format IN ('nachricht','kurzbeitrag','live') OR live IN ('live','upcoming'))""",
                 (*kanaele, ab))
    neu: dict[str, list[dict]] = {}
    vorher: dict[str, set[str]] = {}
    for r in rs:
        pub = db.parse_ts(r["published_at"])
        if not pub or pub > jetzt + timedelta(minutes=5):
            continue
        if r["live"] in ("live", "upcoming") or r["format"] == "live":
            continue        # Übertragungen angekündigter Termine sind keine Berichte – nur Sendeform
        for w in woerter(r["title"], r["channel_title"]):
            if pub >= grenze:
                neu.setdefault(w, []).append(r)
            else:
                vorher.setdefault(w, set()).add(r["channel_id"])
    familie = _familien(rs)
    etabliert = {r["channel_id"] for r in db.rows("SELECT channel_id FROM channels WHERE kind IN ('oeffentlich','verlag')")}
    sprachen = [x.lower() for x in load_config().get("languages", ["de"])]
    kand = []
    for w, vs in neu.items():
        ch = {familie.get(v["channel_id"], v["channel_id"]) for v in vs}
        vor = {familie.get(c, c) for c in vorher.get(w, set())}
        if len(ch) >= MIN_KANAELE and len(vor) <= VORLAUF_MAX:
            kand.append((w, vs, ch))
    kand.sort(key=lambda k: (-len(k[2]), -len(k[1]), k[0]))
    meldungen: list[dict] = []
    for w, vs, ch in kand:
        ids = {v["video_id"] for v in vs}
        ziel = next((m for m in meldungen if len(ids & m["_ids"]) >= 0.5 * len(ids)), None)
        if ziel:
            ziel["woerter"].append(w)
            ziel["_ids"] |= ids
            continue
        meldungen.append({"woerter": [w], "_ids": set(ids), "_ch": ch})
    alle = {r["video_id"]: r for r in rs}
    out = []
    for m in meldungen:
        vs = sorted((alle[i] for i in m["_ids"]), key=lambda r: r["published_at"])
        kanalnamen = sorted({v["channel_title"] for v in vs if v["channel_title"]})
        if len({familie.get(v["channel_id"], v["channel_id"]) for v in vs}) < MIN_KANAELE:
            continue
        if len(m["woerter"]) < MIN_WOERTER:
            continue        # ein einzelnes gemeinsames Wort (oft ein Name) ist noch kein gemeinsames Ereignis
        # Kernwörter (in mindestens der Hälfte der Beiträge): überwiegend schon vorher verbreitet → Dauerthema
        zaehl: dict[str, int] = {}
        for v in vs:
            for w in woerter(v["title"], v["channel_title"]):
                zaehl[w] = zaehl.get(w, 0) + 1
        kern = [w for w, k in zaehl.items() if k * 2 >= len(vs)]
        alt = [w for w in kern if len({familie.get(c, c) for c in vorher.get(w, set())}) > VORLAUF_MAX]
        if kern and len(alt) * 2 >= len(kern):
            continue
        if not any(v["channel_id"] in etabliert for v in vs):
            continue        # mindestens ein etablierter Sender (öffentlich-rechtlich oder Verlag) muss berichten
        if not any(_sprache_ok(v, sprachen, streng=True) for v in vs):
            continue        # betrifft deine Nachrichtenwelt nicht (kein Beitrag in deiner Sprache)
        # Überschrift: das Video mit den meisten Meldungswörtern, deutsch bevorzugt
        kopf = max(vs, key=lambda v: (len(woerter(v["title"], v["channel_title"]) & set(m["woerter"])),
                                      deutsch(v["title"]), v["published_at"]))
        out.append({"woerter": m["woerter"][:5], "titel": kopf["title"], "kanaele": kanalnamen,
                    "videos": [v["video_id"] for v in vs], "erste": vs[0]["published_at"]})
    return out


def _familien(rs: list[dict]) -> dict[str, str]:
    """Kanäle, die immer wieder fast gleich betitelte Videos bringen (Ableger, Sammelkanäle desselben
    Betreibers), zählen als eine Quelle. Ergebnis: Kanal → Stellvertreter."""
    je_kanal: dict[str, list[set[str]]] = {}
    for r in rs:
        if r["live"] in ("live", "upcoming") or r["format"] == "live":
            continue        # dieselbe offizielle Übertragung trägt überall denselben Titel – kein Hinweis
        w = woerter(r["title"], r["channel_title"])
        if len(w) >= 3:
            je_kanal.setdefault(r["channel_id"], []).append(w)
    paare: dict[tuple[str, str], int] = {}
    ks = sorted(je_kanal)
    for i, a in enumerate(ks):
        for b in ks[i + 1:]:
            n = sum(1 for x in je_kanal[a] if any(len(x & y) / len(x | y) >= 0.5 for y in je_kanal[b]))
            if n >= FAMILIE_MIN:
                paare[(a, b)] = n
    eltern = {k: k for k in ks}

    def wurzel(k):
        while eltern[k] != k:
            k = eltern[k]
        return k
    for a, b in paare:
        ra, rb = wurzel(a), wurzel(b)
        if ra != rb:
            eltern[max(ra, rb)] = min(ra, rb)
    return {k: wurzel(k) for k in ks}


def _passend(alt: dict, neu: dict) -> bool:
    return bool(set(json.loads(alt["woerter"])) & set(neu["woerter"])) or \
        len(set(json.loads(alt["videos"])) & set(neu["videos"])) >= 2


def fortschreiben(jetzt: datetime | None = None) -> list[int]:
    """Erkennen und im Meldungsbuch festhalten. Gibt die IDs neuer Meldungen zurück."""
    jetzt = jetzt or uhr.jetzt()
    zeit = uhr.iso(jetzt)
    gefunden = erkennen(jetzt)
    neu_ids = []
    with db.tx() as conn:
        init(conn)
        conn.execute("UPDATE eilmeldungen SET status='abgelaufen' WHERE status='aktiv' AND erkannt_am < ?",
                     (uhr.iso(jetzt - timedelta(hours=GUELTIG_H)),))
        aktive = [dict(r) for r in conn.execute("SELECT * FROM eilmeldungen WHERE erkannt_am >= ?",
                                                (uhr.iso(jetzt - timedelta(hours=GUELTIG_H)),))]
        for m in gefunden:
            alt = next((a for a in aktive if _passend(a, m)), None)
            if alt:
                if alt["status"] == "aktiv":
                    videos = list(dict.fromkeys(json.loads(alt["videos"]) + m["videos"]))
                    kanaele = sorted(set(json.loads(alt["kanaele"])) | set(m["kanaele"]))
                    woe = list(dict.fromkeys(json.loads(alt["woerter"]) + m["woerter"]))[:6]
                    conn.execute("UPDATE eilmeldungen SET aktualisiert=?, videos=?, kanaele=?, woerter=? WHERE id=?",
                                 (zeit, json.dumps(videos), json.dumps(kanaele, ensure_ascii=False),
                                  json.dumps(woe, ensure_ascii=False), alt["id"]))
                continue
            cur = conn.execute(
                "INSERT INTO eilmeldungen (erkannt_am, aktualisiert, woerter, titel, kanaele, videos) VALUES (?,?,?,?,?,?)",
                (zeit, zeit, json.dumps(m["woerter"], ensure_ascii=False), m["titel"],
                 json.dumps(m["kanaele"], ensure_ascii=False), json.dumps(m["videos"])))
            neu_ids.append(cur.lastrowid)
            aktive.append(dict(conn.execute("SELECT * FROM eilmeldungen WHERE id=?", (cur.lastrowid,)).fetchone()))
    return neu_ids


def aktive() -> list[dict]:
    try:
        rs = db.rows("SELECT * FROM eilmeldungen WHERE status='aktiv' AND erkannt_am >= ? ORDER BY id DESC",
                     (uhr.iso(uhr.jetzt() - timedelta(hours=GUELTIG_H)),))
    except Exception:
        return []
    for r in rs:
        for k in ("woerter", "kanaele", "videos"):
            r[k] = json.loads(r[k])
    return rs


def _sprache_ok(v: dict, sprachen: list[str], streng: bool = False) -> bool:
    """Passt die Sprache zu deinen Einstellungen? Ohne Sprachangabe entscheidet der Titel (deutsch erkennbar);
    `streng`: auch bei erlaubtem Englisch muss der Titel dann deutsch oder die Sprache angegeben sein."""
    lang = (v.get("lang") or "").lower()
    if lang:
        return any(lang.startswith(s) for s in sprachen)
    if not streng and any(s.startswith("en") for s in sprachen):
        return True
    return deutsch(v.get("title"))


def auswahl(meldung: dict, pruefen=None) -> dict | None:
    """Das Video, das gesendet wird: ein laufender Livestream, sonst der neueste passende Beitrag.
    `pruefen(ids)` holt den aktuellen Live-Zustand (YouTube-Details); ohne Prüfung zählt der gespeicherte."""
    sprachen = [s.lower() for s in load_config().get("languages", ["de"])]
    ids = list(meldung["videos"])
    if not ids:
        return None
    # passende Livestreams derselben Stunden (sie zählen nicht zur Erkennung, dürfen aber gesendet werden)
    seit = uhr.iso(uhr.jetzt() - timedelta(hours=FENSTER_H + 3))
    mw = set(meldung["woerter"])
    for r in db.rows("SELECT video_id, title, channel_title FROM videos WHERE published_at >= ? "
                     "AND (live IN ('live','upcoming') OR format='live')", (seit,)):
        if len(woerter(r["title"], r["channel_title"]) & mw) >= min(2, len(mw)) and r["video_id"] not in ids:
            ids.append(r["video_id"])
    ph = ",".join("?" * len(ids))
    vs = db.rows(f"SELECT * FROM videos WHERE video_id IN ({ph})", tuple(ids))
    gesendet = {r["video_id"] for r in db.rows(
        f"SELECT video_id FROM program_schedule WHERE video_id IN ({ph}) AND started_at IS NOT NULL", tuple(ids))}
    live_ids = [v["video_id"] for v in vs if v["live"] in ("live", "upcoming")]
    if pruefen and live_ids:
        try:
            pruefen(live_ids)
            vs = db.rows(f"SELECT * FROM videos WHERE video_id IN ({ph})", tuple(ids))
        except Exception:
            pass
    ok = [v for v in vs if v["video_id"] not in gesendet and v["embeddable"] and not v["blocked_here"]
          and _sprache_ok(v, sprachen)]
    live = [v for v in ok if v["live"] == "live"]
    if live:
        return max(live, key=lambda v: v["published_at"] or "") | {"ist_live": True}
    vod = [v for v in ok if v["status"] == "geeignet" and v["format"] in ("nachricht", "kurzbeitrag")]
    return max(vod, key=lambda v: v["published_at"] or "") | {"ist_live": False} if vod else None


def _gesperrt(v: dict, jetzt: datetime) -> str | None:
    from .planner import active_directives
    topics = set(json.loads(v.get("topics") or "[]"))
    for d in active_directives(jetzt):
        if (d["kind"] == "block_topic" and d["target"] in topics) or \
                (d["kind"] == "block_channel" and d["target"] == v.get("channel_id")):
            return f"Regie: {d['label']}"
    return None


def umplanen(pruefen=None) -> int | None:
    """Jüngste noch nicht eingeplante Meldung ins Programm nehmen, wenn die Lage es erlaubt."""
    if not load_config().get("eilmeldungen", True):
        return None
    from . import planner, sender as sd, sendesteuerung as st
    # eingeplant, aber vor der Ausstrahlung wieder verworfen (z. B. Ausschalten) → erneut einplanen
    verworfen = {r["id"] for r in db.rows("SELECT id FROM program_schedule WHERE kind='eilmeldung' "
                                          "AND status='verworfen' AND started_at IS NULL")}
    kandidaten = [m for m in aktive() if not m["eingeplant_id"] or m["eingeplant_id"] in verworfen]
    if not kandidaten:
        return None
    conn = db.connect()
    try:
        zustand = st.zustand(conn)
        sender = sd.aktiv_id(conn)
        try:
            from . import programmabgleich
            rueckkehr = programmabgleich.anzeige(conn).get("rueckkehr")
        except Exception:
            rueckkehr = None
    finally:
        conn.close()
    hinweis = None
    if sender not in UMPLAN_SENDER:
        hinweis = "läuft nur auf Mein Fernsehen und Aktuell"
    elif zustand not in ("sendet", "wiedergabepause"):
        hinweis = "wird beim Einschalten eingeplant"
    elif rueckkehr:
        hinweis = "folgt nach der Rückkehrfolge"
    m = kandidaten[0]
    v = None
    if hinweis is None:
        v = auswahl(m, pruefen)
        if v is None:
            hinweis = "kein abspielbarer Beitrag (Sprache, Einbettung) – nur als Hinweis"
        else:
            hinweis = _gesperrt(v, uhr.jetzt())
    if hinweis:
        with db.tx() as c:
            c.execute("UPDATE eilmeldungen SET hinweis=? WHERE id=?", (hinweis, m["id"]))
        return None
    sid = planner.eilmeldung_einplanen(
        v["video_id"], f"Eilmeldung · {len(m['kanaele'])} Sender berichten" + (" · live" if v["ist_live"] else ""))
    with db.tx() as c:
        c.execute("UPDATE eilmeldungen SET eingeplant_id=?, hinweis=NULL WHERE id=?", (sid, m["id"]))
    return sid


def takt(pruefen=None) -> None:
    """Vom Beschaffungsdienst nach jedem Feed-Durchlauf aufgerufen."""
    fortschreiben()
    umplanen(pruefen)


def anzeige() -> dict | None:
    a = aktive()
    if not a:
        return None
    m = a[0]
    return {"id": m["id"], "titel": m["titel"], "kanaele": m["kanaele"], "seit": m["erkannt_am"],
            "eingeplant": bool(m["eingeplant_id"]), "hinweis": m["hinweis"], "weitere": len(a) - 1}

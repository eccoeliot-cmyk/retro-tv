"""Archiv: Interessen, regelbasierte Klassifizierung, Aufnahme von Videos und Kanälen.

Stufe 1 arbeitet ohne Sprachmodell. Themen werden über Stichwörter der Interessen erkannt,
Formate über Länge und Schlüsselwörter. Qwen ersetzt das später (Stufe 4).
"""

from __future__ import annotations

import bisect
import json
import re
from dataclasses import dataclass, field
from datetime import timedelta

from . import db
from .config import load_config


# --------------------------------------------------------------------------- Interessen

@dataclass
class Interest:
    id: str
    label: str
    keywords: list[str]
    queries: list[str]
    base_weight: float
    current: bool
    active: bool
    patterns: list[re.Pattern] = field(default_factory=list)
    related: list[str] = field(default_factory=list)


def _keyword_pattern(kw: str) -> re.Pattern:
    kw = kw.strip().lower()
    # Kurze Stichwörter nur als ganzes Wort ("ki" ≠ "kino"), längere auch als Wortanfang ("römisch" → "römischen")
    tail = "" if len(kw) >= 5 else r"(?!\w)"
    return re.compile(r"(?<!\w)" + re.escape(kw) + tail)


def load_interests(active_only: bool = True) -> list[Interest]:
    sql = "SELECT * FROM interests" + (" WHERE active=1" if active_only else "") + " ORDER BY created_at, label"
    out = []
    for r in db.rows(sql):
        kws = json.loads(r["keywords"])
        out.append(Interest(
            id=r["id"], label=r["label"], keywords=kws, queries=json.loads(r["queries"]),
            base_weight=r["base_weight"], current=bool(r["current"]), active=bool(r["active"]),
            patterns=[_keyword_pattern(k) for k in kws if k.strip()],
            related=json.loads(r.get("related") or "[]"),
        ))
    return out


def slugify(label: str) -> str:
    s = label.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:40] or "interesse"


# --------------------------------------------------------------------------- Klassifizierung

def match_topics(title: str, description: str, interests: list[Interest], hint: str | None = None) -> list[str]:
    """Titeltreffer zählen doppelt. Ein Thema gilt ab 2 Punkten als erkannt.
    `hint` = Interesse, für das gesucht wurde (+2 Punkte: YouTube hat das Video dafür als relevant eingestuft)."""
    t, d = (title or "").lower(), (description or "").lower()[:1500]
    scored = []
    for it in interests:
        score = 0
        for p in it.patterns:
            if p.search(t):
                score += 2
            elif p.search(d):
                score += 1
        if it.id == hint:
            score += 2
        if score >= 2:
            scored.append((score, it.id))
    scored.sort(reverse=True)
    return [i for _, i in scored[:3]]


_EXCLUDE_KW = re.compile(
    r"zum einschlafen|einschlafen|hörbuch|hörspiel|asmr|sleep|schlafhilfe|meditation|ambient|"
    r"#shorts|reaction|reaktion auf|livestream-aufzeichnung", re.I)
_NEWS_KW = re.compile(r"nachrichten|tagesschau|heute journal|tagesthemen|news|eilmeldung|live-ticker|aktuell|update", re.I)
_DOKU_KW = re.compile(r"doku|dokumentation|reportage|ganze folge|film", re.I)


def classify_format(v: dict) -> tuple[str, str | None]:
    """Liefert (Format, Ausschlussgrund oder None)."""
    dur = v.get("duration_s") or 0
    text = f"{v.get('title', '')} {v.get('description', '')[:300]}"
    if v.get("live") in ("live", "upcoming"):
        return "live", "Livestream (Stufe 1 noch nicht im Programm)"
    if dur and dur < 90:
        return "short", "kürzer als 90 Sekunden"
    if _EXCLUDE_KW.search(text):
        return "sonstiges", "Einschlaf-/Hörbuch-/Kompilationsformat"
    if dur > 4.5 * 3600:
        return "ueberlang", "länger als 4,5 Stunden"
    if dur and dur <= 20 * 60 and _NEWS_KW.search(text):
        return "nachricht", None
    if dur >= 20 * 60 and _DOKU_KW.search(text):
        return "doku", None
    if dur < 12 * 60:
        return "kurzbeitrag", None
    if dur < 40 * 60:
        return "reportage", None
    return "doku", None


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"\w+", (title or "").lower())
    return {w for w in words if len(w) >= 4 and not w.isdigit()}


# --------------------------------------------------------------------------- Aufnahme

def ingest(videos: list[dict], source: str, hint: str | None = None) -> int:
    """Speichert Videos (mit Details) im Archiv, klassifiziert sie und pflegt die Kanäle.
    Gibt die Anzahl neu aufgenommener Videos zurück."""
    if not videos:
        return 0
    interests = load_interests()
    languages = [l.lower() for l in load_config().get("languages", ["de"])]
    ts = db.now_iso()
    new = 0
    with db.tx() as conn:
        for v in videos:
            fmt, why = classify_format(v)
            topics = match_topics(v.get("title", ""), v.get("description", ""), interests, hint)
            if why is None and not v.get("embeddable"):
                why = "nicht einbettbar"
            if why is None and v.get("blocked_here"):
                why = "in dieser Region gesperrt"
            # Nur ausschließen, wenn der Kanal die Sprache ausdrücklich angibt – viele deutsche Videos tun das nicht
            lang = v.get("lang") or ""
            if why is None and lang and not any(lang.startswith(l) for l in languages):
                why = f"Sprache: {lang}"
            status = "ausgeschlossen" if why else "geeignet"
            existed = conn.execute("SELECT 1 FROM videos WHERE video_id=?", (v["video_id"],)).fetchone()
            conn.execute(
                """INSERT INTO videos (video_id, channel_id, channel_title, title, description, published_at,
                       duration_s, embeddable, blocked_here, live, views, thumbnail, format, topics, status,
                       exclude_reason, source, first_seen, last_checked, lang)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(video_id) DO UPDATE SET
                       title=excluded.title, description=excluded.description, duration_s=excluded.duration_s,
                       embeddable=excluded.embeddable, blocked_here=excluded.blocked_here, live=excluded.live,
                       views=excluded.views, thumbnail=excluded.thumbnail, format=excluded.format,
                       topics=excluded.topics, lang=excluded.lang,
                       status=CASE WHEN videos.exclude_reason IN ('nicht abspielbar','nicht mehr verfügbar','Doppelung','veraltet')
                                   THEN videos.status ELSE excluded.status END,
                       exclude_reason=CASE WHEN videos.exclude_reason IN ('nicht abspielbar','nicht mehr verfügbar','Doppelung','veraltet')
                                   THEN videos.exclude_reason ELSE excluded.exclude_reason END,
                       last_checked=excluded.last_checked""",
                (v["video_id"], v.get("channel_id"), v.get("channel_title"), v.get("title"), v.get("description"),
                 v.get("published_at"), v.get("duration_s"), int(bool(v.get("embeddable"))),
                 int(bool(v.get("blocked_here"))), v.get("live"), v.get("views"), v.get("thumbnail"),
                 fmt, json.dumps(topics), status, why, source, ts, ts, v.get("lang") or None),
            )
            if not existed:
                new += 1
            if v.get("channel_id"):
                conn.execute(
                    """INSERT INTO channels (channel_id, title, status, hits, first_seen, status_by, kind, kind_by)
                       VALUES (?,?, 'entdeckt', 0, ?, 'auto', ?, 'auto')
                       ON CONFLICT(channel_id) DO UPDATE SET title=excluded.title,
                         kind=CASE WHEN channels.kind_by='nutzer' THEN channels.kind ELSE excluded.kind END""",
                    (v["channel_id"], v.get("channel_title"), ts, detect_channel_kind(v.get("channel_title") or "")),
                )
                if topics and not existed and status == "geeignet":
                    conn.execute("UPDATE channels SET hits=hits+1 WHERE channel_id=?", (v["channel_id"],))
        # Kanäle mit mehreren passenden Funden kommen auf Probe – ihr RSS-Feed wird dann regelmäßig gelesen.
        # Öffentlich-rechtliche Kanäle schon nach einem passenden Fund.
        conn.execute("UPDATE channels SET status='probe' WHERE status='entdeckt' AND status_by='auto' "
                     "AND (hits>=2 OR (hits>=1 AND kind='oeffentlich'))")
    dedupe([v["video_id"] for v in videos])
    return new


# --------------------------------------------------------------------------- Kanalarten

CHANNEL_KINDS = {
    "oeffentlich": "öffentlich-rechtlich",
    "verlag": "Verlag / Privatsender",
    "unabhaengig": "unabhängiger Journalismus",
    "erklaer": "Erklärformat",
    "kommentar": "Kommentar / Meinung",
}

_KIND_PATTERNS = [
    ("oeffentlich", re.compile(
        r"\b(ard|zdf|zdfinfo|zdfheute|arte(?:de|fr)?|terra x|tagesschau|tagesthemen|deutschlandfunk|dlf|swr|ndr|wdr|br24|"
        r"bayerischer rundfunk|mdr|hr-|rbb|phoenix|3sat|funk|strg_f|y-kollektiv|reporter|die frage|deutsche welle|dw |"
        r"orf|srf|panorama|monitor|frontal|mrwissen2go|maithink|quarks|planet wissen|doku \| ard|ard-?mediathek)\b", re.I)),
    ("verlag", re.compile(
        r"\b(welt|spiegel|zeit online|die zeit|faz|süddeutsche|stern|focus|n-tv|ntv|rtl|bild|handelsblatt|"
        r"tagesspiegel|nzz|galileo|prosieben|sat\.1|kabel eins|servus ?tv|n24|euronews)\b", re.I)),
]


def detect_channel_kind(title: str) -> str | None:
    for kind, pattern in _KIND_PATTERNS:
        if pattern.search(title or ""):
            return kind
    return None


# --------------------------------------------------------------------------- Doppelungen

_KIND_RANK = {"oeffentlich": 3, "verlag": 2, "unabhaengig": 2, "erklaer": 1}
_STATUS_RANK = {"pool": 3, "probe": 2, "entdeckt": 1}


_EPISODE = re.compile(r"(?:folge|teil|episode|part|staffel)\s*(\d+)|\b(1[5-9]\d\d|20\d\d)\b", re.I)


def _episode_marks(title: str) -> frozenset:
    """Folgennummern und Jahreszahlen im Titel – nur vergleichen, wenn beide Titel welche haben."""
    marks = frozenset(a or b for a, b in _EPISODE.findall(title or ""))
    return marks


def _keeper_rank(v: dict) -> tuple:
    return (_KIND_RANK.get(v["kind"] or "", 0), _STATUS_RANK.get(v["cstatus"] or "", 0), v["views"] or 0)


def dedupe(video_ids: list[str] | None = None) -> int:
    """Gleicher Inhalt auf mehreren Kanälen (Reuploads, Zweitverwertung): nur die beste Fassung bleibt.
    Kriterium: nahezu gleiche Länge (±2 %, mind. 5 s) und ähnlicher Titel. Gibt die Zahl markierter Doppelungen zurück."""
    sql = """SELECT v.video_id, v.title, v.duration_s, v.channel_id, v.views, c.kind, c.status AS cstatus
             FROM videos v LEFT JOIN channels c ON c.channel_id=v.channel_id
             WHERE v.status='geeignet' AND v.duration_s >= 600"""
    pool = db.rows(sql)
    by_id = {v["video_id"]: v for v in pool}
    targets = [by_id[i] for i in (video_ids or by_id.keys()) if i in by_id]
    for v in pool:
        v["tokens"] = title_tokens(v["title"])
    pool.sort(key=lambda v: v["duration_s"])
    durations = [v["duration_s"] for v in pool]
    losers: dict[str, str] = {}
    for v in targets:
        if v["video_id"] in losers:
            continue
        tol = max(5, v["duration_s"] * 0.02)
        lo = bisect.bisect_left(durations, v["duration_s"] - tol)
        hi = bisect.bisect_right(durations, v["duration_s"] + tol)
        for o in pool[lo:hi]:
            if o["video_id"] == v["video_id"] or o["video_id"] in losers or o["channel_id"] == v["channel_id"]:
                continue
            mv, mo = _episode_marks(v["title"]), _episode_marks(o["title"])
            if mv and mo and not (mv & mo):
                continue                      # verschiedene Folgen/Jahre einer Reihe sind keine Doppelung
            union = v["tokens"] | o["tokens"]
            sim = len(v["tokens"] & o["tokens"]) / len(union) if union else 0
            exact = abs(o["duration_s"] - v["duration_s"]) <= 2
            if sim >= 0.6 or (exact and sim >= 0.25):
                keep, lose = (v, o) if _keeper_rank(v) >= _keeper_rank(o) else (o, v)
                losers[lose["video_id"]] = keep["video_id"]
                if lose is v:
                    break
    if losers:
        with db.tx() as conn:
            for lose, keep in losers.items():
                conn.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason='Doppelung', duplicate_of=? "
                             "WHERE video_id=?", (keep, lose))
    return len(losers)


# --------------------------------------------------------------------------- Archivpflege

def expire_news(max_age_days: int = 5) -> int:
    """Nachrichten veralten: nach einigen Tagen nicht mehr senden."""
    limit = (db.now() - timedelta(days=max_age_days)).isoformat(timespec="seconds")
    with db.tx() as conn:
        cur = conn.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason='veraltet' "
                           "WHERE status='geeignet' AND format='nachricht' AND published_at < ?", (limit,))
        return cur.rowcount


def mark_unplayable(video_id: str) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason='nicht abspielbar' WHERE video_id=?",
                     (video_id,))


def apply_languages() -> int:
    """Nach Änderung der erlaubten Sprachen: wegen Sprache ausgeschlossene Videos neu bewerten (und umgekehrt)."""
    languages = [l.lower() for l in load_config().get("languages", ["de"])]
    ok = lambda lang: not lang or any(lang.lower().startswith(l) for l in languages)  # noqa: E731
    back, out = [], []
    for r in db.rows("SELECT video_id, lang, status, exclude_reason FROM videos "
                     "WHERE exclude_reason LIKE 'Sprache:%' OR (status='geeignet' AND lang IS NOT NULL)"):
        if r["status"] == "ausgeschlossen" and ok(r["lang"]):
            back.append(r["video_id"])
        elif r["status"] == "geeignet" and not ok(r["lang"]):
            out.append(r["video_id"])
    with db.tx() as conn:
        for vid in back:
            conn.execute("UPDATE videos SET status='geeignet', exclude_reason=NULL WHERE video_id=?", (vid,))
        for vid in out:
            conn.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason=? WHERE video_id=?",
                         ("Sprache: " + (db.one("SELECT lang FROM videos WHERE video_id=?", (vid,))["lang"] or ""), vid))
    if back:
        dedupe(back)
    return len(back) - len(out)


def reclassify_all() -> None:
    """Nach Änderung der Interessen: Themen aller Videos neu bestimmen."""
    interests = load_interests()
    with db.tx() as conn:
        for r in conn.execute("SELECT video_id, title, description, source FROM videos").fetchall():
            hint = None
            if (r["source"] or "").startswith("search:"):
                hint = r["source"].split(":", 2)[1]
            topics = match_topics(r["title"], r["description"], interests, hint)
            conn.execute("UPDATE videos SET topics=? WHERE video_id=?", (json.dumps(topics), r["video_id"]))

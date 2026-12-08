"""Programmredaktion: Videowert × Platzwert → rollierender Programmplan.

Videowert  – wie gut ist das Video für dich? (programmunabhängig)
Platzwert  – wie gut passt es jetzt an diese Stelle? (abhängig vom Programmverlauf)
"""

from __future__ import annotations

import functools
import json
import math
import random
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import analysis, db, favorites, schedule, sehverzeichnis, sendeplaetze, serien, youtube
from . import sender as sd
from .catalog import Interest, load_interests, mark_unplayable, title_tokens
from .config import load_config
from .profile import Profile, apply_channel_lifecycle, compute, zuletzt

WIEDERHOLUNG_MAX = 40         # erst wenn alles schon lief: so viele der am längsten nicht gezeigten kommen wieder
CONTEXT_HOURS = 6             # Rückblick für Sättigung und Abwechslung
MAX_PLANNED = 12
RECHECK_HOURS = 12            # Verfügbarkeit vor der Ausstrahlung erneut prüfen
RESUME_DAYS = 3               # Unterbrochenes so lange als Fortsetzung anbieten
RESUME_FIRST_HOURS = 12       # beim Einschalten direkt fortsetzen, wenn die Unterbrechung so kurz her ist


_programm_lock = threading.RLock()


def _seriell(fn):
    """Programmänderungen nacheinander – zwei gleichzeitige Klicks dürfen nicht doppelt planen."""
    @functools.wraps(fn)
    def wrapper(*a, **k):
        with _programm_lock:
            return fn(*a, **k)
    return wrapper


@dataclass
class Slot:
    video_id: str
    channel_id: str
    topics: list[str]
    format: str
    kind: str
    tokens: set[str]
    at: datetime | None = None
    duration: float = 0.0


# --------------------------------------------------------------------------- Hilfen

def _sendeschluss(now: datetime) -> datetime:
    """Nächster Sendeschluss: 4 Uhr Ortszeit – „heute“ endet nicht um Mitternacht."""
    return schedule.sendeschluss(now)


def active_directives(now: datetime) -> list[dict]:
    return [d for d in db.rows("SELECT * FROM directives WHERE active=1")
            if (db.parse_ts(d["until"]) or now) > now]


def _candidates(profile: Profile, now: datetime, exclude_ids: set[str]) -> list[dict]:
    blocked_channels = {r["channel_id"] for r in db.rows("SELECT channel_id FROM channels WHERE status='ausgeschlossen'")}
    # Was einmal gesehen wurde, läuft nicht wieder – erst wenn für diesen Sender alles schon gesehen ist
    # (Wiederholung). Nur eingeplant oder kurz angespielt zählt nicht als gesehen.
    aired = sehverzeichnis.gesehen(db.rows)
    directives = active_directives(now)
    blocked_topics = {d["target"] for d in directives if d["kind"] == "block_topic"}
    blocked_channels |= {d["target"] for d in directives if d["kind"] == "block_channel"}
    blocked_formats = {d["target"] for d in directives if d["kind"] == "block_format"}
    max_len = min((int(d["target"]) for d in directives if d["kind"] == "max_length"), default=None)
    boosts = [d for d in directives if d["kind"] in ("boost_topic", "dampen_topic", "prefer_format", "boost_channel")]
    channel_info = {r["channel_id"]: r for r in db.rows("SELECT channel_id, status, kind FROM channels")}
    favs = favorites.matchers()
    resume = _resumables(now)
    prof = sd.aktiv()
    # schon in der Programmliste (z. B. Fortsetzung aus der Rückkehrfolge) → nicht noch einmal einplanen
    planned_ids = {r["video_id"] for r in db.rows("SELECT video_id FROM program_schedule WHERE status IN ('laeuft','geplant')")}
    # auf YouTube gesehen, aber ohne Video-ID im Verlauf → über den Titel erkennen
    seen_titles = {(r["title"] or "").lower() for r in db.rows("SELECT title FROM watch_history")}
    gemieden = sendeplaetze.gemieden()
    out, wdh = [], []
    rows = db.rows("SELECT * FROM videos WHERE status='geeignet' AND embeddable=1 AND blocked_here=0")
    analyses = analysis.get([r["video_id"] for r in rows])
    for v in rows:
        vid = v["video_id"]
        if (vid in exclude_ids and vid not in resume) or vid in planned_ids:
            continue
        if vid in gemieden and vid not in resume:   # Taste PROGRAMM: das bisher Geplante nicht gleich wieder
            continue
        if vid not in aired and (vid in profile.completed or (v["title"] or "").lower() in seen_titles):
            aired[vid] = ""                       # gesehen, Zeitpunkt unbekannt
        wiederholung = vid in aired and vid not in resume
        if v["channel_id"] in blocked_channels:
            continue
        v["topics"] = json.loads(v["topics"] or "[]")
        if blocked_topics.intersection(v["topics"]) or v["format"] in blocked_formats:
            continue
        if max_len and (v["duration_s"] or 0) > max_len * 60 * 1.15:
            continue
        an = analyses.get(vid)
        if an and not v["topics"] and an["topics"]:
            v["topics"] = an["topics"]          # Modell erkennt ein Thema, das die Stichwörter verpassen
        if not sd.passt(v, now, prof):           # Profil des eingeschalteten Senders
            continue
        v["_an"] = an
        v["_dir"], v["_dir_label"] = _directive_bonus(v, boosts)
        info = channel_info.get(v["channel_id"]) or {}
        v["channel_status"] = info.get("status") or "entdeckt"
        v["channel_kind"] = info.get("kind")
        v["favs"] = favorites.match(v, favs)
        v["tokens"] = title_tokens(v["title"])
        if vid in resume:
            v["resume_s"], v["interrupted_at"] = resume[vid]
        if wiederholung:
            v["wiederholung"] = True
            wdh.append(v)
        else:
            out.append(v)
    if not [v for v in out if not v.get("resume_s")] and wdh:
        out += sorted(wdh, key=lambda v: aired[v["video_id"]])[:WIEDERHOLUNG_MAX]   # am längsten nicht gezeigt zuerst
    return out


def _directive_bonus(v: dict, boosts: list[dict]) -> tuple[float, str | None]:
    """Regie-Wünsche („Mehr Antike“, „Bevorzugt Dokus“, „Weniger KI“) als Zu- oder Abschlag auf den Videowert."""
    bonus, label = 0.0, None
    for d in boosts:
        k, t = d["kind"], d["target"]
        if (k == "boost_topic" and t in v["topics"]) or (k == "boost_channel" and t == v["channel_id"]):
            bonus += 0.45
            label = label or d["label"]
        elif k == "prefer_format" and v["format"] == t:
            bonus += 0.3
            label = label or d["label"]
        elif k == "dampen_topic" and t in v["topics"]:
            bonus -= 0.35
    return bonus, label


def _resumables(now: datetime) -> dict[str, tuple[float, datetime]]:
    """Unterbrochene Sendungen (Fernseher ausgeschaltet), die sich fortsetzen lassen → {video_id: (Position, Zeitpunkt)}.
    Weggeschaltetes gehört nicht dazu: Der Sender läuft im Hintergrund weiter (geparkt) – zurück ist man dort,
    wo die Sendung inzwischen wäre, oder schon bei der nächsten."""
    since = (now - timedelta(days=RESUME_DAYS)).isoformat(timespec="seconds")
    out: dict[str, tuple[float, datetime]] = {}
    for r in db.rows(
            """SELECT s.video_id, s.started_at, s.ended_at, v.duration_s FROM program_schedule s
               JOIN videos v ON v.video_id=s.video_id
               WHERE s.status='unterbrochen' AND s.started_at >= ? ORDER BY s.id""", (since,)):
        # später erneut gelaufen (und nicht wieder unterbrochen)? Dann nicht mehr anbieten
        later = db.one("SELECT status FROM program_schedule WHERE video_id=? AND started_at > ? ORDER BY id DESC LIMIT 1",
                       (r["video_id"], r["started_at"]))
        if later and later["status"] != "unterbrochen":
            out.pop(r["video_id"], None)
            continue
        pos = db.one("SELECT MAX(position) AS p FROM events WHERE video_id=? AND ts >= ?",
                     (r["video_id"], r["started_at"]))["p"] or 0
        dur = r["duration_s"] or 0
        if 60 <= pos <= dur - 180:
            out[r["video_id"]] = (max(0.0, float(pos) - 10), db.parse_ts(r["ended_at"] or r["started_at"]) or now)
        else:
            out.pop(r["video_id"], None)
    return out


# --------------------------------------------------------------------------- Bewertungen

def video_value(v: dict, profile: Profile, interests: dict[str, Interest], now: datetime) -> float:
    max_w = max(profile.weights.values() or [1.0]) or 1.0
    ws = sorted((profile.weights.get(t, 0.0) for t in v["topics"]), reverse=True)
    interest = (ws[0] + 0.3 * sum(ws[1:2])) / max_w if ws else 0.1
    interest *= profile.saturation_factor(v["topics"])      # kürzlich viel davon gesehen → vorerst weniger

    quality = {"pool": 0.9, "probe": 0.7, "zurueckgestellt": 0.35}.get(v["channel_status"], 0.55)
    quality += 0.3 * profile.channel_score.get(v["channel_id"], 0.0)
    quality += {"oeffentlich": 0.12, "verlag": 0.05, "unabhaengig": 0.05, "kommentar": -0.15}.get(v["channel_kind"] or "", 0.0)
    if "reupload" in (v["title"] or "").lower():
        quality -= 0.15
    quality += 0.15 * min(1.0, math.log10((v["views"] or 0) + 1) / 6)
    quality += 0.15 * profile.format_score.get(v["format"], 0.0)   # Machart, die du magst
    an = v.get("_an")
    clickbait = an["clickbait"] if an and an["clickbait"] is not None else analysis.clickbait_heuristic(v["title"])
    quality -= 0.12 * clickbait                                        # reißerisch: leichter Abzug
    if an and an["depth"] is not None:
        quality += 0.12 * (an["depth"] - 0.5) * (an["confidence"] or 0.6)

    published = db.parse_ts(v["published_at"]) or now
    age_h = max(0.0, (now - published).total_seconds() / 3600)
    is_current = v["format"] == "nachricht" or any(interests[t].current for t in v["topics"] if t in interests)
    fresh = math.exp(-age_h / 48) if is_current else (1.0 if age_h < 24 * 14 else 0.85)

    confidence = 1.0 if len(v["description"] or "") > 80 else 0.85
    value = (0.5 * interest + 0.3 * quality + 0.2 * fresh) * confidence
    value += v.get("_dir", 0.0)          # aktive Regie-Wünsche
    if v.get("favs"):
        # steht auf deinem Notizzettel – Kanäle etwas schwächer, damit ein großer Lieblingskanal nicht alles füllt
        value += 0.35 if any(f["kind"] != "kanal" for f in v["favs"]) else 0.15
    return value


def place_value(v: dict, ctx: list[Slot], at: datetime | None = None, profile: Profile | None = None) -> float:
    p = 0.0
    topics = set(v["topics"])
    theme = sd.theme_at(at) if at else None
    if theme and theme in topics:
        # Themenabend: das Thema darf den Block prägen – kein Wechselzwang, keine Sättigung
        p += 0.3
        topics = topics - {theme}
    prev = ctx[-1] if ctx else None
    # Länge der aktuellen Themenkette (rückwärts, solange Themen überlappen)
    run = 0
    chain_topics = set(prev.topics) if prev else set()
    for s in reversed(ctx):
        if chain_topics.intersection(s.topics):
            run += 1
        else:
            break
    if prev and topics.intersection(prev.topics):
        p += 0.25 if run < 3 else -0.6          # roter Faden – aber nach 3 Beiträgen Themenwechsel
    elif run >= 3 and not (theme and theme in v["topics"]):
        p += 0.15                               # erwünschter Wechsel nach langer Kette
    # Sättigung: dasselbe Thema in den letzten Stunden
    p -= 0.12 * sum(1 for s in ctx if topics.intersection(s.topics))
    # Kanalvielfalt
    if prev and prev.channel_id == v["channel_id"]:
        p -= 0.35
    p -= 0.2 * sum(1 for s in ctx if s.channel_id == v["channel_id"])
    # Formatrhythmus
    if prev and prev.format == "doku" and v["format"] == "doku":
        p -= 0.15
    if len(ctx) >= 2 and all(s.format in ("kurzbeitrag", "nachricht") for s in ctx[-2:]) and v["format"] in ("doku", "reportage"):
        p += 0.1
    # Doppelungen (gleiches Thema, nahezu gleicher Titel)
    for s in ctx:
        if s.tokens and v["tokens"]:
            overlap = len(s.tokens & v["tokens"]) / len(s.tokens | v["tokens"])
            if overlap >= 0.5:
                p -= 1.0
                break
    if at:
        p += _slot_fit(v, at, profile)
    return p


@functools.lru_cache(maxsize=16)
def _vorzug_muster(muster: str):
    import re
    return re.compile(muster, re.I)


def _slot_fit(v: dict, at: datetime, profile: Profile | None) -> float:
    """Passt das Video an diesen Sendeplatz? Format, Länge und pünktlicher Beginn fester Blöcke."""
    blk = sd.block_at(at)
    p = 0.0
    fmt_pref = (blk.get("formate") or {}).get(v["format"])
    if fmt_pref is not None:
        p += 0.4 * (fmt_pref - 0.6)
    vorzug = blk.get("vorzug")                          # Sender mag bestimmte Titel besonders (Comedy: Stand-up)
    if vorzug and _vorzug_muster(vorzug["muster"]).search(v.get("title") or ""):
        p += float(vorzug.get("bonus", 0.5))
    dur_min = (v["duration_s"] or 0) / 60
    max_min = float(blk.get("max_min") or 120)
    if profile and profile.too_long:
        max_min /= 1 + 0.3 * profile.too_long          # „zu lang“ gemeldet → kürzere Beiträge
    if dur_min > max_min:
        p -= 0.6 * min(1.0, (dur_min - max_min) / max_min)
    if dur_min < float(blk.get("min_min") or 0):
        p -= 0.25
    # Feste Blöcke (z. B. 20:15) sollen pünktlich beginnen: nicht hineinragen, Lücke möglichst füllen
    end = at + timedelta(seconds=v["duration_s"] or 0)
    # feste Nachrichtenzeiten: lange Sendungen sollen nicht weit darüber hinaus laufen
    if v.get("format") != "nachricht" and _nachrichten_aktiv(profile):
        for t in schedule.nachrichten_termine(at + NACHRICHTEN_VOR, end):
            ueber = (end - t).total_seconds() / 60
            if ueber > 10:
                p -= 0.5 * min(1.0, ueber / 30)
            break
    for t, b in sd.starts_between(at, end + timedelta(minutes=8)):
        if not b.get("fest"):
            continue
        overrun = (end - t).total_seconds() / 60
        if overrun > 3:
            p -= 0.9 * min(1.0, overrun / 30)
        elif overrun >= -8:
            p += 0.25                                     # endet passend zum Blockbeginn
        break
    return p


def _reason(v: dict, kind: str, ctx: list[Slot], interests: dict[str, Interest]) -> str:
    grund = _reason_text(v, kind, ctx, interests)
    return f"Wiederholung · {grund}" if v.get("wiederholung") else grund


def _reason_text(v: dict, kind: str, ctx: list[Slot], interests: dict[str, Interest]) -> str:
    labels = [interests[t].label for t in v["topics"] if t in interests]
    if kind == "fortsetzung":
        return f"Fortsetzung · ab Minute {int(v['resume_s'] // 60)}"
    if kind == "themenabend":
        theme = v.get("_theme")
        return "Themenabend · " + (interests[theme].label if theme in interests else (labels[0] if labels else ""))
    if kind == "regulaer" and v.get("_dir_label") and v.get("_dir", 0) > 0:
        return f"Auf Wunsch · {v['_dir_label']}"
    if v.get("favs") and (kind == "favorit" or kind == "regulaer"):
        f = v["favs"][0]
        ep = favorites.episode_number(v["title"]) if f["kind"] == "serie" else None
        return f"Vom Notizzettel · {favorites.KINDS[f['kind']]}: {f['text']}" + (f" (Folge {ep})" if ep else "")
    if kind == "nachrichten":
        if v.get("_termin"):
            return f"Nachrichten um {v['_termin'].strftime('%H')} Uhr" + (f" · {labels[0]}" if labels else "")
        return "Aktuell" + (f" · {labels[0]}" if labels else "")
    if kind == "entdeckung":
        src = (v.get("source") or "").split(":", 2)
        if not labels and len(src) == 3 and src[0] == "bridge" and src[1] in interests:
            return f"Brücke · von {interests[src[1]].label} zu „{src[2]}“"
        if v["channel_status"] == "entdeckt":
            return f"Entdeckung · neuer Kanal {v['channel_title']}"
        return "Entdeckung · " + (labels[0] if labels else "abseits deiner Themen")
    prev = ctx[-1] if ctx else None
    if prev and labels and set(v["topics"]).intersection(prev.topics):
        return f"Anschluss · {labels[0]}"
    if labels:
        return f"Weil dich {labels[0]} interessiert"
    return "Abwechslung"


# --------------------------------------------------------------------------- Planung

def _context(now: datetime) -> list[Slot]:
    since = (now - timedelta(hours=CONTEXT_HOURS)).isoformat(timespec="seconds")
    rs = db.rows(
        """SELECT s.video_id, s.kind, s.status, s.started_at, v.channel_id, v.topics, v.format, v.title,
                  CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
           JOIN videos v ON v.video_id = s.video_id
           WHERE (s.started_at IS NOT NULL AND s.started_at >= ? AND s.status NOT IN ('ausgefallen','verworfen'))
              OR s.status IN ('laeuft','geplant')
           ORDER BY CASE WHEN s.status='geplant' THEN 1 ELSE 0 END, COALESCE(s.started_at, s.created_at), s.id""",
        (since,))
    out = []
    t = now
    for r in rs:
        at = (db.parse_ts(r["started_at"]) if r["started_at"] else None) or t
        out.append(Slot(r["video_id"], r["channel_id"], json.loads(r["topics"] or "[]"), r["format"], r["kind"],
                        title_tokens(r["title"]), at, float(r["duration_s"] or 0)))
        if r["status"] in ("laeuft", "geplant"):
            t = max(t, at + timedelta(seconds=r["duration_s"] or 0))
    return out


NACHRICHTEN_VOR = timedelta(minutes=10)      # feste Nachrichten dürfen so viel früher …
NACHRICHTEN_NACH = timedelta(minutes=40)     # … oder später kommen („ca. 12 Uhr“)
NACHRICHTEN_ABNEIGUNG = -0.35                # Machart „Nachricht“ so schlecht bewertet → keine festen Nachrichten


def _nachrichten_aktiv(profile: Profile | None) -> bool:
    if not sd.aktiv().get("sendeschema", True):
        return False
    return not (profile and profile.format_score.get("nachricht", 0.0) <= NACHRICHTEN_ABNEIGUNG)


def _nachrichten_termin(at: datetime, ctx: list[Slot], profile: Profile | None) -> datetime | None:
    """Feste Nachrichtenzeit, deren Fenster `at` trifft und die noch keine Nachrichten hatte."""
    if not _nachrichten_aktiv(profile):
        return None
    for t in schedule.nachrichten_termine(at - NACHRICHTEN_NACH, at + NACHRICHTEN_VOR):
        if not any(s.kind == "nachrichten" and s.at and s.at >= t - timedelta(minutes=30) for s in ctx):
            return t
    return None


def _choose(cands: list[dict], ctx: list[Slot], profile: Profile, interests: dict[str, Interest],
            now: datetime, share: float, at: datetime | None = None,
            resume_first: bool = False) -> tuple[dict, str] | None:
    """Wählt das Video für den Sendeplatz, der um `at` beginnt."""
    at = at or now
    if not cands:
        return None
    blk = sd.block_at(at)
    theme = sd.theme_at(at)
    pv = lambda v: place_value(v, ctx, at, profile)  # noqa: E731

    # 0) Fortsetzung: Unterbrochenes (Fernseher aus) läuft ab der letzten Stelle weiter
    resumables = [v for v in cands if v.get("resume_s")]
    if resumables and "fortsetzung" not in [s.kind for s in ctx[-4:]]:
        if resume_first:
            fresh = [v for v in resumables
                     if (now - v["interrupted_at"]).total_seconds() < RESUME_FIRST_HOURS * 3600]
            if fresh:
                return max(fresh, key=lambda v: v["interrupted_at"]), "fortsetzung"
        elif blk.get("fortsetzung"):
            for v in resumables:
                v["_value"] = video_value(v, profile, interests, now)
            best = max(resumables, key=lambda v: v["_value"] + 0.5 * pv(v))
            if best["_value"] + 0.5 * pv(best) > 0.4:
                return best, "fortsetzung"
    cands = [v for v in cands if not v.get("resume_s")]
    if not cands:
        return None

    # Feste Regel: nie zweimal hintereinander derselbe Kanal, solange es Alternativen gibt
    if ctx:
        others = [v for v in cands if v["channel_id"] != ctx[-1].channel_id]
        cands = others or cands
    for v in cands:
        v["_value"] = video_value(v, profile, interests, now)

    # 1a) Feste Nachrichtenzeit (Mein Fernsehen: ca. 12, 15 und 20 Uhr) – außer bei Abneigung gegen Nachrichten
    termin = _nachrichten_termin(at, ctx, profile)
    if termin:
        news = [v for v in cands if v["format"] == "nachricht"
                and (now - (db.parse_ts(v["published_at"]) or now)).total_seconds() < 36 * 3600]
        if news:
            best = max(news, key=lambda v: v["_value"] + pv(v) + random.uniform(0, 0.05))
            best["_termin"] = termin
            return best, "nachrichten"

    # 1b) Nachrichtenplatz: Abstand je Block (z. B. im Frühprogramm alle 45 Minuten, nie in der Hauptsendung)
    gap = int(blk.get("nachrichten_min") or 0)
    if gap:
        last_news = max((s.at for s in ctx if s.kind == "nachrichten" and s.at), default=None)
        if last_news is None or (at - last_news).total_seconds() >= gap * 60:
            news = [v for v in cands if v["format"] == "nachricht"
                    and (now - (db.parse_ts(v["published_at"]) or now)).total_seconds() < 36 * 3600]
            if news:
                return max(news, key=lambda v: v["_value"] + pv(v) + random.uniform(0, 0.05)), "nachrichten"

    # 2) Themenabend: ein Thema prägt den Block
    if theme:
        themed = [v for v in cands if theme in v["topics"] and v["format"] in ("doku", "reportage", "kurzbeitrag")]
        if themed:
            best = max(themed, key=lambda v: v["_value"] + pv(v) + random.uniform(0, 0.05))
            if pv(best) > -0.5:            # passt noch hinein (z. B. nicht über den nächsten festen Block)
                best["_theme"] = theme
                return best, "themenabend"

    # 3) Favoritenplatz: etwa jede vierte Sendung kommt vom Notizzettel
    if not theme and "favorit" not in [s.kind for s in ctx[-3:]]:
        fav_cands = [v for v in cands if v["favs"]]
        if fav_cands:
            def fav_score(v):
                score = v["_value"] + pv(v) + random.uniform(0, 0.05)
                ep = favorites.episode_number(v["title"]) if any(f["kind"] == "serie" for f in v["favs"]) else None
                if ep is not None:
                    score += 0.3 - 0.01 * min(ep, 30)   # Serien möglichst in Folgenreihenfolge
                return score
            return max(fav_cands, key=fav_score), "favorit"

    # 4) Entdeckungsplatz: Zielanteil (Standard 20 %) der letzten zehn Sendungen
    recent = ctx[-10:]
    if not theme and recent and sum(1 for s in recent if s.kind == "entdeckung") < share * max(5, len(recent)):
        weights = sorted(w for w in profile.weights.values() if w > 0)
        median = weights[len(weights) // 2] if weights else 0
        aired_channels = {r["channel_id"] for r in db.rows(
            "SELECT DISTINCT v.channel_id FROM program_schedule s JOIN videos v ON v.video_id=s.video_id "
            "WHERE s.started_at IS NOT NULL")}
        # Entdeckung = noch nie gesendeter Kanal, Video ohne erkanntes Thema oder ein Thema unter dem Median
        disc = [v for v in cands if (v["channel_status"] == "entdeckt" and v["channel_id"] not in aired_channels)
                or not v["topics"] or max(profile.weights.get(t, 0) for t in v["topics"]) < 0.9 * median]
        if disc:
            best = max(disc, key=lambda v: 0.6 * v["_value"] + pv(v) + random.uniform(0, 0.15))
            return best, "entdeckung"

    # 5) Regulär: beste Kandidaten nach Videowert, dann der mit dem besten Platzwert
    top = sorted(cands, key=lambda v: v["_value"], reverse=True)[:60]
    best = max(top, key=lambda v: v["_value"] + 0.8 * pv(v) + random.uniform(0, 0.06))
    return best, "regulaer"


LIVE_MAX_S = 15 * 60          # Livestream (nur bei Eilmeldungen): so lange bleibt er auf Sendung


def _dauer(r: dict) -> float:
    """Sendedauer; ein Livestream hat keine Länge und läuft höchstens LIVE_MAX_S."""
    if r.get("kind") == "eilmeldung" and not r.get("duration_s"):
        return LIVE_MAX_S
    return r.get("duration_s") or 0


def _planned_end(now: datetime) -> tuple[datetime, int]:
    planned = db.rows(
        """SELECT s.status, s.kind, s.started_at, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
           JOIN videos v ON v.video_id=s.video_id
           WHERE s.status IN ('laeuft','geplant') ORDER BY CASE WHEN s.status='laeuft' THEN 0 ELSE 1 END, s.id""")
    end = now
    for s in planned:
        start = (db.parse_ts(s["started_at"]) if s["status"] == "laeuft" else None) or end
        end = max(end, start + timedelta(seconds=max(0, _dauer(s) - (s["start_s"] or 0))))
    return end, len(planned)


@_seriell
def fill(now: datetime | None = None, resume_first: bool = False, lang_zuerst: bool = False,
         schnell: bool = False) -> int:
    """Plant bis zum Horizont (Standard 120 Minuten) voraus. Gibt die Zahl neuer Sendungen zurück.
    `schnell` (beim Umschalten): nur die erste Sendung, mit dem zuletzt berechneten Profil – der Rest folgt im Hintergrund.
    `lang_zuerst` (nach dem Überspringen): die erste neue Sendung möglichst nicht unter LANG_S – keine Kurzvideos –,
    sofern bis zum nächsten festen Platz so viel Zeit ist."""
    now = now or db.now()
    cfg = load_config()
    horizon = now + timedelta(minutes=int(cfg.get("plan_horizon_min", 120)))
    prof = sd.aktiv()
    share = float(prof["entdeckung"]) if "entdeckung" in prof else float(cfg.get("discovery_share", 0.2))
    if schnell:
        profile = zuletzt()
    else:
        profile = compute()
        apply_channel_lifecycle(profile)
    interests = {it.id: it for it in load_interests(active_only=False)}

    end, n_planned = _planned_end(now)
    ctx = _context(now)
    exclude = {s.video_id for s in ctx} | {r["video_id"] for r in db.rows(
        "SELECT video_id FROM program_schedule WHERE status='geparkt'")}   # laufen gerade auf anderen Sendern
    cands = _candidates(profile, now, exclude)
    blocked_topics = {d["target"] for d in active_directives(now) if d["kind"] == "block_topic"}
    schedule.ensure_themes(now, profile, cands, blocked_topics)
    try:
        plaetze = sendeplaetze.vormerken(prof, now)       # Spielfilme und Serienfolge zu festen Zeiten
    except Exception as e:                                # darf die übrige Planung nie aufhalten
        print(f"Sendeplätze: {type(e).__name__}: {e}")
        plaetze = []
    added = 0
    with db.tx() as conn:
        while end < horizon and n_planned + added < MAX_PLANNED and not (schnell and added):
            if prof.get("nur") in ("filme", "serien"):        # reiner Film- oder Seriensender
                w = _wunsch(prof, end, conn)
                if w and end >= w["beginn"] - serien.WUNSCH_SERIENSENDER_VOR:
                    end = _wunsch_einplanen(w, prof, end, ctx, conn)
                    added += 1
                    continue
                e = sendeplaetze.dauerprogramm(prof, end, conn)
                v = db.one("SELECT * FROM videos WHERE video_id=?", (e["video_id"],)) if e else None
                if not v:
                    break
                conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, block, sender) "
                             "VALUES (?,?,?, 'geplant', ?,?,?)", (v["video_id"], e["art"], f"{e['grund']} · {e['titel']}",
                                                                 db.now_iso(), sd.block_at(end, prof)["id"], prof["id"]))
                if e["art"] == "serie":
                    serien.folge_vergeben(e["stand_id"], e["info"], conn)
                ctx.append(Slot(v["video_id"], v["channel_id"], json.loads(v["topics"] or "[]"), v["format"] or "",
                                e["art"], title_tokens(v["title"]), end, float(v["duration_s"] or 0)))
                end += timedelta(seconds=v["duration_s"] or 0)
                added += 1
                continue
            platz = plaetze[0] if plaetze else None
            pool = cands
            if platz:
                beginn = platz["beginn_dt"]
                passend = [v for v in cands if end + timedelta(seconds=v["duration_s"] or 0) <= beginn + sendeplaetze.VORLAUF]
                if end >= beginn - sendeplaetze.VORLAUF or (not passend and beginn - end <= sendeplaetze.FRUEH_MAX):
                    plaetze.pop(0)
                    vorher = ctx[-1].kind if ctx else None
                    if end - beginn > sendeplaetze.VERSPAETUNG_MAX or (platz["art"] == "spielfilm" and vorher == "spielfilm"):
                        sendeplaetze.auslassen(platz, conn)           # die Sendung davor lief zu lange
                        continue
                    v = db.one("SELECT * FROM videos WHERE video_id=?", (platz["video_id"],))
                    if not v or not v["embeddable"] or v["blocked_here"]:
                        sendeplaetze.auslassen(platz, conn)
                        continue
                    titel = platz["titel"] or v["title"]
                    conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, block, sender) "
                                 "VALUES (?,?,?, 'geplant', ?,?,?)",
                                 (v["video_id"], platz["art"], f"{sendeplaetze.grund(platz)} · {titel}", db.now_iso(),
                                  sd.block_at(end, prof)["id"], prof["id"]))
                    if platz["art"] == "serie" and platz["info"].get("schluessel"):
                        serien.folge_vergeben(prof["id"], platz["info"], conn)
                    ctx.append(Slot(v["video_id"], v["channel_id"], json.loads(v["topics"] or "[]"), v["format"] or "",
                                    platz["art"], title_tokens(v["title"]), end, float(v["duration_s"] or 0)))
                    cands = [c for c in cands if c["video_id"] != v["video_id"]]
                    end += timedelta(seconds=v["duration_s"] or 0)
                    added += 1
                    continue
                if passend:
                    pool = passend                    # bis zum festen Platz nur, was noch davor passt
            w = _wunsch(prof, end, conn, vorschau=WUNSCH_VORSCHAU)
            if w:
                frueh = end >= w["beginn"] - serien.WUNSCH_FENSTER         # im Zeitfenster „ähnliche Zeit“
                davor = [v for v in pool if end + timedelta(seconds=v["duration_s"] or 0) <= w["beginn"] + sendeplaetze.VORLAUF]
                if end >= w["beginn"] - sendeplaetze.VORLAUF or (frueh and not davor):
                    end = _wunsch_einplanen(w, prof, end, ctx, conn)
                    cands = [c for c in cands if c["video_id"] != w["folge"]["video_id"]]
                    added += 1
                    continue
                if davor:
                    pool = davor                      # bis zur Wunschfolge nur, was rechtzeitig endet
            if lang_zuerst and added == 0 and n_planned == 0:
                pool = _lang(pool, (platz["beginn_dt"] - end).total_seconds() if platz else None)
            choice = _choose(pool, ctx, profile, interests, now, share, at=end,
                             resume_first=resume_first and added == 0 and n_planned == 0)
            if w and end >= w["beginn"] - serien.WUNSCH_FENSTER and (not choice or _schwach(choice, pool)):
                end = _wunsch_einplanen(w, prof, end, ctx, conn)   # ersetzt, was gerade wenig zählt
                cands = [c for c in cands if c["video_id"] != w["folge"]["video_id"]]
                added += 1
                continue
            if not choice:
                break
            v, kind = choice
            reason = _reason(v, kind, ctx, interests)
            start_s = v.get("resume_s") if kind == "fortsetzung" else None
            conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, block, "
                         "sender) VALUES (?,?,?, 'geplant', ?,?,?,?)",
                         (v["video_id"], kind, reason, db.now_iso(), start_s, sd.block_at(end, prof)["id"], prof["id"]))
            ctx.append(Slot(v["video_id"], v["channel_id"], v["topics"], v["format"], kind, v["tokens"],
                            end, float(v["duration_s"] or 0)))
            cands.remove(v)
            end += timedelta(seconds=max(0, (v["duration_s"] or 0) - (start_s or 0)))
            added += 1
    return added


WUNSCH_VORSCHAU = timedelta(hours=3)   # so weit voraus wird auf eine anstehende Wunschfolge Rücksicht genommen


def _wunsch(prof: dict, at: datetime, conn, vorschau: timedelta = timedelta(0)) -> dict | None:
    try:
        return serien.wunsch_termin(prof, at, conn, vorschau)
    except Exception as e:                                # darf die übrige Planung nie aufhalten
        print(f"Wunschserie: {type(e).__name__}: {e}")
        return None


WUNSCH_UNANTASTBAR = ("fortsetzung", "nachrichten", "eilmeldung", "spielfilm", "serie")


def _schwach(choice: tuple[dict, str], pool: list[dict]) -> bool:
    """Steht die gewählte Sendung bei dir nicht hoch im Kurs? (Wert unter dem Mittel der Auswahl)"""
    v, kind = choice
    if kind in WUNSCH_UNANTASTBAR:
        return False
    werte = sorted(c["_value"] for c in pool if "_value" in c)
    return bool(werte) and v.get("_value", 0.0) < werte[len(werte) // 2]


def _wunsch_einplanen(w: dict, prof: dict, end: datetime, ctx: list, conn) -> datetime:
    """Folge einer im Regal angefangenen Serie einplanen (feste Zeit oder Wiederholung); gibt das neue Ende zurück."""
    f = w["folge"]
    v = conn.execute("SELECT * FROM videos WHERE video_id=?", (f["video_id"],)).fetchone()
    grund = ("Wiederholung · " if w["art"] == "wdh" else "") + f"Serie · Staffel {f['staffel']}, Folge {f['folge']}"
    conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, block, sender) "
                 "VALUES (?, 'serie', ?, 'geplant', ?,?,?)",
                 (f["video_id"], f"{grund} · {serien.titel({**f, 'wiederholung': False})}", db.now_iso(),
                  sd.block_at(end, prof)["id"], prof["id"]))
    serien.wunsch_vergeben(w, conn)
    dauer = float((v["duration_s"] if v else f.get("dauer_s")) or 0)
    ctx.append(Slot(f["video_id"], v["channel_id"] if v else "", json.loads(v["topics"] or "[]") if v else [],
                    (v["format"] or "") if v else "", "serie", title_tokens(v["title"]) if v else set(), end, dauer))
    return end + timedelta(seconds=dauer)


def _next_still_fits(nxt: dict, now: datetime, avoid_topics: set[str]) -> bool:
    """Darf das feste „Danach“ bleiben? Nicht, wenn eine Regieanweisung oder Sperre es inzwischen trifft."""
    v = db.one("""SELECT v.topics, v.channel_id, v.status, v.format, v.duration_s, c.status AS cstatus FROM videos v
                  LEFT JOIN channels c ON c.channel_id=v.channel_id WHERE v.video_id=?""", (nxt["video_id"],))
    if not v or v["status"] not in ("geeignet", "freunde") or v["cstatus"] == "ausgeschlossen":
        return False
    topics = set(json.loads(v["topics"] or "[]"))
    for d in active_directives(now):
        if (d["kind"] == "block_topic" and d["target"] in topics) or \
                (d["kind"] == "block_channel" and d["target"] == v["channel_id"]) or \
                (d["kind"] == "block_format" and d["target"] == v["format"]) or \
                (d["kind"] == "max_length" and (v["duration_s"] or 0) > int(d["target"]) * 60 * 1.15):
            return False
    return not (topics & avoid_topics)


def discard_planned(keep_next: bool = True, avoid_topics: set[str] | None = None) -> None:
    """Noch nicht Gestartetes verwerfen. „Jetzt + Danach“ stehen fest – das Danach bleibt, solange es noch passt."""
    rows = db.rows("SELECT id, video_id, kind FROM program_schedule WHERE status='geplant' ORDER BY id")
    keep: list[int] = []
    if keep_next and rows:
        # eine gewählte Videothek-Folge (Vorspann → Trailer → Film) bleibt als Ganzes stehen
        for r in rows:
            if r["kind"] not in VIDEOTHEK_ARTEN:
                break
            keep.append(r["id"])
        if not keep and (rows[0]["kind"] == "eilmeldung" or _next_still_fits(rows[0], db.now(), avoid_topics or set())):
            keep = [rows[0]["id"]]
    with db.tx() as conn:
        # Achtung: „NOT IN (NULL)“ träfe nie – ohne Behaltene daher ganz ohne Zusatzbedingung
        bedingung = f" AND id NOT IN ({','.join('?' * len(keep))})" if keep else ""
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'" + bedingung, keep)


@_seriell
def programm_neu() -> dict:
    """Taste PROGRAMM: das Programm aller Sender komplett neu zusammenstellen – andere Sendungen, andere Filme,
    andere Serien. Die laufende Sendung läuft zu Ende; alles danach (auch geparkte Programme anderer Sender und
    vorgemerkte Film-/Serienplätze) wird verworfen, das bisher Geplante 12 Stunden lang gemieden."""
    now = db.now()
    ab = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    alt = {r["video_id"] for r in db.rows("SELECT video_id FROM program_schedule WHERE status IN ('geplant','geparkt')")}
    alt |= {r["video_id"] for r in db.rows("SELECT video_id FROM sendeplaetze WHERE beginn > ? AND video_id IS NOT NULL", (ab,))}
    sendeplaetze.meiden(alt)
    with db.tx() as conn:
        n = conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('geplant','geparkt')").rowcount
        conn.execute("DELETE FROM sendeplaetze WHERE beginn > ?", (ab,))
        serien_alt = conn.execute("SELECT sender, schluessel FROM serien_stand").fetchall()
        for r in serien_alt:                 # jede laufende Serie zurückstellen – eine andere übernimmt den Platz
            conn.execute("INSERT OR REPLACE INTO serien_fertig (sender, schluessel, ts) VALUES (?,?,?)",
                         (r["sender"], r["schluessel"], db.now_iso()))
        conn.execute("DELETE FROM serien_stand")
    fill()
    return {"verworfen": n, "gemieden": len(alt), "serien": len(serien_alt)}


@_seriell
def replan(keep_next: bool = True) -> None:
    """Alles noch nicht Gestartete neu planen (nach Feedback, Regie oder Interessenänderung)."""
    discard_planned(keep_next)
    fill()


def _verify_upcoming() -> None:
    """Verfügbarkeitsprüfung kurz vor der Ausstrahlung (1 Einheit für bis zu 50 Videos)."""
    if not youtube.has_key():
        return
    limit = (db.now() - timedelta(hours=RECHECK_HOURS)).isoformat(timespec="seconds")
    rs = db.rows("""SELECT s.video_id FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                    WHERE s.status IN ('laeuft','geplant') AND (v.last_checked IS NULL OR v.last_checked < ?)
                    ORDER BY s.id LIMIT 3""", (limit,))
    ids = [r["video_id"] for r in rs]
    if not ids:
        return
    try:
        found = {d["video_id"]: d for d in youtube.video_details(ids)}
    except youtube.YouTubeError:
        return
    with db.tx() as conn:
        for vid in ids:
            d = found.get(vid)
            ok = d and d["embeddable"] and not d["blocked_here"]
            if ok:
                conn.execute("UPDATE videos SET last_checked=? WHERE video_id=?", (db.now_iso(), vid))
            else:
                conn.execute("UPDATE videos SET status='ausgeschlossen', exclude_reason='nicht mehr verfügbar', "
                             "last_checked=? WHERE video_id=?", (db.now_iso(), vid))
                conn.execute("UPDATE program_schedule SET status='ausgefallen' WHERE video_id=? AND status IN ('laeuft','geplant')",
                             (vid,))


def _promote_next() -> None:
    with db.tx() as conn:
        if conn.execute("SELECT 1 FROM program_schedule WHERE status='laeuft'").fetchone():
            return
        nxt = conn.execute("SELECT id FROM program_schedule WHERE status='geplant' ORDER BY id LIMIT 1").fetchone()
        if nxt:
            conn.execute("UPDATE program_schedule SET status='laeuft', started_at=? WHERE id=?", (db.now_iso(), nxt["id"]))


@_seriell
def start_session() -> None:
    """Einschalten: liegengebliebene Sendung als unterbrochen markieren und frisch planen –
    eine kürzlich unterbrochene Sendung läuft dabei an der alten Stelle weiter.

    Rückkehr nach einer Sendepause (Sendeverwaltung, Schritt 7): Der Programmabgleich legt
    Fortsetzung → höchstens zwei Nachholsendungen → Anschluss ans laufende Programm an den Anfang;
    die Redaktion plant dahinter weiter. Fehlt das Modul, bleibt es beim bisherigen Ablauf."""
    folge = None
    try:
        from . import programmabgleich
        with db.tx() as conn:
            folge = programmabgleich.vorbereiten(conn, _resumables(db.now()))
    except ImportError:
        programmabgleich = None
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=? WHERE status='laeuft'", (db.now_iso(),))
    discard_planned(keep_next=False)
    if folge is not None:
        with db.tx() as conn:
            programmabgleich.einplanen(conn, folge)
        fill()
    else:
        fill(resume_first=True)
    _verify_upcoming()
    _promote_next()
    fill()


EINSTIEG_RASTER_MIN = 30        # ein Sender, der noch nie lief, „läuft“ seit dem letzten vollen/halben Stundenschlag
EINSTIEG_MIN_REST_S = 120       # so viel muss nach dem Einstieg noch übrig sein, sonst von vorn
EINSTIEG_MIN_LAENGE_S = 300     # kürzere Beiträge beginnen beim Einstieg von vorn
EINSTIEG_TOLERANZ_S = 20        # kleinere Abstände zählen nicht als „mittendrin“
NICHT_LINEAR = ("vorspann", "trailer", "film", "gespeichert", "eilmeldung")   # selbst gewählt / Sondermeldung: läuft nicht im Hintergrund weiter


def _parken(conn, sender_id: str, now: datetime, position: float | None) -> None:
    """Den verlassenen Sender linear weiterlaufen lassen: laufende und geplante Sendungen bekommen ihre Sendezeit
    (virt_ab) auf der Weltuhr und warten als „geparkt“, bis man zurückschaltet."""
    rows = conn.execute(
        """SELECT s.id, s.kind, s.status, s.started_at, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
           JOIN videos v ON v.video_id=s.video_id WHERE s.status IN ('laeuft','geplant')
           ORDER BY CASE WHEN s.status='laeuft' THEN 0 ELSE 1 END, s.id""").fetchall()
    t: datetime | None = None
    for r in rows:
        r = dict(r)
        laenge = max(0.0, _dauer(r) - (r["start_s"] or 0))
        if r["kind"] in NICHT_LINEAR:
            if r["status"] == "laeuft":
                conn.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=? WHERE id=?", (now.isoformat(timespec="seconds"), r["id"]))
            else:
                conn.execute("UPDATE program_schedule SET status='verworfen' WHERE id=?", (r["id"],))
            continue
        halt = None
        if r["status"] == "laeuft":
            start_s = r["start_s"] or 0
            if position is not None and position >= start_s:
                t = now - timedelta(seconds=position - start_s)
                halt = position                  # Taste LINEAR aus: hier geht es beim Zurückschalten weiter
            else:
                t = db.parse_ts(r["started_at"]) or now
        t = t or now
        conn.execute("UPDATE program_schedule SET status='geparkt', virt_ab=?, halt_s=?, sender=COALESCE(sender, ?) "
                     "WHERE id=?", (t.isoformat(timespec="seconds"), halt, sender_id, r["id"]))
        t += timedelta(seconds=laenge)


def _einsteigen(sender_id: str, now: datetime, linear: bool = True) -> bool:
    """Zum Sender zurück: was inzwischen gelaufen wäre, ist verpasst; die Sendung, die jetzt liefe, beginnt an der
    Stelle, an der sie linear gerade wäre. False, wenn der Sender nichts Geparktes mehr hat, das noch läuft."""
    rows = db.rows("""SELECT s.id, s.kind, s.start_s, s.virt_ab, s.halt_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
                      JOIN videos v ON v.video_id=s.video_id WHERE s.status='geparkt' AND COALESCE(s.sender, 'haupt')=?
                      ORDER BY s.virt_ab, s.id""", (sender_id,))
    if not rows:
        return False
    if not linear:                       # Taste LINEAR aus: der Sender hat gewartet – weiter, wo man war
        with db.tx() as conn:
            for r in rows:
                conn.execute("UPDATE program_schedule SET status='geplant', start_s=?, virt_ab=NULL, halt_s=NULL WHERE id=?",
                             (r["halt_s"] if r["halt_s"] is not None else r["start_s"], r["id"]))
        return True
    gefunden = False
    with db.tx() as conn:
        for r in rows:
            ab = db.parse_ts(r["virt_ab"]) or now
            laenge = max(0.0, _dauer(r) - (r["start_s"] or 0))
            if not gefunden and ab + timedelta(seconds=laenge) <= now + timedelta(seconds=EINSTIEG_TOLERANZ_S):
                conn.execute("UPDATE program_schedule SET status='verpasst' WHERE id=?", (r["id"],))
                continue
            start_s = r["start_s"]
            if not gefunden:
                rueck = (now - ab).total_seconds()
                if rueck >= EINSTIEG_TOLERANZ_S:
                    start_s = (start_s or 0) + rueck
                gefunden = True
            conn.execute("UPDATE program_schedule SET status='geplant', start_s=?, virt_ab=NULL, halt_s=NULL WHERE id=?",
                         (start_s, r["id"]))
    return gefunden


def _einstieg_versetzen(now: datetime) -> None:
    """Sender ohne bisherigen Verlauf: Er „läuft“ seit dem letzten vollen oder halben Stundenschlag – man steigt
    mitten in die laufende Sendung ein (kurze Beiträge und Sondersendungen beginnen von vorn)."""
    cur = db.one("""SELECT s.id, s.kind, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                    WHERE s.status='laeuft'""")
    if not cur or cur["kind"] in NICHT_LINEAR + ("fortsetzung",):
        return
    laenge = max(0.0, (cur["duration_s"] or 0) - (cur["start_s"] or 0))
    if laenge < EINSTIEG_MIN_LAENGE_S:
        return
    seit = (now.minute % EINSTIEG_RASTER_MIN) * 60 + now.second
    versatz = seit % laenge
    if versatz < EINSTIEG_TOLERANZ_S or laenge - versatz < EINSTIEG_MIN_REST_S:
        return
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET start_s=? WHERE id=?", ((cur["start_s"] or 0) + versatz, cur["id"]))


@_seriell
def umschalten(sender_id: str, position: float | None = None, linear: bool = True) -> dict:
    """Sender wechseln wie beim linearen Fernsehen: Der verlassene Sender läuft im Hintergrund weiter (geparkt mit
    fester Sendezeit). Schaltet man zurück, geht es dort weiter, wo er inzwischen wäre – Verpasstes ist verpasst.
    Ein Sender, der noch nichts geplant hat, „läuft“ seit dem letzten Stundenschlag: Einstieg mitten in der Sendung.
    `position` = Stelle der laufenden Sendung beim Umschalten (für die genaue Sendezeit des verlassenen Senders).
    `linear` = False (Taste LINEAR aus): Der verlassene Sender wartet. Zurück geht es an der Stelle weiter, an der man
    war; ein anderer Sender beginnt mit seiner Sendung von vorn statt mittendrin."""
    now = db.now()
    with db.tx() as conn:
        alt = sd.aktiv_id(conn)
        neu = sd.setzen(conn, sender_id)
        if alt == sender_id:
            return neu
        _parken(conn, alt, now, position)
    weiter = _einsteigen(sender_id, now, linear)
    if not weiter:
        fill(schnell=True)                   # nur die erste Sendung – sie soll sofort laufen
    _promote_next()
    if not weiter and linear:
        _einstieg_versetzen(now)
    nachplanen_spaeter()
    return neu


# Nach dem Umschalten: Verfügbarkeitsprüfung, frisches Interessenprofil und der Rest des Programms erst, wenn die
# neue Sendung schon läuft. Wer schnell durchzappt, löst das nur einmal aus (nach der letzten Taste).
NACHPLANEN_NACH_S = 4.0
_nachplanen = {"timer": None}


def nachplanen_spaeter(nach_s: float | None = None) -> None:
    alt = _nachplanen["timer"]
    if alt:
        alt.cancel()
    t = threading.Timer(NACHPLANEN_NACH_S if nach_s is None else nach_s, nachplanen)
    t.daemon = True
    _nachplanen["timer"] = t
    t.start()


@_seriell
def nachplanen() -> None:
    for schritt in (_verify_upcoming, _promote_next, fill):
        try:
            schritt()
        except Exception as e:               # im Hintergrund: nie den Server stören; ohne Netz trotzdem weiterplanen
            print(f"Nachplanen ({schritt.__name__}): {type(e).__name__}: {e}")


@_seriell
def sender_neu_planen(sender_id: str) -> None:
    """Nach einer Umwidmung: Was dieser Sender schon vorgemerkt hatte, passt nicht mehr zum neuen Genre."""
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE COALESCE(sender,'haupt')=? "
                     "AND status IN ('geplant','geparkt')", (sender_id,))
    if sd.aktiv_id() == sender_id:
        _verify_upcoming()
        _promote_next()
        fill()


@_seriell
def pause_nachholen(position: float, pause_s: float) -> float | None:
    """Taste LINEAR an: Während der Pause ist das Programm weitergelaufen. Die laufende Sendung geht um die
    Pausendauer später weiter; was in der Pause zu Ende gegangen wäre, ist verpasst, und die Sendung, die jetzt
    liefe, beginnt mittendrin. Selbst Gewähltes (Film, Videothek, Gespeichertes, Vorspann) und Eilmeldungen
    warten dagegen – wie ein angehaltener Videorekorder.
    Rückgabe: neue Stelle in der laufenden Sendung, oder None, wenn jetzt eine andere Sendung läuft."""
    cur = db.one("""SELECT s.id, s.kind, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
                    JOIN videos v ON v.video_id=s.video_id WHERE s.status='laeuft'""")
    if not cur or cur["kind"] in NICHT_LINEAR or pause_s < EINSTIEG_TOLERANZ_S / 4:
        return position
    rest = pause_s
    bis_ende = _dauer(cur) - position
    if rest < bis_ende - 5:
        return position + rest
    rest -= max(0.0, bis_ende)
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='verpasst', ended_at=? WHERE id=?", (db.now_iso(), cur["id"]))
        for r in conn.execute("""SELECT s.id, s.kind, s.start_s, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s FROM program_schedule s
                                 JOIN videos v ON v.video_id=s.video_id WHERE s.status='geplant' ORDER BY s.id""").fetchall():
            r = dict(r)
            if r["kind"] in NICHT_LINEAR:                # selbst Gewähltes beginnt von vorn
                break
            laenge = max(0.0, _dauer(r) - (r["start_s"] or 0))
            if rest >= laenge - EINSTIEG_TOLERANZ_S:
                conn.execute("UPDATE program_schedule SET status='verpasst' WHERE id=?", (r["id"],))
                rest -= laenge
                continue
            if rest >= EINSTIEG_TOLERANZ_S and laenge >= EINSTIEG_MIN_LAENGE_S:
                conn.execute("UPDATE program_schedule SET start_s=? WHERE id=?", ((r["start_s"] or 0) + rest, r["id"]))
            break
    fill()
    _verify_upcoming()
    _promote_next()
    fill()
    return None


@_seriell
def eilmeldung_einplanen(video_id: str, reason: str) -> int:
    """Eilmeldung als „Danach“: Die laufende Sendung läuft zu Ende, die Vorschau wird dahinter neu geplant."""
    prof = sd.aktiv()
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")
        cur = conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, block, sender) "
                           "VALUES (?, 'eilmeldung', ?, 'geplant', ?, ?, ?)",
                           (video_id, reason, db.now_iso(), sd.block_at(db.now(), prof)["id"], prof["id"]))
        sid = cur.lastrowid
    _promote_next()
    fill()
    return sid


VIDEOTHEK_ARTEN = ("vorspann", "trailer", "film", "gespeichert")   # vom Zuschauer gewählt – bleibt vorn stehen


@_seriell
def videothek_abspielen(video_id: str, mit_vorspann: bool = True, ab: str | None = None) -> list[int]:
    """Film aus dem Regal sofort zeigen – auf Wunsch mit VHS-Vorspann (FSK-Ansage) und zwei Trailern aus seiner Zeit.
    Die laufende Sendung wird unterbrochen (später fortsetzbar), danach plant der eingeschaltete Sender weiter.
    Serien-Kassette: `ab` = Video-ID der gewünschten Folge (sonst weiter, wo man aufgehört hat)."""
    from . import videothek
    if video_id.startswith("serie:"):
        return _kassette_abspielen(video_id, ab)
    film = db.one("SELECT * FROM videothek_filme WHERE video_id=?", (video_id,))
    if not film:
        raise ValueError("Diesen Film gibt es nicht im Regal.")
    folge = videothek.beiwerk(film) if mit_vorspann else []
    prof = sd.aktiv()
    block = sd.block_at(db.now(), prof)["id"]
    ids: list[int] = []
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=? WHERE status='laeuft'", (db.now_iso(),))
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")

        def rein(vid: str, art: str, grund: str) -> None:
            cur = conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, block, sender) "
                               "VALUES (?,?,?, 'geplant', ?,?,?)", (vid, art, grund, db.now_iso(), block, prof["id"]))
            ids.append(cur.lastrowid)
        for b in folge:
            if b["art"] == "vorspann":
                rein(b["video_id"], "vorspann", "Videothek · Vorspann" + (f" · FSK {b['fsk']}" if b["fsk"] is not None else ""))
            else:
                rein(b["video_id"], "trailer", "Videothek · Trailer" + (f" · {b['jahr']}" if b["jahr"] else ""))
        rein(video_id, "film", f"Videothek · {film['titel']}" + (f" ({film['jahr']})" if film["jahr"] else ""))
    videothek.gespielt([b["video_id"] for b in folge] + [video_id])
    _promote_next()
    fill()
    return ids


KASSETTE_MAX_FOLGEN = 30


KASSETTE_HINWEIS: dict = {"text": None}


KASSETTE_VON_VORN_S = 30       # weniger gesehen: die Folge beginnt von vorn
KASSETTE_FAST_ZU_ENDE = 0.95   # so weit gesehen: gilt als gesehen, weiter mit der nächsten
KASSETTE_RUECKSPRUNG_S = 5     # beim Weiterschauen ein paar Sekunden vor der Stelle einsteigen


def kassette_einstieg(folgen: list[dict]) -> tuple[int, int | None]:
    """Wo man in der Staffel aufgehört hat: (Index der Folge, Startsekunde oder None). Maßgeblich ist die zuletzt
    gestartete Folge dieser Staffel (aus dem Regal oder vom Seriensender): zu Ende/übersprungen → die nächste,
    unterbrochen → dieselbe an der Stelle. Nach der letzten Folge beginnt die Staffel von vorn."""
    ids = [f["video_id"] for f in folgen]
    if not ids:
        return 0, None
    r = db.one(f"""SELECT video_id, status, started_at, watched_s FROM program_schedule
                   WHERE kind IN ('film','serie') AND started_at IS NOT NULL
                     AND status IN ('gesendet','uebersprungen','ausgefallen','unterbrochen','laeuft')
                     AND video_id IN ({','.join('?' * len(ids))})
                   ORDER BY started_at DESC, id DESC LIMIT 1""", ids)
    if not r:
        return 0, None
    i = ids.index(r["video_id"])
    naechste = (i + 1 if i + 1 < len(ids) else 0), None
    if r["status"] in ("gesendet", "uebersprungen", "ausgefallen"):
        return naechste
    pos = r["watched_s"]
    if pos is None:
        e = db.one("SELECT MAX(position) AS p FROM events WHERE video_id=? AND ts>=? AND position IS NOT NULL",
                   (r["video_id"], r["started_at"]))
        pos = e["p"] if e else None
    dauer = folgen[i].get("dauer_s") or 0
    if pos and dauer and pos >= dauer * KASSETTE_FAST_ZU_ENDE:
        return naechste
    if not pos or pos < KASSETTE_VON_VORN_S:
        return i, None
    return i, int(pos) - KASSETTE_RUECKSPRUNG_S


def _kassette_abspielen(kassetten_id: str, ab: str | None = None) -> list[int]:
    """Serien-Kassette: die Folgen der Staffel nacheinander (Playlist), danach plant der Sender weiter.
    Ohne `ab` geht es dort weiter, wo man in der Staffel aufgehört hat; `ab` = Video-ID einer Folge: ab dieser.
    Die Serie läuft außerdem auf dem Seriensender weiter (serien.aus_videothek)."""
    s, folgen = serien.kassette_folgen(kassetten_id)
    if ab:
        i = next((n for n, f in enumerate(folgen) if f["video_id"] == ab), None)
        if i is None:
            raise ValueError("Diese Folge gibt es auf der Kassette nicht.")
        start = None
    else:
        i, start = kassette_einstieg(folgen)
    prof = sd.aktiv()
    block = sd.block_at(db.now(), prof)["id"]
    ids: list[int] = []
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=? WHERE status='laeuft'", (db.now_iso(),))
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")
        ziel = serien.aus_videothek(s, folgen[i], conn) if folgen[i]["folge"] else None   # Staffel-Video: nur abspielen
        hinweise = []
        if not ab and (i or start):
            f = folgen[i]
            hinweise.append("Weiter, wo du aufgehört hast: " + (f"Folge {f['folge']}" if f["folge"] else "die Staffel") +
                            (f" ab {start // 60}:{start % 60:02d}" if start else ""))
        if ziel:
            hinweise.append(f"{s['name']} läuft ab jetzt auch auf {ziel} weiter.")
        KASSETTE_HINWEIS["text"] = " · ".join(hinweise) or None
        for n, f in enumerate(folgen[i:i + KASSETTE_MAX_FOLGEN]):
            cur = conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, block, "
                               "sender) VALUES (?, 'film', ?, 'geplant', ?,?,?,?)",
                               (f["video_id"], f"Videothek · {s['name']} · Staffel {f['staffel']}, " +
                                (f"Folge {f['folge']}" if f["folge"] else "ganze Staffel"),
                                db.now_iso(), start if n == 0 else None, block, prof["id"]))
            ids.append(cur.lastrowid)
    _promote_next()
    fill()
    return ids


@_seriell
def gespeichert_abspielen(video_id: str, ab_stelle: bool = False) -> int:
    """Gespeichertes Video sofort zeigen – von vorn oder ab der gespeicherten Stelle. Die laufende Sendung wird
    unterbrochen (später fortsetzbar), danach plant der eingeschaltete Sender weiter."""
    g = db.one("SELECT * FROM gespeichert WHERE video_id=?", (video_id,))
    if not g:
        raise ValueError("Diesen Eintrag gibt es nicht mehr.")
    start = int(g["position_s"]) if ab_stelle and g["position_s"] else None
    prof = sd.aktiv()
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=? WHERE status='laeuft'", (db.now_iso(),))
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")
        cur = conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, block, sender) "
                           "VALUES (?, 'gespeichert', ?, 'geplant', ?, ?, ?, ?)",
                           (video_id, "Gespeichert · " + (f"ab {start // 60}:{start % 60:02d}" if start else "von vorn"),
                            db.now_iso(), start, sd.block_at(db.now(), prof)["id"], prof["id"]))
        neu = cur.lastrowid
    _promote_next()
    fill()
    return neu


@_seriell
def letztes_abspielen(aktuell: str | None = None) -> dict:
    """Menüpunkt „Letztes Video“: das zuletzt gesehene Video (nicht das laufende) sofort zeigen – ab der gemerkten
    Stelle oder von vorn. Die laufende Sendung wird unterbrochen (fortsetzbar), danach plant der Sender weiter."""
    from . import letztes
    e = letztes.letztes(aktuell)
    if not e:
        raise ValueError("Es gibt noch kein letztes Video.")
    start = letztes.startstelle(e)
    _selbst_zeigen(e["video_id"], start, "Letztes Video")
    return {**e, "start_s": start}


@_seriell
def verlauf_abspielen(video_id: str, ab_stelle: bool = False) -> dict:
    """Menüpunkt „Verlauf“: ein früher gestreamtes Video sofort zeigen – von vorn oder ab der gemerkten Stelle."""
    from . import letztes
    v = db.one("SELECT video_id, title FROM videos WHERE video_id=?", (video_id,))
    if not v:
        raise ValueError("Dieses Video gibt es nicht mehr.")
    e = letztes.eintrag(video_id)
    start = letztes.startstelle(e) if ab_stelle and e else None
    _selbst_zeigen(video_id, start, "Verlauf")
    return {"video_id": video_id, "titel": v["title"], "start_s": start}


def _selbst_zeigen(video_id: str, start: int | None, quelle: str) -> None:
    """Selbst gewähltes Video sofort: laufende Sendung unterbrochen (fortsetzbar), Geplantes verworfen; der Sender
    plant danach im Hintergrund weiter."""
    prof = sd.aktiv()
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='unterbrochen', ended_at=? WHERE status='laeuft'", (db.now_iso(),))
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")
        conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, block, sender) "
                     "VALUES (?, 'gespeichert', ?, 'geplant', ?, ?, ?, ?)",
                     (video_id, f"{quelle} · " + (f"weiter ab {start // 60}:{start % 60:02d}" if start else "von vorn"),
                      db.now_iso(), start, sd.block_at(db.now(), prof)["id"], prof["id"]))
    _promote_next()
    nachplanen_spaeter()


@_seriell
def skip_planned(schedule_id: int) -> dict | None:
    """Eine Sendung aus der Vorschau streichen (noch nicht gelaufen). Gibt die gestrichene Zeile zurück."""
    row = db.one("SELECT id, video_id, kind FROM program_schedule WHERE id=? AND status='geplant'", (schedule_id,))
    if not row:
        return None
    with db.tx() as conn:
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE id=?", (schedule_id,))
    fill()
    return row


LANG_S = 15 * 60               # nach dem Überspringen: möglichst nichts Kürzeres (keine Shorts)
LUECKE_MIN_S = 90             # kleinere Lücken füllt nichts – die nächste Sendung beginnt eben etwas früher
FUELLER_MIN_S = 180           # kürzere Videos (Shorts, Clips) füllen keine Lücke
FESTE_ARTEN = WUNSCH_UNANTASTBAR + VIDEOTHEK_ARTEN + ("werbung",)


def _lang(pool: list[dict], zeit_s: float | None) -> list[dict]:
    """Aus dem Pool nur die Langen (ab LANG_S), wenn es welche gibt und die Zeit dafür reicht."""
    if zeit_s is not None and zeit_s < LANG_S:
        return pool
    lang = [v for v in pool if (v["duration_s"] or 0) >= LANG_S]
    return lang or pool


def _fueller_programm(sekunden: float, now: datetime) -> list[dict]:
    """Passende Sendungen des eingeschalteten Senders, die zusammen in die Lücke passen – möglichst lange zuerst."""
    cfg = load_config()
    prof = sd.aktiv()
    share = float(prof["entdeckung"]) if "entdeckung" in prof else float(cfg.get("discovery_share", 0.2))
    profile = compute()
    interests = {it.id: it for it in load_interests(active_only=False)}
    ctx = _context(now)
    exclude = {x.video_id for x in ctx} | {r["video_id"] for r in db.rows(
        "SELECT video_id FROM program_schedule WHERE status='geparkt'")}
    cands = [v for v in _candidates(profile, now, exclude) if not v.get("resume_s")]
    out: list[dict] = []
    rest, t = float(sekunden), now
    while rest >= max(LUECKE_MIN_S, FUELLER_MIN_S):
        pool = [v for v in cands if FUELLER_MIN_S <= (v["duration_s"] or 0) <= rest]
        if not pool:
            break
        choice = _choose(_lang(pool, rest), ctx, profile, interests, now, share, at=t)
        if not choice:
            break
        v, kind = choice
        dauer = float(v["duration_s"] or 0)
        out.append({"video_id": v["video_id"], "kind": kind, "start_s": None, "laenge_s": None,
                    "reason": "Bis zur nächsten Sendung · " + _reason(v, kind, ctx, interests)})
        ctx.append(Slot(v["video_id"], v["channel_id"], v["topics"], v["format"], kind, v["tokens"], t, dauer))
        cands.remove(v)
        rest -= dauer
        t += timedelta(seconds=dauer)
    return out


def _luecke_fuellen(sekunden: float, retro: bool) -> int:
    """LINEAR: Die laufende Sendung endet vor ihrer Sendezeit (übersprungen, ausgefallen, vorzeitig zu Ende).
    Die nächste geplante Sendung behält ihren Beginn; bis dahin laufen passende Sendungen, die hineinpassen –
    im Retro-Fernseher (Röhre und Antenne an) stattdessen 90er-Werbung, die beim Beginn abgebrochen wird."""
    from . import videothek
    rows = db.rows("SELECT * FROM program_schedule WHERE status='geplant' ORDER BY id")
    if not rows or rows[0]["kind"] in VIDEOTHEK_ARTEN:
        return 0
    fueller: list[dict] = []
    if retro:
        fueller = [{**w, "kind": "werbung", "reason": "Werbung"} for w in videothek.werbung(sekunden)]
    if not fueller:
        fueller = _fueller_programm(sekunden, db.now())
    if not fueller:
        return 0
    prof = sd.aktiv()
    jetzt = db.now()
    with db.tx() as conn:
        # Die Füller kommen vor das Geplante: es wird hinter ihnen neu eingereiht (alte Zeilen bleiben als „verworfen“)
        conn.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geplant'")
        for f in fueller:
            conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, laenge_s, "
                         "block, sender) VALUES (?,?,?, 'geplant', ?,?,?,?,?)",
                         (f["video_id"], f["kind"], f["reason"], db.now_iso(), f["start_s"], f["laenge_s"],
                          sd.block_at(jetzt, prof)["id"], prof["id"]))
        for r in rows:
            conn.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, start_s, laenge_s, "
                         "block, sender, ansage) VALUES (?,?,?, 'geplant', ?,?,?,?,?,?)",
                         (r["video_id"], r["kind"], r["reason"], r["created_at"], r["start_s"], r["laenge_s"],
                          r["block"], r["sender"], r["ansage"]))
    if retro and fueller[0]["kind"] == "werbung":
        videothek.gespielt([f["video_id"] for f in fueller])
    return len(fueller)


@_seriell
def advance(outcome: str, position: float | None = None, error_code: int | None = None,
            linear: bool = False, retro: bool = False) -> None:
    """Laufende Sendung abschließen und die nächste starten.
    outcome: gesendet | uebersprungen | ausgefallen
    `linear` (Taste LINEAR an): Endet die Sendung vor ihrer Sendezeit, wird die Lücke bis zur nächsten geplanten
    Sendung gefüllt (`retro`: Röhre + Antenne im Fernseher an → 90er-Werbung). Sonst – und bei kleinen Lücken –
    beginnt das Nächste sofort; nach dem Überspringen dann möglichst etwas Längeres."""
    if outcome not in ("gesendet", "uebersprungen", "ausgefallen"):
        raise ValueError(f"Unbekannter Ausgang: {outcome}")
    cur = db.one("""SELECT s.*, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0),
                           COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s
                    FROM program_schedule s LEFT JOIN videos v ON v.video_id=s.video_id WHERE s.status='laeuft'""")
    avoid: set[str] = set()
    luecke = 0.0
    if cur and linear and cur["kind"] not in NICHT_LINEAR + ("werbung",) and cur["started_at"]:
        soll_ende = db.parse_ts(cur["started_at"]) + timedelta(seconds=max(0.0, _dauer(cur) - (cur["start_s"] or 0)))
        luecke = (soll_ende - db.now()).total_seconds()
    if cur:
        with db.tx() as conn:
            conn.execute("UPDATE program_schedule SET status=?, ended_at=?, watched_s=? WHERE id=?",
                         (outcome, db.now_iso(), position, cur["id"]))
        if outcome == "ausgefallen" and error_code in (2, 100, 101, 150, 153):
            mark_unplayable(cur["video_id"])
        if outcome == "uebersprungen" and cur["kind"] not in VIDEOTHEK_ARTEN:   # Regal: nur „weiter“, kein Urteil
            v = db.one("SELECT topics FROM videos WHERE video_id=?", (cur["video_id"],))
            avoid = set(json.loads(v["topics"] or "[]")) if v else set()
    if outcome != "gesendet":
        # das Verhalten hat sich geändert → Rest neu planen; das Danach bleibt, wenn es thematisch woanders liegt
        discard_planned(keep_next=True, avoid_topics=avoid)
    gefuellt = luecke >= LUECKE_MIN_S and _luecke_fuellen(luecke, retro)
    lang_zuerst = False
    if outcome == "uebersprungen" and not gefuellt:
        # nach dem Überspringen nicht gleich das nächste Kurzvideo: ein kurzes freies „Danach“ weicht
        nxt = db.one("""SELECT s.id, s.kind, v.duration_s FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                        WHERE s.status='geplant' ORDER BY s.id LIMIT 1""")
        if not nxt or (nxt["kind"] not in FESTE_ARTEN + ("eilmeldung",) and (nxt["duration_s"] or 0) < LANG_S):
            if nxt:
                with db.tx() as conn:
                    conn.execute("UPDATE program_schedule SET status='verworfen' WHERE id=?", (nxt["id"],))
            lang_zuerst = True
    fill(lang_zuerst=lang_zuerst)
    _verify_upcoming()
    _promote_next()
    fill()


def program_view() -> dict:
    """Programm für die Oberfläche: laufende Sendung, konkrete Vorschau und die Sendeplätze bis Sendeschluss."""
    rs = db.rows(
        """SELECT s.id, s.video_id, s.kind, s.reason, s.status, s.started_at, s.start_s, s.laenge_s, s.block, s.ansage, v.title,
                  v.channel_title, CASE WHEN s.laenge_s IS NULL THEN v.duration_s ELSE MIN(COALESCE(v.duration_s, 0), COALESCE(s.start_s, 0) + s.laenge_s) END AS duration_s, v.format, v.thumbnail, v.topics, v.published_at, v.channel_id,
                  c.kind AS channel_kind, c.status AS channel_status
           FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
           LEFT JOIN channels c ON c.channel_id=v.channel_id
           WHERE s.status IN ('laeuft','geplant')
           ORDER BY CASE WHEN s.status='laeuft' THEN 0 ELSE 1 END, s.id""")
    labels = {it.id: it.label for it in load_interests(active_only=False)}
    now = db.now()
    t = now
    items = []
    for r in rs:
        start = (db.parse_ts(r["started_at"]) if r["status"] == "laeuft" else None) or t
        r["start"] = start.isoformat(timespec="seconds")
        r["topic_labels"] = [labels.get(x, x) for x in json.loads(r.pop("topics") or "[]")]
        r["block_name"] = sd.block_at(start).get("name")
        t = max(t, start + timedelta(seconds=max(0, _dauer(r) - (r["start_s"] or 0))))
        if r["kind"] == "eilmeldung" and not r["duration_s"]:
            r["live_max_s"] = LIVE_MAX_S
        if r.get("laenge_s"):                          # Lückenfüller: endet genau, wenn die nächste Sendung beginnt
            r["bis"] = (start + timedelta(seconds=max(0, _dauer(r) - (r["start_s"] or 0)))).isoformat(timespec="seconds")
        items.append(r)
    current = items[0] if items and items[0]["status"] == "laeuft" else None
    upcoming = items[1:] if current else items
    if upcoming:
        upcoming[0]["ansage_vorlage"] = not upcoming[0]["ansage"]
        upcoming[0]["ansage"] = upcoming[0]["ansage"] or analysis.template_ansage(upcoming[0])
    for r in items:
        r["titel_kurz"] = analysis.titel_kurz(r["title"])
    ans = analysis.get([r["video_id"] for r in items])
    for r in items:
        a = ans.get(r["video_id"])
        r["summary"] = a["summary"] if a else None
        r["clickbait"] = a["clickbait"] if a and a["clickbait"] is not None else analysis.clickbait_heuristic(r["title"])
    blk = sd.block_at(now)
    theme = sd.theme_at(now)
    return {
        "current": current,
        "upcoming": upcoming,
        "later": _spaeter(t, labels) if items else [],
        "sender": sd.uebersicht(),
        "block": {"name": blk.get("name"), "theme": labels.get(theme, theme) if theme else None},
        "directives": [{"id": d["id"], "kind": d["kind"], "label": d["label"], "until": d["until"]}
                       for d in active_directives(now)],
        "sendeverwaltung": _sendeverwaltung_anzeige(),
        "eilmeldung": _eilmeldung_anzeige(),
        "kassette": _kassette_anzeige(current),
    }


_KASSETTE_CACHE: dict = {}


def _kassette_anzeige(current: dict | None) -> dict | None:
    """Läuft eine Serien-Kassette aus dem Regal: alle Folgen der Staffel zum direkten Auswählen."""
    if not current or current["kind"] != "film" or "· Staffel" not in (current["reason"] or ""):
        return None
    try:
        r = db.one("SELECT schluessel, staffel FROM serien_folgen WHERE video_id=?", (current["video_id"],))
        if not r:
            return None
        kid = f"serie:{r['schluessel']}:{r['staffel']}"
        alt = _KASSETTE_CACHE.get(kid)
        if not alt or (datetime.now() - alt[0]).total_seconds() > 300:
            s, folgen = serien.kassette_folgen(kid)
            alt = _KASSETTE_CACHE[kid] = (datetime.now(), {
                "id": kid, "name": s["name"], "staffel": r["staffel"],
                "folgen": [{"video_id": f["video_id"], "folge": f["folge"]} for f in folgen]})
        return {**alt[1], "aktuell": current["video_id"]}
    except Exception:   # die Programmansicht darf daran nie scheitern
        return None


def _spaeter(t: datetime, labels: dict) -> list[dict]:
    """Sendeplätze bis Sendeschluss – mit den vorgemerkten Spielfilmen und der Serienfolge dazwischen."""
    liste = sd.rest_of_day(t, labels)
    try:
        prof = sd.aktiv()
        feste = sendeplaetze.anzeige(prof, t, schedule.sendeschluss(t))
    except Exception:
        feste = []
    return sorted(liste + feste, key=lambda x: db.parse_ts(x["start"]) or t)


def _eilmeldung_anzeige() -> dict | None:
    try:
        from . import eilmeldung
        return eilmeldung.anzeige()
    except Exception:   # die Programmansicht darf daran nie scheitern
        return None


def _sendeverwaltung_anzeige() -> dict | None:
    """Zeitversatz und Rückkehr-Ansage (Sendeverwaltung, Schritt 8). Fehlt das Modul: None."""
    try:
        from . import programmabgleich
    except ImportError:
        return None
    conn = db.connect()
    try:
        return programmabgleich.anzeige(conn)
    except Exception:   # die Programmansicht darf daran nie scheitern
        return None
    finally:
        conn.close()


def add_directive_enough(video_id: str) -> str:
    """„Genug davon für heute“: Hauptthema (oder Kanal) bis Sendeschluss sperren."""
    v = db.one("SELECT topics, channel_id, channel_title FROM videos WHERE video_id=?", (video_id,))
    if not v:
        raise ValueError("Unbekanntes Video")
    topics = json.loads(v["topics"] or "[]")
    until = _sendeschluss(db.now()).isoformat(timespec="seconds")
    if topics:
        label = next((it.label for it in load_interests(active_only=False) if it.id == topics[0]), topics[0])
        kind, target, text = "block_topic", topics[0], f"Heute nichts mehr zu {label}"
    else:
        kind, target, text = "block_channel", v["channel_id"], f"Heute nichts mehr von {v['channel_title']}"
    with db.tx() as conn:
        conn.execute("INSERT INTO directives (ts, kind, target, label, until) VALUES (?,?,?,?,?)",
                     (db.now_iso(), kind, target, text, until))
    return text


def remove_directive(directive_id: int) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE directives SET active=0 WHERE id=?", (directive_id,))

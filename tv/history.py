"""Verlauf einfügen: eigener YouTube-Wiedergabeverlauf als Starthilfe fürs Interessenprofil.

Quellen:
- kopierter Text von youtube.com/feed/history (mit oder ohne Links): Laufzeit, Titel, Kanal, Aufrufe
- kopierter Text von myactivity.google.com („Angesehen …“ + Kanal)
- Google-Takeout-Export (watch-history.json oder .html): mit Video-ID, Kanal-ID und Sehzeitpunkt –
  die Oberfläche verdichtet große Dateien vorab zu Einträgen ({title, channel, channel_id, video_id, watched_at})
Shorts, ASMR und Einschlafvideos werden übersprungen.

Wirkung:
- Titel → Themen (über die Stichwörter der Interessen) → leichte positive Signale im Profil
- Kanäle → bekannte Kanäle bekommen Vorschuss; mehrfach gesehene unbekannte Kanäle werden
  im Hintergrund gesucht (Kanal-IDs aus Links kosten fast nichts, die Kanalsuche 100 Einheiten)
- Die gesehenen Videos selbst werden nicht gesendet (auch wenn sie später über Kanal-Feeds ins Archiv kommen).
"""

from __future__ import annotations

import json
import re

from . import db, youtube
from .catalog import detect_channel_kind

_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)]+)\)")
_VIDEO_ID = re.compile(r"(?:v=|/shorts/|youtu\.be/)([\w-]{11})")
_DUR = re.compile(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2})$")
_VIEWS = re.compile(r"^\d[\d.,]*(?:\s*(?:Mio\.|Mrd\.|Tsd\.|K|M))?$")
_GLUED = re.compile(r"^(.*?[^\s])und (?:\d+ weitere|[A-ZÄÖÜ0-9{].*)$")
_SKIP_LINES = {"heute", "gestern", "shorts", "alle", "videos", "podcasts", "musik", "kommentare", "beiträge",
               "live-chat", "verlauf verwalten", "gesamten verlauf löschen", "wiedergabeverlauf pausieren",
               "in wiedergabeverlauf suchen", "montag", "dienstag", "mittwoch", "donnerstag", "freitag",
               "samstag", "sonntag"}

MAX_ENTRIES = 20000
ADD_CHANNEL_MIN_TIMES = 3        # Kanäle mit Kanal-ID ab so vielen gesehenen Videos kommen in die Probe
ADD_CHANNEL_MAX = 40
_WATCHED = re.compile(r"^(?:Angesehen|Watched)[:\s]+(.+)$", re.I)
_CHANNEL_URL = re.compile(r"/channel/(UC[\w-]{22})")
_NOISE = re.compile(r"asmr|einschlaf|schlaflosigkeit|for sleep|sleep music|relaxation|regengeräusch|#shorts", re.I)


def _clean_channel(name: str) -> str:
    m = _GLUED.match(name)
    return (m.group(1) if m else name).strip()


def _clean_title(t: str) -> str:
    t = (t or "").strip()
    t = re.sub(r"^(?:Watched|Angesehen)[:\s]+", "", t, flags=re.I)
    t = re.sub(r"\s+angesehen$", "", t, flags=re.I)
    return t.strip("„“\"' ").strip()


def parse_any(text: str) -> list[dict]:
    """Erkennt das Format: Takeout-JSON, My-Activity-Text oder Verlaufsseite."""
    stripped = (text or "").lstrip()
    if stripped.startswith("["):
        try:
            return entries_from_takeout(json.loads(stripped))
        except ValueError:
            pass
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    if sum(1 for l in lines if _WATCHED.match(l)) >= 3:
        return parse_activity(lines)
    return parse(text)


def entries_from_takeout(items: list) -> list[dict]:
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not it.get("titleUrl"):
            continue                           # gelöschte Videos haben keinen Link
        details = " ".join((d.get("name") or "") for d in it.get("details") or [] if isinstance(d, dict)).lower()
        if "ads" in details or "anzeige" in details or "werbung" in details:
            continue                           # Werbung
        sub = (it.get("subtitles") or [{}])[0]
        idm = _VIDEO_ID.search(it.get("titleUrl", ""))
        cm = _CHANNEL_URL.search(sub.get("url") or "")
        out.append({"title": _clean_title(it.get("title", ""))[:200], "channel": (sub.get("name") or "")[:100],
                    "channel_id": cm.group(1) if cm else None, "video_id": idm.group(1) if idm else None,
                    "watched_at": it.get("time"), "duration_s": None})
    return [e for e in out if e["title"] and e["channel"]][:MAX_ENTRIES]


def parse_activity(lines: list[str]) -> list[dict]:
    """myactivity.google.com: „Angesehen <Titel>“, darunter der Kanal."""
    out = []
    for i, line in enumerate(lines):
        m = _WATCHED.match(line)
        if not m or i + 1 >= len(lines):
            continue
        channel = lines[i + 1]
        if re.match(r"^\d{1,2}:\d{2}|^(?:youtube|details)$", channel, re.I) or _WATCHED.match(channel):
            continue
        out.append({"title": _clean_title(m.group(1))[:200], "channel": channel[:100], "duration_s": None,
                    "video_id": None})
    return out[:MAX_ENTRIES]


def parse(text: str) -> list[dict]:
    """Findet Einträge über die Aufrufzahl-Zeile: davor Kanal, davor Titel, davor (optional) Laufzeit."""
    lines: list[tuple[str, str | None]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        vid = None
        m = _LINK.search(line)
        if m:
            idm = _VIDEO_ID.search(m.group(2))
            vid = idm.group(1) if idm else None
            line = _LINK.sub(lambda x: x.group(1), line).strip()
        lines.append((line, vid))

    out: list[dict] = []
    for i, (line, _) in enumerate(lines):
        if not _VIEWS.match(line) or "aufrufe" in line.lower():
            continue                           # „12 Mio. Aufrufe“ = Shorts
        j = i - 1
        # Mehrere Kanäle: „Asmongold Clips“ / „und Asmongold TV“
        while j >= 0 and lines[j][0].lower().startswith("und "):
            j -= 1
        if j < 1:
            continue
        channel, title_line = lines[j][0], lines[j - 1]
        if _DUR.match(title_line[0]) or _VIEWS.match(title_line[0]) or title_line[0].lower() in _SKIP_LINES:
            continue
        dur_line = lines[j - 2][0] if j >= 2 else ""
        dm = _DUR.match(dur_line)
        duration = (int(dm.group(1) or 0) * 3600 + int(dm.group(2)) * 60 + int(dm.group(3))) if dm else None
        vid = title_line[1] or (lines[j - 2][1] if j >= 2 and dm else None)
        out.append({"title": title_line[0][:200], "channel": _clean_channel(channel)[:100],
                    "duration_s": duration, "video_id": vid})
    return out[:MAX_ENTRIES]


def import_text(text: str) -> dict:
    return import_entries(parse_any(text))


def clean_entries(raw: list) -> list[dict]:
    """Von der Oberfläche vorverdichtete Einträge (Takeout-Datei) prüfen."""
    out = []
    for e in raw[:MAX_ENTRIES] if isinstance(raw, list) else []:
        if not isinstance(e, dict):
            continue
        title, channel = _clean_title(str(e.get("title") or ""))[:200], str(e.get("channel") or "").strip()[:100]
        if not title or not channel:
            continue
        vid, cid, ts = str(e.get("video_id") or ""), str(e.get("channel_id") or ""), str(e.get("watched_at") or "")
        out.append({"title": title, "channel": channel, "duration_s": None,
                    "video_id": vid if re.fullmatch(r"[\w-]{11}", vid) else None,
                    "channel_id": cid if re.fullmatch(r"UC[\w-]{22}", cid) else None,
                    "watched_at": ts if ts and db.parse_ts(ts) else None})
    return out


def import_entries(entries: list[dict]) -> dict:
    """Übernimmt die Einträge. Mehrfach Gesehenes zählt stärker; erneutes Einfügen verdoppelt nichts."""
    counts: dict[tuple[str, str], dict] = {}
    skipped = 0
    for e in entries:
        if (e["duration_s"] and e["duration_s"] > 4.5 * 3600) or _NOISE.search(e["title"]):
            skipped += 1                       # Einschlafvideos, ASMR & Co. sagen nichts über Interessen
            continue
        key = (e["title"], e["channel"])
        c = counts.setdefault(key, {**e, "times": 0})
        c["times"] += 1
        c["video_id"] = c["video_id"] or e.get("video_id")
        c["channel_id"] = c.get("channel_id") or e.get("channel_id")
        if e.get("watched_at") and (not c.get("watched_at") or e["watched_at"] > c["watched_at"]):
            c["watched_at"] = e["watched_at"]
    chan_times: dict[str, list] = {}
    for (title, channel), e in counts.items():
        if e.get("channel_id"):
            ct = chan_times.setdefault(e["channel_id"], [channel, 0])
            ct[1] += e["times"]
    new = 0
    with db.tx() as conn:
        for (title, channel), e in counts.items():
            row = conn.execute("SELECT id, times FROM watch_history WHERE title=? AND channel_title=?",
                               (title, channel)).fetchone()
            if row:
                conn.execute("UPDATE watch_history SET times=MAX(times, ?), video_id=COALESCE(video_id, ?), "
                             "watched_at=COALESCE(?, watched_at) WHERE id=?",
                             (e["times"], e["video_id"], e.get("watched_at"), row["id"]))
            else:
                conn.execute("INSERT INTO watch_history (title, channel_title, duration_s, video_id, times, imported_at, "
                             "watched_at) VALUES (?,?,?,?,?,?,?)",
                             (title, channel, e["duration_s"], e["video_id"], e["times"], db.now_iso(),
                              e.get("watched_at")))
                new += 1
        # Kanal-IDs aus dem Export: Zuordnung ohne Kontingent
        for cid, (title, _) in chan_times.items():
            conn.execute("INSERT OR REPLACE INTO history_channels (title, channel_id, note, resolved_at) VALUES (?,?,?,?)",
                         (title, cid, "aus Export", db.now_iso()))
    # Oft gesehene Kanäle in die Probe (ihr Feed wird gelesen) – begrenzt, damit das Archiv nicht überläuft
    frequent = sorted(((n, cid, t) for cid, (t, n) in chan_times.items() if n >= ADD_CHANNEL_MIN_TIMES), reverse=True)
    for n, cid, title in frequent[:ADD_CHANNEL_MAX]:
        _add_channel(cid, title, n)
    resolved = resolve_from_links()
    from . import themenkatalog
    themen = themenkatalog.aus_verlauf()
    offen = db.one("""SELECT COUNT(*) AS n FROM (SELECT h.channel_title FROM watch_history h
                      LEFT JOIN history_channels c ON c.title=h.channel_title WHERE c.title IS NULL
                      GROUP BY h.channel_title HAVING SUM(h.times) >= 2)""")["n"]
    return {"found": len(entries), "new": new, "skipped": skipped, "channels_from_links": resolved + len(chan_times),
            "channels_added": min(len(frequent), ADD_CHANNEL_MAX), "channels_pending": offen, "themen": themen,
            **summary()}


def resolve_from_links() -> int:
    """Kanal-IDs über die Video-Links ermitteln: videos.list kostet 1 Einheit für 50 Videos."""
    if not youtube.has_key():
        return 0
    open_titles = {r["channel_title"] for r in db.rows(
        "SELECT h.channel_title FROM watch_history h LEFT JOIN history_channels c ON c.title=h.channel_title "
        "WHERE c.title IS NULL")}
    known = {(r["title"] or "").lower(): r["channel_id"] for r in db.rows("SELECT channel_id, title FROM channels")}
    with db.tx() as conn:
        for t in list(open_titles):
            if t.lower() in known:
                conn.execute("INSERT OR IGNORE INTO history_channels (title, channel_id, note, resolved_at) VALUES (?,?,?,?)",
                             (t, known[t.lower()], "bekannt", db.now_iso()))
                open_titles.discard(t)
    # Schon bekannte Kanäle, die du oft gesehen hast, kommen in den Pool
    for r in db.rows("""SELECT c.channel_id, h.channel_title, SUM(h.times) AS n FROM watch_history h
                        JOIN history_channels c ON c.title=h.channel_title WHERE c.channel_id IS NOT NULL
                        GROUP BY c.channel_id HAVING n >= ?""", (POOL_AB_MAL,)):
        _add_channel(r["channel_id"], r["channel_title"], r["n"])
    ids = [r["video_id"] for r in db.rows(
        "SELECT video_id, channel_title FROM watch_history WHERE video_id IS NOT NULL") if r["channel_title"] in open_titles]
    found = 0
    for k in range(0, len(ids), 50):
        try:
            details = youtube.video_details(ids[k:k + 50])
        except youtube.YouTubeError:
            break
        for d in details:
            if not d.get("channel_id"):
                continue
            _add_channel(d["channel_id"], d["channel_title"])
            with db.tx() as conn:
                # Titel aus dem Verlauf kann vom Kanalnamen abweichen → über das Video zuordnen
                h = conn.execute("SELECT channel_title FROM watch_history WHERE video_id=?", (d["video_id"],)).fetchone()
                if h:
                    cur = conn.execute("INSERT OR IGNORE INTO history_channels (title, channel_id, note, resolved_at) "
                                       "VALUES (?,?,?,?)", (h["channel_title"], d["channel_id"], "über Link", db.now_iso()))
                    found += cur.rowcount
    return found


POOL_AB_MAL = 3                  # so oft gesehen → Kanal kommt gleich in den Pool statt nur in die Probe


def _add_channel(channel_id: str, title: str, mal: int = 0) -> None:
    """Kanal aus deinem Verlauf: kommt in die Probe (Feed wird gelesen), oft gesehene gleich in den Pool.
    Was du selbst eingestellt hast (status_by='nutzer'), bleibt unangetastet."""
    st = "pool" if mal >= POOL_AB_MAL else "probe"
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO channels (channel_id, title, status, hits, first_seen, status_by, kind, kind_by)
               VALUES (?,?, ?, 0, ?, 'auto', ?, 'auto')
               ON CONFLICT(channel_id) DO UPDATE SET
                 status=CASE WHEN channels.status_by='nutzer' THEN channels.status
                             WHEN channels.status='entdeckt' OR (excluded.status='pool' AND channels.status IN ('probe','zurueckgestellt'))
                             THEN excluded.status ELSE channels.status END""",
            (channel_id, title, st, db.now_iso(), detect_channel_kind(title)))


def next_channel_lookup() -> str | None:
    """Nächster mehrfach gesehener, noch unbekannter Kanal für die (teure) Kanalsuche."""
    r = db.one("""SELECT h.channel_title, SUM(h.times) AS n FROM watch_history h
                  LEFT JOIN history_channels c ON c.title=h.channel_title
                  WHERE c.title IS NULL GROUP BY h.channel_title HAVING n >= 2 ORDER BY n DESC LIMIT 1""")
    return r["channel_title"] if r else None


def lookup_channel(title: str) -> str:
    """Kanalsuche (100 Einheiten). Nur ein genau passender Name wird übernommen."""
    note, cid = "nicht gefunden", None
    try:
        for c in youtube.search_channels(title, max_results=5):
            if c["title"].strip().lower() == title.strip().lower():
                cid = c["channel_id"]
                mal = db.one("SELECT COALESCE(SUM(times),0) AS n FROM watch_history WHERE channel_title=?", (title,))["n"]
                _add_channel(cid, c["title"], mal)
                note = "über Kanalsuche"
                break
    except youtube.YouTubeError as e:
        if e.reason in ("quotaExceeded", "dailyLimitExceeded", "localQuota"):
            raise
        note = f"Fehler: {e}"
    with db.tx() as conn:
        conn.execute("INSERT OR REPLACE INTO history_channels (title, channel_id, note, resolved_at) VALUES (?,?,?,?)",
                     (title, cid, note, db.now_iso()))
    return note


def rows_for_profile() -> list[dict]:
    return db.rows("""SELECT h.title, h.channel_title, h.times, h.imported_at, h.watched_at, c.channel_id
                      FROM watch_history h
                      LEFT JOIN history_channels c ON c.title=h.channel_title""")


def summary() -> dict:
    total = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(times),0) AS t FROM watch_history")
    top = db.rows("""SELECT h.channel_title AS title, SUM(h.times) AS n, MAX(c.channel_id) AS channel_id,
                            MAX(c.note) AS note
                     FROM watch_history h LEFT JOIN history_channels c ON c.title=h.channel_title
                     GROUP BY h.channel_title ORDER BY n DESC, h.channel_title LIMIT 15""")
    return {"entries": total["n"], "views": total["t"], "top_channels": top}


def clear() -> None:
    with db.tx() as conn:
        conn.execute("DELETE FROM watch_history")
        conn.execute("DELETE FROM history_channels")

"""Notizzettel: Favoriten, die du frei notierst – Kanäle, Serien, Filme, Genres oder Stichwörter.

Eine Zeile = ein Eintrag. Optional mit Vorsilbe:
    Kanal: Terra X
    Serie: Expeditionen ins Tierreich
    Film: Das Boot
    Genre: Naturdokus
    einfach ein Stichwort
"""

from __future__ import annotations

import re

from . import db
from .catalog import detect_channel_kind

KINDS = {"kanal": "Kanal", "serie": "Serie", "film": "Film", "genre": "Genre", "stichwort": "Stichwort"}
_PREFIX = re.compile(r"^\s*(kanal|channel|serie|reihe|film|genre|thema|stichwort)\s*[:\-–]\s*(.+)$", re.I)
_ALIASES = {"channel": "kanal", "reihe": "serie", "thema": "genre"}
_FILLER = {"der", "die", "das", "und", "ein", "eine", "the", "of", "von", "mit", "im", "in", "zu", "zum", "zur", "den", "dem"}
_EPISODE = re.compile(r"(?:folge|episode|teil|part|ep\.?)\s*(\d+)", re.I)


def parse(text: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    channel_titles = {(r["title"] or "").lower(): r["title"] for r in db.rows("SELECT title FROM channels")}
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("-•*").strip()
        if not line or line.startswith("#"):
            continue
        m = _PREFIX.match(line)
        if m:
            kind = m.group(1).lower()
            kind = _ALIASES.get(kind, kind)
            value = m.group(2).strip()
        else:
            # Ohne Vorsilbe: bekannter Kanalname → Kanal, sonst Stichwort
            value = line
            kind = "kanal" if line.lower() in channel_titles else "stichwort"
        value = value[:120]
        if value and (kind, value) not in entries:
            entries.append((kind, value))
    return entries[:100]


def as_text() -> str:
    out = []
    for f in db.rows("SELECT kind, text FROM favorites ORDER BY position, id"):
        out.append(f"{KINDS[f['kind']]}: {f['text']}")
    return "\n".join(out)


def save(text: str) -> list[int]:
    """Ersetzt den Zettel. Unveränderte Einträge behalten ihren Zustand. Gibt die IDs neuer Einträge zurück."""
    entries = parse(text)
    new_ids: list[int] = []
    with db.tx() as conn:
        existing = {(r["kind"], r["text"]): r for r in conn.execute("SELECT * FROM favorites").fetchall()}
        keep = set()
        for pos, (kind, value) in enumerate(entries):
            row = existing.get((kind, value))
            if row:
                conn.execute("UPDATE favorites SET position=? WHERE id=?", (pos, row["id"]))
                keep.add(row["id"])
            else:
                cur = conn.execute("INSERT INTO favorites (kind, text, position, created_at) VALUES (?,?,?,?)",
                                   (kind, value, pos, db.now_iso()))
                new_ids.append(cur.lastrowid)
        for row in existing.values():
            if row["id"] not in keep:
                conn.execute("DELETE FROM favorites WHERE id=?", (row["id"],))
                # gestrichener Kanal-Favorit: Kanal wieder der Automatik überlassen
                if row["kind"] == "kanal" and row["channel_id"]:
                    conn.execute("UPDATE channels SET status='probe', status_by='auto' WHERE channel_id=? "
                                 "AND status='pool' AND status_by='favorit'", (row["channel_id"],))
    resolve_known_channels()
    return new_ids


def set_channel(fav_id: int, channel_id: str, title: str, note: str) -> None:
    """Kanal-Favorit mit einem YouTube-Kanal verbinden und fest in den Pool nehmen."""
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO channels (channel_id, title, status, hits, first_seen, status_by, kind, kind_by)
               VALUES (?,?, 'pool', 0, ?, 'favorit', ?, 'auto')
               ON CONFLICT(channel_id) DO UPDATE SET
                 status=CASE WHEN channels.status_by='nutzer' THEN channels.status ELSE 'pool' END,
                 status_by=CASE WHEN channels.status_by='nutzer' THEN 'nutzer' ELSE 'favorit' END,
                 last_feed_at=NULL""",
            (channel_id, title, db.now_iso(), detect_channel_kind(title)))
        conn.execute("UPDATE favorites SET channel_id=?, note=? WHERE id=?", (channel_id, note, fav_id))


def resolve_known_channels() -> None:
    """Kanal-Favoriten zuerst ohne Kontingent über bereits bekannte Kanäle auflösen."""
    for f in db.rows("SELECT id, text FROM favorites WHERE kind='kanal' AND channel_id IS NULL"):
        name = f["text"].lower()
        rows = db.rows("SELECT channel_id, title FROM channels WHERE lower(title)=?", (name,)) or \
            db.rows("SELECT channel_id, title FROM channels WHERE lower(title) LIKE ? ORDER BY length(title) LIMIT 1",
                    (f"%{name}%",))
        if rows:
            set_channel(f["id"], rows[0]["channel_id"], rows[0]["title"], f"gefunden: {rows[0]['title']}")


# --------------------------------------------------------------------------- Abgleich mit Videos

def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", text.lower()) if len(w) >= 2 and w not in _FILLER]


def matchers() -> list[dict]:
    out = []
    for f in db.rows("SELECT * FROM favorites ORDER BY position, id"):
        out.append(prepare(f))
    return out


def _norm(text: str) -> str:
    return " " + " ".join(re.findall(r"\w+", (text or "").lower())) + " "


def prepare(f: dict) -> dict:
    f["words"] = _words(f["text"])
    f["patterns"] = [re.compile(r"(?<!\w)" + re.escape(w) + r"(?!\w)") for w in f["words"]]
    f["phrase"] = _norm(f["text"])      # Serien/Filme: genaue Wortfolge
    return f


def match(v: dict, favs: list[dict]) -> list[dict]:
    """Welche Favoriten trifft dieses Video? Serien/Filme: alle Wörter im Titel. Genre/Stichwort: in Titel oder Beschreibung."""
    hits = []
    title = (v.get("title") or "").lower()
    desc = (v.get("description") or "").lower()[:800]
    for f in favs:
        if f["kind"] == "kanal":
            if (f["channel_id"] and v.get("channel_id") == f["channel_id"]) or \
                    (v.get("channel_title") or "").lower() == f["text"].lower():
                hits.append(f)
            continue
        if f["kind"] in ("serie", "film"):
            if f["phrase"].strip() and f["phrase"] in _norm(title):
                hits.append(f)
            continue
        # Genre/Stichwort: alle Wörter in Titel/Beschreibung – oder von der Suche für diesen Eintrag gefunden
        found_for_it = (v.get("source") or "").startswith(f"fav:{f['id']}:")
        if found_for_it or (f["patterns"] and all(p.search(f"{title} {desc}") for p in f["patterns"])):
            hits.append(f)
    return hits


def episode_number(title: str) -> int | None:
    m = _EPISODE.search(title or "")
    return int(m.group(1)) if m else None


def overview() -> list[dict]:
    """Zettel-Einträge mit Stand: Videos im Archiv, bereits gesendet, Kanalstatus."""
    favs = matchers()
    stats = {f["id"]: {"videos": 0, "aired": 0} for f in favs}
    aired = {r["video_id"] for r in db.rows("SELECT DISTINCT video_id FROM program_schedule WHERE started_at IS NOT NULL")}
    for v in db.rows("SELECT video_id, title, description, channel_id, channel_title, source FROM videos "
                     "WHERE status='geeignet'"):
        for f in match(v, favs):
            stats[f["id"]]["videos"] += 1
            if v["video_id"] in aired:
                stats[f["id"]]["aired"] += 1
    chans = {r["channel_id"]: r for r in db.rows("SELECT channel_id, title, status FROM channels")}
    searched = {r["query"] for r in db.rows("SELECT DISTINCT query FROM search_runs WHERE path='favoriten'")}
    out = []
    for f in favs:
        stats[f["id"]]["searched"] = any(f["text"] in q for q in searched)
        c = chans.get(f["channel_id"]) if f["channel_id"] else None
        out.append({
            "id": f["id"], "kind": f["kind"], "kind_label": KINDS[f["kind"]], "text": f["text"],
            "note": f["note"], "channel": c["title"] if c else None, "channel_status": c["status"] if c else None,
            **stats[f["id"]],
        })
    return out

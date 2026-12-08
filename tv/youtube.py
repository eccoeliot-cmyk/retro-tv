"""YouTube Data API v3 und Kanal-RSS-Feeds – inklusive Kontingentbuchhaltung."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from . import db
from .config import load_config

API_BASE = "https://www.googleapis.com/youtube/v3/"
RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
QUOTA_COST = {"search": 100, "videos": 1, "channels": 1, "playlistItems": 1}
DAILY_QUOTA = 10_000


class YouTubeError(Exception):
    def __init__(self, message: str, status: int = 502, reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


# --------------------------------------------------------------------------- Kontingent

def quota_day() -> str:
    """Das Kontingent wird um Mitternacht pazifischer Zeit zurückgesetzt."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    except Exception:  # Windows ohne tzdata: Näherung mit UTC-8
        return (datetime.now(timezone.utc) - timedelta(hours=8)).date().isoformat()


def quota_used(endpoint: str | None = None) -> int:
    sql = "SELECT COALESCE(SUM(units),0) AS u FROM quota_log WHERE quota_day=?"
    params: list = [quota_day()]
    if endpoint:
        sql += " AND endpoint=?"
        params.append(endpoint)
    return int(db.one(sql, params)["u"])


def _log_quota(endpoint: str, ok: bool) -> None:
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO quota_log (ts, quota_day, endpoint, units, ok) VALUES (?,?,?,?,?)",
            (db.now_iso(), quota_day(), endpoint, QUOTA_COST.get(endpoint, 1), int(ok)),
        )


# --------------------------------------------------------------------------- HTTP

def _get(url: str, timeout: float = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "personal-tv/0.2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def has_key() -> bool:
    return bool(load_config().get("youtube_api_key"))


def api(endpoint: str, params: dict) -> dict:
    key = load_config().get("youtube_api_key", "")
    if not key:
        raise YouTubeError("Kein YouTube-API-Schlüssel hinterlegt.", 400, "noKey")
    if quota_used() + QUOTA_COST.get(endpoint, 1) > DAILY_QUOTA:
        raise YouTubeError("Tageskontingent erschöpft.", 429, "quotaExceeded")
    query = urllib.parse.urlencode({**params, "key": key})
    try:
        data = json.loads(_get(f"{API_BASE}{endpoint}?{query}"))
        _log_quota(endpoint, True)
        return data
    except urllib.error.HTTPError as e:
        _log_quota(endpoint, False)
        try:
            err = json.loads(e.read()).get("error", {})
            reason = (err.get("errors") or [{}])[0].get("reason", "")
            msg = err.get("message", str(e))
        except Exception:
            reason, msg = "", str(e)
        raise YouTubeError(f"YouTube API ({endpoint}): {msg}", e.code, reason) from None
    except urllib.error.URLError as e:
        raise YouTubeError(f"Netzwerkfehler: {e.reason}") from None


# --------------------------------------------------------------------------- Videos

_DUR = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def iso_duration_s(value: str) -> int:
    m = _DUR.fullmatch(value or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def _blocked_in(region: str, content_details: dict) -> bool:
    rr = content_details.get("regionRestriction") or {}
    if "allowed" in rr and region not in rr["allowed"]:
        return True
    return region in rr.get("blocked", [])


def video_details(ids: list[str]) -> list[dict]:
    """videos.list – 1 Einheit pro 50 IDs. Gelöschte/private Videos fehlen in der Antwort."""
    region = load_config().get("region", "DE")
    out: list[dict] = []
    for i in range(0, len(ids), 50):
        chunk = ids[i: i + 50]
        data = api("videos", {"part": "snippet,contentDetails,status,statistics", "id": ",".join(chunk)})
        for item in data.get("items", []):
            sn, cd, st = item["snippet"], item["contentDetails"], item["status"]
            out.append({
                "video_id": item["id"],
                "title": sn.get("title", ""),
                "description": sn.get("description", "")[:1500],
                "channel_id": sn.get("channelId", ""),
                "channel_title": sn.get("channelTitle", ""),
                "published_at": sn.get("publishedAt", ""),
                "duration_s": iso_duration_s(cd.get("duration", "")),
                "embeddable": bool(st.get("embeddable", False)) and st.get("privacyStatus") == "public",
                "blocked_here": _blocked_in(region, cd),
                "live": sn.get("liveBroadcastContent", "none"),
                "lang": (sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "").lower(),
                "views": int(item.get("statistics", {}).get("viewCount", 0) or 0),
                "thumbnail": (sn.get("thumbnails", {}).get("medium") or {}).get("url", ""),
            })
    return out


def search_ids(q: str, max_results: int = 50, published_after: datetime | None = None,
               order: str | None = None, duration: str | None = None) -> list[str]:
    """search.list – 100 Einheiten. Liefert nur IDs; Details holt video_details().
    order: relevance | date | viewCount;  duration: short | medium | long (> 20 Min.)"""
    cfg = load_config()
    params = {
        "part": "id", "type": "video", "q": q, "maxResults": max(1, min(max_results, 50)),
        "regionCode": cfg.get("region", "DE"), "relevanceLanguage": cfg.get("language", "de"),
        "videoEmbeddable": "true", "safeSearch": "none",
    }
    if published_after:
        params["publishedAfter"] = published_after.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if order:
        params["order"] = order
    if duration:
        params["videoDuration"] = duration
    data = api("search", params)
    return [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]


def uploads_seite(channel_id: str, seite: str | None = None) -> tuple[list[str], str | None]:
    """Eine Seite (50) der Upload-Liste eines Kanals – 1 Einheit statt 100 für eine Suche.
    Gibt (Video-IDs, Kennung der nächsten Seite oder None) zurück."""
    if not channel_id.startswith("UC"):
        return [], None
    return playlist_seite("UU" + channel_id[2:], seite)


def playlist_seite(playlist_id: str, seite: str | None = None) -> tuple[list[str], str | None]:
    """Eine Seite (50) einer Playlist in ihrer Reihenfolge – 1 Einheit. (Video-IDs, nächste Seite oder None)."""
    params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
    if seite:
        params["pageToken"] = seite
    data = api("playlistItems", params)
    ids = [it["contentDetails"]["videoId"] for it in data.get("items", []) if it.get("contentDetails", {}).get("videoId")]
    return ids, data.get("nextPageToken")


def search_playlists(q: str, max_results: int = 10) -> list[dict]:
    """Playlist-Suche (search.list type=playlist) – 100 Einheiten. Serien stehen oft geordnet in Playlists."""
    cfg = load_config()
    data = api("search", {"part": "snippet", "type": "playlist", "q": q, "maxResults": max(1, min(max_results, 50)),
                          "regionCode": cfg.get("region", "DE"), "relevanceLanguage": cfg.get("language", "de")})
    return [{"playlist_id": it["id"]["playlistId"], "title": it["snippet"].get("title") or "",
             "channel_id": it["snippet"].get("channelId"), "channel_title": it["snippet"].get("channelTitle")}
            for it in data.get("items", []) if it.get("id", {}).get("playlistId")]


def search_channels(q: str, max_results: int = 5) -> list[dict]:
    """Kanalsuche (search.list type=channel) – 100 Einheiten."""
    cfg = load_config()
    # ohne Sprachvorgabe: auch englischsprachige Kanäle aus deinem Verlauf sollen gefunden werden
    data = api("search", {"part": "snippet", "type": "channel", "q": q, "maxResults": max_results,
                          "regionCode": cfg.get("region", "DE")})
    return [{"channel_id": it["snippet"]["channelId"], "title": it["snippet"]["channelTitle"]}
            for it in data.get("items", []) if it.get("snippet", {}).get("channelId")]


# --------------------------------------------------------------------------- RSS

_ATOM = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
         "media": "http://search.yahoo.com/mrss/"}


def channel_feed_ids(channel_id: str) -> tuple[str, list[str]]:
    """Kanal-RSS: kostenlos, ohne Schlüssel. Liefert Kanalname und die ~15 neuesten Video-IDs."""
    if not re.fullmatch(r"UC[\w-]{22}", channel_id):
        raise YouTubeError("Ungültige Kanal-ID.", 400, "badChannelId")
    try:
        root = ET.fromstring(_get(RSS_URL.format(channel_id)))
    except urllib.error.HTTPError as e:
        raise YouTubeError(f"RSS-Feed nicht abrufbar (HTTP {e.code}).", e.code) from None
    except (urllib.error.URLError, ET.ParseError) as e:
        raise YouTubeError(f"RSS-Fehler: {e}") from None
    title = root.findtext("a:title", default="", namespaces=_ATOM)
    ids = [e.findtext("yt:videoId", default="", namespaces=_ATOM) for e in root.findall("a:entry", _ATOM)]
    return title, [i for i in ids if i]

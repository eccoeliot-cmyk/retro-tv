"""Musik-Sender: Musikclips nach deinem Geschmack – keine Konzerte, Dokus, Podcasts, Talentshows oder Reaktionsvideos.

Geschmack = Künstler, deren Clips du gesehen hast: im eingefügten YouTube-Verlauf („Künstler - Titel“ auf dem eigenen
Kanal, „Official Video“, VEVO, „- Topic“) und auf dem Sender zu Ende geschaute Clips; mit 👎 bewertete fallen weg.
Daraus werden die Suchbegriffe für den Nachschub („MEUTE official music video“).
"""
from __future__ import annotations

import re
from collections import Counter

from . import db

CLIP_MIN_S = 90
CLIP_MAX_S = 10 * 60
CLIP = re.compile(r"(?i)official\s*(music\s*)?video|offizielles\s*(musik)?video|music\s*video|musikvideo|videoclip|"
                  r"official\s*clip|\bvevo\b")
NICHT = re.compile(r"(?i)konzert|concert|\blive\b|full show|ganze show|festival|rockpalast|tiny desk|session|unplugged|"
                   r"\bdoku|dokumentation|reportage|interview|podcast|gespräch|\btalk|reacts?\b|reaktion|reagier|"
                   r"making.?of|behind the scenes|tutorial|lesson|karaoke|drum cover|guitar cover|playthrough|"
                   r"analyse|review|supertalent|the voice|dsds|superstar|got talent|casting|x factor|comedy|stand.?up|"
                   r"trailer|full album|ganzes album|mix\b|megamix|compilation|\bstory\b|\bstories\b")
GRUNDBEGRIFFE = ["Official Music Video", "Offizielles Musikvideo", "Musikvideo deutsch"]
GESCHMACK_MAX = 12


def ist_clip(v: dict) -> bool:
    """Ein Musikclip (Official Video & Co.) – kein Konzert, keine Doku, kein Gespräch, keine Show."""
    d = v.get("duration_s") or 0
    titel = v.get("title") or ""
    return (CLIP_MIN_S <= d <= CLIP_MAX_S and not NICHT.search(titel)
            and bool(CLIP.search(f"{titel} {v.get('channel_title') or ''}") or _kuenstler(titel, v.get("channel_title"))))


def _kuenstler(titel: str | None, kanal: str | None) -> str | None:
    """„Künstler - Titel“: der Künstler, wenn das Video auf seinem eigenen Kanal (oder VEVO/Topic) liegt oder sich
    selbst als Musikvideo ausweist."""
    titel, kanal = (titel or "").strip(), (kanal or "").strip()
    if NICHT.search(titel) or " - " not in titel:
        return None
    vorn = titel.split(" - ", 1)[0].strip()
    k = re.sub(r"(?i)vevo$|\s*-\s*topic$", "", kanal).strip()
    if k and vorn.lower() == k.lower():
        return vorn
    if CLIP.search(titel) and 1 < len(vorn) <= 40:
        return vorn
    return None


def geschmack() -> list[str]:
    """Die Künstler, deren Clips du am meisten gesehen hast (häufigste zuerst)."""
    zaehler: Counter = Counter()
    for r in db.rows("SELECT title, channel_title, times FROM watch_history"):
        a = _kuenstler(r["title"], r["channel_title"])
        if a:
            zaehler[a] += int(r["times"] or 1)
    for r in db.rows("""SELECT v.title, v.channel_title FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                        WHERE s.status='gesendet' AND s.sender='musik'"""):
        a = _kuenstler(r["title"], r["channel_title"])
        if a:
            zaehler[a] += 1
    for r in db.rows("""SELECT v.title, v.channel_title FROM events e JOIN videos v ON v.video_id=e.video_id
                        WHERE e.type='feedback' AND e.payload LIKE '%"down"%'"""):
        a = _kuenstler(r["title"], r["channel_title"])
        if a:
            zaehler.pop(a, None)
    return [a for a, _ in zaehler.most_common(GESCHMACK_MAX)]


def suchbegriffe() -> list[str]:
    return [f"{a} official music video" for a in geschmack()] + GRUNDBEGRIFFE

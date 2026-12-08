"""Interessenprofil – vollständig aus dem Ereignisprotokoll abgeleitet.

Das Profil wird nie direkt gespeichert, sondern bei Bedarf neu berechnet. So lässt sich die
Lernlogik verbessern und rückwirkend auf alle bisherigen Ereignisse anwenden.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field

from . import db, history
from .catalog import load_interests, match_topics

HALF_LIFE_DAYS = 14      # Ereignisse verlieren alle 14 Tage die Hälfte ihres Gewichts
LEARN_RATE = 0.35        # wie stark Gelerntes das Startgewicht verschiebt
SATURATION_HALF_LIFE_H = 30   # Sättigung pro Thema klingt nach gut einem Tag zur Hälfte ab
HISTORY_HALF_LIFE_DAYS = 45   # eingefügter YouTube-Verlauf: Starthilfe, die langsam ausläuft
HISTORY_SIGNAL = 0.5          # je gesehenem Video im Verlauf (eigenes Schauen im Sender zählt 1.0)
HISTORY_MAX = 3.0             # Verlauf schiebt ein Thema höchstens so weit (sättigend) – sonst landen viele
HISTORY_SCALE = 8.0           # Themen gleich am Höchstgewicht; Rangfolge relativ zum Spitzenthema (s. compute)
FORMATS = ("nachricht", "kurzbeitrag", "reportage", "doku")


@dataclass
class View:
    """Ein Sehvorgang: ein Video innerhalb einer Sitzung."""
    video_id: str
    ts: str
    max_pos: float = 0.0
    duration: float = 0.0
    ended: bool = False
    skipped: bool = False
    vorschau: bool = False               # nur in der Vorschau gestrichen (nach Titel geurteilt)
    aborted: bool = False
    enough: bool = False      # „Genug davon für heute“ – Sättigung, keine Ablehnung
    umgeschaltet: bool = False  # Sender gewechselt / Film aus dem Regal: kein Urteil über das Video
    feedback: list[dict] = field(default_factory=list)


@dataclass
class Profile:
    weights: dict[str, float]            # effektives Gewicht je Interesse
    learned: dict[str, float]            # gelernter Rohwert je Interesse
    channel_score: dict[str, float]      # -1 … +1 je Kanal
    completed: set[str]                  # vollständig gesehene Videos
    views: int
    saturation: dict[str, float] = field(default_factory=dict)   # je Thema: kürzlich Gesehenes (in „Videos“)
    format_score: dict[str, float] = field(default_factory=dict) # Machart: -1 … +1 je Format
    too_long: float = 0.0                # abklingende Zahl von „zu lang“-Rückmeldungen
    rewatched: set[str] = field(default_factory=set)

    def saturation_factor(self, topics: list[str]) -> float:
        """1.0 = ungesättigt; sinkt, je mehr vom Thema kürzlich lief."""
        if not topics:
            return 1.0
        return 1.0 / (1.0 + 0.35 * max(self.saturation.get(t, 0.0) for t in topics))


SELBST_GEWAEHLT = ("film", "vorspann", "trailer", "gespeichert")   # aus Videothek/Regal – Überspringen = nur weiter


def _collect_views() -> list[View]:
    views: dict[tuple, View] = {}
    selbst: set[tuple] = set()
    for e in db.rows("SELECT ts, session_id, video_id, type, position, duration, payload FROM events "
                     "WHERE video_id IS NOT NULL ORDER BY id"):
        key = (e["session_id"], e["video_id"])
        v = views.get(key)
        if v is None:
            v = views[key] = View(video_id=e["video_id"], ts=e["ts"])
        v.ts = e["ts"]
        if e["position"] is not None:
            v.max_pos = max(v.max_pos, float(e["position"]))
        if e["duration"]:
            v.duration = max(v.duration, float(e["duration"]))
        t = e["type"]
        if t == "load" and e["payload"] and any(f'"kind": "{k}"' in e["payload"] or f'"kind":"{k}"' in e["payload"]
                                                for k in SELBST_GEWAEHLT):
            selbst.add(key)
        if t == "ended":
            v.ended = True
        elif t in ("umschalten", "videothek"):
            v.umgeschaltet = True             # zählt nicht als Überspringen oder Abbruch
        elif t == "skip_vorschau":
            v.skipped = v.vorschau = True
        elif t == "skip" and key in selbst and not (e["payload"] and "directive" in e["payload"]):
            v.umgeschaltet = True             # selbst gewählt (Videothek): weiter zur nächsten Folge ist kein „mag ich nicht“
        elif t == "skip":
            v.skipped = True
            if e["payload"] and "directive" in e["payload"]:
                v.enough = True
        elif t == "abort":
            # Ausschalten/Seite schließen ist keine Ablehnung des Inhalts
            if "page_closed" not in (e["payload"] or ""):
                v.aborted = True
        elif t == "feedback" and e["payload"]:
            try:
                v.feedback.append(json.loads(e["payload"]))
            except json.JSONDecodeError:
                pass
    return list(views.values())


def view_signal(v: View) -> tuple[float, float, float]:
    """Deutung eines Sehvorgangs → (Signal fürs Thema, für den Kanal, für die Machart)."""
    ratio = v.max_pos / v.duration if v.duration else 0.0
    if v.vorschau and not v.max_pos and not v.ended and not v.feedback:
        return -0.15, -0.3, 0.0       # nur nach dem Titel gestrichen: schwaches Signal, Kanal etwas stärker
    if v.ended or ratio >= 0.85:
        s = 1.0
    elif v.skipped or v.aborted:
        if v.max_pos < 45 or ratio < 0.05:
            s = -0.6          # Einstieg hat nicht gefesselt
        elif ratio < 0.4:
            s = -0.2          # zu lang oder doch uninteressant
        else:
            s = 0.3           # „genug gesehen“ – kein negatives Signal
    elif ratio >= 0.5:
        s = 0.5
    else:
        s = 0.1 if v.max_pos > 120 else 0.0
    topic_s, chan_s, fmt_s = s, s, s
    if s == -0.6:
        # Abbruch in den ersten Sekunden: eher Einstieg/Machart als das Thema
        topic_s = -0.3
    # Wurde ein Grund genannt oder war es „Genug davon“, ersetzt das die bloße Deutung des Überspringens
    explained = v.enough or any(fb.get("value") == "down" and fb.get("reason") for fb in v.feedback)
    if explained and s < 0:
        topic_s, chan_s, fmt_s = 0.0, 0.0, 0.0
    for fb in v.feedback:
        val, reason = fb.get("value"), fb.get("reason")
        if val == "up":
            topic_s += 1.5
            chan_s += 1.0
        elif val == "down":
            if reason == "thema":
                topic_s -= 1.5
            elif reason == "kanal":
                chan_s -= 2.0
            elif reason in ("zu_lang", "oberflaechlich"):
                topic_s -= 0.3
                chan_s -= 0.3
                fmt_s -= 1.0          # Machart passt nicht
            elif reason == "bekannt":
                topic_s -= 0.3
                chan_s -= 0.3
            else:
                topic_s -= 1.0
                chan_s -= 0.5
    return topic_s, chan_s, fmt_s


def compute(spur: list | None = None) -> Profile:
    """`spur`: wenn eine Liste übergeben wird, landen dort die Einzelbelege (für „Was ich über dich zu wissen glaube“)."""
    interests = load_interests(active_only=False)
    learned = {it.id: 0.0 for it in interests}
    chan: dict[str, float] = {}
    completed: set[str] = set()
    views = _collect_views()
    meta = {r["video_id"]: r for r in db.rows("SELECT video_id, channel_id, topics, format FROM videos")}
    now = db.now()
    saturation: dict[str, float] = {}
    fmt: dict[str, float] = {}
    too_long = 0.0
    watched_often: dict[str, int] = {}
    for v in views:
        if v.duration and v.max_pos / v.duration >= 0.5:
            watched_often[v.video_id] = watched_often.get(v.video_id, 0) + 1
    rewatched = {vid for vid, n in watched_often.items() if n >= 2}
    seen_rewatch: set[str] = set()
    for v in views:
        m = meta.get(v.video_id)
        if not m:
            continue
        ts = db.parse_ts(v.ts) or now
        decay = 0.5 ** (max(0.0, (now - ts).total_seconds()) / 86400 / HALF_LIFE_DAYS)
        topic_s, chan_s, fmt_s = view_signal(v)
        if v.video_id in rewatched and v.video_id not in seen_rewatch:
            topic_s += 0.8            # erneut angesehen: starkes Interesse
            seen_rewatch.add(v.video_id)
        if any(fb.get("value") == "down" and fb.get("reason") == "zu_lang" for fb in v.feedback):
            too_long += decay
        if m["format"] in FORMATS:
            fmt[m["format"]] = fmt.get(m["format"], 0.0) + fmt_s * decay
        hours = max(0.0, (now - ts).total_seconds()) / 3600
        watched = min(1.0, v.max_pos / v.duration) if v.duration else 0.0
        if v.ended:
            watched = 1.0
        sat_decay = 0.5 ** (hours / SATURATION_HALF_LIFE_H)
        if v.ended or (v.duration and v.max_pos / v.duration >= 0.85):
            completed.add(v.video_id)
        topics = json.loads(m["topics"] or "[]")
        if spur is not None:
            spur.append({"quelle": "sender", "view": v, "video_id": v.video_id, "ts": v.ts, "topics": topics,
                         "channel_id": m["channel_id"], "format": m["format"], "decay": decay,
                         "thema": topic_s * decay / math.sqrt(len(topics)) if topics else 0.0,
                         "kanal": chan_s * decay, "machart": fmt_s * decay,
                         "erneut": v.video_id in rewatched})
        for t in topics:
            if t in learned:
                learned[t] += topic_s * decay / math.sqrt(len(topics))
            if watched >= 0.2 and not v.enough:
                saturation[t] = saturation.get(t, 0.0) + watched * sat_decay
            elif v.enough:
                saturation[t] = saturation.get(t, 0.0) + 2.0 * sat_decay   # „Genug davon“ = gesättigt
        if m["channel_id"]:
            chan[m["channel_id"]] = chan.get(m["channel_id"], 0.0) + chan_s * decay
    # Eingefügter YouTube-Verlauf: leichte positive Signale für Themen und Kanäle
    hist_chan: dict[str, float] = {}
    hist_learned: dict[str, float] = {}
    for h in history.rows_for_profile():
        ts = db.parse_ts(h["watched_at"] or h["imported_at"]) or now   # Export: echter Sehzeitpunkt
        decay = 0.5 ** (max(0.0, (now - ts).total_seconds()) / 86400 / HISTORY_HALF_LIFE_DAYS)
        sig = HISTORY_SIGNAL * min(2, h["times"] or 1) * decay
        topics = match_topics(h["title"], "", interests)
        for t in topics:
            hist_learned[t] = hist_learned.get(t, 0.0) + sig / math.sqrt(len(topics))
        if spur is not None and topics:
            spur.append({"quelle": "verlauf", "title": h["title"], "topics": topics,
                         "thema": sig / math.sqrt(len(topics))})
        if h["channel_id"]:
            hist_chan[h["channel_id"]] = hist_chan.get(h["channel_id"], 0.0) + 0.8 * sig
    # Gesamtstärke wächst sättigend mit dem Spitzenthema; die Themen untereinander bleiben im
    # Verhältnis (Wurzel), damit auch bei sehr viel Verlauf die Rangfolge erhalten bleibt.
    spitze = max((x for t, x in hist_learned.items() if t in learned), default=0.0)
    if spitze > 0:
        staerke = HISTORY_MAX * math.tanh(spitze / HISTORY_SCALE)
        for t, x in hist_learned.items():
            if t in learned:
                learned[t] += staerke * math.sqrt(x / spitze)
    for cid, x in hist_chan.items():
        chan[cid] = chan.get(cid, 0.0) + min(2.0, x)
    weights = {
        it.id: (min(3.0, max(0.05, it.base_weight * math.exp(LEARN_RATE * learned[it.id]))) if it.active else 0.0)
        for it in interests
    }
    p = Profile(
        weights=weights, learned=learned,
        channel_score={c: math.tanh(s / 2) for c, s in chan.items()},
        completed=completed, views=len(views),
        saturation={t: round(x, 3) for t, x in saturation.items() if x >= 0.05},
        format_score={f: math.tanh(x / 3) for f, x in fmt.items()},
        too_long=too_long, rewatched=rewatched,
    )
    _ZULETZT.update(p=p, ts=time.monotonic())
    return p


# Das zuletzt berechnete Profil: Beim Umschalten soll die erste Sendung sofort stehen – das Profil wird danach im
# Hintergrund frisch berechnet (es ändert sich zwischen zwei Sendungen kaum).
_ZULETZT: dict = {"p": None, "ts": 0.0}
ZULETZT_MAX_S = 1800


def zuletzt() -> Profile:
    p = _ZULETZT["p"]
    if p is not None and time.monotonic() - _ZULETZT["ts"] < ZULETZT_MAX_S:
        return p
    return compute()


def apply_channel_lifecycle(p: Profile) -> None:
    """Kanäle steigen bei gutem Echo in den Pool auf und fallen bei schlechtem heraus (nur automatische Status)."""
    with db.tx() as conn:
        for cid, score in p.channel_score.items():
            if score >= 0.35:
                conn.execute("UPDATE channels SET status='pool' WHERE channel_id=? AND status_by='auto' "
                             "AND status IN ('entdeckt','probe','zurueckgestellt')", (cid,))
            elif score <= -0.6:
                conn.execute("UPDATE channels SET status='ausgeschlossen' WHERE channel_id=? AND status_by='auto'",
                             (cid,))
            elif score <= -0.3:
                # Zurückgestellt: Feed wird nicht mehr gelesen, Videos rutschen in der Bewertung nach hinten
                conn.execute("UPDATE channels SET status='zurueckgestellt' WHERE channel_id=? AND status_by='auto' "
                             "AND status IN ('entdeckt','probe','pool')", (cid,))

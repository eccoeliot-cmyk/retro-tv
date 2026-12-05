"""Neue Themen aus dem Sehverhalten: Was du abseits deiner Themen wiederholt gern schaust, wird ein eigenes Thema.

Grundlage sind nur Videos ohne erkanntes Thema, die du bis zum Ende oder überwiegend gesehen bzw. mit 👍 bewertet
hast. Ein neues Thema entsteht erst, wenn mindestens drei solche Videos von mindestens zwei Kanälen dazu passen
(sonst ist es eher ein Lieblingskanal) und kaum passende Videos abgelehnt wurden. Woher der Vorschlag kommt,
in dieser Reihenfolge:
  1. Themenkatalog (themenkatalog.json) – fertige Themen mit guten Stichwörtern und Suchbegriffen
  2. Entdeckungsfelder (entdeckungsfelder.json) – das Feld, über das die Videos gefunden wurden
  3. wiederkehrende Wörter in den Titeln
Mit KI bekommen 2. und 3. einen besseren Namen und mehr Stichwörter; ohne KI geht es über Regeln.

Höchstens ein neues Thema pro Tag. Es startet mit mäßigem Gewicht und lernt danach wie jedes andere.
Wer es ausschaltet, behält es ausgeschaltet – es wird nie neu angelegt (Themen werden nie gelöscht).
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import timedelta

from . import db, llm, themenkatalog
from .catalog import Interest, _keyword_pattern, load_interests, match_topics, reclassify_all, slugify
from .config import EXPLORE_FIELDS
from .profile import HALF_LIFE_DAYS, _collect_views, view_signal

GERN_AB = 0.8          # ein Video gilt als gern gesehen ab diesem (abklingenden) Signal: ≈ einmal zu Ende
MIN_VIDEOS = 3
MIN_KANAELE = 2
MIN_SUMME = 2.5         # ≈ drei zu Ende gesehene Videos (mit etwas Zerfall)
START_GEWICHT = 0.6
PAUSE_H = 24           # höchstens ein neues Thema pro Tag

_ALLGEMEIN = set("""
aber alle allem auch auf aus bei beim bis dann das dass dem den der des die dies diese diesem dieser doch dort durch ein
eine einem einen einer eines etwa euch für gegen hat hatte heute hier ihr ihre immer ist jetzt kann kein keine mehr
mit nach nicht noch nur oder ohne schon sein seine sich sie sind teil über und uns unter vom von vor war was weil wenn
werden wie wir wird wurde zum zur zwischen doku dokumentation dokumentarfilm reportage folge folgen ganze ganzer deutsch
video videos teil neue neuen neues erklärt erklaert geschichte welt leben menschen mensch warum wirklich wurden größte
größten besten beste einfach alles diesen jahre jahren jahr wieder richtig eigentlich zukunft wahrheit welche wieso
weshalb können müssen sollte könnte unsere unser deine meine einer erste ersten letzte letzten großen große kleine
kleinen the and with from that this what your about episode official full documentary part english
veränderten verändert veränderte expedition
""".split())


def _woerter(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zäöüß]{5,}", (text or "").lower()) if w not in _ALLGEMEIN}


def _feld_stichwoerter(feld: str) -> list[str]:
    return [w for w in re.findall(r"[a-zäöüß]{4,}", feld.lower()) if w not in _ALLGEMEIN]


def _gern_gesehen() -> tuple[dict[str, float], set[str]]:
    """(video_id → abklingendes Signal für gern Gesehenes, Menge der abgelehnten Videos)."""
    now = db.now()
    summe: dict[str, float] = defaultdict(float)
    for v in _collect_views():
        if v.umgeschaltet and not v.feedback:
            continue
        ts = db.parse_ts(v.ts) or now
        decay = 0.5 ** (max(0.0, (now - ts).total_seconds()) / 86400 / HALF_LIFE_DAYS)
        summe[v.video_id] += view_signal(v)[0] * decay
    gern = {vid: s for vid, s in summe.items() if s >= GERN_AB}
    abgelehnt = {vid for vid, s in summe.items() if s < 0}
    return gern, abgelehnt


def _kandidat(name: str, stichwoerter: list[str], videos: dict[str, dict], gern: dict[str, float],
              abgelehnt: set[str]) -> dict | None:
    """Prüft, ob genug gern gesehene (themenlose) Videos zu den Stichwörtern passen."""
    probe = Interest(id="_probe", label=name, keywords=stichwoerter, queries=[], base_weight=1.0, current=False,
                     active=True, patterns=[_keyword_pattern(k) for k in stichwoerter if k.strip()])
    treffer = [vid for vid, v in videos.items() if match_topics(v["title"], v["description"], [probe])]
    gut = [vid for vid in treffer if vid in gern]
    schlecht = [vid for vid in treffer if vid in abgelehnt]
    kanaele = {videos[vid]["channel_id"] for vid in gut}
    summe = sum(gern[vid] for vid in gut)
    if len(gut) < MIN_VIDEOS or len(kanaele) < MIN_KANAELE or summe < MIN_SUMME or len(schlecht) * 2 > len(gut):
        return None
    return {"gut": gut, "summe": summe}


def _mit_ki(vorschlag: str, titel: list[str]) -> dict | None:
    """Besserer Name, Stichwörter und Suchbegriffe – nur wenn die KI eingeschaltet ist."""
    if not llm.model():
        return None
    system = ("Du ordnest Videos eines persönlichen Fernsehsenders Themen zu. Die folgenden Videos hat der Zuschauer "
              "gern gesehen. Benenne das gemeinsame Thema knapp auf Deutsch (höchstens drei Wörter). Antworte nur mit "
              "JSON: {\"name\": \"...\", \"stichwoerter\": [5 bis 12 Wörter, die in passenden Titeln vorkommen, "
              "deutsch und englisch, klein geschrieben], \"suchbegriffe\": [3 deutsche YouTube-Suchen]}")
    user = f"Vorläufiger Name: {vorschlag}\nTitel:\n" + "\n".join(f"- {t}" for t in titel[:12])
    out = llm.chat_json(system, user, timeout=90) or {}
    name = str(out.get("name") or "").strip()[:40]
    kws = [str(k).strip().lower() for k in (out.get("stichwoerter") or []) if 3 <= len(str(k).strip()) <= 30][:12]
    qs = [str(q).strip() for q in (out.get("suchbegriffe") or []) if str(q).strip()][:4]
    if not name or not kws:
        return None
    # Stichwörter müssen wirklich zu den gesehenen Titeln passen, sonst bleibt es bei der Regel
    muster = [_keyword_pattern(k) for k in kws]
    if sum(1 for t in titel if any(m.search(t.lower()) for m in muster)) < MIN_VIDEOS:
        return None
    return {"label": name, "keywords": kws, "queries": qs}


def vorschlag() -> dict | None:
    """Das beste neue Thema (noch nicht angelegt) oder None."""
    gern, abgelehnt = _gern_gesehen()
    if len(gern) < MIN_VIDEOS:
        return None
    alle = load_interests(active_only=False)
    vorhanden = {it.id for it in alle}
    # Nur Videos, die zu keinem vorhandenen Thema passen – auch nicht zu einem ausgeschalteten
    videos = {}
    marks = list(gern) + list(abgelehnt)
    for k in range(0, len(marks), 500):
        teil = marks[k:k + 500]
        for r in db.rows(f"SELECT video_id, channel_id, title, description, source FROM videos "
                         f"WHERE video_id IN ({','.join('?' * len(teil))})", tuple(teil)):
            if not match_topics(r["title"], r["description"], alle):
                videos[r["video_id"]] = r
    if sum(1 for vid in videos if vid in gern) < MIN_VIDEOS:
        return None

    # 1) Themenkatalog
    for t in themenkatalog.laden().get("themen", []):
        if t["id"] in vorhanden:
            continue
        k = _kandidat(t["label"], t["keywords"], videos, gern, abgelehnt)
        if k:
            return {"id": t["id"], "label": t["label"], "keywords": t["keywords"], "queries": t.get("queries", []),
                    "related": t.get("related", []), "quelle": "katalog", **k}

    kandidaten = []
    # 2) Entdeckungsfelder: über welches Feld kamen die gern gesehenen Videos?
    try:
        felder = json.loads(EXPLORE_FIELDS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        felder = []
    for feld in felder:
        kws = _feld_stichwoerter(feld)
        aus_feld = [vid for vid, v in videos.items() if vid in gern and (v["source"] or "").endswith(":" + feld)]
        if not kws or len(aus_feld) < MIN_VIDEOS:
            continue
        # Stichwörter: Wörter des Feldes plus Wörter, die in den gern gesehenen Videos des Feldes mehrfach vorkommen
        zaehl = Counter(w for vid in aus_feld for w in _woerter(videos[vid]["title"]))
        kws = kws + [w for w, n in zaehl.most_common(6) if n >= 2 and w not in kws]
        k = _kandidat(" ".join(w.capitalize() for w in _feld_stichwoerter(feld)), kws, videos, gern, abgelehnt)
        if k:
            kandidaten.append((k["summe"], {"label": " ".join(w.capitalize() for w in _feld_stichwoerter(feld)),
                                            "keywords": kws, "queries": [feld], "quelle": "feld", **k}))
    # 3) Wiederkehrende Wörter
    if not kandidaten:
        zaehl = Counter()
        for vid, v in videos.items():
            if vid in gern:
                zaehl.update(_woerter(v["title"]))
        for wort, n in zaehl.most_common(10):
            if n < MIN_VIDEOS:
                break
            k = _kandidat(wort.capitalize(), [wort], videos, gern, abgelehnt)
            if k:
                kandidaten.append((k["summe"], {"label": wort.capitalize(), "keywords": [wort],
                                                "queries": [f"{wort.capitalize()} Dokumentation", wort.capitalize()],
                                                "quelle": "woerter", **k}))
                break
    if not kandidaten:
        return None
    _, v = max(kandidaten, key=lambda x: x[0])
    ki = _mit_ki(v["label"], [videos[vid]["title"] for vid in v["gut"]])
    if ki:
        v.update(label=ki["label"], keywords=sorted(set(v["keywords"]) | set(ki["keywords"])),
                 queries=ki["queries"] or v["queries"])
    v["id"] = slugify(v["label"])
    if v["id"] in vorhanden:
        return None
    v.setdefault("related", [])
    return v


def pruefen() -> dict | None:
    """Legt höchstens ein neues Thema an (nicht öfter als einmal pro Tag). Gibt es zurück oder None."""
    letzte = db.one("SELECT MAX(created_at) AS t FROM interests WHERE herkunft='auto'")
    zuletzt = db.parse_ts(letzte["t"]) if letzte else None
    if zuletzt and db.now() - zuletzt < timedelta(hours=PAUSE_H):
        return None
    v = vorschlag()
    if not v:
        return None
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO interests (id, label, keywords, queries, related, base_weight, current, active, "
            "created_at, herkunft) VALUES (?,?,?,?,?,?,0,1,?, 'auto')",
            (v["id"], v["label"], json.dumps(v["keywords"], ensure_ascii=False),
             json.dumps(v["queries"], ensure_ascii=False), json.dumps(v["related"], ensure_ascii=False),
             START_GEWICHT, db.now_iso()))
        if not cur.rowcount:
            return None
    reclassify_all()
    print(f"Neues Thema aus deinem Sehverhalten: {v['label']} ({len(v['gut'])} gern gesehene Videos, "
          f"Quelle {v['quelle']})")
    return v

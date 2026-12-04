"""Regie in freiem Text: „Heute keine Politik mehr“, „Mehr Dokus“, „Nur noch kurze Sachen“ …

Häufige Formulierungen versteht der Sender über Regeln. Was die Regeln nicht verstehen, übersetzt –
falls vorhanden – das Sprachmodell in dieselben strukturierten Anweisungen. Die Anweisungen werden
geprüft (bekannte Themen, Kanäle, Formate, Dauer) und erst dann angewendet.

Ebenen (siehe KONZEPT.md):
  B Programmänderung  – bis Sendeschluss oder für N Stunden (Regieanweisungen, einzeln aufhebbar)
  C Interessenänderung – dauerhaft (Grundgewicht eines Interesses, neues Interesse)
"""

from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from datetime import timedelta

from . import db, llm, schedule
from .catalog import load_interests, reclassify_all, slugify

FORMATS = {"doku": "Dokus", "reportage": "Reportagen", "kurzbeitrag": "Kurzbeiträge", "nachricht": "Nachrichten"}
KINDS = ("block_topic", "block_channel", "block_format", "boost_topic", "dampen_topic", "prefer_format",
         "max_length", "interest_up", "interest_down", "interest_new")
_NUM = {"ein": 1, "eine": 1, "einer": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "halbe": 0.5}
_FILLER = {"mehr", "heute", "bitte", "für", "die", "das", "der", "dem", "den", "des", "von", "vom", "zu", "zum", "zur",
           "über", "noch", "nur", "sachen", "videos", "video", "themen", "thema", "zeug", "beiträge", "sendungen",
           "abend", "heute", "jetzt", "erstmal", "mal", "gerade", "was", "etwas", "irgendwas", "über", "mit", "im",
           "in", "an", "auf", "und", "oder", "kram", "inhalte", "stunden", "stunde", "nächsten", "nächste", "lang",
           "mich", "ich", "mir", "gern", "gerne", "lieber", "wieder", "ganz", "so", "viel", "viele", "zeig", "will",
           "möchte", "hätte", "lust", "ein", "eine", "einen", "einer", "kein", "keine", "keinen", "nichts", "genug",
           "schluss", "weniger", "ohne", "nicht", "interessiere", "interessiert", "zunehmend", "neuerdings", "sehr",
           "auch", "bis", "uhr", "sendeschluss", "alles", "alle", "es", "da", "dazu", "davon", "darüber", "denn"}


# --------------------------------------------------------------------------- Auflösen

def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[\wäöüß-]+", text.lower()) if w not in _FILLER and len(w) >= 2]


# Umgangssprache → Interesse (nur wenn es das Interesse gibt)
_SYNONYMS = {"lustig": "comedy", "witzig": "comedy", "humor": "comedy", "lachen": "comedy",
             "krimi": "true_crime", "verbrechen": "true_crime", "polizei": "bodycam", "games": "games_retro",
             "spiele": "games_retro", "zocken": "games_retro", "römer": "antike", "weltraum": "wissenschaft",
             "musik": "musik_talente", "amerika": "us_politik"}


def _resolve_topics(phrase: str) -> list[str]:
    hits = []
    p = phrase.lower()
    known = {it.id for it in load_interests(active_only=False)}
    for word, iid in _SYNONYMS.items():
        if word in p and iid in known and iid not in hits:
            hits.append(iid)
    words = _words(phrase)
    for it in load_interests(active_only=False):
        label_words = [w for w in re.findall(r"\w+", it.label.lower()) if len(w) >= 4]
        if any(pt.search(p) for pt in it.patterns) or \
                any(lw.startswith(w) or w.startswith(lw) for w in words if len(w) >= 4 for lw in label_words):
            if it.id not in hits:
                hits.append(it.id)
    return hits


def _resolve_channel(phrase: str) -> tuple[str, str] | None:
    p = " " + " ".join(re.findall(r"\w+", phrase.lower())) + " "
    best = None
    for c in db.rows("SELECT channel_id, title FROM channels WHERE title IS NOT NULL"):
        t = " ".join(re.findall(r"\w+", (c["title"] or "").lower()))
        if len(t) >= 3 and f" {t} " in p and (best is None or len(t) > len(best[1])):
            best = (c["channel_id"], c["title"])
    if best:
        return best
    # Teilname („Terra X“ → „Terra X History“): kürzester Kanalname, der die Wortfolge enthält
    core = " ".join(w for w in re.findall(r"\w+", phrase.lower()) if w not in _FILLER)
    if len(core) >= 3:
        for c in db.rows("SELECT channel_id, title FROM channels WHERE title IS NOT NULL ORDER BY length(title)"):
            if f" {core} " in " " + " ".join(re.findall(r"\w+", c["title"].lower())) + " ":
                return c["channel_id"], c["title"]
    return None


def _resolve_formats(phrase: str) -> list[str]:
    p = phrase.lower()
    out = []
    if re.search(r"doku", p):
        out.append("doku")
    if re.search(r"reportage", p):
        out.append("reportage")
    if re.search(r"nachrichten|news\b", p):
        out.append("nachricht")
    return out


def _hours(text: str) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?|eine?r?|zwei|drei|vier|fünf|sechs|halbe)\s+stunden?", text.lower())
    if not m:
        return None
    raw = m.group(1).replace(",", ".")
    try:
        return min(48.0, float(raw))
    except ValueError:
        return _NUM.get(raw, 1)


# --------------------------------------------------------------------------- Regeln

def _by_rules(text: str) -> tuple[list[dict], bool]:
    """→ (Anweisungen, vollständig verstanden?)"""
    t = text.strip().lower()
    hours = _hours(t)
    acts: list[dict] = []

    # Ebene C: „Ich interessiere mich (nicht mehr / zunehmend) für …“
    m = re.search(r"(?:interessiere mich|interessiert mich|interesse an|interesse für|fasziniert mich)\s*(.*)", t)
    if m:
        rest = m.group(1)
        negative = bool(re.search(r"nicht mehr|kein|weniger", t))
        phrase = re.sub(r"^(?:nicht mehr|zunehmend|neuerdings|immer mehr|sehr|mehr|auch)\s+", "", rest)
        phrase = re.sub(r"^(?:für|an)\s+", "", phrase).strip(" .!")
        topics = _resolve_topics(phrase)
        if topics:
            acts += [{"kind": "interest_down" if negative else "interest_up", "target": t_} for t_ in topics]
        elif not negative and _words(phrase):
            acts.append({"kind": "interest_new", "target": phrase, "keywords": _words(phrase)})
        return acts, bool(acts)

    # Länge
    if re.search(r"\b(nur (noch )?kurze|kürzer|kurze sachen|kurze beiträge|nichts langes|nichts zu langes)", t):
        acts.append({"kind": "max_length", "target": "15", "hours": hours})
    elif re.search(r"\b(lange dokus|was langes|etwas langes|ausführlich)", t):
        acts.append({"kind": "prefer_format", "target": "doku", "hours": hours})

    neg = re.search(r"\b(?:keine?n?|kein|nichts mehr|nichts|genug|schluss mit|ohne|nicht mehr|weniger)\b\s*(.*)", t)
    pos = re.search(r"\b(?:(?<!nichts )(?<!nicht )(?<!keine )mehr|lieber|zeig mir|ich will|ich möchte|"
                    r"ich hätte gern|lust auf|gerne?|mach mal|spiel mal|bring mal)\b\s*(.*)", t)
    understood = bool(acts)
    for match, negative in ((neg, True), (pos, False)):
        if not match:
            continue
        phrase = match.group(1)
        if negative and pos and pos.start() > match.start():
            phrase = t[match.start():pos.start()]
        if not negative and neg and neg.start() > match.start():
            phrase = t[match.start():neg.start()]
        dampen = negative and t[match.start():].startswith("weniger")
        found = False
        for f in _resolve_formats(phrase):
            acts.append({"kind": "block_format" if negative else "prefer_format", "target": f, "hours": hours})
            found = True
        for tp in _resolve_topics(phrase):
            acts.append({"kind": ("dampen_topic" if dampen else "block_topic") if negative else "boost_topic",
                         "target": tp, "hours": hours})
            found = True
        if negative and not found:
            ch = _resolve_channel(phrase)
            if ch:
                acts.append({"kind": "block_channel", "target": ch[0], "hours": hours})
                found = True
        if not negative and not found:
            ch = _resolve_channel(phrase)
            if ch:
                acts.append({"kind": "boost_channel", "target": ch[0], "hours": hours})
                found = True
        understood = understood or found
    return acts, understood and bool(acts)


# --------------------------------------------------------------------------- Modell

def _by_model(text: str) -> list[dict]:
    interests = load_interests(active_only=False)
    topics = "\n".join(f"- {it.id}: {it.label}" for it in interests)
    system = (
        "Du übersetzt Wünsche an einen persönlichen Fernsehsender in strukturierte Regieanweisungen. "
        "Antworte nur mit JSON der Form {\"actions\": [...]}. Jede Aktion: {\"kind\": ..., \"target\": ..., "
        "\"hours\": Zahl oder null, \"keywords\": [...] nur bei interest_new}.\n"
        "kind ist eines von: block_topic, boost_topic, dampen_topic (Thema heute nicht / mehr / weniger), "
        "block_channel, boost_channel (target = Kanalname), block_format, prefer_format "
        "(target = doku|reportage|kurzbeitrag|nachricht), max_length (target = Minuten), "
        "interest_up, interest_down (dauerhaftes Interesse an einem bekannten Thema), "
        "interest_new (dauerhaftes neues Interesse: target = kurze Bezeichnung, keywords = 4-8 deutsche "
        "und englische Suchwörter).\n"
        "hours = Gültigkeit in Stunden, null = bis Sendeschluss (4 Uhr). "
        "Themen-target muss eine dieser IDs sein:\n" + topics +
        "\nWenn nichts passt, gib {\"actions\": []} zurück. Erfinde keine Themen-IDs.")
    out = llm.chat_json(system, text)
    if not out or not isinstance(out.get("actions"), list):
        return []
    return out["actions"]


# --------------------------------------------------------------------------- Prüfen und anwenden

def _validate(actions: list) -> list[dict]:
    ids = {it.id for it in load_interests(active_only=False)}
    ok = []
    for a in actions[:6]:
        if not isinstance(a, dict) or a.get("kind") not in KINDS + ("boost_channel",):
            continue
        kind, target = a["kind"], str(a.get("target") or "").strip()
        hours = a.get("hours")
        try:
            hours = min(48.0, max(0.25, float(hours))) if hours not in (None, "", "null") else None
        except (TypeError, ValueError):
            hours = None
        if kind in ("block_topic", "boost_topic", "dampen_topic", "interest_up", "interest_down"):
            if target not in ids:
                resolved = _resolve_topics(target)
                if not resolved:
                    continue
                target = resolved[0]
        elif kind in ("block_channel", "boost_channel"):
            if not re.fullmatch(r"UC[\w-]{22}", target):
                ch = _resolve_channel(target)
                if not ch:
                    continue
                target = ch[0]
        elif kind in ("block_format", "prefer_format"):
            if target not in FORMATS:
                continue
        elif kind == "max_length":
            try:
                target = str(int(max(3, min(120, float(target)))))
            except ValueError:
                continue
        elif kind == "interest_new":
            kws = [str(k).strip().lower() for k in (a.get("keywords") or []) if str(k).strip()][:10]
            if not target or not kws:
                continue
            a["keywords"] = kws
        ok.append({**a, "kind": kind, "target": target, "hours": hours})
    return ok


# --------------------------------------------------------------------------- Eingebauter Ersatz (ohne Modell)
# Hilft, wenn weder Regeln noch ein Modell den Wunsch verstehen: unscharfer Wortabgleich gegen die Stichwörter der
# Interessen (auch mit Tippfehlern) und – für Wörter, die nirgends stehen – ein Blick ins Archiv: Welche Themen haben
# die Videos, in deren Titel das Wort vorkommt? Versteht keine Satzlogik, nur „worum“ und „mehr/weniger/keins“.

_ERSATZ_NEIN = re.compile(r"\b(nicht|kein\w*|nichts|genug|nerv\w*|langweil\w*|ätzend|hasse|verschon\w*|weg mit|"
                          r"satt|reicht|bloß nicht|bitte nicht|schluss)\b")
_ERSATZ_WENIGER = re.compile(r"\b(weniger|seltener|nicht so viel\w*|nicht ganz so viel\w*)\b")
ERSATZ_AEHNLICH = 0.82          # Tippfehler-Toleranz (difflib-Ähnlichkeit)
ERSATZ_ARCHIV_MIN = 3           # so viele Videos müssen das Wort im Titel haben
ERSATZ_ARCHIV_ANTEIL = 0.5      # … und so viele davon dasselbe Thema


def _wort_passt(w: str, kw: str) -> bool:
    if w == kw or (min(len(w), len(kw)) >= 5 and (w.startswith(kw) or kw.startswith(w))):   # Wortstamm: Schlagzeug-er
        return True
    return len(w) >= 5 and difflib.SequenceMatcher(None, w, kw).ratio() >= ERSATZ_AEHNLICH


def _ersatz_themen(woerter: list[str]) -> list[str]:
    treffer: list[str] = []
    interessen = load_interests(active_only=False)
    offen = []
    for w in woerter:
        gefunden = False
        for it in interessen:
            kws = [k.lower() for k in it.keywords] + [x for x in re.findall(r"\w+", it.label.lower()) if len(x) >= 4]
            if any(_wort_passt(w, kw) for kw in kws if " " not in kw) or \
                    any(w in kw.split() for kw in kws if " " in kw):
                gefunden = True
                if it.id not in treffer:
                    treffer.append(it.id)
        if not gefunden and len(w) >= 4:
            offen.append(w)
    # Archiv: Themen der Videos, deren Titel das Wort enthält
    for w in offen:
        rows = db.rows("SELECT topics FROM videos WHERE topics IS NOT NULL AND topics != '[]' AND lower(title) LIKE ? LIMIT 300",
                       (f"%{w}%",))
        if len(rows) < ERSATZ_ARCHIV_MIN:
            continue
        zaehler = Counter(t for r in rows for t in set(json.loads(r["topics"] or "[]")))
        if zaehler:
            thema, n = zaehler.most_common(1)[0]
            if n / len(rows) >= ERSATZ_ARCHIV_ANTEIL and thema not in treffer:
                treffer.append(thema)
    return treffer


def _by_ersatz(text: str) -> list[dict]:
    t = text.strip().lower()
    hours = _hours(t)
    woerter = [w for w in _words(t) if len(w) >= 3 and not _ERSATZ_NEIN.fullmatch(w)]
    themen = _ersatz_themen(woerter)
    if not themen:
        ch = _resolve_channel(t)
        if ch:
            return [{"kind": "block_channel" if _ERSATZ_NEIN.search(t) else "boost_channel", "target": ch[0], "hours": hours}]
        return []
    kind = "dampen_topic" if _ERSATZ_WENIGER.search(t) else "block_topic" if _ERSATZ_NEIN.search(t) else "boost_topic"
    return [{"kind": kind, "target": tp, "hours": hours} for tp in themen[:3]]


def interpret(text: str) -> dict:
    text = (text or "").strip()[:300]
    if not text:
        return {"actions": [], "source": None}
    acts, complete = _by_rules(text)
    acts = _validate(acts)
    source = "Regeln"
    if not complete or not acts:
        model_acts = _validate(_by_model(text))
        if model_acts:
            acts, source = model_acts, f"Modell ({llm.model()}{', Mini-KI' if llm.status().get('mini') else ''})"
        elif not acts:
            acts, source = _validate(_by_ersatz(text)), "Ersatz (Wortabgleich ohne Modell)"
    return {"actions": acts, "source": source if acts else None}


def _labels() -> dict[str, str]:
    return {it.id: it.label for it in load_interests(active_only=False)}


def describe(a: dict) -> str:
    labels = _labels()
    k, t = a["kind"], a["target"]
    ch = lambda: (db.one("SELECT title FROM channels WHERE channel_id=?", (t,)) or {}).get("title", t)  # noqa: E731
    return {
        "block_topic": lambda: f"Keine {labels.get(t, t)}",
        "boost_topic": lambda: f"Mehr {labels.get(t, t)}",
        "dampen_topic": lambda: f"Weniger {labels.get(t, t)}",
        "block_channel": lambda: f"Nichts von {ch()}",
        "boost_channel": lambda: f"Mehr von {ch()}",
        "block_format": lambda: f"Keine {FORMATS[t]}",
        "prefer_format": lambda: f"Bevorzugt {FORMATS[t]}",
        "max_length": lambda: f"Nur Beiträge bis {t} Min.",
        "interest_up": lambda: f"Dauerhaft mehr Interesse an {labels.get(t, t)}",
        "interest_down": lambda: f"Dauerhaft weniger Interesse an {labels.get(t, t)}",
        "interest_new": lambda: f"Neues Interesse: {t}",
    }[k]()


def apply(actions: list[dict]) -> list[str]:
    now = db.now()
    done = []
    for a in actions:
        label = describe(a)
        if a["kind"].startswith("interest_"):
            _apply_interest(a)
            done.append(label)
            continue
        until = now + timedelta(hours=a["hours"]) if a.get("hours") else schedule.sendeschluss(now)
        with db.tx() as conn:
            # gleiche Anweisung ersetzt die alte (keine Dubletten in der Regie-Liste)
            conn.execute("UPDATE directives SET active=0 WHERE active=1 AND kind=? AND target=?", (a["kind"], a["target"]))
            if a["kind"] == "max_length":
                conn.execute("UPDATE directives SET active=0 WHERE active=1 AND kind='max_length'")
            conn.execute("INSERT INTO directives (ts, kind, target, label, until) VALUES (?,?,?,?,?)",
                         (db.now_iso(), a["kind"], a["target"], label, until.isoformat(timespec="seconds")))
        done.append(label + (f" ({a['hours']:g} Std.)" if a.get("hours") else " (bis Sendeschluss)"))
    return done


def _apply_interest(a: dict) -> None:
    with db.tx() as conn:
        if a["kind"] in ("interest_up", "interest_down"):
            delta = 0.3 if a["kind"] == "interest_up" else -0.3
            conn.execute("UPDATE interests SET base_weight=MIN(3.0, MAX(0.1, base_weight + ?)), active=1 WHERE id=?",
                         (delta, a["target"]))
            return
        label = a["target"][:60].strip().capitalize()
        iid = slugify(label)
        if conn.execute("SELECT 1 FROM interests WHERE id=?", (iid,)).fetchone():
            conn.execute("UPDATE interests SET base_weight=MIN(3.0, base_weight + 0.3), active=1 WHERE id=?", (iid,))
            return
        conn.execute("INSERT INTO interests (id, label, keywords, queries, related, base_weight, current, active, created_at) "
                     "VALUES (?,?,?,?, '[]', 1.0, 0, 1, ?)",
                     (iid, label, json.dumps(a["keywords"], ensure_ascii=False),
                      json.dumps([label, label + " Doku"], ensure_ascii=False), db.now_iso()))
    reclassify_all()

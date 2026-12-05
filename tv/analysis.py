"""Inhaltsanalyse und Ansagen.

- Ohne Modell: Reißerisch-Schätzung des Titels über Regeln (Großbuchstaben, Ausrufezeichen, Signalwörter).
- Mit Modell (Qwen über Ollama): Themen, Machart, reißerisch, Tiefe, Ein-Satz-Zusammenfassung – im Hintergrund,
  zuerst für geplante Sendungen, dann für neue Videos. Gespeichert getrennt von den Metadaten
  (Tabelle video_analysis, mit Modellname und Konfidenz).
- Ansagen: kurzer Ansagetext für die nächste Sendung (Modell), sonst eine Vorlage.
"""

from __future__ import annotations

import json
import re
import threading
import time
import traceback

from . import db, llm
from .catalog import load_interests
from .config import load_config

MACHARTEN = ("langdoku", "reportage", "analyse", "interview", "erklaerstueck", "nachricht", "kommentar",
             "unterhaltung", "aufzeichnung")
_ACRONYMS = {"NATO", "USA", "ARTE", "DDR", "UDSSR", "EU", "UNO", "NASA", "ESA", "ARD", "ZDF", "WDR", "NDR", "BR",
             "MDR", "SWR", "ORF", "SRF", "DW", "ISMO", "CIA", "FBI", "KGB", "SPD", "CDU", "AFD", "FDP", "GTA", "HD",
             "WELT", "RTL", "NTV", "BBC", "CNN", "SS", "RAF", "IS", "UN", "UK", "KI", "AI", "WSMDS", "NFKRZ", "ABK"}
_SIGNAL = re.compile(r"schock|krass|unfassbar|eskaliert|verzweifelt|wahnsinn|keiner glaubt|niemand hat|"
                     r"das ende|panik|explodiert|vernichtet|zerstört|demütig|bricht zusammen|droht|enthüllt|"
                     r"exposing|insane|crazy|you won.t believe|destroys|finally|worst|nightmare", re.I)
_EMOJI = re.compile("[\U0001F6A8⚡\U0001F631\U0001F525\U0001F92F\U0001F480‼❗]")


def clickbait_heuristic(title: str) -> float:
    t = title or ""
    caps = [w for w in re.findall(r"[A-Za-zÄÖÜäöüß]{4,}", t) if w.isupper() and w not in _ACRONYMS]
    score = min(0.6, 0.2 * len(caps))
    score += min(0.3, 0.15 * t.count("!"))
    score += 0.2 if _EMOJI.search(t) else 0
    score += min(0.4, 0.2 * len(_SIGNAL.findall(t)))
    return round(min(1.0, score), 2)


def get(video_ids: list[str]) -> dict[str, dict]:
    if not video_ids:
        return {}
    out = {}
    for k in range(0, len(video_ids), 500):
        chunk = video_ids[k:k + 500]
        q = ",".join("?" * len(chunk))
        for r in db.rows(f"SELECT * FROM video_analysis WHERE video_id IN ({q})", tuple(chunk)):
            r["topics"] = json.loads(r["topics"] or "[]")
            out[r["video_id"]] = r
    return out


# --------------------------------------------------------------------------- Modell

def analyze_with_model(v: dict) -> dict | None:
    interests = load_interests(active_only=False)
    topics = "\n".join(f"- {it.id}: {it.label}" for it in interests)
    system = (
        "Du bist Analyst für einen persönlichen Fernsehsender. Du bewertest YouTube-Videos nur anhand von Titel, "
        "Kanal und Beschreibung. Antworte nur mit JSON: {\"themen\": [IDs aus der Liste, höchstens 3, leer wenn "
        "keins passt], \"machart\": eines von " + ", ".join(MACHARTEN) + ", \"reisserisch\": 0 bis 1 (Clickbait, "
        "Übertreibung, Empörung), \"tiefe\": 0 bis 1 (0 = oberflächlich, 1 = fundiert und ausführlich), "
        "\"zusammenfassung\": ein sachlicher deutscher Satz, worum es geht, \"sicherheit\": 0 bis 1}.\n"
        "Themen-IDs:\n" + topics)
    user = (f"Titel: {v['title']}\nKanal: {v['channel_title']}\nLänge: {int((v['duration_s'] or 0) / 60)} Minuten\n"
            f"Beschreibung: {(v['description'] or '')[:1200]}")
    out = llm.chat_json(system, user)
    if not out:
        return None
    ids = {it.id for it in interests}

    def num(key, default=0.5):
        try:
            return max(0.0, min(1.0, float(out.get(key, default))))
        except (TypeError, ValueError):
            return default
    return {
        "topics": [t for t in (out.get("themen") or []) if t in ids][:3],
        "machart": out.get("machart") if out.get("machart") in MACHARTEN else None,
        "clickbait": num("reisserisch"), "depth": num("tiefe"),
        "summary": str(out.get("zusammenfassung") or "")[:300], "confidence": num("sicherheit", 0.6),
    }


def store(video_id: str, a: dict, model: str) -> None:
    with db.tx() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO video_analysis (video_id, model, created_at, topics, machart, clickbait, depth,
                   summary, confidence) VALUES (?,?,?,?,?,?,?,?,?)""",
            (video_id, model, db.now_iso(), json.dumps(a["topics"]), a["machart"], a["clickbait"], a["depth"],
             a["summary"], a["confidence"]))


def make_ansage(item: dict, summary: str | None) -> str | None:
    system = ("Du sprichst die Ansagen eines persönlichen Fernsehsenders. Schreibe eine kurze, sachliche, freundliche "
              "Ansage auf Deutsch für die nächste Sendung, höchstens 25 Wörter, ohne Übertreibung und ohne den "
              "Titel wörtlich zu wiederholen. Antworte nur mit JSON: {\"ansage\": \"...\"}")
    user = (f"Titel: {item['title']}\nKanal: {item['channel_title']}\nLänge: {int((item['duration_s'] or 0) / 60)} "
            f"Minuten\nWarum im Programm: {item.get('reason') or ''}\nWorum es geht: {summary or '(unbekannt)'}")
    out = llm.chat_json(system, user, timeout=60)
    text = str((out or {}).get("ansage") or "").strip()
    return text[:240] or None


_KLAMMER_ECKIG = re.compile(r"\s*[\[【][^\]】]*[\]】]")
_KLAMMER_TECHNIK = re.compile(
    r"\s*\((?=[^)]*(?:official|offiziell|video|audio|lyric|visuali[sz]er|4k|8k|uhd|\bhd\b|1080|720|remaster|full|"
    r"explicit|clean|m/v|\bmv\b))[^)]*\)", re.I)
_HASHTAG = re.compile(r"\s*#[\w-]+")
_SYMBOLE = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]")


def titel_kurz(titel: str | None) -> str:
    """Titel so, wie eine Ansagerin ihn sagen würde: ohne [4K]-Zusätze, (Official Video), Hashtags, Emojis und
    angehängten Kanal-/Reihennamen hinter „|“. Bleibt nichts übrig, kommt der Originaltitel zurück."""
    t = str(titel or "")
    s = _SYMBOLE.sub("", _HASHTAG.sub("", _KLAMMER_TECHNIK.sub("", _KLAMMER_ECKIG.sub("", t))))
    teile = [x.strip() for x in s.split("|")]
    if len(teile) > 1 and len(teile[0]) >= 8:
        s = teile[0]
    s = re.sub(r"\s{2,}", " ", s).strip(" -–—|:·,/")
    return s or t.strip()


def template_ansage(item: dict) -> str:
    """Ansage ohne KI: nur der bereinigte Titel (das Banner davor heißt ohnehin „Gleich“)."""
    return titel_kurz(item.get("title"))


# --------------------------------------------------------------------------- Hintergrund

class Analyst:
    """Arbeitet im Hintergrund, solange ein Modell verfügbar ist. Ohne Modell schläft er nur."""

    def __init__(self) -> None:
        self.state = {"done_today": 0, "last": None, "error": None}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="analyst", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                worked = self.step()
            except Exception as e:  # Hintergrundthread darf nicht sterben
                self.state["error"] = f"{type(e).__name__}: {e}"
                traceback.print_exc()
                worked = False
            time.sleep(2 if worked else 30)

    def step(self) -> bool:
        if not load_config().get("llm_background"):
            return False                     # Modell wird geteilt: nur auf Abruf (Regie), keine Dauerlast
        m = llm.model()
        if not m or llm.cpu_ersatz():        # CPU-Ersatz: nur auf Abruf (Regie), keine Dauerlast auf dem Prozessor
            return False
        # 1) Ansage für die nächste geplante Sendung
        nxt = db.one("""SELECT s.id, s.reason, v.video_id, v.title, v.channel_title, v.duration_s
                        FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                        WHERE s.status='geplant' AND s.ansage IS NULL ORDER BY s.id LIMIT 1""")
        if nxt:
            summary = (get([nxt["video_id"]]).get(nxt["video_id"]) or {}).get("summary")
            text = make_ansage(nxt, summary)
            with db.tx() as conn:
                conn.execute("UPDATE program_schedule SET ansage=? WHERE id=?", (text or "", nxt["id"]))
            return True
        # 2) Analyse: zuerst Geplantes, dann neueste Videos
        v = db.one("""SELECT v.* FROM videos v LEFT JOIN video_analysis a ON a.video_id=v.video_id
                      WHERE a.video_id IS NULL AND v.status='geeignet'
                      ORDER BY CASE WHEN v.video_id IN (SELECT video_id FROM program_schedule
                                                        WHERE status IN ('laeuft','geplant')) THEN 0 ELSE 1 END,
                               v.first_seen DESC LIMIT 1""")
        if not v:
            return False
        a = analyze_with_model(v)
        if a is None:
            return False
        store(v["video_id"], a, m)
        self.state["done_today"] += 1
        self.state["last"] = v["title"][:80]
        return True


analyst = Analyst()

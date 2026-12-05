"""Probe: KI am Regal – ein paar Sätze zum Film (keine Inhaltsangabe, ein Blickwinkel), gemerkt, ohne Links.
Ohne Netz und ohne echtes Modell (llm.chat_json wird ersetzt), ohne Datenbank (db.one wird ersetzt).

Start:  python proben/t_videothek_ki.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tv import db, llm, videothek  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


FILM = {"titel": "Probefilm", "jahr": 1984, "genre": "Krimi", "fsk": 12, "regie": "Erika Probe", "darsteller": "A, B",
        "rollen": None, "imdb_note": 6.8, "dauer_s": 5400, "yt_titel": "Probefilm (1984) ganzer Film",
        "description": "Ein Krimi. Mehr unter https://example.com/werbung"}
ANFRAGEN: list[tuple[str, dict]] = []
ANTWORT = {"r": {"text": "Der Film lief 1984 im Kino. Mehr hier: https://example.com/x"}}
db.one = lambda sql, args=(): dict(FILM) if args and args[0] == "probe1" else None
llm.chat_json = lambda system, user, timeout=0: (ANFRAGEN.append((system, json.loads(user))), ANTWORT["r"])[1]

t = videothek.ki_text("probe1")
pruefe("Text kommt zurück", t and t.startswith("Der Film lief 1984"))
pruefe("Links werden entfernt", t and "http" not in t)
system, angaben = ANFRAGEN[0]
pruefe("Anweisung: keine Inhaltsangabe, nichts erfinden", "Keine Inhaltsangabe" in system and "erfinde keine" in system)
pruefe("Blickwinkel vorgegeben (Zeit, Schauspieler, Regie, Kino, Fernsehen …)", angaben.get("blickwinkel") in videothek.KI_BLICKWINKEL)
pruefe("Angaben zum Film dabei, Link aus der Beschreibung entfernt",
       angaben["titel"] == "Probefilm" and angaben["laenge_min"] == 90 and "http" not in angaben["beschreibung_des_uploads"])
videothek.ki_text("probe1")
pruefe("zweites Mal aus dem Speicher (keine neue Anfrage)", len(ANFRAGEN) == 1)
pruefe("unbekannter Film → nichts", videothek.ki_text("gibtsnicht") is None)
ANTWORT["r"] = None
videothek._KI_TEXTE.clear()
pruefe("Modell antwortet nicht → nichts (Fenster zeigt Hinweis)", videothek.ki_text("probe1") is None)
ANTWORT["r"] = {"text": "   "}
pruefe("leere Antwort → nichts", videothek.ki_text("probe1") is None)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

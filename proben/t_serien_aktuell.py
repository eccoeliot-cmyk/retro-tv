"""Probe Seriensender „aktuell zuerst“: Beginnt der Sender eine neue Serie, nimmt er eine jüngere (Jahrzehnt aus der
Wikipedia) vor einer älteren. Andere Sender bleiben bei „viele Folgen zuerst“.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen.
Start:  python proben/t_serien_aktuell.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, serien  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def serie(name, jahrzehnt, folgen):
    return {"schluessel": serien.schluessel(name), "name": name, "jahrzehnt": jahrzehnt, "kategorien": {"Krimi"},
            "sender": set(), "themen": Counter(), "formate": Counter({"serie": folgen}), "kanaele": {"K"},
            "folgen": [{"video_id": f"{name[:3]}{i}", "staffel": 1, "folge": i, "dauer_s": 2700, "bild": None,
                        "kanal": "K"} for i in range(1, folgen + 1)]}


ALLE = [serie("Alt Eins", 1960, 40), serie("Alt Zwei", 1970, 30), serie("Alt Drei", 1980, 25),
        serie("Neu Eins", 2010, 6), serie("Neu Zwei", 2010, 5), serie("Neu Drei", 2000, 4)]
serien.alle = lambda: {s["schluessel"]: s for s in ALLE}

tmp = Path(tempfile.mkdtemp(prefix="tv_probe_serien_aktuell_"))
try:
    db.db_path = lambda: tmp / "s.db"
    db._initialized = False
    db.init()
    aktuell = {"id": "serien#0", "serie": {"parallel": 4, "aktuell_zuerst": True}}
    sonst = {"id": "haupt", "serie": {"zeit": "18:00"}}
    namen_a = {serien.naechste_folge(aktuell)["name"] for _ in range(30)}
    namen_s = {serien.naechste_folge(sonst)["name"] for _ in range(30)}
    pruefe(f"Seriensender nimmt jüngere Serien ({sorted(namen_a)})", namen_a <= {"Neu Eins", "Neu Zwei", "Neu Drei"})
    pruefe(f"andere Sender: viele Folgen zuerst ({sorted(namen_s)})", namen_s <= {"Alt Eins", "Alt Zwei", "Alt Drei"})
    ALLE.append(serie("Ohne Wiki", None, 50))
    namen_u = {serien.naechste_folge(aktuell)["name"] for _ in range(30)}
    pruefe("unbekanntes Jahrzehnt zählt nicht als neu", "Ohne Wiki" not in namen_u)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

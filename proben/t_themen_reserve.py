"""Probe Nachschub für Themensender: Die Themen-Reserve gehört den Themensendern allein – auch wenn Videothek-
und Seriensuchen das Suchbudget des Tages schon aufgebraucht haben, sucht ein leerer Sender (z. B. Musikclips)
weiter, und zwar öfter als ein nur knapper. Die harte Tagesgrenze des Kontingents gilt immer.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen (Suche nachgebildet).
Start:  python proben/t_themen_reserve.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, fetcher, youtube  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


VERBRAUCH = {"search": 5500, None: 7000}
youtube.quota_used = lambda endpoint=None: VERBRAUCH[endpoint]
fetcher.load_config = lambda: {"daily_search_budget": 3000}
gesucht: list[str] = []


def suche(self, path, plan):
    gesucht.append(plan["query"])
    with db.tx() as c:
        c.execute("INSERT INTO search_runs (ts, path, interest_id, query, results, new_videos, units) "
                  "VALUES (?,?,?,?,0,0,101)", (db.now_iso(), path, plan["interest_id"], plan["query"]))


fetcher.Fetcher._run_search = suche
f = fetcher.Fetcher()

tmp = Path(tempfile.mkdtemp(prefix="tv_probe_themen_"))
try:
    db.db_path = lambda: tmp / "t.db"
    db._initialized = False
    db.init()

    def knapp(bestand):
        def k(self=f):
            self._knapp_bestand = dict(bestand)
            return sorted(bestand, key=bestand.get)
        f.knappe_themen = k

    print("1. Suchbudget von Videothek/Serien verbraucht, Musikclips leer")
    knapp({"musikclips": 0})
    pruefe("Nachschub sucht trotzdem", f._themen_nachschub() and len(gesucht) == 1)
    with db.tx() as c:                                    # die letzte Suche liegt 6 Minuten zurück
        c.execute("UPDATE search_runs SET ts=?", ((db.now() - timedelta(minutes=6)).isoformat(timespec="seconds"),))
    pruefe("leerer Sender: nach 5 Minuten die nächste Suche", f._themen_nachschub() and len(gesucht) == 2)

    print("2. Nur knapp (nicht leer): höchstens alle 30 Minuten")
    with db.tx() as c:
        c.execute("DELETE FROM search_runs")
        c.execute("INSERT INTO search_runs (ts, path, interest_id, query, results, new_videos, units) "
                  "VALUES (?,?,?,?,0,0,101)", ((db.now() - timedelta(minutes=6)).isoformat(timespec="seconds"),
                                              "interesse", "comedy", "x"))
    knapp({"comedy": 25})
    pruefe("keine Suche nach 6 Minuten", not f._themen_nachschub())

    print("3. Eigene Reserve aufgebraucht")
    with db.tx() as c:
        for i in range(6):
            c.execute("INSERT INTO search_runs (ts, path, interest_id, query, results, new_videos, units) "
                      "VALUES (?,?,?,?,0,0,101)", ((db.now() - timedelta(hours=2)).isoformat(timespec="seconds"),
                                                  "interesse", "musikclips", f"q{i}"))
    knapp({"musikclips": 0})
    pruefe("keine weitere Suche über die Reserve hinaus", not f._themen_nachschub())

    print("4. Harte Tagesgrenze")
    with db.tx() as c:
        c.execute("DELETE FROM search_runs")
    VERBRAUCH[None] = 8950
    pruefe("über 9.000 Einheiten nie", not f._themen_nachschub())
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

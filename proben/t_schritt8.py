"""Probe Sendeverwaltung Schritt 8: Daten für die Oberfläche (Zeitversatz, Rückkehr-Ansage).

Arbeitet nur in einer Wegwerf-Datenbank mit simulierter Uhr; die echte Datenbank wird nicht berührt.
Die Darstellung selbst wird im Browser geprüft.

Start:  python proben/t_schritt8.py
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, programmabgleich as pa, sendesteuerung as st, uhr, zeitverwaltung as zv  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


tmp = Path(tempfile.mkdtemp(prefix="tv_probe8_"))
try:
    uhr.simulieren(datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc))
    pfad = tmp / "p.db"
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()
    c = sqlite3.connect(pfad)

    print("1. Zustand und Versatz")
    a = pa.anzeige(c)
    pruefe("frisch: aus, live, keine Rückkehr", a == {"zustand": "aus", "versatz_s": 0, "anzeige": "live", "rueckkehr": None})
    st.ausloesen(c, "einschalten"); st.ausloesen(c, "start"); st.ausloesen(c, "pause")
    uhr.vorspulen(25 * 60)
    a = pa.anzeige(c)
    pruefe("Pause läuft: Versatz wächst live mit", a["zustand"] == "wiedergabepause" and a["versatz_s"] == 1500
           and a["anzeige"] == "zeitversetzt um 25 Min.")

    print("2. Rückkehr-Ansage solange die Folge läuft")
    st.ausloesen(c, "herzschlag_fehlt")
    uhr.vorspulen(3600)
    st.ausloesen(c, "rueckkehr")
    pid = c.execute("SELECT id FROM sendepausen WHERE art='sendepause' ORDER BY id DESC").fetchone()[0]
    f = pa.Folge(pause_id=pid, fortsetzung={"video_id": "A", "start_s": 295.0, "title": "Die Römer"},
                 nachholungen=[{"pool_id": 1, "video_id": "B", "title": "B", "verpasst_am": uhr.iso()}])
    pa.einplanen(c, f)
    a = pa.anzeige(c)
    pruefe("Ansage vorhanden", a["rueckkehr"] and a["rueckkehr"]["text"]
           == "Weiter mit „Die Römer“, dann ein verpasster Beitrag, danach das laufende Programm")
    pruefe("Versatz noch 25 Min.", a["versatz_s"] == 1500)
    c.execute("UPDATE program_schedule SET status='gesendet', started_at=? WHERE id IN (?, ?)", (uhr.iso(), *f.zeilen))
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at) "
              "VALUES ('C', 'regulaer', 'laeuft', ?, ?)", (uhr.iso(), uhr.iso()))
    pa.fortschreiben(c)
    a = pa.anzeige(c)
    pruefe("nach Anschluss: Ansage weg, live", a["rueckkehr"] is None and a["anzeige"] == "live")

    print("3. Programmansicht trägt die Daten mit")
    c.commit()
    v = planner.program_view()
    pruefe("program_view → sendeverwaltung", v.get("sendeverwaltung", {}).get("zustand") == st.zustand(c))

    print("4. Oberfläche verdrahtet")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    pruefe("Chip, Ansagefeld und Darstellung vorhanden",
           'id="c-zeit"' in html and 'id="rueckkehr"' in html and "function renderZeit" in html)
    pruefe("aus Programm und Status gespeist", "renderZeit(program.sendeverwaltung)" in html
           and re.search(r"renderZeit\(s\.sendeverwaltung\)", html) is not None)
    c.close()
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

"""Probe Sendeverwaltung Schritt 4: Fortschritt und Sehverzeichnis.

Arbeitet nur in Wegwerf-Datenbanken; die echte Datenbank wird nur lesend über die
Backup-Schnittstelle kopiert und nie verändert.

Start:  python proben/t_schritt4.py
"""

from __future__ import annotations

import os
import random
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, sehverzeichnis as sz  # noqa: E402
from tv.sendeverwaltung import SEH_ZUSTAENDE  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


T0 = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)


def t(sek: float) -> str:
    return (T0 + timedelta(seconds=sek)).isoformat(timespec="seconds")


tmp = Path(tempfile.mkdtemp(prefix="tv_probe4_"))
try:
    print("1. Einordnung (Startwerte 30 s / 5 % / 90 % / Rest 60 s)")
    k = sz.klassifizieren
    pruefe("10 s von 20 min → angefangen", k(10, 1200) == "angefangen")
    pruefe("5 min von 3 h (< 5 %) → angefangen", k(300, 10800) == "angefangen")
    pruefe("5 min von 20 min → teilweise", k(300, 1200) == "teilweise_gesehen")
    pruefe("90 % → abgeschlossen", k(1080, 1200) == "abgeschlossen")
    pruefe("Rest < 60 s → abgeschlossen", k(3550, 3600) == "abgeschlossen")
    pruefe("1-Minuten-Video bei 5 s nicht sofort abgeschlossen", k(5, 60) == "angefangen")
    pruefe("ended → abgeschlossen", k(0, 1200, ended=True) == "abgeschlossen")
    pruefe("ohne Dauer: 45 s → teilweise", k(45, None) == "teilweise_gesehen")

    print("2. Normales Ansehen im 5-s-Takt")
    st = sz.schritt(None, "load", None, None, t(0))
    pruefe("load legt «unbekannt» an", st["zustand"] == "unbekannt")
    st = sz.schritt(st, "playing", 0, 1200, t(1))
    for i in range(1, 121):                                   # 10 min
        st = sz.schritt(st, "heartbeat", i * 5, 1200, t(1 + i * 5))
    pruefe("nach 10 min: teilweise, Stelle 600", st["zustand"] == "teilweise_gesehen" and st["position"] == 600)
    pruefe("gesehen_s ≈ 600", abs(st["gesehen_s"] - 600) < 1)

    print("3. Sprünge zählen nicht als gesehen")
    vor = st["gesehen_s"]
    st = sz.schritt(st, "heartbeat", 1000, 1200, t(610))     # 400 s vorgespult in 5 s
    pruefe("Vorspulen: gesehen_s unverändert", st["gesehen_s"] == vor)
    pruefe("…aber Stelle übernommen", st["position"] == 1000)
    st = sz.schritt(st, "heartbeat", 200, 1200, t(615))      # weit zurück
    pruefe("Rücksprung: Zustand fällt nicht zurück", st["zustand"] == "teilweise_gesehen")
    pruefe("Rücksprung: Stelle = 200 (für Fortsetzung)", st["position"] == 200)
    st2 = sz.schritt(st, "heartbeat", 260, 1200, t(625))     # 60 s in 10 s: über doppelter Geschwindigkeit
    pruefe("zu schnell → zählt nicht", st2["gesehen_s"] == st["gesehen_s"])

    print("4. Abschluss und Wiederholung")
    st = sz.schritt(st, "ended", None, 1200, t(700))
    pruefe("ended ohne Stelle → abgeschlossen", st["zustand"] == "abgeschlossen")
    st = sz.schritt(st, "heartbeat", 10, 1200, t(800))
    pruefe("später Stelle 10 s: bleibt abgeschlossen", st["zustand"] == "abgeschlossen")
    st = sz.schritt(st, "load", None, None, t(900))
    pruefe("erneutes Laden zählt als Wiederholung", st["wiederholungen"] == 1)
    pruefe("load eines nicht abgeschlossenen Videos ändert nichts",
           sz.schritt({**st, "zustand": "angefangen"}, "load", None, None, t(901)) is None)
    pruefe("unbekannter Typ / ohne Stelle ändert nichts",
           sz.schritt(st, "power_on", 5, 10, t(902)) is None and sz.schritt(st, "heartbeat", None, 10, t(903)) is None)

    print("5. Zustand steigt nur – 2000 zufällige Folgen")
    rnd = random.Random(4)
    monoton = True
    for _ in range(2000):
        s, rang, zeit = None, -1, 0
        for _ in range(rnd.randint(1, 25)):
            zeit += rnd.choice([1, 5, 5, 5, 30, 3600])
            typ = rnd.choice(["load", "playing", "heartbeat", "heartbeat", "paused", "skip", "ended", "abort"])
            neu = sz.schritt(s, typ, rnd.uniform(0, 1500), rnd.choice([None, 600, 1200]), t(zeit))
            if neu is not None:
                r = SEH_ZUSTAENDE.index(neu["zustand"])
                monoton &= r >= rang and neu["wiederholungen"] >= (s or {"wiederholungen": 0})["wiederholungen"]
                monoton &= neu["dauer"] is None or neu["gesehen_s"] <= neu["dauer"]
                s, rang = neu, r
    pruefe("Zustand und Wiederholungen fallen nie, gesehen_s ≤ Dauer", monoton)

    print("6. Datenbank: melden == neu berechnen aus events")
    pfad = tmp / "probe.db"
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()
    conn = sqlite3.connect(pfad)
    folge = [("a", "load", None, None), ("a", "playing", 0, 900)] + \
            [("a", "heartbeat", i * 5, 900) for i in range(1, 50)] + \
            [("b", "load", None, None), ("b", "playing", 0, 300), ("b", "ended", 300, 300),
             ("b", "load", None, None), ("a", "abort", 250, 900), ("c", "heartbeat", "kaputt", 100)]
    for i, (v, typ, p, d) in enumerate(folge):
        conn.execute("INSERT INTO events (ts, session_id, video_id, type, position, duration) VALUES (?,?,?,?,?,?)",
                     (t(i * 5), "probe4", v, typ, p, d))
        try:
            sz.melden(conn, v, typ, p, d, t(i * 5))
        except (TypeError, ValueError):
            pass
    conn.commit()
    live = {r[0]: r[1:] for r in conn.execute("SELECT * FROM sehfortschritt ORDER BY video_id")}
    sz.neu_berechnen(conn)
    neu = {r[0]: r[1:] for r in conn.execute("SELECT * FROM sehfortschritt ORDER BY video_id")}
    pruefe("gleiches Ergebnis live und neu berechnet", live == neu and set(live) == {"a", "b"})
    pruefe("a teilweise, b abgeschlossen mit 1 Wiederholung",
           live["a"][0] == "teilweise_gesehen" and live["b"][0] == "abgeschlossen" and live["b"][4] == 1)
    pruefe("Zusammenfassung", sz.zusammenfassung(conn) == {"teilweise_gesehen": 1, "abgeschlossen": 1})
    conn.close()

    print("7. Kopie der echten Datenbank: Neuberechnung läuft durch")
    echt = Path(os.environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
    if echt.exists():
        p2 = tmp / "kopie.db"
        q = sqlite3.connect(f"file:{echt}?mode=ro", uri=True)
        z = sqlite3.connect(p2)
        q.backup(z)
        q.close()
        z.close()
        db.db_path = lambda: p2
        db._initialized = False
        db.init()
        c = sqlite3.connect(p2)
        n_ev = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        n = sz.neu_berechnen(c)
        print(f"     {n_ev} Ereignisse → {n} Videos {sz.zusammenfassung(c)}")
        pruefe("echte Ereignisse lassen sich einordnen", n >= 0)
        c.close()
    else:
        print("     (keine echte Datenbank gefunden – übersprungen)")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

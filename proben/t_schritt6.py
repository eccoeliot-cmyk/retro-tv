"""Probe Sendeverwaltung Schritt 6: Nachholredaktion – simulierte Abwesenheit 3 h und 2 Tage.

Arbeitet nur in Wegwerf-Datenbanken mit simulierter Uhr; die echte Datenbank wird nicht berührt.

Start:  python proben/t_schritt6.py
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, hintergrunddienst as hd, nachholredaktion as nr, sehverzeichnis as sz, uhr  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


START = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
H = 3600
tmp = Path(tempfile.mkdtemp(prefix="tv_probe6_"))

# video_id: (format, Themen, veröffentlicht, Status, Videowert)
VIDEOS = {
    "N1": ("nachricht", ["politik"], "2026-12-02T10:00:00+00:00", "geeignet", 1.0),
    "N2": ("nachricht", ["politik"], "2026-12-02T16:00:00+00:00", "geeignet", 1.0),
    "K":  ("kurzbeitrag", ["technik"], "2026-12-01T10:00:00+00:00", "geeignet", 0.8),
    "D":  ("doku", ["antike"], "2025-01-01T10:00:00+00:00", "geeignet", 0.7),
    "R":  ("reportage", ["natur"], "2026-11-20T10:00:00+00:00", "geeignet", 0.9),
    "X":  ("doku", ["antike"], "2026-11-01T10:00:00+00:00", "ausgeschlossen", 1.0),
    "S":  ("doku", ["natur"], "2026-11-01T10:00:00+00:00", "geeignet", 1.0),
}
VW = {k: v[4] for k, v in VIDEOS.items()}
videowert = lambda e: VW[e["video_id"]]   # noqa: E731


def neue_db(name: str) -> sqlite3.Connection:
    pfad = tmp / name
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()
    c = sqlite3.connect(pfad)
    for vid, (fmt, topics, pub, status, _) in VIDEOS.items():
        c.execute("INSERT INTO videos (video_id, title, channel_id, channel_title, duration_s, status, first_seen, "
                  "format, topics, published_at, embeddable, blocked_here) VALUES (?,?,?,?,?,?,?,?,?,?,1,0)",
                  (vid, "Titel " + vid, "k", "Kanal", 900, status, uhr.iso(), fmt, json.dumps(topics), pub))
    sz.melden(c, "S", "ended", 900, 900, uhr.iso())
    for i, vid in enumerate(VIDEOS):
        c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at) VALUES (?, ?, 'verworfen', ?)",
                  (vid, "nachrichten" if vid.startswith("N") else "regulaer", uhr.iso()))
        c.execute("INSERT INTO nachholpool (sendung_id, video_id, verpasst_am, stand, geaendert) "
                  "VALUES (?, ?, ?, 'offen', ?)", (i + 1, vid, uhr.iso(), uhr.iso()))
    return c


def stand(c) -> dict[str, tuple]:
    return {r[0]: (r[1], r[2]) for r in c.execute("SELECT video_id, stand, grund FROM nachholpool")}


try:
    print("1. Haltbarkeit (Startwerte)")
    pruefe("Nachricht nach 3 h halb", nr.haltbarkeit({"format": "nachricht"}, 3 * H) == 0.5)
    pruefe("Nachricht nach 6 h abgelaufen", nr.haltbarkeit({"format": "nachricht"}, 6 * H) == 0)
    pruefe("Sendeplatz «nachrichten» zählt als Nachricht", nr.haltbarkeit({"kind": "nachrichten"}, 6 * H) == 0)
    pruefe("Kurzbeitrag nach 2 Tagen abgelaufen", nr.haltbarkeit({"format": "kurzbeitrag"}, 48 * H) == 0)
    pruefe("Doku unbegrenzt", nr.haltbarkeit({"format": "doku"}, 365 * 24 * H) == 1.0)
    pruefe("unbekanntes Format: 7 Tage", 0 < nr.haltbarkeit({"format": None}, 6 * 24 * H) < 0.2)

    print("2. Abwesenheit 3 h")
    uhr.simulieren(START)
    c = neue_db("drei.db")
    uhr.vorspulen(3 * H)
    vor = nr.vorschlagen(c, videowert)
    s = stand(c)
    pruefe("X nicht mehr verfügbar", s["X"] == ("verworfen", "nicht_mehr_verfuegbar"))
    pruefe("S schon gesehen", s["S"] == ("verworfen", "schon_gesehen"))
    pruefe("N1 überholt durch neuere Nachricht N2", s["N1"] == ("verworfen", "ueberholt"))
    pruefe("vorgeschlagen: R (0,88) und K (0,75)", [e["video_id"] for e in vor] == ["R", "K"])
    pruefe("D und N2 → kein_platz", s["D"] == ("verworfen", "kein_platz") and s["N2"] == ("verworfen", "kein_platz"))
    pruefe("genau 2 vorgeschlagen", sum(1 for v in s.values() if v[0] == "vorgeschlagen") == 2)
    ents = c.execute("SELECT art, entscheidung, begruendung, regelversion, qwen_hinweis FROM redaktionsentscheidungen "
                     "WHERE bereich='nachholredaktion'").fetchall()
    pruefe("jede Entscheidung protokolliert (7)", len(ents) == 7)
    pruefe("…mit Begründung und Regelversion, ohne Qwen", all(e[2] and e[3] == nr.REGELVERSION and e[4] is None
                                                              for e in ents))
    pruefe("Begründung nennt die neuere Nachricht", any("Titel N2" in e[2] for e in ents))
    try:
        c.execute("UPDATE redaktionsentscheidungen SET begruendung='x'")
        pruefe("Entscheidungen unveränderlich", False)
    except sqlite3.DatabaseError:
        pruefe("Entscheidungen unveränderlich", True)
    nr.nachgeholt(c, c.execute("SELECT id FROM nachholpool WHERE video_id='R'").fetchone()[0])
    pruefe("nachgeholt markiert", stand(c)["R"][0] == "nachgeholt")

    print("3. Abwesenheit 2 Tage")
    uhr.simulieren(START)
    c = neue_db("zwei.db")
    uhr.vorspulen(49 * H)
    vor = nr.vorschlagen(c, videowert)
    s = stand(c)
    pruefe("beide Nachrichten überholt (Haltbarkeit 6 h)", s["N1"][1] == "ueberholt" and s["N2"][1] == "ueberholt")
    pruefe("Kurzbeitrag zu alt", s["K"] == ("verworfen", "zu_alt"))
    pruefe("vorgeschlagen: D (0,70) vor R (0,64)", [e["video_id"] for e in vor] == ["D", "R"])
    pruefe("Werte stimmen", abs(vor[0]["wert"] - 0.7) < 1e-3 and abs(vor[1]["wert"] - 0.9 * (1 - 49 / 168)) < 1e-3)

    print("4. Höchstens zwei, auch wenn mehr verlangt wird")
    uhr.simulieren(START)
    c = neue_db("vier.db")
    uhr.vorspulen(H)
    pruefe("anzahl=5 → trotzdem 2", len(nr.vorschlagen(c, videowert, anzahl=5)) == 2)

    print("5. Thema schon im Programm, Sättigung, Gleichstand")
    uhr.simulieren(START)
    c = neue_db("fuenf.db")
    c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at) VALUES ('R', 'regulaer', 'geplant', ?)",
              (uhr.iso(),))
    uhr.vorspulen(H)
    nr.bewerten(c, videowert)
    w = dict(c.execute("SELECT video_id, wert FROM nachholpool WHERE stand='offen'").fetchall())
    pruefe("R abgewertet (Thema natur läuft gleich)", abs(w["R"] - 0.9 * (1 - 1 / 168) * 0.7) < 1e-3)
    nr.bewerten(c, videowert, lambda topics: 0.5 if "antike" in topics else 1.0)
    pruefe("Sättigung des Themas halbiert den Wert von D",
           abs(c.execute("SELECT wert FROM nachholpool WHERE video_id='D'").fetchone()[0] - 0.35) < 1e-3)
    uhr.simulieren(START)
    c = neue_db("sechs.db")
    alt = dict(VW)
    VW.update({"N2": 0.0, "K": 0.0, "D": 0.5, "R": 0.5})
    c.execute("UPDATE videos SET format='doku' WHERE video_id='R'")
    uhr.vorspulen(H)
    vor = nr.vorschlagen(c, videowert)
    pruefe("Gleichstand → Reihenfolge des Plans (D vor R)", [e["video_id"] for e in vor] == ["D", "R"])
    pruefe("Wert 0 wird nie vorgeschlagen", stand(c)["K"] == ("verworfen", "kein_platz"))
    VW.update(alt)

    print("6. Im Hintergrunddienst: gedrosselt, nur bei offenen Einträgen")
    uhr.simulieren(START)
    c = neue_db("dienst.db")
    hd._letzte_bewertung[0] = None
    uhr.vorspulen(7 * H)
    pruefe("erster Lauf verwirft N1, N2 (> 6 h), X, S", hd.pool_bewerten(c, videowert) == 4)
    pruefe("direkt danach gedrosselt", hd.pool_bewerten(c, videowert) == 0 and hd._letzte_bewertung[0] == uhr.jetzt())
    uhr.vorspulen(61)
    hd.pool_bewerten(c, videowert)
    pruefe("nach 60 s wieder bewertet", hd._letzte_bewertung[0] == uhr.jetzt())
    c.execute("UPDATE nachholpool SET stand='verworfen', grund='kein_platz' WHERE stand='offen'")
    uhr.vorspulen(61)
    hd.pool_bewerten(c, videowert)
    pruefe("ohne offene Einträge keine Bewertung", hd._letzte_bewertung[0] != uhr.jetzt())
    pruefe("Modul nutzt kein Sprachmodell", "llm" not in (ROOT / "tv" / "nachholredaktion.py").read_text(encoding="utf-8")
           .split('"""', 2)[2])
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

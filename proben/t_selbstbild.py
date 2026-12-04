"""Probe „Was ich über dich zu wissen glaube“ (Stufe 5).

Arbeitet nur in einer Wegwerf-Datenbank; die echte Datenbank wird nicht berührt.

Start:  python proben/t_selbstbild.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, profile, selbstbild  # noqa: E402
from tv.profile import View  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_selbst_"))
try:
    pfad = tmp / "s.db"
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()

    print("1. Deutung einzelner Sehvorgänge")
    pruefe("zu Ende", selbstbild.deutung(View("a", "", 600, 600, ended=True)) == "zu Ende geschaut")
    pruefe("früh übersprungen", selbstbild.deutung(View("a", "", 12, 600, skipped=True)) == "nach 12 s übersprungen")
    pruefe("spät übersprungen", selbstbild.deutung(View("a", "", 300, 600, skipped=True)) == "zu 50 % gesehen, dann übersprungen")
    pruefe("Vorschau", selbstbild.deutung(View("a", "", vorschau=True, skipped=True)) == "in der Vorschau gestrichen")
    pruefe("👎 mit Grund", selbstbild.deutung(View("a", "", 30, 600, skipped=True,
                                                     feedback=[{"value": "down", "reason": "kanal"}])).startswith("👎 Kanal"))
    pruefe("erneut", selbstbild.deutung(View("a", "", 600, 600, ended=True), erneut=True).endswith("erneut angesehen"))

    print("2. Leeres Profil: ehrlich")
    b = selbstbild.bericht()
    pruefe("ohne Belege: „nach deinen Angaben … nicht bestätigt“", b["saetze"] and "Nach deinen Angaben" in b["saetze"][0])
    pruefe("gibt zu, wenig zu wissen", any("Viel weiß ich noch nicht" in s for s in b["saetze"]))
    pruefe("Sicherheit ohne Belege: „weiß ich nicht“", all(i["sicherheit"] == "weiß ich nicht" for i in b["interessen"]))

    print("3. Mit Sehvorgängen")
    ints = [r["id"] for r in db.rows("SELECT id FROM interests WHERE active=1 ORDER BY id")]
    gut, schlecht = ints[0], ints[1]
    jetzt = db.now()
    with db.tx() as c:
        c.execute("INSERT INTO channels (channel_id, title, status, first_seen, status_by) VALUES "
                  "('KG','Guter Kanal','pool',?,'auto'), ('KS','Schlechter Kanal','probe',?,'auto')",
                  (db.now_iso(), db.now_iso()))
        for i in range(5):
            for vid, kanal, thema, fmt in ((f"g{i}", "KG", gut, "doku"), (f"s{i}", "KS", schlecht, "kurzbeitrag")):
                c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, format, topics, "
                          "status, first_seen) VALUES (?,?,?,?,?,?,?,'geeignet',?)",
                          (vid, kanal, kanal, f"Titel {vid}", 1200, fmt, json.dumps([thema]), db.now_iso()))
            ts = (jetzt - timedelta(hours=i)).isoformat(timespec="seconds")
            c.execute("INSERT INTO events (ts, session_id, video_id, type, position, duration) "
                      "VALUES (?,?,?, 'ended', 1200, 1200)", (ts, f"p{i}", f"g{i}"))
            c.execute("INSERT INTO events (ts, session_id, video_id, type, position, duration) "
                      "VALUES (?,?,?, 'skip', 8, 1200)", (ts, f"p{i}", f"s{i}"))
            c.execute("INSERT INTO events (ts, session_id, type) VALUES (?,?, 'power_on')", (ts, f"p{i}"))
        c.execute("UPDATE interests SET base_weight=0.4 WHERE id=?", (ints[2],))
    b = selbstbild.bericht()
    p = profile.compute()
    ig = next(i for i in b["interessen"] if i["id"] == gut)
    isch = next(i for i in b["interessen"] if i["id"] == schlecht)
    pruefe("Gewicht stimmt mit der Planung überein", ig["gewicht"] == round(p.weights[gut], 2))
    pruefe("gemochtes Thema: mehr, vermutlich, 5 Belege", ig["richtung"] == "mehr" and ig["sicherheit"] == "vermutlich"
           and ig["belege_gesamt"] == 5 and all(x["wirkung"] > 0 for x in ig["belege"]))
    pruefe("Beleg in Worten", ig["belege"][0]["deutung"] == "zu Ende geschaut" and ig["belege"][0]["title"].startswith("Titel g"))
    pruefe("übersprungenes Thema: weniger", isch["richtung"] == "weniger" and all(x["wirkung"] < 0 for x in isch["belege"]))
    pruefe("Faktor erklärt das Gewicht", abs(ig["grundgewicht"] * ig["gelernt_faktor"] - ig["gewicht"]) < 0.02)
    pruefe("Kanäle: gemocht / gemieden mit Namen", [k["name"] for k in b["gemocht"]] == ["Guter Kanal"]
           and [k["name"] for k in b["gemieden"]] == ["Schlechter Kanal"])
    m = {x["id"]: x for x in b["machart"]}
    pruefe("Machart: Doku ▲, Kurzbeitrag ▼", m["doku"]["score"] > 0.1 and m["kurzbeitrag"]["score"] < -0.1)
    lab = {i["id"]: i["label"] for i in b["interessen"]}
    s = " ".join(b["saetze"])
    pruefe("Sätze: mehr / weniger / selbst heruntergestuft / Kanal / Machart",
           lab[gut] in s and "weniger, als du anfangs" in s and f"{lab[ints[2]]}" in s and "selbst heruntergestuft" in s
           and "Guter Kanal" in s and "Dokus kommen bei dir gut an" in s and "Kurzbeiträge brichst du eher ab" in s)
    pruefe("gesättigt nach 5 Folgen", any(g["id"] == gut for g in b["gesaettigt"]) and "genug" in s)
    pruefe("Gewohnheiten: 5× eingeschaltet", b["gewohnheiten"]["einschalten"] == 5 and b["gewohnheiten"]["zeitraum"])
    q = profile.compute().weights          # Zerfall läuft mit der Uhr weiter: auf 6 Stellen vergleichen
    pruefe("Profil ohne Spur unverändert", all(abs(q[k] - p.weights[k]) < 1e-6 for k in q))

    print("4. Oberfläche verdrahtet")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    srv = (ROOT / "server.py").read_text(encoding="utf-8")
    pruefe("Panel, Abruf und Endpunkt", 'id="selbstbild-panel"' in html and "function refreshSelbstbild" in html
           and '"/api/selbstbild"' in html and '"/api/selbstbild"' in srv)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

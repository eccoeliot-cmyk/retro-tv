"""Probe Eilmeldungen und Livestreams (Stufe 5).

Arbeitet nur in einer Wegwerf-Datenbank; die echte Datenbank wird nicht berührt. Keine YouTube-Abfragen
(Verfügbarkeitsprüfung abgeschaltet, Live-Prüfung durch eine Attrappe ersetzt).

Start:  python proben/t_eilmeldung.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, eilmeldung as em, planner, sender as sd, sendesteuerung as st, uhr  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_eil_"))
n = [0]


def video(c, kanal, titel, vor_min, fmt="nachricht", live="none", status="geeignet", dauer=300):
    n[0] += 1
    vid = f"v{n[0]:03d}"
    c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, published_at, duration_s, embeddable, "
              "blocked_here, live, format, topics, status, first_seen, lang) VALUES (?,?,?,?,?,?,1,0,?,?,'[]',?,?,'de')",
              (vid, kanal, f"Sender {kanal}", titel, uhr.iso(uhr.jetzt() - timedelta(minutes=vor_min)),
               dauer, live, fmt, status, db.now_iso()))
    return vid


try:
    pfad = tmp / "e.db"
    db.db_path = lambda: pfad
    db._initialized = False
    db.init()

    print("1. Wörter und Sprache")
    pruefe("Füllwörter, Kanalname und Zahlen fallen weg",
           em.woerter("Tagesschau: Erdbeben in Neapel – 2026 die Lage", "tagesschau") == {"erdbeben", "neapel", "lage"})
    pruefe("Schreibweisen vereinheitlicht (Kyiv = Kiew)", "kiew" in em.woerter("Massive fire in Kyiv"))
    pruefe("deutsch erkannt", em.deutsch("Schwere Schäden nach Beben") and em.deutsch("Was ist mit der Wahl los")
           and not em.deutsch("Senate hearing was held today"))

    print("2. Erkennung")
    with db.tx() as c:
        for k in "ABCD":
            c.execute("INSERT INTO channels (channel_id, title, status, first_seen, status_by, kind) "
                      "VALUES (?,?, 'probe', ?, 'auto', 'oeffentlich')", (k, f"Sender {k}", db.now_iso()))
        for k in "EF":    # Sammelkanäle desselben Betreibers: ohne Kanalart, viele Nachrichten, gleiche Titel
            c.execute("INSERT INTO channels (channel_id, title, status, first_seen, status_by) "
                      "VALUES (?,?, 'probe', ?, 'auto')", (k, f"Sender {k}", db.now_iso()))
        for i, t in enumerate(("Haushaltsstreit Bundestag Einigung erzielt", "Bahnstreik Gewerkschaft Tarifrunde beendet",
                               "Sturmtief Nordsee Küste Warnung verlängert", "Wahlkampf Bayern Umfrage Kandidaten")):
            for k in "EF":
                video(c, k, t, 600 + 60 * i)
        # Dauerthema: lief schon in den Tagen davor
        for k in "AB":
            video(c, k, "Ukraine Waffenstillstand Gespräche Genf", 20 * 60)
        for k in "ABCD":
            video(c, k, "Ukraine Waffenstillstand Gespräche gehen weiter", 50)
        # Das Ereignis
        video(c, "A", "Schweres Erdbeben erschüttert Neapel", 100)
        video(c, "B", "Erdbeben in Neapel: Viele Verletzte", 80)
        video(c, "C", "Neapel nach dem Erdbeben – erste Bilder", 40)
        # Nur ein Betreiber (zwei Kanäle) + ein weiterer: zu wenig unabhängige Quellen
        for k in "EFA":
            video(c, k, "Vulkanausbruch Island Lava erreicht Grindavik", 30)
        # Nur Livestreams: kein Beleg
        for k in "BCD":
            video(c, k, "LIVE: Großbrand Hamburger Hafen Feuerwehr", 20, fmt="live", live="live", status="ausgeschlossen")
        # Nur ein gemeinsames Wort
        video(c, "A", "Scholz besucht Paris", 70)
        video(c, "B", "Scholz kritisiert Haushalt", 60)
        video(c, "D", "Scholz im Interview", 50)
        live_id = video(c, "D", "LIVE: Erdbeben Neapel Rettungsarbeiten laufen", 10, fmt="live", live="upcoming",
                        status="ausgeschlossen", dauer=0)
        for i in range(8):       # Programmstoff für die Planung
            video(c, "A", f"Hintergrundbericht Nummer {i} zur Woche", 600 + i, fmt="kurzbeitrag", dauer=400)
    gef = em.erkennen()
    pruefe("genau eine Eilmeldung", len(gef) == 1)
    m = gef[0] if gef else {"woerter": [], "kanaele": [], "videos": []}
    print(f"     {m.get('woerter')} · {m.get('kanaele')} · {m.get('titel')}")
    pruefe("das Erdbeben, drei Sender", {"erdbeben", "neapel"} <= set(m["woerter"]) and len(m["kanaele"]) == 3)
    pruefe("Dauerthema, Ableger, reine Livestreams und Einzelwort lösen nichts aus",
           not any(w in m["woerter"] for w in ("waffenstillstand", "vulkanausbruch", "großbrand", "scholz")))
    pruefe("Livestream zählt nicht zur Erkennung", live_id not in m["videos"])
    fam = em._familien(db.rows("SELECT * FROM videos"))
    pruefe("E und F als ein Betreiber erkannt, A unabhängig", fam["E"] == fam["F"] and fam["A"] != fam["E"])

    print("3. Meldungsbuch")
    neu = em.fortschreiben()
    pruefe("eingetragen", len(neu) == 1 and len(em.aktive()) == 1)
    pruefe("kein zweiter Eintrag beim nächsten Durchlauf", em.fortschreiben() == [] and len(em.aktive()) == 1)
    a = em.anzeige()
    pruefe("Anzeige: Überschrift und Sender", a and "Neapel" in a["titel"] and len(a["kanaele"]) == 3 and not a["eingeplant"])

    print("4. Umplanen")
    pruefe("ausgeschaltet: wartet", em.umplanen() is None and em.anzeige()["hinweis"] == "wird beim Einschalten eingeplant")
    with db.tx() as c:
        st.ausloesen(c, "einschalten")
        st.ausloesen(c, "start")
    planner.start_session()
    laeuft = db.one("SELECT id, video_id FROM program_schedule WHERE status='laeuft'")
    with db.tx() as c:
        sd.setzen(c, "doku")
    pruefe("Doku-Sender: nur Hinweis", em.umplanen() is None and "nur auf" in em.anzeige()["hinweis"])
    with db.tx() as c:
        sd.setzen(c, "haupt")
        c.execute("INSERT INTO directives (ts, kind, target, label, until) VALUES (?, 'block_channel', 'D', "
                  "'Heute nichts mehr von Sender D', ?)", (db.now_iso(), uhr.iso(uhr.jetzt() + timedelta(hours=3))))
    geprueft = []

    def attrappe(ids):          # statt YouTube: der angekündigte Stream läuft inzwischen
        geprueft.extend(ids)
        with db.tx() as c:
            c.execute(f"UPDATE videos SET live='live' WHERE video_id IN ({','.join('?' * len(ids))})", ids)
    pruefe("Regie-Sperre wird respektiert", em.umplanen(attrappe) is None and em.anzeige()["hinweis"].startswith("Regie"))
    with db.tx() as c:
        c.execute("UPDATE directives SET active=0")
    sid = em.umplanen(attrappe)
    pruefe("Live-Zustand vor dem Senden geprüft", live_id in geprueft)
    v = planner.program_view()
    pruefe("laufende Sendung läuft weiter", v["current"] and v["current"]["id"] == laeuft["id"])
    nx = v["upcoming"][0] if v["upcoming"] else {}
    pruefe("Eilmeldung kommt als „Danach“, als Livestream", nx.get("id") == sid and nx.get("kind") == "eilmeldung"
           and nx.get("video_id") == live_id and "live" in nx.get("reason", ""))
    pruefe("Livestream höchstens 15 Min.", nx.get("live_max_s") == 900
           and len(v["upcoming"]) >= 2 and db.parse_ts(v["upcoming"][1]["start"]) - db.parse_ts(nx["start"]) == timedelta(minutes=15))
    pruefe("Anzeige: im Programm", v["eilmeldung"]["eingeplant"])
    pruefe("nur einmal eingeplant", em.umplanen(attrappe) is None
           and db.one("SELECT COUNT(*) AS n FROM program_schedule WHERE kind='eilmeldung'")["n"] == 1)
    planner.advance("uebersprungen", 30)
    pruefe("Danach bleibt bei Neuplanung stehen",
           db.one("SELECT kind FROM program_schedule WHERE status='laeuft'")["kind"] == "eilmeldung")
    planner.advance("gesendet", 900)

    print("5. Ohne Livestream, nach Ausschalten, Ablauf")
    with db.tx() as c:
        c.execute("UPDATE eilmeldungen SET eingeplant_id=NULL")
        c.execute("UPDATE videos SET live='none' WHERE video_id=?", (live_id,))
    planner.start_session()
    sid2 = em.umplanen()
    r = db.one("SELECT s.video_id, s.reason, v.title FROM program_schedule s JOIN videos v USING(video_id) WHERE s.id=?", (sid2,))
    pruefe("ohne Stream: neuester Bericht", r and "Neapel" in r["title"] and "live" not in r["reason"])
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE id=?", (sid2,))
    pruefe("vor der Ausstrahlung verworfen → erneut eingeplant", (em.umplanen() or 0) > sid2)
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    pruefe("Oberfläche: rote Zeile, Status, Live-Höchstdauer", 'id="eil"' in html and "function renderEil" in html
           and "renderEil(s.eilmeldung" in html and "c.live_max_s" in html)
    uhr.simulieren(uhr.jetzt() + timedelta(hours=7))
    em.fortschreiben()
    pruefe("nach 6 Stunden abgelaufen", em.aktive() == [] and em.anzeige() is None)
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

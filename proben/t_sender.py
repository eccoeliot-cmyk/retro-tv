"""Probe Mehrere Sender (Stufe 5) und Streichen aus der Vorschau.

Arbeitet auf einer Kopie der echten Datenbank (Backup-Schnittstelle, nur lesend auf das Original)
in einem Temp-Ordner. Keine YouTube-Abfragen (Verfügbarkeitsprüfung abgeschaltet).

Start:  python proben/t_sender.py
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, hintergrunddienst as hd, planner, sender as sd, sendesteuerung as st, uhr, zeitverwaltung as zv  # noqa: E402
from tv.profile import View, view_signal  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
ECHT = Path(os.environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
if not ECHT.exists():
    print("keine echte Datenbank – Probe braucht deren Videos")
    sys.exit(0)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_sender_"))


def plan(c, sender=None):
    q = """SELECT s.id, s.kind, s.status, s.sender, v.format, v.duration_s, v.published_at FROM program_schedule s
           JOIN videos v ON v.video_id=s.video_id WHERE s.status IN ('laeuft','geplant')"""
    return [dict(r) for r in c.execute(q + (" AND s.sender=?" if sender else "") + " ORDER BY s.id",
                                       (sender,) if sender else ())]


try:
    p = tmp / "k.db"
    q = sqlite3.connect(f"file:{ECHT}?mode=ro", uri=True)
    z = sqlite3.connect(p)
    q.backup(z)
    q.close()
    z.close()
    db.db_path = lambda: p
    db._initialized = False
    db.init()
    c = db.connect()
    with db.tx() as c0:     # die Kopie trägt den Sender, den du gerade schaust – Probe beginnt ohne Eintrag
        c0.execute("DELETE FROM sendeverwaltung_meta WHERE schluessel='aktiver_sender'")
    sd._aktiv.update(wert=None, bis=0.0)

    print("1. Profile")
    ids = [s["id"] for s in sd.alle()]
    pruefe("zehn Sender, «haupt» zuerst", ids == ["haupt", "doku", "aktuell", "entdeckung", "truecrime", "comedy",
                                                   "film", "serien", "musik", "podcast"])
    pruefe("Tasten 1–9 und 0", [s["taste"] for s in sd.alle()] == ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"])
    pruefe("Standard ohne Eintrag: haupt", sd.aktiv_id(c) == "haupt")
    pruefe("unbekannter Name → haupt", sd.profil("gibtsnicht")["id"] == "haupt")
    jetzt = db.now()
    d = sd.profil("doku")
    pruefe("Doku: 10-min-Kurzbeitrag passt nicht", not sd.passt({"format": "kurzbeitrag", "duration_s": 600}, jetzt, d))
    pruefe("Doku: 45-min-Doku passt", sd.passt({"format": "doku", "duration_s": 2700}, jetzt, d))
    tc, co = sd.profil("truecrime"), sd.profil("comedy")
    pruefe("True Crime: nur Kriminalfälle", sd.passt({"format": "doku", "duration_s": 2700, "topics": ["true_crime"]}, jetzt, tc)
           and not sd.passt({"format": "doku", "duration_s": 2700, "topics": ["geschichte"]}, jetzt, tc)
           and not sd.passt({"format": "doku", "duration_s": 2700}, jetzt, tc))
    pruefe("Comedy: nur Comedy, auch kurz", sd.passt({"format": "kurzbeitrag", "duration_s": 300, "topics": ["comedy"]}, jetzt, co)
           and not sd.passt({"format": "kurzbeitrag", "duration_s": 300, "topics": ["true_crime"]}, jetzt, co))
    pruefe("Comedy: Gespräch über Satire ist keine Comedy, Bühnenauftritt über Politik schon",
           not sd.passt({"format": "doku", "duration_s": 2600, "topics": ["comedy", "gespraeche", "weltpolitik"]}, jetzt, co)
           and sd.passt({"format": "reportage", "duration_s": 1800, "topics": ["ukraine", "comedy"]}, jetzt, co))
    pruefe("Themenbedarf für die Suche", sd.themen_bedarf() == {"true_crime", "comedy", "musikclips", "musik", "gespraeche"})
    from tv import fetcher as fm, youtube as ytm
    gesucht = []
    fx = fm.Fetcher()
    fx._run_search = lambda path, plan_: gesucht.append((path, plan_["interest_id"], plan_["query"]))
    echt_qu = ytm.quota_used
    with db.tx() as c0:
        c0.execute("DELETE FROM search_runs WHERE interest_id='comedy'")
    echt_min = fm.THEMEN_VORRAT_MIN
    fm.THEMEN_VORRAT_MIN = 10 ** 9            # Vorrat künstlich knapp – unabhängig davon, wie voll das Archiv gerade ist
    knapp = fx.knappe_themen()
    try:
        ytm.quota_used = lambda endpoint=None: 3000 if endpoint == "search" else 4000   # Suchbudget verbraucht
        fx._themen_nachschub()
        ytm.quota_used = lambda endpoint=None: 3600 if endpoint == "search" else 4600   # Suchbudget samt Reserve weg …
        with db.tx() as c0:                   # … und die eigene Reserve der Themensender (6 Suchen) auch
            for i in range(6):
                c0.execute("INSERT INTO search_runs (ts, path, interest_id, query, results, new_videos, units) "
                           "VALUES (?,?,?,?,0,0,101)", (db.now_iso(), "interesse", knapp[0], f"probe{i}"))
        fx._themen_nachschub()
    finally:
        ytm.quota_used = echt_qu
        fm.THEMEN_VORRAT_MIN = echt_min
    pruefe("Nachschub für knappen Themensender trotz verbrauchtem Suchbudget, aber nicht über die Reserve",
           "comedy" in knapp and len(gesucht) == 1 and gesucht[0][1] in knapp and gesucht[0][0] == "interesse")
    a = sd.profil("aktuell")
    alt = (jetzt - timedelta(days=5)).isoformat()
    pruefe("Aktuell: 5 Tage alte Nachricht passt nicht",
           not sd.passt({"format": "nachricht", "duration_s": 300, "published_at": alt}, jetzt, a))
    pruefe("Aktuell: frische Nachricht passt",
           sd.passt({"format": "nachricht", "duration_s": 300, "published_at": jetzt.isoformat()}, jetzt, a))
    pruefe("Haupt: alles passt", sd.passt({"format": "short", "duration_s": 30}, jetzt, sd.profil("haupt")))
    pruefe("Doku ohne Tagesraster, Haupt mit",
           sd.block_at(jetzt, d)["id"] == "doku" and sd.block_at(jetzt, sd.profil("haupt"))["id"] != "doku")

    print("2. Einschalten auf Haupt, dann umschalten")
    with db.tx() as c2:
        c2.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
    planner.start_session()
    h = plan(c)
    pruefe("Haupt plant", len(h) >= 2 and h[0]["status"] == "laeuft" and all(r["sender"] == "haupt" for r in h))
    laufend = h[0]["id"]
    planner.umschalten("doku")
    pruefe("aktiver Sender gespeichert", sd.aktiv_id(c) == "doku")
    pruefe("Haupt läuft im Hintergrund weiter (geparkt, linear)",
           c.execute("SELECT status FROM program_schedule WHERE id=?", (laufend,)).fetchone()[0] == "geparkt")
    pruefe("Haupt-Vorschau nicht mehr im aktiven Plan", not plan(c, "haupt"))
    dk = plan(c)
    print(f"     Doku plant {len(dk)} Sendungen: " + ", ".join(f"{r['format']} {int(r['duration_s'] // 60)} min" for r in dk))
    pruefe("Doku: nur Doku/Reportage/Überlang, 15–198 min, keine Nachrichten",
           dk and all(r["sender"] == "doku" and r["kind"] != "nachrichten" and
                      (r["kind"] in ("spielfilm", "serie")      # feste Plätze: Kriegsfilm, Dokureihe um 19 Uhr
                       or (r["format"] in d["nur_formate"] and 15 <= r["duration_s"] / 60 <= 198)) for r in dk))
    pruefe("Doku läuft schon", dk[0]["status"] == "laeuft")

    planner.umschalten("aktuell")
    ak = plan(c)
    print(f"     Aktuell plant {len(ak)} Sendungen: " + ", ".join(f"{r['format']} {int(r['duration_s'] // 60)} min" for r in ak))
    pruefe("Aktuell: nur passende Formate, ≤ 33 min, höchstens 48 h alt", all(
        r["format"] in a["nur_formate"] and r["duration_s"] <= 33 * 60
        and (jetzt - db.parse_ts(r["published_at"])).total_seconds() <= 48 * 3600 + 600 for r in ak))

    planner.umschalten("entdeckung")
    en = plan(c)
    kinds = [r["kind"] for r in en if r["kind"] not in ("spielfilm", "serie")]   # feste Plätze zählen nicht
    print(f"     Entdeckung: {kinds}")
    pruefe("Entdeckung: Entdeckungsplätze überwiegen", en and kinds.count("entdeckung") >= len(kinds) / 2)

    planner.umschalten("entdeckung")
    pruefe("gleicher Sender: nichts verworfen", [r["id"] for r in plan(c)] == [r["id"] for r in en])
    try:
        planner.umschalten("gibtsnicht")
        pruefe("unbekannter Sender abgewiesen", False)
    except ValueError:
        pruefe("unbekannter Sender abgewiesen", sd.aktiv_id(c) == "entdeckung")

    planner.umschalten("haupt")
    v = planner.program_view()
    pruefe("Programmansicht: Senderliste mit aktivem Sender",
           [s["id"] for s in v["sender"] if s["aktiv"]] == ["haupt"] and len(v["sender"]) == 10)

    print("2b. Taste LINEAR")

    def zurueckdatieren(sender, stunden=3):
        with db.tx() as c3:                   # so tun, als wäre man drei Stunden weg gewesen
            for r in c3.execute("SELECT id, virt_ab FROM program_schedule WHERE status='geparkt' AND sender=?", (sender,)).fetchall():
                c3.execute("UPDATE program_schedule SET virt_ab=? WHERE id=?",
                           ((db.parse_ts(r["virt_ab"]) - timedelta(hours=stunden)).isoformat(timespec="seconds"), r["id"]))

    h = plan(c, "haupt")
    L = h[0]["id"]
    ab = c.execute("SELECT start_s FROM program_schedule WHERE id=?", (L,)).fetchone()["start_s"] or 0
    stelle = round(ab + min(300.0, (h[0]["duration_s"] - ab) / 2), 1)
    planner.umschalten("doku", position=stelle, linear=False)
    zurueckdatieren("haupt")
    planner.umschalten("haupt", linear=False)
    r = c.execute("SELECT status, start_s FROM program_schedule WHERE id=?", (L,)).fetchone()
    pruefe("LINEAR aus: zurück an der Stelle, an der man war (auch nach Stunden)",
           r["status"] == "laeuft" and abs((r["start_s"] or 0) - stelle) < 1)
    planner.umschalten("doku", position=stelle + 5, linear=True)
    zurueckdatieren("haupt")
    planner.umschalten("haupt", linear=True)
    pruefe("LINEAR an: in der Zwischenzeit gelaufen – verpasst",
           c.execute("SELECT status FROM program_schedule WHERE id=?", (L,)).fetchone()["status"] == "verpasst")
    neu_sender = "comedy"
    with db.tx() as c3:                       # Comedy hat in dieser Probe nichts Geparktes: frisch einschalten
        c3.execute("UPDATE program_schedule SET status='verworfen' WHERE status='geparkt' AND sender='comedy'")
    planner.umschalten(neu_sender, position=10, linear=False)
    r = c.execute("SELECT start_s, kind FROM program_schedule WHERE status='laeuft'").fetchone()
    pruefe(f"LINEAR aus: neuer Sender ({neu_sender}) beginnt von vorn", r and not r["start_s"])
    pruefe("Umschalten ist kein Überspringen (Signal neutral)",
           min(view_signal(View(video_id="x", ts="", max_pos=20, duration=3000, umgeschaltet=True))) >= 0)
    planner.umschalten("haupt")

    print("2c. Comedy: Stand-up bevorzugt")
    import re as _re
    co_p = sd.profil("comedy")
    blk = sd.block_at(jetzt, co_p)
    pruefe("Comedy-Sender hat eine Stand-up-Vorliebe", blk.get("vorzug") and _re.search(blk["vorzug"]["muster"], "Felix Lobrecht – Stand-up-Comedy Special", _re.I))
    planner.umschalten("comedy")
    basis = {"format": "doku", "duration_s": 3600, "topics": ["comedy"]}
    a_ = planner._slot_fit({**basis, "title": "Paul Panzer – STAND UP COMEDY 2026"}, jetzt, None)
    b_ = planner._slot_fit({**basis, "title": "Ultimate Best of Bushman Prank Compilation"}, jetzt, None)
    pruefe("Stand-up passt besser auf den Comedy-Platz als ein Prank", a_ - b_ >= 0.5)
    cm = [r for r in c.execute("SELECT v.title FROM program_schedule s JOIN videos v ON v.video_id=s.video_id "
                               "WHERE s.status IN ('laeuft','geplant') AND s.sender='comedy'").fetchall()]
    su = [r["title"] for r in cm if _re.search(blk["vorzug"]["muster"], r["title"], _re.I)]
    print(f"     Comedy plant {len(cm)} Sendungen, davon {len(su)} Stand-up/Kabarett: " + " | ".join(t[:40] for t in su[:4]))
    pruefe("Comedy-Programm enthält Stand-up oder Kabarett", su)
    planner.umschalten("haupt")

    print("2d. Taste PROGRAMM: alles neu")
    from tv import sendeplaetze as sp_
    planner.fill()
    vorher = plan(c)
    lauf = [r["id"] for r in vorher if r["status"] == "laeuft"]
    alt_ids = {r["video_id"] for r in c.execute("SELECT video_id FROM program_schedule WHERE status IN ('geplant','geparkt')")}
    alt_filme = {r["video_id"] for r in c.execute("SELECT video_id FROM sendeplaetze WHERE status='vorgemerkt' AND art='spielfilm' "
                                                  "AND beginn > ?", (db.now_iso(),))}
    alt_serien = {(r["sender"], r["schluessel"]) for r in c.execute("SELECT sender, schluessel FROM serien_stand")}
    erg = planner.programm_neu()
    nachher = plan(c)
    neu_ids = {r["video_id"] for r in c.execute("SELECT video_id FROM program_schedule WHERE status IN ('geplant','geparkt') "
                                                "AND kind != 'fortsetzung'")}       # Unterbrochenes darf weiterlaufen
    neu_filme = {r["video_id"] for r in c.execute("SELECT video_id FROM sendeplaetze WHERE status='vorgemerkt' AND art='spielfilm' "
                                                  "AND beginn > ?", (db.now_iso(),))}
    neu_serien = {(r["sender"], r["schluessel"]) for r in c.execute("SELECT sender, schluessel FROM serien_stand")}
    print(f"     verworfen {erg['verworfen']}, gemieden {erg['gemieden']}, Serien zurückgestellt {erg['serien']}; "
          f"neu geplant {len(nachher)}, Filme vorgemerkt {len(neu_filme)}")
    pruefe("laufende Sendung läuft weiter", [r["id"] for r in nachher if r["status"] == "laeuft"] == lauf)
    pruefe("neu geplant, nichts vom alten Plan (außer Fortsetzungen)", len(nachher) >= 2 and not (neu_ids & alt_ids))
    pruefe("andere Filme vorgemerkt", neu_filme and not (neu_filme & alt_filme))
    pruefe("andere Serien", not (neu_serien & alt_serien))
    pruefe("Gemiedenes läuft nach 12 Stunden wieder", alt_ids <= sp_.gemieden())

    print("2e. Mein Fernsehen: Nachrichten um ca. 12, 15 und 20 Uhr")
    morgen = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=11, minute=48, second=0, microsecond=0)

    def nachrichten_plan(abneigung: bool) -> list[str]:
        echt_now = db.now
        db.now = lambda: morgen.astimezone(timezone.utc)
        echt_compute = planner.compute
        if abneigung:
            def compute_mit_abneigung(*a, **k):
                p = echt_compute(*a, **k)
                p.format_score["nachricht"] = -0.8
                return p
            planner.compute = compute_mit_abneigung
        try:
            with db.tx() as c3:
                c3.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
                sd.setzen(c3, "haupt")
            sd._aktiv.update(wert=None, bis=0.0)
            planner.fill()
            return [r["reason"] for r in c.execute("SELECT reason FROM program_schedule WHERE status IN ('laeuft','geplant') "
                                                   "AND kind='nachrichten' ORDER BY id")]
        finally:
            planner.compute = echt_compute
            db.now = echt_now
    gruende = nachrichten_plan(False)
    print("     " + " | ".join(gruende[:4]))
    pruefe("um 11:48 geplant: Nachrichten um 12 Uhr kommen", any(g.startswith("Nachrichten um 12 Uhr") for g in gruende))
    pruefe("bei Abneigung gegen Nachrichten: keine festen Nachrichten",
           not any(g.startswith("Nachrichten um") for g in nachrichten_plan(True)))
    pruefe("Tagesprogramm ohne zusätzliche Abstandsnachrichten",
           planner.schedule.block_at(morgen)["nachrichten_min"] == 0)
    with db.tx() as c3:
        c3.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
    planner.start_session()

    print("3. Aus der Vorschau streichen")
    vorher = plan(c)
    ziel = vorher[2]["id"] if len(vorher) > 2 else vorher[-1]["id"]
    row = planner.skip_planned(ziel)
    nachher = plan(c)
    pruefe("gestrichen und Plan aufgefüllt", row and ziel not in [r["id"] for r in nachher]
           and c.execute("SELECT status FROM program_schedule WHERE id=?", (ziel,)).fetchone()[0] == "verworfen")
    pruefe("laufende Sendung lässt sich so nicht streichen", planner.skip_planned(nachher[0]["id"]) is None)
    pruefe("Jetzt + Danach bleiben", [r["id"] for r in nachher[:2]] == [r["id"] for r in vorher[:2]] or ziel == vorher[1]["id"])
    s = view_signal(View(video_id="x", ts="", skipped=True, vorschau=True))
    pruefe("Signal: schwach fürs Thema, etwas stärker für den Kanal, Machart neutral", s == (-0.15, -0.3, 0.0))

    print("4. Sendesteuerung")
    uhr.simulieren(jetzt)
    db.db_path = lambda: tmp / "leer.db"        # eigene Wegwerf-DB: die Kopie trägt den echten Zustand
    db._initialized = False
    db.init()
    with db.tx() as c2:
        for e in ("einschalten", "start"):
            st.ausloesen(c2, e)
        pruefe("sendet → umschalten → sendet", st.ausloesen(c2, "umschalten").nach == "sendet")
        st.ausloesen(c2, "pause")
        uhr.vorspulen(120)
        pruefe("Pause → umschalten beendet die Pause", hd.player_ereignis(c2, "umschalten", None, None,
               {"von": "haupt", "nach": "doku"}) == ["umschalten"] and st.zustand(c2) == "sendet")
        pruefe("Pausenzeit bleibt als Versatz", abs(zv.laden(c2).versatz_s - 120) < 2)
    c.close()
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

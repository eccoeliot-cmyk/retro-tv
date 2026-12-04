"""Probe Sendeverwaltung Schritt 7: Programmabgleich und Rückkehrfolge mit dem echten Planer.

Arbeitet auf einer Kopie der echten Datenbank (Backup-Schnittstelle, nur lesend auf das Original)
in einem Temp-Ordner. Keine YouTube-Abfragen (Verfügbarkeitsprüfung abgeschaltet).

Start:  python proben/t_schritt7.py
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, programmabgleich as pa, sehverzeichnis as sz, sendesteuerung as st  # noqa: E402
from tv import hintergrunddienst as hd, sender as sd, uhr, zeitverwaltung as zv  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None          # keine YouTube-Abfragen in der Probe
ECHT = Path(os.environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
if not ECHT.exists():
    print("keine echte Datenbank – Probe braucht deren Videos und Interessen")
    sys.exit(0)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe7_"))


def kopie(name: str) -> Path:
    p = tmp / name
    q = sqlite3.connect(f"file:{ECHT}?mode=ro", uri=True)
    z = sqlite3.connect(p)
    q.backup(z)
    q.close()
    z.close()
    db.db_path = lambda: p
    db._initialized = False
    db.init()
    with db.tx() as c:            # sauberer Ausgangspunkt in der Kopie
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','unterbrochen')")
        c.execute("UPDATE nachholpool SET stand='verworfen', grund='kein_platz' WHERE stand IN ('offen','vorgeschlagen')")
        # Die Kopie trägt den echten Zustand des Senders (das Protokoll ist unveränderlich) → erst auf «sendet» bringen
        weg = {"aus": ["einschalten", "start"], "bereit": ["start"], "wiedergabepause": ["fortsetzen"],
               "sendepause": ["rueckkehr", "anschluss"], "rueckkehr": ["anschluss"], "sendet": []}
        for e in weg[st.zustand(c)]:
            st.ausloesen(c, e)
        zv.speichern(c, zv.Stand(), "probe")
        c.execute("DELETE FROM sendeverwaltung_meta WHERE schluessel=?", (pa.META_ABGLEICH,))
        # die Kopie trägt den Sender, den du gerade schaust – die Probe rechnet mit dem Hauptprogramm
        c.execute("DELETE FROM sendeverwaltung_meta WHERE schluessel='aktiver_sender'")
        sd._aktiv.update(wert=None, bis=0.0)
        # echte Redaktionsentscheidungen (z. B. eine echte Rückkehrfolge) aus der Kopie nehmen – nur in der Kopie,
        # dafür die Unveränderlichkeits-Trigger dort entfernen
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='redaktionsentscheidungen'").fetchall():
            c.execute(f"DROP TRIGGER {t}")
        c.execute("DELETE FROM redaktionsentscheidungen")
        letzte = c.execute("SELECT MAX(id) FROM sendepausen WHERE art='sendepause'").fetchone()[0]
        if letzte:                # die echte (eben geschlossene) Sendepause gilt als erledigt
            pa._meta_setzen(c, pa.META_PAUSE, str(letzte))
    return p


def videos(c) -> dict[str, dict]:
    """A–E: Dokus/Reportagen passender Länge, verschiedene Kanäle, noch nie gesehen."""
    gesehen = {r[0] for r in c.execute("SELECT video_id FROM sehfortschritt")} | \
              {r[0] for r in c.execute("SELECT video_id FROM events WHERE video_id IS NOT NULL")}
    wahl, kanaele = {}, set()
    for name, lo, hi in (("A", 1500, 2400), ("B", 500, 900), ("C", 500, 900), ("D", 2400, 4000), ("E", 600, 1800)):
        for vid, ch, dur, title in c.execute(
                "SELECT video_id, channel_id, duration_s, title FROM videos WHERE status='geeignet' AND embeddable=1 "
                "AND blocked_here=0 AND format IN ('doku','reportage') AND duration_s BETWEEN ? AND ? ORDER BY video_id",
                (lo, hi)):
            if vid not in gesehen and ch not in kanaele:
                wahl[name] = {"id": vid, "dur": float(dur), "title": title}
                kanaele.add(ch)
                break
    return wahl


def szenario(name: str, anteil_d: float, stelle_a: float = 300, versatz: float = 600):
    """A lief (Stelle `stelle_a`), dann Wiedergabepause (`versatz` s), dann Browser zu.
    Die Abwesenheit ist so lang, dass im alten Plan gerade D läuft (zu `anteil_d`)."""
    kopie(name)
    c = db.connect()
    v = videos(c)
    a_rest = v["A"]["dur"] - stelle_a
    d_start = a_rest + v["B"]["dur"] + v["C"]["dur"]
    weg = d_start + anteil_d * v["D"]["dur"]                      # Dauer der Sendepause bis jetzt
    echt_jetzt = db.now()
    pause_beginn = echt_jetzt - timedelta(seconds=weg)
    t0 = pause_beginn - timedelta(seconds=versatz)
    uhr.simulieren(t0)
    with db.tx() as c2:
        c2.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, started_at) "
                   "VALUES (?, 'regulaer', 'Probe', 'laeuft', ?, ?)", (v["A"]["id"], uhr.iso(), uhr.iso()))
        for k in "BCDE":
            c2.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at) "
                       "VALUES (?, 'regulaer', 'Probe', 'geplant', ?)", (v[k]["id"], uhr.iso()))
        st.ausloesen(c2, "einschalten"); st.ausloesen(c2, "start")
        sz.melden(c2, v["A"]["id"], "playing", 0, v["A"]["dur"], uhr.iso())
        sz.melden(c2, v["A"]["id"], "paused", stelle_a, v["A"]["dur"], uhr.iso())
        st.ausloesen(c2, "pause", video_id=v["A"]["id"], position=stelle_a)
    uhr.vorspulen(versatz)
    with db.tx() as c2:
        st.ausloesen(c2, "herzschlag_fehlt")
    uhr.echt()
    with db.tx() as c2:
        hd.verpasstes_fortschreiben(c2)
        st.ausloesen(c2, "rueckkehr")                         # power_on kommt vor /api/program/start
    planner.start_session()
    return c, v


def folge_zeilen(c, n=5):
    return [dict(r) for r in c.execute(
        "SELECT id, video_id, kind, reason, status, start_s FROM program_schedule WHERE status IN ('laeuft','geplant') "
        "ORDER BY CASE WHEN status='laeuft' THEN 0 ELSE 1 END, id LIMIT ?", (n,))]


try:
    print("1. Rückkehr: D lief erst zu 20 % → fortsetzen, 2 nachholen, D von vorn")
    c, v = szenario("eins.db", 0.20)
    z = folge_zeilen(c)
    pruefe("Videos gefunden", len(v) == 5)
    pruefe("1. Fortsetzung A ab Stelle − 5 s", z[0]["video_id"] == v["A"]["id"] and z[0]["kind"] == "fortsetzung"
           and z[0]["start_s"] == 295 and z[0]["status"] == "laeuft")
    pruefe("2./3. Nachholungen B, C", [x["video_id"] for x in z[1:3]] == [v["B"]["id"], v["C"]["id"]]
           and all(x["kind"] == "nachholung" and x["reason"].startswith("Nachgeholt · verpasst um") for x in z[1:3]))
    pruefe("4. Anschluss: D von vorn", z[3]["video_id"] == v["D"]["id"] and z[3]["reason"] == "Aus dem laufenden Programm"
           and not z[3]["start_s"])
    pruefe("dahinter plant die Redaktion weiter", len(z) == 5 and z[4]["kind"] not in ("fortsetzung", "nachholung"))
    pruefe("A nicht doppelt im Plan", sum(1 for r in c.execute(
        "SELECT 1 FROM program_schedule WHERE status IN ('laeuft','geplant') AND video_id=?", (v["A"]["id"],))) == 1)
    e = c.execute("SELECT entscheidung, begruendung, regelversion FROM redaktionsentscheidungen "
                  "WHERE bereich='programmabgleich' AND art='rueckkehrfolge'").fetchall()
    pruefe("Entscheidung protokolliert", len(e) == 1 and e[0][2] == pa.REGELVERSION)
    pruefe("Ansage", e[0][0] == f"Weiter mit „{v['A']['title']}“, dann 2 verpasste Beiträge, danach das laufende Programm")
    print("     Begründung:", e[0][1])
    pool = dict(c.execute("SELECT video_id, stand FROM nachholpool").fetchall())
    pruefe("Pool: B, C vorgeschlagen", pool.get(v["B"]["id"]) == "vorgeschlagen" and pool.get(v["C"]["id"]) == "vorgeschlagen")
    pruefe("Versatz vor dem Abgleich: 10 min (eingefroren)", abs(zv.laden(c).versatz_s - 600) < 2)

    print("   … Ablauf der Folge")
    planner.advance("gesendet")                                  # A fertig → B
    with db.tx() as c2:
        r = hd.takt(c2)
    pruefe("B nachgeholt, Versatz angerechnet", f"nachgeholt:{v['B']['id']}" in r["abgleich"]
           and abs(zv.laden(c).versatz_s - max(0, 600 - v["B"]["dur"])) < 2)
    planner.advance("gesendet")                                  # B → C
    with db.tx() as c2:
        hd.takt(c2)
    pruefe("noch kein Abgleich während der Nachholungen",
           c.execute("SELECT COUNT(*) FROM redaktionsentscheidungen WHERE art='abgleich'").fetchone()[0] == 0)
    with db.tx() as c2:                                          # Versatz künstlich wieder > 0 für die Prüfung
        zv.speichern(c2, zv.Stand(120), "probe")
    planner.advance("gesendet")                                  # C → D (aktuelles Programm)
    with db.tx() as c2:
        r = hd.takt(c2)
    pruefe("D beginnt → Abgleich, Versatz 0", "abgleich" in r["abgleich"] and zv.laden(c).versatz_s == 0)
    pruefe("C nachgeholt", dict(c.execute("SELECT video_id, stand FROM nachholpool").fetchall())[v["C"]["id"]] == "nachgeholt")
    with db.tx() as c2:
        r = hd.takt(c2)
    pruefe("Abgleich nur einmal", r["abgleich"] == [])
    pruefe("zweites Einschalten ist keine neue Rückkehr", (planner.start_session() or True) and
           c.execute("SELECT COUNT(*) FROM redaktionsentscheidungen WHERE art='rueckkehrfolge'").fetchone()[0] == 1)
    c.close()

    print("2. D lief schon zu 60 % → weiter mit E")
    c, v = szenario("zwei.db", 0.60)
    z = folge_zeilen(c)
    pruefe("Folge: A fortsetzen, B, C nachholen, dann E",
           [x["video_id"] for x in z[:4]] == [v[k]["id"] for k in "ABCE"])
    pruefe("Begründung nennt die nächste Sendung", "weiter mit der nächsten" in c.execute(
        "SELECT begruendung FROM redaktionsentscheidungen WHERE art='rueckkehrfolge'").fetchone()[0])
    c.close()

    print("3. A erst 20 s gesehen → keine Fortsetzung")
    c, v = szenario("drei.db", 0.20, stelle_a=20)
    z = folge_zeilen(c)
    pruefe("keine Fortsetzung, B zuerst", z[0]["video_id"] == v["B"]["id"] and z[0]["kind"] == "nachholung"
           and not any(x["kind"] == "fortsetzung" for x in z))
    pruefe("Ansage ohne Fortsetzung", c.execute(
        "SELECT entscheidung FROM redaktionsentscheidungen WHERE art='rueckkehrfolge'").fetchone()[0]
           == "2 verpasste Beiträge, danach das laufende Programm")
    c.close()

    print("4. Einschalten ohne Sendepause → bisheriger Ablauf")
    kopie("vier.db")
    c = db.connect()
    n_vor = c.execute("SELECT COUNT(*) FROM redaktionsentscheidungen").fetchone()[0]
    planner.start_session()
    pruefe("keine Rückkehrfolge, Programm geplant",
           c.execute("SELECT COUNT(*) FROM redaktionsentscheidungen").fetchone()[0] == n_vor
           and c.execute("SELECT COUNT(*) FROM program_schedule WHERE status IN ('laeuft','geplant')").fetchone()[0] > 0
           and not c.execute("SELECT 1 FROM program_schedule WHERE kind='nachholung' AND status IN ('laeuft','geplant')").fetchone())
    c.close()
finally:
    uhr.echt()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

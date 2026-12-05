"""Probe Gewohnheiten: Neue Themen entstehen aus dem Sehverhalten, Sender lassen sich umwidmen.

Leere Wegwerf-Datenbank in einem Temp-Ordner, keine YouTube-Abfragen, keine KI. Echte Daten bleiben unberührt.
Start:  python proben/t_gewohnheiten.py
"""
from __future__ import annotations

import http.client
import json
import shutil
import sys
import tempfile
import threading
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, llm, planner, sender as sd, themenwuchs, umwidmung  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


llm.model = lambda: None                 # ohne KI: Regeln
planner._verify_upcoming = lambda: None  # keine Verfügbarkeitsprüfung bei YouTube
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_gewohnheiten_"))
db.db_path = lambda: tmp / "tv.db"
db._initialized = False
db.init()
N = [0]


def video(titel: str, kanal: str, quelle: str = "search::Test", status: str = "geeignet") -> str:
    N[0] += 1
    vid = f"probe{N[0]:05d}"
    with db.tx() as c:
        c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, description, duration_s, embeddable, "
                  "format, topics, status, source, first_seen, lang) VALUES (?,?,?,?,'',1200,1,'doku','[]',?,?,?,'de')",
                  (vid, kanal, kanal, titel, status, quelle, db.now_iso()))
    return vid


def gesehen(vid: str, ende: bool = True, tage: float = 0) -> None:
    ts = (db.now() - timedelta(days=tage)).isoformat(timespec="seconds")
    with db.tx() as c:
        c.execute("INSERT INTO events (ts, session_id, video_id, type, position, duration) VALUES (?,?,?,?,?,1200)",
                  (ts, f"s{vid}", vid, "ended" if ende else "skip", 1200 if ende else 10))


def interesse(iid: str):
    return db.one("SELECT * FROM interests WHERE id=?", (iid,))


try:
    print("1. Neue Themen aus dem Sehverhalten")
    for t in ("Kalligrafie für Anfänger", "Kalligrafie mit Feder", "Kalligrafie Alphabet"):
        gesehen(video(t, "kanal_k"))
    pruefe("drei Videos von nur einem Kanal: kein Thema (eher Lieblingskanal)", themenwuchs.vorschlag() is None)

    ids = [video(t, k) for t, k in (("Origami Kranich falten", "kanal_a"), ("Origami für Fortgeschrittene", "kanal_b"),
                                     ("Die Kunst des Origami in Japan", "kanal_c"), ("Origami Drache Anleitung", "kanal_a"))]
    gesehen(ids[0]); gesehen(ids[1]); gesehen(ids[2])
    v = themenwuchs.vorschlag()
    pruefe("drei gern gesehene Videos von drei Kanälen: Vorschlag „Origami“", bool(v) and v["id"] == "origami")
    neu = themenwuchs.pruefen()
    it = interesse("origami")
    pruefe("Thema angelegt, als „von selbst“ markiert, mäßiges Gewicht",
           bool(neu) and it is not None and it["herkunft"] == "auto" and it["base_weight"] == themenwuchs.START_GEWICHT)
    topics = json.loads(db.one("SELECT topics FROM videos WHERE video_id=?", (ids[3],))["topics"])
    pruefe("Archiv neu eingeordnet (auch ungesehene Origami-Videos)", "origami" in topics)

    for t, k in (("Bonsai schneiden", "kanal_x"), ("Bonsai im Winter", "kanal_y"), ("Bonsai Pflege", "kanal_z")):
        gesehen(video(t, k))
    pruefe("höchstens ein neues Thema pro Tag", themenwuchs.pruefen() is None and interesse("bonsai") is None)
    with db.tx() as c:
        c.execute("UPDATE interests SET created_at=? WHERE id='origami'",
                  ((db.now() - timedelta(days=2)).isoformat(timespec="seconds"),))
    pruefe("am nächsten Tag kommt das nächste Thema", (themenwuchs.pruefen() or {}).get("id") == "bonsai")

    with db.tx() as c:
        c.execute("UPDATE interests SET active=0, created_at=? WHERE id='bonsai'",
                  ((db.now() - timedelta(days=2)).isoformat(timespec="seconds"),))
    themenwuchs.pruefen()
    pruefe("ausgeschaltetes Thema bleibt aus", interesse("bonsai")["active"] == 0)

    for t, k in (("Töpfern lernen", "kanal_t1"), ("Töpfern an der Scheibe", "kanal_t2"), ("Töpfern Glasur", "kanal_t3")):
        vid = video(t, k)
        gesehen(vid, ende=False)
    pruefe("abgebrochene Videos ergeben kein Thema", (themenwuchs.vorschlag() or {}).get("id") != "toepfern")

    print("2. Sender umwidmen")
    for i in range(32):                  # genug Origami im Archiv, damit es als Genre taugt
        video(f"Origami Modell {i}", f"kanal_o{i % 5}")
    from tv.catalog import reclassify_all
    reclassify_all()
    origami = [r["video_id"] for r in db.rows("SELECT video_id FROM videos WHERE topics LIKE '%origami%'")]
    jetzt = db.now()
    with db.tx() as c:                   # seit vier Wochen in Gebrauch
        c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at, watched_s, sender) "
                  "VALUES (?,?,?,?,?,?,?)", (origami[0], "regulaer", "gesendet", db.now_iso(),
                                             (jetzt - timedelta(days=28)).isoformat(timespec="seconds"), 60, "haupt"))
    pruefe("zu wenig Sehzeit: noch keine Frage", umwidmung.vorschlag() is None)
    with db.tx() as c:
        for n, s in enumerate(x["id"] for x in sd.alle()):
            if s == "musik":
                continue
            c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at, watched_s, sender) "
                      "VALUES (?,?,?,?,?,?,?)", (origami[n % len(origami)], "regulaer", "gesendet", db.now_iso(),
                                                 (jetzt - timedelta(days=1)).isoformat(timespec="seconds"), 3 * 3600, s))
    v = umwidmung.vorschlag()
    pruefe("Musik nie geschaut: Fernseher fragt nach Sender 9", bool(v) and v["sender_id"] == "musik" and v["grund"] == "kaum")
    pruefe("Origami steht zur Auswahl", bool(v) and any(o["id"] == "origami" for o in v["optionen"]))
    pruefe("Hauptprogramm wird nie vorgeschlagen", all((umwidmung.vorschlag() or {}).get("sender_id") != "haupt" for _ in [0]))

    try:
        umwidmung.umwidmen("musik", "gibtsnicht")
        pruefe("unbekanntes Genre abgewiesen", False)
    except ValueError:
        pruefe("unbekanntes Genre abgewiesen", True)
    umwidmung.umwidmen("musik", "origami")
    p = sd.profil("musik")
    pruefe("Sender 9 zeigt jetzt Origami, Taste bleibt",
           p["name"] == "Origami" and p["nur_themen"] == ["origami"] and p["taste"] == "9" and not p.get("nur"))
    pruefe("Origami-Video passt auf den umgewidmeten Sender",
           sd.passt({"topics": ["origami"], "format": "doku", "duration_s": 1200}, jetzt, p))
    pruefe("ursprüngliches Programm bleibt bekannt", sd.original("musik")["name"] == "Musik")
    pruefe("gerade umgewidmet: keine erneute Frage", (umwidmung.vorschlag() or {}).get("sender_id") != "musik")
    pruefe("Origami belegt: anderer Sender bekommt es nicht angeboten",
           not any(o["id"] == "origami" for o in umwidmung.optionen("podcast")))
    opt = umwidmung.optionen("musik")
    pruefe("Rückweg „Wieder Musik“ angeboten", bool(opt) and opt[0]["id"] == "original")
    umwidmung.umwidmen("musik", "original")
    pruefe("zurück zum ursprünglichen Programm", sd.profil("musik")["name"] == "Musik")
    try:
        umwidmung.umwidmen("haupt", "origami")
        pruefe("Hauptprogramm abgewiesen", False)
    except ValueError:
        pruefe("Hauptprogramm abgewiesen", True)

    with db.tx() as c:
        c.execute("DELETE FROM sender_nachfrage")
        c.execute("DELETE FROM sender_umwidmung")
    sd.neu_laden()
    umwidmung.antworten("musik", "behalten")
    pruefe("„Behalten“: Musik wird 60 Tage nicht mehr vorgeschlagen",
           (umwidmung.vorschlag() or {}).get("sender_id") != "musik")

    print("3. Zwei Sender zeigen dasselbe")
    with db.tx() as c:
        c.execute("DELETE FROM program_schedule WHERE started_at > ?",
                  ((jetzt - timedelta(days=20)).isoformat(timespec="seconds"),))
        for s in (x["id"] for x in sd.alle()):
            stunden = 2 if s == "doku" else 4
            for k in range(12):
                c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, started_at, watched_s, "
                          "sender) VALUES (?,?,?,?,?,?,?)",
                          (origami[k % len(origami)], "regulaer", "gesendet", db.now_iso(),
                           (jetzt - timedelta(days=1)).isoformat(timespec="seconds"), stunden * 300, s))
    v = umwidmung.vorschlag()
    pruefe("Doku zeigt fast nur Origami wie das Hauptprogramm: Doku wird vorgeschlagen",
           bool(v) and v["sender_id"] == "doku" and v["grund"] == "doppelt")

    print("4. Schnittstelle")
    import server
    srv = server.ThreadingHTTPServer(("127.0.0.1", 18767), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def anfrage(methode, pfad, body=None):
        c = http.client.HTTPConnection("127.0.0.1", 18767, timeout=20)
        c.request(methode, pfad, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Content-Type": "application/json", "Host": "127.0.0.1:18767"})
        r = c.getresponse(); roh = r.read(); c.close()
        return r.status, json.loads(roh or b"{}")
    try:
        st, d = anfrage("GET", "/api/sender/vorschlag")
        pruefe("Vorschlag abrufbar", st == 200 and (d.get("vorschlag") or {}).get("sender_id") == "doku")
        st, d = anfrage("POST", "/api/sender/umwidmen", {"id": "doku", "genre": "gibtsnicht"})
        pruefe("falsches Genre: verständlicher Fehler", st == 400 and d.get("error"))
        st, d = anfrage("POST", "/api/sender/nachfrage", {"id": "doku", "antwort": "spaeter"})
        st2, d2 = anfrage("GET", "/api/sender/vorschlag")
        pruefe("„Später“ verschiebt die Frage", st == 200 and (d2.get("vorschlag") or {}).get("sender_id") != "doku")
        with db.tx() as c:
            c.execute("INSERT INTO program_schedule (video_id, kind, status, created_at, sender) "
                      "VALUES (?,?,?,?,?)", (origami[0], "regulaer", "geparkt", db.now_iso(), "doku"))
        st, d = anfrage("POST", "/api/sender/umwidmen", {"id": "doku", "genre": "origami"})
        name = next((s["name"] for s in d.get("sender", []) if s["id"] == "doku"), None)
        alt = db.one("SELECT COUNT(*) AS n FROM program_schedule WHERE sender='doku' AND status='geparkt'")["n"]
        pruefe("Umwidmen über die Schnittstelle: Senderleiste zeigt Origami, Altes verworfen",
               st == 200 and name == "Origami" and alt == 0)
        st, d = anfrage("GET", "/api/interests")
        pruefe("Themenliste zeigt „von selbst entdeckt“",
               st == 200 and any(i["id"] == "origami" and i["auto"] for i in d["interests"]))
    finally:
        srv.shutdown()

    print("5. Programm passt sich an neue Stichwörter und Verlauf an")
    from tv import fetcher as fm, youtube as ytm
    f = fm.Fetcher()
    angepasst = []
    planner.replan = lambda keep_next=True: angepasst.append(1)
    ytm.has_key = lambda: True
    for name in ("_refresh_feeds", "_eilmeldungen", "_videothek", "_themen_nachschub", "_search_next",
                 "_recheck_archive", "_neue_themen"):
        setattr(f, name, lambda *a, **k: None)
    fm.expire_news = lambda: None
    f._history_channels = lambda: None
    f._urgent_favorites = lambda: video("Treffer zum neuen Stichwort", "kanal_neu")
    f.run_once()
    pruefe("neues Stichwort bringt Videos: Programm sofort angepasst", len(angepasst) == 1)
    f._urgent_favorites = lambda: None
    f.run_once()
    pruefe("ohne neue Videos keine Anpassung", len(angepasst) == 1)
    f._angepasst = 0.0
    f._history_channels = lambda: video("Video aus einem Kanal des Verlaufs", "kanal_verlauf")
    f.run_once(); f.run_once()
    pruefe("Verlauf: höchstens alle 10 Minuten angepasst", len(angepasst) == 2)
    f._history_channels = lambda: None
    del f._neue_themen
    f._themen_geprueft = 0.0
    themenwuchs.pruefen = lambda: {"label": "Probe", "id": "probe"}
    f._angepasst = 0.0
    f.run_once()
    pruefe("neues Thema: Programm angepasst", len(angepasst) == 3)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, x in ergebnisse if x)
print(f"\n{ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

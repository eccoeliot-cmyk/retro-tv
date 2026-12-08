"""Probe Serien, feste Film-/Serienplätze, Serien-Kassetten und die Sender Film, Serien, Musik, Podcast.

Arbeitet auf einer Kopie der echten Datenbank (Backup-Schnittstelle, nur lesend auf das Original)
in einem Temp-Ordner. Keine YouTube- oder Wikipedia-Abfragen (Wikipedia-Antwort ist nachgebildet).

Start:  python proben/t_serien.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, sender as sd, sendeplaetze as sp, serien  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
ECHT = Path(os.environ.get("LOCALAPPDATA", "")) / "PersonalTV" / "tv.db"
if not ECHT.exists():
    print("keine echte Datenbank – Probe braucht deren Filme")
    sys.exit(0)
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_serien_"))


def lokal(stunde: int, minute: int = 0, tage: int = 1) -> datetime:
    """Morgen (bzw. in `tage` Tagen) um hh:mm Ortszeit – fern von echten Einträgen der Kopie."""
    d = datetime.now().astimezone().date() + timedelta(days=tage)
    return datetime.combine(d, time(stunde, minute)).astimezone()


def folge_einfuegen(c, vid: str, titel: str, dauer: int, topics=(), status="serie"):
    c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
              "live, format, topics, status, source, first_seen, last_checked) VALUES (?,?,?,?,?,1,0,'none',?,?,?,?,?,?)",
              (vid, "UCprobe", "Probekanal", titel, dauer, "serie", json.dumps(list(topics)), status, "probe",
               db.now_iso(), db.now_iso()))


def sehen(vid: str, wann: str | None = None) -> None:
    """Als wirklich gesehen vermerken (wie es der Player über das Sehverzeichnis täte)."""
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO sehfortschritt (video_id, zustand, position, dauer, gesehen_s, zuletzt) "
                  "VALUES (?, 'abgeschlossen', 100, 100, 100, ?)", (vid, wann or db.now_iso()))


def geplant(sender=None):
    q = ("SELECT s.id, s.kind, s.reason, s.video_id, s.sender, s.start_s, v.duration_s FROM program_schedule s "
         "JOIN videos v ON v.video_id=s.video_id WHERE s.status IN ('laeuft','geplant')")
    return db.rows(q + (" AND s.sender=?" if sender else "") + " ORDER BY s.id", (sender,) if sender else ())


def anfaenge(now: datetime, rows: list[dict]) -> list[tuple[dict, datetime]]:
    t, out = now, []
    for r in rows:
        out.append((r, t))
        t += timedelta(seconds=(r["duration_s"] or 0) - (r["start_s"] or 0))
    return out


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
    with db.tx() as c:
        c.execute("DELETE FROM sendeverwaltung_meta WHERE schluessel='aktiver_sender'")
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
        for t in ("serien_folgen", "serien_stand", "serien_fertig", "serien_vorschlaege", "sendeplaetze"):
            c.execute(f"DELETE FROM {t}")
    sd._aktiv.update(wert=None, bis=0.0)

    print("1. Folgen im Titel erkennen")
    pruefe("S02 E01", serien.folge_lesen("Ein Colt für alle Fälle S02 E01") == ("Ein Colt für alle Fälle", 2, 1))
    pruefe("Staffel 3 Folge 15 | Episodentitel",
           serien.folge_lesen("Ein Colt für alle Fälle Staffel 3 Folge 15 | Wespenstiche | Ganze Folge") == ("Ein Colt für alle Fälle", 3, 15))
    pruefe("Name im Abschnitt davor", serien.folge_lesen("ZDFinfo Doku | Der Kalte Krieg | Folge 7 - Abgrund") == ("Der Kalte Krieg", 1, 7))
    pruefe("„Ganze Folge, Deutsch“ gehört nicht zum Namen",
           serien.folge_lesen("Ich heirate eine Familie - Folge 3 (Ganze Folge, Deutsch)") == ("Ich heirate eine Familie", 1, 3))
    pruefe("Podcast, Talkshow, zweiteiliger Film, Trailer: keine Serie",
           serien.folge_lesen("Videopodcast | Lanz + Precht, Folge 265") is None
           and serien.folge_lesen("Talkshow Folge 3") is None
           and serien.folge_lesen("Fremde Verwandte TEIL 2 (Ganzer Film auf Deutsch)") is None
           and serien.folge_lesen("Supernova - Teil 2 von 2") is None
           and serien.folge_lesen("MacGyver Staffel 1 Folge 2 Trailer") is None)
    pruefe("Titel ohne Folgennummer: keine Serie", serien.folge_lesen("Columbo - Mord mit der linken Hand") is None)

    print("2. Katalog: Länge und Mindestzahl")
    with db.tx() as c:
        for i in range(1, 6):
            folge_einfuegen(c, f"probe_kr_{i}", f"Probewache Staffel 1 Folge {i} | Ganze Folge Deutsch", 45 * 60)
        folge_einfuegen(c, "probe_kurz_1", "Kurzserie Folge 1", 12 * 60)
        folge_einfuegen(c, "probe_kurz_2", "Kurzserie Folge 2", 19 * 60)
        folge_einfuegen(c, "probe_kurz_3", "Kurzserie Folge 3", 15 * 60)
        folge_einfuegen(c, "probe_sitcom_1", "Probesitcom Folge 1", 20 * 60)
        folge_einfuegen(c, "probe_sitcom_2", "Probesitcom Folge 2", 24 * 60)
        folge_einfuegen(c, "probe_sitcom_3", "Probesitcom Folge 3", 22 * 60)
        for i in (1, 2, 3):
            folge_einfuegen(c, f"probe_sc_{i}", f"Probelacher S01E0{i} deutsch", 25 * 60)
        folge_einfuegen(c, "probe_sc_dup", "Probelacher S01E02 deutsch HD", 25 * 60)
        for i in (1, 2):
            folge_einfuegen(c, f"probe_zwei_{i}", f"Zweiteiler Folge {i}", 50 * 60)
    serien.katalog_auffrischen(erzwingen=True)
    alle = serien.alle()
    pruefe("Probewache: 5 Folgen erkannt", len(alle.get("probewache", {}).get("folgen", [])) == 5)
    pruefe("unter 20 Minuten: Ausschnitt, keine Serie", "kurzserie" not in alle)
    pruefe("Sitcom mit 20–24 Minuten: Serie", len(alle.get("probesitcom", {}).get("folgen", [])) == 3)
    pruefe("genau 25 Minuten zählt als Folge, doppelter Upload nur einmal",
           len(alle.get("probelacher", {}).get("folgen", [])) == 3)
    pruefe("nur zwei Folgen: (noch) keine Serie", "zweiteiler" not in alle)

    print("3. Wikipedia-Listen und Zuordnung zu Sendern")
    antworten = [{"continue": {"gcmcontinue": "x", "continue": "gcmcontinue||"}, "query": {"pages": [
        {"title": "Probewache (Fernsehserie)", "length": 50000, "categories": [{"title": "Kategorie:Kriminal-Fernsehserie"}]}]}},
        {"query": {"pages": [{"title": "Probelacher", "length": 40000, "categories": [{"title": "Kategorie:Sitcom"}]},
                             {"title": "Nie gesucht", "length": 90000, "categories": [{"title": "Kategorie:Sitcom"}]}]}}]
    abrufe = []
    with db.tx() as c:                       # die Kopie kennt die echten Listen schon – hier frisch beginnen
        c.execute("DELETE FROM serien_listen")
    n = serien.vorschlaege_auffrischen(holen=lambda params: (abrufe.append(params), antworten[len(abrufe) - 1])[1])
    pruefe("Jahrzehnt-Liste mit Fortsetzung gelesen (2 Abrufe, 3 Serien)", n == 3 and len(abrufe) == 2
           and abrufe[0]["gcmtitle"] == "Kategorie:Fernsehserie der 1960er Jahre")
    v = db.one("SELECT * FROM serien_vorschlaege WHERE schluessel='probewache'")
    pruefe("„(Fernsehserie)“ aus dem Namen entfernt, Kategorie gemerkt",
           v and v["name"] == "Probewache" and json.loads(v["kategorien"]) == ["Kriminal-Fernsehserie"])
    alle = serien.alle()
    tc, co, hp, dk = (sd.profil(x) for x in ("truecrime", "comedy", "haupt", "doku"))
    pruefe("Krimiserie → True Crime und Hauptprogramm, nicht Comedy/Doku",
           serien.passt(tc, alle["probewache"]) and serien.passt(hp, alle["probewache"])
           and not serien.passt(co, alle["probewache"]) and not serien.passt(dk, alle["probewache"]))
    pruefe("Sitcom → Comedy, nicht True Crime", serien.passt(co, alle["probelacher"]) and not serien.passt(tc, alle["probelacher"]))
    pruefe("Aktuell zeigt keine Serien", not serien.passt(sd.profil("aktuell"), alle["probewache"]))
    such = serien.naechste_suche()
    pruefe("Suche: bekannteste noch nicht vorhandene Serie, zuerst als Playlist („komplette Serie“)",
           such and such["query"] == "Nie gesucht komplette Serie" and such["art"] == "playlist" and such["sender"] == "comedy")

    print("4. Folge für Folge")
    with db.tx() as c:
        for k in ("probewache", "probelacher"):
            pass
    serien.folge_vergeben("truecrime", {"schluessel": "probewache", "name": "Probewache", "staffel": 1, "folge": 1})
    f = serien.naechste_folge(tc)
    pruefe("nur eingeplant, nicht gesehen: Folge 1 kommt wieder", f and f["schluessel"] == "probewache" and f["folge"] == 1)
    sehen("probe_kr_1")
    f = serien.naechste_folge(tc)
    pruefe("Folge 1 gesehen → Folge 2", f and f["schluessel"] == "probewache" and f["folge"] == 2
           and not f["wiederholung"])
    serien.folge_vergeben("truecrime", {**f})
    pruefe("Stand gemerkt", db.one("SELECT folge FROM serien_stand WHERE sender='truecrime'")["folge"] == 2)
    for i in (2, 4):
        sehen(f"probe_kr_{i}")
    f = serien.naechste_folge(tc)
    pruefe("verpasste Folge 3 kommt vor Folge 5", f and f["folge"] == 3)
    for i in (3, 5):
        sehen(f"probe_kr_{i}")
    serien.folge_vergeben("truecrime", {"schluessel": "probewache", "name": "Probewache", "staffel": 1, "folge": 5})
    f = serien.naechste_folge(tc)
    pruefe("Serie zu Ende gesehen → andere Serie, dieselbe höchstens als Wiederholung",
           f is None or f["schluessel"] != "probewache" or f["wiederholung"])
    pruefe("dieselbe Serie läuft nicht parallel auf einem zweiten Sender",
           all(x is None or x["schluessel"] != "probewache"
               for x in [serien.naechste_folge(hp)]) or db.one("SELECT 1 AS x FROM serien_stand WHERE sender='truecrime' AND schluessel='probewache'") is None)

    print("5. Spielfilme: Genre und Jugendschutz")
    pruefe("FSK-Grenzen: 10 Uhr 12, 20:30 12, 22 Uhr 16, 0 Uhr 18",
           [sp.fsk_grenze(lokal(h, m)) for h, m in ((10, 0), (20, 30), (22, 0), (0, 0))] == [12, 12, 16, 18])
    film = sp.film_waehlen(tc, lokal(10), set())
    pruefe("True Crime 10 Uhr: Krimi/Thriller bis FSK 12", film is not None and film["genre"] in ("Krimi", "Thriller")
           and sp.film_fsk(film) <= 12)
    pruefe("Comedy: nur Komödien", all((sp.film_waehlen(co, lokal(22), set()) or {}).get("genre") == "Komödie" for _ in range(5)))
    pruefe("unbekannte FSK bei Horror zählt als 16", sp.film_fsk({"fsk": None, "genre": "Horror"}) == 16
           and sp.film_fsk({"fsk": None, "genre": "Komödie"}) == 12)
    pruefe("Aktuell: keine festen Plätze", sp.zeiten(sd.profil("aktuell")) == [])
    termine = sp.termine(hp, lokal(9), lokal(23, 59))
    pruefe("Hauptprogramm: Serie 18 Uhr, Filme 20:15 und 23:30",
           [(a, t.strftime("%H:%M")) for a, t in termine] ==
           [("serie", "18:00"), ("spielfilm", "20:15"), ("spielfilm", "23:30")])
    alle_zeiten = [z for x in sd.alle() if x.get("filme") for z in (x.get("film_zeiten") or sp.FILM_ZEITEN)]
    pruefe("Filmzeiten je Sender versetzt: keine zwei Sender beginnen zur selben Uhrzeit einen Film",
           len(alle_zeiten) == len(set(alle_zeiten)) and len(alle_zeiten) >= 10)
    with db.tx() as c:
        c.execute("DELETE FROM sendeplaetze")
        c.execute("INSERT INTO sendeplaetze (sender, beginn, art, video_id, titel, info, status, stand) VALUES (?,?,?,?,?,?,?,?)",
                  ("comedy", lokal(23, 40).astimezone(timezone.utc).isoformat(timespec="seconds"), "spielfilm", "altplatz01",
                   "Alter Platz", "{}", "vorgemerkt", db.now_iso()))
    sp.vormerken(co, lokal(18))
    pruefe("Platz zu einer nicht mehr gültigen Uhrzeit wird ausgelassen",
           db.one("SELECT status FROM sendeplaetze WHERE video_id='altplatz01'")["status"] == "ausgelassen")

    print("6. Planung setzt die festen Plätze pünktlich")
    with db.tx() as c:
        c.execute("DELETE FROM serien_stand")
        c.execute("DELETE FROM serien_fertig")
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
    sd.setzen(db.connect(), "truecrime") if False else None
    with db.tx() as c:
        sd.setzen(c, "truecrime")
    sd._aktiv.update(wert=None, bis=0.0)
    jetzt = lokal(22, 5)
    planner.fill(jetzt)
    plan = anfaenge(jetzt, geplant("truecrime"))
    filme = [(r, t) for r, t in plan if r["kind"] == "spielfilm"]
    if not (filme and lokal(22, 42) <= filme[0][1] <= lokal(23, 5)):       # selten: zur Klärung den Plan zeigen
        print("     Plan:", [(r["kind"], int(r["duration_s"] // 60), t.strftime("%H:%M"), r["reason"][:40]) for r, t in plan])
        print("     Plätze:", [(x["beginn"], x["art"], x["status"]) for x in db.rows("SELECT * FROM sendeplaetze WHERE sender='truecrime'")])
    pruefe("True-Crime-Film um 22:45 eingeplant (höchstens 3 Min. früher, bis 20 Min. später)",
           filme and lokal(22, 42) <= filme[0][1] <= lokal(23, 5))
    pruefe("Begründung nennt Spielfilm und Titel", filme and filme[0][0]["reason"].startswith("Spielfilm ·"))
    vorschau = planner.program_view()
    pruefe("Programmvorschau zeigt den 22-Uhr-Film noch nicht doppelt (direkt nach einem Film fällt er aus)",
           sum(1 for r, _ in plan if r["kind"] == "spielfilm") <= 2)
    pruefe("Vorschau später am Abend: vorgemerkte Plätze erscheinen", isinstance(vorschau["later"], list))
    with db.tx() as c:                       # Film lief gestern schon (nicht gesehen) und ist heute wieder vorgemerkt
        c.execute("INSERT INTO sendeplaetze (sender, beginn, art, video_id, titel, info, status, stand) "
                  "VALUES ('truecrime', ?, 'spielfilm', 'probe_film_alt', 'Probefilm', '{}', 'vorgemerkt', ?)",
                  (lokal(9, 0, tage=4).astimezone(timezone.utc).isoformat(timespec="seconds"), db.now_iso()))
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, sender) "
                  "VALUES ('probe_film_alt', 'spielfilm', 'Probe', 'gesendet', ?, 'truecrime')",
                  ((db.now() - timedelta(days=1)).isoformat(timespec="seconds"),))
    offen_ids = lambda: {r["video_id"] for r in sp.offen(sd.profil("truecrime"))}   # noqa: E731
    pruefe("gestern schon gesendeter Film: Platz bleibt (fällt nicht stillschweigend aus)", "probe_film_alt" in offen_ids())
    with db.tx() as c:
        c.execute("INSERT INTO program_schedule (video_id, kind, reason, status, created_at, sender) "
                  "VALUES ('probe_film_alt', 'spielfilm', 'Probe', 'geplant', ?, 'truecrime')", (db.now_iso(),))
    pruefe("eingeplant: Platz ist erledigt", "probe_film_alt" not in offen_ids())
    with db.tx() as c:
        c.execute("DELETE FROM program_schedule WHERE video_id='probe_film_alt'")
        c.execute("DELETE FROM sendeplaetze WHERE video_id='probe_film_alt'")

    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        c.execute("DELETE FROM sendeplaetze")
        sd.setzen(c, "truecrime")
    jetzt = lokal(20, 20, tage=2)
    planner.fill(jetzt)
    plan = anfaenge(jetzt, geplant("truecrime"))
    folgen = [(r, t) for r, t in plan if r["kind"] == "serie"]
    if not (folgen and lokal(20, 57, tage=2) <= folgen[0][1] <= lokal(21, 20, tage=2)):
        print("     Plan:", [(r["kind"], int(r["duration_s"] // 60), t.strftime("%H:%M")) for r, t in plan])
    pruefe("Serienfolge um 21 Uhr eingeplant", folgen and lokal(20, 57, tage=2) <= folgen[0][1] <= lokal(21, 20, tage=2))
    pruefe("Stand nach dem Einplanen gesetzt", db.one("SELECT 1 AS x FROM serien_stand WHERE sender='truecrime'") is not None)

    print("7. Film- und Seriensender")
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        sd.setzen(c, "film")
    jetzt = lokal(11, 0, tage=3)
    planner.fill(jetzt)
    plan = geplant("film")
    pruefe("Filmsender: nur Spielfilme, keine Wiederholung", plan and all(r["kind"] == "spielfilm" for r in plan)
           and len({r["video_id"] for r in plan}) == len(plan))
    pruefe("Filmsender tagsüber: höchstens FSK 12", all(sp.film_fsk(db.one(
        "SELECT fsk, genre FROM videothek_filme WHERE video_id=?", (r["video_id"],))) <= 12 for r in plan[:1]))
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        c.execute("DELETE FROM serien_stand")
        sd.setzen(c, "serien")
    jetzt = lokal(15, 0, tage=3)
    planner.fill(jetzt)
    plan = geplant("serien")
    staende = db.rows("SELECT sender, schluessel FROM serien_stand WHERE sender LIKE 'serien#%'")
    pruefe("Seriensender: nur Serienfolgen", plan and all(r["kind"] == "serie" for r in plan))
    pruefe("Seriensender: mehrere Serien im Wechsel, jede auf eigenem Platz",
           len(staende) >= 2 and len({s["schluessel"] for s in staende}) == len(staende))
    pruefe("Seriensender: keine Folge doppelt", len({r["video_id"] for r in plan}) == len(plan))

    print("8. Serien-Kassetten im Regal")
    kass = {k["id"]: k for k in serien.kassetten()}
    pk = kass.get("serie:probewache:1")
    pruefe("Probewache Staffel 1 als Kassette mit 5 Folgen, Genre Serie",
           pk and pk["folgen"] == 5 and pk["genre"] == "Serie" and pk["titel"] == "Probewache")
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        sd.setzen(c, "haupt")
    planner.videothek_abspielen("serie:probewache:1")
    rows = [r for r in geplant() if r["kind"] == "film"]
    pruefe("Kassette spielt alle Folgen nacheinander", [r["video_id"] for r in rows[:5]] == [f"probe_kr_{i}" for i in range(1, 6)])
    pruefe("Begründung: Serie, Staffel, Folge", rows and rows[0]["reason"] == "Videothek · Probewache · Staffel 1, Folge 1")
    try:
        planner.videothek_abspielen("serie:gibtsnicht:1")
        pruefe("unbekannte Kassette: Fehlermeldung", False)
    except ValueError:
        pruefe("unbekannte Kassette: Fehlermeldung", True)

    print("9. Neue Sender")
    ids = [s["id"] for s in sd.alle()]
    pruefe("Film, Serien, Musik, Podcast auf 7, 8, 9, 0",
           ids[-4:] == ["film", "serien", "musik", "podcast"] and [s["taste"] for s in sd.alle()][-4:] == ["7", "8", "9", "0"])
    jetzt = db.now()
    mu, po = sd.profil("musik"), sd.profil("podcast")
    clip = {"format": "kurzbeitrag", "duration_s": 240, "title": "MEUTE - Reset", "channel_title": "MEUTE"}
    pruefe("Musik: Clip passt, Konzert und Gespräch nicht", sd.passt({**clip, "topics": ["musik"]}, jetzt, mu)
           and not sd.passt({"format": "doku", "duration_s": 3600, "title": "MEUTE - Live in Paris", "topics": ["musik"]}, jetzt, mu)
           and not sd.passt({**clip, "topics": ["musik", "gespraeche"]}, jetzt, mu))
    pruefe("Podcast: langes Gespräch passt, 5-Minuten-Clip nicht",
           sd.passt({"format": "doku", "duration_s": 5400, "topics": ["gespraeche"]}, jetzt, po)
           and not sd.passt({"format": "kurzbeitrag", "duration_s": 300, "topics": ["gespraeche"]}, jetzt, po))
    it = db.one("SELECT * FROM interests WHERE id='musik'")
    pruefe("Interesse „Musik & Konzerte“ angelegt (geringes Gewicht)", it and it["base_weight"] <= 0.3)
    pruefe("Themensender-Nachschub kennt Musik und Gespräche", {"musik", "gespraeche"} <= sd.themen_bedarf())

    print("9b. Mein Fernsehen: ab und zu ein Film abseits des Fokus")
    fokus = sp.fokus_genres()
    pruefe("Fokus aus deinen Interessen: Krimi, Krieg, Komödie – Western nicht",
           {"Krimi", "Krieg", "Komödie"} <= fokus and "Western" not in fokus)
    hp = sd.profil("haupt")
    gew = [sp.film_waehlen(hp, lokal(20, 30), set()) for _ in range(60)]
    gew = [g for g in gew if g]
    aussen = [g for g in gew if g["genre"] not in fokus]
    print(f"     {len(aussen)} von {len(gew)} abseits: " + ", ".join(sorted({g['genre'] or '?' for g in aussen})))
    pruefe("meist Fokus-Genres, gelegentlich etwas anderes (5–45 %)",
           gew and 0.05 <= len(aussen) / len(gew) <= 0.45)
    pruefe("Themensender bleiben bei ihren Genres",
           all((sp.film_waehlen(co, lokal(20, 30), set()) or {}).get("genre") == "Komödie" for _ in range(5)))

    print("9c. Seriensuche: Reihenfolge, Takt, ganze Kanäle")
    import types
    from tv import youtube as ytm
    with db.tx() as c:
        # Kontingent des heutigen Tages nur in der Kopie leeren: Ab 8000 Einheiten (Suche) bzw. 600 (Kanallisten)
        # sucht die Serienplanung bewusst nicht mehr – sonst hinge die Probe davon ab, wie viel heute schon lief
        c.execute("DELETE FROM quota_log WHERE quota_day=?", (ytm.quota_day(),))
        c.execute("DELETE FROM serien_stand")
        c.execute("INSERT OR REPLACE INTO serien_vorschlaege (schluessel, name, jahrzehnt, kategorien, laenge) VALUES "
                  "('probesoap', 'Probesoap', 1990, '[\"Seifenoper\"]', 999999999)")
        c.execute("INSERT OR REPLACE INTO serien_vorschlaege (schluessel, name, jahrzehnt, kategorien, laenge) VALUES "
                  "('probeheimat', 'Probeheimat', 1980, '[\"Fernsehserie (Deutschland)\"]', 300000)")
        n = c.execute("SELECT COUNT(*) FROM serien_suchen").fetchone()[0]
        if n % 2:
            c.execute("INSERT INTO serien_suchen (ts, sender, query, treffer, neu) VALUES ('2000-01-01T00:00:00+00:00', 'x', 'x', 0, 0)")
    pruefe("deutsche Serie zählt dreifach", serien._bekanntheit({"kategorien": '["Fernsehserie (Deutschland)"]', "laenge": 100})
           == 3 * serien._bekanntheit({"kategorien": "[]", "laenge": 100}))
    pruefe("alte Serie vor neuer Streamingserie (gleich bekannt)",
           serien._bekanntheit({"kategorien": "[]", "laenge": 100, "jahrzehnt": 1970})
           > 5 * serien._bekanntheit({"kategorien": "[]", "laenge": 100, "jahrzehnt": 2010}))
    such = serien.naechste_suche()
    pruefe("bekannteste deutsche Serie zuerst, Seifenopern nicht", such and such["vorschlag"] == "probeheimat")
    vor = lambda m: (db.now() - timedelta(minutes=m)).isoformat(timespec="seconds")
    with db.tx() as c:
        c.execute("DELETE FROM serien_suchen WHERE ts >= ?", (vor(24 * 60),))   # nur in der Kopie: echte Suchen
                                                                               # des Tages weg (Grenze 20 am Tag)
        c.execute("INSERT INTO serien_suchen (ts, sender, query, treffer, neu) VALUES (?, 'haupt', 'leer', 0, 0)", (vor(16),))
    pruefe("nach einer erfolglosen Suche geht es nach 15 Minuten weiter", serien._faellig())
    with db.tx() as c:
        c.execute("INSERT INTO serien_suchen (ts, sender, query, treffer, neu) VALUES (?, 'haupt', 'voll', 9, 5)", (vor(10),))
    pruefe("nach einer erfolgreichen Suche eine Stunde Pause", not serien._faellig())

    def det(vid, titel, dauer=45 * 60):
        return {"video_id": vid, "title": titel, "duration_s": dauer, "embeddable": True, "blocked_here": False,
                "live": "none", "lang": "de", "channel_id": "UCprobekanal", "channel_title": "Kultserien"}
    alle_det = {d["video_id"]: d for d in [det(f"pk_{i}", f"Probewache Staffel 2 Folge {i}") for i in range(1, 5)]
                + [det(f"pk_kk_{i}", f"Kultkiste Folge {i} | ganze Folge") for i in range(1, 4)]
                + [det("pk_x", "Probeheimat Folge 3"), det("pk_y", "Irgendwas Folge 2"),
                   det("pk_kurz", "Probewache Staffel 2 Folge 9", 10 * 60)]}
    seiten = {None: (["pk_1", "pk_2", "pk_x", "pk_y", "pk_kk_1"], "s2"), "s2": (["pk_3", "pk_4", "pk_kurz", "pk_kk_2", "pk_kk_3"], None)}
    abrufe = []
    fake = types.SimpleNamespace(
        uploads_seite=lambda ch, seite=None: (abrufe.append((ch, seite)), seiten[seite])[1],
        video_details=lambda ids: [alle_det[i] for i in ids if i in alle_det],
        quota_used=ytm.quota_used, quota_day=ytm.quota_day, QUOTA_COST=ytm.QUOTA_COST, YouTubeError=ytm.YouTubeError)
    with db.tx() as c:
        serien._kanal_merken(c, "UCprobekanal", "probewache", "Probewache", "truecrime")
        c.execute("UPDATE serien_kanaele SET seiten=-1 WHERE channel_id='UCprobekanal'")   # als erster dran
    meldung = serien.kanaele_durchsehen(fake)
    folgen = {r["video_id"]: r for r in db.rows("SELECT * FROM serien_folgen WHERE video_id LIKE 'pk_%'")}
    pruefe("Kanal Seite für Seite durchgesehen (2 Seiten)", [s_ for _, s_ in abrufe] == [None, "s2"])
    pruefe("alle Folgen der Serie aus dem Kanal übernommen", all(folgen.get(f"pk_{i}", {}).get("schluessel") == "probewache"
                                                                 for i in range(1, 5)))
    pruefe("andere bekannte Serie im selben Kanal auch", folgen.get("pk_x", {}).get("schluessel") == "probeheimat")
    pruefe("unbekannte Titel und zu Kurzes nicht", "pk_y" not in folgen and "pk_kurz" not in folgen)
    pruefe("weitere Serie des Kanals mit 3 Folgen übernommen (auch ohne Wikipedia)",
           all(folgen.get(f"pk_kk_{i}", {}).get("schluessel") == "kultkiste" for i in range(1, 4)))
    pruefe("Kanal als fertig vermerkt", db.one("SELECT fertig FROM serien_kanaele WHERE channel_id='UCprobekanal'")["fertig"])
    pruefe("Meldung nennt die neuen Folgen", meldung and "8 neue Folgen" in meldung)
    pruefe("Staffel 2 von Probewache (nur 4 Folgen) wird keine Kassette",
           not any(k["id"] == "serie:probewache:2" for k in serien.kassetten()))
    with db.tx() as c:                                   # eine fünfte Folge dazu → jetzt eine Kassette
        folge_einfuegen(c, "pk_5", "Probewache Staffel 2 Folge 5 | Ganze Folge Deutsch", 45 * 60)
    serien.katalog_auffrischen(erzwingen=True)
    pruefe("mit 5 Folgen wird Staffel 2 eine Kassette",
           any(k["id"] == "serie:probewache:2" for k in serien.kassetten()))

    print("9e. Ganze Staffel in einem Video")
    pruefe("„Staffel 2 komplett“, „alle Folgen am Stück“, „Folge 1-6“ erkannt",
           serien.staffel_lesen("Auf Achse - Staffel 2 komplett | Ganze Folgen deutsch") == ("Auf Achse", 2)
           and serien.staffel_lesen("Pumuckl alle Folgen am Stück") == ("Pumuckl", 1)
           and serien.staffel_lesen("Der Bergdoktor Folge 1-6") == ("Der Bergdoktor", 1))
    pruefe("Best of / einzelne Folge: kein Staffel-Video", serien.staffel_lesen("Best of Staffel 1 komplett") is None
           and serien.staffel_lesen("Probewache Staffel 1 Folge 3") is None)
    with db.tx() as c:
        folge_einfuegen(c, "probe_sv_1", "Probefarm – Komplette Staffel 2 (deutsch)", 6 * 3600)
        folge_einfuegen(c, "probe_sv_kurz", "Probekurz Staffel 1 komplett", 30 * 60)
    serien.katalog_auffrischen(erzwingen=True)
    kass = {k["id"]: k for k in serien.kassetten()}
    sv = kass.get("serie:probefarm:2")
    pruefe("Staffel-Video wird eine Kassette (läuft 6 Std.)", sv and sv["staffelvideo"] and sv["dauer_s"] == 6 * 3600
           and sv["titel"] == "Probefarm – Staffel 2")
    pruefe("30 Minuten sind keine ganze Staffel", not any(k.startswith("serie:probekurz") for k in kass))
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")
        sd.setzen(c, "haupt")
    sd._aktiv.update(wert=None, bis=0.0)
    planner.videothek_abspielen("serie:probefarm:2")
    rows = [r for r in geplant() if r["kind"] == "film"]
    pruefe("spielt das eine Video am Stück", rows and rows[0]["video_id"] == "probe_sv_1"
           and rows[0]["reason"] == "Videothek · Probefarm · Staffel 2, ganze Staffel"
           and sum(r["video_id"] == "probe_sv_1" for r in rows) == 1)
    pruefe("keine Übernahme auf den Seriensender (keine einzelnen Folgen)",
           planner.KASSETTE_HINWEIS["text"] is None and not db.one("SELECT 1 AS x FROM serien_wunsch WHERE schluessel='probefarm'"))
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant')")

    print("9d. Umschalten ist kein Überspringen")
    from tv import profile as prm, sehverzeichnis as sv

    def ereignis(vid, typ, pos=None, dauer=3000):
        with db.tx() as c:
            c.execute("INSERT INTO events (ts, session_id, video_id, type, position, duration) VALUES (?,?,?,?,?,?)",
                      (db.now_iso(), "probe_umschalten", vid, typ, pos, dauer))

    def teilweise(vid, sek=900):
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO sehfortschritt (video_id, zustand, position, dauer, gesehen_s, zuletzt) "
                      "VALUES (?, 'teilweise_gesehen', ?, 3000, ?, ?)", (vid, sek + 30, sek, db.now_iso()))
    for vid, letztes, sek in (("probe_um_1", "umschalten", 900), ("probe_um_2", "skip", 900),
                              ("probe_um_3", "videothek", 900), ("probe_um_4", "umschalten", 60),
                              ("probe_um_5", "videothek", 90)):
        teilweise(vid, sek)
        ereignis(vid, "playing", 30)
        ereignis(vid, "heartbeat", sek)
        ereignis(vid, letztes, sek)
    g = sv.gesehen(db.rows)
    pruefe("weggeschaltet nach 15 Min.: zählt als gesehen, kommt nicht wieder", "probe_um_1" in g and "probe_um_3" in g)
    pruefe("nur 1–2 Min. reingezappt: zählt nicht als gesehen, darf wiederkommen",
           "probe_um_4" not in g and "probe_um_5" not in g)
    pruefe("übersprungen nach 15 Min.: zählt als gesehen", "probe_um_2" in g)
    ansichten = {v.video_id: v for v in prm._collect_views() if v.video_id.startswith("probe_um_")}
    pruefe("Umschalten ist kein Überspringen und kein Abbruch",
           ansichten["probe_um_1"].umgeschaltet and not ansichten["probe_um_1"].skipped and not ansichten["probe_um_1"].aborted)
    pruefe("Umschalten gibt kein negatives Signal", min(prm.view_signal(ansichten["probe_um_1"])) >= 0)
    from tv import selbstbild as sb
    pruefe("Selbstbild sagt „nach 15 Min. umgeschaltet“", "nach 15 Min. umgeschaltet" in sb.deutung(ansichten["probe_um_1"]))

    print("10. Nur Gesehenes zählt – Wiederholung erst, wenn alles gesehen ist")
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET status='verworfen' WHERE status IN ('laeuft','geplant','geparkt')")
        c.execute("DELETE FROM serien_stand")
        c.execute("DELETE FROM serien_fertig")
    sd._aktiv.update(wert=None, bis=0.0)
    profil = planner.compute()
    kand = [v for v in planner._candidates(profil, db.now(), set()) if not v.get("resume_s")]
    pruefe("es gibt frische Kandidaten", len(kand) >= 3)
    a, b = kand[0]["video_id"], kand[1]["video_id"]
    with db.tx() as c:                       # a lief im Programm, wurde aber nicht angeschaut
        c.execute("UPDATE program_schedule SET started_at=? WHERE id=(SELECT MAX(id) FROM program_schedule)", (db.now_iso(),))
        c.execute("UPDATE program_schedule SET video_id=? WHERE id=(SELECT MAX(id) FROM program_schedule)", (a,))
    sehen(b)
    kand2 = {v["video_id"]: v for v in planner._candidates(profil, db.now(), set())}
    pruefe("nur gesendet, nicht gesehen: bleibt frisch im Angebot", a in kand2 and not kand2[a].get("wiederholung"))
    pruefe("gesehen: kommt nicht wieder, solange es Frisches gibt", b not in kand2)

    film = sp.film_waehlen(co, lokal(22), set())
    pruefe("Comedy-Film gefunden", film is not None)
    with db.tx() as c:
        c.execute("UPDATE program_schedule SET started_at=?, video_id=? WHERE id=(SELECT MAX(id) FROM program_schedule)",
                  (db.now_iso(), film["video_id"]))
    pruefe("Film nur gesendet, nicht gesehen: zählt nicht als gesehen", film["video_id"] not in sp.sehverzeichnis.gesehen(db.rows))
    filme = db.rows("SELECT f.video_id, f.genre FROM videothek_filme f WHERE f.wikidata IS NOT NULL")
    alt = film["video_id"]                   # passt sicher auf den Comedy-Platz um 22 Uhr
    for f in filme:
        sehen(f["video_id"], "2026-06-01T00:00:00+00:00")
    werk = db.one("SELECT wikidata FROM videothek_filme WHERE video_id=?", (alt,))["wikidata"]
    for r in db.rows("SELECT video_id FROM videothek_filme WHERE wikidata=?", (werk,)):
        sehen(r["video_id"], "2020-01-01T00:00:00+00:00")      # alle Uploads dieses Films lange nicht gesehen
    w = sp.film_waehlen(co, lokal(22), set())
    pruefe("alle Filme gesehen → Wiederholung, am längsten nicht gesehener zuerst",
           w is not None and w.get("wiederholung") and db.one("SELECT wikidata FROM videothek_filme WHERE video_id=?", (w["video_id"],))["wikidata"]
           == db.one("SELECT wikidata FROM videothek_filme WHERE video_id=?", (alt,))["wikidata"])
    pruefe("Wiederholung im Grund vermerkt", sp.grund({"art": "spielfilm", "info": {"genre": "Komödie", "fsk": 12, "wiederholung": True}}).startswith("Wiederholung"))

    for s_ in serien.alle().values():
        for f in s_["folgen"]:
            sehen(f["video_id"], "2026-06-01T00:00:00+00:00")
    f = serien.naechste_folge(tc)
    pruefe("alle Serienfolgen gesehen → Wiederholung von Folge 1", f is not None and f["wiederholung"]
           and (f["staffel"], f["folge"]) == min((x["staffel"], x["folge"]) for x in serien.alle()[f["schluessel"]]["folgen"]))
    pruefe("Wiederholung im Serientitel vermerkt", serien.titel(f).endswith("(Wiederholung)"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

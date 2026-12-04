"""Probe Videothek (VHS-Regal, Vorspann, Trailer).

Arbeitet nur in einer Wegwerf-Datenbank; die echte Datenbank wird nicht berührt. Keine YouTube- und keine
Wikidata-Abfragen (Suche und Abruf werden durch Attrappen ersetzt).

Start:  python proben/t_videothek.py
"""

from __future__ import annotations

import time
from datetime import timedelta
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, planner, sendesteuerung as st, videothek as vt  # noqa: E402
_echte_config = vt.load_config
vt.load_config = lambda: {**_echte_config(), "tmdb_api_key": ""}  # Probe nie mit dem echten TMDB-Schlüssel

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


planner._verify_upcoming = lambda: None
tmp = Path(tempfile.mkdtemp(prefix="tv_probe_videothek_"))
n = [0]


def yt(titel, dauer, lang="de", **k):
    n[0] += 1
    d = {"video_id": f"y{n[0]:03d}", "title": titel, "duration_s": dauer, "embeddable": True, "blocked_here": False,
         "live": "none", "lang": lang, "channel_id": "K1", "channel_title": "Filmkanal", "description": "",
         "published_at": "2025-01-01T00:00:00Z", "views": 10, "thumbnail": "https://i.ytimg.com/vi/x/mqdefault.jpg"}
    d.update(k)
    return d


try:
    db.db_path = lambda: tmp / "v.db"
    db._initialized = False
    db.init()

    print("1. Erkennung")
    pruefe("Film: Hinweis, Länge, deutsch", vt.ist_film(yt("Der Stalker | Thriller | Ganzer Film Deutsch", 5400)))
    pruefe("Film, Länge, deutsch genügt (auch „Film“ nur in der Beschreibung)",
           vt.ist_film(yt("Casino (1995) – mit Robert De Niro", 9000, description="Kultfilm von Martin Scorsese"))
           and vt.ist_film(yt("Der Spielfilm des Jahres", 6000))
           and not vt.ist_film(yt("Casino (1995)", 9000))
           and not vt.ist_film(yt("Die Geschichte Roms", 6000, description="Dokumentarfilm über das alte Rom")))
    pruefe("kein Film: Doku, zu kurz, nur englisch",
           not vt.ist_film(yt("Dokumentarfilm ganzer Film deutsch", 5400))
           and not vt.ist_film(yt("Ganzer Film Deutsch", 1800))
           and not vt.ist_film(yt("Full Movie", 5400, lang="en")))
    pruefe("Vorspann mit FSK", vt.ist_vorspann(yt("VHS Vorspann FSK 16 – Freigegeben ab 16 Jahren", 95))
           and vt._fsk("VHS Intro FSK 16") == 16 and vt._fsk("Freigegeben ab 12 Jahren") == 12)
    pruefe("Trailer mit Jahr, ohne Fan-Machwerk", vt.ist_trailer(yt("Die Fantastischen Vier Trailer 1985 deutsch", 120))
           and not vt.ist_trailer(yt("Trailer 1985 deutsch fan made", 120)) and not vt.ist_trailer(yt("Trailer deutsch", 120)))
    pruefe("Titel bereinigt", vt.titel_bereinigen("Die Bestie (1987) | HORROR | Ganzer Film auf Deutsch") == "Die Bestie"
           and vt.titel_bereinigen("Ganzer Film Deutsch: Das Haus am See (Drama, 1995)") == "Das Haus am See"
           and vt.titel_bereinigen("Rambo: First Blood – Ganzer Film Deutsch HD") == "Rambo: First Blood"
           and vt.titel_bereinigen("Filmklassiker mit Robert De Niro: Casino (1995) in voller Länge") == "Casino"
           and vt.titel_bereinigen("Königreich der Himmel ganzer Film Deutsch 2005") == "Königreich der Himmel"
           and vt.titel_bereinigen("Psycho-Thriller mit Jake Gyllenhaal: Nightcrawler in voller Länge auf Deutsch") == "Nightcrawler"
           and vt.titel_bereinigen("Barbie: Die Prinzessinnen-Akademie 👑💖 I Ganzer Film I Barbie Deutsch") == "Barbie: Die Prinzessinnen-Akademie")
    pruefe("Tatort ohne „ganzer Film“, mit „Folge“", vt.ist_film(yt("Tatort - Reifezeugnis (1977)", 5400))
           and vt.ist_film(yt("Tatort Folge 233 – Reifezeugnis", 5400)) and vt.ist_film(yt("Polizeiruf 110: Der Fall Lisa", 5200))
           and not vt.ist_film(yt("Tatort Reifezeugnis Trailer", 5400)) and not vt.ist_film(yt("Tatort – Reifezeugnis", 1500)))
    pruefe("Tatort-Titel bereinigt", vt.titel_bereinigen("Tatort - Reifezeugnis (1977)") == "Reifezeugnis"
           and vt.titel_bereinigen("Tatort Folge 233 – Reifezeugnis") == "Reifezeugnis"
           and vt.titel_bereinigen("Tatort: Reifezeugnis | ganze Folge") == "Reifezeugnis"
           and vt.titel_bereinigen("Tatort Reifezeugnis 1977") == "Reifezeugnis")
    pruefe("Genre aus Text", vt.genre_aus_text("ACTION THRILLER ganzer Film") == "Thriller"
           and vt.genre_aus_text("Filmkomödie") == "Komödie")

    print("2. Aufnehmen")
    film_a = yt("Die Bestie (1987) | HORROR | Ganzer Film auf Deutsch", 5400)
    film_b = yt("Das Haus am See – Drama – ganzer Film deutsch", 6000)
    vor16 = yt("VHS Vorspann FSK 16 Freigegeben ab 16 Jahren", 90)
    vor12 = yt("VHS Intro FSK 12", 60)
    tr = [yt(f"Kinotrailer {j} deutsch", 130) for j in (1986, 1988, 1995, 1960)]
    rausch = yt("Katzenvideo lustig", 300)
    neu = vt.aufnehmen([film_a, film_b, vor16, vor12, *tr, rausch], "probe")
    pruefe("2 Filme, 2 Vorspänne, 4 Trailer, Rest ignoriert", neu == 8 and {k: vt.stand()[k] for k in ("filme", "mit_cover", "vorspann", "trailer", "erkannt")} ==
           {"filme": 2, "mit_cover": 0, "vorspann": 2, "trailer": 4, "erkannt": 0})
    pruefe("Beiwerk nicht im normalen Programm", db.one("SELECT COUNT(*) AS n FROM videos WHERE status='geeignet'")["n"] == 0)
    a = db.one("SELECT * FROM videothek_filme WHERE video_id=?", (film_a["video_id"],))
    pruefe("Film: Titel, Jahr, Genre, Link", a["titel"] == "Die Bestie" and a["jahr"] == 1987 and a["genre"] == "Horror"
           and a["link"].endswith(film_a["video_id"]))
    pruefe("nochmals aufnehmen: keine Doppel", vt.aufnehmen([film_a], "probe") == 0)

    print("3. Wikidata-Zuordnung (Attrappe)")
    kand = [{"id": "Q1", "label": "Die Bestie", "description": "Roman"},
            {"id": "Q2", "label": "Die Bestie", "description": "Film von 1974"},
            {"id": "Q3", "label": "Die Bestie", "description": "Film von 1988"}]

    def ent(klasse, jahr):
        return {"claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": klasse}}}}],
                           "P577": [{"mainsnak": {"datavalue": {"value": {"time": f"+{jahr}-01-01T00:00:00Z"}}}}]},
                "labels": {"de": {"value": "Die Bestie"}}}
    ents = {"Q1": ent("Q7725634", 1987), "Q2": ent("Q11424", 1974), "Q3": ent("Q11424", 1988)}
    t = vt.wikidata_treffer("Die Bestie", 1987, 5400, suche=lambda x: kand, holen=lambda ids: ents)
    pruefe("Jahr ±1 entscheidet, Roman und falsches Jahr verworfen", t and t["id"] == "Q3")
    ents["Q2"]["claims"]["P2047"] = [{"mainsnak": {"datavalue": {"value": {"amount": "+90"}}}}]
    t2 = vt.wikidata_treffer("Die Bestie", 2026, 5400, suche=lambda x: kand, holen=lambda ids: ents)
    pruefe("falsches Upload-Jahr: exakter Titel und passende Länge als Rückfall", t2 and t2["id"] == "Q2")
    pruefe("… aber nicht ohne passende Länge",
           vt.wikidata_treffer("Die Bestie", 2026, None, suche=lambda x: kand, holen=lambda ids: ents) is None)
    pruefe("Länge nur grob: gekürzte TV-Fassung (68 statt 90 min) und Langfassung (115 min) passen",
           vt.laenge_passt(68 * 60, 90) and vt.laenge_passt(115 * 60, 90) and vt.laenge_passt(86 * 60, 90))
    pruefe("… krasser Widerspruch nicht (Zusammenschnitt 50 min, Doppelfilm 180 min)",
           vt.laenge_passt(50 * 60, 90) is False and vt.laenge_passt(180 * 60, 90) is False
           and vt.laenge_passt(None, 90) is None)
    t3 = vt.wikidata_treffer("Die Bestie", 2026, 70 * 60, suche=lambda x: kand, holen=lambda ids: ents)
    pruefe("Rückfall auch mit geschnittener Fassung", t3 and t3["id"] == "Q2")
    pruefe("Jahr in Klammern gilt fest: kein Rückfall", vt.wikidata_treffer(
        "Die Bestie", 2026, 5400, suche=lambda x: kand, holen=lambda ids: ents, jahr_fest=True) is None)
    gesucht = []
    vt.wikidata_treffer("Reifezeugnis", 1977, 5400, suche=lambda x: gesucht.append(x) or [], holen=lambda ids: {},
                        zusatz="Tatort")
    pruefe("Reihe wird in Wikidata mitgesucht", gesucht == ["Reifezeugnis 1977 Tatort", "Reifezeugnis Tatort"])
    pruefe("Titelvergleich", vt._titel_passt("Nightcrawler", {"nightcrawler – jede nacht hat ihren preis"})
           and vt._titel_passt("Blood In Blood Out", {"blood in, blood out – verschworen auf leben und tod"})
           and not vt._titel_passt("Puls", {"heißblütig – kaltblütig", "body heat"})
           and vt._titel_passt("Die schmutzige Wahrheit", {"clean break – die schmutzige wahrheit"}, locker=True)
           and not vt._titel_passt("Die schmutzige Wahrheit", {"clean break – die schmutzige wahrheit"}))
    falsch = [{"id": "Q7", "label": "", "description": "Film"}]
    ents7 = {"Q7": {"claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q11424"}}}}],
                               "P2047": [{"mainsnak": {"datavalue": {"value": {"amount": "+98"}}}}]},
                    "labels": {"de": {"value": "Heißblütig – Kaltblütig"}, "en": {"value": "Body Heat"}}}}
    pruefe("ohne Jahr: passende Länge allein reicht nicht", vt.wikidata_treffer(
        "Puls", None, 98 * 60, suche=lambda x: falsch, holen=lambda ids: ents7) is None)
    pruefe("ohne Jahr und Länge nur bei exaktem Titel", vt.wikidata_treffer("Bestie", None, None, suche=lambda x: kand,
                                                                          holen=lambda ids: ents) is None)

    print("4. Suchplan")
    p = vt.naechste_suche()
    pruefe("erst Filme, solange das Regal dünn ist", p["art"] == "film" and p["duration"] == "long")

    class Attrappe:
        YouTubeError = Exception
        gesucht: list = []

        @staticmethod
        def search_ids(q, *a):
            Attrappe.gesucht.append(q)
            return []

        @staticmethod
        def video_details(ids):
            return []
    vt.suchen(Attrappe)
    pruefe("Suche protokolliert, Begriff ruht danach", Attrappe.gesucht and vt.naechste_suche()["query"] != Attrappe.gesucht[0])
    pruefe("Abstand: keine zweite Suche sofort", vt.suchen(Attrappe) is None and len(Attrappe.gesucht) == 1)

    pruefe("über 100 Suchbegriffe, keiner doppelt", len(vt.FILM_SUCHEN) > 100 and len(set(vt.FILM_SUCHEN)) == len(vt.FILM_SUCHEN))
    with db.tx() as c:          # Regal gilt als gefüllt → einmal am Tag „neu hochgeladen“
        for i in range(20):
            c.execute("INSERT INTO videothek_filme (video_id, titel, aufgenommen) VALUES (?, ?, ?)",
                      (f"fuell{i}", f"Füllfilm {i}", db.now_iso()))
    pn = vt.naechste_suche()
    pruefe("Tagessuche nach neu Hochgeladenem", pn["order"] == "date" and pn["log"].startswith("neu:"))
    with db.tx() as c:
        c.execute("INSERT INTO videothek_suchen (ts, art, query) VALUES (?, 'film', ?)", (db.now_iso(), pn["log"]))
    pruefe("… höchstens einmal am Tag", vt.naechste_suche().get("order") is None)

    class Bekannt:
        YouTubeError = Exception
        abgerufen: list = []

        @staticmethod
        def search_ids(q, *a):
            return [film_a["video_id"], "ganzneu1"]

        @staticmethod
        def video_details(ids):
            Bekannt.abgerufen.extend(ids)
            return []
    with db.tx() as c:
        c.execute("DELETE FROM videothek_suchen")
    vt.suchen(Bekannt)
    pruefe("schon Abgespeichertes wird nicht erneut abgerufen", Bekannt.abgerufen == ["ganzneu1"])

    print("4b. Wünsche: erfolglose Regal-Suche → gezielt auf YouTube")
    w1, w2, w3 = vt.wunsch_merken("Hitchcock"), vt.wunsch_merken("hitchcock "), vt.wunsch_merken("ab")
    pruefe("Wunsch gemerkt, doppelt nicht, zu kurz nicht", w1 == {"gemerkt": True, "neu": True}
           and w2 == {"gemerkt": True, "neu": False} and not w3["gemerkt"])

    class Wunsch:
        YouTubeError = Exception
        gesucht: list = []

        @staticmethod
        def search_ids(q, *a):
            Wunsch.gesucht.append(q)
            return []

        @staticmethod
        def video_details(ids):
            return []
    with db.tx() as c:          # normale Suche lief gerade erst – der Wunsch darf trotzdem (kürzerer Abstand)
        c.execute("DELETE FROM videothek_suchen")
        c.execute("INSERT INTO videothek_suchen (ts, art, query) VALUES (?, 'film', 'x')",
                  ((db.now() - timedelta(minutes=20)).isoformat(timespec="seconds"),))
    vt.suchen(Wunsch)
    ww = db.one("SELECT versuche, letzte_suche FROM videothek_wuensche WHERE begriff='hitchcock'")
    pruefe("nächster Lauf sucht den Wunsch: „Hitchcock ganzer Film deutsch“, Versuch gezählt",
           Wunsch.gesucht == ["Hitchcock ganzer Film deutsch"] and ww["versuche"] == 1 and ww["letzte_suche"])
    pruefe("… derselbe Wunsch erst wieder nach einem Tag (andere Formulierung)", vt._naechster_wunsch() is None
           and vt.WUNSCH_FORMEN[1].format(b="Hitchcock") == "Hitchcock Film deutsch")
    pruefe("keine Trailer, keine zerstückelten/gekürzten Filme, nur deutscher Ton (Fortsetzungen erlaubt)",
           not vt.ist_film(yt("Psycho Teil 1 von 2 | ganzer Film deutsch", 5400))
           and not vt.ist_film(yt("Psycho (1/2) ganzer Film deutsch", 5400))
           and not vt.ist_film(yt("Psycho – Trailer – ganzer Film deutsch", 5400))
           and not vt.ist_film(yt("Psycho OmU ganzer Film", 5400))
           and not vt.ist_film(yt("Psycho Kurzfassung ganzer Film deutsch", 5400))
           and vt.ist_film(yt("Der Pate Teil 2 | ganzer Film deutsch", 9000)))
    _a_regal = vt.regal
    vt.regal = lambda: [{"titel": "Psycho", "regie": "Alfred Hitchcock", "darsteller": None, "rollen": None}]
    try:
        n_w = vt.wuensche_pruefen()
        w4 = vt.wunsch_merken("Hitchcock")
    finally:
        vt.regal = _a_regal
    ww = db.one("SELECT erledigt, ergebnis FROM videothek_wuensche WHERE begriff='hitchcock'")
    pruefe("Wunsch abgehakt, sobald ein passender Film im Regal steht", n_w == 1 and ww["erledigt"]
           and ww["ergebnis"] == "gefunden: Psycho" and w4["grund"] == "steht schon im Regal")
    with db.tx() as c:
        c.execute("DELETE FROM videothek_wuensche")
        c.execute("DELETE FROM videothek_suchen")
    with db.tx() as c:
        c.execute("DELETE FROM videothek_filme WHERE video_id LIKE 'fuell%'")

    print("5. Regal und Beiwerk")
    pruefe("nicht erkannte Filme bleiben aus dem Regal", vt.regal() == [])
    doppel = yt("Die Bestie | Horror | ganzer Film deutsch", 5300, channel_id="K3", channel_title="Anderer Kanal")
    vt.aufnehmen([doppel], "probe")
    with db.tx() as c:
        c.execute("UPDATE videothek_filme SET wikidata='Q3' WHERE video_id IN (?,?)", (film_a["video_id"], doppel["video_id"]))
        c.execute("UPDATE videothek_filme SET wikidata='Q9' WHERE video_id=?", (film_b["video_id"],))
        c.execute("UPDATE videos SET views=99 WHERE video_id=?", (film_a["video_id"],))
    r = vt.regal()
    pruefe("Regal nach Genre sortiert, ohne Cover mit Vorschaubild", [f["genre"] for f in r] == ["Drama", "Horror"]
           and r[0]["cover"] is None and "hqdefault" in r[0]["bild"])
    pruefe("doppelter Upload nur einmal (meistgesehener)", [f["id"] for f in r if f["genre"] == "Horror"] == [film_a["video_id"]])
    with db.tx() as c:
        c.execute("UPDATE videothek_filme SET fsk=16 WHERE video_id=?", (film_a["video_id"],))
    a = db.one("SELECT * FROM videothek_filme WHERE video_id=?", (film_a["video_id"],))
    b = vt.beiwerk(a)
    pruefe("Vorspann mit passender FSK", b[0]["art"] == "vorspann" and b[0]["fsk"] == 16)
    pruefe("zwei Trailer aus der Zeit des Films", [x["art"] for x in b[1:]] == ["trailer", "trailer"]
           and sorted(x["jahr"] for x in b[1:]) == [1986, 1988])

    print("6. Abspielen")
    with db.tx() as c:
        for i in range(8):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, published_at, duration_s, embeddable, "
                      "blocked_here, live, format, topics, status, first_seen, lang) VALUES (?, 'K2', 'Sender', ?, ?, 400, 1, 0, "
                      "'none', 'kurzbeitrag', '[]', 'geeignet', ?, 'de')",
                      (f"p{i}", f"Programmbeitrag {i}", db.now_iso(), db.now_iso()))
        st.ausloesen(c, "einschalten")
        st.ausloesen(c, "start")
    planner.start_session()
    vorher = db.one("SELECT id FROM program_schedule WHERE status='laeuft'")
    planner.videothek_abspielen(film_a["video_id"], True)
    v = planner.program_view()
    folge = [v["current"]["kind"]] + [x["kind"] for x in v["upcoming"]]
    pruefe("Vorspann → Trailer → Trailer → Film, danach Programm", folge[:4] == ["vorspann", "trailer", "trailer", "film"]
           and len(folge) > 4)
    pruefe("laufende Sendung unterbrochen (fortsetzbar)",
           db.one("SELECT status FROM program_schedule WHERE id=?", (vorher["id"],))["status"] == "unterbrochen")
    pruefe("Begründung nennt Film und Jahr", v["upcoming"][2]["reason"] == "Videothek · Die Bestie (1987)")
    planner.advance("uebersprungen", 5)
    rest = [r["kind"] for r in db.rows("SELECT kind FROM program_schedule WHERE status IN ('laeuft','geplant') ORDER BY "
                                       "CASE WHEN status='laeuft' THEN 0 ELSE 1 END, id")]
    pruefe("Vorspann übersprungen: Trailer und Film bleiben", rest[:3] == ["trailer", "trailer", "film"])
    planner.videothek_abspielen(film_b["video_id"], False)
    pruefe("ohne Video-Taste: Film sofort", db.one("SELECT kind FROM program_schedule WHERE status='laeuft'")["kind"] == "film")
    pruefe("gespielt gezählt", db.one("SELECT gespielt FROM videothek_filme WHERE video_id=?", (film_a["video_id"],))["gespielt"] == 1)

    print("7. Köder, Doppelte, Kanäle, Verfügbarkeit")
    pruefe("Köder-Titel erkannt", vt.ist_koeder("😱 Diese GESCHICHTE wird dich bis zur letzten Sekunde fesseln!")
           and vt.ist_koeder("Diesen ABENTEUERFILM wirst du garantiert bis zum Ende schauen")
           and not vt.ist_koeder("Casino (1995) in voller Länge auf Deutsch")
           and not vt.ist_koeder("Hausarrest (KOMÖDIE mit JAMIE LEE CURTIS, Familienkomödie ganzer Film)"))
    kk = dict(channel_id="KK", channel_title="Klickkanal")
    vt.aufnehmen([yt("😱 Diese GESCHICHTE wird dich fesseln | Ganzer Film Deutsch", 5400, **kk)], "probe")
    pruefe("Köder-Film nicht aufgenommen, Kanal noch nicht gesperrt",
           not db.one("SELECT 1 AS x FROM videothek_filme WHERE kanal_id='KK'") and "KK" not in vt.gesperrte_kanaele())
    vt.aufnehmen([yt("Dieser Thriller schockierte Millionen | Ganzer Film Deutsch", 5400, **kk)], "probe")
    pruefe("nach zwei Köder-Titeln gesperrt", "KK" in vt.gesperrte_kanaele()
           and db.one("SELECT grund FROM videothek_kanaele WHERE channel_id='KK'")["grund"] == "Köder-Titel")
    nk = dict(channel_id="KN", channel_title="Filmkanal mit Ausrutschern")
    with db.tx() as conn:
        conn.execute("INSERT INTO videothek_kanaele (channel_id, name, filme, erkannt, filmkanal) VALUES ('KN','x',10,8,1)")
    vt.aufnehmen([yt("😱 Diese GESCHICHTE wird dich fesseln | Ganzer Film Deutsch", 5400, **nk),
                  yt("Dieser Thriller schockierte Millionen | Ganzer Film Deutsch", 5400, **nk)], "probe")
    pruefe("Filmkanal mit vielen echten Filmen wird wegen zwei Ködern nicht gesperrt", "KN" not in vt.gesperrte_kanaele())
    with db.tx() as conn:
        conn.execute("UPDATE videothek_kanaele SET gesperrt=1, grund='Köder-Titel', koeder=2 WHERE channel_id='KN'")
        conn.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                     "live, topics, status, source, first_seen, last_checked) VALUES ('kn_alt','KN','x',"
                     "'Der Bergdoktor (1992) | ganzer Film deutsch',5400,1,0,'none','[]','videothek','probe','','')")
    pruefe("zu Unrecht gesperrter Kanal freigegeben, Filme wieder einsortiert", vt.falsch_gesperrte_freigeben() == 1
           and "KN" not in vt.gesperrte_kanaele() and db.one("SELECT 1 AS x FROM videothek_filme WHERE video_id='kn_alt'"))
    with db.tx() as conn:                # Probe-Kanal aufräumen, damit er die Filmkanal-Probe nicht stört
        conn.execute("DELETE FROM videothek_kanaele WHERE channel_id='KN'")
        conn.execute("DELETE FROM videothek_filme WHERE kanal_id='KN'")
    pruefe("gesperrter Kanal wird künftig ignoriert",
           vt.aufnehmen([yt("Casino (1995) | Ganzer Film Deutsch", 9000, **kk)], "probe") == 0)
    dk = dict(channel_id="KD", channel_title="Doppelkanal")
    pruefe("derselbe Film vom selben Kanal nur einmal",
           vt.aufnehmen([yt("Hausarrest | Komödie | ganzer Film deutsch", 5400, **dk),
                         yt("Hausarrest (KOMÖDIE, ganzer Film auf Deutsch)", 5400, **dk)], "probe") == 1
           and db.one("SELECT doppelt FROM videothek_kanaele WHERE channel_id='KD'")["doppelt"] == 1)
    uk = dict(channel_id="KU", channel_title="Unbekannt-Kanal")
    vt.aufnehmen([yt(f"Irgendwas Nummer {i} | ganzer Film deutsch", 5400, **uk) for i in range(5)], "probe")
    echt_treffer = vt.wikidata_treffer
    vt.wikidata_treffer = lambda *a, **k: None
    try:
        for r in db.rows("SELECT video_id FROM videothek_filme WHERE kanal_id='KU' ORDER BY video_id LIMIT 4"):
            vt.abgleichen(r["video_id"])
    finally:
        vt.wikidata_treffer = echt_treffer
    pruefe("Kanal ohne erkennbare Spielfilme nach 4 Prüfungen gesperrt, Unerkanntes entfernt",
           "KU" in vt.gesperrte_kanaele() and not db.one("SELECT 1 AS x FROM videothek_filme WHERE kanal_id='KU'"))

    class Verfuegbar:
        @staticmethod
        def video_details(ids):
            return [{"video_id": i, "embeddable": i != film_b["video_id"], "blocked_here": False} for i in ids
                    if i != vor12["video_id"]]
    weg = vt.verfuegbarkeit_pruefen(Verfuegbar)
    pruefe("beim Start: verschwundene und nicht mehr einbettbare Videos entfernt", weg == 2
           and not db.one("SELECT 1 AS x FROM videothek_filme WHERE video_id=?", (film_b["video_id"],))
           and not db.one("SELECT 1 AS x FROM videothek_beiwerk WHERE video_id=?", (vor12["video_id"],))
           and db.one("SELECT exclude_reason FROM videos WHERE video_id=?", (film_b["video_id"],))["exclude_reason"]
           == "nicht mehr verfügbar")
    with db.tx() as c:
        c.execute("INSERT INTO videothek_filme (video_id, titel, abgeglichen, aufgenommen) VALUES ('alt_unerkannt','x','2026-12-01T10:00:00+00:00','')")
        c.execute("INSERT INTO videothek_filme (video_id, titel, abgeglichen, aufgenommen) VALUES ('neu_unerkannt','y','2099-01-01T10:00:00+00:00','')")
    pruefe("vor der Regeländerung Unerkanntes wird einmal neu geprüft", vt.unerkannte_neu_pruefen() >= 1
           and db.one("SELECT abgeglichen FROM videothek_filme WHERE video_id='alt_unerkannt'")["abgeglichen"] is None
           and db.one("SELECT abgeglichen FROM videothek_filme WHERE video_id='neu_unerkannt'")["abgeglichen"]
           and vt.unerkannte_neu_pruefen() == 0)
    with db.tx() as c:
        c.execute("DELETE FROM videothek_filme WHERE video_id IN ('alt_unerkannt','neu_unerkannt')")
    # Nachprüfung zählt beim Kanal nicht doppelt
    nz = dict(channel_id="KZ", channel_title="Zweimal geprüft")
    vt.aufnehmen([yt("Erstfilm | ganzer Film deutsch", 5400, **nz), yt("Zweitfilm | ganzer Film deutsch", 5400, **nz)], "probe")
    echt_wd = vt.wikidata_treffer
    vt.wikidata_treffer = lambda *a, **k: None
    try:
        for _ in range(3):
            for r in db.rows("SELECT video_id FROM videothek_filme WHERE kanal_id='KZ'"):
                vt.abgleichen(r["video_id"])
            with db.tx() as c:
                c.execute("UPDATE videothek_filme SET abgeglichen='2000-01-01', nachpruefung=0 WHERE kanal_id='KZ'")
            vt.unerkannte_neu_pruefen()
    finally:
        vt.wikidata_treffer = echt_wd
    pruefe("Nachprüfung zählt nicht doppelt: 2 Filme bleiben 2, Kanal nicht gesperrt",
           db.one("SELECT filme FROM videothek_kanaele WHERE channel_id='KZ'")["filme"] == 2
           and "KZ" not in vt.gesperrte_kanaele())
    with db.tx() as c:
        c.execute("UPDATE videothek_kanaele SET gesperrt=1, grund='keine erkennbaren Spielfilme', filme=4 WHERE channel_id='KZ'")
    vt.falsch_gesperrte_freigeben()
    pruefe("doppelt gezählt gesperrter Kanal wird freigegeben", "KZ" not in vt.gesperrte_kanaele())
    with db.tx() as c:
        c.execute("DELETE FROM videothek_filme WHERE kanal_id='KZ'")
        c.execute("DELETE FROM videothek_kanaele WHERE channel_id='KZ'")
    pruefe("Abgleich läuft im eigenen Faden, höchstens 6 pro Minute",
           vt.ABGLEICH_PRO_MIN == 6 and "abgleich_dauerlauf" in (ROOT / "server.py").read_text(encoding="utf-8"))
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    pruefe("Regal sortierbar nach Genre, Titel, Jahr", all(f'data-sortieren="{x}"' in html or f"knopf(\"{x}\"" in html
                                                         for x in ("genre", "titel", "jahr")) and "regalSortieren()" in html)
    pruefe("KI-Taste am Gerät mit Leuchtdiode", 'data-tv="ki"' in html and 'data-led="ki"' in html)
    import tempfile
    from tv import config as cfgmod, llm
    alt_pfad = cfgmod.CONFIG_PATH
    cfgmod.CONFIG_PATH = Path(tempfile.mkdtemp()) / "c.json"
    try:
        cfgmod.save_config({"ki": False})
        pruefe("KI aus: kein Modell, kein Aufruf", llm.model() is None and llm.chat_json("s", "u") is None
               and llm.status()["ki"] is False)
    finally:
        cfgmod.CONFIG_PATH = alt_pfad
        llm.reset()
    pruefe("Server prüft beim Start", "videothek_pruefen" in (ROOT / "server.py").read_text(encoding="utf-8"))

    print("8. Filmkanäle")
    fk = dict(channel_id="UCfilm", channel_title="Filmverleih")
    vt.aufnehmen([yt("Erster Film | ganzer Film deutsch", 5400, **fk), yt("Zweiter Film | ganzer Film deutsch", 5400, **fk),
                  yt("Dritter Film | ganzer Film deutsch", 5400, **fk)], "probe")
    echt_treffer = vt.wikidata_treffer
    vt.wikidata_treffer = lambda titel, *a, **k: {"id": "Q" + titel, "label": titel, "jahr": 1980, "ent": {}}
    vt._cover_url = lambda ent: None
    try:
        ids_fk = [r["video_id"] for r in db.rows("SELECT video_id FROM videothek_filme WHERE kanal_id='UCfilm' ORDER BY video_id")]
        vt.abgleichen(ids_fk[0])
        pruefe("ein erkannter Film macht noch keinen Filmkanal",
               not db.one("SELECT filmkanal FROM videothek_kanaele WHERE channel_id='UCfilm'")["filmkanal"])
        vt.abgleichen(ids_fk[1])
    finally:
        vt.wikidata_treffer = echt_treffer
    pruefe("zwei erkannte Filme → Filmkanal", db.one("SELECT filmkanal FROM videothek_kanaele WHERE channel_id='UCfilm'")["filmkanal"] == 1)
    pruefe("bei Filmkanälen genügt Länge + Sprache", vt.ist_film(yt("Casino (1995)", 9000), True)
           and not vt.ist_film(yt("Casino (1995)", 9000)) and not vt.ist_film(yt("Doku über Casinos", 9000), True))

    class Uploads:
        YouTubeError = Exception
        seiten: list = []
        neue = [yt("Casino (1995)", 9000, **fk), yt("Heat (1995)", 10200, **fk), yt("Kurzclip", 120, **fk)]

        @staticmethod
        def uploads_seite(cid, seite=None):
            Uploads.seiten.append(seite)
            return ([d["video_id"] for d in Uploads.neue], "S2") if seite is None else (["altes1"], None)

        @staticmethod
        def video_details(ids):
            return [d for d in Uploads.neue if d["video_id"] in ids]
    m = vt.kanal_takt(Uploads)
    k = db.one("SELECT * FROM videothek_kanaele WHERE channel_id='UCfilm'")
    pruefe("erste Seite: Filme ohne „ganzer Film“ aufgenommen, Kurzclip nicht", m and "2 neu" in m and k["seite"] == "S2")
    pruefe("Abstand zwischen zwei Seiten", vt.kanal_takt(Uploads) is None)
    with db.tx() as c:
        c.execute("UPDATE videothek_suchen SET ts='2000-01-01T00:00:00+00:00' WHERE art='kanal'")
    vt.kanal_takt(Uploads)
    k = db.one("SELECT * FROM videothek_kanaele WHERE channel_id='UCfilm'")
    pruefe("letzte Seite → durchgesehen", Uploads.seiten == [None, "S2"] and k["durchsucht"] and k["seite"] is None)
    with db.tx() as c:
        c.execute("UPDATE videothek_suchen SET ts='2000-01-01T00:00:00+00:00' WHERE art='kanal'")
    pruefe("durchgesehen: erst nach einem Tag wieder, dann nur die neueste Seite", vt.kanal_takt(Uploads) is None)
    with db.tx() as c:
        c.execute("UPDATE videothek_kanaele SET zuletzt='2000-01-01T00:00:00+00:00' WHERE channel_id='UCfilm'")
    vt.kanal_takt(Uploads)
    pruefe("… neueste Seite geholt", Uploads.seiten[-1] is None and
           db.one("SELECT seite FROM videothek_kanaele WHERE channel_id='UCfilm'")["seite"] is None)
    pruefe("Kanalseiten zählen nicht als Suche", vt._anzahl("SELECT COUNT(*) AS n FROM videothek_suchen WHERE art='kanal'") == 3)

    print("9. TMDB: deutsche Plakate")
    pruefe("ohne Schlüssel: nichts", vt.tmdb_takt() == 0)
    abrufe = []

    def tmdb_attrappe(pfad, params=None):
        abrufe.append(pfad)
        if pfad.startswith("find/"):
            return {"movie_results": [{"id": 77}]}
        return {"posters": [{"iso_639_1": "en", "file_path": "/en.jpg", "vote_average": 9},
                            {"iso_639_1": None, "file_path": "/ohne.jpg", "vote_average": 8},
                            {"iso_639_1": "de", "file_path": "/de2.jpg", "vote_average": 5},
                            {"iso_639_1": "de", "file_path": "/de1.jpg", "vote_average": 7}]}
    vt._tmdb = tmdb_attrappe
    pruefe("bestes deutsches Plakat gewählt", vt.tmdb_plakat("Q3") == vt.TMDB_BILD + "/de1.jpg" and abrufe[0] == "find/Q3")
    abrufe.clear()
    vt.tmdb_plakat("Q3", {"claims": {"P4947": [{"mainsnak": {"datavalue": {"value": "123"}}}]}})
    pruefe("TMDB-ID direkt aus Wikidata", abrufe == ["movie/123/images"])
    vt._tmdb = lambda pfad, params=None: ({"movie_results": [{"id": 1}]} if pfad.startswith("find/") else
                                          {"posters": [{"iso_639_1": "en", "file_path": "/en.jpg"},
                                                       {"iso_639_1": None, "file_path": "/ohne.jpg"}]})
    pruefe("kein deutsches: eines ohne Schrift", vt.tmdb_plakat("Q3") == vt.TMDB_BILD + "/ohne.jpg")
    def tmdb_suche(pfad, params=None):
        if pfad == "search/movie":
            return {"results": [{"id": 5, "title": "Bedingungslos geliebt", "original_title": "Unconditional Love",
                                 "release_date": "2002-05-01"},
                                {"id": 6, "title": "Bedingungslos", "release_date": "1990-01-01"}]}
        if pfad == "movie/5":
            return {"id": 5, "title": "Bedingungslos geliebt", "release_date": "2002-05-01", "runtime": 92,
                    "genres": [{"name": "Drama"}],
                    "release_dates": {"results": [{"iso_3166_1": "DE", "release_dates": [{"certification": "12"}]}]}}
        return {"id": 6, "runtime": 95, "release_date": "1990-01-01", "title": "Bedingungslos"}
    vt._tmdb = tmdb_suche
    tt = vt.tmdb_treffer("Bedingungslos geliebt", 2002, 80 * 60)
    pruefe("TMDB als zweite Quelle: Titel, Jahr, Genre, FSK", tt and tt["id"] == "tmdb:5" and tt["fsk"] == 12
           and tt["genre"] == vt.genre_aus_text("Drama") and tt["jahr"] == 2002)
    pruefe("TMDB ohne Jahr: exakter Titel und passende Laufzeit", (vt.tmdb_treffer("Bedingungslos geliebt", None, 85 * 60)
           or {}).get("id") == "tmdb:5" and vt.tmdb_treffer("Bedingungslos geliebt", None, 30 * 60) is None)
    pruefe("TMDB: falsches Jahr in Klammern → kein Treffer", vt.tmdb_treffer("Bedingungslos geliebt", 2020, 85 * 60,
                                                                           jahr_fest=True) is None)
    # Wikimedia bremst: TMDB allein gleicht weiter ab, Wikidata wird nicht gefragt
    vt.tmdb_aktiv = lambda: True
    vt._hole = lambda url, timeout=12: b"BILD"
    gefragt = []
    echt_wd = vt.wikidata_treffer
    vt.wikidata_treffer = lambda *a, **k: gefragt.append(1)
    with db.tx() as c:
        c.execute("UPDATE videothek_filme SET abgeglichen='x' WHERE abgeglichen IS NULL")
        c.execute("INSERT INTO videothek_filme (video_id, titel, jahr, dauer_s, aufgenommen, yt_titel) VALUES "
                  "('p_tm','Bedingungslos geliebt',2002,4800,'1','Bedingungslos geliebt (2002)'),"
                  "('p_un','Gibtsnicht',NULL,4800,'2','Gibtsnicht')")
    vt._tmdb = lambda pfad, params=None: ({"results": []} if "Gibtsnicht" in str(params) else tmdb_suche(pfad, params)) \
        if not pfad.endswith("/images") else {"posters": [{"iso_639_1": "de", "file_path": "/de.jpg"}]}
    vt._pause_bis[0] = time.time() + 300
    try:
        n1, n2, n3 = vt.abgleich_takt(), vt.abgleich_takt(), vt.abgleich_takt()
    finally:
        vt._pause_bis[0] = 0
        vt.wikidata_treffer = echt_wd
    tm = db.one("SELECT wikidata, abgeglichen FROM videothek_filme WHERE video_id='p_tm'")
    un = db.one("SELECT abgeglichen FROM videothek_filme WHERE video_id='p_un'")
    pruefe("Wikimedia-Pause: TMDB gleicht allein ab, Unbekanntes bleibt für Wikidata offen",
           tm["wikidata"] == "tmdb:5" and tm["abgeglichen"] and un["abgeglichen"] is None and not gefragt
           and (n1, n2, n3) == (1, 1, 0))
    with db.tx() as c:
        c.execute("DELETE FROM videothek_filme WHERE video_id IN ('p_tm','p_un')")
        c.execute("UPDATE videothek_filme SET abgeglichen=NULL WHERE abgeglichen='x'")
    vt._tmdb = lambda pfad, params=None: ({"movie_results": [{"id": 1}]} if pfad.startswith("find/") else
                                          {"posters": [{"iso_639_1": "en", "file_path": "/en.jpg"},
                                                       {"iso_639_1": None, "file_path": "/ohne.jpg"}]})
    vt._hole = lambda url, timeout=12: b"BILD"
    with db.tx() as c:
        c.execute("UPDATE videothek_filme SET wikidata='Q3', cover_tmdb=NULL WHERE video_id=?", (film_a["video_id"],))
    vt.tmdb_takt()
    fa = db.one("SELECT cover_datei, cover_quelle, cover_tmdb FROM videothek_filme WHERE video_id=?", (film_a["video_id"],))
    pruefe("vorhandener Film nachgerüstet", fa["cover_quelle"].endswith("/ohne.jpg") and fa["cover_tmdb"]
           and (vt.cover_ordner() / fa["cover_datei"]).read_bytes() == b"BILD")
    pruefe("nur einmal geprüft", vt.tmdb_takt() == 0 or db.one(
        "SELECT cover_tmdb FROM videothek_filme WHERE video_id=?", (film_a["video_id"],))["cover_tmdb"] == fa["cover_tmdb"])
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    srv = (ROOT / "server.py").read_text(encoding="utf-8")
    pruefe("Einstellungen: Feld, Prüfung, Hinweis", 'id="tmdb-key"' in html and "tmdb_api_key" in srv
           and "nicht von TMDB unterstützt" in html)

    print("10. Oberfläche und Server verdrahtet")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    srv = (ROOT / "server.py").read_text(encoding="utf-8")
    pruefe("Tasten VIDEOTHEK und VIDEO mit Leuchtdiode", 'data-tv="videothek"' in html and 'data-led="video"' in html)
    pruefe("Band, Regal und Abspielen", 'id="tv-band"' in html and 'id="regale"' in html and "/static/regal.jpg" in html
           and '"/api/videothek/abspielen"' in html and (ROOT / "static" / "regal.jpg").exists())
    pruefe("Endpunkte", '"/api/videothek"' in srv and '"/api/videothek/cover"' in srv and '"/api/videothek/abspielen"' in srv
           and '"videothek"' in srv)
    print("Regie und Besetzung")
    _a_tmdb, _a_aktiv = vt._tmdb, vt.tmdb_aktiv
    try:
        vt.tmdb_aktiv = lambda: True
        vt._tmdb = lambda pfad, params=None: {"genres": [{"name": "Komödie"}], "vote_average": 6.84, "vote_count": 512,
                                              "imdb_id": "tt0058694", "credits": {
            "crew": [{"job": "Director", "name": "Jean Girault"}, {"job": "Writer", "name": "X"}],
            "cast": [{"order": 1, "name": "Michel Galabru", "character": "Gerber"},
                     {"order": 0, "name": "Louis de Funès", "character": "Ludovic Cruchot"}]}}
        with db.tx() as c:
            c.execute("INSERT INTO videothek_filme (video_id, titel, wikidata, aufgenommen, yt_titel) "
                      "VALUES ('p_rg','Der Gendarm von St. Tropez','tmdb:9','0','Der Gendarm von St. Tropez')")
        vt.genre_takt(50)
        rg = db.one("SELECT genre, regie, darsteller, rollen FROM videothek_filme WHERE video_id='p_rg'")
        pruefe("Neu-Einordnung holt Regie, Hauptdarsteller (nach Rang) und Rollen",
               rg["genre"] == "Komödie" and rg["regie"] == "Jean Girault"
               and rg["darsteller"] == "Louis de Funès, Michel Galabru" and rg["rollen"] == "Ludovic Cruchot, Gerber")
        w = db.one("SELECT tmdb_note, tmdb_stimmen, imdb_id FROM videothek_filme WHERE video_id='p_rg'")
        pruefe("TMDB-Note, Stimmen und IMDb-Nummer gespeichert", (w["tmdb_note"], w["tmdb_stimmen"], w["imdb_id"]) == (6.8, 512, "tt0058694"))
        import gzip as _gz
        _datei = tmp / "imdb_probe.tsv.gz"
        with _gz.open(_datei, "wt", encoding="utf-8") as g:
            g.write("tconst\taverageRating\tnumVotes\ntt0000001\t5.6\t2100\ntt0058694\t7.1\t18234\n")
        _a_datei, _a_laden = vt.imdb_datei, vt._imdb_laden
        geladen = []
        vt.imdb_datei = lambda: _datei
        vt._imdb_laden = lambda: geladen.append(1)
        vt._imdb_zuletzt[0] = 0
        try:
            n_imdb = vt.imdb_takt()
            n_zweit = vt.imdb_takt()
        finally:
            vt.imdb_datei, vt._imdb_laden = _a_datei, _a_laden
        im = db.one("SELECT imdb_note, imdb_stimmen FROM videothek_filme WHERE video_id='p_rg'")
        pruefe("IMDb-Datensatz: Note per IMDb-Nummer zugeordnet, frische Datei nicht neu geladen, nicht gleich nochmal",
               (im["imdb_note"], im["imdb_stimmen"]) == (7.1, 18234) and n_imdb == 1 and n_zweit == 0 and not geladen)
        with db.tx() as c:
            c.execute("DELETE FROM videothek_filme WHERE video_id='p_rg'")
    finally:
        vt._tmdb, vt.tmdb_aktiv = _a_tmdb, _a_aktiv
finally:
    shutil.rmtree(tmp, ignore_errors=True)

_html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
_gw = vt.genre_waehlen
pruefe("Genre: prägendes Genre gewinnt, sonst das zuerst genannte, Drama nur allein",
       _gw(["Drama", "Kriegsfilm"]) == "Krieg" and _gw(["Komödie", "Horror"]) == "Horror"
       and _gw(["Krimi", "Thriller"]) == "Krimi" and _gw(["Thriller", "Krimi", "Drama"]) == "Thriller"
       and _gw(["Drama", "Liebesfilm"]) == "Liebe" and _gw(["Drama"]) == "Drama"
       and _gw(["Familiendrama"]) == "Drama" and _gw(["Familie", "Animation", "Komödie"]) == "Animation"
       and _gw(["Mystery", "Drama"]) == "Thriller" and _gw(["war film", "drama film"]) == "Krieg"
       and _gw(["Dokumentarfilm"]) is None and _gw([]) is None)
pruefe("Genre beim Aufnehmen nur aus dem YouTube-Titel, nicht aus der Beschreibung",
       'genre_aus_text(d.get("title", ""))' in (ROOT / "tv" / "videothek.py").read_text(encoding="utf-8"))
pruefe("Western dunkelbraun (nicht mit Action-Orange verwechselbar)", 'Western: "#5a3214"' in _html)
pruefe("VHS-Störungen: nur mit Taste VIDEO, bei Film und Trailer (nicht beim Vorspann), anfangs gehäuft",
       'id="vhs-stoerung"' in _html and 'VHS_ARTEN = new Set(["film", "trailer"])' in _html
       and "VT.vorspann && powered" in _html and "anfangBis" in _html and "vhsStart();" in _html)

pruefe("Tasten KONTRAST + / – (50–150 %), VHS-Farbstörung kommt dahinter",
       'data-tv="kon+"' in _html and 'data-tv="kon-"' in _html and "contrast(var(--kontrast, 1)) saturate(var(--farbe, 1)) var(--vhs-f, )" in _html
       and "pl.style.filter" not in _html)

pruefe("Tasten FARBE + / – (0 % schwarz-weiß bis 200 %)",
       'data-tv="farbe+"' in _html and 'data-tv="farbe-"' in _html and "saturate(var(--farbe, 1))" in _html)

pruefe("Tastenklick an allen Gerätetasten (im Browser erzeugt, keine Tondatei)",
       "function tastenKlick()" in _html and '$("tv-pult").addEventListener("pointerdown"' in _html)

pruefe("Lautsprecherabdeckung abnehmbar, dahinter VU-Meter (Bild, 17 Segmente je Kanal)",
       'id="ls-abdeckung"' in _html and 'id="ls-vu"' in _html and "function lautsprecher(" in _html
       and "vu_an.jpg" in _html and "vu_aus.jpg" in _html and (ROOT / "static" / "vu_an.jpg").is_file()
       and (ROOT / "static" / "vu_aus.jpg").is_file() and _html.count("[", _html.index("VU_ZEILEN = ["), _html.index("const VU_DIODEN")) == 18)

pruefe("Hinter dem ersten Regal/Stapel: neben „Zurück“ auch direkt „Zum Fernseher“",
       'class="regal-pfeil rechts fernseh" data-regal="0"' in _html and 'class="regal-pfeil links fernseh" data-stapel="0"' in _html)

pruefe("Legende anklicken filtert die Regale nach Genre (nochmal / ALLE = alles)",
       "function genreFiltern(" in _html and 'data-genre="${esc(g)}"' in _html and "(!VT.nurGenre || f.genre === VT.nurGenre)" in _html)

pruefe("Legende zeigt Bestand: Filme und davon mit echtem Cover",
       '· ${mitCover} MIT ECHTEM COVER' in _html and "VT.alle.filter((f) => f.cover)" in _html)

pruefe("Hülle ohne Kinoplakat ohne breite Farbbalken", ".vhs.ohne .kopf { display: none; }" in _html and ".vhs.ohne .fuss { display: none; }" in _html)

_alt_tmdb = vt._tmdb
try:
    vt._tmdb = lambda pfad, params=None: ({"posters": [{"iso_639_1": "en", "file_path": "/en.jpg"}]} if pfad.endswith("/images")
                                          else {"poster_path": "/haupt.jpg"})
    _en = vt.tmdb_plakat("tmdb:7", tid=7)
    vt._tmdb = lambda pfad, params=None: ({"posters": []} if pfad.endswith("/images") else {"poster_path": "/haupt.jpg"})
    _haupt = vt.tmdb_plakat("tmdb:7", tid=7)
finally:
    vt._tmdb = _alt_tmdb
pruefe("Plakat: notfalls englisch, sonst das Hauptplakat", _en.endswith("/en.jpg") and _haupt.endswith("/haupt.jpg"))

pruefe("Videothek: Suche nach Titel/Regie/Schauspieler/Rolle, Sortierung REGIE, Regie im Tooltip",
       'id="vt-suche"' in _html and "function suchNorm(" in _html and "f.titel, f.regie, f.darsteller, f.rollen" in _html
       and 'knopf("regie", "Regie")' in _html and "Regie: ${esc(f.regie)}" in _html
       and '"regie": r["regie"]' in (ROOT / "tv" / "videothek.py").read_text(encoding="utf-8"))

pruefe("KI-Taste: LED nur mit erreichbarem Modell, ruhige Meldung ohne Modell (KI freiwillig)",
       "ki: KI.an && KI.bereit" in _html and "Kein Sprachmodell gefunden – der Sender läuft wie gewohnt über Regeln" in _html and "kiSchalten(KI.an && !KI.bereit ? true : !KI.an)" in _html and "KI.bereit = !!s.llm.available" in _html)

pruefe("Cover: TMDB/IMDb-Note klein mittig unten, Tooltip mit IMDb/TMDB, Sortierung BEWERTUNG (gewichtet)",
       "function imdbMarke(" in _html and '${tm || "–"}/${im || "–"}' in _html and ".vhs .imdb {" in _html and 'knopf("bewertung", "Bewertung")' in _html
       and "function wertung(" in _html and "IMDb ${zahlDe(" in _html)

pruefe("Oberfläche: kein Treffer → nach Tipp-Pause/Enter als Wunsch gemerkt, Hinweis im leeren Regal",
       "function wunschMerken(" in _html and '"/api/videothek/wunsch"' in _html and "Gemerkt – wird auf YouTube gesucht" in _html
       and "/api/videothek/wunsch" in (ROOT / "server.py").read_text(encoding="utf-8"))

pruefe("Regal: Doppelte über die IMDb-Nummer erkannt (einmal Wikidata, einmal TMDB)",
       '{r["wikidata"]} | ({r["imdb_id"]} if r["imdb_id"] else set())' in (ROOT / "tv" / "videothek.py").read_text(encoding="utf-8"))

_a_tm, _a_wd, _a_hole, _a_akt = vt.tmdb_plakat_mit_sprache, vt._wd, vt._hole, vt.tmdb_aktiv
try:
    import json as _js
    vt.tmdb_aktiv = lambda: True
    vt._wd = lambda params: {"entities": {"Q1": {"sitelinks": {"dewiki": {"title": "Film"}}}}}
    vt.tmdb_plakat_mit_sprache = lambda *a, **k: ("https://tmdb/en.jpg", "en")
    vt._hole = lambda url, timeout=12: _js.dumps({"query": {"pages": {"1": {"thumbnail": {"source": "https://wiki/de.jpg", "width": 280, "height": 400}}}}}).encode()
    hoch = vt.bestes_plakat("Q1")
    vt._hole = lambda url, timeout=12: _js.dumps({"query": {"pages": {"1": {"thumbnail": {"source": "https://wiki/logo.png", "width": 400, "height": 150}}}}}).encode()
    quer = vt.bestes_plakat("Q1")
    vt.tmdb_plakat_mit_sprache = lambda *a, **k: ("https://tmdb/de.jpg", "de")
    de = vt.bestes_plakat("Q1")
finally:
    vt.tmdb_plakat_mit_sprache, vt._wd, vt._hole, vt.tmdb_aktiv = _a_tm, _a_wd, _a_hole, _a_akt
pruefe("Plakat: TMDB deutsch > deutsche Wikipedia (nur Hochformat) > englisch",
       hoch == ("https://wiki/de.jpg", "de-wiki") and quer == ("https://tmdb/en.jpg", "en") and de == ("https://tmdb/de.jpg", "de"))

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

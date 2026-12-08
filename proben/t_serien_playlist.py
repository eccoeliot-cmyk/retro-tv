"""Probe Serien aus Playlists, „Komplette Serie“ und Filmanbieter-Kanäle.

- „Komplette Serie“ (auch „die komplette Serie“, „Komplette Serie: Name“) ist ein Staffel-Video.
- Seriensuche zuerst über Playlists: Reihenfolge der Playlist = Folgenreihenfolge, auch ohne Folgennummer im Titel;
  fremde Serien und Kurzes bleiben draußen. Bringt die Playlist-Suche nichts, folgt die Suche nach Einzelvideos.
- Bekannte Filmanbieter (Moviedome) werden einmal als Kanäle gesucht und als Filmkanal vorgemerkt.

Arbeitet auf einer leeren Wegwerf-Datenbank im Temp-Ordner. Keine YouTube-Abfragen (nachgebildet).
Start:  python proben/t_serien_playlist.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import db, serien, videothek, youtube as ytm  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def det(vid, titel, dauer=45 * 60, lang="de"):
    return {"video_id": vid, "title": titel, "duration_s": dauer, "embeddable": True, "blocked_here": False,
            "live": "none", "lang": lang, "channel_id": "UCplkanal", "channel_title": "Kultserien"}


print("1. „Komplette Serie“ ist ein Staffel-Video")
pruefe("„Auf Achse - Komplette Serie | deutsch“", serien.staffel_lesen("Auf Achse - Komplette Serie | deutsch") == ("Auf Achse", 1))
pruefe("„Die Schwarzwaldklinik - die komplette Serie“ (ohne „die“ im Namen)",
       serien.staffel_lesen("Die Schwarzwaldklinik - die komplette Serie") == ("Die Schwarzwaldklinik", 1))
pruefe("„Komplette Serie: Pumuckl (alle Folgen)“ – Name dahinter",
       serien.staffel_lesen("Komplette Serie: Pumuckl (alle Folgen)") == ("Pumuckl", 1))
pruefe("„Staffel 2 komplett“ bleibt Staffel 2", serien.staffel_lesen("Auf Achse Staffel 2 komplett deutsch") == ("Auf Achse", 2))

tmp = Path(tempfile.mkdtemp(prefix="tv_probe_playlist_"))
try:
    db.db_path = lambda: tmp / "t.db"
    db._initialized = False
    db.init()
    serien.sd = None   # noqa – nicht gebraucht

    print("2. Playlist lesen")
    alle_det = {d["video_id"]: d for d in
                [det(f"pl_{i}", f"Probeachse | Ganze Folge {('Teil ' + str(i)) if i % 2 else ''}".strip()) for i in range(1, 7)]
                + [det("pl_fremd", "Andere Serie Folge 2 deutsch"), det("pl_kurz", "Probeachse Trailer", 3 * 60),
                   det("pl_eng", "Probeachse episode", lang="en")]}
    for i in range(1, 7):                         # Titel ohne Folgennummer, Serienname steht drin
        alle_det[f"pl_{i}"]["title"] = f"Probeachse – ganze Folge deutsch ({1980 + i})"
    playlists = [{"playlist_id": "PLa", "title": "Probeachse Staffel 2 – alle Folgen", "channel_id": "UCplkanal",
                  "channel_title": "Kultserien"},
                 {"playlist_id": "PLb", "title": "Lustige Clips", "channel_id": "UCx", "channel_title": "X"}]
    inhalt = {"PLa": {None: (["pl_1", "pl_2", "pl_fremd", "pl_3", "pl_kurz"], "s2"),
                      "s2": (["pl_4", "pl_eng", "pl_5", "pl_6"], None)}}
    gelesen = []
    fake = types.SimpleNamespace(
        search_playlists=lambda q, n=10: (gelesen.append(("suche", q)), playlists)[1],
        playlist_seite=lambda pid, seite=None: (gelesen.append((pid, seite)), inhalt[pid][seite])[1],
        video_details=lambda ids: [alle_det[i] for i in ids if i in alle_det],
        search_ids=lambda *a, **k: (gelesen.append(("video", a[0])), [])[1],
        quota_used=lambda endpoint=None: 0, quota_day=ytm.quota_day, QUOTA_COST=ytm.QUOTA_COST,
        YouTubeError=ytm.YouTubeError)
    plan = {"sender": "serien", "query": "Probeachse komplette Serie", "art": "playlist",
            "gezielt": serien.schluessel("Probeachse"), "name": "Probeachse"}
    n_pl, neu = serien._playlists_lesen(fake, plan)
    folgen = {r["video_id"]: r for r in db.rows("SELECT * FROM serien_folgen")}
    pruefe("nur die passende Playlist gelesen (2 Seiten)", n_pl == 1 and ("PLa", "s2") in gelesen
           and not any(g[0] == "PLb" for g in gelesen))
    pruefe("6 Folgen übernommen", neu == 6 and all(f"pl_{i}" in folgen for i in range(1, 7)))
    pruefe("Folgennummer aus der Playlist-Reihenfolge", [folgen[f"pl_{i}"]["folge"] for i in range(1, 7)] == [1, 2, 3, 4, 5, 6])
    pruefe("Staffel aus dem Playlist-Titel", all(folgen[f"pl_{i}"]["staffel"] == 2 for i in range(1, 7)))
    pruefe("fremde Serie, Kurzes und Englisches nicht", not {"pl_fremd", "pl_kurz", "pl_eng"} & set(folgen))
    pruefe("Kanal der Playlist zur Durchsicht vorgemerkt",
           db.one("SELECT 1 AS x FROM serien_kanaele WHERE channel_id='UCplkanal'") is not None)
    pruefe("Staffel 2 wird eine Kassette (6 Folgen)",
           any(k["id"] == f"serie:{plan['gezielt']}:2" for k in serien.kassetten()))
    n2, neu2 = serien._playlists_lesen(fake, plan)
    pruefe("zweites Lesen: nichts doppelt", neu2 == 0)

    print("3. Suchplanung: erst Playlists, dann Einzelvideos")
    with db.tx() as c:
        c.execute("INSERT INTO serien_stand (sender, schluessel, name, staffel, folge, seit) VALUES ('serien','probeheim','Probeheim',1,1,?)",
                  (db.now_iso(),))
    p1 = serien.naechste_suche()
    pruefe("laufende Serie: zuerst Playlist-Suche", p1 and p1["art"] == "playlist" and p1["query"] == "Probeheim komplette Serie")
    playlists[:] = []                              # keine passende Playlist
    serien._faellig = lambda: True
    meldung = serien.suchen(fake)
    pruefe("Playlist-Suche gelaufen und vermerkt", meldung and "Playlists" in meldung
           and db.one("SELECT 1 AS x FROM serien_suchen WHERE query='Probeheim komplette Serie'") is not None)
    p2 = serien.naechste_suche()
    pruefe("danach die Suche nach Einzelvideos", p2 and p2["art"] == "video" and p2["query"] == "Probeheim ganze Folge deutsch")

    print("4. Filmanbieter: Moviedome-Kanäle einmal suchen")
    kanal_suchen = []
    fake_v = types.SimpleNamespace(
        search_channels=lambda q, n=5: (kanal_suchen.append(q), [
            {"channel_id": "UCmd1", "title": "Moviedome"}, {"channel_id": "UCmd2", "title": "Moviedome Family"},
            {"channel_id": "UCzz", "title": "Movie Kritik Dome"}])[1],
        YouTubeError=ytm.YouTubeError)
    m = videothek.filmkanaele_suchen(fake_v)
    k = {r["channel_id"]: r for r in db.rows("SELECT * FROM videothek_kanaele")}
    pruefe("Moviedome und Ableger als Filmkanal", k.get("UCmd1", {}).get("filmkanal") == 1 and k.get("UCmd2", {}).get("filmkanal") == 1)
    pruefe("fremder Kanal mit ähnlichem Namen nicht", "UCzz" not in k)
    pruefe("Meldung", m and "Moviedome" in m and "2 gefunden" in m)
    pruefe("nur einmal gesucht", videothek.filmkanaele_suchen(fake_v) is None and kanal_suchen == ["Moviedome"])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, b in ergebnisse if b)
print(f"\n{Path(__file__).name}: {ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

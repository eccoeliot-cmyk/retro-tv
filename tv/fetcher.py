"""Quellenbeschaffung im Hintergrund (Stufe 2).

Fünf Suchwege mit je eigenem Anteil am Tagesbudget:
  interesse – die Suchbegriffe deiner Interessen
  umfeld    – Brücken zu Nachbarthemen (fest hinterlegt + aus gern gesehenen Videos gelernt)
  kanal     – gezielt neue, etablierte Kanäle finden (lange, vielgesehene Videos)
  ereignis  – frische Beiträge der letzten 24 Stunden zu aktuellen Themen
  themen    – Entdeckungsfelder außerhalb deines Profils

Dazu: Kanal-Feeds (RSS, kostenlos), Details neuer Videos (1 Einheit pro 50),
Nachprüfung des Archivs und Aussortieren veralteter Nachrichten.
"""

from __future__ import annotations

import json
import re
import threading
import time
import traceback
from collections import Counter
from datetime import timedelta

from . import db, history, youtube
from .catalog import dedupe, expire_news, ingest, load_interests
from .config import EXPLORE_FIELDS, load_config

FEED_INTERVAL_MIN = 30          # Kanal-Feeds alle 30 Minuten
FEEDS_PER_RUN = 40
TARGET_CANDIDATES = 250         # Kaltstart-Grenze: darunter wird schneller gesucht
SEARCH_SPACING_MIN = 20         # im Normalbetrieb höchstens eine Suche alle 20 Minuten
RECHECK_DAYS = 14               # Archivvideos alle 14 Tage auf Verfügbarkeit prüfen
RECHECK_PER_RUN = 200
LOOP_SECONDS = 60

# Wie lange derselbe Suchbegriff ruht
QUERY_COOLDOWN_H = {"favoriten": 48, "interesse": 24, "umfeld": 72, "kanal": 72, "ereignis": 3, "themen": 168}

FAV_QUERIES = {
    "serie": ["{t} ganze Folge", "{t}"],
    "film": ["{t} ganzer Film", "{t} Film"],
    "genre": ["{t} Dokumentation", "{t}"],
    "stichwort": ["{t}", "{t} Dokumentation"],
}

_STOP = set("""
aber alle allem auch auf aus bei beim bis dann das dass dem den der des die dies diese diesem dieser doch dort durch ein
eine einem einen einer eines etwa euch für gegen hat hatte heute hier ihr ihre immer ist jetzt kann kein keine mehr
mit nach nicht noch nur oder ohne schon sein seine sich sie sind teil über und uns unter vom von vor war was weil wenn
werden wie wir wird wurde zum zur zwischen doku dokumentation reportage folge ganze deutsch video teil hd neue neuen
""".split())


THEMEN_VORRAT_MIN = 40      # weniger passende Videos → Thema eines Themensenders wird bevorzugt gesucht
# Nachschub für Themensender (Comedy, True Crime …), deren Vorrat knapp ist: eigene Reserve über das Suchbudget hinaus,
# damit ein Sender nicht leer bleibt, nur weil das Tagesbudget schon von anderen Suchwegen verbraucht ist
THEMEN_RESERVE = 600        # Einheiten pro Tag (= 6 Suchen) zusätzlich zum Suchbudget
THEMEN_ABSTAND_MIN = 30     # je Thema höchstens eine Nachschub-Suche pro halbe Stunde
THEMEN_LEER = 10            # so wenig passende Videos: der Sender ist praktisch leer → öfter suchen
THEMEN_LEER_ABSTAND_MIN = 5
KONTINGENT_GRENZE = 9000    # nie über diese Tagesmenge (von 10.000) hinaus


class Fetcher:
    def __init__(self) -> None:
        self.state = {"running": False, "last_run": None, "last_error": None, "last_action": None}
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._last_search = 0.0

    # -- Steuerung
    def start(self) -> None:
        threading.Thread(target=self._loop, name="fetcher", daemon=True).start()

    def trigger(self, search_now: bool = False) -> None:
        if search_now:
            self._last_search = 0.0
        self._wake.set()

    def _loop(self) -> None:
        while True:
            self.run_once()
            self._wake.wait(LOOP_SECONDS)
            self._wake.clear()

    def run_once(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        self.state["running"] = True
        try:
            if not youtube.has_key():
                self.state["last_action"] = "wartet auf API-Schlüssel"
                return
            expire_news()
            vorher = self._eligible_count()
            self._urgent_favorites()
            if self._eligible_count() > vorher:          # neue Stichwörter: sofort ins Programm
                self._anpassen("neue Treffer zu deinen Stichwörtern")
            vorher = self._eligible_count()
            self._history_channels()
            if self._eligible_count() > vorher:          # Verlauf: Kanal für Kanal – höchstens alle 10 Minuten
                self._anpassen("neue Videos aus Kanälen deines Verlaufs", abstand_min=10)
            self._refresh_feeds()
            self._eilmeldungen()
            self._videothek()
            self._themen_nachschub()
            self._neue_themen()
            cold = self._eligible_count() < TARGET_CANDIDATES
            spacing_ok = time.time() - self._last_search >= SEARCH_SPACING_MIN * 60
            if cold or spacing_ok:
                for _ in range(4 if self._eligible_count() < 60 else 1):
                    if not self._search_next():
                        break
            self._recheck_archive()
            self.state["last_error"] = None
        except youtube.YouTubeError as e:
            self.state["last_error"] = str(e)
        except Exception as e:  # Hintergrundthread darf nicht sterben
            self.state["last_error"] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        finally:
            self.state["running"] = False
            self.state["last_run"] = db.now_iso()
            self._lock.release()

    def _neue_themen(self) -> None:
        """Alle sechs Stunden: entsteht aus dem Sehverhalten ein neues Thema?"""
        if time.time() - getattr(self, "_themen_geprueft", 0.0) < 6 * 3600:
            return
        self._themen_geprueft = time.time()
        from . import themenwuchs
        neu = themenwuchs.pruefen()
        if neu:
            self.state["last_action"] = f"Neues Thema entdeckt: {neu['label']}"
            self._anpassen(f"neues Thema {neu['label']}")

    def _anpassen(self, grund: str, abstand_min: float = 0) -> None:
        """Neue Stichwörter, eingefügter Verlauf oder ein neues Thema haben Videos gebracht: das Programm gleich
        anpassen, statt zu warten, bis es von selbst ausläuft. Laufende und nächste Sendung bleiben stehen."""
        if time.time() - getattr(self, "_angepasst", 0.0) < abstand_min * 60:
            return
        self._angepasst = time.time()
        from . import planner
        planner.replan()
        print(f"Programm angepasst: {grund}")

    # -- Bestand
    @staticmethod
    def _eligible_count() -> int:
        return db.one("SELECT COUNT(*) AS n FROM videos WHERE status='geeignet'")["n"]

    # -- Kanal-Feeds
    def _history_channels(self) -> None:
        """Mehrfach gesehene Kanäle aus dem eingefügten Verlauf suchen – höchstens zwei pro Durchlauf
        und nur, solange vom Tageskontingent noch reichlich übrig ist."""
        for _ in range(2):
            if youtube.quota_used() > 6000:
                return
            title = history.next_channel_lookup()
            if not title:
                return
            note = history.lookup_channel(title)
            self.state["last_action"] = f"Kanal aus deinem Verlauf: {title} – {note}"

    def _refresh_feeds(self) -> None:
        limit = (db.now() - timedelta(minutes=FEED_INTERVAL_MIN)).isoformat(timespec="seconds")
        chans = db.rows(
            "SELECT channel_id FROM channels WHERE status IN ('probe','pool') AND (last_feed_at IS NULL OR last_feed_at < ?) "
            "ORDER BY CASE status WHEN 'pool' THEN 0 ELSE 1 END, last_feed_at LIMIT ?", (limit, FEEDS_PER_RUN))
        if not chans:
            return
        known = {r["video_id"] for r in db.rows("SELECT video_id FROM videos")}
        new_ids: list[str] = []
        for c in chans:
            try:
                _, ids = youtube.channel_feed_ids(c["channel_id"])
                new_ids += [i for i in ids if i not in known]
            except youtube.YouTubeError:
                pass
            with db.tx() as conn:
                conn.execute("UPDATE channels SET last_feed_at=? WHERE channel_id=?", (db.now_iso(), c["channel_id"]))
            time.sleep(0.2)
        new_ids = list(dict.fromkeys(new_ids))
        if new_ids:
            n = ingest(youtube.video_details(new_ids), "rss")
            self.state["last_action"] = f"Kanal-Feeds: {len(chans)} gelesen, {n} neue Videos"

    # -- Eilmeldungen (Stufe 5)
    def _eilmeldungen(self) -> None:
        from . import eilmeldung
        try:
            eilmeldung.takt(pruefen=lambda ids: ingest(youtube.video_details(ids), "eilmeldung"))
        except Exception as e:   # eine fehlerhafte Erkennung darf die Beschaffung nicht aufhalten
            self.state["last_error"] = f"Eilmeldung: {type(e).__name__}: {e}"
            traceback.print_exc()

    # -- Archiv nachprüfen (gelöscht, privat, nicht mehr einbettbar?)
    def _recheck_archive(self) -> None:
        limit = (db.now() - timedelta(days=RECHECK_DAYS)).isoformat(timespec="seconds")
        ids = [r["video_id"] for r in db.rows(
            "SELECT video_id FROM videos WHERE status='geeignet' AND (last_checked IS NULL OR last_checked < ?) "
            "ORDER BY last_checked LIMIT ?", (limit, RECHECK_PER_RUN))]
        if not ids:
            return
        found = youtube.video_details(ids)
        ingest(found, "nachpruefung")
        gone = set(ids) - {d["video_id"] for d in found}
        if gone:
            with db.tx() as conn:
                conn.executemany("UPDATE videos SET status='ausgeschlossen', exclude_reason='nicht mehr verfügbar' "
                                 "WHERE video_id=?", [(i,) for i in gone])

    # -- Suchwege
    def path_budgets(self) -> dict[str, dict]:
        cfg = load_config()
        total = int(cfg.get("daily_search_budget", 3000))
        shares = cfg.get("search_paths") or {}
        day = youtube.quota_day()
        since = (db.now() - timedelta(hours=36)).isoformat(timespec="seconds")
        used = {p: 0 for p in shares}
        for r in db.rows("SELECT path, ts, COALESCE(units,100) AS u FROM search_runs WHERE ts >= ?", (since,)):
            if _quota_day_of(r["ts"]) == day:
                used[r["path"]] = used.get(r["path"], 0) + r["u"]
        return {p: {"budget": int(total * s), "used": used.get(p, 0)} for p, s in shares.items()}

    def _urgent_favorites(self, limit: int = 4) -> None:
        """Neu notierte Favoriten sofort suchen – unabhängig vom 20-Minuten-Abstand."""
        budget = int(load_config().get("daily_search_budget", 3000))
        for _ in range(limit):
            if youtube.quota_used("search") + youtube.QUOTA_COST["search"] > budget:
                return
            plan = self._plan_query("favoriten")
            if not plan or not plan.get("urgent"):
                return
            self._run_search("favoriten", plan)

    def knappe_themen(self) -> list[str]:
        """Themen von Themensendern mit zu wenig sendefähigen Videos – das knappste zuerst."""
        from . import sender as sd
        bestand = {}
        for t in sd.themen_bedarf():
            n = db.one("SELECT COUNT(*) AS n FROM videos WHERE status='geeignet' AND topics LIKE ?", (f'%"{t}"%',))["n"]
            if n < THEMEN_VORRAT_MIN:
                bestand[t] = n
        self._knapp_bestand = bestand
        return sorted(bestand, key=bestand.get)

    def _themen_nachschub(self) -> bool:
        """Eine Suche für das knappste Thema eines Themensenders – auch wenn das Suchbudget schon verbraucht ist
        (aus der eigenen Reserve). Gesucht wird mit den Suchbegriffen des passenden Interesses."""
        budget = int(load_config().get("daily_search_budget", 3000))
        kosten = youtube.QUOTA_COST["search"]
        if youtube.quota_used() + kosten > KONTINGENT_GRENZE:
            return False
        knapp = self.knappe_themen()
        # Die Reserve gehört den Themensendern allein: Videothek- und Seriensuchen dürfen sie nicht aufbrauchen
        heute = (db.now() - timedelta(hours=24)).isoformat(timespec="seconds")
        eigene = sum(int(r["units"] or kosten) for r in db.rows(
            f"SELECT units FROM search_runs WHERE path='interesse' AND ts>=? AND interest_id IN "
            f"({','.join('?' * len(knapp)) or 'NULL'})", (heute, *knapp)))
        if youtube.quota_used("search") + kosten > budget + THEMEN_RESERVE and eigene + kosten > THEMEN_RESERVE:
            return False
        tag = (db.now() - timedelta(hours=QUERY_COOLDOWN_H["interesse"])).isoformat(timespec="seconds")
        interessen = {it.id: it for it in load_interests()}
        for thema in knapp:
            it = interessen.get(thema)
            if not it:
                continue
            leer = getattr(self, "_knapp_bestand", {}).get(thema, THEMEN_LEER) < THEMEN_LEER
            abstand = THEMEN_LEER_ABSTAND_MIN if leer else THEMEN_ABSTAND_MIN
            seit = (db.now() - timedelta(minutes=abstand)).isoformat(timespec="seconds")
            if db.one("SELECT 1 AS x FROM search_runs WHERE interest_id=? AND ts>=?", (thema, seit)):
                continue
            schon = {r["query"] for r in db.rows("SELECT query FROM search_runs WHERE interest_id=? AND ts>=?", (thema, tag))}
            begriffe = list(it.queries) + list(it.related)
            if thema == "musikclips":                 # Clips der Künstler, die du gern hörst, zuerst
                from . import musik
                begriffe = musik.suchbegriffe() + begriffe
            frei = [q for q in begriffe if q not in schon]
            if not frei:
                continue
            self._run_search("interesse", {"query": frei[0], "interest_id": thema})
            self.state["last_action"] = f"Nachschub für Themensender: {it.label}"
            return True
        return False

    def _search_next(self) -> bool:
        if youtube.quota_used("search") + youtube.QUOTA_COST["search"] > int(load_config().get("daily_search_budget", 3000)):
            self.state["last_action"] = "Suchbudget für heute aufgebraucht"
            return False
        # Neu notierte Favoriten haben Vorrang vor allen anderen Suchwegen
        urgent = self._plan_query("favoriten")
        if urgent and urgent.get("urgent"):
            self._run_search("favoriten", urgent)
            return True
        budgets = self.path_budgets()
        # Suchweg mit dem größten verbleibenden Anteil zuerst
        order = sorted(budgets, key=lambda p: (budgets[p]["budget"] - budgets[p]["used"]) / max(1, budgets[p]["budget"]),
                       reverse=True)
        for path in order:
            b = budgets[path]
            if b["budget"] - b["used"] < youtube.QUOTA_COST["search"]:
                continue
            plan = self._plan_query(path)
            if plan:
                self._run_search(path, plan)
                return True
        self.state["last_action"] = "keine Suche fällig"
        return False

    def _videothek(self) -> None:
        """Videothek: eigene, sparsame Suche nach Filmen/Vorspännen/Trailern und Abgleich mit Wikidata."""
        from . import videothek
        try:
            meldung = videothek.takt(youtube)
        except youtube.YouTubeError:
            raise
        except Exception as e:      # Wikidata/Netz: die übrige Beschaffung darf daran nicht hängen
            print(f"Videothek: {type(e).__name__}: {e}")
            return
        if meldung:
            self.state["last_action"] = meldung
        from . import serien                 # Serien: Wikipedia-Listen, gezielte Suche nach ganzen Folgen, Cover
        try:
            meldung = serien.takt(youtube)
        except youtube.YouTubeError:
            raise
        except Exception as e:
            print(f"Serien: {type(e).__name__}: {e}")
            return
        if meldung:
            self.state["last_action"] = meldung

    def _recent_queries(self, path: str) -> set[str]:
        limit = (db.now() - timedelta(hours=QUERY_COOLDOWN_H[path])).isoformat(timespec="seconds")
        return {r["query"] for r in db.rows("SELECT query FROM search_runs WHERE path=? AND ts >= ?", (path, limit))}

    def _plan_query(self, path: str) -> dict | None:
        """Nächste fällige Suche eines Suchwegs: dict(query, interest_id, published_after, order, duration)."""
        recent = self._recent_queries(path)
        interests = load_interests()
        counts = Counter(r["interest_id"] for r in db.rows(
            "SELECT interest_id FROM search_runs WHERE path=? AND interest_id IS NOT NULL", (path,)))
        # Interessen mit höherem Gewicht und weniger bisherigen Suchen kommen zuerst
        # Themen eines Themensenders (z. B. Comedy) mit wenig Vorrat werden zuerst gesucht
        from . import sender as sd
        knapp = set()
        for t in sd.themen_bedarf():
            n = db.one("SELECT COUNT(*) AS n FROM videos WHERE status='geeignet' AND topics LIKE ?", (f'%"{t}"%',))["n"]
            if n < THEMEN_VORRAT_MIN:
                knapp.add(t)
        ranked = sorted(interests, key=lambda it: (it.id not in knapp, counts.get(it.id, 0) / max(0.2, it.base_weight)))

        def first_due(candidates):
            for q, iid in candidates:
                if q and q not in recent:
                    return q, iid
            return None

        if path == "favoriten":
            ever = {r["query"] for r in db.rows("SELECT DISTINCT query FROM search_runs WHERE path='favoriten'")}
            favs = db.rows("SELECT * FROM favorites ORDER BY position, id")
            plans = []
            for f in favs:
                if f["kind"] == "kanal":
                    if not f["channel_id"] and not f["note"] and f["text"] not in recent:
                        plans.append({"query": f["text"], "fav_id": f["id"], "channel_lookup": True,
                                      "urgent": f["text"] not in ever})
                    continue
                qs = [q.format(t=f["text"]) for q in FAV_QUERIES.get(f["kind"], ["{t}"])]
                due = [q for q in qs if q not in recent]
                if due:
                    plans.append({"query": due[0], "fav_id": f["id"], "urgent": not any(q in ever for q in qs)})
            plans.sort(key=lambda p: not p["urgent"])  # nie gesuchte zuerst, sonst Reihenfolge auf dem Zettel
            return plans[0] if plans else None

        if path == "interesse":
            hit = first_due([(q, it.id) for it in ranked for q in it.queries])
            return hit and {"query": hit[0], "interest_id": hit[1]}

        if path == "umfeld":
            learned = [(f"{tok} Dokumentation", None) for tok in self._learned_bridges()]
            static = [(q, it.id) for it in ranked for q in it.related]
            # abwechselnd gelernte und feste Brücken
            mixed = [x for pair in zip(learned, static) for x in pair] + learned[len(static):] + static[len(learned):]
            hit = first_due(mixed)
            return hit and {"query": hit[0], "interest_id": hit[1]}

        if path == "kanal":
            hit = first_due([(q, it.id) for it in ranked for q in it.queries[:1]])
            return hit and {"query": hit[0], "interest_id": hit[1], "order": "viewCount", "duration": "long"}

        if path == "ereignis":
            current = [it for it in ranked if it.current]
            cands = [(q, it.id) for it in current for q in it.queries] + [("Nachrichten heute", None),
                                                                           ("Weltnachrichten aktuell", None)]
            hit = first_due(cands)
            return hit and {"query": hit[0], "interest_id": hit[1],
                            "published_after": db.now() - timedelta(hours=24)}

        if path == "themen":
            try:
                fields = json.loads(EXPLORE_FIELDS.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                fields = []
            hit = first_due([(q, None) for q in fields])
            return hit and {"query": hit[0], "interest_id": None}
        return None

    @staticmethod
    def _learned_bridges(limit: int = 6) -> list[str]:
        """Begriffe, die in gern gesehenen Videos wiederholt vorkommen, aber noch zu keinem Interesse gehören."""
        from .profile import compute
        p = compute()
        liked = set(p.completed) | {r["video_id"] for r in db.rows(
            "SELECT DISTINCT video_id FROM events WHERE type='feedback' AND payload LIKE '%\"up\"%'")}
        if not liked:
            return []
        known = {k.lower() for it in load_interests(active_only=False) for k in it.keywords}
        tokens: Counter = Counter()
        marks = ",".join("?" * len(liked))
        for r in db.rows(f"SELECT title FROM videos WHERE video_id IN ({marks})", list(liked)):
            words = {w for w in re.findall(r"[a-zäöüß]{5,}", (r["title"] or "").lower())}
            tokens.update(w for w in words if w not in _STOP and not any(w.startswith(k) for k in known))
        return [w for w, n in tokens.most_common(limit * 2) if n >= 2][:limit]

    def _run_search(self, path: str, plan: dict) -> None:
        self._last_search = time.time()
        known_channels = {r["channel_id"] for r in db.rows("SELECT channel_id FROM channels")}
        run = {"results": 0, "new": 0, "new_channels": 0, "error": None, "units": youtube.QUOTA_COST["search"]}
        try:
            if plan.get("channel_lookup"):
                self._lookup_channel(plan, run, known_channels)
                return
            ids = youtube.search_ids(plan["query"], 50, plan.get("published_after"), plan.get("order"), plan.get("duration"))
            run["results"] = len(ids)
            if ids:
                details = youtube.video_details(ids)
                run["units"] += (len(ids) + 49) // 50
                # Umfeld-Funde bekommen bewusst kein Interessen-Thema geschenkt: sie sind Brücken, keine Treffer
                if path == "favoriten":
                    source = f"fav:{plan['fav_id']}:{plan['query']}"
                elif path == "umfeld":
                    source = f"bridge:{plan.get('interest_id') or ''}:{plan['query']}"
                else:
                    source = f"search:{plan.get('interest_id') or ''}:{plan['query']}"
                run["new"] = ingest(details, source,
                                    hint=plan.get("interest_id") if path not in ("umfeld", "favoriten") else None)
                run["new_channels"] = len({d["channel_id"] for d in details} - known_channels)
        except youtube.YouTubeError as e:
            run["error"] = str(e)
            raise
        finally:
            with db.tx() as conn:
                conn.execute(
                    "INSERT INTO search_runs (ts, path, interest_id, query, results, new_videos, new_channels, units, error) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (db.now_iso(), path, plan.get("interest_id"), plan["query"], run["results"], run["new"],
                     run["new_channels"], run["units"], run["error"]))
        if not plan.get("channel_lookup"):
            self.state["last_action"] = (f"Suchweg {path}: „{plan['query']}“ – {run['results']} Treffer, "
                                         f"{run['new']} neue Videos, {run['new_channels']} neue Kanäle")

    def _lookup_channel(self, plan: dict, run: dict, known_channels: set[str]) -> None:
        """Kanal-Favorit auflösen: Kanalsuche, besten Treffer in den Pool, Feed sofort lesen."""
        from .favorites import set_channel
        found = youtube.search_channels(plan["query"])
        run["results"] = len(found)
        if not found:
            with db.tx() as conn:
                conn.execute("UPDATE favorites SET note='kein Kanal gefunden' WHERE id=?", (plan["fav_id"],))
            self.state["last_action"] = f"Kanal „{plan['query']}“ nicht gefunden"
            return
        name = plan["query"].lower()
        best = next((c for c in found if c["title"].lower() == name), None) or \
            next((c for c in found if name in c["title"].lower()), None) or found[0]
        set_channel(plan["fav_id"], best["channel_id"], best["title"], f"gefunden: {best['title']}")
        run["new_channels"] = int(best["channel_id"] not in known_channels)
        _, ids = youtube.channel_feed_ids(best["channel_id"])
        if ids:
            run["new"] = ingest(youtube.video_details(ids), f"fav:{plan['fav_id']}:{plan['query']}")
            run["units"] += 1
        with db.tx() as conn:
            conn.execute("UPDATE channels SET last_feed_at=? WHERE channel_id=?", (db.now_iso(), best["channel_id"]))
        self.state["last_action"] = f"Kanal „{best['title']}“ gefunden und in den Pool aufgenommen ({run['new']} neue Videos)"


def _quota_day_of(ts: str) -> str:
    dt = db.parse_ts(ts)
    if not dt:
        return ""
    try:
        from zoneinfo import ZoneInfo
        return dt.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
    except Exception:
        return (dt - timedelta(hours=8)).date().isoformat()


fetcher = Fetcher()

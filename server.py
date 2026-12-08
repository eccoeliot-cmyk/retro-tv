"""Persönlicher Fernsehsender – lokaler Server (Stufe 1).

Nur Python-Standardbibliothek.  Start:  python server.py  →  http://127.0.0.1:8765
"""

from __future__ import annotations

import json
import threading
import os
import re
import sqlite3
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tv import catalog, db, favorites, history, llm, planner, regie, youtube
from tv.analysis import analyst
from tv.config import STATIC, load_config, save_config
from tv.fetcher import fetcher
from tv.profile import compute

try:                                   # Sendeverwaltung: fehlt das Modul, läuft der Sender wie bisher
    from tv import sehverzeichnis
except ImportError:
    sehverzeichnis = None
try:
    from tv import hintergrunddienst, sendesteuerung, zeitverwaltung
except ImportError:
    hintergrunddienst = None

HOST = "127.0.0.1"
PORT = int(os.environ.get("TV_PORT", "8765"))

EVENT_TYPES = {
    "power_on", "load", "ready", "playing", "paused", "ended", "heartbeat",
    "skip", "abort", "error", "feedback", "autoplay_next", "umschalten", "skip_vorschau", "videothek",
}


# --------------------------------------------------------------------------- Abfragen für die Oberfläche

def _sehverzeichnis_zaehlung() -> dict:
    try:
        return {r["zustand"]: r["n"] for r in db.rows("SELECT zustand, COUNT(*) n FROM sehfortschritt GROUP BY zustand")}
    except sqlite3.Error:
        return {}


def _sendeverwaltung_status() -> dict | None:
    if hintergrunddienst is None:
        return None
    try:
        conn = db.connect()
        try:
            from tv import programmabgleich
            return {**programmabgleich.anzeige(conn), "dienst": hintergrunddienst.dienst.state,
                    "nachholpool_offen": conn.execute("SELECT COUNT(*) FROM nachholpool WHERE stand='offen'").fetchone()[0],
                    "archiv": conn.execute("SELECT COUNT(*) FROM sendearchiv").fetchone()[0]}
        finally:
            conn.close()
    except sqlite3.Error as e:
        return {"fehler": str(e)}


def status() -> dict:
    counts = lambda sql: {r["k"]: r["n"] for r in db.rows(sql)}
    return {
        "has_key": youtube.has_key(),
        "tmdb": bool(load_config().get("tmdb_api_key")),
        "languages": load_config().get("languages", ["de"]),
        "sehverzeichnis": _sehverzeichnis_zaehlung(),
        "sendeverwaltung": _sendeverwaltung_status(),
        "eilmeldung": planner._eilmeldung_anzeige(),
        "llm": {**llm.status(), "mini_ki": llm.mini_status(), "has_key": bool(load_config().get("llm_api_key")),
                "background": bool(load_config().get("llm_background")), "analyzed": db.one("SELECT COUNT(*) AS n FROM video_analysis")["n"],
                "last": analyst.state["last"]},
        "quota_used": youtube.quota_used(),
        "quota_search": youtube.quota_used("search"),
        "search_budget": int(load_config().get("daily_search_budget", 3000)),
        "videos": counts("SELECT status AS k, COUNT(*) AS n FROM videos GROUP BY status"),
        "channels": counts("SELECT status AS k, COUNT(*) AS n FROM channels GROUP BY status"),
        "events": db.one("SELECT COUNT(*) AS n FROM events")["n"],
        "fetcher": fetcher.state,
        "data_dir": str(db.db_path().parent),
        "searches": db.rows("SELECT ts, path, query, results, new_videos, new_channels, error FROM search_runs "
                            "ORDER BY id DESC LIMIT 8"),
        "paths": fetcher.path_budgets(),
        "duplicates": db.one("SELECT COUNT(*) AS n FROM videos WHERE exclude_reason='Doppelung'")["n"],
    }


def channels_view(status_filter: str, q: str) -> list[dict]:
    sql = """SELECT c.channel_id, c.title, c.status, c.status_by, c.kind, c.kind_by, c.hits,
                    (SELECT COUNT(*) FROM videos v WHERE v.channel_id=c.channel_id AND v.status='geeignet') AS videos,
                    (SELECT COUNT(*) FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                      WHERE v.channel_id=c.channel_id AND s.started_at IS NOT NULL) AS aired
             FROM channels c WHERE 1=1"""
    params: list = []
    if status_filter:
        sql += " AND c.status=?"
        params.append(status_filter)
    if q:
        sql += " AND c.title LIKE ?"
        params.append(f"%{q}%")
    sql += """ ORDER BY CASE c.status WHEN 'pool' THEN 0 WHEN 'probe' THEN 1 WHEN 'entdeckt' THEN 2
                                   WHEN 'zurueckgestellt' THEN 3 ELSE 4 END, videos DESC LIMIT 80"""
    p = compute()
    out = db.rows(sql, params)
    for c in out:
        c["score"] = round(p.channel_score.get(c["channel_id"], 0.0), 2)
    return out


def interests_view() -> list[dict]:
    p = compute()
    counts = {}
    for r in db.rows("SELECT topics FROM videos WHERE status='geeignet'"):
        for t in json.loads(r["topics"] or "[]"):
            counts[t] = counts.get(t, 0) + 1
    herkunft = {r["id"]: r["herkunft"] for r in db.rows("SELECT id, herkunft FROM interests")}
    out = []
    for it in catalog.load_interests(active_only=False):
        out.append({
            "id": it.id, "label": it.label, "keywords": it.keywords, "queries": it.queries,
            "base_weight": it.base_weight, "weight": round(p.weights.get(it.id, 0), 3),
            "learned": round(p.learned.get(it.id, 0), 3), "current": it.current, "active": it.active,
            "videos": counts.get(it.id, 0), "saturation": round(p.saturation.get(it.id, 0), 2), "auto": herkunft.get(it.id) == "auto",
        })
    return out


def machart_view() -> dict:
    p = compute()
    labels = {"nachricht": "Nachrichten", "kurzbeitrag": "Kurzbeiträge", "reportage": "Reportagen", "doku": "Dokus"}
    return {"formats": [{"id": f, "label": labels[f], "score": round(p.format_score.get(f, 0.0), 2)} for f in labels],
            "too_long": round(p.too_long, 2), "views": p.views}


def save_interest(body: dict) -> None:
    label = str(body.get("label", "")).strip()[:60]
    iid = str(body.get("id") or "").strip() or catalog.slugify(label)
    existing = db.one("SELECT * FROM interests WHERE id=?", (iid,))
    if not existing and not label:
        raise ValueError("Bezeichnung fehlt")

    def as_list(v, fallback):
        if v is None:
            return fallback
        items = v if isinstance(v, list) else str(v).split(",")
        return [s.strip() for s in items if str(s).strip()][:40]

    kws = as_list(body.get("keywords"), json.loads(existing["keywords"]) if existing else [])
    qs = as_list(body.get("queries"), json.loads(existing["queries"]) if existing else [])
    related = as_list(body.get("related"), json.loads(existing["related"] or "[]") if existing else [])
    if not kws:
        raise ValueError("Mindestens ein Stichwort nötig")
    weight = float(body.get("base_weight", existing["base_weight"] if existing else 1.0))
    weight = min(3.0, max(0.0, weight))
    current = int(bool(body.get("current", existing["current"] if existing else False)))
    active = int(bool(body.get("active", existing["active"] if existing else True)))
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO interests (id, label, keywords, queries, related, base_weight, current, active, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET label=excluded.label, keywords=excluded.keywords,
                 queries=excluded.queries, related=excluded.related, base_weight=excluded.base_weight,
                 current=excluded.current, active=excluded.active""",
            (iid, label or existing["label"], json.dumps(kws, ensure_ascii=False), json.dumps(qs, ensure_ascii=False),
             json.dumps(related, ensure_ascii=False), weight, current, active, db.now_iso()))
    if not existing or body.get("keywords") is not None:
        catalog.reclassify_all()


# --------------------------------------------------------------------------- HTTP

LOKALE_NAMEN = {"127.0.0.1", "localhost", "[::1]"}


class Handler(BaseHTTPRequestHandler):
    server_version = "PersonalTV/0.2"

    def _vertraut(self, post: bool) -> bool:
        """Nur die eigene Seite darf den Sender steuern: Host muss lokal sein (gegen DNS-Rebinding), und bei POST
        muss ein mitgeschickter Origin derselbe lokale Sender sein (gegen fremde Webseiten im selben Browser)."""
        host = (self.headers.get("Host") or "").lower()
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if name not in LOKALE_NAMEN:
            return False
        if post:
            origin = (self.headers.get("Origin") or "").lower()
            if origin and urllib.parse.urlparse(origin).netloc != host:
                return False
        return True

    def log_message(self, fmt, *args):
        first = str(args[0]) if args else ""
        if "/api/events" not in first and "/api/status" not in first and "/api/lebenszeichen" not in first and "/api/program " not in first and "/api/fernbedienung/" not in first:
            super().log_message(fmt, *args)

    def send_json(self, obj, status_code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > 4_000_000:          # Verlauf-Import kann groß sein (lokaler Server)
            raise ValueError("Anfrage zu groß")
        data = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("JSON-Objekt erwartet")
        return data

    def serve_static(self, rel: str) -> None:
        path = (STATIC / rel).resolve()
        if STATIC not in path.parents or not path.is_file():
            self.send_error(404)
            return
        ctype = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}.get(path.suffix)
        if ctype:
            ctype += "; charset=utf-8"
        else:
            ctype = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(
                path.suffix.lower(), "application/octet-stream")
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200 if self.path in ("/", "/index.html") else 404)
        self.end_headers()

    def do_GET(self):
        if not self._vertraut(post=False):
            return self.send_json({"error": "nur lokal"}, 403)
        url = urllib.parse.urlparse(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/index.html"):
                return self.serve_static("index.html")
            if url.path.startswith("/static/"):
                return self.serve_static(url.path[len("/static/"):])
            if url.path == "/api/status":
                return self.send_json(status())
            if url.path == "/api/program":
                return self.send_json(planner.program_view())
            if url.path == "/api/interests":
                return self.send_json({"interests": interests_view(), "machart": machart_view()})
            if url.path == "/api/sender/vorschlag":
                from tv import umwidmung
                return self.send_json({"vorschlag": umwidmung.vorschlag()})
            if url.path == "/api/sender/genres":
                from tv import umwidmung
                sid = (urllib.parse.parse_qs(url.query).get("id") or [""])[0]
                return self.send_json({"optionen": umwidmung.optionen(sid) if sid != "haupt" else []})
            if url.path == "/api/freunde":
                from tv import freunde
                return self.send_json({"mixe": [freunde.ansicht(m) for m in freunde.alle()]})
            if url.path == "/api/selbstbild":
                from tv import selbstbild
                return self.send_json(selbstbild.bericht())
            if url.path == "/api/gespeichert":
                from tv import gespeichert
                return self.send_json({"liste": gespeichert.liste()})
            if url.path == "/api/videothek":
                from tv import serien, videothek
                try:
                    kassetten = serien.kassetten()            # Serien: je Staffel eine Kassette
                except Exception as e:
                    print(f"Serien-Kassetten: {type(e).__name__}: {e}")
                    kassetten = []
                return self.send_json({"filme": videothek.regal() + kassetten, "stand": videothek.stand(),
                                       "wuensche": videothek.wuensche()})
            if url.path == "/api/videothek/zufall":    # Taste ZUFALL: guter, noch nicht gesehener Film
                from tv import videothek
                f = videothek.zufall()
                if not f:
                    return self.send_json({"error": "Gerade kein passender Film im Regal (ab 6,5, noch nicht gesehen)."}, 404)
                return self.send_json(f)
            if url.path == "/api/videothek/cover":
                from tv import serien, videothek
                kid = qs.get("id", "")
                datei = serien.cover_datei(kid) if kid.startswith("serie:") else videothek.cover_datei(kid)
                if not datei:
                    return self.send_error(404)
                inhalt = datei.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png" if datei.suffix == ".png" else "image/jpeg")
                self.send_header("Content-Length", str(len(inhalt)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(inhalt)
                return
            if url.path == "/api/history_import":
                return self.send_json(history.summary())
            if url.path == "/api/favorites":
                return self.send_json({"text": favorites.as_text(), "entries": favorites.overview()})
            if url.path == "/api/channels":
                return self.send_json({"channels": channels_view(qs.get("status", ""), qs.get("q", "").strip()),
                                       "kinds": catalog.CHANNEL_KINDS})
            if url.path == "/api/events":
                limit = max(1, min(int(qs.get("limit", 50)), 500))
                return self.send_json({"events": db.rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))})
            if url.path == "/api/verlauf":
                from tv import letztes
                return self.send_json({"verlauf": letztes.verlauf()})
            if url.path == "/api/history":
                return self.send_json({"history": db.rows(
                    """SELECT s.id, s.status, s.kind, s.reason, s.started_at, s.watched_s, v.title, v.channel_title, v.duration_s
                       FROM program_schedule s JOIN videos v ON v.video_id=s.video_id
                       WHERE s.started_at IS NOT NULL ORDER BY s.id DESC LIMIT 30""")})
            self.send_error(404)
        except (ValueError, KeyError) as e:
            self.send_json({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:                  # z. B. Datenbank kurz gesperrt: antworten statt Verbindung abbrechen
            print(f"GET {url.path}: {type(e).__name__}: {e}")
            try:
                self.send_json({"error": "Sender gerade beschäftigt – gleich noch einmal"}, 500)
            except OSError:
                pass

    def do_POST(self):
        if not self._vertraut(post=True):
            return self.send_json({"error": "nur lokal"}, 403)
        url = urllib.parse.urlparse(self.path)
        try:
            body = self.read_json()
            if url.path == "/api/fernbedienung/code":
                from tv import fernbedienung
                return self.send_json(fernbedienung.neuer_code())
            if url.path == "/api/fernbedienung/warte":
                from tv import fernbedienung
                return self.send_json(fernbedienung.warten(int(body.get("nach", -1)), body.get("zustand")))
            if url.path == "/api/fernbedienung/zustand":
                from tv import fernbedienung
                fernbedienung.zustand_setzen(body)
                return self.send_json({"ok": True})
            if url.path == "/api/fernbedienung/entkoppeln":
                from tv import fernbedienung
                return self.send_json({"entkoppelt": fernbedienung.alle_entkoppeln()})
            if url.path == "/api/events":
                etype = str(body.get("type", ""))
                if etype not in EVENT_TYPES:
                    return self.send_json({"error": f"Unbekannter Ereignistyp: {etype}"}, 400)
                payload = body.get("payload")
                ts = db.now_iso()
                with db.tx() as conn:
                    cur = conn.execute(
                        "INSERT INTO events (ts, session_id, video_id, type, position, duration, payload) VALUES (?,?,?,?,?,?,?)",
                        (ts, body.get("session_id"), body.get("video_id"), etype,
                         body.get("position"), body.get("duration"),
                         json.dumps(payload, ensure_ascii=False) if payload is not None else None))
                    if sehverzeichnis is not None:
                        try:
                            sehverzeichnis.melden(conn, body.get("video_id"), etype, body.get("position"),
                                                  body.get("duration"), ts)
                        except (TypeError, ValueError, sqlite3.Error) as e:   # Rohereignis bleibt in jedem Fall
                            print("Sehverzeichnis:", e)
                    if hintergrunddienst is not None:
                        try:
                            hintergrunddienst.player_ereignis(conn, etype, body.get("video_id"), body.get("position"),
                                                              payload if isinstance(payload, dict) else None)
                        except (TypeError, ValueError, sqlite3.Error) as e:
                            print("Sendesteuerung:", e)
                return self.send_json({"id": cur.lastrowid})

            if url.path == "/api/lebenszeichen":
                if hintergrunddienst is not None:
                    hintergrunddienst.lebenszeichen.melden(body.get("sichtbar"))
                return self.send_json({"ok": True})

            if url.path == "/api/program/start":
                planner.start_session()
                return self.send_json(planner.program_view())
            if url.path == "/api/program/advance":
                planner.advance(str(body.get("outcome", "")), body.get("position"), body.get("error_code"),
                                linear=body.get("linear") is True, retro=body.get("retro") is True)
                return self.send_json(planner.program_view())
            if url.path == "/api/programm/neu":          # Taste PROGRAMM
                ergebnis = planner.programm_neu()
                return self.send_json({**planner.program_view(), "neu": ergebnis})
            if url.path == "/api/sender/umwidmen":
                from tv import umwidmung
                sid = str(body.get("id", ""))
                try:
                    umwidmung.umwidmen(sid, str(body.get("genre", "")))
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                planner.sender_neu_planen(sid)
                return self.send_json(planner.program_view())
            if url.path == "/api/sender/nachfrage":
                from tv import umwidmung
                try:
                    umwidmung.antworten(str(body.get("id", "")), str(body.get("antwort", "")))
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                return self.send_json({"ok": True})
            if url.path == "/api/sender":
                pos = body.get("position")
                planner.umschalten(str(body.get("id", "")), float(pos) if isinstance(pos, (int, float)) else None,
                                   linear=body.get("linear", True) is not False)
                return self.send_json(planner.program_view())
            if url.path.startswith("/api/freunde/"):
                from tv import freunde
                aktion = url.path.rsplit("/", 1)[1]
                try:
                    if aktion == "erstellen":
                        mix = freunde.erstellen()
                    elif aktion == "pruefen":
                        return self.send_json(freunde.vorschau(str(body.get("code", ""))))
                    elif aktion == "uebernehmen":
                        mix = freunde.uebernehmen(str(body.get("code", "")), bool(body.get("mischen")))
                    elif aktion == "teilen":
                        mix = freunde.holen(str(body.get("schluessel", "")))
                        if not mix:
                            return self.send_json({"error": "Diesen Mix gibt es nicht mehr."}, 404)
                        return self.send_json({**freunde.ansicht(mix), **freunde.teilen(mix)})
                    elif aktion == "fixieren":
                        freunde.fixieren(str(body.get("schluessel", "")), bool(body.get("an")))
                        mix = freunde.holen(str(body.get("schluessel", "")))
                    elif aktion == "beenden":
                        freunde.beenden(str(body.get("schluessel", "")))
                        planner.replan()
                        return self.send_json({"mixe": [freunde.ansicht(m) for m in freunde.alle()]})
                    else:
                        return self.send_json({"error": "unbekannt"}, 404)
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                except youtube.YouTubeError as e:
                    return self.send_json({"error": f"YouTube: {e}"}, 502)
                planner.replan()                     # Mix-Plätze der nächsten Stunden sofort berücksichtigen
                if not mix:
                    return self.send_json({"error": "Diesen Mix gibt es nicht mehr."}, 404)
                return self.send_json({**freunde.ansicht(mix), **freunde.teilen(mix)})
            if url.path == "/api/pause/fortsetzen":      # LINEAR an: das Programm lief während der Pause weiter
                pos, dauer = body.get("position"), body.get("pause_s")
                if not isinstance(pos, (int, float)) or not isinstance(dauer, (int, float)) or dauer < 0:
                    return self.send_json({"error": "position und pause_s erwartet"}, 400)
                stelle = planner.pause_nachholen(float(pos), float(dauer))
                return self.send_json({**planner.program_view(), "stelle": stelle})
            if url.path == "/api/gespeichert":
                from tv import gespeichert
                e = gespeichert.speichern(str(body.get("video_id", "")), body.get("position"))
                return self.send_json({"eintrag": e, "liste": gespeichert.liste()})
            if url.path == "/api/letztes":
                from tv import letztes
                pos = body.get("position")
                return self.send_json({"eintrag": letztes.merken(str(body.get("video_id", "")),
                                                                 float(pos) if isinstance(pos, (int, float)) else None,
                                                                 body.get("kind"))})
            if url.path == "/api/letztes/abspielen":
                try:
                    e = planner.letztes_abspielen(str(body.get("aktuell") or "") or None)
                except ValueError as err:
                    return self.send_json({"error": str(err)}, 404)
                return self.send_json({**planner.program_view(), "letztes": e})
            if url.path == "/api/verlauf/abspielen":
                try:
                    e = planner.verlauf_abspielen(str(body.get("video_id", "")), bool(body.get("ab_stelle")))
                except ValueError as err:
                    return self.send_json({"error": str(err)}, 404)
                return self.send_json({**planner.program_view(), "verlauf": e})
            if url.path == "/api/gespeichert/abspielen":
                planner.gespeichert_abspielen(str(body.get("video_id", "")), bool(body.get("ab_stelle")))
                return self.send_json(planner.program_view())
            if url.path == "/api/gespeichert/loeschen":
                from tv import gespeichert
                gespeichert.loeschen(int(body.get("id", 0)))
                return self.send_json({"liste": gespeichert.liste()})
            if url.path == "/api/videothek/abspielen":
                planner.KASSETTE_HINWEIS["text"] = None
                planner.videothek_abspielen(str(body.get("id", "")), bool(body.get("vorspann", True)),
                                            str(body["ab"]) if body.get("ab") else None)
                return self.send_json({**planner.program_view(), "hinweis": planner.KASSETTE_HINWEIS["text"]})
            if url.path == "/api/program/skip_planned":
                row = planner.skip_planned(int(body.get("id", 0)))
                if not row:
                    return self.send_json({"error": "Diese Sendung ist nicht mehr in der Vorschau."}, 400)
                if row["kind"] in planner.VIDEOTHEK_ARTEN:     # selbst gewählt: Streichen ist kein „kein Interesse“
                    return self.send_json(planner.program_view())
                with db.tx() as conn:
                    conn.execute("INSERT INTO events (ts, session_id, video_id, type, payload) VALUES (?,?,?,?,?)",
                                 (db.now_iso(), body.get("session_id"), row["video_id"], "skip_vorschau",
                                  json.dumps({"schedule_id": row["id"]})))
                return self.send_json(planner.program_view())
            if url.path == "/api/program/replan":
                planner.replan(keep_next=False)
                return self.send_json(planner.program_view())

            if url.path == "/api/directive/enough":
                text = planner.add_directive_enough(str(body.get("video_id", "")))
                planner.replan()
                return self.send_json({"label": text, **planner.program_view()})
            if url.path == "/api/videothek/ki":        # KI an: ein paar Sätze zum Film neben dem großen Cover
                from tv import videothek
                text = videothek.ki_text(str(body.get("id", ""))) if llm.model() else None
                return self.send_json({"text": text, "ki": bool(llm.model())})
            if url.path == "/api/videothek/wunsch":    # Suche im Regal ohne Treffer → beim nächsten Lauf auf YouTube
                from tv import videothek
                return self.send_json({**videothek.wunsch_merken(str(body.get("text", ""))), "wuensche": videothek.wuensche()})
            if url.path == "/api/regie":
                result = regie.interpret(str(body.get("text", "")))
                if not result["actions"]:
                    hint = ("Das habe ich nicht verstanden. Beispiele: „Heute keine Politik“, „Mehr Dokus“, "
                            "„Nur kurze Sachen für 2 Stunden“, „Nichts mehr von <Kanal>“, "
                            "„Ich interessiere mich zunehmend für Raumfahrt“.")
                    if not llm.model():
                        hint += " Mit Qwen (Ollama) verstehe ich auch freiere Wünsche."
                    return self.send_json({"understood": False, "message": hint, **planner.program_view()})
                done = regie.apply(result["actions"])
                planner.replan()
                return self.send_json({"understood": True, "done": done, "source": result["source"],
                                       **planner.program_view()})
            if url.path == "/api/directive/remove":
                planner.remove_directive(int(body.get("id", 0)))
                planner.replan()
                return self.send_json(planner.program_view())

            if url.path == "/api/favorites":
                text = str(body.get("text", ""))
                if len(text) > 20_000:
                    return self.send_json({"error": "Zettel zu lang"}, 400)
                new_ids = favorites.save(text)
                planner.replan()
                if new_ids:
                    fetcher.trigger(search_now=True)
                return self.send_json({"text": favorites.as_text(), "entries": favorites.overview(),
                                       "new": len(new_ids)})

            if url.path == "/api/interests":
                save_interest(body)
                planner.replan()
                return self.send_json({"interests": interests_view()})

            if url.path == "/api/channels":
                cid = str(body.get("channel_id", ""))
                with db.tx() as conn:
                    if "status" in body:
                        st = str(body["status"])
                        if st not in ("pool", "probe", "zurueckgestellt", "ausgeschlossen"):
                            return self.send_json({"error": "Ungültiger Status"}, 400)
                        conn.execute("UPDATE channels SET status=?, status_by='nutzer' WHERE channel_id=?", (st, cid))
                    if "kind" in body:
                        kind = body["kind"] or None
                        if kind is not None and kind not in catalog.CHANNEL_KINDS:
                            return self.send_json({"error": "Ungültige Kanalart"}, 400)
                        conn.execute("UPDATE channels SET kind=?, kind_by='nutzer' WHERE channel_id=?", (kind, cid))
                if body.get("replan", True):
                    planner.replan()
                return self.send_json(planner.program_view())

            if url.path == "/api/history_import":
                if isinstance(body.get("entries"), list):
                    # Takeout-Datei, in der Oberfläche vorverdichtet
                    result = history.import_entries(history.clean_entries(body["entries"]))
                else:
                    text = str(body.get("text", ""))
                    if len(text) > 3_000_000:
                        return self.send_json({"error": "Text zu lang"}, 400)
                    result = history.import_text(text)
                planner.replan()
                fetcher.trigger()
                return self.send_json(result)
            if url.path == "/api/history_import/clear":
                history.clear()
                planner.replan()
                return self.send_json(history.summary())

            if url.path == "/api/fetch":
                fetcher.trigger(search_now=True)
                return self.send_json({"ok": True})

            if url.path == "/api/llm/mini_laden":       # nur auf Knopfdruck in den Einstellungen
                fehler = llm.mini_laden()
                return self.send_json({"error": fehler}, 400) if fehler else self.send_json({"ok": True})

            if url.path == "/api/config":
                cfg = load_config()
                key = str(body.get("youtube_api_key", "")).strip()
                if key:
                    if not re.fullmatch(r"[\w-]{30,60}", key):
                        return self.send_json({"error": "Das sieht nicht nach einem API-Schlüssel aus."}, 400)
                    cfg["youtube_api_key"] = key
                for field in ("region", "language"):
                    if body.get(field):
                        cfg[field] = str(body[field])[:5]
                if "llm_api_key" in body:
                    lkey = str(body.get("llm_api_key") or "").strip()
                    if len(lkey) > 300 or re.search(r"\s", lkey):
                        return self.send_json({"error": "Das sieht nicht nach einem Schlüssel aus."}, 400)
                    cfg["llm_api_key"] = lkey
                    llm.reset()
                if "tmdb_api_key" in body:
                    tkey = str(body.get("tmdb_api_key") or "").strip()
                    if tkey and not (re.fullmatch(r"[0-9a-f]{32}", tkey) or re.fullmatch(r"eyJ[\w.-]{20,1000}", tkey)):
                        return self.send_json({"error": "Das sieht nicht nach einem TMDB-Schlüssel aus "
                                                        "(API-Schlüssel mit 32 Zeichen oder Lesezugriffs-Token)."}, 400)
                    cfg["tmdb_api_key"] = tkey
                if "ki" in body:
                    cfg["ki"] = bool(body["ki"])
                    llm.reset()
                if body.get("llm_mini") in ("cpu", "gpu", "aus"):
                    cfg["llm_mini"] = body["llm_mini"]
                    llm.reset()
                if "llm_background" in body:
                    cfg["llm_background"] = bool(body["llm_background"])
                langs_changed = False
                if isinstance(body.get("languages"), list):
                    langs = [str(l).lower() for l in body["languages"] if re.fullmatch(r"[a-zA-Z]{2}", str(l))]
                    if not langs:
                        return self.send_json({"error": "Mindestens eine Sprache nötig"}, 400)
                    langs_changed = langs != cfg.get("languages")
                    cfg["languages"] = langs
                save_config(cfg)
                if langs_changed:
                    catalog.apply_languages()
                    planner.replan()
                fetcher.trigger()
                return self.send_json({"ok": True, "has_key": bool(cfg.get("youtube_api_key"))})
            self.send_error(404)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            self.send_json({"error": str(e)}, 400)
        except youtube.YouTubeError as e:
            self.send_json({"error": str(e), "reason": e.reason}, e.status)


def maintenance() -> None:
    """Einmalig beim Start: Kanalarten nachtragen, Doppelungen im ganzen Archiv suchen."""
    with db.tx() as conn:
        # Automatisch erkannte Arten werden neu bestimmt (Muster können sich verbessern), eigene Angaben bleiben
        for c in conn.execute("SELECT channel_id, title FROM channels WHERE kind_by IS NULL OR kind_by='auto'").fetchall():
            conn.execute("UPDATE channels SET kind=?, kind_by='auto' WHERE channel_id=?",
                         (catalog.detect_channel_kind(c["title"] or ""), c["channel_id"]))
    back = catalog.apply_languages()
    if back:
        print(f"Sprachfilter neu angewendet: {back:+d} sendefähige Videos")
    n = catalog.dedupe()
    catalog.expire_news()
    if n:
        print(f"Doppelungen aussortiert: {n}")


def videothek_pruefen() -> None:
    """Beim Start: Videothek-Links prüfen, nicht mehr Verfügbares aus dem Regal nehmen."""
    from tv import videothek
    try:
        videothek.unerkannte_neu_pruefen()
        n = videothek.verlorene_cover_freigeben()
        if n:
            print(f"Videothek: {n} Cover-Dateien fehlen – werden neu geladen")
        n = videothek.falsch_gesperrte_freigeben()
        if n:
            print(f"Videothek: {n} Filme zu Unrecht gesperrter Kanäle wieder einsortiert")
    except Exception as e:
        print(f"Videothek-Freigabe: {type(e).__name__}: {e}")
    if not youtube.has_key():
        return
    try:
        n = videothek.verfuegbarkeit_pruefen(youtube)
        if n:
            print(f"Videothek: {n} nicht mehr verfügbare Videos entfernt")
    except Exception as e:      # ohne Netz o. Ä.: beim nächsten Start erneut
        print(f"Videothek-Prüfung: {type(e).__name__}: {e}")


class TVServer(ThreadingHTTPServer):
    """Belegt den Port exklusiv: ein zweiter Sender auf demselben Port bricht ab, statt mitzulaufen.

    (Pythons HTTPServer setzt SO_REUSEADDR – unter Windows dürfen damit zwei Prozesse denselben
    Port belegen und gleichzeitig in dieselbe Datenbank schreiben.)
    """
    allow_reuse_address = False

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _port_belegen() -> TVServer:
    """Port exklusiv belegen. Antwortet dort schon ein Sender → abbrechen. Hält Windows den Port nach
    einem Neustart nur kurz fest (niemand antwortet), bis zu 30 Sekunden erneut versuchen."""
    import socket
    import time
    for versuch in range(16):
        try:
            return TVServer((HOST, PORT), Handler)
        except OSError:
            try:
                socket.create_connection((HOST, PORT), timeout=2).close()
                antwortet = True
            except OSError:
                antwortet = False
            if antwortet:
                print(f"Port {PORT} ist schon belegt – der Sender läuft bereits. Dieser Start wird abgebrochen.")
                raise SystemExit(1)
            if versuch == 0:
                print(f"Port {PORT} ist noch kurz gesperrt – warte …")
            time.sleep(2)
    print(f"Port {PORT} bleibt gesperrt. Dieser Start wird abgebrochen.")
    raise SystemExit(1)


def main() -> None:
    server = _port_belegen()
    try:
        ziel = db.sichern()
        if ziel:
            print(f"Sicherung:                   {ziel}")
    except Exception as e:
        print(f"Sicherung: {type(e).__name__}: {e}")
    threading.Thread(target=db.sicherung_dauerlauf, daemon=True, name="sicherung").start()
    db.init()
    maintenance()
    analyst.start()
    fetcher.start()
    threading.Thread(target=videothek_pruefen, daemon=True, name="videothek-pruefung").start()
    from tv import videothek
    threading.Thread(target=videothek.abgleich_dauerlauf, daemon=True, name="videothek-abgleich").start()
    if hintergrunddienst is not None:
        hintergrunddienst.dienst.start(db.tx)
    from tv import fernbedienung
    fernbedienung.starten()
    print(f"Persönlicher Fernsehsender:  http://{HOST}:{PORT}")
    print(f"Datenbank:                   {db.db_path()}")
    server.serve_forever()


if __name__ == "__main__":
    main()

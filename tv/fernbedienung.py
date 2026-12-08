"""Fernbedienung übers Heimnetz (im Handy-Browser, gekoppelt per QR-Code).

Ablauf:
1. Der Fernseher (lokale Oberfläche) holt einen Kopplungscode: 4 Ziffern, 5 Minuten gültig, dazu ein QR-Code
   mit der Adresse der Fernbedienung samt Code.
2. Das Handy schickt den Code an den Heimnetz-Zugang (eigener Port, nur Fernbedienungs-Funktionen) und bekommt
   ein Geräte-Token. Gespeichert wird nur dessen SHA-256-Prüfsumme (fernbedienung.json im Datenordner).
3. Tasten landen in einer Warteschlange; die Fernseher-Seite holt sie per Long-Poll ab und führt sie aus.

Der Heimnetz-Zugang beantwortet nur Anfragen aus privaten Netzen (192.168.x, 10.x, 172.16–31.x) und bietet
weder Einstellungen noch Schlüssel noch Datenbankzugriff.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import qr
from .config import STATIC, data_dir

PORT = int(os.environ.get("TV_FB_PORT", "8770"))
CODE_GUELTIG_S = 300
CODE_FEHLVERSUCHE = 5          # danach verfällt der Code
WARTEN_S = 25                  # Long-Poll der Fernseher-Seite
TASTEN = {
    "power", "info", "ch+", "ch-", "vol+", "vol-", "mute", "play", "pause", "zurueck", "skip", "up", "down",
    "speichern", "laden", "videothek", "kon+", "kon-", "farbe+", "farbe-", "merken", "antenne", "roehre",
    "sperren", "ansicht", "linear", "programm", "video", "ki", "timer",
    *[str(i) for i in range(10)],
}

_lock = threading.Condition()
_code: dict = {}               # {"code", "bis", "fehl"}
_befehle: list[dict] = []      # {"id", "taste", "ts"}
_naechste_id = 1
_zustand: dict = {"ts": 0}     # zuletzt von der Fernseher-Seite gemeldet
_gesperrt_bis = 0.0
_fehl_gesamt = 0               # Fehlversuche über alle Codes hinweg; erst eine erfolgreiche Kopplung setzt zurück


def _datei() -> Path:
    return data_dir() / "fernbedienung.json"


def _geraete() -> list[dict]:
    try:
        return json.loads(_datei().read_text(encoding="utf-8")).get("geraete", [])
    except (OSError, ValueError):
        return []


def _geraete_speichern(liste: list[dict]) -> None:
    tmp = _datei().with_suffix(".tmp")
    tmp.write_text(json.dumps({"geraete": liste}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_datei())


def _pruefsumme(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_gueltig(token) -> bool:
    if not isinstance(token, str) or len(token) < 20:
        return False
    h = _pruefsumme(token)
    return any(secrets.compare_digest(g.get("h", ""), h) for g in _geraete())


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))       # sendet nichts, ermittelt nur die eigene Adresse im Heimnetz
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def neuer_code() -> dict:
    with _lock:
        _code.update(code=f"{secrets.randbelow(10000):04d}", bis=time.time() + CODE_GUELTIG_S)
        code = _code["code"]
    ip = lan_ip()
    url = f"http://{ip}:{PORT}/fb/?k={code}"
    return {"code": code, "ip": ip, "port": PORT, "url": url, "qr": qr.svg(url), "gueltig_s": CODE_GUELTIG_S,
            "geraete": len(_geraete())}


def koppeln(code, name: str = "") -> str | None:
    """Ein neuer Code setzt den Fehlerzähler nicht zurück: Nach je CODE_FEHLVERSUCHE Fehlern verfällt der Code und
    das Koppeln ruht – 30 s, beim nächsten Mal 60 s usw. (höchstens 1 Stunde). Durchprobieren lohnt so nicht."""
    global _gesperrt_bis, _fehl_gesamt
    with _lock:
        if time.time() < _gesperrt_bis or not _code or time.time() > _code["bis"]:
            return None
        if not isinstance(code, str) or not secrets.compare_digest(code.strip(), _code["code"]):
            _fehl_gesamt += 1
            if _fehl_gesamt % CODE_FEHLVERSUCHE == 0:
                _code.clear()
                _gesperrt_bis = time.time() + min(3600, 30 * 2 ** (_fehl_gesamt // CODE_FEHLVERSUCHE - 1))
            return None
        _code.clear()                           # ein Code koppelt genau ein Gerät
        _fehl_gesamt = 0
    token = secrets.token_urlsafe(32)
    liste = _geraete()
    liste.append({"h": _pruefsumme(token), "name": (name or "Handy")[:40], "seit": time.strftime("%Y-%m-%d %H:%M")})
    _geraete_speichern(liste)
    _melden({"taste": "_gekoppelt", "name": (name or "Handy")[:40]})   # Fernseher: Kopplungsfenster zu, Meldung
    return token


def alle_entkoppeln() -> int:
    n = len(_geraete())
    _geraete_speichern([])
    return n


def _melden(befehl: dict) -> None:
    global _naechste_id
    with _lock:
        _befehle.append({**befehl, "id": _naechste_id, "ts": time.time()})
        _naechste_id += 1
        del _befehle[:-50]
        _lock.notify_all()


def taste_senden(taste: str) -> bool:
    if taste not in TASTEN:
        return False
    _melden({"taste": taste})
    return True


_seiten: dict[str, dict] = {}     # je offener Fernseher-Seite der zuletzt gemeldete Zustand
SEITE_FRISCH_S = 60


def zustand_setzen(zustand) -> None:
    """Zustand einer Fernseher-Seite merken. Sind mehrere Seiten offen (z. B. zweiter Browser-Tab), zählt fürs Handy
    die eingeschaltete, sonst die zuletzt bediente – nicht einfach die, die zuletzt gemeldet hat."""
    if not isinstance(zustand, dict):
        return
    jetzt = time.time()
    _seiten[str(zustand.get("seite") or "?")[:40]] = {**zustand, "ts": jetzt}
    for k in [k for k, z in _seiten.items() if jetzt - z["ts"] >= SEITE_FRISCH_S]:
        del _seiten[k]
    beste = max(_seiten.values(), key=lambda z: (bool(z.get("an")),
                                               z.get("bedient") if isinstance(z.get("bedient"), (int, float)) else 0,
                                               z["ts"]))
    _zustand.clear()
    _zustand.update(beste)


def warten(nach: int, zustand: dict | None) -> dict:
    """Long-Poll der Fernseher-Seite: neue Tasten seit `nach` (wartet bis zu WARTEN_S)."""
    zustand_setzen(zustand)
    ende = time.time() + WARTEN_S
    with _lock:
        if nach < 0:                             # erster Aufruf: alte Tasten nicht nachholen
            return {"befehle": [], "nach": _naechste_id - 1}
        if nach > _naechste_id - 1:              # Seite kennt die Zählung eines früheren Servers (Neustart)
            nach = 0
        while True:
            neu = [b for b in _befehle if b["id"] > nach and time.time() - b["ts"] < 10]
            rest = ende - time.time()
            if neu or rest <= 0:
                return {"befehle": neu, "nach": max([nach] + [b["id"] for b in _befehle])}
            _lock.wait(rest)


def zustand_fuer_handy() -> dict:
    from . import sender
    frisch = time.time() - _zustand.get("ts", 0) < 60
    return {"sender": [{"taste": s.get("taste"), "name": s.get("name")} for s in sender.alle() if s.get("taste")],
            "fernseher": frisch, "an": bool(_zustand.get("an")) if frisch else False,
            "titel": _zustand.get("titel") if frisch else None, "kanal": _zustand.get("kanal") if frisch else None,
            "leds": [str(x) for x in (_zustand.get("leds") or [])][:20] if frisch else [],
            "oldschool": bool(_zustand.get("oldschool")) if frisch else None,
            "regal": bool(_zustand.get("regal")) if frisch else False,   # Videothek offen: Steuerkreuz = 2/4/6/8, OK = 5
            "meldung": _meldung() if frisch else None}


def _meldung() -> dict | None:
    """Eilmeldung oder Ansage, die gerade im Bild steht – fürs Display der Fernbedienung (nur kurze Texte)."""
    m = _zustand.get("meldung")
    if not isinstance(m, dict):
        return None
    return {"art": str(m.get("art") or "")[:20], "marke": str(m.get("marke") or "")[:20],
            "titel": str(m.get("titel") or "")[:200], "zusatz": str(m.get("zusatz") or "")[:120],
            "ts": m.get("ts") if isinstance(m.get("ts"), (int, float)) else 0}


def mix_vom_handy(code: str, aktion: str, raster=None) -> tuple[dict, int]:
    """Freundes-Mix, den das Handy gelesen (Foto → Raster) oder eingefügt hat. Nur ein gültiger Mix-Code wird
    angenommen – alles andere (fremde Links, Texte, andere QR-Codes) lehnt freunde.lesen() ab; geöffnet wird nichts."""
    from . import freunde, planner, qr, youtube
    if raster:
        if not isinstance(raster, list):
            return {"error": "ungültige Anfrage"}, 400
        try:
            code = qr.raster_lesen(raster)[:2000]
        except ValueError:
            return {"error": "Kein QR-Code erkannt – bitte näher und gerade noch einmal fotografieren."}, 400
    try:
        if aktion == "pruefen":
            return freunde.vorschau(code), 200
        if aktion not in ("uebernehmen", "mischen"):
            return {"error": "unbekannt"}, 400
        mix = freunde.uebernehmen(code, aktion == "mischen")
    except ValueError as e:
        return {"error": str(e)}, 400
    except youtube.YouTubeError as e:
        return {"error": f"YouTube: {e}"}, 502
    planner.replan()
    _melden({"taste": "_mix", "schluessel": mix["schluessel"], "gemischt": aktion == "mischen"})
    a = freunde.ansicht(mix)
    return {"schluessel": mix["schluessel"], "sendungen": len(a["sendungen"]), "runde": a["runde"],
            "link": freunde.link(a["code"]) if aktion == "mischen" else None}, 200


# --------------------------------------------------------------------------- Heimnetz-Zugang

FB_STATIC = STATIC / "fernbedienung"


class _FBHandler(BaseHTTPRequestHandler):
    server_version = "Fernbedienung/1"

    def log_message(self, fmt, *args):
        pass

    def _privat(self) -> bool:
        """Nur Geräte im Heimnetz, nur über die IP-Adresse (kein fremder Name → kein DNS-Rebinding) und bei POST nur
        von der eigenen Fernbedienungs-Seite (fremde Webseiten im Browser dürfen nichts schicken)."""
        try:
            a = ipaddress.ip_address(self.client_address[0])
            if not (a.is_private or a.is_loopback):
                return False
        except ValueError:
            return False
        host = (self.headers.get("Host") or "").lower()
        name = host[1:].split("]", 1)[0] if host.startswith("[") else host.rsplit(":", 1)[0]
        if name != "localhost":
            try:
                ipaddress.ip_address(name)
            except ValueError:
                return False
        if self.command == "POST":
            origin = (self.headers.get("Origin") or "").lower()
            if origin and origin != "null" and origin.split("://", 1)[-1] != host:
                return False
        return True

    def _kopf(self, status: int, ctype: str, laenge: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(laenge))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self._kopf(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _lesen(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > 65536:            # Foto-Raster eines QR-Codes passen gut hinein
            raise ValueError("zu groß")
        d = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(d, dict):
            raise ValueError("JSON-Objekt erwartet")
        return d

    def do_OPTIONS(self):
        self._kopf(204, "text/plain", 0)

    def do_GET(self):
        if not self._privat():
            return self._json({"error": "nur im Heimnetz"}, 403)
        pfad = self.path.split("?", 1)[0]
        if pfad == "/fb/api/hallo":
            return self._json({"fernseher": "Mein Fernsehen", "v": 1})
        if pfad in ("/fb", "/fb/"):
            pfad = "/fb/index.html"
        if pfad.startswith("/fb/"):
            ziel = (FB_STATIC / pfad[4:]).resolve()
            if FB_STATIC.resolve() in ziel.parents and ziel.is_file():
                ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                         ".css": "text/css; charset=utf-8", ".json": "application/manifest+json",
                         ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml",
                         ".webp": "image/webp"}.get(ziel.suffix.lower(), "application/octet-stream")
                body = ziel.read_bytes()
                self._kopf(200, ctype, len(body))
                return self.wfile.write(body)
        self._json({"error": "unbekannt"}, 404)

    def do_POST(self):
        if not self._privat():
            return self._json({"error": "nur im Heimnetz"}, 403)
        try:
            d = self._lesen()
        except (ValueError, json.JSONDecodeError):
            return self._json({"error": "ungültige Anfrage"}, 400)
        pfad = self.path.split("?", 1)[0]
        if pfad == "/fb/api/koppeln":
            token = koppeln(d.get("code"), str(d.get("name") or ""))
            if not token:
                return self._json({"error": "Code falsch oder abgelaufen – am Fernseher neu anzeigen lassen"}, 403)
            return self._json({"token": token, **zustand_fuer_handy()})
        if not token_gueltig(d.get("token")):
            return self._json({"error": "nicht gekoppelt"}, 401)
        if pfad == "/fb/api/taste":
            if not taste_senden(str(d.get("taste") or "")):
                return self._json({"error": "unbekannte Taste"}, 400)
            return self._json({"ok": True})
        if pfad == "/fb/api/zustand":
            return self._json(zustand_fuer_handy())
        if pfad == "/fb/api/mix":
            return self._json(*mix_vom_handy(str(d.get("code") or "")[:2000], str(d.get("aktion") or "pruefen"),
                                             d.get("raster")))
        self._json({"error": "unbekannt"}, 404)


class _FBServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def starten(port: int = PORT) -> ThreadingHTTPServer | None:
    """Heimnetz-Zugang im Hintergrund starten. Klappt es nicht (Port belegt), läuft der Sender ohne."""
    try:
        srv = _FBServer(("0.0.0.0", port), _FBHandler)
    except OSError as e:
        print(f"Fernbedienung: Port {port} nicht verfügbar ({e}) – Handy-Fernbedienung aus")
        return None
    threading.Thread(target=srv.serve_forever, daemon=True, name="fernbedienung").start()
    print(f"Fernbedienung (Heimnetz):    http://{lan_ip()}:{port}/fb")
    return srv

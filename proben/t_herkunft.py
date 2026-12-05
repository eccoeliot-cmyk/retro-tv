"""Probe Herkunft: fremde Webseiten dürfen den Sender nicht steuern, Koppeln lässt sich nicht durchprobieren,
die Fernseher-Seite findet nach einem Server-Neustart wieder Anschluss.

Startet beide Server auf Wegwerf-Ports mit einem Temp-Datenordner. Keine YouTube-Abfragen, echte Daten bleiben unberührt.
Start:  python proben/t_herkunft.py
"""
from __future__ import annotations

import http.client
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from tv import fernbedienung as fb  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def anfrage(port: int, methode: str, pfad: str, body=None, kopf: dict | None = None) -> tuple[int, dict]:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    daten = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", **(kopf or {})}
    c.request(methode, pfad, body=daten, headers=h)
    r = c.getresponse()
    roh = r.read()
    c.close()
    try:
        return r.status, json.loads(roh or b"{}")
    except ValueError:
        return r.status, {}


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_herkunft_"))
fb.data_dir = lambda: tmp                  # Kopplungen nur im Temp-Ordner
TV_PORT, FB_PORT = 18765, 18770
srv = server.ThreadingHTTPServer(("127.0.0.1", TV_PORT), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
fbsrv = fb.starten(FB_PORT)
try:
    print("1. Sender (lokal)")
    eigen = {"Host": f"127.0.0.1:{TV_PORT}"}
    st, _ = anfrage(TV_PORT, "POST", "/api/fernbedienung/zustand", {}, {**eigen, "Origin": f"http://127.0.0.1:{TV_PORT}"})
    pruefe("eigene Seite darf schicken", st == 200)
    st, _ = anfrage(TV_PORT, "POST", "/api/fernbedienung/zustand", {}, eigen)
    pruefe("ohne Origin (Werkzeuge) erlaubt", st == 200)
    st, _ = anfrage(TV_PORT, "POST", "/api/fernbedienung/entkoppeln", {}, {**eigen, "Origin": "https://fremd.example"})
    pruefe("fremde Webseite abgewiesen", st == 403)
    st, _ = anfrage(TV_PORT, "POST", "/api/fernbedienung/code", {}, {**eigen, "Origin": f"http://localhost:{TV_PORT}"})
    pruefe("anderer Name für denselben Sender abgewiesen", st == 403)
    st, _ = anfrage(TV_PORT, "GET", "/api/history", None, {"Host": "boese.example"})
    pruefe("fremder Host-Name (DNS-Rebinding) abgewiesen", st == 403)
    st, _ = anfrage(TV_PORT, "GET", "/", None, {"Host": f"localhost:{TV_PORT}"})
    pruefe("localhost als Adresse erlaubt", st == 200)

    print("2. Fernbedienung (Heimnetz)")
    fbk = {"Host": f"127.0.0.1:{FB_PORT}"}
    st, _ = anfrage(FB_PORT, "GET", "/fb/api/hallo", None, fbk)
    pruefe("Hallo über die IP-Adresse", st == 200)
    st, _ = anfrage(FB_PORT, "GET", "/fb/api/hallo", None, {"Host": "boese.example"})
    pruefe("fremder Host-Name abgewiesen", st == 403)
    st, _ = anfrage(FB_PORT, "POST", "/fb/api/koppeln", {"code": "0000"}, {**fbk, "Origin": "https://fremd.example"})
    pruefe("Koppeln von fremder Webseite abgewiesen", st == 403)
    c = http.client.HTTPConnection("127.0.0.1", FB_PORT, timeout=5)
    c.request("GET", "/fb/api/hallo", headers=fbk)
    r = c.getresponse(); r.read(); c.close()
    pruefe("kein CORS-Freibrief mehr", r.getheader("Access-Control-Allow-Origin") is None)

    print("3. Durchprobieren lohnt nicht")
    code = fb.neuer_code()["code"]
    falsch = f"{(int(code) + 1) % 10000:04d}"
    for _ in range(fb.CODE_FEHLVERSUCHE):
        fb.koppeln(falsch)
    pruefe("nach 5 Fehlern ist der Code weg", fb.koppeln(code) is None)
    sperre1 = fb._gesperrt_bis - time.time()
    code = fb.neuer_code()["code"]
    pruefe("neuer Code hebt die Sperre nicht auf", fb.koppeln(code) is None)
    fb._gesperrt_bis = 0                     # Sperrzeit vorspulen
    code = fb.neuer_code()["code"]
    for _ in range(fb.CODE_FEHLVERSUCHE):
        fb.koppeln(f"{(int(code) + 1) % 10000:04d}")
    sperre2 = fb._gesperrt_bis - time.time()
    pruefe("Sperre wächst (30 s → 60 s)", 25 < sperre1 <= 30 and 55 < sperre2 <= 60)
    fb._gesperrt_bis = 0
    code = fb.neuer_code()["code"]
    token = fb.koppeln(code, "Probe")
    pruefe("richtiger Code koppelt danach", bool(token) and fb._fehl_gesamt == 0)

    print("4. Long-Poll nach Neustart")
    pruefe("erster Aufruf liefert Stand", fb.warten(-1, None)["nach"] == fb._naechste_id - 1)
    fb.taste_senden("info")
    r = fb.warten(5000, None)                # Seite kennt noch die Zählung des alten Servers
    pruefe("alte Zählung wird erkannt, Taste kommt an",
           [b["taste"] for b in r["befehle"]][-1:] == ["info"] and r["nach"] == fb._naechste_id - 1)
finally:
    srv.shutdown()
    if fbsrv:
        fbsrv.shutdown()
    shutil.rmtree(tmp, ignore_errors=True)

ok = sum(1 for _, x in ergebnisse if x)
print(f"\n{ok}/{len(ergebnisse)} bestanden")
sys.exit(0 if ok == len(ergebnisse) else 1)

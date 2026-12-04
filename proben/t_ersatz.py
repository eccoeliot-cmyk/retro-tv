"""Probe KI-Ersatz: (1) eingebauter Wortabgleich ohne Modell für Regie-Wünsche, (2) kleines Qwen aus Ollama nur auf
der CPU, wenn LM Studio nicht läuft.

Leere Wegwerf-Datenbank (Startinteressen), Netzanfragen an LM Studio/Ollama sind durch Stellvertreter ersetzt.
Start:  python proben/t_ersatz.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import analysis, db, llm, regie  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


def kinds(text: str) -> list[tuple[str, str]]:
    return [(a["kind"], a["target"]) for a in regie._validate(regie._by_ersatz(text))]


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_ersatz_"))
echt_model, echt_request, echt_config, echt_save, echt_gross = llm.model, llm._request, llm.load_config, llm.save_config, llm.grosses_modell
try:
    db.db_path = lambda: tmp / "e.db"
    db._initialized = False
    db.init()
    with db.tx() as c:   # drei Interessen wie in der echten Sammlung dazu (nicht in den Startinteressen)
        for iid, label, kws in (("musik_talente", "Musik-Talente & Straßenmusik", ["drummer", "schlagzeug", "gitarre"]),
                                ("bodycam", "Bodycam & Polizeieinsätze", ["bodycam", "dashcam", "polizei"]),
                                ("comedy", "Comedy & Kabarett", ["comedy", "kabarett", "stand-up"])):
            c.execute("INSERT OR REPLACE INTO interests (id, label, keywords, queries, base_weight, current, active, created_at) "
                      "VALUES (?, ?, ?, '[]', 1.0, 0, 1, '')", (iid, label, json.dumps(kws)))
    with db.tx() as c:   # Archiv: Videos mit „Pyramiden“ im Titel tragen das Thema Antike
        for i in range(4):
            c.execute("INSERT INTO videos (video_id, channel_id, channel_title, title, duration_s, embeddable, blocked_here, "
                      "topics, status, source, first_seen, last_checked) VALUES (?, 'UCx', 'K', ?, 900, 1, 0, ?, 'geeignet', "
                      "'probe', '', '')", (f"p{i}", f"Die Pyramiden von Gizeh Teil {i}", json.dumps(["antike"])))

    print("1. Eingebauter Ersatz (ohne Modell)")
    llm.model = lambda: None
    pruefe("Wortstamm: „Schlagzeuger“ → Musik (nicht „Schlacht“)", kinds("Schlagzeuger") == [("boost_topic", "musik_talente")])
    pruefe("Tippfehler: „keine Raumfart“ → Wissenschaft sperren", kinds("Bitte keine Raumfart mehr") == [("block_topic", "wissenschaft")])
    pruefe("Ablehnung erkannt: „… nerven“", ("block_topic", "bodycam") in kinds("Die Bodycam-Sachen nerven")
           and all(k == "block_topic" for k, _ in kinds("Die Bodycam-Sachen nerven")))   # True Crime kennt „bodycam“ auch
    pruefe("„weniger“ dämpft nur", kinds("etwas seltener Kabarett") == [("dampen_topic", "comedy")])
    pruefe("Archiv: „Pyramiden“ steht in Titeln mit Thema Antike", kinds("Ich will was über Pyramiden") == [("boost_topic", "antike")])
    pruefe("Nichts Erkennbares → keine Aktion", kinds("egal, mach einfach") == [])
    r = regie.interpret("Kabaret für 2 Stunden")
    pruefe("interpret: Quelle „Ersatz“, Dauer übernommen",
           r["source"].startswith("Ersatz") and r["actions"][0]["target"] == "comedy" and r["actions"][0]["hours"] == 2.0)
    r = regie.interpret("Heute keine Politik")
    pruefe("Regeln haben Vorrang vor dem Ersatz", r["source"] == "Regeln")

    print("2. CPU-Ersatz über Ollama")
    llm.model = echt_model
    gesendet: list[dict] = []
    GB = 1024 ** 3

    def netz(url, body=None, timeout=3):
        if url.startswith(llm.LMSTUDIO):
            raise OSError("LM Studio läuft nicht")
        if url.endswith("/api/tags"):
            return {"models": [{"name": "qwen2.5:14b", "size": 9 * GB}, {"name": "llama3.2:1b", "size": GB},
                               {"name": "qwen2.5:1.5b", "size": int(1.1 * GB)}, {"name": "qwen2.5:3b", "size": 2 * GB}]}
        if url.endswith("/v1/models"):
            raise OSError("Ollama spricht hier kein OpenAI")
        gesendet.append(body)
        return {"message": {"content": '{"actions": []}'}}

    cfg = {"ki": True, "llm_background": True}
    llm._request = netz
    llm.load_config = lambda: cfg
    llm.save_config = lambda c: cfg.update(c)
    llm.grosses_modell = lambda: False          # Mini-KI-Fälle: kein eigenes großes Modell
    analysis.load_config = lambda: cfg
    llm.reset()
    m = llm.model()
    pruefe("LM Studio fehlt → kleinstes Qwen aus Ollama (nicht 14b, nicht llama)", m == "qwen2.5:1.5b" and llm.cpu_ersatz())
    llm.chat_json("s", "u")
    pruefe("rechnet nur auf der CPU und gibt den Speicher nach 10 min frei",
           gesendet and gesendet[-1]["options"].get("num_gpu") == 0 and gesendet[-1].get("keep_alive") == llm.CPU_KEEP_ALIVE)
    st = llm.status()
    pruefe("Status nennt den Ersatz", st["cpu"] and "CPU" in st["backend"])
    pruefe("keine Dauer-Analyse im Hintergrund auf der CPU", analysis.Analyst().step() is False)
    cfg["llm_cpu_modell"] = "qwen2.5:3b"
    llm.reset()
    pruefe("gewünschtes CPU-Modell wird genommen", llm.model() == "qwen2.5:3b")
    cfg.pop("llm_cpu_modell")
    cfg["llm_cpu_ersatz"] = False
    llm.reset()
    gesendet.clear()
    pruefe("Ersatz abgeschaltet: Ollama wie früher (erstes Qwen, mit Grafikkarte)", llm.model() == "qwen2.5:14b" and not llm.cpu_ersatz())
    llm.chat_json("s", "u")
    pruefe("… ohne num_gpu=0", gesendet and "num_gpu" not in gesendet[-1]["options"])
    cfg["llm_cpu_ersatz"] = True
    def leer(url, body=None, timeout=3):
        if url.startswith(llm.OLLAMA) and url.endswith("/api/tags"):
            return {"models": [{"name": "qwen2.5:14b", "size": 9 * GB}]}      # nur ein großes Modell
        raise OSError("nicht erreichbar")
    llm._request = leer
    llm.reset()
    pruefe("Ollama ohne kleines Modell → Hinweis auf „Mini-KI laden“", llm.model() is None and "Mini-KI laden" in (llm._state["error"] or ""))

    print("3. Mini-KI: Grafikkarte nur auf Wunsch, Laden nur auf Knopfdruck")
    llm._request = netz
    cfg.pop("llm_cpu_ersatz", None)
    pruefe("Standard ist die CPU (kein Grafikspeicher)", llm.mini_modus() == "cpu")
    cfg["llm_mini"] = "gpu"
    llm.reset(); gesendet.clear()
    llm.model(); llm.chat_json("s", "u")
    pruefe("„Grafikkarte“ gewählt: kleines Modell ohne num_gpu=0, Status sagt Grafikkarte",
           llm.model() == "qwen2.5:1.5b" and "num_gpu" not in gesendet[-1]["options"] and not llm.cpu_ersatz()
           and "Grafikkarte" in llm.status()["backend"])
    cfg["llm_mini"] = "cpu"
    gezogen = []
    llm._request = lambda url, body=None, timeout=3: gezogen.append((url, body)) or {"models": []}
    import time as _t
    pruefe("Laden startet nur über mini_laden (Ollama /api/pull mit dem Mini-Modell)",
           llm.mini_laden() is None and (_t.sleep(0.3) or True)
           and any(u.endswith("/api/pull") and b["model"] == llm.MINI_MODELL for u, b in gezogen))
    llm._request = lambda url, body=None, timeout=3: (_ for _ in ()).throw(OSError("weg"))
    pruefe("Ohne Ollama: ehrlicher Hinweis statt Download", "ollama.com" in (llm.mini_laden() or ""))
    import subprocess as _sp
    _alt_run, _alt_which = _sp.run, llm.shutil.which
    try:
        llm.shutil.which = lambda n: "nvidia-smi"
        _sp.run = lambda *a, **k: type("R", (), {"stdout": "Testkarte, 4096, 3584\n"})()
        llm._vram["zeit"] = 0; llm._mini_cache["zeit"] = 0
        v = llm.vram()
        st = llm.mini_status()
    finally:
        _sp.run, llm.shutil.which = _alt_run, _alt_which
        llm._vram["zeit"] = 0
    pruefe("Grafikspeicher wird gelesen (4 GB, 0,5 frei) → Grafikkarte nicht empfohlen",
           v == {"name": "Testkarte", "gesamt_gb": 4.0, "frei_gb": 0.5} and st["gpu_passt"] is False and st["modus"] == "cpu")

    print("4. Mini-KI nur ohne eigenes großes Modell")
    llm.grosses_modell = echt_gross
    import urllib.error as _ue

    def lm_401(url, body=None, timeout=3):
        if url.startswith(llm.LMSTUDIO):
            raise _ue.HTTPError(url, 401, "Unauthorized", {}, None)
        return {"models": [{"name": "qwen2.5:1.5b", "size": GB}]}
    llm._request = lm_401
    cfg.pop("llm_gross", None); llm._gross["zeit"] = 0
    pruefe("LM Studio antwortet (auch 401) → großes Modell, gemerkt", llm.grosses_modell() and cfg.get("llm_gross") is True)
    llm.reset()
    pruefe("… dann springt die Mini-KI nicht ein und ist in den Einstellungen ausgeblendet",
           llm.model() is None and llm.mini_status()["noetig"] is False)

    def nur_ollama(url, body=None, timeout=3):
        if url.startswith(llm.LMSTUDIO):
            raise OSError("kein LM Studio")
        return {"models": [{"name": "qwen3:14b", "size": 9 * GB}, {"name": "qwen2.5:1.5b", "size": GB}]}
    llm._request = nur_ollama
    cfg.pop("llm_gross", None); llm._gross["zeit"] = 0
    pruefe("großes Modell in Ollama (9 GB) zählt auch", llm.grosses_modell())

    def nur_klein(url, body=None, timeout=3):
        if url.startswith(llm.LMSTUDIO):
            raise OSError("kein LM Studio")
        return {"models": [{"name": "qwen2.5:1.5b", "size": GB}]}
    llm._request = nur_klein
    cfg.pop("llm_gross", None); llm._gross["zeit"] = 0; llm._mini_cache["zeit"] = 0
    pruefe("nur kleines Modell → Mini-KI wird gebraucht und angezeigt", not llm.grosses_modell() and llm.mini_status()["noetig"])

    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    pruefe("Oberfläche: KI-Taste nennt den CPU-Ersatz", "Mini-KI ${llm.model} auf der" in html and 'name="mini-modus" value="gpu"' in html
           and "btn-mini-laden" in html and "confirm(" in html
           and '$("mini-ki").style.display = m.noetig ? "" : "none"' in html)
finally:
    llm.model, llm._request, llm.load_config, llm.save_config, llm.grosses_modell = echt_model, echt_request, echt_config, echt_save, echt_gross
    llm._gross.update(zeit=0.0, wert=False)
    llm.reset()
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

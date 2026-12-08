"""Optionaler Analyst und Übersetzer: lokales Sprachmodell (z. B. Qwen oder Gemma) über LM Studio oder Ollama.

Das Modell entscheidet nie über das Programm. Es liefert nur strukturierte Einschätzungen
(Inhaltsanalyse, Übersetzung von Regie-Wünschen, Ansagetexte). Läuft kein Modell, arbeitet der Sender
mit Regeln und Vorlagen weiter.

Anschluss:
- LM Studio: OpenAI-kompatibel unter http://127.0.0.1:1234/v1 (ggf. mit API-Schlüssel, `llm_api_key`)
- Ollama:    http://127.0.0.1:11434
`llm_url` leer = automatisch (erst LM Studio, dann Ollama).

Mini-KI (`llm_mini`: "aus" = Standard, "cpu" oder "gpu"; der Installer bietet "cpu" freiwillig an): Läuft kein LM Studio, nimmt der Sender ein kleines Qwen aus
Ollama. Standard ist der Prozessor (num_gpu=0) – langsamer, braucht aber keinen Grafikspeicher. Auf die Grafikkarte
nur, wenn man das ausdrücklich wählt (nicht jeder hat viel Grafikspeicher oder will ihn für den Sender hergeben).
Modell: `llm_cpu_modell`, sonst das kleinste Qwen (höchstens CPU_MAX_GB). Auf der CPU nur auf Abruf (Regie-Wünsche),
keine Dauer-Analyse im Hintergrund. „aus“ = Ollama wie jedes andere Modell (ohne Größenwahl).
Laden lässt sich die Mini-KI über die Einstellungen (Ollama muss installiert sein) – nie von selbst.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

from .config import load_config, save_config

LMSTUDIO = "http://127.0.0.1:1234"
OLLAMA = "http://127.0.0.1:11434"
CHECK_SECONDS = 60
CPU_MAX_GB = 5.0                 # größere Modelle sind auf der CPU zu träge
CPU_KEEP_ALIVE = "10m"           # danach gibt Ollama den Arbeitsspeicher wieder frei

MINI_MODELL = "qwen2.5:1.5b"     # ~1 GB; läuft auf der CPU flüssig genug für Regie-Wünsche
MINI_VRAM_GB = 2.0               # so viel freier Grafikspeicher sollte da sein, damit „Grafikkarte“ sinnvoll ist

_state = {"checked": 0.0, "model": None, "backend": None, "base": None, "error": None, "cpu": False, "mini": False}
_laden = {"laeuft": False, "fehler": None, "fertig": None}
_vram = {"zeit": 0.0, "wert": None}


def mini_modus() -> str:
    m = str(load_config().get("llm_mini") or "").lower()
    if m in ("cpu", "gpu", "aus"):
        return m
    return "aus" if load_config().get("llm_cpu_ersatz") is False else "cpu"


def vram() -> dict | None:
    """Grafikspeicher (NVIDIA, über nvidia-smi) in GB – nur zur Anzeige als Entscheidungshilfe. None = unbekannt."""
    if time.time() - _vram["zeit"] < 300:
        return _vram["wert"]
    _vram["zeit"] = time.time()
    wert = None
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.run([exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=5,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()
            if out:
                name, total, used = [x.strip() for x in out[0].split(",")[:3]]
                wert = {"name": name, "gesamt_gb": round(int(total) / 1024, 1), "frei_gb": round((int(total) - int(used)) / 1024, 1)}
        except (OSError, ValueError, subprocess.SubprocessError):
            wert = None
    _vram["wert"] = wert
    return wert


GROSS_PRUEF_S = 300
_gross = {"zeit": 0.0, "wert": False}


def grosses_modell() -> bool:
    """Hat man ein eigenes großes Sprachmodell (LM Studio, oder in Ollama eines über CPU_MAX_GB wie Qwen 9b+)?
    Dann ist die Mini-KI überflüssig: kein Ersatzbetrieb, keine Anzeige in den Einstellungen. Einmal erkannt,
    bleibt es gemerkt (`llm_gross`) – auch wenn LM Studio gerade nicht läuft."""
    if load_config().get("llm_gross"):
        return True
    if time.time() - _gross["zeit"] < GROSS_PRUEF_S:
        return _gross["wert"]
    _gross["zeit"] = time.time()
    gefunden = False
    try:
        _request(LMSTUDIO + "/v1/models")
        gefunden = True
    except urllib.error.HTTPError:            # antwortet (z. B. 401: Schlüssel verlangt) → LM Studio ist da
        gefunden = True
    except (OSError, ValueError):
        pass
    if not gefunden:
        try:
            models = _request(OLLAMA + "/api/tags").get("models", [])
            gefunden = any((m.get("size") or 0) > CPU_MAX_GB * 1024 ** 3 for m in models)
        except (OSError, ValueError):
            pass
    _gross["wert"] = gefunden
    if gefunden:
        try:
            cfg = load_config()
            cfg["llm_gross"] = True
            save_config(cfg)
        except OSError:
            pass
    return gefunden


_mini_cache = {"zeit": 0.0, "wert": (False, None)}
MINI_CACHE_S = 30                # Ollama-Abfrage für die Anzeige zwischenspeichern (Windows: Verbindung zu
                                 # einem geschlossenen Port dauert ~2 s – nicht bei jedem Status-Abruf)


def mini_status() -> dict:
    """Für die Einstellungen: Ist Ollama da, ist ein kleines Modell geladen, wie viel Grafikspeicher ist frei?
    Mit eigenem großem Modell nur {"noetig": False} – dann wird nichts abgefragt."""
    if grosses_modell():
        return {"noetig": False}
    if time.time() - _mini_cache["zeit"] >= MINI_CACHE_S or _laden["laeuft"]:
        ollama, installiert = False, None
        try:
            models = _request(OLLAMA + "/api/tags").get("models", [])
            ollama = True
            installiert = _pick_cpu(models, (load_config().get("llm_cpu_modell") or "").strip())
        except (OSError, ValueError):
            pass
        _mini_cache.update(zeit=time.time(), wert=(ollama, installiert))
    ollama, installiert = _mini_cache["wert"]
    v = vram()
    return {"noetig": not grosses_modell(), "modus": mini_modus(), "ollama": ollama, "installiert": installiert, "modell": MINI_MODELL,
            "vram": v, "gpu_passt": bool(v and v["frei_gb"] >= MINI_VRAM_GB),
            "laedt": _laden["laeuft"], "ladefehler": _laden["fehler"], "aktiv": bool(_state["model"] and _state["mini"])}


def mini_laden() -> str | None:
    """Mini-KI über Ollama herunterladen (nur auf ausdrücklichen Knopfdruck). Fehlertext oder None (gestartet)."""
    if _laden["laeuft"]:
        return None
    try:
        _request(OLLAMA + "/api/tags")
    except (OSError, ValueError):
        return "Ollama läuft nicht – bitte erst installieren und starten (ollama.com)."

    def lauf():
        _laden.update(laeuft=True, fehler=None)
        try:
            _request(OLLAMA + "/api/pull", {"model": MINI_MODELL, "stream": False}, timeout=3600)
            _laden["fertig"] = time.time()
            _mini_cache["zeit"] = 0.0
            reset()
        except (OSError, ValueError) as e:
            _laden["fehler"] = f"Laden fehlgeschlagen: {e}"
        finally:
            _laden["laeuft"] = False
    threading.Thread(target=lauf, name="mini-ki-laden", daemon=True).start()
    return None


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    key = (load_config().get("llm_api_key") or "").strip()
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _request(url: str, body: dict | None = None, timeout: float = 3) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=_headers(), method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _pick(names: list[str], wanted: str) -> str | None:
    if wanted:
        return next((n for n in names if n == wanted or n.split(":")[0] == wanted), None)
    return next((n for n in names if "qwen" in n.lower()), None) or (names[0] if names else None)


def _pick_cpu(models: list[dict], wanted: str) -> str | None:
    """CPU-Ersatz: das gewünschte, sonst das kleinste Qwen, sonst das kleinste Modell – höchstens CPU_MAX_GB."""
    names = [m.get("name", "") for m in models]
    if wanted:
        return next((n for n in names if n == wanted or n.split(":")[0] == wanted), None)
    klein = sorted((m for m in models if (m.get("size") or 0) <= CPU_MAX_GB * 1024 ** 3 and "embed" not in m.get("name", "").lower()),
                   key=lambda m: m.get("size") or 0)
    return (next((m["name"] for m in klein if "qwen" in m["name"].lower()), None)
            or (klein[0]["name"] if klein else None))


def cpu_ersatz() -> bool:
    """True, wenn gerade die Mini-KI auf dem Prozessor statt LM Studio arbeitet."""
    return bool(_state["model"] and _state["mini"] and _state["cpu"])


def _probe(base: str, wanted: str, cpu: bool = False) -> tuple[str | None, str | None, str | None]:
    """→ (Backend, Modell, Fehler)"""
    # OpenAI-kompatibel (LM Studio u. a.)
    try:
        names = [m.get("id", "") for m in _request(base + "/v1/models").get("data", [])]
        names = [n for n in names if "embed" not in n.lower()]
        # LM Studio listet auch nur heruntergeladene Modelle – eine Anfrage würde sie laden und womöglich
        # ein gerade anderweitig genutztes Modell verdrängen. Deshalb nur bereits geladene verwenden.
        try:
            loaded = {m.get("id") for m in _request(base + "/api/v0/models").get("data", [])
                      if m.get("state") == "loaded"}
            names = [n for n in names if n in loaded]
        except (OSError, ValueError):
            pass                              # kein LM Studio (anderer OpenAI-kompatibler Server)
        m = _pick(names, wanted)
        return ("openai", m, None if m else "kein Sprachmodell geladen (der Sender lädt keins selbst)")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return (None, None, "LM Studio verlangt einen API-Schlüssel – unter Einstellungen eintragen "
                                "oder in LM Studio die Authentifizierung ausschalten")
    except (OSError, ValueError):
        pass
    # Ollama
    try:
        models = _request(base + "/api/tags").get("models", [])
        m = _pick_cpu(models, wanted) if cpu else _pick([x.get("name", "") for x in models], wanted)
        return ("ollama", m, None if m else (f"Mini-KI noch nicht geladen (Einstellungen → Mini-KI laden, {MINI_MODELL})" if cpu
                                            else "kein Modell geladen"))
    except (OSError, ValueError):
        return (None, None, None)


def model() -> str | None:
    """Verwendetes Modell (None = keins verfügbar). Ergebnis wird eine Minute zwischengespeichert."""
    if not load_config().get("ki", True):     # KI-Taste am Gerät aus: kein Modell, auch wenn eines läuft
        _state.update(model=None, backend=None, base=None, error="KI ausgeschaltet", checked=0.0)
        return None
    now = time.time()
    if now - _state["checked"] < CHECK_SECONDS:
        return _state["model"]
    _state["checked"] = now
    cfg = load_config()
    wanted = (cfg.get("llm_model") or "").strip()
    url = (cfg.get("llm_url") or "").strip().rstrip("/")
    bases = [re.sub(r"/v1$", "", url)] if url else [LMSTUDIO, OLLAMA]
    modus = mini_modus()
    first_error = None
    for base in bases:
        # Rückfall: Mini-KI (klein, Standard Prozessor) – nur für alle ohne eigenes großes Modell
        mini = modus != "aus" and not url and base == OLLAMA and not grosses_modell()
        backend, m, err = _probe(base, (cfg.get("llm_cpu_modell") or "").strip() if mini else wanted, mini)
        if backend and m:
            _state.update(model=m, backend=backend, base=base, error=None, mini=mini, cpu=mini and modus == "cpu")
            return m
        first_error = first_error or err
    _state.update(model=None, backend=None, base=None, cpu=False, mini=False,
                  error=first_error or "weder LM Studio noch Ollama erreichbar")
    return None


def reset() -> None:
    _state["checked"] = 0.0


def status() -> dict:
    m = model()
    name = {"openai": "LM Studio", "ollama": "Ollama"}.get(_state["backend"] or "", None)
    if m and _state["mini"]:
        name = "Ollama – Mini-KI auf der " + ("CPU" if _state["cpu"] else "Grafikkarte")
    return {"available": bool(m), "model": m, "backend": name, "cpu": cpu_ersatz(), "mini": bool(m and _state["mini"]), "ki": bool(load_config().get("ki", True)),
            "error": _state["error"] or (None if m else "Verbindung wird geprüft …")}


def _extract_json(text: str) -> dict | None:
    """Antwort kann Denkblöcke oder Codezäune enthalten – das erste vollständige JSON-Objekt herausholen."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                esc = (ch == "\\") and not esc
                if ch == '"' and not esc:
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        out = json.loads(text[start:i + 1], strict=False)   # Zeilenumbrüche im Text erlaubt
                        return out if isinstance(out, dict) else None
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None


def chat_json(system: str, user: str, timeout: float = 120) -> dict | None:
    """Fragt das Modell und erwartet ein JSON-Objekt. None bei Fehler oder ohne Modell."""
    m = model()
    if not m:
        return None
    try:
        if _state["backend"] == "openai":
            data = _request(_state["base"] + "/v1/chat/completions", {
                "model": m, "temperature": 0.2, "max_tokens": 1500, "stream": False, "ttl": 600,
                "reasoning_effort": "none",   # Denk-Modelle (z. B. Gemma 4) sonst erst lange Gedanken – Antwort bricht ab
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user + ("\n\n/no_think" if "qwen" in m.lower() else "")}],
            }, timeout=timeout)
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        else:
            data = _request(_state["base"] + "/api/chat", {
                "model": m, "stream": False, "format": "json", "think": False,
                **({"keep_alive": CPU_KEEP_ALIVE} if _state["mini"] else {}),
                "options": {"temperature": 0.2, "num_ctx": 4096, **({"num_gpu": 0} if _state["cpu"] else {})},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            }, timeout=timeout)
            content = (data.get("message") or {}).get("content") or ""
        return _extract_json(content)
    except urllib.error.HTTPError as e:
        _state["error"] = f"Modellfehler: HTTP {e.code}"
        if e.code in (401, 403):
            reset()
        return None
    except (OSError, ValueError) as e:
        _state["error"] = f"Modellfehler: {e}"
        return None

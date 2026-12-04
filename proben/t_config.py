"""Probe Einstellungen: Schlüssel gehen beim Speichern nie verloren, halb geschriebene Datei wird nicht überschrieben,
neue Einstellungen (Mini-KI) werden wirklich gespeichert.

Arbeitet nur mit einer Wegwerf-Datei, nie mit config.local.json.  Start:  python proben/t_config.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tv import config  # noqa: E402

ergebnisse: list[tuple[str, bool]] = []


def pruefe(name: str, ok: bool) -> None:
    ergebnisse.append((name, bool(ok)))
    print(("  ok   " if ok else "  FEHL ") + name)


tmp = Path(tempfile.mkdtemp(prefix="tv_probe_config_"))
echt = config.CONFIG_PATH
try:
    config.CONFIG_PATH = tmp / "config.local.json"
    cfg = config.load_config()
    cfg.update(youtube_api_key="YT-PROBE", llm_api_key="LM-PROBE", tmdb_api_key="TM-PROBE")
    config.save_config(cfg)

    # ein zweiter Speichervorgang mit veraltetem Stand (ohne Schlüssel), z. B. gleichzeitiger Klick auf eine Einstellung
    veraltet = dict(config.DEFAULTS, ki=False)
    config.save_config(veraltet)
    jetzt = config.load_config()
    pruefe("veralteter Stand löscht keine Schlüssel", jetzt["llm_api_key"] == "LM-PROBE" and jetzt["youtube_api_key"] == "YT-PROBE"
           and jetzt["tmdb_api_key"] == "TM-PROBE" and jetzt["ki"] is False)

    jetzt["llm_api_key"] = ""
    config.save_config(jetzt, schluessel_loeschen=("llm_api_key",))
    pruefe("ausdrücklich löschen geht", config.load_config()["llm_api_key"] == "")

    jetzt = config.load_config()
    jetzt["llm_mini"] = "gpu"
    config.save_config(jetzt)
    pruefe("Mini-KI-Einstellung wird gespeichert (stand vorher nicht in den Vorgaben)", config.load_config()["llm_mini"] == "gpu")

    vorher = config.CONFIG_PATH.read_text(encoding="utf-8")
    config.CONFIG_PATH.write_text('{"youtube_api_key": "YT-PRO', encoding="utf-8")      # halb geschrieben
    try:
        config.save_config(dict(config.DEFAULTS))
        geworfen = False
    except OSError:
        geworfen = True
    pruefe("halb geschriebene Datei: nicht überschreiben, sondern Fehler melden",
           geworfen and config.CONFIG_PATH.read_text(encoding="utf-8") == '{"youtube_api_key": "YT-PRO')
    config.CONFIG_PATH.write_text(vorher, encoding="utf-8")
    pruefe("atomar geschrieben: keine Hilfsdatei bleibt liegen", not (tmp / "config.local.tmp").exists())
    pruefe("gültiges JSON", isinstance(json.loads(config.CONFIG_PATH.read_text(encoding="utf-8")), dict))
finally:
    config.CONFIG_PATH = echt
    shutil.rmtree(tmp, ignore_errors=True)

bestanden = sum(ok for _, ok in ergebnisse)
print(f"\n{bestanden}/{len(ergebnisse)} bestanden")
sys.exit(0 if bestanden == len(ergebnisse) else 1)

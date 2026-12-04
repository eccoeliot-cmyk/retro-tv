"""Pfade und Einstellungen."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
CONFIG_PATH = ROOT / "config.local.json"
SEED_INTERESTS = ROOT / "startinteressen.json"
EXPLORE_FIELDS = ROOT / "entdeckungsfelder.json"

DEFAULTS = {
    "youtube_api_key": "",
    "region": "DE",
    "language": "de",
    # Videos mit ausdrücklich anderer Sprache werden ausgeschlossen (z. B. ["de", "en"])
    "languages": ["de"],
    # Anteil des Tageskontingents (10.000), den die automatische Suche verbrauchen darf
    "daily_search_budget": 3000,
    # Aufteilung des Suchbudgets auf die Suchwege
    "search_paths": {"favoriten": 0.15, "interesse": 0.25, "umfeld": 0.20, "kanal": 0.15, "ereignis": 0.15,
                     "themen": 0.10},
    "plan_horizon_min": 120,
    "discovery_share": 0.2,
    # Datenbank liegt bewusst außerhalb von OneDrive (Synchronisation verträgt sich schlecht mit SQLite)
    "data_dir": "",
    # Optionaler Analyst (Qwen über LM Studio oder Ollama). llm_url leer = automatisch (LM Studio, dann Ollama),
    # llm_model leer = erstes geladenes Qwen-Modell, llm_api_key = Schlüssel des LM-Studio-Servers (falls verlangt)
    "llm_url": "",
    "llm_model": "",
    "llm_api_key": "",
    "tmdb_api_key": "",
    # Hauptschalter KI (Taste am Gerät): aus = kein einziger Modellaufruf, alles läuft über Regeln und Vorlagen
    "ki": False,         # freiwillig; der Installer fragt (kleine KI über Ollama) – ohne KI keine wirklichen Einbußen
    # Hintergrundanalyse aller Videos (dauerhafte Last fürs Modell). Aus: Modell nur für Regie-Wünsche
    "llm_background": False,
    # Mini-KI über Ollama, wenn LM Studio nicht läuft: "cpu", "gpu" oder "aus" (Standard; der Installer schaltet sie auf Wunsch ein)
    "llm_mini": "aus",
    "llm_cpu_modell": "",
    # einmal ein eigenes großes Modell erkannt (LM Studio / Ollama > 5 GB) → Mini-KI wird nicht gebraucht und nicht gezeigt
    "llm_gross": False,
}
# Schlüssel gehen nie durch ein Speichern verloren: ein leerer Wert überschreibt keinen gespeicherten
SCHLUESSEL = ("youtube_api_key", "llm_api_key", "tmdb_api_key")
_sperre = threading.RLock()


def _datei_lesen() -> dict | None:
    """Gespeicherte Einstellungen; None, wenn die Datei fehlt oder (auch nach kurzem Warten) nicht lesbar ist."""
    if not CONFIG_PATH.exists():
        return {}
    for versuch in range(5):
        try:
            # utf-8-sig: Windows-PowerShell schreibt eine BOM an den Dateianfang
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            time.sleep(0.05 * (versuch + 1))      # wird gerade geschrieben (OneDrive, Virenscanner …)
    return None


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    with _sperre:
        gespeichert = _datei_lesen()
    cfg.update(gespeichert or {})
    if os.environ.get("YT_API_KEY"):
        cfg["youtube_api_key"] = os.environ["YT_API_KEY"]
    return cfg


def save_config(cfg: dict, schluessel_loeschen: tuple = ()) -> None:
    """Speichern ohne Datenverlust: gespeicherte Schlüssel bleiben, wenn der neue Wert leer ist (außer ausdrücklich
    gelöscht); ist die Datei gerade unlesbar, wird nicht überschrieben. Schreiben atomar (Hilfsdatei + Umbenennen)."""
    with _sperre:
        alt = _datei_lesen()
        if alt is None:
            raise OSError("Einstellungen gerade nicht lesbar – nicht gespeichert, bitte nochmal versuchen")
        stored = {k: v for k, v in cfg.items() if k in DEFAULTS}
        for k in SCHLUESSEL:
            if not stored.get(k) and alt.get(k) and k not in schluessel_loeschen:
                stored[k] = alt[k]
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(stored, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)


def data_dir() -> Path:
    cfg = load_config()
    if cfg.get("data_dir"):
        path = Path(cfg["data_dir"])
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        path = Path(base) / "PersonalTV"
    path.mkdir(parents=True, exist_ok=True)
    return path

"""Starter für „Mein Fernsehen“ (ohne Konsolenfenster, über pythonw.exe).

Läuft der Sender schon, wird nur der Browser geöffnet. Sonst startet der lokale Server in diesem Prozess,
die Ausgaben gehen in eine Protokolldatei, und sobald er antwortet, öffnet sich der Browser.
"""
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

HIER = Path(__file__).resolve().parent
PORT = int(os.environ.get("TV_PORT", "8765"))
URL = f"http://127.0.0.1:{PORT}"


def laeuft() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def browser_wenn_bereit() -> None:
    for _ in range(120):
        if laeuft():
            webbrowser.open(URL)
            return
        time.sleep(0.5)


if laeuft():
    webbrowser.open(URL)
    sys.exit(0)

# pythonw hat keine Konsole: Ausgaben und Fehler in eine Protokolldatei
daten = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PersonalTV"
daten.mkdir(parents=True, exist_ok=True)
protokoll = open(daten / "server.log", "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = protokoll
print(f"\n--- Start {time.strftime('%Y-%m-%d %H:%M:%S')} ---")

os.chdir(HIER)
sys.path.insert(0, str(HIER))
threading.Thread(target=browser_wenn_bereit, daemon=True).start()
import server  # noqa: E402

server.main()

"""Baut die installierbare Version: dist/MeinFernsehen-<Version>.zip

Enthalten: Programm (server.py, tv/, static/, Vorgaben *.json), Installer (installieren.cmd, install.ps1),
Starter (start.pyw), Deinstaller, LIESMICH.txt und ein Programmsymbol.
NIE enthalten: config.local.json (Schlüssel), Datenbanken, Protokolle, Proben, Entwurfsbilder.
Start: python werkzeuge/paket_bauen.py
"""
import json
import re
import shutil
import sys
import tempfile
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERTEILUNG = ROOT / "verteilung"
DIST = ROOT / "dist"
VERSION = sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y.%m.%d")   # z. B. 2026.12.04.2 für ein zweites Release am Tag
NAME = "MeinFernsehen"

PROGRAMM = ["server.py", "README.md", "DOKUMENTATION.md", "sender.json", "sendeschema.json", "entdeckungsfelder.json", "startinteressen.json",
            "themenkatalog.json"]
ORDNER = ["tv", "static"]
VERBOTEN = re.compile(r"config\.local\.json$|\.keystore$|\.jks$|signatur\.local\.properties$|\.db$|\.db-wal$|\.db-shm$|\.log$|__pycache__|\.pyc$|\.apk$|\.aab$|fernbedienung\.json$|\.tmp$")
# Schlüsselmuster: YouTube/Google-API-Schlüssel, JWT-Token (TMDB v4), 32-stellige Hex-Schlüssel in Zuweisungen
GEHEIM = re.compile(r"AIza[0-9A-Za-z_\-]{35}|eyJ[0-9A-Za-z_\-]{20,}\.eyJ[0-9A-Za-z_\-]{20,}|"
                    r"(?:api_key|apikey|token)\W{1,4}[0-9a-f]{32}\b", re.I)


def symbol(ziel: Path) -> None:
    """Programmsymbol aus dem Fernseher-Bild (quadratisch, mehrere Größen)."""
    from PIL import Image
    bild = Image.open(ROOT / "static" / "fernseher.jpg").convert("RGBA")
    seite = max(bild.size)
    quadrat = Image.new("RGBA", (seite, seite), (0, 0, 0, 0))
    quadrat.paste(bild, ((seite - bild.width) // 2, (seite - bild.height) // 2))
    quadrat.save(ziel, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def main() -> None:
    # Bauordner außerhalb von OneDrive (die Synchronisation sperrt frisch angelegte Ordner)
    bau = Path(tempfile.mkdtemp(prefix="tv-paket-")) / NAME
    bau.mkdir()
    DIST.mkdir(exist_ok=True)

    for datei in PROGRAMM:
        shutil.copy2(ROOT / datei, bau / datei)
    for ordner in ORDNER:
        shutil.copytree(ROOT / ordner, bau / ordner, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for datei in VERTEILUNG.iterdir():
        if datei.suffix == ".ps1":       # Windows PowerShell 5.1 liest Skripte ohne BOM als ANSI (Umlaute!)
            (bau / datei.name).write_text(datei.read_text(encoding="utf-8"), encoding="utf-8-sig")
        elif datei.suffix in (".cmd", ".txt"):
            (bau / datei.name).write_bytes(datei.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        else:
            shutil.copy2(datei, bau / datei.name)
    # Start-Interessen neutral ausliefern: eigene Abstufungen (Gewichte) gehören nicht ins Paket
    interessen = json.loads((bau / "startinteressen.json").read_text(encoding="utf-8"))
    for it in interessen:
        it["base_weight"] = 1.0
    (bau / "startinteressen.json").write_text(json.dumps(interessen, ensure_ascii=False, indent=2), encoding="utf-8")
    (bau / "VERSION").write_text(VERSION, encoding="utf-8")
    symbol(bau / "fernseher.ico")

    # Sicherheitsprüfung: keine Schlüssel, keine Daten im Paket
    fehler = []
    for f in bau.rglob("*"):
        rel = f.relative_to(bau).as_posix()
        if VERBOTEN.search(rel):
            fehler.append(f"verbotene Datei: {rel}")
        elif f.is_file() and f.suffix in (".py", ".pyw", ".json", ".html", ".md", ".txt", ".ps1", ".cmd", ""):
            if GEHEIM.search(f.read_text(encoding="utf-8", errors="ignore")):
                fehler.append(f"Schlüssel-Muster in: {rel}")
    if fehler:
        print("ABGEBROCHEN – das Paket enthielte Vertrauliches:\n  " + "\n  ".join(fehler))
        sys.exit(1)

    zip_pfad = DIST / f"{NAME}-{VERSION}.zip"
    zip_pfad.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_pfad, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(bau.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(bau.parent).as_posix())
    shutil.rmtree(bau.parent, ignore_errors=True)
    print(f"{zip_pfad}  ({zip_pfad.stat().st_size / 1e6:.1f} MB, Version {VERSION})")


if __name__ == "__main__":
    main()

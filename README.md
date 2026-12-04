# 📺 Retro-TV – Mein Fernsehen

**Dein eigener Fernsehsender aus YouTube-Videos – wie früher, nur mit dem, was dich interessiert.**

Du suchst nichts und scrollst nicht. Du schaltest ein, und es läuft etwas. Die App stellt aus öffentlichen YouTube-Videos selbst ein Programm zusammen und lernt mit, was du zu Ende schaust, überspringst oder bewertest.

## Was sie kann

- **Zehn Sender auf den Tasten 0–9:** Hauptprogramm, Doku, Aktuell, Entdeckung, True Crime, Comedy, Film, Serien, Musik und Podcast.
- **Lineares Fernsehen:** Das Programm läuft weiter, auch wenn du pausierst. Banner für „Im Anschluss“ und für Eilmeldungen erscheinen im Bild.
- **Retro-Fernseher, zuschaltbar mit `t`:**
  - ein altes Gerät mit Leuchttasten und Klickgeräusch
  - Antennenrauschen und Röhrenbild
  - Kontrast und Farbe bis hinunter zu Schwarz-Weiß
  - Ausschalt-Timer
  - ein VU-Meter hinter der abnehmbaren Lautsprecherabdeckung
- **VHS-Videothek:**
  - ein Kassettenregal mit deutschsprachigen Spielfilmen und Serien, die frei auf YouTube stehen
  - mit der Taste VIDEO: alter Vorspann mit FSK-Ansage, Trailer aus der Zeit des Films und Bandstörungen wie von einer echten Kassette
  - eigene Kassetten, die du per SPEICHERN in Handschrift beschriftest
- **Handy als Fernbedienung:** QR-Code scannen, und die Fernbedienung läuft im Browser. Eine App ist nicht nötig.
- **Regie in deinen Worten:** zum Beispiel „Heute keine Politik“. Die KI dafür ist freiwillig. Die Installation bietet eine kleine an (etwa 1 GB, läuft auf dem Prozessor), eigene Modelle in LM Studio oder Ollama werden erkannt. Ohne KI entstehen keine wirklichen Einbußen, Programm und Wiedergabe laufen genauso.

## Installieren (Windows)

1. Unter **[Releases](../../releases/latest)** die Datei `MeinFernsehen-<Version>.zip` herunterladen und entpacken.
2. `installieren.cmd` doppelklicken. Dafür sind keine Administratorrechte nötig.
   - Python 3.10 oder neuer wird gebraucht, das Skript bietet die Installation sonst an.
   - Zeigt Windows „Der Computer wurde durch Windows geschützt“, dann „Weitere Informationen“ → „Trotzdem ausführen“ wählen.
3. „Mein Fernsehen“ öffnet sich im Browser.
4. Unter „Einstellungen“ einen eigenen, kostenlosen YouTube-Data-API-Schlüssel eintragen. Die Anleitung steht in `LIESMICH.txt`.

Jede Installation startet mit leerer Datenbank. Filme, Serien und Cover holt die App im Betrieb online von Wikidata und Wikipedia, Plakate optional von TMDB. Die Videothek füllt sich deshalb nach und nach.

## Fair und privat

- Abgespielt wird nur über den **offiziellen YouTube-Player**. Es wird nichts heruntergeladen, und Werbung wird nicht umgangen.
- Die App läuft **lokal** auf deinem PC, ohne Konto und ohne Cloud. Schlüssel, Verlauf und Bewertungen verlassen den Rechner nicht.

## Für Entwickler

```powershell
python server.py
```

Dann http://127.0.0.1:8765 öffnen. Gebraucht wird nur die Python-Standardbibliothek (ab 3.10) mit SQLite.

- Ausführliche Doku: [DOKUMENTATION.md](DOKUMENTATION.md)
- Idee und Konzept: [KONZEPT.md](KONZEPT.md)
- Tests: `proben/t_*.py`
- Installationspaket bauen: `python werkzeuge/paket_bauen.py`

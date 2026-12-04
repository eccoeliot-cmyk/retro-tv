# Plan: Sendeverwaltung des persönlichen Fernsehers

Stand: 2026-12-02 · abgestimmt, **Schritte 1–8 gebaut und in Betrieb**, Schritt 9 später

## 0. Fundort und Ausgangslage

- Projekt: `Desktop\Projekte Claude\yt` (KONZEPT.md, `server.py` Stufe 0, `static/index.html`, `data/tv.db`).
- Vorhanden: lokaler Server (nur Standardbibliothek), Tabelle `events` (Rohereignisse des Players,
  nur anhängen), `videos`, `quota_log`. Player-Herzschlag heute **15 s** → wird auf **5 s** gesenkt.
- Es gibt noch keine Programmredaktion (Stufe 1). Die Sendeverwaltung braucht nur eine geordnete
  Liste geplanter Sendungen. Bis die Redaktion steht, reicht dafür eine einfache Liste.

## 1. Grundsatz

Die Sendeverwaltung ist ein **eigenständiges Kernsystem, reiner Programmcode, ohne Qwen**.
Qwen darf später nur der Nachholredaktion **zuarbeiten**, etwa mit einer Einschätzung, ob ein Beitrag
veraltet ist. Die Entscheidung trifft immer der Code (Leitplanke «Entscheidungen deterministisch»).
Alle Zeiten werden in UTC gespeichert und lokal angezeigt.
Die Uhr ist austauschbar (`jetzt()`), damit sich Abwesenheiten in Tests simulieren lassen.

## 2. Drei Zeitachsen

| Achse | Bedeutung | Gespeichert in |
|---|---|---|
| **reale Uhrzeit** | Wanduhr | jeder Zeitstempel |
| **persönliche Programmzeit** | Die Stelle im Programmplan, an der der Zuschauer steht: `programmzeit = realzeit − zeitversatz` | `programmzeit` |
| **redaktionelle Zeit** | Planungshorizont der Redaktion; läuft immer in Echtzeit weiter, auch bei Abwesenheit | `sendungen.geplant_*`, `redaktionsentscheidungen` |

- Eine **individuelle Wiedergabepause** lässt die Programmzeit stehen. Der Zeitversatz wächst, die
  Redaktion plant weiter.
- Eine **allgemeine Sendepause** bedeutet, dass nicht gesendet wird: Sendeschluss, Ausschalten,
  Browser zu, Abwesenheit. In dieser Zeit wird nichts als «verpasst» verbucht, was der Zuschauer
  selbst noch vor sich hat. Was die Redaktion in dieser Zeit planmäßig «ausgestrahlt» hätte,
  kommt in den **Nachholpool**.
- Zeitversatz entsteht nur durch eigene Pausen und Rücksprünge. Abbau: Nachholsendungen werden
  angerechnet, und der **Programmabgleich** setzt ihn beim Anschluss an das aktuelle Programm auf 0.
- Höchstversatz `VERSATZ_MAX` (Startwert 3 h): Darüber gilt die Pause als Sendepause.
  Annahme, bitte bestätigen.

## 3. Die fünf Bereiche

| Bereich | Aufgabe | darf nie |
|---|---|---|
| `sendesteuerung` | Zustandsmaschine: Start, Stopp, Pause, Fortsetzung, Rückkehr | auswählen, was gesendet wird |
| `sendearchiv` | was wann ausgestrahlt wurde, mit Ausgang | nachträglich geändert werden (nur anhängen) |
| `zeitverwaltung` | Programmzeit und Zeitversatz rechnen | Sendungen verwerfen |
| `nachholredaktion` | verpasste Sendungen bewerten: nachholen oder verwerfen (mit Grund) | mehr als 2 Nachholsendungen je Rückkehr vorschlagen |
| `programmabgleich` | unterbrochene Sendung, Nachholsendungen und aktuellen Plan zu einer Folge zusammenführen | Planinhalte ändern (das macht die Redaktion) |

Jeder Bereich ist ein eigenes Modul. `server.py` hängt sie nur an.
Fehlt ein Modul, läuft der Rest weiter.
Ohne Nachholredaktion geht es also direkt ins aktuelle Programm.

## 4. Zustände

### 4.1 Sendesteuerung (ein Zustand je Sender)

```
aus ──Einschalten──► bereit ──Start──► sendet ◄──Fortsetzen── wiedergabepause
                                        │  └──Pause──────────────►┘
                                        ├──Sendung zu Ende──► sendet (nächste)
                                        ├──Ausschalten / Herzschlag fehlt > 30 s──► sendepause
sendepause ──Rückkehr──► rueckkehr ──(fortsetzen → ≤2 nachholen → aktuell)──► sendet
wiedergabepause ──Versatz > VERSATZ_MAX──► sendepause
```

- Erlaubte Übergänge stehen in einer Tabelle im Code. Ein unerlaubter Übergang wird abgewiesen und
  protokolliert, nie still ausgeführt.
- **Herzschlag fehlt** erkennt der Hintergrunddienst. So wird ein geschlossener Browser zur
  Sendepause, auch ohne `beforeunload`.

### 4.2 Sehverzeichnis (je Video, senderübergreifend)

| Zustand | Regel (Startwerte) |
|---|---|
| `unbekannt` | noch nie geladen |
| `angefangen` | gesehen < 30 s oder < 5 % |
| `teilweise_gesehen` | dazwischen, mit gespeicherter Position |
| `abgeschlossen` | Ereignis `ended` oder Position ≥ 90 % bzw. Rest < 60 s |

Der Zustand steigt nur, er fällt nie zurück. Erneutes Ansehen zählt eigens in `wiederholungen`.

### 4.3 Nachholpool (je Eintrag)

`offen → vorgeschlagen → nachgeholt` oder `offen → verworfen (Grund)`.
Gründe für Verwerfen:
- `ueberholt`: Nachricht älter als X oder durch eine neuere zum selben Thema ersetzt
- `nicht_mehr_verfuegbar`: Verfügbarkeitsprüfung schlägt fehl
- `schon_gesehen`
- `zu_alt`: Abwesenheit länger als Haltbarkeit des Formats
- `kein_platz`: nicht unter den besten 2

## 5. Reihenfolge bei der Rückkehr

1. **Unterbrochene Sendung fortsetzen** ab gespeicherter Position minus 5 s Anlauf, falls sie
   noch verfügbar ist und nicht schon abgeschlossen.
2. **Höchstens zwei Nachholsendungen**: die zwei mit dem höchsten Nachholwert, nicht verworfen.
3. **Aktuelles Programm**: Anschluss an die gerade laufende Sendung des Plans. Dabei wird der
   Zeitversatz auf 0 gesetzt. Startet die laufende Sendung dort mitten drin oder am Anfang?
   Vorschlag: am Anfang, wenn sie weniger als ein Drittel gelaufen ist, sonst die nächste.

Der Programmabgleich legt diese Folge als `wiedergabe`-Plan fest und schreibt eine
Redaktionsentscheidung mit Begründung. Die Oberfläche zeigt sie als Ansage:
«Weiter mit …, dann zwei verpasste Beiträge, danach das laufende Programm».

## 6. Datenmodell (SQLite, `data/tv.db`)

| Tabelle | Wichtige Spalten | Hinweis |
|---|---|---|
| `sendungen` | id, sender, video_id, geplant_start, geplant_ende, format, quelle_plan, stand (geplant/laeuft/gelaufen/ausgefallen) | **ersetzt** `program_schedule` aus KONZEPT.md |
| `wiedergaben` | id, sender, sendung_id, video_id, beginn, ende, start_pos, end_pos, ausgang (vollstaendig/abgebrochen/uebersprungen/unterbrochen/fehler), art (live/fortsetzung/nachholung/aktuell) | eine Zeile je tatsächlichem Abspielen |
| `sehfortschritt` | video_id (PK), zustand, position, dauer, gesehen_s, wiederholungen, zuletzt | senderübergreifend, je Video |
| `sendepausen` | id, sender, art (sendepause/wiedergabepause), beginn, ende, ausloeser (nutzer/herzschlag/sendeschluss/versatz), sendung_id, position | |
| `programmzeit` | sender (PK, bzw. eine Zeile «gesamt»), versatz_s, stand_zeit, zuletzt | hängt an Entscheidung F2 |
| `sendearchiv` | id, sendung_id, sender, video_id, ausgestrahlt_beginn, ausgestrahlt_ende, gesehen (ja/teilweise/nein) | **ersetzt** `broadcast_history`; nur anhängen |
| `nachholpool` | id, sendung_id, video_id, verpasst_in_pause, wert, stand, grund, regelversion | |
| `redaktionsentscheidungen` | id, zeit, bereich, art, gegenstand, entscheidung, begruendung, regelversion, qwen_hinweis | Qwen-Hinweise nur als eigenes Feld, nie als Grund |
| `sendungsereignisse` | id, zeit, sender, art, von_zustand, nach_zustand, bezug, daten | **unveränderlich**: SQLite-Trigger verbieten UPDATE und DELETE |

- `events` (Rohereignisse des Players) bleibt die Grundlage für das Interessenmodell.
  `sendungsereignisse` sind die Zustandswechsel der Sendeverwaltung.
  Getrennt, weil das eine gedeutet wird und das andere Betriebsprotokoll ist.
- Abgeleitete Tabellen (`sehfortschritt`, `programmzeit`) lassen sich aus `events` und
  `sendungsereignisse` neu berechnen. Eine Probe prüft genau das.

## 7. Fortschritt und Hintergrunddienst

- Player: Position über die IFrame-API (`getCurrentTime`/`getDuration`). Gesichert wird alle **5 s**
  während der Wiedergabe sowie bei playing, paused, ended, Fehler, Sprung, Umschalten und
  Seitenende (`sendBeacon`).
- Der Server schreibt den Fortschritt in `sehfortschritt`, hält aber nur die jüngste Zeile je Video.
  Jeder Herzschlag landet zusätzlich roh in `events`.
- **Hintergrunddienst** = eigener Faden im lokalen Server, Takt 5 s:
  - Herzschlag-Wache: Lücke über 30 s wird zur Sendepause.
  - Fortschreiben der redaktionellen Zeit: Planmäßig «gelaufene» Sendungen kommen während einer
    Sendepause in `sendearchiv` mit `gesehen=nein` und in den `nachholpool`.
  - Die Nachholredaktion bewertet laufend und verwirft Überholtes.
  - Verfügbarkeitsprüfung rund 10 min vorher (Kontingent beachten).
- Er läuft, solange `server.py` läuft, auch bei geschlossenem Browser.
  Ob der Server mit Windows startet, ist Entscheidung F3.

## 8. Nachholwert (deterministisch, Startwerte)

`wert = videowert × haltbarkeit(format, alter) × (1 − sättigung_thema)`, dazu eine Strafe, wenn das
Thema schon im aktuellen Programm kommt.
- Haltbarkeit: Nachrichtenblock nach 6 h → 0, Kurzbeitrag nach 2 Tagen, Doku/Hauptsendung praktisch
  unbegrenzt.
- Ohne Interessenmodell (vor Stufe 3) gilt `videowert = 1`, dann entscheiden nur Haltbarkeit
  und Reihenfolge.
- Jede Bewertung landet mit Regelversion in `redaktionsentscheidungen`.

## 9. Reihenfolge der Umsetzung

| Schritt | Inhalt | Prüfung |
|---|---|---|
| 1 | Schema der 9 Tabellen, Trigger «nur anhängen», austauschbare Uhr | Probe: UPDATE/DELETE auf Protokoll scheitern |
| 2 | `zeitverwaltung` (reine Rechenfunktionen) | Probe mit simulierter Uhr: Pause → Versatz, Abgleich → 0 |
| 3 | `sendesteuerung` (Zustandsmaschine + `sendungsereignisse`) | Wahrheitstafel aller Übergänge, unerlaubte abgewiesen |
| 4 | Fortschritt: Herzschlag 5 s, `sehfortschritt`, Sehverzeichnis | Probe: Zustände steigen nur |
| 5 | Hintergrunddienst + Herzschlag-Wache + `sendearchiv` | Browser zu → nach 30 s Sendepause |
| 6 | `nachholredaktion` (Pool, Wert, Verwerfen mit Grund) | simulierte Abwesenheit 3 h / 2 Tage |
| 7 | `programmabgleich` + Rückkehrfolge | Rückkehr: fortsetzen → ≤ 2 → aktuell, Versatz 0 |
| 8 | Oberfläche: Rückkehr-Ansage, Anzeige «zeitversetzt um …» | im Browser |
| 9 (später) | Qwen-Hinweise für die Nachholredaktion, nur als Zusatzfeld | Entscheidung bleibt gleich ohne Qwen |

Schritte 1–7 laufen ohne Netz und ohne YouTube-Kontingent und werden mit simulierter Uhr geprüft.
Neu entsteht `programmzeit` usw. In KONZEPT.md werden die Abschnitte 7 und 10 angepasst
(`program_schedule`/`broadcast_history` → `sendungen`/`sendearchiv`).

## 10. Entscheidungen des Nutzers (2026-12-02)

- **F1** Ordner: `Desktop\Projekte Claude\yt`.
- **F2** Persönliche Programmzeit **gemeinsam** für alle Sender, Sehfortschritt senderübergreifend
  (`programmzeit` hat eine Zeile «gesamt»).
- **F3** Hintergrunddienst nur, **solange `server.py` läuft** (kein Windows-Autostart).
- **F5** (2026-12-02) Sendeschluss um 4:00 löst **keine** Sendepause aus. Der Planer sendet über den
  Sendetag hinaus weiter. Das Ereignis `sendeschluss` bleibt in der Zustandsmaschine, wird aber nicht
  automatisch ausgelöst.
- **F4** Startwerte übernommen: `VERSATZ_MAX` 3 h, Herzschlag-Lücke 30 s, «abgeschlossen» ab 90 %.

## 11. Stand der Umsetzung

- **Schritt 1 GEBAUT (2026-12-02), nur im Projekt, Server noch nicht neu gestartet:**
  - `tv/sendeverwaltung.py`: acht neue Tabellen, Startwerte als Konstanten, Zustandslisten. Unveränderlich
    über Trigger (UPDATE/DELETE abgewiesen): `sendungsereignisse`, `sendearchiv`, `redaktionsentscheidungen`.
  - **Abweichung vom Plan:** Es gibt KEINE eigene Tabelle `sendungen`. Die Rolle übernimmt das vorhandene
    `program_schedule` der Programmredaktion, auf dessen `id` die neuen Tabellen über `sendung_id` verweisen.
    So entstehen keine zwei Plantabellen. Der Planer nutzt dort schon den Status `unterbrochen` und die
    Fortsetzung (`RESUME_*`); Schritt 3 und 7 bauen darauf auf und ersetzen nichts still.
  - `tv/uhr.py`: austauschbare Uhr (`jetzt`, `iso`, `lesen`, `simulieren`, `vorspulen`, `echt`). Neue Teile
    der Sendeverwaltung fragen die Zeit nur dort ab.
  - `tv/db.py` `init()` ruft `sendeverwaltung.init(conn, now_iso())` auf. Fehlt das Modul, läuft der Sender
    wie bisher.
  - Probe `proben/t_schritt1.py`: **33/33**. Sie prüft leere DB, Idempotenz, Unveränderlichkeit,
    Prüfregeln, eine Kopie der echten DB (über die Backup-Schnittstelle; vorhandene Daten unverändert:
    2206 Videos, 52 Ereignisse, 58 Sendungen), den Betrieb ohne Modul und die Uhr.
  - Die echte Datenbank (`%LOCALAPPDATA%\PersonalTV\tv.db`) ist unberührt. Die Tabellen entstehen dort beim
    nächsten Start von `server.py`.
- **Schritt 2 GEBAUT (2026-12-02), Server noch nicht neu gestartet:**
  - `tv/zeitverwaltung.py`: reine Rechenfunktionen auf einem unveränderlichen `Stand(versatz_s, pause_seit)`.
    Die Funktionen sind `versatz`, `programmzeit`, `pause_beginnen`, `pause_beenden`, `ueber_maximum`,
    `einfrieren`, `sprung`, `anrechnen`, `abgleich` und `beschreibung`. Dazu kommen `laden`/`speichern`
    für die Zeile «gesamt».
  - `programmzeit.stand_zeit` = Beginn einer laufenden Wiedergabepause (NULL = keine). So übersteht eine
    Pause einen Serverneustart. Die Spalte `zustand` gehört der Sendesteuerung (Schritt 3) und wird hier
    nie geschrieben.
  - Eine Sendepause lässt den Versatz nicht wachsen. Beim Übergang Wiedergabepause → Sendepause friert
    `einfrieren` den Versatz ein und begrenzt ihn auf `VERSATZ_MAX_S`. Das gilt auch, wenn die Erkennung
    zu spät kommt, etwa nach dem Ruhezustand.
  - Jede Änderung von Versatz oder Pause schreibt ein `sendungsereignisse`-Eintrag (art `zeitversatz`,
    mit Anlass und Regelversion `zeit-1`). Ein unverändertes Speichern bleibt still.
  - Probe `proben/t_schritt2.py`: **32/32**. Sie arbeitet mit simulierter Uhr und Wegwerf-DB und prüft
    Pause → Versatz, Abgleich → 0, Sprünge, Anrechnung, Höchstversatz und das Überstehen eines
    Neustarts. Schritt 1 besteht weiter mit 33/33.
- **Schritt 3 GEBAUT (2026-12-02), Server noch nicht neu gestartet:**
  - `tv/sendesteuerung.py` enthält die Übergangstabelle `UEBERGAENGE` mit 6 Zuständen, 12 Ereignissen und
    20 erlaubten Übergängen. Ereignisse: einschalten, start, pause, fortsetzen, sendung_ende, sprung,
    ausschalten, herzschlag_fehlt, sendeschluss, versatz_ueberschritten, rueckkehr, anschluss.
  - `ausloesen()` wendet ein Ereignis an. Ein unerlaubtes Ereignis wird als `abgewiesen` mit Grund in
    `sendungsereignisse` geschrieben, der Zustand bleibt. Zwei Wächter: `versatz_ueberschritten` gilt nur
    über `VERSATZ_MAX_S`, `sprung` nur mit gültigen Positionen. Ein Lock sorgt dafür, dass Wache und
    Anfragen nie gleichzeitig schalten.
  - Wahrheitsquelle ist das Protokoll. Der Zustand je Sender ist das `nach_zustand` seines jüngsten
    Wechsels. `programmzeit.zustand` ist nur ein Spiegel und lässt sich mit `spiegel_neu_berechnen()`
    wiederherstellen.
  - Nebenwirkungen:
    - Die Zeitverwaltung wird mitgeführt: pause/fortsetzen/sprung, beim Wechsel in die Sendepause
      `einfrieren`.
    - `sendepausen` wird gepflegt: Wiedergabepause mit Position, Sendepause mit Auslöser,
      Schließen bei Rückkehr.
  - Bewusste Grenze: Die Sendesteuerung wählt nie aus, was gesendet wird. `anschluss` setzt den Versatz
    NICHT auf 0, das macht der Programmabgleich (Schritt 7).
  - Probe `proben/t_schritt3.py`: **91/91**. Wahrheitstafel 6×12 = 72 Fälle (20 erlaubt, 52 abgewiesen
    und protokolliert). Dazu Wächter, ein Ablauf mit Pausenbuch und Versatz, Spiegel neu berechnen,
    unveränderliches Protokoll, Sender getrennt. Schritt 1 und 2 bestehen weiter (33/33, 32/32).
- **Schritt 4 GEBAUT und IN BETRIEB (2026-12-02):**
  - Der Server wurde neu gestartet. In der echten DB sind die acht Tabellen angelegt. `sehfortschritt` wurde
    einmalig aus den vorhandenen Ereignissen nachgetragen.
  - `tv/sehverzeichnis.py`:
    - Reine Schrittfunktion `schritt(alt, typ, position, dauer, zeit)`.
    - Einordnung nach 30 s / 5 % / 90 % / Rest 60 s. Die Rest-Regel gilt erst ab der Hälfte, damit ein
      kurzes Video nicht sofort als gesehen gilt.
    - Der Zustand steigt nur.
    - `gesehen_s` zählt nur echtes Abspielen: höchstens doppelte Geschwindigkeit und höchstens 120 s je
      Meldung.
    - Ein erneutes Laden eines abgeschlossenen Videos zählt als Wiederholung.
    - Ungültige Werte werden ignoriert.
    - `neu_berechnen()` baut die Tabelle vollständig aus `events` neu auf, mit derselben Schrittfunktion.
  - `server.py`:
    - `/api/events` schreibt das Rohereignis wie bisher und führt im selben Vorgang das Sehverzeichnis
      nach. Ein Fehler dort verhindert das Rohereignis nie.
    - Fehlt das Modul, läuft alles wie bisher.
    - `/api/status` enthält `sehverzeichnis` (Anzahl je Zustand).
  - `static/index.html`: Der Herzschlag des Players kommt alle **5 s** statt 15 s. Positionsmeldungen bei
    playing/paused/ended/skip/abort (Seitenende per `sendBeacon`) gab es schon.
  - Probe `proben/t_schritt4.py`: **26/26**. Sie prüft die Einordnung, das Ansehen im 5-s-Takt, Sprünge,
    Abschluss und Wiederholung, 2000 zufällige Folgen (Zustand fällt nie) und live = neu berechnet. Dazu
    rechnet sie eine Kopie der echten DB neu durch. Schritte 1–3 bestehen weiter.
  - Noch nicht angeschlossen: Sendesteuerung und Zeitverwaltung hängen noch nicht an den Player-Ereignissen.
    Das passiert mit dem Hintergrunddienst in Schritt 5. `wiedergaben` füllt sich erst ab Schritt 5 oder 7.
- **Schritt 5 GEBAUT und IN BETRIEB (2026-12-02):**
  - `tv/hintergrunddienst.py`: eigener Faden, Takt 5 s, läuft, solange `server.py` läuft.
    - **Player → Sendesteuerung** (`player_ereignis`):
      - power_on → einschalten bzw. rueckkehr
      - playing/heartbeat → start, fortsetzen oder anschluss
      - paused → pause
      - ended/skip → sendung_ende
      - abort(page_closed) → ausschalten
      - Ein Sprung wird erkannt, wenn die Stelle mehr als 10 s von der erwarteten abweicht.
      - Die Sendung wird der laufenden Planzeile zugeordnet.
    - **Herzschlag-Wache:**
      - Die Seite sendet alle 5 s ein Lebenszeichen an `/api/lebenszeichen`, auch während einer Pause.
        Es wird nur im Speicher gehalten, nicht in `events`.
      - Nach mehr als 30 s Lücke folgt `herzschlag_fehlt` → Sendepause.
      - **Ergänzung:** Lag die Seite zuletzt im Hintergrund, gilt eine Frist von 150 s. Browser drosseln
        Zeitgeber in Hintergrund-Tabs auf etwa 1×/min, sonst würde jede Pause bei verdecktem Tab zur
        Sendepause.
      - Nach einem Serverneustart gilt der Start als Lebenszeichen.
    - **Versatz-Wache:** Eine Wiedergabepause über 3 h wird zur Sendepause.
    - **Sendearchiv:** Jede begonnene Sendung kommt nach ihrem Ende genau einmal ins Archiv.
      - `gesendet` → ja.
      - Sonst wird nach Sehzeit eingeordnet: abgeschlossen → ja, teilweise → teilweise, sonst nein.
      - Ohne `watched_s` (bei `unterbrochen`) gilt die Stelle aus `sehfortschritt`.
    - **Redaktionelle Zeit:**
      - Während einer offenen Sendepause läuft der vorhandene Plan rechnerisch weiter: Rest der
        laufenden Sendung ab der gesehenen Stelle, dann die geplanten Sendungen.
      - Was planmäßig zu Ende gelaufen wäre, kommt ins Archiv (nein) und in den Nachholpool (`offen`,
        mit `pause_id`).
      - Die laufende Sendung selbst gilt nicht als verpasst, sie ist die Fortsetzung.
      - Grenze: Die Redaktion plant in der Abwesenheit nicht weiter. Es wird nur der vorhandene Plan
        (rund 2 h) fortgeschrieben.
    - Der Dienst ändert `program_schedule` nie.
  - `server.py`:
    - `/api/events` führt Sehverzeichnis und Sendesteuerung im selben Vorgang nach.
    - neuer Endpunkt `/api/lebenszeichen`
    - `/api/status` → `sendeverwaltung` (Zustand, Versatz, Anzeige, Dienst, offener Pool, Archiv)
  - Probe `proben/t_schritt5.py`: **37/37**, mit simulierter Uhr. Geprüft werden:
    - Ereignisabbildung und Sprung
    - Pause bei offener Seite
    - Hintergrundfrist
    - Browser zu → Sendepause nach 30 s
    - verpasste B und C
    - A als Fortsetzung
    - Rückkehr
    - sendBeacon
    - Archiv-Einordnung
    - Versatz-Wache
  - **Bekannter Fehleintrag:** Der erste echte Archiveintrag (Sendung 47) wurde vor der Korrektur
    mit `gesehen=nein` geschrieben. Gesehen waren 72 von 918 s, also richtig wäre `teilweise`. Das Archiv
    ist unveränderlich, der Eintrag bleibt.
  - Nicht automatisiert: `sendeschluss` um 4:00. Der Planer sendet über den Sendetag hinaus weiter, ein
    erzwungener Sendeschluss würde nur hin- und herschalten. Entscheidung des Nutzers: so lassen (F5).
- **Schritt 6 GEBAUT und IN BETRIEB (2026-12-02):**
  - `tv/nachholredaktion.py`, reiner Code ohne Sprachmodell:
    - **Nachholwert:** `wert = videowert × haltbarkeit × sättigungsfaktor × 0,7 (wenn das Thema schon im
      Programm ist)`.
    - **Videowert:**
      - aus dem Interessenmodell: Mittel der Themengewichte, 0,6 ohne Themen, × (1 + 0,3·Kanalwert)
      - `einfacher_videowert` liefert 1
      - für Proben ist er austauschbar
    - **Haltbarkeit** fällt linear auf 0:
      - Nachricht und Live 6 h
      - Short und Kurzbeitrag 2 Tage
      - Reportage, Sonstiges und unbekannt 7 Tage
      - Doku und Überlang unbegrenzt
      - Der Sendeplatz «nachrichten» zählt als Nachricht.
    - **`bewerten()`** verwirft mit Grund:
      - `nicht_mehr_verfuegbar` (nicht mehr sendefähig)
      - `schon_gesehen` (abgeschlossen im Sehverzeichnis)
      - `ueberholt` (Nachricht über 6 h, oder eine neuere Nachricht mit gemeinsamem Thema im Pool,
        Archiv oder Programm)
      - `zu_alt` (Haltbarkeit des Formats abgelaufen)
      - Den Rest bewertet es neu. Der Wert steht nur im Pool.
    - **`vorschlagen()`** für die Rückkehr:
      - frisch bewerten, dann höchstens 2 mit Wert > 0 auf `vorgeschlagen`
      - fest begrenzt auf `NACHHOL_MAX`, auch wenn mehr verlangt wird
      - Gleichstand → früher verpasst zuerst
      - der Rest → `kein_platz`
    - **`nachgeholt()`** für Schritt 7.
    - Jede Entscheidung (verwerfen, vorschlagen) steht mit Begründung und Regelversion `nachhol-1` in
      `redaktionsentscheidungen`. `qwen_hinweis` bleibt leer.
  - Hintergrunddienst: `pool_bewerten()` läuft im Takt, aber höchstens alle 60 s und nur bei offenen
    Einträgen.
  - Probe `proben/t_schritt6.py`: **31/31**. Sie prüft die Haltbarkeiten und eine simulierte Abwesenheit
    von 3 h (verfügbar/gesehen/überholt, Vorschlag R+K) und von 2 Tagen (beide Nachrichten überholt,
    Kurzbeitrag zu alt, Vorschlag D+R). Dazu kommen: höchstens 2, Abwertung bei Thema im Programm,
    Sättigung, Gleichstand, Wert 0, Drosselung im Dienst und kein Sprachmodell. Schritte 1–5 bestehen
    weiter. Videowert aus dem echten Profil an einer DB-Kopie geprüft.
- **Schritt 7 GEBAUT und IN BETRIEB (2026-12-02):**
  - `tv/programmabgleich.py`:
    - `vorbereiten()` läuft, solange der alte Plan noch da ist. Es bestimmt die Rückkehrfolge:
      1. Fortsetzung: zuerst die im alten Plan laufende Sendung, sonst die jüngste aus
         `planner._resumables`. Start ist die Stelle aus `sehfortschritt` minus 5 s, nur wenn mindestens
         60 s gesehen und mehr als 3 min übrig sind, das Video sendefähig ist und nicht abgeschlossen.
      2. Höchstens 2 Nachholungen über `nachholredaktion.vorschlagen()`. Ausgewählt wird nach Wert,
         gesendet in verpasster Reihenfolge. Liegengebliebene alte Vorschläge werden wieder geöffnet.
      3. Anschluss: Die im alten Plan gerade laufende Sendung kommt von vorn, wenn sie weniger als ein
         Drittel gelaufen ist, sonst die nächste aus dem alten Plan.
    - `einplanen()` legt die Folge an den Anfang von `program_schedule`. Die Arten sind `fortsetzung`,
      `nachholung` und die ursprüngliche Art. Es protokolliert die Entscheidung `rueckkehrfolge` mit
      Ansagetext und Begründung.
    - `fortschreiben()` läuft im Takt des Dienstes:
      - Nachholung begonnen → `nachgeholt` + Versatz angerechnet.
      - Erste Sendung nach der Folge begonnen → Versatz 0, protokolliert als `abgleich`.
    - Als Rückkehr gilt die offene oder vor höchstens 10 min beendete Sendepause, je Pause nur einmal
      (`sendeverwaltung_meta`).
  - `planner.start_session()` nutzt bei einer Rückkehr den Abgleich und plant dahinter mit `fill()`
    weiter. Ohne Rückkehr oder ohne Modul läuft es wie bisher. `_candidates` schließt Videos aus, die
    schon in der Programmliste stehen, damit die Fortsetzung nicht doppelt eingeplant wird.
  - `hintergrunddienst`: Die Plan-Kette ist herausgelöst (`plan_kette`), damit Dienst und Abgleich
    dieselbe Rechnung nutzen.
  - Oberfläche: eigene Farbe für den Grund «nachholung». Die Rückkehr-Ansage folgt in Schritt 8.
  - Probe `proben/t_schritt7.py`: **21/21**, mit dem echten Planer an einer DB-Kopie, ohne YouTube.
    Abgedeckt sind:
    - D zu 20 % gelaufen → A fortsetzen, B und C nachholen, D von vorn; danach plant die Redaktion
    - Ablauf: nachgeholt, Anrechnung, Abgleich erst bei D, nur einmal
    - zweites Einschalten ist keine neue Rückkehr
    - D zu 60 % gelaufen → E
    - A nur 20 s gesehen → keine Fortsetzung
    - Einschalten ohne Sendepause → bisheriger Ablauf
    - Schritte 1–6 bestehen weiter.
- **Schritt 8 GEBAUT und IN BETRIEB (2026-12-02):**
  - `programmabgleich.anzeige()` liefert Zustand, Versatz, Anzeigetext und, solange die Rückkehrfolge
    läuft (Abgleich ausstehend), deren Ansage. Es steckt in `planner.program_view()` → `sendeverwaltung`
    und in `/api/status`.
  - Oberfläche (`static/index.html`):
    - **Kopfzeile:** Ein Chip zeigt «● live», «zeitversetzt um …» (hervorgehoben), «Pause · …»,
      «Sendepause» oder «Rückkehr …». Im Zustand aus ist er ausgeblendet. Aktualisiert wird er alle 10 s
      über den Status und mit jeder Programmansicht.
    - **Rückkehr-Hinweis** über dem Titel: «↩ Willkommen zurück – Weiter mit „…“, dann 2 verpasste
      Beiträge, danach das laufende Programm.» Dazu kommt einmal ein Toast. Der Hinweis verschwindet
      beim Abgleich.
    - Die Programmliste zeigt «Fortsetzung · ab Minute N» und «Nachgeholt · verpasst um HH:MM».
  - Probe `proben/t_schritt8.py`: **8/8**. Die Darstellung wurde im Browser mit Beispielwerten geprüft,
    nur clientseitig, ohne Serverdaten zu ändern. Die Schritte 1–7 bestehen weiter.
  - README und KONZEPT (Abschnitte 7 und 10) sind angepasst.
- **Offen:**
  - Schritt 9 (Qwen-Hinweise für die Nachholredaktion) ist für später.
  - Bewährung im echten Betrieb: Eine echte Rückkehr ist bis 02.12. noch nicht vorgekommen.

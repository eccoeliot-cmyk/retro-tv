# Mein Fernsehen – Technische Dokumentation

Ausführliche Beschreibung aller Funktionen, Module und Einstellungen. Den Überblick gibt die [README](README.md), die Idee dahinter steht in [KONZEPT.md](KONZEPT.md).

## Start aus dem Quellcode

```powershell
python server.py
```

Dann http://127.0.0.1:8765 öffnen und **Einschalten** klicken. Es werden nur die Python-Standardbibliothek (ab 3.10) und ein YouTube-Data-API-Schlüssel benötigt.

## Aufbau (Stufe 1)

| Datei | Aufgabe |
|---|---|
| `server.py` | lokaler HTTP-Server und Schnittstellen für die Oberfläche |
| `tv/fetcher.py` | Beschaffung im Hintergrund: Suchen mit Tagesbudget, Kanal-RSS, Videodetails |
| `tv/catalog.py` | Archiv: Themenerkennung über Stichwörter, Formaterkennung, Ausschlüsse, Kanäle |
| `tv/profile.py` | Interessenprofil, vollständig aus dem Ereignisprotokoll berechnet (Halbwertszeit 14 Tage) |
| `tv/planner.py` | Programmredaktion: Videowert × Platzwert, rollierender Plan, Regieanweisungen |
| `tv/youtube.py` | YouTube Data API, RSS, Kontingentbuchhaltung |
| `static/index.html` | Fernsehoberfläche |
| `startinteressen.json` | Startinteressen mit Stichwörtern, Suchbegriffen und Umfeld-Brücken (beim ersten Start übernommen) |
| `entdeckungsfelder.json` | Themenfelder außerhalb des Profils für den Suchweg „Themen“ (frei editierbar) |
| `sendeschema.json` | Tagesraster: Sendeplätze mit passenden Formaten, Längen, Nachrichtenabstand, Themenabend (frei editierbar) |
| `tv/schedule.py` | Sendeschema, Themenabend-Wahl, Sendeplätze bis Sendeschluss |
| `tv/history.py` | eingefügten YouTube-Verlauf auswerten |
| `tv/regie.py` | Regie in freiem Text: Regeln, optional Sprachmodell, Prüfung, Anwendung |
| `tv/analysis.py` | Inhaltsanalyse (reißerisch, Tiefe, Themen, Zusammenfassung) und Ansagen |
| `tv/llm.py` | optionaler Anschluss an ein lokales Qwen-Modell über Ollama |

### Notizzettel

Im Bereich **Notizzettel** notierst du Favoriten, einen pro Zeile, optional mit Vorsilbe:
`Kanal:`, `Serie:`, `Film:`, `Genre:` oder `Stichwort:`. Speichern geht mit dem Knopf oder Strg+Enter.

- **Kanal**: wird über das Archiv oder per Kanalsuche gefunden und fest in den Kanalpool aufgenommen. Wird der Eintrag gestrichen, übernimmt wieder die Automatik.
- **Serie / Film**: der genaue Titel als Wortfolge im Videotitel. Serien laufen möglichst in Folgenreihenfolge.
- **Genre / Stichwort**: alle Wörter in Titel oder Beschreibung, oder von der Suche für diesen Eintrag gefunden.

Neue Einträge werden sofort gesucht (eigener Suchweg „Favoriten“, 15 % des Budgets).
Etwa jede vierte Sendung ist ein Favorit, mit der Begründung „Vom Notizzettel · …“.

### Beschaffung (Stufe 2)

Das tägliche Suchbudget wird auf sechs Suchwege verteilt (Standard: Favoriten 15 %, Interessen 25 %, Umfeld 20 %, Kanäle 15 %, Ereignisse 15 %, Themen 10 %).
Im Normalbetrieb läuft höchstens eine Suche alle 20 Minuten, beim Kaltstart schneller.
Kanäle durchlaufen *entdeckt → Probe → Pool*. Bei schlechtem Echo geht es nach *zurückgestellt* oder *ausgeschlossen*.
Gleiche Dokus auf mehreren Kanälen werden erkannt (Laufzeit ±2 % und ähnlicher Titel), und nur die beste Fassung bleibt.
Nachrichten veralten nach 5 Tagen, und das Archiv wird alle 14 Tage auf Verfügbarkeit geprüft.
Gelöschte, private oder gesperrte Videos bleiben dauerhaft gemerkt: beim Abspielen ausgefallen (YouTube-Fehler 2, 100, 101, 150, 153) → „nicht abspielbar“, bei der Prüfung verschwunden → „nicht mehr verfügbar“. Sie zählen nicht mehr als sendefähig, kommen nicht ins Programm, nicht ins Videothek-Regal und nicht in den Kassettenstapel. Auch wenn eine Suche sie wieder findet, werden sie nicht erneut freigeschaltet oder einsortiert. Probe: `proben/t_ausfall.py`.

### Programm und Profil (Stufe 3)

- **Tagesraster** aus `sendeschema.json`: Frühprogramm (Nachrichten, kurz), Tagesprogramm, Vorabend (stündlich Nachrichten), **20:15 Hauptsendung** als Themenabend, 22:30 Spätprogramm, Nachtprogramm. Jeder Sendeplatz bevorzugt eigene Formate und Längen, und feste Blöcke beginnen möglichst pünktlich (kurze Beiträge füllen die Lücke).
- **Themenabend**: ein starkes, nicht gesättigtes Thema mit genug langen Beiträgen. Es steht einmal am Tag fest und wird neu gewählt, falls du es per „Genug davon“ sperrst.
- **Rollierender Plan**: Jetzt und Danach stehen fest, die nächsten ~2 Stunden sind konkret, der Rest des Tages erscheint als Sendeplätze.
- **Fortsetzung**: Wird der Fernseher mitten in einer Sendung ausgeschaltet, läuft sie beim nächsten Einschalten (innerhalb von 12 Stunden) an der Stelle weiter, sonst später im Tages- oder Nachtprogramm.
- **Sättigung** je Thema: steigt beim Schauen und halbiert sich nach etwa 30 Stunden.
- **Machart**: bevorzugte Formate werden gelernt. Ein früher Abbruch zählt eher gegen Einstieg und Machart als gegen das Thema, „zu lang“ verkürzt die passenden Längen, und erneut Angesehenes zählt stark.

- **Programm passt sich sofort an:** Neue Notizzettel-Stichwörter, ein eingefügter Verlauf oder ein geändertes Interesse planen die Vorschau gleich neu. Bringt die Suche danach passende Videos (Stichwörter: sofort gesucht; Verlauf: Kanal für Kanal nachgeschlagen) oder entsteht ein neues Thema, passt der Hintergrunddienst das Programm noch einmal an – bei Stichwörtern sofort, beim Verlauf höchstens alle 10 Minuten. Laufende und nächste Sendung bleiben stehen.
- **Neue Themen von selbst** (`tv/themenwuchs.py`, alle 6 Stunden): Schaust du abseits deiner Themen wiederholt etwas gern (zu Ende, überwiegend oder 👍) – mindestens drei Videos von mindestens zwei Kanälen, kaum Abgelehntes dazu –, wird daraus ein neues Interesse. Vorlage ist zuerst der Themenkatalog, dann das Entdeckungsfeld, über das die Videos kamen, sonst ein wiederkehrendes Titelwort; mit KI bekommt es einen besseren Namen und mehr Stichwörter. Höchstens ein neues Thema pro Tag, Startgewicht 0,6, danach lernt es wie jedes andere. In „Interessen“ steht es als „von selbst entdeckt“; mit „aus“ abgeschaltet bleibt es aus. Probe: `python proben/t_gewohnheiten.py`.

### Fernbedienung

👍 · 👎 (mit Grund) · ⏭ Überspringen (wird als „gerade kein Interesse“ gelernt) · ★ Kanal merken · 🚫 Kanal sperren (sofort raus, lernt „Kanal nicht“, im Bereich Kanäle aufhebbar) · Genug davon für heute.

### Handy-Fernbedienung

Das Handy steuert den Fernseher übers WLAN, im Browser. Installieren muss man nichts.
- **Koppeln:** Am Fernseher die Taste „Fernbedienung erhalten“ unter dem VU-Meter drücken oder unter „Fernbedienung (Handy)“ auf „Handy koppeln“ klicken. Es erscheint ein QR-Code (5 Minuten gültig).
  - Den QR-Code mit der Handy-Kamera scannen, dann ist die Fernbedienung sofort da und gekoppelt. Handy und PC müssen im selben WLAN sein.
  - Der Hinweis am Fernseher schließt sich von selbst, und es erscheint „Handy gekoppelt“.
  - Über „Zum Startbildschirm hinzufügen“ im Browser-Menü liegt sie wie eine App auf dem Startbildschirm.
- **Ansicht:** Bei Oldschool-Ansicht erscheint die Foto-Fernbedienung, sonst eine moderne. Umschalten geht auch am Handy.
- **Rückmeldung:** Tasten leuchten schwach wie die Dioden am Gerät, und jeder Tastendruck vibriert kurz. Eilmeldungen und Ansagen laufen als Laufschrift übers Display.
- **Sicherheit:** Der Zugang (Port 8770, `TV_FB_PORT`) antwortet nur im Heimnetz und kann nur Tasten senden und den Zustand lesen. Gespeichert wird nur die Prüfsumme des Geräte-Tokens; „Alle Handys entkoppeln“ macht alle Kopplungen ungültig.
- **Android-App (ruht):** `fernbedienung_app` enthält eine Capacitor-Fassung, die nicht mehr ausgeliefert wird. Bauen mit `npm run apk` (außerhalb von OneDrive, in `%LOCALAPPDATA%\MeinFernsehen\apk-bau`).
  - Signiert wird mit dem Projektschlüssel `fernbedienung.keystore`, das Passwort steht in `signatur.local.properties`. Beide Dateien sichern und nie weitergeben.

### Mein YouTube-Verlauf

Am vollständigsten über **Google Takeout** (takeout.google.com → nur „YouTube und YouTube Music“, darin nur „Verlauf“, Format JSON): die Datei `watch-history.json` im Bereich **Mein YouTube-Verlauf** auswählen. Sie bringt Video- und Kanal-IDs und Sehzeitpunkte mit. Oft gesehene Kanäle (ab 3 Videos, höchstens 40) kommen ohne Kontingent direkt in die Probe, und das Profil gewichtet nach dem echten Sehzeitpunkt. Alternativ die Verlaufsseite auf youtube.com oder myactivity.google.com markieren, kopieren und einfügen. Titel → Themen und Kanäle werden zur Starthilfe fürs Profil (Halbwertszeit 45 Tage). Mehrfach gesehene unbekannte Kanäle werden im Hintergrund gesucht und kommen in die Probe. Shorts, ASMR und Einschlafvideos werden übergangen, und die gesehenen Videos selbst kommen nicht ins Programm. Alles bleibt in der lokalen Datenbank, „Verlauf vergessen“ löscht es.

### Regie und Analyst (Stufe 4)

- **Wunsch an die Regie** (Feld über dem Programm), zum Beispiel:
  - „Heute keine Politik“, „Keine Nachrichten“, „Nichts mehr von SEEADLER TV“
  - „Mehr Dokus“, „Lust auf Antike“, „Mehr von Terra X“, „Mach mal was Lustiges“
  - „Nur noch kurze Sachen für zwei Stunden“
  - „Ich interessiere mich zunehmend für Raumfahrt“ (dauerhaft), „Ich interessiere mich für Bergsteigen“ (neues Interesse)

  Programmwünsche gelten bis Sendeschluss oder für die genannten Stunden und erscheinen einzeln aufhebbar in der Regie-Liste.
- **Ohne Sprachmodell** verstehen Regeln die üblichen Formulierungen. Reißerische Titel (Großbuchstaben, Ausrufezeichen, Signalwörter) bekommen einen leichten Abzug, und die Ansage kommt aus einer Vorlage.
- **Mit Qwen** (lokal über **LM Studio** oder Ollama, automatisch erkannt) versteht die Regie auch freie Wünsche. Das Modell entscheidet nie selbst: Seine Antworten werden geprüft (nur bekannte Themen, Kanäle, Formate), und die Auswahl bleibt rechnerisch.
  - Verlangt der LM-Studio-Server einen API-Schlüssel, trägst du ihn unter Einstellungen ein (wird nur in `config.local.json` gespeichert).
  - Der Sender verwendet nur ein **bereits geladenes** Modell und lädt nie selbst eines, damit er andere Projekte in LM Studio nicht stört.
  - **Analyst im Hintergrund** (Einstellungen, standardmäßig aus): bewertet laufend alle Videos (Themen, Machart, reißerisch, Tiefe, Ein-Satz-Zusammenfassung) und formuliert Ansagen. Ist er aus, wird das Modell nur für Regie-Wünsche gefragt, die die Regeln nicht verstehen.
  - Weitere Einstellungen: `llm_url` (leer = automatisch), `llm_model` (leer = erstes geladenes Qwen-Modell).

### Sender (Stufe 5)

- **Senderleiste über dem Bild:** 1 Mein Fernsehen · 2 Doku · 3 Aktuell · 4 Entdeckung · 5 True Crime · 6 Comedy · 7 Film · 8 Serien · 9 Musik · 0 Podcast. Umschalten per Klick oder Zifferntaste. Themensender (`nur_themen` in sender.json) senden nur Videos mit diesem Interessen-Thema; hat ein Themensender wenig Vorrat (< 40 Videos), sucht der Hintergrunddienst dieses Thema zuerst. Ein Sender kann bestimmte Titel bevorzugen (`vorzug`: Muster und Bonus): Comedy zieht Stand-up, Kabarett, Comedians und ganze Bühnenprogramme Pranks und Clips vor.
- Alle Sender greifen auf dasselbe Archiv und dasselbe Interessenmodell zu. Sie unterscheiden sich im Profil (`sender.json`, frei editierbar):
  - erlaubte Formate
  - passende Länge
  - Aktualität (z. B. höchstens 48 h alt)
  - Anteil an Entdeckungen
  - ob das Tagesraster mit Nachrichtenplätzen und Hauptsendung gilt
- **Beim Umschalten** verhält sich alles wie beim linearen Fernsehen: Der verlassene Sender läuft im Hintergrund weiter (seine Sendungen bekommen feste Sendezeiten, Status `geparkt`). Schaltet man zurück, ist Verpasstes verpasst (`verpasst`) und man steigt in die Sendung ein, die jetzt liefe – an der Stelle, an der sie gerade wäre. Ein Sender, der noch nichts geplant hat, „läuft“ seit dem letzten vollen oder halben Stundenschlag: Man steigt mitten in die Sendung ein (Beiträge unter 5 Minuten und Fortsetzungen beginnen von vorn; bleiben weniger als 2 Minuten, ebenfalls). Ausnahme: selbst gewählte Videothek-Filme, gespeicherte Sendungen und Eilmeldungen laufen nicht weiter, sondern werden unterbrochen und sind fortsetzbar. Zeitversatz und Sehverzeichnis gelten senderübergreifend. Probe: `proben/t_linear.py`.
- **Einschalten:** Erst kommt das typische Fernsehrauschen (Schnee und Rauschton, im Browser erzeugt), solange das Programm zusammengestellt wird und die erste Sendung lädt. Läuft sie, verschwinden Bild- und Tonrauschen allmählich (2,5 s).
- **Senderleiste:** Die Sender stehen als Zeile unter dem Bild bzw. Fernseher.
- **OPTIONEN:** Am Gerät gibt es weniger Tasten: ANTENNE, RÖHRE, VIDEO, KI, LINEAR, FIX und PROGRAMM stecken jetzt im Menü der Taste **OPTIONEN** (in der normalen Ansicht „⚙ Optionen“, Tastatur o). Das Menü zeigt die Schalter mit AN/AUS, darunter „Programm neu zusammenstellen“ und die Bereiche Über dich, Notizzettel, Interessen, Mein YouTube, Archiv, Kanäle, Gespeichert, Gesendet und API (die Bereiche gibt es nur noch im Menü; unten auf der Seite steht keiner mehr – das Handy koppelt man mit „Fernbedienung erhalten“ am Gerät bzw. „📱 Fernbedienung“). Bedienung: ▲▼ wählen, ▶/Enter/Klick schaltet an–aus bzw. öffnet, ◀ geht aus einem Bereich zurück ins Menü, im Menü schließen ◀, Esc oder ein Klick daneben. Fernbedienung: 2/8 wählen, 6/5 schalten bzw. öffnen, 4/ZURÜCK zurück; die moderne Fernbedienung mit dem Steuerkreuz und OK. Die Handy-Fernbedienung behält alle ihre Tasten.
- **RETRO (an/aus, im Menü OPTIONEN ganz oben):** Retro aus zeigt statt des Röhrengeräts einen modernen Flachbildfernseher mit 16:9-Bild (static/fernseher_modern.jpg). Rechts sitzt eine Touch-Spalte mit denselben Tasten (gleiche Funktionen, Leuchtpunkte daneben), darunter „QR“ (Fernbedienung erhalten) und der Aus-Timer. Das gekoppelte Handy bekommt dann die moderne Fernbedienung. Videothek, Laden und Speichern erscheinen im Fenster wie in der normalen Ansicht, nicht mit Regal und VHS-Stapel. Die 90er-Werbung in Lücken gibt es nur am Retro-Gerät. Die Wahl merkt sich der Browser.
- **Schnelles Umschalten:** Beim Senderwechsel steht nur die erste Sendung sofort fest (mit dem zuletzt berechneten Interessenprofil). Verfügbarkeitsprüfung, frisches Profil und der Rest des Programms folgen 4 Sekunden später im Hintergrund; wer durchzappt, löst das nur einmal aus. Bis das Bild kommt: am Retro-Fernseher blendet Schnee über (die alte Sendung ist darunter stumm) und blendet kurz aus, sobald die neue läuft; am modernen Fernseher und in der normalen Ansicht läuft die alte Sendung weiter, mitten darüber steht „Kanal wird geladen …“. „Programm wird gesucht …“ beim Einschalten steht unten links im Bild.
- **Nicht verfügbar:** Meldet der Player ein nicht abspielbares Video, geht es sofort zur nächsten Sendung; das Video ist künftig ausgeschlossen und verschwindet auch aus der Videothek.
- **Letztes Video (Menü OPTIONEN):** Die App merkt sich jede Sendung beim Start (YouTube-Link) und danach alle 15 Minuten die Stelle, jeweils mit Zeitstempel (Tabelle `letzte_videos`, die letzten 500; Werbung, Vorspann, Trailer und Eilmeldungen nicht). „Letztes Video“ holt das zuletzt gesehene Video zurück – nicht das gerade laufende – ab 5 s vor der gemerkten Stelle, oder von vorn, wenn man erst angefangen hatte (< 30 s) oder es fast zu Ende war. Die laufende Sendung wird unterbrochen und bleibt fortsetzbar.
- **Verlauf (Menü OPTIONEN):** Alles, was in den letzten 30 Tagen über die App lief, jedes Video einmal, nach Tagen geordnet (Uhrzeit, Kanal, Länge, wie oft gelaufen, Link zu YouTube). Von dort: ▶ von vorn oder ab der gemerkten Stelle abspielen, 👍 als Favorit oder 👎 bewerten – die Bewertung fließt wie die Daumen-Tasten ins Interessenprofil ein.
- **Serien aus Playlists:** Die Seriensuche fragt zuerst nach Playlists („Name komplette Serie“, 100 Einheiten) und liest bis zu drei passende (je höchstens 300 Videos, 1 Einheit je 50). Die Reihenfolge der Playlist ist die Folgenreihenfolge – auch wenn im Titel keine Folgennummer steht; die Staffel kommt aus dem Playlist-Titel. Fremde Serien, Kurzes und Fremdsprachiges bleiben draußen, der Kanal wird zur Durchsicht vorgemerkt. Bringt die Playlist-Suche nichts, folgt wie bisher die Suche nach einzelnen Folgen. „Komplette Serie“ in einem Video zählt als Staffel-Video.
- **Filmanbieter:** Kanäle bekannter Anbieter (`FILMKANAL_NAMEN`, zurzeit Moviedome) werden einmal gesucht – auch Ableger – und als Filmkanal Seite für Seite durchgesehen.
- **Serien im Regal:** Eine Staffel kommt erst ab fünf Folgen als Kassette in die Videothek (ganze Staffeln in einem Video weiterhin).
- **Einblendung im Bild:** Jede Taste am Gerät zeigt oben links im Bild kurz (2,5 s) in grüner Schrift, was passiert – „ANTENNE EIN“, „LINEAR AUS“, „P6 COMEDY“ beim Umschalten. Lautstärke, Kontrast und Farbe zeigen dazu einen Balken aus 20 Strichen mit dem Wert.
- **Taste PROGRAMM** (neben LINEAR): stellt das Programm aller Sender komplett neu zusammen – andere Sendungen, andere Spielfilme, andere Serien. Die laufende Sendung läuft zu Ende; alles danach, auch geparkte Programme anderer Sender und vorgemerkte Film-/Serienplätze, wird verworfen und das bisher Geplante 12 Stunden lang gemieden (Fortsetzungen unterbrochener Sendungen bleiben möglich). Laufende Serien werden zurückgestellt – kommen sie später wieder, geht es bei der ersten ungesehenen Folge weiter.
- **Taste LINEAR** (rechts am Gerät, grüne Leuchtdiode; der Browser merkt sich die Stellung): an = das lineare Umschalten oben. Aus = der verlassene Sender wartet: Schaltet man zurück, geht die Sendung genau an der Stelle weiter, an der man weggeschaltet hat (auch nach Stunden); ein anderer Sender beginnt mit seiner Sendung von vorn statt mittendrin.
- **Lücken füllen (LINEAR an):** Endet eine Sendung vor ihrer Sendezeit – übersprungen, ausgefallen oder vorzeitig zu Ende –, behält die nächste geplante Sendung ihren Beginn. Bis dahin laufen passende Sendungen des Senders, die zusammen hineinpassen (die erste möglichst ab 15 Minuten, nichts unter 3 Minuten). Im Retro-Fernseher (Fernseher-Ansicht mit RÖHRE und ANTENNE an) läuft stattdessen **90er-Werbung**: ein Zusammenschnitt, der lang genug ist (oder mehrere), mittendrin eingestiegen und genau abgebrochen, wenn die nächste Sendung beginnt. Wer die Werbung überspringt, landet gleich bei der nächsten Sendung. Lücken unter 90 Sekunden füllt nichts. Die Werbung sucht die Videothek nebenbei („90er Werbung“, „Werbeblock 90er“ …, bis zu 12 Zusammenschnitte). Probe: `proben/t_luecke.py`.
- **Nach dem Überspringen** kommt möglichst etwas Längeres: ein kurzes freies „Danach“ (unter 15 Minuten) weicht, die nächste Sendung ist ab 15 Minuten lang, sofern bis zum nächsten festen Platz so viel Zeit ist.
- **Pause bei LINEAR an:** Das Programm läuft während der Pause weiter. Beim Fortsetzen springt die Sendung um die Pausendauer nach vorn; ist sie in der Pause zu Ende gegangen, ist sie (und alles danach, was ebenfalls schon vorbei wäre) verpasst, und man steigt mitten in die Sendung ein, die jetzt liefe. Das Bild zeigt „▶ LIVE · 7 MIN. VERPASST“. Selbst gewählte Filme, Videothek, Gespeichertes und Eilmeldungen warten dagegen wie ein angehaltener Videorekorder; Pausen unter 5 Sekunden zählen nicht. Bei LINEAR aus geht es wie bisher an der Pausenstelle weiter. Probe: `proben/t_pause.py`.
- **Umschalten ist kein Überspringen:** Wer wegschaltet, urteilt nicht über die Sendung – kein negatives Signal, und eine nicht zu Ende gesehene Sendung zählt nicht als gesehen, darf also später wieder ins Programm. „Was ich über dich zu wissen glaube“ zeigt „nach N Min. umgeschaltet“.
- **Vorschau ausdünnen:** Mit dem ✕ an einer geplanten Sendung (beim Überfahren der Zeile sichtbar) streichst du sie aus der Vorschau. Die Lücke wird neu gefüllt. Das zählt als schwaches „gerade kein Interesse“, nach dem Titel geurteilt: leicht fürs Thema, etwas stärker für den Kanal. Die laufende Sendung überspringst du wie bisher mit ⏭.

- **Sender umwidmen** (`tv/umwidmung.py`): Bekommt ein Sender im letzten Monat weniger als 2 % der Sehzeit, oder zeigt er überwiegend dasselbe Thema wie ein anderer, häufiger geschauter Sender, fragt der Fernseher etwa 90 Sekunden nach dem Einschalten (höchstens einmal am Tag), ob dort lieber ein anderes Genre laufen soll. Erst ab 15 Stunden Sehzeit im letzten Monat und drei Wochen Nutzung; nie zum Hauptprogramm. Zur Wahl stehen deine Themen mit mindestens 30 Videos im Archiv, die noch keinen eigenen Sender haben (auch von selbst entdeckte), bei einem umgewidmeten Sender auch „Wieder …“ (das ursprüngliche Programm). Programmplatz und Taste bleiben, Vorgemerktes des alten Genres wird verworfen. „Sender behalten“ ruht 60 Tage, „Später“ drei Tage. Die Umwidmung steht in der Datenbank (`sender_umwidmung`), nicht in sender.json – sie übersteht Updates.

### Spielfilme und Serien zu festen Zeiten

- **Spielfilme** aus der Videothek laufen auf jedem Sender zu **eigenen, versetzten Uhrzeiten**, damit nicht überall gleichzeitig ein Film läuft (`film_zeiten` in sender.json): Comedy 15:00 und 20:00, Mein Fernsehen 20:15 und 23:30, Entdeckung 14:00 und 21:30, Doku 22:15, True Crime 22:45 und 1:00, Sender Film 10:00, 16:00, 20:30, 22:00 und 0:00. Ändert man die Zeiten, fallen schon vorgemerkte Plätze zu alten Uhrzeiten weg. Die Filme passen zum Sender (`filme` in sender.json): True Crime zeigt Krimis und Thriller, Comedy Komödien, Doku Kriegsfilme, Entdeckung Science-Fiction, Fantasy, Abenteuer, Western, Musik- und Heimatfilme, das Hauptprogramm vor allem Genres in deinem Fokus (passend zu deinen stärkeren Interessen und zu Filmen, die du gesehen hast: z. B. Krimi, Thriller, Krieg, Science-Fiction, Komödie), aber etwa jeder fünfte Film ist bewusst etwas anderes – ein Western, ein Drama, ein Fantasyfilm (`filme.abseits` in sender.json). Aktuell, Musik und Podcast zeigen keine Filme. Jugendschutz wie im Fernsehen: bis 22 Uhr höchstens FSK 12, ab 22 Uhr FSK 16, ab 23 Uhr FSK 18 (unbekannte FSK bei Horror, Thriller, Krieg und Action zählt als 16). Gewählt wird gut Bewertetes, das du noch nicht gesehen hast (siehe „Keine Wiederholungen“).
- **Eine Serie je Sender**, jeden Tag zur gleichen Zeit die nächste Folge (`serie.zeit`): Mein Fernsehen 18:00, Entdeckung 18:30, Doku 19:00, Comedy 19:30, True Crime 21:00. Gezeigt wird die erste noch nicht gesehene Folge – eine verpasste Folge kommt also noch einmal. Ist eine Serie zu Ende gesehen, beginnt die nächste passende von vorn; dieselbe Serie läuft nie auf zwei Sendern zugleich.
- Die Plätze werden für 24 Stunden vorgemerkt und stehen mit Titel in der Programmvorschau. Die Planung füllt die Zeit davor so, dass der Film pünktlich beginnt (bis zu 3 Minuten früher; passt nichts mehr, bis zu 12 Minuten früher). Läuft die Sendung davor mehr als 20 Minuten über, fällt der Platz aus, ebenso ein Film direkt nach einem Film.
- **Sender 7 Film:** nur Spielfilme, rund um die Uhr (FSK nach Uhrzeit). **Sender 8 Serien:** vier Serien im Wechsel, jeweils die nächste Folge; beginnt er eine neue Serie, nimmt er möglichst eine aktuelle (jüngeres Jahrzehnt laut Wikipedia vor älterem, `serie.aktuell_zuerst`; Probe `proben/t_serien_aktuell.py`). **Sender 9 Musik:** nur Musikclips nach deinem Geschmack – keine Konzerte, Live-Auftritte, Dokus, Podcasts, Talentshows oder Reaktionsvideos (`nur_clips`, `tv/musik.py`). Geschmack = Künstler, deren Clips du gesehen hast (eingefügter YouTube-Verlauf, zu Ende geschaute Clips; 👎 nimmt einen Künstler heraus); daraus sucht der Nachschub „Künstler official music video“ (Interesse „Musikclips“). Probe: `proben/t_musik.py`. Nachschub für Themensender (Musik, Comedy, True Crime, Podcast) hat eine eigene Reserve von 600 Einheiten am Tag, die Videothek- und Seriensuchen nicht aufbrauchen können; ist ein Sender praktisch leer (unter 10 passenden Videos), wird alle 5 statt alle 30 Minuten gesucht. Die Tagesgrenze von 9.000 Einheiten gilt immer. Probe: `proben/t_themen_reserve.py`. **Sender 0 Podcast:** lange Gespräche, Interviews, Podcasts (ab 15 Minuten).

**Keine Wiederholungen:** Was du gesehen hast, läuft nicht noch einmal – Sendungen, Spielfilme (auch nicht in einem anderen Upload desselben Films) und Serienfolgen. Als gesehen zählt nur, was du wirklich angeschaut hast: laut Sehverzeichnis teilweise oder ganz gesehen, oder im eingefügten YouTube-Verlauf. Was nur im Programm stand oder bloß angespielt wurde (unter 30 Sekunden bzw. 5 %), zählt nicht. Wer beim Umschalten weggeht, hat es gesehen, sobald er mindestens 2 Minuten drin war; nur kürzeres Durchzappen darf wiederkommen. Erst wenn für einen Sender alles Passende gesehen ist, wird wiederholt – das am längsten nicht Gesehene zuerst, im Programm als „Wiederholung“ gekennzeichnet. Unterbrochenes wird wie bisher fortgesetzt.

**Nachrichten auf Mein Fernsehen:** fest um ca. 12, 15 und 20 Uhr (`nachrichten_zeiten` in sendeschema.json; bis zu 10 Minuten früher oder 40 Minuten später, lange Sendungen werden nicht darüber geplant), im Programm als „Nachrichten um 12 Uhr“. Zeigt dein Profil eine Abneigung gegen Nachrichten (Machart „Nachricht“ deutlich negativ – oft früh übersprungen oder abgelehnt), entfallen sie. Dazu kommen nur noch im Frühprogramm (5–9 Uhr) Nachrichten im Abstand.

**Woher die Serien kommen** (`tv/serien.py`): Die deutsche Wikipedia listet Fernsehserien nach Jahrzehnten („Fernsehserie der 1980er Jahre“ usw., 1960er bis 2010er) mit Genre-Kategorien (Kriminal-Fernsehserie, Sitcom, Dokumentarreihe …). Daraus entsteht eine Vorschlagsliste, nach Bekanntheit geordnet (Artikellänge; deutsche Produktionen zählen dreifach, weil sie auf YouTube viel öfter vollständig zu finden sind; ältere Serien zählen mehr – 1960er/1970er dreifach, 1980er 2,5-fach, 1990er 1,5-fach, 2000er nur 0,6- und 2010er 0,3-fach, denn neue Streaming- und US-Serien wie „Barry“ oder „Grey's Anatomy“ stehen fast nie ganz auf YouTube; Seifenopern und Zeichentrick werden nicht gesucht), z. B. Columbo, MacGyver, Knight Rider, Alf, Ein Colt für alle Fälle, Ich heirate eine Familie. Auf YouTube wird dann gezielt „<Serie> ganze Folge deutsch“ gesucht, höchstens 20 Suchen am Tag (2000 Einheiten, nur solange das Tageskontingent unter 8000 liegt), im Stundentakt – brachte eine Suche nichts, kommt die nächste Serie schon nach 15 Minuten dran –, außerdem nach weiteren Folgen der laufenden Serien. Abwechselnd wird die bekannteste offene Serie gesucht und die bekannteste für den Sender mit den wenigsten Serien.

**Ganze Kanäle:** Serien stehen oft komplett in einem Kanal. Jeder Kanal, aus dem eine Folge stammt, wird deshalb Seite für Seite durchgesehen (Upload-Liste: 1 Einheit je 50 Videos statt 100 für eine Suche; höchstens 600 Einheiten am Tag, höchstens 2000 Uploads je Kanal). Übernommen werden ganze Folgen dieser Serie, Folgen anderer Serien aus den Wikipedia-Listen – Kanäle wie „Kultserien“ zeigen oft mehrere – und auch andere Serien des Kanals, die nicht in den Listen stehen, sobald dort mindestens drei verschiedene Folgen davon liegen (einzelne „Folge 3“-Titel bleiben draußen). Kanäle, die schon Folgen lieferten, werden nach dieser Regel einmal neu durchgesehen. Eine Folge zählt nur mit Staffel/Folge im Titel („S02 E01“, „Staffel 3 Folge 15“, „Folge 7“), **mindestens 20 Minuten** (kürzer = Ausschnitt; Sitcoms wie „Sledge Hammer“ haben rund 23 Minuten) und höchstens 100 Minuten, ohne Podcasts, Talkshows, Trailer oder Teile eines Spielfilms; eine Serie braucht mindestens drei Folgen. Zugeordnet wird über die Wikipedia-Kategorien, sonst über Thema und Format der Folgen.

**Ganze Staffel in einem Video:** Manche Serien stehen als ein langes Video mit der ganzen Staffel auf YouTube („Staffel 2 komplett“, „Komplette Staffel 3“, „alle Folgen am Stück“, „Folge 1-6“, „Marathon“; länger als 100 Minuten, höchstens 24 Stunden, deutsch, einbettbar). Sie werden bei der Seriensuche, beim Durchsehen der Kanäle und aus dem Archiv erkannt (Tabelle `serien_staffelvideos`) und stehen als eigene Kassette im Regal („ganze Staffel in einem Video (6 Std.)“). Sie laufen dann entsprechend lang am Stück. Gibt es dieselbe Staffel schon als einzelne Folgen, bleibt es bei dieser Kassette. Ins laufende Programm des Seriensenders kommen Staffel-Videos nicht, weil die einzelnen Folgen darin nicht bekannt sind.

**Serien im Regal:** Jede Staffel (ab zwei Folgen) steht als eine VHS-Kassette im Regal (Genre „Serie“, eigenes Farbkästchen; mit TMDB-Schlüssel mit deutschem Staffelplakat). Ein Klick spielt die Folgen der Staffel nacheinander ab (Playlist), danach plant der Sender weiter. Probe: `proben/t_serien.py`.

**Weiterschauen und Folge wählen:** Die Kassette beginnt dort, wo man in der Staffel aufgehört hat – auch am nächsten Tag: nach einer zu Ende gesehenen oder übersprungenen Folge mit der nächsten, nach einer unterbrochenen Folge an der Stelle (5 s davor; unter 30 s gesehen: von vorn, ab 95 %: die nächste). Nach der letzten Folge beginnt die Staffel von vorn. Solange eine Kassette läuft, stehen rechts über dem Programm alle Folgen der Staffel als Nummern – ein Klick springt direkt zu dieser Folge (auch zurück). Überspringen und Streichen bei Selbstgewähltem aus Regal und Kassettenstapel zählen nicht als „mag ich nicht“ (nur 👎 mit Grund zählt). Die Serie läuft außerdem auf dem Seriensender zur festen Zeit weiter – ab der Folge nach dem, was man schon gesehen hat. Probe: `proben/t_kassette_weiter.py`.

**Nur Spielserien im Regal:** Ins Regal kommen erzählte Serien und Doku-Reihen, die in der Wikipedia als Reihe geführt sind. Shows, Spielshows, Stand-up, Wrestling sowie unbekannte Dokus und Reportagen (z. B. Wipeout, Takeshi's Castle, Roast Battle, Folgen von „RTL Doku“) stehen nicht im Regal – auf den Sendern laufen sie weiter. Entscheidend ist bei bekannten Serien die Wikipedia-Kategorie, sonst der Serien- und Kanalname bzw. ob die meisten Folgentitel „Doku“/„Reportage“ heißen (`serien.spielserie`). Probe: `proben/t_regal_serien.py`.

**Im Regal angefangen → läuft im Programm weiter.** Wer eine Serie aus dem Regal startet, bringt sie ins Programm (Hinweis „… läuft ab jetzt auch auf Serien weiter.“): Sie übernimmt einen freien der vier Plätze des Seriensenders, sonst den, der am längsten belegt ist (die verdrängte Serie gilt nicht als beendet und kommt später an ihrer Stelle wieder). Sie läuft dort weiter, auch wenn sie eigentlich für einen anderen Sender gesucht wurde (Tabelle `serien_wunsch`). Läuft sie schon irgendwo, ändert sich nichts.
- **Zu ähnlicher Zeit:** Ab dem nächsten Tag kommt auf dem Seriensender täglich die nächste ungesehene Folge ungefähr zur Uhrzeit, zu der man sie angefangen hat (auf die Viertelstunde gerundet, z. B. 20:05 → 20:00; ab 15 Minuten vorher).
- **12 Stunden später woanders:** Dieselbe Folge läuft 12 Stunden danach als Wiederholung auf einem anderen Sender, zu dem die Serie passt (Genre, z. B. Krimiserie → True Crime; sonst das Hauptprogramm) – aber nur, wenn man sie noch nicht gesehen hat.
- **Was weichen muss:** Bis zu 45 Minuten vor der Zeit ersetzt die Folge eine Sendung, die bei dir nicht hoch im Kurs steht (Wert unter dem Mittel der Auswahl); spätestens zur Zeit selbst kommt sie. Fortsetzungen, Nachrichten, Filme und Serienplätze bleiben unangetastet. Ist der Seriensender umgewidmet, gibt es keine Übernahme. Probe: `proben/t_wunschserie.py`.

### Sendeverwaltung (Plan: `PLAN_SENDEVERWALTUNG.md`)

- **Persönliche Programmzeit:** Pausierst du, steht dein Programm still und du schaust zeitversetzt. Die Kopfzeile zeigt dann „zeitversetzt um …“, sonst „● live“.
- **Browser zu, Abwesenheit, Pause über 3 h** gelten als Sendepause.
  - Die Seite meldet sich alle 5 s beim Server. Bleibt das 30 s aus (Tab im Hintergrund: 150 s), schaltet der Sender in die Sendepause.
  - Was laut Plan in der Zwischenzeit gelaufen wäre, kommt ins Sendearchiv und in den Nachholpool.
- **Nachholredaktion:** Sie bewertet Verpasstes mit festen Regeln, ohne Sprachmodell.
  - Haltbarkeit: Nachrichten 6 h, Kurzbeiträge 2 Tage, Reportagen 7 Tage, Dokus unbegrenzt.
  - Verworfen wird immer mit Grund: überholt, zu alt, schon gesehen, nicht mehr verfügbar oder kein Platz.
- **Rückkehr:** Ein Hinweis „↩ Willkommen zurück – …“ kündigt die Folge an:
  1. Die unterbrochene Sendung wird fortgesetzt (5 s vor der Stelle).
  2. Höchstens zwei verpasste Beiträge werden nachgeholt.
  3. Danach geht es mit dem laufenden Programm weiter, und der Zeitversatz geht auf 0.
- **Sehverzeichnis** je Video: angefangen, teilweise gesehen oder abgeschlossen (ab 90 %). Der Zustand steigt nur.
- **Protokolle:** Zustandswechsel, Sendearchiv und Redaktionsentscheidungen sind nicht nachträglich änderbar und enthalten Begründung und Regelversion.
- **Proben** mit simulierter Uhr: `python proben/t_schritt1.py` … `t_schritt8.py`, dazu `t_sender.py`.
  - Sie arbeiten nur in Wegwerf-Datenbanken oder Kopien. Die echte Datenbank lesen sie nur.
  - Stand am 02.12.2026: alle bestanden.

**Link der Sendung:** Unter Titel und Angaben zur laufenden Sendung steht ihr YouTube-Link; das 📋 daneben kopiert
ihn in die Zwischenablage (wie Strg+C), danach zeigt es kurz ✓.

### Was ich über dich zu wissen glaube

Ganz oben unter dem Bild beschreibt der Sender in wenigen Sätzen, was er über dich gelernt hat; aufgeklappt stehen
die Belege dabei: je Interesse Gewicht = Grundgewicht × Gelerntes, die Sehvorgänge, die es verschoben haben
(„zu Ende geschaut“, „nach 8 s übersprungen“, 👎 …), gemochte und gemiedene Kanäle, Machart und Sehgewohnheiten.
Abgeleitet wird es aus denselben Daten wie die Planung (`tv/selbstbild.py`, `profile.compute(spur=…)`), ohne
Sprachmodell. Korrigiert wird bei „Interessen“, „Kanäle“ oder mit 👍/👎. Probe: `python proben/t_selbstbild.py`.

### Eilmeldungen und Livestreams

Berichten mindestens drei voneinander unabhängige Nachrichtenkanäle (darunter ein öffentlich-rechtlicher Sender oder
ein Verlag, mindestens ein Beitrag in deiner Sprache) innerhalb von drei Stunden über dasselbe Ereignis, das in den
48 Stunden davor kaum vorkam, erscheint eine rote **Eilmeldung** unter dem Bild. Auf „Mein Fernsehen“ und „Aktuell“
kommt sie als nächste Sendung, die laufende Sendung läuft zu Ende. Läuft dazu ein Livestream, wird er gesendet,
höchstens 15 Minuten lang. Ableger desselben Betreibers zählen als eine Quelle, angekündigte Live-Übertragungen
(Anhörungen, Pressetermine) gelten nicht als Beleg. Regie-Sperren gelten auch für Eilmeldungen.
Code: `tv/eilmeldung.py` (läuft nach jedem Feed-Durchlauf), Probe: `python proben/t_eilmeldung.py`.

### Bauchbinde

Zu Beginn jeder Sendung blendet sich unten im Bild für 8 Sekunden eine halbtransparente Bauchbinde ein: Uhrzeit,
Sender, YouTube-Kanal (mit Kanalart), Titel mit Kennzeichen (LIVE, EILMELDUNG, FORTSETZUNG …), Format, Länge,
„bis“-Uhrzeit, Veröffentlichungsdatum, Thema, Sendeplatz und „Im Anschluss“. Kurz vor Schluss kommt sie noch
einmal mit „Gleich: …“. Jederzeit: Taste **i**, ℹ oder INFO am Gerät – das klappt zugleich die Programmspalte
rechts ein bzw. wieder aus, damit der Fernseher die ganze Breite bekommt (der Browser merkt sich die Wahl).
Der Fernseher passt dabei immer ganz ins Fenster: Er wird nur so breit, wie die Fensterhöhe es zulässt. Vollbild mit Einblendungen: Taste **f** oder ⛶
(der YouTube-eigene Vollbild-Knopf ist dafür ausgeblendet).

### Fernseher und Röhrenbild

📺 (Taste **t**) zeigt das Programm im Bildschirm eines alten Fernsehers (`static/fernseher.jpg`). Die Knöpfe am
Gerät funktionieren (mit Symbolen statt Schrift, `static/tasten.png`, gebaut mit `werkzeuge/tasten_symbole.py`):
Power (einschalten, danach Bauchbinde), Channel +/− (Sender wechseln), Volume +/−.
▦ (Taste **r**) legt das typische RGB-Muster einer Bildröhre über das Bild, mit Zeilen und leichtem Flimmern, in
beiden Ansichten. 📡 (Taste **a**) simuliert schwachen Antennenempfang: kaum sichtbarer Grundschnee und alle
4–14 Sekunden eine kurze Störung (0,3–1,6 s) aus ein paar wandernden Rauschstreifen mit leichtem seitlichem
Verziehen – das Bild fällt dabei nie aus. Alle drei Einstellungen merkt sich der Browser. ⛶ zeigt im Fernseher-Modus das ganze Gerät im Vollbild.

### Videothek (VHS-Regal)

- **Taste VIDEOTHEK am Gerät** (oder `v`, nur in der Fernseher-Ansicht): Das Gerät rutscht nach rechts aus dem Bild, links hängt das VHS-Regal (`static/regal.jpg`) daran. Passen nicht alle Filme in ein Regal, folgen weitere nach links (◀ / Pfeiltasten). 📺 oder `Esc` führt zurück zum Fernseher.
- **Cover anklicken:** Das Gerät rutscht zurück, und der Film läuft. Die laufende Sendung wird unterbrochen und kann später fortgesetzt werden. Nach dem Film plant der eingeschaltete Sender weiter.
- **Mit KI (Taste KI an, Modell bereit):** Ein Klick aufs Cover öffnet erst die Filmkarte: links das Cover groß, rechts Jahr, Genre, FSK, Bewertung, Regie, Darsteller und ein paar Sätze der KI.
  - Die KI schreibt keine Inhaltsangabe. Sie erzählt etwas zum Film in seiner Zeit; den Blickwinkel gibt `tv/videothek.py` zufällig vor (Entstehungszeit, Schauspieler, Regie, Kino damals, im Fernsehen, das Genre damals, Videothek/VHS). Sie soll nichts erfinden, Links werden entfernt.
  - Der Text wird gemerkt, solange der Server läuft. Ganz unten steht klein und kursiv, dass KI sich irren und etwas dazuerfinden kann.
  - **Zurücklegen** (oder `Esc`, oder daneben klicken) schließt nur die Karte, man stöbert weiter. **Abspielen** (oder `Enter`) startet den Film wie gehabt.
  - Probe: `python proben/t_videothek_ki.py`.
- **Taste VIDEO (Leuchtdiode):** Ist sie an, laufen vor dem Film ein alter VHS-Vorspann mit FSK-Ansage (passend zur FSK des Films, falls bekannt) und zwei Trailer aus der Zeit des Films (± 2 Jahre, sonst weiter gefasst).
- **Bestand (`tv/videothek.py`):** deutschsprachige Spiel- und Kinofilme, die frei auf YouTube stehen.
  - Eine eigene, sparsame Suche läuft im Aufbau alle 15 Minuten, danach alle 2 Stunden, höchstens 12 Suchen am Tag.
  - Ins Regal kommt nur, was Wikidata – oder, mit TMDB-Schlüssel, ersatzweise TMDB – eindeutig als Film erkennt (Jahr ± 1, sonst exakter Titel und grob passende Länge: 65–140 % der offiziellen Laufzeit, wegen TV-Schnitten, Langfassungen und PAL). Von dort kommen auch Titel, Jahr, Genre und FSK.
  - Der Abgleich läuft in einem eigenen Hintergrund-Faden (höchstens 6 Filme pro Minute). Bremst Wikimedia (429), gleicht TMDB allein weiter ab.
  - Das Cover stammt aus Wikipedia und wird lokal abgelegt (`%LOCALAPPDATA%\PersonalTVideothek_cover`). Der Abgleich ist gedrosselt; drosselt Wikimedia selbst, wird pausiert.
  - Mehrfach hochgeladene Filme stehen nur einmal im Regal.
- **Köder-Titel und Kanäle:** Titel wie „😱 … wird dich bis zur letzten Sekunde fesseln“ werden nicht aufgenommen. Ein Kanal wird für die Videothek gesperrt und künftig ignoriert, wenn er mindestens 2 Köder-Titel geliefert hat oder 4 seiner Filme geprüft wurden, ohne dass einer erkannt wurde. Die Sperren stehen in `videothek_kanaele`.
- **Beim Serverstart** werden alle Videothek-Links bei YouTube geprüft (1 Einheit je 50 Videos). Gelöschte, private oder nicht mehr einbettbare Videos verschwinden automatisch aus dem Regal.
- **Aufnahme:** „Film“ oder „Movie“ in Titel oder Beschreibung, mindestens 60 Minuten, deutsch; Doku-Hinweise schließen aus. Fernsehfilm-Reihen (Tatort, Polizeiruf 110) gelten auch ohne „Film“ und trotz „Folge“. Ein Jahr in Klammern („Casino (1995)“) gilt fest; sonst darf ein abweichendes (Upload-)Jahr nur bei exaktem Titel **und** passender Länge übergangen werden.
- **Suchbegriffe:** Grundform × Genre/Jahrzehnt/Reihe (über 100), dazu einmal am Tag die neuesten Uploads; schon Gespeichertes wird nicht erneut abgerufen.
- **Filmkanäle:** Ein Kanal mit mindestens 2 erkannten Spielfilmen (und mindestens der Hälfte erkannt) wird Filmkanal. Seine Upload-Liste wird Seite für Seite durchgegangen (1 Einheit je 50 Videos, höchstens alle 2 Minuten, 150 Seiten am Tag), danach einmal am Tag die neueste Seite. Bei Filmkanälen genügen Länge und Sprache.
- **Deutsche Plakate (TMDB):** Mit einem kostenlosen TMDB-Schlüssel (themoviedb.org → Einstellungen → API; unter Einstellungen eintragen, API-Schlüssel oder Lesezugriffs-Token) holt die Videothek das deutsche Kinoplakat, sonst eines ohne Schrift; ohne Treffer bleibt das Wikipedia-Plakat. Schon erkannte Filme werden im Hintergrund nachgerüstet (4 pro Minute). *Diese Anwendung nutzt die TMDB-API, ist aber nicht von TMDB unterstützt oder zertifiziert.*
- Vorspänne und Trailer laufen nie im normalen Programm. Probe: `python proben/t_videothek.py`.

### Freundschafts-Mix (`tv/freunde.py`)

Gemeinsam fernsehen wie früher, ohne Live-Verbindung und ohne Anzeige, wer gerade schaut: Ein Mix legt für eine Woche
einige Sendungen zu festen Zeiten fest. Bei allen, die ihn übernommen haben, laufen sie zur selben Zeit.

- **Tasten:** In der normalen Ansicht 👥 Freunde unter dem Bild, in der Fernseher-Ansicht FREUNDE am Gerät (oder `m`). Am Gerät daneben **FIX** mit gelber Leuchtdiode: fixiert alle laufenden Mixe bzw. löst sie.
- **Erstellen:** Taste Freunde → „Mix erstellen“.
  - Bis zu 7 ungesehene Sendungen nach deinem Geschmack, aus verschiedenen Kanälen.
  - Höchstens eine pro Tag, werktags 18–22 Uhr, am Wochenende 14–22 Uhr.
  - Jede läuft auf einem passenden Sender, der kein reiner Film- oder Seriensender ist.
  - Feste Film- und Serienplätze bleiben frei. Am selben Tag liegen mindestens 90 Minuten dazwischen.
  - Gültig 7 Tage ab heute.
- **Teilen:** QR-Code oder Link verschicken.
  - Inhalt: `FM1.<Schlüssel>.<ab>.<Runde>.<Einträge>`; jeder Eintrag hat 15 Zeichen: Wochentag 1–7, Viertelstunde 00–95, Sendertaste und YouTube-ID.
  - Höchstens 40 Einträge, also etwa 650 Zeichen (QR-Version bis 20, `tv/qr.py`).
  - Der Link `http://127.0.0.1:<Port>/?mix=…` öffnet beim Freund dessen eigenen Fernseher am PC.
- **Empfangen:**
  - Den Link am PC öffnen, oder in der Freunde-Ansicht einfügen und „Prüfen“.
  - Oder auf der Handy-Fernbedienung 👥 FREUNDES-MIX → „QR-Code fotografieren“, „Bild / Screenshot wählen“ oder den Link einfügen.
  - Danach „Übernehmen“ oder „Übernehmen + eigene dazumischen“. Dazumischen fügt bis zu 7 eigene Sendungen hinzu, erhöht die Runde und liefert einen neuen Link zum Zurückschicken.
  - Ein älterer Stand ändert nichts.
  - Unbekannte Videos des Freundes werden einmal bei YouTube nachgeschlagen (1 Einheit je 50; YouTube-Schlüssel nötig). Sie bekommen den Status `freunde` und laufen nur auf ihrem Mix-Platz.
- **Nur Mixe, sonst nichts:** Angenommen wird ausschließlich ein gültiger Mix-Code oder der eigene Link (`127.0.0.1`/`localhost`, nur `?mix=`).
  - Abgelehnt werden fremde Links (auch mit Mix-Code darin), Links mit Zusätzen, `javascript:`, YouTube-Links, andere QR-Codes und Text.
  - Es wird nie etwas geöffnet.
- **QR vom Foto:** Die Kamera im Browser braucht HTTPS, deshalb wird ein Foto ausgewertet.
  - Das Handy (`static/fernbedienung/qrlesen.js`) verkleinert das Bild auf höchstens 1600 px.
  - Es findet die drei Suchmuster und probiert alle Größen. Die perspektivische Abbildung kommt über das Ausrichtungsmuster unten rechts.
  - Pro Modul entscheidet eine 3×3-Pixel-Mehrheit.
  - Es schickt bis zu 16 Kandidaten-Raster als Hex (`<Größe>:<Bits>`) an den PC.
  - `qr.raster_lesen` liest sie, auch gespiegelt, mit Reed-Solomon-Fehlerkorrektur. Danach prüft `freunde.lesen` streng.
  - Testbilder (gedreht, schräg, unscharf, verrauscht): 62 von 64 gelesen.
- **Im Programm:** Mix-Plätze sind Sendeplätze der Art `freunde`; die Planung hält die Zeit wie bei Spielfilmen ein.
  - Schon gesehen und **nicht fixiert** → Ersatz: ganz anderes Thema als das Original, keins deiner 3 Lieblingsthemen, kein Favorit, ein Kanal ohne Pluspunkte (unbekannte zuerst), 50–150 % der Länge. Auf Themensendern (z. B. True Crime) darf der Ersatz vom Senderthema abweichen.
  - **📌 Fixieren** → das Gesehene bleibt, der gemeinsame Moment geht vor.
  - „Beenden“ entfernt den Mix und seine künftigen Plätze.
- Probe: `python proben/t_freunde.py`.

## Daten

- Datenbank: `%LOCALAPPDATA%\PersonalTV\tv.db`, bewusst außerhalb von OneDrive
- Schlüssel und Einstellungen: `config.local.json` (nicht weitergeben)
- Zusätzliche Einstellungen in `config.local.json`: `daily_search_budget` (Standard 3000 Einheiten), `search_paths` (Anteile je Suchweg), `languages` (Standard `["de"]`; Englisch lässt sich unter Einstellungen zuschalten), `plan_horizon_min`, `discovery_share`

## Installierbare Version

`python werkzeuge/paket_bauen.py` baut `dist/MeinFernsehen-<Datum>.zip`. Darin: das Programm, `installieren.cmd` (Installation für den angemeldeten Benutzer nach `%LOCALAPPDATA%\Programs\MeinFernsehen`, Startmenü- und Desktop-Verknüpfung, Eintrag unter „Installierte Apps“), `start.pyw` (startet ohne Konsolenfenster und öffnet den Browser), `deinstallieren.ps1` und `LIESMICH.txt` (u. a. wie man einen eigenen YouTube-Schlüssel anlegt). Voraussetzung auf dem Ziel-PC: Python 3.10+ (das Installer-Skript bietet sonst winget an).
Nie im Paket: `config.local.json` (Schlüssel), Datenbanken, Protokolle – das Bauskript bricht ab, falls doch etwas Schlüsselartiges drinsteckt. Die Start-Interessen werden ohne die eigenen Gewichtungen ausgeliefert.

## KI-Taste

Die Taste **KI** am Gerät schaltet das Modell (Qwen über LM Studio/Ollama) ganz ab oder zu (`ki` in der Konfiguration). Aus: kein einziger Modellaufruf – Regie nur nach festen Mustern, Themen nur über Stichwörter, Clickbait über die Regel, Ansagen aus der Vorlage. Die grüne LED leuchtet nur, wenn die KI an **und** ein Modell erreichbar ist. Läuft weder LM Studio noch Ollama, meldet die Taste das ehrlich („kein Modell erreichbar – läuft über Regeln“) und die LED bleibt aus, bis ein Modell da ist.

### Ohne KI: Ersatz in zwei Stufen

**1. Eingebauter Wortabgleich (immer da, nichts zu installieren).** Verstehen weder die festen Regeln noch ein Modell einen Regie-Wunsch, gleicht der Sender die Wörter unscharf mit den Stichwörtern der Interessen ab – auch mit Tippfehlern („Raumfart“) und Wortstämmen („Schlagzeuger“ → Musik). Wörter, die nirgends als Stichwort stehen, sucht er im Archiv: Haben die Videos mit diesem Wort im Titel überwiegend dasselbe Thema („Pyramiden“ → Antike), nimmt er das. „nicht/kein/nervt/genug“ sperrt, „weniger/seltener“ dämpft, sonst mehr davon; „für 2 Stunden“ gilt weiter. Er versteht keine Satzlogik, nur *worum* und *mehr/weniger/keins*. Quelle in der Antwort: „Ersatz (Wortabgleich ohne Modell)“.

**2. Mini-KI (optional, Einstellungen → Mini-KI).** Ein kleines Qwen (`qwen2.5:1.5b`, ~1 GB) über Ollama springt ein, wenn LM Studio nicht läuft. Wählbar:
- **CPU** (empfohlen, wenn KI gewünscht): braucht keinen Grafikspeicher, nur Arbeitsspeicher; langsamer (einige Sekunden pro Wunsch). Nur für Regie-Wünsche, keine Dauer-Analyse im Hintergrund. Ollama gibt den Speicher 10 Minuten nach der letzten Anfrage wieder frei.
- **Grafikkarte**: nur wenn du das ausdrücklich wählst – nicht jeder hat genug Grafikspeicher oder will ihn für den Sender hergeben. Die Einstellungen zeigen dazu den freien Grafikspeicher (NVIDIA, über `nvidia-smi`) als Entscheidungshilfe; unter 2 GB frei wird die CPU empfohlen.
- **aus** (Standard): nur Regeln und Wortabgleich.

Ollama bietet der Installer freiwillig mit an (über winget); sonst installierst du es selbst von ollama.com – die App selbst lädt keine Programme. Ist Ollama da, aber noch keine Mini-KI, erscheint der Knopf **Mini-KI laden** – er lädt das Modell erst nach Rückfrage über Ollama herunter, nie von selbst. Konfiguration: `llm_mini` (`cpu`/`gpu`/`aus`), optional `llm_cpu_modell` für ein anderes kleines Modell (höchstens 5 GB).


## Ausschalt-Timer

Regler **AUS-TIMER** rechts am Gerät, unter den Tasten: ganz links = aus, sonst in Viertelstunden von 15 min bis 3 Std. Die Anzeige zählt herunter, der Regler wandert mit. Ist die Zeit um, geht der Fernseher von selbst aus (die laufende Sendung wird als abgebrochen gemeldet, Grund „ausschalttimer“) und zeigt wieder das Einschalt-Bild.

## Videothek sortieren

Oben rechts im ersten Regal: **SORTIEREN: GENRE · A–Z · JAHR · REGIE · BEWERTUNG**. Regie ordnet nach dem Nachnamen der (ersten) Regie, darin nach Jahr. Bewertung zeigt die besten zuerst (nochmal klicken: schwächste zuerst). Genre sortiert nach Genre und darin alphabetisch, A–Z alphabetisch nach Titel (Zahlen natürlich, Umlaute richtig), Jahr nach Erscheinungsjahr. Nochmal auf dieselbe Sortierung klicken kehrt sie um (▲/▼, z. B. neueste Filme zuerst); Filme ohne Genre oder Jahr stehen immer hinten. Die Wahl merkt sich der Browser.
Jedes Cover trägt oben links ein kleines farbiges Kästchen für sein Genre (Action orange, Thriller indigo, Krimi petrol, Horror rot, Komödie gelb, Drama braun, Liebe pink, Krieg oliv, Western ocker, Science-Fiction hellblau, Abenteuer grün, Familie hellgrün, Fantasy lila …); die Legende steht unten im ersten Regal, Titel/Jahr/Genre zeigt der Tooltip.

## Lautsprecher und VU-Meter

Ein Klick auf die Lautsprecherabdeckung unter den Tasten lässt sie nach vorn abfallen; dahinter sitzt ein klassisches VU-Meter mit zwei Kanälen (L/R) aus je 16 Leuchtdioden – 10 grün, 3 orange, 3 rot – mit kurz stehenbleibender Spitze. Ein Klick auf das VU-Meter setzt die Abdeckung wieder auf; der Zustand wird gemerkt.

Ehrlicher Hinweis: Den Ton im offiziellen YouTube-Player kann die Seite nicht abhören (fremde Herkunft). Die Anzeige folgt daher Wiedergabe und Lautstärke: Läuft das Video, bewegen sich die Dioden in einem musik-/sprachähnlichen Verlauf, der mit VOLUME + / – größer oder kleiner wird; bei Pause, stumm oder ausgeschaltet bleibt sie still. Sie zeigt also nicht den tatsächlichen Pegel des Videos.

## Tastenklick

Jede Taste am Gerät klickt hörbar beim Drücken (mit der Maus oder per Tastatur Enter/Leertaste). Der Klick wird im Browser erzeugt (Web Audio: kurzer gefilterter Rauschanschlag plus leises tiefes „Tock“), es gibt keine Tondatei, und er klingt jedes Mal minimal anders.

## Tasten KONTRAST + / – und FARBE + / –

Die beiden Tasten unter VOLUME stellen den Kontrast des Videobilds in Zehnerschritten zwischen 50 % und 150 % ein (Anzeige kurz unten im Bild, z. B. „Kontrast 120 %“). Die Einstellung wird im Browser gemerkt und gilt für alle Sendungen; Bauchbinde und Einblendungen bleiben unverändert.

**FARBE + / –** darunter regeln die Farbsättigung in Zehnerschritten von 0 % (schwarz-weiß, wie ein alter Fernseher) bis 200 % (knallbunt); ebenfalls gemerkt. Kontrast, Farbe und die VHS-Farbstörungen wirken zusammen, ohne sich gegenseitig zu überschreiben.

## Cover

Das Cover kommt bevorzugt von TMDB: ein deutsches Plakat, sonst eines ohne Schrift, sonst ein englisches, zuletzt das Hauptplakat des Films; bei Wikidata-Treffern ohne TMDB-Plakat das Bild aus der Wikipedia. Filme, die früher ohne Cover blieben, weil nur deutsch/schriftlos gesucht wurde, werden im Hintergrund erneut versucht (`tmdb_takt`, 4 pro Durchlauf).

**Suchen nach Regie und Schauspielern:** Oben links im ersten Regal steht das Feld **SUCHEN**. Es findet Filme nach Titel, Regie, Hauptdarstellern und Rollennamen – z. B. „Hitchcock“, „Spielberg“, „Heinz Rühmann“, „Louis de Funès“ (auch „funes“), „Tom Selleck“ oder „Schimanski“. Groß/klein und Akzente spielen keine Rolle; mehrere Wörter müssen alle vorkommen. Die Suche lässt sich mit dem Genre-Filter kombinieren; ✕ oder Esc leert sie. Regie und Darsteller stehen auch im Tooltip des Covers.

**Regal-Schild und Fernbedienung im Regal:** Das Schild oben in jedem Regal (im Fenster: der Fenstertitel) zeigt den Film unter der Maus bzw. den markierten – bei Serien-Kassetten mit der Zahl der Folgen in Klammern; die Genre-Legende steht auf jedem Regal. Ist die Videothek offen, bewegen die Zifferntasten 2/4/6/8 der Fernbedienung die Markierung (hoch, links, rechts, runter), 5 wählt aus; auf der modernen Fernbedienung tut das Steuerkreuz dasselbe (OK = auswählen). Am Ende eines Bretts geht es mit ◀ ins nächste Regal. Ist die Filmkarte offen (KI an), spielt 5 bzw. OK den Film, ZURÜCK legt ihn zurück.

**ZUFALL:** Neben dem Suchfeld spielt die Taste **ZUFALL** sofort einen Spielfilm aus dem Regal – keine Serie, keine Doku, Note ab 6,5 (IMDb, sonst TMDB, mindestens 50 Stimmen), noch nicht gesehen. Genres, die zu deinen Interessen passen (z. B. Comedy → Komödie, True Crime → Krimi/Thriller, Militärgeschichte → Krieg) oder die du schon im Regal geschaut hast, kommen öfter dran; besser bewertete Filme ebenfalls. Probe: `proben/t_zufall.py`.

**Nicht gefunden? Wird gemerkt.** Die Suche durchsucht nur, was schon im Regal steht (kein YouTube-Kontingent). Findet sie nichts, merkt sich der Sender den Begriff nach zwei Sekunden Tipp-Pause oder mit Enter als **Wunsch** (Hinweis im leeren Regal). Der nächste Suchlauf sucht gezielt auf YouTube danach – Wünsche haben Vorrang vor der Regalpflege und dürfen schon nach 15 Minuten statt 2 Stunden laufen, zählen aber zum Tageslimit der Videothek-Suchen. Bis zu drei Anläufe mit je einem Tag Abstand und wechselnder Formulierung („… ganzer Film deutsch“, „… Film deutsch“, „… Spielfilm deutsch“). Aufgenommen werden nur vollständige Filme mit deutschem Ton: keine Trailer, Clips, Ausschnitte, Kurzfassungen, in Teile zerlegte Uploads („Teil 1 von 3“, „(1/2)“) und keine Originalfassungen mit Untertiteln (OmU/OV); Fortsetzungen wie „Der Pate Teil 2“ bleiben erlaubt. Danach muss die Laufzeit zu Wikidata/TMDB passen (mindestens 65 %), sonst kommt der Film nicht ins Regal. Steht ein passender Film im Regal, ist der Wunsch erledigt; nach drei erfolglosen Anläufen steht „nichts gefunden“ im Hinweis. Höchstens 30 offene Wünsche (Tabelle `videothek_wuensche`).

Woher die Namen kommen: beim Erkennen eines Films aus TMDB (Regie, die sechs ersten Darsteller samt Rollennamen) bzw. Wikidata (P57 Regie, P161 Darsteller – dort ohne Rollennamen). Schon erkannte Filme bekommen sie nach einem Neustart im Hintergrund mit der Neu-Einordnung (`genre_takt`); bis alle durch sind, findet die Suche bei älteren Filmen nur den Titel. Gespeichert in `videothek_filme.regie`, `.darsteller`, `.rollen`.

**Bewertungen:** Unten mittig auf jedem Cover stehen klein **TMDB-Note/IMDb-Note** (z. B. „6,1/5,8“ = TMDB 6,1 von 10, IMDb 5,8 von 10; fehlt eine, steht „–“). Der Tooltip nennt beide mit Zahl der Stimmen; die Legende erklärt die Reihenfolge. Die IMDb-Noten kommen aus dem offiziellen IMDb-Datensatz `title.ratings.tsv.gz` (frei für private, nicht-kommerzielle Nutzung): Der Sender lädt ihn höchstens einmal am Tag (~7 MB, im Datenordner als `imdb_ratings.tsv.gz`) und ordnet die Noten stündlich über die IMDb-Nummer zu, die TMDB bzw. Wikidata (P345) liefern – keine Einzelabfragen bei IMDb. TMDB-Note und Stimmen kommen mit der Abfrage, die ohnehin Regie und Darsteller holt. Beim Sortieren nach Bewertung zählt die IMDb-Note (sonst TMDB), gewichtet nach Stimmen: Ein Film mit 9,0 aus 12 Stimmen steht nicht vor einem mit 8,4 aus 950.000. Nach einem Neustart werden die Werte für alle schon erkannten Filme im Hintergrund nachgetragen.

**Deutsche Plakate zuerst:** Für das Cover gilt: deutsches TMDB-Plakat → Plakat aus der deutschen Wikipedia (nur wenn das Bild Hochformat hat, sonst ist es meist nur Schriftzug oder Szenenbild) → TMDB-Plakat ohne Sprachangabe → englisches → Hauptplakat → englische Wikipedia. Viele kleinere Produktionen haben bei TMDB schlicht kein deutsches Plakat – dann bleibt das englische. Die Sprache des Covers wird gemerkt (`cover_sprache`); Filme ohne deutsches Plakat werden einmal im Monat erneut geprüft (6 pro Minute), ein vorhandenes Cover wird nur durch ein deutsches ersetzt. Die Bestandszeile zeigt, wie viele Covers deutsch sind.

## Genre-Einordnung im Regal

**Nach Genre filtern:** Ein Klick auf eine Farbe in der Legende unten im ersten Regal zeigt nur noch Regale mit Filmen dieses Genres (Sortierung bleibt). Nochmal klicken oder ALLE zeigt wieder alles. Unter den Farben steht der Bestand: wie viele Filme in der Videothek stehen und wie viele davon ein echtes Cover (Kinoplakat von TMDB/Wikipedia) haben – bei aktivem Filter zusätzlich die Zahl im gewählten Genre.

Das Genre eines Films kommt aus der Quelle, bei der er erkannt wurde – bevorzugt TMDB (deutsche Genre-Namen, Hauptgenre zuerst), sonst Wikidata. Aus der Liste wird ein Hauptgenre gewählt: Ein prägendes Genre (Animation, Western, Horror, Science-Fiction, Krieg, Heimatfilm, Musik) gewinnt, sonst das zuerst genannte; Drama nur, wenn sonst nichts dabei ist („Familiendrama“ zählt als Drama, nicht als Familienfilm; „Mystery“ als Thriller). Ohne Genre in der Quelle wird nur noch aus dem YouTube-Titel geraten, nicht mehr aus der Beschreibung. Die Etiketten der Quelle stehen in `videothek_filme.genre_quelle`; ältere Einordnungen werden nach einem Neustart im Hintergrund nach dieser Regel erneuert (`genre_takt`, etwa ein Film pro Sekunde).

## VHS-Bandstörungen (Taste VIDEO)

Ist die Taste **VIDEO** an, laufen Videothek-Filme und Trailer wie von einer alten Kassette: Gleich zu Beginn gibt es in den ersten etwa 10 Sekunden mehrere kurze Störungen (die Spurlage „findet sich“), danach nur noch hin und wieder, alle 40–150 Sekunden, für bis zu einer Sekunde. Zu sehen ist ein Spurlage-Streifen am unteren (seltener oberen) Bildrand, der nicht durchs Bild wandert. Darin reißen die Bildzeilen seitlich aus (SVG-Verschiebungsfilter `#vhs-riss` auf dem Player). Dazu kommen kurze helle oder dunkle Aussetzer-Striche, unruhige Zeilen der Kopfumschaltung ganz unten, leichtes Zittern und mal verrutschte Farben. Am Anfang sitzt der Streifen etwas weiter innen und rutscht an den Rand. Der FSK-Vorspann bleibt ungestört, normale Sendungen ebenso. Das Bild wird nie ausgeblendet; die Störung liegt als Ebene darüber bzw. verschiebt das Bild nur.

## Taste SPEICHERN

Die Taste **SPEICHERN** am Gerät merkt sich die laufende Sendung: YouTube-Link, Titel, Kanal und die Stelle, an der gespeichert wurde (Tabelle `gespeichert`, Modul `tv/gespeichert.py`). Die Leuchtdiode brennt, solange die laufende Sendung gespeichert ist. Unter dem Gerät listet der Bereich **Gespeichert** alle Einträge: ▶ von vorn, ▶ ab der gespeicherten Stelle, Link „auf YouTube öffnen“ und ✕ zum Löschen. Abspielen unterbricht die laufende Sendung (fortsetzbar), danach plant der Sender weiter. Probe: `proben/t_gespeichert.py`.

**Kassettenstapel (Tasten SPEICHERN und LADEN).** In der Fernseher-Ansicht hängt rechts am Gerät ein Bild mit gestapelten VHS-Kassetten (`static/kassetten.jpg`, 3 Stapel × 12 Etiketten je Bild). Nach SPEICHERN rutscht das Gerät nach links, der Titel wird in Handschrift (Schrift „Caveat“) auf die erste freie Kassette geschrieben, danach rutscht das Gerät zurück. Jeder Eintrag hat ein festes Fach: Gelöschte Kassetten werden wieder frei, die anderen bleiben liegen. **LADEN** (Taste `l`) öffnet den Stapel: Kassette anklicken → ▶ LADEN (von vorn), ▶ AB m:ss oder ✕ LÖSCHEN (mit Rückfrage). Mit ▶ bzw. Pfeil rechts geht es zu weiteren Stapeln, mit 📺/◀ oder Esc zurück zum Fernseher. Ab dem zweiten Regal bzw. Stapel gibt es neben „Zurück“ (◀/▶) immer auch 📺 direkt zum Fernseher.

## Sicherungen und nur ein Sender gleichzeitig

- Beim Start und danach stündlich (sofern sich etwas geändert hat) legt der Server eine Kopie der
  Datenbank unter `%LOCALAPPDATA%\PersonalTV\sicherungen\` an. Es bleiben die letzten 24 Sicherungen
  und zusätzlich je Tag die letzte für 30 Tage.
- Vor dem Sichern wird die Datenbank geprüft, danach die Sicherung selbst. Eine beschädigte Datenbank
  wird nicht gesichert, damit sie keine gute Sicherung verdrängt.
- Ist Port 8765 schon belegt, bricht ein zweiter Start sofort ab, bevor er die Datenbank öffnet.
  Früher konnten unter Windows zwei Server gleichzeitig laufen und in dieselbe Datenbank schreiben.
- Wiederherstellen: Server beenden, die gewünschte `tv-….db` als `tv.db` in den Datenordner kopieren
  (vorhandene `tv.db-wal`/`tv.db-shm` vorher entfernen), Server starten.

## Vorlieben aus dem eingefügten Verlauf

Unter „Mein YouTube-Verlauf“ kann man die Verlaufsseite von youtube.com einfach kopieren und einfügen
(oder eine Takeout-Datei wählen). Daraus entsteht das Vorlieben-Programm:

- **Themen:** `themenkatalog.json` enthält Themen wie True Crime, Comedy, Podcasts, Musik-Talente,
  YouTuber-Szene, Videospiele, Recht & Justiz, US-Politik. Passen genug Videos aus dem Verlauf dazu
  (mindestens 3 und 2 %), wird das Thema als Interesse angelegt. Die vier Senderthemen gibt es immer;
  der Verlauf hebt ihr Startgewicht an. Englische Stichwörter werden bei vorhandenen Interessen ergänzt.
- **Gewichte:** Der Verlauf schiebt ein Thema sättigend (höchstens +3 gelernt), damit die Rangfolge
  erhalten bleibt – oft Gesehenes liegt vorn, Gelegentliches in der Mitte.
- **Kanäle:** Bekannte Kanäle werden zugeordnet; ab 3 gesehenen Videos kommen sie in den Pool.
  Mehrfach gesehene unbekannte Kanäle sucht der Sender im Hintergrund (Kanalsuche, sparsam).
- Bestehende Interessen werden nie gelöscht oder abgeschwächt; erneutes Einfügen zählt nichts doppelt.

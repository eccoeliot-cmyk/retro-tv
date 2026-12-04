# Persönlicher Fernsehsender – Konzept

Stand: 2026-12-02

## Leitidee

**Ein autonomer, persönlicher Fernsehsender mit menschlicher Fernbedienung.**

Die App gestaltet das Programm, beschafft Inhalte aus dem öffentlichen YouTube-Angebot, entscheidet über die Reihenfolge und lernt aus dem Sehverhalten. Der Nutzer kann jederzeit eingreifen, muss das Programm aber nie selbst gestalten.

Maßstab: Die App soll nicht nur wissen, welche Videos du magst, sondern **welches Fernsehen du gerne einschaltest**.

## Leitplanken

- **Quellen:** das gesamte öffentliche YouTube-Angebot, nicht nur Abos.
- **Längen:** kurze Beiträge, Reportagen und lange Dokumentationen werden gemischt.
- **Livestreams:** nur bei wichtigen Ereignissen bzw. außergewöhnlichem Nachrichtenwert.
- **Wiedergabe:** ausschließlich über den offiziellen YouTube-Player (IFrame). Keine Werbeumgehung.
- **Lokal:** eine Person, alle Daten auf dem eigenen Rechner.
- **Entscheidungen deterministisch:** Das Sprachmodell (Qwen 9B) analysiert und übersetzt, es wählt nicht aus.

## Architektur

```
QUELLENBESCHAFFUNG ──► ARCHIV (videos, channels) ──► INHALTSANALYSE
                                  │
          INTERESSENMODELL ───────┼──► PROGRAMMREDAKTION ──► Programmplan ──► FERNSEHBETRIEB
                 ▲                                                               │
                 └───────────────── EREIGNISPROTOKOLL (Lernkreislauf) ◄──────────┘
```

Die Bausteine sind voneinander unabhängig:
- Die Beschaffung kennt tausende Videos, von denen nur wenige ins Programm gelangen.
- Der Player speichert nur Rohereignisse. Gedeutet werden sie erst im Interessenmodell.
- Das Profil lässt sich jederzeit aus dem Ereignisprotokoll neu berechnen, auch rückwirkend mit verbesserter Logik.

## 1. Quellenbeschaffung

**Kernprinzip: Suchen dienen vor allem dazu, Kanäle zu entdecken.** Das Programm speist sich überwiegend aus einem wachsenden Kanalpool.

Kontingent der YouTube Data API: 10.000 Einheiten pro Tag.

| Vorgang | Kosten |
|---|---|
| `search.list` | 100 (≈ 100 Suchen pro Tag) |
| `videos.list` (bis 50 IDs) | 1 |
| Kanal-RSS-Feed (neue Uploads) | 0 |

Suchwege mit festem Tagesbudget (Startwerte):

| Suchweg | Anteil |
|---|---|
| Interessensuche | 30 % |
| Umfeldsuche (verwandte Themen) | 25 % |
| Kanalsuche (neue Kanäle) | 20 % |
| Ereignissuche (inkl. Livestreams) | 15 % |
| Themensuche | 10 % |

**Video-Status:** neu entdeckt → Metadaten erfasst → analysiert → programmgeeignet → ausgestrahlt; außerdem zurückgestellt und ausgeschlossen.

**Kanal-Status:** entdeckt → auf Probe → im Pool → zurückgestellt bzw. ausgeschlossen. Ein Kanal steigt auf, wenn seine Videos gut ankommen.

**Verfügbarkeitsprüfung** ca. 10 Minuten vor der Ausstrahlung: Ist das Video noch vorhanden, einbettbar und nicht regional gesperrt?

## 2. Inhaltsanalyse

Eingaben: Titel, Beschreibung (inkl. Kapitelmarken), Tags, Kategorie, Länge, Datum, Kanalprofil, einige Top-Kommentare.

Qwen erzeugt daraus einen strukturierten Datensatz: Hauptthema, Unterthemen, Format, Tiefe, Aktualitätscharakter, Perspektive, Anschlussinteressen.

- Einschätzungen werden **getrennt von überprüfbaren Metadaten** gespeichert, jeweils mit Konfidenz und Modellversion.
- Wenig Information führt zu einer niedrigeren Bewertung, nicht zum Ausschluss.

> **Offene Entscheidung:** Sollen zusätzlich Transkripte bzw. eine Audioanalyse (yt-dlp + faster-whisper) verwendet werden? Die offizielle API liefert keine Untertitel fremder Videos. Das Herunterladen widerspricht den YouTube-Nutzungsbedingungen und dem Grundsatz „keine fremden Videos herunterladen“. Vorläufig gilt: **nur offizielle Schnittstelle.**

## 3. Interessenmodell

Drei Ebenen:
1. **Themen** (konkret): Ukrainekrieg, Römisches Reich
2. **Leitfragen** (abstrakt): „Wie organisieren Staaten Macht?“
3. **Machart:** Langdoku, Analyse, Reportage, Interview, Erzählstil

Dazu kommen:
- **Veränderliche Gewichtungen:** Ältere Ereignisse zählen weniger (Zerfall).
- **Sättigung pro Thema:** Sie steigt beim Schauen und klingt wieder ab.
- **Kanaleigenschaften**, einmal pro Kanal festgelegt: öffentlich-rechtlich, Verlag, unabhängiger Journalismus, Kommentar, Erklärformat …

### Deutung des Sehverhaltens

| Verhalten | Deutung |
|---|---|
| Bis zum Ende geschaut | positiv |
| Abbruch in den ersten Sekunden | Einstieg/Machart unattraktiv |
| Abbruch (relativ zur Länge bewerten) | spät: eher „genug gesehen“, früh: negativ |
| Übersprungen | aktuell kein Interesse (kurzfristig) |
| Erneut angesehen | starkes Interesse |
| Senderwechsel | Programmwechselwunsch |
| Vorgemerkt | später interessant |

Was nach einem Abbruch passiert (weiterschauen, umschalten, ausschalten), fließt mit in die Deutung ein.

### Feedback (zweistufig)

1. Immer sichtbar: 👍 · 👎 · ⏭
2. Nach 👎 optional: Thema · Kanal · zu oberflächlich · zu lang · schon bekannt

## 4. Empfehlungsengine – zwei getrennte Bewertungen

**Videowert** (programmunabhängig, im Archiv vorberechnet):
- Übereinstimmung mit dem Profil
- Erwartete Qualität (Kanalruf, eigene Abbruchquoten, Engagement)
- Aktualität, gewichtet nach Format (Nachrichten hoch, Doku kaum)
- Verlässlichkeit der Analyse

**Platzwert** (zur Planungszeit, kontextabhängig):
- Übergang zum vorherigen Beitrag: verwandt, aber verschoben (Zeit, Disziplin, Maßstab)
- Tagessättigung des Themas
- Länge passt zum Sendeplatz
- Bedarf an Entdeckungen (Zielquote ca. 20 %)

Ausschlüsse: mehrfach ausgestrahlt, vollständig gesehen, explizit unerwünscht, unpassendes Format.

Auswahl: Für jeden Sendeplatz werden die besten Kandidaten nach Videowert ermittelt. Davon gewinnt der mit dem besten Platzwert.

## 5. Programmredaktion

**Rollierender Plan:**
- Jetzt + Danach: fest
- Die nächsten ~2 Stunden: konkrete Videos, noch änderbar
- Rest des Tages: nur Sendeplätze („20:15 – Hauptsendung“)

**Formate:** Nachrichtenblock, Hauptsendung, Kurzbeitrag (Themenwechsel), Themenabend, Überraschungsbeitrag, Wiederholung.

**Roter Faden:** 3–4 verbundene Beiträge, danach ein bewusster Themenwechsel.

**Entdeckungen** werden angekündigt und begründet („Weil du … schaust: …“).

**Eilmeldungen:** Mehrere voneinander unabhängige Nachrichtenkanäle aus dem Pool veröffentlichen innerhalb weniger Stunden zum selben Thema. Dann wird umgeplant, gegebenenfalls mit Livestream.

## 6. Eingriffe – drei Ebenen mit Geltungsdauer

| Ebene | Beispiel | Wirkt auf | Gültig bis |
|---|---|---|---|
| A Soforteingriff | überspringen, umschalten | laufende Sendung | Ende der Sendung |
| B Programmänderung | „Heute keine Politik mehr“ | noch nicht gestartete Sendungen | Sendeschluss (z. B. 4 Uhr) oder angegebene Dauer |
| C Interessenänderung | „Ich interessiere mich zunehmend für Raumfahrt“ | Langzeitprofil | dauerhaft (unterliegt dem Zerfall) |

- Implizite Signale wirken nur auf A und B. Ins Langzeitprofil (C) wandern sie langsam und nur über Wiederholung.
- Aktive B-Anweisungen sind in der Regie sichtbar und lassen sich einzeln aufheben.
- Häufige Wünsche gibt es als Knöpfe. Freitext übersetzt Qwen in strukturierte Parameter.

## 7. Datenbestand (SQLite)

| Tabelle | Inhalt |
|---|---|
| `videos` | entdeckte Videos, überprüfbare Metadaten, Status |
| `channels` | Kanäle, Status, Kanaleigenschaften |
| `video_analysis` | Qwen-Einschätzungen mit Konfidenz und Modellversion |
| `events` | **append-only** Ereignisprotokoll: Wiedergabe, Abbruch, Feedback, Eingriffe |
| `interests` | abgeleitetes Profil (aus `events` neu berechenbar) |
| `directives` | aktive Regieanweisungen (Ebene B) mit Ablaufzeit |
| `program_schedule` | geplante Sendungen; zugleich die «Sendungen» der Sendeverwaltung (Verweis über `sendung_id`) |
| `sendearchiv` | **nur anhängen**: was wann ausgestrahlt wurde, auch Verpasstes, mit gesehen ja/teilweise/nein (ersetzt `broadcast_history`, das als Sicht bleibt) |
| `sehfortschritt`, `programmzeit`, `sendepausen`, `nachholpool` | Sendeverwaltung: Sehverzeichnis, Zeitversatz, Pausen, verpasste Sendungen |
| `sendungsereignisse`, `redaktionsentscheidungen` | **unveränderlich**: Zustandswechsel und Entscheidungen mit Begründung und Regelversion |
| `topic_relations` | thematische Verbindungen |
| `exclusions` | unerwünschte Inhalte und Kanäle |
| `search_runs` | durchgeführte Suchen, Suchweg, Kontingentverbrauch |

`program_schedule` ≠ `sendearchiv`: Geplantes kann ausfallen oder übersprungen werden. Details: `PLAN_SENDEVERWALTUNG.md`.

## 8. Oberfläche

- Gestaltet wie ein moderner Fernseher, nicht wie ein Verwaltungsprogramm.
- Der Player nimmt den größten Platz ein. Die Programmübersicht wird seitlich eingeblendet.
- Vier Bereiche: **Sender · Programm · Regie · Interessen**
- Ein **„Einschalten“-Knopf** beim Start. Browser erlauben Autoplay mit Ton erst nach einer Nutzeraktion, und die Metapher passt.
- YouTube-Vorgaben: Der Player darf nicht überdeckt werden und muss eine Mindestgröße haben. Sendungsinfos gehören deshalb neben oder unter den Player.

## 9. Sender

- **Start: ein persönlicher Hauptsender** (Variante A).
- **Später: mehrere Sender** (Variante B) als Programmprofile über dieselbe Engine, dasselbe Archiv und dasselbe Interessenmodell. Jedes Profil legt Aktualität, typische Länge, Formatmix und die Nähe zum Interessenprofil fest.

## 10. Entwicklungsreihenfolge

Grundsatz: **früh ein dünner Durchstich durch alle Ebenen**. Ohne Player entstehen keine Sehdaten, und ohne Sehdaten kann das Profil nicht lernen.

| Stufe | Ergebnis |
|---|---|
| 0 | Machbarkeit prüfen: API-Schlüssel, Kontingent, Einbettung, Player-Ereignisse |
| 1 | Durchstich: Startinteressen, kleiner Kanalpool, einfache Bewertung, ein Sender, Player, Ereignisprotokoll |
| 2 | Quellenbeschaffung mit Suchbudget, Kanal-Lebenszyklus, Verfügbarkeitsprüfung |
| 3 | Interessenmodell (Zerfall, Sättigung, Machart), Video- und Platzwert, rollierende Planung mit Sendeschema, Themenabend, Fortsetzung, Verlaufsimport – **umgesetzt** |
| 4 | Qwen: Inhaltsanalyse, Freitext-Regie, Ansagen – **umgesetzt**, mit Regel-Rückfall ohne Modell |
| 4b | Sendeverwaltung: persönliche Programmzeit, Sendepausen, Sendearchiv, Nachholredaktion, Rückkehrfolge (`PLAN_SENDEVERWALTUNG.md`, Schritte 1–8) – **umgesetzt**; Schritt 9 (Qwen-Hinweise) später |
| 5 | Mehrere Sender (**umgesetzt**: Haupt, Doku, Aktuell, Entdeckung; Profile in `sender.json`), Leitfragen-Ebene, Eilmeldungen und Livestreams (**umgesetzt**: `tv/eilmeldung.py`, regelbasiert), Bauchbinde (**umgesetzt**), Seite „Was ich über dich zu wissen glaube“ (**umgesetzt**: `tv/selbstbild.py`, regelbasiert mit Belegen) |

## Offene Punkte

- Transkripte/Audioanalyse: ja oder nein (siehe Abschnitt 2)
- Kaltstart: Startinteressen eingeben und/oder Google-Takeout-Verlauf importieren
- Sprachen: nur Deutsch oder auch Englisch
- Technische Basis: Browser-Frontend + lokaler Server (API-Schlüssel, SQLite, Anbindung an Qwen)

"""„Was ich über dich zu wissen glaube“ (Stufe 5): das Interessenmodell in Worten, mit Belegen.

Alles wird aus denselben Daten abgeleitet, nach denen der Sender plant (profile.compute mit Spur):
Ereignisprotokoll, eingefügter YouTube-Verlauf, Interessen-Einstellungen, Kanäle, Sehverzeichnis.
Nichts davon ist eine eigene Wahrheit – die Seite erklärt nur, was die Planung ohnehin verwendet.
Kein Sprachmodell: Sätze und Belege entstehen regelbasiert, damit sie nachprüfbar bleiben.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime

from . import db
from .catalog import load_interests
from .profile import View, compute

FORMAT_NAMEN = {"nachricht": "Nachrichten", "kurzbeitrag": "Kurzbeiträge", "reportage": "Reportagen", "doku": "Dokus"}
GRUND_NAMEN = {"thema": "Thema", "kanal": "Kanal", "zu_lang": "zu lang", "oberflaechlich": "zu oberflächlich",
               "bekannt": "schon bekannt"}


def deutung(v: View, erneut: bool = False) -> str:
    """Wie ein Sehvorgang gelesen wurde – in den Worten der Oberfläche."""
    teile = []
    for fb in v.feedback:
        if fb.get("value") == "up":
            teile.append("👍")
        elif fb.get("value") == "down":
            g = GRUND_NAMEN.get(fb.get("reason") or "")
            teile.append(f"👎 {g}" if g else "👎")
    ratio = v.max_pos / v.duration if v.duration else 0.0
    if v.vorschau and not v.max_pos and not v.ended:
        teile.append("in der Vorschau gestrichen")
    elif v.enough:
        teile.append("„Genug davon“")
    elif v.ended or ratio >= 0.85:
        teile.append("zu Ende geschaut")
    elif v.umgeschaltet and not (v.skipped or v.aborted):
        teile.append(f"nach {max(1, round(v.max_pos / 60))} Min. umgeschaltet" if v.max_pos >= 60 else "beim Umschalten verlassen")
    elif v.skipped or v.aborted:
        wort = "übersprungen" if v.skipped else "abgebrochen"
        teile.append(f"nach {int(v.max_pos)} s {wort}" if v.max_pos < 60
                     else f"zu {round(ratio * 100)} % gesehen, dann {wort}")
    elif ratio >= 0.5:
        teile.append(f"zu {round(ratio * 100)} % gesehen")
    elif v.max_pos > 0:
        teile.append(f"{max(1, round(v.max_pos / 60))} Min. angesehen")
    else:
        teile.append("kurz angespielt")
    if erneut:
        teile.append("erneut angesehen")
    return " · ".join(teile)


def _sicherheit(belege: int) -> str:
    return "sicher" if belege >= 8 else "vermutlich" if belege >= 3 else "Vermutung" if belege else "weiß ich nicht"


def _aufzaehlen(namen: list[str]) -> str:
    return namen[0] if len(namen) == 1 else ", ".join(namen[:-1]) + " und " + namen[-1]


def _lokal(ts: str | None) -> datetime | None:
    dt = db.parse_ts(ts)
    return dt.astimezone() if dt else None


def gewohnheiten() -> dict:
    """Wann und wie du schaust – aus Einschalt-Ereignissen und Sehverzeichnis."""
    stunden = Counter()
    tage = set()
    for r in db.rows("SELECT ts FROM events WHERE type='power_on'"):
        dt = _lokal(r["ts"])
        if dt:
            stunden[dt.hour] += 1
            tage.add(dt.date())
    zeitraum = None
    if stunden:
        # kleinstes Stundenfenster, das mindestens zwei Drittel der Einschaltvorgänge enthält
        gesamt = sum(stunden.values())
        best = None
        for breite in range(1, 25):
            for start in range(24):
                n = sum(stunden[(start + i) % 24] for i in range(breite))
                if n * 3 >= gesamt * 2 and (best is None or n > best[2]):
                    best = (start, breite, n)
            if best:
                break
        start, breite, _ = best
        zeitraum = f"{start}:00 Uhr" if breite == 1 else f"{start} und {(start + breite) % 24} Uhr"
    try:
        seh = {r["zustand"]: r["n"] for r in db.rows(
            "SELECT zustand, COUNT(*) AS n FROM sehfortschritt GROUP BY zustand")}
        min_gesamt = db.one("SELECT COALESCE(SUM(gesehen_s),0) AS s FROM sehfortschritt")["s"] / 60
    except Exception:
        seh, min_gesamt = {}, 0.0
    angefangen = sum(seh.values())
    return {"einschalten": sum(stunden.values()), "tage": len(tage), "zeitraum": zeitraum,
            "videos": angefangen, "zu_ende": seh.get("abgeschlossen", 0), "minuten": round(min_gesamt)}


def bericht() -> dict:
    spur: list[dict] = []
    p = compute(spur=spur)
    interessen = load_interests(active_only=False)
    videos = {r["video_id"]: r for r in db.rows("SELECT video_id, title, channel_title FROM videos")}
    kanal_namen = {r["channel_id"]: (r["title"], r["status"]) for r in db.rows("SELECT channel_id, title, status FROM channels")}

    # --- Interessen mit Belegen
    je_thema: dict[str, list[dict]] = {it.id: [] for it in interessen}
    verlauf: dict[str, list[float]] = {it.id: [] for it in interessen}
    for b in spur:
        for t in b["topics"]:
            if t not in je_thema:
                continue
            if b["quelle"] == "verlauf":
                verlauf[t].append(b["thema"])
            elif abs(b["thema"]) >= 0.01:
                v = videos.get(b["video_id"], {})
                je_thema[t].append({"video_id": b["video_id"], "title": v.get("title") or b["video_id"],
                                    "deutung": deutung(b["view"], b["erneut"]), "wirkung": round(b["thema"], 3),
                                    "ts": b["ts"]})
    liste = []
    for it in interessen:
        belege = sorted(je_thema[it.id], key=lambda x: -abs(x["wirkung"]))
        n = len(belege) + (1 if verlauf[it.id] else 0)
        faktor = p.weights.get(it.id, 0) / it.base_weight if it.base_weight and it.active else 1.0
        liste.append({
            "id": it.id, "label": it.label, "aktiv": it.active, "aktuell": it.current,
            "grundgewicht": round(it.base_weight, 2), "gewicht": round(p.weights.get(it.id, 0), 2),
            "gelernt_faktor": round(faktor, 2),
            "richtung": "mehr" if faktor >= 1.1 else "weniger" if faktor <= 0.9 else "gleich",
            "sicherheit": _sicherheit(n),
            "belege": belege[:5], "belege_gesamt": len(belege),
            "verlauf": {"videos": len(verlauf[it.id]), "wirkung": round(sum(verlauf[it.id]), 3)} if verlauf[it.id] else None,
            "saettigung": round(p.saturation.get(it.id, 0.0), 2),
        })
    liste.sort(key=lambda x: (not x["aktiv"], -x["gewicht"]))
    aktive = [x for x in liste if x["aktiv"]]

    # --- Kanäle
    def kanal(cid, score):
        name, status = kanal_namen.get(cid, (None, None))
        if not name:
            name = next((v["channel_title"] for b in spur if b.get("channel_id") == cid
                         for v in [videos.get(b["video_id"], {})] if v.get("channel_title")), cid)
        return {"channel_id": cid, "name": name, "status": status, "score": round(score, 2)}
    kanaele = sorted(p.channel_score.items(), key=lambda kv: -kv[1])
    gemocht = [kanal(c, s) for c, s in kanaele if s >= 0.2][:6]
    gemieden = [kanal(c, s) for c, s in reversed(kanaele) if s <= -0.2][:6]

    # --- Machart
    machart = [{"id": f, "label": n, "score": round(p.format_score.get(f, 0.0), 2),
                "belege": sum(1 for b in spur if b["quelle"] == "sender" and b["format"] == f)}
               for f, n in FORMAT_NAMEN.items()]

    # --- Sättigung
    gesaettigt = [{"id": x["id"], "label": x["label"], "wert": x["saettigung"]}
                  for x in liste if x["saettigung"] >= 0.5]

    gw = gewohnheiten()
    sender_belege = sum(1 for b in spur if b["quelle"] == "sender")
    verlauf_titel = sum(1 for b in spur if b["quelle"] == "verlauf")

    # --- Sätze
    saetze = []
    oben = [x for x in aktive[:3] if x["gewicht"] > 0]
    if oben:
        namen = _aufzaehlen([x["label"] for x in oben])
        saetze.append(f"Am meisten interessiert dich wohl {namen}." if any(x["belege_gesamt"] or x["verlauf"] for x in oben)
                      else f"Nach deinen Angaben interessiert dich am meisten {namen} – bestätigt ist das noch nicht.")
    mehr = [x["label"] for x in aktive if x["richtung"] == "mehr" and x["belege_gesamt"]]
    weniger = [x["label"] for x in aktive if x["richtung"] == "weniger" and x["belege_gesamt"]]
    if mehr:
        saetze.append(f"Mehr als du anfangs angegeben hast, scheinst du dich für {_aufzaehlen(mehr[:3])} zu interessieren.")
    if weniger:
        saetze.append(f"{_aufzaehlen(weniger[:3])} {'reizt' if len(weniger[:3]) == 1 else 'reizen'} dich "
                      "offenbar weniger, als du anfangs angegeben hast.")
    selbst = [x["label"] for x in sorted(aktive, key=lambda x: x["grundgewicht"])
              if x["grundgewicht"] < 0.95 and not x["belege_gesamt"]]
    if selbst:
        saetze.append(f"{_aufzaehlen(selbst[:3])} hast du selbst heruntergestuft.")
    if gesaettigt:
        saetze.append(f"Von {_aufzaehlen([g['label'] for g in gesaettigt[:3]])} hattest du zuletzt genug.")
    plus = [m["label"] for m in machart if m["score"] > 0.1]
    minus = [m["label"] for m in machart if m["score"] < -0.1]
    if plus:
        saetze.append(f"{_aufzaehlen(plus)} kommen bei dir gut an.")
    if minus:
        saetze.append(f"{_aufzaehlen(minus)} brichst du eher ab.")
    if p.too_long >= 0.5:
        saetze.append("Lange Beiträge sind dir öfter zu lang – ich plane eher kürzer.")
    if gemocht:
        saetze.append(f"Gern siehst du {_aufzaehlen([k['name'] for k in gemocht[:3]])}.")
    if gw["zeitraum"] and gw["einschalten"] >= 3:
        saetze.append(f"Meist schaltest du zwischen {gw['zeitraum']} ein." if " und " in gw["zeitraum"]
                      else f"Meist schaltest du um {gw['zeitraum']} ein.")
    if sender_belege < 10:
        saetze.append(f"Viel weiß ich noch nicht: Bisher stützt sich alles auf {sender_belege} "
                      f"{'Sehvorgang' if sender_belege == 1 else 'Sehvorgänge'} im Sender"
                      + (f" und {verlauf_titel} Titel aus deinem YouTube-Verlauf." if verlauf_titel else "."))

    return {"saetze": saetze, "interessen": liste, "gemocht": gemocht, "gemieden": gemieden,
            "machart": machart, "zu_lang": round(p.too_long, 2), "gesaettigt": gesaettigt,
            "gewohnheiten": gw, "grundlage": {"sehvorgaenge": sender_belege, "verlauf_titel": verlauf_titel},
            "erklaerung": "Gewicht = Grundgewicht (von dir einstellbar) × Gelerntes. Ältere Ereignisse zählen "
                          "weniger (Halbwertszeit 14 Tage, Verlauf 45 Tage)."}

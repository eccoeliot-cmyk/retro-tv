"""Themenkatalog: aus einem eingefügten Verlauf Interessen ableiten (themenkatalog.json).

- Senderthemen (sender: true) gibt es immer – sonst blieben True Crime, Comedy, Podcast und
  Musik-Talente leer. Sie starten mit geringem Gewicht, bis der Verlauf sie bestätigt.
- Weitere Themen werden angelegt, sobald genug Videos im Verlauf dazu passen.
- Ergänzungen: zusätzliche (meist englische) Stichwörter für vorhandene Interessen.
Bestehende Interessen werden nie gelöscht und nie abgeschwächt.
"""

from __future__ import annotations

import json

from . import db
from .catalog import _keyword_pattern
from .config import ROOT

KATALOG = ROOT / "themenkatalog.json"


def laden() -> dict:
    if not KATALOG.exists():
        return {"themen": [], "ergaenzungen": {}}
    return json.loads(KATALOG.read_text(encoding="utf-8-sig"))


def _einfuegen(conn, t: dict, gewicht: float) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO interests (id, label, keywords, queries, related, base_weight, current, active, created_at) "
        "VALUES (?,?,?,?,?,?,0,1,?)",
        (t["id"], t["label"], json.dumps(t["keywords"], ensure_ascii=False), json.dumps(t.get("queries", []), ensure_ascii=False),
         json.dumps(t.get("related", []), ensure_ascii=False), gewicht, db.now_iso()))


def init(conn) -> None:
    """Senderthemen anlegen, falls sie fehlen (beim Start)."""
    k = laden()
    for t in k["themen"]:
        if t.get("sender"):
            _einfuegen(conn, t, k.get("gewicht_sender", 0.5))


def _treffer(titel: list[tuple[str, int]], keywords: list[str]) -> int:
    muster = [_keyword_pattern(w) for w in keywords if w.strip()]
    return sum(n for t, n in titel if any(m.search(t) for m in muster))


def aus_verlauf() -> dict:
    """Wertet den eingefügten Verlauf aus und legt passende Themen an. Liefert, was sich geändert hat."""
    k = laden()
    titel = [((r["title"] or "").lower(), min(2, r["times"] or 1)) for r in db.rows("SELECT title, times FROM watch_history")]
    gesamt = sum(n for _, n in titel)
    if not gesamt:
        return {"neu": [], "bestaetigt": [], "ergaenzt": []}
    schwelle = max(k.get("min_treffer", 3), k.get("min_anteil", 0.02) * gesamt)
    vorhanden = {r["id"]: r for r in db.rows("SELECT id, label, keywords, base_weight FROM interests")}
    neu, bestaetigt, ergaenzt = [], [], []
    with db.tx() as conn:
        for t in k["themen"]:
            n = _treffer(titel, t["keywords"])
            if n < schwelle:
                continue
            alt = vorhanden.get(t["id"])
            if alt is None:
                _einfuegen(conn, t, k.get("gewicht_verlauf", 1.0))
                neu.append({"id": t["id"], "label": t["label"], "treffer": n})
            else:
                # Senderthema mit Startgewicht: der Verlauf bestätigt es → normales Gewicht
                if t.get("sender") and alt["base_weight"] < k.get("gewicht_verlauf", 1.0) \
                        and abs(alt["base_weight"] - k.get("gewicht_sender", 0.5)) < 1e-9:
                    conn.execute("UPDATE interests SET base_weight=? WHERE id=?", (k.get("gewicht_verlauf", 1.0), t["id"]))
                bestaetigt.append({"id": t["id"], "label": alt["label"], "treffer": n})
        for iid, woerter in (k.get("ergaenzungen") or {}).items():
            alt = vorhanden.get(iid)
            if alt is None:
                continue
            kws = json.loads(alt["keywords"])
            fehlen = [w for w in woerter if w.lower() not in {x.lower() for x in kws}]
            if fehlen and _treffer(titel, fehlen) >= k.get("min_treffer", 3):
                conn.execute("UPDATE interests SET keywords=? WHERE id=?", (json.dumps(kws + fehlen, ensure_ascii=False), iid))
                ergaenzt.append({"id": iid, "label": alt["label"], "woerter": fehlen})
    if neu or ergaenzt:
        from .catalog import reclassify_all
        reclassify_all()
    return {"neu": neu, "bestaetigt": bestaetigt, "ergaenzt": ergaenzt}

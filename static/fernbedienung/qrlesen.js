// QR-Code im Foto finden und abtasten (ohne fremde Bibliothek). Ergebnis: Raster als Zeilen aus "0"/"1".
// Entschlüsselt wird auf dem PC (tv/qr.py: matrix_lesen) – der nimmt nur einen Freundes-Mix an.
// Vorgehen: Graustufen → örtliche Schwelle → drei Suchmuster (1:1:3:1:1) → Größe → Ausrichtungsmuster →
// perspektivische Entzerrung → je Modul die Mitte abtasten.
"use strict";

function qrSchwelle(grau, w, h) {
  // dunkel = deutlich dunkler als der Mittelwert der Umgebung (Integralbild)
  const r = Math.max(8, Math.round(Math.min(w, h) / 16));
  const I = new Float64Array((w + 1) * (h + 1));
  for (let y = 0; y < h; y++) {
    let zeile = 0;
    for (let x = 0; x < w; x++) {
      zeile += grau[y * w + x];
      I[(y + 1) * (w + 1) + x + 1] = I[y * (w + 1) + x + 1] + zeile;
    }
  }
  const bin = new Uint8Array(w * h);
  for (let y = 0; y < h; y++) {
    const y0 = Math.max(0, y - r), y1 = Math.min(h, y + r + 1);
    for (let x = 0; x < w; x++) {
      const x0 = Math.max(0, x - r), x1 = Math.min(w, x + r + 1);
      const s = I[y1 * (w + 1) + x1] - I[y0 * (w + 1) + x1] - I[y1 * (w + 1) + x0] + I[y0 * (w + 1) + x0];
      const mittel = s / ((x1 - x0) * (y1 - y0));
      bin[y * w + x] = grau[y * w + x] < mittel * 0.88 ? 1 : 0;
    }
  }
  return bin;
}

function qrVerhaeltnis(z) {          // 1:1:3:1:1 mit Toleranz
  const s = z[0] + z[1] + z[2] + z[3] + z[4];
  if (s < 7) return false;
  const m = s / 7, t = m * 0.7;
  return Math.abs(m - z[0]) < t && Math.abs(m - z[1]) < t && Math.abs(3 * m - z[2]) < 3 * t &&
    Math.abs(m - z[3]) < t && Math.abs(m - z[4]) < t;
}

// Läufe entlang einer Linie durch (cx, cy) in Richtung (dx, dy): Mitte des schwarzen Kerns und Gesamtbreite
function qrKreuz(bin, w, h, cx, cy, dx, dy) {
  const px = (t) => { const x = Math.round(cx + dx * t), y = Math.round(cy + dy * t);
    return x < 0 || y < 0 || x >= w || y >= h ? -1 : bin[y * w + x]; };
  if (px(0) !== 1) return null;
  const z = [0, 0, 0, 0, 0];
  let t = 0;
  while (px(t) === 1) { z[2]++; t--; }
  while (px(t) === 0) { z[1]++; t--; }
  while (px(t) === 1) { z[0]++; t--; }
  const anfang = t + 1;
  t = 1;
  while (px(t) === 1) { z[2]++; t++; }
  while (px(t) === 0) { z[3]++; t++; }
  while (px(t) === 1) { z[4]++; t++; }
  if (!qrVerhaeltnis(z)) return null;
  const kernVon = anfang + z[0] + z[1];
  return { mitte: kernVon + z[2] / 2 - 0.5, breite: z[0] + z[1] + z[2] + z[3] + z[4] };
}

function qrSuchmuster(bin, w, h) {
  const kand = [];
  const schritt = Math.max(1, Math.round(h / 500));
  for (let y = 0; y < h; y += schritt) {
    const laeufe = [];                                        // [Farbe, Anfang, Länge]
    let x = 0;
    while (x < w) {
      const v = bin[y * w + x];
      let e = x;
      while (e < w && bin[y * w + e] === v) e++;
      laeufe.push([v, x, e - x]);
      x = e;
    }
    for (let i = 0; i + 4 < laeufe.length; i++) {
      if (laeufe[i][0] !== 1) continue;
      const z = [laeufe[i][2], laeufe[i + 1][2], laeufe[i + 2][2], laeufe[i + 3][2], laeufe[i + 4][2]];
      if (!qrVerhaeltnis(z)) continue;
      const cx = laeufe[i + 2][1] + z[2] / 2 - 0.5;
      const sv = qrKreuz(bin, w, h, Math.round(cx), y, 0, 1);
      if (!sv) continue;
      const cy = y + sv.mitte;
      const sh = qrKreuz(bin, w, h, Math.round(cx), Math.round(cy), 1, 0);
      if (!sh) continue;
      const mx = Math.round(cx) + sh.mitte, groesse = (sh.breite + sv.breite) / 14;
      const da = kand.find((k) => Math.hypot(k.x - mx, k.y - cy) < Math.max(4, groesse * 2));
      if (da) { da.x = (da.x * da.n + mx) / (da.n + 1); da.y = (da.y * da.n + cy) / (da.n + 1);
        da.m = (da.m * da.n + groesse) / (da.n + 1); da.n++; }
      else kand.push({ x: mx, y: cy, m: groesse, n: 1 });
    }
  }
  return kand;
}

function mal(a, b) {                   // 3×3-Matrizen
  const r = [];
  for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++)
    r[i * 3 + j] = a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j];
  return r;
}
function adjunkte(a) {
  return [a[4] * a[8] - a[5] * a[7], a[2] * a[7] - a[1] * a[8], a[1] * a[5] - a[2] * a[4],
    a[5] * a[6] - a[3] * a[8], a[0] * a[8] - a[2] * a[6], a[2] * a[3] - a[0] * a[5],
    a[3] * a[7] - a[4] * a[6], a[1] * a[6] - a[0] * a[7], a[0] * a[4] - a[1] * a[3]];
}
// Einheitsquadrat (0,0),(1,0),(1,1),(0,1) → Viereck p0..p3
function quadratZuViereck(p) {
  const [x0, y0, x1, y1, x2, y2, x3, y3] = p;
  const dx3 = x0 - x1 + x2 - x3, dy3 = y0 - y1 + y2 - y3;
  if (Math.abs(dx3) < 1e-9 && Math.abs(dy3) < 1e-9) return [x1 - x0, x3 - x0, x0, y1 - y0, y3 - y0, y0, 0, 0, 1];
  const dx1 = x1 - x2, dx2 = x3 - x2, dy1 = y1 - y2, dy2 = y3 - y2, d = dx1 * dy2 - dx2 * dy1;
  const g = (dx3 * dy2 - dx2 * dy3) / d, hh = (dx1 * dy3 - dx3 * dy1) / d;
  return [x1 - x0 + g * x1, x3 - x0 + hh * x3, x0, y1 - y0 + g * y1, y3 - y0 + hh * y3, y0, g, hh, 1];
}
function abbilden(H, x, y) {
  const d = H[6] * x + H[7] * y + H[8];
  return [(H[0] * x + H[1] * y + H[2]) / d, (H[3] * x + H[4] * y + H[5]) / d];
}

function qrAbtasten(bin, w, h, n, H) {
  const zeilen = [];
  let aussen = 0;
  for (let r = 0; r < n; r++) {
    let z = "";
    for (let c = 0; c < n; c++) {
      const [x, y] = abbilden(H, c + 0.5, r + 0.5);
      const xi = Math.round(x), yi = Math.round(y);
      if (xi < 0 || yi < 0 || xi >= w || yi >= h) {          // knapp abgeschnitten: hell annehmen
        if (++aussen > n * n * 0.12) return null;
        z += "0";
      } else {                                              // Mehrheit aus 3×3 Pixeln gegen Rauschen
        let d = 0, a = 0;
        for (let oy = -1; oy <= 1; oy++) for (let ox = -1; ox <= 1; ox++) {
          const px = xi + ox, py = yi + oy;
          if (px >= 0 && py >= 0 && px < w && py < h) { a++; d += bin[py * w + px]; }
        }
        z += d * 2 > a ? "1" : "0";
      }
    }
    zeilen.push(z);
  }
  return zeilen;
}

function qrDreiecke(k) {
  const out = [];
  for (let a = 0; a < k.length; a++) for (let b = a + 1; b < k.length; b++) for (let c = b + 1; c < k.length; c++) {
    const p = [k[a], k[b], k[c]];
    const m = (p[0].m + p[1].m + p[2].m) / 3;
    if (Math.max(p[0].m, p[1].m, p[2].m) > 1.6 * Math.min(p[0].m, p[1].m, p[2].m)) continue;
    const d = (u, v) => Math.hypot(u.x - v.x, u.y - v.y);
    const s = [[d(p[1], p[2]), 0], [d(p[0], p[2]), 1], [d(p[0], p[1]), 2]].sort((x, y) => y[0] - x[0]);
    const tl = p[s[0][1]], r = p.filter((_, i) => i !== s[0][1]);
    const l1 = d(tl, r[0]), l2 = d(tl, r[1]);
    if (Math.abs(l1 - l2) > 0.25 * Math.max(l1, l2)) continue;          // etwa gleichschenklig
    const hyp = Math.hypot(l1, l2), fehler = Math.abs(s[0][0] - hyp) / hyp;
    if (fehler > 0.15) continue;                                       // etwa rechtwinklig
    let [tr, bl] = r;
    if ((tr.x - tl.x) * (bl.y - tl.y) - (tr.y - tl.y) * (bl.x - tl.x) < 0) [tr, bl] = [bl, tr];
    out.push({ tl, tr, bl, m, guete: fehler + (tl.n + tr.n + bl.n < 6 ? 0.1 : 0) });
  }
  return out.sort((x, y) => x.guete - y.guete).slice(0, 3);
}

const QR_AUSRICHTUNG = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46],
  [6, 28, 50], [6, 30, 54], [6, 32, 58], [6, 34, 62], [6, 26, 46, 66], [6, 26, 48, 70], [6, 26, 50, 74],
  [6, 30, 54, 78], [6, 30, 56, 82], [6, 28, 52, 78], [6, 32, 58, 84]];

// Anteil richtiger Module an allen festen Mustern (Taktlinien + Ausrichtungsmuster)
function qrTaktWert(z) {
  const n = z.length;
  let gut = 0, alle = 0;
  const pruefe = (r, c, soll) => { alle++; if (z[r][c] === soll) gut++; };
  for (let k = 8; k <= n - 9; k++) {
    const soll = k % 2 === 0 ? "1" : "0";
    pruefe(6, k, soll); pruefe(k, 6, soll);
  }
  const pos = QR_AUSRICHTUNG[(n - 17) / 4 - 1] || [];
  for (const r of pos) for (const c of pos) {
    if ((r < 9 && c < 9) || (r < 9 && c > n - 10) || (r > n - 10 && c < 9)) continue;
    for (let i = -2; i <= 2; i++) for (let j = -2; j <= 2; j++)
      pruefe(r + i, c + j, Math.max(Math.abs(i), Math.abs(j)) !== 1 ? "1" : "0");
  }
  return gut / alle;
}

function qrMitGroesse(bin, w, h, tl, tr, bl, n) {
  // grob (affin) über die drei Suchmuster
  const ex = [(tr.x - tl.x) / (n - 7), (tr.y - tl.y) / (n - 7)], ey = [(bl.x - tl.x) / (n - 7), (bl.y - tl.y) / (n - 7)];
  const aff = (u, v) => [tl.x + (u - 3.5) * ex[0] + (v - 3.5) * ey[0], tl.y + (u - 3.5) * ex[1] + (v - 3.5) * ey[1]];
  const modulVon = (q) => [3.5, 3.5, n - 3.5, 3.5, q[0], q[1], 3.5, n - 3.5];
  if (n === 21) {
    const H = mal(quadratZuViereck([tl.x, tl.y, tr.x, tr.y, ...aff(n - 3.5, n - 3.5), bl.x, bl.y]),
      adjunkte(quadratZuViereck(modulVon([n - 3.5, n - 3.5]))));
    const r = qrAbtasten(bin, w, h, n, H);
    return r ? [[qrTaktWert(r), r]] : [];
  }
  // Ausrichtungsmuster unten rechts: mehrere gute Stellen (5×5-Vorlage) ausprobieren
  const q = [n - 6.5, n - 6.5];
  const hFuer = (ziel) => mal(quadratZuViereck([tl.x, tl.y, tr.x, tr.y, ziel[0], ziel[1], bl.x, bl.y]),
    adjunkte(quadratZuViereck(modulVon(q))));
  // Vorlage perspektivisch (über die ganze Abbildung) prüfen; fein mit je 4 Unterpunkten pro Modul
  const MITTE = [[0, 0]], VIER = [[-0.3, -0.3], [0.3, -0.3], [-0.3, 0.3], [0.3, 0.3]];
  const hWert = (H, punkte) => {
    let t = 0;
    for (let i = -2; i <= 2; i++) for (let j = -2; j <= 2; j++) {
      const soll = Math.max(Math.abs(i), Math.abs(j)) !== 1 ? 1 : 0;
      for (const [sx, sy] of punkte) {
        const [x, y] = abbilden(H, q[0] + j + sx, q[1] + i + sy);
        const xi = Math.round(x), yi = Math.round(y);
        if (xi >= 0 && yi >= 0 && xi < w && yi < h && bin[yi * w + xi] === soll) t++;
      }
    }
    return t;
  };
  const weit = Math.min(12, Math.max(4, n / 6)), stellen = [];
  for (let du = -weit; du <= weit; du += 0.5) for (let dv = -weit; dv <= weit; dv += 0.5) {
    const t = hWert(hFuer(aff(q[0] + du, q[1] + dv)), MITTE);
    if (t >= 18) stellen.push({ wert: t - Math.hypot(du, dv) * 0.1, du, dv });
  }
  stellen.sort((a, b) => b.wert - a.wert);
  const grob = [{ du: 0, dv: 0 }];
  for (const s of stellen) {
    if (grob.length >= 7) break;
    if (grob.every((g) => Math.hypot(g.du - s.du, g.dv - s.dv) > 1.5)) grob.push(s);
  }
  const aus = [];
  for (const g of grob) {
    let beste = null;
    for (let a = -1; a <= 1; a += 0.25) for (let b = -1; b <= 1; b += 0.25) {
      const H = hFuer(aff(q[0] + g.du + a, q[1] + g.dv + b));
      const t = hWert(H, VIER);
      if (!beste || t > beste.t) beste = { t, H };
    }
    const r = qrAbtasten(bin, w, h, n, beste.H);
    if (r) aus.push([qrTaktWert(r), r]);
  }
  return aus;
}

// Raster kompakt: "<Größe>:<Hex der Bits, zeilenweise>"
function qrHex(z) {
  const bits = z.join("");
  let hex = "";
  for (let i = 0; i < bits.length; i += 4) hex += parseInt((bits.slice(i, i + 4) + "000").slice(0, 4), 2).toString(16);
  return z.length + ":" + hex;
}

// Ergebnis: Liste möglicher Raster (beste zuerst), jedes als Liste von Zeilen-Strings
function qrRaster(grau, w, h) {
  const bin = qrSchwelle(grau, w, h);
  const kand = qrSuchmuster(bin, w, h).sort((a, b) => b.n - a.n).slice(0, 8);
  const ergebnis = [], alleVersuche = [];
  for (const { tl, tr, bl, m } of qrDreiecke(kand)) {
    const abst = (Math.hypot(tr.x - tl.x, tr.y - tl.y) + Math.hypot(bl.x - tl.x, bl.y - tl.y)) / 2;
    // Schätzung über die Modulgröße der Suchmuster, dann Nachbargrößen; jede Größe wird
    // ganz abgetastet und an den Taktlinien bewertet (perspektivisch richtig).
    // waagrecht gemessene Suchmuster sind bei Drehung breiter: auf die echte Modulgröße umrechnen
    const wi = Math.atan2(tr.y - tl.y, tr.x - tl.x);
    const mk = m * Math.max(Math.abs(Math.cos(wi)), Math.abs(Math.sin(wi)));
    const n0 = 4 * Math.round((abst / mk + 7 - 17) / 4) + 17;
    for (let n = 21; n <= 97; n += 4) {
      if (abst / (n - 7) < 1.2) break;
      for (const [wert, r] of qrMitGroesse(bin, w, h, tl, tr, bl, n))
        if (wert >= 0.6) alleVersuche.push([wert - Math.abs(n - n0) * 0.005, r]);
    }
  }
  alleVersuche.sort((x, y) => y[0] - x[0]);
  const gesehen = new Set();
  for (const [, raster] of alleVersuche) {
    const hex = qrHex(raster);
    if (gesehen.has(hex)) continue;
    gesehen.add(hex);
    ergebnis.push(hex);
    if (ergebnis.length >= 16) break;
  }
  return ergebnis;
}

if (typeof module !== "undefined") module.exports = { qrRaster };

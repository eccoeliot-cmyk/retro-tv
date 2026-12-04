// Fernbedienung für „Mein Fernsehen“ – läuft im Handy-Browser (vom Sender ausgeliefert) und in der Android-App.
// Kopplung: QR-Code (Adresse + Code) oder 4-stelliger Code über die Zifferntasten; danach ein Geräte-Token.
"use strict";

const $ = (s) => document.querySelector(s);
const PORT = 8770;
const VOM_SENDER = /^https?:$/.test(location.protocol) && location.port === String(PORT);
const FB = {
  basis: VOM_SENDER ? location.origin : (localStorage.getItem("fb-basis") || ""),
  token: localStorage.getItem("fb-token") || "",
  eingabe: null,        // Kopplungsmodus: bisher getippte Ziffern
  zustand: null,
  suche: false,
};

// ------------------------------------------------------------------ Darstellung
function skalieren() {
  const w = window.innerWidth, h = window.innerHeight;
  if (document.body.classList.contains("modern")) {
    const s = Math.min(w / 360, h / 780);
    $("#modern").style.transform = `scale(${s})`;
    document.body.style.height = `${780 * s}px`;
    return;
  }
  // Bildfernbedienung: so breit wie möglich; darunter die Zusatztasten, bei wenig Platz als Fach hinter MEHR
  let s = Math.min(w / 768, h / 1376);
  const eng = h - 1376 * s < 150;
  if (eng) s = Math.min(w / 768, (h - 46) / 1376);
  document.body.classList.toggle("eng", eng);
  const breite = Math.round(768 * s), hoehe = Math.round(1376 * s);
  $("#fb").style.transform = `scale(${s})`;
  Object.assign($("#rahmen").style, { width: `${breite}px`, height: `${hoehe}px` });
  Object.assign($("#zusatz").style, { width: `${breite}px`, height: eng ? "" : `${h - hoehe}px` });
  $("#mehr").style.width = `${breite}px`;
  document.body.style.height = `${h}px`;
}
window.addEventListener("resize", skalieren);
skalieren();

function lcd(z1, z2 = "", z3 = "", an = true) {
  for (const a of document.querySelectorAll(".anzeige")) {     // Bild-Fernbedienung und moderne Ansicht
    a.querySelector(".z1").textContent = z1;
    a.querySelector(".z2").textContent = z2;
    a.querySelector(".z3").textContent = z3;
    a.classList.toggle("aus", !an);
  }
}

// Oldschool (Fernseher-Ansicht am PC an) = Bild-Fernbedienung, sonst moderne Tasten
function ansicht(oldschool) {
  if (typeof oldschool !== "boolean") return;
  localStorage.setItem("fb-oldschool", oldschool ? "1" : "0");
  document.body.classList.toggle("modern", !oldschool);
  document.body.classList.toggle("alt", oldschool);
  document.body.classList.remove("mehr");
  skalieren();
}
ansicht(localStorage.getItem("fb-oldschool") !== "0");

function ir() {
  const e = $("#ir");
  e.classList.add("an");
  clearTimeout(ir.t);
  ir.t = setTimeout(() => e.classList.remove("an"), 140);
  try { navigator.vibrate?.(15); } catch (e) { /* kein Vibrationsmotor */ }
}

function namenZeigen(sender) {
  for (const b of document.querySelectorAll("#fach .ziffer")) {
    const s = (sender || []).find((x) => x.taste === b.dataset.k);
    const k = b.querySelector("small");
    if (k && /^\d$/.test(b.dataset.k)) k.textContent = s ? s.name : "";
  }
  const sp = [142, 332, 522], unten = [320, 426, 532, 632];   // Bildkoordinaten der Zifferntasten
  const pos = {};
  "123456789".split("").forEach((z, i) => { pos[z] = [sp[i % 3], unten[Math.floor(i / 3)]]; });
  pos[0] = [sp[1], unten[3]];
  $("#namen").innerHTML = "";
  for (const s of sender || []) {
    const p = pos[s.taste];
    if (!p) continue;
    const d = document.createElement("div");
    d.className = "klein";
    d.style.cssText = `left:${p[0] - 10}px;top:${p[1]}px;width:126px`;
    d.textContent = String(s.name || "").toUpperCase();
    $("#namen").appendChild(d);
  }
}

// Tasten leuchten wie die Leuchtdioden am Gerät
function dioden(liste) {
  const an = new Set(liste || []);
  document.querySelectorAll("[data-led]").forEach((t) => t.classList.toggle("leuchtet", an.has(t.dataset.led)));
}

// Meldungen vom Fernseher (Eilmeldung, „Gleich“) laufen ein paar Sekunden als Laufschrift über das Display
const MELDUNG_MS = 14000;
function meldungZeigen(m) {
  FB.meldungTs = m.ts;
  FB.meldungBis = Date.now() + MELDUNG_MS;
  try { navigator.vibrate?.(m.art === "eil" ? [40, 80, 40] : 20); } catch (e) { /* ohne Vibration */ }
  const text = m.titel + "   +++   ";
  let i = 0;
  clearInterval(FB.lauf);
  const schritt = () => {
    if (Date.now() > FB.meldungBis || FB.eingabe !== null) {
      clearInterval(FB.lauf); FB.meldungBis = 0;
      return FB.zustand && zustandZeigen(FB.zustand);
    }
    const sicht = m.titel.length > 26 ? (text + text).slice(i % text.length, i % text.length + 26) : m.titel;
    lcd(m.marke, sicht, m.zusatz || "", true);
    i++;
  };
  schritt();
  FB.lauf = setInterval(schritt, 280);
}

function zustandZeigen(z) {
  FB.zustand = z;
  namenZeigen(z.sender);
  dioden(z.fernseher ? z.leds : []);
  ansicht(z.oldschool);
  const m = z.meldung;
  if (m && m.ts && m.ts !== FB.meldungTs && FB.eingabe === null) return meldungZeigen(m);
  if (FB.meldungBis && Date.now() < FB.meldungBis) return;     // Meldung läuft noch
  if (!z.fernseher) return lcd("KEIN SIGNAL", "Fernseher-Seite", "am PC öffnen", false);
  if (!z.an) return lcd("STANDBY", z.kanal || "", "POWER = einschalten", true);
  lcd(z.kanal || "EIN", z.titel || "", "", true);
}

// ------------------------------------------------------------------ Verbindung
async function senden(pfad, daten, wartezeit = 6000) {
  const ab = new AbortController();
  const t = setTimeout(() => ab.abort(), wartezeit);
  try {
    // text/plain: keine CORS-Vorabanfrage nötig (die App lädt ihre Seite lokal)
    const r = await fetch(FB.basis + pfad, { method: "POST", headers: { "Content-Type": "text/plain" },
      body: JSON.stringify(daten), signal: ab.signal });
    const d = await r.json().catch(() => ({}));
    if (r.status === 401) { entkoppelt(); throw new Error("nicht gekoppelt"); }
    if (!r.ok) throw new Error(d.error || `Fehler ${r.status}`);
    return d;
  } finally { clearTimeout(t); }
}

function entkoppelt() {
  FB.token = "";
  localStorage.removeItem("fb-token");
  kopplungStarten();
}

async function zustandHolen() {
  if (!FB.token || !FB.basis) return;
  try { zustandZeigen(await senden("/fb/api/zustand", { token: FB.token })); }
  catch (e) { if (FB.token) lcd("KEINE VERBINDUNG", "Fernseher im WLAN?", FB.basis.replace(/^https?:\/\//, ""), false); }
}

async function taste(k) {
  ir();
  if (FB.eingabe !== null) return kopplungTaste(k);
  if (!FB.token) return kopplungStarten();
  try {
    await senden("/fb/api/taste", { token: FB.token, taste: k }, 4000);
    setTimeout(zustandHolen, ["power", "ch+", "ch-", "skip"].includes(k) || /^\d$/.test(k) ? 1200 : 400);
  } catch (e) {
    if (FB.token) lcd("KEINE VERBINDUNG", "Taste nicht angekommen", "", false);
  }
}

// ------------------------------------------------------------------ Kopplung
// Kopplung in zwei Schritten, alles über die Tasten der Fernbedienung (keine Handy-Tastatur):
// 1. Adresse des Fernsehers (steht am Fernseher unter dem QR-Code): Ziffern, ✱ = Punkt, # = OK, ZURÜCK = löschen
// 2. der 4-stellige Code: Ziffern, ZURÜCK/✱ = löschen; POWER = Adresse ändern
const PUNKT = ["info"], OK = ["videothek", "laden"];
function modernBeschriften(paaren) {
  const setze = (k, text) => { const s = document.querySelector(`#fach [data-k="${k}"] small`); if (s) s.textContent = text; };
  setze("laden", paaren ? "OK" : "Kassetten");
  setze("zurueck", paaren ? "Löschen" : "Löschen");
  setze("info", paaren ? "Punkt" : "Info");
}

function kopplungStarten() {
  FB.eingabe = "";
  if (document.body.classList.contains("modern")) document.body.classList.add("mehr");   // Ziffernfach öffnen
  modernBeschriften(true);
  if (!FB.basis && !VOM_SENDER) return adresseStarten();
  FB.schritt = "code";
  lcd("CODE EINGEBEN", "Code vom Fernseher:", "_ _ _ _");
}

function adresseStarten() {
  FB.schritt = "adresse";
  const alt = FB.basis.replace(/^https?:\/\//, "").replace(/:\d+$/, "");
  FB.adresse = alt || "192.168.";
  adresseZeigen();
}

function adresseZeigen(hinweis) {
  const modern = document.body.classList.contains("modern");
  lcd(hinweis || "ADRESSE DES TV", FB.adresse + "_", modern ? "Punkt • OK = weiter" : "✱ = Punkt   # = OK");
}

function kopplungTaste(k) {
  if (FB.schritt === "adresse") {
    if (/^\d$/.test(k)) FB.adresse += k;
    else if (PUNKT.includes(k)) { if (FB.adresse && !FB.adresse.endsWith(".")) FB.adresse += "."; }
    else if (k === "zurueck") FB.adresse = FB.adresse.slice(0, -1);
    else if (OK.includes(k)) {
      const teile = FB.adresse.split(".");
      if (teile.length !== 4 || teile.some((t) => t === "" || +t > 255)) return adresseZeigen("ADRESSE UNVOLLST.");
      FB.basis = `http://${teile.map(Number).join(".")}:${PORT}`;
      localStorage.setItem("fb-basis", FB.basis);
      return kopplungStarten();
    } else return;
    FB.adresse = FB.adresse.slice(0, 15);
    return adresseZeigen();
  }
  if (k === "zurueck" || PUNKT.includes(k)) {      // Ziffer löschen
    FB.eingabe = FB.eingabe.slice(0, -1);
  } else if (/^\d$/.test(k)) {
    FB.eingabe += k;
  } else if (k === "power" && !VOM_SENDER) {       // POWER: Adresse des Fernsehers ändern
    return adresseStarten();
  } else return;
  const anz = (FB.eingabe + "____").slice(0, 4).split("").join(" ");
  lcd("CODE EINGEBEN", "Code vom Fernseher:", anz);
  if (FB.eingabe.length === 4) koppeln(FB.eingabe);
}

async function koppeln(code) {
  try {
    if (!FB.basis) return adresseStarten();        // die App kennt den Fernseher noch nicht
    lcd("KOPPLE …", FB.basis.replace(/^https?:\/\//, ""), "");
    const r = await senden("/fb/api/koppeln", { code, name: geraeteName() });
    FB.token = r.token;
    localStorage.setItem("fb-token", r.token);
    FB.eingabe = null;
    modernBeschriften(false);
    document.body.classList.remove("mehr");
    if (VOM_SENDER && location.search) history.replaceState(null, "", location.pathname);
    lcd("GEKOPPELT", "Viel Spaß!", "");
    setTimeout(() => zustandZeigen(r), 1500);
  } catch (e) {
    FB.eingabe = "";
    if (e.name === "AbortError" || e instanceof TypeError)          // Fernseher nicht erreichbar
      return lcd("KEINE VERBINDUNG", FB.basis.replace(/^https?:\/\//, ""), "POWER: Adresse ändern", false);
    lcd("CODE FALSCH", "oder abgelaufen –", "neu eingeben", false);
  }
}

function geraeteName() {
  const m = navigator.userAgent.match(/Android[^;)]*;\s*([^;)]+)/);
  return (m ? m[1] : "Handy").trim().slice(0, 40);
}

// ------------------------------------------------------------------ Tasten
function bedienen(e) {
  const k = document.body.classList;
  if (k.contains("eng") && k.contains("mehr") && k.contains("alt") && !e.target.closest("#zusatz")) {   // Fach zu
    e.preventDefault();
    return k.remove("mehr");
  }
  if (e.target.closest("[data-mehr]")) {                  // Zusatzfach auf/zu
    e.preventDefault();
    try { navigator.vibrate?.(10); } catch (x) { /* ohne Vibration */ }
    return document.body.classList.toggle("mehr");
  }
  const b = e.target.closest("[data-k]");
  if (!b) return;
  e.preventDefault();
  b.classList.add("druck");
  setTimeout(() => b.classList.remove("druck"), 120);
  taste(b.dataset.k);
  if (b.closest("#zusatz") && document.body.classList.contains("eng")) setTimeout(() => document.body.classList.remove("mehr"), 250);
  if (b.closest("#fach") && /^\d$/.test(b.dataset.k) && FB.eingabe === null) setTimeout(() => document.body.classList.remove("mehr"), 250);
}
document.addEventListener("pointerdown", bedienen);
document.addEventListener("click", (e) => { if (e.target.closest("[data-k]")) e.preventDefault(); });

// ------------------------------------------------------------------ Start
(function start() {
  const k = new URLSearchParams(location.search).get("k");
  if (k && /^\d{4}$/.test(k)) { FB.eingabe = ""; return koppeln(k); }   // per QR-Code geöffnet
  if (!FB.token) return kopplungStarten();
  zustandHolen();
})();
setInterval(() => { if (!document.hidden && FB.eingabe === null) zustandHolen(); }, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && FB.eingabe === null) zustandHolen(); });

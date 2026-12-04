// Oberfläche der Fernbedienung aus static/fernbedienung nach www kopieren (eine Quelle für Browser und App)
import { cpSync, rmSync, mkdirSync } from "node:fs";
const quelle = new URL("../static/fernbedienung/", import.meta.url);
const ziel = new URL("./www/", import.meta.url);
rmSync(ziel, { recursive: true, force: true });
mkdirSync(ziel);
cpSync(quelle, ziel, { recursive: true });
console.log("www aus static/fernbedienung erstellt");

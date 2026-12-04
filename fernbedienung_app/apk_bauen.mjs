// Baut die Android-App außerhalb von OneDrive (OneDrive macht frisch kopierte Dateien zu Cloud-Platzhaltern,
// die Gradle nicht lesen kann) und legt das Ergebnis als ../fernbedienung.apk ab.
// Start: node apk_bauen.mjs   (braucht JAVA_HOME bzw. Android Studio und das Android-SDK)
import { execSync } from "node:child_process";
import { cpSync, rmSync, mkdirSync, copyFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const hier = dirname(fileURLToPath(import.meta.url));
const bau = join(process.env.LOCALAPPDATA || hier, "MeinFernsehen", "apk-bau");
const ohne = /[\\/](node_modules|build|\.gradle|\.idea)([\\/]|$)/;
const jdk = process.env.JAVA_HOME || "D:/Program Files/Android/Android Studio/jbr";

execSync("node bauen.mjs", { cwd: hier, stdio: "inherit" });
execSync("npx --no-install cap sync android", { cwd: hier, stdio: "inherit" });

rmSync(join(bau, "android"), { recursive: true, force: true });
mkdirSync(bau, { recursive: true });
cpSync(join(hier, "android"), join(bau, "android"), { recursive: true, filter: (q) => !ohne.test(q.slice(hier.length)) });
for (const f of ["fernbedienung.keystore", "signatur.local.properties"]) copyFileSync(join(hier, f), join(bau, f));
// Capacitor-Bibliothek ebenfalls lokal (Gradle baut in ihren Ordner hinein)
rmSync(join(bau, "node_modules"), { recursive: true, force: true });
cpSync(join(hier, "node_modules", "@capacitor", "android"), join(bau, "node_modules", "@capacitor", "android"),
  { recursive: true, filter: (q) => !/[\\/](build|\.gradle)([\\/]|$)/.test(q.slice(hier.length)) });

execSync(`"${join(bau, "android", "gradlew.bat")}" assembleRelease --offline -q`, { cwd: join(bau, "android"), stdio: "inherit", env: { ...process.env, JAVA_HOME: jdk } });
copyFileSync(join(bau, "android", "app", "build", "outputs", "apk", "release", "app-release.apk"), join(hier, "..", "fernbedienung.apk"));
console.log("fertig: " + join(hier, "..", "fernbedienung.apk"));

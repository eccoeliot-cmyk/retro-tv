# Installiert „Mein Fernsehen“ für den angemeldeten Benutzer (keine Administratorrechte nötig).
# Ziel: %LOCALAPPDATA%\Programs\MeinFernsehen · Daten: %LOCALAPPDATA%\PersonalTV (bleiben bei Updates erhalten)
$ErrorActionPreference = "Stop"
$Name = "Mein Fernsehen"
$Quelle = Split-Path -Parent $MyInvocation.MyCommand.Path
$Ziel = Join-Path $env:LOCALAPPDATA "Programs\MeinFernsehen"
$MinVersion = [version]"3.10"

function Finde-Python {
    # Liefert den Pfad zu pythonw.exe einer passenden Python-Installation (oder $null).
    # Der Microsoft-Store-Platzhalter (WindowsApps\python.exe) zählt nicht.
    $kandidaten = @()
    if (Get-Command py -ErrorAction SilentlyContinue) { $kandidaten += ,@("py", "-3") }
    foreach ($n in "python", "python3") {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notmatch "WindowsApps") { $kandidaten += ,@($c.Source) }
    }
    foreach ($k in $kandidaten) {
        try {
            $exe = $k[0]; $argumente = @($k | Select-Object -Skip 1)
            $info = & $exe @argumente -c "import sys; print(sys.version_info[0], sys.version_info[1]); print(sys.executable)" 2>$null
            if ($LASTEXITCODE -ne 0 -or -not $info) { continue }
            $v = [version](($info[0]) -replace " ", ".")
            if ($v -lt $MinVersion) { continue }
            $pyw = Join-Path (Split-Path -Parent $info[1]) "pythonw.exe"
            if (Test-Path $pyw) { return $pyw }
        } catch { }
    }
    return $null
}

Write-Host ""
Write-Host "=== $Name installieren ===" -ForegroundColor Cyan
Write-Host ""

$pythonw = Finde-Python
if (-not $pythonw) {
    Write-Host "Für $Name wird Python $MinVersion oder neuer benötigt – es wurde keines gefunden." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $antwort = Read-Host "Python 3.12 jetzt über winget (Microsoft) für diesen Benutzer installieren? [J/n]"
        if ($antwort -eq "" -or $antwort -match "^[jJyY]") {
            winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
            $pythonw = Finde-Python
        }
    }
    if (-not $pythonw) {
        Write-Host ""
        Write-Host "Bitte Python von https://www.python.org/downloads/ installieren und danach installieren.cmd erneut starten." -ForegroundColor Red
        Read-Host "Eingabetaste zum Beenden"
        exit 1
    }
}
Write-Host "Python gefunden: $pythonw"

# Läuft eine ältere Version noch? Dann vor dem Kopieren beenden.
$alt = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
       Where-Object { $_.CommandLine -and $_.CommandLine -like "*MeinFernsehen*" }
if ($alt) {
    Write-Host "Laufendes $Name wird beendet …"
    $alt | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
}

# Programmdateien kopieren – eigene Einstellungen (config.local.json) bleiben bei einem Update erhalten
New-Item -ItemType Directory -Force -Path $Ziel | Out-Null
foreach ($eintrag in Get-ChildItem -Path $Quelle) {
    if ($eintrag.Name -in @("installieren.cmd", "install.ps1")) { continue }
    $zielpfad = Join-Path $Ziel $eintrag.Name
    if ($eintrag.PSIsContainer -and (Test-Path $zielpfad)) { Remove-Item -Recurse -Force $zielpfad }
    Copy-Item -Recurse -Force -Path $eintrag.FullName -Destination $Ziel
}
Write-Host "Installiert nach: $Ziel"

# Freiwillig: kleine KI (nur bei der ersten Installation gefragt; bei Updates bleibt die eigene Einstellung)
$config = Join-Path $Ziel "config.local.json"
# Nach einer Deinstallation mit "Daten behalten" liegen die eigenen Einstellungen (Schlüssel) im Datenordner
$gesichert = Join-Path $env:LOCALAPPDATA "PersonalTV\config.local.json"
if (-not (Test-Path $config) -and (Test-Path $gesichert)) {
    Copy-Item -Force $gesichert $config
    Write-Host "Eigene Einstellungen von der letzten Installation übernommen."
}
if (-not (Test-Path $config)) {
    Write-Host ""
    Write-Host "--- Kleine KI (freiwillig) ---" -ForegroundColor Cyan
    Write-Host "Ohne KI entstehen keine wirklichen Einbußen: Programm, Sender, Videothek und Wiedergabe laufen genauso."
    Write-Host "Eine kleine KI versteht nur frei formulierte Regie-Wünsche besser (z. B. 'heute keine Politik')"
    Write-Host "und schreibt abwechslungsreichere Ansagen. Dafür werden Ollama (ollama.com) und ein kleines Modell"
    Write-Host "(qwen2.5:1.5b, etwa 1 GB) installiert; es läuft auf dem Prozessor, eine Grafikkarte ist nicht nötig."
    Write-Host "Später jederzeit änderbar: in der App unter Einstellungen -> KI, oder mit der Taste KI am Gerät."
    $antwort = Read-Host "Kleine KI jetzt einrichten? [j/N]"
    $ki = $false
    if ($antwort -match "^[jJyY]") {
        $ollama = Get-Command ollama -ErrorAction SilentlyContinue
        $ollamaExe = if ($ollama) { $ollama.Source } else { Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe" }
        if (-not (Test-Path $ollamaExe) -and (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host "Ollama wird über winget (Microsoft) installiert ..."
            winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
        }
        if (Test-Path $ollamaExe) {
            try { Invoke-RestMethod "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 | Out-Null }
            catch { Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden; Start-Sleep -Seconds 5 }
            Write-Host "Kleines Modell wird geladen (etwa 1 GB) ..."
            & $ollamaExe pull qwen2.5:1.5b
            if ($LASTEXITCODE -eq 0) { $ki = $true; Write-Host "Kleine KI eingerichtet." -ForegroundColor Green }
        }
        if (-not $ki) {
            Write-Host "Die kleine KI konnte nicht eingerichtet werden - kein Problem, $Name läuft ohne sie genauso." -ForegroundColor Yellow
            Write-Host "Später möglich: Ollama von ollama.com installieren, dann in der App Einstellungen -> KI -> 'Mini-KI laden'."
        }
    } else {
        Write-Host "Ohne KI - alles läuft über feste Regeln."
    }
    $einstellungen = if ($ki) { '{"ki": true, "llm_mini": "cpu"}' } else { '{"ki": false, "llm_mini": "aus"}' }
    [IO.File]::WriteAllText($config, $einstellungen, (New-Object Text.UTF8Encoding $false))
}

# Verknüpfungen: Startmenü und Desktop
$shell = New-Object -ComObject WScript.Shell
$startmenue = Join-Path ([Environment]::GetFolderPath("Programs")) "$Name.lnk"
$desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "$Name.lnk"
foreach ($lnk in $startmenue, $desktop) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $pythonw
    $s.Arguments = "`"$Ziel\start.pyw`""
    $s.WorkingDirectory = $Ziel
    $s.IconLocation = "$Ziel\fernseher.ico"
    $s.Description = "Persönlicher Fernsehsender aus YouTube-Videos"
    $s.Save()
}
Write-Host "Verknüpfungen angelegt: Startmenü und Desktop"

# Unter „Installierte Apps“ eintragen (nur für diesen Benutzer)
$reg = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MeinFernsehen"
New-Item -Force -Path $reg | Out-Null
$version = (Get-Content -Raw (Join-Path $Ziel "VERSION") -ErrorAction SilentlyContinue)
Set-ItemProperty $reg -Name DisplayName -Value $Name
Set-ItemProperty $reg -Name DisplayVersion -Value ("" + $version).Trim()
Set-ItemProperty $reg -Name Publisher -Value "privat"
Set-ItemProperty $reg -Name DisplayIcon -Value "$Ziel\fernseher.ico"
Set-ItemProperty $reg -Name InstallLocation -Value $Ziel
Set-ItemProperty $reg -Name UninstallString -Value "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$Ziel\deinstallieren.ps1`""
Set-ItemProperty $reg -Name NoModify -Value 1 -Type DWord
Set-ItemProperty $reg -Name NoRepair -Value 1 -Type DWord

Write-Host ""
Write-Host "Fertig. $Name startet jetzt im Browser." -ForegroundColor Green
Write-Host "Beim ersten Start unter 'Einstellungen' den eigenen YouTube-API-Schlüssel eintragen (siehe LIESMICH.txt)."
Start-Process -FilePath $pythonw -ArgumentList "`"$Ziel\start.pyw`"" -WorkingDirectory $Ziel
Start-Sleep -Seconds 2

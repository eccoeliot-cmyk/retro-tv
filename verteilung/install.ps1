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
            winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements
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
Write-Host "Beim ersten Start unter „Einstellungen“ den eigenen YouTube-API-Schlüssel eintragen (siehe LIESMICH.txt)."
Start-Process -FilePath $pythonw -ArgumentList "`"$Ziel\start.pyw`"" -WorkingDirectory $Ziel
Start-Sleep -Seconds 2

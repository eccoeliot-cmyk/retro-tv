# Entfernt „Mein Fernsehen“ (Programm und Verknüpfungen). Die eigenen Daten bleiben, außer man wählt es ausdrücklich.
$Name = "Mein Fernsehen"
$Ziel = Join-Path $env:LOCALAPPDATA "Programs\MeinFernsehen"
$Daten = Join-Path $env:LOCALAPPDATA "PersonalTV"

Write-Host ""
Write-Host "=== $Name deinstallieren ===" -ForegroundColor Cyan
$ok = Read-Host "$Name wirklich entfernen? [j/N]"
if ($ok -notmatch "^[jJyY]") { exit 0 }

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*MeinFernsehen*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

foreach ($lnk in (Join-Path ([Environment]::GetFolderPath("Programs")) "$Name.lnk"),
                 (Join-Path ([Environment]::GetFolderPath("Desktop")) "$Name.lnk")) {
    Remove-Item -Force -ErrorAction SilentlyContinue $lnk
}
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MeinFernsehen"

$weg = Read-Host "Auch deine Daten löschen (Programmverlauf, Bewertungen, Videothek in $Daten)? Das lässt sich nicht rückgängig machen. [j/N]"
if ($weg -match "^[jJyY]") {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $Daten
    Write-Host "Daten gelöscht."
} else {
    Write-Host "Daten bleiben erhalten: $Daten"
}

# Programmordner zuletzt (dieses Skript liegt darin) – über einen kurzen Nachlauf entfernen
Start-Process -WindowStyle Hidden -FilePath "cmd.exe" -ArgumentList "/c timeout /t 2 >nul & rmdir /s /q `"$Ziel`""
Write-Host "$Name wurde entfernt." -ForegroundColor Green
Start-Sleep -Seconds 2

$ErrorActionPreference = "Stop"

$uvExe = "$HOME\.local\bin\uv.exe"
$projectDir = "C:\Users\edison.rosales\.gemini\antigravity\scratch\supermarket-deals-peru"
$arg = "run --offline --project `"$projectDir`" python -u -m supermarket_deals.cli --min-discount 10 --postal-code 15103 --pickup `"Angelica Gamarra`" --git-push"

$action = New-ScheduledTaskAction -Execute $uvExe -Argument $arg -WorkingDirectory $projectDir
$nextHour = (Get-Date).Date.AddHours((Get-Date).Hour + 1)
$trigger = New-ScheduledTaskTrigger -Once -At $nextHour -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask `
    -TaskName "OfertasSupermercadosLima" `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Actualiza ofertas de supermercados y GitHub Pages cada hora." `
    -Force | Out-Null

Write-Host "Tarea 'OfertasSupermercadosLima' registrada correctamente." -ForegroundColor Green
Start-ScheduledTask -TaskName "OfertasSupermercadosLima"
Write-Host "Primera ejecución iniciada. Verifica en ~1 minuto en https://edisonloky29.github.io/ofertas-supermercados-lima/" -ForegroundColor Cyan

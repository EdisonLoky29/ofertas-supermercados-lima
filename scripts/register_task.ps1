param(
    [switch]$RunNow
)

$ErrorActionPreference = "Stop"

$uvExe = "$HOME\.local\bin\uv.exe"
$projectDir = "C:\Users\edison.rosales\.gemini\antigravity\scratch\supermarket-deals-peru"
$arg = "run --offline --project `"$projectDir`" python -u -m supermarket_deals.cli --min-discount 10 --pages 50 --verify-logistics 10000 --postal-code 15103 --pickup `"Angelica Gamarra`" --git-push"

# 1. Eliminar TODAS las tareas previas o duplicadas relacionadas al proyecto
$existing = Get-ScheduledTask | Where-Object {
    $actText = ($_.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments) $($_.WorkingDirectory)" }) -join " "
    $_.TaskName -match "Ofertas|Supermercado|supermarket|deals" -or
    $actText -match "supermarket_deals|supermarket-deals-peru|ofertas-supermercados"
}
foreach ($t in $existing) {
    try { Stop-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -ErrorAction SilentlyContinue } catch {}
    Unregister-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -Confirm:$false
    Write-Host "Tarea eliminada: $($t.TaskPath)$($t.TaskName)" -ForegroundColor Yellow
}

# 2. Registrar 1 sola tarea estrictamente en punto cada hora (12pm, 1pm, 2pm, etc.)
$action = New-ScheduledTaskAction -Execute $uvExe -Argument $arg -WorkingDirectory $projectDir
$nextHour = (Get-Date).Date.AddHours((Get-Date).Hour + 1)
$trigger = New-ScheduledTaskTrigger -Once -At $nextHour -RepetitionInterval (New-TimeSpan -Hours 1)
$trigger.RandomDelay = "PT0S"

# Sin -StartWhenAvailable para evitar ejecuciones fuera de hora al encender/despertar la PC
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 45)

Register-ScheduledTask `
    -TaskName "OfertasSupermercadosLima" `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Actualiza ofertas de supermercados y GitHub Pages estrictamente cada hora en punto." `
    -Force | Out-Null

$info = Get-ScheduledTaskInfo -TaskName "OfertasSupermercadosLima"
Write-Host "`nTarea única 'OfertasSupermercadosLima' registrada. Próxima ejecución en punto: $($info.NextRunTime)" -ForegroundColor Green

Write-Host "`nTareas activas no-Microsoft en tu PC (para verificar que solo hay 1):" -ForegroundColor Cyan
Get-ScheduledTask | Where-Object { $_.TaskPath -notlike "\Microsoft\*" } | ForEach-Object {
    $tInfo = Get-ScheduledTaskInfo -TaskName $_.TaskName -TaskPath $_.TaskPath
    Write-Host ("  - {0}{1} | Estado={2} | Próxima={3}" -f $_.TaskPath, $_.TaskName, $_.State, $tInfo.NextRunTime)
}

if ($RunNow) {
    Start-ScheduledTask -TaskName "OfertasSupermercadosLima"
    Write-Host "Ejecución manual iniciada ahora." -ForegroundColor Cyan
}

# garden: 庭の見張り役をログオン時に起動するタスク CrescentGrove_Garden を、新しい置き場（agent\garden）で登録し直す。
# あわせて、新しい置き場の clawblox.exe への受信をファイアウォールで「通さない」にする（庭はこの PC の中からだけ使う。
# 2026-11-07 カノン決定。置き場が変わると前の規則が効かず、起動したときに Windows が許可を聞く窓を出すため）。
# 管理者の PowerShell で実行する（ファイアウォールの規則に管理者が要る）。タスクは実行した人のユーザーとして・管理者権限なしで動く。
# 柚月の Crescent Grove（8080）には触らない。
# 置き場はこの .ps1 のあるフォルダ（agent\garden）。庭専用の Python は venv\Scripts に置く（garden/README.md）
$G = $PSScriptRoot
$U = $env:USERNAME
$exe = Join-Path $G 'bin\clawblox.exe'
if (-not (Get-NetFirewallApplicationFilter | Where-Object { $_.Program -eq $exe })) {
    New-NetFirewallRule -DisplayName 'clawblox (garden)' -Direction Inbound -Program $exe -Action Block -Profile Any | Out-Null
}
Get-NetFirewallApplicationFilter | Where-Object { $_.Program -eq $exe } | Get-NetFirewallRule | Format-Table DisplayName, Action, Enabled -AutoSize
$a = New-ScheduledTaskAction -Execute (Join-Path $G 'venv\Scripts\pythonw.exe') -Argument ('"' + (Join-Path $G 'garden_supervisor.py') + '"') -WorkingDirectory $G
$t = New-ScheduledTaskTrigger -AtLogOn -User $U
$t.Delay = 'PT30S'
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$p = New-ScheduledTaskPrincipal -UserId $U -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'CrescentGrove_Garden' -Action $a -Trigger $t -Settings $s -Principal $p -Force `
    -Description 'agent\garden の庭（8280）・天気の台本・絵の表示（8281）を見張り役 garden_supervisor.py が動かし続ける。止め方は garden_ctl.py stop' |
    Format-List TaskName, State

$ErrorActionPreference = 'Stop'
$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$act = New-ScheduledTaskAction -Execute '{exe}' -Argument '{args}' -WorkingDirectory '{work}'
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $me
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
$prn = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName '{task}' -Action $act -Trigger @($t1, $t2) -Settings $set -Principal $prn -Force -Description 'Qian pet watchdog: at logon + every 5 minutes' | Out-Null
Write-Output TASK_REGISTERED

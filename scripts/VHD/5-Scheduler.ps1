python (Join-Path $PSScriptRoot '4-5-BasicStat.py')

#Register Guest Runner
$action = New-ScheduledTaskAction `
-Execute "powershell.exe" `
-Argument '-NoProfile -ExecutionPolicy Bypass -File "E:\MicrosoftStoreAppMgr\scripts\VHD\guest_runner.ps1"'
$trigger = New-ScheduledTaskTrigger -AtLogOn
$principal = New-ScheduledTaskPrincipal -UserId "UserWindowsMSP" -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName "MSProject" -Action $action -Trigger $trigger -Principal $principal


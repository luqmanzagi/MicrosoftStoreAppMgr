#Register Guest Runner
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "ExecutionPolicy Bypass -WindowStyle Hidden -File E:\MicrosoftStoreAppMgr\scripts\VHD\GuestRunner.ps1"
$trigger = New-ScheduledTaskTrigger -AtLogOn
$principal = New-ScheduledTaskPrincipal -UserId "UserWindowsMSP" -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName "MSProject" -Action $action -Trigger $trigger -Principal $principal


# Enable AutoAdminLogon
$regPath = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Set-ItemProperty -Path $regPath -Name "AutoAdminLogon" -Value 1
Set-ItemProperty -Path $regPath -Name "DefaultUserName" -Value "YYY"
Set-ItemProperty -Path $regPath -Name "DefaultPassword" -Value "XXX"


#Register Host Orchestrator
$orchestrator = Join-Path $PSScriptRoot 'host_orchestaror.ps1'
$action = New-ScheduledTaskAction `
-Execute "powershell.exe" `
-Argument "-NoProfile -ExecutionPolicy Bypass -File `"$orchestrator`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
$principal = New-ScheduledTaskPrincipal -UserId "userMSP" -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName "MSProject" -Action $action -Trigger $trigger -Principal $principal -Force

& $orchestrator


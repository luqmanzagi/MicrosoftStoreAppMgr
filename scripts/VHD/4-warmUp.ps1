Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser

# Check winget
winget source update
winget list --accept-source-agreements


# Enable AutoAdminLogon
$regPath = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Set-ItemProperty -Path $regPath -Name "AutoAdminLogon" -Value 1
Set-ItemProperty -Path $regPath -Name "DefaultUserName" -Value "UserWindowsMSP"
Set-ItemProperty -Path $regPath -Name "DefaultPassword" -Value "MSPassword123"

Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V -All

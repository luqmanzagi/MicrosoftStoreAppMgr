# Only work once
Remove-Item "C:\VHD\TestSession.vhdx" -Force -ErrorAction SilentlyContinue
Set-ItemProperty -Path "C:\VHD\Base.vhdx" -Name IsReadOnly -Value $false
(Get-ItemProperty -Path "C:\VHD\Base.vhdx").IsReadOnly

bcdedit /copy "{TESTSESSION-GUID}" /d "Base VHDX Maintenace"
bcdedit /v
Write-Host "Copy The New GUID"
bcdedit /set "{NEW-GUID}" device vhd=[C:]\VHD\Base.vhdx
bcdedit /set "{NEW-GUID}" osdevice vhd=[C:]\VHD\Base.vhdx
bcdedit /bootsequence "{NEW-GUID}"

Write-Host "You can make a change to the Base.vhdx after reboot"
Write-Host "If you finisihed the change, go to the Main OS, delete the entry point of Base VHDX Maintenance, then run .\6-LockAndChild.ps1"
Write-Host "Rebooting the machine in 10 seconds"
Start-Sleep -Seconds 10

Restart-Computer -Force

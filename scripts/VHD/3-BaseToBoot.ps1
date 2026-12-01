$baseMount = Mount-VHD -Path "C:\VHD\Base.vhdx" -Passthru
$baseLetter = (Get-Partition -DiskNumber $baseMount.Number | Where-Object DriveLetter).DriveLetter
bcdboot "$($baseLetter):\Windows" 
Dismount-VHD -Path "C:\VHD\Base.vhdx"

Write-Output "reboot the windows"
$baseMount = Mount-VHD -Path "C:\VHD\Base.vhdx" -Passthru
$baseLetter = (Get-Partition -DiskNumber $baseMount.Number | Where-Object DriveLetter).DriveLetter
Write-Host "Base.vhdx mounted to $($baseLetter):\"

New-Item -ItemType Directory -Path "C:\HostDrivers" -Force | Out-Null
dism /Online /Export-Driver /Destination:C:\HostDrivers
dism /Image:"$($baseLetter):\" /Add-Driver /Driver:C:\HostDrivers /Recurse

Dismount-VHD -Path "C:\VHD\Base.vhdx"
Remove-Item -Path "C:\HostDrivers" -Recurse -Force
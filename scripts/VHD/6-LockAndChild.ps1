# Remove and lock
Set-ItemProperty -Path "C:\VHD\Base.vhdx" -Name IsReadOnly -Value $true

#create the child differencing
New-VHD -Path "C:\VHD\TestSession.vhdx" -ParentPath "C:\VHD\Base.vhdx" -Differencing
$childMount = Mount-VHD -Path "C:\VHD\TestSession.vhdx" -Passthru
$childLetter = (Get-Partition -DiskNumber $childMount.Number | Where-Object DriveLetter).DriveLetter
bcdboot "$($childLetter):\Windows" 
Dismount-VHD -Path "C:\VHD\TestSession.vhdx"

bcdedit /v

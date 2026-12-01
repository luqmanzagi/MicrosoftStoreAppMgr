New-Item -Path "C:\VHD", "D:\MicrosoftStoreAppMgr\scripts\VHD\Lab\Logs" -ItemType Directory -Force | Out-Null
New-VHD -Path "C:\VHD\Base.vhdx" -SizeBytes 50GB -Dynamic
$disk = Mount-VHD -Path "C:\VHD\Base.vhdx" -Passthru
Initialize-Disk -Number $disk.Number -PartitionStyle GPT
$part = New-Partition -DiskNumber $disk.Number -UseMaximumSize -AssignDriveLetter
Format-Volume -DriveLetter $part.DriveLetter -FileSystem NTFS -NewFileSystemLabel "BaseOS" -Confirm:$false
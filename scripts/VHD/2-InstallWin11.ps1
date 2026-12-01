dism /Get-WimInfo /WimFile:E:\sources\install.wim

$vhdLetter = (Get-Volume -FileSystemLabel "BaseOS").DriveLetter
dism /Apply-Image /ImageFile:E:\sources\install.wim /Index:6 /ApplyDir:"$($vhdLetter):\"
Dismount-VHD -Path "C:\VHD\Base.vhdx"
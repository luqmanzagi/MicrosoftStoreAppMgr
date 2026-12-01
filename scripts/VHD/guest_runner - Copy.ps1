$labDir = "D:\MicrosoftStoreAppMgr\scripts\VHD\Lab"
$targetFile = "$labDir\current_app.txt"
if (-not (Test-Path $targetFile)) {exist}

$pkgID = (Get-Content $targetFile).Trim()
$logOut = "$labDir\logs\$pkgID"
New-Item -ItemType Directory -Path $logOut -Force | Out-Null

$beforeShortcuts = Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue
$tshark = Start-Process "C:\Program Files\Wireshark\tshark.exe" -ArgumentList "-i eth0 -w $logOut\capture.pcap" -PassThru

$wingetProc = Start-Process "winget" -ArgumentList "install --id $pkgID --silent --accept-package-agreements --accept-source-agreements" -Wait -PassThru -NoNewWindow
"Winget Exit Code: $($wingetProc.ExitCode)" | Out-File -FilePath "$logOut\winget_status.log"

$afterShortcuts = Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue
$newApp = Compare-Object $beforeShortcuts $afterShortcuts -Property FullName | Where-Object SideIndicator -eq "=>" | Select-Object -First 1
if ($newApp) {Start-Process $newApp.FullName -ErrorAction SilentlyContinue}

Start-Sleep -Seconds 30

Stop-Process -Id $tshark.Id -Force -ErrorAction SilentlyContinue
Get-NetTCPConnection | Select-Object LocalAddress, LocalPort, RemoteAddress, RemotePort, State , OwningProcess| Export-Csv -Path "$logOut\network_traffic.csv" -NoTypeInformation
Get-DnsClientCache | Export-Csv -Path "$logOut\dns_cache.csv" -NoTypeInformation

Restart-Computer -Force
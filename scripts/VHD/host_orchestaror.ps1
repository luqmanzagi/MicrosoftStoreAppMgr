$labDir = "E:\MicrosoftStoreAppMgr\scripts\VHD\Lab"
$vhdGuid = "{PUT TESTSESSION HERE}"
$queueFile = "$labDir\app.txt"

if (Test "C:\VHD\TestSession.vhdx") {
    Remove-Item "C:\VHD\TestSession.vhdx" -Force
}
New-VHD -Path "C:\VHD\TestSession.vhdx" -ParentPath "C:\VHD\Base.vhdx" -Differencing | Out-Null

if (-not (Test-Path $queueFile)) {exit}
$apps = Get-Content $queueFile | Where-Object {$_.Trim() -ne ""}

if (-not $apps) {
    Remove-Item "$labDir\current_app.txt" -Force -ErrorAction SilentlyContinue
    Write-Host "All winget packages have been installed"
    exit
}

$targetID = $apps[0].Trim()
$targetID | Set-Content "$labDir\current_app.txt"
$apps | Select-Object -Skip 1 | Set-Content $queueFile

bcdedit /bootsequence $vhdGuid
Restart-Computer -Force
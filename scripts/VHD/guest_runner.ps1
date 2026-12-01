$labDir = "E:\MicrosoftStoreAppMgr\scripts\VHD\Lab"
$targetFile = "$labDir\current_app.txt"
if (-not (Test-Path $targetFile)) {exist}

$pkgID = (Get-Content $targetFile).Trim()
$logOut = "$labDir\logs\$pkgID"
New-Item -ItemType Directory -Path $logOut -Force | Out-Null

function Write-Log {
    param([string]$Message)
    Write-Host $Message
}

function Warn {
    param([string]$Message)
    Write-Host "[WARN] $Message"
}


$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$helpersDir = Join-Path $repoRoot 'helpers'
$scriptsDir = Join-Path $repoRoot 'scripts'
. (Join-Path $helpersDir 'Mitmproxy.ps1')

$beforeShortcuts = Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue

$stem = ($pkgId -replace '[^a-zA-Z0-9._-]', '_')
$netdumpDir = Join-Path $logOut 'netdump'
$mitmLogDir = Join-Path $logOut 'mitmdump'
New-Item -ItemType Directory -Path $netdumpDir, $mitmLogDir -Force | Out-Null

python (Join-Path $helpersDir 'rec.py') --grab gdigrab --cursor --out (Join-Path $logOut "$stem.mp4")
Start-MitmCapture -Stem $stem -NetdumpDir $netdumpDir -LogDir $mitmLogDir -IgnoreHosts $MitmIgnoreHostsStore | Out-Null
& (Join-Path $scriptsDir 'Start-NetworkStackTraceLite.ps1') -OutputDirectory (Join-Path $env:TEMP "MicrosoftStoreAppMgr\network-stacks\$stem")

$wingetProc = Start-Process "winget" -ArgumentList "install --id $pkgID --silent --accept-package-agreements --accept-source-agreements" -Wait -PassThru -NoNewWindow
"Winget Exit Code: $($wingetProc.ExitCode)" | Out-File -FilePath "$logOut\winget_status.log"

$afterShortcuts = Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue
$newApp = Compare-Object $beforeShortcuts $afterShortcuts -Property FullName | Where-Object SideIndicator -eq "=>" | Select-Object -First 1
if ($newApp) {Start-Process $newApp.FullName -ErrorAction SilentlyContinue}

Start-Sleep -Seconds 30

& (Join-Path $scriptsDir 'Stop-NetworkStackTrace.ps1') -OutputFile (Join-Path $logOut "$stem.etl") -Force
Stop-MitmCapture
python (Join-Path $helpersDir 'end_rec.py')

# Restart-Computer -Force
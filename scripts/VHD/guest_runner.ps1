$HostGuid = "{a69cac3b-ec34-11f1-a605-f589fb4dcd5e}"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$labDir = Join-Path $PSScriptRoot 'Lab'
Set-Location $labDir

$recDir = Join-Path $repoRoot 'results\screen_records'
$netdumpDir = Join-Path $repoRoot 'results\netdump'
$etlDir = Join-Path $repoRoot 'results\logs\etl'
$mitmLogDir = Join-Path $repoRoot 'results\logs\mitmdump'
$logDir = Join-Path $repoRoot 'results\logs\terminal'
$mapCsvPath = Join-Path $repoRoot 'results\store_app_mappings.csv'
foreach ($dir in @($recDir, $netdumpDir, $etlDir, $mitmLogDir, $logDir)) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}

$dateStr = Get-Date -Format 'yyyy-MM-dd_HH-mm-ss'
$logPath = Join-Path $logDir "$dateStr.log"
Start-Transcript -Path (Join-Path $logDir "$dateStr.transcript.log") -Append

$targetFile = Join-Path $labDir 'current_app.txt'
if (-not (Test-Path $targetFile)) {
    Stop-Transcript
    exit 1
}

$raw = [System.IO.File]::ReadAllText($targetFile).Trim()
$pkgID = $null
$pkgName = ''
$pkgCategories = ''
if ($raw.StartsWith('{')) {
    $app = $raw | ConvertFrom-Json
    $pkgID = ([string]$app.itemID).Trim()
    $pkgName = ([string]$app.itemName).Trim()
    if ($app.categories) { $pkgCategories = @($app.categories) -join ';' }
} elseif ($raw) {
    $pkgID = ($raw -split '\r?\n')[0].Trim()
}
if (-not $pkgID) {
    Stop-Transcript
    exit 1
}

function Write-Log {
    param([string]$Message)
    Add-Content -Path $logPath -Value $Message
    Write-Host $Message
}

function Warn($msg) {
    Write-Log "[WARN ] $msg"
}

$helpersDir = Join-Path $repoRoot 'helpers'
$scriptsDir = Join-Path $repoRoot 'scripts'
. (Join-Path $helpersDir 'Mitmproxy.ps1')
. (Join-Path $helpersDir 'Map-AppName.ps1')

$networkStackTempDir = Join-Path $env:TEMP 'MicrosoftStoreAppMgr\network-stacks'
$startNetworkStackTrace = Join-Path $scriptsDir 'Start-NetworkStackTraceLite.ps1'
$stopNetworkStackTrace = Join-Path $scriptsDir 'Stop-NetworkStackTrace.ps1'

function Start-NetworkStackCapture {
    param(
        [Parameter(Mandatory=$true)][string]$TempDirectory,
        [Parameter(Mandatory=$true)][string]$EtlFile
    )

    if (-not (Test-Path -LiteralPath $startNetworkStackTrace)) {
        Warn "Start-NetworkStackTraceLite.ps1 not found: $startNetworkStackTrace"
        return
    }

    try {
        & $startNetworkStackTrace -OutputDirectory $TempDirectory
        $script:NetworkStackEtl = $EtlFile
        $script:NetworkStackStarted = $true
        Write-Log "  Network stack trace recording; will write $EtlFile"
    } catch {
        $script:NetworkStackStarted = $false
        $script:NetworkStackEtl = $null
        Warn "Network stack trace failed to start: $($_.Exception.Message)"
    }
}

function Stop-NetworkStackCapture {
    if (-not $script:NetworkStackStarted) { return }
    $script:NetworkStackStarted = $false
    $etlFile = $script:NetworkStackEtl
    $script:NetworkStackEtl = $null

    if (-not (Test-Path -LiteralPath $stopNetworkStackTrace)) {
        Warn "Stop-NetworkStackTrace.ps1 not found: $stopNetworkStackTrace"
        return
    }

    try {
        if ($etlFile -and (Test-Path -LiteralPath $etlFile)) {
            Remove-Item -LiteralPath $etlFile -Force
        }
        if ($etlFile) {
            & $stopNetworkStackTrace -OutputFile $etlFile -Force
        } else {
            & $stopNetworkStackTrace -Force
        }
        if ($etlFile -and (Test-Path -LiteralPath $etlFile)) {
            $etlSize = (Get-Item -LiteralPath $etlFile).Length
            Write-Log "  Network stack trace stopped; output saved to $etlFile (size: $etlSize bytes)"
        } elseif ($etlFile) {
            Warn "Network stack trace output file not found at $etlFile"
        }
    } catch {
        Warn "Network stack trace failed to stop: $($_.Exception.Message)"
    }
}

$label = if ($pkgName) { "$pkgName [$pkgID]" } else { $pkgID }
$stem = ($label -replace '[^a-zA-Z0-9]', '_')
$recOutPath = Join-Path $recDir "$stem.mp4"
$etlFile = Join-Path $etlDir "$stem.etl"

Write-Log "=== guest_runner started: $(Get-Date) ==="
Write-Log $label

$script:MitmProc = $null
$script:MitmDumpFile = $null
$script:MitmStopped = $false
$script:NetworkStackStarted = $false
$script:NetworkStackEtl = $null

python (Join-Path $helpersDir 'rec.py') --grab gdigrab --cursor --out $recOutPath
if (Start-MitmCapture -Stem $stem -NetdumpDir $netdumpDir -LogDir $mitmLogDir -IgnoreHosts $MitmIgnoreHostsStore) {
    $stackTemp = Join-Path $networkStackTempDir $stem
    Start-NetworkStackCapture -TempDirectory $stackTemp -EtlFile $etlFile
}

$beforeShortcuts = Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue
$preInstall = $null
try {
    $preInstall = Get-PreInstallSnapshot
} catch {
    Warn "Pre-install snapshot failed: $($_.Exception.Message)"
}

$wingetProc = Start-Process "winget" -ArgumentList "install --id $pkgID --silent --accept-package-agreements --accept-source-agreements" -Wait -PassThru -NoNewWindow
Write-Log "Winget Exit Code: $($wingetProc.ExitCode)"

if ($preInstall) {
    try {
        $installDiff = Get-SnapshotDiff -Before $preInstall -PreferredName $pkgName
        $mappedApp = Get-InstalledAppData -Diff $installDiff
        $processList = (@($mappedApp.AllProcesses) | Where-Object { $_ }) -join ';'
        Write-Log "  Mapped install: InstalledName='$($mappedApp.InstalledName)' PrimaryProcess='$($mappedApp.PrimaryProcess)' AllProcesses='$processList' AppType=$($mappedApp.AppType) PackageId=$($mappedApp.PackageId)"
        $mapRow = [PSCustomObject]@{
            Timestamp      = (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
            StoreId        = $pkgID
            StoreName      = $pkgName
            InstalledName  = $mappedApp.InstalledName
            PrimaryProcess = $mappedApp.PrimaryProcess
            AllProcesses   = $processList
            AppType        = $mappedApp.AppType
            Categories     = $pkgCategories
            PackageId      = $mappedApp.PackageId
        }
        $mapRow | Export-Csv -Path $mapCsvPath -Append -NoTypeInformation
        Write-Log "  Mapping row saved to $mapCsvPath"
    } catch {
        Warn "Package mapping failed: $($_.Exception.Message)"
    }
}

$afterShortcuts = Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue
$newApp = Compare-Object $beforeShortcuts $afterShortcuts -Property FullName | Where-Object SideIndicator -eq "=>" | Select-Object -First 1
if ($newApp) { Start-Process $newApp.FullName -ErrorAction SilentlyContinue }

Start-Sleep -Seconds 30

Stop-NetworkStackCapture
Stop-MitmCapture
python (Join-Path $helpersDir 'end_rec.py')

Write-Log "=== Completed ==="
Stop-Transcript
bcdedit /bootsequence $HostGuid
Restart-Computer -Force
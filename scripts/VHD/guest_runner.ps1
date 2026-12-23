$HostGuid = "{a69cac3b-ec34-11f1-a605-f589fb4dcd5e}"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$labDir = Join-Path $PSScriptRoot 'Lab'
Set-Location $labDir

$recDir = Join-Path $repoRoot 'results\screen_records'
$netdumpDir = Join-Path $repoRoot 'results\netdump'
$etlDir = Join-Path $repoRoot 'results\logs\etl'
$mitmLogDir = Join-Path $repoRoot 'results\logs\mitmdump'
$pmlDir = Join-Path $repoRoot 'results\logs\pml'
$logDir = Join-Path $repoRoot 'results\logs\terminal'
$screenRecLogDir = Join-Path $repoRoot 'results\logs\screenrec'
$mapCsvPath = Join-Path $repoRoot 'results\store_app_mappings.csv'
$backgroundCsvPath = Join-Path $repoRoot 'results\background_app_mapping.csv'
foreach ($dir in @($recDir, $netdumpDir, $etlDir, $mitmLogDir, $pmlDir, $logDir, $screenRecLogDir)) {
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
. (Join-Path $helpersDir 'Mitmproxy.ps1')
. (Join-Path $helpersDir 'Map-AppName.ps1')

$networkStackTempDir = Join-Path $env:TEMP 'MicrosoftStoreAppMgr\network-stacks'
$startNetworkStackTrace = Join-Path $helpersDir 'Start-NetworkStackTraceLite.ps1'
$stopNetworkStackTrace = Join-Path $helpersDir 'Stop-NetworkStackTrace.ps1'
$procmonExe = Join-Path $helpersDir 'procmonc64.exe'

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

function Start-ProcmonCapture {
    param(
        [Parameter(Mandatory=$true)][string]$OutputFile
    )

    $script:ProcmonStarted = $false
    $script:ProcmonSessionId = $null
    $script:ProcmonOutput = $OutputFile

    if (-not (Test-Path -LiteralPath $procmonExe)) {
        Warn "procmonc64.exe not found: $procmonExe"
        return
    }

    $outDir = Split-Path -Parent $OutputFile
    if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    }
    if (Test-Path -LiteralPath $OutputFile) {
        Remove-Item -LiteralPath $OutputFile -Force
    }

    $procmonArgs = @(
        'session', 'start',
        '--output', $OutputFile,
        '--accept-eula',
        '--drop-filtered',
        '--yes',
        '--duration', '3600',
        # Default Procmon categories include process and file-system. That
        # combination makes mitmproxy's windows-redirector.exe exit at once.
        '--categories', 'registry',
        # ==================================================
        # 1. Core registry identifiers (get_registry_identifiers)
        # ==================================================
        '--include', 'path', 'contains', 'MachineGuid',
        '--include', 'path', 'contains', 'ProductId',
        '--include', 'path', 'contains', 'DigitalProductId',
        '--include', 'path', 'contains', 'SusClientId',
        '--include', 'path', 'contains', 'InstallDate',
        '--include', 'path', 'contains', 'SQMClient',
        '--include', 'path', 'contains', 'SQMUser',
        '--include', 'path', 'contains', 'AdvertisingInfo',
        '--include', 'path', 'contains', 'AdvertisingId',

        # ==================================================
        # 2. BIOS & CPU registry identifiers (get_hardware_fingerprint)
        # ==================================================
        '--include', 'path', 'contains', 'SystemBiosVersion',
        '--include', 'path', 'contains', 'BIOSVendor',
        '--include', 'path', 'contains', 'BIOSVersion',
        '--include', 'path', 'contains', 'BIOSReleaseDate',
        '--include', 'path', 'contains', 'SystemManufacturer',
        '--include', 'path', 'contains', 'SystemProductName',
        '--include', 'path', 'contains', 'BaseBoardManufacturer',
        '--include', 'path', 'contains', 'BaseBoardProduct',
        '--include', 'path', 'contains', 'ProcessorNameString',
        '--include', 'path', 'contains', 'VendorIdentifier',
        '--include', 'path', 'contains', 'RegisteredOwner',
        '--include', 'path', 'contains', 'RegisteredOrganization'
    )

    try {
        $raw = & $procmonExe @procmonArgs
        if ($LASTEXITCODE -ne 0) {
            Warn "Procmon session start failed with exit code $LASTEXITCODE"
            if ($raw) { Warn "Procmon: $(($raw | Out-String).Trim())" }
            return
        }
        $started = (($raw | Out-String).Trim()) | ConvertFrom-Json
        $sessionId = [string]$started.meta.session_id
        if (-not $started.ok -or -not $sessionId) {
            Warn "Procmon session start did not return a session ID"
            return
        }
        $script:ProcmonSessionId = $sessionId
        $script:ProcmonStarted = $true
        Write-Log "  Procmon session $sessionId recording; will write $OutputFile"
    } catch {
        $script:ProcmonStarted = $false
        $script:ProcmonSessionId = $null
        Warn "Procmon failed to start: $($_.Exception.Message)"
    }
}

function Stop-ProcmonCapture {
    if (-not $script:ProcmonStarted) { return }
    $script:ProcmonStarted = $false
    $sessionId = $script:ProcmonSessionId
    $script:ProcmonSessionId = $null
    $pmlFile = $script:ProcmonOutput
    $script:ProcmonOutput = $null

    if (-not $sessionId) { return }

    try {
        $raw = & $procmonExe session stop --session $sessionId
        if ($LASTEXITCODE -ne 0) {
            Warn "Procmon session stop failed with exit code $LASTEXITCODE"
            if ($raw) { Warn "Procmon: $(($raw | Out-String).Trim())" }
        }
        if ($pmlFile -and (Test-Path -LiteralPath $pmlFile)) {
            $pmlSize = (Get-Item -LiteralPath $pmlFile).Length
            Write-Log "  Procmon stopped; output saved to $pmlFile (size: $pmlSize bytes)"
        } elseif ($pmlFile) {
            Warn "Procmon output file not found at $pmlFile"
        }
    } catch {
        Warn "Procmon failed to stop: $($_.Exception.Message)"
    }
}

function Test-ScreenRecorderAlive {
    $pidFile = Join-Path $env:TEMP 'screenrec_ffmpeg.pid'
    if (-not (Test-Path -LiteralPath $pidFile)) { return $false }
    $recPid = 0
    if (-not [int]::TryParse(((Get-Content -LiteralPath $pidFile -Raw).Trim()), [ref]$recPid)) {
        return $false
    }
    return [bool](Get-Process -Id $recPid -ErrorAction SilentlyContinue)
}

function Copy-ScreenRecLog {
    param([string]$Stem)
    $src = Join-Path $env:TEMP "screenrec_logs\$Stem.log"
    if (Test-Path -LiteralPath $src) {
        Copy-Item -LiteralPath $src -Destination (Join-Path $screenRecLogDir "$Stem.log") -Force
    }
}

function Reset-ScreenRecorder {
    python (Join-Path $helpersDir 'end_rec.py')
    Copy-ScreenRecLog -Stem $stem
}

function Get-MappedAppxPackage($MappedApp) {
    if (-not $MappedApp -or -not $MappedApp.PackageId) { return $null }
    if ($MappedApp.AppType -notin @('MSIX', 'DesktopBridge', 'PWA')) { return $null }
    return Get-AppxPackage -ErrorAction SilentlyContinue |
        Where-Object { $_.PackageFullName -eq $MappedApp.PackageId } |
        Select-Object -First 1
}

function Get-AppxStartAppId($MappedApp) {
    $pkg = Get-MappedAppxPackage $MappedApp
    if (-not $pkg) { return $null }
    $manifestPath = Join-Path $pkg.InstallLocation 'AppxManifest.xml'
    if (-not (Test-Path -LiteralPath $manifestPath)) { return $null }
    try {
        [xml]$manifest = Get-Content -LiteralPath $manifestPath -Raw
        $appId = [string](@($manifest.Package.Applications.Application)[0].Id)
        if ($appId) { return "$($pkg.PackageFamilyName)!$appId" }
    } catch {
        Warn "Could not read Appx AppID: $($_.Exception.Message)"
    }
    return $null
}

function Get-MappedExePath($MappedApp) {
    if (-not $MappedApp) { return $null }

    if ($MappedApp.AppType -in @('Win32', 'Squirrel') -and $MappedApp.PackageId) {
        $win32 = @(Get-Win32Apps | Where-Object { $_.PSChildName -eq $MappedApp.PackageId }) | Select-Object -First 1
        if ($win32) {
            $preferred = [string]$MappedApp.InstalledName
            if (-not $preferred) { $preferred = [string]$win32.DisplayName }
            $resolved = Resolve-Win32Executables -Win32App $win32 -PreferredName $preferred
            if ($resolved.PrimaryExePath -and (Test-Path -LiteralPath $resolved.PrimaryExePath)) {
                return $resolved.PrimaryExePath
            }
        }
    }

    if ($MappedApp.AppType -eq 'Portable' -and $MappedApp.PackageId -and $MappedApp.PrimaryProcess) {
        $folder = Join-Path (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages') $MappedApp.PackageId
        $exe = Join-Path $folder $MappedApp.PrimaryProcess
        if (Test-Path -LiteralPath $exe) { return $exe }
        $found = Get-ChildItem -LiteralPath $folder -Filter $MappedApp.PrimaryProcess -Recurse -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }

    return $null
}

function Get-StartMenuShortcuts {
    return @(Get-ChildItem -Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\*.lnk", "$env:AppData\Microsoft\Windows\Start Menu\Programs\*.lnk" -Recurse -ErrorAction SilentlyContinue)
}

function Test-IsLaunchHelperName([string]$Name) {
    return [bool]($Name -match '(?i)uninstall|unins|readme|release notes')
}

function Get-LaunchNameScore {
    param(
        [string]$Candidate,
        $MappedApp,
        [string]$PreferredName
    )

    $best = 0
    $needles = @($PreferredName)
    if ($MappedApp) { $needles += [string]$MappedApp.InstalledName }
    foreach ($needle in $needles) {
        if (-not $needle) { continue }
        $score = Get-NameMatchScore $Candidate $needle
        if ($score -gt $best) { $best = $score }
    }
    return $best
}

function Select-BestNamedMatch {
    param(
        $Items,
        [scriptblock]$GetName,
        $MappedApp,
        [string]$PreferredName
    )

    $best = $null
    $bestScore = 0
    foreach ($item in @($Items | Where-Object { $_ })) {
        $name = [string](& $GetName $item)
        if (-not $name -or (Test-IsLaunchHelperName $name)) { continue }
        $score = Get-LaunchNameScore -Candidate $name -MappedApp $MappedApp -PreferredName $PreferredName
        if ($score -gt $bestScore) {
            $bestScore = $score
            $best = $item
        }
    }
    if ($bestScore -le 0) { return $null }
    return [PSCustomObject]@{ Item = $best; Score = $bestScore }
}

function Select-NewShortcut {
    param(
        $Before,
        $After,
        $MappedApp,
        [string]$PreferredName
    )

    $beforePaths = @($Before | ForEach-Object { $_.FullName })
    $newShortcuts = @($After | Where-Object { $_.FullName -and ($beforePaths -notcontains $_.FullName) })
    if ($newShortcuts.Count -eq 0) { return $null }
    return Select-BestNamedMatch -Items $newShortcuts -GetName { param($item) $item.BaseName } -MappedApp $MappedApp -PreferredName $PreferredName
}

function Select-NewStartApp {
    param(
        $Before,
        $After,
        $MappedApp,
        [string]$PreferredName
    )

    $beforeIds = @($Before | ForEach-Object { $_.AppID })
    $newApps = @($After | Where-Object { $_.AppID -and ($beforeIds -notcontains $_.AppID) })
    if ($newApps.Count -eq 0) { return $null }

    $pkg = Get-MappedAppxPackage $MappedApp
    if ($pkg) {
        $familyHits = @($newApps | Where-Object { $_.AppID -like "$($pkg.PackageFamilyName)!*" })
        if ($familyHits.Count -gt 0) {
            return [PSCustomObject]@{ Item = $familyHits[0]; Score = 100 }
        }
    }

    return Select-BestNamedMatch -Items $newApps -GetName { param($item) $item.Name } -MappedApp $MappedApp -PreferredName $PreferredName
}

function Start-MappedApp {
    param(
        $MappedApp,
        $BeforeStartApps,
        $BeforeShortcuts,
        [string]$PreferredName
    )

    $afterShortcuts = @(Get-StartMenuShortcuts)
    $shortcutMatch = Select-NewShortcut -Before $BeforeShortcuts -After $afterShortcuts -MappedApp $MappedApp -PreferredName $PreferredName
    if ($shortcutMatch) {
        $shortcut = $shortcutMatch.Item
        Write-Log "  Launching shortcut '$($shortcut.Name)' (score $($shortcutMatch.Score))"
        try {
            Start-Process -FilePath $shortcut.FullName -ErrorAction Stop
        } catch {
            Warn "Shortcut launch failed: $($_.Exception.Message)"
        }
        return
    }

    $afterStartApps = @(Get-StartApps -ErrorAction SilentlyContinue)
    $startMatch = Select-NewStartApp -Before $BeforeStartApps -After $afterStartApps -MappedApp $MappedApp -PreferredName $PreferredName
    if ($startMatch) {
        $startApp = $startMatch.Item
        Write-Log "  Launching Start app '$($startApp.Name)' [$($startApp.AppID)] (score $($startMatch.Score))"
        try {
            Start-Process -FilePath explorer.exe -ArgumentList "shell:AppsFolder\$($startApp.AppID)" -ErrorAction Stop
        } catch {
            Warn "Start app launch failed: $($_.Exception.Message)"
        }
        return
    }

    $appId = Get-AppxStartAppId $MappedApp
    if ($appId) {
        Write-Log "  Launching Appx AppID [$appId]"
        try {
            Start-Process -FilePath explorer.exe -ArgumentList "shell:AppsFolder\$appId" -ErrorAction Stop
        } catch {
            Warn "Appx launch failed: $($_.Exception.Message)"
        }
        return
    }

    $exe = Get-MappedExePath $MappedApp
    if ($exe) {
        Write-Log "  Launching executable $exe"
        try {
            Start-Process -FilePath $exe -ErrorAction Stop
        } catch {
            Warn "Executable launch failed: $($_.Exception.Message)"
        }
        return
    }

    Warn "No Start app or executable found to launch"
}

$label = if ($pkgName) { "$pkgName [$pkgID]" } else { $pkgID }
$stem = ($label -replace '[^a-zA-Z0-9]', '_')
$recOutPath = Join-Path $recDir "$stem.mp4"
$etlFile = Join-Path $etlDir "$stem.etl"
$pmlFile = Join-Path $pmlDir "$stem.pml"

Write-Log "=== guest_runner started: $(Get-Date) ==="
Write-Log $label

$script:MitmProc = $null
$script:MitmDumpFile = $null
$script:MitmStopped = $false
$script:NetworkStackStarted = $false
$script:NetworkStackEtl = $null
$script:ProcmonStarted = $false
$script:ProcmonSessionId = $null
$script:ProcmonOutput = $null

Write-Log "  Waiting 5s for the desktop to become capturable"
Start-Sleep -Seconds 5

$recStarted = $false
for ($attempt = 1; $attempt -le 5; $attempt++) {
    python (Join-Path $helpersDir 'rec.py') --grab gdigrab --cursor --out $recOutPath
    Start-Sleep -Seconds 2
    if (Test-ScreenRecorderAlive) {
        Write-Log "  Screen recording is running (attempt $attempt)"
        $recStarted = $true
        break
    }
    Warn "Screen recording exited immediately (attempt $attempt)"
    Reset-ScreenRecorder
    if ($attempt -lt 5) { Start-Sleep -Seconds 5 }
}
if (-not $recStarted) {
    Warn "Screen recording failed after 5 attempts; continuing without video"
}

# Start mitmdump before Procmon. The local redirector has to attach WinDivert
# before Procmon's capture driver is loaded.
if (Start-MitmCapture -Stem $stem -NetdumpDir $netdumpDir -LogDir $mitmLogDir -IgnoreHosts $MitmIgnoreHostsStore) {
    $stackTemp = Join-Path $networkStackTempDir $stem
    Start-NetworkStackCapture -TempDirectory $stackTemp -EtlFile $etlFile
}
Start-ProcmonCapture -OutputFile $pmlFile

$beforeShortcuts = @(Get-StartMenuShortcuts)
$beforeStartApps = @(Get-StartApps -ErrorAction SilentlyContinue)
$preInstall = $null
$mappedApp = $null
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
        Write-BackgroundAppMappings -MappedApp $mappedApp -Session $pkgName -CsvPath $backgroundCsvPath
        if (@($mappedApp.BackgroundApps | Where-Object { $_ }).Count -gt 0) {
            Write-Log "  Background mapping rows saved to $backgroundCsvPath"
        }
    } catch {
        Warn "Package mapping failed: $($_.Exception.Message)"
    }
}

Start-MappedApp -MappedApp $mappedApp -BeforeStartApps $beforeStartApps -BeforeShortcuts $beforeShortcuts -PreferredName $pkgName

Start-Sleep -Seconds 30

Stop-NetworkStackCapture
Stop-MitmCapture
Stop-ProcmonCapture
python (Join-Path $helpersDir 'end_rec.py')
Copy-ScreenRecLog -Stem $stem

Write-Log "=== Completed ==="
Stop-Transcript
bcdedit /bootsequence $HostGuid
Restart-Computer -Force
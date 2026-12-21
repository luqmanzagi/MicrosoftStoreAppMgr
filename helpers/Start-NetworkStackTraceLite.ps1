# Start-NetworkStackTrace.ps1
# Record the process, its parent, and the call stack of each TCP connection
# and each UDP send or connect, so a mitmproxy capture can be attributed to
# the application and library that opened it.
#
# logman can enable the TCPIP provider, but logman create trace has no
# stack switch, so it cannot record the caller. This script uses wpr.exe,
# which can. The session is machine-wide and must run elevated.
#
# correlate.py matches mitmproxy's client 4-tuple to a Microsoft-Windows-TCPIP
# connect event, or a UDP destination to a Winsock datagram event, then
# resolves that event's stack against loader events. Process events supply
# the process name, command line, and parent.
# Winsock is limited to datagram sockets and to the events that carry a
# destination address. TCP stream sends stay on the TCPIP connect path.
# UDP port 443 is QUIC and is not one of those events' useful results;
# read_etl.py drops it. A connected QUIC socket's per-packet AfdSend is not
# enabled.
#
# Stop the session with Stop-NetworkStackTrace.ps1 when the test ends.
# In-progress traces go to %TEMP%. That script deletes them after wpr -stop.

# Start-StackTrace.ps1
# Record process, parent, and call stacks for Network (TCP/UDP) and/or Registry
# (value reads and writes) using Windows Performance Recorder (wpr.exe).
#
# Usage:
#   .\Start-StackTrace.ps1                  # Both Network and Registry in one trace (default)
#   .\Start-StackTrace.ps1 -Mode Registry   # Registry reads and writes only
#   .\Start-StackTrace.ps1 -Mode Network   # Network only

#Requires -RunAsAdministrator

param(
    [string]$OutputDirectory,
    [ValidateSet('Network', 'Registry', 'Combined')]
    [string]$Mode = 'Network'
)

$ErrorActionPreference = 'Stop'

if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $env:TEMP 'MicrosoftStoreAppMgr\traces'
} elseif (-not [System.IO.Path]::IsPathRooted($OutputDirectory)) {
    $OutputDirectory = Join-Path (Get-Location).Path $OutputDirectory
}

$wpr = Join-Path $env:SystemRoot 'System32\wpr.exe'
if (-not (Test-Path -LiteralPath $wpr)) {
    throw "wpr.exe was not found at $wpr."
}

$stateDir = Join-Path $env:LOCALAPPDATA 'MicrosoftStoreAppMgr'
$stateFile = Join-Path $stateDir 'stack-trace-state.json'
$profilePath = Join-Path $stateDir 'AppPrivacyTraces.wprp'

$status = & $wpr -status 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) {
    throw "wpr -status failed with exit code ${LASTEXITCODE}: $status"
}
if ($status -notmatch 'WPR is not recording') {
    throw "WPR is already recording. Stop that session before starting a new one.`n$status"
}

New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null

$profileXml = @'
<WindowsPerformanceRecorder Version="1.0" Author="MicrosoftStoreAppMgr">
  <Profiles>
    <!-- Collectors -->
    <SystemCollector Id="SystemCollector_Shared" Name="NT Kernel Logger">
      <BufferSize Value="1024" />
      <Buffers Value="64" />
    </SystemCollector>
    <EventCollector Id="EventCollector_NetworkCallerStacks" Name="NetworkCallerStacks">
      <BufferSize Value="1024" />
      <Buffers Value="128" />
    </EventCollector>
    <EventCollector Id="EventCollector_RegistryTrace" Name="RegistryTraceCollector">
      <BufferSize Value="1024" />
      <Buffers Value="128" />
    </EventCollector>

    <!-- System Provider (Shared by both profiles for PID, Parent PID, CommandLine, and DLL resolution) -->
    <SystemProvider Id="SystemProvider_Base">
      <Keywords>
        <Keyword Value="ProcessThread" />
        <Keyword Value="Loader" />
      </Keywords>
    </SystemProvider>

    <!-- Network Providers -->
    <EventProvider Id="EventProvider_Tcpip" Name="Microsoft-Windows-TCPIP" Level="4" NonPagedMemory="true" Stack="true">
      <Keywords>
        <Keyword Value="0x0000000400000200" />
      </Keywords>
    </EventProvider>
    <EventProvider Id="EventProvider_Udp" Name="Microsoft-Windows-Winsock-AFD" Level="4" Stack="true">
      <Keywords>
        <Keyword Value="0x1" />
      </Keywords>
      <EventFilters FilterIn="true">
        <EventId Value="1007" />
        <EventId Value="1013" />
        <EventId Value="1018" />
        <EventId Value="1021" />
      </EventFilters>
    </EventProvider>

    <EventProvider Id="EventProvider_Registry" Name="Microsoft-Windows-Kernel-Registry" Level="5" NonPagedMemory="true" Stack="false">
      <!-- Captures QueryValueKey, EnumerateValueKey, and QueryMultipleValueKey -->
    <Keywords>
        <Keyword Value="0x3430" />
      </Keywords>
      <StackFilters FilterIn="true">
        <EventId Value="7" />   <!-- QueryValueKey (confirmed in your output) -->
        <EventId Value="9" />   <!-- EnumerateValueKey -->
        <EventId Value="10" />  <!-- QueryMultipleValueKey -->
      </StackFilters>
    </EventProvider>

    <!-- Profile 1: Network Caller Stacks -->
    <Profile Id="NetworkCallerStacks.Verbose.File" Name="NetworkCallerStacks" Description="Process, parent, and call stack of each TCP connection and UDP send" LoggingMode="File" DetailLevel="Verbose">
      <Collectors>
        <SystemCollectorId Value="SystemCollector_Shared">
          <SystemProviderId Value="SystemProvider_Base" />
        </SystemCollectorId>
        <EventCollectorId Value="EventCollector_NetworkCallerStacks">
          <EventProviders>
            <EventProviderId Value="EventProvider_Tcpip" />
            <EventProviderId Value="EventProvider_Udp" />
          </EventProviders>
        </EventCollectorId>
      </Collectors>
      <TraceMergeProperties>
        <TraceMergeProperty Id="NetworkCallerStacksMerge" Name="NetworkCallerStacksMerge">
          <DeletePreMergedTraceFiles Value="true" />
        </TraceMergeProperty>
      </TraceMergeProperties>
    </Profile>

    <!-- Profile 2: Registry value reads and writes -->
    <Profile Id="RegistryTrace.Verbose.File" Name="RegistryTrace" Description="Registry value reads and writes and their caller stacks" LoggingMode="File" DetailLevel="Verbose">
      <Collectors>
        <SystemCollectorId Value="SystemCollector_Shared">
          <SystemProviderId Value="SystemProvider_Base" />
        </SystemCollectorId>
        <EventCollectorId Value="EventCollector_RegistryTrace">
          <EventProviders>
            <EventProviderId Value="EventProvider_Registry" />
          </EventProviders>
        </EventCollectorId>
      </Collectors>
      <TraceMergeProperties>
        <TraceMergeProperty Id="RegistryTraceMerge" Name="RegistryTraceMerge">
          <DeletePreMergedTraceFiles Value="true" />
        </TraceMergeProperty>
      </TraceMergeProperties>
    </Profile>
  </Profiles>
</WindowsPerformanceRecorder>
'@

$utf8 = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($profilePath, $profileXml.Trim(), $utf8)

$startArgs = @()
switch ($Mode) {
    'Network'  { $startArgs += @('-start', "$profilePath!NetworkCallerStacks.Verbose") }
    'Registry' { $startArgs += @('-start', "$profilePath!RegistryTrace.Verbose") }
    'Combined' {
        $startArgs += @('-start', "$profilePath!NetworkCallerStacks.Verbose")
        $startArgs += @('-start', "$profilePath!RegistryTrace.Verbose")
    }
}
$startArgs += @('-filemode', '-recordtempto', $OutputDirectory)

Write-Host "Starting trace (Mode: $Mode)."
Write-Host "  Profile: $profilePath"
Write-Host "  Temp:    $OutputDirectory"

& $wpr @startArgs
if ($LASTEXITCODE -ne 0) {
    throw "wpr -start failed with exit code $LASTEXITCODE."
}

$state = [ordered]@{
    StartedUtc       = [DateTime]::UtcNow.ToString('o')
    Mode             = $Mode
    OutputDirectory  = $OutputDirectory
    ProfilePath      = $profilePath
}
$state | ConvertTo-Json | Set-Content -LiteralPath $stateFile -Encoding utf8

Write-Host ""
Write-Host "Recording ($Mode). Run your stop script when the test ends."
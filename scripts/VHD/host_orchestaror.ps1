$labDir = "D:\MicrosoftStoreAppMgr\scripts\VHD\Lab"
$vhdGuid = "{a69cac4e-ec34-11f1-a605-f589fb4dcd5e}"
$jsonPath = "D:\MicrosoftStoreAppMgr\app_list\apps_manual.json"
$indexFile = "$labDir\next_index.txt"

if (-not (Test-Path $jsonPath)) {
    Write-Host "JSON file not found: $jsonPath"
    exit 1
}

$jsonContent = Get-Content $jsonPath -Raw | ConvertFrom-Json
$apps = @()
if ($jsonContent -is [System.Array]) {
    $apps = @($jsonContent)
} elseif ($jsonContent.itemID) {
    $apps = @($jsonContent)
} else {
    Write-Host "JSON does not contain 'itemID' fields."
    exit 1
}

$index = 0
if (Test-Path $indexFile) {
    $parsed = 0
    if ([int]::TryParse((Get-Content $indexFile -Raw).Trim(), [ref]$parsed) -and $parsed -ge 0) {
        $index = $parsed
    }
}

while ($index -lt $apps.Count -and [string]::IsNullOrWhiteSpace([string]$apps[$index].itemID)) {
    $index++
}

if (-not (Test-Path $labDir)) {
    New-Item -ItemType Directory -Path $labDir | Out-Null
}

if ($index -ge $apps.Count) {
    $index | Set-Content $indexFile
    Remove-Item "$labDir\current_app.txt" -Force -ErrorAction SilentlyContinue
    Write-Host "All winget packages have been installed" -ForegroundColor Green
    exit 0
}

$app = $apps[$index]
$categories = ''
if ($app.categories) { $categories = @($app.categories) -join ';' }
$current = [PSCustomObject]@{
    itemName   = [string]$app.itemName
    itemID     = ([string]$app.itemID).Trim()
    categories = $categories
}

if (Test-Path "C:\VHD\TestSession.vhdx") {
    Remove-Item "C:\VHD\TestSession.vhdx" -Force
}
New-VHD -Path "C:\VHD\TestSession.vhdx" -ParentPath "C:\VHD\Base.vhdx" -Differencing | Out-Null

[System.IO.File]::WriteAllText("$labDir\current_app.txt", ($current | ConvertTo-Json))
($index + 1) | Set-Content $indexFile
Write-Host "Next: $($current.itemName) [$($current.itemID)]"

bcdedit /bootsequence $vhdGuid
Restart-Computer -Force

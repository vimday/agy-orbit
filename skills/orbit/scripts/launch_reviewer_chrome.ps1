param(
    [int]$Port = $(if ($env:ORBIT_CDP_PORT) { [int]$env:ORBIT_CDP_PORT } else { 9222 }),
    [string]$ProfileDir = $(if ($env:ORBIT_PROFILE_DIR) { $env:ORBIT_PROFILE_DIR } else { Join-Path $HOME ".gemini-task-reviewer" })
)

$ErrorActionPreference = "Stop"

function Test-CdpDirect([int]$P) {
    try {
        $handler = New-Object System.Net.Http.HttpClientHandler
        $handler.UseProxy = $false
        $client = New-Object System.Net.Http.HttpClient($handler)
        $client.Timeout = [TimeSpan]::FromSeconds(2)
        $resp = $client.GetAsync("http://127.0.0.1:$P/json/version").GetAwaiter().GetResult()
        $client.Dispose()
        return $resp.IsSuccessStatusCode
    } catch {
        return $false
    }
}

if (Test-CdpDirect -P $Port) {
    Write-Host "Reviewer Chrome is already listening on 127.0.0.1:$Port (direct, proxy bypassed)"
    exit 0
}

$ChromeBin = $env:ORBIT_CHROME_BIN
if (-not $ChromeBin) {
    $candidates = @(
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            $ChromeBin = $c
            break
        }
    }
}

if (-not $ChromeBin) {
    Write-Error "Could not find Chrome or Edge. Set ORBIT_CHROME_BIN."
    exit 1
}

New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null
Start-Process -FilePath $ChromeBin -ArgumentList @(
    "--remote-debugging-port=$Port",
    "--user-data-dir=$ProfileDir",
    "--no-first-run",
    "--no-default-browser-check",
    "https://gemini.google.com/app"
)

for ($i = 0; $i -lt 35; $i++) {
    if (Test-CdpDirect -P $Port) {
        Write-Host "Started Reviewer Chrome on 127.0.0.1:$Port (profile: $ProfileDir)"
        exit 0
    }
    Start-Sleep -Milliseconds 300
}

Write-Error "Chrome started, but CDP port $Port did not respond."
exit 1

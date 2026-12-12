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

$ChromeBin = if ($env:ORBIT_CHROME_BIN) { $env:ORBIT_CHROME_BIN } else { $env:GEMINI_REVIEW_CHROME_BIN }
if (-not $ChromeBin) {
    $candidates = @()
    $winSpecs = @(
        @($env:ProgramFiles, "Google\Chrome\Application\chrome.exe"),
        @(${env:ProgramFiles(x86)}, "Google\Chrome\Application\chrome.exe"),
        @($env:LOCALAPPDATA, "Google\Chrome\Application\chrome.exe"),
        @($env:ProgramFiles, "Microsoft\Edge\Application\msedge.exe"),
        @(${env:ProgramFiles(x86)}, "Microsoft\Edge\Application\msedge.exe"),
        @($env:LOCALAPPDATA, "Microsoft\Edge\Application\msedge.exe"),
        @($env:ProgramFiles, "BraveSoftware\Brave-Browser\Application\brave.exe"),
        @(${env:ProgramFiles(x86)}, "BraveSoftware\Brave-Browser\Application\brave.exe"),
        @($env:LOCALAPPDATA, "BraveSoftware\Brave-Browser\Application\brave.exe")
    )
    foreach ($spec in $winSpecs) {
        if ($spec[0]) {
            $candidates += (Join-Path $spec[0] $spec[1])
        }
    }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            $ChromeBin = $c
            break
        }
    }
}

if (-not $ChromeBin) {
    Write-Error "Could not find Chrome, Edge, or Brave. Set ORBIT_CHROME_BIN."
    exit 1
}

New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null
Start-Process -FilePath $ChromeBin -WindowStyle Normal -ArgumentList @(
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

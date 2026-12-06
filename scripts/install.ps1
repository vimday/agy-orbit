param(
    [switch]$Plugin,
    [string]$AttachRepo = "",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $PSScriptRoot
$SkillSrc = Join-Path $RepoDir "skills\orbit"
$ConfigRoot = if ($env:GEMINI_CONFIG_DIR) { $env:GEMINI_CONFIG_DIR } else { Join-Path $HOME ".gemini\config" }
$SkillDst = Join-Path $ConfigRoot "skills\orbit"
$PluginDst = Join-Path $ConfigRoot "plugins\orbit"

if ($Uninstall) {
    if (Test-Path $SkillDst) { Remove-Item -Recurse -Force $SkillDst }
    if (Test-Path $PluginDst) { Remove-Item -Recurse -Force $PluginDst }
    Write-Host "[OK] Removed Orbit from $ConfigRoot"
    exit 0
}

if ($Plugin) {
    if ((Get-Command agy -ErrorAction SilentlyContinue) -and (-not $env:GEMINI_CONFIG_DIR)) {
        & agy plugin install $RepoDir
        Write-Host "[OK] Installed Orbit plugin via 'agy plugin install'"
    } else {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $PluginDst) | Out-Null
        if (Test-Path $PluginDst) { Remove-Item -Recurse -Force $PluginDst }
        Copy-Item -Recurse -Force $RepoDir $PluginDst
        Write-Host "[OK] Installed Orbit plugin bundle to: $PluginDst"
    }

    $InstalledHooks = Join-Path $PluginDst "hooks.json"
    if (Test-Path $InstalledHooks) {
        $Py3 = Get-Command python3 -ErrorAction SilentlyContinue
        $Py3Real = $Py3 -and ($Py3.Source -notmatch "WindowsApps\\python3\.exe$")
        if (-not $Py3Real) {
            $PyCmd = if (Get-Command python -ErrorAction SilentlyContinue) { "python" } elseif (Get-Command py -ErrorAction SilentlyContinue) { "py -3" } else { "" }
            if ($PyCmd) {
                $HooksJson = Get-Content $InstalledHooks -Raw -Encoding UTF8
                $PatchedHooks = $HooksJson.Replace("python3 ./scripts/orbit_hook.py", "$PyCmd ./scripts/orbit_hook.py")
                Set-Content -Path $InstalledHooks -Value $PatchedHooks -Encoding UTF8 -NoNewline
                Write-Host "[OK] Patched installed hooks.json to use '$PyCmd' on Windows"
            }
        }
    }
} else {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $SkillDst) | Out-Null
    if (Test-Path $SkillDst) { Remove-Item -Recurse -Force $SkillDst }
    Copy-Item -Recurse -Force $SkillSrc $SkillDst
    Write-Host "[OK] Installed /orbit skill to: $SkillDst"
}

if ($AttachRepo) {
    $RepoAbs = (Resolve-Path $AttachRepo).Path
    try {
        $ExcludeRel = (& git -C $RepoAbs rev-parse --git-path info/exclude 2>$null).Trim()
        if ($ExcludeRel) {
            $ExcludeFile = if ([System.IO.Path]::IsPathRooted($ExcludeRel)) { $ExcludeRel } else { Join-Path $RepoAbs $ExcludeRel }
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ExcludeFile) | Out-Null
            if (-not (Test-Path $ExcludeFile)) { New-Item -ItemType File -Path $ExcludeFile | Out-Null }
            $lines = Get-Content $ExcludeFile -ErrorAction SilentlyContinue
            if ($lines -notcontains "/GEMINI.md") {
                Add-Content -Path $ExcludeFile -Value "/GEMINI.md"
            }
            Write-Host "[OK] Registered /GEMINI.md in $ExcludeFile"
        }
    } catch {
        Write-Warning "$RepoAbs is not a git repository; skipping info/exclude."
    }

    $GeminiMd = Join-Path $RepoAbs "GEMINI.md"
    $Marker = "# Antigravity Exclusive: Orbit Co-Pilot Gate"
    $existing = if (Test-Path $GeminiMd) { Get-Content $GeminiMd -Raw } else { "" }
    if ($existing -notmatch [regex]::Escape($Marker)) {
        $block = @"

# Antigravity Exclusive: Orbit Co-Pilot Gate

When completing a coding or research milestone after local checks pass, invoke the `/orbit` skill (`orbit.py --context auto`, without committing or pushing unless explicitly requested by the user):

- `[VERDICT]: PASS_DONE` (exit `0`): Deliver final result to the user.
- `[VERDICT]: PASS_CONTINUE` (exit `20`): Advance automatically to the next milestone in `Next-Step Plan`.
- `[VERDICT]: NEEDS_REVISION` (exit `10`): Verify findings locally, fix valid defects, satisfy `Verification Criteria`, and re-run `/orbit`.
- `[VERDICT]: NEEDS_HUMAN_DECISION` (exit `14`): Halt immediately and present the Decision Brief options to the user.
"@
        Add-Content -Path $GeminiMd -Value $block -Encoding UTF8
        Write-Host "[OK] Wrote zero-push Antigravity-only gate to $GeminiMd"
    }
}

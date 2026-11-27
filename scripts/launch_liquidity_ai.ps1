# One-Click Background Launcher for Liquidity AI
$ErrorActionPreference = 'SilentlyContinue'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (Test-Path "$env:USERPROFILE\.local\bin") {
    $env:PATH = "$env:USERPROFILE\.local\bin;$env:PATH"
}

function Test-HttpOk {
    param([string]$Url, [int]$TimeoutSec = 2)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch {
        return $false
    }
}

# 1. Ensure Ollama is running on 127.0.0.1:11434
if (-not (Test-HttpOk "http://127.0.0.1:11434/api/tags")) {
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 30; $i++) {
        if (Test-HttpOk "http://127.0.0.1:11434/api/tags") { break }
        Start-Sleep -Milliseconds 500
    }
}

# 2. Ensure Liquidity AI GUI (5173) and API (8000) are running
$uiUp = Test-HttpOk "http://127.0.0.1:5173/"
$apiUp = Test-HttpOk "http://127.0.0.1:8000/health"
if (-not ($uiUp -and $apiUp)) {
    $uvCmd = Get-Command "uv" -ErrorAction SilentlyContinue
    $uvPath = if ($uvCmd) { $uvCmd.Source } else { "$env:USERPROFILE\.local\bin\uv.exe" }
    Start-Process -FilePath $uvPath -ArgumentList "run", "jarvis", "gui", "--no-browser" -WorkingDirectory $ProjectRoot -WindowStyle Hidden
    for ($i = 0; $i -lt 60; $i++) {
        if (Test-HttpOk "http://127.0.0.1:5173/") { break }
        Start-Sleep -Milliseconds 500
    }
}

# 3. Open Liquidity AI directly in Google Chrome app mode
$TargetUrl = "http://127.0.0.1:5173/"
$ChromePaths = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
$ChromeExe = $ChromePaths | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($ChromeExe) {
    Start-Process -FilePath $ChromeExe -ArgumentList "--app=$TargetUrl"
} else {
    Start-Process $TargetUrl
}

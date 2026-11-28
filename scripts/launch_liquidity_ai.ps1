# One-Click Background Launcher & Logon Warmup for Liquidity AI
param(
    [switch]$WarmupOnly
)

$ErrorActionPreference = 'SilentlyContinue'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $ProjectRoot -or -not (Test-Path $ProjectRoot)) {
    $ProjectRoot = "C:\Users\itzma\Downloads\Open_jarvis_project"
}

$LogDir = Join-Path $env:USERPROFILE ".openjarvis\logs"
$LogFile = Join-Path $LogDir "launcher.log"
try {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
} catch {}

function Write-LauncherLog {
    param([string]$Message, [string]$Level = "INFO")
    try {
        $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss.fff")
        Add-Content -Path $LogFile -Value "[$ts] [$Level] $Message" -Encoding UTF8
    } catch {}
}

function Resolve-Executable {
    param(
        [string]$Name,
        [string[]]$Candidates
    )
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
        return $cmd.Source
    }
    foreach ($candidate in $Candidates) {
        if ($candidate -and (Test-Path $candidate)) {
            return $candidate
        }
    }
    return $null
}

function Test-HttpOk {
    param([string]$Url, [int]$TimeoutSec = 2)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

Write-LauncherLog "Launcher invoked (WarmupOnly=$WarmupOnly, ProjectRoot=$ProjectRoot)"

$UvBinDir = Join-Path $env:USERPROFILE ".local\bin"
if (Test-Path $UvBinDir) {
    $env:PATH = "$UvBinDir;$env:PATH"
}
$OllamaBinDir = Join-Path $env:LOCALAPPDATA "Programs\Ollama"
if (Test-Path $OllamaBinDir) {
    $env:PATH = "$OllamaBinDir;$env:PATH"
}

$UvExe = Resolve-Executable -Name "uv.exe" -Candidates @(
    (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe")
)
$OllamaExe = Resolve-Executable -Name "ollama.exe" -Candidates @(
    (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"),
    (Join-Path $env:ProgramFiles "Ollama\ollama.exe")
)

Write-LauncherLog "Resolved paths: uv.exe=$UvExe | ollama.exe=$OllamaExe"

$OllamaUrl = "http://127.0.0.1:11434/api/tags"
$BackendModelsUrl = "http://127.0.0.1:8000/v1/models"
$FrontendUrl = "http://127.0.0.1:5173/"

# 1. Ensure Ollama is running on 127.0.0.1:11434
if (-not (Test-HttpOk -Url $OllamaUrl)) {
    if (-not $OllamaExe) {
        Write-LauncherLog "ollama.exe not found in PATH or standard install directories" "ERROR"
    } else {
        Write-LauncherLog "Starting ollama serve (hidden)..."
        try {
            Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden
        } catch {
            Write-LauncherLog "Failed to start ollama serve: $($_.Exception.Message)" "ERROR"
        }
        for ($i = 0; $i -lt 50; $i++) {
            if (Test-HttpOk -Url $OllamaUrl) {
                Write-LauncherLog "Ollama ready on $OllamaUrl"
                break
            }
            Start-Sleep -Milliseconds 400
        }
        if (-not (Test-HttpOk -Url $OllamaUrl)) {
            Write-LauncherLog "Timed out waiting for Ollama on $OllamaUrl" "WARN"
        }
    }
} else {
    Write-LauncherLog "Ollama already reachable on $OllamaUrl"
}

# 2. Ensure BOTH Liquidity AI backend (/v1/models on 8000) and UI (5173) are running
$backendUp = Test-HttpOk -Url $BackendModelsUrl
$frontendUp = Test-HttpOk -Url $FrontendUrl

if (-not ($backendUp -and $frontendUp)) {
    if (-not $UvExe) {
        Write-LauncherLog "uv.exe not found in PATH or $env:USERPROFILE\.local\bin" "ERROR"
    } else {
        Write-LauncherLog "Starting 'uv run jarvis gui --no-browser' in $ProjectRoot (backendUp=$backendUp, frontendUp=$frontendUp)..."
        try {
            Start-Process -FilePath $UvExe -ArgumentList "run", "jarvis", "gui", "--no-browser" -WorkingDirectory $ProjectRoot -WindowStyle Hidden
        } catch {
            Write-LauncherLog "Failed to start jarvis gui: $($_.Exception.Message)" "ERROR"
        }

        # Poll every 400 ms up to 40 seconds (100 iterations) until BOTH 8000/v1/models and 5173/ return 200 OK
        for ($i = 0; $i -lt 100; $i++) {
            $backendUp = Test-HttpOk -Url $BackendModelsUrl
            $frontendUp = Test-HttpOk -Url $FrontendUrl
            if ($backendUp -and $frontendUp) {
                Write-LauncherLog "Both backend ($BackendModelsUrl) and frontend ($FrontendUrl) responded 200 OK after $($i * 400) ms"
                break
            }
            Start-Sleep -Milliseconds 400
        }

        if (-not ($backendUp -and $frontendUp)) {
            Write-LauncherLog "Readiness poll timed out after 40s (backendUp=$backendUp, frontendUp=$frontendUp)" "WARN"
        }
    }
} else {
    Write-LauncherLog "Backend ($BackendModelsUrl) and frontend ($FrontendUrl) already 200 OK"
}

if ($WarmupOnly) {
    # Wait up to 30s on logon warmup so qwen3:8b loads cleanly and pins in RTX 4050 VRAM (keep_alive=-1)
    if (Test-HttpOk -Url $OllamaUrl) {
        Write-LauncherLog "Pinning qwen3:8b into VRAM (keep_alive=-1, num_ctx=4096, num_thread=6)..."
        try {
            $warmupBody = '{"model":"qwen3:8b","prompt":"hi","stream":false,"keep_alive":-1,"options":{"num_ctx":4096,"num_thread":6,"num_predict":1}}'
            Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/generate" -Method Post -ContentType "application/json" -Body $warmupBody -TimeoutSec 30 | Out-Null
            $chatWarmBody = '{"model":"qwen3:8b","messages":[{"role":"system","content":"You are Liquidity AI, a helpful AI assistant running locally on the user''s own hardware. You are not a cloud service, and you are not Claude, ChatGPT, Gemini, or any other branded assistant. If asked who or what you are, identify yourself as Liquidity AI. If the user''s message contains minor speech-to-text typos or phonetic misspellings, silently understand and respond to the intended word without repeating or quoting the broken spelling. Respond helpfully, concisely, and accurately."},{"role":"user","content":"hi"}],"stream":false,"think":false,"keep_alive":-1,"options":{"num_ctx":4096,"num_thread":6,"num_predict":1}}'
            Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/chat" -Method Post -ContentType "application/json" -Body $chatWarmBody -TimeoutSec 30 | Out-Null
            Write-LauncherLog "qwen3:8b pinned in VRAM cleanly."
        } catch {
            Write-LauncherLog "qwen3:8b warmup note: $($_.Exception.Message)" "WARN"
        }
    }
    Write-LauncherLog "WarmupOnly complete; skipping Chrome launch."
    exit 0
}

# Fire-and-forget background 1-token warmup so qwen3:8b stays pinned in VRAM without delaying Chrome window
if (Test-HttpOk -Url $OllamaUrl) {
    Write-LauncherLog "Triggering background 1-token VRAM warmup (keep_alive=-1, num_ctx=4096, num_thread=6)..."
    try {
        $warmupCmd = "try { Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/generate' -Method Post -ContentType 'application/json' -Body '{""model"":""qwen3:8b"",""prompt"":""hi"",""stream"":false,""keep_alive"":-1,""options"":{""num_ctx"":4096,""num_thread"":6,""num_predict"":1}}' -TimeoutSec 30 | Out-Null; Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/chat' -Method Post -ContentType 'application/json' -Body '{""model"":""qwen3:8b"",""messages"":[{""role"":""system"",""content"":""You are Liquidity AI, a helpful AI assistant running locally on the user\u0027s own hardware. Respond helpfully, concisely, and accurately.""},{""role"":""user"",""content"":""hi""}],""stream"":false,""think"":false,""keep_alive"":-1,""options"":{""num_ctx"":4096,""num_thread"":6,""num_predict"":1}}' -TimeoutSec 30 | Out-Null } catch {}"
        Start-Process -FilePath "powershell.exe" -ArgumentList "-NoProfile", "-WindowStyle", "Hidden", "-Command", $warmupCmd -WindowStyle Hidden
    } catch {}
}

# 3. Open Liquidity AI directly in Google Chrome app mode cleanly
$ChromePaths = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
$ChromeExe = $ChromePaths | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($ChromeExe) {
    Write-LauncherLog "Launching Chrome app window: $ChromeExe --app=$FrontendUrl"
    Start-Process -FilePath $ChromeExe -ArgumentList "--app=$FrontendUrl"
} else {
    Write-LauncherLog "Chrome executable not found; falling back to default browser for $FrontendUrl" "WARN"
    Start-Process $FrontendUrl
}

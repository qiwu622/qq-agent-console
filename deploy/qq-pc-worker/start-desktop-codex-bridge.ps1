param(
    [string]$InstallRoot = 'D:\Downloads\qq-codex-bridge'
)

$ErrorActionPreference = 'Stop'
$envPath = Join-Path $InstallRoot 'bridge.env'
$bridgePath = Join-Path $InstallRoot 'desktop_codex_bridge.py'
if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
    throw 'Desktop Codex bridge environment file is missing.'
}
if (-not (Test-Path -LiteralPath $bridgePath -PathType Leaf)) {
    throw 'Desktop Codex bridge program is missing.'
}

$allowed = @(
    'QQ_DESKTOP_BRIDGE_TOKEN',
    'QQ_DESKTOP_BRIDGE_PORT',
    'QQ_DESKTOP_SEARCH_ROOTS',
    'QQ_CODEX_EXE',
    'QQ_PYTHONW_EXE'
)
foreach ($line in Get-Content -LiteralPath $envPath -Encoding UTF8) {
    $value = $line.Trim()
    if (-not $value -or $value.StartsWith('#')) { continue }
    $parts = $value.Split('=', 2)
    if ($parts.Count -ne 2 -or $allowed -notcontains $parts[0]) {
        throw 'Desktop Codex bridge environment file contains an unsupported key.'
    }
    [Environment]::SetEnvironmentVariable($parts[0], $parts[1], 'Process')
}

if ([string]::IsNullOrWhiteSpace($env:QQ_DESKTOP_BRIDGE_TOKEN) -or $env:QQ_DESKTOP_BRIDGE_TOKEN.Length -lt 32) {
    throw 'Desktop Codex bridge token is missing or too short.'
}
$pythonw = $env:QQ_PYTHONW_EXE
if ([string]::IsNullOrWhiteSpace($pythonw)) {
    $pythonw = (Get-Command pythonw.exe -ErrorAction Stop).Source
}
& $pythonw $bridgePath
exit $LASTEXITCODE

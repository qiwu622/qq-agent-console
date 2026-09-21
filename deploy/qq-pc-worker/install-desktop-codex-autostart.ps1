param(
    [string]$Distro = 'Ubuntu',
    [string]$InstallRoot = 'D:\Downloads\qq-codex-bridge',
    [string]$AssetsRoot = $PSScriptRoot
)

$ErrorActionPreference = 'Stop'
$bridgeSource = Join-Path $AssetsRoot 'desktop_codex_bridge.py'
$screenshotSource = Join-Path $AssetsRoot 'capture_screen.ps1'
$starterSource = Join-Path $AssetsRoot 'start-desktop-codex-bridge.ps1'
$environmentFile = Join-Path $InstallRoot 'bridge.env'
foreach ($path in @($bridgeSource, $screenshotSource, $starterSource, $environmentFile)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required desktop bridge file is missing: $path"
    }
}

New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
Copy-Item -LiteralPath $bridgeSource -Destination (Join-Path $InstallRoot 'desktop_codex_bridge.py') -Force
Copy-Item -LiteralPath $screenshotSource -Destination (Join-Path $InstallRoot 'capture_screen.ps1') -Force
Copy-Item -LiteralPath $starterSource -Destination (Join-Path $InstallRoot 'start-desktop-codex-bridge.ps1') -Force

$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$directoryAcl = Get-Acl -LiteralPath $InstallRoot
$currentRules = @($directoryAcl.Access)
$aclIsExclusive = (
    $directoryAcl.AreAccessRulesProtected -and
    $currentRules.Count -eq 1 -and
    $currentRules[0].IdentityReference.Value -eq $account -and
    $currentRules[0].AccessControlType -eq 'Allow' -and
    ($currentRules[0].FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl)
)
if (-not $aclIsExclusive) {
    $directoryAcl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($directoryAcl.Access)) {
        [void]$directoryAcl.RemoveAccessRuleSpecific($rule)
    }
    $directoryAcl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
        $account,
        'FullControl',
        'ContainerInherit,ObjectInherit',
        'None',
        'Allow'
    )))
    Set-Acl -LiteralPath $InstallRoot -AclObject $directoryAcl
}
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

$environment = @{}
foreach ($line in Get-Content -LiteralPath $environmentFile -Encoding UTF8) {
    $parts = $line.Split('=', 2)
    if ($parts.Count -eq 2) { $environment[$parts[0]] = $parts[1] }
}
$pythonw = [string]$environment['QQ_PYTHONW_EXE']
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    throw 'QQ_PYTHONW_EXE does not identify an existing file.'
}
$bridge = Join-Path $InstallRoot 'desktop_codex_bridge.py'
$bridgeAction = New-ScheduledTaskAction `
    -Execute $pythonw `
    -Argument "`"$bridge`""
Register-ScheduledTask `
    -TaskName 'QQ Codex Desktop Bridge' `
    -Description 'Loopback-only bridge for the signed-in Codex desktop app' `
    -Action $bridgeAction `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Force | Out-Null

$wslExe = Join-Path $env:WINDIR 'System32\wsl.exe'
$wslCommand = (
    "`$env:USERPROFILE='$($env:USERPROFILE.Replace("'", "''"))';" +
    "`$env:LOCALAPPDATA='$($env:LOCALAPPDATA.Replace("'", "''"))';" +
    "& '$($wslExe.Replace("'", "''"))' -d '$($Distro.Replace("'", "''"))' --exec /bin/sleep infinity;" +
    "exit `$LASTEXITCODE"
)
$encodedWslCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($wslCommand))
$powerShell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$wslAction = New-ScheduledTaskAction `
    -Execute $powerShell `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand $encodedWslCommand"
Register-ScheduledTask `
    -TaskName 'QQ Codex WSL Bootstrap' `
    -Description 'Start WSL systemd services for QQ Codex after user logon' `
    -Action $wslAction `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Force | Out-Null

Start-ScheduledTask -TaskName 'QQ Codex WSL Bootstrap'
Start-ScheduledTask -TaskName 'QQ Codex Desktop Bridge'
Get-ScheduledTask -TaskName 'QQ Codex Desktop Bridge','QQ Codex WSL Bootstrap' |
    Select-Object TaskName, State

param(
    [Parameter(Mandatory = $true)]
    [string]$OutputPath
)

$ErrorActionPreference = 'Stop'
# CopyFromScreen uses device pixels. A DPI-unaware PowerShell process otherwise
# reports logical screen bounds (1707x1067 on a 2560x1600 screen at 150%).
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class QQCaptureDpi {
    [DllImport("user32.dll", SetLastError = true)]
    public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")]
    public static extern int GetSystemMetrics(int index);
}
'@
$previousDpiContext = [QQCaptureDpi]::SetThreadDpiAwarenessContext([IntPtr](-4))
if ($previousDpiContext -eq [IntPtr]::Zero) {
    throw 'Could not enable physical-pixel desktop capture.'
}
Add-Type -AssemblyName System.Drawing

$bounds = New-Object System.Drawing.Rectangle(
    [QQCaptureDpi]::GetSystemMetrics(76),
    [QQCaptureDpi]::GetSystemMetrics(77),
    [QQCaptureDpi]::GetSystemMetrics(78),
    [QQCaptureDpi]::GetSystemMetrics(79)
)
if ($bounds.Width -le 0 -or $bounds.Height -le 0) {
    throw 'The interactive desktop has no visible screen.'
}

$bitmap = New-Object System.Drawing.Bitmap(
    $bounds.Width,
    $bounds.Height,
    [System.Drawing.Imaging.PixelFormat]::Format24bppRgb
)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$encoderParameters = $null
try {
    $graphics.CopyFromScreen(
        $bounds.Left,
        $bounds.Top,
        0,
        0,
        $bounds.Size,
        [System.Drawing.CopyPixelOperation]::SourceCopy
    )
    $jpegCodec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() |
        Where-Object { $_.MimeType -eq 'image/jpeg' } |
        Select-Object -First 1
    if ($null -eq $jpegCodec) {
        throw 'The JPEG encoder is unavailable.'
    }
    $encoderParameters = New-Object System.Drawing.Imaging.EncoderParameters(1)
    $encoderParameters.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter(
        [System.Drawing.Imaging.Encoder]::Quality,
        [long]78
    )
    $bitmap.Save($OutputPath, $jpegCodec, $encoderParameters)
    Write-Output ("{0}x{1}" -f $bounds.Width, $bounds.Height)
}
finally {
    if ($null -ne $encoderParameters) { $encoderParameters.Dispose() }
    $graphics.Dispose()
    $bitmap.Dispose()
    [void][QQCaptureDpi]::SetThreadDpiAwarenessContext($previousDpiContext)
}

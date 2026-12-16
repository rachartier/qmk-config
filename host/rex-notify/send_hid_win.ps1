param(
    [Parameter(Position = 0)]
    [ValidateSet(0, 1)]
    [int]$State = 0,
    [byte]$Red = 0,
    [byte]$Green = 0,
    [byte]$Blue = 0,
    [string]$Slots = '',
    [int]$VendorId = 0x36B0,
    [int]$ProductId = 0x313C,
    [int]$UsagePage = 0xFF60
)

$ErrorActionPreference = 'Stop'

$hidSource = Get-Content -Raw -Path (Join-Path $PSScriptRoot 'geonix_hid.cs')
Add-Type -TypeDefinition $hidSource

[byte[]]$payload = New-Object byte[] 12
if ($Slots) {
    $parts = $Slots.Split(';')
    if ($parts.Length -ne 4) {
        [Console]::Error.WriteLine("Slots must contain 4 semicolon-separated r,g,b triplets")
        exit 1
    }
    for ($i = 0; $i -lt 4; $i++) {
        $rgb = $parts[$i].Split(',')
        if ($rgb.Length -ne 3) {
            [Console]::Error.WriteLine("Each slot must be r,g,b")
            exit 1
        }
        $payload[$i * 3]     = [byte]$rgb[0]
        $payload[$i * 3 + 1] = [byte]$rgb[1]
        $payload[$i * 3 + 2] = [byte]$rgb[2]
    }
} elseif ($State -eq 1) {
    if ($Red -eq 0 -and $Green -eq 0 -and $Blue -eq 0) {
        $Red = 255
        $Green = 15
        $Blue = 0
    }
    for ($i = 0; $i -lt 4; $i++) {
        $payload[$i * 3]     = $Red
        $payload[$i * 3 + 1] = $Green
        $payload[$i * 3 + 2] = $Blue
    }
}

$rc = [GeonixHidSender]::Send([byte]0x02, $payload, [uint16]$VendorId, [uint16]$ProductId, [uint16]$UsagePage)
if ($rc -eq 2) {
    [Console]::Error.WriteLine(("Geonix Raw HID device (VID 0x{0:X4}, PID 0x{1:X4}, UsagePage 0x{2:X4}) not found" -f $VendorId, $ProductId, $UsagePage))
} elseif ($rc -ne 0) {
    [Console]::Error.WriteLine("Failed to write VIA Raw HID report to Geonix")
}
exit $rc

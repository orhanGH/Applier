param([switch]$Probe, [string]$Binding, [string]$Prompt64)
$ErrorActionPreference = 'Stop'
try {
    Add-Type -Path (Join-Path $PSScriptRoot 'WindowsHello.cs') -ReferencedAssemblies 'System.Windows.Forms.dll','System.Drawing.dll'
    if ($Probe) {
        [Console]::WriteLine([ApplierHello]::Run('', $true))
        exit 0
    }
    if ($Binding -cnotmatch '^[a-f0-9]{64}$' -or -not $Prompt64) { exit 2 }
    $prompt = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Prompt64))
    if ($prompt.Length -gt 550) { exit 2 }
    $result = [ApplierHello]::Run($prompt, $false)
    if ($result -ceq 'Verified') { [Console]::WriteLine("Verified:$Binding"); exit 0 }
    [Console]::WriteLine($result)
    exit 1
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 2
}

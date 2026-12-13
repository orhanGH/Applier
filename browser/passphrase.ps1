param([ValidateSet('Probe','Setup','Confirm')][string]$Mode = 'Probe', [switch]$Synthetic)
$ErrorActionPreference = 'Stop'
try {
    Add-Type -Path (Join-Path $PSScriptRoot 'ApplierPassphrase.cs') -ReferencedAssemblies 'System.Windows.Forms.dll','System.Drawing.dll'
    $prompt = ''
    if ($Mode -ceq 'Confirm') {
        $binding = [Console]::ReadLine()
        $encoded = [Console]::ReadLine()
        if ($binding -cnotmatch '^[a-f0-9]{64}$' -or -not $encoded -or $encoded.Length -gt 140000) {
            [Console]::WriteLine('InvalidRequest')
            exit 2
        }
        $prompt = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
    }
    $progress = [Action[string]]{ param($state)
        [Console]::WriteLine("Event:$state")
        [Console]::Out.Flush()
    }
    $result = [ApplierPassphrase]::Run($Mode, $prompt, $Synthetic.IsPresent, $progress)
    if ($Mode -ceq 'Confirm' -and $result -ceq 'Verified') {
        [Console]::WriteLine("Verified:$binding")
        exit 0
    }
    [Console]::WriteLine($result)
    if ($result -in 'Configured','SetupRequired') { exit 0 }
    exit 1
} catch {
    $kind = $_.Exception.GetBaseException().GetType().Name
    [Console]::WriteLine("Unavailable:$kind")
    exit 2
}

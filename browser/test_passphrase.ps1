$ErrorActionPreference = 'Stop'
$sources = @((Join-Path $PSScriptRoot 'ApplierPassphrase.cs'), (Join-Path $PSScriptRoot 'PassphraseTests.cs'))
Add-Type -Path $sources -ReferencedAssemblies 'System.Windows.Forms.dll','System.Drawing.dll'
[PassphraseTests]::Run()

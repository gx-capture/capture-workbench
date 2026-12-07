# Diagnostic for #532 (never merged): where a PowerShell process started like the
# window helpers spends its first seconds. Each marker goes to standard error;
# the Node driver timestamps them on arrival.
[Console]::Error.WriteLine('PROBE:script-start')
$ErrorActionPreference = 'Stop'
$null = [IO.File]::Exists($env:TEMP)
[Console]::Error.WriteLine('PROBE:dotnet-call-done')
$null = Test-Path -LiteralPath $env:TEMP
[Console]::Error.WriteLine('PROBE:first-cmdlet-done')
$null = Get-Date
[Console]::Error.WriteLine('PROBE:second-module-cmdlet-done')
$null = @{ a = 1 } | ConvertTo-Json -Compress
[Console]::Error.WriteLine('PROBE:third-cmdlet-done')

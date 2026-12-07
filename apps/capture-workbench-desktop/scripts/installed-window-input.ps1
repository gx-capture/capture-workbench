# Native input for the installed QA app's own window, used by
# installed-capture-lifecycle.ts. `activate` brings the app's main window to
# the foreground; `key` sends F5 or Ctrl+R to it.
# The QA app is identified by its PID and process creation time (a FILETIME
# as a decimal string), never by a window title. Input is sent only when the
# foreground window belongs to that process: the process identity is checked
# first, and the foreground window's owner is read as the last operation
# before the keys go out. Each key's down and up events go out in one
# SendInput batch, and the foreground owner is read again right after; if it
# changed, the input may have reached another window and the helper fails so
# that nothing further is sent. Activation itself sends no input.
# Its types (installed-window-input.cs) are compiled once per check run by
# installed-window-helper-compile.ps1, before any window or input; this helper
# only loads that assembly (-HelperTypesAssembly, which the caller accepts only
# inside the check's own root) and fails with helper-types-missing without it.
# Prints one JSON line; never prints paths or command lines.
param(
  [Parameter(Mandatory = $true)][string]$HelperTypesAssembly,
  [Parameter(Mandatory = $true)][int]$AppPid,
  [Parameter(Mandatory = $true)][string]$AppCreatedFileTime,
  [Parameter(Mandatory = $true)][ValidateSet('activate', 'key')][string]$Action,
  [ValidateSet('F5', 'CtrlR')][string]$Key = ''
)
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:script-start')
$ErrorActionPreference = 'Stop'

function Write-Result($value) { $value | ConvertTo-Json -Compress }

if (-not [IO.Path]::IsPathRooted($HelperTypesAssembly) -or -not (Test-Path -LiteralPath $HelperTypesAssembly -PathType Leaf)) {
  Write-Result @{ ok = $false; reason = 'helper-types-missing' }; exit 2
}
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:types-load-start')
Add-Type -LiteralPath $HelperTypesAssembly
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:types-loaded')

$created = [long]::Parse($AppCreatedFileTime, [Globalization.CultureInfo]::InvariantCulture)
if (-not [CaptureWindowInput]::IsProcess([uint32]$AppPid, $created)) {
  Write-Result @{ ok = $false; reason = 'app-process-changed' }; exit 3
}
$handle = (Get-Process -Id $AppPid).MainWindowHandle
if ($handle -eq [IntPtr]::Zero) { Write-Result @{ ok = $false; reason = 'no-main-window' }; exit 2 }
if (-not [CaptureWindowInput]::ForegroundOwnedBy([uint32]$AppPid, $created)) { [CaptureWindowInput]::Activate($handle) }
if (-not [CaptureWindowInput]::ForegroundOwnedBy([uint32]$AppPid, $created)) {
  Write-Result @{ ok = $false; reason = 'foreground-not-owned' }; exit 3
}
if ($Action -eq 'activate') { Write-Result @{ ok = $true; action = 'activate' }; exit 0 }

if (-not $Key) { Write-Result @{ ok = $false; reason = 'key-missing' }; exit 2 }
# F5 alone; Ctrl down, R down, R up, Ctrl up.
$keys = if ($Key -eq 'F5') { [uint16[]]@(0x74) } else { [uint16[]]@(0x11, 0x52) }
$outcome = [CaptureWindowInput]::SendKeys([uint32]$AppPid, $created, $keys)
switch ($outcome) {
  0 { Write-Result @{ ok = $true; action = 'key'; key = $Key; at = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }; exit 0 }
  1 { Write-Result @{ ok = $false; reason = 'foreground-not-owned' }; exit 3 }
  2 { Write-Result @{ ok = $false; reason = 'input-not-inserted' }; exit 4 }
  default { Write-Result @{ ok = $false; reason = 'foreground-changed-during-input' }; exit 4 }
}

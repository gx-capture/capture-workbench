# Native OLE drag and drop of real file paths onto the installed QA app's
# window, used by installed-capture-lifecycle.ts. A drag needs a source window
# that holds the mouse button: this helper shows a small window of its own
# (48 x 48 px, beside the drop point inside the QA app's area), presses the
# left button on it, starts DoDragDrop from it, moves the cursor onto the QA
# app's window and releases the button there. The drop point is the middle of
# the app's client area, 60 % down.
# The QA app is identified by its PID and process creation time (a FILETIME as
# a decimal string). The helper checks that each SetCursorPos succeeded and the
# cursor is where it was put; at the release it also reports whether the cursor
# was at the drop point over the QA app's window (releasedOverApp), which the
# drop claim needs. A person at the machine controls everything outside the
# app, so the helper proves no window ownership before its mouse events.
# The button this helper pressed is always released before it exits: after the
# drop, and on any stop (a step that failed, its own deadline -DeadlineMs, or
# standard input ending or reading "stop"). A stopped drag is first cancelled
# through QueryContinueDrag, so no drop happens.
# Its types (installed-window-drop.cs) are compiled once per check run by
# installed-window-helper-compile.ps1, before any window or input; this helper
# only loads that assembly (-HelperTypesAssembly, which the caller accepts only
# inside the check's own root) and fails with helper-types-missing without it.
# Prints one JSON line with the outcome and a short trace of steps and screen
# points; never prints paths.
param(
  [Parameter(Mandatory = $true)][string]$HelperTypesAssembly,
  [Parameter(Mandatory = $true)][int]$AppPid,
  [Parameter(Mandatory = $true)][string]$AppCreatedFileTime,
  [Parameter(Mandatory = $true)][int]$DeadlineMs,
  [Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)][string[]]$Paths
)
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:script-start')
$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathRooted($HelperTypesAssembly) -or -not (Test-Path -LiteralPath $HelperTypesAssembly -PathType Leaf)) {
  '{"ok":false,"reason":"helper-types-missing"}'; exit 2
}
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:types-load-start')
Add-Type -LiteralPath $HelperTypesAssembly
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:types-loaded')

$created = [long]::Parse($AppCreatedFileTime, [Globalization.CultureInfo]::InvariantCulture)
if (-not [CaptureWindowDrop]::IsProcess([uint32]$AppPid, $created)) { '{"ok":false,"reason":"app-process-changed"}'; exit 3 }
$handle = (Get-Process -Id $AppPid).MainWindowHandle
if ($handle -eq [IntPtr]::Zero) { '{"ok":false,"reason":"no-main-window"}'; exit 2 }
[CaptureWindowDrop]::WatchStandardInput()
$result = [CaptureWindowDrop]::Run($handle, [uint32]$AppPid, $created, [string[]]$Paths, $DeadlineMs)
[pscustomobject]@{
  ok = $result.Ok
  action = 'drop'
  reason = $(if ($result.Ok) { 'none' } else { $result.Outcome })
  outcome = $result.Outcome
  effect = $result.Effect
  count = $result.Count
  pressed = $result.Pressed
  released = $result.Released
  releasedOverApp = $result.ReleasedOverApp
  at = $result.At
  trace = @($result.Trace)
} | ConvertTo-Json -Compress
if (-not $result.Ok) { exit 3 }

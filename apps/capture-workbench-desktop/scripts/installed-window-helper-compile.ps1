# Compiles the C# types of the window helpers (installed-window-input.cs and
# installed-window-drop.cs, next to this file) into one assembly at
# -HelperTypesAssembly. installed-capture-lifecycle.ts runs it once per check
# run, before any window or input, with that path inside the check's own
# directory; installed-window-input.ps1 and installed-window-drop.ps1 then
# only load the assembly. The path must be new: an assembly an earlier run
# left is never reused. The compiler writes its own files in TEMP, which the
# caller sets inside the check.
# Prints one JSON line; never prints paths.
param(
  [Parameter(Mandatory = $true)][string]$HelperTypesAssembly
)
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:script-start')
$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathRooted($HelperTypesAssembly)) { '{"ok":false,"reason":"helper-types-path-not-absolute"}'; exit 2 }
if (Test-Path -LiteralPath $HelperTypesAssembly) { '{"ok":false,"reason":"helper-types-exist"}'; exit 2 }
$sources = @('installed-window-input.cs', 'installed-window-drop.cs') | ForEach-Object { Join-Path $PSScriptRoot $_ }
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:compile-start')
try {
  # The drop helper's types use Windows Forms and System.Drawing.
  Add-Type -LiteralPath $sources -ReferencedAssemblies System.Windows.Forms, System.Drawing -OutputAssembly $HelperTypesAssembly -OutputType Library
} catch {
  # For a person running it by hand; the caller keeps only the JSON line.
  [Console]::Error.WriteLine($_.Exception.Message)
  '{"ok":false,"reason":"compile-failed"}'; exit 3
}
[Console]::Error.WriteLine('WINDOW_HELPER_PHASE:compile-complete')
if (-not (Test-Path -LiteralPath $HelperTypesAssembly -PathType Leaf)) { '{"ok":false,"reason":"compile-failed"}'; exit 3 }
'{"ok":true,"action":"compile"}'

# Run the real renderer without opening a desktop window.
param([switch]$DebugLayer, [switch]$WarpOnly, [string]$Compiler = 'gcc')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$ui = Join-Path $root 'pkg\ui'
$out = [IO.Directory]::CreateDirectory("$root\dist\native-test").FullName
$exe = Join-Path $out 'smoke.exe'
$flags = @('-std=c23','-O2','-static','-DUI_WIN_TEST','-DUI11_SERIAL_WARP_SMOKE','-D_WIN32_WINNT=0x0A00','-DCOBJMACROS',
           '-DWIN32_LEAN_AND_MEAN','-DNOMINMAX','-DUNICODE','-D_UNICODE')
& $Compiler @flags -I "$ui\win" -I "$ui\mac" "$root\tests\upstream\smoke_win.c" `
    "$ui\native\d3d11_win.c" "$ui\win\text_win.c" -o $exe `
    -ld3d11 -ldxgi -ldwrite -lole32 -ldxguid -luuid -luser32 -lgdi32
if ($LASTEXITCODE) { throw 'Blood UI smoke compilation failed' }
$adapters = if ($WarpOnly) { '--warp' } else { '--both' }
$arguments = @('--headless-render', $adapters, '--frames', '60')
if ($DebugLayer) { $arguments += '--debug' }
Write-Host 'Upstream process handle test uses serial WARP. Native regressions use parallel WARP.'
$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$scratch = [IO.Directory]::CreateDirectory((Join-Path $out ([Guid]::NewGuid().ToString('N')))).FullName
Push-Location $scratch
try {
    $env:TEMP = $env:TMP = $scratch
    # Upstream reports the API-independent info queue counter under its
    # original name. Only the displayed label changes for this backend.
    $messages = & $exe @arguments
    $exitCode = $LASTEXITCODE
} finally {
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    Pop-Location
    if (!(Get-ChildItem -LiteralPath $scratch -Force)) { Remove-Item -LiteralPath $scratch }
}
$messages | ForEach-Object { $_.Replace('d3d12_errs=', 'd3d11_errs=') }
if ($exitCode) { throw "Blood UI smoke failed ($exitCode)" }
$priorDebug = $env:BLOOD_UI_D3D11_DEBUG
try {
    if ($DebugLayer) { $env:BLOOD_UI_D3D11_DEBUG = '1' }
    & "$root\tests\native\Test.ps1" -Compiler $Compiler
} finally {
    $env:BLOOD_UI_D3D11_DEBUG = $priorDebug
}

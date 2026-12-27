param([string]$Compiler = 'gcc')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot/../..").Path
$out = Join-Path $root 'dist/native-test'
$win = Join-Path $root 'pkg/ui/win'
$native = Join-Path $root 'pkg/ui/native'
New-Item -ItemType Directory -Force -Path $out | Out-Null
$exe = Join-Path $out 'regression.exe'
if (!(Test-Path "$native/d3d11_shaders.h")) { throw 'Generate pkg/ui/native/d3d11_shaders.h before running native tests.' }
$flags = @('-std=c23','-Wall','-Wextra','-O2','-static','-DUI_WIN_TEST','-D_WIN32_WINNT=0x0A00',
    '-DWIN32_LEAN_AND_MEAN','-DNOMINMAX','-DUNICODE','-D_UNICODE')
& $Compiler @flags -I $win -I $native "$PSScriptRoot/regression.c" "$win/text_win.c" -o $exe `
    -ld3d11 -ldxgi -ldwrite -lole32 -ldxguid -luuid -luser32 -lgdi32
if ($LASTEXITCODE) { throw "Native test compilation failed ($LASTEXITCODE)." }
& $exe
if ($LASTEXITCODE) { throw "Native regression failed ($LASTEXITCODE)." }

# blood-ui-d3d11

A Direct3D 11 renderer for [Blood UI 0.0.22](https://github.com/anomalyco/blood/tree/v0.0.22/pkg/ui) on Windows x64. Keep your existing `ui.Window`, `ui.Scene`, widgets and event handlers. Choose the renderer by selecting the source of the `ui` package.

![A real 2x offscreen frame showing DirectWrite text, a shaded chart, clipped curves, a gradient texture and translucent overlays](docs/scene.png)

The [benchmark scene](benchmarks/scene/main.blood) generates this frame. Its counters are synthetic inputs for drawing tests.

## Try it

Use Blood 0.0.22 with a working Windows C toolchain, Clang and the Windows SDK. The shaders are compiled ahead of time. Building an ordinary app does not run FXC.

```powershell
git clone --branch v0.1.0 https://github.com/vertopolkaLF/blood-ui-d3d11.git
Set-Location blood-ui-d3d11
blood pkg fetch --frozen
blood build counter.main --release -o counter.exe
.\counter.exe
```

The [interactive counter](examples/counter/main.blood) is a normal Blood UI program. The [offscreen example](examples/offscreen/main.blood) writes two PNGs in the current directory without opening a window.

```powershell
blood build offscreen.main --release -o offscreen.exe
.\offscreen.exe
```

## Use it in your app

In a project without an existing `ui` dependency, add the Git package with the native FFI and live layout callback enabled.

```powershell
blood pkg add github:vertopolkaLF/blood-ui-d3d11@v0.1.0 --path pkg/ui --allow-ffi --allow-callback blood_ui_live_relayout_cb
```

For an existing app, change the source of its `ui` dependency in `package.blood`. Keep your app's existing capabilities and other dependencies.

```blood
Package {
    name: "counter"
    entry: "counter.main"
    toolchain: "0.0.22"
    deps: [
        Dep {
            name: "ui"
            source: .Git {
                url: "https://github.com/vertopolkaLF/blood-ui-d3d11.git"
                tag: "v0.1.0"
                path: "pkg/ui"
            }
            allow_ffi: true
            allow_callbacks: ["blood_ui_live_relayout_cb"]
        }
    ]
}
```

Run `blood pkg lock`, review and commit `package.lock`, then use your usual `blood build` command. See the [Blood package guide](https://github.com/anomalyco/blood/blob/0d07ddcf89721ce27cff19f8a346029fc0f28937/docs/guide/packages.md).

**Keep the entire `ui` namespace on one source.** Blood checks namespace ownership. If your app directly imports `ui.app`, use the same Git URL and tag with `path: "pkg/ui/app"` and `allow_ffi: true`. The same rule applies to direct dependencies on `ui.tokens`, `ui.authority`, `ui.doc`, `ui.handoff` and `ui.render_plan`. Indirect dependencies resolve through the package. To return to the standard D3D12 backend, restore `source: .Blood` on those dependencies and regenerate the lock.

## How it works

- Each window has its own surfaces, text state and image IDs. Windows share a device and shader pipeline. Hardware is preferred. WARP provides a software fallback.
- The renderer uses two flip-sequential buffers, DirectComposition where available, and a regular HWND swap chain otherwise. DirectWrite, input, accessibility and window management come from the original Blood host.
- Scene buffers grow with demand. The GPU glyph texture starts at 128 rows for small text workloads and grows to 2048. The CPU font cache belongs to Blood.
- The native code is compiled into the program. No extra renderer process or runtime shader compiler is required.

## Compatibility

This is an independent, Windows-only distribution of the Blood UI package. The public Blood interfaces are preserved. The native host ABI is pinned to one Blood release. The Windows implementation requires [DXGI 1.6](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_6/nn-dxgi1_6-idxgifactory6) and Direct3D feature level 11_0. Test the hardware and drivers you intend to support. The initial checks cover an NVIDIA GeForce RTX 3060 and WARP. Intel, AMD and hybrid laptop configurations still need validation.

After device recovery, replace previously uploaded images using their existing IDs. The renderer reserves those IDs until release. It does not retain a second CPU copy of all image pixels. See [the implementation notes](docs/renderer.md) for readback semantics, synchronization and update instructions.

## Test and measure

```powershell
blood test --release
python -m pip install -r tests/requirements.txt
python tools/check.py
.\tools\TestNative.ps1 -DebugLayer
python tools/check.py --benchmark 4
```

The Python checks use Python 3.10+ and compare actual D3D11 pixels against the pinned D3D12 package. The native suite uses MinGW-w64 GCC with C23 support. Use `-WarpOnly` on machines without a hardware adapter. Install Windows Graphics Tools for `-DebugLayer`. The [benchmark guide](benchmarks/README.md) explains the measurements and their limits.

## License

[MIT](LICENSE). Blood sources and derived work retain the [Anomaly MIT notice](pkg/ui/native/BLOOD-LICENSE.txt). [Source provenance](THIRD-PARTY-NOTICES.md) lists the imported components and verification procedure.

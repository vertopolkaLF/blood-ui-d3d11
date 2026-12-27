# Renderer notes

## Build boundary

Blood 0.0.22 lists the native C sources and Windows link libraries in its `ui` manifest. The [manifest in this repository](../pkg/ui/package.blood) selects `native/d3d11_win.c` and `d3d11.lib`. The compiler resolves normal workspace or Git dependencies. There is no build-time parsing of `d3d12_win.c`, no in-place modification of package caches and no renderer switch at run time.

The supported interface is Blood UI. The C structs, shader layouts and optional compile-time host hooks are private to this revision. A new version of the language may change the ABI even when a widget's API looks the same.

## Device and frame lifetime

[device.h](../pkg/ui/native/device.h) creates a hardware device with a software fallback. Hardware and explicit WARP requests use separate shared generations. The renderer protects operations on its immediate context through `ID3D11Multithread` and groups each draw batch under the context lock. A window owner must serialize calls on its own `UiGpu`. Distinct owners can draw concurrently. Present runs outside the batch lock so re-entrant window messages can make progress.

Each window has its own swap chain, DirectWrite state, dynamic data streams and image slots. The renderer uploads only the used prefixes. Text runs populate a grayscale atlas. Texture growth reloads the required prefix from the CPU cache. Dirty rectangles handle subsequent updates. The full-size CPU atlas and text shaping cache are the standard Blood implementations.

[sync.h](../pkg/ui/native/sync.h) tracks monotonically increasing tokens. A driver may expose Device5 and still decline to create a fence. In that case event queries provide completion. When an old event arrives late the waiter checks the fence value before returning. An offscreen frame on a live window flushes its submission. A headless frame waits for completion before returning to Blood.

If a device is removed, windows can join a newer generation. A failed local render target allocation retries against the healthy device. Re-upload image payloads with `Window.replace_image` after recovery. Logical image ownership outlives the native texture, so freeing an old ID cannot remove an unrelated new image. Release IDs with `Window.release_image` when done.

## Reading frames

| Operation | Result |
| --- | --- |
| `Window.pixel_size()` | Physical dimensions, without allocating a pixel buffer |
| `Window.read_pixels(mut dst)` | Most recent offscreen frame, tightly packed BGRA8 in sRGB order, or zero bytes if unavailable or undersized |
| `Window.screenshot(path)` | Latest rendered frame, whether presented or offscreen, encoded as RGBA PNG |

The swap chain uses two [flip-sequential buffers](https://learn.microsoft.com/en-us/windows/win32/api/dxgi/ne-dxgi-dxgi_swap_effect). On D3D11 the zero slot is the render target after a successful flip. For PNG export the renderer temporarily acquires the preserved previous buffer and releases it after readback. There is no per-present copy into a screenshot texture. Resize and device removal invalidate old frames.

## Diagnostics

Set `BLOOD_UI_FORCE_WARP=1` in a test process to force software rendering, or `BLOOD_UI_D3D11_DEBUG=1` to request the debug layer. A development machine needs Windows Graphics Tools for the second option. Neither setting is needed in a shipped app.

```powershell
.\tools\TestNative.ps1 -WarpOnly
.\tools\TestNative.ps1 -DebugLayer
```

The native tests cover hardware rendering, WARP, odd row pitch, text, alpha, clip coverage, device recovery and DirectComposition resize. The regressions additionally inject late fence signals and view failures, force query wraparound and compare offscreen and presented readback. Tests create no visible windows.

The original Blood smoke suite compares two process-wide handle counts. WARP worker events can appear or disappear between those samples. The smoke binary uses a single WARP worker for this exact comparison. A separate native suite uses normal parallel WARP, checks device creation flags, tracks the latency handles acquired and closed by the renderer, and performs 512 resizes across four swap chains. The shipping package does not enable the test flag.

## Updating the renderer

1. Review the new release's host headers, GPU ABI, UI limits, glyph normalization, layer order and shaders before changing the toolchain and reference lock.
2. Use `python tools/upstream.py --sync` to import the selected runtime sources from a verified reference package. Review the diff and remove obsolete files explicitly. The script does not update derived code or rewrite manifests.
3. Review the files under `pkg/ui/native` and rebuild the shader header using `.\pkg\ui\native\Compile.ps1` with FXC from the Windows SDK. Shader Model 5 bytecode is stored as C arrays. A normal consumer needs neither FXC nor runtime shader compilation.
4. Run `blood test --release`, `blood check`, `blood lint examples/counter examples/offscreen benchmarks/scene` and both native and [pixel comparisons](../benchmarks/README.md). Test a fresh downstream project with the exact Git tag.

The native renderer has an internal `UI11_CUSTOM_HOST` build mode for applications that provide their own image sampler, instance storage or a specialized readback path. The normal package has no application hooks enabled. These internal hooks are outside the public compatibility guarantee.

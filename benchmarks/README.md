# Compare Direct3D 11 and Direct3D 12

Run this from the repository root on Windows with Blood 0.0.22 and Python 3.10+.

```powershell
python -m pip install -r tests/requirements.txt
python tools/check.py --benchmark 4
```

The runner compiles [one scene](scene/main.blood) as a workspace client of this renderer and as a separate client of the original pinned Blood UI package. Both use release mode. It also builds the examples, checks the graphics imports and compares both states of the offscreen counter. No desktop screenshot, input hook or visible window is needed.

The scene renders 800 by 500 logical points at 2x scale. It exercises system fonts, fractional positioning, shadows, rounded borders, clipped vector geometry, a shaded triangle mesh, cubic and quadratic curves, dashes, a generated RGBA texture and a translucent overlay. The values displayed in the scene are deterministic test data.

## Repeat a run without recompiling

```powershell
python benchmarks/compare.py dist/check/scene-d3d12.exe dist/check/scene-d3d11.exe --runs 6 --output dist/check/repeat.json --save-frames dist/check/frames
```

The first argument is the DX12 executable. The runner checks the linked APIs and alternates process order across pairs. It measures the first frame, warms up for 30 frames, then measures 240 cached repaints and 300 full rebuilds. Command-line options `--warmup`, `--repaint` and `--rebuild` change the sample counts. Use `--help` for the complete list.

## Reading the report

- `launch_to_first_ms` spans process creation to the first completed frame notification. Filesystem and driver caches affect it.
- `step_us` measures the Blood scene update, layout and paint work. Cached repaints skip that step.
- `submit_us` is the duration reported by the renderer for recording and submission. `complete_us` covers the wall time of the full headless presentation call, including completion. Their difference includes other CPU work and synchronization, so it is unsuitable as a GPU timestamp.
- `frame_us` includes the scene update and the complete presentation call. Throughput is for an unpaced offscreen loop. It does not predict monitor refresh or input latency.
- Private bytes measure committed memory. USS estimates resident memory unique to the process. Working set includes shared pages. These figures do not measure dedicated VRAM.

The final frame uses a fixed tick regardless of sample count. The report contains per-run timings, CPU measurements, memory samples, SHA-256 digests, pixel comparisons and the aggregate medians. Check the per-run spread on a quiet machine before interpreting small differences.

## What passes

The command checks that both executables carry the benchmark markers and link the expected API. The canonical image at tick 42 must have identical alpha and an absolute difference of at most one level in every RGB channel. The report also shows how many pixels differ and whether the frame digest repeats across runs. The threshold applies to this fixture. Different drivers, font versions, shader compilers and other frames can exhibit different rounding on antialiased edges.

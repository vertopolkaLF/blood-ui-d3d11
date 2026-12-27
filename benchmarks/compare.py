#!/usr/bin/env python3
"""Compare two prebuilt headless Blood UI benchmark binaries (D3D12 vs D3D11).

Example:
    python benchmarks/compare.py path/to/dx12.exe path/to/dx11.exe --runs 3 --output report.json
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

BACKENDS = ("D3D12", "D3D11")
PHASE_METRICS = {
    "repaint": ("submit_us", "complete_us"),
    "rebuild": ("step_us", "submit_us", "complete_us", "frame_us"),
}
MIB = 1024.0 * 1024.0


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def _setup_win32() -> tuple[Any, Any]:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)

    kernel32.QueryProcessCycleTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint64)]
    kernel32.QueryProcessCycleTime.restype = wintypes.BOOL

    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL

    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    return kernel32, psapi


_WIN32 = _setup_win32() if sys.platform == "win32" else None


def _filetime_to_ms(ft: wintypes.FILETIME) -> float:
    ticks = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    return ticks / 10_000.0


def sample_cpu(child: subprocess.Popen[str], ps_proc: Any) -> dict[str, float]:
    if _WIN32 is not None:
        kernel32, _ = _WIN32
        handle = wintypes.HANDLE(int(child._handle))
        cycles = ctypes.c_uint64()
        if not kernel32.QueryProcessCycleTime(handle, ctypes.byref(cycles)):
            raise ctypes.WinError(ctypes.get_last_error())
        creation = wintypes.FILETIME()
        exit_t = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user_t = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_t),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        user_ms = _filetime_to_ms(user_t)
        kernel_ms = _filetime_to_ms(kernel_t)
        return {
            "cpu_ms": user_ms + kernel_ms,
            "user_ms": user_ms,
            "kernel_ms": kernel_ms,
            "cycles": float(cycles.value),
        }
    if ps_proc is not None:
        t = ps_proc.cpu_times()
        return {
            "cpu_ms": (t.user + t.system) * 1000.0,
            "user_ms": t.user * 1000.0,
            "kernel_ms": t.system * 1000.0,
            "cycles": 0.0,
        }
    return {"cpu_ms": 0.0, "user_ms": 0.0, "kernel_ms": 0.0, "cycles": 0.0}


def sample_memory(child: subprocess.Popen[str], ps_proc: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    if _WIN32 is not None:
        _, psapi = _WIN32
        handle = wintypes.HANDLE(int(child._handle))
        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(counters)
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            out["private_mib"] = round(counters.PrivateUsage / MIB, 2)
            out["working_set_mib"] = round(counters.WorkingSetSize / MIB, 2)
            out["peak_working_set_mib"] = round(counters.PeakWorkingSetSize / MIB, 2)
    if ps_proc is not None:
        try:
            full = ps_proc.memory_full_info()
            if hasattr(full, "uss"):
                out["uss_mib"] = round(full.uss / MIB, 2)
            if "private_mib" not in out and hasattr(full, "private"):
                out["private_mib"] = round(full.private / MIB, 2)
            if "working_set_mib" not in out and hasattr(full, "rss"):
                out["working_set_mib"] = round(full.rss / MIB, 2)
        except Exception:
            pass
    return out


def percentile(sorted_vals: list[int], pct: float) -> int:
    n = len(sorted_vals)
    idx = max(0, min(n - 1, math.ceil(n * pct / 100.0) - 1))
    return sorted_vals[idx]


def summarize_samples(values: list[int]) -> dict[str, Any]:
    if not values:
        raise RuntimeError("No timing samples collected")
    ordered = sorted(values)
    n = len(ordered)
    mean_v = statistics.mean(ordered)
    med_v = statistics.median(ordered)
    stdev_v = statistics.stdev(ordered) if n > 1 else 0.0
    return {
        "count": n,
        "min_us": ordered[0],
        "median_us": round(float(med_v), 2),
        "mean_us": round(float(mean_v), 2),
        "p95_us": percentile(ordered, 95.0),
        "p99_us": percentile(ordered, 99.0),
        "max_us": ordered[-1],
        "stdev_us": round(float(stdev_v), 2),
        "over_8ms": sum(v > 8_000 for v in ordered),
        "over_16ms": sum(v > 16_667 for v in ordered),
    }


def detect_backend_hints(binary_bytes: bytes) -> dict[str, bool]:
    lower = binary_bytes.lower()
    return {
        "has_d3d12_dll": b"d3d12.dll" in lower,
        "has_d3d11_dll": b"d3d11.dll" in lower,
        "has_scene_marker": b"blood ui renderer benchmark" in lower,
    }


def validate_binaries(
    dx12_path: Path, dx11_path: Path, allow_same_backend: bool
) -> tuple[dict[str, str], dict[str, dict[str, bool]]]:
    hashes: dict[str, str] = {}
    hints: dict[str, dict[str, bool]] = {}
    for label, path in (("D3D12", dx12_path), ("D3D11", dx11_path)):
        if not path.is_file():
            raise SystemExit(f"Binary not found for {label}: {path}")
        raw = path.read_bytes()
        hashes[label] = hashlib.sha256(raw).hexdigest()
        hints[label] = detect_backend_hints(raw)
        if not hints[label]["has_scene_marker"] or b"phase start rebuild" not in raw:
            raise SystemExit(f"{path.name} is not the headless benchmark. Build scene.main first.")

    if not allow_same_backend:
        h12 = hints["D3D12"]
        h11 = hints["D3D11"]
        if h12["has_d3d11_dll"] and not h12["has_d3d12_dll"] and h11["has_d3d12_dll"] and not h11["has_d3d11_dll"]:
            raise SystemExit(
                "Arguments appear swapped: first binary references d3d11.dll and second references d3d12.dll "
                "(expected: compare.py <dx12.exe> <dx11.exe>)."
            )
        if not h12["has_d3d12_dll"]:
            raise SystemExit(
                f"First binary ({dx12_path.name}) does not appear to reference d3d12.dll "
                "(pass --allow-same-backend to bypass backend import checks)."
            )
        if not h11["has_d3d11_dll"]:
            raise SystemExit(
                f"Second binary ({dx11_path.name}) does not appear to reference d3d11.dll "
                "(pass --allow-same-backend to bypass backend import checks)."
            )
    return hashes, hints


def compare_bgra_frames(a: bytes, b: bytes, width: int, height: int, max_rgb_delta: int) -> dict[str, Any]:
    expected_len = width * height * 4
    if len(a) != expected_len or len(b) != expected_len:
        raise RuntimeError(f"Frame size mismatch: got {len(a)} and {len(b)}, expected {expected_len}")

    total_pixels = width * height
    if a == b:
        return {
            "pixels": total_pixels,
            "changed_pixels": 0,
            "changed_pct": 0.0,
            "alpha_mismatches": 0,
            "max_rgb_delta": 0,
            "mean_abs_rgb_delta": 0.0,
            "tolerance_rgb": max_rgb_delta,
            "passed": True,
        }

    changed = 0
    alpha_mismatches = 0
    worst_rgb = 0
    rgb_delta_sum = 0

    mv_a = memoryview(a)
    mv_b = memoryview(b)
    chunk_bytes = 4096  # Multiple of 4 (1024 pixels)
    for base in range(0, expected_len, chunk_bytes):
        end = min(expected_len, base + chunk_bytes)
        if mv_a[base:end] == mv_b[base:end]:
            continue
        for i in range(base, end, 4):
            db = abs(a[i] - b[i])
            dg = abs(a[i + 1] - b[i + 1])
            dr = abs(a[i + 2] - b[i + 2])
            da = a[i + 3] != b[i + 3]
            if db or dg or dr or da:
                changed += 1
                if da:
                    alpha_mismatches += 1
                px_worst = db if db >= dg else dg
                if dr > px_worst:
                    px_worst = dr
                if px_worst > worst_rgb:
                    worst_rgb = px_worst
                rgb_delta_sum += db + dg + dr

    mean_abs = rgb_delta_sum / (total_pixels * 3.0)
    return {
        "pixels": total_pixels,
        "changed_pixels": changed,
        "changed_pct": round((changed * 100.0) / total_pixels, 4),
        "alpha_mismatches": alpha_mismatches,
        "max_rgb_delta": worst_rgb,
        "mean_abs_rgb_delta": round(mean_abs, 6),
        "tolerance_rgb": max_rgb_delta,
        "passed": alpha_mismatches == 0 and worst_rgb <= max_rgb_delta,
    }


def parse_kv(tokens: list[str]) -> dict[str, str]:
    if len(tokens) % 2 != 0:
        raise ValueError(f"Expected key-value pairs, got: {tokens}")
    return {tokens[i]: tokens[i + 1] for i in range(0, len(tokens), 2)}


def run_single(
    exe_src: Path,
    extra_args: list[str],
    save_png_to: Path | None = None,
) -> tuple[dict[str, Any], bytes, dict[str, dict[str, list[int]]]]:
    with tempfile.TemporaryDirectory(prefix="blood-ui-bench-") as tmp_str:
        tmp = Path(tmp_str)
        exe = tmp / exe_src.name
        shutil.copyfile(exe_src, exe)
        frame_file = tmp / "frame.raw"
        cmd = [str(exe), "--frame", str(frame_file), *extra_args]
        if save_png_to is not None:
            cmd.extend(["--png", str(tmp / "frame.png")])

        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        meta: dict[str, Any] = {}
        first: dict[str, Any] = {}
        phases: dict[str, dict[str, Any]] = {}
        pixel_info: dict[str, Any] = {}
        phase_cpu_start: dict[str, dict[str, float]] = {}
        raw_samples: dict[str, dict[str, list[int]]] = {
            phase: {metric: [] for metric in metrics}
            for phase, metrics in PHASE_METRICS.items()
        }
        stderr_extra: list[str] = []

        t_spawn = time.perf_counter()
        with subprocess.Popen(
            cmd,
            cwd=tmp,
            creationflags=creationflags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as child:
            ps_proc = psutil.Process(child.pid) if psutil is not None else None
            assert child.stderr is not None
            for raw_line in child.stderr:
                line = raw_line.strip()
                if not line:
                    continue
                parts = line.split()
                tag = parts[0]
                if tag == "meta":
                    # meta size W H scale S warmup W repaint P rebuild R
                    if len(parts) >= 12 and parts[1] == "size":
                        meta = {
                            "width": int(parts[2]),
                            "height": int(parts[3]),
                            "scale_milli": int(parts[5]),
                            "warmup_frames": int(parts[7]),
                            "repaint_frames": int(parts[9]),
                            "rebuild_frames": int(parts[11]),
                        }
                elif tag == "first":
                    kv = parse_kv(parts[1:])
                    submit_us = int(kv["submit_us"])
                    complete_us = int(kv["complete_us"])
                    first = {
                        "launch_to_first_ms": round((time.perf_counter() - t_spawn) * 1000.0, 3),
                        "step_us": int(kv["step_us"]),
                        "submit_us": submit_us,
                        "complete_us": complete_us,
                        "tail_us": max(0, complete_us - submit_us),
                        "total_us": int(kv["total_us"]),
                        "memory": sample_memory(child, ps_proc),
                    }
                elif tag == "phase" and len(parts) >= 3:
                    action = parts[1]
                    phase_name = parts[2]
                    kv = parse_kv(parts[3:])
                    if action == "start":
                        phase_cpu_start[phase_name] = sample_cpu(child, ps_proc)
                        phases.setdefault(phase_name, {})["frames"] = int(kv["frames"])
                    elif action == "done":
                        cpu_end = sample_cpu(child, ps_proc)
                        cpu_start = phase_cpu_start.get(phase_name)
                        entry = phases.setdefault(phase_name, {})
                        entry["elapsed_us"] = int(kv["elapsed_us"])
                        entry["elapsed_ms"] = round(int(kv["elapsed_us"]) / 1000.0, 3)
                        if cpu_start is not None:
                            entry["cpu_ms"] = round(cpu_end["cpu_ms"] - cpu_start["cpu_ms"], 3)
                            entry["user_ms"] = round(cpu_end["user_ms"] - cpu_start["user_ms"], 3)
                            entry["kernel_ms"] = round(cpu_end["kernel_ms"] - cpu_start["kernel_ms"], 3)
                            if cpu_end["cycles"] >= cpu_start["cycles"] and cpu_end["cycles"] > 0:
                                entry["cpu_mcycles"] = round((cpu_end["cycles"] - cpu_start["cycles"]) / 1e6, 3)
                        entry["memory"] = sample_memory(child, ps_proc)
                elif tag == "samples" and len(parts) >= 4:
                    phase_name = parts[1]
                    metric_name = parts[2]
                    if phase_name in raw_samples and metric_name in raw_samples[phase_name]:
                        raw_samples[phase_name][metric_name].extend(int(x) for x in parts[3:])
                elif tag == "pixel":
                    kv = parse_kv(parts[1:])
                    pixel_info = {
                        "readback_us": int(kv["readback_us"]),
                        "bytes": int(kv["bytes"]),
                        "non_zero_pixels": int(kv["non_zero"]),
                        "distinct_sample": int(kv["distinct_sample"]),
                        "fnv1a64": kv["fnv1a64"],
                    }
                else:
                    stderr_extra.append(line)

        if child.returncode != 0:
            detail = "\n".join(stderr_extra[-10:])
            raise RuntimeError(f"{exe_src.name} exited with code {child.returncode}\n{detail}".strip())
        if not meta or not first or not pixel_info:
            raise RuntimeError(f"{exe_src.name} produced incomplete telemetry")

        # Validate counts and compute derived completion-tail metrics.
        for phase_name, metrics in PHASE_METRICS.items():
            expected = meta[f"{phase_name}_frames"]
            for metric_name in metrics:
                vals = raw_samples[phase_name][metric_name]
                if len(vals) != expected:
                    raise RuntimeError(
                        f"{exe_src.name} {phase_name}.{metric_name}: expected {expected} samples, got {len(vals)}"
                    )
            subs = raw_samples[phase_name]["submit_us"]
            comps = raw_samples[phase_name]["complete_us"]
            tails = [max(0, c - s) for s, c in zip(subs, comps)]
            raw_samples[phase_name]["tail_us"] = tails

            p_entry = phases[phase_name]
            p_entry["metrics"] = {
                m_name: summarize_samples(vals)
                for m_name, vals in raw_samples[phase_name].items()
            }
            if p_entry["elapsed_us"] > 0:
                p_entry["throughput_fps"] = round(expected * 1_000_000.0 / p_entry["elapsed_us"], 2)

        frame_bytes = frame_file.read_bytes()
        expected_bytes = meta["width"] * meta["height"] * 4
        if len(frame_bytes) != expected_bytes:
            raise RuntimeError(
                f"{exe_src.name} wrote {len(frame_bytes)} frame bytes, expected {expected_bytes}"
            )
        if pixel_info["non_zero_pixels"] == 0 or pixel_info["distinct_sample"] <= 8:
            raise RuntimeError(
                f"{exe_src.name} rendered an empty or flat frame "
                f"(non_zero={pixel_info['non_zero_pixels']}, distinct_sample={pixel_info['distinct_sample']})"
            )
        pixel_info["frame_sha256"] = hashlib.sha256(frame_bytes).hexdigest()

        if save_png_to is not None:
            src_png = tmp / "frame.png"
            if src_png.is_file():
                save_png_to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_png, save_png_to)

        result = {
            "meta": meta,
            "first": first,
            "phases": phases,
            "pixel": pixel_info,
        }
        return result, frame_bytes, raw_samples


def aggregate_backend(
    runs: list[dict[str, Any]],
    pooled_samples: dict[str, dict[str, list[int]]],
) -> dict[str, Any]:
    def med_field(values: list[float]) -> float | None:
        return round(float(statistics.median(values)), 3) if values else None

    first_summary = {
        "launch_to_first_ms_median": med_field([r["first"]["launch_to_first_ms"] for r in runs]),
        "step_us_median": med_field([r["first"]["step_us"] for r in runs]),
        "submit_us_median": med_field([r["first"]["submit_us"] for r in runs]),
        "complete_us_median": med_field([r["first"]["complete_us"] for r in runs]),
        "tail_us_median": med_field([r["first"]["tail_us"] for r in runs]),
        "total_us_median": med_field([r["first"]["total_us"] for r in runs]),
    }

    phases_summary: dict[str, Any] = {}
    for phase_name in ("repaint", "rebuild"):
        p_runs = [r["phases"][phase_name] for r in runs]
        mem_keys = sorted({k for pr in p_runs for k in pr.get("memory", {})})
        mem_summary = {
            k: med_field([pr["memory"][k] for pr in p_runs if k in pr.get("memory", {})])
            for k in mem_keys
        }
        metrics_summary = {
            m_name: summarize_samples(vals)
            for m_name, vals in pooled_samples[phase_name].items()
        }
        run_medians = {
            m_name: [pr["metrics"][m_name]["median_us"] for pr in p_runs]
            for m_name in pooled_samples[phase_name]
        }
        phases_summary[phase_name] = {
            "throughput_fps_median": med_field([pr["throughput_fps"] for pr in p_runs if "throughput_fps" in pr]),
            "elapsed_ms_median": med_field([pr["elapsed_ms"] for pr in p_runs]),
            "cpu_ms_median": med_field([pr["cpu_ms"] for pr in p_runs if "cpu_ms" in pr]),
            "cpu_mcycles_median": med_field([pr["cpu_mcycles"] for pr in p_runs if "cpu_mcycles" in pr]),
            "memory_median": mem_summary,
            "pooled_metrics": metrics_summary,
            "per_run_median_us": run_medians,
        }

    sha_set = sorted({r["pixel"]["frame_sha256"] for r in runs})
    return {
        "first": first_summary,
        "phases": phases_summary,
        "readback_us_median": med_field([r["pixel"]["readback_us"] for r in runs]),
        "frame_sha256_values": sha_set,
        "deterministic_across_runs": len(sha_set) == 1,
    }


def ratio_summary(d3d12_val: float | None, d3d11_val: float | None) -> dict[str, float | None]:
    if d3d12_val is None or d3d11_val is None or d3d12_val == 0:
        return {"d3d12": d3d12_val, "d3d11": d3d11_val, "d3d11_over_d3d12": None, "delta_pct": None}
    ratio = d3d11_val / d3d12_val
    return {
        "d3d12": d3d12_val,
        "d3d11": d3d11_val,
        "d3d11_over_d3d12": round(ratio, 4),
        "delta_pct": round((ratio - 1.0) * 100.0, 2),
    }


def build_comparison_summary(agg: dict[str, dict[str, Any]]) -> dict[str, Any]:
    s12 = agg["D3D12"]
    s11 = agg["D3D11"]
    out: dict[str, Any] = {
        "first": {
            key: ratio_summary(s12["first"][key], s11["first"][key])
            for key in ("launch_to_first_ms_median", "submit_us_median", "complete_us_median", "total_us_median")
        },
        "readback_us_median": ratio_summary(s12["readback_us_median"], s11["readback_us_median"]),
        "phases": {},
    }
    for phase in ("repaint", "rebuild"):
        p12 = s12["phases"][phase]
        p11 = s11["phases"][phase]
        p_cmp: dict[str, Any] = {
            "throughput_fps_median": ratio_summary(p12["throughput_fps_median"], p11["throughput_fps_median"]),
            "cpu_ms_median": ratio_summary(p12["cpu_ms_median"], p11["cpu_ms_median"]),
            "cpu_mcycles_median": ratio_summary(p12["cpu_mcycles_median"], p11["cpu_mcycles_median"]),
            "metrics_median_us": {},
            "metrics_p95_us": {},
            "memory_mib": {},
        }
        for m_name in p12["pooled_metrics"]:
            p_cmp["metrics_median_us"][m_name] = ratio_summary(
                p12["pooled_metrics"][m_name]["median_us"],
                p11["pooled_metrics"][m_name]["median_us"],
            )
            p_cmp["metrics_p95_us"][m_name] = ratio_summary(
                float(p12["pooled_metrics"][m_name]["p95_us"]),
                float(p11["pooled_metrics"][m_name]["p95_us"]),
            )
        for mem_key in sorted(set(p12["memory_median"]) | set(p11["memory_median"])):
            p_cmp["memory_mib"][mem_key] = ratio_summary(
                p12["memory_median"].get(mem_key),
                p11["memory_median"].get(mem_key),
            )
        out["phases"][phase] = p_cmp
    return out


def fmt_ratio(entry: dict[str, float | None]) -> str:
    pct = entry.get("delta_pct")
    if pct is None:
        return "n/a"
    sign = "+" if pct >= 0 else ""
    return f"{sign}{pct:.1f}%"


def print_summary_table(report: dict[str, Any]) -> None:
    agg = report["summary"]
    cmp_data = report["comparison"]
    print("\n=== Pooled Summary (D3D12 vs D3D11) ===")
    print(f"Surface: {report['surface']['width']}x{report['surface']['height']} px "
          f"(scale {report['surface']['scale_milli'] / 1000.0:.2f}x), pairs: {report['runs']}")

    f12, f11 = agg["D3D12"]["first"], agg["D3D11"]["first"]
    print(
        f"Cold first frame : launch {f12['launch_to_first_ms_median']:.2f} vs {f11['launch_to_first_ms_median']:.2f} ms "
        f"({fmt_ratio(cmp_data['first']['launch_to_first_ms_median'])}), "
        f"submit {f12['submit_us_median']:.0f} vs {f11['submit_us_median']:.0f} us, "
        f"complete {f12['complete_us_median']:.0f} vs {f11['complete_us_median']:.0f} us"
    )

    for phase in ("repaint", "rebuild"):
        p12 = agg["D3D12"]["phases"][phase]
        p11 = agg["D3D11"]["phases"][phase]
        pc = cmp_data["phases"][phase]
        print(f"\n[{phase}] throughput: D3D12 {p12['throughput_fps_median']:.1f} fps | "
              f"D3D11 {p11['throughput_fps_median']:.1f} fps ({fmt_ratio(pc['throughput_fps_median'])})")
        print(f"  {'metric':<14} {'D3D12 med/p95 (us)':>22} {'D3D11 med/p95 (us)':>22} {'med delta':>11}")
        for m_name in p12["pooled_metrics"]:
            m12 = p12["pooled_metrics"][m_name]
            m11 = p11["pooled_metrics"][m_name]
            s12 = f"{m12['median_us']:.1f} / {m12['p95_us']}"
            s11 = f"{m11['median_us']:.1f} / {m11['p95_us']}"
            print(f"  {m_name:<14} {s12:>22} {s11:>22} {fmt_ratio(pc['metrics_median_us'][m_name]):>11}")
        mem_parts = []
        for k in ("private_mib", "working_set_mib", "peak_working_set_mib", "uss_mib"):
            if k in pc["memory_mib"]:
                e = pc["memory_mib"][k]
                mem_parts.append(f"{k}={e['d3d12']}/{e['d3d11']} MiB ({fmt_ratio(e)})")
        if mem_parts:
            print("  memory (12/11): " + ", ".join(mem_parts))
        if p12.get("cpu_mcycles_median") is not None and p11.get("cpu_mcycles_median") is not None:
            print(
                f"  CPU           : {p12['cpu_ms_median']:.1f} vs {p11['cpu_ms_median']:.1f} ms, "
                f"{p12['cpu_mcycles_median']:.2f} vs {p11['cpu_mcycles_median']:.2f} Mcycles "
                f"({fmt_ratio(pc['cpu_mcycles_median'])})"
            )

    pix = report["pixel_verification"]
    print(
        f"\nPixel check: passed={pix['all_passed']}, "
        f"D3D12 deterministic={agg['D3D12']['deterministic_across_runs']}, "
        f"D3D11 deterministic={agg['D3D11']['deterministic_across_runs']}, "
        f"worst max_rgb_delta={pix['worst_max_rgb_delta']}, "
        f"alpha_mismatches={pix['total_alpha_mismatches']}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run and compare prebuilt D3D12 and D3D11 Blood UI headless benchmark executables."
    )
    parser.add_argument("dx12", type=Path, help="Path to the D3D12 benchmark executable")
    parser.add_argument("dx11", type=Path, help="Path to the D3D11 benchmark executable")
    parser.add_argument("--runs", type=int, default=3, help="Number of paired AB/BA runs (default: 3)")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("benchmark-report.json"),
        help="Output JSON report path (default: benchmark-report.json)",
    )
    parser.add_argument("--warmup", type=int, default=None, help="Override warmup frame count")
    parser.add_argument("--repaint", type=int, default=None, help="Override cached repaint frame count")
    parser.add_argument("--rebuild", type=int, default=None, help="Override full rebuild frame count")
    parser.add_argument("--settle-ms", type=int, default=None, help="Override inter-phase settle sleep (ms)")
    parser.add_argument(
        "--max-rgb-delta",
        type=int,
        default=1,
        help="Maximum allowed per-channel RGB difference between D3D12 and D3D11 (default: 1)",
    )
    parser.add_argument(
        "--save-frames",
        type=Path,
        default=None,
        help="Optional directory to save pair-1 PNG snapshots for visual inspection",
    )
    parser.add_argument(
        "--allow-same-backend",
        action="store_true",
        help="Skip d3d12.dll / d3d11.dll binary import validation (useful for A/A repeatability checks)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.runs < 1:
        raise SystemExit("--runs must be >= 1")
    for field in ("repaint", "rebuild"):
        count = getattr(args, field)
        if count is not None and count < 1:
            raise SystemExit(f"--{field} must be positive")
    for field in ("warmup", "settle_ms"):
        count = getattr(args, field)
        if count is not None and count < 0:
            raise SystemExit(f"--{field.replace('_', '-')} must be nonnegative")
    if args.max_rgb_delta < 0:
        raise SystemExit("--max-rgb-delta must be >= 0")

    dx12_path = args.dx12.resolve()
    dx11_path = args.dx11.resolve()
    hashes, hints = validate_binaries(dx12_path, dx11_path, args.allow_same_backend)

    extra_args: list[str] = []
    if args.warmup is not None:
        extra_args.extend(["--warmup", str(args.warmup)])
    if args.repaint is not None:
        extra_args.extend(["--repaint", str(args.repaint)])
    if args.rebuild is not None:
        extra_args.extend(["--rebuild", str(args.rebuild)])
    if args.settle_ms is not None:
        extra_args.extend(["--settle-ms", str(args.settle_ms)])

    binaries = {"D3D12": dx12_path, "D3D11": dx11_path}
    pairs: list[dict[str, Any]] = []
    runs_by_backend: dict[str, list[dict[str, Any]]] = {k: [] for k in BACKENDS}
    pooled: dict[str, dict[str, dict[str, list[int]]]] = {
        backend: {
            phase: {metric: [] for metric in (*metrics, "tail_us")}
            for phase, metrics in PHASE_METRICS.items()
        }
        for backend in BACKENDS
    }

    surface_meta: dict[str, Any] | None = None

    for pair_ix in range(args.runs):
        order = list(reversed(BACKENDS)) if (pair_ix % 2 == 1) else list(BACKENDS)
        pair_results: dict[str, Any] = {}
        pair_frames: dict[str, bytes] = {}

        for backend in order:
            png_out = (
                args.save_frames / f"pair1-{backend.lower()}.png"
                if (args.save_frames is not None and pair_ix == 0)
                else None
            )
            res, frame_bytes, samples = run_single(binaries[backend], extra_args, save_png_to=png_out)
            if surface_meta is None:
                surface_meta = res["meta"]
            elif (
                res["meta"]["width"] != surface_meta["width"]
                or res["meta"]["height"] != surface_meta["height"]
            ):
                raise RuntimeError(
                    f"Surface size mismatch across runs: {res['meta']} vs {surface_meta}"
                )

            pair_results[backend] = res
            pair_frames[backend] = frame_bytes
            runs_by_backend[backend].append(res)
            for phase_name, m_dict in samples.items():
                for m_name, vals in m_dict.items():
                    pooled[backend][phase_name][m_name].extend(vals)

            rp = res["phases"]["repaint"]["metrics"]
            rb = res["phases"]["rebuild"]["metrics"]
            mem = res["phases"]["rebuild"].get("memory", {})
            print(
                f"Pair {pair_ix + 1}/{args.runs} {backend:<5} | "
                f"first {res['first']['launch_to_first_ms']:.1f} ms | "
                f"repaint sub/comp {rp['submit_us']['median_us']:.0f}/{rp['complete_us']['median_us']:.0f} us | "
                f"rebuild sub/comp/frm {rb['submit_us']['median_us']:.0f}/"
                f"{rb['complete_us']['median_us']:.0f}/{rb['frame_us']['median_us']:.0f} us | "
                f"priv {mem.get('private_mib', 'n/a')} MiB"
            )

        assert surface_meta is not None
        diff = compare_bgra_frames(
            pair_frames["D3D12"],
            pair_frames["D3D11"],
            surface_meta["width"],
            surface_meta["height"],
            args.max_rgb_delta,
        )
        print(
            f"  pixel diff: {diff['changed_pixels']}/{diff['pixels']} ({diff['changed_pct']}%), "
            f"max RGB delta {diff['max_rgb_delta']}, alpha mismatches {diff['alpha_mismatches']} -> "
            f"{'PASS' if diff['passed'] else 'FAIL'}"
        )
        pairs.append({"pair": pair_ix + 1, "order": order, "results": pair_results, "pixel_diff": diff})

    assert surface_meta is not None
    summary = {backend: aggregate_backend(runs_by_backend[backend], pooled[backend]) for backend in BACKENDS}
    comparison = build_comparison_summary(summary)
    pixel_verification = {
        "all_passed": all(p["pixel_diff"]["passed"] for p in pairs),
        "worst_max_rgb_delta": max(p["pixel_diff"]["max_rgb_delta"] for p in pairs),
        "total_alpha_mismatches": sum(p["pixel_diff"]["alpha_mismatches"] for p in pairs),
        "d3d12_deterministic": summary["D3D12"]["deterministic_across_runs"],
        "d3d11_deterministic": summary["D3D11"]["deterministic_across_runs"],
    }

    report = {
        "schema_version": 1,
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "psutil_available": psutil is not None,
        },
        "runs": args.runs,
        "surface": surface_meta,
        "binaries": {
            "D3D12": {"filename": dx12_path.name, "sha256": hashes["D3D12"], "hints": hints["D3D12"]},
            "D3D11": {"filename": dx11_path.name, "sha256": hashes["D3D11"], "hints": hints["D3D11"]},
        },
        "summary": summary,
        "comparison": comparison,
        "pixel_verification": pixel_verification,
        "pairs": pairs,
    }

    out_path = args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print_summary_table(report)
    print(f"\nReport written to: {out_path}")

    if not pixel_verification["all_passed"]:
        print(
            "ERROR: Pixel verification failed (alpha mismatch or RGB delta exceeds tolerance).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

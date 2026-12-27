"""Build ordinary Blood packages and compare real offscreen pixels on Windows."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pefile
from PIL import Image, ImageChops

from upstream import REFERENCE, ROOT, fetch, verify

OUT = ROOT / "dist" / "check"
APPS = {"offscreen": ROOT / "examples" / "offscreen",
        "counter": ROOT / "examples" / "counter",
        "scene": ROOT / "benchmarks" / "scene"}


def run(*args: str | Path, cwd: Path = ROOT, env: dict | None = None):
    cmd = list(map(str, args))
    result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    for stream, data in ((sys.stdout, result.stdout), (sys.stderr, result.stderr)):
        if data:
            stream.buffer.write(data)
            stream.flush()
    result.check_returncode()


def verify_imports(exe: Path, api: str):
    with pefile.PE(str(exe), fast_load=True) as pe:
        pe.parse_data_directories(directories=[1, 13])
        dlls = {item.dll.decode().lower() for section in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
                for item in getattr(pe, section, ())}
    renderers = dlls & {"d3d11.dll", "d3d12.dll"}
    if renderers != {api + ".dll"} or any(dll.startswith("d3dcompiler_") for dll in dlls):
        raise RuntimeError(f"Unexpected graphics imports for {exe.name}: {sorted(dlls)}")


def package_source(url: str, tag: str, path: str) -> str:
    if not url:
        return ".Blood"
    return (".Git { url: " + json.dumps(url) + ", tag: " + json.dumps(tag) +
            ", path: " + json.dumps(path) + " }")


def external(app: str, exe: Path, url: str = "", tag: str = "", expected: str = ""):
    """Build outside the workspace, using only public source files and package metadata."""
    ui = package_source(url, tag, "pkg/ui")
    runner = package_source(url, tag, "pkg/ui/app")
    caps = "caps: [.Clock, .Env, .Fs, .Stdio]" if app == "scene" else ""
    manifest = f'''Package {{
    name: "{app}"
    entry: "{app}.main"
    toolchain: "0.0.22"
    {caps}
    deps: [
        Dep {{ name: "ui", source: {ui}, allow_ffi: true, allow_callbacks: ["blood_ui_live_relayout_cb"] }}
        Dep {{ name: "ui.app", source: {runner}, allow_ffi: true }}
    ]
}}
'''
    with tempfile.TemporaryDirectory(prefix="blood-ui-consumer-") as temp:
        client = Path(temp)
        shutil.copyfile(APPS[app] / "main.blood", client / "main.blood")
        (client / "package.blood").write_text(manifest, encoding="utf-8")
        env = os.environ.copy()
        if url:
            if Path(url).is_absolute():
                env["BLOOD_PKG_ALLOW_LOCAL"] = "1"
            run("blood", "pkg", "lock", cwd=client, env=env)
            if expected:
                lock = (client / "package.lock").read_text()
                packages = [block for block in re.findall(r"LockedDep\s*\{([^}]*)\}", lock)
                            if re.search(r'name: "ui(?:[.][\w.]+)?"', block)]
                if not packages or any(f'commit: "{expected}"' not in block for block in packages):
                    raise RuntimeError("The package manager resolved an unexpected UI revision.")
        else:
            shutil.copyfile(REFERENCE / "package.lock", client / "package.lock")
        run("blood", "pkg", "fetch", "--frozen", cwd=client, env=env)
        run("blood", "build", f"{app}.main", "--release", "-o", exe, cwd=client, env=env)
        verify_imports(exe, "d3d11" if url else "d3d12")


def build(app: str, name: str) -> Path:
    exe = OUT / f"{app}-{name}.exe"
    if name == "d3d12":
        external(app, exe)
    else:
        run("blood", "build", f"{app}.main", "--release", "-o", exe)
        verify_imports(exe, "d3d11")
    return exe


def frames(exe: Path) -> list[Image.Image]:
    # Only the two-state headless example is executed here.
    folder = OUT / exe.stem
    folder.mkdir(exist_ok=True)
    paths = [folder / f"counter-{i}.png" for i in (0, 1)]
    for path in paths:
        path.unlink(missing_ok=True)
    run(exe, cwd=folder)
    images = []
    for path in paths:
        with Image.open(path) as image:
            if image.size != (320, 160) or len(image.getcolors(256 * 1024) or ()) < 16:
                raise RuntimeError(f"Empty or invalid frame: {path}")
            images.append(image.convert("RGBA"))
    if images[0].tobytes() == images[1].tobytes():
        raise RuntimeError(f"{exe.name} produced identical counter states")
    return images


def compare(ref: list[Image.Image], actual: list[Image.Image], name: str, tolerance: int):
    for i, (left, right) in enumerate(zip(ref, actual, strict=True)):
        diff = ImageChops.difference(left, right)
        maxima = [high for low, high in diff.getextrema()]
        print(f"{name}, state {i}, maximum channel deltas {maxima}", flush=True)
        if max(maxima[:3]) > tolerance or maxima[3]:
            raise RuntimeError(f"Frame mismatch in {name}, state {i}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", type=int, default=0, metavar="PAIRS")
    parser.add_argument("--git-url", help="also test an installed Git dependency in a clean project")
    parser.add_argument("--tag", default="v0.1.0")
    parser.add_argument("--expect-commit", default="")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.benchmark < 0:
        parser.error("Use a positive pair count for the benchmark.")
    if args.offline:
        os.environ["BLOOD_OFFLINE"] = "1"
    if os.name != "nt":
        parser.error("This renderer targets Windows.")
    OUT.mkdir(exist_ok=True, parents=True)
    run("blood", "pkg", "fetch", "--frozen")
    with tempfile.TemporaryDirectory(prefix="blood-ui-reference-") as temp:
        verify(fetch(Path(temp), args.offline), sync=False)
    build("counter", "d3d11")
    current = frames(build("offscreen", "d3d11"))
    baseline = frames(build("offscreen", "d3d12"))
    compare(baseline, current, "D3D12 vs D3D11", 1)
    if args.git_url:
        external("offscreen", OUT / "installed.exe", args.git_url, args.tag, args.expect_commit)
        compare(current, frames(OUT / "installed.exe"), "workspace vs installed package", 0)
    if args.benchmark:
        dx12 = build("scene", "d3d12")
        dx11 = build("scene", "d3d11")
        run(sys.executable, ROOT / "benchmarks" / "compare.py", dx12, dx11,
            "--runs", str(args.benchmark), "--output", OUT / "benchmark.json",
            "--save-frames", OUT / "frames")
    print("PASS Blood UI renderer checks", flush=True)


if __name__ == "__main__":
    main()

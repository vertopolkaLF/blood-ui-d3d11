"""Verify the original Blood sources against the frozen reference package.

The compiler only permits a single source for the ui.* namespace. A release
therefore includes the runtime, its five kernels and the optional app runner.
No source text is transformed on the way in. Updating is an explicit operation.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "tests" / "reference"
UI = ROOT / "pkg" / "ui"
KERNELS = ("app", "authority", "doc", "handoff", "render_plan", "tokens")
WIN_SOURCES = ("dwrite_c.h", "ui_win.h", "shell_win.c", "text_win.c", "uia_win.c")


def fetch(folder: Path, offline: bool = False) -> dict[str, Path]:
    """Resolve and hash-check the original release with Blood's own package manager."""
    shutil.copyfile(REFERENCE / "package.blood.in", folder / "package.blood")
    shutil.copyfile(REFERENCE / "package.lock", folder / "package.lock")
    cmd = ["blood", "pkg", "fetch", "--frozen"]
    if offline:
        cmd.append("--offline")
    subprocess.run(cmd, cwd=folder, check=True)
    packages = {}
    for block in re.findall(r"LockedDep\s*\{([^}]*)\}", (folder / "package.lock").read_text()):
        name = re.search(r'\bname: "([\w.]+)"', block)[1]
        digest = re.search(r'hash: "blake3:([a-f0-9]{64})"', block)[1]
        packages[name] = folder / ".blood" / "pkgs" / digest
    return packages


def files(packages: dict[str, Path]):
    ui = packages["ui"]
    for f in ui.rglob("*.blood"):
        if f.name != "package.blood" and not f.name.endswith("_tests.blood"):
            yield f, UI / "blood" / f.relative_to(ui)
    for f in ui.glob("*.h"):
        yield f, UI / f.name
    for name in ("mac/ui_types.h", "linux/wayland_stubs.c", *("win/" + f for f in WIN_SOURCES)):
        yield ui / name, UI / name
    for child in KERNELS:
        src = packages["ui." + child]
        for f in src.rglob("*.blood"):
            if f.name != "package.blood" and not f.name.endswith("_tests.blood"):
                yield f, UI / child / f.relative_to(src)
    yield ui / "win" / "smoke_win.c", ROOT / "tests" / "upstream" / "smoke_win.c"


def verify(packages: dict[str, Path], sync: bool):
    paths = set()
    errors = []
    for src, dst in files(packages):
        if sync:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        if not dst.is_file() or dst.read_bytes() != src.read_bytes():
            errors.append(f"Missing or modified: {dst.relative_to(ROOT)}")
        paths.add(dst)
    for folder in ("blood", "win", "linux", "mac", *KERNELS):
        for item in (UI / folder).rglob("*"):
            if item.is_file() and item.name != "package.blood" and item not in paths:
                errors.append(f"Unexpected: {item.relative_to(ROOT)}")
    for item in UI.glob("*.h"):
        if item not in paths:
            errors.append(f"Unexpected: {item.relative_to(ROOT)}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Verified {len(paths)} upstream files, byte for byte.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sync", action="store_true", help="overwrite the vendored source files")
    parser.add_argument("--offline", action="store_true", help="use the local Blood cache only")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ui-upstream-") as temp:
        verify(fetch(Path(temp), args.offline), args.sync)

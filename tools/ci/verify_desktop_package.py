"""Check required files in a packaged MaaLYSK desktop release."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


def verify_package(root: Path, platform: str, arch: str) -> None:
    runtime_os, library, interpreter = {
        "win": ("win", "MaaFramework.dll", "python/python.exe"),
        "macos": ("osx", "libMaaFramework.dylib", "python/bin/python3"),
        "linux": ("linux", "libMaaFramework.so", None),
    }[platform]
    runtime_arch = {"aarch64": "arm64", "x86_64": "x64"}[arch]
    native = Path("runtimes") / f"{runtime_os}-{runtime_arch}" / "native"
    suffix = ".exe" if platform == "win" else ""
    executables = [Path(f"MaaLYSK{suffix}")]
    # MaaPiCli is distributed separately and is optional in MFAA packages.
    cli = native / f"MaaPiCli{suffix}"
    if (root / cli).exists() or (root / cli).is_symlink():
        executables.append(cli)
    if interpreter:
        executables.append(Path(interpreter))

    interface = json.loads((root / "interface.json").read_text(encoding="utf-8"))
    required = [
        *executables,
        native / library,
        Path("agent/main.py"),
        Path("requirements.txt"),
        *(Path(task) for task in interface["import"]),
    ]
    for path in required:
        target = root / path
        if not target.resolve().is_relative_to(root) or not target.is_file():
            raise SystemExit(f"Missing file in {platform}-{arch} package: {path}")

    if platform != "win":
        for path in executables:
            if not os.access(root / path, os.X_OK):
                raise SystemExit(f"Missing execute permission in {platform}-{arch} package: {path}")


if __name__ == "__main__":
    archive, platform, arch = sys.argv[1:]
    with tempfile.TemporaryDirectory() as directory:
        shutil.unpack_archive(archive, directory)
        verify_package(Path(directory).resolve(), platform, arch)
    print(f"Verified {archive}")

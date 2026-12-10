"""Build the native macOS widget helper with the installed Xcode toolchain."""
import argparse
import json
import os
import platform
import plistlib
import subprocess
import tempfile
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[1] / "native/macos"


def normalize_mac_arch(raw: str | None) -> str:
    value = (raw or platform.machine()).strip().lower()
    if value in ("arm64", "aarch64"):
        return "arm64"
    if value in ("x64", "x86_64", "amd64"):
        return "x86_64"
    raise ValueError(f"unsupported macOS arch: {raw!r} (expected arm64 or x64)")


def build(output: Path, *, packaged: bool = False, arch: str | None = None) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    clang_arch = normalize_mac_arch(arch)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        binary = Path(stage) / "Neos75Helper"
        target = f"{clang_arch}-apple-macos12.0"
        ring = Path(stage) / "AudioRing.o"
        subprocess.run(["xcrun", "clang", "-O2", "-Werror", "-target", target, "-c", NATIVE / "AudioRing.c",
                        "-o", ring], check=True)
        jobs = str(max(1, os.cpu_count() or 1))
        cmd = ["xcrun", "swiftc", "-O", "-warnings-as-errors", "-num-threads", jobs,
               "-target", target,
               "-module-cache-path", str(Path(tempfile.gettempdir()) / f"neos75-swift-modules-{clang_arch}"),
               "-import-objc-header", NATIVE / "AudioRing.h", *sorted(NATIVE.glob("*.swift")), ring]
        # Packaged helpers omit an embedded __info_plist so macOS TCC attributes them cleanly
        # to the enclosing Neos75Screen.app bundle rather than a mismatched child bundle ID.
        if not packaged:
            pkg = json.loads((NATIVE.parents[1] / "app/package.json").read_text())["build"]
            plist = Path(stage) / "Info.plist"
            plist.write_bytes(plistlib.dumps({"CFBundleIdentifier": pkg["appId"],
                                              "CFBundleName": "Neos75Helper", **pkg["mac"]["extendInfo"]}))
            cmd.extend(["-Xlinker", "-sectcreate", "-Xlinker", "__TEXT", "-Xlinker", "__info_plist",
                        "-Xlinker", plist])
        cmd.extend(["-o", binary])
        subprocess.run(cmd, check=True)
        if not os.access(binary, os.X_OK):
            raise RuntimeError(f"missing executable: {binary}")
        lipo_archs = subprocess.check_output(["lipo", "-archs", str(binary)], text=True).split()
        if clang_arch not in lipo_archs:
            raise RuntimeError(f"built helper {binary} has archs {lipo_archs}, expected {clang_arch}")
        binary.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=NATIVE / "build/Neos75Helper")
    parser.add_argument("--arch", choices=("arm64", "x64", "x86_64"),
                        help="target macOS CPU architecture (default: host architecture)")
    parser.add_argument("--packaged", action="store_true",
                        help="omit embedded Info.plist so the bundled helper inherits the parent .app TCC identity")
    args = parser.parse_args()
    build(args.output, packaged=args.packaged, arch=args.arch)

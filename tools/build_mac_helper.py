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


def build(output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        binary = Path(stage) / "Neos75Helper"
        target = f"{platform.machine()}-apple-macos12.0"
        ring = Path(stage) / "AudioRing.o"
        subprocess.run(["xcrun", "clang", "-O2", "-Werror", "-target", target, "-c", NATIVE / "AudioRing.c",
                        "-o", ring], check=True)
        # Development runs outside the Electron bundle need an identity and usage descriptions too.
        mac_info = json.loads((NATIVE.parents[1] / "app/package.json").read_text())["build"]["mac"]["extendInfo"]
        plist = Path(stage) / "Info.plist"
        plist.write_bytes(plistlib.dumps({"CFBundleIdentifier": "io.github.tsukumi233.neos75screen.helper",
                                          "CFBundleName": "Neos75Helper", **mac_info}))
        subprocess.run(["xcrun", "swiftc", "-O", "-warnings-as-errors",
                        "-target", target,
                        "-module-cache-path", str(Path(tempfile.gettempdir()) / "neos75-swift-modules"),
                        "-import-objc-header", NATIVE / "AudioRing.h", *sorted(NATIVE.glob("*.swift")), ring,
                        "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT", "-Xlinker", "__info_plist",
                        "-Xlinker", plist, "-o", binary], check=True)
        if not os.access(binary, os.X_OK):
            raise RuntimeError(f"missing executable: {binary}")
        binary.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=NATIVE / "build/Neos75Helper")
    build(parser.parse_args().output)

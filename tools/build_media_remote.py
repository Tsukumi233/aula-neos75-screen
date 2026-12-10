"""Build the vendored MediaRemoteAdapter (BSD-3-Clause, native/macos/media-remote) with clang.

The adapter is only ever loaded by /usr/bin/perl; it is not linked into the Swift helper.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "native/macos/media-remote"
FRAMEWORK = "MediaRemoteAdapter.framework"
TEST_CLIENT = "MediaRemoteAdapterTestClient"
BUNDLE_ID = "com.vandenbe.MediaRemoteAdapter"
MIN_MACOS = "11.0"
ARCHS = ("arm64", "x86_64")

ADAPTER_SOURCES = [
    "src/adapter/commands.m", "src/adapter/env.m", "src/adapter/get.m", "src/adapter/globals.m",
    "src/adapter/keys.m", "src/adapter/now_playing.m", "src/adapter/repeat.m", "src/adapter/seek.m",
    "src/adapter/send.m", "src/adapter/shuffle.m", "src/adapter/speed.m", "src/adapter/stream.m",
    "src/adapter/test.m", "src/private/MediaRemote.m", "src/utility/Debounce.m", "src/utility/helpers.m",
]
TEST_SOURCES = ["src/test/main.m", "src/test/NowPlayingTest.m"]


def version() -> str:
    return (SOURCE / "VERSION").read_text(encoding="utf-8").strip()


def framework_plist(short_version: str) -> bytes:
    return plistlib.dumps({
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": "MediaRemoteAdapter",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": "MediaRemoteAdapter",
        "CFBundlePackageType": "FMWK",
        "CFBundleShortVersionString": short_version,
        "CFBundleVersion": short_version,
    })


def _compile_objc_parallel(sources: list[str], obj_dir: Path, extra_flags: list[str]) -> list[Path]:
    obj_dir.mkdir(parents=True, exist_ok=True)
    jobs = max(1, os.cpu_count() or 1)

    def _compile_one(idx_src: tuple[int, str]) -> Path:
        idx, rel = idx_src
        out = obj_dir / f"{idx:02d}_{Path(rel).stem}.o"
        cmd = ["xcrun", "clang", "-O2", "-fobjc-arc", "-mmacosx-version-min=" + MIN_MACOS]
        for arch in ARCHS:
            cmd += ["-arch", arch]
        cmd += [*extra_flags, "-c", str(SOURCE / rel), "-o", str(out)]
        subprocess.run(cmd, check=True)
        return out

    with ThreadPoolExecutor(max_workers=min(jobs, max(1, len(sources)))) as pool:
        return list(pool.map(_compile_one, enumerate(sources)))


def build_framework(stage: Path, short_version: str) -> Path:
    bundle = stage / FRAMEWORK
    version_dir = bundle / "Versions/A"
    (version_dir / "Headers").mkdir(parents=True)
    (version_dir / "Resources").mkdir(parents=True)
    binary = version_dir / "MediaRemoteAdapter"
    objs = _compile_objc_parallel(
        ADAPTER_SOURCES,
        stage / "_obj_framework",
        ["-fvisibility=default", "-I" + str(SOURCE / "include"), "-I" + str(SOURCE / "src")],
    )
    command = ["xcrun", "clang", "-dynamiclib", "-O2", "-fobjc-arc", "-fvisibility=default",
               "-mmacosx-version-min=" + MIN_MACOS]
    for arch in ARCHS:
        command += ["-arch", arch]
    command += [
        "-install_name", "@rpath/" + FRAMEWORK + "/Versions/A/MediaRemoteAdapter",
        "-current_version", short_version, "-compatibility_version", "1.0",
        "-framework", "Foundation", "-framework", "AppKit", "-framework", "UniformTypeIdentifiers",
        *[str(o) for o in objs],
        "-o", str(binary),
    ]
    subprocess.run(command, check=True)
    (version_dir / "Headers/MediaRemoteAdapter.h").write_bytes((SOURCE / "include/MediaRemoteAdapter.h").read_bytes())
    (version_dir / "Resources/Info.plist").write_bytes(framework_plist(short_version))
    (bundle / "Versions/Current").symlink_to("A")
    (bundle / "MediaRemoteAdapter").symlink_to("Versions/Current/MediaRemoteAdapter")
    (bundle / "Resources").symlink_to("Versions/Current/Resources")
    (bundle / "Headers").symlink_to("Versions/Current/Headers")
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(bundle)], check=True)
    return bundle


def build_test_client(stage: Path) -> Path:
    binary = stage / TEST_CLIENT
    objs = _compile_objc_parallel(
        TEST_SOURCES,
        stage / "_obj_client",
        ["-Wno-gnu-folding-constant", "-I" + str(SOURCE / "src/test")],
    )
    command = ["xcrun", "clang", "-O2", "-fobjc-arc", "-mmacosx-version-min=" + MIN_MACOS]
    for arch in ARCHS:
        command += ["-arch", arch]
    command += ["-framework", "Foundation", "-framework", "MediaPlayer",
                *[str(o) for o in objs], "-o", str(binary)]
    subprocess.run(command, check=True)
    return binary


def build(output: Path) -> None:
    short_version = version()
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage_name:
        stage = Path(stage_name)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_fw = pool.submit(build_framework, stage, short_version)
            f_cli = pool.submit(build_test_client, stage)
            f_fw.result()
            f_cli.result()
        shutil.rmtree(stage / "_obj_framework", ignore_errors=True)
        shutil.rmtree(stage / "_obj_client", ignore_errors=True)
        script = stage / "mediaremote-adapter.pl"
        script.write_bytes((SOURCE / "bin/mediaremote-adapter.pl").read_bytes())
        script.chmod(0o755)
        (stage / "VERSION").write_text(short_version + "\n", encoding="utf-8")
        if output.exists():
            shutil.rmtree(output)
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "native/macos/build/media-remote")
    build(parser.parse_args().output)

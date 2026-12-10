"""Build the Windows installer or Apple Silicon DMG and ZIP into app/dist.

The installed app carries everything it needs, so it runs without this repository, a Python install or
Node.js:

  resources/python/        Python (the official embeddable build, same version as sdk/.venv) with the SDK and
                           the widget dependencies (psutil, media info; audio spectrum uses stdlib WASAPI + FFT)
  resources/design/        the pages: design/neos, design/widgets, design/custom, the official artwork
                           (design/official/jpg) and offline theme fonts (design/vendor)
  resources/sdk/tests/     fake_device.py (the demo mode's simulated screen)
  resources/skill/         the agent skill (.claude/skills/neos75-screen + API.md), for the app's "复制提示词"
  resources/build-info.json  version and build time

Pages are rendered in the system Chrome or Edge, driven over DevTools (sdk live/cdp.py; no Playwright).
The installer is per-user (no administrator rights), into %LOCALAPPDATA%\\Programs, with Start menu and
desktop shortcuts and an uninstaller; settings in %APPDATA%\\neos75screen are kept on uninstall.

The built installer bundles the official artwork unpacked locally (app/dist stays out of git).

Usage: sdk\\.venv\\Scripts\\python tools\\build_app.py [--stage-only | --smoke-only [DIR]]
"""
from __future__ import annotations

import argparse
import base64
import configparser
import datetime as dt
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware"))
import make_patch

APP = ROOT / "app"
BUILD = APP / "build"
RES = BUILD / "resources"
CACHE = BUILD / "cache"
MAC = sys.platform == "darwin"
VENV_PY = ROOT / "sdk" / ".venv" / ("bin/python" if MAC else "Scripts/python.exe")
MAC_RUNTIME = "cpython-3.12.13-macos-aarch64-none"  # uv verifies the python-build-standalone download

DESIGN = [  # (source under design/, ignored names)
    ("neos", []),
    ("widgets", ["_prof", "out", "src", "render.py"]),
    ("custom", []),
    ("official/jpg", []),
    ("vendor/misans", []),
    ("vendor/fonts", []),
]
IMPORTS = ("neos75screen.service.server, neos75screen.live.runner, neos75screen.live.cdp, "
           "neos75screen.live._spectrum, hid, PIL, psutil, winrt.windows.media.control, usb, libusb_package")
FLASHER_PACKAGES = ("pyusb==1.3.1", "libusb-package==1.0.30.0", "importlib_resources==7.1.0")
FLASHER_FILES = (
    ("firmware/make_patch.py", "flasher/firmware/make_patch.py"),
    ("firmware/runtime.c", "flasher/firmware/runtime.c"),
    ("firmware/runtime.ld", "flasher/firmware/runtime.ld"),
    ("tools/dfu_ops.py", "flasher/tools/dfu_ops.py"),
    ("tools/flash.py", "flasher/tools/flash.py"),
    ("tools/enter_dfu.py", "flasher/tools/enter_dfu.py"),
    ("tools/patch_screen.py", "flasher/tools/patch_screen.py"),
)
ZADIG_FILENAME = "zadig-2.9.exe"
ZADIG_URL = "https://github.com/pbatard/libwdi/releases/download/v1.5.1/zadig-2.9.exe"
ZADIG_SHA256 = "4ecaa95df3da3621486a043aef8b3050b8bafe7c901402871e816229ef82039b"
ZADIG_INI = (
    "# Pre-configured by Neos75Screen for offline DFU WinUSB driver setup\n"
    "[general]\n"
    "  advanced_mode = false\n"
    "  exit_on_success = true\n"
    "  log_level = 1\n"
    "\n"
    "[device]\n"
    "  list_all = true\n"
    "  include_hubs = false\n"
    "  trim_whitespaces = true\n"
    "\n"
    "[driver]\n"
    "  default_driver = 0\n"
)


SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
SUPPORTED_PRERELEASE_CHANNELS = ("beta", "alpha")


def parse_semver(version: str) -> tuple[int, int, int, tuple[str, ...]]:
    m = SEMVER_RE.match(version.strip())
    if not m:
        raise ValueError(f"invalid SemVer version: {version!r}")
    pre = tuple(m.group(4).split(".")) if m.group(4) else ()
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre


def prerelease_channel_name(version: str) -> str | None:
    _, _, _, pre = parse_semver(version)
    return pre[0] if pre else None


def is_prerelease_version(version: str) -> bool:
    return prerelease_channel_name(version) is not None


def expected_windows_release_assets(dist_dir: Path, version: str) -> list[Path]:
    exe_name = f"Neos75Screen-Setup-{version}.exe"
    assets = [
        dist_dir / exe_name,
        dist_dir / f"{exe_name}.blockmap",
        dist_dir / "latest.yml",
    ]
    pre_name = prerelease_channel_name(version)
    if pre_name is not None:
        assets.append(dist_dir / f"{pre_name}.yml")
    return assets


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def run(cmd: list, **kw) -> None:
    print("   $", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def venv_version() -> str:
    out = subprocess.run([str(VENV_PY), "-c", "import platform; print(platform.python_version())"],
                         check=True, capture_output=True, text=True)
    return out.stdout.strip()


def python_runtime(version: str) -> None:
    step(f"Python {version} (embeddable)")
    name = f"python-{version}-embed-amd64.zip"
    archive = CACHE / name
    if not archive.is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        url = f"https://www.python.org/ftp/python/{version}/{name}"
        print("   download", url, flush=True)
        tmp = archive.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(archive)
    target = RES / "python"
    with zipfile.ZipFile(archive) as z:
        z.extractall(target)
    # the ._pth file fixes sys.path: add site-packages and let `site` run
    pth = next(target.glob("python3*._pth"))
    lines = [ln for ln in pth.read_text().splitlines() if ln.strip() and ln.strip() != "#import site"]
    pth.write_text("\n".join([*lines, "Lib\\site-packages", "import site", ""]))


def mac_runtime() -> None:
    if platform.machine() != "arm64":
        sys.exit("macOS packaging requires an arm64 host")
    uv = shutil.which("uv")
    if not uv:
        sys.exit("uv is required to stage the standalone macOS Python")
    step(f"Python ({MAC_RUNTIME})")
    run([uv, "python", "install", "--install-dir", CACHE, "--no-bin", MAC_RUNTIME])
    target = RES / "python"
    shutil.copytree(CACHE / MAC_RUNTIME, target, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    python = target / "bin/python3"
    step("SDK and widget dependencies")
    packages = subprocess.check_output([python, "-I", "-c",
                                        "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip()
    if not Path(packages).is_relative_to(target):
        sys.exit(f"standalone interpreter resolved site-packages outside its bundle: {packages}")
    run([uv, "pip", "install", "--python", python, "--target", packages, f"{ROOT / 'sdk'}[widgets]", *FLASHER_PACKAGES])
    # Console scripts contain build-time shebangs. The app and CLI use python3 -m.
    shutil.rmtree(Path(packages) / "bin", ignore_errors=True)
    _prune_site_packages(Path(packages))
    for metadata in Path(packages).glob("neos75screen-*.dist-info"):
        for name in ("direct_url.json", "uv_cache.json"):
            (metadata / name).unlink(missing_ok=True)
    for script in (target / "bin").iterdir():
        if script.resolve() != python.resolve():
            script.unlink()


def _prune_site_packages(target: Path) -> None:
    """Remove build-time, test, type-stub, and redundant bytecode files from bundled site-packages."""
    before = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
    for path in sorted(target.rglob("*"), reverse=True):
        if not path.exists():
            continue
        if path.is_dir():
            if path.name in ("__pycache__", "tests"):
                shutil.rmtree(path, ignore_errors=True)
        elif path.suffix.lower() in (".pyc", ".pyo", ".pyi"):
            path.unlink(missing_ok=True)
    after = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
    print(f"   pruned site-packages: {before / 1024 / 1024:.1f} -> {after / 1024 / 1024:.1f} MiB", flush=True)


def site_packages() -> None:
    step("SDK, widget, and built-in flasher dependencies")
    target = RES / "python" / "Lib" / "site-packages"
    run([VENV_PY, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location", "-q",
         "--target", target, f"{ROOT / 'sdk'}[widgets]", *FLASHER_PACKAGES])
    shutil.rmtree(target / "bin", ignore_errors=True)
    _prune_site_packages(target)
    # setuptools leaves these in the source tree when it builds the wheel
    shutil.rmtree(ROOT / "sdk" / "build", ignore_errors=True)
    for egg in (ROOT / "sdk" / "src").glob("*.egg-info"):
        shutil.rmtree(egg, ignore_errors=True)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest().lower()


def _download_verified(url: str, dest: Path, expected_sha256: str) -> None:
    if dest.is_file():
        if _file_sha256(dest) == expected_sha256:
            return
        dest.unlink(missing_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    print("   download", url, flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Neos75Screen-Builder"})
    tmp_path: Path | None = None
    try:
        h = hashlib.sha256()
        with (urllib.request.urlopen(req, timeout=60) as resp,
              tempfile.NamedTemporaryFile(dir=dest.parent, prefix=f"{dest.stem}_", suffix=".part", delete=False) as out_f):
            tmp_path = Path(out_f.name)
            while chunk := resp.read(256 * 1024):
                out_f.write(chunk)
                h.update(chunk)
        actual = h.hexdigest().lower()
        if actual != expected_sha256:
            raise ValueError(f"SHA-256 mismatch for {dest.name}: {actual} != {expected_sha256}")
        tmp_path.replace(dest)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def load_prebuilt_bundle(directory: Path) -> dict:
    bundle = {}
    for target in make_patch.TARGETS:
        loaded = make_patch.load_prebuilt(target, directory)
        if loaded is None:
            raise ValueError(f"预编译补丁缺少 {target.name}/manifest.json：{directory}")
        code, _, manifest = loaded
        bundle[target.name] = (code, manifest)
    return bundle


def flasher_bundle(prebuilt=None, *, stage_only=False) -> None:
    step("Built-in screen firmware flasher")
    for rel_src, rel_dst in FLASHER_FILES:
        src = ROOT / rel_src
        if not src.is_file():
            sys.exit(f"missing flasher source file: {src}")
        dst = RES / rel_dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    dest = RES / "flasher" / "prebuilt"
    if prebuilt is not None:
        for name, (code, manifest) in prebuilt.items():
            directory = dest / name
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "rt_release_code.bin").write_bytes(code)
            (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    else:
        try:
            make_patch.compiler()
        except ValueError as exc:
            hint = f"{exc}。请传入 --prebuilt-dir DIR，或安装 Arm GNU 14.3.Rel1。"
            if MAC and stage_only:
                step(f"开发暂存跳过预编译补丁。{hint}")
                return
            sys.exit(hint)
        make_patch.build_prebuilt_bundle(dest)
    if MAC:
        return

    zadig_cache = CACHE / ZADIG_FILENAME
    _download_verified(ZADIG_URL, zadig_cache, ZADIG_SHA256)
    tools_dst = RES / "flasher" / "tools"
    tools_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(zadig_cache, tools_dst / ZADIG_FILENAME)
    (tools_dst / "zadig.ini").write_text(ZADIG_INI, encoding="utf-8", newline="\r\n")


def design() -> None:
    step("Pages and artwork")
    run([sys.executable, ROOT / "tools/sync_fonts.py"])
    for sub, ignore in DESIGN:
        src = ROOT / "design" / sub
        if not src.is_dir():
            if sub.startswith("official"):
                sys.exit("design/official/jpg is missing: run setup.ps1 (or tools/ui_pack.py) first")
            if sub.startswith("vendor"):
                sys.exit("design/vendor/misans is missing: run setup.ps1 first")
            continue
        shutil.copytree(src, RES / "design" / sub,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", *ignore), dirs_exist_ok=True)
    shutil.copy2(ROOT / "design" / "SOURCES.md", RES / "design" / "SOURCES.md")
    definition = ROOT / "design" / "official" / "AULA-Neos75_via_v3.json"   # keyboard layout (from Aula Hub)
    if definition.is_file():
        shutil.copy2(definition, RES / "design" / "official" / definition.name)
    else:
        print("   (no design/official/AULA-Neos75_via_v3.json: the keyboard page shows the key matrix instead)")
    fake = RES / "sdk" / "tests"
    fake.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "sdk" / "tests" / "fake_device.py", fake / "fake_device.py")
    shutil.copytree(ROOT / ".claude" / "skills" / "neos75-screen", RES / "skill", dirs_exist_ok=True)
    shutil.copy2(ROOT / "sdk" / "src" / "neos75screen" / "service" / "API.md", RES / "skill" / "API.md")


def build_info(version: str) -> None:
    pre_name = prerelease_channel_name(version)
    info = {
        "version": version,
        "channel": "beta" if pre_name is not None else "stable",
        "prerelease": pre_name is not None,
        "repo": None,
        "built": dt.datetime.now().isoformat(timespec="seconds"),
    }
    (RES / "build-info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def icon() -> None:
    step("Icon")
    from PIL import Image
    official = ROOT / "design" / "official" / "jpg" / "sg25.jpg"
    if official.is_file():   # the chrome ring of the official artwork, as the window and tray use
        img = Image.open(official).convert("RGBA").crop((53, 3, 53 + 134, 3 + 134))
    else:
        img = Image.open(APP / "assets" / "ring.png").convert("RGBA")
    if MAC:
        img.resize((1024, 1024), Image.LANCZOS).save(BUILD / "icon.icns")
        return
    img = img.resize((256, 256), Image.LANCZOS)
    img.save(BUILD / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])


def _clean_smoke_env(resources: Path, sandbox: Path) -> dict[str, str]:
    """Build an isolated, clean-machine environment (empty home/appdata/backup, no toolchain, blocked external proxy)."""
    drop = {
        "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV",
        "NEOS75_CUSTOM", "NEOS75_HOME", "NEOS75_BACKUP",
        "NEOS75_TOOLCHAIN", "NEOS75_PREBUILT", "NEOS75_ZADIG", "NEOS75_WORK_TMP",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    }
    env = {k: v for k, v in os.environ.items() if k not in drop}
    home = sandbox / "home"
    appdata = sandbox / "appdata"
    local_appdata = sandbox / "localappdata"
    backup = sandbox / "backup"
    for d in (home, appdata, local_appdata, backup):
        d.mkdir(parents=True, exist_ok=True)
    env["HOME"] = env["USERPROFILE"] = str(home)
    env["NEOS75_ROOT"] = str(resources)
    env["NEOS75_HOME"] = str(home)
    env["NEOS75_BACKUP"] = str(backup)
    env["NEOS75_TOOLCHAIN"] = str(sandbox / "no_toolchain")
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(local_appdata)
    env["HTTP_PROXY"] = "http://127.0.0.1:1"
    env["HTTPS_PROXY"] = "http://127.0.0.1:1"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    return env


def _smoke_service_clean_env(exe: Path, env: dict[str, str], sandbox: Path) -> None:
    """Start the bundled neos75d in --fake mode against an empty NEOS75_HOME, verify HTTP API, and shut down cleanly."""
    svc_json = Path(env["NEOS75_HOME"]) / "service.json"
    cmd = [str(exe), *(["-I"] if MAC else []), "-B", "-m", "neos75screen.service",
           "--port", "0", "--fake", "--no-run", "--no-preview"]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 15.0
        info = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                raise RuntimeError(f"bundled neos75d exited early ({proc.returncode}):\n{out}\n{err}")
            if svc_json.is_file():
                try:
                    info = json.loads(svc_json.read_text(encoding="utf-8"))
                    if info.get("port") and info.get("token"):
                        break
                except (OSError, ValueError):
                    pass
            time.sleep(0.15)
        if not info:
            raise RuntimeError(f"bundled neos75d did not publish {svc_json} within 15 s")
        base = f"http://127.0.0.1:{info['port']}"
        headers = {"X-Neos75-Token": info["token"]}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(urllib.request.Request(f"{base}/api/health"), timeout=5) as r:
            health = json.loads(r.read().decode("utf-8"))
            assert health.get("ok") is True and health.get("fake") is True, health
        with opener.open(urllib.request.Request(f"{base}/api/status", headers=headers), timeout=5) as r:
            status = json.loads(r.read().decode("utf-8"))
            assert status.get("service", {}).get("fake") is True, status
        with opener.open(urllib.request.Request(f"{base}/api/pages", headers=headers), timeout=5) as r:
            pages = json.loads(r.read().decode("utf-8"))
            assert isinstance(pages, list) and len(pages) >= 1 and all(p.get("known") for p in pages), pages
        with opener.open(urllib.request.Request(f"{base}/api/widgets", headers=headers), timeout=5) as r:
            widgets = json.loads(r.read().decode("utf-8"))
            assert isinstance(widgets, list) and len(widgets) >= 10, f"unexpected widgets: {widgets}"
        with opener.open(urllib.request.Request(f"{base}/api/shutdown", method="POST", headers=headers), timeout=5) as r:
            assert r.status == 200
        rc = proc.wait(timeout=10)
        assert rc == 0, f"bundled neos75d shutdown exited with {rc}"
        print(f"   ok: clean-env neos75d startup/API/shutdown ({len(widgets)} widgets, port {info['port']})", flush=True)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _smoke_flasher_clean_env(exe: Path, resources: Path, env: dict[str, str], sandbox: Path) -> None:
    """Verify packaged flasher in a clean, offline environment (no toolchain, no backup, blocked network, zero USB)."""
    # Exercise the packaged probe with only enumeration stubbed out.
    tools_dir = resources / "flasher" / "tools"
    probe_code = (f"import sys; sys.path.insert(0, {str(tools_dir)!r}); import patch_screen; "
                  "patch_screen.find_dfu_device = lambda: (None, None); "
                  "raise SystemExit(patch_screen.main(['--probe-json']))")
    out = subprocess.check_output([str(exe), "-B", "-c", probe_code], env=env, text=True)
    info = json.loads(out.strip())
    assert info.get("supported") is True, f"flasher unsupported in bundle: {info}"
    assert info.get("supports_backup_free_restore") is True, info
    assert info.get("prebuilt_ready") is True, f"prebuilt patches not ready in bundle: {info}"
    assert info.get("patch_engine") == "prebuilt", f"unexpected patch engine: {info}"
    assert info.get("toolchain_ready") is False, f"clean env unexpectedly saw toolchain: {info}"
    assert info.get("zadig_bundled") is (not MAC), f"bundled Zadig missing in bundle: {info}"
    assert info.get("backups") == [], f"clean env unexpectedly saw backups: {info}"

    if not MAC:
        zadig_exe = resources / "flasher" / "tools" / ZADIG_FILENAME
        zadig_ini = resources / "flasher" / "tools" / "zadig.ini"
        assert zadig_ini.is_file(), f"missing {zadig_ini}"
        assert _file_sha256(zadig_exe) == ZADIG_SHA256, f"Zadig SHA-256 mismatch at {zadig_exe}"
        cfg = configparser.ConfigParser()
        cfg.read(zadig_ini, encoding="utf-8")
        assert cfg.getboolean("general", "exit_on_success") is True
        assert cfg.getboolean("device", "list_all") is True
        assert cfg.getint("driver", "default_driver") == 0
        print("   ok: clean-env probe, prebuilt manifest & offline Zadig 2.9 verified", flush=True)

    # Run real Step 1 in clean offline env (USB/HID stubbed so attached hardware is NEVER touched).
    clean_step1_code = r"""
import io, json, os, sys
from pathlib import Path

tools_dir = Path(os.environ["NEOS75_ROOT"]) / "flasher" / "tools"
sys.path.insert(0, str(tools_dir))
import patch_screen

def reject(*a, **kw):
    raise AssertionError("clean-env smoke test must never touch real USB/HID")

patch_screen.find_dfu_device = lambda: (None, None)
patch_screen.probe_hid_screen = lambda: None
patch_screen.enter_dfu_via_hid = reject
patch_screen.open_dfu_with_driver_help = reject
patch_screen._aula_hub_running = lambda: False

# A) Normal all-in-one packaged mode: Step 1 uses prebuilt offline (no download, no .toolchain_tmp), reaches Step 2.
buf_ok = io.StringIO()
old_out, old_in = sys.stdout, sys.stdin
sys.stdout, sys.stdin = buf_ok, io.StringIO()
try:
    rc_ok = patch_screen.main(["--gui-json", "--backup", os.environ["NEOS75_BACKUP"]])
finally:
    sys.stdout, sys.stdin = old_out, old_in
evts_ok = [json.loads(ln) for ln in buf_ok.getvalue().splitlines() if ln.strip()]
steps_ok = [(e["step"], e["title"]) for e in evts_ok if e.get("type") == "step"]
assert rc_ok == 1, f"expected no-keyboard stop at step 2, got rc={rc_ok} evts={evts_ok}"
assert steps_ok[:2] == [(1, "检查桌面服务、冲突程序与内置补丁"), (2, "探测键盘屏幕状态（HID / DFU）")], steps_ok
assert evts_ok[-1]["type"] == "error" and "未检测到 Neos75 键盘屏幕" in evts_ok[-1]["message"], evts_ok[-1]
home = Path(os.environ["NEOS75_HOME"])
assert not (home / "flashing.lock").exists(), "flashing.lock leaked after exit"
assert not (Path(os.environ["NEOS75_TOOLCHAIN"]).parent / ".toolchain_tmp").exists(), "unexpected toolchain download dir"

if sys.platform != "win32":
    raise SystemExit(0)

# B) Fallback download-failure regression check (empty prebuilt + blocked proxy): never mask error with WinError 32.
empty_pre = home / "empty_prebuilt"
empty_pre.mkdir(parents=True, exist_ok=True)
os.environ["NEOS75_PREBUILT"] = str(empty_pre)
buf_fb = io.StringIO()
sys.stdout, sys.stdin = buf_fb, io.StringIO()
try:
    rc_fb = patch_screen.main(["--gui-json", "--backup", os.environ["NEOS75_BACKUP"]])
finally:
    sys.stdout, sys.stdin = old_out, old_in
evts_fb = [json.loads(ln) for ln in buf_fb.getvalue().splitlines() if ln.strip()]
assert rc_fb == 1 and evts_fb[-1]["type"] == "error", evts_fb
err_msg = evts_fb[-1]["message"]
assert "下载 Arm 编译工具链失败" in err_msg, err_msg
assert "WinError 32" not in err_msg and "另一个程序正在使用" not in err_msg, err_msg
tmp_tc = Path(os.environ["NEOS75_TOOLCHAIN"]).parent / ".toolchain_tmp"
assert not list(tmp_tc.glob("*.part")) if tmp_tc.exists() else True, f"leftover .part files in {tmp_tc}"
print("   ok: clean-env Step 1 offline prebuilt & blocked-network regression verified")
"""
    subprocess.run([str(exe), "-B", "-c", clean_step1_code], env=env, check=True)

    stock_app = (Path(os.environ["NEOS75_BACKUP"]).expanduser()
                 if os.environ.get("NEOS75_BACKUP") else Path.home() / "Tools" / "aula_neos75_backup") / "app_8000_7F000.bin"
    if stock_app.is_file():
        run([exe, "-B", "-c",
             "import sys; from pathlib import Path; "
             f"sys.path.insert(0, {str(resources / 'flasher' / 'firmware')!r}); "
             "import make_patch; "
             f"img, meta = make_patch.apply_prebuilt(Path({str(stock_app)!r}).read_bytes()); "
             "print('   ok: offline prebuilt apply ->', meta['target'], meta['sha256'][:16])"],
            env=env)


def smoke(resources: Path = RES) -> None:
    step(f"Clean-environment smoke check ({resources})")
    has_flasher = not MAC or (resources / "flasher/prebuilt").is_dir()
    if has_flasher:
        load_prebuilt_bundle(resources / "flasher/prebuilt")
    run([sys.executable, ROOT / "tools/sync_fonts.py", "--verify", resources / "design/vendor"])
    if MAC:
        imports = ("neos75screen.service.server, neos75screen.live.runner, neos75screen.live._spectrum, "
                   "hid, qmk_via_api, PIL.Image, psutil, usb, libusb_package")
        exe = resources / "python/bin/python3"
    else:
        imports = IMPORTS
        exe = resources / "python/python.exe"
    with tempfile.TemporaryDirectory(prefix="neos75_clean_smoke_") as tmp_dir:
        sandbox = Path(tmp_dir)
        env = _clean_smoke_env(resources, sandbox)
        run([exe, *(["-I"] if MAC else []), "-B", "-c",
             f"import math, sys, {imports}; from neos75screen.live import library; "
             "from neos75screen.live._spectrum import SpectrumAnalyzer; "
             "assert 'numpy' not in sys.modules and 'soundcard' not in sys.modules; "
             "n = len(library.widgets()); assert n >= 10, n; "
             "a = SpectrumAnalyzer(48000); "
             "tone = [0.5 * math.sin(2.0 * math.pi * 1000.0 * i / 48000.0) for i in range(2048)]; "
             "lvl = a.push_mono(tone); assert lvl is not None and len(lvl) == 24 and max(lvl) > 0.7, lvl; "
             "print('   ok:', n, 'pages + pure-Python FFT spectrum')"], env=env)
        _smoke_service_clean_env(exe, env, sandbox)
        if MAC:
            helper = resources / "helpers/Neos75Helper"
            adapter = resources / "helpers/media-remote"
            for name in ("mediaremote-adapter.pl", "MediaRemoteAdapter.framework", "MediaRemoteAdapterTestClient"):
                if not (adapter / name).exists():
                    raise RuntimeError(f"missing optional system media asset: {adapter / name}")
            for command, key in (("capabilities", "permissions"), ("sensors", "thermal_state")):
                payload = json.loads(subprocess.check_output([helper, command], env=env, timeout=10))
                if not isinstance(payload, dict) or key not in payload:
                    raise RuntimeError(f"invalid helper {command} response: {payload!r}")
            run([exe, "-I", "-B", "-c",
                 "import libusb_package; from pathlib import Path; "
                 "p = Path(libusb_package.find_library('libusb-1.0')).resolve(strict=True); "
                 f"assert p.is_relative_to(Path({str(resources / 'python')!r}).resolve()), p"], env=env)
        if has_flasher:
            _smoke_flasher_clean_env(exe, resources, env, sandbox)


def _yaml_scalar(text: str, key: str) -> str | None:
    m = re.search(rf"(?m)^{re.escape(key)}:\s*(.+?)\s*$", text)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def verify_updater_artifacts(dist_dir: Path, unpacked_resources: Path, version: str) -> None:
    """Validate app-update.yml, latest.yml (and <channel>.yml for prereleases), and .blockmap gzip JSON."""
    pre_name = prerelease_channel_name(version)
    if pre_name is not None and pre_name not in SUPPORTED_PRERELEASE_CHANNELS:
        raise RuntimeError(
            f"unsupported prerelease channel {pre_name!r} in version {version!r}: "
            f"use one of {SUPPORTED_PRERELEASE_CHANNELS} (e.g. 1.8.0-beta.1) so electron-updater can upgrade to stable"
        )

    app_update_yml = unpacked_resources / "app-update.yml"
    if not app_update_yml.is_file():
        raise RuntimeError(f"missing electron-updater config in bundle: {app_update_yml}")
    cfg = app_update_yml.read_text(encoding="utf-8")
    for key, expected in (("provider", "github"), ("owner", "Tsukumi233"), ("repo", "aula-neos75-screen")):
        got = _yaml_scalar(cfg, key)
        if got != expected:
            raise RuntimeError(f"{app_update_yml} has {key}={got!r}, expected {expected!r}")
    if not _yaml_scalar(cfg, "updaterCacheDirName"):
        raise RuntimeError(f"{app_update_yml} missing updaterCacheDirName")
    if re.search(r"(?m)^publisherName\s*:", cfg):
        raise RuntimeError(f"{app_update_yml} must not declare publisherName for unsigned Windows builds")
    if re.search(r"(?m)^channel\s*:", cfg):
        raise RuntimeError(f"{app_update_yml} must not hardcode channel (breaks runtime stable/beta channel switching)")

    exe_name = f"Neos75Screen-Setup-{version}.exe"
    exe = dist_dir / exe_name
    if not exe.is_file():
        raise RuntimeError(f"no installer at {exe}")

    latest_yml = dist_dir / "latest.yml"
    if not latest_yml.is_file():
        raise RuntimeError(f"missing electron-updater release artifact: {latest_yml}")
    manifest = latest_yml.read_text(encoding="utf-8")
    if _yaml_scalar(manifest, "version") != version:
        raise RuntimeError(f"{latest_yml} version={_yaml_scalar(manifest, 'version')!r}, expected {version!r}")
    if _yaml_scalar(manifest, "path") != exe_name:
        raise RuntimeError(f"{latest_yml} path={_yaml_scalar(manifest, 'path')!r}, expected {exe_name!r}")

    digest = hashlib.sha512()
    with exe.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    actual_sha512 = base64.b64encode(digest.digest()).decode("ascii")
    manifest_sha512 = _yaml_scalar(manifest, "sha512")
    if manifest_sha512 != actual_sha512:
        raise RuntimeError(f"{latest_yml} sha512 mismatch for {exe_name}")
    actual_size = exe.stat().st_size
    size_match = re.search(r"(?m)^\s+size:\s*(\d+)\s*$", manifest)
    if not size_match or int(size_match.group(1)) != actual_size:
        raise RuntimeError(f"{latest_yml} size mismatch for {exe_name} (actual {actual_size})")

    if pre_name is not None:
        channel_yml = dist_dir / f"{pre_name}.yml"
        if not channel_yml.is_file():
            raise RuntimeError(f"missing prerelease channel manifest: {channel_yml}")
        if channel_yml.read_text(encoding="utf-8") != manifest:
            raise RuntimeError(f"{channel_yml} differs from {latest_yml}")

    blockmap = dist_dir / f"{exe_name}.blockmap"
    if not blockmap.is_file():
        raise RuntimeError(f"missing electron-updater release artifact: {blockmap}")
    try:
        bm_data = json.loads(gzip.decompress(blockmap.read_bytes()).decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"invalid gzip/JSON blockmap {blockmap}: {exc}") from exc
    if not isinstance(bm_data, dict) or not bm_data.get("files"):
        raise RuntimeError(f"blockmap {blockmap} missing files table")


def verify_slim_bundle(unpacked_dir: Path) -> None:
    """Ensure size-optimization invariants hold in the packaged output (locales, MiSansVF, no heavy deps)."""
    mac = unpacked_dir.suffix == ".app"
    resources = unpacked_dir / ("Contents/Resources" if mac else "resources")
    if mac:
        helper = resources / "helpers/Neos75Helper"
        if not helper.is_file() or not os.access(helper, os.X_OK):
            raise RuntimeError(f"missing executable: {helper}")
        if not (APP / "mac-entitlements.plist").is_file():
            raise RuntimeError("missing app/mac-entitlements.plist")
    locales_dir = unpacked_dir / "locales"
    if locales_dir.is_dir():
        paks = sorted(p.name for p in locales_dir.glob("*.pak"))
        if len(paks) > 4:
            raise RuntimeError(f"electronLanguages trim did not take effect: {len(paks)} locale .pak files in {locales_dir}")
        for required in ("zh-CN.pak", "en-US.pak"):
            if required not in paks:
                raise RuntimeError(f"missing required Electron locale {required} in {locales_dir}: {paks}")
    asar = resources / "app.asar"
    if asar.is_file():
        import struct
        with asar.open("rb") as fh:
            fh.seek(12)
            header_len = struct.unpack("<I", fh.read(4))[0]
            header = fh.read(header_len).decode("utf-8", errors="ignore")
        if '"misans"' in header:
            raise RuntimeError(f"duplicate node_modules/misans leaked into {asar}")
    misans_dir = resources / "design" / "vendor" / "misans"
    misans_mb = sum(f.stat().st_size for f in misans_dir.rglob("*") if f.is_file()) / 1024 / 1024
    if misans_mb > 6.0:
        raise RuntimeError(f"expected single MiSansVF (~4.5 MiB), got {misans_mb:.2f} MiB in {misans_dir}")
    python = resources / "python"
    sp_dirs = python.glob("lib/python*/site-packages") if mac else [python / "Lib/site-packages"]
    for sp_dir in sp_dirs:
        forbidden = ("numpy", "numpy.libs", "soundcard", "cffi", "pycparser", "pycaw", "comtypes", "keystone")
        leaked = [name for name in forbidden if (sp_dir / name).exists()]
        if leaked:
            raise RuntimeError(f"heavy/removed packages leaked into {sp_dir}: {leaked}")
    py_mb = sum(f.stat().st_size for f in python.rglob("*") if f.is_file()) / 1024 / 1024
    print(f"   ok: slim bundle verified (locales={paks if locales_dir.is_dir() else 'mac'}, "
          f"MiSansVF={misans_mb:.2f} MiB, python={py_mb:.1f} MiB)", flush=True)


def installer(version: str) -> Path:
    step("Installer (electron-builder)")
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        sys.exit("Node.js / npm not found")
    if MAC:
        run([npm, "run", "dist:mac"], cwd=APP)
        dist = APP / "dist"
        name = json.loads((APP / "package.json").read_text(encoding="utf-8"))["build"]["executableName"]
        bundle = dist / "mac-arm64" / f"{name}.app"
        verify_slim_bundle(bundle)
        smoke(bundle / "Contents/Resources")
        dmg = dist / f"Neos75Screen-{version}-arm64.dmg"
        for artifact in (dmg, dmg.with_suffix(".zip")):
            if not artifact.is_file():
                sys.exit(f"missing installer artifact: {artifact}")
        return dmg
    run([npm, "run", "dist"], cwd=APP)
    smoke(APP / "dist/win-unpacked/resources")
    pre_name = prerelease_channel_name(version)
    latest_yml = APP / "dist" / "latest.yml"
    if pre_name is not None and latest_yml.is_file():
        # Emit <channel>.yml (e.g. beta.yml) alongside latest.yml so electron-updater hits 200 on first request.
        shutil.copyfile(latest_yml, APP / "dist" / f"{pre_name}.yml")
    try:
        verify_updater_artifacts(APP / "dist", APP / "dist/win-unpacked/resources", version)
        verify_slim_bundle(APP / "dist/win-unpacked")
    except RuntimeError as exc:
        sys.exit(str(exc))
    verified_ymls = f"latest.yml + {pre_name}.yml" if pre_name is not None else "latest.yml"
    print(f"   ok: app-update.yml, {verified_ymls} (SHA-512 & size) and .blockmap verified", flush=True)
    return APP / "dist" / f"Neos75Screen-Setup-{version}.exe"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prebuilt-dir", type=Path, metavar="DIR",
                    help="bundle validated release runtimes for every supported target without compiling")
    ap.add_argument("--stage-only", action="store_true", help="prepare app/build/resources, no installer")
    ap.add_argument("--smoke-only", nargs="?", const="", metavar="DIR",
                    help="run only the clean-environment smoke check on DIR (default: win-unpacked/resources or build/resources)")
    args = ap.parse_args()
    if sys.platform not in ("win32", "darwin"):
        sys.exit("build the installer on Windows or Apple Silicon macOS")
    source = args.prebuilt_dir or os.environ.get("NEOS75_PREBUILT")
    # Snapshot validated inputs before replacing staging, including inputs from a previous stage.
    prebuilt = load_prebuilt_bundle(Path(source)) if source else None
    if args.smoke_only is not None:
        if args.smoke_only:
            target_res = Path(args.smoke_only).expanduser().resolve()
        else:
            unpacked = APP / "dist/win-unpacked/resources"
            target_res = unpacked if (not MAC and unpacked.is_dir()) else RES
        if not target_res.is_dir():
            sys.exit(f"resources directory not found: {target_res}")
        smoke(target_res)
        print("\nCLEAN SMOKE: PASS")
        return
    if not VENV_PY.is_file():
        sys.exit(f"development Python not found at {VENV_PY}")
    app_version = json.loads((APP / "package.json").read_text(encoding="utf-8"))["version"]
    try:
        pre_name = prerelease_channel_name(app_version)
    except ValueError as exc:
        sys.exit(str(exc))
    if pre_name is not None and pre_name not in SUPPORTED_PRERELEASE_CHANNELS:
        sys.exit(
            f"unsupported prerelease version {app_version!r}: use -beta.N (e.g. 1.8.0-beta.1) "
            "so electron-updater can smoothly upgrade from beta to stable"
        )
    if RES.exists():
        shutil.rmtree(RES)   # fails loudly when a file in it is in use
    RES.mkdir(parents=True)
    if MAC:
        run([sys.executable, ROOT / "tools/build_mac_helper.py", "--packaged", "--output", RES / "helpers/Neos75Helper"])
        run([sys.executable, ROOT / "tools/build_media_remote.py", "--output", RES / "helpers/media-remote"])
        mac_runtime()
    else:
        python_runtime(venv_version())
        site_packages()
    design()
    flasher_bundle(prebuilt, stage_only=args.stage_only)
    build_info(app_version)
    icon()
    smoke()
    if args.stage_only:
        print(f"\nstaged: {RES}")
        return
    out = installer(app_version)
    kind_label = f"PRE-RELEASE ({pre_name})" if pre_name is not None else "STABLE RELEASE"
    print(f"\ninstaller [{kind_label}]: {out} ({out.stat().st_size / 1e6:.0f} MB)")
    if MAC:
        assets = [out, out.with_suffix(".zip")]
        print(f"macOS release assets (upload both to GitHub Release v{app_version}):")
        for asset in assets:
            print(f"  - {asset}")
    else:
        assets = expected_windows_release_assets(APP / "dist", app_version)
        print(f"release assets for electron-updater (upload all {len(assets)} to GitHub Release v{app_version}):")
        for asset in assets:
            print(f"  - {asset}")
    if pre_name is not None:
        print(f"\nIMPORTANT: v{app_version} is a pre-release — ALWAYS publish with --prerelease (never as Latest):")
    print("  python tools/release.py publish            # preview & verify gh release command")
    print("  python tools/release.py publish --execute  # create release (or add --upload-only for 2nd OS)")


if __name__ == "__main__":
    main()

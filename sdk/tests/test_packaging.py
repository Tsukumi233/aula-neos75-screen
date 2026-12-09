"""What the installed desktop app (tools/build_app.py) relies on: page folders from the environment, a
browser fallback, and a service port no second service can share."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler

import pytest

from neos75screen.live import library
from neos75screen.service.server import _HTTPServer


def test_page_folders_come_from_the_environment(tmp_path):
    root, custom = tmp_path / "res", tmp_path / "repo_custom"
    code = ("import json; from neos75screen.live import library as l; "
            "print(json.dumps([str(l.ROOT), str(l.CUSTOM_DIR), [str(d) for d in l.LIBRARY_DIRS]]))")
    env = {**os.environ, "NEOS75_ROOT": str(root), "NEOS75_CUSTOM": str(custom)}
    out = subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True, text=True)
    got_root, got_custom, dirs = json.loads(out.stdout)
    assert got_root == str(root) and got_custom == str(custom)
    assert dirs == [str(root / "design" / "neos"), str(root / "design" / "widgets"), str(custom)]


def test_macos_settings_and_cache_locations(tmp_path, monkeypatch):
    from pathlib import Path
    from neos75screen.service.paths import cache_dir, data_dir

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("NEOS75_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert data_dir() == tmp_path / "Library/Application Support/neos75screen"
    assert library.default_config() == data_dir() / "pages.json"
    assert cache_dir() == tmp_path / "Library/Caches/neos75screen/previews"
    monkeypatch.setenv("NEOS75_HOME", str(tmp_path))
    assert data_dir() == tmp_path
    assert cache_dir() == tmp_path / "previews"


class _Chromium:
    def __init__(self, installed):
        self.installed, self.tried = installed, []

    def launch(self, channel=None, headless=True, args=()):
        self.tried.append(channel)
        if channel not in self.installed:
            raise RuntimeError(f"{channel} is not installed")
        return f"browser:{channel}"


class _PW:
    def __init__(self, installed):
        self.chromium = _Chromium(installed)


def test_pages_render_in_edge_without_chrome():
    pw = _PW({"msedge"})
    assert library.launch_browser(pw, ["--x"]) == "browser:msedge"
    assert pw.chromium.tried == ["chrome", "msedge"]


def test_no_browser_at_all_says_so():
    with pytest.raises(RuntimeError, match="no browser"):
        library.launch_browser(_PW(set()), [])


def test_a_second_service_cannot_take_the_same_port():
    first = _HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        with pytest.raises(OSError):
            _HTTPServer(("127.0.0.1", first.server_address[1]), BaseHTTPRequestHandler)
    finally:
        first.server_close()


def test_the_preview_browser_closes_when_idle_and_comes_back(tmp_path, monkeypatch):
    """The preview browser (about 0.4 GB) is not kept open between renders; the next request starts it."""
    import io
    import time

    from PIL import Image

    from neos75screen.live import cdp
    from neos75screen.service import preview as pv

    png = io.BytesIO()
    Image.new("RGB", (480, 360)).save(png, "PNG")
    events: list[str] = []

    class Page:
        def goto(self, *a, **k): pass
        def wait_for_function(self, *a, **k): pass
        def evaluate(self, *a, **k): pass
        def screenshot(self, **k): return png.getvalue()
        def close(self): pass

    class Browser:
        def __init__(self): events.append("open")
        def new_page(self, **k): return Page()
        def close(self): events.append("close")

    monkeypatch.setattr(cdp, "launch", lambda args: Browser())
    monkeypatch.setattr(pv, "IDLE_S", 0.3)
    monkeypatch.setattr(pv, "SETTLE_S", {"neos_clock": 0})
    monkeypatch.setattr(pv.time, "sleep", lambda s: None)
    p = pv.Previewer(None)
    try:
        assert p.render("neos_clock", fresh=True) == png.getvalue()
        deadline = time.monotonic() + 5
        while events != ["open", "close"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert events == ["open", "close"]          # idle: closed
        assert p.render("neos_clock", fresh=True) == png.getvalue()
        assert events[:3] == ["open", "close", "open"]   # started again for the next request
    finally:
        p.close()


def test_pages_render_over_devtools_without_playwright():
    """live/cdp.py: load a page, run a function with an argument, take a 480x360 screenshot, report errors."""
    import io

    from PIL import Image

    from neos75screen.live import cdp

    try:
        cdp.find_browser()
    except cdp.CDPError:
        pytest.skip("no Chrome or Edge")
    browser = cdp.launch(["--allow-file-access-from-files", "--process-per-site"])
    try:
        page = browser.new_page()
        page.goto(library.resolve(["neos_clock"])[0].url)
        page.wait_for_function("document.readyState === 'complete'", timeout=5)
        assert page.evaluate("d => d.a + d.b", {"a": 2, "b": 3}) == 5
        assert page.evaluate("() => [innerWidth, innerHeight]") == [480, 360]
        with pytest.raises(cdp.CDPError, match="boom"):
            page.evaluate("() => { throw new Error('boom') }")
        other = browser.new_page()            # a tab that is not in front can still be captured
        other.goto(library.resolve(["neos_system"])[0].url)
        for tab in (page, other):
            assert Image.open(io.BytesIO(tab.screenshot())).size == (480, 360)
        other.close()
    finally:
        browser.close()
    assert browser.process.poll() is not None


def test_the_browser_ends_with_a_killed_service():
    """No Chrome left running when the service is killed (Windows job or POSIX pipe)."""
    import subprocess
    import sys
    from neos75screen.live import cdp

    try:
        cdp.find_browser()
    except cdp.CDPError:
        pytest.skip("no Chrome or Edge")
    child = subprocess.Popen([sys.executable, "-c", "import time; from neos75screen.live import cdp; "
                              "b = cdp.launch([]); print(b.process.pid, flush=True); time.sleep(60)"],
                             stdout=subprocess.PIPE, text=True)
    try:
        pid = int(child.stdout.readline())
    finally:
        child.kill()
        child.wait()
    import psutil
    try:
        browser = psutil.Process(pid)
        browser.wait(timeout=10)
    except psutil.NoSuchProcess:
        pass
    except psutil.TimeoutExpired:
        browser.kill()
        pytest.fail("the browser outlived the killed service")


def test_build_app_verifies_electron_updater_manifests(tmp_path):
    """tools/build_app.py rejects unsigned publisherName, bad SHA-512/size, or corrupt .blockmap."""
    import base64
    import gzip
    import hashlib
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("build_app_mod", library.ROOT / "tools" / "build_app.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    dist = tmp_path / "dist"
    res = dist / "win-unpacked" / "resources"
    res.mkdir(parents=True)
    version = "1.7.0"
    exe = dist / f"Neos75Screen-Setup-{version}.exe"
    payload = b"MZ-fake-installer-payload" * 100
    exe.write_bytes(payload)
    sha512 = base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")

    valid_cfg = (
        "owner: Tsukumi233\n"
        "repo: aula-neos75-screen\n"
        "releaseType: release\n"
        "provider: github\n"
        "updaterCacheDirName: neos75-screen-app-updater\n"
    )
    valid_latest = (
        f"version: {version}\n"
        "files:\n"
        f"  - url: {exe.name}\n"
        f"    sha512: {sha512}\n"
        f"    size: {len(payload)}\n"
        f"path: {exe.name}\n"
        f"sha512: {sha512}\n"
        "releaseDate: '2026-12-10T00:00:00.000Z'\n"
    )
    bm = dist / f"{exe.name}.blockmap"
    bm.write_bytes(gzip.compress(json.dumps({"version": "2", "files": [{"name": "file", "offset": 0, "sizes": [10]}]}).encode("utf-8")))
    (res / "app-update.yml").write_text(valid_cfg, encoding="utf-8")
    (dist / "latest.yml").write_text(valid_latest, encoding="utf-8")

    # Happy path passes
    mod.verify_updater_artifacts(dist, res, version)

    # Reject publisherName on unsigned Windows build
    (res / "app-update.yml").write_text(valid_cfg + "publisherName:\n  - Someone\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="publisherName"):
        mod.verify_updater_artifacts(dist, res, version)
    (res / "app-update.yml").write_text(valid_cfg, encoding="utf-8")

    # Reject SHA-512 mismatch
    (dist / "latest.yml").write_text(valid_latest.replace(sha512, "AAAA"), encoding="utf-8")
    with pytest.raises(RuntimeError, match="sha512 mismatch"):
        mod.verify_updater_artifacts(dist, res, version)
    (dist / "latest.yml").write_text(valid_latest, encoding="utf-8")

    # Reject corrupt blockmap
    bm.write_bytes(b"not-gzip")
    with pytest.raises(RuntimeError, match="blockmap"):
        mod.verify_updater_artifacts(dist, res, version)


def test_build_app_verify_slim_bundle_rejects_heavy_deps(tmp_path):
    """tools/build_app.py rejects leaked numpy/soundcard/cffi/keystone or untrimmed locales."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_app_mod", library.ROOT / "tools" / "build_app.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    unpacked = tmp_path / "win-unpacked"
    (unpacked / "locales").mkdir(parents=True)
    for name in ("zh-CN.pak", "en-US.pak"):
        (unpacked / "locales" / name).write_bytes(b"pak")
    misans = unpacked / "resources" / "design" / "vendor" / "misans" / "Normal"
    misans.mkdir(parents=True)
    (misans / "MiSansVF.0.woff2").write_bytes(b"woff2")
    sp = unpacked / "resources" / "python" / "Lib" / "site-packages"
    sp.mkdir(parents=True)

    mod.verify_slim_bundle(unpacked)

    (sp / "numpy").mkdir()
    with pytest.raises(RuntimeError, match="numpy"):
        mod.verify_slim_bundle(unpacked)
    (sp / "numpy").rmdir()

    (sp / "soundcard").mkdir()
    with pytest.raises(RuntimeError, match="soundcard"):
        mod.verify_slim_bundle(unpacked)

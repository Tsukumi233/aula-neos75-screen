"""Optional system-wide now playing source on macOS (媒体系统信息).

`MediaRemote` is a private framework, and since macOS 15.4 `mediaremoted` only answers
calls from Apple signed hosts. The bundled adapter (BSD-3-Clause, see
`native/macos/media-remote`) therefore runs inside `/usr/bin/perl`.

Installing copies that adapter into the user data directory and probes it once; uninstalling
removes it and the media provider falls back to the Apple Events source (Apple Music and
Spotify). Nothing here talks to a player: it only manages the files the helper uses.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import library

DIR_NAME = "media-remote"
FRAMEWORK = "MediaRemoteAdapter.framework"
SCRIPT = "mediaremote-adapter.pl"
TEST_CLIENT = "MediaRemoteAdapterTestClient"
MANIFEST = "manifest.json"
PERL = "/usr/bin/perl"


def install_dir() -> Path:
    """Where the adapter lives once installed (`NEOS75_MEDIA_DIR` overrides it for tests)."""
    override = os.environ.get("NEOS75_MEDIA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("APPDATA") or Path.home() / ".config")
    return base / "neos75screen" / DIR_NAME


def bundled_dir() -> Path | None:
    """The adapter shipped with this checkout or app bundle, if it was built."""
    for path in (library.ROOT / "helpers" / DIR_NAME, library.ROOT / "native/macos/build" / DIR_NAME):
        if (path / SCRIPT).is_file() and (path / FRAMEWORK).is_dir():
            return path
    return None


def installed() -> bool:
    target = install_dir()
    return ((target / SCRIPT).is_file() and (target / FRAMEWORK).is_dir()
            and (target / TEST_CLIENT).is_file())


def enabled_dir() -> Path | None:
    """The adapter directory the media provider should use, or None for the Apple Events fallback."""
    return install_dir() if installed() else None


def status() -> dict:
    target = install_dir()
    data: dict = {"supported": sys.platform == "darwin", "available": bundled_dir() is not None,
                  "installed": False, "healthy": None, "version": None,
                  "installed_at": None, "checked_at": None, "path": str(target)}
    if installed():
        data["installed"] = True
        manifest = _manifest()
        data.update(healthy=manifest.get("healthy"), version=manifest.get("version"),
                    installed_at=manifest.get("installed_at"), checked_at=manifest.get("checked_at"))
    return data


def install(source: str | Path | None = None) -> dict:
    """Copy the bundled adapter into place, probe it, and report the new status."""
    if sys.platform != "darwin":
        raise RuntimeError("系统媒体信息仅支持 macOS")
    src = Path(source).expanduser() if source else bundled_dir()
    if src is None:
        raise RuntimeError("当前安装缺少系统媒体组件，请重新安装应用或运行 setup.sh")
    missing = [name for name in (SCRIPT, FRAMEWORK, TEST_CLIENT) if not (src / name).exists()]
    if missing:
        raise ValueError("系统媒体组件不完整：" + "、".join(missing))
    target = install_dir()
    stage = target.with_name(target.name + ".installing")
    previous = target.with_name(target.name + ".previous")
    _rmtree(stage)
    _rmtree(previous)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, stage, symlinks=True)
    ok, message = probe(stage)
    if not ok:
        _rmtree(stage)
        raise RuntimeError(message)
    version_file = src / "VERSION"
    manifest = {"version": version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else "",
                "installed_at": _now(), "healthy": True, "checked_at": _now()}
    (stage / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if target.exists():
        target.rename(previous)
    try:
        stage.rename(target)
    except OSError:
        if previous.exists():
            previous.rename(target)
        raise
    _rmtree(previous)
    return status()


def uninstall() -> dict:
    """Remove the installed adapter; the media provider returns to the Apple Events source."""
    _rmtree(install_dir())
    return status()


def probe(directory: Path) -> tuple[bool, str]:
    """Run the adapter's own self test: a non-zero exit means the host is not entitled."""
    try:
        result = subprocess.run(
            [PERL, str(directory / SCRIPT), str(directory / FRAMEWORK), str(directory / TEST_CLIENT), "test"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"系统媒体组件无法运行：{exc}"
    if result.returncode == 0:
        return True, ""
    detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
    return False, "当前系统拒绝了系统媒体读取" + (f"：{detail[-1]}" if detail else "")


def _manifest() -> dict:
    try:
        data = json.loads((install_dir() / MANIFEST).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _rmtree(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

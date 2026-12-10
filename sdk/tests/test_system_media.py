"""The optional system wide media source. No helper, perl host or MediaRemote call is started."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from neos75screen.live import platform_mac, system_media


def bundle(root: Path, version: str = "0.9.1") -> Path:
    (root / system_media.FRAMEWORK).mkdir(parents=True)
    (root / system_media.SCRIPT).write_text("#!/usr/bin/perl\n", encoding="utf-8")
    (root / system_media.TEST_CLIENT).write_text("", encoding="utf-8")
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    return root


@pytest.fixture
def target(tmp_path, monkeypatch):
    path = tmp_path / "data/media-remote"
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("NEOS75_MEDIA_DIR", str(path))
    return path


def test_status_without_install(target):
    status = system_media.status()
    assert status["installed"] is False
    assert status["path"] == str(target)
    assert system_media.enabled_dir() is None


def test_install_probe_uninstall(target, tmp_path, monkeypatch):
    monkeypatch.setattr(system_media, "probe", lambda directory: (True, ""))
    status = system_media.install(bundle(tmp_path / "shipped"))
    assert status["installed"] and status["healthy"] is True and status["version"] == "0.9.1"
    assert (target / system_media.MANIFEST).is_file()
    assert system_media.enabled_dir() == target
    assert not (target.parent / "media-remote.installing").exists()
    assert system_media.uninstall()["installed"] is False
    assert not target.exists()


def test_install_rejects_incomplete_bundle(target, tmp_path, monkeypatch):
    source = tmp_path / "shipped"
    source.mkdir()
    (source / system_media.SCRIPT).write_text("x", encoding="utf-8")
    monkeypatch.setattr(system_media, "probe", lambda directory: (True, ""))
    with pytest.raises(ValueError, match="不完整"):
        system_media.install(source)
    assert system_media.status()["installed"] is False


def test_failed_probe_leaves_nothing_behind(target, tmp_path, monkeypatch):
    monkeypatch.setattr(system_media, "probe", lambda directory: (False, "当前系统拒绝了系统媒体读取"))
    with pytest.raises(RuntimeError, match="拒绝"):
        system_media.install(bundle(tmp_path / "shipped"))
    assert not target.exists()
    assert not (target.parent / "media-remote.installing").exists()


def test_install_replaces_previous_copy(target, tmp_path, monkeypatch):
    monkeypatch.setattr(system_media, "probe", lambda directory: (True, ""))
    system_media.install(bundle(tmp_path / "one"))
    (target / "stale.txt").write_text("old", encoding="utf-8")
    system_media.install(bundle(tmp_path / "two"))
    assert not (target / "stale.txt").exists()


def test_media_source_uses_the_installed_adapter(target, tmp_path, monkeypatch):
    monkeypatch.setattr(system_media, "probe", lambda directory: (True, ""))
    system_media.install(bundle(tmp_path / "shipped"))
    calls = []
    stop = threading.Event()

    class Stream:
        def read(self, _timeout):
            stop.set()
            return [{"status": "ok", "has_media": True, "title": "Song"}]

        def close(self):
            calls.append(("closed",))

    monkeypatch.setattr(platform_mac, "_JsonLines", lambda *args: (calls.append(args), Stream())[1])
    rows = []
    platform_mac.MacMediaSource().run(stop, 1, lambda row, status: rows.append((row, status)))
    assert calls[0][:2] == ("media-watch", "--interval")
    assert "--system-media" in calls[0] and str(target) in calls[0]
    assert rows == [({"status": "ok", "has_media": True, "title": "Song"}, "ok")]


def test_media_source_without_install_keeps_apple_events(target, monkeypatch):
    calls = []
    stop = threading.Event()

    class Stream:
        def read(self, _timeout):
            stop.set()
            return []

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(platform_mac, "_JsonLines", lambda *args: (calls.append(args), Stream())[1])
    platform_mac.MacMediaSource().run(stop, 1, lambda row, status: None)
    assert calls[0] == ("media-watch", "--interval", "1")
    assert calls[1] == "closed"

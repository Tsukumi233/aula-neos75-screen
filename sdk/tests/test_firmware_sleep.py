"""Keyboard firmware-managed wired sleep (V3.0.7+) compatibility tests."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

from PIL import Image

from neos75screen.errors import Timeout
from neos75screen.live import runner
from neos75screen.screen import Screen, _DisplayTrace
from neos75screen.service.engine import Engine


def _widget(tmp_path: Path) -> Path:
    page = tmp_path / "a.html"
    page.write_text("<body>ok</body>", encoding="utf-8")
    return page


def _runner(tmp_path: Path, logs: list[str]) -> runner.WidgetRunner:
    return runner.WidgetRunner([_widget(tmp_path)], out_dir=tmp_path / "out",
                               interval=0.02, log=logs.append)


def test_sender_enters_firmware_sleep_after_three_ba_timeouts(monkeypatch, tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    sender = runner._Sender(wrunner)
    wrunner._sender = sender
    monkeypatch.setattr(wrunner, "_screen_enum", lambda: True)
    monkeypatch.setattr(wrunner, "_sleep_probe", lambda: False)
    monkeypatch.setattr(wrunner, "_show", Mock(side_effect=lambda *_a, **_kw: (
        setattr(sender, "frame", Image.new("RGB", (480, 360))),
        (_ for _ in ()).throw(Timeout("BA: no ACK for a BA block")),
    )[1]))
    sender.frame = Image.new("RGB", (480, 360))
    sender.force = True
    sender.start()
    deadline = time.monotonic() + 4.0
    while not wrunner._firmware_sleep and time.monotonic() < deadline:
        time.sleep(0.02)
    assert wrunner._firmware_sleep is True
    assert any("keyboard firmware sleep" in line for line in logs)
    monkeypatch.setattr(wrunner, "_sleep_probe", lambda: True)
    deadline = time.monotonic() + 3.0
    while wrunner._firmware_sleep and time.monotonic() < deadline:
        time.sleep(0.02)
    sender.stopping = True
    with sender.cv:
        sender.cv.notify_all()
    sender.join(timeout=2.0)
    assert wrunner._firmware_sleep is False
    assert any("keyboard awake" in line for line in logs)
    assert sender.fatal is None


def test_firmware_sleep_pauses_screen_and_notifies(tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner.screen = SimpleNamespace(sleep_paused=False)
    events: list[bool] = []
    wrunner.on_firmware_sleep_change = events.append

    wrunner._set_firmware_sleep(True)
    assert wrunner.screen.sleep_paused is True
    assert events == [True]
    assert wrunner._keyboard_status() == {}

    wrunner._sleep_probe = lambda: True
    wrunner._set_firmware_sleep(False)
    assert wrunner.screen.sleep_paused is False
    assert events == [True, False]


def test_kick_screen_backlight_writes_falling_edge() -> None:
    engine = Engine.__new__(Engine)
    logs: list[str] = []
    engine.log = logs.append
    screen = SimpleNamespace(
        capabilities=SimpleNamespace(live_backlight=True),
        diag=Mock(return_value=SimpleNamespace(backlight_override=False,
                                               backlight_percent=80, stock_backlight_percent=80)),
        set_backlight=Mock(),
    )
    engine._screen = screen
    engine._kick_screen_backlight()
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert any("screen backlight restored to 80%" in line for line in logs)


def test_sleep_hint_depends_on_proximity_switch() -> None:
    engine = Engine.__new__(Engine)
    engine._set_runner = Mock()
    engine._kick_screen_backlight = Mock()
    engine.wired_sleep = SimpleNamespace(proximity_wake=1)
    engine._on_firmware_sleep_change(True)
    assert engine._set_runner.call_args.args[2] == "KEYBOARD_SLEEP"
    assert "挥手或按任意键唤醒" in engine._set_runner.call_args.args[1]

    engine.wired_sleep.proximity_wake = 0
    engine._on_firmware_sleep_change(True)
    assert "按任意键唤醒" in engine._set_runner.call_args.args[1]
    assert "挥手" not in engine._set_runner.call_args.args[1]


def test_firmware_sleep_resets_latched_dual_error_and_trace() -> None:
    screen = Screen.__new__(Screen)
    screen.use_dual_hid = True
    screen._dual_supported = True
    screen.dual_hid_error = "FRAME_DONE reply: dual HID reply missing for 0x10"
    screen._trace = _DisplayTrace()
    screen._trace.fail(screen._trace.latest, Timeout("dual HID reply missing for 0x10"))
    assert not screen.dual_hid_active and screen._trace.snapshot()["first_error"]

    assert screen.reset_after_firmware_sleep() is True
    assert screen.dual_hid_active
    assert screen.dual_hid_error is None
    assert screen._trace.snapshot()["first_error"] is None
    assert screen.reset_after_firmware_sleep() is False


def test_firmware_sleep_notifies_screen_to_clear_transfer_error(tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    calls: list[bool] = []
    wrunner.screen = SimpleNamespace(sleep_paused=False,
                                     reset_after_firmware_sleep=lambda: calls.append(True) or True)
    wrunner._set_firmware_sleep(True)
    assert calls == [True]
    assert any("cleared transfer error" in line for line in logs)
    assert wrunner.screen.sleep_paused is True


def _panel_engine(tmp_path: Path, logs: list[str]) -> tuple[Engine, Mock]:
    engine = Engine.__new__(Engine)
    engine.config = tmp_path / "app.json"
    engine.log = logs.append
    engine.wired_sleep = SimpleNamespace(proximity_wake=0)
    engine._set_runner = Mock()
    screen = SimpleNamespace(
        capabilities=SimpleNamespace(live_backlight=True),
        diag=Mock(return_value=SimpleNamespace(backlight_override=False,
                                               backlight_percent=80, stock_backlight_percent=80)),
        set_backlight=Mock(),
    )
    engine._screen = screen
    return engine, screen


def test_firmware_sleep_persists_dark_panel_and_restores_after_restart(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, _ = _panel_engine(tmp_path, logs)
    engine._on_firmware_sleep_change(True)
    marker = tmp_path / "screen-panel-dark"
    assert marker.exists()

    # The daemon restarts while the keyboard sleeps: a fresh Engine shares only the data dir.
    fresh, screen = _panel_engine(tmp_path, logs)
    assert fresh._panel_dark_pending() is True
    assert fresh._restore_panel_if_dark() is True
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not marker.exists()
    assert fresh._restore_panel_if_dark() is False
    assert screen.set_backlight.call_count == 2


def test_firmware_wake_clears_dark_panel_marker(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine._on_firmware_sleep_change(True)
    marker = tmp_path / "screen-panel-dark"
    assert marker.exists()
    engine._on_firmware_sleep_change(False)
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not marker.exists()
    assert engine._set_runner.call_args.args[0] == "running"


def test_failed_backlight_kick_keeps_marker_for_retry(tmp_path: Path) -> None:
    from neos75screen.errors import ProtocolError

    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine._on_firmware_sleep_change(True)
    marker = tmp_path / "screen-panel-dark"
    screen.set_backlight.side_effect = ProtocolError("device refused live backlight (requires armed session)")
    assert engine._restore_panel_if_dark() is False
    assert marker.exists()
    screen.set_backlight.side_effect = None
    screen.set_backlight.reset_mock()
    assert engine._restore_panel_if_dark() is True
    assert not marker.exists()

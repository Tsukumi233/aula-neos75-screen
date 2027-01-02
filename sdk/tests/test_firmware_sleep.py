"""Keyboard firmware-managed wired sleep (V3.0.7+) compatibility tests."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch, call

import pytest
from PIL import Image

from neos75screen.errors import DeviceLost, ProtocolError, Timeout
from neos75screen.live import runner
from neos75screen.screen import Screen, _DisplayTrace
from neos75screen.service import engine as engine_mod
from neos75screen.service.engine import (APPEAR_WAIT_S, Engine, LONG_ABSENCE_S, SLEEP_HANDOFF_S,
                                         TRIAL_BOOT_WAIT_S, WAKE_SETTLE_S)
from neos75screen.service.wired_sleep import WiredSleep


def _widget(tmp_path: Path) -> Path:
    page = tmp_path / "a.html"
    page.write_text("<body>ok</body>", encoding="utf-8")
    return page


def _runner(tmp_path: Path, logs: list[str]) -> runner.WidgetRunner:
    return runner.WidgetRunner([_widget(tmp_path)], out_dir=tmp_path / "out",
                               interval=0.02, log=logs.append)


def test_sender_enters_firmware_sleep_after_three_ba_timeouts(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, "SLEEP_PROBE_INTERVAL_S", 0.05)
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
    deadline = time.monotonic() + 3.0
    while not wrunner._firmware_sleep and time.monotonic() < deadline:
        time.sleep(0.01)
    assert wrunner._firmware_sleep is True
    assert any("keyboard firmware sleep" in line for line in logs)
    monkeypatch.setattr(wrunner, "_sleep_probe", lambda: True)
    deadline = time.monotonic() + 2.0
    while wrunner._firmware_sleep and time.monotonic() < deadline:
        time.sleep(0.01)
    sender.stopping = True
    with sender.cv:
        sender.cv.notify_all()
    sender.join(timeout=2.0)
    assert wrunner._firmware_sleep is False
    assert any("keyboard awake" in line for line in logs)
    assert wrunner._force.is_set()
    assert sender.fatal is None
    assert sender.lost is None


def test_sender_handles_device_lost_during_sleep_probe(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, "SLEEP_PROBE_INTERVAL_S", 0.02)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner._firmware_sleep = True
    wrunner._wake.clear()
    monkeypatch.setattr(wrunner, "_sleep_probe", Mock(side_effect=DeviceLost(OSError("unplugged"))))
    sender = runner._Sender(wrunner)
    wrunner._sender = sender
    sender.start()
    sender.join(timeout=2.0)
    assert not sender.is_alive()
    assert sender.fatal is None
    assert isinstance(sender.lost, DeviceLost)
    assert wrunner._wake.is_set()


def test_sender_detects_unplug_during_sleep_when_probe_returns_false(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, "SLEEP_PROBE_INTERVAL_S", 0.02)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner._firmware_sleep = True
    wrunner._wake.clear()
    monkeypatch.setattr(wrunner, "_sleep_probe", lambda: False)
    monkeypatch.setattr(wrunner, "_screen_enum", lambda: False)
    sender = runner._Sender(wrunner)
    wrunner._sender = sender
    sender.start()
    sender.join(timeout=2.0)
    assert not sender.is_alive()
    assert sender.fatal is None
    assert isinstance(sender.lost, DeviceLost)
    assert wrunner._wake.is_set()


def test_sleep_probe_prefers_status_and_does_not_flap_without_probe(tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    status = Mock(return_value=SimpleNamespace(armed=False, visible=False))
    wrunner.screen = SimpleNamespace(capabilities=SimpleNamespace(telemetry=False), status=status)
    assert wrunner._sleep_probe() is True
    assert status.call_count == 1

    # No status() and no telemetry capability must return False instead of flapping awake immediately.
    wrunner.screen = SimpleNamespace(capabilities=SimpleNamespace(telemetry=False))
    assert wrunner._sleep_probe() is False


def test_static_page_enters_firmware_sleep_after_three_telemetry_timeouts(monkeypatch, tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner.keyboard_interval = 0.0
    wrunner.screen = SimpleNamespace(
        sleep_paused=False,
        capabilities=SimpleNamespace(telemetry=True),
        keyboard=Mock(side_effect=Timeout("no reply to 3B 05")),
    )
    monkeypatch.setattr(wrunner, "_screen_enum", lambda: True)
    for _ in range(runner.SLEEP_ACK_FAILURES - 1):
        wrunner._keyboard_status()
        assert wrunner._firmware_sleep is False
    wrunner._keyboard_status()
    assert wrunner._firmware_sleep is True
    assert wrunner.screen.sleep_paused is True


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


def test_kick_screen_backlight_writes_falling_edge(monkeypatch) -> None:
    engine = Engine.__new__(Engine)
    logs: list[str] = []
    engine.log = logs.append
    screen = SimpleNamespace(
        capabilities=SimpleNamespace(live_backlight=True, hw_diag=True),
        diag=Mock(return_value=SimpleNamespace(backlight_override=False,
                                               backlight_percent=80, stock_backlight_percent=80)),
        set_backlight=Mock(return_value=SimpleNamespace(percent=80, override=False)),
    )
    engine._screen = screen
    sleeps: list[float] = []
    monkeypatch.setattr(engine_mod.time, "sleep", sleeps.append)
    assert engine._kick_screen_backlight() is True
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert sleeps == [engine_mod.BACKLIGHT_EDGE_HOLD_S]
    assert any("screen backlight restored to 80%" in line for line in logs)


def test_kick_screen_backlight_respects_claims_hw_diag_and_recovers_half_failure(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine._backlight_lock = threading.RLock()
    engine._backlight_claims = {"standby": {"percent": 80, "override": False}}
    assert engine._kick_screen_backlight() is False
    assert screen.set_backlight.call_count == 0

    engine._backlight_claims.clear()
    screen.capabilities = SimpleNamespace(live_backlight=True, hw_diag=False)
    assert engine._kick_screen_backlight() is False
    assert screen.diag.call_count == 0

    # First call writes 0, second call fails; next retry sees diag=0/override=True and still restores stock.
    screen.capabilities = SimpleNamespace(live_backlight=True, hw_diag=True)
    screen.set_backlight.side_effect = [SimpleNamespace(percent=0, override=True), Timeout("restore timeout")]
    assert engine._kick_screen_backlight() is False
    screen.diag.return_value = SimpleNamespace(backlight_override=True, backlight_percent=0, stock_backlight_percent=80)
    screen.set_backlight.side_effect = [
        SimpleNamespace(percent=0, override=True),
        SimpleNamespace(percent=80, override=False),
    ]
    assert engine._kick_screen_backlight() is True
    assert screen.set_backlight.call_args_list[-2:] == [call(0), call(None)]
    assert engine.backlight == {"percent": 80, "override": False, "stock_percent": 80}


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


def test_firmware_sleep_resets_windows_concurrent_error_but_preserves_older_faults() -> None:
    # Sleep-induced Windows concurrent error (no confirmed frames since the error) is cleared.
    screen = Screen.__new__(Screen)
    screen.use_dual_hid = True
    screen._dual_supported = True
    screen.dual_hid_serialized = True
    screen.dual_hid_concurrent_error = "FRAME_DONE reply: timeout"
    screen._dual_concurrent_confirmed = 5
    screen._dual_concurrent_auto_serialized = True
    screen.dual_hid_error = "FRAME_DONE reply: timeout"
    screen._dual_error_confirmed = 5
    screen._trace = _DisplayTrace()
    screen._trace.confirmed = 5
    screen._trace.fail(screen._trace.latest, Timeout("timeout"))

    assert screen.reset_after_firmware_sleep() is True
    assert screen.dual_hid_error is None
    assert screen.dual_hid_concurrent_error is None
    assert screen.dual_hid_serialized is False
    assert screen._trace.snapshot()["first_error"] is None

    # A real fault observed earlier in the session (confirmed frames advanced afterward) is preserved.
    screen.dual_hid_error = "EP0 Feature 1/1: failed"
    screen._dual_error_confirmed = 5
    screen.dual_hid_concurrent_error = "EP0 Feature 1/1: failed"
    screen._dual_concurrent_confirmed = 5
    screen.dual_hid_serialized = True
    screen._dual_concurrent_auto_serialized = True
    screen._trace.confirmed = 5
    screen._trace.fail(screen._trace.latest, Timeout("old fault"))
    screen._trace.confirmed = 20

    assert screen.reset_after_firmware_sleep() is False
    assert screen.dual_hid_error == "EP0 Feature 1/1: failed"
    assert screen.dual_hid_concurrent_error == "EP0 Feature 1/1: failed"
    assert screen.dual_hid_serialized is True
    assert screen._trace.snapshot()["first_error"] is not None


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


def _panel_engine(tmp_path: Path, logs: list[str]) -> tuple[Engine, SimpleNamespace]:
    engine = Engine.__new__(Engine)
    engine.config = tmp_path / "app.json"
    engine.log = logs.append
    engine.wired_sleep = SimpleNamespace(proximity_wake=0)
    engine._set_runner = Mock()
    engine._backlight_lock = threading.RLock()
    engine._backlight_claims = {}
    engine._history_lock = threading.Lock()
    engine._trace_id = "sess1"
    engine._trace_seen = (False, False)
    engine._trace_error_confirmed = 0
    engine._panel_dark_after_confirmed = 0
    engine._panel_dark_retry_at = 0.0
    engine._kick_restore_target = None
    engine.bus = SimpleNamespace(publish=Mock())
    screen = SimpleNamespace(
        sleep_paused=False,
        capabilities=SimpleNamespace(live_backlight=True, hw_diag=True),
        diag=Mock(return_value=SimpleNamespace(backlight_override=False,
                                               backlight_percent=80, stock_backlight_percent=80)),
        set_backlight=Mock(return_value=SimpleNamespace(percent=80, override=False)),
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
    # Long sleep (> SHORT_SLEEP_WINDOW_S): wake immediately attempts the backlight edge.
    engine._firmware_sleep_started_at = time.monotonic() - engine_mod.SHORT_SLEEP_WINDOW_S - 1.0
    engine._on_firmware_sleep_change(False)
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not marker.exists()
    assert engine._set_runner.call_args.args[0] == "running"


def test_failed_backlight_kick_keeps_marker_for_retry(tmp_path: Path) -> None:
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


def test_sleep_skips_premature_recovery_and_retries_dark_panel_after_new_frame(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    trace = {"confirmed": 10, "first_error": None}
    screen.display_trace = lambda: dict(trace)

    # Normal running confirms frames, then sleep triggers a timeout error.
    engine._record_display("sample", screen)
    trace["first_error"] = {"kind": "Timeout"}
    engine._record_display("sample", screen)
    assert engine.bus.publish.call_args_list[-1] == call("display_trace", {"session_id": "sess1", "event": "transfer_error"})

    # Enter firmware sleep: sleep_paused is True and first_error is cleared immediately.
    screen.sleep_paused = True
    trace["first_error"] = None
    engine._on_firmware_sleep_change(True)
    engine.bus.publish.reset_mock()
    screen.set_backlight.reset_mock()

    # Sampling while still asleep must NOT publish transfer_recovered or write backlight.
    engine._record_display("sample", screen)
    assert engine.bus.publish.call_count == 0
    assert screen.set_backlight.call_count == 0

    # Keyboard wakes after a long sleep (> HOST_TIMEOUT), so rt.armed expired and the immediate wake kick fails.
    engine._firmware_sleep_started_at = time.monotonic() - engine_mod.SHORT_SLEEP_WINDOW_S - 1.0
    screen.sleep_paused = False
    screen.set_backlight.side_effect = ProtocolError("device refused live backlight (requires armed session)")
    engine._on_firmware_sleep_change(False)
    assert (tmp_path / "screen-panel-dark").exists()
    engine.bus.publish.reset_mock()
    screen.set_backlight.side_effect = None
    screen.set_backlight.reset_mock()

    # Before a post-wake frame confirms (confirmed is still 10), do not declare recovery or retry yet.
    engine._record_display("sample", screen)
    assert engine.bus.publish.call_count == 0
    assert screen.set_backlight.call_count == 0

    # Once a post-wake frame confirms (11 > 10), publish transfer_recovered AND restore the dark panel.
    trace["confirmed"] = 11
    engine._record_display("sample", screen)
    assert call("display_trace", {"session_id": "sess1", "event": "transfer_recovered"}) in engine.bus.publish.call_args_list
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not (tmp_path / "screen-panel-dark").exists()


def test_first_frame_without_dark_marker_does_not_flash_backlight(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    screen.display_trace = lambda: {"confirmed": 1, "first_error": None}
    engine._record_display("sample", screen)
    assert screen.set_backlight.call_count == 0
    assert call("display_trace", {"session_id": "sess1", "event": "first_frame"}) in engine.bus.publish.call_args_list


def test_wait_for_screen_boot_fast_wake_bounds_and_early_loss_priority(tmp_path: Path, monkeypatch) -> None:
    logs: list[str] = []
    engine, _ = _panel_engine(tmp_path, logs)
    engine._set_device = Mock()
    engine._record_display = Mock()
    engine._interrupt = SimpleNamespace(wait=Mock(return_value=False))
    engine._early_loss_at = None
    engine._wake_fast_failed = False

    now = 1000.0
    monkeypatch.setattr(engine_mod, "time", SimpleNamespace(time=time.time, monotonic=lambda: now))

    # Recent wake without early loss uses WAKE_SETTLE_S (2 s).
    engine._sleep_wake_at = now - 5.0
    assert engine._wait_for_screen_boot() is True
    assert engine._interrupt.wait.call_args.args == (WAKE_SETTLE_S,)

    # Past SLEEP_HANDOFF_S, revert to full APPEAR_WAIT_S (20 s).
    engine._sleep_wake_at = now - (SLEEP_HANDOFF_S + 1.0)
    assert engine._wait_for_screen_boot() is True
    assert engine._interrupt.wait.call_args.args == (APPEAR_WAIT_S,)

    # An early-loss trial window always overrides recent_wake (never bypass 85 s boot protection).
    engine._sleep_wake_at = now - 1.0
    engine._early_loss_at = now - (LONG_ABSENCE_S + 5.0)
    engine._interrupt.wait.reset_mock()
    engine._interrupt.wait.side_effect = lambda _d: True  # return immediately on first chunk
    monkeypatch.setattr("neos75screen.transport.screen_present", lambda: True)
    engine._wait_for_screen_boot()
    assert engine._record_display.call_args.kwargs["wait_s"] == int(TRIAL_BOOT_WAIT_S)


def test_proximity_wake_probed_even_when_wired_sleep_disabled_and_synced_on_write(tmp_path: Path) -> None:
    ws = WiredSleep(Mock(), Mock(), tmp_path / "wired_sleep_recovery.json")
    assert ws.enabled is False and ws.needs_probe is False and ws.proximity_wake is None

    engine = Engine.__new__(Engine)
    engine.fake = False
    engine.wired_sleep = ws
    engine.device_state = "connected"
    engine._runner = SimpleNamespace(_firmware_sleep=False)
    engine._kb_probing = False
    engine._kb_probe = {}
    engine._kb_probe_at = float("-inf")
    engine.keyboard = {}
    engine.log = lambda _msg: None
    done = threading.Event()

    def fake_read() -> dict:
        done.set()
        return {"connection": "wired", "minutes": 5, "proximity_wake": 1}

    engine.kb = SimpleNamespace(
        wired_sleep_read=fake_read,
        set_system=Mock(side_effect=lambda _item, val: val),
    )
    engine._probe_keyboard_for_sleep()
    assert done.wait(2.0)
    deadline = time.monotonic() + 2.0
    while ws.proximity_wake is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ws.proximity_wake == 1
    assert ws.status()["proximity_wake"] == "enabled"

    # Manual VIA item 9 write immediately updates wired_sleep status without waiting for a probe.
    assert engine.set_keyboard_system(9, 0) == 0
    assert ws.proximity_wake == 0
    assert ws.status()["proximity_wake"] == "disabled"


def test_screen_close_skips_leave_while_sleep_paused() -> None:
    screen = Screen.__new__(Screen)
    screen._closed = False
    screen._keepalive = None
    screen._press_hook = None
    screen._entered = True
    screen.sleep_paused = True
    screen._t = SimpleNamespace(lost=None, close=Mock())
    screen._state = threading.Condition()
    screen._hub = SimpleNamespace(close=Mock())
    screen.leave = Mock()

    screen.close(leave=True)
    assert screen.leave.call_count == 0
    assert screen._t.close.call_count == 1


def test_run_loop_fast_wake_handshake_failure_falls_back_to_full_boot_wait(tmp_path: Path, monkeypatch) -> None:
    from neos75screen.service.paths import Settings

    logs: list[str] = []
    engine = Engine.__new__(Engine)
    engine.config = tmp_path / "app.json"
    engine.fake = False
    engine.settings = Settings()
    engine.log = logs.append
    engine._lock = threading.RLock()
    engine._backlight_lock = threading.RLock()
    engine._backlight_claims = {}
    engine._history_lock = threading.Lock()
    engine._trace_id = None
    engine._trace_seen = (False, False)
    engine._trace_error_confirmed = 0
    engine._panel_dark_after_confirmed = 0
    engine._panel_dark_retry_at = 0.0
    engine._kick_restore_target = None
    engine._verification = None
    engine._serial_builds = set()
    engine._ba_builds = set()
    engine._early_loss_at = None
    engine._sleep_wake_at = time.monotonic()
    engine._wake_fast_failed = False
    engine._want_run = True
    engine._runner = None
    engine._screen = None
    engine._fake_device = None
    engine.device_state = "absent"
    engine.device_info = {}
    engine.wired_sleep = None
    engine.knobs = SimpleNamespace(reset_state=Mock())
    engine.capabilities = SimpleNamespace(on_media_track=Mock())
    engine._on_foreground_change = Mock()
    engine._on_runner_subscriptions_changed = Mock()
    engine._update_verification = Mock()
    engine._set_device = Mock()
    engine._set_runner = Mock()
    engine._record_display = Mock()
    engine._interrupt = SimpleNamespace(wait=Mock(return_value=False))

    waits: list[float] = []

    def fake_wait() -> bool:
        recent_wake = engine._sleep_wake_at is not None and not engine._wake_fast_failed
        waits.append(WAKE_SETTLE_S if recent_wake else APPEAR_WAIT_S)
        if len(waits) >= 2:
            engine._want_run = False
            return False
        return True

    engine._wait_for_screen_boot = fake_wait
    # First open after 2 s wake wait fails with handshake not ready (screen was actually booting).
    fake_screen = SimpleNamespace(realtime=False, close=Mock())
    engine._open_screen = Mock(return_value=fake_screen)
    engine._describe_device = Mock(return_value={})
    monkeypatch.setattr("neos75screen.transport.screen_present", lambda: True)

    engine._run_loop(recovering=True)
    assert waits == [WAKE_SETTLE_S, APPEAR_WAIT_S]
    assert engine._wake_fast_failed is True
    assert engine._sleep_wake_at is None
    assert any("唤醒后握手未就绪" in line for line in logs)


def test_single_timeout_then_wake_recovers_dual_and_backlight(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.0)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner.keyboard_interval = 0.0
    reset = Mock(return_value=True)
    wrunner.screen = SimpleNamespace(
        sleep_paused=False,
        capabilities=SimpleNamespace(telemetry=True),
        display_trace=lambda: {"confirmed": 12},
        keyboard=Mock(side_effect=[
            Timeout("no reply to 3B 05"),
            SimpleNamespace(battery=100, reported=True, charging=False, link="wired"),
        ]),
        reset_after_firmware_sleep=reset,
    )
    recovered: list[bool] = []
    wrunner.on_transport_recovered = lambda: recovered.append(True)

    # One timeout is not enough to announce sleep; the keyboard woke before the 3rd poll.
    wrunner._keyboard_status()
    assert wrunner._stall_pending is True and wrunner._firmware_sleep is False
    assert wrunner._stall_confirmed == 12
    assert recovered == [] and reset.call_count == 0

    wrunner._keyboard_status()
    assert wrunner._stall_pending is False
    assert reset.call_args == call(min_confirmed=12)
    assert recovered == [True]
    assert any("keyboard awake: resuming screen transfer" in line for line in logs)
    assert any("cleared transfer error" in line for line in logs)


def test_sender_timeout_then_success_runs_stall_recovery(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.0)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    sender = runner._Sender(wrunner)
    wrunner._sender = sender
    reset = Mock(return_value=True)
    wrunner.screen = SimpleNamespace(
        sleep_paused=False,
        display_trace=lambda: {"confirmed": 7},
        reset_after_firmware_sleep=reset,
    )
    recovered: list[bool] = []
    wrunner.on_transport_recovered = lambda: recovered.append(True)
    attempts = {"n": 0}

    def show(*_a, **_kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise Timeout("BA: no ACK for a BA block")
        return None

    monkeypatch.setattr(wrunner, "_show", Mock(side_effect=show))
    monkeypatch.setattr(wrunner, "_screen_enum", lambda: True)
    sender.frame = Image.new("RGB", (480, 360))
    sender.force = True
    sender.start()
    deadline = time.monotonic() + 3.0
    while not wrunner._stall_pending and time.monotonic() < deadline:
        time.sleep(0.01)
    assert wrunner._stall_pending is True and wrunner._firmware_sleep is False

    sender.frame = Image.new("RGB", (480, 360))
    sender.force = True
    with sender.cv:
        sender.cv.notify_all()
    deadline = time.monotonic() + 3.0
    while not recovered and time.monotonic() < deadline:
        time.sleep(0.01)
    sender.stopping = True
    with sender.cv:
        sender.cv.notify_all()
    sender.join(timeout=2.0)
    assert recovered == [True]
    assert reset.call_args == call(min_confirmed=7)
    assert sender.fatal is None and sender.lost is None


def test_forced_and_min_confirmed_reset_scope() -> None:
    screen = Screen.__new__(Screen)
    screen.use_dual_hid = True
    screen._dual_supported = True
    screen.dual_hid_error = "FRAME_DONE reply: dual HID reply missing for 0x10"
    screen._dual_error_confirmed = 5
    screen._trace = _DisplayTrace()
    screen._trace.confirmed = 5
    screen._trace.fail(screen._trace.latest, Timeout("dual HID reply missing for 0x10"))
    screen._trace.confirmed = 20  # slower BA frames confirmed after the timeout

    # Without force/min_confirmed, or with a later stall at confirmed=20, an older error at 5 is preserved.
    assert screen.reset_after_firmware_sleep() is False
    assert screen.reset_after_firmware_sleep(min_confirmed=20) is False
    assert screen.dual_hid_error is not None
    assert screen._trace.snapshot()["first_error"] is not None

    # A stall that began at confirmed=5 clears the error recorded at 5 even after BA frame 20 confirmed.
    assert screen.reset_after_firmware_sleep(min_confirmed=5) is True
    assert screen.dual_hid_error is None
    assert screen.dual_hid_active
    assert screen._trace.snapshot()["first_error"] is None

    # Explicit force=True remains supported.
    screen.dual_hid_error = "FRAME_DONE reply: forced"
    screen._dual_error_confirmed = 1
    screen._trace.confirmed = 1
    screen._trace.fail(screen._trace.latest, Timeout("forced"))
    screen._trace.confirmed = 25
    assert screen.reset_after_firmware_sleep(force=True) is True
    assert screen.dual_hid_error is None
    assert screen._trace.snapshot()["first_error"] is None


def test_engine_transport_recovered_kicks_backlight_edge_and_persists_on_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(engine_mod.time, "sleep", lambda _s: None)
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine._on_transport_recovered()
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not (tmp_path / "screen-panel-dark").exists()
    assert any("screen backlight restored to 80%" in line for line in logs)

    # A failed kick persists screen-panel-dark so the next confirmed frame retries recovery.
    screen.set_backlight.reset_mock()
    screen.set_backlight.side_effect = ProtocolError("device refused live backlight (requires armed session)")
    engine._on_transport_recovered()
    assert (tmp_path / "screen-panel-dark").exists()

    # An active backlight claim (e.g. standby) skips cleanly without creating a dark marker.
    (tmp_path / "screen-panel-dark").unlink()
    screen.set_backlight.side_effect = None
    engine._backlight_claims = {"standby": {"percent": 80, "override": False}}
    engine._on_transport_recovered()
    assert not (tmp_path / "screen-panel-dark").exists()


def test_sleep_probe_reconnects_when_keyboard_woke_but_screen_link_stalled() -> None:
    logs: list[str] = []
    screen = SimpleNamespace(capabilities=SimpleNamespace(),
                             status=Mock(side_effect=Timeout("no reply to 3B 04")))
    wrunner = runner.WidgetRunner(["a.html"], screen=screen, log=logs.append)
    wrunner._firmware_sleep = True
    wrunner.keyboard_awake = lambda: True
    for _ in range(runner.SLEEP_PROBE_STALL_HOPS - 1):
        assert wrunner._sleep_probe() is False
    with pytest.raises(DeviceLost):
        wrunner._sleep_probe()
    assert any("screen link stalled" in line for line in logs)

    wrunner._firmware_sleep = True
    wrunner.keyboard_awake = lambda: False
    for _ in range(runner.SLEEP_PROBE_STALL_HOPS + 1):
        assert wrunner._sleep_probe() is False


def test_keyboard_awake_via_reports_via_state_and_marks_wake(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, _ = _panel_engine(tmp_path, logs)
    engine._kb_probe = {}
    engine._sleep_wake_at = None
    engine._wake_probe = Mock(return_value={"connection": "wired", "minutes": 5, "proximity_wake": 1})
    assert engine._keyboard_awake_via() is True
    assert engine._sleep_wake_at is not None
    assert engine._kb_probe["minutes"] == 5

    # A 2.4G dongle response must not be mistaken for a wired keyboard wake.
    engine._kb_probe = {}
    engine._sleep_wake_at = None
    engine._wake_probe = Mock(return_value={"connection": "2.4g", "minutes": 5, "proximity_wake": 1})
    assert engine._keyboard_awake_via() is False
    assert engine._sleep_wake_at is None

    engine._kb_probe = {}
    engine._sleep_wake_at = None
    engine._wake_probe = Mock(side_effect=Timeout("no reply"))
    assert engine._keyboard_awake_via() is False
    assert engine._sleep_wake_at is None


def test_via_wake_probe_runs_in_a_subprocess(tmp_path: Path) -> None:
    """The probe subprocess may die natively (IOKit SIGTRAP): the service only loses the result."""
    engine, _ = _panel_engine(tmp_path, [])
    engine.kb = SimpleNamespace(definition={"name": "fake"})

    class Proc:
        def __init__(self, returncode: int, stdout: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout

    captured: list[list] = []

    def fake_run(argv, **kwargs):  # noqa: ANN001, ANN202
        captured.append(argv)
        return Proc(0, json.dumps({"connection": "wired", "minutes": 5, "proximity_wake": 1}) + "\n")

    with patch.object(engine_mod.subprocess, "run", fake_run):
        assert engine._subprocess_via_wake_probe() == {"connection": "wired", "minutes": 5, "proximity_wake": 1}
    assert captured and captured[0][0] == engine_mod.sys.executable and "-c" in captured[0]
    assert json.dumps({"name": "fake"}) in captured[0]

    # A crashing child (returncode from SIGTRAP/SIGSEGV) yields no data, not a dead service.
    with patch.object(engine_mod.subprocess, "run", lambda *a, **k: Proc(-11)):
        assert engine._subprocess_via_wake_probe() is None

    # A hanging child is abandoned after the timeout.
    with patch.object(engine_mod.subprocess, "run",
                      Mock(side_effect=subprocess.TimeoutExpired(cmd="x", timeout=8))):
        assert engine._subprocess_via_wake_probe() is None

    # Garbage output is ignored.
    with patch.object(engine_mod.subprocess, "run", lambda *a, **k: Proc(0, "not json")):
        assert engine._subprocess_via_wake_probe() is None

    # A 2.4G dongle answer is reported as-is; the caller filters for "wired".
    with patch.object(engine_mod.subprocess, "run",
                      lambda *a, **k: Proc(0, json.dumps({"connection": "2.4g", "minutes": 5}))):
        assert engine._subprocess_via_wake_probe() == {"connection": "2.4g", "minutes": 5}


def test_via_gate_blocks_keyboard_during_firmware_sleep(tmp_path: Path) -> None:
    from neos75screen.errors import KeyboardAsleep
    logs: list[str] = []
    engine, _ = _panel_engine(tmp_path, logs)
    opened: list[int] = []
    from neos75screen.service.keyboard import KeyboardControl
    engine.kb = KeyboardControl(tmp_path / "kb", opener=lambda: SimpleNamespace(close=lambda: None))
    engine.kb._opener = lambda: opened.append(1) or SimpleNamespace(close=lambda: None)
    engine.kb.gate = engine._keyboard_asleep_reason

    engine._runner = SimpleNamespace(_firmware_sleep=False)
    assert engine._keyboard_asleep_reason() is None
    assert engine.kb._with(lambda kb: "ok") == "ok"  # opens normally
    assert opened == [1]

    engine._runner = SimpleNamespace(_firmware_sleep=True)
    assert engine._keyboard_asleep_reason() == "键盘固件休眠中，暂停访问键盘设置"
    with pytest.raises(KeyboardAsleep):
        engine.kb._with(lambda kb: "ok")
    assert opened == [1]  # the gate refused before the opener ran again


def test_dual_fallback_without_timeout_restores_panel_once(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    recovered: list[int] = []
    wrunner.on_transport_recovered = lambda: recovered.append(1)

    def reset(*, min_confirmed: int | None = None, force: bool = False) -> bool:
        assert min_confirmed == 10 or force is True
        if wrunner.screen.dual_hid_error is not None:
            wrunner.screen.dual_hid_error = None
            return True
        return False

    wrunner.screen = SimpleNamespace(dual_hid_error=None,
                                     dual_hid_frames=10,
                                     display_trace=lambda: {"confirmed": 10},
                                     reset_after_firmware_sleep=Mock(side_effect=reset))
    monkeypatch.setattr(runner, "DUAL_RECOVER_COOLDOWN_S", 0.0)
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.0)
    # Observe healthy dual traffic first, then simulate a quick sleep/wake fallback to BA.
    wrunner._observe_dual_health()
    wrunner.screen.dual_hid_error = "START reply: dual HID reply missing for 0x0e"
    wrunner._observe_dual_health()
    # Sleep onset also drops dual HID for a moment: wait for WAKE_CONFIRM_S of healthy
    # frames before restoring the panel.
    assert len(recovered) == 0
    assert any("dual fallback candidate" in line for line in logs)
    wrunner._finish_wake_if_confirmed()
    assert len(recovered) == 1
    assert any("quick sleep/wake, restoring panel" in line for line in logs)
    assert wrunner.screen.dual_hid_error is None

    # Dual keeps failing right after the wake: retry the latch with backoff but never
    # kick the backlight again, and stop after the retry cap.
    for _ in range(runner.DUAL_RECOVER_MAX_TRIES + 3):
        wrunner.screen.dual_hid_error = "START reply: dual HID reply missing for 0x0e"
        wrunner._observe_dual_health()
    assert len(recovered) == 1
    assert wrunner.screen.reset_after_firmware_sleep.call_count == runner.DUAL_RECOVER_MAX_TRIES

    # Confirmed dual frames re-arm the recovery path for a later sleep.
    wrunner.screen.dual_hid_frames = 13
    wrunner.screen.dual_hid_error = None
    wrunner._observe_dual_health()
    assert wrunner._dual_recover_streak == 0
    assert len(recovered) == 1


def test_dual_fallback_on_startup_without_any_dual_frame_is_not_treated_as_sleep(tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner.on_transport_recovered = Mock()
    wrunner.screen = SimpleNamespace(dual_hid_error="EP0 Feature 1/1: failed",
                                     dual_hid_frames=0,
                                     reset_after_firmware_sleep=Mock(return_value=True))
    wrunner._observe_dual_health()
    wrunner.on_transport_recovered.assert_not_called()
    wrunner.screen.reset_after_firmware_sleep.assert_not_called()


def test_dual_fallback_is_ignored_while_firmware_sleep_is_announced(tmp_path: Path) -> None:
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner._firmware_sleep = True
    wrunner.on_transport_recovered = Mock()
    wrunner.screen = SimpleNamespace(dual_hid_error="START reply: Timeout",
                                     dual_hid_frames=10,
                                     reset_after_firmware_sleep=Mock(return_value=True))
    wrunner._observe_dual_health()
    wrunner.on_transport_recovered.assert_not_called()
    wrunner.screen.reset_after_firmware_sleep.assert_not_called()


def test_wake_candidate_waits_for_uninterrupted_frames(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    recovered: list[int] = []
    wrunner.on_transport_recovered = lambda: recovered.append(1)
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 10.0)
    wrunner._note_wake_candidate("stall")
    wrunner._finish_wake_if_confirmed()
    assert recovered == []  # still inside the confirmation window

    # A failed frame means the keyboard is going to sleep, not waking: drop the candidate.
    wrunner._cancel_wake_candidate()
    wrunner._finish_wake_if_confirmed()
    assert recovered == []

    # Once frames keep succeeding past the window, the wake is trusted.
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.0)
    wrunner._stall_pending = True
    wrunner._note_wake_candidate("stall")
    wrunner._finish_wake_if_confirmed()
    assert len(recovered) == 1
    assert any("wake confirmed (stall)" in line for line in logs)


def test_swallowed_screen_timeout_retry_still_triggers_wake_recovery(monkeypatch, tmp_path: Path) -> None:
    """An internal Screen._show_stream_locked Timeout retry that succeeds mid-wake must still restore the panel."""
    from neos75screen import constants as c
    from neos75screen.screen import FrameResult
    import collections

    # 1. Verify Screen._show_stream_locked increments timeout_events when attempt 0 times out and attempt 1 succeeds.
    screen_obj = Screen.__new__(Screen)
    screen_obj._hello = SimpleNamespace(knob=True)
    screen_obj._visible = True
    screen_obj._armed = True
    screen_obj._entered = True
    screen_obj._hidden_epoch = 0
    screen_obj._shown_epoch = 0
    screen_obj._events = collections.deque()
    screen_obj._timeouts = SimpleNamespace(frame_done=0.01)
    screen_obj._trace = _DisplayTrace()
    screen_obj.timeout_events = 0
    screen_obj._drain = lambda: None
    screen_obj._ensure_entered = lambda: None
    send_calls = {"n": 0}

    def fake_send(*_a, **_kw):
        send_calls["n"] += 1
        if send_calls["n"] == 1:
            raise Timeout("BA: no ACK for a BA block")

    screen_obj._send_stream = fake_send
    screen_obj._collect = lambda _trace: FrameResult(c.FRAME_SHOWN, seq=1, decode_ms=10)
    res = screen_obj._show_stream_locked(1, b"x", [], _DisplayTrace().begin(b"x"))
    assert res.shown is True
    assert screen_obj.timeout_events == 1

    # 1b. Verify Screen._collect also increments timeout_events when FRAME_DONE times out and status() succeeds.
    screen_obj._wait = lambda *_a, **_kw: None
    screen_obj.status = lambda: SimpleNamespace(armed=True, visible=True)
    res_collect = Screen._collect(screen_obj, screen_obj._trace.begin(b"x"))
    assert res_collect.timed_out is True
    assert screen_obj.timeout_events == 2

    # 2. Verify _Sender detects timeout_events advancing on a successful _show() and runs wake recovery.
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.0)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    reset = Mock(return_value=True)
    trace = {"confirmed": 9}
    wrunner.screen = SimpleNamespace(
        sleep_paused=False,
        timeout_events=0,
        display_trace=lambda: dict(trace),
        reset_after_firmware_sleep=reset,
    )
    recovered: list[bool] = []
    wrunner.on_transport_recovered = lambda: recovered.append(True)

    def show_with_internal_retry(*_a, **_kw):
        wrunner.screen.timeout_events += 1
        trace["confirmed"] = 10
        return None

    monkeypatch.setattr(wrunner, "_show", Mock(side_effect=show_with_internal_retry))
    sender = runner._Sender(wrunner)
    wrunner._sender = sender
    sender.frame = Image.new("RGB", (480, 360))
    sender.force = True
    sender.start()
    deadline = time.monotonic() + 3.0
    while not recovered and time.monotonic() < deadline:
        time.sleep(0.01)
    sender.stopping = True
    with sender.cv:
        sender.cv.notify_all()
    sender.join(timeout=2.0)
    assert recovered == [True]
    assert reset.call_args == call(min_confirmed=9)
    assert sender.fatal is None and sender.lost is None


def test_keepalive_unanswered_probe_increments_timeout_events(monkeypatch) -> None:
    """An unanswered keepalive RT_STATUS on a static page must count as a timeout event."""
    now = [100.0]
    monkeypatch.setattr("neos75screen.screen.time.monotonic", lambda: now[0])
    screen_obj = Screen.__new__(Screen)
    screen_obj._closed = False
    screen_obj._entered = True
    screen_obj.sleep_paused = False
    screen_obj._t = SimpleNamespace(lost=None)
    screen_obj._io = threading.RLock()
    screen_obj._timeouts = SimpleNamespace(reply=1.5)
    screen_obj._last_activity = 90.0
    screen_obj._keepalive_period = lambda: 3.3
    screen_obj._rx_seq = 5
    screen_obj._keepalive_rx_seq = 0
    screen_obj._keepalive_sent_at = 0.0
    screen_obj.timeout_events = 0
    sent: list[bytes] = []

    def fake_send(report: bytes) -> None:
        sent.append(report)
        screen_obj._last_activity = now[0]

    screen_obj._send = fake_send

    # Send keepalive at t=100; no reply arrives by t=101.6 -> timeout_events increments.
    screen_obj._keepalive_tick()
    assert len(sent) == 1 and screen_obj.timeout_events == 0
    now[0] = 101.6
    screen_obj._keepalive_tick()
    assert screen_obj.timeout_events == 1

    # When a reply DOES arrive (_rx_seq advances), timeout_events must not increment.
    now[0] = 105.0
    screen_obj._keepalive_tick()
    assert len(sent) == 2
    screen_obj._rx_seq += 1
    now[0] = 107.0
    screen_obj._keepalive_tick()
    assert screen_obj.timeout_events == 1


def test_short_firmware_sleep_defers_backlight_kick_until_post_wake_frame_settles(tmp_path: Path, monkeypatch) -> None:
    """Short sleep (< SHORT_SLEEP_WINDOW_S) skips T+0ms kick and restores once after post-wake frame + settle."""
    now = [500.0]
    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(engine_mod.time, "sleep", lambda _s: None)
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    trace = {"confirmed": 10, "first_error": None}
    screen.display_trace = lambda: dict(trace)
    repaint = Mock()
    engine._runner = SimpleNamespace(request_repaint=repaint)

    # Entering firmware sleep schedules the first probe after SLEEP_PROBE_INTERVAL_S (not at 0ms).
    wrunner = _runner(tmp_path, logs)
    t_before = time.monotonic()
    wrunner._set_firmware_sleep(True)
    assert wrunner._sleep_probe_at >= t_before + runner.SLEEP_PROBE_INTERVAL_S - 0.05

    # Engine enters sleep at t=500 and wakes 3s later (< SHORT_SLEEP_WINDOW_S).
    engine._on_firmware_sleep_change(True)
    marker = tmp_path / "screen-panel-dark"
    assert marker.exists()
    now[0] = 503.0
    engine._on_firmware_sleep_change(False)

    # Must NOT fire a premature T+0ms kick or delete the marker; must request a repaint.
    assert screen.set_backlight.call_count == 0
    assert marker.exists()
    assert repaint.call_count == 1

    # Even if a post-wake frame confirms immediately (t=503.2), wait out SHORT_WAKE_BACKLIGHT_DELAY_S.
    trace["confirmed"] = 11
    now[0] = 503.2
    engine._record_display("sample", screen)
    assert screen.set_backlight.call_count == 0
    assert marker.exists()

    # Once both confirmed > 10 AND settle delay elapsed, fire the single clean falling edge and clear marker.
    now[0] = 503.0 + engine_mod.SHORT_WAKE_BACKLIGHT_DELAY_S + 0.05
    engine._record_display("sample", screen)
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not marker.exists()


def test_static_page_wake_confirm_deadline_probes_without_new_frames(monkeypatch, tmp_path: Path) -> None:
    """On a static page (no new frames), _Sender wakes at WAKE_CONFIRM_S and probes screen.status() to confirm."""
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.06)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    status = Mock(return_value=SimpleNamespace(armed=True, visible=True))
    wrunner.screen = SimpleNamespace(
        sleep_paused=False,
        status=status,
        display_trace=lambda: {"confirmed": 5},
        reset_after_firmware_sleep=Mock(return_value=False),
    )
    recovered: list[bool] = []
    wrunner.on_transport_recovered = lambda: recovered.append(True)
    sender = runner._Sender(wrunner)
    wrunner._sender = sender
    sender.start()
    try:
        # Simulate a static page where one timeout+success left a pending wake candidate and no more frames arrive.
        wrunner._note_stall_timeout()
        wrunner._note_wake_candidate("stall")
        deadline = time.monotonic() + 2.0
        while not recovered and time.monotonic() < deadline:
            time.sleep(0.01)
        assert recovered == [True]
        assert status.call_count >= 1
        assert wrunner._wake_confirm_at == 0.0

        # If the liveness probe times out instead, cancel the wake candidate (keyboard is actually asleep).
        recovered.clear()
        status.side_effect = Timeout("no reply to 3B 04")
        wrunner._note_stall_timeout()
        wrunner._note_wake_candidate("stall")
        deadline = time.monotonic() + 2.0
        while wrunner._wake_confirm_at != 0.0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert wrunner._wake_confirm_at == 0.0
        assert recovered == []
        assert sender.sleep_failures >= 1
    finally:
        sender.stopping = True
        with sender.cv:
            sender.cv.notify_all()
        sender.join(timeout=2.0)
    assert sender.fatal is None and sender.lost is None


def test_dual_fallback_rearms_after_cooldown_without_large_dual_frames(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """Small (<512B) frames between two quick sleeps don't advance dual_hid_frames; cooldown must still re-arm wake."""
    now = [100.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(runner, "DUAL_RECOVER_COOLDOWN_S", 5.0)
    monkeypatch.setattr(runner, "WAKE_CONFIRM_S", 0.0)
    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    recovered: list[int] = []
    wrunner.on_transport_recovered = lambda: recovered.append(1)

    def reset(*, min_confirmed: int | None = None, force: bool = False) -> bool:
        if wrunner.screen.dual_hid_error is not None:
            wrunner.screen.dual_hid_error = None
            return True
        return False

    wrunner.screen = SimpleNamespace(
        dual_hid_error=None,
        dual_hid_frames=10,
        display_trace=lambda: {"confirmed": 10},
        reset_after_firmware_sleep=Mock(side_effect=reset),
    )
    wrunner._observe_dual_health()

    # Quick sleep #1 via dual fallback.
    wrunner.screen.dual_hid_error = "START reply: timeout"
    wrunner._observe_dual_health()
    wrunner._finish_wake_if_confirmed()
    assert len(recovered) == 1
    assert wrunner._dual_recover_streak == 1
    assert wrunner.screen.dual_hid_error is None

    # Only small frames flow past cooldown (dual_hid_frames stays 10, error stays None).
    now[0] = 106.0
    wrunner._observe_dual_health()
    assert wrunner._dual_recover_streak == 0

    # Quick sleep #2 must still trigger wake recovery and restore the panel.
    wrunner.screen.dual_hid_error = "START reply: timeout"
    wrunner._observe_dual_health()
    wrunner._finish_wake_if_confirmed()
    assert len(recovered) == 2


def test_transport_recovered_failure_requests_repaint_and_disarmed_kick_skips_write(tmp_path: Path) -> None:
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    repaint = Mock()
    engine._runner = SimpleNamespace(request_repaint=repaint)
    screen._armed = False
    screen.display_trace = lambda: {"confirmed": 7, "first_error": None}

    engine._on_transport_recovered()
    # Disarmed screen skips the doomed set_backlight(0) write, marks dark panel, and requests repaint.
    assert screen.set_backlight.call_count == 0
    assert (tmp_path / "screen-panel-dark").exists()
    assert repaint.call_count >= 1


def test_wired_sleep_release_writes_falling_edge_when_panel_dark(tmp_path: Path, monkeypatch) -> None:
    """When wired_sleep holds backlight during firmware sleep wake, release must write 0 -> hold -> target edge."""
    sleeps: list[float] = []
    monkeypatch.setattr(engine_mod.time, "sleep", sleeps.append)
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine.backlight = {"percent": 0, "override": True, "stock_percent": 80}
    engine._backlight_base = {"percent": 80, "override": False, "stock_percent": 80}
    engine._backlight_claims = {"wired_sleep": dict(engine._backlight_base)}

    # Transport recovery sees wired_sleep active: marks panel dark so async release writes the edge.
    engine._on_transport_recovered()
    assert (tmp_path / "screen-panel-dark").exists()
    assert screen.set_backlight.call_count == 0

    # wired_sleep thread now releases its claim: writes 0 -> hold -> None and clears the dark marker.
    screen.set_backlight.side_effect = [
        SimpleNamespace(percent=0, override=True),
        SimpleNamespace(percent=80, override=False),
    ]
    engine._backlight_release("wired_sleep")
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert sleeps == [engine_mod.BACKLIGHT_EDGE_HOLD_S]
    assert not (tmp_path / "screen-panel-dark").exists()
    assert engine._backlight_claims == {}


def test_disconnect_mid_backlight_kick_preserves_target_across_reconnect(tmp_path: Path, monkeypatch) -> None:
    """A disconnect between set_backlight(0) and restore must preserve _kick_restore_target across _run_loop cleanup."""
    from neos75screen.service.paths import Settings

    monkeypatch.setattr(engine_mod.time, "sleep", lambda _s: None)
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine.fake = False
    engine.settings = Settings()
    engine._lock = threading.RLock()
    engine._verification = None
    engine._serial_builds = set()
    engine._ba_builds = set()
    engine._early_loss_at = None
    engine._sleep_wake_at = None
    engine._wake_fast_failed = False
    engine._want_run = True
    engine._runner = None
    engine._fake_device = None
    engine.device_state = "connected"
    engine.device_info = {}
    engine.wired_sleep = None
    engine.knobs = SimpleNamespace(reset_state=Mock())
    engine.capabilities = SimpleNamespace(on_media_track=Mock())
    engine._on_foreground_change = Mock()
    engine._on_runner_subscriptions_changed = Mock()
    engine._update_verification = Mock()
    engine._set_device = Mock()
    engine._record_display = Mock()
    engine._interrupt = SimpleNamespace(wait=Mock(return_value=False))

    # First kick writes 0 then disconnects before restoring.
    screen.set_backlight.side_effect = [
        SimpleNamespace(percent=0, override=True),
        DeviceLost(OSError("disconnected mid-kick")),
    ]
    assert engine._kick_screen_backlight() is False
    assert engine._kick_restore_target == (False, 80)

    # Run real _run_loop cleanup (finally:) on disconnect: target must survive and screen-panel-dark be written.
    def stop_on_open():
        engine._want_run = False
        raise DeviceLost(OSError("disconnected mid-kick"))

    engine._open_screen = Mock(side_effect=stop_on_open)
    engine._run_loop(recovering=False)
    assert (tmp_path / "screen-panel-dark").exists()
    assert engine._kick_restore_target == (False, 80)

    # After reconnect, MCU RAM still shows override=True, percent=0; pending target restores stock 80%.
    engine._screen = screen
    screen.diag.return_value = SimpleNamespace(backlight_override=True, backlight_percent=0, stock_backlight_percent=80)
    screen.set_backlight.side_effect = [
        SimpleNamespace(percent=0, override=True),
        SimpleNamespace(percent=80, override=False),
    ]
    assert engine._restore_panel_if_dark() is True
    assert engine._kick_restore_target is None
    assert not (tmp_path / "screen-panel-dark").exists()
    assert screen.set_backlight.call_args_list[-2:] == [call(0), call(None)]


def test_firmware_wake_preserves_active_shortcut_without_cooldown(tmp_path: Path, monkeypatch) -> None:
    """Waking from firmware wired sleep must reset idle standby without arming the 60 s manual shortcut cooldown."""
    from neos75screen.service import automation
    from neos75screen.service.standby import Standby

    monkeypatch.setattr(engine_mod.time, "sleep", lambda _s: None)
    logs: list[str] = []
    engine, _screen = _panel_engine(tmp_path, logs)
    cfg = automation.validate({
        "enabled": True,
        "cooldown": 60,
        "shortcuts": [{
            "name": "听歌自动切封面",
            "enabled": True,
            "trigger": {
                "contract": "media.now-playing@1",
                "source": "builtin",
                "field": "playing",
                "op": "eq",
                "value": "true",
                "enter": 0,
                "exit": 0,
            },
            "steps": [{"action": "page", "target": "neos_cover"}],
        }],
    })
    engine.settings = SimpleNamespace(automation=cfg, dirs=[])
    engine.providers = SimpleNamespace(owners={"media.now-playing@1": "media"})
    engine.capabilities = {}
    engine.companions = SimpleNamespace(watch=lambda _: None)
    engine.registry = SimpleNamespace(snapshot=(0, {}))

    fake_runner = SimpleNamespace(_wake=threading.Event(), request_repaint=Mock())
    standby = Standby(engine, fake_runner)
    standby.ready = True
    standby.rules.configure(cfg, True)
    fake_runner.standby = standby
    engine._runner = fake_runner

    now = time.monotonic()
    frames = {"media": {"playing": True}}
    assert standby.rules.sample(now, frames) == {"display": ("page", "neos_cover")}

    # 1. Quick sleep/wake recovery (_on_transport_recovered) must NOT arm cooldown or evict the active shortcut.
    engine._on_transport_recovered()
    assert standby.rules.cooldown_until == 0
    assert standby.rules.sample(now + 1.0, frames) == {"display": ("page", "neos_cover")}

    # 2. Formal firmware sleep wake (_on_firmware_sleep_change(False)) must also preserve active shortcuts.
    engine._on_firmware_sleep_change(True)
    engine._firmware_sleep_started_at = time.monotonic() - engine_mod.SHORT_SLEEP_WINDOW_S - 1.0
    engine._on_firmware_sleep_change(False)
    assert standby.rules.cooldown_until == 0
    assert standby.rules.sample(now + 2.0, frames) == {"display": ("page", "neos_cover")}

    # 3. Genuine manual user override (knob turn / page click -> default cooldown=True) STILL arms cooldown.
    engine._standby_activity()
    assert standby.rules.cooldown_until > now
    assert standby.rules.sample(now + 3.0, frames) == {}


def test_power_suspend_and_resume_marks_panel_dark_for_backlight_restore(tmp_path: Path, monkeypatch) -> None:
    """OS suspend/resume stops the runner cleanly while V3.0.7+ may blank LCD; resume must restore backlight."""
    monkeypatch.setattr(engine_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(engine_mod, "data_dir", lambda: tmp_path)
    logs: list[str] = []
    engine, screen = _panel_engine(tmp_path, logs)
    engine._lifecycle_lock = threading.RLock()
    engine._sleeping = False
    engine._suspended_runner = False
    engine._last_resume = float("-inf")
    engine._want_run = True
    engine._suspend_stamp = None
    engine.wired_sleep = None
    engine.knobs = SimpleNamespace(reset_state=Mock())
    engine._stop_runner = Mock()
    engine._start_runner = Mock()

    marker = tmp_path / "screen-panel-dark"
    assert not marker.exists()
    assert engine.handle_power_event("suspend")["action"] == "stopped"
    assert marker.exists()

    # Even if the marker was cleared while suspended, resume re-marks it before reconnecting.
    marker.unlink()
    assert engine.handle_power_event("resume")["action"] == "started"
    assert marker.exists()
    engine._start_runner.assert_called_once_with(recovering=True)

    # First confirmed frame after reconnect restores the LCD backlight edge and clears the marker.
    screen.display_trace = lambda: {"confirmed": 1, "first_error": None}
    engine._record_display("sample", screen)
    assert screen.set_backlight.call_args_list == [call(0), call(None)]
    assert not marker.exists()


def test_visibility_timeout_does_not_latch_hidden_on_long_sleep(tmp_path: Path) -> None:
    """Firmware HOST_TIMEOUT (reason=3) during long sleep must not latch _hidden=True and deadlock re-ENTER."""
    from neos75screen import constants as c
    from neos75screen.protocol import VisibilityEvent

    logs: list[str] = []
    wrunner = _runner(tmp_path, logs)
    wrunner._hidden = False
    wrunner._force.clear()

    # HOST_TIMEOUT arrives after >10s sleep: must keep _hidden=False and request a repaint to re-ENTER.
    wrunner._on_visibility(VisibilityEvent(visible=False, reason=c.VISIBILITY_REASON_TIMEOUT))
    assert wrunner._hidden is False
    assert wrunner._force.is_set()

    # A genuine knob turn onto a stock page (reason=KNOB) still hides the host slot as designed.
    wrunner._force.clear()
    wrunner._on_visibility(VisibilityEvent(visible=False, reason=c.VISIBILITY_REASON_KNOB))
    assert wrunner._hidden is True


def test_run_loop_retries_hello_once_when_version_answers_after_wake(tmp_path: Path, monkeypatch) -> None:
    """If Screen.open()'s initial HELLO timed out right after wake while version() succeeds, retry HELLO once."""
    from neos75screen.service.paths import Settings

    logs: list[str] = []
    engine, _ = _panel_engine(tmp_path, logs)
    engine.fake = False
    engine.settings = Settings()
    engine._lock = threading.RLock()
    engine._verification = None
    engine._serial_builds = set()
    engine._ba_builds = set()
    engine._early_loss_at = None
    engine._sleep_wake_at = None
    engine._wake_fast_failed = False
    engine._want_run = True
    engine._runner = None
    engine._screen = None
    engine._fake_device = None
    engine.device_state = "absent"
    engine.device_info = {}
    engine.wired_sleep = None
    engine.knobs = SimpleNamespace(reset_state=Mock(), screen_session=Mock(), machine=SimpleNamespace(capture=lambda: SimpleNamespace(screen_press=False)))
    engine.capabilities = SimpleNamespace(on_media_track=Mock())
    engine._on_foreground_change = Mock()
    engine._on_runner_subscriptions_changed = Mock()
    engine._update_verification = Mock()
    engine._set_device = Mock()
    engine._record_display = Mock()
    engine._interrupt = SimpleNamespace(wait=Mock(return_value=False))

    class WakeScreen:
        def __init__(self) -> None:
            self.realtime = False
            self.hello_calls = 0
            self.capabilities = SimpleNamespace(dual_hid=False, live_backlight=False, hw_diag=False, knob=False)

        def hello(self):
            self.hello_calls += 1
            self.realtime = True
            return SimpleNamespace(realtime=True)

        def close(self) -> None:
            pass

    fake_screen = WakeScreen()
    engine._open_screen = Mock(return_value=fake_screen)
    engine._describe_device = Mock(side_effect=lambda s: {"build": "V1.0.3 Nov 11 2026", "realtime": s.realtime})
    # Stop cleanly once realtime handshake succeeds and engine starts describing/connecting.
    def stop_on_connect(state, *_a, **_kw):
        if state == "connected":
            engine._want_run = False
            raise engine_mod._Stop()

    engine._set_device.side_effect = stop_on_connect
    engine._run_loop(recovering=False)
    assert fake_screen.hello_calls == 1
    assert fake_screen.realtime is True
    assert not any("stock firmware" in line for line in logs)




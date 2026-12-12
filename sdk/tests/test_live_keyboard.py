"""WidgetRunner's keyboard status polling (no browser: only the data it feeds the widgets)."""
from __future__ import annotations

from conftest import Connect
from neos75screen.live.runner import WidgetRunner


def _raw(mode: int, battery: int, link: int) -> bytes:
    raw = bytearray(26)
    raw[13], raw[14], raw[16] = mode, battery, link
    return bytes(raw)


def _polls(fake) -> int:  # noqa: ANN001
    return sum(1 for r in fake.log if r[:2] == b"\xA5\x3B" and r[5] == 0x05)


def test_keyboard_status_is_polled_at_the_interval(connect: Connect) -> None:
    screen, fake, _ = connect(profile="v2-knob", keyboard_status=_raw(2, 64, 5))
    runner = WidgetRunner(["x.html"], screen=screen, log=lambda *_: None)
    assert runner._keyboard_status() == {"kb_battery": 64, "kb_charging": True, "kb_link": 5}
    fake.keyboard_status = _raw(0, 63, 4)
    assert runner._keyboard_status()["kb_battery"] == 64 and _polls(fake) == 1   # within the interval
    runner._keyboard_at -= runner.keyboard_interval
    assert runner._keyboard_status() == {"kb_battery": 63, "kb_charging": False, "kb_link": 4}


def test_unreported_and_unsupported(connect: Connect) -> None:
    screen, _, _ = connect(profile="v2-knob", keyboard_status=bytes(26))
    assert WidgetRunner(["x.html"], screen=screen)._keyboard_status()["kb_battery"] is None
    screen, fake, _ = connect(profile="v2-knob")
    assert WidgetRunner(["x.html"], screen=screen)._keyboard_status() == {} and _polls(fake) == 0


def test_paged_runner_follows_page_events(connect: Connect) -> None:
    from neos75screen.protocol import KnobEvent, PageEvent
    screen, _, _ = connect(profile="v2-knob", host_pages=True)
    runner = WidgetRunner(["a.html", "b.html", "c.html"], screen=screen)
    assert runner.paged
    runner._on_knob(KnobEvent(0))                 # a press does not switch in page mode
    assert runner._next_index() is None
    runner._on_page(PageEvent(2, 3))
    assert runner._wake.is_set() and runner._next_index() == 2
    runner.index = 2
    runner._on_page(PageEvent(2, 3))
    assert runner._next_index() is None


def test_unpaged_runner_switches_on_press(connect: Connect) -> None:
    from neos75screen.protocol import KnobEvent
    screen, _, _ = connect(profile="v2-knob")
    runner = WidgetRunner(["a.html", "b.html", "c.html"], screen=screen)
    assert not runner.paged
    runner._on_knob(KnobEvent(0)); runner._on_knob(KnobEvent(0))
    assert runner._next_index() == 2
    runner._on_knob(KnobEvent(1))                 # turns are the firmware's business
    assert runner._next_index() is None


def test_library_selection_roundtrip(tmp_path) -> None:  # noqa: ANN001
    import pytest
    from neos75screen.live import library
    config = tmp_path / "pages.json"
    defaults = library.load(config)
    assert defaults == ["neos_cassette", "neos_hifi_player", "neos_player", "neos_cover", "neos_hifi_meters"]
    assert [p.name for p in library.resolve(defaults)] == defaults
    assert not config.exists()  # Reading the defaults must not create a saved selection.
    library.save(config, ["neos_system", "neos_clock"])
    assert library.load(config) == ["neos_system", "neos_clock"]
    assert [p.stem for p in library.resolve(library.load(config))] == ["neos_system", "neos_clock"]
    assert library.page_label(0) == "Page 7" and library.page_label(7) == "Page 14"
    with pytest.raises(ValueError, match="unknown widget"):
        library.save(config, ["nope"])
    with pytest.raises(ValueError, match="at most 8"):
        library.resolve(["neos_clock"] * 9)
    assert library.load(config) == ["neos_system", "neos_clock"]   # a refused save leaves the file alone


def test_runner_follows_the_selection_file(connect: Connect, tmp_path) -> None:  # noqa: ANN001
    import os
    from neos75screen.live import library, runner as runner_module
    config = tmp_path / "pages.json"
    library.save(config, ["neos_clock", "neos_system"])
    screen, _, _ = connect(profile="v2-knob", host_pages=True)
    runner = WidgetRunner(screen=screen, config=config, log=lambda *_: None)
    assert [p.stem for p in runner.pages] == ["neos_clock", "neos_system"]
    runner._config_at -= runner_module.CONFIG_CHECK_S
    assert runner._config_changed() is None                        # unchanged file
    config.write_text('{"pages": ["neos_player"', encoding="utf-8")  # half-written: ignored
    os.utime(config, ns=(1, 1))
    runner._config_at -= runner_module.CONFIG_CHECK_S
    assert runner._config_changed() is None
    library.save(config, ["neos_player", "neos_clock", "neos_system"])
    runner._config_at -= runner_module.CONFIG_CHECK_S
    changed = runner._config_changed()
    assert [p.stem for p in changed] == ["neos_player", "neos_clock", "neos_system"]
    runner.pages = changed
    runner._register()
    assert screen.status().pages == 3


class _RegionScreen:
    """Records what WidgetRunner._show sends; `canvas` False answers regions with FRAME_NO_CANVAS."""

    def __init__(self, region: bool = True) -> None:
        from types import SimpleNamespace
        self.capabilities = SimpleNamespace(region=region, host_pages=False, telemetry=False)
        self.sent: list = []
        self.canvas = True

    def show_region(self, jpeg, x, y):  # noqa: ANN001, ANN201
        from types import SimpleNamespace
        from neos75screen import FrameRejected
        if not self.canvas:
            raise FrameRejected(6)
        self.sent.append(("region", x, y))
        return SimpleNamespace(hidden=False, shown=True, status=1)

    def show_jpeg(self, jpeg):  # noqa: ANN001, ANN201
        from types import SimpleNamespace
        self.sent.append(("full",))
        self.canvas = True
        return SimpleNamespace(hidden=False, shown=True)


def test_runner_sends_regions_full_frames_or_nothing() -> None:
    from PIL import Image, ImageDraw
    screen = _RegionScreen()
    runner = WidgetRunner(["x.html"], screen=screen, log=lambda *_: None)
    base = Image.new("RGB", (480, 360), (5, 5, 5))
    meter = base.copy(); ImageDraw.Draw(meter).rectangle((150, 150, 300, 160), fill="white")
    assert runner._show(base, None) and screen.sent == [("full",)]          # nothing shown yet
    assert runner._show(base, base) and screen.sent == [("full",)]          # unchanged: nothing sent
    assert runner._show(meter, base) and screen.sent[-1] == ("region", 144, 144)
    screen.canvas = False                                                    # e.g. slot was hidden
    assert runner._show(base, meter) and screen.sent[-1] == ("full",)
    old = _RegionScreen(region=False)
    runner = WidgetRunner(["x.html"], screen=old, log=lambda *_: None)
    assert runner._show(meter, base) and old.sent == [("full",)]            # older firmware: full frames


def test_page_cache_warmup_then_one_stale_page_at_a_time(monkeypatch) -> None:  # noqa: ANN001
    from types import SimpleNamespace
    from PIL import Image
    import io
    from neos75screen import FrameRejected
    from neos75screen.live import runner as runner_module

    now = [100.0]
    monkeypatch.setattr(runner_module.time, "monotonic", lambda: now[0])

    class Tab:
        def evaluate(self, *_): pass  # noqa: ANN001, ANN201
        def screenshot(self, type="png"):  # noqa: ANN001, ANN201, A002
            buf = io.BytesIO(); Image.new("RGB", (480, 360), (9, 9, 9)).save(buf, "PNG"); return buf.getvalue()

    class Cache:
        capabilities = SimpleNamespace(page_cache=True, host_pages=True, region=True, telemetry=False)
        cache_slot_bytes = 11360
        def __init__(self):
            self.ack_window = 1
            self.uploads: list[int] = []
            self.fail_pages: set[int] = set()
            self.result_shown = True
        def cache_page(self, page, jpeg):  # noqa: ANN001, ANN201
            assert len(jpeg) <= self.cache_slot_bytes
            self.uploads.append(page)
            if page in self.fail_pages:
                raise FrameRejected(2, decode_ms=10)
            return SimpleNamespace(hidden=not self.result_shown, shown=self.result_shown)

    screen = Cache()
    r = WidgetRunner(["a.html", "b.html", "c.html", "d.html"], screen=screen, log=lambda *_: None)
    r.index = 2
    tabs = {w: Tab() for w in r.pages}
    r._refresh_cache(tabs, {}, 1.0)
    assert sorted(screen.uploads) == [0, 1, 2, 3] and screen.uploads[0] == 2      # warm-up, shown page first
    r._refresh_cache(tabs, {}, 1.0)
    assert len(screen.uploads) == 4                                               # all fresh, spacing
    r._cached[0] -= runner_module.CACHE_REFRESH_S; r._cached[1] -= runner_module.CACHE_REFRESH_S
    now[0] += runner_module.CACHE_SPACING_S
    r._refresh_cache(tabs, {}, 1.0)
    assert screen.uploads[4:] == [1]                                              # one, nearest stale page

    # Fast animated pages (period < 0.5, spacing == CACHE_REFRESH_S) must rotate through stale pages
    # instead of re-uploading only the currently visible page every cycle.
    r.index = 0
    for i in range(4):
        r._cached[i] = now[0]
    r._cache_at = now[0]
    seen: list[int] = []
    for _ in range(4):
        now[0] += runner_module.CACHE_REFRESH_S
        r._refresh_cache(tabs, {}, 0.08)
        seen.append(screen.uploads[-1])
    assert seen == [0, 1, 3, 2]

    # A persistently failing page stays in cooldown and must NOT starve healthy pages.
    screen.fail_pages = {0}
    failed_cycle: list[int] = []
    for _ in range(4):
        now[0] += runner_module.CACHE_REFRESH_S
        r._refresh_cache(tabs, {}, 0.08)
        failed_cycle.append(screen.uploads[-1])
    assert failed_cycle == [0, 1, 3, 2]
    assert 0 not in r._cache_jpeg and 1 in r._cache_jpeg

    # Unconfirmed cache result (e.g. timed-out status=None -> shown=False) preserves both
    # memoized JPEG encoding and cooldown timestamp while not counting unconfirmed bytes.
    screen.fail_pages.clear()
    screen.result_shown = False
    r._cache_jpeg[1] = (b"k", b"v")
    bytes_before = r.bytes
    r._upload_cache(1, b"v")
    assert r._cache_jpeg[1] == (b"k", b"v") and 1 in r._cached and r.bytes == bytes_before
    r._register  # re-registering (new pages) warms all again


def test_sender_cache_error_preserves_shown_canvas(monkeypatch) -> None:  # noqa: ANN001
    import threading
    from PIL import Image
    from neos75screen import FrameRejected
    from neos75screen.live import runner as runner_module
    from neos75screen.live.runner import _Sender

    monkeypatch.setattr(runner_module.time, "sleep", lambda _s: None)
    shown: list[tuple[int, bool]] = []
    cache_failed = threading.Event()
    logs: list[str] = []

    class Runner:
        log = staticmethod(logs.append)
        _still_on = staticmethod(lambda page: True)
        _cached = {1: 123.0, 2: 123.0}
        _cache_jpeg = {1: (b"k1", b"x"), 2: (b"k2", b"new")}
        _cache_gen = {1: 1, 2: 2}
        def _show(self, frame, previous):  # noqa: ANN001, ANN201
            shown.append((frame.getpixel((0, 0))[0], previous is None))
            return True
        def _upload_cache(self, page, jpeg):  # noqa: ANN001, ANN201
            cache_failed.set()
            if page == 1:
                raise FrameRejected(2, decode_ms=10)
            raise ValueError("bad jpeg")

    sender = _Sender(Runner()); sender.start()
    f1 = Image.new("RGB", (4, 4), (10, 10, 10))
    f2 = Image.new("RGB", (4, 4), (20, 20, 20))
    sender.post(f1, True)
    _wait_until(lambda: len(shown) == 1)
    sender.cache(1, b"x", gen=1)
    assert cache_failed.wait(2)
    _wait_until(lambda: len(logs) == 1)
    # Cooldown in _cached is preserved so failing page 1 cannot starve others; stale JPEG is dropped.
    assert Runner._cached[1] == 123.0 and 1 not in Runner._cache_jpeg and sender.shown is f1
    assert "decode 10 ms" in logs[0]

    # A stale-generation ValueError also keeps _Sender alive, keeps shown intact, and does NOT
    # clobber a newer generation's _cache_jpeg entry.
    cache_failed.clear()
    sender.cache(2, b"old", gen=1)
    assert cache_failed.wait(2)
    _wait_until(lambda: len(logs) == 2)
    assert Runner._cache_jpeg[2] == (b"k2", b"new") and sender.shown is f1
    assert "bad jpeg" in logs[1]

    sender.post(f2, False)
    _wait_until(lambda: len(shown) == 2)
    assert shown[-1] == (20, False)  # canvas stayed intact: incremental update, no black-flash full redraw
    sender.stop()


def test_sender_reregister_interleaving_drops_stale_uc_and_preserves_new_epoch() -> None:
    import threading
    from types import SimpleNamespace
    from neos75screen import FrameRejected
    from neos75screen.live.runner import _Sender

    in_flight = threading.Event()
    release_old = threading.Event()
    uploads: list[tuple[int, bytes]] = []
    set_pages_calls: list[int] = []

    class FakeCacheScreen:
        capabilities = SimpleNamespace(page_cache=True, host_pages=True, region=True, telemetry=False, max_frame_bytes=172804)
        cache_slot_bytes = 20000
        ack_window = 2
        def set_pages(self, count: int) -> int:
            set_pages_calls.append(count)
            return 0
        def cache_page(self, page: int, jpeg: bytes):  # noqa: ANN201
            uploads.append((page, jpeg))
            if jpeg == b"old0":
                in_flight.set()
                release_old.wait(2)
                raise FrameRejected(2)
            return SimpleNamespace(hidden=False, shown=True)

    r = WidgetRunner(["a.html", "b.html"], screen=FakeCacheScreen(), log=lambda *_: None)
    sender = _Sender(r)
    r._sender = sender
    sender.start()
    try:
        r._cache_jpeg[0] = (b"k0", b"old0")
        r._cache_gen[0] = 1
        old_epoch = r._cache_epoch
        # Enqueue page 0 (starts immediately and blocks inside cache_page) + page 1 (stays queued).
        sender.cache(0, b"old0", gen=1, epoch=old_epoch)
        assert in_flight.wait(2)
        sender.cache(1, b"old1", gen=1, epoch=old_epoch)

        # Trigger _register() on another thread: it blocks on _cache_op_lock until old0 completes,
        # then increments _cache_epoch, flushes old1 from sender.jobs, and calls set_pages().
        reg_done = threading.Event()
        def _do_reg() -> None:
            r._register()
            reg_done.set()
        t = threading.Thread(target=_do_reg, daemon=True)
        t.start()
        _wait_until(lambda: r._cache_epoch == old_epoch + 1)
        release_old.set()
        assert reg_done.wait(2)
        t.join(2)

        assert r._cache_epoch == old_epoch + 1 and set_pages_calls == [2]
        # Stale queued old1 must never be uploaded after re-registration.
        assert all(jpg != b"old1" for _, jpg in uploads)
        # New epoch upload succeeds cleanly and leaves _cache_jpeg intact.
        r._cache_jpeg[0] = (b"k_new", b"new0")
        r._cache_gen[0] = 1
        sender.cache(0, b"new0", gen=1, epoch=r._cache_epoch)
        _wait_until(lambda: (0, b"new0") in uploads)
        assert r._cache_jpeg[0] == (b"k_new", b"new0")
    finally:
        sender.stop()


def test_full_frame_respects_max_frame_bytes_and_sender_survives_value_error(connect: Connect, monkeypatch) -> None:  # noqa: ANN001
    import random
    from PIL import Image
    from neos75screen.live import runner as runner_module
    from neos75screen.live.runner import _Sender

    monkeypatch.setattr(runner_module.time, "sleep", lambda _s: None)
    screen, fake, _ = connect()
    r = WidgetRunner(["x.html"], screen=screen, quality=95, log=lambda *_: None)
    sender = _Sender(r)
    sender.start()
    try:
        # High-detail 480x360 noise at quality=95 would exceed 172804 B without max_bytes budgeting.
        rng = random.Random(7)
        noisy = Image.frombytes("RGB", (480, 360), rng.randbytes(480 * 360 * 3))
        sender.post(noisy, True)
        _wait_until(lambda: len(fake.shown) == 1)
        assert sender.is_alive() and sender.failures == 0

        # Foreground ValueError (e.g. odd image dimensions) must be caught without killing _Sender.
        sender.post(Image.new("RGB", (17, 17), (5, 5, 5)), True)
        _wait_until(lambda: sender.failures == 1)
        assert sender.is_alive() and sender.shown is None
        sender.post(Image.new("RGB", (480, 360), (40, 40, 40)), False)
        _wait_until(lambda: len(fake.shown) == 2 and sender.failures == 0)
        assert sender.is_alive() and sender.failures == 0
    finally:
        sender.stop()


def test_region_unconfirmed_timeout_returns_false_for_both_ur_paths() -> None:
    from types import SimpleNamespace
    from PIL import Image, ImageDraw

    class TimeoutRegionScreen(_RegionScreen):
        def __init__(self) -> None:
            super().__init__(region=True)
            self.region_shown = True
        def show_region(self, jpeg, x, y):  # noqa: ANN001, ANN201
            self.sent.append(("region", x, y))
            return SimpleNamespace(hidden=False, shown=self.region_shown, status=1 if self.region_shown else None)

    screen = TimeoutRegionScreen()
    r = WidgetRunner(["x.html"], screen=screen, log=lambda *_: None)
    base = Image.new("RGB", (480, 360), (5, 5, 5))
    meter = base.copy(); ImageDraw.Draw(meter).rectangle((150, 150, 300, 160), fill="white")
    base.info["neos_media_key"] = ("k", 0)
    meter.info["neos_media_key"] = ("k", 1)

    assert r._show(base, None) is True
    # 1) Normal UR path: unconfirmed timeout (shown=False, hidden=False, status=None) must return False.
    screen.region_shown = False
    assert r._show(meter, base) is False

    # 2) Populate cached-media UR entry on a confirmed pass, then verify cached UR also returns False on shown=False.
    screen.region_shown = True
    assert r._show(meter, base) is True
    screen.region_shown = False
    assert r._show(meter, base) is False



def _wait_until(predicate, timeout: float = 2.0) -> None:  # noqa: ANN001
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


def test_sender_sends_the_newest_frame_and_survives_errors(monkeypatch) -> None:  # noqa: ANN001
    import threading
    from PIL import Image
    from neos75screen import FrameRejected
    from neos75screen.live import runner as runner_module
    from neos75screen.live.runner import _Sender

    monkeypatch.setattr(runner_module.time, "sleep", lambda _s: None)
    shown = []
    entered = threading.Event()
    gate = threading.Event()
    rejected = threading.Event()

    class Runner:
        log = staticmethod(lambda *_: None)
        _still_on = staticmethod(lambda page: True)
        def _show(self, frame, previous):  # noqa: ANN001, ANN201
            entered.set()
            gate.wait(2)
            if frame.getpixel((0, 0)) == (1, 1, 1):
                rejected.set()
                raise FrameRejected(3)
            shown.append((frame.getpixel((0, 0))[0], previous is None))
            return True
        def _upload_cache(self, page, jpeg):  # noqa: ANN001, ANN201
            shown.append(("cache", page))

    sender = _Sender(Runner()); sender.start()
    frames = [Image.new("RGB", (4, 4), (v, v, v)) for v in (10, 20, 30)]
    sender.post(frames[0], True)
    assert entered.wait(2)                # the sender is now busy with frame 10 (gate closed)
    sender.post(frames[1], False); sender.post(frames[2], False)   # 20 is replaced by 30
    sender.cache(3, b"x")
    gate.set()
    _wait_until(lambda: len(shown) == 3)
    assert shown == [(10, True), (30, False), ("cache", 3)]
    sender.post(Image.new("RGB", (4, 4), (1, 1, 1)), False)        # rejected: logged, goes on
    assert rejected.wait(2)
    _wait_until(lambda: sender.failures == 1)
    sender.post(frames[0], False)
    _wait_until(lambda: len(shown) == 4)
    assert shown[-1] == (10, True)        # after a failure the next frame is sent in full
    sender.stop()


def test_sender_drops_frames_of_a_page_the_knob_left() -> None:
    from PIL import Image
    from neos75screen.live.runner import _Sender

    sent = []

    class Runner:
        log = staticmethod(lambda *_: None)
        late_frames = 0
        page = 1
        _sending_page = None
        def _still_on(self, page):  # noqa: ANN001, ANN201
            return page is None or page == self.page
        def _show(self, frame, previous):  # noqa: ANN001, ANN201
            sent.append(frame.getpixel((0, 0))[0])
            return True

    r = Runner(); sender = _Sender(r); sender.start()
    sender.post(Image.new("RGB", (4, 4), (10, 10, 10)), True, 1)
    _wait_until(lambda: sent == [10])
    r.page = 2                                                      # the knob moved to page 2
    sender.post(Image.new("RGB", (4, 4), (20, 20, 20)), False, 1)   # rendered before: dropped
    _wait_until(lambda: sender.frame is None and sender.shown is None)
    sender.post(Image.new("RGB", (4, 4), (30, 30, 30)), True, 2)
    _wait_until(lambda: sent == [10, 30] and sender.shown is not None)
    sender.stop()
    assert sent == [10, 30] and sender.shown is not None



class _Tab:
    """A browser tab with a picture that only changes when told to; counts renders."""

    def __init__(self, audio: bool, fps: float = 12) -> None:
        import io
        from PIL import Image
        self.audio, self.fps, self.shots, self.color = audio, fps, 0, (10, 10, 10)
        self._io, self._image = io, Image

    def evaluate(self, function: str, arg: object = None) -> object:
        if "dataset.fps" in function:
            return self.fps
        if "'audio' in" in function:
            return self.audio
        return 0

    def screenshot(self) -> bytes:
        self.shots += 1
        buf = self._io.BytesIO()
        self._image.new("RGB", (480, 360), self.color).save(buf, "PNG")
        return buf.getvalue()

    def close(self) -> None:
        pass


def _run_with_stubs(monkeypatch, runner, tabs, seconds, *, idle_after: float = 0.3,  # noqa: ANN001, ANN202
                    idle_fps: float | None = None):
    """Run the render loop for `seconds` with stub tabs and data sources; returns the spectrum starts."""
    import threading
    from contextlib import nullcontext

    from neos75screen.live import runner as R

    class Stub:
        starts = 0

        def __init__(self) -> None:
            type(self).starts += 1

        def start(self):  # noqa: ANN202
            return self

        def stop(self) -> None:
            pass

        def snapshot(self) -> dict:
            return {}

    class Spectrum(Stub):
        starts = 0

    class Browser:
        def new_page(self) -> _Tab:
            return tabs.pop(0)

        def close(self) -> None:
            pass

    monkeypatch.setattr(R, "SystemProvider", Stub)
    monkeypatch.setattr(R, "MediaProvider", Stub)
    monkeypatch.setattr(R, "SpectrumProvider", Spectrum)
    monkeypatch.setattr(R.cdp, "launch", lambda args: Browser())
    monkeypatch.setattr(R.contextlib, "closing", lambda b: nullcontext(b))
    monkeypatch.setattr(R.WidgetRunner, "_open", lambda self, page, widget: None)
    monkeypatch.setattr(R, "IDLE_AFTER_S", idle_after)
    if idle_fps is not None:
        monkeypatch.setattr(R, "IDLE_FPS", idle_fps)
    t = threading.Thread(target=runner.run, kwargs={"seconds": seconds}, daemon=True)
    t.start()
    wake = threading.Timer(seconds + 0.02, runner._wake.set)
    wake.daemon = True
    wake.start()
    try:
        t.join(seconds + 5)
    finally:
        wake.cancel()
    return Spectrum.starts


def test_unchanged_page_is_rendered_less_often(connect: Connect, monkeypatch) -> None:  # noqa: ANN001
    screen, _, _ = connect(profile="v2-knob")
    runner = WidgetRunner(["a.html"], screen=screen, log=lambda *_: None)
    tab = _Tab(audio=False, fps=40)
    _run_with_stubs(monkeypatch, runner, [tab], 0.45, idle_after=0.08, idle_fps=10.0)
    # 40 fps for the first 0.08 s (~3 shots), then 10 fps (~4 shots): far fewer than 0.45 s x 40 = 18
    assert 4 <= tab.shots <= 11


def test_hidden_slot_is_not_rendered_and_audio_only_when_asked(connect: Connect, monkeypatch) -> None:  # noqa: ANN001
    from neos75screen.protocol import VisibilityEvent
    screen, _, _ = connect(profile="v2-knob")
    runner = WidgetRunner(["a.html"], screen=screen, log=lambda *_: None)
    runner._on_visibility(VisibilityEvent(False, 0))
    tab = _Tab(audio=True)
    assert _run_with_stubs(monkeypatch, runner, [tab], 0.15) == 0 and tab.shots == 0
    runner = WidgetRunner(["a.html"], screen=screen, log=lambda *_: None)
    tab = _Tab(audio=True)
    assert _run_with_stubs(monkeypatch, runner, [tab], 0.15) == 1 and tab.shots > 0
    runner = WidgetRunner(["a.html"], screen=screen, log=lambda *_: None)
    tab = _Tab(audio=False)
    assert _run_with_stubs(monkeypatch, runner, [tab], 0.15) == 0 and tab.shots > 0

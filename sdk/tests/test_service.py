"""neos75d: the HTTP API, the engine with the fake screen, the catalog and the neos75ctl CLI.

Everything runs against the protocol-level fake device and a temporary NEOS75_HOME, so the real
selection file and the real keyboard are never touched. Tests marked `browser` start headless Chrome.
"""
from __future__ import annotations

import contextlib
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from neos75screen.live import cdp, library
from neos75screen.live import runner as runner_module
from neos75screen.service import catalog
from neos75screen.service import check as check_module
from neos75screen.service import cli as ctl
from neos75screen.service import engine as engine_module
from neos75screen.service.client import ApiFailure, Client, ServiceUnavailable
from neos75screen.service.engine import Engine
from neos75screen.service.paths import Settings
from neos75screen.service.server import Service

try:
    cdp.find_browser()
    HAS_BROWSER = True
except cdp.CDPError:
    HAS_BROWSER = False
def browser(fn):  # noqa: ANN001, ANN201
    return pytest.mark.browser(pytest.mark.skipif(not HAS_BROWSER, reason="needs Chrome or Edge")(fn))

_SHARED_BROWSER_ARGS = (
    "--allow-file-access-from-files",
    "--autoplay-policy=no-user-gesture-required",
    "--process-per-site",
)


class _SharedBrowserPool:
    """Reuses one headless Chrome process across test_service.py while isolating each borrower's tabs."""

    def __init__(self, real_launch) -> None:  # noqa: ANN001
        self._real_launch = real_launch
        self._lock = threading.Lock()
        self._browser: cdp.Browser | None = None

    def get(self) -> cdp.Browser:
        with self._lock:
            if self._browser is None or self._browser._closed:
                self._browser = self._real_launch(_SHARED_BROWSER_ARGS)
            return self._browser

    def shutdown(self) -> None:
        with self._lock:
            real, self._browser = self._browser, None
        if real is not None:
            with contextlib.suppress(Exception):
                real.close()


class _BorrowedBrowser:
    def __init__(self, pool: _SharedBrowserPool) -> None:
        self._pool = pool
        self._lock = threading.Lock()
        self._pages: set[cdp.Page] = set()

    def new_page(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        page = self._pool.get().new_page(*args, **kwargs)
        orig_close = page.close

        def tracked_close() -> None:
            with self._lock:
                self._pages.discard(page)
            orig_close()

        page.close = tracked_close  # type: ignore[method-assign]
        with self._lock:
            self._pages.add(page)
        return page

    def close(self) -> None:
        with self._lock:
            pages = list(self._pages)
            self._pages.clear()
        for page in pages:
            with contextlib.suppress(Exception):
                page.close()


@pytest.fixture(scope="module", autouse=True)
def _shared_chrome() -> Iterator[None]:
    if not HAS_BROWSER:
        yield
        return
    real_launch = cdp.launch
    pool = _SharedBrowserPool(real_launch)
    mp = pytest.MonkeyPatch()

    def borrowed_launch(args=(), executable=None, timeout=30):  # noqa: ANN001, ANN202
        if executable is not None:
            return real_launch(args, executable=executable, timeout=timeout)
        pool.get()
        return _BorrowedBrowser(pool)

    mp.setattr(cdp, "launch", borrowed_launch)
    try:
        yield
    finally:
        mp.undo()
        pool.shutdown()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NEOS75_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def service(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Service, Client]]:
    monkeypatch.setattr(engine_module, "RETRY_S", 0.05)
    monkeypatch.setattr(engine_module, "TICK_S", 0.05)
    monkeypatch.setattr(runner_module, "CONFIG_CHECK_S", 0.05)
    engine = Engine(Settings(run_on_start=False), fake=True, config=home / "pages.json",
                    settings_path=home / "settings.json", log_stdout=False)
    svc = Service(engine, port=0, discovery=home / "service.json", poll_interval=0.01)
    thread = svc.start_background()
    for _ in range(200):
        if (home / "service.json").exists():
            break
        time.sleep(0.005)
    client = Client.discover(home / "service.json", timeout=10)
    yield svc, client
    svc.shutdown()
    thread.join(10)


def wait_for(predicate, timeout: float = 30.0, step: float = 0.02):  # noqa: ANN001, ANN201
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    raise AssertionError("timed out")


# --- catalog ---------------------------------------------------------------------------------------------

def test_entry_split_and_join_roundtrip() -> None:
    name, options = catalog.split("neos_photo?src=D:/pictures/a b.jpg&full=1")
    assert name == "neos_photo" and options == {"src": "D:/pictures/a b.jpg", "full": "1"}
    entry = catalog.join(name, {**options, "fit": ""})          # empty values are left out
    assert catalog.split(entry) == (name, options)
    assert "D:/pictures/a%20b.jpg" in entry                       # paths stay readable, spaces as %20
    from neos75screen.live.library import Widget
    assert Widget(Path("x.html").resolve(), entry.partition("?")[2]).url.endswith("src=D:/pictures/a%20b.jpg&full=1")
    assert catalog.join("neos_clock", {}) == "neos_clock"


def test_widgets_have_titles_groups_and_options() -> None:
    items = {w["name"]: w for w in catalog.widgets()}
    assert items["neos_clock"]["title"] == "时钟" and items["neos_clock"]["group"] == "neos"
    assert items["hifi_clock"]["group"] == "classic"
    keys = [o["key"] for o in items["neos_photo"]["options"]]
    assert keys == ["src", "full", "fit", "pill"]
    assert items["neos_photo"]["status_bar"] is False and items["neos_hifi_player"]["fps"] == 20.0
    for name in ("neos_cassette", "retro_player"):
        assert items[name]["fps"] == 12 and items[name]["adaptive"]
    tape_options = items["neos_cassette"]["options"]
    assert [o["key"] for o in tape_options] == ["cover", "tint"]
    for opt in tape_options:
        assert opt["type"] == "bool" and opt["on"] == "1" and opt["off"] == "0" and opt["default"] is True


def test_page_meta_tags_describe_a_page(tmp_path: Path) -> None:
    page = tmp_path / "weather.html"
    page.write_text('<!doctype html><html><head><meta name="neos75:title" content="天气">'
                    '<meta name="neos75:description" content="今天的天气">'
                    """<meta name="neos75:options" content='[{"key": "city", "type": "text"}, {"bad": 1}]'>"""
                    '</head><body data-fps="5" data-status="off"></body></html>', encoding="utf-8")
    info = catalog.describe("weather", page, [tmp_path])
    assert info["title"] == "天气" and info["description"] == "今天的天气" and info["group"] == "extra"
    assert info["options"] == [{"key": "city", "type": "text"}] and info["fps"] == 5.0 and not info["status_bar"]
    assert "weather" in [w["name"] for w in catalog.widgets([tmp_path])]


@pytest.mark.parametrize(("attrs", "fps", "limit", "adaptive"), [
    ("", 12, None, True),
    ('data-fps="12" data-max-fps="30"', 12, 30, True),
    ("data-max-fps='24' data-fps='12.5'", 12.5, 24, True),
    ("data-fps=12 data-max-fps=60", 12, 60, True),
    ("data-fps=16", 16, None, True),
    ("data-max-fps=30", 12, 30, True),
    ("data-fps=0 data-max-fps=30", 12, 30, True),
    ("data-fps=12 data-max-fps=12", 12, None, False),
    ("data-fps=12 data-max-fps=8", 8, None, False),
    ("data-fps=12 data-max-fps=auto", 12, None, True),
    ("data-fps=30 data-max-fps=120", 30, None, True),
])
def test_catalog_adaptive_fps(tmp_path: Path, attrs: str, fps: float, limit: float | None, adaptive: bool) -> None:
    page = tmp_path / "speed.html"
    page.write_text(f"<body {attrs}></body>", encoding="utf-8")
    info = catalog.describe("speed", page)
    assert info["fps"] == fps and info["adaptive"] is adaptive
    if limit is None:
        assert "max_fps" not in info
    else:
        assert info["max_fps"] == limit


def test_selection_labels_follow_the_stock_pages() -> None:
    pages = catalog.selection(["neos_clock", "neos_photo?full=1", "nope"])
    assert [p["label"] for p in pages] == ["Page 7", "Page 8", "Page 9"]
    assert pages[1]["options"] == {"full": "1"} and pages[1]["title"] == "图片"
    assert pages[2]["known"] is False


def test_settings_validate_and_persist(home: Path) -> None:
    settings = Settings.load()
    assert settings.run_on_start is True and settings.quality == 88
    with pytest.raises(ValueError):
        Settings().update({"quality": 5})
    with pytest.raises(ValueError):
        Settings().update({"run_on_start": "yes"})
    settings.update({"interval": 2, "unknown": 1}).save()
    assert Settings.load().interval == 2.0
    (home / "settings.json").write_text("{broken", encoding="utf-8")
    assert Settings.load().interval == 1.0                      # a broken file falls back to defaults


# --- HTTP API --------------------------------------------------------------------------------------------

def _raw(port: int, path: str, headers: dict | None = None) -> int:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_api_needs_the_token_and_a_local_host(service) -> None:  # noqa: ANN001
    svc, api = service
    assert _raw(svc.port, "/api/health") == 200
    assert _raw(svc.port, "/api/status") == 401
    assert _raw(svc.port, "/api/status", {"X-Neos75-Token": "wrong"}) == 401
    assert _raw(svc.port, f"/api/status?token={svc.token}") == 200
    assert _raw(svc.port, "/api/health", {"Host": "evil.example:80"}) == 403
    assert api.get("/api/status")["service"]["fake"] is True


def test_status_before_the_runner_starts(service) -> None:  # noqa: ANN001
    _, api = service
    status = api.get("/api/status")
    assert status["runner"]["state"] == "stopped" and status["device"]["state"] == "idle"
    assert [p["entry"] for p in status["pages"]] == library.DEFAULT_PAGES
    assert status["keyboard"] == {"reported": False, "simulated": True}


def test_pages_api_edits_the_selection_file(service, home: Path) -> None:  # noqa: ANN001
    _, api = service
    api.put("/api/pages", {"pages": ["neos_clock", "neos_system"]})
    assert json.loads((home / "pages.json").read_text(encoding="utf-8"))["pages"] == ["neos_clock", "neos_system"]
    api.post("/api/pages/add", {"entry": "neos_photo?full=1", "position": 0})
    api.post("/api/pages/move", {"from": 0, "to": 2})
    pages = api.post("/api/pages/remove", {"index": 0})
    assert [p["entry"] for p in pages] == ["neos_system", "neos_photo?full=1"]
    pages = api.post("/api/pages/replace", {"index": 1, "entry": "neos_photo?full=1&fit=contain"})
    assert pages[1]["options"] == {"full": "1", "fit": "contain"} and pages[1]["label"] == "Page 8"
    with pytest.raises(ApiFailure) as err:
        api.put("/api/pages", {"pages": ["nope"]})
    assert err.value.status == 400 and "unknown widget" in str(err.value)
    with pytest.raises(ApiFailure):
        api.put("/api/pages", {"pages": ["neos_clock"] * 9})
    with pytest.raises(ApiFailure):
        api.post("/api/pages/remove", {"index": 7})
    with pytest.raises(ApiFailure):
        api.put("/api/pages", {"pages": []})
    assert [p["entry"] for p in api.get("/api/pages")] == ["neos_system", "neos_photo?full=1&fit=contain"]


def test_settings_api(service, home: Path) -> None:  # noqa: ANN001
    _, api = service
    assert api.put("/api/settings", {"quality": 80})["quality"] == 80
    assert json.loads((home / "settings.json").read_text(encoding="utf-8"))["quality"] == 80
    with pytest.raises(ApiFailure) as err:
        api.put("/api/settings", {"interval": 0})
    assert err.value.status == 400


def test_knob_and_screen_need_a_running_fake(service) -> None:  # noqa: ANN001
    _, api = service
    with pytest.raises(ApiFailure) as err:
        api.post("/api/knob", {"direction": 1})
    assert err.value.status == 409
    with pytest.raises(ApiFailure) as err:
        api.get("/api/screen.jpg", raw=True)
    assert err.value.status == 404
    with pytest.raises(ApiFailure) as err:
        api.get("/api/nothing")
    assert err.value.status == 404


def test_event_stream_starts_with_status_and_reports_selection_changes(service) -> None:  # noqa: ANN001
    _, api = service
    events: list[dict] = []

    def listen() -> None:
        for event in api.events():
            events.append(event)
            if event["type"] == "selection":
                return

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()
    wait_for(lambda: events)
    assert events[0]["type"] == "status" and "runner" in events[0]
    api.put("/api/pages", {"pages": ["neos_nixie"]})
    thread.join(10)
    assert events[-1]["type"] == "selection" and events[-1]["pages"][0]["entry"] == "neos_nixie"


def test_selection_file_edited_elsewhere_is_announced(service, home: Path) -> None:  # noqa: ANN001
    svc, _ = service
    sub = svc.engine.bus.subscribe()
    library.save(home / "pages.json", ["neos_cassette"])         # e.g. `neos75 pages` in another terminal
    event = wait_for(lambda: next((e for e in _drain(sub) if e["type"] == "selection"), None), timeout=5)
    assert event["pages"][0]["entry"] == "neos_cassette"


def test_mirror_announces_every_screen_update(service) -> None:  # noqa: ANN001
    svc, _ = service
    engine = svc.engine
    sub = engine.bus.subscribe()
    try:
        # Even a burst of completed updates must reach the mirror in order. It coalesces slow image loads itself.
        for _ in range(12):
            engine._on_update(None)
        versions = [e["frame_version"] for e in _drain(sub) if e["type"] == "frame"]
        assert versions == list(range(1, 13))
    finally:
        engine.bus.unsubscribe(sub)


def _drain(q) -> list[dict]:  # noqa: ANN001
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_discovery_file_is_removed_on_shutdown(home: Path) -> None:
    engine = Engine(Settings(run_on_start=False), fake=True, config=home / "pages.json", log_stdout=False)
    svc = Service(engine, port=0, discovery=home / "service.json", poll_interval=0.01)
    thread = svc.start_background()
    wait_for(lambda: (home / "service.json").exists(), timeout=5)
    Client.discover(home / "service.json").post("/api/shutdown")
    thread.join(10)
    assert not (home / "service.json").exists()
    with pytest.raises(ServiceUnavailable):
        Client.discover(home / "service.json")


@browser
def test_runner_on_the_fake_screen(service) -> None:  # noqa: ANN001
    """Start the real runner (headless Chrome) on the fake screen: frames, keyboard, knob, mirror, stop."""
    svc, api = service
    api.put("/api/pages", {"pages": ["neos_clock", "neos_system"]})
    api.post("/api/runner/start")
    status = wait_for(lambda: (s := api.get("/api/status"))["runner"]["frames"] > 0 and s, timeout=60)
    assert status["device"]["state"] == "connected" and status["runner"]["paged"] is True
    assert status["runner"]["page"] == "neos_clock" and status["runner"]["label"] == "Page 7"
    assert api.get("/api/screen.jpg", raw=True)[:2] == b"\xff\xd8"
    keyboard = api.get("/api/status")["keyboard"]
    assert keyboard["simulated"] is True and keyboard["reported"] is False   # a demo never invents a battery
    api.post("/api/fake/keyboard", {"battery": 55, "link": 5})
    svc.engine._runner._keyboard_at -= 10                        # next poll now, not in 5 s
    svc.engine._runner._wake.set()
    keyboard = wait_for(lambda: (k := api.get("/api/status")["keyboard"]).get("battery") == 55 and k, timeout=10)
    assert keyboard["simulated"] is True and keyboard["connection"] == "wired"
    api.post("/api/knob", {"direction": 1})                      # turn to Page 8
    wait_for(lambda: api.get("/api/status")["runner"]["page"] == "neos_system", timeout=10)
    api.post("/api/knob", {"direction": 1})                      # past the last host page: a stock page
    wait_for(lambda: api.get("/api/status")["runner"]["visible"] is False, timeout=10)
    api.post("/api/pages/add", {"entry": "neos_nixie"})          # hot reload: 3 pages registered
    wait_for(lambda: svc.engine._fake_device is not None and svc.engine._fake_device.pages == 3, timeout=20)
    api.post("/api/runner/stop")
    status = api.get("/api/status")
    assert status["runner"]["state"] == "stopped" and status["device"]["state"] == "idle"


@browser
def test_a_lost_screen_is_opened_again(service) -> None:  # noqa: ANN001
    """Unplugging (the transport's reads fail) ends the session at once; the service then opens the screen again."""
    svc, api = service
    api.put("/api/pages", {"pages": ["neos_clock"]})
    api.post("/api/runner/start")
    wait_for(lambda: api.get("/api/status")["runner"]["frames"] > 0, timeout=60)
    lost = svc.engine._screen
    lost._t.disconnect()
    status = wait_for(lambda: (s := api.get("/api/status"))["device"]["state"] == "absent" and s, timeout=5)
    assert status["runner"]["state"] == "waiting"
    wait_for(lambda: svc.engine._screen not in (None, lost) and api.get("/api/status")["runner"]["frames"] > 0,
             timeout=60)
    assert api.get("/api/status")["device"]["state"] == "connected"


def test_a_screen_that_appears_again_is_opened_after_its_boot(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the screen is missing it is looked for every RETRY_S; once it is enumerated again (it has just booted)
    it is opened only APPEAR_WAIT_S later."""
    from neos75screen import transport
    from neos75screen.errors import DeviceNotFound
    from neos75screen.service import engine as engine_module
    monkeypatch.setattr(engine_module, "RETRY_S", 0.02)
    monkeypatch.setattr(engine_module, "APPEAR_WAIT_S", 0.15)
    from types import SimpleNamespace

    present = iter([False, True, True, True])
    monkeypatch.setattr(transport, "screen_present", lambda: next(present))
    engine = Engine(Settings(run_on_start=False), fake=False, config=home / "pages.json", log_stdout=False)
    opened: list[float] = []
    closed = []
    booting = SimpleNamespace(realtime=False, close=lambda: closed.append("booting"))
    ready = SimpleNamespace(realtime=True, close=lambda: closed.append("ready"),
                            on_page=lambda cb: None, on_visibility=lambda cb: None, on_knob=lambda cb: None,
                            capabilities=SimpleNamespace(knob=False))

    def open_screen():
        opened.append(time.monotonic())
        if len(opened) == 1:
            raise DeviceNotFound("unplugged")
        if len(opened) == 2:
            raise TimeoutError("not ready")
        return booting if len(opened) == 3 else ready

    def finish_run(runner, seconds):
        assert engine.device_state == "connected"
        raise engine_module._Stop

    monkeypatch.setattr(engine, "_describe_device", lambda screen: {})
    monkeypatch.setattr(engine_module.ServiceRunner, "run", finish_run)
    monkeypatch.setattr(engine.knobs, "screen_session", lambda: None)
    engine._open_screen = open_screen
    try:
        engine.start()
        wait_for(lambda: closed == ["booting", "ready"], timeout=5)
        assert len(opened) == 4 and opened[1] - opened[0] >= 0.15
        assert opened[2] - opened[1] >= 0.02 and opened[3] - opened[2] >= 0.02
        messages = [entry["message"] for entry in engine.log_lines]
        assert sum("screen found" in m for m in messages) == 1
        assert not any("runner error" in m for m in messages)
        assert engine._screen is None
    finally:
        engine.close()


@browser
@pytest.mark.parametrize("entry", ["neos_cassette", "retro_player"])
def test_idle_cassette_is_pixel_stable_offline(entry: str) -> None:
    import hashlib
    import io
    from PIL import Image
    from contextlib import closing

    widget = library.resolve([entry])[0]
    with closing(cdp.launch(["--allow-file-access-from-files"])) as browser:
        tab = browser.new_page()
        tab.send("Network.enable")
        tab.send("Network.setBlockedURLs", {"urls": ["http://*", "https://*"]})
        tab.goto(widget.url)
        # Park the teeth at the fractional angle that produced six dirty clusters in Chrome.
        media = {"has_media": True, "playing": True, "pos": 134, "dur": 338}
        for now in (1, 1001, 2001, 2330.60846):
            cdp.update_widget(tab, {**media, "now": now})
        idle = {**media, "has_media": False, "playing": False}
        cdp.update_widget(tab, {**idle, "now": 3000})
        assert tab.evaluate("() => document.getElementById('title').textContent") == "No tape"
        assert tab.evaluate("""() => Array.from(document.fonts).some(
            f => f.family.includes('Shadows Into Light') && f.status === 'loaded')""")
        tab.evaluate("""() => {
            window.mutations = 0;
            new MutationObserver(list => window.mutations += list.length)
                .observe(document.body, {subtree:true, childList:true, attributes:true, characterData:true});
        }""")
        snapshots = set()
        for i in range(12):
            cdp.update_widget(tab, {**idle, "now": 4000 + i * 100})
            snapshots.add(hashlib.sha256(tab.screenshot()).digest())
        # The recessed lip must paint across both reels, including where they cover the window.
        x, y, width = tab.evaluate("""() => {
            const r = document.querySelector(".window").getBoundingClientRect(); return [r.x, r.y, r.width];
        }""")
        with Image.open(io.BytesIO(tab.screenshot())) as img:
            lip = {img.getpixel((px, round(y) + 3)) for px in range(round(x + width * .15), round(x + width * .85))}
            assert len(lip) == 1
            red, green, blue = lip.pop()[:3]
            assert red == green == blue and 80 < red < 200
        assert len(snapshots) == 1
        assert tab.evaluate("() => window.mutations") == 0
        cdp.update_widget(tab, {**media, "title": "Playing again", "now": 6000})
        assert tab.evaluate("() => document.getElementById('title').textContent") == "Playing again"
        assert hashlib.sha256(tab.screenshot()).digest() not in snapshots


def offline_tab(browser_instance, entry, events=None):
    tab = browser_instance.new_page()
    if events is not None:
        tab.on(lambda method, params: events.append((method, params)))
        tab.send("Runtime.enable")
    tab.send("Network.enable")
    tab.send("Network.setBlockedURLs", {"urls": ["http://*", "https://*"]})
    tab.goto(library.resolve([entry])[0].url)
    return tab


@browser
def test_renamed_cassettes_load_as_custom_pages_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil
    from tempfile import TemporaryDirectory

    design = library.ROOT / "design"
    # A sibling of custom/ has the same relative URLs. Reuse the shared artwork in place,
    # without copying the vendor tree or requiring permission to create links on Windows.
    with TemporaryDirectory(dir=design) as folder:
        custom = Path(folder)
        shutil.copyfile(design / "neos/neos_cassette.html", custom / "my_tape.html")
        shutil.copyfile(design / "widgets/retro_player.html", custom / "my_retro.html")
        monkeypatch.setattr(library, "CUSTOM_DIR", custom)
        monkeypatch.setattr(library, "LIBRARY_DIRS", [custom])
        monkeypatch.setattr(check_module, "SETTLE_S", 0.01)
        assert catalog.cycle_entry_variant("my_tape") == ("my_tape?tint=0", "仅封面")
        for name, title in (("my_tape", "磁带"), ("my_retro", "经典 · 磁带播放")):
            report = check_module.check(name)
            assert report["ok"] and report["has_update"], report["problems"]
            assert report["meta"]["group"] == "custom" and report["meta"]["title"] == title


@browser
def test_custom_page_example_animates_and_accepts_mapped_input(tmp_path: Path, connect) -> None:
    from neos75screen.live.pacing import MAX_FPS

    readme = (library.ROOT / "design/custom/README.md").read_text(encoding="utf-8")
    path = tmp_path / "dial.html"
    path.write_text(readme.split("```html", 1)[1].split("```", 1)[0], encoding="utf-8")
    screen, _, _ = connect(profile="v2-knob")
    runner = runner_module.WidgetRunner([path], screen=screen)
    widget = runner.pages[0]
    with contextlib.closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        with contextlib.closing(offline_tab(chrome, str(path))) as tab:
            runner._read_page_attrs(tab, widget)
            assert widget not in runner._fps and runner._max_fps[widget] == MAX_FPS

            def update(t: float) -> float:
                runner._update_tab(tab, {"frame": runner._active_frame(widget, t)})
                return tab.evaluate("() => document.getElementById('needle').getBoundingClientRect().left")

            start = update(1)
            assert update(1.25) == start + 20
            assert runner.page_input("volume", "ccw")
            update(1.5)
            assert update(2) == start
            assert runner.page_input("screen", "press")
            paused = update(2.25)
            assert update(3) == paused
            tab.evaluate("() => { delete window.neos75Update }")
            runner._read_page_attrs(tab, widget)
            assert not runner.page_input("screen", "press")


@browser
@pytest.mark.parametrize("entry", ["neos_cassette", "retro_player"])
def test_cassette_reels_share_the_hub_axes_offline(entry: str) -> None:
    with contextlib.closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        with contextlib.closing(offline_tab(chrome, entry)) as tab:
            for pos in (0, 37, 64, 128):
                cdp.update_widget(tab, {"pos": pos, "dur": 128, "has_media": True, "playing": True,
                                        "now": 10000 + pos * 1000})
                # Measure the full circles behind the cropped window, including the core's border.
                errors = tab.evaluate("""() => ['.reelOne', '.reelTwo'].map((selector, i) => {
                    const hub = document.querySelectorAll('.circle')[i];
                    const reel = document.querySelector(selector);
                    const h = hub.getBoundingClientRect(), r = reel.getBoundingClientRect();
                    const t = hub.querySelector('.teethBox').getBoundingClientRect();
                    const s = getComputedStyle(reel, '::after');
                    const px = k => parseFloat(s[k]);
                    const border = s.boxSizing === 'border-box' ? 0 : px('borderLeftWidth');
                    const x = h.x + h.width/2, y = h.y + h.height/2;
                    return [h.width - h.height, r.width - r.height,
                            t.x + t.width/2 - x, t.y + t.height/2 - y,
                            r.x + r.width/2 - x, r.y + r.height/2 - y,
                            r.x + px('left') + px('marginLeft') + px('width')/2 + border - x,
                            r.y + px('top') + px('marginTop') + px('height')/2 + border - y];
                })""")
                assert all(abs(error) < 0.05 for side in errors for error in side), (entry, pos, errors)


@browser
def test_cassette_rotation_stays_in_two_small_regions_offline() -> None:
    from contextlib import closing
    from neos75screen.live import regions, render

    with closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        with closing(offline_tab(chrome, "neos_cassette")) as tab:
            previous = None
            for i in range(5):
                # Stay between two time ticks and below one visible step of the tape packs.
                cdp.update_widget(tab, {"now": 10000 + i * 1000 / 12, "pos": 134.1 + i / 12, "dur": 338,
                                        "playing": True, "has_media": True, "artwork_color": "#3278df"})
                frame = render.screenshot_image(tab)
                if previous is not None:
                    assert regions.dirty_regions(previous, frame) == [(128, 144, 32, 32), (320, 144, 32, 32)]
                previous = frame
            # The blue opening must end inside the cream rim, even along its lower edge.
            for cx in (144, 336):
                red, _, blue = frame.getpixel((cx, 160))
                assert blue > red + 20
                for y in range(-22, 22):
                    for x in range(-22, 22):
                        if (x + .5) ** 2 + (y + .5) ** 2 >= 15 ** 2:
                            red, _, blue = frame.getpixel((cx + x, 160 + y))
                            assert blue <= red + 15, (cx + x, 160 + y)


@browser
def test_cover_spectrum_follows_live_style_offline(tmp_path: Path) -> None:
    platter, stage = library.resolve(["neos_cover?style=platter", "neos_cover"])
    runner = runner_module.WidgetRunner([platter], out_dir=tmp_path)
    visible = """() => getComputedStyle(document.getElementById('mini-spec')).visibility === 'visible'"""
    with contextlib.closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        with contextlib.closing(offline_tab(chrome, platter.name)) as tab:
            tabs = {platter: tab}
            runner._read_page_attrs(tab, platter)
            assert not runner._audio and not tab.evaluate(visible)
            assert tab.evaluate("() => document.querySelectorAll('#mini-spec i').length") == 0
            for widget in (stage, platter, stage):
                runner._apply_inplace_option_updates([widget], tabs)
                cdp.update_widget(tab, {"playing": True, "has_media": True, "spec": [0.75] * 24})
                assert runner._audio == ({stage} if widget == stage else set())
                assert tab.evaluate(visible) == (widget == stage)
                if widget == stage:
                    assert tab.evaluate("() => document.querySelector('#mini-spec i').offsetHeight") == 18
                cdp.update_widget(tab, {"playing": False})
                assert not tab.evaluate(visible)
                assert tab.evaluate("() => document.getElementById('state').textContent") == "Paused"


@browser
def test_cached_music_pages_follow_track_and_late_artwork_during_animation_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    import io
    from types import SimpleNamespace

    from PIL import Image

    from neos75screen.live import render
    from neos75screen.live.providers import ExternalMedia

    now = 100.0
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(runner_module, "time", clock)
    media = ExternalMedia(now=clock.monotonic)
    slots = {}

    def cache_page(index: int, jpeg: bytes) -> SimpleNamespace:
        assert len(jpeg) <= screen.cache_slot_bytes
        slots[index] = jpeg
        return SimpleNamespace(shown=True)

    screen = SimpleNamespace(capabilities=SimpleNamespace(host_pages=True, page_cache=True),
                             cache_slot_bytes=18176, cache_page=cache_page)
    pages = library.resolve(["neos_player", "neos_cover?style=platter"])
    runner = runner_module.WidgetRunner(pages, screen=screen)
    centers = [(97, 176), (240, 142)]  # Sleeve and record label.
    with contextlib.closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        tabs = {page: offline_tab(chrome, page.name) for page in pages}
        for page, tab in tabs.items():
            runner._read_page_attrs(tab, page)
        # The second cover for B arrives without a change to the track metadata.
        for title, color in [("A", (255, 0, 0)), ("B", (0, 0, 255)), ("B", (0, 255, 0))]:
            raw = io.BytesIO()
            Image.new("RGB", (64, 64), color).save(raw, "PNG")
            media.push({"title": title, "playing": True, "dur": 180,
                        "artwork": "data:image/png;base64," + base64.b64encode(raw.getvalue()).decode()})
            # The visible tab has already received the new cover when the runner checks the cache.
            active = tabs[pages[runner.index]]
            runner._update_tab(active, media.snapshot())
            runner._last_frame = render.screenshot_image(active)
            runner._last_capture = runner._last_frame.tobytes()
            for _ in range(48):
                now += 1 / 12
                runner._changed_at = now
                runner._refresh_cache(tabs, media.snapshot(), 1 / 12, animating=True)

            # Turn away and back without a live frame in between. Only the stored JPEG is visible.
            for index in (1, 0):
                runner._on_page(SimpleNamespace(page=index))
                runner.index = runner._next_index()
                assert runner.index == index
                with Image.open(io.BytesIO(slots[index])) as image:
                    assert image.format == "JPEG" and image.size == (480, 360)
                    pixel = image.getpixel(centers[index])
                    assert max(abs(a - b) for a, b in zip(pixel, color)) < 25, (title, index, pixel, color)


@browser
def test_rotating_artwork_keeps_static_background_off_the_wire() -> None:
    from neos75screen.live import regions, render

    with contextlib.closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        with contextlib.closing(offline_tab(chrome, "neos_cover?style=platter")) as tab:
            shown = None
            for i in range(10):
                cdp.update_widget(tab, {"now": 10000 + 250 * i, "playing": True, "has_media": True,
                                        "pos": 65 + 0.25 * i, "dur": 190, "page_label": "Page 10",
                                        "spec": [0.2 if i % 2 else 0.8] * 24})
                frame = render.screenshot_image(tab)
                rects, shown = regions.live_regions(shown, frame)
                if i >= 2:  # Fonts and artwork can still settle after navigation.
                    assert rects and any(x <= 240 < x + w and y <= 142 < y + h for x, y, w, h in rects)


@browser
def test_builtin_geometry_and_media_states_offline() -> None:
    from contextlib import closing
    from neos75screen.service.check import SAMPLE

    tape = ".sticker,.stripe,.middle,.window,.circle,.a-side,.c90,.logo,#title,#artist"
    structure = {
        "neos_cassette": tape, "retro_player": tape + ",.bar",
        "hifi_system": ".vu-meter,#eq,.fader,.fader .track",
        "neos_system": ".row,.track,.foot > div,.foot span",
        "neos_clock": ".bg,.pill,.big",
        "neos_hifi_clock": "svg,#ticks,#nums",
        "neos_hifi_meters": ".vu,.fader,.fader .track",
        "neos_hifi_player": "#title,#artist,#state,.spec,.track,.scale,.tr",
        "neos_cover": "#art-frame,#title,#artist,#state,#track,#mini-spec",
        "neos_nixie": ".veil,.ghost,.digits,.sec",
        "neos_media": ".strip,.empty,.badge-row",
        "neos_photo": ".strip,.empty",
        "neos_player": "#title,#artist,#state,.track",
        "hifi_clock": ".clock,.side,.rule,.next,.dial__center",
        "hifi_player": ".panel,.title,.row,.track",
        "retro_clock": ".clock,.base,.display,.row,.col,.glass-tube",
    }
    assert structure.keys() == {p.stem for d in library.LIBRARY_DIRS[:2] for p in d.glob("*.html")}
    cases = {
        "sample_en": {},
        "idle_no_media": {"has_media": False, "playing": False},  # includes stale sample metadata
        "no_artist": {"artist": "", "cpu": 0, "mem": 0, "disk": 0, "net": 0, "temp": 0},
        "empty_title_with_media": {"title": ""},
        "cjk_ja_titles": {"title": "月明かりの帰り道" * 6, "artist": "星の旅人" * 6},
        "extreme_numbers": {"cpu": 100, "gpu": 100, "mem": 100, "disk": 100, "temp": None, "net": 123.4},
    }
    with closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        def check_entry(item: tuple[str, str]) -> None:
            entry, selectors = item
            events = []
            with closing(offline_tab(chrome, entry, events)) as tab:
                # Cover slots collapse on missing art. Exercise every metadata case within each
                # layout, explicitly restoring artwork after the idle case clears the cache.
                baselines = {}
                empty = {"artwork": "", "artwork_id": "", "artwork_color": ""}
                samples = [(False, name, {**empty, **row}) for name, row in cases.items()]
                if entry in ("neos_player", "neos_hifi_player", "neos_cassette", "neos_cover"):
                    art = tab.evaluate("keys => Object.fromEntries(keys.map(key => [key, DATA[key]]))", list(empty))
                    assert art["artwork"]
                    samples.extend((True, name, {**art, **row}) for name, row in cases.items()
                                   if row.get("has_media", True))
                for covered, case, overrides in samples:
                    cdp.update_widget(tab, {**SAMPLE, **overrides, "page_label": "Page 7", "now": 1234567890})
                    boxes = tab.evaluate("""sels => sels.split(',').map(s =>
                        Array.from(document.querySelectorAll(s), e => {
                            const {x,y,width,height} = e.getBoundingClientRect(); return [x,y,width,height];
                        }))""", selectors)
                    assert all(boxes), (entry, selectors)
                    assert boxes == baselines.setdefault(covered, boxes), (entry, covered, case, selectors)
                    if entry == "neos_hifi_player" and covered:
                        # Only the strip artwork changes. Metadata and spectrum must not move.
                        assert boxes == baselines[False], (entry, case, selectors)
                    if entry in ("neos_cassette", "retro_player"):
                        assert tab.evaluate("""() => {
                            const r = s => document.querySelector(s).getBoundingClientRect();
                            const text = document.querySelector(".sticker .artist") ? "#artist" : "#title";
                            const shadow = parseFloat(getComputedStyle(document.querySelector(".middle")).fontSize) / 2;
                            return r("#title").top >= r(".sticker").top && r("#title").left > r(".a-side").right &&
                                r(text).bottom < r(".middle").top - shadow &&
                                r(".middle").bottom + shadow < r(".c90").top;
                        }"""), (entry, case)
                    if case == "idle_no_media" and entry in ("neos_cassette", "neos_player", "neos_hifi_player",
                                                             "neos_cover", "retro_player", "hifi_player"):
                        assert tab.evaluate("""() => {
                            const el = id => document.getElementById(id);
                            const bar = el("bar") || el("prog");
                            return el("pos").textContent === "0:00" && (el("dur") || el("rem")).textContent === "--:--" &&
                                ["", "Nothing playing"].includes(el("artist").textContent) &&
                                (!bar || bar.style.width === "0%") && (!el("tape") || el("tape").style.getPropertyValue("--p") === "0");
                        }"""), entry
                requests = [p for m, p in events if m == "Network.requestWillBeSent"]
                assert not [p["request"]["url"] for p in requests if p["type"] in ("Stylesheet", "Font")
                            and p["request"]["url"].startswith(("http://", "https://"))], entry
                assert not [p for m, p in events if m == "Runtime.exceptionThrown"], entry

        with ThreadPoolExecutor(max_workers=6) as pool:
            for fut in [pool.submit(check_entry, item) for item in structure.items()]:
                fut.result()


@browser
def test_music_cover_variants_and_fallback_offline() -> None:
    """A style change must reuse the last image, and clearing it must restore the entire stock layout."""
    from contextlib import closing

    with closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        for entry, option, off in (("neos_player", "", "off"), ("neos_hifi_player", "", "0"),
                                   ("neos_cassette", "stamp", "off"), ("neos_cover", "platter", None)):
            with closing(offline_tab(chrome, entry)) as tab:
                key = "style" if entry == "neos_cover" else "cover"
                opts = {key: option} if option else {}
                change = "opts => window.neos75SetOptions(opts)"
                cdp.update_widget(tab, {"now": 1000, "title": "长歌名" * 14, "artist": "Artist", "playing": False})
                tab.evaluate(change, opts)
                assert tab.evaluate("""() => {
                    const photo = document.querySelector('#artImg, #stampImg');
                    const box = el => el.getBoundingClientRect();
                    return document.body.classList.contains('has-art') && photo.naturalWidth > 0 &&
                        ['title', 'artist'].every(id => {
                            const a = box(photo), b = box(document.getElementById(id));
                            return a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top;
                        });
                }"""), entry
                # Compare actual layout and colours, independent of subpixel antialiasing
                # on the rounded cassette shell when the stamp casts a shadow.
                layout = """() => [...document.querySelectorAll(
                    '#title,#artist,#album,#track,#stamp,.sleeve,.stripe,.circle'
                )].map(el => {
                    const {x, y, width, height} = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return [x, y, width, height, s.fontSize, s.color, s.background, s.borderTopColor];
                })"""
                if off:
                    tab.evaluate(change, {key: off})
                    original = tab.evaluate(layout)
                    tab.evaluate(change, opts)
                    assert tab.evaluate(layout) != original, entry
                if entry == "neos_hifi_player":
                    assert tab.evaluate("""() => {
                        const art = artImg.getBoundingClientRect();
                        const strip = document.querySelector('.strip').getBoundingClientRect();
                        const spectrum = document.querySelector('.spec').getBoundingClientRect();
                        return art.left <= strip.left && art.right >= strip.right &&
                            art.top === spectrum.top && art.right <= Math.floor(spectrum.left / 16) * 16;
                    }""")
                if entry == "neos_player":
                    assert tab.evaluate("""() => {
                        const disc = document.querySelector('.vinyl').getBoundingClientRect();
                        const sleeve = artImg.getBoundingClientRect();
                        const exposed = (disc.right - sleeve.right) / disc.width;
                        return Math.abs(exposed - 0.42) < 0.005 &&
                            labelImg.getBoundingClientRect().right > sleeve.right &&
                            disc.right < document.getElementById('title').getBoundingClientRect().left &&
                            labelImg.naturalWidth > 0 && labelImg.src === artImg.src;
                    }""")
                    tab.evaluate(change, {"cover": "card"})
                    assert tab.evaluate("() => !labelImg.hasAttribute('src') && artImg.naturalWidth > 0")
                    tab.evaluate(change, opts)
                if entry in ("neos_cover", "neos_player"):
                    rotation = "() => getComputedStyle(document.querySelector('#disc, #artImg')).transform"
                    start = tab.evaluate(rotation)
                    cdp.update_widget(tab, {"now": 1200, "playing": True})
                    cdp.update_widget(tab, {"now": 1300})
                    moving = tab.evaluate(rotation)
                    assert moving != start
                    if entry == "neos_cover":
                        # Rotation expands the bounding box, but keeps its centre and the label diameter.
                        assert tab.evaluate("""() => {
                            const disc = document.querySelector('.vinyl').getBoundingClientRect();
                            const art = artImg.getBoundingClientRect();
                            return Math.abs(artImg.offsetWidth / disc.width - 0.68) < 0.005 &&
                                artImg.offsetWidth === artImg.offsetHeight &&
                                Math.abs(art.x + art.width / 2 - disc.x - disc.width / 2) < 0.01 &&
                                Math.abs(art.y + art.height / 2 - disc.y - disc.height / 2) < 0.01 &&
                                !document.querySelector('#spindle')?.offsetWidth;
                        }""")
                    cdp.update_widget(tab, {"now": 1500, "playing": False})
                    cdp.update_widget(tab, {"now": 2500})
                    assert tab.evaluate(rotation) == moving
                    cdp.update_widget(tab, {"now": 9500, "playing": True})
                    assert tab.evaluate(rotation) == moving
                    cdp.update_widget(tab, {"now": 9600})
                    assert tab.evaluate(rotation) != moving
                    cdp.update_widget(tab, {"now": 9700, "playing": False})
                    if entry == "neos_cover":
                        tab.evaluate(change, {"style": "stage"})
                        assert tab.evaluate("() => [artImg.offsetWidth, artImg.offsetHeight]") == [252, 252]
                        tab.evaluate(change, opts)
                cdp.update_widget(tab, {"artwork": "", "artwork_id": "", "artwork_color": ""})
                assert tab.evaluate("""() => !document.body.classList.contains('has-art') &&
                    !document.querySelector('#artImg[src], #labelImg[src], #stampImg[src], #backdrop[src]')"""), entry
                if off:
                    assert tab.evaluate(layout) == original, entry


@browser
def test_cassette_stamp_and_tint_switch_independently_offline() -> None:
    stock, first, second = "rgb(253, 97, 57)", "rgb(18, 52, 86)", "rgb(52, 86, 120)"
    appearance = """() => [
        document.getElementById('stamp').offsetWidth > 0,
        getComputedStyle(document.querySelector('.stripe')).borderTopColor
    ]"""
    change = "opts => window.neos75SetOptions(opts)"
    with contextlib.closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        with contextlib.closing(offline_tab(chrome, "neos_cassette")) as tab:
            cdp.update_widget(tab, {"playing": False, "artwork_color": "#123456"})
            assert tab.evaluate(appearance) == [True, first]
            for opts, stamp, stripe in (
                ({"cover": "1", "tint": "1"}, True, first),
                ({"cover": "1", "tint": "0"}, True, stock),
                ({"cover": "0", "tint": "0"}, False, stock),
                ({"cover": "0", "tint": "1"}, False, first),
                ({"tint": "0"}, True, stock),
            ):
                tab.evaluate(change, opts)
                assert tab.evaluate(appearance) == [stamp, stripe], opts

            # The host may send a colour change without resending the image.
            tab.evaluate(change, {"cover": "0"})
            assert tab.evaluate(appearance) == [False, first]
            cdp.update_widget(tab, {"artwork_color": "#345678"})
            assert tab.evaluate(appearance) == [False, second]
            tab.evaluate(change, {})
            assert tab.evaluate(appearance) == [True, second]
            assert tab.evaluate("() => document.getElementById('stampImg').naturalWidth > 0")
            # Even with a stale colour, missing artwork must restore the original tape.
            cdp.update_widget(tab, {"artwork": "", "artwork_id": ""})
            assert tab.evaluate(appearance) == [False, stock]
            tab.evaluate(change, {"cover": "0"})
            assert tab.evaluate(appearance) == [False, stock]

        for legacy, stamp, stripe in (("stamp", True, stock), ("off", False, stock), ("theme", True, first)):
            with contextlib.closing(offline_tab(chrome, f"neos_cassette?cover={legacy}")) as tab:
                cdp.update_widget(tab, {"playing": False, "artwork_color": "#123456"})
                assert tab.evaluate(appearance) == [stamp, stripe], legacy


@browser
def test_cassette_platform_fonts_offline() -> None:
    from contextlib import closing

    cases = (
        ("Moonlight", "Moonlight", "Shadows Into Light", "Shadows Into Light"),
        ("春风", "春风", "Yozai", "Yozai"),
        ("春の月", "春月", "Yozai", "Yozai"),
        ("Lemon", "米津玄師", "Shadows Into Light", "Yozai"),
        ("さよーならまたいつか！", "米津玄师", "Yozai", "Yozai"),
        ("感電", "米津玄師", "Yozai", "Yozai"),
        ("紅蓮華", "LiSA", "Yozai", "Shadows Into Light"),
        ("富士山下", "陳奕迅", "Yozai", "Yozai"),
    )
    with closing(cdp.launch(["--allow-file-access-from-files"])) as chrome:
        for entry in ("neos_cassette", "retro_player"):
            with closing(offline_tab(chrome, entry)) as tab:
                tab.send("DOM.enable")
                tab.send("CSS.enable")
                root = tab.send("DOM.getDocument")["root"]["nodeId"]
                for title, artist, title_font, artist_font in cases:
                    cdp.update_widget(tab, {"has_media": True, "title": title, "artist": artist})
                    expected = {"#title": title_font, ".c90": "Lato"}
                    if entry == "retro_player":
                        expected["#pos"] = "VT323"
                        if title == "春の月":
                            expected["#artist"] = "DotGothic16"
                    else:
                        expected["#artist"] = artist_font
                    for selector, family in expected.items():
                        node = tab.send("DOM.querySelector", {"nodeId": root, "selector": selector})["nodeId"]
                        fonts = tab.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
                        assert fonts and all(f["isCustomFont"] and family in f["familyName"]
                                             for f in fonts if f["glyphCount"]), (entry, title, artist, selector, fonts)


def test_media_session_closure_resets_snapshot_and_local_clock() -> None:
    import asyncio
    from types import SimpleNamespace
    from neos75screen.live.providers import MediaProvider

    provider = MediaProvider()
    from neos75screen.live.platform_win import WindowsMediaSource

    provider._publish({"title": "Old", "pos": 134, "dur": 338, "playing": True}, "ok")
    row = asyncio.run(WindowsMediaSource().sample(SimpleNamespace(get_current_session=lambda: None)))
    provider._publish(row, "not_running")
    assert provider.snapshot() == {"title": "", "artist": "", "album": "", "app": "", "pos": 0, "dur": 0,
                                   "playing": False, "has_media": False,
                                   "artwork": "", "artwork_id": "", "artwork_color": ""}


@browser
def test_check_reports_offline_font_and_idle_only_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from neos75screen.service.check import check
    monkeypatch.setattr(check_module, "SETTLE_S", 0.01)

    path = tmp_path / "idle_check.html"
    path.write_text("""<link rel="stylesheet" href="http://127.0.0.1:1/fonts.css">
        <body><script>window.neos75Update = d => {
            if (!d.has_media) document.body.style.width = "600px";
        };</script></body>""", encoding="utf-8")
    report = check(str(path))
    assert any("离线" in w and "/fonts.css" in w for w in report["warnings"])
    assert any("idle content is" in w for w in report["warnings"])
    assert not any("idle content" in w for w in check(str(path), sample_overrides={})["warnings"])
    path.write_text("<body><script>window.neos75Update=d=>{if(!d.has_media)throw Error('idle failed')}</script>")
    assert any("idle failed" in p for p in check(str(path))["problems"])


@browser
def test_preview_endpoint_renders_and_caches(home: Path) -> None:
    from neos75screen.service.preview import Previewer
    previewer = Previewer(home / "previews", log=lambda *_: None)
    engine = Engine(Settings(run_on_start=False), fake=True, config=home / "pages.json", previewer=previewer,
                    log_stdout=False)
    svc = Service(engine, port=0, discovery=home / "service.json", poll_interval=0.01)
    thread = svc.start_background()
    try:
        api = wait_for(lambda: (home / "service.json").exists() and Client.discover(home / "service.json"), timeout=5)
        png = api.preview("neos_clock", width=240)
        assert png[:4] == b"\x89PNG"
        from PIL import Image
        import io
        assert Image.open(io.BytesIO(png)).size == (240, 180)
        assert len(list((home / "previews").glob("*.png"))) == 1
        with pytest.raises(ApiFailure) as err:
            api.preview("nope")
        assert err.value.status == 404
    finally:
        svc.shutdown()
        thread.join(15)


# --- neos75ctl -------------------------------------------------------------------------------------------

def run_cli(capsys: pytest.CaptureFixture, *argv: str) -> tuple[int, object]:
    code = ctl.main(["--json", *argv] if argv[0] != "--text" else list(argv[1:]))
    out = capsys.readouterr().out
    try:
        return code, json.loads(out)
    except ValueError:
        return code, out


def test_cli_pages_without_a_service_edit_the_file(home: Path, capsys: pytest.CaptureFixture) -> None:
    code, status = run_cli(capsys, "status")
    assert code == 0 and status["service"] is None
    code, pages = run_cli(capsys, "pages", "set", "neos_clock,neos_system", "neos_player")
    assert code == 0 and [p["entry"] for p in pages] == ["neos_clock", "neos_system", "neos_player"]
    code, pages = run_cli(capsys, "pages", "add", "neos_nixie", "--at", "8")
    assert [p["entry"] for p in pages] == ["neos_clock", "neos_nixie", "neos_system", "neos_player"]
    code, pages = run_cli(capsys, "pages", "move", "Page 10", "7")
    assert [p["entry"] for p in pages][0] == "neos_player"
    code, pages = run_cli(capsys, "pages", "remove", "neos_nixie")
    assert "neos_nixie" not in [p["entry"] for p in pages]
    code, pages = run_cli(capsys, "pages", "add", "neos_photo")
    code, pages = run_cli(capsys, "pages", "options", "10", "src=D:/a.jpg", "full=1")
    assert pages[3]["entry"] == "neos_photo?src=D:/a.jpg&full=1"
    code, pages = run_cli(capsys, "pages", "options", "10", "full=")
    assert pages[3]["entry"] == "neos_photo?src=D:/a.jpg"
    assert library.load(home / "pages.json")[3] == "neos_photo?src=D:/a.jpg"


def test_cli_errors_are_json_with_exit_codes(home: Path, capsys: pytest.CaptureFixture) -> None:
    code, err = run_cli(capsys, "pages", "set", "nope")
    assert code == ctl.EXIT_USAGE and "unknown widget" in err["error"]
    code, err = run_cli(capsys, "pages", "remove", "20")
    assert code == ctl.EXIT_USAGE and "Page 7" in err["error"]
    code, err = run_cli(capsys, "start")
    assert code == ctl.EXIT_NO_SERVICE and "neos75d" in err["error"]
    code, err = run_cli(capsys, "knob", "next")
    assert code == ctl.EXIT_NO_SERVICE


def test_cli_through_the_service(service, capsys: pytest.CaptureFixture) -> None:  # noqa: ANN001
    _, api = service
    code, status = run_cli(capsys, "status")
    assert code == 0 and status["service"]["fake"] is True and status["runner"]["state"] == "stopped"
    code, widgets = run_cli(capsys, "widgets", "--group", "neos")
    assert code == 0 and {w["group"] for w in widgets} == {"neos"} and len(widgets) >= 9
    code, pages = run_cli(capsys, "pages", "set", "neos_cassette", "neos_clock")
    assert [p["entry"] for p in api.get("/api/pages")] == ["neos_cassette", "neos_clock"]
    code, settings = run_cli(capsys, "settings", "interval=0.5", "run_on_start=false")
    assert settings["interval"] == 0.5 and settings["run_on_start"] is False
    code, err = run_cli(capsys, "knob", "next")
    assert code == ctl.EXIT_ERROR and "start the runner" in err["error"]
    code, text = run_cli(capsys, "--text", "status")
    assert code == 0 and "Page 7" in text and "neos_cassette" in text


def test_cli_new_page_from_the_template(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    folder = tmp_path / "custom"
    code, made = run_cli(capsys, "new", "my_cpu", "--title", "我的 CPU", "--folder", str(folder))
    assert code == 0 and Path(made["path"]).is_file()
    info = catalog.describe("my_cpu", Path(made["path"]))
    assert info["adaptive"] and "data-fps" not in Path(made["path"]).read_text(encoding="utf-8")
    assert info["title"] == "我的 CPU" and info["options"][0]["key"] == "label"
    code, err = run_cli(capsys, "new", "my_cpu", "--folder", str(folder))
    assert code == ctl.EXIT_USAGE and "exists" in err["error"]
    code, err = run_cli(capsys, "new", "neos_clock", "--folder", str(folder))
    assert code == ctl.EXIT_USAGE and "already exists" in err["error"]
    code, err = run_cli(capsys, "new", "9bad name")
    assert code == ctl.EXIT_USAGE


@browser
def test_cli_check_reports_a_good_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                       capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(check_module, "SETTLE_S", 0.01)
    code, report = run_cli(capsys, "check", "neos_clock", "-o", str(tmp_path / "clock.png"))
    assert code == 0 and report["ok"] and report["has_update"] and (tmp_path / "clock.png").stat().st_size > 1000


@browser
def test_check_reports_declared_and_effective_fps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_module, "SETTLE_S", 0.01)
    page = tmp_path / "speed.html"
    page.write_text('<body data-fps="12" data-max-fps="60"></body>', encoding="utf-8")
    report = check_module.check(str(page))
    assert report["body"]["fps"] == "12" and report["body"]["max_fps"] == "60"
    assert report["meta"]["fps"] == 12 and report["meta"]["max_fps"] == 60


@browser
def test_cli_check_reports_script_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                         capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(check_module, "SETTLE_S", 0.01)
    bad = tmp_path / "bad.html"
    bad.write_text("<html><body><script>window.neos75Update = d => { throw new Error('boom') }</script></body></html>",
                   encoding="utf-8")
    code, report = run_cli(capsys, "check", str(bad))
    assert code == ctl.EXIT_ERROR and not report["ok"] and any("boom" in p for p in report["problems"])


def test_knob_from_the_pc_on_the_keyboard(home: Path) -> None:
    """Without --fake the knob turns through Screen.inject_knob when the firmware can (HELLO test_knob)."""
    from types import SimpleNamespace
    engine = Engine(Settings(run_on_start=False), fake=False, config=home / "pages.json", log_stdout=False)
    try:
        with pytest.raises(RuntimeError):
            engine.turn_knob(1)                       # no screen yet
        steps: list[int] = []
        screen = SimpleNamespace(capabilities=SimpleNamespace(test_knob=True), inject_knob=steps.append)
        engine._screen = screen
        engine.turn_knob(1); engine.turn_knob(-1)
        assert steps == [1, -1]
        with pytest.raises(PermissionError):
            engine.turn_knob(0)                       # a press is fake-device only
        with pytest.raises(ValueError):
            engine.turn_knob(2)
        screen.capabilities.test_knob = False
        with pytest.raises(PermissionError):
            engine.turn_knob(1)                       # older firmware
        assert steps == [1, -1]
    finally:
        engine._screen = None
        engine.close()


def test_previews_serve_the_cache_and_refresh_stale_ones_in_the_background(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """A cached preview is returned at once; an old one too, and it is rendered again behind the scenes."""
    import io as _io
    import os as _os
    import time as _time

    from PIL import Image as _Image

    from neos75screen.service import preview as pv

    renders: list[tuple[str, int]] = []

    def fake_work(self) -> None:  # noqa: ANN001 - stands in for the browser worker
        while True:
            priority, _, item = self._queue.get()
            if item is None:
                return
            widget, label, data, future = item
            if future.set_running_or_notify_cancel():
                renders.append((widget.name, priority))
                out = _io.BytesIO(); _Image.new("RGB", (480, 360), (len(renders), 0, 0)).save(out, "PNG")
                future.set_result(out.getvalue())

    monkeypatch.setattr(pv.Previewer, "_work", fake_work)
    p = pv.Previewer(tmp_path)
    try:
        first = p.render("neos_clock")
        assert renders == [("neos_clock", pv.WAIT)]
        wait_for(lambda: list(tmp_path.glob("*.png")), timeout=5)
        assert p.render("neos_clock") == first and len(renders) == 1          # cached: no render
        cached = next(tmp_path.glob("*.png"))
        old = _time.time() - pv.REFRESH_S - 10
        _os.utime(cached, (old, old))
        assert p.render("neos_clock") == first                                 # stale: served at once...
        wait_for(lambda: cached.stat().st_mtime > old + 5, timeout=5)          # ...and refreshed behind
        assert renders[-1] == ("neos_clock", pv.REFRESH) and cached.read_bytes() != first
        assert p.warm([("neos_clock", "Page 7"), ("neos_system", "Page 8"), ("no_such_page", "x")]) == 1
        wait_for(lambda: renders[-1] == ("neos_system", pv.WARM), timeout=5)
    finally:
        p.close()


def test_knob_settings_api(service, home: Path) -> None:  # noqa: ANN001
    svc, api = service
    data = api.get("/api/knobs")
    assert data["config"]["screen"]["cw"] == {"action": "default"} and data["config"]["enabled"] is True
    assert {"keys", "run", "page_next"} <= {a["id"] for a in data["catalog"]["actions"]}
    assert data["status"]["hook"] is False and data["status"]["takeover"] is False
    saved = api.put("/api/knobs", {"config": {"screen": {"cw": "page_prev", "ccw": "page_next"}}})
    assert saved["config"]["screen"]["cw"] == {"action": "page_prev"}
    assert json.loads((home / "knobs.json").read_text(encoding="utf-8"))["screen"]["ccw"] == {"action": "page_next"}
    with pytest.raises(ApiFailure) as err:
        api.put("/api/knobs", {"config": {"volume": {"cw": {"action": "keys", "keys": "ctrl+nope"}}}})
    assert err.value.status == 400
    assert svc.engine.knobs.config["screen"]["cw"] == {"action": "page_prev"}   # the bad one changed nothing


def test_screen_knob_turns_mapped_on_the_fake_screen(home: Path, monkeypatch) -> None:
    """Without the runner: the engine's knob mapper takes the fake screen's knob over and pages backwards."""
    from neos75screen import knobmap
    from neos75screen.screen import Screen
    from neos75screen.transport import MockTransport

    monkeypatch.setattr(knobmap, "PC_INPUT_SUPPORTED", True)  # simulate a host that supports takeover
    engine = Engine(Settings(run_on_start=False), fake=True, config=home / "pages.json", log_stdout=False)
    try:
        engine.set_knob_settings({"screen": {"cw": "page_prev", "ccw": "page_next"}})
        fake_module = engine._fake_module or __import__("neos75screen.service.engine", fromlist=["x"])._load_fake_module()
        fake = fake_module.FakeScreen(profile="v2-knob", host_pages=True, knob_takeover=True)
        transport = MockTransport(fake)
        fake.attach(transport)
        screen = Screen.open(transport)
        screen.on_knob(engine._on_knob)
        screen.enter()
        screen.set_pages(3)
        engine._screen, engine._fake_device = screen, fake
        engine.knobs.screen_session()
        wait_for(lambda: fake.takeover, timeout=5)
        fake.knob(-1)                                    # counter-clockwise: mapped to "next page"
        wait_for(lambda: fake.host_page == 1, timeout=5)
        fake.knob(+1)
        wait_for(lambda: fake.host_page == 0, timeout=5)
        engine.set_knob_settings(knobmap.default_config())
        wait_for(lambda: not fake.takeover, timeout=5)
        fake.knob(+1)                                    # stock paging again
        wait_for(lambda: fake.host_page == 1, timeout=5)
        screen.close()
        fake.stop()
    finally:
        engine._screen = engine._fake_device = None
        engine.close()


def test_thumbnail_passthrough_lru_and_preview_etag(home: Path, monkeypatch) -> None:  # noqa: ANN001
    import io as _io
    from PIL import Image as _Image
    from neos75screen.service import preview as pv

    buf = _io.BytesIO()
    _Image.new("RGB", (480, 360), (20, 40, 60)).save(buf, "PNG")
    png = buf.getvalue()
    # Full-width request returns the exact bytes without decoding
    assert pv.thumbnail(png, 480) is png
    small1 = pv.thumbnail(png, 240)
    small2 = pv.thumbnail(png, 240)
    assert small1 is small2 and _Image.open(_io.BytesIO(small1)).size == (240, 180)

    def fake_work(self) -> None:  # noqa: ANN001
        while True:
            _, _, item = self._queue.get()
            if item is None:
                return
            _, _, _, future = item
            if future.set_running_or_notify_cancel():
                future.set_result(png)

    monkeypatch.setattr(pv.Previewer, "_work", fake_work)
    previewer = pv.Previewer(home / "previews", log=lambda *_: None)
    engine = Engine(Settings(run_on_start=False), fake=True, config=home / "pages.json", previewer=previewer,
                    log_stdout=False)
    svc = Service(engine, port=0, discovery=home / "service.json", poll_interval=0.01)
    thread = svc.start_background()
    try:
        req1 = urllib.request.Request(f"http://127.0.0.1:{svc.port}/api/preview?entry=neos_clock&width=240",
                                      headers={"X-Neos75-Token": svc.token})
        with urllib.request.urlopen(req1, timeout=5) as resp:
            etag = resp.headers.get("ETag")
            assert resp.status == 200 and etag
        req2 = urllib.request.Request(f"http://127.0.0.1:{svc.port}/api/preview?entry=neos_clock&width=240",
                                      headers={"X-Neos75-Token": svc.token, "If-None-Match": etag})
        assert _raw(svc.port, "/api/preview?entry=neos_clock&width=240",
                    {"X-Neos75-Token": svc.token, "If-None-Match": etag}) == 304
    finally:
        svc.shutdown()
        thread.join(10)


def test_catalog_describe_cache_invalidates_on_edit(tmp_path: Path) -> None:
    page = tmp_path / "cached_widget.html"
    page.write_text('<!doctype html><html><head><meta name="neos75:title" content="V1"></head><body></body></html>',
                    encoding="utf-8")
    assert catalog.describe("cached_widget", page, [tmp_path])["title"] == "V1"
    assert catalog.describe("cached_widget", page, [tmp_path])["title"] == "V1"
    page.write_text('<!doctype html><html><head><meta name="neos75:title" content="Updated Title"></head><body></body></html>',
                    encoding="utf-8")
    assert catalog.describe("cached_widget", page, [tmp_path])["title"] == "Updated Title"


def test_keycodes_parse_supports_hex_names_combos_and_specials() -> None:
    from neos75screen import keycodes
    assert keycodes.parse("0x0004") == 0x0004
    assert keycodes.parse("4") == 4
    assert keycodes.parse("A") == 0x0004
    assert keycodes.parse("esc") == 0x0029
    assert keycodes.parse("Mute") == 0x00A8
    assert keycodes.parse("LCD+") == keycodes.QK_KB + 15
    assert keycodes.parse("NO") == 0x0000
    assert keycodes.parse("TRNS") == 0x0001
    assert keycodes.parse("M1") == keycodes.QK_MACRO
    assert keycodes.parse("MACRO1") == keycodes.QK_MACRO
    assert keycodes.parse("M16") == keycodes.QK_MACRO + 15
    assert keycodes.parse("Mouse1") == 0x00D1
    assert keycodes.parse("TD1") == keycodes.QK_TAP_DANCE
    assert keycodes.parse("MO(1)") == keycodes.QK_MOMENTARY + 1
    assert keycodes.parse("Ctrl+C") == (0x0100 | 0x06)
    assert keycodes.parse("Ctrl+Shift+T") == (0x0300 | 0x17)
    with pytest.raises(ValueError):
        keycodes.parse("no_such_key_xyz")


def test_cli_custom_pages_lifecycle_and_layouts(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                capsys: pytest.CaptureFixture) -> None:
    custom_dir = tmp_path / "custom_dir"
    extra_dir = tmp_path / "extra_dir"
    extra_dir.mkdir()
    monkeypatch.setattr(library, "CUSTOM_DIR", custom_dir)
    monkeypatch.setattr(library, "LIBRARY_DIRS", [library.ROOT / "design" / "neos",
                                                  library.ROOT / "design" / "widgets", custom_dir])

    code, info = run_cli(capsys, "custom", "dir")
    assert code == 0 and info["custom_dir"] == str(custom_dir)

    code, made_full = run_cli(capsys, "new", "my_full", "--title", "全底图", "--layout", "full", "--fps", "5", "--audio")
    assert code == 0 and made_full["layout"] == "full" and Path(made_full["path"]).is_file()
    html_full = Path(made_full["path"]).read_text(encoding="utf-8")
    assert 'data-fps="5"' in html_full and "data-audio" in html_full and "page1_bg.jpg" in html_full

    code, made_blank = run_cli(capsys, "custom", "new", "my_blank", "--title", "画布", "--layout", "blank")
    assert code == 0 and 'data-pill="off"' in Path(made_blank["path"]).read_text(encoding="utf-8")

    code, listed = run_cli(capsys, "custom", "list")
    assert code == 0 and {p["name"] for p in listed["pages"]} == {"my_full", "my_blank"}

    code, _ = run_cli(capsys, "pages", "set", "neos_clock", "my_full")
    assert code == 0
    code, replaced = run_cli(capsys, "pages", "replace", "7", "neos_system")
    assert code == 0 and [p["entry"] for p in replaced] == ["neos_system", "my_full"]

    # Deleting a page still in the cycle refuses without --force, succeeds with --force
    code, err = run_cli(capsys, "custom", "delete", "my_full")
    assert code == ctl.EXIT_USAGE and "--force" in err["error"]
    code, deleted = run_cli(capsys, "custom", "delete", "my_full", "--force")
    assert code == 0 and deleted["removed_from_cycle"] == 1 and not Path(made_full["path"]).exists()
    assert library.load(home / "pages.json") == ["neos_system"]

    # Extra dirs management
    code, added = run_cli(capsys, "custom", "dirs", "add", str(extra_dir))
    assert code == 0 and str(extra_dir.resolve()) in added["extra_dirs"]
    code, removed = run_cli(capsys, "custom", "dirs", "remove", str(extra_dir))
    assert code == 0 and removed["extra_dirs"] == []

    # Offline status exposes paths
    code, status = run_cli(capsys, "status")
    assert code == 0 and status["paths"]["custom_dir"] == str(custom_dir)


def test_cli_kb_full_via_and_vial_coverage(service, capsys: pytest.CaptureFixture) -> None:  # noqa: ANN001
    code, status = run_cli(capsys, "status")
    assert code == 0 and "paths" in status and "custom_dir" in status["paths"]

    code, kb = run_cli(capsys, "kb", "status")
    assert code == 0 and kb["simulated"] is True and kb["layers"] >= 2

    code, cat = run_cli(capsys, "kb", "catalog", "--section", "effects", "--search", "呼吸")
    assert code == 0 and any(e["id"] == 6 for e in cat["effects"])

    code, bat = run_cli(capsys, "kb", "battery")
    assert code == 0 and "battery" in bat

    code, key = run_cli(capsys, "kb", "key", "0", "3", "1", "B")
    assert code == 0 and key["code"] == 0x0005

    code, bad = run_cli(capsys, "kb", "key", "0", "3", "1", "0x7C00")
    assert code == ctl.EXIT_ERROR and "error" in bad

    code, kn = run_cli(capsys, "kb", "knob", "0", "volume", "cw", "Vol+")
    assert code == 0 and kn["code"] == 0x00A9

    code, light = run_cli(capsys, "kb", "lighting", "brightness=180", "effect=纯色", "speed=100")
    assert code == 0 and light["brightness"] == 180 and light["effect"] == 2
    code, light_read = run_cli(capsys, "kb", "lighting")
    assert code == 0 and light_read["brightness"] == 180

    code, sys_set = run_cli(capsys, "kb", "system", "sleep", "15")
    assert code == 0 and sys_set["item"] == 7 and sys_set["value"] == 15
    code, sys_list = run_cli(capsys, "kb", "system")
    assert code == 0 and any(i["item"] == 7 and i["value"] == 15 for i in sys_list)

    code, mac = run_cli(capsys, "kb", "macros", "set", "0", '[{"type":"text","text":"hi"},{"type":"tap","code":40}]')
    assert code == 0 and mac["macros"][0][0] == {"type": "text", "text": "hi"}
    code, mac_show = run_cli(capsys, "kb", "macros", "show")
    assert code == 0 and mac_show["macros"][0][0]["text"] == "hi"
    code, mac_clr = run_cli(capsys, "kb", "macros", "clear", "0")
    assert code == 0 and mac_clr["macros"][0] == []

    code, td = run_cli(capsys, "kb", "tapdance", "set", "0", "tap=Esc", "hold=LCtrl", "term=220")
    assert code == 0 and td["tap"] == 0x0029 and td["hold"] == 0x00E0 and td["term"] == 220
    code, td_show = run_cli(capsys, "kb", "tapdance", "show")
    assert code == 0 and td_show["tap_dances"][0]["term"] == 220
    code, td_clr = run_cli(capsys, "kb", "tapdance", "clear", "0")
    assert code == 0 and td_clr["tap"] == 0

    code, lbl = run_cli(capsys, "kb", "label", "macros", "0", "问候")
    assert code == 0 and lbl["macros"]["0"] == "问候"
    code, lbl_clr = run_cli(capsys, "kb", "label", "macros", "0")
    assert code == 0 and "0" not in lbl_clr["macros"]

    code, restored = run_cli(capsys, "kb", "restore")
    assert code == 0 and restored["changed"] >= 1


@browser
def test_cli_check_detects_broken_image_and_bad_options_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(check_module, "SETTLE_S", 0.01)
    bad = tmp_path / "broken_img.html"
    bad.write_text(
        '<!doctype html><html><head><meta name="neos75:options" content="not-json"></head>'
        '<body><img src="./does_not_exist_12345.png"><script>window.neos75Update = () => {};</script></body></html>',
        encoding="utf-8",
    )
    code, report = run_cli(capsys, "check", str(bad), "--data", '{"cpu":99}')
    assert code == ctl.EXIT_ERROR and not report["ok"]
    assert any("neos75:options" in p for p in report["problems"])
    assert any("does_not_exist_12345.png" in p for p in report["problems"])


def test_runner_hot_reloads_edited_html_file(tmp_path: Path) -> None:
    from neos75screen.live.runner import WidgetRunner
    page_file = tmp_path / "hot.html"
    page_file.write_text('<body data-fps="2">v1</body>', encoding="utf-8")
    widget = library.Widget(page_file.resolve())
    runner = WidgetRunner([widget], out_dir=tmp_path / "out", log=lambda *_: None)

    reloads: list[str] = []

    class FakeTab:
        def evaluate(self, expr: str, arg=None):  # noqa: ANN001, ANN201
            if "dataset.fps" in expr:
                return 10.0 if len(reloads) else 2.0
            if "'audio'" in expr:
                return bool(reloads)
            if "dataset.quality" in expr:
                return 0
            return None

    tab = FakeTab()
    runner._open = lambda p, w: reloads.append(w.stem)  # type: ignore[method-assign]
    runner._file_stamps[widget] = runner._file_stamp(page_file)
    runner._file_check_at -= 5.0
    assert runner._reload_edited_tabs({widget: tab}) is False

    page_file.write_text('<body data-fps="10" data-audio>v2 updated content</body>', encoding="utf-8")
    runner._file_check_at -= 5.0
    assert runner._reload_edited_tabs({widget: tab}) is True
    assert reloads == ["hot"] and runner._fps[widget] == 10.0 and widget in runner._audio


def test_cli_follows_running_service_custom_dir_when_env_unset(home: Path, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture) -> None:
    service_custom = tmp_path / "appdata_custom"
    service_custom.mkdir()
    monkeypatch.delenv("NEOS75_CUSTOM", raising=False)

    class FakeClient:
        def get(self, path: str):
            if path == "/api/status":
                return {"paths": {"custom_dir": str(service_custom)}}
            if path == "/api/settings":
                return {"run_on_start": True, "interval": 1.0, "quality": 88, "extra_dirs": []}
            if path == "/api/widgets":
                return []
            if path == "/api/pages":
                return []
            raise AssertionError(path)

    monkeypatch.setattr(ctl, "_client", lambda required=True: FakeClient())
    code, info = run_cli(capsys, "custom", "dir")
    assert code == 0 and info["custom_dir"] == str(service_custom)

    code, created = run_cli(capsys, "new", "from_service_dir", "--title", "服务目录页")
    assert code == 0 and Path(created["path"]) == service_custom / "from_service_dir.html"
    assert (service_custom / "from_service_dir.html").is_file()

    code, deleted = run_cli(capsys, "custom", "delete", "from_service_dir")
    assert code == 0 and Path(deleted["deleted"]) == (service_custom / "from_service_dir.html").resolve()
    assert not (service_custom / "from_service_dir.html").exists()


def test_stock_firmware_reports_connected_with_stock_error_code(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stock firmware is a connected healthy USB screen needing the patch — never `device.state == 'error'`."""
    from types import SimpleNamespace
    from neos75screen.service import engine as engine_module

    monkeypatch.setattr(engine_module, "RETRY_S", 0.03)
    engine = Engine(Settings(run_on_start=False), fake=False, config=home / "pages.json", log_stdout=False)
    opens = 0

    def open_stock():
        nonlocal opens
        opens += 1
        return SimpleNamespace(realtime=False, close=lambda: None)

    monkeypatch.setattr(
        engine,
        "_describe_device",
        lambda _screen: {
            "fake": False,
            "realtime": False,
            "model": "ZG06_2.31_V2.0",
            "build": "V1.0.3 Sep  6 2026 23:18:16",
            "capabilities": {"proto_version": 0, "patch_version": 0},
        },
    )
    engine._open_screen = open_stock
    try:
        engine.start()
        wait_for(lambda: opens >= 3 and engine.runner_error_code == "STOCK_FIRMWARE", timeout=5)
        st = engine.status()
        assert st["device"]["state"] == "connected"
        assert st["device"]["error"] is None
        assert st["device"]["model"] == "ZG06_2.31_V2.0"
        assert st["device"]["realtime"] is False
        assert st["runner"]["state"] == "waiting"
        assert st["runner"]["error_code"] == "STOCK_FIRMWARE"
        # Repeated retry ticks should not spam the log buffer.
        stock_logs = [e["message"] for e in engine.log_lines if "stock firmware detected" in e["message"]]
        assert len(stock_logs) == 1
    finally:
        engine.close()


def test_runner_error_classification_separates_browser_and_screen_faults(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PC-side browser errors keep device_state='connected'; screen HID timeouts mark device_state='error'."""
    from types import SimpleNamespace
    from neos75screen.errors import Timeout
    from neos75screen.service import engine as engine_module

    monkeypatch.setattr(engine_module, "RETRY_S", 0.03)
    engine = Engine(Settings(run_on_start=False), fake=False, config=home / "pages.json", log_stdout=False)
    fault: list[Exception] = [cdp.CDPError("no browser to render pages: install Google Chrome (or Microsoft Edge)")]

    def open_patched():
        return SimpleNamespace(
            realtime=True,
            close=lambda: None,
            on_page=lambda cb: None,
            on_visibility=lambda cb: None,
            on_knob=lambda cb: None,
            capabilities=SimpleNamespace(knob=False),
        )

    def fail_run(runner, seconds):  # noqa: ANN001
        raise fault[0]

    monkeypatch.setattr(engine, "_describe_device", lambda _s: {"fake": False, "realtime": True, "model": "ZG06_2.31_V2.0"})
    monkeypatch.setattr(engine_module.ServiceRunner, "run", fail_run)
    monkeypatch.setattr(engine.knobs, "screen_session", lambda: None)
    engine._open_screen = open_patched
    try:
        engine.start()
        wait_for(lambda: engine.runner_error_code == "BROWSER_MISSING", timeout=5)
        assert engine.device_state == "connected"
        assert engine.device_error is None

        fault[0] = Timeout("no reply to 3B 06")
        wait_for(
            lambda: (
                engine.runner_error_code == "SCREEN_TIMEOUT"
                and engine.device_state == "error"
                and engine.device_error_code == "SCREEN_TIMEOUT"
            ),
            timeout=5,
        )
    finally:
        engine.close()


def test_cli_status_labels_model_and_stock_firmware_clearly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    class FakeClient:
        def get(self, path: str):
            assert path == "/api/status"
            return {
                "service": {"pid": 123, "port": 47575, "fake": False},
                "device": {"state": "connected", "error": None, "realtime": False, "model": "ZG06_2.31_V2.0"},
                "keyboard": {"reported": False},
                "runner": {
                    "state": "waiting",
                    "error": "当前为原厂固件，尚未解锁实时显示",
                    "error_code": "STOCK_FIRMWARE",
                    "fps": 0.0,
                    "frames": 0,
                    "visible": None,
                },
                "pages": [{"label": "Page 7", "entry": "neos_clock", "title": "时钟"}],
            }

    monkeypatch.setattr(ctl, "_client", lambda required=True: FakeClient())
    rc = ctl.main(["status"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "已连接（原厂固件）" in out
    assert "型号 ZG06_2.31_V2.0" in out
    assert "出错  ZG06" not in out


def test_api_permissions_refresh_retries_knobs_and_audio(service, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    svc, client = service
    knob_calls: list[bool] = []
    monkeypatch.setattr(svc.engine.knobs, "refresh_permissions", lambda: knob_calls.append(True))

    with pytest.raises(ApiFailure) as exc:
        client.post("/api/permissions/refresh", {"pane": "invalid_pane"})
    assert exc.value.status == 400

    res = client.post("/api/permissions/refresh", {"pane": "input_monitoring"})
    assert res["ok"] is True
    assert res["retried"] == ["knobs"]
    assert len(knob_calls) == 1

    # Audio capture retries only when a runner's spectrum stopped on permission_denied.
    class FakeSpectrum:
        def __init__(self, state: str) -> None:
            self.status = {"backend": "core_audio_tap", "state": state, "error": None, "signal_active": False}

    runner = runner_module.WidgetRunner.__new__(runner_module.WidgetRunner)
    runner._retry_audio = threading.Event()
    runner._wake = threading.Event()
    runner.media = None
    runner.spectrum = FakeSpectrum("running")
    monkeypatch.setattr(svc.engine, "_runner", runner)
    try:
        res_running = client.post("/api/permissions/refresh", {"pane": "audio_capture"})
        assert res_running["retried"] == []
        assert not runner._retry_audio.is_set()

        runner.spectrum = FakeSpectrum("permission_denied")
        res_denied = client.post("/api/permissions/refresh", {"pane": "audio_capture"})
        assert res_denied["retried"] == ["audio"]
        assert runner._retry_audio.is_set()
        assert runner._wake.is_set()
    finally:
        svc.engine._runner = None

"""Live widget runner: renders HTML widgets in the desktop or standalone browser (live/render.py) and pushes frames to the screen.

Each widget is a 480x360 page that exposes `window.neos75Update(data)` (see design/widgets/data.js). Every
`interval` seconds the runner feeds it fresh data (clock, system, now playing, keyboard status, its page
label), takes a JPEG screenshot and sends it if it changed. All widgets stay loaded in their own browser tabs,
so a switch is immediate.

With firmware that has host pages (`capabilities.host_pages`) every widget is its own page in the screen
knob's cycle, turned to like a stock page (the first is "Page 7"); otherwise the widgets share the slot and a
press switches. With `config` (see `library`) the selection is re-read while running: pages can be added,
removed or reordered at any time, and the runner re-registers the page count with the firmware; no flashing.
While the knob has moved the screen to a stock page (slot hidden) nothing is sent; when the slot is shown
again the current frame is sent. When the screen goes away (unplugged, the keyboard reconnected) `run` raises
DeviceLost within a render period; open the screen again for a new runner.

Rendering and sending overlap: the main thread renders (headless Chrome) at each page's own rate and hands the
newest frame to a sender thread, which brings the screen to it (changed tiles as region frames, a full frame
when needed). If the sender is still busy the waiting frame is replaced, so the screen always gets the newest
picture and never a backlog. Page cache uploads wait until no frame is waiting.

A page that has not changed for IDLE_AFTER_S (a paused tape, silent meters) is rendered at most IDLE_FPS times a
second instead of its own rate; the first change, a knob turn or a page switch brings the full rate back. Its
data still arrives with every render, so a change shows within 1 / IDLE_FPS s. While the screen shows a stock
page (our slot hidden) the shown page is not rendered at all, only the page cache is kept fresh; becoming
visible renders at once. The audio spectrum (loopback capture + FFT, ~6 % of a core) runs only while a page
that declares `<body data-audio>` is shown.

`out_dir` instead of a screen writes the frames to files (offline check, no device).
"""
from __future__ import annotations

import contextlib
import io
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from pathlib import Path

from urllib.parse import parse_qsl

from PIL import Image, ImageChops

from .. import constants as c
from ..errors import DeviceLost, FrameRejected, Neos75Error
from ..imaging import encode_jpeg
from . import cdp, library, media_source, render
from .regions import dirty_regions
from .providers import ExternalMedia, MediaProvider, SpectrumProvider, SystemProvider

KEYBOARD_INTERVAL = 5.0
CONFIG_CHECK_S = 1.0
CACHE_REFRESH_S = 15.0     # page cache: re-upload a page's picture after this long
CACHE_SPACING_S = 1.0      # at most one cache upload per second (~10 KB, ~0.2 s of link time)
CACHE_QUALITY = 80         # shown only until the live frame arrives; fitted to the device's slot size
STATS_S = 30.0             # log frame/region/byte rates this often
IDLE_AFTER_S = 2.0         # a page unchanged this long ...
IDLE_FPS = 4.0             # ... is rendered at most this often (measured 2026-11-10: a paused tape at 12 fps cost
                           # ~0.28 of a core in Chrome + Python for frames that were never sent)


def _capture(page: cdp.Page | render.ElectronBridgePage) -> tuple[bytes, Image.Image | None]:
    """Return a cache key and any decoded pixels. Identical CDP PNGs need no decoding."""
    if hasattr(page, "screenshot_image"):
        image = render.screenshot_image(page)
        return image.tobytes(), image
    return page.screenshot(), None


class _Sender(threading.Thread):
    """Brings the screen to the newest posted frame; uploads page cache pictures when no frame waits."""

    def __init__(self, runner: WidgetRunner) -> None:
        super().__init__(name="neos75-sender", daemon=True)
        self.runner = runner
        self.cv = threading.Condition()
        self.frame: Image.Image | None = None
        self.force = False
        self.page: int | None = None                         # the host page the waiting frame shows
        self.jobs: OrderedDict[int, tuple[bytes, int | None, int | None]] = OrderedDict()  # page -> (JPEG, epoch, gen)
        self.stopping = False
        self.shown: Image.Image | None = None
        self.failures = 0

    def post(self, frame: Image.Image, force: bool, page: int | None = None) -> None:
        with self.cv:
            self.frame = frame            # replaces a frame that was not sent yet: newest wins
            self.force = self.force or force
            self.page = page
            self.cv.notify()

    def cache(self, page: int, jpeg: bytes, gen: int | None = None, epoch: int | None = None) -> None:
        with self.cv:
            self.jobs.pop(page, None)
            self.jobs[page] = (jpeg, epoch, gen)
            self.cv.notify()

    def clear_cache_jobs(self) -> None:
        with self.cv:
            self.jobs.clear()

    def stop(self) -> None:
        with self.cv:
            self.stopping = True
            self.cv.notify()
        self.join(timeout=5)

    def run(self) -> None:
        r = self.runner
        while True:
            with self.cv:
                while not (self.stopping or self.frame is not None or self.jobs):
                    self.cv.wait()
                if self.stopping:
                    return
                frame, force, page, job = self.frame, self.force, self.page, None
                self.frame, self.force = None, False
                if frame is None:
                    job = self.jobs.popitem(last=False)
            try:
                if frame is not None:
                    if not r._still_on(page):
                        self.shown = None   # the knob moved on: this picture is of the page it left
                        continue
                    r._sending_page = page   # _show checks it between region frames (subclasses keep _show(frame, shown))
                    if getattr(r, "screen", None) is not None:
                        r.screen.frame_page = page   # page-tag firmware drops it if the knob has left the page
                    shown = r._show(frame, None if force else self.shown)
                    if not r._still_on(page):
                        # Sent in the few ms between the knob step and its page event reaching us: the
                        # device may show this picture of the previous page until the next full frame.
                        r.late_frames += 1
                        r.log(f"a frame of {library.page_label(page)} reached the screen after the knob moved")
                        shown = False
                    self.shown = frame if shown else None
                else:
                    cache_page, (cache_jpeg, cache_epoch, cache_gen) = job
                    lock = getattr(r, "_cache_op_lock", None)
                    with (lock if lock is not None else contextlib.nullcontext()):
                        if cache_epoch is not None and getattr(r, "_cache_epoch", cache_epoch) != cache_epoch:
                            continue
                        try:
                            r._upload_cache(cache_page, cache_jpeg)
                        except DeviceLost:
                            raise
                        except (Neos75Error, ValueError, OSError) as exc:
                            # A failed background cache upload leaves the shown canvas intact and keeps
                            # the page in cooldown so a persistently failing page cannot starve others.
                            epoch_ok = cache_epoch is None or getattr(r, "_cache_epoch", cache_epoch) == cache_epoch
                            gens = getattr(r, "_cache_gen", None)
                            gen_ok = cache_gen is None or gens is None or gens.get(cache_page) == cache_gen
                            if epoch_ok and gen_ok and hasattr(r, "_cache_jpeg"):
                                r._cache_jpeg.pop(cache_page, None)
                            r.log(f"page cache {library.page_label(cache_page)}: {exc}")
                            continue
                self.failures = 0
            except DeviceLost:
                r._wake.set()   # the render loop sees `screen.lost` and ends the run
                return
            except (Neos75Error, ValueError, OSError) as exc:
                # A rejected, oversized, or timed-out frame: show the next one in full. Keep going; back off if it repeats.
                self.failures += 1
                self.shown = None
                r.log(f"send failed ({self.failures}): {exc}")
                time.sleep(min(2.0, 0.1 * self.failures))


class WidgetRunner:
    def __init__(self, pages: Sequence[library.Widget | Path] = (), screen=None, out_dir: Path | None = None,  # noqa: ANN001
                 interval: float = 1.0, quality: int = 88, log=print,  # noqa: ANN001
                 config: Path | None = None, external_media: ExternalMedia | None = None) -> None:
        if (screen is None) == (out_dir is None):
            raise ValueError("give either a screen or an out_dir")
        self.external_media = external_media
        self.media: MediaProvider | None = None
        self.spectrum: SpectrumProvider | None = None
        self.config = config
        if config is not None and not pages:
            pages = library.resolve(library.load(config))
        if not pages:
            raise ValueError("no pages")
        self.pages = [p if isinstance(p, library.Widget) else library.Widget(Path(p).resolve()) for p in pages]
        self.screen, self.out_dir = screen, out_dir
        if screen is not None:
            # hardware 2026-11-08: region frames 23 -> 38 fps (0.7 KB), spectrum 11 -> 17 fps with window 2
            screen.ack_window = 2
        self.interval, self.quality, self.log = interval, quality, log
        self.index = 0
        self._wake = threading.Event()          # a knob/page/visibility event: do not wait out the interval
        self._force = threading.Event()
        self._retry_audio = threading.Event()   # restart spectrum capture after permission_denied
        self._hidden = False                          # the screen shows a stock page, not our slot
        self._audio: set[library.Widget] = set()      # pages that read the spectrum (`<body data-audio>`)
        self._last_frame: Image.Image | None = None   # the last render of the shown page and when it changed
        self._last_capture: bytes | None = None        # PNG or RGB equality skips the pixel diff
        self._changed_at = 0.0
        self._step = 0                          # press mode: widgets to advance
        self._target: int | None = None         # page mode: the page the knob moved to
        self.frames = 0
        self.keyboard_interval = KEYBOARD_INTERVAL
        self._keyboard: dict = {}
        self._keyboard_at = float("-inf")
        self._fps: dict[library.Widget, float] = {}   # a page's own rate (`<body data-fps>`)
        self._quality: dict[library.Widget, int] = {} # a page's own JPEG quality (`<body data-quality>`)
        self._live_options: set[library.Widget] = set()  # pages declaring `<body data-live-options>`
        self._tab_artwork_id: dict[object, str] = {}     # last artwork_id delivered to each live browser tab
        self.regions = 0                               # region frames sent
        self.bytes = 0                                 # JPEG bytes sent
        self.late_frames = 0                           # frames that crossed a knob step (see _Sender)
        self._sending_page: int | None = None          # the host page of the frame being sent
        self._sender: _Sender | None = None
        self._cached: dict[int, float] = {}            # page cache: page index -> last attempt/upload time
        self._cache_jpeg: dict[int, tuple[bytes, bytes]] = {}  # page index -> (capture_key, encoded_jpeg)
        self._cache_gen: dict[int, int] = {}           # page index -> monotonic upload generation within epoch
        self._cache_epoch = 0                          # monotonic across _register(); never reset
        self._cache_op_lock = threading.Lock()         # serializes _register() with in-flight UC uploads
        self._cache_at = float("-inf")
        self._warm = True                              # upload every page's picture on the next pass
        self._config_stamp = self._stamp()
        self._config_at = time.monotonic()
        self._file_stamps: dict[library.Widget, tuple[int, int] | None] = {}
        self._file_check_at = time.monotonic()
        self._media_encode_cache: OrderedDict[tuple, tuple[list[tuple[int, int, int, int]] | None, list[bytes]]] = OrderedDict()
        self._media_encode_bytes = 0
        self._media_encode_lock = threading.Lock()

    def _keyboard_status(self) -> dict:
        """kb_battery (None until the keyboard reports), kb_charging, kb_link; {} without support (the
        widgets then keep their preview values) and the last good values when a read fails."""
        if self.screen is None or not self.screen.capabilities.telemetry:
            return {}
        now = time.monotonic()
        if now - self._keyboard_at >= self.keyboard_interval:
            self._keyboard_at = now
            try:
                k = self.screen.keyboard()
            except Exception as exc:  # noqa: BLE001 - a missed poll only delays the status bar
                self.log(f"keyboard status: {exc}")
            else:
                self._keyboard = {"kb_battery": k.battery if k.reported else None,
                                  "kb_charging": k.charging, "kb_link": k.link}
        return self._keyboard

    @property
    def paged(self) -> bool:
        """Each widget is a page of the screen knob's cycle (firmware with host pages)."""
        return self.screen is not None and bool(self.screen.capabilities.host_pages)

    # press mode: a press of the screen knob moves to the next widget
    def _on_knob(self, event) -> None:  # noqa: ANN001
        if event.direction == 0 and event.knob == "screen" and not self.paged:
            self._step += 1
            self._wake.set()

    def _on_page(self, event) -> None:  # noqa: ANN001
        self._target = event.page
        self._wake.set()

    def _on_visibility(self, event) -> None:  # noqa: ANN001
        self._hidden = not event.visible
        if event.visible:
            self._force.set()
            self._wake.set()

    def retry_audio(self) -> bool:
        """Schedule a restart when the spectrum provider stopped on permission_denied."""
        spectrum = self.spectrum
        if spectrum is None or spectrum.status.get("state") != "permission_denied":
            return False
        self._retry_audio.set()
        self._wake.set()
        return True

    def _still_on(self, page: int | None) -> bool:
        """The screen still shows host page `page` (always true without host pages). Screen.page follows the
        device's page events as they arrive, independent of the render loop."""
        return page is None or not self.paged or self.screen.page == page

    def _next_index(self) -> int | None:
        """The widget to show after a knob event, or None if it stays."""
        target, self._target = self._target, None
        step, self._step = self._step, 0
        if target is not None and target < len(self.pages):
            return target if target != self.index else None
        return (self.index + step) % len(self.pages) if step else None

    # --- selection ---------------------------------------------------------------------------------

    def _stamp(self) -> tuple[int, int] | None:
        if self.config is None:
            return None
        try:
            st = self.config.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _config_changed(self) -> list[library.Widget] | None:
        """The new page files if the selection file changed (checked once a second); None otherwise. A bad
        file is reported and ignored, so a typo never takes the screen down."""
        if self.config is None or time.monotonic() - self._config_at < CONFIG_CHECK_S:
            return None
        self._config_at = time.monotonic()
        stamp = self._stamp()
        if stamp == self._config_stamp:
            return None
        self._config_stamp = stamp
        try:
            pages = library.resolve(library.load(self.config))
        except (ValueError, OSError) as exc:
            self.log(f"pages not changed: {exc}")
            return None
        return pages if pages != self.pages else None

    def _register(self) -> None:
        """Tell the firmware how many pages there are; it answers with the page it shows."""
        # Bump epoch and flush queued stale UC jobs before waiting on an in-flight upload so the
        # sender thread cannot dequeue another stale job ahead of set_pages().
        self._cache_epoch += 1
        if self._sender is not None:
            self._sender.clear_cache_jobs()
        with self._cache_op_lock:
            self._cached.clear()   # a new count forgets the device's cache; a new order makes it wrong
            self._cache_jpeg.clear()
            self._cache_gen.clear()
            self._warm = True
            if self.paged:
                self.index = min(self.screen.set_pages(len(self.pages)), len(self.pages) - 1)
                self.log(f"{len(self.pages)} page(s) in the knob cycle: "
                         + ", ".join(f"{library.page_label(i)} {p.name}" for i, p in enumerate(self.pages)))

    # --- main loop ---------------------------------------------------------------------------------

    def run(self, seconds: float | None = None) -> None:
        # lvl_l/lvl_r come from the spectrum's loopback capture: no COM peak meter (pycaw/comtypes) polled
        # every 30 ms in the service any more
        media = MediaProvider()
        if self.external_media is not None:
            media.external = self.external_media
        system, self.media = SystemProvider().start(), media.start()
        spectrum: SpectrumProvider | None = None      # started only while a page that uses it is shown
        if self.screen is not None:
            self.screen.on_knob(self._on_knob)
            self.screen.on_visibility(self._on_visibility)
            if self.paged:
                self.screen.on_page(self._on_page)
        end = None if seconds is None else time.monotonic() + seconds
        self._sender = _Sender(self)
        self._sender.start()
        stats_at, stats = time.monotonic(), (0, 0, 0)
        browser: render.Browser | None = None
        tabs: dict[library.Widget, object] = {}
        sources: dict[library.Widget, media_source.MediaSource] = {}
        try:
            # --process-per-site: the pages (all file://) share one renderer process. Measured with five Néos
            # pages: 1.2 GB with a renderer per tab, 0.55 GB shared; capturing the shown page stays at 17-25 ms.
            # These launch switches apply to the standalone CDP backend.
            # Native PC-RAM media pages (local GIF/WebP/APNG/images) skip Chrome entirely.
            browser_args = ["--allow-file-access-from-files", "--autoplay-policy=no-user-gesture-required",
                            "--process-per-site"]
            generation = render.generation()
            browser = self._sync_tabs(browser, tabs, sources, browser_args)
            self._register()
            while end is None or time.monotonic() < end:
                started = time.monotonic()
                self._wake.clear()
                if self.screen is not None and (lost := self.screen.lost) is not None:
                    raise DeviceLost(lost)   # unplugged or the keyboard reconnected: the caller opens it again
                if (current_generation := render.generation()) != generation:
                    generation = current_generation
                    if browser is not None:
                        browser.close()
                        tabs.clear()
                        self._tab_artwork_id.clear()
                        browser = self._sync_tabs(None, tabs, sources, browser_args)
                        self._last_capture = None
                        self._force.set()
                changed = self._config_changed()
                if changed is not None:
                    if self._can_update_options_inplace(self.pages, changed, tabs, sources):
                        self._apply_inplace_option_updates(changed, tabs)
                    else:
                        current = self.pages[self.index]
                        self.pages = changed
                        browser = self._sync_tabs(browser, tabs, sources, browser_args)
                        self._register()
                        if not self.paged:
                            self.index = changed.index(current) if current in changed else 0
                        self._target = None
                        self._force.set()
                elif self._reload_edited_tabs(tabs, sources):
                    self._last_capture = None
                    self._last_frame = None
                    self._force.set()
                index = self._next_index()
                if index is not None:
                    self.index = index
                    self._last_capture = None
                    self._last_frame = None
                    self._force.set()
                    if (src := sources.get(self.pages[self.index])) is not None:
                        src.reset_clock()
                    self.log(f"widget -> {self.pages[self.index].name}")
                widget = self.pages[self.index]
                hidden = self._hidden and self.screen is not None
                audio = widget in self._audio and not hidden
                if self._retry_audio.is_set():
                    self._retry_audio.clear()
                    if spectrum is not None and spectrum.status.get("state") == "permission_denied":
                        spectrum.stop()
                        self.spectrum = spectrum = None
                if audio and spectrum is None:
                    self.spectrum = spectrum = SpectrumProvider().start()
                elif not audio and spectrum is not None:
                    spectrum.stop()
                    self.spectrum = spectrum = None
                data = {"now": time.time() * 1000, **system.snapshot(), **media.snapshot(),
                        **(spectrum.snapshot() if spectrum is not None else {"spec": [], "lvl_l": 0, "lvl_r": 0}),
                        **self._keyboard_status(), "page_label": library.page_label(self.index)}
                if hidden:
                    # a stock page is on the screen: nothing to render; keep the page cache fresh so a knob
                    # turn back still shows the page at once, and wait for the visibility event
                    self._refresh_cache(tabs, data, 1.0, sources=sources)
                    self._wake.wait(max(0.0, 1.0 - (time.monotonic() - started)))
                    continue
                if widget in sources:
                    source = sources[widget]
                    frame, _, wait_s = source.current(started, library.page_label(self.index))
                    force = self._force.is_set()
                    self._force.clear()
                    frame_changed = force or self._last_frame is not frame
                    if frame_changed:
                        self._changed_at = time.monotonic()
                        self._last_capture = None
                        self._last_frame = frame
                    if self._target is not None:
                        continue
                    if frame_changed or self._sender.shown is None:
                        self._sender.post(frame, force, self.index if self.paged else None)
                    if time.monotonic() - stats_at >= STATS_S:
                        now = time.monotonic(); dt = now - stats_at
                        f, g, b = self.frames - stats[0], self.regions - stats[1], self.bytes - stats[2]
                        self.log(f"{widget.name}: {f / dt:.1f} full + {g / dt:.1f} region frames/s, "
                                 f"{b / dt / 1000:.1f} KB/s")
                        stats_at, stats = now, (self.frames, self.regions, self.bytes)
                    self._refresh_cache(tabs, data, wait_s, sources=sources)
                    self._wake.wait(max(0.0, wait_s - (time.monotonic() - started)))
                    continue
                page = tabs[widget]
                self._update_tab(page, data)
                capture_key, captured = _capture(page)
                force = self._force.is_set()
                self._force.clear()
                if not force and capture_key == self._last_capture and self._last_frame is not None:
                    frame = self._last_frame
                    frame_changed = False
                else:
                    frame = captured if captured is not None else Image.open(io.BytesIO(capture_key)).convert("RGB")
                    frame_changed = (
                        force
                        or self._last_frame is None
                        or self._last_frame.size != frame.size
                        or ImageChops.difference(self._last_frame, frame).getbbox() is not None
                    )
                    if frame_changed:
                        self._changed_at = time.monotonic()
                    self._last_capture = capture_key
                    self._last_frame = frame
                if self._target is not None:
                    continue   # the knob moved while this was rendered: it shows the page it left
                if frame_changed or self._sender.shown is None:
                    self._sender.post(frame, force, self.index if self.paged else None)
                if time.monotonic() - stats_at >= STATS_S:
                    now = time.monotonic(); dt = now - stats_at
                    f, g, b = self.frames - stats[0], self.regions - stats[1], self.bytes - stats[2]
                    self.log(f"{widget.name}: {f / dt:.1f} full + {g / dt:.1f} region frames/s, "
                             f"{b / dt / 1000:.1f} KB/s")
                    stats_at, stats = now, (self.frames, self.regions, self.bytes)
                period = 1.0 / self._fps.get(widget, 1.0 / self.interval)
                if time.monotonic() - self._changed_at >= IDLE_AFTER_S:
                    period = max(period, 1.0 / IDLE_FPS)      # nothing moves: render less often
                self._refresh_cache(tabs, data, period, sources=sources)
                self._wake.wait(max(0.0, period - (time.monotonic() - started)))
        finally:
            if browser is not None:
                with contextlib.suppress(Exception):
                    browser.close()
            if self._sender is not None:
                self._sender.stop()
                self._sender = None
            system.stop()
            media.stop()
            self.media = self.spectrum = None
            if spectrum is not None:
                spectrum.stop()
            if self.paged and self.screen.lost is None:
                try:
                    self.screen.set_pages(1)  # leave the slot as other apps expect it
                except Exception as exc:  # noqa: BLE001
                    self.log(f"reset pages: {exc}")

    def _upload_cache(self, page: int, jpeg: bytes) -> None:
        result = self.screen.cache_page(page, jpeg)
        confirmed = getattr(result, "shown", not getattr(result, "hidden", False))
        if confirmed:
            self.bytes += len(jpeg)
        # Unconfirmed uploads (hidden, superseded, or timed out) leave both the memoized JPEG
        # encoding and the cooldown timestamp intact so the next due cycle retries cleanly without
        # clobbering a newer generation or starving other pages.

    def _refresh_cache(self, tabs: dict, data: dict, period: float,
                       upload: Callable[[int, bytes], None] | None = None,
                       sources: dict[library.Widget, media_source.MediaSource] | None = None) -> None:
        """Keep the device's page cache (page cache firmware): every page's current picture, so a knob turn
        shows it at once. All pages after (re)registering; then the stalest page, nearest the shown one
        first, at most one per second, or one per CACHE_REFRESH_S while a fast page (meters) is shown."""
        screen = self.screen
        if not (self.paged and screen.capabilities.page_cache and screen.cache_slot_bytes):
            return
        now = time.monotonic()
        spacing = CACHE_SPACING_S if period >= 0.5 else CACHE_REFRESH_S
        if not self._warm and now - self._cache_at < spacing:
            return
        if upload is None:
            sender = self._sender
            epoch = self._cache_epoch
            def _queue_cache(page: int, jpeg: bytes) -> None:
                gen = self._cache_gen.get(page, 0) + 1
                self._cache_gen[page] = gen
                if sender is not None:
                    sender.cache(page, jpeg, gen, epoch)
                else:
                    self._upload_cache(page, jpeg)
            upload = _queue_cache
        n = len(self.pages)
        due = [i for i in range(n) if now - self._cached.get(i, float("-inf")) >= CACHE_REFRESH_S]
        if self._warm:
            due.sort(key=lambda i: min((i - self.index) % n, (self.index - i) % n))
        else:
            # Stalest page first so fast pages (spacing == CACHE_REFRESH_S) rotate through every
            # page instead of endlessly re-uploading the currently visible page; ties go to nearest.
            due.sort(key=lambda i: (self._cached.get(i, float("-inf")),
                                    min((i - self.index) % n, (self.index - i) % n)))
        shown_live = not (self._hidden and screen is not None)
        sources = sources or {}
        for i in due if self._warm else due[:1]:
            widget = self.pages[i]
            if widget in sources:
                img, fkey = sources[widget].preview_frame(library.page_label(i))
                capture_key = f"media:{fkey[0]}:{fkey[1]}".encode()
            elif i == self.index and shown_live and self._last_capture is not None and self._last_frame is not None:
                capture_key, img = self._last_capture, self._last_frame
            else:
                tab = tabs[widget]
                self._update_tab(tab, {**data, "page_label": library.page_label(i)})
                capture_key, img = _capture(tab)
            try:
                prev = self._cache_jpeg.get(i)
                if prev is not None and prev[0] == capture_key:
                    jpeg = prev[1]
                else:
                    if img is None:
                        img = Image.open(io.BytesIO(capture_key)).convert("RGB")
                    jpeg = encode_jpeg(img, CACHE_QUALITY, optimize=True, max_bytes=screen.cache_slot_bytes)
                    self._cache_jpeg[i] = (capture_key, jpeg)
                self._cached[i] = now
                upload(i, jpeg)
            except (ValueError, FrameRejected) as exc:
                self._cached[i] = now
                self._cache_jpeg.pop(i, None)
                self.log(f"page cache {library.page_label(i)}: {exc}")
        self._warm = False
        self._cache_at = now

    @staticmethod
    def _file_stamp(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _update_tab(self, page, data: dict) -> None:  # noqa: ANN001
        """Deliver live data to `page`, omitting unchanged base64 artwork bytes on steady-state frames."""
        art_id = str(data.get("artwork_id") or "")
        if self._tab_artwork_id.get(page) == art_id:
            payload = {k: v for k, v in data.items() if k != "artwork"}
        else:
            payload = data
        render.update_widget(page, payload)
        self._tab_artwork_id[page] = art_id

    @staticmethod
    def _can_update_options_inplace(old_pages: Sequence[library.Widget], new_pages: Sequence[library.Widget],
                                    tabs: dict, sources: dict) -> bool:
        if len(old_pages) != len(new_pages):
            return False
        # Identical entries share a tab. Rekeying one slot would also change the other.
        if len(set(old_pages)) != len(old_pages) or len(set(new_pages)) != len(new_pages):
            return False
        any_diff = False
        for old, new in zip(old_pages, new_pages):
            if old == new:
                continue
            any_diff = True
            if old.path != new.path or old in sources or old not in tabs or new in tabs:
                return False
            if media_source.resolve_local_src(new) is not None:
                return False
        return any_diff

    def _apply_inplace_option_updates(self, new_pages: list[library.Widget], tabs: dict) -> None:
        """Update per-page query options in place without calling set_pages() or clearing unrelated caches."""
        old_pages = self.pages
        for i, (old, new) in enumerate(zip(old_pages, new_pages)):
            if old == new:
                continue
            page = tabs.pop(old)
            tabs[new] = page
            if old in self._file_stamps:
                self._file_stamps[new] = self._file_stamps.pop(old)
            if old in self._fps:
                self._fps[new] = self._fps.pop(old)
            if old in self._quality:
                self._quality[new] = self._quality.pop(old)
            if old in self._audio:
                self._audio.discard(old)
                self._audio.add(new)
            live = old in self._live_options
            if live:
                self._live_options.discard(old)
                self._live_options.add(new)
            try:
                if live:
                    opts = dict(parse_qsl(new.query, keep_blank_values=True))
                    page.evaluate("opts => window.neos75SetOptions ? window.neos75SetOptions(opts) : null", opts)
                else:
                    self._open(page, new)
                    self._read_page_attrs(page, new)
                    self._tab_artwork_id.pop(page, None)
            except Exception as exc:  # noqa: BLE001
                self.log(f"option update {new.name}: {exc}")
                self._open(page, new)
                self._read_page_attrs(page, new)
                self._tab_artwork_id.pop(page, None)
            self._cached.pop(i, None)
            self._cache_jpeg.pop(i, None)
            if i == self.index:
                self._last_capture = None
                self._last_frame = None
                self._force.set()
            self.log(f"page options -> {library.page_label(i)} {new.name}")
        self.pages = new_pages

    def _read_page_attrs(self, page, widget: library.Widget) -> None:  # noqa: ANN001
        fps = page.evaluate("() => parseFloat(document.body.dataset.fps || '0')")
        if fps > 0:
            self._fps[widget] = min(30.0, fps)
        else:
            self._fps.pop(widget, None)
        if page.evaluate("() => 'audio' in document.body.dataset"):
            self._audio.add(widget)
        else:
            self._audio.discard(widget)
        if page.evaluate("() => 'liveOptions' in document.body.dataset"):
            self._live_options.add(widget)
        else:
            self._live_options.discard(widget)
        quality = page.evaluate("() => parseInt(document.body.dataset.quality || '0')")
        if 30 <= quality <= 95:
            self._quality[widget] = quality
        else:
            self._quality.pop(widget, None)

    def _clear_media_encode_cache(self) -> None:
        with self._media_encode_lock:
            self._media_encode_cache.clear()
            self._media_encode_bytes = 0

    def _reload_edited_tabs(self, tabs: dict,
                            sources: dict[library.Widget, media_source.MediaSource] | None = None) -> bool:
        """Hot-reload any active widget tab or local media file that changed on disk (checked once a second)."""
        now = time.monotonic()
        if now - self._file_check_at < CONFIG_CHECK_S:
            return False
        self._file_check_at = now
        reloaded = False
        sources = sources or {}
        for i, widget in enumerate(self.pages):
            if widget in sources:
                if sources[widget].file_changed():
                    try:
                        sources[widget].reload()
                    except Exception as exc:  # noqa: BLE001
                        self.log(f"reload media {widget.name}: {exc}")
                        continue
                    self._clear_media_encode_cache()
                    self._cached.pop(i, None)
                    self._cache_jpeg.pop(i, None)
                    self.log(f"reloaded edited media: {widget.name}")
                    reloaded = True
                continue
            if widget not in tabs:
                continue
            stamp = self._file_stamp(widget.path)
            if stamp is None or stamp == self._file_stamps.get(widget):
                continue
            self._file_stamps[widget] = stamp
            try:
                self._open(tabs[widget], widget)
                self._read_page_attrs(tabs[widget], widget)
                self._tab_artwork_id.pop(tabs[widget], None)
            except Exception as exc:  # noqa: BLE001 - keep running if the file was half-written
                self.log(f"reload {widget.name}: {exc}")
                continue
            self._cached.pop(i, None)
            self._cache_jpeg.pop(i, None)
            self.log(f"reloaded edited page: {widget.name}")
            reloaded = True
        return reloaded

    def _sync_tabs(self, browser: render.Browser | None, tabs: dict,
                   sources: dict[library.Widget, media_source.MediaSource] | None = None,
                   browser_args: Sequence[str] = ()) -> render.Browser | None:
        """Open native PC-RAM sources for local `neos_media` raster files, and browser tabs for the rest."""
        if sources is None:
            sources = {}
        wanted = set(self.pages)
        sources_changed = False
        for path in [p for p in sources if p not in wanted]:
            sources.pop(path, None)
            sources_changed = True
        for path in [p for p in tabs if p not in wanted]:
            closed_tab = tabs.pop(path)
            self._tab_artwork_id.pop(closed_tab, None)
            closed_tab.close()
            self._file_stamps.pop(path, None)
            self._live_options.discard(path)
        need_browser: list[library.Widget] = []
        for path in self.pages:
            if path in sources:
                continue
            src_path = media_source.resolve_local_src(path)
            if src_path is not None:
                try:
                    sources[path] = media_source.MediaSource(path, src_path)
                    sources_changed = True
                    if path in tabs:
                        closed_tab = tabs.pop(path)
                        self._tab_artwork_id.pop(closed_tab, None)
                        closed_tab.close()
                        self._file_stamps.pop(path, None)
                        self._live_options.discard(path)
                    self.log(f"RAM media cache: {path.name} ({len(sources[path]._base_frames)} frame(s))")
                    continue
                except Exception as exc:  # noqa: BLE001 - fall back to HTML page error view
                    self.log(f"RAM media load failed for {path.name}, falling back to browser: {exc}")
            if path not in tabs and path not in need_browser:
                need_browser.append(path)
        if need_browser:
            # A newly launched browser only transfers to run() after all its tabs are ready.
            with contextlib.ExitStack() as pending:
                if browser is None:
                    browser = render.launch(browser_args)
                    pending.callback(browser.close)
                for path in need_browser:
                    tabs[path] = browser.new_page()
                    self._open(tabs[path], path)
                    self._read_page_attrs(tabs[path], path)
                    self._file_stamps[path] = self._file_stamp(path.path)
                pending.pop_all()
        elif not tabs and browser is not None:
            with contextlib.suppress(Exception):
                browser.close()
            browser = None
        if sources_changed:
            self._clear_media_encode_cache()
        return browser

    def _open(self, page, widget: library.Widget) -> None:  # noqa: ANN001
        """Open each tab once. Fonts are awaited after injecting the actual page data."""
        webamp = widget.stem == "hifi_player"
        page.goto(widget.url, timeout=20 if webamp else 5, allow_pending=not webamp)
        if webamp:
            time.sleep(2.5)  # Webamp also loads its skin asynchronously

    def _cache_media_encode(self, key: tuple, rects: list[tuple[int, int, int, int]] | None,
                            jpegs: list[bytes]) -> None:
        size = sum(len(b) for b in jpegs)
        with self._media_encode_lock:
            old = self._media_encode_cache.pop(key, None)
            if old is not None:
                self._media_encode_bytes -= sum(len(b) for b in old[1])
            self._media_encode_cache[key] = (rects, jpegs)
            self._media_encode_bytes += size
            while len(self._media_encode_cache) > 512 or self._media_encode_bytes > 16 * 1024 * 1024:
                _, (_, dropped) = self._media_encode_cache.popitem(last=False)
                self._media_encode_bytes -= sum(len(b) for b in dropped)

    def _show(self, frame: Image.Image, shown: Image.Image | None) -> bool:
        """Bring the screen from `shown` to `frame`: nothing if equal, region frames for the changed parts
        when the firmware has them (`capabilities.region`) and they are small, a full frame otherwise. True
        if the screen now shows `frame`."""
        if shown is frame:
            return True
        region_ok = self.screen is not None and self.screen.capabilities.region
        quality = self._quality.get(self.pages[self.index], self.quality)
        curr_key = frame.info.get("neos_media_key")
        prev_key = shown.info.get("neos_media_key") if shown is not None else None
        cache_key = (prev_key, curr_key, quality, region_ok) if curr_key is not None and (shown is None or prev_key is not None) else None
        cap_bytes = (getattr(getattr(self.screen, "capabilities", None), "max_frame_bytes", None)
                     if self.screen is not None else None)
        full_max = (cap_bytes - 13) if (cap_bytes and cap_bytes > 13) else None
        region_max = (cap_bytes - 14) if (cap_bytes and cap_bytes > 14) else None
        if cache_key is not None:
            with self._media_encode_lock:
                cached = self._media_encode_cache.get(cache_key)
                if cached is not None:
                    self._media_encode_cache.move_to_end(cache_key)
            if cached is not None:
                cached_rects, cached_jpegs = cached
                if cached_rects is not None:
                    try:
                        for (x, y, _, _), jpeg in zip(cached_rects, cached_jpegs):
                            if not self._still_on(self._sending_page):
                                return False
                            result = self.screen.show_region(jpeg, x, y)
                            if not result.shown:
                                return False
                            self.regions += 1
                            self.bytes += len(jpeg)
                        return True
                    except FrameRejected as exc:
                        if exc.status != c.FRAME_NO_CANVAS:
                            raise
                        # Fall through to send a full frame when canvas is absent.
                else:
                    return self._send(cached_jpegs[0])
        if region_ok:
            rects = dirty_regions(shown, frame)
            if rects == []:
                return True
        else:
            if shown is not None and shown.size == frame.size and ImageChops.difference(shown, frame).getbbox() is None:
                return True
            rects = None
        if rects:
            try:
                encoded_regions: list[bytes] = []
                for x, y, w, h in rects:
                    if not self._still_on(self._sending_page):
                        return False
                    jpeg = encode_jpeg(frame.crop((x, y, x + w, y + h)), quality, optimize=True, max_bytes=region_max)
                    encoded_regions.append(jpeg)
                    result = self.screen.show_region(jpeg, x, y)
                    if not result.shown:
                        return False
                    self.regions += 1
                    self.bytes += len(jpeg)
                if cache_key is not None:
                    self._cache_media_encode(cache_key, rects, encoded_regions)
                return True
            except FrameRejected as exc:
                if exc.status != c.FRAME_NO_CANVAS:
                    raise
        full_jpeg = encode_jpeg(frame, quality, optimize=True, max_bytes=full_max)
        if cache_key is not None:
            self._cache_media_encode(cache_key, None, [full_jpeg])
        return self._send(full_jpeg)

    def _send(self, jpeg: bytes) -> bool:
        self.frames += 1
        self.bytes += len(jpeg)
        if self.out_dir is not None:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            (self.out_dir / f"{self.frames:04d}_{self.pages[self.index].stem}.jpg").write_bytes(jpeg)
            return True
        result = self.screen.show_jpeg(jpeg)
        return bool(result.shown)

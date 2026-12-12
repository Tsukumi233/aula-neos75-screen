"""Optional high-resolution artwork for native players. No I/O on the playback clock."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import threading

from ._artwork import ARTWORK_MAX_DIM, NormalizedArtwork, normalize_artwork_bytes


@dataclass(frozen=True)
class ArtworkRequest:
    """Use a player-prefixed key shared by tracks on the same album. Only load() may do I/O."""

    key: str
    load: Callable[[], bytes | None]


# An adapter returns None for other players or when it cannot identify the album.
ArtworkSource = Callable[[dict, NormalizedArtwork | None], ArtworkRequest | None]


class ArtworkLoader:
    """One lazy worker, one current request. A slow lookup can never publish over a newer one."""

    def __init__(self, sources: Iterable[ArtworkSource]) -> None:
        self._sources = tuple(sources)
        self._cache: OrderedDict[str, NormalizedArtwork] = OrderedDict()
        self._condition = threading.Condition()
        self._request: ArtworkRequest | None = None
        self._result: NormalizedArtwork | None = None
        self._thread: threading.Thread | None = None
        self._stopped = False

    def select(self, row: dict | None, original: NormalizedArtwork | None) -> None:
        request = None
        if row and (original is None or original.short_side < ARTWORK_MAX_DIM):
            for source in self._sources:
                try:
                    request = source(row, original)
                except Exception:  # An optional player adapter must not break the native clock.
                    continue
                if request is not None:
                    break
        with self._condition:
            if self._stopped or (request is None and self._request is None):
                return
            if self._request and request and self._request.key == request.key:
                return
            self._request = request
            self._result = self._cache.get(request.key) if request else None
            if request and self._result:
                self._cache.move_to_end(request.key)
            if request and self._thread is None:
                self._thread = threading.Thread(target=self._run, name="neos75-artwork", daemon=True)
                self._thread.start()
            self._condition.notify()

    def best(self, original: NormalizedArtwork | None) -> NormalizedArtwork | None:
        with self._condition:
            if self._result and (not original or self._result.short_side > original.short_side):
                return self._result
            return original

    def stop(self) -> None:
        with self._condition:
            self._stopped = True
            self._condition.notify()
        if self._thread:
            self._thread.join(timeout=0.25)

    def _run(self) -> None:
        last = None
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._stopped or self._request is not last)
                if self._stopped:
                    return
                last = self._request
                if last is None or self._result is not None:
                    continue

            # A player may populate its disk cache just after publishing the thumbnail.
            for delay in (0, 1.5):
                with self._condition:
                    if self._condition.wait_for(lambda: self._stopped or self._request is not last, delay):
                        break
                try:
                    raw = last.load()
                    art = normalize_artwork_bytes(raw) if raw else None
                except Exception:  # A missing cache or offline player must leave playback intact.
                    continue
                if art is not None:
                    with self._condition:
                        if self._request is last and not self._stopped:
                            self._result = self._cache[last.key] = art
                            if len(self._cache) > 16:
                                self._cache.popitem(last=False)
                    break

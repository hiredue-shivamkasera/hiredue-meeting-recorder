"""Thumbnail and sprite bytes kept in memory, least recently used first out, so a grid page's 24 images do not each make a trip from India to the Blob container in East US 2. Thumbnails are 4 to 27 KB and sprites 20 to 250 KB, so the 64 MB default holds every image of a few thousand recordings."""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Callable

DEFAULT_CAP_BYTES = 64 * 1024 * 1024


class ImageCache:
    def __init__(self, cap_bytes: int = DEFAULT_CAP_BYTES):
        self.cap = cap_bytes
        self.size = 0
        self._items: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[str, int], load: Callable[[], bytes | None]) -> bytes | None:
        """The bytes for key (blob name, version), calling load() on a miss. A None from load (no such blob) is not remembered, so a thumbnail made a minute later shows up."""
        with self._lock:
            hit = self._items.get(key)
            if hit is not None:
                self._items.move_to_end(key)
                return hit
        data = load()
        if data is None or len(data) > self.cap:
            return data
        with self._lock:
            if key not in self._items:
                self._items[key] = data
                self.size += len(data)
            while self.size > self.cap:
                _, old = self._items.popitem(last=False)
                self.size -= len(old)
        return data

    def __len__(self) -> int:
        return len(self._items)

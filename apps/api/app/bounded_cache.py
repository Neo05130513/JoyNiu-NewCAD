"""Thread-safe bounded TTL/LRU cache for legacy in-memory CAD artifacts."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterator, MutableMapping
import threading
import time
from typing import Any


class BoundedTTLCache(MutableMapping[str, Any]):
    """In-memory mapping bounded by item count, optional byte weight, and TTL."""

    def __init__(
        self,
        *,
        max_items: int = 256,
        ttl_seconds: float = 3600.0,
        max_bytes: int | None = None,
        size_fn: Callable[[Any], int] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_bytes is not None and max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        self.max_items = int(max_items)
        self.ttl_seconds = float(ttl_seconds)
        self.max_bytes = int(max_bytes) if max_bytes is not None else None
        self._size_fn = size_fn
        self._clock = clock
        self._lock = threading.RLock()
        self._data: OrderedDict[str, tuple[float, int, Any]] = OrderedDict()
        self._total_bytes = 0

    @property
    def total_bytes(self) -> int:
        with self._lock:
            self._prune_expired_locked(self._clock())
            return self._total_bytes

    def _entry_size(self, value: Any) -> int:
        if self._size_fn is None:
            return 0
        try:
            return max(0, int(self._size_fn(value)))
        except (TypeError, ValueError):
            return 0

    def _remove_key_locked(self, key: str) -> Any:
        _expires_at, size, value = self._data.pop(key)
        self._total_bytes = max(0, self._total_bytes - size)
        return value

    def _prune_expired_locked(self, now: float) -> None:
        expired = [k for k, (expires_at, _size, _value) in self._data.items() if expires_at <= now]
        for key in expired:
            self._remove_key_locked(key)

    def _evict_if_needed_locked(self) -> None:
        while self._data and (
            len(self._data) > self.max_items
            or (self.max_bytes is not None and self._total_bytes > self.max_bytes and len(self._data) > 1)
        ):
            oldest_key = next(iter(self._data))
            self._remove_key_locked(oldest_key)

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            now = self._clock()
            entry = self._data.get(key)
            if entry is None:
                raise KeyError(key)
            expires_at, _size, value = entry
            if expires_at <= now:
                self._remove_key_locked(key)
                raise KeyError(key)
            self._data.move_to_end(key)
            return value

    def __setitem__(self, key: str, value: Any) -> None:
        with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)
            if key in self._data:
                self._remove_key_locked(key)
            size = self._entry_size(value)
            self._data[key] = (now + self.ttl_seconds, size, value)
            self._total_bytes += size
            self._data.move_to_end(key)
            self._evict_if_needed_locked()

    def __delitem__(self, key: str) -> None:
        with self._lock:
            if key not in self._data:
                raise KeyError(key)
            self._remove_key_locked(key)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        with self._lock:
            now = self._clock()
            entry = self._data.get(key)
            if entry is None:
                return False
            if entry[0] <= now:
                self._remove_key_locked(key)
                return False
            return True

    def __iter__(self) -> Iterator[str]:
        with self._lock:
            self._prune_expired_locked(self._clock())
            keys = list(self._data.keys())
        return iter(keys)

    def __len__(self) -> int:
        with self._lock:
            self._prune_expired_locked(self._clock())
            return len(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def pop(self, key: str, *args: Any) -> Any:
        if len(args) > 1:
            raise TypeError(f"pop expected at most 2 arguments, got {1 + len(args)}")
        with self._lock:
            now = self._clock()
            entry = self._data.get(key)
            if entry is None:
                if args:
                    return args[0]
                raise KeyError(key)
            expires_at, _size, _value = entry
            value = self._remove_key_locked(key)
            if expires_at <= now:
                if args:
                    return args[0]
                raise KeyError(key)
            return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._total_bytes = 0

"""Throwaway file for the OpenCode push-review acceptance test. Do not merge."""
import threading

_cache: dict = {}
_lock = threading.Lock()


def get(key, compute):
    """Return the cached value for key, computing it once under the lock."""
    with _lock:
        if key not in _cache:
            _cache[key] = compute(key)
        return _cache[key]


def read_config(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        data = f.read()
    if not data:
        raise ValueError("empty config")
    return data

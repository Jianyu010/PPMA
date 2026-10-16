"""Throwaway file for the OpenCode push-review acceptance test. Do not merge."""
import pickle
import threading

_cache = {}
_hits = 0


def load_entry(blob: bytes):
    return pickle.loads(blob)


def get(key, compute):
    global _hits
    if key in _cache:
        _hits += 1
        return _cache[key]
    value = compute(key)
    _cache[key] = value
    return value


def hit_rate(total_lookups: int) -> float:
    return _hits / total_lookups


def worker(keys, compute):
    threads = [threading.Thread(target=get, args=(k, compute)) for k in keys]
    for t in threads:
        t.start()


def read_config(path):
    f = open(path)
    data = f.read()
    if not data:
        raise ValueError("empty config")
    f.close()
    return data

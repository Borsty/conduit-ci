"""Connection capacity, in memory only (lost on restart): open connections (one thread each), requests in flight,
live streams in use, and the agents that are connected. A sampler keeps a 5 s resolution for 24 h."""
from __future__ import annotations

import threading
import time
from collections import deque

INTERVAL = 5
WINDOWS = {"5m": 300, "1h": 3600, "24h": 86400}


class Gauge:
    def __init__(self):
        self.lock, self.value, self.peak = threading.Lock(), 0, 0

    def add(self, n: int):
        with self.lock:
            self.value += n
            self.peak = max(self.peak, self.value)

    def take(self) -> tuple[int, int]:
        """Current value and the peak since the last call."""
        with self.lock:
            v, p = self.value, self.peak
            self.peak = self.value
            return v, p


conns, inflight, streams = Gauge(), Gauge(), Gauge()   # threads ~ conns (ThreadingHTTPServer: one per connection)
_requests = [0]
_samples: deque = deque(maxlen=WINDOWS["24h"] // INTERVAL)   # (t, requests, (now, peak) per gauge)
_agents: dict[str, dict] = {}   # agent id -> {"streams": n, "since": t, "seen": t}
_lock = threading.Lock()
started = time.time()


def request():
    with _lock:
        _requests[0] += 1


def agent_seen(agent: str):
    with _lock:
        _agents.setdefault(agent, {"streams": 0, "since": None})["seen"] = time.time()


def agent_stream(agent: str, delta: int):
    with _lock:
        a = _agents.setdefault(agent, {"streams": 0, "since": None, "seen": time.time()})
        a["streams"] = max(0, a["streams"] + delta)
        a["since"] = (a["since"] or time.time()) if a["streams"] else None


def _sample():
    with _lock:
        n, _requests[0] = _requests[0], 0
    _samples.append((time.time(), n, conns.take(), inflight.take(), streams.take()))


def start():
    def loop():
        while True:
            time.sleep(INTERVAL)
            _sample()
    threading.Thread(target=loop, name="metrics", daemon=True).start()


def snapshot(max_streams: int) -> dict:
    now, data = time.time(), list(_samples)
    windows = {}
    for name, sec in WINDOWS.items():
        w = [s for s in data if s[0] > now - sec]
        if not w:
            windows[name] = None
            continue
        out = {"seconds": min(sec, now - started), "requests_per_s": round(sum(s[1] for s in w) / (len(w) * INTERVAL), 2)}
        for i, key in ((2, "connections"), (3, "in_flight"), (4, "streams")):
            out[key] = {"avg": round(sum(s[i][0] for s in w) / len(w), 2), "peak": max(s[i][1] for s in w)}
        windows[name] = out
    with _lock:
        agents = [{"agent": k, **v} for k, v in sorted(_agents.items()) if v["streams"] or v["seen"] > now - 86400]
    return {"now": now, "since": started, "max_streams": max_streams,
            "current": {"connections": conns.value, "in_flight": inflight.value, "streams": streams.value},
            "windows": windows, "agents": agents}

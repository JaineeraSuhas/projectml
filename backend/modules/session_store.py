"""
IDCFSS - Session storage.

Where uploaded datasets live while a visitor works on them.

  memory  (default)  fastest, nothing is written anywhere; one server process only
  disk               pickles in a folder; several workers on one machine can share it,
                     and sessions survive a restart
  redis              a Redis server; several machines/containers can share it

Choose with SESSION_BACKEND (and SESSION_DIR / REDIS_URL). The API always goes through the
same four calls: get, put, delete and cleanup.
"""
import os
import pickle
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional


def _last_seen(data: Dict[str, Any]) -> datetime:
    return data.get("last_access") or data.get("created_at") or datetime.now()


class MemoryStore:
    name = "memory"

    def __init__(self):
        self.data: Dict[str, Dict[str, Any]] = {}
        self.lock = threading.RLock()

    def get(self, sid):
        with self.lock:
            return self.data.get(sid)

    def put(self, sid, session):
        with self.lock:
            self.data[sid] = session

    def delete(self, sid) -> bool:
        with self.lock:
            return self.data.pop(sid, None) is not None

    def count(self) -> int:
        return len(self.data)

    def cleanup(self, timeout_seconds: int) -> int:
        cutoff = datetime.now() - timedelta(seconds=timeout_seconds)
        with self.lock:
            expired = [k for k, v in self.data.items() if _last_seen(v) < cutoff]
            for k in expired:
                del self.data[k]
        return len(expired)

    def evict_oldest(self):
        with self.lock:
            if self.data:
                del self.data[min(self.data, key=lambda k: _last_seen(self.data[k]))]

    def clear(self):
        with self.lock:
            self.data.clear()


class DiskStore:
    name = "disk"

    def __init__(self, directory: Optional[str] = None):
        self.dir = Path(directory or os.path.join(tempfile.gettempdir(), "idcfss_sessions"))
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, sid: str) -> Path:
        if not sid or not all(c.isalnum() or c == "-" for c in sid):       # ids are uuids: never build odd paths
            raise KeyError(sid)
        return self.dir / f"{sid}.pkl"

    def get(self, sid):
        try:
            p = self._path(sid)
            with open(p, "rb") as fh:
                data = pickle.load(fh)
            os.utime(p, None)
            return data
        except (KeyError, FileNotFoundError, EOFError, pickle.UnpicklingError):
            return None

    def put(self, sid, session):
        p = self._path(sid)
        tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "wb") as fh:
            pickle.dump(session, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, p)                                                    # atomic: readers never see half a file

    def delete(self, sid) -> bool:
        try:
            self._path(sid).unlink()
            return True
        except (KeyError, FileNotFoundError):
            return False

    def count(self) -> int:
        return sum(1 for _ in self.dir.glob("*.pkl"))

    def cleanup(self, timeout_seconds: int) -> int:
        cutoff = time.time() - timeout_seconds
        removed = 0
        for p in self.dir.glob("*.pkl"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except FileNotFoundError:
                pass
        for p in self.dir.glob("*.tmp"):                                       # leftovers of a crash
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
            except FileNotFoundError:
                pass
        return removed

    def evict_oldest(self):
        files = sorted(self.dir.glob("*.pkl"), key=lambda p: p.stat().st_mtime)
        if files:
            files[0].unlink(missing_ok=True)

    def clear(self):
        for p in self.dir.glob("*.pkl"):
            p.unlink(missing_ok=True)


class RedisStore:
    name = "redis"

    def __init__(self, url: str, ttl_seconds: int, client=None):
        if client is None:
            import redis                      # only needed when this backend is chosen
            client = redis.Redis.from_url(url)
        self.r, self.ttl, self.prefix = client, ttl_seconds, "idcfss:session:"

    def get(self, sid):
        raw = self.r.get(self.prefix + str(sid))
        if raw is None:
            return None
        self.r.expire(self.prefix + str(sid), self.ttl)                         # idle timer restarts on use
        return pickle.loads(raw)

    def put(self, sid, session):
        self.r.setex(self.prefix + str(sid), self.ttl, pickle.dumps(session, protocol=pickle.HIGHEST_PROTOCOL))

    def delete(self, sid) -> bool:
        return bool(self.r.delete(self.prefix + str(sid)))

    def count(self) -> int:
        return sum(1 for _ in self.r.scan_iter(match=self.prefix + "*"))

    def cleanup(self, timeout_seconds: int) -> int:
        return 0                                                               # Redis expires keys itself

    def evict_oldest(self):
        pass

    def clear(self):
        for k in self.r.scan_iter(match=self.prefix + "*"):
            self.r.delete(k)


def make_store(backend: str, session_dir: Optional[str], redis_url: Optional[str], ttl_seconds: int):
    backend = (backend or "memory").lower()
    if backend == "memory":
        return MemoryStore()
    if backend == "disk":
        return DiskStore(session_dir)
    if backend == "redis":
        if not redis_url:
            raise RuntimeError("SESSION_BACKEND=redis needs REDIS_URL")
        return RedisStore(redis_url, ttl_seconds)
    raise RuntimeError(f"Unknown SESSION_BACKEND '{backend}' (use memory, disk or redis)")

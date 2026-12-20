"""One running copy per data folder.

`serve`, `start` and `run` each start the price watcher, the nightly jobs
and (with a bot token) the Telegram poller. Two of them on the same
database would watch the same strategies twice, so a rule could act twice
and both would poll the same bot. Each of them holds an OS file lock
(`fcntl.flock`, exclusive, non-blocking) on a file next to the database
for as long as the process lives. The kernel drops the lock when the
process exits, however it exits, so a crash never leaves it behind.

A held lock is also kept in a module-level set until it is released, so a
caller that drops its reference does not lose the lock when the object is
garbage-collected (closing the file would let the lock go silently).
"""

from __future__ import annotations

import os
import time
from pathlib import Path

try:  # POSIX only; on a platform without it the lock is a no-op.
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]


# Every lock this process holds, until `release()`: never collected early.
_HELD: set[InstanceLock] = set()


def lock_path(db_path: Path | str) -> Path:
    db = Path(db_path)
    return db.with_name(db.name + ".instance.lock")


class InstanceLock:
    """A held lock. `release()` (or the process ending) lets it go."""

    def __init__(self, path: Path, handle) -> None:
        self.path = path
        self._handle = handle

    def release(self) -> None:
        handle, self._handle = self._handle, None
        _HELD.discard(self)
        if handle is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    close = release

    @property
    def held(self) -> bool:
        return self._handle is not None


def try_acquire(db_path: Path | str) -> InstanceLock | None:
    """The lock for the database at `db_path`, or None when another process
    (or another open of the same file in this process) already holds it."""
    path = lock_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 -- kept open for the lock's life
    if fcntl is None:  # pragma: no cover
        return _hold(InstanceLock(path, handle))
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    try:  # who holds it, for a person looking at the file; never read back
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
    except OSError:
        pass
    return _hold(InstanceLock(path, handle))


def _hold(lock: InstanceLock) -> InstanceLock:
    _HELD.add(lock)
    return lock


def acquire(db_path: Path | str, *, wait_seconds: float = 0.0,
            poll_seconds: float = 0.5, sleep=time.sleep,
            clock=time.monotonic) -> InstanceLock | None:
    """`try_acquire`, retried for up to `wait_seconds` (a restart can
    briefly overlap with the old process shutting down)."""
    deadline = clock() + max(wait_seconds, 0.0)
    while True:
        lock = try_acquire(db_path)
        if lock is not None or clock() >= deadline:
            return lock
        sleep(poll_seconds)

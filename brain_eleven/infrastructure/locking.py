"""Small cross-platform lock for persistent sidecar/manifest mutations."""

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Union


class MemoryStoreLockTimeout(TimeoutError):
    """Raised when a sidecar lock cannot be acquired in time."""


@contextmanager
def file_lock(
    target_path: Union[str, Path],
    timeout: float = 10.0,
    poll_interval: float = 0.05,
) -> Iterator[None]:
    """Lock a persistent sidecar file until the mutation is complete."""
    target = Path(target_path)
    lock_path = target.with_name(f"{target.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    handle = os.fdopen(fd, "r+b")
    acquired = False
    deadline = time.monotonic() + timeout
    try:
        # The byte is locked even in an empty file. Writing it first raised PermissionError when another
        # thread already held the lock, so a waiter gave up at once instead of waiting.
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except (BlockingIOError, OSError):
                if time.monotonic() >= deadline:
                    raise MemoryStoreLockTimeout(f"Timed out acquiring {lock_path}")
                time.sleep(poll_interval)

        yield
    finally:
        if acquired:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


__all__ = ["MemoryStoreLockTimeout", "file_lock"]

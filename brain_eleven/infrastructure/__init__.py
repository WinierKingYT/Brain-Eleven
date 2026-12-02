"""Cross-platform infrastructure primitives (file locking)."""

from .locking import MemoryStoreLockTimeout, file_lock

__all__ = ["MemoryStoreLockTimeout", "file_lock"]

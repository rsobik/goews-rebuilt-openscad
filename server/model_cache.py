"""Configuration for the private joblib STL cache."""

import os
from pathlib import Path
import stat

from joblib import Memory


def cache_directory() -> Path:
    default = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "goews"
    return Path(os.environ.get("GOEWS_CACHE_DIR", default)).expanduser()


def cache_budget() -> int:
    budget = int(os.environ.get("GOEWS_CACHE_MAX_BYTES", 512 * 1024 * 1024))
    if budget < 0:
        raise ValueError("GOEWS_CACHE_MAX_BYTES must be nonnegative")
    return budget


def open_memory(directory: Path) -> Memory:
    # Joblib loads pickles. Only the service user may populate this namespace.
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise OSError("Cache parent must be owned by the service user and not publicly writable")
    root = directory / "joblib-v1"
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError("Model cache directory must be private and owned by the service user")
    return Memory(root, verbose=0)

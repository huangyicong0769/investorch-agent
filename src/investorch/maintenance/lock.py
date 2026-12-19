"""Serialize explicit instance maintenance without placing a lock file in user data."""

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def maintenance_lock(root: Path):
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)

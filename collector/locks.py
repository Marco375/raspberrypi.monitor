"""A lock so ping rounds and speed tests don't run over each other."""

import contextlib
import fcntl
import os
import time


@contextlib.contextmanager
def network_lock(path, wait_seconds, sleep=time.sleep, poll=1.0):
    """Holds an exclusive lock on `path`. Yields True if the lock was got,
    False if `wait_seconds` passed first (the caller carries on anyway)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o664)
    got = False
    try:
        waited = 0.0
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if waited >= wait_seconds:
                    break
                sleep(poll)
                waited += poll
        yield got
    finally:
        if got:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

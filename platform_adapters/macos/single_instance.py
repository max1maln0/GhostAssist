"""Per-user macOS instance lock with a coalescing activation signal."""

import os
import re
import stat
from pathlib import Path
from time import sleep


def _runtime_dir():
    return Path.home() / "Library" / "Application Support" / "GhostAssist" / "Runtime"


def _open_lock(role):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", role):
        raise ValueError("Некорректная роль экземпляра GhostAssist.")
    path = _runtime_dir()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Проверьте права на каталог GhostAssist.")
        fd = os.open(
            role + ".lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=directory,
        )
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise PermissionError("Проверьте права на файл блокировки GhostAssist.")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _acquire(fd):
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


class SingleInstance:
    @staticmethod
    def exists(role):
        fd = _open_lock(role)
        try:
            return not _acquire(fd)
        finally:
            os.close(fd)

    def __init__(self, role):
        self.fd = _open_lock(role)
        try:
            self._seen = os.pread(self.fd, 8, 0)
            self.primary = _acquire(self.fd)
            if not self.primary:
                # A concurrent exists() check may momentarily hold the lock.
                sleep(0.01)
                self.primary = _acquire(self.fd)
        except BaseException:
            self.close()
            raise

    def activate(self):
        # No PID signalling, sockets or user commands. Multiple requests between
        # UI polls are intentionally coalesced, as for the Windows event.
        if os.pwrite(self.fd, os.urandom(8), 0) != 8:
            raise OSError("Не удалось активировать Dashboard.")

    def activated(self):
        token = os.pread(self.fd, 8, 0)
        changed = token != self._seen
        self._seen = token
        return changed

    def close(self):
        if self.fd is not None:
            # Leave the inode in place so competing opens always share a lock.
            os.close(self.fd)
            self.fd = None

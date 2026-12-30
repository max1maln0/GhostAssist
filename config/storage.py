"""Bounded, reentrant cross-process configuration transactions."""

import errno
import hashlib
import math
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

_guard = threading.Lock()
_locks = {}
_local = threading.local()


@contextmanager
def _writer_turn(key, deadline):
    """Wait in the kernel rather than racing every writer on each polling tick."""
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    name = "Local\\GhostAssist-Config-" + hashlib.sha256(os.fsencode(key)).hexdigest()
    handle = api.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        remaining_ms = max(0, math.ceil((deadline - time.monotonic()) * 1000))
        result = api.WaitForSingleObject(handle, remaining_ms)
        if result == 258:  # WAIT_TIMEOUT
            raise TimeoutError("Конфигурация занята другим процессом.")
        if result not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


@contextmanager
def configuration_lock(path: Path, timeout: float = 10):
    deadline = time.monotonic() + timeout
    resolved = str(path.resolve())
    key = resolved.casefold() if os.name == "nt" else resolved
    with _guard:
        lock = _locks.setdefault(key, threading.RLock())
    if not lock.acquire(timeout=max(0, deadline - time.monotonic())):
        raise TimeoutError("Конфигурация занята другим процессом.")
    try:
        held = getattr(_local, "held", None)
        if held is None:
            held = _local.held = set()
        if key in held:
            yield
            return
        with _writer_turn(key, deadline), _locked_file(resolved, deadline):
            held.add(key)
            try:
                if not path.exists() and any(
                    path.parent.glob(f".ghostassist-env-{path.name}-*.backup")
                ):
                    raise OSError(
                        "Обнаружена резервная копия незавершённого сохранения. "
                        "Восстановите конфигурацию перед запуском."
                    )
                yield
            finally:
                held.remove(key)
    finally:
        lock.release()


@contextmanager
def _locked_file(resolved, deadline):
    # Keep the stable sidecar for earlier clients and other Windows sessions.
    # Both flock and msvcrt can lock an empty file. Never write into a byte
    # another process may already have locked between open and initialization.
    descriptor = os.open(
        resolved + ".lock",
        os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(descriptor, "r+b") as stream:
        while True:
            try:
                _file_lock(stream, True)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "Конфигурация занята другим процессом."
                    ) from None
                time.sleep(min(0.01, remaining))
        try:
            yield
        finally:
            _file_lock(stream, False)


def _file_lock(stream, acquire):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(
            stream.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1
        )
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)


def protect_staging(source: Path, staging: Path):
    """Apply the target access policy before any secrets enter the staging file."""
    if not source.exists():
        return
    if os.name != "nt":
        os.chmod(staging, source.stat().st_mode & 0o600)
        return
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    get = api.GetFileSecurityW
    get.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get.restype = wintypes.BOOL
    set_security = api.SetFileSecurityW
    set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    set_security.restype = wintypes.BOOL
    size = wintypes.DWORD()
    get(str(source), 4, None, 0, ctypes.byref(size))
    if not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = ctypes.create_string_buffer(size.value)
    if not get(str(source), 4, descriptor, size, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    # DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION:
    # inherited directory permissions must not broaden the staging policy.
    if not set_security(str(staging), 4 | 0x80000000, descriptor):
        raise ctypes.WinError(ctypes.get_last_error())


def replace_file(staging: Path, target: Path):
    if os.name != "nt" or not target.exists():
        os.replace(staging, target)
        return
    backup = target.parent / f".ghostassist-env-{target.name}-{uuid4().hex}.backup"
    try:
        _replace_windows(staging, target, backup)
    except OSError:
        # ReplaceFileW error 1177 can leave the original under the backup name.
        # Restore its identity and ACL, never replace it with the failed staging.
        if not target.exists() and backup.exists():
            os.replace(backup, target)
        raise
    else:
        try:
            backup.unlink(missing_ok=True)
        except OSError:
            # A committed save must not be reported as failed. The original's
            # access-protected backup remains available for manual cleanup.
            pass


def _replace_windows(staging: Path, target: Path, backup: Path):
    import ctypes
    from ctypes import wintypes

    replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    replace.restype = wintypes.BOOL
    # Do not use IGNORE_ACL_ERRORS: inability to preserve protection is a failure.
    if not replace(
        str(target.resolve()),
        str(staging.resolve()),
        str(backup.resolve()),
        0,
        None,
        None,
    ):
        raise ctypes.WinError(ctypes.get_last_error())

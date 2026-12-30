"""Bound shutdown of a GhostAssist CLI process, including interpreter joins."""

import signal

GRACE_SECONDS = 6.0


class ProcessGuard:
    """A kernel timer targets only this process, even if a worker holds the GIL."""

    def __init__(self):
        self.armed = False

    def start(self):
        # Install from the main thread. A Python SIGALRM callback could get stuck
        # waiting for the very Python threads that prevent interpreter shutdown.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        return self

    def arm(self):
        if not self.armed:
            self.armed = True
            signal.setitimer(signal.ITIMER_REAL, GRACE_SECONDS)


def guarded_entry(entry):
    """Call only from an executable entry point immediately before SystemExit."""
    guard = ProcessGuard().start()
    try:
        return entry(guard.arm)
    except KeyboardInterrupt:
        return 130
    finally:
        # Keep the deadline active through ThreadPoolExecutor's exit hooks.
        guard.arm()

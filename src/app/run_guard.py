"""One run at a time across every measurement mode.

The lock-in and VNA setups share the same magnet (the Kepco supply programmed
from the SR830 Aux Out), so a lock-in run and a VNA run must never be active
together. Both run engines claim this guard before starting a run thread and
release it when the run has shut down.
"""

import threading


class RunConflictError(RuntimeError):
    """Raised when a run is requested while another is active."""


class RunGuard:
    """Records which measurement mode, if any, currently owns the lab."""

    def __init__(self) -> None:
        """Start with no owner."""
        self._lock = threading.Lock()
        self._owner: str | None = None

    @property
    def owner(self) -> str | None:
        """The mode that owns the lab ("lock-in", "VNA"), or None."""
        with self._lock:
            return self._owner

    def claim(self, owner: str) -> None:
        """Make ``owner`` the only mode allowed to run.

        Raises:
            RunConflictError: if any mode (including ``owner``) already has
                an active run.
        """
        with self._lock:
            if self._owner is not None:
                raise RunConflictError(f"a {self._owner} run is already active")
            self._owner = owner

    def release(self, owner: str) -> None:
        """Free the lab if ``owner`` holds it; otherwise do nothing."""
        with self._lock:
            if self._owner == owner:
                self._owner = None

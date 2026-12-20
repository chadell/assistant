"""Status lights: test a connection in the background and remember the result."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Health:
    level: str  # "ok" (green), "bad" (red) or "idle" (grey)
    label: str
    detail: str = ""


class Monitor:
    def __init__(self, probe: Callable[[], None], failure: type[Exception]):
        """`probe` raises `failure`, with a message for the user, if the connection does not work."""
        self._probe, self._failure = probe, failure
        self._lock = threading.Lock()
        self._latest = 0  # identifies the latest check, so that a slow older one is ignored
        self.checking = False
        self.problem: str | None = None  # None until checked, "" if it works

    @property
    def health(self) -> Health:
        if self.problem is None:
            return Health("idle", "Checking…" if self.checking else "Not checked")
        return Health("bad", "Not working", self.problem) if self.problem else Health("ok", "Working")

    def check(self, enabled: bool = True) -> None:
        """Forget the last result and, if enabled, test again."""
        with self._lock:
            self._latest += 1
            self.problem, self.checking = None, enabled
            if enabled:
                threading.Thread(target=self._run, args=(self._latest,), daemon=True).start()

    def ensure_checked(self, enabled: bool = True) -> None:
        if enabled and self.problem is None and not self.checking:
            self.check()

    def _run(self, number: int) -> None:
        problem = "Unexpected error; see the app's log."
        try:
            self._probe()
            problem = ""
        except self._failure as e:
            problem = str(e)
        except Exception:
            log.exception("Connection check failed")
        with self._lock:
            if number == self._latest:
                self.problem, self.checking = problem, False

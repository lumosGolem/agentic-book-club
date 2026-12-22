"""Session lifecycle for the public aquarium.

States:
    idle     -> nobody is running; Launch is allowed.
    warming  -> Launch was pressed and the Modal orchestrator is starting
                (cold starts can take a while). The live clock has not started.
    live     -> the orchestrator called begin(); the room is running.
    cooldown -> a session just ended; Launch is blocked until it passes.

The live clock starts when the orchestrator reports in, not when Launch is
pressed, so container start-up time doesn't eat into the 10 minutes.
"""

import threading
import time
from typing import Callable

SESSION_SECONDS = 600   # 10 minutes of live conversation
WARMUP_SECONDS = 900    # covers three model-server cold starts plus the orchestrator
COOLDOWN_SECONDS = 900  # 15 minutes before the next Launch is allowed


class SessionManager:
    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        session_seconds: float = SESSION_SECONDS,
        warmup_seconds: float = WARMUP_SECONDS,
        cooldown_seconds: float = COOLDOWN_SECONDS,
    ):
        self._clock = clock
        self._session_seconds = session_seconds
        self._warmup_seconds = warmup_seconds
        self._cooldown_seconds = cooldown_seconds
        self._lock = threading.Lock()
        self._state = "idle"
        self._until: float | None = None  # deadline for the current state

    @property
    def session_seconds(self) -> float:
        return self._session_seconds

    # --- internal helpers (call with the lock held) ---

    def _tick(self, now: float) -> None:
        if self._state == "warming" and now >= self._until:
            # Orchestrator never reported in. Reset without cooldown so the
            # next Launch isn't blocked by a failed start.
            self._state, self._until = "idle", None
        elif self._state == "live" and now >= self._until:
            self._end(self._until)
        elif self._state == "cooldown" and now >= self._until:
            self._state, self._until = "idle", None

    def _end(self, ended_at: float) -> None:
        self._state = "cooldown"
        self._until = ended_at + self._cooldown_seconds

    def _snapshot(self, now: float) -> dict:
        remaining = max(0.0, self._until - now) if self._until is not None else 0.0
        return {
            "state": self._state,
            "seconds_left": round(remaining),
            "session_seconds": self._session_seconds,
        }

    # --- public API ---

    def status(self) -> dict:
        with self._lock:
            now = self._clock()
            self._tick(now)
            return self._snapshot(now)

    def start(self) -> tuple[bool, str]:
        """Called when Launch is pressed. Reserves the room and starts warm-up."""
        with self._lock:
            now = self._clock()
            self._tick(now)
            if self._state == "idle":
                self._state = "warming"
                self._until = now + self._warmup_seconds
                return True, "Warming up the cluster..."
            if self._state == "warming":
                return False, "A session is already starting."
            if self._state == "live":
                return False, "A session is live right now. Watch it or wait for it to end."
            minutes = max(1, round(self._until - now) // 60)
            return False, f"Cooling down. The next session can start in about {minutes} min."

    def begin(self) -> bool:
        """Called by the orchestrator once it is running. Starts the live clock."""
        with self._lock:
            now = self._clock()
            self._tick(now)
            if self._state != "warming":
                return False
            self._state = "live"
            self._until = now + self._session_seconds
            return True

    def finish(self) -> None:
        """Called by the orchestrator when the session is over. Idempotent."""
        with self._lock:
            now = self._clock()
            self._tick(now)
            if self._state in ("warming", "live"):
                self._end(now)

    def abort(self) -> None:
        """Called by the Launch handler when Modal can't be reached. No cooldown."""
        with self._lock:
            if self._state == "warming":
                self._state, self._until = "idle", None

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from math import ceil
from threading import BoundedSemaphore, Lock
from time import monotonic

from fastapi import HTTPException, status

WINDOW_SECONDS = 60
EMAIL_ATTEMPTS_PER_PEER = 10
ATTEMPTS_PER_PEER = 60
MAX_PEERS = 1024


class LoginAttempts:
    def __init__(self) -> None:
        self._lock = Lock()
        self._slots = BoundedSemaphore(4)
        self._window_end = 0.0
        self._peer_attempts: Counter[str] = Counter()
        self._email_attempts: Counter[tuple[str, str]] = Counter()

    @staticmethod
    def _limit_reached(retry_after: int) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos. Espera un momento antes de volver a intentarlo.",
            headers={"Retry-After": str(retry_after)},
        )

    @contextmanager
    def allow(self, *, peer: str, email: str) -> Iterator[None]:
        key = (peer, email.casefold())
        with self._lock:
            now = monotonic()
            if now >= self._window_end:
                self._window_end = now + WINDOW_SECONDS
                self._peer_attempts.clear()
                self._email_attempts.clear()

            if (
                (peer not in self._peer_attempts and len(self._peer_attempts) >= MAX_PEERS)
                or self._peer_attempts[peer] >= ATTEMPTS_PER_PEER
                or self._email_attempts[key] >= EMAIL_ATTEMPTS_PER_PEER
            ):
                raise self._limit_reached(ceil(self._window_end - now))

            if not self._slots.acquire(blocking=False):
                raise self._limit_reached(1)

            self._peer_attempts[peer] += 1
            self._email_attempts[key] += 1

        try:
            yield
        finally:
            self._slots.release()

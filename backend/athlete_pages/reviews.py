"""Short-lived, bounded staging of validated snapshots; never source files."""
from collections import OrderedDict
from dataclasses import dataclass
import secrets
from threading import Lock
from time import monotonic

from .model import CompetitionSnapshot


@dataclass(frozen=True)
class Review:
    session: str
    publication: str
    payload: bytes
    expires: float


class ReviewStore:
    def __init__(self, *, ttl=30 * 60, max_bytes=64 * 1024 * 1024, max_count=8):
        self.ttl = ttl
        self.max_bytes = max_bytes
        self.max_count = max_count
        self._items = OrderedDict()
        self._lock = Lock()

    def _expire(self):
        now = monotonic()
        for key in list(self._items):
            if self._items[key].expires <= now:
                del self._items[key]

    def save(self, session, publication, snapshot: CompetitionSnapshot):
        payload = snapshot.model_dump_json().encode('utf-8')
        if len(payload) > min(self.max_bytes, 30 * 1024 * 1024):
            raise ValueError('Модель соревнования слишком большая.')
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._expire()
            for key, review in list(self._items.items()):
                if (review.session, review.publication) == (session, publication):
                    del self._items[key]
            while self._items and (
                len(self._items) >= self.max_count or
                sum(len(review.payload) for review in self._items.values()) + len(payload) > self.max_bytes
            ):
                self._items.popitem(last=False)
            self._items[token] = Review(session, publication, payload, monotonic() + self.ttl)
        return token

    def get(self, token, session, publication):
        with self._lock:
            self._expire()
            review = self._items.get(token)
            if review is None or (review.session, review.publication) != (session, publication):
                return None
        return CompetitionSnapshot.model_validate_json(review.payload)

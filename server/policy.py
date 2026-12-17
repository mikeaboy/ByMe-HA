"""Policy boundary for authenticated resident requests and owner confirmations."""
import secrets
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Action:
    resident: str
    entity: str
    operation: str


DIRECT = {"light.turn_on", "light.turn_off", "climate.turn_on", "climate.turn_off"}
SENSITIVE = {"lock.unlock", "lock.lock", "cover.open_cover", "cover.close_cover"}


class Policy:
    def __init__(self, allowed, subscriptions, call):
        self.allowed = set(allowed)
        self.subscriptions = set(subscriptions)
        self.call = call
        self.pending = {}
        self.lock = threading.Lock()

    def verify(self, action):
        if (action not in self.allowed or action.operation not in DIRECT | SENSITIVE or
                action.entity.partition(".")[0] != action.operation.partition(".")[0]):
            raise PermissionError

    def request(self, action):
        self.verify(action)
        if action.operation in DIRECT:
            return self.call(action)
        with self.lock:
            now = time.monotonic()
            self.pending = {k:v for k,v in self.pending.items() if v[1] > now}
            if len(self.pending) >= 32:
                raise PermissionError
            key = secrets.token_urlsafe(32)
            self.pending[key] = action, now + 60
            return {"confirmation_required": True}

    def owner_confirm(self, key, expected):
        with self.lock:
            action, until = self.pending.pop(key, (None, 0))
        if action != expected or time.monotonic() >= until:
            raise PermissionError
        self.verify(action)
        return self.call(action)

    def event_targets(self, entity, before, after):
        if before == after or before in (None, "unknown", "unavailable"):
            return []
        return [resident for resident, target, state in self.subscriptions
                if (entity, after) == (target, state)]

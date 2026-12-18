"""One loopback listener with immutable per-resident MCP bindings."""
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from types import MappingProxyType
from pathlib import Path
from typing import Callable

from . import mcp
from .bridge import Relay


@dataclass(frozen=True)
class Resident:
    key: str
    name: str
    route: str

    def __post_init__(self):
        if not re.fullmatch(r"nakul|[a-f0-9]{24}", self.key):
            raise ValueError("住戶識別格式錯誤")
        if not re.fullmatch(r"/mcp/[A-Za-z0-9_-]{43}", self.route):
            raise ValueError("MCP 路徑格式錯誤")

    @property
    def room(self):
        return "direct:" + self.key


DEMO = (Resident("nakul", "Nakul", "/mcp/" + "a"*43),
        Resident("b"*24, "Dot 測試戶", "/mcp/" + "b"*43))


@dataclass(frozen=True)
class Binding:
    guard: mcp.Guard
    path: Path
    archive: Path
    route: str
    transport: Callable


class Dispatch(mcp.Handler):
    def dispatch(self):
        listener = self.server
        binding = listener.routes.get(self.path.partition("?")[0])
        if binding is None:
            return self.response(404, {})
        self.server = binding
        try:
            if self.command == "GET":
                return super().do_GET()
            return super().do_POST()
        finally:
            self.server = listener

    do_GET = do_POST = dispatch


def build(stack, root, residents, transport):
    if not residents or len({r.key for r in residents}) != len(residents):
        raise ValueError("住戶識別重複或清單為空")
    if len({r.route for r in residents}) != len(residents):
        raise ValueError("MCP 路徑重複")
    routes, bindings = {}, {}
    for resident in residents:
        folder = root / resident.key
        folder.mkdir(mode=0o700, exist_ok=True)
        prefix = "" if resident.key == "nakul" else "/residents/" + resident.key
        guard = stack.enter_context(closing(mcp.Guard("https://byme.invalid", resident.route, folder, prefix)))
        path = folder / "session.sqlite"
        archive = folder / "history.sqlite"
        probe = mcp.Probe(path, transport, archive)
        with closing(probe.db):
            if guard.grant.get("end", 0) > time.time():
                probe.restore()
            else:
                probe.db.execute("DELETE FROM subs")
                probe.db.execute("DELETE FROM saved.renewals")
        binding = Binding(guard, path, archive, resident.route, transport)
        bindings[resident.key] = binding
        for path_name in (resident.route, guard.meta, guard.auth_meta,
                          *(prefix + "/" + op for op in ("register","authorize","approve","token"))):
            if path_name in routes:
                raise ValueError("授權路徑重複")
            routes[path_name] = binding
    listener = stack.enter_context(mcp.LimitedServer(("127.0.0.1", 0), Dispatch))
    listener.routes = MappingProxyType(routes)
    listener.bindings = MappingProxyType(bindings)
    first = bindings[residents[0].key]
    listener.guard, listener.route = first.guard, first.route
    return listener


def relay_loop(stop, store, key, binding):
    relay = Relay(store, binding.path, "direct:" + key, binding.transport, binding.archive)
    while not stop.wait(0.25):
        try:
            relay.tick(allow_send=binding.guard.grant.get("end", 0) > time.time()
                       and not binding.guard.stopped)
        except sqlite3.Error:
            if binding.guard.allow("relay_error", 1):
                binding.guard.log.warning("relay_storage_error")

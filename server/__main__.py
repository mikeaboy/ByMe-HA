"""Manual, loopback-only HA development service with synthetic resident."""
import os
import signal
import threading
from contextlib import ExitStack, closing
from pathlib import Path

from .bridge import Relay
from .ingress import panel
from . import Devices, make_server, mcp


def run(root, stop, ready=None, ingress=False):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    devices = Devices(root / "devices.sqlite")
    route = "/mcp/test"
    path = root / "session.sqlite"

    def offline(*args):
        raise OSError("external delivery disabled")

    with ExitStack() as stack:
        guard = stack.enter_context(closing(mcp.Guard("https://byme.invalid", route, root)))
        stack.enter_context(closing(mcp.Probe(path, offline).db))
        rpc = stack.enter_context(mcp.server(path, route, 0, offline, guard))
        sync = stack.enter_context(make_server(root / "messages.sqlite", devices,
                                              {"direct:codex":"Codex", "direct:nakul":"Nakul", "group:room":"共用客廳"}))
        listeners = [rpc, sync]
        if ingress:
            listeners.append(stack.enter_context(panel(rpc, sync)))
        for listener in listeners:
            worker = threading.Thread(target=listener.serve_forever, args=(0.05,))
            worker.start()
            stack.callback(worker.join)
            stack.callback(listener.shutdown)
        if ready:
            ready(rpc, sync, devices)
        print("ByMe 測試服務已啟動，僅限容器內部連線。", flush=True)
        relay = Relay(root / "messages.sqlite", path, "direct:nakul", offline)
        while not stop.wait(1):
            relay.tick()


if __name__ == "__main__":
    os.umask(0o077)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    run(Path("/data/byme-test"), stopped, ingress=True)

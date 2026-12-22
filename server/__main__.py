"""HA device sync, isolated demo residents and opt-in private subscriptions."""
import json
import os
import signal
import threading
from contextlib import ExitStack
from pathlib import Path

from .residents import DEMO, build, relay_loop
from .importer import install
from .ingress import panel
from . import Devices, make_server


def run(root, stop, ready=None, ingress=False, *, residents=DEMO, test_transport=None,
        imported_bundle=None):
    options = {}
    vault = None
    if ingress:
        from .vault import Vault
        options = json.loads(Path("/data/options.json").read_bytes())
        vault = Vault(Path("/data/resident-vault"), Path("/config/incoming"),
                      options.get("import_sha256"))
        if options.get("isolated_import_preview"):
            if imported_bundle is not None:
                raise ValueError("ambiguous migration source")
            imported_bundle = vault.load_approved()
            if imported_bundle is None:
                raise ValueError("no approved resident bundle")
    base = root
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if imported_bundle is not None:
        residents, _ = install(imported_bundle, root / "imported")
        root = root / "imported"
        binding_root = root / "residents"
        store = root / "messages.sqlite"
    else:
        root = root / "isolated-multi"
        root.mkdir(mode=0o700, exist_ok=True)
        binding_root = root
        store = root / "messages.sqlite"
    from .cleanup import removed_rooms
    removed = removed_rooms(store)
    residents = tuple(r for r in residents if r.room not in removed)
    devices = Devices(root / "devices.sqlite")
    rooms = {r.room: r.name for r in residents}
    rooms.update({"direct:codex":"Codex", "group:room":"共用客廳"})

    for room in removed:
        rooms.pop(room,None)

    def offline(*args):
        raise OSError("external delivery disabled")

    with ExitStack() as stack:
        rpc = build(stack, binding_root, residents, test_transport or offline)
        sync = stack.enter_context(make_server(store, devices, rooms))
        listeners = [rpc, sync]
        from .remote import test_host
        host = test_host(options, imported_bundle is not None)
        if host:
            from .subscriptions import Subscriptions
            links=Subscriptions(sync.directory,host)
            from .home_secrets import HomeSecrets
            from .home import Home
            credentials = None
            if options.get("home_token") or options.get("home_password"):
                sync.home_error = "請清空舊憑證並在 HA 撤銷舊權杖，重新啟動後再設定。"
            elif ingress and imported_bundle is None and options.get("home_owner_id"):
                try:
                    credentials = HomeSecrets("/data", options["home_owner_id"],
                                              options.get("home_tls_host") or "")
                except ValueError:
                    sync.home_error = "請檢查指定的 HA 使用者 ID 及 Core TLS 主機。"
            if credentials:
                home = Home(sync.directory, credentials)
                sync.directory.home = home
                watcher = threading.Thread(target=home.watch, args=(stop,), daemon=True)
                watcher.start()
                stack.callback(watcher.join, 2)
            stack.callback(links.close)
            listeners.append(stack.enter_context(make_server(store, devices, rooms, tunnel_host=host,directory=sync.directory)))
            push_worker=threading.Thread(target=listeners[-1].push.watch,args=(store,stop),daemon=True)
            push_worker.start()
            stack.callback(push_worker.join,6)
            stack.callback(stop.set)
        cleanup = None
        if ingress:
            from .cleanup import Cleanup
            cleanup = Cleanup(vault,base,rooms,imported_bundle is not None,options.get("cleanup_password"))
            cleanup.rpc = rpc
            cleanup.links = sync.directory.links
            cleanup.lock = sync.directory.lock
            listeners.append(stack.enter_context(panel(rpc, sync, vault=vault, devices=devices, host=host, cleanup=cleanup,
                                                       imported=imported_bundle is not None)))
        for listener in listeners:
            worker = threading.Thread(target=listener.serve_forever, args=(0.05,))
            worker.start()
            stack.callback(worker.join)
            stack.callback(listener.shutdown)
        for key, binding in rpc.bindings.items():
            worker = threading.Thread(target=relay_loop, args=(stop, store, key, binding, cleanup))
            worker.start()
            stack.callback(worker.join)
        stack.callback(stop.set)
        if ready:
            ready(rpc, sync, devices)
        stop.wait()


if __name__ == "__main__":
    os.umask(0o077)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    run(Path("/data/byme-test"), stopped, ingress=True)

"""Resident-scoped cleanup. Only the Supervisor Ingress panel can approve it."""
from contextlib import closing
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import time

from . import mcp
from .vault import package, verify, unpack


def replace(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def clear_room(db, room):
    db.execute("PRAGMA secure_delete=ON")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dispatch'").fetchone():
        db.execute("DELETE FROM dispatch WHERE id IN (SELECT id FROM messages WHERE room=?)",(room,))
    db.execute("DELETE FROM messages WHERE room=?",(room,))


def sanitized(files, key):
    # Keep profile, endpoint and the room definition. Rebuild only this archive.
    files = files.copy()
    prefix = key + "/"
    if prefix+"endpoint.json" not in files:
        raise ValueError("unknown resident")
    files[prefix+"grant.json"] = b'{"end":0}'
    with closing(mcp.Probe(":memory:", archive=":memory:").db) as fresh:
        files[prefix+"history.sqlite"] = fresh.serialize(name="saved")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(files["messages.sqlite"])
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone():
            raise ValueError("unexpected schema")
        with db:
            clear_room(db, "direct:"+key)
        db.execute("VACUUM")
        files["messages.sqlite"] = db.serialize()
    verify(files)
    return files


def scrub_import(vault, installed, key):
    from .importer import fingerprint
    with vault.lock:
        old = vault.load_approved()
        new = sanitized(old, key)
        blob = package(new, vault.public)
        if unpack(blob, vault.private) != new:
            raise ValueError("re-encryption failed")
        # Preview is stopped. Never edit an unrelated preview installation.
        if installed.exists():
            marker = installed / "import.json"
            folder = installed / "residents" / key
            store = installed / "messages.sqlite"
            if any(p.is_symlink() for p in (installed,marker,folder.parent,folder,store)):
                raise ValueError("unsafe path")
            manifest = json.loads(marker.read_bytes())
            expected = {"schema":1, "sha256":fingerprint(old)}
            pending = installed / "cleanup.pending"
            if pending.is_symlink():
                raise ValueError("unsafe marker")
            if pending.exists():
                progress = json.loads(pending.read_bytes())
                if manifest == progress["before"] and progress["after"] == expected:
                    replace(marker,json.dumps(expected).encode())
                    manifest = expected
            if manifest != expected or not store.is_file():
                raise ValueError("different installation")
            with closing(sqlite3.connect(store)) as db, db:
                clear_room(db, "direct:"+key)
            for name in ("session.sqlite","history.sqlite"):
                for suffix in ("","-wal","-shm","-journal"):
                    (folder/(name+suffix)).unlink(missing_ok=True)
            for name in ("audit.log","audit.log.1","audit.log.2","grant.tmp"):
                (folder/name).unlink(missing_ok=True)
            replace(folder/"grant.json", new[key+"/grant.json"])
            replace(folder/"history.sqlite",new[key+"/history.sqlite"])
            updated = {"schema":1,"sha256":fingerprint(new)}
            replace(pending,json.dumps({"before":expected,"after":updated}).encode())
        # The private pointer takes precedence over the read-only incoming file.
        # If interrupted, retry with the same selection before enabling preview.
        vault.save_clean(blob)
        if installed.exists():
            replace(marker,json.dumps(updated).encode())
            pending.unlink(missing_ok=True)


class Cleanup:
    def __init__(self, vault, root, rooms, imported, password=None):
        self.enabled = isinstance(password,str) and 16 <= len(password.strip()) <= 64
        self._digest = hashlib.sha256(password.encode()).digest() if self.enabled else None
        self.retry_at = 0
        self.vault, self.root, self.rooms, self.imported = vault,root,rooms,imported
        self.lock = threading.RLock()
        self.tickets = {}
        self.reset = set()

    def choices(self, files):
        options = {}
        if self.imported or not self.enabled:
            return options
        for room, name in self.rooms.items():
            if room.startswith("direct:"):
                options["test-"+room[7:]] = "測試私聊 · "+name+" · "+room[7:]
        if files:
            for path in sorted(files):
                if path.endswith("/endpoint.json"):
                    key = path.split("/")[0]
                    profile = json.loads(files.get(key+"/profile.json",b"{}"))
                    name = profile.get("name") or ("Nakul" if key=="nakul" else key)
                    options["import-"+key] = f"移轉副本 · {name} · {key}"
        return options

    def confirm(self, selection):
        with self.lock:
            files = self.vault.load_approved() if selection.startswith("import-") else None
            label = self.choices(files)[selection]
            self.tickets = {k:v for k,v in self.tickets.items() if v[0]>time.monotonic()}
            if len(self.tickets)>=32:
                self.tickets.clear()
            token = secrets.token_hex(24)
            self.tickets[token] = (time.monotonic()+120,selection,label)
            return token,label

    def execute(self, token, password):
        with self.lock:
            deadline,selection,label = self.tickets.pop(token)
            if not self.enabled or time.monotonic()<self.retry_at:
                raise PermissionError()
            if not secrets.compare_digest(self._digest,hashlib.sha256(password.encode()).digest()):
                self.retry_at = time.monotonic()+5
                raise PermissionError()
            if deadline<=time.monotonic() or self.imported:
                raise ValueError("expired")
            self.tickets.clear()
            kind,key = selection.split("-",1)
            if kind=="import":
                scrub_import(self.vault,self.root/"imported",key)
            else:
                root = self.root/"isolated-multi"
                with closing(sqlite3.connect(root/"messages.sqlite")) as db, db:
                    session = root/key/"session.sqlite"
                    if session.exists():
                        db.execute("ATTACH DATABASE ? AS session",(str(session),))
                    db.execute("BEGIN IMMEDIATE")
                    clear_room(db,"direct:"+key)
                    if session.exists():
                        db.execute("DELETE FROM session.inbox")
                self.reset.add(key)
            return label

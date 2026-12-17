"""Transfer a prepared, quiescent snapshot. Never mount a live user volume."""
import base64
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HEADER = b"ByMe-v08-snapshot-1"
ALLOWED = re.compile(r"groups\.json|(?:nakul|[a-f0-9]{24})/(?:profile\.json|grant\.json|endpoint\.json|notifications-[a-f0-9]{24}\.sqlite)")


def validate(relative):
    if not ALLOWED.fullmatch(relative):
        raise ValueError("unsupported entry")


def inspect_db(path):
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("integrity check")
        return {name:db.execute("SELECT count(*) FROM "+name).fetchone()[0]
                for name in ("direct", "notices", "work_journal", "renewals", "prefs")}


def pack(files, key):
    manifest = {}
    for relative, src in files.items():
        validate(relative)
        if not src.is_file() or src.is_symlink():
            raise ValueError("invalid source")
        if relative.endswith(".sqlite"):
            with closing(sqlite3.connect(src.absolute().as_uri()+"?mode=ro", uri=True)) as db:
                with closing(sqlite3.connect(":memory:")) as snapshot:
                    db.backup(snapshot)
                    data = snapshot.serialize()
            counts = inspect_db(src)
        else:
            data = src.read_bytes()
            json.loads(data)
            counts = {}
        manifest[relative] = dict(data=base64.b64encode(data).decode(), counts=counts,
                                  sha256=hashlib.sha256(data).hexdigest())
    if not manifest:
        raise ValueError("empty snapshot")
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, json.dumps(manifest).encode(), HEADER)


def restore(blob, key, dest):
    payload = AESGCM(key).decrypt(blob[:12], blob[12:], HEADER)
    files = json.loads(payload)
    dest.mkdir(mode=0o700, exist_ok=False)
    try:
        for relative, entry in files.items():
            validate(relative)
            target = dest / relative
            target.parent.mkdir(exist_ok=True, mode=0o700)
            with target.open("xb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(base64.b64decode(entry["data"], validate=True))
            if hashlib.sha256(target.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("content mismatch")
            if relative.endswith(".sqlite") and inspect_db(target) != entry["counts"]:
                raise ValueError("count mismatch")
        (dest / "VERIFIED").touch(mode=0o600, exist_ok=False)
    except Exception:
        # A failed import never gets a VERIFIED marker or replaces a live store.
        raise
    return len(files)

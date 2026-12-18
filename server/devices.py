"""One-use pairing for the isolated test service."""
import hashlib
import secrets
import sqlite3
import time
from contextlib import contextmanager


def digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


class Devices:
    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS invitations(code BLOB PRIMARY KEY, expires REAL);
                CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, fingerprint BLOB UNIQUE);
            """)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    def invite(self):
        code = secrets.token_urlsafe(32)
        with self.transaction() as db:
            db.execute("DELETE FROM invitations")
            db.execute("INSERT INTO invitations VALUES (?,?)", (digest(code), time.time()+180))
        return code

    def redeem(self, code):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("DELETE FROM invitations WHERE code=? AND expires>?",
                              (digest(code), time.time())).rowcount:
                return None
            device, token = secrets.token_hex(16), secrets.token_urlsafe(32)
            db.execute("INSERT INTO devices VALUES (?,?)", (device, digest(token)))
            return dict(device=device, token=token)

    def valid(self, token):
        with self.transaction() as db:
            return db.execute("SELECT 1 FROM devices WHERE fingerprint=?",
                              (digest(token),)).fetchone() is not None

    def logout(self, token):
        with self.transaction() as db:
            db.execute("DELETE FROM devices WHERE fingerprint=?", (digest(token),))

    def revoke(self, device):
        with self.transaction() as db:
            db.execute("DELETE FROM devices WHERE id=?", (device,))

    def ids(self):
        with self.transaction() as db:
            return [row[0] for row in db.execute("SELECT id FROM devices ORDER BY rowid DESC")]

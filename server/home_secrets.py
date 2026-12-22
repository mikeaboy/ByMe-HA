"""Automatic, authenticated storage for one HA connection."""
import os
import re
import secrets
import tempfile
import stat
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id


def endpoint(authority):
    pattern = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    host, sep, port = authority.partition(":")
    if (len(host) > 253 or not re.fullmatch(rf"{pattern}(?:\.{pattern})*", host)
            or sep and (not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port)>65535)):
        raise ValueError("Invalid Core host")
    return "wss://" + authority + "/api/websocket"


def verifier(salt):
    return Argon2id(salt=salt, length=32, iterations=3, lanes=1, memory_cost=65536)


def publish(path, data):
    # Hard link publishes a fully written file, without replacing an existing one.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".home-tmp-") as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_read(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                or info.st_uid != os.geteuid() or info.st_size > limit):
            raise PermissionError()
        return f.read(limit+1)


class HomeSecrets:
    def __init__(self, root, owner, authority):
        if not re.fullmatch("[0-9a-f]{32}", owner):
            raise ValueError()
        self.owner = owner
        self.url = endpoint(authority)
        self.key = Path(root) / "byme-home.key"
        self.path = Path(root) / "byme-home.enc"
        self.aad = ("ByMe-HA/v2|" + owner + "|" + self.url).encode()

    def empty(self):
        return not any(os.path.lexists(p) for p in (self.key, self.path))

    def create(self, token, password=None, confirm=None):
        if password is None and confirm is None:
            # Preserve the BHA2 layout for existing installations.
            password = confirm = secrets.token_hex(32)
        if (not self.empty() or password != confirm or password == token
                or not 16 <= len(password) <= 64 or not password.strip()
                or not re.fullmatch(r"[A-Za-z0-9._~-]{32,2048}", token)):
            raise ValueError()
        salt = secrets.token_bytes(16)
        check = verifier(salt).derive(password.encode())
        key = AESGCM.generate_key(bit_length=256)
        nonce = secrets.token_bytes(12)
        data = AESGCM(key).encrypt(nonce, salt + check + token.encode(), self.aad)
        publish(self.key, key)
        publish(self.path, b"BHA2" + nonce + data)

    def _read(self):
        key = private_read(self.key, 32)
        raw = private_read(self.path, 2128)
        if len(key) != 32 or not raw.startswith(b"BHA2") or len(raw)<112:
            raise ValueError()
        return AESGCM(key).decrypt(raw[4:16], raw[16:], self.aad)

    def verify(self, password):
        if not 16 <= len(password) <= 64:
            raise PermissionError()
        raw = self._read()
        verifier(raw[:16]).verify(password.encode(), raw[16:48])

    def token(self):
        return self._read()[48:].decode("ascii")

    def remove(self):
        self.key.unlink(missing_ok=True)
        self.path.unlink(missing_ok=True)

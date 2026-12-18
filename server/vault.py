"""Cold, authenticated restore. Never attach a real store to the test listeners."""
import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

LABEL = b"ByMe-HA-cold-restore-v1"
LIMIT = 64 * 1024 * 1024
OAEP = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=LABEL)


def write_new(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def package(files, public_der):
    public = serialization.load_der_public_key(public_der)
    if not isinstance(public, rsa.RSAPublicKey) or public.key_size != 3072:
        raise ValueError("recipient")
    key = AESGCM.generate_key(bit_length=256)
    header = LABEL + public.encrypt(key, OAEP)
    nonce = os.urandom(12)
    body = json.dumps({k:base64.b64encode(v).decode() for k,v in files.items()}).encode()
    data = header + nonce + AESGCM(key).encrypt(nonce, body, header)
    if len(data) > LIMIT:
        raise ValueError("size")
    return data


def unpack(data, private):
    if len(data)>LIMIT or not data.startswith(LABEL):
        raise ValueError("format")
    n = len(LABEL)+384
    key = private.decrypt(data[len(LABEL):n], OAEP)
    body = AESGCM(key).decrypt(data[n:n+12], data[n+12:], data[:n])
    return {name:base64.b64decode(value,validate=True) for name,value in json.loads(body).items()}


def database(raw):
    db = sqlite3.connect(":memory:")
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.deserialize(raw)
        db.execute("PRAGMA query_only=ON")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("database")
        return db
    except Exception:
        db.close()
        raise


def verify(files):
    keys = {name.split("/")[0] for name in files if name.endswith("/endpoint.json")}
    if len(keys)>128:
        raise ValueError("registry")
    allowed = {"messages.sqlite"}
    hosts, routes = set(), set()
    now = time.time()
    counts = dict(residents=len(keys), grants=0, subscriptions=0, notices=0, journal=0)
    for key in keys:
        if not re.fullmatch(r"nakul|[a-f0-9]{24}",key):
            raise ValueError("resident")
        prefix = key + "/"
        allowed.update(prefix+x for x in ("endpoint.json","profile.json","grant.json","history.sqlite","groups.json"))
        if key!="nakul" and json.loads(files[prefix+"profile.json"])["id"]!=key:
            raise ValueError("profile")
        cfg = json.loads(files[prefix+"endpoint.json"])
        if not re.fullmatch(r"/mcp/[a-zA-Z0-9_-]{43}",cfg["route"]) or not re.fullmatch(r"[a-zA-Z0-9.-]+",cfg["host"]):
            raise ValueError("endpoint")
        hosts.add(cfg["host"])
        routes.add(cfg["route"])
        grant = json.loads(files[prefix+"grant.json"])
        counts["grants"] += int(grant["end"]>now and bool(grant["r"]))
        with closing(database(files[prefix+"history.sqlite"])) as db:
            counts["subscriptions"] += int(db.execute("SELECT count(*) FROM renewals WHERE expires>?",(now,)).fetchone()[0]==1)
            counts["notices"] += db.execute("SELECT count(*) FROM notices").fetchone()[0]
            counts["journal"] += db.execute("SELECT count(*) FROM work_journal").fetchone()[0]
    if set(files)-allowed or len(hosts)!=int(bool(keys)) or len(routes)!=len(keys):
        raise ValueError("inventory")
    with closing(database(files["messages.sqlite"])) as db:
        for mid, room, state in db.execute("SELECT id,room,state FROM messages LEFT JOIN dispatch USING(id)"):
            if (room not in {"direct:"+k for k in keys} or state!="historical" or
                    not mid.startswith(("legacy:"+room+":","reply:"+room+":"))):
                raise ValueError("unsafe dispatch")
        counts["messages"] = db.execute("SELECT count(*) FROM messages").fetchone()[0]
    return counts


class Vault:
    def __init__(self, root, inbox, approved):
        self.root, self.inbox, self.approved = root, inbox, approved
        self.lock = threading.RLock()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = root/"recipient.pem"
        if not key.exists():
            if any(root.glob("*.sealed")):
                raise ValueError("missing recipient key")
            private = rsa.generate_private_key(public_exponent=65537,key_size=3072)
            write_new(key, private.private_bytes(serialization.Encoding.PEM,
                      serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        if key.is_symlink() or key.stat().st_mode & 0o077:
            raise PermissionError
        self.private = serialization.load_pem_private_key(key.read_bytes(),password=None)
        self.public = self.private.public_key().public_bytes(serialization.Encoding.DER,
                                                            serialization.PublicFormat.SubjectPublicKeyInfo)

    def save_clean(self, data):
        from .cleanup import replace
        pointer = self.root/(self.approved+".clean")
        old = pointer.read_text() if pointer.exists() else self.approved
        digest = hashlib.sha256(data).hexdigest()
        replace(self.root/(digest+".sealed"),data)
        replace(pointer,digest.encode())
        if old!=digest:
            (self.root/(old+".sealed")).unlink(missing_ok=True)

    def restore(self):
        files = self.load_approved()
        return verify(files) if files is not None else None

    def load_approved(self):
        if not self.approved:
            return None
        if not re.fullmatch("[a-f0-9]{64}",self.approved):
            raise ValueError("unapproved")
        with self.lock:
            pointer = self.root/(self.approved+".clean")
            if pointer.is_symlink():
                raise ValueError("invalid marker")
            clean = pointer.exists()
            digest = pointer.read_text() if clean else self.approved
            if not re.fullmatch("[a-f0-9]{64}",digest):
                raise ValueError("invalid digest")
            dest = self.root/(digest+".sealed")
            src = dest if clean or dest.exists() else self.inbox/dest.name
            if src.is_symlink() or not src.is_file() or src.stat().st_size>LIMIT:
                raise ValueError("invalid input")
            data = src.read_bytes()
            if hashlib.sha256(data).hexdigest()!=digest:
                raise ValueError("digest")
            files = unpack(data,self.private)
            if not clean and "nakul/endpoint.json" not in files:
                raise ValueError("missing original owner")
            verify(files)
            if src!=dest:
                write_new(dest,data)
            return files

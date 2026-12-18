"""One-use pairing for the isolated test service."""
import hashlib
import ipaddress
import secrets
import sqlite3
import time
from contextlib import contextmanager


def digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def pairing_ip(headers):
    """Advisory Cloudflare-reported address only, never an authorization signal."""
    values=headers.get_all("CF-Connecting-IP",[])
    if len(values)!=1 or "%" in values[0]:return None
    try:
        ip=ipaddress.ip_address(values[0].strip())
    except ValueError:return None
    if ip.version==6 and ip.ipv4_mapped:ip=ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast or ip.is_reserved:return None
    return str(ip)


def device_type(agent, browser=False):
    # Use only a general label. Do not retain the user agent or request an OS hostname.
    agent=agent.lower()
    if agent.startswith("byme-mac/"):return "Mac"
    for marker,label in (("ipad","iPad"),("iphone","iPhone"),("android","Android"),
                         ("windows","Windows"),("macintosh","Mac"),("linux","Linux")):
        if marker in agent:return label
    return "行動瀏覽器" if browser else ""


def label(value):
    value=value.strip()
    if len(value)>32 or not value.isprintable():raise ValueError("名稱與地點限 32 字以內")
    return value


class Devices:
    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS invitations(code BLOB PRIMARY KEY, expires REAL);
                CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, fingerprint BLOB UNIQUE);
            """)

            db.execute("BEGIN IMMEDIATE")
            for table,columns in (("devices",("name TEXT","place TEXT","paired_at INTEGER","kind TEXT","pair_ip TEXT")),
                                  ("invitations",("name TEXT","place TEXT"))):
                existing={r[1] for r in db.execute("PRAGMA table_info("+table+")")}
                for column in columns:
                    if column.split()[0] not in existing:
                        db.execute("ALTER TABLE "+table+" ADD COLUMN "+column)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    def invite(self,name="",place=""):
        code = secrets.token_urlsafe(32)
        with self.transaction() as db:
            db.execute("DELETE FROM invitations")
            db.execute("INSERT INTO invitations(code,expires,name,place) VALUES (?,?,?,?)", (digest(code), time.time()+180,label(name),label(place)))
        return code

    def redeem(self, code, kind="", pair_ip=None):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            record=db.execute("SELECT name,place FROM invitations WHERE code=? AND expires>?",
                              (digest(code), time.time())).fetchone()
            if not record:return None
            db.execute("DELETE FROM invitations WHERE code=?",(digest(code),))
            device, token = secrets.token_hex(16), secrets.token_urlsafe(32)
            db.execute("INSERT INTO devices(id,fingerprint,name,place,paired_at,kind,pair_ip) VALUES (?,?,?,?,?,?,?)",
                       (device,digest(token),record[0],record[1],int(time.time()),kind,pair_ip))
            return dict(device=device, token=token)

    def valid(self, token, kind=""):
        with self.transaction() as db:
            row=db.execute("SELECT kind FROM devices WHERE fingerprint=?",(digest(token),)).fetchone()
            if row and not row[0] and kind:
                db.execute("UPDATE devices SET kind=? WHERE fingerprint=? AND coalesce(kind,'')=''",(kind,digest(token)))
            return row is not None

    def describe(self,device,name,place):
        with self.transaction() as db:
            return bool(db.execute("UPDATE devices SET name=?,place=? WHERE id=?",
                                   (label(name),label(place),device)).rowcount)

    def paired(self):
        with self.transaction() as db:
            return db.execute("""SELECT id,coalesce(name,''),coalesce(place,''),paired_at,coalesce(kind,''),pair_ip
                FROM devices ORDER BY rowid DESC""").fetchall()

    def logout(self, token):
        with self.transaction() as db:
            db.execute("DELETE FROM devices WHERE fingerprint=?", (digest(token),))

    def revoke(self, device):
        with self.transaction() as db:
            db.execute("DELETE FROM devices WHERE id=?", (device,))

    def ids(self):
        with self.transaction() as db:
            return [row[0] for row in db.execute("SELECT id FROM devices ORDER BY rowid DESC")]

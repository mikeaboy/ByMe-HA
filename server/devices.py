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


def pairing_location(headers):
    """Use only the visitor network reported for this pairing. No external lookup."""
    if not pairing_ip(headers):return None
    def field(key):
        values=headers.get_all(key,[])
        if len(values)!=1:return ""
        try:value=values[0].strip().encode("latin1").decode("utf8")
        except UnicodeError:return ""
        return value if len(value)<=64 and value.isprintable() else ""
    country=field("CF-IPCountry").upper()
    if not (country.isascii() and country.isalpha() and len(country)==2) or country=="XX":return None
    names={"TW":"台灣","JP":"日本","US":"美國","HK":"香港","SG":"新加坡","KR":"韓國","CN":"中國"}
    parts=[names.get(country,country)]
    for part in (field("CF-Region"),field("CF-IPCity")):
        if part and part not in parts:parts.append(part)
    return " · ".join(parts)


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
                CREATE TABLE IF NOT EXISTS push_identity(pem BLOB);
                CREATE TABLE IF NOT EXISTS invitations(code BLOB PRIMARY KEY, expires REAL);
                CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, fingerprint BLOB UNIQUE);
            """)

            db.execute("BEGIN IMMEDIATE")
            for table,columns in (("devices",("name TEXT","place TEXT","paired_at INTEGER","kind TEXT","pair_ip TEXT","pair_location TEXT","readonly INTEGER DEFAULT 0","push_url TEXT")),
                                  ("invitations",("name TEXT","place TEXT","readonly INTEGER DEFAULT 0"))):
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

    @staticmethod
    def uses_accounts(db):
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='home_account'").fetchone()
                    and db.execute("SELECT 1 FROM home_account").fetchone())

    def invite(self,name="",place="",readonly=False):
        code = secrets.token_urlsafe(32)
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.uses_accounts(db):raise ValueError("請改用 ByMe 帳號登入")
            db.execute("DELETE FROM invitations")
            db.execute("INSERT INTO invitations(code,expires,name,place,readonly) VALUES (?,?,?,?,?)", (digest(code), time.time()+180,label(name),label(place),int(readonly)))
        return code

    def redeem(self, code, kind="", pair_ip=None, pair_location=None):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.uses_accounts(db):return None
            record=db.execute("SELECT name,place,readonly FROM invitations WHERE code=? AND expires>?",
                              (digest(code), time.time())).fetchone()
            if not record:return None
            db.execute("DELETE FROM invitations WHERE code=?",(digest(code),))
            device, token = secrets.token_hex(16), secrets.token_urlsafe(32)
            db.execute("INSERT INTO devices(id,fingerprint,name,place,paired_at,kind,pair_ip,pair_location,readonly) VALUES (?,?,?,?,?,?,?,?,?)",
                       (device,digest(token),record[0],record[1],int(time.time()),kind,pair_ip,pair_location if pair_ip else None,record[2]))
            return dict(device=device, token=token)

    def valid(self, token, kind=""):
        with self.transaction() as db:
            if self.uses_accounts(db):
                expired=db.execute("""SELECT session FROM account_links JOIN member_sessions ON key=session
                                      WHERE fingerprint=? AND expires<=?""",(digest(token),time.time())).fetchone()
                if expired:db.execute("DELETE FROM member_sessions WHERE key=?",(expired[0],))
            row=db.execute("SELECT kind FROM devices WHERE fingerprint=?",(digest(token),)).fetchone()
            if row and not row[0] and kind:
                db.execute("UPDATE devices SET kind=? WHERE fingerprint=? AND coalesce(kind,'')=''",(kind,digest(token)))
            return row is not None

    def access(self,token):
        with self.transaction() as db:
            row=db.execute("SELECT readonly,push_url IS NOT NULL FROM devices WHERE fingerprint=?",(digest(token),)).fetchone()
            return tuple(map(bool,row)) if row else (True,False)

    def readonly(self,device,value=None):
        with self.transaction() as db:
            if value is not None:db.execute("UPDATE devices SET readonly=? WHERE id=?",(int(value),device))
            row=db.execute("SELECT readonly FROM devices WHERE id=?",(device,)).fetchone()
            return bool(row and row[0])

    def push(self,token,url):
        with self.transaction() as db:
            db.execute("UPDATE devices SET push_url=? WHERE fingerprint=?",(url,digest(token)))

    def describe(self,device,name,place):
        with self.transaction() as db:
            return bool(db.execute("UPDATE devices SET name=?,place=? WHERE id=?",
                                   (label(name),label(place),device)).rowcount)

    def own_pairing(self,token):
        with self.transaction() as db:
            row=db.execute("""SELECT name,kind,paired_at,pair_ip,pair_location
                FROM devices WHERE fingerprint=?""",(digest(token),)).fetchone()
            if not row:return None
            name,kind,stamp,ip,location=row
            return dict(name=name or kind or "未命名裝置",at=stamp,ip=ip,location=location)

    def paired(self):
        with self.transaction() as db:
            return db.execute("""SELECT id,coalesce(name,''),coalesce(place,''),paired_at,coalesce(kind,''),pair_ip,pair_location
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

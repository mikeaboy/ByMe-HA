"""Account enrollment. Passwords are set only by the person activating an account."""
import re
import secrets
import time
from .members import clean, uid, digest


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS signup_policy(id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER);
        INSERT OR IGNORE INTO signup_policy VALUES(1,0);
        CREATE TABLE IF NOT EXISTS signup_requests(id TEXT PRIMARY KEY,name TEXT UNIQUE,created REAL);
        CREATE TABLE IF NOT EXISTS signup_links(id TEXT PRIMARY KEY,code BLOB UNIQUE,role TEXT,expires REAL);
    """)


def enabled(db):
    return bool(db.execute("SELECT enabled FROM signup_policy").fetchone()[0] and
                db.execute("SELECT 1 FROM home_account").fetchone())


def manage(members,token,data):
    op=data["action"]
    with members.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        now=time.time()
        if op=="policy":
            return dict(enabled=enabled(db),accounts=bool(db.execute("SELECT 1 FROM home_account").fetchone()))
        if op=="apply":
            if not enabled(db):raise PermissionError()
            name=clean(data.get("name",""))
            db.execute("DELETE FROM signup_requests WHERE created<?",(now-7*86400,))
            if db.execute("SELECT count(*) FROM signup_requests").fetchone()[0]>=100:
                raise ValueError("申請已滿，請聯絡屋主")
            db.execute("""INSERT OR IGNORE INTO signup_requests SELECT ?,?,?
                WHERE NOT EXISTS(SELECT 1 FROM members WHERE login=?)""",(uid(),name,now,name))
            return dict(ok=True)
        if not token or not token.isascii() or not db.execute("""SELECT 1 FROM account_links a
            JOIN devices d USING(fingerprint) JOIN member_sessions s ON s.key=a.session
            JOIN members m ON m.id=s.person JOIN home_account h ON h.owner=m.id
            WHERE s.key=? AND s.expires>? AND m.active=1 AND m.role='owner' AND d.readonly=0""",
            (digest(token),now)).fetchone():raise PermissionError()
        role=data.get("role","friend")
        if role not in ("family","friend"):raise ValueError("身分無效")
        target=data.get("target","")
        db.execute("DELETE FROM signup_links WHERE expires<=?",(now,))
        db.execute("DELETE FROM signup_requests WHERE created<?",(now-7*86400,))
        if op=="admin":
            return dict(enabled=enabled(db),
                requests=[dict(id=k,name=n) for k,n in db.execute("SELECT id,name FROM signup_requests ORDER BY created")],
                links=[dict(id=k,role=r,expires=e) for k,r,e in db.execute("SELECT id,role,expires FROM signup_links")],
                users=[dict(id=k,name=n,role=r,active=bool(a),ready=bool(v)) for k,n,r,a,v in db.execute(
                    "SELECT id,login,role,active,verifier IS NOT NULL FROM members ORDER BY rowid")])
        if op=="set_policy":
            if data.get("enabled") not in ("0","1"):raise ValueError()
            db.execute("UPDATE signup_policy SET enabled=?",(int(data["enabled"]),))
        elif op=="invite":
            code=secrets.token_urlsafe(32)
            db.execute("INSERT INTO signup_links VALUES(?,?,?,?)",(uid(),digest(code),role,now+3600))
            return dict(code=code)
        elif op=="cancel_invite":
            db.execute("DELETE FROM signup_links WHERE id=?",(target,))
        elif op in ("approve","reject"):
            row=db.execute("SELECT name FROM signup_requests WHERE id=?",(target,)).fetchone()
            if not row:raise ValueError("申請已處理或過期")
            db.execute("DELETE FROM signup_requests WHERE id=?",(target,))
            if op=="approve":
                code=secrets.token_urlsafe(32)
                if not db.execute("""INSERT OR IGNORE INTO members(id,login,role,active,ticket,until)
                    VALUES(?,?,?,1,?,?)""",(uid(),row[0],role,digest(code),now+3600)).rowcount:
                    raise ValueError("名稱已使用")
                return dict(name=row[0],code=code)
        elif op in ("disable","enable","reissue","set_role"):
            row=db.execute("SELECT role,active FROM members WHERE id=? AND role!='owner'",(target,)).fetchone()
            if not row:raise ValueError("請選擇其他帳號")
            if op=="reissue":
                if not row[1]:raise ValueError("請先恢復帳號")
                code=secrets.token_urlsafe(32)
                db.execute("""UPDATE members SET ticket=?,until=?,verifier=NULL,salt=NULL,failures=0,retry=0
                          WHERE id=?""",(digest(code),now+3600,target))
            elif op=="set_role":
                if row[0]==role:return dict(ok=True)
                db.execute("""UPDATE members SET role=?,ticket=NULL,joined=(SELECT coalesce(max(seq),0)
                              FROM member_posts) WHERE id=?""",(role,target))
            else:
                active=int(op=="enable")
                if row[1]==active:return dict(ok=True)
                db.execute("""UPDATE members SET active=?,ticket=NULL,joined=(SELECT coalesce(max(seq),0)
                              FROM member_posts) WHERE id=?""",(active,target))
            db.execute("DELETE FROM member_codes WHERE person=?",(target,))
            db.execute("DELETE FROM member_sessions WHERE person=?",(target,))
            if op=="reissue":return dict(code=code)
        else:raise ValueError("操作無效")
        return dict(ok=True)


def register(members,data):
    from .members import _login
    import hashlib
    try:name=clean(data.get("name",""))
    except ValueError:return None
    password=data.get("password","")
    code=data.get("ticket","").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}",code) or not 8<=len(password)<=128:return None
    if not _login.acquire(False):return None
    try:
        with members.transaction() as db:
            lookup="SELECT role FROM signup_links WHERE code=? AND expires>?"
            if not db.execute(lookup,(digest(code),time.time())).fetchone():return None
            salt=secrets.token_bytes(16)
            verifier=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000)
            db.execute("BEGIN IMMEDIATE")
            now=time.time()
            row=db.execute(lookup,(digest(code),now)).fetchone()
            if not row:return None
            person=uid()
            if not db.execute("""INSERT OR IGNORE INTO members(id,login,role,active,salt,verifier,joined)
                       VALUES(?,?,?,1,?,?,(SELECT coalesce(max(seq),0) FROM member_posts))""",
                       (person,name,row[0],salt,verifier)).rowcount:return None
            db.execute("DELETE FROM signup_links WHERE code=?",(digest(code),))
            db.execute("DELETE FROM signup_requests WHERE name=?",(name,))
            token=secrets.token_urlsafe(32)
            db.execute("INSERT INTO member_sessions VALUES(?,?,?)",(digest(token),person,now+30*86400))
            return token
    finally:
        _login.release()

"""Human accounts. Member credentials never enter the legacy device store."""
import hashlib
import hmac
import secrets
import threading
import time
from uuid import uuid4

from .devices import digest

ROLES = {"owner": "屋主", "family": "家人", "friend": "朋友"}
_login = threading.BoundedSemaphore(2)


def uid():
    return uuid4().hex


def clean(value, size=32):
    value = value.strip()
    if not value or not (value.replace("\n","") if size==1000 else value).isprintable() or len(value) > size:
        raise ValueError("請檢查字數或不可顯示的字元")
    return value


class Members:
    def __init__(self, devices):
        self.transaction = devices.transaction
        with self.transaction() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS member_site(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                server_id TEXT UNIQUE, lounge TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, login TEXT UNIQUE,
                role TEXT CHECK(role IN ('owner','family','friend')), active INTEGER,
                salt BLOB, verifier BLOB, ticket BLOB UNIQUE, until INTEGER,
                failures INTEGER DEFAULT 0, retry INTEGER DEFAULT 0, joined INTEGER);
            CREATE UNIQUE INDEX IF NOT EXISTS one_owner ON members(role) WHERE role='owner';
            CREATE TABLE IF NOT EXISTS member_sessions(key BLOB PRIMARY KEY, person TEXT, expires INTEGER);
            CREATE TABLE IF NOT EXISTS member_codes(key BLOB PRIMARY KEY, person TEXT UNIQUE, expires INTEGER);
            CREATE TABLE IF NOT EXISTS member_posts(seq INTEGER PRIMARY KEY, room TEXT,
                author TEXT, body TEXT, created INTEGER);
            CREATE INDEX IF NOT EXISTS member_history ON member_posts(room,seq);
            """)
            from .accounts import install
            install(db)
            db.execute("INSERT OR IGNORE INTO member_site VALUES(1,?,?)", (uid(),uid()))

    def roster(self):
        with self.transaction() as db:
            return db.execute("SELECT id,login,role,active,verifier IS NOT NULL FROM members ORDER BY rowid").fetchall()

    def manage(self, op, target):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if op in ROLES:
                name = clean(target)
                owner = db.execute("SELECT verifier FROM members WHERE role='owner'").fetchone()
                if (op == 'owner' and owner) or (op != 'owner' and not (owner and owner[0])):
                    raise ValueError("請先確認屋主啟用狀態")
                target = uid()
                if not db.execute("INSERT OR IGNORE INTO members(id,login,role,active) VALUES(?,?,?,1)",
                                  (target,name,op)).rowcount:
                    raise ValueError("名稱已使用")
            row = db.execute("SELECT role,active FROM members WHERE id=?", (target,)).fetchone()
            if not row:
                raise ValueError("找不到帳號")
            db.execute("DELETE FROM member_sessions WHERE person=?", (target,))
            db.execute("DELETE FROM member_codes WHERE person=?", (target,))
            if op in ('tofamily','tofriend') and row[0] != 'owner' and row[0] != op[2:]:
                db.execute("""UPDATE members SET role=?,joined=(SELECT coalesce(max(seq),0)
                              FROM member_posts),ticket=NULL WHERE id=?""",(op[2:],target))
                return "已切換身分並撤銷登入。若尚未啟用，請重新發碼。"
            if op == 'stop'  and row[0] != 'owner':
                db.execute("UPDATE members SET active=0,ticket=NULL WHERE id=?", (target,))
                return "已停用並撤銷登入"
            if op == 'resume' and not row[1]:
                db.execute("UPDATE members SET active=1,joined=(SELECT coalesce(max(seq),0) FROM member_posts) WHERE id=?", (target,))
                return "已恢復，尚未啟用者請重新發碼"
            if (op not in ROLES and op != 'reset') or not row[1]:
                raise ValueError("無法執行")
            ticket = secrets.token_urlsafe(32)
            db.execute("""UPDATE members SET ticket=?,until=?,salt=NULL,verifier=NULL,
                       failures=0,retry=0 WHERE id=?""",(digest(ticket),time.time()+3600,target))
            return "一次性啟用碼（1 小時內使用，請私下交付） "+ticket

    def login(self, name, password, ticket=""):
        if not 8 <= len(password) <= 128 or not _login.acquire(False):
            return None
        try:
            with self.transaction() as db:
                now = time.time()
                row = db.execute("""SELECT id,salt,verifier,ticket,until,retry FROM members
                                    WHERE login=? AND active=1""",(name.strip(),)).fetchone()
                if row and ticket:
                    if not row[3] or row[4] <= now or not hmac.compare_digest(row[3],digest(ticket)):
                        return None
                elif row and row[5] > now:
                    return None
                salt = (row and row[1]) or secrets.token_bytes(16)
                key = hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000)
                if not row:
                    return None
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("""SELECT id,salt,verifier,ticket,until,retry FROM members
                                        WHERE id=? AND active=1""",(row[0],)).fetchone()
                if current != row:
                    return None
                now = time.time()
                if ticket and row[4] > now:
                    db.execute("""UPDATE members SET verifier=?,salt=?,ticket=NULL,
                               joined=coalesce(joined,(SELECT coalesce(max(seq),0) FROM member_posts))
                               WHERE id=?""",(key,salt,row[0]))
                elif not row[2] or not hmac.compare_digest(row[2],key):
                    db.execute("""UPDATE members SET failures=failures+1,
                               retry=CASE WHEN failures>=4 THEN ? ELSE 0 END WHERE id=?""",(now+60,row[0]))
                    return None
                token = secrets.token_urlsafe(32)
                db.execute("UPDATE members SET failures=0,retry=0 WHERE id=?",(row[0],))
                db.execute("DELETE FROM member_sessions WHERE expires<=?",(now,))
                db.execute("INSERT INTO member_sessions VALUES(?,?,?)",(digest(token),row[0],now+86400*30))
                return token
        finally:
            _login.release()

    def redeem(self, code):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT person FROM member_codes c JOIN members m ON c.person=m.id
                              WHERE c.key=? AND c.expires>? AND m.active=1 AND m.verifier IS NOT NULL""",
                             (digest(code),time.time())).fetchone()
            if not row:
                return None
            db.execute("DELETE FROM member_codes WHERE person=?",row)
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO member_sessions VALUES(?,?,?)",(digest(token),row[0],time.time()+86400*30))
            return token

    def visit(self, token, room="", message="", action="read", identity=""):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE" if action != "read" else "BEGIN")
            user = db.execute("""SELECT m.id,login,role,joined FROM members m JOIN member_sessions s
                              ON m.id=s.person WHERE s.key=? AND s.expires>? AND active=1""",
                              (digest(token),time.time())).fetchone()
            if not user:
                return None
            me,name,role,joined = user
            if identity and identity != me:
                return None
            if action == 'code':
                code = secrets.token_urlsafe(32)
                db.execute("INSERT OR REPLACE INTO member_codes VALUES(?,?,?)",(digest(code),me,time.time()+180))
                return dict(code=code)
            if action in ('logout','logoutAll'):
                if action == 'logout':
                    db.execute("DELETE FROM member_sessions WHERE key=?",(digest(token),))
                else:
                    db.execute("DELETE FROM member_sessions WHERE person=?",(me,))
                    db.execute("DELETE FROM member_codes WHERE person=?",(me,))
                return {}
            lounge = db.execute("SELECT lounge FROM member_site").fetchone()[0]
            choices = {me:"私人筆記"}
            if role != 'friend':
                choices[lounge] = "家庭客廳"
            for other,label,kind in db.execute("""SELECT id,login,role FROM members
                    WHERE active=1 AND verifier IS NOT NULL AND id<>? ORDER BY login""",(me,)):
                if 'owner' in (role,kind) or role == kind == 'family':
                    choices[other] = "私訊 · "+label+"（"+ROLES[kind]+"）"
            if action=="chats":
                items=[]
                for other in choices:
                    target=lounge if other==lounge else ".".join(sorted((other,me)))
                    posts=db.execute("""SELECT p.seq,m.login,p.author=?,p.body,p.created FROM member_posts p
                       JOIN members m ON m.id=p.author WHERE room=? AND seq>? ORDER BY seq DESC LIMIT 80""",
                       (me,target,joined if other==lounge else 0)).fetchall()
                    items.extend(dict(seq=seq,room="human:"+other,speaker=sender,mine=bool(mine),body=text,at=stamp)
                                 for seq,sender,mine,text,stamp in posts)
                return dict(identity=me,name=name,role=ROLES[role],rooms={"human:"+k:v for k,v in choices.items()},
                            posts=sorted(items,key=lambda p:p["seq"]))
            room = room or me
            if room not in choices:
                raise ValueError("無權限")
            key = lounge if room == lounge else ".".join(sorted((room,me)))
            if action == 'send':
                db.execute("INSERT INTO member_posts(room,author,body,created) VALUES(?,?,?,?)",
                           (key,me,clean(message,1000),int(time.time())))
            posts = db.execute("""SELECT m.login,p.author=?,p.body,p.created FROM member_posts p
                               JOIN members m ON p.author=m.id WHERE room=? AND seq>?
                               ORDER BY seq DESC LIMIT 80""",(me,key,joined if room==lounge else 0)).fetchall()
            return dict(identity=me,name=name, role=ROLES[role], rooms=choices, room=room, posts=posts[::-1])

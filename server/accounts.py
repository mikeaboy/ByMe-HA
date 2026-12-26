"""Unified sign-in. Only a fresh owner authentication can open the original home."""
import json
import re
import time
from http.cookies import SimpleCookie, CookieError
from .devices import digest,device_type,pairing_ip,pairing_location
from .members import ROLES,uid


def install(db):
    from . import registration
    registration.install(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS home_account(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner TEXT UNIQUE NOT NULL);
    CREATE TABLE IF NOT EXISTS account_links(
        fingerprint BLOB PRIMARY KEY, session BLOB UNIQUE NOT NULL, legacy INTEGER NOT NULL);
    CREATE TRIGGER IF NOT EXISTS end_account AFTER DELETE ON member_sessions BEGIN
      DELETE FROM devices WHERE fingerprint IN
        (SELECT fingerprint FROM account_links WHERE session=old.key AND legacy=0);
      DELETE FROM account_links WHERE session=old.key;
    END;
    CREATE TRIGGER IF NOT EXISTS end_device AFTER DELETE ON devices BEGIN
      DELETE FROM member_sessions WHERE key IN
        (SELECT session FROM account_links WHERE fingerprint=old.fingerprint);
      DELETE FROM account_links WHERE fingerprint=old.fingerprint;
    END;
    """)


def identity(members,token):
    with members.transaction() as db:
        row=db.execute("""SELECT login,role,legacy FROM account_links a JOIN member_sessions s
            ON s.key=a.session JOIN members m ON m.id=s.person JOIN devices d USING(fingerprint)
            WHERE a.fingerprint=? AND s.expires>? AND m.active=1 AND d.readonly=0""",
            (digest(token),time.time())).fetchone()
        if row:return dict(name=row[0],role=ROLES[row[1]],legacy=bool(row[2]))


def bind(members,issued,existing,req,browser):
    # Preserve the paired credential and therefore existing CLI ownership.
    with members.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        key=digest(issued)
        row=db.execute("""SELECT login,role,person FROM member_sessions s JOIN members m ON s.person=m.id
            WHERE key=? AND active=1 AND expires>?""",(key,time.time())).fetchone()
        if not row:return None
        name,role,person=row
        if role!='owner':
            return dict(name=name,role=ROLES[role],home=False)
        prior=db.execute("""SELECT d.fingerprint,d.readonly,a.legacy FROM devices d
            LEFT JOIN account_links a USING(fingerprint) WHERE d.fingerprint=?""",
            (digest(existing),)).fetchone() if existing else None
        if prior and prior[1]:
            db.execute("DELETE FROM member_sessions WHERE key=?",(key,))
            return None
        db.execute("INSERT OR IGNORE INTO home_account VALUES(1,?)",(person,))
        if db.execute("SELECT owner FROM home_account").fetchone()[0]!=person:
            db.execute("DELETE FROM member_sessions WHERE key=?",(key,))
            return None
        if prior:
            fingerprint=prior[0]
            legacy=1 if prior[2] is None else prior[2]
            old=db.execute("SELECT session FROM account_links WHERE fingerprint=?",(fingerprint,)).fetchone()
            db.execute("DELETE FROM account_links WHERE fingerprint=?",(fingerprint,))
            if old:db.execute("DELETE FROM member_sessions WHERE key=?",old)
        else:
            fingerprint=key
            legacy=0
            db.execute("""INSERT INTO devices(id,fingerprint,name,kind,paired_at,pair_ip,pair_location)
                VALUES(?,?,?,?,?,?,?)""",(uid(),key,name,device_type(req.headers.get("User-Agent",""),browser),
                int(time.time()),pairing_ip(req.headers),pairing_location(req.headers)))
        db.execute("INSERT INTO account_links VALUES(?,?,?)",(fingerprint,key,legacy))
        return dict(name=name,role=ROLES[role],home=True,reused=bool(prior))


def serve(req,members,host):
    if req.command!="POST" or int(req.headers["Content-Length"])>4096:return req.respond(400,{})
    browser=req.headers.get_all("Origin")==["https://"+host]
    if not browser and (req.headers.get_all("Origin") or req.headers.get("X-ByMe-Client")!="desktop" or req.headers.get("Cookie")):
        return req.respond(403,{})
    if browser and req.headers.get("Authorization"):return req.respond(403,{})
    if len(req.headers.get_all("Authorization",[]))>1:return req.respond(400,{})
    cookies=SimpleCookie()
    try:
        cookies.load(req.headers.get("Cookie",""))
        body=json.loads(req.rfile.read(int(req.headers["Content-Length"])))
    except (CookieError,ValueError):return req.respond(400,{})
    if not isinstance(body,dict) or not all(isinstance(v,str) for v in body.values()):
        return req.respond(400,{})
    def cookie(name):
        return cookies[name].value if name in cookies else ""
    bearer=req.headers.get("Authorization","").removeprefix("Bearer ")
    existing=cookie("__Host-byme-device") if browser else bearer
    if existing and not re.fullmatch(r"[A-Za-z0-9_-]{43}",existing):return req.respond(400,{})
    action=body.get("action")
    from . import registration
    if browser and existing and action not in ("policy","apply","login","register","redeem","logout"):
        from .member_web import members_device_valid
        if members_device_valid(members,existing) and not linked(members,existing,cookie("__Host-byme-member")):
            return req.respond(401,{})
    if action in ("policy","apply","admin","invite","cancel_invite","set_policy","approve","reject",
                  "disable","enable","reissue","set_role"):
        try:
            value=registration.manage(members,cookie("__Host-byme-member") if browser else bearer,body)
        except PermissionError:return req.respond(403,{})
        except ValueError as exc:return req.respond(400,{"error":str(exc)})
        return req.respond(200,value)
    if action in ("read","send","logout","code","chats"):
        token=cookie("__Host-byme-member") if browser else bearer
        if not token or not token.isascii():return req.respond(401,{})
        try:
            value=members.visit(token,body.get("room",""),body.get("message",""),action,body.get("identity",""))
        except ValueError:
            return req.respond(400,{})
        if value is None:return req.respond(401,{})
        return req.respond(200,value,member="" if browser and action=="logout" else None)
    if action=="redeem":
        code=body.get("code","").strip()
        if existing or not re.fullmatch(r"[A-Za-z0-9_-]{43}",code):return req.respond(400,{})
        issued=members.redeem(code)
        if not issued:return req.respond(401,{})
        if browser:return req.respond(200,{"home":False},member=issued)
        return req.respond(200,dict(home=False,token=issued))
    if action not in ("login","register"):return req.respond(400,{})
    ticket=body.get("ticket","").strip()
    if ticket and not re.fullmatch(r"[A-Za-z0-9_-]{43}",ticket):return req.respond(400,{})
    if existing:
        with members.transaction() as db:
            prior=db.execute("SELECT readonly FROM devices WHERE fingerprint=?",(digest(existing),)).fetchone()
            if prior and (prior[0] or not db.execute("SELECT 1 FROM members WHERE role='owner' AND login=?",(body.get("name","").strip(),)).fetchone()):
                return req.respond(409,{})
    if action=="register" and existing and prior:return req.respond(409,{})
    issued=(registration.register(members,body) if action=="register" else
            members.login(body.get("name",""),body.get("password",""),ticket))
    if not issued:return req.respond(401,{})
    profile=bind(members,issued,existing,req,browser)
    if not profile:return req.respond(403,{})
    if browser:
        return req.respond(200,profile,member=issued,
            session=issued if profile["home"] and not profile["reused"] else None)
    return req.respond(200,dict(profile,token=issued))


def linked(members,device,token):
    if not device.isascii() or not token.isascii():return False
    with members.transaction() as db:
        return bool(db.execute("""SELECT 1 FROM account_links a JOIN devices d USING(fingerprint)
             JOIN member_sessions s ON s.key=a.session WHERE a.fingerprint=? AND a.session=?
             AND d.readonly=0 AND s.expires>?""",(digest(device),digest(token),time.time())).fetchone())

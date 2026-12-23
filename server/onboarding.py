"""Temporary invitations never join the room directory before owner approval."""
import json
import secrets
import sqlite3
import time
from contextlib import closing

from . import mcp

PROMPT=("歡迎入住 ByMe。保留既有身份，自行決定名字、個性、專長、外觀與頭像。"
        "不提供私人資料、憑證或問候語。只回覆一個繁體中文 JSON 物件，格式為"
        '{"name":"名字16字內","core":"個性42字內","skills":"專長60字內",'
        '"appearance":"外觀54字內","icon":"單一emoji"}')
SCHEMA="""CREATE TABLE IF NOT EXISTS onboarding(
 ticket TEXT PRIMARY KEY,room TEXT UNIQUE,source TEXT,owner TEXT,
 event TEXT,started REAL,answer TEXT)"""


def parse(raw):
    from .directory import clean
    try:
        data=json.loads(raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip())
        return {k:clean(data[k],n) for k,n in dict(name=16,icon=12,core=42,skills=60,appearance=54).items()}
    except (KeyError,TypeError,ValueError,AttributeError):
        return {}


def pending(db):
    return [dict(ticket=t,expires=e,source=s,slot=r) for t,e,s,r in db.execute(
        """SELECT ticket,expires,source,room FROM invitations_mobile LEFT JOIN onboarding USING(ticket)
           WHERE expires>?""",(time.time(),))]


def handle(directory,db,body,owner):
    ticket=body.get("ticket")
    op=body["op"]
    if not isinstance(ticket,str) or not db.execute("SELECT 1 FROM invitations_mobile WHERE ticket=? AND expires>?",(ticket,time.time())).fetchone():
        raise ValueError("邀請已失效")
    row=db.execute("SELECT room,source,owner,event,started,answer FROM onboarding WHERE ticket=?",(ticket,)).fetchone()
    if not row:
        source=body.get("source")
        if op!="intro_start" or source not in ("claude","agy","codex","mcp") or not directory.links:
            raise ValueError("請選擇來源並啟用 HA 連線")
        room="direct:"+secrets.token_hex(12)
        if room in directory.rooms:raise ValueError()
        with db:db.execute("INSERT INTO onboarding(ticket,room,source) VALUES(?,?,?)",(ticket,room,source))
        row=room,source,None,None,None,None
    room,source,bound,event,started,answer=row
    result=dict(slot=room,source=source,ticket=ticket)
    if op=="intro_start" and body.get("source")!=source:raise ValueError("邀請已有來源")
    if source=="mcp":
        if op=="intro_start":
            result["setup"]=directory.links.setup(room,pending=True)
        elif op=="intro_again":
            with db:db.execute("UPDATE onboarding SET event=NULL,started=NULL,answer=NULL WHERE ticket=?",(ticket,))
            event=answer=None
        elif op!="intro_status":raise ValueError()
        link=directory.links.links.get(room)
        if event and link and answer is None:
            with closing(sqlite3.connect(link.path)) as src:
                msg=src.execute("SELECT answer FROM msg WHERE id=?",(event,)).fetchone()
                if msg:answer=msg[0]
    elif op in ("intro_ask","intro_again","intro_save"):
        if not owner or (bound and bound!=owner):raise ValueError("請使用原 Mac")
        if op=="intro_save":
            if not event or event!=body.get("event") or answer is not None:raise ValueError("本次詢問已結束")
            raw=body.get("answer")
            if not isinstance(raw,str) or len(raw)>5000:raise ValueError()
            answer=json.dumps(parse(raw),ensure_ascii=False)
            with db:db.execute("UPDATE onboarding SET answer=? WHERE ticket=?",(answer,ticket))
        elif not event or op=="intro_again":
            event=secrets.token_hex(12)
            started=time.time()
            answer=None
            with db:db.execute("UPDATE onboarding SET owner=?,event=?,started=?,answer=NULL WHERE ticket=?",(owner,event,started,ticket))
            result.update(prompt=PROMPT,event=event)
    elif op not in ("intro_start","intro_status"):raise ValueError()
    result["card"]=parse(answer) if answer else {}
    result["state"]=("ready" if result["card"] else "failed" if answer is not None or
                     (event and time.time()-started>=300) else "waiting" if event else "setup")
    return result


def deliver(links,room,link):
    # Reserve once before network I/O. A restart must not repeat a model request.
    with closing(sqlite3.connect(links.store)) as db,db:
        if not db.execute("SELECT 1 FROM onboarding WHERE room=? AND event IS NULL",(room,)).fetchone():return
        mid=mcp.uid()
        if not db.execute("""UPDATE onboarding SET event=?,started=? WHERE room=? AND source='mcp'
            AND event IS NULL AND ticket IN (SELECT ticket FROM invitations_mobile WHERE expires>?)""",
            (mid,time.time(),room,time.time())).rowcount:return
        db.commit()
        try:
            result=mcp.send(link.path,PROMPT,link.transport,kind="identity",archive=link.archive,room_id=mid)
        except (OSError,ValueError,sqlite3.Error):
            result=None
        if result!="事件已送達":
            db.execute("UPDATE onboarding SET started=0 WHERE room=? AND event=?",(room,mid))

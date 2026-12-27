"""Task delivery independent of chat events. Caller owns BEGIN IMMEDIATE."""
import hashlib
import json
import secrets
import time
from . import chairs, chat_content


def active(db,key,channel):
    binding=("SELECT floor FROM private_links WHERE room=?" if channel=="mcp" else
             "SELECT floor FROM agy WHERE room=? AND paired=1 AND groups_enabled=1")
    bound=db.execute(binding,(key,)).fetchone()
    if not bound or bound[0] is None:return
    for room,data in db.execute("SELECT room,data FROM chairs WHERE instr(data,?)>0",(key,)):
        p=json.loads(data)
        if p.get("closed") or key not in chairs.roster(db,room):continue
        row=db.execute("SELECT seq,state FROM round_control WHERE room=?",(room,)).fetchone()
        if not row or p.get("manual_stop")==row[0]:continue
        joined=db.execute("SELECT floor FROM join_points WHERE room=? AND member=?",(room,key)).fetchone()
        floor=max(bound[0],joined[0] if joined else 0)
        for task in p["tasks"]:
            if task["who"]!=key or task["state"]!="執行中" or task.get("source",0)<=floor:continue
            if task["id"] in p.get("rework",[]) or task["id"] in p.get("request",{}).get("blocks",[]):continue
            # Selector only. Membership, assignment and revision are checked on every write.
            identity=[room,key,task.get("assignment"),task["source"],task["id"],task["revision"],p.get("revision",0)]
            handle="work-"+hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
            item=dict(handle=handle,goal=p["goal"],task=task["title"],number=task["id"],
                      criteria=task.get("criteria",""),feedback=task.get("report",""))
            yield item,room,p,task,row,floor


def eligible(db,key,p,row):
    if not p.get("autonomous") or p.get("owner_hold") or row[1] not in ("open","done"):return False
    if p.get("request") or (p.get("wait") or {}).get("until")=="owner":return False
    return not db.execute("SELECT 1 FROM schedules WHERE member=?",(key,)).fetchone()


def pending(db,key):
    return db.execute("""SELECT 1 FROM chairs WHERE instr(data,?)>0 AND instr(data,'"dispatch"')>0 LIMIT 1""",(key,)).fetchone()


def reserve(db,key,channel):
    """Consume before external I/O. An ambiguous delivery is never replayed."""
    now=time.time()
    for item,room,p,t,row,_ in active(db,key,channel):
        due=t.get("dispatch")
        if not due or not eligible(db,key,p,row):continue
        if due is True:due=t.get("updated",0)+900
        if due>now or t.get("wake_count",0)>=3:continue
        times=[at for at in p.get("task_wakes",[]) if at>now-86400]
        if len(times)>=60 or sum(at>now-3600 for at in times)>=12:continue
        p["task_wakes"]=times+[now]
        t.pop("dispatch")
        t["wake_count"]=t.get("wake_count",0)+1
        t["wake_event"]=secrets.token_hex(16)
        t["eta"]=now+1800
        item.update(percent=t.get("percent",-1),wake=t["wake_count"])
        chairs.log(p,"任務喚醒 · 工作 "+str(t["id"])+" · "+str(t["wake_count"])+"/3")
        chairs.save(db,room,p)
        return item,room,row[0],t["wake_event"]


def claim(db,key,card):
    if not pending(db,key):return {}
    job=reserve(db,key,"cli")
    if not job:return {}
    item,room,seq,_=job
    now=time.time()
    mid=item.pop("handle")
    db.execute("""UPDATE agy SET event=?,target=?,seq=?,deadline=?,status='處理中',changed=? WHERE room=?""",
               (mid,room,seq,now+1800,now,key))
    return dict(id=mid,kind="project",card=card,text=json.dumps(item,ensure_ascii=False),work_seconds=1800)


def read_event(db,key,mid,handle):
    for item,_,p,t,row,_ in active(db,key,"mcp"):
        if (item["handle"]==handle and t.get("wake_event")==mid and t.get("eta",0)>time.time()
                and eligible(db,key,p,row)):
            return dict(item,percent=t.get("percent",-1),wake=t["wake_count"])


def failed(db,key,channel,handle):
    for item,room,p,t,_,_ in active(db,key,channel):
        if item["handle"]==handle and t.pop("wake_event",None):
            t.pop("eta",None)
            chairs.escalate(p,t,"任務喚醒或執行失敗，未自動重送")
            chairs.save(db,room,p)
            break


def deliver(store,key,link):
    from . import mcp
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(store)) as db,db:
        if not pending(db,key):return False
        db.execute("BEGIN IMMEDIATE")
        job=reserve(db,key,"mcp")
    if not job:return False
    item,_,_,mid=job
    try:
        result=mcp.send(link.path,item["handle"],link.transport,"project",link.archive,mid)
        if result=="事件已送達":return True
    except (OSError,ValueError,sqlite3.Error):
        pass
    with closing(sqlite3.connect(store)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        failed(db,key,"mcp",item["handle"])
    return False


def report(db,key,channel,args):
    op=args.get("action")
    if op not in ("submit","progress","block"):return {"ok":False}
    for item,room,p,t,row,floor in active(db,key,channel):
        if item["handle"]!=args.get("handle"):continue
        try:note=chat_content.text_only(args.get("note"),4500).strip()
        except ValueError:return {"ok":False}
        raw=dict(op=op,id=t["id"],term=p["term"],revision=t["revision"],reason=note)
        db.execute("SAVEPOINT task_delivery")
        if op=="submit":
            name=chairs.roster(db,room)[key]
            mid="reply:group:work:"+secrets.token_hex(16)
            n=db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",(mid,room,name+"："+note)).lastrowid
            db.execute("INSERT INTO group_posts VALUES(?,?)",(n,name))
            db.execute("INSERT INTO project_authors VALUES(?,?)",(n,key))
            raw.update(evidence=n,reason="已交付工作 "+str(t["id"]))
        elif op=="progress":
            raw.update(percent=args.get("percent"),minutes=args.get("minutes",15))
        result=chairs.operate(db,room,row[0],key,raw,floor,independent=True)
        ok=result.startswith("已執行")
        if not ok:db.execute("ROLLBACK TO task_delivery")
        db.execute("RELEASE task_delivery")
        return dict(ok=ok,result=result)
    return dict(ok=False,result="工作已變更、取消或無權回報")

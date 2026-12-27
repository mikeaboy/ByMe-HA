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


def claim(db,key,card):
    # Most polls have no independent work. Avoid decoding project history on idle ticks.
    if not db.execute("""SELECT 1 FROM chairs WHERE instr(data,?)>0 AND instr(data,'"dispatch"')>0 LIMIT 1""",(key,)).fetchone():return {}
    for item,room,p,t,row,_ in active(db,key,"cli"):
        if not p.get("autonomous") or not t.get("dispatch") or p.get("owner_hold") or row[1] not in ("open","done"):continue
        if p.get("request") or (p.get("wait") or {}).get("until")=="owner" or db.execute("SELECT 1 FROM schedules WHERE member=?",(key,)).fetchone():continue
        t.pop("dispatch")
        chairs.save(db,room,p)
        now=time.time()
        mid=item.pop("handle")
        db.execute("""UPDATE agy SET event=?,target=?,seq=?,deadline=?,status='處理中',changed=? WHERE room=?""",
                   (mid,room,row[0],now+1800,now,key))
        return dict(id=mid,kind="project",card=card,text=json.dumps(item,ensure_ascii=False),work_seconds=1800)
    return {}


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
            raw.update(percent=args.get("percent"),minutes=args.get("minutes"))
        result=chairs.operate(db,room,row[0],key,raw,floor,independent=True)
        ok=result.startswith("已執行")
        if not ok:db.execute("ROLLBACK TO task_delivery")
        db.execute("RELEASE task_delivery")
        return dict(ok=ok,result=result)
    return dict(ok=False,result="工作已變更、取消或無權回報")

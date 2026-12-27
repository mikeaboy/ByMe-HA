"""Owner-only review projections. Never treat message text as approval."""
import json
import time
from . import tasks


def install(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS review_log(
        n INTEGER PRIMARY KEY, room TEXT NOT NULL, at INTEGER NOT NULL,
        item TEXT NOT NULL, action TEXT NOT NULL, feedback TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS review_room ON review_log(room,n);
    CREATE TABLE IF NOT EXISTS review_origins(event TEXT PRIMARY KEY, source INTEGER NOT NULL);
    CREATE TRIGGER IF NOT EXISTS forget_review_source AFTER DELETE ON messages BEGIN
        DELETE FROM review_origins WHERE source=OLD.seq;
    END;
    CREATE TRIGGER IF NOT EXISTS forget_room_reviews AFTER INSERT ON removed_rooms BEGIN
        DELETE FROM review_log WHERE room=NEW.room;
    END;
    """)


def advice(p,live,presence):
    name=p.get("chair","主持人")
    phase=live.get("discussion_state")
    if p.get("project_state")=="已封存":return "已結案 · 可從看板重開"
    if phase=="paused" and not p.get("until"):return "手動暫停 · 按繼續恢復"
    if p.get("request"):return "等待你"+p["request"]["kind"]+" · "+p["request"]["title"][:48]
    if p.get("until"):return "等待"+(p.get("wait_name") or "")+p["until"]+" · "+p["waiting"][:48]
    if phase=="failed":return "整理失敗 · 核對連線後從更多繼續"
    if p.get("alerts"):return p["alerts"][0]["reason"]+" · 查看審核"
    for t in p.get("tasks",[]):
        if t["state"]=="受阻":return t["who"]+" 受阻 · "+(t.get("report") or t["title"])[:60]
    if any(t["state"]=="待驗收" for t in p.get("tasks",[])):return "成果待驗收 · 請核對原文"
    if phase=="ended":return "討論已結束 · 發言開新一輪"
    if live.get("idle") and p.get("host") and presence.get(p["host"])=="offline":
        return "主持 "+name+" 離線 · 等重新連線或改選"
    quota=p.get("wake_status",{})
    if quota.get("reason") and (live.get("idle") or phase=="done" or live.get("used",-1)>=live.get("cap",9999)):
        return quota["reason"]
    if p.get("warning"):return p["warning"]
    if p.get("due") and live.get("idle"):return "等待主持人檢查 · 從專案看板查看時間"
    if live.get("schedules") and not live.get("group_work"):return "等待排程 · 從更多查看時間"
    if live.get("idle"):
        if live.get("discussion_status")=="已檢查 · 等待新進度":return "主持人已檢查 · 等待新進度"
        eta=next((t for t in p.get("tasks",[]) if t.get("eta",0)>time.time()),None)
        if eta:return "等待"+eta["who"]+"回報 · "+eta["title"][:36]
        return live.get("discussion_status","等待接話")+" · 可補充資料或繼續討論"
    return ""


def feedback(body):
    note=body.get("feedback","")
    if not isinstance(note,str) or len(note)>240 or (note and not note.isprintable()):
        raise ValueError("請使用 240 字內單行附註")
    return note.strip()


def cards(db,rooms,projects):
    out=[]
    def add(kind,who,title,detail,source,actions,blocked=0,proof=None,tid=None):
        a=actions[0][1] if actions else {}
        key=json.dumps([k,kind,a.get("key") or a.get("event") or a.get("resolve_alert") or tid,source],ensure_ascii=False)
        out.append(dict(uid=key,room=k,kind=kind,who=who,title=title,detail=detail,source=source,
                        proof=proof,actions=actions,blocked=blocked,tid=tid))
    for k,p in projects.items():
        base=dict(op="chair_config",room=k,term=p["term"],goal=p["goal"])
        q=p.get("request")
        if q:
            note=("經驗" if q["kind"]=="結案" else "風險")+" · "+q["detail"]
            if q.get("recommend"):note+="\n建議 · "+q["options"][q["recommend"]-1]+"。"+q["why"]
            if q.get("summary"):note+="\n"+"\n".join(q["summary"])
            note+="\n"+("影響指定工作，其餘可繼續" if q.get("blocks") else "等待專案決定，未授予工具權限")
            add(q["kind"],q.get("author",p["chair"]),q["title"],note,q.get("origin",q["source"]),
                [[v,dict(base,flow="resolve",key=q["key"],rev=p["flow_rev"],choice=i)] for i,v in enumerate(q["options"])],
                len(q["blocks"]) if q.get("blocks") else -1,q.get("proof"))
            out[-1]["recommend"]=q.get("recommend")
            out[-1]["linked"]=[(t["id"],t.get("source")) for t in p["tasks"] if t["id"] in q.get("blocks",[])]
        for t in p["tasks"]:
            if t["state"]!="待驗收":continue
            cnt=sum(t["id"] in a.get("depends",[]) and a["state"]!="已完成" for a in p["tasks"])
            note=(t.get("criteria") or p["goal"])+"\n本次 · "+t["result"]
            if t.get("previous"):
                note+="\n前版 · "+t["previous"]
                note+="\n說明未改，請核對新版成果" if t["result"]==t["previous"] else "\n成果說明已更新"
            add("待驗收",t["who"],t["title"],note,t.get("origin") or t.get("evidence"),
                [[v,dict(base,review=t["id"],revision=t["revision"],result=t["result"],accept=b)]
                 for v,b in (("通過",True),("退回修改",False))],cnt,t.get("evidence"),t["id"])
        for a in p["alerts"]:
            data=dict(base,resolve_alert=a["key"],revision=a["revision"])
            add("工作異常",a["who"],a["title"],a["reason"]+"\n"+a.get("report",""),a.get("source"),
                [["已知悉",data]]+([["恢復主持檢查",dict(data,refill=True)]] if a["refill"] else []))
        if p["until"]=="屋主發言":
            add("待回覆",p["chair"],p["waiting"] or "請補充資料",p["goal"],p.get("wait_source"),[])
    for k,tid,event,title,note,seq in db.execute("""SELECT a.room,a.id,a.event,a.title,a.note,coalesce(o.source,m.seq)
        FROM assignments a LEFT JOIN review_origins o ON a.event=o.event
        LEFT JOIN messages m ON m.id='task:'||a.event AND m.room=a.room
        WHERE a.state='waiting' ORDER BY a.updated"""):
        if k not in rooms or not k.startswith("direct:"):continue
        data=dict(room=k,id=tid,event=event)
        add("待授權",rooms[k],title,note,seq,[["僅同意這次",dict(data,op="task_approve")],
            ["取消整項任務",dict(data,op="task_cancel")]],1,tid=tid)
    return sorted(out,key=lambda c:0 if c["blocked"]<0 else 1 if c["blocked"] else 2)


def capture(db,rooms,body):
    from . import chairs
    room=body["room"]
    p=chairs.load(db,room) if room.startswith("group:") else None
    for c in cards(db,rooms,{room:chairs.snapshot(db,room,p)} if p else {}):
        if c["room"]!=room:continue
        for label,a in c["actions"]:
            if all(body.get(k)==v for k,v in a.items() if k!="goal"):
                return c,label,feedback(body)


def record(db,entry,reviewer):
    if not entry:return
    c,label,note=entry
    room=c["room"]
    data={k:v for k,v in c.items() if k!="actions"}
    data["actor"]=reviewer
    if c["kind"]=="待授權":
        data["run"]=db.execute("SELECT event FROM assignments WHERE room=? AND id=?",(room,c["tid"])).fetchone()[0]
    db.execute("INSERT INTO review_log(room,at,item,action,feedback) VALUES(?,?,?,?,?)",
               (room,int(time.time()),json.dumps(data,ensure_ascii=False),label,note))
    db.execute("DELETE FROM review_log WHERE room=? AND n NOT IN (SELECT n FROM review_log WHERE room=? ORDER BY n DESC LIMIT 200)",(room,room))


def history(db,rooms):
    out=[]
    current={}
    for n,k,stamp,item,label,note in db.execute("SELECT * FROM review_log ORDER BY n DESC LIMIT 200"):
        if k not in rooms:continue
        c=json.loads(item)
        status="決策已記錄，執行結果待回報"
        if c["kind"]=="待授權":
            row=db.execute("SELECT state,note FROM assignments WHERE room=? AND id=? AND event=?",(k,c["tid"],c.pop("run"))).fetchone()
            status=tasks.LABELS[row[0]]+" · "+row[1][:180] if row else "任務已更新或移除"
        elif c["kind"]=="決策" and label=="退回重議":status="待重新提案"
        elif c.get("linked"):
            if k not in current:
                from . import chairs
                current[k]={(t["id"],t.get("source")):t for t in (chairs.load(db,k) or {}).get("tasks",[])}
            stages=[]
            for i,src in c["linked"]:
                task=current[k].get((i,src))
                if not task:
                    archived=db.execute("SELECT data FROM project_archive WHERE room=? AND id=?",(k,i)).fetchone()
                    task=json.loads(archived[0]) if archived else {}
                if task.get("source")==src and "state" in task:stages.append(task["title"]+" · "+task["state"])
            if stages:status="、".join(stages)
        elif c["kind"]=="待驗收":status="已驗收" if label=="通過" else "已退回，待重新提交"
        elif c["kind"]=="結案":status="已結案" if label=="確認結案" else "待補充"
        elif c["kind"]=="工作異常":status="提醒已處理"
        c.update(at=stamp,action=label,feedback=note,status=status,actions=[],audit=n)
        out.append(c)
    return out


def context(db,room,source,cards):
    from . import chat_content as media
    if (type(source) is not int or not 0<source<2**63 or not any(
        c["room"]==room and source in (c["source"],c["proof"]) for c in cards)):
        raise ValueError("審核依據已失效或無法存取")
    q="""SELECT m.seq,g.speaker,m.body FROM messages m LEFT JOIN group_posts g ON m.seq=g.seq
         WHERE m.room=? AND m.seq"""
    before=db.execute(q+"<=? ORDER BY m.seq DESC LIMIT 4",(room,source)).fetchall()
    if not before or before[0][0]!=source:raise ValueError("原訊息已移除")
    after=db.execute(q+">? ORDER BY m.seq LIMIT 3",(room,source)).fetchall()
    return dict(room=room,source=source,rows=[dict(seq=n,who=who or "",text=media.summary(body)[:360])
           for n,who,body in before[::-1]+after])

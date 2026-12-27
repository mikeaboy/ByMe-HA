"""Room-scoped project records. No provider credentials or model calls."""
import json
import time
from . import chat_content as media, project_flow as flow

KINDS=("決策","問題","驗收條件")


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_archive(
        room TEXT,id INTEGER,data TEXT,PRIMARY KEY(room,id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_usage(
        room TEXT,member TEXT,at REAL,chars INTEGER,budget INTEGER,mode TEXT,shortened INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS byme_usage_room ON project_usage(room,at)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS project_cleanup AFTER DELETE ON chairs BEGIN
        DELETE FROM project_archive WHERE room=old.room;
        DELETE FROM project_usage WHERE room=old.room;
    END""")


def archive(db,room,p):
    # Retain the most recent completed entry for compatibility with older clients.
    done=[t for t in p["tasks"] if t["state"]=="已完成"]
    for task in done:
        db.execute("INSERT OR REPLACE INTO project_archive VALUES(?,?,?)",
                   (room,task["id"],json.dumps(task,ensure_ascii=False)))
    p["next_task"]=max([p.get("next_task",1)]+[t["id"]+1 for t in p["tasks"]])
    p["tasks"]=[t for t in p["tasks"] if t["state"]!="已完成"]+done[-1:]


def usage(db,room,key,text,budget,mode,shortened):
    db.execute("INSERT INTO project_usage VALUES(?,?,?,?,?,?,?)",
               (room,key,time.time(),len(text),budget,mode,int(shortened)))
    db.execute("""DELETE FROM project_usage WHERE room=? AND rowid<=(
        SELECT rowid FROM project_usage WHERE room=? ORDER BY at DESC,rowid DESC LIMIT 1 OFFSET 500)""",(room,room))


def remember(p,brief,author):
    item=dict(brief,at=time.time(),author=author)
    versions=p.get("versions",[])
    if p.get("brief") and not versions:versions=[dict(p["brief"],author="舊版",at=0)]
    p["versions"]=(versions+[item])[-20:]
    p["brief"]=item
    p["brief_dirty"]=False
    p.pop("handover",None)


def stale(db,room,p,window):
    b=p.get("brief")
    if not b or p.get("brief_dirty"):return True
    return bool(db.execute("""SELECT 1 FROM messages WHERE room=? AND seq>?
        ORDER BY seq DESC LIMIT 1 OFFSET ?""",(room,b["through"],window-1)).fetchone())


def search(db,room,floor,params,limit=20):
    q=params.get("query","")
    before=params.get("before",0)
    exact=params.get("source",0)
    if not isinstance(q,str) or len(q)>100 or any(type(n)!=int or not 0<=n<2**63 for n in (exact,before)):
        raise ValueError("請檢查查詢條件")
    rows=db.execute("""SELECT seq,speaker,body FROM messages JOIN group_posts USING(seq)
        WHERE room=? AND seq>? AND seq<? AND (?=0 OR seq=?)
        AND (?='' OR instr(lower(substr(body,1,12000)),lower(?))>0)
        ORDER BY seq DESC LIMIT ?""",(room,floor,before or 2**63-1,exact,exact,q,q,limit+1)).fetchall()
    return [dict(seq=n,who=name,text=media.summary(body)[:2000]) for n,name,body in rows[:limit]],(
        rows[limit-1][0] if len(rows)>limit else 0)


def board(db,room,body):
    from . import chairs
    p=chairs.load(db,room)
    if not p or p["term"]!=body.get("term"):raise ValueError("主持已變更，請重新整理")
    action=body.get("action","view")
    if p.get("closed") and action not in ("search","view"):raise ValueError("專案已封存")
    if action=="search":
        rows,cursor=search(db,room,0,body)
        return dict(rows=rows,before=cursor)
    notes=p.setdefault("notes",[])
    if action!="view":
        if body.get("revision")!=p.get("revision",0):raise ValueError("資料已更新，請重新整理")
        text=body.get("text","")
        if not isinstance(text,str) or not text.strip() or not text.replace("\n","").isprintable():
            raise ValueError("請填寫內容")
        if action=="correct":
            if len(text)>800 or body.get("current")!=(p.get("brief") or {}).get("at",0):
                raise ValueError("請確認最新版本，摘要最多 800 字")
            first,last=db.execute("SELECT min(seq),max(seq) FROM messages WHERE room=?",(room,)).fetchone()
            if not last:raise ValueError("請先開始討論")
            remember(p,dict(text=text.strip(),first=first,through=last),"屋主")
        elif action=="note":
            source,kind=body.get("source"),body.get("kind")
            if kind not in KINDS or len(text)>300 or type(source)!=int or not 0<source<2**63:
                raise ValueError("請選擇原文，最多 300 字")
            if not db.execute("SELECT 1 FROM messages JOIN group_posts USING(seq) WHERE room=? AND seq=?",(room,source)).fetchone():
                raise ValueError("原文已不存在")
            item=dict(text=text.strip(),kind=kind,source=source,closed=body.get("closed") is True)
            idx=body.get("index")
            if idx is None:
                if len(notes)>=100:raise ValueError("已達 100 筆")
                notes.append(item)
            elif type(idx)==int and 0<=idx<len(notes):notes[idx]=item
            else:raise ValueError("項目已更新")
            p["brief_dirty"]=True
        else:raise ValueError("未知操作")
        p["revision"]=p.get("revision",0)+1
        p["flow_rev"]=p.get("flow_rev",0)+1
        chairs.log(p,"屋主修正摘要" if action=="correct" else "屋主更新"+kind)
        chairs.save(db,room,p)
    if any(t["state"]=="已完成" for t in p["tasks"]) and "next_task" not in p:
        chairs.save(db,room,p)
    names=chairs.roster(db,room)
    stats=[dict(who=names.get(k,"已離群"),mode=mode,count=count,chars=chars,peak=peak,
                over=over,shortened=shortened) for k,mode,count,chars,peak,over,shortened in db.execute(
        """SELECT member,mode,count(*),sum(chars),max(chars),sum(chars>budget),sum(shortened)
           FROM project_usage WHERE room=? GROUP BY member,mode ORDER BY sum(chars) DESC""",(room,))]
    offset=body.get("offset",0)
    if type(offset)!=int or not 0<=offset<2**31:raise ValueError()
    archived=[]
    for data, in db.execute("SELECT data FROM project_archive WHERE room=? ORDER BY id DESC LIMIT 21 OFFSET ?",(room,offset)):
        t=json.loads(data)
        archived.append(dict(id=t["id"],who=names.get(t["who"],"已離群"),title=t["title"],criteria=t.get("criteria",""),versions=t.get("versions",[]),evidence=t.get("evidence"),result=t.get("result","")))
    anomalies=[x for x in p["history"] if any(w in x for w in
        ("異常","失敗","逾時","受阻","離線","遭拒","不可用","額度","限流","無法","未回傳","錯誤"))]
    discussion=db.execute("SELECT state FROM round_control WHERE room=?",(room,)).fetchone()
    status={"open":"開放中","paused":"已暫停","ended":"已結束","summary":"整理中","done":"已總結","failed":"總結失敗"}
    return dict(flow=flow.view(db,room,p,names),discussion_state=status.get(discussion[0],"未開始") if discussion else "未開始",anomalies=anomalies[-15:],notes=notes,revision=p.get("revision",0),versions=p.get("versions",[])[::-1],
                brief=p.get("brief"),stale=stale(db,room,p,max(4,min(20,2*len(p["ready"])))),
                stats=stats,archive=archived[:20],more=len(archived)>20,offset=offset,
                project_state=chairs.project_state(p),tasks=chairs.snapshot(db,room,p)["tasks"],chair=names.get(p["host"],"待上線"),
                goal=p["goal"],waiting=(p.get("wait") or {}).get("reason",""),history=p["history"][-10:])


def scope(db,room,p,floor,member,host):
    # Old projects did not store the origin of each field. Fail closed.
    first=db.execute("SELECT min(seq) FROM messages WHERE room=?",(room,)).fetchone()[0]
    restricted=bool(floor and (not first or first<=floor))
    tasks=[]
    for task in p["tasks"]:
        if restricted and task.get("source",0)<=floor:continue
        if task["state"]=="已完成" or (not host and task["who"]!=member):continue
        tasks.append(dict(task,result=task.get("result","")[:160] if host and task["state"]=="待驗收" else ""))
    notes=[n for n in p.get("notes",[]) if not n["closed"] and n["source"]>floor and db.execute(
        "SELECT 1 FROM messages WHERE seq=? AND room=?",(n["source"],room)).fetchone()]
    return dict(p,tasks=tasks,notes=notes,history=p["history"][-3:] if host and not restricted else [],
                handover=p.get("handover") if host and not restricted else None,
                wait=p.get("wait") if host and not restricted else None)


def facts(p,host):
    fields=[]
    for kind in KINDS:
        items=[n for n in p["notes"] if n["kind"]==kind]
        fields.extend(dict(kind=kind,text=n["text"][:160],source=n["source"]) for n in items[-(4 if host else 2):])
    return fields

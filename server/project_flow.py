"""Room-local workflow. Caller owns the write transaction and checks room access."""
import json
import re
import secrets
import time
from collections import Counter

def quota(p,now=None):
    """Rolling project limits. Successful outcomes never erase actual usage."""
    now=time.time() if now is None else now
    day=sorted(t for t in p.get("wake_times",[]) if t>now-86400)
    hour=[t for t in day if t>now-3600]
    dry=p.get("dry",0)
    until=max(p.get("cool_until",0),hour[-12]+3600 if len(hour)>=12 else 0,
              day[-60]+86400 if len(day)>=60 else 0)
    reason=""
    if dry>=3:reason="連續三次未見成果，暫停自主喚醒。等待新成果或屋主決策"
    elif until>now:
        reason=("已達自主喚醒時限" if len(hour)>=12 or len(day)>=60 else "等待實質進展，主持人冷卻中")
    return dict(remaining=max(0,3-dry),hour=len(hour),day=len(day),reason=reason,
                until=until if until>now and dry<3 else None)


def charge(p,now):
    p["wake_times"]=[t for t in p.get("wake_times",[]) if t>now-86400]+[now]
    p["dry"]=min(3,p.get("dry",0)+1)
    p["cool_until"]=now+(300 if p["dry"]==1 else 900)


def earned(p,why):
    from .chairs import log
    if p.get("dry"):log(p,"恢復主持提醒 · "+why)
    p.update(dry=0,cool_until=0,epoch=p.get("epoch",0)+1)
    if p.get("warning") in ("本輪或專案提醒額度不足，請確認進度","有新進度但延續或提醒額度不足，請回到群聊"):
        p.pop("warning",None)
    for t in p["tasks"]:
        if t.get("alert",{}).get("code")=="limit":t.pop("alert")


def substantive(content,task):
    import re
    if "\x1e" in content:return True
    value="".join(c for c in content.casefold() if c.isalnum())
    if len(value)<6 or content in (task["title"],task.get("report")):return False
    return not re.fullmatch(r"(?:收到|好的|已經|已|我|正在|會|接單|接受|處理|執行|進行|完成|工作|任務|進度|回報|中|稍後|提交|交付|製作|請稍等|請驗收|ok|done|working|[0-9])+",value)


def evidence_credit(db,room,p,n,why):
    import hashlib
    row=db.execute("SELECT body FROM messages WHERE seq=? AND room=?",(n,room)).fetchone()
    if not row:return
    body=row[0].split("【ByMe ·",1)[0]
    actor=db.execute("SELECT speaker FROM group_posts WHERE seq=?",(n,)).fetchone()
    if actor and actor[0]:body=body.removeprefix(actor[0]+"：")
    text,sep,attachment=body.partition("\x1e")
    token=hashlib.sha256((attachment if sep else "".join(text.casefold().split())).encode()).hexdigest()
    if not (attachment or text.strip()) or token in p.get("credited",[]):return
    p["credited"]=(p.get("credited",[])+[token])[-256:]
    earned(p,why)
    return True


def line(value,n=160):
    if not isinstance(value,str) or not value.strip() or len(value)>n or not value.isprintable():
        raise ValueError("請檢查文字與長度")
    return value.strip()


def plan(db,room,p,raw):
    # Edges point strictly backwards, so even a malicious cycle cannot be introduced.
    deps=raw.get("depends",[])
    if not isinstance(deps,list) or len(deps)>20 or any(type(i)!=int for i in deps):
        raise ValueError("前置工作請用工作編號清單")
    known={t["id"] for t in p["tasks"]}
    known.update(i for i, in db.execute("SELECT id FROM project_archive WHERE room=?",(room,)))
    if not set(deps)<=known:raise ValueError("找不到前置工作")
    fields=dict(depends=sorted(set(deps)))
    for key,n in (("milestone",40),("criteria",200)):
        if key in raw:fields[key]=line(raw[key],n)
    return fields


def blocked(p,t):
    pending={a["id"] for a in p["tasks"] if a["state"]!="已完成"}
    return sorted(pending.intersection(t.get("depends",[])))


def lock_task(p,t):
    if blocked(p,t):t["state"]="等前置"


def changed(p):
    p["flow_rev"]=p.get("flow_rev",0)+1
    p["brief_dirty"]=True


def signal(p,reason):
    p["signal"]=reason
    changed(p)


def release(p):
    from .chairs import progress
    for t in p["tasks"]:
        if t["state"]=="等前置" and not blocked(p,t):
            t["state"]="待接受"
            progress(t)
            signal(p,"前置工作通過，請通知負責人")


def delivery(t):
    if t.get("result"):
        t["versions"]=(t.get("versions",[])+[dict(result=t["result"],source=t.get("evidence"),version=t.get("revision",0))])[-10:]


def load_counts(db):
    counts=Counter()
    for data, in db.execute("SELECT data FROM chairs"):
        counts.update(t["who"] for t in json.loads(data)["tasks"] if t["state"] in ("待接受","執行中","受阻"))
    counts.update(k for k, in db.execute("SELECT room FROM assignments WHERE state IN ('working','queued','waiting')"))
    return counts


def terms(text):
    words=re.findall(r"[a-z0-9]+|[一-鿿]+",text.casefold())
    return set(words)|{word[i:i+2] for word in words for i in range(len(word)-1)}


def team(db,p,names):
    loads=load_counts(db)
    result=[]
    needs=terms(p["goal"]+" "+" ".join(t["title"] for t in p["tasks"] if t["state"]!="已完成"))
    for k,name in names.items():
        stats=p.get("metrics",{}).get(k,{})
        result.append(dict(member=k,who=name,load=loads[k],ready=k in p["ready"],match=len(needs & terms(p.get("skills",{}).get(k,""))),
                           skills=p.get("skills",{}).get(k,""),success=stats.get("success",0),
                           returned=stats.get("returned",0),failures=stats.get("failures",0),
                           led=stats.get("led",0)))
    return sorted(result,key=lambda x:(not x["ready"],x["load"]>=3,not x["match"],x["load"],-x["match"],-x["success"],x["who"]))


def score(p,key,kind):
    if key:
        metrics=p.setdefault("metrics",{}).setdefault(key,{})
        metrics[kind]=metrics.get(kind,0)+1


def assess(p,t,approved):
    score(p,t["who"],"success" if approved else "returned")
    if approved:
        earned(p,"成果通過驗收")
        score(p,p["host"],"led")
        release(p)
        if all(t["state"]=="已完成" for t in p["tasks"]):
            signal(p,"已完成目前工作，請核對目標及結案條件")
    changed(p)


def health(p):
    active=[t for t in p["tasks"] if t["state"]!="已完成"]
    if p.get("closed"):return ["已封存","如需追加工作，請重新開啟"]
    if p.get("owner_hold"):return ["暫停","由屋主決定何時繼續"]
    if p.get("request"):return ["需要你","到我的審核處理"+p["request"]["kind"]]
    if any(t.get("alert") for t in active):return ["異常","到我的審核確認受影響的工作"]
    if p.get("warning"):return ["注意",p["warning"]]
    if any(t["state"]=="受阻" for t in active):return ["受阻","核對阻礙及負責人的回報"]
    if any(t["state"]=="待驗收" for t in active):return ["待驗收","請先檢查提交原文"]
    if p.get("wait") or p.get("checkpoint"):return ["等待","等待主持條件或檢查時間"]
    if not active and p["tasks"]:return ["待結案","檢查目標及成果，請主持人提出結案報告"]
    if not p["host"]:return ["注意","等待主持人上線"]
    return ["正常","追蹤執行中的工作" if active else "依照目標安排分工"]


def report(db,room,p):
    done=[json.loads(d) for d, in db.execute("SELECT data FROM project_archive WHERE room=? ORDER BY id",(room,))]
    return dict(count=len(done),accepted=[t["id"] for t in done],
                issues=[n["text"] for n in p.get("notes",[]) if n["kind"]=="問題" and not n["closed"]],
                criteria=[n["text"] for n in p.get("notes",[]) if n["kind"]=="驗收條件" and not n["closed"]])


def view(db,room,p,names):
    milestones={}
    for data, in db.execute("SELECT data FROM project_archive WHERE room=?",(room,)):
        t=json.loads(data)
        milestones.setdefault(t.get("milestone","未分組"),[0,0])[0]+=1
    for t in p["tasks"]:
        if t["state"]!="已完成":milestones.setdefault(t.get("milestone","未分組"),[0,0])[1]+=1
    return dict(rev=p.get("flow_rev",0),team=team(db,p,names),health=health(p),milestones=milestones,
                autonomous=p.get("autonomous",False),quota=quota(p),budget=p.get("budget",0),checkpoint=p.get("checkpoint"),request=p.get("request"),
                handoff=p.get("handoff_note",""),closed=p.get("closed"),lessons=p.get("lessons",[]),
                decisions=p.get("choices",[]),summary=report(db,room,p))


def election(p,ready):
    from .chairs import appoint
    if len(ready)<2:raise ValueError("至少需要兩位可參與的線上成員")
    host=p["host"] if p["host"] in ready else ready[0]
    appoint(p,host,next(k for k in ready if k!=host),"推舉中")
    p.update(electors=ready,votes={},warning="",strikes=0)
    signal(p,"請依能力、負載及成果重新推舉主持人")


def owner(db,room,p,body):
    from . import chairs
    action=body.get("flow")
    if type(body.get("rev")) is not int or body["rev"]!=p.get("flow_rev",0):raise ValueError("專案已更新，請重新整理")
    if p.get("closed") and action!="reopen":raise ValueError("專案已封存")
    if action=="plan":
        node=next((t for t in p["tasks"] if type(body.get("id")) is int and t["id"]==body["id"]),None)
        if not node or node["state"] not in ("待接受","等前置") or not chairs.check_version(node,body):
            raise ValueError("只能調整尚未接受的工作")
        update=plan(db,room,p,body)
        if any(i>=node["id"] for i in update["depends"]):raise ValueError("僅可依賴較早的工作")
        node.update(update,state="待接受")
        lock_task(p,node)
        chairs.progress(node)
        note="更新工作規劃 "+str(node["id"])
    elif action=="reset_checks":
        if p.get("dry",0)<3:raise ValueError("目前不需恢復檢查")
        p.update(dry=0,cool_until=0)
        for t in p["tasks"]:
            if t.get("alert",{}).get("code")=="limit":t.pop("alert")
        signal(p,"屋主要求重新檢查進度")
        note="恢復主持檢查，保留時段上限"
    elif action=="budget":
        limit=body.get("limit")
        if type(limit)!=int or not 0<=limit<=6:raise ValueError("可設定 0 至 6 次")
        auto=body.get("autonomous",False)
        if type(auto) is not bool or (auto and limit):raise ValueError("請選擇一種延續模式")
        if p.get("autonomous") and not auto:
            for task in p["tasks"]:task.pop("dispatch",None)
            p.pop("end_seq",None)
            if p.get("signal","").startswith("本輪結束，請核對"):p.pop("signal")
        p.update(autonomous=auto,budget=limit)
        if p.get("warning")=="有新進度但延續或提醒額度不足，請回到群聊":p.pop("warning")
        note="啟用自主專案模式" if auto else f"設定延續剩餘次數為 {limit}"
    elif action=="profile":
        k=body.get("member")
        if not isinstance(k,str) or k not in chairs.roster(db,room):raise ValueError("成員已變更")
        p.setdefault("skills",{})[k]=line(body.get("text"),120)
        note="更新能力備註"
    elif action=="elect":
        election(p,p["ready"])
        note="發起主持人改選"
    elif action=="cancel_check":
        p.pop("checkpoint",None)
        note="取消檢查排程"
    elif action=="reopen":
        if not p.get("closed"):raise ValueError("專案尚未結案")
        p.pop("closed")
        p.update(autonomous=False,budget=0,term=secrets.token_hex(5),warning="",strikes=0)
        note="重新開啟專案，等待屋主發言"
    elif action=="resolve":
        req=p.get("request")
        if not req or req["key"]!=body.get("key"):raise ValueError("請求已失效")
        i=body.get("choice")
        if type(i)!=int or not 0<=i<len(req["options"]):raise ValueError("請選擇有效方案")
        answer=req["options"][i]
        if i<len(req["options"])-1:
            for source in (req.get("proof"),req.get("origin")):
                if source and not db.execute("SELECT 1 FROM messages WHERE room=? AND seq=?",(room,source)).fetchone():
                    raise ValueError("依據已移除，請退回重議")
        note=req["title"]+" → "+answer
        if body.get("feedback"):note+=" · "+body["feedback"]
        if req["kind"]=="結案" and i==0:
            verify_close(db,room,p)
            p["closed"]=dict(at=int(time.time()),report=req["title"],summary=report(db,room,p))
            p["lessons"]=(p.get("lessons",[])+[req["detail"]])[-10:]
            p.update(autonomous=False,budget=0,term=secrets.token_hex(5),wait=None)
            for key in ("signal","checkpoint","warning"):p.pop(key,None)
            from .group_turns import cancel_pending
            cancel_pending(db,room)
            db.execute("UPDATE round_control SET state='ended',event=NULL WHERE room=?",(room,))
        else:
            if i==len(req["options"])-1:
                p["rework"]=req.get("blocks",[])
                signal(p,"屋主已退回，請修正後重新提出，勿執行原方案")
            else:
                p.pop("rework",None)
                signal(p,"屋主已決定，請依核准範圍繼續")
        p["choices"]=(p.get("choices",[])+[dict(text=note,source=req["source"])])[-20:]
        p.pop("request")
        earned(p,"屋主完成決策")
    else:raise ValueError("未知專案操作")
    changed(p)
    chairs.log(p,"屋主"+note)
    chairs.save(db,room,p)


def verify_close(db,room,p):
    if not p["tasks"] or any(t["state"]!="已完成" for t in p["tasks"]):raise ValueError("尚有未驗收工作或缺少成果")
    from .chairs import evidence_exists
    for data, in db.execute("SELECT data FROM project_archive WHERE room=?",(room,)):
        t=json.loads(data)
        if t.get("evidence") and not evidence_exists(db,room,t):raise ValueError("成果原文已移除，請先核對")


def propose(db,room,p,seq,op,raw,reason):
    if p.get("request"):raise ValueError("已有待處理的屋主請求")
    if op=="check":
        minutes=raw.get("minutes")
        if type(minutes)!=int or not 5<=minutes<=1440 or p.get("checkpoint") or p.get("dry",0)>=3:
            raise ValueError("只能安排一次 5–1440 分鐘後的檢查，且須有剩餘提醒")
        p["checkpoint"]=dict(at=int(time.time())+minutes*60,reason=reason,source=seq)
        return "已安排進度檢查"
    if op=="close":
        verify_close(db,room,p)
        options=["確認結案","退回補充"]
        detail=line(raw.get("lesson"),300)
    else:
        options=raw.get("options")
        if not isinstance(options,list) or not 2<=len(options)<=4:raise ValueError("需要二至四個方案")
        options=[line(x,60) for x in options]
        if "退回重議" in options or len(set(options))!=len(options):raise ValueError("方案不能重複")
        detail=line(raw.get("risk"),300)
        options.append("退回重議")
    extra={}
    if op=="decide":
        rec=raw.get("recommend")
        if rec is not None:
            if type(rec) is not int or not 1<=rec<len(options):raise ValueError("請核對建議選項")
            extra.update(recommend=rec,why=line(raw.get("why"),180))
        ids=raw.get("blocks",[])
        valid={t["id"] for t in p["tasks"] if t["state"] in ("執行中","受阻","待接受")}
        if not isinstance(ids,list) or len(ids)>20 or any(type(x)!=int or x not in valid for x in ids):
            raise ValueError("請核對受影響工作")
        extra["blocks"]=sorted(set(ids)|set(p.get("rework",[])))
        if "proof" in raw:
            proof=raw["proof"]
            if type(proof) is not int or not 0<proof<2**63 or not db.execute("SELECT 1 FROM messages JOIN group_posts USING(seq) WHERE room=? AND seq=?",(room,proof)).fetchone():
                raise ValueError("找不到本群成果")
            extra["proof"]=proof
    p["request"]=dict(**extra,key=secrets.token_hex(12),kind="結案" if op=="close" else "決策",
                      source=seq,title=reason,detail=detail,options=options)
    if op=="close":
        summary=report(db,room,p)
        p["request"]["summary"]=[f'已驗收 {summary["count"]} 項，未決問題 {len(summary["issues"])} 項']+[
            "未決 · "+q for q in summary["issues"][:5]]
    p.pop("checkpoint",None)
    p.pop("signal",None)
    return "已送交屋主"+p["request"]["kind"]


def followup_due(t,now):
    # Give a due task priority over a simultaneous chair reminder.
    return max(t.setdefault("updated",now)+300,t.get("eta",0)+(30 if t.get("dispatch") else 0))


def resume(db,room,p,row,now):
    """Open a strictly bounded project round only on a new durable event."""
    from . import chairs
    from .directory import settings
    if not row or p.get("owner_hold") or p.get("wait") or p.get("request") or p.get("closed"):return False
    seq,state,left=row
    if state not in ("open","done") or p.get("manual_stop")==seq:return False
    if settings(db,room)["mode"]=="individual":return False
    alarm=p.get("checkpoint")
    if alarm and alarm["at"]<=now:
        signal(p,"預定檢查時間已到")
        p.pop("checkpoint")
    auto=p.get("autonomous",False)
    last_slot=auto and left==1 and not db.execute("SELECT 1 FROM round_control WHERE seq=? AND auto=1",(seq,)).fetchone()
    exhausted=state=="done" or left<=0 or last_slot
    overdue=[]
    reason=p.get("signal")
    if auto and exhausted and not reason and not p.get("checkpoint"):
        if db.execute("SELECT 1 FROM group_turns WHERE room=? AND (deadline IS NULL OR deadline>0)",(room,)).fetchone():
            p.pop("end_seq",None)
            return False
        if p.get("warning") or any(t.get("alert") or t["state"] in ("受阻","待驗收") for t in p["tasks"]):return False
        if not db.execute("SELECT 1 FROM discussions WHERE seq=? AND used>0",(seq,)).fetchone():return False
        # Recompute on each tick. A blocked dispatch must not leave a stale wake.
        overdue=[t for t in p["tasks"] if t["state"] in ("待接受","執行中")
                 and not t.get("acked") and t["id"] not in p.get("rework",[])
                 and t.get("notified")!=t.get("revision",0)
                 and now>=followup_due(t,now)]
        if overdue:
            reason="工作 "+ "、".join(str(t["id"]) for t in overdue)+" 已到追蹤時間，請確認進度，勿重複派工"
        else:
            if p.get("continued_epoch")==p.get("epoch",0) or any(t.get("eta",0)>now for t in p["tasks"]):return False
            if p.get("end_seq")!=seq:
                p.update(end_seq=seq,end_since=now)
                return False
            if now-p["end_since"]<30:return False
            reason="本輪結束，請核對目標與下一步，無新進度時等待"
    if not reason or quota(p,now)["reason"]:return False
    if auto and exhausted and any(t.get("alert") or t["state"] in ("待驗收","受阻") for t in p["tasks"]) and reason.startswith("本輪結束"):return False
    if state=="open" and left>1:return True
    if state=="open" and left>0 and not last_slot:
        p["warning"]="本輪僅餘總結額度，請確認下一步"
        return False
    if not auto and not p.get("budget"):
        p["warning"]="有新進度但延續或提醒額度不足，請回到群聊"
        return False
    if db.execute("SELECT 1 FROM schedules WHERE room=? OR member=? UNION ALL SELECT 1 FROM turn_results WHERE seq=?",(room,p["host"],seq)).fetchone():return False
    host=p["host"]
    if host not in p["ready"]:return False
    if db.execute("""SELECT 1 FROM group_turns WHERE (room=? OR member=?) AND (deadline IS NULL OR deadline>0)
        UNION ALL SELECT 1 FROM turn_results WHERE room=? AND member=?
        UNION ALL SELECT 1 FROM assignments WHERE room=? AND state IN ('working','waiting')
        UNION ALL SELECT 1 FROM agy WHERE room=? AND event IS NOT NULL""",(room,host,room,host,host,host)).fetchone():return False
    bound=db.execute("""SELECT floor FROM private_links WHERE room=? UNION ALL SELECT floor FROM agy
                     WHERE room=? AND paired=1 AND groups_enabled=1""",(host,host)).fetchone()
    if not bound or bound[0] is None or bound[0]>=seq:return False
    if db.execute("SELECT 1 FROM join_points WHERE room=? AND member=? AND floor>=?",(room,host,seq)).fetchone():return False
    limit=db.execute("SELECT cap FROM group_limits WHERE room=?",(room,)).fetchone()
    cap=min(3,limit[0] if limit else 3)
    if cap<2:return False
    msg="專案延續 · "+reason+"。僅供進度核對，不新增操作授權。"
    n=db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
                 ("reply:group:project:"+secrets.token_hex(16),room,msg)).lastrowid
    db.execute("INSERT INTO group_posts VALUES(?,?)",(n,"ByMe 系統"))
    db.execute("DELETE FROM round_reentry WHERE room=?",(room,))
    db.execute("DELETE FROM peer_grants WHERE seq=?",(seq,))
    db.execute("DELETE FROM timer_fires WHERE seq=?",(seq,))
    db.execute("DELETE FROM group_turns WHERE room=? AND deadline<0",(room,))
    db.execute("UPDATE discussions SET seq=?,used=0,cap=?,participants=? WHERE room=?",
               (n,cap,json.dumps([host]),room))
    db.execute("UPDATE round_control SET seq=?,state='open',auto=0,event=NULL WHERE room=?",(n,room))
    db.execute("INSERT INTO group_turns(room,seq,member,event) VALUES(?,?,?,?)",(room,n,host,secrets.token_hex(16)))
    if not auto:p["budget"]-=1
    p.update(continued_epoch=p.get("epoch",0),calls=[],auto_round=n)
    charge(p,now)
    for t in overdue:t.update(notified=t.get("revision",0),notified_at=now)
    p.pop("signal",None)
    p.pop("warning",None)
    changed(p)
    chairs.log(p,msg)
    return "started"


def observe(db,room,key,seq,text):
    from . import chairs
    p=chairs.load(db,room)
    if not p or p.get("closed"):return False
    if p.get("request"):return not p["request"].get("blocks")
    if "【ByMe · 已執行" in text:return False
    if key==p["host"] and p.pop("signal",None):
        chairs.save(db,room,p)
    if len(text)>1200 or "\x1e" in text:return False
    normalized="".join(c for c in text.casefold() if c.isalnum())
    if len(normalized)<8:return False
    if p.get("quality_seq")!=seq:p.update(quality_seq=seq,repeat=[],drift=0)
    recent=p.get("repeat",[])
    duplicate=recent.count(normalized)>=2
    p["repeat"]=(recent+[normalized])[-5:]
    basis=p["goal"]+"".join(t["title"] for t in p["tasks"])
    def grams(s):
        return {s[i:i+2] for i in range(len(s)-1)}
    p["drift"]=0 if grams(normalized)&grams(basis.casefold()) else p.get("drift",0)+1
    if duplicate:
        p["warning"]="近期三次重複內容，已暫停自動接話，請核對分工"
        if recent.count(normalized)==2:p["strikes"]=p.get("strikes",0)+1
        score(p,p["host"],"failures")
        chairs.log(p,p["warning"])
        db.execute("DELETE FROM group_turns WHERE seq=? AND followup=1 AND deadline IS NULL AND wait_for IS NULL",(seq,))
    elif p["drift"]==4:
        p["warning"]="近期發言與目標、工作標題缺少共同詞，請核對方向"
        chairs.log(p,p["warning"])
    chairs.save(db,room,p)
    return duplicate


def context(db,room,p,names,floor):
    # Do not expose other rooms' titles, private tasks or past decisions to a new member.
    pack=dict(health=health(p)[0],budget=p.get("budget",0),autonomous=p.get("autonomous",False))
    first=db.execute("SELECT min(seq) FROM messages WHERE room=?",(room,)).fetchone()[0]
    if not floor or (first and first>floor):
        pack["skills_load"]=[{k:v for k,v in r.items() if k!="member"} for r in team(db,p,names)[:10]]
        pack["handoff"]=p.get("handoff_note","")[:300]
        pack["lessons"]=p.get("lessons",[])[-2:]
    pack["decisions"]=[d["text"] for d in p.get("choices",[]) if d["source"]>floor][-3:]
    if p.get("checkpoint",{}).get("source",0)>floor:pack["checkpoint"]=p["checkpoint"]
    if p.get("request"):
        pack["pending"]=True
        pack["blocked_tasks"]=p["request"].get("blocks",[])
    if p.get("rework"):pack["revise_before_work"]=p["rework"]
    return pack

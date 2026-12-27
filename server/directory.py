"""The phone and desktop share one owner's test directory and message store."""
from contextlib import closing
import json
import secrets
import sqlite3
import threading
import time
import unicodedata
from . import activity, tasks, agy, onboarding, review_center as rc


MODES={"free":"自由聊天","discussion":"共同討論","individual":"各自回答"}
DEFAULT=dict(mode="free",parallel=True,reset=True,skip=False,late=True,summary=False)
OPTIONS={"parallel":"同時回覆","reset":"屋主發言重算","summary":"自動整理結論","late":"逾時補回"}
SCHEMA="CREATE TABLE IF NOT EXISTS chat_modes(room TEXT PRIMARY KEY, data TEXT NOT NULL);"


def settings(db,room):
    row=db.execute("SELECT data FROM chat_modes WHERE room=?",(room,)).fetchone()
    return dict(DEFAULT,**json.loads(row[0])) | {"skip":False} if row else DEFAULT.copy()


class Directory:
    def __init__(self, path, rooms):
        self.path, self.rooms = path, rooms
        self.lock = threading.RLock()
        self.links = None
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS chat_only(room TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS read_positions(room TEXT PRIMARY KEY,seq INTEGER NOT NULL);
                CREATE TRIGGER IF NOT EXISTS clear_read_position AFTER DELETE ON messages BEGIN
                    DELETE FROM read_positions WHERE room=old.room AND seq=old.seq;
                END;
                CREATE TABLE IF NOT EXISTS resident_events(room TEXT,at REAL,phase TEXT,summary TEXT);
                CREATE INDEX IF NOT EXISTS resident_event_room ON resident_events(room,at);
                CREATE TABLE IF NOT EXISTS cards(room TEXT PRIMARY KEY, name TEXT, data TEXT);
                CREATE TABLE IF NOT EXISTS invitations_mobile(ticket TEXT PRIMARY KEY, expires INTEGER);
                CREATE TABLE IF NOT EXISTS group_rules(room TEXT PRIMARY KEY, rules TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS circles(room TEXT PRIMARY KEY, name TEXT, members TEXT);
                CREATE TABLE IF NOT EXISTS join_points(room TEXT,member TEXT,floor INTEGER,PRIMARY KEY(room,member));
                CREATE TABLE IF NOT EXISTS source_notes(room TEXT PRIMARY KEY,note TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS forget_source_note AFTER DELETE ON cards BEGIN
                    DELETE FROM source_notes WHERE room=old.room;
                END;
                CREATE TABLE IF NOT EXISTS message_times(seq INTEGER PRIMARY KEY, at INTEGER);
                CREATE TRIGGER IF NOT EXISTS message_clock AFTER INSERT ON messages BEGIN
                    INSERT OR REPLACE INTO message_times VALUES(new.seq,unixepoch());
                END;
                CREATE TRIGGER IF NOT EXISTS forget_clock AFTER DELETE ON messages BEGIN
                    DELETE FROM message_times WHERE seq=old.seq;
                END;
            """)
            db.execute(SCHEMA)
            db.execute(onboarding.SCHEMA)
            tasks.install(db)
            rc.install(db)
            agy.install(db)
            from . import chairs
            chairs.install(db)
            for table in ("cards","circles"):
                for key,name in db.execute("SELECT room,name FROM "+table+" WHERE room NOT IN (SELECT room FROM removed_rooms)"):
                    rooms[key]=name

    def read_positions(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {room:seq for room,seq in db.execute("SELECT room,seq FROM read_positions") if room in self.rooms}

    def snapshot(self,with_reviews=False):
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            rooms=self.rooms.copy()
            cards={k:json.loads(data) for k,data in db.execute("SELECT room,data FROM cards") if k in rooms}
            groups={k:[m for m in json.loads(ids) if m in rooms]
                    for k,ids in db.execute("SELECT room,members FROM circles") if k in rooms}
            if "group:room" in rooms:
                groups["group:room"]=[k for k in rooms if k.startswith("direct:")]
            pending=onboarding.pending(db)
            presence={room:"inviting" for room in cards}
            live={}
            if self.links:
                states,live=self.links.status_snapshot()
                presence.update(states)
            rules={r:v for r,v in db.execute("SELECT room,rules FROM group_rules") if r in groups}
            restricted=[r[0] for r in db.execute("SELECT room FROM chat_only") if r[0] in cards]
            waiting_count=0
            for k,state,updated in db.execute("SELECT room,state,updated FROM assignments WHERE state IN ('working','waiting') ORDER BY updated"):
                if state=="waiting" and k in rooms and k.startswith("direct:"):waiting_count+=1
                if presence.get(k)=="online":
                    live[k]=dict(label="等待授權" if state=="waiting" else "處理中",at=updated)
            cli=[r[0] for r in db.execute("SELECT room FROM agy") if r[0] in cards]
            private_only=[]
            for k in cli:
                info=agy.report(db,k)
                if not info["groups"]:private_only.append(k)
                presence[k]="online" if info["online"] else "offline"
                live[k]=dict(label=info["work"],connection=info["connection"],detail=info["detail"],replied=info["replied"],
                             at=info["at"] if info["online"] else info["last_seen"] or info["at"])
            linked={r[0] for r in db.execute("SELECT room FROM private_links")} if self.links else set()
            providers={k:agy.provider_for(db,k) for k in cli}
            sources={k:(agy.PROVIDERS[providers[k]] if k in cli else "MCP" if k in linked else "未連結") for k in cards}
            notes={k:v for k,v in db.execute("SELECT room,note FROM source_notes") if k in cards}
            if self.links:
                from .group_turns import describe
                describe(db,live,groups)
            from . import chairs
            projects={k:chairs.snapshot(db,k,p) for k in groups if (p:=chairs.load(db,k))}
            review_count=waiting_count+sum(bool(p.get("request"))+len(p["alerts"])+(p["until"]=="屋主發言")+sum(t["state"]=="待驗收" for t in p["tasks"]) for p in projects.values())
            for room in groups:
                info=live.setdefault(room,{})
                project=projects.get(room,{})
                info["next_step"]=rc.advice(project,info,presence)
                info["can_continue"]=bool(info.get("idle") and info["next_step"].startswith("等待接話")
                                          and not project.get("request") and not project.get("until"))
                if info["can_continue"]:info["next_step"]=info["discussion_status"]+" · 點此繼續討論"
            cards_for_owner=rc.cards(db,rooms,projects) if with_reviews else []
            return dict(review_cards=cards_for_owner,review_count=review_count,projects=projects,codex_supported=bool(self.links),identity_invites=bool(self.links),cli_providers=providers,sources=sources,source_notes=notes,agy_rooms=cli,agy_private=private_only,resident_center=True,modes={room:settings(db,room) for room in groups},chat_only=restricted,rules=rules,reads=self.read_positions(),rooms=rooms, cards=cards, groups=groups, pending=pending, presence=presence, live=live)

    def restrict(self,room,enabled):
        with self.lock,closing(sqlite3.connect(self.path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM cards WHERE room=?",(room,)).fetchone():raise ValueError()
            if enabled:
                db.execute("INSERT OR IGNORE INTO chat_only VALUES(?)",(room,))
                db.execute("UPDATE assignments SET state='cancelled',note='已改為僅聊天',updated=? WHERE room=? AND state NOT IN ('done','cancelled','failed')",(time.time(),room))
            else:db.execute("DELETE FROM chat_only WHERE room=?",(room,))

    def group_notice(self,db,room,text):
        stamp=time.strftime("%Y/%m/%d %H:%M:%S",time.gmtime(time.time()+8*3600))
        return db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
            ("reply:membership:"+secrets.token_hex(16),room,"群組紀錄 · "+stamp+" · "+text)).lastrowid

    def save_mode(self,db,room,body,creating=False):
        if "mode_settings" not in body:return
        data=body["mode_settings"]
        old=settings(db,room)
        previous=body.get("previous_settings")
        if isinstance(previous,dict) and "summary" not in previous:
            previous=dict(previous,summary=False,skip=False)
        if not creating and old!=previous:
            raise ValueError("其他裝置已修改模式，請重新開啟群規。")
        if isinstance(data,dict):
            data={"summary":False,**data}
        if (not isinstance(data,dict) or data.keys()!=DEFAULT.keys() or
            not isinstance(data["mode"],str) or data["mode"] not in MODES or
            any(type(data[k]) is not bool for k in (*OPTIONS,"skip"))):
            raise ValueError("群聊設定格式錯誤。")
        data["skip"]=False
        if old==data:return
        db.execute("INSERT OR REPLACE INTO chat_modes VALUES(?,?)",(room,json.dumps(data)))
        if self.links:
            db.execute("UPDATE round_control SET auto=? WHERE room=? AND state='open'",(data["summary"],room))
            if data["mode"]!=old["mode"]:
                db.execute("DELETE FROM group_turns WHERE room=? AND followup=1",(room,))
            if not data["late"]:
                db.execute("DELETE FROM group_turns WHERE room=? AND deadline<0",(room,))
        changes=[label+("開啟" if data[k] else "關閉") for k,label in OPTIONS.items() if old[k]!=data[k]]
        self.group_notice(db,room,"屋主設定"+ "、".join([MODES[data["mode"]]]+changes))

    def change(self, body, owner=None, reviewer="屋主"):
        if not isinstance(body,dict):
            raise ValueError()
        op=body.get("op")
        if op in ("resident_check","resident_test","resident_remind","resident_note"):
            from . import resident_center
            room=body.get("room")
            if op=="resident_remind":
                return resident_center.remind(self,room,body.get("event"))
            with self.lock, closing(sqlite3.connect(self.path)) as db:
                if isinstance(room,str) and (info:=agy.report(db,room)):
                    if op!="resident_check":raise ValueError("請直接傳送文字私訊測試 CLI。")
                    return dict(info,test="請傳送私訊測試",capabilities={},hint="請在住戶管理配對或撤銷 CLI。")
                return resident_center.inspect(self,db,room,op=="resident_test",body if op=="resident_note" else None)
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            if op in ("reviews","review_context"):
                from . import chairs
                db.execute("BEGIN")
                projects={}
                all_projects={}
                for room in self.rooms:
                    if not room.startswith("group:"):continue
                    project=chairs.load(db,room)
                    if not project:continue
                    p=chairs.snapshot(db,room,project,preview=True)
                    all_projects[room]=p.copy()
                    p["tasks"]=[t for t in p["tasks"] if t["state"]=="待驗收"]
                    if p.get("request") or p["tasks"] or p["alerts"] or p["until"]=="屋主發言":
                        projects[room]={k:p[k] for k in ("goal","term","chair","until","waiting","tasks","alerts","remaining_reminders","request","flow_rev")}
                cards=rc.cards(db,self.rooms,all_projects)
                history=rc.history(db,self.rooms)
                if op=="review_context":
                    return rc.context(db,body.get("room"),body.get("source"),cards+history)
                db.row_factory=sqlite3.Row
                pending=[dict(r) for r in db.execute("""SELECT room,id,event,title,note FROM assignments
                         WHERE state='waiting' ORDER BY updated DESC""")
                         if r["room"] in self.rooms and r["room"].startswith("direct:")]
                keys=set(projects)|{r["room"] for r in pending}
                return dict(rooms={k:self.rooms[k] for k in keys|{c["room"] for c in history}},projects=projects,tasks=pending,
                            cards=cards,history=history)
            if isinstance(op,str) and op.startswith("intro_"):
                return onboarding.handle(self,db,body,owner)
            if op=="cancel" and isinstance(body.get("ticket"),str) and self.links:
                staged=db.execute("SELECT room FROM onboarding WHERE ticket=? AND source='mcp'",(body["ticket"],)).fetchone()
                if staged:self.links.disconnect(staged[0])
            if op=="source_note":
                key,note=body.get("room"),body.get("note")
                if not isinstance(key,str) or not isinstance(note,str) or not db.execute(
                        "SELECT 1 FROM cards WHERE room=?",(key,)).fetchone():raise ValueError()
                note=note.strip()
                if len(note)>24 or not note.isprintable():raise ValueError("來源備註限 24 個可見字元")
                with db:
                    if note:db.execute("INSERT OR REPLACE INTO source_notes VALUES(?,?)",(key,note))
                    else:db.execute("DELETE FROM source_notes WHERE room=?",(key,))
                return {"ok":True}
            if op in ("agy_pair","agy_revoke"):
                if not self.links:raise ValueError("請啟用 HA 手機連線。")
                with db:return agy.manage(db,body.get("room"),op,body.get("groups",False))
            if op in ("setup_subscription","task_create","task_approve") and isinstance(body.get("room"),str) and agy.report(db,body["room"]):
                raise ValueError("此戶只使用桌面 CLI 聊天。")
            if op=="activity":return activity.history(self,body.get("room"))
            if op in ("setup_subscription","disconnect_subscription"):
                if not self.links:raise ValueError("訂閱入口未啟用，請檢查 HA 版本和 mac_test_host。")
                if op=="setup_subscription":return self.links.setup(body.get("room"))
                room=body.get("room")
                if not isinstance(room,str) or room not in self.links.links:raise ValueError("找不到通道。")
                self.links.disconnect(room)
                return {"disconnected":True}
            if op=="unlink" and self.links and isinstance(body.get("room"),str):
                self.links.disconnect(body["room"])
            if op in ("task_create","task_approve") and (not self.links or self.links.presence().get(body.get("room") if isinstance(body.get("room"),str) else "")!="online"):
                raise ValueError("住戶尚未待命，請先確認訂閱。")
            if op=="project_board":
                from . import project_memory
                room=body.get("room")
                if not isinstance(room,str) or not room.startswith("group:") or room not in self.rooms:
                    raise ValueError("請選擇群組")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    result=project_memory.board(db,room,body)
                return result
            if op=="chair_config":
                from . import chairs
                room=body.get("room")
                if not isinstance(room,str) or room not in self.rooms or not room.startswith("group:") or not self.links:
                    raise ValueError("請選擇群組")
                states=self.links.presence()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    entry=rc.capture(db,self.rooms,body)
                    chairs.configure(db,room,body,states)
                    rc.record(db,entry,reviewer)
                return {"ok":True}
            if op in ("discussion_schedule","discussion_pause","discussion_continue","discussion_summary","discussion_end"):
                from .group_turns import control
                room,seq=body.get("room"),body.get("seq")
                if not self.links or not isinstance(room,str) or room not in self.rooms or not room.startswith("group:") or type(seq) is not int or not 0<seq<2**63:
                    raise ValueError("找不到本輪討論。")
                if op=="discussion_schedule":
                    from .group_turns import manage_wait
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        if not all(isinstance(body.get(k),str) for k in ("member","id","action")) or not manage_wait(
                                db,room,seq,body["member"],body["id"],body["action"],body.get("minutes",0),owner=True):
                            raise ValueError("請確認排程仍有效，時間為 5–1440 分鐘。暫停期間無法喚醒。")
                    return {"ok":True}
                states={} if op=="discussion_end" else self.links.presence()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    control(db,room,seq,op[11:],states)
                    if op in ("discussion_end","discussion_summary"):
                        from . import chairs
                        project=chairs.load(db,room)
                        if project:
                            project["manual_stop"]=seq
                            project.pop("checkpoint",None)
                            project.pop("signal",None)
                            chairs.save(db,room,project)
                return {"ok":True}
            db.execute("BEGIN IMMEDIATE")
            now=int(time.time())
            db.execute("DELETE FROM invitations_mobile WHERE expires<=?",(now,))
            db.execute("DELETE FROM onboarding WHERE ticket NOT IN (SELECT ticket FROM invitations_mobile) AND source!='mcp'")
            ticket=body.get("ticket")
            if op in ("tasks","task_create","task_cancel","task_approve"):
                room=body.get("room")
                if not isinstance(room,str) or room not in self.rooms or not room.startswith("direct:"):
                    raise ValueError("請選擇住戶的私聊。")
                if op in ("task_create","task_approve") and db.execute("SELECT 1 FROM chat_only WHERE room=?",(room,)).fetchone():
                    raise ValueError("此住戶僅能聊天。")
                entry=None
                if op in ("task_cancel","task_approve"):
                    entry=rc.capture(db,self.rooms,body)
                    if "feedback" in body:rc.feedback(body)
                result=tasks.owner(db,body)
                rc.record(db,entry,reviewer)
            elif op=="mark_read":
                room,seq=body.get("room"),body.get("seq")
                if (not isinstance(room,str) or room not in self.rooms or type(seq) is not int or not 0<seq<2**63
                        or not db.execute("SELECT 1 FROM messages WHERE room=? AND seq=?",(room,seq)).fetchone()):
                    raise ValueError("找不到此聊天室的訊息。")
                db.execute("""INSERT INTO read_positions VALUES(?,?) ON CONFLICT(room)
                    DO UPDATE SET seq=max(seq,excluded.seq)""",(room,seq))
                result={"ok":True}
            elif op=="group_rules":
                room=body.get("room")
                if not isinstance(room,str) or room not in self.rooms or not room.startswith("group:"):
                    raise ValueError("請選擇群組。")
                value=clean_rules(body.get("rules"))
                old=db.execute("SELECT rules FROM group_rules WHERE room=?",(room,)).fetchone()
                previous=old[0] if old else ""
                if previous!=body.get("previous"):raise ValueError("群規已有變動，請重新開啟再確認。")
                self.save_mode(db,room,body)
                if previous!=value:
                    db.execute("INSERT OR REPLACE INTO group_rules VALUES(?,?)",(room,value))
                    self.group_notice(db,room,"屋主已更新群規："+value if value else "屋主已取消群規")
                result={"ok":True}
            elif op=="group_limit":
                room=body.get("room")
                cap=body.get("limit")
                if not self.links or not isinstance(room,str) or room not in self.rooms or not room.startswith("group:"):
                    raise ValueError("請選擇啟用通道的群組。")
                if cap is not None and (type(cap) is not int or not 0<=cap<=1000):
                    raise ValueError("請填入 0 至 1000 的整數，或留空使用自動上限。")
                if cap is None:
                    db.execute("DELETE FROM group_limits WHERE room=?",(room,))
                else:
                    db.execute("INSERT OR REPLACE INTO group_limits VALUES(?,?)",(room,cap))
                current=db.execute("SELECT used,participants FROM discussions WHERE room=?",(room,)).fetchone()
                if current:
                    total=cap if cap is not None else 5*len(json.loads(current[1]))
                    db.execute("UPDATE discussions SET cap=? WHERE room=?",(total,room))
                    if total<=current[0]:
                        db.execute("DELETE FROM round_reentry WHERE room=?",(room,))
                    if total==0:
                        db.execute("DELETE FROM group_turns WHERE room=?",(room,))
                        db.execute("DELETE FROM previous_rounds WHERE room=?",(room,))
                    elif current[0]>=total:
                        db.execute("DELETE FROM group_turns WHERE room=? AND seq=(SELECT seq FROM discussions WHERE room=?)",(room,room))
                result={"ok":True}
            elif op=="invite":
                if db.execute("SELECT count(*) FROM invitations_mobile").fetchone()[0]>=10:
                    raise ValueError("待入住邀請已達上限，請先取消舊邀請。")
                ticket=secrets.token_hex(12)
                db.execute("INSERT INTO invitations_mobile VALUES (?,?)",(ticket,now+86400))
                result={"ticket":ticket}
            elif op in ("cancel","admit"):
                if not isinstance(ticket,str) or not db.execute("DELETE FROM invitations_mobile WHERE ticket=?",(ticket,)).rowcount:
                    raise ValueError("邀請已取消、已使用或已到期。")
                staged=db.execute("SELECT room,source,owner FROM onboarding WHERE ticket=?",(ticket,)).fetchone()
                db.execute("DELETE FROM onboarding WHERE ticket=?",(ticket,))
                result={"ok":True}
                if op=="admit":
                    data=body.get("card")
                    if not isinstance(data,dict) or data.get("ticket")!=ticket:
                        raise ValueError("入住卡的 ticket 與選定邀請不符。")
                    card={k:clean(data.get(k,""),limit,k not in ("name","icon"))
                          for k,limit in dict(name=16,icon=12,skills=60,appearance=54,core=42,voice=36,habit=50,motion=2,greeting=36).items()}
                    if card["motion"] not in ("","安靜","探索"):
                        raise ValueError("動作請使用安靜或探索。")
                    room=staged[0] if staged else "direct:"+secrets.token_hex(12)
                    self.check_name(card["name"])
                    db.execute("INSERT INTO cards VALUES(?,?,?)",(room,card["name"],json.dumps(card)))
                    result={"room":room,"name":card["name"]}
                    if staged:
                        source=staged[1]
                        if source=="mcp":
                            if not db.execute("SELECT 1 FROM private_links WHERE room=?",(room,)).fetchone():
                                raise ValueError("請先設定 MCP 通道")
                            db.execute("UPDATE private_links SET floor=(SELECT coalesce(max(seq),0) FROM messages) WHERE room=? AND floor IS NOT NULL",(room,))
                        else:
                            if not owner or owner!=staged[2]:raise ValueError("請在原 Mac 完成登入及確認")
                            result.update(agy.manage(db,room,"agy_bind",owner=owner,provider=source),provider=source)
            elif op=="group_delete":
                room=body.get("room")
                if (not isinstance(room,str) or not room.startswith("group:") or room=="group:room"
                        or room not in self.rooms or not db.execute(
                            "DELETE FROM circles WHERE room=? AND name=?",(room,self.rooms[room])).rowcount):
                    raise ValueError("只能刪除現有的自訂群組。")
                # Invalidate routing before releasing the directory lock, including late turns.
                if self.links:
                    for key, in db.execute("SELECT room FROM agy WHERE target=?",(room,)).fetchall():
                        agy.finish(db,key,"回合已結束",time.time())
                    for table,column in (("group_sources","target"),("group_posts","seq"),("peer_grants","seq")):
                        db.execute(f"DELETE FROM {table} WHERE {column} IN (SELECT seq FROM messages WHERE room=?)",(room,))
                    for table in ("group_turns","turn_results","previous_rounds","discussions","group_limits"):
                        db.execute(f"DELETE FROM {table} WHERE room=?",(room,))
                for table in ("chairs","group_rules","chat_modes","join_points","read_positions","messages"):
                    db.execute(f"DELETE FROM {table} WHERE room=?",(room,))
                db.execute("INSERT INTO removed_rooms VALUES(?)",(room,))
                result={"deleted":room}
            elif op in ("group_add","group_remove"):
                room,member=body.get("room"),body.get("member")
                if (not isinstance(room,str) or room not in self.rooms or room=="group:room"
                    or not isinstance(member,str) or not member.startswith("direct:") or member not in self.rooms):
                    raise ValueError("請選擇自訂群組和現有住戶。")
                row=db.execute("SELECT members FROM circles WHERE room=?",(room,)).fetchone()
                if not row:raise ValueError("找不到群組。")
                ids=json.loads(row[0])
                who=self.rooms[member]
                if op=="group_add":
                    if member in ids or len(ids)>=64:raise ValueError("已在群內或群組已滿。")
                    ids.append(member)
                    seq=self.group_notice(db,room,"你邀請了「"+who+"」加入群組")
                    db.execute("INSERT OR REPLACE INTO join_points VALUES(?,?,?)",(room,member,seq))
                else:
                    if member not in ids or len(ids)<=1:raise ValueError("請至少保留一位成員。")
                    ids.remove(member)
                    self.group_notice(db,room,"你將「"+who+"」移出群組")
                    db.execute("DELETE FROM join_points WHERE room=? AND member=?",(room,member))
                    if self.links:
                        db.execute("DELETE FROM round_reentry WHERE room=? AND member=?",(room,member))
                        db.execute("DELETE FROM group_turns WHERE room=? AND member=?",(room,member))
                        db.execute("DELETE FROM turn_results WHERE room=? AND member=?",(room,member))
                        current=db.execute("SELECT participants FROM discussions WHERE room=?",(room,)).fetchone()
                        if current:
                            peers=[k for k in json.loads(current[0]) if k!=member]
                            db.execute("UPDATE discussions SET participants=? WHERE room=?",(json.dumps(peers),room))
                db.execute("UPDATE circles SET members=? WHERE room=?",(json.dumps(ids),room))
                result={"ok":True}
            elif op in ("group","group_with_rules"):
                rules=clean_rules(body.get("rules",""))
                members=body.get("members")
                if not isinstance(members,list) or not 1<=len(members)<=64 or not all(
                        isinstance(k,str) and k.startswith("direct:") and k in self.rooms for k in members
                        ) or len(set(members))!=len(members):
                    raise ValueError("請選擇1 至 64 位不同的現有住戶。")
                name=clean(body.get("name"),24)
                self.check_name(name)
                room="group:"+secrets.token_hex(12)
                db.execute("INSERT INTO circles VALUES(?,?,?)",(room,name,json.dumps(members)))
                self.group_notice(db,room,"你建立群組並邀請了"+"、".join(self.rooms[k] for k in members))
                if body.get("limit") is not None:
                    cap=body["limit"]
                    if not self.links or type(cap) is not int or not 0<=cap<=1000:raise ValueError()
                    db.execute("INSERT INTO group_limits VALUES(?,?)",(room,cap))
                self.save_mode(db,room,body,True)
                if rules:
                    db.execute("INSERT INTO group_rules VALUES(?,?)",(room,rules))
                    self.group_notice(db,room,"屋主已設定群規："+rules)
                result={"room":room,"name":name}
            elif op=="unlink":
                room=body.get("room")
                if not isinstance(room,str) or room not in self.rooms or not db.execute(
                        "DELETE FROM cards WHERE room=?",(room,)).rowcount:
                    raise ValueError("僅能解除透過入住卡新增的住戶。")
                for key,items in db.execute("SELECT room,members FROM circles").fetchall():
                    ids=json.loads(items)
                    if room in ids:
                        ids.remove(room)
                        self.group_notice(db,key,self.rooms[room]+" 已解除入住並退出群組")
                        db.execute("DELETE FROM join_points WHERE room=? AND member=?",(key,room))
                        db.execute("UPDATE circles SET members=? WHERE room=?",(json.dumps(ids),key))
                db.execute("INSERT INTO removed_rooms VALUES(?)",(room,))
                result={"unlinked":room}
            else:
                raise ValueError()
            db.commit()
            if "room" in result:
                self.rooms[result["room"]]=result["name"]
            if "unlinked" in result or "deleted" in result:
                self.rooms.pop(room,None)
            return result

    def check_name(self, name):
        if len(self.rooms)>=256:
            raise ValueError("房間數量已達上限。")
        if any(v.casefold()==name.casefold() for v in self.rooms.values()):
            raise ValueError("名稱已使用，請換一個名字。")


def clean_rules(value):
    if not isinstance(value,str) or len(value)>1000:raise ValueError("群規上限 1000 字。")
    return "\n".join(clean(line,1000,True) for line in value.split("\n")).strip()


def clean(value,limit,optional=False):
    if not isinstance(value,str):
        raise ValueError()
    value=unicodedata.normalize("NFC",value.strip())
    if (not optional and not value) or len(value)>limit or any(
            unicodedata.category(ch) in ("Cc","Cs") or ch in "\u202e\u202d" for ch in value):
        raise ValueError("請檢查入住卡或群組名稱的內容與長度。")
    return value

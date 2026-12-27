"""Opt-in, per-card OAuth and verified event delivery on the existing tunnel."""
from contextlib import closing, contextmanager
from pathlib import Path
import secrets
import shutil
import sqlite3
import threading
import time

from . import mcp, activity, group_turns, onboarding
from .bridge import Relay
from .residents import Binding, Resident


class DeliveryGate:
    """Concurrent outbound work. Drain deliveries before clearing or removing a resident."""
    def __init__(self):
        self.condition=threading.Condition()
        self.count=0
        self.paused=False

    @contextmanager
    def sending(self):
        with self.condition:
            self.condition.wait_for(lambda:not self.paused)
            self.count+=1
        try:yield
        finally:
            with self.condition:
                self.count-=1
                self.condition.notify_all()

    @contextmanager
    def drain(self):
        with self.condition:
            self.paused=True
            try:
                self.condition.wait_for(lambda:self.count==0)
                yield
            finally:
                self.paused=False
                self.condition.notify_all()


class Subscriptions:
    def __init__(self, directory, host, transport=mcp.deliver):
        self.directory = directory
        self.host = host
        self.transport = transport
        self.store = Path(directory.path)
        self.root = self.store.parent / "private-links"
        self.root.mkdir(mode=0o700,exist_ok=True)
        self.links = {}
        self.routes = {}
        self.stop = threading.Event()
        self.threads = []
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS private_links(
                room TEXT PRIMARY KEY, host TEXT, route TEXT, floor INTEGER)""")
            group_turns.install(db)
            self.pending={r:e for r,e in db.execute("SELECT room,coalesce(expires,0) FROM onboarding LEFT JOIN invitations_mobile USING(ticket) WHERE source='mcp'")}
            rows = db.execute("""SELECT room,route FROM private_links
                WHERE (room IN (SELECT room FROM cards) OR room IN (SELECT room FROM onboarding)) AND host=? AND room NOT IN
                (SELECT room FROM removed_rooms)""",(host,)).fetchall()
        for room,route in rows:
            if room in directory.rooms or room in self.pending:
                self.attach(room,route)
        directory.links = self
        thread=threading.Thread(target=group_turns.run,args=(self,),daemon=True)
        self.threads.append(thread)
        thread.start()

    def attach(self,room,route):
        Resident(room.split(":")[1],room,route,"https://"+self.host)
        prefix="/residents/"+room.split(":")[1]
        folder=self.root/route.split("/")[-1]
        if folder.is_symlink():raise ValueError("unsafe folder")
        folder.mkdir(mode=0o700,exist_ok=True)
        guard=mcp.Guard("https://"+self.host,route,folder,prefix)
        path=folder/"private.sqlite"
        archive=folder/"history.sqlite"
        probe=mcp.Probe(path,self.transport,archive)
        with closing(probe.db):
            if guard.grant.get("end",0)>time.time():
                probe.restore()
            else:
                probe.db.execute("DELETE FROM subs")
                probe.db.execute("DELETE FROM saved.renewals")
        guard.member_presence=self.member_presence
        guard.deliveries=DeliveryGate()
        link=Binding(guard,path,archive,route,self.transport)
        self.links[room]=link
        for uri in (route,guard.meta,guard.auth_meta,
                    *(prefix+"/"+op for op in ("register","authorize","approve","token"))):
            self.routes[uri]=(room,link)
        thread=threading.Thread(target=self.pump,args=(room,link),daemon=True)
        self.threads=[t for t in self.threads if t.is_alive()]+[thread]
        thread.start()
        return link

    def setup(self,room,pending=False):
        with closing(sqlite3.connect(self.store)) as db, db:
            if pending:
                row=db.execute("SELECT expires FROM onboarding JOIN invitations_mobile USING(ticket) WHERE room=? AND source='mcp'",(room,)).fetchone()
                if not row:raise ValueError()
                self.pending[room]=row[0]
            elif not isinstance(room,str) or room not in self.directory.rooms or not db.execute(
                    "SELECT 1 FROM cards WHERE room=?",(room,)).fetchone():
                raise ValueError("請選擇透過邀請建立的住戶。")
            link=self.links.get(room)
            if not link:
                if len(self.links)>=32:
                    raise ValueError("已達 32 個通道，請先解除不用的訂閱。")
                route="/mcp/"+secrets.token_urlsafe(32)
                db.execute("INSERT OR REPLACE INTO private_links VALUES(?,?,?,NULL)",
                           (room,self.host,route))
                db.commit()
                link=self.attach(room,route)
        with link.access:
            authorized=link.guard.grant.get("end",0)>time.time()
            if not authorized:
                probe=mcp.Probe(link.path,link.transport,link.archive)
                with closing(probe.db):
                    probe.db.execute("DELETE FROM subs")
                    probe.db.execute("DELETE FROM saved.renewals")
            return dict(endpoint=link.guard.resource,pin="" if authorized else link.guard.pair(),
                        authorized=authorized)

    def disconnect(self,room):
        link=self.links.get(room)
        if not link:
            return
        with link.guard.deliveries.drain(), link.access:
            link.guard.revoke()
            with closing(sqlite3.connect(self.store)) as db, db:
                activity.archive(db,room,link)
                db.execute("UPDATE assignments SET state='cancelled',note='通道已撤銷',updated=? WHERE room=? AND state NOT IN ('done','failed','cancelled')",(time.time(),room))
                db.execute("DELETE FROM turn_results WHERE member=?",(room,))
                db.execute("DELETE FROM group_turns WHERE member=?",(room,))
                db.execute("DELETE FROM round_reentry WHERE member=?",(room,))
                db.execute("DELETE FROM private_links WHERE room=?",(room,))
            self.pending.pop(room,None)
            self.links.pop(room)
            self.routes={k:v for k,v in self.routes.items() if v[1] is not link}
            link.guard.close()
            shutil.rmtree(link.path.parent)

    def clear_messages(self,room):
        link=self.links.get(room)
        if not link:return
        with link.guard.deliveries.drain(), link.access, closing(sqlite3.connect(link.path)) as db, db:
            db.execute("ATTACH DATABASE ? AS saved",(str(link.archive),))
            for table in ("inbox","msg","kinds","saved.direct","saved.notices","saved.work_journal"):
                db.execute("DELETE FROM "+table)
            db.execute("DELETE FROM trace WHERE op LIKE 'reminder_%' OR op IN ('manual_reminder','image_sent','file_sent','reply_attempt','reply_invalid','reply_storage','reply_closed','group_pass','group_read','reply_rejected','late_reply','group_no_reply','group_unread','read','replied','created_chat','created_group','group_timeout','group_failed','notice')")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capability_notes'").fetchone():
                db.execute("DELETE FROM capability_notes")
            link.guard.reset_inbox=True

    def active(self,link):
        if link.guard.stopped or link.guard.grant.get("end",0)<=time.time():
            return False
        with closing(sqlite3.connect(link.path)) as db:
            return db.execute("SELECT count(*) FROM subs WHERE expires>?",(time.time(),)).fetchone()[0]==1

    def floor(self,room):
        with closing(sqlite3.connect(self.store)) as db:
            row=db.execute("SELECT floor FROM private_links WHERE room=?",(room,)).fetchone()
            return row[0] if row else None

    def status_snapshot(self):
        with self.directory.lock:
            states=self._presence()
            return states,activity.live(self,states)

    def presence(self):
        with self.directory.lock:
            return self._presence()

    def member_presence(self,keys):
        # Called during group reads under a delivery or SQLite lock.
        # Avoid acquiring the directory lock or inspecting unrelated residents.
        result={}
        for key in keys:
            link=self.links.get(key)
            if link:
                try:
                    result[key]="線上" if self.active(link) else "離線"
                except sqlite3.Error:
                    result[key]="未知"
        return result

    def _presence(self):
        from .agy import presence
        states=presence(self.store)
        for room,link in list(self.links.items()):
            if room not in self.directory.rooms or link.guard.stopped:
                continue
            if self.floor(room) is not None:
                states[room]="online" if self.active(link) else "offline"
        return states

    def dispatch(self,request):
        item=self.routes.get(request.path.partition("?")[0])
        if not item:
            return request.respond(404,{})
        room,link=item
        listener=request.server
        with link.access:
            if link.guard.stopped or (room not in self.directory.rooms and self.pending.get(room,0)<=time.time()) or self.stop.is_set():
                return request.respond(404,{})
            link.guard.inviting=room not in self.directory.rooms
            link.guard.home = None if link.guard.inviting else getattr(self.directory, "home", None)
            request.server=link
            try:
                if request.command=="GET":
                    return mcp.GateHTTP.do_GET(request)
                return mcp.GateHTTP.do_POST(request)
            finally:
                request.server=listener

    def pump(self,room,link):
        relay=Relay(self.store,link.path,room,link.transport,link.archive)
        next_project=0
        while not self.stop.wait(.5):
            if room not in self.directory.rooms and room in self.pending and self.pending[room]<=time.time():
                with self.directory.lock:
                    if room not in self.directory.rooms:
                        self.disconnect(room)
                        with closing(sqlite3.connect(self.store)) as db,db:
                            db.execute("DELETE FROM onboarding WHERE room=?",(room,))
                        return
            with link.guard.deliveries.sending():
                if link.guard.stopped:return
                try:
                    if getattr(link.guard,"reset_inbox",False):
                        relay.inbox_cursor=0
                        link.guard.reset_inbox=False
                    if self.active(link):
                        floor=self.floor(room)
                        if floor is not None:
                            if room in self.directory.rooms:
                                self.pending.pop(room,None)
                                relay.tick(min_seq=floor)
                                if time.monotonic()>=next_project:
                                    from . import project_reports
                                    next_project=time.monotonic()+3
                                    project_reports.deliver(self.store,room,link)
                            elif room in self.pending:onboarding.deliver(self,room,link)
                            else:return
                except (OSError,ValueError,sqlite3.Error):
                    if link.guard.allow("delivery_error",1):
                        link.guard.log.warning("private_delivery_error")

    def close(self):
        self.stop.set()
        for t in self.threads:t.join()
        for link in self.links.values():
            with link.access:link.guard.close()

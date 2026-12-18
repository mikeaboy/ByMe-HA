from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from server.cleanup import Cleanup
from server.importer import install
from server.mcp import Probe
from server.vault import Vault, package, database


class CleanupTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=root=Path(d.name)
        self.peer="b"*24
        self.v=Vault(root/"vault",root,None)
        self.rooms={"direct:nakul":"Nakul","direct:"+self.peer:"Nakul","group:room":"Group"}
        self.c=Cleanup(self.v,root,self.rooms,False,"demo-only-secret-123")

    def prepare_import(self):
        files={}
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""CREATE TABLE messages(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE,room TEXT,body TEXT);
            CREATE TABLE dispatch(id TEXT PRIMARY KEY,state TEXT);""")
            for key in ["nakul",self.peer]:
                p=key+"/"
                files[p+"endpoint.json"]=json.dumps(dict(host="test.invalid",route="/mcp/"+key[0]*43)).encode()
                files[p+"profile.json"]=json.dumps(dict(id=key,name="Nakul")).encode()
                files[p+"grant.json"]=b'{"end":9999999999,"r":"secret"}'
                with closing(Probe(":memory:",archive=":memory:").db) as hist:
                    hist.execute("INSERT INTO saved.notices VALUES('1',1,'notice',0)")
                    files[p+"history.sqlite"]=hist.serialize(name="saved")
                mid="legacy:direct:"+key+":1"
                db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",(mid,"direct:"+key,key))
                db.execute("INSERT INTO dispatch VALUES(?,'historical')",(mid,))
            db.commit()
            files["messages.sqlite"]=db.serialize()
        blob=package(files,self.v.public)
        self.v.approved=hashlib.sha256(blob).hexdigest()
        source=self.root/(self.v.approved+".sealed")
        source.write_bytes(blob)
        root=self.root/"imported"
        install(files,root)
        return files,root,source,blob

    def test_remove_import_including_last_resident(self):
        files,root,source,blob=self.prepare_import()
        for key in ("nakul",self.peer):
            ticket,_=self.c.confirm("import-"+key,remove=True)
            self.c.execute(ticket,"demo-only-secret-123")
            v=Vault(self.v.root,self.root,self.v.approved)
            result=v.load_approved()
            self.assertFalse(any(k.startswith(key+"/") for k in result))
            self.assertNotIn("import-"+key,self.c.choices(result))
            self.assertFalse((root/"residents"/key).exists())
            install(result,root)
            if key=="nakul":
                self.assertEqual(result[self.peer+"/grant.json"],files[self.peer+"/grant.json"])
        self.assertEqual(v.restore()["residents"],0)
        self.assertEqual(v.restore()["messages"],0)
        self.assertEqual(source.read_bytes(),blob)

    def test_remove_live_resident(self):
        from server.residents import build,DEMO
        from server.cleanup import removed_rooms
        from server import make_server
        from contextlib import ExitStack
        root=self.root/"isolated-multi"
        root.mkdir()
        store=root/"messages.sqlite"
        with ExitStack() as stack:
            self.c.rpc=build(stack,root,DEMO,lambda:None)
            stack.enter_context(make_server(store,["x"*32],self.rooms))
            binding=self.c.rpc.bindings["nakul"]
            binding.guard.save({"end":9999999999,"r":"only-demo"})
            ticket,_=self.c.confirm("test-nakul",remove=True)
            self.c.execute(ticket,"demo-only-secret-123")
            self.assertTrue(binding.guard.stopped)
            self.assertFalse(binding.guard.grant)
            self.assertFalse(binding.path.exists())
            self.assertFalse((root/"nakul"/"grant.json").exists())
            self.assertNotIn("direct:nakul",self.rooms)
            self.assertIn("direct:"+self.peer,self.rooms)
            self.assertEqual(removed_rooms(store),{"direct:nakul"})
            self.assertNotIn("test-nakul",self.c.choices(None))

    def test_import_and_restart(self):
        files,root,source,blob=self.prepare_import()
        ticket,_=self.c.confirm("import-nakul")
        self.c.execute(ticket,"demo-only-secret-123")
        self.assertEqual(source.read_bytes(),blob)
        v=Vault(self.v.root,self.root,self.v.approved)
        result=v.load_approved()
        install(result,root)
        self.assertEqual(result[self.peer+"/history.sqlite"],files[self.peer+"/history.sqlite"])
        self.assertEqual(result[self.peer+"/grant.json"],files[self.peer+"/grant.json"])
        self.assertEqual(v.restore()["notices"],1)
        self.assertEqual(v.restore()["grants"],1)
        self.assertEqual(json.loads((root/"residents/nakul/grant.json").read_bytes()),{"end":0})
        with closing(database(result["messages.sqlite"])) as db:
            self.assertEqual(db.execute("SELECT body FROM messages").fetchall(),[(self.peer,)])
        with closing(sqlite3.connect(root/"messages.sqlite")) as db:
            self.assertEqual(db.execute("SELECT body FROM messages").fetchall(),[(self.peer,)])
        self.c.execute(self.c.confirm("import-"+self.peer)[0],"demo-only-secret-123")
        self.assertEqual(v.restore()["notices"],0)
        self.assertEqual(v.restore()["messages"],0)

    def test_room_only(self):
        folder=self.root/"isolated-multi"
        folder.mkdir()
        with closing(sqlite3.connect(folder/"messages.sqlite")) as db:
            db.execute("CREATE TABLE messages(id TEXT,room TEXT)")
            db.executemany("INSERT INTO messages VALUES(?,?)",[(k,k) for k in self.rooms])
            db.commit()
            ticket,_=self.c.confirm("test-nakul")
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],3)
            self.c.execute(ticket,"demo-only-secret-123")
            with self.assertRaises(KeyError):self.c.execute(ticket,"demo-only-secret-123")
            self.assertEqual(set(db.execute("SELECT room FROM messages")),{("direct:"+self.peer,),("group:room",)})
            with self.assertRaises(KeyError):self.c.confirm("test-../x")
            self.c.imported=True
            with self.assertRaises(KeyError):self.c.confirm("test-nakul")

    def test_password_and_opt_in(self):
        self.assertEqual(Cleanup(None,self.root,self.rooms,False).choices(None),{})
        token,_=self.c.confirm("test-nakul")
        with self.assertRaises(PermissionError):
            self.c.execute(token,"wrong")
        with self.assertRaises(KeyError):
            self.c.execute(token,"demo-only-secret-123")

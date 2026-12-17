import os
import tempfile
import unittest
from pathlib import Path
from cryptography.exceptions import InvalidTag
from migration import pack, restore, inspect_db
from server.mcp import Probe


class Snapshot(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = "nakul/notifications-" + "a"*24 + ".sqlite"
            original = root/"old.sqlite"
            db = Probe(root/"session.db", archive=original).db
            with db:
                db.execute("INSERT INTO saved.direct VALUES('a','in',1,'synthetic',1)")
            db.close()
            key = os.urandom(32)
            blob = pack({name:original}, key)
            dest = root/"restore"
            with self.assertRaises(InvalidTag):
                restore(blob[:-1]+bytes([blob[-1]^1]), key, dest)
            self.assertFalse(dest.exists())
            self.assertEqual(restore(blob,key,dest), 1)
            self.assertEqual(inspect_db(dest/name)["direct"],1)
            with self.assertRaises(FileExistsError):
                restore(blob,key,dest)
            with self.assertRaises(ValueError):
                pack({"../leak":original},key)

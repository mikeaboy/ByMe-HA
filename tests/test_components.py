import io
import json
import unittest
from unittest.mock import Mock

from codex_worker import select_worker
from updater import check


class Components(unittest.TestCase):
    def test_codex(self):
        ok = dict(online=True, isolated=True, compatible=True, chatgpt=True)
        self.assertIsNone(select_worker({}))
        self.assertEqual(select_worker(dict(ha=ok, mac=ok)), "ha")
        for key in ok:
            bad = {**ok, key: False}
            self.assertEqual(select_worker(dict(ha=bad, mac=ok)), "mac")
            self.assertIsNone(select_worker(dict(ha=bad, mac=bad)))

    def test_release(self):
        for tag, draft, pre, expected in [
            ("v0.10.0", False, False, {"version": "v0.10.0", "requires_confirmation": True}),
            ("v0.9.0", False, False, None), ("v0.8.0", False, False, None),
            ("v0.10.0", True, False, None), ("v0.10.0", False, True, None)
        ]:
            op = Mock()
            op.open.return_value = io.StringIO(json.dumps(dict(tag_name=tag,draft=draft,prerelease=pre)))
            self.assertEqual(check("0.9.0", "synthetic", op), expected)
            self.assertEqual(op.open.call_count, 1)

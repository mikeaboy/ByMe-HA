import test_antigravity as fixtures
import unittest
from server import project_reports, mcp, chairs, project_flow as f, agy
from dataclasses import replace
from unittest.mock import patch
import time, json

def run(provider, delay, mode='normal'):
    t = fixtures.ChairTests()
    t.setUp()
    try:
        events = []
        failing=False
        if provider == 'mcp':

            def transport(url, body, headers):
                events.append(json.loads(body)['data']['id'])
                return (503 if mode=="failure" and failing else 202, b"")
            with patch('threading.Thread.start'):
                t.d.change(dict(op='setup_subscription', room=t.other))
            link = t.links.links[t.other]
            t.addCleanup(link.guard.close)
            t.links.links[t.other] = replace(link, transport=transport)
            link.guard.grant = {'end': time.time() + 3600}
            probe = mcp.Probe(link.path, transport, link.archive)
            t.addCleanup(probe.db.close)
            probe.store, probe.room, probe.guard = (t.path, t.other, link.guard)
            with probe.db:
                probe.db.execute('INSERT INTO subs VALUES(?,?,?,?)', ('https://example.openai.com/test', 'abc', b'x' * 32, time.time() + 3600))
            with t.db:
                t.db.execute('UPDATE private_links SET floor=0 WHERE room=?', (t.other,))
            pair = t.pair
            t.pair = lambda key=None, groups=False: None if key == t.other else pair(key, groups)

            def rpc(name, **kw):
                q = mcp.Probe(link.path, transport, link.archive)
                q.store, q.room, q.guard = (t.path, t.other, link.guard)
                try:
                    return q.rpc('tools/call', dict(name=name, arguments=kw))
                finally:
                    q.db.close()

            def claim():
                mid = events.pop(0)
                assert not rpc('read_message', id=mid).get('isError')
                return mid

            def reply(mid, text):
                r = rpc('send_message', reply_to=mid, text=text)
                return not r.get('isError')
        else:

            def claim():
                return t.post(t.tokens[t.other])['id']

            def reply(mid, text):
                return t.post(t.tokens[t.other], 'reply', id=mid, text=text)['ok']
        t.setup_team()
        if provider != 'mcp':
            with t.db:
                t.db.execute("INSERT OR REPLACE INTO agy_desktops(room,owner,provider) VALUES(?,'test',?)", (t.other, provider))
            assert agy.provider_for(t.db, t.other) == provider
        t.flow_action('budget', limit=0, autonomous=True)
        t.do(t.key, 'assign', member='B')

        def msg(op, rev, **kw):
            return '短片進度\n[[TEAM:' + json.dumps(dict(term=t.term, op=op, id=1, revision=rev, reason='短片', **kw)) + ']]'
        assert reply(claim(), msg('accept', 1))
        t.reconnect()
        t.answer(t.key, '請回傳短片成果')
        t.reconnect()
        mid = claim()
        assert reply(mid, '還在做')
        t.quiet()
        with t.db:
            p = chairs.load(t.db, t.room)
            for i in (1800, 1200, 0):
                f.charge(p, time.time() - i)
            chairs.save(t.db, t.room, p)
        assert t.project()['remaining_reminders'] == 0
        if provider == 'mcp':

            def items():
                return json.loads(rpc('list_project_work')['content'][0]['text'])['items']

            def send(**data):
                return json.loads(rpc('report_project_work', **data)['content'][0]['text'])
            handle = items()[0]['handle']
        else:

            def items():
                return t.post(t.tokens[t.other], 'project_list')['items']

            def send(**data):
                return t.post(t.tokens[t.other], 'project_report', **data)
        def wake():
            if provider=="mcp":
                return project_reports.deliver(t.path,t.other,t.links.links[t.other])
            return t.post(t.tokens[t.other],project_reports=True)
        start=time.time()
        with patch("time.time",return_value=start+899):
            t.assertFalse(wake())
        if mode=="hold":t.action("pause")
        if mode=="restart":
            import sqlite3
            t.db.close()
            t.db=sqlite3.connect(t.path)
            t.addCleanup(t.db.close)
        failing=True
        with patch("time.time",return_value=start+901):
            if provider=="mcp" and mode=="normal":
                with patch.object(t.links.stop,"wait",side_effect=[False,True]):
                    t.links.pump(t.other,t.links.links[t.other])
                job=bool(events)
            elif mode=="race":
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(4) as pool:
                    results=list(pool.map(lambda _:wake(),range(4)))
                t.assertEqual(sum(map(bool,results)),1)
                job=next(filter(bool,results))
            else:job=wake()
            if mode=="hold":
                t.assertFalse(job)
                return
            if mode=="failure":
                if provider=="mcp":
                    t.assertFalse(job)
                    t.assertEqual(len(events),1)
                else:
                    t.post(t.tokens[t.other],"fail",id=job["id"],reason="timeout")
                t.assertFalse(wake())
                t.assertTrue(chairs.load(t.db,t.room)["tasks"][0]["alert"])
                return
            t.assertTrue(job)
            t.assertFalse(wake())
            if provider=="mcp":
                event=events.pop()
                payload=rpc("read_message",id=event)
                t.assertIn(handle,str(payload))
                t.assertFalse(reply(event,"不能當私訊回覆"))
            else:
                t.assertEqual(job["kind"],"project")
                handle=job["id"]
                t.assertFalse(t.post(t.tokens[t.key],"project_report",handle=handle,action="submit",note="別人的任務不能交件")["ok"])
            t.assertEqual(items()[0]["handle"],handle)
        if mode=="silent":
            t.watch_tick(2800)
            t.assertTrue(chairs.load(t.db,t.room)["tasks"][0]["alert"])
            with patch("time.time",return_value=start+7200):
                t.assertFalse(wake())
            return
        if mode=="loop":
            t.assertFalse(send(handle=handle,action="progress",percent=1,minutes=4,note="過早")["ok"])
            t.assertFalse(send(handle=handle,action="progress",percent=1,minutes=1441,note="超出上限")["ok"])
            for i in range(3):
                with patch("time.time",return_value=start+902+301*i):
                    if i:
                        t.assertTrue(wake())
                        handle=items()[0]["handle"]
                    t.assertTrue(send(handle=handle,action="progress",percent=10+i,minutes=5,note="僅更新進度")["ok"])
                    t.assertFalse(wake())
            with patch("time.time",return_value=start+7200):
                t.assertFalse(wake())
                task=chairs.load(t.db,t.room)["tasks"][0]
                t.assertEqual(task["wake_count"],3)
                t.assertTrue(task["alert"])
            return
        if mode == 'revoked':
            with t.db:
                t.db.execute('INSERT OR REPLACE INTO join_points(room,member,floor) VALUES(?,?,?)', (t.room, t.other, t.round_id))
            t.assertFalse(items())
            t.assertFalse(send(handle=handle, action='submit', note='失效任務不可交付')['ok'])
            return
        if mode == 'full':
            with t.db:
                t.db.execute('UPDATE discussions SET used=cap')
                t.db.execute("UPDATE round_control SET state='done'")
        if mode == 'pause':
            t.action('pause')
        if mode == 'end':
            t.action('end')
        with patch('time.time', return_value=time.time() + delay):
            if mode == 'progress':
                t.assertTrue(send(handle=handle, action='progress', note='已整理', percent=60, minutes=10)['ok'])
                t.assertEqual(t.project()['remaining_reminders'], 0)
                t.assertFalse(send(handle=handle, action='submit', note='過期版本不能交付')['ok'])
                handle = items()[0]['handle']
            if mode == 'invalid':
                t.assertNotIn('已執行', t.work(t.other, 'submit', id=1, revision=2, evidence=t.proof(t.key)))
                n = t.db.execute("select min(seq) from group_posts where speaker='B'").fetchone()[0]
                t.assertNotIn('已執行', t.work(t.other, 'submit', id=1, revision=2, evidence=n))
                t.assertFalse(send(handle=handle, action='submit', note='收到我已經接受工作')['ok'])
                t.assertEqual(t.project()['remaining_reminders'], 0)
                return
            data = dict(handle=handle, action='submit', note='短片分鏡第一秒海浪，第二至五秒呈現漁船靠岸。')
            result = send(**data)
            if mode == 'end':
                t.assertFalse(result['ok'])
                return
            t.assertTrue(result['ok'], result)
            t.assertFalse(send(**data)['ok'])
            t.assertEqual(t.db.execute("SELECT count(*) FROM messages WHERE body LIKE '%漁船靠岸%'").fetchone()[0], 1)
            t.assertEqual(t.project()['tasks'][0]['state'], '待驗收')
            t.assertEqual(t.project()['remaining_reminders'], 3)
            t.post(t.tokens[t.key], 'beat')
            t.watch_tick()
            t.reconnect()
            if mode == 'pause':
                t.assertFalse(t.post(t.tokens[t.key]).get('id'))
                return
            host = t.post(t.tokens[t.key])
            t.assertIn('待驗收', host['text'])
            t.assertIn('漁船靠岸', host['text'])
            op = dict(term=t.term, op='approve', id=1, revision=t.project()['tasks'][0]['revision'], reason='分鏡符合目標')
            t.assertTrue(t.post(t.tokens[t.key], 'reply', id=host['id'], text='驗收通過\n[[TEAM:' + json.dumps(op) + ']]')['ok'])
            t.assertEqual(t.project()['tasks'][0]['state'], '已完成')
    finally:
        t.doCleanups()

class ProjectReports(unittest.TestCase):

    def test_channels(self):
        for provider in ('agy', 'codex', 'claude', 'mcp'):
            for mode in ('normal', 'progress', 'full', 'revoked', 'pause', 'end', 'invalid', 'hold', 'loop', 'failure', 'race', 'restart', 'silent'):
                with self.subTest(provider=provider, mode=mode):
                    run(provider, 2100, mode)

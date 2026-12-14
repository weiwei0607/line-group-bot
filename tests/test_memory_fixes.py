"""稽核修復：memory_store 原文寫入／尾端讀取／watermark，sent_messages 跨行程 seq／同步寫。
全 mock，不打 Google、不打 LINE、不發 Telegram。
"""
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, SCRIPTS)
os.environ.setdefault("STATE_DB_PATH", "/tmp/_test_state.db")

import goal_tracker  # noqa: E402
import memory_store as ms  # noqa: E402
import sent_messages as sm  # noqa: E402
import utils  # noqa: E402


class FakeLog:
    """假的試算表，行為比照 Sheets values.get：尾端空儲存格被截掉、範圍尾端的空列不回傳。"""

    def __init__(self):
        self.log = [["time", "member", "msg"]]
        self.summary = [["scope", "summary", "watermark", "updated_at"]]

    def add(self, prefix, k, member="m"):
        for i in range(1, k + 1):
            self.log.append(["t", member, f"{prefix}{i:04d}"])

    def get(self, rng):
        tab, a = rng.split("!")
        rows = self.log if tab == ms.LOG_TAB else self.summary
        left, _, right = a.partition(":")
        if left == "A" and right == "A":
            return [[r[0]] if r else [] for r in rows]
        s = int(left[1:])
        e = int(right[1:]) if right[1:] else len(rows)
        out = [list(r) for r in rows[s - 1:e]]
        while out and not out[-1]:
            out.pop()
        return out

    def update(self, rng, values):
        tab, a = rng.split("!")
        rows = self.log if tab == ms.LOG_TAB else self.summary
        s = int(a.split(":")[0][1:])
        while len(rows) < s:
            rows.append([])
        rows[s - 1] = [str(x) for x in values[0]]


class MemBase(unittest.TestCase):
    def setUp(self):
        self.sheet = FakeLog()
        for p in (mock.patch.object(ms, "_values_get", self.sheet.get),
                  mock.patch.object(ms, "_values_update", self.sheet.update),
                  mock.patch.object(ms, "_ensure_tab", lambda: None),
                  mock.patch.object(ms, "_now_str", lambda: "2026-11-29 10:00"),
                  mock.patch.object(ms, "BOOTSTRAP_ROWS", 100000)):
            p.start()
        self.addCleanup(mock.patch.stopall)
        ms.reset_cache()
        ms._counter.update(n=0, fails=0)
        self.addCleanup(ms.reset_cache)


# ─── 1. 原文寫入：檢查狀態、重試、失敗告警 ───────────────────

class Resp:
    def __init__(self, status, body=None, text=""):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = text or f"status {status}"
        self._body = body or {}

    def json(self):
        return self._body


class AppendTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.alerts = []
        for p in (mock.patch.object(goal_tracker, "GOAL_SHEET_ID", "SHEET"),
                  mock.patch.object(goal_tracker, "_get_token", lambda: "tok"),
                  mock.patch.object(ms.time, "sleep", self.sleeps.append),
                  mock.patch.object(utils, "send_telegram_alert", self.alerts.append),
                  mock.patch.object(ms, "compact_if_needed", lambda *a, **k: "skipped"),
                  mock.patch.object(ms, "_now_str", lambda: "2026-11-29 10:00"),
                  mock.patch.dict(ms._role_header, {"checked": True})):
            p.start()
        self.addCleanup(mock.patch.stopall)
        utils._alert_last.clear()
        ms._counter.update(n=0, fails=0)

    def _run(self, responses, member="阿明", text="今天吃什麼"):
        it = iter(responses)

        def fake(method, url, **kw):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(ms.requests, "request", side_effect=fake) as req:
            ms.log_and_compact(member, text)
        return req

    def test_append_goes_through_checked_request(self):
        req = self._run([Resp(200)], text="=1+1")
        self.assertEqual(req.call_count, 1)
        args, kw = req.call_args
        self.assertEqual(args[0], "POST")
        self.assertIn(":append", args[1])
        self.assertIn("valueInputOption=USER_ENTERED", args[1])
        self.assertIn("A:D:append", args[1])
        self.assertEqual(kw["json"]["values"], [["2026-11-29 10:00", "阿明", "'=1+1", "user"]])
        self.assertEqual(self.alerts, [])

    def test_429_retried_with_longer_waits_then_ok(self):
        req = self._run([Resp(429), Resp(503), Resp(200)])
        self.assertEqual(req.call_count, 3)
        self.assertEqual(self.sleeps, [5, 15])
        self.assertEqual(self.alerts, [])

    def test_final_failure_logs_and_alerts_once(self):
        with self.assertLogs(ms.logger, level="ERROR") as cm:
            req = self._run([Resp(429)] * 4)
        self.assertEqual(req.call_count, 4)
        self.assertEqual(self.sleeps, [5, 15, 30])
        self.assertTrue(any("NOT saved" in line for line in cm.output))
        self.assertFalse(any("今天吃什麼" in line for line in cm.output))  # 聊天內容不進 log
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("429", self.alerts[0])
        self.assertNotIn("今天吃什麼", self.alerts[0])  # 告警不帶聊天內容
        # 第二則也失敗：冷卻期內不再發
        with self.assertLogs(ms.logger, level="ERROR"):
            self._run([Resp(429)] * 4)
        self.assertEqual(len(self.alerts), 1)

    def test_403_not_retried_but_reported(self):
        with self.assertLogs(ms.logger, level="ERROR"):
            req = self._run([Resp(403, text="The caller does not have permission")])
        self.assertEqual(req.call_count, 1)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(len(self.alerts), 1)

    def test_network_error_retried_and_url_not_leaked(self):
        boom = ms.requests.ConnectionError("https://sheets.googleapis.com/v4/spreadsheets/SHEET failed")
        with self.assertLogs(ms.logger, level="WARNING") as cm:
            req = self._run([boom, Resp(200)])
        self.assertEqual(req.call_count, 2)
        self.assertFalse(any("spreadsheets/SHEET" in line for line in cm.output))

    def test_no_sheet_id_is_silent_noop(self):
        with mock.patch.object(goal_tracker, "GOAL_SHEET_ID", ""):
            req = self._run([])
        self.assertEqual(req.call_count, 0)
        self.assertEqual(self.alerts, [])

    def test_compact_still_checked_after_append_failure(self):
        seen = []
        with mock.patch.object(ms, "compact_if_needed", lambda *a, **k: seen.append(1)):
            with self.assertLogs(ms.logger, level="ERROR"):
                self._run([Resp(403)])
        self.assertEqual(seen, [1])


# ─── 2. 積壓超過一次讀取上限時要讀到真正的尾端 ─────────────

class TailTests(MemBase):
    def test_context_is_true_tail_with_backlog(self):
        self.sheet.add("msg", 700)
        ctx = ms.build_context()
        lines = ctx.split("\n")
        self.assertEqual(lines[-1], "m：msg0700")
        self.assertEqual(len(lines) - 1, ms.CONTEXT_TAIL_LINES)
        self.assertIn("m：msg0661", lines)
        self.assertNotIn("m：msg0400", lines)

    def test_context_small_backlog_needs_one_read(self):
        self.sheet.add("msg", 50)
        ms.get_state()
        with mock.patch.object(ms, "_values_get", wraps=self.sheet.get) as g:
            ctx = ms.build_context()
        self.assertEqual(g.call_count, 1)
        self.assertTrue(ctx.endswith("m：msg0050"))

    def test_context_never_goes_before_watermark(self):
        self.sheet.add("msg", 500)
        self.sheet.update(f"{ms.SUMMARY_TAB}!A2:D2", [[ms.SCOPE, "舊摘要", 491, "x"]])
        ctx = ms.build_context()
        self.assertIn("m：msg0491", ctx)      # 第 492 列
        self.assertNotIn("m：msg0490", ctx)   # watermark 以前的已在摘要內

    def test_compact_runs_several_batches_when_window_full(self):
        self.sheet.add("msg", 700)
        calls = []
        r = ms.compact_if_needed(llm=lambda p: calls.append(p) or "• 摘要內容夠長夠長夠長")
        self.assertEqual(r, "compacted")
        self.assertEqual(len(calls), ms.MAX_BATCHES_PER_CALL)
        self.assertGreater(ms.MAX_BATCHES_PER_CALL, 1)
        self.assertEqual(ms._read_state()["watermark"], 1 + ms.MAX_BATCHES_PER_CALL * ms.MAX_BATCH_ROWS)
        # 每一批接著上一批，不重複也不跳過
        self.assertIn("msg0150", calls[0])
        self.assertNotIn("msg0150", calls[1])
        self.assertIn("msg0151", calls[1])

    def test_compact_single_batch_when_backlog_small(self):
        self.sheet.add("msg", 100)
        calls = []
        ms.compact_if_needed(llm=lambda p: calls.append(p) or "• 摘要內容夠長夠長夠長")
        self.assertEqual(len(calls), 1)
        self.assertEqual(ms._read_state()["watermark"], 1 + 90)

    def test_later_batch_failure_keeps_earlier_progress(self):
        self.sheet.add("msg", 700)
        calls = []

        def llm(p):
            calls.append(p)
            return "• 摘要內容夠長夠長夠長" if len(calls) == 1 else None

        self.assertEqual(ms.compact_if_needed(llm=llm), "compacted")
        self.assertEqual(len(calls), 2)
        self.assertEqual(ms._read_state()["watermark"], 1 + ms.MAX_BATCH_ROWS)


# ─── 3. watermark 用 Sheet 列號前進 ───────────────────────

class WatermarkTests(MemBase):
    def test_empty_message_cell_does_not_shift_watermark(self):
        self.sheet.add("a", 15)
        self.sheet.log.append(["t", "m"])          # 第 17 列：訊息欄是空的，Sheets 只回 2 欄
        self.sheet.log += [["t", "m", f"a{i:04d}"] for i in range(16, 31)]   # a0030 在第 32 列
        self.sheet.add("b", 10)
        got = []
        self.assertEqual(ms.compact_if_needed(llm=lambda p: got.append(p) or "• 第一版摘要內容喔喔喔"), "compacted")
        self.assertIn("a0030", got[0])
        self.assertNotIn("b0001", got[0])
        self.assertEqual(ms._read_state()["watermark"], 32)
        self.sheet.add("c", 30)
        self.assertEqual(ms.compact_if_needed(llm=lambda p: got.append(p) or "• 第二版摘要內容喔喔喔"), "compacted")
        self.assertNotIn("a0030", got[1])           # 不再被濃縮第二次
        self.assertIn("b0001", got[1])

    def test_fully_blank_row_keeps_position(self):
        self.sheet.add("a", 20)
        self.sheet.log.append([])                  # 整列被清空
        self.sheet.add("b", 20)
        ms.compact_if_needed(llm=lambda p: "• 第一版摘要內容喔喔喔")
        wm = ms._read_state()["watermark"]
        self.assertEqual(self.sheet.log[wm - 1][2], "b0010")   # 40 則留最近 10 則
        self.assertEqual(wm, 32)

    def test_fetch_tail_keeps_old_shape(self):
        self.sheet.add("a", 3)
        self.assertEqual(ms.fetch_tail(1), [("m", "a0001"), ("m", "a0002"), ("m", "a0003")])


# ─── 4. sent_messages：跨行程 seq、同步寫 ─────────────────

class FakeRing:
    def __init__(self):
        self.rows = {}

    def get(self, rng):
        return [self.rows[r] for r in sorted(self.rows)]

    def update(self, rng, values):
        row = int(rng.split("!")[1].split(":")[0][1:])
        self.rows[row] = [str(x) for x in values[0]]


class SentMessagesTests(unittest.TestCase):
    def setUp(self):
        self.sheet = FakeRing()
        for p in (mock.patch.object(ms, "_values_get", self.sheet.get),
                  mock.patch.object(ms, "_values_update", self.sheet.update),
                  mock.patch.object(ms, "_now_str", lambda: "2026-11-29 10:00"),
                  mock.patch.object(sm, "_ensure_tab", lambda: None)):
            p.start()
        self.addCleanup(mock.patch.stopall)
        sm.reset()
        self.addCleanup(sm.reset)

    def test_row_written_by_other_process_is_not_overwritten(self):
        with mock.patch.object(sm, "ASYNC_WRITE", False):
            sm.record([("web-1", "hi")], "C1")                       # web 行程：seq 1 → 第 2 列
            self.sheet.rows[3] = ["2", "cron-greeting", "C1", "早安", "t"]   # 排程行程寫了 seq 2
            sm.record([("web-2", "yo")], "C1")
        self.assertEqual(self.sheet.rows[3][1], "cron-greeting")
        self.assertEqual(self.sheet.rows[4][:2], ["3", "web-2"])
        sm.reset()
        self.assertEqual(sm.lookup("cron-greeting", "C1")["text"], "早安")

    def test_seq_read_failure_falls_back_to_known_seq(self):
        with mock.patch.object(sm, "ASYNC_WRITE", False):
            sm.record([("a", "1")], "C1")
            with mock.patch.object(ms, "_values_get", side_effect=ms.SheetsError("HTTP 500: boom")):
                sm.record([("b", "2")], "C1")
        self.assertEqual(self.sheet.rows[3][:2], ["2", "b"])

    def test_record_sync_writes_before_returning(self):
        self.assertTrue(sm.ASYNC_WRITE)
        with mock.patch.object(sm.threading, "Thread", side_effect=AssertionError("不該開 thread")):
            sm.record_sync([("s1", "排程訊息")], "C1")
        self.assertEqual(self.sheet.rows[2][1], "s1")
        self.assertEqual(sm.lookup("s1", "C1")["text"], "排程訊息")

    def test_record_from_response_sync(self):
        resp = mock.Mock()
        resp.json.return_value = {"sentMessages": [{"id": "77"}]}
        with mock.patch.object(sm.threading, "Thread", side_effect=AssertionError("不該開 thread")):
            sm.record_from_response(resp, [{"type": "text", "text": "晚安"}], "C1", sync=True)
        self.assertEqual(self.sheet.rows[2][1], "77")

    def test_flush_waits_for_background_write(self):
        gate = threading.Event()
        real = self.sheet.update

        def slow(rng, values):
            gate.wait(5)
            real(rng, values)

        with mock.patch.object(ms, "_values_update", slow):
            sm.record([("bg", "x")], "C1")
            self.assertEqual(self.sheet.rows, {})
            gate.set()
            sm.flush(5)
        self.assertEqual(self.sheet.rows[2][1], "bg")

    def test_short_lived_script_still_persists(self):
        """模擬排程腳本：record() 之後主程式立刻結束，背景寫入不能被砍掉。"""
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "persisted.txt")
            code = textwrap.dedent(f"""
                import sys, time
                sys.path.insert(0, {SCRIPTS!r})
                import memory_store as ms, sent_messages as sm
                ms._values_get = lambda rng: []
                def slow(rng, values):
                    time.sleep(0.5)
                    open({out!r}, "w").write(str(values[0][1]))
                ms._values_update = slow
                ms._now_str = lambda: "t"
                sm._ensure_tab = lambda: None
                sm.record([("cron-1", "早安")], "C1")
            """)
            env = dict(os.environ, GOAL_SHEET_ID="", STATE_DB_PATH=os.path.join(d, "s.db"))
            subprocess.run([sys.executable, "-c", code], check=True, timeout=60, env=env)
            self.assertTrue(os.path.exists(out))
            self.assertEqual(open(out).read(), "cron-1")


if __name__ == "__main__":
    unittest.main()

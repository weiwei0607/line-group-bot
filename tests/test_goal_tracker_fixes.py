"""目標追蹤的測試：讀取失敗不當成沒資料、設目標與查目標一致、單項進度算法、寫入試算表前的文字處理。
全部 mock，不打 Google / LINE / Gemini。
執行：python -m pytest -q tests/test_goal_tracker_fixes.py
"""
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock
from urllib.parse import unquote

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_goals.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import goal_tracker as gt  # noqa: E402
from handlers import goals as hg  # noqa: E402

CYCLE = "2026-11-21"
NOW = datetime(2026, 11, 23, 21, 0, tzinfo=gt.TW_TZ)  # 第 3/10 天


class FakeResp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = ""
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            import requests
            raise requests.HTTPError(str(self.status_code))


class FakeSheets:
    """記憶體版試算表。fail_get 設成狀態碼時，所有讀取都回該錯誤。"""

    def __init__(self, tabs=None):
        self.tabs = {k: [list(r) for r in v] for k, v in (tabs or {}).items()}
        self.fail_get = None
        self.appends = []
        self.updates = []

    @staticmethod
    def _range(url):
        return unquote(url.split("/values/")[1].split("?")[0].replace(":append", ""))

    def get(self, url, **kw):
        if self.fail_get:
            return FakeResp(self.fail_get)
        tab = self._range(url).split("!")[0]
        return FakeResp(200, {"values": [list(r) for r in self.tabs.get(tab, [])]})

    def post(self, url, json=None, **kw):
        tab = self._range(url).split("!")[0]
        self.appends.append((tab, json["values"]))
        for row in json["values"]:
            self.tabs.setdefault(tab, []).append(list(row))
        return FakeResp(200)

    def put(self, url, json=None, **kw):
        rng = self._range(url)
        tab, cells = rng.split("!")
        self.updates.append((rng, json["values"]))
        m = re.match(r"([A-Z])(\d+)", cells)
        col, row = ord(m.group(1)) - ord("A"), int(m.group(2)) - 1
        target = self.tabs[tab][row]
        for i, v in enumerate(json["values"][0]):
            while len(target) <= col + i:
                target.append("")
            target[col + i] = v
        return FakeResp(200)


class SheetsCase(unittest.TestCase):
    TABS = {}

    def setUp(self):
        self.sheets = FakeSheets(self.TABS)
        gt._goals_cache.clear()
        gt._nickname_cache.clear()
        gt._nickname_rows_cache.clear()
        for p in (
            mock.patch.object(gt, "GOAL_SHEET_ID", "sheet"),
            mock.patch.object(gt, "_get_token", return_value="tok"),
            mock.patch.object(gt, "_now", return_value=NOW),
            mock.patch.object(gt.requests, "get", side_effect=self.sheets.get),
            mock.patch.object(gt.requests, "post", side_effect=self.sheets.post),
            mock.patch.object(gt.requests, "put", side_effect=self.sheets.put),
            mock.patch("time.sleep"),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(gt._goals_cache.clear)
        self.addCleanup(gt._nickname_cache.clear)
        self.addCleanup(gt._nickname_rows_cache.clear)


# ── 共用介面：SheetsUnavailable / sheets_preflight ─────────
class TestPreflight(SheetsCase):
    TABS = {"目標": [["cycle_id", "member", "goals", "created_at"]]}

    def test_ok(self):
        self.assertIsNone(gt.sheets_preflight())

    def test_read_failure_raises(self):
        self.sheets.fail_get = 403
        with self.assertRaises(gt.SheetsUnavailable):
            gt.sheets_preflight()

    def test_auth_failure_raises(self):
        with mock.patch.object(gt, "_get_token", side_effect=gt.GoogleAuthError("Google OAuth failed: invalid_grant")):
            with self.assertRaises(gt.SheetsUnavailable):
                gt.sheets_preflight()

    def test_connection_error_raises_without_url(self):
        boom = ConnectionError("https://sheets.googleapis.com/v4/spreadsheets/SECRET_ID/values/x")
        with mock.patch.object(gt.requests, "get", side_effect=boom):
            with self.assertRaises(gt.SheetsUnavailable) as ctx:
                gt.sheets_preflight()
        self.assertNotIn("SECRET_ID", str(ctx.exception))

    def test_missing_sheet_id_raises(self):
        with mock.patch.object(gt, "GOAL_SHEET_ID", ""):
            with self.assertRaises(gt.SheetsUnavailable):
                gt.sheets_preflight()


# ── goals 2 / cron 1：讀取失敗不能當成「沒資料」 ───────────
class TestReadFailure(SheetsCase):
    TABS = {
        "目標": [["cycle_id", "member", "goals", "created_at"],
                 [CYCLE, "毛毛", "每天走 6000 步", "2026-11-21 09:00"]],
        "打卡": [["timestamp", "cycle_id", "day", "member", "content"],
                 ["2026-11-21 20:00", CYCLE, "1", "毛毛", "今天走了 8000 步"]],
        "暱稱": [["user_id", "nickname", "zodiac"], ["U" + "ab12" * 8, "毛毛", ""]],
    }

    def test_sheets_get_raises_on_error_response(self):
        self.sheets.fail_get = 500
        with self.assertRaises(gt.SheetsUnavailable):
            gt._sheets_get("tok", "目標!A:C")

    def test_failed_read_is_not_cached_as_empty(self):
        self.sheets.fail_get = 500
        self.assertEqual(gt.get_goals(CYCLE), {})      # 對外仍回 {}（相容）
        self.assertNotIn(CYCLE, gt._goals_cache)
        self.sheets.fail_get = None                     # Sheets 恢復
        self.assertEqual(gt.get_goals(CYCLE), {"毛毛": ["每天走 6000 步"]})

    def test_real_empty_is_still_cached(self):
        self.assertEqual(gt.get_goals("2026-12-01"), {})
        self.assertIn("2026-12-01", gt._goals_cache)

    def test_strict_readers_raise(self):
        self.sheets.fail_get = 503
        for fn in (gt.get_goals, gt.get_checkin_stats, gt.get_checkin_log, gt.get_today_checkins):
            with self.assertRaises(gt.SheetsUnavailable, msg=fn.__name__):
                fn(CYCLE, strict=True)
            self.assertEqual(fn(CYCLE), {}, fn.__name__)

    def test_strict_readers_raise_on_auth_error(self):
        with mock.patch.object(gt, "_get_token", side_effect=gt.GoogleAuthError("expired")):
            with self.assertRaises(gt.SheetsUnavailable):
                gt.get_goals(CYCLE, strict=True)

    def test_summary_raises_instead_of_empty_summary(self):
        self.sheets.fail_get = 500
        with self.assertRaises(gt.SheetsUnavailable):
            gt.build_summary_text(CYCLE)

    def test_nickname_failure_not_cached(self):
        uid = "U" + "ab12" * 8
        self.sheets.fail_get = 500
        self.assertIsNone(gt.get_nickname(uid))
        self.sheets.fail_get = None
        self.assertEqual(gt.get_nickname(uid), "毛毛")

    def test_set_setting_does_not_append_when_read_fails(self):
        self.sheets.fail_get = 500
        self.assertFalse(gt.set_setting("goal_reminder_last_run", "2026-11-23"))
        self.assertEqual(self.sheets.appends, [])

    def test_view_goals_reports_failure_not_empty(self):
        self.sheets.fail_get = 500
        reply = hg.handle_view_goals()
        self.assertNotIn("還沒有人設目標", reply)
        self.assertIn("讀不到", reply)

    def test_today_checkins_and_progress_report_failure(self):
        self.sheets.fail_get = 500
        self.assertNotIn("還沒有人打卡", hg.handle_today_checkins())
        self.assertNotIn("還沒有人打卡", hg.handle_cycle_progress())
        self.assertIn("讀不到", hg.handle_last_cycle())

    def test_checkin_without_goals_on_read_failure(self):
        # commands.py 在 get_goals 回 {} 時會以 user_goals=None 呼叫
        self.sheets.fail_get = 500
        reply = hg.handle_checkin("毛毛", "打卡 今天走了 8000 步", None)
        self.assertNotIn("你還沒設目標", reply)
        self.assertIn("讀不到", reply)
        self.assertEqual(self.sheets.appends, [])


    def test_checkin_recovers_when_caller_got_empty_goals(self):
        # 呼叫端拿到 {}（讀取失敗或舊快取），但試算表裡其實有目標 → 照常打卡
        gt._goals_cache[CYCLE] = (gt.time.time(), {})
        with mock.patch.object(hg, "call_gemini", return_value="加油"):
            reply = hg.handle_checkin("毛毛", "打卡 今天走了 8000 步", None)
        self.assertIn("打卡成功", reply)
        self.assertNotIn("你還沒設目標", reply)
        self.assertEqual(self.sheets.appends[-1][0], "打卡")

    def test_checkin_without_goals_still_prompts(self):
        reply = hg.handle_checkin("二毛", "打卡 跑步", None)
        self.assertIn("你還沒設目標", reply)
        self.assertEqual(self.sheets.appends, [])


# ── goals 3：set_goals 與 get_goals 取同一列 ──────────────
class TestSetGoalsConsistency(SheetsCase):
    TABS = {
        "目標": [["cycle_id", "member", "goals", "created_at"],
                 [CYCLE, "毛毛", "舊目標A", "2026-11-21 09:00"],
                 [CYCLE, "太后", "喝水", "2026-11-21 09:01"],
                 [CYCLE, "毛毛", "舊目標B", "2026-11-21 09:02"]],
    }

    def test_update_wins_with_duplicate_rows(self):
        self.assertTrue(gt.set_goals("毛毛", ["新目標"], CYCLE))
        self.assertEqual(gt.get_goals(CYCLE)["毛毛"], ["新目標"])
        self.assertEqual(gt.get_goals(CYCLE)["太后"], ["喝水"])
        self.assertEqual(self.sheets.appends, [])
        # 兩筆重複列都同步，試算表上不留舊目標
        self.assertEqual([r[2] for r in self.sheets.tabs["目標"] if r[1] == "毛毛"], ["新目標", "新目標"])

    def test_read_failure_aborts_without_append(self):
        self.sheets.fail_get = 503
        self.assertFalse(gt.set_goals("毛毛", ["新目標"], CYCLE))
        self.assertEqual(self.sheets.appends, [])
        self.assertEqual(self.sheets.updates, [])

    def test_new_member_still_appends(self):
        self.assertTrue(gt.set_goals("二毛", ["背單字"], CYCLE))
        self.assertEqual(self.sheets.appends, [("目標", [[CYCLE, "二毛", "背單字", "2026-11-23 21:00"]])])


# ── goals 4：單項目標進度 ─────────────────────────────────
class TestGoalMatching(SheetsCase):
    GOAL = "每天走 6000 步"
    TABS = {
        "目標": [["cycle_id", "member", "goals", "created_at"],
                 [CYCLE, "毛毛", "每天走 6000 步", "2026-11-21 09:00"],
                 [CYCLE, "二毛", "每天跑步30分鐘 / 每天背單字", "2026-11-21 09:00"]],
        "打卡": [["timestamp", "cycle_id", "day", "member", "content"]]
                + [[f"2026-11-{20 + d} 20:00", CYCLE, str(d), "毛毛", "今天走了 8000 步"] for d in range(1, 11)]
                + [["2026-11-21 20:00", CYCLE, "1", "二毛", "跑步"],
                   ["2026-11-22 20:00", CYCLE, "2", "二毛", "跑步"]],
    }

    def test_generic_checkins_count_toward_goal(self):
        log = {d: ["今天走了 8000 步"] for d in range(1, 11)}
        self.assertEqual(gt._goal_days_from_log(log, self.GOAL, [self.GOAL]), 10)
        # 舊呼叫方式（weekly_review 只傳兩個參數）也不能是 0
        self.assertEqual(gt._goal_days_from_log(log, self.GOAL), 10)

    def test_specific_checkin_counts_only_for_its_goal(self):
        goals = ["每天跑步30分鐘", "每天背單字"]
        log = {1: ["跑步"], 2: ["背單字 20 個"], 3: ["今天有做到"], 4: ["跑步30分鐘", "背單字"]}
        self.assertEqual(gt._goal_checked_days(log, goals[0], goals), {1, 3, 4})
        self.assertEqual(gt._goal_checked_days(log, goals[1], goals), {2, 3, 4})

    def test_matcher_is_symmetric(self):
        self.assertTrue(gt._checkin_matches_goal("跑步", "每天跑步30分鐘"))       # 打卡是目標的一部分
        self.assertTrue(gt._checkin_matches_goal("晨間跑步30分鐘完成", "每天跑步30分鐘"))  # 目標關鍵字在打卡裡
        self.assertFalse(gt._checkin_matches_goal("背單字", "每天跑步30分鐘"))

    def test_summary_shows_full_progress(self):
        text = gt.build_summary_text(CYCLE)
        line = next(l for l in text.splitlines() if "走 6000 步" in l)
        self.assertIn("10/10", line)
        self.assertNotIn("0/10 ", line.replace("10/10", ""))

    def test_view_goals_uses_same_matching(self):
        text = hg.handle_view_goals()
        self.assertIn("10/10", next(l for l in text.splitlines() if "走 6000 步" in l))
        self.assertIn("2/10", next(l for l in text.splitlines() if "跑步30分鐘" in l))
        self.assertIn("0/10", next(l for l in text.splitlines() if "背單字" in l))

    def test_checkin_reply_counts_todays_checkin(self):
        with mock.patch.object(hg, "call_gemini", return_value="加油"):
            reply = hg.handle_checkin("二毛", "打卡 跑步", ["每天跑步30分鐘", "每天背單字"])
        self.assertIn("打卡成功", reply)
        self.assertIn("共 3 天", reply)
        self.assertIn("🟩🟩🟩⬜", reply)
        self.assertIn("連續 3 天", reply)


# ── review/routing F5：目標裡的網址不能被「/」切開 ────────
class TestGoalsWithUrl(SheetsCase):
    TABS = {"目標": [["cycle_id", "member", "goals", "created_at"]]}

    def test_parse_single_goal_with_url(self):
        self.assertEqual(hg.parse_goals("看完 https://example.com/l"), ["看完 https://example.com/l"])

    def test_parse_url_between_other_goals(self):
        self.assertEqual(
            hg.parse_goals("運動 / 看完 https://a.b/c / 讀書"),
            ["運動", "看完 https://a.b/c", "讀書"],
        )

    def test_parse_url_followed_by_fullwidth_separator(self):
        self.assertEqual(
            hg.parse_goals("看完 http://a.b/c?x=1&y=2、讀書；運動"),
            ["看完 http://a.b/c?x=1&y=2", "讀書", "運動"],
        )

    def test_parse_without_url_unchanged(self):
        self.assertEqual(hg.parse_goals("1. 運動\n2、讀書/喝水；早睡;冥想、多的"),
                         ["運動", "讀書", "喝水", "早睡", "冥想"])

    def test_set_goals_reply_and_roundtrip(self):
        reply = hg.handle_set_goals("毛毛", "設目標：運動 / 看完 https://a.b/c / 讀書")
        self.assertIn("設定完成", reply)
        self.assertIn("2. 看完 https://a.b/c", reply)
        self.assertEqual(self.sheets.appends[-1][1][0][2], "運動 / 看完 https://a.b/c / 讀書")
        # 讀回來也不能把網址切開
        self.assertEqual(gt.get_goals(CYCLE)["毛毛"], ["運動", "看完 https://a.b/c", "讀書"])

    def test_single_url_goal_roundtrip(self):
        hg.handle_set_goals("毛毛", "設目標：看完 https://example.com/l")
        self.assertEqual(gt.get_goals(CYCLE)["毛毛"], ["看完 https://example.com/l"])


# ── security 6：使用者文字寫入 Sheets 前要 safe_cell ───────
class TestSafeCell(SheetsCase):
    TABS = {
        "目標": [["cycle_id", "member", "goals", "created_at"]],
        "暱稱": [["user_id", "nickname", "zodiac"]],
    }

    def _last(self):
        return self.sheets.appends[-1][1][0]

    def test_chat_log(self):
        gt.log_chat_message("=毛毛", "=_=")
        self.assertEqual(self._last()[1:], ["'=毛毛", "'=_="])
        gt.log_chat_message("毛毛", "0912345678")
        self.assertEqual(self._last()[2], "'0912345678")
        gt.log_chat_message("毛毛", "今天天氣不錯")
        self.assertEqual(self._last()[2], "今天天氣不錯")

    def test_goals(self):
        self.assertTrue(gt.set_goals("毛毛", ["=IMPORTXML(\"http://x\")"], CYCLE))
        self.assertEqual(self._last()[2], "'=IMPORTXML(\"http://x\")")
        # 更新既有列也一樣
        self.assertTrue(gt.set_goals("毛毛", ["+1"], CYCLE))
        self.assertEqual(self.sheets.updates[-1][1][0][0], "'+1")

    def test_nickname(self):
        uid = "U" + "ab12" * 8
        self.assertTrue(gt.set_nickname(uid, "=HYPERLINK(\"http://x\")"))
        self.assertEqual(self._last(), [uid, "'=HYPERLINK(\"http://x\")", ""])
        gt._nickname_rows_cache.clear()
        self.assertTrue(gt.set_nickname(uid, "@二毛"))
        self.assertEqual(self.sheets.updates[-1][1], [["'@二毛"]])

    def test_checkin_todo_and_completion(self):
        gt.add_checkin("毛毛", "+1")
        self.assertEqual(self._last()[4], "'+1")
        self.assertEqual(self._last()[1], CYCLE)        # 週期與天數欄不動
        gt.add_todo("毛毛", "2026-11-30", "=A1", "太后")
        self.assertEqual(self._last()[1:4], ["2026-11-30", "毛毛", "'=A1"])
        gt.complete_goal("毛毛", "-5kg", CYCLE)
        self.assertEqual(self._last()[2], "'-5kg")


if __name__ == "__main__":
    unittest.main()

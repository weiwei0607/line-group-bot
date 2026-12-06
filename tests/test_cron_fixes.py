"""cron 腳本稽核修復的測試。全部 mock，不打外部 API、不碰真實 Sheet。
執行：cd line-group-bot && python -m pytest -q tests/test_cron_fixes.py
"""
import contextlib
import io
import os
import runpy
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_cron.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "scripts")

import goal_tracker  # noqa: E402
import utils  # noqa: E402
import goal_reminder  # noqa: E402
import weekly_review  # noqa: E402
import silence_check  # noqa: E402
import daily_summary  # noqa: E402
import evening_greeting  # noqa: E402

TW = goal_tracker.TW_TZ
UID = "U" + "ab12" * 8
# weekly_review 只在週日（台北）推；用固定時鐘，測試不依賴今天星期幾
SUNDAY_20 = datetime(2026, 11, 22, 20, 0, tzinfo=TW)


class _Unavailable(Exception):
    pass


def u16_slice(text, index, length):
    """照 LINE 的算法（UTF-16 單位）切出 mention 指到的字串"""
    raw = text.encode("utf-16-le")
    return raw[index * 2:(index + length) * 2].decode("utf-16-le")


def quiet(fn, *a, **kw):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        fn(*a, **kw)
    return out.getvalue()


class PatchMixin:
    def patch(self, target, attr, **kw):
        p = mock.patch.object(target, attr, **kw)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def patch_preflight(self, fail=False):
        self.patch(goal_tracker, "SheetsUnavailable", new=_Unavailable, create=True)
        return self.patch(
            goal_tracker, "sheets_preflight", create=True,
            side_effect=_Unavailable("token expired") if fail else None,
        )


# ─── 1. Sheets 讀不到時不推播 ─────────────────────────────

class SheetsPreflightTest(PatchMixin, unittest.TestCase):
    def test_weekly_review_sheets_unavailable_pushes_nothing_exit_1(self):
        pre = self.patch_preflight(fail=True)
        self.patch(weekly_review, "_now", return_value=SUNDAY_20)
        # 標記是 strict 讀取、寫入失敗會重試；測試環境沒有 GOAL_SHEET_ID，不 mock 會被當成失敗
        self.patch(goal_tracker, "get_setting", return_value=None)
        self.patch(goal_tracker, "set_setting", return_value=True)
        send = self.patch(weekly_review, "send_line_message", return_value=True)
        self.patch(weekly_review, "call_gemini", return_value=None)
        for name in ("get_goals", "get_checkin_stats", "get_checkin_log", "get_completed_goals"):
            self.patch(weekly_review, name, return_value={})
        self.patch(weekly_review, "get_cycle_info", return_value=("2026-11-21", 2, 10))
        with self.assertRaises(SystemExit) as cm:
            quiet(weekly_review.main)
        self.assertEqual(cm.exception.code, 1)
        pre.assert_called_once()
        send.assert_not_called()

    def test_goal_reminder_sheets_unavailable_pushes_nothing_exit_1(self):
        pre = self.patch_preflight(fail=True)
        send = self.patch(goal_reminder, "send_line_message", return_value=True)
        self.patch(goal_reminder, "_now", return_value=datetime(2026, 11, 23, 21, 0, tzinfo=TW))
        self.patch(goal_reminder, "get_goals", return_value={})
        self.patch(goal_reminder, "get_today_checkins", return_value={})
        self.patch(goal_reminder, "get_user_id_by_nickname", return_value=None)
        self.patch(goal_reminder, "check_todos")
        self.patch(goal_tracker, "get_setting", return_value=None)
        set_setting = self.patch(goal_tracker, "set_setting", return_value=True)
        with self.assertRaises(SystemExit) as cm:
            quiet(goal_reminder.main)
        self.assertEqual(cm.exception.code, 1)
        pre.assert_called_once()
        send.assert_not_called()
        set_setting.assert_not_called()


# ─── 1b. preflight 之後的讀取失敗也不能推播（strict 讀取、先組好再推）───

def _strict_fail(value):
    """模擬 goal_tracker 的讀取函式：strict=True 時讀取失敗丟 SheetsUnavailable，否則回空值"""
    def _read(*a, strict=False, **kw):
        if strict:
            raise _Unavailable("Sheets 讀取失敗 HTTP 500")
        return value
    return _read


class StrictReadTest(PatchMixin, unittest.TestCase):
    def _reminder_setup(self, day=3, total=10, hour=21):
        self.pre = self.patch_preflight()
        self.patch(goal_reminder, "_now", return_value=datetime(2026, 11, 23, hour, 0, tzinfo=TW))
        self.patch(goal_reminder, "get_cycle_info", return_value=("2026-11-21", day, total))
        self.get_goals = self.patch(goal_reminder, "get_goals", return_value={"太后": ["每天走路"]})
        self.get_today = self.patch(goal_reminder, "get_today_checkins", return_value={"太后": "走路"})
        self.get_stats = self.patch(goal_reminder, "get_checkin_stats", return_value={"太后": ["2026-11-21"]})
        self.patch(goal_reminder, "get_user_id_by_nickname", return_value=UID)
        self.patch(goal_reminder, "get_todos_by_date",
                   return_value=[{"member": "毛毛", "content": "繳費"}])
        self.patch(goal_reminder, "get_overdue_todos", return_value=[])
        self.get_setting = self.patch(goal_tracker, "get_setting", return_value=None)
        self.set_setting = self.patch(goal_tracker, "set_setting", return_value=True)
        self.send = self.patch(goal_reminder, "send_line_message", return_value=True)

    def assertNothingPushed(self, fn):
        with self.assertRaises(SystemExit) as cm:
            quiet(fn)
        self.assertEqual(cm.exception.code, 1)
        self.send.assert_not_called()

    def test_goal_reminder_goals_read_failure_after_preflight_pushes_nothing(self):
        self._reminder_setup()
        self.get_goals.side_effect = _strict_fail({})
        self.assertNothingPushed(goal_reminder.main)
        self.set_setting.assert_not_called()

    def test_goal_reminder_checkins_read_failure_after_preflight_pushes_nothing(self):
        self._reminder_setup()
        self.get_today.side_effect = _strict_fail({})
        self.assertNothingPushed(goal_reminder.main)
        self.set_setting.assert_not_called()

    def test_goal_reminder_day1_goals_read_failure_pushes_nothing(self):
        self._reminder_setup(day=1)
        self.get_goals.side_effect = _strict_fail({})
        self.assertNothingPushed(goal_reminder.main)
        self.set_setting.assert_not_called()

    def test_goal_reminder_midcycle_stats_read_failure_pushes_nothing(self):
        # 第 5 天：每日提醒讀得到，但中期提醒的打卡統計讀不到 → 連每日提醒都不能先送出去
        self._reminder_setup(day=5)
        self.get_stats.side_effect = _strict_fail({})
        self.assertNothingPushed(goal_reminder.main)
        self.set_setting.assert_not_called()

    def test_goal_reminder_final_sprint_stats_read_failure_pushes_nothing(self):
        self._reminder_setup(day=9)
        self.get_stats.side_effect = _strict_fail({})
        self.assertNothingPushed(goal_reminder.main)
        self.set_setting.assert_not_called()

    def test_goal_reminder_last_day_summary_failure_pushes_nothing(self):
        # 最後一天：週期總結讀不到時，每日提醒不能已經先推出去（否則重跑會整包重送）
        self._reminder_setup(day=10)
        self.patch(goal_reminder, "build_summary_text", side_effect=_Unavailable("打卡 讀取失敗"))
        self.assertNothingPushed(goal_reminder.main)
        self.set_setting.assert_not_called()

    def test_goal_reminder_last_day_ok_pushes_in_original_order(self):
        self._reminder_setup(day=10)
        self.patch(goal_reminder, "build_summary_text", return_value="📊 週期總結")
        quiet(goal_reminder.main)
        texts = [c.args[0] for c in self.send.call_args_list]
        self.assertEqual(len(texts), 5)
        self.assertIn("今日打卡提醒", texts[0])
        self.assertEqual(texts[1], "📊 週期總結")
        self.assertIn("週期即將結束", texts[2])
        self.assertIn("明天待辦提醒", texts[3])
        self.assertIn("今日待辦", texts[4])
        self.set_setting.assert_called_once_with("goal_reminder_last_run", "2026-11-23")

    def test_goal_reminder_builders_read_strictly(self):
        self._reminder_setup(day=5)
        quiet(goal_reminder.main)
        for m in (self.get_goals, self.get_today, self.get_stats):
            self.assertTrue(m.call_args_list)
            for c in m.call_args_list:
                self.assertIs(c.kwargs.get("strict"), True)

    def test_goal_reminder_outside_window_skips_without_preflight(self):
        # 本來就不會送任何東西的執行，不能因為 Sheets 一時讀不到變成紅燈
        self._reminder_setup(hour=15)
        self.pre.side_effect = _Unavailable("HTTP 500")
        out = quiet(goal_reminder.main)
        self.assertIn("outside allowed window", out)
        self.pre.assert_not_called()
        self.send.assert_not_called()

    def test_goal_reminder_already_ran_skips_without_preflight(self):
        self._reminder_setup()
        self.pre.side_effect = _Unavailable("HTTP 500")
        self.get_setting.return_value = "2026-11-23"
        out = quiet(goal_reminder.main)
        self.assertIn("already ran", out)
        self.pre.assert_not_called()
        self.send.assert_not_called()

    def _weekly_setup(self):
        self.patch_preflight()
        self.patch(weekly_review, "_now", return_value=SUNDAY_20)
        # 標記是 strict 讀取、寫入失敗會重試；測試環境沒有 GOAL_SHEET_ID，不 mock 會被當成失敗
        self.patch(goal_tracker, "get_setting", return_value=None)
        self.patch(goal_tracker, "set_setting", return_value=True)
        self.patch(weekly_review, "get_cycle_info", return_value=("2026-11-21", 2, 10))
        self.readers = {
            name: self.patch(weekly_review, name, return_value={})
            for name in ("get_goals", "get_checkin_stats", "get_checkin_log")
        }
        self.patch(weekly_review, "get_completed_goals", return_value={})
        self.patch(weekly_review, "call_gemini", return_value=None)
        self.send = self.patch(weekly_review, "send_line_message", return_value=True)

    def test_weekly_review_read_failure_after_preflight_pushes_nothing(self):
        for name in ("get_goals", "get_checkin_stats", "get_checkin_log"):
            with self.subTest(reader=name):
                self._weekly_setup()
                self.readers[name].side_effect = _strict_fail({})
                self.assertNothingPushed(weekly_review.main)

    def test_weekly_review_reads_strictly(self):
        self._weekly_setup()
        quiet(weekly_review.main)
        for m in self.readers.values():
            self.assertIs(m.call_args.kwargs.get("strict"), True)


# ─── 2. LINE 推播失敗 → exit 1、不寫 last_run ─────────────

class GoalReminderPushFailureTest(PatchMixin, unittest.TestCase):
    def setUp(self):
        self.patch_preflight()
        self.patch(goal_reminder, "_now", return_value=datetime(2026, 11, 23, 21, 0, tzinfo=TW))
        self.patch(goal_reminder, "get_cycle_info", return_value=("2026-11-21", 3, 10))
        self.patch(goal_reminder, "get_goals", return_value={"太后": ["每天走路"]})
        self.patch(goal_reminder, "get_today_checkins", return_value={})
        self.patch(goal_reminder, "get_user_id_by_nickname", return_value=None)
        self.patch(goal_reminder, "get_todos_by_date", return_value=[])
        self.patch(goal_reminder, "get_overdue_todos", return_value=[])
        self.patch(goal_tracker, "get_setting", return_value=None)
        self.set_setting = self.patch(goal_tracker, "set_setting", return_value=True)

    def test_goal_reminder_push_rejected_exit_1_no_marker(self):
        self.patch(goal_reminder, "send_line_message", return_value=False)
        with self.assertRaises(SystemExit) as cm:
            quiet(goal_reminder.main)
        self.assertEqual(cm.exception.code, 1)
        self.set_setting.assert_not_called()

    def test_goal_reminder_todo_push_rejected_partial_exit_0_with_marker(self):
        # 打卡提醒成功，但待辦提醒被拒：已有一則送進群組，寫標記、exit 0，
        # 否則排程重試會把打卡提醒再推一次（只有一則都沒送出才 exit 1）
        self.patch(goal_reminder, "get_overdue_todos",
                   return_value=[{"member": "毛毛", "content": "繳費"}])
        self.patch(goal_reminder, "send_line_message", side_effect=[True, False])
        alert = self.patch(goal_reminder, "send_telegram_alert")
        out = quiet(goal_reminder.main)
        self.assertIn("1/2 LINE push(es) failed", out)
        self.set_setting.assert_called_once_with("goal_reminder_last_run", "2026-11-23")
        alert.assert_called_once()

    def test_goal_reminder_push_ok_writes_marker(self):
        send = self.patch(goal_reminder, "send_line_message", return_value=True)
        quiet(goal_reminder.main)
        send.assert_called_once()
        self.set_setting.assert_called_once_with("goal_reminder_last_run", "2026-11-23")

    def test_goal_reminder_push_returning_none_is_not_failure(self):
        # utils 還沒改成回傳 bool 時（回 None）不能被當成失敗
        self.patch(goal_reminder, "send_line_message", return_value=None)
        quiet(goal_reminder.main)
        self.set_setting.assert_called_once_with("goal_reminder_last_run", "2026-11-23")


class OtherScriptsPushFailureTest(PatchMixin, unittest.TestCase):
    def _weekly_setup(self):
        self.patch_preflight()
        self.patch(weekly_review, "_now", return_value=SUNDAY_20)
        # 標記是 strict 讀取、寫入失敗會重試；測試環境沒有 GOAL_SHEET_ID，不 mock 會被當成失敗
        self.patch(goal_tracker, "get_setting", return_value=None)
        self.patch(goal_tracker, "set_setting", return_value=True)
        self.patch(weekly_review, "call_gemini", return_value=None)
        self.patch(weekly_review, "get_cycle_info", return_value=("2026-11-21", 2, 10))
        for name in ("get_goals", "get_checkin_stats", "get_checkin_log", "get_completed_goals"):
            self.patch(weekly_review, name, return_value={})

    def test_weekly_review_push_rejected_exit_1(self):
        self._weekly_setup()
        self.patch(weekly_review, "send_line_message", return_value=False)
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as cm:
            weekly_review.main()
        self.assertEqual(cm.exception.code, 1)
        self.assertNotIn("Weekly review sent", out.getvalue())

    def test_weekly_review_push_ok_exits_normally(self):
        self._weekly_setup()
        send = self.patch(weekly_review, "send_line_message", return_value=True)
        self.assertIn("Weekly review sent", quiet(weekly_review.main))
        send.assert_called_once()

    def test_evening_greeting_push_rejected_exit_1(self):
        self.patch(evening_greeting, "_get_om_forecast", return_value=None)
        self.patch(evening_greeting, "call_gemini", return_value=None)
        self.patch(evening_greeting, "send_line_message", return_value=False)
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as cm:
            evening_greeting.main()
        self.assertEqual(cm.exception.code, 1)
        self.assertNotIn("Evening greeting sent", out.getvalue())

    def test_evening_greeting_push_ok(self):
        self.patch(evening_greeting, "_get_om_forecast", return_value=None)
        self.patch(evening_greeting, "call_gemini", return_value=None)
        send = self.patch(evening_greeting, "send_line_message", return_value=True)
        self.assertIn("Evening greeting sent", quiet(evening_greeting.main))
        send.assert_called_once()

    def _run_line_group(self, send_result):
        self.patch(utils, "call_gemini", return_value=None)
        send = self.patch(utils, "send_line_message", return_value=send_result)
        # LINE_GROUP_ID 只在這裡設：設成全域預設會讓 commands.py 的群組檢查影響其他測試檔
        with mock.patch.dict(os.environ, {"LINE_GROUP_ID": "Ctestgroup"}), \
                contextlib.redirect_stdout(io.StringIO()):
            runpy.run_path(os.path.join(SCRIPTS, "line_group.py"), run_name="__main__")
        return send

    def test_line_group_push_rejected_exit_1(self):
        with self.assertRaises(SystemExit) as cm:
            self._run_line_group(False)
        self.assertEqual(cm.exception.code, 1)

    def test_line_group_push_ok_exits_normally(self):
        send = self._run_line_group(True)
        self.assertGreaterEqual(send.call_count, 2)


# ─── 3. 週末覆盤完成率用已過天數 ──────────────────────────

class WeeklyReviewRateTest(PatchMixin, unittest.TestCase):
    def _run(self, day, goals, log, completed=None):
        self.patch_preflight()
        self.patch(weekly_review, "_now", return_value=SUNDAY_20)
        # 標記是 strict 讀取、寫入失敗會重試；測試環境沒有 GOAL_SHEET_ID，不 mock 會被當成失敗
        self.patch(goal_tracker, "get_setting", return_value=None)
        self.patch(goal_tracker, "set_setting", return_value=True)
        self.patch(weekly_review, "get_cycle_info", return_value=("2026-11-21", day, 10))
        self.patch(weekly_review, "get_goals", return_value=goals)
        self.patch(weekly_review, "get_checkin_log", return_value=log)
        self.patch(weekly_review, "get_checkin_stats",
                   return_value={m: sorted(d) for m, d in log.items()})
        self.patch(weekly_review, "get_completed_goals", return_value=completed or {})
        self.patch(weekly_review, "call_gemini", return_value=None)
        send = self.patch(weekly_review, "send_line_message", return_value=True)
        quiet(weekly_review.main)
        return send.call_args[0][0]

    def test_weekly_review_full_attendance_early_in_cycle_is_100_percent(self):
        two_days = {"2026-11-21": ["走路 30 分鐘"], "2026-11-22": ["走路 40 分鐘"]}
        text = self._run(
            day=2,
            goals={"太后": ["每天走路"], "毛毛": ["每天走路"]},
            log={"太后": dict(two_days), "毛毛": dict(two_days)},
        )
        self.assertIn("綜合完成率 100%", text)
        self.assertNotIn("再加把勁", text)
        self.assertIn("走路 2/2", text)
        self.assertIn("滿勤", text)

    def test_weekly_review_half_attendance_still_flagged(self):
        text = self._run(
            day=4,
            goals={"太后": ["每天走路"], "毛毛": ["每天走路"]},
            log={
                "太后": {f"2026-11-2{d}": ["走路"] for d in (1, 2, 3, 4)},
                "毛毛": {"2026-11-21": ["走路"]},
            },
        )
        self.assertIn("本週 MVP：太后！綜合完成率 100%", text)
        self.assertIn("💪 毛毛 再加把勁", text)
        self.assertNotIn("滿勤", text)

    def test_weekly_review_completed_goal_does_not_exceed_100_percent(self):
        text = self._run(
            day=2,
            goals={"太后": ["讀完一本書"]},
            log={},
            completed={"太后": {"讀完一本書"}},
        )
        self.assertIn("綜合完成率 100%", text)

    def test_weekly_review_no_goal_checkins_shown_over_elapsed_days(self):
        text = self._run(
            day=2, goals={},
            log={"太后": {"2026-11-21": ["散步"], "2026-11-22": ["散步"]}},
        )
        self.assertIn("太后：還沒設目標，但打卡了 2/2 天", text)


# ─── 4. @mention 位置 ────────────────────────────────────

class MentionIndexTest(PatchMixin, unittest.TestCase):
    def setUp(self):
        self.patch(goal_reminder, "get_user_id_by_nickname", return_value=UID)

    def assertMentionsPointAtNames(self, text, mentions, expected):
        self.assertEqual([u16_slice(text, m["index"], m["length"]) for m in mentions], expected)
        for m in mentions:
            self.assertEqual(m["userId"], UID)

    def test_mention_daily_reminder_points_at_name(self):
        self.patch(goal_reminder, "get_goals", return_value={"太后": ["每天走路"], "毛毛": ["每天走路"]})
        self.patch(goal_reminder, "get_today_checkins", return_value={"太后": "走路"})
        text, mentions = goal_reminder.build_daily_checkin_reminder("2026-11-21", 3, 10)
        self.assertMentionsPointAtNames(text, mentions, ["@毛毛", "@二毛"])

    def test_mention_day1_counts_utf16_units(self):
        # 標題的 🎯 在 UTF-16 佔 2 個單位
        self.patch(goal_reminder, "get_goals", return_value={})
        text, mentions = goal_reminder.build_day1_reminder("2026-11-21", 10)
        self.assertMentionsPointAtNames(text, mentions, ["@太后", "@毛毛", "@二毛"])

    def test_mention_midcycle_points_at_at_sign_not_line_start(self):
        self.patch(goal_reminder, "get_goals", return_value={"太后": ["每天走路"]})
        self.patch(goal_reminder, "get_checkin_stats",
                   return_value={"太后": ["2026-11-21", "2026-11-22", "2026-11-23"]})
        text, mentions = goal_reminder.build_midcycle_reminder("2026-11-21", 5, 10)
        self.assertEqual(len(mentions), 2)
        for m in mentions:
            self.assertEqual(u16_slice(text, m["index"], 1), "@")
        self.assertEqual({u16_slice(text, m["index"], m["length"]) for m in mentions}, {"@毛毛", "@二毛"})

    def test_mention_final_points_at_at_sign_not_line_start(self):
        self.patch(goal_reminder, "get_goals", return_value={"太后": ["每天走路"], "毛毛": ["每天走路"]})
        self.patch(goal_reminder, "get_checkin_stats",
                   return_value={"太后": ["2026-11-21", "2026-11-22"], "毛毛": ["2026-11-21"]})
        text, mentions = goal_reminder.build_final_reminder("2026-11-21", 9, 10)
        self.assertEqual(len(mentions), 3)
        self.assertEqual({u16_slice(text, m["index"], m["length"]) for m in mentions},
                         {"@太后", "@毛毛", "@二毛"})


# ─── 5. 沉默偵測：同一段沉默只提醒一次 ───────────────────

class SilenceCheckTest(PatchMixin, unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 24, 12, 0, tzinfo=TW)
        self.last = self.now - timedelta(hours=72)
        self.last_key = self.last.strftime("%Y-%m-%d %H:%M:%S")
        self.settings = {}

        class _DT(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now

        self.patch(silence_check, "datetime", new=_DT)
        self.patch(silence_check, "_now", side_effect=lambda: self.now)
        self.patch(silence_check, "get_last_activity", side_effect=lambda: self.last)
        self.patch(silence_check, "call_gemini", return_value=None)
        self.patch(goal_tracker, "get_setting",
                   side_effect=lambda k, default=None, strict=False: self.settings.get(k, default))

        def _set(k, v):
            self.settings[k] = v
            return True
        self.set_setting = self.patch(goal_tracker, "set_setting", side_effect=_set)

    def test_silence_check_nudges_once_per_silence_period(self):
        send = self.patch(silence_check, "send_line_message", return_value=True)
        quiet(silence_check.main)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(self.settings.get("silence_nudged_for"), self.last_key)

        # 隔天群組仍然沒人說話 → 不再提醒
        self.now += timedelta(days=1)
        out = quiet(silence_check.main)
        self.assertEqual(send.call_count, 1)
        self.assertIn("skipping", out)

        # 有人說話之後又安靜超過門檻 → 是新的一段沉默，可以再提醒一次
        self.last = self.now
        self.now += timedelta(hours=72)
        quiet(silence_check.main)
        self.assertEqual(send.call_count, 2)

    def test_silence_check_push_rejected_exit_1_no_marker(self):
        self.patch(silence_check, "send_line_message", return_value=False)
        with self.assertRaises(SystemExit) as cm:
            quiet(silence_check.main)
        self.assertEqual(cm.exception.code, 1)
        self.set_setting.assert_not_called()
        self.assertEqual(self.settings, {})

    def test_silence_check_push_returning_none_is_not_failure(self):
        self.patch(silence_check, "send_line_message", return_value=None)
        quiet(silence_check.main)
        self.assertEqual(self.settings.get("silence_check_last_run"), "2026-11-24")


# ─── 6. check_goals.py ───────────────────────────────────

class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class CheckGoalsTest(unittest.TestCase):
    ENV = {
        "GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "csecret",
        "GOOGLE_REFRESH_TOKEN": "rtoken", "GOAL_SHEET_ID": "sheet",
    }

    def _run(self, token_resp, values):
        import requests
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(requests, "post", return_value=token_resp), \
                mock.patch.object(requests, "get", return_value=_Resp(200, {"values": values})), \
                contextlib.redirect_stdout(out):
            try:
                runpy.run_path(os.path.join(SCRIPTS, "check_goals.py"), run_name="__main__")
            except SystemExit as exc:
                return exc.code, out.getvalue()
        return 0, out.getvalue()

    def test_check_goals_empty_goals_tab_no_name_error(self):
        code, out = self._run(_Resp(200, {"access_token": "tok"}), [["週期", "成員", "目標"]])
        self.assertEqual(code, 0)
        self.assertIn("空的", out)
        self.assertIn("結論", out)
        self.assertIn("請在群組重新輸入", out)

    def test_check_goals_oauth_failure_readable_message(self):
        code, out = self._run(
            _Resp(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}),
            [],
        )
        self.assertEqual(code, 1)
        self.assertIn("invalid_grant", out)
        self.assertIn("Token has been expired or revoked.", out)
        self.assertNotIn("csecret", out)
        self.assertNotIn("rtoken", out)


# ─── 7. daily_summary.py 失敗時 exit 1 ───────────────────

class DailySummaryExitCodeTest(PatchMixin, unittest.TestCase):
    def setUp(self):
        self.patch(daily_summary, "_now", return_value=datetime(2026, 11, 24, 23, 30, tzinfo=TW))
        self.patch(daily_summary, "send_telegram_alert")
        self.patch(daily_summary, "add_personal_memory", return_value=True)
        self.add_memory = self.patch(daily_summary, "add_memory", return_value=True)
        self.patch(goal_tracker, "get_setting", return_value=None)
        self.set_setting = self.patch(goal_tracker, "set_setting", return_value=True)

    def test_daily_summary_read_failure_exit_1(self):
        self.patch(daily_summary, "get_today_chat_logs", side_effect=RuntimeError("sheets down"))
        with self.assertRaises(SystemExit) as cm:
            quiet(daily_summary.main)
        self.assertEqual(cm.exception.code, 1)
        self.set_setting.assert_not_called()

    def test_daily_summary_empty_summary_exit_1_no_marker(self):
        self.patch(daily_summary, "get_today_chat_logs", return_value=[("太后", "今天去爬山")])
        self.patch(daily_summary, "call_gemini", return_value=None)
        with self.assertRaises(SystemExit) as cm:
            quiet(daily_summary.main)
        self.assertEqual(cm.exception.code, 1)
        self.add_memory.assert_not_called()
        self.set_setting.assert_not_called()

    def test_daily_summary_success_writes_marker(self):
        self.patch(daily_summary, "get_today_chat_logs", return_value=[("太后", "今天去爬山")])
        self.patch(daily_summary, "call_gemini", return_value="• 太后去爬山")
        quiet(daily_summary.main)
        self.add_memory.assert_called_once()
        self.set_setting.assert_called_once_with("daily_summary_last_run", "2026-11-24")

    def test_daily_summary_no_logs_still_exit_0(self):
        self.patch(daily_summary, "get_today_chat_logs", return_value=[])
        quiet(daily_summary.main)
        self.set_setting.assert_called_once_with("daily_summary_last_run", "2026-11-24")


if __name__ == "__main__":
    unittest.main()

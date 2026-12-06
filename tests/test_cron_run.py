"""五個排程腳本的 run(now) 介面測試（排程改成「時間窗內第一次 tick 就跑、一天最多一次」）。
全部 mock、固定時鐘，不打 LINE／Sheets／Gemini／Telegram。
執行：cd line-group-bot && python -m pytest -q tests/test_cron_run.py
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_cron_run.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import goal_tracker  # noqa: E402
import goal_reminder  # noqa: E402
import silence_check  # noqa: E402
import weekly_review  # noqa: E402
import weekly_quiz  # noqa: E402
import weekly_homework  # noqa: E402
import utils  # noqa: E402
import shared.alerts  # noqa: E402

TW = goal_tracker.TW_TZ
TG_TOKEN = "111:FAKE_TG_TOKEN_xyz"
GEMINI_KEY = "FAKE_GEMINI_KEY_abc123"


def tw(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=TW)


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


def quiet(fn, *a, **kw):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        result = fn(*a, **kw)
    return result, out.getvalue()


class _Base:
    """每個腳本共用的測試；子類別提供 setup_job()、時間點與錯誤型別。"""
    module = None
    error = None
    marker = None
    now = None          # 該跑的時間（台北）
    next_now = None     # 下一個該跑的日子
    wrong_now = None    # 不該跑的時間（星期或時段不對）；None 表示沒有這種限制

    def patch(self, target, attr, **kw):
        p = mock.patch.object(target, attr, **kw)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def setUp(self):
        self.settings = {}
        self.events = []
        self.read_fails = False

        def get_setting(key, default=None, strict=False):
            # 跟真的 get_setting 一樣：讀取失敗時 strict 丟 SheetsUnavailable，否則回 default
            self.events.append(("get", key, strict))
            if self.read_fails:
                if self.read_fails is not True:
                    self.read_fails -= 1  # 數字：再失敗幾次
                if strict:
                    raise goal_tracker.SheetsUnavailable("HTTP 500")
                return default
            return self.settings.get(key, default)

        self.write_fails = 0  # 數字：接下來幾次寫入失敗（回 False）；True：一直失敗

        def set_setting(key, value):
            if self.write_fails:
                if self.write_fails is not True:
                    self.write_fails -= 1
                self.events.append(("set_failed", key))
                return False
            self.events.append(("set", key))
            self.settings[key] = value
            return True

        def preflight():
            self.events.append(("preflight",))
            if self.read_fails:
                raise goal_tracker.SheetsUnavailable("HTTP 500")

        self.patch(goal_tracker, "get_setting", side_effect=get_setting)
        self.set_setting = self.patch(goal_tracker, "set_setting", side_effect=set_setting)
        self.preflight = self.patch(goal_tracker, "sheets_preflight", side_effect=preflight)
        self.push_ok = True
        self.sleep = self.patch(self.module, "_sleep")
        self.alert = self.patch(*self.alert_target())
        self.setup_job()

    # 子類別覆寫
    def alert_target(self):
        # 用既有的 Telegram 告警 helper（utils.send_telegram_alert，模組裡 import 進來的名字）
        return self.module, "send_telegram_alert"

    def setup_job(self):
        raise NotImplementedError

    def sends(self):
        return [e for e in self.events if e[0] == "send"]

    def call(self, now, **kw):
        return quiet(self.module.run, now, **kw)[0]

    # ─── 共用測試 ───
    def test_sent_and_marker_written_after_push(self):
        self.assertEqual(self.call(self.now), "sent")
        self.assertTrue(self.sends())
        self.assertEqual(self.settings[self.marker], self.now.strftime("%Y-%m-%d"))
        last_send = max(i for i, e in enumerate(self.events) if e[0] == "send")
        marker_at = self.events.index(("set", self.marker))
        self.assertGreater(marker_at, last_send, "標記要在推播成功之後才寫")

    def test_already_when_marker_is_today(self):
        self.settings[self.marker] = self.now.strftime("%Y-%m-%d")
        self.assertEqual(self.call(self.now), "already")
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_marker_from_yesterday_still_sends(self):
        self.settings[self.marker] = (self.now - timedelta(days=1)).strftime("%Y-%m-%d")
        self.assertEqual(self.call(self.now), "sent")

    def test_marker_read_failure_raises_and_sends_nothing(self):
        self.read_fails = True
        with self.assertRaises(self.error):
            self.call(self.now)
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_marker_read_failure_with_marker_set_still_raises(self):
        # 標記其實已經是今天，但讀不到：絕不能當成「還沒跑」而重送
        self.settings[self.marker] = self.now.strftime("%Y-%m-%d")
        self.read_fails = True
        with self.assertRaises(self.error):
            self.call(self.now)
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_marker_read_fails_once_then_already(self):
        self.settings[self.marker] = self.now.strftime("%Y-%m-%d")
        self.read_fails = 1
        with self.assertRaises(self.error):
            self.call(self.now)
        self.assertEqual(self.call(self.now + timedelta(minutes=10)), "already")
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_marker_read_is_strict(self):
        self.call(self.now)
        marker_reads = [e for e in self.events if e[0] == "get" and e[1] == self.marker]
        self.assertEqual(marker_reads, [("get", self.marker, True)])

    def test_marker_write_fails_twice_then_succeeds(self):
        self.write_fails = 2
        self.assertEqual(self.call(self.now), "sent")
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.settings[self.marker], self.now.strftime("%Y-%m-%d"))
        self.assertEqual(self.sleep.call_count, 2)
        self.assertLess(sum(c.args[0] for c in self.sleep.call_args_list), 10)
        self.alert.assert_not_called()

    def test_marker_write_always_fails_still_sent_and_alerts_once(self):
        self.write_fails = True
        self.assertEqual(self.call(self.now), "sent")
        self.assertEqual(len(self.sends()), 1)
        self.assertNotIn(self.marker, self.settings)
        self.alert.assert_called_once()
        msg = self.alert.call_args.args[0]
        self.assertIn(self.module.__name__, msg)
        self.assertIn("重送", msg)
        self.assertLess(sum(c.args[0] for c in self.sleep.call_args_list), 10)

    def test_main_marker_write_failure_exits_0(self):
        self.write_fails = True
        self.current = self.now  # silence_check 的假 last_activity 用
        with mock.patch.object(self.module, "_taipei", return_value=self.now), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                self.module.main()
            except SystemExit as e:
                self.assertIn(e.code, (0, None))

    def test_push_failure_raises_and_no_marker(self):
        self.push_ok = False
        with self.assertRaises(self.error):
            self.call(self.now)
        self.assertNotIn(self.marker, self.settings)
        self.set_setting.assert_not_called()

    def test_twice_same_day_sends_once(self):
        self.assertEqual(self.call(self.now), "sent")
        n = len(self.sends())
        self.assertEqual(self.call(self.now + timedelta(minutes=30)), "already")
        self.assertEqual(len(self.sends()), n)

    def test_next_day_sends_again(self):
        self.assertEqual(self.call(self.now), "sent")
        n = len(self.sends())
        self.assertEqual(self.call(self.next_now), "sent")
        self.assertGreater(len(self.sends()), n)
        self.assertEqual(self.settings[self.marker], self.next_now.strftime("%Y-%m-%d"))

    def test_wrong_time_skipped_without_sheets(self):
        if self.wrong_now is None:
            self.skipTest("沒有星期／時段限制")
        self.read_fails = True  # 本來就不送的時候，Sheets 壞了也不該變成失敗
        self.assertEqual(self.call(self.wrong_now), "skipped")
        self.assertEqual(self.sends(), [])
        self.preflight.assert_not_called()

    def test_utc_now_is_converted_to_taipei_day(self):
        utc_now = self.now.astimezone(timezone.utc)
        self.assertEqual(self.call(utc_now), "sent")
        self.assertEqual(self.settings[self.marker], self.now.strftime("%Y-%m-%d"))

    def test_run_never_calls_sys_exit(self):
        self.read_fails = True
        with mock.patch.object(sys, "exit", side_effect=AssertionError("sys.exit called")):
            with self.assertRaises(self.error):
                self.call(self.now)

    # ─── main() 對應的 exit code ───
    def _main(self, run_result=None, run_error=None, env=None):
        kw = {"side_effect": run_error} if run_error else {"return_value": run_result}
        fake_run = self.patch(self.module, "run", **kw)
        code = 0
        with mock.patch.dict(os.environ, env or {}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                self.module.main()
            except SystemExit as e:
                code = e.code if e.code is not None else 0
        return code, out.getvalue(), fake_run

    def test_main_exit_0_for_sent_already_skipped(self):
        for result in ("sent", "already", "skipped"):
            with self.subTest(result=result):
                code, _, _ = self._main(run_result=result)
                self.assertEqual(code, 0)

    def test_main_exit_1_and_prints_error(self):
        code, out, _ = self._main(run_error=self.error("boom message"))
        self.assertEqual(code, 1)
        self.assertIn("boom message", out)


# ─── goal_reminder ───────────────────────────────────────

class GoalReminderRunTest(_Base, unittest.TestCase):
    module = goal_reminder
    error = goal_reminder.GoalReminderError
    marker = "goal_reminder_last_run"
    now = tw(2026, 11, 23, 21, 5)
    next_now = tw(2026, 11, 24, 21, 5)
    wrong_now = tw(2026, 11, 23, 3, 0)   # 凌晨：時間保護

    def setup_job(self):
        self.patch(goal_reminder, "get_goals", return_value={"太后": ["每天走路"]})
        self.patch(goal_reminder, "get_today_checkins", return_value={})
        self.patch(goal_reminder, "get_user_id_by_nickname", return_value=None)
        self.todo_dates = []
        self.patch(goal_reminder, "get_todos_by_date",
                   side_effect=lambda d: self.todo_dates.append(d) or [])
        self.patch(goal_reminder, "get_overdue_todos", return_value=[])
        self.patch(goal_reminder, "send_line_message",
                   side_effect=lambda *a, **k: self.events.append(("send",)) or self.push_ok)

    def test_cycle_and_todo_dates_follow_given_clock(self):
        cycle = self.patch(goal_reminder, "get_cycle_info", return_value=("2026-11-21", 3, 10))
        self.call(self.now)
        cycle.assert_called_once()
        self.assertEqual(cycle.call_args.args[0], self.now)
        self.assertEqual(self.todo_dates, ["2026-11-24", "2026-11-23"])

    def _two_messages(self, results):
        self.patch(goal_reminder, "get_overdue_todos",
                   return_value=[{"member": "毛毛", "content": "繳費"}])
        it = iter(results)
        self.patch(goal_reminder, "send_line_message",
                   side_effect=lambda *a, **k: self.events.append(("send", next(it))) or self.events[-1][1])

    def test_partial_failure_writes_marker_alerts_once_and_no_resend(self):
        self._two_messages([True, False])
        result, out = quiet(goal_reminder.run, self.now)
        self.assertEqual(result, "sent")
        self.assertIn("1/2 LINE push(es) failed", out)
        self.assertEqual(self.settings[self.marker], self.now.strftime("%Y-%m-%d"))
        self.alert.assert_called_once()
        msg = self.alert.call_args.args[0]
        self.assertIn("goal_reminder", msg)
        self.assertIn("1/2", msg)
        self.assertNotIn("繳費", msg)  # 不帶訊息內容
        # 同一天再 tick：不再推任何一則
        self.assertEqual(self.call(self.now + timedelta(minutes=11)), "already")
        self.assertEqual(len(self.sends()), 2)

    def test_all_pushes_rejected_raises_no_marker_no_alert(self):
        self._two_messages([False, False])
        with self.assertRaises(goal_reminder.GoalReminderError):
            self.call(self.now)
        self.assertNotIn(self.marker, self.settings)
        self.alert.assert_not_called()

    def test_main_partial_failure_exits_0_and_prints_line(self):
        self._two_messages([False, True])
        with mock.patch.object(goal_reminder, "_now", return_value=self.now), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            goal_reminder.main()  # 不應 SystemExit
        self.assertIn("1/2 LINE push(es) failed", out.getvalue())
        self.assertEqual(self.settings[self.marker], self.now.strftime("%Y-%m-%d"))

    def test_all_allowed_hours_still_guarded(self):
        for h in (0, 5, 12, 18):
            with self.subTest(hour=h):
                self.assertEqual(self.call(tw(2026, 11, 23, h, 30)), "skipped")
        self.assertEqual(self.sends(), [])


# ─── silence_check ───────────────────────────────────────

class SilenceCheckRunTest(_Base, unittest.TestCase):
    module = silence_check
    error = silence_check.SilenceCheckError
    marker = "silence_check_last_run"
    now = tw(2026, 11, 24, 12, 10)
    next_now = tw(2026, 11, 25, 12, 10)
    wrong_now = None

    def setup_job(self):
        self.last = None  # None：一律當成「現在往前 72 小時」，每天都是新的一段沉默
        self.current = None

        def last_activity():
            return self.last if self.last is not None else self.current - timedelta(hours=72)

        real_run = silence_check.run

        def run_with_clock(now=None, **kw):
            self.current = now.astimezone(TW)
            return real_run(now, **kw)

        self.run_fn = run_with_clock
        self.patch(silence_check, "get_last_activity", side_effect=last_activity)
        self.patch(silence_check, "call_gemini", return_value=None)
        self.patch(silence_check, "send_line_message",
                   side_effect=lambda *a, **k: self.events.append(("send",)) or self.push_ok)

    def call(self, now, **kw):
        return quiet(self.run_fn, now, **kw)[0]

    def test_not_silent_is_skipped_without_marker(self):
        self.last = self.now - timedelta(hours=2)
        self.assertEqual(self.call(self.now), "skipped")
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_same_silence_period_nudged_once_then_skipped(self):
        self.last = self.now - timedelta(hours=72)
        self.assertEqual(self.call(self.now), "sent")
        self.assertEqual(self.call(self.next_now), "skipped")
        self.assertEqual(len(self.sends()), 1)

    def test_silence_hours_env_read_at_call_time(self):
        self.last = self.now - timedelta(hours=72)
        with mock.patch.dict(os.environ, {"SILENCE_HOURS": "100"}):
            self.assertEqual(self.call(self.now), "skipped")
        with mock.patch.dict(os.environ, {"SILENCE_HOURS": "48"}):
            self.assertEqual(self.call(self.now), "sent")

    def test_nudged_for_read_failure_raises_and_sends_nothing(self):
        # 「這段沉默已提醒過」讀不到時不能當成沒提醒過
        def get_setting(key, default=None, strict=False):
            if key == "silence_nudged_for":
                raise goal_tracker.SheetsUnavailable("HTTP 500")
            return self.settings.get(key, default)
        self.patch(goal_tracker, "get_setting", side_effect=get_setting)
        with self.assertRaises(self.error):
            self.call(self.now)
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_no_last_activity_is_skipped(self):
        self.patch(silence_check, "get_last_activity", return_value=None)
        self.assertEqual(self.call(self.now), "skipped")
        self.assertEqual(self.sends(), [])


# ─── weekly_review ───────────────────────────────────────

class WeeklyReviewRunTest(_Base, unittest.TestCase):
    module = weekly_review
    error = weekly_review.WeeklyReviewError
    marker = "weekly_review_last_run"
    now = tw(2026, 11, 22, 20, 5)        # 週日
    next_now = tw(2026, 11, 29, 20, 5)   # 下一個週日
    wrong_now = tw(2026, 11, 23, 20, 5)  # 週一

    def setup_job(self):
        self.patch(weekly_review, "get_cycle_info", return_value=("2026-11-21", 2, 10))
        self.patch(weekly_review, "get_cycle_total", return_value=10)
        for name in ("get_goals", "get_checkin_stats", "get_checkin_log", "get_completed_goals"):
            self.patch(weekly_review, name, return_value={})
        self.patch(weekly_review, "call_gemini", return_value=None)
        self.patch(weekly_review, "send_line_message",
                   side_effect=lambda *a, **k: self.events.append(("send",)) or self.push_ok)

    def test_force_skips_weekday_check_but_not_marker(self):
        self.assertEqual(self.call(self.wrong_now, force=True), "sent")
        self.assertEqual(self.call(self.wrong_now, force=True), "already")
        self.assertEqual(len(self.sends()), 1)

    def test_main_passes_force_run_env(self):
        _, _, fake_run = self._main(run_result="sent", env={"FORCE_RUN": "1"})
        self.assertIs(fake_run.call_args.kwargs.get("force"), True)
        _, _, fake_run = self._main(run_result="sent", env={"FORCE_RUN": ""})
        self.assertIs(fake_run.call_args.kwargs.get("force"), False)


# ─── weekly_quiz／weekly_homework（Telegram）──────────────

class _TelegramBase(_Base):
    def alert_target(self):
        # quiz/homework 在 workflow 只裝 requests，用不依賴 utils 的 shared.alerts
        return shared.alerts, "send_telegram_alert"

    def setup_job(self):
        self.gemini_resp = _Resp(200, {"candidates": [{"content": {"parts": [{"text": "內容"}]}}]})
        self.tg_calls = []

        def fake_post(url, *a, **kw):
            if "generativelanguage.googleapis.com" in url:
                return self.gemini_resp
            if "api.telegram.org" in url:
                self.events.append(("send",))
                self.tg_calls.append(kw)
                if isinstance(self.push_ok, BaseException):
                    raise self.push_ok
                return _Resp(200 if self.push_ok else 401, {})
            raise AssertionError("unexpected POST")

        self.patch(self.module.requests, "post", side_effect=fake_post)
        p = mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": TG_TOKEN, "TELEGRAM_CHAT_ID": "424242", "GEMINI_API_KEY": GEMINI_KEY,
        })
        p.start()
        self.addCleanup(p.stop)

    def test_generation_failure_raises_no_send_no_marker(self):
        self.gemini_resp = _Resp(500, {})
        with self.assertRaises(self.error):
            self.call(self.now)
        self.assertEqual(self.sends(), [])
        self.set_setting.assert_not_called()

    def test_telegram_exception_does_not_leak_token(self):
        import requests
        self.push_ok = requests.ConnectionError(f"Max retries exceeded with url: /bot{TG_TOKEN}/sendMessage")
        with self.assertRaises(self.error) as cm:
            self.call(self.now)
        self.assertNotIn(TG_TOKEN, str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)
        self.assertTrue(cm.exception.__suppress_context__)
        self.set_setting.assert_not_called()

    def test_env_read_at_call_time(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": "777"}):
            self.assertEqual(self.call(self.now), "sent")
        self.assertEqual(self.tg_calls[0]["data"]["chat_id"], "777")

    def test_force_skips_weekday_check_but_not_marker(self):
        self.assertEqual(self.call(self.wrong_now, force=True), "sent")
        self.assertEqual(self.call(self.wrong_now, force=True), "already")
        self.assertEqual(len(self.sends()), 1)

    def test_main_passes_force_run_env(self):
        _, _, fake_run = self._main(run_result="sent", env={"FORCE_RUN": "1"})
        self.assertIs(fake_run.call_args.kwargs.get("force"), True)

    def test_main_generation_failure_prints_nothing_extra(self):
        # 生成失敗的原因已經由 get_quiz()/get_homework() 印過，main 不再多印一行
        code, out, _ = self._main(run_error=self.error())
        self.assertEqual(code, 1)
        self.assertEqual(out, "")


class WeeklyQuizRunTest(_TelegramBase, unittest.TestCase):
    module = weekly_quiz
    error = weekly_quiz.WeeklyQuizError
    marker = "weekly_quiz_last_run"
    now = tw(2026, 11, 22, 10, 5)        # 週日
    next_now = tw(2026, 11, 29, 10, 5)
    wrong_now = tw(2026, 11, 21, 10, 5)  # 週六


class WeeklyHomeworkRunTest(_TelegramBase, unittest.TestCase):
    module = weekly_homework
    error = weekly_homework.WeeklyHomeworkError
    marker = "weekly_homework_last_run"
    now = tw(2026, 11, 23, 9, 5)         # 週一
    next_now = tw(2026, 11, 30, 9, 5)
    wrong_now = tw(2026, 11, 22, 9, 5)   # 週日


if __name__ == "__main__":
    unittest.main()

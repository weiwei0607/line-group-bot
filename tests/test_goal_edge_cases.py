"""goal_tracker / media 的邊角修正：無效到期日不算逾期、2/29 生日、去背背景執行緒失敗要回報。
全部 mock。執行：python -m pytest -q tests/test_goal_edge_cases.py
"""
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_edge.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import goal_tracker as gt  # noqa: E402
from handlers import media  # noqa: E402


def _todo(date):
    return {"row": 2, "date": date, "member": "A", "content": "x", "status": "待辦", "created_by": ""}


class TestOverdue(unittest.TestCase):
    def _run(self, todos):
        now = datetime(2026, 12, 6, 21, 0, tzinfo=gt.TW_TZ)
        with mock.patch.object(gt, "_now", return_value=now), \
             mock.patch.object(gt, "get_todos", return_value=todos):
            return gt.get_overdue_todos()

    def test_empty_or_garbage_date_not_overdue(self):
        self.assertEqual(self._run([_todo(""), _todo("明天"), _todo("2026/12/01")]), [])

    def test_real_past_date_is_overdue_and_today_is_not(self):
        r = self._run([_todo("2026-12-05"), _todo("2026-12-06"), _todo("2026-12-07")])
        self.assertEqual([t["date"] for t in r], ["2026-12-05"])


class TestLeapBirthday(unittest.TestCase):
    def _names(self, now):
        rows = [["h"], ["u1", "小明", "", "02-29"], ["u2", "小華", "", "02-28"], ["u3", "小美", "", "03-01"]]
        with mock.patch.object(gt, "GOAL_SHEET_ID", "sid"), \
             mock.patch.object(gt, "_now", return_value=now), \
             mock.patch.object(gt, "_get_nickname_rows", return_value=("t", rows)):
            return gt.get_today_birthdays()

    def test_non_leap_0228_includes_0229(self):
        self.assertEqual(self._names(datetime(2027, 2, 28, 8, tzinfo=gt.TW_TZ)), ["小明", "小華"])

    def test_non_leap_0301_not_0229(self):
        self.assertEqual(self._names(datetime(2027, 3, 1, 8, tzinfo=gt.TW_TZ)), ["小美"])

    def test_leap_year_0229_only_0229(self):
        self.assertEqual(self._names(datetime(2028, 2, 29, 8, tzinfo=gt.TW_TZ)), ["小明"])

    def test_leap_year_0228_unchanged(self):
        self.assertEqual(self._names(datetime(2028, 2, 28, 8, tzinfo=gt.TW_TZ)), ["小華"])

    def test_0229_cell_in_sheet_date_formats(self):
        # 生日欄被試算表轉成日期顯示（功能分支的 _birthday_mmdd）時也要算到 2/28
        for cell in ("2/29", "2028/2/29", "2028-02-29"):
            rows = [["h"], ["u1", "小明", "", cell]]
            with mock.patch.object(gt, "GOAL_SHEET_ID", "sid"), \
                 mock.patch.object(gt, "_now", return_value=datetime(2027, 2, 28, 8, tzinfo=gt.TW_TZ)), \
                 mock.patch.object(gt, "_get_nickname_rows", return_value=("t", rows)):
                self.assertEqual(gt.get_today_birthdays(), ["小明"], cell)


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


class TestRemoveBgThread(unittest.TestCase):
    def _run(self, push):
        api = types.ModuleType("api_helpers")
        api.remove_background = mock.Mock(side_effect=RuntimeError("boom SECRET"))
        lp = types.ModuleType("line_push")
        lp.reply_text = mock.Mock()
        cm = types.ModuleType("commands")
        cm._push_messages = push
        ev = types.SimpleNamespace(
            reply_token="tok", message=types.SimpleNamespace(id="m1"),
            source=types.SimpleNamespace(user_id="U-edge-bg", group_id="G1"))
        with mock.patch.dict(sys.modules, {"api_helpers": api, "line_push": lp, "commands": cm}), \
             mock.patch.object(media, "_download_content", return_value=b"b"), \
             mock.patch.object(media, "remove_bg_get", return_value=True), \
             mock.patch.object(media, "remove_bg_set"), \
             mock.patch.object(media.threading, "Thread", _SyncThread):
            media.handle_image(ev, None)

    def test_failure_pushes_one_short_message(self):
        push = mock.Mock()
        self._run(push)
        push.assert_called_once()
        text = push.call_args[0][0][0]["text"]
        self.assertNotIn("SECRET", text)
        self.assertLess(len(text), 40)

    def test_failure_of_error_push_does_not_raise(self):
        self._run(mock.Mock(side_effect=RuntimeError("push down")))


if __name__ == "__main__":
    unittest.main()

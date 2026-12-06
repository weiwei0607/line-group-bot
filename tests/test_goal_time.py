"""目標追蹤的日期／時間運算測試：試算表回傳的日期格式、十日週期、週界線、設定讀取。
時鐘全部 mock，不打 Google。
執行：python -m pytest -q tests/test_goal_time.py
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_goaltime.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import goal_tracker as gt  # noqa: E402

TW = gt.TW_TZ
START = datetime(2026, 12, 10, 0, 0, tzinfo=TW)   # 跨 12/31→1/1 與 1 月底
HOURS = 50 * 24


def _hours():
    for h in range(HOURS):
        yield START + timedelta(hours=h)


def _serial(dt):
    """Sheets 序號（1899-12-30 起算的天數）。"""
    naive = dt.astimezone(TW).replace(tzinfo=None)
    return (naive - datetime(1899, 12, 30)).total_seconds() / 86400


def _display_formats(dt, with_time=True):
    """同一個寫入值，Sheets 可能回傳的各種顯示格式。"""
    d = dt.astimezone(TW)
    out = [d.strftime("%Y-%m-%d"), f"{d.year}/{d.month}/{d.day}", f"{d.month}/{d.day}/{d.year}",
           d.strftime("%Y/%m/%d")]
    if with_time:
        out = [d.strftime("%Y-%m-%d %H:%M"), d.strftime("%Y-%m-%d %H:%M:%S"),
               f"{d.year}/{d.month}/{d.day} {d.hour}:{d.minute:02d}:{d.second:02d}",
               f"{d.month}/{d.day}/{d.year} {d.hour}:{d.minute:02d}:{d.second:02d}",
               f"{d.year}/{d.month}/{d.day} 下午 {((d.hour - 1) % 12) + 1}:{d.minute:02d}:00"
               if d.hour >= 12 else f"{d.year}/{d.month}/{d.day} 上午 {d.hour % 12 or 12}:{d.minute:02d}:00",
               _serial(d), str(_serial(d))]
    else:
        out += [int(_serial(d)), str(int(_serial(d)))]
    return out


class SheetMixin:
    def setUp(self):
        self.tabs = {}
        self._patches = [
            mock.patch.object(gt, "GOAL_SHEET_ID", "sheet"),
            mock.patch.object(gt, "_get_token", return_value="tok"),
            mock.patch.object(gt, "_sheets_get", side_effect=self._get),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def _get(self, token, range_):
        return [list(r) for r in self.tabs.get(range_.split("!")[0], [])]

    def at(self, now):
        return mock.patch.object(gt, "_now", return_value=now)


class TestParser(unittest.TestCase):
    def test_formats(self):
        dt = datetime(2026, 12, 6, 21, 3, 11, tzinfo=TW)
        for v in _display_formats(dt):
            p = gt.parse_sheet_datetime(v)
            self.assertIsNotNone(p, v)
            self.assertEqual(p.tzinfo.utcoffset(p), timedelta(hours=8), v)
            self.assertEqual((p.year, p.month, p.day, p.hour), (2026, 12, 6, 21), v)
        for v in _display_formats(dt, with_time=False):
            self.assertEqual(gt.parse_sheet_datetime(v).date(), dt.date(), v)

    def test_garbage(self):
        for v in (None, "", "abc", "13/45/2026", "打卡", "5", 3, "阿明", "12/6", "2026",
                  "0912345678", "0912-345-678", "+886912345678", "12", "2026年13月6日"):
            self.assertIsNone(gt.parse_sheet_datetime(v), v)

    def test_chinese_and_iso_tz_forms(self):
        cases = {
            "2026年12月6日": (2026, 12, 6, 0, 0),
            "2026年12月6日 21:03:11": (2026, 12, 6, 21, 3),
            "2026年12月6日 下午9:03:11": (2026, 12, 6, 21, 3),
            "2026年12月6日下午9:03": (2026, 12, 6, 21, 3),
            "2026年12月6日 上午12:05": (2026, 12, 6, 0, 5),
            "2026-12-06T21:03:11+08:00": (2026, 12, 6, 21, 3),
            "2026-12-06T21:03:11+0800": (2026, 12, 6, 21, 3),
            # UTC 16:30 = 台北隔天 00:30
            "2026-12-31T16:30:00Z": (2027, 1, 1, 0, 30),
            "2026-12-06T13:03:11.123Z": (2026, 12, 6, 21, 3),
            "2026-12-06T08:00:00-05:00": (2026, 12, 6, 21, 0),
        }
        for v, want in cases.items():
            p = gt.parse_sheet_datetime(v)
            self.assertIsNotNone(p, v)
            self.assertEqual(p.utcoffset(), timedelta(hours=8), v)
            self.assertEqual((p.year, p.month, p.day, p.hour, p.minute), want, v)

    def test_no_day_month_guess(self):
        # 6/12/2026 一律當 M/D/Y（6 月 12 日），不猜 D/M/Y
        self.assertEqual(gt.parse_sheet_datetime("6/12/2026").date(), datetime(2026, 6, 12).date())

    def test_fast_path_matches_slow_path(self):
        cells = []
        for now in list(_hours())[::3]:
            cells += [str(x) for x in _display_formats(now)]
            cells += [str(x) for x in _display_formats(now, with_time=False)]
        cells += ["2026-02-30", "2026-02-30 10:00", "2026-12-06 25:00", "2026-12-06 21:61",
                  "2026-12-06 21:03:61", "0000-01-01", " 2026-12-06 ", "2026-12-06T21:03:11Z",
                  "2026年12月6日 下午9:03", "abc", ""]
        for c in cells:
            slow = gt.parse_sheet_datetime(c)
            self.assertEqual(gt._cell_date(c), slow.strftime("%Y-%m-%d") if slow else None, c)

    def test_fast_path_used_for_written_format(self):
        with mock.patch.object(gt, "parse_sheet_datetime", side_effect=AssertionError("slow")):
            self.assertEqual(gt._cell_date("2026-12-06 21:03"), "2026-12-06")
            self.assertEqual(gt._cell_date("2026-12-06"), "2026-12-06")


class TestCycleProperties(unittest.TestCase):
    def test_every_hour(self):
        prev = None
        for now in _hours():
            cid, day, total = gt.get_cycle_info(now)
            self.assertTrue(1 <= day <= total, (now, day, total))
            self.assertEqual(gt.get_cycle_total(cid), total)
            # 同一時刻用 UTC 表示也要得到台北的週期
            self.assertEqual(gt.get_cycle_info(now.astimezone(timezone.utc)), (cid, day, total), now)
            if prev is not None:
                pcid, pday, pdate = prev
                if now.date() == pdate:
                    self.assertEqual((cid, day), (pcid, pday))
                elif cid == pcid:
                    self.assertEqual(day, pday + 1)
                else:
                    self.assertEqual(day, 1)
                    with mock.patch.object(gt, "_now", return_value=now - timedelta(days=1)):
                        self.assertEqual(gt.get_next_cycle_id(), cid)
                    with mock.patch.object(gt, "_now", return_value=now):
                        self.assertEqual(gt.get_last_cycle_id(), pcid)
            prev = (cid, day, now.date())

    def test_year_end(self):
        self.assertEqual(gt.get_cycle_info(datetime(2026, 12, 31, 23, 59, tzinfo=TW)), ("2026-12-21", 11, 11))
        self.assertEqual(gt.get_cycle_info(datetime(2027, 1, 1, 0, 0, tzinfo=TW)), ("2027-01-01", 1, 10))
        # UTC 16:30 12/31 = 台北 1/1 00:30
        self.assertEqual(gt.get_cycle_info(datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc)),
                         ("2027-01-01", 1, 10))
        with mock.patch.object(gt, "_now", return_value=datetime(2026, 12, 31, 22, tzinfo=TW)):
            self.assertEqual(gt.get_next_cycle_start(), "1/1")
            self.assertEqual(gt.get_next_cycle_id(), "2027-01-01")


class TestTodayClassification(SheetMixin, unittest.TestCase):
    def test_chat_written_now_is_today_in_any_format(self):
        for now in list(_hours())[::5]:
            written = now - timedelta(minutes=0)
            yesterday = now - timedelta(days=1)
            for fmt in _display_formats(written):
                self.tabs["聊天記錄"] = [["時間", "成員", "訊息"],
                                     [_display_formats(yesterday)[0], "舊", "昨天"],
                                     [fmt, "阿明", "今天"]]
                with self.at(now):
                    self.assertEqual(gt.get_today_chat_logs(), [("阿明", "今天")], (now, fmt))

    def test_checkins_with_cycle_id_as_date_cell(self):
        now = datetime(2026, 12, 6, 21, tzinfo=TW)
        cid, day, _ = gt.get_cycle_info(now)
        for fmt in _display_formats(datetime(2026, 12, 1, tzinfo=TW), with_time=False):
            self.tabs["打卡"] = [["t", "c", "d", "m", "x"], ["2026/12/6 21:00:00", fmt, str(day), "阿明", "跑步"]]
            self.tabs["目標"] = [["c", "m", "g", "t"], [fmt, "阿明", "跑步", "2026/12/1 9:00:00"]]
            gt._goals_cache.clear()
            with self.at(now):
                self.assertEqual(gt.get_checkin_stats(cid), {"阿明": [day]}, fmt)
                self.assertEqual(gt.get_today_checkins(cid), {"阿明": "跑步"}, fmt)
                self.assertEqual(gt.get_checkin_log(cid), {"阿明": {day: ["跑步"]}}, fmt)
                self.assertEqual(gt.get_goals(cid), {"阿明": ["跑步"]}, fmt)

    def test_last_activity_any_format_and_aware(self):
        dt = datetime(2026, 12, 6, 21, 3, 11, tzinfo=TW)
        for fmt in _display_formats(dt):
            self.tabs["設定"] = [["last_activity", fmt]]
            got = gt.get_last_activity()
            self.assertIsNotNone(got, fmt)
            # 跟 aware 的 _now() 相減不能丟 TypeError
            self.assertLess(abs((dt - got).total_seconds()), 61, fmt)

    def test_overdue_and_due_todos(self):
        now = datetime(2026, 12, 6, 1, tzinfo=TW)
        for fmt in _display_formats(datetime(2026, 12, 5, tzinfo=TW), with_time=False):
            self.tabs["待辦"] = [["t", "d", "m", "c", "s", "b"], ["x", fmt, "阿明", "繳費", "待辦", "阿明"]]
            with self.at(now):
                self.assertEqual(len(gt.get_overdue_todos()), 1, fmt)
                self.assertEqual(len(gt.get_todos_by_date("2026-12-05")), 1, fmt)


class TestBirthday(SheetMixin, unittest.TestCase):
    def test_birthday_cell_as_date(self):
        now = datetime(2026, 12, 6, 0, 30, tzinfo=TW)
        for cell in ("12-06", "12/6", "2026/12/6", "12/6/2026", "2026-12-06"):
            self.tabs["暱稱"] = [["id", "n", "z", "b"], ["U1", "阿明", "", cell]]
            gt._nickname_rows_cache.clear()
            with self.at(now):
                self.assertEqual(gt.get_today_birthdays(), ["阿明"], cell)


class TestSettings(SheetMixin, unittest.TestCase):
    def test_last_run_marker_matches_today_in_any_format(self):
        for fmt in _display_formats(datetime(2026, 12, 6, tzinfo=TW), with_time=False)[:4]:
            self.tabs["設定"] = [["goal_reminder_last_run", fmt]]
            self.assertEqual(gt.get_setting("goal_reminder_last_run"), "2026-12-06", fmt)

    def test_non_date_values_untouched(self):
        self.tabs["設定"] = [["x", "5"], ["y", "hello"]]
        self.assertEqual(gt.get_setting("x"), "5")
        self.assertEqual(gt.get_setting("y"), "hello")

    def test_strict(self):
        with mock.patch.object(gt, "_sheets_get", side_effect=gt.SheetsUnavailable("boom")):
            self.assertEqual(gt.get_setting("k", "d"), "d")
            with self.assertRaises(gt.SheetsUnavailable):
                gt.get_setting("k", strict=True)
        self.tabs["設定"] = []
        self.assertIsNone(gt.get_setting("k", strict=True))


class TestWeek(SheetMixin, unittest.TestCase):
    def test_week_chat_logs_is_last_seven_taipei_days(self):
        for now in list(_hours())[::7]:
            rows = [["時間", "成員", "訊息"]]
            for back in range(10):
                d = now - timedelta(days=back)
                rows.append([_display_formats(d)[back % 7], "m", str(back)])
            self.tabs["聊天記錄"] = rows
            with self.at(now):
                got = {int(m) for _, m in gt.get_week_chat_logs()}
            self.assertEqual(got, set(range(7)), now)
            if now.weekday() == 6:
                # 週日（週回顧）：最近 7 天 = 本週一到今天，與積分週一致
                monday = gt.parse_sheet_datetime(gt._week_start_at(now)).date()
                self.assertEqual(monday, (now - timedelta(days=6)).date())

    def test_week_start_is_taipei_monday(self):
        for now in _hours():
            with self.at(now):
                ws = gt._week_start()
            d = datetime.strptime(ws, "%Y-%m-%d").date()
            self.assertEqual(d.weekday(), 0)
            self.assertTrue(0 <= (now.date() - d).days <= 6)


if __name__ == "__main__":
    unittest.main()

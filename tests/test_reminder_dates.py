"""提醒日期解析：星期、大後天、只有時段的跨午夜、年份推算。時鐘一律 mock（台北時間）。"""
import os
import re
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from handlers import todos  # noqa: E402

TW = timezone(timedelta(hours=8))
UTC = timezone.utc
NAMES = "一二三四五六日"
PREFIXES = ["週", "星期", "禮拜"]


def fake_dt(local: datetime):
    """伺服器是 UTC：now(tz) 只會從 UTC 瞬間換算，不碰本機日期。"""
    instant = local.replace(tzinfo=TW).astimezone(UTC)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    return FakeDatetime


def parse(local, s):
    with mock.patch.object(todos, "datetime", fake_dt(local)):
        return todos._parse_reminder_date(s)


def iso_day(d, weekday, week_offset):
    y, w, _ = (d + timedelta(weeks=week_offset)).isocalendar()
    return date.fromisocalendar(y, w, weekday + 1)


def days_from(start):
    # 2026-12-28(一) 到 2027-01-03(日)，跨年；再加平常一週
    return [start + timedelta(days=i) for i in range(7)]


WEEKS = days_from(date(2026, 12, 28)) + days_from(date(2026, 12, 7))
CLOCKS = [(0, 30), (23, 30)]


class WeekdayMatrix(unittest.TestCase):
    def test_all_forms_all_days(self):
        for d in WEEKS:
            for h, mi in CLOCKS:
                now = datetime(d.year, d.month, d.day, h, mi)
                for wd, name in enumerate(NAMES):
                    names = ["日", "天"] if name == "日" else [name]
                    for n in names:
                        for p in PREFIXES:
                            ctx = (d, h, p, n)
                            # 單說：最近的（含今天）
                            nearest = d + timedelta(days=(wd - d.weekday()) % 7)
                            self.assertEqual(parse(now, f"{p}{n}"), nearest.isoformat(), ctx)
                            # 這週：本週一到日
                            this = iso_day(d, wd, 0)
                            if this < d:
                                with self.assertRaises(todos.ReminderDatePassed):
                                    parse(now, f"這{p}{n}")
                            else:
                                self.assertEqual(parse(now, f"這{p}{n}"), this.isoformat(), ctx)
                            self.assertEqual(parse(now, f"下{p}{n}"),
                                             iso_day(d, wd, 1).isoformat(), ctx)
                            self.assertEqual(parse(now, f"下下{p}{n}"),
                                             iso_day(d, wd, 2).isoformat(), ctx)

    def test_relative_words_and_format(self):
        for d in WEEKS:
            for h, mi in CLOCKS:
                now = datetime(d.year, d.month, d.day, h, mi)
                for word, k in [("今天", 0), ("明天", 1), ("後天", 2), ("大後天", 3)]:
                    out = parse(now, word)
                    self.assertEqual(out, (d + timedelta(days=k)).isoformat(), (d, h, word))
                    self.assertRegex(out, r"^\d{4}-\d{2}-\d{2}$")

    def test_dec_31_examples(self):
        now = datetime(2026, 12, 31, 23, 30)  # 週四
        self.assertEqual(parse(now, "大後天"), "2027-01-03")
        self.assertEqual(parse(now, "週四"), "2026-12-31")
        self.assertEqual(parse(now, "下週一"), "2027-01-04")
        self.assertEqual(parse(now, "下下週日"), "2027-01-17")
        self.assertEqual(parse(now, "這週日"), "2027-01-03")

    def test_utc_previous_day(self):
        # 台北 12/31 00:30 = UTC 12/30 16:30，伺服器日期還是 12/30
        now = datetime(2026, 12, 31, 0, 30)
        self.assertEqual(parse(now, "今天"), "2026-12-31")
        self.assertEqual(parse(now, "週四"), "2026-12-31")
        self.assertEqual(parse(now, "大後天"), "2027-01-03")

    def test_unparseable(self):
        now = datetime(2026, 12, 7, 12, 0)
        for s in ["下下下週一", "週八", "二月三十日", "2/30", "亂講"]:
            self.assertIsNone(parse(now, s), s)

    def test_past_date_without_year_rolls_to_next_year(self):
        now = datetime(2026, 12, 7, 12, 0)
        self.assertEqual(parse(now, "12/6"), "2027-12-06")
        self.assertEqual(parse(now, "3月5日"), "2027-03-05")
        self.assertEqual(parse(now, "12/7"), "2026-12-07")


class ExtractAndHandle(unittest.TestCase):
    def test_extract_weekday_forms(self):
        cases = {
            "提醒我 大後天 看醫生": (None, "大後天", "看醫生"),
            "提醒我下週五交報告": (None, "下週五", "交報告"),
            "提醒我 這星期日 掃地": (None, "這星期日", "掃地"),
            "提醒我 下下禮拜天 開會": (None, "下下禮拜天", "開會"),
            "提醒 太后 週三 回診": ("太后", "週三", "回診"),
            "提醒太后下星期一回診": ("太后", "下星期一", "回診"),
        }
        for text, exp in cases.items():
            self.assertEqual(todos._extract_reminder(text), exp, text)

    def _handle(self, local, text, member="太后"):
        with mock.patch.object(todos, "datetime", fake_dt(local)), \
                mock.patch.object(todos, "add_todo", return_value=True) as add:
            out = todos.handle_add_todo(member, text)
        return out, add

    def test_stored_date_format(self):
        out, add = self._handle(datetime(2026, 12, 31, 23, 30), "提醒我 下週五 交報告")
        self.assertEqual(add.call_args[0][1], "2027-01-08")
        self.assertRegex(add.call_args[0][1], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("01/08", out)

    def test_this_week_passed_not_saved(self):
        out, add = self._handle(datetime(2026, 12, 9, 12, 0), "提醒我 這週一 交報告")  # 週三
        add.assert_not_called()
        self.assertIn("已經過了", out)

    def test_unparseable_hint(self):
        out, add = self._handle(datetime(2026, 12, 9, 12, 0), "提醒我 2/30 交報告")
        add.assert_not_called()
        self.assertIn("看不懂日期", out)
        for w in ["大後天", "下週五", "下下週五", "這週五"]:
            self.assertIn(w, out)

    def test_time_only_passed_goes_tomorrow(self):
        out, add = self._handle(datetime(2026, 12, 31, 23, 30), "提醒我 凌晨三點 吃藥")
        self.assertEqual(add.call_args[0][1], "2027-01-01")
        self.assertEqual(add.call_args[0][2], "凌晨三點 吃藥")

    def test_time_only_not_passed_stays_today(self):
        out, add = self._handle(datetime(2026, 12, 31, 0, 30), "提醒我 凌晨三點 吃藥")
        self.assertEqual(add.call_args[0][1], "2026-12-31")
        out, add = self._handle(datetime(2026, 12, 31, 23, 30), "提醒我 晚上十一點五十分 吃藥")
        self.assertEqual(add.call_args[0][1], "2026-12-31")
        out, add = self._handle(datetime(2026, 12, 31, 23, 30), "提醒 爸爸 晚上九點半 吃藥")
        self.assertEqual(add.call_args[0][1], "2027-01-01")

    def test_explicit_today_with_time_not_moved(self):
        out, add = self._handle(datetime(2026, 12, 31, 23, 30), "提醒我 今天 凌晨三點 吃藥")
        self.assertEqual(add.call_args[0][1], "2026-12-31")

    def test_utc_previous_day_time_only(self):
        # 台北 12/31 00:30（UTC 12/30）說「早上七點」→ 今天 12/31
        out, add = self._handle(datetime(2026, 12, 31, 0, 30), "提醒我 早上七點 吃藥")
        self.assertEqual(add.call_args[0][1], "2026-12-31")


if __name__ == "__main__":
    unittest.main()

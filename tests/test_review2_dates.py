"""第二輪審查 F1／F2 的回歸測試。

F1：天氣問「這週X／本週X」而那天這週已經過了 → 查下一個X（標「下週星期X」），不回「已經過了」。
    _parse_date_offset 本身維持原樣（這週X 可能是負數），調整只在 get_weather_v2。
F2：閏年 3/1 之後問「2/29是星期幾」不能說「不是閏年」。

時鐘一律用 test_date_answers.utc_clock（模擬伺服器跑在 UTC），不依賴真實日期，也不連網。
"""
import datetime as _dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_dates.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import utils  # noqa: E402
import api_helpers  # noqa: E402
import weather  # noqa: E402
from test_date_answers import utc_clock, TPE  # noqa: E402

SUN = _dt.datetime(2026, 12, 6, 15, 0, tzinfo=TPE)   # 星期日
MON = _dt.datetime(2026, 12, 7, 7, 30, tzinfo=TPE)   # 星期一（UTC 還是週日）
WED = _dt.datetime(2026, 12, 9, 0, 30, tzinfo=TPE)   # 星期三（UTC 還是週二）

PAST = "已經過了"
FAR = "超出7天預報範圍"

# (時鐘, 問法, 解析器原始結果, 天氣實際用的 (offset, 描述) 或拒絕訊息關鍵字)
CASES = [
    # 星期日
    (SUN, "這週五", (-2, "本週星期五"), (5, "下週星期五")),
    (SUN, "本週六", (-1, "本週星期六"), (6, "下週星期六")),
    (SUN, "這禮拜一", (-6, "本週星期一"), (1, "下週星期一")),
    (SUN, "這週日", (0, "本週星期日"), (0, "本週星期日")),
    (SUN, "上週五", (-9, "上週星期五"), PAST),
    (SUN, "下週五", (5, "下週星期五"), (5, "下週星期五")),
    (SUN, "下下週五", (12, "下下週星期五"), FAR),
    (SUN, "星期五", (5, "下週星期五"), (5, "下週星期五")),
    (SUN, "星期日", (0, "本週星期日"), (0, "本週星期日")),
    # 星期三
    (WED, "這週一", (-2, "本週星期一"), (5, "下週星期一")),
    (WED, "本週二", (-1, "本週星期二"), (6, "下週星期二")),
    (WED, "這週三", (0, "本週星期三"), (0, "本週星期三")),
    (WED, "這週五", (2, "本週星期五"), (2, "本週星期五")),
    (WED, "本週日", (4, "本週星期日"), (4, "本週星期日")),
    (WED, "上週五", (-5, "上週星期五"), PAST),
    (WED, "下週一", (5, "下週星期一"), (5, "下週星期一")),
    (WED, "下週五", (9, "下週星期五"), FAR),
    (WED, "下下週一", (12, "下下週星期一"), FAR),
    (WED, "星期一", (5, "下週星期一"), (5, "下週星期一")),
    (WED, "星期五", (2, "本週星期五"), (2, "本週星期五")),
    # 星期一
    (MON, "這週一", (0, "本週星期一"), (0, "本週星期一")),
    (MON, "本週日", (6, "本週星期日"), (6, "本週星期日")),
    (MON, "上週日", (-1, "上週星期日"), PAST),
    (MON, "下週一", (7, "下週星期一"), FAR),
    (MON, "下下週一", (14, "下下週星期一"), FAR),
    (MON, "星期一", (0, "本週星期一"), (0, "本週星期一")),
    (MON, "星期日", (6, "本週星期日"), (6, "本週星期日")),
]


class TestF1ThisWeekWeather(unittest.TestCase):
    def _weather(self, instant, text):
        """回 (get_weather_v2 的回覆, 交給 _dated_weather_reply 的 (offset, desc) 或 None)"""
        with mock.patch.object(weather, "datetime", utc_clock(instant)), \
                mock.patch.object(weather, "_dated_weather_reply", return_value="REPLY") as r:
            out = weather.get_weather_v2(text)
        return out, (r.call_args[0][2], r.call_args[0][3]) if r.called else None

    def test_parser_unchanged(self):
        for instant, word, raw, _ in CASES:
            with self.subTest(day=instant.date(), word=word):
                with mock.patch.object(weather, "datetime", utc_clock(instant)):
                    self.assertEqual(weather._parse_date_offset(f"台北{word}天氣", anywhere=True), raw)

    def test_weather_uses_next_occurrence_for_this_week(self):
        for instant, word, _, want in CASES:
            for tail in ("天氣", "天氣如何", "會下雨嗎"):
                text = f"台北{word}{tail}"
                with self.subTest(day=instant.date(), text=text):
                    out, used = self._weather(instant, text)
                    if isinstance(want, str):
                        self.assertIsNone(used)
                        self.assertIn(want, out)
                    else:
                        self.assertEqual(used, want)
                        self.assertEqual(out, "REPLY")

    def test_sunday_this_friday_end_to_end(self):
        # 2026-12-06 星期日；「這週五」要回 12/11（五）的預報
        forecast = [{"condition": "晴", "temp_max": 25, "temp_min": 18, "rain_prob": 10}] * 7
        with mock.patch.object(weather, "_get_om_forecast", return_value=forecast), \
                mock.patch.object(weather, "datetime", utc_clock(SUN)):
            for q in ("這週五天氣如何", "這週五會下雨嗎", "本週六天氣"):
                out = weather.get_weather_v2(q)
                self.assertNotIn(PAST, out, q)
                self.assertNotIn("❌", out, q)
            out = weather.get_weather_v2("這週五天氣如何")
            self.assertIn("下週星期五", out)
            self.assertIn("12/11（五）", out)
            self.assertIn(PAST, weather.get_weather_v2("上週五天氣如何"))


class TestF2LeapDay(unittest.TestCase):
    def _ask(self, q, instant):
        with mock.patch.object(utils, "_datetime", utc_clock(instant)):
            return api_helpers.pre_llm_guard(q)

    def at(self, y, m, d):
        return _dt.datetime(y, m, d, 7, 30, tzinfo=TPE)

    def test_after_leap_day_in_leap_year(self):
        for day in ((2028, 3, 1), (2028, 12, 31)):
            out = self._ask("2/29是星期幾", self.at(*day))
            with self.subTest(day=day):
                self.assertNotIn("不是閏年", out)
                self.assertIn("2/29是 2028年2月29日 星期二（已經過了），下一次是 2032年2月29日 星期日", out)

    def test_after_leap_day_2032(self):
        out = self._ask("2/29是星期幾", self.at(2032, 6, 1))
        self.assertNotIn("不是閏年", out)
        self.assertIn("2/29是 2032年2月29日 星期日（已經過了），下一次是 2036年2月29日 星期五", out)

    def test_before_leap_day(self):
        out = self._ask("2/29是星期幾", self.at(2028, 1, 10))
        self.assertIn("2/29是 2028年2月29日 星期二 📅", out)
        self.assertNotIn("已經過了", out)

    def test_non_leap_year_still_says_so(self):
        out = self._ask("2/29是星期幾", self.at(2027, 6, 1))
        self.assertIn("2027年沒有 2/29（不是閏年），下一個 2/29 是 2028年2月29日 星期二", out)

    def test_explicit_year(self):
        self.assertIn("2/29是 2028年2月29日 星期二",
                      self._ask("明年2/29是星期幾", self.at(2027, 6, 1)))
        self.assertIn("2/29是 2028年2月29日 星期二",
                      self._ask("2028年2/29是星期幾", self.at(2028, 3, 1)))
        self.assertIn("2029年沒有 2/29（不是閏年），下一個 2/29 是 2032年2月29日 星期日",
                      self._ask("明年2/29是星期幾", self.at(2028, 3, 1)))

    def test_impossible_dates_still_go_to_llm(self):
        for q in ("2/30是星期幾", "13/1是星期幾"):
            with self.subTest(q=q):
                self.assertIsNone(self._ask(q, self.at(2028, 3, 1)))


if __name__ == "__main__":
    unittest.main()

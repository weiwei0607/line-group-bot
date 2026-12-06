"""倒數的小數/2/29、天氣地名、提醒的「我」與 2/29：重播時答錯的幾句。時鐘與外部服務一律 mock。"""
import datetime as _dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_parse_edge.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import goal_tracker  # noqa: E402
import weather  # noqa: E402
from goal_tracker import TW_TZ  # noqa: E402
from handlers import todos  # noqa: E402
from test_commands_routing import RoutingBase  # noqa: E402
import commands  # noqa: E402
import dispatch  # noqa: E402

DEC = _dt.datetime(2026, 12, 9, 10, 30, tzinfo=TW_TZ)   # 週三，平年；下一個 2/29 在 2028
LEAP_MAR = _dt.datetime(2028, 3, 5, 10, 0, tzinfo=TW_TZ)  # 閏年 2/29 剛過，2029 沒有 2/29
LEAP_JAN = _dt.datetime(2028, 1, 10, 10, 0, tzinfo=TW_TZ)


def countdown(text, now=DEC):
    with mock.patch.object(goal_tracker, "_now", return_value=now):
        return weather.handle_countdown(text)


def fake_clock(now):
    class _FakeDT(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    return _FakeDT


# ── 1. 倒數：小數不是日期 ──────────────────────────────
class CountdownDecimalTests(unittest.TestCase):
    def test_decimal_with_unit_is_not_a_date(self):
        # 「倒數」開頭的照舊回格式說明（是在叫倒數，只是給的不是日期）
        for text in ("倒數 3.5小時", "倒數 1.5天", "倒數3.5小時", "倒數 2.5公里", "倒數 2.5km"):
            with self.subTest(text=text):
                out = countdown(text)
                self.assertNotIn("3/5", out)
                self.assertNotIn("1/5", out)
                self.assertNotIn("2/5", out)
                self.assertTrue(out.startswith("格式："), out)

    def test_longer_number_in_chat_gets_no_reply(self):
        for text in ("體重還有幾天能減到55.5", "距離 1.2.3 還有幾天", "還有幾天 距離 3.45公斤"):
            with self.subTest(text=text):
                self.assertIsNone(countdown(text))

    def test_bare_single_digit_dotted_is_a_date_as_deployed(self):
        # 沒有單位、不是更長數字的一部分：照部署版當日期（dispatch._DATE 本來就收這些寫法）
        cases = {
            "距離 3.8": "3/8", "距離3.8？": "3/8", "距離 3.8 還有多久": "3/8", "還有幾天到 3.8": "3/8",
            "還有幾天 1.1": "1/1", "距離12.5": "12/5", "距離 10.1": "10/1", "距離5.2": "5/2",
            "距離 5.1": "5/1", "還有幾天 距離 1.5": "1/5", "還有幾天到1.5": "1/5", "倒數 2.5 公里": "2/5",
        }
        for text, label in cases.items():
            with self.subTest(text=text):
                self.assertIn(f"距離 {label}", countdown(text) or "")

    def test_label_after_date_is_not_a_unit(self):
        cases = {
            "倒數 10.31 萬聖節": "10/31", "倒數 1.1 元旦": "1/1", "倒數 11.11 折扣": "11/11",
            "倒數 5.20 週年": "5/20", "倒數 1.28 年夜飯": "1/28", "倒數 3.14 度假": "3/14",
            "倒數 12.25 百貨週年慶": "12/25", "倒數 1.28年夜飯": "1/28", "倒數 3.14度假": "3/14",
        }
        for text, label in cases.items():
            with self.subTest(text=text):
                self.assertIn(f"距離 {label}", countdown(text) or "")

    def test_real_dates_still_count_down(self):
        cases = {
            "倒數 12/25": "12/25", "倒數12/25": "12/25", "倒數 12-25": "12/25", "倒數 12.25": "12/25",
            "距離12.25還有幾天": "12/25", "12.25還有幾天": "12/25", "距離 12.31 還有幾天": "12/31",
            "距離 1.15": "1/15", "距離1.15還有幾天": "1/15", "距離 12.25號": "12/25",
            "倒數 2026/12/25 聖誕節": "12/25", "距離 2027.1.1": "1/1", "倒數 2027.1.1": "1/1",
            "到 2026-12-25 還有幾天？": "12/25", "還有幾天到12.25": "12/25", "距離12/25還有幾天": "12/25",
            # 個位數的點分日期
            "倒數 1.1": "1/1", "倒數 6.5": "6/5", "6.5還有幾天": "6/5", "距離 1.5號": "1/5",
        }
        for text, label in cases.items():
            with self.subTest(text=text):
                out = countdown(text)
                self.assertIsNotNone(out, text)
                self.assertIn(f"距離 {label}", out)

    def test_bare_keyword_still_gets_usage(self):
        for text in ("倒數", "還有幾天", "倒數計時開始"):
            with self.subTest(text=text):
                self.assertTrue(countdown(text).startswith("格式："))


# ── 2. 倒數 2/29 ──────────────────────────────────────
class CountdownLeapDayTests(unittest.TestCase):
    def test_non_leap_year_counts_to_next_feb29(self):
        out = countdown("倒數 2/29")
        self.assertIn("2027年沒有 2/29（不是閏年）", out)
        self.assertIn("2028年2月29日 星期二", out)
        self.assertIn(str((_dt.date(2028, 2, 29) - DEC.date()).days), out)
        self.assertFalse(out.startswith("格式："))

    def test_leap_day_just_passed(self):
        out = countdown("倒數 2/29", LEAP_MAR)
        self.assertIn("2029年沒有 2/29", out)
        self.assertIn("2032年2月29日", out)

    def test_leap_year_before_feb29_is_a_normal_countdown(self):
        out = countdown("倒數 2/29", LEAP_JAN)
        self.assertEqual(out, f"📅 距離 2/29 還有 {(_dt.date(2028, 2, 29) - LEAP_JAN.date()).days} 天")

    def test_explicit_year(self):
        out = countdown("倒數 2027/2/29")
        self.assertIn("2027年沒有 2/29", out)
        self.assertIn("2028年2月29日", out)

    def test_year_before_leap_year_counts_down_normally(self):
        dec27 = _dt.datetime(2027, 12, 9, 10, 30, tzinfo=TW_TZ)
        out = countdown("倒數 2/29", dec27)
        self.assertEqual(out, f"📅 距離 2/29 還有 {(_dt.date(2028, 2, 29) - dec27.date()).days} 天")
        feb27 = _dt.datetime(2027, 2, 28, 10, 0, tzinfo=TW_TZ)
        self.assertIn("2027年沒有 2/29", countdown("倒數 2/29", feb27))

    def test_other_impossible_dates_unchanged(self):
        self.assertTrue(countdown("倒數 2/30").startswith("格式："))
        self.assertTrue(countdown("倒數 13/1").startswith("格式："))


class CountdownRoutingTests(RoutingBase):
    """接上真的 handle_countdown：看整條路徑回什麼（沒回 = 不出聲）。"""

    def setUp(self):
        super().setUp()
        mock.patch.object(commands, "handle_countdown", weather.handle_countdown).start()
        mock.patch.object(dispatch, "handle_countdown", weather.handle_countdown, create=True).start()
        mock.patch.object(goal_tracker, "_now", return_value=DEC).start()

    def test_decimals(self):
        self.assertEqual(self.run_text("還有幾天 距離 1.5"), ["📅 距離 1/5 還有 27 天"])  # 照部署版
        self.assertEqual(self.run_text("距離 3.8"), ["📅 距離 3/8 還有 89 天"])
        self.assertEqual(self.run_text("體重還有幾天能減到55.5"), [])
        out = self.run_text("倒數 3.5小時")
        self.assertEqual(len(out), 1)
        self.assertNotIn("3/5", out[0])

    def test_dates(self):
        self.assertEqual(self.run_text("倒數 12/25"), ["📅 距離 12/25 還有 16 天"])
        self.assertEqual(self.run_text("距離12.25還有幾天"), ["📅 距離 12/25 還有 16 天"])
        self.assertIn("2027年沒有 2/29", self.run_text("倒數 2/29")[0])


# ── 3. 天氣：台灣地名沒有「天氣」兩個字也要認得 ────────────
class WeatherPlaceTests(unittest.TestCase):
    def test_kenting_without_the_word_weather(self):
        for text in ("墾丁這週六會下雨嗎", "墾丁明天會下雨嗎", "明天墾丁會下雨嗎", "墾丁 明天會下雨嗎",
                     "墾丁週末會下雨嗎", "去墾丁明天會下雨嗎", "阿嬤說墾丁明天會下雨嗎"):
            with self.subTest(text=text):
                self.assertEqual(weather._extract_city(text), "墾丁")

    def test_other_known_places(self):
        for place in ("屏東", "澎湖", "金門", "苗栗", "南投"):
            with self.subTest(place=place):
                self.assertEqual(weather._extract_city(f"{place}明天會下雨嗎"), place)

    def test_not_a_place_when_not_leading(self):
        # 地名在天氣字眼後面不算（既有測試「天氣好熱屏東」）；彰化不在表裡，既有測試要它答台北
        for text in ("天氣好熱屏東", "下雨了墾丁好玩嗎", "明天上班要帶傘嗎", "彰化明天會下雨嗎"):
            with self.subTest(text=text):
                self.assertNotIn(weather._extract_city(text), ("墾丁", "屏東"))

    def test_dated_question_is_answered_for_kenting(self):
        calls = []
        with mock.patch.object(weather, "datetime", fake_clock(DEC)), \
                mock.patch.object(weather, "_geocode_place", return_value=(21.95, 120.8, "", "")) as geo, \
                mock.patch.object(weather, "_dated_weather_reply",
                                  side_effect=lambda t, place, off, desc, lat, lon: calls.append((place, off, desc, lat)) or "ok"):
            self.assertEqual(weather.get_weather_v2("墾丁這週六會下雨嗎"), "ok")
            self.assertEqual(weather.get_weather_v2("墾丁明天會下雨嗎"), "ok")
        self.assertEqual([c.args[0] for c in geo.call_args_list], ["墾丁", "墾丁"])
        self.assertEqual(calls, [("墾丁", 3, "本週星期六", 21.95), ("墾丁", 1, "明天", 21.95)])

    def test_geocode_failure_does_not_answer_for_taipei(self):
        with mock.patch.object(weather, "datetime", fake_clock(DEC)), \
                mock.patch.object(weather, "_geocode_place", return_value=None), \
                mock.patch.object(weather, "_fetch_wttr_line", return_value=None):
            out = weather.get_weather_v2("墾丁明天會下雨嗎")
        self.assertEqual(out, "❌ 找不到「墾丁」的天氣資料")


# ── 4. 提醒 ───────────────────────────────────────────
class ReminderTests(unittest.TestCase):
    def _add(self, text, now=DEC, member="太后"):
        with mock.patch.object(todos, "datetime", fake_clock(now)), \
                mock.patch.object(todos, "add_todo", return_value=True) as add:
            out = todos.handle_add_todo(member, text)
        return out, add

    def test_spaced_me_is_the_sender(self):
        for text in ("提醒 我 明天 交報告", "提醒 我明天交報告", "提醒  我 12/25 買禮物"):
            with self.subTest(text=text):
                out, add = self._add(text)
                self.assertEqual(add.call_args[0][0], "太后")
                self.assertIn("已幫 太后 記下", out)
                self.assertNotIn("幫你記的", out)
        out, add = self._add("提醒 我 晚上九點 吃藥")
        self.assertEqual(add.call_args[0][0], "太后")
        self.assertEqual(add.call_args[0][2], "晚上九點 吃藥")

    def test_other_targets_unchanged(self):
        self.assertEqual(todos._extract_reminder("提醒 我們 明天 聚餐"), ("我們", "明天", "聚餐"))
        self.assertEqual(todos._extract_reminder("提醒 太后 明天 買菜"), ("太后", "明天", "買菜"))
        self.assertEqual(todos._extract_reminder("提醒我明天交報告"), (None, "明天", "交報告"))

    def test_feb29_in_non_leap_year_is_explained(self):
        for text in ("提醒我 2/29 繳費", "提醒 太后 2/29 買菜", "提醒我 2月29日 繳費"):
            with self.subTest(text=text):
                out, add = self._add(text)
                add.assert_not_called()
                self.assertNotIn("看不懂日期", out)
                self.assertIn("2027年沒有 2/29（不是閏年）", out)

    def test_feb29_in_leap_year_still_works(self):
        out, add = self._add("提醒我 2/29 繳費", LEAP_JAN)
        self.assertEqual(add.call_args[0][1], "2028-02-29")
        out, add = self._add("提醒我 2/29 繳費", LEAP_MAR)
        add.assert_not_called()
        self.assertIn("2029年沒有 2/29", out)

    def test_feb29_in_year_before_leap_year_is_saved(self):
        out, add = self._add("提醒我 2/29 繳費", _dt.datetime(2027, 12, 9, 10, 30, tzinfo=TW_TZ))
        self.assertEqual(add.call_args[0][1], "2028-02-29")
        out, add = self._add("提醒我 2/29 繳費", _dt.datetime(2027, 2, 28, 10, 0, tzinfo=TW_TZ))
        add.assert_not_called()
        self.assertIn("2027年沒有 2/29", out)

    def test_unspaced_chat_and_questions_are_not_reminders(self):
        for text in ("提醒毛毛明天會下雨嗎", "提醒毛毛明天天氣", "提醒太后今天天氣好冷", "提醒太后今天辛苦了",
                     "提醒毛毛今天很乖", "提醒二毛明天是星期六", "提醒太后明天", "提醒毛毛明天要帶傘",
                     "提醒太后明天買菜嗎", "提醒毛毛明天去哪裡？"):
            with self.subTest(text=text):
                self.assertFalse(todos.is_unspaced_reminder(text))
        for text in ("提醒太后明天買菜", "提醒毛毛下週二帶便當", "提醒太后今天晚上九點吃藥",
                     "提醒太后明天好好休息", "提醒毛毛明天太后生日"):
            with self.subTest(text=text):
                self.assertTrue(todos.is_unspaced_reminder(text))

    def test_other_bad_dates_unchanged(self):
        for text in ("提醒我 2/30 做事", "提醒我 13/1 做事"):
            out, add = self._add(text)
            add.assert_not_called()
            self.assertIn("看不懂日期", out)

    def test_unspaced_member_reminder_is_recognised(self):
        yes = ["提醒太后明天買菜", "提醒毛毛下週二帶便當", "提醒二毛12/25買禮物", "提醒太后晚上九點吃藥",
               "提醒太后 明天 買菜"]
        no = ["提醒大家明天要帶傘", "提醒一下明天要帶傘", "提醒你喔 明天要考試", "提醒的事我記得了",
              "提醒我明天交報告", "提醒 太后 明天 買菜", "提醒太后", "提醒太后一下", "提醒太后吃藥", "提醒媽媽明天回診", "提醒爸爸週六洗車",
              "提醒事項明天再說"]
        for text in yes:
            self.assertTrue(todos.is_unspaced_reminder(text), text)
        for text in no:
            self.assertFalse(todos.is_unspaced_reminder(text), text)

    def test_unspaced_member_reminder_is_saved(self):
        out, add = self._add("提醒太后明天買菜", member="毛毛")
        self.assertEqual(add.call_args[0][:3], ("太后", "2026-12-10", "買菜"))



class UnspacedReminderRoutingTests(RoutingBase):
    """整條路徑：成員名＋日期才進提醒，其餘不出聲。"""

    def test_member_plus_date_reaches_reminder(self):
        for text in ("提醒太后明天買菜", "提醒毛毛下週二帶便當"):
            self.sent.clear()
            self.assertEqual(self.run_text(text), ["<提醒>"], text)

    def test_weather_questions_still_get_weather(self):
        for text in ("提醒毛毛明天會下雨嗎", "提醒毛毛明天天氣"):
            self.assertEqual(self.run_text(text), ["<天氣>"], text)
        # 陳述句回不回天氣由 commands.py 的天氣分支決定；這裡只管不會記成提醒
        self.assertNotIn("<提醒>", self.run_text("提醒太后今天天氣好冷"))

    def test_praise_is_not_saved(self):
        for text in ("提醒太后今天辛苦了", "提醒毛毛今天很乖", "提醒二毛明天是星期六"):
            self.assertNotIn("<提醒>", self.run_text(text), text)

    def test_chat_stays_silent(self):
        for text in ("提醒大家明天要帶傘", "提醒一下明天要帶傘", "提醒媽媽明天回診", "提醒太后吃藥"):
            self.sent.clear()
            self.assertNotIn("<提醒>", self.run_text(text), text)



class UnspacedReminderNarrowExclusionTests(unittest.TestCase):
    """排除條件只擋短的整句稱讚／陳述，不擋真的提醒。"""

    def test_real_reminders_starting_with_excluded_words_are_kept(self):
        for text in ("提醒毛毛明天是媽媽生日要買蛋糕", "提醒太后明天真的要繳費了", "提醒毛毛明天很早要出門",
                     "提醒二毛今天很重要的會議 14:00", "提醒毛毛明天有夠多事 先買菜", "提醒毛毛明天好市多採買",
                     "提醒太后明天好好休息"):
            self.assertTrue(todos.is_unspaced_reminder(text), text)

    def test_short_praise_still_excluded(self):
        for text in ("提醒太后今天辛苦了", "提醒毛毛今天很乖", "提醒二毛明天是星期六", "提醒太后今天真棒",
                     "提醒毛毛明天交報告？"):
            self.assertFalse(todos.is_unspaced_reminder(text), text)


if __name__ == "__main__":
    unittest.main()

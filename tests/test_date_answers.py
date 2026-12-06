"""日期題的窮舉比對：拿獨立寫的 oracle（純 datetime 算術）對照 api_helpers.pre_llm_guard
與 weather._parse_date_offset 的答案。時鐘一律 mock 成「伺服器在 UTC」：
datetime.now() 不帶時區時回 UTC 的 naive 時間，帶 tz 才換算，所以只要哪裡漏了台北時區就會在
00:30、07:30（台北已換日、UTC 還沒）被抓到。

oracle 規則（全部以 Asia/Taipei 計）：
- 一週從星期一到星期日；這週X＝本週那天（可能已過），下週X＝下一週，上週X＝上一週
- 單講「星期X」＝今天起最近的一個X（含今天）
- 沒講年份的日期＝今年那天；已經過了時可以另外提下一次
- 月底＝這個月最後一天
"""
import datetime as _dt
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_dates.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import utils  # noqa: E402
import api_helpers  # noqa: E402
import weather  # noqa: E402

TPE = _dt.timezone(_dt.timedelta(hours=8))
UTC = _dt.timezone.utc
WD = "一二三四五六日"
SPELLINGS = ("週", "星期", "禮拜")
HOURS = ((0, 30), (7, 30), (8, 30), (23, 30))  # 前兩個台北已換日、UTC 還在前一天


def utc_clock(instant):
    """假的 datetime 類別：模擬跑在 UTC 的伺服器。"""
    class _FakeDT(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.astimezone(UTC).replace(tzinfo=None)
            return instant.astimezone(tz)

        @classmethod
        def today(cls):
            return cls.now()
    return _FakeDT


def instants(start, end, step=1):
    d = start
    while d <= end:
        for h, m in HOURS:
            yield _dt.datetime(d.year, d.month, d.day, h, m, tzinfo=TPE)
        d += _dt.timedelta(days=step)


# ─── oracle ───────────────────────────────────────────────
def o_week(today, wd, weeks):
    return today - _dt.timedelta(days=today.weekday()) + _dt.timedelta(days=7 * weeks + wd)


def o_upcoming(today, wd):
    return today + _dt.timedelta(days=(wd - today.weekday()) % 7)


def o_month_end(today):
    nxt = _dt.date(today.year + (today.month == 12), today.month % 12 + 1, 1)
    return nxt - _dt.timedelta(days=1)


def o_this_year(today, month, day):
    try:
        return _dt.date(today.year, month, day)
    except ValueError:
        return None


_RE_ANS = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日 星期([一二三四五六日])")


def answer_dates(ans):
    out = []
    for y, m, d, w in _RE_ANS.findall(ans or ""):
        day = _dt.date(int(y), int(m), int(d))
        assert WD[day.weekday()] == w, f"星期寫錯：{ans}"
        out.append(day)
    return out


def date_questions(today):
    """(問句, 預期日期, 是否為『沒講年份的每年日期』)"""
    qs = [("今天幾號", today, False), ("今天星期幾", today, False),
          ("明天幾號", today + _dt.timedelta(1), False),
          ("後天星期幾", today + _dt.timedelta(2), False),
          ("大後天幾號", today + _dt.timedelta(3), False),
          ("昨天幾號", today - _dt.timedelta(1), False),
          ("前天星期幾", today - _dt.timedelta(2), False),
          ("月底是幾號", o_month_end(today), False),
          ("月底星期幾", o_month_end(today), False)]
    for wd in range(7):
        chars = [WD[wd]] + (["天"] if wd == 6 else [])
        for sp in SPELLINGS:
            for c in chars:
                qs.append((f"這{sp}{c}是幾號", o_week(today, wd, 0), False))
                qs.append((f"下{sp}{c}是幾號", o_week(today, wd, 1), False))
                qs.append((f"上{sp}{c}是幾號", o_week(today, wd, -1), False))
        qs.append((f"星期{WD[wd]}是幾號", o_upcoming(today, wd), False))
    for m, d in ((1, 1), (2, 28), (2, 29), (3, 1), (6, 15), (12, 24), (12, 31)):
        qs.append((f"{m}/{d}是星期幾", (m, d), True))
    for name, (m, d) in (("聖誕節", (12, 25)), ("元旦", (1, 1)), ("跨年", (12, 31)),
                         ("國慶日", (10, 10)), ("情人節", (2, 14))):
        qs.append((f"{name}是幾號", (m, d), True))
        qs.append((f"{name}是星期幾", (m, d), True))
    return qs


class TestDateAnswersExhaustive(unittest.TestCase):
    def _ask(self, q, instant):
        with mock.patch.object(utils, "_datetime", utc_clock(instant)):
            return api_helpers.pre_llm_guard(q)

    def test_all_questions_match_oracle(self):
        bad = []
        start, end = _dt.date(2026, 11, 1), _dt.date(2027, 3, 15)
        # 每天都跑邊界時段會太慢：年底前後兩週每天跑，其餘隔 3 天
        days = set()
        d = start
        while d <= end:
            if _dt.date(2026, 12, 20) <= d <= _dt.date(2027, 1, 10) or (d - start).days % 3 == 0 \
                    or d.day == 1 or (d + _dt.timedelta(1)).day == 1:
                days.add(d)
            d += _dt.timedelta(1)
        for day in sorted(days):
            for h, mi in HOURS:
                instant = _dt.datetime(day.year, day.month, day.day, h, mi, tzinfo=TPE)
                today = instant.date()
                for q, want, yearly in date_questions(today):
                    ans = self._ask(q, instant)
                    got = answer_dates(ans)
                    # 每則固定答案最後都會附上今天，那一行要對
                    if not ans or (q not in ("今天幾號", "今天星期幾") and today not in got):
                        bad.append((instant, q, ans))
                        continue
                    if yearly:
                        m, dd = want
                        this = o_this_year(today, m, dd)
                        if this is None:
                            # 今年沒有這天（2/29）：要明講，不能給別的日子、也不能丟給 LLM
                            if "沒有" not in ans:
                                bad.append((instant, q, ans))
                            continue
                        if got[0] != this:
                            bad.append((instant, q, ans))
                        elif this < today and (len(got) < 3 or got[1].year != today.year + 1
                                               or (got[1].month, got[1].day) != (m, dd)):
                            bad.append((instant, q, ans))
                    elif got[0] != want:
                        bad.append((instant, q, ans))
        self.assertEqual(bad[:10], [], f"{len(bad)} 個不符")


class TestWeatherOffsetsExhaustive(unittest.TestCase):
    """_parse_date_offset 的 offset 要等於 oracle 的天數差，標籤要講對是哪一週。"""

    def test_offsets_and_labels(self):
        bad = []
        # 兩週涵蓋每個星期幾，再加年底
        days = [_dt.date(2026, 11, 23) + _dt.timedelta(i) for i in range(14)]
        days += [_dt.date(2026, 12, 27) + _dt.timedelta(i) for i in range(8)]
        for day in days:
            for h, mi in HOURS:
                instant = _dt.datetime(day.year, day.month, day.day, h, mi, tzinfo=TPE)
                today = instant.date()
                cases = [(w, n, None) for w, n in (("今天", 0), ("明天", 1), ("後天", 2), ("大後天", 3))]
                for wd in range(7):
                    chars = [WD[wd]] + (["天"] if wd == 6 else [])
                    for sp in SPELLINGS + ("周",):
                        for c in chars:
                            cases.append((f"這{sp}{c}", (o_week(today, wd, 0) - today).days, 0))
                            cases.append((f"下{sp}{c}", (o_week(today, wd, 1) - today).days, 1))
                            if sp != "周":
                                up = o_upcoming(today, wd)
                                cases.append((f"{sp}{c}", (up - today).days,
                                              (up - o_week(today, 0, 0)).days // 7))
                with mock.patch.object(weather, "datetime", utc_clock(instant)):
                    for word, want, week in cases:
                        for tail in ("天氣", "會下雨嗎"):
                            text = f"台北{word}{tail}"
                            got = weather._parse_date_offset(text, anywhere=True)
                            if not got or got[0] != want:
                                bad.append((instant, text, got, want))
                                continue
                            if week is not None:
                                label = {0: "本週", 1: "下週"}[week]
                                if not got[1].startswith(label):
                                    bad.append((instant, text, got, label))
        self.assertEqual(bad[:10], [], f"{len(bad)} 個不符")

    def test_out_of_range_refused_not_wrapped(self):
        sun = _dt.datetime(2026, 11, 29, 0, 30, tzinfo=TPE)  # 週日，UTC 還是週六
        wed = _dt.datetime(2026, 11, 25, 7, 30, tzinfo=TPE)
        forecast = [{"condition": "晴", "temp_max": 25, "temp_min": 18, "rain_prob": 10}] * 7
        with mock.patch.object(weather, "_get_om_forecast", return_value=forecast):
            with mock.patch.object(weather, "datetime", utc_clock(wed)):
                # 週三問這週一：解析器照舊是 -2（本週一），但天氣不會問過去，改回下週一（11/30）的預報
                self.assertEqual(weather._parse_date_offset("這週一天氣", anywhere=True)[0], -2)
                out = weather.get_weather_v2("這週一天氣")
                self.assertNotIn("已經過了", out)
                self.assertIn("下週星期一", out)
                self.assertIn("11/30（一）", out)
                self.assertIn("已經過了", weather.get_weather_v2("上禮拜五會下雨嗎"))
                self.assertIn("超出7天預報範圍", weather.get_weather_v2("下週三天氣"))
            with mock.patch.object(weather, "datetime", utc_clock(sun)):
                # 週日問「星期五」：是下週五，標籤不能寫本週
                self.assertEqual(weather._parse_date_offset("星期五天氣", anywhere=True), (5, "下週星期五"))
                out = weather.get_weather_v2("星期五天氣")
                self.assertIn("下週星期五", out)
                self.assertIn("12/04（五）", out)
                self.assertIn("今天", weather.get_weather_v2("今天天氣"))
                self.assertIn("11/29（日）", weather.get_weather_v2("今天天氣"))


class TestClockSourcesAreTaipei(unittest.TestCase):
    """台北 07:30（UTC 前一天 23:30）時，所有用到『今天』的地方都要是台北的今天。"""
    INSTANT = _dt.datetime(2027, 1, 1, 7, 30, tzinfo=TPE)

    def test_daily_cache_key_is_taipei_date(self):
        with mock.patch.object(weather, "datetime", utc_clock(self.INSTANT)), \
                mock.patch.object(weather, "_daily_get") as g, mock.patch.object(weather, "_daily_set") as s:
            weather._daily_cached("nasa_apod")
            weather._daily_cache_set("nasa_apod", "x")
        self.assertEqual(g.call_args[0][1], "2027-01-01")
        self.assertEqual(s.call_args[0][2], "2027-01-01")

    def test_mention_prompt_today_line(self):
        with mock.patch.object(utils, "_datetime", utc_clock(self.INSTANT)):
            prompt = api_helpers._build_mention_prompt("嗨", "A", None, "", [], [])
        self.assertIn("【今天】2027年1月1日 星期五", prompt)

    def test_morning_greeting_uses_taipei_day(self):
        seen = {}

        def fake_fest(d):
            seen["fest"] = d
            return None

        with mock.patch.object(weather, "datetime", utc_clock(self.INSTANT)), \
                mock.patch.object(weather, "_fetch_weather_for_greeting", return_value=None), \
                mock.patch.object(weather, "_fetch_birthdays_for_greeting",
                                  side_effect=lambda mmdd: seen.setdefault("mmdd", mmdd) and []), \
                mock.patch("festivals.get_festival", side_effect=fake_fest), \
                mock.patch.object(weather, "call_ai", return_value="早安", create=True), \
                mock.patch.object(weather, "push_text", create=True), \
                mock.patch.object(weather, "push_to_group", create=True):
            try:
                weather.send_morning_greeting()
            except Exception:
                pass  # 只看日期，推播路徑本身不是這裡的重點
        self.assertEqual(seen.get("mmdd"), "01-01")
        self.assertEqual(seen["fest"].date(), _dt.date(2027, 1, 1))


if __name__ == "__main__":
    unittest.main()

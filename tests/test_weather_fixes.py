"""weather.py 稽核修復的測試（日期解析、城市判斷、wttr.in 回應檢查、NASA 快取、早安天氣）。
全部 mock，不打任何外部 API；時間固定在 2026-11-23（週一），不依賴今天日期。
"""
import datetime as _dt
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_weather.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import weather  # noqa: E402
from goal_tracker import TW_TZ  # noqa: E402

FIXED_NOW = _dt.datetime(2026, 11, 23, 10, 0, tzinfo=TW_TZ)  # 週一


def fake_clock(now):
    class _FakeDT(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    return _FakeDT


FakeDT = fake_clock(FIXED_NOW)
SUN = _dt.datetime(2026, 11, 29, 10, 0, tzinfo=TW_TZ)  # 週日
WED = _dt.datetime(2026, 11, 25, 10, 0, tzinfo=TW_TZ)  # 週三
SAT = _dt.datetime(2026, 11, 28, 10, 0, tzinfo=TW_TZ)  # 週六


class R:
    def __init__(self, js=None, text="", status=200):
        self._js, self.text, self.status_code = js, text, status

    def json(self):
        return self._js

    def raise_for_status(self):
        pass


OWM_OK = {
    "weather": [{"description": "多雲", "main": "Clouds"}],
    "main": {"temp": 22.1, "feels_like": 22, "humidity": 70},
    "wind": {"speed": 2},
}
OM_OK = {"daily": {
    "weathercode": [3, 61, 0, 0, 0, 0, 0],
    "temperature_2m_max": [22, 18, 25, 25, 25, 25, 25],
    "temperature_2m_min": [18, 15, 19, 19, 19, 19, 19],
    "precipitation_probability_max": [10, 90, 0, 0, 0, 0, 0],
}}


class FakeNet:
    """記錄每一次 requests.get，依網址回假資料。"""

    def __init__(self, wttr=None, owm=OWM_OK, geo=None):
        self.calls = []
        self.wttr = wttr
        self.owm = owm
        self.geo = geo

    def __call__(self, url, params=None, timeout=None, **kw):
        self.calls.append((url, params))
        if "openweathermap" in url:
            return R(self.owm, status=200 if self.owm else 500)
        if "geocoding-api" in url:
            return R({"results": [self.geo]} if self.geo else {})
        if "api.open-meteo.com" in url:
            return R(OM_OK)
        if "wttr.in" in url:
            if self.wttr is not None:
                return self.wttr
            loc = url.split("wttr.in/")[1].split("?")[0]
            return R(text=f"{loc}: ⛅️  +22°C\n")
        raise AssertionError(f"unexpected url {url}")

    def urls(self):
        return [u for u, _ in self.calls]

    def geocode_names(self):
        return [p.get("name") for u, p in self.calls if "geocoding-api" in u]


class WeatherCase(unittest.TestCase):
    def setUp(self):
        self.clock(FIXED_NOW)

    def clock(self, now):
        p = mock.patch.object(weather, "datetime", fake_clock(now))
        p.start()
        self.addCleanup(p.stop)

    def net(self, **kw):
        net = FakeNet(**kw)
        p = mock.patch.object(weather.requests, "get", net)
        p.start()
        self.addCleanup(p.stop)
        return net


# ── 1. 日期解析 ──────────────────────────────────────────
class TestParseDateOffset(WeatherCase):
    def test_date_word_after_city(self):
        self.assertEqual(weather._parse_date_offset("台北明天天氣", anywhere=True), (1, "明天"))
        self.assertEqual(weather._parse_date_offset("高雄明天會下雨嗎", anywhere=True), (1, "明天"))
        self.assertEqual(weather._parse_date_offset("小棉襖後天天氣", anywhere=True), (2, "後天"))
        self.assertEqual(weather._parse_date_offset("台中今天天氣", anywhere=True), (0, "今天"))

    def test_da_hou_tian_before_hou_tian(self):
        self.assertEqual(weather._parse_date_offset("台北大後天天氣", anywhere=True), (3, "大後天"))
        self.assertEqual(weather._parse_date_offset("大後天天氣"), (3, "大後天"))
        self.assertEqual(weather._parse_date_offset("後天天氣"), (2, "後天"))

    def test_default_stays_anchored_for_trigger(self):
        # commands.py 用單一參數呼叫當觸發條件，閒聊句不能因為句中有「明天」就變成問天氣
        self.assertIsNone(weather._parse_date_offset("我明天會晚回家可以嗎"))
        self.assertEqual(weather._parse_date_offset("明天會下雨嗎"), (1, "明天"))

    def test_next_week_prefix(self):
        # 2026-11-23 是週一：下星期五 = 4 + 7
        self.assertEqual(weather._parse_date_offset("下星期五天氣"), (11, "下週星期五"))
        self.assertEqual(weather._parse_date_offset("下禮拜三會下雨嗎"), (9, "下週星期三"))
        self.assertEqual(weather._parse_date_offset("下週五天氣"), (11, "下週星期五"))
        self.assertEqual(weather._parse_date_offset("下周日天氣"), (13, "下週星期日"))

    def test_this_week(self):
        self.assertEqual(weather._parse_date_offset("星期五天氣"), (4, "本週星期五"))
        self.assertEqual(weather._parse_date_offset("禮拜三會下雨嗎"), (2, "本週星期三"))
        self.assertEqual(weather._parse_date_offset("週日天氣"), (6, "本週星期日"))
        self.assertEqual(weather._parse_date_offset("禮拜天天氣"), (6, "本週星期日"))
        self.assertEqual(weather._parse_date_offset("拜五天氣"), (4, "本週星期五"))

    def test_this_week_weather_is_not_sunday(self):
        self.assertIsNone(weather._parse_date_offset("這禮拜天氣如何", anywhere=True))
        self.assertIsNone(weather._parse_date_offset("這週天氣怎樣", anywhere=True))
        self.assertIsNone(weather._parse_date_offset("星期天氣", anywhere=True))


# ── 2. 城市判斷 ──────────────────────────────────────────
class TestExtractCity(WeatherCase):
    def test_date_and_time_words_are_not_cities(self):
        for t in ["星期五天氣", "下禮拜三天氣", "明天早上天氣", "這禮拜天氣如何", "這週天氣怎樣",
                  "小棉襖明天天氣", "今天晚上天氣", "週末天氣", "大後天下午的天氣", "天氣"]:
            self.assertIsNone(weather._extract_city(t), t)

    def test_unknown_words_fall_back(self):
        for t in ["外面天氣", "幫我查一下天氣", "最近天氣好怪"]:
            self.assertIsNone(weather._extract_city(t), t)

    def test_known_cities(self):
        self.assertEqual(weather._extract_city("台北明天天氣"), "台北")
        self.assertEqual(weather._extract_city("明天高雄天氣"), "高雄")
        self.assertEqual(weather._extract_city("東京天氣"), "東京")
        self.assertEqual(weather._extract_city("東京的天氣"), "東京")
        self.assertEqual(weather._extract_city("明天大阪天氣"), "大阪")
        self.assertEqual(weather._extract_city("幫我查首爾星期五天氣"), "首爾")

    def test_time_word_does_not_form_city(self):
        # 「早上」+「海邊」不能拼出「上海」
        self.assertEqual(weather._extract_city("明天早上海邊天氣"), "海邊")


class TestGetWeatherV2(WeatherCase):
    def test_city_then_tomorrow_uses_forecast(self):
        net = self.net()
        out = weather.get_weather_v2("台北明天天氣")
        self.assertIn("明天天氣", out)
        self.assertIn("11/24", out)
        self.assertTrue(any("api.open-meteo.com" in u for u in net.urls()))
        self.assertFalse(any("openweathermap" in u for u in net.urls()))

    def test_city_then_tomorrow_rain(self):
        net = self.net()
        out = weather.get_weather_v2("高雄明天會下雨嗎")
        self.assertIn("明天（11/24）", out)
        self.assertIn("90%", out)
        lat = [p["latitude"] for u, p in net.calls if "api.open-meteo.com" in u]
        self.assertEqual(lat, [weather._TW_COORDS["高雄"][0]])

    def test_next_week_is_out_of_range(self):
        net = self.net()
        for t in ["下星期五天氣", "下禮拜三會下雨嗎"]:
            out = weather.get_weather_v2(t)
            self.assertIn("超出7天預報範圍", out, t)
        self.assertEqual(net.calls, [])

    def test_weekday_is_not_looked_up_as_place(self):
        net = self.net()
        out = weather.get_weather_v2("星期五天氣")
        self.assertIn("11/27", out)
        self.assertEqual(net.geocode_names(), [])
        self.assertFalse(any("wttr.in" in u for u in net.urls()))

    def test_morning_is_not_looked_up_as_place(self):
        net = self.net()
        out = weather.get_weather_v2("明天早上天氣")
        self.assertIn("11/24", out)
        self.assertEqual(net.geocode_names(), [])
        self.assertFalse(any("wttr.in" in u for u in net.urls()))

    def test_bot_name_then_tomorrow(self):
        net = self.net()
        out = weather.get_weather_v2("小棉襖明天天氣")
        self.assertIn("11/24", out)
        self.assertEqual(net.geocode_names(), [])

    def test_this_week_weather_defaults_to_taipei_now(self):
        net = self.net()
        out = weather.get_weather_v2("這禮拜天氣如何")
        self.assertNotIn("星期日", out)
        self.assertEqual(net.geocode_names(), [])
        wttr = [u for u in net.urls() if "wttr.in" in u]
        self.assertEqual(wttr, ["https://wttr.in/台北?format=3&lang=zh&m"])

    def test_overseas_city_still_works(self):
        net = self.net(geo={"latitude": 35.68, "longitude": 139.69})
        out = weather.get_weather_v2("東京明天天氣")
        self.assertIn("11/24", out)
        self.assertEqual(net.geocode_names(), ["Tokyo"])


# ── 複查 1：不在對照表的地點要照字面查，不能悄悄變成台北 ──
class TestFreeTextPlace(WeatherCase):
    def test_place_before_weather_is_kept(self):
        cases = {
            "屏東天氣": "屏東", "明天屏東天氣": "屏東", "屏東明天天氣": "屏東",
            "澎湖天氣": "澎湖", "明天板橋天氣": "板橋", "後天板橋天氣": "板橋",
            "明天雪梨天氣": "雪梨", "星期五墾丁天氣": "墾丁", "下禮拜三金門天氣": "金門",
            "tokyo 天氣": "tokyo", "明天 New York 天氣": "New York",
            "屏東的天氣如何": "屏東", "幫我查屏東天氣": "屏東", "請問澎湖明天天氣": "澎湖",
            "小棉襖 苗栗天氣": "苗栗", "查一下南投的天氣": "南投", "明天早上澳門天氣": "澳門",
            "明天日本天氣": "日本", "夏威夷天氣": "夏威夷", "那霸天氣": "那霸", "中和天氣": "中和",
        }
        for text, place in cases.items():
            self.assertEqual(weather._extract_city(text), place, text)

    def test_date_time_and_chat_words_are_never_places(self):
        for t in ["星期五天氣", "明天早上天氣", "這禮拜天氣如何", "明天天氣", "下星期一天氣",
                  "今天天氣好好喔", "昨天天氣", "這種天氣", "今天什麼天氣", "我們這邊天氣",
                  "這幾天天氣", "連假天氣如何", "週末天氣", "毛毛那邊天氣", "好天氣",
                  "欸欸你們覺得今天的天氣怎麼樣啊大家要不要出門", "天氣好熱屏東"]:
            self.assertIsNone(weather._extract_city(t), t)

    def test_no_place_guess_without_the_word_weather(self):
        # 沒有「天氣」的句子不猜地名：「明天上班要帶傘嗎」不能去查「上班」
        for t in ["明天放假嗎", "明天上班要帶傘嗎", "記得帶傘", "我忘記帶傘了",
                  "等一下會下雨嗎", "冷氣溫度調低一點", "板橋明天會下雨嗎"]:
            self.assertIsNone(weather._extract_city(t), t)

    def test_no_date_looks_up_the_place_itself(self):
        net = self.net()
        out = weather.get_weather_v2("屏東天氣")
        self.assertEqual(net.urls(), ["https://wttr.in/屏東?format=3&lang=zh&m"])
        self.assertIn("屏東", out)
        self.assertNotIn("台北", out)

    def test_english_place(self):
        net = self.net()
        out = weather.get_weather_v2("tokyo 天氣")
        self.assertEqual(net.urls(), ["https://wttr.in/tokyo?format=3&lang=zh&m"])
        self.assertIn("tokyo", out)

    def test_dated_looks_up_the_place_and_names_it(self):
        for text, place, date in [("明天屏東天氣", "屏東", "11/24"), ("後天板橋天氣", "板橋", "11/25"),
                                  ("明天雪梨天氣", "雪梨", "11/24"), ("星期五墾丁天氣", "墾丁", "11/27")]:
            net = self.net(geo={"latitude": 22.5, "longitude": 120.5})
            out = weather.get_weather_v2(text)
            self.assertEqual(net.geocode_names(), [place], text)
            om = [(p["latitude"], p["longitude"]) for u, p in net.calls if "//api.open-meteo.com" in u]
            self.assertEqual(om, [(22.5, 120.5)], text)
            self.assertIn(place, out, text)
            self.assertIn(date, out, text)
            self.assertNotIn("台北", out, text)

    def test_resolved_name_is_shown(self):
        # geocoder 模糊比對到別的地方時，回覆要看得出來
        self.net(geo={"latitude": 35.75, "longitude": 139.7, "name": "板橋區", "country": "日本"})
        out = weather.get_weather_v2("明天板橋天氣")
        self.assertIn("板橋（板橋區・日本）", out)

    def test_lookup_failure_says_not_found(self):
        bad = R(text="Unknown location; please try ~0,0", status=200)
        self.net(wttr=bad, geo=None)
        self.assertEqual(weather.get_weather_v2("明天雪梨天氣"), "❌ 找不到「雪梨」的天氣資料")
        self.net(wttr=bad)
        self.assertEqual(weather.get_weather_v2("屏東天氣"), "❌ 找不到「屏東」的天氣資料")

    def test_default_place_is_named(self):
        for text in ["明天天氣", "星期五天氣", "明天會下雨嗎", "明天早上天氣", "板橋明天會下雨嗎"]:
            net = self.net()
            out = weather.get_weather_v2(text)
            self.assertIn("台北", out, text)
            self.assertEqual(net.geocode_names(), [], text)
            om = [p["latitude"] for u, p in net.calls if "//api.open-meteo.com" in u]
            self.assertEqual(om, [25.04], text)

    def test_known_city_is_named(self):
        self.net()
        self.assertIn("高雄", weather.get_weather_v2("高雄明天會下雨嗎"))
        self.assertIn("台中", weather.get_weather_v2("台中後天天氣"))
        self.net(geo={"latitude": 35.68, "longitude": 139.69, "name": "東京", "country": "日本"})
        out = weather.get_weather_v2("東京明天天氣")
        self.assertIn("東京（日本）", out)


# ── 複查 2：下星期X 是「下一個日曆週的那天」，不是一律加 7 ──
class TestNextWeekOffset(WeatherCase):
    def test_sunday_next_monday_is_tomorrow(self):
        self.clock(SUN)
        self.assertEqual(weather._parse_date_offset("下星期一天氣"), (1, "下週星期一"))
        self.net()
        out = weather.get_weather_v2("下星期一天氣")
        self.assertIn("11/30（一）", out)
        self.assertNotIn("超出", out)

    def test_wednesday_next_monday(self):
        self.clock(WED)
        self.assertEqual(weather._parse_date_offset("下星期一天氣"), (5, "下週星期一"))
        self.net()
        self.assertIn("11/30（一）", weather.get_weather_v2("下星期一天氣"))

    def test_sunday_next_wednesday_rain(self):
        self.clock(SUN)
        for t in ["下禮拜三台北會下雨嗎", "下個禮拜三會下雨嗎", "下週三會下雨嗎"]:
            self.assertEqual(weather._parse_date_offset(t), (3, "下週星期三"), t)
        self.net()
        out = weather.get_weather_v2("下禮拜三台北會下雨嗎")
        self.assertIn("12/02", out)
        self.assertNotIn("超出", out)

    def test_saturday_next_friday_is_last_day_in_range(self):
        self.clock(SAT)
        self.assertEqual(weather._parse_date_offset("下週五天氣"), (6, "下週星期五"))
        self.net()
        self.assertIn("12/04（五）", weather.get_weather_v2("下週五天氣"))

    def test_monday_next_friday_out_of_range(self):
        self.assertEqual(weather._parse_date_offset("下週五天氣"), (11, "下週星期五"))
        net = self.net()
        self.assertIn("超出7天預報範圍", weather.get_weather_v2("下週五天氣"))
        self.assertEqual(net.calls, [])

    def test_sunday_next_sunday_out_of_range(self):
        self.clock(SUN)
        self.assertEqual(weather._parse_date_offset("下週日天氣"), (7, "下週星期日"))
        self.net()
        self.assertIn("超出7天預報範圍", weather.get_weather_v2("下週日天氣"))

    def test_this_week_unchanged(self):
        self.clock(WED)
        self.assertEqual(weather._parse_date_offset("星期五天氣"), (2, "本週星期五"))
        self.assertEqual(weather._parse_date_offset("星期三天氣"), (0, "本週星期三"))


# ── 3. wttr.in 回應檢查 ──────────────────────────────────
class TestWttrValidation(WeatherCase):
    BAD = [
        R(text="Sorry, we are running out of queries to the weather service at the moment.", status=200),
        R(text="<html><body>503 Service Unavailable</body></html>", status=200),
        R(text="<!DOCTYPE html><html>oops</html>", status=200),
        R(text="台北: ⛅️  +22°C", status=503),
        R(text="Unknown location; please try ~25.04,121.53", status=200),
        R(text="台北: " + "x" * 500, status=200),
        R(text="", status=200),
    ]

    def test_tw_city_bad_response_not_forwarded(self):
        for bad in self.BAD:
            net = self.net(wttr=bad, owm=None)
            out = weather.get_weather_v2("台北天氣")
            self.assertIn("天氣查詢失敗", out, bad.text[:30])
            self.assertNotIn("Sorry", out)
            self.assertNotIn("html", out.lower())
            self.assertNotIn("Unknown location", out)
            self.assertLess(len(out), 100)
            self.assertTrue(any("wttr.in" in u for u in net.urls()))

    def test_overseas_bad_response_not_forwarded(self):
        for bad in self.BAD:
            self.net(wttr=bad)
            out = weather.get_weather_v2("東京天氣")
            self.assertNotIn("Sorry", out, bad.text[:30])
            self.assertNotIn("html", out.lower())
            self.assertNotIn("Unknown location", out)
            self.assertNotIn("🌤", out)
            self.assertLess(len(out), 100)

    def test_overseas_with_date_geocode_fail_bad_wttr(self):
        self.net(wttr=self.BAD[0], geo=None)
        out = weather.get_weather_v2("東京明天天氣")
        self.assertNotIn("Sorry", out)
        self.assertNotIn("🌤", out)

    def test_good_response_forwarded(self):
        self.net(wttr=R(text="台北: ⛅️  +22°C\n"), owm=None)
        out = weather.get_weather_v2("台北天氣")
        self.assertEqual(out, "🌤 台北: ⛅️  +22°C\n（資料來源：wttr.in）")

    def test_good_overseas_response_forwarded(self):
        net = self.net(wttr=R(text="Tokyo: ☀️  +15°C\n"))
        out = weather.get_weather_v2("東京天氣")
        self.assertEqual(out, "🌤 Tokyo: ☀️  +15°C\n（資料來源：wttr.in）")
        self.assertEqual(net.urls(), ["https://wttr.in/Tokyo?format=3&lang=zh&m"])


# ── 4. NASA APOD 快取型別 ────────────────────────────────
class TestNasaApodCache(WeatherCase):
    def test_tuple_first_time_and_from_cache(self):
        store = {}

        def fake_set(key, value, date_str=None):
            store[(key, date_str)] = json.dumps(value, ensure_ascii=False)  # 跟 state.kv_set 一樣走 JSON

        def fake_get(key, date_str=None):
            raw = store.get((key, date_str))
            return json.loads(raw) if raw else None

        apod = {"title": "Orion", "explanation": "A nebula.", "media_type": "image",
                "url": "https://apod.nasa.gov/x.jpg"}
        with mock.patch.object(weather, "_daily_get", fake_get), \
             mock.patch.object(weather, "_daily_set", fake_set), \
             mock.patch.object(weather, "NASA_API_KEY", "k"), \
             mock.patch.object(weather.requests, "get", return_value=R(apod)) as g:
            first = weather.fetch_nasa_apod()
            second = weather.fetch_nasa_apod()
        self.assertEqual(g.call_count, 1)  # 第二次走快取
        self.assertIsInstance(first, tuple)
        self.assertIsInstance(second, tuple)
        self.assertEqual(first, second)
        self.assertEqual(second[1], "https://apod.nasa.gov/x.jpg")
        self.assertIsInstance(second[0], str)

    def test_cached_video_day_has_none_url(self):
        with mock.patch.object(weather, "_daily_get", return_value=["🌌 今日宇宙：V\n...", None]):
            out = weather.fetch_nasa_apod()
        self.assertEqual(out, ("🌌 今日宇宙：V\n...", None))
        self.assertIsInstance(out, tuple)


# ── 5. 早安訊息：沒有天氣資料就不要叫 LLM 寫天氣 ─────────
class TestMorningGreetingWeather(WeatherCase):
    def _run(self, owm, gemini_return="早安 ☀️"):
        with mock.patch.object(weather, "get_owm_weather", return_value=owm), \
             mock.patch.object(weather, "get_today_birthdays", return_value=[]), \
             mock.patch.object(weather, "_MEMBER_BIRTHDAYS", {}), \
             mock.patch("festivals.get_festival", return_value=None), \
             mock.patch.object(weather, "call_gemini", return_value=gemini_return) as cg, \
             mock.patch.object(weather, "push_to_group") as push:
            weather.send_morning_greeting()
        return cg.call_args[0][0], push.call_args[0][0]

    def test_no_weather_data_prompt_forbids_weather(self):
        prompt, pushed = self._run(None)
        self.assertNotIn("加入天氣提醒", prompt)
        self.assertIn("不要提到天氣", prompt)
        self.assertIn("11月23日 週一", prompt)
        self.assertIn("絕對不要自己補上任何節日", prompt)  # 節日防呆要留著
        self.assertEqual(pushed, "早安 ☀️")

    def test_with_weather_data_prompt_unchanged(self):
        prompt, _ = self._run(OWM_OK)
        self.assertIn("台北天氣：多雲 22°C 濕度70%", prompt)
        self.assertIn("加入天氣提醒", prompt)
        self.assertNotIn("不要提到天氣", prompt)

    def test_no_weather_and_llm_down_fallback_has_no_weather(self):
        _, pushed = self._run(None, gemini_return=None)
        self.assertIn("早安", pushed)
        self.assertNotIn("天氣", pushed)


if __name__ == "__main__":
    unittest.main()

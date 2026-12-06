"""「彰化明天會下雨嗎」：問句開頭點名台灣縣市，預報要給那個地方，不是預設的台北。
全部 mock，不打任何外部 API；時間固定在 2026-11-23（週一）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_weather_fixes import WeatherCase, weather  # noqa: E402


class TestNamedCountyIsUsed(WeatherCase):
    def test_new_counties_before_weather_words(self):
        cases = {
            "彰化明天會下雨嗎": "彰化", "彰化縣明天會下雨嗎": "彰化", "明天彰化會下雨嗎": "彰化",
            "彰化會下雨嗎": "彰化", "雲林明天會下雨嗎": "雲林", "雲林縣後天會不會下雨": "雲林",
            "彰化明天溫度幾度": "彰化", "星期五彰化要帶傘嗎": "彰化",
        }
        for text, place in cases.items():
            self.assertEqual(weather._extract_city(text), place, text)

    def test_tai_variants_map_to_known_city(self):
        cases = {
            "臺中明天會下雨嗎": "台中", "臺南後天會下雨嗎": "台南", "明天臺東會下雨嗎": "台東",
            "臺北市明天會下雨嗎": "台北", "臺中天氣": "台中",
        }
        for text, place in cases.items():
            self.assertEqual(weather._extract_city(text), place, text)

    def test_dated_question_uses_the_county(self):
        net = self.net(geo={"latitude": 24.08, "longitude": 120.54, "name": "彰化", "country": "台灣"})
        out = weather.get_weather_v2("彰化明天會下雨嗎")
        self.assertEqual(net.geocode_names(), ["彰化"])
        om = [(p["latitude"], p["longitude"]) for u, p in net.calls if "//api.open-meteo.com" in u]
        self.assertEqual(om, [(24.08, 120.54)])
        self.assertIn("彰化", out)
        self.assertNotIn("台北", out)

    def test_tai_variant_uses_city_coords(self):
        net = self.net()
        out = weather.get_weather_v2("臺南明天會下雨嗎")
        self.assertEqual(net.geocode_names(), [])
        om = [p["latitude"] for u, p in net.calls if "//api.open-meteo.com" in u]
        self.assertEqual(om, [22.99])
        self.assertIn("台南", out)

    def test_undated_question_looks_up_the_county(self):
        net = self.net()
        out = weather.get_weather_v2("雲林會下雨嗎")
        self.assertEqual(net.urls(), ["https://wttr.in/雲林?format=3&lang=zh&m"])
        self.assertNotIn("台北", out)


class TestUnchanged(WeatherCase):
    def test_place_after_weather_words_is_not_used(self):
        for t in ["天氣好熱彰化", "下雨了彰化好玩嗎", "下雨了雲林好玩嗎", "天氣好熱臺南"]:
            self.assertIsNone(weather._extract_city(t), t)

    def test_two_places_keep_old_answer(self):
        for t in ["彰化還是雲林明天會下雨", "臺中跟臺南明天會下雨嗎"]:
            self.assertIsNone(weather._extract_city(t), t)
        # 舊的地名照舊（最前面那個）
        self.assertEqual(weather._extract_city("彰化跟屏東明天會下雨嗎"), "屏東")
        self.assertEqual(weather._extract_city("彰化跟台中明天會下雨嗎"), "台中")

    def test_tai_inside_other_words(self):
        for t in ["平臺中明天會下雨嗎", "舞臺東西明天會下雨嗎要收嗎"]:
            self.assertIsNone(weather._extract_city(t), t)

    def test_tai_inside_ordinary_words_keeps_old_answer(self):
        # 臺X 只有在句首、非中文字後面、或「去到在住回從來往」後面才算地名
        for t in ["露臺東西明天要收嗎會下雨", "明天天臺東西會淋雨嗎", "前臺東西明天會淋到雨嗎",
                  "窗臺中間的花明天會下雨嗎", "看臺中間明天會不會下雨", "明天轉臺中天新聞說會下雨嗎",
                  "站臺北邊明天會下雨嗎", "上臺北明天會下雨嗎"]:
            self.assertIsNone(weather._extract_city(t), t)
        for t, place in {"去臺中明天會下雨嗎": "台中", "我住臺北明天會下雨嗎": "台北",
                         "小棉襖 臺南明天會下雨嗎": "台南", "，臺東明天會下雨嗎": "台東",
                         "星期五臺中會下雨嗎": "台中"}.items():
            self.assertEqual(weather._extract_city(t), place, t)

    def test_second_place_anywhere_keeps_old_answer(self):
        self.assertIsNone(weather._extract_city("彰化明天會下雨嗎雲林呢"))
        self.assertIsNone(weather._extract_city("臺中明天會下雨嗎臺南呢"))
        # 有「天氣」時原本就照字面查，查的不是同一個地方就照舊
        self.assertEqual(weather._extract_city("彰化跟斗六天氣"), "彰化跟斗六")
        self.assertEqual(weather._extract_city("彰化縣天氣"), "彰化縣")
        self.assertEqual(weather._extract_city("臺南天氣真好"), "台南")

    def test_bank_is_not_the_county(self):
        for t in ["彰化銀行明天會下雨嗎", "我去彰化銀行領錢明天會下雨嗎", "雲林銀行明天會下雨嗎"]:
            self.assertIsNone(weather._extract_city(t), t)
        for t in ["彰化師大明天會下雨嗎", "雲林科大明天會下雨嗎", "雲林人明天會下雨嗎"]:
            self.assertIsNotNone(weather._extract_city(t), t)

    def test_lianjiang_not_guessed(self):
        # 連江也是福建的縣名，geocoder 查不準，維持原樣
        self.assertIsNone(weather._extract_city("連江明天會下雨嗎"))

    def test_no_place_still_default(self):
        for t in ["明天會下雨嗎", "明天上班要帶傘嗎", "等一下會下雨嗎"]:
            self.assertIsNone(weather._extract_city(t), t)


if __name__ == "__main__":
    unittest.main()

"""聊天被當成指令（2026-12 重播稽核）：打卡、寶可夢、QR、天氣、摘要。全部 mock。"""
import os
import sys
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_commands_routing import RoutingBase  # noqa: E402

import commands  # noqa: E402
import weather  # noqa: E402

_NOW = datetime(2026, 12, 9, 10, 30, tzinfo=weather.TW_TZ)  # 週三


class _FixedDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return _NOW.astimezone(tz) if tz else _NOW.replace(tzinfo=None)


class ChatBase(RoutingBase):
    def setUp(self):
        super().setUp()
        self.poke = mock.Mock(return_value=("<寶可夢>", None))
        self.qr = mock.Mock(return_value=("<QR>", "https://img.invalid/qr.png"))
        for name, m in (("fetch_pokemon_detail", self.poke), ("fetch_qr_code", self.qr)):
            mock.patch.object(commands, name, m).start()
        mock.patch.object(weather, "datetime", _FixedDT).start()
        # 落到聊天的訊息不要真的去叫 LLM／對話
        mock.patch.object(commands, "try_dispatch", mock.Mock(return_value=(None, None))).start()


# ── 1. 打卡 ─────────────────────────────
class CheckinChatTests(ChatBase):
    def test_usage_questions_get_hint(self):
        for text in ("打卡有用嗎", "打卡要怎麼用", "打卡怎麼打", "打卡的時候要寫什麼",
                     "打卡怎麼用", "打卡要怎麼打？", "打卡如何使用", "打卡的格式", "打卡是什麼"):
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                self.assertEqual(self.run_text(text), [commands._CHECKIN_HINT])
                self.h["handle_checkin"].assert_not_called()

    def test_time_clock_is_not_a_checkin(self):
        for text in ("打卡機壞了", "打卡機在哪"):
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                out = self.run_text(text)
                self.h["handle_checkin"].assert_not_called()
                self.assertNotIn(commands._CHECKIN_HINT, out)

    def test_real_checkins_still_recorded(self):
        for text in ("打卡跑步30分鐘", "打卡了！", "打卡啦", "打卡完成", "打卡 今天有運動嗎",
                     "打卡 跑步沒偷懶", "打卡", "打卡！", "打卡：讀英文", "打卡讀英文", "打卡 怎麼打",
                     "打卡有運動", "打卡要早睡", "打卡\n跑步", "打卡機車騎了一小時"):
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                self.assertEqual(self.run_text(text), ["<打卡>"])
                self.h["handle_checkin"].assert_called_once_with("毛毛", text, ["讀英文"])


# ── 2. 寶可夢 ─────────────────────────────
class PokemonTests(ChatBase):
    def test_chat_about_pokemon_is_not_a_lookup(self):
        for text in ("寶可夢好好玩", "寶可夢好可愛", "寶可夢卡牌好貴", "寶可夢是什麼"):
            with self.subTest(text=text):
                self.poke.reset_mock()
                self.run_text(text)
                self.poke.assert_not_called()

    def test_real_lookups(self):
        cases = {"寶可夢 皮卡丘": "皮卡丘", "寶可夢 pikachu": "pikachu", "寶可夢 25": "25",
                 "寶可夢pikachu": "pikachu", "寶可夢25": "25", "寶可夢\n皮卡丘": "皮卡丘",
                 "寶可夢 皮卡丘\n好可愛": "皮卡丘", "寶可夢 好好玩": "好好玩"}
        for text, arg in cases.items():
            with self.subTest(text=text):
                self.poke.reset_mock()
                self.assertEqual(self.run_text(text), ["<寶可夢>"])
                self.poke.assert_called_once_with(arg)


# ── 3. QR ─────────────────────────────
class QrTests(ChatBase):
    def test_talking_about_qr_code_is_not_a_command(self):
        for text in ("QR code 在哪", "QR code", "qr code 怎麼掃", "QR Code 在這", "QR codes are cool"):
            with self.subTest(text=text):
                self.qr.reset_mock()
                self.run_text(text)
                self.qr.assert_not_called()

    def test_real_qr(self):
        cases = {"QR https://example.com/x": "https://example.com/x", "QR 任意文字": "任意文字",
                 "qr 我的名片": "我的名片", "QR 第一行\n第二行": "第一行\n第二行",
                 "QR code https://example.com/x": "https://example.com/x", "QR coder": "coder"}
        for text, arg in cases.items():
            with self.subTest(text=text):
                self.qr.reset_mock()
                self.assertEqual(self.run_text(text), [("<QR>", "https://img.invalid/qr.png")])
                self.qr.assert_called_once_with(arg)


# ── 4. 天氣 ─────────────────────────────
class WeatherChatTests(ChatBase):
    def test_weather_statements_get_no_forecast(self):
        for text in ("記得帶傘", "明天記得帶傘喔", "外面在下雨", "下雨了", "今天天氣真好我們去公園",
                     "上星期天天氣很好", "昨天天氣好好", "天氣好熱", "今天天氣好好"):
            with self.subTest(text=text):
                self.h["get_weather_v2"].reset_mock()
                self.run_text(text)
                self.h["get_weather_v2"].assert_not_called()

    def test_weather_requests_still_answered(self):
        for text in ("天氣", "台北天氣", "明天天氣", "明天會下雨嗎", "要帶傘嗎", "這週五天氣如何",
                     "今天適合出門嗎", "天氣 台北", "星期三天氣", "後天會下雨嗎", "今天會冷嗎",
                     "外面在下雨嗎", "外面有下雨嗎", "現在氣溫幾度", "今天溫度多少", "天氣好嗎",
                     "明天天氣很冷嗎", "記得帶傘嗎", "天氣怎樣", "明天要帶傘", "下雨天不想出門"):
            with self.subTest(text=text):
                self.assertEqual(self.run_text(text), ["<天氣>"])


# ── 5. 摘要 ─────────────────────────────
class TldrTests(ChatBase):
    def test_url_then_extra_lines_takes_only_url(self):
        for text in ("摘要 https://example.com/a\n幫我看", "摘要 https://example.com/a\n\n謝謝",
                     "摘要\nhttps://example.com/a", "摘要https://example.com/a", "摘要 https://example.com/a"):
            with self.subTest(text=text):
                self.h["fetch_tldr"].reset_mock()
                self.assertEqual(self.run_text(text), ["<摘要>"])
                self.h["fetch_tldr"].assert_called_once_with("https://example.com/a")

    def test_long_text_keeps_all_lines(self):
        text = "摘要 這是一段很長的文字\n第二行也是內容"
        self.assertEqual(self.run_text(text), ["<摘要>"])
        self.h["fetch_tldr"].assert_called_once_with("這是一段很長的文字\n第二行也是內容")


if __name__ == "__main__":
    unittest.main()

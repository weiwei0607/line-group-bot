"""main 上就有的六個路由舊 bug（532 則訊息行為比對找到的）。全部 mock，不打外部服務。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_commands_routing import RoutingBase  # noqa: E402

import commands  # noqa: E402
import dispatch  # noqa: E402


# ── 1. 「打卡了嗎」不是打卡 ─────────────────────────────
class CheckinQuestionTests(RoutingBase):
    def test_question_tails_do_not_check_in(self):
        for text in ("打卡了嗎", "打卡成功了嗎", "打卡了沒", "打卡了沒有？", "打卡了嗎?", "打卡好了嗎", "打卡?"):
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                out = self.run_text(text)
                self.h["handle_checkin"].assert_not_called()
                self.assertEqual(out, [commands._CHECKIN_HINT])
                self.assertIn("今日打卡", out[0])

    def test_real_checkins_still_recorded(self):
        for text in ("打卡", "打卡！", "打卡 跑步30分鐘", "打卡跑步", "打卡：讀英文", "@小棉襖 打卡 背單字"):
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                self.assertEqual(self.run_text(text), ["<打卡>"])
                self.h["handle_checkin"].assert_called_once()


# ── 2／3. TTS 要有分隔符號；@ 之後不能再走對話 ─────────────
class TTSTests(RoutingBase):
    def setUp(self):
        super().setUp()
        self.audio = mock.Mock(return_value=True)
        self.tts = mock.Mock(return_value=(b"x", "audio/mpeg"))
        for p in (
            mock.patch.dict(os.environ, {"RENDER_EXTERNAL_URL": "https://bot.invalid"}),
            mock.patch("api_helpers.text_to_speech", self.tts),
            mock.patch("api_helpers.save_tts_audio", mock.Mock(return_value="f.mp3")),
            mock.patch("line_push.reply_audio", self.audio),
        ):
            p.start()

    def test_chat_starting_with_command_word_is_not_read_aloud(self):
        for text in ("說真的我不想去", "讀書好累", "念書去", "說到這個我想到", "說出來你可能不信"):
            with self.subTest(text=text):
                self.run_text(text)
                self.audio.assert_not_called()
                self.tts.assert_not_called()

    def test_documented_forms_still_speak(self):
        for text, spoken in (("說 你好", "你好"), ("念 早安", "早安"), ("唸：晚安", "晚安"),
                             ("讀:abc", "abc"), ("說出來 好喔", "好喔"),
                             ("說 第一行\n第二行", "第一行\n第二行")):
            with self.subTest(text=text):
                self.audio.reset_mock(); self.tts.reset_mock()
                self.assertEqual(self.run_text(text), [])
                self.tts.assert_called_once_with(spoken, "zh-TW")
                self.audio.assert_called_once()

    def test_addressed_tts_replies_once(self):
        out = self.run_text("@小棉襖 說 你好")
        self.audio.assert_called_once()
        self.h["handle_mention"].assert_not_called()
        self.assertEqual(out, [])


# ── 4. 找運動 單字部位 ─────────────────────────────────
class ExerciseBodyPartTests(unittest.TestCase):
    def test_short_forms_map_to_table_keys(self):
        cases = {"找運動 胸": "胸部", "找運動 腿": "腿部", "找運動 背": "背部",
                 "找運動 胸部": "胸部", "找運動 腹肌": "腹部", "找運動 肩": "肩膀", "找運動 手": "手臂",
                 "今日運動": None}
        for text, part in cases.items():
            with self.subTest(text=text), mock.patch.object(dispatch, "fetch_exercise", return_value="ok") as fe:
                dispatch.try_dispatch(text)
                fe.assert_called_once_with(part)


# ── 5. 多行訊息 ───────────────────────────────────────
class MultiLineTests(RoutingBase):
    def test_single_line_args_take_first_line(self):
        with mock.patch.object(commands, "fetch_spotify_track", return_value="<歌>") as f:
            self.assertEqual(self.run_text("找歌 小幸運\n田馥甄唱的"), ["<歌>"])
            f.assert_called_once_with("小幸運")
        with mock.patch.object(commands, "fetch_imdb", return_value="<電影>") as f:
            self.assertEqual(self.run_text("查電影 Inception\n好看嗎"), ["<電影>"])
            f.assert_called_once_with("Inception")

    def test_youtube_first_line(self):
        self.run_text("找影片 貓咪\n要可愛的")
        args = self.h["_async_push"].call_args[0]
        self.assertEqual(args[2:], (commands.fetch_youtube, "貓咪"))

    def test_pokemon_first_line(self):
        with mock.patch.object(commands, "fetch_pokemon_detail", return_value="<寶>") as f:
            self.assertEqual(self.run_text("寶可夢 皮卡丘\n好可愛"), ["<寶>"])
            f.assert_called_once_with("皮卡丘")

    def test_cocktail_first_line(self):
        with mock.patch.object(dispatch, "fetch_cocktail", return_value="ok") as f:
            dispatch.try_dispatch("調酒 馬丁尼\n謝謝")
            f.assert_called_once_with("馬丁尼")

    def test_qr_keeps_all_lines(self):
        with mock.patch.object(commands, "fetch_qr_code", return_value=("<qr>", None)) as f:
            self.run_text("QR 第一行\n第二行")
            f.assert_called_once_with("第一行\n第二行")

    def test_multiline_note_is_saved(self):
        from handlers import notebook
        sent = []
        with mock.patch.object(notebook, "add_note", return_value=True) as add:
            notebook.handle_notebook_command("RT", "記事 清單\n牛奶\n雞蛋", "毛毛", lambda _t, s: sent.append(s))
        add.assert_called_once_with("毛毛", "清單", "牛奶\n雞蛋")


# ── 6. 小數不是日期 ───────────────────────────────────
class DecimalIsNotDateTests(RoutingBase):
    def test_decimal_with_unit_is_not_countdown(self):
        for text in ("距離車站1.5公里", "距離捷運站0.8km", "距離目標還差2.5", "離公司3.2公里而已"):
            with self.subTest(text=text):
                self.h["handle_countdown"].reset_mock()
                self.run_text(text)
                self.h["handle_countdown"].assert_not_called()
                self.assertIsNone(dispatch.try_dispatch(text)[0])

    def test_real_dates_still_countdown(self):
        for text in ("距離12.25還有幾天", "12.25還有幾天", "距離 2027.1.1", "距離12/25還有幾天", "倒數 12.25"):
            with self.subTest(text=text):
                self.assertTrue(commands._COUNTDOWN_DATE_RE.search(text), text)
                with mock.patch.object(dispatch, "handle_countdown", return_value="<倒>") as hc:
                    self.assertEqual(dispatch.try_dispatch(text)[0], "<倒>")
                    hc.assert_called_once()


if __name__ == "__main__":
    unittest.main()

"""commands.py 路由修復的測試（2026-11-29 稽核 dispatch 2、3 與小問題、security 2）。
全部 mock，不打 LINE／Sheets／Gemini。
"""
import io
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_cmd_routing.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import commands  # noqa: E402
import dispatch  # noqa: E402

GROUP = "Cmine"
STOLEN = "<<被 try_dispatch 搶走>>"


class _NoThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


class RoutingBase(unittest.TestCase):
    """跑 handle_message，把所有回覆收進 self.sent；個別測試再蓋掉要觀察的 handler。"""

    def setUp(self):
        self.sent = []

        def _text(_tok, txt):
            self.sent.append(txt)
            return True

        def _img_text(_tok, img, txt):
            self.sent.append((txt, img))
            return True

        self.h = {}
        named = {
            "handle_view_goals": "<查目標>", "handle_cycle_progress": "<進度>",
            "handle_today_checkins": "<今日打卡>", "handle_last_cycle": "<上週期>",
            "handle_view_todos": "<待辦>", "handle_checkin": "<打卡>",
            "handle_set_goals": "<設目標>", "handle_add_todo": "<提醒>",
            "handle_complete_todo": "<完成待辦>", "fetch_tldr": "<摘要>",
            "handle_translate": "<翻譯>", "handle_countdown": "<倒數>",
            "get_weather_v2": "<天氣>", "get_exchange_rate": "<匯率>",
            "handle_mention": "<對話>", "handle_overtime": "<加班>",
            "handle_tired": "<好累>", "set_nickname": True, "set_zodiac": True,
            "handle_quiz": None, "handle_vote": None, "handle_japanese_question": None,
            "handle_notebook_command": False, "handle_link_command": False,
            "rate_limit_check": True, "translate_get": None, "_should_log": False,
            "get_member_label": "毛毛", "get_cycle_info": ("C1", 3, 10),
            "get_goals": {"毛毛": ["讀英文"]}, "get_checkin_stats": {"毛毛": [1, 2]},
            "get_streak": 2,
        }
        patches = [mock.patch.dict(os.environ, {"LINE_GROUP_ID": GROUP})]
        for name, rv in named.items():
            self.h[name] = mock.Mock(return_value=rv)
            patches.append(mock.patch.object(commands, name, self.h[name]))
        for name in ("update_last_activity", "_remember", "_async_push"):
            self.h[name] = mock.Mock()
            patches.append(mock.patch.object(commands, name, self.h[name]))
        patches += [
            mock.patch.object(commands, "threading", types.SimpleNamespace(Thread=_NoThread)),
            mock.patch.object(commands, "reply", side_effect=_text),
            mock.patch("line_push.reply_text", side_effect=_text),
            mock.patch("line_push.reply_image_with_text", side_effect=_img_text),
            mock.patch("line_push.reply_image", side_effect=lambda _t, img: self.sent.append(("", img))),
            mock.patch("mood_replies.detect_mood", return_value=None),
            mock.patch("random.random", return_value=0.0),  # 關鍵字回覆一律觸發，才看得出有沒有被搶
        ]
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)

    def run_text(self, text, uid="U1"):
        self.sent.clear()
        src = mock.Mock(group_id=GROUP, user_id=uid)
        msg = mock.Mock(text=text, quoted_message_id=None)
        commands.handle_message(mock.Mock(message=msg, reply_token="RT", source=src))
        return list(self.sent)

    def steal_everything(self):
        """模擬 dispatch.py 的關鍵字表什麼都搶（不管對方有沒有把 pattern 加錨點，順序都要對）。"""
        m = mock.Mock(return_value=(STOLEN, None))
        mock.patch.object(commands, "try_dispatch", m).start()
        return m


# ── 1. _TEXT_DISPATCH 有接上 ─────────────────────────────
class TextDispatchTests(RoutingBase):
    def test_exact_commands_get_a_reply(self):
        cases = {
            "查目標": "<查目標>", "進度": "<進度>", "今日打卡": "<今日打卡>",
            "上週期": "<上週期>", "待辦": "<待辦>", "查待辦": "<待辦>",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.run_text(text), [expected])

    def test_quota(self):
        self.assertEqual(self.run_text("配額"), [commands._QUOTA_TEXT])

    def test_exact_command_wins_over_keyword_table(self):
        td = self.steal_everything()
        self.assertEqual(self.run_text("查目標"), ["<查目標>"])
        td.assert_not_called()

    def test_addressed_exact_command(self):
        self.assertEqual(self.run_text("@小棉襖 查目標"), ["<查目標>"])

    def test_handler_error_gives_friendly_reply(self):
        self.h["handle_view_goals"].side_effect = RuntimeError("sheets down")
        out = self.run_text("查目標")
        self.assertEqual(len(out), 1)
        self.assertNotIn("sheets down", out[0])

    def test_non_command_text_not_affected(self):
        self.assertEqual(commands.run_text_commands("今天的進度還不錯"), None)


# ── 2. 打卡記錄／打卡進度不是打卡 ────────────────────────
class CheckinAliasTests(RoutingBase):
    def test_checkin_record_does_not_write_checkin(self):
        out = self.run_text("打卡記錄")
        self.h["handle_checkin"].assert_not_called()
        self.assertEqual(len(out), 1)
        self.assertIn("毛毛 的打卡記錄", out[0])

    def test_checkin_progress_does_not_write_checkin(self):
        self.assertEqual(self.run_text("打卡進度"), ["<進度>"])
        self.h["handle_checkin"].assert_not_called()

    def test_real_checkin_still_works(self):
        self.assertEqual(self.run_text("打卡 今天讀了英文"), ["<打卡>"])
        self.h["handle_checkin"].assert_called_once_with("毛毛", "打卡 今天讀了英文", ["讀英文"])


# ── 3. 「前綴＋內容」指令不被關鍵字表搶走 ─────────────────
class PrefixBeforeKeywordTests(RoutingBase):
    def test_prefix_commands_skip_keyword_table(self):
        self.steal_everything()
        cases = [
            ("打卡 今天跑步5公里，距離目標更近了", "handle_checkin"),
            ("設目標：每天講一個笑話 / 運動", "handle_set_goals"),
            ("提醒我 明天 帶貓貓打疫苗", "handle_add_todo"),
            ("完成待辦 帶貓貓打疫苗", "handle_complete_todo"),
            ("摘要 兩地距離約300公里，開車要三小時", "fetch_tldr"),
            ("翻 日文 這個笑話好冷", "handle_translate"),
            ("記事 貓貓 疫苗每年打一次", "handle_notebook_command"),
            ("投票 養什麼 貓貓 狗狗", "handle_vote"),
        ]
        for text, handler in cases:
            with self.subTest(text=text):
                self.h[handler].reset_mock()
                out = self.run_text(text)
                self.assertNotIn(STOLEN, out)
                self.assertTrue(self.h[handler].called, f"{handler} 沒被呼叫")

    def test_async_prefix_commands_skip_keyword_table(self):
        self.steal_everything()
        for text, fn, arg in [("找影片 貓貓", commands.fetch_youtube, "貓貓"),
                              ("改寫 這個冷笑話不好笑", commands.rewrite_text, "這個冷笑話不好笑")]:
            with self.subTest(text=text):
                self.h["_async_push"].reset_mock()
                out = self.run_text(text)
                self.assertNotIn(STOLEN, out)
                args = self.h["_async_push"].call_args[0]
                self.assertEqual((args[2], args[3]), (fn, arg))

    def test_vote_reply_is_sent(self):
        self.steal_everything()
        self.h["handle_vote"].return_value = "<投票開始>"
        self.assertEqual(self.run_text("投票 養什麼 貓貓 狗狗"), ["<投票開始>"])

    def test_prefix_commands_not_stolen_by_later_keyword_branches(self):
        """摘要／翻／改寫／找影片／投票 原本排在倒數、匯率、天氣、加班好累這些關鍵字分支後面。"""
        self.steal_everything().return_value = (None, None)
        self.assertEqual(self.run_text("摘要 兩地距離約300公里，明天會下雨"), ["<摘要>"])
        self.assertEqual(self.run_text("翻 英文 明天會下雨嗎"), ["<翻譯>"])
        self.h["handle_vote"].return_value = "<投票開始>"
        self.assertEqual(self.run_text("投票 換什麼 日幣 美金"), ["<投票開始>"])
        self.h["handle_vote"].return_value = None
        self.run_text("改寫 我今天加班好累，天氣又差")
        self.assertEqual(self.h["_async_push"].call_args[0][2], commands.rewrite_text)
        self.run_text("找影片 颱風天氣預報")
        self.assertEqual(self.h["_async_push"].call_args[0][2], commands.fetch_youtube)
        for name in ("handle_countdown", "get_weather_v2", "get_exchange_rate", "handle_overtime", "handle_tired"):
            self.h[name].assert_not_called()

    def test_plain_keyword_commands_still_dispatch(self):
        td = self.steal_everything()
        self.assertEqual(self.run_text("講個笑話"), [STOLEN])
        self.assertEqual(self.run_text("倒數 12/25"), [STOLEN])
        self.assertEqual(td.call_count, 2)


class AddressedTests(RoutingBase):
    def setUp(self):
        super().setUp()
        self.d_countdown = mock.Mock(return_value="<dispatch 倒數>")
        self.d_cat = mock.Mock(return_value="http://img/cat.png")
        mock.patch.object(dispatch, "handle_countdown", self.d_countdown, create=True).start()
        mock.patch.object(dispatch, "fetch_cat_image", self.d_cat, create=True).start()

    def test_addressed_chat_is_not_a_countdown(self):
        out = self.run_text("@小棉襖 你覺得人跟人之間的距離是什麼")
        self.assertEqual(out, ["<對話>"])
        self.d_countdown.assert_not_called()
        self.h["handle_countdown"].assert_not_called()

    def test_addressed_chat_is_not_a_cat_picture(self):
        out = self.run_text("@小棉襖 我家貓貓最近都不吃飯怎麼辦")
        self.assertEqual(out, ["<對話>"])
        self.d_cat.assert_not_called()

    def test_link_handler_is_told_when_addressed(self):
        """handlers/links.py 靠 addressed 判斷「@小棉襖 幫我看 https://…」不是要存連結。"""
        self.run_text("@小棉襖 幫我看這個 https://example.com/a")
        self.assertIs(self.h["handle_link_command"].call_args[1]["addressed"], True)
        self.run_text("https://example.com/a")
        self.assertIs(self.h["handle_link_command"].call_args[1]["addressed"], False)

    def test_addressed_short_command_still_dispatches(self):
        out = self.run_text("@小棉襖 貓貓")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1], "http://img/cat.png")

    def test_addressed_countdown_command_still_works(self):
        out = self.run_text("@小棉襖 倒數 2026/12/25 聖誕節")
        self.assertIn(out, (["<dispatch 倒數>"], ["<倒數>"]))

    def test_unaddressed_countdown_unchanged(self):
        out = self.run_text("距離12/25還有幾天")
        self.assertIn(out, (["<dispatch 倒數>"], ["<倒數>"]))


# ── 4. 語音轉文字：金鑰不進 URL、不進 log ─────────────────
class AudioKeyTests(unittest.TestCase):
    KEY = "AIzaFAKE_KEY_do_not_leak_123456"

    def _event(self):
        src = mock.Mock(group_id=GROUP, user_id="U1")
        return mock.Mock(message=mock.Mock(id="m1"), reply_token="RT", source=src)

    def _run(self, post):
        out, err = io.StringIO(), io.StringIO()
        line_resp = mock.Mock(content=b"abc")
        with mock.patch.dict(os.environ, {"LINE_GROUP_ID": GROUP, "GEMINI_API_KEY": self.KEY}), \
                mock.patch.object(commands.requests, "get", return_value=line_resp), \
                mock.patch.object(commands.requests, "post", post), \
                mock.patch.object(commands, "reply") as rep, \
                mock.patch("handlers.media.handle_audio") as shazam, \
                self.assertLogs(level="DEBUG") as logs, \
                redirect_stdout(out), redirect_stderr(err):
            commands._logging.getLogger().debug("probe")  # assertLogs 需要至少一筆
            commands.handle_audio(self._event())
        return rep, shazam, out.getvalue() + err.getvalue() + "\n".join(logs.output)

    def test_key_in_header_not_url(self):
        resp = mock.Mock()
        resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "你好"}]}}]}
        post = mock.Mock(return_value=resp)
        rep, _, _ = self._run(post)
        url = post.call_args[0][0]
        self.assertNotIn(self.KEY, url)
        self.assertNotIn("key=", url)
        self.assertEqual(post.call_args[1]["headers"]["x-goog-api-key"], self.KEY)
        self.assertIn("你好", rep.call_args[0][1])

    def test_error_log_has_no_key(self):
        import requests
        boom = requests.HTTPError(
            f"429 Client Error for url: https://generativelanguage.googleapis.com/x?key={self.KEY}")
        boom.response = mock.Mock(status_code=429)
        post = mock.Mock(side_effect=boom)
        _, shazam, captured = self._run(post)
        self.assertNotIn(self.KEY, captured)
        self.assertIn("HTTPError", captured)
        self.assertIn("429", captured)
        shazam.assert_called_once()  # 轉錄失敗照舊退回 Shazam


# ── 5. 小問題 ────────────────────────────────────────────
class SmallFixTests(RoutingBase):
    def setUp(self):
        super().setUp()
        self.steal_everything().return_value = (None, None)

    def test_wake_me_up_is_not_a_rename(self):
        for text in ("叫我起床", "叫我一下", "叫我 明天七點 起床", "叫我一聲", "叫我吃飯", "叫我回家",
                     "叫我起來", "叫我幫忙", "叫我去買菜", "叫我的時候大聲一點", "叫我幹嘛", "叫我 起床",
                     "叫我一下 好嗎", "叫我寶貝好嗎", "叫我老公下班來接我一下", "叫我", "叫我 "):
            with self.subTest(text=text):
                self.assertEqual(self.run_text(text), [])
        self.h["set_nickname"].assert_not_called()

    def test_wake_me_up_addressed_goes_to_chat(self):
        self.assertEqual(self.run_text("@小棉襖 叫我起床"), ["<對話>"])
        self.h["set_nickname"].assert_not_called()

    def test_rename_without_space_works(self):
        for text, name in (("叫我小明", "小明"), ("@小棉襖 叫我小明", "小明"), ("叫我女王陛下", "女王陛下"),
                           ("叫我Kevin", "Kevin"), ("叫我  阿嬤", "阿嬤")):
            with self.subTest(text=text):
                self.h["set_nickname"].reset_mock()
                out = self.run_text(text)
                self.h["set_nickname"].assert_called_once_with("U1", name)
                self.assertIn(f"「{name}」", out[0])

    def test_rename_with_several_words_gets_usage_hint(self):
        for text in ("叫我 女王 陛下", "叫我 小明\n謝謝"):
            with self.subTest(text=text):
                out = self.run_text(text)
                self.assertEqual(len(out), 1)
                self.assertIn("叫我 暱稱", out[0])
        self.h["set_nickname"].assert_not_called()

    def test_wake_me_up_does_not_block_later_keyword_branches(self):
        """不是改暱稱的句子要繼續往下比對，不能卡在暱稱分支。"""
        self.assertEqual(self.run_text("叫我去加班"), ["<加班>"])

    def test_rename_with_space_still_works(self):
        out = self.run_text("叫我 阿明")
        self.h["set_nickname"].assert_called_once_with("U1", "阿明")
        self.assertIn("阿明", out[0])

    def test_i_am_student_is_not_a_zodiac(self):
        self.assertEqual(self.run_text("我是學生"), [])
        self.h["set_zodiac"].assert_not_called()

    def test_zodiac_binding_still_works(self):
        for text in ("我是天蠍", "我是天蠍座", "我是 天蠍座"):
            with self.subTest(text=text):
                self.h["set_zodiac"].reset_mock()
                self.assertIn("天蠍", self.run_text(text)[0])
                self.h["set_zodiac"].assert_called_once_with("U1", "天蠍")

    def test_unknown_zodiac_with_suffix_still_hints(self):
        self.assertIn("不認識這個星座", self.run_text("我是肉食座")[0])

    def test_free_tomorrow_is_not_weather(self):
        for text in ("明天有空嗎", "星期三要開會嗎？"):
            with self.subTest(text=text):
                self.assertEqual(self.run_text(text), [])
        self.h["get_weather_v2"].assert_not_called()

    def test_weather_questions_still_work(self):
        for text in ("明天會下雨嗎", "明天會冷嗎", "後天要帶外套嗎？", "天氣 台北"):
            with self.subTest(text=text):
                self.assertEqual(self.run_text(text), ["<天氣>"])

    def test_bmi_zero_height(self):
        for text in ("BMI 0 55", "BMI 165 0", "bmi 0.0 60"):
            with self.subTest(text=text):
                out = self.run_text(text)
                self.assertEqual(len(out), 1)
                self.assertIn("BMI 165 55", out[0])

    def test_bmi_normal(self):
        self.assertIn("BMI：20.2", self.run_text("BMI 165 55")[0])

    def test_did_you_set_goals_does_not_overwrite(self):
        """問句／語助詞／抱怨不是目標：不覆蓋目標，回格式提示。"""
        for text in ("設目標了嗎", "設目標了沒", "設目標了", "設目標要怎麼設？", "設目標怎麼用",
                     "設目標好難喔", "設目標了嗎？", "設目標好了沒", "設目標的格式是什麼"):
            with self.subTest(text=text):
                out = self.run_text(text)
                self.assertEqual(len(out), 1)
                self.assertIn("設目標：目標1 / 目標2", out[0])
        self.h["handle_set_goals"].assert_not_called()

    def test_set_goals_forms_still_work(self):
        for text in ("設目標：讀英文 / 運動", "設目標 讀英文", "設目標讀英文", "設目標", "設目標\n1. 讀英文\n2. 運動",
                     "設目標過年前瘦三公斤", "設目標每天運動30分鐘可以嗎", "設目標：了嗎", "設目標 怎麼煮飯學起來",
                     "設目標好好吃飯", "設目標過年前完成"):
            with self.subTest(text=text):
                self.h["handle_set_goals"].reset_mock()
                self.assertEqual(self.run_text(text), ["<設目標>"])
                self.h["handle_set_goals"].assert_called_once_with("毛毛", text)


# ── 倒數：閒聊裡的「距離」「還有幾天」不算 ───────────────
class CountdownTests(RoutingBase):
    def setUp(self):
        super().setUp()
        self.steal_everything().return_value = (None, None)  # 只看 commands.py 自己的倒數分支

    def test_chat_is_not_countdown(self):
        for text in ("距離上次回家已經三個月了", "我們家距離車站很近", "還有幾天過年", "距離過年還有幾天"):
            with self.subTest(text=text):
                self.assertEqual(self.run_text(text), [])
        with mock.patch.object(commands, "handle_leave", return_value="<請假>"):
            self.assertEqual(self.run_text("年假還有幾天"), ["<請假>"])  # 照一般的請假關鍵字回覆
        self.h["handle_countdown"].assert_not_called()

    def test_countdown_commands(self):
        for text in ("倒數 12/25", "倒數12/25", "倒數", "倒數計時開始", "距離12/25還有幾天",
                     "12/25還有幾天", "距離 2026/12/25", "到 2026-12-25 還有幾天？"):
            with self.subTest(text=text):
                self.h["handle_countdown"].reset_mock()
                self.assertEqual(self.run_text(text), ["<倒數>"])
                self.h["handle_countdown"].assert_called_once_with(text)

    def test_date_pattern_is_the_one_dispatch_uses(self):
        self.assertEqual(commands._COUNTDOWN_DATE_RE.pattern, dispatch._DATE)


# ── 等待翻譯輸入時，整句指令表的詞是要翻的內容 ───────────
class PendingTranslateTests(RoutingBase):
    def setUp(self):
        super().setUp()
        self.steal_everything().return_value = (None, None)
        self.h["translate_text"] = mock.Mock(side_effect=lambda t, lang: f"<譯:{t}:{lang}>")
        self.deleted = mock.Mock()
        mock.patch.object(commands, "translate_text", self.h["translate_text"]).start()
        mock.patch.object(commands, "translate_delete", self.deleted).start()

    def test_pending_translation_wins_over_exact_table(self):
        self.h["translate_get"].return_value = "ja"
        for text in ("進度", "目標", "待辦", "額度", "打卡進度"):
            with self.subTest(text=text):
                self.deleted.reset_mock()
                self.assertEqual(self.run_text(text), [f"<譯:{text}:ja>"])
                self.deleted.assert_called_once_with("U1")
        for name in ("handle_cycle_progress", "handle_view_goals", "handle_view_todos", "handle_checkin"):
            self.h[name].assert_not_called()

    def test_no_pending_translation_table_still_answers(self):
        self.assertEqual(self.run_text("進度"), ["<進度>"])
        self.assertEqual(self.run_text("打卡進度"), ["<進度>"])
        self.h["translate_text"].assert_not_called()

    def test_state_only_looked_up_for_table_words(self):
        self.run_text("查電影 乘風破浪")
        self.h["translate_get"].assert_not_called()


if __name__ == "__main__":
    unittest.main()

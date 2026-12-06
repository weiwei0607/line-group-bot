"""handlers 稽核修復的測試（links / notebook / media / todos）。
全部 mock，不打外部 API、不碰真實 Sheet。
"""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_handlers.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

from handlers import links, notebook, media, todos  # noqa: E402
import state  # noqa: E402


# ── 1. 自動存連結不能搶走指令與對話 ──────────────────────────
class TestLinkAutoSaveDoesNotSwallow(unittest.TestCase):
    def _call(self, text, **kw):
        reply = mock.Mock()
        with mock.patch.object(links, "save_link", return_value=True) as save:
            handled = links.handle_link_command("tok", text, "太后", reply, **kw)
        return handled, save, reply

    def test_command_prefix_with_url_is_not_claimed(self):
        for text in (
            "QR https://example.com",
            "qr https://example.com",
            "摘要 https://example.com/news",
            "摘要https://example.com/news",
            "打卡 跑步 https://example.com/run",
            "提醒我 明天 看 https://example.com/a",
            "提醒 毛毛 明天 看 https://example.com/a",
            "改寫 這段 https://example.com/a",
            "找影片 https://example.com/a",
            "投票 去哪 https://a.example.com https://b.example.com",
            "!設暱稱 U123 https://example.com",
        ):
            handled, save, reply = self._call(text)
            self.assertFalse(handled, text)
            save.assert_not_called()
            reply.assert_not_called()

    def test_message_addressed_to_bot_is_not_claimed(self):
        # commands.py 會先把開頭的 @bot 去掉，所以由呼叫端用 addressed 告知
        handled, save, reply = self._call("你覺得這篇如何 https://example.com/a", addressed=True)
        self.assertFalse(handled)
        save.assert_not_called()
        reply.assert_not_called()

    def test_message_mentioning_bot_name_is_not_claimed(self):
        for text in (
            "小棉襖 你覺得這篇如何 https://example.com/a",
            "你看 @小棉襖 https://example.com/a",
            "機器人幫我看 https://example.com/a",
        ):
            handled, save, reply = self._call(text)
            self.assertFalse(handled, text)
            save.assert_not_called()

    def test_plain_link_is_still_saved(self):
        for text in (
            "https://example.com/a",
            "看這個 https://example.com/a",
            # 網址本身含 bot 不算點名
            "https://example.com/robot/x",
            "https://example.com/chatbot",
            # 網址路徑裡剛好有 bot 的名字也不算點名
            "https://zh.wikipedia.org/wiki/機器人",
        ):
            handled, save, reply = self._call(text)
            self.assertTrue(handled, text)
            save.assert_called_once()
            reply.assert_called_once()
            self.assertIn("已儲存 1 個連結", reply.call_args[0][1])

    def test_ordinary_text_starting_with_command_word_is_saved(self):
        # 指令字同時也是一般用詞：後面沒有空白或冒號就不是指令，照舊存連結
        for text in (
            "寶可夢新片預告 https://youtu.be/abc",
            "打卡點在這 https://maps.app.goo.gl/xyz",
            "設目標達成了 https://example.com/a",
            "摘要在這裡 https://example.com/a",
            "筆記在這 https://example.com/a",
            "記事本範本 https://example.com/a",
            "連結庫教學 https://example.com/a",
            "提醒我一下這個 https://example.com/a",
            "提醒大家看 https://example.com/a",
            "完成待辦的方法 https://example.com/a",
            "幫我想目標的文章 https://example.com/a",
            "BMI計算機 https://example.com/a",
            "消耗熱量表 https://example.com/a",
            "配對星座的文章 https://example.com/a",
            "QRcode 產生器 https://example.com/a",
            "投票網址https://example.com/a",
            "找影片的網站 https://example.com/a",
        ):
            handled, save, reply = self._call(text)
            self.assertTrue(handled, text)
            save.assert_called_once()
            self.assertIn("已儲存 1 個連結", reply.call_args[0][1])

    def test_command_word_followed_by_space_or_colon_is_a_command(self):
        for text in (
            "寶可夢 皮卡丘 https://example.com/a",
            "寶可夢：皮卡丘 https://example.com/a",
            "打卡 跑步 https://example.com/run",
            "打卡：跑步 https://example.com/run",
            "打卡:跑步 https://example.com/run",
            "打卡\nhttps://example.com/run",
            "設目標 看完 https://example.com/l",
            "設目標：看完 https://example.com/l",
            "摘要 https://example.com/news",
            "摘要：https://example.com/news",
            "摘要https://example.com/news",
            "筆記 標題 https://example.com/a",
            "提醒我明天看 https://example.com/a",
            "提醒我12/5看 https://example.com/a",
            "提醒我晚上九點看 https://example.com/a",
            "提醒我 明天 看 https://example.com/a",
            "bmi 170 60 https://example.com/a",
        ):
            handled, save, reply = self._call(text)
            self.assertFalse(handled, text)
            save.assert_not_called()
            reply.assert_not_called()

    def test_addressed_ordinary_text_with_command_word_is_not_claimed(self):
        handled, save, reply = self._call("寶可夢新片預告 https://youtu.be/abc", addressed=True)
        self.assertFalse(handled)
        save.assert_not_called()

    def test_library_commands_still_work(self):
        reply = mock.Mock()
        with mock.patch.object(links, "list_links", return_value=[]):
            self.assertTrue(links.handle_link_command("tok", "連結庫", "太后", reply))
        reply.assert_called_once()


# ── 2. 網址 regex 不吃全形標點與中文 ─────────────────────────
class TestExtractUrls(unittest.TestCase):
    def test_fullwidth_punctuation_and_chinese_are_not_part_of_url(self):
        self.assertEqual(links.extract_urls("https://example.com/a，這個好看 快看"),
                         ["https://example.com/a"])
        self.assertEqual(links.extract_urls("你看https://example.com/a。還有https://example.com/b！"),
                         ["https://example.com/a", "https://example.com/b"])
        self.assertEqual(links.extract_urls("（https://example.com/a）「https://example.com/b」"),
                         ["https://example.com/a", "https://example.com/b"])

    def test_every_fullwidth_punctuation_ends_the_url(self):
        for ch in "，。！？；：、（）「」『』【】《》…～\u3000":
            self.assertEqual(links.extract_urls(f"https://example.com/a{ch}這個好看"),
                             ["https://example.com/a"], repr(ch))

    def test_chinese_in_path_or_query_is_kept_whole(self):
        cases = {
            "https://zh.wikipedia.org/wiki/臺灣":
                "https://zh.wikipedia.org/wiki/臺灣",
            "https://shopee.tw/現貨-保溫杯-i.123.456?sp_atk=abc 這個好看":
                "https://shopee.tw/現貨-保溫杯-i.123.456?sp_atk=abc",
            "這家不錯 https://www.google.com/maps/place/鼎泰豐/@25.03,121.56":
                "https://www.google.com/maps/place/鼎泰豐/@25.03,121.56",
            "https://example.com/a?q=貓&x=1":
                "https://example.com/a?q=貓&x=1",
            "https://zh.wikipedia.org/wiki/臺灣，這篇不錯":
                "https://zh.wikipedia.org/wiki/臺灣",
            "（https://zh.wikipedia.org/wiki/臺灣）":
                "https://zh.wikipedia.org/wiki/臺灣",
            "看 https://中文.tw/路徑 喔":
                "https://中文.tw/路徑",
        }
        for text, expected in cases.items():
            self.assertEqual(links.extract_urls(text), [expected], text)

    def test_chinese_url_is_saved_whole(self):
        reply = mock.Mock()
        with mock.patch.object(links, "save_link", return_value=True) as save:
            self.assertTrue(links.handle_link_command(
                "tok", "https://shopee.tw/現貨-保溫杯-i.123.456?sp_atk=abc 這個好看", "太后", reply))
        save.assert_called_once_with("太后", "https://shopee.tw/現貨-保溫杯-i.123.456?sp_atk=abc")

    def test_bare_scheme_is_not_a_url(self):
        self.assertEqual(links.extract_urls("網址開頭是 https:// 喔"), [])
        self.assertEqual(links.extract_urls("https://。"), [])

    def test_trailing_halfwidth_punctuation_is_stripped(self):
        self.assertEqual(links.extract_urls("see https://example.com/a."), ["https://example.com/a"])
        self.assertEqual(links.extract_urls("(https://example.com/a)"), ["https://example.com/a"])
        self.assertEqual(links.extract_urls("https://example.com/a, https://example.com/b?"),
                         ["https://example.com/a", "https://example.com/b"])

    def test_normal_urls_are_kept_whole(self):
        for url in (
            "https://example.com/a?x=1&y=2#frag",
            "https://zh.wikipedia.org/wiki/%E5%8F%B0%E5%8C%97",
            "https://en.wikipedia.org/wiki/Foo_(bar)",
            "http://example.com:8080/p/a-b_c~d/index.html",
            "https://www.youtube.com/watch?v=abc123&t=10s",
            "https://maps.app.goo.gl/AbC123",
        ):
            self.assertEqual(links.extract_urls(f"看 {url} 喔"), [url])

    def test_duplicates_removed_in_order(self):
        self.assertEqual(
            links.extract_urls("https://a.example.com https://b.example.com https://a.example.com"),
            ["https://a.example.com", "https://b.example.com"])


# ── 3. 寫 Sheets 前用 safe_cell 包使用者文字與網頁抓來的文字 ──
class TestSafeCellOnWrite(unittest.TestCase):
    def test_link_scraped_title_and_snippet_are_escaped(self):
        with mock.patch.object(links, "fetch_title", return_value=('=IMPORTXML("http://x","//a")', "+1 讚")), \
             mock.patch.object(links, "_append_row", return_value=True) as append:
            self.assertTrue(links.save_link("=太后", "https://example.com/a"))
        row = append.call_args[0][0]
        self.assertEqual(row[2], "'=太后")
        self.assertEqual(row[3], "'=IMPORTXML(\"http://x\",\"//a\")")
        self.assertEqual(row[4], "https://example.com/a")
        self.assertEqual(row[5], "'+1 讚")

    def test_link_normal_text_unchanged(self):
        with mock.patch.object(links, "_append_row", return_value=True) as append:
            links.save_link("太后", "https://example.com/a", title="好文章", snippet="摘要")
        row = append.call_args[0][0]
        self.assertEqual(row[2:], ["太后", "好文章", "https://example.com/a", "摘要"])

    def test_note_user_text_is_escaped(self):
        with mock.patch.object(notebook, "_append_row", return_value=True) as append:
            self.assertTrue(notebook.add_note("@毛毛", "0912345678", "=SUM(A1:A9)", "-tag"))
        row = append.call_args[0][0]
        self.assertEqual(row[2:], ["'@毛毛", "'0912345678", "'=SUM(A1:A9)", "'-tag"])

    def test_note_command_keeps_leading_zero(self):
        reply = mock.Mock()
        with mock.patch.object(notebook, "_append_row", return_value=True) as append:
            notebook.handle_notebook_command("tok", "記事 電話 0912345678", "太后", reply)
        row = append.call_args[0][0]
        self.assertEqual(row[3], "電話")
        self.assertEqual(row[4], "'0912345678")
        self.assertIn("已新增記事「電話」", reply.call_args[0][1])


# ── 4/5. media：圖片限流獨立計數、只提醒一次；語音背景執行緒失敗要回報 ──
class _SyncThread:
    """把背景執行緒改成 start() 時同步執行，測試才看得到結果。"""
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


def _event(user_id="U1", message_id="m1"):
    return types.SimpleNamespace(
        reply_token="tok",
        message=types.SimpleNamespace(id=message_id),
        source=types.SimpleNamespace(user_id=user_id, group_id="G1"),
    )


class _MediaTestBase(unittest.TestCase):
    def setUp(self):
        self.reply = mock.Mock()
        self.push = mock.Mock()
        self.api = types.ModuleType("api_helpers")
        self.api.check_nsfw = mock.Mock(return_value=False)
        self.api.shazam_identify = mock.Mock(return_value="🎵 歌名")
        self.api.remove_background = mock.Mock(return_value=None)
        fake_line_push = types.ModuleType("line_push")
        fake_line_push.reply_text = self.reply
        fake_commands = types.ModuleType("commands")
        fake_commands._push_messages = self.push
        patches = [
            mock.patch.dict(sys.modules, {
                "api_helpers": self.api, "line_push": fake_line_push, "commands": fake_commands}),
            mock.patch.object(media, "_download_content", return_value=b"bytes"),
            mock.patch.object(media, "send_telegram_alert"),
            mock.patch.object(media.threading, "Thread", _SyncThread),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self._n = getattr(_MediaTestBase, "_n", 0) + 1
        _MediaTestBase._n = self._n
        self.uid = f"U-media-{os.getpid()}-{self._n}-{id(self)}"


class TestImageRateLimit(_MediaTestBase):
    def test_text_messages_do_not_use_up_image_quota(self):
        for _ in range(10):
            self.assertTrue(state.rate_limit_check(self.uid, max_requests=30, window_seconds=60))
        media.handle_image(_event(self.uid), None)
        self.reply.assert_not_called()          # 沒被判定「發太快」
        self.api.check_nsfw.assert_called_once()

    def test_images_do_not_use_up_text_quota(self):
        for i in range(12):
            media.handle_image(_event(self.uid, f"m{i}"), None)
        # 文字限流的計數沒被圖片吃掉：還能連發 30 則
        for _ in range(30):
            self.assertTrue(state.rate_limit_check(self.uid, max_requests=30, window_seconds=60))

    def test_album_warns_at_most_once(self):
        for i in range(20):
            media.handle_image(_event(self.uid, f"m{i}"), None)
        warnings = [c for c in self.reply.call_args_list if "圖片發太快" in c[0][1]]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(self.api.check_nsfw.call_count, 10)


class TestAudioThreadFailure(_MediaTestBase):
    def test_success_pushes_result(self):
        ev = _event(self.uid)
        media.handle_audio(ev, None)
        self.push.assert_called_once_with([{"type": "text", "text": "🎵 歌名"}], source=ev.source)

    def test_failure_pushes_one_short_error(self):
        self.api.shazam_identify.side_effect = RuntimeError("boom https://api.example.com/?key=SECRET")
        media.handle_audio(_event(self.uid), None)   # 不能往外丟
        self.push.assert_called_once()
        msgs = self.push.call_args[0][0]
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["type"], "text")
        self.assertNotIn("SECRET", msgs[0]["text"])
        self.assertNotIn("boom", msgs[0]["text"])
        self.assertLess(len(msgs[0]["text"]), 40)

    def test_failure_of_error_push_does_not_raise(self):
        self.api.shazam_identify.side_effect = RuntimeError("boom")
        self.push.side_effect = RuntimeError("push down")
        media.handle_audio(_event(self.uid), None)


# ── 6. todos ────────────────────────────────────────────────
class TestReminderMultiLine(unittest.TestCase):
    def test_multiline_content_is_kept(self):
        cases = {
            "提醒我 明天 買牛奶\n還有雞蛋": (None, "明天", "買牛奶\n還有雞蛋"),
            "提醒我 12/5 交報告\n記得附件": (None, "12/5", "交報告\n記得附件"),
            "提醒 太后 明天 回診\n帶健保卡": ("太后", "明天", "回診\n帶健保卡"),
            "提醒 太后 12/5 回診\n帶健保卡": ("太后", "12/5", "回診\n帶健保卡"),
            "提醒我 晚上九點 吃藥\n飯後": (None, "今天", "晚上九點 吃藥\n飯後"),
            "提醒 太后 晚上九點 吃藥\n飯後": ("太后", "今天", "晚上九點 吃藥\n飯後"),
        }
        for text, expected in cases.items():
            self.assertEqual(todos._extract_reminder(text), expected, text)

    def test_single_line_unchanged(self):
        self.assertEqual(todos._extract_reminder("提醒我明天交報告"), (None, "明天", "交報告"))
        self.assertEqual(todos._extract_reminder("提醒太后明天交報告"), ("太后", "明天", "交報告"))

    def test_add_todo_passes_all_lines(self):
        with mock.patch.object(todos, "add_todo", return_value=True) as add:
            out = todos.handle_add_todo("太后", "提醒我 明天 買牛奶\n還有雞蛋")
        self.assertEqual(add.call_args[0][2], "買牛奶\n還有雞蛋")
        self.assertIn("還有雞蛋", out)


class TestCompleteTodoForNonNickname(unittest.TestCase):
    """「提醒 爸爸 明天 交報告」：爸爸不是任何人的暱稱，以前沒有人能完成這筆待辦。"""

    TODOS = [
        {"row": 2, "date": "2026-12-01", "member": "爸爸", "content": "交報告",
         "status": "待辦", "created_by": "太后"},
        {"row": 3, "date": "2026-12-01", "member": "毛毛", "content": "倒垃圾",
         "status": "待辦", "created_by": "毛毛"},
    ]

    def _run(self, member, text):
        def fake_get_todos(member=None, status="待辦"):
            return [dict(t) for t in self.TODOS if not member or t["member"] == member]

        def fake_complete(m, content):
            return next((dict(t) for t in fake_get_todos(m)
                         if content in t["content"] or t["content"] in content), None)

        with mock.patch.object(todos, "get_todos", side_effect=fake_get_todos), \
             mock.patch.object(todos, "complete_todo_by_content", side_effect=fake_complete) as comp:
            return todos.handle_complete_todo(member, text), comp

    def test_creator_can_complete_todo_assigned_to_non_nickname(self):
        out, comp = self._run("太后", "完成待辦 交報告")
        self.assertIn("完成", out)
        self.assertIn("交報告", out)
        self.assertEqual(comp.call_args[0], ("爸爸", "交報告"))

    def test_own_todo_still_completed_directly(self):
        out, comp = self._run("毛毛", "完成待辦 倒垃圾")
        self.assertIn("✅", out)
        comp.assert_called_once_with("毛毛", "倒垃圾")

    def test_other_members_todo_is_not_completed(self):
        out, comp = self._run("二毛", "完成待辦 倒垃圾")
        self.assertIn("找不到", out)
        out, comp = self._run("二毛", "完成待辦 交報告")
        self.assertIn("找不到", out)


if __name__ == "__main__":
    unittest.main()

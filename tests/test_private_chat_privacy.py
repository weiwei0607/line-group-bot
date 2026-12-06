"""1:1 私訊的內容不能流進家庭群組：
- 不寫進群組共用的聊天記錄／對話記憶，也不算「群組有人說話」（沉默偵測）
- 私訊新增的提醒照存，但回覆要多一行說明提醒會在家庭群組公布、怎麼移除；群組裡的回覆一字不變
- 推播 log 不印 user id 的前段
全部 mock，id 一律是假的。
"""
import logging
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_private_chat.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

from linebot.v3.webhooks import GroupSource, UserSource  # noqa: E402

import commands  # noqa: E402
from handlers import todos  # noqa: E402
from shared import line_push  # noqa: E402
from test_commands_routing import GROUP, RoutingBase  # noqa: E402

USER = "U" + "0123456789abcdef" * 2
TW = todos.TW_TZ


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


class _Base(RoutingBase):
    def setUp(self):
        super().setUp()
        self.h["_log_and_compact"] = mock.Mock()
        for p in (
            mock.patch.dict(os.environ, {"ALLOWED_USER_IDS": USER}),
            mock.patch.object(commands, "threading", types.SimpleNamespace(Thread=_SyncThread)),
            mock.patch.object(commands, "_log_and_compact", self.h["_log_and_compact"]),
            mock.patch.object(commands, "_should_log", return_value=True),
        ):
            p.start()

    def send(self, text, source):
        self.sent.clear()
        msg = mock.Mock(text=text, quoted_message_id=None)
        commands.handle_message(mock.Mock(message=msg, reply_token="RT", source=source))
        return list(self.sent)


# ── 1. 聊天記錄／對話記憶／最後活動時間 ─────────────────────
class ChatLogTests(_Base):
    TEXT = "我最近心情很差，不想讓大家知道"

    def test_private_message_not_written_to_group_stores(self):
        self.send(self.TEXT, UserSource(userId=USER))
        self.h["_remember"].assert_not_called()
        self.h["_log_and_compact"].assert_not_called()
        self.h["update_last_activity"].assert_not_called()

    def test_group_message_still_written(self):
        self.send(self.TEXT, GroupSource(groupId=GROUP, userId=USER))
        self.h["_remember"].assert_called_once_with("毛毛", self.TEXT)
        self.h["_log_and_compact"].assert_called_once_with("毛毛", self.TEXT)
        self.h["update_last_activity"].assert_called_once()


# ── 2. 私訊新增提醒 ─────────────────────────────────────
class PrivateReminderTests(_Base):
    TEXT = "提醒我 明天 去看婦產科回診"
    EXTRA = "⚠️ 提醒會發在家庭群組，大家都看得到；不想公開請傳「完成待辦 去看婦產科回診」移除"

    def setUp(self):
        super().setUp()
        self.add_todo = mock.Mock(return_value=True)
        mock.patch.object(commands, "handle_add_todo", todos.handle_add_todo).start()
        mock.patch.object(todos, "add_todo", self.add_todo).start()
        tomorrow = (datetime.now(TW) + timedelta(days=1)).strftime("%m/%d")
        self.group_reply = f"✅ 已幫 毛毛 記下！\n📅 {tomorrow}：去看婦產科回診\n前一天晚上和當天都會提醒 🔔"

    def test_group_reply_unchanged(self):
        self.assertEqual(self.send(self.TEXT, GroupSource(groupId=GROUP, userId=USER)), [self.group_reply])
        self.add_todo.assert_called_once()

    def test_private_reply_has_extra_line_and_is_saved(self):
        out = self.send(self.TEXT, UserSource(userId=USER))
        self.assertEqual(out, [self.group_reply + "\n" + self.EXTRA])
        self.add_todo.assert_called_once()
        self.assertEqual(self.add_todo.call_args[0][2], "去看婦產科回診")

    def test_private_multiline_reminder_uses_first_line_in_hint(self):
        out = self.send("提醒我 明天 回診\n帶健保卡", UserSource(userId=USER))
        self.assertTrue(out[0].endswith("「完成待辦 回診」移除"), out[0])

    def test_private_failed_reminder_has_no_extra_line(self):
        self.add_todo.return_value = False
        self.assertEqual(self.send(self.TEXT, UserSource(userId=USER)), ["記錄失敗，等一下再試 😢"])

    def test_hint_command_really_completes_the_todo(self):
        # 說明裡的指令要真的能把這筆移除：走 handle_complete_todo 的比對
        row = {"row": 2, "date": "2026-12-10", "member": "毛毛", "content": "去看婦產科回診",
               "status": "待辦", "created_by": "毛毛"}
        with mock.patch.object(todos, "complete_todo_by_content",
                               side_effect=lambda m, c: row if m == "毛毛" and c in row["content"] else None):
            self.assertEqual(todos.handle_complete_todo("毛毛", "完成待辦 去看婦產科回診"),
                             "✅ 完成！「去看婦產科回診」從待辦清單移除 🎉")


# ── 3. 推播 log 不印 user id ─────────────────────────────
class PushLogTests(unittest.TestCase):
    def _push(self, to, status):
        resp = mock.Mock(status_code=status)
        with mock.patch.object(line_push, "_retry_http", side_effect=lambda f: resp), \
             mock.patch.object(line_push, "_record_sent"), \
             mock.patch.object(line_push, "_telegram_alert") as alert, \
             self.assertLogs(line_push.logger, level=logging.INFO) as logs:
            line_push.push_messages(to, [{"type": "text", "text": "x"}])
        return "\n".join(logs.output) + "\n" + "\n".join(str(c) for c in alert.call_args_list)

    def test_user_id_prefix_not_logged(self):
        for status in (200, 429, 500):
            with self.subTest(status=status):
                out = self._push(USER, status)
                self.assertNotIn(USER[:8], out)
                self.assertIn(USER[-4:], out)

    def test_group_id_logged_as_before(self):
        gid = "C" + "0123456789abcdef" * 2
        for status in (200, 429):
            with self.subTest(status=status):
                self.assertIn(f"to={gid[:20]}...", self._push(gid, status))


if __name__ == "__main__":
    unittest.main()

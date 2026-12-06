"""延遲推播（先回「處理中」、背景做完再 push）要送回發問的聊天室：
1:1 私訊的結果送回本人，不能推進家庭群組；群組裡的請求照舊推到群組。
全部 mock，不打 LINE／Sheets／Gemini。id 一律是假的。
"""
import logging
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_push_origin.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

from linebot.v3.webhooks import GroupSource, UserSource  # noqa: E402

import commands  # noqa: E402
from handlers import media  # noqa: E402
from test_commands_routing import GROUP, RoutingBase  # noqa: E402

USER = "U" + "0" * 32
FAMILY = GROUP  # RoutingBase 把 LINE_GROUP_ID 設成這個


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


def _user_src():
    return UserSource(userId=USER)


def _group_src():
    return GroupSource(groupId=FAMILY, userId=USER)


class _PushRecorder(unittest.TestCase):
    """收集所有 line_push.push_messages 的 (to, messages)。"""

    def setUp(self):
        super().setUp()
        self.pushed = []
        patches = [
            mock.patch.dict(os.environ, {"LINE_GROUP_ID": FAMILY, "ALLOWED_USER_IDS": USER}),
            mock.patch("line_push.push_messages", side_effect=lambda to, msgs: self.pushed.append((to, msgs))),
            mock.patch("line_push.reply_text", return_value=True),
        ]
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)

    def targets(self):
        return [to for to, _ in self.pushed]


# ── 去背（handlers/media.py）────────────────────────────
class RemoveBgOriginTests(_PushRecorder):
    def _run(self, source, result="https://example.invalid/bg.png", exc=None):
        rb = mock.Mock(return_value=result, side_effect=exc)
        ev = types.SimpleNamespace(reply_token="RT", message=types.SimpleNamespace(id="m1"), source=source)
        with mock.patch.object(media, "_download_content", return_value=b"img"), \
             mock.patch("state.rate_limit_check", return_value=True), \
             mock.patch.object(media, "remove_bg_get", return_value=True), \
             mock.patch.object(media, "remove_bg_set"), \
             mock.patch.object(media.threading, "Thread", _SyncThread), \
             mock.patch("api_helpers.remove_background", rb):
            commands.handle_image(ev)

    def test_one_to_one_result_goes_to_user_not_group(self):
        self._run(_user_src())
        self.assertEqual(self.targets(), [USER])
        self.assertEqual([m["type"] for m in self.pushed[0][1]], ["text", "image"])

    def test_one_to_one_failure_goes_to_user_not_group(self):
        self._run(_user_src(), result=None)
        self.assertEqual(self.targets(), [USER])
        self.assertEqual(self.pushed[0][1][0]["text"], "去背失敗，請稍後再試 😢")

    def test_one_to_one_exception_goes_to_user_not_group(self):
        self._run(_user_src(), exc=RuntimeError("boom"))
        self.assertEqual(self.targets(), [USER])
        self.assertEqual(self.pushed[0][1][0]["text"], "去背失敗，請稍後再試 😢")

    def test_family_group_result_still_goes_to_group(self):
        self._run(_group_src())
        self.assertEqual(self.targets(), [FAMILY])
        self.assertEqual([m["type"] for m in self.pushed[0][1]], ["text", "image"])

    def test_family_group_failure_still_goes_to_group(self):
        self._run(_group_src(), result=None)
        self.assertEqual(self.targets(), [FAMILY])
        self.assertEqual(self.pushed[0][1][0]["text"], "去背失敗，請稍後再試 😢")


# ── Shazam（handlers/media.py handle_audio）──────────────
class ShazamOriginTests(_PushRecorder):
    def _run(self, source):
        ev = types.SimpleNamespace(reply_token="RT", message=types.SimpleNamespace(id="m2"), source=source)
        with mock.patch.object(media, "_download_content", return_value=b"aud"), \
             mock.patch.object(media.threading, "Thread", _SyncThread), \
             mock.patch("api_helpers.shazam_identify", return_value="🎵 某首歌"):
            media.handle_audio(ev, None)

    def test_one_to_one_result_goes_to_user(self):
        self._run(_user_src())
        self.assertEqual(self.targets(), [USER])

    def test_family_group_result_goes_to_group(self):
        self._run(_group_src())
        self.assertEqual(self.targets(), [FAMILY])

    def test_unknown_origin_pushes_nothing(self):
        # 判斷不出來源（沒有 userId 的 1:1）：寧可不送，也不能推進群組；log 不帶內容
        # 直接呼叫 media，繞過 _source_allowed（去背流程以 user_id 記錄，沒有 user_id 走不到）
        with self.assertLogs(level=logging.WARNING) as logs:
            self._run(UserSource())
        self.assertEqual(self.pushed, [])
        self.assertNotIn("某首歌", "\n".join(logs.output))


# ── commands.py 的 _async_push 呼叫點 ─────────────────────
class AsyncPushOriginTests(RoutingBase):
    """1:1 私訊觸發的「處理中→推播」要送回本人；群組裡的照舊交給原本的 _async_push。"""

    def setUp(self):
        super().setUp()
        self.pushed = []
        for p in (
            mock.patch.dict(os.environ, {"ALLOWED_USER_IDS": USER}),
            mock.patch.object(commands, "threading", types.SimpleNamespace(Thread=_SyncThread)),
            mock.patch("line_push.push_messages", side_effect=lambda to, msgs: self.pushed.append((to, msgs))),
            mock.patch.object(commands, "fetch_youtube", return_value="<影片>"),
            mock.patch.object(commands, "rewrite_text", return_value="<改寫>"),
            mock.patch.object(commands, "match_zodiac", return_value="<配對>"),
            mock.patch.object(commands, "call_gemini", return_value="<gemini>"),
            mock.patch.object(commands, "get_week_chat_logs", return_value=[("毛毛", "嗨")]),
        ):
            p.start()

    def _send(self, text, source):
        msg = mock.Mock(text=text, quoted_message_id=None)
        commands.handle_message(mock.Mock(message=msg, reply_token="RT", source=source))

    def _assert_private(self, text, expected):
        self._send(text, _user_src())
        self.h["_async_push"].assert_not_called()
        self.assertEqual([to for to, _ in self.pushed], [USER])
        self.assertEqual(self.pushed[0][1], [{"type": "text", "text": expected}])

    def _assert_group_unchanged(self, text):
        self._send(text, _group_src())
        self.h["_async_push"].assert_called_once()
        self.assertEqual(self.h["_async_push"].call_args[0][0], "RT")
        self.assertEqual(self.pushed, [])

    def test_week_summary_private(self):
        self._assert_private("本週總結", "<gemini>")

    def test_youtube_private(self):
        self._assert_private("找影片 貓", "<影片>")

    def test_rewrite_private(self):
        self._assert_private("改寫 我的私人草稿", "<改寫>")

    def test_zodiac_match_private(self):
        self._assert_private("配對星座 牡羊 金牛", "<配對>")

    def test_random_challenge_private(self):
        self._assert_private("隨機挑戰", "<gemini>")

    def test_group_requests_still_use_group_async_push(self):
        for text in ("本週總結", "找影片 貓", "改寫 草稿", "配對星座 牡羊 金牛", "隨機挑戰"):
            with self.subTest(text=text):
                self.h["_async_push"].reset_mock()
                self.pushed.clear()
                self._assert_group_unchanged(text)


if __name__ == "__main__":
    unittest.main()

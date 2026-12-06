"""!測試早安：私訊不推進家庭群組；群組內 60 秒冷卻，狀態庫壞掉時照常執行。全部 mock。"""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

from linebot.v3.webhooks import GroupSource, UserSource  # noqa: E402

import commands  # noqa: E402
from test_commands_routing import GROUP, RoutingBase  # noqa: E402

USER = "U" + "0" * 32


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


class TestGreetingCommand(RoutingBase):
    def setUp(self):
        super().setUp()
        self.store = {}
        self.greet = mock.Mock()
        for p in (
            mock.patch.dict(os.environ, {"ALLOWED_USER_IDS": USER}),
            mock.patch.object(commands, "threading", types.SimpleNamespace(Thread=_SyncThread)),
            mock.patch.object(commands, "send_morning_greeting", self.greet),
            mock.patch("state.kv_get", side_effect=lambda k, d=None: self.store.get(k, d)),
            mock.patch("state.kv_set", side_effect=lambda k, v, ttl_seconds=None: self.store.__setitem__(k, v)),
        ):
            p.start()

    def _send(self, text, source):
        self.sent.clear()
        msg = mock.Mock(text=text, quoted_message_id=None)
        commands.handle_message(mock.Mock(message=msg, reply_token="RT", source=source))
        return list(self.sent)

    def _group(self):
        return GroupSource(groupId=GROUP, userId=USER)

    def test_group_first_call_sends(self):
        self.assertEqual(self._send("!測試早安", self._group()), ["⏳ 生成早安訊息中..."])
        self.greet.assert_called_once()

    def test_group_second_call_within_window_is_blocked(self):
        self._send("!測試早安", self._group())
        out = self._send("!測試早安", self._group())
        self.assertEqual(out, ["剛剛才測試過，請等 1 分鐘再試 ⏳"])
        self.greet.assert_called_once()

    def test_group_call_after_cooldown_expired_sends_again(self):
        self._send("!測試早安", self._group())
        self.store.clear()  # TTL 到期等同 key 消失
        self._send("!測試早安", self._group())
        self.assertEqual(self.greet.call_count, 2)

    def test_private_does_not_push_to_group(self):
        out = self._send("!測試早安", UserSource(userId=USER))
        self.greet.assert_not_called()
        self.assertEqual(len(out), 1)
        self.assertIn("家庭群組", out[0])

    def test_private_does_not_consume_group_cooldown(self):
        self._send("!測試早安", UserSource(userId=USER))
        self.assertEqual(self.store, {})
        self._send("!測試早安", self._group())
        self.greet.assert_called_once()

    def test_state_store_failure_fails_open(self):
        with mock.patch("state.kv_get", side_effect=RuntimeError("db down")):
            out = self._send("!測試早安", self._group())
        self.assertEqual(out, ["⏳ 生成早安訊息中..."])
        self.greet.assert_called_once()

    def test_other_command_unaffected(self):
        self.assertEqual(self._send("!groupid", self._group()), [f"Group ID: {GROUP}"])
        self.greet.assert_not_called()


if __name__ == "__main__":
    unittest.main()

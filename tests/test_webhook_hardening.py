"""line_webhook.py 的端點門禁、metrics、去重、逐事件分派、簽章測試。
全部用 mock，不打任何外部 API。
執行：cd line-group-bot && python3 -m pytest -q tests/test_webhook_hardening.py
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", "/tmp/_test_state.db")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import api_helpers  # noqa: E402
import line_webhook  # noqa: E402
import state  # noqa: E402

TEXT_KEY = "MessageEvent_TextMessageContent"


def _event(text="hi", event_id=None, redelivery=False):
    return {
        "type": "message",
        "message": {"type": "text", "id": uuid.uuid4().hex, "text": text, "quoteToken": "q"},
        "timestamp": 1700000000000,
        "source": {"type": "group", "groupId": "Gtest", "userId": "Utest"},
        "replyToken": "r" * 32,
        "mode": "active",
        "webhookEventId": event_id or uuid.uuid4().hex,
        "deliveryContext": {"isRedelivery": redelivery},
    }


def _body(*events):
    return json.dumps({"destination": "Ubot", "events": list(events)})


def _sign(body):
    secret = os.environ["LINE_CHANNEL_SECRET"]
    return base64.b64encode(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()).decode()


class _SyncThread:
    """讓 callback 的背景處理在測試裡同步跑完。"""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


class _Base(unittest.TestCase):
    def setUp(self):
        self.c = line_webhook.app.test_client()
        self.alert = mock.patch.object(line_webhook, "send_telegram_alert").start()
        self.addCleanup(mock.patch.stopall)

    def post(self, body, signature=None):
        sig = _sign(body) if signature is None else signature
        return self.c.post("/callback", data=body.encode(), headers={"X-Line-Signature": sig})


class TestTtsEndpointTests(_Base):
    def test_test_tts_requires_debug_key(self):
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": ""}), \
                mock.patch.object(api_helpers, "text_to_speech") as tts:
            self.assertEqual(self.c.get("/test-tts").status_code, 404)
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1"}), \
                mock.patch.object(api_helpers, "text_to_speech") as tts2:
            self.assertEqual(self.c.get("/test-tts").status_code, 404)
            self.assertEqual(self.c.get("/test-tts?key=wrong").status_code, 404)
        tts.assert_not_called()
        tts2.assert_not_called()

    def test_test_tts_with_key_works(self):
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1"}), \
                mock.patch.object(api_helpers, "text_to_speech", return_value=(b"x", "audio/mpeg")), \
                mock.patch.object(api_helpers, "save_tts_audio", return_value="tts_1.mp3"):
            r = self.c.get("/test-tts?key=k1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["filename"], "tts_1.mp3")

    def test_test_tts_error_has_no_traceback(self):
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1"}), \
                mock.patch.object(api_helpers, "text_to_speech", side_effect=RuntimeError("boom /secret/path")):
            r = self.c.get("/test-tts?key=k1")
        self.assertEqual(r.status_code, 500)
        text = r.get_data(as_text=True)
        self.assertNotIn("traceback", text.lower())
        self.assertNotIn("line_webhook.py", text)
        self.assertNotIn("/secret/path", text)


class MetricsTests(_Base):
    def setUp(self):
        super().setUp()
        line_webhook._METRICS._data.clear()

    def test_metrics_requires_debug_key(self):
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": ""}):
            self.assertEqual(self.c.get("/metrics").status_code, 404)
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1"}):
            self.assertEqual(self.c.get("/metrics").status_code, 404)
            self.assertEqual(self.c.get("/metrics?key=nope").status_code, 404)
            # 非 ASCII 的 key 也只能是 404，不能變 500
            self.assertEqual(self.c.get("/metrics?key=%E9%8C%AF").status_code, 404)
            self.assertEqual(self.c.get("/metrics?key=k1").status_code, 200)

    def test_metrics_keyed_by_route_rule_not_raw_path(self):
        with mock.patch.object(api_helpers, "get_tts_audio", return_value=None):
            self.assertEqual(self.c.get("/tts/tts_1795409755524.mp3").status_code, 404)
        self.c.get("/ping")
        for i in range(30):
            self.c.get(f"/scan-{i}/wp-login.php")
        self.c.open("/ping", method="DELETE")  # 路徑對、方法不對，也算沒對到路由
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1"}):
            keys = set(self.c.get("/metrics?key=k1").get_json()["metrics"])
        self.assertIn("GET /tts/<filename>", keys)
        self.assertIn("GET /ping", keys)
        self.assertIn("unmatched", keys)
        self.assertFalse([k for k in keys if "1795409755524" in k or "scan-" in k], keys)
        self.assertLessEqual(len(keys), 4)


class DedupTests(_Base):
    def setUp(self):
        super().setUp()
        mock.patch.object(line_webhook.threading, "Thread", _SyncThread).start()
        self.seen = []
        mock.patch.dict(line_webhook.handler._handlers,
                        {TEXT_KEY: lambda ev: self.seen.append(ev.message.text)}).start()

    def test_redelivery_of_same_event_is_processed_once(self):
        eid = uuid.uuid4().hex
        first = _body(_event("打卡 跑步", eid, redelivery=False))
        again = _body(_event("打卡 跑步", eid, redelivery=True))
        self.assertNotEqual(first, again)
        self.assertEqual(self.post(first).status_code, 200)
        self.assertEqual(self.post(again).status_code, 200)
        self.assertEqual(self.seen, ["打卡 跑步"])

    def test_only_unseen_events_in_a_batch_are_processed(self):
        old = _event("舊的")
        self.post(_body(old))
        self.post(_body(dict(old, deliveryContext={"isRedelivery": True}), _event("新的")))
        self.assertEqual(self.seen, ["舊的", "新的"])

    def test_distinct_events_with_same_text_are_both_processed(self):
        self.post(_body(_event("早安")))
        self.post(_body(_event("早安")))
        self.assertEqual(self.seen, ["早安", "早安"])

    def test_dedup_ttl_is_hours_not_seconds(self):
        with mock.patch.object(state, "kv_get", return_value=None), \
                mock.patch.object(state, "kv_set") as kv_set:
            self.post(_body(_event("x")))
        self.assertEqual(kv_set.call_count, 1)
        self.assertGreaterEqual(kv_set.call_args.kwargs["ttl_seconds"], 3600)
        self.assertLessEqual(kv_set.call_args.kwargs["ttl_seconds"], 24 * 3600)

    def test_empty_events_verify_request_returns_200(self):
        self.assertEqual(self.post(_body()).status_code, 200)
        self.assertEqual(self.seen, [])
        self.alert.assert_not_called()


class DedupAtomicTests(_Base):
    def test_claim_is_atomic_across_threads(self):
        store = {}

        def slow_get(key, default=None):
            v = store.get(key, default)
            time.sleep(0.02)  # 把 get 與 set 之間的空窗拉大
            return v

        def fake_set(key, value, ttl_seconds=None):
            store[key] = value

        results = []
        start = threading.Barrier(8, timeout=10)

        def worker():
            start.wait()
            results.append(line_webhook._claim_event("webhook_event:race"))

        with mock.patch.object(state, "kv_get", slow_get), mock.patch.object(state, "kv_set", fake_set):
            ts = [threading.Thread(target=worker, daemon=True) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        self.assertEqual(sorted(results), [False] * 7 + [True])


class PerEventDispatchTests(_Base):
    def test_one_failing_event_does_not_drop_the_rest(self):
        seen = []

        def fake(ev):
            if ev.message.text == "壞掉":
                raise RuntimeError("boom")
            seen.append(ev.message.text)

        body = _body(_event("壞掉"), _event("打卡 跑步"), _event("打卡 讀書"))
        with mock.patch.dict(line_webhook.handler._handlers, {TEXT_KEY: fake}):
            line_webhook._dispatch_callback(body, _sign(body))
        self.assertEqual(seen, ["打卡 跑步", "打卡 讀書"])
        self.assertEqual(self.alert.call_count, 1)
        self.assertIn("RuntimeError", self.alert.call_args.args[0])

    def test_unhandled_event_type_is_skipped_quietly(self):
        seen = []
        follow = {"type": "follow", "timestamp": 1700000000000, "mode": "active",
                  "source": {"type": "user", "userId": "U1"}, "replyToken": "r" * 32,
                  "webhookEventId": uuid.uuid4().hex, "deliveryContext": {"isRedelivery": False},
                  "follow": {"isUnblocked": False}}
        body = _body(follow, _event("後面這則"))
        with mock.patch.dict(line_webhook.handler._handlers, {TEXT_KEY: lambda ev: seen.append(ev.message.text)}):
            line_webhook._dispatch_callback(body, _sign(body))
        self.assertEqual(seen, ["後面這則"])
        self.alert.assert_not_called()

    def test_registered_handlers_are_the_ones_dispatched(self):
        import commands
        h = line_webhook.handler._handlers
        self.assertIs(h[TEXT_KEY], commands.handle_message)
        self.assertIs(h["MessageEvent_AudioMessageContent"], commands.handle_audio)
        self.assertIs(h["MessageEvent_ImageMessageContent"], commands.handle_image)
        self.assertIs(h["MemberJoinedEvent"], commands.handle_join)


class SignatureTests(_Base):
    def setUp(self):
        super().setUp()
        self.dispatch = mock.patch.object(line_webhook, "_dispatch_callback").start()

    def test_non_ascii_signature_is_400_not_500(self):
        body = _body(_event("x"))
        r = self.c.post("/callback", data=body.encode(), headers={"X-Line-Signature": "é\xff簽章".encode("utf-8").decode("latin-1")})
        self.assertEqual(r.status_code, 400)
        self.dispatch.assert_not_called()

    def test_wrong_or_missing_signature_is_400(self):
        body = _body(_event("x"))
        self.assertEqual(self.post(body, signature="AAAA").status_code, 400)
        self.assertEqual(self.c.post("/callback", data=body.encode()).status_code, 400)
        self.dispatch.assert_not_called()

    def test_valid_signature_is_200(self):
        self.assertEqual(self.post(_body(_event("x"))).status_code, 200)

    def test_secret_compare_helper(self):
        eq = line_webhook._secret_eq
        self.assertTrue(eq("abc", "abc"))
        self.assertFalse(eq("abc", "abd"))
        self.assertFalse(eq("錯", "abc"))
        self.assertFalse(eq("", ""))

    def test_daily_push_token_check(self):
        import weather
        with mock.patch.dict(os.environ, {"CRON_SECRET": "s3"}), \
                mock.patch.object(weather, "run_morning_greeting", return_value="sent") as greet:
            self.assertEqual(self.c.post("/daily_push").status_code, 403)
            self.assertEqual(self.c.post("/daily_push", headers={"Authorization": "Bearer nope"}).status_code, 403)
            greet.assert_not_called()
            self.assertEqual(self.c.post("/daily_push", headers={"Authorization": "Bearer s3"}).status_code, 200)
            greet.assert_called_once()
        with mock.patch.dict(os.environ, {"CRON_SECRET": ""}):
            self.assertEqual(self.c.post("/daily_push", headers={"Authorization": "Bearer "}).status_code, 403)


class CommentTests(unittest.TestCase):
    def test_no_comment_claims_github_actions_calls_daily_push(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "scripts", "line_webhook.py"), encoding="utf-8").read()
        self.assertNotIn("/daily-push", src)
        self.assertNotIn("由 GitHub Actions 每天 07:50 呼叫", src)


if __name__ == "__main__":
    unittest.main()

"""/cron/tick、webhook／ping 觸發排程 tick、行程內排程改成單一 interval job 的測試。
scheduler_core 一律用假模組替換（放進 sys.modules），不跑任何真的工作。
執行：cd line-group-bot && python3 -m pytest -q tests/test_webhook_tick.py
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import sys
import types
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import line_webhook  # noqa: E402

SECRET = "tick-s3cret-VALUE-9f2c"


def _event():
    return {
        "type": "message",
        "message": {"type": "text", "id": uuid.uuid4().hex, "text": "hi", "quoteToken": "q"},
        "timestamp": 1700000000000,
        "source": {"type": "group", "groupId": "Gtest", "userId": "Utest"},
        "replyToken": "r" * 32,
        "mode": "active",
        "webhookEventId": uuid.uuid4().hex,
        "deliveryContext": {"isRedelivery": False},
    }


def _sign(body):
    secret = os.environ["LINE_CHANNEL_SECRET"]
    return base64.b64encode(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()).decode()


class _NoThread:
    """不真的開背景執行緒（分派內容不是這裡要測的）。"""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        pass

    def start(self):
        pass


class _Base(unittest.TestCase):
    def setUp(self):
        self.fake = types.ModuleType("scheduler_core")
        self.fake.run_due = mock.Mock(return_value={"goal_reminder": "ran", "silence_check": "failed"})
        self.fake.maybe_tick_async = mock.Mock(return_value=None)
        p = mock.patch.dict(sys.modules, {"scheduler_core": self.fake})
        p.start()
        self.addCleanup(p.stop)
        self.c = line_webhook.app.test_client()


class TestCronTickAuth(_Base):
    def test_no_secret_configured_is_404(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": ""}):
            self.assertEqual(self.c.get("/cron/tick").status_code, 404)
            self.assertEqual(self.c.get("/cron/tick?key=").status_code, 404)
            self.assertEqual(self.c.post("/cron/tick", headers={"Authorization": "Bearer "}).status_code, 404)
        self.fake.run_due.assert_not_called()

    def test_wrong_secret_is_404(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": SECRET}):
            self.assertEqual(self.c.get("/cron/tick").status_code, 404)
            self.assertEqual(self.c.get("/cron/tick?key=nope").status_code, 404)
            self.assertEqual(self.c.post("/cron/tick", headers={"Authorization": "Bearer nope"}).status_code, 404)
            # 沒有 "Bearer " 前綴的裸密鑰不收
            self.assertEqual(self.c.get("/cron/tick", headers={"Authorization": SECRET}).status_code, 404)
            # 非 ASCII 不能讓比對丟例外變 500
            self.assertEqual(self.c.get("/cron/tick?key=密鑰").status_code, 404)
        self.fake.run_due.assert_not_called()

    def test_right_secret_via_header(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": SECRET}):
            for method in (self.c.get, self.c.post):
                r = method("/cron/tick", headers={"Authorization": f"Bearer {SECRET}"})
                self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fake.run_due.call_count, 2)
        self.fake.run_due.assert_called_with(source="http")

    def test_right_secret_via_query(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": SECRET}):
            self.assertEqual(self.c.get(f"/cron/tick?key={SECRET}").status_code, 200)
            self.assertEqual(self.c.post(f"/cron/tick?key={SECRET}").status_code, 200)
        self.fake.run_due.assert_called_with(source="http")


class TestCronTickBody(_Base):
    def test_json_passthrough_200_even_with_failures(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": SECRET}):
            r = self.c.get(f"/cron/tick?key={SECRET}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"goal_reminder": "ran", "silence_check": "failed"})

    def test_run_due_exception_text_not_leaked(self):
        self.fake.run_due.side_effect = RuntimeError("token=abc123 leaked detail")
        with mock.patch.dict(os.environ, {"CRON_SECRET": SECRET}):
            r = self.c.get(f"/cron/tick?key={SECRET}")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn(b"abc123", r.data)
        self.assertNotIn(b"leaked", r.data)

    def test_missing_module_does_not_crash(self):
        with mock.patch.dict(sys.modules, {"scheduler_core": None}), \
                mock.patch.dict(os.environ, {"CRON_SECRET": SECRET}):
            r = self.c.get(f"/cron/tick?key={SECRET}")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn(b"scheduler_core", r.data)


class TestSecretNotLeaked(_Base):
    def test_secret_not_in_logs_or_metrics(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": SECRET, "DEBUG_ENDPOINT_KEY": "dbg"}):
            with self.assertLogs(level="DEBUG") as cm:
                self.c.get(f"/cron/tick?key={SECRET}")
                self.c.post(f"/cron/tick?key={SECRET}&x=1")
                self.c.get("/cron/tick?key=wrong-guess")
                logging.getLogger("t").info("marker")
            joined = "\n".join(cm.output)
            self.assertNotIn(SECRET, joined)
            self.assertNotIn("wrong-guess", joined)
            m = self.c.get("/metrics?key=dbg")
        self.assertEqual(m.status_code, 200)
        self.assertNotIn(SECRET, m.get_data(as_text=True))
        keys = m.get_json()["metrics"].keys()
        self.assertIn("GET /cron/tick", keys)
        self.assertIn("POST /cron/tick", keys)
        self.assertFalse([k for k in keys if "key=" in k or "?" in k])


class TestWebhookTick(_Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(line_webhook.threading, "Thread", _NoThread)
        p.start()
        self.addCleanup(p.stop)

    def _post(self, *events):
        body = json.dumps({"destination": "Ubot", "events": list(events)})
        return self.c.post("/callback", data=body.encode(), headers={"X-Line-Signature": _sign(body)})

    def test_called_once_per_request(self):
        r = self._post(_event(), _event())
        self.assertEqual(r.status_code, 200)
        self.fake.maybe_tick_async.assert_called_once_with("webhook")

    def test_still_200_when_tick_raises(self):
        self.fake.maybe_tick_async.side_effect = RuntimeError("secret-ish detail")
        with self.assertLogs(level="WARNING") as cm:
            r = self._post(_event())
        self.assertEqual(r.status_code, 200)
        joined = "\n".join(cm.output)
        self.assertIn("RuntimeError", joined)
        self.assertNotIn("secret-ish detail", joined)

    def test_still_200_when_module_missing(self):
        with mock.patch.dict(sys.modules, {"scheduler_core": None}):
            self.assertEqual(self._post(_event()).status_code, 200)

    def test_bad_signature_does_not_tick(self):
        body = json.dumps({"destination": "Ubot", "events": [_event()]})
        r = self.c.post("/callback", data=body.encode(), headers={"X-Line-Signature": "bad"})
        self.assertEqual(r.status_code, 400)
        self.fake.maybe_tick_async.assert_not_called()


class TestPingTick(_Base):
    def test_ping_ticks(self):
        r = self.c.get("/ping")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, b"ok")
        self.fake.maybe_tick_async.assert_called_once_with("ping")

    def test_ping_ok_when_tick_raises(self):
        self.fake.maybe_tick_async.side_effect = ValueError("x")
        self.assertEqual(self.c.get("/ping").status_code, 200)


class TestInprocessScheduler(_Base):
    def test_interval_job_replaces_silence_and_goal_crons(self):
        added = []

        class FakeSched:
            def __init__(self, *a, **k):
                pass

            def add_job(self, func, trigger=None, *a, **k):
                added.append((func, trigger, k))

            def start(self):
                pass

            def shutdown(self, wait=False):
                pass

        with mock.patch.dict(os.environ, {"ENABLE_INPROCESS_SCHEDULER": "1"}), \
                mock.patch.object(line_webhook, "_is_scheduler_primary", return_value=True), \
                mock.patch("apscheduler.schedulers.background.BackgroundScheduler", FakeSched), \
                mock.patch("atexit.register"):
            line_webhook._start_scheduler()

        names = [f.__name__ for f, _, _ in added]
        self.assertNotIn("_silence_check", names)
        self.assertNotIn("_goal_reminder", names)
        for keep in ("_safe_morning", "_weekly_sunday_push", "_check_cycle_end"):
            self.assertIn(keep, names)
        ticks = [(f, t, k) for f, t, k in added if f.__name__ == "_tick_run_due"]
        self.assertEqual(len(ticks), 1)
        f, trigger, kw = ticks[0]
        self.assertEqual(trigger, "interval")
        self.assertEqual(kw.get("minutes"), 5)
        f()
        self.fake.run_due.assert_called_once_with(source="apscheduler")
        # run_due 炸掉也不能讓 APScheduler 的執行緒冒出例外
        self.fake.run_due.side_effect = RuntimeError("boom")
        f()

    def test_disabled_by_default(self):
        with mock.patch.dict(os.environ, {"ENABLE_INPROCESS_SCHEDULER": ""}), \
                mock.patch("apscheduler.schedulers.background.BackgroundScheduler") as bs:
            line_webhook._start_scheduler()
        bs.assert_not_called()


if __name__ == "__main__":
    unittest.main()

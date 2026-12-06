"""line_webhook.py 公開／除錯端點的洩漏與濫用面測試。全部 mock，不打外部服務。"""
import logging
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", "/tmp/_test_state.db")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import line_webhook  # noqa: E402


class _Cap(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class EndpointsHardening(unittest.TestCase):
    def setUp(self):
        self.c = line_webhook.app.test_client()

    def test_health_no_outbound_and_no_leak(self):
        env = {"RENDER_EXTERNAL_URL": "https://secret-internal.example.com"}
        with mock.patch.dict(os.environ, env), \
                mock.patch("requests.get", side_effect=AssertionError("outbound")) as rg:
            for p in ("/", "/health"):
                r = self.c.get(p)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.get_json(), {"status": "ok"})
                self.assertNotIn("secret-internal", r.get_data(as_text=True))
            rg.assert_not_called()

    def test_health_degraded_when_sqlite_cannot_open(self):
        import sqlite3
        import state
        with mock.patch.object(state.sqlite3, "connect",
                               side_effect=sqlite3.OperationalError("unable to open /var/secret/x.db")):
            for p in ("/", "/health"):
                r = self.c.get(p)
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.get_json(), {"status": "degraded"})
                self.assertNotIn("secret", r.get_data(as_text=True))

    def test_health_ok_with_real_db(self):
        r = self.c.get("/health")
        self.assertEqual((r.status_code, r.get_json()), (200, {"status": "ok"}))

    def test_health_failure_hides_exception_text(self):
        with mock.patch("state._conn", side_effect=RuntimeError("/var/secret/path.db")):
            r = self.c.get("/health")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.get_json(), {"status": "degraded"})
        self.assertNotIn("secret", r.get_data(as_text=True))

    def test_ping_unchanged(self):
        r = self.c.get("/ping")
        self.assertEqual((r.status_code, r.get_data(as_text=True)), (200, "ok"))

    def test_debug_errors_return_class_name_only(self):
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1", "RENDER_EXTERNAL_URL": "http://x",
                                          "LINE_GROUP_ID": "G1"}):
            with mock.patch("line_push.push_messages", side_effect=ValueError("tok-abc123")):
                r = self.c.get("/test-push-audio?key=k1")
            self.assertEqual(r.status_code, 500)
            self.assertEqual(r.get_json(), {"error": "ValueError"})
            self.assertNotIn("tok-abc123", r.get_data(as_text=True))
            fake = mock.Mock()
            fake.get_ffmpeg_exe.side_effect = OSError("/leak/path")
            with mock.patch.dict(sys.modules, {"imageio_ffmpeg": fake}):
                r = self.c.get("/test-ffmpeg?key=k1")
            self.assertEqual(r.status_code, 500)
            self.assertEqual(r.get_json(), {"error": "OSError"})

    def test_bearer_key_accepted_and_query_still_works(self):
        with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "k1"}):
            self.assertEqual(self.c.get("/metrics", headers={"Authorization": "Bearer k1"}).status_code, 200)
            self.assertEqual(self.c.get("/metrics?key=k1").status_code, 200)
            self.assertEqual(self.c.get("/metrics", headers={"Authorization": "Bearer bad"}).status_code, 404)
            self.assertEqual(self.c.get("/metrics", headers={"Authorization": "Basic k1"}).status_code, 404)
            self.assertEqual(self.c.get("/metrics").status_code, 404)
            # 跟 /cron/tick 一樣：header 或 query 任一對得上就放行
            self.assertEqual(self.c.get("/metrics?key=k1", headers={"Authorization": "Bearer bad"}).status_code, 200)
            self.assertEqual(self.c.get("/metrics?key=bad", headers={"Authorization": "Bearer bad"}).status_code, 404)

    def test_key_never_in_logs_or_metrics(self):
        cap = _Cap()
        logging.getLogger().addHandler(cap)
        try:
            with mock.patch.dict(os.environ, {"DEBUG_ENDPOINT_KEY": "sup3r-key-xyz"}):
                self.c.get("/metrics?key=sup3r-key-xyz")
                self.c.get("/metrics", headers={"Authorization": "Bearer sup3r-key-xyz"})
                body = self.c.get("/metrics?key=sup3r-key-xyz").get_data(as_text=True)
        finally:
            logging.getLogger().removeHandler(cap)
        self.assertNotIn("sup3r-key-xyz", body)
        for rec in cap.records:
            self.assertNotIn("sup3r-key-xyz", rec.getMessage())

    def test_unknown_paths_no_state_no_warnings(self):
        cap = _Cap()
        logging.getLogger().addHandler(cap)
        try:
            before = set(line_webhook._METRICS.snapshot())
            for i in range(5):
                self.assertEqual(self.c.get(f"/wp-admin-scan-{i}.php").status_code, 404)
            after = set(line_webhook._METRICS.snapshot())
        finally:
            logging.getLogger().removeHandler(cap)
        self.assertLessEqual(after - before, {"unmatched"})
        self.assertFalse([k for k in after if "scan-" in k])
        self.assertFalse([r for r in cap.records
                          if r.levelno >= logging.WARNING and "scan-" in r.getMessage()])


if __name__ == "__main__":
    unittest.main()

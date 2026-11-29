"""utils / shared helper 稽核修復的測試。全部用 mock，不打任何外部 API。"""
import logging
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", "/tmp/_test_state.db")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import requests  # noqa: E402

import utils  # noqa: E402
from shared import alerts, line_push, retry  # noqa: E402

FAKE_KEY = "AIzaFAKE_KEY_FOR_TEST_0000"
FAKE_TG = "123456:FAKE_TG_TOKEN_FOR_TEST"


class FakeResp:
    def __init__(self, status=200, body=None, text=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body
        self.text = text if text is not None else str(body)

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def groq_ok(content="hi"):
    return FakeResp(200, {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def gemini_ok(text="hello"):
    return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})


def url_error(cls=requests.ConnectionError, secret=FAKE_KEY):
    """模擬 requests 真實的錯誤字串：會帶完整 URL（含 query）。"""
    return cls(f"HTTPSConnectionPool(host='x', port=443): Max retries exceeded with url: /v1/x?key={secret}")


# ─── 1. send_line_message 回傳值 ──────────────────────────

class SendLineMessageTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"LINE_CHANNEL_ACCESS_TOKEN": "tok", "LINE_GROUP_ID": "Cgroup"})
        self.env.start()
        mock.patch.object(retry.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def test_success_returns_true(self):
        with mock.patch.object(utils.requests, "post", return_value=FakeResp(200, {})) as p:
            self.assertIs(utils.send_line_message("hi"), True)
        self.assertEqual(p.call_args.kwargs["json"]["to"], "Cgroup")

    def test_non_2xx_returns_false_and_logs_error(self):
        for status in (400, 401, 429):
            with mock.patch.object(utils.requests, "post",
                                   return_value=FakeResp(status, text="monthly limit")), \
                    self.assertLogs(level="ERROR") as cm:
                self.assertIs(utils.send_line_message("hi"), False)
            self.assertTrue(any(str(status) in l for l in cm.output), cm.output)

    def test_exception_returns_false_and_logs_error(self):
        with mock.patch.object(utils.requests, "post", side_effect=requests.ConnectionError("boom")), \
                self.assertLogs(level="ERROR") as cm:
            self.assertIs(utils.send_line_message("hi"), False)
        self.assertTrue(any("ConnectionError" in l for l in cm.output))

    def test_missing_token_or_group_returns_false(self):
        with mock.patch.dict(os.environ, {"LINE_GROUP_ID": ""}), \
                mock.patch.object(utils.requests, "post") as p, \
                self.assertLogs(level="ERROR"):
            self.assertIs(utils.send_line_message("hi"), False)
        p.assert_not_called()

    def test_push_to_group_passes_result_through(self):
        with mock.patch.object(utils.requests, "post", return_value=FakeResp(200, {})):
            self.assertIs(utils.push_to_group("hi"), True)
        with mock.patch.object(utils.requests, "post", return_value=FakeResp(400, text="x")), \
                self.assertLogs(level="ERROR"):
            self.assertIs(utils.push_to_group("hi"), False)


# ─── 2. Gemini 金鑰不進 URL、不進 log ─────────────────────

class GeminiKeyTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": FAKE_KEY})
        self.env.start()
        utils._alert_last.clear()
        self.alert = mock.patch.object(utils, "send_telegram_alert").start()
        mock.patch.object(utils._time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def test_key_in_header_not_url(self):
        with mock.patch.object(utils.requests, "post", return_value=gemini_ok()) as p:
            self.assertEqual(utils.call_gemini("x"), "hello")
        url = p.call_args.args[0] if p.call_args.args else p.call_args.kwargs["url"]
        self.assertNotIn(FAKE_KEY, url)
        self.assertNotIn("key=", url)
        self.assertEqual(p.call_args.kwargs["headers"]["x-goog-api-key"], FAKE_KEY)

    def _assert_clean(self, cm):
        blob = "\n".join(cm.output) + "\n" + "\n".join(str(c) for c in self.alert.call_args_list)
        self.assertNotIn(FAKE_KEY, blob)
        self.assertNotIn("Max retries exceeded", blob)

    def test_network_error_log_and_alert_have_no_exception_string(self):
        with mock.patch.object(utils.requests, "post", side_effect=url_error()), \
                self.assertLogs(level="WARNING") as cm:
            self.assertIsNone(utils.call_gemini("x"))
        self._assert_clean(cm)
        self.assertTrue(any("ConnectionError" in l for l in cm.output))
        self.alert.assert_called_once()

    def test_unexpected_error_log_has_no_exception_string(self):
        with mock.patch.object(utils.requests, "post", side_effect=url_error(RuntimeError)), \
                self.assertLogs(level="WARNING") as cm:
            self.assertIsNone(utils.call_gemini("x"))
        self._assert_clean(cm)

    def test_http_error_body_echoing_key_is_masked(self):
        with mock.patch.object(utils.requests, "post",
                               return_value=FakeResp(400, text=f"bad key {FAKE_KEY}")), \
                self.assertLogs(level="WARNING") as cm:
            self.assertIsNone(utils.call_gemini("x"))
        self._assert_clean(cm)
        self.assertTrue(any("HTTP 400" in l for l in cm.output))


class GroqLogSafetyTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_FAKE"})
        self.env.start()
        utils._alert_last.clear()
        self.alert = mock.patch.object(utils, "send_telegram_alert").start()
        self.addCleanup(mock.patch.stopall)

    def test_network_error_log_has_class_name_only(self):
        with mock.patch.object(utils.requests, "post", side_effect=url_error(requests.Timeout)), \
                self.assertLogs(level="WARNING") as cm:
            self.assertIsNone(utils.call_groq("x"))
        blob = "\n".join(cm.output) + str(self.alert.call_args_list)
        self.assertNotIn("Max retries exceeded", blob)
        self.assertIn("Timeout", blob)


class SharedHelperLogSafetyTests(unittest.TestCase):
    def setUp(self):
        mock.patch.object(retry.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def test_retry_http_logs_class_name_only(self):
        fn = mock.Mock(side_effect=[url_error(), FakeResp(200, {})], __name__="fn")
        with self.assertLogs(level="WARNING") as cm:
            resp = retry.retry_http()(fn)()
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(FAKE_KEY, "\n".join(cm.output))
        self.assertTrue(any("ConnectionError" in l for l in cm.output))

    def test_retry_logs_class_name_only(self):
        fn = mock.Mock(side_effect=[url_error(), "ok"], __name__="fn")
        with self.assertLogs(level="WARNING") as cm:
            self.assertEqual(retry.retry()(fn)(), "ok")
        self.assertNotIn(FAKE_KEY, "\n".join(cm.output))

    def test_retry_http_still_returns_non_2xx_response(self):
        # goal_tracker 靠這個行為：重試完仍非 2xx 時拿回 response 自己判斷
        fn = mock.Mock(return_value=FakeResp(503, text="x"), __name__="fn")
        with self.assertLogs(level="WARNING"):
            resp = retry.retry_http()(fn)()
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(fn.call_count, 3)
        fn = mock.Mock(return_value=FakeResp(400, text="x"), __name__="fn")
        self.assertEqual(retry.retry_http()(fn)().status_code, 400)
        self.assertEqual(fn.call_count, 1)

    def test_telegram_alert_failure_does_not_log_bot_token(self):
        err = requests.ConnectionError(f"Max retries exceeded with url: /bot{FAKE_TG}/sendMessage")
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": FAKE_TG, "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(alerts.requests, "post", side_effect=err), \
                self.assertLogs(level="WARNING") as cm:
            alerts.send_telegram_alert("x")
        self.assertNotIn(FAKE_TG, "\n".join(cm.output))
        self.assertTrue(any("ConnectionError" in l for l in cm.output))

    def test_line_push_failure_logs_class_name_only(self):
        with mock.patch.object(line_push.requests, "post", side_effect=url_error(RuntimeError)), \
                self.assertLogs(level="WARNING") as cm:
            line_push.push_text("Cgroup", "hi")
            self.assertFalse(line_push.reply_text("tok", "hi"))
        self.assertNotIn(FAKE_KEY, "\n".join(cm.output))


# ─── 3. Groq 慢的時候要留時間給 Gemini ────────────────────

class GroqBudgetTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_FAKE", "GEMINI_API_KEY": FAKE_KEY})
        self.env.start()
        utils._alert_last.clear()
        self.alert = mock.patch.object(utils, "send_telegram_alert").start()
        self.now = [1000.0]
        mock.patch.object(utils._time, "time", side_effect=lambda: self.now[0]).start()
        mock.patch.object(utils._time, "sleep", side_effect=lambda s: self._tick(s)).start()
        self.addCleanup(mock.patch.stopall)
        self.groq_calls = []
        self.gemini_calls = []

    def _tick(self, s):
        self.now[0] += s

    def _post(self, groq):
        """groq(timeout) -> response 或 raise；Gemini 一律成功。每次呼叫照行為推進假時鐘。"""
        def post(url, **kw):
            if "groq" in url:
                self.groq_calls.append(kw["timeout"])
                return groq(kw["timeout"])
            self.gemini_calls.append(kw["timeout"])
            return gemini_ok("G")
        return post

    def test_groq_timeout_still_reaches_gemini(self):
        def groq(timeout):
            self._tick(timeout)  # 卡到逾時
            raise requests.ReadTimeout("t")
        with mock.patch.object(utils.requests, "post", side_effect=self._post(groq)), \
                self.assertLogs(level="WARNING"):
            self.assertEqual(utils.call_ai("P"), "G")
        self.assertEqual(len(self.gemini_calls), 1)
        self.assertGreaterEqual(self.gemini_calls[0], 6)  # Gemini 拿到夠用的時間
        spent_on_groq = sum(self.groq_calls)
        self.assertLessEqual(spent_on_groq, utils.GROQ_BUDGET)
        self.alert.assert_called_once()  # 沒重試也要告警 Groq 逾時
        self.assertLessEqual(utils.GROQ_BUDGET + 6, utils.LLM_DEADLINE)

    def test_slow_5xx_then_timeout_stays_within_budget(self):
        seq = iter([5, None])
        def groq(timeout):
            step = next(seq)
            if step is not None:
                self._tick(step)
                return FakeResp(503, text="x")
            self._tick(timeout)
            raise requests.ReadTimeout("t")
        with mock.patch.object(utils.requests, "post", side_effect=self._post(groq)), \
                self.assertLogs(level="WARNING"):
            self.assertEqual(utils.call_ai("P"), "G")
        self.assertEqual(len(self.groq_calls), 2)
        self.assertLessEqual(self.now[0] - 1000.0, utils.GROQ_BUDGET + 0.01)

    def test_fast_failure_still_retried_once(self):
        def groq(timeout):
            self._tick(0.1)
            raise requests.ConnectionError("refused")
        with mock.patch.object(utils.requests, "post", side_effect=self._post(groq)), \
                self.assertLogs(level="WARNING"):
            self.assertEqual(utils.call_ai("P"), "G")
        self.assertEqual(len(self.groq_calls), 2)

    def test_direct_call_groq_without_budget_unchanged(self):
        def groq(timeout):
            self._tick(timeout)
            raise requests.ReadTimeout("t")
        with mock.patch.object(utils.requests, "post", side_effect=self._post(groq)), \
                self.assertLogs(level="WARNING"):
            self.assertIsNone(utils.call_groq("P"))
        self.assertEqual(self.groq_calls, [10, 10])


# ─── 4. reply 只對連線錯誤重試 ────────────────────────────

class ReplyRetryTests(unittest.TestCase):
    def setUp(self):
        line_push._alert_times.clear()
        self.tg = mock.patch.object(line_push, "_telegram_alert").start()
        mock.patch.object(line_push.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def test_read_timeout_not_retried_and_no_push_fallback_signal(self):
        with mock.patch.object(line_push.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), FakeResp(400, text="Invalid reply token")]) as p, \
                self.assertLogs(level="WARNING") as cm:
            ok = line_push.reply_text("tok", "hi")
        self.assertEqual(p.call_count, 1)  # token 只能用一次，不重送
        self.assertTrue(ok)  # 結果不明：不能讓呼叫端再 push 一次同樣的話
        self.assertTrue(any("timeout" in l.lower() for l in cm.output))

    def test_connection_error_is_retried(self):
        with mock.patch.object(line_push.requests, "post",
                               side_effect=[requests.ConnectionError("refused"), FakeResp(200, {})]) as p:
            self.assertTrue(line_push.reply_text("tok", "hi"))
        self.assertEqual(p.call_count, 2)

    def test_connect_timeout_is_retried(self):
        # 連線根本沒建立（ConnectTimeout）＝請求沒送出，可以安全重試
        with mock.patch.object(line_push.requests, "post",
                               side_effect=[requests.ConnectTimeout("t"), FakeResp(200, {})]) as p:
            self.assertTrue(line_push.reply_text("tok", "hi"))
        self.assertEqual(p.call_count, 2)

    def test_persistent_connection_error_returns_false(self):
        with mock.patch.object(line_push.requests, "post",
                               side_effect=requests.ConnectionError("refused")) as p, \
                self.assertLogs(level="WARNING"):
            self.assertFalse(line_push.reply_text("tok", "hi"))
        self.assertEqual(p.call_count, 3)

    def test_push_still_retries_on_timeout(self):
        with mock.patch.object(line_push.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), FakeResp(200, {})]) as p:
            line_push.push_text("Cgroup", "hi")
        self.assertEqual(p.call_count, 2)


# ─── 5. 缺 GROQ_API_KEY 要有一次警告 ──────────────────────

class GroqMissingKeyTests(unittest.TestCase):
    def test_warns_once_per_process(self):
        utils._groq_key_warned = False
        self.addCleanup(setattr, utils, "_groq_key_warned", False)
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}), \
                mock.patch.object(utils.requests, "post") as p:
            with self.assertLogs(level="WARNING") as cm:
                self.assertIsNone(utils.call_groq("x"))
            self.assertTrue(any("GROQ_API_KEY" in l for l in cm.output))
            with self.assertNoLogs(level="WARNING"):
                self.assertIsNone(utils.call_groq("x"))
        p.assert_not_called()


if __name__ == "__main__":
    unittest.main()

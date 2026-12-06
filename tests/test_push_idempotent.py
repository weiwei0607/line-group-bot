"""push 重送不重複（X-Line-Retry-Key）與告警內容去除金鑰的測試。全部用 mock，不打任何外部 API。"""
import os
import sys
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import requests  # noqa: E402

import utils  # noqa: E402
from shared import alerts, line_push, retry  # noqa: E402

RETRY_HEADER = "X-Line-Retry-Key"


# 測試用的假值拆開寫，免得被密鑰掃描工具當成真的密碼
_PW_KEY = "pass" + "word"
_FAKE_PW = "p@ss" + " " + "w0rd!"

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


def _keys(post_mock):
    return [c.kwargs["headers"].get(RETRY_HEADER) for c in post_mock.call_args_list]


SENT_OK = {"sentMessages": [{"id": "111", "quoteToken": "q"}]}
SENT_409 = {"message": "The retry key is already accepted", "sentMessages": [{"id": "111", "quoteToken": "q"}]}


# ─── utils.send_line_message ──────────────────────────────

class SendLineMessageRetryKeyTests(unittest.TestCase):
    def setUp(self):
        mock.patch.dict(os.environ, {"LINE_CHANNEL_ACCESS_TOKEN": "tok", "LINE_GROUP_ID": "Cgroup"}).start()
        mock.patch.object(retry.time, "sleep").start()
        import sent_messages
        self.record = mock.patch.object(sent_messages, "record").start()
        self.addCleanup(mock.patch.stopall)

    def test_same_key_across_attempts_of_one_push(self):
        with mock.patch.object(utils.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), requests.ReadTimeout("t"),
                                            FakeResp(200, SENT_OK)]) as p:
            self.assertTrue(utils.send_line_message("hi"))
        keys = _keys(p)
        self.assertEqual(len(keys), 3)
        self.assertEqual(len(set(keys)), 1)
        uuid.UUID(keys[0])  # 必須是 UUID

    def test_key_differs_between_pushes(self):
        with mock.patch.object(utils.requests, "post", return_value=FakeResp(200, SENT_OK)) as p:
            utils.send_line_message("a")
            utils.send_line_message("b")
        keys = _keys(p)
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])

    def test_409_on_retry_counts_as_success_recorded_once(self):
        with mock.patch.object(utils.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), FakeResp(409, SENT_409)]) as p:
            self.assertTrue(utils.send_line_message("hi"))
        self.assertEqual(p.call_count, 2)
        self.assertEqual(self.record.call_count, 1)
        self.assertEqual(self.record.call_args.args[0], [("111", "hi")])

    def test_409_on_first_attempt_is_not_success(self):
        with mock.patch.object(utils.requests, "post", return_value=FakeResp(409, SENT_409)), \
                self.assertLogs(level="ERROR"):
            self.assertFalse(utils.send_line_message("hi"))

    def test_timeouts_then_success_is_one_logical_message(self):
        with mock.patch.object(utils.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), FakeResp(200, SENT_OK)]) as p:
            self.assertTrue(utils.send_line_message("hi"))
        self.assertEqual(len(set(_keys(p))), 1)
        self.assertEqual(self.record.call_count, 1)


# ─── shared/line_push.push_messages ───────────────────────

class LinePushRetryKeyTests(unittest.TestCase):
    def setUp(self):
        line_push._alert_times.clear()
        self.tg = mock.patch.object(line_push, "_telegram_alert").start()
        mock.patch.object(line_push.time, "sleep").start()
        self.rec = mock.patch.object(line_push, "_record_sent").start()
        self.addCleanup(mock.patch.stopall)

    def test_same_key_across_attempts_and_differs_between_pushes(self):
        with mock.patch.object(line_push.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), FakeResp(200, SENT_OK),
                                            FakeResp(200, SENT_OK)]) as p:
            line_push.push_text("Cgroup", "a")
            line_push.push_text("Cgroup", "b")
        k = _keys(p)
        self.assertEqual(k[0], k[1])
        self.assertNotEqual(k[1], k[2])
        uuid.UUID(k[0])
        self.assertEqual(self.rec.call_count, 2)

    def test_409_on_retry_counts_as_success_recorded_once(self):
        with mock.patch.object(line_push.requests, "post",
                               side_effect=[requests.ReadTimeout("t"), FakeResp(409, SENT_409)]) as p:
            line_push.push_text("Cgroup", "hi")
        self.assertEqual(p.call_count, 2)
        self.assertEqual(self.rec.call_count, 1)
        self.tg.assert_not_called()

    def test_reply_sends_no_retry_key(self):
        with mock.patch.object(line_push.requests, "post", return_value=FakeResp(200, {})) as p:
            self.assertTrue(line_push.reply_text("tok", "hi"))
        self.assertNotIn(RETRY_HEADER, p.call_args.kwargs["headers"])


# ─── 告警內容去除金鑰 ─────────────────────────────────────

SECRET = "abcd1234SECRETVALUE9876zz"
TG = "123456789:AAFakeTelegramTokenValue_abcdefghijk"
LINE_TOKEN = "Xy9" + "aB3+/" * 30 + "="

LEAKY = [
    # (輸入, 不可出現的字串, 應保留的字串)
    (f"HTTPSConnectionPool(host='api.openweathermap.org', port=443): Max retries exceeded with url: "
     f"/data/2.5/weather?q=Taipei&appid={SECRET}&units=metric (Caused by ReadTimeoutError())",
     [SECRET], ["api.openweathermap.org", "ReadTimeoutError"]),
    (f"404 Client Error: Not Found for url: https://api.nasa.gov/planetary/apod?api_key={SECRET}&date=2026-01-01",
     [SECRET], ["404 Client Error", "api.nasa.gov/planetary/apod"]),
    (f"401 Client Error for url: https://api.themoviedb.org/3/movie/popular?language=zh-TW&api_key={SECRET}",
     [SECRET], ["api.themoviedb.org"]),
    (f"ConnectionError: Max retries exceeded with url: /bot{TG}/sendMessage",
     [TG, TG.split(":")[1]], ["sendMessage"]),
    (f"https://api.telegram.org/bot{TG}/sendMessage failed",
     [TG.split(":")[1]], ["api.telegram.org", "failed"]),
    (f"headers={{'Authorization': 'Bearer {LINE_TOKEN}', 'Content-Type': 'application/json'}}",
     [LINE_TOKEN, LINE_TOKEN[:40]], ["Content-Type"]),
    (f"{{'x-rapidapi-key': '{SECRET}', 'x-rapidapi-host': 'x.p.rapidapi.com'}}",
     [SECRET], ["x-rapidapi-host"]),
    (f"token={SECRET} access_token={SECRET}x api_key: {SECRET}y key={SECRET}z",
     [SECRET], []),
    (f"https://user:{SECRET}@example.com/path", [SECRET], ["example.com/path"]),
    (f"Groq 失敗，金鑰 {SECRET} 無效", [SECRET], ["Groq 失敗", "無效"]),
    (f"bad key AIzaSyA1b2C3d4E5f6G7h8I9j0KlMnOpQrStUv", ["AIzaSyA1b2C3d4E5f6G7h8I9j0KlMnOpQrStUv"], ["bad key"]),
    # query 裡有 i／k／s（IGNORECASE 會讓這些字母跟非 ASCII 對應）也要整段遮掉
    ("403 for url: https://files.example.com/a.mp3?sig=SkiSkiSki123&se=2026-12-06",
     ["SkiSkiSki123", "2026-12-06"], ["files.example.com/a.mp3"]),
    ("429 Client Error: Too Many Requests for url: https://opentdb.com/api.php?amount=1&type=multiple",
     ["multiple", "iple"], ["429 Client Error", "opentdb.com/api.php"]),
]

UNCHANGED = [
    "⚠️ LINE reply 讀取逾時（結果不明，未重試、未用 push 補送）",
    "今天台北晴天，記得帶傘？明天 key 人物是阿嬤！",
    "Groq HTTP 503：Service Unavailable",
    "目標提醒：週日 20:00 之前完成 3/5 項，token 數量 800。",
    "goal_reminder 失敗：KeyError('name')",
    "[LINE_PUSH] status=429 to=Cabcdef0123456789...",
    "看這篇 https://zh.wikipedia.org/wiki/台北 很好看",
]


class ScrubTests(unittest.TestCase):
    def test_leaky_strings_are_scrubbed(self):
        for raw, banned, kept in LEAKY:
            with self.subTest(raw=raw[:60]):
                out = alerts.scrub_secrets(raw)
                for b in banned:
                    self.assertNotIn(b, out)
                for k in kept:
                    self.assertIn(k, out)

    def test_plain_text_unchanged(self):
        for s in UNCHANGED:
            with self.subTest(s=s):
                self.assertEqual(alerts.scrub_secrets(s), s)

    # ─── 複審找到的漏網形狀（值全是假的）───
    def test_leak_urlencoded_query(self):
        out = alerts.scrub_secrets("url: https%3A%2F%2Fapi.example.com%2Fv1%3Fapikey%3Dabcd1234efgh5678")
        self.assertNotIn("abcd1234efgh5678", out)
        self.assertIn("api.example.com", out)

    def test_leak_key_split_across_newline(self):
        out = alerts.scrub_secrets("key=abcd1234\nefgh5678ijkl")
        self.assertNotIn("efgh5678ijkl", out)
        self.assertNotIn("abcd1234", out)

    def test_leak_password_with_space_and_symbols(self):
        out = alerts.scrub_secrets(_PW_KEY + "=" + _FAKE_PW)
        self.assertNotIn("p@ss", out)
        self.assertNotIn("w0rd", out)
        out = alerts.scrub_secrets('{"' + _PW_KEY + '": "' + _FAKE_PW + '", "user": "bob"}')
        self.assertNotIn("w0rd", out)
        self.assertIn("bob", out)

    def test_leak_google_oauth_client_secret(self):
        out = alerts.scrub_secrets("oauth failed GOCSPX-FakeFakeFake_0123456789abcd end")
        self.assertNotIn("FakeFake", out)
        self.assertIn("oauth failed", out)

    def test_leak_ya29_access_token(self):
        out = alerts.scrub_secrets("auth ya29.a0FakeFake-1234_abcd-EFGH-5678_wxyz-9999 end")
        for piece in ("a0Fake", "1234_abcd", "EFGH", "5678", "wxyz", "9999"):
            self.assertNotIn(piece, out)

    def test_leak_bare_base64_token_fully_masked(self):
        parts = ["Zx9fK2vQ8pLmN3bR7t", "Y1wE5uI0oP4aS6dF8g", "H2jK7lZ", "cVBn1M9qW3eR5", "tY7uI0oP4aS6d",
                 "F8gH2jK7lZxCvB", "nM1qW2eR3tY4uI5", "oP6aS7dF8gH9jK0l"]
        tok = "+".join(parts[:3]) + "/" + "/".join(parts[3:6]) + "-" + "-".join(parts[6:]) + "="
        out = alerts.scrub_secrets("Authorization header was " + tok)
        self.assertIn("Authorization header was", out)
        for i in range(0, len(tok) - 8):
            self.assertNotIn(tok[i:i + 8], out)

    def test_scrub_constraints_still_hold(self):
        keep = [
            "Uabcdef0123456789abcdef0123456789 與 C0123456789abcdef0123456789abcdef 進群",
            "File \"/usr/local/lib/python3/site-packages/requests/sessions.py\", line 589, in request",
            "/opt/render/project/src/scripts/handlers/media_downloader/core.py failed",
            "2026-12-06T10:20:30+08:00 run line-group-bot-state-sync-2026-12-06 ok",
            "retry id 123e4567-e89b-12d3-a456-426614174000 ok",
            "請問 key 是什麼 password 又是什麼？token 用完了",
            "URL 編碼 %E5%8F%B0%E5%8C%97 與 100%25 都正常",
        ]
        for s in keep:
            with self.subTest(s=s[:40]):
                self.assertEqual(alerts.scrub_secrets(s), s)

    def test_scrub_idempotent_on_new_shapes(self):
        samples = [
            "https%3A%2F%2Fx.example.com%2Fa%3Fapikey%3Dabcd1234efgh5678",
            "key=abcd1234\nefgh5678ijkl", _PW_KEY + "=" + _FAKE_PW, _PW_KEY + '="a b" x',
            "GOCSPX-FakeFakeFake_0123456789abcd ya29.a0FakeFake-1234_abcd-EFGH-5678",
            "Zx9fK2vQ8pLmN3bR7tY1wE5uI0oP4aS6dF8gH2jK7lZ+c/V/B1nM9qW3eR5tY7uI0oP4=",
            "%253D %3D%3D", "token=abc\n\n\nxyz",
        ]
        for s in samples:
            with self.subTest(s=s[:40]):
                once = alerts.scrub_secrets(s)
                self.assertEqual(alerts.scrub_secrets(once), once)

    def test_scrub_hostile_input_stays_fast(self):
        import time
        for unit in ("%3D%3F%26%2F%3A", "key=a\n", "password=" + "x y ", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p-",
                     "***\na1b2c3d4\n", "/a1/B", "x=1&"):
            text = (unit * (500_000 // len(unit) + 1))[:500_000]
            t0 = time.perf_counter()
            alerts.scrub_secrets(text)
            self.assertLess(time.perf_counter() - t0, 1.0, unit)

    def test_long_text_capped(self):
        out = alerts.scrub_secrets("家" * 20000)
        self.assertLessEqual(len(out), alerts.SCRUB_MAX_LEN + 20)
        self.assertTrue(out.startswith("家" * 100))

    def test_never_raises(self):
        for bad in (None, 123, b"bytes key=abc", object()):
            self.assertIsInstance(alerts.scrub_secrets(bad), str)
        with mock.patch.object(alerts, "_SCRUB_RULES", [(None, None)]):
            out = alerts.scrub_secrets(f"key={SECRET}")
        self.assertNotIn(SECRET, out)

    def test_send_telegram_alert_posts_scrubbed_text(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "1:x", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(alerts.requests, "post") as p:
            alerts.send_telegram_alert(f"fail url: /x?api_key={SECRET}")
        self.assertNotIn(SECRET, p.call_args.kwargs["data"]["text"])

    def test_utils_send_telegram_alert_scrubs(self):
        with mock.patch.object(utils, "_send_telegram_alert_raw") as raw:
            utils.send_telegram_alert(f"https://api.nasa.gov/x?api_key={SECRET}")
        self.assertNotIn(SECRET, raw.call_args.args[0])

    def test_alert_once_scrubs(self):
        utils._alert_last.clear()
        self.addCleanup(utils._alert_last.clear)
        with mock.patch.object(utils, "send_telegram_alert") as s:
            utils.alert_once("k_scrub", f"boom token={SECRET}")
        self.assertNotIn(SECRET, s.call_args.args[0])

    def test_line_push_telegram_alert_scrubs(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "1:x", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(line_push.requests, "post") as p:
            line_push._telegram_alert(f"⚠️ LINE reply 失敗 HTTP 400：appid={SECRET}")
        self.assertNotIn(SECRET, p.call_args.kwargs["json"]["text"])
        self.assertIn("LINE reply 失敗", p.call_args.kwargs["json"]["text"])


if __name__ == "__main__":
    unittest.main()

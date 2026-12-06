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
        # 沒引號：只遮到第一個空白（否則英文句子會被吃掉）；有引號：整段遮，含空白與 " 跳脫
        out = alerts.scrub_secrets(_PW_KEY + "=" + _FAKE_PW)
        self.assertNotIn("p@ss", out)
        out = alerts.scrub_secrets('{"' + _PW_KEY + '": "' + _FAKE_PW + '", "user": "bob"}')
        self.assertNotIn("p@ss", out)
        self.assertNotIn("w0rd", out)
        self.assertIn("bob", out)
        out = alerts.scrub_secrets('{"' + _PW_KEY + '": "p@ss\\"w0rd tail9", "user": "bob"}')
        self.assertNotIn("w0rd", out)
        self.assertNotIn("tail9", out)
        self.assertIn("bob", out)

    def test_password_prose_stays_readable(self):
        text = "Login failed. Wrong " + _PW_KEY + ": please reset it via the console, then redeploy"
        self.assertIn("reset it via the console, then redeploy", alerts.scrub_secrets(text))

    def test_leak_underscore_prefixed_names(self):
        fake = "Hx7Qz9kLm"
        for raw in ("DB_" + _PW_KEY.upper() + "=" + fake + " ok",
                    "SMTP_" + _PW_KEY.upper() + ": " + fake + " ok",
                    '{"user_' + _PW_KEY + '": "' + fake + '"}',
                    "API_KEY=" + fake + " ok", "MY_API_KEY: " + fake, "CRON_SECRET=" + fake):
            with self.subTest(raw=raw[:20]):
                self.assertNotIn(fake, alerts.scrub_secrets(raw))

    def test_key_split_across_three_lines_idempotent(self):
        raw = "token=abc\nHx7Qz9kLm12\nQw3Er5Ty78\n下一行"
        once = alerts.scrub_secrets(raw)
        for piece in ("Hx7Qz9kLm12", "Qw3Er5Ty78"):
            self.assertNotIn(piece, once)
        self.assertIn("下一行", once)
        self.assertEqual(alerts.scrub_secrets(once), once)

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


# ─── 可讀性回歸：42 則寫實 alert 的輸出必須跟 130433a 的舊版一樣（舊版漏掉的除外）───
_SHEET="1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCd"
_PYLIB="/opt/render/project/python/Python-3.11.9/lib/python3.11"
_SITE="/opt/render/project/src/.venv/lib/python3.11/site-packages"
_TB_REQ=f'''Traceback (most recent call last):
  File "{_SITE}/urllib3/connectionpool.py", line 536, in _make_request
    response = conn.getresponse()
  File "{_PYLIB}/http/client.py", line 1395, in getresponse
    response.begin()
  File "{_PYLIB}/ssl.py", line 1314, in recv_into
    return self.read(nbytes, buffer)
TimeoutError: The read operation timed out
'''
_TB_GS=f'''  File "/opt/render/project/src/scripts/goal_tracker.py", line 772, in get_today_chat_logs
    rows = _sheets_get(token, "聊天記錄!A:C")
  File "{_SITE}/gspread/http_client.py", line 128, in request
    raise APIError(response)
gspread.exceptions.APIError: APIError: [429]: Quota exceeded for quota metric 'Read requests' and limit 'Read requests per minute per user' of service 'sheets.googleapis.com' for consumer 'project_number:812345678901'.
'''
_TB_AUTH=f'''  File "{_SITE}/google/oauth2/_client.py", line 69, in _handle_error_response
    raise exceptions.RefreshError(
google.auth.exceptions.RefreshError: ('invalid_grant: Token has been expired or revoked.', {{'error': 'invalid_grant', 'error_description': 'Token has been expired or revoked.'}})
'''
_CORPUS = {
 "scheduler first": "排程工作 goal_reminder 執行失敗（第 1/3 次，SheetsUnavailable）",
 "scheduler giveup": "今天的 weekly_review 試了 3 次仍未送出，今天不再重試（最後一次 ReadTimeout）",
 "mark fail": "排程工作 weekly_quiz：已送出，但今天的執行標記存不進 Sheets，重啟後可能重送",
 "goal partial": "排程工作 goal_reminder：1/3 則 LINE 推播失敗，其餘已送出，今天不再重試",
 "reply timeout": "⚠️ LINE reply 讀取逾時（結果不明，未重試、未用 push 補送）",
 "reply 400": '⚠️ LINE reply 失敗 HTTP 400：{"message":"Invalid reply token"}',
 "reply 400 detail": '⚠️ LINE reply 失敗 HTTP 400：{"message":"The request body has 1 error(s)","details":[{"message":"Length must be between 0 and 5000","property":"messages[0].text"}]}',
 "push 429": "⚠️ LINE push quota 已用完（429）\nto=Ub3f9c2a1d4e5f60718...\n請至 LINE Console 確認本月用量",
 "push 5xx": "⚠️ LINE API 伺服器錯誤（502）\nto=Cf1e2d3c4b5a69788776...",
 "webhook fail": "webhook處理失敗：KeyError: 'displayName'\n"+_TB_REQ[-300:],
 "webhook fail2": f"webhook處理失敗：SheetsError: HTTP 503 for https://sheets.googleapis.com/v4/spreadsheets/{_SHEET}/values/%E8%81%8A%E5%A4%A9%E8%A8%98%E9%8C%84%21A%3AC%3Aappend?valueInputOption=USER_ENTERED\n"+_TB_GS[-300:],
 "morning fail": "早安提醒失敗：HTTPSConnectionPool(host='api.openweathermap.org', port=443): Read timed out. (read timeout=10)",
 "sunday fail": f"週日推播失敗：403 Client Error: Forbidden for url: https://sheets.googleapis.com/v4/spreadsheets/{_SHEET}/values/%E8%81%8A%E5%A4%A9%E8%A8%98%E9%8C%84%21A%3AC",
 "cycle fail": "週期結束檢查失敗：list index out of range",
 "tts gtts": "TTS: used gTTS fallback for '明天早上八點要去台大醫院回診記得帶健保卡'",
 "tts save": "TTS save: MPEG-1 Layer 3, 44100Hz, ffmpeg FAIL: [mp3 @ 0x55d5c8e0a2c0] Header missing\nError while decoding stream #0:0: Invalid data found when processing input",
 "opentdb": "opentdb error: HTTPSConnectionPool(host='opentdb.com', port=443): Max retries exceeded with url: /api.php?amount=1&type=multiple&encode=url3986 (Caused by NewConnectionError('<urllib3.connection.HTTPSConnection object at 0x7f3a2c1d9e50>: Failed to establish a new connection: [Errno -3] Temporary failure in name resolution'))",
 "media audio": "get_message_content (audio) failed for 512345678901234567",
 "media image": "get_message_content (image) failed for 512345678901234568",
 "async old": "async_push 失敗：'NoneType' object is not subscriptable",
 "async new": "async_push 失敗：IndexError",
 "daily logs": "get_today_chat_logs failed: SheetsUnavailable: HTTP 429\n"+_TB_GS[-500:],
 "daily gemini none": "daily_summary: Gemini returned None for group summary",
 "daily group": "Group summary failed: RefreshError: ('invalid_grant: Token has been expired or revoked.', {'error': 'invalid_grant'})\n"+_TB_AUTH[-500:],
 "daily personal": "Personal summary for 媽媽 failed: ConnectionError: ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))\n"+_TB_REQ[-500:],
 "compact": "對話記憶 compact 連續失敗 3 次（原文未丟失）：HTTP 400: {\"error\": {\"code\": 400, \"message\": \"Unable to parse range: 對話記憶!A1:B2\", \"status\": \"INVALID_ARGUMENT\"}}",
 "mem append": "聊天原文寫入 Sheet 失敗，這段時間的訊息沒有被記錄：HTTP 403: {\"error\": {\"code\": 403, \"message\": \"The caller does not have permission\", \"status\": \"PERMISSION_DENIED\"}}",
 "groq 400": 'Groq HTTP 400：{"error":{"message":"Please reduce the length of the messages or completion.","type":"invalid_request_error","param":"messages","code":"context_length_exceeded"}}',
 "groq 429": "Groq HTTP 429：{\"error\":{\"message\":\"Rate limit reached for model `openai/gpt-oss-120b` in organization `org_01hw8fy8f7e0zah2m3m1p1jvbz` service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 7900, Requested 500. Please try again in 3.2s.\"}}",
 "groq net": "Groq 連不上：ConnectTimeout",
 "groq body": "Groq 回應格式異常：<html><head><title>502 Bad Gateway</title></head></html>",
 "gemini net": "call_gemini 連不上：ReadTimeout",
 "gemini 400": 'call_gemini HTTP 400：{\n  "error": {\n    "code": 400,\n    "message": "API key not valid. Please pass a valid API key.",\n    "status": "INVALID_ARGUMENT",\n    "details": [\n      {\n        "@type": "type.googleapis.com/google.rpc.ErrorInfo",\n        "reason": "API_KEY_INVALID"',
 "gemini 429": 'call_gemini HTTP 429：{\n  "error": {\n    "code": 429,\n    "message": "You exceeded your current quota, please check your plan and billing details. For more information on this error, head to: https://ai.google.dev/gemini-api/docs/rate-limits.",\n    "status": "RESOURCE_EXHAUSTED"',
 "silence": "silence_check 失敗：KeyError('最後發言')",
 "pwd prose": f"早安提醒失敗：Login failed. Wrong {_PW_KEY}: please reset it via the console, then redeploy\n下一行照常",
 "pwd prose2": f"SMTPAuthenticationError: (535, b'5.7.8 Username and {_PW_KEY.title()} not accepted. Learn more at\\n5.7.8  https://support.google.com/mail/?p=BadCredentials d9443c01a7336-2a0b4c')",
 "wrapped trace": "週日推播失敗：token=abc\n"+_TB_REQ,
 "b64 image url": "async_push 失敗：Invalid image url https://i.ibb.co/Xk9Lm2Qp/removed-bg-20261206.png",
 "ffmpeg path": "TTS save: ffmpeg FAIL: /opt/render/project/src/static/tts/Ab12Cd34Ef56Gh78Ij90KlMnOpQr.mp3: No such file",
 "uuid": "cron tick failed for job 3f2a9c1e-7b4d-4e8a-9f0c-1d2e3f4a5b6c at 2026-12-06T21:00:00+08:00",
 "line ids": "member join failed for Ub3f9c2a1d4e5f60718293a4b5c6d7e8f in Cf1e2d3c4b5a6978877665544332211aa",
}

# 舊版只遮一半、新版遮得更乾淨的項目：(舊版輸出, 新版預期輸出)
_CORPUS_BETTER = {
    "webhook fail2": None, "sunday fail": None,
}


def _load_prev_alerts():
    import importlib.util
    import subprocess
    import tempfile
    root = os.path.join(os.path.dirname(__file__), "..")
    try:
        code = subprocess.run(["git", "-C", root, "show", "130433a:scripts/shared/alerts.py"],
                              capture_output=True, check=True, timeout=20).stdout
    except Exception:
        return None
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "alerts_prev.py")
        with open(path, "wb") as f:
            f.write(code)
        spec = importlib.util.spec_from_file_location("alerts_prev", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


class ScrubReadabilityCorpus(unittest.TestCase):
    def test_corpus_matches_previous_version(self):
        prev = _load_prev_alerts()
        if prev is None:
            self.skipTest("git 歷史不可用")
        self.assertEqual(len(_CORPUS), 42)
        for name, raw in _CORPUS.items():
            with self.subTest(name=name):
                new = alerts.scrub_secrets(raw)
                self.assertEqual(alerts.scrub_secrets(new), new)
                if name in _CORPUS_BETTER:
                    # 舊版把 Sheets id 的尾巴留在 *** 後面，新版整段遮掉；其餘一字不差
                    self.assertNotIn("***-_AbCd", new)
                    self.assertEqual(new.replace("***", "", 1), prev.scrub_secrets(raw).replace("***-_AbCd", "", 1))
                else:
                    self.assertEqual(new, prev.scrub_secrets(raw))


if __name__ == "__main__":
    unittest.main()

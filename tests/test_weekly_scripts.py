"""weekly_homework／weekly_quiz 與 workflow env 的測試（稽核 cron 第 4、5 項）。
全部 mock，不打 Gemini／Telegram／Sheets。
執行：cd line-group-bot && python -m pytest -q tests/test_weekly_scripts.py
"""
import contextlib
import io
import os
import re
import runpy
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import requests

ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPTS = os.path.join(ROOT, "scripts")
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")

GEMINI_KEY = "FAKE_GEMINI_KEY_abc123"
TG_TOKEN = "111:FAKE_TG_TOKEN_xyz"
TW_TZ = timezone(timedelta(hours=8))

# (腳本檔名, 設定 key)
WEEKLY = [
    ("weekly_homework.py", "weekly_homework_last_run"),
    ("weekly_quiz.py", "weekly_quiz_last_run"),
]


class FakeResp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._payload = payload if payload is not None else {}
        self.text = str(self._payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"{self.status_code}")


def gemini_ok(text="這是內容"):
    return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def run_script(filename, gemini=None, telegram=None, last_run=None, env=None):
    """用 __main__ 身分跑腳本。gemini／telegram 可以是 FakeResp 或要丟出的例外。
    回傳 (exit_code, calls, settings_written, 輸出文字)。"""
    calls = []
    written = []

    def fake_post(url, *args, **kwargs):
        calls.append({"url": url, "args": args, "kwargs": kwargs})
        if "generativelanguage.googleapis.com" in url:
            result = gemini if gemini is not None else gemini_ok()
        elif "api.telegram.org" in url:
            result = telegram if telegram is not None else FakeResp(200, {"ok": True})
        else:
            raise AssertionError(f"unexpected POST to {url.split('?')[0]}")
        if isinstance(result, BaseException):
            raise result
        return result

    # 用假的 goal_tracker，避免碰到真實 Sheets（也不受其他檔案變動影響）
    fake_gt = types.ModuleType("goal_tracker")
    fake_gt.TW_TZ = TW_TZ
    fake_gt.get_setting = lambda key, default=None: last_run
    fake_gt.set_setting = lambda key, value: written.append((key, value)) or True
    # 標記不是今天時 run() 會先 preflight 確認 Sheets 讀得到
    fake_gt.SheetsUnavailable = type("SheetsUnavailable", (Exception,), {})
    fake_gt.sheets_preflight = lambda: None

    full_env = {
        "TELEGRAM_BOT_TOKEN": TG_TOKEN,
        "TELEGRAM_CHAT_ID": "424242",
        "GEMINI_API_KEY": GEMINI_KEY,
        # 這裡測的是真實日期下的 CLI；星期檢查另在 test_cron_run.py 用固定時鐘測
        "FORCE_RUN": "1",
    }
    full_env.update(env or {})

    out = io.StringIO()
    code = 0
    with mock.patch.dict(os.environ, full_env), \
            mock.patch.dict(sys.modules, {"goal_tracker": fake_gt}), \
            mock.patch("requests.post", side_effect=fake_post), \
            mock.patch("requests.get", side_effect=AssertionError("no GET expected")), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
            mock.patch.object(sys, "argv", [filename]):
        try:
            runpy.run_path(os.path.join(SCRIPTS, filename), run_name="__main__")
        except SystemExit as e:
            code = e.code if e.code is not None else 0
    return code, calls, written, out.getvalue()


def _split(calls):
    gem = [c for c in calls if "generativelanguage" in c["url"]]
    tg = [c for c in calls if "api.telegram.org" in c["url"]]
    return gem, tg


def _conn_error_with_key():
    # requests 的 ConnectionError 訊息會帶完整 URL，舊版 URL 裡有 ?key=
    return requests.ConnectionError(
        "HTTPSConnectionPool(host='generativelanguage.googleapis.com', port=443): "
        f"Max retries exceeded with url: /v1beta/models/x:generateContent?key={GEMINI_KEY}"
    )


class WeeklyScriptTests(unittest.TestCase):
    def test_gemini_key_in_header_not_url(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                code, calls, _, _ = run_script(filename)
                gem, _tg = _split(calls)
                self.assertEqual(len(gem), 1)
                self.assertNotIn(GEMINI_KEY, gem[0]["url"])
                self.assertNotIn("key=", gem[0]["url"])
                headers = gem[0]["kwargs"].get("headers") or {}
                self.assertEqual(headers.get("x-goog-api-key"), GEMINI_KEY)
                self.assertEqual(code, 0)

    def test_gemini_connection_error_sends_nothing_and_exits_1(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                code, calls, written, out = run_script(filename, gemini=_conn_error_with_key())
                _gem, tg = _split(calls)
                self.assertEqual(tg, [], "生成失敗不該發 Telegram")
                self.assertEqual(code, 1)
                self.assertEqual(written, [], "失敗不該標記今天已執行")
                self.assertNotIn(GEMINI_KEY, out)

    def test_gemini_http_error_sends_nothing_and_exits_1(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                bad = FakeResp(429, {"error": {"message": "quota"}})
                code, calls, written, _ = run_script(filename, gemini=bad)
                _gem, tg = _split(calls)
                self.assertEqual(tg, [])
                self.assertEqual(code, 1)
                self.assertEqual(written, [])

    def test_gemini_malformed_body_sends_nothing_and_exits_1(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                code, calls, written, _ = run_script(filename, gemini=FakeResp(200, {"candidates": []}))
                _gem, tg = _split(calls)
                self.assertEqual(tg, [])
                self.assertEqual(code, 1)
                self.assertEqual(written, [])

    def test_missing_gemini_key_sends_nothing_and_exits_1(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                code, calls, written, _ = run_script(filename, env={"GEMINI_API_KEY": ""})
                self.assertEqual(calls, [])
                self.assertEqual(code, 1)
                self.assertEqual(written, [])

    def test_telegram_401_exits_1_and_not_marked_done(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                bad = FakeResp(401, {"ok": False, "description": "Unauthorized"})
                code, calls, written, _ = run_script(filename, telegram=bad)
                _gem, tg = _split(calls)
                self.assertEqual(len(tg), 1)
                self.assertEqual(code, 1)
                self.assertEqual(written, [], "沒送出去不該標記今天已執行")

    def test_telegram_connection_error_exits_1_without_leaking_token(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                err = requests.ConnectionError(
                    f"Max retries exceeded with url: /bot{TG_TOKEN}/sendMessage"
                )
                code, _calls, written, out = run_script(filename, telegram=err)
                self.assertEqual(code, 1)
                self.assertEqual(written, [])
                self.assertNotIn(TG_TOKEN, out)

    def test_success_sends_once_and_marks_done(self):
        today = datetime.now(TW_TZ).strftime("%Y-%m-%d")
        for filename, key in WEEKLY:
            with self.subTest(script=filename):
                code, calls, written, _ = run_script(filename, gemini=gemini_ok("題目內容ABC"))
                _gem, tg = _split(calls)
                self.assertEqual(code, 0)
                self.assertEqual(len(tg), 1)
                self.assertIn("題目內容ABC", tg[0]["kwargs"]["data"]["text"])
                self.assertEqual(tg[0]["kwargs"]["data"]["chat_id"], "424242")
                self.assertEqual(written, [(key, today)])

    def test_already_ran_today_skips(self):
        today = datetime.now(TW_TZ).strftime("%Y-%m-%d")
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                code, calls, written, _ = run_script(filename, last_run=today)
                self.assertEqual(code, 0)
                self.assertEqual(calls, [])
                self.assertEqual(written, [])

    def test_source_has_no_key_in_url(self):
        for filename, _ in WEEKLY:
            with self.subTest(script=filename):
                with open(os.path.join(SCRIPTS, filename), encoding="utf-8") as f:
                    src = f.read()
                self.assertNotIn("?key=", src)


def _read_workflow(name):
    with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as f:
        return f.read()


def _env_secrets(text):
    """回傳 {環境變數名: secret 名}，只看 `NAME: ${{ secrets.X }}` 這種行。"""
    return dict(re.findall(r"^\s+([A-Z0-9_]+):\s*\$\{\{\s*secrets\.([A-Z0-9_]+)\s*\}\}\s*$", text, re.M))


SHEETS_SECRETS = ["GOAL_SHEET_ID", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"]
TELEGRAM_SECRETS = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]

# 排程不可被這次修改動到
EXPECTED_CRON = {
    "daily_summary.yml": [],
    "evening_greeting.yml": [],
    "goal_reminder.yml": ["0 13 * * *"],
    "keep_alive.yml": ["4,9,14,19,24,29,34,39,44,49,54,59 * * * *"],
    "line_group.yml": [],
    "silence_check.yml": ["0 4 * * *"],
    "tests.yml": [],  # PR 與 push 到 main 時跑測試，沒有排程
    "weekly_homework.yml": ["0 1 * * 1"],
    "weekly_quiz.yml": ["0 2 * * 0"],
    "weekly_review.yml": ["0 12 * * 0"],
}


class WorkflowEnvTests(unittest.TestCase):
    def test_weekly_workflows_pass_sheets_secrets(self):
        for name in ("weekly_homework.yml", "weekly_quiz.yml"):
            with self.subTest(workflow=name):
                env = _env_secrets(_read_workflow(name))
                for key in SHEETS_SECRETS + TELEGRAM_SECRETS + ["GEMINI_API_KEY"]:
                    self.assertEqual(env.get(key), key, f"{name} 少了 {key}")

    def test_cron_workflows_pass_telegram_secrets(self):
        for name in ("daily_summary.yml", "silence_check.yml", "weekly_review.yml",
                     "evening_greeting.yml", "goal_reminder.yml", "line_group.yml"):
            with self.subTest(workflow=name):
                env = _env_secrets(_read_workflow(name))
                for key in TELEGRAM_SECRETS:
                    self.assertEqual(env.get(key), key, f"{name} 少了 {key}")

    def test_secret_names_match_env_names(self):
        # 這個 repo 的慣例是 env 名稱等於 secret 名稱；不同就代表打錯或自創了名字
        for name in EXPECTED_CRON:
            with self.subTest(workflow=name):
                for env_name, secret in _env_secrets(_read_workflow(name)).items():
                    self.assertEqual(env_name, secret)

    def test_workflow_set_and_cron_unchanged(self):
        self.assertEqual(sorted(os.listdir(WORKFLOWS)), sorted(EXPECTED_CRON))
        for name, crons in EXPECTED_CRON.items():
            with self.subTest(workflow=name):
                text = _read_workflow(name)
                found = re.findall(r"^\s*-\s*cron:\s*['\"]([^'\"]+)['\"]", text, re.M)
                self.assertEqual(found, crons)
                self.assertIn("workflow_dispatch:", text)

    def test_workflows_parse_as_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML 未安裝")
        for name in EXPECTED_CRON:
            with self.subTest(workflow=name):
                doc = yaml.safe_load(_read_workflow(name))
                self.assertIn("jobs", doc)
                for job in doc["jobs"].values():
                    self.assertTrue(job["steps"])


if __name__ == "__main__":
    unittest.main()

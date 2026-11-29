"""設定／環境變數／文件一致性的回歸測試（稽核 tests-config F1、F4、F5）。

config.py 在 import 時就讀環境變數，所以相關測試都開子行程、帶指定的環境去 import，
不在本行程 reload（免得把其他測試已經 import 的常數換掉）。
"""
import json
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)


def _read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def _run(code, extra_env, drop=()):
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(extra_env)
    env["PYTHONPATH"] = SCRIPTS
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT,
                          capture_output=True, text=True, timeout=60)


def _config_values(extra_env, names, drop=()):
    code = ("import json, config; "
            f"print(json.dumps({{n: getattr(config, n) for n in {list(names)!r}}}))")
    r = _run(code, extra_env, drop=drop)
    if r.returncode != 0:
        raise AssertionError(f"import config 失敗：{r.stderr.strip().splitlines()[-1:]}")
    return json.loads(r.stdout)


INT_DEFAULTS = {
    "PORT": 10000,
    "DAILY_PUSH_HOUR": 8,
    "DAILY_PUSH_MINUTE": 0,
    "CHECKIN_REMINDER_HOUR": 20,
    "CHECKIN_REMINDER_MINUTE": 0,
}


class EmptyEnvTests(unittest.TestCase):
    def test_empty_int_env_does_not_crash_import(self):
        got = _config_values({k: "" for k in INT_DEFAULTS}, INT_DEFAULTS)
        self.assertEqual(got, INT_DEFAULTS)

    def test_blank_or_garbage_int_env_uses_default(self):
        got = _config_values({"PORT": "   ", "DAILY_PUSH_HOUR": "abc"}, ["PORT", "DAILY_PUSH_HOUR"])
        self.assertEqual(got, {"PORT": 10000, "DAILY_PUSH_HOUR": 8})

    def test_int_env_still_honoured_when_set(self):
        got = _config_values({"PORT": "5001", "DAILY_PUSH_HOUR": " 7 "}, ["PORT", "DAILY_PUSH_HOUR"])
        self.assertEqual(got, {"PORT": 5001, "DAILY_PUSH_HOUR": 7})

    def test_env_int_helper(self):
        from unittest import mock
        from shared.config import env_int
        with mock.patch.dict(os.environ, {"_T_INT": ""}):
            self.assertEqual(env_int("_T_INT", 48), 48)
        with mock.patch.dict(os.environ, {"_T_INT": "12"}):
            self.assertEqual(env_int("_T_INT", 48), 12)
        os.environ.pop("_T_INT", None)
        self.assertEqual(env_int("_T_INT", 48), 48)

    def test_empty_bot_name_falls_back_to_default(self):
        # 空的 BOT_NAME 會讓 commands.py 的 `BOT_NAME in text` 永遠成立，bot 變成每句都回
        got = _config_values({"LINE_BOT_NAME": "", "LINE_BOT_DISPLAY_NAME": ""},
                             ["BOT_NAME", "BOT_DISPLAY_NAME"])
        self.assertEqual(got, {"BOT_NAME": "日文小老師", "BOT_DISPLAY_NAME": "毛毛毛毛太后的小棉襖"})

    def test_bot_name_still_honoured_when_set(self):
        got = _config_values({"LINE_BOT_NAME": "測試機"}, ["BOT_NAME"])
        self.assertEqual(got, {"BOT_NAME": "測試機"})

    def test_port_default_matches_render(self):
        got = _config_values({}, ["PORT"], drop=("PORT",))
        self.assertEqual(got, {"PORT": 10000})


# 沒設就整個起不來／核心功能不能用的變數；其餘在 .env.example 一律是註解掉的範例
REQUIRED = {
    "LINE_CHANNEL_ACCESS_TOKEN", "LINE_CHANNEL_SECRET", "LINE_GROUP_ID",
    "GROQ_API_KEY", "GEMINI_API_KEY",
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN", "GOAL_SHEET_ID",
}
# 程式（或 workflow）有讀、.env.example 必須提到的變數
DOCUMENTED = REQUIRED | {
    "ALLOWED_USER_IDS", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
    "RAPIDAPI_KEY", "RAPIDAPI_KEY_2", "RAPIDAPI_KEY_3",
    "NINJA_API_KEY", "NINJA_API_KEY_2", "NINJA_API_KEY_3",
    "TMDB_API_KEY", "OWM_API_KEY", "NASA_API_KEY",
    "LINE_BOT_NAME", "LINE_BOT_DISPLAY_NAME",
    "PORT", "RENDER_EXTERNAL_URL", "RENDER_APP_URL",
    "CRON_SECRET", "DEBUG_ENDPOINT_KEY", "ENABLE_INPROCESS_SCHEDULER",
    "FORCE_RUN", "SILENCE_HOURS", "STATE_DB_PATH", "TTS_DB_PATH",
    "MEMORY_COMPACT_THRESHOLD", "MEMORY_KEEP_RECENT",
}
# 可以寫出範例值的非機密變數；其他（金鑰、token、ID）一律不准帶值
EXAMPLE_VALUE_OK = {
    "LINE_BOT_NAME", "LINE_BOT_DISPLAY_NAME", "PORT", "RENDER_EXTERNAL_URL", "RENDER_APP_URL",
    "ENABLE_INPROCESS_SCHEDULER", "FORCE_RUN", "SILENCE_HOURS", "STATE_DB_PATH", "TTS_DB_PATH",
    "MEMORY_COMPACT_THRESHOLD", "MEMORY_KEEP_RECENT",
}


def _parse_env_example():
    active, commented = {}, {}
    for line in _read(".env.example").splitlines():
        m = re.match(r"^(#\s*)?([A-Z][A-Z0-9_]*)=(.*)$", line.strip())
        if m:
            (commented if m.group(1) else active)[m.group(2)] = m.group(3).strip()
    return active, commented


class EnvExampleTests(unittest.TestCase):
    def test_only_required_vars_are_active(self):
        active, _ = _parse_env_example()
        self.assertEqual(set(active), REQUIRED)

    def test_every_var_the_code_reads_is_listed(self):
        active, commented = _parse_env_example()
        self.assertEqual(DOCUMENTED - set(active) - set(commented), set())

    def test_no_secret_values(self):
        active, commented = _parse_env_example()
        for key, value in {**commented, **active}.items():
            if key not in EXAMPLE_VALUE_OK:
                self.assertEqual(value, "", f"{key} 不該帶值")
        for key in ("RENDER_EXTERNAL_URL", "RENDER_APP_URL"):
            self.assertIn("<", commented[key], f"{key} 只能是佔位符")

    def test_port_example_matches_config_default(self):
        _, commented = _parse_env_example()
        self.assertEqual(commented["PORT"], "10000")


class DocsTests(unittest.TestCase):
    def test_readme_webhook_url_is_callback(self):
        readme = _read("README.md")
        self.assertIn(".onrender.com/callback", readme)
        self.assertNotIn(".onrender.com/webhook", readme)
        # 路由真的存在，文件才算對
        with open(os.path.join(SCRIPTS, "line_webhook.py"), encoding="utf-8") as f:
            self.assertIn('@app.route("/callback"', f.read())

    def test_readme_lists_groq_and_cron_secret(self):
        readme = _read("README.md")
        for key in ("GROQ_API_KEY", "CRON_SECRET"):
            self.assertIn(f"`{key}`", readme)

    def test_render_yaml_lists_groq_and_cron_secret_without_values(self):
        text = _read("render.yaml")
        for key in ("GROQ_API_KEY", "CRON_SECRET"):
            self.assertRegex(text, rf"\n      - key: {key}\n        sync: false\n")


class ConftestIsolationTests(unittest.TestCase):
    """tests/conftest.py：測試期間不能帶著真的憑證，也不能寫到共用的 state DB。"""

    CONFTEST = os.path.join(ROOT, "tests", "conftest.py")
    PROBE = ("import json, os, runpy, sys; runpy.run_path(sys.argv[1]); "
             "print(json.dumps({k: os.environ.get(k) for k in sys.argv[2:]}))")

    def _probe(self, extra_env, keys, drop=()):
        self.assertTrue(os.path.exists(self.CONFTEST), "tests/conftest.py 不存在")
        env = {k: v for k, v in os.environ.items() if k not in drop}
        env.update(extra_env)
        r = subprocess.run([sys.executable, "-c", self.PROBE, self.CONFTEST, *keys],
                           env=env, cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_credentials_are_cleared(self):
        dirty = {
            "TELEGRAM_BOT_TOKEN": "dummy", "TELEGRAM_CHAT_ID": "1",
            "LINE_CHANNEL_ACCESS_TOKEN": "dummy", "LINE_CHANNEL_SECRET": "dummy", "LINE_GROUP_ID": "Cdummy",
            "GOOGLE_CLIENT_ID": "dummy", "GOOGLE_CLIENT_SECRET": "dummy", "GOOGLE_REFRESH_TOKEN": "dummy",
        }
        got = self._probe(dirty, list(dirty))
        self.assertEqual(got, {k: None for k in dirty})

    def test_db_paths_default_to_private_temp_dir(self):
        keys = ("STATE_DB_PATH", "TTS_DB_PATH")
        a = self._probe({}, keys, drop=keys)
        b = self._probe({}, keys, drop=keys)
        for k in keys:
            self.assertTrue(a[k])
            self.assertNotEqual(a[k], "/tmp/_test_state.db")
            self.assertNotEqual(a[k], b[k], "每次測試要用各自的暫存目錄")
        self.assertEqual(os.path.dirname(a["STATE_DB_PATH"]), os.path.dirname(a["TTS_DB_PATH"]))
        # 暫存目錄在行程結束時清掉
        self.assertFalse(os.path.exists(os.path.dirname(a["STATE_DB_PATH"])))

    def test_empty_db_path_counts_as_unset(self):
        got = self._probe({"STATE_DB_PATH": "", "TTS_DB_PATH": ""}, ("STATE_DB_PATH", "TTS_DB_PATH"))
        self.assertTrue(got["STATE_DB_PATH"])
        self.assertTrue(got["TTS_DB_PATH"])

    def test_caller_db_paths_are_kept(self):
        mine = {"STATE_DB_PATH": "/nonexistent/caller_state.db", "TTS_DB_PATH": "/nonexistent/caller_tts.db"}
        self.assertEqual(self._probe(mine, list(mine)), mine)

    def test_this_session_has_no_alert_credentials(self):
        # 用 get 比對，失敗訊息才不會把整個環境（可能含憑證）印出來
        self.assertIsNone(os.environ.get("TELEGRAM_BOT_TOKEN"))
        self.assertIsNone(os.environ.get("TELEGRAM_CHAT_ID"))
        self.assertTrue(os.environ.get("STATE_DB_PATH"))
        self.assertTrue(os.environ.get("TTS_DB_PATH"))


if __name__ == "__main__":
    unittest.main()

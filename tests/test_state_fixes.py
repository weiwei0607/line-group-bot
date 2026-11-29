"""state.py / tts_store.py 的修復測試：KV TTL、cron_try_mark_done、空字串 DB 路徑。
全部用暫存 SQLite，不打任何外部服務。
"""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime as _real_datetime, timedelta, timezone
from unittest import mock

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, SCRIPTS)
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_fixes.db"))
os.environ.setdefault("TTS_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_tts_fixes.db"))

import state  # noqa: E402
import tts_store  # noqa: E402

SQLITE_FMT = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")


def _utcnow():
    return _real_datetime.now(timezone.utc).replace(tzinfo=None)


class _TwoHoursAgo(_real_datetime):
    """把模組看到的「現在」往前撥 2 小時，用來寫出已過期的列（不用 sleep）。"""

    @classmethod
    def utcnow(cls):
        return _utcnow() - timedelta(hours=2)

    @classmethod
    def now(cls, tz=None):
        return _real_datetime.now(tz) - timedelta(hours=2)


class _TmpDbMixin:
    """每個測試用自己的 DB 檔，不受其他測試檔或其他 agent 影響。"""

    module = None

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(self.module, "DB_PATH", os.path.join(self._tmp.name, "t.db"))
        patcher.start()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(patcher.stop)
        self.module._init()

    def _raw(self, sql, params=()):
        conn = sqlite3.connect(self.module.DB_PATH)
        try:
            rows = conn.execute(sql, params).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def _insert_legacy(self, key, delta_seconds, value='"v"'):
        # 舊版寫入格式：isoformat（中間是 T、帶微秒）
        legacy = (_utcnow() + timedelta(seconds=delta_seconds)).isoformat()
        self.assertIn("T", legacy)
        self._raw("INSERT INTO kv (key, value, expires_at) VALUES (?, ?, ?)", (key, value, legacy))


class _KvTtlCases(_TmpDbMixin):
    def test_ttl_written_in_sqlite_format(self):
        self.module.kv_set("fmt", "v", ttl_seconds=3600)
        (expires,) = self._raw("SELECT expires_at FROM kv WHERE key='fmt'")[0]
        self.assertRegex(expires, SQLITE_FMT)
        self.assertEqual(self.module.kv_get("fmt"), "v")

    def test_ttl_expires_within_same_utc_day(self):
        with mock.patch.object(self.module, "datetime", _TwoHoursAgo):
            self.module.kv_set("gone", "v", ttl_seconds=3600)  # 1 小時前就該過期
        self.assertIsNone(self.module.kv_get("gone"))
        self.assertEqual(self.module.kv_get("gone", "dflt"), "dflt")

    def test_no_ttl_never_expires(self):
        self.module.kv_set("forever", {"a": 1})
        self.assertEqual(self.module.kv_get("forever"), {"a": 1})

    def test_legacy_iso_row_expired(self):
        self._insert_legacy("old_gone", -5)
        self.assertIsNone(self.module.kv_get("old_gone"))

    def test_legacy_iso_row_still_valid(self):
        self._insert_legacy("old_alive", 3600)
        self.assertEqual(self.module.kv_get("old_alive"), "v")


class StateKvTtlTests(_KvTtlCases, unittest.TestCase):
    module = state

    def _seed_mixed(self):
        with mock.patch.object(state, "datetime", _TwoHoursAgo):
            state.kv_set("new_gone", 1, ttl_seconds=60)
        state.kv_set("new_alive", 1, ttl_seconds=3600)
        state.kv_set("no_ttl", 1)
        self._insert_legacy("old_gone", -5)
        self._insert_legacy("old_alive", 3600)

    def _keys(self):
        return sorted(r[0] for r in self._raw("SELECT key FROM kv"))

    def test_kv_cleanup_removes_expired_both_formats(self):
        self._seed_mixed()
        state.kv_cleanup()
        self.assertEqual(self._keys(), ["new_alive", "no_ttl", "old_alive"])

    def test_maybe_cleanup_removes_expired_both_formats(self):
        self._seed_mixed()
        with mock.patch("random.random", return_value=0.0):
            state._maybe_cleanup()
        self.assertEqual(self._keys(), ["new_alive", "no_ttl", "old_alive"])

    def test_remove_bg_flag_expires(self):
        with mock.patch.object(state, "datetime", _TwoHoursAgo):
            state.remove_bg_set("U1")
            state.translate_set("U1", {"lang": "en"})
        self.assertFalse(state.remove_bg_get("U1"))
        self.assertIsNone(state.translate_get("U1"))


class TtsKvTtlTests(_KvTtlCases, unittest.TestCase):
    module = tts_store

    @unittest.skipUnless(hasattr(time, "tzset"), "需要 tzset")
    def test_ttl_uses_utc_not_local_time(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Taipei"
        time.tzset()
        try:
            tts_store.kv_set("tz", "v", ttl_seconds=3600)
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()
        (expires,) = self._raw("SELECT expires_at FROM kv WHERE key='tz'")[0]
        self.assertRegex(expires, SQLITE_FMT)
        stored = _real_datetime.strptime(expires, "%Y-%m-%d %H:%M:%S")
        diff = abs((stored - (_utcnow() + timedelta(seconds=3600))).total_seconds())
        self.assertLess(diff, 30, f"expires_at 不是 UTC：{expires}")


class _FixedClock(_real_datetime):
    """主機時鐘是 UTC 2026-11-29 17:30（= 台北 11-30 01:30）。"""

    _instant = _real_datetime(2026, 11, 29, 17, 30, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls._instant.replace(tzinfo=None)
        return cls._instant.astimezone(tz)

    @classmethod
    def utcnow(cls):
        return cls._instant.replace(tzinfo=None)


class CronTryMarkDoneTests(_TmpDbMixin, unittest.TestCase):
    module = tts_store

    def test_true_exactly_once_per_day_across_days(self):
        with self.assertNoLogs(level="WARNING"):
            self.assertTrue(tts_store.cron_try_mark_done("job", "2026-11-28"))
            self.assertFalse(tts_store.cron_try_mark_done("job", "2026-11-28"))
            self.assertTrue(tts_store.cron_try_mark_done("job", "2026-11-29"))
            self.assertFalse(tts_store.cron_try_mark_done("job", "2026-11-29"))
            self.assertTrue(tts_store.cron_try_mark_done("job", "2026-11-30"))
            self.assertFalse(tts_store.cron_try_mark_done("job", "2026-11-30"))
        self.assertTrue(tts_store.cron_is_done("job", "2026-11-30"))
        self.assertEqual(self._raw("SELECT COUNT(*) FROM cron_log")[0][0], 1)

    def test_tasks_are_independent(self):
        self.assertTrue(tts_store.cron_try_mark_done("a", "2026-11-29"))
        self.assertTrue(tts_store.cron_try_mark_done("b", "2026-11-29"))
        self.assertFalse(tts_store.cron_try_mark_done("a", "2026-11-29"))

    def test_after_cron_mark_done_same_day_is_false(self):
        tts_store.cron_mark_done("job", "2026-11-28")
        self.assertFalse(tts_store.cron_try_mark_done("job", "2026-11-28"))
        self.assertTrue(tts_store.cron_try_mark_done("job", "2026-11-29"))

    def test_concurrent_callers_only_one_wins(self):
        tts_store.cron_try_mark_done("race", "2026-11-28")  # 前一天的列已存在
        results = []
        barrier = threading.Barrier(8)

        def run():
            barrier.wait()
            results.append(tts_store.cron_try_mark_done("race", "2026-11-29"))

        threads = [threading.Thread(target=run) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(len(results), 8)
        self.assertEqual(results.count(True), 1)

    def test_default_date_is_taipei(self):
        with mock.patch.object(tts_store, "datetime", _FixedClock):
            self.assertTrue(tts_store.cron_try_mark_done("tw"))
            self.assertFalse(tts_store.cron_try_mark_done("tw"))
            self.assertTrue(tts_store.cron_is_done("tw"))
            tts_store.cron_mark_done("tw2")
        self.assertTrue(tts_store.cron_is_done("tw", "2026-11-30"))
        self.assertFalse(tts_store.cron_is_done("tw", "2026-11-29"))
        self.assertTrue(tts_store.cron_is_done("tw2", "2026-11-30"))


class EmptyDbPathEnvTests(unittest.TestCase):
    def _run(self, code, env_extra):
        with tempfile.TemporaryDirectory() as cwd:
            env = {k: v for k, v in os.environ.items() if k not in ("STATE_DB_PATH", "TTS_DB_PATH")}
            env.update(env_extra)
            env["PYTHONPATH"] = SCRIPTS
            proc = subprocess.run(
                [sys.executable, "-W", "ignore", "-c", code],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip().splitlines()

    def test_state_db_path_empty_falls_back(self):
        code = (
            "import os, state\n"
            "print(state.DB_PATH)\n"
            "state.kv_set('k', 'v')\n"
            "print(state.kv_get('k'))\n"
            "print(os.path.exists('./data/bot_state.db'))\n"
        )
        for empty in ("", "   "):
            with self.subTest(value=repr(empty)):
                self.assertEqual(
                    self._run(code, {"STATE_DB_PATH": empty}),
                    ["./data/bot_state.db", "v", "True"],
                )

    def test_tts_db_path_empty_falls_back(self):
        code = (
            "import os, tts_store\n"
            "print(tts_store.DB_PATH)\n"
            "print(tts_store.cron_try_mark_done('j', '2026-11-29'))\n"
            "print(tts_store.cron_is_done('j', '2026-11-29'))\n"
            "print(os.path.exists('./data/tts_store.db'))\n"
        )
        for empty in ("", "   "):
            with self.subTest(value=repr(empty)):
                self.assertEqual(
                    self._run(code, {"TTS_DB_PATH": empty}),
                    ["./data/tts_store.db", "True", "True", "True"],
                )

    def test_explicit_path_still_respected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "x.db")
            out = self._run("import state; print(state.DB_PATH)", {"STATE_DB_PATH": p})
            self.assertEqual(out, [p])


if __name__ == "__main__":
    unittest.main()

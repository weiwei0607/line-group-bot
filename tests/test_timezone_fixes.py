"""時區修復測試：主機是 UTC，群組在台北（UTC+8）。

時鐘一律 mock 在固定時刻，涵蓋 UTC 換日與台北午夜的兩側，不依賴真實日期。
"""
import datetime as _dt
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, SCRIPTS)
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_tz_state.db"))
os.environ.setdefault("TTS_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_tz_tts.db"))

UTC = _dt.timezone.utc
TW = _dt.timezone(_dt.timedelta(hours=8))


def fake_clock(utc_instant: _dt.datetime):
    """回傳 (FakeDatetime, FakeDate)：模擬時區為 UTC 的主機停在 utc_instant。"""
    holder = {"now": utc_instant}

    class FakeDatetime(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            n = holder["now"]
            if tz is None:
                return n.replace(tzinfo=None)  # 主機本地時間＝UTC
            return n.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return holder["now"].replace(tzinfo=None)

    class FakeDate(_dt.date):
        @classmethod
        def today(cls):
            return holder["now"].date()

    return FakeDatetime, FakeDate, holder


def utc(*a):
    return _dt.datetime(*a, tzinfo=UTC)


# ─── festivals ────────────────────────────────────────────

class FestivalTodayTest(unittest.TestCase):
    def _festival_at(self, instant):
        import festivals
        FakeDatetime, FakeDate, _ = fake_clock(instant)
        fake_mod = types.SimpleNamespace(
            date=FakeDate, datetime=FakeDatetime,
            timedelta=_dt.timedelta, timezone=_dt.timezone,
        )
        with mock.patch.object(festivals, "datetime", fake_mod):
            return festivals.get_festival()

    def test_new_year_morning_taipei_before_utc_rolls_over(self):
        # 2027-01-01 01:00 台北 = 2026-12-31 17:00 UTC：台北已經是元旦
        self.assertEqual(self._festival_at(utc(2026, 12, 31, 17, 0)), "元旦")

    def test_dec_24_late_evening_taipei_is_not_yet_dec_25(self):
        # 2026-12-24 23:30 台北 = 15:30 UTC
        self.assertIsNone(self._festival_at(utc(2026, 12, 24, 15, 30)))

    def test_dec_25_after_utc_midnight_is_still_dec_25_taipei(self):
        # 2026-12-26 07:00 台北 = 2026-12-25 23:00 UTC：台北已是 12/26，不是行憲紀念日
        self.assertIsNone(self._festival_at(utc(2026, 12, 25, 23, 0)))
        # 2026-12-25 08:30 台北 = 2026-12-25 00:30 UTC
        self.assertEqual(self._festival_at(utc(2026, 12, 25, 0, 30)), "行憲紀念日")

    def test_explicit_date_unchanged(self):
        import festivals
        self.assertEqual(festivals.get_festival(_dt.date(2026, 1, 1)), "元旦")


# ─── tts_store webhook 去重 ───────────────────────────────

class WebhookDedupTest(unittest.TestCase):
    def setUp(self):
        import tts_store
        self.tts = tts_store
        with tts_store._conn() as c:
            c.execute("DELETE FROM webhook_dedup")
            c.commit()

    def _patched(self, instant):
        FakeDatetime, _, holder = fake_clock(instant)
        return mock.patch.object(self.tts, "datetime", FakeDatetime), holder

    def test_redelivery_within_ttl_is_detected(self):
        # 2026-12-07 03:00 台北 = 2026-12-06 19:00 UTC
        p, holder = self._patched(utc(2026, 12, 6, 19, 0))
        with p, mock.patch("random.random", return_value=1.0):
            self.assertFalse(self.tts.webhook_seen("evt-1"))
            holder["now"] += _dt.timedelta(seconds=30)
            self.assertTrue(self.tts.webhook_seen("evt-1"))

    def test_redelivery_across_utc_midnight(self):
        # 23:59 UTC → 00:01 UTC（台北 07:59 → 08:01）
        p, holder = self._patched(utc(2026, 12, 6, 23, 59))
        with p, mock.patch("random.random", return_value=1.0):
            self.assertFalse(self.tts.webhook_seen("evt-2"))
            holder["now"] += _dt.timedelta(minutes=2)
            self.assertTrue(self.tts.webhook_seen("evt-2"))

    def test_redelivery_across_taipei_midnight(self):
        # 2026-12-06 23:59 台北 = 15:59 UTC → 00:01 台北
        p, holder = self._patched(utc(2026, 12, 6, 15, 59))
        with p, mock.patch("random.random", return_value=1.0):
            self.assertFalse(self.tts.webhook_seen("evt-3"))
            holder["now"] += _dt.timedelta(minutes=2)
            self.assertTrue(self.tts.webhook_seen("evt-3"))

    def test_after_ttl_is_processed_again(self):
        p, holder = self._patched(utc(2026, 12, 6, 19, 0))
        with p, mock.patch("random.random", return_value=1.0):
            self.assertFalse(self.tts.webhook_seen("evt-4", ttl_seconds=300))
            holder["now"] += _dt.timedelta(seconds=301)
            self.assertFalse(self.tts.webhook_seen("evt-4", ttl_seconds=300))

    def test_cleanup_keeps_fresh_rows(self):
        p, holder = self._patched(utc(2026, 12, 6, 19, 0))
        with p, mock.patch("random.random", return_value=1.0):
            self.tts.webhook_seen("evt-5")
            holder["now"] += _dt.timedelta(seconds=60)
            self.tts.webhook_cleanup(ttl_seconds=600)
            with self.tts._conn() as c:
                n = c.execute("SELECT COUNT(*) FROM webhook_dedup WHERE dedup_key='evt-5'").fetchone()[0]
            self.assertEqual(n, 1)
            holder["now"] += _dt.timedelta(seconds=600)
            self.tts.webhook_cleanup(ttl_seconds=600)
            with self.tts._conn() as c:
                n = c.execute("SELECT COUNT(*) FROM webhook_dedup WHERE dedup_key='evt-5'").fetchone()[0]
            self.assertEqual(n, 0)


# ─── 提醒日期解析（handlers/todos.py）──────────────────────

class ReminderDateTest(unittest.TestCase):
    def _parse(self, instant, s):
        from handlers import todos
        FakeDatetime, _, _ = fake_clock(instant)
        with mock.patch.object(todos, "datetime", FakeDatetime):
            return todos._parse_reminder_date(s)

    def test_tomorrow_at_0030_taipei(self):
        # 2026-12-07 00:30 台北 = 2026-12-06 16:30 UTC
        self.assertEqual(self._parse(utc(2026, 12, 6, 16, 30), "明天"), "2026-12-08")
        self.assertEqual(self._parse(utc(2026, 12, 6, 16, 30), "今天"), "2026-12-07")

    def test_tomorrow_at_2330_taipei(self):
        # 2026-12-06 23:30 台北 = 15:30 UTC
        self.assertEqual(self._parse(utc(2026, 12, 6, 15, 30), "明天"), "2026-12-07")

    def test_dec_31_rollover(self):
        # 2026-12-31 23:30 台北
        inst = utc(2026, 12, 31, 15, 30)
        self.assertEqual(self._parse(inst, "明天"), "2027-01-01")
        self.assertEqual(self._parse(inst, "1/1"), "2027-01-01")
        self.assertEqual(self._parse(inst, "12/31"), "2026-12-31")

    def test_past_date_without_year_goes_to_next_year(self):
        # 2026-12-07 03:00 台北（UTC 還是 12/6）：12/6 已過 → 明年
        inst = utc(2026, 12, 6, 19, 0)
        self.assertEqual(self._parse(inst, "12/6"), "2027-12-06")
        self.assertEqual(self._parse(inst, "12/7"), "2026-12-07")

    def test_extract_date_with_time(self):
        from handlers import todos
        self.assertEqual(todos._extract_reminder("提醒我 12/5 晚上九點 倒垃圾"),
                         (None, "12/5", "晚上九點 倒垃圾"))


# ─── sent_messages 時間戳退路 ─────────────────────────────

class SentMessagesNowTest(unittest.TestCase):
    def test_fallback_timestamp_is_taipei(self):
        import sent_messages
        FakeDatetime, _, _ = fake_clock(utc(2026, 12, 6, 19, 0))
        with mock.patch.object(sent_messages, "_ms", side_effect=RuntimeError("x")), \
                mock.patch.object(sent_messages, "datetime", FakeDatetime, create=True):
            self.assertEqual(sent_messages._now(), "2026-12-07 03:00")


if __name__ == "__main__":
    unittest.main()

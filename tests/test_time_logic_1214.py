"""12/14：早安晚上才送、聊天脈絡沒有時間、記憶拿到幾個月前的舊資料。
全部用 mock，不碰 LINE、Sheets、LLM。
執行：cd line-group-bot && python3 -m pytest -q tests/test_time_logic_1214.py
"""
import datetime as _dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_1214.db"))

import goal_tracker  # noqa: E402
import memory_store as ms  # noqa: E402
import weather  # noqa: E402
from goal_tracker import TW_TZ  # noqa: E402

UTC = _dt.timezone.utc


def tw(y, mo, d, h, mi=0):
    return _dt.datetime(y, mo, d, h, mi, tzinfo=TW_TZ)


class FakeSettings:
    def __init__(self):
        self.data = {}

    def get(self, key, default=None, strict=False):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        return True


class MorningGuardTests(unittest.TestCase):
    def setUp(self):
        self.settings = FakeSettings()
        self.sent = []
        patches = [
            mock.patch.object(goal_tracker, "get_setting", side_effect=self.settings.get),
            mock.patch.object(goal_tracker, "set_setting", side_effect=self.settings.set),
            mock.patch.object(weather, "send_morning_greeting", side_effect=lambda now=None: self.sent.append(now)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_late_github_runs_from_real_incident_are_skipped(self):
        # 12/12 12:29:47Z（台北 20:29）、12/13 10:19:33Z（台北 18:19）：GitHub 延遲後才打 /daily_push
        for instant in (_dt.datetime(2026, 12, 12, 12, 29, 47, tzinfo=UTC),
                        _dt.datetime(2026, 12, 13, 10, 19, 33, tzinfo=UTC)):
            self.assertEqual(weather.run_morning_greeting(instant), "skipped")
        self.assertEqual(self.sent, [])

    def test_on_time_utc_2350_is_taipei_0750_and_sends(self):
        instant = _dt.datetime(2026, 12, 13, 23, 50, tzinfo=UTC)
        self.assertEqual(weather.run_morning_greeting(instant), "sent")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0].astimezone(TW_TZ).date(), _dt.date(2026, 12, 14))
        self.assertEqual(self.settings.data[weather.MORNING_MARKER_KEY], "2026-12-14")

    def test_second_call_same_day_does_not_resend(self):
        self.assertEqual(weather.run_morning_greeting(tw(2026, 12, 14, 7, 50)), "sent")
        self.assertEqual(weather.run_morning_greeting(tw(2026, 12, 14, 9, 10)), "already")
        self.assertEqual(len(self.sent), 1)
        # 隔天照常
        self.assertEqual(weather.run_morning_greeting(tw(2026, 12, 15, 7, 50)), "sent")

    def test_window_edges(self):
        self.assertFalse(weather.morning_window_ok(tw(2026, 12, 14, 0, 30)))
        self.assertFalse(weather.morning_window_ok(tw(2026, 12, 14, 4, 59)))
        self.assertTrue(weather.morning_window_ok(tw(2026, 12, 14, 5, 0)))
        self.assertTrue(weather.morning_window_ok(tw(2026, 12, 14, 10, 59)))
        self.assertFalse(weather.morning_window_ok(tw(2026, 12, 14, 11, 0)))
        # naive 一律當台北
        self.assertTrue(weather.morning_window_ok(_dt.datetime(2026, 12, 14, 8, 0)))

    def test_marker_unreadable_does_not_send(self):
        with mock.patch.object(goal_tracker, "get_setting",
                               side_effect=goal_tracker.SheetsUnavailable("down")):
            with self.assertRaises(goal_tracker.SheetsUnavailable):
                weather.run_morning_greeting(tw(2026, 12, 14, 8, 0))
        self.assertEqual(self.sent, [])


class ManualGreetingAdaptsToTimeTests(unittest.TestCase):
    """!測試早安 不經過時段保護；晚上按的話不能寫早安。"""

    def _prompt_at(self, now):
        with mock.patch.object(weather, "_fetch_weather_for_greeting", return_value=""), \
                mock.patch.object(weather, "_fetch_birthdays_for_greeting", return_value=[]), \
                mock.patch("festivals.get_festival", return_value=None), \
                mock.patch.object(weather, "call_gemini", return_value=None) as cg, \
                mock.patch.object(weather, "push_to_group") as push:
            weather.send_morning_greeting(now)
        return cg.call_args[0][0], push.call_args[0][0]

    def test_evening_prompt_forbids_good_morning(self):
        prompt, fallback = self._prompt_at(tw(2026, 12, 12, 20, 29))
        self.assertIn("不准說早安", prompt)
        self.assertIn("晚上", prompt)
        self.assertNotIn("早安", fallback)

    def test_morning_prompt_is_morning(self):
        prompt, fallback = self._prompt_at(tw(2026, 12, 14, 7, 50))
        self.assertIn("早安問候", prompt)
        self.assertIn("12月14日 週一", prompt)
        self.assertIn("早安", fallback)


class DailyPushEndpointTests(unittest.TestCase):
    def setUp(self):
        import line_webhook
        self.c = line_webhook.app.test_client()

    def test_outside_window_returns_200_skipped(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": "s3"}), \
                mock.patch.object(weather, "run_morning_greeting", return_value="skipped"):
            r = self.c.post("/daily_push", headers={"Authorization": "Bearer s3"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_data(as_text=True), "skipped")

    def test_marker_unreadable_returns_503(self):
        with mock.patch.dict(os.environ, {"CRON_SECRET": "s3"}), \
                mock.patch.object(weather, "run_morning_greeting",
                                  side_effect=goal_tracker.SheetsUnavailable("down")):
            r = self.c.post("/daily_push", headers={"Authorization": "Bearer s3"})
        self.assertEqual(r.status_code, 503)


class ChatContextHasTimeTests(unittest.TestCase):
    def test_lines_carry_taipei_time(self):
        out = ms._fmt([("甲", "明天去吃火鍋", "2026-12-11 21:03"), ("乙", "好", "2026/12/14 下午 1:05:00")])
        self.assertIn("[12/11 21:03] 甲：明天去吃火鍋", out)
        self.assertIn("[12/14 13:05] 乙：好", out)

    def test_unparseable_time_is_dropped_not_crash(self):
        self.assertEqual(ms._fmt([("甲", "嗨", "t")]), "甲：嗨")
        self.assertEqual(ms._fmt([("甲", "嗨")]), "甲：嗨")

    def test_compact_prompt_asks_for_absolute_dates(self):
        p = ms._build_prompt("", [("甲", "明天聚餐", "2026-12-13 20:00")])
        self.assertIn("[12/13 20:00] 甲：明天聚餐", p)
        self.assertIn("換成實際日期", p)


class MemoriesAreRecentByDateTests(unittest.TestCase):
    def test_old_rows_are_dropped_even_if_last(self):
        now = tw(2026, 12, 14, 12)
        pairs = [
            ("2026-08-01", "八月的近況"),
            ("2026/11/30", "十五天前"),
            ("2026-12-01", "第 14 天"),
            (46368, "序號格式 2026-12-12"),
            ("亂寫", "認不得的日期"),
            ("2026-12-13", ""),
        ]
        got = goal_tracker._recent_dated(pairs, 14, now=now)
        self.assertEqual(got, [("2026-12-01", "第 14 天"), ("2026-12-12", "序號格式 2026-12-12")])


class MentionSystemPromptTests(unittest.TestCase):
    def test_rules_about_timestamps_and_focus(self):
        import api_helpers
        s = api_helpers._MENTION_SYSTEM
        self.assertIn("[月/日 時:分]", s)
        self.assertIn("先回答最後", s)


if __name__ == "__main__":
    unittest.main()


class RoleColumnTests(unittest.TestCase):
    """聊天記錄 D 欄＝角色：舊列不動、讀成 user；D1 沒表頭才補；bot 回覆寫成 bot。"""

    def setUp(self):
        # 舊資料只有 A:C，沒有表頭 D1
        self.rows = [["time", "member", "msg"],
                     ["2026-12-13 20:00", "甲", "明天吃火鍋"],
                     ["2026-12-14 09:00", "乙", "好啊"]]
        self.original = [list(r) for r in self.rows]
        self.updates = []

        def get(rng):
            tab, a = rng.split("!")
            if a == "D1":
                return [[self.rows[0][3]]] if len(self.rows[0]) > 3 else []
            start = int(a.split(":")[0][1:])
            return [r for r in self.rows[start - 1:]]

        def update(rng, values):
            self.updates.append((rng, values))
            if rng.endswith("!D1"):
                while len(self.rows[0]) < 4:
                    self.rows[0].append("")
                self.rows[0][3] = values[0][0]

        self.appended = []

        def request(method, url, **kw):
            self.appended.append((url, kw["json"]["values"]))
            self.rows.append(list(kw["json"]["values"][0]))
            return {}

        for p in (mock.patch.object(ms, "_values_get", side_effect=get),
                  mock.patch.object(ms, "_values_update", side_effect=update),
                  mock.patch.object(ms, "_request", side_effect=request),
                  mock.patch.object(ms, "_sheet_id", return_value="SHEET"),
                  mock.patch.object(ms, "_now_str", return_value="2026-12-14 10:00"),
                  mock.patch.dict(ms._role_header, {"checked": False})):
            p.start()
            self.addCleanup(p.stop)

    def test_old_rows_without_d_read_as_user(self):
        rows, _ = ms._fetch_rows(1)
        self.assertEqual([r[4] for r in rows], ["user", "user"])
        self.assertNotIn("小棉襖（你）", ms._fmt([(n, m, t, r) for _, n, m, t, r in rows]))

    def test_header_added_once_and_old_rows_untouched(self):
        ms._append_log("甲", "嗨")
        ms.log_bot_reply("哈囉，我記得你說要吃火鍋")
        self.assertEqual([u[0] for u in self.updates], ["聊天記錄!D1"])  # 只補 D1，只補一次
        self.assertEqual(self.rows[0], ["time", "member", "msg", "角色"])
        self.assertEqual(self.rows[1:3], self.original[1:3])            # 舊列一字未改
        self.assertTrue(all("A:D:append" in u for u, _ in self.appended))
        self.assertEqual(self.appended[0][1][0][3], "user")
        self.assertEqual(self.appended[1][1][0][1:], ["小棉襖", "哈囉，我記得你說要吃火鍋", "bot"])

    def test_existing_header_not_overwritten(self):
        self.rows[0] = ["time", "member", "msg", "自訂"]
        ms._append_log("甲", "嗨")
        self.assertEqual(self.updates, [])
        self.assertEqual(self.rows[0][3], "自訂")

    def test_bot_lines_marked_in_context(self):
        ms.log_bot_reply("我是小棉襖的回覆")
        rows, _ = ms._fetch_rows(1)
        out = ms._fmt([(n, m, t, r) for _, n, m, t, r in rows])
        self.assertIn("小棉襖（你）：我是小棉襖的回覆", out)
        self.assertIn("甲：明天吃火鍋", out)

    def test_unknown_role_value_treated_as_user(self):
        self.assertEqual(ms._role_of(["t", "甲", "x", "BOT "]), "bot")
        self.assertEqual(ms._role_of(["t", "甲", "x", "亂填"]), "user")
        self.assertEqual(ms._role_of(["t", "甲", "x", ""]), "user")


class SummaryReadersSkipBotRowsTests(unittest.TestCase):
    def test_today_and_week_logs_exclude_bot(self):
        rows = [["time", "member", "msg", "角色"],
                ["2026-12-14 09:00", "甲", "早", ""],
                ["2026-12-14 09:01", "小棉襖", "早安呀", "bot"],
                ["2026-12-14 09:02", "乙", "嗨"]]
        with mock.patch.object(goal_tracker, "GOAL_SHEET_ID", "S"), \
                mock.patch.object(goal_tracker, "_get_token", return_value="t"), \
                mock.patch.object(goal_tracker, "_sheets_get", return_value=rows), \
                mock.patch.object(goal_tracker, "_now", return_value=tw(2026, 12, 14, 12)):
            self.assertEqual(goal_tracker.get_today_chat_logs(), [("甲", "早"), ("乙", "嗨")])
            self.assertEqual(goal_tracker.get_week_chat_logs(), [("甲", "早"), ("乙", "嗨")])


class MentionDropsStaleMemoryTabsTests(unittest.TestCase):
    def test_memory_tabs_not_read(self):
        import api_helpers
        with mock.patch.object(api_helpers, "pre_llm_guard", return_value=None), \
                mock.patch.object(api_helpers, "get_memories") as gm, \
                mock.patch.object(api_helpers, "get_personal_memories") as pm, \
                mock.patch.object(api_helpers, "build_memory_context", return_value=""), \
                mock.patch.object(api_helpers, "call_ai", return_value="ok") as ai:
            self.assertEqual(api_helpers.handle_mention("你好", member="甲"), "ok")
        gm.assert_not_called()
        pm.assert_not_called()
        self.assertNotIn("個人記憶", ai.call_args[0][0])

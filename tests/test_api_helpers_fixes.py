"""2026-11-24 稽核 api-helpers 區的修復測試。全部用 mock，不打任何外部 API。
執行：cd line-group-bot && python3 -W ignore -m pytest -q tests/test_api_helpers_fixes.py
"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", "/tmp/_test_state.db")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import utils  # noqa: E402
import api_helpers  # noqa: E402
from shared import security  # noqa: E402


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


# ─── 1. @小棉襖 prompt 預算 ───────────────────────────────

class MentionBudgetTests(unittest.TestCase):
    Q = "我下週三要帶什麼去野餐"

    def _big_context(self):
        summary = "• " + "摘要內容" * 370
        tail = "\n".join(f"毛毛：第{i:02d}句{'今天晚餐吃什麼好呢想不到' * 5}" for i in range(40))
        recent = "【較早的對話摘要】\n" + summary + "\n\n【最近聊天記錄】\n" + tail
        gm = [(f"2026-11-{d:02d}", "\n".join("• " + "群組今天聊了旅行計畫與晚餐" * 3 for _ in range(6)))
              for d in range(9, 23)]
        pm = [(f"2026-11-{d:02d}", "\n".join("• " + "毛毛最近工作很忙想休假" * 2 for _ in range(3)))
              for d in range(9, 23)]
        return recent, gm, pm

    def _run(self, text, recent="", gm=(), pm=(), quoted=None, member="毛毛"):
        with mock.patch.object(api_helpers, "get_memories", return_value=list(gm)), \
                mock.patch.object(api_helpers, "get_personal_memories", return_value=list(pm)), \
                mock.patch.object(api_helpers, "build_memory_context", return_value=recent), \
                mock.patch.object(api_helpers, "call_ai", return_value="好喔") as ai:
            api_helpers.handle_mention(text, member=member, quoted=quoted)
        return ai.call_args.args[0]

    def _survives_sanitize(self, prompt):
        """Groq 路徑直接送 prompt；Gemini fallback 會先把 system 接在前面。兩條都不能被截。"""
        self.assertNotIn("[truncated]", security.sanitize_input(prompt))
        self.assertNotIn("[truncated]",
                         security.sanitize_input(f"{api_helpers._MENTION_SYSTEM}\n\n{prompt}"))

    def test_question_survives_when_context_is_huge(self):
        recent, gm, pm = self._big_context()
        prompt = self._run(self.Q, recent, gm, pm, quoted="上次說好要去大安森林公園")
        self._survives_sanitize(prompt)
        self.assertRegex(prompt, r"^【今天】\d{4}年\d{1,2}月\d{1,2}日 星期")
        self.assertIn("回覆你之前說的這句：「上次說好要去大安森林公園」", prompt)
        self.assertTrue(prompt.endswith(f"他說：「{self.Q}」\n請結合上面的對話脈絡回應。"))

    def test_trims_oldest_first_and_keeps_newest(self):
        recent, gm, pm = self._big_context()
        prompt = self._run(self.Q, recent, gm, pm)
        # 最近原文最重要：40 句都在
        self.assertIn("第00句", prompt)
        self.assertIn("第39句", prompt)
        # 群組記憶放不下時丟最舊的那幾天，最新的留著
        self.assertIn("[2026-11-22]", prompt)
        self.assertNotIn("[2026-11-09] • 群組", prompt)
        # 丟掉的是整天，不會留半截
        self.assertNotIn("...[truncated]", prompt)

    def test_only_recent_chat_too_long_drops_oldest_lines(self):
        tail = "\n".join(f"毛毛：第{i:03d}句{'哈' * 95}" for i in range(120))
        recent = "【較早的對話摘要】\n• 舊摘要\n\n【最近聊天記錄】\n" + tail
        prompt = self._run(self.Q, recent)
        self._survives_sanitize(prompt)
        self.assertIn("第119句", prompt)
        self.assertNotIn("第000句", prompt)
        self.assertIn(f"他說：「{self.Q}」", prompt)

    def test_small_context_prompt_unchanged(self):
        prompt = self._run("聊聊", "【摘要】x", [("2026-11-20", "g")], [("2026-11-21", "p")], quoted="q")
        today = utils.today_line()
        self.assertEqual(
            prompt,
            f"【今天】{today}\n\n【摘要】x\n\n"
            "【群組近況（舊資料，僅供參考）】\n[2026-11-20] g\n\n"
            "【毛毛 的個人記憶（舊資料，僅供參考）】\n[2026-11-21] p\n\n"
            "傳訊息的是 毛毛，使用者在回覆你之前說的這句：「q」\n"
            "他說：「聊聊」\n請結合上面的對話脈絡回應。",
        )

    def test_very_long_quote_is_cut_not_the_question(self):
        recent, gm, pm = self._big_context()
        long_q = "問" * 4000 + "結尾問題"
        prompt = self._run(long_q, recent, gm, pm, quoted="引" * 5000)
        self._survives_sanitize(prompt)
        self.assertIn(long_q, prompt)
        self.assertIn("回覆你之前說的這句：「引引", prompt)

    def test_budget_matches_sanitize_limit(self):
        # shared/security.py 的上限若改了，這裡要跟著改
        self.assertEqual(api_helpers._MENTION_PROMPT_MAX, security._MAX_PROMPT_LEN)


# ─── 2. pre_llm_guard 攔太寬 ──────────────────────────────

class GuardCounterExampleTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 23, 12, 0, tzinfo=utils.TW_TZ)

    def g(self, text):
        with mock.patch.object(api_helpers, "fetch_news", return_value="NEWS"):
            return api_helpers.pre_llm_guard(text, now=self.NOW)

    def test_other_dates_are_not_answered_with_today(self):
        for t in ("毛毛生日是幾號", "我們下禮拜幾聚餐比較好",
                  "你覺得尾牙辦幾號大家比較有空", "今天毛毛生日是幾號",
                  "幫我想明天的日期怎麼排"):
            self.assertIsNone(self.g(t), t)
        # 能算出來的日子由程式回答那一天（不是回今天，也不丟給 LLM 編）
        for t, want in (("聖誕節是星期幾", "聖誕節是 2026年12月25日 星期五"),
                        ("小棉襖 聖誕節是星期幾", "聖誕節是 2026年12月25日 星期五"),
                        ("明天星期幾", "明天是 2026年11月24日 星期二")):
            self.assertTrue(self.g(t).startswith(want), (t, self.g(t)))

    def test_today_date_questions_still_answered(self):
        for t in ("今天幾號", "今天是幾號？", "今天星期幾", "今天到底禮拜幾啊", "今日幾月幾號",
                  "現在是幾月幾日", "今天的日期", "今天是11月幾號", "小棉襖今天週幾",
                  "星期幾", "幾號？", "小棉襖 今天是幾號", "@小棉襖 禮拜幾啊"):
            out = self.g(t)
            self.assertIsNotNone(out, t)
            self.assertIn("2026年11月23日 星期一", out, t)

    def test_festival_guard_ignores_lookalike_words(self):
        for t in ("今天有什麼節目推薦", "今天是不是假裝很忙", "今天是不是要請假",
                  "今天有沒有節奏感"):
            self.assertIsNone(self.g(t), t)

    def test_festival_questions_still_answered(self):
        for t in ("今天是什麼節日", "今天有什麼節日", "今天是什麼節？", "今天是不是假日",
                  "今天有沒有放假", "今日節日"):
            out = self.g(t)
            self.assertIsNotNone(out, t)
            self.assertIn("節日", out, t)

    def test_live_guard_needs_a_price_or_score_question(self):
        for t in ("太后買了幾張股票", "太后買了多少股票", "我今年想學買股票你覺得呢"):
            self.assertIsNone(self.g(t), t)
        for t in ("台積電股價多少", "台積電股票多少", "奧本海默票房多少？", "今晚幾點開賽",
                  "美金匯率多少", "台積電股票漲了嗎"):
            out = self.g(t)
            self.assertIsNotNone(out, t)
            self.assertIn("查不到", out, t)


# ─── 2b. 今天以外的日期題：程式算，不給 LLM 編 ─────────────

class OtherDateGuardTests(unittest.TestCase):
    SUN = datetime.datetime(2026, 11, 29, 12, 0, tzinfo=utils.TW_TZ)   # 星期日
    WED = datetime.datetime(2026, 12, 2, 9, 30, tzinfo=utils.TW_TZ)    # 星期三
    LIVE = "即時資訊"

    # 審查列出的 17 句：main 會攔（但一律回今天），收緊後漏給 LLM
    COMPUTED_SUN = {
        "明天幾號": "明天是 2026年11月30日 星期一",
        "明天星期幾": "明天是 2026年11月30日 星期一",
        "昨天是幾號": "昨天是 2026年11月28日 星期六",
        "後天禮拜幾": "後天是 2026年12月1日 星期二",
        "今天應該是幾號": "今天是 2026年11月29日 星期日",
        "下週五是幾號": "下週五是 2026年12月4日 星期五",
        "下禮拜一是幾號": "下週一是 2026年11月30日 星期一",
        "這週六是幾號": "這週六是 2026年11月28日 星期六",
        "12/25是星期幾": "12/25是 2026年12月25日 星期五",
        "聖誕節是星期幾": "聖誕節是 2026年12月25日 星期五",
        "聖誕節是幾號": "聖誕節是 2026年12月25日 星期五",
        "跨年是星期幾": "跨年是 2026年12月31日 星期四",
        "月底是星期幾": "月底是 2026年11月30日 星期一",
        # 農曆：查 festivals.py 的對照表；今年的過了就連下一次一起給
        "端午節幾號": "端午節是 2026年6月19日 星期五（已經過了），下一次是 2027年6月9日 星期三",
        "過年是幾號": "春節是 2026年2月17日 星期二（已經過了），下一次是 2027年2月6日 星期六",
        "今年春節是幾月幾號": "春節是 2026年2月17日 星期二",
    }
    COMPUTED_WED = {
        "明天幾號": "明天是 2026年12月3日 星期四",
        "明天星期幾": "明天是 2026年12月3日 星期四",
        "昨天是幾號": "昨天是 2026年12月1日 星期二",
        "後天禮拜幾": "後天是 2026年12月4日 星期五",
        "今天應該是幾號": "今天是 2026年12月2日 星期三",
        "下週五是幾號": "下週五是 2026年12月11日 星期五",
        "下禮拜一是幾號": "下週一是 2026年12月7日 星期一",
        "這週六是幾號": "這週六是 2026年12月5日 星期六",
        "12/25是星期幾": "12/25是 2026年12月25日 星期五",
        "聖誕節是星期幾": "聖誕節是 2026年12月25日 星期五",
        "聖誕節是幾號": "聖誕節是 2026年12月25日 星期五",
        "跨年是星期幾": "跨年是 2026年12月31日 星期四",
        "月底是星期幾": "月底是 2026年12月31日 星期四",
        "端午節幾號": "端午節是 2026年6月19日 星期五（已經過了），下一次是 2027年6月9日 星期三",
        "過年是幾號": "春節是 2026年2月17日 星期二（已經過了），下一次是 2027年2月6日 星期六",
        "今年春節是幾月幾號": "春節是 2026年2月17日 星期二",
    }

    def g(self, text, now):
        with mock.patch.object(api_helpers, "fetch_news", return_value="NEWS"):
            return api_helpers.pre_llm_guard(text, now=now)

    def _check(self, table, now, today_str):
        for t, want in table.items():
            out = self.g(t, now)
            self.assertIsNotNone(out, t)
            self.assertTrue(out.startswith(want), (t, out))
            self.assertIn("📅", out, t)
            # 每一則都帶今天的日期當基準
            self.assertIn(today_str, out, t)

    def test_seventeen_review_sentences_on_a_sunday(self):
        self.assertEqual(len(self.COMPUTED_SUN), 16)
        self._check(self.COMPUTED_SUN, self.SUN, "今天是 2026年11月29日 星期日")
        self.assertIn(self.LIVE, self.g("今天樂透開幾號", self.SUN))

    def test_seventeen_review_sentences_mid_week(self):
        self.assertEqual(len(self.COMPUTED_WED), 16)
        self._check(self.COMPUTED_WED, self.WED, "今天是 2026年12月2日 星期三")
        self.assertIn(self.LIVE, self.g("今天樂透開幾號", self.WED))

    def test_lottery_numbers_are_live_info_not_a_date(self):
        for t in ("今天樂透開幾號", "威力彩開幾號", "大樂透號碼是多少"):
            out = self.g(t, self.SUN)
            self.assertIn(self.LIVE, out, t)
            self.assertNotIn("📅", out, t)

    def test_week_answers_state_the_week_convention(self):
        # 「這週六」在星期日問有兩種算法，所以回覆裡寫明一週從星期一算、是哪一週
        out = self.g("這週六是幾號", self.SUN)
        self.assertIn("11/23", out)
        self.assertIn("11/29", out)
        self.assertIn("星期一", out)
        self.assertTrue(self.g("星期五是幾號", self.SUN).startswith("最近的星期五是 2026年12月4日 星期五"))
        self.assertTrue(self.g("星期日是幾號", self.SUN).startswith("最近的星期日是 2026年11月29日 星期日"))
        self.assertTrue(self.g("上禮拜三是幾號", self.WED).startswith("上週三是 2026年11月25日 星期三"))
        self.assertTrue(self.g("下下週一是幾號", self.WED).startswith("下下週一是 2026年12月14日 星期一"))

    def test_more_computable_subjects(self):
        for t, want in (
            ("大後天是幾號", "大後天是 2026年12月2日 星期三"),
            ("前天星期幾", "前天是 2026年11月27日 星期五"),
            ("你知道明天星期幾嗎", "明天是 2026年11月30日 星期一"),
            ("@小棉襖 明天幾號？", "明天是 2026年11月30日 星期一"),
            ("12月25日是星期幾", "12/25是 2026年12月25日 星期五"),
            ("2027/1/1是星期幾", "1/1是 2027年1月1日 星期五"),
            ("明年12/25是禮拜幾", "12/25是 2027年12月25日 星期六"),
            ("1/1是星期幾", "1/1是 2026年1月1日 星期四（已經過了），下一次是 2027年1月1日 星期五"),
            ("元旦是星期幾", "元旦是 2026年1月1日 星期四（已經過了），下一次是 2027年1月1日 星期五"),
            ("明年國慶日是星期幾", "國慶日是 2027年10月10日 星期日"),
            ("情人節是幾號", "情人節是 2026年2月14日 星期六（已經過了），下一次是 2027年2月14日 星期日"),
            ("下個月底是幾號", "下個月底是 2026年12月31日 星期四"),
            ("明年中秋節是幾號", "中秋節是 2027年9月15日 星期三"),
            ("中秋節是哪一天", "中秋節是 2026年9月25日 星期五（已經過了），下一次是 2027年9月15日 星期三"),
            ("母親節是幾號", "母親節是 2026年5月10日 星期日（已經過了），下一次是 2027年5月9日 星期日"),
        ):
            out = self.g(t, self.SUN)
            self.assertIsNotNone(out, t)
            self.assertTrue(out.startswith(want), (t, out))

    def test_movable_dates_without_a_table_get_the_fixed_reply(self):
        # 對照表沒有的年份、沒有表的節氣／節日：不算、不給 LLM，回固定句
        for t, name in (("清明節是幾號", "清明節"), ("冬至是星期幾", "冬至"),
                        ("2040年中秋節是幾號", "中秋節"), ("去年端午節是幾號", "端午節")):
            out = self.g(t, self.SUN)
            self.assertIsNotNone(out, t)
            self.assertTrue(out.startswith("今天是 2026年11月29日 星期日"), (t, out))
            self.assertIn(name, out, t)
            self.assertIn("不敢亂猜", out, t)
            self.assertNotRegex(out.split("\n", 1)[1], r"\d+月\d+日", t)

    def test_fixed_reply_when_festival_table_cannot_be_loaded(self):
        with mock.patch.dict(sys.modules, {"festivals": None}):
            out = self.g("端午節幾號", self.SUN)
        self.assertTrue(out.startswith("今天是 2026年11月29日 星期日"), out)
        self.assertIn("不敢亂猜", out)

    def test_impossible_dates_are_not_invented(self):
        for t in ("2/30是星期幾", "13/1是星期幾"):
            self.assertIsNone(self.g(t, self.SUN), t)

    def test_chat_counter_examples_still_reach_the_llm(self):
        # 審查的 6 句閒聊 + 不是在跟 bot 要日曆事實的句子
        for now in (self.SUN, self.WED):
            for t in ("我買了幾張股票", "下禮拜幾聚餐", "你覺得我該買股票嗎", "今天毛毛生日是幾號",
                      "我們約幾號吃飯", "你喜歡星期幾",
                      "毛毛生日是幾號", "我們下禮拜幾聚餐比較好", "太后買了幾張股票",
                      "月底幾號發薪水", "聖誕節幾號要交換禮物", "過年我們約幾號回去",
                      "明天幾號的票比較便宜", "幫我想明天的日期怎麼排", "明天是星期一嗎",
                      "下週五我們約幾號", "我最討厭星期一"):
                self.assertIsNone(self.g(t, now), t)

    def test_today_questions_keep_the_original_reply(self):
        for t in ("今天幾號", "今天星期幾", "星期幾", "今天到底幾號了", "今天不知道是幾號了",
                  "今天好像是幾號來著"):
            self.assertEqual(self.g(t, self.SUN), "今天是 2026年11月29日 星期日（台北時間） 📅", t)


# ─── 3. smart_translate ───────────────────────────────────

class SmartTranslateTests(unittest.TestCase):
    """順序：快取 → Gemini（線上一直實際在用的路）→ Gemini 沒結果才試 RapidAPI → 都失敗回原文。"""

    def setUp(self):
        api_helpers._TRANSLATE_CACHE.clear()
        api_helpers._translate_down_until.clear()
        self.addCleanup(api_helpers._TRANSLATE_CACHE.clear)
        self.addCleanup(api_helpers._translate_down_until.clear)

    def test_gemini_success_never_calls_rapidapi(self):
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post") as post, \
                mock.patch.object(api_helpers.requests, "get") as get, \
                mock.patch.object(api_helpers, "call_gemini", return_value="土星有環") as gem:
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "土星有環")
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "土星有環")
        post.assert_not_called()
        get.assert_not_called()
        self.assertEqual(gem.call_count, 1)  # 第二次走快取

    def test_rapidapi_used_when_gemini_fails(self):
        ok = FakeResp(200, {"translatedTexts": ["土星有環"]})
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post", return_value=ok) as post, \
                mock.patch.object(api_helpers.requests, "get") as get, \
                mock.patch.object(api_helpers, "call_gemini", return_value=None) as gem:
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "土星有環")
            # 成功的翻譯進快取，第二次不再打任何 API
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "土星有環")
        # 以前這裡是 NameError（_RAPIDAPI_KEYS 沒被 import），key 從來沒送出去過
        self.assertEqual(post.call_args.kwargs["headers"]["x-rapidapi-key"], "rk-test")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(gem.call_count, 1)
        get.assert_not_called()

    def test_second_rapidapi_source_used_when_first_fails(self):
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post", return_value=FakeResp(403, {})), \
                mock.patch.object(api_helpers.requests, "get",
                                  return_value=FakeResp(200, {"translatedText": "土星"})) as get, \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            self.assertEqual(api_helpers.smart_translate("Saturn"), "土星")
        self.assertEqual(get.call_args.kwargs["headers"]["x-rapidapi-key"], "rk-test")

    def test_no_rapidapi_key_never_calls_rapidapi(self):
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", []), \
                mock.patch.object(api_helpers.requests, "post") as post, \
                mock.patch.object(api_helpers.requests, "get") as get, \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "Saturn has rings")
        post.assert_not_called()
        get.assert_not_called()

    def test_non_string_rapidapi_result_is_not_returned(self):
        weird = FakeResp(200, {"translations": [{"text": "土星"}]})
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post", return_value=weird), \
                mock.patch.object(api_helpers.requests, "get", return_value=FakeResp(410, {})), \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            self.assertEqual(api_helpers.smart_translate("Saturn"), "Saturn")
        self.assertEqual(api_helpers._TRANSLATE_CACHE, {})

    def test_failing_rapidapi_source_is_skipped_for_a_while(self):
        # Gemini 掛掉、RapidAPI 也壞掉時，不要每一句都再白等兩次
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post", return_value=FakeResp(403, {})) as post, \
                mock.patch.object(api_helpers.requests, "get", return_value=FakeResp(410, {})) as get, \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            self.assertEqual(api_helpers.smart_translate("one"), "one")
            self.assertEqual(api_helpers.smart_translate("two"), "two")
            self.assertEqual(post.call_count, 1)
            self.assertEqual(get.call_count, 1)
            # 冷卻時間過了會再試一次
            for k in api_helpers._translate_down_until:
                api_helpers._translate_down_until[k] = 0
            self.assertEqual(api_helpers.smart_translate("three"), "three")
            self.assertEqual(post.call_count, 2)
            self.assertEqual(get.call_count, 2)

    def test_everything_failing_returns_original_and_is_not_cached(self):
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post", side_effect=RuntimeError("boom")), \
                mock.patch.object(api_helpers.requests, "get", return_value=FakeResp(410, {})), \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "Saturn has rings")
        self.assertEqual(api_helpers._TRANSLATE_CACHE, {})
        # 以前失敗時會把英文原文快取一小時；現在 Gemini 恢復後下一次就翻得出來
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", []), \
                mock.patch.object(api_helpers, "call_gemini", return_value="土星有環") as gem:
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "土星有環")
            self.assertEqual(api_helpers.smart_translate("Saturn has rings"), "土星有環")
        self.assertEqual(gem.call_count, 1)  # 成功的才進快取

    def test_non_ascii_english_is_still_translated(self):
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", []), \
                mock.patch.object(api_helpers, "call_gemini", return_value="譯文") as gem:
            for t in ("Water boils at 100°C at sea level", "Café culture is big in Paris",
                      "It’s a good day to start something new"):
                self.assertEqual(api_helpers.smart_translate(t), "譯文", t)
        self.assertEqual(gem.call_count, 3)

    def test_chinese_text_is_returned_untouched(self):
        with mock.patch.object(api_helpers, "RAPIDAPI_KEYS", ["rk-test"]), \
                mock.patch.object(api_helpers.requests, "post") as post, \
                mock.patch.object(api_helpers, "call_gemini") as gem:
            for t in ("今天天氣很好", "iPhone 16 發表會今晚登場", "水的沸點是 100°C"):
                self.assertEqual(api_helpers.smart_translate(t), t)
        post.assert_not_called()
        gem.assert_not_called()


# ─── 4. 「意思：None」 ─────────────────────────────────────

class JapaneseMeaningFallbackTests(unittest.TestCase):
    D = {"word": "猫", "reading": "ねこ", "meanings_en": ["cat", "feline"], "jlpt": ["jlpt-n5"], "common": True}

    def test_fetch_jisho_falls_back_to_english(self):
        with mock.patch.object(api_helpers, "_jisho_lookup", return_value=dict(self.D)), \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            out = api_helpers.fetch_jisho("猫")
        self.assertNotIn("None", out)
        self.assertIn("意思：cat、feline", out)

    def test_fetch_daily_japanese_falls_back_to_english(self):
        with mock.patch.object(api_helpers, "_jisho_lookup", return_value=dict(self.D)), \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            out = api_helpers.fetch_daily_japanese()
        self.assertNotIn("None", out)
        self.assertIn("意思：cat、feline", out)

    def test_gemini_translation_still_used_when_available(self):
        with mock.patch.object(api_helpers, "_jisho_lookup", return_value=dict(self.D)), \
                mock.patch.object(api_helpers, "call_gemini", return_value="貓"):
            self.assertIn("意思：貓", api_helpers.fetch_jisho("猫"))
            self.assertIn("意思：貓", api_helpers.fetch_daily_japanese())


# ─── 5. 動漫語錄與 AI fallback 標示 ───────────────────────

class AnimeQuoteAndLabelTests(unittest.TestCase):
    def test_object_fields_print_names_not_dicts(self):
        body = {"status": "success", "data": {
            "content": "People die when they are killed.",
            "anime": {"id": 1, "name": "Fate/stay night", "altName": "FSN"},
            "character": {"id": 2, "name": "Shirou Emiya"}}}
        with mock.patch.object(api_helpers.requests, "get", return_value=FakeResp(200, body)), \
                mock.patch.object(api_helpers, "call_gemini", side_effect=AssertionError("不該用 AI")):
            out = api_helpers.fetch_anime_quote()
        self.assertEqual(out, "🌸 「People die when they are killed.」\n— Shirou Emiya《Fate/stay night》")

    def test_string_fields_still_work(self):
        out = api_helpers._parse_anime_quote({"quote": "Q", "character": "C", "anime": "A"})
        self.assertEqual(out, "🌸 「Q」\n— C《A》")
        self.assertEqual(api_helpers._parse_anime_quote({"content": "Q", "character": {"id": 1}, "anime": None}),
                         "🌸 「Q」")

    def test_anime_ai_fallback_is_labelled(self):
        with mock.patch.object(api_helpers.requests, "get", return_value=FakeResp(500, None)), \
                mock.patch.object(api_helpers, "call_gemini", return_value="🌸 「台詞」\n— 某角色《某作品》"):
            out = api_helpers.fetch_anime_quote()
        self.assertIn("🌸 「台詞」", out)
        self.assertIn("由 AI", out)
        with mock.patch.object(api_helpers.requests, "get", return_value=FakeResp(500, None)), \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            out = api_helpers.fetch_anime_quote()
        self.assertIn("暫時失靈", out)
        self.assertNotIn("由 AI", out)

    def test_daily_japanese_and_kanji_ai_fallbacks_are_labelled(self):
        with mock.patch.object(api_helpers, "_jisho_lookup", return_value=None), \
                mock.patch.object(api_helpers, "call_gemini", return_value="AI單字"):
            out = api_helpers.fetch_daily_japanese()
        self.assertIn("AI單字", out)
        self.assertIn("由 AI", out)
        with mock.patch.object(api_helpers, "_kanji_lookup", return_value=None), \
                mock.patch.object(api_helpers, "call_gemini", return_value="AI漢字"):
            out = api_helpers.fetch_daily_kanji()
        self.assertIn("AI漢字", out)
        self.assertIn("由 AI", out)
        with mock.patch.object(api_helpers, "_jisho_lookup", return_value=None), \
                mock.patch.object(api_helpers, "_kanji_lookup", return_value=None), \
                mock.patch.object(api_helpers, "call_gemini", return_value=None):
            self.assertEqual(api_helpers.fetch_daily_japanese(), "今日單字查詢失敗")
            self.assertEqual(api_helpers.fetch_daily_kanji(), "今日漢字查詢失敗")


# ─── 6. fetch_nutrition 欄位不是數字 ──────────────────────

class NutritionTests(unittest.TestCase):
    PREMIUM = "Only available for premium subscribers."

    def test_non_numeric_fields_do_not_raise(self):
        data = [{"name": "apple", "calories": self.PREMIUM, "serving_size_g": self.PREMIUM,
                 "fat_total_g": 0.2, "protein_g": self.PREMIUM}]
        with mock.patch.object(api_helpers, "_ninja", return_value=data):
            out = api_helpers.fetch_nutrition("apple")
        self.assertIn("apple", out)
        self.assertIn("脂肪 0g", out)
        self.assertNotIn("premium", out)
        self.assertIn("— 卡", out)

    def test_numeric_output_unchanged(self):
        data = [{"name": "apple", "calories": 52.1, "serving_size_g": 100.0,
                 "fat_total_g": 0.2, "protein_g": 0.3}]
        with mock.patch.object(api_helpers, "_ninja", return_value=data):
            out = api_helpers.fetch_nutrition("apple")
        self.assertEqual(out, "🔥 熱量查詢：apple\n\n• apple（100.0g）\n  52 卡　蛋白質 0g　脂肪 0g")

    def test_numeric_strings_and_none(self):
        data = [{"name": "rice", "calories": "130.4", "protein_g": None}, "junk"]
        with mock.patch.object(api_helpers, "_ninja", return_value=data):
            out = api_helpers.fetch_nutrition("rice")
        self.assertIn("130 卡", out)
        self.assertIn("蛋白質 —g", out)


if __name__ == "__main__":
    unittest.main()

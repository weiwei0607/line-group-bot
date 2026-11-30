"""dispatch / horoscope / games / quiz 稽核修復的測試。全部 mock，不打外部 API、不碰真實 Sheet。
執行：cd line-group-bot && python3 -W ignore -m pytest -q tests/test_dispatch_fixes.py
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
os.environ.setdefault("STATE_DB_PATH", os.path.join(tempfile.gettempdir(), "_test_state_dispatch.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")

import dispatch  # noqa: E402
import horoscope  # noqa: E402
from handlers import games, quiz  # noqa: E402


class DispatchBase(unittest.TestCase):
    """把 dispatch 用到的所有 fetch_*/handle_* 換成 mock（回傳自己的名字），確保不會打外部服務。"""

    def setUp(self):
        self.mocks = {}
        for name in dir(dispatch):
            if name.startswith(("fetch_", "handle_", "get_weather")):
                p = mock.patch.object(dispatch, name, return_value=name)
                self.mocks[name] = p.start()
        self.addCleanup(mock.patch.stopall)

    def called(self):
        return [n for n, m in self.mocks.items() if m.called]


# ── 1. 無錨點關鍵字不再搶走句子 ──────────────────────────
class TestKeywordsNotStolen(DispatchBase):
    def test_sentences_containing_keywords_fall_through(self):
        for t in (
            "打卡 今天跑步5公里，距離目標更近了",
            "提醒我 明天 帶貓貓打疫苗",
            "設目標：每天講一個笑話 / 運動",
            "找影片 貓貓",
            "你覺得人跟人之間的距離是什麼",
            "摘要 兩地距離約300公里，這是倒數第二站",
            "昨天看到一隻狗狗好可愛",
            "記事 冷知識 章魚有三顆心臟",
            "說 笑話",
            "投票 晚餐 熊貓 狐狸",
            "提醒我 明天 看NASA直播",
            "翻 英文 梗圖",
            "提醒我 明天 去占卜",
            "改寫 今天誰請客",
            "打卡 看了動漫圖鑑",
            "提醒我 後天 搖骰子決定",
            "記事 電影台詞 我會回來的",
            "打卡 還有幾天就放假了",
            "https://example.com/chuck/norris",
        ):
            self.assertEqual(dispatch.try_dispatch(t), (None, None), t)
            self.assertEqual(self.called(), [], t)

    def test_commands_still_dispatch(self):
        cases = {
            "貓貓": "fetch_cat_image", "來隻貓": "fetch_cat_image", "來隻貓貓": "fetch_cat_image",
            "小棉襖 貓貓": "fetch_cat_image", "貓貓！": "fetch_cat_image",
            "狗狗": "fetch_dog_image", "狐狸": "fetch_fox_image", "柴柴": "fetch_shiba_image",
            "熊貓": "fetch_animal_image", "無尾熊": "fetch_animal_image", "浣熊": "fetch_animal_image",
            "今日宇宙": "fetch_nasa_apod", "NASA": "fetch_nasa_apod",
            "笑話": "handle_joke", "冷笑話": "handle_joke", "講個笑話": "handle_joke",
            "來個冷笑話": "handle_joke",
            "冷知識": "handle_fun_fact",
            "倒數 6/15": "handle_countdown", "倒數": "handle_countdown",
            "距離12/25還有幾天": "handle_countdown", "還有幾天": "handle_countdown",
            "6/15還有幾天": "handle_countdown",
            "誰請客": "handle_who_pays", "今天誰請客": "handle_who_pays", "誰買單": "handle_who_pays",
            "搖骰子": "handle_dice", "擲骰子": "handle_dice", "搖3顆骰子": "handle_dice",
            "隨機梗圖": "fetch_meme", "梗圖": "fetch_meme",
            "動漫圖": "fetch_waifu", "來張動漫圖": "fetch_waifu",
            "諾里斯": "fetch_chuck_norris", "激勵名言": "fetch_quotable",
            "抽寶可夢": "fetch_random_pokemon", "推薦電影": "fetch_random_movie",
            "電影台詞": "fetch_movie_quote", "動漫語錄": "fetch_anime_quote",
            "川普語錄": "fetch_trump_quote", "抽題目": "fetch_trivia",
            "占卜": "handle_fortune",
            "今日運勢": "handle_fortune", "運勢": "handle_fortune",
        }
        for t, fn in cases.items():
            for m in self.mocks.values():
                m.reset_mock()
            text, _img = dispatch.try_dispatch(t)
            self.assertIsNotNone(text, t)
            self.assertEqual(self.called(), [fn], t)

    def test_who_pays_only_on_original_triggers(self):
        # main 上要「誰請客／誰買單／今天誰請／今天誰買」才觸發；閒聊問「誰買？」不能跳出來抽人
        for t in ("誰買？", "誰買啊", "誰請？", "誰買", "誰請", "那誰買", "今天誰買的"):
            self.assertEqual(dispatch.try_dispatch(t), (None, None), t)
            self.assertEqual(self.called(), [], t)
        for t in ("誰請客", "誰買單", "今天誰請", "今天誰買", "今天誰請客", "今天誰買單", "誰請客？", "誰買單啦"):
            self.mocks["handle_who_pays"].reset_mock()
            self.assertEqual(dispatch.try_dispatch(t), ("handle_who_pays", None), t)

    def test_lai_yi_ti_still_goes_to_quiz(self):
        self.assertEqual(dispatch.try_dispatch("來一題"), (None, None))


# ── 2. 配對星座、表內順序 ───────────────────────────────
class TestShadowing(DispatchBase):
    def test_zodiac_pairing_not_taken_by_member_pairing(self):
        self.assertEqual(dispatch.try_dispatch("配對星座 天蠍 金牛"), (None, None))
        self.assertEqual(self.called(), [])

    def test_member_pairing_still_works(self):
        self.assertEqual(dispatch.try_dispatch("配對 太后 毛毛"), ("handle_pairing", None))
        self.assertEqual(dispatch.try_dispatch("配對"), ("handle_pairing", None))

    def test_specific_facts_not_shadowed(self):
        for t, fn in (("數字冷知識", "fetch_number_fact"), ("天文冷知識", "fetch_astronomy_fact"),
                      ("科學冷知識", "fetch_astronomy_fact"), ("功夫笑話", "fetch_chuck_norris")):
            for m in self.mocks.values():
                m.reset_mock()
            self.assertEqual(dispatch.try_dispatch(t), (fn, None), t)
            self.assertEqual(self.called(), [fn], t)


# ── 3. 星座運勢 ────────────────────────────────────────
class TestHoroscopeRouting(DispatchBase):
    def test_today_sign_routes_to_horoscope(self):
        for t in ("今日天蠍", "今日天蠍座", "今日魔羯", "今日摩羯座運勢"):
            self.mocks["fetch_horoscope"].reset_mock()
            self.assertEqual(dispatch.try_dispatch(t), ("fetch_horoscope", None), t)
            self.mocks["fetch_horoscope"].assert_called_once_with(t)

    def test_non_sign_today_not_horoscope(self):
        for t in ("今日星期幾", "今日天氣", "今日天蠍座的同事又遲到"):
            dispatch.try_dispatch(t)
            self.assertFalse(self.mocks["fetch_horoscope"].called, t)


class HoroscopeBase(unittest.TestCase):
    """星座 API 全部 mock；每日快取換成 dict，可以看 key。"""

    def setUp(self):
        for name in ("_fetch_horoscope_advanced", "_fetch_horoscope_basic", "_fetch_horoscope_rashifal",
                     "_fetch_horoscope_aztro", "_fetch_horoscope_v2"):
            mock.patch.object(horoscope, name, return_value=None).start()
        self.gemini = mock.patch.object(
            horoscope, "call_gemini", side_effect=lambda p, **k: "G:" + p).start()
        self.cache = {}
        mock.patch.object(horoscope, "_daily_cached", side_effect=lambda k: self.cache.get(k)).start()
        self.cache_set = mock.patch.object(
            horoscope, "_daily_cache_set", side_effect=lambda k, v: self.cache.__setitem__(k, v)).start()
        # 預設：沒設定試算表（＝沒有人綁定，只有 config 的預設成員）
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "").start()
        self.bound = mock.patch.object(horoscope, "get_all_zodiacs", return_value=[]).start()
        self.addCleanup(mock.patch.stopall)


class TestFetchHoroscope(HoroscopeBase):
    def test_no_one_bound_uses_default_members(self):
        out = horoscope.fetch_horoscope("今日運勢")
        for nick in ("太后", "毛毛", "二毛"):
            self.assertIn(f"【{nick}】", out)
        self.assertNotIn("不認識", out)
        self.assertNotIn("座座", out)
        self.assertNotIn("查詢失敗", out)
        self.cache_set.assert_called_once()

    def test_bound_signs_are_used(self):
        self.bound.return_value = [("U1", "阿明", "天蠍"), ("U2", "小美", "魔羯座")]
        out = horoscope.fetch_horoscope("今日運勢")
        self.assertIn("【阿明】", out)
        self.assertIn("天蠍座", out)
        self.assertIn("【小美】", out)
        self.assertNotIn("不認識", out)

    def test_failed_lookup_not_cached_for_the_day(self):
        self.gemini.side_effect = lambda p, **k: None
        out = horoscope.fetch_horoscope("今日運勢")
        self.assertIn("查詢失敗", out)
        self.cache_set.assert_not_called()

    def test_single_sign(self):
        out = horoscope.fetch_horoscope("今日天蠍")
        self.assertIn("天蠍座", out)

    def test_for_sign_accepts_suffix_and_alias(self):
        self.assertNotIn("不認識", horoscope.fetch_horoscope_for_sign("雙子座"))
        self.assertNotIn("不認識", horoscope.fetch_horoscope_for_sign("魔羯"))
        self.assertIn("不認識", horoscope.fetch_horoscope_for_sign("學生"))


# ── 3b. 今日運勢的快取要跟著「成員→星座」走 ──────────────
class TestHoroscopeCache(HoroscopeBase):
    def _line(self, out, nick):
        return next(part for part in out.split("\n\n") if part.strip().startswith(f"【{nick}】"))

    def test_unbound_members_filled_from_defaults(self):
        # 試算表只有一個人綁定：其他人的預設星座不能不見
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "sheet").start()
        self.bound.return_value = [("U2", "毛毛", "天蠍")]
        out = horoscope.fetch_horoscope("今日運勢")
        self.assertIn("雙子座", self._line(out, "太后"))
        self.assertIn("天蠍座", self._line(out, "毛毛"))
        self.assertNotIn("金牛", self._line(out, "毛毛"))
        self.assertIn("魔羯座", self._line(out, "二毛"))

    def test_bound_member_outside_defaults_is_appended(self):
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "sheet").start()
        self.bound.return_value = [("U9", "阿明", "獅子")]
        out = horoscope.fetch_horoscope("今日運勢")
        for nick in ("太后", "毛毛", "二毛", "阿明"):
            self.assertIn(f"【{nick}】", out)
        self.assertIn("獅子座", self._line(out, "阿明"))

    def test_new_binding_same_day_is_not_hidden_by_cache(self):
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "sheet").start()
        mock.patch.object(horoscope, "_get_nickname_rows", return_value=("tok", [["id", "暱稱", "星座"]])).start()
        first = horoscope.fetch_horoscope("今日運勢")
        self.assertIn("金牛座", self._line(first, "毛毛"))
        self.assertEqual(self.cache_set.call_count, 1)
        # 同一天毛毛輸入「我是天蠍」
        self.bound.return_value = [("U2", "毛毛", "天蠍")]
        second = horoscope.fetch_horoscope("今日運勢")
        self.assertIn("天蠍座", self._line(second, "毛毛"))
        self.assertEqual(self.cache_set.call_count, 2)
        # 對照沒變時才吃快取
        calls = self.gemini.call_count
        third = horoscope.fetch_horoscope("今日運勢")
        self.assertEqual(third, second)
        self.assertEqual(self.gemini.call_count, calls)
        self.assertEqual(self.cache_set.call_count, 2)

    def test_failed_sheet_read_result_is_not_cached(self):
        # get_all_zodiacs 讀表失敗也回 []；這時用寫死的預設回覆，但不能存成今天的快取
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "sheet").start()
        mock.patch.object(horoscope, "_get_nickname_rows", side_effect=RuntimeError("sheets down")).start()
        out = horoscope.fetch_horoscope("今日運勢")
        for nick in ("太后", "毛毛", "二毛"):
            self.assertIn(f"【{nick}】", out)
        self.assertNotIn("查詢失敗", out)
        self.cache_set.assert_not_called()

    def test_successful_empty_sheet_is_cached(self):
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "sheet").start()
        mock.patch.object(horoscope, "_get_nickname_rows", return_value=("tok", [["id", "暱稱", "星座"]])).start()
        horoscope.fetch_horoscope("今日運勢")
        self.cache_set.assert_called_once()

    def test_hanging_sheet_read_is_bounded_and_not_cached(self):
        release = threading.Event()
        self.addCleanup(release.set)
        mock.patch.object(horoscope, "GOAL_SHEET_ID", "sheet").start()
        mock.patch.object(horoscope, "_HORO_SHEET_TIMEOUT", 0.2).start()
        self.bound.side_effect = lambda: release.wait(10) and []
        t0 = time.monotonic()
        out = horoscope.fetch_horoscope("今日運勢")
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIn("【太后】", out)
        self.cache_set.assert_not_called()


# ── 3c. 整則運勢回覆有總時限 ───────────────────────────
class TestHoroscopeDeadline(unittest.TestCase):
    """時限等比例縮小（總時限 20 秒 → 1 秒）。HTTP mock 會睡滿它拿到的 timeout 才丟 Timeout，
    跟上游整個卡住時一樣；Gemini mock 會睡滿它拿到的 budget。"""

    DEADLINE = 1.0
    SLACK = 0.5  # 執行緒排程的寬限

    def setUp(self):
        import requests
        for name, value in (("_HORO_DEADLINE", self.DEADLINE), ("_HORO_SRC_TIMEOUT", 0.15),
                            ("_HORO_API_BUDGET", 0.45), ("_HORO_SHEET_TIMEOUT", 0.25),
                            ("_HORO_MIN_STEP", 0.05), ("RAPIDAPI_KEYS", ["k1", "k2"]),
                            ("GOAL_SHEET_ID", "")):
            mock.patch.object(horoscope, name, value).start()
        self.http_timeouts, self.gemini_budgets = [], []
        self.release = threading.Event()

        def slow_http(url, *a, timeout=None, **k):
            self.http_timeouts.append(timeout)
            time.sleep(timeout)
            raise requests.Timeout("simulated")

        def slow_gemini(prompt, timeout=12, budget=None):
            self.gemini_budgets.append(budget)
            time.sleep(budget if budget is not None else timeout)
            return None

        self.slow_http = slow_http
        mock.patch.object(horoscope.requests, "get", side_effect=lambda *a, **k: self.slow_http(*a, **k)).start()
        mock.patch.object(horoscope.requests, "post", side_effect=lambda *a, **k: self.slow_http(*a, **k)).start()
        mock.patch.object(horoscope, "call_gemini", side_effect=slow_gemini).start()
        mock.patch.object(horoscope, "_smart_translate", side_effect=lambda t, *a: t).start()
        mock.patch.object(horoscope, "_daily_cached", return_value=None).start()
        self.cache_set = mock.patch.object(horoscope, "_daily_cache_set").start()
        self.bound = mock.patch.object(horoscope, "get_all_zodiacs", return_value=[]).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(self.release.set)

    def _timed(self, text):
        t0 = time.monotonic()
        out = horoscope.fetch_horoscope(text)
        return out, time.monotonic() - t0

    def test_real_limits_fit_in_reply_token_lifetime(self):
        mock.patch.stopall()
        self.assertLessEqual(horoscope._HORO_DEADLINE, 20)
        self.assertLessEqual(horoscope._HORO_SRC_TIMEOUT, 5)
        self.assertLess(horoscope._HORO_API_BUDGET, horoscope._HORO_DEADLINE)

    def test_all_members_bounded_regardless_of_member_count(self):
        signs = ["天蠍", "魔羯", "獅子", "雙魚", "牡羊"]
        for n in (0, 3, 5):
            self.bound.return_value = [(f"U{i}", f"成員{i}", s) for i, s in enumerate(signs[:n])]
            out, elapsed = self._timed("今日運勢")
            self.assertLess(elapsed, self.DEADLINE + self.SLACK, f"{n} 人花了 {elapsed:.2f}s")
            self.assertEqual(out.count("【"), 3 + n)
        self.assertTrue(self.http_timeouts)
        self.assertLessEqual(max(self.http_timeouts), 0.15 + 1e-6)   # 單一來源 timeout 很短
        self.assertLessEqual(max(self.gemini_budgets), self.DEADLINE)  # Gemini 只拿剩下的時間
        self.cache_set.assert_not_called()

    def test_single_sign_bounded(self):
        out, elapsed = self._timed("今日天蠍")
        self.assertLess(elapsed, self.DEADLINE + self.SLACK)
        # 剛好在時限前放棄 → 「占星師在睡覺」；時限到還沒回來 → 「查不到」。兩種都是有內容的回覆
        self.assertTrue("查不到" in out or "占星師" in out, out)

    def test_bounded_even_if_source_ignores_its_timeout(self):
        # 來源完全不理 timeout（卡 10 秒）：總時限到就回，沒回來的人給一行「查不到」
        self.slow_http = lambda *a, **k: self.release.wait(10)
        out, elapsed = self._timed("今日運勢")
        self.assertLess(elapsed, self.DEADLINE + self.SLACK)
        self.assertGreaterEqual(elapsed, self.DEADLINE - 0.1)
        for nick in ("太后", "毛毛", "二毛"):
            self.assertIn(f"【{nick}】", out)
        self.assertEqual(out.count("查不到"), 3)
        self.cache_set.assert_not_called()
        out, elapsed = self._timed("今日天蠍")
        self.assertLess(elapsed, self.DEADLINE + self.SLACK)
        self.assertIn("查不到", out)

    def test_fast_sources_do_not_wait_for_deadline(self):
        self.slow_http = lambda *a, **k: mock.Mock(status_code=200, json=lambda: {"prediction": "Good day."})
        out, elapsed = self._timed("今日運勢")
        self.assertLess(elapsed, self.DEADLINE * 0.8)
        self.assertEqual(out.count("Good day."), 3)
        self.cache_set.assert_called_once()


# ── 4. 包裝函式 ────────────────────────────────────────
class TestWrappers(DispatchBase):
    def test_meme_and_waifu_keep_image(self):
        self.mocks["fetch_meme"].return_value = ("😂 今日梗圖", "https://img/meme.jpg")
        self.mocks["fetch_waifu"].return_value = ("🌸 動漫圖來了！", "https://img/waifu.jpg")
        self.assertEqual(dispatch.try_dispatch("隨機梗圖"), ("😂 今日梗圖", "https://img/meme.jpg"))
        self.assertEqual(dispatch.try_dispatch("動漫圖"), ("🌸 動漫圖來了！", "https://img/waifu.jpg"))

    def test_exercise_body_part(self):
        dispatch.try_dispatch("今日運動")
        self.mocks["fetch_exercise"].assert_called_once_with(None)
        self.mocks["fetch_exercise"].reset_mock()
        dispatch.try_dispatch("找運動 胸部")
        self.mocks["fetch_exercise"].assert_called_once_with("胸部")

    def test_cocktail_name(self):
        dispatch.try_dispatch("今日調酒 馬丁尼")
        self.mocks["fetch_cocktail"].assert_called_once_with("馬丁尼")
        self.mocks["fetch_cocktail"].reset_mock()
        dispatch.try_dispatch("今日調酒")
        self.mocks["fetch_cocktail"].assert_called_once_with(None)

    def test_cached_list_result_is_unpacked(self):
        # 每日快取經 JSON 讀回來是 list
        self.mocks["fetch_nasa_apod"].return_value = ["🌌 今日宇宙：Orion", "https://apod.nasa.gov/x.jpg"]
        self.assertEqual(dispatch.try_dispatch("今日宇宙"),
                         ("🌌 今日宇宙：Orion", "https://apod.nasa.gov/x.jpg"))


# ── 5. 答題比對 ────────────────────────────────────────
class TestQuizAnswer(unittest.TestCase):
    def _run(self, state, text):
        with mock.patch.object(quiz, "quiz_get", return_value=state), \
             mock.patch.object(quiz, "quiz_delete") as deleted, \
             mock.patch.object(quiz, "add_quiz_score", return_value=1) as score:
            out = quiz.handle_quiz(text, "G", "毛毛")
        return out, score.called, deleted.called

    def test_one_char_substring_not_accepted(self):
        state = {"question": "法國首都？", "answer": "Paris"}
        for t in ("答 a", "答 P", "答 Par", "答 Paris France 還是 London"):
            out, scored, _ = self._run(state, t)
            self.assertIn("不對", out, t)
            self.assertFalse(scored, t)

    def test_normalised_equal_is_correct(self):
        state = {"question": "法國首都？", "answer": "Paris"}
        for t in ("答 Paris", "答 paris", "答  PARIS！", "答 Ｐａｒｉｓ"):
            out, scored, deleted = self._run(state, t)
            self.assertIn("答對了", out, t)
            self.assertTrue(scored and deleted, t)

    def test_empty_answer_never_correct(self):
        out, scored, _ = self._run({"question": "?", "answer": ""}, "答 隨便")
        self.assertIn("不對", out)
        self.assertFalse(scored)

    def test_letter_answers_still_work(self):
        state = {"question": "?", "answer": "巴黎", "correct_letter": "B",
                 "options": {"A": "倫敦", "B": "巴黎", "C": "柏林", "D": "羅馬"}}
        for t in ("B", "b", "答 B", "答 巴黎"):
            out, scored, _ = self._run(dict(state), t)
            self.assertIn("答對了", out, t)
            self.assertTrue(scored, t)
        for t in ("A", "答 A", "答 黎"):
            out, scored, _ = self._run(dict(state), t)
            self.assertIn("不對", out, t)
            self.assertFalse(scored, t)


# ── 6. games ───────────────────────────────────────────
class TestGames(unittest.TestCase):
    def test_dice_huge_number(self):
        out = games.handle_dice("搖" + "9" * 5000 + "顆骰子")
        self.assertIn("擲出 10 顆", out)

    def test_dice_normal(self):
        self.assertIn("擲出 3 顆", games.handle_dice("搖3顆骰子"))
        self.assertIn("擲出了", games.handle_dice("搖骰子"))

    def test_pairing_names_with_x_or_he(self):
        self.assertIn("Alex × Max", games.handle_pairing("配對 Alex Max"))
        self.assertIn("和平 × 小明", games.handle_pairing("配對 和平 小明"))

    def test_pairing_separators_still_work(self):
        for t in ("配對 太后 毛毛", "配對 太后和毛毛", "配對 太后 和 毛毛", "配對 太后x毛毛",
                  "配對 太后 x 毛毛", "配對 太后&毛毛", "配對 太后×毛毛", "配對 太后跟毛毛"):
            self.assertIn("太后 × 毛毛", games.handle_pairing(t), t)

    def test_pairing_single_name(self):
        with mock.patch.object(games, "MEMBERS", ["太后", "毛毛"]):
            self.assertIn("Alex × ", games.handle_pairing("配對 Alex"))


if __name__ == "__main__":
    unittest.main()

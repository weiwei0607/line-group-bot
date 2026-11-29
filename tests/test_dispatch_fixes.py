"""dispatch / horoscope / games / quiz 稽核修復的測試。全部 mock，不打外部 API、不碰真實 Sheet。
執行：cd line-group-bot && python3 -W ignore -m pytest -q tests/test_dispatch_fixes.py
"""
import os
import sys
import tempfile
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
        }
        for t, fn in cases.items():
            for m in self.mocks.values():
                m.reset_mock()
            text, _img = dispatch.try_dispatch(t)
            self.assertIsNotNone(text, t)
            self.assertEqual(self.called(), [fn], t)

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
        for t in ("今日天蠍", "今日天蠍座", "今日魔羯", "今日摩羯座運勢", "今日運勢", "運勢"):
            self.mocks["fetch_horoscope"].reset_mock()
            self.assertEqual(dispatch.try_dispatch(t), ("fetch_horoscope", None), t)
            self.mocks["fetch_horoscope"].assert_called_once_with(t)

    def test_non_sign_today_not_horoscope(self):
        for t in ("今日星期幾", "今日天氣", "今日天蠍座的同事又遲到"):
            dispatch.try_dispatch(t)
            self.assertFalse(self.mocks["fetch_horoscope"].called, t)


class TestFetchHoroscope(unittest.TestCase):
    def setUp(self):
        for name in ("_fetch_horoscope_advanced", "_fetch_horoscope_basic", "_fetch_horoscope_rashifal",
                     "_fetch_horoscope_aztro", "_fetch_horoscope_v2"):
            mock.patch.object(horoscope, name, return_value=None).start()
        self.gemini = mock.patch.object(horoscope, "call_gemini", side_effect=lambda p: "G:" + p).start()
        mock.patch.object(horoscope, "_daily_cached", return_value=None).start()
        self.cache_set = mock.patch.object(horoscope, "_daily_cache_set").start()
        self.addCleanup(mock.patch.stopall)

    def test_no_one_bound_uses_default_members(self):
        with mock.patch.object(horoscope, "get_all_zodiacs", return_value=[]):
            out = horoscope.fetch_horoscope("今日運勢")
        for nick in ("太后", "毛毛", "二毛"):
            self.assertIn(f"【{nick}】", out)
        self.assertNotIn("不認識", out)
        self.assertNotIn("座座", out)
        self.assertNotIn("查詢失敗", out)
        self.cache_set.assert_called_once()

    def test_bound_signs_are_used(self):
        with mock.patch.object(horoscope, "get_all_zodiacs",
                               return_value=[("U1", "阿明", "天蠍"), ("U2", "小美", "魔羯座")]):
            out = horoscope.fetch_horoscope("今日運勢")
        self.assertIn("【阿明】", out)
        self.assertIn("天蠍座", out)
        self.assertIn("【小美】", out)
        self.assertNotIn("不認識", out)
        self.assertNotIn("太后", out)

    def test_failed_lookup_not_cached_for_the_day(self):
        self.gemini.side_effect = lambda p: None
        with mock.patch.object(horoscope, "get_all_zodiacs", return_value=[]):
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

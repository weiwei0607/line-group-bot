"""
LINE Group Bot — Simple command dispatch table.
Extracts the most repetitive if/elif branches from handle_message.
"""

import re
import random
import logging
from api_helpers import (
    fetch_cat_image, fetch_dog_image, fetch_fox_image,
    fetch_shiba_image, fetch_animal_image, fetch_nasa_apod,
    fetch_random_pokemon, fetch_advice, handle_joke,
    handle_fun_fact, fetch_cocktail, fetch_random_meal, fetch_random_movie,
    fetch_exercise, fetch_anime_quote, fetch_trump_quote,
    fetch_meme, fetch_chuck_norris, fetch_quotable,
    fetch_trivia, fetch_number_fact, fetch_astronomy_fact,
    fetch_gold_price, fetch_news, fetch_random_activity,
    fetch_daily_japanese, fetch_daily_kanji, fetch_daily_spanish,
    fetch_movie_quote, get_weather_v2, handle_who_pays,
    handle_draw_lots, handle_pairing, handle_dice, handle_rps,
    handle_countdown, handle_fortune, fetch_waifu,
    fetch_horoscope,
)
from horoscope import _ZODIAC

logger = logging.getLogger(__name__)

# ─── Text-only simple handlers ────────────────────────────

def _cmd_fortune(text: str) -> str:
    return handle_fortune()


def _cmd_horoscope(text: str) -> str:
    return fetch_horoscope(text)


def _cmd_who_pays(text: str) -> str:
    return handle_who_pays(text)


def _cmd_draw_lots(text: str) -> str:
    return handle_draw_lots(text)


def _cmd_advice(_text: str) -> str:
    return fetch_advice()


def _cmd_joke(_text: str) -> str:
    return handle_joke(_text)


def _cmd_fun_fact(_text: str) -> str:
    return handle_fun_fact(_text)


def _cmd_cocktail(text: str) -> str:
    # 「今日調酒 馬丁尼」→ 指定調酒；沒帶名字就隨機
    m = re.match(r'^(?:今日調酒|調酒)\s*(.+)$', text, re.MULTILINE)  # 多行訊息只取第一行當名字
    return fetch_cocktail(m.group(1).strip() if m else None)


def _cmd_meal(_text: str) -> str:
    return fetch_random_meal()


# fetch_exercise 的部位表只認「胸部／腿部／背部…」，單字或口語說法原樣丟給 API 會找不到
_BODY_PART_ALIASES = {
    "胸": "胸部", "胸肌": "胸部", "腿": "腿部", "大腿": "腿部", "背": "背部", "背肌": "背部",
    "手": "手臂", "臂": "手臂", "肩": "肩膀", "肩部": "肩膀", "腹": "腹部", "腹肌": "腹部",
    "肚子": "腹部", "核心": "腹部", "小腿肚": "小腿", "心肺": "有氧",
}


def _cmd_exercise(text: str) -> str:
    # 只把指令後面的部位傳下去；「今日運動」沒有部位 → 隨機
    part = re.sub(r'^(今日運動|找運動|來運動|來健身|運動建議|健身建議)\s*', '', text).strip()
    part = _BODY_PART_ALIASES.get(part, part)
    return fetch_exercise(part or None)


def _cmd_anime_quote(_text: str) -> str:
    return fetch_anime_quote()


def _cmd_trump_quote(_text: str) -> str:
    return fetch_trump_quote()


def _cmd_meme(_text: str):
    return fetch_meme()  # (文字, 圖片網址)


def _cmd_chuck_norris(_text: str) -> str:
    return fetch_chuck_norris()


def _cmd_quotable(_text: str) -> str:
    q = fetch_quotable()
    return q if q else "✨ 今天也要加油！"


def _cmd_trivia(_text: str) -> str:
    t = fetch_trivia()
    return t if t else "🎯 題庫暫時空了，晚點再來！"


def _cmd_number_fact(_text: str) -> str:
    return fetch_number_fact()


def _cmd_astronomy(_text: str) -> str:
    return fetch_astronomy_fact()


def _cmd_gold(_text: str) -> str:
    return fetch_gold_price()


def _cmd_news(_text: str) -> str:
    return fetch_news()


def _cmd_activity(_text: str) -> str:
    return fetch_random_activity()


def _cmd_daily_japanese(_text: str) -> str:
    return fetch_daily_japanese()


def _cmd_daily_kanji(_text: str) -> str:
    return fetch_daily_kanji()


def _cmd_daily_spanish(_text: str) -> str:
    return fetch_daily_spanish()


def _cmd_movie_quote(_text: str) -> str:
    return fetch_movie_quote()


def _cmd_waifu(_text: str):
    return fetch_waifu()  # (文字, 圖片網址)


def _cmd_pokemon(_text: str) -> str:
    return fetch_random_pokemon()


def _cmd_random_movie(_text: str) -> str:
    return fetch_random_movie()


def _cmd_pairing(text: str) -> str:
    return handle_pairing(text)


def _cmd_dice(text: str) -> str:
    return handle_dice(text)


def _cmd_rps(text: str) -> str:
    return handle_rps(text)


def _cmd_countdown(text: str) -> str:
    return handle_countdown(text)


# ─── Image handlers ───────────────────────────────────────

def _cmd_cat(_text: str):
    url = fetch_cat_image()
    text = random.choice(["🐱 貓貓來了！", "喵～ 🐾", "🐱 今日貓貓！"])
    return text, url


def _cmd_dog(_text: str):
    url = fetch_dog_image()
    text = random.choice(["🐶 狗狗來了！", "汪！🐾", "🐶 今日狗狗！"])
    return text, url


def _cmd_fox(_text: str):
    url = fetch_fox_image()
    text = random.choice(["🦊 狐狸來了！", "🦊 今日狐狸！", "啾啾～ 🦊"])
    return text, url


def _cmd_shiba(_text: str):
    url = fetch_shiba_image()
    text = random.choice(["🐕 柴柴！！", "wow such shiba 🐕", "今日柴柴！🐕"])
    return text, url


def _cmd_panda(_text: str):
    url = fetch_animal_image("panda")
    text = random.choice(["🐼 熊貓！", "今日熊貓 🐼", "圓滾滾來了 🐼"])
    return text, url


def _cmd_koala(_text: str):
    url = fetch_animal_image("koala")
    text = random.choice(["🐨 無尾熊！", "今日無尾熊 🐨", "抱抱樹 🐨"])
    return text, url


def _cmd_raccoon(_text: str):
    url = fetch_animal_image("raccoon")
    text = random.choice(["🦝 浣熊！", "今日浣熊 🦝", "小偷熊來了 🦝"])
    return text, url


def _cmd_nasa(_text: str):
    return fetch_nasa_apod()


# ─── Dispatch table ───────────────────────────────────────

# 關鍵字類指令要「整句就是指令」才算；句子裡剛好有這個詞不算
# （「打卡 …距離目標更近了」「提醒我 明天 帶貓貓打疫苗」要留給原本的指令）。
# 前面可帶 bot 名字與「來個／講個／給我一個」這類口語，後面可帶語助詞與標點。
_LEAD = r'^\s*(?:@?小棉襖[\s,，:：]*)?(?:再?(?:來|講|給我|我要|我想[看聽]|想[看聽]))?(?:[一1]?[個則張隻點])?'
_TAIL = r'[吧啦啊呀嘛喔哦耶呢]?[\s!！?？~～。.]*$'


def _whole(alternatives: str, flags=0):
    return re.compile(_LEAD + r'(?:' + alternatives + r')' + _TAIL, flags)


_SIGNS = '|'.join(_ZODIAC)
# 用點分隔的（12.25、2027.1.1）跟小數長得一樣：前面要是句首／空白／倒數／距離／到／離，
# 後面要是句尾／還有／日／號／問號，才算日期（「距離車站1.5公里」「還差2.5」不是）。
_DATE = (r'(?:\d{1,4}[/\-]\d{1,2}(?:[/\-.]\d{1,2})?'
         r'|(?:(?<=倒數)|(?<=距離)|(?<=[到離\s])|^)\d{1,4}\.\d{1,2}(?:\.\d{1,2})?'
         r'(?![\d.])(?=\s*(?:還有|[日號?？]|$)))')

_SIMPLE_HANDLERS = [
    (_whole(r'今日\s*(?:' + _SIGNS + r')座?(?:運勢)?'), _cmd_horoscope),
    # 「今日運勢」維持原本的寫法（一次 LLM 呼叫）；依星座查的走上面那條「今日X座」
    (_whole(r'(?:今日)?運勢'), _cmd_fortune),
    (_whole(r'占卜'), _cmd_fortune),
    # 只收原本那四種說法；「誰買？」「誰請？」是家人平常聊天會講的話，不能跳出來抽人
    (_whole(r'(?:今天)?誰請客|(?:今天)?誰買單|今天誰請|今天誰買'), _cmd_who_pays),
    (re.compile(r'^抽籤|^幫我(選|決定)|^選一個'), _cmd_draw_lots),
    (re.compile(r'^給我建議|^今日忠告|^人生建議|^今日建議|^金玉良言'), _cmd_advice),
    # 比較專門的要排在「笑話」「冷知識」前面
    (_whole(r'(?:查克)?諾里斯|chuck(?:\s*norris)?|norris|功夫笑話', re.IGNORECASE), _cmd_chuck_norris),
    (_whole(r'數字(?:冷知識|趣聞|趣談)'), _cmd_number_fact),
    (_whole(r'(?:天文|科學|宇宙)冷知識'), _cmd_astronomy),
    (_whole(r'冷?笑話'), _cmd_joke),
    (_whole(r'冷知識|告訴我一件事'), _cmd_fun_fact),
    (re.compile(r'^今日調酒|^調酒|^雞湯'), _cmd_cocktail),
    (re.compile(r'^今日食譜|^隨機食譜|^吃什麼食譜|^今天吃什麼|^晚餐吃什麼|^午餐吃什麼|^吃什麼$'), _cmd_meal),
    (re.compile(r'^今日運動|^找運動|^來運動|^來健身|^運動建議|^健身建議'), _cmd_exercise),
    (_whole(r'動漫語錄|二次元語錄|動漫名言|今日動漫'), _cmd_anime_quote),
    (_whole(r'川普語錄|(?:美國)?總統語錄'), _cmd_trump_quote),
    (_whole(r'(?:隨機)?梗圖'), _cmd_meme),
    (_whole(r'名人語錄|激勵名言|今日名言|名言|給我力量'), _cmd_quotable),
    (_whole(r'今日題目|抽題目'), _cmd_trivia),  # 「來一題」交給 handlers/quiz.py（互動答題＋積分）
    (re.compile(r'^金價|^今日金價|^黃金價格'), _cmd_gold),
    (re.compile(r'^新聞|^今日新聞|^最新新聞|^頭條|^今天新聞|^(今天|今日|最近|現在)有(什麼|啥|甚麼|沒有|哪些).{0,3}(新聞|頭條)'), _cmd_news),
    (re.compile(r'^無聊|^我好無聊|^打發時間|^今天做什麼|^推薦活動|^隨機活動'), _cmd_activity),
    (re.compile(r'^配對(?!星座)'), _cmd_pairing),  # 「配對星座 天蠍 金牛」留給 commands.py
    (_whole(r'[搖擲]\s*\d*\s*[顆個]?骰子?'), _cmd_dice),
    (re.compile(r'^猜拳'), _cmd_rps),
    # 倒數 6/15、倒數、距離12/25還有幾天、6/15還有幾天、還有幾天
    (re.compile(
        r'^\s*(?:@?小棉襖[\s,，:：]*)?(?:'
        r'倒數(?:\s|$)'
        r'|倒數\s*' + _DATE +
        r'|(?:距離|到|離)?\s*' + _DATE + r'\s*還有幾天[\s?？]*$'
        r'|距離\s*' + _DATE + r'[\s?？]*$'
        r'|還有幾天(?:[\s?？]*$|\s*到?\s*' + _DATE + r')'
        r')'), _cmd_countdown),
]

_IMAGE_HANDLERS = [
    (_whole(r'來隻貓|貓貓|來貓'), _cmd_cat),
    (_whole(r'來隻狗|狗狗|來狗'), _cmd_dog),
    (_whole(r'狐狸|來隻狐'), _cmd_fox),
    (_whole(r'柴柴|柴犬|來隻柴'), _cmd_shiba),
    (_whole(r'熊貓|來隻熊貓'), _cmd_panda),
    (_whole(r'無尾熊|來隻無尾熊'), _cmd_koala),
    (_whole(r'浣熊|來隻浣熊'), _cmd_raccoon),
    (_whole(r'今日宇宙|NASA|宇宙照片'), _cmd_nasa),
]

_DAILY_HANDLERS = [
    (re.compile(r'^今日日文單字|^日文單字|^學日文|^每日日語|^今日日文'), _cmd_daily_japanese),
    (re.compile(r'^今日漢字|^學漢字|^每日漢字|^漢字$'), _cmd_daily_kanji),
    (re.compile(r'^今日西文單字|^西文單字|^學西文|^學西班牙文|^每日西語|^今日西文'), _cmd_daily_spanish),
    (_whole(r'電影台詞|電影名言|名片台詞'), _cmd_movie_quote),
    (_whole(r'waifu|(?:來張)?動漫圖|來張圖', re.IGNORECASE), _cmd_waifu),
    (_whole(r'抽寶可夢|今日寶可夢|來隻寶可夢'), _cmd_pokemon),
    (_whole(r'推薦電影|今日電影|隨機電影|(?:今天|今晚)?看什麼電影好?'), _cmd_random_movie),
]


def _as_reply(result):
    """handler 回傳值 → (reply_text, reply_image_url)。"""
    # 圖片類 handler 回 (文字, 網址)；每日快取經 JSON 讀回來會變成 list，一樣要拆開
    if isinstance(result, (tuple, list)) and len(result) == 2:
        return result[0], result[1]
    return result, None


def try_dispatch(text: str):
    """
    Try to dispatch a simple command.
    Returns (reply_text, reply_image_url) or (None, None) if no match.
    """
    for table in (_SIMPLE_HANDLERS, _DAILY_HANDLERS, _IMAGE_HANDLERS):
        for pattern, handler in table:
            if pattern.search(text):
                return _as_reply(handler(text))

    return None, None

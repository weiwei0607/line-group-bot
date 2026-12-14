"""
LINE Group Bot — Message command handlers.
Extracted from line_webhook.py.
"""

import os
import logging as _logging
import re
import random
import threading
import requests
from goal_tracker import (
    get_cycle_info, get_goals, get_checkin_stats,
    set_nickname, update_last_activity,
    log_chat_message, get_streak,
    set_zodiac, get_all_zodiacs, set_zodiac_by_nickname,
    get_quiz_scores, get_week_chat_logs,
    set_birthday_by_nickname, get_all_nicknames,
    get_today_chat_logs, add_memory, add_personal_memory,
)

from api_helpers import *
from api_helpers import _should_log
from memory_store import log_and_compact as _log_and_compact, log_bot_reply as _log_bot_reply
from api_helpers import _FIXED_LLM_ERROR
from linebot.v3.messaging import ReplyMessageRequest, TextMessage, ImageMessage, AudioMessage
from horoscope import _ZODIAC, match_zodiac
from state import translate_get, translate_delete, rate_limit_check, remove_bg_set
from weather import (
    send_morning_greeting, _parse_date_offset, get_weather_v2,
    handle_countdown, handle_translate, translate_text, get_exchange_rate,
    _remember, _async_push,
)
from dispatch import try_dispatch, _DATE as _DISPATCH_DATE
from handlers.goals import (
    handle_set_goals, handle_checkin, handle_view_goals,
    handle_cycle_progress, handle_today_checkins, handle_last_cycle,
    handle_suggest_goals,
)
from handlers.todos import handle_add_todo, handle_view_todos, handle_complete_todo, is_unspaced_reminder
from handlers.quick_replies import (
    handle_leave, handle_overtime, handle_tired,
    handle_food, handle_travel, handle_japanese_question,
)
from handlers.quiz import handle_quiz
from handlers.vote import handle_vote
from handlers.notebook import handle_notebook_command
from handlers.links import handle_link_command

# LINE messaging configuration (local copy to avoid circular imports)
_configuration = Configuration(access_token=os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", ""))

# Replace references to the outer-scope 'configuration' with _configuration
configuration = _configuration

_HELP_TEXT = (
    "📖 小棉襖指令清單\n"
    "\n🎯 十日目標\n"
    "設目標：目標1 / 目標2\n"
    "打卡 今天做了XXX\n"
    "完成 目標名稱（一次性的目標直接完成）\n"
    "查目標 / 進度 / 今日打卡\n"
    "我的打卡 / 上週期\n"
    "幫我想目標\n"
    "\n📌 待辦提醒\n"
    "提醒我 明天 要做XXX\n"
    "待辦 / 完成待辦 XXX\n"
    "\n📝 記事本\n"
    "記事 標題 內容\n"
    "記事本 / 找記事 關鍵字\n"
    "刪除記事 標題\n"
    "\n🔗 連結庫\n"
    "直接貼網址 → 自動存標題和摘要\n"
    "連結庫 / 找連結 關鍵字\n"
    "\n🎙️ 語音轉文字\n"
    "直接傳語音訊息 → 自動轉文字\n"
    "\n🎲 趣味\n"
    "今日運勢 / 今日天蠍（任意星座）\n"
    "誰請客 / 抽籤 A / B\n"
    "配對 A B / 搖骰子 / 猜拳 剪刀\n"
    "配對星座 天蠍 金牛\n"
    "貓貓 / 狗狗 / 狐狸 / 柴柴\n"
    "熊貓 / 無尾熊 / 浣熊\n"
    "今日宇宙 / 抽寶可夢\n"
    "今日食譜 / 推薦電影\n"
    "冷笑話 / 冷知識 / 給我建議\n"
    "動漫圖 / 激勵名言\n"
    "\n🎵 媒體 & 娛樂\n"
    "找歌 [歌名]\n"
    "找影片 [關鍵字]（YouTube）\n"
    "查電影 [片名]\n"
    "電影台詞\n"
    "在哪看 [片名]\n"
    "動漫語錄\n"
    "川普語錄\n"
    "隨機梗圖\n"
    "諾里斯\n"
    "新聞（今日頭條）\n"
    "\n💪 生活\n"
    "今日運動 / 找運動 [部位]\n"
    "今日調酒 / 今日調酒 馬丁尼\n"
    "來一題 → 答 xxx → 答案\n"
    "積分（本週答題排行）\n"
    "我好無聊\n"
    "BMI 165 55\n"
    "熱量 [食物]\n"
    "消耗熱量 [活動] 30分鐘\n"
    "食譜 [食材]\n"
    "金價\n"
    "天文冷知識 / 數字冷知識\n"
    "\n📖 查詢\n"
    "國家 [名稱]\n"
    "找書 [書名]\n"
    "寶可夢 [英文名/ID]\n"
    "\n🔊 語音\n"
    "說 [文字] / 念 [文字] / 唸 [文字] / 讀 [文字]\n"
    "\n🌐 翻譯\n"
    "翻 日文 [文字]\n"
    "翻 英文 [文字]\n"
    "（支援：日/英/韓/法/西/德/泰/越等）\n"
    "摘要 [長文]\n"
    "\n🔧 實用\n"
    "匯率 / 天氣 [城市]\n"
    "[日期]天氣 / [日期]會下雨嗎 — 今天/明天/後天/星期三/下週五\n"
    "倒數 6/15\n"
    "QR [網址或文字]\n"
    "縮網址 [URL]\n"
    "改寫 [文字]（嗆辣/撒嬌/正經三版）\n"
    "去背（傳圖後自動去背）\n"
    "傳音訊 → 自動辨識歌曲（Shazam）\n"
    "\n🇯🇵 日文學習\n"
    "XXX日文怎麼說\n"
    "查日文 [單字]\n"
    "今日日文單字\n"
    "漢字 [字]\n"
    "今日漢字\n"
    "\n🇪🇸 西文學習\n"
    "查西文 [單字]\n"
    "今日西文單字\n"
    "\n⚙️ 設定\n"
    "本週總結\n"
    "叫我 [暱稱]\n"
    "我是 [星座]（綁定星座，今日運勢自動跑）\n"
    "@小棉襖 問任何問題\n"
    "\n輸入「配額」查看今日額度說明"
)

_QUOTA_TEXT = (
    "📊 API 額度說明\n"
    "\n✅ 完全免費（無限）\n"
    "天氣 / 匯率 / 倒數\n"
    "QR碼 / 縮網址\n"
    "寶可夢 / 國家 / 找書\n"
    "查日文 / 漢字 / 查西文\n"
    "諾里斯 / 川普語錄\n"
    "動漫圖 / 激勵名言\n"
    "冷笑話 / 給我建議\n"
    "\n⚡ 有每日額度（RapidAPI 輪班）\n"
    "找歌 / 查電影 / 電影台詞 / 在哪看\n"
    "今日運動 / 找運動\n"
    "今日調酒 / 來一題\n"
    "動漫語錄 / 隨機梗圖\n"
    "今日宇宙（NASA）\n"
    "熱量 / 消耗熱量 / 金價\n"
    "天文冷知識 / 數字冷知識\n"
    "食譜 / 找影片（YouTube）\n"
    "配對星座 / 今日運勢\n"
    "翻譯 / 摘要\n"
    "Shazam聽歌 / 去背\n"
    "\n🤖 Gemini AI（有每日限制）\n"
    "改寫 / 新聞 / 日西文每日單字\n"
    "各功能 AI fallback\n"
    "\n額度用完會自動提示，明天重置 🔄"
)



# ─── Simple text dispatch ─────────────────────────────
_TEXT_DISPATCH = {
    "配額": lambda: _QUOTA_TEXT,
    "/配額": lambda: _QUOTA_TEXT,
    "api配額": lambda: _QUOTA_TEXT,
    "額度": lambda: _QUOTA_TEXT,
    "查目標": lambda: handle_view_goals(),
    "看目標": lambda: handle_view_goals(),
    "目標": lambda: handle_view_goals(),
    "今天第幾天": lambda: handle_cycle_progress(),
    "幾天了": lambda: handle_cycle_progress(),
    "進度": lambda: handle_cycle_progress(),
    "打卡進度": lambda: handle_cycle_progress(),
    "今天打卡了嗎": lambda: handle_today_checkins(),
    "今日打卡": lambda: handle_today_checkins(),
    "誰打卡了": lambda: handle_today_checkins(),
    "上週期": lambda: handle_last_cycle(),
    "上次總結": lambda: handle_last_cycle(),
    "上輪總結": lambda: handle_last_cycle(),
    "待辦": lambda: handle_view_todos(),
    "查提醒": lambda: handle_view_todos(),
    "查待辦": lambda: handle_view_todos(),
    "電影台詞": lambda: fetch_movie_quote(),
    "動漫語錄": lambda: fetch_anime_quote(),
    "我好無聊": lambda: fetch_random_activity(),
    "川普語錄": lambda: fetch_trump_quote(),
    "諾里斯": lambda: fetch_chuck_norris(),
    "今日日文單字": lambda: fetch_daily_japanese(),
    "日文單字": lambda: fetch_daily_japanese(),
    "學日文": lambda: fetch_daily_japanese(),
    "今日漢字": lambda: fetch_daily_kanji(),
    "學漢字": lambda: fetch_daily_kanji(),
    "今日西文單字": lambda: fetch_daily_spanish(),
    "西文單字": lambda: fetch_daily_spanish(),
    "學西文": lambda: fetch_daily_spanish(),
    "金價": lambda: fetch_gold_price(),
    "今日金價": lambda: fetch_gold_price(),
    "黃金價格": lambda: fetch_gold_price(),
    "天文冷知識": lambda: fetch_astronomy_fact(),
    "科學冷知識": lambda: fetch_astronomy_fact(),
    "宇宙冷知識": lambda: fetch_astronomy_fact(),
    "數字冷知識": lambda: fetch_number_fact(),
    "數字趣聞": lambda: fetch_number_fact(),
    "配對星座": lambda: "請傳「配對星座 星座1 星座2」\n例：配對星座 天蠍 金牛",
    "新聞": lambda: fetch_news(),
    "今日新聞": lambda: fetch_news(),
    "最新新聞": lambda: fetch_news(),
}

# re.MULTILINE：參數是單行的（歌名、片名…），多行訊息只取第一行；不加的話 `.+$` 遇到換行就整個不命中
_REGEX_DISPATCH = [
    (re.compile(r"^找歌\s*(.+)$", re.MULTILINE), lambda match: fetch_spotify_track(match.group(1).strip())),
    (re.compile(r"^查電影\s*(.+)$", re.MULTILINE), lambda match: fetch_imdb(match.group(1).strip())),
    (re.compile(r"^在哪看\s*(.+)$", re.MULTILINE), lambda match: fetch_streaming(match.group(1).strip())),
    (re.compile(r"^查超英\s*(.+)$", re.MULTILINE), lambda match: fetch_superhero(match.group(1).strip())),
    (re.compile(r"^國家\s+(.+)$", re.MULTILINE), lambda match: fetch_country(match.group(1).strip())),
    (re.compile(r"^找書\s*(.+)$", re.MULTILINE), lambda match: fetch_book(match.group(1).strip())),
    (re.compile(r"^查日文\s*(.+)$", re.MULTILINE), lambda match: fetch_jisho(match.group(1).strip())),
    (re.compile(r"^漢字\s*([^\s])$", re.MULTILINE), lambda match: fetch_kanji(match.group(1))),
    (re.compile(r"^查西文\s*(.+)$", re.MULTILINE), lambda match: fetch_spanish(match.group(1).strip())),
    (re.compile(r"^熱量\s+(.+)$", re.MULTILINE), lambda match: fetch_nutrition(match.group(1).strip())),
    (re.compile(r"^食譜\s+(.+)$", re.MULTILINE), lambda match: fetch_recipe_by_ingredient(match.group(1).strip())),
    (re.compile(r"^縮網址\s+(.+)$", re.MULTILINE), lambda match: shorten_url(match.group(1).strip())),
]


def run_regex_commands(text: str):
    """依序比對 _REGEX_DISPATCH，命中就回回覆文字，沒命中回 None。
    2026-06-02 重構把這 12 個指令的 elif 刪掉、卻沒接上這張表，指令因此靜默壞掉（B1）。"""
    for pattern, handler in _REGEX_DISPATCH:
        m = pattern.match(text)
        if m:
            try:
                return handler(m)
            except Exception as exc:
                _logging.warning("regex command %s failed: %s: %s", pattern.pattern, type(exc).__name__, exc)
                return "查詢出了點狀況，晚點再試一次 🙏"
    return None


def run_text_commands(text: str):
    """整句完全等於 _TEXT_DISPATCH 的 key 才算命中，回回覆文字；沒命中回 None。
    這張表先前只有定義、沒人查，查目標／進度／今日打卡／上週期／待辦／配額 全部沒回應。"""
    handler = _TEXT_DISPATCH.get(text)
    if handler is None:
        return None
    try:
        return handler()
    except Exception as exc:
        _logging.warning("text command %s failed: %s", text, type(exc).__name__)
        return "查詢出了點狀況，晚點再試一次 🙏"


# 「前綴＋自由內容」的指令。內容裡出現 貓貓／笑話／距離… 不代表在叫那些功能，
# 所以這些訊息不交給 try_dispatch 的關鍵字表（不管那邊的 pattern 有沒有加錨點）。
_PREFIX_CMD_RE = re.compile(
    r'^(?:打卡|設目標|幫我想目標|提醒(?:我|\s)|完成待辦|完成\s'
    r'|(?:記事|筆記|找記事|搜尋記事|記事搜尋|刪除記事|找連結|搜尋連結)\s'
    r'|摘要|翻\s|改寫\s|找影片\s|投票\s)'
)

# 沒有分隔符號，而且「設目標」後面只有語助詞／標點、是在問怎麼用、或在抱怨：
# 是在聊設目標這件事，不是在設目標（「設目標了嗎」會把目標覆蓋成「了嗎」）。
# 其餘照舊當目標（「設目標過年前瘦三公斤」「設目標每天運動30分鐘可以嗎」）。
_GOAL_CHAT_RE = re.compile(
    r'^設目標(?![：:\s])(?:'
    r'[了沒嗎過吧呢啊喔哦耶啦嘛呀有好完\s?？!！。.~～，,]+'
    r'|(?:要|該|應該|到底|是)?(?:怎麼|怎樣|如何).*'
    r'|的(?:格式|指令|方法|方式|用法).*'
    r'|(?:好|很|超|真|太|有點)?(?:難|煩|麻煩|累)[了喔啊耶啦呀哦吧\s!！。~～]*'
    r')$', re.DOTALL)
_GOAL_USAGE = "格式：設目標：目標1 / 目標2 / 目標3"

# 「打卡」後面只有語助詞、且帶疑問記號（嗎／沒／呢／?／？）才是在問，不是打卡：
# 原本會記成一筆內容「了嗎」的打卡。「打卡了！」「打卡啦」「打卡好了」是回報，照舊記錄；
# 「打卡」「打卡！」也照舊算打卡。疑問記號用 lookahead 要求，避免誤吞陳述句。
_CHECKIN_CHAT_RE = re.compile(
    r'^打卡(?=[^嗎沒呢?？]*[嗎沒呢?？])\s*(?:成功|完成|好|過)?[\s!！。.~～，,]*[了沒有嗎吧呢啊喔哦耶啦嘛呀囉?？]'
    r'[了沒有嗎吧呢啊喔哦耶啦嘛呀囉\s?？!！。.~～，,]*$')
_CHECKIN_HINT = "要打卡請輸入「打卡 今天做了什麼」\n想看今天誰打卡了，輸入「今日打卡」😊"
# 整句就只是在問打卡怎麼用／有沒有用，才回提示不記錄（原本會記成內容「怎麼打」的打卡）。
# 後面多了任何內容（「打卡怎麼樣都要跑完5公里」「打卡的格式練習完成」）都照舊記錄。
_CHECKIN_ASK_RE = re.compile(
    r'^打卡(?:'
    r'(?:要|該|應該|到底)?(?:怎麼|怎樣|如何)(?:用|打|寫|使用|弄|補打?)?'
    r'|的(?:格式|指令|方法|方式|用法)(?:是什麼|是啥)?'
    r'|(?:的時候)?要(?:寫|打|輸入)什麼'
    r'|是(?:什麼|啥|幹嘛)'
    r'|有(?:用|效)(?:嗎|沒有?)'
    r')[嗎呢啊\s?？!！。.~～]*$')
# 「打卡機壞了」講的是打卡機，不是打卡；只認明顯在講機器的字，
# 「打卡機能訓練30分鐘」「打卡機場跑步」「打卡機在跑步機旁邊 跑了30分鐘」照舊記錄
_CHECKIN_MACHINE_RE = re.compile(r'^打卡機(?=[壞好又怎不故當]|在哪|在那)')

# 「叫我＋常見動作／時間」是在講話，不是改暱稱（暱稱是目標／打卡的 key，改錯會對不上）
_NICK_DENY_RE = re.compile(
    r'^(?:起床|起來|一下|一聲|吃飯|吃藥|回家|回來|回去|幫忙|過去|過來|出來|進來|下來|上來|下樓|上樓|出門'
    r'|去|的|們|幹嘛|幹麻|做什麼|怎麼|什麼|等|別|不要|不用'
    r'|明天|今天|後天|早上|中午|下午|晚上|晚點|待會'
    r'|來(?:的|了|幫|吃|看|接|拿|一下))'
    r'|(?:嗎|吧|呢)[?？!！]*$'
)
_NICK_USAGE = "改暱稱請輸入「叫我 暱稱」，暱稱中間不要有空格\n例：叫我 小明"


def _parse_nickname(text: str):
    """「叫我 xxx」→ ("set", 暱稱)／("usage", None)；不是在改暱稱回 None（繼續往下比對）。
    有沒有空格都收，但只收一個短名字：沒空格的中文最多 4 個字，
    再長多半是句子（「叫我老公下班來接我」）。"""
    m = re.match(r'^叫我(\s*)(\S.*)$', text, re.DOTALL)
    if not m:
        return None
    spaced, name = bool(m.group(1)), m.group(2).strip()
    if _NICK_DENY_RE.search(name):
        return None
    if re.search(r'\s', name):
        return ("usage", None)
    if len(name) <= (12 if spaced or name.isascii() else 4):
        return ("set", name)
    return None


# 倒數分支用的日期樣式：跟 dispatch.py 的倒數指令同一個
_COUNTDOWN_DATE_RE = re.compile(_DISPATCH_DATE)

# 「[日期]…嗎」要再帶到跟天氣有關的字才算問天氣（「明天有空嗎」不是）
_WEATHER_HINT_RE = re.compile(r'冷|熱|涼|暖|雨|晴|陰|風|雪|傘|外套|穿|曬|太陽|濕|悶')
# 整句就只是講天氣的陳述（「記得帶傘」「外面在下雨」「今天天氣真好」）才不回預報；
# 多了地點、日期、問句或第二個子句（「天氣好熱 高雄明天天氣」「下雨了沒」）都照舊回天氣。
# 「天氣真好」後面只放行「我們／大家…」開頭、又不帶天氣字或疑問的聊天
_WEATHER_CHAT_RE = re.compile(
    r'(?:'
    r'(?:大家|出門|要)?記得(?:要)?帶傘'
    r'|(?:外面)?(?:正?在下雨了?|下雨了)'
    r'|(?:今天|昨天|上星期[天日]|上禮拜[天日]|上週日)?天氣(?:真|很|超|好|蠻|挺)?(?:好|棒|讚|不錯)(?!像)'
    r'(?:(?:我們|大家|一起)(?:(?!天氣|雨|傘|氣溫|溫度|穿|冷|熱|查|預報|嗎|呢|[?？]).)*)?'
    r')[喔哦啊耶欸啦呀唷～~！!。.\s]*')

_BMI_USAGE = "請傳「BMI 身高 體重」\n例：BMI 165 55"


def _dispatch_keyword_leads(text: str) -> bool:
    """try_dispatch 會命中的那個關鍵字是不是在句首。
    用在「@小棉襖 一長句話」：關鍵字夾在句子中間就是聊天，不是指令。
    讀不到 dispatch 的表就回 True（照舊交給 try_dispatch 決定）。"""
    try:
        import dispatch as _dispatch
        for name in ("_SIMPLE_HANDLERS", "_DAILY_HANDLERS", "_IMAGE_HANDLERS"):
            for pattern, _handler in getattr(_dispatch, name):
                m = pattern.search(text)
                if m:
                    return m.start() == 0
    except Exception:
        pass
    return True


_NO_SOURCE = object()


def _origin_id(source):
    """請求是從哪個聊天室來的：群組／多人聊天室回該 id，1:1 回本人 user_id；判斷不出來回 None"""
    for attr in ("group_id", "room_id", "user_id"):
        value = getattr(source, attr, None)
        if isinstance(value, str) and value:
            return value
    return None


def _push_messages(messages: list, source=_NO_SOURCE):
    """Push messages to the default group, or back to the chat that `source` came from."""
    if source is _NO_SOURCE:
        gid = os.environ.get("LINE_GROUP_ID", "")
        if gid:
            from line_push import push_messages
            push_messages(gid, messages)
        return
    to = _origin_id(source)
    if not to:
        # 不知道該回哪裡時寧可不送：私訊的內容不能退回去推到家庭群組
        _logging.warning("delayed push dropped: request origin unknown")
        return
    from line_push import push_messages
    push_messages(to, messages)


def _async_push_back(source, reply_token: str, placeholder: str, fn, *args):
    """跟 _async_push 一樣先回 placeholder、背景跑 fn 再推播，但結果送回發問的聊天室。
    家庭群組的請求原封不動交給 _async_push（行為與先前完全相同）。"""
    to = _origin_id(source)
    if to and to == os.environ.get("LINE_GROUP_ID", "").strip():
        _async_push(reply_token, placeholder, fn, *args)
        return
    from line_push import reply_text as _rt
    _rt(reply_token, placeholder)

    def _run():
        try:
            result = fn(*args)
            if isinstance(result, tuple):
                text_r, img_r = result[0], result[1] if len(result) > 1 else None
            else:
                text_r, img_r = result, None
            msgs = []
            if text_r:
                msgs.append({"type": "text", "text": str(text_r)[:4900]})
            if img_r:
                msgs.append({"type": "image", "originalContentUrl": img_r, "previewImageUrl": img_r})
            if msgs:
                _push_messages(msgs, source=source)
        except Exception as exc:
            _logging.warning("async push (origin) failed: %s", type(exc).__name__)
            send_telegram_alert(f"async_push 失敗：{type(exc).__name__}")
    threading.Thread(target=_run, daemon=True).start()


def _source_allowed(source) -> bool:
    """只服務自己的群組。所有資料（暱稱、記憶、記事、目標）都是單一群組共用，
    外人私訊或把 bot 拉進別的群，都不能讀寫這些資料或觸發推播。
    - 群組訊息：group_id 必須等於 LINE_GROUP_ID
    - 1:1 私訊：user_id 必須列在 ALLOWED_USER_IDS（逗號分隔，可留空＝不收私訊）
    - LINE_GROUP_ID 沒設定時維持舊行為（全部放行）並記警告，避免設定缺漏讓 bot 整個不回
    """
    allowed_group = os.environ.get("LINE_GROUP_ID", "").strip()
    if not allowed_group:
        _logging.warning("LINE_GROUP_ID 未設定：不檢查訊息來源")
        return True
    group_id = getattr(source, "group_id", None)
    if group_id:
        return group_id == allowed_group
    if getattr(source, "room_id", None):
        return False
    user_id = getattr(source, "user_id", None)
    allowed_users = {u.strip() for u in os.environ.get("ALLOWED_USER_IDS", "").split(",") if u.strip()}
    return bool(user_id) and user_id in allowed_users


def handle_message(event):
    if not _source_allowed(event.source):
        return
    text = event.message.text.strip()
    reply_token = event.reply_token
    source = event.source
    group_id = getattr(source, 'group_id', None)
    user_id = getattr(source, 'user_id', None)

    # ── 去除 @bot 前綴（群組裡 @小棉襖 打卡 xxx 也能正常觸發）──
    addressed = False  # 有 @ 到 bot；去掉前綴後文字裡就不一定還有 bot 名字了
    for prefix in (f"@{BOT_DISPLAY_NAME}", f"@{BOT_NAME}", "@小棉襖"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            addressed = True
            break

    # ── 引用（回覆）小棉襖的訊息：視為點名，並把被引用那句帶進 context ──
    #    LINE：message.quotedMessageId（SDK: quoted_message_id）。引用別人／查不到／Sheet 失敗 → 照舊邏輯。
    quoted_text = None
    try:
        import sent_messages
        sent_messages.current_group.set(group_id)
        qid = getattr(event.message, "quoted_message_id", None)
        if isinstance(qid, str) and qid:
            hit = sent_messages.lookup(qid, group_id)
            if hit:
                addressed = True
                quoted_text = hit.get("text") or None
    except Exception as exc:
        _logging.warning("quoted-reply check failed (ignored): %s", exc)

    # ── 明確的「前綴＋參數」指令（找歌/查電影/…）：要比 try_dispatch 先跑，
    #    否則 try_dispatch 裡不帶 ^ 的字（貓貓、笑話、NASA…）會搶走「查電影 貓貓」──
    cmd_reply = run_regex_commands(text)
    if cmd_reply is not None:
        reply(reply_token, cmd_reply)
        return

    # Rate limiting (30 requests / 60s per user)
    if user_id and not rate_limit_check(user_id, max_requests=30, window_seconds=60):
        reply(reply_token, "⏳ 你發太快了，請稍後再試 👋")
        return

    # ── 整句完全相符的指令（查目標／進度／待辦／配額…）：比關鍵字表、比「打卡」前綴都優先 ──
    #    例外：正在等翻譯內容（剛打過「翻 日文」）時，「進度」「目標」是要翻的字，留給最後的待翻譯分支。
    translate_pending = text in _TEXT_DISPATCH and bool(user_id) and translate_get(user_id) is not None
    exact_reply = None if translate_pending else run_text_commands(text)
    if exact_reply is not None:
        reply(reply_token, exact_reply)
        return

    # ── Fast-path: simple stateless dispatch ──
    # 前綴指令（打卡 xxx、提醒我 xxx…）留給下面的 elif；
    # 點名小棉襖的長句、關鍵字又不在句首，是聊天不是指令。
    addressed_chat = addressed and len(text) > 8
    if _PREFIX_CMD_RE.match(text) or (addressed_chat and not _dispatch_keyword_leads(text)):
        disp_text, disp_img = None, None
    else:
        disp_text, disp_img = try_dispatch(text)
    if disp_text is not None:
        if disp_img:
            from line_push import reply_image_with_text
            reply_image_with_text(reply_token, disp_img, disp_text)
        else:
            reply(reply_token, disp_text)
        return

    # 聊天記錄、對話記憶、最後活動時間都是群組共用（週回顧、每日總結、@ 對話的上下文、沉默偵測），
    # 1:1 私訊不寫進去，否則私下講的話會出現在群組
    in_group = bool(group_id)

    # Update last activity + log message in background
    if in_group:
        threading.Thread(target=update_last_activity, daemon=True).start()

    reply_text = None
    reply_image_url = None
    was_conversation = False

    member_label = get_member_label(group_id, user_id)
    if in_group:
        _remember(member_label, text)
        if _should_log(text):
            threading.Thread(
                target=_log_and_compact, args=(member_label, text), daemon=True
            ).start()

    # ── 記事本 & 連結庫 ──
    if handle_notebook_command(reply_token, text, member_label, reply):
        return
    if handle_link_command(reply_token, text, member_label, reply, addressed=addressed):
        return

    # ── 指令清單 ──
    if text in ("指令", "說明", "幫助", "help", "功能"):
        reply_text = _HELP_TEXT

    # ── 隱藏指令 ──
    elif text == "!groupid":
        reply_text = f"Group ID: {group_id or '非群組訊息'}"

    elif text == "!測試早安":
        _origin = _origin_id(source)
        if not _origin or _origin != os.environ.get("LINE_GROUP_ID", "").strip():
            # send_morning_greeting 只會推到家庭群組（weather.py 不收目的地），私訊不能借它推進群組
            reply_text = "這個指令只能在家庭群組裡用，私訊不會推早安訊息 🙏"
        else:
            _cd_key = f"cd:test_greeting:{_origin}"
            _in_cooldown = False
            try:
                from state import kv_get, kv_set
                _in_cooldown = bool(kv_get(_cd_key))
                if not _in_cooldown:
                    kv_set(_cd_key, 1, ttl_seconds=60)
            except Exception:
                _in_cooldown = False  # 狀態庫壞了就放行，不讓指令跟著壞
            if _in_cooldown:
                reply_text = "剛剛才測試過，請等 1 分鐘再試 ⏳"
            else:
                reply_text = "⏳ 生成早安訊息中..."
                threading.Thread(target=send_morning_greeting, daemon=True).start()

    elif text == "!測試總結":
        import traceback
        _goal_sheet_id = os.environ.get("GOAL_SHEET_ID", "")
        lines = ["🔍 每日總結診斷報告\n"]
        lines.append(f"GOAL_SHEET_ID: {'✅ 已設定' if _goal_sheet_id else '❌ 未設定'}")
        try:
            logs = get_today_chat_logs()
            lines.append(f"今天聊天記錄: {len(logs)} 則")
            if logs:
                speakers = {m for m, _ in logs}
                lines.append(f"說話成員: {', '.join(speakers)}")
                for m, msg in logs[:5]:
                    lines.append(f"  • {m}: {msg[:30]}...")
                if len(logs) > 5:
                    lines.append(f"  ... 還有 {len(logs)-5} 則")
            else:
                lines.append("⚠️ 沒有讀到今天的聊天記錄")
                lines.append("可能原因：")
                lines.append("  1. Google Sheet 沒有「聊天記錄」tab")
                lines.append("  2. 今天還沒有對話被記錄")
                lines.append("  3. Google OAuth 認證失敗")
        except Exception as exc:
            lines.append(f"❌ 讀取聊天記錄失敗: {type(exc).__name__}: {exc}")
            lines.append(traceback.format_exc()[-300:])
        reply_text = "\n".join(lines)

    elif m := re.match(r'^!設星座\s+(\S+)\s+(.+)$', text):
        nick_target, sign_input = m.group(1).strip(), m.group(2).strip().rstrip("座")
        matched = next((k for k in _ZODIAC if k.rstrip("座") == sign_input or k == sign_input), None)
        if matched:
            ok = set_zodiac_by_nickname(nick_target, matched)
            reply_text = f"✅ {nick_target} → {matched}" if ok else f"找不到暱稱「{nick_target}」，請確認他有登記「叫我」"
        else:
            reply_text = f"不認識「{sign_input}」，請用：{'、'.join(_ZODIAC.keys())}"

    elif text == "!查星座":
        members = get_all_zodiacs()
        if members:
            lines = ["🔮 目前星座綁定："]
            for _, nick, zodiac in members:
                lines.append(f"  {nick}：{zodiac}")
            reply_text = "\n".join(lines)
        else:
            reply_text = "還沒有人綁定星座"

    elif text == "!查暱稱":
        nicks = get_all_nicknames()
        if nicks:
            lines = ["👤 已登記暱稱："]
            for uid, nick in nicks:
                lines.append(f"  {nick}：{uid}")
            reply_text = "\n".join(lines)
        else:
            reply_text = "還沒有人登記暱稱"

    elif m := re.match(r'^!設暱稱\s+(\S+)\s+(.+)$', text):
        nick_target, uid = m.group(1).strip(), m.group(2).strip()
        if uid.startswith("U") and len(uid) > 10:
            ok = set_nickname(uid, nick_target)
            reply_text = f"✅ 已將 {uid} 設為「{nick_target}」" if ok else "設定失敗 😢"
        else:
            reply_text = f"userId 格式不對：{uid}（應該是 U 開頭的長字串）"

    elif m := re.match(r'^!設生日\s+(\S+)\s+(\d{1,2})[/月](\d{1,2})$', text):
        nick_b, mo, dy = m.group(1), m.group(2).zfill(2), m.group(3).zfill(2)
        ok = set_birthday_by_nickname(nick_b, f"{mo}-{dy}")
        reply_text = f"🎂 {nick_b} 生日設為 {mo}/{dy}" if ok else f"找不到暱稱「{nick_b}」"

    elif m := re.match(r'^!測試語音回覆\s*(.+)$', text):
        # 測試用 reply_token 直接回覆 AudioMessage（與 Family Bot 相同方式）
        to_speak = m.group(1).strip()[:10]  # 限制短文字避免超時
        base_url = os.environ.get("RENDER_EXTERNAL_URL", "")
        if not base_url:
            reply_text = "🔊 需要設定 RENDER_EXTERNAL_URL"
        else:
            try:
                from api_helpers import text_to_speech, save_tts_audio
                tts_result = text_to_speech(to_speak, "zh-TW")
                if tts_result:
                    audio_bytes, mime = tts_result
                    fname = save_tts_audio(audio_bytes, mime)
                    duration = min(len(to_speak) * 300 + 1000, 60000)
                    audio_url = f"{base_url}/tts/{fname}"
                    # 直接 reply AudioMessage（不先發文字）
                    from linebot.v3.messaging import AudioMessage
                    from line_push import reply_audio
                    reply_audio(event.reply_token, audio_url, duration)
                    # reply_token 已經用掉：直接結束，不能再往下掉進 @ 對話（會失敗改 push，回兩次）
                    return
                else:
                    reply_text = "🔊 語音生成失敗"
            except Exception as exc:
                import logging
                logging.exception("測試語音回覆失敗: %s", exc)
                reply_text = f"🔊 測試失敗: {exc}"

    # ── TTS 語音 ──
    # 指令字後面要有空白或冒號（README：說 [文字]）；「說真的…」「讀書好累」是聊天，不能唸給全群聽
    elif m := re.match(r"^(?:念|唸|說|讀)(?:出來)?(?:\s+|\s*[:：]\s*)(\S.*)", text, re.DOTALL):
        to_speak = m.group(1).strip()
        base_url = os.environ.get("RENDER_EXTERNAL_URL", "")
        if not base_url:
            reply_text = "🔊 需要設定 RENDER_EXTERNAL_URL 才能發送語音"
        else:
            # 同步生成 + reply_audio（與 Family Bot 相同方式，避免 push_message 發 AudioMessage 的問題）
            try:
                from api_helpers import text_to_speech, save_tts_audio
                from line_push import reply_audio
                tts_result = text_to_speech(to_speak, "zh-TW")
                if tts_result:
                    audio_bytes, mime = tts_result
                    fname = save_tts_audio(audio_bytes, mime)
                    duration = min(len(to_speak) * 300 + 1000, 60000)
                    audio_url = f"{base_url}/tts/{fname}"
                    reply_audio(event.reply_token, audio_url, duration)
                    # reply_token 已經用掉：直接結束，不能再往下掉進 @ 對話（會失敗改 push，回兩次）
                    return
                else:
                    reply_text = "🔊 語音合成暫時失敗，請稍後再試 😢"
            except Exception as exc:
                import logging
                logging.exception("TTS failed: %s", exc)
                reply_text = "🔊 語音發送時出錯"

    # ── 積分榜 ──
    elif text in ("積分", "本週積分", "答題積分", "quiz積分"):
        scores = get_quiz_scores()
        if scores:
            ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
            lines = ["🏆 本週答題積分："]
            medals = ["🥇", "🥈", "🥉"]
            for i, (nick, s) in enumerate(ranked):
                m_icon = medals[i] if i < 3 else "  "
                lines.append(f"{m_icon} {nick}：{s} 題")
            reply_text = "\n".join(lines)
        else:
            reply_text = "本週還沒有人答對過題目，輸入「來一題」開始！"

    # ── 本週總結 ──
    elif text in ("本週總結", "週總結", "本週回顧"):
        logs = get_week_chat_logs()
        if logs:
            sample = logs[-80:]
            chat_text = "\n".join(f"{n}：{m}" for n, m in sample)
            _async_push_back(source, reply_token, "📝 Gemini 整理中...", lambda: call_gemini(
                f"以下是朋友群最近一週的聊天記錄（節選）：\n{chat_text}\n\n"
                "請用輕鬆幽默的語氣，100字以內，整理這週大家聊了什麼、有什麼有趣的事，繁體中文。"
            ) or "這週大家都很忙，聊得不多 😅")
            return
        else:
            reply_text = "這週還沒有聊天記錄"

    # ── 暱稱登記 ──
    elif nick_cmd := _parse_nickname(text):
        if nick_cmd[0] == "usage":
            reply_text = _NICK_USAGE
        else:
            nickname = nick_cmd[1]
            ok = set_nickname(user_id, nickname)
            reply_text = f"好的！之後叫你「{nickname}」了 👋" if ok else "登記失敗，等一下再試 😢"

    # ── 星座綁定 ──
    # 「我是學生」不是在綁星座：要嘛是認得的星座，要嘛以「座」結尾才進來
    elif (m := re.match(r'^我是\s*(.{2,3}座?)$', text)) and (
            m.group(1).endswith("座") or m.group(1).strip() in _ZODIAC):
        sign_input = m.group(1).strip().rstrip("座")
        matched = next((k for k in _ZODIAC if k.rstrip("座") == sign_input or k == sign_input + "座" or k == sign_input), None)
        if matched and user_id:
            ok = set_zodiac(user_id, matched)
            reply_text = f"✅ 已幫你綁定「{matched}」！\n之後輸入「今日運勢」會自動幫你出來 🔮" if ok else "綁定失敗，等一下再試 😢"
        elif matched is None:
            signs = " / ".join(_ZODIAC.keys())
            reply_text = f"不認識這個星座，請用：\n{signs}"

    # ── 十日目標：設目標 ──
    # 原本硬性要求冒號，打「設目標 讀英文」bot 會完全不回應，看起來像壞掉。
    # 現在冒號、空格、或直接接內容都吃，格式不對也會回提示而不是沉默。
    elif re.match(r'^設目標', text):
        if _GOAL_CHAT_RE.match(text):
            reply_text = _GOAL_USAGE
        else:
            reply_text = handle_set_goals(member_label, text)

    # ── 十日目標：我的打卡（「打卡記錄」要排在「打卡」前綴之前，否則會被記成一筆打卡）──
    elif text in ("我的打卡", "打卡記錄", "我打了幾天"):
        cycle_id, day, total = get_cycle_info()
        stats = get_checkin_stats(cycle_id)
        checked = sorted(stats.get(member_label, []))
        streak = get_streak(member_label)
        if not checked:
            reply_text = "你這週期還沒打卡喔！快去打卡 💪\n指令：打卡 今天做了XXX"
        else:
            bar = "".join("🟩" if d in set(checked) else "⬜" for d in range(1, total + 1))
            days_str = "、".join(f"第{d}天" for d in checked)
            streak_line = f"🔥 目前連續 {streak} 天" if streak >= 2 else ""
            lines = [
                f"📋 {member_label} 的打卡記錄",
                f"{bar}  {len(checked)}/{total} 天",
                days_str,
            ]
            if streak_line:
                lines.append(streak_line)
            reply_text = "\n".join(lines)

    # ── 十日目標：打卡 ──
    elif _CHECKIN_CHAT_RE.match(text) or _CHECKIN_ASK_RE.match(text):
        reply_text = _CHECKIN_HINT

    elif text.startswith("打卡") and text != "打卡進度" and not _CHECKIN_MACHINE_RE.match(text):  # 「打卡進度」只會在等翻譯內容時走到這裡
        try:
            cycle_id, _, _ = get_cycle_info()
            goals_dict = get_goals(cycle_id)
            user_goals = goals_dict.get(member_label)
            reply_text = handle_checkin(member_label, text, user_goals)
        except Exception as exc:
            import logging
            logging.exception("handle_checkin error for %s: %s", member_label, exc)
            reply_text = f"打卡處理時出錯：{type(exc).__name__}，請稍後再試 😢"

    # ── 十日目標：完成單項目標 ──
    elif text.startswith("完成 "):
        goal_input = text[3:].strip()
        cycle_id, _, _ = get_cycle_info()
        from goal_tracker import SheetsUnavailable
        try:
            user_goals = get_goals(cycle_id, strict=True).get(member_label, [])
        except SheetsUnavailable:
            user_goals = None
        if user_goals is None:
            reply_text = "⚠️ 現在讀不到試算表，不是你沒設目標。請稍後再試一次。"
        elif not user_goals:
            reply_text = "你這週期還沒設目標，先輸入：設目標：目標1 / 目標2"
        else:
            matched = None
            for g in user_goals:
                if goal_input.lower() in g.lower() or g.lower() in goal_input.lower():
                    matched = g
                    break
            if matched:
                from goal_tracker import complete_goal
                if complete_goal(member_label, matched):
                    reply_text = f"✅ 已將「{matched}」標記為完成！"
                else:
                    reply_text = "標記失敗，請稍後再試 😢"
            else:
                goals_preview = "\n".join(f"  • {g}" for g in user_goals)
                reply_text = f"找不到符合的目標，你的目標是：\n{goals_preview}"

    # ── 十日目標：查詢 ──




    elif re.match(r'^幫我想目標', text):
        reply_text = handle_suggest_goals(member_label, text)

    # ── 趣味功能（fallback for partial matches not caught by dispatch）──
    # ── 待辦 ──
    # 「提醒太后明天買菜」：沒空白時只認「成員名＋日期／時段」，其他照舊當聊天
    elif re.match(r'^提醒(我|\s)', text) or is_unspaced_reminder(text):
        reply_text = handle_add_todo(member_label, text, private=not in_group)


    elif re.match(r'^完成待辦', text):
        reply_text = handle_complete_todo(member_label, text) or "格式：完成待辦 [事項名稱]"

    # ── 以下五個是「前綴＋自由內容」：要排在倒數／匯率／天氣／加班好累這些關鍵字分支之前，
    #    否則「摘要 …距離約300公里…」「改寫 我今天加班好累」會被關鍵字搶走 ──
    # ── 翻譯 ──
    elif re.match(r'^翻\s', text):
        reply_text = handle_translate(user_id, text)

    # ── 摘要 ──
    elif m := re.match(r'^摘要\s*(.+)$', text, re.DOTALL):
        tldr_arg = m.group(1).strip()
        # 網址後面只補一句短話（「幫我看」「謝謝」）才拿掉；後面貼了文章全文要一起傳，
        # fetch_tldr 不會自己去抓網址
        if (um := re.match(r'(https?://\S+)\s+(.*)$', tldr_arg, re.DOTALL)) \
                and "\n" not in um.group(2) and len(um.group(2)) < 30 and "://" not in um.group(2):
            tldr_arg = um.group(1)
        reply_text = fetch_tldr(tldr_arg)

    # ── YouTube 搜尋 ──
    elif m := re.match(r'^找影片\s+(.+)$', text, re.MULTILINE):
        _async_push_back(source, reply_token, "🎬 搜尋影片中...", fetch_youtube, m.group(1).strip())
        return

    # ── 改寫文案 ──
    elif m := re.match(r'^改寫\s+(.+)$', text, re.DOTALL):
        _async_push_back(source, reply_token, "✍️ 改寫中，請稍候...", rewrite_text, m.group(1).strip())
        return

    # ── 投票 ──
    elif (vote_result := handle_vote(text, group_id, member_label)) is not None:
        reply_text = vote_result

    # 「倒數」開頭，或「距離／還有幾天」加上日期才算倒數；
    # 「距離上次回家已經三個月了」「年假還有幾天」是聊天。
    elif text.startswith("倒數") or (
            re.search(r'還有幾天|距離', text) and _COUNTDOWN_DATE_RE.search(text)):
        reply_text = handle_countdown(text)

    # ── 實用功能 ──
    elif re.search(r'匯率|美金|日幣|人民幣|換錢|外幣', text):
        reply_text = get_exchange_rate(text)

    # ── 天氣 ──
    elif (
        any(k in text for k in ("天氣", "下雨", "會下雨", "帶傘", "氣溫", "溫度", "適合出門", "出門嗎"))
        or (_parse_date_offset(text) and ("嗎" in text or "?" in text or "？" in text)
            and _WEATHER_HINT_RE.search(text))
    ) and not _WEATHER_CHAT_RE.fullmatch(text):
        reply_text = get_weather_v2(text)

    # ── 找歌 ──

    # ── 查電影 ──

    # ── 電影台詞 ──

    # ── 在哪看 ──

    # ── 今日運動 / 找運動 ──
    # ── 來一題（A/B/C/D 選擇題）──
    elif (quiz_result := handle_quiz(text, group_id, member_label)) is not None:
        reply_text = quiz_result


    # ── 今日調酒 ──
    # ── 動漫語錄 ──

    # ── 我好無聊 ──

    # ── 川普語錄 ──

    # ── 查超英 ──

    # ── 隨機梗圖 ──
    elif text == "隨機梗圖":
        meme_text, meme_url = fetch_meme()
        reply_text = meme_text
        reply_image_url = meme_url

    # ── 諾里斯 ──

    # ── 國家資訊 ──

    # ── 找書 ──

    # ── 動漫圖 ──
    elif text == "動漫圖":
        reply_text, reply_image_url = fetch_waifu()

    # ── 激勵名言 ──
    elif text in ("激勵名言", "今日名言"):
        q = fetch_quotable()
        reply_text = q if q else "✨ 今天也要加油！"

    # ── 寶可夢詳細 ──
    # 整句只是「寶可夢好好玩／好可愛／是什麼」這種聊天才不查；其餘照舊（中文名會回「找不到…」提示）
    elif (m := re.match(r'^寶可夢\s*(.+)$', text, re.MULTILINE)) and not re.fullmatch(
            r'寶可夢(?:(?:好|很|超|真|太|也太|蠻)?(?:好玩|可愛|好看|好笑|無聊|厲害)|是什麼)'
            r'[了耶啊喔欸啦呀\s?？!！。.~～]*', text):
        poke_arg = m.group(1).strip()
        # 「寶可夢Pikachu!」：英文名後面的標點不是名字的一部分
        if pm := re.fullmatch(r'([A-Za-z0-9-]+)[!！?？~～。.]+', poke_arg):
            poke_arg = pm.group(1)
        result = fetch_pokemon_detail(poke_arg)
        if isinstance(result, tuple):
            reply_text, reply_image_url = result
        else:
            reply_text = result

    # ── 日文字典 ──




    # ── 西班牙文字典 ──


    # ── 日文問題 ──
    elif (jp := handle_japanese_question(text)):
        reply_text = jp

    # ── 關鍵字回覆（隨機觸發避免煩人）──
    elif re.search(r'特休|年假|請假|休假', text) and random.random() < 0.65:
        reply_text = handle_leave(text)

    elif re.search(r'加班', text) and random.random() < 0.6:
        reply_text = handle_overtime(text)

    elif re.search(r'好累|超累|累死|累爆', text) and random.random() < 0.55:
        reply_text = handle_tired(text)

    elif re.search(r'吃什麼|午餐|晚餐|要吃', text) and random.random() < 0.65:
        reply_text = handle_food(text)

    elif re.search(r'出去玩|要去玩|去旅遊|旅行', text) and random.random() < 0.7:
        reply_text = handle_travel(text)

    # ── BMI ──
    elif m := re.match(r'^BMI\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)$', text, re.IGNORECASE):
        h, w = float(m.group(1)), float(m.group(2))
        if h <= 0 or w <= 0:  # 身高 0 會除以零
            reply_text = _BMI_USAGE
        else:
            r2 = calc_bmi(h, w)
            reply_text = f"⚖️ BMI 計算\n身高 {h}cm / 體重 {w}kg\n\nBMI：{r2['bmi']}\n{r2['category']}"

    elif re.match(r'^BMI$', text, re.IGNORECASE):
        reply_text = _BMI_USAGE

    # ── 熱量 ──

    # ── 消耗熱量 ──
    elif m := re.match(r'^消耗熱量\s+(.+?)(?:\s+(\d+)分鐘?)?$', text):
        activity = m.group(1).strip()
        duration = int(m.group(2)) if m.group(2) else 30
        reply_text = fetch_calories_burned(activity, duration)

    # ── 金價 ──

    # ── 天文冷知識 ──

    # ── 數字冷知識 ──

    # ── 食譜 [食材] ──

    # ── QR Code ──
    # 整句只是在問 QR code 在哪／怎麼掃才不做圖；其餘照舊。
    # 「QR code: 網址」把 code 拿掉直接幫網址做，其他內容照部署版原樣編碼
    elif (m := re.match(r'^QR\s+(?:code\s*[:：]?\s*(?=https?://|www\.))?(.+)$', text, re.IGNORECASE | re.DOTALL)) \
            and not re.fullmatch(r'QR\s+codes?(?:\s*(?:在哪[裡裏兒]?|(?:要)?怎麼(?:掃|用|弄|做)?|是什麼|是啥))?'
                                 r'[\s?？嗎呢啊!！。.~～]*', text, re.IGNORECASE):
        url_or_text = m.group(1).strip()
        qr_text, qr_img = fetch_qr_code(url_or_text)
        reply_text = qr_text
        reply_image_url = qr_img

    # ── 縮網址 ──

    # ── 星座配對 ──
    elif m := re.match(r'^配對星座\s+(\S+)\s+(\S+)$', text):
        s1, s2 = m.group(1).strip(), m.group(2).strip()
        _async_push_back(source, reply_token, "💫 星座配對計算中...", match_zodiac, s1, s2)
        return


    # ── 新聞 ──

    # ── 隨機挑戰 ──
    elif re.search(r'隨機挑戰|幫我想挑戰|給我挑戰', text):
        _async_push_back(source, reply_token, "🎯 出題中...", lambda: call_gemini(
            "幫我想一個有趣的7天個人小挑戰，適合上班族或學生，具體可執行，"
            "格式：\n🎯 本週挑戰：[挑戰名稱]\n\n每天要做：[具體行動]\n\n為什麼值得試：[一句話]\n\n加油！"
        ) or "🎯 本週挑戰：每天喝 2000ml 水\n\n每天要做：用水杯計量，睡前確認\n\n為什麼值得試：改善皮膚和精神狀態 💪")
        return

    # ── 去背（等待圖片） ──
    elif text == "去背":
        if user_id:
            remove_bg_set(user_id, True)
            reply_text = "請傳一張圖片，我幫你去背 🖼️"

    # ── 待翻譯輸入 ──
    elif user_id and translate_get(user_id) is not None:
        if text in ("取消", "算了", "不翻了"):
            translate_delete(user_id)
            reply_text = "好，取消翻譯 👌"
        else:
            lang_code = translate_get(user_id)
            translate_delete(user_id)
            reply_text = translate_text(text, lang_code)

    # ── 情緒回覆（提到小棉襖 + 有情緒關鍵詞，且還沒被其他指令處理）──
    if reply_text is None:
        from mood_replies import detect_mood, handle_mood_mention
        mood = detect_mood(text)
        if mood and (addressed or BOT_NAME in text or BOT_DISPLAY_NAME in text
                     or "機器人" in text or "小棉襖" in text or "bot" in text.lower()):
            reply_text = handle_mood_mention(text, member_label, mood)
            was_conversation = True

    # ── 被點名（一般對話，且還沒被其他指令處理）──
    if reply_text is None:
        if (addressed or BOT_NAME in text or BOT_DISPLAY_NAME in text
              or "機器人" in text or "小棉襖" in text or "bot" in text.lower()):
            reply_text = handle_mention(text, member=member_label, quoted=quoted_text)
            was_conversation = True

    if not reply_text and not reply_image_url:
        return

    from line_push import reply_text as _rt, reply_image as _ri
    if reply_text and reply_image_url:
        from line_push import reply_image_with_text
        reply_image_with_text(reply_token, reply_image_url, reply_text)
    elif reply_text:
        ok = _rt(reply_token, reply_text)
        # 使用者在等的 @ 對話：reply token 過期時改用 push 補送一次（會算 push 額度，只限這類）
        if not ok and was_conversation and group_id:
            _logging.warning("conversation reply failed, falling back to push to group")
            from line_push import push_text
            push_text(group_id, reply_text)
        # 小棉襖的對話回覆也進聊天記錄（D 欄＝bot），只限群組、只限 @ 對話；固定錯誤訊息不記
        if was_conversation and in_group and reply_text != _FIXED_LLM_ERROR:
            threading.Thread(target=_log_bot_reply, args=(reply_text,), daemon=True).start()
    elif reply_image_url:
        _ri(reply_token, reply_image_url)


def handle_audio(event):
    """Speech-to-text via Gemini, fallback to Shazam."""
    if not _source_allowed(event.source):
        return
    reply_token = event.reply_token
    message_id = event.message.id

    # Download audio from LINE Content API
    try:
        token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
        r = requests.get(
            f"https://api-data.line.me/v2/bot/message/{message_id}/content",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        r.raise_for_status()
        audio_bytes = r.content
    except Exception as e:
        reply(reply_token, f"🎤 語音下載失敗：{e}")
        return

    # Transcribe with Gemini
    transcript = ""
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    if gemini_key and audio_bytes:
        try:
            import base64
            audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
            # 金鑰放 header，不放 URL：requests 的錯誤訊息會帶完整 URL
            url = (
                "https://generativelanguage.googleapis.com/v1beta/"
                "models/gemini-2.5-flash:generateContent"
            )
            payload = {
                "contents": [{
                    "parts": [
                        {"text": "請把這段語音轉成文字，只給轉錄結果，不要任何解釋。如果是中文請用繁體中文。"},
                        {"inline_data": {"mime_type": "audio/mpeg", "data": audio_b64}},
                    ]
                }]
            }
            resp = requests.post(url, json=payload, headers={"x-goog-api-key": gemini_key}, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                transcript = "".join(p.get("text", "") for p in parts).strip()
        except Exception as e:
            # 不印例外字串（可能含 URL／金鑰），只記類別與狀態碼
            status = getattr(getattr(e, "response", None), "status_code", None)
            _logging.warning("[STT] Gemini error: %s status=%s", type(e).__name__, status)

    if transcript:
        reply(reply_token, f"🎙️ 語音轉文字：\n{transcript}")
        # Optionally: treat transcript as a text command
        # from linebot.v3.webhooks import TextMessageContent
        # fake_event = type('FakeEvent', (), {
        #     'reply_token': reply_token,
        #     'message': type('FakeMsg', (), {'text': transcript, 'mention': None})(),
        #     'source': event.source,
        # })()
        # handle_message(fake_event)
        return

    # Fallback: Shazam
    from handlers.media import handle_audio as _handle_audio
    _handle_audio(event, configuration)


def handle_image(event):
    """NSFW detection + background removal for image messages."""
    if not _source_allowed(event.source):
        return
    from handlers.media import handle_image as _handle_image
    _handle_image(event, configuration)


def handle_join(event):
    if not _source_allowed(event.source):
        return
    from handlers.join import handle_join as _handle_join
    _handle_join(event, configuration)

"""
LINE Group Bot — API helpers & command logic utilities.
Extracted from line_webhook.py to keep the webhook entry-point slim.
"""

import os
import re
import time
import base64
import random
import threading
import requests
from collections import deque
from datetime import datetime, timedelta
from goal_tracker import TW_TZ
from linebot.v3.messaging import Configuration

from goal_tracker import (
    get_cycle_info, set_goals, get_goals, add_checkin,
    get_checkin_stats, get_checkin_log, get_today_checkins, build_summary_text,
    get_nickname, set_nickname, update_last_activity,
    log_chat_message, get_memories, get_streak,
    get_last_cycle_id, get_next_cycle_id, get_next_cycle_start,
    add_personal_memory, get_personal_memories,
    add_todo, get_todos, complete_todo_by_content,
    get_zodiac, set_zodiac, get_all_zodiacs, set_zodiac_by_nickname,
    add_quiz_score, get_quiz_scores, get_week_chat_logs,
    set_birthday_by_nickname, get_today_birthdays,
    GOAL_SHEET_ID, _get_token, _sheets_get, _sheets_append, _sheets_update
)

from config import *
from handlers.goals import *
from handlers.todos import *
from handlers.games import *
from handlers.quick_replies import *

from line_push import push_messages, push_text

# Re-export weather/horoscope functions so existing imports keep working
from weather import (
    fetch_cat_image, fetch_dog_image, fetch_fox_image,
    fetch_shiba_image, fetch_animal_image, fetch_nasa_apod,
    fetch_random_pokemon, fetch_advice, handle_joke,
    handle_fun_fact,
    get_weather_v2, handle_who_pays,
    handle_draw_lots, handle_countdown, handle_fortune,
    _parse_date_offset, send_morning_greeting,
)
from horoscope import (
    fetch_horoscope, fetch_news, fetch_random_meal,
    fetch_random_movie, shazam_identify, remove_background, check_nsfw,
)



_SKIP_LOG = {
    "指令", "說明", "幫助", "help", "功能", "配額", "/配額", "api配額", "額度",
    "查目標", "看目標", "目標", "待辦", "查提醒", "查待辦",
    "今日打卡", "今天打卡了嗎", "誰打卡了", "上週期", "上次總結", "上輪總結",
    "進度", "今天第幾天", "幾天了", "打卡進度", "積分",
}


def _should_log(text: str) -> bool:
    if text.startswith("!"):
        return False
    if text in _SKIP_LOG:
        return False
    if re.match(r'^(叫我|我是|設目標[：:]|抽籤|幫我選|幫我決定|選一個|幫我想目標|QR\s|縮網址\s|找影片\s|改寫\s|配對星座\s|查日文\s|查西文\s|漢字\s|食譜\s|熱量\s|消耗熱量\s|BMI\s|寶可夢\s|找書\s|國家\s|投票\s|投[ABCD]$)', text, re.IGNORECASE):
        return False
    return True


from utils import call_gemini, call_ai, send_telegram_alert
from memory_store import build_context as build_memory_context
from weather import _daily_cached, _daily_cache_set, _rapid, _ninja, _QUOTA, _QUOTA_MSG, _get_recent_context
import logging
logger = logging.getLogger(__name__)


# ─── 翻譯快取（減少重複 API 呼叫）────────────────────────

_TRANSLATE_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_TRANSLATE_CACHE_MAX = 500
_TRANSLATE_CACHE_TTL = 3600


def _translate_cache_get(text: str, target: str) -> str | None:
    key = (text.strip().lower(), target)
    entry = _TRANSLATE_CACHE.get(key)
    if entry and time.time() - entry[1] < _TRANSLATE_CACHE_TTL:
        return entry[0]
    return None


def _translate_cache_set(text: str, target: str, result: str):
    key = (text.strip().lower(), target)
    _TRANSLATE_CACHE[key] = (result, time.time())
    if len(_TRANSLATE_CACHE) > _TRANSLATE_CACHE_MAX:
        _TRANSLATE_CACHE.pop(next(iter(_TRANSLATE_CACHE)))


# ─── 智慧翻譯：Gemini 為主，RapidAPI 為 fallback ───────────

def _already_chinese(text: str) -> bool:
    """漢字佔文字（不算數字、標點、空白）三成以上才算已經是中文。
    只看「有沒有非 ASCII」會把帶 é、°、彎引號的英文句也當成中文而不翻。"""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True  # 只有數字或符號，沒東西可翻
    cjk = sum(1 for c in letters if "\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf")
    return cjk / len(letters) >= 0.3


# RapidAPI 翻譯以前因為 NameError 從沒真的被呼叫過，線上實際一直只用 Gemini；
# 沒在線上驗證過（可能回簡體），所以只當 Gemini 失敗時的備援。
# 帳號沒訂閱或服務掛了的話，失敗一次就先停用該來源 10 分鐘，不要每一句都白等。
_TRANSLATE_COOLDOWN = 600
_translate_down_until: dict[str, float] = {}


def _translate_source_up(name: str) -> bool:
    return time.time() >= _translate_down_until.get(name, 0)


def smart_translate(text: str, target: str = "zh-TW") -> str:
    """快取 → Gemini → Gemini 沒結果才試 RapidAPI → 都失敗回原文。只有成功的翻譯會進快取。"""
    if not text or not text.strip():
        return text
    # 已經是中文直接回傳
    if _already_chinese(text):
        return text
    cached = _translate_cache_get(text, target)
    if cached is not None:
        return cached
    # 1. Gemini（線上一直實際在用的路）
    result = call_gemini(f"翻成繁體中文，只給翻譯結果：{text}")
    if result:
        _translate_cache_set(text, target, result)
        return result
    tl = target.split("-")[0] if "-" in target else target
    # config 的 _RAPIDAPI_KEYS 是底線開頭，import * 帶不進來；要用公開別名 RAPIDAPI_KEYS
    rapid_key = RAPIDAPI_KEYS[0] if RAPIDAPI_KEYS else ""
    # 2. 備援：OpenL Translate
    out = None
    if rapid_key and _translate_source_up("openl"):
        try:
            r = requests.post(
                "https://openl-translate.p.rapidapi.com/translate/bulk",
                headers={"Content-Type": "application/json", "x-rapidapi-host": "openl-translate.p.rapidapi.com", "x-rapidapi-key": rapid_key},
                json={"target_lang": tl, "text": [text]},
                timeout=8,
            )
            if r.status_code == 200:
                d = r.json()
                if isinstance(d, dict):
                    for k in ("translatedTexts", "translations", "translated_texts", "text", "result"):
                        v = d.get(k)
                        if v and isinstance(v, list) and v[0]:
                            out = v[0]
                            break
                elif isinstance(d, list) and len(d) > 0:
                    out = d[0]
        except Exception as _exc:
            logger.warning("API error: %s", _exc)
        if not (isinstance(out, str) and out.strip()):
            _translate_down_until["openl"] = time.time() + _TRANSLATE_COOLDOWN
    if isinstance(out, str) and out.strip():
        _translate_cache_set(text, target, out)
        return out
    # 3. 備援：Just Translated（目前 Yandex v1 回 410，保留待修復）
    out = None
    if rapid_key and _translate_source_up("just"):
        try:
            r = requests.get(
                "https://just-translated.p.rapidapi.com/",
                headers={"x-rapidapi-host": "just-translated.p.rapidapi.com", "x-rapidapi-key": rapid_key},
                params={"lang": tl, "text": text},
                timeout=3,
            )
            if r.status_code == 200:
                d = r.json()
                if isinstance(d, dict):
                    for k in ("translatedText", "translation", "text", "result", "translated"):
                        v = d.get(k)
                        if v and isinstance(v, str):
                            out = v
                            break
                elif isinstance(d, str):
                    out = d
        except Exception as _exc:
            logger.warning("API error: %s", _exc)
        if not (isinstance(out, str) and out.strip()):
            _translate_down_until["just"] = time.time() + _TRANSLATE_COOLDOWN
    if isinstance(out, str) and out.strip():
        _translate_cache_set(text, target, out)
        return out
    # 4. 都失敗：回原文，不進快取，下次還會再試
    return text


# ─── LINE helpers ─────────────────────────────────────────

def get_display_name(group_id, user_id):
    try:
        token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
        resp = requests.get(
            f"https://api.line.me/v2/bot/group/{group_id}/member/{user_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=8,
        )
        return resp.json().get("displayName", "某人")
    except Exception as _exc:
        logger.warning("get_group_member_profile error: %s", _exc)
        return "某人"


def get_member_label(group_id, user_id):
    nick = get_nickname(user_id)
    if nick:
        return nick
    return get_display_name(group_id, user_id)




# ─── Music ───────────────────────────────────────────────

def fetch_spotify_track(query: str) -> str:
    # 查不到就說查不到。不讓 AI 補「相關的歌」，它會編出不存在的歌名，
    # 而且格式跟真結果一模一樣（C2，2026-11-22）。
    d = _rapid("get", "spotify23.p.rapidapi.com", "/search",
               params={"q": query, "type": "tracks", "numberOfTopResults": "3"})
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return f"🎵 找不到「{query}」😢"
    try:
        items = d.get("tracks", {}).get("items", [])
        if not items:
            return f"🎵 找不到「{query}」相關的歌"
        lines = ["🎵 找到以下歌曲：\n"]
        for t in items[:3]:
            data = t.get("data", {})
            name = data.get("name", "")
            artists = data.get("artists", {}).get("items", [])
            artist = artists[0].get("profile", {}).get("name", "") if artists else ""
            lines.append(f"• {name} — {artist}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("[spotify] %s", e)
        return f"🎵 找不到「{query}」😢"


# ─── Movies ──────────────────────────────────────────────

def fetch_imdb(title: str) -> str:
    # 同上：電影年份、導演、主演有標準答案，查不到就說查不到，不讓 AI 生成。
    d = _rapid("get", "imdb8.p.rapidapi.com", "/title/find", params={"q": title})
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return f"🎬 查不到「{title}」😢"
    try:
        results = d.get("results", [])
        if not results:
            return f"🎬 找不到「{title}」"
        m = results[0]
        year = m.get("year", "")
        rating = m.get("starRating", {}).get("ratingValue", "")
        title_str = m.get("title", "")
        return (
            f"🎬 {title_str}（{year}）\n"
            f"⭐ {rating}/10" if rating else f"🎬 {title_str}（{year}）"
        )
    except Exception as e:
        logger.warning("[imdb] %s", e)
        return f"🎬 查不到「{title}」😢"


def fetch_movie_quote() -> str:
    d = _rapid("get", "movie-quote.p.rapidapi.com", "/", params={"count": "1"})
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return "🎬 沒有台詞，待會再試"
    try:
        q = d[0] if isinstance(d, list) else d
        content = q.get("quoteText") or q.get("quote", "")
        movie = q.get("quoteMovie") or q.get("movie", "")
        if not content:
            return "🎬 沒有台詞，待會再試"
        return f"🎬 「{content}」\n—《{movie}》"
    except Exception as _exc:
        logger.warning("movie quote error: %s", _exc)
        return "🎬 沒有台詞，待會再試"


def fetch_streaming(title: str) -> str:
    d = None
    for country in ["tw", "us"]:
        d = _rapid("get", "streaming-availability.p.rapidapi.com", "/shows/search/title",
                   params={"title": title, "country": country})
        if d and d is not _QUOTA:
            break
    if d is _QUOTA:
        return _QUOTA_MSG
    # 不用 Gemini 補。上架平台會變動，模型講不準，而且產出的格式跟真實
    # 查詢結果一模一樣，使用者完全分不出來。
    _gemini_streaming = lambda: f"🍿 查不到「{title}」的串流資訊"
    if not d:
        return _gemini_streaming()
    try:
        items = d if isinstance(d, list) else [d]
        if not items:
            return _gemini_streaming()
        show = items[0]
        title_show = show.get("title", title)
        services = show.get("streamingInfo", {})
        if not services:
            return _gemini_streaming()
        lines = [f"🍿《{title_show}》可在："]
        for svc in list(services.keys())[:5]:
            lines.append(f"  • {svc.capitalize()}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("[streaming] %s", e)
        return _gemini_streaming()


# ─── Exercise ────────────────────────────────────────────

_BODY_PARTS = {
    "背部": "back", "胸部": "chest", "腿部": "upper legs",
    "手臂": "upper arms", "肩膀": "shoulders", "腹部": "waist",
    "有氧": "cardio", "小腿": "lower legs",
}


def fetch_exercise(body_part: str = None) -> str:
    if body_part:
        en = _BODY_PARTS.get(body_part, body_part)
        data = _rapid("get", "exercisedb.p.rapidapi.com", f"/exercises/bodyPart/{en}",
                      params={"limit": "15", "offset": "0"})
    else:
        data = _rapid("get", "exercisedb.p.rapidapi.com", "/exercises",
                      params={"limit": "20", "offset": str(random.randint(0, 800))})
    if data is _QUOTA:
        return _QUOTA_MSG
    if not data or not isinstance(data, list):
        return "💪 找不到運動，待會再試"
    ex = random.choice(data)
    name = ex.get("name", "")
    bp = ex.get("bodyPart", "")
    target = ex.get("target", "")
    equipment = ex.get("equipment", "")
    return (
        f"💪 今日運動：{name}\n"
        f"部位：{bp}　目標：{target}\n"
        f"器材：{'徒手' if equipment == 'body weight' else equipment}"
    )


# ─── Trivia ──────────────────────────────────────────────

def fetch_trivia() -> str:
    d = _ninja("/v1/trivia")
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d or not isinstance(d, list):
        return "🧠 題庫暫時關閉，待會再試"
    q = d[0]
    return (
        f"🧠 來一題！（{q.get('category', '')}）\n\n"
        f"{q.get('question', '')}\n\n"
        f"答案：{q.get('answer', '')}"
    )


# ─── Cocktail ────────────────────────────────────────────

def _format_cocktail(drink_name: str, category: str, ingredients: list, instructions: str) -> str:
    ings_str = "、".join(ingredients[:8])
    zh_steps = call_gemini(
        f"把以下調酒做法翻成繁體中文，條列步驟，簡潔，不超過150字：\n{instructions}"
    ) if instructions else ""
    lines = [f"🍹 {drink_name}"]
    if category:
        lines[0] += f"（{category}）"
    lines.append(f"材料：{ings_str}")
    if zh_steps:
        lines.append(f"\n做法：\n{zh_steps}")
    elif instructions:
        lines.append(f"做法：{instructions[:300]}")
    return "\n".join(lines)


def fetch_cocktail(name: str = None) -> str:
    params = {"name": name} if name else {}
    d = _ninja("/v1/cocktail", params=params)
    if d is _QUOTA:
        return _QUOTA_MSG
    if d and isinstance(d, list):
        c = d[0]
        return _format_cocktail(
            c.get("name", ""), "",
            c.get("ingredients", []),
            c.get("instructions", ""),
        )
    # Fallback to TheCocktailDB
    try:
        url = "https://www.thecocktaildb.com/api/json/v1/1/random.php"
        if name:
            url = f"https://www.thecocktaildb.com/api/json/v1/1/search.php?s={name}"
        r = requests.get(url, timeout=8)
        drink = r.json()["drinks"][0]
        ings = [drink[f"strIngredient{i}"] for i in range(1, 16) if drink.get(f"strIngredient{i}")]
        return _format_cocktail(
            drink["strDrink"], drink.get("strCategory", ""),
            ings, drink.get("strInstructions", ""),
        )
    except Exception as _exc:
        logger.warning("cocktail error: %s", _exc)
        return "🍹 調酒師不在，待會再試"


# ─── Anime Quotes ────────────────────────────────────────

def _parse_anime_quote(item: dict) -> str | None:
    quote = item.get("quote") or item.get("content", "")
    char = item.get("char") or item.get("character", "")
    anime = item.get("anime") or item.get("title", "")
    # animechan.io v1 的 character / anime 是物件 {"id":…, "name":…}
    if isinstance(char, dict):
        char = char.get("name") or ""
    if isinstance(anime, dict):
        anime = anime.get("name") or ""
    if not quote:
        return None
    line = f"🌸 「{quote}」"
    if char:
        line += f"\n— {char}"
    if anime:
        line += f"《{anime}》"
    return line


def fetch_anime_quote() -> str:
    # Primary: animechan.io (free, no key)
    try:
        r = requests.get("https://animechan.io/api/v1/quotes/random", timeout=8)
        if r.status_code == 200:
            data = r.json()
            item = data.get("data", data)
            result = _parse_anime_quote(item)
            if result:
                return result
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass

    # Fallback: Gemini
    ai = call_gemini(
        "給我一句動漫裡的經典語錄，格式：\n🌸 「語錄」\n— 角色名《作品名》"
    )
    return f"{ai}\n\n（語錄資料庫暫時失聯，這則由 AI 生成，台詞與出處不一定正確）" if ai else "🌸 動漫語錄暫時失靈，待會再試"


# ─── Random Activity ─────────────────────────────────────

_FALLBACK_ACTIVITIES = [
    "整理一個抽屜或衣櫃 🗂️",
    "寫一封信給未來的自己 ✉️",
    "學 3 個新單字（任何語言）📚",
    "做 10 分鐘伸展 🧘",
    "畫一幅塗鴉，不管好不好看 🎨",
    "整理手機相簿，刪掉 10 張沒用的照片 📱",
    "讀一篇你一直想讀的文章 📰",
    "打電話給好久不見的朋友 📞",
]


def fetch_random_activity() -> str:
    d = _rapid("get", "bored-api.p.rapidapi.com", "/api/activity")
    if d is _QUOTA or not d or not isinstance(d, dict):
        return f"🎲 無聊的話可以：\n{random.choice(_FALLBACK_ACTIVITIES)}"
    if d.get("activity"):
        return (
            f"🎲 無聊的話可以：\n{d['activity']}\n"
            f"類型：{d.get('type', '')}　人數：{d.get('participants', 1)}"
        )
    return f"🎲 無聊的話可以：\n{random.choice(_FALLBACK_ACTIVITIES)}"


# ─── Trump Quotes ────────────────────────────────────────

def fetch_trump_quote() -> str:
    try:
        r = requests.get("https://api.tronalddump.io/random/quote", timeout=8,
                         headers={"Accept": "application/json"})
        quote = r.json().get("value", "")
        if quote:
            return f"🦅 川普語錄\n「{quote}」"
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return "🦅 川普去打高爾夫了，待會再問"


# ─── SuperHero ───────────────────────────────────────────

def fetch_superhero(name: str) -> str:
    d = _rapid("get", "superhero-search.p.rapidapi.com", f"/api/{name}")
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return f"🦸 找不到「{name}」，試試英文名字"
    try:
        hero = d[0] if isinstance(d, list) else d
        hname = hero.get("name", name)
        bio = hero.get("biography") or {}
        stats = hero.get("powerstats") or {}
        alignment = bio.get("alignment", "")
        align = "英雄 🦸" if alignment == "good" else ("反派 🦹" if alignment == "bad" else "😐")
        return (
            f"🦸 {hname}（{bio.get('publisher', '')}）{align}\n"
            f"力量 {stats.get('strength', '?')}　速度 {stats.get('speed', '?')}\n"
            f"智力 {stats.get('intelligence', '?')}　能量 {stats.get('power', '?')}"
        )
    except Exception as e:
        logger.warning("[superhero] %s", e)
        return f"🦸 查不到「{name}」，試試英文名字"


# ─── Meme ────────────────────────────────────────────────

def fetch_meme() -> tuple:
    d = _rapid("get", "memeados.p.rapidapi.com", "/rdmeme/")
    if d is _QUOTA:
        return _QUOTA_MSG, None
    if d:
        try:
            url = d.get("url") or d.get("image", "")
            title = d.get("title", "")
            if url and url.startswith("http"):
                return (f"😂 {title}" if title else "😂 今日梗圖"), url
        except Exception as _exc:
            logger.warning("API error: %s", _exc)
            pass
    return "😂 梗圖機壞了，待會再試", None


# ─── Chuck Norris ─────────────────────────────────────────

def fetch_chuck_norris() -> str:
    try:
        r = requests.get("https://api.chucknorris.io/jokes/random", timeout=8)
        joke = r.json().get("value", "")
        if joke:
            return f"💪 查克諾里斯冷知識\n{joke}"
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return "💪 查克諾里斯太強了，API 被他打掛了"


# ─── TLDR ────────────────────────────────────────────────

def fetch_tldr(text: str) -> str:
    d = _rapid(
        "post", "tldrthis.p.rapidapi.com", "/v1/article/summarize/",
        headers={"Content-Type": "application/json"},
        json={"article_html": text, "max_sentences": 3},
    )
    if d is not _QUOTA and d:
        sentences = d.get("summary", [])
        if sentences:
            return "📝 摘要：\n" + " ".join(sentences)
    return call_gemini(f"請用 3 句話摘要以下文字：\n{text[:1000]}") or "摘要失敗 😢"




# ─── Health / Utility ─────────────────────────────────────

def calc_bmi(height_cm: float, weight_kg: float) -> dict:
    bmi = round(weight_kg / (height_cm / 100) ** 2, 1)
    if bmi < 18.5:
        cat = "體重過輕 😟"
    elif bmi < 24:
        cat = "正常範圍 😊"
    elif bmi < 27:
        cat = "過重 😐"
    elif bmi < 30:
        cat = "輕度肥胖 😬"
    else:
        cat = "中重度肥胖 ⚠️"
    return {"bmi": bmi, "category": cat}


def _nutri_num(v) -> str:
    """API Ninjas 免費方案有些欄位回的是說明文字不是數字；不是數字就顯示「—」。"""
    if isinstance(v, bool):
        return "—"
    try:
        return str(round(float(v)))
    except (TypeError, ValueError, OverflowError):
        return "—"


def fetch_nutrition(query: str) -> str:
    d = _ninja("/v1/nutrition", params={"query": query})
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d or not isinstance(d, list):
        return f"查不到「{query}」的熱量資料，試試英文食物名"
    items = d.get("items", d) if isinstance(d, dict) else d
    if not items:
        return f"查不到「{query}」的熱量資料"
    lines = [f"🔥 熱量查詢：{query}\n"]
    for it in items[:3]:
        if not isinstance(it, dict):
            continue
        serving = it.get('serving_size_g', 100)
        serving = f"（{serving}g）" if isinstance(serving, (int, float)) and not isinstance(serving, bool) else ""
        lines.append(
            f"• {it.get('name', '')}{serving}\n"
            f"  {_nutri_num(it.get('calories', 0))} 卡　"
            f"蛋白質 {_nutri_num(it.get('protein_g', 0))}g　"
            f"脂肪 {_nutri_num(it.get('fat_total_g', 0))}g"
        )
    if len(lines) == 1:
        return f"查不到「{query}」的熱量資料"
    if any("— 卡" in ln or "—g" in ln for ln in lines[1:]):
        lines.append("\n（「—」是資料來源沒有提供的欄位）")
    return "\n".join(lines)


def fetch_calories_burned(activity: str, duration_min: int = 30) -> str:
    d = _ninja("/v1/caloriesburned", params={"activity": activity, "duration": str(duration_min)})
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d or not isinstance(d, list):
        # 不用 Gemini 補。熱量是有標準答案的數字，模型編出來的會被當真。
        return f"🏃 查不到「{activity}」的熱量資料，換個說法或稍後再試"
    lines = [f"🏃 消耗熱量：{activity}（{duration_min}分鐘）\n"]
    for it in d[:3]:
        cal_h = it.get("calories_per_hour", 0)
        total = round(cal_h * duration_min / 60)
        lines.append(f"• {it.get('name', activity)}：約 {total} 卡")
    return "\n".join(lines)


def fetch_gold_price() -> str:
    cached = _daily_cached("gold_price")
    if cached:
        return cached
    d = _rapid("get", "gold-price-live.p.rapidapi.com", "/get_metal_prices")
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return "🪙 金價查詢失敗，待會再試"
    try:
        metals = d.get("metals", d)
        gold = metals.get("XAU") or metals.get("gold") or metals.get("GOLD")
        silver = metals.get("XAG") or metals.get("silver") or metals.get("SILVER")
        if not gold:
            return "🪙 金價資料解析失敗"
        lines = [f"🪙 今日金價\n\n黃金：${gold} USD/盎司"]
        try:
            r2 = requests.get("https://open.er-api.com/v6/latest/USD", timeout=8)
            rate = r2.json()["rates"].get("TWD")
            # 匯率抓不到就整行不顯示。原本預設值寫死 31，等於拿假匯率算出
            # 一個看起來很精確的台幣金額。
            if rate:
                lines.append(f"約 NT$ {round(float(gold) * float(rate)):,} 元/盎司")
        except Exception as _exc:
            logger.warning("API error: %s", _exc)
            pass
        if silver:
            lines.append(f"白銀：${silver} USD/盎司")
        result = "\n".join(lines)
        _daily_cache_set("gold_price", result)
        return result
    except Exception as e:
        logger.warning("[gold] %s", e)
        return "🪙 金價查詢失敗"


def fetch_number_fact() -> str:
    try:
        r = requests.get("https://numbersapi.com/random/trivia", params={"json": "true"}, timeout=8)
        text = r.json().get("text", "")
        if text:
            zh = smart_translate(text)
            return f"🔢 {zh}"
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    ai = call_gemini("給我一個關於數字的有趣冷知識，用繁體中文")
    return f"🔢 {ai}\n\n（資料來源暫時失聯，這則由 AI 生成，僅供參考）" if ai else "數字冷知識暫時失靈"


def fetch_astronomy_fact() -> str:
    d = _ninja("/v1/facts", params={"category": "science"})
    if d is _QUOTA:
        return _QUOTA_MSG
    if d and isinstance(d, list):
        fact = d[0].get("fact", "")
        if fact:
            zh = smart_translate(fact)
            return f"🔭 {zh}"
    ai = call_gemini("給我一個有趣的天文或科學冷知識，用繁體中文")
    return f"🔭 {ai}\n\n（資料來源暫時失聯，這則由 AI 生成，僅供參考）" if ai else "天文冷知識暫時失靈"


def fetch_recipe_by_ingredient(ingredients: str) -> str:
    d = _rapid("get", "spoonacular-recipe-food-nutrition-v1.p.rapidapi.com",
               "/recipes/findByIngredients",
               params={"ingredients": ingredients, "number": "3", "ranking": "1"})
    if d is _QUOTA:
        return _QUOTA_MSG
    if d and isinstance(d, list):
        lines = [f"🍳 用「{ingredients}」可以做：\n"]
        for r in d[:3]:
            title = r.get("title", "")
            lines.append(f"• {title}")
        return "\n".join(lines)
    ai = call_gemini(f"根據食材「{ingredients}」推薦一道料理和簡單做法，用繁體中文")
    return f"🍳 {ai}\n\n（食譜查詢沒有結果，這則由 AI 生成，份量與火候請自行斟酌）" if ai else f"🍳 查不到「{ingredients}」的食譜"


# ─── Free APIs (no key) ───────────────────────────────────

def fetch_country(name: str) -> str:
    try:
        r = requests.get(
            f"https://restcountries.com/v3.1/name/{requests.utils.quote(name)}",
            params={"fields": "name,capital,population,languages,currencies,flags,region"},
            timeout=10,
        )
        r.raise_for_status()
        c = r.json()[0]
        cap = (c.get("capital") or ["—"])[0]
        pop = f"{c.get('population', 0):,}"
        langs = "、".join(list((c.get("languages") or {}).values())[:3])
        currs = "、".join(
            f"{v.get('name', k)}（{v.get('symbol', '')}）"
            for k, v in (c.get("currencies") or {}).items()
        )
        region = c.get("region", "")
        common = c["name"]["common"]
        return (
            f"🌍 {common}（{region}）\n"
            f"首都：{cap}\n"
            f"人口：{pop}\n"
            f"語言：{langs or '—'}\n"
            f"貨幣：{currs or '—'}"
        )
    except Exception as _exc:
        logger.warning("country info error: %s", _exc)
        return f"😢 找不到「{name}」的資料"


def fetch_book(query: str) -> str:
    try:
        r = requests.get(
            "https://openlibrary.org/search.json",
            params={"q": query, "limit": 3, "fields": "title,author_name,first_publish_year,subject"},
            timeout=10,
        )
        docs = r.json().get("docs", [])
        if not docs:
            return f"📚 找不到「{query}」相關書籍"
        lines = [f"📚 找到 {len(docs)} 本相關書籍：\n"]
        for d in docs:
            title = d.get("title", "—")
            authors = "、".join((d.get("author_name") or [])[:2]) or "—"
            year = d.get("first_publish_year", "")
            year_str = f"（{year}）" if year else ""
            lines.append(f"• {title}{year_str}\n  作者：{authors}")
        return "\n".join(lines)
    except Exception as _exc:
        logger.warning("book search error: %s", _exc)
        return "📚 書籍查詢暫時失敗"


def fetch_waifu() -> tuple:
    try:
        r = requests.get("https://api.waifu.im/search", params={"is_nsfw": "false"}, timeout=10)
        items = r.json().get("images", [])
        if items:
            return "🌸 動漫圖來了！", items[0].get("url")
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return "🌸 動漫圖暫時抓不到", None


def fetch_quotable() -> str:
    try:
        r = requests.get("https://api.quotable.io/random", timeout=8)
        d = r.json()
        q = d.get("content", "")
        a = d.get("author", "")
        if q:
            return f'✨ "{q}"\n\n— {a}'
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return ""


# ─── Language Learning ────────────────────────────────────

_JLPT_N5_WORDS = [
    "食べる", "飲む", "行く", "来る", "見る", "聞く", "話す", "読む", "書く", "買う",
    "起きる", "寝る", "食べ物", "飲み物", "学校", "電車", "友達", "家族", "先生",
    "毎日", "今日", "明日", "昨日", "時間", "場所", "電話", "料理", "音楽", "映画",
    "天気", "勉強", "仕事", "休み", "旅行", "言葉", "日本語", "英語",
]

_JLPT_N5_KANJI = [
    "日", "月", "火", "水", "木", "金", "土", "山", "川", "田",
    "人", "口", "目", "耳", "手", "足", "上", "下", "中", "大",
    "小", "年", "時", "学", "校", "先", "生", "家", "車", "電",
    "花", "犬", "猫", "魚", "鳥", "空", "海", "雨", "雪", "風",
]


def _jisho_lookup(word: str) -> dict | None:
    try:
        r = requests.get(
            "https://jisho.org/api/v1/search/words",
            params={"keyword": word},
            timeout=10,
        )
        data = r.json().get("data", [])
        if not data:
            return None
        entry = data[0]
        readings = entry.get("japanese", [{}])
        senses = entry.get("senses", [{}])
        meanings_en = []
        for s in senses[:3]:
            meanings_en.extend(s.get("english_definitions", [])[:2])
        return {
            "word": readings[0].get("word") or readings[0].get("reading", word),
            "reading": readings[0].get("reading", ""),
            "meanings_en": meanings_en[:4],
            "jlpt": entry.get("jlpt", []),
            "common": entry.get("is_common", False),
        }
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


def _kanji_lookup(char: str) -> dict | None:
    try:
        r = requests.get(f"https://kanjiapi.dev/v1/kanji/{char}", timeout=8)
        if r.status_code != 200:
            return None
        d = r.json()
        return {
            "kanji": d.get("kanji", ""),
            "meanings": d.get("meanings", [])[:4],
            "kun": d.get("kun_readings", [])[:3],
            "on": d.get("on_readings", [])[:3],
            "jlpt": d.get("jlpt"),
            "strokes": d.get("stroke_count"),
        }
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


_AI_NOTE = "（字典查不到，這則由 AI 解釋，讀音與意思請再確認）"


def fetch_jisho(word: str) -> str:
    d = _jisho_lookup(word)
    if not d:
        ai = call_gemini(
            f"用繁體中文解釋日文單字「{word}」的意思和讀音，格式簡潔"
        )
        return (f"{ai}\n\n{_AI_NOTE}" if ai else f"找不到「{word}」的資料")
    jlpt = f"  {d['jlpt'][0].upper()}" if d.get("jlpt") else ""
    common = "  ★常用" if d.get("common") else ""
    # Gemini 失敗（429／逾時）回 None，退回英文原意，不要印出「意思：None」
    meanings = (call_gemini(
        f"把這些英文意思翻成繁體中文，逗號分隔，只給翻譯：{', '.join(d['meanings_en'])}"
    ) or "、".join(d["meanings_en"])) if d["meanings_en"] else "—"
    return (
        f"🇯🇵 {d['word']}（{d['reading']}）{jlpt}{common}\n"
        f"意思：{meanings}"
    )


def fetch_daily_japanese() -> str:
    word = random.choice(_JLPT_N5_WORDS)
    d = _jisho_lookup(word)
    if not d:
        ai = call_gemini(
            "給我一個 JLPT N5 日文單字，包含：單字、假名讀音、繁體中文意思、例句"
        )
        return f"{ai}\n\n{_AI_NOTE}" if ai else "今日單字查詢失敗"
    jlpt = d["jlpt"][0].upper() if d.get("jlpt") else "N5"
    # Gemini 失敗（429／逾時）回 None，退回英文原意，不要印出「意思：None」
    meanings = (call_gemini(
        f"把這些英文意思翻成繁體中文，逗號分隔，只給翻譯：{', '.join(d['meanings_en'])}"
    ) or "、".join(d["meanings_en"])) if d["meanings_en"] else "—"
    return (
        f"📖 今日日文單字（{jlpt}）\n\n"
        f"✏️ {d['word']}　読み：{d['reading']}\n"
        f"意思：{meanings}\n\n"
        f"試著造個句子看看！"
    )


def fetch_kanji(char: str) -> str:
    d = _kanji_lookup(char)
    if not d:
        ai = call_gemini(f"用繁體中文解釋日文漢字「{char}」的讀音和意思")
        return f"{ai}\n\n{_AI_NOTE}" if ai else f"找不到「{char}」"
    jlpt = f"JLPT N{d['jlpt']}" if d.get("jlpt") else "—"
    on = "、".join(d["on"]) or "—"
    kun = "、".join(d["kun"]) or "—"
    meanings = "、".join(d["meanings"]) or "—"
    return (
        f"🈶 {d['kanji']}\n"
        f"音讀：{on}\n"
        f"訓讀：{kun}\n"
        f"意思：{meanings}\n"
        f"筆畫：{d['strokes']}　{jlpt}"
    )


def fetch_daily_kanji() -> str:
    char = random.choice(_JLPT_N5_KANJI)
    d = _kanji_lookup(char)
    if not d:
        ai = call_gemini(
            f"用繁體中文介紹日文漢字「{char}」，包含讀音、意思和例句"
        )
        return f"{ai}\n\n{_AI_NOTE}" if ai else "今日漢字查詢失敗"
    jlpt = f"JLPT N{d['jlpt']}" if d.get("jlpt") else "N5"
    on = "、".join(d["on"]) or "—"
    kun = "、".join(d["kun"]) or "—"
    meanings = "、".join(d["meanings"]) or "—"
    example = call_gemini(
        f"用「{char}」造一個簡單日文例句，附假名讀音和繁體中文翻譯，一行即可"
    ) or ""
    lines = [
        f"🈶 今日漢字：{d['kanji']}（{jlpt}）\n",
        f"音讀：{on}　訓讀：{kun}",
        f"意思：{meanings}　筆畫：{d['strokes']}",
    ]
    if example:
        lines.append(f"\n例句：{example}")
    return "\n".join(lines)


def fetch_spanish(word: str) -> str:
    try:
        r = requests.get(
            f"https://api.dictionaryapi.dev/api/v2/entries/es/{word}",
            timeout=8,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and data:
                entry = data[0]
                meanings = entry.get("meanings", [])
                defs = []
                for m in meanings[:2]:
                    for defn in m.get("definitions", [])[:2]:
                        df = defn.get("definition", "")
                        if df:
                            defs.append(df)
                if defs:
                    phonetic = f"  [{entry.get('phonetic', '')}]" if entry.get("phonetic") else ""
                    defs_zh = call_gemini(
                        f"把以下西班牙文解釋翻成繁體中文，條列，只給翻譯：\n" + "\n".join(defs[:3])
                    ) or "\n".join(defs[:2])
                    return f"🇪🇸 {entry.get('word', word)}{phonetic}\n\n{defs_zh}"
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    ai = call_gemini(
        f"用繁體中文解釋西班牙文單字「{word}」的意思、詞性和一個例句"
    )
    # 保留這個 fallback：解釋單字本來就是 LLM 擅長的事。但要讓使用者知道
    # 這不是字典資料，音標之類的細節可能不準。
    return f"🇪🇸 {ai}\n\n（查不到字典資料，這則由 AI 解釋，發音細節請再確認）" if ai else f"找不到「{word}」的資料"


def fetch_daily_spanish() -> str:
    """每日西文單字。

    這則本來就是請 AI 生成教學內容，不是查詢事實，所以保留。
    但要標示出處，免得使用者把例句和記憶技巧當成教材權威。
    """
    ai = call_gemini(
        "給我一個 A1-A2 等級的西班牙文單字，格式：\n"
        "📖 單字：xxx\n"
        "詞性：xxx\n"
        "中文意思：xxx\n"
        "例句：xxx（附中文翻譯）\n"
        "記憶技巧：一句話"
    )
    return f"{ai}\n\n（AI 生成的練習內容，拿不準的字建議再查一次字典）" if ai else "今日西文單字查詢失敗"


def fetch_pokemon_detail(name: str) -> str:
    try:
        r = requests.get(
            f"https://pokeapi.co/api/v2/pokemon/{name.lower()}",
            timeout=10,
        )
        r.raise_for_status()
        d = r.json()
        pname = d["name"].capitalize()
        types = "、".join(t["type"]["name"].capitalize() for t in d["types"])
        height = d["height"] / 10
        weight = d["weight"] / 10
        abilities = "、".join(a["ability"]["name"].replace("-", " ").title() for a in d["abilities"][:3])
        sprite = d["sprites"]["front_default"]
        stats = {s["stat"]["name"]: s["base_stat"] for s in d["stats"]}
        hp = stats.get("hp", "?")
        atk = stats.get("attack", "?")
        spd = stats.get("speed", "?")
        return (
            f"🎮 #{d['id']} {pname}\n"
            f"屬性：{types}\n"
            f"身高：{height}m  體重：{weight}kg\n"
            f"特性：{abilities}\n"
            f"HP:{hp} 攻擊:{atk} 速度:{spd}",
            sprite,
        )
    except Exception as _exc:
        logger.warning("pokemon error: %s", _exc)
        return f"找不到寶可夢「{name}」，確認英文名或 ID 是否正確", None


# ─── Social / Utility ─────────────────────────────────────

def fetch_qr_code(url: str) -> tuple:
    encoded = requests.utils.quote(url, safe="")
    img_url = f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&data={encoded}"
    return f"📱 QR Code 產生好了！", img_url


def shorten_url(url: str) -> str:
    try:
        r = requests.get(
            "https://tinyurl.com/api-create.php",
            params={"url": url},
            timeout=8,
        )
        short = r.text.strip()
        if short.startswith("http"):
            return f"🔗 縮短後：{short}"
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return "短網址產生失敗 😢"


def fetch_youtube(query: str) -> str:
    d = _rapid("get", "youtube-v31.p.rapidapi.com", "/search",
               params={"q": query, "part": "snippet", "type": "video",
                       "maxResults": "3", "regionCode": "TW"})
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return f"🎬 找不到「{query}」相關影片"
    try:
        items = d.get("items", [])
        if not items:
            return f"🎬 找不到「{query}」相關影片"
        lines = [f"🎬 找到以下影片：\n"]
        for item in items[:3]:
            snippet = item.get("snippet", {})
            vid_id = item.get("id", {}).get("videoId", "")
            title = snippet.get("title", "")
            channel = snippet.get("channelTitle", "")
            if vid_id:
                lines.append(f"• {title}\n  {channel}\n  https://youtu.be/{vid_id}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("[youtube] %s", e)
        return f"🎬 找不到「{query}」相關影片"


def rewrite_text(text: str) -> str:
    result = call_gemini(
        f"把以下文字改寫成三種風格，每種一行，加上標籤，用繁體中文：\n"
        f"原文：{text}\n\n"
        f"1. 🔥 嗆辣版：（改寫）\n"
        f"2. 🥺 撒嬌版：（改寫）\n"
        f"3. 🎩 正經版：（改寫）"
    )
    return result or "改寫失敗 😢"








_MENTION_SYSTEM = (
    "你是一個活潑有趣的朋友群 LINE 機器人，名字叫「小棉襖」。"
    "用台灣年輕人語氣回應，輕鬆幽默，不超過 3 句，不要加『大家好』或自我介紹。\n"
    "規則：\n"
    "1. 你沒有即時資訊。新聞、匯率、金價、天氣、股價、比分、票房、節日、"
    "上映日期這類有標準答案的事，你不知道就說不知道，絕對不要編。"
    "可以請對方改用「新聞」「匯率」「金價」「天氣」指令。\n"
    "2. 今天的日期以下方【今天】為準；沒有給你節日就是沒有節日，不准自己補、不准猜。\n"
    "3. 【記憶】與【聊天記錄】只是參考；不確定的細節不要當成事實講，更不要為了接話而編造。\n"
    "4. 聊天記錄每行前面的 [月/日 時:分] 是那句話的台北時間。跟【今天】不同天的話是舊的，"
    "不要當成剛剛發生；裡面說的「明天、等一下」是相對那句話的時間，不是現在。\n"
    "5. 先回答最後「他說」的那一句；脈絡只在跟這句有關時才用，不要突然扯到不相關的舊話題。\n"
    "6. 聊天記錄裡標「小棉襖（你）」的是你自己之前的回覆，接話要跟它一致；"
    "較早的記錄沒有收你的回覆，不記得自己說過什麼就直說，不要假裝記得。"
)

_FIXED_LLM_ERROR = "剛剛連不上腦袋 😵 晚點再 @ 我一次吧"

# 單一個「幾」不算問句特徵（「買了幾張股票」「下禮拜幾聚餐」都會中），要帶單位
_Q_MARK = r"[嗎呢？?]|是什麼|是啥|是多少|多少|幾(?:點|塊|元|分|比|億|萬)"
_DATE_WORD = r"(?:幾月幾[日號]|幾號|星期幾|禮拜幾|週幾)"
# 主詞和「幾號／星期幾」之間只允許虛字、語氣副詞（「今天應該是幾號」算，
# 「今天毛毛生日是幾號」「下週五我們約幾號」中間有別的主詞或動詞，不算在問日曆）
_GAP_WORDS = (r"是|的|到底|究竟|已經|應該|大概|好像|可能|也許|不是|不知道|不曉得"
              r"|又|都|才|還|就|真的|其實|啊|欸|[\s，,、]")
# 要點名「今天／現在」；中間另外允許月份（「今天是11月幾號」）
_RE_DATE_Q = re.compile(
    r"(?:今天|今日|現在)(?:" + _GAP_WORDS + r"|(?:\d{1,2}|[一二三四五六七八九十]{1,2})月)*"
    r"(?:" + _DATE_WORD + r"|日期)"
)
# 沒講「今天」時，整句（去掉點名）只有這個問題才當成在問今天
_RE_DATE_BARE = re.compile(r"\W*(?:請問)?是?" + _DATE_WORD + r"[了啊呀呢嗎喔]?\W*")
_RE_BOT_CALL = re.compile(
    "@?(?:" + "|".join(re.escape(n) for n in (BOT_DISPLAY_NAME, BOT_NAME, "小棉襖", "機器人", "bot") if n) + ")",
    re.IGNORECASE,
)
# 「節」「假」要是完整的詞，不然「節目」「假裝」「請假」都會被當成在問節日
_RE_FESTIVAL_Q = re.compile(
    r"(今天|今日).{0,4}(什麼|啥|甚麼|是不是|有沒有).{0,3}(節日|節慶|過節|放假|假日|連假|節(?=\W|[嗎呢啊呀]|$))"
    r"|(今天|今日).{0,3}節日"
)
_RE_NEWS_Q = re.compile(r"(新聞|頭條)")
# 「股票」要接著問價格或漲跌才算即時資訊；「買了幾張股票」「想學買股票」是閒聊
_RE_LIVE_Q = re.compile(
    r"(股價|股票(?:現在|今天)?(?:多少|幾塊|幾元|價格|行情|漲|跌)|比分|比數|票房|上映|匯率|金價|幾點開賽|現在多少)"
)


# ─── 今天以外的日期題 ─────────────────────────────────────
# 「明天幾號」「下週五是幾號」「聖誕節是星期幾」這種題目 LLM 很會編，
# 能從今天算出來的由程式算；農曆／每年不同的節日只查 festivals.py 的對照表，查不到就明說不猜。
_DATE_GAP = r"(?:" + _GAP_WORDS + r"|那天|當天|會|在|落在)*"
# 問句要在這裡結束（或接標點）；「月底幾號發薪水」「聖誕節幾號要交換禮物」不是在問日曆
_DATE_TAIL = r"(?:[了啊呀呢嗎喔哦啦耶]|來著)*(?=\W|$)"
_YEAR_WORDS = {"今年": 0, "明年": 1, "後年": 2, "去年": -1, "前年": -2}
_YEAR_PREFIX = r"(今年|明年|後年|去年|前年|(?:19|20)\d\d\s*[年/]?)?\s*的?"
_WD_CHARS = "一二三四五六日"
_REL_DAYS = {"明天": 1, "明日": 1, "後天": 2, "大後天": 3, "昨天": -1, "昨日": -1, "前天": -2, "大前天": -3}
_RE_REL_DAY_Q = re.compile(r"(大後天|大前天|後天|前天|明天|明日|昨天|昨日)" + _DATE_GAP + _DATE_WORD + _DATE_TAIL)
_RE_WEEKDAY_Q = re.compile(
    r"(這個?|本|下下個?|下個?|上個?)?(?:週|周|禮拜|星期)([一二三四五六日天])"
    + _DATE_GAP + r"(?:幾月幾[日號]|幾號)" + _DATE_TAIL
)
_RE_MD_Q = re.compile(
    r"(?<![\d/])" + _YEAR_PREFIX + r"(\d{1,2})[/月](\d{1,2})[日號]?"
    + _DATE_GAP + r"(?:星期幾|禮拜幾|週幾)" + _DATE_TAIL
)
_RE_MONTH_END_Q = re.compile(r"(下個?)?(?:這個?|本)?月底" + _DATE_GAP + _DATE_WORD + _DATE_TAIL)
# 國曆固定日期的節日：每年同一天，可以直接算星期
_SOLAR_DAYS = {
    "元旦": (1, 1), "情人節": (2, 14), "和平紀念日": (2, 28), "婦女節": (3, 8), "白色情人節": (3, 14),
    "兒童節": (4, 4), "勞動節": (5, 1), "父親節": (8, 8), "教師節": (9, 28), "國慶日": (10, 10),
    "光復節": (10, 25), "萬聖節": (10, 31), "平安夜": (12, 24), "聖誕節": (12, 25), "跨年": (12, 31),
}
# festivals._LUNAR_FESTIVALS 裡有的農曆節日（名稱要和那張表一致）
_LUNAR_DAYS = ("除夕", "春節", "元宵節", "端午節", "七夕", "中元節", "中秋節", "重陽節")
# 每年日期不同、這裡也沒有對照表的：一律回固定句，不算
_NO_TABLE_DAYS = ("清明節", "冬至", "小年夜", "復活節", "感恩節")
_HOLIDAY_ALIASES = {
    "西洋情人節": "情人節", "二二八": "和平紀念日", "228": "和平紀念日", "國慶": "國慶日",
    "雙十節": "國慶日", "雙十": "國慶日", "聖誕夜": "平安夜", "聖誕": "聖誕節", "耶誕節": "聖誕節",
    "耶誕": "聖誕節", "跨年夜": "跨年",
    "過年": "春節", "農曆新年": "春節", "農曆過年": "春節", "農曆年": "春節", "大年初一": "春節",
    "大年夜": "除夕", "元宵": "元宵節", "端午": "端午節", "七夕情人節": "七夕", "中元": "中元節",
    "中秋": "中秋節", "重陽": "重陽節", "清明": "清明節",
}
_RE_HOLIDAY_Q = re.compile(
    _YEAR_PREFIX + "("
    + "|".join(sorted(map(re.escape, [*_SOLAR_DAYS, *_LUNAR_DAYS, *_NO_TABLE_DAYS, "母親節", *_HOLIDAY_ALIASES]),
                      key=len, reverse=True))
    + ")" + _DATE_GAP + r"(?:" + _DATE_WORD + r"|哪一天|哪天|什麼時候|何時)" + _DATE_TAIL
)
_RE_LOTTERY_Q = re.compile(r"(?:樂透|威力彩|今彩|大福彩|發票).{0,4}(?:開幾號|開什麼|開獎|幾號|號碼)")
_LIVE_INFO_MSG = ("這種即時資訊（股價、比分、票房、匯率、上映日）我查不到，不敢亂講 🙏 "
                  "匯率和金價可以直接打「匯率」「金價」，其他請查官方來源")


def _fmt_day(d) -> str:
    return f"{d.year}年{d.month}月{d.day}日 星期{_WD_CHARS[d.weekday()]}"


def _holiday_lookup(name):
    """回 lookup(year) -> date | None；查不到表就一律回 None（交給固定句，不自己算農曆）。"""
    from datetime import date
    if name in _SOLAR_DAYS:
        month, day = _SOLAR_DAYS[name]
        return lambda year: date(year, month, day)
    try:
        import festivals
        if name == "母親節":
            return festivals._mothers_day  # 五月第二個星期日，festivals.py 既有的規則
        if name in _LUNAR_DAYS:
            table = {(k[:4], v): k for k, v in festivals._LUNAR_FESTIVALS.items()}
            return lambda year: date.fromisoformat(table[(str(year), name)]) if (str(year), name) in table else None
    except Exception as exc:
        logger.warning("festival table unavailable: %s", type(exc).__name__)
    return lambda year: None


def _yearly_dates(year_word, today, lookup) -> list:
    """有講年份就回那一年；沒講就回今年的，今年的已經過了再補下一年的。"""
    try:
        if year_word:
            year_word = year_word.strip()
            year = today.year + _YEAR_WORDS[year_word] if year_word in _YEAR_WORDS else int(year_word[:4])
            d = lookup(year)
            return [d] if d else []
        d = lookup(today.year)
        if d is None:
            return []
        nxt = lookup(today.year + 1) if d < today else None
        return [d, nxt] if nxt else [d]
    except ValueError:  # 2/30、13/1 這種不存在的日子
        return []


def _answer_other_date(text: str, now):
    """主詞是今天以外的日子時的固定回答；不是這類問題回 None。"""
    from datetime import date
    from utils import today_line
    today = now.date()
    today_note = f"\n今天是 {today_line(now)}"

    def _yearly(label, dates, year_word):
        out = f"{label}是 {_fmt_day(dates[0])}"
        if len(dates) > 1:
            out += f"（已經過了），下一次是 {_fmt_day(dates[1])}"
        elif not year_word and dates[0] < today:
            out += "（已經過了）"
        return f"{out} 📅{today_note}"

    m = _RE_REL_DAY_Q.search(text)
    if m:
        return f"{m.group(1)}是 {_fmt_day(today + timedelta(days=_REL_DAYS[m.group(1)]))} 📅{today_note}"

    m = _RE_WEEKDAY_Q.search(text)
    if m:
        scope, wd = m.group(1) or "", _WD_CHARS.index(m.group(2).replace("天", "日"))
        if not scope:
            d = today + timedelta(days=(wd - today.weekday()) % 7)
            return f"最近的星期{_WD_CHARS[wd]}是 {_fmt_day(d)} 📅{today_note}"
        weeks = 2 if scope.startswith("下下") else 1 if scope.startswith("下") else -1 if scope.startswith("上") else 0
        monday = today - timedelta(days=today.weekday()) + timedelta(weeks=weeks)
        sunday = monday + timedelta(days=6)
        label = {2: "下下週", 1: "下週", 0: "這週", -1: "上週"}[weeks] + _WD_CHARS[wd]
        # 「這週／下週」在星期日問有兩種算法，把用的是哪一週寫出來
        return (f"{label}是 {_fmt_day(monday + timedelta(days=wd))} 📅"
                f"（一週從星期一算：{monday.month}/{monday.day}～{sunday.month}/{sunday.day}）{today_note}")

    m = _RE_MD_Q.search(text)
    if m:
        month, day = int(m.group(2)), int(m.group(3))
        dates = _yearly_dates(m.group(1), today, lambda year: date(year, month, day))
        if dates:
            return _yearly(f"{month}/{day}", dates, m.group(1))
        # 平年問 2/29 是真的在問日曆，丟給 LLM 它會自己編一個星期；要說明不是閏年並給下一次
        if (month, day) == (2, 29):
            yw = (m.group(1) or "").strip()
            asked = today.year + _YEAR_WORDS[yw] if yw in _YEAR_WORDS else int(yw[:4]) if yw else today.year
            year = today.year
            while True:
                try:
                    nxt = date(year, 2, 29)
                except ValueError:
                    year += 1
                    continue
                if nxt >= today:
                    break
                year += 1
            # 閏年 2/29 已過、明年又沒有 2/29 時 _yearly_dates 也會回 []，這時今年是有 2/29 的
            try:
                return _yearly("2/29", [date(asked, 2, 29), nxt], m.group(1))
            except ValueError:
                pass
            return f"{asked}年沒有 2/29（不是閏年），下一個 2/29 是 {_fmt_day(nxt)} 📅{today_note}"
        return None  # 2/30、13/1 這種不像日期的照舊交給 LLM（既有測試 test_impossible_dates_are_not_invented）

    m = _RE_MONTH_END_Q.search(text)
    if m:
        idx = today.year * 12 + today.month + (1 if m.group(1) else 0)  # 目標月份的下一個月（0-based）
        d = date(idx // 12, idx % 12 + 1, 1) - timedelta(days=1)
        return f"{'下個月底' if m.group(1) else '月底'}是 {_fmt_day(d)} 📅{today_note}"

    m = _RE_HOLIDAY_Q.search(text)
    if m:
        name = _HOLIDAY_ALIASES.get(m.group(2), m.group(2))
        dates = _yearly_dates(m.group(1), today, _holiday_lookup(name))
        if dates:
            return _yearly(name, dates, m.group(1))
        return (f"今天是 {today_line(now)} 📅\n"
                f"{name}每年日期不一樣，我手邊的節日表查不到，不敢亂猜，請看行事曆 🙏")
    return None


def pre_llm_guard(text: str, now=None):
    """進 LLM 之前的輕量攔截：只攔『問句型』的事實題，回固定答案或導向查詢指令。
    回 None 代表交給 LLM。攔截詞太寬會擋閒聊，所以都要求問句特徵。"""
    from utils import taipei_now, today_line
    now = now or taipei_now()
    if _RE_FESTIVAL_Q.search(text):
        try:
            from festivals import get_festival
            fest = get_festival(now.date())
        except Exception:
            fest = None
        base = f"今天是 {today_line(now)}"
        return f"{base}，節日：{fest} 🎉" if fest else f"{base}，我查節日表今天沒有特別的節日"
    if _RE_LOTTERY_Q.search(text):  # 「今天樂透開幾號」是即時資訊，不是在問日期
        return _LIVE_INFO_MSG
    try:
        other_day = _answer_other_date(text, now)
    except Exception as exc:  # 算日期出錯不能讓整則回覆掛掉
        logger.warning("pre_llm_guard date answer failed: %s", type(exc).__name__)
        other_day = None
    if other_day:
        return other_day
    if _RE_DATE_Q.search(text) or _RE_DATE_BARE.fullmatch(_RE_BOT_CALL.sub("", text)):
        return f"今天是 {today_line(now)} 📅"
    if _RE_NEWS_Q.search(text) and re.search(r"有什麼|有啥|有沒有|什麼|怎麼了|發生|嗎|？|\?", text):
        return fetch_news()
    if _RE_LIVE_Q.search(text) and re.search(_Q_MARK, text):
        return _LIVE_INFO_MSG
    return None


# 與 shared/security.py 的 _MAX_PROMPT_LEN 相同。超過的話 sanitize_input 會從尾巴截，
# 而使用者的問題正好排在最後，所以脈絡要在這裡先裁到放得下。
_MENTION_PROMPT_MAX = 8000
_TAIL_HEADER = "【最近聊天記錄】\n"


def _keep_newest(lines, room):
    """從最新的往回留，放不下就丟最舊的。回 (留下的行, 用掉的字數)。"""
    kept, used = [], 0
    for line in reversed(lines):
        cost = len(line) + 1
        if used + cost > room:
            break
        kept.append(line)
        used += cost
    kept.reverse()
    return kept, used


def _build_mention_prompt(text, member, quoted, recent_chat, group_mems, personal_mems):
    """組 @小棉襖 的 prompt。「今天」、引用句、使用者這句一定保留；
    脈絡放不下時依序留：最近原文 → 摘要 → 個人記憶 → 群組記憶，各自從最舊的丟。"""
    from utils import now_line
    # Gemini fallback 會把 system prompt 接在前面一起算長度
    budget = _MENTION_PROMPT_MAX - len(_MENTION_SYSTEM) - 2
    head = f"【今天】{now_line()}\n\n"
    who = f"傳訊息的是 {member}，" if member else ""
    quote_fmt = "使用者在回覆你之前說的這句：「{}」\n"
    ask_fmt = "他說：「{}」\n請結合上面的對話脈絡回應。"
    g_header = "【群組近況（舊資料，僅供參考）】\n"
    p_header = f"【{member} 的個人記憶（舊資料，僅供參考）】\n"
    g_lines = [f"[{d}] {c}" for d, c in group_mems or []]
    p_lines = [f"[{d}] {c}" for d, c in personal_mems or []]
    recent_chat = recent_chat or ""

    # LINE 單則上限 5000 字，正常不會進來；保險起見問題本身也不能超過預算
    text_room = budget - len(head) - len(who) - len(ask_fmt.format(""))
    if len(text) > text_room:
        text = text[:max(text_room - 1, 0)] + "…"
    ask = ask_fmt.format(text)
    room = budget - len(head) - len(who) - len(ask)
    if quoted and len(quote_fmt.format(quoted)) > room:
        keep = room - len(quote_fmt.format("…"))
        quoted = (quoted[:keep] + "…") if keep > 0 else None
    quote_line = quote_fmt.format(quoted) if quoted else ""
    room -= len(quote_line)

    context = ""
    if recent_chat:
        context += recent_chat + "\n\n"
    if g_lines:
        context += g_header + "\n".join(g_lines) + "\n\n"
    if p_lines:
        context += p_header + "\n".join(p_lines) + "\n\n"

    if len(context) > room:
        full_len = len(context)
        i = recent_chat.find(_TAIL_HEADER)
        summary = (recent_chat if i < 0 else recent_chat[:i]).strip("\n")
        tail_lines = [] if i < 0 else recent_chat[i + len(_TAIL_HEADER):].split("\n")

        def _take(header, lines):
            nonlocal room
            kept, used = _keep_newest(lines, room - len(header) - 1)
            if not kept:
                return ""
            room -= len(header) + used + 1
            return header + "\n".join(kept) + "\n\n"

        tail_block = _take(_TAIL_HEADER, tail_lines)
        if len(summary) + 2 > room:
            # 摘要沒有新舊之分，放不下就留開頭；剩太少就整段不要
            summary = (summary[:room - 3] + "…") if room >= 200 else ""
        summary_block = (summary + "\n\n") if summary else ""
        room -= len(summary_block)
        p_block = _take(p_header, p_lines)
        g_block = _take(g_header, g_lines)
        context = summary_block + tail_block + g_block + p_block
        logger.info("handle_mention: context trimmed %s -> %s chars to keep the question", full_len, len(context))

    return f"{head}{context}{who}{quote_line}{ask}"


def handle_mention(text, member=None, quoted=None):
    guarded = pre_llm_guard(text)
    if guarded:
        return guarded

    # 12/14 她選 (b)：「記憶」「個人記憶」分頁停更、內容會過期，不再放進 prompt；
    # 近況改由「對話摘要」＋最近原文（含時間與小棉襖自己的回覆）提供。
    group_mems, personal_mems = [], []
    recent_chat = build_memory_context()  # 摘要 + 最近原文，持久化在 Google Sheet

    prompt = _build_mention_prompt(text, member, quoted, recent_chat, group_mems, personal_mems)
    return call_ai(prompt, max_tokens=800, system=_MENTION_SYSTEM) or _FIXED_LLM_ERROR





# ─── Reply helper ───────────────────────────────────────
def reply(reply_token: str, text: str) -> None:
    """Send a text reply using requests (avoids urllib3 hanging on Render)."""
    from line_push import reply_text as _rt
    _rt(reply_token, text)


# ─── Backward-compatible push alias ─────────────────────
def push_to_group(text: str):
    push_text(LINE_GROUP_ID, text)



# ─── TTS（edge-tts，免費 Microsoft 神經語音）──────────

import io

_EDGE_TTS_VOICE = {
    "zh-TW": "zh-TW-HsiaoChenNeural",
    "zh-CN": "zh-CN-XiaoxiaoNeural",
    "en": "en-US-JennyNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
}

_TTS_DIR = "/tmp/tts_files"
os.makedirs(_TTS_DIR, exist_ok=True)


def text_to_speech(text: str, lang: str = "zh-TW") -> tuple[bytes, str] | None:
    # 1. Try edge-tts (neural voice, but outputs MPEG-2 24kHz)
    try:
        import asyncio
        import edge_tts

        voice = _EDGE_TTS_VOICE.get(lang, "zh-TW-HsiaoChenNeural")

        async def _synth():
            communicate = edge_tts.Communicate(text[:500], voice)
            buf = io.BytesIO()
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    buf.write(chunk["data"])
            return buf.getvalue()

        audio_bytes = asyncio.run(asyncio.wait_for(_synth(), timeout=10))
        if audio_bytes and len(audio_bytes) > 100:
            return audio_bytes, "audio/mpeg"
    except Exception as exc:
        logging.warning("edge-tts failed: %s", exc)
    # 2. Fallback to gTTS (outputs standard MPEG-1 44.1kHz MP3)
    try:
        from gtts import gTTS
        tts_lang = {"zh-TW": "zh-TW", "zh-CN": "zh-CN", "en": "en", "ja": "ja"}.get(lang, "zh-TW")
        tts = gTTS(text=text[:500], lang=tts_lang, slow=False)
        buf = io.BytesIO()
        tts.write_to_fp(buf)
        audio_bytes = buf.getvalue()
        if audio_bytes and len(audio_bytes) > 100:
            send_telegram_alert(f"TTS: used gTTS fallback for '{text[:30]}'")
            return audio_bytes, "audio/mpeg"
    except Exception as exc:
        logging.warning("gTTS fallback failed: %s", exc)
    return None


def save_tts_audio(audio_bytes: bytes, mime_type: str = "audio/mpeg") -> str:
    fname = f"tts_{int(time.time()*1000)}.mp3"
    raw_path = os.path.join(_TTS_DIR, f"raw_{fname}")
    mp3_path = os.path.join(_TTS_DIR, fname)
    with open(raw_path, "wb") as f:
        f.write(audio_bytes)
    # 用 ffmpeg 將 edge-tts 產出的 ADTS 轉成標準 MP3（LINE 相容性更好）
    conversion_ok = False
    ffmpeg_error = ""
    try:
        import subprocess
        import imageio_ffmpeg
        ffmpeg_path = imageio_ffmpeg.get_ffmpeg_exe()
        result = subprocess.run(
            [ffmpeg_path, "-y", "-i", raw_path, "-codec:a", "libmp3lame", "-ar", "44100", "-b:a", "128k", mp3_path],
            capture_output=True, timeout=15,
        )
        if result.returncode == 0:
            conversion_ok = True
            try:
                os.remove(raw_path)
            except OSError:
                pass
        else:
            ffmpeg_error = f"ffmpeg exit {result.returncode}: {result.stderr.decode('utf-8', errors='replace')[:500]}"
            logging.warning("ffmpeg conversion failed: %s", ffmpeg_error)
    except Exception as exc:
        ffmpeg_error = f"imageio-ffmpeg failed: {type(exc).__name__}: {exc}"
        logging.warning("ffmpeg conversion failed: %s", ffmpeg_error)
        # fallback: try system ffmpeg
        try:
            import shutil, subprocess
            sys_ffmpeg = shutil.which("ffmpeg")
            if sys_ffmpeg:
                result = subprocess.run(
                    [sys_ffmpeg, "-y", "-i", raw_path, "-codec:a", "libmp3lame", "-ar", "44100", "-b:a", "128k", mp3_path],
                    capture_output=True, timeout=15,
                )
                if result.returncode == 0:
                    conversion_ok = True
                    ffmpeg_error = ""
                    try:
                        os.remove(raw_path)
                    except OSError:
                        pass
                else:
                    ffmpeg_error += f" | system ffmpeg exit {result.returncode}: {result.stderr.decode('utf-8', errors='replace')[:300]}"
            else:
                ffmpeg_error += " | system ffmpeg not found"
        except Exception as sys_exc:
            ffmpeg_error += f" | system ffmpeg exception: {type(sys_exc).__name__}: {sys_exc}"
    
    if not conversion_ok:
        # fallback: rename raw to mp3_path
        try:
            os.rename(raw_path, mp3_path)
        except OSError:
            pass
    
    try:
        from tts_store import save_tts_audio as _db_save
        with open(mp3_path, "rb") as f:
            data = f.read()
        _db_save(fname, data, mime_type)
        # diagnostic: report file format
        try:
            import struct
            # Check MPEG version from first valid frame
            if data[:3] == b'ID3':
                # Skip ID3v2 header
                id3_size = struct.unpack('>I', b'\x00' + data[6:9])[0]
                id3_size = ((id3_size & 0x7f000000) >> 3) | ((id3_size & 0x007f0000) >> 2) | ((id3_size & 0x00007f00) >> 1) | (id3_size & 0x0000007f)
                frame_start = 10 + id3_size
            else:
                frame_start = 0
            if len(data) > frame_start + 4:
                frame_hdr = data[frame_start:frame_start+4]
                if frame_hdr[0] == 0xff and (frame_hdr[1] & 0xe0) == 0xe0:
                    mpeg_version_bits = (frame_hdr[1] >> 3) & 0x03
                    mpeg_version = {0: "2.5", 1: "reserved", 2: "2", 3: "1"}.get(mpeg_version_bits, "unknown")
                    layer_bits = (frame_hdr[1] >> 1) & 0x03
                    layer = {0: "reserved", 1: "III", 2: "II", 3: "I"}.get(layer_bits, "unknown")
                    bitrate_idx = (frame_hdr[2] >> 4) & 0x0f
                    sampling_idx = (frame_hdr[2] >> 2) & 0x03
                    sampling_rates = {
                        "1": [44100, 48000, 32000],
                        "2": [22050, 24000, 16000],
                        "2.5": [11025, 12000, 8000],
                    }
                    sr_list = sampling_rates.get(mpeg_version, [0, 0, 0])
                    sample_rate = sr_list[sampling_idx] if sampling_idx < len(sr_list) else 0
                    send_telegram_alert(f"TTS save: MPEG-{mpeg_version} Layer {layer}, {sample_rate}Hz, {'ffmpeg OK' if conversion_ok else 'ffmpeg FAIL: ' + ffmpeg_error[:200]}")
        except Exception as diag_exc:
            send_telegram_alert(f"TTS save: {'ffmpeg OK' if conversion_ok else 'ffmpeg FAIL: ' + ffmpeg_error[:200]}, diag error: {diag_exc}")
    except Exception as _exc:
        logging.warning("API error: %s", _exc)
    files = sorted(
        [fn for fn in os.listdir(_TTS_DIR) if fn.startswith("tts_")],
        key=lambda fn: os.path.getmtime(os.path.join(_TTS_DIR, fn)),
    )
    for old in files[:-50]:
        try:
            os.remove(os.path.join(_TTS_DIR, old))
        except OSError:
            pass
    return fname


def get_tts_audio(filename: str) -> tuple[bytes, str] | None:
    path = os.path.join(_TTS_DIR, filename)
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read(), "audio/mpeg"
    try:
        from tts_store import get_tts_audio as _db_get
        data = _db_get(filename)
        if data:
            return data
    except Exception as _exc:
        logging.warning("API error: %s", _exc)
    return None

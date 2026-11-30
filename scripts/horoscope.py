"""Horoscope API helpers."""
import base64
import hashlib
import os
import random
import threading
import time
import requests
import logging
from datetime import datetime
from weather import _rapid
from config import TMDB_API_KEY, RAPIDAPI_KEYS, _MEMBER_ZODIACS
from goal_tracker import TW_TZ, get_all_zodiacs, GOAL_SHEET_ID, _get_nickname_rows
from utils import call_gemini


def _smart_translate(text, target="zh-TW"):
    from api_helpers import smart_translate
    return smart_translate(text, target)
from weather import _daily_cached, _daily_cache_set
from weather import _QUOTA, _QUOTA_MSG

logger = logging.getLogger(__name__)

_ZODIAC_EN = {
    "牡羊": "aries", "金牛": "taurus", "雙子": "gemini",
    "巨蟹": "cancer", "獅子": "leo", "處女": "virgo",
    "天秤": "libra", "天蠍": "scorpio", "射手": "sagittarius",
    "魔羯": "capricorn", "摩羯": "capricorn", "水瓶": "aquarius", "雙魚": "pisces",
}


def match_zodiac(sign1: str, sign2: str) -> str:
    s1 = sign1.replace("座", "")
    s2 = sign2.replace("座", "")
    e1 = _ZODIAC_EN.get(s1)
    e2 = _ZODIAC_EN.get(s2)
    if e1 and e2:
        d = _rapid("get", "starmatch-ai.p.rapidapi.com", "/api/compatibility",
                   params={"sign1": e1, "sign2": e2})
        if d and d is not _QUOTA:
            try:
                score = d.get("compatibilityScore") or d.get("score", "")
                desc = d.get("description") or d.get("summary", "")
                if desc:
                    desc_zh = _smart_translate(desc)
                    return f"💕 {s1}座 × {s2}座\n\n配對指數：{score}\n\n{desc_zh}"
            except Exception as _exc:
                logger.warning("API error: %s", _exc)
                pass
    return call_gemini(
        f"分析{s1}座和{s2}座的配對，包含：配對指數（%）、優點、挑戰，"
        f"輕鬆有趣，用繁體中文，150字以內"
    ) or f"查不到{s1}座×{s2}座的配對資料"


def fetch_news() -> str:
    try:
        r = requests.get(
            "https://saurav.tech/NewsAPI/top-headlines/category/general/tw.json",
            timeout=10,
        )
        articles = r.json().get("articles", [])[:5]
        if articles:
            lines = ["📰 今日新聞頭條：\n"]
            for a in articles:
                lines.append(f"• {a.get('title', '')}")
            return "\n".join(lines)
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    d = _rapid("get", "bing-news-search1.p.rapidapi.com", "/news/search",
               params={"q": "台灣 新聞", "count": "5", "mkt": "zh-TW"})
    if d is _QUOTA:
        return _QUOTA_MSG
    if d:
        try:
            items = d.get("value", [])[:5]
            if items:
                lines = ["📰 今日新聞頭條：\n"]
                for item in items:
                    lines.append(f"• {item.get('name', '')}")
                return "\n".join(lines)
        except Exception as _exc:
            logger.warning("API error: %s", _exc)
            pass
    # 新聞抓不到就明說，不要讓 Gemini 編。模型沒有即時資訊，
    # 生出來的「今日頭條」是假的，推到群裡會被當真。
    return "📰 目前抓不到新聞來源，等一下再試一次吧"


# ─── Shazam ───────────────────────────────────────────────

def shazam_identify(audio_bytes: bytes) -> str:
    audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
    for host in ["shazam.p.rapidapi.com", "shazam-core.p.rapidapi.com"]:
        path = "/songs/v2/detect" if "shazam.p.rapidapi.com" == host else "/v1/songs/detect"
        d = _rapid("post", host, path,
                   headers={"Content-Type": "text/plain"},
                   data=audio_b64)
        if d is _QUOTA:
            continue
        if not d:
            continue
        try:
            track = (d.get("track") or
                     d.get("matches", [{}])[0] if isinstance(d.get("matches"), list) else {})
            if isinstance(d.get("track"), dict):
                track = d["track"]
            title = track.get("title", "") or track.get("name", "")
            artist = track.get("subtitle", "") or track.get("artist", "")
            if title:
                return f"🎵 找到了！\n\n《{title}》\n{artist}"
        except Exception as e:
            logger.warning("[shazam] parse error: %s", e)
    return "🎵 聽不出來這首歌，音訊可能太短或品質不夠"


# ─── Background Removal ───────────────────────────────────

def remove_background(img_bytes: bytes) -> str | None:
    import io
    d = _rapid("post", "background-remover3.p.rapidapi.com", "/v1.0/removebg/1.0.0",
               files={"image": ("image.jpg", io.BytesIO(img_bytes), "image/jpeg")})
    if d is _QUOTA or not d:
        return None
    try:
        url = d.get("url") or d.get("result_url") or d.get("output_url")
        return url
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


# ─── NSFW Detection ───────────────────────────────────────

def check_nsfw(img_bytes: bytes) -> bool:
    import io
    d = _rapid("post", "nsfw-image-classification1.p.rapidapi.com", "/v1/results",
               files={"image": ("img.jpg", io.BytesIO(img_bytes), "image/jpeg")})
    if d is _QUOTA or not d:
        return False
    try:
        results = d if isinstance(d, list) else d.get("results", [])
        for item in results:
            if item.get("className") in ("Sexy", "Porn", "Hentai"):
                if float(item.get("probability", 0)) > 0.7:
                    return True
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return False


def fetch_random_meal() -> str:
    try:
        r = requests.get("https://www.themealdb.com/api/json/v1/1/random.php", timeout=8)
        meal = r.json()["meals"][0]
        name = meal["strMeal"]
        area = meal.get("strArea", "")
        category = meal.get("strCategory", "")
        ingredients = []
        for i in range(1, 21):
            ing = (meal.get(f"strIngredient{i}") or "").strip()
            if not ing:
                break
            measure = (meal.get(f"strMeasure{i}") or "").strip()
            ingredients.append(f"{measure} {ing}".strip())
        ing_str = "、".join(ingredients[:8]) + ("..." if len(ingredients) > 8 else "")
        return f"🍽️ 今日食譜：{name}\n地區：{area}　類型：{category}\n食材：{ing_str}"
    except Exception as _exc:
        return "🍽️ 廚師跑掉了，明天再說 😅"


def fetch_random_movie() -> str:
    if not TMDB_API_KEY:
        return "🎬 需要設定 TMDB_API_KEY（去 themoviedb.org 免費申請）"
    try:
        page = random.randint(1, 8)
        r = requests.get(
            "https://api.themoviedb.org/3/discover/movie",
            params={"api_key": TMDB_API_KEY, "language": "zh-TW",
                    "sort_by": "popularity.desc", "page": page},
            timeout=8,
        )
        movies = [m for m in r.json().get("results", []) if m.get("overview")]
        if not movies:
            return "🎬 電影院關門了，待會再試 😅"
        movie = random.choice(movies)
        title = movie["title"]
        orig = movie.get("original_title", "")
        year = (movie.get("release_date") or "")[:4]
        rating = movie.get("vote_average", 0)
        overview = (movie.get("overview") or "")[:80]
        title_line = f"《{title}》" + (f"（{orig}）" if orig != title else "")
        return f"🎬 今日電影推薦\n{title_line}\n{year}　⭐ {rating}/10\n{overview}..."
    except Exception as _exc:
        return "🎬 電影院關門了，待會再試 😅"


_ZODIAC = {
    "牡羊": "aries", "白羊": "aries", "金牛": "taurus", "雙子": "gemini",
    "巨蟹": "cancer", "獅子": "leo", "處女": "virgo", "天秤": "libra",
    "天蠍": "scorpio", "射手": "sagittarius",
    "魔羯": "capricorn", "摩羯": "capricorn",  # 兩種寫法都收；反查（_ZODIAC_ZH）取後者
    "水瓶": "aquarius", "雙魚": "pisces",
}
_ZODIAC_ZH = {v: k for k, v in _ZODIAC.items()}


_RASHI_MAP = {
    "aries": "mesha", "taurus": "vrsabha", "gemini": "mithuna",
    "cancer": "karka", "leo": "simha", "virgo": "kanya",
    "libra": "tula", "scorpio": "vrschika", "sagittarius": "dhanu",
    "capricorn": "makara", "aquarius": "kumbha", "pisces": "mina",
}

# 整則運勢回覆的時間上限。這條指令是同步回覆，reply token 約一分鐘就失效，
# 上游卡住時不能讓群組等到什麼都收不到。
_HORO_DEADLINE = 20.0      # 從收到指令到回覆的總時限（秒）；全員與單一星座共用
_HORO_SRC_TIMEOUT = 3.0    # 單一星座 API 的 timeout
_HORO_API_BUDGET = 9.0     # 每個星座最多花在 API 輪班的時間，剩下留給翻譯與 Gemini
_HORO_SHEET_TIMEOUT = 5.0  # 讀綁定星座（Sheets）最多等多久
_HORO_MIN_STEP = 1.0       # 剩不到這麼多秒就不再發新的請求
_HORO_SLOW_MSG = "🔮 現在查不到，等一下再問一次"


def _fetch_horoscope_aztro(sign_en: str, timeout: float = _HORO_SRC_TIMEOUT) -> dict | None:
    try:
        r = requests.post(
            f"https://aztro.p.rapidapi.com/?sign={sign_en}&day=today",
            headers={"X-RapidAPI-Key": RAPIDAPI_KEYS[0] if RAPIDAPI_KEYS else "",
                     "X-RapidAPI-Host": "aztro.p.rapidapi.com"},
            timeout=timeout,
        )
        if r.status_code == 429:
            return None
        return r.json()
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None

def _fetch_horoscope_advanced(sign_en: str, timeout: float = _HORO_SRC_TIMEOUT) -> dict | None:
    try:
        key = RAPIDAPI_KEYS[0] if RAPIDAPI_KEYS else ""
        if not key:
            return None
        r = requests.get(
            "https://daily-horoscope-advanced-api.p.rapidapi.com/api/Daily-Horoscope-New/",
            headers={"x-rapidapi-host": "daily-horoscope-advanced-api.p.rapidapi.com", "x-rapidapi-key": key},
            params={"zodiacSign": sign_en.capitalize(), "timePeriod": "today"},
            timeout=timeout,
        )
        if r.status_code == 200:
            d = r.json()
            return {"prediction": d.get("prediction", ""), "source": "Advanced"}
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return None

def _fetch_horoscope_basic(sign_en: str, timeout: float = _HORO_SRC_TIMEOUT) -> dict | None:
    try:
        key = RAPIDAPI_KEYS[0] if RAPIDAPI_KEYS else ""
        if not key:
            return None
        r = requests.get(
            "https://daily-horoscope-api.p.rapidapi.com/api/Daily-Horoscope-English/",
            headers={"x-rapidapi-host": "daily-horoscope-api.p.rapidapi.com", "x-rapidapi-key": key},
            params={"zodiacSign": sign_en.capitalize(), "timePeriod": "today"},
            timeout=timeout,
        )
        if r.status_code == 200:
            d = r.json()
            return {
                "prediction": d.get("prediction", ""),
                "color": d.get("color", "").split(",")[0].strip() if d.get("color") else "",
                "number": d.get("number", "").split(",")[0].strip() if d.get("number") else "",
                "source": "Basic",
            }
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return None

def _fetch_horoscope_rashifal(sign_en: str, timeout: float = _HORO_SRC_TIMEOUT) -> dict | None:
    try:
        key = RAPIDAPI_KEYS[0] if RAPIDAPI_KEYS else ""
        if not key:
            return None
        rashi = _RASHI_MAP.get(sign_en)
        if not rashi:
            return None
        r = requests.get(
            "https://zodiac-horoscope-api-rashifal.p.rapidapi.com/astro/rashi/daily",
            headers={"x-rapidapi-host": "zodiac-horoscope-api-rashifal.p.rapidapi.com", "x-rapidapi-key": key},
            params={"rashi": rashi, "day": "today", "lang": "en"},
            timeout=timeout,
        )
        if r.status_code == 200:
            d = r.json()
            return {"prediction": d.get("desc", ""), "source": "Rashifal"}
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return None

def _fetch_horoscope_v2(sign_en: str, timeout: float = _HORO_SRC_TIMEOUT) -> dict | None:
    # 不走 weather._rapid：那邊的 timeout 固定 10 秒，這裡要能配合總時限縮短。
    # 429 換下一把 key 的做法照舊。
    stop_at = time.monotonic() + timeout
    for key in RAPIDAPI_KEYS:
        left = stop_at - time.monotonic()
        if left <= 0:
            break
        try:
            r = requests.get(
                "https://horoscope-astrology.p.rapidapi.com/today",
                headers={"x-rapidapi-host": "horoscope-astrology.p.rapidapi.com", "x-rapidapi-key": key},
                params={"sunsign": sign_en},
                timeout=left,
            )
            if r.status_code == 429:
                continue
            if r.status_code != 200:
                return None
            d = r.json()
            return d if isinstance(d, dict) and d else None
        except Exception as _exc:
            logger.warning("API error: %s", type(_exc).__name__)
            return None
    return None


def _horoscope_data(sign_en: str, deadline: float) -> dict | None:
    """多個 API 輪班，回第一個有資料的；每個來源 timeout 很短，全部加起來不超過 _HORO_API_BUDGET。"""
    stop_at = min(deadline, time.monotonic() + _HORO_API_BUDGET)
    for source in (_fetch_horoscope_advanced, _fetch_horoscope_basic, _fetch_horoscope_rashifal,
                   _fetch_horoscope_aztro, _fetch_horoscope_v2):
        left = stop_at - time.monotonic()
        if left < _HORO_MIN_STEP:
            break
        data = source(sign_en, timeout=min(_HORO_SRC_TIMEOUT, left))
        if data:
            return data
    return None


def _horoscope_gemini(prompt: str, deadline: float) -> str | None:
    """Gemini 備援只用總時限剩下的時間。"""
    left = deadline - time.monotonic()
    if left < _HORO_MIN_STEP:
        return None
    return call_gemini(prompt, timeout=min(12, left), budget=left)


def _run_bounded(fns, deadline: float) -> list:
    """每個 fn 各開一條背景執行緒，最多等到 deadline。沒回來（或丟例外）的那格是 None。"""
    results = [None] * len(fns)

    def _one(i, fn):
        try:
            results[i] = fn()
        except Exception as exc:
            logger.warning("horoscope worker error: %s", type(exc).__name__)

    threads = [threading.Thread(target=_one, args=(i, fn), daemon=True) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=max(0.0, deadline - time.monotonic()))
    return list(results)  # 複製一份：時限後才回來的結果不算


def fetch_horoscope_for_sign(sign_zh: str, deadline: float | None = None) -> str:
    """Generate horoscope for a single zodiac sign."""
    if deadline is None:
        deadline = time.monotonic() + _HORO_DEADLINE
    sign_zh = sign_zh.strip().removesuffix("座")  # Sheet／預設值可能帶「座」，表的 key 不帶
    sign_en = _ZODIAC.get(sign_zh)
    if not sign_en:
        return f"不認識「{sign_zh}」座"
    data = _horoscope_data(sign_en, deadline)
    if data:
        desc_en = data.get("description") or data.get("horoscope") or data.get("prediction", "")
        mood = data.get("mood", "")
        color = data.get("color", "")
        lucky = data.get("lucky_number", "") or data.get("luckyNumber", "") or data.get("number", "")
        compat_raw = data.get("compatibility", "") or data.get("luckySign", "")
        compat = _ZODIAC_ZH.get(str(compat_raw).lower(), compat_raw)
        if desc_en:
            desc = _smart_translate(desc_en)
            lines = [f"🔮 {sign_zh}座：{desc}"]
            extra = []
            if mood:
                extra.append(f"心情：{mood}")
            if color:
                extra.append(f"幸運色：{color}")
            if lucky:
                extra.append(f"幸運數字：{lucky}")
            if compat:
                extra.append(f"速配：{compat}座")
            if extra:
                lines.append("　".join(extra))
            return "\n".join(lines)
    return _horoscope_gemini(
        f"用輕鬆有趣的風格給{sign_zh}座今日運勢，包含：整體運勢、幸運色、幸運數字，"
        f"繁體中文，80字以內，格式：🔮 {sign_zh}座：[運勢內容]",
        deadline,
    ) or f"🔮 {sign_zh}座運勢查詢失敗"


def _bound_zodiacs():
    """回 (試算表綁定清單, 讀表有沒有成功)。
    get_all_zodiacs() 讀表失敗也回 []，分不出「沒人綁」和「讀不到」，拿到空的時候再探一次
    （讀成功的話 _get_nickname_rows 有 30 秒快取，不會多打一次 Sheets）。"""
    rows = get_all_zodiacs()
    if rows or not GOAL_SHEET_ID:
        return rows, True
    try:
        _get_nickname_rows()
        return [], True
    except Exception as exc:
        logger.warning("horoscope: 讀不到綁定星座 (%s)，改用預設成員", type(exc).__name__)
        return [], False


def _horoscope_members(deadline: float):
    """回 ([(暱稱, 星座), ...], 讀表有沒有成功)。
    預設成員照 config 的順序列出，有綁定的用綁定的星座；不在預設名單裡的綁定成員接在後面。"""
    got = _run_bounded([_bound_zodiacs], min(deadline, time.monotonic() + _HORO_SHEET_TIMEOUT))[0]
    bound, sheet_ok = got if got else ([], False)
    bound_by_nick = {nick: zodiac for _, nick, zodiac in bound}
    members = [(nick, bound_by_nick.pop(nick, None) or zodiac) for nick, zodiac in _MEMBER_ZODIACS.items()]
    members += list(bound_by_nick.items())
    return members, sheet_ok


def _horoscope_cache_key(members) -> str:
    # key 跟著實際用到的「成員→星座」走：有人當天新綁定／改綁，就不會再吃到舊的那份
    mapping = "|".join(f"{nick}={str(zodiac).strip().removesuffix('座')}" for nick, zodiac in members)
    return "horoscope_all:" + hashlib.sha1(mapping.encode("utf-8")).hexdigest()[:16]


def _fetch_sign_detail(sign_zh: str, deadline: float) -> str:
    """「今日天蠍」的單一星座版（比全員版的每人一行詳細）。"""
    sign_en = _ZODIAC[sign_zh]

    # 嘗試多個 API 輪班
    data = _horoscope_data(sign_en, deadline)

    if data:
        desc_en = data.get("description") or data.get("horoscope") or data.get("prediction", "")
        mood = data.get("mood", "")
        color = data.get("color", "")
        lucky = data.get("lucky_number", "") or data.get("luckyNumber", "")
        compat_raw = data.get("compatibility", "") or data.get("luckySign", "")
        compat = _ZODIAC_ZH.get(str(compat_raw).lower(), compat_raw)
        if desc_en:
            desc = _smart_translate(desc_en)
            lines = [f"🔮 今日{sign_zh}座運勢\n\n{desc}"]
            extra = []
            if mood:
                extra.append(f"心情：{mood}")
            if color:
                extra.append(f"幸運色：{color}")
            if lucky:
                extra.append(f"幸運數字：{lucky}")
            if compat:
                extra.append(f"速配：{compat}座")
            if extra:
                lines.append("　".join(extra))
            return "\n\n".join(lines)

    # Gemini fallback
    return _horoscope_gemini(
        f"用輕鬆有趣的風格給{sign_zh}座今日運勢，包含：整體運勢、心情、幸運色、幸運數字，"
        f"繁體中文，150字以內",
        deadline,
    ) or "🔮 占星師在睡覺，待會再問 😴"


def fetch_horoscope(text) -> str:
    # 全員、單一星座都共用同一個總時限：時間到就回，沒查完的給一行「查不到」
    deadline = time.monotonic() + _HORO_DEADLINE
    sign_zh = next((k for k in _ZODIAC if k in text), None)
    if not sign_zh:
        members, sheet_ok = _horoscope_members(deadline)
        if members:
            cache_key = _horoscope_cache_key(members)
            cached = _daily_cached(cache_key)
            if cached:
                return cached
            today = datetime.now(TW_TZ).strftime("%-m/%-d")
            results = _run_bounded(
                [lambda z=zodiac: fetch_horoscope_for_sign(z, deadline) for _, zodiac in members],
                deadline)
            fetch_time = datetime.now(TW_TZ).strftime("%H:%M")
            lines = [f"🔮 今日運勢（{today} 資料時間 {fetch_time}）\n"]
            for (nick, _), result in zip(members, results):
                lines.append(f"【{nick}】{result or _HORO_SLOW_MSG}")
            output = "\n\n".join(lines)
            # 有人沒查到就不快取，不然整天都會回同一份「查詢失敗」；
            # 讀表失敗時用的是寫死的預設名單，也不能存成今天的結果
            if sheet_ok and all(r and "查詢失敗" not in r for r in results):
                _daily_cache_set(cache_key, output)
            return output
        signs = " / ".join(_ZODIAC.keys())
        return (f"🔮 還沒有人綁定星座！\n"
                f"輸入「我是天蠍」綁定你的星座\n\n"
                f"或說「今日天蠍」直接查詢\n支援：{signs}")
    result = _run_bounded([lambda: _fetch_sign_detail(sign_zh, deadline)], deadline)[0]
    return result or f"🔮 {sign_zh}座現在查不到，等一下再問一次"

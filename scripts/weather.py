"""Weather API helpers."""
import os
import re
import threading
import requests
import logging
import random
from collections import deque
from datetime import datetime, timedelta
from goal_tracker import TW_TZ, get_today_birthdays
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi,
    ReplyMessageRequest, TextMessage,
)
from config import (
    MEMBERS, NASA_API_KEY, OWM_API_KEY, LINE_GROUP_ID,
    RAPIDAPI_KEYS, NINJA_KEYS,
    _MEMBER_BIRTHDAYS, _MEMBER_ZODIACS,
)
from utils import call_gemini
from shared.alerts import send_telegram_alert
from line_push import push_messages, push_text

logger = logging.getLogger(__name__)

# ─── Weather ──────────────────────────────────────────────

TW_CITIES = ["台北", "新北", "桃園", "台中", "台南", "高雄",
             "基隆", "花蓮", "台東", "宜蘭", "嘉義", "新竹"]


_WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"]

_TW_COORDS = {
    "台北": (25.04, 121.53), "新北": (25.01, 121.46),
    "桃園": (24.99, 121.31), "台中": (24.15, 120.67),
    "台南": (22.99, 120.21), "高雄": (22.62, 120.30),
    "基隆": (25.13, 121.74), "花蓮": (23.98, 121.60),
    "台東": (22.76, 121.14), "宜蘭": (24.75, 121.75),
    "嘉義": (23.48, 120.45), "新竹": (24.80, 120.97),
}

_OM_WMO = {
    0: "☀️ 晴天", 1: "🌤 大致晴", 2: "⛅️ 部分多雲", 3: "☁️ 陰天",
    45: "🌫 有霧", 48: "🌫 有霧",
    51: "🌦 毛毛雨", 53: "🌦 毛毛雨", 55: "🌧 小雨",
    61: "🌧 小雨", 63: "🌧 中雨", 65: "🌧 大雨",
    71: "🌨 小雪", 73: "🌨 中雪", 75: "❄️ 大雪",
    80: "🌦 陣雨", 81: "🌧 陣雨", 82: "⛈ 大陣雨",
    95: "⛈ 雷雨", 96: "⛈ 雷雨夾冰雹", 99: "⛈ 雷雨夾冰雹",
}


# 「大後天」要排在「後天」前面
_DAY_WORDS = {
    "大後天": (3, "大後天"), "後天": (2, "後天"),
    "明天": (1, "明天"), "明日": (1, "明天"),
    "今天": (0, "今天"), "今日": (0, "今天"), "現在": (0, "今天"),
}
_DAY_WORD_PATTERN = "|".join(_DAY_WORDS)

# 「天」後面接「氣」是「這禮拜天氣」的天氣，不是禮拜天（「禮拜天氣溫」例外）
_WEEKDAY_RE = re.compile(
    r"(下下個?|下個?|這個?|本|上個?)?(?:星期|禮拜|礼拜|拜|週|周)([一二三四五六日1234567]|天(?!氣(?!溫)))"
)

# _extract_city 找城市前要先拿掉的日期／時段詞
_WEEKDAY_TAIL = r"(?:[一二三四五六日末1234567]|天(?!氣(?!溫)))"
_DATE_WORDS_RE = re.compile(
    r"小棉襖|" + _DAY_WORD_PATTERN +
    r"|(?:下個?|這個?|本|上個?)(?:星期|禮拜|礼拜|週|周)" + _WEEKDAY_TAIL + r"?"
    r"|(?:星期|禮拜|礼拜)" + _WEEKDAY_TAIL + r"?"
    r"|[週周]" + _WEEKDAY_TAIL +
    r"|拜[一二三四五六]"
    r"|早上|上午|中午|下午|晚上|傍晚|半夜|凌晨|清晨|白天"
)

# 「XX天氣」的 XX 裡不算地名、可以直接丟掉的字
_PLACE_NOISE_RE = re.compile(
    r"請問|幫我查|幫忙查|幫我看|幫我|查一下|看一下|問一下|查詢|想知道|想問|告訴我|一下"
    r"|那邊|那裡|這邊|這裡|外面|戶外|室外|目前|最近|近期|未來|之後"
    r"|這幾天|這陣子|幾天|昨天|昨晚|前天|今晚|今早|明早|明晚|當天|那天|這天|夜晚|晚間|夜間|早晨"
    r"|假日|連假|過年|春節|中秋節?|端午節?|跨年|聖誕節?|元旦|國慶|清明"
    r"|下個?月|這個?月|月底|年底|今年|明年"
    r"|這種|那種|這個|那個|什麼|甚麼|怎麼樣|怎麼|怎樣|如何"
)
_PLACE_RUN_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z]+(?:[ -][A-Za-z]+)*")
_NOT_PLACE_RE = re.compile(r"[我你妳您他她它誰咱]|大家|覺得|[說問講]$")


def _parse_date_offset(text: str, anywhere: bool = False) -> tuple[int, str] | None:
    """從中文文字解析日期偏移，回傳 (offset_days, 描述)

    anywhere=True：今天/明天/後天/大後天不必在句首（「台北明天天氣」）。
    預設仍只認句首，因為 commands.py 拿這個函式當「要不要回天氣」的觸發條件，
    放寬會讓「我明天會晚回家，可以嗎」這種閒聊也被回天氣。
    """
    text = text.replace(" ", "").replace("?", "").replace("？", "")
    # 今天／明天／後天／大後天
    m = re.search(_DAY_WORD_PATTERN, text) if anywhere else re.match(_DAY_WORD_PATTERN, text)
    if m:
        return _DAY_WORDS[m.group(0)]
    # 星期/週/禮拜/周
    weekday_map = {
        "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5,
        "日": 6, "天": 6,
        "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6,
    }
    m = _WEEKDAY_RE.search(text)
    if m:
        day_char = m.group(2)
        target = weekday_map.get(day_char)
        if target is not None:
            today = datetime.now(TW_TZ).weekday()
            scope = m.group(1) or ""
            if not scope:
                # 單講星期X＝今天起最近的那天（含今天）
                offset = (target - today) % 7
            else:
                # 一週從星期一算：這週X可能已經過了（負數，由呼叫端拒絕），下週X先走到下週一再加
                weeks = 2 if scope.startswith("下下") else 1 if scope.startswith("下") else -1 if scope.startswith("上") else 0
                offset = target - today + 7 * weeks
            # 標籤依實際落在哪一週：週日問「星期五」是下週五，不能寫本週
            week = (today + offset) // 7
            label = {-1: "上週", 0: "本週", 1: "下週", 2: "下下週"}.get(week, "")
            return (offset, f"{label}星期{_WEEKDAY_NAMES[target]}")
    return None


def _geocode_place(city_en: str) -> tuple[float, float, str, str] | None:
    """用 Open-Meteo Geocoding API 查城市，回傳 (緯度, 經度, 查到的地名, 國家)"""
    try:
        r = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city_en, "count": 1, "language": "zh"},
            timeout=8,
        )
        data = r.json()
        results = data.get("results")
        if results:
            top = results[0]
            return (top["latitude"], top["longitude"],
                    str(top.get("name") or ""), str(top.get("country") or ""))
    except Exception as _exc:
        logger.warning("Geocoding failed: %s", _exc)
    return None


def _geocode_city(city_en: str) -> tuple[float, float] | None:
    """用 Open-Meteo Geocoding API 查城市座標"""
    found = _geocode_place(city_en)
    return (found[0], found[1]) if found else None


def _get_om_forecast(lat=25.04, lon=121.53):
    """Open-Meteo 7天預報"""
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat, "longitude": lon,
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weathercode",
                "timezone": "Asia/Taipei", "forecast_days": 7,
            },
            timeout=10,
        )
        d = r.json()["daily"]
        forecast = []
        for i in range(7):
            code = int(d.get("weathercode", [0]*7)[i])
            forecast.append({
                "condition": _OM_WMO.get(code, "天氣不明"),
                "temp_max": round(d["temperature_2m_max"][i]),
                "temp_min": round(d["temperature_2m_min"][i]),
                "rain_prob": round(d["precipitation_probability_max"][i]),
            })
        return forecast
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


def _weather_advice(condition: str, rain_prob: int, temp_max: int) -> str:
    advice = []
    if rain_prob >= 60:
        advice.append("☔ 記得帶傘！")
    elif rain_prob >= 30:
        advice.append("🌂 可能會下雨，建議帶傘")
    if "晴" in condition and temp_max >= 30:
        advice.append("🧴 天氣炎熱，記得擦防曬")
    elif "晴" in condition and temp_max >= 28:
        advice.append("🌞 天氣不錯，注意防曬")
    if temp_max <= 18:
        advice.append("🧥 氣溫較低，記得穿暖")
    return "\n".join(advice) if advice else ""


def _format_om_weather(offset: int, desc: str, lat=25.04, lon=121.53) -> str:
    """Open-Meteo 格式化指定日期天氣"""
    forecast = _get_om_forecast(lat, lon)
    if not forecast:
        return "（天氣資料取得失敗）"
    if offset < 0 or offset >= len(forecast):
        return "❌ 目前只支援未來7天的天氣預報"
    day = forecast[offset]
    target = datetime.now(TW_TZ) + timedelta(days=offset)
    date_str = target.strftime("%m/%d")
    weekday = _WEEKDAY_NAMES[target.weekday()]
    advice = _weather_advice(day["condition"], day["rain_prob"], day["temp_max"])
    lines = [
        f"{day['condition']}　最高 {day['temp_max']}° / 最低 {day['temp_min']}°",
        f"降雨機率 {day['rain_prob']}%",
    ]
    if advice:
        lines.append(f"\n💡 出門建議：\n{advice}")
    return f"📅 {date_str}（{weekday}）\n" + "\n".join(lines)


def _format_om_rain_check(offset: int, desc: str, lat=25.04, lon=121.53) -> str:
    """回答「會不會下雨」"""
    forecast = _get_om_forecast(lat, lon)
    if not forecast:
        return "（天氣資料取得失敗）"
    if offset < 0 or offset >= len(forecast):
        return f"❌ {desc} 超出7天預報範圍，目前只能查未來7天喔"
    day = forecast[offset]
    target_date = (datetime.now(TW_TZ) + timedelta(days=offset)).strftime("%m/%d")
    rain_prob = day["rain_prob"]
    if rain_prob >= 70:
        rain_msg = f"會下雨喔！🌧 降雨機率高達 {rain_prob}%"
    elif rain_prob >= 40:
        rain_msg = f"有可能會下雨 🌦 降雨機率 {rain_prob}%"
    elif rain_prob >= 20:
        rain_msg = f"有小機率下雨 ☁️ 降雨機率 {rain_prob}%"
    else:
        rain_msg = f"應該不會下雨 ☀️ 降雨機率只有 {rain_prob}%"
    advice = _weather_advice(day["condition"], day["rain_prob"], day["temp_max"])
    result = (
        f"📅 {desc}（{target_date}）\n"
        f"{rain_msg}\n"
        f"最高 {day['temp_max']}° / 最低 {day['temp_min']}°　{day['condition']}"
    )
    if advice:
        result += f"\n\n💡 出門建議：\n{advice}"
    return result


# 海外城市中英對照（WeatherAPI 對中文解析不穩定）
_CITY_MAP = {
    # 日本
    "北海道": "Hokkaido", "札幌": "Sapporo",
    "東京": "Tokyo", "大阪": "Osaka", "京都": "Kyoto", "沖繩": "Okinawa", "福岡": "Fukuoka",
    "名古屋": "Nagoya", "橫濱": "Yokohama", "仙台": "Sendai", "廣島": "Hiroshima",
    # 韓國
    "首爾": "Seoul", "釜山": "Busan", "濟州島": "Jeju",
    # 東南亞
    "曼谷": "Bangkok", "清邁": "Chiang Mai", "普吉島": "Phuket",
    "新加坡": "Singapore", "吉隆坡": "Kuala Lumpur", "峇里島": "Bali",
    "胡志明市": "Ho Chi Minh City", "河內": "Hanoi", "馬尼拉": "Manila",
    # 歐洲
    "倫敦": "London", "巴黎": "Paris", "柏林": "Berlin", "羅馬": "Rome",
    "馬德里": "Madrid", "阿姆斯特丹": "Amsterdam", "巴塞隆納": "Barcelona",
    "維也納": "Vienna", "布拉格": "Prague", "布達佩斯": "Budapest",
    # 美洲
    "紐約": "New York", "洛杉磯": "Los Angeles", "舊金山": "San Francisco",
    "西雅圖": "Seattle", "芝加哥": "Chicago", "波士頓": "Boston",
    "溫哥華": "Vancouver", "多倫多": "Toronto",
    # 大洋洲
    "悉尼": "Sydney", "墨爾本": "Melbourne", "奧克蘭": "Auckland",
    # 中國
    "上海": "Shanghai", "北京": "Beijing", "香港": "Hong Kong",
    "深圳": "Shenzhen", "廣州": "Guangzhou", "杭州": "Hangzhou", "成都": "Chengdu",
}


def _weatherapi_icon(condition: str) -> str:
    c = condition.lower()
    if "clear" in c or "sunny" in c:
        return "☀️"
    if "cloud" in c and ("partly" in c or "scattered" in c):
        return "⛅"
    if "cloud" in c or "overcast" in c:
        return "☁️"
    if "rain" in c and ("light" in c or "drizzle" in c):
        return "🌦"
    if "rain" in c or "shower" in c:
        return "🌧"
    if "thunder" in c or "storm" in c:
        return "⛈"
    if "snow" in c or "sleet" in c or "blizzard" in c:
        return "❄️"
    if "fog" in c or "mist" in c or "haze" in c:
        return "🌫"
    return "🌡"


def _get_weatherapi(city_en: str) -> str | None:
    """用 RapidAPI WeatherAPI 查詢，回傳格式化的天氣文字或 None"""
    try:
        d = _rapid("get", "weatherapi-com.p.rapidapi.com", "/current.json", params={"q": city_en})
        if not d or d is _QUOTA:
            return None
        loc = d.get("location", {})
        cur = d.get("current", {})
        name = loc.get("name", city_en)
        country = loc.get("country", "")
        temp = cur.get("temp_c", "?")
        condition = cur.get("condition", {}).get("text", "")
        icon = _weatherapi_icon(condition)
        return f"{icon} {name}, {country}: {condition} {temp}°C"
    except Exception as exc:
        logger.warning("WeatherAPI error: %s", exc)
        return None


def _city_to_en(city: str) -> str:
    """中文城市名轉英文（硬編碼避免全域變數失效）"""
    if city == "北海道": return "Hokkaido"
    if city == "札幌": return "Sapporo"
    if city == "東京": return "Tokyo"
    if city == "大阪": return "Osaka"
    if city == "京都": return "Kyoto"
    if city == "沖繩": return "Okinawa"
    if city == "福岡": return "Fukuoka"
    if city == "名古屋": return "Nagoya"
    if city == "橫濱": return "Yokohama"
    if city == "仙台": return "Sendai"
    if city == "廣島": return "Hiroshima"
    if city == "首爾": return "Seoul"
    if city == "釜山": return "Busan"
    if city == "濟州島": return "Jeju"
    if city == "曼谷": return "Bangkok"
    if city == "清邁": return "Chiang Mai"
    if city == "普吉島": return "Phuket"
    if city == "新加坡": return "Singapore"
    if city == "吉隆坡": return "Kuala Lumpur"
    if city == "峇里島": return "Bali"
    if city == "胡志明市": return "Ho Chi Minh City"
    if city == "河內": return "Hanoi"
    if city == "馬尼拉": return "Manila"
    if city == "倫敦": return "London"
    if city == "巴黎": return "Paris"
    if city == "柏林": return "Berlin"
    if city == "羅馬": return "Rome"
    if city == "馬德里": return "Madrid"
    if city == "阿姆斯特丹": return "Amsterdam"
    if city == "巴塞隆納": return "Barcelona"
    if city == "維也納": return "Vienna"
    if city == "布拉格": return "Prague"
    if city == "布達佩斯": return "Budapest"
    if city == "紐約": return "New York"
    if city == "洛杉磯": return "Los Angeles"
    if city == "舊金山": return "San Francisco"
    if city == "西雅圖": return "Seattle"
    if city == "芝加哥": return "Chicago"
    if city == "波士頓": return "Boston"
    if city == "溫哥華": return "Vancouver"
    if city == "多倫多": return "Toronto"
    if city == "悉尼": return "Sydney"
    if city == "墨爾本": return "Melbourne"
    if city == "奧克蘭": return "Auckland"
    if city == "上海": return "Shanghai"
    if city == "北京": return "Beijing"
    if city == "香港": return "Hong Kong"
    if city == "深圳": return "Shenzhen"
    if city == "廣州": return "Guangzhou"
    if city == "杭州": return "Hangzhou"
    if city == "成都": return "Chengdu"
    return city


_WTTR_BAD_MARKERS = ("<html", "<!doctype", "sorry", "unknown location", "error", "not found")


def _fetch_wttr_line(location: str) -> str | None:
    """查 wttr.in 的一行天氣。回應不像天氣（非 200、空的、太長、HTML、錯誤訊息）回 None，
    避免把額度用完／503 的錯誤頁貼到群組。連線例外照舊往外丟。"""
    resp = requests.get(f"https://wttr.in/{location}?format=3&lang=zh&m", timeout=8)
    if resp.status_code != 200:
        logger.warning("wttr.in status %s", resp.status_code)
        return None
    body = (resp.text or "").strip()
    if not body or len(body) > 120:
        return None
    low = body.lower()
    if any(k in low for k in _WTTR_BAD_MARKERS):
        return None
    return body


def get_weather(text):
    # 句子裡沒有地點才當台北
    city = _extract_city(text) or "台北"

    # 台灣城市用 wttr.in（穩定）
    if city in TW_CITIES:
        try:
            body = _fetch_wttr_line(city)
            if not body:
                return f"天氣查詢失敗，去 Google 查 {city} 天氣吧 😅"
            return f"🌤 {body}\n（資料來源：wttr.in）"
        except Exception as _exc:
            return f"天氣查詢失敗，去 Google 查 {city} 天氣吧 😅"

    # 海外城市：轉英文後用 wttr.in（Render 上中文地點不穩定）
    city_en = _city_to_en(city)
    try:
        body = _fetch_wttr_line(city_en)
        if not body:
            return f"❌ 找不到「{city}」的天氣資料"
        return f"🌤 {body}\n（資料來源：wttr.in）"
    except Exception as _exc:
        return f"天氣查詢失敗，去 Google 查 {city} 天氣吧 😅"


# ─── Exchange rate ────────────────────────────────────────

def get_exchange_rate(text):
    pairs = [("USD", "美金", "$"), ("JPY", "日幣", "¥"),
             ("EUR", "歐元", "€"), ("KRW", "韓元", "₩"),
             ("CNY", "人民幣", "¥")]
    targets = [p for p in pairs if p[1] in text or p[0] in text.upper()]
    if not targets:
        targets = [("USD", "美金", "$"), ("JPY", "日幣", "¥"), ("CNY", "人民幣", "¥")]
    try:
        lines = ["💱 即時匯率（對台幣）\n"]
        for code, name, symbol in targets:
            resp = requests.get(f"https://open.er-api.com/v6/latest/{code}", timeout=8)
            twd = resp.json()["rates"].get("TWD", 0)
            if code == "JPY":
                lines.append(f"  {symbol} 100 {name} = {twd*100:.2f} 台幣")
            else:
                lines.append(f"  {symbol} 1 {name} = {twd:.2f} 台幣")
        return "\n".join(lines)
    except Exception as _exc:
        return "匯率查詢失敗 😢 試試 Google 匯率"


# ─── Countdown ────────────────────────────────────────────

# 點分隔的「3.5」緊接單位就是數量，不是 3/5。單位要直接黏在數字後面（中間有空白就是標籤：
# 「倒數 10.31 萬聖節」）；單字的單位後面不能再接中文字（「1.28年夜飯」「3.14度假」的年、度是詞的開頭）。
_CD_UNIT_RE = re.compile(
    r'(?:小時|鐘頭|分鐘|公斤|公里|公分|公尺|公升|個月|(?:kg|km|cm)(?![A-Za-z])|%|％'
    r'|[分秒斤倍元塊萬千百歲年週周天次杯度折趴](?![\u4e00-\u9fff]))',
    re.IGNORECASE)


def _cd_is_decimal(text, match):
    """點分隔、沒有年份的「月.日」是不是其實是小數。只看正面證據：
    是更長數字的一部分、月日超出範圍、或緊接單位。match 的 group(1)、group(3) 是月、日。"""
    before, after = text[:match.start()], text[match.end():]
    m, d = int(match.group(1)), int(match.group(3))
    if re.search(r'[\d.]$', before) or re.match(r'[\d.]', after):
        return True  # 55.5 的一部分、1.2.3 版本號
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return True
    return bool(_CD_UNIT_RE.match(after))


def _next_feb29(today):
    from datetime import date as date_type
    year = today.year
    while True:
        try:
            nxt = date_type(year, 2, 29)
            if nxt >= today:
                return nxt
        except ValueError:
            pass
        year += 1


def handle_countdown(text):
    """回倒數文字；句子裡的數字其實是小數（「體重還有幾天能減到55.5」）且不是「倒數」開頭時回 None（不回話）。"""
    from datetime import date as date_type
    from goal_tracker import _now, TW_TZ
    now = _now()

    target = None
    label = ""
    no_leap_year = None
    saw_decimal = False
    match = re.search(r'(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})', text)
    if match:
        g = match.groups()
        try:
            target = date_type(int(g[0]), int(g[1]), int(g[2]))
            label = f"{g[1]}/{g[2]}"
        except ValueError:
            if (int(g[1]), int(g[2])) == (2, 29):
                no_leap_year = int(g[0])
    else:
        for match in re.finditer(r'(\d{1,2})([/\-.])(\d{1,2})', text):
            if match.group(2) == "." and _cd_is_decimal(text, match):
                saw_decimal = True
                continue
            g = (match.group(1), match.group(3))
            y = now.year
            m, d = int(g[0]), int(g[1])
            try:
                target = date_type(y, m, d)
                if target < now.date():
                    target = date_type(y + 1, m, d)
                label = f"{m}/{d}"
            except ValueError:
                if (m, d) == (2, 29):
                    # 下一個二月所在的年份有 2/29 就照常倒數（2027 年底問 → 2028/2/29），沒有才說明
                    feb_year = y if now.month <= 2 else y + 1
                    nxt = _next_feb29(now.date())
                    if nxt.year == feb_year:
                        target, label = nxt, "2/29"
                    else:
                        no_leap_year = feb_year
            break

    if no_leap_year is not None:
        nxt = _next_feb29(now.date())
        days = (nxt - now.date()).days
        wd = "一二三四五六日"[nxt.weekday()]
        return (f"{no_leap_year}年沒有 2/29（不是閏年），下一個 2/29 是 "
                f"{nxt.year}年{nxt.month}月{nxt.day}日 星期{wd}，還有 {days} 天 📅")

    if not target:
        if saw_decimal and not re.match(r'\s*(?:@?小棉襖[\s,，:：]*)?倒數', text):
            return None
        return "格式：倒數 2026/12/25 或 倒數 12/25"

    days = (target - now.date()).days
    if days < 0:
        return f"那天已經過了 {abs(days)} 天 😅"
    elif days == 0:
        return "🎉 就是今天！！衝啊！"
    elif days == 1:
        return f"📅 距離 {label} 剩 1 天！明天到了！！"
    else:
        return f"📅 距離 {label} 還有 {days} 天"


# ─── Fortune ─────────────────────────────────────────────

def handle_fortune():
    prompt = (
        f"請為以下三個人各生成一則今日運勢，人名：太后、毛毛、二毛。\n"
        f"風格：輕鬆有趣，像星座運勢但更貼近生活，每人 2-3 句話。\n"
        f"格式：\n"
        f"🔮 太后：...\n"
        f"🔮 毛毛：...\n"
        f"🔮 二毛：...\n"
        f"不要太正面或太負面，要有趣、可信、帶一個小建議。"
    )
    result = call_gemini(prompt)
    return result or "🔮 今日運勢：系統占卜中...水晶球破掉了 😅"


# ─── Who pays ────────────────────────────────────────────

def handle_who_pays(text):
    chosen = random.choice(MEMBERS)
    phrases = [
        f"🎰 轉啊轉啊轉... 今天是【{chosen}】！請客！💸",
        f"🎯 命運之輪選中了...{chosen}！不許賴帳 😈",
        f"✨ 今天的幸運請客人是...{chosen}！恭喜恭喜 🎉",
    ]
    return random.choice(phrases)


# ─── Draw lots ───────────────────────────────────────────

def handle_draw_lots(text):
    after = re.sub(r'^(抽籤|幫我選|幫我決定|選一個)\s*', '', text).strip()
    if after:
        options = [o.strip() for o in re.split(r'[/、\s,，]+', after) if o.strip()]
        if len(options) >= 2:
            chosen = random.choice(options)
            return f"🎋 抽籤結果：【{chosen}】！就這個！不准後悔 😤"
    choices = ["✅ 可以！去吧！", "❌ 不行！再想想！", "🤔 再考慮一下", "😅 隨便啦你決定", "🎲 丟銅板決定吧"]
    return f"🎋 {random.choice(choices)}"


# ─── Auto-reply handlers ─────────────────────────────────

def handle_joke(_):
    return call_gemini(
        "請說一個台灣年輕人喜歡的冷笑話，有笑點但很冷，繁體中文，不超過 4 行，最後加一個 😂"
    ) or "😅 ...笑了嗎（靜音）"


def handle_fun_fact(_):
    return call_gemini(
        "請分享一個有趣的冷知識，讓人覺得「認真嗎！？」，繁體中文，不超過 3 句，開頭加 🤯"
    ) or "🤯 我腦袋當機了，明天再說"


# ─── Easter eggs ─────────────────────────────────────────


def fetch_cat_image() -> str | None:
    try:
        r = requests.get("https://api.thecatapi.com/v1/images/search", timeout=8)
        return r.json()[0]["url"]
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


def fetch_dog_image() -> str | None:
    try:
        r = requests.get("https://dog.ceo/api/breeds/image/random", timeout=8)
        url = r.json().get("message", "")
        return url if url.startswith("https") else None
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


_POKEMON_TYPES = {
    "normal": "一般", "fire": "火", "water": "水", "electric": "電",
    "grass": "草", "ice": "冰", "fighting": "格鬥", "poison": "毒",
    "ground": "地面", "flying": "飛行", "psychic": "超能力", "bug": "蟲",
    "rock": "岩石", "ghost": "幽靈", "dragon": "龍", "dark": "惡",
    "steel": "鋼", "fairy": "妖精",
}


def fetch_random_pokemon() -> str:
    try:
        pid = random.randint(1, 898)
        p = requests.get(f"https://pokeapi.co/api/v2/pokemon/{pid}", timeout=8).json()
        s = requests.get(f"https://pokeapi.co/api/v2/pokemon-species/{pid}", timeout=8).json()
        zh_name = next((n["name"] for n in s["names"] if n["language"]["name"] == "zh-Hant"), p["name"].capitalize())
        types = "／".join(_POKEMON_TYPES.get(t["type"]["name"], t["type"]["name"]) for t in p["types"])
        height, weight = p["height"] / 10, p["weight"] / 10
        flavor = next(
            (f["flavor_text"].replace("\n", "").replace("\f", "")
             for f in s["flavor_text_entries"] if f["language"]["name"] == "zh-Hant"),
            "",
        )
        lines = [f"🎮 今日寶可夢：#{pid} {zh_name}", f"屬性：{types}　身高 {height}m　體重 {weight}kg"]
        if flavor:
            lines.append(f"📖 {flavor[:70]}")
        return "\n".join(lines)
    except Exception as _exc:
        return "🎮 寶可夢跑掉了，再抽一次吧！"


def fetch_advice() -> str:
    try:
        r = requests.get("https://api.adviceslip.com/advice", timeout=8)
        advice = r.json()["slip"]["advice"]
        return f"💡 今日忠告（英）\n{advice}"
    except Exception as _exc:
        return "💡 建議你今天多喝水 🫗"


def fetch_fox_image() -> str | None:
    try:
        r = requests.get("https://randomfox.ca/floof/", timeout=8)
        return r.json().get("image")
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


def fetch_shiba_image() -> str | None:
    try:
        r = requests.get("https://dog.ceo/api/breed/shiba/images/random", timeout=8)
        return r.json().get("message")
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


def fetch_animal_image(animal: str) -> str | None:
    try:
        r = requests.get(f"https://some-random-api.com/animal/{animal}", timeout=8)
        return r.json().get("image")
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        return None


def fetch_nasa_apod() -> tuple[str, str | None]:
    cached = _daily_cached("nasa_apod")
    if cached:
        # 快取走 JSON，tuple 讀回來是 list；呼叫端靠 isinstance(tuple) 分文字跟圖片
        if isinstance(cached, (list, tuple)):
            return cached[0], (cached[1] if len(cached) > 1 else None)
        return cached, None

    # 如果沒有 API Key，直接用 AI 生成，不要讓使用者等不到回應
    if not NASA_API_KEY:
        try:
            text = call_gemini("給我一段 100 字以內的宇宙/天文冷知識或今日星空小語，用繁體中文，開頭加 '🌌 今日宇宙：'，內容溫暖有趣")
            return (text or "🌌 今日宇宙：宇宙很大，我們的煩惱很小。抬頭看看星空吧！✨"), None
        except Exception:
            return "🌌 今日宇宙：宇宙很大，我們的煩惱很小。抬頭看看星空吧！✨", None

    for attempt in range(3):
        try:
            r = requests.get(
                "https://api.nasa.gov/planetary/apod",
                params={"api_key": NASA_API_KEY},
                timeout=25 if attempt == 0 else 40,
            )
            d = r.json()
            # 檢查 API 是否回傳錯誤
            if d.get("code") or d.get("error"):
                raise Exception(f"NASA API error: {d}")
            title = d.get("title", "")
            explanation = (d.get("explanation") or "")[:400]
            media_type = d.get("media_type", "image")
            url = d.get("url", "") if media_type == "image" else None
            text = f"🌌 今日宇宙：{title}\n{explanation}..."
            result = (text, url)
            _daily_cache_set("nasa_apod", result)
            return result
        except requests.exceptions.Timeout:
            if attempt < 2:
                import time
                time.sleep(2)
                continue
            # 超時 fallback：用 AI 生成
            try:
                text = call_gemini("給我一段 100 字以內的宇宙/天文冷知識，用繁體中文，開頭加 '🌌 今日宇宙：'")
                return (text or "🌌 今日宇宙：NASA 伺服器回應較慢，請稍後再試 🌌"), None
            except Exception:
                return "🌌 今日宇宙：NASA 伺服器回應較慢，請稍後再試 🌌", None
        except Exception as _exc:
            # API 錯誤 fallback：用 AI 生成
            try:
                text = call_gemini("給我一段 100 字以內的宇宙/天文冷知識，用繁體中文，開頭加 '🌌 今日宇宙：'")
                return (text or "🌌 今日宇宙：NASA 暫時無法連線，但我們的想像力無限 😢"), None
            except Exception:
                return "🌌 今日宇宙：NASA 暫時無法連線，但我們的想像力無限 😢", None
    return "🌌 今日宇宙：NASA 暫時無法連線，但我們的想像力無限 😢", None


# ─── RapidAPI 共用 helper ─────────────────────────────────

_QUOTA = object()  # sentinel: API quota exceeded
_QUOTA_MSG = "😅 今天 API 額度用完囉，明天再來試試！"

_rapid_idx = 0   # round-robin index for RapidAPI keys
_ninja_idx = 0   # round-robin index for API Ninjas keys


def _rapid(method: str, host: str, path: str, **kwargs):
    global _rapid_idx
    if not RAPIDAPI_KEYS:
        return None
    extra_headers = kwargs.pop("headers", {})
    n = len(RAPIDAPI_KEYS)
    for attempt in range(n):
        key = RAPIDAPI_KEYS[(_rapid_idx + attempt) % n]
        headers = {"x-rapidapi-key": key, "x-rapidapi-host": host, **extra_headers}
        try:
            r = getattr(requests, method)(
                f"https://{host}{path}", headers=headers, timeout=10, **kwargs
            )
            if r.status_code == 429:
                logger.warning("[RapidAPI] 429 key %s/%s: %s%s", (_rapid_idx+attempt)%n+1, n, host, path)
                continue  # try next key
            r.raise_for_status()
            _rapid_idx = (_rapid_idx + attempt + 1) % n  # advance after success
            return r.json()
        except Exception as e:
            logger.warning("[RapidAPI] %s%s → %s", host, path, e)
            return None
    logger.warning("[RapidAPI] all %s keys quota exceeded: %s%s", n, host, path)
    return _QUOTA


def _ninja(path: str, **kwargs):
    global _ninja_idx
    if not NINJA_KEYS:
        return _rapid("get", "api-ninjas.p.rapidapi.com", path, **kwargs)
    n = len(NINJA_KEYS)
    for attempt in range(n):
        key = NINJA_KEYS[(_ninja_idx + attempt) % n]
        try:
            r = requests.get(
                f"https://api.api-ninjas.com{path}",
                headers={"X-Api-Key": key},
                timeout=10,
                **kwargs,
            )
            if r.status_code == 429:
                logger.warning("[api-ninjas] 429 key %s/%s: %s", (_ninja_idx+attempt)%n+1, n, path)
                continue  # try next key
            r.raise_for_status()
            _ninja_idx = (_ninja_idx + attempt + 1) % n  # advance after success
            return r.json()
        except Exception as e:
            logger.warning("[api-ninjas] %s → %s", path, e)
            return None
    # all ninja keys exhausted, fall back to RapidAPI
    return _rapid("get", "api-ninjas.p.rapidapi.com", path, **kwargs)


# ─── State wrappers (SQLite-backed, survives restarts) ──
from state import (
    daily_get as _daily_get,
    daily_set as _daily_set,
    chat_append as _chat_append,
    chat_get as _chat_get,
)

def _remember(nickname: str, text: str):
    _chat_append(nickname, text)

def _get_recent_context(n: int = 8) -> str:
    recent = _chat_get(n)
    if not recent:
        return ""
    return "\n".join(f"{nick}：{msg}" for nick, msg in recent)

def _daily_cached(key: str):
    date_str = datetime.now(TW_TZ).strftime("%Y-%m-%d")
    return _daily_get(key, date_str)

def _daily_cache_set(key: str, value):
    date_str = datetime.now(TW_TZ).strftime("%Y-%m-%d")
    _daily_set(key, value, date_str)


# ─── Async reply → push helper ────────────────────────────

# LINE messaging configuration (local copy for _async_push placeholder reply)
_configuration = None

def _get_configuration():
    global _configuration
    if _configuration is None:
        token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
        _configuration = Configuration(access_token=token)
    return _configuration


def _async_push(reply_token: str, placeholder: str, fn, *args):
    """Reply ⏳ immediately, run fn(*args) in background, push actual result."""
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
                msgs.append({"type": "image",
                             "originalContentUrl": img_r,
                             "previewImageUrl": img_r})
            push_messages(LINE_GROUP_ID, msgs)
        except Exception as e:
            logger.warning("async_push error: %s", e)
            send_telegram_alert(f"async_push 失敗：{e}")
    threading.Thread(target=_run, daemon=True).start()


def push_to_group(text: str):
    push_text(LINE_GROUP_ID, text)


def _fetch_weather_for_greeting():
    try:
        d = get_owm_weather("台北")
        if d:
            desc = d["weather"][0].get("description", "")
            temp = round(d["main"]["temp"])
            humidity = d["main"]["humidity"]
            rain = d.get("rain", {}).get("1h", 0) or d.get("rain", {}).get("3h", 0)
            info = f"台北天氣：{desc} {temp}°C 濕度{humidity}%"
            if rain:
                info += f" 有雨{rain}mm，記得帶傘"
            return info
    except Exception as e:
        logger.warning("API error: %s", e)
    return ""


def _fetch_birthdays_for_greeting(today_mmdd: str):
    nicks = get_today_birthdays()
    if not nicks:
        nicks = [nick for nick, bd in _MEMBER_BIRTHDAYS.items() if bd == today_mmdd]
    return nicks


# ─── 早安推播的時段與一天一次保護 ───────────────────────
# 12/12 20:29、12/13 18:19 群組收到「早安／週末好」：外部的 GitHub Actions 排程
# （weiwei-reminders 的 LINE Morning Push，cron 23:50 UTC＝台北 07:50）被 GitHub 延遲了
# 好幾個小時才打 /daily_push，而 /daily_push 沒有任何時段檢查，晚上照樣送早安。
MORNING_START_HOUR = 5    # 台北 05:00（含）
MORNING_END_HOUR = 11     # 台北 11:00（不含）之後一律不送早安
MORNING_MARKER_KEY = "morning_greeting_last_run"


def _to_taipei(now=None):
    if now is None:
        return datetime.now(TW_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=TW_TZ)
    return now.astimezone(TW_TZ)


def morning_window_ok(now=None) -> bool:
    """現在（台北）是不是可以送早安的時段。"""
    h = _to_taipei(now).hour
    return MORNING_START_HOUR <= h < MORNING_END_HOUR


def _day_part(h: int) -> str:
    return "凌晨" if h < 5 else "早上" if h < 11 else "中午" if h < 13 else "下午" if h < 18 else "晚上"


def run_morning_greeting(now=None) -> str:
    """排程用的早安：只在台北早上時段送、而且一個台北日只送一次。
    回傳 "sent" / "already" / "skipped"。標記讀不到時丟 goal_tracker.SheetsUnavailable（不送，寧可漏不重送）。"""
    import goal_tracker
    now = _to_taipei(now)
    if not morning_window_ok(now):
        logger.warning("morning greeting skipped: outside window (%s)", now.isoformat())
        return "skipped"
    today = now.strftime("%Y-%m-%d")
    if goal_tracker.get_setting(MORNING_MARKER_KEY, strict=True) == today:
        return "already"
    send_morning_greeting(now)
    if not goal_tracker.set_setting(MORNING_MARKER_KEY, today):
        logger.error("morning greeting sent but marker not saved")
        send_telegram_alert("早安已送出，但今天的標記存不進 Sheets，可能會重送")
    return "sent"


def send_morning_greeting(now=None):
    """直接生成並推送（不檢查時段、不檢查今天送過沒）。排程請用 run_morning_greeting。
    手動（!測試早安）在非早上時段呼叫時，改寫成符合當下時段的問候，不說早安。"""
    from festivals import get_festival

    today = _to_taipei(now)
    weekdays = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]
    weekday = weekdays[today.weekday()]
    date_str = today.strftime(f"%-m月%-d日 {weekday}")
    today_mmdd = today.strftime("%m-%d")

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_weather = ex.submit(_fetch_weather_for_greeting)
        f_bdays = ex.submit(_fetch_birthdays_for_greeting, today_mmdd)
        weather_info = f_weather.result()
        birthday_nicks = f_bdays.result()

    birthday_str = f"今天是 {'、'.join(birthday_nicks)} 的生日！" if birthday_nicks else ""

    # 節日查表，不問 Gemini（它會編，例如把 8/25 說成七夕）
    holiday = get_festival(today)
    holiday_str = f"今天是{holiday}！" if holiday else ""

    # 沒抓到天氣就不要叫它寫天氣提醒，不然它會自己編一個
    if weather_info:
        weather_rule = "加入天氣提醒，如有節日或生日也自然帶入。"
    else:
        weather_rule = (
            "如有節日或生日就自然帶入。"
            "上面沒有天氣資料，完全不要提到天氣、氣溫、下雨或帶傘，也不要猜。"
        )

    is_morning = morning_window_ok(today)
    part = _day_part(today.hour)
    if is_morning:
        greet_rule = "幫我寫一則給朋友群的早安問候，"
    else:
        greet_rule = (f"現在是{part} {today:%H:%M}，不是早上。幫我寫一則符合{part}時段的問候，"
                      "不准說早安、不准說「美好的一天開始」或祝今天一整天的話，")
    msg = call_gemini(
        f"今天是{date_str}。{weather_info}\n"
        f"{holiday_str}{birthday_str}\n"
        f"{greet_rule}"
        "輕鬆活潑、120字以內、繁體中文，"
        f"{weather_rule}"
        "上面沒有寫節日就代表今天沒有節日，"
        "絕對不要自己補上任何節日、紀念日或提到節慶，也不要猜。"
        "結尾加一個 emoji。不要加大家好。"
    ) or (f"☀️ 早安！今天是{date_str}，{weather_info or '新的一天開始了'}！{birthday_str}" if is_morning
          else f"👋 {part}好！今天是{date_str}。{birthday_str}")

    push_to_group(msg)
    logger.info("Morning greeting sent at %s", today.strftime("%H:%M"))


_LANG_MAP = {
    "日文": "ja", "日語": "ja",
    "英文": "en", "英語": "en",
    "韓文": "ko", "韓語": "ko",
    "義大利文": "it", "意大利文": "it",
    "法文": "fr", "法語": "fr",
    "西班牙文": "es", "西語": "es",
    "德文": "de", "德語": "de",
    "泰文": "th", "泰語": "th",
    "越南文": "vi",
    "葡文": "pt", "葡萄牙文": "pt",
    "俄文": "ru",
    "繁中": "zh-TW", "繁體中文": "zh-TW",
    "簡中": "zh-CN", "簡體中文": "zh-CN",
    "阿拉伯文": "ar",
}
_LANG_DISPLAY = {v: k for k, v in list(_LANG_MAP.items())}


def translate_text(text: str, target_lang: str) -> str:
    d = _rapid(
        "post", "text-translator2.p.rapidapi.com", "/translate",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={"source_language": "auto", "target_language": target_lang, "text": text},
    )
    if d is _QUOTA:
        return _QUOTA_MSG
    if not d:
        return "翻譯失敗，等一下再試 😢"
    translated = (d.get("data") or {}).get("translatedText", "")
    if not translated:
        return "翻譯失敗，等一下再試 😢"
    lang_name = _LANG_DISPLAY.get(target_lang, target_lang)
    return f"🌐 {lang_name}\n{translated}"


def handle_translate(user_id: str, text: str) -> str:
    m = re.match(r'^翻\s+(\S+)\s+(.+)', text)
    if m:
        code = _LANG_MAP.get(m.group(1))
        if not code:
            return f"不認識「{m.group(1)}」\n支援：{'、'.join(list(_LANG_MAP.keys())[:10])}..."
        return translate_text(m.group(2), code)
    m = re.match(r'^翻\s+(\S+)$', text)
    if m:
        code = _LANG_MAP.get(m.group(1))
        if not code:
            return f"不認識「{m.group(1)}」\n支援：{'、'.join(list(_LANG_MAP.keys())[:10])}..."
        from state import translate_set
        translate_set(user_id, code)
        return f"要翻成{m.group(1)}，請傳要翻的文字 👇\n（傳「取消」取消）"
    langs = "、".join(list(_LANG_MAP.keys())[:8]) + "..."
    return f"格式：翻 日文 要翻的文字\n支援：{langs}"


# ─── Weather upgrade ──────────────────────────────────────

_OWM_CITY_MAP = {
    "台北": "Taipei,TW", "新北": "New Taipei,TW", "桃園": "Taoyuan,TW",
    "台中": "Taichung,TW", "台南": "Tainan,TW", "高雄": "Kaohsiung,TW",
    "基隆": "Keelung,TW", "花蓮": "Hualien,TW", "台東": "Taitung,TW",
    "宜蘭": "Yilan,TW", "嘉義": "Chiayi,TW", "新竹": "Hsinchu,TW",
}

_OWM_ICON = {
    "clear sky": "☀️", "few clouds": "🌤", "scattered clouds": "⛅",
    "broken clouds": "🌥", "overcast clouds": "☁️",
    "light rain": "🌦", "moderate rain": "🌧", "heavy rain": "🌧",
    "thunderstorm": "⛈", "snow": "❄️", "mist": "🌫", "fog": "🌫",
    "haze": "🌫", "drizzle": "🌦",
}


def get_owm_weather(city_zh: str = "台北") -> dict | None:
    q = _OWM_CITY_MAP.get(city_zh, f"{city_zh},TW")
    try:
        r = requests.get(
            "https://api.openweathermap.org/data/2.5/weather",
            params={"q": q, "appid": OWM_API_KEY, "units": "metric", "lang": "zh_tw"},
            timeout=8,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as _exc:
        logger.warning("API error: %s", _exc)
        pass
    return None


def format_owm_weather(city_zh: str = "台北") -> str:
    d = get_owm_weather(city_zh)
    if not d:
        return get_weather(city_zh)
    try:
        desc = d["weather"][0].get("description", "")
        desc_en = d["weather"][0].get("main", "").lower()
        icon = next((v for k, v in _OWM_ICON.items() if k in desc_en or k in desc.lower()), "🌡")
        temp = round(d["main"]["temp"])
        feels = round(d["main"]["feels_like"])
        humidity = d["main"]["humidity"]
        wind = round(d["wind"]["speed"] * 3.6)  # m/s → km/h
        rain = d.get("rain", {}).get("1h", 0) or d.get("rain", {}).get("3h", 0)
        rain_str = f"　降雨 {rain}mm" if rain else ""
        return (
            f"{icon} {city_zh} 天氣\n"
            f"{desc}　{temp}°C（體感 {feels}°C）\n"
            f"濕度 {humidity}%　風速 {wind} km/h{rain_str}"
        )
    except Exception as _exc:
        return get_weather(city_zh)


def _extract_city(text: str) -> str | None:
    """從文字提取城市名稱，回傳城市或 None"""
    for c in TW_CITIES:
        if c in text:
            return c
    # 先拿掉日期／時段詞，不把「星期五」「早上」拿去當地名查
    rest = _DATE_WORDS_RE.sub(" ", text)
    found = [(rest.find(c), -len(c), c) for c in _CITY_MAP if c in rest]
    if found:
        return min(found)[2]
    # 「墾丁明天會下雨嗎」沒有「天氣」兩個字，_free_text_place 不會猜；
    # 這幾個地名「XX天氣」本來就照字面拿去查，這裡只是不必等「天氣」兩個字。
    # 地名要在天氣字眼前面（「天氣好熱屏東」不算）。
    wx = _PLACE_WX_RE.search(rest)
    found = [(rest.find(c), c) for c in _TW_LITERAL_PLACES
             if c in rest and (not wx or rest.find(c) < wx.start())]
    # 後來補的縣市（彰化、雲林、臺X）：只在句子裡只點名一個地方時才用，
    # 兩個地方以上照舊（舊表有就用舊表，沒有就照原本的路走）。
    extra = [(m.start(), _TW_EXTRA_PLACES[m.group(1) or m.group(2)])
             for m in _TW_EXTRA_RE.finditer(rest)
             if not wx or m.start() < wx.start()]
    # 算「幾個地方」時不看前面的字、也不管在不在天氣字眼後面
    # （「臺中跟臺南」「彰化明天會下雨嗎雲林呢」都算兩個）
    named = {c for c in _TW_LITERAL_PLACES if c in rest} | \
            {_TW_EXTRA_PLACES[k] for k in _TW_EXTRA_PLACES if k in rest}
    if extra and len(named) == 1:
        place = min(found + extra)[1]
        # 有「天氣」時原本就照字面查；照字面查的不是同一個地方（「彰化跟斗六天氣」）就照舊
        literal = _free_text_place(rest)
        if literal is None or _TW_EXTRA_PLACES.get(literal, literal) == place:
            return place
    if found:
        return min(found)[1]
    return _free_text_place(rest)


# 不在 TW_CITIES 的台灣地名，照字面查（跟「墾丁天氣」走同一條 geocoding 路）。
_TW_LITERAL_PLACES = ("墾丁", "屏東", "澎湖", "金門", "苗栗", "南投")
# 彰化、雲林跟上面一樣照字面查（「明天彰化天氣」本來就這樣查）；臺X 換成 TW_CITIES 的寫法。
# 連江沒收：福建也有連江縣，geocoder 查不準。
# 臺常是前一個詞的字（「露臺東西」「窗臺中間」「站臺北邊」），所以臺X 只在句首、
# 非中文字後面（日期詞已換成空白），或「去到在住回從來往」後面才算地名。
# 「彰化銀行」到處都有分行，不算彰化。
_TW_EXTRA_PLACES = {"彰化": "彰化", "雲林": "雲林",
                    "臺北": "台北", "臺中": "台中", "臺南": "台南", "臺東": "台東"}
_TW_EXTRA_RE = re.compile(
    r"(?:^|(?<=[^一-鿿])|(?<=[去到在住回從來往]))(臺北|臺中|臺南|臺東)"
    r"|(彰化|雲林)(?!銀行)")
_PLACE_WX_RE = re.compile(r"天氣|雨|傘|氣溫|溫度|冷|熱|晴|陰|風|雪")


def _free_text_place(rest: str) -> str | None:
    """「屏東天氣」「tokyo 天氣」：不在對照表的地名，照字面拿去查。

    只看「天氣」前面的字，而且拿掉雜字後要剛好剩一段 2~6 個中文字（或一個英文地名）。
    沒有「天氣」兩個字的句子不猜（「明天上班要帶傘嗎」不能去查「上班」）。
    """
    if "天氣" not in rest:
        return None
    before = _PLACE_NOISE_RE.sub(" ", rest.split("天氣", 1)[0])
    runs = []
    for run in _PLACE_RUN_RE.findall(before):
        run = re.sub(r"^[查看問去在到]+|的+$", "", run)
        if len(run) >= 2:
            runs.append(run)
    if len(runs) != 1:
        return None
    place = runs[0]
    if len(place) > (20 if place.isascii() else 6):
        return None
    if _NOT_PLACE_RE.search(place) or any(m in place for m in MEMBERS):
        return None
    return place


def _dated_weather_reply(text: str, place: str, offset: int, desc: str, lat, lon) -> str:
    # 回覆一定帶地名：沒講地點時是預設的台北，要讓人看得出是哪裡的預報
    if any(k in text for k in ["下雨", "會不會", "帶傘", "雨"]):
        return f"📍 {place}\n{_format_om_rain_check(offset, desc, lat, lon)}"
    return f"🌡 {place} {desc}天氣\n\n{_format_om_weather(offset, desc, lat, lon)}"


def get_weather_v2(text: str) -> str:
    # 無論有無日期，先提取城市名稱
    city = _extract_city(text)

    # 檢查是否有日期關鍵詞
    date_result = _parse_date_offset(text, anywhere=True)
    if date_result:
        offset, desc = date_result
        # 「這週X」這週已經過了：天氣不會是在問過去，改查下一個X（解析器照舊回負數，
        # 因為「這週X」的定義是本週那天；上週X 標籤是「上週」，不會進來）
        if offset < 0 and desc.startswith("本週"):
            offset += 7
            desc = "下週" + desc[2:]
        if offset < 0:
            return f"❌ {desc}已經過了，天氣預報只能查今天起7天內喔"
        if offset >= 7:
            return f"❌ {desc} 超出7天預報範圍，目前只能查未來7天喔"

        # 海外城市（非台灣）→ 先用 geocoding 找座標，再用 Open-Meteo 詳細預報
        if city and city not in TW_CITIES:
            city_en = _city_to_en(city)
            found = _geocode_place(city_en)
            if found:
                lat, lon, name, country = found
                # geocoder 是模糊比對，把實際查到的地名也寫出來
                extra = "・".join(dict.fromkeys(
                    p for p in (name, country) if p and p not in (city, city_en)))
                place = f"{city}（{extra}）" if extra else city
                return _dated_weather_reply(text, place, offset, desc, lat, lon)
            # geocoding 失敗則 fallback wttr.in
            try:
                body = _fetch_wttr_line(city_en)
                if not body:
                    return f"❌ 找不到「{city}」的天氣資料"
                return f"🌤 {body}\n（資料來源：wttr.in）"
            except Exception:
                return f"天氣查詢失敗，去 Google 查 {city} 天氣吧 😅"

        # 台灣城市 + 日期 → Open-Meteo（使用該城市座標）
        lat, lon = _TW_COORDS.get(city, (25.04, 121.53))
        return _dated_weather_reply(text, city or "台北", offset, desc, lat, lon)

    # 無日期，維持原有邏輯
    if not city:
        return get_weather(text)
    if city in TW_CITIES:
        return format_owm_weather(city)
    return get_weather(text)

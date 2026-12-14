"""
十日目標追蹤 — Google Sheets 存取（含 token 快取）
Sheets 結構:
  Tab「目標」: cycle_id | member | goals | created_at
  Tab「打卡」: timestamp | cycle_id | day | member | content
  Tab「暱稱」: user_id | nickname | zodiac（星座中文）
  Tab「設定」: key | value  （存 last_activity 等全域設定）
"""

import os
import re
import time
import logging
import threading
import calendar
import functools
import requests
from datetime import datetime, timezone, timedelta

TW_TZ = timezone(timedelta(hours=8))


def _is_valid_line_user_id(uid: str) -> bool:
    """LINE user IDs start with U followed by hex chars (len ≥ 30)."""
    return bool(uid) and isinstance(uid, str) and uid.startswith("U") and len(uid) >= 30 and re.match(r"^U[a-f0-9]+$", uid, re.I) is not None

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REFRESH_TOKEN = os.environ.get("GOOGLE_REFRESH_TOKEN", "")
GOAL_SHEET_ID = os.environ.get("GOAL_SHEET_ID", "")

# ─── Token cache ──────────────────────────────────────────
_token_cache = {"token": None, "expires_at": 0}
_token_lock = threading.Lock()


class GoogleAuthError(RuntimeError):
    """Raised when Google OAuth token refresh fails (e.g. expired/invalid refresh_token)."""
    pass


class SheetsUnavailable(Exception):
    """Google 授權或 Sheets 讀取失敗。用來和「真的沒資料」區分。"""
    pass


def _get_token():
    now = time.time()
    with _token_lock:
        if _token_cache["token"] and _token_cache["expires_at"] > now + 60:
            return _token_cache["token"]
    try:
        r = requests.post("https://oauth2.googleapis.com/token", data={
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "refresh_token": GOOGLE_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        }, timeout=10)
        data = r.json()
        if not r.ok:
            err = data.get("error_description") or data.get("error") or f"HTTP {r.status_code}"
            logging.error("Google OAuth failed: %s", err)
            raise GoogleAuthError(f"Google OAuth failed: {err}")
        token = data.get("access_token")
        if not token:
            logging.error("Google OAuth returned no access_token: %s", data)
            raise GoogleAuthError("Google OAuth returned no access_token")
        with _token_lock:
            _token_cache["token"] = token
            _token_cache["expires_at"] = now + data.get("expires_in", 3600)
        return token
    except Exception:
        logging.exception("_get_token failed")
        raise


# ─── Nickname cache (10 min TTL, max 100 entries) ─────────
_nickname_cache = {}  # {user_id: (timestamp, nickname_or_None)}
_NICKNAME_TTL = 600
_NICKNAME_MAX = 100

# ─── Nickname rows cache (30 sec TTL) ─────────────────────
_nickname_rows_cache = {}  # {"rows": [...], "ts": timestamp}
_NICKNAME_ROWS_TTL = 30

# ─── Goals cache (in-process, 5 min TTL, max 50 entries) ──
_goals_cache = {}  # {cycle_id: (timestamp, {member: [goals]})}
_GOALS_TTL = 300
_GOALS_MAX = 50


def _trim_cache(cache: dict, max_size: int):
    if len(cache) > max_size:
        # Remove oldest entries by timestamp (assuming tuple format (ts, value))
        sorted_items = sorted(cache.items(), key=lambda x: x[1][0] if isinstance(x[1], tuple) else 0)
        for k, _ in sorted_items[:len(cache) - max_size]:
            del cache[k]


def _now():
    return datetime.now(TW_TZ)


# ─── 試算表日期解析 ───────────────────────────────────────
# 寫入用 USER_ENTERED，「2026-12-06 21:03」會變成真的日期儲存格，
# 讀回來是顯示格式（2026/12/6、12/6/2026 21:03:11、下午 9:03:11、序號…），不一定是寫進去的字串。
_SHEETS_EPOCH = datetime(1899, 12, 30)
_DATE_RE = re.compile(
    r"^\s*(?:(?P<y1>\d{4})[-/.](?P<m1>\d{1,2})[-/.](?P<d1>\d{1,2})"
    r"|(?P<y3>\d{4})年(?P<m3>\d{1,2})月(?P<d3>\d{1,2})日"
    r"|(?P<m2>\d{1,2})/(?P<d2>\d{1,2})/(?P<y2>\d{4}))"
    # 時間前要有空白或 T；「…日」後面可直接接時間（2026年12月6日下午9:03）
    r"(?:(?:[ T]+|(?<=日))(?P<ap1>上午|下午|AM|PM|am|pm)?\s*(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2})(?:\.\d+)?)?"
    r"\s*(?P<ap2>上午|下午|AM|PM|am|pm)?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?)?\s*$"
)
# 寫入格式本身（YYYY-MM-DD 或 YYYY-MM-DD HH:MM[:SS]，無時區）：前 10 字就是台北日期，不必完整解析
_PLAIN_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?: \d{1,2}:\d{2}(?::\d{2})?)?")


def parse_sheet_datetime(value, allow_serial: bool = True):
    """把試算表讀回來的日期／時間轉成台北時區 aware datetime；認不得回 None。
    支援 Y-M-D、Y/M/D、M/D/Y（可帶時間、上午/下午、AM/PM）與 Sheets 序號。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        s = str(value).strip()
        m = _DATE_RE.match(s)
        if m:
            try:
                y = int(m["y1"] or m["y2"] or m["y3"])
                mo = int(m["m1"] or m["m2"] or m["m3"])
                d = int(m["d1"] or m["d2"] or m["d3"])
                h = int(m["H"] or 0); mi = int(m["M"] or 0); sec = int(m["S"] or 0)
                ap = (m["ap1"] or m["ap2"] or "").upper()
                if ap in ("下午", "PM") and h < 12:
                    h += 12
                elif ap in ("上午", "AM") and h == 12:
                    h = 0
                tz = TW_TZ
                if m["tz"]:
                    # 帶時區的 ISO 字串：照它的時區解讀，再換成台北
                    t = m["tz"]
                    if t == "Z":
                        tz = timezone.utc
                    else:
                        sign = -1 if t[0] == "-" else 1
                        digits = t[1:].replace(":", "")
                        tz = timezone(sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
                return datetime(y, mo, d, h, mi, sec, tzinfo=tz).astimezone(TW_TZ)
            except ValueError:
                return None
        try:
            num = float(s)
        except ValueError:
            return None
    # 序號：只接受合理範圍（約 1982～2118 年），避免把一般數字當日期
    if not allow_serial or not (30000 <= num < 80000):
        return None
    naive = _SHEETS_EPOCH + timedelta(seconds=round(num * 86400))
    return naive.replace(tzinfo=TW_TZ)


@functools.lru_cache(maxsize=4096)
def _valid_ymd(ymd: str) -> bool:
    y, mo, d = int(ymd[:4]), int(ymd[5:7]), int(ymd[8:10])
    return y >= 1 and 1 <= mo <= 12 and 1 <= d <= calendar.monthrange(y, mo)[1]


@functools.lru_cache(maxsize=4096)
def _valid_hms(hms: str) -> bool:
    parts = [int(x) for x in hms.split(":")] + [0]
    return parts[0] < 24 and parts[1] < 60 and parts[2] < 60


def _cell_date(value) -> str | None:
    """儲存格 → 'YYYY-MM-DD'（台北）；認不得回 None。"""
    if isinstance(value, str) and _PLAIN_DATE_RE.fullmatch(value):
        # 快速路徑：聊天記錄每列都會走到，大多是原樣寫入格式。
        # 檢查與完整解析相同（不合法的日期或時間一樣回 None），結果必須一致
        if not _valid_ymd(value[:10]):
            return None
        if len(value) > 10 and not _valid_hms(value[11:]):
            return None
        return value[:10]
    dt = parse_sheet_datetime(value)
    return dt.strftime("%Y-%m-%d") if dt else None


def _same_day(cell, date_str: str) -> bool:
    """儲存格是否與 'YYYY-MM-DD'（週期 ID、日期鍵）同一天；認不得時退回字串相等。"""
    if cell == date_str:
        return True
    if isinstance(cell, str) and cell[:10] != date_str and _PLAIN_DATE_RE.fullmatch(cell):
        # 寫入格式且日期前綴不同：一定不是同一天，不必驗證
        return False
    return _cell_date(cell) == date_str


# ─── Retry helper ─────────────────────────────────────────

from shared.retry import retry_http
from shared.sheets_safe import safe_cell

def _retry_http(fn, max_retries=3, backoff=2):
    return retry_http(max_retries=max_retries, backoff=backoff)(fn)()


# ─── Sheets helpers ───────────────────────────────────────

def _sheets_get(token, range_):
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{GOAL_SHEET_ID}/values/{range_}"
    r = _retry_http(
        lambda: requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=10)
    )
    if not r.ok:
        # 讀不到不能回 []，否則呼叫端會當成「沒資料」（訊息不帶網址，避免試算表 ID 外流）
        raise SheetsUnavailable(f"Sheets 讀取失敗 HTTP {r.status_code}（{range_.split('!')[0]}）")
    return r.json().get("values", [])


def _read_failed(what: str, exc: Exception, strict: bool) -> None:
    """讀取失敗一定寫 log；strict=True 時丟 SheetsUnavailable，否則由呼叫端回空值（相容舊行為）。"""
    detail = str(exc) if isinstance(exc, (SheetsUnavailable, GoogleAuthError)) else ""
    logging.warning("%s 讀取失敗：%s %s", what, type(exc).__name__, detail)
    if strict:
        if isinstance(exc, SheetsUnavailable):
            raise exc
        raise SheetsUnavailable(f"{what} 讀取失敗：{type(exc).__name__} {detail}".strip()) from exc


def sheets_preflight() -> None:
    """排程腳本推播前先呼叫：Google 授權或一次簡單讀取失敗就丟 SheetsUnavailable。"""
    if not GOAL_SHEET_ID:
        raise SheetsUnavailable("GOAL_SHEET_ID 未設定")
    try:
        token = _get_token()
        _sheets_get(token, "目標!A1:A1")
    except SheetsUnavailable:
        raise
    except GoogleAuthError as exc:
        raise SheetsUnavailable(str(exc)) from exc
    except Exception as exc:
        # 例外字串可能含網址，只留類別名稱
        raise SheetsUnavailable(f"Sheets 無法連線：{type(exc).__name__}") from exc


def _sheets_append(token, range_, values):
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{GOAL_SHEET_ID}"
           f"/values/{range_}:append?valueInputOption=USER_ENTERED")
    r = _retry_http(
        lambda: requests.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"values": values},
            timeout=10,
        )
    )
    r.raise_for_status()  # 寫入失敗要丟例外，呼叫端才不會回「成功」


def _sheets_update(token, range_, values):
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{GOAL_SHEET_ID}"
           f"/values/{range_}?valueInputOption=USER_ENTERED")
    r = _retry_http(
        lambda: requests.put(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"values": values},
            timeout=10,
        )
    )
    r.raise_for_status()


# ─── Cycle logic ──────────────────────────────────────────

def get_cycle_info(date=None):
    """Returns (cycle_id, day_in_cycle, total_days)"""
    if date is None:
        date = _now()
    elif isinstance(date, datetime) and date.tzinfo is not None:
        # 傳進 UTC 時間時要先換成台北，否則台北 00:00～08:00 會算成前一天
        date = date.astimezone(TW_TZ)
    d, y, m = date.day, date.year, date.month
    last_day = calendar.monthrange(y, m)[1]

    if d <= 10:
        start, end = 1, 10
    elif d <= 20:
        start, end = 11, 20
    else:
        start, end = 21, last_day

    cycle_id = f"{y}-{m:02d}-{start:02d}"
    return cycle_id, d - start + 1, end - start + 1


# ─── Nickname ─────────────────────────────────────────────

def _get_nickname_rows():
    global _nickname_rows_cache
    now = time.time()
    if _nickname_rows_cache and now - _nickname_rows_cache.get("ts", 0) < _NICKNAME_ROWS_TTL:
        return _get_token(), _nickname_rows_cache["rows"]
    token = _get_token()
    rows = _sheets_get(token, "暱稱!A:C")
    _nickname_rows_cache = {"rows": rows, "ts": now}
    return token, rows


def get_nickname(user_id):
    cached = _nickname_cache.get(user_id)
    if cached and time.time() - cached[0] < _NICKNAME_TTL:
        return cached[1]
    if not GOAL_SHEET_ID:
        return None
    try:
        _, rows = _get_nickname_rows()
        for row in rows[1:]:
            if len(row) >= 2 and row[0] == user_id:
                _nickname_cache[user_id] = (time.time(), row[1])
                _trim_cache(_nickname_cache, _NICKNAME_MAX)
                return row[1]
        _nickname_cache[user_id] = (time.time(), None)
        _trim_cache(_nickname_cache, _NICKNAME_MAX)
        return None
    except Exception:
        return None


def get_user_id_by_nickname(nickname: str) -> str | None:
    """Reverse lookup: given nickname, return LINE user_id (if registered)."""
    if not GOAL_SHEET_ID or not nickname:
        return None
    try:
        _, rows = _get_nickname_rows()
        for row in rows[1:]:
            if len(row) >= 2 and row[1] == nickname:
                uid = row[0]
                if _is_valid_line_user_id(uid):
                    return uid.upper()
                logging.warning("get_user_id_by_nickname: invalid user_id %r for nickname %r", uid, nickname)
        return None
    except Exception:
        return None


def set_nickname(user_id, nickname):
    if not GOAL_SHEET_ID:
        return False
    try:
        token, rows = _get_nickname_rows()
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 1 and row[0] == user_id:
                _sheets_update(token, f"暱稱!B{i}", [[safe_cell(nickname)]])
                _nickname_cache[user_id] = (time.time(), nickname)
                _trim_cache(_nickname_cache, _NICKNAME_MAX)
                return True
        _sheets_append(token, "暱稱!A:C", [[user_id, safe_cell(nickname), ""]])
        _nickname_cache[user_id] = (time.time(), nickname)
        _trim_cache(_nickname_cache, _NICKNAME_MAX)
        return True
    except Exception:
        return False


def get_zodiac(user_id) -> str | None:
    if not GOAL_SHEET_ID:
        return None
    try:
        _, rows = _get_nickname_rows()
        for row in rows[1:]:
            if len(row) >= 1 and row[0] == user_id:
                return row[2] if len(row) >= 3 and row[2] else None
        return None
    except Exception:
        return None


def set_zodiac(user_id, zodiac: str) -> bool:
    if not GOAL_SHEET_ID:
        return False
    try:
        token, rows = _get_nickname_rows()
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 1 and row[0] == user_id:
                _sheets_update(token, f"暱稱!C{i}", [[zodiac]])
                return True
        # 沒有暱稱記錄，新增一行
        _sheets_append(token, "暱稱!A:C", [[user_id, "", zodiac]])
        return True
    except Exception:
        return False


def set_zodiac_by_nickname(nickname: str, zodiac: str) -> bool:
    """Set zodiac by nickname (col B match). Used for admin setup."""
    if not GOAL_SHEET_ID:
        return False
    try:
        token, rows = _get_nickname_rows()
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 2 and row[1] == nickname:
                _sheets_update(token, f"暱稱!C{i}", [[zodiac]])
                return True
        return False
    except Exception:
        return False


def get_all_zodiacs() -> list[tuple[str, str, str]]:
    """Returns list of (user_id, nickname, zodiac) for members with zodiac set."""
    if not GOAL_SHEET_ID:
        return []
    try:
        _, rows = _get_nickname_rows()
        result = []
        for row in rows[1:]:
            if len(row) >= 3 and row[2]:
                uid = row[0]
                nick = row[1] if len(row) >= 2 else uid
                result.append((uid, nick, row[2]))
        return result
    except Exception:
        return []


def get_all_nicknames() -> list[tuple[str, str]]:
    """Returns list of (user_id, nickname) for all registered members."""
    if not GOAL_SHEET_ID:
        return []
    try:
        _, rows = _get_nickname_rows()
        result = []
        for row in rows[1:]:
            if len(row) >= 2 and row[1]:
                result.append((row[0], row[1]))
        return result
    except Exception:
        return []


# ─── Goals ────────────────────────────────────────────────

# 網址到空白或全形分隔符（、；）為止
_GOAL_URL_RE = re.compile(r'https?://[^\s、；]+')


def _split_goals(text: str, sep_pattern: str) -> list:
    """用 sep_pattern 把目標字串切開，但網址裡的「/」不算分隔符。
    先把網址換成佔位符，切完再放回去。"""
    urls = []

    def _hide(m):
        urls.append(m.group(0))
        return f"\x00{len(urls) - 1}\x00"

    hidden = _GOAL_URL_RE.sub(_hide, text)
    parts = re.split(sep_pattern, hidden)
    return [re.sub(r'\x00(\d+)\x00', lambda m: urls[int(m.group(1))], p) for p in parts]


def set_goals(member, goals: list, cycle_id: str | None = None) -> bool:
    if not GOAL_SHEET_ID:
        return False
    try:
        token = _get_token()
        if cycle_id is None:
            cycle_id, _, _ = get_cycle_info()
        now_str = _now().strftime("%Y-%m-%d %H:%M")
        goals_str = " / ".join(g.strip() for g in goals if g.strip())

        goals_str = safe_cell(goals_str)
        # 讀取失敗時 _sheets_get 會丟例外，直接中止，不會多 append 一列重複資料
        rows = _sheets_get(token, "目標!A:D")
        matches = [i for i, row in enumerate(rows[1:], 2)
                   if len(row) >= 2 and _same_day(row[0], cycle_id) and row[1] == member]
        if matches:
            # get_goals 取同週期同成員的最後一列，這裡以同一列為準
            last = matches[-1]
            _sheets_update(token, f"目標!C{last}:D{last}", [[goals_str, now_str]])
            _goals_cache.pop(cycle_id, None)
            # 更早的重複列一併同步，試算表上不留舊目標；失敗不影響結果
            for i in matches[:-1]:
                try:
                    _sheets_update(token, f"目標!C{i}:D{i}", [[goals_str, now_str]])
                except Exception as exc:
                    logging.warning("set_goals：重複列 %s 同步失敗：%s", i, type(exc).__name__)
            return True

        _sheets_append(token, "目標!A:D", [[cycle_id, safe_cell(member), goals_str, now_str]])
        _goals_cache.pop(cycle_id, None)
        return True
    except Exception:
        # 原本這裡直接吞掉，失敗完全查不到原因
        logging.exception("set_goals 失敗 member=%s cycle=%s", member, cycle_id)
        return False


def get_goals(cycle_id=None, strict: bool = False) -> dict:
    """Returns {member: [goal1, goal2, ...]}
    讀取失敗時回 {}（不快取）；strict=True 則丟 SheetsUnavailable。"""
    if not GOAL_SHEET_ID:
        return {}
    if cycle_id is None:
        cycle_id, _, _ = get_cycle_info()

    # Check cache
    cached = _goals_cache.get(cycle_id)
    if cached and time.time() - cached[0] < _GOALS_TTL:
        return cached[1]

    try:
        token = _get_token()
        rows = _sheets_get(token, "目標!A:C")
        result = {}
        for row in rows[1:]:
            if len(row) >= 3 and _same_day(row[0], cycle_id):
                goals = [g.strip() for g in _split_goals(row[2], "/") if g.strip()]
                result[row[1]] = goals
        _goals_cache[cycle_id] = (time.time(), result)
        _trim_cache(_goals_cache, _GOALS_MAX)
        return result
    except Exception as exc:
        _read_failed("get_goals", exc, strict)
        return {}


# ─── Check-ins ────────────────────────────────────────────

def add_checkin(member, content) -> tuple:
    """Returns (day_in_cycle, total_days) or (0, 0) on error.
    Returns (-1, -1) specifically when Google auth token has expired."""
    if not GOAL_SHEET_ID:
        return 0, 0
    try:
        token = _get_token()
        now = _now()
        cycle_id, day, total = get_cycle_info(now)
        date_str = now.strftime("%Y-%m-%d %H:%M")
        _sheets_append(token, "打卡!A:E", [[date_str, cycle_id, day, safe_cell(member), safe_cell(content)]])
        return day, total
    except GoogleAuthError:
        return -1, -1
    except Exception:
        return 0, 0


def get_checkin_stats(cycle_id=None, strict: bool = False) -> dict:
    """Returns {member: [day1, day2, ...]}（strict=True：讀取失敗丟 SheetsUnavailable）"""
    if not GOAL_SHEET_ID:
        return {}
    try:
        token = _get_token()
        if cycle_id is None:
            cycle_id, _, _ = get_cycle_info()
        rows = _sheets_get(token, "打卡!A:E")
        result = {}
        for row in rows[1:]:
            if len(row) >= 5 and _same_day(row[1], cycle_id):
                member, day = row[3], int(row[2])
                if member not in result:
                    result[member] = []
                if day not in result[member]:
                    result[member].append(day)
        return result
    except Exception as exc:
        _read_failed("get_checkin_stats", exc, strict)
        return {}


def get_checkin_log(cycle_id=None, strict: bool = False) -> dict:
    """Returns {member: {day: [content, ...]}} for content-based goal matching.
    （strict=True：讀取失敗丟 SheetsUnavailable）"""
    if not GOAL_SHEET_ID:
        return {}
    try:
        token = _get_token()
        if cycle_id is None:
            cycle_id, _, _ = get_cycle_info()
        rows = _sheets_get(token, "打卡!A:E")
        result = {}
        for row in rows[1:]:
            if len(row) >= 5 and _same_day(row[1], cycle_id):
                member, day, content = row[3], int(row[2]), row[4]
                result.setdefault(member, {}).setdefault(day, []).append(content)
        return result
    except Exception as exc:
        _read_failed("get_checkin_log", exc, strict)
        return {}


def get_today_checkins(cycle_id=None, strict: bool = False) -> dict:
    """Returns {member: content} for today's check-ins only.
    （strict=True：讀取失敗丟 SheetsUnavailable）"""
    if not GOAL_SHEET_ID:
        return {}
    try:
        token = _get_token()
        if cycle_id is None:
            cycle_id, day, _ = get_cycle_info()
        else:
            _, day, _ = get_cycle_info()
        rows = _sheets_get(token, "打卡!A:E")
        result = {}
        for row in rows[1:]:
            if len(row) >= 5 and _same_day(row[1], cycle_id) and int(row[2]) == day:
                result[row[3]] = row[4]
        return result
    except Exception as exc:
        _read_failed("get_today_checkins", exc, strict)
        return {}


# ─── Streak ───────────────────────────────────────────────

def get_streak(member, cycle_id=None) -> int:
    """Returns consecutive days checked in ending at today."""
    if cycle_id is None:
        cycle_id, day, _ = get_cycle_info()
    else:
        _, day, _ = get_cycle_info()
    stats = get_checkin_stats(cycle_id)
    checked = set(stats.get(member, []))
    streak = 0
    for d in range(day, 0, -1):
        if d in checked:
            streak += 1
        else:
            break
    return streak


# ─── Cycle helpers ───────────────────────────────────────

def get_next_cycle_id() -> str:
    now = _now()
    d, y, m = now.day, now.year, now.month
    if d <= 10:
        return f"{y}-{m:02d}-11"
    elif d <= 20:
        return f"{y}-{m:02d}-21"
    else:
        next_m = m + 1 if m < 12 else 1
        next_y = y if m < 12 else y + 1
        return f"{next_y}-{next_m:02d}-01"


def get_cycle_total(cycle_id) -> int:
    """Returns total days in a cycle given its ID like '2026-05-01'."""
    y, m, start = (int(x) for x in cycle_id.split('-'))
    if start <= 20:
        return 10
    return calendar.monthrange(y, m)[1] - 20


def get_last_cycle_id() -> str:
    """Returns the cycle_id of the cycle immediately before the current one."""
    now = _now()
    d, y, m = now.day, now.year, now.month
    if d <= 10:
        prev_m = m - 1 if m > 1 else 12
        prev_y = y if m > 1 else y - 1
        return f"{prev_y}-{prev_m:02d}-21"
    elif d <= 20:
        return f"{y}-{m:02d}-01"
    else:
        return f"{y}-{m:02d}-11"


# ─── Summary ──────────────────────────────────────────────

def _goal_keyword(goal: str) -> str:
    import re as _re
    key = _re.sub(r'^每天\s*', '', goal).strip()
    key = _re.sub(r'一件東西$|一次$|一下$|一個$', '', key).strip()
    return key or goal


def _checkin_matches_goal(content: str, goal: str) -> bool:
    """打卡內容是否對應這個目標：目標關鍵字出現在打卡裡，或打卡內容本身是目標的一部分。"""
    c = (content or "").strip().lower()
    if not c:
        return False
    return _goal_keyword(goal).lower() in c or c in goal.lower()


def _goal_checked_days(member_log: dict, goal: str, all_goals=None) -> set:
    """回傳算進這個目標的打卡日。
    對不上任何一個目標的打卡（例如「今天有做到」）算進該成員的全部目標，
    不然天天打卡的人會被算成 0 天。all_goals 沒給時，只知道這一個目標。"""
    goals = list(all_goals) if all_goals else [goal]
    days = set()
    for day, contents in member_log.items():
        for c in contents:
            if _checkin_matches_goal(c, goal) or not any(_checkin_matches_goal(c, g) for g in goals):
                days.add(day)
                break
    return days


def _goal_days_from_log(member_log: dict, goal: str, all_goals=None) -> int:
    return len(_goal_checked_days(member_log, goal, all_goals))


def build_summary_text(cycle_id=None) -> str:
    if cycle_id is None:
        cycle_id, day, total = get_cycle_info()
    else:
        day, total = 0, get_cycle_total(cycle_id)

    # 讀不到就丟 SheetsUnavailable，不要產生一份沒有任何成員的空總結
    goals = get_goals(cycle_id, strict=True)
    log = get_checkin_log(cycle_id, strict=True)
    stats = get_checkin_stats(cycle_id, strict=True)
    completed = get_completed_goals(cycle_id)
    all_members = sorted(set(list(goals.keys()) + list(stats.keys())))

    lines = [f"📊 十日目標週期總結（{cycle_id}）\n"]
    for member in all_members:
        member_goals = goals.get(member, [])
        member_log = log.get(member, {})
        lines.append(f"👤 {member}")
        if member_goals:
            for g in member_goals:
                kw = _goal_keyword(g)
                if is_goal_completed(member, g, completed):
                    lines.append(f"  ✅ {kw}｜已完成")
                else:
                    cnt = _goal_days_from_log(member_log, g, member_goals)
                    bar = "🟩" * cnt + "⬜" * max(0, total - cnt)
                    emoji = "🏆" if cnt >= total * 0.8 else ("✅" if cnt >= total * 0.5 else "⚠️")
                    lines.append(f"  {emoji} {kw}｜{bar} {cnt}/{total}")
        else:
            checked = len(stats.get(member, []))
            bar = "".join("🟩" if d in set(stats.get(member, [])) else "⬜" for d in range(1, total + 1))
            lines.append(f"  打卡｜{bar} {checked}/{total}")
        lines.append("")

    lines.append("大家這十天辛苦了！下個週期繼續加油 💪")
    return "\n".join(lines).strip()


# ─── Group memory ────────────────────────────────────────

def _is_bot_row(row) -> bool:
    """聊天記錄 D 欄＝bot 的是小棉襖自己的回覆；每日總結、週回顧只看人說的話。舊列沒有 D＝人。"""
    return len(row) > 3 and str(row[3]).strip().lower() == "bot"


def log_chat_message(member, message) -> None:
    """Log a group message to 聊天記錄 tab (call in background thread)."""
    if not GOAL_SHEET_ID:
        return
    try:
        token = _get_token()
        now_str = _now().strftime("%Y-%m-%d %H:%M")
        _sheets_append(token, "聊天記錄!A:C", [[now_str, safe_cell(member), safe_cell(message)]])
    except Exception as _exc:
        import logging; logging.getLogger(__name__).warning("Silent error: %s", _exc)


def get_today_chat_logs(strict: bool = False) -> list:
    """Returns today's chat logs as [(member, message), ...]

    strict=True：讀不到時丟 SheetsUnavailable，不把「讀取失敗」當成「今天沒對話」。
    """
    if not GOAL_SHEET_ID:
        if strict:
            raise SheetsUnavailable("GOAL_SHEET_ID not set")
        return []
    try:
        token = _get_token()
        rows = _sheets_get(token, "聊天記錄!A:D")
        today = _now().strftime("%Y-%m-%d")
        result = []
        for row in rows[1:]:
            if len(row) >= 3 and not _is_bot_row(row) and _same_day(row[0], today):
                result.append((row[1], row[2]))
        return result[-200:]  # cap at 200 messages
    except Exception as exc:
        _read_failed("get_today_chat_logs", exc, strict)
        return []


def add_memory(date_str, content) -> bool:
    """Store a daily summary in 記憶 tab."""
    if not GOAL_SHEET_ID:
        return False
    try:
        token = _get_token()
        rows = _sheets_get(token, "記憶!A:B")
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 1 and _same_day(row[0], date_str):
                _sheets_update(token, f"記憶!B{i}", [[safe_cell(content)]])
                return True
        _sheets_append(token, "記憶!A:B", [[date_str, safe_cell(content)]])
        return True
    except Exception:
        return False


def get_memories(days=5) -> list:
    """Returns last N days of group summaries as [(date, content), ...]"""
    if not GOAL_SHEET_ID:
        return []
    try:
        token = _get_token()
        rows = _sheets_get(token, "記憶!A:B")
        return _recent_dated([(r[0], r[1]) for r in rows[1:] if len(r) >= 2], days)
    except Exception:
        return []


def _recent_dated(pairs, days, now=None) -> list:
    """[(日期儲存格, 內容)] → 只留最近 days 個台北日（含今天）的，日期統一成 YYYY-MM-DD，依日期排序。
    原本是「最後 N 列」：每日總結停掉之後，最後 14 列可能是幾個月前的，
    LLM 會把舊近況當成現在講（12/14 診斷）。日期認不得的列直接不給。"""
    now = now or _now()
    cutoff = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    today = now.strftime("%Y-%m-%d")
    out = []
    for cell, content in pairs:
        d = _cell_date(cell)
        if d and cutoff <= d <= today and str(content).strip():
            out.append((d, content))
    out.sort(key=lambda x: x[0])
    return out


# ─── Personal memory ──────────────────────────────────────

def add_personal_memory(member, content) -> bool:
    """Store a personal note in 個人記憶 tab (date | member | content)."""
    if not GOAL_SHEET_ID:
        return False
    try:
        token = _get_token()
        date_str = _now().strftime("%Y-%m-%d")
        rows = _sheets_get(token, "個人記憶!A:C")
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 2 and _same_day(row[0], date_str) and row[1] == member:
                _sheets_update(token, f"個人記憶!C{i}", [[safe_cell(content)]])
                return True
        _sheets_append(token, "個人記憶!A:C", [[date_str, safe_cell(member), safe_cell(content)]])
        return True
    except Exception:
        return False


def get_personal_memories(member, days=14) -> list:
    """Returns last N days of personal notes for a member as [(date, content), ...]"""
    if not GOAL_SHEET_ID:
        return []
    try:
        token = _get_token()
        rows = _sheets_get(token, "個人記憶!A:C")
        data = [(r[0], r[2]) for r in rows[1:]
                if len(r) >= 3 and r[1] == member]
        return _recent_dated(data, days)
    except Exception:
        return []


# ─── Todo / Reminder ─────────────────────────────────────

def add_todo(member: str, date_str: str, content: str, created_by: str) -> bool:
    if not GOAL_SHEET_ID:
        return False
    try:
        token = _get_token()
        now_str = _now().strftime("%Y-%m-%d %H:%M")
        _sheets_append(token, "待辦!A:F", [[now_str, date_str, safe_cell(member), safe_cell(content), "待辦", safe_cell(created_by)]])
        return True
    except Exception:
        return False


def get_todos(member: str | None = None, status: str | None = "待辦") -> list[dict]:
    if not GOAL_SHEET_ID:
        return []
    try:
        token = _get_token()
        rows = _sheets_get(token, "待辦!A:F")
        result = []
        for i, row in enumerate(rows[1:], 2):
            if len(row) < 5:
                continue
            todo = {
                "row": i,
                # 到期日讀回來可能是顯示格式，轉回寫入時的 YYYY-MM-DD
                "date": (_cell_date(row[1]) or row[1]) if len(row) > 1 else "",
                "member": row[2] if len(row) > 2 else "",
                "content": row[3] if len(row) > 3 else "",
                "status": row[4] if len(row) > 4 else "待辦",
                "created_by": row[5] if len(row) > 5 else "",
            }
            if member and todo["member"] != member:
                continue
            if status and todo["status"] != status:
                continue
            result.append(todo)
        return result
    except Exception:
        return []


def complete_todo_by_content(member: str, content: str) -> dict | None:
    """Mark matching pending todo as done. Returns todo dict or None."""
    if not GOAL_SHEET_ID:
        return None
    try:
        token = _get_token()
        todos = get_todos(member=member, status="待辦")
        matched = next(
            (t for t in todos if content in t["content"] or t["content"] in content),
            None,
        )
        if not matched:
            return None
        _sheets_update(token, f"待辦!E{matched['row']}", [["已完成"]])
        return matched
    except Exception:
        return None


def get_todos_by_date(date_str: str) -> list[dict]:
    """Get all pending todos due on a specific date."""
    return [t for t in get_todos(status="待辦") if t["date"] == date_str]


def get_overdue_todos() -> list[dict]:
    """Get todos past their due date that are still pending."""
    today = _now().strftime("%Y-%m-%d")
    # 到期日空白或不是 YYYY-MM-DD 的不算逾期（字串比較會把 "" 當成最小而天天催）
    return [
        t for t in get_todos(status="待辦")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t["date"] or "") and t["date"] < today
    ]


# ─── Next cycle info ──────────────────────────────────────

def get_next_cycle_start() -> str:
    """Returns next cycle start date string like '6/11' or '7/1'."""
    import calendar as cal
    now = _now()
    d, y, m = now.day, now.year, now.month
    last_day = cal.monthrange(y, m)[1]

    if d <= 10:
        return f"{m}/11"
    elif d <= 20:
        return f"{m}/21"
    else:
        next_m = m + 1 if m < 12 else 1
        next_y = y if m < 12 else y + 1
        return f"{next_m}/1"


# ─── Last activity (silence detection) ───────────────────

def _normalize_setting(value):
    """日期型設定（*_last_run、last_activity…）讀回來可能是顯示格式，轉回寫入時的格式；
    其他值原樣回傳。不接受序號，免得把數字設定當成日期。"""
    if not isinstance(value, str):
        return value
    dt = parse_sheet_datetime(value, allow_serial=False)
    if dt is None:
        return value
    if ":" in value:
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    return dt.strftime("%Y-%m-%d")


def get_setting(key: str, default=None, strict: bool = False):
    """Read a key from the 設定 tab.
    strict=True：讀取失敗丟 SheetsUnavailable（每日一次的標記要分得出「沒跑過」和「讀不到」）。"""
    if not GOAL_SHEET_ID:
        if strict:
            raise SheetsUnavailable("GOAL_SHEET_ID 未設定")
        return default
    try:
        token = _get_token()
        rows = _sheets_get(token, "設定!A:B")
        for row in rows:
            if len(row) >= 2 and row[0] == key:
                return _normalize_setting(row[1])
    except Exception as exc:
        _read_failed("get_setting", exc, strict)
    return default


def set_setting(key: str, value: str) -> bool:
    """Write a key-value pair to the 設定 tab."""
    if not GOAL_SHEET_ID:
        return False
    try:
        token = _get_token()
        rows = _sheets_get(token, "設定!A:B")
        for i, row in enumerate(rows, 1):
            if len(row) >= 1 and row[0] == key:
                _sheets_update(token, f"設定!B{i}", [[value]])
                return True
        _sheets_append(token, "設定!A:B", [[key, value]])
        return True
    except Exception as _exc:
        import logging; logging.getLogger(__name__).warning("set_setting error: %s", _exc)
    return False


def update_last_activity():
    """Store current timestamp as last group activity."""
    set_setting("last_activity", _now().strftime("%Y-%m-%d %H:%M:%S"))


def get_last_activity():
    """Returns last activity datetime or None."""
    if not GOAL_SHEET_ID:
        return None
    try:
        token = _get_token()
        rows = _sheets_get(token, "設定!A:B")
        for row in rows:
            if len(row) >= 2 and row[0] == "last_activity":
                return parse_sheet_datetime(row[1])
        return None
    except Exception:
        return None


# ─── Quiz scores ──────────────────────────────────────────

def _week_start_at(now) -> str:
    """Monday (Taipei) of the week containing `now`, as YYYY-MM-DD."""
    now = now.astimezone(TW_TZ) if now.tzinfo else now
    monday = now - timedelta(days=now.weekday())
    return monday.strftime("%Y-%m-%d")


def _week_start() -> str:
    """Returns Monday's date string of the current week."""
    return _week_start_at(_now())


def add_quiz_score(nickname: str) -> int:
    """Record a correct quiz answer. Returns new weekly total for this user."""
    if not GOAL_SHEET_ID:
        return 0
    try:
        token = _get_token()
        week = _week_start()
        rows = _sheets_get(token, "積分!A:C")
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 2 and _same_day(row[0], week) and row[1] == nickname:
                new_score = int(row[2]) + 1 if len(row) >= 3 else 1
                _sheets_update(token, f"積分!C{i}", [[new_score]])
                return new_score
        _sheets_append(token, "積分!A:C", [[week, safe_cell(nickname), 1]])
        return 1
    except Exception:
        return 0


def get_quiz_scores(week: str = None) -> dict:
    """Returns {nickname: score} for the given week (defaults to current week)."""
    if not GOAL_SHEET_ID:
        return {}
    try:
        token = _get_token()
        week = week or _week_start()
        rows = _sheets_get(token, "積分!A:C")
        return {
            row[1]: int(row[2])
            for row in rows[1:]
            if len(row) >= 3 and _same_day(row[0], week)
        }
    except Exception:
        return {}


# ─── Weekly chat summary ──────────────────────────────────

def get_week_chat_logs() -> list:
    """Returns last 7 days of chat logs as [(member, message), ...]"""
    if not GOAL_SHEET_ID:
        return []
    try:
        token = _get_token()
        rows = _sheets_get(token, "聊天記錄!A:D")
        # 最近 7 個台北日（含今天）；週日跑週回顧時正好是週一到週日，與積分週一致。
        # 原本用 now-7 天且比字串，會多算到第 8 天，顯示格式不同時（2026/12/6）還會把舊資料全收進來
        now = _now()
        today = now.strftime("%Y-%m-%d")
        cutoff = (now - timedelta(days=6)).strftime("%Y-%m-%d")
        result = []
        for row in rows[1:]:
            if len(row) < 3 or _is_bot_row(row):
                continue
            day = _cell_date(row[0])
            if day is not None and cutoff <= day <= today:
                result.append((row[1], row[2]))
        return result[-300:]
    except Exception:
        return []


# ─── Birthdays ────────────────────────────────────────────

def set_birthday(user_id: str, birthday: str) -> bool:
    """Store birthday (MM-DD) in col D of 暱稱 tab."""
    if not GOAL_SHEET_ID:
        return False
    try:
        token, rows = _get_nickname_rows()
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 1 and row[0] == user_id:
                _sheets_update(token, f"暱稱!D{i}", [[birthday]])
                return True
        _sheets_append(token, "暱稱!A:D", [[user_id, "", "", birthday]])
        return True
    except Exception:
        return False


def set_birthday_by_nickname(nickname: str, birthday: str) -> bool:
    """Set birthday by nickname."""
    if not GOAL_SHEET_ID:
        return False
    try:
        token, rows = _get_nickname_rows()
        for i, row in enumerate(rows[1:], 2):
            if len(row) >= 2 and row[1] == nickname:
                _sheets_update(token, f"暱稱!D{i}", [[birthday]])
                return True
        return False
    except Exception:
        return False


def _birthday_mmdd(cell) -> str:
    """生日欄寫入 'MM-DD'，USER_ENTERED 可能把它變成今年的日期（2026/12/6、12/6）；統一成 'MM-DD'。"""
    s = str(cell).strip()
    dt = parse_sheet_datetime(s, allow_serial=False)
    if dt:
        return dt.strftime("%m-%d")
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})$", s)
    return f"{int(m[1]):02d}-{int(m[2]):02d}" if m else s


def get_today_birthdays() -> list[str]:
    """Returns list of nicknames whose birthday is today (MM-DD)."""
    if not GOAL_SHEET_ID:
        return []
    try:
        token, rows = _get_nickname_rows()
        now = _now()
        today = now.strftime("%m-%d")
        # 非閏年沒有 2/29：改在 2/28 慶祝（3/1 不重複觸發）
        days = {today}
        if today == "02-28" and not calendar.isleap(now.year):
            days.add("02-29")
        return [
            row[1]
            for row in rows[1:]
            if len(row) >= 4 and _birthday_mmdd(row[3]) in days and row[1]
        ]
    except Exception:
        return []


# ─── Goal completion (one-time goals) ─────────────────────

def complete_goal(member: str, goal: str, cycle_id: str | None = None) -> bool:
    """Mark a specific goal as completed for the cycle."""
    if not GOAL_SHEET_ID:
        return False
    if cycle_id is None:
        cycle_id, _, _ = get_cycle_info()
    try:
        token = _get_token()
        now_str = _now().strftime("%Y-%m-%d %H:%M")
        _sheets_append(token, "完成!A:D", [[cycle_id, safe_cell(member), safe_cell(goal), now_str]])
        return True
    except Exception:
        return False


def get_completed_goals(cycle_id: str | None = None) -> dict[str, set[str]]:
    """Returns {member: {goal1, goal2, ...}} for completed goals."""
    if not GOAL_SHEET_ID:
        return {}
    if cycle_id is None:
        cycle_id, _, _ = get_cycle_info()
    try:
        token = _get_token()
        rows = _sheets_get(token, "完成!A:D")
        result: dict[str, set[str]] = {}
        for row in rows[1:]:
            if len(row) >= 3 and _same_day(row[0], cycle_id):
                member, goal = row[1], row[2]
                result.setdefault(member, set()).add(goal)
        return result
    except Exception:
        return {}


def is_goal_completed(member: str, goal: str, completed: dict[str, set[str]] | None = None) -> bool:
    """Check if a goal (or its keyword variant) is marked completed."""
    if completed is None:
        completed = get_completed_goals()
    member_completed = completed.get(member, set())
    # Exact match
    if goal in member_completed:
        return True
    # Keyword fuzzy match
    kw = _goal_keyword(goal).lower()
    for c in member_completed:
        if kw in c.lower() or c.lower() in kw:
            return True
    return False

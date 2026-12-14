"""
持久化對話記憶（摘要 + 最近原文）。

為什麼要有這個檔：
  舊版「最近對話」存在 state.py 的本機 SQLite（./data/bot_state.db）。
  Render 免費方案的磁碟是暫時的，每次部署、重啟、休眠喚醒都會清空，所以記憶會不見。

做法：
  - 原文：寫進 Google Sheet「聊天記錄」分頁（本來就有、持久；格式與 goal_tracker.log_chat_message 相同）。
  - 摘要：Google Sheet「對話摘要」分頁，一列：scope | summary | watermark | updated_at
      watermark = 已被濃縮進 summary 的「聊天記錄」最後一列（列號，含表頭，所以最小是 1）。
  - 注入 context = 摘要 + watermark 之後的原文（最近 N 則）。
  - compact：watermark 之後的原文超過 THRESHOLD 則時，把「除了最近 KEEP 則」的部分
    連同舊摘要交給 LLM 濃縮成新摘要，成功才前進 watermark。
    LLM 或寫入失敗 -> watermark 不動，原文都還在，不會掉資料。

不需要新的金鑰，沿用 GOAL_SHEET_ID / GOOGLE_* 。
可選環境變數：MEMORY_COMPACT_THRESHOLD（預設 30）、MEMORY_KEEP_RECENT（預設 10）。
"""

import logging
import os
import threading
import time

import requests

logger = logging.getLogger(__name__)

SUMMARY_TAB = "對話摘要"
LOG_TAB = "聊天記錄"
# 聊天記錄 D 欄（12/14 她同意新增）：user＝群組成員、bot＝小棉襖自己的回覆。
# 舊列沒有 D 值，一律當 user；舊列不改、不刪。
ROLE_HEADER = "角色"
ROLE_USER = "user"
ROLE_BOT = "bot"
BOT_MEMBER = "小棉襖"
SCOPE = "main"  # 目前 bot 只服務一個群組；之後要多群組就改成 group_id

THRESHOLD = int(os.environ.get("MEMORY_COMPACT_THRESHOLD", "30") or 30)
KEEP_RECENT = int(os.environ.get("MEMORY_KEEP_RECENT", "10") or 10)
CHECK_EVERY = 5            # 每 N 則訊息檢查一次要不要 compact
MAX_TAIL_READ = 400        # 一次最多讀幾列原文
MAX_BATCH_ROWS = 150       # 一次最多濃縮幾列
MAX_BATCHES_PER_CALL = 3   # 積壓超過 MAX_TAIL_READ 時，同一次 compact 最多連跑幾批
MAX_BATCH_CHARS = 5500     # 送 LLM 的原文上限（utils.sanitize_input 會在 8000 字截斷）
MSG_CLIP = 200             # 單則訊息上限字數
MAX_SUMMARY_CHARS = 1500
CONTEXT_TAIL_LINES = 40    # 注入 context 的原文上限
BOOTSTRAP_ROWS = 200       # 第一次啟用時，只濃縮最近這麼多列，更舊的留在 Sheet 不動
STATE_TTL = 300
FAIL_ALERT_AFTER = 3
# 原文寫入遇到 429/5xx 的重試間隔（秒）。Sheets 額度以分鐘計，1、2 秒的重試等不到額度恢復；
# 這段跑在背景 thread，等久一點不影響回覆。
APPEND_RETRY_WAITS = (5, 15, 30)
RETRYABLE_STATUS = (429, 500, 502, 503, 504)

_cache = {"state": None, "ts": 0.0}
_cache_lock = threading.Lock()
_compact_lock = threading.Lock()
_counter = {"n": 0, "fails": 0}


class SheetsError(RuntimeError):
    """Sheets API 失敗，訊息帶原始回應。"""
    status = None  # HTTP 狀態碼（不是 HTTP 層的錯誤就是 None）


# ─── Sheets low-level（會檢查 HTTP 狀態，不像 goal_tracker 的 helper 會吞錯） ──

def _sheet_id() -> str:
    from goal_tracker import GOAL_SHEET_ID
    return GOAL_SHEET_ID


def _request(method: str, url: str, **kw):
    from goal_tracker import _get_token
    token = _get_token()
    headers = {"Authorization": f"Bearer {token}"}
    if "json" in kw:
        headers["Content-Type"] = "application/json"
    resp = requests.request(method, url, headers=headers, timeout=10, **kw)
    if not resp.ok:
        exc = SheetsError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        exc.status = resp.status_code
        raise exc
    return resp.json()


def _values_get(range_: str) -> list:
    sid = _sheet_id()
    if not sid:
        raise SheetsError("GOAL_SHEET_ID not set")
    data = _request("GET", f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{range_}")
    return data.get("values", [])


def _values_update(range_: str, values: list) -> None:
    sid = _sheet_id()
    _request(
        "PUT",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{range_}?valueInputOption=RAW",
        json={"values": values},
    )


def _ensure_tab() -> None:
    """建立「對話摘要」分頁（已存在就略過）。只動這個新分頁。"""
    sid = _sheet_id()
    try:
        _request(
            "POST",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
            json={"requests": [{"addSheet": {"properties": {"title": SUMMARY_TAB}}}]},
        )
    except SheetsError as exc:
        if "already exists" not in str(exc):
            raise
    _values_update(f"{SUMMARY_TAB}!A1:D1", [["scope", "summary", "watermark", "updated_at"]])


# ─── State ────────────────────────────────────────────────

def _now_str() -> str:
    from goal_tracker import _now
    return _now().strftime("%Y-%m-%d %H:%M")


def _read_state():
    """回傳 {'summary','watermark','updated_at'}，沒有就回 None。出錯會 raise。"""
    try:
        rows = _values_get(f"{SUMMARY_TAB}!A2:D2")
    except SheetsError as exc:
        if "Unable to parse range" in str(exc) or "HTTP 400" in str(exc):
            _ensure_tab()  # 分頁還不存在
            rows = []
        else:
            raise
    if not rows or not rows[0] or rows[0][0] != SCOPE:
        return None
    r = rows[0] + [""] * 4
    try:
        wm = max(1, int(r[2]))
    except (TypeError, ValueError):
        raise SheetsError(f"bad watermark in {SUMMARY_TAB}: {r[2]!r}")
    return {"summary": r[1], "watermark": wm, "updated_at": r[3]}


def _write_state(summary: str, watermark: int) -> dict:
    _values_update(
        f"{SUMMARY_TAB}!A2:D2",
        [[SCOPE, summary, watermark, _now_str()]],
    )
    state = {"summary": summary, "watermark": watermark, "updated_at": _now_str()}
    with _cache_lock:
        _cache["state"], _cache["ts"] = state, time.time()
    return state


def _init_state() -> dict:
    """第一次啟用：watermark 放在『最近 BOOTSTRAP_ROWS 列』之前，避免一次吞整份歷史。"""
    col = _values_get(f"{LOG_TAB}!A:A")
    total = len(col)  # 含表頭
    wm = max(1, total - BOOTSTRAP_ROWS)
    logger.info("memory_store: init state, log rows=%s watermark=%s", total, wm)
    return _write_state("", wm)


def get_state(refresh: bool = False) -> dict:
    with _cache_lock:
        st, ts = _cache["state"], _cache["ts"]
    if st is not None and not refresh and time.time() - ts < STATE_TTL:
        return st
    st = _read_state()
    if st is None:
        st = _init_state()
    with _cache_lock:
        _cache["state"], _cache["ts"] = st, time.time()
    return st


def reset_cache() -> None:
    with _cache_lock:
        _cache["state"], _cache["ts"] = None, 0.0


def _fetch_rows(watermark: int, limit: int = MAX_TAIL_READ):
    """
    watermark 之後的原文，連同 Sheet 列號。
    回傳 ([(row_no, member, message, time_cell, role), ...], 實際讀到幾列)。
    role 讀 D 欄，空白（舊列）一律是 user。
    time_cell 是 A 欄原值（寫入時是台北「YYYY-MM-DD HH:MM」，讀回來可能是顯示格式）。
    訊息欄是空的列不會出現在清單裡，但仍佔一個列號（watermark 是列號，不能用筆數去推）。
    """
    start = watermark + 1
    rows = _values_get(f"{LOG_TAB}!A{start}:D{start + limit - 1}")
    out = []
    for i, r in enumerate(rows):
        if len(r) >= 3:
            out.append((start + i, r[1], r[2], r[0], _role_of(r)))
    return out, len(rows)


def fetch_tail(watermark: int, limit: int = MAX_TAIL_READ) -> list:
    """watermark 之後的原文，回傳 [(member, message), ...]"""
    return [(n, m) for _, n, m, _t, _r in _fetch_rows(watermark, limit)[0]]


def _fetch_recent(watermark: int, want: int = CONTEXT_TAIL_LINES) -> list:
    """watermark 之後「最新」的 want 則原文，回傳 [(member, message, time_cell, role), ...]"""
    rows, n_read = _fetch_rows(watermark)
    if n_read >= MAX_TAIL_READ:
        # 一次讀滿＝後面可能還有；這批的最後幾列不是最新的，改從整張表的尾端讀
        total = len(_values_get(f"{LOG_TAB}!A:A"))  # 含表頭
        start = max(watermark + 1, total - want + 1)
        rows, _ = _fetch_rows(start - 1)
    return [(n, m, t, r) for _, n, m, t, r in rows[-want:]]


# ─── Read path：給 handle_mention 用 ──────────────────────

def _stamp(cell) -> str:
    """A 欄時間 → 「12/13 18:19 」；認不得回空字串（不能因為格式怪就整段壞掉）。"""
    if not cell:
        return ""
    try:
        from goal_tracker import parse_sheet_datetime
        dt = parse_sheet_datetime(cell)
    except Exception:
        dt = None
    return f"[{dt.month}/{dt.day} {dt:%H:%M}] " if dt else ""


def _role_of(row) -> str:
    """D 欄 → user/bot。舊列沒有 D、或填了認不得的值，都當 user。"""
    v = str(row[3]).strip().lower() if len(row) > 3 and row[3] is not None else ""
    return ROLE_BOT if v == ROLE_BOT else ROLE_USER


def _fmt(lines) -> str:
    """(member, message[, time_cell[, role]])。有時間就帶上，
    LLM 才分得出「剛剛」和「三天前」的對話（12/14 診斷：原本時間欄整個被丟掉）。
    role=bot 的列標成「小棉襖（你）」，讓模型知道那是自己說過的話。"""
    out = []
    for item in lines:
        n, m = item[0], item[1]
        t = _stamp(item[2]) if len(item) > 2 else ""
        if len(item) > 3 and item[3] == ROLE_BOT:
            n = f"{BOT_MEMBER}（你）"
        out.append(f"{t}{n}：{str(m)[:MSG_CLIP]}")
    return "\n".join(out)


def build_context() -> str:
    """摘要 + 最近原文。Sheets 失敗時退回本機 SQLite 的最近 8 則（舊行為）。"""
    try:
        st = get_state()
        tail = _fetch_recent(st["watermark"])
        parts = []
        if st["summary"]:
            parts.append("【較早的對話摘要】\n" + st["summary"])
        if tail:
            parts.append("【最近聊天記錄】\n"  # 這個表頭 api_helpers._TAIL_HEADER 要對得上
                          + _fmt(tail))
        return "\n\n".join(parts)
    except Exception as exc:
        logger.warning("memory_store.build_context fallback to local: %s", exc)
        try:
            from state import chat_get
            recent = chat_get(8)
            return ("【最近聊天記錄】\n" + _fmt(recent)) if recent else ""
        except Exception:
            return ""


# ─── Compact ──────────────────────────────────────────────

def _default_llm(prompt: str):
    from utils import call_ai
    # 摘要上限 600 字；推理模型思考 token 也算在內，給足額度。被截斷（length）會回 None，
    # compact 視為失敗、不前進 watermark，不會寫入半截摘要。
    return call_ai(prompt, max_tokens=2000)


def _build_prompt(old_summary: str, lines: list) -> str:
    return (
        "你是朋友群聊天機器人「小棉襖」的記憶整理員。\n"
        "請把【舊摘要】和【新對話】合併成一份新的記憶摘要，繁體中文，條列式，"
        "600 字以內。保留：誰做了什麼、計畫與決定、每個人的近況／喜好／困擾、"
        "重要的人名與日期、群組內的梗。刪掉：寒暄、重複、指令操作。"
        "每則對話前面的方括號是台北時間；對話裡的「今天、明天、下週六」一律換成實際日期"
        "（例如「12/20 聚餐」），已經過去的計畫要寫成過去式，不要讓摘要裡留著沒有日期的「明天」。"
        "只輸出摘要本身，不要加前言。\n\n"
        f"【舊摘要】\n{old_summary or '（無）'}\n\n"
        f"【新對話】\n{_fmt(lines)}"
    )


def _pick_batch(old_summary: str, rows: list) -> list:
    """從 rows 前面取一批，讓整個 prompt 不超過字數上限（至少 1 列）。"""
    budget = MAX_BATCH_CHARS - len(old_summary) - 400
    picked, used = [], 0
    for item in rows[:MAX_BATCH_ROWS]:
        n, m = item[0], item[1]
        cost = len(n) + min(len(str(m)), MSG_CLIP) + 2 + (15 if len(item) > 2 else 0)
        if picked and used + cost > budget:
            break
        picked.append(item)
        used += cost
    return picked


def compact_if_needed(llm=None) -> str:
    """
    回傳狀態字串：skipped / compacted / llm_failed / busy / error。
    任何失敗都不會動 watermark，也不會刪原文。
    """
    llm = llm or _default_llm
    if not _compact_lock.acquire(blocking=False):
        return "busy"
    done = 0  # 這次呼叫已成功濃縮幾批
    try:
        st = get_state(refresh=True)
        while True:
            rows, n_read = _fetch_rows(st["watermark"])
            if len(rows) <= THRESHOLD:
                break
            candidates = rows[: len(rows) - KEEP_RECENT]
            batch = _pick_batch(st["summary"], [(n, m, t, r) for _, n, m, t, r in candidates])
            if not batch:
                break
            # 新 watermark = 這批最後一則所在的列號（中間有空列時，筆數會比列數少）
            new_wm = candidates[len(batch) - 1][0]
            new_summary = None
            try:
                new_summary = llm(_build_prompt(st["summary"], batch))
            except Exception as exc:
                logger.warning("memory_store: llm raised %s: %s", type(exc).__name__, exc)
            new_summary = (new_summary or "").strip()
            if len(new_summary) < 10:
                status = _on_fail("llm returned empty/too short: %r" % new_summary[:80])
                return "compacted" if done else status
            if len(new_summary) > MAX_SUMMARY_CHARS:
                logger.warning("memory_store: summary %s chars, truncating", len(new_summary))
                new_summary = new_summary[:MAX_SUMMARY_CHARS]
            old_wm = st["watermark"]
            try:
                st = _write_state(new_summary, new_wm)
            except Exception as exc:
                status = _on_fail(f"write state failed: {exc}", status="error")
                return "compacted" if done else status
            _counter["fails"] = 0
            done += 1
            logger.info("memory_store: compacted %s rows, watermark %s -> %s",
                        len(batch), old_wm, new_wm)
            # 只有積壓多到一次讀不完時才接著跑下一批，平常一次一批
            if n_read < MAX_TAIL_READ or done >= MAX_BATCHES_PER_CALL:
                break
        return "compacted" if done else "skipped"
    except Exception as exc:
        status = _on_fail(f"{type(exc).__name__}: {exc}", status="error")
        return "compacted" if done else status
    finally:
        _compact_lock.release()


def _on_fail(detail: str, status: str = "llm_failed") -> str:
    _counter["fails"] += 1
    logger.warning("memory_store compact %s (consecutive=%s): %s", status, _counter["fails"], detail)
    if _counter["fails"] == FAIL_ALERT_AFTER:
        try:
            from utils import send_telegram_alert
            send_telegram_alert(f"對話記憶 compact 連續失敗 {FAIL_ALERT_AFTER} 次（原文未丟失）：{detail[:300]}")
        except Exception:
            pass
    return status


_role_header = {"checked": False}
_role_header_lock = threading.Lock()


def _ensure_role_header() -> None:
    """D1 沒有表頭才補「角色」；只寫 D1 這一格，其他列一律不碰。每個程序只檢查一次。"""
    with _role_header_lock:
        if _role_header["checked"]:
            return
        try:
            cur = _values_get(f"{LOG_TAB}!D1")
            if not (cur and cur[0] and str(cur[0][0]).strip()):
                _values_update(f"{LOG_TAB}!D1", [[ROLE_HEADER]])
                logger.info("memory_store: added %s header to %s!D1", ROLE_HEADER, LOG_TAB)
            _role_header["checked"] = True
        except Exception as exc:  # 表頭補不上不影響寫入原文，下次再試
            logger.warning("memory_store: ensure role header failed: %s", type(exc).__name__)


def _append_log(member: str, text: str, role: str = ROLE_USER) -> bool:
    """
    把一則原文寫進「聊天記錄」A:D（D＝角色）。成功回 True；沒設定試算表或重試後仍失敗回 False。
    不用 goal_tracker.log_chat_message：它會把寫入失敗吞掉，這則訊息就靜靜不見了。
    """
    sid = _sheet_id()
    if not sid:
        return False
    from shared.sheets_safe import safe_cell
    _ensure_role_header()
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sid}"
           f"/values/{LOG_TAB}!A:D:append?valueInputOption=USER_ENTERED")
    values = [[_now_str(), safe_cell(member), safe_cell(text), role]]
    detail = ""
    for attempt in range(len(APPEND_RETRY_WAITS) + 1):
        try:
            _request("POST", url, json={"values": values})
            return True
        except SheetsError as exc:
            detail = str(exc)[:200]
            retryable = exc.status in RETRYABLE_STATUS
        except requests.RequestException as exc:
            detail = type(exc).__name__  # 例外字串會帶網址，只留類別名
            retryable = True
        except Exception as exc:
            detail = type(exc).__name__
            retryable = False
        if not retryable or attempt >= len(APPEND_RETRY_WAITS):
            break
        wait = APPEND_RETRY_WAITS[attempt]
        logger.warning("memory_store: append chat log failed (%s), retry in %ss", detail, wait)
        time.sleep(wait)
    # 只記是誰、多長；聊天內容不進主機 log
    logger.error("memory_store: chat line NOT saved to sheet (%s): %s, %d chars",
                 detail, member, len(str(text)))
    try:
        from utils import alert_once
        alert_once("memory_append", f"聊天原文寫入 Sheet 失敗，這段時間的訊息沒有被記錄：{detail}")
    except Exception:
        pass
    return False


def log_and_compact(member: str, text: str) -> None:
    """取代 commands.py 裡的 log_chat_message 背景任務：先寫原文，每 N 則檢查一次 compact。"""
    try:
        _append_log(member, text)
    except Exception as exc:
        logger.warning("memory_store.log_and_compact append: %s", type(exc).__name__)
    _counter["n"] += 1
    if _counter["n"] % CHECK_EVERY == 1:
        try:
            compact_if_needed()
        except Exception as exc:
            logger.warning("memory_store.log_and_compact: %s", exc)


def log_bot_reply(text: str) -> None:
    """小棉襖自己的對話回覆也寫進聊天記錄（D＝bot），下次 @ 時模型看得到自己說過什麼。
    在背景 thread 呼叫；失敗只記 log。不觸發 compact（compact 由使用者訊息帶動）。"""
    text = (text or "").strip()
    if not text:
        return
    try:
        _append_log(BOT_MEMBER, text[:MSG_CLIP * 2], role=ROLE_BOT)
    except Exception as exc:
        logger.warning("memory_store.log_bot_reply: %s", type(exc).__name__)

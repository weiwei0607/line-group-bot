"""
LINE Group Bot — Shared utilities.
集中管理跨檔案重複的 helper，減少 DRY 違規。
"""

import os
import re
import uuid
import requests
import logging

from shared.alerts import scrub_secrets as _scrub_secrets

# ─── Input sanitization ───────────────────────────────────

from shared.security import sanitize_input


# ─── Retry helper ─────────────────────────────────────────

from shared.retry import retry_http


def _retry_http(fn, max_retries=3, backoff=2):
    return retry_http(max_retries=max_retries, backoff=backoff)(fn)()


# ─── LLM 共用：時間、告警去重 ─────────────────────────────

import time as _time
import threading as _threading
from datetime import datetime as _datetime, timezone as _timezone, timedelta as _timedelta

TW_TZ = _timezone(_timedelta(hours=8))
_WEEKDAYS = "一二三四五六日"


def taipei_now() -> _datetime:
    return _datetime.now(TW_TZ)


def today_line(now: _datetime | None = None) -> str:
    """給 prompt 用的『今天日期』一行（台北時區）。"""
    now = now or taipei_now()
    return f"{now.year}年{now.month}月{now.day}日 星期{_WEEKDAYS[now.weekday()]}（台北時間）"


def now_line(now: _datetime | None = None) -> str:
    """給 prompt 用的『現在時間＋時段』一行（台北時區），避免下午還說早安。"""
    now = now or taipei_now()
    h = now.hour
    part = "凌晨" if h < 5 else "早上" if h < 11 else "中午" if h < 13 else "下午" if h < 18 else "晚上"
    return f"{today_line(now)} {now:%H:%M}，現在是{part}（打招呼要符合這個時段）"


_alert_lock = _threading.Lock()
_alert_last: dict = {}
ALERT_COOLDOWN = 30 * 60


def alert_once(key: str, msg: str, cooldown: int = ALERT_COOLDOWN) -> bool:
    """同一類告警 cooldown 秒內只發一次 Telegram。回傳這次有沒有發。"""
    now = _time.time()
    with _alert_lock:
        last = _alert_last.get(key)
        if last is not None and now - last < cooldown:
            return False
        _alert_last[key] = now
    send_telegram_alert(_scrub_secrets(msg))
    return True


# ─── Groq ─────────────────────────────────────────────────

GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
LLM_DEADLINE = 20  # call_ai 整條鏈（Groq→Gemini）的總時限（秒）
GROQ_BUDGET = 12   # call_ai 裡 Groq（含重試）最多用掉的秒數；剩下的留給 Gemini
_GROQ_MIN_ATTEMPT = 3  # 預算剩不到這麼多秒就不再重試 Groq

_groq_key_warned = False


def _build_messages(prompt: str, system: str | None) -> list:
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})
    return msgs


def call_groq(prompt: str, max_tokens: int = 800, system: str | None = None,
              timeout: int = 10, budget: float | None = None) -> str | None:
    """呼叫 Groq (openai/gpt-oss-120b)，回傳文字或 None。

    不吞例外：每種失敗都 log（帶狀態碼與原始回應前 200 字）。
    - 429 / 其他 4xx：不重試。5xx / 逾時 / 連線錯誤：重試 1 次。
    - finish_reason == "length"（被截斷）或內容為空：視為失敗（回 None），
      避免半截回覆被當成完整答案（尤其是記憶摘要）。
    推理模型的思考 token 也算進 max_tokens，所以預設 800 並用 reasoning_effort=low。
    budget：整個函式（含重試）最多可用的秒數；None＝不限（每次嘗試各用 timeout）。
    """
    global _groq_key_warned
    key = os.environ.get("GROQ_API_KEY", "")
    if not key:
        if not _groq_key_warned:
            _groq_key_warned = True
            logging.warning("call_groq: GROQ_API_KEY 未設定，跳過 Groq（之後不再重複提醒）")
        return None
    prompt = sanitize_input(prompt)
    payload = {
        "model": GROQ_MODEL,
        "messages": _build_messages(prompt, system),
        "max_tokens": max_tokens,
        "reasoning_effort": "low",
    }
    t0 = _time.time() if budget is not None else 0.0
    pending_alert = None  # 第一次失敗的告警；若因預算不足沒重試，就在放棄時發
    for attempt in range(2):
        attempt_timeout = timeout
        if budget is not None:
            # Groq 卡住時不能把整條鏈的時間吃光，否則 Gemini fallback 永遠輪不到
            remaining = budget - (_time.time() - t0)
            if attempt > 0 and remaining < _GROQ_MIN_ATTEMPT:
                logging.warning("call_groq: budget %ss exhausted, skip retry", budget)
                if pending_alert:
                    alert_once(*pending_alert)
                return None
            attempt_timeout = max(1, min(timeout, remaining))
        try:
            resp = requests.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=attempt_timeout,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            # 例外字串可能帶完整 URL，只記類別名稱
            pending_alert = ("groq_net", f"Groq 連不上：{type(exc).__name__}")
            logging.warning("call_groq attempt %s network error: %s", attempt + 1, type(exc).__name__)
            if attempt == 0:
                continue
            alert_once(*pending_alert)
            return None
        except Exception as exc:
            logging.warning("call_groq unexpected %s", type(exc).__name__)
            return None

        if not resp.ok:
            raw = (resp.text or "")[:200]
            logging.warning("call_groq HTTP %s: %s", resp.status_code, raw)
            if resp.status_code >= 500 and attempt == 0:
                pending_alert = (f"groq_{resp.status_code}", f"Groq HTTP {resp.status_code}：{raw}")
                continue
            if resp.status_code != 429:
                alert_once(f"groq_{resp.status_code}", f"Groq HTTP {resp.status_code}：{raw}")
            return None

        try:
            data = resp.json()
            choice = data["choices"][0]
            content = (choice.get("message") or {}).get("content")
            finish = choice.get("finish_reason")
        except Exception as exc:
            logging.warning("call_groq bad body (%s): %s", type(exc).__name__, (resp.text or "")[:200])
            alert_once("groq_body", f"Groq 回應格式異常：{(resp.text or '')[:200]}")
            return None
        if finish == "length":
            logging.warning("call_groq truncated (finish_reason=length, max_tokens=%s)", max_tokens)
            return None
        content = (content or "").strip()
        if not content:
            logging.warning("call_groq empty content (finish_reason=%s)", finish)
            return None
        return content
    return None


def call_ai(prompt: str, max_tokens: int = 800, system: str | None = None) -> str | None:
    """Groq 優先，失敗時 fallback 到 Gemini。整條鏈總時限 LLM_DEADLINE 秒。"""
    t0 = _time.time()
    result = call_groq(prompt, max_tokens=max_tokens, system=system, budget=GROQ_BUDGET)
    if result:
        return result
    remaining = LLM_DEADLINE - (_time.time() - t0)
    if remaining < 3:
        logging.warning("call_ai: deadline exhausted after Groq, skip Gemini")
        return None
    if system:
        prompt = f"{system}\n\n{prompt}"
    return call_gemini(prompt, timeout=int(min(12, remaining)), budget=remaining)


# ─── Gemini ───────────────────────────────────────────────

_GEMINI_MIN_ATTEMPT = 3  # 預算剩不到這麼多秒就不再重試 Gemini


def call_gemini(prompt: str, timeout: int = 12, budget: float | None = None) -> str | None:
    """呼叫 Gemini 2.5 Flash，回傳文字或 None。

    最多 2 次嘗試，且只對 5xx／逾時／連線錯誤重試；429 與其他 4xx 直接放棄
    （額度用完重試只會更快燒光每分鐘額度）。失敗 log 帶原始回應，Telegram 告警 30 分鐘去重。
    金鑰放 header（x-goog-api-key），不放 URL；例外只記類別名稱（requests 的錯誤字串會帶完整 URL）。
    budget：整個函式（含重試與中間的 sleep）最多可用的秒數；None＝不限（每次嘗試各用 timeout）。
    """
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return None
    prompt = sanitize_input(prompt)
    url = ("https://generativelanguage.googleapis.com/v1beta/"
           "models/gemini-2.5-flash:generateContent")

    def _body(resp) -> str:
        # 回應本文萬一回顯金鑰也遮掉
        return (resp.text or "").replace(key, "***")[:200]

    t0 = _time.time() if budget is not None else 0.0

    def _left() -> float:
        return budget - (_time.time() - t0)

    def _can_retry() -> bool:
        # 重試前要 sleep 1 秒；扣掉後剩太少就放棄，不然 call_ai 的總時限會被撐破
        if budget is None or _left() - 1 >= _GEMINI_MIN_ATTEMPT:
            return True
        logging.warning("call_gemini: budget %.1fs exhausted, skip retry", budget)
        return False

    for attempt in range(2):
        attempt_timeout = timeout if budget is None else max(1, min(timeout, _left()))
        try:
            resp = requests.post(
                url, headers={"x-goog-api-key": key},
                json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=attempt_timeout)
        except (requests.Timeout, requests.ConnectionError) as exc:
            logging.warning("call_gemini attempt %s network error: %s", attempt + 1, type(exc).__name__)
            if attempt == 0 and _can_retry():
                _time.sleep(1)
                continue
            alert_once("gemini_net", f"call_gemini 連不上：{type(exc).__name__}")
            return None
        except Exception as exc:
            logging.warning("call_gemini unexpected %s", type(exc).__name__)
            return None

        if not resp.ok:
            raw = _body(resp)
            logging.warning("call_gemini HTTP %s: %s", resp.status_code, raw)
            if resp.status_code >= 500 and attempt == 0 and _can_retry():
                _time.sleep(1)
                continue
            alert_once(f"gemini_{resp.status_code}", f"call_gemini HTTP {resp.status_code}：{raw}")
            return None

        try:
            data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                logging.warning("call_gemini no candidates: %s", _body(resp))
                return None
            cand = candidates[0]
            if cand.get("finishReason") == "MAX_TOKENS":
                logging.warning("call_gemini truncated (MAX_TOKENS)")
                return None
            parts = cand.get("content", {}).get("parts", [])
            if not parts:
                logging.warning("call_gemini no parts (finishReason=%s)", cand.get("finishReason"))
                return None
            return parts[0].get("text", "").strip() or None
        except Exception as exc:
            logging.warning("call_gemini bad body (%s): %s", type(exc).__name__, _body(resp))
            return None
    return None


# ─── LINE Push ────────────────────────────────────────────

def send_line_message(text: str, group_id: str | None = None, mentions: list | None = None) -> bool:
    """推送文字訊息到指定群組（預設讀環境變數 LINE_GROUP_ID）
    mentions: [{"userId": "Uxxx", "index": int, "length": int}, ...]

    回傳 True＝LINE 接受（2xx）；False＝沒送出去（缺設定、非 2xx、或例外）。
    失敗一律 logging.error（cron 腳本的 root logger 是 WARNING，info 看不到）。
    """
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
    gid = group_id or os.environ.get("LINE_GROUP_ID", "")
    if not token or not gid:
        logging.error("send_line_message: missing token or group_id")
        return False
    msg = {"type": "text", "text": text}
    if mentions:
        msg["mention"] = {"mentionees": mentions}
    # 同一則推播的每次重試都帶同一把 retry key：第一次其實已送達（只是逾時）時，
    # LINE 不會再送一次，而是回 409
    retry_key = str(uuid.uuid4())
    attempts = [0]

    def _post():
        attempts[0] += 1
        return requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "X-Line-Retry-Key": retry_key,
            },
            json={"to": gid, "messages": [msg]},
            timeout=10,
        )

    try:
        resp = _retry_http(_post)
    except Exception as exc:
        logging.error("send_line_message failed: %s", type(exc).__name__)
        return False
    if resp is not None and resp.status_code == 409 and attempts[0] > 1:
        logging.warning("send_line_message: 409 on retry %s, first attempt was accepted", attempts[0])
    elif resp is None or not resp.ok:
        logging.error("send_line_message failed: HTTP %s body=%s",
                      getattr(resp, "status_code", None), (getattr(resp, "text", "") or "")[:200])
        return False
    logging.info("send_line_message: status=%s", resp.status_code)
    # 記下送出的 message id，成員引用這則推播時才會被當成點名；記不到不影響送訊
    try:
        import sent_messages
        sent_messages.record_from_response(resp, [msg], gid if gid.startswith("C") else None)
    except Exception as exc:
        logging.debug("send_line_message: record sent id skipped: %s", type(exc).__name__)
    return True


def push_to_group(text: str) -> bool:
    """send_line_message 的別名，相容舊程式碼"""
    return send_line_message(text)


# ─── Telegram Alert ───────────────────────────────────────

from shared.alerts import send_telegram_alert as _send_telegram_alert_raw


def send_telegram_alert(msg: str) -> None:
    """發送 Telegram 告警給管理員（先遮掉 URL query、金鑰、token）"""
    return _send_telegram_alert_raw(_scrub_secrets(msg), prefix="🚨 Bot Alert")

"""
Shared alert utilities for both bots.
Telegram alerts, logging helpers.
"""

import logging
import os
import re
import requests

logger = logging.getLogger(__name__)

SCRUB_MAX_LEN = 3500
_MASK = "***"
# 參數值只吃 ASCII，遇到中文就停，避免把一般句子吃掉
_VAL = r"[A-Za-z0-9\-._~+/=:%]+"
_KEY_NAMES = (r"(?:x-rapidapi-key|x-goog-api-key|x-api-key|api[_-]?key|apikey|"
              r"access[_-]?token|refresh[_-]?token|client[_-]?secret|"
              r"appid|app[_-]?key|token|key|secret|password|passwd|signature)")

_SCRUB_RULES = [
    # Telegram bot token：bot<數字>:<token>
    (re.compile(r"(?<![A-Za-z0-9])(bot)?\d{6,}:[A-Za-z0-9_\-]{20,}"),
     lambda m: (m.group(1) or "") + _MASK),
    # URL 的帳密 user:pass@
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^\s/@'\"<>]+@"), r"\1" + _MASK + "@"),
    # 完整 URL 的 query 一律遮掉。不能用 (?i)：IGNORECASE 下 i／k／s 會跟 \u0080 以上的
    # ı、K、ſ 對應而被排除字元集擋下，query 遮到一半就停（例如 ?amount=1&type=multiple 留下 iple）
    (re.compile(r"(\b[A-Za-z][A-Za-z0-9+.\-]*://[^\s?#'\"<>]*)\?[^\s#'\"<>()\u0080-\uffff]+"),
     r"\1?" + _MASK),
    # requests 例外字串裡的相對路徑 url: /path?a=b
    (re.compile(r"((?<![^\s'\"(=:])/[^\s?#'\"<>\u0080-\uffff]*)\?(?=[^\s#'\"<>]*=)"
                r"[^\s#'\"<>()\u0080-\uffff]+"),
     r"\1?" + _MASK),
    # Bearer / Basic 權杖
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*"), r"\1 " + _MASK),
    # key=xxx、'api_key': 'xxx'、"token":"xxx"
    (re.compile(r"(?i)(?<![A-Za-z0-9_])(" + _KEY_NAMES + r"['\"]?\s*[=:]\s*['\"]?)" + _VAL),
     r"\1" + _MASK),
    # 緊接在 key／token／金鑰 等字後面的長字串
    (re.compile(r"(?i)((?<![A-Za-z0-9_])(?:api\s?key|key|token|secret|password)|金鑰|密鑰|密碼|權杖)"
                r"(\W{1,3}?)[A-Za-z0-9_\-+/]{16,}=*"),
     r"\1\2" + _MASK),
    # 常見金鑰前綴（Google、Groq、OpenAI、GitHub、Slack）
    (re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|gsk_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9_\-]{16,}|"
                r"gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9\-]{10,})"), _MASK),
]

# 32 字以上、英數混雜的連續字串多半是金鑰；LINE 的 U/C/R + 32 hex ID 保留
_LONG_RUN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_]{32,}(?![A-Za-z0-9_])")
_LINE_ID = re.compile(r"[UCR][0-9a-f]{32}")


def _mask_long_run(m) -> str:
    s = m.group(0)
    if _LINE_ID.fullmatch(s):
        return s
    if any(c.isdigit() for c in s) and any(c.isalpha() for c in s):
        return _MASK
    return s


def scrub_secrets(msg, max_len: int = SCRUB_MAX_LEN) -> str:
    """把告警文字裡的 URL query、帳密、金鑰／token 遮掉並限制長度。永不 raise。"""
    try:
        if isinstance(msg, bytes):
            msg = msg.decode("utf-8", "replace")
        text = msg if isinstance(msg, str) else str(msg)
        text = text[: max_len * 4]  # 先粗切，避免超長字串讓 regex 跑太久
        for pattern, repl in _SCRUB_RULES:
            text = pattern.sub(repl, text)
        text = _LONG_RUN.sub(_mask_long_run, text)
        if len(text) > max_len:
            text = text[:max_len] + "…（已截斷）"
        return text
    except Exception as exc:
        # 清不乾淨就整段不送，寧可少資訊也不能外洩
        return f"[告警內容清理失敗（{type(exc).__name__}），已省略原文]"


def send_telegram_alert(msg: str, prefix: str = "🚨 Bot Alert") -> None:
    """Send a Telegram alert to the admin chat."""
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        return
    msg = scrub_secrets(msg)
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data={"chat_id": chat_id, "text": f"{prefix}\n\n{msg}"[:4000]},
            timeout=10,
        )
    except Exception as exc:
        # URL 內含 bot token，例外字串會把它帶出來，只記類別名稱
        logger.warning("send_telegram_alert failed: %s", type(exc).__name__)

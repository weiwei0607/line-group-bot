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
    # 密碼：有引號的值整段遮（可含空白、\" 跳脫）；沒引號只遮到第一個空白，不然會吃掉整句英文。
    # 用 (?a) 而非 Unicode 的 IGNORECASE，否則 s／k 會對應到 \u0080 以上的字元而被字元集排除。
    # 前面可接底線（DB_PASSWORD、user_password）
    (re.compile(r"(?ai)(?<![A-Za-z0-9])((?:password|passwd|pwd)['\"]?\s*[=:]\s*)"
                r"(?:(\")(?:[^\"\\\n]|\\.)*\"|(')(?:[^'\\\n]|\\.)*'|[^\s'\"\u0080-\uffff]+)"),
     lambda m: m.group(1) + (m.group(2) or m.group(3) or "") + _MASK + (m.group(2) or m.group(3) or "")),
    # key=xxx、'api_key': 'xxx'、"token":"xxx"
    (re.compile(r"(?i)(?<![A-Za-z0-9])(" + _KEY_NAMES + r"['\"]?\s*[=:]\s*['\"]?)" + _VAL),
     r"\1" + _MASK),
    # 緊接在 key／token／金鑰 等字後面的長字串
    (re.compile(r"(?i)((?<![A-Za-z0-9])(?:api\s?key|key|token|secret|password)|金鑰|密鑰|密碼|權杖)"
                r"(\W{1,3}?)[A-Za-z0-9_\-+/]{16,}=*"),
     r"\1\2" + _MASK),
    # 常見金鑰前綴（Google、Groq、OpenAI、GitHub、Slack、Google OAuth client secret／access token）
    (re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|GOCSPX-[0-9A-Za-z_\-]{10,}|ya29\.[0-9A-Za-z_\-]{10,}|gsk_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9_\-]{16,}|"
                r"gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9\-]{10,})"), _MASK),
]

# 金鑰被換行截成兩段以上：遮罩行後面連續的「英數混雜長字串」行都是金鑰的後半（見 _mask_wrapped_lines）
_WRAP_LINE = re.compile(r"[A-Za-z0-9_+/=\-]{8,}")
# 只有含 %3F／%3D／%26 的 token（編碼過的 query）才還原 URL 結構字元；
# 其他 %XX（%E5…、%21、%3A 單獨出現）維持原樣，alert 才讀得懂。單趟還原，不二次解碼，冪等
_PCT_QUERY = re.compile(r"%(?:3[FfDd]|26)")
_PCT_STRUCT = re.compile(r"%(?:3[AaFfDd]|2[Ff6]|40|23)")
_NONSPACE = re.compile(r"\S+")

# 32 字以上、英數混雜的連續字串多半是金鑰；LINE 的 U/C/R + 32 hex ID 保留
_LONG_RUN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_]{32,}(?![A-Za-z0-9_])")
# base64／base64url 權杖會夾 + / - =，_LONG_RUN 會被切碎而漏掉大半；擴充字元集的版本要求大小寫與數字
# 都出現，路徑、日期、UUID、kebab-case 名稱（幾乎全小寫）才不會被誤遮
_LONG_B64 = re.compile(r"(?<![A-Za-z0-9_+/=\-])[A-Za-z0-9_+/=\-]{32,}(?![A-Za-z0-9_+/=\-])")
_LINE_ID = re.compile(r"[UCR][0-9a-f]{32}")


def _mask_long_run(m) -> str:
    s = m.group(0)
    if _LINE_ID.fullmatch(s):
        return s
    if any(c.isdigit() for c in s) and any(c.isalpha() for c in s):
        return _MASK
    return s


def _is_token_like(s: str) -> bool:
    """大小寫、數字都有，且數字不能太少（路徑裡的 v1、python3 不算）。"""
    if not s.isascii():
        return False
    digits = sum(c.isdigit() for c in s)
    return (digits * 16 >= len(s) and digits > 0
            and any(c.isupper() for c in s) and any(c.islower() for c in s))


def _mask_long_b64(m) -> str:
    s = m.group(0)
    if _LINE_ID.fullmatch(s):
        return s
    # 以 / 開頭，或前面緊接 . （例如 ".com/v4/..."）的多半是路徑或網址：每段各自判斷，
    # 路徑、主機名維持可讀，只有段內真的像權杖才遮
    start = m.start()
    if s[0] == "/" or (start > 0 and m.string[start - 1] == "."):
        parts = []
        for seg in s.split("/"):
            if len(seg) >= 32 and not _LINE_ID.fullmatch(seg) and _is_token_like(seg):
                parts.append(_MASK)
            else:
                parts.append(_LONG_RUN.sub(_mask_long_run, seg))
        return "/".join(parts)
    if _is_token_like(s):
        return _MASK
    # 不像 base64 權杖：退回原本只看英數底線的規則，行為不變
    return _LONG_RUN.sub(_mask_long_run, s)


def _mask_wrapped_lines(text: str) -> str:
    """key 被換行截斷時，遮罩行後面連續的英數混雜行也遮掉。單趟、線性，所以冪等。"""
    if "***" not in text or "\n" not in text:
        return text
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if not lines[i - 1].rstrip("\r").endswith(_MASK):
            continue
        cont = lines[i].strip(" \t\r")
        if (_WRAP_LINE.fullmatch(cont) and any(c.isdigit() for c in cont)
                and any(c.isalpha() for c in cont)):
            lead = lines[i][: len(lines[i]) - len(lines[i].lstrip(" \t"))]
            lines[i] = lead + _MASK + ("\r" if lines[i].endswith("\r") else "")
    return "\n".join(lines)


def _decode_query_token(m) -> str:
    tok = m.group(0)
    if _PCT_QUERY.search(tok):
        return _PCT_STRUCT.sub(lambda x: chr(int(x.group(0)[1:], 16)), tok)
    return tok


def scrub_secrets(msg, max_len: int = SCRUB_MAX_LEN) -> str:
    """把告警文字裡的 URL query、帳密、金鑰／token 遮掉並限制長度。永不 raise。"""
    try:
        if isinstance(msg, bytes):
            msg = msg.decode("utf-8", "replace")
        text = msg if isinstance(msg, str) else str(msg)
        text = text[: max_len * 4]  # 先粗切，避免超長字串讓 regex 跑太久
        if "%" in text:
            text = _NONSPACE.sub(_decode_query_token, text)
        for pattern, repl in _SCRUB_RULES:
            text = pattern.sub(repl, text)
        text = _LONG_B64.sub(_mask_long_b64, text)
        # 放在最後：長字串規則也會產生 ***，續行要看到最終的遮罩結果才冪等
        text = _mask_wrapped_lines(text)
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

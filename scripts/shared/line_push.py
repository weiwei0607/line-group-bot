"""
Shared LINE push/reply helpers (used by both group-bot and family-bot).
"""

import os
import logging
import requests
import time
import uuid
from linebot.v3.messaging import Configuration

from shared.alerts import scrub_secrets

logger = logging.getLogger(__name__)

_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
_LINE_GROUP_ID = os.environ.get("LINE_GROUP_ID", "")

_configuration = None


def _get_configuration():
    global _configuration
    if _configuration is None:
        _configuration = Configuration(access_token=_CHANNEL_ACCESS_TOKEN)
    return _configuration


_alert_times: dict = {}
_ALERT_COOLDOWN = 30 * 60


def _alert_once(key: str, msg: str):
    """同一種失敗 30 分鐘內只發一次 Telegram，避免洗版。"""
    now = time.time()
    last = _alert_times.get(key)
    if last is not None and now - last < _ALERT_COOLDOWN:
        return
    _alert_times[key] = now
    _telegram_alert(msg)


def _reply_messages(reply_token: str, messages: list) -> bool:
    """Use requests directly to avoid urllib3 hanging issues in LINE Bot SDK.

    回傳 True＝LINE 接受（2xx）。非 2xx 會 log 狀態碼與回應前 200 字，並回 False
    （reply token 過期／失效時 LINE 回 400，以前這裡完全沒痕跡）。
    """
    if not reply_token or not messages:
        return False
    try:
        # reply token 只能用一次：只有「連線沒建立」（請求沒送出）才重試，讀取逾時不重試
        resp = _retry_http(
            lambda: requests.post(
                "https://api.line.me/v2/bot/message/reply",
                headers={
                    "Authorization": f"Bearer {_CHANNEL_ACCESS_TOKEN}",
                    "Content-Type": "application/json",
                },
                json={"replyToken": reply_token, "messages": messages},
                timeout=15,
            ),
            retry_on=(requests.ConnectionError,),
        )
    except requests.ReadTimeout:
        # 請求已送出、只是沒等到回應：LINE 多半已送達，token 也用掉了。
        # 回 True 讓呼叫端不要再用 push 補送同一句（否則群組會看到兩次）。
        logger.warning("[LINE_REPLY] read timeout, outcome unknown: not retried, no push fallback")
        _alert_once("reply_read_timeout", "⚠️ LINE reply 讀取逾時（結果不明，未重試、未用 push 補送）")
        return True
    except Exception as exc:
        logger.warning("_reply_messages failed: %s", type(exc).__name__)
        raise
    if resp is not None and not (200 <= resp.status_code < 300):
        body = (getattr(resp, "text", "") or "")[:200]
        logger.warning("[LINE_REPLY] status=%s body=%s", resp.status_code, body)
        _alert_once(f"reply_{resp.status_code}", f"⚠️ LINE reply 失敗 HTTP {resp.status_code}：{body}")
        return False
    _record_sent(resp, messages, None)
    return True


def _record_sent(resp, messages, group_id):
    """把 bot 送出的 message id 記下來（用來判斷使用者是不是在引用小棉襖）。失敗不影響送訊。"""
    try:
        import sent_messages
        sent_messages.record_from_response(resp, messages, group_id)
    except Exception as exc:
        logger.debug("record sent messages skipped: %s", exc)


def reply_text(reply_token: str, text: str) -> bool:
    """回傳是否送出成功（呼叫端可據此決定要不要用 push 補送）。"""
    try:
        return bool(_reply_messages(reply_token, [{"type": "text", "text": text[:4900]}]))
    except Exception as exc:
        logger.warning("reply_text failed: %s", type(exc).__name__)
        return False


def reply_image(reply_token: str, image_url: str, fallback_text: str = "圖片發送失敗"):
    try:
        _reply_messages(reply_token, [{"type": "image", "originalContentUrl": image_url, "previewImageUrl": image_url}])
    except Exception as exc:
        logger.warning("reply_image failed: %s", type(exc).__name__)
        reply_text(reply_token, fallback_text)


def reply_audio(reply_token: str, audio_url: str, duration: int = 5000, fallback_text: str = "語音發送失敗"):
    try:
        _reply_messages(reply_token, [{"type": "audio", "originalContentUrl": audio_url, "duration": duration}])
    except Exception as exc:
        logger.warning("reply_audio failed: %s", type(exc).__name__)
        reply_text(reply_token, fallback_text)


def reply_image_with_text(reply_token: str, image_url: str, text: str):
    try:
        _reply_messages(reply_token, [
            {"type": "image", "originalContentUrl": image_url, "previewImageUrl": image_url},
            {"type": "text", "text": text[:4900]},
        ])
    except Exception as exc:
        logger.warning("reply_image_with_text failed: %s", type(exc).__name__)
        reply_text(reply_token, text)


def _retry_http(fn, max_retries=3, backoff=2,
                retry_on=(requests.ConnectionError, requests.Timeout)):
    last_exc = None
    for attempt in range(max_retries):
        try:
            return fn()
        except retry_on as exc:
            last_exc = exc
            if attempt < max_retries - 1:
                time.sleep(backoff ** attempt)
    raise last_exc


def _telegram_alert(msg: str):
    """Send alert to Telegram if credentials are available."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return
    msg = scrub_secrets(msg)
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg},
            timeout=10,
        )
    except Exception:
        pass


def _short_to(to: str) -> str:
    """log／告警裡的收件者：群組 id 照舊印前 20 字（方便搜 log），user id 只留類型字母和末 4 碼"""
    if to.startswith("U"):
        return "U…" + to[-4:]
    return to[:20] + "..."


def push_messages(to: str, messages: list):
    if not to or not messages:
        return
    # 同一則推播的每次重試都帶同一把 retry key：第一次其實已送達（只是逾時）時，
    # LINE 不會再送一次，而是回 409。reply 不支援這個 header，不要加過去。
    retry_key = str(uuid.uuid4())
    attempts = [0]

    def _post():
        attempts[0] += 1
        return requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers={
                "Authorization": f"Bearer {_CHANNEL_ACCESS_TOKEN}",
                "Content-Type": "application/json",
                "X-Line-Retry-Key": retry_key,
            },
            json={"to": to, "messages": messages},
            timeout=30,
        )

    try:
        resp = _retry_http(_post)
        if resp is not None and resp.status_code == 409 and attempts[0] > 1:
            logger.warning("[LINE_PUSH] 409 on retry %s, first attempt was accepted", attempts[0])
            _record_sent(resp, messages, to if to.startswith("C") else None)
        elif resp is not None and resp.status_code not in (200, 201):
            short_to = _short_to(to)
            msg = f"[LINE_PUSH] status={resp.status_code} to={short_to}"
            logger.warning(msg)
            print(msg)
            if resp.status_code == 429:
                _telegram_alert(f"⚠️ LINE push quota 已用完（429）\nto={short_to}\n請至 LINE Console 確認本月用量")
            elif resp.status_code >= 500:
                _telegram_alert(f"⚠️ LINE API 伺服器錯誤（{resp.status_code}）\nto={short_to}")
        else:
            short_to = _short_to(to)
            logger.info("[LINE_PUSH] start to=%s len=%d", short_to, len(str(messages)))
            _record_sent(resp, messages, to if to.startswith("C") else None)
    except Exception as exc:
        logger.warning("push_messages failed: %s", type(exc).__name__)


def push_text(to: str, text: str):
    push_messages(to, [{"type": "text", "text": text}])


def push_text_to_group(text: str):
    """Push text to the default LINE_GROUP_ID."""
    if _LINE_GROUP_ID:
        push_text(_LINE_GROUP_ID, text)


def push_audio(to: str, audio_url: str, duration: int = 5000):
    push_messages(to, [{"type": "audio", "originalContentUrl": audio_url, "duration": duration}])

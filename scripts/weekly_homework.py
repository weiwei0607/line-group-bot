import logging
import os
import sys
import time
import requests

from datetime import datetime

# 金鑰一律在執行時才讀：web process 常駐時也會 import 這個模組，
# import 時讀 os.environ["..."] 會在沒設定時直接讓 import 失敗，測試也改不動

def get_homework():
    """成功回傳文字，失敗回傳 None（呼叫端不發送、直接結束）。"""
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "")
    if not gemini_api_key:
        print("GEMINI_API_KEY not set")
        return None
    try:
        # 金鑰放 header，不放 URL：連線失敗的例外訊息會帶完整 URL
        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        payload = {
            "contents": [{
                "parts": [{
                    "text": (
                        "你是語言學習老師，請幫學生設計本週三種語言的作業，內容要具體可執行。\n\n"
                        "學生程度：\n"
                        "- 日文：N5 完全入門（可能認識五十音，幾乎沒有詞彙）\n"
                        "- 西班牙文：A1 零基礎（完全沒學過）\n"
                        "- 英文：進階（TOEIC 915，需要加強口說表達和商務寫作）\n\n"
                        "每個語言出以下三項作業，格式嚴格按照下方，不要多餘說明：\n\n"
                        "🇯🇵 本週日文作業\n"
                        "👂 聽力：[具體建議，例如：YouTube 搜尋「○○」看 10 分鐘，或推薦免費資源名稱]\n"
                        "✍️ 寫作：[具體寫作任務，例如：用日文寫出今天做的 3 件事，每句用「〜ました」結尾]\n"
                        "🎯 本週重點：[一個具體文法或表達重點]\n\n"
                        "🇪🇸 本週西班牙文作業\n"
                        "👂 聽力：[具體建議，推薦 Dreaming Spanish Beginner 或其他免費 A1 資源]\n"
                        "✍️ 寫作：[具體寫作任務，例如：用西班牙文寫出 5 個顏色和對應的物品]\n"
                        "🎯 本週重點：[一個具體詞彙主題或文法]\n\n"
                        "🇬🇧 本週英文作業\n"
                        "👂 聽說：[具體建議，例如：看一集 TED Talk 後用英文寫 3 句心得，或練習某個口說情境]\n"
                        "✍️ 寫作：[具體寫作任務，例如：寫一封 5 句的商務 email 請求延長截止日期]\n"
                        "🎯 本週重點：[一個商務表達或寫作技巧]\n\n"
                        "作業完成後傳給 Claude Code 批改！"
                    )
                }]
            }]
        }
        resp = requests.post(
            url, json=payload, headers={"x-goog-api-key": gemini_api_key}, timeout=15
        )
        if resp.status_code != 200:
            print(f"Weekly homework generation failed: HTTP {resp.status_code}")
            return None
        data = resp.json()
        return data["candidates"][0]["content"]["parts"][0]["text"].strip() or None
    except Exception as e:
        # 不印例外內容，只印型別
        print(f"Weekly homework generation failed: {type(e).__name__}")
        return None

MARKER_KEY = "weekly_homework_last_run"
RUN_WEEKDAY = 0  # Monday（台北）


class WeeklyHomeworkError(Exception):
    """run() 失敗（Sheets 讀不到、生成失敗、Telegram 拒收）。
    message 是 CLI 要印的那一行；None 表示原因已經由 get_homework() 印過了。"""

    def __init__(self, message=None):
        super().__init__(message or "Weekly homework generation failed")
        self.message = message


def _taipei(now, tw_tz):
    if now is None:
        return datetime.now(tw_tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tw_tz)
    return now.astimezone(tw_tz)


def _force_run():
    return os.environ.get("FORCE_RUN", "").strip().lower() in ("1", "true", "yes")


def _read_marker(goal_tracker, key):
    """讀今天的執行標記，strict：讀不到就丟 SheetsUnavailable，不能當成「還沒跑」再推一次。"""
    return goal_tracker.get_setting(key, strict=True)


# 測試可以 patch 掉；標記寫入重試之間的等待（3 次嘗試共等 4 秒）
_sleep = time.sleep
MARKER_WRITE_TRIES = 3
MARKER_RETRY_PAUSE = 2


def _save_markers(goal_tracker, job, pairs):
    """推播成功後寫標記。寫入失敗重試幾次，仍失敗就告警一次、照樣算成功：
    訊息已經送出，這時丟例外會讓排程重試而重送。"""
    failed = []
    for key, value in pairs:
        for attempt in range(MARKER_WRITE_TRIES):
            if goal_tracker.set_setting(key, value):
                break
            if attempt < MARKER_WRITE_TRIES - 1:
                _sleep(MARKER_RETRY_PAUSE)
        else:
            failed.append(key)
    if failed:
        logging.error("%s: sent but marker not saved (%s)", job, ", ".join(failed))
        print(f"{job}: sent but marker not saved ({', '.join(failed)}); may resend after a restart")
        _alert(f"排程工作 {job}：已送出，但今天的執行標記存不進 Sheets，重啟後可能重送")
    return not failed


def _alert(msg):
    # workflow 只裝 requests，用不依賴 utils 的 shared.alerts；告警失敗不能影響已經送出的結果
    try:
        from shared import alerts
        alerts.send_telegram_alert(msg)
    except Exception as exc:
        logging.warning("alert failed: %s", type(exc).__name__)


def run(now=None, *, force=False) -> str:
    """推一次（Telegram，只給 owner）。回傳 "sent" / "already" / "skipped"；失敗丟 WeeklyHomeworkError。
    force=True 只跳過星期檢查，當天已推過的標記照樣擋。"""
    import goal_tracker
    now = _taipei(now, goal_tracker.TW_TZ)
    today = now.strftime("%Y-%m-%d")
    if not force and now.weekday() != RUN_WEEKDAY:
        print(f"weekly_homework only runs on Monday (Taipei); today is {today}, skipping. "
              "(set FORCE_RUN=1 to override)")
        return "skipped"

    try:
        if _read_marker(goal_tracker, MARKER_KEY) == today:
            print(f"Weekly homework already ran on {today}, skipping.")
            return "already"
    except goal_tracker.SheetsUnavailable as exc:
        raise WeeklyHomeworkError(f"Sheets unavailable, nothing sent: {exc}") from exc

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        raise WeeklyHomeworkError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")

    content = get_homework()
    if not content:
        # 生成失敗就不發、也不標記已執行，讓排程之後再試（手動跑時 workflow 顯示失敗）
        raise WeeklyHomeworkError()

    message = (
        "📋 本週語言作業來囉！\n\n"
        "完成後傳給 Claude Code 批改，週日會有小測驗。\n\n"
        "━━━━━━━━━━━━━━━\n\n"
        + content
    )

    if len(message) > 4096:
        message = message[:4090] + "..."

    try:
        tg_resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data={"chat_id": chat_id, "text": message},
            timeout=10,
        )
    except Exception as e:
        # 例外訊息會帶含 bot token 的 URL，只留型別；from None 讓 traceback 也不帶原例外
        raise WeeklyHomeworkError(f"Weekly homework Telegram send failed: {type(e).__name__}") from None
    if not tg_resp.ok:
        raise WeeklyHomeworkError(f"Weekly homework Telegram send failed: HTTP {tg_resp.status_code}")
    _save_markers(goal_tracker, "weekly_homework", [(MARKER_KEY, today)])
    return "sent"


def main():
    try:
        run(force=_force_run())
    except WeeklyHomeworkError as exc:
        if exc.message:
            print(exc.message)
        sys.exit(1)


if __name__ == "__main__":
    main()

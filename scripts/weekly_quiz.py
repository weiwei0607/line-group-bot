import os
import sys
import requests

from datetime import datetime

# 金鑰一律在執行時才讀：web process 常駐時也會 import 這個模組，
# import 時讀 os.environ["..."] 會在沒設定時直接讓 import 失敗，測試也改不動

def get_quiz():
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
                        "請為以下三種語言各出 3 道測驗題，格式清楚，答案放在最後。\n\n"
                        "語言和難度：\n"
                        "- 日文：JLPT N5 入門（基本單字/問候語/數字，非常簡單）\n"
                        "- 西班牙文：A1 零基礎（顏色/數字/基本問候，選擇題）\n"
                        "- 英文：進階詞彙（IELTS/學術，選擇題或造句）\n\n"
                        "格式範例：\n"
                        "🇯🇵 日文小測驗\n"
                        "Q1. ___\n"
                        "Q2. ___\n"
                        "Q3. ___\n\n"
                        "🇪🇸 西班牙文小測驗\n"
                        "Q1. ___\n"
                        "...\n\n"
                        "🇬🇧 英文小測驗\n"
                        "Q1. ___\n"
                        "...\n\n"
                        "✅ 答案\n"
                        "日文：1. ___ 2. ___ 3. ___\n"
                        "西班牙文：1. ___ 2. ___ 3. ___\n"
                        "英文：1. ___ 2. ___ 3. ___"
                    )
                }]
            }]
        }
        resp = requests.post(
            url, json=payload, headers={"x-goog-api-key": gemini_api_key}, timeout=15
        )
        if resp.status_code != 200:
            print(f"Weekly quiz generation failed: HTTP {resp.status_code}")
            return None
        data = resp.json()
        return data["candidates"][0]["content"]["parts"][0]["text"].strip() or None
    except Exception as e:
        # 不印例外內容，只印型別
        print(f"Weekly quiz generation failed: {type(e).__name__}")
        return None

MARKER_KEY = "weekly_quiz_last_run"
RUN_WEEKDAY = 6  # Sunday（台北）


class WeeklyQuizError(Exception):
    """run() 失敗（Sheets 讀不到、生成失敗、Telegram 拒收）。
    message 是 CLI 要印的那一行；None 表示原因已經由 get_quiz() 印過了。"""

    def __init__(self, message=None):
        super().__init__(message or "Weekly quiz generation failed")
        self.message = message


def _taipei(now, tw_tz):
    if now is None:
        return datetime.now(tw_tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tw_tz)
    return now.astimezone(tw_tz)


def _force_run():
    return os.environ.get("FORCE_RUN", "").strip().lower() in ("1", "true", "yes")


def _read_marker(goal_tracker, key, today):
    """讀今天的執行標記。get_setting 讀取失敗會回 None（看起來像「還沒跑」，接著就會重複推播），
    所以不是今天時先用 sheets_preflight 確認讀得到、再讀一次；讀不到就丟 SheetsUnavailable。"""
    value = goal_tracker.get_setting(key)
    if value == today:
        return value
    goal_tracker.sheets_preflight()
    return goal_tracker.get_setting(key)


def run(now=None, *, force=False) -> str:
    """推一次（Telegram，只給 owner）。回傳 "sent" / "already" / "skipped"；失敗丟 WeeklyQuizError。
    force=True 只跳過星期檢查，當天已推過的標記照樣擋。"""
    import goal_tracker
    now = _taipei(now, goal_tracker.TW_TZ)
    today = now.strftime("%Y-%m-%d")
    if not force and now.weekday() != RUN_WEEKDAY:
        print(f"weekly_quiz only runs on Sunday (Taipei); today is {today}, skipping. "
              "(set FORCE_RUN=1 to override)")
        return "skipped"

    try:
        if _read_marker(goal_tracker, MARKER_KEY, today) == today:
            print(f"Weekly quiz already ran on {today}, skipping.")
            return "already"
    except goal_tracker.SheetsUnavailable as exc:
        raise WeeklyQuizError(f"Sheets unavailable, nothing sent: {exc}") from exc

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        raise WeeklyQuizError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")

    content = get_quiz()
    if not content:
        # 生成失敗就不發、也不標記已執行，讓 workflow 顯示失敗
        raise WeeklyQuizError()

    message = (
        "📝 本週語言小測驗\n\n"
        "試著作答，再看答案！答案在最下面。\n\n"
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
        raise WeeklyQuizError(f"Weekly quiz Telegram send failed: {type(e).__name__}") from None
    if not tg_resp.ok:
        raise WeeklyQuizError(f"Weekly quiz Telegram send failed: HTTP {tg_resp.status_code}")
    goal_tracker.set_setting(MARKER_KEY, today)
    return "sent"


def main():
    try:
        run(force=_force_run())
    except WeeklyQuizError as exc:
        if exc.message:
            print(exc.message)
        sys.exit(1)


if __name__ == "__main__":
    main()

import os
import sys
import requests

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

def get_quiz():
    """成功回傳文字，失敗回傳 None（呼叫端不發送、直接結束）。"""
    if not GEMINI_API_KEY:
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
            url, json=payload, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=15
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

if __name__ == "__main__":
    from datetime import datetime, timezone, timedelta
    from goal_tracker import get_setting, set_setting, TW_TZ
    today = datetime.now(TW_TZ).strftime("%Y-%m-%d")
    if get_setting("weekly_quiz_last_run") == today:
        print(f"Weekly quiz already ran on {today}, skipping.")
        exit(0)

    quiz_content = get_quiz()
    if not quiz_content:
        # 生成失敗就不發、也不標記已執行，讓 workflow 顯示失敗
        sys.exit(1)

    message = (
        "📝 本週語言小測驗\n\n"
        "試著作答，再看答案！答案在最下面。\n\n"
        "━━━━━━━━━━━━━━━\n\n"
        + quiz_content
    )

    if len(message) > 4096:
        message = message[:4090] + "..."

    try:
        tg_resp = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": message},
            timeout=10,
        )
    except Exception as e:
        # 例外訊息會帶含 bot token 的 URL，只印型別
        print(f"Weekly quiz Telegram send failed: {type(e).__name__}")
        sys.exit(1)
    if not tg_resp.ok:
        print(f"Weekly quiz Telegram send failed: HTTP {tg_resp.status_code}")
        sys.exit(1)
    set_setting("weekly_quiz_last_run", today)

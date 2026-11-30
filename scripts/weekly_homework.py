import os
import sys
import requests

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

def get_homework():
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
            url, json=payload, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=15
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

if __name__ == "__main__":
    from datetime import datetime, timezone, timedelta
    from goal_tracker import get_setting, set_setting, TW_TZ
    today = datetime.now(TW_TZ).strftime("%Y-%m-%d")
    if get_setting("weekly_homework_last_run") == today:
        print(f"Weekly homework already ran on {today}, skipping.")
        exit(0)

    homework = get_homework()
    if not homework:
        # 生成失敗就不發、也不標記已執行，讓 workflow 顯示失敗
        sys.exit(1)

    message = (
        "📋 本週語言作業來囉！\n\n"
        "完成後傳給 Claude Code 批改，週日會有小測驗。\n\n"
        "━━━━━━━━━━━━━━━\n\n"
        + homework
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
        print(f"Weekly homework Telegram send failed: {type(e).__name__}")
        sys.exit(1)
    if not tg_resp.ok:
        print(f"Weekly homework Telegram send failed: HTTP {tg_resp.status_code}")
        sys.exit(1)
    set_setting("weekly_homework_last_run", today)

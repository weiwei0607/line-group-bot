"""
沉默偵測 — 群組超過 48 小時沒人說話就發訊息活化氣氛
由 GitHub Actions 每 6 小時執行一次
"""

import os
import sys
import random
from datetime import datetime, timezone, timedelta
import goal_tracker
from goal_tracker import get_last_activity, TW_TZ, _now
from utils import call_gemini, send_line_message


def _silence_hours():
    # 每次執行時才讀：常駐的 web process 也會呼叫 run()，import 時讀就改不動了
    # 變數存在但是空字串時也要走預設值
    return int((os.environ.get("SILENCE_HOURS") or "").strip() or 48)


FALLBACK_MESSAGES = [
    "有人在嗎 👀 群組好安靜喔",
    "大家都去哪了 😢 說句話啊",
    "嗚嗚...好冷清，快來聊聊天 🥺",
    "敲敲門...有人嗎 🚪",
    "這個群組還活著嗎 😂",
]


class SilenceCheckError(Exception):
    """run() 失敗（Sheets 讀不到、LINE 拒收）；訊息就是 CLI 要印的那一行"""


def _taipei(now):
    if now is None:
        return _now()
    if now.tzinfo is None:
        return now.replace(tzinfo=TW_TZ)
    return now.astimezone(TW_TZ)


def _read_marker(key, today):
    """讀今天的執行標記。get_setting 讀取失敗會回 None（看起來像「還沒跑」，接著就會重複推播），
    所以不是今天時先用 sheets_preflight 確認讀得到、再讀一次；讀不到就丟 SheetsUnavailable。"""
    value = goal_tracker.get_setting(key)
    if value == today:
        return value
    goal_tracker.sheets_preflight()
    return goal_tracker.get_setting(key)


def run(now=None) -> str:
    """群組沉默夠久就推一則。回傳 "sent" / "already" / "skipped"；失敗丟 SilenceCheckError。"""
    now = _taipei(now)
    today = now.strftime("%Y-%m-%d")
    try:
        if _read_marker("silence_check_last_run", today) == today:
            print(f"silence_check already ran on {today}, skipping.")
            return "already"
    except goal_tracker.SheetsUnavailable as exc:
        raise SilenceCheckError(f"Sheets unavailable, nothing sent: {exc}") from exc

    last = get_last_activity()

    if last is None:
        print("No last_activity found, skipping")
        return "skipped"

    silence_hours = _silence_hours()
    hours_since = (now - last).total_seconds() / 3600
    print(f"Hours since last activity: {hours_since:.1f}")

    if hours_since < silence_hours:
        print(f"Not silent enough ({hours_since:.1f}h < {silence_hours}h), skipping")
        return "skipped"

    # 同一段沉默只提醒一次：last_activity 沒變就代表上次提醒後還是沒人說話
    last_key = last.strftime("%Y-%m-%d %H:%M:%S")
    try:
        # 解析後再比，Sheets 把時間顯示成別的寫法（例如 9:05:00）時才不會比錯
        nudged_for = datetime.strptime(goal_tracker.get_setting("silence_nudged_for"), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TW_TZ)
    except (TypeError, ValueError):
        nudged_for = None
    if nudged_for == last:
        print(f"Already nudged for the silence since {last_key}, skipping")
        return "skipped"

    msg = call_gemini(
        "你是一個活潑的朋友群 LINE 機器人，群組已經很久沒人說話了。"
        "請發一則有趣的訊息活化氣氛，台灣年輕人語氣，"
        "可以是話題、問題、或有趣事實，不超過 3 句。"
    ) or random.choice(FALLBACK_MESSAGES)

    if send_line_message(msg) is False:
        # 不寫 last_run，修好後同一天還能重跑
        raise SilenceCheckError(f"Silence breaker: LINE push failed after {hours_since:.1f}h of silence")
    print(f"Sent silence breaker after {hours_since:.1f}h of silence")

    goal_tracker.set_setting("silence_nudged_for", last_key)
    goal_tracker.set_setting("silence_check_last_run", today)
    return "sent"


def main():
    try:
        run()
    except SilenceCheckError as exc:
        print(exc)
        sys.exit(1)


if __name__ == "__main__":
    main()

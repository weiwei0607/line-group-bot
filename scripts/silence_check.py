"""
沉默偵測 — 群組超過 48 小時沒人說話就發訊息活化氣氛
每天中午之後 (Asia/Taipei) 由 scheduler_core 的 tick 觸發；也可用 workflow 手動補跑
"""

import os
import sys
import random
import logging
import time
from datetime import datetime, timezone, timedelta
import goal_tracker
from goal_tracker import get_last_activity, TW_TZ, _now
from utils import call_gemini, send_line_message, send_telegram_alert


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


def _read_marker(key):
    """讀今天的執行標記，strict：讀不到就丟 SheetsUnavailable，不能當成「還沒跑」再推一次。"""
    return goal_tracker.get_setting(key, strict=True)


# 測試可以 patch 掉；標記寫入重試之間的等待（3 次嘗試共等 4 秒）
_sleep = time.sleep
MARKER_WRITE_TRIES = 3
MARKER_RETRY_PAUSE = 2


def _save_markers(job, pairs):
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
    # 告警失敗不能影響已經送出的結果
    try:
        send_telegram_alert(msg)
    except Exception as exc:
        logging.warning("alert failed: %s", type(exc).__name__)


def run(now=None) -> str:
    """群組沉默夠久就推一則。回傳 "sent" / "already" / "skipped"；失敗丟 SilenceCheckError。"""
    now = _taipei(now)
    today = now.strftime("%Y-%m-%d")
    try:
        if _read_marker("silence_check_last_run") == today:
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
        # strict：讀不到時當成「這段沉默還沒提醒過」會重複推播
        nudged_raw = goal_tracker.get_setting("silence_nudged_for", strict=True)
    except goal_tracker.SheetsUnavailable as exc:
        raise SilenceCheckError(f"Sheets unavailable, nothing sent: {exc}") from exc
    try:
        # 解析後再比，Sheets 把時間顯示成別的寫法（例如 9:05:00）時才不會比錯
        nudged_for = datetime.strptime(nudged_raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TW_TZ)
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

    _save_markers("silence_check", [("silence_nudged_for", last_key), ("silence_check_last_run", today)])
    return "sent"


def main():
    try:
        run()
    except SilenceCheckError as exc:
        print(exc)
        sys.exit(1)


if __name__ == "__main__":
    main()

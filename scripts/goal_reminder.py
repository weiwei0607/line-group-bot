"""
十日目標提醒 — 每天 21:00 之後 (Asia/Taipei) 由 scheduler_core 的 tick 觸發；也可用 workflow 手動補跑
邏輯：
  每天：催促今天還沒打卡的人
  第 5 天：中期進度提醒
  倒數第 2 天：最後衝刺提醒
  最後一天：發送週期總結
"""

import os
import sys
import logging
import time
from datetime import datetime, timedelta, timezone
import goal_tracker
from goal_tracker import (
    get_cycle_info, get_checkin_stats, get_goals,
    get_today_checkins, build_summary_text, get_next_cycle_start,
    get_todos_by_date, get_overdue_todos, TW_TZ,
    get_user_id_by_nickname, _now,
)
from utils import send_line_message, send_telegram_alert
from config import MEMBERS


def _u16len(s):
    """LINE 的 mention index／length 以 UTF-16 單位計算（🎯 這類字佔 2 個單位）"""
    return len(s.encode("utf-16-le")) // 2


def _mention(lines, line, member, user_id):
    """line 接在 lines 後面時，其中「@暱稱」的 mention（index 指向 @，不是行首）"""
    prefix = "\n".join(lines) + "\n" if lines else ""
    return {
        "index": _u16len(prefix + line[:line.index("@")]),
        "length": _u16len("@" + member),
        "userId": user_id,
    }


def build_daily_checkin_reminder(cycle_id, day, total):
    """每天晚上提醒還沒打卡的人。
    回傳 (text, mentions)，mentions 供 LINE @mention 使用。
    """
    goals = get_goals(cycle_id, strict=True)
    today_checkins = get_today_checkins(cycle_id, strict=True)

    missing_checkin = [m for m in goals if m not in today_checkins]
    done = [m for m in goals if m in today_checkins]
    no_goals = [m for m in MEMBERS if m not in goals]

    if not missing_checkin and not no_goals:
        # 所有人都設了目標且都打卡了
        lines = [f"🎉 今天大家都打卡了！（第 {day}/{total} 天）\n"]
        for member, content in today_checkins.items():
            lines.append(f"✅ {member}：{content}")
        lines.append("\n繼續保持！💪")
        return "\n".join(lines), []

    lines = [f"⏰ 今日打卡提醒（第 {day}/{total} 天）\n"]
    mentions = []
    if done:
        for m in done:
            lines.append(f"✅ {m} 已打卡")
    for m in missing_checkin:
        user_id = get_user_id_by_nickname(m)
        if user_id:
            line = f"@{m} 還沒打卡！"
            mentions.append(_mention(lines, line, m, user_id))
            lines.append(line)
        else:
            lines.append(f"❌ {m} 還沒打卡！")
    for m in no_goals:
        user_id = get_user_id_by_nickname(m)
        if user_id:
            line = f"@{m} 還沒設目標！"
            mentions.append(_mention(lines, line, m, user_id))
            lines.append(line)
        else:
            lines.append(f"⚠️ {m} 還沒設目標！")
    lines.append(f"\n快去打卡！輸入：打卡 今天做了XXX")
    if no_goals:
        lines.append("還沒設目標的輸入：設目標：目標1 / 目標2 / 目標3")
    return "\n".join(lines), mentions


def build_midcycle_reminder(cycle_id, day, total):
    stats = get_checkin_stats(cycle_id, strict=True)
    goals = get_goals(cycle_id, strict=True)
    all_members = sorted(set(list(goals.keys()) + list(stats.keys()) + MEMBERS))

    lines = [f"📣 十日目標中期提醒（第 {day}/{total} 天）\n"]
    mentions = []
    for member in all_members:
        count = len(stats.get(member, []))
        bar = "🟩" * count + "⬜" * (day - count)
        status = "✅" if count >= day // 2 else "⚠️"
        user_id = get_user_id_by_nickname(member)
        behind = count < day // 2 or not goals.get(member)
        if user_id and behind:
            line = f"{status} @{member}：{bar} {count}/{day} 天"
            mentions.append(_mention(lines, line, member, user_id))
            lines.append(line)
        else:
            lines.append(f"{status} {member}：{bar} {count}/{day} 天")
        if not goals.get(member):
            lines.append("   （還沒設目標！快去設）")

    lines.append("\n後半段加油！目標就在前方 💪")
    return "\n".join(lines), mentions


def build_final_reminder(cycle_id, day, total):
    stats = get_checkin_stats(cycle_id, strict=True)
    goals = get_goals(cycle_id, strict=True)
    all_members = sorted(set(list(goals.keys()) + list(stats.keys()) + MEMBERS))

    lines = [f"⚡ 最後衝刺！週期還剩 {total - day + 1} 天\n"]
    mentions = []
    for member in all_members:
        count = len(stats.get(member, []))
        bar = "🟩" * count + "⬜" * (total - count)
        user_id = get_user_id_by_nickname(member)
        behind = count < total or not goals.get(member)
        if user_id and behind:
            line = f"  @{member}：{bar} {count}/{total}"
            mentions.append(_mention(lines, line, member, user_id))
            lines.append(line)
        else:
            lines.append(f"  {member}：{bar} {count}/{total}")
    lines.append("\n還沒打卡的趕快補！🏃")
    return "\n".join(lines), mentions


def build_next_cycle_reminder():
    next_start = get_next_cycle_start()
    return (
        f"📅 週期即將結束，記得去訂下一輪（{next_start} 開始）的目標！\n\n"
        f"指令：設目標：目標1 / 目標2 / 目標3\n"
        f"趁現在反思這輪做得如何，下輪更精準！💪"
    )


def build_day1_reminder(cycle_id, total):
    goals = get_goals(cycle_id, strict=True)
    missing = [m for m in MEMBERS if m not in goals]
    if not missing:
        return None, []
    lines = [f"🎯 新的十日週期開始！（共 {total} 天）\n"]
    mentions = []
    for m in missing:
        user_id = get_user_id_by_nickname(m)
        if user_id:
            line = f"@{m} 還沒設目標！"
            mentions.append(_mention(lines, line, m, user_id))
            lines.append(line)
        else:
            lines.append(f"⚠️ {m} 還沒設目標！")
    lines.append("")
    lines.append("指令：設目標：目標1 / 目標2 / 目標3")
    lines.append("趁現在想清楚這十天要做什麼 💪")
    return "\n".join(lines), mentions


def build_todo_messages(now=None):
    """待辦提醒 + 公審的訊息文字（只組字串，不推播）"""
    messages = []
    if now is None:
        now = _now()
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")

    # 前一天提醒（明天要做的）
    tmr_todos = get_todos_by_date(tomorrow)
    if tmr_todos:
        lines = ["⏰ 明天待辦提醒！\n"]
        for t in tmr_todos:
            lines.append(f"📌 {t['member']}：{t['content']}")
        lines.append("\n記得完成後傳「完成待辦 [事項]」")
        messages.append("\n".join(lines))

    # 當天提醒（今天要做的）
    today_todos = get_todos_by_date(today)
    if today_todos:
        lines = ["📢 今日待辦！快去做！\n"]
        for t in today_todos:
            lines.append(f"📌 {t['member']}：{t['content']}")
        messages.append("\n".join(lines))

    # 公審：逾期未完成
    overdue = get_overdue_todos()
    if overdue:
        lines = ["📢 公審時間！\n"]
        for t in overdue:
            lines.append(f"⚠️ {t['member']} 說要做「{t['content']}」，到現在還沒做！！")
        lines.append("\n快來問問他們怎麼了 👀👀👀")
        messages.append("\n".join(lines))
    return messages


def check_todos():
    """回傳各則推播的結果（send_line_message 的回傳值），供呼叫端判斷有沒有被 LINE 拒絕"""
    return [send_line_message(text) for text in build_todo_messages()]


def build_run_messages(cycle_id, day, total, now=None):
    """把這次執行要推的訊息全部組好（只讀取、不推播）。
    回傳 (messages, sent)：messages 是依推播順序排好的 [(text, mentions 或 None)]。
    任何一次 Sheets 讀取失敗都會丟 SheetsUnavailable，這樣不會發生「推到一半才發現讀不到」。
    """
    messages = []
    sent = []

    # 第 1 天：催未設目標的人
    if day == 1:
        day1_msg, day1_mentions = build_day1_reminder(cycle_id, total)
        if day1_msg:
            messages.append((day1_msg, day1_mentions))
            sent.append("day1 goal reminder")

    # 每天都發：今日打卡提醒
    daily_msg, daily_mentions = build_daily_checkin_reminder(cycle_id, day, total)
    if daily_msg:
        if daily_mentions:
            logging.info("[goal_reminder] text=%r", daily_msg)
            logging.info("[goal_reminder] mentions=%s", daily_mentions)
            # Sanity check: verify every mention points to valid substring
            for m in daily_mentions:
                sub = daily_msg.encode("utf-16-le")[m["index"]*2:(m["index"]+m["length"])*2].decode("utf-16-le", "replace")
                logging.info("[goal_reminder] mention substring: %r", sub)
        messages.append((daily_msg, daily_mentions))
        sent.append("daily checkin reminder")

    # 第 5 天額外發：中期提醒
    if day == 5:
        mid_msg, mid_mentions = build_midcycle_reminder(cycle_id, day, total)
        messages.append((mid_msg, mid_mentions))
        sent.append("mid-cycle reminder")

    # 倒數第 2 天：最後衝刺 + 提醒設下輪目標
    elif day == total - 1 and total > 3:
        final_msg, final_mentions = build_final_reminder(cycle_id, day, total)
        messages.append((final_msg, final_mentions))
        messages.append((build_next_cycle_reminder(), None))
        sent.append("final sprint reminder + next cycle")

    # 最後一天：週期總結 + 再次提醒設下輪目標
    elif day == total:
        messages.append((build_summary_text(cycle_id), None))
        messages.append((build_next_cycle_reminder(), None))
        sent.append("cycle summary + next cycle")

    # 待辦提醒 + 公審
    messages.extend((text, None) for text in build_todo_messages(now))
    sent.append("todo check")

    return messages, sent


class GoalReminderError(Exception):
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
    """推一次今天的目標提醒。回傳 "sent" / "already" / "skipped"；失敗丟 GoalReminderError。"""
    now = _taipei(now)
    today = now.strftime("%Y-%m-%d")
    hour = now.hour

    # 時間保護：只在早上 6:00~11:00 或晚上 19:00~23:00 發送，避免凌晨擾民
    if not (6 <= hour <= 11 or 19 <= hour <= 23):
        print(f"Current hour {hour} is outside allowed window (6-11 or 19-23), skipping.")
        return "skipped"

    # 讀取失敗時非 strict 的讀取會回空 dict，看起來就像「大家都沒設目標／沒打卡」。
    # 所以先確認讀得到，並把所有訊息組好之後才開始推；任何一次讀取失敗就整包不發、不寫 last_run
    try:
        if _read_marker("goal_reminder_last_run") == today:
            print(f"goal_reminder already ran on {today}, skipping.")
            return "already"
        goal_tracker.sheets_preflight()
        cycle_id, day, total = get_cycle_info(now)
        messages, sent = build_run_messages(cycle_id, day, total, now=now)
    except goal_tracker.SheetsUnavailable as exc:
        raise GoalReminderError(f"Sheets unavailable, nothing sent: {exc}") from exc

    results = []  # 每則推播的回傳值；只有明確回 False 才算失敗
    for text, mentions in messages:
        if mentions is None:
            results.append(send_line_message(text))
        else:
            results.append(send_line_message(text, mentions=mentions))

    failed = sum(1 for r in results if r is False)
    if failed and failed == len(results):
        # 一則都沒送出：不寫 last_run，讓排程重試
        raise GoalReminderError(
            f"Day {day}/{total}: {failed}/{len(results)} LINE push(es) failed (attempted {sent})")

    if failed:
        # 部分送出：照樣寫 last_run。重試整包會把已送出的再推一次到群組
        line = f"Day {day}/{total}: {failed}/{len(results)} LINE push(es) failed (attempted {sent})"
        print(line)
        logging.error("[goal_reminder] %s", line)
        _alert(f"排程工作 goal_reminder：{failed}/{len(results)} 則 LINE 推播失敗，其餘已送出，今天不再重試")
    else:
        print(f"Day {day}/{total}: sent {sent}")

    _save_markers("goal_reminder", [("goal_reminder_last_run", today)])
    return "sent"


def main():
    try:
        run()
    except GoalReminderError as exc:
        print(exc)
        sys.exit(1)


if __name__ == "__main__":
    main()

"""
週末覆盤 — 每週日 20:00 之後 (Asia/Taipei) 由 scheduler_core 的 tick 觸發；也可用 workflow 手動補跑
內容：本週期打卡排名 + 加油語
支援：沒設目標、單一目標、多目標
"""

import logging
import os
import sys
import time

import goal_tracker
from goal_tracker import (
    get_cycle_info, get_goals, get_checkin_stats,
    get_checkin_log, get_completed_goals,
    get_cycle_total, _goal_keyword, _goal_days_from_log,
    is_goal_completed, _now, TW_TZ,
)
from utils import call_gemini, send_line_message, send_telegram_alert
from config import MEMBERS


MARKER_KEY = "weekly_review_last_run"
RUN_WEEKDAY = 6  # 週日（台北）


class WeeklyReviewError(Exception):
    """run() 失敗（Sheets 讀不到、LINE 拒收）；訊息就是 CLI 要印的那一行"""


def _taipei(now):
    if now is None:
        return _now()
    if now.tzinfo is None:
        return now.replace(tzinfo=TW_TZ)
    return now.astimezone(TW_TZ)


def _force_run():
    return os.environ.get("FORCE_RUN", "").strip().lower() in ("1", "true", "yes")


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


def run(now=None, *, force=False) -> str:
    """推一次週末覆盤。回傳 "sent" / "already" / "skipped"；失敗丟 WeeklyReviewError。
    force=True 只跳過「今天是不是週日」的檢查，當天已推過的標記照樣擋。"""
    now = _taipei(now)
    today = now.strftime("%Y-%m-%d")
    if not force and now.weekday() != RUN_WEEKDAY:
        print(f"weekly_review only runs on Sunday (Taipei); today is {today}, skipping. "
              "(set FORCE_RUN=1 to override)")
        return "skipped"

    # 讀取失敗時非 strict 的讀取會回空 dict，看起來就像「大家都沒設目標／沒打卡」。
    # preflight 只證明讀得到一次，所以之後每一次讀取也都用 strict，任何一次失敗就整則不發
    try:
        if _read_marker(MARKER_KEY) == today:
            print(f"weekly_review already ran on {today}, skipping.")
            return "already"
        goal_tracker.sheets_preflight()
        cycle_id, day, _ = get_cycle_info(now)
        total_days = get_cycle_total(cycle_id)
        # 完成率的分母用「已經過的天數」；用整個週期天數的話，週期剛開始時全勤也只有 20%
        elapsed = max(1, min(day, total_days))
        goals = get_goals(cycle_id, strict=True)
        stats = get_checkin_stats(cycle_id, strict=True)
        log = get_checkin_log(cycle_id, strict=True)
    except goal_tracker.SheetsUnavailable as exc:
        raise WeeklyReviewError(f"Sheets unavailable, nothing sent: {exc}") from exc
    completed = get_completed_goals(cycle_id)

    # 統計每個人
    rankings = []
    for member in MEMBERS:
        member_goals = goals.get(member, [])
        member_log = log.get(member, {})
        checked_days = stats.get(member, [])

        if member_goals:
            # 有設目標：計算每個目標的完成天數
            goal_details = []
            total_goal_days = 0
            for g in member_goals:
                if is_goal_completed(member, g, completed):
                    cnt = elapsed
                else:
                    cnt = _goal_days_from_log(member_log, g, member_goals)
                total_goal_days += cnt
                goal_details.append({
                    "keyword": _goal_keyword(g),
                    "days": cnt,
                    "completed": is_goal_completed(member, g, completed),
                })
            # 綜合完成率 = 所有目標完成天數 / (目標數 * 已過天數)
            rate = min(1.0, total_goal_days / (len(member_goals) * elapsed))
            rankings.append({
                "member": member,
                "rate": rate,
                "checked": len(checked_days),
                "total": elapsed,
                "has_goals": True,
                "goal_details": goal_details,
            })
        else:
            # 沒設目標：只顯示打卡天數
            rankings.append({
                "member": member,
                "rate": 0,
                "checked": len(checked_days),
                "total": elapsed,
                "has_goals": False,
                "goal_details": [],
            })

    # 排序：完成率高的在前
    rankings.sort(key=lambda x: (-x["rate"], -x["checked"]))

    # 生成統計文字
    lines = [f"🎯 十日目標週期覆盤（第 {day}/{total_days} 天）\n"]

    for i, r in enumerate(rankings, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else "🌟"
        if not r["has_goals"]:
            if r["checked"] > 0:
                lines.append(f"{medal} {r['member']}：還沒設目標，但打卡了 {r['checked']}/{r['total']} 天 📝")
            else:
                lines.append(f"{medal} {r['member']}：這週還沒設目標，下週一起來挑戰 💪")
        else:
            # 簡要顯示主要目標進度
            goal_parts = []
            for gd in r["goal_details"]:
                if gd["completed"]:
                    goal_parts.append(f"{gd['keyword']} ✅")
                else:
                    goal_parts.append(f"{gd['keyword']} {gd['days']}/{elapsed}")
            goal_str = " ｜ ".join(goal_parts)
            lines.append(f"{medal} {r['member']}：{goal_str}")

    # MVP 和加油名單
    champion = next((r for r in rankings if r["has_goals"]), None)
    strugglers = [r for r in rankings if r["has_goals"] and r["rate"] < 0.5]
    no_goalers = [r for r in rankings if not r["has_goals"]]
    all_perfect = all(r["rate"] == 1.0 for r in rankings if r["has_goals"])

    lines.append("")
    if champion and champion["rate"] > 0:
        lines.append(f"🏆 本週 MVP：{champion['member']}！綜合完成率 {champion['rate']*100:.0f}%")
    if strugglers:
        names = "、".join(r["member"] for r in strugglers)
        lines.append(f"💪 {names} 再加把勁！")
    if no_goalers:
        names = "、".join(r["member"] for r in no_goalers)
        lines.append(f"📝 {names} 下週記得設目標喔！")
    if all_perfect and len([r for r in rankings if r["has_goals"]]) > 0:
        lines.append("🎉 大家都滿勤！太強了！")

    stats_text = "\n".join(lines)

    # 用 Gemini 潤飾
    polished = call_gemini(
        f"以下是朋友群十日目標的週末打卡統計：\n{stats_text}\n\n"
        "請幫我改寫成一則溫馨有趣的群組訊息，"
        "稱讚表現好的人、鼓勵需要加油的人、提醒還沒設目標的人，"
        "語氣像好朋友在聊天，不要教訓人，"
        "繁體中文，250字以內。"
    )

    msg = polished or stats_text
    if send_line_message(msg) is False:
        raise WeeklyReviewError("Weekly review: LINE push failed")
    print(f"Weekly review sent at {now.strftime('%H:%M')}")

    _save_markers("weekly_review", [(MARKER_KEY, today)])
    return "sent"


def main():
    try:
        run(force=_force_run())
    except WeeklyReviewError as exc:
        print(exc)
        sys.exit(1)


if __name__ == "__main__":
    main()

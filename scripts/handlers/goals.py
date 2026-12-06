"""
Goal / cycle management handlers.
Extracted from api_helpers.py to reduce file size.
"""

import re
import random
from datetime import datetime
from goal_tracker import (
    TW_TZ,
    get_cycle_info,
    get_goals,
    get_checkin_stats,
    get_checkin_log,
    get_completed_goals,
    is_goal_completed,
    set_goals,
    add_checkin,
    get_streak,
    get_last_cycle_id,
    build_summary_text,
    get_next_cycle_id,
    get_next_cycle_start,
    get_today_checkins,
    get_memories,
    SheetsUnavailable,
    _checkin_matches_goal,
    _goal_checked_days,
    _split_goals,
)
from utils import call_gemini
from config import MEMBERS


def handle_suggest_goals(member, text):
    topic = re.sub(r'^幫我想目標\s*', '', text).strip()
    cycle_id, day, total = get_cycle_info()
    current = get_goals(cycle_id).get(member, [])
    memories = get_memories(days=7)

    context_parts = []
    if current:
        context_parts.append(f"{member} 目前設的目標：{' / '.join(current)}")
    if topic:
        context_parts.append(f"方向偏好：{topic}")
    if memories:
        context_parts.append("群組最近狀況：" + "；".join(c[:80] for _, c in memories[-3:]))
    context = "\n".join(context_parts)

    result = call_gemini(
        f"請幫{member}想 3-5 個適合十天週期的個人目標。\n"
        f"{context}\n\n"
        "要求：具體可執行、適合每天打卡確認、有挑戰性但不過分。\n"
        "例如：每天走 6000 步、每天背 5 個單字、每天記帳、每天做 10 分鐘伸展\n"
        "格式：每行一個目標加 emoji，結尾附一行提醒如何設定。"
    )
    suffix = "\n\n💡 設定指令：設目標：目標1 / 目標2 / 目標3"
    return (result or "建議：\n💧 每天喝 2000ml 水\n🚶 每天走 6000 步\n📚 每天讀 20 分鐘書") + suffix


# 讀不到試算表時的回覆：不能講成「還沒有人設目標／打卡」
_SHEETS_DOWN_MSG = (
    "⚠️ 現在讀不到試算表，不是沒有資料。\n"
    "等一下再試一次；還是不行就跟管理員說。"
)


def handle_last_cycle():
    last_id = get_last_cycle_id()
    try:
        return build_summary_text(last_id)
    except SheetsUnavailable:
        return _SHEETS_DOWN_MSG


def parse_goals(text_after_prefix):
    text = re.sub(r'^\d+[.、]\s*', '', text_after_prefix.strip(), flags=re.MULTILINE)
    # 目標裡的網址不能被「/」切成好幾個目標
    parts = _split_goals(text, r'[\n/、；;]+')
    return [p.strip() for p in parts if p.strip()][:5]


def handle_set_goals(member, text):
    after = re.sub(r'^設目標[：:\s]*', '', text).strip()
    if not after:
        return "目標內容不能空白！\n格式：設目標：目標1 / 目標2 / 目標3"

    goals = parse_goals(after)
    if not goals:
        return "沒讀到目標，試試：設目標：目標1 / 目標2 / 目標3"

    cycle_id, day, total = get_cycle_info()
    goals_preview = "\n".join(f"  {i+1}. {g}" for i, g in enumerate(goals))

    # 同步寫入才知道成功與否。之前用背景執行緒又不看結果，
    # 導致寫入失敗也照回「設定完成」，使用者以為設好了其實沒有。
    if day >= total:
        # 最後一天：存到下一週期
        next_id = get_next_cycle_id()
        next_start = get_next_cycle_start()
        ok = set_goals(member, goals, next_id)
        if not ok:
            return _set_goals_failed()
        return (
            f"✅ {member} 的下輪目標設定完成！\n\n"
            f"{goals_preview}\n\n"
            f"📅 {next_start} 週期開始生效 🎯"
        )

    ok = set_goals(member, goals)
    if not ok:
        return _set_goals_failed()
    return (
        f"✅ {member} 的十日目標設定完成！\n\n"
        f"{goals_preview}\n\n"
        f"📅 現在第 {day}/{total} 天，加油！💪"
    )


def _set_goals_failed():
    """寫入失敗時給出可行動的訊息，不要假裝成功。"""
    try:
        from goal_tracker import _get_token, GoogleAuthError
        _get_token()
    except GoogleAuthError as e:
        return (
            "⚠️ 目標沒存進去：Google 認證過期了\n"
            "請聯繫管理員更新 GOOGLE_REFRESH_TOKEN 🔑\n"
            f"（{str(e)[:80]}）"
        )
    except Exception:
        pass
    return (
        "⚠️ 目標沒存進去，剛剛寫入試算表失敗 😢\n"
        "等一下再試一次；還是不行就跟管理員說。"
    )


def handle_checkin(member, text, user_goals=None):
    # 沒設目標不能打卡
    if not user_goals:
        # 先檢查是不是 Google Auth 過期導致讀不到目標
        try:
            from goal_tracker import _get_token, GoogleAuthError
            _get_token()
        except GoogleAuthError as e:
            return (
                "⚠️ 打卡失敗：Google 認證已過期！\n"
                "請聯繫管理員更新 GOOGLE_REFRESH_TOKEN 🔑\n"
                f"（錯誤：{str(e)[:80]}）"
            )
        except Exception:
            pass  # 其他錯誤忽略，繼續顯示正常提示
        # 診斷：直接讀 Sheets 原始資料，繞過快取和异常捕獲
        try:
            from goal_tracker import _get_token, _sheets_get, get_cycle_info, GOAL_SHEET_ID, _same_day
            cid, day, total = get_cycle_info()
            tok = _get_token()
            raw_rows = _sheets_get(tok, "目標!A:C")
            raw_owners = [r[1] for r in raw_rows[1:] if len(r) >= 3 and _same_day(r[0], cid)]
            sheet_ok = f"{len(raw_owners)} 人"
        except Exception:
            # 讀不到目標是讀取失敗，不是沒設目標
            return (
                "⚠️ 打卡沒成功：現在讀不到試算表，不是你沒設目標。\n"
                "等一下再打一次；還是不行就跟管理員說。"
            )
        if member in raw_owners:
            # 試算表裡其實有目標（前一次讀取剛好失敗，或這個行程的快取還是舊的）：
            # 丟掉快取重讀，照常打卡，不要回「你還沒設目標」
            from goal_tracker import _goals_cache
            _goals_cache.pop(cid, None)
            user_goals = get_goals(cid).get(member)
            if not user_goals:
                return "⚠️ 剛剛讀目標時試算表沒回應，這次打卡沒記到。請再打一次卡 🙏"
        else:
            return (
                f"你還沒設目標喔！先輸入「設目標：目標1 / 目標2」才能打卡 💪\n"
                f"\n🔍 診斷：我把你認成「{member}」\n"
                f"📋 Sheets 目標（週期 {cid}）：{', '.join(raw_owners) if raw_owners else sheet_ok}\n"
                f"\n如果名字對不上，請檢查「暱稱」或重新設目標 😊"
            )

    content = re.sub(r'^打卡\s*', '', text).strip() or "打卡"
    day, total = add_checkin(member, content)
    if day == -1:
        return (
            "⚠️ 打卡失敗：Google 認證已過期！\n"
            "請聯繫管理員更新 GOOGLE_REFRESH_TOKEN 🔑"
        )
    if day == 0:
        return "打卡失敗 😢 等一下再試試？"

    # 判斷這次打卡對應哪個目標，並計算該目標的進度
    log = get_checkin_log()
    member_log = log.get(member, {})

    matched_goal = None
    for g in user_goals:
        if _checkin_matches_goal(content, g):
            matched_goal = g
            break

    if matched_goal:
        # 配對與算天數用同一個函式，這次打卡才會算進去
        checked_days = _goal_checked_days(member_log, matched_goal, user_goals)
        # 計算該目標的連續天數
        streak = 0
        for d in range(day, 0, -1):
            if d in checked_days:
                streak += 1
            else:
                break
    else:
        stats = get_checkin_stats()
        checked_days = set(stats.get(member, []))
        streak = get_streak(member)

    streak_msg = ""
    if streak >= 7:
        streak_msg = f"🔥🔥 連續 {streak} 天！神人！"
    elif streak >= 5:
        streak_msg = f"🔥 連續 {streak} 天！太厲害了！"
    elif streak >= 3:
        streak_msg = f"🔥 連續 {streak} 天！繼續衝！"
    elif streak == 2:
        streak_msg = "連兩天了！保持！"

    goals_str = " / ".join(user_goals[:3])
    enc = call_gemini(
        f"有人叫{member}，他的十日目標是：{goals_str}。\n"
        f"今天他打卡說：「{content}」（第{day}/{total}天）\n"
        f"請給一句輕鬆真誠的鼓勵，提到他的目標，台灣年輕人語氣，不超過 2 句。"
    )
    if not enc:
        enc = random.choice(["太棒了！繼續保持！", "你最行！衝衝衝！", "很好！繼續！"])

    # 進度條：只顯示當前打卡目標的完成天數
    bar = "".join("🟩" if d in checked_days else "⬜" for d in range(1, total + 1))
    checked_count = len(checked_days)
    parts = [f"✅ {member} 打卡成功！", f"📝 {content}", bar, f"第 {day}/{total} 天 | 共 {checked_count} 天｜{enc}"]
    if streak_msg:
        parts.append(streak_msg)
    return "\n".join(parts)


def _goal_keyword(goal: str) -> str:
    """Extract core keyword from goal like '每天duolingo' → 'duolingo'."""
    key = re.sub(r'^每天\s*', '', goal).strip()
    key = re.sub(r'一件東西$|一次$|一下$|一個$', '', key).strip()
    return key or goal


def _goal_days(log: dict, goal: str, total: int, all_goals=None) -> int:
    """Count days that count toward this goal (same matching as goal_tracker)."""
    return len(_goal_checked_days(log, goal, all_goals))


def handle_view_goals():
    cycle_id, day, total = get_cycle_info()
    try:
        goals = get_goals(cycle_id, strict=True)
        stats = get_checkin_stats(cycle_id, strict=True)
    except SheetsUnavailable:
        return _SHEETS_DOWN_MSG

    if not goals and not stats:
        return (
            f"本週期（第 {day}/{total} 天）還沒有人設目標！\n\n"
            f"輸入：設目標：目標1 / 目標2 / 目標3\n"
            f"可設 3–5 個目標"
        )

    try:
        log = get_checkin_log(cycle_id, strict=True)
    except SheetsUnavailable:
        return _SHEETS_DOWN_MSG
    completed = get_completed_goals(cycle_id)
    lines = [f"🎯 本週期目標（第 {day}/{total} 天）\n"]
    all_members = sorted(set(list(goals.keys()) + list(stats.keys())))
    for member in all_members:
        member_goals = goals.get(member, [])
        member_log = log.get(member, {})
        lines.append(f"👤 {member}")
        if member_goals:
            for g in member_goals:
                kw = _goal_keyword(g)
                if is_goal_completed(member, g, completed):
                    lines.append(f"  ✅ {kw}｜已完成")
                else:
                    cnt = _goal_days(member_log, g, total, member_goals)
                    bar = "🟩" * cnt + "⬜" * max(0, total - cnt)
                    lines.append(f"  {kw}｜{bar} {cnt}/{total}")
        else:
            checked = set(stats.get(member, []))
            bar = "".join("🟩" if d in checked else "⬜" for d in range(1, total + 1))
            lines.append(f"  打卡｜{bar} {len(checked)}/{total}")
        lines.append("")
    return "\n".join(lines).strip()


def handle_cycle_progress():
    cycle_id, day, total = get_cycle_info()
    try:
        stats = get_checkin_stats(cycle_id, strict=True)
    except SheetsUnavailable:
        return _SHEETS_DOWN_MSG
    lines = [f"📅 十日週期第 {day}/{total} 天\n"]
    if stats:
        for member, days in sorted(stats.items()):
            checked = set(days)
            bar = "".join("🟩" if d in checked else "⬜" for d in range(1, total + 1))
            lines.append(f"{member}：{bar} {len(days)}/{total}")
    else:
        lines.append("還沒有人打卡 😶")
    return "\n".join(lines)


def handle_today_checkins():
    cycle_id, day, total = get_cycle_info()
    try:
        checkins = get_today_checkins(cycle_id, strict=True)
        goals = get_goals(cycle_id, strict=True)
    except SheetsUnavailable:
        return _SHEETS_DOWN_MSG
    if not checkins:
        return f"今天（第 {day} 天）還沒有人打卡！快去打卡 💪"
    lines = [f"📋 今日打卡（第 {day}/{total} 天）\n"]
    for member, content in checkins.items():
        lines.append(f"✅ {member}：{content}")
    # Check who hasn't checked in (include all members with goals)
    missing = [m for m in goals if m not in checkins]
    if missing:
        lines.append(f"\n還沒打卡：{' / '.join(missing)} 快去！")
    return "\n".join(lines)

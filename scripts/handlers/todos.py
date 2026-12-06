"""
Todo / reminder management handlers.
Extracted from api_helpers.py.
"""

import re
from datetime import datetime, timedelta
from goal_tracker import TW_TZ, add_todo, get_todos, complete_todo_by_content


class ReminderDatePassed(ValueError):
    """日期看得懂，但已經過了（例如週三說「這週一」）。"""


class ReminderNoLeapDay(ValueError):
    """2/29 落在平年。args[0] 是那一年。"""


_WEEKDAY_NUM = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_WEEKDAY_WORD = r'(?:下下|下|這|本)?(?:週|周|星期|禮拜)[一二三四五六日天]'
_DATE_WORD = rf'大後天|今天|明天|後天|明日|{_WEEKDAY_WORD}'
_DATE_HINT = "支援：今天/明天/後天/大後天/週五/這週五/下週五/下下週五/6月5日/6/5"


def _parse_reminder_date(s: str, now: datetime | None = None) -> str | None:
    """回傳 YYYY-MM-DD（goal_tracker 用字串比較日期，格式不能變）。

    星期規則：單說「週五」= 今天起最近的週五（今天就是週五則算今天）；
    「這週五」= 本週（週一到週日）的週五，已過則丟 ReminderDatePassed；
    「下週五」= 下一週的週五；「下下週五」= 再下一週。
    """
    today = (now or datetime.now(TW_TZ)).date()
    if s in ["今天"]:
        return today.strftime("%Y-%m-%d")
    if s in ["明天", "明日"]:
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")
    if s in ["後天"]:
        return (today + timedelta(days=2)).strftime("%Y-%m-%d")
    if s in ["大後天"]:
        return (today + timedelta(days=3)).strftime("%Y-%m-%d")
    m = re.match(r'^(下下|下|這|本|)(?:週|周|星期|禮拜)([一二三四五六日天])$', s)
    if m:
        prefix, target = m.group(1), _WEEKDAY_NUM[m.group(2)]
        monday = today - timedelta(days=today.weekday())
        if prefix == "":
            t = today + timedelta(days=(target - today.weekday()) % 7)
        elif prefix in ("這", "本"):
            t = monday + timedelta(days=target)
            if t < today:
                raise ReminderDatePassed(s)
        elif prefix == "下":
            t = monday + timedelta(days=7 + target)
        else:
            t = monday + timedelta(days=14 + target)
        return t.strftime("%Y-%m-%d")
    m = re.match(r'^(\d{1,2})[/月](\d{1,2})日?$', s)
    if m:
        try:
            from datetime import date as _d
            mo, dy = int(m.group(1)), int(m.group(2))
            t = _d(today.year, mo, dy)
            if t < today:
                t = _d(today.year + 1, mo, dy)
            return t.strftime("%Y-%m-%d")
        except ValueError:
            if (mo, dy) == (2, 29):
                # 下一個二月所在的年份有 2/29 就記那天（2027 年底記 → 2028-02-29），沒有才說明
                feb_year = today.year if today.month <= 2 else today.year + 1
                try:
                    return _d(feb_year, 2, 29).strftime("%Y-%m-%d")
                except ValueError:
                    raise ReminderNoLeapDay(feb_year)
            return None
    return None


_TIME_EXPR = r'(?:今晚|今天晚上|晚上|早上|上午|下午|中午|凌晨|傍晚)(?:\d+|[零一二三四五六七八九十百]+)點\S*'


_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_int(t: str) -> int | None:
    if t.isdigit():
        return int(t)
    if t == "十":
        return 10
    if "十" in t:
        left, _, right = t.partition("十")
        tens = _CN_DIGIT.get(left, 1) if left else 1
        ones = _CN_DIGIT.get(right, 0) if right else 0
        return tens * 10 + ones
    return _CN_DIGIT.get(t)


def _time_passed_today(time_text: str, now: datetime) -> bool:
    """「晚上九點半」這類只有時段的提醒，今天這個時間是否已過。看不懂就當沒過。"""
    m = re.match(r'^(今晚|今天晚上|晚上|早上|上午|下午|中午|凌晨|傍晚)'
                 r'(\d+|[零一二三四五六七八九十百兩]+)點(半|\d+分?|[零一二三四五六七八九十]+分)?', time_text)
    if not m:
        return False
    hour = _cn_int(m.group(2))
    if hour is None or hour > 24:
        return False
    minute = 0
    if m.group(3):
        minute = 30 if m.group(3) == "半" else _cn_int(m.group(3).rstrip("分")) or 0
    word = m.group(1)
    if word in ("凌晨", "早上", "上午"):
        hour = 0 if hour == 12 else hour
    elif word == "中午":
        hour = hour + 12 if hour < 11 else hour
    elif hour < 12:
        hour += 12
    elif hour == 12 and word != "下午":
        hour = 0
    return (hour % 24, minute) < (now.hour, now.minute)


def _extract_reminder_ex(text: str) -> tuple | None:
    """同 _extract_reminder，另外多回傳一個旗標：True = 只給了時段、沒給日期。"""
    # Pattern 1: 提醒我 明天 交報告 / 提醒我明天交報告 / 提醒 我 明天 交報告（「我」是傳訊息的人）
    # re.DOTALL：提醒內容可以有多行，不加的話只會留下第一行
    m = re.match(rf'^提醒\s*我\s*({_DATE_WORD})\s*(.*)', text, re.DOTALL)
    if m:
        return (None, m.group(1), m.group(2).strip(), False)
    m = re.match(r'^提醒\s*我\s*(\d{1,2}[/月]\d{1,2}日?)\s*(.*)', text, re.DOTALL)
    if m:
        return (None, m.group(1), m.group(2).strip(), False)
    # Pattern 1b: 提醒我 晚上九點半 做事 → 今天
    m = re.match(rf'^提醒\s*我\s*({_TIME_EXPR})\s*(.*)', text, re.DOTALL)
    if m:
        content = f"{m.group(1)} {m.group(2)}".strip()
        return (None, "今天", content, True)
    # Pattern 2: 提醒 太后 明天 交報告 / 提醒太后明天交報告
    m = re.match(rf'^提醒\s*(\S+?)\s*({_DATE_WORD})\s*(.*)', text, re.DOTALL)
    if m:
        return (m.group(1), m.group(2), m.group(3).strip(), False)
    m = re.match(r'^提醒\s*(\S+?)\s*(\d{1,2}[/月]\d{1,2}日?)\s*(.*)', text, re.DOTALL)
    if m:
        return (m.group(1), m.group(2), m.group(3).strip(), False)
    # Pattern 2b: 提醒 爸爸 晚上九點半 做事 → 今天
    m = re.match(rf'^提醒\s*(\S+?)\s*({_TIME_EXPR})\s*(.*)', text, re.DOTALL)
    if m:
        content = f"{m.group(2)} {m.group(3)}".strip()
        return (m.group(1), "今天", content, True)
    return None


def is_unspaced_reminder(text: str) -> bool:
    """「提醒太后明天買菜」：提醒後面直接接群組成員（config.MEMBERS）再接日期或時段。
    對象只認成員：「提醒大家明天…」「提醒一下明天…」「提醒媽媽明天回診」可能是聊天，不記。
    「提醒我…」「提醒 xx…」本來就會進提醒，這裡回 False。"""
    if not text.startswith("提醒") or re.match(r'^提醒(我|\s)', text):
        return False
    try:
        from config import MEMBERS
    except Exception:
        return False
    for name in MEMBERS:
        if text.startswith("提醒" + name) and re.match(
                rf'^\s*(?:{_DATE_WORD}|\d{{1,2}}[/月]\d{{1,2}}日?|{_TIME_EXPR})',
                text[2 + len(name):]):
            parsed = _extract_reminder_ex(text)
            if not parsed or parsed[0] != name:
                return False
            content = parsed[2]
            # 問句、天氣（原本會回天氣）、整句只是短的稱讚／陳述（「今天辛苦了」「明天是星期六」）不是要記的事；
            # 只擋短句：「明天是媽媽生日要買蛋糕」「明天好市多採買」「明天真的要繳費了」是真的提醒
            if (not content or re.search(r'[嗎呢?？][\s!！~～。.]*$', content)
                    or any(k in content for k in _UNSPACED_WEATHER_WORDS)
                    or re.fullmatch(r'(?:是|很|好(?!好)|辛苦|真|有夠|不錯)\S{0,3}[了啦耶喔！!～~。]*', content)):
                return False
            return True
    return False


# 跟 commands.py 天氣分支的關鍵字同一組：含這些字的照舊交給天氣
_UNSPACED_WEATHER_WORDS = ("天氣", "下雨", "帶傘", "氣溫", "溫度", "適合出門", "出門嗎")


def _extract_reminder(text: str) -> tuple | None:
    """Parse reminder text, supporting with or without spaces."""
    r = _extract_reminder_ex(text)
    return r[:3] if r else None


def handle_add_todo(member: str, text: str, private: bool = False) -> str:
    parsed = _extract_reminder_ex(text)
    if not parsed:
        return f"格式：提醒 [人名] [日期] [事項]\n或：提醒我 明天 要做XXX\n日期{_DATE_HINT}"
    target, date_s, content, time_only = parsed
    if target is None:
        target = member or "你"
    if not content.strip():
        return "請加上提醒內容！\n例：提醒我明天 交報告"

    now = datetime.now(TW_TZ)
    # 只說「凌晨三點」而今天這個時間已過 → 記成明天（內容仍保留原時間字樣）
    if time_only and _time_passed_today(content, now):
        date_s = "明天"
    try:
        date_str = _parse_reminder_date(date_s, now)
    except ReminderDatePassed:
        return f"「{date_s}」已經過了，要不要改成下週或指定日期？\n{_DATE_HINT}"
    except ReminderNoLeapDay as e:
        return f"{e.args[0]}年沒有 2/29（不是閏年），這筆提醒沒有記下 🙏\n要不要改成 2/28 或 3/1？"
    if not date_str:
        return f"看不懂日期「{date_s}」\n{_DATE_HINT}"

    ok = add_todo(target, date_str, content, member or "")
    if not ok:
        return "記錄失敗，等一下再試 😢"
    date_display = date_str[5:].replace("-", "/")
    by_str = f"（{member} 幫你記的）" if target != member and member else ""
    reply = f"✅ 已幫 {target} 記下！\n📅 {date_display}：{content}{by_str}\n前一天晚上和當天都會提醒 🔔"
    if private:
        # 提醒一律推到家庭群組（待辦表沒有來源欄位）：私訊記的要讓本人當下就知道會公開
        first_line = content.strip().split("\n")[0].strip()
        reply += f"\n⚠️ 提醒會發在家庭群組，大家都看得到；不想公開請傳「完成待辦 {first_line}」移除"
    return reply


def handle_view_todos() -> str:
    todos = get_todos(status="待辦")
    if not todos:
        return "🎉 目前沒有待辦事項！"
    today = datetime.now(TW_TZ).strftime("%Y-%m-%d")
    lines = ["📋 待辦事項：\n"]
    for t in sorted(todos, key=lambda x: x["date"]):
        date_display = t["date"][5:].replace("-", "/")
        overdue = " ⚠️ 逾期" if t["date"] < today else ""
        by = f"（{t['created_by']} 記的）" if t['created_by'] and t['created_by'] != t['member'] else ""
        lines.append(f"• {t['member']}｜{date_display} {t['content']}{overdue}{by}")
    return "\n".join(lines)


def handle_complete_todo(member: str, text: str) -> str | None:
    content = re.sub(r'^完成待辦\s*', '', text).strip()
    if not content:
        return None
    result = complete_todo_by_content(member, content)
    if not result and member:
        # 「提醒 爸爸 明天 交報告」：對象不是任何人的暱稱時，沒有人的待辦清單裡有這筆。
        # 讓記下這筆的人也能完成它（只找自己幫別人記的，不會動到其他成員自己的待辦）。
        mine = next(
            (t for t in get_todos(status="待辦")
             if t.get("created_by") == member and t.get("member") != member
             and (content in t["content"] or t["content"] in content)),
            None,
        )
        if mine:
            result = complete_todo_by_content(mine["member"], mine["content"])
    if result:
        return f"✅ 完成！「{result['content']}」從待辦清單移除 🎉"
    return f"找不到「{content}」在你的待辦裡"

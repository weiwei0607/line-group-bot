"""
Tick-driven scheduler core.

排程不再依賴 cron 準時觸發：任何「tick」來源（LINE webhook、/cron/tick、GitHub keep-alive、
APScheduler）呼叫進來時，在台北時間窗口內、且今天還沒做過的工作就執行一次。
真正防重複的是各 job 模組在 Google Sheets 的 `<job>_last_run` 標記；
這裡的記憶體快取只是讓已完成的工作不再花成本。

run_due 回傳每個 job 的狀態：
  "ran" | "already" | "skipped" | "failed" | "not_due" | "backoff" | "busy"
- "busy"：另一個執行緒正在 run_due，這次呼叫不等待，所有 job 都回 "busy"。
- 今天已失敗 MAX_ATTEMPTS 次的 job 回 "failed"，不再呼叫。
"""

import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

try:
    from zoneinfo import ZoneInfo
    TW_TZ = ZoneInfo("Asia/Taipei")
except Exception:  # 沒有 tzdata 時退回固定 +8（台灣無夏令時間）
    TW_TZ = timezone(timedelta(hours=8))

logger = logging.getLogger("scheduler_core")

MAX_ATTEMPTS = 3
RETRY_INTERVAL = timedelta(minutes=10)
TICK_THROTTLE_SECONDS = 60.0
DONE_KV_TTL_SECONDS = 36 * 3600


@dataclass(frozen=True)
class Job:
    name: str
    weekday: int | None  # None = 每天；否則 Monday=0 … Sunday=6
    start: str  # "HH:MM" 台北時間，start <= now < end 為到期
    end: str
    runner: Callable[[], str]


# runner 內才 import job 模組：import scheduler_core 不能牽動 job 腳本或網路
def _run_goal_reminder() -> str:
    import goal_reminder
    return goal_reminder.run()


def _run_silence_check() -> str:
    import silence_check
    return silence_check.run()


def _run_weekly_review() -> str:
    import weekly_review
    return weekly_review.run()


def _run_weekly_quiz() -> str:
    import weekly_quiz
    return weekly_quiz.run()


def _run_weekly_homework() -> str:
    import weekly_homework
    return weekly_homework.run()


JOBS: list[Job] = [
    Job("goal_reminder", None, "21:00", "23:30", _run_goal_reminder),
    Job("silence_check", None, "12:00", "20:00", _run_silence_check),
    Job("weekly_review", 6, "20:00", "23:30", _run_weekly_review),
    Job("weekly_quiz", 6, "10:00", "20:00", _run_weekly_quiz),
    Job("weekly_homework", 0, "09:00", "20:00", _run_weekly_homework),
]

_RESULT_MAP = {"sent": "ran", "already": "already", "skipped": "skipped"}

_run_lock = threading.Lock()  # 全域鎖：同一個 job 不可能同時跑兩次
_state_lock = threading.Lock()  # 保護下面的記憶體狀態
_state: dict = {}
_tick_lock = threading.Lock()
_last_tick_monotonic: float | None = None
_tick_thread: threading.Thread | None = None


def enabled() -> bool:
    return os.environ.get("DISABLE_TICK_SCHEDULER", "") != "1"


def _now() -> datetime:
    return datetime.now(TW_TZ)


def _monotonic() -> float:
    return time.monotonic()


def _to_taipei(now: datetime | None) -> datetime:
    if now is None:
        return _now()
    if now.tzinfo is None:
        return now.replace(tzinfo=TW_TZ)
    return now.astimezone(TW_TZ)


def _hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def _is_due(job: Job, now_tw: datetime) -> bool:
    if job.weekday is not None and now_tw.weekday() != job.weekday:
        return False
    cur = (now_tw.hour, now_tw.minute)
    return _hm(job.start) <= cur < _hm(job.end)


def due_jobs(now: datetime | None = None) -> list[Job]:
    now_tw = _to_taipei(now)
    return [j for j in JOBS if _is_due(j, now_tw)]


def _day_state(now_tw: datetime) -> dict:
    """呼叫端須持有 _state_lock。台北日期換了就整份重置（午夜歸零）。"""
    today = now_tw.date()
    if _state.get("date") != today:
        _state.clear()
        _state.update(date=today, done={}, attempts={}, last_attempt={}, alerted=set(),
                      kv_checked=set())
    return _state


def _reset_state() -> None:
    """測試用：清掉記憶體狀態與節流。"""
    global _last_tick_monotonic, _tick_thread
    with _state_lock:
        _state.clear()
    with _tick_lock:
        _last_tick_monotonic = None
        _tick_thread = None


def _precheck(job: Job, now_tw: datetime) -> str | None:
    """回傳不需呼叫 runner 的狀態；None 表示該執行。呼叫端須持有 _state_lock。"""
    if not _is_due(job, now_tw):
        return "not_due"
    st = _day_state(now_tw)
    if job.name in st["done"]:
        return "already"
    # 重啟後記憶體是空的：每個 job 每天只查一次本地 KV，防止 Sheets 標記沒寫成時重送
    if job.name not in st["kv_checked"]:
        st["kv_checked"].add(job.name)
        if _kv_done_get(job.name, now_tw):
            st["done"][job.name] = "already"
            return "already"
    attempts = st["attempts"].get(job.name, 0)
    if attempts >= MAX_ATTEMPTS:
        return "failed"
    last = st["last_attempt"].get(job.name)
    if last is not None and now_tw - last < RETRY_INTERVAL:
        return "backoff"
    return None


def _done_key(job_name: str, now_tw: datetime) -> str:
    return f"sched_done:{job_name}:{now_tw.date().isoformat()}"


def _kv_done_get(job_name: str, now_tw: datetime) -> bool:
    try:
        import state
        return bool(state.kv_get(_done_key(job_name, now_tw)))
    except BaseException as e:  # KV 掛了排程照常運作
        logger.warning("scheduler kv read failed for %s: %s", job_name, type(e).__name__)
        return False


def _kv_done_set(job_name: str, now_tw: datetime, status: str) -> None:
    try:
        import state
        state.kv_set(_done_key(job_name, now_tw), status, ttl_seconds=DONE_KV_TTL_SECONDS)
    except BaseException as e:
        logger.warning("scheduler kv write failed for %s: %s", job_name, type(e).__name__)


def _alert(job_name: str, attempts: int, exc: BaseException, give_up: bool = False) -> None:
    # 只帶 job 名稱、次數、例外類別：例外字串可能含 URL 或金鑰
    if give_up:
        msg = (
            f"今天的 {job_name} 試了 {attempts} 次仍未送出，今天不再重試"
            f"（最後一次 {type(exc).__name__}）"
        )
    else:
        msg = (
            f"排程工作 {job_name} 執行失敗（第 {attempts}/{MAX_ATTEMPTS} 次，"
            f"{type(exc).__name__}）"
        )
    try:
        from utils import send_telegram_alert
        send_telegram_alert(msg)
    except BaseException:  # 告警失敗絕不往外拋
        logger.warning("scheduler alert failed for %s", job_name)


def _execute(job: Job, now_tw: datetime, source: str) -> str:
    t0 = time.perf_counter()
    exc: BaseException | None = None
    try:
        raw = job.runner()
        status = _RESULT_MAP.get(raw)
        if status is None:
            # 未知回傳值仍視為今天已處理，避免重複推播
            logger.warning("scheduler job=%s returned unexpected %r", job.name, raw)
            status = "skipped"
    except (Exception, SystemExit) as e:
        exc = e
        status = "failed"
    duration = time.perf_counter() - t0

    alert_attempts = None
    give_up = False
    with _state_lock:
        st = _day_state(now_tw)
        if status == "failed":
            n = st["attempts"].get(job.name, 0) + 1
            st["attempts"][job.name] = n
            st["last_attempt"][job.name] = now_tw
            # 每個 job 每天最多兩則：第一次失敗、最後放棄
            kind = "give_up" if n >= MAX_ATTEMPTS else "first"
            if (job.name, kind) not in st["alerted"]:
                st["alerted"].add((job.name, kind))
                alert_attempts = n
                give_up = kind == "give_up"
        else:
            st["done"][job.name] = status
    if status != "failed":
        _kv_done_set(job.name, now_tw, status)

    if exc is not None:
        logger.info(
            "scheduler job=%s source=%s status=%s duration=%.2fs error=%s",
            job.name, source, status, duration, type(exc).__name__,
        )
    else:
        logger.info(
            "scheduler job=%s source=%s status=%s duration=%.2fs",
            job.name, source, status, duration,
        )
    if alert_attempts is not None and exc is not None:
        _alert(job.name, alert_attempts, exc, give_up=give_up)
    return status


def run_due(now: datetime | None = None, source: str = "tick") -> dict[str, str]:
    """執行所有到期且今天未完成的工作。拿不到全域鎖時立即回傳全部 "busy"。

    DISABLE_TICK_SCHEDULER=1 時一律不執行（回傳全部 "disabled"）；
    要手動跑單一工作請用該工作的 workflow_dispatch。"""
    if not enabled():
        return {j.name: "disabled" for j in JOBS}
    if not _run_lock.acquire(blocking=False):
        return {j.name: "busy" for j in JOBS}
    try:
        now_tw = _to_taipei(now)
        with _state_lock:
            _day_state(now_tw)
        results: dict[str, str] = {}
        for job in JOBS:
            with _state_lock:
                pre = _precheck(job, now_tw)
            if pre is not None:
                results[job.name] = pre
                continue
            results[job.name] = _execute(job, now_tw, source)
        return results
    finally:
        _run_lock.release()


def _anything_runnable(now_tw: datetime) -> bool:
    with _state_lock:
        return any(_precheck(j, now_tw) is None for j in JOBS)


def _tick_worker(source: str) -> None:
    try:
        run_due(source=source)
    except BaseException:
        logger.exception("scheduler tick failed (source=%s)", source)


def maybe_tick_async(source: str) -> None:
    """非阻塞：有事要做才開一條 daemon thread 跑 run_due；每個程序 60 秒最多一次；絕不拋例外。"""
    global _last_tick_monotonic, _tick_thread
    try:
        if not enabled():
            return
        mono = _monotonic()
        with _tick_lock:
            if (_last_tick_monotonic is not None
                    and mono - _last_tick_monotonic < TICK_THROTTLE_SECONDS):
                return
            if _tick_thread is not None and _tick_thread.is_alive():
                return
            if not _anything_runnable(_now()):
                return
            _last_tick_monotonic = mono
            t = threading.Thread(
                target=_tick_worker, args=(source,), name="scheduler-tick", daemon=True
            )
            _tick_thread = t
            t.start()
    except BaseException:
        try:
            logger.warning("maybe_tick_async failed (source=%s)", source)
        except BaseException:
            pass

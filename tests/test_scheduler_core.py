"""scheduler_core：台北時間窗口、每日一次、重試／退避、告警、併發、節流、午夜換日。"""
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import scheduler_core as sc  # noqa: E402
import state  # noqa: E402  conftest 已把 STATE_DB_PATH 指到暫存目錄

TW = sc.TW_TZ


def tw(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TW)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    # 每個測試一個全新的 KV 資料庫，「今天已完成」紀錄不跨測試
    monkeypatch.setattr(state, "DB_PATH", str(tmp_path / "sched_state.db"))
    state._init()
    sc._reset_state()
    monkeypatch.delenv("DISABLE_TICK_SCHEDULER", raising=False)
    yield
    t = sc._tick_thread
    if t is not None:
        t.join(timeout=2)
    sc._reset_state()


def make_runners(monkeypatch, results=None):
    """把五個 job 的 runner 換成 Mock；results: name -> return value 或 exception。"""
    results = results or {}
    mocks = {}
    jobs = []
    for j in sc.JOBS:
        r = results.get(j.name, "sent")
        m = mock.Mock(side_effect=r) if isinstance(r, BaseException) or (
            isinstance(r, type) and issubclass(r, BaseException)) else mock.Mock(return_value=r)
        mocks[j.name] = m
        jobs.append(sc.Job(j.name, j.weekday, j.start, j.end, m))
    monkeypatch.setattr(sc, "JOBS", jobs)
    return mocks


def names(jobs):
    return {j.name for j in jobs}


# ---------- 窗口 ----------

# 2026-12-06 是星期日，12-07 星期一，12-08 星期二
@pytest.mark.parametrize("when, expected", [
    # goal_reminder 每天 21:00-23:30
    (tw(2026, 12, 8, 20, 59), set()),
    (tw(2026, 12, 8, 21, 0), {"goal_reminder"}),
    (tw(2026, 12, 8, 23, 29), {"goal_reminder"}),
    (tw(2026, 12, 8, 23, 30), set()),
    # silence_check 每天 12:00-20:00
    (tw(2026, 12, 8, 11, 59), set()),
    (tw(2026, 12, 8, 12, 0), {"silence_check"}),
    (tw(2026, 12, 8, 19, 59), {"silence_check"}),
    (tw(2026, 12, 8, 20, 0), set()),
    # weekly_quiz 週日 10:00-20:00
    (tw(2026, 12, 6, 9, 59), set()),
    (tw(2026, 12, 6, 10, 0), {"weekly_quiz"}),
    (tw(2026, 12, 6, 12, 0), {"weekly_quiz", "silence_check"}),
    (tw(2026, 12, 6, 19, 59), {"weekly_quiz", "silence_check"}),
    (tw(2026, 12, 5, 10, 0), set()),  # 週六
    # weekly_review 週日 20:00-23:30
    (tw(2026, 12, 6, 20, 0), {"weekly_review"}),
    (tw(2026, 12, 6, 21, 0), {"weekly_review", "goal_reminder"}),
    (tw(2026, 12, 6, 23, 30), set()),
    (tw(2026, 12, 7, 20, 0), set()),  # 週一
    # weekly_homework 週一 09:00-20:00
    (tw(2026, 12, 7, 8, 59), set()),
    (tw(2026, 12, 7, 9, 0), {"weekly_homework"}),
    (tw(2026, 12, 7, 19, 59), {"weekly_homework", "silence_check"}),
    (tw(2026, 12, 7, 20, 0), set()),
    (tw(2026, 12, 8, 9, 0), set()),  # 週二
])
def test_due_windows(when, expected):
    assert names(sc.due_jobs(when)) == expected


def test_utc_aware_converted_to_taipei():
    # 2026-12-06 13:00 UTC = 週日 21:00 台北
    now = datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc)
    assert names(sc.due_jobs(now)) == {"weekly_review", "goal_reminder"}
    # 2026-12-06 01:00 UTC = 週日 09:00 台北：UTC 也是週日但 quiz 未到
    assert names(sc.due_jobs(datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc))) == set()
    # 2026-12-06 16:30 UTC = 週一 00:30 台北：已非週日
    assert names(sc.due_jobs(datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc))) == set()
    # 2026-12-07 01:00 UTC = 週一 09:00 台北
    assert names(sc.due_jobs(datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc))) == {"weekly_homework"}


def test_naive_treated_as_taipei():
    assert names(sc.due_jobs(datetime(2026, 12, 6, 21, 0))) == {"weekly_review", "goal_reminder"}


def test_default_now_uses_clock(monkeypatch):
    monkeypatch.setattr(sc, "_now", lambda: tw(2026, 12, 7, 9, 30))
    assert names(sc.due_jobs()) == {"weekly_homework"}


def test_jobs_are_exactly_five():
    assert [j.name for j in sc.JOBS] == [
        "goal_reminder", "silence_check", "weekly_review", "weekly_quiz", "weekly_homework"]


def test_import_does_not_import_job_modules():
    for mod in ("goal_reminder", "silence_check", "weekly_review", "weekly_quiz", "weekly_homework"):
        # 只檢查 scheduler_core 自己沒在模組層 import（別的測試可能已載入）
        assert mod not in sc.__dict__


# ---------- run_due ----------

def test_run_due_once_per_day(monkeypatch):
    m = make_runners(monkeypatch)
    now = tw(2026, 12, 8, 21, 5)
    r1 = sc.run_due(now)
    assert r1["goal_reminder"] == "ran"
    assert r1["silence_check"] == "not_due"
    r2 = sc.run_due(now + timedelta(minutes=30))
    assert r2["goal_reminder"] == "already"
    assert m["goal_reminder"].call_count == 1
    assert m["silence_check"].call_count == 0


@pytest.mark.parametrize("ret, status", [("sent", "ran"), ("already", "already"), ("skipped", "skipped")])
def test_status_mapping_marks_done(monkeypatch, ret, status):
    m = make_runners(monkeypatch, {"goal_reminder": ret})
    now = tw(2026, 12, 8, 21, 0)
    assert sc.run_due(now)["goal_reminder"] == status
    sc.run_due(now + timedelta(minutes=20))
    assert m["goal_reminder"].call_count == 1


def test_restart_sheet_marker_already_no_alert_no_failure(monkeypatch):
    # 重啟後快取是空的，job 自己的 Sheets 標記回 "already"
    m = make_runners(monkeypatch, {"goal_reminder": "already"})
    alert = mock.Mock()
    monkeypatch.setattr(sc, "_alert", alert)
    now = tw(2026, 12, 8, 21, 0)
    assert sc.run_due(now)["goal_reminder"] == "already"
    alert.assert_not_called()
    assert sc._state["attempts"].get("goal_reminder", 0) == 0
    sc.run_due(now + timedelta(minutes=15))
    assert m["goal_reminder"].call_count == 1


def test_retry_backoff_and_cap(monkeypatch):
    m = make_runners(monkeypatch, {"goal_reminder": RuntimeError("boom")})
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    t = tw(2026, 12, 8, 21, 0)
    assert sc.run_due(t)["goal_reminder"] == "failed"
    assert sc.run_due(t + timedelta(minutes=9, seconds=59))["goal_reminder"] == "backoff"
    assert m["goal_reminder"].call_count == 1
    assert sc.run_due(t + timedelta(minutes=10))["goal_reminder"] == "failed"
    assert sc.run_due(t + timedelta(minutes=15))["goal_reminder"] == "backoff"
    assert sc.run_due(t + timedelta(minutes=20))["goal_reminder"] == "failed"
    assert m["goal_reminder"].call_count == 3
    # 上限到了：不再呼叫
    assert sc.run_due(t + timedelta(minutes=40))["goal_reminder"] == "failed"
    assert sc.run_due(t + timedelta(minutes=90))["goal_reminder"] == "failed"
    assert m["goal_reminder"].call_count == 3


def test_retry_then_success(monkeypatch):
    m = make_runners(monkeypatch)
    m["goal_reminder"].side_effect = [RuntimeError("x"), "sent"]
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    t = tw(2026, 12, 8, 21, 0)
    assert sc.run_due(t)["goal_reminder"] == "failed"
    assert sc.run_due(t + timedelta(minutes=11))["goal_reminder"] == "ran"
    assert sc.run_due(t + timedelta(minutes=30))["goal_reminder"] == "already"
    assert m["goal_reminder"].call_count == 2


def test_system_exit_counts_as_failure(monkeypatch):
    make_runners(monkeypatch, {"silence_check": SystemExit(1)})
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    assert sc.run_due(tw(2026, 12, 8, 12, 0))["silence_check"] == "failed"
    assert sc._state["attempts"]["silence_check"] == 1


def test_alert_once_per_day_and_sanitized(monkeypatch):
    make_runners(monkeypatch, {"goal_reminder": ValueError("https://x.example/?key=SECRET123")})
    sent = []
    fake_utils = mock.Mock()
    fake_utils.send_telegram_alert = lambda msg: sent.append(msg)
    monkeypatch.setitem(sys.modules, "utils", fake_utils)
    t = tw(2026, 12, 8, 21, 0)
    sc.run_due(t)
    sc.run_due(t + timedelta(minutes=10))
    assert len(sent) == 1  # 第二次失敗不告警
    sc.run_due(t + timedelta(minutes=20))
    assert len(sent) == 2  # 第三次失敗：放棄告警
    for k in range(3, 10):
        sc.run_due(t + timedelta(minutes=10 * k))
    assert len(sent) == 2  # 每個 job 每天最多兩則
    assert "1/3" in sent[0]
    assert "3 次" in sent[1] and "不再重試" in sent[1]
    for msg in sent:
        assert "goal_reminder" in msg and "ValueError" in msg
        assert "SECRET123" not in msg and "http" not in msg
    # 隔天再失敗會再告警一次
    sc.run_due(tw(2026, 12, 9, 21, 0))
    assert len(sent) == 3


def test_alert_failure_does_not_propagate(monkeypatch):
    make_runners(monkeypatch, {"goal_reminder": RuntimeError("x")})
    fake_utils = mock.Mock()
    fake_utils.send_telegram_alert = mock.Mock(side_effect=RuntimeError("telegram down"))
    monkeypatch.setitem(sys.modules, "utils", fake_utils)
    assert sc.run_due(tw(2026, 12, 8, 21, 0))["goal_reminder"] == "failed"


def test_midnight_rollover(monkeypatch):
    m = make_runners(monkeypatch)
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    assert sc.run_due(tw(2026, 12, 8, 21, 0))["goal_reminder"] == "ran"
    assert sc.run_due(tw(2026, 12, 8, 23, 0))["goal_reminder"] == "already"
    # 隔天台北日期換了：快取歸零
    assert sc.run_due(tw(2026, 12, 9, 21, 0))["goal_reminder"] == "ran"
    assert m["goal_reminder"].call_count == 2
    # 失敗次數也隔日歸零
    m["silence_check"].side_effect = RuntimeError("x")
    for k in range(4):
        sc.run_due(tw(2026, 12, 9, 12, 0) + timedelta(minutes=10 * k))
    assert m["silence_check"].call_count == 3
    m["silence_check"].side_effect = None
    m["silence_check"].return_value = "sent"
    assert sc.run_due(tw(2026, 12, 10, 12, 0))["silence_check"] == "ran"


def test_midnight_utc_boundary_uses_taipei_day(monkeypatch):
    # 台北 12-08 23:00 跑過；UTC 仍是 12-08 的 16:10 = 台北 12-09 00:10 → 新的一天
    make_runners(monkeypatch)
    sc.run_due(tw(2026, 12, 8, 23, 0))
    sc.run_due(datetime(2026, 12, 8, 16, 10, tzinfo=timezone.utc))
    assert sc._state["date"].isoformat() == "2026-12-09"
    assert sc._state["done"] == {}


def test_concurrency_runner_called_once(monkeypatch):
    m = make_runners(monkeypatch)
    started = threading.Event()
    release = threading.Event()

    def slow():
        started.set()
        release.wait(2)
        return "sent"

    m["goal_reminder"].side_effect = slow
    now = tw(2026, 12, 8, 21, 0)
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(sc.run_due(now))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    started.wait(2)
    time.sleep(0.02)
    release.set()
    for t in threads:
        t.join(2)
    assert m["goal_reminder"].call_count == 1
    statuses = sorted(r["goal_reminder"] for r in results)
    assert len(statuses) == 8
    assert all(s in ("ran", "busy", "already") for s in statuses)
    assert statuses.count("ran") == 1


def test_busy_returns_all_jobs(monkeypatch):
    make_runners(monkeypatch)
    sc._run_lock.acquire()
    try:
        r = sc.run_due(tw(2026, 12, 8, 21, 0))
    finally:
        sc._run_lock.release()
    assert r == {j.name: "busy" for j in sc.JOBS}


# ---------- maybe_tick_async ----------

class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _setup_tick(monkeypatch, now):
    clock = _Clock()
    monkeypatch.setattr(sc, "_monotonic", clock)
    monkeypatch.setattr(sc, "_now", lambda: now)
    run_due = mock.Mock(wraps=sc.run_due)
    monkeypatch.setattr(sc, "run_due", run_due)
    return clock, run_due


def _join():
    t = sc._tick_thread
    if t is not None:
        t.join(2)


def test_tick_throttled_to_once_per_60s(monkeypatch):
    m = make_runners(monkeypatch, {"goal_reminder": RuntimeError("x")})
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    now_holder = {"now": tw(2026, 12, 8, 21, 0)}
    clock, run_due = _setup_tick(monkeypatch, None)
    monkeypatch.setattr(sc, "_now", lambda: now_holder["now"])

    sc.maybe_tick_async("webhook")
    _join()
    assert run_due.call_count == 1
    # 退避中 → 什麼都不該到期，就算節流已過也不開執行緒
    now_holder["now"] = tw(2026, 12, 8, 21, 5)
    clock.t += 61
    sc.maybe_tick_async("webhook")
    _join()
    assert run_due.call_count == 1
    # 退避結束但 60 秒節流內
    now_holder["now"] = tw(2026, 12, 8, 21, 11)
    clock.t += 30
    m["goal_reminder"].side_effect = None
    m["goal_reminder"].return_value = "sent"
    # 先把上一次 tick 時間設在 30 秒前
    sc._last_tick_monotonic = clock.t - 30
    sc.maybe_tick_async("webhook")
    _join()
    assert run_due.call_count == 1
    clock.t += 31
    sc.maybe_tick_async("webhook")
    _join()
    assert run_due.call_count == 2
    assert m["goal_reminder"].call_count == 2


def test_tick_many_calls_single_thread(monkeypatch):
    m = make_runners(monkeypatch)
    _, run_due = _setup_tick(monkeypatch, tw(2026, 12, 8, 21, 0))
    for _ in range(50):
        sc.maybe_tick_async("webhook")
    _join()
    assert run_due.call_count == 1
    assert m["goal_reminder"].call_count == 1
    assert sc._tick_thread.daemon


def test_tick_nothing_due_starts_no_thread(monkeypatch):
    make_runners(monkeypatch)
    _, run_due = _setup_tick(monkeypatch, tw(2026, 12, 8, 3, 0))
    with mock.patch.object(sc.threading, "Thread") as th:
        sc.maybe_tick_async("webhook")
    th.assert_not_called()
    run_due.assert_not_called()


def test_tick_done_today_starts_no_thread(monkeypatch):
    make_runners(monkeypatch)
    now = tw(2026, 12, 8, 21, 0)
    sc.run_due(now)
    _, run_due = _setup_tick(monkeypatch, now)
    with mock.patch.object(sc.threading, "Thread") as th:
        sc.maybe_tick_async("webhook")
    th.assert_not_called()


def test_tick_disabled(monkeypatch):
    make_runners(monkeypatch)
    _, run_due = _setup_tick(monkeypatch, tw(2026, 12, 8, 21, 0))
    monkeypatch.setenv("DISABLE_TICK_SCHEDULER", "1")
    assert sc.enabled() is False
    with mock.patch.object(sc.threading, "Thread") as th:
        sc.maybe_tick_async("webhook")
    th.assert_not_called()
    monkeypatch.setenv("DISABLE_TICK_SCHEDULER", "0")
    assert sc.enabled() is True


def test_tick_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("clock broken")
    monkeypatch.setattr(sc, "_now", boom)
    sc.maybe_tick_async("webhook")  # 不得拋例外
    make_runners(monkeypatch)
    monkeypatch.setattr(sc, "_now", lambda: tw(2026, 12, 8, 21, 0))
    monkeypatch.setattr(sc, "run_due", mock.Mock(side_effect=RuntimeError("x")))
    sc.maybe_tick_async("webhook")
    _join()


def test_log_line_per_run(monkeypatch, caplog):
    make_runners(monkeypatch)
    with caplog.at_level("INFO", logger="scheduler_core"):
        sc.run_due(tw(2026, 12, 8, 21, 0), source="cron_http")
    lines = [r.getMessage() for r in caplog.records if "job=goal_reminder" in r.getMessage()]
    assert len(lines) == 1
    assert "source=cron_http" in lines[0] and "status=ran" in lines[0] and "duration=" in lines[0]


def test_run_due_disabled_runs_nothing(monkeypatch):
    calls = make_runners(monkeypatch)
    monkeypatch.setenv("DISABLE_TICK_SCHEDULER", "1")
    out = sc.run_due(tw(2026, 12, 8, 21, 0), source="http")
    assert set(out.values()) == {"disabled"}
    for m in calls.values():
        m.assert_not_called()


# ---------- 本地 KV 的「今天已完成」紀錄（R1）、放棄告警（R3） ----------

@pytest.mark.parametrize("ret", ["sent", "already", "skipped"])
def test_restart_after_done_does_not_call_runner_again(monkeypatch, ret):
    # 模擬：送出成功但 Sheets 標記沒寫成，程序重啟（記憶體清空、KV 保留）
    m = make_runners(monkeypatch, {"goal_reminder": ret})
    t = tw(2026, 12, 8, 21, 0)
    sc.run_due(t)
    assert m["goal_reminder"].call_count == 1
    assert state.kv_get("sched_done:goal_reminder:2026-12-08")
    sc._reset_state()
    m["goal_reminder"].return_value = "sent"  # 若再被呼叫就會重送
    assert sc.run_due(t + timedelta(minutes=30))["goal_reminder"] == "already"
    assert m["goal_reminder"].call_count == 1


def test_failed_run_writes_no_kv_record(monkeypatch):
    make_runners(monkeypatch, {"goal_reminder": RuntimeError("x")})
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    sc.run_due(tw(2026, 12, 8, 21, 0))
    assert state.kv_get("sched_done:goal_reminder:2026-12-08") is None


def test_kv_read_once_per_job_per_day(monkeypatch):
    make_runners(monkeypatch, {"goal_reminder": RuntimeError("x")})
    monkeypatch.setattr(sc, "_alert", mock.Mock())
    get = mock.Mock(return_value=None)
    monkeypatch.setattr(state, "kv_get", get)
    t = tw(2026, 12, 8, 21, 0)
    for k in range(6):
        sc.run_due(t + timedelta(minutes=5 * k))
    keys = [c.args[0] for c in get.call_args_list]
    assert keys.count("sched_done:goal_reminder:2026-12-08") == 1


def test_kv_layer_raising_scheduler_still_runs(monkeypatch, caplog):
    m = make_runners(monkeypatch)
    monkeypatch.setattr(state, "kv_get", mock.Mock(side_effect=RuntimeError("db /secret/path")))
    monkeypatch.setattr(state, "kv_set", mock.Mock(side_effect=OSError("disk full")))
    t = tw(2026, 12, 8, 21, 0)
    with caplog.at_level("WARNING", logger="scheduler_core"):
        assert sc.run_due(t)["goal_reminder"] == "ran"
        assert sc.run_due(t + timedelta(minutes=20))["goal_reminder"] == "already"
    assert m["goal_reminder"].call_count == 1
    text = caplog.text
    assert "RuntimeError" in text and "OSError" in text
    assert "/secret/path" not in text and "disk full" not in text


def test_kv_import_failure_scheduler_still_runs(monkeypatch):
    m = make_runners(monkeypatch)
    monkeypatch.setitem(sys.modules, "state", None)  # import state 會丟 ImportError
    assert sc.run_due(tw(2026, 12, 8, 21, 0))["goal_reminder"] == "ran"
    assert m["goal_reminder"].call_count == 1


def test_yesterday_kv_record_does_not_block_today(monkeypatch):
    m = make_runners(monkeypatch)
    sc.run_due(tw(2026, 12, 8, 21, 0))
    sc._reset_state()
    assert sc.run_due(tw(2026, 12, 9, 21, 0))["goal_reminder"] == "ran"
    assert m["goal_reminder"].call_count == 2


def test_give_up_alert_only_after_third_failure(monkeypatch):
    make_runners(monkeypatch, {"silence_check": RuntimeError("x")})
    alert = mock.Mock()
    monkeypatch.setattr(sc, "_alert", alert)
    t = tw(2026, 12, 8, 12, 0)
    sc.run_due(t)
    assert alert.call_count == 1
    assert alert.call_args.kwargs.get("give_up") is False
    sc.run_due(t + timedelta(minutes=10))
    assert alert.call_count == 1
    sc.run_due(t + timedelta(minutes=20))
    assert alert.call_count == 2
    assert alert.call_args.kwargs.get("give_up") is True
    assert alert.call_args.args[:2] == ("silence_check", 3)
    for k in range(3, 20):
        sc.run_due(t + timedelta(minutes=10 * k))
    assert alert.call_count == 2


def test_no_give_up_alert_when_retry_succeeds(monkeypatch):
    m = make_runners(monkeypatch)
    m["goal_reminder"].side_effect = [RuntimeError("x"), RuntimeError("y"), "sent"]
    alert = mock.Mock()
    monkeypatch.setattr(sc, "_alert", alert)
    t = tw(2026, 12, 8, 21, 0)
    for k in range(5):
        sc.run_due(t + timedelta(minutes=10 * k))
    assert alert.call_count == 1
    assert m["goal_reminder"].call_count == 3

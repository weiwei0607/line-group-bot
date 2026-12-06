"""排程文件／workflow 的防呆測試：keep_alive 的新步驟、其他 workflow 不被動到、README 有寫清楚。"""
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"
KEEP = WF / "keep_alive.yml"
ORIG_CRON = "'4,9,14,19,24,29,34,39,44,49,54,59 * * * *'"
OTHERS = [
    "daily_summary", "evening_greeting", "goal_reminder", "line_group",
    "silence_check", "weekly_homework", "weekly_quiz", "weekly_review",
]


def test_keep_alive_keeps_schedule_and_dispatch():
    text = KEEP.read_text(encoding="utf-8")
    assert f"- cron: {ORIG_CRON}" in text
    assert "workflow_dispatch:" in text
    try:
        import yaml
    except ImportError:
        return
    data = yaml.safe_load(text)
    on = data.get(True, data.get("on"))
    assert on["schedule"] == [{"cron": ORIG_CRON.strip("'")}]
    assert "workflow_dispatch" in on


def test_keep_alive_calls_tick_with_secret_without_echo():
    text = KEEP.read_text(encoding="utf-8")
    assert "secrets.CRON_SECRET" in text
    assert "/cron/tick" in text
    assert "/ping" in text
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            continue
        if "echo" in s:
            assert "$CRON_SECRET" not in s and "${CRON_SECRET" not in s
    assert "-o /dev/null" in text  # 不印回應內容


@pytest.mark.parametrize("name", OTHERS)
def test_other_workflows_untouched(name):
    rel = f".github/workflows/{name}.yml"
    head = subprocess.run(
        ["git", "show", f"HEAD:{rel}"], cwd=ROOT, capture_output=True
    )
    if head.returncode != 0:
        pytest.skip("no git HEAD available")
    assert (ROOT / rel).read_bytes() == head.stdout


def test_readme_documents_scheduling():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "排程怎麼運作" in text
    for job in ("goal_reminder", "silence_check", "weekly_review",
                "weekly_quiz", "weekly_homework"):
        assert job in text
    for var in ("DISABLE_TICK_SCHEDULER", "CRON_SECRET"):
        assert var in text

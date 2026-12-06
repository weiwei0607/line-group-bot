"""pytest 啟動時先把測試環境和真實環境隔開。

寫在模組層而不是 fixture：state.py／tts_store.py／config.py 都在 import 時就讀環境變數，
而測試檔在收集階段就會 import 它們，fixture 來不及。conftest 會比同目錄的測試檔先載入。

- 清掉 TELEGRAM_*／LINE_*／GOOGLE_*：開發機或 CI 帶著真的憑證時，
  test_memory_store 的連續失敗測試會真的發 Telegram 告警。
  清掉之後，各測試檔自己的 `os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")` 才會生效。
- STATE_DB_PATH／TTS_DB_PATH 沒設（或是空字串）時指到這次執行專用的暫存目錄，
  不再共用 /tmp/_test_state.db；呼叫端有指定就照用。
"""
import atexit
import os
import shutil
import tempfile

# MEMORY_ 不是憑證，但開發機若設了非預設值，記憶相關測試的門檻會跟著變
_CREDENTIAL_PREFIXES = ("TELEGRAM_", "LINE_", "GOOGLE_", "MEMORY_")

for _key in [k for k in os.environ if k.startswith(_CREDENTIAL_PREFIXES)]:
    del os.environ[_key]

# 測試打 /callback、/ping 時不該在背景真的跑排程；要測排程的測試自己把它打開
os.environ.setdefault("DISABLE_TICK_SCHEDULER", "1")

_missing_db_vars = [k for k in ("STATE_DB_PATH", "TTS_DB_PATH") if not os.environ.get(k)]
if _missing_db_vars:
    _tmp_dir = tempfile.mkdtemp(prefix="line_group_bot_test_")
    atexit.register(shutil.rmtree, _tmp_dir, ignore_errors=True)
    for _key in _missing_db_vars:
        os.environ[_key] = os.path.join(_tmp_dir, _key.lower().replace("_path", "") + ".db")

# 👥 LINE 朋友群機器人「小棉襖」

![Bot Demo Placeholder](https://via.placeholder.com/800x400/020617/f5f5f4.png?text=LINE+Bot+Demo+Placeholder)

> 一個功能豐富的 LINE 群組機器人，整合 20+ 外部 API、Gemini AI、SQLite 狀態管理與語音合成，部署於 Render。從日文學習、星座運勢、天氣匯率到 AI 語音，涵蓋群組娛樂與生活助理的完整場景。

---

## ✨ 功能矩陣 (Commands Matrix)

| 類別 | 指令範例 | 說明 |
| --- | --- | --- |
| 🎯 **目標打卡** | `設目標：讀書`、`打卡` | 記錄與追蹤週期性目標進度 |
| 📌 **待辦提醒** | `提醒我 明天 買菜` | 自然語言定時提醒與待辦管理 |
| 🎲 **趣味互動** | `抽籤 A / B`、`今日運勢` | 決策工具、抽籤與星座運勢 |
| 🤖 **AI 助理** | `@小棉襖 [問題]`、`翻 日文` | Gemini 智能問答、多語言翻譯與改寫 |
| 🎵 **媒體娛樂** | `找歌 [歌名]`、`新聞` | 搜尋 YouTube 影片、音樂與即時新聞 |
| 🌐 **實用工具** | `台北天氣`、`匯率` | 即時天氣預報、匯率換算與計算機 |
| 🔊 **AI 語音** | `說 [文字]` | AI 語音朗讀 (TTS) |
| 🇯🇵 **日文學習** | `查日文 [單字]` | N5 單字、漢字解析與翻譯 |

---

## ✨ 詳細功能一覽（50+ 指令）

### 🎯 十日目標 & 打卡
| 指令 | 說明 |
|------|------|
| `設目標：目標1 / 目標2` | 建立週期性目標 |
| `打卡 今天做了XXX` | 記錄目標進度 |
| `完成 目標名稱` | 一次性完成目標 |
| `查目標 / 進度 / 今日打卡` | 查看目前狀態 |
| `幫我想目標` | AI 推薦目標 |

### 📌 待辦提醒
| 指令 | 說明 |
|------|------|
| `提醒我 明天 要做XXX` | 定時提醒（支援自然語言日期） |
| `待辦 / 完成待辦 XXX` | 管理待辦事項 |

### 💬 私訊小棉襖
- 只有 `ALLOWED_USER_IDS` 列出的人能私訊，沒設就不回私訊（`LINE_GROUP_ID` 也沒設時不檢查來源，正式環境兩個都要設）。
- 私訊要的結果（找影片、改寫、週總結等）回到私訊，不會推到家庭群組。
- 私訊的內容不會寫進群組的聊天記錄與對話記憶，也不算「群組有人說話」。
- 記事、連結、打卡、待辦這些共用資料不受影響，私訊使用一樣會寫進去。
- 私訊設的提醒照樣儲存，到時會發在家庭群組。回覆會多一行說明。
- 不想公開就傳 `完成待辦 [提醒內容]` 移除。

### 🎲 趣味互動
| 指令 | 說明 |
|------|------|
| `今日運勢 / 今日天蠍` | 星座運勢（要問才會回，不會自動推送） |
| `誰請客 / 抽籤 A / B` | 群組決策工具 |
| `配對 A B / 配對星座 天蠍 金牛` | 人際/星座配對 |
| `搖骰子 / 猜拳 剪刀` | 小遊戲 |
| `貓貓 / 狗狗 / 狐狸 / 柴柴` | 隨機可愛圖片 |

### 🎵 媒體 & 娛樂
| 指令 | 說明 |
|------|------|
| `找歌 [歌名]` | 歌曲搜尋 |
| `找影片 [關鍵字]` | YouTube 搜尋 |
| `查電影 [片名]` | 電影資訊與評分 |
| `電影台詞 / 動漫語錄` | 隨機名言 |
| `新聞` | 今日頭條摘要 |

### 🌐 實用工具
| 指令 | 說明 |
|------|------|
| `天氣 [城市]` | 台灣與國際城市天氣（含未來預報） |
| `[日期]天氣` | 支援「明天/後天/星期三/下週五」 |
| `匯率` | 台幣對主要貨幣即時匯率 |
| `QR [網址]` | 產生 QR Code |
| `縮網址 [URL]` | 縮短網址 |
| `倒數 6/15` | 計算距離目標日期還有幾天 |
| `BMI 165 55` | 計算 BMI |
| `熱量 [食物]` | 查詢食物熱量 |

### 🔊 AI 語音
| 指令 | 說明 |
|------|------|
| `說 [文字]` | AI 語音朗讀（zh-TW-HsiaoChenNeural） |
| `念 [文字] / 唸 [文字] / 讀 [文字]` | 同上 |

### 🤖 AI 整合
| 指令 | 說明 |
|------|------|
| `@小棉襖 [問題]` | Gemini 2.5 Flash 智能問答 |
| `翻 日文 [文字]` | 多語言翻譯（日/英/韓/法/西/德/泰/越） |
| `摘要 [長文]` | 長文摘要 |
| `改寫 [文字]` | 三種風格改寫（嗆辣/撒嬌/正經） |

### 🇯🇵 日文學習
| 指令 | 說明 |
|------|------|
| `XXX日文怎麼說` | 中日翻譯 |
| `查日文 [單字]` | 單字查詢 |
| `今日日文單字` | 隨機一個 N5 單字（要問才會回，不會自動推送；`line_group.yml` 只剩手動觸發） |
| `漢字 [字]` | 漢字解析 |

---

## 🏗️ 技術架構

```
使用者訊息
    ↓
LINE Webhook → Render (Flask + Gunicorn, workers=1)
    ↓
┌─────────────┬─────────────┬─────────────┬─────────────┐
│ 指令分發器   │   AI 模組    │  外部 API   │   狀態管理  │
│ commands.py  │  api_helpers │ weather.py  │   state.py  │
│              │              │  tts_store  │             │
└─────────────┴─────────────┴─────────────┴─────────────┘
    ↓
SQLite (bot_state.db + tts_store.db)
```

| 層級 | 技術 |
|------|------|
| **後端** | Python 3.11, Flask, Gunicorn |
| **LINE SDK** | line-bot-sdk v3 (Messaging API) |
| **AI** | Gemini 2.5 Flash + RapidAPI 輪班 |
| **語音** | edge-tts → imageio-ffmpeg → MPEG-1 44.1kHz MP3 |
| **資料庫** | SQLite (WAL mode) + APScheduler 定時任務 |
| **部署** | Render Web Service (GitHub 自動部署) |
| **監控** | Telegram Bot Alert |

---

## 🔧 核心技術挑戰

### 1. TTS 語音：從 `push_message` 到 `reply_message` 的架構演進
**問題**：edge-tts 輸出 MPEG-2 Layer III 24kHz，LINE 對透過 `push_message` 發送的 `AudioMessage` 有隱性兼容性問題（API 回傳 200 但訊息不顯示）。

**迭代過程**：
1. 嘗試 ffmpeg 轉碼為 MPEG-1 44.1kHz → 發現問題不在格式
2. 嘗試 Catbox 匿名上傳繞過 Cloudflare → URL 正常但訊息仍不顯示
3. 建立 `/test-ffmpeg`、`/test-push-audio`、`!測試語音回覆` 等診斷端點
4. 最終發現 **Family Bot 使用 `reply_message` 成功，Group Bot 使用 `push_message` 失敗**
5. 將 TTS 從「秒回文字 + 背景 thread push 語音」改為「同步 `reply_audio` 直接回覆語音」

**學習**：LINE Messaging API 的 `push` 與 `reply` 雖然文件上支援相同訊息類型，實際行為存在差異。診斷過程中建立的測試端點與 Telegram alert 通道是定位問題的關鍵。

註：`/test-*` 與 `/metrics` 現在要帶 `DEBUG_ENDPOINT_KEY` 才能用（見部署方式）。

### 2. 非同步架構避免 Webhook 超時
**問題**：AI 生成、語音合成、外部 API 呼叫耗時 2-10 秒，超過 LINE webhook 3 秒 timeout。

**解法**：
- 採用「秒回確認文字 + 背景 thread 推送結果」的雙階段模式
- 對於 TTS 最終改為同步 `reply_audio`（因為 edge-tts 通常 2-3 秒內完成，在 timeout 邊緣內）
- Telegram alert 作為分佈式日誌與診斷通道

### 3. 台灣城市天氣的座標對應
**問題**：用戶輸入「台北天氣」需要對應到正確經緯度，且支援「明天/後天/下週三」等自然語言日期查詢。

**解法**：
- 建立 `_TW_COORDS` 台灣城市座標表
- 日期解析邏輯：今天/明天/後天直接計算，星期幾計算到下一個該星期日期
- 台灣城市走 Open-Meteo（免費），海外城市 fallback 到 wttr.in

### 4. SQLite 並行安全
**問題**：Gunicorn workers=1 + 背景 thread 同時讀寫 SQLite，可能發生並發寫入衝突。

**解法**：
- 啟用 SQLite WAL (Write-Ahead Logging) 模式，並設 busy_timeout
- 每次 DB 操作各自開新連線（`state._conn()`、`tts_store._conn()`），不跨 thread 共用
- 背景任務使用獨立 thread，避免阻塞 webhook 主線程

### 5. 推播不重複、告警不外流
**問題**：推播逾時後重試，LINE 可能已經收到第一次，群組就會出現兩則一樣的訊息；錯誤訊息原樣發到 Telegram，可能把網址上的金鑰一起帶出去。

**解法**：
- 每次推播帶 `X-Line-Retry-Key`，重試沿用同一把。第一次其實已送達（只是逾時）時，LINE 不會再發第二則。
- 發到 Telegram 的告警先遮罩：網址 query、密碼、API key、Bearer 權杖、常見金鑰前綴。
- 推播失敗的 log 與告警裡，使用者 id 只留類型與末 4 碼。

---

## 🚀 部署方式

### 環境變數

| 變數 | 說明 | 必填 |
|------|------|------|
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE Messaging API token | ✅ |
| `LINE_CHANNEL_SECRET` | LINE Channel Secret | ✅ |
| `LINE_GROUP_ID` | 預設推播目標群組 ID | ✅ |
| `GROQ_API_KEY` | Groq API key（AI 回覆的第一順位；沒設就全部落到 Gemini） | ✅ |
| `GEMINI_API_KEY` | Google Gemini API key（Groq 失敗時的備援；語音轉文字、每週測驗／作業直接用它） | ✅ |
| `RENDER_EXTERNAL_URL` | Render 部署網址（Render 會自動帶入，不用自己設） | ✅ |
| `ALLOWED_USER_IDS` | 可以私訊 bot 的 userId（逗號分隔）；沒設＝不回私訊 | ❌ |
| `DEBUG_ENDPOINT_KEY` | `/test-*`、`/metrics` 除錯端點的密鑰；沒設＝整組關閉（回 404） | ❌ |
| `CRON_SECRET` | `/daily_push`（早安推播）與 `/cron/tick`（排程 tick）的 Bearer 密鑰；沒設 `/daily_push` 回 403、`/cron/tick` 回 404 | ❌ |
| `DISABLE_TICK_SCHEDULER` | 設 `1` 關閉 tick 排程 | ❌ |
| `ENABLE_INPROCESS_SCHEDULER` | 設 `1` 多開行程內排程：多一個 tick 來源，**同時會開啟另外三個群組推播**（08:00 早安、週日 21:00 積分與回顧、22:00 十日週期結束）。一般不用開 | ❌ |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token（監控告警） | ❌ |
| `TELEGRAM_CHAT_ID` | Telegram chat ID（監控告警） | ❌ |
| `RAPIDAPI_KEY` | RapidAPI key（翻譯/電影等額度服務） | ❌ |

完整清單（含 Google Sheets 相關與其他選填變數）見 `.env.example`。選填變數不要留空值（`KEY=`），不用就不要設。

### 步驟
1. Fork / clone 本專案
2. 在 Render 建立 Web Service，連接 GitHub repo（`render.yaml` 已設定好）
3. 設定上述環境變數
4. 在 LINE Developers Console 設定 Webhook URL：`https://<your-app>.onrender.com/callback`
5. 機器人加入群組後即可使用

### 健康檢查與除錯端點
- `/` 和 `/health` 會實際對本機資料庫跑一次查詢。正常回 200 `{"status":"ok"}`，資料庫壞了回 503 `{"status":"degraded"}`。
- Render 如果有設健康檢查路徑（Health Check Path）指到這兩個，資料庫壞掉時會被判定不健康。要單純保活或當 pinger 目標，用 `/ping`（回應只有 ok，不查資料庫；它會順便觸發排程檢查）。
- 除錯端點（`/test-tts`、`/test-push-audio`、`/test-ffmpeg`、`/metrics`）要帶 `DEBUG_ENDPOINT_KEY`：header `Authorization: Bearer <DEBUG_ENDPOINT_KEY>`，或網址 `?key=<DEBUG_ENDPOINT_KEY>`。沒設或對不上都回 404。
- 網址帶 key 可能留在代理或存取紀錄裡，建議用 header。

---

## ⏰ 排程怎麼運作

GitHub Actions 的 cron 不準：實測一天只跑幾次，有時整週不跑。
所以排程不再靠它準時，改成「有人敲門就檢查一下」。

### 五個排程工作（台北時間）

| 工作 | 視窗 | 送到哪 |
|------|------|--------|
| `goal_reminder` | 每天 21:00–23:30 | LINE 群組 |
| `silence_check` | 每天 12:00–20:00 | LINE 群組 |
| `weekly_review` | 週日 20:00–23:30 | LINE 群組 |
| `weekly_quiz` | 週日 10:00–20:00 | Telegram（只給主人） |
| `weekly_homework` | 週一 09:00–20:00 | Telegram（只給主人） |

`daily_summary`、`evening_greeting`、`line_group` 沒有排程，要用只能手動跑。

### 規則
- 視窗內第一次有 tick 進來，就跑該工作。
- 每個工作每個台北日最多跑一次。
- 「今天跑過了」的標記存在 Google Sheet 的 settings 分頁（`<工作>_last_run`）。
- 成功送出之後才寫標記；一則都沒送出才算失敗，之後的 tick 會再試（最多 3 次，每次至少隔 10 分鐘；次數記在記憶體，伺服器重啟後會重新計算）。
- 失敗時主人會收到 Telegram 告警：第一次失敗一則，試滿 3 次放棄時再一則。
- 一次要發好幾則時，只要有一則送出就寫標記，沒送出的那幾則改發 Telegram 告警，不會整包重發。
- 標記是共用的，重啟、多個 tick 都不會重複發送。伺服器本機另外記一份「今天已完成」，Sheet 標記沒寫成功時，同一台機器上的程式重啟不會再發一次（Render 重新部署或休眠後換機器，本機紀錄會清掉，這時只靠 Sheet 標記）。
- 例外：伺服器正在跑某個工作的同時，又手動按 Run workflow 跑同一個工作，兩邊可能各發一次。

### tick 從哪來
- 每一則進來的 LINE 訊息
- `/ping`
- `/cron/tick`（要帶 `CRON_SECRET`）
- GitHub Actions 的 keep-alive，以及五個排程 workflow 的定時（有跑到的時候）
- 選填：`ENABLE_INPROCESS_SCHEDULER=1`（注意：它還會另外開啟早安、週日積分與回顧、十日週期結束三個群組推播。這三個不看 Sheet 標記，`DISABLE_TICK_SCHEDULER` 也關不掉，週日會和 `weekly_review` 各發一次回顧）

### 實際上代表什麼
- 沒人說話又沒人敲門的日子，工作可能晚發，甚至整個視窗都錯過。
- 建議另外設一個外部 pinger，每 5 分鐘敲一次，這樣就穩了。

### 設定外部 pinger（任何 uptime 監控服務都可以）
1. 找一個能定時打網址的 uptime 監控服務，註冊帳號。
2. 新增一個 HTTP(S) 監控。
3. 網址填 `https://<your-app>.onrender.com/ping`。
4. 檢查間隔設 5 分鐘（服務允許的最短間隔也行，越短越好）。
5. 儲存後，確認服務顯示監控成功。
6. 想直接觸發排程檢查：改打 `https://<your-app>.onrender.com/cron/tick`，
   並帶 `Authorization: Bearer <CRON_SECRET>`（服務不能設 header 的話用 `?key=<CRON_SECRET>`）。
   只打 `/ping` 就已經算 tick。

### GitHub Actions 的 cron 還在嗎
- 還在，cron 一行都沒動，但作用變了：定時觸發時只會去打伺服器的 `/ping`（有設 `CRON_SECRET` 再打 `/cron/tick`），由伺服器在視窗內執行。
- 這樣 GitHub 的定時和伺服器自己的 tick 不會同時各發一次。
- 只有從 Actions 頁面手動按 Run workflow，才會在 GitHub 上直接跑腳本。
- `keep_alive.yml` 在 `/ping` 之後會多打一次 `/cron/tick`（有設 `CRON_SECRET` 才打）。
  它只印 HTTP 狀態，打不通也不會讓 job 失敗。

### 全部關掉
- 設環境變數 `DISABLE_TICK_SCHEDULER=1`，tick 排程整個停用。

### 手動補跑
- 到 GitHub 的 Actions 頁面，選該工作的 workflow，按 Run workflow（`workflow_dispatch`）。
- 當天已經跑過的話，會顯示 already，不會重發。
- 不要在該工作視窗剛開始的那幾分鐘手動跑（伺服器可能正在發），等幾分鐘確認群組沒收到再補。
- `goal_reminder` 手動跑只在台北 06–11 點、19–23 點會發，其他時間會顯示 skipped（job 仍是綠的）。
- 週末覆盤、語言小測驗、語言作業只在指定的星期執行；用 Run workflow 手動觸發時會自動帶 `FORCE_RUN=1` 略過星期檢查，但當天已經發過還是不會重發。
- `daily_summary.py` 的 `FORCE_RUN=1` 不同：連「今天已發過」也會略過。

---

## 📁 專案結構

```
line-group-bot/
├── requirements.txt           # Python 依賴
├── render.yaml                # Render 部署設定
├── Procfile                   # 啟動指令（與 render.yaml 相同）
├── build.sh                   # 安裝 ffmpeg（imageio-ffmpeg fallback）
├── scripts/
│   ├── line_webhook.py        # Flask 入口：Webhook 路由與驗證
│   ├── commands.py            # 指令分發核心（50+ 指令）
│   ├── api_helpers.py         # AI / TTS / 外部 API 整合
│   ├── weather.py             # 天氣查詢（Open-Meteo + wttr.in）
│   ├── state.py               # SQLite 狀態管理
│   ├── tts_store.py           # TTS 音檔 SQLite 持久化
│   ├── goal_tracker.py        # 十日目標與打卡邏輯
│   ├── handlers/              # 各類指令 handler（遊戲、待辦、投票等）
│   └── shared/                # line_push、alerts、retry、security
└── data/                      # SQLite 資料庫
```

---

## 📝 完整指令清單

在群組輸入 `指令` 或 `說明` 即可查看。

---

## 📄 License

MIT License — 歡迎參考與改作。

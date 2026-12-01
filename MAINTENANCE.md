# Gemini 台股模擬經理人 · 專案維運與操作手冊 (`MAINTENANCE.md`)

這份文件是為專案維護者撰寫的完整操作與保養指南，涵蓋系統運作原理、檔案職責、日常檢查、常用指令、策略參數調整與常見故障排除。

---

## 一、系統全景與每日自動運作流程

本系統採 **「資料與風控（Python）＋ AI 決策（Antigravity CLI `agy`）＋ 靜態網頁展示（GitHub Pages）」** 三層分離設計，完全免付額外 API 費用（直接吃本機登入的 Google AI Pro 額度）。

```text
[平日 16:30 或開機登入補跑]
        │
        ▼
run_daily.py ──▶ 檢查 data/state.json（已跑過則自動跳過；若關機漏跑則依序補跑）
        │
        ├─ 1. fetch_market.py     抓取 TWSE(上市) + TPEx(上櫃) 官方盤後價量、三大法人、融資融券
        ├─ 2. broker_sim.py       用今日真實 OHLC 撮合昨日條件單與停損/停利（來回扣 0.6% 成本）
        ├─ 3. update_metrics.py   更新每日淨值 vs 0050 / OTC / exm、MDD、勝率、5/10/20日 MFE/MAE
        ├─ 4. screener.py         硬性排雷（流動性/營建/生技/追高）+ 投信籌碼異動觸發器
        ├─ 5. gemini_cli_runner   無頭呼叫 `agy -p` 讀取 prompts/manager_daily.md + 盤後資料包
        │                         ──▶ Pydantic 嚴格驗證 JSON 與四大鐵律（失敗自動重試最多 3 次）
        ├─ 6. 原子寫入 data/*.json 並鏡像複製到 docs/data/*.json
        ├─ 7. git_sync.py         自動 `git add` / `commit` / `push` 更新 GitHub Pages
        └─ 8. notify.py           （選填）發送 Discord / Telegram 日報或異常警報
```

### 三組排程任務（Windows 工作排程器，平日一天 3 次 ＋ 週六週報）
| 排程名稱 | 觸發時機 | 執行腳本 | 任務內容 |
| :--- | :--- | :--- | :--- |
| `TwStockGeminiManager-Intraday` | 週一～五 **09:35** 與 **12:50** | `scheduler/run_intraday.bat` → `run_intraday.py` | 抓證交所 MIS 盤中即時報價，立刻撮合觸價買單／停損／停利／上移停損並更新 GitHub Pages（**零 AI 額度消耗**，未觸價買單自動保留至下一時段） |
| `TwStockGeminiManager-Daily` | 週一～五 **16:30** ＋ **開機登入後 2 分鐘** | `scheduler/run_daily.bat` → `run_daily.py` | 盤後官方資料結算、更新淨值與 MFE/MAE、呼叫 `agy` 產出隔日新劇本、推上 GitHub Pages（含開機補跑與防重複執行） |
| `TwStockGeminiManager-Weekly` | 每週六 **10:00** | `scheduler/run_weekly.bat` → `run_weekly.py` | 檢討本週 5/10/20 日 MFE/MAE 拆帳、研究下週產業主線並更新週報 |

---

## 二、專案目錄與檔案職責速查表

### 核心帳本（`data/` — 單一真相來源，請勿隨意手動刪除）
| 檔案 | 用途 | 維護注意事項 |
| :--- | :--- | :--- |
| `data/state.json` | 紀錄 `last_completed_date`（最後完成交易日）、`last_weekly_report_date` 與各項基準起點 | 防重複與開機補跑的依據。若要強制重跑某天請用 `--force`，不要亂改格式。 |
| `data/portfolio.json` | 目前現金、總資產、持倉清單、明日有效條件單、KPI 摘要與最新 `market_view` | 每次 `run_daily.py` 自動更新。 |
| `data/trades.json` | 歷史交易正本（**只增不刪**），含進出場理由、手續費與 5/10/20 日 MFE/MAE | 即使平倉後仍會持續追蹤滿 20 個交易日的 MFE/MAE，用來拆解選股與執行品質。 |
| `data/nav_history.json` | 每日淨值與 0050 / OTC / exm 累積報酬曲線 | 供前端 Chart.js 繪製走勢圖。 |
| `data/watchlist.json` | 當日排雷漏斗統計與籌碼異動候選名單 | 每日覆寫為最新交易日名單。 |
| `data/weekly_reports.json` | 歷週週六研究與績效檢討紀錄 | 每週六追加新週報。 |
| `docs/data/*.json` | 由 `git_sync.py` 自動從 `data/` 鏡像複製 | **不要手動編輯**，GitHub Pages 從 `/docs` 根目錄讀取這裡。 |

### 本機快取與日誌（已加入 `.gitignore`，不會推上 GitHub）
| 路徑 | 用途 | 可否安全刪除？ |
| :--- | :--- | :--- |
| `data/market_cache/` | 每日官方原始行情快取（`daily_YYYYMMDD.json`）、近 35 日滾動價量（`rolling_history.json`）、產業分類表（`industry_map.json`） | **可安全刪除**；刪掉單日檔會重新抓該日官方資料，刪掉整個資料夾則下次執行會自動花 2～4 分鐘回補近 20 日。 |
| `logs/` | 每日／每週執行紀錄與排程輸出（`daily_YYYYMMDD.log`、`scheduler_daily.log`） | **可定期清理舊檔**（例如保留最近 30 天即可）。 |
| `.env` | 本機私密設定（FinMind Token、Webhook、個人風控參數） | **絕對不要推上 GitHub**（已由 `.gitignore` 保護）。 |

### 程式碼與設定檔
| 檔案 | 職責 | 何時需要修改？ |
| :--- | :--- | :--- |
| `config.py` / `.env.example` | 統一讀取 `.env` 與預設參數 | 調整參數請改本機 `.env`，除非新增設定欄位才改 `config.py`。 |
| `prompts/manager_daily.md` | 每日經理人 System Prompt（含四大鐵律與 JSON Schema） | 想微調經理人選股偏好、停損風格或檢核標準時修改。 |
| `prompts/research_weekly.md` | 每週六產業研究與檢討 Prompt | 想調整週報分析面向時修改。 |
| `scripts/fetch_market.py` | 抓取證交所（TWSE）與櫃買中心（TPEx）官方資料與選填 FinMind | 若未來官方 API 網址或欄位改版時需維護此檔。 |
| `scripts/screener.py` | 硬性排雷濾網與投信籌碼異動觸發器 | 想調整排除產業或新增籌碼觸發條件時修改。 |
| `scripts/broker_sim.py` | 次日真實 OHLC 撮合引擎、0.6% 來回成本與倉位風控檢查 | 想改撮合規則或停損／停利邏輯時修改。 |
| `scripts/models.py` | Pydantic 嚴格驗證與 Prompt 鐵律程式化攔截 | 想新增 JSON 欄位或增加違規詞彙檢查時修改。 |
| `scripts/gemini_cli_runner.py` | 無頭呼叫本機 `agy -p`、JSON 抽取與失敗自動重試 | 若未來 CLI 參數異動時修改。 |
| `scripts/update_metrics.py` | 淨值、基準、MDD、勝率、賺賠比與 MFE/MAE 計算 | 幾乎不需修改。 |
| `scripts/git_sync.py` | 鏡像 `docs/data/` 與自動 `git commit` / `push` | 幾乎不需修改。 |
| `scripts/notify.py` | Discord / Telegram / 通用 Webhook 通知 | 想新增其他推播管道（如 LINE Messaging API）時修改。 |
| `docs/index.html` | GitHub Pages 單頁戰情總覽台（HTML + Tailwind + Chart.js） | 想新增圖表或調整儀表板版面時修改。 |

---

## 三、日常維護清單（平常要做什麼？）

這套系統設計為**全自動無人值守**，平常不需要天天操作，建議養成以下輕量保養習慣：

### 1. 平日／每週例行檢查（約 2 分鐘）
- **打開 GitHub Pages 總覽台**：`https://hpu96336988.github.io/tw-stock-gemini-manager/`
  - 確認右上角「最新資料日」是否為最近一個台股交易日。
  - 檢視「目前持倉與條件單」與「選股品質拆帳表（5/10/20 日 MFE/MAE）」。
  - 週日順便看「每週研究與檢討」頁籤，確認經理人週報有沒有發現策略盲點。
- **（選配）開啟 Discord 或 Telegram 通知**：在 `.env` 填入 `WEBHOOK_URL` 或 Telegram Bot 資訊後，每天跑完或出錯都會主動推播，連網頁跟 log 都不用手動查。

### 2. 檢查 Windows 排程器狀態
在 PowerShell 執行：
```powershell
Get-ScheduledTask -TaskName "TwStockGeminiManager-*" | Get-ScheduledTaskInfo
```
重點看：
- `LastRunTime`：最後執行時間
- `LastTaskResult`：`0` 代表完全成功；非 `0` 請看 `logs\scheduler_daily.log` 找原因。

### 3. 每月一次小保養
- 清理 `logs/` 中超過 1～2 個月的舊 log 檔（節省磁碟空間）。
- 檢查 `agy` CLI 是否有更新版本或需重新登入。

---

## 四、常用手動指令速查表

請先切到專案根目錄：
```powershell
cd C:\Users\ME\.gemini\antigravity\scratch\tw-stock-gemini-manager
```

| 需求 | 指令 |
| :--- | :--- |
| **正常執行今日盤後流程（含自動 push）** | `python run_daily.py` |
| **試跑但不改檔、不推 Git** | `python run_daily.py --dry-run` |
| **跑完只寫入本機 JSON，不推 Git** | `python run_daily.py --no-push` |
| **強制重跑指定交易日** | `python run_daily.py --date 2026-11-30 --force` |
| **離線測試資料管線（不呼叫 agy）** | `python run_daily.py --dry-run --mock-gemini` |
| **手動產出本週週報** | `python run_weekly.py` |
| **強制重跑本週週報** | `python run_weekly.py --force` |
| **本機預覽戰情總覽台** | `python -m http.server 8000 --directory docs`（開 `http://localhost:8000`） |
| **執行完整單元與端對端測試** | `python -m unittest discover -s tests -v` |
| **手動觸發一次 Windows 排程測試** | `Start-ScheduledTask -TaskName TwStockGeminiManager-Daily` |
| **停用自動排程（例如暫停實驗）** | `Disable-ScheduledTask -TaskName TwStockGeminiManager-Daily` |
| **重新啟用自動排程** | `Enable-ScheduledTask -TaskName TwStockGeminiManager-Daily` |

---

## 五、調整策略參數與個人偏好

### 1. 修改風控與篩選門檻（編輯 `.env`）
若專案內還沒有 `.env`，先複製範本：
```powershell
Copy-Item .env.example .env
```
常用可調參數（改完下次執行立刻生效，不需改程式碼）：
- `MAX_POSITION_PCT=20`：單一持股上限（預設總資產 20%）
- `MAX_HOLDINGS=8`：同時持有最大檔數（預設 8 檔）
- `MAX_0050_PCT=100`：0050 成分股比例上限（預設不設限；若想專攻中小型股可改為 `30`）
- `MIN_AVG_TURNOVER_20D=50000000`：最低 20 日均成交金額（預設 5,000 萬）
- `MAX_BIAS_20D_PCT=20`：剔除 20MA 正乖離過大門檻（預設 20%）
- `MIN_VOLUME_RATIO=1.5`：籌碼觸發量比門檻（預設 1.5 倍）
- `FINMIND_TOKEN=`：選填，填入後自動啟用 0050 除權息還原報酬與生技股月營收檢核
- `WEBHOOK_URL=`：選填，填入 Discord Webhook URL 即可自動收每日戰報與異常警報

### 2. 修改經理人決策風格
直接編輯 `prompts/manager_daily.md` 或 `prompts/research_weekly.md` 後，建議先執行：
```powershell
python run_daily.py --dry-run
```
確認 `agy` 輸出仍通過 Pydantic 驗證，再把修改 `git commit` + `git push`。

> **注意**：`prompts/manager_daily.md` 中的 `{{MAX_POSITION_PCT}}`、`{{MAX_HOLDINGS}}`、`{{MAX_0050_PCT}}` 會由程式自動從 `.env` 代入，請保留這些佔位符，並保留 JSON Schema 欄位名稱不變。

---

## 六、故障排除 SOP（Troubleshooting）

### 狀況 1：`agy` 登入過期、找不到執行檔或呼叫逾時
- **現象**：log 出現 `找不到 Antigravity CLI`、`CLI 執行失敗` 或逾時錯誤。
- **解法**：
  1. 在 PowerShell 執行 `agy`，依指示重新完成 Google AI Pro 帳號登入後輸入 `/exit`。
  2. 測試 `agy -p "只回傳 OK 兩個字"` 確認正常。
  3. 若盤後候選股較多、查證時間超過 5 分鐘，可在 `.env` 調高 `GEMINI_TIMEOUT_SECONDS=480`。

### 狀況 2：證交所／櫃買中心限流（HTTP 307 / 429）或抓不到資料
- **現象**：log 出現 `HTTP 307` 或某天資料不完整。
- **解法**：
  1. 刪掉該日快取檔：`Remove-Item data\market_cache\daily_YYYYMMDD.json`。
  2. 若頻繁遇到限流，在 `.env` 把 `HTTP_SLEEP_SECONDS=5.0` 調長。
  3. 重新執行 `python run_daily.py --force`。

### 狀況 3：`git push` 失敗（遠端有衝突或認證過期）
- **現象**：log 出現 `git push failed` 或 `rejected (fetch first)`。
- **解法**：
  ```powershell
  git pull --rebase origin main
  git push origin main
  ```
  若是 GitHub 認證過期，手動執行一次 `git push origin main` 重新登入 Git Credential Manager 即可。

### 狀況 4：GitHub Pages 網頁沒顯示最新資料
- **排查步驟**：
  1. 先按 `Ctrl + Shift + R` 強制清除瀏覽器快取重整。
  2. 到 GitHub Repo 的 **Actions** 頁籤，確認最新的 `pages build and deployment` 是否為綠燈（每次 push 後約需 1～2 分鐘部署）。
  3. 確認 `docs/data/portfolio.json` 與 `data/portfolio.json` 內容一致。

### 狀況 5：搬移了專案資料夾，排程跑不起來
- **解法**：搬家完成後，在新路徑打開 PowerShell 重新執行一次即可自動覆蓋更新排程路徑：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scheduler\setup_windows_tasks.ps1
  ```

### 狀況 6：想「歸零重來」重新開始一場模擬實驗
1. 若想保留舊實驗紀錄，先在 Git 打一個 tag 備份：
   ```powershell
   git tag archive-season-1
   git push origin archive-season-1
   ```
2. 重置 `data/` 內的 6 個 JSON 檔回初始狀態（`state.json` 的 `last_completed_date` 設為 `null`、`portfolio.json` 現金設為 `1000000`、其餘陣列清空）。
3. 同步鏡像並推送：
   ```powershell
   python -c "from config import load_config; from scripts.git_sync import git_commit_and_push; git_commit_and_push(load_config(), 'chore: reset simulated portfolio for new season', push=True)"
   ```

---

## 七、資安與版本備份提醒

- **私密資訊不入版控**：`.env`、`logs/`、`data/market_cache/` 皆已列在 `.gitignore`，Public Repo 只會公開模擬帳本與程式碼，不會外洩任何 Token 或憑證。
- **帳本自動備份**：每次盤後自動 `git commit` + `git push` 等於天然的雲端每日快照；萬一某天帳本寫錯，隨時可用 `git log` 查回前一天的完整狀態並還原。

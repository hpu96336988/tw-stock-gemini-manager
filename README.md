# Gemini 台股模擬經理人 (`tw-stock-gemini-manager`)

採用 **自家電腦本機排程 ＋ Antigravity CLI（`agy`，使用 Google AI Pro 額度，零額外 API 費用）＋ GitHub Pages** 打造的主動型台股短中線波段（5～20 個交易日）模擬基金管理與戰情總覽台。

> **日常保養、常用指令、調參與故障排除請見完整維運手冊：[MAINTENANCE.md](MAINTENANCE.md)**
> **線上戰情總覽台**：https://hpu96336988.github.io/tw-stock-gemini-manager/

## 核心特色

- **零額外 API 費用**：資料抓取、硬性排雷濾網、模擬撮合與績效拆帳全由 Python 執行；AI 決策層透過 `subprocess` 呼叫本機已登入 Google AI Pro 帳號的 `gemini -p`。
- **嚴格風控與排雷**：
  - 流動性門檻：剔除近 20 日均成交金額低於 5,000 萬之標的。
  - 產業排雷：排除建材營造業與無穩定營收生技股。
  - 防追高：剔除與 20MA 正乖離 > 20% 標的。
  - 先機觸發器：自動鎖定「投信近 2～3 日由賣轉買（或連買）＋量增 ≥ 1.5 倍＋站上 20MA」候選名單。
- **Prompt 四大鐵律 + Pydantic 嚴格驗證**：
  - 禁止拿過期季報當買進理由，必須明確寫出 **2～4 週內未完全定價之具體催化劑**。
  - 看錯條件必須短期可驗證（程式層會自動攔截「下一季財報／毛利率」等違規條件並要求 Gemini 重試修正）。
  - 景氣循環股防呆提醒。
  - 單檔上限 20%、總檔數上限 8 檔、每筆完整交易扣除 **0.6% 來回成本**（買 0.15% + 賣 0.45%）。
- **選股層 vs 交易層績效拆帳**：
  - 同時追蹤帳戶淨值 vs **0050（含息還原）**、**櫃買指數（OTC）** 與 **全市場隨機中位數（exm）**。
  - 每筆交易自動追蹤進場後 **5 / 10 / 20 個交易日 MFE（最大潛在漲幅）與 MAE（最大回撤）**（平倉後仍持續追蹤滿 20 日）。
- **開機自動補跑**：若平日 16:30 電腦關機，下次開機登入時自動檢查 `data/state.json` 並補跑漏掉的交易日，已跑過的日期自動跳過不重複記帳。

---

## 快速啟動步驟（Windows）

### 1. 準備基礎環境
- **Python 3.11+**（本專案亦相容 Python 3.9+）
- **Node.js 18+**
- **Git**

安裝 Python 套件（建議建立虛擬環境）：
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. 安裝並登入 Antigravity CLI（`agy`，免 API Key）
舊版 `@google/gemini-cli` 已停止個人版 Google 帳號登入，改用官方新版 **Antigravity CLI（`agy`）**：
```powershell
irm https://antigravity.google/cli/install.ps1 | iex
```
安裝後**重開一個 PowerShell 視窗**，進到專案資料夾啟動並完成一次 Google 帳號瀏覽器登入（同時信任此資料夾）：
```powershell
cd C:\Users\ME\.gemini\antigravity\scratch\tw-stock-gemini-manager
agy
```
登入完成後按 `/exit` 離開，接著驗證無頭模式是否正常：
```powershell
agy -p "只回傳 OK 兩個字"
```

### 3. 設定 `.env`（選填項目與個人偏好參數）
```powershell
Copy-Item .env.example .env
```
編輯 `.env` 調整個人參數（預設 100 萬資金、單檔 20%、0050 比例不設限），若想精準校正 0050 含息報酬與月營收可填入 `FINMIND_TOKEN`，想收 Discord/Telegram 推播可填入 `WEBHOOK_URL` 或 Telegram 設定。

> `.env` 已加入 `.gitignore`，絕對不會推送到 GitHub。

### 4. 連結 GitHub Public Repo 與啟用 GitHub Pages
1. 在 GitHub 建立一個 **Public Repo**（例如 `tw-stock-gemini-manager`）。
2. 在專案目錄初始化並推送：
   ```powershell
   git init -b main
   git add .
   git commit -m "chore: initial tw-stock-gemini-manager setup"
   git remote add origin https://github.com/<你的帳號>/tw-stock-gemini-manager.git
   git push -u origin main
   ```
3. 確認本機已設定好 **Git Credential Manager** 或 **SSH Key**，讓後續 `git push` 不需手動輸入密碼。
4. 到 GitHub Repo 的 **Settings → Pages**：
   - **Source**：`Deploy from a branch`
   - **Branch**：`main` ／ Folder 選擇 **`/docs`** → 按 **Save**。
   - 幾分鐘後即可透過 `https://<你的帳號>.github.io/tw-stock-gemini-manager/` 隨時用手機或電腦檢視戰情總覽台！

### 5. 手動試跑一次驗證
```powershell
# 試跑（不改檔、不推 Git、用模擬決策測試資料管線）
python run_daily.py --dry-run --mock-gemini

# 實際呼叫本機 Gemini CLI 並更新帳本（不推 Git）
python run_daily.py --no-push

# 正式完整執行（更新帳本 + 自動 git push 更新 GitHub Pages）
python run_daily.py
```

本機預覽總覽台：
```powershell
python -m http.server 8000 --directory docs
# 開啟瀏覽器訪問 http://localhost:8000
```

### 6. 一鍵設定 Windows 自動排程（含開機補跑）
在 PowerShell 執行：
```powershell
powershell -ExecutionPolicy Bypass -File .\scheduler\setup_windows_tasks.ps1
```
這會建立兩組排程：
- **`TwStockGeminiManager-Daily`**：每週一～五 **16:30** 執行，並附加 **使用者開機登入後 2 分鐘** 觸發器，實現關機自動補跑。
- **`TwStockGeminiManager-Weekly`**：每週六 **10:00** 執行產業先機研究與績效拆帳檢討。

> 若為 macOS 使用者，請改執行 `bash scheduler/setup_macos_launchd.sh`。

---

## 目錄結構

```text
tw-stock-gemini-manager/
├── config.py                     # 統一設定與 .env 載入
├── data/                         # 帳本 JSON 正本（單一真相來源）
│   ├── state.json                # 最後成功執行的交易日與基準起點
│   ├── portfolio.json            # 現金、持倉、有效條件單、KPI 摘要
│   ├── trades.json               # 歷史交易正本（只增不刪，含 5/10/20 日 MFE/MAE）
│   ├── nav_history.json          # 每日淨值 vs 0050(含息) vs OTC vs exm
│   ├── watchlist.json            # 籌碼異動候選名單
│   └── weekly_reports.json       # 每週產業研究與檢討
├── prompts/
│   ├── manager_daily.md          # 經理人每日盤後決策 System Prompt
│   └── research_weekly.md        # 週末產業先機研究 System Prompt
├── scripts/
│   ├── models.py                 # Pydantic 嚴格驗證與 Prompt 鐵律檢查
│   ├── fetch_market.py           # 證交所/櫃買官方資料 + 選填 FinMind
│   ├── screener.py               # 硬性排雷濾網 + 投信籌碼異動觸發器
│   ├── broker_sim.py             # 模擬撮合引擎（停損/停利/條件單/0.6%成本）
│   ├── gemini_cli_runner.py      # Gemini CLI 無頭呼叫 + JSON 抽取 + 自動重試
│   ├── update_metrics.py         # 淨值/基準/MDD/勝率/MFE&MAE 計算
│   ├── git_sync.py               # 鏡像 docs/data/ 並自動 git commit/push
│   └── notify.py                 # 選填 Discord / Telegram Webhook 通知
├── docs/
│   ├── index.html                # GitHub Pages 單頁戰情總覽台
│   └── data/                     # 由 git_sync.py 自動鏡像供 GitHub Pages 讀取
├── scheduler/                    # Windows 工作排程器 / macOS launchd 設定腳本
├── tests/                        # 完整單元與端對端測試
├── run_daily.py                  # 每日盤後總入口（防重複＋開機補跑）
└── run_weekly.py                 # 每週六研究總入口
```

---

## 執行測試

```powershell
python -m unittest discover -s tests -v
```

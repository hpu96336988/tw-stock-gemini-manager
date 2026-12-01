<#
.SYNOPSIS
    一鍵註冊 Windows 工作排程器（平日一天 3 次 ＋ 每週六週報）：
    1) 平日 09:35 & 12:50 盤中即時報價撮合（零 AI 額度消耗，即時執行買賣／停損／停利並更新網頁）
    2) 平日 16:30 盤後正式結算與 AI 決策 ＋ 開機登入自動補跑
    3) 每週六 10:00 執行產業先機研究與週檢討

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scheduler\setup_windows_tasks.ps1
#>

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path "$PSScriptRoot\..").Path
$IntradayBat = Join-Path $ProjectRoot "scheduler\run_intraday.bat"
$DailyBat = Join-Path $ProjectRoot "scheduler\run_daily.bat"
$WeeklyBat = Join-Path $ProjectRoot "scheduler\run_weekly.bat"

Write-Host "專案路徑: $ProjectRoot" -ForegroundColor Cyan

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

# --- 1) 盤中即時撮合（週一～五 09:35 與 12:50） ---
$IntradayTaskName = "TwStockGeminiManager-Intraday"
$IntradayAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$IntradayBat`"" -WorkingDirectory $ProjectRoot
$TriggerMorning = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 09:35
$TriggerNoon = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 12:50

Register-ScheduledTask `
    -TaskName $IntradayTaskName `
    -Action $IntradayAction `
    -Trigger @($TriggerMorning, $TriggerNoon) `
    -Settings $Settings `
    -Description "Gemini 台股模擬經理人：平日 09:35 與 12:50 抓盤中即時報價執行買賣／停損／停利並更新 GitHub Pages。" `
    -Force | Out-Null

Write-Host "[OK] 已建立排程任務：$IntradayTaskName (週一~五 09:35 & 12:50 盤中撮合)" -ForegroundColor Green

# --- 2) 每日盤後 + 開機登入補跑 ---
$DailyTaskName = "TwStockGeminiManager-Daily"
$DailyAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$DailyBat`"" -WorkingDirectory $ProjectRoot

# 觸發器 A：每週一～五 16:30
$TriggerWeekday = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 16:30
# 觸發器 B：使用者開機登入時（延遲 2 分鐘，等待網路連線穩定後自動檢查是否漏跑）
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn
$TriggerLogon.Delay = "PT2M"

Register-ScheduledTask `
    -TaskName $DailyTaskName `
    -Action $DailyAction `
    -Trigger @($TriggerWeekday, $TriggerLogon) `
    -Settings $Settings `
    -Description "Gemini 台股模擬經理人：平日 16:30 盤後決策，並於開機登入時自動檢查補跑未執行交易日。" `
    -Force | Out-Null

Write-Host "[OK] 已建立排程任務：$DailyTaskName (週一~五 16:30 + 開機登入補跑)" -ForegroundColor Green

# --- 3) 每週六研究與週檢討 ---
$WeeklyTaskName = "TwStockGeminiManager-Weekly"
$WeeklyAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$WeeklyBat`"" -WorkingDirectory $ProjectRoot
$TriggerSaturday = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At 10:00

Register-ScheduledTask `
    -TaskName $WeeklyTaskName `
    -Action $WeeklyAction `
    -Trigger $TriggerSaturday `
    -Settings $Settings `
    -Description "Gemini 台股模擬經理人：每週六 10:00 執行產業先機研究與績效拆帳檢討。" `
    -Force | Out-Null

Write-Host "[OK] 已建立排程任務：$WeeklyTaskName (每週六 10:00)" -ForegroundColor Green
Write-Host ""
Write-Host "可在『工作排程器』檢視，或執行以下命令手動測試：" -ForegroundColor Yellow
Write-Host "  Start-ScheduledTask -TaskName $IntradayTaskName"
Write-Host "  Start-ScheduledTask -TaskName $DailyTaskName"

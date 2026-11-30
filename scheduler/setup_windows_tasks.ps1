<#
.SYNOPSIS
    一鍵註冊 Windows 工作排程器：
    1) 每日 16:30 盤後執行（週一～週五）＋ 開機登入自動補跑（若 16:30 關機，開機登入 2 分鐘後補跑）
    2) 每週六 10:00 執行產業先機研究與週檢討

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scheduler\setup_windows_tasks.ps1
#>

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path "$PSScriptRoot\..").Path
$DailyBat = Join-Path $ProjectRoot "scheduler\run_daily.bat"
$WeeklyBat = Join-Path $ProjectRoot "scheduler\run_weekly.bat"

Write-Host "專案路徑: $ProjectRoot" -ForegroundColor Cyan

# --- 1) 每日盤後 + 開機登入補跑 ---
$DailyTaskName = "TwStockGeminiManager-Daily"
$DailyAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$DailyBat`"" -WorkingDirectory $ProjectRoot

# 觸發器 A：每週一～五 16:30
$TriggerWeekday = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 16:30
# 觸發器 B：使用者開機登入時（延遲 2 分鐘，等待網路連線穩定後自動檢查是否漏跑）
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn
$TriggerLogon.Delay = "PT2M"

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask `
    -TaskName $DailyTaskName `
    -Action $DailyAction `
    -Trigger @($TriggerWeekday, $TriggerLogon) `
    -Settings $Settings `
    -Description "Gemini 台股模擬經理人：平日 16:30 盤後決策，並於開機登入時自動檢查補跑未執行交易日。" `
    -Force | Out-Null

Write-Host "[OK] 已建立排程任務：$DailyTaskName (週一~五 16:30 + 開機登入補跑)" -ForegroundColor Green

# --- 2) 每週六研究與週檢討 ---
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
Write-Host "  Start-ScheduledTask -TaskName $DailyTaskName"

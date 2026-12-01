# install.ps1：Kraken LCD 一鍵安裝腳本
#
# 下載並解壓縮後，在本程式資料夾內執行（建議用「系統管理員」PowerShell，才能設定最高權限的開機自動執行）：
#   powershell -ExecutionPolicy Bypass -File install.ps1
# 參數：
#   -Autostart     不詢問，直接建立開機自動執行
#   -NoAutostart   不詢問，略過開機自動執行
#
# 會做的事（都可以重複執行，已完成的步驟會直接略過）：
#   1. 找 Python（3.10 以上，建議 3.12）
#   2. 安裝相依套件（requirements.txt）
#   3. 從 NZXT CAM 取出 LCD 字型
#   4. 檢查水冷是否接上、NZXT CAM 是否關閉、找得到 Fan Control（CPU 溫度用）
#   5. 建立開機自動執行（工作排程 KrakenLCD）
# 不會送任何泵／風扇轉速指令，也不會改 Windows 設定（工作排程除外）。
param([switch]$Autostart, [switch]$NoAutostart)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path   # 本腳本所在資料夾（程式資料夾）
Set-Location $Here

function Step($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }
function Ok($msg)   { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "  [!]  $msg" -ForegroundColor Yellow }

# ---------- 1. 找 Python ----------
Step '1/5 找 Python'
# 優先用 py 啟動器指定 3.12，再退回 PATH 上的 python；必須能回報 3.10 以上的版本
$python = $null
foreach ($cand in @('py|-3.12', 'python')) {
    $parts = $cand -split '\|'
    $extra = @($parts | Select-Object -Skip 1)            # py 啟動器要帶 -3.12，python 不用
    try {
        $exe = & $parts[0] @extra -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) { $python = $exe.Trim(); break }
    } catch { }
}
if (-not $python) {
    Warn '找不到 Python 3.10 以上。請到 https://www.python.org/downloads/ 安裝 Python 3.12（勾選 Add python.exe to PATH），再重新執行本腳本。'
    exit 1
}
$ver = & $python -c "import sys; print('%d.%d.%d' % sys.version_info[:3])"
Ok "Python $ver：$python"

# ---------- 2. 安裝相依套件 ----------
Step '2/5 安裝相依套件（requirements.txt）'
& $python -m pip install --disable-pip-version-check -q -r (Join-Path $Here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Warn 'pip 安裝失敗，請看上面的錯誤訊息。'; exit 1 }
Ok '相依套件已安裝'

# ---------- 3. 字型 ----------
Step '3/5 從 NZXT CAM 取出 LCD 字型'
$fontsOk = & $python -c "import fonts; print(fonts.ensure_fonts())"
if ($fontsOk -match 'True') { Ok '字型已就緒（fonts\ 資料夾）' }
else { Warn '找不到 NZXT CAM，改用 Windows 內建字型（畫面字體會和 CAM 不同）。安裝 CAM 後重新執行本腳本即可。' }

# ---------- 4. 環境檢查（只讀，不改任何東西）----------
Step '4/5 檢查水冷、NZXT CAM、Fan Control'
# 水冷：USB 1E71:3014
$dev = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match 'VID_1E71&PID_3014' }
if ($dev) { Ok '找到 NZXT Kraken 2024 Plus（USB 1E71:3014）' }
else { Warn '沒找到 Kraken 2024 Plus（USB 1E71:3014）。請確認水冷的 USB 線已接到主機板；其他型號未測試。' }
# NZXT CAM 不可同時執行，否則兩邊會搶裝置
if (Get-Process -Name 'NZXT CAM' -ErrorAction SilentlyContinue) {
    Warn 'NZXT CAM 正在執行。使用本程式時請關閉 CAM（含系統匣圖示），否則兩邊會互搶裝置。'
} else { Ok 'NZXT CAM 沒有在執行' }
# Fan Control：CPU 溫度借用它的 LibreHardwareMonitorLib.dll
$lhm = & $python -c "import sensors; print(sensors.LHM_DLL or '')"
if ($lhm) { Ok "找到 Fan Control：$lhm（CPU 溫度會從副本載入，不鎖住 Fan Control）" }
else { Warn '找不到 Fan Control，CPU 溫度會改顯示 CPU 使用率。可用環境變數 KRAKEN_LHM_DLL 指定 LibreHardwareMonitorLib.dll 的位置。' }

# ---------- 5. 開機自動執行 ----------
Step '5/5 開機自動執行'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
$doAuto = $Autostart
if (-not $Autostart -and -not $NoAutostart) {
    $ans = Read-Host '要建立開機自動執行嗎？(Y/n)'
    $doAuto = ($ans -eq '' -or $ans -match '^[Yy]')
}
if ($doAuto) {
    & (Join-Path $Here 'install_autostart.ps1') -Python $python
    if (-not $isAdmin) { Warn '目前不是系統管理員，排程以一般權限執行：寫入水冷與讀 CPU 溫度需要系統管理員。建議用系統管理員 PowerShell 重新執行本腳本。' }
} else {
    Ok '略過（之後可執行 install_autostart.ps1 建立）'
}

Write-Host "`n安裝完成。" -ForegroundColor Green
Write-Host '  開啟網頁控制台：' -NoNewline; Write-Host "$python kraken_lcd.py ui"
Write-Host '  畫面或燈光沒反應時先檢查連線：' -NoNewline; Write-Host "$python tools\probe.py"

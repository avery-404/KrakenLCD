# 更新紀錄 / Changelog

版本號採用 [語意化版本](https://semver.org/lang/zh-TW/)：`主版本.次版本.修訂`。1.0 之前，次版本代表新增功能，修訂代表修正。
Versions follow [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`). Before 1.0, MINOR adds features and PATCH fixes bugs.

## [Unreleased]

### 中文
- 安全：網頁控制台的 POST（儲存設定、重新啟動、上傳）會檢查 Origin，別的網站無法在背景改設定或寫檔。

### English
- Security: web console POST requests (save settings, restart, upload) now check Origin, so other websites cannot change settings or write files in the background.

## [0.2.1] - 2026-12-08

### 中文
- 修正：Fan Control 換成 .NET 10 版後讀不到 CPU 溫度。現在會自動判斷 Fan Control 是 .NET Framework 4.8 版還是 .NET 10 版，用對應的 .NET 載入。
- 修正：`lhm_lib\` 會刪掉 Fan Control 已經沒有的舊 DLL，避免換版本後誤載。

### English
- Fixed: CPU temperature was unavailable with the .NET 10 build of Fan Control. The program now detects whether Fan Control is the .NET Framework 4.8 or the .NET 10 build and loads it with the matching runtime.
- Fixed: DLLs that Fan Control no longer ships are removed from `lhm_lib\`, so they cannot be loaded by mistake after switching builds.

## [0.2.0] - 2026-12-01

### 中文
- 新增一鍵安裝腳本 `install.ps1`：找 Python、安裝相依套件、取出 CAM 字型、檢查水冷／CAM／Fan Control、建立開機自動執行。
- `install_autostart.ps1` 可用 `-Python` 指定要用哪一套 Python。

### English
- New one-step installer `install.ps1`: finds Python, installs dependencies, extracts the CAM fonts, checks the cooler, CAM and Fan Control, and sets up autostart.
- `install_autostart.ps1` accepts `-Python` to choose which Python to use.

## [0.1.0] - 2026-12-01

### 中文
第一個正式版本。
- LCD 畫面：液溫、單一／雙資訊圖、時鐘、圖片、GIF、GIF 背景資訊圖、輪播，版面依 CAM 原生預覽重建。
- RGB 燈效：CAM 的 20 種效果，含可選擇擷取裝置的音訊律動。
- 本機網頁控制台 `http://127.0.0.1:8780`：即時預覽、中英介面、每個設定都能還原預設、重新啟動按鈕。
- 設定檔分成兩份：預設範本 `config.example.json`，以及個人設定 `config.json`（不進 git，第一次執行時自動建立）。
- 與 Fan Control 共存：不送轉速指令；CPU 溫度會自動尋找 Fan Control，從 DLL 副本（`lhm_lib\`）載入，不鎖住 Fan Control 的檔案；Fan Control 更新後自動重新啟動並載入新版 DLL。
- 診斷工具 `tools/probe.py`。

### English
First release.
- LCD faces: liquid temperature, single / dual infographics, clocks, image, GIF, GIF-background infographics and carousel, rebuilt from CAM's own previews.
- RGB effects: all 20 CAM effects, including audio effects with a selectable capture device.
- Local web console at `http://127.0.0.1:8780`: live preview, Chinese/English UI, per-setting reset to default, Restart button.
- Settings are split into the default template `config.example.json` and your own `config.json` (not tracked by git, created on first run).
- Runs alongside Fan Control: no speed commands; CPU temperature finds Fan Control automatically and loads its DLLs from a copy (`lhm_lib\`) so Fan Control's files are never locked; after Fan Control updates, the program restarts on its own to load the new DLLs.
- Diagnostic tool `tools/probe.py`.

[0.2.1]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.2.1
[0.2.0]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.2.0
[0.1.0]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.1.0

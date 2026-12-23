# Kraken LCD：不用 NZXT CAM 也能控制 Kraken 2024 Plus 的 LCD 與 RGB

**中文** | [English](#kraken-lcd-control-the-kraken-2024-plus-lcd-and-rgb-without-nzxt-cam)

直接透過 USB 協定控制 NZXT Kraken 2024 Plus 的 LCD 畫面與風扇 RGB，畫面樣式與燈效照 NZXT CAM 重建，附本機網頁控制台。
程式**不送任何泵／風扇轉速指令**，可以和 [Fan Control](https://github.com/Rem0o/FanControl.Releases) 同時使用：轉速交給 Fan Control，畫面與燈光交給本程式。

LCD 畫面預覽：

![LCD 畫面預覽](docs/preview_all.png)

網頁控制台：

![網頁控制台](docs/console_zh.png)

> 非 NZXT 官方專案，與 NZXT 無任何關係；NZXT、Kraken、CAM 為 NZXT Inc. 的商標。使用風險自負。

## 功能
- **LCD 畫面**：液溫、單一資訊圖（環形／滿版填色）、雙資訊圖（長條／弧形）、時鐘（類比／數位／漸層數位）、圖片、GIF、GIF 背景資訊圖、輪播。
  - 版面依 CAM 渲染核心的原生 240×240 預覽逐像素量測重建。
  - 字型使用 CAM 內嵌的原廠字型，執行時從本機 CAM 安裝檔取出（本倉庫不附字型）。
  - 圖片與 GIF 保留原比例完整顯示，空白處補黑邊；網頁預覽與實機畫面一致。
- **RGB 燈效**：CAM 的 20 種效果。
  - 大部分效果交給水冷韌體自己跑動畫（HUE2 `0x2A 0x04`），動畫流暢、不佔 CPU。
  - 溫度監控、波浪、音訊律動（Audio Bass／Level）由電腦端逐格送出，受韌體限制最多每秒約 2.5 格。
  - 音訊律動可指定擷取哪個播放裝置（或跟隨 Windows 預設，拔插裝置、改預設會即時反映），並調整自動增益、靈敏度與雜訊門檻；Audio Level 可選每顆風扇各 8 格或兩顆串成 16 格；控制台有即時音量表。
- **讀值**：液溫、CPU／GPU 溫度、使用率、時脈；溫度可切換 °C／°F。
- **網頁控制台**：`http://127.0.0.1:8780`（只綁定本機），改設定約 0.3 秒後自動套用並顯示預覽；介面可切換中文／English，每個設定都能一鍵還原預設；頁首的「重新啟動」按鈕可直接重啟常駐程式（不必再按 UAC）。
- 拔線、睡眠喚醒後自動重連；LCD 每張畫面送兩次並確認回覆，避免殘影疊圖。

各功能與 CAM 的詳細對照見 [FEATURES.md](FEATURES.md)。版本與更新說明見 [Releases](https://github.com/avery-404/KrakenLCD/releases) 與 [CHANGELOG.md](CHANGELOG.md)。

## 需求
- Windows 10／11、Python 3.12。
- NZXT Kraken 2024 Plus（USB `1E71:3014`）。其他型號未測試。
- 已安裝 NZXT CAM（只用來取出字型，使用本程式時請**關閉 CAM**，否則兩邊會互搶裝置）。
- LCD 介面需要 WinUSB 驅動（安裝過 CAM 通常已具備）。
- CPU 溫度借用 Fan Control 資料夾內的 `LibreHardwareMonitorLib.dll`。會自動找 Fan Control：先看正在執行的 FanControl.exe 在哪，再找各本機硬碟的 `FanControl`、`Program Files\FanControl`、`Program Files (x86)\FanControl`；找不到時 CPU 溫度改顯示使用率。啟動時會把該資料夾的 DLL 複製到 `lhm_lib\`（已 gitignore）再從副本載入，**不直接載入原檔**，否則 Windows 鎖檔會讓 Fan Control 自動更新只做一半而壞掉；可用環境變數 `KRAKEN_LHM_DLL` 指定其他路徑。Fan Control 的 .NET Framework 4.8 版與 .NET 10 版都支援，會自動判斷；.NET 10 版需要安裝 .NET 10 桌面執行階段（x64）。
  - Fan Control 更新後會自動重啟：每 10 秒比對 Fan Control 資料夾 DLL 的檔名、大小與修改時間，有變動且約 30 秒內不再變（等更新完成）就自動重新啟動、載入新版副本；LCD 只會中斷約 1.5 秒。重啟原因記在 `fc_restart.log`（不納入版本控制）。

### 安裝
下載並解壓縮後，以**系統管理員** PowerShell 在程式資料夾內執行：
```
powershell -ExecutionPolicy Bypass -File install.ps1
```
它會找 Python、安裝相依套件、從 CAM 取出字型、檢查水冷／CAM／Fan Control，最後詢問要不要建立開機自動執行（加 `-Autostart` 或 `-NoAutostart` 可略過詢問）。可以重複執行，已完成的步驟會直接略過。

也可以手動安裝：
```
pip install -r requirements.txt
```

## 使用
```
python kraken_lcd.py run          # 常駐執行（依 config.json）
python kraken_lcd.py ui           # 開啟網頁控制台（常駐程式沒在跑會先啟動）
python kraken_lcd.py preview      # 輸出 preview.png，不碰水冷
python kraken_lcd.py status       # 液溫、泵／風扇轉速
python kraken_lcd.py rgb ff0000   # RGB 一次設成單色
python kraken_lcd.py rgb-fps      # 實測音樂等逐格燈效最快每秒幾格（先停掉常駐程式）
```
寫入裝置需要系統管理員權限；以系統管理員執行也才讀得到 CPU 溫度與即時時脈。

### 診斷與開發工具（`tools/`）
- `python tools/probe.py`：唯讀檢查水冷連線（HID 能否以共用模式開啟、WinUSB 介面是否存在、韌體版本、液溫與轉速），不改任何設定。畫面或燈光沒反應時先跑這個。
- 其他腳本（`compare_*.py`、`cam_variants.py`、`fit_text.py`）是開發時用來和 CAM 原廠畫面逐像素比對的，需要本機的 CAM 參考截圖（不在倉庫內），一般使用不需要。

### 開機自動執行
以系統管理員身分執行：
```
powershell -ExecutionPolicy Bypass -File install_autostart.ps1
```
會建立工作排程「KrakenLCD」，登入後 10 秒以最高權限啟動；加 `-Remove` 移除。排程以一般優先權執行；舊版建立的排程重新執行一次上面的指令即可更新。

**安全提醒**：排程以系統管理員權限執行這支程式。如果程式資料夾、Python 或它的套件放在一般使用者就能修改的位置（例如非系統槽的資料夾、只裝給目前使用者的 Python），電腦上以一般權限執行的其他程式就能改掉這些檔案，藉此取得管理員權限。另外，網頁控制台雖然只開放本機，但沒有密碼，本機的任何程式都能改設定。在意的話，把程式和 Python 都裝在只有系統管理員能寫入的位置，或不要設定開機自動執行。

**開機到程式啟動前**：LCD 與燈光由水冷韌體自己決定（通常是上一次的畫面或韌體預設），登入約 10 秒後程式啟動，才換成你的設定。

## 設定
所有設定存在 `config.json`，網頁控制台會直接改寫它；手動編輯存檔後也會立即套用。第一次執行時會從 `config.example.json`（預設值範本）自動建立 `config.json`；`config.json` 是個人設定，不納入版本控制。
圖片與 GIF 放在 `media/` 資料夾（不納入版本控制）。

### 音訊律動設定
- **擷取裝置**：預設跟隨 Windows 預設播放裝置，改預設會在約 2 秒內切過去；也可以指定某個裝置。指定的裝置拔掉時先改用預設裝置，接回後自動切回。清單每 3 秒自動更新。
- **自動增益**：依近期最大音量自動調整，小聲的歌也會亮滿；關閉後改用固定刻度。
- **靈敏度**：最後再乘上的倍率，太暗就調高。
- **雜訊門檻**：低於門檻一律當成安靜，沒播聲音燈還在跳就調高。
- 控制台的音量表顯示的是實際送到燈光的數值，沒播聲音時應該是空的。

### 程式關閉時
水冷會保持程式關閉前最後送出的畫面與燈光（韌體自己記住）；電腦端逐格送的效果（音訊、波浪、溫度監控）會停在最後一格。改了程式碼或設定異常時，可用控制台頁首的「重新啟動」。

## 已知限制
- Kraken 2024 Plus 韌體不支援切換到內建液溫畫面，「液溫」模式改由電腦端繪製。
- 韌體約每 0.3 秒才處理一次燈光指令，電腦端逐格送的效果（音訊律動、波浪）會有延遲感。
- Starry Night 韌體動畫的底色偏白；Wave 的韌體模式值未知，目前用電腦端逐格送。

## 授權
[MIT](LICENSE)

---

# Kraken LCD: control the Kraken 2024 Plus LCD and RGB without NZXT CAM

[中文](#kraken-lcd不用-nzxt-cam-也能控制-kraken-2024-plus-的-lcd-與-rgb) | **English**

Controls the NZXT Kraken 2024 Plus LCD and fan RGB directly over USB. Faces and effects are rebuilt to match NZXT CAM, and a local web console is included.
It **never sends pump or fan speed commands**, so it runs alongside [Fan Control](https://github.com/Rem0o/FanControl.Releases): Fan Control handles speeds, this tool handles the screen and lighting.

LCD face previews:

![LCD face previews](docs/preview_all.png)

Web console:

![Web console](docs/console_en.png)

> Not an official NZXT project and not affiliated with NZXT. NZXT, Kraken and CAM are trademarks of NZXT Inc. Use at your own risk.

## Features
- **LCD faces**: liquid temperature, single infographic (ring / full fill), dual infographic (bars / arcs), clocks (analog / digital / gradient digital), image, GIF, GIF-background infographics, carousel.
  - Layouts are rebuilt pixel by pixel from CAM's own 240×240 renderer previews.
  - Uses the fonts embedded in CAM, extracted at runtime from the local CAM install (no fonts are shipped in this repository).
  - Images and GIFs keep their aspect ratio with black bars; the web preview matches the LCD.
- **RGB effects**: all 20 CAM effects.
  - Most effects run as firmware animations (HUE2 `0x2A 0x04`): smooth and no CPU cost.
  - Temperature monitor, wave and audio effects (Audio Bass / Level) are streamed from the host, limited by the firmware to about 2.5 frames per second.
  - Audio effects can capture a specific playback device (or follow the Windows default; plugging/unplugging devices and changing the default take effect live), with auto gain, sensitivity and a noise gate; Audio Level can use 8 LEDs per fan or join both fans into one 16-LED bar; the console shows live level meters.
- **Readings**: liquid temperature, CPU/GPU temperature, load and clock; °C or °F.
- **Web console** at `http://127.0.0.1:8780` (localhost only); changes apply about 0.3 s after editing, with a live preview. The UI switches between Chinese and English, and every setting has a one-click reset to default; the Restart button in the header restarts the background program (no UAC prompt).
- Reconnects after unplugging or sleep; each LCD frame is sent twice and confirmed to avoid ghosting.

See [FEATURES.md](FEATURES.md) for the full comparison with CAM. Versions and release notes are in [Releases](https://github.com/avery-404/KrakenLCD/releases) and [CHANGELOG.md](CHANGELOG.md).

## Requirements
- Windows 10/11, Python 3.12.
- NZXT Kraken 2024 Plus (USB `1E71:3014`). Other models are untested.
- NZXT CAM installed (only to extract its fonts). **Keep CAM closed** while using this tool, or both will fight over the device.
- The LCD interface needs the WinUSB driver (usually present once CAM has been installed).
- CPU temperature uses `LibreHardwareMonitorLib.dll` from the Fan Control folder, found automatically: first where the running FanControl.exe lives, then `FanControl`, `Program Files\FanControl` and `Program Files (x86)\FanControl` on each local drive. If it is not found, CPU load is shown instead of temperature. On start the DLLs of that folder are copied to `lhm_lib\` (gitignored) and loaded from the copy, never from the original, because Windows file locks would leave Fan Control's self-update half-applied. Set the `KRAKEN_LHM_DLL` environment variable to use another path. Both the .NET Framework 4.8 and .NET 10 builds of Fan Control work and are detected automatically; the .NET 10 build needs the .NET 10 Desktop Runtime (x64).
  - Restarts automatically after Fan Control updates: every 10 seconds it compares the names, sizes and modification times of the DLLs in the Fan Control folder. When they change and then stay the same for about 30 seconds (the update has finished), the program restarts and loads the new copy; the LCD pauses for only about 1.5 seconds. Restarts are logged in `fc_restart.log` (not tracked by git).

### Install
After downloading and extracting, run this from the program folder in an **administrator** PowerShell:
```
powershell -ExecutionPolicy Bypass -File install.ps1
```
It finds Python, installs the dependencies, extracts the fonts from CAM, checks the cooler, CAM and Fan Control, and finally asks whether to set up autostart (pass `-Autostart` or `-NoAutostart` to skip the question). It is safe to run again; finished steps are skipped.

Or install manually:
```
pip install -r requirements.txt
```

## Usage
```
python kraken_lcd.py run          # run continuously (from config.json)
python kraken_lcd.py ui           # open the web console (starts the runner if needed)
python kraken_lcd.py preview      # write preview.png without touching the cooler
python kraken_lcd.py status       # liquid temperature, pump/fan speed
python kraken_lcd.py rgb ff0000   # set all RGB LEDs to one color
python kraken_lcd.py rgb-fps      # measure how fast per-frame effects (audio etc.) can update (stop the runner first)
```
Writing to the device needs administrator rights; running as administrator also lets it read CPU temperature and live clocks.

### Diagnostic and development tools (`tools/`)
- `python tools/probe.py`: read-only check of the cooler connection (whether HID opens in shared mode, whether the WinUSB interface exists, firmware version, liquid temperature and speeds). It changes nothing; run it first if the screen or lighting does not respond.
- The other scripts (`compare_*.py`, `cam_variants.py`, `fit_text.py`) were used during development to compare faces pixel by pixel with CAM's own renders. They need local CAM reference captures that are not in the repository, so normal use does not need them.

### Autostart
Run as administrator:
```
powershell -ExecutionPolicy Bypass -File install_autostart.ps1
```
This creates a scheduled task "KrakenLCD" that starts with highest privileges 10 seconds after you log in; add `-Remove` to uninstall. The task runs at normal priority; if you created it with an older version, run the command above once more to update it.

**Security note**: the task runs this program with administrator rights. If the program folder, Python or its packages are in a location a standard user can modify (for example a folder on a non-system drive, or a per-user Python install), other programs running without elevation on this computer could change those files and gain administrator rights. Also, the web console is limited to the local machine but has no password, so any local program can change the settings. If that matters to you, install both the program and Python where only administrators can write, or do not enable autostart.

**Before the program starts at boot**, the LCD and lighting are whatever the cooler firmware shows (usually the last image or the firmware default). About 10 seconds after login the program takes over with your settings.

## Configuration
All settings live in `config.json`. The web console writes to it, and manual edits apply as soon as the file is saved. On first run, `config.json` is created from `config.example.json` (the default template); `config.json` holds your own settings and is not tracked by git.
Put images and GIFs in the `media/` folder (not tracked by git).

### Audio effect settings
- **Capture device**: follows the Windows default playback device by default and switches within about 2 seconds when the default changes; you can also pick a specific device. If that device is unplugged the default is used until it is reconnected, then it switches back. The list refreshes every 3 seconds.
- **Auto gain**: scales to the recent peak volume so quiet songs still reach full brightness; when off, a fixed scale is used.
- **Sensitivity**: a final multiplier; raise it if the lights are too dim.
- **Noise gate**: anything below it counts as silence; raise it if the lights move with nothing playing.
- The console meters show the values actually sent to the lights and should be empty when nothing is playing.

### When the program is closed
The cooler keeps the last image and lighting the program sent (the firmware remembers them); host-streamed effects (audio, wave, temperature monitor) freeze on their last frame. Use the Restart button in the console header after updating the code or if something looks wrong.

## Known limitations
- The Kraken 2024 Plus firmware cannot switch to its built-in liquid screen, so liquid mode is drawn on the host.
- The firmware only processes a lighting command about every 0.3 s, so host-streamed effects (audio, wave) feel laggy.
- The Starry Night firmware animation has a whitish background; the firmware mode value for Wave is unknown, so it is streamed from the host.

## License
[MIT](LICENSE)

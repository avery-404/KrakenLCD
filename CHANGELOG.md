# 更新紀錄 / Changelog

版本號採用 [語意化版本](https://semver.org/lang/zh-TW/)：`主版本.次版本.修訂`。1.0 之前，次版本代表新增功能，修訂代表修正。
Versions follow [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`). Before 1.0, MINOR adds features and PATCH fixes bugs.

## [0.2.3] - 2026-12-25

### 中文
- 修正：`config.json` 手改出錯（語法、型別、把數字寫成文字、存成含 BOM 的檔案）時，不再讓程式反覆當掉重連。讀不進來就沿用目前畫面並記一次紀錄，看不懂的欄位改用預設值；網頁控制台開啟時會提示格式錯誤。
- 修正：單一畫面的內容出錯（圖檔損毀、設定值不對）時改顯示液溫畫面，燈效設定出錯時只暫停燈效，不再影響整支程式。
- 修正：裝置不回應時不會再永遠卡住（LCD 傳圖加上 2 秒逾時），連續 5 張畫面傳不出去就重新連線；重連時不會多出燈效執行緒，相同的錯誤不再每 3 秒寫一次紀錄。
- 修正：讀不到亮度／方向時不再寫入預設值蓋掉你的設定，改為稍後再試。
- 修正：睡眠喚醒後韌體燈效會重新送出；紀錄會寫出暫停期間電腦實際睡了幾秒。
- 修正：網頁控制台換燈效時保留音訊相關設定；回到分頁時重新讀取設定，避免用舊內容蓋掉手動修改。
- 修正：圖片找不到而改顯示液溫畫面時，液溫數值會正常更新；開機時顯示卡感測器還沒準備好會再重試。
- 資源：記憶體占用大幅下降（實測 numpy 的承諾記憶體由約 627 MB 降到 17 MB）；GIF 只解碼一次，輪播換頁不再重讀。
- 修正：CPU 或顯示卡感測器偶爾要等十幾秒才回應時，LCD 畫面不再跟著停住。感測器改在背景讀取（CPU 與顯示卡各自獨立），畫面使用最近一次的數值；超過 30 秒沒有新數值就顯示為讀不到。
- 效能紀錄：畫面更新或感測器讀取超過 3 秒時，記下時間花在哪一步、哪個感測器；每分鐘的紀錄也加上 CPU 與顯示卡感測器的最長讀取時間。
- 排程以一般優先權執行（原本低於一般）。已建立排程的人重新執行一次 `install_autostart.ps1` 即可更新。

### English
- Fixed: mistakes in a hand-edited `config.json` (syntax, wrong types, numbers written as text, a file saved with a BOM) no longer make the program crash and reconnect in a loop. If the file cannot be read, the current screen is kept and the problem is logged once; unreadable fields fall back to defaults, and the web console reports a format error when opened.
- Fixed: an error in one face (damaged image, bad value) now shows the liquid temperature face instead, and an error in the lighting settings only pauses the lighting, without affecting the rest of the program.
- Fixed: an unresponsive device can no longer hang the program forever (LCD transfers time out after 2 s); after 5 frames in a row fail, it reconnects. Reconnecting no longer leaves extra lighting threads behind, and the same error is no longer logged every 3 seconds.
- Fixed: when brightness or orientation cannot be read, defaults are no longer written over your settings; it tries again later.
- Fixed: firmware lighting effects are re-sent after the computer wakes up, and the log records how long the computer actually slept during a pause.
- Fixed: changing effects in the web console keeps the audio settings; returning to the tab reloads the settings so manual edits are not overwritten with stale values.
- Fixed: the liquid temperature updates when a missing image falls back to the liquid face; GPU sensors that are not ready at startup are retried.
- Resources: much lower memory use (measured: numpy's committed memory fell from about 627 MB to 17 MB); GIFs are decoded once instead of on every carousel page change.
- Fixed: the LCD no longer freezes when the CPU or GPU sensors occasionally take more than ten seconds to respond. Sensors are now read in the background (CPU and GPU independently) and the screen uses the latest value; after 30 s without a new value it is shown as unavailable.
- Logging: when a screen update or a sensor read takes more than 3 s, the log shows which step or sensor took the time; the per-minute line also includes the longest CPU and GPU sensor read.
- The scheduled task now runs at normal priority (previously below normal). If you already created it, run `install_autostart.ps1` once more to update it.

## [0.2.2] - 2026-12-14

### 中文
- 安全：網頁控制台的 POST（儲存設定、重新啟動、上傳）會檢查 Origin，別的網站無法在背景改設定或寫檔。
- 效能：LCD 畫面繪製快 2～14 倍，畫面逐像素和之前相同。只在圖形實際所在的範圍內計算，固定不變的底環與漸層改用快取。類比時鐘每張從約 380 ms 降到約 30 ms，資訊圖約 50～110 ms（原本 140～320 ms）。
- 效能：和上一張完全相同的畫面不再重送（例如數位時鐘一分鐘才變一次），仍每 10 秒重送一次，防止裝置自己重置後畫面消失。`config.json` 可用 `"lcd_resend_s"` 調整秒數，設 `0` 恢復每次都送。
- 效能：CPU 溫度、使用率、時脈共用同一次 LibreHardwareMonitor 更新（0.5 秒內只讀一次），不再每個讀值各讀一次。
- 效能：音訊燈效在沒有聲音時，重開擷取的間隔從固定 5 秒逐次拉長到最多 60 秒（有聲音就恢復），減少反覆重新初始化音訊裝置。換預設裝置、拔插裝置照常即時切換。
- RGB：LCD 傳圖時只在每一次完整傳輸期間佔住裝置，雙送與重送之間會讓 RGB 先送。逐格燈效（音樂、溫度、自訂每顆）最久只等一次傳圖（原本雙送時要等兩次），比較不會一頓一頓。韌體燈效本來就由韌體自己跑，不受影響。
- 新增 `python kraken_lcd.py rgb-fps`：實測逐格燈效（音樂、溫度、自訂每顆）在你的水冷上最快每秒幾格，並印出每格 HID 寫入時間。另外測韌體「固定顏色」封包能送多快。先停掉常駐程式再跑。
- 新選項 `"audio_bass_hw": true`（預設關）：音訊低音燈效改用韌體固定色封包送，每秒最多 5 格（`"hw_max_fps"` 可調），是逐格封包的兩倍。實測 Kraken 2024 Plus：逐格封包每秒 3 格以內正常、3.3 卡頓、3.6 以上不動；固定色封包每秒 6 格以內正常、10 以上不動。
- 逐格燈效的速率上限可在 `config.json` 的 `rgb` 區段用 `"stream_max_fps"` 調整（預設 2.5，不變）。網頁控制台換燈效或還原預設時會保留這個設定（以及下面的 `hw_max_fps`、`audio_bass_hw`）。
- 音樂燈效：改取「上一格到現在的最大音量」（峰值保持），兩格之間的鼓點不會被漏掉。`"audio_peak_hold": false` 可恢復只取送出當下的音量。
- 每分鐘的效能紀錄多記兩項：使用音訊燈效時「音訊擷取因沒聲音累計重開次數」，以及 RGB 是韌體燈效還是逐格送出、逐格送出時一格最久花多少毫秒。
- 新增 `tests/`：`python -m unittest discover -s tests` 檢查新寫法和原本的繪圖結果逐像素相同，以及 RGB 不會插進 LCD 傳圖中間、最多只等一次傳圖。

### English
- Security: web console POST requests (save settings, restart, upload) now check Origin, so other websites cannot change settings or write files in the background.
- Performance: LCD faces render 2–14× faster with pixel-identical output. Drawing is limited to where each shape actually is, and the static track ring and gradients are cached. The analog clock went from about 380 ms to about 30 ms per frame; infographics take about 50–110 ms (previously 140–320 ms).
- Performance: a frame identical to the previous one is no longer re-sent (for example, the digital clock only changes once a minute). It is still re-sent every 10 seconds in case the device resets. Set `"lcd_resend_s"` in `config.json` to change this, or `0` to send every frame as before.
- Performance: CPU temperature, load and clock now share one LibreHardwareMonitor update (at most once every 0.5 s) instead of one update per reading.
- Performance: while nothing is playing, the audio effects now back off reopening the capture from every 5 s up to every 60 s (back to 5 s once sound returns), so the audio devices are not re-initialised over and over. Changes of the default device and plugging or unplugging devices are still picked up right away.
- RGB: an LCD frame now holds the device only during each complete transfer, and lets RGB go first between the two copies of a double-sent frame and between retries. Per-frame effects (audio, temperature, custom per-LED colours) wait for at most one transfer instead of two, so they stutter less. Firmware effects are animated by the device itself and are unaffected.
- New `python kraken_lcd.py rgb-fps`: measures how many frames per second per-frame effects (audio, temperature, custom per-LED colours) can reach on your cooler, and prints the HID write time per frame. It also measures how fast the firmware fixed-colour packet can be sent. Stop the runner before using it.
- New option `"audio_bass_hw": true` (off by default): Audio Bass sends the firmware fixed-colour packet instead of per-frame packets, at up to 5 frames per second (`"hw_max_fps"`), twice the per-frame rate. Measured on a Kraken 2024 Plus: per-frame packets work up to 3 fps, stutter at 3.3 and stop at 3.6 and above; fixed-colour packets work up to 6 fps and stop at 10 and above.
- The rate limit for per-frame effects can be set with `"stream_max_fps"` in the `rgb` section of `config.json` (default 2.5, unchanged). The web console keeps this setting (and `hw_max_fps` / `audio_bass_hw` below) when you switch effects or reset to defaults.
- Audio effects now use the loudest level since the previous frame (peak hold), so beats between two frames are not missed. Set `"audio_peak_hold": false` to use the level at the moment of sending, as before.
- The per-minute performance log line now includes how many times the audio capture was reopened because of silence (when an audio effect is in use), whether RGB is a firmware effect or sent frame by frame, and the longest time one RGB frame took to send.
- New `tests/`: `python -m unittest discover -s tests` checks that the new drawing code produces exactly the same pixels as before, and that RGB never cuts into an LCD transfer and waits for at most one.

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

[0.2.3]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.2.3
[0.2.2]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.2.2
[0.2.1]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.2.1
[0.2.0]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.2.0
[0.1.0]: https://github.com/avery-404/KrakenLCD/releases/tag/v0.1.0

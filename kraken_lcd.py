# -*- coding: utf-8 -*-
"""
kraken_lcd.py：取代 NZXT CAM 的 Kraken 2024 Plus LCD＋RGB 控制程式（與 Fan Control 共存）

用法：
  python kraken_lcd.py run                 依 config.json 持續顯示 LCD 與 RGB（改存 config.json 立即套用），
                                           並提供網頁控制台 http://127.0.0.1:8780
  python kraken_lcd.py ui                  開啟網頁控制台（常駐程式沒在跑會先啟動）
  python kraken_lcd.py run --mode clock    臨時覆寫 LCD 模式（不改 config.json）
  python kraken_lcd.py liquid              切回韌體內建液溫畫面
  python kraken_lcd.py brightness 80       設 LCD 亮度 0–100
  python kraken_lcd.py orientation 270     設裝置方向 0/90/180/270
  python kraken_lcd.py rgb ff0000          RGB 全部設成單一顏色（一次性，不需常駐）
  python kraken_lcd.py rgb-test            RGB 依序亮紅、綠、藍、逐顆，用來目視確認
  python kraken_lcd.py rgb-fps             實測逐格燈效（音樂等）最快每秒幾格（先停掉背景程式）
  python kraken_lcd.py status              顯示液溫、泵／風扇轉速、LCD 設定
  python kraken_lcd.py preview             依 config.json 輸出 preview.png（不碰水冷）

config.json 的 "mode"（與 CAM 的 LCD 模式對應）：
  liquid    韌體內建液溫畫面        single   單一資訊圖（"single" 區段）
  dual      雙資訊圖（"dual"）       clock    時鐘（"clock"）
  image     靜態圖片（"image"）      gif      動畫 GIF（"gif"）
  carousel  輪播（"carousel"：duration_ms＋faces 清單，每個 face 自帶 "type"）
single／dual 可設 "gif_background" → GIF 背景＋讀數（CAM 的 GIF Infographic）。
RGB 設定在 "rgb" 區段，效果清單見 rgb.py／FEATURES.md。

讀值 key（同 CAM monitoringKey）：LiquidTemp、CPUTemp、CPULoad、CPUFrequency、GPUTemp、GPULoad、GPUFrequency
CPU 溫度與即時時脈需以管理員執行（LibreHardwareMonitor 限制），否則 CPU 溫度改顯示使用率。
"""
import argparse
import contextlib
import ctypes
import datetime
import json
import logging
import logging.handlers
import os
import signal
import sys
import threading
import time

# numpy 底下的 OpenBLAS 一載入就依 CPU 核心數預留緩衝（20 個邏輯核心約多占 600 MB 承諾記憶體），
# 這支程式沒有需要多執行緒矩陣運算的地方。必須在任何模組載入 numpy 之前設定。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from PIL import Image, ImageSequence

import render
import rgb
from kraken_device import KrakenLCD, image_to_rgb565

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")                   # 使用者自己的設定（不進 git）
CONFIG_EXAMPLE_PATH = os.path.join(HERE, "config.example.json")   # 預設設定範本（進 git）
LOG_PATH = os.path.join(HERE, "kraken_lcd.log")

_LOG = logging.getLogger("kraken_lcd")
_stop = False  # 收到 Ctrl+C／結束訊號時設為 True，主迴圈結束並切回液溫畫面

RECONNECT_S = 3.0      # 裝置錯誤後幾秒重連
SLOW_STEP_S = 3.0      # 一次畫面更新超過幾秒就記分段耗時（追查卡頓用；平常約 0.3 秒）
LCD_RETRY_S = 10.0     # 亮度／方向讀不到時，隔幾秒再試

LABELS = {"LiquidTemp": "Liquid", "CPUTemp": "CPU", "CPULoad": "CPU", "CPUFrequency": "CPU",
          "GPUTemp": "GPU", "GPULoad": "GPU", "GPUFrequency": "GPU"}


# ---------- 共用工具 ----------
def setup_logging(verbose=False):
    """同時輸出到主控台（若有）與 kraken_lcd.log（最多 1MB×2 份）。"""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    if sys.stdout is not None:  # pythonw 執行時沒有主控台
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(sh)


def single_instance():
    """Windows 具名 Mutex：只允許一個 run（兩個程式同時推畫面會互相蓋掉）。回傳 None 表示已有另一個在跑。"""
    h = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\KrakenLcdRunner")
    # 183 = 已存在；5 = 拒絕存取（另一份以系統管理員身分執行時，一般權限開不了它的 Mutex，也代表已在執行）
    if ctypes.windll.kernel32.GetLastError() in (183, 5) or not h:
        return None
    return h


def ensure_config():
    """config.json 不存在時（剛下載、第一次執行），從 config.example.json 複製一份當起點。"""
    if not os.path.exists(CONFIG_PATH) and os.path.exists(CONFIG_EXAMPLE_PATH):
        import shutil
        shutil.copyfile(CONFIG_EXAMPLE_PATH, CONFIG_PATH)
        _LOG.info("找不到 config.json，已從 config.example.json 建立")


_WARNED = set()        # 已經記過的警告（同樣的問題只記一次，避免洗掉舊紀錄）；重新載入設定時清空


def _warn_once(msg, exc_info=False):
    if msg not in _WARNED:
        _WARNED.add(msg)
        _LOG.warning("%s", msg, exc_info=exc_info)


def _check_numbers(d, keys, where=""):
    """d 裡的數值欄位看不懂時（例如手改成文字）拿掉，讓程式用預設值。"""
    for key, cast in keys:
        if d.get(key) is None:
            continue
        try:
            d[key] = cast(d[key])           # "90" 這種寫成文字的數字順便轉好
        except (TypeError, ValueError, OverflowError):
            _warn_once("config.json 的 %s%s 值 %r 看不懂，改用預設值" % (where, key, d[key]))
            del d[key]


def sanitize_config(cfg):
    """
    檢查手改 config.json 常見的錯誤（型別不對、數字寫成文字），有問題的欄位拿掉改用預設值。
    畫面與燈效內部的其他欄位不在這裡一一檢查：出錯時由各自的容錯處理（見 FacePlayer、RgbThread）。
    """
    if not isinstance(cfg, dict):
        raise ValueError("config.json 最外層必須是 {…} 物件")
    for key in ("carousel", "single", "dual", "clock", "image", "gif", "rgb"):
        if key in cfg and not isinstance(cfg[key], dict):
            _warn_once("config.json 的 %s 應該是 {…} 物件，略過" % key)
            del cfg[key]
    _check_numbers(cfg, (("interval_s", float), ("brightness", int), ("orientation", int), ("rotation", int),
                         ("lcd_resend_s", float), ("temp_min", float), ("temp_max", float),
                         ("cpu_freq_max", float), ("gpu_freq_max", float)))
    car = cfg.get("carousel")
    if car is not None:
        _check_numbers(car, (("duration_ms", float),), "carousel.")
        faces = car.get("faces")
        if faces is not None:
            good = [f for f in faces if isinstance(f, dict)] if isinstance(faces, list) else []
            if not isinstance(faces, list) or len(good) != len(faces):
                _warn_once("config.json 的 carousel.faces 有不是畫面設定的項目，略過")
            car["faces"] = good
    return cfg


def load_config():
    ensure_config()
    # utf-8-sig：舊版記事本存檔會加 BOM，直接用 utf-8 讀會失敗
    with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
        return sanitize_config(json.load(f))


def raise_priority():
    """工作排程預設用優先權 7（低於一般）啟動程式，電腦忙時畫面容易被排擠：調回一般。"""
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        h = k32.GetCurrentProcess()
        if k32.GetPriorityClass(h) in (0x4000, 0x0040):      # BELOW_NORMAL、IDLE
            k32.SetPriorityClass(h, 0x0020)                  # NORMAL
    except (AttributeError, OSError) as e:
        _LOG.debug("無法調整優先權：%s", e)


def _slept_seconds():
    """
    開機以來電腦處於睡眠／休眠的總秒數（GetTickCount64 含睡眠時間、QueryUnbiasedInterruptTime 不含，相減即得）。
    用來分辨「偵測到暫停」是電腦真的睡了，還是程式自己卡住。拿不到回傳 None。
    """
    try:
        k32 = ctypes.windll.kernel32
        k32.GetTickCount64.restype = ctypes.c_ulonglong
        t = ctypes.c_ulonglong()
        if not k32.QueryUnbiasedInterruptTime(ctypes.byref(t)):
            return None
        return k32.GetTickCount64() / 1000.0 - t.value / 1e7
    except (AttributeError, OSError):
        return None


def _on_signal(*_):
    global _stop
    _stop = True


_restart = False   # 網頁控制台按了「重新啟動」：主迴圈結束後自己再開一個新程序
_MUTEX = None      # 單一實例 Mutex 的 handle（重新啟動前要先關掉，新程序才拿得到）


def _request_restart():
    """網頁控制台呼叫：結束主迴圈，結束後由 main() 重新啟動程序。"""
    global _stop, _restart
    _restart = True
    _stop = True


def _spawn_self(args):
    """關掉 Mutex，以相同參數另開一個獨立的新程序（子程序承襲目前的系統管理員權限）。"""
    import subprocess
    if _MUTEX:
        ctypes.windll.kernel32.CloseHandle(_MUTEX)
    # --old-pid：新程序要等這個舊程序完全結束才載入 DLL 副本（舊程序還占著副本時會複製失敗）
    cmd = [sys.executable, os.path.abspath(__file__), "run", "--restarted", "--old-pid", str(os.getpid())]
    if args.mode:
        cmd += ["--mode", args.mode]
    if args.verbose:
        cmd.append("-v")
    try:
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：與目前程序脫鉤，舊程序結束不影響新程序
        subprocess.Popen(cmd, cwd=HERE, creationflags=0x00000008 | 0x00000200, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _LOG.info("重新啟動：已開啟新的常駐程式")
    except Exception as e:
        # 備援：交給工作排程（以最高權限執行；目前這個程序即將結束，所以排程不會被「已在執行」擋下）
        _LOG.warning("重新啟動失敗（%s），改用工作排程啟動", e)
        subprocess.run(["schtasks", "/Run", "/TN", "KrakenLCD"], capture_output=True)


# ---------- Fan Control 更新後自動重啟 ----------
FC_POLL_S = 10            # 多久比對一次 Fan Control 資料夾的指紋
FC_STABLE_POLLS = 3       # 指紋和啟動時不同、且連續這麼多次都一樣（約 30 秒，等更新器換完檔）才重啟
FC_RESTART_LOG = os.path.join(HERE, "fc_restart.log")   # 重啟原因紀錄（不進 git）


def _fc_log(msg):
    """把 Fan Control 監看的事件寫進 fc_restart.log（含時間與 PID），同時寫進主紀錄。"""
    _LOG.info(msg)
    try:
        with open(FC_RESTART_LOG, "a", encoding="utf-8") as f:
            f.write("%s PID %d %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), msg))
    except OSError:
        pass


def fc_update_watch_thread(baseline):
    """
    背景執行緒：Fan Control 更新後，sensors 已載入的是舊版 DLL 副本，新版要重新啟動才會載入。
    每 FC_POLL_S 秒取一次指紋；和啟動時（baseline）不同、且連續 FC_STABLE_POLLS 次都相同才重啟，
    避免更新器換檔途中就重啟。重啟走既有的 _request_restart()（主迴圈收尾後由 _spawn_self 開新程序），
    新程序會重新取 baseline，所以不會一直重啟。任何例外都記下來並繼續監看，執行緒不會默默結束。
    """
    from sensors import fc_signature

    def nap(sec):
        """分段睡；程式正常結束時很快跳出（回傳 False）。已要求重啟時不跳出，才能在重啟卡住時記錄並重試。"""
        for _ in range(int(sec * 10)):
            if _stop and not _restart:
                return False
            time.sleep(0.1)
        return True

    last, same = None, 0
    while nap(FC_POLL_S):
        try:
            cur = fc_signature()
            if cur is None:                         # 更新途中讀不到：略過這一輪
                continue
            if baseline is None:                    # 啟動時讀不到 Fan Control：以第一次讀到的為準
                baseline = cur
                continue
            if cur == baseline:
                last, same = None, 0
                continue
            same = same + 1 if cur == last else 1
            last = cur
            if same < FC_STABLE_POLLS:
                continue
            changed = sorted({n for n, _, _ in set(cur) ^ set(baseline)})
            _fc_log("Fan Control 檔案有變動，重新啟動以載入新版 DLL：%s%s（共 %d 個）"
                    % ("、".join(changed[:5]), "…" if len(changed) > 5 else "", len(changed)))
            _request_restart()
            # 正常情況下主迴圈幾秒內就結束、程序換新，這個執行緒會跟著舊程序消失。
            # 60 秒後還在＝重啟卡住：記錄下來並重新計時，約 30 秒後會再要求一次。
            if not nap(60):
                return
            _fc_log("重新啟動沒有完成（主迴圈 60 秒內沒有結束），稍後再試")
            last, same = None, 0
        except Exception as e:
            _fc_log("Fan Control 更新監看出錯（繼續監看）：%r" % (e,))


# ---------- 讀值 ----------
class SensorHub:
    """
    感測器的背景讀取與共用快取：常駐迴圈、RGB 執行緒與網頁控制台都透過它取值。

    底層讀取（LibreHardwareMonitor、NVML）偶爾會等上十幾秒，所以放在背景執行緒，取值的人只拿最近一次的結果，
    不會跟著卡住。CPU 與顯示卡各一條執行緒：其中一個卡住時另一個照常更新，耗時也分開記。
    只讀最近有人要的項目，沒用到的不讀。
    """
    KEYS = ["LiquidTemp", "CPUTemp", "CPULoad", "CPUFrequency", "GPUTemp", "GPULoad", "GPUFrequency"]
    GROUPS = {"CPU": "CPU 感測器", "GPU": "顯示卡感測器"}      # 讀值名稱開頭 → 紀錄裡的稱呼

    PERIOD_S = 0.8      # 背景多久讀一輪（秒）
    ACTIVE_S = 60.0     # 超過這麼久沒人要的項目就不再讀
    MAX_AGE_S = 30.0    # 數值超過這麼舊就不顯示（寧可空白，也不要一直顯示過時的溫度）
    WAIT_S = 0.3        # 還沒有可用的數值時，取值的人最多等這麼久
    SLOW_S = 3.0        # 一輪讀超過幾秒就記一筆

    def __init__(self, sensors):
        self.s = sensors
        self.status = None          # 最近一次水冷狀態（液溫來源）
        self.cond = threading.Condition()   # 保護下面這些資料；有新數值或新需求時通知
        self.values = {}            # key → (讀到的時間, (數值, 單位))
        self.wanted = {}            # key → 最近一次有人要的時間
        self.started = {}           # 組別 → 這一輪開始的時間（沒在讀就沒有這一項）
        self.peaks = dict.fromkeys(self.GROUPS, 0.0)    # 各組一輪最長耗時（效能紀錄用）
        self.alive = True
        self.threads = []
        if sensors:
            self.threads = [threading.Thread(target=self._worker, args=(g,), daemon=True, name="sensor-" + g)
                            for g in self.GROUPS]
            for t in self.threads:
                t.start()

    # ---------- 背景執行緒 ----------
    def _worker(self, group):
        """一組感測器的讀取迴圈。"""
        while True:
            with self.cond:
                keys = self._due(group)
                while self.alive and not keys:
                    self.cond.wait(self.PERIOD_S)
                    keys = self._due(group)
                if not self.alive:
                    return
                t0 = self.started[group] = time.monotonic()
            cpu0, parts = time.thread_time(), []
            for key in keys:
                t1 = time.monotonic()
                try:
                    v = self.s.read(key)
                except Exception as e:
                    _warn_once("%s 讀取失敗：%s" % (key, e))
                    v = (None, self._unit(key))
                now = time.monotonic()
                parts.append("%s %.1f" % (key, now - t1))
                with self.cond:                       # 讀到一項就先交出去，不必等整組讀完
                    self.values[key] = (now, v)
                    self.cond.notify_all()
            spent = time.monotonic() - t0
            with self.cond:
                self.started.pop(group, None)
                self.peaks[group] = max(self.peaks[group], spent)
            if spent >= self.SLOW_S:                  # 不影響畫面，但要知道是誰慢
                _LOG.info("%s讀取花了 %.1f 秒（%s 秒；本執行緒 CPU %.1f 秒）", self.GROUPS[group], spent,
                          "、".join(parts), time.thread_time() - cpu0)

    def _due(self, group):
        """這一組現在該讀的項目：最近有人要，而且上次讀已超過 PERIOD_S。呼叫時要持有 cond。"""
        now = time.monotonic()
        return [k for k, t in self.wanted.items() if k.startswith(group) and now - t <= self.ACTIVE_S
                and (k not in self.values or now - self.values[k][0] >= self.PERIOD_S)]

    # ---------- 取值 ----------
    @staticmethod
    def _unit(key):
        """讀不到數值時用的單位。"""
        return "%" if key.endswith("Load") else "GHz" if key.endswith("Frequency") else "°"

    def _usable(self, key):
        """還不算太舊的數值；沒有就回傳 None。呼叫時要持有 cond。"""
        hit = self.values.get(key)
        return hit[1] if hit and time.monotonic() - hit[0] <= self.MAX_AGE_S else None

    def read(self, key, status=None):
        """取最近一次的 (數值, 單位)。第一次要這個項目時最多等 WAIT_S，之後不等。"""
        if status:
            self.status = status
        if key == "LiquidTemp":                       # 液溫由主迴圈從水冷讀，不經過背景執行緒
            return (self.status or {}).get("liquid"), "°"
        group = key[:3]
        if not self.threads or group not in self.GROUPS:
            return None, self._unit(key)
        with self.cond:
            self.wanted[key] = time.monotonic()
            v = self._usable(key)
            if v is None:
                self.cond.notify_all()                # 叫醒背景執行緒馬上讀
                if self.busy(group) < self.WAIT_S:    # 已經卡住了就不用等
                    self.cond.wait_for(lambda: self._usable(key) is not None, self.WAIT_S)
                    v = self._usable(key)
        return v if v is not None else (None, self._unit(key))

    def busy(self, group):
        """這一組目前這一輪已經讀了幾秒；沒在讀回傳 0。"""
        t = self.started.get(group)
        return 0.0 if t is None else time.monotonic() - t

    def take_peaks(self):
        """上次呼叫到現在，各組一輪最長花幾秒（還沒讀完的也算）；取出後歸零。"""
        with self.cond:
            out = {g: max(self.peaks[g], self.busy(g)) for g in self.GROUPS}
            self.peaks = dict.fromkeys(self.GROUPS, 0.0)
        return out

    def snapshot(self):
        """所有讀值目前的數值（給網頁顯示）。"""
        return {k: list(self.read(k)) for k in self.KEYS}

    def close(self):
        """停掉背景執行緒並關閉底層感測器（LibreHardwareMonitor、NVML）。"""
        with self.cond:
            self.alive = False
            self.cond.notify_all()
        for t in self.threads:
            t.join(1.0)
        # 還卡在讀取裡就不要關底層（會存取到已釋放的東西）；程式結束時系統會回收
        if self.s and not any(t.is_alive() for t in self.threads):
            self.s.close()


def make_reading(rcfg, cfg, sensors, status):
    """依 reading 設定（key＋配色）取數值，包成 render.Reading；溫度依 temperature_unit 換算 °F。"""
    rcfg = rcfg if isinstance(rcfg, dict) else {}
    key = rcfg.get("key", "LiquidTemp")
    v, unit = sensors.read(key, status) if sensors else (None, "°")
    label = rcfg.get("label") or LABELS.get(key, key)
    if unit == "°":
        lo, hi = cfg.get("temp_min", 0), cfg.get("temp_max", 100)
        if str(cfg.get("temperature_unit", "C")).upper() == "F":
            f = lambda c: None if c is None else c * 9 / 5 + 32
            v, lo, hi = f(v), f(lo), f(hi)
    elif unit == "GHz":
        lo, hi = 0, cfg.get("cpu_freq_max" if key.startswith("CPU") else "gpu_freq_max", 6.0)
    else:
        lo, hi = 0, 100
    return render.Reading(v, unit, label, lo, hi, rcfg.get("color", "#FFFFFF"), rcfg.get("text_color", "#FFFFFF"),
                          rcfg.get("outline"), rcfg.get("text_outline"))      # 數值／標籤外框色（空＝無）


def face_readings(face, cfg, sensors, status):
    """依畫面類型取 1～3 個讀值。"""
    if face.get("type") == "single":
        return [make_reading(face.get("reading"), cfg, sensors, status)]
    if face.get("type") == "dual":
        return [make_reading(face.get("reading1"), cfg, sensors, status),
                make_reading(face.get("reading2"), cfg, sensors, status)]
    if face.get("type") == "triple":
        return [make_reading(face.get(k), cfg, sensors, status) for k in ("reading1", "reading2", "reading3")]
    return []


# 「液溫」模式的畫面：Kraken 2024 Plus 的韌體不支援切換到內建液溫畫面（0x38 切換指令沒反應、畫面停在上一張；
# liquidctl PR 912 也指出這台沒有實作 bucket 相關指令），所以改由電腦端畫：
# 用 CAM 單一資訊圖的預設樣式顯示液溫（與網頁控制台「單一資訊圖」的預設值相同）
LIQUID_FACE = {"type": "single", "style": "radial-fill-v2",
               "reading": {"key": "LiquidTemp", "color": "#FFFFFF", "text_color": "#FFFFFF"},
               "colors": ["#6B00DE", "#D600BF"],
               "ring_gradient": [[0, "#00ff00"], [50, "#ffff00"], [100, "#ff0000"]],
               "use_ring_gradient": False, "background": "#000000",
               "logo": {"enable": True, "color": "#FFFFFF"}, "gif_background": ""}


def face_needs_liquid(face):
    if face.get("type", "liquid") == "liquid":
        return True
    keys = [face[k].get("key") for k in ("reading", "reading1", "reading2", "reading3")
            if isinstance(face.get(k), dict)]
    return "LiquidTemp" in keys


def fit_image(im, size=(240, 240)):
    """
    圖片／GIF 縮放：保留原比例完整放進 240x240，多出來的地方補黑邊（4:3 照片會上下留黑）。
    實機與網頁預覽都用這個函式，兩邊一定一致。
    """
    im = im.convert("RGB")
    if im.size == size:
        return im
    k = min(size[0] / im.width, size[1] / im.height)
    w, h = max(1, round(im.width * k)), max(1, round(im.height * k))
    out = Image.new("RGB", size, (0, 0, 0))
    out.paste(im.resize((w, h), Image.LANCZOS), ((size[0] - w) // 2, (size[1] - h) // 2))
    return out


def rotate(img, cfg):
    """
    軟體旋轉（對應 CAM 的 LCD rotation 設定，單位度、與 CAM 同號；CAM 目前為 -90）。
    與裝置本身的方向設定（orientation）分開，兩者會疊加。
    """
    r = int(cfg.get("rotation", 0) or 0) % 360
    return img.rotate(-r) if r else img


# ---------- GIF ----------
_GIF_CACHE = {}        # 路徑 → (檔案指紋, 解好的影格, {(rotation, 方向): RGB565 影格})
GIF_CACHE_MAX = 4      # 最多留幾個 GIF；輪播每次換頁都重讀重解很花 CPU（120 格約 0.6 秒）


def _gif_entry(path):
    st = os.stat(path)
    sig = (st.st_mtime_ns, st.st_size)
    hit = _GIF_CACHE.get(path)
    if hit is None or hit[0] != sig:                 # 沒讀過，或檔案換過
        frames = _decode_gif(path)
        _GIF_CACHE.pop(path, None)
        while len(_GIF_CACHE) >= GIF_CACHE_MAX:
            _GIF_CACHE.pop(next(iter(_GIF_CACHE)))   # 丟掉最舊的
        hit = _GIF_CACHE[path] = (sig, frames, {})
        _LOG.info("GIF 載入 %d 格：%s", len(frames), os.path.basename(path))
    return hit


def load_gif(path):
    """GIF → [(PIL RGB 影像 240x240, 秒數)]；同一個沒改過的檔案只解一次。"""
    return _gif_entry(path)[1]


def load_gif_rgb565(path, cfg, orient):
    """GIF → [(裝置用 RGB565 bytes, 秒數)]；旋轉與方向相同時沿用上次轉好的結果。"""
    _, frames, converted = _gif_entry(path)
    key = (int(cfg.get("rotation", 0) or 0) % 360, orient)
    if key not in converted:
        converted[key] = [(image_to_rgb565(rotate(f, cfg), orient), d) for f, d in frames]
    return converted[key]


def _decode_gif(path):
    frames = []
    with Image.open(path) as im:
        for fr in ImageSequence.Iterator(im):
            dur = max(0.02, (fr.info.get("duration") or 100) / 1000.0)
            frames.append((fit_image(fr.convert("RGBA")), dur))
    return frames


# ---------- 一個畫面的播放器 ----------
class DeviceError(Exception):
    """和裝置通訊失敗（要重連）。用來和「畫面內容或設定有問題」分開：後者重連沒有用。"""


class FacePlayer:
    """
    負責一個 LCD 畫面（single／dual／clock／image／gif／liquid）的出圖節奏。
    step() 在需要時送出一張圖，回傳建議的下次呼叫間隔（秒）。
    """

    def __init__(self, face, cfg, sensors, orient):
        self.face, self.cfg, self.sensors, self.orient = face, cfg, sensors, orient
        self.t = face.get("type", "liquid")
        self.times = {}           # 這一步各部分花的秒數
        self.liquid_now = self.t == "liquid"   # 目前實際畫的是不是液溫畫面（含找不到檔案、出錯的替代畫面）
        self.next_time = 0.0
        self.frame_i = 0
        self.gif = None           # [(影像或 RGB565, 秒數)]
        self.bg_failed = False    # GIF 背景讀不到：改畫沒有背景的資訊圖
        self.ov = None            # 讀數前景圖層（GIF 背景模式用）
        self.ov_time = 0.0
        self.last_key = None      # 時鐘：上次畫的秒數
        self.last_data = None     # 上次送出的畫面資料（RGB565），用來略過完全相同的畫面
        self.last_sent = 0.0      # 上次實際送出的時間

    def _send(self, k, img, double=True):
        """
        送一張畫面；double=True 時送兩次讓 LCD 兩個緩衝都換成新圖（避免新舊疊圖），GIF 傳 False。

        和上一張完全相同的畫面不重送（例如數位時鐘一分鐘只變一次、讀值沒變的資訊圖）：
        兩個緩衝早就都是這張圖，重送不會改變畫面，只是白花 CPU 和 USB 傳輸。
        為了防裝置自己重置後畫面消失，最多隔 lcd_resend_s 秒（預設 10 秒）還是會重送一次；
        設成 0 恢復舊行為（每次都送）。只對 double=True 的畫面生效：
        GIF 背景每格只送一次，略過會讓兩個緩衝不一致，所以照舊每格都送。
        """
        with self._timed("轉換"):
            data = image_to_rgb565(rotate(img, self.cfg), self.orient)
        now = time.time()
        resend = float(self.cfg.get("lcd_resend_s", 10) or 0)
        if (double and resend > 0 and not k._first_frame and data == self.last_data
                and now - self.last_sent < resend):
            return
        self._push(k, data, double)
        self.last_data, self.last_sent = data, now

    @contextlib.contextmanager
    def _timed(self, part):
        """累計這一步各部分花的時間（self.times 由主迴圈在每一步前清空）。"""
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.times[part] = self.times.get(part, 0.0) + time.perf_counter() - t0

    def _push(self, k, data, double=False):
        """送一張畫面到裝置；通訊失敗包成 DeviceError。"""
        with self._timed("傳圖"):
            try:
                k.send_frame_rgb565(data, double=double)
            except Exception as e:
                raise DeviceError(str(e)) from e

    def _readings(self, face, status):
        with self._timed("讀感測器"):
            return face_readings(face, self.cfg, self.sensors, status)

    def step(self, k, now, status):
        """
        送出需要的畫面，回傳建議的下次呼叫間隔（秒）。
        畫面內容出錯（圖檔損毀、設定值不對）時改顯示液溫畫面，不讓整支程式重連；裝置錯誤照常往外丟。
        """
        try:
            return self._step(k, now, status)
        except DeviceError:
            raise
        except Exception as e:
            _warn_once("%s 畫面出錯，改顯示液溫畫面：%s" % (self.t, e), exc_info=True)
            if self.face is LIQUID_FACE:              # 連液溫畫面都畫不出來：停一下再試
                return 1.0
            self.face, self.t, self.gif, self.ov, self.next_time = LIQUID_FACE, "liquid", None, None, 0.0
            return 0.05

    def _step(self, k, now, status):
        t, face, cfg = self.t, self.face, self.cfg
        interval = float(cfg.get("interval_s", 1.0))

        # 圖片／GIF 畫面沒選檔案或檔案不存在：改顯示韌體液溫畫面（只記一次警告），不讓整個程式當掉重連
        if t in ("image", "gif") and not os.path.isfile(face.get("file") or ""):
            if self.next_time == 0.0:
                _LOG.warning("%s 畫面找不到檔案「%s」，改顯示液溫畫面", t, face.get("file") or "")
            t = "liquid"
        self.liquid_now = t == "liquid"

        if t == "liquid":                             # 電腦端畫液溫畫面（韌體液溫畫面在這台叫不出來）
            if now >= self.next_time:
                readings = self._readings(LIQUID_FACE, status)
                with self._timed("繪圖"):
                    img = render.render(LIQUID_FACE, readings)
                self._send(k, img)
                self.next_time = now + interval
            return 0.05

        if t == "image":
            if now >= self.next_time:                 # 每 30 秒重送，避免裝置重置後畫面消失
                with self._timed("繪圖"), Image.open(face.get("file", "")) as im:
                    img = fit_image(im)
                self._send(k, img)
                self.next_time = now + 30
            return 0.5

        if t == "gif":
            if self.gif is None:
                with self._timed("繪圖"):
                    self.gif = load_gif_rgb565(face.get("file", ""), cfg, self.orient)
            if now >= self.next_time:
                data, dur = self.gif[self.frame_i % len(self.gif)]
                self._push(k, data)
                self.frame_i += 1
                self.next_time = now + dur
            return max(0.0, self.next_time - time.time())

        # 資訊圖／時鐘
        bg_path = face.get("gif_background") or ""
        if bg_path and t in ("single", "dual") and not self.bg_failed and self.gif is None:
            try:
                with self._timed("繪圖"):
                    self.gif = load_gif(bg_path)
            except Exception as e:                    # 背景檔不在或壞掉：資訊圖照常顯示，只是沒有背景
                _warn_once("GIF 背景「%s」讀不到，改用沒有背景的資訊圖：%s" % (bg_path, e))
                self.bg_failed = True
        if bg_path and t in ("single", "dual") and not self.bg_failed:
            if self.ov is None or now - self.ov_time >= interval:
                readings = self._readings(face, status)
                with self._timed("繪圖"):
                    self.ov = render.overlay(face, readings)
                self.ov_time = now
            if now >= self.next_time:
                frame, dur = self.gif[self.frame_i % len(self.gif)]
                with self._timed("繪圖"):
                    img = render.compose(self.ov, frame)
                self._send(k, img, double=False)      # GIF 背景連續換格，不送兩次
                self.frame_i += 1
                self.next_time = now + dur
            return max(0.0, self.next_time - time.time())

        if t == "clock":
            dt = datetime.datetime.now()
            key = (dt.hour, dt.minute, dt.second)
            if key != self.last_key:                  # 每秒更新一次
                with self._timed("繪圖"):
                    img = render.render(face, now=dt)
                self._send(k, img)
                self.last_key = key
            return 0.05

        if now >= self.next_time:                     # single／dual
            readings = self._readings(face, status)
            with self._timed("繪圖"):
                img = render.render(face, readings)
            self._send(k, img)
            self.next_time = now + interval
        return 0.05


def current_faces(cfg, mode):
    """依模式回傳 (畫面清單, 每個畫面秒數)。非輪播模式只有一個畫面。"""
    if mode == "carousel":
        c = cfg.get("carousel") or {}
        faces = [f for f in (c.get("faces") or []) if f]
        return faces or [{"type": "liquid"}], max(1.0, float(c.get("duration_ms", 5000)) / 1000.0)
    if mode in ("single", "dual", "clock", "image", "gif"):
        face = dict(cfg.get(mode) or {})
        face["type"] = mode
        return [face], 0
    return [{"type": "liquid"}], 0


# ---------- RGB 執行緒 ----------
class _RgbDevice:
    """給燈效引擎用的裝置包裝：寫入失敗包成 DeviceError，和燈效設定本身的錯誤分開。"""

    def __init__(self, k):
        self.k, self.lock = k, k.lock

    def _write(self, data):
        try:
            self.k._write(data)
        except Exception as e:
            raise DeviceError(str(e)) from e


class RgbThread(threading.Thread):
    """
    RGB 燈效獨立執行緒：依 fps 不停計算並送出燈效畫格，不受 LCD 渲染／傳圖（每張約 0.1～0.4 秒）影響。
    主迴圈換設定時只要替換 self.engine；送出失敗時把錯誤存在 self.error，由主迴圈負責重連。
    """

    def __init__(self, k):
        super().__init__(daemon=True)
        self.k = k
        self.engine = None        # 目前的 rgb.RgbEngine（主迴圈設定）
        self.status = None        # 最新的水冷狀態（溫度燈效用）
        self.error = None
        self.alive = True

    def run(self):
        while self.alive and not _stop:
            eng = self.engine
            try:
                if eng is not None and eng.enabled:
                    eng.tick(_RgbDevice(self.k), time.time(), self.status)
                    time.sleep(1.0 / max(0.2, float(eng.cfg.get("fps", 20))) / 2)   # 半個畫格週期檢查一次
                else:
                    time.sleep(0.1)
            except DeviceError as e:  # 裝置斷線等：交給主迴圈重連
                self.error = e
                return
            except Exception as e:    # 燈效設定有問題：只停燈效（改設定後自動恢復），LCD 不受影響
                _warn_once("RGB 燈效出錯（檢查 config.json 的 rgb 設定），燈效暫停：%s" % e, exc_info=True)
                time.sleep(1.0)


# ---------- 主迴圈 ----------
def run_loop(args):
    """連線 → 依模式送 LCD 畫面並更新 RGB；出錯（拔線、睡眠喚醒）就重連；config.json 變更即時套用。"""
    from sensors import Sensors, fc_signature, SHADOW_FAILED
    import webui

    fc_baseline = fc_signature()                # 必須在 Sensors() 影子複製之前取，才能判斷之後有沒有更新過
    sensors = SensorHub(Sensors())
    if SHADOW_FAILED:                           # 有副本沒換成新版：記下來，方便事後查
        _fc_log("警告：DLL 副本沒更新成功，仍在用舊版：%s" % "、".join(SHADOW_FAILED[:5]))
    threading.Thread(target=fc_update_watch_thread, args=(fc_baseline,), daemon=True,
                     name="fc-update-watch").start()
    state = webui.SharedState()
    state.on_restart = _request_restart         # 網頁控制台「重新啟動」按鈕
    webui.start(CONFIG_PATH, state, sensors, lambda f, c: preview_face(f, c, sensors, state.status),
                {"effects": rgb.EFFECT_DEFAULTS, "keys": SensorHub.KEYS, "labels": LABELS,
                 "audio": _has_audio(), "admin": _is_admin()})
    cfg_mtime, cfg = None, {}
    engine = None
    bad_mtime, bad_msg, bad_retry = None, None, 0.0     # config.json 讀不進來時：同一個錯只記一次、5 秒後再試
    last_err, last_err_time = None, 0.0                 # 重連時同樣的錯誤不要每次都寫整段追蹤
    while not _stop:
        rgb_thr = None
        try:
            with KrakenLCD() as k:
                if last_err is None:
                    _LOG.info("已連線 Kraken，開始顯示")
                # 重連後一定重新載入設定（舊版沿用 mtime 不重載，但畫面清單被清空 → 每 3 秒當掉一次）
                cfg_mtime = None
                rgb_thr = RgbThread(k)
                rgb_thr.engine = engine
                rgb_thr.start()
                st = {"t": time.time(), "lcd": 0, "lcd_s": 0.0, "lcd_max": 0.0, "loop_max": 0.0, "rgb0": 0, "eng": None}
                applied = None        # 已套用的 (亮度, 方向)
                lcd_retry = 0.0       # 亮度／方向讀不到時，下次再試的時間
                orient = 0
                # 先用目前手上的設定（第一次啟動時是空的 → 液溫畫面）；config.json 壞掉時照樣有畫面
                loaded = False
                mode = args.mode or cfg.get("mode", "liquid")
                faces, dur = current_faces(cfg, mode)
                player, face_idx = None, -1
                t_start = time.time()
                status, last_status = None, 0.0
                last_loop, slept_total = time.time(), _slept_seconds()
                while not _stop:
                    now = time.time()
                    # 1) config.json 變更偵測：重建畫面清單與 RGB 引擎
                    try:
                        m = os.path.getmtime(CONFIG_PATH)
                    except OSError:
                        m = -1                            # 檔案不見了：load_config 會從範本重建
                    if m != cfg_mtime and (m != bad_mtime or now >= bad_retry):
                        try:
                            new_cfg = load_config()
                        except Exception as e:
                            if str(e) != bad_msg:
                                _LOG.warning("讀取 config.json 失敗（沿用目前畫面）：%s", e)
                            bad_mtime, bad_msg, bad_retry = m, str(e), now + 5
                        else:
                            cfg_mtime, bad_mtime, bad_msg = m, None, None
                            _WARNED.clear()               # 設定改過了：之前的問題要是還在，重新提醒一次
                            new_mode = args.mode or new_cfg.get("mode", "liquid")
                            new_faces, new_dur = current_faces(new_cfg, new_mode)
                            strip = lambda c: json.dumps({k: v for k, v in c.items() if k != "rgb"}, sort_keys=True)
                            first, loaded = not loaded, True
                            lcd_changed = first or strip(new_cfg) != strip(cfg)
                            rgb_changed = first or engine is None or new_cfg.get("rgb") != cfg.get("rgb")
                            cfg = new_cfg
                            # 只重建真正有變動的部分：控制台每次改動約 0.6 秒就自動存檔，
                            # 舊版每存一次就全部重來（燈效從頭開始、重送亮度方向、輪播跳回第一頁），連續調整時會一直卡頓
                            if lcd_changed:
                                restart = first or new_mode != mode or len(new_faces) != len(faces) or new_dur != dur
                                faces, dur, mode = new_faces, new_dur, new_mode
                                player = None                    # 用新設定重畫目前這一頁
                                k._first_frame = True            # 新設定的第一張送兩次，馬上看到（不必等下一張）
                                if restart:                      # 模式或頁數變了才從第一頁重新開始輪播
                                    face_idx, t_start = -1, now
                            if rgb_changed:
                                try:
                                    old = engine
                                    engine = rgb.RgbEngine(cfg.get("rgb"), sensors, prev=old)
                                    if old:
                                        old.close()
                                    rgb_thr.engine = engine          # 交給 RGB 執行緒，下一格就用新效果
                                except Exception as e:
                                    _LOG.warning("RGB 設定無法套用，沿用原本燈效：%s", e)
                            if not first or last_err is None:   # 重連迴圈裡不要每 3 秒記一次
                                _LOG.info("載入設定：mode=%s，畫面 %d 個，RGB=%s（變動：%s）", mode, len(faces),
                                          engine.cfg.get("effect") if engine and engine.enabled else "不控制",
                                          "、".join(x for x, f in (("LCD", lcd_changed), ("RGB", rgb_changed)) if f) or "無")

                    # 2) 睡眠喚醒偵測：迴圈間隔異常長 → 裝置可能重置，重新同步
                    if now - last_loop > 10:
                        total = _slept_seconds()
                        slept = None if total is None or slept_total is None else max(0.0, total - slept_total)
                        _LOG.info("偵測到暫停 %.0f 秒（%s），重新同步", now - last_loop,
                                  "可能睡眠喚醒" if slept is None else "其中電腦睡眠 %.0f 秒" % slept)
                        k._first_frame, applied, player, face_idx, lcd_retry = True, None, None, -1, 0.0
                        if engine:
                            engine.resync()      # 韌體燈效只送一次：裝置可能重置過，重送
                    last_loop, slept_total = now, _slept_seconds()

                    # 3) 亮度／方向（null 表示沿用裝置目前設定）
                    want = (cfg.get("brightness"), cfg.get("orientation"))
                    if want != applied and now >= lcd_retry:
                        o = None if want[1] is None else int(want[1]) // 90
                        ok = True
                        if want[0] is not None or o is not None:
                            ok = k.set_brightness_orientation(want[0], o)
                        info = k.get_lcd_info()
                        if ok is False or info is None:     # 裝置一時沒回應：之後再試，不亂寫
                            lcd_retry = now + LCD_RETRY_S
                        else:
                            applied = want
                        if info is not None and info["orientation"] != orient:   # 方向變了，畫面要用新方向重畫
                            player, orient = None, info["orientation"]

                    # 4) 輪播換頁
                    idx = int((now - t_start) / dur) % len(faces) if dur else 0
                    if idx != face_idx or player is None:
                        if idx != face_idx:
                            k._first_frame = True     # 換頁的第一張圖送兩次，確保整張畫面完整更新（不殘留前一頁）
                        player, face_idx = FacePlayer(faces[idx], cfg, sensors, orient), idx

                    # 5) 液溫（資訊圖、溫度燈效需要，或網頁控制台 10 秒內有人在看時才讀；被動讀取不影響 Fan Control）
                    # liquid_now：圖片找不到或畫面出錯而改顯示液溫時，也要讀液溫
                    need_liq = face_needs_liquid(faces[idx]) or player.liquid_now \
                        or (engine and engine.needs_liquid()) \
                        or now - state.last_ui < 10
                    if need_liq and now - last_status >= float(cfg.get("interval_s", 1.0)):
                        status = k.read_status(0.3) or status
                        last_status = now
                        sensors.status = status

                    # 6) 出圖（RGB 由獨立執行緒送）
                    if rgb_thr.error is not None:
                        raise rgb_thr.error
                    rgb_thr.status = status
                    t_lcd = time.time()
                    cpu0 = time.thread_time()
                    player.times = {}
                    n_before = k.frames_sent
                    wait = player.step(k, now, status)
                    spent = time.time() - t_lcd
                    if spent >= SLOW_STEP_S:             # 追查卡頓：時間花在哪、是在運算還是在等
                        _LOG.info("畫面更新花了 %.1f 秒（讀感測器 %.1f、繪圖 %.1f、轉換 %.1f、傳圖 %.1f 秒；本執行緒 CPU %.1f 秒）",
                                  spent, *(player.times.get(x, 0.0) for x in ("讀感測器", "繪圖", "轉換", "傳圖")),
                                  time.thread_time() - cpu0)
                    if k.frames_sent != n_before:            # 這圈有送出畫面：記錄渲染＋傳圖耗時
                        dt = time.time() - t_lcd
                        st["lcd"] += 1
                        st["lcd_s"] += dt
                        st["lcd_max"] = max(st["lcd_max"], dt)
                    st["loop_max"] = max(st["loop_max"], time.time() - now)
                    if time.time() - st["t"] >= 60:          # 每分鐘記一次效能統計
                        el = time.time() - st["t"]
                        # 期間換過燈效時新引擎從 0 起算，不能直接相減（否則會出現負數）
                        cur = engine.sent if engine else 0
                        rgb_n = cur - st["rgb0"] if st.get("eng") is engine else cur
                        aud = getattr(engine, "audio", None) if engine else None
                        # RGB 說明：韌體燈效只在套用時送一次（之後由韌體自己跑，格數接近 0 是正常的）；
                        # 逐格燈效（音樂、溫度、自訂每顆）上限每秒 2.5 格，畫面沒變時每 5 秒才重送一次
                        if engine is None or not engine.enabled:
                            rgb_kind = "不控制"
                        elif engine.hw_sent:
                            rgb_kind = "韌體燈效"
                        else:
                            rgb_kind = "逐格送出最長 %.0f ms" % (1000 * engine.send_max)
                        peaks = sensors.take_peaks()
                        _LOG.info("效能：LCD %d 張（平均 %.0f ms、最長 %.0f ms，累計重送 %d），RGB %.1f 格/秒（%s），主迴圈最長 %.0f ms，"
                                  "感測器最長 CPU %.0f ms／顯示卡 %.0f ms%s",
                                  st["lcd"], 1000 * st["lcd_s"] / max(1, st["lcd"]), 1000 * st["lcd_max"],
                                  k.frame_retries, rgb_n / el, rgb_kind, 1000 * st["loop_max"],
                                  *(1000 * peaks[g] for g in ("CPU", "GPU")),
                                  "，音訊擷取因沒聲音累計重開 %d 次" % aud.reopens if aud is not None else "")
                        if engine:
                            engine.send_max = 0.0
                        st = {"t": time.time(), "lcd": 0, "lcd_s": 0.0, "lcd_max": 0.0, "loop_max": 0.0,
                              "rgb0": engine.sent if engine else 0, "eng": engine}
                        last_err = None          # 穩定跑滿一分鐘：之後再出錯要完整記下來

                    # 7) 更新給網頁控制台的即時狀態
                    with state.lock:
                        state.status, state.face_index = status, idx
                        state.mode = args.mode or cfg.get("mode")
                        state.rgb = engine.last_frame if engine and engine.enabled else None
                        state.error = None
                    time.sleep(max(0.005, min(wait, 0.5)))

                # 正常結束：停掉 RGB 執行緒，切回韌體液溫畫面，避免停在最後一格
                rgb_thr.alive = False
                rgb_thr.join(1.0)
                if _restart:                        # 重新啟動：畫面留著，新程序馬上接手
                    _LOG.info("重新啟動中…")
                else:
                    k.set_liquid_mode()
                    _LOG.info("已停止，切回液溫畫面")
        except Exception as e:
            if rgb_thr is not None:          # 舊的 RGB 執行緒一定要停掉，否則每重連一次多一條
                rgb_thr.alive = False
                rgb_thr.join(1.0)
            msg = "%s: %s" % (type(e).__name__, e)
            if msg != last_err or time.time() - last_err_time > 600:   # 同樣的錯 10 分鐘記一次就好
                _LOG.warning("裝置錯誤，%g 秒後重連：%s", RECONNECT_S, e, exc_info=True)   # 附完整追蹤，方便找出錯位置
                last_err, last_err_time = msg, time.time()
            with state.lock:
                state.error = str(e)
            for _ in range(max(1, int(RECONNECT_S * 10))):
                if _stop:
                    break
                time.sleep(0.1)
    if engine:
        engine.close()
    sensors.close()


def preview_face(face, cfg, sensors, status):
    """網頁控制台用：依畫面設定畫一張預覽（正向、圓形外塗灰）。圖片／GIF 畫面顯示檔案本身。"""
    t = face.get("type")
    try:
        if t in ("image", "gif"):
            with Image.open(face.get("file", "")) as im:
                img = fit_image(im)                   # 與實機相同：保留比例、補黑邊
        elif t == "liquid":
            img = render.render(LIQUID_FACE, face_readings(LIQUID_FACE, cfg, sensors, status or {"liquid": 30.0}))
        elif t in ("single", "dual", "clock"):
            bg = None
            if face.get("gif_background") and t in ("single", "dual"):
                with Image.open(face["gif_background"]) as im:
                    bg = im.convert("RGB").resize((240, 240), Image.LANCZOS)
            img = render.render(face, face_readings(face, cfg, sensors, status or {"liquid": 30.0}), background=bg)
        else:
            return None
    except Exception:
        return None
    return render.circle_preview(img)


def _has_audio():
    try:
        import pyaudiowpatch  # noqa: F401
        return True
    except ImportError:
        return False


def _is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def cmd_ui():
    """開啟網頁控制台；常駐程式沒在跑時先用工作排程（或直接）啟動它。"""
    import subprocess
    import webbrowser
    if single_instance_probe():
        print("常駐程式未執行，正在啟動…")
        r = subprocess.run(["schtasks", "/Run", "/TN", "KrakenLCD"], capture_output=True)
        if r.returncode != 0:
            pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            subprocess.Popen([pyw, os.path.join(HERE, "kraken_lcd.py"), "run"], cwd=HERE)
        time.sleep(4)
    from webui import PORT                        # 埠號只在 webui.py 定義一次
    webbrowser.open("http://127.0.0.1:%d" % PORT)


def single_instance_probe():
    """回傳 True 表示目前沒有常駐程式在跑（試開 Mutex 後立刻關掉）。"""
    k32 = ctypes.windll.kernel32
    h = k32.CreateMutexW(None, False, "Global\\KrakenLcdRunner")
    exists = k32.GetLastError() in (183, 5) or not h   # 5 = 拒絕存取（系統管理員身分的常駐程式）
    if h:
        k32.CloseHandle(h)
    return not exists


# ---------- 單次指令 ----------
def cmd_status():
    with KrakenLCD(need_bulk=False) as k:
        s = k.read_status()
        i = k.get_lcd_info()
    if s:
        print("液溫 %.1f°C｜泵 %d rpm（%d%%）｜風扇 %d rpm（%d%%）" % (
            s["liquid"], s["pump_rpm"], s["pump_duty"], s["fan_rpm"], s["fan_duty"]))
    print("LCD 亮度／方向讀不到" if i is None else
          "LCD 亮度 %d%%｜方向 %d°" % (i["brightness"], i["orientation"] * 90))


def cmd_rgb(color):
    """一次性把 16 顆 LED 設成同一色。"""
    c = rgb.hex_rgb(color)
    with KrakenLCD(need_bulk=False) as k:
        rgb.send_frame(k, [c] * rgb.LED_COUNT)
    print("RGB 已設為 #%02X%02X%02X" % c)


def cmd_rgb_test():
    """目視測試：紅 → 綠 → 藍（各 2 秒）→ 逐顆點亮（確認 LED 順序）→ 白。"""
    with KrakenLCD(need_bulk=False) as k:
        for name, c in (("紅", (255, 0, 0)), ("綠", (0, 255, 0)), ("藍", (0, 0, 255))):
            print("全部", name)
            rgb.send_frame(k, [c] * rgb.LED_COUNT)
            time.sleep(2)
        print("逐顆點亮：第一顆風扇紅色、第二顆風扇藍色")
        for i in range(rgb.LED_COUNT):
            leds = [(0, 0, 0)] * rgb.LED_COUNT
            for j in range(i + 1):
                leds[j] = (255, 0, 0) if j < 8 else (0, 0, 255)
            rgb.send_frame(k, leds)
            time.sleep(0.4)
        rgb.send_frame(k, [(255, 255, 255)] * rgb.LED_COUNT)
        print("結束：全部白色")


# rgb-fps 依序測的 (送法, 每秒格數)。
# "direct"：逐格燈效平常用的 Direct 封包（0x22 0x10 資料＋0x22 0xA0 套用）。
#   2026-12-13 實測每秒 2.5 格會動、4 格以上完全不動（不是閃得不穩），看起來是韌體要等封包停一陣子才套用，
#   所以在 2.5～4 之間細分，找最小可接受間隔。
# "fixed"：韌體「固定顏色」燈效封包（0x2A 0x04，模式 0x00），一次設整圈同一色。
#   音樂低音（Audio Bass）本來就是整圈同一色；若這種封包能送得比較快，就可改用它（rgb.audio_bass_hw）。
RGB_FPS_STEPS = (("direct", 2.5), ("direct", 2.8), ("direct", 3.0), ("direct", 3.3), ("direct", 3.6),
                 ("fixed", 2.5), ("fixed", 4), ("fixed", 6), ("fixed", 10), ("fixed", 20))
RGB_FPS_STEP_S = 6.0                        # 每段測幾秒
_RGB_FPS_NAMES = {"direct": "逐格封包", "fixed": "韌體固定色封包"}


def _rgb_fps_send(k, how, color):
    if how == "fixed":
        pkt = rgb.build_hw_packet("fixed", rgb.HW_MODES["fixed"], {"brightness": 100}, [color])
        rgb.send_hw(k, pkt)
    else:
        rgb.send_frame(k, [color] * rgb.LED_COUNT)


def cmd_rgb_fps():
    """
    實測逐格燈效（音樂、溫度、自訂每顆）在這台水冷上最快能到每秒幾格。
    請先停掉背景程式（Stop-ScheduledTask KrakenLCD），讓 LCD 傳圖不干擾測試。
    每段紅藍交替送 RGB_FPS_STEP_S 秒：看得到紅藍快速交替＝跟得上；
    完全不變色、或閃一下停一下＝這種送法在這個速率已經超過裝置能處理的上限。
    另外印出每格 HID 寫入花的時間（毫秒），看是不是寫入本身就慢。
    """
    with KrakenLCD(need_bulk=False) as k:
        red, blue = (255, 0, 0), (0, 0, 255)
        for n, (how, fps) in enumerate(RGB_FPS_STEPS, 1):
            print("第 %d 段｜%s｜每秒 %s 格（%d 秒）：應看到紅藍交替" % (n, _RGB_FPS_NAMES[how], fps, RGB_FPS_STEP_S))
            period, t_end, i, cost = 1.0 / fps, time.monotonic() + RGB_FPS_STEP_S, 0, []
            nxt = time.monotonic()
            while time.monotonic() < t_end:
                t0 = time.monotonic()
                _rgb_fps_send(k, how, red if i % 2 == 0 else blue)
                cost.append(time.monotonic() - t0)
                i += 1
                nxt += period
                time.sleep(max(0.0, nxt - time.monotonic()))
            print("  送了 %d 格，每格寫入平均 %.1f ms、最長 %.1f ms" % (
                len(cost), 1000 * sum(cost) / len(cost), 1000 * max(cost)))
            _rgb_fps_send(k, how, (0, 0, 0))
            time.sleep(1.5)                       # 每段之間全暗 1.5 秒，方便分辨段落
        print("結束。請告訴我哪幾段有紅藍交替（例如：1～3 段、6～8 段）。重新啟動背景程式：Start-ScheduledTask KrakenLCD")


def cmd_preview():
    """用 config.json 的設定和目前感測值輸出 preview.png（輪播則每個畫面並排；液溫用 30°C 代替）。"""
    from sensors import Sensors
    cfg = load_config()
    faces, _ = current_faces(cfg, cfg.get("mode", "carousel"))
    s = Sensors()
    imgs = []
    for f in faces:
        if f.get("type") in ("single", "dual", "clock"):
            bg = load_gif(f["gif_background"])[0][0] if f.get("gif_background") else None
            img = render.render(f, face_readings(f, cfg, s, {"liquid": 30.0}), background=bg)
            imgs.append(render.circle_preview(img))   # 預覽顯示正向（旋轉只用在送到 LCD 的畫面）
    s.close()
    if not imgs:
        print("目前模式沒有可預覽的資訊圖／時鐘畫面")
        return
    sheet = Image.new("RGB", (250 * len(imgs) + 10, 260), (18, 18, 20))
    for i, im in enumerate(imgs):
        sheet.paste(im, (10 + i * 250, 10))
    out = os.path.join(HERE, "preview.png")
    sheet.save(out)
    print("已輸出", out)


def main():
    ap = argparse.ArgumentParser(description="NZXT Kraken LCD＋RGB 控制（取代 NZXT CAM，與 Fan Control 共存）")
    ap.add_argument("command", choices=["run", "ui", "liquid", "brightness", "orientation", "rgb", "rgb-test",
                                        "rgb-fps", "status", "preview"])
    ap.add_argument("value", nargs="?", help="brightness／orientation 的數值，或 rgb 的顏色")
    ap.add_argument("--mode", help="run 時臨時覆寫 config.json 的 mode")
    ap.add_argument("-v", "--verbose", action="store_true", help="輸出除錯訊息")
    ap.add_argument("--restarted", action="store_true", help="（內部用）由網頁控制台重新啟動時帶入，會等舊程序結束")
    ap.add_argument("--old-pid", type=int, help="（內部用）重新啟動時舊程序的 PID，等它結束才載入 DLL 副本")
    args = ap.parse_args()
    setup_logging(args.verbose)
    ensure_config()          # 主迴圈會先查 config.json 的修改時間，所以啟動時就要確保檔案存在

    if args.command == "run":
        global _MUTEX
        _MUTEX = single_instance()
        if _MUTEX is None and args.restarted:      # 重新啟動：舊程序可能還沒完全結束，最多等 15 秒
            for _ in range(150):
                time.sleep(0.1)
                _MUTEX = single_instance()
                if _MUTEX is not None:
                    break
        if _MUTEX is None:
            _LOG.error("已有另一個 kraken_lcd run 在執行，本次結束")
            sys.exit(1)
        raise_priority()
        if args.old_pid:                            # 等舊程序完全結束（最多 15 秒），它占著的 DLL 副本才換得掉
            h = ctypes.windll.kernel32.OpenProcess(0x00100000, False, args.old_pid)   # SYNCHRONIZE
            if h:
                ctypes.windll.kernel32.WaitForSingleObject(h, 15000)
                ctypes.windll.kernel32.CloseHandle(h)
        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)
        try:
            run_loop(args)
        finally:
            if _restart:                            # 收尾就算出錯也要把新程序開起來
                _spawn_self(args)
    elif args.command == "ui":
        cmd_ui()
    elif args.command == "liquid":
        with KrakenLCD(need_bulk=False) as k:
            k.set_liquid_mode()
    elif args.command == "brightness":
        with KrakenLCD(need_bulk=False) as k:
            k.set_brightness_orientation(brightness=int(args.value))
    elif args.command == "orientation":
        with KrakenLCD(need_bulk=False) as k:
            k.set_brightness_orientation(orientation=int(args.value) // 90)
    elif args.command == "rgb":
        cmd_rgb(args.value or "FFFFFF")
    elif args.command == "rgb-test":
        cmd_rgb_test()
    elif args.command == "rgb-fps":
        cmd_rgb_fps()
    elif args.command == "status":
        cmd_status()
    elif args.command == "preview":
        cmd_preview()


if __name__ == "__main__":
    main()

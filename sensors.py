# -*- coding: utf-8 -*-
"""
sensors.py：讀取要顯示在 LCD 上的數值

來源：
- 液溫：水冷自己的 HID 狀態廣播（由 KrakenLCD.read_status() 被動讀取，不影響 Fan Control）
- GPU 溫度／使用率：NVIDIA NVML（pynvml，不需管理員）
- CPU 溫度：LibreHardwareMonitorLib（借用 Fan Control 資料夾內的 DLL；需以管理員執行，
  否則溫度為 None，會自動退回顯示 CPU 使用率）
  注意：不可直接從 Fan Control 資料夾載入 DLL。被本程式載入的 DLL 會被鎖住，Fan Control 自動更新時
  換不掉，更新只完成一半、之後啟動就報錯（2026-12-01 V285→V287 實際發生過）。所以啟動時先把
  Fan Control 頂層的全部 DLL「影子複製」到本資料夾的 lhm_lib/，再從副本載入。
  Fan Control 有 .NET Framework 4.8 與 .NET 10 兩種版本，_load_runtime() 會選對應的 .NET 來載入。
- CPU 使用率：psutil
每個來源失敗都只回傳 None，不讓整個程式中斷。
"""
import glob
import logging
import os
import shutil
import sys
import time

_LOG = logging.getLogger("sensors")

LHM_NAME = "LibreHardwareMonitorLib.dll"
# .NET 10 版 Fan Control 才有的執行階段設定檔；4.8 版沒有，用它分辨是哪一種版本
RUNTIME_CONFIG = "FanControl.runtimeconfig.json"


def find_lhm_dll():
    """
    找 Fan Control 內附的 LibreHardwareMonitorLib.dll，找不到回傳 None（CPU 溫度改顯示使用率）。
    依序：
      1. 環境變數 KRAKEN_LHM_DLL（使用者指定，照用）
      2. 正在執行的 FanControl.exe 所在資料夾（最準，不管裝在哪）
      3. 每個本機硬碟的常見位置：X:\\FanControl、X:\\Program Files\\FanControl、X:\\Program Files (x86)\\FanControl
         （開機時本程式可能比 Fan Control 早啟動，所以要有這一步）
    只讀路徑與行程名稱，不開啟、不載入任何 Fan Control 檔案。
    """
    env = os.environ.get("KRAKEN_LHM_DLL")
    if env:
        return env
    try:
        import psutil
        for p in psutil.process_iter(["name", "exe"]):
            if (p.info.get("name") or "").lower() == "fancontrol.exe" and p.info.get("exe"):
                cand = os.path.join(os.path.dirname(p.info["exe"]), LHM_NAME)
                if os.path.isfile(cand):
                    return cand
    except Exception:
        pass
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        for i in range(26):
            root = "%s:\\" % chr(65 + i)
            if not mask & (1 << i) or k32.GetDriveTypeW(root) != 3:      # 3 = 本機硬碟（略過光碟、隨身碟、網路磁碟）
                continue
            for sub in ("FanControl", r"Program Files\FanControl", r"Program Files (x86)\FanControl"):
                cand = os.path.join(root, sub, LHM_NAME)
                if os.path.isfile(cand):
                    return cand
    except Exception:
        pass
    return None


# Fan Control 內附的 LibreHardwareMonitorLib.dll 位置；影子複製與更新監看都以它所在的資料夾為準
LHM_DLL = find_lhm_dll()
# 影子複製的目的地：本程式自己的資料夾（不進 git）
SHADOW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lhm_lib")
SHADOW_FAILED = []      # 最近一次影子複製中沒更新成功的檔名（仍在用舊副本），給主程式記錄用


def fc_signature(src_dll=None):
    """
    Fan Control 資料夾的「指紋」：頂層全部 *.dll 的（小寫檔名、大小、整數秒修改時間）排序清單。
    監看範圍和 _shadow_copy() 複製的範圍相同（頂層全部 DLL）：LHM 的依賴組件會隨 Fan Control 版本改變，
    只監看幾個檔容易漏掉；不相關的更新頂多讓本程式多重啟一次（約數秒），代價很小。
    FanControl.exe 本程式不會載入，所以不列入。
    讀取失敗（例如更新器正在換檔）回傳 None，呼叫端略過這一輪即可。
    """
    try:
        src = src_dll or LHM_DLL
        if not src:                                  # 沒找到 Fan Control：沒有東西可監看
            return None
        d = os.path.dirname(src)
        out = []
        for e in os.scandir(d):
            if e.is_file() and e.name.lower().endswith(".dll"):
                st = e.stat()
                out.append((e.name.lower(), st.st_size, int(st.st_mtime)))
        return tuple(sorted(out))
    except OSError:
        return None


def _shadow_copy(src_dll):
    """
    把 src_dll 所在資料夾頂層的全部 *.dll（和 RUNTIME_CONFIG，有的話）複製到 SHADOW_DIR，
    回傳副本裡的 LHM DLL 路徑。
    - 只複製頂層全部 DLL：LHM 依賴的組件（HidSharp、System.Memory 等）會隨 Fan Control 版本變，
      只挑幾個容易漏掉而載入失敗，全部複製最保險（約 80 個檔、幾十 MB，只在有變動時才複製）。
    - 來源和副本的大小或修改時間不同才重新複製（copy2 保留修改時間，下次比對才會相同）。
    - 某個副本正被占用（例如舊程序還沒結束）而複製失敗時，保留舊副本繼續用。
    - 來源已經沒有的舊副本會刪掉：Fan Control 在 4.8 版與 .NET 10 版之間更換時，舊版多出來的
      System.*.dll 或設定檔留著，會被誤載或選錯 .NET。
    - 整個影子複製失敗（來源不存在、無法建立資料夾）就回傳原路徑，退回舊做法。
    """
    import time
    SHADOW_FAILED.clear()
    try:
        src_dir = os.path.dirname(src_dll)
        os.makedirs(SHADOW_DIR, exist_ok=True)
        copied = 0
        sources = glob.glob(os.path.join(src_dir, "*.dll"))
        config = os.path.join(src_dir, RUNTIME_CONFIG)
        if os.path.isfile(config):
            sources.append(config)
        for src in sources:
            dst = os.path.join(SHADOW_DIR, os.path.basename(src))
            s = os.stat(src)
            if os.path.exists(dst):
                d = os.stat(dst)
                if d.st_size == s.st_size and int(d.st_mtime) == int(s.st_mtime):
                    continue                                   # 沒變，不必複製
            # 副本可能還被剛結束的舊程序占著（重新啟動時），最多重試 5 次、每次隔 1 秒
            for attempt in range(5):
                try:
                    shutil.copy2(src, dst)
                    copied += 1
                    break
                except OSError as e:
                    if attempt == 4:
                        SHADOW_FAILED.append(os.path.basename(src))
                        _LOG.warning("影子複製 %s 失敗，沿用舊副本：%s", os.path.basename(src), e)
                    else:
                        time.sleep(1.0)
        shadow = os.path.join(SHADOW_DIR, os.path.basename(src_dll))
        if not os.path.exists(shadow):
            raise FileNotFoundError(shadow)
        # 刪掉來源已經沒有的舊副本（只動 SHADOW_DIR 裡的 DLL 與設定檔）
        keep = {os.path.basename(x).lower() for x in sources}
        removed = 0
        for name in os.listdir(SHADOW_DIR):
            low = name.lower()
            if low in keep or not (low.endswith(".dll") or low == RUNTIME_CONFIG.lower()):
                continue
            try:
                os.remove(os.path.join(SHADOW_DIR, name))
                removed += 1
            except OSError as e:                               # 被占用刪不掉：留著，下次啟動再試
                _LOG.warning("刪除舊副本 %s 失敗：%s", name, e)
        if removed:
            _LOG.info("已刪除 %d 個 Fan Control 已經沒有的舊副本", removed)
        if copied:
            _LOG.info("已從 %s 影子複製 %d 個檔案到 %s", src_dir, copied, SHADOW_DIR)
        return shadow
    except Exception as e:
        _LOG.warning("影子複製失敗，改從原路徑載入（會鎖住 Fan Control 的檔案）：%s", e)
        return src_dll


def _load_runtime(lib_dir):
    """
    依 lib_dir（影子副本資料夾）的內容選擇 pythonnet 要用的 .NET，必須在 import clr 之前呼叫：
      - 有 RUNTIME_CONFIG：.NET 10 版 Fan Control，用 coreclr（需安裝設定檔指定的 .NET 桌面執行階段）
      - 沒有：.NET Framework 4.8 版，用 Windows 內建的 netfx
    每個程序只能選一次；Fan Control 換版本時 DLL 也會變，更新監看會自動重新啟動本程式。
    回傳執行階段名稱，給記錄用。
    """
    import pythonnet
    config = os.path.join(lib_dir, RUNTIME_CONFIG)
    if os.path.isfile(config):
        try:
            pythonnet.load("coreclr", runtime_config=config)
        except Exception as e:
            raise RuntimeError("無法啟動 .NET（coreclr），請確認已安裝 Fan Control 需要的 .NET 桌面執行階段：%s" % e) from e
        return "coreclr"
    pythonnet.load("netfx")
    return "netfx"


class Sensors:
    def __init__(self):
        self._nvml = None
        self._gpu = None
        self._lhm = None
        self._cpu_hw = None
        self._init_gpu()
        self._init_cpu()
        try:  # psutil 第一次讀使用率一律回傳 0，先暖機一次並稍等取樣
            import psutil
            import time
            psutil.cpu_percent(interval=None)
            time.sleep(0.2)
        except Exception:
            pass

    # ---------- GPU（NVML）----------
    GPU_RETRY_S = 30        # 開機時顯卡驅動可能還沒好：隔一段時間重試
    GPU_MAX_TRIES = 10      # 試這麼多次還是不行（沒有 NVIDIA 顯卡）就放棄

    def _init_gpu(self):
        self._gpu_tries = getattr(self, "_gpu_tries", 0) + 1
        self._gpu_retry_at = time.monotonic() + self.GPU_RETRY_S
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nvml = pynvml
            self._gpu = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception as e:
            if self._gpu_tries == 1:
                _LOG.info("GPU 感測器無法使用：%s", e)

    def _retry_gpu(self):
        if self._gpu is None and self._gpu_tries < self.GPU_MAX_TRIES and time.monotonic() >= self._gpu_retry_at:
            self._init_gpu()

    def gpu_temp(self):
        self._retry_gpu()
        try:
            return float(self._nvml.nvmlDeviceGetTemperature(self._gpu, 0))
        except Exception:
            return None

    def gpu_load(self):
        self._retry_gpu()
        try:
            return float(self._nvml.nvmlDeviceGetUtilizationRates(self._gpu).gpu)
        except Exception:
            return None

    # ---------- CPU（LibreHardwareMonitor + psutil）----------
    def _init_cpu(self):
        if not LHM_DLL:
            _LOG.info("找不到 Fan Control 的 %s（可用環境變數 KRAKEN_LHM_DLL 指定），CPU 溫度不可用", LHM_NAME)
            return
        try:
            dll = _shadow_copy(LHM_DLL)        # 從副本載入，不鎖 Fan Control 的檔案
            d = os.path.dirname(dll)
            runtime = _load_runtime(d)         # 要在 import clr 之前選好 .NET
            _LOG.info("CPU 溫度來源：%s（從副本載入，%s）", LHM_DLL, runtime)
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")   # 原生 DLL（PawnIOLib 等）也從副本找
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(d)
            import clr  # pythonnet
            sys.path.append(d)                 # 依賴組件從副本資料夾解析
            clr.AddReference(dll)
            from LibreHardwareMonitor.Hardware import Computer, HardwareType
            c = Computer()
            c.IsCpuEnabled = True
            c.Open()
            self._lhm = c
            for hw in c.Hardware:
                if hw.HardwareType == HardwareType.Cpu:
                    self._cpu_hw = hw
                    break
        except Exception as e:
            _LOG.info("LibreHardwareMonitor 無法載入（CPU 溫度不可用）：%s", e)

    CPU_UPDATE_S = 0.5      # LibreHardwareMonitor 的 CPU 讀值多久更新一次（秒）

    def _update_cpu(self):
        """
        叫 LibreHardwareMonitor 重新讀 CPU 感測器，但同一段時間內只讀一次。
        CPU 溫度、使用率、時脈都在同一個 Hardware 底下，一次 Update() 就全部更新（要逐核心讀暫存器，有成本）；
        原本每讀一個值就 Update() 一次，同一張畫面要 CPU 溫度和時脈時會重複讀。
        上層 SensorHub 本來就會快取 0.8 秒，所以顯示出來的數值新舊程度不變。
        """
        import time
        now = time.monotonic()
        if now - getattr(self, "_cpu_updated", -1e9) >= self.CPU_UPDATE_S:
            self._cpu_hw.Update()
            self._cpu_updated = now

    def cpu_temp(self):
        """優先取 CPU Package，沒有就取 Core Max（AMD 為 Tctl/Tdie）。非管理員時回傳 None。"""
        if self._cpu_hw is None:
            return None
        try:
            from LibreHardwareMonitor.Hardware import SensorType
            self._update_cpu()
            best = {}
            for s in self._cpu_hw.Sensors:
                if s.SensorType == SensorType.Temperature and s.Value is not None:
                    best[s.Name] = float(s.Value)
            for name in ("CPU Package", "Core (Tctl/Tdie)", "Core Max", "Core Average"):
                if name in best:
                    return best[name]
        except Exception:
            pass
        return None

    def cpu_load(self):
        """CPU 使用率（%）：優先取 LibreHardwareMonitor 的 CPU Total，拿不到再用 psutil。"""
        if self._cpu_hw is not None:
            try:
                from LibreHardwareMonitor.Hardware import SensorType
                self._update_cpu()
                for s in self._cpu_hw.Sensors:
                    if s.SensorType == SensorType.Load and s.Name == "CPU Total" and s.Value is not None:
                        return float(s.Value)
            except Exception:
                pass
        try:
            import psutil
            return float(psutil.cpu_percent(interval=None))
        except Exception:
            return None

    def cpu_freq(self):
        """
        CPU 時脈（GHz）。優先取 LibreHardwareMonitor 各核心 Clock 的最大值（即時時脈，
        需管理員）；拿不到就退回 psutil（Windows 上通常只回報基礎時脈）。
        """
        if self._cpu_hw is not None:
            try:
                from LibreHardwareMonitor.Hardware import SensorType
                self._update_cpu()
                clocks = [float(s.Value) for s in self._cpu_hw.Sensors
                          if s.SensorType == SensorType.Clock and s.Value is not None
                          and "Core" in s.Name and float(s.Value) > 0]
                if clocks:
                    return max(clocks) / 1000.0
            except Exception:
                pass
        try:
            import psutil
            f = psutil.cpu_freq()
            return f.current / 1000.0 if f and f.current else None
        except Exception:
            return None

    def gpu_freq(self):
        """GPU 核心時脈（GHz），來源 NVML 的 Graphics clock。"""
        self._retry_gpu()
        try:
            return float(self._nvml.nvmlDeviceGetClockInfo(self._gpu, 0)) / 1000.0  # 0 = NVML_CLOCK_GRAPHICS
        except Exception:
            return None

    def read(self, key, status=None):
        """
        依 CAM 的 monitoringKey 取數值，回傳 (數值, 單位)。
        單位：'°'（溫度，攝氏）、'%'（使用率）、'GHz'（時脈）。
        CPU 溫度讀不到（非管理員）時改回傳 CPU 使用率。
        """
        if key == "LiquidTemp":
            return (status or {}).get("liquid"), "°"
        if key == "CPUTemp":
            v = self.cpu_temp()
            return (v, "°") if v is not None else (self.cpu_load(), "%")
        if key == "GPUTemp":
            return self.gpu_temp(), "°"
        if key == "CPULoad":
            return self.cpu_load(), "%"
        if key == "GPULoad":
            return self.gpu_load(), "%"
        if key == "CPUFrequency":
            return self.cpu_freq(), "GHz"
        if key == "GPUFrequency":
            return self.gpu_freq(), "GHz"
        return None, ""

    def close(self):
        try:
            if self._lhm is not None:
                self._lhm.Close()
        except Exception:
            pass
        try:
            if self._nvml is not None:
                self._nvml.nvmlShutdown()
        except Exception:
            pass

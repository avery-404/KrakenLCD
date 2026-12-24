# -*- coding: utf-8 -*-
"""
穩定性與耗資源問題的回歸測試：壞圖、寫錯的設定、壞掉的 config.json、重連、睡眠喚醒、傳圖失敗等。
全部用假裝置與暫存資料夾，不開 USB、不載入 Fan Control 的 DLL、不動使用者的 config.json。

執行（在專案資料夾）：python -m unittest discover -s tests -v
"""
import copy
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import kraken_device  # noqa: E402
import kraken_lcd as app  # noqa: E402
import rgb  # noqa: E402

with open(os.path.join(ROOT, "config.example.json"), encoding="utf-8") as _f:
    BASE = json.load(_f)


# ---------- 假裝置與假模組 ----------
class FakeBulk:
    """假的 WinUSB 傳圖介面；fail=True 時模擬傳輸失敗（winusbcdc 失敗時回傳 0，不丟例外）。"""

    def __init__(self):
        self.fail = False
        self.timeouts = []

    def write(self, pipe, data):
        return 0 if self.fail else len(data)

    def set_timeout(self, pipe, seconds):
        self.timeouts.append((pipe, seconds))

    def close_winusb_device(self):
        pass


class Dev:
    """整個測試共用的假裝置狀態。"""

    def __init__(self):
        self.opens = 0
        self.writes = []
        self.lcd_info_ok = True      # False：問亮度／方向時裝置不回應
        self.reply_ok = True         # False：傳圖結束沒有任何回應
        self.open_error = None       # 設成例外物件：開啟裝置時丟出
        self.bulk = FakeBulk()

    def make_class(self):
        world = self

        class FakeLCD(kraken_device.KrakenLCD):
            """繼承真正的 KrakenLCD，只換掉最底層的 HID 讀寫。"""

            def open(self):
                world.opens += 1
                if world.open_error:
                    raise world.open_error
                self.dev, self.bulk, self._replies = object(), world.bulk, []
                return self

            def close(self):
                self.dev = self.bulk = None

            def _write(self, data):
                if self.dev is None:
                    raise OSError("裝置已關閉")
                with self.lock:
                    world.writes.append(list(data))
                    head = list(data[:2])
                    if head == [0x30, 0x01] and world.lcd_info_ok:
                        m = [0] * 40
                        m[0], m[1], m[0x18], m[0x1A] = 0x31, 0x01, 80, 1
                        self._replies.append(m)
                    elif head == [0x36, 0x01]:
                        self._replies.append([0x37, 0x01] + [0] * 30)
                    elif head == [0x36, 0x02] and world.reply_ok:
                        m = [0x37, 0x02] + [0] * 30
                        m[14] = 1
                        self._replies.append(m)

            def _read(self, timeout_ms=100):
                if self.dev is None:
                    raise OSError("裝置已關閉")
                if self._replies:
                    return self._replies.pop(0)
                time.sleep(min(timeout_ms, 10) / 1000)
                return []

            def _drain(self):
                self._replies.clear()

        return FakeLCD

    def count(self, *head):
        return sum(1 for d in self.writes if d[:len(head)] == list(head))


class Records(logging.Handler):
    def __init__(self):
        super().__init__()
        self.items = []

    def emit(self, r):
        self.items.append((r.levelname, r.getMessage(), bool(r.exc_info)))

    def count(self, level, text):
        return sum(1 for l, m, _ in self.items if l == level and text in m)


class LoopCase(unittest.TestCase):
    """在背景執行緒跑真正的 run_loop，測試端觀察結果後叫它停。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="klt_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg_path = os.path.join(self.tmp, "config.json")
        self.world = Dev()
        self.log = Records()
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(self.log)
        root.setLevel(logging.INFO)
        self.addCleanup(lambda: (root.removeHandler(self.log), root.setLevel(old_level)))

        fake_sensors = types.ModuleType("sensors")

        class FakeSensors:
            def read(self, key, status=None):
                return 45.0, "°"

            def close(self):
                pass

        fake_sensors.Sensors, fake_sensors.fc_signature, fake_sensors.SHADOW_FAILED = FakeSensors, lambda: None, []
        fake_web = types.ModuleType("webui")

        class SharedState:
            def __init__(self):
                self.lock = threading.Lock()
                self.last_ui = 0.0
                self.status = self.rgb = self.error = self.mode = None
                self.face_index = 0

        fake_web.SharedState, fake_web.start = SharedState, lambda *a, **k: None

        for p in (mock.patch.dict(sys.modules, {"sensors": fake_sensors, "webui": fake_web}),
                  mock.patch.object(app, "CONFIG_PATH", self.cfg_path),
                  mock.patch.object(app, "KrakenLCD", self.world.make_class()),
                  mock.patch.object(app, "fc_update_watch_thread", lambda baseline: None),
                  mock.patch.object(app, "RECONNECT_S", 0.2, create=True),
                  mock.patch.object(kraken_device, "FRAME_SETTLE_S", 0.0),
                  mock.patch.object(app, "_stop", False)):
            p.start()
            self.addCleanup(p.stop)
        self.thread = None
        self.addCleanup(self.stop)

    def base(self, **over):
        c = copy.deepcopy(BASE)
        c.update({"mode": "clock", "rgb": {"enable": False}})
        c.update(over)
        return c

    def write(self, cfg, encoding="utf-8"):
        with open(self.cfg_path, "w", encoding=encoding) as f:
            f.write(cfg if isinstance(cfg, str) else json.dumps(cfg, ensure_ascii=False))
        # 有些檔案系統 mtime 解析度粗，連寫兩次可能一樣：強制往後推，主迴圈才看得出有改
        self._mtime = max(getattr(self, "_mtime", 0) + 1, os.path.getmtime(self.cfg_path))
        os.utime(self.cfg_path, (self._mtime, self._mtime))

    def start(self):
        class Args:
            mode = None

        self.thread = threading.Thread(target=app.run_loop, args=(Args(),), daemon=True)
        self.thread.start()

    def stop(self):
        if self.thread:
            app._stop = True
            self.thread.join(5)
            self.thread = None

    def wait(self, cond, timeout=5.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def frames(self):
        return self.world.count(0x36, 0x02)

    def run_cfg(self, cfg, seconds=1.2):
        self.write(cfg)
        self.start()
        time.sleep(seconds)


class BadInputTest(LoopCase):
    """一個畫面或一個設定值出錯，不能讓整支程式一直重連。"""

    def assert_keeps_running(self):
        self.assert_no_reconnect()
        self.assertGreater(self.frames(), 0)

    def assert_no_reconnect(self):
        self.assertEqual(self.log.count("WARNING", "裝置錯誤"), 0, [m for l, m, _ in self.log.items if l == "WARNING"])
        self.assertEqual(self.world.opens, 1)

    def test_missing_gif_background(self):
        self.run_cfg(self.base(mode="dual", dual=dict(BASE["dual"], gif_background=os.path.join(self.tmp, "no.gif"))))
        self.assert_keeps_running()

    def test_corrupt_image(self):
        bad = os.path.join(self.tmp, "bad.png")
        with open(bad, "wb") as f:
            f.write(b"not an image")
        self.run_cfg(self.base(mode="image", image={"file": bad}))
        self.assert_keeps_running()

    def test_fallback_screen_still_reads_liquid_temperature(self):
        """圖片檔不見改顯示液溫畫面時，也要去讀液溫，不然畫面上沒有數值。"""
        calls = []
        with mock.patch.object(kraken_device.KrakenLCD, "read_status", lambda k, t=0.3: calls.append(t)):
            self.run_cfg(self.base(mode="image", image={"file": os.path.join(self.tmp, "no.png")}))
        self.assertTrue(calls)

    def test_non_numeric_interval(self):
        self.run_cfg(self.base(mode="single", interval_s="fast"))
        self.assert_keeps_running()

    def test_number_written_as_text_is_converted(self):
        cfg = app.sanitize_config({"temp_min": "20", "brightness": "80", "carousel": {"duration_ms": "4000"}})
        self.assertEqual((cfg["temp_min"], cfg["brightness"], cfg["carousel"]["duration_ms"]), (20.0, 80, 4000.0))

    def test_non_numeric_orientation_and_brightness(self):
        self.run_cfg(self.base(orientation="橫", brightness="max"))
        self.assert_keeps_running()

    def test_carousel_entry_not_object(self):
        self.run_cfg(self.base(mode="carousel", carousel={"duration_ms": "x", "faces": ["clock"]}))
        self.assert_keeps_running()

    def test_sections_of_wrong_type(self):
        self.run_cfg(self.base(mode="carousel", carousel=[1], rgb="on"))
        self.assert_keeps_running()

    def test_empty_rgb_gradient(self):
        self.run_cfg(self.base(rgb={"enable": True, "effect": "temperature_monitor", "gradient": []}), 1.5)
        self.assert_no_reconnect()

    def test_bad_rgb_value(self):
        self.run_cfg(self.base(rgb={"enable": True, "effect": "fixed", "brightness": "max"}), 1.5)
        self.assert_no_reconnect()

    def test_device_error_still_reconnects(self):
        """防止上面的容錯攔太多：真正的裝置錯誤還是要重連。"""
        self.run_cfg(self.base(lcd_resend_s=0.1), 0.6)     # 一直重送，下一次寫入才會很快發生
        real = app.KrakenLCD._write

        def boom(k, data):
            app.KrakenLCD._write = real
            raise OSError("拔掉了")

        app.KrakenLCD._write = boom
        self.assertTrue(self.wait(lambda: self.world.opens >= 2))


class ConfigFileTest(LoopCase):
    def test_broken_json_warns_once(self):
        self.run_cfg(self.base(), 0.6)
        self.write('{"mode": "clock",}')
        time.sleep(1.0)
        self.assertEqual(self.log.count("WARNING", "config.json"), 1)
        self.assertEqual(self.world.opens, 1)

    def test_broken_json_then_fixed_is_loaded(self):
        self.run_cfg(self.base(), 0.6)
        self.write('{')
        time.sleep(0.4)
        n = self.log.count("INFO", "載入設定")
        self.write(self.base(brightness=50))
        self.assertTrue(self.wait(lambda: self.log.count("INFO", "載入設定") > n))

    def test_broken_json_at_start(self):
        self.run_cfg('{"mode": "clock",}')
        self.assertEqual(self.world.opens, 1)
        self.assertGreater(self.frames(), 0)

    def test_utf8_bom_is_accepted(self):
        self.write(self.base(), encoding="utf-8-sig")
        self.start()
        self.assertTrue(self.wait(lambda: self.log.count("INFO", "載入設定") > 0))
        self.assertEqual(self.log.count("WARNING", "config.json"), 0)


class ReconnectTest(LoopCase):
    def rgb_threads(self):
        return [t for t in threading.enumerate() if isinstance(t, app.RgbThread) and t.is_alive()]

    def test_old_rgb_thread_is_stopped(self):
        before = len(self.rgb_threads())
        self.run_cfg(self.base(rgb={"enable": True, "effect": "spectrum_wave"}), 0.6)
        real_step = app.FacePlayer.step
        for _ in range(2):
            n = self.world.opens
            boom = [OSError("模擬裝置錯誤")]

            def step(p, k, now, status):
                if boom:
                    raise boom.pop()
                return real_step(p, k, now, status)

            with mock.patch.object(app.FacePlayer, "step", step):
                self.assertTrue(self.wait(lambda: self.world.opens > n))
            time.sleep(0.4)
        self.assertEqual(len(self.rgb_threads()) - before, 1)

    def test_same_error_logs_traceback_once(self):
        self.world.open_error = RuntimeError("找不到 NZXT Kraken")
        self.write(self.base())
        self.start()
        self.assertTrue(self.wait(lambda: self.world.opens >= 5))
        self.stop()
        traces = [m for l, m, tb in self.log.items if tb]
        self.assertEqual(len(traces), 1, traces)


class WakeTest(LoopCase):
    def test_firmware_effect_resent_after_pause(self):
        offset = [0.0]
        real = time.time

        class Clock:
            def __getattr__(self, n):
                return getattr(time, n)

            def time(self):
                return real() + offset[0]

        with mock.patch.object(app, "time", Clock()):
            self.run_cfg(self.base(rgb={"enable": True, "effect": "spectrum_wave"}), 0.8)
            self.assertEqual(self.world.count(0x2A, 0x04), 1)
            offset[0] = 30.0
            self.assertTrue(self.wait(lambda: self.world.count(0x2A, 0x04) == 2, 3))
            self.stop()


class SlowStepTest(LoopCase):
    def test_slow_step_logs_breakdown(self):
        with mock.patch.object(app, "SLOW_STEP_S", 0.0, create=True):
            self.run_cfg(self.base(mode="single"), 1.0)
        msgs = [m for l, m, _ in self.log.items if "畫面更新花了" in m]
        self.assertTrue(msgs, "沒有分段計時紀錄")
        for part in ("讀感測器", "繪圖", "轉換", "傳圖", "CPU"):
            self.assertIn(part, msgs[0])


class SensorHubTest(unittest.TestCase):
    """感測器在背景讀：再慢也不能卡住畫面，CPU 與顯示卡互不影響、分開計時。"""

    class Slow:
        """假感測器：gate 沒打開時，指定的那一組會一直卡著。"""

        def __init__(self, stuck):
            self.stuck, self.gate, self.closed, self.calls = stuck, threading.Event(), 0, []

        def read(self, key, status=None):
            self.calls.append(key)
            if self.stuck and key.startswith(self.stuck):
                self.gate.wait(10)
            return (50.0 if key.startswith("CPU") else 60.0), "°"

        def close(self):
            self.closed += 1

    def make(self, stuck=None, **const):
        s = self.Slow(stuck)
        for k, v in const.items():
            p = mock.patch.object(app.SensorHub, k, v)
            p.start()
            self.addCleanup(p.stop)
        hub = app.SensorHub(s)
        self.addCleanup(hub.close)
        self.addCleanup(s.gate.set)          # 後加的先執行：先放行再關閉
        return hub, s

    def wait(self, cond, timeout=3.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if cond():
                return True
            time.sleep(0.01)
        return False

    def test_first_read_gets_value(self):
        hub, _ = self.make()
        self.assertEqual(hub.read("CPUTemp"), (50.0, "°"))

    def test_stuck_cpu_blocks_neither_caller_nor_gpu(self):
        hub, _ = self.make("CPU")
        t0 = time.time()
        self.assertEqual(hub.read("CPUTemp"), (None, "°"))
        self.assertEqual(hub.read("GPUTemp"), (60.0, "°"))
        self.assertLess(time.time() - t0, 1.5)

    def test_last_value_is_kept_while_stuck(self):
        hub, s = self.make(PERIOD_S=0.02)
        hub.read("CPUTemp")
        s.stuck = "CPU"
        self.assertTrue(self.wait(lambda: hub.busy("CPU") > 0.1))
        t0 = time.time()
        self.assertEqual(hub.read("CPUTemp"), (50.0, "°"))
        self.assertLess(time.time() - t0, 0.1)

    def test_too_old_value_is_not_shown(self):
        hub, s = self.make(PERIOD_S=0.02, MAX_AGE_S=0.2)
        hub.read("CPUTemp")
        s.stuck = "CPU"
        self.assertTrue(self.wait(lambda: hub.busy("CPU") > 0.3))
        self.assertEqual(hub.read("CPUTemp")[0], None)

    def test_unused_sensor_is_not_polled(self):
        hub, s = self.make(PERIOD_S=0.02, ACTIVE_S=0.1)
        hub.read("CPUTemp")
        time.sleep(0.4)
        n = len(s.calls)
        time.sleep(0.2)
        self.assertEqual(len(s.calls), n)
        self.assertNotIn("GPUTemp", s.calls)

    def test_slow_group_is_logged_by_name(self):
        with mock.patch.object(app, "_LOG") as log:
            hub, s = self.make("GPU", SLOW_S=0.1)
            hub.read("GPUTemp")
            s.gate.set()
            self.assertTrue(self.wait(lambda: log.info.called))
            text = log.info.call_args[0][0] % log.info.call_args[0][1:]
        self.assertIn("顯示卡感測器", text)
        self.assertIn("GPUTemp", text)
        self.assertGreater(hub.take_peaks()["GPU"], 0.1)

    def test_liquid_temperature_comes_from_status(self):
        hub, s = self.make()
        self.assertEqual(hub.read("LiquidTemp", {"liquid": 33.5}), (33.5, "°"))
        self.assertEqual(s.calls, [])

    def test_close_does_not_wait_for_or_close_stuck_sensor(self):
        hub, s = self.make("CPU")
        hub.read("CPUTemp")
        t0 = time.time()
        hub.close()
        self.assertLess(time.time() - t0, 3)
        self.assertEqual(s.closed, 0)        # 還在讀的時候關掉底層會當掉


class DeviceTest(unittest.TestCase):
    """kraken_device 本身的行為。"""

    def setUp(self):
        self.world = Dev()
        p = mock.patch.object(kraken_device, "FRAME_SETTLE_S", 0.0)
        p.start()
        self.addCleanup(p.stop)
        quiet = mock.patch.object(kraken_device, "_LOG")   # 預期中的警告不要印到測試輸出
        self.device_log = quiet.start()
        self.addCleanup(quiet.stop)
        self.k = self.world.make_class()()
        self.k.open()

    def test_unreadable_lcd_info_does_not_overwrite_orientation(self):
        self.world.lcd_info_ok = False
        self.assertIsNone(self.k.get_lcd_info())
        self.k.set_brightness_orientation(100, None)
        self.assertEqual(self.world.count(0x30, 0x02), 0)

    def test_unreadable_lcd_info_warns_once(self):
        self.world.lcd_info_ok = False
        self.k.get_lcd_info()
        self.k.get_lcd_info()
        self.assertEqual(self.device_log.warning.call_count, 1)

    def test_both_values_given_need_no_read(self):
        self.world.lcd_info_ok = False
        self.k.set_brightness_orientation(70, 2)
        self.assertEqual([d for d in self.world.writes if d[:2] == [0x30, 0x02]], [[0x30, 0x02, 0x01, 70, 0, 0, 1, 2]])

    def test_dead_bulk_pipe_raises_after_several_frames(self):
        self.world.bulk.fail = True
        self.world.reply_ok = False
        with self.assertRaises(OSError):
            for _ in range(20):
                self.k.send_frame_rgb565(bytes(115200))

    def test_status_reply_missing_but_bulk_ok_recovers(self):
        """偶爾沒回應（之後恢復）不能觸發重連。"""
        for i in range(20):
            self.world.reply_ok = bool(i % 3)
            self.k.send_frame_rgb565(bytes(115200))

    def test_bulk_pipe_gets_timeout(self):
        bulk = FakeBulk()
        liq = types.SimpleNamespace(description="NZXT Kraken", bulk_device=bulk, product_id=1,
                                    connect=lambda: None, disconnect=lambda: None)
        with mock.patch.object(kraken_device, "find_liquidctl_devices", lambda **k: [liq]):
            kraken_device.KrakenLCD().open()
        self.assertEqual([p for p, _ in bulk.timeouts], [0x02])


class ResourceTest(unittest.TestCase):
    def test_numpy_thread_pool_is_limited(self):
        env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
        out = subprocess.run([sys.executable, "-B", "-c",
                              "import kraken_lcd, os; print(os.environ.get('OPENBLAS_NUM_THREADS'))"],
                             cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), "1")

    def test_gif_is_decoded_once(self):
        from PIL import Image
        tmp = tempfile.mkdtemp(prefix="klt_")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "a.gif")
        frames = [Image.new("RGB", (32, 32), (i * 80, 0, 0)) for i in range(3)]
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=50)
        real = Image.open
        with mock.patch.object(app.Image, "open", side_effect=real) as opened:
            a = app.load_gif(path)
            b = app.load_gif(path)
            self.assertEqual(opened.call_count, 1)
            self.assertEqual(len(a), len(b))
            os.utime(path, (time.time() + 5, time.time() + 5))     # 檔案換過：要重新讀
            app.load_gif(path)
            self.assertEqual(opened.call_count, 2)

    def test_replaced_engine_keeps_audio_for_running_thread(self):
        """換音訊燈效時，RGB 執行緒可能還在用舊引擎算這一格：舊引擎的音訊物件不能被抽掉或關掉。"""
        closed = []

        class Meter:
            def __init__(self, cfg):
                pass

            def configure(self, cfg):
                pass

            def close(self):
                closed.append(1)

        with mock.patch.object(rgb, "AudioMeter", Meter):
            old = rgb.RgbEngine({"enable": True, "effect": "audio_level"})
            new = rgb.RgbEngine({"enable": True, "effect": "audio_bass"}, prev=old)
            old.close()
            self.assertIs(old.audio, new.audio)
            self.assertEqual(closed, [])
            new.close()
            self.assertEqual(closed, [1])


class PriorityTest(unittest.TestCase):
    def test_below_normal_priority_is_raised(self):
        """工作排程預設以「低於一般」啟動程式：啟動時要自己調回一般。"""
        code = (
            "import ctypes, kraken_lcd as app\n"
            "from ctypes import wintypes\n"
            "k = ctypes.windll.kernel32\n"
            "k.GetCurrentProcess.restype = wintypes.HANDLE\n"
            "k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]\n"
            "k.GetPriorityClass.argtypes = [wintypes.HANDLE]\n"
            "h = k.GetCurrentProcess()\n"
            "k.SetPriorityClass(h, 0x4000)\n"
            "app.raise_priority()\n"
            "print(hex(k.GetPriorityClass(h)))\n")
        out = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout
        self.assertEqual(out.strip(), "0x20")


class GpuRetryTest(unittest.TestCase):
    def test_gpu_sensor_retries_after_failed_start(self):
        """開機時顯卡驅動還沒好：之後要能重試，不是一直空白到重啟。"""
        import sensors
        ready = []

        def init():
            if not ready:
                raise RuntimeError("driver not ready")

        fake = types.SimpleNamespace(nvmlInit=init, nvmlDeviceGetHandleByIndex=lambda i: "gpu0",
                                     nvmlDeviceGetTemperature=lambda h, n: 55)
        clock = [1000.0]
        with mock.patch.dict(sys.modules, {"pynvml": fake}), \
                mock.patch.object(sensors.time, "monotonic", lambda: clock[0]):
            s = sensors.Sensors.__new__(sensors.Sensors)
            s._nvml = s._gpu = None
            s._init_gpu()
            self.assertIsNone(s.gpu_temp())
            ready.append(1)
            self.assertIsNone(s.gpu_temp())          # 還沒到重試時間
            clock[0] += 60
            self.assertEqual(s.gpu_temp(), 55.0)


class WebTest(unittest.TestCase):
    def serve(self, text, encoding="utf-8"):
        import webui
        from http.server import ThreadingHTTPServer
        tmp = tempfile.mkdtemp(prefix="klt_")
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = os.path.join(tmp, "config.json")
        with open(cfg, "w", encoding=encoding) as f:
            f.write(text)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), webui._make_handler(cfg, webui.SharedState(), None, None, {}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d/api/config" % srv.server_address[1]

    def test_config_with_bom_is_valid_json(self):
        import urllib.request
        body = urllib.request.urlopen(self.serve('{"mode": "clock"}', "utf-8-sig"), timeout=5).read()
        self.assertEqual(json.loads(body.decode("utf-8")), {"mode": "clock"})

    def test_broken_config_returns_error_status(self):
        import urllib.error
        import urllib.request
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.serve("{"), timeout=5)
        self.assertEqual(cm.exception.code, 500)


def js_function(name):
    """從 ui/index.html 取出一個頂層函式的原始碼（到第一個「行首右大括號」為止）。"""
    with open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8") as f:
        html = f.read()
    i = html.find("function %s(" % name)
    if i < 0:
        raise AssertionError("index.html 沒有函式 " + name)
    start = html.rfind("\n", 0, i) + 1
    return html[start:html.index("\n}", i) + 2]


@unittest.skipUnless(shutil.which("node"), "沒有安裝 node，略過網頁腳本測試")
class UiTest(unittest.TestCase):
    def node(self, script):
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(out.stdout)

    def test_changing_effect_keeps_audio_settings(self):
        keep = {"audio_device": "喇叭", "audio_sensitivity": 150, "audio_gate": 5, "audio_auto_gain": False,
                "audio_peak_hold": False, "channel_mask": 3}
        got = self.node(
            "let cfg={rgb:Object.assign({enable:true,effect:'audio_level'},%s)};"
            "const meta={effects:{audio_bass:{}}};const clone=o=>JSON.parse(JSON.stringify(o));"
            "function changed(){};function renderAll(){};\n%s\n"
            "setEffect('audio_bass');console.log(JSON.stringify(cfg.rgb))" % (json.dumps(keep), js_function("setEffect")))
        for k, v in keep.items():
            self.assertEqual(got.get(k), v, k)

    def reload(self, save_timer, server):
        return self.node(
            "let cfg={mode:'clock'},saveTimer=%s,renders=0;function renderAll(){renders++}\n"
            "const fetch=async()=>({ok:true,json:async()=>(%s)});\n%s\n"
            "reloadIfChanged().then(()=>console.log(JSON.stringify([cfg.mode,renders])))"
            % (save_timer, json.dumps(server), js_function("reloadIfChanged")))

    def test_focus_reloads_settings_changed_elsewhere(self):
        self.assertEqual(self.reload("null", {"mode": "dual"}), ["dual", 1])

    def test_focus_does_not_redraw_when_unchanged(self):
        self.assertEqual(self.reload("null", {"mode": "clock"}), ["clock", 0])

    def test_focus_keeps_unsaved_local_change(self):
        self.assertEqual(self.reload("7", {"mode": "dual"}), ["clock", 0])


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
RGB 和 LCD 共用裝置鎖的測試：LCD 傳圖時 RGB 最多只等「一次」完整傳輸，而且絕不插進傳輸中間。

不需要接水冷：用假的 HID／bulk 介面，每次傳圖固定花 TRANSFER_S 秒。
執行（在專案資料夾）：python -m unittest discover -s tests -v
"""
import os
import sys
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# kraken_device 在檔案開頭 import winreg、liquidctl；非 Windows／沒裝時換成空殼，只為了能載入模組
if "winreg" not in sys.modules:
    try:
        import winreg  # noqa: F401
    except ImportError:
        sys.modules["winreg"] = types.ModuleType("winreg")
try:
    import liquidctl  # noqa: F401
except ImportError:
    _lq = types.ModuleType("liquidctl")
    _lq.find_liquidctl_devices = lambda **k: []
    sys.modules["liquidctl"] = _lq

import kraken_device  # noqa: E402
import rgb  # noqa: E402

TRANSFER_S = 0.12      # 假裝置一次完整傳圖的時間


class FakeKraken(kraken_device.KrakenLCD):
    """真正的 send_frame_rgb565／鎖邏輯，只把 USB 傳輸換成計時的假動作，並檢查 RGB 有沒有插進傳輸中間。"""

    def __init__(self):
        super().__init__()
        self.in_transfer = False
        self.interleaved = 0          # 傳輸進行中收到 RGB 封包的次數（必須是 0）
        self.dev = types.SimpleNamespace(
            _write=self._fake_write,
            device=types.SimpleNamespace(clear_enqueued_reports=lambda: None))

    def _fake_write(self, data):
        if data and data[0] == 0x22 and self.in_transfer:
            self.interleaved += 1

    def _send_frame_once(self, data, info):
        self.in_transfer = True
        time.sleep(TRANSFER_S)
        self.in_transfer = False
        return True, None


class RgbWaitTest(unittest.TestCase):
    def test_rgb_waits_at_most_one_transfer(self):
        k = FakeKraken()
        stop = threading.Event()
        data = bytes(240 * 240 * 2)

        def lcd():                                   # 主迴圈：不停送「雙送」畫面（時鐘、資訊圖的情況）
            while not stop.is_set():
                k.send_frame_rgb565(data, double=True)
                time.sleep(0.005)                    # 主迴圈每圈最少睡 5 ms（實際還有繪圖時間）

        waits = []

        def rgb_sender():                            # RGB 執行緒：每 0.17 秒送一格（逐格燈效）
            leds = [(255, 0, 0)] * rgb.LED_COUNT
            while not stop.is_set():
                t0 = time.monotonic()
                rgb.send_frame(k, leds)
                waits.append(time.monotonic() - t0)
                time.sleep(0.17)

        th = [threading.Thread(target=lcd), threading.Thread(target=rgb_sender)]
        for t in th:
            t.start()
        time.sleep(3.0)
        stop.set()
        for t in th:
            t.join(2)

        self.assertGreater(len(waits), 10)
        self.assertGreater(k.frames_sent, 5)
        self.assertEqual(k.interleaved, 0, "RGB 封包插進了傳圖中間")
        # 舊寫法整段雙送都持有鎖，最久要等約 2 × TRANSFER_S；現在最多一次傳輸（留排程餘裕）
        self.assertLess(max(waits), TRANSFER_S * 1.6, "RGB 最久等了 %.0f ms" % (1000 * max(waits)))
        self.assertFalse(k._first_frame)


if __name__ == "__main__":
    unittest.main()

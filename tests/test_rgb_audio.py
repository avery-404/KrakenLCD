# -*- coding: utf-8 -*-
"""
音樂燈效的測試：峰值保持讓兩格之間的鼓點不會漏掉；逐格送出的速率上限可由 stream_max_fps 調整；
rgb-fps 實測指令能跑完（用假裝置）。

執行（在專案資料夾）：python -m unittest discover -s tests -v
"""
import io
import os
import sys
import threading
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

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

import rgb  # noqa: E402

# 先保存真的 AudioMeter 類別：engine() 會暫時把 rgb.AudioMeter 換成假的，
# fake_meter() 必須用這份原始類別建物件，才不會遞迴呼叫到被取代的名稱
_REAL_METER = rgb.AudioMeter

ANALYSIS_S = 0.021      # 音訊分析每格約 21 ms（1024 點、48 kHz）


def fake_meter():
    """不開音訊裝置的 AudioMeter：只用它的 take()，數值由測試自己餵。"""
    m = _REAL_METER.__new__(_REAL_METER)
    m.level = m.bass = 0.0
    m._win_level = m._win_bass = 0.0
    m._ok, m.missing = True, False
    return m


def feed(m, bass):
    """模擬擷取執行緒算完一格：更新瞬間值，並累計峰值（與 _capture 相同）。"""
    m.level = m.bass = bass
    m._win_level = max(m._win_level, m.level)
    m._win_bass = max(m._win_bass, m.bass)


class FakeDev:
    def __init__(self):
        self.lock = threading.RLock()
        self.frames = []
        self.hw = []                                  # 韌體燈效封包（0x2A 0x04）

    def _write(self, data):
        if data[:2] == [0x22, 0x10]:
            self.frames.append(list(data[4:7]))       # 第一顆 LED 的 G,R,B
        elif data[:2] == [0x2A, 0x04]:
            self.hw.append(list(data))


def engine(extra=None):
    cfg = {"enable": True, "effect": "audio_bass", "colors": ["#FFFFFF"], "fps": 20}
    cfg.update(extra or {})
    # RgbEngine 建構時會 new 一個 AudioMeter，真的會開背景執行緒去初始化
    # WASAPI／PortAudio；PortAudio 初始化非執行緒安全，本檔建立約 10 個引擎，
    # 多個執行緒同時初始化曾讓完整測試以 0xC0000005 崩潰。
    # 因此建構期間直接把 AudioMeter 換成假的，根本不啟動任何音訊執行緒。
    with mock.patch.object(rgb, "AudioMeter", lambda *a, **k: fake_meter()):
        e = rgb.RgbEngine(cfg)
    if e.audio is None:                               # 非音訊效果也補上假的，維持原行為
        e.audio = fake_meter()
    return e


def run_beats(e, seconds=60.0, bpm=128, beat_s=0.08):
    """
    模擬 seconds 秒、bpm 拍的低音（每拍亮 beat_s 秒），RGB 依速率上限送出。
    回傳 (拍數, 燈「由暗轉亮」閃了幾次)：每一拍都閃一次才算跟上節奏。
    """
    dev, period, t = FakeDev(), 60.0 / bpm, 0.0
    while t < seconds:
        feed(e.audio, 1.0 if t % period < beat_s else 0.0)
        e.tick(dev, 1000.0 + t)
        t += ANALYSIS_S
    lit = [f[1] > 128 for f in dev.frames]
    flashes = sum(1 for a, b in zip([False] + lit, lit) if b and not a)
    return int(seconds // period), flashes


class PeakHoldTest(unittest.TestCase):
    def test_peak_hold_catches_more_beats(self):
        # 每秒 4 格：瞬間取樣常剛好落在兩拍之間而漏拍，峰值保持把兩格之間的拍留到下一格
        beats, inst = run_beats(engine({"stream_max_fps": 4, "audio_peak_hold": False}))
        _, peak = run_beats(engine({"stream_max_fps": 4}))
        self.assertGreater(peak, inst * 1.15, "峰值保持 %d 次、瞬間取樣 %d 次（共 %d 拍）" % (peak, inst, beats))

    def test_rate_limits_flashes(self):
        # 128 BPM 一拍約 0.47 秒；燈要「暗→亮」至少要兩格，所以每秒 2.5 格最多只能閃出一半的拍
        beats, f25 = run_beats(engine())
        _, f6 = run_beats(engine({"stream_max_fps": 6}))
        self.assertLessEqual(f25, beats * 0.55)
        self.assertGreaterEqual(f6, beats * 0.95)

    def test_take_resets_to_current(self):
        m = fake_meter()
        feed(m, 0.9)
        feed(m, 0.1)
        self.assertEqual(m.take(), (0.9, 0.9))
        self.assertEqual(m.take(), (0.1, 0.1))         # 取過之後從目前值重新累計


class StreamCapTest(unittest.TestCase):
    def _count(self, extra):
        e = engine(dict(extra, audio_peak_hold=False))   # 速率上限和峰值保持無關，用瞬間值讓每格都不同
        dev = FakeDev()
        t, i = 0.0, 0
        while t < 20.0:
            feed(e.audio, (i % 7) / 7.0)                # 一直在變，避免「畫面沒變不重送」
            e.tick(dev, 1000.0 + t)
            t += 0.01
            i += 1
        return len(dev.frames) / 20.0

    def test_default_cap(self):
        self.assertAlmostEqual(self._count({}), rgb.STREAM_MAX_FPS, delta=0.3)

    def test_configurable_cap(self):
        self.assertAlmostEqual(self._count({"stream_max_fps": 8}), 8, delta=0.6)


class AudioBassHwTest(unittest.TestCase):
    """audio_bass_hw：低音燈效改用韌體固定色封包，顏色與亮度正確、速率照上限。"""

    def test_sends_fixed_packets(self):
        e = engine({"audio_bass_hw": True, "hw_max_fps": 10, "colors": ["#FF8000"], "brightness": 50,
                    "audio_peak_hold": False})
        dev = FakeDev()
        t = 0.0
        while t < 2.0:
            feed(e.audio, 1.0 if int(t * 10) % 2 == 0 else 0.0)
            e.tick(dev, 1000.0 + t)
            t += 0.01
        self.assertEqual(dev.frames, [])                         # 沒用 Direct 封包
        self.assertGreaterEqual(len(dev.hw), 15)                 # 每秒約 10 格
        lit = [p for p in dev.hw if any(p[7:10])]          # 顏色從第 7 byte 開始（模式值、2 byte 速度之後）
        self.assertTrue(lit)
        p = lit[0]
        self.assertEqual(p[4], 0x00)                             # 固定顏色模式
        self.assertEqual(p[7:10], [64, 128, 0])                  # G,R,B：#FF8000 乘亮度 50%，只乘一次

    def test_default_hw_cap(self):
        # 固定色封包預設每秒 5 格（實測 6 會動、10 不動），不受 Direct 的 stream_max_fps 影響
        e = engine({"audio_bass_hw": True, "audio_peak_hold": False, "stream_max_fps": 2.5})
        dev = FakeDev()
        t, i = 0.0, 0
        while t < 20.0:
            feed(e.audio, (i % 7) / 7.0)
            e.tick(dev, 1000.0 + t)
            t += 0.01
            i += 1
        self.assertAlmostEqual(len(dev.hw) / 20.0, rgb.HW_FIXED_MAX_FPS, delta=0.4)

    def test_default_off(self):
        e = engine()
        dev = FakeDev()
        feed(e.audio, 1.0)
        e.tick(dev, 1000.0)
        self.assertEqual(dev.hw, [])
        self.assertEqual(len(dev.frames), 1)


class RgbFpsCommandTest(unittest.TestCase):
    def test_runs_with_fake_device(self):
        import kraken_lcd as K
        dev = FakeDev()

        class FakeK:
            def __init__(self, need_bulk=True):
                self.lock, self._write = dev.lock, dev._write

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        saved = (K.KrakenLCD, K.RGB_FPS_STEPS, K.RGB_FPS_STEP_S, K.time.sleep)
        K.KrakenLCD, K.RGB_FPS_STEPS, K.RGB_FPS_STEP_S = FakeK, (("direct", 10), ("fixed", 20)), 0.3
        K.time.sleep = lambda s: saved[3](min(s, 0.05))
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                K.cmd_rgb_fps()
        finally:
            K.KrakenLCD, K.RGB_FPS_STEPS, K.RGB_FPS_STEP_S, K.time.sleep = saved
        self.assertIn("每格寫入平均", out.getvalue())
        self.assertGreater(len(dev.frames), 2)
        self.assertGreater(len(dev.hw), 2)


if __name__ == "__main__":
    unittest.main()

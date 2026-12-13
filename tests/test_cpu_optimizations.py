# -*- coding: utf-8 -*-
"""
效能優化的回歸測試：確認省 CPU 的寫法和原本的「整張畫布」寫法結果逐像素相同，
以及略過重複畫面、感測器節流的行為正確。

執行（在專案資料夾）：python -m unittest discover -s tests -v
不需要接水冷、不需要 Windows（kraken_device 用到的 winreg／liquidctl 在這裡用假模組代替）。
"""
import math
import os
import random
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# kraken_lcd → kraken_device 在檔案開頭 import winreg、liquidctl；非 Windows／沒裝時換成空殼，只為了能載入模組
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

import render  # noqa: E402
from render import SIZE, SS, W, _X, _Y  # noqa: E402


# ---------- 原本的寫法（整張 960×960 計算），當作對照組 ----------
def ref_disk(cx, cy, r):
    return (_X - cx) ** 2 + (_Y - cy) ** 2 <= r * r


def ref_ring(cx, cy, r, width):
    d = np.hypot(_X - cx, _Y - cy)
    return np.abs(d - r) <= width / 2


def ref_tapered(x0, y0, r0, x1, y1, r1):
    vx, vy = x1 - x0, y1 - y0
    L2 = vx * vx + vy * vy or 1e-6
    t = np.clip(((_X - x0) * vx + (_Y - y0) * vy) / L2, 0, 1)
    px, py = x0 + t * vx, y0 + t * vy
    rr = r0 + (r1 - r0) * t
    return (_X - px) ** 2 + (_Y - py) ** 2 <= rr * rr


def ref_arc_mask(cx, cy, r, width, start, sweep):
    dx, dy = _X - cx, _Y - cy
    d = np.hypot(dx, dy)
    ang = (np.degrees(np.arctan2(dy, dx)) - start) % 360.0
    band = np.abs(d - r) <= width / 2
    inside = ang <= sweep
    a0, a1 = math.radians(start), math.radians(start + sweep)
    cap0 = ref_disk(cx + r * math.cos(a0), cy + r * math.sin(a0), width / 2)
    cap1 = ref_disk(cx + r * math.cos(a1), cy + r * math.sin(a1), width / 2)
    mask = (band & inside) | cap0 | cap1
    rel = np.where(ang > (sweep + 360) / 2, ang - 360.0, ang)
    return mask, rel


class RefLayer:
    """原本的 Layer：每次 paint 都算整張畫布。"""

    def __init__(self):
        self.col = np.zeros((W, W, 3), np.float32)
        self.a = np.zeros((W, W), np.float32)

    def paint(self, mask, color):
        m = mask.astype(np.float32)
        c = np.asarray(color, np.float32)
        self.col = self.col * (1 - m)[..., None] + (c * m[..., None])
        self.a = self.a * (1 - m) + m

    def downsample(self):
        col = self.col.reshape(SIZE, SS, SIZE, SS, 3).mean(axis=(1, 3))
        a = self.a.reshape(SIZE, SS, SIZE, SS).mean(axis=(1, 3))
        return col, a


class GeometryTest(unittest.TestCase):
    """限制範圍計算的形狀遮罩，必須和整張計算完全相同（包含超出畫布邊緣的情況）。"""

    def setUp(self):
        self.rnd = random.Random(1234)

    def _pt(self):
        return self.rnd.uniform(-30, 270), self.rnd.uniform(-30, 270)

    def test_disk(self):
        for _ in range(40):
            cx, cy = self._pt()
            r = self.rnd.uniform(0.1, 60)
            np.testing.assert_array_equal(render.disk(cx, cy, r), ref_disk(cx, cy, r))

    def test_ring(self):
        for _ in range(20):
            cx, cy = self._pt()
            r, w = self.rnd.uniform(1, 130), self.rnd.uniform(0.5, 25)
            np.testing.assert_array_equal(render.ring(cx, cy, r, w), ref_ring(cx, cy, r, w))

    def test_tapered_and_segment(self):
        for _ in range(40):
            (x0, y0), (x1, y1) = self._pt(), self._pt()
            r0, r1 = self.rnd.uniform(0.2, 6), self.rnd.uniform(0.2, 6)
            np.testing.assert_array_equal(render.tapered(x0, y0, r0, x1, y1, r1), ref_tapered(x0, y0, r0, x1, y1, r1))
        # 長度為 0 的線段
        np.testing.assert_array_equal(render.segment(50, 50, 50, 50, 3), ref_tapered(50, 50, 1.5, 50, 50, 1.5))

    def test_arc_mask(self):
        for _ in range(15):
            start, sweep = self.rnd.uniform(-180, 360), self.rnd.uniform(0.005, 340)
            r, w = self.rnd.uniform(20, 115), self.rnd.uniform(4, 25)
            m, rel = render.arc_mask(120, 120, r, w, start, sweep)
            rm, rrel = ref_arc_mask(120, 120, r, w, start, sweep)
            np.testing.assert_array_equal(m, rm)
            np.testing.assert_array_equal(rel, rrel)

    def test_cached_arrays_are_read_only(self):
        """快取的遮罩是唯讀：誰想就地修改會直接報錯，不會悄悄汙染下一張畫面。"""
        m = render.ring(120, 120, 107.5, 22)
        with self.assertRaises(ValueError):
            m[0, 0] = True


class LayerTest(unittest.TestCase):
    """只算外接矩形的 paint／downsample，必須和整張計算完全相同。"""

    def test_random_paints_match_reference(self):
        rnd = random.Random(99)
        lay, ref = render.Layer(), RefLayer()
        grad = render.gradient_space([(0, (255, 0, 0)), (1, (0, 0, 255))], _X / SIZE, "linear")
        for i in range(25):
            kind = i % 4
            cx, cy = rnd.uniform(-20, 260), rnd.uniform(-20, 260)
            if kind == 0:
                mask = ref_disk(cx, cy, rnd.uniform(1, 50))                     # bool 遮罩
            elif kind == 1:
                mask = render.text_mask("12", render.BOLD, rnd.uniform(10, 90), cx, cy)   # 0~1 浮點遮罩（抗鋸齒文字）
            elif kind == 2:
                mask = np.zeros((W, W), bool)                                   # 空遮罩
            else:
                mask = ref_ring(120, 120, rnd.uniform(20, 110), rnd.uniform(2, 20))
            color = grad if i % 3 == 0 else (rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255))
            lay.paint(mask, color)
            ref.paint(mask, color)
        np.testing.assert_array_equal(lay.col, ref.col)
        np.testing.assert_array_equal(lay.a, ref.a)
        for got, want in zip(lay.downsample(), ref.downsample()):
            np.testing.assert_array_equal(got, want)

    def test_callable_color(self):
        """color 傳函式時只算遮罩範圍，結果和傳整張顏色陣列相同。"""
        t = _X / SIZE
        full = render.gradient_space([(0, (10, 200, 30)), (1, (250, 20, 90))], t, "linear")
        mask = ref_disk(80, 150, 40)
        a, b = render.Layer(), RefLayer()
        a.paint(mask, lambda sl: render.gradient_space([(0, (10, 200, 30)), (1, (250, 20, 90))], t[sl], "linear"))
        b.paint(mask, full)
        np.testing.assert_array_equal(a.col, b.col)

    def test_empty_layer_downsample(self):
        col, a = render.Layer().downsample()
        self.assertFalse(col.any() or a.any())

    def test_static_gradient_matches_direct(self):
        stops = render.norm_stops([[0, "#00ffd3"], [100, "#0d00ff"]])
        got = render.static_gradient(stops, "y", "oklab")
        want = np.asarray(render.gradient_space(stops, _Y / SIZE, "oklab"), np.float32)
        np.testing.assert_array_equal(got, want)
        self.assertIs(render.static_gradient(stops, "y", "oklab"), got)     # 第二次直接用快取


class FacesRenderTest(unittest.TestCase):
    """每種版面都能畫，且用快取第二次畫出來和第一次完全相同。"""

    def test_all_faces(self):
        import datetime
        R = render.Reading
        now = datetime.datetime(2026, 11, 15, 9, 33, 41)
        faces = [
            ({"type": "single", "style": "radial-fill-v2"}, [R(36.1, "°", "Liquid", 0, 100)]),
            ({"type": "single", "style": "radial-fill-v2", "use_ring_gradient": True}, [R(77, "°", "Liquid", 0, 100)]),
            ({"type": "single", "style": "full-fill"}, [R(36.1, "°", "Liquid", 0, 100)]),
            ({"type": "dual", "style": "bars"}, [R(52, "°", "CPU", 0, 100), R(61, "°", "GPU", 0, 100)]),
            ({"type": "dual", "style": "arcs"}, [R(4.7, "GHz", "CPU", 0, 6), R(2.5, "GHz", "GPU", 0, 3)]),
            ({"type": "triple"}, [R(52, "°", "CPU", 0, 100), R(30, "%", "GPU", 0, 100), R(4.7, "GHz", "CPU", 0, 6)]),
            ({"type": "clock", "style": "analog"}, []),
            ({"type": "clock", "style": "digital"}, []),
            ({"type": "clock", "style": "digital_gradient"}, []),
        ]
        for face, rds in faces:
            a = render._overlay_draw(face, rds, now)
            b = render._overlay_draw(face, rds, now)
            for x, y in zip(a, b):
                np.testing.assert_array_equal(x, y)
            img = render.compose(a)
            self.assertEqual(img.size, (SIZE, SIZE))


class SkipIdenticalFrameTest(unittest.TestCase):
    """畫面沒變就不重送；換頁、新設定或超過 lcd_resend_s 秒照樣送；設 0 恢復每次都送。"""

    def setUp(self):
        import kraken_lcd
        self.K = kraken_lcd

    class FakeK:
        def __init__(self):
            self._first_frame = True
            self.sent = 0

        def send_frame_rgb565(self, data, double=False):
            self._first_frame = False
            self.sent += 1

    def _player(self, cfg):
        face = {"type": "clock", "style": "digital"}
        return self.K.FacePlayer(face, cfg, None, 0)

    def test_skip_and_periodic_resend(self):
        from PIL import Image
        k = self.FakeK()
        p = self._player({"lcd_resend_s": 10})
        img = Image.new("RGB", (240, 240), (1, 2, 3))
        real_time = self.K.time.time
        t = [1000.0]
        self.K.time.time = lambda: t[0]
        try:
            p._send(k, img)                 # 第一張（first_frame）一定送
            p._send(k, img)                 # 相同畫面：略過
            t[0] += 5
            p._send(k, img)                 # 還沒到 10 秒：略過
            self.assertEqual(k.sent, 1)
            t[0] += 6
            p._send(k, img)                 # 超過 10 秒：重送一次防裝置重置
            self.assertEqual(k.sent, 2)
            p._send(k, Image.new("RGB", (240, 240), (9, 9, 9)))   # 畫面變了：馬上送
            self.assertEqual(k.sent, 3)
            k._first_frame = True           # 換頁／新設定：不管內容一定送
            p._send(k, Image.new("RGB", (240, 240), (9, 9, 9)))
            self.assertEqual(k.sent, 4)
            p._send(k, Image.new("RGB", (240, 240), (9, 9, 9)), double=False)   # GIF 背景：照舊每格都送
            self.assertEqual(k.sent, 5)
        finally:
            self.K.time.time = real_time

    def test_zero_disables_skipping(self):
        from PIL import Image
        k = self.FakeK()
        p = self._player({"lcd_resend_s": 0})
        img = Image.new("RGB", (240, 240), (1, 2, 3))
        for _ in range(3):
            p._send(k, img)
        self.assertEqual(k.sent, 3)


class CpuUpdateThrottleTest(unittest.TestCase):
    """LibreHardwareMonitor 的 Update() 在 CPU_UPDATE_S 內只呼叫一次，溫度／使用率／時脈共用。"""

    def test_throttle(self):
        import sensors
        s = sensors.Sensors.__new__(sensors.Sensors)      # 不跑 __init__（不載入 DLL／NVML）
        calls = []
        s._cpu_hw = types.SimpleNamespace(Update=lambda: calls.append(1))
        import time as _time
        t = [100.0]
        orig = _time.monotonic
        _time.monotonic = lambda: t[0]
        try:
            s._update_cpu()
            s._update_cpu()
            self.assertEqual(len(calls), 1)
            t[0] += s.CPU_UPDATE_S
            s._update_cpu()
            self.assertEqual(len(calls), 2)
        finally:
            _time.monotonic = orig


if __name__ == "__main__":
    unittest.main()

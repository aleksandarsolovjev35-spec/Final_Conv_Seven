"""Злые заглушки для camera_io: зависание, чернота, старое изображение.

Запуск:  cd simple && python -m unittest test_camera_io -v
Железо не нужно: вместо cv2.VideoCapture подставляется FakeCapture.
"""

import time
import unittest

import numpy as np

from camera_io import FRESH_STEP, CameraError, Cameras

# «Нормальный» кадр: горизонтальный градиент — есть и яркость, и разброс.
_RAMP = np.linspace(40, 200, 1280, dtype=np.float32)[None, :, None]
FRAME = np.repeat(np.repeat(_RAMP, 720, axis=0), 3, axis=2).astype(np.uint8)


class FakeCapture:
    """mode: ok | black | grey | dim | frozen | late | small | no_frame | closed | hang."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.reads = 0
        self.frozen = None
        self.become_black_after = None      # имитация отказа посреди работы
        self.sets = []

    def isOpened(self):
        return self.mode != "closed"

    def set(self, prop, value):
        self.sets.append((prop, value))
        return True

    def grab(self):
        if self.mode == "hang":
            time.sleep(30)                  # драйвер «задумался» навсегда
        return True

    def read(self):
        if self.mode == "hang":
            time.sleep(30)
        self.reads += 1
        if self.become_black_after is not None and self.reads > self.become_black_after:
            return True, self._live(np.zeros_like(FRAME))
        if self.mode == "black":
            return True, self._live(np.zeros_like(FRAME))
        if self.mode == "frozen":           # всегда один и тот же буфер
            if self.frozen is None:
                self.frozen = FRAME.copy()
            return True, self.frozen
        if self.mode == "grey":
            return True, self._live(np.full_like(FRAME, 128))
        if self.mode == "dim":              # темно, но блик виден — это норма
            frame = np.zeros_like(FRAME)
            frame[300:420, 400:900] = 200
            return True, self._live(frame)
        if self.mode == "late" and self.reads <= 2:   # автоэкспозиция не устоялась
            return True, self._live(np.zeros_like(FRAME))
        if self.mode == "small":
            return True, np.zeros((360, 640, 3), np.uint8)
        if self.mode == "no_frame":
            return False, None
        return True, self._live(FRAME.copy())

    def _live(self, frame):
        """Живой сенсор всегда шумит: соседние кадры не могут быть равны."""
        col = FRESH_STEP * (self.reads % 160)         # точка попадает в сетку сверки
        frame[0, col, :] = (frame[0, col, :].astype(np.int16) + 1) % 255
        return frame

    def release(self):
        pass


def make(modes, timeout=0.2, probe_attempts=1, max_read_seconds=0.5):
    """Cameras на заглушках: modes = {"INPUT_LEFT": "ok", ...}."""
    return Cameras(
        {role: role for role in modes},      # вместо индексов — сами роли
        timeout=timeout,
        attempts=1,
        retry_delay=0.0,
        probe_attempts=probe_attempts,
        probe_delay=0.0,
        max_read_seconds=max_read_seconds,
        capture_factory=lambda cam_id: FakeCapture(modes[cam_id]),
    )


class CameraIOTest(unittest.TestCase):

    def test_grab_returns_frames(self):
        cams = make({"INPUT_LEFT": "ok", "INPUT_RIGHT": "ok"})
        frames = cams.grab("INPUT_LEFT", "INPUT_RIGHT")
        self.assertEqual(set(frames), {"INPUT_LEFT", "INPUT_RIGHT"})
        self.assertEqual(frames["INPUT_LEFT"].shape, (720, 1280, 3))

    def test_open_reports_brightness_and_latency(self):
        cams = make({"TOP": "ok"})
        stats = cams.last_stats["TOP"]
        self.assertGreater(stats["mean"], 5)
        self.assertGreater(stats["p99"], 12)
        self.assertGreater(stats["std"], 1)
        self.assertGreaterEqual(cams.last_elapsed["TOP"], 0.0)

    def test_black_frame_fails_at_open(self):
        with self.assertRaises(CameraError) as ctx:
            make({"TOP": "black"})
        self.assertIn("чёрный", str(ctx.exception))
        self.assertIn("TOP", str(ctx.exception))
        self.assertEqual(ctx.exception.kind, "black")

    def test_uniform_grey_frame_fails(self):
        with self.assertRaises(CameraError) as ctx:
            make({"SPIDER_IN": "grey"})
        self.assertIn("без деталей", str(ctx.exception))
        self.assertEqual(ctx.exception.kind, "uniform")

    def test_frozen_stream_fails(self):
        """Кадры одинаковые: картинка есть, но она старая."""
        cams = make({"SPIDER_OUT": "frozen"})
        with self.assertRaises(CameraError) as ctx:
            cams.grab("SPIDER_OUT")
        self.assertIn("не обновляется", str(ctx.exception))
        self.assertEqual(ctx.exception.kind, "stale")

    def test_slow_response_fails(self):
        cams = make({"TOP": "ok"})
        cams.max_read_seconds = 0.0                 # любой ответ «слишком медленный»
        with self.assertRaises(CameraError) as ctx:
            cams.grab("TOP")
        self.assertIn("отвечает", str(ctx.exception))
        self.assertEqual(ctx.exception.kind, "slow")

    def test_late_exposure_is_ok(self):
        """Два первых кадра чёрные — это норма, ждём валидный."""
        cams = make({"TOP": "late"}, probe_attempts=5)
        self.assertEqual(cams.caps["TOP"].reads, 3)
        self.assertEqual(cams.grab("TOP")["TOP"].shape, (720, 1280, 3))

    def test_dim_frame_with_bright_spot_is_ok(self):
        cams = make({"TOP": "dim"})
        self.assertEqual(cams.grab("TOP")["TOP"].shape, (720, 1280, 3))

    def test_black_frame_mid_run_faults(self):
        """Камера ослепла после открытия: ошибка, поток при этом жив."""
        cams = make({"TOP": "ok", "SPIDER_IN": "ok"})
        cams.caps["TOP"].become_black_after = 1     # один кадр уже снят пробой
        with self.assertRaises(CameraError) as ctx:
            cams.grab("TOP")
        self.assertIn("чёрный", str(ctx.exception))
        self.assertFalse(cams.stuck)
        self.assertEqual(cams.grab("SPIDER_IN")["SPIDER_IN"].shape, (720, 1280, 3))

    def test_hang_raises_and_latches(self):
        cams = make({"INPUT_LEFT": "ok"}, timeout=0.15)
        cams.caps["INPUT_LEFT"].mode = "hang"
        started = time.monotonic()
        with self.assertRaises(CameraError) as ctx:
            cams.grab("INPUT_LEFT")
        self.assertLess(time.monotonic() - started, 1.0)   # не ждали 30 с
        self.assertTrue(cams.stuck)
        self.assertEqual(ctx.exception.kind, "timeout")

        started = time.monotonic()
        with self.assertRaises(CameraError) as ctx:
            cams.grab("INPUT_LEFT")
        self.assertLess(time.monotonic() - started, 0.05)  # мгновенно, не 5 с
        self.assertIn("завис", str(ctx.exception))

    def test_no_frame_fails_open(self):
        with self.assertRaises(CameraError) as ctx:
            make({"SPIDER_IN": "no_frame"})
        self.assertEqual(ctx.exception.kind, "no_frame")

    def test_wrong_resolution_fails_open(self):
        with self.assertRaises(CameraError) as ctx:
            make({"TOP": "small"})
        self.assertIn("640x360", str(ctx.exception))

    def test_closed_camera_fails_open(self):
        with self.assertRaises(CameraError) as ctx:
            make({"INPUT_LEFT": "closed"})
        self.assertIn("не открылась", str(ctx.exception))
        self.assertEqual(ctx.exception.kind, "open")


if __name__ == "__main__":
    unittest.main(verbosity=2)

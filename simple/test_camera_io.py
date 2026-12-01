"""Злые заглушки для camera_io: зависание, чёрный кадр, отказ открытия.

Запуск:  cd simple && python -m unittest test_camera_io -v
Железо не нужно: вместо cv2.VideoCapture подставляется FakeCapture.
"""

import time
import unittest

import numpy as np

import camera_io
from camera_io import CameraError, Cameras


class FakeCapture:
    """Камера-заглушка. mode: ok | hang | black | small | no_frame | closed."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.sets = []

    def isOpened(self):
        return self.mode != "closed"

    def set(self, prop, value):
        self.sets.append((prop, value))
        return True

    def grab(self):
        if self.mode == "hang":
            time.sleep(30)                   # драйвер «задумался» навсегда
        return True

    def read(self):
        if self.mode == "hang":
            time.sleep(30)
        if self.mode == "black":
            return True, np.zeros((720, 1280, 3), np.uint8)
        if self.mode == "small":
            return True, np.zeros((360, 640, 3), np.uint8)
        if self.mode == "no_frame":
            return False, None
        return True, np.full((720, 1280, 3), 128, np.uint8)

    def release(self):
        pass


def make(modes, timeout=0.2):
    """Cameras на заглушках: modes = {"INPUT_LEFT": "ok", ...}."""
    return Cameras(
        {role: role for role in modes},      # вместо индексов — сами роли
        timeout=timeout,
        attempts=1,
        retry_delay=0.0,
        capture_factory=lambda cam_id: FakeCapture(modes[cam_id]),
    )


class CameraIOTest(unittest.TestCase):

    def test_grab_returns_frames(self):
        cams = make({"INPUT_LEFT": "ok", "INPUT_RIGHT": "ok"})
        frames = cams.grab("INPUT_LEFT", "INPUT_RIGHT")
        self.assertEqual(set(frames), {"INPUT_LEFT", "INPUT_RIGHT"})
        self.assertEqual(frames["INPUT_LEFT"].shape, (720, 1280, 3))

    def test_hang_raises_and_latches(self):
        cams = make({"INPUT_LEFT": "hang"}, timeout=0.15)
        started = time.monotonic()
        with self.assertRaises(CameraError):
            cams.grab("INPUT_LEFT")
        self.assertLess(time.monotonic() - started, 1.0)   # не ждали 30 с
        self.assertTrue(cams.stuck)

        started = time.monotonic()
        with self.assertRaises(CameraError) as ctx:
            cams.grab("INPUT_LEFT")
        self.assertLess(time.monotonic() - started, 0.05)  # мгновенно, не 5 с
        self.assertIn("завис", str(ctx.exception))

    def test_black_frame_is_error(self):
        cams = make({"TOP": "black"})
        with self.assertRaises(CameraError) as ctx:
            cams.grab("TOP")
        self.assertIn("чёрный", str(ctx.exception))

    def test_wrong_resolution_is_error(self):
        cams = make({"TOP": "small"})
        with self.assertRaises(CameraError) as ctx:
            cams.grab("TOP")
        self.assertIn("640x360", str(ctx.exception))

    def test_no_frame_is_error(self):
        cams = make({"SPIDER_IN": "no_frame"})
        with self.assertRaises(CameraError):
            cams.grab("SPIDER_IN")

    def test_worker_survives_normal_error(self):
        """Ошибка кадра — не зомби: поток жив, следующая камера читается."""
        cams = make({"TOP": "black", "SPIDER_IN": "ok"})
        with self.assertRaises(CameraError):
            cams.grab("TOP")
        self.assertFalse(cams.stuck)
        self.assertEqual(cams.grab("SPIDER_IN")["SPIDER_IN"].shape, (720, 1280, 3))

    def test_closed_camera_fails_open(self):
        with self.assertRaises(CameraError) as ctx:
            make({"INPUT_LEFT": "closed"})
        self.assertIn("не открылась", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)

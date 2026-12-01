"""Семь USB-камер за одним I/O-потоком.

Все обращения к устройствам идут через один рабочий поток. Главный поток
ставит заявку и ждёт ответ с дедлайном, поэтому зависший драйвер
останавливает линию, но не вешает её.

После первого таймаута поток считается мёртвым: устройство осталось в
неизвестном состоянии, переоткрывать его в этом же процессе нельзя —
только перезапуск программы. Все последующие обращения падают мгновенно,
а не ждут ещё раз по 5 секунд.
"""

from __future__ import annotations

import queue
import threading
import time

import cv2
import numpy as np

EXPECTED_SIZE = (1280, 720)
EXPECTED_FPS = 30
CAPTURE_TIMEOUT = 5.0        # норма ~30-60 мс; секунды — уже переподключение USB
OPEN_TIMEOUT = 10.0          # DirectShow умеет думать долго при первом открытии
BLACK_MEAN_MAX = 5.0         # «почти чёрный» кадр: средняя яркость
BLACK_P99_MAX = 12.0         # и 99-й перцентиль — чтобы не путать с контражуром
UNIFORM_STD_MAX = 1.0        # разброс: сенсор отдаёт константу, а не картинку
PROBE_ATTEMPTS = 30          # после открытия камера отдаёт чёрное, пока не устоится
PROBE_DELAY = 0.03           # ~0.9 с суммарно, как в camera_diagnostic
DIM_MEAN_WARN = 20.0         # темно, но формально не чёрно — предупредить оператора


class CameraError(RuntimeError):
    """Камера не отдала кадр. Линия обязана встать в FAULT."""


class Cameras:
    """Владелец устройств: открытие, чтение, проверка кадра."""

    def __init__(
        self,
        mapping,
        timeout=CAPTURE_TIMEOUT,
        attempts=2,
        retry_delay=2.0,
        probe_attempts=PROBE_ATTEMPTS,
        probe_delay=PROBE_DELAY,
        capture_factory=None,
    ):
        self.mapping = dict(mapping)
        self.probe_attempts = int(probe_attempts)
        self.probe_delay = float(probe_delay)
        self.last_stats = {}
        self.timeout = float(timeout)
        self.attempts = int(attempts)
        self.retry_delay = float(retry_delay)
        self.caps = {}
        self.stuck = False
        self.reason = ""
        self._factory = capture_factory or cv2.VideoCapture
        self._requests = queue.Queue()
        self._worker = threading.Thread(
            target=self._serve, name="camera-io", daemon=True,
        )
        self._worker.start()
        self.open_all()

    # ---------- публичное ----------

    def grab(self, *roles):
        """Снимок указанных ролей строго по одной. Буфер не дренируем:
        ``grab()`` сам выбрасывает устаревший кадр и забирает свежий."""
        return {role: self._read(role) for role in roles}

    def open_all(self):
        """Открыть все камеры. Сбой на контроллере валит всех — поэтому
        переоткрываем весь набор, а не отдельную роль."""
        for attempt in range(1, self.attempts + 1):
            failed = {}
            for role, cam_id in self.mapping.items():
                try:
                    self.caps[role] = self._call(
                        lambda i=cam_id, r=role: self._open(i, r), OPEN_TIMEOUT, role,
                    )
                    self.probe(role)          # чёрный кадр — такой же отказ
                except CameraError as exc:
                    failed[role] = str(exc)
            if not failed:
                self._report()
                return
            self.reason = "; ".join(failed.values())
            print(f"[CAMERA] попытка {attempt}/{self.attempts}: {self.reason}")
            if self.stuck or attempt == self.attempts:
                raise CameraError(self.reason)
            time.sleep(self.retry_delay)

    def close(self):
        """Отпустить устройства, не дожидаясь зависшего потока.

        ``release()`` на зомби-камере сам может повиснуть, поэтому он
        выполняется в отдельном демоне и никто его не ждёт.
        """
        def release():
            for cap in self.caps.values():
                try:
                    cap.release()
                except Exception:                      # noqa: BLE001
                    pass

        threading.Thread(target=release, daemon=True).start()

    # ---------- внутренности ----------

    def _open(self, cam_id, role):
        cap = self._factory(cam_id)
        if cap is None or not cap.isOpened():
            raise CameraError(f"{role}: камера {cam_id} не открылась")
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, EXPECTED_SIZE[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, EXPECTED_SIZE[1])
        cap.set(cv2.CAP_PROP_FPS, EXPECTED_FPS)
        if hasattr(cv2, "CAP_PROP_BUFFERSIZE"):
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _read(self, role, verify=True):
        cap = self.caps.get(role)
        if cap is None:
            raise CameraError(f"{role}: камера не открыта")

        def read_one():
            if not cap.grab():
                raise CameraError(f"{role}: grab() не отдал кадр")
            ok, frame = cap.read()
            if not ok or frame is None:
                raise CameraError(f"{role}: read() не отдал кадр")
            stats = frame_stats(frame, role)
            if verify:
                check_stats(stats, role)
            self.last_stats[role] = stats
            return frame

        return self._call(read_one, self.timeout, role)

    def probe(self, role, attempts=None):
        """Дать камере устояться после открытия.

        Первые кадры почти всегда чёрные: автоэкспозиция ещё не вышла на
        режим. Поэтому судим не по первому кадру, а по первому валидному в
        серии из ~30 попыток — иначе исправная камера валила бы запуск.
        """
        attempts = int(attempts or self.probe_attempts)
        error = None
        for _ in range(max(1, attempts)):
            frame = self._read(role, verify=False)
            try:
                check_stats(self.last_stats[role], role)
            except CameraError as exc:
                error = exc
            else:
                return frame
            time.sleep(self.probe_delay)
        raise error or CameraError(f"{role}: камера не отдала валидный кадр")

    def _report(self):
        """Строка на камеру: оператор видит, что каждая реально видит."""
        print(f"[CAMERA] открыто {len(self.caps)} камер")
        for role in self.mapping:
            stats = self.last_stats.get(role, {})
            note = "  ВНИМАНИЕ: темно" if stats.get("mean", 99.0) < DIM_MEAN_WARN else ""
            print(f"[CAMERA]   {role:<12} mean={stats.get('mean', 0):6.1f} "
                  f"p99={stats.get('p99', 0):6.1f} std={stats.get('std', 0):5.1f}{note}")

    def _serve(self):
        """Единственный поток, который вообще трогает устройства."""
        while True:
            job = self._requests.get()
            if job is None:
                return
            function, box = job
            try:
                box.put((True, function()))
            except BaseException as exc:               # noqa: BLE001
                box.put((False, exc))

    def _call(self, function, timeout, label="камера"):
        if self.stuck:
            raise CameraError(f"I/O-поток камер завис ранее: {self.reason}")
        box = queue.Queue(maxsize=1)
        self._requests.put((function, box))
        try:
            ok, value = box.get(timeout=timeout)
        except queue.Empty:
            self.stuck = True
            self.reason = f"{label}: нет ответа за {timeout:.1f}s"
            raise CameraError(self.reason) from None
        if not ok:
            if isinstance(value, CameraError):
                raise value
            raise CameraError(str(value))
        return value


def frame_stats(frame, role):
    """Форма кадра + яркость. Считаем каждый 12-й пиксель: 1/144 работы."""
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise CameraError(f"{role}: кадр не BGR ({frame.shape})")
    height, width = frame.shape[:2]
    if (width, height) != EXPECTED_SIZE:
        raise CameraError(
            f"{role}: {width}x{height} вместо {EXPECTED_SIZE[0]}x{EXPECTED_SIZE[1]}"
        )
    luminance = frame[::12, ::12, :3].astype(np.float32).mean(axis=2)
    return {
        "mean": float(luminance.mean()),
        "p99": float(np.percentile(luminance, 99)),
        "std": float(luminance.std()),
    }


def check_stats(stats, role):
    """Два разных отказа: «ничего не видно» и «видно ровное поле»."""
    if stats["mean"] <= BLACK_MEAN_MAX and stats["p99"] <= BLACK_P99_MAX:
        raise CameraError(
            f"{role}: чёрный кадр (mean={stats['mean']:.1f}, p99={stats['p99']:.1f}) "
            "— камера отвалилась или закрыт объектив"
        )
    if stats["std"] <= UNIFORM_STD_MAX:
        raise CameraError(
            f"{role}: кадр без деталей (std={stats['std']:.2f}, "
            f"mean={stats['mean']:.1f}) — сенсор отдаёт константу"
        )
    return stats


def check_frame(frame, role):
    """Проверка одного кадра: удобно для тестов и ручных проб."""
    return check_stats(frame_stats(frame, role), role)

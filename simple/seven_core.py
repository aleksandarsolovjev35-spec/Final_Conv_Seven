"""Лента, распределитель и камеры: примитивы движения и съёмки.

При импорте модуль ничего не открывает: порт и камеры появляются только
в ``Line()``. Поэтому его можно импортировать в тестах и инструментах без
подключённой линии.

Порядок работы линии: simple/run.py.
"""

import re
import time

import serial

from camera_io import Cameras
from config import CAL, MAPPING

INPUT = ("INPUT_LEFT", "INPUT_RIGHT")                      # позиция +0
SPIDER = ("SPIDER_LEFT", "SPIDER_RIGHT", "SPIDER_IN",      # позиция +4
          "SPIDER_OUT", "TOP")


class Line:
    """Одна линия: COM-порт, лента, две оси распределителя, семь камер."""

    def __init__(self, port="COM4", mapping=MAPPING, cal=CAL):
        self.cal = cal
        self.pos = {0: 0, 1: 0}             # известные позиции заслонок
        self.targets = {                    # ось 0 — GOOD / на DIST2, ось 1 — канал
            "GOOD": (0, None),              # DIST2 при GOOD не трогаем
            "BAD": (cal["dist1_open_position"], cal["dist2_bad_position"]),
            "CLEANUP": (cal["dist1_open_position"], cal["dist2_cleanup_position"]),
        }
        self.ser = serial.Serial(port, 115200, timeout=0.5)
        time.sleep(2)                       # Arduino перезагружается при открытии
        self.cameras = Cameras(mapping)     # открывает все 7 камер
        self._tune_conveyor()

    # ---------- порт ----------

    def cmd(self, line):
        self.ser.write(f"{line}\n".encode())
        self.ser.flush()

    def ask(self, line, wait=0.4):
        """Команда и дочитанный ответ: чтение до паузы в потоке (0.03 с)."""
        self.ser.reset_input_buffer()
        self.cmd(line)
        deadline, out, last = time.time() + wait, "", 0.0
        while time.time() < deadline:
            chunk = self.ser.read_all().decode(errors="ignore")
            if chunk:
                out, last = out + chunk, time.time()
            elif out and time.time() - last > 0.03:
                break
            time.sleep(0.01)
        return out.strip()

    def abort(self):
        """Аварийный стоп: лента и обе оси, без ожидания ответов."""
        for command in ("G1", "G25 P0", "G25 P1"):
            try:
                self.cmd(command)
            except Exception as exc:        # порт мог умереть вместе с платой
                print(f"[STOP] {command}: {exc}")

    def close(self):
        self.cameras.close()
        try:
            self.ser.close()
        except Exception:                   # noqa: BLE001
            pass

    # ---------- камеры ----------

    def grab(self, *roles):
        """Проверка камеры и свежий кадр с каждой роли.

        Внутри camera_io: не чёрный и не равномерный кадр, ответ быстрее
        0.5 с, два соседних кадра различаются. Любой отказ — CameraError,
        то есть ошибка инспекции, а не «попробуем ещё».
        """
        return self.cameras.grab(*(roles or tuple(MAPPING)))

    # ---------- шаговик (лента) ----------

    def _tune_conveyor(self):
        """Один шаг = normal_steps × 2 деления — питч между +0 / +4 / +7."""
        cal = self.cal
        self.cmd(f"G5 S{cal['conveyor_speed']}")    # скорость, шаг/с
        self.cmd(f"G4 S{cal['conveyor_accel']}")    # ускорение, шаг/с²
        self.cmd(f"G7 S{cal['normal_steps']}")      # микрошагов на деление
        self.cmd("G6 S2")                           # делений за один ход
        self.cmd("G9 S20")                          # пауза между ходами, мс

    def step(self):
        """Шаг ленты + подтверждение физического выполнения по STEP в I2."""
        seq = int(re.search(r"STEP\s*=\s*(\d+)", self.ask("I2")).group(1)) + 1
        if f"ACK G3 STEP={seq}" not in self.ask(f"G3 N{seq}"):
            raise RuntimeError("контроллер не принял шаг")
        while True:
            time.sleep(0.05)
            if self.ask("I1").strip() == "0" and f"STEP={seq}" in self.ask("I2"):
                return

    # ---------- распределитель ----------

    def home(self):
        """Физический ноль обеих заслонок по концевикам + программные лимиты."""
        cal = self.cal
        limits = ((0, cal["dist1_open_position"]),
                  (1, max(cal["dist2_bad_position"], cal["dist2_cleanup_position"])))
        self.cmd(f"G21 S{cal['axis_speed']}")       # скорость всех осей, шаг/с
        self.cmd(f"G22 S{cal['axis_accel']}")       # ускорение всех осей, шаг/с²
        for axis, high in limits:
            self.cmd(f"G31 S0 P{axis}")
            self.cmd(f"G32 S{high} P{axis}")
            self.cmd(f"G28 P{axis}")
            while "MOV=1" in self.ask(f"I10 P{axis}"):
                time.sleep(0.1)
            self.pos[axis] = 0

    def route(self, category):
        """Маршрут корпуса до движения ленты; обе оси едут одновременно."""
        plan = [(axis, target) for axis, target in enumerate(self.targets[category])
                if target is not None and self.pos[axis] != target]
        for axis, target in plan:
            self.cmd(f"G27 S{target} P{axis}")      # команды обеим осям подряд
        for axis, target in plan:
            while "MOV=1" in self.ask(f"I10 P{axis}"):
                time.sleep(0.05)
            self.pos[axis] = target

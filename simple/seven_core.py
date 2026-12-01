"""Минимальное ядро семикамерной линии: камеры, шаговик, распределитель.

Только примитивы, которые дёргают железо. YOLO, правила, HMI, архив и
диагностика сюда намеренно не входят — они подключаются сверху.

Порядок работы линии: simple/run.py.
"""

import json
import re
import time
from pathlib import Path

import serial

from camera_io import Cameras

BASE = Path(__file__).resolve().parents[1]


def load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


MAPPING = load("camera_mapping.json")      # 7 ролей -> индексы USB-устройств
CAL = load("calibration.json")

# === 1. КАМЕРЫ =========================================================
# Семь устройств живут за одним I/O-потоком: зависший read() не вешает линию.
cameras = Cameras(MAPPING)                 # открывает все 7 камер сразу

INPUT = ("INPUT_LEFT", "INPUT_RIGHT")                       # позиция +0
SPIDER = ("SPIDER_LEFT", "SPIDER_RIGHT", "SPIDER_IN",       # позиция +4
          "SPIDER_OUT", "TOP")


def grab(*roles):
    """Снимок стадии: проверка камеры и свежий кадр с каждой роли.

    Проверка внутри: не чёрный и не равномерный кадр, камера отвечает
    быстрее 0.5 с, два соседних кадра различаются (изображение живое).
    Любой отказ — CameraError, то есть ошибка инспекции, а не «попробуем ещё».
    """
    return cameras.grab(*(roles or tuple(MAPPING)))


# === 2. ПОРТ ===========================================================
# Одна строка в Arduino, строки обратно. Команда движения не повторяется.
ser = serial.Serial("COM4", 115200, timeout=0.5)
time.sleep(2)                              # Arduino перезагружается при открытии


def cmd(line):
    ser.write(f"{line}\n".encode())
    ser.flush()


def ask(line, wait=0.4):
    """Отправить и дочитать ответ до паузы в потоке (0.03 с)."""
    ser.reset_input_buffer()
    cmd(line)
    deadline, out, last = time.time() + wait, "", 0.0
    while time.time() < deadline:
        chunk = ser.read_all().decode(errors="ignore")
        if chunk:
            out, last = out + chunk, time.time()
        elif out and time.time() - last > 0.03:
            break
        time.sleep(0.01)
    return out.strip()


def abort():
    """Аварийный стоп: лента и обе оси, без ожидания ответов."""
    for line in ("G1", "G25 P0", "G25 P1"):
        try:
            cmd(line)
        except Exception as exc:            # порт мог умереть вместе с платой
            print(f"[STOP] {line}: {exc}")


# === 3. ШАГОВИК (лента) ================================================
# Один шаг = normal_steps × 2 деления, питч между позициями +0 / +4 / +7.
cmd(f"G5 S{CAL['conveyor_speed']}")        # скорость, шаг/с
cmd(f"G4 S{CAL['conveyor_accel']}")        # ускорение, шаг/с²
cmd(f"G7 S{CAL['normal_steps']}")          # микрошагов на деление
cmd("G6 S2")                               # делений за один ход
cmd("G9 S20")                              # пауза между ходами, мс


def step():
    """Команда шага + ожидание физического подтверждения STEP в I2."""
    seq = int(re.search(r"STEP\s*=\s*(\d+)", ask("I2")).group(1)) + 1
    if f"ACK G3 STEP={seq}" not in ask(f"G3 N{seq}"):
        raise RuntimeError("контроллер не принял шаг")
    while True:
        time.sleep(0.05)
        if ask("I1").strip() == "0" and f"STEP={seq}" in ask("I2"):
            return


# === 4. РАСПРЕДЕЛИТЕЛЬ =================================================
# Ось 0 (DIST1): 0 — корпус в GOOD, D1_OPEN — передача на DIST2.
# Ось 1 (DIST2): выбирает канал BAD или CLEANUP для переданного корпуса.
D1_OPEN = CAL["dist1_open_position"]
D2_MAX = max(CAL["dist2_bad_position"], CAL["dist2_cleanup_position"])
TARGET = {
    "GOOD":    (0, None),                  # DIST2 не трогаем
    "BAD":     (D1_OPEN, CAL["dist2_bad_position"]),
    "CLEANUP": (D1_OPEN, CAL["dist2_cleanup_position"]),
}
pos = {0: 0, 1: 0}                         # известные позиции осей


def home():
    """Физический ноль обеих заслонок по концевикам + программные лимиты."""
    cmd(f"G21 S{CAL['axis_speed']}")       # скорость всех осей, шаг/с
    cmd(f"G22 S{CAL['axis_accel']}")       # ускорение всех осей, шаг/с²
    for axis, high in ((0, D1_OPEN), (1, D2_MAX)):
        cmd(f"G31 S0 P{axis}")
        cmd(f"G32 S{high} P{axis}")
        cmd(f"G28 P{axis}")
        while "MOV=1" in ask(f"I10 P{axis}"):
            time.sleep(0.1)
        pos[axis] = 0


def route(category):
    """Маршрут следующего корпуса до движения ленты; оси едут одновременно."""
    plan = [(axis, target) for axis, target in enumerate(TARGET[category])
            if target is not None and pos[axis] != target]
    for axis, target in plan:
        cmd(f"G27 S{target} P{axis}")      # команды обеим осям уходят подряд
    for axis, target in plan:
        while "MOV=1" in ask(f"I10 P{axis}"):
            time.sleep(0.05)
        pos[axis] = target


# === 5. ОДИН ШАГ ЛИНИИ =================================================
# Порядок целиком (маршрут → шаг → кадры → области) собран в simple/run.py.

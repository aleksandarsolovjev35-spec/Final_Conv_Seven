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
STEP_TIMEOUT = 15.0     # с: шаг ленты идёт ~1.4 с, запас ×10 на мороз и износ
AXIS_TIMEOUT = 10.0     # с: ход заслонки ~0.3 с, запас ×30
HOME_TIMEOUT = 30.0     # с: три фазы обеих осей, обычно 3–6 с


class LineError(RuntimeError):
    """Ошибка линии; kind — код для HMI: link, config, homing, axis."""

    def __init__(self, message, kind):
        super().__init__(message)
        self.kind = kind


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

    def expect(self, command, pattern):
        """Команда + сверка эха: прошивка печатает ответ на каждый G-код.

        Не сошлось — конфиг не применился: лучше не стартовать, чем ехать
        с чужими границами или скоростью.
        """
        reply = self.ask(command)
        if not re.search(pattern, reply):
            raise LineError(f"{command}: ответ {reply!r} не совпал с {pattern!r}", "config")
        return reply

    def wait_for(self, check, timeout, what):
        """Ждём, пока check() не скажет «готово»; иначе LineError(kind="timeout").

        Ожидание не бесконечное: плата может замолчать на середине хода,
        и линия не имеет права стоять, глядя в пустоту.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.05)
        raise LineError(f"{what}: не дождались за {timeout:g} с", "timeout")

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
        """Один шаг = normal_steps × 2 деления — питч между +0 / +4 / +7.

        Каждая команда сверяется по эху: потерянный G7 (в прошивке 19048
        вместо 9524) даёт проезд вдвое дальше и кадры между корпусами —
        снаружи это выглядит как «лоток пуст», без единой ошибки.
        """
        cal = self.cal
        self.expect(f"G5 S{cal['conveyor_speed']}", rf"G5: speed={cal['conveyor_speed']}")
        self.expect(f"G4 S{cal['conveyor_accel']}", rf"G4: accel={cal['conveyor_accel']}")
        self.expect(f"G7 S{cal['normal_steps']}", rf"G7: steps/div={cal['normal_steps']}")
        self.expect("G6 S2", r"G6: divisions=2")
        self.expect("G9 S20", r"G9: pause_ms=20")

    def conveyor_status(self):
        """Разбор I2: {'MOV': 0, 'WAIT': 0, 'STEP': 3, 'lastErr': 0}."""
        status = self.ask("I2")
        if "STEP=" not in status:
            raise LineError(f"I2: ответ {status!r}", "link")
        return {key: int(value) for key, value in re.findall(r"(\w+)=(-?\d+)", status)}

    def step(self):
        """Шаг ленты + подтверждение физического выполнения по STEP в I2."""
        seq = self.conveyor_status()["STEP"] + 1
        self.expect(f"G3 N{seq}", rf"ACK G3 STEP={seq}")

        def done():
            status = self.conveyor_status()
            return status["MOV"] == 0 and status["STEP"] == seq

        self.wait_for(done, STEP_TIMEOUT, f"шаг {seq}")

    # ---------- распределитель ----------

    def axis_status(self, axis):
        """Разбор I10 по одной оси: {'POS': 360, 'MOV': 0, 'HOMED': 1, ...}."""
        status = self.ask(f"I10 P{axis}")
        if "POS=" not in status:
            raise LineError(f"I10 P{axis}: ответ {status!r}", "link")
        return {key: int(value) for key, value in re.findall(r"(\w+)=(-?\d+)", status)}

    def require_homed(self, axis):
        """После хоминга ось обязана стоять в нуле, с включёнными лимитами."""
        got = self.axis_status(axis)
        expected = {"POS": 0, "MOV": 0, "HOMED": 1, "LIM": 1, "EN": 1}
        bad = {key: f"{got.get(key)}≠{value}" for key, value in expected.items()
               if got.get(key) != value}
        if bad:
            raise LineError(f"ось {axis} после хоминга: {bad}", "homing")

    def home(self):
        """Ноль обеих заслонок по концевикам; лимиты из калибровки — с проверкой эха."""
        cal = self.cal
        limits = ((0, cal["dist1_open_position"]),
                  (1, max(cal["dist2_bad_position"], cal["dist2_cleanup_position"])))
        self.expect(f"G21 S{cal['axis_speed']}", rf"G21: axis 1 speed={cal['axis_speed']}")
        self.expect(f"G22 S{cal['axis_accel']}", rf"G22: axis 1 accel={cal['axis_accel']}")
        for axis, high in limits:
            self.expect(f"G31 S0 P{axis}", rf"G31: axis {axis} limitMin=0")
            self.expect(f"G32 S{high} P{axis}", rf"G32: axis {axis} limitMax={high}")
        self.cmd("G28")                                  # обе оси, по три фазы
        self.wait_for(lambda: all(self.axis_status(axis)["MOV"] == 0 for axis, _ in limits),
                      HOME_TIMEOUT, "хоминг осей")
        for axis, _ in limits:
            self.require_homed(axis)
            self.pos[axis] = 0

    def route(self, category):
        """Маршрут корпуса до движения ленты; обе оси едут одновременно."""
        plan = [(axis, target) for axis, target in enumerate(self.targets[category])
                if target is not None and self.pos[axis] != target]
        for axis, target in plan:
            self.cmd(f"G27 S{target} P{axis}")      # команды обеим осям подряд
        for axis, target in plan:
            self.wait_for(lambda a=axis: self.axis_status(a)["MOV"] == 0,
                          AXIS_TIMEOUT, f"ось {axis} → {target}")
            pos = self.axis_status(axis)["POS"]
            if pos != target:
                raise LineError(f"ось {axis}: встала в {pos}, а просили {target}", "axis")
            self.pos[axis] = target

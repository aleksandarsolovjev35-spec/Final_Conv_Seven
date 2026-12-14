"""Standalone, hardware-free simulator for the Conveyor Seven UI.

Run from the repository root:
    python ui_simulation.py --window

It serves the same FastAPI UI as production but never opens cameras, serial
ports, or models. With --window it opens a native desktop window (pywebview)
instead of a browser tab. Use the UI buttons to start, pause, resume and stop
the simulated conveyor.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import threading
from dataclasses import dataclass

import cv2
import numpy as np

from domain.threshold_loader import ThresholdLoader
from inspection.part_archive import PartArchive
from vision.ui.server.server import CAMERA_ORDER, UIServer


# Ручной ход (JOG) разрешён в тех же состояниях, что и в production:
# IDLE / STOPPED / PAUSED. Пауза — это как раз коррекция положения ленты.
JOG_ALLOWED_STATES = ("IDLE", "STOPPED", "PAUSED")

# Пределы скорости ленты совпадают с hardware.conveyor.Conveyor и
# ползунком HMI (25..100 % от максимума).
CONVEYOR_SPEED_MIN = 5000
CONVEYOR_SPEED_MAX = 20000

# Параметры линии (скорость ленты и паузы инспекции) переживают
# перезапуск симулятора: выбранные оператором значения хранятся в
# игнорируемой git папке архива, рядом с данными симуляции.
LINE_SETTINGS_PATH = os.path.join(
    "archive", "ui_simulation", "line_settings.json",
)


def _is_saved_pause(value, maximum: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and 0.0 <= float(value) <= maximum
    )


def load_saved_line_settings(path: str) -> dict:
    """Прочитать сохранённые параметры линии.

    Отсутствие файла или битое содержимое — не ошибка: возвращается
    пустой словарь, и симуляция стартует с параметрами по умолчанию.
    """
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_line_settings(values: dict, path: str) -> None:
    """Атомарно сохранить параметры линии симулятора.

    Ошибка записи не прерывает симуляцию: значение уже применено
    в памяти, файл лишь помогает пережить перезапуск.
    """
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        temporary = f"{path}.tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(values, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    except OSError as exc:
        print(f"[SIM] Не удалось сохранить параметры линии: {exc}")


PROCESS_LABELS = {
    "IDLE": "Система готова к пуску",
    "READY": "Цикл запущен",
    "INITIAL_INSPECTION": "Контроль корпуса под INPUT без движения",
    "ROUTE_PREPARE": "Подготовка маршрута распределителя",
    "MOTION": "Горизонтальное движение ленты",
    "SETTLE": "Ожидание затухания вибрации",
    "CAPTURE": "Захват стоп-кадра камеры",
    "INPUT_MODELS": "INPUT: запуск моделей",
    "INPUT_GEOMETRY": "INPUT: построение геометрии и измерений",
    "INPUT_DECISION": "INPUT: решение правил сформировано",
    "INPUT_RESULT_RECORDED": "INPUT: решение стадии записано",
    "SPIDER_MODELS": "SPIDER/TOP: запуск моделей",
    "SPIDER_GEOMETRY": "SPIDER/TOP: построение геометрии и измерений",
    "SPIDER_DECISION": "SPIDER/TOP: окончательное решение сформировано",
    "SPIDER_RESULT_RECORDED": "SPIDER/TOP: окончательное решение записано",
    "ANALYSIS_REVIEW": "Просмотр результатов анализа",
    "PUBLISH": "Публикация результата контроля",
    "STOPPING": "Остановка",
    "STOPPED": "Линия остановлена и пуста",
    "PAUSED": "Пауза линии",
    "SELECTED_MODEL_ANALYSIS": "Анализ выбранного стоп-кадра",
    "JOG_HOLD": "JOG: удерживаемое движение ленты",
    "JOG_STEP": "JOG: перемещение ленты на 1 шаг",
    "JOG_STOPPED": "JOG: движение ленты остановлено",
    "CAMERA_DIAGNOSTIC": "Проверка семи камер",
    "VISION_RULE_DIAGNOSTIC": "Проверка моделей и правил",
}


@dataclass
class SimRule:
    """Small compatible rule-result object consumed by DebugOverlay."""
    drawings: list[dict]


@dataclass
class SimPart:
    id: int
    position: int = 0
    category: str = ""
    defects: list[str] | None = None
    inspected: bool = False


class LineSimulation:
    """Small deterministic conveyor model intended for UI development."""

    ROUTE_PREPARE_SECONDS = 0.24
    # Keep the virtual transport long enough for the deliberately slower UI
    # animation to show the complete horizontal step.
    STEP_SECONDS = 1.05
    SETTLE_SECONDS = 0.28
    # Time with a stopped belt: the vertical input/output animation must
    # finish before another horizontal step starts.
    POST_STOP_SECONDS = 0.86
    CAMERA_STAGE_SECONDS = 0.13
    REVIEW_SECONDS = 2.0
    CATEGORIES = ("GOOD", "BAD", "CLEANUP", "GOOD", "GOOD", "BAD")
    INPUT_STAGES = ("INPUT_LEFT", "INPUT_RIGHT")
    CONTROL_STAGES = ("SPIDER_LEFT", "SPIDER_RIGHT", "SPIDER_IN", "SPIDER_OUT", "TOP")

    def __init__(self, server: UIServer, settings_path: str | None = None):
        self.server = server
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.state = "IDLE"
        self.dist1_position = 0
        self.dist2_position = 0
        self.dist1_state = "GOOD"
        self.dist2_state = "IDLE"
        self._planned_route = "GOOD"
        self.last_distributor_action = "SIMULATION READY"
        # Ручной ход (JOG) двигает ЛЕНТУ, а не распределитель. Это отдельная
        # координата виртуального конвейера, ограниченная как физическая ось.
        self.conveyor_speed = 18000
        # Паузы инспекции такие же настраиваемые, как в production:
        # до съёмки (затухание вибрации) и на просмотр результата.
        self.settle_seconds = float(self.SETTLE_SECONDS)
        self.review_seconds = float(self.REVIEW_SECONDS)
        # Параметры линии переживают перезапуск симулятора: значения
        # оператора читаются из JSON-файла. В тестах путь не задаётся —
        # симуляция остаётся чисто в памяти, без записи на диск.
        self.settings_path = settings_path
        if settings_path:
            self._restore_line_settings(settings_path)
        self.conveyor_position = 0
        self.conveyor_max = 340
        self.jog_active = False
        self.jog_busy = False
        self.selected_role: str | None = None
        self.archive_compressed = False
        self.step = 0
        self.next_id = 1
        self.slot_counter = 0
        self.empty_count = 0
        self.parts: list[SimPart] = []
        self.egress: SimPart | None = None
        # The first production cycle may start with a body already under
        # INPUT; mirror the hardware's no-motion initial inspection.
        self._await_initial_inspection = False
        self.recent: list[dict] = []
        self.counts = {"total": 0, "good": 0, "bad": 0, "cleanup": 0}
        self.server.on_archive_changed = self._replace_archive
        self.thread = threading.Thread(target=self._run, name="ui-simulation", daemon=True)

    def _replace_archive(self, archive):
        """Keep simulator numbering and visible totals aligned with selection."""
        with self._lock:
            self.next_id = getattr(archive, "next_part_id", 1) if archive else 1
            counts = getattr(archive, "_batch_stats", {}) if archive else {}
            self.counts = {
                key: int(counts.get(key, 0) or 0)
                for key in ("total", "good", "bad", "cleanup")
            }
            self.recent = []
            self.step = 0

    def _open_next_archive_batch(self) -> None:
        """A new production launch must never append to a closed ZIP batch."""
        archive = self.server.archive
        if archive is None or not self.archive_compressed:
            return
        self.server.archive = PartArchive(
            root_folder=archive.root_folder,
            operator=self.server.operator_name,
        )
        self.archive_compressed = False

    def can_switch_operator(self) -> bool:
        with self._lock:
            return self.state in ("IDLE", "STOPPED") and (
                self.archive_compressed
                or self.server.archive is None
                or self.server.archive.can_reconfigure()
            )

    def on_operator_changed(self, _operator: str) -> None:
        with self._lock:
            if self.state in ("IDLE", "STOPPED") and self.archive_compressed:
                self._open_next_archive_batch()

    def start(self) -> bool:
        with self._lock:
            # «Замёрзшая» линия: поток остановлен ВЫХОДОМ (close), а
            # состояние осталось RUNNING/PAUSED/STOPPING.
            frozen = (not self.thread.is_alive()) and self._stop.is_set()
            if self.state in ("RUNNING", "PAUSED", "STOPPING") and not frozen:
                return False
            # Повторный ПУСК после ВЫХОДА оживляет поток симуляции без
            # перезапуска сервера, чтобы цикл не оставался на последней
            # опубликованной фазе.
            if frozen:
                self._stop.clear()
                self._wake.clear()
                self.thread = threading.Thread(
                    target=self._run, name="ui-simulation", daemon=True,
                )
                self.thread.start()
            self._open_next_archive_batch()
            self.jog_active = False
            # A launch begins with the same special initial inspection as
            # ProductionCycle: do not advance the virtual belt first.
            self._await_initial_inspection = not self.parts and self.egress is None
            self.state = "RUNNING"
            self._wake.set()
        self._publish("READY")
        return True

    def _rest_phase(self) -> str:
        """Фаза после входа/выхода из JOG без движения: не перетираем
        паузу, когда ручной режим открыт на паузе."""
        return "PAUSED" if self.state == "PAUSED" else "IDLE"

    def enter_jog(self) -> bool:
        with self._lock:
            if self.state not in JOG_ALLOWED_STATES:
                return False
            self.jog_active = True
        self._publish(self._rest_phase())
        return True

    def exit_jog(self) -> bool:
        with self._lock:
            self.jog_active = False
            self.jog_busy = False
        self._publish(self._rest_phase())
        return True

    def set_conveyor_speed(self, speed: int) -> bool:
        if type(speed) is not int or not CONVEYOR_SPEED_MIN <= speed <= CONVEYOR_SPEED_MAX:
            raise ValueError("Недопустимая скорость")
        with self._lock:
            if self.state not in ("IDLE", "STOPPED") or self.jog_busy:
                return False
            self.conveyor_speed = speed
        self._persist_line_settings()
        self._publish("IDLE")
        return True

    def set_inspection_timings(
        self,
        settle_time: float,
        review_time: float,
    ) -> bool:
        """Изменить паузы до и после инспекции из интерфейса."""
        settle = self._normalise_pause(
            settle_time, maximum=5.0, label="Пауза перед инспекцией",
        )
        review = self._normalise_pause(
            review_time, maximum=5.0, label="Пауза после инспекции",
        )
        with self._lock:
            if self.state not in ("IDLE", "STOPPED") or self.jog_busy:
                return False
            self.settle_seconds = settle
            self.review_seconds = review
        self._persist_line_settings()
        self._publish("IDLE")
        return True

    def _restore_line_settings(self, path: str) -> None:
        saved = load_saved_line_settings(path)
        speed = saved.get("conveyor_speed")
        if type(speed) is int and CONVEYOR_SPEED_MIN <= speed <= CONVEYOR_SPEED_MAX:
            self.conveyor_speed = speed
        settle = saved.get("settle_time")
        if _is_saved_pause(settle, 5.0):
            self.settle_seconds = round(float(settle), 2)
        review = saved.get("review_time")
        if _is_saved_pause(review, 5.0):
            self.review_seconds = round(float(review), 2)

    def _persist_line_settings(self) -> None:
        if not self.settings_path:
            return
        with self._lock:
            snapshot = {
                "conveyor_speed": self.conveyor_speed,
                "settle_time": self.settle_seconds,
                "review_time": self.review_seconds,
            }
        save_line_settings(snapshot, self.settings_path)

    @staticmethod
    def _normalise_pause(value: float, *, maximum: float, label: str) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{label}: требуется число секунд")
        try:
            seconds = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}: требуется число секунд") from exc
        if not math.isfinite(seconds):
            raise ValueError(f"{label}: требуется конечное число")
        if not 0.0 <= seconds <= maximum:
            raise ValueError(
                f"{label}: допустимый диапазон 0..{maximum:g} с"
            )
        return round(seconds, 2)

    def jog_hold_start(self, direction: str) -> bool:
        with self._lock:
            if (
                not self.jog_active
                or self.state not in JOG_ALLOWED_STATES
                or self.selected_role is not None
            ):
                return False
            self.jog_busy = True
            # JOG двигает ленту: сдвигаем координату виртуального
            # конвейера. Распределитель (DIST1/DIST2) при этом не меняется —
            # им управляют только маршрутизация и ручная диагностика.
            delta = 5 if direction == "+" else -5
            self.conveyor_position = max(
                0, min(self.conveyor_max, self.conveyor_position + delta)
            )
        self._publish("JOG_HOLD")
        return True

    def jog_hold_heartbeat(self, direction: str) -> bool:
        """Dead-man: продлеваем удержание и продолжаем непрерывный ход.

        В отличие от production-``heartbeat`` (только «поддержание жизни»),
        здесь ещё сдвигаем ленту на малый шаг: в реальной линии удержание
        кнопки двигает конвейер непрерывно. Распределитель не трогаем.
        """
        with self._lock:
            if (
                not self.jog_active
                or not self.jog_busy
                or self.state not in JOG_ALLOWED_STATES
            ):
                return False
            delta = 1 if direction == "+" else -1
            self.conveyor_position = max(
                0, min(self.conveyor_max, self.conveyor_position + delta)
            )
        # Публикуем состояние, чтобы непрерывное движение ленты было
        # видно в UI во время удержания (heartbeat приходит каждые ~100 мс).
        self._publish("JOG_HOLD")
        return True

    def jog_hold_release(self, _reason: str = "") -> bool:
        with self._lock:
            self.jog_busy = False
        self._publish("JOG_STOPPED")
        return True

    def jog_step(self, direction: str) -> bool:
        if direction not in ("+", "-"):
            return False
        with self._lock:
            if (
                not self.jog_active
                or self.jog_busy
                or self.state not in JOG_ALLOWED_STATES
                or self.selected_role is not None
            ):
                return False
            delta = 48 if direction == "+" else -48
            self.conveyor_position = max(
                0, min(self.conveyor_max, self.conveyor_position + delta)
            )
            self.last_distributor_action = (
                "JOG STEP RIGHT" if direction == "+" else "JOG STEP LEFT"
            )
            animate = self.thread.is_alive() and self.STEP_SECONDS > 0
            if animate:
                self.jog_busy = True
        if animate:
            self._publish("JOG_STEP")

            def _finish_step() -> None:
                with self._lock:
                    if not self.jog_busy:
                        return
                    self.jog_busy = False
                self._publish("JOG_STOPPED")

            timer = threading.Timer(0.28, _finish_step)
            timer.daemon = True
            timer.start()
        else:
            self._publish("JOG_STOPPED")
        return True

    def selected_analysis(self, role: str) -> bool:
        with self._lock:
            if self.state not in ("IDLE", "STOPPED") or role not in CAMERA_ORDER:
                return False
            self.selected_role = role
        self._publish("SELECTED_MODEL_ANALYSIS")
        return True

    def release_selected_analysis(self) -> bool:
        with self._lock:
            self.selected_role = None
        self._publish("IDLE")
        return True

    def camera_diagnostic(self) -> bool:
        self._publish("CAMERA_DIAGNOSTIC")
        return True

    def vision_rule_diagnostic(self) -> bool:
        self._publish("VISION_RULE_DIAGNOSTIC")
        return True

    def stop(self) -> bool:
        """Production-like stop: stop feeding, then drain bodies on line."""
        with self._lock:
            if self.state not in ("RUNNING", "PAUSED", "STOPPING"):
                return False
            self.state = "STOPPING"
            self._wake.set()
        self._publish("STOPPING")
        return True

    def pause(self) -> bool:
        with self._lock:
            if self.state != "RUNNING":
                return False
            self.state = "PAUSED"
        self._publish("PAUSED")
        return True

    def resume(self) -> bool:
        with self._lock:
            if self.state != "PAUSED":
                return False
            self.state = "RUNNING"
            self._wake.set()
        return True

    def close(self) -> bool:
        self._stop.set()
        self._wake.set()
        return True

    def _new_part(self) -> SimPart | None:
        """Feed an empty tray periodically, just like a real input can."""
        self.slot_counter += 1
        if self.slot_counter % 9 == 0:
            self.empty_count += 1
            return None
        part = SimPart(self.next_id)
        self.next_id += 1
        self.counts["total"] += 1
        return part

    def _line_parts(self) -> list[dict]:
        result = []
        for part in self.parts:
            result.append({"id": part.id, "position": part.position, "category": part.category,
                           "dropping": False})
        # The output body remains logically at +7 while it visibly reaches
        # +8. This mirrors the production status contract used by the UI.
        if self.egress:
            result.append({"id": self.egress.id, "position": 7, "category": self.egress.category,
                           "dropping": True})
        return result

    def _finalize_archive_batch(self) -> None:
        """Explicitly compress an archive; normal belt STOP never calls this."""
        if self.archive_compressed:
            return
        archive = self.server.archive
        if archive is None:
            return
        archive.compress()
        self.archive_compressed = True

    def _run_camera_stages(self) -> bool:
        """Run the visible production chain in the same order as hardware.

        Each occupied stage runs CAPTURE → MODELS → GEOMETRY → DECISION →
        RECORD before the next stage starts. INPUT finishes before
        SPIDER/TOP, matching ``ProductionCycle._inspect_occupied_stages``.
        """
        batches: list[tuple[SimPart, tuple[str, ...]]] = []
        input_part = next((part for part in self.parts if part.position == 0), None)
        control = next(
            (part for part in self.parts if part.position == 4 and not part.inspected),
            None,
        )
        if input_part is not None:
            batches.append((input_part, self.INPUT_STAGES))
        if control is not None:
            batches.append((control, self.CONTROL_STAGES))
        if not batches:
            return True

        captured_roles: list[str] = []
        for _part, roles in batches:
            for role in roles:
                captured_roles.append(role)
                self._publish("CAPTURE", [role])
                if self._stop.wait(self.CAMERA_STAGE_SECONDS):
                    return False
                with self._lock:
                    if self.state not in ("RUNNING", "STOPPING"):
                        return False

        for part, roles in batches:
            prefix = "INPUT" if roles == self.INPUT_STAGES else "SPIDER"
            self._publish(f"{prefix}_MODELS", list(roles))
            if self._stop.wait(self.CAMERA_STAGE_SECONDS):
                return False
            self._publish(f"{prefix}_GEOMETRY", list(roles))
            if self._stop.wait(self.CAMERA_STAGE_SECONDS):
                return False
            with self._lock:
                if roles == self.CONTROL_STAGES:
                    self._inspect_part(part)
            self._publish(f"{prefix}_DECISION", list(roles))
            if self._stop.wait(self.CAMERA_STAGE_SECONDS):
                return False
            self._publish(
                f"{prefix}_RESULT_RECORDED",
                list(roles),
            )
            if self._stop.wait(self.CAMERA_STAGE_SECONDS):
                return False

        self._publish("ANALYSIS_REVIEW", captured_roles)
        if self._stop.wait(self.review_seconds):
            return False
        self._publish("PUBLISH", captured_roles)
        if self._stop.wait(self.CAMERA_STAGE_SECONDS):
            return False
        return True

    def _prepare_distributor(self) -> None:
        part = next((item for item in self.parts if item.position == 7), None)
        category = (part.category if part else "GOOD") or "GOOD"
        self.last_distributor_action = f"ROUTE {category}"
        self.dist1_state = "MOVING_TO_GOOD" if category == "GOOD" else "MOVING_TO_DIST2"
        # Маршрут GOOD двигает только DIST1; DIST2 остаётся в текущем
        # состоянии (IDLE после homing / READY после предыдущего маршрута),
        # как в hardware/distributor.py — prepare_route(GOOD) её не трогает.
        if category in ("BAD", "CLEANUP"):
            self.dist2_state = "MOVING"
        self._planned_route = category

    def _settle_distributor(self) -> None:
        category = self._planned_route
        self.dist1_position = 0 if category == "GOOD" else 340
        self.dist2_position = 340 if category == "CLEANUP" else 0
        self.dist1_state = "GOOD" if category == "GOOD" else "TO_DIST2"
        # DIST2 получает READY только если реально ехала (BAD/CLEANUP);
        # при маршруте GOOD она остаётся IDLE/прежней — как в эталоне.
        if category in ("BAD", "CLEANUP"):
            self.dist2_state = "READY"

    def _virtual_overlay_data(
        self,
        roles: list[str],
        line_parts: list[dict],
        belt_offset: int = 0,
    ) -> tuple[dict, list[SimRule]]:
        """Supply valid RAW detections and RULES drawings to the real renderers."""
        category = next((item.get("category") for item in line_parts if item.get("category")), "")
        triggered = category in ("BAD", "CLEANUP")
        raw = {}
        drawings = []
        shift = (belt_offset * 2) % 732 if belt_offset else 0
        for index, role in enumerate(roles or CAMERA_ORDER):
            x = 168 + ((64 + (index % 4) * 29 + shift) % 732)
            bbox = [x, 345, x + 280, 525]
            raw[role] = [{"class": "glass" if category == "CLEANUP" else "case", "bbox": bbox}]
            drawings.append({
                "role": role,
                "type": "rule_bbox",
                "bbox": bbox,
                "triggered": triggered,
                "color_hint": "glass" if category == "CLEANUP" else None,
            })
        return raw, [SimRule(drawings=drawings)]

    def _publish(self, phase: str, inspection_roles: list[str] | None = None) -> None:
        with self._lock:
            state = self.state
            line_parts = self._line_parts()
            active_roles = list(inspection_roles or ())
            if not active_roles:
                if any(part.position == 0 for part in self.parts):
                    active_roles = list(self.INPUT_STAGES)
                elif any(part.position == 4 for part in self.parts):
                    active_roles = list(self.CONTROL_STAGES)
            inspection_static = phase in {
                "INITIAL_INSPECTION", "CAPTURE", "ANALYSIS", "PUBLISH", "ANALYSIS_REVIEW",
                "INPUT_MODELS", "INPUT_GEOMETRY", "INPUT_DECISION",
                "INPUT_RESULT_RECORDED", "SPIDER_MODELS", "SPIDER_GEOMETRY",
                "SPIDER_DECISION", "SPIDER_RESULT_RECORDED",
            }
            capture_roles = active_roles if phase in {
                "CAPTURE", "ANALYSIS_REVIEW", "INPUT_MODELS", "INPUT_GEOMETRY",
                "INPUT_DECISION", "INPUT_RESULT_RECORDED", "SPIDER_MODELS",
                "SPIDER_GEOMETRY", "SPIDER_DECISION", "SPIDER_RESULT_RECORDED",
            } else []
            status = {
                "state": state,
                "exit_requested": False,
                "step": self.step,
                "in_line": len(line_parts),
                "line_parts": line_parts,
                "total": self.counts["total"],
                "good": self.counts["good"],
                "rejected": self.counts["bad"],
                "cleanup": self.counts["cleanup"],
                "empty": self.empty_count,
                "dist1_state": self.dist1_state,
                "dist1_position": self.dist1_position,
                "dist1_max": 340,
                "dist2_state": self.dist2_state,
                "dist2_position": self.dist2_position,
                "dist2_max": 340,
                "dist2_target": "CLEANUP" if self.dist2_position else "BAD",
                "last_distributor_action": self.last_distributor_action,
                # Production start is available while JOG is open: issuing
                # start closes JOG and transfers control to the cycle.
                "controls": {
                    "start": state in ("IDLE", "STOPPED") and self.selected_role is None,
                    "stop": state in ("RUNNING", "PAUSED"),
                    "pause": state == "RUNNING",
                    "resume": state == "PAUSED",
                    "exit": True,
                    "jog_hold": (
                        self.jog_active
                        and state in JOG_ALLOWED_STATES
                        and self.selected_role is None
                    ),
                    "selected_model_analysis": (
                        state in ("IDLE", "STOPPED")
                        and self.selected_role is None
                    ),
                    "selected_model_release": self.selected_role is not None,
                    "camera_diagnostic": (
                        state in ("IDLE", "STOPPED")
                        and self.selected_role is None
                    ),
                    "vision_rule_diagnostic": (
                        state in ("IDLE", "STOPPED")
                        and self.selected_role is None
                    ),
                },
                "conveyor_speed": self.conveyor_speed,
                "conveyor_speed_percent": round(
                    self.conveyor_speed / CONVEYOR_SPEED_MAX * 100,
                ),
                "conveyor_speed_min": CONVEYOR_SPEED_MIN,
                "conveyor_speed_max": CONVEYOR_SPEED_MAX,
                "speed_allowed": state in ("IDLE", "STOPPED") and not self.jog_busy,
                "inspection_timings": {
                    "settle_time": round(self.settle_seconds, 2),
                    "review_time": round(self.review_seconds, 2),
                    "settle_max": 5.0,
                    "review_max": 5.0,
                },
                "timings_allowed": (
                    state in ("IDLE", "STOPPED") and not self.jog_busy
                ),
                "process": {
                    "phase": phase,
                    "label": PROCESS_LABELS.get(phase, phase.replace("_", " ")),
                    "step": self.step,
                    "part_id": self.egress.id if self.egress else None,
                    "capture_roles": capture_roles,
                    "inspection_roles": active_roles,
                    "conveyor": {
                        "speed": self.conveyor_speed,
                        "position": self.conveyor_position,
                        "max": self.conveyor_max,
                    },
                },
                "selected_analysis": {
                    "active": self.selected_role is not None,
                    "role": self.selected_role,
                },
                "diagnostic_allowed": state in ("IDLE", "STOPPED") and self.selected_role is None,
                "diagnostic_busy": False,
                "live": {
                    "running": True,
                    "static": self.selected_role is not None or inspection_static,
                    "streaming": self.selected_role is None and not inspection_static,
                    "static_roles": (
                        [self.selected_role]
                        if self.selected_role
                        else (active_roles if inspection_static else [])
                    ),
                    "all_roles_static": False,
                    "fps": 25,
                },
                "jog": {
                    "active": self.jog_active,
                    "busy": self.jog_busy,
                    "can_enter": state in JOG_ALLOWED_STATES,
                    "live_fps": 25,
                },
            }
            conveyor_pos = self.conveyor_position
            recent = list(self.recent)
        # Publish fresh virtual camera frames on every production state change.
        # The regular UI therefore exercises its real frame versioning, RAW/
        # RULES source switching and thumbnail refresh paths.
        vision_results, rule_results = self._virtual_overlay_data(
            active_roles, line_parts, conveyor_pos,
        )
        self.server.update(
            frames=demo_frames(self.step, phase, line_parts, belt_offset=conveyor_pos),
            vision_results=vision_results,
            rule_results=rule_results,
            line_status=status,
            recent_parts=recent,
        )

    def _inspect_part(self, part: SimPart) -> None:
        """Virtual inspection uses the same verdict vocabulary and archive flow."""
        if part.inspected:
            return
        category = self.CATEGORIES[(part.id - 1) % len(self.CATEGORIES)]
        part.category = category
        part.inspected = True
        part.defects = {
            "GOOD": [],
            "BAD": ["СИМУЛИРОВАННЫЙ ДЕФЕКТ ГЕОМЕТРИИ"],
            "CLEANUP": ["СИМУЛИРОВАННОЕ СТЕКЛО"],
        }[category]
        archive = self.server.archive
        if archive is not None:
            frames = dict(self.server.frames)
            archive.store_frames(part.id, frames, frames)

    def _finish_egress(self) -> None:
        if not self.egress:
            return
        part = self.egress
        category = part.category or "GOOD"
        self.counts[category.lower() if category != "BAD" else "bad"] += 1
        decision = "SIMULATION · " + (", ".join(part.defects or []) or "НОРМА")
        self.recent.append({"id": part.id, "category": category, "decision": decision,
                            "human_cause": ", ".join(part.defects or [])})
        archive = self.server.archive
        if archive is not None:
            archive.finalize(part.id, category, decision, part.defects or [], self.step,
                             extra={"source": "ui_simulation"})
        self.recent = self.recent[-10:]
        self.egress = None

    def _run(self) -> None:
        # Публикуем IDLE только при первом старте потока; после оживления
        # (повторный ПУСК после ВЫХОДА) состояние уже RUNNING/STOPPING и
        # не должно перетираться стартовой фазой.
        with self._lock:
            initial_state = self.state
        if initial_state == "IDLE":
            self._publish("IDLE")
        while not self._stop.is_set():
            with self._lock:
                current = self.state
            if current not in ("RUNNING", "STOPPING"):
                self._wake.wait(0.2)
                self._wake.clear()
                continue
            if current == "STOPPING" and not self.parts and self.egress is None:
                with self._lock:
                    self.state = "STOPPED"
                self._publish("STOPPED")
                continue

            if self._await_initial_inspection:
                # The first body is already under INPUT. Seed that tray and
                # inspect it without ROUTE_PREPARE or horizontal movement.
                with self._lock:
                    self._await_initial_inspection = False
                    arriving = self._new_part() if self.state == "RUNNING" else None
                    if arriving is not None:
                        self.parts.insert(0, arriving)
                self._publish("INITIAL_INSPECTION", list(self.INPUT_STAGES))
                if self._stop.wait(self.POST_STOP_SECONDS):
                    break
                if not self._run_camera_stages():
                    continue
                continue

            # Set the distributor first, then perform one synchronous step.
            # This mirrors the physical route preparation before the belt moves.
            with self._lock:
                self._prepare_distributor()
            self._publish("ROUTE_PREPARE")
            if self._stop.wait(self.ROUTE_PREPARE_SECONDS):
                break
            with self._lock:
                self._settle_distributor()
            # Horizontal step: every currently visible part advances together.
            self._publish("MOTION")
            if self._stop.wait(self.STEP_SECONDS):
                break
            with self._lock:
                if self.state not in ("RUNNING", "STOPPING"):
                    continue
                self.egress = next((p for p in self.parts if p.position == 7), None)
                self.parts = [p for p in self.parts if p is not self.egress]
                for part in self.parts:
                    part.position += 1
                self.step += 1
            self._publish("SETTLE")
            if self._stop.wait(self.settle_seconds):
                break
            with self._lock:
                if self.state not in ("RUNNING", "STOPPING"):
                    continue
                self._finish_egress()          # falling from +8 starts now
                # A requested stop drains the existing queue without adding
                # another body at +0.
                arriving = self._new_part() if self.state == "RUNNING" else None
                if arriving is not None:
                    self.parts.insert(0, arriving)
            self._publish("SETTLE")
            # New body falls into +0 and the output body falls from +8 while
            # the conveyor is stopped. Only after that can capture own cameras.
            if self._stop.wait(self.POST_STOP_SECONDS):
                break
            if not self._run_camera_stages():
                continue


def configure_simulated_thresholds(server: UIServer) -> None:
    """Expose the real threshold editor without changing its source file.

    The simulator deliberately keeps edits in memory: a user can verify
    every control and its lock state without accidentally modifying production
    calibration values in ``thresholds.json``.
    """
    loader = ThresholdLoader("thresholds.json")
    server.thresholds = dict(loader.thresholds)
    server.threshold_labels = dict(loader.labels)
    server.thresholds_revision = 1

    def apply(role: str, values: dict, _labels: dict) -> dict:
        prefix = f"{role}."
        updated = dict(server.thresholds or {})
        for key, value in values.items():
            full_key = key if str(key).startswith(prefix) else prefix + str(key)
            if full_key not in updated:
                raise ValueError(f"Неизвестный порог: {key}")
            updated[full_key] = value
        # ``UIServer.apply_thresholds`` stores labels and increments revision.
        return updated

    server.on_thresholds_apply = apply


# Виртуальные кадры — в production-разрешении 1280×720 (16:9). Совпадение
# пропорции с реальными камерами убирает letterboxing (чёрные полосы по
# бокам) в главном окне HMI.
FRAME_WIDTH = 1280
FRAME_HEIGHT = 720


def demo_frames(
    step: int = 0,
    phase: str = "IDLE",
    line_parts: list[dict] | None = None,
    belt_offset: int = 0,
) -> dict:
    """Generate changing camera feeds rather than static placeholder images."""
    frames = {}
    line_parts = line_parts or []
    moving_x = 168 + (((step % 7) * 122 + belt_offset * 2) % 732)
    for index, role in enumerate(CAMERA_ORDER):
        frame = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
        frame[:] = (20 + index * 3, 27 + index * 2, 33 + index * 2)
        cv2.putText(
            frame, "UI SIMULATION · VIRTUAL CAMERA", (67, 81),
            cv2.FONT_HERSHEY_SIMPLEX, 1.0, (105, 205, 170), 3,
        )
        cv2.putText(
            frame, role, (67, 135), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
            (205, 214, 224), 3,
        )
        cv2.putText(
            frame, f"STEP {step:04d} · {phase}", (67, 183),
            cv2.FONT_HERSHEY_SIMPLEX, 0.75, (142, 165, 185), 2,
        )
        cv2.rectangle(frame, (67, 232), (1213, 630), (72, 94, 110), 3)
        # A moving virtual case lets the preview strip and main viewport show
        # actual image updates during every conveyor step.
        category = next((p.get("category") for p in line_parts if p.get("category")), "")
        color = {
            "GOOD": (80, 205, 105),
            "BAD": (85, 85, 225),
            "CLEANUP": (70, 190, 230),
        }.get(category, (110, 125, 135))
        x = moving_x + (index % 3) * 19
        cv2.rectangle(frame, (x, 368), (x + 264, 510), color, -1)
        cv2.rectangle(frame, (x, 368), (x + 264, 510), (220, 230, 235), 3)
        cv2.putText(
            frame, "VIRTUAL PART", (x + 29, 447), cv2.FONT_HERSHEY_SIMPLEX,
            0.7, (15, 20, 24), 2,
        )
        frames[role] = frame
    return frames


def main() -> None:
    parser = argparse.ArgumentParser(description="Hardware-free Conveyor Seven UI simulator")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (use 0.0.0.0 for LAN/Arena preview)")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument(
        "--window",
        action="store_true",
        help="Open a native desktop window (pywebview) instead of a browser tab",
    )
    args = parser.parse_args()

    server = UIServer()
    # The real archive implementation writes only into ignored sandbox data.
    # Its settings dialog and validation therefore behave exactly as in the app.
    server.archive = PartArchive(root_folder="archive/ui_simulation")
    server.configure_operator_store(server.archive.root_folder)
    simulation = LineSimulation(server, settings_path=LINE_SETTINGS_PATH)
    server.can_switch_operator = simulation.can_switch_operator
    server.on_operator_changed = simulation.on_operator_changed
    server.on_start = simulation.start
    server.on_stop = simulation.stop
    server.on_pause = simulation.pause
    server.on_resume = simulation.resume
    server.on_exit = simulation.close
    server.on_conveyor_speed = simulation.set_conveyor_speed
    server.on_inspection_timings = simulation.set_inspection_timings
    server.on_jog_enter = simulation.enter_jog
    server.on_jog_exit = simulation.exit_jog
    server.on_jog_hold_start = simulation.jog_hold_start
    server.on_jog_hold_heartbeat = simulation.jog_hold_heartbeat
    server.on_jog_hold_release = simulation.jog_hold_release
    server.on_jog_step = simulation.jog_step
    server.on_camera_diagnostic = simulation.camera_diagnostic
    server.on_vision_rule_diagnostic = simulation.vision_rule_diagnostic
    server.on_selected_model_analysis = simulation.selected_analysis
    server.on_selected_model_release = simulation.release_selected_analysis
    configure_simulated_thresholds(server)
    server.update(frames=demo_frames())
    # Имитируем camera_mapping.json: роль -> физический Camera ID. Маппинг
    # отдаётся в /api/cameras как в production (в названиях камер в UI
    # Camera ID не показывается).
    server.set_camera_roles({
        role: index for index, role in enumerate(CAMERA_ORDER)
    })
    server.set_active_camera_role(CAMERA_ORDER[0])
    for key, _ in server.BOOT_STEPS:
        server.boot_step_done(key, "Симулятор UI готов")
    server.boot_complete()
    simulation.thread.start()
    server.start_server(host=args.host, port=args.port)

    browse_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    url = f"http://{browse_host}:{args.port}/"
    print(f"[SIMULATION] UI: {url}")

    if args.window:
        try:
            import webview
        except ImportError as exc:
            simulation.close()
            server.stop_server()
            raise SystemExit(
                "Не найден pywebview. Установите зависимости "
                "(pip install -r requirements.txt) или запустите без --window."
            ) from exc

        window = webview.create_window(
            title="Final Conv Seven — Симулятор",
            url=url,
            fullscreen=False,
            width=1600,
            height=900,
            background_color="#0b0f13",
        )

        def on_window_closed():
            simulation.close()

        window.events.closed += on_window_closed
        print("[SIMULATION] Открыто отдельное окно. Закройте окно для выхода.")
        try:
            webview.start()
        finally:
            simulation.close()
            server.stop_server()
        return

    print(f"[SIMULATION] Откройте в браузере: {url} (ПУСК — начать, Ctrl+C — выход)")

    stopping = threading.Event()

    def stop_signal(*_args):
        stopping.set()
        simulation.close()

    signal.signal(signal.SIGINT, stop_signal)
    signal.signal(signal.SIGTERM, stop_signal)
    try:
        while not stopping.wait(0.5):
            pass
    finally:
        simulation.close()
        server.stop_server()


if __name__ == "__main__":
    main()

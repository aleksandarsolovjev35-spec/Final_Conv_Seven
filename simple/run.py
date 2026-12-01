"""Минимальная линия целиком: шаг ленты → кадры → веса → области → маршрут.

    python simple/run.py

Собирает четыре модуля: config (пути и пороги), seven_core (железо),
vision_core (кадр → области), rules_core (области → GOOD/BAD/CLEANUP).

Любая ошибка: стоп железа, причина оператору, состояние FAULT. Автоматического
продолжения нет — камера, порт и распределитель должны быть в известном
состоянии, иначе решение будет приниматься по неполным кадрам.
"""

import time

import rules_core as rules
import seven_core as hw
import vision_core as nn


def step_once(line, category):
    """Один шаг линии. Возвращает решение или прежний маршрут при пустом лотке."""
    line.route(category)               # 1) маршрут готов до движения ленты
    line.step()                        # 2) лента ровно на один питч
    time.sleep(line.cal["settle_time"])            # 3) гасим вибрацию
    # 4) проверка камеры (чёрное / отвечает / свежее) + кадры +0 → области
    inputs = nn.stage(line.grab(*hw.INPUT))
    spider = nn.stage(line.grab(*hw.SPIDER))       # 5) то же для +4
    decided = rules.decide(inputs, spider)         # 6) области → решение
    if decided is None:                            # пустой лоток: корпуса нет
        print("[LINE] лоток пуст, маршрут не меняем")
        return category
    return decided                     # 7) станет маршрутом на следующем шаге


def run(line=None):
    try:
        line = line or hw.Line()       # порт, лента, заслонки, 7 камер
        line.home()                    # ноль заслонок, лимиты из калибровки
        nn.warmup()                    # прогреваем веса до первого корпуса
        category = "GOOD"              # маршрут по умолчанию до первого решения
        while True:
            category = step_once(line, category)
    except KeyboardInterrupt:          # оператор нажал Ctrl+C — не авария железа
        if line is not None:
            line.abort()               # лента и заслонки — в стоп
        print("[STOP] остановлено оператором")
        return "STOPPED"
    except Exception as exc:           # noqa: BLE001 — любая ошибка = стоп
        if line is not None:           # порт мог не открыться вовсе
            line.abort()               # сначала железо, потом сообщение
        print(f"[FAULT] {exc}")
        return "FAULT"


if __name__ == "__main__":
    run()

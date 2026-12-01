"""Минимальная линия целиком: шаг ленты → кадры → веса → области → маршрут.

    python simple/run.py

Железо берётся из seven_core (порт, лента, заслонки, камеры),
нейросети — из vision_core (кадр → области),
решение — из rules_core (области → GOOD/BAD/CLEANUP).

Любая ошибка: стоп железа, причина оператору, состояние FAULT. Автоматического
продолжения нет — камера, порт и распределитель должны быть в известном
состоянии, иначе решение будет приниматься по неполным кадрам.
"""

import time

import rules_core as rules
import seven_core as hw
import vision_core as nn


def step_once(category):
    """Один шаг линии. Возвращает решение по корпусу или прежнее при пустом лотке."""
    hw.route(category)                 # 1) маршрут готов до движения ленты
    hw.step()                          # 2) лента ровно на один питч
    time.sleep(hw.CAL["settle_time"])              # 3) гасим вибрацию
    # 4) проверка камеры (чёрное / отвечает / свежее) + кадры +0 → области
    inputs = nn.stage(hw.grab(*hw.INPUT))
    spider = nn.stage(hw.grab(*hw.SPIDER))         # 5) то же для +4
    decided = rules.decide(inputs, spider)         # 6) области → решение
    if decided is None:                            # пустой лоток: корпуса нет
        print("[LINE] лоток пуст, маршрут не меняем")
        return category
    return decided                     # 7) станет маршрутом на следующем шаге


def run():
    hw.home()
    nn.warmup()                        # прогреваем веса до первого корпуса
    category = "GOOD"                  # маршрут по умолчанию до первого решения
    while True:
        try:
            category = step_once(category)
        except Exception as exc:       # noqa: BLE001 — любая ошибка = стоп
            hw.abort()                 # сначала железо, потом сообщение
            print(f"[FAULT] {exc}")
            return "FAULT"


if __name__ == "__main__":
    run()

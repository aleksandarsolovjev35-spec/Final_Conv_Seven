"""Минимальная линия целиком: шаг ленты → кадры → веса → области → маршрут.

    python simple/run.py

Железо берётся из seven_core (порт, лента, заслонки, камеры),
нейросети — из vision_core (кадр → области).
"""

import time

import seven_core as hw
import vision_core as nn


def decide(input_regions, spider_regions):
    """Заглушка решения по областям: тут будут правила domain/defect_rules."""
    print(f"[REGIONS] +0: {sum(map(len, input_regions.values()))} "
          f"обл., +4: {sum(map(len, spider_regions.values()))} обл.")
    return "GOOD"


def run():
    hw.home()
    nn.warmup()                        # прогреваем веса до первого корпуса
    category = "GOOD"                  # маршрут по умолчанию до первого решения
    while True:
        hw.route(category)             # 1) маршрут готов до движения ленты
        hw.step()                      # 2) лента ровно на один питч
        time.sleep(hw.CAL["settle_time"])          # 3) гасим вибрацию
        inputs = nn.stage(hw.grab(*hw.INPUT))      # 4) 2 кадра +0 → области
        spider = nn.stage(hw.grab(*hw.SPIDER))     # 5) 5 кадров +4 → области
        category = decide(inputs, spider)          # 6) области → решение на шаг


if __name__ == "__main__":
    run()

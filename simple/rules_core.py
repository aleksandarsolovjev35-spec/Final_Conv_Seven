"""Минимальные правила: области → дефекты → GOOD / BAD / CLEANUP.

Правила здесь сведены к счёту: у каждой модели своё ожидаемое число
объектов на кадр, и расхождение — дефект. Реальная геометрия (расстояния,
вписанные прямоугольники, наложения масок) осталась в
``domain/defect_rules`` — её можно добавлять по одному правилу сюда.

Пороги берутся из thresholds.json, чтобы не держать числа в коде.
"""

import json
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
TH = json.loads((BASE / "thresholds.json").read_text(encoding="utf-8"))

# Какие классы обязаны быть на кадре в определённом количестве.
# (дефект, роль, класс, ключ порога в thresholds.json)
CHECKS = (
    ("window_geometry", "INPUT_LEFT", "flatness", "input_window_geometry_expected_count"),
    ("window_geometry", "INPUT_RIGHT", "flatness", "input_window_geometry_expected_count"),
    ("contacts_long", "SPIDER_LEFT", "contacts-long", "spider_contacts_long_expected_count"),
    ("contacts_long", "SPIDER_RIGHT", "contacts-long", "spider_contacts_long_expected_count"),
    ("contacts_short", "SPIDER_IN", "flatness_short", "spider_contacts_short_expected_count"),
    ("contacts_short", "SPIDER_OUT", "flatness_short", "spider_contacts_short_expected_count"),
    ("top_contacts", "TOP", "contacts", "top_contacts_expected_count"),
)

# Классы, которых не должно быть вообще: нашлись — дефект.
FORBIDDEN = (
    ("long_omission", "SPIDER_LEFT", "omission-long"),
    ("long_omission", "SPIDER_RIGHT", "omission-long"),
    ("short_omission", "SPIDER_IN", "omission-short"),
    ("short_omission", "SPIDER_OUT", "omission-short"),
    ("black_spots", "SPIDER_IN", "black-spot"),
    ("black_spots", "SPIDER_OUT", "black-spot"),
    ("glass", "TOP", "glass"),
)

REQUIRED = (("top_platform", "TOP", "platform"),)   # платформа обязана найтись

CLEANUP_DEFECTS = {"glass"}     # стекло — не брак: корпус на очистку


def count(regions, role, cls):
    """Сколько объектов класса cls нашлось на кадре этой роли."""
    return sum(1 for det in regions.get(role, []) if det["class"] == cls)


def expected(role, key, default=0):
    """Порог: сначала секция роли, затем общий ключ, затем default."""
    return int(TH.get(role, {}).get(key, TH.get(key, default)))


def present(regions):
    """Корпус есть, если flatness нашлась на обоих входах больше допуска.

    Пара ложных срабатываний на пустом лотке — норма, поэтому строго больше.
    """
    limit = expected("INPUT_LEFT", "input_part_presence_false_positive_max_count", 2)
    return all(count(regions, role, "flatness") > limit
               for role in ("INPUT_LEFT", "INPUT_RIGHT"))


def defects(regions):
    """Все найденные дефекты: [(имя, пояснение)]."""
    found = []
    for name, role, cls, key in CHECKS:
        have, need = count(regions, role, cls), expected(role, key)
        if have != need:
            found.append((name, f"{role}: {cls} {have}/{need}"))
    for name, role, cls in FORBIDDEN:
        have = count(regions, role, cls)
        if have:
            found.append((name, f"{role}: {cls} x{have}"))
    for name, role, cls in REQUIRED:
        if not count(regions, role, cls):
            found.append((name, f"{role}: {cls} отсутствует"))
    return found


def category(found):
    """Нет дефектов — GOOD; только стекло — CLEANUP; иначе — BAD."""
    if not found:
        return "GOOD"
    return "CLEANUP" if {name for name, _ in found} <= CLEANUP_DEFECTS else "BAD"


def decide(input_regions, spider_regions):
    """Решение по областям двух стадий. None — пустой лоток, корпуса нет."""
    regions = {**input_regions, **spider_regions}      # +0 и +4 вместе
    if not present(regions):
        return None
    found = defects(regions)
    for name, why in found:
        print(f"[DEFECT] {name}: {why}")
    return category(found)

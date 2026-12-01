"""Пути и конфиги: единственное место, где читаются json-файлы проекта."""

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))          # чтобы импортировался пакет vision


def load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


MAPPING = load("camera_mapping.json")      # 7 ролей -> индексы USB-устройств
CAL = load("calibration.json")             # скорости, позиции заслонок, паузы
TH = load("thresholds.json")               # пороги правил по ролям

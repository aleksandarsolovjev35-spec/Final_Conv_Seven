"""Минимальное зрение: кадр → веса → области (полигоны + рамки).

Формат детекции совпадает с ``vision/vision_cluster.py``:
``{"class", "confidence", "bbox", "mask", "model_path"}``, где ``mask`` —
контур в пикселях кадра. Поэтому правила ``domain/defect_rules`` получают
эти области без переделок.

Проверка на одном файле:
    python simple/vision_core.py frame.jpg   -> печать областей + regions.jpg
"""

import sys
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

# Скрипт запускают из simple/, поэтому корень проекта кладём в sys.path сами.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision.model_config import MODEL_GROUPS, ROLE_TO_GROUP  # noqa: E402

IMGSZ = 1280                  # inference в разрешении кадра, маски не режем
DEVICE = "cpu"                # линия считает на CPU; "0" — если есть CUDA

# Мелкие и слипшиеся маски: агрессивный NMS, иначе объекты схлопываются в один.
AGGRESSIVE_IOU_ROLES = {"TOP", "SPIDER_LEFT", "SPIDER_RIGHT"}
DEFAULT_IOU = 0.45
AGGRESSIVE_IOU = 0.10

LOADED = {}                   # путь -> YOLO, каждая модель грузится один раз


def weights(path):
    """Веса + архитектура + имена классов лежат внутри одного .pt."""
    if path not in LOADED:
        LOADED[path] = YOLO(path)
    return LOADED[path]


def regions(frame, role, device=DEVICE):
    """Все области одной камеры: по одному predict на каждую модель группы."""
    iou = AGGRESSIVE_IOU if role in AGGRESSIVE_IOU_ROLES else DEFAULT_IOU
    found = []
    for entry in MODEL_GROUPS[ROLE_TO_GROUP[role]]:
        # frame — обычный numpy BGR прямо после cv2.read(), без ресайза.
        result = weights(entry["path"]).predict(
            frame,
            device=device,
            conf=entry["conf"],        # порог уверенности этой модели
            iou=iou,                   # порог NMS
            imgsz=IMGSZ,
            retina_masks=True,         # маски в пикселях кадра, без масштабирования
            verbose=False,
        )[0]
        if result.boxes is None:
            continue
        # tensors -> numpy один раз на всю модель, одним перегоном с устройства
        boxes = result.boxes.xyxy.cpu().numpy()
        confs = result.boxes.conf.cpu().numpy()
        classes = result.boxes.cls.cpu().numpy().astype(int)
        polygons = result.masks.xy if result.masks is not None else []
        for index, box in enumerate(boxes):
            found.append({
                "class": result.names[classes[index]],
                "confidence": float(confs[index]),
                "bbox": [float(v) for v in box],          # x1, y1, x2, y2
                "mask": ([[float(x), float(y)] for x, y in polygons[index]]
                         if index < len(polygons) else None),
                "model_path": entry["path"],
            })
    return found


def stage(frames):
    """Области по всем кадрам стадии: {роль: [детекции]}."""
    return {role: regions(frame, role) for role, frame in frames.items()}


def warmup(device=DEVICE):
    """Первый predict всегда в разы медленнее — прогреваем до пуска линии."""
    dummy = np.zeros((720, 1280, 3), dtype=np.uint8)
    paths = {entry["path"] for group in MODEL_GROUPS.values() for entry in group}
    for path in paths:
        weights(path).predict(dummy, device=device, imgsz=IMGSZ, verbose=False)


def draw(frame, detections):
    """Разметка для проверки глазами: маска заливкой, иначе рамка."""
    img = frame.copy()
    for det in detections:
        points = np.array(det["mask"], dtype=np.int32) if det["mask"] else None
        if points is not None and len(points) >= 3:
            fill = img.copy()
            cv2.fillPoly(fill, [points], (0, 255, 0))
            cv2.addWeighted(fill, 0.25, img, 0.75, 0, img)
            cv2.polylines(img, [points], True, (0, 255, 0), 1, cv2.LINE_AA)
        else:
            x1, y1, x2, y2 = (int(v) for v in det["bbox"])
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 0), 1)
        cv2.putText(img, f'{det["class"]} {det["confidence"]:.2f}',
                    (int(det["bbox"][0]), int(det["bbox"][1]) - 5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1, cv2.LINE_AA)
    return img


if __name__ == "__main__":
    image = cv2.imread(sys.argv[1] if len(sys.argv) > 1 else "frame.jpg")
    if image is None:
        raise SystemExit("нет входного кадра")
    detections = regions(image, "TOP")
    for det in detections:
        print(f'{det["class"]:<24} {det["confidence"]:.3f}  bbox={det["bbox"]}')
    cv2.imwrite("regions.jpg", draw(image, detections))
    print(f"всего областей: {len(detections)} -> regions.jpg")

import cv2
import numpy as np

from vision.overlay.renderers.primitives import (
    COLOR_FAIL,
    COLOR_PASS,
    LINE_THIN,
)


class TopRingSnakeRenderer:
    @staticmethod
    def draw_side(img, drawing):
        raw_quad = drawing.get("src_quad") or []
        if len(raw_quad) < 3:
            return
        pts = np.asarray(raw_quad, dtype=np.int32).reshape(-1, 1, 2)
        triggered = bool(drawing.get("triggered", False))
        color = COLOR_FAIL if triggered else COLOR_PASS
        cv2.polylines(img, [pts], True, color, LINE_THIN, lineType=cv2.LINE_AA)

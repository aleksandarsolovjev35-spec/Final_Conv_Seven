from __future__ import annotations

import cv2
import numpy as np

from domain.defect_rules.result import RuleResult


def _mask_points(detection) -> np.ndarray | None:
    mask = detection.get("mask")
    if mask is None or len(mask) < 3:
        return None
    points = np.asarray(mask, dtype=np.float32)
    if (
        points.ndim != 2
        or points.shape[1] != 2
        or len(points) < 3
        or not np.isfinite(points).all()
    ):
        return None
    if abs(float(cv2.contourArea(points))) <= 0.0:
        return None
    return points


def _mask_area(detection) -> float:
    points = _mask_points(detection)
    return 0.0 if points is None else abs(float(cv2.contourArea(points)))


def _largest_valid_mask(detections):
    valid = [d for d in detections if _mask_points(d) is not None]
    if not valid:
        return None
    return max(valid, key=_mask_area)


def _infer_shape(*detection_lists) -> tuple[int, int]:
    max_x = 1
    max_y = 1
    for detections in detection_lists:
        for detection in detections:
            points = _mask_points(detection)
            if points is not None:
                max_x = max(max_x, int(np.ceil(points[:, 0].max())) + 2)
                max_y = max(max_y, int(np.ceil(points[:, 1].max())) + 2)
            bbox = detection.get("bbox")
            if bbox and len(bbox) == 4:
                max_x = max(max_x, int(np.ceil(float(bbox[2]))) + 2)
                max_y = max(max_y, int(np.ceil(float(bbox[3]))) + 2)
    return max_y, max_x


def _rasterize_mask(detection, shape: tuple[int, int]) -> np.ndarray | None:
    points = _mask_points(detection)
    if points is None:
        return None
    canvas = np.zeros(shape, dtype=np.uint8)
    cv2.fillPoly(canvas, [points.astype(np.int32)], 255)
    return canvas


def _overlap_mask(raster_a, raster_b):
    if raster_a is None or raster_b is None:
        return None
    return cv2.bitwise_and(raster_a, raster_b)


def _filter(detections, class_name: str, min_confidence: float) -> list:
    return [
        detection
        for detection in detections
        if detection.get("class") == class_name
        and float(detection.get("confidence", 0.0)) >= min_confidence
    ]


def _order_quad(pts: np.ndarray) -> np.ndarray:
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(-1)
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(diff)]
    bl = pts[np.argmax(diff)]
    return np.array([tl, tr, br, bl], dtype=np.float32)


def _extract_rim_strips(
    img_bgr: np.ndarray,
    outer_quad: np.ndarray,
    rim_depth_px: int,
    margin_outer: int,
    margin_inner: int,
    corner_trim_ratio: float,
) -> dict[str, dict]:
    tl, tr, br, bl = outer_quad
    cx, cy = outer_quad.mean(axis=0)
    sides_def = {
        "T": (tl, tr),
        "B": (bl, br),
        "L": (tl, bl),
        "R": (tr, br),
    }

    strips: dict[str, dict] = {}
    for name, (p0, p1) in sides_def.items():
        edge = p1 - p0
        edge_len = float(np.linalg.norm(edge))
        if edge_len <= 1.0:
            continue
        e_dir = edge / edge_len
        inward = np.array([-e_dir[1], e_dir[0]], dtype=np.float32)
        if np.dot(inward, np.array([cx, cy]) - (p0 + p1) * 0.5) < 0:
            inward = -inward

        corner_trim = corner_trim_ratio * edge_len
        a0 = p0 + e_dir * corner_trim
        a1 = p1 - e_dir * corner_trim

        depth = max(8, rim_depth_px - margin_outer - margin_inner)
        w_out = max(16, int(round(edge_len - 2 * corner_trim)))

        src = np.array(
            [
                a0 + inward * margin_outer,
                a1 + inward * margin_outer,
                a1 + inward * (rim_depth_px - margin_inner),
                a0 + inward * (rim_depth_px - margin_inner),
            ],
            dtype=np.float32,
        )
        dst = np.array(
            [
                [0, 0],
                [w_out - 1, 0],
                [w_out - 1, depth - 1],
                [0, depth - 1],
            ],
            dtype=np.float32,
        )
        matrix = cv2.getPerspectiveTransform(src, dst)
        patch = cv2.warpPerspective(
            img_bgr, matrix, (w_out, depth), flags=cv2.INTER_LINEAR,
        )
        strips[name] = {
            "bgr": patch,
            "src_quad": src,
            "length": w_out,
            "depth": depth,
        }
    return strips


def _analyze_strip(patch_bgr: np.ndarray) -> dict:
    lab = cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    lightness = lab[:, :, 0]
    h = lightness.shape[0]

    # Подавляем мелкую зернистость металла вдоль стороны (x),
    # сохраняя поперечный рельеф «змейки» (y).
    l_smooth = cv2.GaussianBlur(lightness, (0, 0), sigmaX=3.5, sigmaY=0.8)
    dy = cv2.Sobel(l_smooth, cv2.CV_32F, 0, 1, ksize=3)
    abs_dy = np.abs(dy)

    l_y_blur = cv2.GaussianBlur(l_smooth, (0, 0), sigmaX=1.0, sigmaY=3.0)
    groove = np.clip(l_y_blur - l_smooth, 0.0, None)

    inner = slice(2, max(3, h - 2))
    abs_dy_in = abs_dy[inner, :]
    groove_in = groove[inner, :]

    return {
        "mean_dy": float(abs_dy_in.mean()),
        "p95_dy": float(np.percentile(abs_dy_in, 95)),
        "p95_groove": float(np.percentile(groove_in, 95)),
    }


class TopRingSnakeRule:
    """Классический CV-детектор дефекта «змейка» по ободку корпуса (case - case_central)."""

    name = "ring_snake"
    ROLES = ("TOP",)

    def __init__(self, thresholds: dict):
        self.thresholds = thresholds
        self._enabled = self.name not in thresholds.get("disabled_rules", [])

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _get(self, key: str, default=None, role: str | None = None):
        if role:
            role_key = f"{role}.{key}"
            if role_key in self.thresholds:
                return self.thresholds[role_key]
        return self.thresholds.get(key, default)

    def _make_skip(self, reason: str) -> RuleResult:
        return RuleResult(self.name, False, details={"skipped": reason})

    def check(self, vision_results: dict, frames: dict | None = None, **kwargs) -> RuleResult:
        if not self.enabled:
            return self._make_skip("rule disabled")

        drawings: list[dict] = []
        per_role: dict[str, dict] = {}
        triggered = False

        for role in self.ROLES:
            if role not in vision_results:
                continue
            frame = (frames or {}).get(role)
            if frame is None:
                per_role[role] = {"triggered": False, "skipped": "missing_frame"}
                continue

            result = self._check_role(role, vision_results[role], frame, drawings)
            per_role[role] = result
            triggered = triggered or bool(result["triggered"])

        return RuleResult(
            self.name,
            triggered,
            details={"per_role": per_role},
            drawings=drawings,
        )

    def _check_role(self, role: str, detections: list, frame: np.ndarray, drawings: list[dict]) -> dict:
        case_conf = float(self._get("top_ring_snake_case_min_confidence", 0.3, role=role))
        central_conf = float(self._get("top_ring_snake_case_central_min_confidence", 0.3, role=role))

        cases = _filter(detections, "case", case_conf)
        centrals = _filter(detections, "case_central", central_conf)
        case = _largest_valid_mask(cases)
        central = _largest_valid_mask(centrals)
        if case is None or central is None:
            return {
                "triggered": False,
                "skipped": True,
                "reason": "missing_case_or_central",
            }

        shape = _infer_shape([case], [central])
        case_raster = _rasterize_mask(case, shape)
        central_raster = _rasterize_mask(central, shape)
        overlap = _overlap_mask(case_raster, central_raster)
        if overlap is None or int(np.count_nonzero(overlap)) <= 0:
            return {
                "triggered": False,
                "skipped": True,
                "reason": "case_central_not_inside_case",
            }

        ring_raster = case_raster.copy()
        ring_raster[central_raster > 0] = 0
        if int(np.count_nonzero(ring_raster)) <= 0:
            return {
                "triggered": False,
                "skipped": True,
                "reason": "empty_case_ring",
            }

        case_pts = _mask_points(case)
        if case_pts is None:
            return {
                "triggered": False,
                "skipped": True,
                "reason": "invalid_case_mask",
            }

        rect = cv2.minAreaRect(case_pts.astype(np.float32))
        outer_quad = _order_quad(cv2.boxPoints(rect).astype(np.float32))

        rim_depth_px = int(self._get("top_ring_snake_rim_depth_px", 34, role=role))
        margin_outer = int(self._get("top_ring_snake_margin_outer_px", 6, role=role))
        margin_inner = int(self._get("top_ring_snake_margin_inner_px", 5, role=role))
        corner_trim_ratio = float(self._get("top_ring_snake_corner_trim_ratio", 0.08, role=role))
        max_dy95_thr = float(self._get("top_ring_snake_p95_dy_threshold", 68.0, role=role))
        max_groove95_thr = float(self._get("top_ring_snake_p95_groove_threshold", 5.8, role=role))

        strips = _extract_rim_strips(
            frame,
            outer_quad,
            rim_depth_px=rim_depth_px,
            margin_outer=margin_outer,
            margin_inner=margin_inner,
            corner_trim_ratio=corner_trim_ratio,
        )
        if not strips:
            return {
                "triggered": False,
                "skipped": True,
                "reason": "no_valid_rim_strips",
            }

        sides: dict[str, dict] = {}
        any_triggered = False
        for side_name, strip in strips.items():
            metrics = _analyze_strip(strip["bgr"])
            side_triggered = (
                metrics["p95_groove"] >= max_groove95_thr
                or metrics["p95_dy"] >= max_dy95_thr
            )
            any_triggered = any_triggered or side_triggered
            sides[side_name] = {
                **metrics,
                "triggered": side_triggered,
            }
            drawings.append({
                "type": "top_ring_snake_side",
                "role": role,
                "side": side_name,
                "src_quad": strip["src_quad"].astype(np.int32).tolist(),
                "p95_dy": metrics["p95_dy"],
                "p95_groove": metrics["p95_groove"],
                "triggered": side_triggered,
            })

        return {
            "triggered": any_triggered,
            "max_p95_dy": max(m["p95_dy"] for m in sides.values()),
            "max_p95_groove": max(m["p95_groove"] for m in sides.values()),
            "p95_dy_threshold": max_dy95_thr,
            "p95_groove_threshold": max_groove95_thr,
            "sides": sides,
        }

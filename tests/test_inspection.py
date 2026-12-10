"""Слой инспекции: Inspector, PartArchive и DebugRecorder.

Оборудование и нейросети заменяются дублёрами; кадры — синтетическими
numpy-массивами. Проверяется полный путь детали: кадры -> модели ->
правила -> разметка -> единый batch.json, кадры, stats и ZIP.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np

from domain.defect_rules import RuleResult
from inspection.debug_recorder import DebugRecorder
from inspection.inspector import Inspector
from inspection.part_archive import PartArchive
from inspection.result import InspectionResult


def make_frame(width=64, height=48, value=128):
    return np.full((height, width, 3), value, dtype=np.uint8)


class FakeVision:
    last_health = []

    def __init__(self, results=None):
        self.results = results or {}

    def process_all(self, frames):
        return {role: list(self.results.get(role, [])) for role in frames}


class FakeDecision:
    def __init__(self, thresholds=None, results=None):
        self.thresholds = thresholds or {
            "INPUT_LEFT.input_window_geometry_min_confidence": 0.4,
            "INPUT_RIGHT.input_window_geometry_min_confidence": 0.4,
            "INPUT_LEFT.input_part_presence_false_positive_max_count": 2,
            "INPUT_RIGHT.input_part_presence_false_positive_max_count": 2,
        }
        self.results = results or []
        self.rules = [object()]

    def rules_for_roles(self, roles):
        return [object()]

    def evaluate_rules_detailed(self, rules, vision_results, frames=None):
        return self.results


class FakeRecorder:
    def __init__(self):
        self.calls = []

    def process(self, part_id, step, frames, rule_results):
        self.calls.append((part_id, step, rule_results))
        return {role: frame.copy() for role, frame in frames.items()}


class InspectorTest(unittest.TestCase):
    def make_inspector(self, vision_results=None, rule_results=None):
        vision = FakeVision(vision_results or {})
        decision = FakeDecision(results=rule_results or [])
        recorder = FakeRecorder()
        inspector = Inspector(vision, decision, recorder)
        return inspector, vision, decision, recorder

    def test_evaluate_presence_empty_tray(self):
        inspector, *_ = self.make_inspector()
        result = inspector.evaluate_presence({
            "INPUT_LEFT": [],
            "INPUT_RIGHT": [],
        })
        self.assertEqual(result.rule_name, "part_presence")
        self.assertTrue(result.details["empty_tray"])

    def test_evaluate_presence_present(self):
        inspector, *_ = self.make_inspector()
        result = inspector.evaluate_presence({
            "INPUT_LEFT": [
                {"class": "flatness", "confidence": 0.9},
            ] * 3,
            "INPUT_RIGHT": [
                {"class": "flatness", "confidence": 0.9},
            ] * 3,
        })
        self.assertFalse(result.details["empty_tray"])

    def test_evaluate_rules_returns_results(self):
        rule_result = RuleResult("window_geometry", True, details={
            "per_role": {"INPUT_LEFT": {"triggered": True, "found": 0}},
        })
        inspector, *_ = self.make_inspector(rule_results=[rule_result])
        results = inspector.evaluate_rules(
            {"INPUT_LEFT": []}, roles=("INPUT_LEFT",),
        )
        self.assertEqual(len(results), 1)
        self.assertIs(results[0], rule_result)

    def test_evaluate_all_empty_tray_stops_chain(self):
        inspector, *_ = self.make_inspector()
        vision_results, rule_results, health = inspector.evaluate_all({
            "INPUT_LEFT": make_frame(), "INPUT_RIGHT": make_frame(),
        })
        self.assertEqual(len(rule_results), 1)
        self.assertEqual(rule_results[0].details["empty_tray"], True)

    def test_evaluate_all_full_chain(self):
        inspector, *_ = self.make_inspector(vision_results={
            "INPUT_LEFT": [{"class": "flatness", "confidence": 0.9}] * 3,
            "INPUT_RIGHT": [{"class": "flatness", "confidence": 0.9}] * 3,
        }, rule_results=[
            RuleResult("window_geometry", False, details={
                "per_role": {"INPUT_LEFT": {"triggered": False}},
            }),
        ])
        vision_results, rule_results, health = inspector.evaluate_all({
            "INPUT_LEFT": make_frame(), "INPUT_RIGHT": make_frame(),
            "SPIDER_LEFT": make_frame(), "SPIDER_RIGHT": make_frame(),
            "SPIDER_IN": make_frame(), "SPIDER_OUT": make_frame(),
            "TOP": make_frame(),
        })
        self.assertGreaterEqual(len(rule_results), 2)

    def test_model_health(self):
        inspector, _, decision, _ = self.make_inspector()
        decision.results = [RuleResult("x", False)]
        inspector.vision.last_health = [
            {"role": "TOP", "model": "m", "ok": True, "elapsed_ms": 10.0,
             "detections": 3},
        ]
        self.assertEqual(inspector.model_health()[0]["role"], "TOP")

    def test_inspect_input_empty_tray(self):
        inspector, _, _, recorder = self.make_inspector()
        result = inspector.inspect_input(1, 2, {
            "INPUT_LEFT": make_frame(), "INPUT_RIGHT": make_frame(),
        })
        self.assertIsInstance(result, InspectionResult)
        self.assertTrue(result.is_empty_tray)
        self.assertEqual(result.stage, "input")
        self.assertEqual(recorder.calls, [])

    def test_inspect_input_full(self):
        inspector, _, _, recorder = self.make_inspector(vision_results={
            "INPUT_LEFT": [{"class": "flatness", "confidence": 0.9}] * 3,
            "INPUT_RIGHT": [{"class": "flatness", "confidence": 0.9}] * 3,
        }, rule_results=[RuleResult("window_geometry", False, details={
            "per_role": {"INPUT_LEFT": {"triggered": False, "found": 7}},
        })])
        result = inspector.inspect_input(1, 2, {
            "INPUT_LEFT": make_frame(), "INPUT_RIGHT": make_frame(),
        })
        self.assertFalse(result.is_empty_tray)
        self.assertEqual(len(result.rule_results), 2)
        self.assertEqual(len(recorder.calls), 1)
        self.assertIn("INPUT_LEFT", result.annotated)
        self.assertIn("INPUT_LEFT", result.raw_overlay_frames)

    def test_inspect_input_defect_collected(self):
        inspector, _, _, _ = self.make_inspector(vision_results={
            "INPUT_LEFT": [{"class": "flatness", "confidence": 0.9}] * 3,
            "INPUT_RIGHT": [{"class": "flatness", "confidence": 0.9}] * 3,
        }, rule_results=[RuleResult("window_geometry", True, details={
            "per_role": {"INPUT_LEFT": {"triggered": True, "found": 3}},
        })])
        result = inspector.inspect_input(1, 2, {
            "INPUT_LEFT": make_frame(), "INPUT_RIGHT": make_frame(),
        })
        self.assertEqual(result.defects, ["window_geometry"])

    def test_inspect_spider(self):
        inspector, _, _, recorder = self.make_inspector(vision_results={},
                                                        rule_results=[
            RuleResult("top_contacts", False, details={
                "per_role": {"TOP": {"triggered": False, "found": 14}},
            }),
        ])
        result = inspector.inspect_spider(1, 2, {
            "SPIDER_LEFT": make_frame(), "SPIDER_RIGHT": make_frame(),
            "SPIDER_IN": make_frame(), "SPIDER_OUT": make_frame(),
            "TOP": make_frame(),
        })
        self.assertEqual(result.stage, "spider")
        self.assertEqual(len(recorder.calls), 1)

    def test_stage_frames_missing_role(self):
        inspector, *_ = self.make_inspector()
        with self.assertRaisesRegex(RuntimeError, "Missing input camera frames"):
            inspector.inspect_input(1, 2, {"INPUT_LEFT": make_frame()})

    def test_run_vision_missing_role(self):
        class SparseVision(FakeVision):
            def process_all(self, frames):
                return {"INPUT_LEFT": []}

        inspector = Inspector(
            SparseVision(), FakeDecision(), FakeRecorder(),
        )
        with self.assertRaisesRegex(RuntimeError, "Missing vision results"):
            inspector.inspect_input(1, 2, {
                "INPUT_LEFT": make_frame(),
                "INPUT_RIGHT": make_frame(),
            })

    def test_progress_callback_errors_swallowed(self):
        def boom(phase, label, **kwargs):
            raise RuntimeError("ui broke")

        inspector, _, _, _ = self.make_inspector(vision_results={
            "INPUT_LEFT": [{"class": "flatness", "confidence": 0.9}],
            "INPUT_RIGHT": [{"class": "flatness", "confidence": 0.9}],
        }, rule_results=[RuleResult("window_geometry", False, details={
            "per_role": {"INPUT_LEFT": {"triggered": False, "found": 7}},
        })])
        inspector.set_progress_callback(boom)
        inspector.inspect_input(1, 2, {
            "INPUT_LEFT": make_frame(), "INPUT_RIGHT": make_frame(),
        })  # не должно бросить исключение


class DebugRecorderTest(unittest.TestCase):
    def test_disabled_does_not_save(self):
        recorder = DebugRecorder(folder="/nonexistent", enabled=False)
        annotated = recorder.process(1, 1, {"TOP": make_frame()}, [])
        self.assertIn("TOP", annotated)
        self.assertEqual(recorder._step_counter, 0)

    def test_save_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = DebugRecorder(folder=tmp, enabled=True, save_interval=2)
            recorder.process(1, 1, {"TOP": make_frame()}, [])
            self.assertEqual(recorder._step_counter, 1)
            self.assertEqual(len(os.listdir(tmp)), 0)
            recorder.process(2, 2, {"TOP": make_frame()}, [])
            folders = os.listdir(tmp)
            self.assertEqual(len(folders), 1)
            self.assertTrue(os.path.exists(
                os.path.join(tmp, folders[0], "TOP.jpg"),
            ))

    def test_annotate_uses_debug_overlay(self):
        recorder = DebugRecorder(enabled=False)
        result = RuleResult("x", True, drawings=[{
            "type": "construction_error", "role": "TOP",
            "message": "NO PLATFORM", "triggered": True,
        }])
        annotated = recorder.process(1, 1, {"TOP": make_frame()}, [result])
        self.assertIn("TOP", annotated)


class PartArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "archive")

    def tearDown(self):
        self.tmp.cleanup()

    def make_archive(self, **kwargs):
        kwargs.setdefault("root_folder", self.root)
        kwargs.setdefault("batch_id", "batch_test")
        return PartArchive(**kwargs)

    def store_and_finalize(
        self, archive, part_id=1, category="GOOD", extra=None,
    ):
        archive.store_frames(
            part_id,
            raw_frames={"TOP": make_frame()},
            annotated_frames={"TOP": make_frame(1)},
            raw_overlay_frames={"TOP": make_frame(2)},
        )
        return archive.finalize(
            part_id, category, decision="none", defects=[], step=3,
            extra=extra,
        )

    def test_finalize_writes_images_and_one_manifest(self):
        archive = self.make_archive()
        folder = self.store_and_finalize(archive)
        self.assertTrue(folder)
        self.assertFalse(os.path.exists(os.path.join(folder, "meta.json")))
        self.assertTrue(os.path.exists(os.path.join(folder, "TOP.jpg")))
        self.assertTrue(os.path.exists(os.path.join(folder, "TOP_raw.jpg")))
        self.assertTrue(os.path.exists(os.path.join(folder, "TOP_debug.jpg")))
        json_files = [
            path for path in Path(archive.batch_folder).rglob("*.json")
            if path.is_file()
        ]
        self.assertEqual(json_files, [Path(archive.batch_folder) / "batch.json"])

    def test_batch_manifest_contains_full_part_metadata(self):
        archive = self.make_archive()
        self.store_and_finalize(
            archive, part_id=7, category="BAD",
            extra={"aborted": True, "abort_reason": "test"},
        )
        manifest = self._load_manifest(archive)
        self.assertEqual(len(manifest["parts"]), 1)
        meta = manifest["parts"][0]
        self.assertEqual(meta["part_id"], 7)
        self.assertEqual(meta["category"], "BAD")
        self.assertEqual(meta["category_label"], "БРАК")
        self.assertEqual(meta["defects"], [])
        self.assertEqual(meta["step"], 3)
        self.assertEqual(meta["schema_version"], 3)
        self.assertEqual(meta["requested_category"], "BAD")
        self.assertEqual(meta["batch_id"], "batch_test")
        self.assertTrue(meta["aborted"])
        self.assertEqual(meta["abort_reason"], "test")

    def test_stats_and_manifest(self):
        archive = self.make_archive()
        self.store_and_finalize(archive, part_id=1, category="GOOD")
        self.store_and_finalize(archive, part_id=2, category="BAD")
        with open(os.path.join(self.root, "stats.json"), encoding="utf-8") as f:
            stats = json.load(f)
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["good"], 1)
        self.assertEqual(stats["bad"], 1)
        with open(os.path.join(archive.batch_folder, "batch.json"),
                  encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["status"], "OPEN")
        self.assertEqual(len(manifest["parts"]), 2)

    def test_operator_stats_are_cached_until_parts_or_operators_change(self):
        archive = self.make_archive(operator="Иванов Иван Иванович")
        self.store_and_finalize(archive, part_id=1, category="GOOD")
        breakdown = archive.operator_breakdown

        with mock.patch.object(
            archive, "operator_breakdown", wraps=breakdown,
        ) as calculate:
            first = archive.operator_stats()
            second = archive.operator_stats()
            self.assertEqual(first, second)
            calculate.assert_called_once()

            self.store_and_finalize(archive, part_id=2, category="BAD")
            archive.operator_stats()
            self.assertEqual(calculate.call_count, 2)

            archive.operators.append("Петров Пётр Петрович")
            updated = archive.operator_stats()
            self.assertEqual(calculate.call_count, 3)
            self.assertIn(
                "Петров Пётр Петрович",
                [entry["operator"] for entry in updated],
            )

    def test_unknown_category_normalised_to_bad(self):
        archive = self.make_archive()
        folder = self.store_and_finalize(archive, category="??")
        self.assertIn("BAD", folder)
        self.assertEqual(PartArchive.normalise_category("weird"), "BAD")
        self.assertEqual(PartArchive.normalise_category("cleanup"), "CLEANUP")

    def test_get_part_info_and_images(self):
        archive = self.make_archive()
        self.store_and_finalize(archive, part_id=5)
        info = archive.get_part_info(5)
        self.assertEqual(info["part_id"], 5)
        images = archive.get_part_images(5)
        self.assertEqual(set(images["TOP"]), {"raw", "raw_overlay", "debug"})
        self.assertIsNone(archive.get_part_info(99))
        self.assertEqual(archive.get_part_images(99), {})

    def _part_folders(self, archive):
        found = []
        for category in PartArchive.CATEGORY_DIRS.values():
            category_root = os.path.join(archive.batch_folder, category)
            if not os.path.isdir(category_root):
                continue
            for name in os.listdir(category_root):
                if name.startswith("part_"):
                    found.append(os.path.join(category_root, name))
        return sorted(found)

    def _load_manifest(self, archive):
        path = os.path.join(archive.batch_folder, "batch.json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def test_retention_keeps_only_last_images(self):
        archive = self.make_archive()
        for part_id in range(1, 13):
            self.store_and_finalize(archive, part_id=part_id)

        # Изображения разбиты по деталям, метаданные лежат в одном batch.json.
        self.assertEqual(len(self._part_folders(archive)), 12)
        for part_id in (1, 2, 12):
            info = archive.get_part_info(part_id)
            self.assertIsNotNone(info)
            self.assertEqual(info["meta"]["part_id"], part_id)
            self.assertFalse(os.path.exists(
                os.path.join(info["folder"], "meta.json"),
            ))

        # Изображения остаются только для последних десяти деталей.
        for part_id in (1, 2):
            self.assertEqual(archive.get_part_images(part_id), {})
        images = archive.get_part_images(12)
        self.assertEqual(set(images["TOP"]), {"raw", "raw_overlay", "debug"})

        # Статистика партии и полные метаданные всех деталей не трогаются.
        self.assertEqual(archive.stats["total"], 12)
        self.assertEqual(archive._batch_stats["total"], 12)
        manifest = self._load_manifest(archive)
        self.assertEqual(
            [item["part_id"] for item in manifest["parts"]],
            list(range(1, 13)),
        )
        self.assertEqual(manifest["parts"][0]["defects"], [])
        self.assertEqual(manifest["parts"][0]["step"], 3)
        self.assertEqual(manifest["counts"]["total"], 12)
        self.assertEqual(
            [path.name for path in Path(archive.batch_folder).rglob("*.json")],
            ["batch.json"],
        )

    def test_retention_limit_is_configurable(self):
        archive = self.make_archive(retained_parts=3)
        for part_id in range(1, 5):
            self.store_and_finalize(archive, part_id=part_id)

        self.assertEqual(len(self._part_folders(archive)), 4)
        self.assertIsNotNone(archive.get_part_info(1))
        self.assertEqual(archive.get_part_images(1), {})
        self.assertIsNotNone(archive.get_part_info(4))
        self.assertTrue(os.path.exists(
            os.path.join(archive.get_part_info(4)["folder"], "TOP.jpg"),
        ))

    def test_retention_applies_on_resume_and_migrates_legacy_metadata(self):
        archive = self.make_archive()
        for part_id in range(1, 13):
            self.store_and_finalize(archive, part_id=part_id)

        # Имитируем старый OPEN-архив: короткие записи в batch.json и
        # отдельный meta.json внутри каждой папки детали.
        manifest = self._load_manifest(archive)
        legacy_parts = []
        for item in manifest["parts"]:
            part_folder = Path(archive.batch_folder) / item["folder"]
            (part_folder / "meta.json").write_text(
                json.dumps(item), encoding="utf-8",
            )
            legacy_parts.append({
                key: item[key]
                for key in (
                    "part_id", "category", "decision", "operator", "folder", "time",
                )
            })
        manifest["schema_version"] = 2
        manifest["parts"] = legacy_parts
        Path(archive.batch_folder, "batch.json").write_text(
            json.dumps(manifest), encoding="utf-8",
        )

        resumed = PartArchive.resume(self.root, "batch_test")
        # Метаданные всех деталей консолидированы, изображения — последних десяти.
        self.assertEqual(len(self._part_folders(resumed)), 12)
        for part_id in (1, 2):
            self.assertIsNotNone(resumed.get_part_info(part_id))
            self.assertEqual(resumed.get_part_images(part_id), {})
            self.assertFalse(os.path.exists(os.path.join(
                resumed.get_part_info(part_id)["folder"], "meta.json",
            )))
        self.assertIsNotNone(resumed.get_part_info(12))
        self.assertTrue(os.path.exists(
            os.path.join(resumed.get_part_info(12)["folder"], "TOP.jpg"),
        ))
        manifest = self._load_manifest(resumed)
        self.assertEqual(manifest["schema_version"], 3)
        self.assertEqual(len(manifest["parts"]), 12)
        self.assertEqual(manifest["parts"][0]["step"], 3)
        self.assertEqual(
            [path.name for path in Path(resumed.batch_folder).rglob("*.json")],
            ["batch.json"],
        )
        # Накопительные счётчики партии переносятся из манифеста.
        self.assertEqual(resumed._batch_stats["total"], 12)
        self.assertEqual(resumed.next_part_id, 13)

    def test_can_reconfigure_root_before_start(self):
        archive = self.make_archive()
        self.assertTrue(archive.can_reconfigure())
        settings = archive.reconfigure(
            root_folder=os.path.join(self.tmp.name, "archive2"),
        )
        self.assertIn("archive2", settings["root_path"])
        self.assertEqual(archive.JPEG_QUALITY, 98)
        self.assertNotIn("enabled", settings)
        self.assertNotIn("jpeg_quality", settings)
        self.assertNotIn("compress_on_shutdown", settings)

    def test_reconfigure_after_finalize_raises(self):
        archive = self.make_archive()
        self.store_and_finalize(archive)
        self.assertFalse(archive.can_reconfigure())
        with self.assertRaisesRegex(RuntimeError, "только до начала партии"):
            archive.reconfigure(root_folder=self.root)

    def test_get_settings_shape(self):
        archive = self.make_archive()
        settings = archive.get_settings()
        for key in ("root_path", "batch_id", "batch_folder", "editable",
                    "validation"):
            self.assertIn(key, settings)
        self.assertTrue(settings["validation"]["writable"])

    def test_validate_root_unwritable(self):
        blocked = os.path.join(self.tmp.name, "blocked")
        with open(blocked, "w", encoding="utf-8") as stream:
            stream.write("file, not dir")
        with self.assertRaisesRegex(ValueError, "недоступна"):
            PartArchive.validate_root(blocked)

    def test_compress_creates_zip_with_only_batch_metadata(self):
        archive = self.make_archive()
        self.store_and_finalize(archive)
        zip_path = archive.compress()
        self.assertTrue(zip_path)
        self.assertTrue(os.path.exists(zip_path))
        self.assertFalse(os.path.exists(archive.batch_folder))
        self.assertEqual(zipfile_members(zip_path), ["batch.json"])
        with zipfile.ZipFile(zip_path) as zipped:
            manifest = json.loads(zipped.read("batch.json"))
        self.assertEqual(len(manifest["parts"]), 1)
        self.assertEqual(manifest["parts"][0]["part_id"], 1)

    def test_compress_zip_contains_only_manifest_even_with_extra_files(self):
        archive = self.make_archive()
        self.store_and_finalize(archive)
        extra_path = Path(archive.batch_folder) / "unexpected.txt"
        extra_path.write_text("must not be sent", encoding="utf-8")

        zip_path = archive.compress()

        self.assertTrue(zip_path)
        self.assertEqual(zipfile_members(zip_path), ["batch.json"])
        self.assertFalse(os.path.exists(archive.batch_folder))

    def test_compress_failure_preserves_open_batch_and_images(self):
        archive = self.make_archive()
        self.store_and_finalize(archive)
        image_path = Path(archive.get_part_info(1)["folder"]) / "TOP.jpg"
        zip_path = archive.batch_folder + ".zip"
        original_replace = os.replace

        def fail_install_zip(source, destination):
            if os.fspath(destination) == zip_path:
                raise OSError("simulated disk failure")
            return original_replace(source, destination)

        with mock.patch(
            "inspection.part_archive.os.replace",
            side_effect=fail_install_zip,
        ):
            self.assertIsNone(archive.compress())

        self.assertTrue(image_path.is_file())
        self.assertFalse(os.path.exists(zip_path))
        manifest = self._load_manifest(archive)
        self.assertEqual(manifest["status"], "OPEN")
        resumed = PartArchive.resume(self.root, "batch_test")
        self.assertIn("TOP", resumed.get_part_images(1))

    def test_compress_empty_batch(self):
        archive = self.make_archive()
        self.assertIsNone(archive.compress())

    def test_compress_strips_images(self):
        archive = self.make_archive()
        self.store_and_finalize(archive)
        zip_path = archive.compress()
        self.assertTrue(zip_path)
        self.assertEqual(zipfile_members(zip_path), ["batch.json"])
        for member in (
            "GOOD/part_0001/meta.json",
            "GOOD/part_0001/TOP.jpg",
            "GOOD/part_0001/TOP_raw.jpg",
            "GOOD/part_0001/TOP_debug.jpg",
        ):
            self.assertFalse(zipfile_has(zip_path, member))

    def test_close_batch_strips_images_from_zip(self):
        archive = self.make_archive()
        for part_id in range(1, 13):
            self.store_and_finalize(archive, part_id=part_id)
        zip_path = archive.close_batch()
        self.assertTrue(zip_path)
        # В ZIP остаётся один манифест со всеми 12 деталями, без изображений.
        self.assertEqual(zipfile_members(zip_path), ["batch.json"])
        with zipfile.ZipFile(zip_path) as zipped:
            manifest = json.loads(zipped.read("batch.json"))
        self.assertEqual(len(manifest["parts"]), 12)
        self.assertEqual(manifest["counts"]["total"], 12)
        self.assertEqual(manifest["parts"][0]["defects"], [])
        self.assertFalse(zipfile_has(zip_path, "GOOD/part_0012/TOP.jpg"))
        self.assertFalse(zipfile_has(zip_path, "GOOD/part_0001/TOP_debug.jpg"))
        with open(os.path.join(self.root, "stats.json"),
                  encoding="utf-8") as f:
            stats = json.load(f)
        self.assertEqual(stats["total"], 12)
        self.assertEqual(stats["good"], 12)

    def test_batch_folder_uses_date_and_batch(self):
        archive = self.make_archive(batch_id="партия 1")
        self.assertIn("партия_1", archive.batch_folder)
        self.assertEqual(PartArchive._safe_name(""), "none")
        self.assertEqual(PartArchive._safe_name("a b/c:d" * 10)[:50],
                         ("a_b_c_d" * 10)[:50])

    def test_encode_image_error(self):
        archive = self.make_archive()
        with self.assertRaisesRegex(RuntimeError, "JPEG"):
            archive._encode_image(None)

    def test_stats_corrupted_file_reset(self):
        os.makedirs(self.root, exist_ok=True)
        with open(os.path.join(self.root, "stats.json"), "w",
                  encoding="utf-8") as f:
            f.write("not json")
        archive = self.make_archive()
        self.assertEqual(archive.stats["total"], 0)


def zipfile_has(zip_path, member):
    with zipfile.ZipFile(zip_path) as archive:
        return member in archive.namelist()


def zipfile_members(zip_path):
    with zipfile.ZipFile(zip_path) as archive:
        return archive.namelist()


class PartArchiveAtomicWriteTest(unittest.TestCase):
    """Сбой записи манифеста не должен терять деталь молча."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.archive = PartArchive(
            root_folder=self._tmp.name,
            batch_id="Atomic",
            operator="Иванов Иван Иванович",
            create_manifest=True,
            date_folder="2026-12-10",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _fail_manifest_writes(self):
        original = PartArchive._write_json

        def failing(path, payload):
            if str(path).endswith("batch.json"):
                raise OSError("No space left on device")
            return original(path, payload)

        return mock.patch.object(
            PartArchive, "_write_json", staticmethod(failing),
        )

    def test_failed_manifest_write_rolls_back_part_and_stats(self):
        self.archive.finalize(1, "GOOD", "accepted", [], 1)
        self.archive.store_frames(
            2, raw_frames={"TOP": np.zeros((8, 8, 3), np.uint8)}, annotated_frames={},
        )

        with self._fail_manifest_writes():
            with self.assertRaises(OSError):
                self.archive.finalize(2, "BAD", "rejected", [], 1)

        manifest = self._read_manifest()
        self.assertEqual(manifest["counts"]["total"], 1)
        self.assertEqual([part["part_id"] for part in manifest["parts"]], [1])
        self.assertEqual(self.archive.get_settings(validate=False)["batch_stats"]["total"], 1)
        self.assertEqual(self._read_stats()["total"], 1)
        # Кадры неудавшейся детали удалены, буфер сохранён для повтора.
        self.assertFalse(os.path.isdir(
            os.path.join(self.archive.batch_folder, "BAD", "part_0002")
        ))
        self.assertIn(2, self.archive._buffers)

    def test_retry_after_failed_write_keeps_counters_in_sync(self):
        self.archive.finalize(1, "GOOD", "accepted", [], 1)
        with self._fail_manifest_writes():
            with self.assertRaises(OSError):
                self.archive.finalize(2, "BAD", "rejected", [], 1)

        self.archive.finalize(2, "BAD", "rejected", [], 1)

        manifest = self._read_manifest()
        self.assertEqual(manifest["counts"], {
            "total": 2, "good": 1, "bad": 1, "cleanup": 0,
        })
        self.assertEqual(
            sorted(part["part_id"] for part in manifest["parts"]), [1, 2],
        )
        self.assertEqual(self._read_stats(), manifest["counts"])
        self.assertEqual(
            self.archive.get_settings(validate=False)["batch_stats"],
            manifest["counts"],
        )

    def test_stats_failure_also_rolls_back(self):
        def failing_stats(path, payload):
            raise OSError("disk full")

        with mock.patch.object(
            PartArchive, "_write_json", staticmethod(failing_stats),
        ):
            with self.assertRaises(OSError):
                self.archive.finalize(1, "GOOD", "accepted", [], 1)

        self.assertEqual(self.archive.get_settings(validate=False)["batch_stats"]["total"], 0)
        self.assertEqual(self._read_manifest()["counts"]["total"], 0)

    def _read_manifest(self):
        path = os.path.join(self.archive.batch_folder, "batch.json")
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)

    def _read_stats(self):
        path = os.path.join(self.archive.root_folder, "stats.json")
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)


class PartArchiveConcurrencyTest(unittest.TestCase):
    """Архив пишут два потока: цикл (finalize) и UI (set_returned и др.)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.archive = PartArchive(
            root_folder=self._tmp.name,
            batch_id="Threaded",
            operator="Иванов Иван Иванович",
            create_manifest=True,
            date_folder="2026-12-10",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _run_threads(self, *workers):
        errors = []

        def wrap(worker):
            def run():
                try:
                    worker()
                except Exception as exc:  # noqa: BLE001 - собираем всё
                    errors.append(exc)
            return run

        threads = [
            threading.Thread(target=wrap(worker)) for worker in workers
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return errors

    def test_concurrent_finalize_and_ui_writes_do_not_race(self):
        stop = threading.Event()

        def cycle():
            for part_id in range(1, 121):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.archive.finalize(
                        part_id, "GOOD", "accepted", [], 1,
                    )
            stop.set()

        def ui():
            while not stop.is_set():
                self.archive.set_returned(True)
                self.archive.set_returned(False)
                self.archive.operator_stats()
                self.archive.get_settings(validate=False)

        errors = self._run_threads(cycle, ui, ui)

        self.assertEqual(errors, [])
        manifest = self._read_manifest()
        self.assertEqual(manifest["counts"]["total"], 120)
        self.assertEqual(len(manifest["parts"]), 120)
        self.assertEqual(
            self.archive.get_settings(validate=False)["batch_stats"]["total"],
            120,
        )
        self.assertEqual(list(Path(self.archive.batch_folder).rglob("*.tmp")), [])

    def test_manifest_stays_readable_while_parts_are_appended(self):
        """Читатель никогда не видит полусостояние: файл подменяется атомарно."""
        stop = threading.Event()
        seen = []

        def cycle():
            for part_id in range(1, 81):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.archive.finalize(
                        part_id, "GOOD", "accepted", [], 1,
                    )
            stop.set()

        def reader():
            while not stop.is_set():
                manifest = self._read_manifest()
                self.assertIn(manifest["status"], ("OPEN", "CLOSED"))
                self.assertEqual(
                    len(manifest["parts"]), manifest["counts"]["total"],
                )
                seen.append(manifest["counts"]["total"])

        errors = self._run_threads(cycle, reader)
        self.assertEqual(errors, [])
        self.assertGreater(len(seen), 1)

    def test_close_batch_delivers_outside_the_state_lock(self):
        """Отправка (сетевой диск) не держит лок, пока идёт закрытие."""
        self.archive.finalize(1, "GOOD", "accepted", [], 1)
        observed = []
        archive = self.archive

        def sender(_path):
            # Лок должен быть свободен: из другого потока читается статус.
            def probe():
                archive.get_settings(validate=False)
                archive.operator_stats()
            errors = self._run_threads(probe)
            observed.append(errors)

        result = archive.close_batch(sender=sender)

        self.assertIsNotNone(result)
        self.assertEqual(observed, [[]])

    def _read_manifest(self):
        path = os.path.join(self.archive.batch_folder, "batch.json")
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)


if __name__ == "__main__":
    unittest.main()

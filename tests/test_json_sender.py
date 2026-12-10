"""Отправка batch.json партий на ПК аналитика через локальную очередь.

Проверяются контракт json_sender (очередь, догрузка, атомарность),
финализация манифеста партии (CLOSED до отправки) и их интеграция:
аналитик не должен получать промежуточный OPEN-манифест.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from inspection.part_archive import PartArchive
from json_sender import (
    TARGET_JSON_NAME,
    _default_local_queue_dir,
    batch_identity,
    is_publishable,
    queue_slot_for,
    read_manifest,
    remove_from_local_queue,
    copy_json_to_local_queue,
    is_remote_available,
    scan_and_send_all_batches,
    send_batch_json,
    send_json_to_analytics,
    sync_local_queue,
)


def make_frame(width=64, height=48, value=128):
    return np.full((height, width, 3), value, dtype=np.uint8)


class JsonSenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.archive_root = Path(self.tmp.name) / "archive"
        self.queue_dir = Path(self.tmp.name) / "queue"
        self.remote_root = Path(self.tmp.name) / "remote"

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_local_queue_dir_is_platform_safe_and_configurable(self):
        home = Path("/home/test-user")
        queue = _default_local_queue_dir(
            platform="posix", environ={}, home=home,
        )
        self.assertEqual(
            queue,
            home / ".local" / "share" / "conveyor_three" / "Protocols" / "json",
        )
        configured = _default_local_queue_dir(
            platform="posix",
            environ={"CONVEYOR_JSON_QUEUE_DIR": "/tmp/analytics-queue"},
            home=home,
        )
        self.assertEqual(configured, Path("/tmp/analytics-queue"))
        self.assertEqual(
            str(_default_local_queue_dir(platform="nt", environ={}, home=home)),
            r"C:\Users\User\Desktop\Protocols\json",
        )

    def make_batch(self, name, *, root=None, payload=None):
        batch_dir = (root or self.archive_root) / "2026-09-29" / name
        batch_dir.mkdir(parents=True)
        data = payload or {
            "batch_id": name,
            "status": "CLOSED",
            "counts": {"total": 1},
        }
        (batch_dir / TARGET_JSON_NAME).write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
        return batch_dir

    def queued(self, name, payload=None):
        path = self.queue_dir / name / TARGET_JSON_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                payload
                or {"batch_id": name, "status": "CLOSED", "counts": {"total": 1}}
            ),
            encoding="utf-8",
        )
        return path

    @staticmethod
    def read_json(path):
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)

    def test_is_remote_available(self):
        self.remote_root.mkdir()
        self.assertTrue(is_remote_available(self.remote_root))
        self.assertFalse(is_remote_available(self.remote_root / "missing"))

    def test_send_batch_json_delivers_to_queue_and_remote(self):
        batch_dir = self.make_batch("batch_one")
        self.remote_root.mkdir()

        delivered = send_batch_json(
            batch_dir,
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertTrue(delivered)
        remote = self.remote_root / "batch_one" / TARGET_JSON_NAME
        self.assertEqual(self.read_json(remote)["batch_id"], "batch_one")
        # Доставленный манифест уходит из очереди: она хранит только
        # недоставленное.
        self.assertEqual(list(self.queue_dir.rglob(TARGET_JSON_NAME)), [])

    def test_send_batch_json_queues_when_remote_offline(self):
        batch_dir = self.make_batch("batch_offline")

        delivered = send_batch_json(
            batch_dir,
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertFalse(delivered)
        self.assertTrue(
            (self.queue_dir / "batch_offline" / TARGET_JSON_NAME).exists()
        )

    def test_send_batch_json_without_manifest(self):
        batch_dir = self.make_batch("batch_empty")
        (batch_dir / TARGET_JSON_NAME).unlink()

        delivered = send_batch_json(
            batch_dir,
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertFalse(delivered)
        self.assertFalse(self.queue_dir.exists())

    def test_send_batch_json_missing_batch_dir(self):
        delivered = send_batch_json(
            self.archive_root / "batch_missing",
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )
        self.assertFalse(delivered)

    def test_sync_local_queue_delivers_pending_batches(self):
        self.queued("batch_a")
        self.queued("batch_b")

        offline = sync_local_queue(
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )
        self.assertEqual(offline, 0)

        self.remote_root.mkdir()
        delivered = sync_local_queue(
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )
        self.assertEqual(delivered, 2)
        for name in ("batch_a", "batch_b"):
            remote = self.remote_root / name / TARGET_JSON_NAME
            self.assertEqual(self.read_json(remote)["batch_id"], name)

    def test_default_sync_also_reads_legacy_posix_queue(self):
        legacy = self.queue_dir / "legacy-windows-path"
        legacy_file = legacy / "old_batch" / TARGET_JSON_NAME
        legacy_file.parent.mkdir(parents=True)
        legacy_file.write_text(
            json.dumps({"batch_id": "old_batch", "status": "CLOSED"}),
            encoding="utf-8",
        )
        self.remote_root.mkdir()

        with (
            mock.patch("json_sender.LOCAL_QUEUE_DIR", self.queue_dir / "current"),
            mock.patch("json_sender.LEGACY_LOCAL_QUEUE_DIR", legacy),
        ):
            delivered = sync_local_queue(remote_root=self.remote_root)

        self.assertEqual(delivered, 1)
        # Legacy-каталог только читается: его файлы не удаляются.
        self.assertTrue(legacy_file.exists())
        self.assertEqual(
            self.read_json(self.remote_root / "old_batch" / TARGET_JSON_NAME)["batch_id"],
            "old_batch",
        )

    def test_sync_prefers_current_queue_copy_over_legacy_duplicate(self):
        current_path = self.queue_dir / "current" / "same_batch" / TARGET_JSON_NAME
        legacy_path = self.queue_dir / "legacy" / "same_batch" / TARGET_JSON_NAME
        current_path.parent.mkdir(parents=True)
        legacy_path.parent.mkdir(parents=True)
        current_path.write_text(
            json.dumps({"batch_id": "same_batch", "version": 2}),
            encoding="utf-8",
        )
        legacy_path.write_text(
            json.dumps({"batch_id": "same_batch", "version": 1}),
            encoding="utf-8",
        )
        self.remote_root.mkdir()

        with (
            mock.patch("json_sender.LOCAL_QUEUE_DIR", current_path.parents[1]),
            mock.patch("json_sender.LEGACY_LOCAL_QUEUE_DIR", legacy_path.parents[1]),
        ):
            delivered = sync_local_queue(remote_root=self.remote_root)

        self.assertEqual(delivered, 1)
        self.assertEqual(
            self.read_json(self.remote_root / "same_batch" / TARGET_JSON_NAME)["version"],
            2,
        )
        # Reading the legacy queue must never consume or delete its saved file.
        self.assertTrue(legacy_path.exists())

    def test_sync_local_queue_without_queue_dir(self):
        delivered = sync_local_queue(
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )
        self.assertEqual(delivered, 0)
        # Очередь не создаётся: нечего догружать.
        self.assertFalse(self.queue_dir.exists())

    def test_sync_local_queue_is_idempotent(self):
        """Доставленное удаляется: повторная догрузка ничего не шлёт.

        Иначе разобранная аналитиком партия «воскресала» бы на шаре при
        каждом старте программы.
        """
        self.queued("batch_a", {"batch_id": "batch_a", "status": "CLOSED"})
        self.remote_root.mkdir()

        first = sync_local_queue(
            queue_dir=self.queue_dir, remote_root=self.remote_root,
        )
        second = sync_local_queue(
            queue_dir=self.queue_dir, remote_root=self.remote_root,
        )

        self.assertEqual((first, second), (1, 0))
        self.assertEqual(list(self.queue_dir.rglob(TARGET_JSON_NAME)), [])
        remote = self.remote_root / "batch_a" / TARGET_JSON_NAME
        self.assertEqual(self.read_json(remote)["status"], "CLOSED")

        # Даже если аналитик удалил свою копию, она не появится снова.
        remote.unlink()
        third = sync_local_queue(
            queue_dir=self.queue_dir, remote_root=self.remote_root,
        )
        self.assertEqual(third, 0)
        self.assertFalse(remote.exists())
        self.assertEqual(list(self.remote_root.rglob("*.tmp")), [])

    def test_delivered_batch_leaves_the_queue_and_is_not_resurrected(self):
        """Очередь -- список недоставленного, а не история.

        Иначе каждая разобранная аналитиком партия появлялась бы на шаре
        заново при следующем старте программы.
        """
        batch_dir = self.make_batch("batch_gone")
        self.remote_root.mkdir()

        self.assertTrue(send_batch_json(
            batch_dir, queue_dir=self.queue_dir, remote_root=self.remote_root,
        ))
        self.assertEqual(list(self.queue_dir.rglob(TARGET_JSON_NAME)), [])

        # Аналитик удалил свою копию -- она не возвращается.
        (self.remote_root / "batch_gone" / TARGET_JSON_NAME).unlink()
        self.assertEqual(sync_local_queue(
            queue_dir=self.queue_dir, remote_root=self.remote_root,
        ), 0)
        self.assertFalse(
            (self.remote_root / "batch_gone" / TARGET_JSON_NAME).exists()
        )

    def test_same_batch_id_from_two_archive_roots_is_not_overwritten(self):
        """ID уникален только внутри корня: чужая партия не затирается."""
        first = PartArchive(
            self.archive_root / "line_a", "0001_2026_12_10",
            "Первый Оператор", create_manifest=True,
            date_folder="2026-12-10",
        )
        first.finalize(1, "GOOD", "accepted", [], 1)
        second = PartArchive(
            self.archive_root / "line_b", "0001_2026_12_10",
            "Второй Оператор", create_manifest=True,
            date_folder="2026-12-10",
        )
        second.finalize(1, "BAD", "rejected", [], 1)
        self.remote_root.mkdir()

        for batch in (first, second):
            with mock.patch("builtins.print"):
                batch.close_batch(sender=lambda path, b=batch: send_batch_json(
                    path,
                    queue_dir=self.queue_dir,
                    remote_root=self.remote_root,
                ))

        delivered = sorted(
            self.read_json(path)["operator"]
            for path in self.remote_root.rglob(TARGET_JSON_NAME)
        )
        self.assertEqual(delivered, ["Второй Оператор", "Первый Оператор"])
        names = sorted(path.name for path in self.remote_root.iterdir())
        self.assertEqual(names, ["0001_2026_12_10", "0001_2026_12_10~2"])

    def test_queue_slot_reuses_own_slot_and_keeps_foreign_one(self):
        own = self.archive_root / "line_a" / "2026-12-10" / "0001_2026_12_10"
        own.mkdir(parents=True)
        (own / TARGET_JSON_NAME).write_text(json.dumps({
            "batch_id": "0001_2026_12_10", "status": "CLOSED",
            "root_path": str(self.archive_root / "line_a"),
        }), encoding="utf-8")

        # Своя партия -- тот же слот, без суффикса.
        same = queue_slot_for(own, self.queue_dir)
        self.assertEqual(
            same.parent.name, "0001_2026_12_10",
        )
        # Чужая партия с тем же ID получает отдельный слот.
        foreign_manifest = {
            "batch_id": "0001_2026_12_10", "status": "CLOSED",
            "root_path": str(self.archive_root / "line_b"),
        }
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        (self.queue_dir / "0001_2026_12_10").mkdir()
        (self.queue_dir / "0001_2026_12_10" / TARGET_JSON_NAME).write_text(
            json.dumps(foreign_manifest), encoding="utf-8",
        )
        slot = queue_slot_for(own, self.queue_dir, manifest={
            "batch_id": "0001_2026_12_10", "status": "CLOSED",
            "root_path": str(self.archive_root / "line_a"),
        })
        self.assertEqual(slot.parent.name, "0001_2026_12_10~2")

    def test_batch_identity_separates_archives_and_is_case_insensitive(self):
        left = batch_identity({
            "batch_id": "0001_2026_12_10", "root_path": "C:/Archive",
        })
        right = batch_identity({
            "batch_id": "0001_2026_12_10", "root_path": "c:/archive",
        })
        other = batch_identity({
            "batch_id": "0001_2026_12_10", "root_path": "D:/Archive",
        })
        self.assertEqual(left, right)
        self.assertNotEqual(left, other)
        self.assertEqual(batch_identity(None), "")

    def test_remove_from_local_queue_is_safe_when_missing(self):
        self.assertFalse(self.queue_dir.exists())
        self.assertTrue(
            remove_from_local_queue(self.queue_dir / "gone" / TARGET_JSON_NAME)
        )

    def test_send_json_to_analytics_overwrites_stale_remote_file(self):
        queued_path = self.queued("batch_a", {"batch_id": "batch_a", "v": 2})
        self.remote_root.mkdir()
        remote = self.remote_root / "batch_a" / TARGET_JSON_NAME
        remote.parent.mkdir()
        remote.write_text(
            '{"batch_id": "batch_a", "v": 1}', encoding="utf-8"
        )

        delivered = send_json_to_analytics(queued_path, self.remote_root)

        self.assertTrue(delivered)
        self.assertEqual(self.read_json(remote)["v"], 2)
        # Атомарная замена не оставляет временных файлов.
        self.assertEqual(list(self.remote_root.rglob("*.tmp")), [])

    def test_copy_json_to_local_queue_returns_none_on_error(self):
        batch_dir = self.make_batch("batch_a")

        result = copy_json_to_local_queue(
            batch_dir, batch_dir / "missing.json", self.queue_dir,
        )

        self.assertIsNone(result)
        # Ни манифеста, ни временных файлов в очереди не появилось.
        self.assertEqual(list(self.queue_dir.rglob(TARGET_JSON_NAME)), [])
        self.assertEqual(list(self.queue_dir.rglob("*.tmp")), [])

    def test_scan_and_send_all_batches(self):
        self.make_batch("batch_001")
        no_manifest = self.make_batch("batch_002")
        (no_manifest / TARGET_JSON_NAME).unlink()
        # ZIP прошлой партии -- файл, а не папка: должен игнорироваться.
        (self.archive_root / "2026-09-29" / "batch_000.zip").write_bytes(b"")
        self.queued("batch_old")
        self.remote_root.mkdir()

        delivered = scan_and_send_all_batches(
            self.archive_root,
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertEqual(delivered, 2)
        for name in ("batch_001", "batch_old"):
            remote = self.remote_root / name / TARGET_JSON_NAME
            self.assertEqual(self.read_json(remote)["batch_id"], name)
        self.assertFalse((self.remote_root / "batch_002").exists())
        # Доставленное уходит из очереди: она хранит только недоставленное.
        self.assertEqual(list(self.queue_dir.rglob(TARGET_JSON_NAME)), [])

    def test_scan_and_send_all_batches_without_remote(self):
        self.make_batch("batch_001")

        delivered = scan_and_send_all_batches(
            self.archive_root,
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertEqual(delivered, 0)
        self.assertTrue(
            (self.queue_dir / "batch_001" / TARGET_JSON_NAME).exists()
        )
        self.assertFalse(self.remote_root.exists())

    def test_scan_and_send_all_batches_missing_root_syncs_queue(self):
        self.queued("batch_pending")
        self.remote_root.mkdir()

        delivered = scan_and_send_all_batches(
            self.archive_root / "missing",
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertEqual(delivered, 1)
        self.assertTrue(
            (self.remote_root / "batch_pending" / TARGET_JSON_NAME).exists()
        )

    def test_scan_skips_non_object_manifest_and_still_syncs_pending_queue(self):
        bad_batch = self.make_batch("bad_manifest")
        (bad_batch / TARGET_JSON_NAME).write_text("[]", encoding="utf-8")
        self.queued("batch_pending")
        self.remote_root.mkdir()

        delivered = scan_and_send_all_batches(
            self.archive_root,
            queue_dir=self.queue_dir,
            remote_root=self.remote_root,
        )

        self.assertEqual(delivered, 1)
        self.assertFalse(
            (self.remote_root / "bad_manifest" / TARGET_JSON_NAME).exists()
        )
        self.assertTrue(
            (self.remote_root / "batch_pending" / TARGET_JSON_NAME).exists()
        )


class PartArchiveCloseManifestTest(unittest.TestCase):
    """Финализация манифеста партии перед отправкой аналитику."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "archive")

    def tearDown(self):
        self.tmp.cleanup()

    def make_archive(self):
        return PartArchive(root_folder=self.root, batch_id="batch_test")

    def store_part(self, archive, part_id=1, category="GOOD"):
        archive.store_frames(
            part_id,
            raw_frames={"TOP": make_frame()},
            annotated_frames={"TOP": make_frame(1)},
            raw_overlay_frames={"TOP": make_frame(2)},
        )
        return archive.finalize(
            part_id, category, decision="none", defects=[], step=3,
        )

    @staticmethod
    def read_manifest(archive):
        path = os.path.join(archive.batch_folder, "batch.json")
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)

    def test_close_manifest_marks_batch_closed(self):
        archive = self.make_archive()
        self.store_part(archive)
        self.assertEqual(self.read_manifest(archive)["status"], "OPEN")

        archive.close_manifest()

        manifest = self.read_manifest(archive)
        self.assertEqual(manifest["status"], "CLOSED")
        self.assertEqual(len(manifest["parts"]), 1)

    def test_close_manifest_skips_empty_batch(self):
        archive = self.make_archive()

        archive.close_manifest()

        self.assertFalse(
            os.path.exists(os.path.join(archive.batch_folder, "batch.json"))
        )
        # Пустая партия по-прежнему не архивируется.
        self.assertIsNone(archive.compress())

    def test_send_batch_json_accepts_finished_zip(self):
        """После сжатия папки уже нет -- манифест берётся из ZIP."""
        archive = PartArchive(
            self.root, "batch_zip", "Иванов Иван Иванович",
            create_manifest=True, date_folder="2026-09-29",
        )
        self.store_part(archive)
        zip_path = archive.compress()
        self.assertFalse(os.path.isdir(archive.batch_folder))
        remote_root = Path(self.tmp.name) / "remote"
        remote_root.mkdir()

        delivered = send_batch_json(
            zip_path,
            queue_dir=Path(self.tmp.name) / "queue",
            remote_root=remote_root,
        )

        self.assertTrue(delivered)
        with (remote_root / "batch_zip" / TARGET_JSON_NAME).open(
            encoding="utf-8",
        ) as stream:
            manifest = json.load(stream)
        self.assertEqual(manifest["status"], "CLOSED")
        self.assertEqual(manifest["counts"]["total"], 1)

    def test_open_manifest_is_never_published(self):
        """Незакрытая партия не попадает ни в очередь, ни к аналитику."""
        queue_dir = Path(self.tmp.name) / "queue"
        remote_root = Path(self.tmp.name) / "remote"
        remote_root.mkdir()
        archive = self.make_archive()
        self.store_part(archive)
        self.assertEqual(self.read_manifest(archive)["status"], "OPEN")

        delivered = send_batch_json(
            archive.batch_folder,
            queue_dir=queue_dir,
            remote_root=remote_root,
        )

        self.assertFalse(delivered)
        self.assertEqual(list(queue_dir.rglob(TARGET_JSON_NAME)), [])
        self.assertFalse(
            (remote_root / archive.batch_id / TARGET_JSON_NAME).exists()
        )

    def test_scan_skips_open_batches_and_reads_zips(self):
        """Обход архива публикует закрытые партии и не трогает открытые."""
        queue_dir = Path(self.tmp.name) / "queue"
        remote_root = Path(self.tmp.name) / "remote"
        remote_root.mkdir()
        open_archive = self.make_archive()
        self.store_part(open_archive)
        zipped_archive = PartArchive(
            self.root, "batch_zipped", "Иванов Иван Иванович",
            create_manifest=True, date_folder="2026-09-29",
        )
        self.store_part(zipped_archive)
        zipped_archive.compress()
        self.assertFalse(os.path.isdir(zipped_archive.batch_folder))

        delivered = scan_and_send_all_batches(
            self.root, queue_dir=queue_dir, remote_root=remote_root,
        )

        self.assertEqual(delivered, 1)
        names = sorted(path.name for path in remote_root.iterdir())
        self.assertEqual(names, ["batch_zipped"])
        self.assertTrue(os.path.isfile(
            os.path.join(open_archive.batch_folder, "batch.json"),
        ))

    def test_read_manifest_and_publishable_contract(self):
        archive = self.make_archive()
        self.store_part(archive)
        self.assertEqual(
            read_manifest(archive.batch_folder)["batch_id"], archive.batch_id,
        )
        self.assertTrue(
            is_publishable({"status": "CLOSED", "counts": {"total": 2}})
        )
        self.assertFalse(is_publishable({"status": "OPEN"}))
        self.assertFalse(is_publishable(None))
        self.assertIsNone(
            read_manifest(Path(self.tmp.name) / "missing")
        )

    def test_empty_batch_is_never_compressed_or_published(self):
        """Пустая партия не сжимается, не уходит в очередь и к аналитику."""
        archive = self.make_archive()
        # Манифест пустой партии существует, но деталей нет.
        archive.close_manifest()
        self.assertTrue(archive.is_empty())
        self.assertIsNone(archive.compress())
        self.assertFalse(
            os.path.exists(os.path.join(archive.batch_folder, "batch.json"))
        )
        self.assertFalse(os.path.exists(archive.batch_folder + ".zip"))

    def test_empty_manifest_is_not_publishable(self):
        self.assertTrue(is_publishable({
            "status": "CLOSED", "counts": {"total": 1},
        }))
        self.assertFalse(is_publishable({
            "status": "CLOSED", "counts": {"total": 0},
        }))
        self.assertFalse(is_publishable({"status": "CLOSED"}))

    def test_empty_closed_batch_does_not_reach_the_analyst(self):
        queue_dir = Path(self.tmp.name) / "queue"
        remote_root = Path(self.tmp.name) / "remote"
        remote_root.mkdir()
        batch_dir = (
            Path(self.root) / "2026-09-29" / "empty_batch"
        )
        batch_dir.mkdir(parents=True)
        (batch_dir / TARGET_JSON_NAME).write_text(json.dumps({
            "batch_id": "empty_batch", "status": "CLOSED",
            "counts": {"total": 0, "good": 0, "bad": 0, "cleanup": 0},
            "parts": [],
        }), encoding="utf-8")

        delivered = scan_and_send_all_batches(
            self.root, queue_dir=queue_dir, remote_root=remote_root,
        )

        self.assertEqual(delivered, 0)
        self.assertFalse((remote_root / "empty_batch").exists())
        self.assertEqual(list(queue_dir.rglob(TARGET_JSON_NAME)), [])

    def test_discard_if_empty_removes_folder(self):
        archive = self.make_archive()
        archive.finalize(1, "GOOD", "accepted", [], 1)
        # Деталь откатили -- партия снова пустая, папку можно убрать.
        archive._batch_stats = {
            "total": 0, "good": 0, "bad": 0, "cleanup": 0,
        }
        self.assertTrue(archive.discard_if_empty())
        self.assertFalse(os.path.isdir(archive.batch_folder))
        # Папку вернули -- деталь снова можно записать.
        self.store_part(archive)
        self.assertFalse(archive.discard_if_empty())
        self.assertTrue(os.path.isdir(archive.batch_folder))

    def test_close_manifest_then_scan_delivers_closed_status(self):
        archive = self.make_archive()
        self.store_part(archive)
        self.store_part(archive, part_id=2, category="BAD")
        archive.close_manifest()

        queue_dir = Path(self.tmp.name) / "queue"
        remote_root = Path(self.tmp.name) / "remote"
        remote_root.mkdir()

        delivered = scan_and_send_all_batches(
            archive.root_folder,
            queue_dir=queue_dir,
            remote_root=remote_root,
        )

        self.assertEqual(delivered, 1)
        remote = remote_root / "batch_test" / TARGET_JSON_NAME
        with open(remote, encoding="utf-8") as stream:
            manifest = json.load(stream)
        self.assertEqual(manifest["status"], "CLOSED")
        self.assertEqual(
            manifest["counts"],
            {"total": 2, "good": 1, "bad": 1, "cleanup": 0},
        )


if __name__ == "__main__":
    unittest.main()

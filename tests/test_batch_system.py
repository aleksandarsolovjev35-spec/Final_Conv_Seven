import json
import os
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from inspection.part_archive import PartArchive
from json_sender import scan_and_send_all_batches
from vision.ui.server.server import UIServer

ROOT = Path(__file__).resolve().parents[1]


class PartArchiveBatchManagementTest(unittest.TestCase):
    def test_open_manifest_listing_and_resume_restores_part_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(
                tmp, "Lot-2026-A", "Иванов Иван Иванович",
                create_manifest=True,
            )
            self.assertTrue(os.path.isfile(os.path.join(archive.batch_folder, "batch.json")))
            listed = PartArchive.list_batches(tmp)
            self.assertEqual(listed[0]["batch_id"], "Lot-2026-A")
            self.assertEqual(listed[0]["status"], "OPEN")

            archive.finalize(1, "GOOD", "accepted", [], 1)
            resumed = PartArchive.resume(tmp, "Lot-2026-A")
            self.assertEqual(resumed.next_part_id, 2)
            self.assertEqual(resumed._batch_stats["total"], 1)
            self.assertEqual(resumed._batch_stats["good"], 1)
            self.assertEqual(resumed._batch_parts[0]["part_id"], 1)

    def test_generated_id_contains_only_sequence_and_date_and_increments(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = PartArchive.generate_batch_id(tmp)
            archive = PartArchive(tmp, first, "Оператор", create_manifest=True)
            second = PartArchive.generate_batch_id(tmp)
            self.assertRegex(first, r"^\d{4}_\d{4}_\d{2}_\d{2}$")
            self.assertEqual(int(second.split("_", 1)[0]),
                             int(first.split("_", 1)[0]) + 1)
            self.assertNotIn("batch", first.lower())
            self.assertNotEqual(archive.batch_id, second)

    def test_invalid_batch_id_cannot_escape_archive_root(self):
        for value in ("../outside", "CON", "lot."):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PartArchive.validate_batch_id(value)
        self.assertEqual(PartArchive.validate_batch_id("Партия-7"), "Партия-7")

    def test_malformed_manifest_sections_do_not_break_listing_or_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(tmp, "DamagedManifest", create_manifest=True)
            manifest_path = Path(archive.batch_folder) / "batch.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.update({"counts": [], "parts": 42, "operators": 7})
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            listed = PartArchive.list_batches(tmp)
            self.assertEqual(listed[0]["batch_id"], "DamagedManifest")
            self.assertEqual(listed[0]["counts"]["total"], 0)
            self.assertEqual(listed[0]["operator_stats"], [])

            resumed = PartArchive.resume(tmp, "DamagedManifest")
            self.assertEqual(resumed._batch_parts, [])
            self.assertEqual(resumed._batch_stats["total"], 0)

    def test_resume_rejects_non_object_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(tmp, "InvalidManifest", create_manifest=True)
            manifest_path = Path(archive.batch_folder) / "batch.json"
            manifest_path.write_text("[]", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "манифест партии"):
                PartArchive.resume(tmp, "InvalidManifest")

    def test_closed_zip_is_discoverable_and_empty_batch_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(tmp, "CloseMe", create_manifest=True)
            archive.finalize(1, "BAD", "rejected", [], 1)
            zip_path = archive.close_batch()
            self.assertTrue(os.path.isfile(zip_path))
            listed = PartArchive.list_batches(tmp)
            self.assertEqual(listed[0]["status"], "CLOSED")
            self.assertTrue(listed[0]["zipped"])

            empty = PartArchive(tmp, "Empty", create_manifest=True)
            empty.close_batch()
            self.assertFalse(os.path.exists(empty.batch_folder))

    def test_sender_finds_custom_closed_ids_but_skips_open_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "archive")
            queue = os.path.join(tmp, "queue")
            remote = os.path.join(tmp, "remote")
            os.makedirs(remote)
            closed = PartArchive(root, "Партия-А", create_manifest=True)
            closed.finalize(1, "GOOD", "accepted", [], 1)
            closed.close_manifest()
            open_batch = PartArchive(root, "StillOpen", create_manifest=True)
            open_batch.finalize(1, "BAD", "pending", [], 1)

            delivered = scan_and_send_all_batches(
                root, queue_dir=queue, remote_root=remote,
            )
            self.assertEqual(delivered, 1)
            self.assertTrue(os.path.isfile(os.path.join(
                remote, "Партия-А", "batch.json",
            )))
            self.assertFalse(os.path.exists(os.path.join(
                remote, "StillOpen", "batch.json",
            )))

    def test_returned_flag_is_stored_in_manifest_and_survives_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(
                tmp, "ReturnedLot", "Оператор", create_manifest=True,
                returned=True,
            )
            manifest_path = Path(archive.batch_folder) / "batch.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertIs(manifest["returned"], True)

            listed = PartArchive.list_batches(tmp)
            self.assertIs(listed[0]["returned"], True)

            resumed = PartArchive.resume(tmp, "ReturnedLot")
            self.assertIs(resumed.returned, True)
            resumed.finalize(1, "GOOD", "accepted", [], 1)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertIs(manifest["returned"], True)

            # Закрытая партия увозит признак аналитику в batch.json.
            zip_path = resumed.close_batch()
            self.assertTrue(zip_path)
            with zipfile.ZipFile(zip_path) as zipped:
                closed_manifest = json.loads(zipped.read("batch.json"))
            self.assertIs(closed_manifest["returned"], True)

    def test_returned_flag_defaults_to_false_for_plain_and_legacy_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(tmp, "PlainLot", "Оператор", create_manifest=True)
            self.assertFalse(archive.returned)
            manifest_path = Path(archive.batch_folder) / "batch.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertIs(manifest["returned"], False)

            # Старый манифест без поля: признак считается незаданным.
            manifest.pop("returned")
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            listed = PartArchive.list_batches(tmp)
            self.assertIs(listed[0]["returned"], False)
            resumed = PartArchive.resume(tmp, "PlainLot")
            self.assertFalse(resumed.returned)

    def test_set_returned_rejects_closed_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = PartArchive(tmp, "SealedLot", "Оператор", create_manifest=True)
            archive.finalize(1, "GOOD", "accepted", [], 1)
            self.assertTrue(archive.close_batch())
            with self.assertRaisesRegex(RuntimeError, "только открытую"):
                archive.set_returned(True)


class BatchManagementApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = UIServer()
        self.server.archive = PartArchive(self.tmp.name, "bootstrap")
        self.server.batch_root_folder = self.tmp.name
        self.server.operator_name = "Оператор Тестовый"
        self.server.splash_active = False
        self.server.line_status = {"state": "IDLE"}
        self.server.on_start = lambda: True
        self.client = TestClient(self.server.app)

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_requires_batch_created_in_management_panel(self):
        response = self.client.post("/api/start")
        self.assertEqual(response.status_code, 409)
        self.assertIn("создайте партию", response.json()["error"])
        self.assertFalse(self.server.batch_selected)

        opened = self.client.post("/api/batches/open", json={})
        self.assertEqual(opened.status_code, 200)
        self.assertTrue(self.server.batch_selected)
        self.assertRegex(
            self.server.archive.batch_id, r"^\d{4}_\d{4}_\d{2}_\d{2}$",
        )
        self.assertEqual(self.client.post("/api/start").status_code, 200)

    def test_selected_batch_is_the_one_started(self):
        self.client.post("/api/batches/open", json={"batch_id": "Line-7"})
        self.assertEqual(self.client.post("/api/start").status_code, 200)
        self.assertEqual(self.server.archive.batch_id, "Line-7")

    def test_detach_cannot_race_a_start_request(self):
        self.server.open_batch("StartDetachRace")
        start_entered = threading.Event()
        release_start = threading.Event()
        detach_entered = threading.Event()
        original_detach = self.server.detach_batch

        def delayed_start():
            start_entered.set()
            if not release_start.wait(timeout=3):
                raise TimeoutError("test did not release the start callback")
            self.server.line_status = {"state": "RUNNING"}
            return True

        def tracked_detach():
            detach_entered.set()
            return original_detach()

        self.server.on_start = delayed_start
        self.server.detach_batch = tracked_detach

        with TestClient(self.server.app) as client:
            with ThreadPoolExecutor(max_workers=2) as pool:
                start_future = pool.submit(client.post, "/api/start")
                self.assertTrue(start_entered.wait(timeout=2))
                detach_future = pool.submit(client.post, "/api/batches/detach")

                # A detach must wait until the start callback publishes the
                # resulting RUNNING state; it may not clear batch selection
                # while the start is in progress.
                self.assertFalse(detach_entered.wait(timeout=0.5))
                release_start.set()
                start_response = start_future.result(timeout=3)
                detach_response = detach_future.result(timeout=3)

        self.assertEqual(start_response.status_code, 200)
        self.assertTrue(detach_entered.is_set())
        self.assertEqual(detach_response.status_code, 409)
        self.assertTrue(self.server.batch_selected)
        self.assertEqual(self.server.line_status["state"], "RUNNING")

    def test_batch_list_is_shared_between_operators(self):
        self.server.open_batch("Mine")
        self.client.post("/api/batches/detach")
        PartArchive(
            self.tmp.name, "OtherOperatorBatch", "Другой Оператор",
            create_manifest=True,
        )

        payload = self.client.get("/api/batches").json()
        listed = {
            item["batch_id"]: item for item in payload["batches"]
        }
        self.assertEqual(set(listed), {"Mine", "OtherOperatorBatch"})
        self.assertEqual(listed["Mine"]["owner"], "Оператор Тестовый")
        self.assertEqual(
            listed["OtherOperatorBatch"]["owner"], "Другой Оператор",
        )
        # Партии просто общие: разделения на «мои» и «чужие» нет.
        for item in listed.values():
            self.assertNotIn("owned", item)
            self.assertNotIn("shared", item)
            self.assertIn("operator_stats", item)

        # Список виден тому же оператору и другому пользователю.
        self.server.operator_name = "Другой Оператор"
        other_payload = self.client.get("/api/batches").json()
        other_listed = {
            item["batch_id"]: item for item in other_payload["batches"]
        }
        self.assertEqual(set(other_listed), {"Mine", "OtherOperatorBatch"})
        self.assertEqual(other_listed["Mine"]["owner"], "Оператор Тестовый")
        self.assertEqual(
            other_listed["OtherOperatorBatch"]["owner"], "Другой Оператор",
        )

    def test_failed_batch_compression_remains_resumable_in_ui(self):
        self.server.open_batch("RetryClose")
        archive = self.server.archive
        archive.finalize(1, "GOOD", "accepted", [], 1)
        batch_folder = Path(archive.batch_folder)
        zip_path = archive.batch_folder + ".zip"
        original_replace = os.replace

        def fail_install_zip(source, destination):
            if os.fspath(destination) == zip_path:
                raise OSError("simulated disk failure")
            return original_replace(source, destination)

        with (
            mock.patch(
                "json_sender.send_batch_json", return_value=False,
            ) as sender,
            mock.patch(
                "inspection.part_archive.os.replace",
                side_effect=fail_install_zip,
            ),
        ):
            response = self.client.post(
                "/api/batches/close", json={"batch_id": "RetryClose"},
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("оставлена открытой", response.json()["error"])
        # Сжатие сорвалось -- аналитику не уходит ничего.
        sender.assert_not_called()
        self.assertTrue(self.server.batch_selected)
        self.assertTrue(batch_folder.is_dir())
        with (batch_folder / "batch.json").open(encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["status"], "OPEN")
        retryable = [
            item for item in self.client.get("/api/batches").json()["batches"]
            if item["batch_id"] == "RetryClose"
        ]
        self.assertEqual(len(retryable), 1)
        self.assertEqual(retryable[0]["status"], "OPEN")

    def test_close_reports_delivery_state_to_the_operator(self):
        """Партия закрыта, но доставка могла не удаться -- это видно в ответе."""
        self.server.open_batch("DeliveryLot")
        self.server.archive.finalize(1, "GOOD", "accepted", [], 1)

        response = self.client.post("/api/batches/close")

        self.assertEqual(response.status_code, 200)
        delivery = response.json()["batch"]["delivery"]
        self.assertTrue(delivery["attempted"])
        self.assertIn(
            delivery["state"], ("delivered", "queued", "failed"),
        )
        if delivery["state"] == "failed":
            self.assertIn("не отправлена", delivery["message"])

    def test_close_warns_when_queue_is_unreachable(self):
        """Очередь недоступна: оператор получает предупреждение, а не тишину."""
        self.server.open_batch("QueueBroken")
        archive = self.server.archive
        archive.finalize(1, "GOOD", "accepted", [], 1)
        blocked = Path(self.tmp.name) / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")

        with mock.patch("json_sender.LOCAL_QUEUE_DIR", blocked):
            response = self.client.post("/api/batches/close")

        self.assertEqual(response.status_code, 200)
        delivery = response.json()["batch"]["delivery"]
        self.assertEqual(delivery["state"], "failed")
        self.assertFalse(delivery["delivered"])
        self.assertFalse(delivery["queued"])
        self.assertIn("повторите отправку", delivery["message"])
        # ZIP всё равно создан: данные партии не потеряны.
        self.assertTrue(os.path.isfile(archive.batch_folder + ".zip"))

    def test_republish_endpoint_sends_closed_zip_missing_from_queue(self):
        """Закрытые ZIP, застрявшие без публикации, отправляются повтором."""
        self.server.open_batch("StuckZip")
        self.server.archive.finalize(1, "GOOD", "accepted", [], 1)
        blocked = Path(self.tmp.name) / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")
        with mock.patch("json_sender.LOCAL_QUEUE_DIR", blocked):
            self.client.post("/api/batches/close")

        remote = Path(self.tmp.name) / "remote"
        remote.mkdir()
        with mock.patch("json_sender.LOCAL_QUEUE_DIR", Path(self.tmp.name) / "queue"), \
                mock.patch("json_sender.REMOTE_ROOT", remote):
            response = self.client.post("/api/batches/republish")

        self.assertEqual(response.status_code, 200)
        result = response.json()["batch"]
        self.assertEqual(result["repeated"], 1)
        self.assertEqual(result["failed"], [])
        self.assertTrue(
            (remote / "StuckZip" / "batch.json").is_file(),
        )

    def test_failed_compression_never_publishes_closed_manifest(self):
        """Регресс: аналитик не должен видеть CLOSED у открытой партии.

        Сжатие падает -> партия остаётся OPEN и продолжится. Если бы
        манифест уехал до сжатия, у аналитика осталась бы «закрытая»
        партия с неполными данными, а очередь перезалила бы её при
        следующем старте.
        """
        self.server.open_batch("BrokenZip")
        archive = self.server.archive
        archive.finalize(1, "GOOD", "accepted", [], 1)
        zip_path = archive.batch_folder + ".zip"
        original_replace = os.replace

        def fail_install_zip(source, destination):
            if os.fspath(destination) == zip_path:
                raise OSError("simulated disk failure")
            return original_replace(source, destination)

        with (
            mock.patch("json_sender.send_batch_json") as sender,
            mock.patch(
                "inspection.part_archive.os.replace",
                side_effect=fail_install_zip,
            ),
        ):
            response = self.client.post(
                "/api/batches/close", json={"batch_id": "BrokenZip"},
            )

        self.assertEqual(response.status_code, 409)
        sender.assert_not_called()
        # Партия осталась открытой и доступна для продолжения.
        listed = self.client.get("/api/batches").json()["batches"]
        self.assertIn("BrokenZip", [item["batch_id"] for item in listed])

    def test_closed_batches_stay_archived_but_disappear_from_ui_list(self):
        self.server.open_batch("ClosedLot")
        archive = self.server.archive
        archive.finalize(1, "GOOD", "accepted", [], 1)

        with mock.patch("json_sender.send_batch_json", return_value=False) as sender:
            response = self.client.post(
                "/api/batches/close", json={"batch_id": "ClosedLot"},
            )

        self.assertEqual(response.status_code, 200)
        # Аналитику отдаётся готовый ZIP, а не ещё не сжатая папка.
        sender.assert_called_once_with(archive.batch_folder + ".zip")
        self.assertTrue(os.path.isfile(archive.batch_folder + ".zip"))
        stored = PartArchive.list_batches(self.tmp.name)
        self.assertEqual(stored[0]["batch_id"], "ClosedLot")
        self.assertEqual(stored[0]["status"], "CLOSED")
        self.assertTrue(stored[0]["zipped"])

        listed = self.client.get("/api/batches").json()["batches"]
        self.assertNotIn("ClosedLot", [item["batch_id"] for item in listed])

    def test_foreign_open_batch_can_be_resumed_and_keeps_its_creator(self):
        PartArchive(
            self.tmp.name, "OtherOperatorBatch", "Другой Оператор",
            create_manifest=True,
        )
        resumed = self.client.post(
            "/api/batches/resume", json={"batch_id": "OtherOperatorBatch"},
        )
        self.assertEqual(resumed.status_code, 200)
        archive = self.server.archive
        self.assertEqual(archive.batch_id, "OtherOperatorBatch")
        self.assertEqual(archive.operator, "Оператор Тестовый")
        self.assertEqual(archive.created_by, "Другой Оператор")
        self.assertIn("Другой Оператор", archive.operators)
        self.assertIn("Оператор Тестовый", archive.operators)

        with open(
            os.path.join(archive.batch_folder, "batch.json"), encoding="utf-8",
        ) as stream:
            manifest = json.load(stream)
        self.assertEqual(manifest["created_by"], "Другой Оператор")
        self.assertIn("Оператор Тестовый", manifest["operators"])

        payload = self.client.get("/api/batches").json()
        self.assertEqual(payload["owner"], "Другой Оператор")
        shared = [
            item for item in payload["batches"]
            if item["batch_id"] == "OtherOperatorBatch"
        ][0]
        # Оба оператора показаны во вкладе партии (деталей пока нет).
        stats = {
            entry["operator"]: entry for entry in shared["operator_stats"]
        }
        self.assertEqual(
            set(stats), {"Другой Оператор", "Оператор Тестовый"},
        )
        self.assertEqual(stats["Оператор Тестовый"]["parts"], 0)

    def test_batch_reports_parts_processed_per_operator(self):
        archive = PartArchive(
            self.tmp.name, "SharedLot", "Иванов Иван Иванович",
            create_manifest=True,
        )
        archive.finalize(1, "GOOD", "accepted", [], 1)
        archive.finalize(2, "BAD", "rejected", [], 2)

        self.server.operator_name = "Сидоров Сидор Сидорович"
        resumed = self.client.post(
            "/api/batches/resume", json={"batch_id": "SharedLot"},
        )
        self.assertEqual(resumed.status_code, 200)
        self.server.archive.finalize(3, "GOOD", "accepted", [], 3)

        payload = self.client.get("/api/batches").json()
        listed = [
            item for item in payload["batches"]
            if item["batch_id"] == "SharedLot"
        ][0]
        stats = {
            entry["operator"]: entry for entry in listed["operator_stats"]
        }
        self.assertEqual(stats["Иванов Иван Иванович"]["parts"], 2)
        self.assertEqual(stats["Иванов Иван Иванович"]["good"], 1)
        self.assertEqual(stats["Иванов Иван Иванович"]["bad"], 1)
        self.assertEqual(stats["Сидоров Сидор Сидорович"]["parts"], 1)
        self.assertEqual(stats["Сидоров Сидор Сидорович"]["good"], 1)

        # В активной партии вклад показан тем же списком.
        active = {
            entry["operator"]: entry for entry in payload["operator_stats"]
        }
        self.assertEqual(active["Иванов Иван Иванович"]["parts"], 2)
        self.assertEqual(active["Сидоров Сидор Сидорович"]["parts"], 1)

        # В манифесте каждая деталь закреплена за своим оператором.
        with open(
            os.path.join(self.server.archive.batch_folder, "batch.json"),
            encoding="utf-8",
        ) as stream:
            manifest = json.load(stream)
        by_part = {part["part_id"]: part for part in manifest["parts"]}
        self.assertEqual(by_part[1]["operator"], "Иванов Иван Иванович")
        self.assertEqual(by_part[3]["operator"], "Сидоров Сидор Сидорович")

    def test_closed_batch_cannot_be_resumed_by_another_operator(self):
        archive = PartArchive(
            self.tmp.name, "ClosedForeign", "Другой Оператор",
            create_manifest=True,
        )
        archive.finalize(1, "GOOD", "accepted", [], 1)
        archive.close_batch()
        denied = self.client.post(
            "/api/batches/resume", json={"batch_id": "ClosedForeign"},
        )
        self.assertEqual(denied.status_code, 409)

    def test_resume_and_detach_preserve_open_batch(self):
        archive = PartArchive(
            self.tmp.name, "ContinueMe", self.server.operator_name,
            create_manifest=True,
        )
        archive.finalize(2, "CLEANUP", "review", [], 1)
        resumed = self.client.post(
            "/api/batches/resume", json={"batch_id": "ContinueMe"},
        )
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(self.server.archive.next_part_id, 3)
        self.assertEqual(self.server.archive.operator, "Оператор Тестовый")

        detached = self.client.post("/api/batches/detach")
        self.assertEqual(detached.status_code, 200)
        self.assertFalse(self.server.batch_selected)
        self.assertTrue(os.path.isfile(os.path.join(archive.batch_folder, "batch.json")))

    def test_close_queues_nonempty_batch_and_removes_active_selection(self):
        self.client.post("/api/batches/open", json={"batch_id": "ToClose"})
        archive = self.server.archive
        expected_zip = archive.batch_folder + ".zip"
        archive.finalize(1, "GOOD", "accepted", [], 1)
        with mock.patch("json_sender.send_batch_json", return_value=False) as sender:
            result = self.client.post("/api/batches/close")
        self.assertEqual(result.status_code, 200)
        sender.assert_called_once_with(expected_zip)
        self.assertFalse(self.server.batch_selected)
        self.assertTrue(os.path.isfile(expected_zip))

    def test_batch_can_be_closed_from_the_list_by_id(self):
        archive = PartArchive(
            self.tmp.name, "CloseFromList", "Оператор Тестовый",
            create_manifest=True,
        )
        archive.finalize(1, "GOOD", "accepted", [], 1)
        expected_zip = archive.batch_folder + ".zip"

        with mock.patch("json_sender.send_batch_json", return_value=False) as sender:
            result = self.client.post(
                "/api/batches/close", json={"batch_id": "CloseFromList"},
            )
        self.assertEqual(result.status_code, 200)
        sender.assert_called_once_with(expected_zip)
        self.assertFalse(self.server.batch_selected)
        self.assertTrue(os.path.isfile(expected_zip))

        listed = self.client.get("/api/batches").json()["batches"]
        self.assertNotIn("CloseFromList", [item["batch_id"] for item in listed])
        archived = [
            item for item in PartArchive.list_batches(self.tmp.name)
            if item["batch_id"] == "CloseFromList"
        ][0]
        self.assertEqual(archived["status"], "CLOSED")
        self.assertTrue(archived["zipped"])

        # Уже закрытую партию закрыть повторно нельзя.
        again = self.client.post(
            "/api/batches/close", json={"batch_id": "CloseFromList"},
        )
        self.assertEqual(again.status_code, 409)

    def test_custom_batch_id_validation_returns_400(self):
        response = self.client.post(
            "/api/batches/open", json={"batch_id": "../bad"},
        )
        self.assertEqual(response.status_code, 400)

    def test_open_and_resume_require_idle_line(self):
        self.server.line_status = {"state": "RUNNING"}
        response = self.client.post("/api/batches/open", json={})
        self.assertEqual(response.status_code, 409)

    def test_open_batch_with_returned_checkbox_persists_flag(self):
        response = self.client.post(
            "/api/batches/open",
            json={"batch_id": "ReturnedLot", "returned": True},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["batch"]["returned"], True)
        archive = self.server.archive
        with open(
            os.path.join(archive.batch_folder, "batch.json"), encoding="utf-8",
        ) as stream:
            manifest = json.load(stream)
        self.assertIs(manifest["returned"], True)
        listed = self.client.get("/api/batches").json()["batches"]
        entry = [
            item for item in listed if item["batch_id"] == "ReturnedLot"
        ][0]
        self.assertIs(entry["returned"], True)

    def test_new_batch_defaults_to_not_returned(self):
        self.client.post("/api/batches/open", json={"batch_id": "FreshLot"})
        with open(
            os.path.join(self.server.archive.batch_folder, "batch.json"),
            encoding="utf-8",
        ) as stream:
            manifest = json.load(stream)
        self.assertIs(manifest["returned"], False)

    def test_set_batch_returned_toggles_flag_for_active_and_listed_batches(self):
        self.client.post("/api/batches/open", json={"batch_id": "ActiveLot"})
        toggled = self.client.post("/api/batches/returned", json={"returned": True})
        self.assertEqual(toggled.status_code, 200)
        self.assertIs(toggled.json()["batch"]["returned"], True)
        with open(
            os.path.join(self.server.archive.batch_folder, "batch.json"),
            encoding="utf-8",
        ) as stream:
            self.assertIs(json.load(stream)["returned"], True)

        self.client.post("/api/batches/detach")
        PartArchive(
            self.tmp.name, "ListedLot", "Оператор Тестовый",
            create_manifest=True,
        )
        toggled = self.client.post(
            "/api/batches/returned",
            json={"batch_id": "ListedLot", "returned": True},
        )
        self.assertEqual(toggled.status_code, 200)
        listed = self.client.get("/api/batches").json()["batches"]
        flags = {item["batch_id"]: item["returned"] for item in listed}
        self.assertIs(flags["ActiveLot"], True)
        self.assertIs(flags["ListedLot"], True)

        # Неизвестная партия и работающая линия — отказ управления.
        missing = self.client.post(
            "/api/batches/returned",
            json={"batch_id": "NoSuchLot", "returned": True},
        )
        self.assertEqual(missing.status_code, 409)
        self.server.line_status = {"state": "RUNNING"}
        denied = self.client.post(
            "/api/batches/returned",
            json={"batch_id": "ListedLot", "returned": False},
        )
        self.assertEqual(denied.status_code, 409)


class BatchPanelStaticContractTest(unittest.TestCase):
    """Карточка партии разделена на блоки с заголовками: статистика и
    участники с личными итогами; панель активной партии — только имя."""

    def test_panel_markup_and_static_assets_present(self):
        index_html = (
            ROOT / "vision" / "ui" / "templates" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('id="batch-list"', index_html)
        self.assertIn('id="active-batch-name"', index_html)
        # В панели активной партии — только имя: без создателя, вклада
        # и кнопки закрытия (партию закрывают из списка).
        self.assertNotIn('id="active-batch-owner"', index_html)
        self.assertNotIn('id="active-batch-operators"', index_html)
        self.assertNotIn('id="active-batch-close"', index_html)

        batches_js = (
            ROOT / "vision" / "ui" / "static" / "js" / "batches.js"
        ).read_text(encoding="utf-8")
        # Карточка разбита на блоки с заголовками.
        self.assertIn("batch-card-section", batches_js)
        self.assertIn("batch-card-heading", batches_js)
        self.assertIn("СТАТИСТИКА", batches_js)
        self.assertIn("УЧАСТНИКИ", batches_js)
        self.assertIn("batch-card-stat", batches_js)
        self.assertIn("всего деталей", batches_js)
        # Продолжение — по клику на карточку, закрытие — крестиком в шапке.
        self.assertIn("is-open-card", batches_js)
        self.assertIn("batch-card-close", batches_js)
        self.assertNotIn("active-batch-close", batches_js)
        # Ни разделения «мои/чужие», ни лишних сведений в карточке.
        self.assertNotIn("МОЯ", batches_js)
        self.assertNotIn("ОБЩАЯ", batches_js)
        self.assertNotIn("создал:", batches_js)
        self.assertNotIn("batchOwnerName", batches_js)

    def test_returned_checkbox_and_metadata_example(self):
        """Галочка «партию возвращали» есть в форме создания и в карточках,
        а пример метаданных описывает поле ``returned`` для аналитика."""
        index_html = (
            ROOT / "vision" / "ui" / "templates" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('id="batch-returned-input"', index_html)
        self.assertIn("ПАРТИЯ ВОЗВРАЩЕНА", index_html)

        batches_js = (
            ROOT / "vision" / "ui" / "static" / "js" / "batches.js"
        ).read_text(encoding="utf-8")
        self.assertIn("batch-card-returned", batches_js)
        self.assertIn("batch-returned-input", batches_js)
        self.assertIn("/api/batches/returned", batches_js)
        self.assertIn("ВОЗВРАЩЕНА", batches_js)

        example = json.loads(
            (ROOT / "docs" / "batch_metadata_example.json").read_text(
                encoding="utf-8",
            )
        )
        self.assertIs(example["returned"], True)
        self.assertEqual(example["schema_version"], 3)
        for key in ("batch_id", "status", "operator", "counts", "parts"):
            self.assertIn(key, example)
        self.assertTrue(example["parts"])
        self.assertIn("category", example["parts"][0])

    def test_static_assets_are_served(self):
        server = UIServer()
        client = TestClient(server.app)
        self.assertEqual(client.get("/static/css/batches.css").status_code, 200)
        self.assertEqual(client.get("/static/js/batches.js").status_code, 200)


if __name__ == "__main__":
    unittest.main()

"""Архивация результатов инспекции по партиям.

Для каждой детали в едином ``batch.json`` сохраняются метаданные, а кадры
хранятся отдельно по ролям камер. В открытой партии изображения остаются
только для последних ``MAX_RETAINED_PARTS`` деталей; данные всех деталей
остаются в манифесте. При закрытии изображения удаляются, а партия
упаковывается в ZIP, содержащий только ``batch.json``.

Структура::

    <root>/stats.json                 # накопительная статистика всех партий
    <root>/<date>/<batch>/
      batch.json                      # партия и полные метаданные всех деталей
      GOOD/part_0001/<ROLE>.jpg       # исходный кадр
      BAD/part_0002/<ROLE>_raw.jpg    # оверлей сырых детекций (если есть)
      CLEANUP/part_0003/<ROLE>_debug.jpg  # разметка правил (если есть)
"""

import contextlib
import json
import os
import shutil
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import cv2

from config.operator_store import normalise_operator_fio


class PartArchive:
    """Архиватор деталей: кадры + единый манифест со всеми метаданными.

    В открытой партии изображения остаются только для последних
    ``retained_parts`` деталей; запись каждой детали сохраняется в
    ``batch.json`` до закрытия партии.
    """

    # Политика архива фиксирована: кадры остаются только для последних
    # корпусов открытой партии. Метаданные всех деталей записываются
    # в единственный batch.json, закрытая партия упаковывается без кадров.
    JPEG_QUALITY = 98
    MAX_RETAINED_PARTS = 10
    SCHEMA_VERSION = 3
    CATEGORY_DIRS = {
        "GOOD": "GOOD",
        "BAD": "BAD",
        "CLEANUP": "CLEANUP",
    }
    CATEGORY_LABELS = {
        "GOOD": "ГОДНОЕ",
        "BAD": "БРАК",
        "CLEANUP": "ЗАЧИСТКА",
    }
    STATS_FILE = "stats.json"

    def __init__(
        self,
        root_folder: str = "archive",
        batch_id: str | None = None,
        operator: str | None = None,
        *,
        create_manifest: bool = False,
        date_folder: str | None = None,
        retained_parts: int | None = None,
        returned: bool = False,
    ):
        # Один архив пишут два потока: цикл (finalize/prune) и UI
        # (set_returned, оператор, статистика). RLock сериализует мутации
        # состояния и записи batch.json/stats.json; реентрантность нужна,
        # потому что внутренние методы вызывают друг друга.
        self._lock = threading.RLock()

        self.root_folder = self._normalise_root(root_folder)
        self.date_folder = date_folder or datetime.now().strftime("%Y-%m-%d")

        limit = self.MAX_RETAINED_PARTS if retained_parts is None else int(retained_parts)
        if limit < 1:
            raise ValueError("В партии должен оставаться хотя бы один корпус")
        self.retained_parts = limit

        if batch_id is None:
            batch_id = self.generate_batch_id(
                self.root_folder, date_folder=self.date_folder,
            )
        self.batch_id = self._safe_name(batch_id)
        self.batch_started_at = datetime.now().isoformat(timespec="seconds")
        self.status = "OPEN"
        self.keep_open_on_shutdown = False
        self.operator: str = (
            normalise_operator_fio(operator)
            if isinstance(operator, str) and operator.strip()
            else ""
        )
        self.operators = [self.operator] if self.operator else []
        self.created_by = self.operator
        # Галочка «партию возвращали»: признак хранится в метаданных партии
        # (batch.json) и передаётся аналитику вместе с манифестом.
        self.returned = bool(returned)

        # Буфер хранит уже JPEG-encoded bytes по ролям.
        self._buffers: dict[int, dict] = {}
        self._archived: list[dict] = []
        self._batch_parts: list[dict] = []
        self._parts_by_id: dict[int, dict] = {}
        self._batch_parts_revision = 0
        self._operator_stats_cache_key: tuple | None = None
        self._operator_stats_cache: list[dict] | None = None
        self._batch_stats = {"total": 0, "good": 0, "bad": 0, "cleanup": 0}
        self.next_part_id = 1

        self.stats: dict = self._load_stats()

        try:
            os.makedirs(self.root_folder, exist_ok=True)
            if create_manifest:
                os.makedirs(self.batch_folder, exist_ok=True)
                self._save_batch_manifest(status="OPEN")
        except OSError as exc:
            print(f"[ARCHIVE] Папка архива недоступна: {exc}")

    # ---------- свойства ----------

    @property
    def batch_folder(self) -> str:
        return os.path.join(self.root_folder, self.date_folder, self.batch_id)

    @classmethod
    def normalise_category(cls, category: str) -> str:
        value = str(category or "").upper()
        return value if value in cls.CATEGORY_DIRS else "BAD"

    @staticmethod
    def _normalise_root(root_folder: str) -> str:
        text = str(root_folder or "").strip()
        if not text:
            raise ValueError("Папка архива не указана")
        return os.path.abspath(
            os.path.expandvars(os.path.expanduser(text))
        )

    @classmethod
    def validate_root(cls, root_folder: str) -> dict:
        candidate = cls._normalise_root(root_folder)
        try:
            os.makedirs(candidate, exist_ok=True)
            probe = os.path.join(
                candidate,
                f".archive_write_test_{os.getpid()}_{time.time_ns()}",
            )
            with open(probe, "xb") as stream:
                stream.write(b"ok")
                stream.flush()
                os.fsync(stream.fileno())
            os.remove(probe)
            usage = shutil.disk_usage(candidate)
        except OSError as exc:
            raise ValueError(f"Папка архива недоступна: {exc}") from exc
        return {
            "path": candidate,
            "writable": True,
            "free_bytes": int(usage.free),
            "free_mb": round(usage.free / (1024 * 1024), 1),
        }

    def can_reconfigure(self) -> bool:
        return not self._buffers and not self._archived and not os.path.exists(
            self.batch_folder
        )

    @classmethod
    def generate_batch_id(
        cls,
        root_folder: str,
        *,
        date_folder: str | None = None,
    ) -> str:
        """Create a date-stamped numeric ID without a textual prefix."""
        root = cls._normalise_root(root_folder)
        date_value = date_folder or datetime.now().strftime("%Y-%m-%d")
        date_parts = date_value.split("-")
        if len(date_parts) != 3 or not all(part.isdigit() for part in date_parts):
            raise ValueError("Недопустимая дата партии")
        date_key = "_".join(date_parts)
        existing_numbers = []
        for item in cls.list_batches(root):
            parts = item["batch_id"].split("_")
            if len(parts) == 4 and parts[1:] == date_parts and parts[0].isdigit():
                existing_numbers.append(int(parts[0]))
        number = max(existing_numbers, default=0) + 1
        while True:
            batch_id = f"{number:04d}_{date_key}"
            folder = os.path.join(root, date_value, batch_id)
            if not os.path.exists(folder) and not os.path.exists(folder + ".zip"):
                return batch_id
            number += 1

    @classmethod
    def list_batches(cls, root_folder: str) -> list[dict]:
        """Return discoverable unpacked batches and closed ZIP archives."""
        root = Path(cls._normalise_root(root_folder))
        batches = []
        if not root.is_dir():
            return batches
        for date_dir in root.iterdir():
            if not date_dir.is_dir():
                continue
            for folder in date_dir.iterdir():
                manifest_path = folder / "batch.json"
                if not folder.is_dir() or not manifest_path.is_file():
                    continue
                try:
                    with manifest_path.open(encoding="utf-8") as stream:
                        manifest = json.load(stream)
                except (OSError, ValueError):
                    continue
                if isinstance(manifest, dict):
                    batches.append(cls._batch_listing(
                        manifest, folder.name, str(folder),
                    ))
        for zip_path in root.rglob("*.zip"):
            try:
                with zipfile.ZipFile(zip_path) as archive:
                    manifest = json.loads(archive.read("batch.json"))
            except (OSError, KeyError, ValueError, zipfile.BadZipFile):
                continue
            if isinstance(manifest, dict):
                batches.append(cls._batch_listing(
                    manifest, zip_path.stem, str(zip_path), zipped=True,
                ))
        return sorted(
            batches, key=lambda item: item.get("updated_at", ""), reverse=True,
        )

    @staticmethod
    def operator_breakdown(parts, known_operators=(), fallback_operator=""):
        """Посчитать, сколько деталей провёл каждый оператор партии.

        ``parts`` — записи деталей (как в манифесте ``batch.json``); у каждой
        записи берётся ``operator``. Записи без оператора (старые манифесты)
        приписываются создателю партии ``fallback_operator``. Операторы из
        ``known_operators`` попадают в отчёт, даже если не провели деталей.
        Возвращается список словарей ``operator``/``parts``/``good``/``bad``/
        ``cleanup``, отсортированный по числу деталей (убывание).
        """
        totals = {}

        def bucket(name):
            label = " ".join(str(name or "").split())
            if not label:
                label = " ".join(str(fallback_operator or "").split()) or "—"
            return totals.setdefault(label.casefold(), {
                "operator": label,
                "parts": 0,
                "good": 0,
                "bad": 0,
                "cleanup": 0,
            })

        for name in known_operators:
            bucket(name)
        for part in parts or []:
            entry = bucket((part or {}).get("operator") or fallback_operator)
            entry["parts"] += 1
            category = str((part or {}).get("category") or "").lower()
            if category in ("good", "bad", "cleanup"):
                entry[category] += 1
        return sorted(
            totals.values(),
            key=lambda entry: (-entry["parts"], entry["operator"]),
        )

    @classmethod
    def _batch_listing(cls, manifest, batch_id, path, zipped=False):
        raw_operator = manifest.get("operator")
        operator = raw_operator if isinstance(raw_operator, str) else ""
        raw_creator = manifest.get("created_by")
        creator = (
            raw_creator
            if isinstance(raw_creator, str) and raw_creator
            else operator
        )
        raw_operators = manifest.get("operators")
        if isinstance(raw_operators, list):
            operators = [name for name in raw_operators if isinstance(name, str)]
        else:
            operators = [operator] if operator else []
        known = list(operators)
        if creator:
            known.append(creator)

        raw_counts = manifest.get("counts")
        counts = raw_counts if isinstance(raw_counts, dict) else {}
        normalized_counts = {}
        for key in ("total", "good", "bad", "cleanup"):
            try:
                value = int(counts.get(key, 0) or 0)
            except (TypeError, ValueError, OverflowError):
                value = 0
            normalized_counts[key] = max(0, value)

        raw_parts = manifest.get("parts")
        parts = (
            [part for part in raw_parts if isinstance(part, dict)]
            if isinstance(raw_parts, list)
            else []
        )
        return {
            "batch_id": str(manifest.get("batch_id") or batch_id),
            "date": manifest.get("date", ""),
            "started_at": manifest.get("started_at", ""),
            "updated_at": manifest.get("updated_at", ""),
            "status": "CLOSED" if zipped else str(
                manifest.get("status") or "OPEN"
            ).upper(),
            "counts": normalized_counts,
            "operator": operator,
            "created_by": creator,
            "operators": operators,
            "returned": bool(manifest.get("returned")),
            "operator_stats": cls.operator_breakdown(
                parts, known, creator,
            ),
            "path": path,
            "zipped": zipped,
        }

    @classmethod
    def resume(cls, root_folder: str, batch_id: str) -> "PartArchive":
        """Restore an unpacked OPEN batch and continue its part numbering."""
        safe_id = cls.validate_batch_id(batch_id)
        root = cls._normalise_root(root_folder)
        candidates = [
            Path(root) / date_dir / safe_id
            for date_dir in os.listdir(root)
            if os.path.isdir(os.path.join(root, date_dir))
        ] if os.path.isdir(root) else []
        folder = next((path for path in candidates if path.is_dir()), None)
        if folder is None:
            raise ValueError("Открытая партия не найдена")
        manifest_path = folder / "batch.json"
        try:
            with manifest_path.open(encoding="utf-8") as stream:
                manifest = json.load(stream)
        except (OSError, ValueError) as exc:
            raise ValueError("Не удалось прочитать манифест партии") from exc
        if not isinstance(manifest, dict):
            raise ValueError("Не удалось прочитать манифест партии")
        if str(manifest.get("status", "OPEN")).upper() != "OPEN":
            raise ValueError("Можно продолжить только открытую партию")
        obj = cls(
            root, safe_id, manifest.get("operator"),
            date_folder=folder.parent.name,
        )
        obj.batch_started_at = manifest.get("started_at") or obj.batch_started_at
        obj.returned = bool(manifest.get("returned"))
        raw_creator = manifest.get("created_by") or manifest.get("operator")
        obj.created_by = raw_creator if isinstance(raw_creator, str) else ""
        raw_operators = manifest.get("operators")
        obj.operators = (
            [name for name in raw_operators if isinstance(name, str)]
            if isinstance(raw_operators, list)
            else []
        )
        if obj.operator and obj.operator not in obj.operators:
            obj.operators.append(obj.operator)
        legacy_meta_paths = list(folder.glob("**/part_*/meta.json"))
        legacy_meta_by_id = {}
        for meta_path in legacy_meta_paths:
            try:
                with meta_path.open(encoding="utf-8") as stream:
                    legacy_meta = json.load(stream)
            except (OSError, ValueError):
                continue
            if not isinstance(legacy_meta, dict):
                continue
            try:
                part_id = int(
                    legacy_meta.get("part_id")
                    or meta_path.parent.name.removeprefix("part_")
                )
            except (TypeError, ValueError):
                continue
            if part_id < 1:
                continue
            legacy_meta_by_id[part_id] = legacy_meta

        # The unified manifest is authoritative for new archives. Older OPEN
        # batches still have one meta.json per detail, so merge those fields
        # into their batch.json record before removing the legacy files.
        manifest_parts = manifest.get("parts")
        if not isinstance(manifest_parts, list):
            manifest_parts = []
        part_records = {}
        for record in manifest_parts:
            if not isinstance(record, dict):
                continue
            try:
                part_id = int(record.get("part_id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if part_id < 1:
                continue
            merged = dict(legacy_meta_by_id.get(part_id, {}))
            merged.update(record)
            part_records[part_id] = merged
        for part_id, legacy_meta in legacy_meta_by_id.items():
            part_records.setdefault(part_id, dict(legacy_meta))

        obj._batch_parts = []
        for part_id, part_meta in sorted(part_records.items()):
            category = cls.normalise_category(part_meta.get("category", "BAD"))
            raw_folder = str(part_meta.get("folder") or "")
            if raw_folder and os.path.isabs(raw_folder):
                relative = os.path.relpath(raw_folder, folder)
            else:
                relative = raw_folder
            relative = str(relative or "").replace("\\", "/").strip("/")
            if (
                not relative or relative == "." or relative == ".."
                or relative.startswith("../")
            ):
                relative = f"{category}/part_{part_id:04d}"
            part_folder = os.path.abspath(os.path.join(
                str(folder), *relative.split("/"),
            ))
            batch_root = os.path.abspath(folder)
            try:
                contained = os.path.commonpath((batch_root, part_folder)) == batch_root
            except ValueError:
                contained = False
            if not contained:
                relative = f"{category}/part_{part_id:04d}"
                part_folder = os.path.join(batch_root, *relative.split("/"))

            raw_roles = part_meta.get("roles")
            roles = (
                [role for role in raw_roles if isinstance(role, str)]
                if isinstance(raw_roles, list)
                else []
            )
            metadata = dict(part_meta)
            metadata.update({
                "schema_version": cls.SCHEMA_VERSION,
                "part_id": part_id,
                "batch_id": safe_id,
                "date": metadata.get("date") or manifest.get("date", ""),
                "category": category,
                "category_label": metadata.get("category_label")
                or cls.CATEGORY_LABELS[category],
                "requested_category": metadata.get("requested_category")
                or category,
                "decision": metadata.get("decision", ""),
                "defects": metadata.get("defects") or [],
                "roles": roles,
                "folder": part_folder.replace("\\", "/"),
            })
            metadata.setdefault("operator", obj.operator)
            metadata.setdefault("time", "")
            item = {
                "part_id": part_id,
                "category": category,
                "decision": metadata["decision"],
                "operator": metadata.get("operator", ""),
                "folder": part_folder,
                "relative_folder": relative,
                "roles": roles,
                "time": metadata["time"],
                "meta": metadata,
            }
            obj._batch_parts.append(item)
        obj._batch_parts_revision = len(obj._batch_parts)
        obj._archived = list(obj._batch_parts)
        obj._parts_by_id = {
            item["part_id"]: item for item in obj._archived
        }
        # Счётчики партии накопительные: в манифесте они хранятся даже
        # после удаления изображений старших корпусов по лимиту retention.
        counts = {"total": 0, "good": 0, "bad": 0, "cleanup": 0}
        raw_counts = manifest.get("counts")
        stored_counts = raw_counts if isinstance(raw_counts, dict) else {}
        for key in counts:
            value = stored_counts.get(key)
            if (
                isinstance(value, int) and not isinstance(value, bool)
                and value >= 0
            ):
                counts[key] = value
        if counts["total"] <= 0:
            # Старый манифест без счётчиков: пересчитать из метаданных деталей.
            for item in obj._batch_parts:
                counts["total"] += 1
                counts[item["category"].lower()] += 1
        obj._batch_stats = counts
        obj.next_part_id = max(
            (item["part_id"] for item in obj._batch_parts), default=0,
        ) + 1
        obj._prune_retained_parts()
        obj._save_batch_manifest(status="OPEN")
        obj._strip_legacy_part_metadata()
        return obj

    def close_batch(self, sender=None) -> str | None:
        """Сжать партию, затем отдать её ``batch.json`` аналитику.

        Порядок фиксирован: ``CLOSED``-манифест -> ZIP -> отправка.
        Отправка до сжатия недопустима: если ZIP записать не удалось,
        партия остаётся ``OPEN`` и будет продолжена, а у аналитика уже
        лежал бы ``CLOSED``-манифест с неполными данными. ``sender``
        получает путь к готовому ZIP (или к папке, если сжатия не было).
        """
        with self._lock:
            if self._buffers:
                raise RuntimeError("Дождитесь окончания обработки деталей")
            if not os.path.isdir(self.batch_folder):
                self.status = "CLOSED"
                return None
            if self.is_empty():
                shutil.rmtree(self.batch_folder, ignore_errors=True)
                self.status = "CLOSED"
                return None
            result = self.compress()
            if result:
                self.status = "CLOSED"
        if result and sender is not None:
            # Отправка может ждать сетевой диск: лок уже отпущен, чтобы
            # не блокировать поток цикла и опрос статуса в UI.
            sender(result)
        return result

    def set_operator(self, operator: str) -> str:
        """Установить ФИО оператора для текущей партии (до начала записи)."""
        if not self.can_reconfigure():
            raise RuntimeError(
                "Оператора можно менять только до начала текущей партии"
            )
        cleaned = normalise_operator_fio(operator)
        with self._lock:
            self.operator = cleaned
            self.created_by = cleaned
            if cleaned and cleaned not in self.operators:
                self.operators.append(cleaned)
        return cleaned

    def set_returned(self, returned: bool) -> bool:
        """Пометить партию возвращённой (галочка «партию возвращали»).

        Признак остаётся в ``batch.json`` открытой партии и уезжает
        аналитику вместе с манифестом при закрытии.
        """
        if str(self.status or "OPEN").upper() != "OPEN":
            raise RuntimeError("Пометить можно только открытую партию")
        with self._lock:
            self.returned = bool(returned)
            self._save_batch_manifest(status="OPEN")
            return self.returned

    def reconfigure(self, *, root_folder) -> dict:
        """Изменить папку до начала партии и применить её сразу."""
        if not self.can_reconfigure():
            raise RuntimeError(
                "Папку архива можно менять только до начала партии"
            )
        with self._lock:
            self.root_folder = self.validate_root(root_folder)["path"]
            self.stats = self._load_stats()
        return self.get_settings()

    def get_settings(self, validate: bool = True) -> dict:
        validation = None
        if validate:
            try:
                validation = self.validate_root(self.root_folder)
            except ValueError as exc:
                validation = {
                    "path": self.root_folder,
                    "writable": False,
                    "error": str(exc),
                }
        # Снимок состояния под локом, проверка папки -- до него: запись
        # пробного файла не должна останавливать поток цикла.
        with self._lock:
            return {
                "root_path": self.root_folder,
                "batch_id": self.batch_id,
                "batch_folder": self.batch_folder,
                "operator": self.operator,
                "batch_stats": dict(self._batch_stats),
                "retained_parts": self.retained_parts,
                "editable": self.can_reconfigure(),
                "validation": validation,
            }

    # ---------- public API ----------

    def store_frames(
        self,
        part_id: int,
        raw_frames: dict,
        annotated_frames: dict,
        raw_overlay_frames: dict | None = None,
    ):
        """Сохранить кадры стадии в буфер (JPEG-bytes)."""
        with self._lock:
            buf = self._buffers.setdefault(part_id, {})

            for role, frame in (raw_frames or {}).items():
                buf.setdefault(role, {})["raw"] = self._encode_image(frame)

            for role, frame in (annotated_frames or {}).items():
                buf.setdefault(role, {})["debug"] = self._encode_image(frame)

            for role, frame in (raw_overlay_frames or {}).items():
                buf.setdefault(role, {})["raw_overlay"] = (
                    self._encode_image(frame)
                )

    def finalize(
        self,
        part_id: int,
        category: str,
        decision: str,
        defects: list,
        step: int,
        extra: dict | None = None,
    ) -> str | None:
        """Записать кадры детали и добавить полные метаданные в batch.json."""
        with self._lock:
            return self._finalize_locked(
                part_id, category, decision, defects, step, extra,
            )

    def _finalize_locked(
        self,
        part_id: int,
        category: str,
        decision: str,
        defects: list,
        step: int,
        extra: dict | None = None,
    ) -> str | None:
        requested_category = str(category or "").upper()
        stored_category = self.normalise_category(requested_category)
        folder_name = f"part_{part_id:04d}"
        folder_path = os.path.join(
            self.batch_folder, self.CATEGORY_DIRS[stored_category], folder_name,
        )
        os.makedirs(folder_path, exist_ok=True)

        roles_saved = []
        buf = self._buffers.get(part_id, {})
        for role, frames in buf.items():
            for kind, filename in (
                ("raw", f"{role}.jpg"),
                ("raw_overlay", f"{role}_raw.jpg"),
                ("debug", f"{role}_debug.jpg"),
            ):
                content = frames.get(kind)
                if content is not None:
                    self._save_image(content, os.path.join(folder_path, filename))
            roles_saved.append(role)

        now = datetime.now()
        meta = {
            "schema_version": self.SCHEMA_VERSION,
            "part_id": part_id,
            "batch_id": self.batch_id,
            "operator": self.operator,
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "timestamp": time.time(),
            "step": step,
            "category": stored_category,
            "category_label": self.CATEGORY_LABELS[stored_category],
            "requested_category": requested_category,
            "decision": decision,
            "defects": defects,
            "roles": roles_saved,
            "folder": folder_path.replace("\\", "/"),
        }
        if extra:
            meta.update(extra)

        relative_folder = os.path.relpath(
            folder_path, self.batch_folder,
        ).replace("\\", "/")
        item = {
            "part_id": part_id,
            "category": stored_category,
            "decision": decision,
            "operator": self.operator,
            "folder": folder_path.replace("\\", "/"),
            "relative_folder": relative_folder,
            "roles": roles_saved,
            "time": now.strftime("%H:%M:%S"),
            "meta": meta,
        }
        category_key = {
            "GOOD": "good", "BAD": "bad", "CLEANUP": "cleanup",
        }[stored_category]

        # Снимок состояния до мутации: если манифест записать не удалось,
        # партия и накопительная статистика откатываются к нему. Иначе
        # счётчики в памяти и stats.json опережали бы batch.json -- деталь
        # «терялась» молча, а партия расходилась со статистикой.
        before = self._state_snapshot()
        previous_stats = dict(self.stats)

        self._buffers.pop(part_id, None)
        self._archived.append(item)
        self._batch_parts.append(dict(item))
        self._parts_by_id.setdefault(part_id, item)
        self._batch_parts_revision += 1
        self.next_part_id = max(self.next_part_id, int(part_id) + 1)

        self.stats["total"] = int(self.stats.get("total") or 0) + 1
        self.stats[category_key] = int(self.stats.get(category_key) or 0) + 1
        self._batch_stats["total"] += 1
        self._batch_stats[category_key] += 1

        try:
            self._save_stats()
            self._prune_retained_parts()
            self._save_batch_manifest()
        except Exception:
            self._rollback_finalize(
                part_id, folder_path, before, previous_stats, buf,
            )
            raise

        print(
            f"[ARCHIVE] Деталь #{part_id} -> {folder_path} "
            f"({len(roles_saved)} ролей)"
        )
        return folder_path

    def _state_snapshot(self) -> dict:
        """Копия изменяемого состояния партии для отката неудачной записи."""
        return {
            "archived": list(self._archived),
            "batch_parts": list(self._batch_parts),
            "parts_by_id": dict(self._parts_by_id),
            "revision": self._batch_parts_revision,
            "next_part_id": self.next_part_id,
            "batch_stats": dict(self._batch_stats),
        }

    def _rollback_finalize(
        self,
        part_id: int,
        folder_path: str,
        before: dict,
        previous_stats: dict,
        buffer: dict,
    ) -> None:
        """Вернуть партию в состояние до неудачной записи детали.

        Метаданные, счётчики и кадры не должны расходиться: откатываем
        состояние в памяти, накопительную статистику, удаляем папку
        кадров и возвращаем буфер, чтобы деталь можно было записать снова.
        """
        self._archived = before["archived"]
        self._batch_parts = before["batch_parts"]
        self._parts_by_id = before["parts_by_id"]
        self._batch_parts_revision = before["revision"]
        self.next_part_id = before["next_part_id"]
        self._batch_stats = before["batch_stats"]
        self.stats = previous_stats
        if buffer:
            self._buffers[part_id] = buffer
        with contextlib.suppress(OSError):
            shutil.rmtree(folder_path, ignore_errors=True)
        with contextlib.suppress(Exception):
            self._operator_stats_cache_key = None
            self._save_stats()
        print(
            f"[ARCHIVE] Деталь #{part_id} не записана: "
            "партия и статистика откачены"
        )

    def _prune_retained_parts(self) -> list[int]:
        """Удалить изображения корпусов, вышедших из последних ``retained_parts``.

        В открытой партии изображения остаются только для последних деталей.
        Записи всех деталей сохраняются в едином ``batch.json``.

        Возвращает список ID корпусов, для которых удалены изображения.
        """
        with self._lock:
            return self._prune_retained_parts_locked()

    def _prune_retained_parts_locked(self) -> list[int]:
        ordered = sorted(
            self._archived, key=lambda item: int(item["part_id"]),
        )
        if len(ordered) <= self.retained_parts:
            return []
        keep_ids = {int(item["part_id"]) for item in ordered[-self.retained_parts:]}
        removed = []
        for item in ordered:
            part_id = int(item["part_id"])
            if part_id in keep_ids:
                continue
            folder = item.get("folder") or ""
            if folder:
                self._remove_images(folder)
            removed.append(part_id)
        if removed:
            print(f"[ARCHIVE] Изображения старых корпусов удалены: {removed}")
        return removed

    @staticmethod
    def _remove_images(folder: str) -> int:
        """Удалить изображения корпуса; метаданные находятся в batch.json.

        Возвращает количество удалённых изображений.
        """
        try:
            with os.scandir(folder) as entries:
                names = [
                    entry.name for entry in entries
                    if entry.is_file(follow_symlinks=False)
                ]
        except OSError:
            return 0
        removed = 0
        for name in names:
            if not name.lower().endswith(
                (".jpg", ".jpeg", ".png", ".bmp", ".webp"),
            ):
                continue
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, name))
                removed += 1
        return removed

    def _strip_batch_images(self) -> int:
        """Удалить все кадры партии перед упаковкой.

        Все данные о деталях уже записаны в единственный ``batch.json``.
        Закрытый ZIP будет содержать только этот файл.

        Возвращает количество удалённых изображений.
        """
        total = 0
        folders = 0
        for root, _dirs, _files in os.walk(self.batch_folder):
            removed = self._remove_images(root)
            if removed:
                folders += 1
                total += removed
        if total:
            print(
                f"[ARCHIVE] Изображения удалены перед упаковкой: "
                f"{total} файлов в {folders} папках корпусов"
            )
        return total

    def _strip_legacy_part_metadata(self) -> None:
        """Удалить оставшиеся per-part meta.json после объединения в batch.json."""
        for meta_path in Path(self.batch_folder).glob("**/part_*/meta.json"):
            with contextlib.suppress(OSError):
                meta_path.unlink()

    def get_part_info(self, part_id: int) -> dict | None:
        with self._lock:
            return self._parts_by_id.get(part_id)

    def get_part_images(self, part_id: int) -> dict:
        info = self.get_part_info(part_id)
        if not info:
            return {}
        folder = info["folder"]
        result = {}
        for role in info.get("roles", []):
            entry = {}
            for kind, filename in (
                ("raw", f"{role}.jpg"),
                ("raw_overlay", f"{role}_raw.jpg"),
                ("debug", f"{role}_debug.jpg"),
            ):
                path = os.path.join(folder, filename)
                if os.path.exists(path):
                    entry[kind] = path
            if entry:
                result[role] = entry
        return result

    # ---------- статистика и манифест ----------

    def operator_stats(self) -> list:
        """Вклад каждого оператора в текущую партию (по записям деталей)."""
        with self._lock:
            known = tuple(self.operators)
            if self.created_by:
                known += (self.created_by,)
            cache_key = (
                self._batch_parts_revision,
                known,
                self.created_by,
            )
            if cache_key != self._operator_stats_cache_key:
                self._operator_stats_cache = self.operator_breakdown(
                    self._batch_parts, known, self.created_by,
                )
                self._operator_stats_cache_key = cache_key
            return [dict(entry) for entry in self._operator_stats_cache or []]

    def _load_stats(self) -> dict:
        stats = {"total": 0, "good": 0, "bad": 0, "cleanup": 0}
        path = os.path.join(self.root_folder, self.STATS_FILE)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return stats
        if not isinstance(data, dict):
            return stats
        for key in stats:
            value = data.get(key)
            if isinstance(value, int) and value >= 0:
                stats[key] = value
        return stats

    def _save_stats(self):
        with self._lock:
            self._write_json(
                os.path.join(self.root_folder, self.STATS_FILE), self.stats,
            )

    def _save_batch_manifest(self, status: str = "OPEN"):
        with self._lock:
            self._save_batch_manifest_locked(status)

    def _save_batch_manifest_locked(self, status: str = "OPEN"):
        os.makedirs(self.batch_folder, exist_ok=True)
        manifest = {
            "schema_version": self.SCHEMA_VERSION,
            "batch_id": self.batch_id,
            "date": self.date_folder,
            "started_at": self.batch_started_at,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "status": status,
            "operator": self.operator,
            "created_by": self.created_by,
            "operators": list(self.operators),
            "returned": bool(self.returned),
            "root_path": self.root_folder,
            "counts": dict(self._batch_stats),
            "parts": [
                {
                    **dict(item.get("meta") or {}),
                    "schema_version": self.SCHEMA_VERSION,
                    "part_id": item["part_id"],
                    "batch_id": self.batch_id,
                    "category": item["category"],
                    "decision": item["decision"],
                    "operator": item.get("operator", ""),
                    "folder": item["relative_folder"],
                    "roles": list(item.get("roles") or []),
                    "time": item["time"],
                }
                for item in self._batch_parts
            ],
        }
        self._write_json(os.path.join(self.batch_folder, "batch.json"), manifest)

    def is_empty(self) -> bool:
        """Партия без единой детали: её не сжимают и не отправляют."""
        return int(self._batch_stats.get("total") or 0) <= 0

    def close_manifest(self) -> None:
        """Дописать финальный ``batch.json`` со статусом ``CLOSED``.

        Вызывается при завершении программы до отправки манифеста
        аналитику и до сжатия партии: аналитик должен получить закрытую
        партию, а не промежуточный ``OPEN``-манифест. Пустая партия (без
        единой детали) манифеста не создаёт: нечего отправлять и сжимать.
        """
        with self._lock:
            if self.is_empty():
                # Пустая партия не должна уехать аналитику ни через
                # shutdown, ни через обход архива при следующем старте.
                return
            manifest_path = os.path.join(self.batch_folder, "batch.json")
            if not os.path.exists(manifest_path):
                return
            self._save_batch_manifest(status="CLOSED")

    def discard_if_empty(self) -> bool:
        """Удалить папку пустой партии. Возвращает ``True``, если удалили."""
        with self._lock:
            if not self.is_empty():
                return False
            if not os.path.isdir(self.batch_folder):
                self.status = "CLOSED"
                return False
            shutil.rmtree(self.batch_folder, ignore_errors=True)
            self.status = "CLOSED"
            return True

    # ---------- сжатие ----------

    def compress(self) -> str | None:
        """Упаковать только ``batch.json`` и удалить папку после проверки CRC.

        Исходная папка остаётся нетронутой до успешной установки ZIP, поэтому
        сбой упаковки не удаляет кадры открытой партии.
        """
        with self._lock:
            return self._compress_locked()

    def _compress_locked(self) -> str | None:
        batch_folder = self.batch_folder
        if not os.path.isdir(batch_folder):
            return None
        with os.scandir(batch_folder) as entries:
            if not any(entries):
                return None
        if self.is_empty():
            # Партия без деталей: ZIP аналитику не нужен, папку убираем.
            shutil.rmtree(batch_folder, ignore_errors=True)
            self.status = "CLOSED"
            print("[ARCHIVE] Пустая партия удалена без сжатия")
            return None

        zip_path = batch_folder + ".zip"
        temp_zip = zip_path + ".tmp"
        try:
            # Пишем ZIP только из официального манифеста, а исходную папку
            # (в том числе изображения последних деталей) не трогаем до тех
            # пор, пока архив не записан и не прошёл проверку CRC.
            self._save_batch_manifest(status="CLOSED")
            manifest_path = os.path.join(batch_folder, "batch.json")
            with zipfile.ZipFile(
                temp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6,
            ) as zf:
                zf.write(manifest_path, "batch.json")
            with zipfile.ZipFile(temp_zip, "r") as archive:
                bad = archive.testzip()
                if bad is not None:
                    raise RuntimeError(f"ZIP CRC failed: {bad}")
            os.replace(temp_zip, zip_path)
        except Exception as exc:
            print(f"[ARCHIVE] Ошибка сжатия: {exc}")
            if os.path.exists(temp_zip):
                with contextlib.suppress(OSError):
                    os.remove(temp_zip)
            # Сбой упаковки не должен делать партию невозобновляемой или
            # удалять сохранённые кадры: оставляем её открытой для повтора.
            self.status = "OPEN"
            with contextlib.suppress(Exception):
                self._save_batch_manifest(status="OPEN")
            return None

        self.status = "CLOSED"
        # Папка удаляется только после полной записи ZIP, проверки CRC и
        # атомарной установки итогового файла.
        try:
            shutil.rmtree(batch_folder)
        except OSError as exc:
            print(f"[ARCHIVE] ZIP создан, но папка не удалена: {exc}")
        return zip_path

    # ---------- внутреннее ----------

    def _encode_image(self, frame) -> bytes:
        try:
            ok, encoded = cv2.imencode(
                ".jpg",
                frame,
                [cv2.IMWRITE_JPEG_QUALITY, self.JPEG_QUALITY],
            )
        except Exception as exc:
            raise RuntimeError(f"Ошибка JPEG-кодирования: {exc}") from exc
        if not ok or encoded is None:
            raise RuntimeError("cv2.imencode вернул ошибку")
        return encoded.tobytes()

    @staticmethod
    def _temp_path(path: str) -> str:
        """Уникальное имя временного файла рядом с целевым.

        Общее ``<файл>.tmp`` не годится: два потока (цикл и UI) писали бы
        один и тот же временный файл, и ``os.replace`` падал бы с
        FileNotFoundError, а читатель мог увидеть чужую половину записи.
        """
        directory, name = os.path.split(path)
        handle, temp_path = tempfile.mkstemp(
            prefix=name + ".", suffix=".tmp", dir=directory or ".",
        )
        os.close(handle)
        return temp_path

    @classmethod
    def _save_image(cls, content: bytes, path: str):
        temp_path = cls._temp_path(path)
        try:
            with open(temp_path, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
        except Exception:
            if os.path.exists(temp_path):
                with contextlib.suppress(OSError):
                    os.remove(temp_path)
            raise

    @classmethod
    def _write_json(cls, path: str, payload):
        temp_path = cls._temp_path(path)
        try:
            with open(temp_path, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
        except Exception:
            with contextlib.suppress(OSError):
                os.remove(temp_path)
            raise

    @staticmethod
    def validate_batch_id(name: str) -> str:
        value = str(name or "").strip()
        allowed = all(character.isalnum() or character in "._-" for character in value)
        device_names = {
            "CON", "PRN", "AUX", "NUL",
            *(f"COM{index}" for index in range(1, 10)),
            *(f"LPT{index}" for index in range(1, 10)),
        }
        reserved = value.split(".", 1)[0].upper() in device_names
        if (
            len(value) > 50 or not value[:1].isalnum() or not allowed
            or value.endswith(".") or reserved
        ):
            raise ValueError(
                "ID партии: буквы, цифры, точка, дефис или подчёркивание"
            )
        return value

    @staticmethod
    def _safe_name(name: str) -> str:
        if not name:
            return "none"
        return (
            str(name).replace("/", "_").replace("\\", "_")
            .replace(" ", "_").replace(":", "_")[:50]
        )

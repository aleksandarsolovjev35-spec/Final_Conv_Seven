"""Отправка манифестов партий (batch.json) на ПК аналитика.

Схема доставки::

    архив партии ──> локальная очередь ──> сетевой диск Z:
                     Protocols\\json         <партия>\\batch.json

1. Партия сначала финализируется (``batch.json`` со статусом ``CLOSED``,
   затем ZIP), и только после этого ``batch.json`` копируется в локальную
   очередь -- даже если ПК аналитика выключен. Незакрытую партию
   публиковать нельзя: если сжатие сорвалось, партия остаётся ``OPEN`` и
   продолжится, а аналитик не должен видеть по ней ``CLOSED``-манифест.
2. Если сетевой диск доступен, файлы уезжают на него в папку партии.
3. При каждом старте программы очередь догружается
   (:func:`sync_local_queue`), поэтому партии не теряются, сколько бы
   времени ПК аналитика ни был недоступен.

Манифест читается как из распакованной папки партии, так и из
``<партия>.zip``: после успешного сжатия папки уже нет, и публикуется
именно тот ``batch.json``, который лежит в готовом архиве.

Все копирования атомарны (временный файл + ``os.replace``): обрыв связи
не оставляет на ПК аналитика битый ``batch.json``.

Функции принимают пути аргументами; константы ниже -- production-значения
по умолчанию. В shutdown корень архива передаётся явно из
``archive_config.json`` (``PartArchive.root_folder``), а не дублируется
жёстко заданным путём.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import zipfile
from pathlib import Path


# Корень архива партий по умолчанию. Используется только при ручном
# запуске модуля: shutdown передаёт фактический корень из конфигурации.
BATCHES_ROOT = Path(r"C:\Users\user\Desktop\conveyor_three\archive")

# Имя JSON-манифеста партии, который нужно отправлять.
TARGET_JSON_NAME = "batch.json"

# Локальная папка-очередь: переживает выключенный ПК аналитика.
# Для Windows сохраняем прежнее место; POSIX получает каталог пользователя,
# чтобы путь вида C:\\... не создавал папку в корне репозитория.
LEGACY_LOCAL_QUEUE_DIR = Path(r"C:\Users\User\Desktop\Protocols\json")


def _default_local_queue_dir(
    *,
    platform: str | None = None,
    environ: dict[str, str] | None = None,
    home: Path | str | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    configured = str(env.get("CONVEYOR_JSON_QUEUE_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()

    if (platform or os.name) == "nt":
        return LEGACY_LOCAL_QUEUE_DIR

    home_dir = Path(home).expanduser() if home is not None else Path.home()
    data_home = Path(
        env.get("XDG_DATA_HOME") or (home_dir / ".local" / "share")
    ).expanduser()
    if not data_home.is_absolute():
        data_home = home_dir / data_home
    return data_home / "conveyor_three" / "Protocols" / "json"


LOCAL_QUEUE_DIR = _default_local_queue_dir()

# Сетевой диск ПК аналитика.
REMOTE_ROOT = Path("Z:/")


def _queue_dir(queue_dir=None) -> Path:
    """Активная папка очереди: константа модуля читается при вызове.

    Значения по умолчанию, вычисленные на импорте, ломают подмену
    ``LOCAL_QUEUE_DIR`` (в том числе в тестах и при смене политики пути).
    """
    return LOCAL_QUEUE_DIR if queue_dir is None else Path(queue_dir)


def _remote_root(remote_root=None) -> Path:
    return REMOTE_ROOT if remote_root is None else Path(remote_root)


def is_remote_available(remote_root=None) -> bool:
    """Проверяет, доступен ли сетевой диск Z:."""
    try:
        root = _remote_root(remote_root)
        return root.exists() and root.is_dir()
    except OSError:
        return False


def batch_dir_of(path) -> Path:
    """Путь папки партии: принимает и папку, и ``<партия>.zip``."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        return path.with_suffix("")
    return path


def batch_zip_path(batch_dir) -> Path:
    """Путь к ZIP-архиву распакованной папки партии."""
    batch_dir = Path(batch_dir)
    return batch_dir.with_name(batch_dir.name + ".zip")


def read_manifest(batch_dir):
    """Прочитать ``batch.json`` партии: из папки или из готового ZIP.

    После успешного сжатия папка партии удалена, и единственный источник
    манифеста -- ``<партия>.zip``. Возвращает ``dict`` или ``None``, если
    манифеста нет или он повреждён.
    """
    batch_dir = batch_dir_of(batch_dir)
    folder_manifest = batch_dir / TARGET_JSON_NAME
    if folder_manifest.is_file():
        try:
            with folder_manifest.open(encoding="utf-8") as stream:
                manifest = json.load(stream)
        except (OSError, ValueError):
            return None
        return manifest if isinstance(manifest, dict) else None
    zip_path = batch_zip_path(batch_dir)
    if not zip_path.is_file():
        return None
    try:
        with zipfile.ZipFile(zip_path) as archive:
            manifest = json.loads(archive.read(TARGET_JSON_NAME))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None
    return manifest if isinstance(manifest, dict) else None


def is_publishable(manifest) -> bool:
    """Публиковать можно только закрытый непустой манифест.

    Незакрытая партия ещё может измениться: если сжатие сорвалось, она
    остаётся ``OPEN`` и будет продолжена. Публикация её ``CLOSED``-копии
    дала бы аналитику закрытую партию, которой на линии нет. Пустая
    партия (``counts.total == 0``) аналитику не нужна.
    """
    if not isinstance(manifest, dict):
        return False
    if str(manifest.get("status", "OPEN")).upper() != "CLOSED":
        return False
    # Пустая партия (без единой детали) аналитику не нужна.
    raw_counts = manifest.get("counts")
    counts = raw_counts if isinstance(raw_counts, dict) else {}
    try:
        total = int(counts.get("total") or 0)
    except (TypeError, ValueError, OverflowError):
        total = 0
    return total > 0


def copy_json_to_local_queue(
    batch_dir,
    json_path,
    queue_dir: Path | str | None = None,
    *,
    manifest=None,
) -> Path | None:
    """Копирует ``batch.json`` закрытой партии в локальную очередь.

    В очереди создаётся папка с именем партии. Копия пишется атомарно,
    а имя выбирается так, чтобы не затереть чужую партию с тем же
    ``batch_id``: ID уникален только внутри корня архива, поэтому две
    линии за одну дату могут дать одинаковое имя. Свою же партию
    (тот же корень архива) очередь обновляет на месте, чужая получает
    суффикс.

    Незакрытая партия (``OPEN``) в очередь не попадает: она ещё
    изменится, а аналитик не должен получать по ней ``CLOSED``.
    Возвращает путь к копии или ``None``, если копировать нечего.
    """
    batch_dir = batch_dir_of(batch_dir)
    json_path = Path(json_path)
    queue_dir = _queue_dir(queue_dir)
    if manifest is None:
        manifest = read_manifest(batch_dir)
        if manifest is None:
            try:
                with json_path.open(encoding="utf-8") as stream:
                    manifest = json.load(stream)
            except (OSError, ValueError):
                manifest = None
    if not is_publishable(manifest):
        print(
            "[JSON] Партия не закрыта, в очередь не ставим: "
            f"{batch_dir.name}"
        )
        return None
    try:
        local_json_path = queue_slot_for(
            batch_dir, queue_dir, manifest=manifest,
        )
        _atomic_copy(json_path, local_json_path)
        print(f"[JSON] Сохранено в локальную очередь: {local_json_path}")
        return local_json_path
    except Exception as exc:
        print(f"[JSON] Ошибка копирования в локальную очередь: {exc}")
        return None


def batch_identity(manifest) -> str:
    """Устойчивая идентичность партии: корень архива + ID.

    ``batch_id`` уникален только внутри своего корня, поэтому двух
    одинаковых ID из разных архивов достаточно, чтобы различать партии
    в общей очереди и на сетевом диске.
    """
    if not isinstance(manifest, dict):
        return ""
    root = str(manifest.get("root_path") or "").strip()
    batch_id = str(manifest.get("batch_id") or "").strip()
    if not batch_id:
        return ""
    if not root:
        return batch_id
    normalised = root.replace("\\", "/").rstrip("/")
    if len(normalised) >= 2 and normalised[1] == ":":
        normalised = normalised.lower()
    return f"{normalised}|{batch_id}"


def _published_identity(directory) -> str:
    """Идентичность партии, уже лежащей в очереди/на шаре, или ``""``."""
    manifest = read_manifest(Path(directory))
    return batch_identity(manifest)


def queue_slot_for(
    batch_dir,
    queue_dir: Path | str,
    *,
    manifest=None,
) -> Path:
    """Папка очереди для партии: своя обновляется, чужая не затирается.

    Basename папки партии в архиве -- ``<batch_id>``. Если такой слот в
    очереди уже занят другой партией (другой ``root_path`` при том же
    ID), добавляется суффикс, чтобы обе партии дошли до аналитика.
    """
    batch_dir = batch_dir_of(batch_dir)
    if manifest is None:
        manifest = read_manifest(batch_dir)
    slot_name = batch_dir.name
    identity = batch_identity(manifest)
    root = Path(queue_dir)
    candidate = root / slot_name
    if not read_manifest(candidate):
        return candidate / TARGET_JSON_NAME
    if not identity or _published_identity(candidate) == identity:
        # Свой слот (или манифест без идентичности): обновляем на месте.
        return candidate / TARGET_JSON_NAME
    index = 2
    while True:
        candidate = root / f"{slot_name}~{index}"
        if (
            not read_manifest(candidate)
            or _published_identity(candidate) == identity
        ):
            return candidate / TARGET_JSON_NAME
        index += 1


def _remote_slot_for(
    queue_json_path: Path,
    remote_root: Path | str,
) -> Path:
    """Папка партии на ПК аналитика: чужой ``batch_id`` не перезаписываем."""
    queue_json_path = Path(queue_json_path)
    slot_name = queue_json_path.parent.name
    remote_root = Path(remote_root)
    local_manifest = read_manifest(queue_json_path.parent)
    local_identity = batch_identity(local_manifest)
    candidate = remote_root / slot_name
    if not read_manifest(candidate):
        return candidate / TARGET_JSON_NAME
    if (
        not local_identity
        or _published_identity(candidate) == local_identity
    ):
        return candidate / TARGET_JSON_NAME
    index = 2
    while True:
        candidate = remote_root / f"{slot_name}~{index}"
        if not read_manifest(candidate):
            return candidate / TARGET_JSON_NAME
        if _published_identity(candidate) == local_identity:
            return candidate / TARGET_JSON_NAME
        index += 1


def send_json_to_analytics(
    local_json_path,
    remote_root: Path | str | None = None,
) -> bool:
    """Отправляет ``batch.json`` из очереди на ПК аналитика.

    На ПК аналитика создаётся папка партии. Возвращает ``True`` только
    при успешной доставке; при недоступном диске файл остаётся в очереди
    и уйдёт при следующем запуске программы.
    """
    local_json_path = Path(local_json_path)
    remote_root = _remote_root(remote_root)
    if not is_remote_available(remote_root):
        print("[JSON] ПК аналитики недоступен; файл останется в очереди")
        return False
    try:
        remote_json_path = _remote_slot_for(local_json_path, remote_root)
        _atomic_copy(local_json_path, remote_json_path)
        print(f"[JSON] Отправлено на ПК аналитика: {remote_json_path}")
        return True
    except Exception as exc:
        print(f"[JSON] Ошибка отправки на ПК аналитика: {exc}")
        return False


def send_batch_json(
    batch_dir,
    *,
    queue_dir: Path | str | None = None,
    remote_root: Path | str | None = None,
) -> bool:
    """Отправить ``batch.json`` одной партии: копия в очередь + доставка.

    Вызывается только после успешной финализации партии: сначала
    закрывается манифест, затем создаётся ZIP, и лишь потом манифест
    публикуется. Поэтому незакрытая партия не отправляется, а после
    сжатия манифест читается прямо из ``<партия>.zip``.

    Возвращает ``True`` только если файл добрался до ПК аналитика. После
    подтверждённой доставки копия убирается из очереди (она хранит только
    недоставленное); при сбое копия остаётся и уйдёт при следующем старте
    программы.
    """
    batch_dir = batch_dir_of(batch_dir)
    queue_dir = _queue_dir(queue_dir)
    remote_root = _remote_root(remote_root)
    manifest = read_manifest(batch_dir)
    if manifest is None:
        if not batch_dir.is_dir():
            print(f"[JSON] Папка партии не найдена: {batch_dir}")
        else:
            print(f"[JSON] В партии нет {TARGET_JSON_NAME}: {batch_dir}")
        return False
    if not is_publishable(manifest):
        print(
            "[JSON] Партия не закрыта, отправка отменена: "
            f"{batch_dir.name}"
        )
        return False
    json_path = batch_dir / TARGET_JSON_NAME
    if json_path.is_file():
        local_json_path = copy_json_to_local_queue(
            batch_dir, json_path, queue_dir, manifest=manifest,
        )
    else:
        # Партия уже сжата: публикуем ровно тот манифест, что в ZIP.
        local_json_path = _queue_manifest_from_zip(
            batch_dir, manifest, queue_dir,
        )
    if local_json_path is None:
        return False
    delivered = send_json_to_analytics(local_json_path, remote_root)
    if delivered:
        # Очередь хранит только недоставленное.
        remove_from_local_queue(local_json_path)
    return delivered


def publish_batch_zip(
    zipped_path,
    *,
    queue_dir: Path | str | None = None,
    remote_root: Path | str | None = None,
) -> bool:
    """Опубликовать уже готовый ZIP партии (повтор после сбоя очереди).

    Партия к этому моменту закрыта и сжата. Если локальная очередь была
    недоступна (нет прав, занятый путь), манифест остался только внутри
    ZIP: повторный вызов ставит его в очередь и отправляет аналитику.
    """
    batch_dir = batch_dir_of(zipped_path)
    queue_dir = _queue_dir(queue_dir)
    remote_root = _remote_root(remote_root)
    manifest = read_manifest(batch_dir)
    if manifest is None:
        print(f"[JSON] Архив партии не читается: {batch_dir}")
        return False
    local_json_path = _queue_manifest_from_zip(
        batch_dir, manifest, queue_dir,
    )
    if local_json_path is None:
        return False
    delivered = send_json_to_analytics(local_json_path, remote_root)
    if delivered:
        remove_from_local_queue(local_json_path)
    return delivered


def find_unpublished_batches(
    batches_root,
    *,
    queue_dir: Path | str | None = None,
    remote_root: Path | str | None = None,
) -> list[Path]:
    """Закрытые ZIP, которых нет ни в очереди, ни на ПК аналитика.

    Так партия не теряется, если в момент закрытия очередь была
    недоступна: при следующем старте публикация повторяется.
    """
    root = Path(batches_root)
    if not root.is_dir():
        return []
    queue_root = _queue_dir(queue_dir)
    remote = _remote_root(remote_root)
    remote_available = is_remote_available(remote_root)
    missing = []
    for zip_path in root.rglob("*.zip"):
        manifest = read_manifest(zip_path.with_suffix(""))
        if not is_publishable(manifest):
            continue
        identity = batch_identity(manifest)
        slot = zip_path.stem
        if _queued_identity(queue_root, slot) == identity:
            continue
        if remote_available and _remote_identity(remote, slot) == identity:
            continue
        missing.append(zip_path)
    return missing


def _queued_identity(queue_root: Path, slot: str) -> str:
    """Идентичность манифеста в слоте очереди (с учётом суффикса ``~N``)."""
    for candidate in [queue_root / slot, *queue_root.glob(f"{slot}~*")]:
        identity = _published_identity(candidate)
        if identity:
            return identity
    return ""


def _remote_identity(remote_root: Path, slot: str) -> str:
    for candidate in [remote_root / slot, *remote_root.glob(f"{slot}~*")]:
        identity = _published_identity(candidate)
        if identity:
            return identity
    return ""


def _queue_manifest_from_zip(
    batch_dir: Path,
    manifest: dict,
    queue_dir: Path | str,
) -> Path | None:
    """Положить ``batch.json`` из ZIP в локальную очередь.

    Используется, когда распакованной папки партии уже нет: публикуется
    ровно тот манифест, который лежит в готовом архиве.
    """
    zip_path = batch_zip_path(batch_dir)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            content = archive.read(TARGET_JSON_NAME)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        print(f"[JSON] Не удалось прочитать {zip_path}: {exc}")
        return None
    local_json_path = queue_slot_for(
        batch_dir, _queue_dir(queue_dir), manifest=manifest,
    )
    try:
        _atomic_write_bytes(content, local_json_path)
    except Exception as exc:
        print(f"[JSON] Ошибка копирования в локальную очередь: {exc}")
        return None
    print(f"[JSON] Сохранено в локальную очередь: {local_json_path}")
    return local_json_path


def is_waiting_in_queue(
    batch_path,
    queue_dir: Path | str | None = None,
) -> bool:
    """Ждёт ли манифест партии доставки в локальной очереди."""
    batch_dir = batch_dir_of(batch_path)
    queue_root = _queue_dir(queue_dir)
    manifest = read_manifest(batch_dir)
    identity = batch_identity(manifest)
    if not identity:
        return False
    return _queued_identity(queue_root, batch_dir.name) == identity


def remove_from_local_queue(local_json_path) -> bool:
    """Убрать доставленный манифест из локальной очереди.

    Очередь -- это список недоставленного. Если оставить в ней файл
    после успешной отправки, при каждом старте программы он снова
    уезжал бы на ПК аналитика: разобранную партию аналитик удаляет у
    себя, а она «воскресала» бы снова и снова.
    """
    local_json_path = Path(local_json_path)
    folder = local_json_path.parent
    try:
        if local_json_path.exists():
            local_json_path.unlink()
    except OSError as exc:
        print(f"[JSON] Не удалось очистить очередь: {exc}")
        return False
    try:
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        # Каталог не пуст или занят -- не ошибка доставки.
        pass
    return True


def _local_queue_dirs(
    queue_dir: Path | str | None = None,
    *,
    include_legacy: bool = True,
) -> list[Path]:
    """Возвращает активную очередь и существующую очередь со старого пути.

    ``include_legacy`` снимается, когда путь задан явно: вызывающий код
    выбрал конкретную очередь и не ждёт подмешивания старой.
    """
    primary = _queue_dir(queue_dir)
    result = [primary]
    if (
        include_legacy
        and LEGACY_LOCAL_QUEUE_DIR != primary
        and LEGACY_LOCAL_QUEUE_DIR.is_dir()
    ):
        # Не бросаем манифесты, накопленные до смены пути очереди.
        result.append(LEGACY_LOCAL_QUEUE_DIR)
    return result


def sync_local_queue(
    *,
    queue_dir: Path | str | None = None,
    remote_root: Path | str | None = None,
) -> int:
    """Догружает все ``batch.json`` из локальной очереди на ПК аналитика.

    Возвращает число доставленных файлов. Очередь не создаётся: раз её
    нет -- догружать нечего.
    """
    include_legacy = queue_dir is None
    queue_dir = _queue_dir(queue_dir)
    remote_root = _remote_root(remote_root)
    queue_dirs = _local_queue_dirs(
        queue_dir, include_legacy=include_legacy,
    )
    # Queue migration can leave the same batch ID in both the current and
    # legacy roots. Since delivery overwrites the analytics copy, the current
    # queue must win instead of an older legacy file sorted later by path.
    primary = queue_dir
    json_files = []
    seen_batch_ids = set()
    for directory in queue_dirs:
        if not directory.is_dir():
            continue
        for json_file in sorted(directory.rglob(TARGET_JSON_NAME)):
            batch_id = json_file.parent.name
            if batch_id in seen_batch_ids:
                continue
            seen_batch_ids.add(batch_id)
            json_files.append((json_file, Path(directory) == primary))
    if not json_files:
        return 0
    if not is_remote_available(remote_root):
        print("[JSON] ПК аналитики недоступен; догрузка очереди отложена")
        return 0
    print(f"[JSON] Догрузка очереди: файлов {len(json_files)}")
    delivered = 0
    for json_file, is_primary in json_files:
        if not send_json_to_analytics(json_file, remote_root):
            continue
        delivered += 1
        if is_primary:
            # Legacy-каталог только читается: его файлы не удаляем.
            remove_from_local_queue(json_file)
    return delivered


def scan_and_send_all_batches(
    batches_root=None,
    *,
    queue_dir: Path | str | None = None,
    remote_root: Path | str | None = None,
    zipped_path=None,
) -> int:
    """Поставить в очередь и отправить ``batch.json`` всех партий архива.

    Если передан ``zipped_path``, публикуется только эта партия (свежий
    ZIP после сжатия); иначе рекурсивно обходится весь архив: и
    распакованные папки партий (включая подпапки по датам), и готовые
    ``<партия>.zip``. Публикуются только закрытые
    манифесты: незакрытая партия остаётся на линии и будет продолжена.
    Затем очередь догружается целиком -- в том числе то, что осталось с
    прошлых запусков. Может запускаться вручную. Возвращает число
    доставленных файлов: недоступность ПК аналитика не ошибка, копии
    остаются в очереди и уйдут при следующем старте программы.
    """
    queue_root = _queue_dir(queue_dir)
    remote_root = _remote_root(remote_root)
    if zipped_path is not None:
        # Только что сжатая партия: публикуем именно её, не сканируя архив.
        batch_dirs = [batch_dir_of(zipped_path)]
    else:
        root = (
            Path(batches_root) if batches_root is not None else BATCHES_ROOT
        )
        if not root.is_dir():
            print(f"[JSON] Папка архива не найдена: {root}")
            return sync_local_queue(
                queue_dir=queue_dir, remote_root=remote_root,
            )
        batch_dirs = {
            path.parent for path in root.rglob(TARGET_JSON_NAME)
            if path.is_file()
        }
        batch_dirs.update(
            path.with_suffix("") for path in root.rglob("*.zip")
        )
    for batch_dir in sorted(batch_dirs):
        manifest = read_manifest(batch_dir)
        if not is_publishable(manifest):
            continue
        json_path = batch_dir / TARGET_JSON_NAME
        if json_path.is_file():
            copy_json_to_local_queue(
                batch_dir, json_path, queue_root, manifest=manifest,
            )
        else:
            _queue_manifest_from_zip(batch_dir, manifest, queue_root)
    if zipped_path is None:
        # Партии, закрытые при недоступной очереди: их нет ни в очереди,
        # ни на шаре, хотя ZIP готов. Публикуем повторно.
        for missing in find_unpublished_batches(
            Path(batches_root) if batches_root is not None else BATCHES_ROOT,
            queue_dir=queue_root,
            remote_root=remote_root,
        ):
            manifest = read_manifest(missing.with_suffix(""))
            if is_publishable(manifest):
                _queue_manifest_from_zip(
                    missing.with_suffix(""), manifest, queue_root,
                )
    return sync_local_queue(queue_dir=queue_dir, remote_root=remote_root)


def _atomic_write_bytes(content: bytes, dst: Path) -> None:
    """Атомарно записать байты: временный файл + ``os.replace``."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        with open(tmp, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, dst)
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _atomic_copy(src: Path, dst: Path) -> None:
    """Копировать файл с перезаписью через временный файл.

    ``os.replace`` делает замену атомарной: читатель никогда не видит
    наполовину записанный файл, а при обрыве связи прежняя версия
    остаётся на месте.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise

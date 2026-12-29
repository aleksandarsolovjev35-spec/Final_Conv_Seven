"""Правая панель HMI сохраняет единый состав блоков и состояния.

Guard-тесты фиксируют удаление колоды альтернативных версий правой
панели (panel-deck): содержимое списка партий и порогов не заменяется
другими «лицами», а режимы панели переключаются шторкой. Доступность
ручного управления выражается только disabled кнопок и стражами команд,
предупреждающих окон в правой панели нет: причина аварии остаётся
только в центральном оверлее состояния FAULT.
"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "vision" / "ui"
INDEX_HTML = (UI / "templates" / "index.html").read_text(encoding="utf-8")
JOG_JS = (UI / "static" / "js" / "jog.js").read_text(encoding="utf-8")
STATUS_JS = (UI / "static" / "js" / "status.js").read_text(encoding="utf-8")
BOOT_JS = (UI / "static" / "js" / "boot.js").read_text(encoding="utf-8")
BASE_CSS = (UI / "static" / "css" / "base.css").read_text(encoding="utf-8")
ARCHIVE_JS = (UI / "static" / "js" / "archive.js").read_text(encoding="utf-8")
ARCHIVE_CSS = (UI / "static" / "css" / "archive.css").read_text(encoding="utf-8")
BATCHES_JS = (UI / "static" / "js" / "batches.js").read_text(encoding="utf-8")
BATCHES_CSS = (UI / "static" / "css" / "batches.css").read_text(encoding="utf-8")
CONTROLS_JS = (UI / "static" / "js" / "controls.js").read_text(encoding="utf-8")
CONTROLS_CSS = (UI / "static" / "css" / "controls.css").read_text(encoding="utf-8")
CORE_JS = (UI / "static" / "js" / "core.js").read_text(encoding="utf-8")
BOOTSTRAP_JS = (UI / "static" / "js" / "bootstrap.js").read_text(encoding="utf-8")
DIAGNOSTICS_JS = (UI / "static" / "js" / "diagnostics.js").read_text(encoding="utf-8")
THRESHOLDS_JS = (UI / "static" / "js" / "thresholds.js").read_text(encoding="utf-8")
OPERATOR_JS = (UI / "static" / "js" / "operator.js").read_text(encoding="utf-8")
YOLO_JS = (UI / "static" / "js" / "yolo-feedback.js").read_text(encoding="utf-8")
YOLO_CSS = (UI / "static" / "css" / "yolo-feedback.css").read_text(encoding="utf-8")
PROCESS_CSS = (UI / "static" / "css" / "process.css").read_text(encoding="utf-8")
MOTION_CSS = (UI / "static" / "css" / "motion.css").read_text(encoding="utf-8")
HISTORY_CSS = (UI / "static" / "css" / "history-strip.css").read_text(encoding="utf-8")


def test_panel_deck_files_removed():
    assert not (UI / "static" / "js" / "panel-deck.js").exists()
    assert not (UI / "static" / "css" / "panel-deck.css").exists()


def test_index_has_no_panel_deck_markup():
    tokens = ("panel-deck", "data-face", "fault-face", "jog-deck", "jog-shutter")
    for token in tokens:
        assert token not in INDEX_HTML, token


def test_no_face_rules_in_any_css():
    for css in sorted((UI / "static" / "css").glob("*.css")):
        text = css.read_text(encoding="utf-8")
        for token in ("data-face", "jog-shutter", "jog-locked"):
            assert token not in text, f"{css.name}: {token}"


def test_jog_panel_is_never_hidden_or_dimmed_by_state():
    tokens = (
        "showJogPanel",
        "jog-inactive",
        "jog-pause-handoff",
        "jog-locked",
        "is-collapsed",
    )
    for token in tokens:
        assert token not in JOG_JS, token
    for token in ("jog-inactive", "jog-pause-handoff"):
        assert token not in PROCESS_CSS, token
    assert "jogUiAvailable" in JOG_JS


def test_no_right_panel_block_is_ever_hidden():
    """Статистика, пороги правил и JOG не скрываются и не сворачиваются:
    ни при переходах состояний, ни во время анализа кадра, ни оффлайн."""
    assert "is-collapsed" not in CONTROLS_JS
    assert "is-collapsed" not in DIAGNOSTICS_JS
    assert "is-collapsed" not in STATUS_JS
    assert "is-collapsed" not in INDEX_HTML
    assert "is-hidden" not in THRESHOLDS_JS
    assert "thresholdsPanelVisible" not in THRESHOLDS_JS
    assert 'class="thresholds-panel"' in INDEX_HTML
    assert "#jog-panel.ui-collapse" not in MOTION_CSS


def test_batch_cards_reveal_natural_content_down_and_up():
    """Карточка раскрывается маской; текст не растягивается и движется линейно."""
    card = BATCHES_CSS.split(".batch-card {", 1)[1].split("}", 1)[0]
    collapsed = BATCHES_CSS.split(".batch-card.is-collapsed {", 1)[1].split("}", 1)[0]
    body = BATCHES_CSS.split(".batch-card-body {", 1)[1].split("}", 1)[0]
    hidden_body = BATCHES_CSS.split(
        ".batch-card.is-collapsed .batch-card-body {", 1
    )[1].split("}", 1)[0]
    body_inner = BATCHES_CSS.split(".batch-card-body-inner {", 1)[1].split("}", 1)[0]
    batch_create = BATCHES_CSS.split(".batch-create {", 1)[1].split("}", 1)[0]
    batch_list = BATCHES_CSS.split(".batch-list {", 1)[1].split("}", 1)[0]
    batch_open = BATCHES_CSS.split("#batch-open {", 1)[1].split("}", 1)[0]

    # Строка создания партии тянется до правого края: резерва под
    # ползунок больше нет, список листается колесом без видимой полосы.
    assert "margin-right: 13px;" not in batch_create
    assert "margin-right: 10px;" not in batch_open
    assert "scrollbar-gutter: stable;" not in batch_list
    assert "scrollbar-width: none;" in batch_list
    assert ".batch-list::-webkit-scrollbar { display: none; }" in BATCHES_CSS
    assert "overflow-y: auto;" in batch_list
    assert "grid-template-rows" not in card
    assert "gap 280ms linear" in card and "gap: 0;" in collapsed
    assert "grid-template-rows: 1fr;" in body
    assert "grid-template-rows 280ms linear" in body
    assert "grid-template-rows: 0fr;" in hidden_body
    assert "display: none;" not in hidden_body
    assert "min-height: 0;" in body_inner and "overflow: hidden;" in body_inner
    assert "opacity 180ms linear" in body
    assert "transform 280ms linear" in body
    assert "transform: translateY(0);" in body
    assert "transform: translateY(-8px);" in hidden_body
    assert "opacity: 0;" in hidden_body and "visibility: hidden;" in hidden_body
    assert "transition-delay: 0s, 0s, 0s, 280ms;" in hidden_body
    assert "cubic-bezier" not in body
    assert "body.appendChild(bodyInner);" in BATCHES_JS
    assert "card.append(head, body);" in BATCHES_JS
    assert "    .batch-card-body," in BATCHES_CSS
    assert "    .batch-card.is-collapsed .batch-card-body," in BATCHES_CSS
    assert "transition-duration: 1ms;" in BATCHES_CSS
    assert "transition-delay: 0s;" in BATCHES_CSS


def test_batch_and_rules_views_stack_for_the_curtain_swap():
    """Список и пороги занимают одну область и отключают сдвиг под шторкой."""
    panel = BATCHES_CSS.split("#thresholds-panel {", 1)[1].split("}", 1)[0]
    active_view = BATCHES_CSS.split(
        "#thresholds-panel > .batches-view,", 1
    )[1].split("}", 1)[0]
    inactive_view = BATCHES_CSS.split(
        "#thresholds-panel[data-slot-mode=\"batches\"] > .thresholds-view,", 1
    )[1].split("}", 1)[0]
    slot_logic = BATCHES_JS.split("function setBatchSlot(", 1)[1].split(
        "function markBatchListRendered", 1
    )[0]
    batch_status = BATCHES_JS.split("function updateBatchStatus", 1)[1].split(
        "function setBatchLoading", 1
    )[0]
    queued_updates = BATCHES_JS.split("function queueBatchSlotViewUpdate", 1)[1].split(
        "function flushBatchSlotViewUpdates", 1
    )[0]
    slot_transition = BATCHES_JS.split("function animateBatchSlotWithCurtain", 1)[1].split(
        "function setBatchSlot", 1
    )[0]

    assert "display: grid;" in panel
    assert "grid-template-rows: minmax(0, 1fr);" in panel
    assert "grid-area: 1 / 1;" in active_view
    assert "visibility: visible;" in active_view
    assert "opacity: 0;" in inactive_view
    assert "visibility: hidden;" in inactive_view
    curtain_views = BATCHES_CSS.split(
        "#stats-panel.is-curtain-dropping #thresholds-panel > .batches-view,", 1
    )[1].split("}", 1)[0]
    assert "transition: none !important;" in curtain_views
    assert ' .thresholds-view { display: none; }' not in BATCHES_CSS
    assert ' .batches-view { display: none; }' not in BATCHES_CSS
    assert "const targetMode = nextSelected ? 'thresholds' : 'batches';" in slot_logic
    assert "animateBatchSlotWithCurtain(slotPanel, curtainPanel, targetMode);" in slot_logic
    assert "slotPanel.dataset.slotMode = targetMode;" in slot_transition
    assert "const curtainPanel = document.getElementById('stats-panel') || slotPanel;" in slot_logic
    assert "if (state.splashActive || batchSlotReducedMotion())" in slot_logic
    assert "setBatchSlot(selected, () => {" in batch_status
    assert batch_status.index("setBatchSlot(selected, () => {") < batch_status.index(
        "const cycleStats = document.getElementById('stats-summary');"
    )
    assert "queueBatchSlotViewUpdate(curtainPanel, updateKey, updatePanel);" in slot_logic
    assert "curtainPanel.classList.contains('is-curtain-dropping')" in queued_updates
    assert "curtainPanel.classList.contains('is-curtain-raising')" in queued_updates
    assert "curtain.pendingViewUpdates.set(key, callback);" in queued_updates
    assert "function batchSlotReducedMotion()" in BATCHES_JS


def test_status_poll_does_not_discard_pending_batch_list_refresh():
    """Статусный тик без списка не затирает отложенный результат /api/batches."""
    update = BATCHES_JS.split("function updateBatchStatus(batch)", 1)[1].split(
        "function setBatchLoading", 1
    )[0]
    slot = BATCHES_JS.split("function setBatchSlot(", 1)[1].split(
        "function markBatchListRendered", 1
    )[0]
    request = BATCHES_JS.split("async function batchRequest(", 1)[1].split(
        "async function refreshBatches", 1
    )[0]

    assert "const updateKey = Array.isArray(batch.batches)" in update
    assert "'batch-status-with-list'" in update and "'batch-status'" in update
    assert "}, updateKey);" in update
    assert "updateKey = 'batch-status'" in slot
    assert "queueBatchSlotViewUpdate(curtainPanel, updateKey, updatePanel);" in slot
    assert "path === '/api/batches/open' && result && result.ok === true" in request
    assert "if (idInput) idInput.value = '';" in request


def test_batch_panel_curtain_drops_covers_swaps_then_lifts():
    """Шторка ждёт готовность и отрисовку нового режима перед подъёмом."""
    drop_rule = BATCHES_CSS.split(
        "#stats-panel.is-curtain-dropping::after", 1
    )[1].split("}", 1)[0]
    covered_rule = BATCHES_CSS.split(
        "#stats-panel.is-curtain-covered::after", 1
    )[1].split("}", 1)[0]
    lift_rule = BATCHES_CSS.split(
        "#stats-panel.is-curtain-raising::after", 1
    )[1].split("}", 1)[0]
    curtain_base = BATCHES_CSS.split("#stats-panel::after", 1)[1].split("}", 1)[0]
    wait_for_content = BATCHES_JS.split("function waitForBatchSlotContent", 1)[1].split(
        "function animateBatchSlotWithCurtain", 1
    )[0]
    transition = BATCHES_JS.split("function animateBatchSlotWithCurtain", 1)[1].split(
        "function setBatchSlot", 1
    )[0]
    drop_handler = transition.split("curtain.onDropEnd = (event) =>", 1)[1].split(
        "    };", 1
    )[0]

    assert "inset: 0;" in curtain_base
    assert "border-radius: inherit;" in curtain_base
    assert "batchPanelCurtainDrop 560ms cubic-bezier(0.4, 0, 0.2, 1)" in drop_rule
    assert "transform: translateY(0);" in covered_rule
    assert "batchPanelCurtainRaise 450ms cubic-bezier(0.4, 0, 0.2, 1)" in lift_rule
    assert "#stats-panel.is-curtain-dropping > *" in BATCHES_CSS
    assert "prefers-reduced-motion" in BATCHES_CSS

    listener = transition.index("curtainPanel.addEventListener('animationend', curtain.onDropEnd)")
    drop = transition.index("curtainPanel.classList.add('is-curtain-dropping')")
    cover = drop_handler.index("curtainPanel.classList.add('is-curtain-covered')")
    swap = drop_handler.index("slotPanel.dataset.slotMode = targetMode;")
    flush = drop_handler.index("flushBatchSlotViewUpdates(curtainPanel, curtain);")
    wait = drop_handler.index("waitForBatchSlotContent(curtainPanel, curtain);")
    assert listener < drop
    assert cover < swap < flush < wait
    assert "function batchSlotContentReady(targetMode)" in BATCHES_JS
    ready_gate = wait_for_content.index("if (!batchSlotContentReady(curtain.targetMode))")
    first_frame = wait_for_content.index("const nextFrame = callback =>")
    assert ready_gate < first_frame
    assert wait_for_content.count("nextFrame(() => {") == 2
    assert "curtain.holdTimer = setTimeout(checkContent, 32);" in wait_for_content
    assert "const holdMs = batchSlotReducedMotion() ? 0 : 180;" in wait_for_content
    assert wait_for_content.rindex("curtain.holdTimer = setTimeout(() => {") < wait_for_content.index(
        "curtainPanel.classList.add('is-curtain-raising')"
    )
    assert "clearTimeout(curtain.holdTimer)" in BATCHES_JS
    assert "curtainPanel.removeEventListener('animationend', curtain.onDropEnd)" in BATCHES_JS
    assert "curtainPanel.removeEventListener('animationend', curtain.onRaiseEnd)" in BATCHES_JS
    assert "activeCurtain.targetMode !== targetMode" in BATCHES_JS


def test_expanded_batch_card_stays_open_when_returning_to_the_list():
    """Перерисовка списка при возврате не сворачивает открытую карточку."""
    render = BATCHES_JS.split("function renderBatchList(", 1)[1].split(
        "function updateBatchStatus", 1
    )[0]
    assert "const expandedBatchIds = new Set(" in render
    assert "card.dataset.batchId = batchId;" in render
    assert "expandedBatchIds.has(batchId)" in render


def test_right_panel_has_no_warning_banners():
    """Окна с предупреждениями в правой панели не отображаются.

    Убраны и разметка (#control-error, #fault-banner), и их стили,
    и JS-код показа. Причина аварии не теряется: она по-прежнему
    выводится в центральном оверлее состояния FAULT (controls.js).
    """
    assert 'id="control-error"' not in INDEX_HTML
    assert 'id="fault-banner"' not in INDEX_HTML
    assert ".control-error" not in PROCESS_CSS
    assert ".fault-banner" not in PROCESS_CSS
    assert "updateFaultBanner" not in STATUS_JS
    assert "showControlError" not in CORE_JS
    assert "clearControlError" not in CORE_JS
    assert "fault_reason" in CONTROLS_JS


def test_archive_folder_change_refreshes_batch_list_immediately():
    """После сохранения новой папки партий список сразу подтягивается."""
    save = ARCHIVE_JS.split("async function saveArchiveSettings()", 1)[1].split(
        "function closeArchiveSettings()", 1
    )[0]
    assert "refreshBatches" in save


def test_recent_parts_cards_have_number_without_category_word():
    """Последние корпуса: только номер, результат показывает цвет."""
    history_js = (UI / "static" / "js" / "history.js").read_text(encoding="utf-8")
    assert "history-card-symbol" not in history_js
    assert "history-card-symbol" not in INDEX_HTML
    assert '<div class="history-card-symbol">${symbol}</div>' not in history_js
    # Слово категории осталось только в aria-label для скринридеров.
    assert 'aria-label="Корпус' in history_js
    # Палитра: номер красится цветом категории (GOOD/BAD/CLEANUP).
    assert ".history-card.cat-good .history-card-id" in HISTORY_CSS
    assert ".history-card.cat-bad .history-card-id" in HISTORY_CSS
    assert ".history-card.cat-cleanup .history-card-id" in HISTORY_CSS
    assert 'history.js?v=42' in INDEX_HTML
    assert 'history-strip.css?v=77' in INDEX_HTML


def test_cycle_stats_shows_only_part_counters():
    """Из статистики цикла убраны «Шаг» и «Время работы» — только счётчики деталей."""
    sources = [INDEX_HTML, STATUS_JS]
    for name in ("core.js", "cameras.js", "bootstrap.js"):
        sources.append((UI / "static" / "js" / name).read_text(encoding="utf-8"))
    for token in (
        "Время работы", 'id="metric-uptime"', 'id="metric-step"',
        "metricStep", "metricUptime", "updateUptime", "UPTIME_INTERVAL",
    ):
        for source in sources:
            assert token not in source, token
    assert "Всего корпусов" in INDEX_HTML
    assert "Годные" in INDEX_HTML


def test_panel_caption_labels_removed():
    """Подписи-заголовки панелей убраны, сами блоки остались на месте."""
    for token in (
        "ПУТЬ КОРПУСОВ",
        ">ПАРАМЕТРЫ<",
        "ПОРОГИ ПРАВИЛ",
        ">ПАРТИИ<",
        "panel-section-title",
        "process-line-title",
        "process-line-head",
        "thresholds-title",
        "thresholds-head",
    ):
        assert token not in INDEX_HTML, token
    assert 'data-ui-block="process-line"' in INDEX_HTML
    assert 'id="batches-view"' in INDEX_HTML
    assert 'id="thresholds-panel"' in INDEX_HTML
    assert 'data-ui-block="line-settings"' in INDEX_HTML


def test_footer_service_captions_removed():
    """Подписи сервисов убраны; оператор в правой панели, YOLO/архив в футере."""
    for token in (
        "footer-archive-label",
        ">ОПЕРАТОР</span>",
        ">ДЛЯ РАЗМЕТЧИКА</span>",
        ">АРХИВ ПАРТИЙ</span>",
    ):
        assert token not in INDEX_HTML, token
    controls_css = (UI / "static" / "css" / "controls.css").read_text(encoding="utf-8")
    assert "footer-archive-label" not in controls_css
    # Заголовки модальных окон и данные («ОПЕРАТОР: …») не трогали.
    assert 'id="archive-settings-title"' in INDEX_HTML
    assert 'id="operator-fio-input"' in INDEX_HTML
    assert 'id="operator-status-group"' in INDEX_HTML
    assert 'id="operator-current-name"' in INDEX_HTML
    assert 'id="yolo-export-open"' in INDEX_HTML
    assert 'id="archive-settings-open"' in INDEX_HTML


def test_no_modal_duplicates_cancel_with_head_cross():
    """Закрытие окна — одна кнопка: «ОТМЕНА»/«ЗАКРЫТЬ» в подвале; крестик
    в шапке остался только у галереи, где это единственное закрытие."""
    for cross_id in (
        "archive-settings-close",
        "operator-modal-close",
        "yolo-mark-close",
        "yolo-export-close",
        "batch-close-dismiss",
    ):
        assert f'id="{cross_id}"' not in INDEX_HTML, cross_id
    for cancel_id in (
        "archive-settings-cancel",
        "operator-cancel-btn",
        "yolo-mark-cancel",
        "yolo-export-cancel",
        "batch-close-cancel",
    ):
        assert f'id="{cancel_id}"' in INDEX_HTML, cancel_id
    # Галерея: крестик — единственное закрытие, подвальной отмены у неё нет.
    assert 'id="gallery-close"' in INDEX_HTML
    assert 'id="gallery-cancel"' not in INDEX_HTML

    # JS-биндингов и els-ссылок на удалённые кресты окон не осталось.
    for token in (
        "archiveSettingsClose",
        "operatorModalClose",
        "yolo-mark-close",
        "yolo-export-close",
        "batch-close-dismiss",
    ):
        for source in (ARCHIVE_JS, OPERATOR_JS, YOLO_JS, BATCHES_JS, CORE_JS):
            assert token not in source, token

    # CSS-правил крестов окон нет; кнопка удаления кадра из YOLO-очереди —
    # не закрытие окна и носит своё имя.
    assert ".archive-settings-close" not in ARCHIVE_CSS
    assert ".yolo-close-btn" not in YOLO_CSS
    assert ".yolo-delete-btn" in YOLO_CSS
    assert "yolo-delete-btn" in YOLO_JS
    assert ".batch-close-x" not in BATCHES_CSS
    operator_css = (UI / "static" / "css" / "operator.css").read_text(
        encoding="utf-8"
    )
    assert ".operator-close-btn" not in operator_css
    # Иконка креста сохранённых пользователей — не кнопка закрытия окна.
    assert ".operator-cross-icon" in operator_css
    assert "function createOperatorCrossIcon()" in OPERATOR_JS


def test_archive_settings_dialog_only_selects_batch_storage_folder():
    """В окне архива оставлены только выбор папки и действия сохранения."""
    modal = INDEX_HTML.split(
        'id="archive-settings-modal"', 1
    )[1].split("<!-- GALLERY MODAL -->", 1)[0]
    assert 'id="archive-root-path"' in modal
    assert 'id="archive-pick-folder"' in modal
    assert 'id="archive-settings-save"' in modal
    assert 'id="archive-settings-cancel"' in modal
    assert 'id="archive-settings-close"' not in modal
    assert modal.count('class="archive-settings-row') == 1
    for removed in (
        "archive-settings-validation", "archive-settings-batch",
        "archive-batch-id", "archive-batch-good", "archive-batch-bad",
        "archive-batch-cleanup", "archive-batch-operator",
        "archive-batch-retained",
    ):
        assert removed not in modal
    assert "archiveSettingsValidation" not in ARCHIVE_JS + CORE_JS
    assert "archiveBatch" not in ARCHIVE_JS + CORE_JS
    assert ".archive-settings-batch" not in ARCHIVE_CSS


def test_process_stage_rectangles_removed():
    """Маленькие прямоугольники этапов убраны, большой статус сохранил размер."""
    for token in (
        'id="process-stage-track"',
        'data-process-stage=',
        'process-stage-track',
    ):
        assert token not in INDEX_HTML, token
    assert "updateProcessStageTrack" not in STATUS_JS
    history_css = (UI / "static" / "css" / "history-strip.css").read_text(encoding="utf-8")
    assert ".process-stage-track" not in history_css
    # Большой прямоугольник: те же 36 px высоты, панель — 78 px.
    assert 'id="process-phase-label"' in INDEX_HTML
    assert "height: 36px;" in history_css
    assert "height: 78px;" in history_css
    # Большой статус центрирован по высоте панели, как карточки истории.
    panel_rule = history_css.split(".process-phase-panel {", 1)[1].split("}", 1)[0]
    assert "justify-content: center;" in panel_rule
    assert "margin-top: 4px;" not in history_css

def test_status_reel_is_a_moving_drum():
    """Статус — реально прокручиваемая лента ячеек, а не подпрыгивающая плашка."""
    assert 'id="process-phase-reel"' in INDEX_HTML
    assert 'id="process-phase-announce"' in INDEX_HTML
    assert 'class="process-phase-cell"' in INDEX_HTML
    assert 'aria-live="polite"' in INDEX_HTML
    assert "rollPhaseReel" in STATUS_JS
    assert "phaseReelPlayNext" in STATUS_JS
    assert "prefers-reduced-motion" in STATUS_JS
    assert "@keyframes phaseReelRoll" in HISTORY_CSS
    assert "--reel-offset" in HISTORY_CSS
    assert "--reel-duration" in HISTORY_CSS
    assert "--phase-cell-height" in HISTORY_CSS
    assert "prefers-reduced-motion" in HISTORY_CSS
    # Старая эмуляция и небезопасная вставка текста полностью убраны.
    assert "slotRollDown" not in HISTORY_CSS
    assert "is-slot-rolling" not in STATUS_JS
    assert "innerHTML" not in STATUS_JS
    # Направление сверху вниз: старт с отрицательного смещения, приход к 0;
    # новая надпись — первая ячейка ленты, текущая — последняя.
    frames = re.search(r'@keyframes phaseReelRoll\s*\{(.*?)\n\}', HISTORY_CSS, re.S).group(1)
    assert "transform: translateY(var(--reel-offset, -34px));" in frames
    assert "transform: translateY(4px);" in frames
    assert "transform: translateY(0);" in frames
    assert "cubic-bezier(0.28, 0.42, 0.2, 1)" in frames
    assert "cubic-bezier(0.25, 0.6, 0.25, 1)" in frames
    assert "translateY(6px)" not in HISTORY_CSS
    assert "calc(var(--reel-offset, -34px) - 7px)" not in HISTORY_CSS
    # Мягкие тайминги: более длинный оборот и менее резкий догон очереди.
    assert "PHASE_REEL_BASE_MS = 620" in STATUS_JS
    assert "PHASE_REEL_MIN_MS = 320" in STATUS_JS
    assert "drum.queue.length * 0.5" in STATUS_JS
    assert "opacity 220ms ease-in-out" in HISTORY_CSS
    assert "[next, ...spinCells, drum.current]" in STATUS_JS
    assert "reel.style.transform = `translateY(-${distance}px)`" in STATUS_JS

def test_thresholds_tabs_are_the_only_rule_headers():
    """Заголовки вкладок увеличены; повтор названия в карточке убран."""
    css = (UI / "static" / "css" / "thresholds.css").read_text(encoding="utf-8")
    tab_rule = css.split(".thresholds-tab {", 1)[1].split("}", 1)[0]
    assert "font-size: 10px;" in tab_rule
    assert "font-weight: 700;" in tab_rule
    assert "min-height: 26px;" in tab_rule
    assert ".thresholds-card-title" not in css
    assert "cardTitle" not in THRESHOLDS_JS
    assert "thresholds-card-title" not in THRESHOLDS_JS
    # Название правила по-прежнему доступно во вкладке и aria-label.
    assert "thresholds-tab-label" in THRESHOLDS_JS
    assert "thresholds.css?v=49" in INDEX_HTML
    assert "thresholds.js?v=35" in INDEX_HTML

def test_thresholds_tab_hover_is_smooth():
    """Раскрытие заголовка при наведении — без мгновенного сдвига текста."""
    css = (UI / "static" / "css" / "thresholds.css").read_text(encoding="utf-8")
    tab_rule = css.split(".thresholds-tab {", 1)[1].split("}", 1)[0]
    assert "justify-content: center;" in tab_rule
    assert "flex-basis 300ms cubic-bezier(0.28, 0.42, 0.2, 1)" in tab_rule
    assert "flex-basis 160ms" not in css
    # Прежнее мгновенное переключение центрирования классом убрано.
    assert ".thresholds-tab.is-title-expanded," not in css
    assert "targetBasis" in THRESHOLDS_JS
    assert "pointerleave" in THRESHOLDS_JS

def test_thresholds_rows_are_legible_and_well_spaced():
    """Строки параметров: крупнее, без обрезки, с ровными полями ввода."""
    css = (UI / "static" / "css" / "thresholds.css").read_text(encoding="utf-8")
    item = css.split(".thresholds-item {", 1)[1].split("}", 1)[0]
    label = css.split(".thresholds-item-label {", 1)[1].split("}", 1)[0]
    input_rule = css.split(".thresholds-input {", 1)[1].split("}", 1)[0]
    assert "min-height: 42px;" in item
    assert "grid-template-columns: minmax(0, 1fr) 34px;" in item
    assert "position: relative;" in item
    assert "border-radius: var(--radius-sm);" in item
    assert ".thresholds-item::before" not in css
    assert "cursor: text;" in item
    assert ".thresholds-item:hover" not in css
    assert ".thresholds-item:focus-within" not in css
    assert ".thresholds-input:hover:not(:disabled)" in css
    assert ".thresholds-item + .thresholds-item" not in css
    assert "font-size: 12px;" in label
    assert "font-weight: 700;" in label
    assert "line-height: 1.3;" in label
    assert "min-height: 2.6em;" in label
    assert "-webkit-line-clamp: 2;" in label
    assert "white-space: normal;" in label
    assert "text-overflow: ellipsis;" not in label
    assert "height: 22px;" in input_rule
    assert "font-size: 11px;" in input_rule
    assert "text-align: center;" in input_rule
    assert "justify-self: center;" in input_rule
    assert "padding: 0 2px;" in input_rule
    assert "text-align: right;" not in input_rule
    assert "font-size: 9px;" not in css
    rows_rule = css.split(".thresholds-rows {", 1)[1].split("}", 1)[0]
    card_body_rule = css.split(".thresholds-card-body {", 1)[1].split("}", 1)[0]
    panel_rule = css.split(".thresholds-panel {", 1)[1].split("}", 1)[0]
    assert "max-height: none;" in panel_rule
    assert "justify-content: flex-start;" in rows_rule
    assert "padding: 3px 2px;" in rows_rule
    # Список заполняет всю доступную высоту карточки; фиксированные
    # пять строк больше не обрезают прокрутку наполовину.
    assert "height: auto;" in rows_rule
    assert "align-self: stretch;" in rows_rule
    assert "align-items: stretch;" in card_body_rule
    assert "height: calc(5 * 42px + 4 * 6px + 6px);" not in rows_rule
    assert "max-height: calc(5 * 42px + 4 * 6px + 6px);" not in rows_rule
    assert ".thresholds-rows.is-centered" not in css
    assert "margin-top: auto;" not in css
    assert "is-centered" not in THRESHOLDS_JS
    assert "item.addEventListener('click'" in THRESHOLDS_JS
    assert "input.focus()" in THRESHOLDS_JS
    assert "input.select()" in THRESHOLDS_JS
    assert "inputmode" in THRESHOLDS_JS
    assert "batches.js?v=37" in INDEX_HTML

def test_active_batch_return_icon_is_u_turn():
    """Кнопка возврата к партиям использует U-разворот."""
    button = INDEX_HTML.split('id="active-batch-detach"', 1)[1].split("</button>", 1)[0]
    assert 'aria-label="Вернуться к списку партий"' in button
    assert 'title=' not in button
    assert 'M6.5 3.5L2 8L6.5 12.5M2 8H9C11.2 8 12.5 9.3 12.5 11.5V13' in button
    assert "M7 3.5L2.5 8L7 12.5M2.5 8H10.5" not in button
    assert "M6.5 4L2.5 8L6.5 12" not in button


def test_active_batch_return_morphs_into_name_field():
    """В запущенной партии поле названия занимает место кнопки возврата."""
    assert 'data-return-state="available"' in INDEX_HTML
    assert 'batches.css?v=60' in INDEX_HTML
    assert 'status.js?v=81' in INDEX_HTML
    assert 'batches.js?v=37' in INDEX_HTML

    # U-разворот остаётся в разметке: это исходное, доступное состояние.
    button = INDEX_HTML.split('id="active-batch-detach"', 1)[1].split("</button>", 1)[0]
    assert 'M6.5 3.5L2 8L6.5 12.5M2 8H9C11.2 8 12.5 9.3 12.5 11.5V13' in button
    assert 'title=' not in button

    # CSS: кнопка схлопывается, зазор исчезает, поле остаётся flex:1 и растягивается.
    assert '[data-return-state="locked"] { gap: 0; }' in BATCHES_CSS
    assert 'width: 0;' in BATCHES_CSS and 'flex-basis: 0;' in BATCHES_CSS
    assert 'transform: rotate(-100deg) scale(0.5);' in BATCHES_CSS
    assert '@keyframes nameFieldTakeover' not in BATCHES_CSS
    assert 'border: none;' in BATCHES_CSS
    assert 'prefers-reduced-motion' in BATCHES_CSS
    assert 'transition: gap 380ms' in BATCHES_CSS
    assert '.stats-summary-header {' in BATCHES_CSS
    assert 'flex: 1 1 auto;' in BATCHES_CSS

    # JS: один источник правды, обновление и при пуске/останове, и при
    # действиях с партиями; недоступная кнопка скрыта от фокуса и AT.
    assert 'function batchReturnAvailable()' in BATCHES_JS
    assert "['IDLE', 'STOPPED'].includes(state.lineState)" in BATCHES_JS
    assert 'function syncActiveBatchReturn()' in BATCHES_JS
    assert "bar.dataset.returnState = nextState" in BATCHES_JS
    assert "button.setAttribute('aria-hidden', 'true')" in BATCHES_JS
    assert "button.setAttribute('tabindex', '-1')" in BATCHES_JS
    assert "Возврат к списку партий недоступен" in BATCHES_JS
    assert "if (!batchReturnAvailable()) return;" in BATCHES_JS
    assert "function batchReturnAllowedByLine()" in BATCHES_JS
    assert "function syncBatchManagementButtons()" in BATCHES_JS
    assert "'aria-busy', 'true'" in BATCHES_JS
    assert BATCHES_JS.count('syncBatchManagementButtons();') >= 3
    assert 'syncActiveBatchReturn();' in BATCHES_JS
    assert 'syncBatchManagementButtons();' in STATUS_JS


def test_boot_prefetch_and_return_button_pending():
    """Сплэш не открывает UI до готовых панелей; клик не прячет стрелку."""
    # Стартовые константы и флаги готовности.
    assert "const BOOT_INTERVAL        = 80;" in CORE_JS
    assert "const UI_READY_TIMEOUT   = 8000;" in CORE_JS
    assert "const UI_READY_CHECK_INT = 40;" in CORE_JS
    assert "batchListRendered:   false" in CORE_JS
    assert "thresholdsRendered:  false" in CORE_JS
    assert "state.batchListRendered" in BOOT_JS
    assert "state.thresholdsRendered" in BOOT_JS
    assert "if (typeof fetchArchiveSettings === 'function')" in BOOT_JS
    assert "if (typeof fetchOperatorDetails === 'function')" in BOOT_JS
    assert "}, 180);" in BOOT_JS and "}, 40);" in BOOT_JS
    assert "transition: opacity 0.18s var(--ease);" in BASE_CSS
    assert "animation: splashFadeIn 0.25s var(--ease);" in BASE_CSS
    assert "transition: width 0.15s var(--ease);" in BASE_CSS

    # Пороги подтягиваются под сплэшем, а не после показа UI.
    assert "state.bootDone || !state.splashActive" in THRESHOLDS_JS
    assert "state.thresholdsRendered = true;" in THRESHOLDS_JS
    assert "if (typeof checkUiReady === 'function') checkUiReady();" in THRESHOLDS_JS

    # Список партий: одна вставка DOM + кэш, без перерисовки на каждый тик.
    assert "document.createDocumentFragment()" in BATCHES_JS
    status_update = BATCHES_JS.split("function updateBatchStatus", 1)[1].split(
        "function setBatchLoading", 1
    )[0]
    assert "if (!selected || !state.batchListRendered)" in status_update
    assert "list.replaceChildren(fragment);" in BATCHES_JS
    assert "batchListRenderKey === key" in BATCHES_JS
    assert "function markBatchListRendered()" in BATCHES_JS
    assert "refreshBatchesBusy" in BATCHES_JS
    assert "batchLoadingDepth" in BATCHES_JS
    assert "opacity: 0.88;" in BATCHES_CSS
    assert "transition: opacity 90ms linear;" in BATCHES_CSS

    # Pending запроса = кнопка видима, но заблокирована.
    assert "const placeAvailable = batchReturnAllowedByLine();" in BATCHES_JS
    assert "const clickable = batchReturnAvailable();" in BATCHES_JS
    assert "button.disabled = !clickable;" in BATCHES_JS
    assert "button.setAttribute('aria-busy', 'true');" in BATCHES_JS
    assert "Возврат к списку партий: загрузка" in BATCHES_JS
    assert ".stats-back-btn:disabled { opacity: 0.72; }" in BATCHES_CSS
    assert "@keyframes backArrowBusy" in BATCHES_CSS

    # Все изменённые ассеты получили новые версии.
    for ref in (
        "base.css?v=47", "batches.css?v=60", "controls.css?v=89",
        "camera.css?v=63", "cameras.js?v=52", "diagnostics.js?v=62", "motion.css?v=42",
        "yolo-feedback.css?v=17", "jog.js?v=47",
        "operator.css?v=21", "operator.js?v=9", "core.js?v=76", "boot.js?v=35", "status.js?v=81",
        "controls.js?v=65", "bootstrap.js?v=46",
        "thresholds.js?v=35", "archive.css?v=14", "archive.js?v=9",
        "batches.js?v=37", "yolo-feedback.js?v=11",
    ):
        assert ref in INDEX_HTML, ref

def test_no_native_tooltips_in_active_hmi():
    """Белые браузерные окна при наведении убраны: ни title, ни .title."""
    assert ' title="' not in INDEX_HTML
    assert " title='" not in INDEX_HTML
    for js in sorted((UI / "static" / "js").glob("*.js")):
        source = js.read_text(encoding="utf-8")
        assert 'title="' not in source, js.name
        assert "title='" not in source, js.name
        assert not re.search(r"\.title\s*=", source), js.name
        assert "setAttribute('title'" not in source, js.name
        assert 'setAttribute("title"' not in source, js.name

def test_operator_switch_modal_controls_are_clear_and_ordered():
    """Смена оператора: порядок действий — сохранить, отмена; окно закрывает
    только «ОТМЕНА» в подвале, без дубля-крестика в шапке."""
    modal = INDEX_HTML.split('id="operator-modal"', 1)[1].split(
        '<script src=', 1
    )[0]
    actions = modal.split('class="operator-actions"', 1)[1].split('</div>', 1)[0]
    operator_css = (UI / "static" / "css" / "operator.css").read_text(encoding="utf-8")
    cross_rule = operator_css.split('.operator-cross-icon {', 1)[1].split('}', 1)[0]

    assert 'id="operator-modal-close"' not in modal
    assert 'operator-close-btn' not in modal
    assert '&times;' not in modal
    assert "function createOperatorCrossIcon()" in OPERATOR_JS
    assert "removeBtn.appendChild(createOperatorCrossIcon());" in OPERATOR_JS
    assert "Укажите ФИО оператора (доступно до начала текущей партии)" not in OPERATOR_JS
    assert "els.operatorModalSubtitle.classList.toggle('is-hidden', !mandatory);" in OPERATOR_JS
    assert "operatorModal.classList.toggle('is-switch-mode', !mandatory);" in OPERATOR_JS
    assert actions.index('id="operator-submit-btn"') < actions.index('id="operator-cancel-btn"')
    assert "width: 14px;" in cross_rule and "height: 14px;" in cross_rule
    assert "stroke: currentColor;" in cross_rule and "stroke-linecap: round;" in cross_rule
    head_rule = operator_css.split(
        ".operator-modal.is-switch-mode .operator-head {", 1
    )[1].split("}", 1)[0]
    body_rule = operator_css.split(".operator-body {", 1)[1].split("}", 1)[0]
    saved_list_rule = operator_css.split(".operator-saved-list {", 1)[1].split("}", 1)[0]
    actions_rule = operator_css.split(".operator-actions {", 1)[1].split("}", 1)[0]
    assert "align-items: center;" in head_rule
    assert "padding: 6px 16px 12px;" in body_rule and "gap: 8px;" in body_rule
    assert "padding-right" not in saved_list_rule
    assert "border-top" not in actions_rule and "padding-top" not in actions_rule
    assert ".btn:not(.btn-icon):not(.btn-icon-action)" in CONTROLS_CSS


def test_footer_action_icons_and_operator_chip():
    """Чип открывает смену оператора; сервисные кнопки — иконки."""
    assert 'id="operator-change-btn"' not in INDEX_HTML
    assert '>СМЕНИТЬ<' not in INDEX_HTML
    chip = INDEX_HTML.split('id="operator-chip"', 1)[1].split("</div>", 1)[0]
    assert 'role="button"' in chip
    assert 'tabindex="0"' in chip
    assert 'aria-haspopup="dialog"' in chip
    assert 'operator-chip-icon' in chip
    assert chip.index('operator-chip-icon') < chip.index('operator-chip-name')
    assert 'operator-chip-edit' not in INDEX_HTML
    assert 'cx="8" cy="4.8" r="2.4"' in chip
    assert "const hasOpenBatch = state.batchSelected === true;" in OPERATOR_JS
    assert "chipEl.classList.toggle('has-open-batch', hasOpenBatch);" in OPERATOR_JS
    assert "const changed = state.batchSelected !== nextSelected;" in BATCHES_JS
    assert "if (changed) {" in BATCHES_JS
    assert "if (typeof renderOperatorChip === 'function') renderOperatorChip();" in BATCHES_JS
    assert "if (typeof updateYoloFeedbackButtons === 'function')" in BATCHES_JS
    operator_css = (UI / "static" / "css" / "operator.css").read_text(encoding="utf-8")
    assert '.operator-chip.has-open-batch,' in operator_css
    assert 'border-color: transparent;' in operator_css
    operator_group_rule = operator_css.split('.right-panel-operator {', 1)[1].split('}', 1)[0]
    operator_chip_rule = operator_css.split('.operator-chip {', 1)[1].split('}', 1)[0]
    operator_name_rule = operator_css.split('.operator-chip-name {', 1)[1].split('}', 1)[0]
    operator_icon_rule = operator_css.split('\n.operator-chip-icon {', 1)[1].split('}', 1)[0]
    assert 'width: 100%;' in operator_group_rule
    assert 'width: 100%;' in operator_chip_rule
    assert 'height: 44px;' in operator_chip_rule
    assert 'border-radius: 7px;' in operator_chip_rule
    assert 'border: none;' in operator_chip_rule
    assert 'flex: 1 1 auto;' in operator_name_rule
    assert 'max-width: none;' in operator_name_rule
    assert 'text-align: center;' in operator_name_rule
    assert 'position: absolute;' in operator_icon_rule
    assert 'width: 30px;' in operator_icon_rule
    assert 'border-radius: 7px;' in operator_icon_rule
    assert 'background: var(--bg-1);' in operator_icon_rule
    assert "els.operatorChip.addEventListener('click'" in OPERATOR_JS
    assert "event.key !== 'Enter' && event.key !== ' '" in OPERATOR_JS
    assert "openOperatorModal(state.operatorName ? 'switch' : 'login')" in OPERATOR_JS
    assert 'operatorSwitchVisible' not in OPERATOR_JS

    main = INDEX_HTML.split('id="btn-main"', 1)[1].split("</button>", 1)[0]
    footer = INDEX_HTML.split('<footer class="footer"', 1)[1].split("</footer>", 1)[0]
    services = footer.split('class="footer-services"', 1)[1].split(
        '<button id="btn-exit"', 1
    )[0]
    exit_btn = footer.split('id="btn-exit"', 1)[1].split("</button>", 1)[0]
    stop_btn = footer.split('id="btn-stop"', 1)[1].split("</button>", 1)[0]
    right_panel = INDEX_HTML.split('<aside id="stats-panel"', 1)[1].split("</aside>", 1)[0]
    assert '<header class="app-header"' not in INDEX_HTML
    assert 'id="btn-exit"' in footer and 'id="btn-exit"' not in services
    assert 'id="operator-status-group"' in right_panel
    assert 'id="operator-chip"' in right_panel
    assert 'id="operator-status-group"' not in footer
    assert right_panel.index('id="operator-status-group"') < right_panel.index('id="thresholds-panel"')
    assert services.index('id="yolo-export-group"') < services.index('id="archive-settings-group"')
    assert 'app-header-brand' not in INDEX_HTML
    assert 'КОНВЕЙЕРНЫЙ КОНТРОЛЬ' not in INDEX_HTML
    for gone in (
        'id="btn-start"', 'id="btn-pause"', 'id="btn-resume"',
        'control-icon-ring', 'exit-glyph', 'stop-glyph', 'glyph-exit',
    ):
        assert gone not in INDEX_HTML, gone
    assert 'data-command="start"' in main
    assert 'data-command="stop"' in footer
    assert 'data-command="exit"' in exit_btn
    assert main.count('class="control-glyph') == 3
    assert 'class="control-glyph' not in exit_btn
    assert stop_btn.count('class="control-glyph') == 1
    assert 'id="glyph-start"' in main
    assert 'id="glyph-lock"' not in INDEX_HTML
    assert 'CONTROL_GLYPHS = {' in CONTROLS_JS
    assert "lock: 'glyph-lock'" not in CONTROLS_JS
    assert "exit: 'glyph-exit'" not in CONTROLS_JS
    assert 'M4.2 2.8L13 8L4.2 13.2V2.8Z' in main
    assert 'id="glyph-stop"' in stop_btn
    assert 'aria-label="ПУСК"' in main
    assert 'aria-label="СТОП"' in stop_btn
    assert 'aria-label="ВЫХОД"' in exit_btn
    assert '<svg class="btn-svg footer-exit-icon" viewBox="0 0 24 24"' in exit_btn
    assert '>ВЫХОД<' not in exit_btn and 'btn-exit-label' not in INDEX_HTML
    assert '×' not in exit_btn and '✕' not in exit_btn and '✖' not in exit_btn
    assert 'modal-glyph' in INDEX_HTML
    assert 'exitLabel' not in CONTROLS_JS
    assert 'els.btnExit.textContent' not in CONTROLS_JS

    archive = INDEX_HTML.split('id="archive-settings-open"', 1)[1].split("</button>", 1)[0]
    yolo = INDEX_HTML.split('id="yolo-export-open"', 1)[1].split("</button>", 1)[0]
    assert 'footer-service-button' in archive and '<svg class="btn-svg"' in archive
    assert 'aria-label="Настройки архива партий"' in archive
    assert 'M2.5 5.5a1 1 0 0 1 1-1h3l1.5 2h5' not in archive
    assert 'footer-service-button-label' not in archive
    assert 'АРХИВ</span>' not in archive
    assert 'btn-icon-action' not in archive
    assert 'footer-service-button' in yolo and 'btn-icon-action' not in yolo
    assert '<span class="yolo-wordmark-icon" aria-hidden="true">YOLO</span>' in yolo
    footer_button = CONTROLS_CSS.split('.btn.footer-service-button {', 1)[1].split('}', 1)[0]
    assert 'width: var(--footer-control-button-size);' in footer_button
    assert 'min-width: var(--footer-control-button-size);' in footer_button
    assert 'height: 40px;' in footer_button
    assert '--footer-control-button-size: 68px;' in CONTROLS_CSS
    assert '--footer-control-button-size: 58px;' in CONTROLS_CSS
    assert '.footer-action-group.is-entering' in CONTROLS_CSS
    assert '.footer-action-group.is-leaving' in CONTROLS_CSS
    assert 'function setFooterActionVisibility(group, visible)' in CONTROLS_JS
    assert '<svg' not in yolo
    assert 'yolo-detection-icon' not in yolo
    assert 'M3 6V3.5h2.5M10.5 3.5H13V6' not in yolo
    assert 'id="yolo-queue-count"' in yolo
    assert 'YOLO ·' not in yolo
    assert "exportBtn.textContent = `YOLO" not in YOLO_JS
    assert "yolo-queue-count" in YOLO_JS


def test_operator_moves_above_batch_summary_when_batch_selected():
    """При выбранной партии оператор первой строкой идёт над сводкой партии."""
    operator_css = (UI / "static" / "css" / "operator.css").read_text(encoding="utf-8")
    batch_status = BATCHES_JS.split("function updateBatchStatus(batch)", 1)[1].split(
        "function setBatchLoading", 1
    )[0]

    assert "statsPanel.classList.toggle('has-selected-batch', selected);" in batch_status
    assert batch_status.index("statsPanel.classList.toggle('has-selected-batch', selected);") < batch_status.index(
        "const cycleStats = document.getElementById('stats-summary');"
    )
    operator_order = operator_css.split(
        "#stats-panel.has-selected-batch > #operator-status-group {", 1
    )[1].split("}", 1)[0]
    assert "order: -1;" in operator_order


def test_footer_places_controls_left_services_center_and_exit_right():
    """Цикл слева, оператор в правой панели, сервисы по центру, выход справа."""
    footer = INDEX_HTML.split('<footer class="footer"', 1)[1].split("</footer>", 1)[0]
    footer_left = footer.split('class="footer-left"', 1)[1].split(
        '<div class="footer-services">', 1
    )[0]
    controls = footer_left.split(
        'class="buttons footer-controls footer-controls-left"', 1
    )[1].split("</div>", 1)[0]
    services = footer.split('class="footer-services"', 1)[1].split(
        '<button id="btn-exit"', 1
    )[0]
    exit_btn = footer.split('id="btn-exit"', 1)[1].split("</button>", 1)[0]
    right_panel = INDEX_HTML.split('<aside id="stats-panel"', 1)[1].split("</aside>", 1)[0]
    assert controls.count('<button ') == 2
    assert 'id="btn-main"' in controls and 'id="btn-stop"' in controls
    assert 'data-command="stop"' in controls
    assert 'id="operator-status-group"' not in footer_left
    assert 'id="operator-status-group"' not in services
    assert 'id="operator-status-group"' in right_panel
    assert 'id="operator-chip"' in right_panel
    assert right_panel.index('id="operator-status-group"') < right_panel.index('id="batch-id-input"')
    assert services.index('id="yolo-export-group"') < services.index('id="archive-settings-group"')
    assert 'data-command="exit"' in exit_btn
    assert 'aria-label="ВЫХОД"' in exit_btn
    assert footer.index('class="footer-services"') < footer.index('id="btn-exit"')
    assert footer.rstrip().endswith('</button>')
    assert '<header class="app-header"' not in INDEX_HTML

    operator_css = (UI / "static" / "css" / "operator.css").read_text(encoding="utf-8")
    assert '.right-panel-operator {' in operator_css
    assert '.footer-operator {' not in operator_css
    assert '.header-operator {' not in operator_css

    assert 'grid-template-rows: minmax(0, 1fr) var(--footer-h);' in BASE_CSS
    assert '.app-header {' not in BASE_CSS
    assert '.body {' in BASE_CSS and 'grid-row: 1;' in BASE_CSS
    footer_rule = CONTROLS_CSS.split('.footer {', 1)[1].split('}', 1)[0]
    left_region_rule = CONTROLS_CSS.split('.footer-left {', 1)[1].split('}', 1)[0]
    left_rule = CONTROLS_CSS.split('.footer-controls-left {', 1)[1].split('}', 1)[0]
    service_rule = CONTROLS_CSS.split('.footer > .footer-services {', 1)[1].split('}', 1)[0]
    exit_position_rule = CONTROLS_CSS.split('.footer > .footer-exit-control {', 1)[1].split('}', 1)[0]
    assert 'grid-row: 2;' in footer_rule
    assert 'display: grid;' in footer_rule
    assert 'grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);' in footer_rule
    assert 'padding: 0 var(--margin);' in footer_rule
    assert 'grid-column: 1;' in left_region_rule and 'display: flex;' in left_region_rule
    assert 'gap: 12px;' in left_region_rule
    assert '--control-button-size: var(--footer-control-button-size);' in left_rule
    assert '--footer-control-button-size: 68px;' in footer_rule
    assert '--control-button-gap: 12px;' in left_rule
    assert 'width: calc(2 * var(--control-button-size) + var(--control-button-gap));' in left_rule
    assert 'height: 40px;' in left_rule
    assert 'grid-column: 2;' in service_rule and 'justify-self: center;' in service_rule
    assert 'grid-column: 3;' in exit_position_rule and 'justify-self: end;' in exit_position_rule

    yolo_rule = YOLO_CSS.split('.footer-yolo {', 1)[1].split('}', 1)[0]
    archive_group_rule = CONTROLS_CSS.split('.footer-archive {', 1)[1].split('}', 1)[0]
    assert 'border-left' not in yolo_rule + archive_group_rule
    assert 'padding-left' not in yolo_rule + archive_group_rule

    assert ".btn.control-btn {" in CONTROLS_CSS
    assert "width: 68px;" in CONTROLS_CSS and "height: 40px;" in CONTROLS_CSS
    assert "min-width: 68px;" in CONTROLS_CSS
    assert "width: 58px;" in CONTROLS_CSS
    exit_rule = CONTROLS_CSS.split('.btn.footer-exit-control {', 1)[1].split('}', 1)[0]
    assert 'flex: 0 0 var(--footer-control-button-size);' in exit_rule
    assert 'width: var(--footer-control-button-size);' in exit_rule
    assert 'min-width: var(--footer-control-button-size);' in exit_rule
    assert 'height: 40px;' in exit_rule
    assert '--btn-bg: var(--bad-bg);' in exit_rule
    assert '.footer { --footer-control-button-size: 58px; }' in CONTROLS_CSS
    icon_rule = CONTROLS_CSS.split('.btn-svg.footer-exit-icon {', 1)[1].split('}', 1)[0]
    assert 'width: 22px;' in icon_rule and 'height: 22px;' in icon_rule
    assert "--footer-h:     58px;" in BASE_CSS
    assert "var(--radius-md)" not in CONTROLS_CSS
    assert ">ПАУЗА<" not in INDEX_HTML and ">ПРОДОЛЖИТЬ<" not in INDEX_HTML
    assert 'controls.css?v=89' in INDEX_HTML
    assert 'yolo-feedback.css?v=17' in INDEX_HTML
    assert 'operator.css?v=21' in INDEX_HTML


def test_exit_button_uses_door_icon_animation_and_batch_guard():
    """Иконка выхода стоит справа, анимируется и скрыта при выбранной партии."""
    footer = INDEX_HTML.split('<footer class="footer"', 1)[1].split("</footer>", 1)[0]
    exit_btn = footer.split('id="btn-exit"', 1)[1].split("</button>", 1)[0]
    assert 'footer-exit-control footer-action-group is-hidden' in exit_btn
    assert 'data-command="exit"' in exit_btn
    assert 'aria-label="ВЫХОД"' in exit_btn
    assert '<svg class="btn-svg footer-exit-icon" viewBox="0 0 24 24"' in exit_btn
    assert 'btn-exit-label' not in INDEX_HTML and '>ВЫХОД<' not in exit_btn
    assert 'class="control-glyph' not in exit_btn
    assert '×' not in exit_btn and '✕' not in exit_btn and '✖' not in exit_btn
    assert 'ПРИНУДИТЕЛЬНЫЙ ВЫХОД' not in CONTROLS_JS
    assert "setFooterActionVisibility(els.btnExit, exitVisible);" in CONTROLS_JS
    assert "const exitVisible = !hasSelectedBatch && !state.splashActive;" in CONTROLS_JS
    assert "!exitVisible\n            || controls.exit" in CONTROLS_JS
    assert "if (path === '/api/exit' && state.batchSelected) return null;" in CONTROLS_JS
    assert "if (els.btnExit.disabled || state.batchSelected) return;" in CONTROLS_JS
    assert "!state.batchSelected\n                && els.btnExit" in BOOTSTRAP_JS
    assert "setFooterActionVisibility(group, visible)" in CONTROLS_JS
    assert "const FOOTER_ACTION_ENTER_DURATION_MS = 360;" in CONTROLS_JS
    assert "const FOOTER_ACTION_LEAVE_DURATION_MS = 320;" in CONTROLS_JS
    assert "FOOTER_ACTION_ENTER_DURATION_MS" in CONTROLS_JS
    assert "FOOTER_ACTION_LEAVE_DURATION_MS" in CONTROLS_JS
    assert "--button-enter-duration: 360ms;" in BASE_CSS
    assert "--button-exit-duration: 320ms;" in BASE_CSS
    assert "--button-enter-duration: 1ms;" in CONTROLS_CSS
    assert "--button-exit-duration: 1ms;" in CONTROLS_CSS
    assert '.footer-action-group.is-entering' in CONTROLS_CSS
    assert '.footer-action-group.is-leaving' in CONTROLS_CSS
    assert 'animation: footerActionEnter var(--button-enter-duration) var(--button-enter-ease)' in CONTROLS_CSS
    assert 'animation: footerActionLeave var(--button-exit-duration) var(--button-exit-ease)' in CONTROLS_CSS
    assert "await submitControl('/api/exit');" in CONTROLS_JS
    assert 'controls.css?v=89' in INDEX_HTML

    shared_hover = CONTROLS_CSS.split('.btn:hover:not(:disabled) {', 1)[1].split('}', 1)[0]
    assert 'background: var(--btn-invert);' in shared_hover
    assert 'border-color: var(--btn-invert);' in shared_hover
    assert 'color: var(--btn-invert-text);' in shared_hover
    shared_active = CONTROLS_CSS.split('.btn:active:not(:disabled) {', 1)[1].split('}', 1)[0]
    assert 'transform: scale(0.97);' in shared_active
    assert '.footer-exit-control:hover:not(:disabled)' not in CONTROLS_CSS
    assert '.footer-exit-control:active:not(:disabled)' not in CONTROLS_CSS


def test_morph_glyph_set_and_transition():
    """Залитые глифы без колец + плавное превращение кнопок."""
    assert '.control-glyph {' in CONTROLS_CSS
    assert 'fill: currentColor;' in CONTROLS_CSS
    assert 'transform: rotate(-100deg) scale(0.5);' in CONTROLS_CSS
    assert '.control-glyph.is-active {' in CONTROLS_CSS
    assert 'transform: rotate(0deg) scale(1);' in CONTROLS_CSS
    assert '.control-btn.is-switching {' in CONTROLS_CSS
    assert '@keyframes controlMorph' in CONTROLS_CSS
    assert 'prefers-reduced-motion' in CONTROLS_CSS
    assert 'animation: none;' in CONTROLS_CSS
    assert '.modal-glyph {' in CONTROLS_CSS
    controls = INDEX_HTML.split('class="buttons footer-controls footer-controls-left"', 1)[1].split("</div>", 1)[0]
    assert 'circle' not in controls

    assert 'function setControlCommand(' in CONTROLS_JS
    assert "btn.dataset.command !== command" in CONTROLS_JS
    assert "classList.add('is-switching')" in CONTROLS_JS
    assert "CONTROL_GLYPHS[glyph]" in CONTROLS_JS
    assert "CONTROL_LABELS[mainCommand]" in CONTROLS_JS
    assert "'/api/' + command" in CONTROLS_JS
    assert "await submitControl('/api/exit');" in CONTROLS_JS
    assert "await submitControl('/api/' + els.btnStop.dataset.command);" in CONTROLS_JS
    assert "controls[mainCommand] !== true" in CONTROLS_JS
    assert "els.btnMain.classList.toggle('btn-warn', mainCommand === 'pause');" in CONTROLS_JS
    assert "els.btnMain.classList.toggle('btn-ok', mainCommand !== 'pause');" in CONTROLS_JS
    assert "els.btnMain.className = 'btn control-btn '" not in CONTROLS_JS



def test_cycle_controls_hidden_without_selected_batch():
    """Без партии скрыты ПУСК/ПАУЗА/ПРОДОЛЖИТЬ и СТОП."""
    assert "const hasSelectedBatch = state.batchSelected === true;" in CONTROLS_JS
    assert "const hideCycleControls = !hasSelectedBatch;" in CONTROLS_JS
    assert "const hideMainControl = hideCycleControls;" in CONTROLS_JS
    assert "els.btnMain.hidden = true;" in CONTROLS_JS
    assert "els.btnMain.hidden = false;" in CONTROLS_JS
    assert "els.btnMain.classList.add('is-hidden');" in CONTROLS_JS
    assert "els.btnMain.classList.remove('is-hidden');" in CONTROLS_JS
    assert "animateControlDismiss(els.btnMain, () => {" in CONTROLS_JS
    assert "els.btnMain.setAttribute('aria-hidden', 'true');" in CONTROLS_JS
    assert 'const stopAvailable = cycleStopAvailable(lineState);' in CONTROLS_JS
    assert 'els.btnStop.hidden = hideCycleControls;' in CONTROLS_JS
    assert "els.btnStop.classList.toggle('is-hidden', hideCycleControls);" in CONTROLS_JS
    assert 'els.btnStop.disabled = !stopEnabled;' in CONTROLS_JS
    assert "setControlCommand(els.btnStop, 'stop', CONTROL_LABELS.stop, 'stop');" in CONTROLS_JS
    assert 'id="btn-stop"' in INDEX_HTML and 'aria-label="СТОП"' in INDEX_HTML
    assert 'data-stop-state="hidden" hidden' in INDEX_HTML
    assert 'id="btn-main"' in INDEX_HTML and 'hidden disabled' in INDEX_HTML
    assert "els.btnMain.setAttribute('tabindex', '-1');" in CONTROLS_JS
    assert "els.btnStop.setAttribute('tabindex', '-1');" in CONTROLS_JS
    assert "            hideMainControl\n            || pending" in CONTROLS_JS
    assert "is-batch-locked" not in CONTROLS_JS
    assert "ПУСК ЗАБЛОКИРОВАН" not in CONTROLS_JS
    assert "startLockPress" not in CONTROLS_CSS
    assert "CONTROL_GLYPHS.lock" not in CONTROLS_JS
    assert "&& !els.btnMain.hidden" in BOOTSTRAP_JS
    assert "&& !els.btnMain.disabled" in BOOTSTRAP_JS
    assert 'bootstrap.js?v=46' in INDEX_HTML
    footer = INDEX_HTML.split('<footer class="footer"', 1)[1].split("</footer>", 1)[0]
    controls = footer.split('class="buttons footer-controls footer-controls-left"', 1)[1].split("</div>", 1)[0]
    assert controls.count('<button ') == 2
    assert 'id="btn-stop"' in controls
    assert 'id="btn-exit"' in footer
    assert 'footer-exit-control footer-action-group is-hidden' in footer
    assert 'bootstrap.js?v=46' in INDEX_HTML

def test_stop_uses_reserved_non_overlapping_slot_during_transitions():
    """СТОП стоит в отдельном слоте и не пересекается с ПУСК при появлении/уходе."""
    stop_base = CONTROLS_CSS.split(
        ".footer-controls-left > .footer-stop-control {", 1
    )[1].split("}", 1)[0]
    main_rule = CONTROLS_CSS.split(
        ".footer-controls-left > #btn-main {", 1
    )[1].split("}", 1)[0]
    stop_visible = CONTROLS_CSS.split(
        '.footer-controls-left > .footer-stop-control[data-stop-state="visible"] {', 1
    )[1].split("}", 1)[0]
    stop_behind = CONTROLS_CSS.split(
        '.footer-controls-left > .footer-stop-control[data-stop-state="behind"] {', 1
    )[1].split("}", 1)[0]
    retracting = CONTROLS_CSS.split(
        '.footer-controls-left > .footer-stop-control[data-stop-state="retracting"] {', 1
    )[1].split("}", 1)[0]

    assert "left: calc(var(--control-button-size) + var(--control-button-gap));" in stop_base
    assert "z-index: 1;" in stop_base
    assert "transform: translateY(5px) scale(0.96);" in stop_base
    assert "opacity: 0;" in stop_base and "visibility: hidden;" in stop_base
    assert "pointer-events: none;" in stop_base
    assert "transform var(--button-exit-duration) var(--button-exit-ease)" in stop_base
    assert "opacity var(--button-exit-duration) var(--button-exit-ease)" in stop_base
    assert "left: 0;" in main_rule and "z-index: 2;" in main_rule
    assert "transform: translateY(0) scale(1);" in stop_visible
    assert "opacity: 1;" in stop_visible and "visibility: visible;" in stop_visible
    assert "pointer-events: auto;" in stop_visible
    assert "transform var(--button-enter-duration) var(--button-enter-ease)" in stop_visible
    assert "opacity var(--button-enter-duration) var(--button-enter-ease)" in stop_visible
    assert "transform: translateY(5px) scale(0.96);" in stop_behind
    assert "translateX" not in stop_base + stop_visible + stop_behind + retracting
    assert "pointer-events: none;" in retracting and "visibility: visible;" in retracting
    assert "isolation: isolate;" in CONTROLS_CSS.split('.footer-controls-left {', 1)[1].split('}', 1)[0]
    assert "--control-button-gap: 12px;" in CONTROLS_CSS
    assert "--control-button-size: 58px;" in CONTROLS_CSS
    assert "transition-duration: 1ms;" in CONTROLS_CSS

    hidden_state = CONTROLS_CSS.split(
        '.footer-controls-left > .footer-stop-control[data-stop-state="hidden"] {', 1
    )[1].split('}', 1)[0]
    assert 'display: none !important;' in hidden_state
    assert "const stopVisualState = !hasSelectedBatch" in CONTROLS_JS
    assert "? 'hidden'" in CONTROLS_JS
    assert "stopRevealTimer !== null ? 'behind'" in CONTROLS_JS
    assert "stopRetractTimer !== null ? 'retracting'" in CONTROLS_JS
    assert ": stopAvailable ? 'visible' : 'behind';" in CONTROLS_JS
    assert "els.btnStop.dataset.stopState = stopVisualState;" in CONTROLS_JS
    assert "els.btnStop.setAttribute('aria-hidden', 'true');" in CONTROLS_JS
    assert "els.btnStop.setAttribute('tabindex', '-1');" in CONTROLS_JS
    assert 'data-stop-state="hidden"' in INDEX_HTML


def test_stop_reveals_after_start_morphs_into_pause():
    """СТОП начинает проявляться в отдельном слоте только после morph ПУСК → ПАУЗА."""
    assert "const CONTROL_MORPH_DURATION_MS = 460;" in CONTROLS_JS
    assert "function scheduleStopRevealAfterPauseMorph(duration = controlMorphDurationMs())" in CONTROLS_JS
    assert "previousMainCommand === 'start'" in CONTROLS_JS
    assert "mainCommand === 'pause'" in CONTROLS_JS
    assert "animateMainEntrance" in CONTROLS_JS
    assert "scheduleStopRevealAfterPauseMorph(mainTransitionDuration);" in CONTROLS_JS
    assert "}, duration);" in CONTROLS_JS
    assert "function controlMorphDurationMs()" in CONTROLS_JS
    assert "return reducedMotionRequested() ? 0 : CONTROL_MORPH_DURATION_MS;" in CONTROLS_JS
    assert "if (!state.batchSelected || !cycleStopAvailable(state.lineState)) return;" in CONTROLS_JS
    assert "els.btnStop.dataset.stopState = stopVisualState;" in CONTROLS_JS
    assert "animation: controlMorph 460ms" in CONTROLS_CSS


def test_stop_retracts_after_main_button_returns_to_start():
    """СТОП остаётся в своем слоте во время morph, затем отдельно затухает."""
    assert "function scheduleStopRetractAfterStartMorph(duration = controlMorphDurationMs())" in CONTROLS_JS
    assert "['pause', 'resume'].includes(previousMainCommand)" in CONTROLS_JS
    assert "mainCommand === 'start'" in CONTROLS_JS
    assert "const stopWasVisible = ['visible', 'retracting'].includes(" in CONTROLS_JS
    assert "scheduleStopRetractAfterStartMorph(mainTransitionDuration);" in CONTROLS_JS
    assert "stopRetractTimer !== null ? 'retracting'" in CONTROLS_JS
    retracting = CONTROLS_CSS.split(
        '.footer-controls-left > .footer-stop-control[data-stop-state="retracting"] {', 1
    )[1].split('}', 1)[0]
    assert 'pointer-events: none;' in retracting
    assert 'visibility: visible;' in retracting
    assert "['pause', 'resume'].includes(previousMainCommand)" in CONTROLS_JS


def test_start_button_appears_with_animation_when_batch_is_selected():
    """После выбора партии ПУСК возникает анимированно, не скачком."""
    assert "const CONTROL_ENTRANCE_DURATION_MS = 360;" in CONTROLS_JS
    assert "wasMainHidden || wasMainDisappearing" in CONTROLS_JS
    assert "function animateControlEntrance(btn)" in CONTROLS_JS
    assert "if (animateMainEntrance) animateControlEntrance(els.btnMain);" in CONTROLS_JS
    assert "btn.classList.add('is-appearing');" in CONTROLS_JS
    assert ".control-btn.is-appearing" in CONTROLS_CSS
    assert "animation: controlAppear var(--button-enter-duration) var(--button-enter-ease)" in CONTROLS_CSS
    assert "@keyframes controlAppear" in CONTROLS_CSS
    assert "return reducedMotionRequested() ? 0 : CONTROL_ENTRANCE_DURATION_MS;" in CONTROLS_JS
    assert ".control-btn.is-switching,\n    .control-btn.is-appearing,\n    .control-btn.is-disappearing,\n    .footer-action-group.is-entering,\n    .footer-action-group.is-leaving { animation: none; }" in CONTROLS_CSS


def test_start_button_disappears_when_returning_to_batch_list():
    """При возврате к списку ПУСК сначала сворачивается, затем скрывается."""
    assert "const CONTROL_DISMISS_DURATION_MS = 320;" in CONTROLS_JS
    assert "function animateControlDismiss(btn, onComplete)" in CONTROLS_JS
    assert "btn.classList.add('is-disappearing');" in CONTROLS_JS
    assert "if (!state.batchSelected) {" in CONTROLS_JS
    assert "els.btnMain.hidden = true;" in CONTROLS_JS
    assert "CONTROL_DISMISS_DURATION_MS" in CONTROLS_JS
    assert ".control-btn.is-disappearing" in CONTROLS_CSS
    assert "animation: controlDismiss var(--button-exit-duration) var(--button-exit-ease)" in CONTROLS_CSS
    assert "@keyframes controlDismiss" in CONTROLS_CSS


def test_exit_and_stop_are_distinct_controls():
    """ВЫХОД не подменяет СТОП и доступен только без выбранной партии."""
    assert "function cycleStopAvailable(lineState = state.lineState)" in CONTROLS_JS
    assert "return lineState === 'RUNNING' || lineState === 'PAUSED';" in CONTROLS_JS
    assert "CONTROL_LABELS = {" in CONTROLS_JS and "exit: 'ВЫХОД'" in CONTROLS_JS
    assert "await submitControl('/api/exit');" in CONTROLS_JS
    assert "await submitControl('/api/' + els.btnStop.dataset.command);" in CONTROLS_JS
    assert "if (path === '/api/exit' && state.batchSelected) return null;" in CONTROLS_JS
    assert 'id="btn-stop"' in INDEX_HTML and 'id="btn-exit"' in INDEX_HTML
    assert '<header class="app-header"' not in INDEX_HTML
    assert "btnStop:" in CORE_JS and "btnStart:" not in CORE_JS
    assert "btnMain:" in CORE_JS and "btnExit:" in CORE_JS
    assert "els.btnStart" not in BOOTSTRAP_JS
    assert "els.btnPause" not in BOOTSTRAP_JS
    assert "!state.batchSelected\n                && els.btnExit" in BOOTSTRAP_JS
    assert "els.btnExit.click();" in BOOTSTRAP_JS
    assert "if (!els.btnStop.disabled) els.btnStop.click();" in BOOTSTRAP_JS
    assert "els.btnMain.dataset.command === 'start'" in BOOTSTRAP_JS
    assert "!els.btnMain.hidden" in BOOTSTRAP_JS
    assert "els.btnExit.dataset.command === 'stop'" not in BOOTSTRAP_JS
    routes_api = (UI / "server" / "routes_api.py").read_text(encoding="utf-8")
    exit_route = routes_api.split('@app.post("/api/exit")', 1)[1].split(
        '@app.post("/api/diagnostics/cameras")', 1
    )[0]
    assert "with server.lock:" in exit_route
    assert "batch_selected = bool(server.batch_selected)" in exit_route
    assert "if batch_selected:" in exit_route and "status_code=409" in exit_route


def test_yolo_feedback_only_without_selected_batch():
    """Отметка, очередь и выгрузка YOLO доступны только вне выбранной партии."""
    eligible = YOLO_JS.split("function yoloJogEligible()", 1)[1].split("}", 1)[0]
    assert "!state.batchSelected" in eligible
    assert "if (!eligible)" in YOLO_JS
    assert "setCameraActionVisibility(markBtn, eligible);" in YOLO_JS
    assert "markBtn.classList.toggle('is-hidden', !eligible);" in YOLO_JS
    assert "setFooterActionVisibility(exportGroup, eligible);" in YOLO_JS
    assert "exportGroup.classList.toggle('is-hidden', !eligible);" in YOLO_JS
    assert "if (!yoloJogEligible() || yoloState.busy) return;" in YOLO_JS
    assert "!yoloJogEligible()" in YOLO_JS.split("async function saveCurrentYoloTask()", 1)[1].split("}", 1)[0]
    assert "if (!yoloJogEligible() || yoloState.busy) return;" in YOLO_JS.split("async function exportYoloZip", 1)[1].split("}", 1)[0]
    assert "if (changed) {" in BATCHES_JS
    assert "updateYoloFeedbackButtons();" in BATCHES_JS.split("function setBatchSlot", 1)[1].split("function markBatchListRendered", 1)[0]


def test_archive_button_is_hidden_when_a_batch_is_selected():
    """Кнопка и разделитель архива скрываются вместе с выбором партии."""
    visible = ARCHIVE_JS.split("function archiveSettingsVisible()", 1)[1].split("\n}", 1)[0]
    update = ARCHIVE_JS.split("function updateArchiveButton()", 1)[1].split("\n}", 1)[0]
    batch_slot = BATCHES_JS.split("function setBatchSlot(", 1)[1].split(
        "function markBatchListRendered", 1
    )[0]

    assert "!state.batchSelected" in visible
    assert "setFooterActionVisibility(group, visible);" in update
    assert "group.classList.toggle('is-hidden', !visible);" in update
    assert "state.batchSelected = nextSelected;" in batch_slot
    assert "updateArchiveButton();" in batch_slot
    assert 'archive.js?v=9' in INDEX_HTML
    assert 'batches.js?v=37' in INDEX_HTML


def test_camera_grid_fills_the_camera_window_including_letterbox():
    """Сетка растягивается по всему окну камеры, включая верхнюю letterbox-полосу."""
    camera_css = (UI / "static" / "css" / "camera.css").read_text(encoding="utf-8")
    cameras_js = (UI / "static" / "js" / "cameras.js").read_text(encoding="utf-8")
    image_rule = camera_css.split(".main-camera {", 1)[1].split("}", 1)[0]
    grid_rule = camera_css.split(".camera-grid {", 1)[1].split("}", 1)[0]
    geometry = cameras_js.split("function syncCameraGridGeometry()", 1)[1].split(
        "function setupCameraGridGeometry()", 1
    )[0]

    assert "object-fit: contain;" in image_rule
    assert "imageRect.width" in geometry and "imageRect.height" in geometry
    assert "naturalWidth" not in geometry and "naturalHeight" not in geometry
    assert "imageOffsetX" not in geometry and "imageOffsetY" not in geometry
    assert "grid.style.left =" in geometry and "grid.style.top =" in geometry
    assert "grid.style.width = `${imageRect.width}px`;" in geometry
    assert "grid.style.height = `${imageRect.height}px`;" in geometry
    assert "image.addEventListener('load', syncCameraGridGeometry);" in cameras_js
    assert "new ResizeObserver(syncCameraGridGeometry)" in cameras_js
    assert "width: 0;" in grid_rule and "height: 0;" in grid_rule
    assert "border: 1px solid rgba(224, 229, 233, 0.48);" not in grid_rule
    assert "border: none;" in grid_rule
    assert "background-origin: border-box;" in grid_rule
    assert "background-clip: padding-box;" in grid_rule
    assert "calc(12.5% - 1px)" in grid_rule
    assert "calc(16.6667% - 1px)" in grid_rule
    assert "background-repeat: no-repeat;" in grid_rule

    grid_button = INDEX_HTML.split('id="grid-toggle"', 1)[1].split("</button>", 1)[0]
    assert 'aria-label="Сетка измерений"' in grid_button
    assert 'class="btn-svg camera-grid-icon"' in grid_button
    assert "<rect" not in grid_button
    assert 'M5 2.5H3.8' not in grid_button
    assert ">СЕТКА" not in grid_button
    toggle_rule = camera_css.split(".camera-grid-toggle {", 1)[1].split("}", 1)[0]
    assert "width: 34px;" in toggle_rule
    assert "min-width: 34px;" in toggle_rule
    icon_rule = camera_css.split(".camera-container .btn-svg {", 1)[1].split("}", 1)[0]
    assert "width: 22px;" in icon_rule
    assert "height: 22px;" in icon_rule
    assert "flex: 0 0 22px;" in icon_rule


def test_rules_models_toggle_from_main_camera_screen():
    """Режимы переключаются кликом по главному кадру, а не отдельной кнопкой."""
    cameras_js = (UI / "static" / "js" / "cameras.js").read_text(encoding="utf-8")
    camera_css = (UI / "static" / "css" / "camera.css").read_text(encoding="utf-8")
    image_markup = INDEX_HTML.split('<img id="main-camera"', 1)[1].split(">", 1)[0]
    setup = cameras_js.split("function setupViewModeControls()", 1)[1].split("\n}", 1)[0]

    assert 'role="button"' in image_markup
    assert 'aria-label="Переключить отображение. Сейчас: правила"' in image_markup
    assert 'tabindex="-1"' in image_markup
    assert 'id="view-mode-toggle"' not in INDEX_HTML
    assert "viewModeToggle" not in CORE_JS and "viewModeToggle" not in cameras_js
    assert "container.addEventListener('click'" in setup
    assert "target.closest('button, a, input, select, textarea')" in setup
    assert "if (!viewModeAllowed()) return;" in setup
    assert "image.addEventListener('keydown'" in setup
    assert "event.key !== 'Enter' && event.key !== ' '" in setup
    assert "mode-toggle-available" in cameras_js
    assert ".camera-container.mode-toggle-available { cursor: pointer; }" in camera_css
    assert "if (viewModeAllowed()) toggleMode();" in BOOTSTRAP_JS
    assert "#view-mode-toggle" not in camera_css and "#view-mode-toggle" not in MOTION_CSS


def test_switching_camera_releases_the_selected_frame_first():
    """Выбор другой камеры освобождает зафиксированный кадр перед переключением."""
    cameras_js = (UI / "static" / "js" / "cameras.js").read_text(encoding="utf-8")
    selection = cameras_js.split("async function selectCamera(role)", 1)[1].split(
        "function navigateCamera", 1
    )[0]

    assert "if (state.selectedAnalysisPending) return;" in selection
    assert "if (state.currentCamera === role) return;" in selection
    assert "if (state.selectedAnalysisActive)" in selection
    release_at = selection.index("await apiPost('/api/diagnostics/selected/release', true)")
    release_guard_at = selection.index("if (!released)")
    switch_at = selection.index("state.currentCamera = role;")
    assert release_at < release_guard_at < switch_at
    assert "state.selectedAnalysisActive = false;" in selection
    assert "state.selectedAnalysisRole = null;" in selection
    assert "requestImmediateStatus();" in selection


def test_analysis_button_uses_the_former_camera_grid_icon():
    """Иконка видоискателя перенесена на анализ кадра; таблица без рамки — у сетки."""
    camera_css = (UI / "static" / "css" / "camera.css").read_text(encoding="utf-8")
    analysis_button = INDEX_HTML.split('id="analyze-selected-frame"', 1)[1].split("</button>", 1)[0]

    assert 'aria-label="Анализ кадра"' in analysis_button
    assert 'aria-pressed="false"' in analysis_button
    assert 'class="btn btn-overlay btn-accent camera-action-btn is-hidden"' in analysis_button
    assert 'aria-hidden="true" tabindex="-1"' in analysis_button
    assert 'class="btn-svg camera-frame-analysis-icon"' in analysis_button
    assert ">АНАЛИЗ КАДРА" not in analysis_button

    analysis_rule = camera_css.split(
        "#analyze-selected-frame,\n#mark-yolo-defect {", 1
    )[1].split("}", 1)[0]
    assert "width: 34px;" in analysis_rule
    assert "min-width: 34px;" in analysis_rule
    assert "flex: 0 0 34px;" in analysis_rule
    assert "padding: 0;" in analysis_rule

    assert "els.analyzeSelectedFrame.textContent =" not in DIAGNOSTICS_JS
    assert "state.selectedAnalysisActive ? 'Вернуть поток' : 'Анализ кадра'" in DIAGNOSTICS_JS
    assert "setAttribute('aria-pressed', state.selectedAnalysisActive ? 'true' : 'false')" in DIAGNOSTICS_JS
    assert "function canStartSelectedFrameAnalysis()" in DIAGNOSTICS_JS
    assert "return state.batchSelected === true" in DIAGNOSTICS_JS
    assert "['IDLE', 'STOPPED'].includes(state.lineState);" in DIAGNOSTICS_JS
    assert "const showAnalysis = canStartAnalysis || state.selectedAnalysisActive;" in DIAGNOSTICS_JS
    assert "if (!state.selectedAnalysisActive && !canStartSelectedFrameAnalysis()) return;" in DIAGNOSTICS_JS
    assert "setCameraActionVisibility(els.analyzeSelectedFrame, showAnalysis);" in DIAGNOSTICS_JS


def test_camera_action_buttons_animate_entry_exit_and_respect_reduced_motion():
    """Анализ и обводка сменяют друг друга в одном месте, с анимацией."""
    camera_css = (UI / "static" / "css" / "camera.css").read_text(encoding="utf-8")
    controls_rule = camera_css.split(".camera-live-controls {", 1)[1].split("}", 1)[0]
    action_rule = camera_css.split(
        ".camera-live-controls .camera-action-btn {", 1
    )[1].split("}", 1)[0]
    assert "display: grid;" in controls_rule
    assert "grid-template-columns: 34px;" in controls_rule
    assert "grid-template-rows: 34px;" in controls_rule
    assert "grid-area: 1 / 1;" in action_rule
    assert ".camera-action-btn.camera-action-entering {\n    z-index: 2;" in camera_css
    assert ".camera-action-btn.camera-action-leaving {\n    z-index: 1;" in camera_css
    assert 'camera-action-btn is-hidden' in INDEX_HTML
    assert "function setCameraActionVisibility(button, visible)" in DIAGNOSTICS_JS
    assert "button.classList.add('camera-action-entering')" in DIAGNOSTICS_JS
    assert "button.classList.add('camera-action-leaving')" in DIAGNOSTICS_JS
    assert "setCameraActionVisibility(markBtn, eligible);" in YOLO_JS
    assert ".camera-live-controls .camera-action-btn.camera-action-entering" in camera_css
    assert ".camera-live-controls .camera-action-btn.camera-action-leaving" in camera_css
    assert "@keyframes cameraActionEnter" in camera_css
    assert "@keyframes cameraActionLeave" in camera_css
    assert "--camera-action-enter-duration: 520ms;" in controls_rule
    assert "--camera-action-leave-duration: 480ms;" in controls_rule
    assert "var(--camera-action-enter-duration) var(--button-enter-ease)" in camera_css
    assert "var(--camera-action-leave-duration) var(--button-exit-ease)" in camera_css
    assert "transform: translate(6px, 4px) scale(0.96);" in camera_css
    assert "const CAMERA_ACTION_ENTER_DURATION_MS = 520;" in DIAGNOSTICS_JS
    assert "const CAMERA_ACTION_LEAVE_DURATION_MS = 480;" in DIAGNOSTICS_JS
    assert "cameraActionAnimationDurationMs(true)" in DIAGNOSTICS_JS
    assert "cameraActionAnimationDurationMs(false)" in DIAGNOSTICS_JS
    assert "@media (prefers-reduced-motion: reduce)" in camera_css
    assert "animation-duration: 1ms;" in camera_css


def test_defect_action_uses_a_pencil_icon():
    """Кнопка отметки дефекта показывает карандаш и сохраняет доступное имя."""
    camera_css = (UI / "static" / "css" / "camera.css").read_text(encoding="utf-8")
    defect_button = INDEX_HTML.split('id="mark-yolo-defect"', 1)[1].split("</button>", 1)[0]

    assert 'aria-label="Отметить дефект"' in defect_button
    assert 'class="btn-svg camera-defect-icon"' in defect_button
    assert 'M8 13.5S3.5 9.5 3.5 6.5a4.5 4.5 0 1 1 9 0c0 3-4.5 7-4.5 7Z' not in defect_button
    assert ">ОТМЕТИТЬ ДЕФЕКТ" not in defect_button

    icon_buttons = camera_css.split(
        "#analyze-selected-frame,\n#mark-yolo-defect {", 1
    )[1].split("}", 1)[0]
    assert "width: 34px;" in icon_buttons
    assert "min-width: 34px;" in icon_buttons
    assert "flex: 0 0 34px;" in icon_buttons


def test_yolo_wordmark_icon_remains_and_fps_is_removed_from_the_ui():
    """Очередь YOLO обозначена wordmark-иконкой; FPS и плашка потока удалены."""
    camera_css = (UI / "static" / "css" / "camera.css").read_text(encoding="utf-8")
    yolo_css = (UI / "static" / "css" / "yolo-feedback.css").read_text(encoding="utf-8")
    queue_button = INDEX_HTML.split('id="yolo-export-open"', 1)[1].split("</button>", 1)[0]

    assert '<span class="yolo-wordmark-icon" aria-hidden="true">YOLO</span>' in queue_button
    assert ".btn-yolo-queue .yolo-wordmark-icon" in yolo_css
    yolo_icon_rule = yolo_css.split(".btn-yolo-queue .yolo-wordmark-icon {", 1)[1].split("}", 1)[0]
    assert "width: 36px;" in yolo_icon_rule and "height: 18px;" in yolo_icon_rule
    assert "flex: 0 0 36px;" in yolo_icon_rule
    assert "font: 800 10px/1 var(--font-ui);" in yolo_icon_rule

    operator_css = (UI / "static" / "css" / "operator.css").read_text(encoding="utf-8")
    operator_icon_rule = operator_css.split("\n.operator-chip-icon {", 1)[1].split("}", 1)[0]
    assert "width: 30px;" in operator_icon_rule
    assert "height: 30px;" in operator_icon_rule
    assert "flex: 0 0 30px;" in operator_icon_rule
    assert "padding: 6px;" in operator_icon_rule
    assert "border-radius: 7px;" in operator_icon_rule

    fps_sources = INDEX_HTML + camera_css + JOG_JS + DIAGNOSTICS_JS + CORE_JS
    for token in ("mode-badge-fps-icon", "formatFrameRate", "liveFps", "КАДР/С", "FPS", "ПОТОК"):
        assert token not in fps_sources, token
    live_badge = JOG_JS.split("function applyLiveBadge(active)", 1)[1].split(
        "async function handleJogAutoToggle", 1
    )[0]
    assert "if (state.displayedFrameKind === 'live')" in live_badge
    assert "els.modeBadge.textContent = '';" in live_badge
    assert "els.modeBadge.classList.add('is-faded');" in live_badge

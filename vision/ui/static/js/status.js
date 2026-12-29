// status.js — Line Monitor UI module (stabilized)
// - защита от гонок в fetchStatus через очередность и версионирование
// - стабильный polling через core.js (setTimeout loop)
// - синхронизация монитор->UI сохранена
'use strict';

function isInspectionDisplayPhase(phase) {
    const value = String(phase || '').toUpperCase();
    return value.includes('CAMERA')
        || value.includes('ANALYSIS')
        || value.includes('MODELS')
        || value.includes('GEOMETRY')
        || value.includes('PRESENCE')
        || value.includes('DECISION')
        || value.includes('RECORD')
        || value === 'SPIDER_CHECK'
        || value === 'PUBLISH';
}

// Очередность запросов статуса — избегаем наложения
let _statusSeq = 0;
let _lastHandledStatusSeq = 0;

async function fetchStatus() {
    if (!state.bootDone) return;
    if (state.statusFetchBusy) {
        // Если уже идёт запрос, пропускаем тик — следующий тик возьмёт свежие данные
        return;
    }
    const mySeq = ++_statusSeq;
    state.statusFetchBusy = true;

    const status = await apiGet('/api/status');
    state.statusFetchBusy = false;

    if (!status) {
        const reference = state.lastStatusAt || state.bootDoneAt;
        if (reference > 0 && Date.now() - reference >= STATUS_OFFLINE_AFTER) markUiOffline();
        return;
    }

    // Если за время запроса пришёл более свежий ответ (через immediate), старый игнорируем
    if (mySeq < _lastHandledStatusSeq) return;
    _lastHandledStatusSeq = mySeq;

    state.lastStatusAt = Date.now();
    state.statusReceived = true;
    if (state.offline) {
        state.offline = false;
        els.main.classList.remove('ui-offline');
        clearControlError();
    }

    if (status.frame_versions && typeof status.frame_versions === 'object') {
        state.frameVersions = {...status.frame_versions};
    }

    if (typeof status.thresholds_revision === 'number') {
        if (state.thresholdsRevision !== null && status.thresholds_revision !== state.thresholdsRevision && typeof updateThresholdsPanel === 'function') {
            updateThresholdsPanel(true);
        }
        state.thresholdsRevision = status.thresholds_revision;
    }

    const incomingVersion = typeof status.frame_version === 'number' ? status.frame_version : null;
    const newPublishArrived = incomingVersion !== null && incomingVersion !== state.lastSeenVersion;

    if (incomingVersion !== null) {
        state.currentVersion = incomingVersion;
        if (newPublishArrived && state.mainCamMode === 'pull' && !state.splashActive) {
            maybeRequestMainFrame();
        }
    }

    if (typeof updateBatchStatus === 'function') {
        updateBatchStatus(status.batch || null);
    }
    if (typeof updateArchiveStatus === 'function') {
        updateArchiveStatus(status.archive || null);
    }
    if (typeof updateYoloFeedbackStatus === 'function') {
        updateYoloFeedbackStatus(status.yolo_tasks || null);
    }

    const lineStatusPayload = status.line_status || {};
    const liveInfo = lineStatusPayload.live || {};
    const staticRoles = Array.isArray(liveInfo.static_roles) ? liveInfo.static_roles : [];
    const processInfo = lineStatusPayload.process || {};
    const inspectionRoles = Array.isArray(processInfo.inspection_roles) ? processInfo.inspection_roles : [];
    const processPhase = String(processInfo.phase || '').toUpperCase();
    const inspectionDisplay = inspectionRoles.includes(state.currentCamera)
        && isInspectionDisplayPhase(processPhase);
    const selectedRoleStatic = liveInfo.all_roles_static === true
        || staticRoles.includes(state.currentCamera)
        || inspectionDisplay
        // Совместимость со статусом backend до ролевых пауз.
        || (liveInfo.static === true && liveInfo.streaming === false && staticRoles.length === 0);
    const staticPublish = (
        newPublishArrived
        && incomingVersion > 0
        && !state.splashActive
        && selectedRoleStatic
        && state.mainCamMode === 'pull'
    );
    if (staticPublish) {
        state.pendingAnalysisVersion = incomingVersion;
        armPendingFlushFallback();
    }
    state.lastLineStatus = lineStatusPayload;

    const oldState = state.lineState;
    updateLineStatus(lineStatusPayload);
    if (typeof updateOperatorStatus === 'function') {
        updateOperatorStatus(status.operator || null);
    }
    updateRecentParts(status.recent_parts || []);
    updateMode(status.mode || 'RULES');

    if (state.lineState !== oldState) {
        startStatusPolling();
    }

    checkUiReady();
}

function markUiOffline() {
    if (state.offline) return;
    state.offline = true;
    state.controlPending = false;
    state.startPending = false;
    state.jogTogglePending = false;
    state.jogActive = false;
    state.jogBusy = false;
    if (typeof clearLivePullTimer === 'function') clearLivePullTimer();
    state.mainCamMode = 'pull';
    mainBufferLoading = false;
    els.main.classList.add('ui-offline');
    updateProcessPhaseLabel('OFFLINE');
    showControlError('Нет связи с backend. Все команды заблокированы.');
    releaseJogHoldBestEffort('backend offline');
    applyButtonsForState('OFFLINE', true, {});
    if (els.analyzeSelectedFrame) els.analyzeSelectedFrame.disabled = true;
    updateViewModeControls();
    if (els.jogPanel) {
        els.jogPanel.querySelectorAll('.jog-hold-btn').forEach(button => { button.disabled = true; });
    }
    if (typeof updateThresholdsPanel === 'function') updateThresholdsPanel();
    if (typeof updateArchiveStatus === 'function') updateArchiveStatus(null);
    if (typeof updateOperatorStatus === 'function') updateOperatorStatus(null);
    if (typeof updateYoloFeedbackStatus === 'function') updateYoloFeedbackStatus(null);
    updateStateOverlay({state: 'OFFLINE', in_line: 0});
}

const PROCESS_PHASE_LABELS = {
    START_POSITIONING: 'ПОДГОТОВКА · ПОЗИЦИОНИРОВАНИЕ',
    READY: 'ЦИКЛ ЗАПУЩЕН',
    INITIAL_INSPECTION: 'СТАРТ · КОНТРОЛЬ ПОД INPUT',
    ROUTE_PREPARE: 'ДВИЖЕНИЕ · ПОДГОТОВКА МАРШРУТА',
    CONVEYOR_COMMAND: 'ДВИЖЕНИЕ · КОМАНДА ЛЕНТЕ',
    CONVEYOR_MOVING: 'ДВИЖЕНИЕ · ЛЕНТА В ХОДЕ',
    MOTION: 'ДВИЖЕНИЕ · ЛЕНТА В ХОДЕ',
    CONVEYOR_CONFIRMED: 'СТОП · ОСТАНОВКА ПОДТВЕРЖДЕНА',
    PART_TRANSFER: 'СТОП · ПЕРЕДАЧА ЧЕРЕЗ РАСПРЕДЕЛИТЕЛЬ',
    SETTLE: 'СТОП · ЗАТУХАНИЕ ВИБРАЦИИ',
    CAMERA_CAPTURE: 'КАДР · ЗАХВАТ СТОП-КАДРА',
    CAPTURE: 'КАДР · ЗАХВАТ СТОП-КАДРА',
    INPUT_ANALYSIS: 'INPUT · АНАЛИЗ',
    INPUT_MODELS: 'INPUT · МОДЕЛИ',
    INPUT_PRESENCE: 'INPUT · ПРОВЕРКА НАЛИЧИЯ',
    INPUT_PRESENT: 'INPUT · НАЛИЧИЕ ПОДТВЕРЖДЕНО',
    INPUT_GEOMETRY: 'INPUT · ПОСТРОЕНИЕ ГЕОМЕТРИИ',
    INPUT_DECISION: 'INPUT · РЕШЕНИЕ ПРАВИЛ',
    INPUT_FRAME_RECORD: 'INPUT · ЗАПИСЬ РАЗМЕТКИ',
    INPUT_FRAME_RECORDED: 'INPUT · РАЗМЕТКА ГОТОВА',
    INPUT_RESULT_RECORDED: 'INPUT · РЕШЕНИЕ ЗАПИСАНО',
    SPIDER_CHECK: 'SPIDER/TOP · ПОДГОТОВКА',
    SPIDER_ANALYSIS: 'SPIDER/TOP · АНАЛИЗ',
    SPIDER_MODELS: 'SPIDER/TOP · МОДЕЛИ',
    SPIDER_GEOMETRY: 'SPIDER/TOP · ПОСТРОЕНИЕ ГЕОМЕТРИИ',
    SPIDER_DECISION: 'SPIDER/TOP · ОКОНЧАТЕЛЬНОЕ РЕШЕНИЕ',
    SPIDER_FRAME_RECORD: 'SPIDER/TOP · ЗАПИСЬ РАЗМЕТКИ',
    SPIDER_FRAME_RECORDED: 'SPIDER/TOP · РАЗМЕТКА ГОТОВА',
    SPIDER_RESULT_RECORDED: 'SPIDER/TOP · РЕШЕНИЕ ЗАПИСАНО',
    ANALYSIS: 'АНАЛИЗ · МОДЕЛИ И ГЕОМЕТРИЯ',
    ANALYSIS_REVIEW: 'РЕВЬЮ · ПРОСМОТР РЕЗУЛЬТАТА',
    STEP_COMPLETE: 'ИТОГ · ШАГ ЗАВЕРШЁН',
    PUBLISH: 'ИТОГ · ПУБЛИКАЦИЯ РЕЗУЛЬТАТА',
    FINAL_DECISION_ARCHIVED: 'ИТОГ · РЕШЕНИЕ В АРХИВЕ',
    FINAL_DECISION_NOT_ARCHIVED: 'ИТОГ · РЕШЕНИЕ БЕЗ АРХИВА',
    PAUSE_REQUESTED: 'ПАУЗА · ОЖИДАНИЕ ГРАНИЦЫ ШАГА',
    RESUMED: 'ВОЗОБНОВЛЕНИЕ · СВЕЖИЙ CAPTURE',
    STOPPING: 'ОСТАНОВКА · ВЫВОД КОРПУСОВ',
    DRAINING: 'ОСТАНОВКА · ВЫВОД КОРПУСОВ',
    STOPPED: 'ОСТАНОВЛЕНО · ЛИНИЯ ПУСТА',
    JOG: 'JOG · РУЧНОЕ ПЕРЕМЕЩЕНИЕ',
    JOG_HOLD: 'JOG · УДЕРЖИВАЕМОЕ ДВИЖЕНИЕ',
    JOG_STEP: 'JOG · ПЕРЕМЕЩЕНИЕ НА 1 ШАГ',
    JOG_STOPPED: 'JOG · ДВИЖЕНИЕ ОСТАНОВЛЕНО',
    SELECTED_ANALYSIS: 'ДИАГНОСТИКА · АНАЛИЗ КАДРА',
    SELECTED_MODEL_ANALYSIS: 'ДИАГНОСТИКА · МОДЕЛИ И ПРАВИЛА',
    SELECTED_MODEL_READY: 'ДИАГНОСТИКА · РЕЗУЛЬТАТ ГОТОВ',
    CAMERA_DIAGNOSTIC: 'ДИАГНОСТИКА · КАМЕРЫ',
    VISION_RULE_DIAGNOSTIC: 'ДИАГНОСТИКА · МОДЕЛИ И ПРАВИЛА',
    DIAGNOSTIC_DONE: 'ДИАГНОСТИКА · ПРОВЕРКА ЗАВЕРШЕНА',
    FAULT: 'АВАРИЯ · ЦИКЛ ОСТАНОВЛЕН',
    OFFLINE: 'НЕТ СВЯЗИ',
};

const PROCESS_STAGE_ORDER = ['START', 'MOTION', 'SETTLE', 'CAPTURE', 'ANALYSIS', 'REVIEW', 'PUBLISH'];
const PROCESS_STAGE_PHASES = {
    START: new Set(['START_POSITIONING', 'READY', 'INITIAL_INSPECTION']),
    MOTION: new Set(['ROUTE_PREPARE', 'CONVEYOR_COMMAND', 'CONVEYOR_MOVING', 'MOTION']),
    SETTLE: new Set(['CONVEYOR_CONFIRMED', 'PART_TRANSFER', 'SETTLE']),
    CAPTURE: new Set(['CAMERA_CAPTURE', 'CAPTURE']),
    ANALYSIS: new Set([
        'ANALYSIS', 'INPUT_ANALYSIS', 'INPUT_MODELS', 'INPUT_PRESENCE',
        'INPUT_PRESENT', 'INPUT_GEOMETRY', 'INPUT_DECISION',
        'INPUT_FRAME_RECORD',
        'INPUT_FRAME_RECORDED', 'INPUT_RESULT_RECORDED', 'SPIDER_CHECK',
        'SPIDER_ANALYSIS', 'SPIDER_MODELS', 'SPIDER_GEOMETRY',
        'SPIDER_DECISION', 'SPIDER_FRAME_RECORD', 'SPIDER_FRAME_RECORDED',
        'SPIDER_RESULT_RECORDED', 'VISION_RULE_DIAGNOSTIC',
        'SELECTED_MODEL_ANALYSIS', 'SELECTED_MODEL_READY',
    ]),
    REVIEW: new Set(['ANALYSIS_REVIEW']),
    PUBLISH: new Set([
        'STEP_COMPLETE', 'PUBLISH', 'FINAL_DECISION_ARCHIVED',
        'FINAL_DECISION_NOT_ARCHIVED',
    ]),
};

function processStageForPhase(phase) {
    return PROCESS_STAGE_ORDER.find(stage => PROCESS_STAGE_PHASES[stage].has(phase)) || null;
}

// ─── Барабан статуса: настоящая прокрутка ленты надписей ─────────────
// Внутри окна .process-phase-label лежит лента из ячеек высотой ровно в
// одно окно. Каждая смена статуса физически двигает ленту вниз: прежняя
// надпись уходит за нижнюю кромку, промежуточные проскальзывают мимо,
// следующая приходит сверху и «досаживается» на место. Быстрые смены фаз
// складываются в очередь, поэтому барабан не дёргается и не отстаёт.
const PHASE_REEL_BASE_MS = 620;
const PHASE_REEL_MIN_MS = 320;
const PHASE_REEL_MAX_QUEUE = 3;

const _phaseReel = {
    current: null,
    queue: [],
    history: [],
    busy: false,
    token: 0,
};

function phaseReelParts() {
    return {
        label: els.processPhaseLabel || document.getElementById('process-phase-label'),
        reel: els.processPhaseReel || document.getElementById('process-phase-reel'),
        announce: els.processPhaseAnnounce || document.getElementById('process-phase-announce'),
    };
}

function phaseReelCell(text, spinning) {
    const cell = document.createElement('div');
    cell.className = spinning ? 'process-phase-cell is-spin' : 'process-phase-cell';
    const textNode = document.createElement('span');
    textNode.className = 'process-phase-cell-text';
    textNode.textContent = normalizeDisplayText(text);
    cell.appendChild(textNode);
    return cell;
}

function phaseReelLand(reel, text, announce) {
    reel.classList.remove('is-rolling');
    reel.style.removeProperty('--reel-offset');
    reel.style.removeProperty('--reel-duration');
    reel.style.transform = 'translateY(0)';
    reel.replaceChildren(phaseReelCell(text, false));
    if (announce) setIfChanged(announce, text);
}

function phaseReelPlayNext() {
    const drum = _phaseReel;
    const { label, reel, announce } = phaseReelParts();
    if (!label || !reel) { drum.busy = false; return; }
    if (drum.current === null) {
        const first = reel.querySelector('.process-phase-cell-text');
        drum.current = first ? first.textContent : '—';
    }
    if (!drum.queue.length) { drum.busy = false; return; }
    const next = drum.queue.shift();
    if (next === drum.current) { phaseReelPlayNext(); return; }
    drum.busy = true;

    const reduceMotion = typeof window !== 'undefined' && window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) {
        drum.history.push(drum.current);
        if (drum.history.length > 2) drum.history.shift();
        drum.current = next;
        phaseReelLand(reel, next, announce);
        drum.busy = false;
        phaseReelPlayNext();
        return;
    }

    // При накопившейся очереди крутим коротко и без промежуточных ячеек,
    // чтобы лента успевала за фазами по 100..300 мс.
    const spinCells = drum.queue.length ? [] : drum.history.slice(-2).reverse();
    // Сверху вниз: первая ячейка — новый статус, последняя — текущий.
    // Стартуем с отрицательного смещения, поэтому в окне видна именно
    // последняя ячейка; лента опускается к нулю и приводит новую сверху.
    const texts = [next, ...spinCells, drum.current];
    reel.replaceChildren(...texts.map((text, index) =>
        phaseReelCell(text, index > 0 && index < texts.length - 1)));
    const firstCell = reel.firstElementChild;
    const measured = firstCell ? firstCell.getBoundingClientRect().height : 0;
    const cellHeight = measured > 0 ? measured : 34;
    const distance = (texts.length - 1) * cellHeight;
    const duration = Math.max(
        PHASE_REEL_MIN_MS,
        Math.round(PHASE_REEL_BASE_MS / (1 + drum.queue.length * 0.5)),
    );
    reel.style.setProperty('--reel-offset', `-${distance}px`);
    reel.style.setProperty('--reel-duration', `${duration}ms`);
    reel.style.transform = `translateY(-${distance}px)`;
    void reel.offsetWidth;                  // перезапуск CSS-анимации
    reel.classList.add('is-rolling');

    const token = ++drum.token;
    let finished = false;
    let fallback = null;
    const finish = () => {
        if (finished || token !== drum.token) return;
        finished = true;
        if (fallback !== null) clearTimeout(fallback);
        reel.removeEventListener('animationend', onEnd);
        drum.history.push(drum.current);
        if (drum.history.length > 2) drum.history.shift();
        drum.current = next;
        phaseReelLand(reel, next, announce);
        drum.busy = false;
        phaseReelPlayNext();
    };
    const onEnd = (event) => {
        if (!event || event.target === reel) finish();
    };
    reel.addEventListener('animationend', onEnd);
    fallback = setTimeout(finish, duration + 140);
}

function rollPhaseReel(label) {
    const drum = _phaseReel;
    if (drum.current === null) {
        const { reel } = phaseReelParts();
        const first = reel && reel.querySelector('.process-phase-cell-text');
        drum.current = first ? first.textContent : '—';
    }
    const latest = drum.queue.length
        ? drum.queue[drum.queue.length - 1]
        : drum.current;
    if (label === latest) return;
    drum.queue.push(label);
    if (drum.queue.length > PHASE_REEL_MAX_QUEUE) {
        drum.queue.splice(0, drum.queue.length - PHASE_REEL_MAX_QUEUE);
    }
    if (!drum.busy) phaseReelPlayNext();
}

function updateProcessPhaseLabel(lineState, process = {}) {
    const phaseEl = els.processPhaseLabel || document.getElementById('process-phase-label');
    if (!phaseEl) return;
    const activeState = String(lineState || 'IDLE').toUpperCase();
    const phase = String(process.phase || '').toUpperCase();
    const processLabel = String(process.label || '').trim();
    const mappedLabel = PROCESS_PHASE_LABELS[phase];
    const hasProcessPhase = !!phase && phase !== 'IDLE' && phase !== activeState;
    const label = hasProcessPhase
        ? (mappedLabel || processLabel || phase.replace(/_/g, ' '))
        : lineStateLabel(activeState);
    const processStep = process.step != null ? process.step : null;
    rollPhaseReel(label);
    if (els.processPhaseStep && processStep !== null) setIfChanged(els.processPhaseStep, `ШАГ ${processStep}`);
    phaseEl.dataset.lineState = activeState;
    phaseEl.dataset.processPhase = phase;
    phaseEl.style.opacity = '1';
    if (activeState === 'FAULT' || activeState === 'OFFLINE') phaseEl.style.color = 'var(--bad)';
    else if (activeState === 'PAUSED' || activeState === 'STOPPING') phaseEl.style.color = 'var(--warn)';
    else if (processStageForPhase(phase) === 'CAPTURE' || processStageForPhase(phase) === 'SETTLE') phaseEl.style.color = 'var(--warn)';
    else if (processStageForPhase(phase) === 'ANALYSIS' || processStageForPhase(phase) === 'REVIEW') phaseEl.style.color = 'var(--accent)';
    else if (activeState === 'RUNNING') phaseEl.style.color = 'var(--ok)';
    else phaseEl.style.color = 'var(--text-dim)';
}

function updateLineStatus(ls) {
    const lineState = ls.state || 'IDLE';
    const exitRequested = !!ls.exit_requested;

    state.lineState = lineState;
    state.serverExitRequested = exitRequested;
    if (!['IDLE', 'STOPPED'].includes(lineState)) state.startPending = false;

    updateProcessPhaseLabel(lineState, ls.process || {});

    updateConveyorSpeed(ls);
    updateInspectionTimings(ls);
    state.backendControls = ls.controls || {};
    applyButtonsForState(lineState, exitRequested, state.backendControls);
    // Состояние линии изменилось: синхронизируем morph кнопки возврата
    // сразу, не дожидаясь следующего опроса /api/batches.
    if (typeof syncBatchManagementButtons === 'function') {
        syncBatchManagementButtons();
    } else if (typeof syncActiveBatchReturn === 'function') {
        syncActiveBatchReturn();
    }
    updateViewModeControls();

    setIfChanged(els.statTotal, ls.total || 0);
    setIfChanged(els.statGood, ls.good || 0);
    setIfChanged(els.statBad, ls.rejected || 0);
    setIfChanged(els.statCleanup, ls.cleanup || 0);

    const pendingAnalysis = state.pendingAnalysisVersion !== null;
    const inLine = pendingAnalysis ? _appliedInLine : (ls.in_line || 0);
    setIfChanged(els.statInline, `${inLine} / 8`);

    const process = ls.process || {};
    updateLineCells(ls.line_parts || [], process);
    updateSelectedAnalysisStatus(ls);

    updateJogState(ls.jog || null);
    updateStateOverlay(ls);
    handleJogAutoToggle(lineState, ls.jog || null);

    // Правая панель статична: при переходах состояний меняется только
    // баннер причины аварии вверху колонки.
    updateFaultBanner(ls);

    if (typeof updateThresholdsPanel === 'function') updateThresholdsPanel();
    if (typeof updateArchiveButton === 'function') updateArchiveButton();
}

// Причина аварии — постоянный баннер вверху правой панели. Отдельного
// «лица АВАРИЯ» больше нет, а собственный элемент не конфликтует с
// #control-error (ошибки команд) и не теряется при поллинге.
function updateFaultBanner(ls) {
    const banner = els.faultBanner;
    if (!banner) return;
    if (ls.state === 'FAULT') {
        const reason = String(ls.fault_reason || '').trim() || 'Линия остановлена.';
        setIfChanged(banner, `АВАРИЯ: ${reason}`);
        banner.classList.remove('is-hidden');
    } else {
        banner.classList.add('is-hidden');
        setIfChanged(banner, '');
    }
}

// ─── Line cells ──────────────────────────────────────────────
const _lineTokens = new Map();
// Bodies removed by the backend at +7 remain physically on the stencil until
// the next conveyor step carries them to +8.
const _lineDepartingTokens = new Set();
let _lineSyncDone = false;
let _appliedLineParts = [];
let _appliedInLine = 0;

const LINE_APPEAR_DURATION_MS = 560;
const LINE_MOVE_SLOWDOWN = 1.5;
const LINE_MOVE_MIN_MS = 420;
const LINE_MOVE_MAX_MS = 900;
const LINE_DROP_MIN_MS = 720;
const LINE_DROP_MAX_MS = 1100;

function lineMoveDuration(process = {}) {
    const conv = process.conveyor || {};
    const speed = Number(conv.speed) || 0;
    if (!speed) return 630;
    // Keep the visual step deliberately slower than the physical speed so
    // the arrival, horizontal transfer and exit remain easy to follow.
    const physicalDuration = 8400000 / speed;
    return Math.max(
        LINE_MOVE_MIN_MS,
        Math.min(LINE_MOVE_MAX_MS, Math.round(physicalDuration * LINE_MOVE_SLOWDOWN)),
    );
}

function lineDropDuration(process = {}) {
    return Math.max(
        LINE_DROP_MIN_MS,
        Math.min(LINE_DROP_MAX_MS, Math.round(lineMoveDuration(process) * 1.1)),
    );
}

// ``CONVEYOR_CONFIRMED`` is published after the controller has already
// advanced the logical positions.  Treating every phase containing the word
// CONVEYOR as motion advances the same token for a second time, then makes it
// jump back on SETTLE.  Keep the transport phases explicit so the animation
// has exactly one step per physical move.
function isConveyorTransportPhase(phase) {
    const p = String(phase || '').toUpperCase();
    return p === 'CONVEYOR'
        || p === 'CONVEYOR_COMMAND'
        || p === 'CONVEYOR_MOVING'
        || p === 'MOTION'
        || p.startsWith('MOTION_');
}

function _lineCellRects(cells) {
    if (!els.lineCells) return {containerRect: {width: 0}, rects: {}};
    const containerRect = els.lineCells.getBoundingClientRect();
    const rects = {};
    cells.forEach(cell => {
        const r = cell.getBoundingClientRect();
        rects[Number(cell.dataset.pos)] = {
            left: r.left - containerRect.left,
            top: r.top - containerRect.top,
            width: r.width,
            height: r.height,
        };
    });
    return {containerRect, rects};
}

function _applyTokenCategory(el, category) {
    el.classList.remove('cell-good', 'cell-bad', 'cell-cleanup');
    if (category === 'BAD') el.classList.add('cell-bad');
    else if (category === 'CLEANUP') el.classList.add('cell-cleanup');
    else if (category === 'GOOD') el.classList.add('cell-good');
}


function _removeStencilToken(token) {
    (token.pieces || []).forEach(piece => piece.remove());
    if (token.exitTimer) clearTimeout(token.exitTimer);
}

function updateLineCells(lineParts, process = {}) {
    if (!els.lineCells) return;
    const cells = [...els.lineCells.querySelectorAll('.line-cell[data-pos]')];
    const {containerRect, rects} = _lineCellRects(cells);
    if (!containerRect.width || !rects[0] || !rects[0].width) return;

    const phase = String(process.phase || '').toUpperCase();
    const moving = isConveyorTransportPhase(phase);
    const duration = lineMoveDuration(process);
    const dropDuration = lineDropDuration(process);
    els.lineCells.style.setProperty('--appear-duration', `${LINE_APPEAR_DURATION_MS}ms`);
    els.lineCells.style.setProperty('--move-duration', `${duration}ms`);
    els.lineCells.style.setProperty('--drop-duration', `${dropDuration}ms`);

    const pendingAnalysis = state.pendingAnalysisVersion !== null;
    const appliedById = new Map(_appliedLineParts.map(part => [part.id, part.category]));
    const wanted = new Map();
    for (const part of lineParts || []) {
        const id = Number(part.id);
        if (!Number.isFinite(id) || (pendingAnalysis && !appliedById.has(id))) continue;
        const category = pendingAnalysis && appliedById.has(id)
            ? appliedById.get(id) : String(part.category || '').toUpperCase();
        let position = Math.max(0, Math.min(Number(part.position) || 0, 7));
        const wasInDropWindow = _lineTokens.get(id)?.position === 8;
        // Статус во время хода относится к позиции до подтверждения остановки.
        // Визуально все корпуса делают один и тот же непрерывный шаг. После
        // подтверждения корпус остаётся виден в +8 до отдельного падения.
        // «dropping» на +7 означает, что корпус уже прошёл заслонки и падает
        // в +8 — кроме фазы ROUTE_PREPARE, где маршрут ещё только готовится,
        // а лента стоит. Поэтому не полагаемся только на то, что фронтенд
        // успел увидеть фазу хода: если ход пропущен (редкий медленный тик),
        // корпус всё равно уезжает в +8 и падает, а не «замирает» на +7.
        if (moving) position = part.dropping ? 8 : Math.min(position + 1, 8);
        else if (part.dropping && (wasInDropWindow || phase !== 'ROUTE_PREPARE')) position = 8;
        wanted.set(id, {position, category, dropping: !!part.dropping});
    }

    // Удалённый из статуса корпус уже стоит в +8: только теперь он падает
    // под вагон. Никакого исчезновения или выхода во время горизонтального
    // шага нет.
    for (const [id, token] of [..._lineTokens.entries()]) {
        if (wanted.has(id)) continue;
        _lineTokens.delete(id);
        if (token.position === 8) {
            token.pieces.forEach(piece => piece.classList.add('token-exiting'));
            token.exitTimer = setTimeout(() => _removeStencilToken(token), dropDuration);
        } else if (token.position === 7) {
            // The logical list may release a body at sorting before the next
            // step. Keep its physical body visible until that step reaches +8.
            token.departing = true;
            token.movedToExit = false;
            _lineDepartingTokens.add(token);
        } else {
            _removeStencilToken(token);
        }
    }

    for (const token of [..._lineDepartingTokens]) {
        token.previousPosition = token.position;
        if (moving && token.position === 7) {
            token.position = 8;
            token.movedToExit = true;
        } else if (!moving && token.position === 8 && token.movedToExit && !token.exitTimer) {
            token.pieces.forEach(piece => piece.classList.add('token-exiting'));
            token.exitTimer = setTimeout(() => {
                _lineDepartingTokens.delete(token);
                _removeStencilToken(token);
            }, dropDuration);
        }
    }

    for (const [id, meta] of wanted) {
        let token = _lineTokens.get(id);
        if (!token) {
            token = {id, position: meta.position, category: meta.category, pieces: [], entering: _lineSyncDone};
            _lineTokens.set(id, token);
        }
        token.previousPosition = token.position;
        token.position = meta.position;
        token.category = meta.category;
        token.dropping = meta.dropping;
    }

    // Трафарет: корпус находится за стенкой. Для каждого окна создаётся
    // обрезанный фрагмент корпуса. Если в прорезь одновременно попадают два
    // корпуса, фрагменты обоих не рисуются — окно остаётся пустым.
    const bodyWidth = rects[0].width * 0.78;
    const visibleByCell = new Map();
    const visualTokens = [..._lineTokens.values(), ..._lineDepartingTokens];
    for (const token of visualTokens) {
        const center = rects[token.position].left + rects[token.position].width / 2;
        const left = center - bodyWidth / 2;
        token.bodyLeft = left;
        for (let pos = 0; pos <= 8; pos += 1) {
            const r = rects[pos];
            if (Math.min(left + bodyWidth, r.left + r.width) > Math.max(left, r.left)) {
                const list = visibleByCell.get(pos) || [];
                list.push(token);
                visibleByCell.set(pos, list);
            }
        }
    }

    for (const token of visualTokens) {
        const relevant = new Set();
        [token.previousPosition, token.position].forEach(pos => {
            for (let i = Math.max(0, pos - 1); i <= Math.min(8, pos + 1); i += 1) relevant.add(i);
        });
        const previous = new Map(token.pieces.map(piece => [Number(piece.parentElement.dataset.pos), piece]));
        const nextPieces = [];
        for (const pos of relevant) {
            const cell = cells.find(item => Number(item.dataset.pos) === pos);
            if (!cell) continue;
            let piece = previous.get(pos);
            const isNewPiece = !piece;
            const movedHorizontally = token.previousPosition !== token.position;
            if (isNewPiece) {
                piece = document.createElement('div');
                piece.className = 'line-token-piece';
                piece.dataset.partId = String(token.id);
                // A fragment entering the neighbouring aperture starts at
                // its real previous coordinate. This makes one body visible
                // in two windows during the continuous horizontal step.
                if (movedHorizontally && rects[token.previousPosition]) {
                    const previousRect = rects[token.previousPosition];
                    const previousLeft = previousRect.left
                        + previousRect.width / 2 - bodyWidth / 2;
                    piece.style.left = `${previousLeft - rects[pos].left}px`;
                }
                cell.appendChild(piece);
                if (token.entering && token.position === 0) piece.classList.add('token-entering');
            }
            const conflict = (visibleByCell.get(pos) || []).length > 1;
            piece.classList.toggle('is-hidden-by-conflict', conflict);
            piece.classList.remove('cell-good', 'cell-bad', 'cell-cleanup', 'token-exiting');
            _applyTokenCategory(piece, token.category);
            piece.style.width = `${bodyWidth}px`;
            const targetLeft = `${token.bodyLeft - rects[pos].left}px`;
            if (isNewPiece && movedHorizontally) {
                requestAnimationFrame(() => { piece.style.left = targetLeft; });
            } else {
                piece.style.left = targetLeft;
            }
            piece.textContent = `\u2116\u00a0${token.id}`;
            piece.setAttribute('aria-label', `Корпус \u2116\u00a0${token.id} · ${categoryLabel(token.category)}`);
            nextPieces.push(piece);
        }
        token.pieces.forEach(piece => { if (!nextPieces.includes(piece)) piece.remove(); });
        token.pieces = nextPieces;
        if (token.entering) {
            requestAnimationFrame(() => token.pieces.forEach(piece => piece.classList.remove('token-entering')));
            token.entering = false;
        }
    }

    if (!pendingAnalysis) {
        _appliedLineParts = (lineParts || []).map(part => ({
            id: Number(part.id), position: Number(part.position) || 0,
            category: String(part.category || '').toUpperCase(),
        }));
        _appliedInLine = _appliedLineParts.length;
    }
    _lineSyncDone = true;
}
const PENDING_VISUAL_TIMEOUT_MS = 1500;
function armPendingFlushFallback() {
    if (state.pendingFlushTimer) clearTimeout(state.pendingFlushTimer);
    state.pendingFlushTimer = setTimeout(() => {
        state.pendingFlushTimer = null;
        flushPendingAnalysis();
    }, PENDING_VISUAL_TIMEOUT_MS);
}
function flushPendingAnalysis() {
    if (state.pendingAnalysisVersion === null) return;
    state.pendingAnalysisVersion = null;
    if (state.pendingFlushTimer) { clearTimeout(state.pendingFlushTimer); state.pendingFlushTimer = null; }
    const ls = state.lastLineStatus;
    if (ls) {
        updateLineCells(ls.line_parts || [], ls.process || {});
    }
    if (typeof refreshPreviewStrip === 'function') refreshPreviewStrip();
}

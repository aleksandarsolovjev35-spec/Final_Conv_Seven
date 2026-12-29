// controls.js — Line Monitor UI module
'use strict';

// ─── Buttons ─────────────────────────────────────────────────

const CONTROL_LABELS = {
    start: 'ПУСК',
    pause: 'ПАУЗА',
    resume: 'ПРОДОЛЖИТЬ',
    stop: 'СТОП',
    exit: 'ВЫХОД',
};
const CONTROL_GLYPHS = {
    start: 'glyph-start',
    pause: 'glyph-pause',
    resume: 'glyph-resume',
    stop: 'glyph-stop',
};
const CONTROL_MORPH_DURATION_MS = 460;
const CONTROL_ENTRANCE_DURATION_MS = 360;
const CONTROL_DISMISS_DURATION_MS = 320;
const FOOTER_ACTION_ENTER_DURATION_MS = 360;
const FOOTER_ACTION_LEAVE_DURATION_MS = 320;
let stopRevealTimer = null;
let stopRetractTimer = null;

// Отдельный СТОП в футере доступен только во время активного цикла.
function cycleStopAvailable(lineState = state.lineState) {
    return lineState === 'RUNNING' || lineState === 'PAUSED';
}

function reducedMotionRequested() {
    return typeof window !== 'undefined'
        && typeof window.matchMedia === 'function'
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function controlMorphDurationMs() {
    return reducedMotionRequested() ? 0 : CONTROL_MORPH_DURATION_MS;
}

function controlEntranceDurationMs() {
    return reducedMotionRequested() ? 0 : CONTROL_ENTRANCE_DURATION_MS;
}

function controlDismissDurationMs() {
    return reducedMotionRequested() ? 0 : CONTROL_DISMISS_DURATION_MS;
}

function cancelStopReveal() {
    if (stopRevealTimer !== null) clearTimeout(stopRevealTimer);
    stopRevealTimer = null;
}

function cancelStopRetract() {
    if (stopRetractTimer !== null) clearTimeout(stopRetractTimer);
    stopRetractTimer = null;
}

function scheduleStopRevealAfterPauseMorph(duration = controlMorphDurationMs()) {
    cancelStopReveal();
    stopRevealTimer = setTimeout(() => {
        stopRevealTimer = null;
        if (!state.batchSelected || !cycleStopAvailable(state.lineState)) return;
        applyButtonsForState(
            state.lineState,
            state.serverExitRequested,
            state.backendControls,
        );
    }, duration);
}

function scheduleStopRetractAfterStartMorph(duration = controlMorphDurationMs()) {
    cancelStopRetract();
    stopRetractTimer = setTimeout(() => {
        stopRetractTimer = null;
        if (!state.batchSelected || cycleStopAvailable(state.lineState)) return;
        applyButtonsForState(
            state.lineState,
            state.serverExitRequested,
            state.backendControls,
        );
    }, duration);
}

function cancelControlEntrance(btn) {
    if (!btn) return;
    if (btn._entranceTimer !== null && btn._entranceTimer !== undefined) {
        clearTimeout(btn._entranceTimer);
    }
    btn._entranceTimer = null;
    btn.classList.remove('is-appearing');
}

function animateControlEntrance(btn) {
    if (!btn) return;
    cancelControlEntrance(btn);
    void btn.offsetWidth;
    btn.classList.add('is-appearing');
    btn._entranceTimer = setTimeout(() => {
        btn.classList.remove('is-appearing');
        btn._entranceTimer = null;
    }, controlEntranceDurationMs());
}

function cancelControlDismiss(btn) {
    if (!btn) return;
    if (btn._dismissTimer !== null && btn._dismissTimer !== undefined) {
        clearTimeout(btn._dismissTimer);
    }
    btn._dismissTimer = null;
    btn.classList.remove('is-disappearing');
}

function animateControlDismiss(btn, onComplete) {
    if (!btn) return;
    cancelControlDismiss(btn);
    void btn.offsetWidth;
    btn.classList.add('is-disappearing');
    btn._dismissTimer = setTimeout(() => {
        btn._dismissTimer = null;
        btn.classList.remove('is-disappearing');
        if (typeof onComplete === 'function') onComplete();
    }, controlDismissDurationMs());
}

function setFooterActionVisibility(group, visible) {
    if (!group) return;
    const hidden = group.classList.contains('is-hidden');
    const entering = group.classList.contains('is-entering');
    const leaving = group.classList.contains('is-leaving');
    if (visible && !hidden && !leaving) return;
    if (!visible && ((hidden && !entering) || leaving)) return;

    const timer = group._footerActionTimer;
    if (timer !== null && timer !== undefined) clearTimeout(timer);
    group._footerActionTimer = null;

    if (visible) {
        group.classList.remove('is-hidden', 'is-leaving', 'is-entering');
        group.removeAttribute('aria-hidden');
        void group.offsetWidth;
        group.classList.add('is-entering');
        group._footerActionTimer = setTimeout(() => {
            group._footerActionTimer = null;
            group.classList.remove('is-entering');
        }, reducedMotionRequested() ? 0 : FOOTER_ACTION_ENTER_DURATION_MS);
        return;
    }

    if (hidden && !entering) return;
    group.setAttribute('aria-hidden', 'true');
    group.classList.remove('is-entering', 'is-leaving');
    void group.offsetWidth;
    group.classList.add('is-leaving');
    group._footerActionTimer = setTimeout(() => {
        group._footerActionTimer = null;
        if (!group.classList.contains('is-leaving')) return;
        group.classList.remove('is-leaving');
        group.classList.add('is-hidden');
    }, reducedMotionRequested() ? 0 : FOOTER_ACTION_LEAVE_DURATION_MS);
}

// Плавное превращение: команда, имя и активный глиф меняются вместе,
// короткая анимация подчёркивает сам переход, а не подмену кнопки.
function setControlCommand(btn, command, label, glyph = command, animate = true) {
    if (!btn) return;
    if (btn.dataset.command !== command) {
        clearTimeout(btn._morphTimer);
        btn.dataset.command = command;
        btn.classList.remove('is-switching');
        if (animate) {
            void btn.offsetWidth;
            btn.classList.add('is-switching');
            btn._morphTimer = setTimeout(
                () => btn.classList.remove('is-switching'), controlMorphDurationMs(),
            );
        } else {
            btn._morphTimer = null;
        }
    }
    btn.setAttribute('aria-label', label);
    const activeId = CONTROL_GLYPHS[glyph] || '';
    btn.querySelectorAll('.control-glyph').forEach(el => {
        el.classList.toggle('is-active', el.id === activeId);
    });
}

function applyButtonsForState(lineState, _exitRequested, controls = {}) {
    const offline = state.offline || lineState === 'OFFLINE';
    const pending = state.controlPending;
    const lockSettings = offline || pending || !['IDLE', 'STOPPED'].includes(lineState);
    ['conveyor-speed', 'settle-time', 'review-time'].forEach(id => {
        const slider = document.getElementById(id);
        if (slider && lockSettings) slider.disabled = true;
    });

    const stopAvailable = cycleStopAvailable(lineState);
    const hasSelectedBatch = state.batchSelected === true;
    const hideCycleControls = !hasSelectedBatch;
    const wasMainHidden = Boolean(
        els.btnMain?.hidden || els.btnMain?.classList.contains('is-hidden')
    );
    const wasMainDisappearing = Boolean(
        els.btnMain?.classList.contains('is-disappearing')
    );
    const animateMainEntrance = hasSelectedBatch
        && (wasMainHidden || wasMainDisappearing);
    if (hasSelectedBatch) cancelControlDismiss(els.btnMain);

    const mainCommand = lineState === 'RUNNING' ? 'pause'
        : lineState === 'PAUSED' ? 'resume'
        : 'start';
    const previousMainCommand = els.btnMain?.dataset.command;
    const stopWasVisible = ['visible', 'retracting'].includes(
        els.btnStop?.dataset.stopState,
    );

    if (!hasSelectedBatch) {
        cancelStopReveal();
        cancelStopRetract();
    } else if (stopAvailable) {
        cancelStopRetract();
    } else {
        cancelStopReveal();
    }

    const mainTransitionDuration = animateMainEntrance
        ? controlEntranceDurationMs()
        : controlMorphDurationMs();
    if (
        hasSelectedBatch
        && stopAvailable
        && (
            animateMainEntrance
            || (previousMainCommand === 'start' && mainCommand === 'pause')
        )
    ) {
        scheduleStopRevealAfterPauseMorph(mainTransitionDuration);
    }
    if (
        hasSelectedBatch
        && !stopAvailable
        && ['pause', 'resume'].includes(previousMainCommand)
        && mainCommand === 'start'
        && stopWasVisible
    ) {
        scheduleStopRetractAfterStartMorph(mainTransitionDuration);
    }

    // Без выбранной партии все команды цикла скрыты; выбор партии
    // открывает главную кнопку короткой анимацией появления.
    const hideMainControl = hideCycleControls;

    if (els.btnMain) {
        els.btnMain.classList.toggle('btn-warn', mainCommand === 'pause');
        els.btnMain.classList.toggle('btn-ok', mainCommand !== 'pause');
        setControlCommand(
            els.btnMain,
            mainCommand,
            CONTROL_LABELS[mainCommand],
            mainCommand,
            !wasMainHidden && !wasMainDisappearing && !hideMainControl,
        );

        if (hideMainControl) {
            cancelControlEntrance(els.btnMain);
            els.btnMain.setAttribute('aria-hidden', 'true');
            els.btnMain.setAttribute('tabindex', '-1');
            if (wasMainHidden) {
                cancelControlDismiss(els.btnMain);
                els.btnMain.hidden = true;
                els.btnMain.classList.add('is-hidden');
            } else {
                els.btnMain.hidden = false;
                els.btnMain.classList.remove('is-hidden');
                if (!els.btnMain.classList.contains('is-disappearing')) {
                    animateControlDismiss(els.btnMain, () => {
                        if (!state.batchSelected) {
                            els.btnMain.hidden = true;
                            els.btnMain.classList.add('is-hidden');
                        }
                    });
                }
            }
        } else {
            cancelControlDismiss(els.btnMain);
            els.btnMain.hidden = false;
            els.btnMain.classList.remove('is-hidden');
            els.btnMain.removeAttribute('aria-hidden');
            els.btnMain.removeAttribute('tabindex');
            if (animateMainEntrance) animateControlEntrance(els.btnMain);
        }

        els.btnMain.disabled = (
            hideMainControl
            || pending
            || offline
            || controls[mainCommand] !== true
            || !state.operatorName
            || !hasSelectedBatch
        );
        els.btnMain.setAttribute('aria-disabled', String(els.btnMain.disabled));
    }

    if (els.btnStop) {
        setControlCommand(els.btnStop, 'stop', CONTROL_LABELS.stop, 'stop');
        const stopEnabled = (
            hasSelectedBatch
            && stopAvailable
            && controls.stop === true
            && !pending
            && !offline
        );
        const stopVisualState = !hasSelectedBatch
            ? 'hidden'
            : stopRevealTimer !== null ? 'behind'
            : stopRetractTimer !== null ? 'retracting'
            : stopAvailable ? 'visible' : 'behind';
        els.btnStop.hidden = hideCycleControls;
        els.btnStop.classList.toggle('is-hidden', hideCycleControls);
        els.btnStop.dataset.stopState = stopVisualState;
        if (hideCycleControls || stopVisualState === 'behind') {
            els.btnStop.setAttribute('aria-hidden', 'true');
            els.btnStop.setAttribute('tabindex', '-1');
        } else {
            els.btnStop.removeAttribute('aria-hidden');
            els.btnStop.removeAttribute('tabindex');
        }
        els.btnStop.disabled = !stopEnabled;
        els.btnStop.setAttribute('aria-disabled', String(!stopEnabled));
    }

    if (els.btnExit) {
        const exitVisible = !hasSelectedBatch && !state.splashActive;
        setFooterActionVisibility(els.btnExit, exitVisible);
        els.btnExit.setAttribute('aria-label', CONTROL_LABELS.exit);
        els.btnExit.disabled = (
            !exitVisible
            || controls.exit !== true
            || pending
            || offline
        );
        els.btnExit.setAttribute('aria-disabled', String(els.btnExit.disabled));
    }
}

function flashButton(btn) {
    if (!btn) return;
    btn.classList.add('btn-flash');
    setTimeout(() => btn.classList.remove('btn-flash'), 250);
}

async function submitControl(path) {
    if (state.controlPending || state.offline) return null;
    if (path === '/api/exit' && state.batchSelected) return null;
    const isStart = path === '/api/start';
    let result = null;
    state.controlPending = true;
    if (isStart) {
        state.startPending = true;
        updateStateOverlay({state: state.lineState, in_line: 0});
    }
    startStatusPolling();
    updateViewModeControls();
    applyButtonsForState(
        state.lineState,
        state.serverExitRequested,
        state.backendControls,
    );
    disableSelectedAnalysisButton();
    if (els.jogPanel) {
        // Панель JOG не сворачивается: правая колонка статична, пуск
        // только отключает кнопки движения до подтверждения backend.
        els.jogPanel.querySelectorAll('.jog-hold-btn').forEach(
            button => { button.disabled = true; }
        );
    }
    try {
        clearControlError();
        result = await apiPost(path, true);
        return result;
    } finally {
        state.controlPending = false;
        if (isStart && !result) {
            state.startPending = false;
        }
        startStatusPolling();
        updateViewModeControls();
        requestImmediateStatus();
    }
}

// ─── Скорость ленты (в процентах) ────────────────────────────

// Аппаратные пределы совпадают с hardware.conveyor.Conveyor. Ползунок
// показывает проценты от максимальной скорости: 25 % = 5000 шаг/с.
const CONVEYOR_SPEED_MIN = 5000;
const CONVEYOR_SPEED_MAX = 20000;

let conveyorSpeedPending = false;
let conveyorSpeedEditing = false;

function conveyorPercentToSpeed(percent) {
    return Math.round(CONVEYOR_SPEED_MAX * Number(percent) / 100);
}

function conveyorSpeedToPercent(speed) {
    const value = Math.round(Number(speed) / CONVEYOR_SPEED_MAX * 100);
    return Math.max(0, Math.min(100, value));
}

function updateRangeFill(slider) {
    const min = Number(slider.min) || 0;
    const max = Number(slider.max) || 100;
    const value = Number(slider.value) || 0;
    const percent = max > min
        ? Math.max(0, Math.min(100, (value - min) / (max - min) * 100))
        : 0;
    slider.style.setProperty('--fill', `${percent.toFixed(1)}%`);
}

function formatConveyorSpeed(percent) {
    // В компактной строке показываем проценты от максимума.
    return `${Math.round(percent)} %`;
}

function updateConveyorSpeed(ls) {
    const slider = document.getElementById('conveyor-speed');
    const output = document.getElementById('conveyor-speed-value');
    if (!slider || !output) return;
    const maxSpeed = Number.isFinite(ls.conveyor_speed_max)
        ? Number(ls.conveyor_speed_max) : CONVEYOR_SPEED_MAX;
    const minSpeed = Number.isFinite(ls.conveyor_speed_min)
        ? Number(ls.conveyor_speed_min) : CONVEYOR_SPEED_MIN;
    const percentMin = Math.max(1, Math.round(minSpeed / maxSpeed * 100));
    slider.min = String(percentMin);
    slider.max = '100';
    slider.disabled = !ls.speed_allowed || state.offline || state.controlPending || conveyorSpeedPending;
    if (conveyorSpeedEditing || conveyorSpeedPending || !Number.isFinite(ls.conveyor_speed)) return;
    const percent = Number.isFinite(ls.conveyor_speed_percent)
        ? Number(ls.conveyor_speed_percent)
        : conveyorSpeedToPercent(ls.conveyor_speed);
    slider.value = String(percent);
    updateRangeFill(slider);
    output.textContent = formatConveyorSpeed(percent);
}

// ─── Паузы инспекции ─────────────────────────────────────────

const INSPECTION_TIMING_FIELDS = [
    {key: 'settle_time', sliderId: 'settle-time', outputId: 'settle-time-value'},
    {key: 'review_time', sliderId: 'review-time', outputId: 'review-time-value'},
];

let inspectionTimingsPending = false;
const inspectionTimingEditing = {settle_time: false, review_time: false};

function formatSeconds(value) {
    return `${Number(value).toFixed(1)} с`;
}

function updateInspectionTimings(ls) {
    const timings = ls.inspection_timings || {};
    const allowed = ls.timings_allowed === true
        && !state.offline && !state.controlPending && !inspectionTimingsPending;
    INSPECTION_TIMING_FIELDS.forEach(({key, sliderId, outputId}) => {
        const slider = document.getElementById(sliderId);
        const output = document.getElementById(outputId);
        if (!slider || !output) return;
        slider.disabled = !allowed;
        if (inspectionTimingEditing[key] || inspectionTimingsPending) return;
        const value = Number(timings[key]);
        if (!Number.isFinite(value)) {
            output.textContent = '—';
            return;
        }
        slider.value = String(value);
        updateRangeFill(slider);
        output.textContent = formatSeconds(value);
    });
}

function readInspectionTimings() {
    return {
        settle_time: Number(document.getElementById('settle-time').value),
        review_time: Number(document.getElementById('review-time').value),
    };
}

function setupButtons() {
    const speedSlider = document.getElementById('conveyor-speed');
    if (speedSlider) {
        speedSlider.addEventListener('input', () => {
            conveyorSpeedEditing = true;
            const percent = Number(speedSlider.value);
            const output = document.getElementById('conveyor-speed-value');
            output.textContent = formatConveyorSpeed(percent);
            updateRangeFill(speedSlider);
        });
        speedSlider.addEventListener('change', async () => {
            conveyorSpeedEditing = false;
            if (speedSlider.disabled || conveyorSpeedPending || state.offline) return;
            const percent = Number(speedSlider.value);
            conveyorSpeedPending = true;
            speedSlider.disabled = true;
            try {
                await apiPostJson('/api/conveyor/speed', {
                    speed: conveyorPercentToSpeed(percent),
                    percent,
                }, true);
            } finally {
                conveyorSpeedPending = false;
                requestImmediateStatus();
            }
        });
    }

    INSPECTION_TIMING_FIELDS.forEach(({key, sliderId, outputId}) => {
        const slider = document.getElementById(sliderId);
        const output = document.getElementById(outputId);
        if (!slider || !output) return;
        slider.addEventListener('input', () => {
            inspectionTimingEditing[key] = true;
            updateRangeFill(slider);
            output.textContent = formatSeconds(slider.value);
        });
        slider.addEventListener('change', async () => {
            inspectionTimingEditing[key] = false;
            if (slider.disabled || inspectionTimingsPending || state.offline) return;
            inspectionTimingsPending = true;
            INSPECTION_TIMING_FIELDS.forEach(field => {
                const el = document.getElementById(field.sliderId);
                if (el) el.disabled = true;
            });
            try {
                await apiPostJson(
                    '/api/inspection/timings',
                    readInspectionTimings(),
                    true,
                );
            } finally {
                inspectionTimingsPending = false;
                requestImmediateStatus();
            }
        });
    });

    if (els.splashExit) {
        els.splashExit.addEventListener('click', async () => {
            els.splashExit.disabled = true;
            clearControlError();
            const result = await apiPost('/api/exit', true);
            if (!result) els.splashExit.disabled = false;
        });
    }

    els.btnMain.addEventListener('click', async () => {
        if (els.btnMain.disabled) return;
        const command = els.btnMain.dataset.command;
        flashButton(els.btnMain);
        await submitControl('/api/' + command);
    });

    els.btnStop.addEventListener('click', async () => {
        if (els.btnStop.disabled) return;
        flashButton(els.btnStop);
        await submitControl('/api/' + els.btnStop.dataset.command);
    });

    els.btnExit.addEventListener('click', async () => {
        if (els.btnExit.disabled || state.batchSelected) return;
        flashButton(els.btnExit);
        await submitControl('/api/exit');
    });

}

// ─── State overlay ───────────────────────────────────────────

function updateStateOverlay(ls) {
    const lineState     = ls.state || 'IDLE';
    const exitRequested = ls.exit_requested;

    let mainCode = '';
    let mainText = '';
    let subText  = '';
    let peekable = false;

    if (lineState === 'OFFLINE' || state.offline) {
        mainCode = 'OFFLINE';
        mainText = 'НЕТ СВЯЗИ';
        subText = 'Нет связи с системой управления. Команды заблокированы.';
        peekable = false;
    } else if (state.startPending) {
        mainCode = 'STARTING';
        mainText = 'ПОДГОТОВКА К ПУСКУ';
        subText = 'Распределитель устанавливается в рабочее положение';
        peekable = false;
    } else if (lineState === 'FAULT') {
        mainCode = 'FAULT';
        mainText = 'АВАРИЯ';
        const remaining = ls.in_line || 0;
        const reason = ls.fault_reason || 'Произошла ошибка';
        subText = remaining > 0
            ? `${reason}. Корпусов на линии: ${remaining}.`
            : reason;
        peekable = false;
    } else if (exitRequested && lineState === 'STOPPING') {
        mainCode = 'DRAINING';
        mainText = 'ОСТАНОВКА ЛИНИИ';
        const remaining = ls.in_line || 0;
        subText = remaining > 0
            ? `На линии осталось корпусов: ${remaining}`
            : 'Завершение работы...';
        peekable = true;
    } else if (state.selectedAnalysisActive) {
        // Оператор запросил стоп-кадр выбранной камеры: не закрываем его
        // большим состоянием IDLE/STOPPED поверх изображения.
        mainText = '';
    } else if (lineState === 'PAUSED') {
        if (state.jogActive) {
            mainText = '';
        } else {
            mainCode = 'PAUSED';
            mainText = 'ПАУЗА В ЦИКЛЕ';
            subText = 'Доступна ручная коррекция ленты. Нажмите ПРОДОЛЖИТЬ';
            peekable = true;
        }
    } else if (lineState === 'STOPPED') {
        if (state.jogActive) {
            mainText = '';
        } else {
            mainCode = 'STOPPED';
            mainText = 'ЛИНИЯ ОСТАНОВЛЕНА';
            subText  = 'Нажмите ПУСК для продолжения';
            peekable = false;
        }
    } else if (lineState === 'STOPPING') {
        mainCode = 'STOPPING';
        mainText = 'ОСТАНОВКА ЛИНИИ';
        subText  = `На линии осталось корпусов: ${ls.in_line || 0}`;
        peekable = true;
    } else if (lineState === 'IDLE') {
        if (state.jogActive) {
            mainText = '';
        } else {
            mainCode = 'IDLE';
            mainText = 'ГОТОВА К ПУСКУ';
            subText  = 'Нажмите ПУСК для начала работы';
            peekable = false;
        }
    }

    if (mainText) {
        els.cameraOverlay.dataset.mainText = mainCode;
        els.cameraOverlay.dataset.peekable = peekable ? '1' : '0';

        if (els.cameraOverlay.dataset.renderedMain !== mainText
            || els.cameraOverlay.dataset.renderedSub !== subText) {
            els.cameraOverlay.innerHTML = `
                <div class="camera-overlay-main"></div>
                <div class="camera-overlay-sub"></div>
            `;
            els.cameraOverlay.dataset.renderedMain = mainText;
            els.cameraOverlay.dataset.renderedSub  = subText;
        }

        const mainEl = els.cameraOverlay.querySelector('.camera-overlay-main');
        const subEl  = els.cameraOverlay.querySelector('.camera-overlay-sub');
        if (mainEl) setIfChanged(mainEl, mainText);
        if (subEl)  setIfChanged(subEl, subText);

        els.cameraOverlay.classList.remove('is-hidden');

        if (peekable && state.cameraHovered) {
            els.cameraOverlay.classList.add('overlay-peek');
        } else {
            els.cameraOverlay.classList.remove('overlay-peek');
        }
    } else {
        els.cameraOverlay.classList.add('is-hidden');
        els.cameraOverlay.dataset.mainText    = '';
        els.cameraOverlay.dataset.peekable    = '0';
        els.cameraOverlay.dataset.renderedMain = '';
        els.cameraOverlay.dataset.renderedSub  = '';
    }
}


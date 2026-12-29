// diagnostics.js — стабилизированный модуль предстартовой диагностики
//                    и анализа выбранного кадра
'use strict';

function disableSelectedAnalysisButton() {
    if (els.analyzeSelectedFrame) els.analyzeSelectedFrame.disabled = true;
}

const CAMERA_ACTION_ENTER_DURATION_MS = 520;
const CAMERA_ACTION_LEAVE_DURATION_MS = 480;

function cameraActionAnimationDurationMs(entering) {
    const reduceMotion = typeof window !== 'undefined'
        && typeof window.matchMedia === 'function'
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) return 1;
    return entering
        ? CAMERA_ACTION_ENTER_DURATION_MS
        : CAMERA_ACTION_LEAVE_DURATION_MS;
}

function setCameraActionVisibility(button, visible) {
    if (!button) return;
    const hidden = button.classList.contains('is-hidden');
    const entering = button.classList.contains('camera-action-entering');
    const leaving = button.classList.contains('camera-action-leaving');
    if (visible && !hidden && !leaving) return;
    if (!visible && ((hidden && !entering) || leaving)) return;

    if (button._cameraActionTimer !== null && button._cameraActionTimer !== undefined) {
        clearTimeout(button._cameraActionTimer);
    }
    button._cameraActionTimer = null;

    if (visible) {
        button.classList.remove('is-hidden', 'camera-action-entering', 'camera-action-leaving');
        button.removeAttribute('aria-hidden');
        button.removeAttribute('tabindex');
        void button.offsetWidth;
        button.classList.add('camera-action-entering');
        button._cameraActionTimer = setTimeout(() => {
            button._cameraActionTimer = null;
            button.classList.remove('camera-action-entering');
        }, cameraActionAnimationDurationMs(true));
        return;
    }

    button.setAttribute('aria-hidden', 'true');
    button.setAttribute('tabindex', '-1');
    button.classList.remove('camera-action-entering', 'camera-action-leaving');
    void button.offsetWidth;
    button.classList.add('camera-action-leaving');
    button._cameraActionTimer = setTimeout(() => {
        button._cameraActionTimer = null;
        if (!button.classList.contains('camera-action-leaving')) return;
        button.classList.remove('camera-action-leaving');
        button.classList.add('is-hidden');
    }, cameraActionAnimationDurationMs(false));
}

// Анализ кадра возможен только при выбранной партии в предстартовом
// состоянии; активный кадр остаётся доступен для возврата к живому потоку.
function canStartSelectedFrameAnalysis() {
    return state.batchSelected === true
        && ['IDLE', 'STOPPED'].includes(state.lineState);
}

function updateSelectedAnalysisStatus(ls) {
    if (!els.analyzeSelectedFrame) return;
    const selected = ls.selected_analysis || {};
    const wasActive = state.selectedAnalysisActive;
    const wasLiveStreaming = state.liveStreaming;
    state.selectedAnalysisActive = selected.active === true;
    state.selectedAnalysisRole = selected.role || null;
    if (wasActive !== state.selectedAnalysisActive && typeof updateThresholdsPanel === 'function') {
        updateThresholdsPanel();
    }

    // Статистика справа не сворачивается: правая панель статична и ничего
    // не прячет ни при анализе кадра, ни при переходах состояний.

    const live = ls.live || {};
    const staticRoles = Array.isArray(live.static_roles) ? live.static_roles : [];
    const process = ls.process || {};
    const inspectionRoles = Array.isArray(process.inspection_roles) ? process.inspection_roles : [];
    const phase = String(process.phase || '').toUpperCase();
    const inspectionDisplay = inspectionRoles.includes(state.currentCamera)
        && isInspectionDisplayPhase(phase);
    const selectedRoleStatic = live.all_roles_static === true
        || staticRoles.includes(state.currentCamera)
        || inspectionDisplay
        // Совместимость со статусом backend до ролевых пауз.
        || (live.static === true && live.streaming === false && staticRoles.length === 0);
    // Источник главной камеры зависит от её собственной роли, а не от
    // inspection другой группы камер.
    state.liveStreaming = live.running === true && !selectedRoleStatic;

    if (wasLiveStreaming !== state.liveStreaming && typeof applyMainCameraSource === 'function') {
        applyMainCameraSource();
    }

    const controls = ls.controls || {};
    const canStartAnalysis = canStartSelectedFrameAnalysis();
    const allowed = state.selectedAnalysisActive
        ? controls.selected_model_release === true
        : canStartAnalysis && controls.selected_model_analysis === true;
    const showAnalysis = canStartAnalysis || state.selectedAnalysisActive;
    els.analyzeSelectedFrame.disabled = !allowed || state.selectedAnalysisPending || state.offline || !state.currentCamera;
    setCameraActionVisibility(els.analyzeSelectedFrame, showAnalysis);
    els.analyzeSelectedFrame.setAttribute(
        'aria-label',
        state.selectedAnalysisActive ? 'Вернуть поток' : 'Анализ кадра',
    );
    els.analyzeSelectedFrame.setAttribute('aria-pressed', state.selectedAnalysisActive ? 'true' : 'false');
    els.analyzeSelectedFrame.classList.toggle('analysis-active', state.selectedAnalysisActive);

    if (typeof applyLiveBadge === 'function') applyLiveBadge(state.jogActive);
    updateViewModeControls();

    if (state.selectedAnalysisActive) {
        showSelectedAnalysisFrame(state.selectedAnalysisRole);
    } else if (wasActive) {
        returnSelectedCameraToLive();
    }
}

// ——— выбранный кадр: кнопки ———

function setupSelectedFrameAnalysis() {
    if (!els.analyzeSelectedFrame) return;
    els.analyzeSelectedFrame.addEventListener('click', async () => {
        if (els.analyzeSelectedFrame.disabled || state.selectedAnalysisPending) return;
        if (!state.selectedAnalysisActive && !canStartSelectedFrameAnalysis()) return;
        state.selectedAnalysisPending = true;
        // Блокируем редактирование порогов сразу: анализируемый стоп-кадр
        // должен оставаться привязанным к уже применённым значениям.
        if (typeof updateThresholdsPanel === 'function') updateThresholdsPanel();
        updateViewModeControls();
        els.analyzeSelectedFrame.disabled = true;
        state.backendControls = {
            ...state.backendControls,
            start: false, jog_hold: false,
            camera_diagnostic: false, vision_rule_diagnostic: false, selected_model_analysis: false,
        };
        applyButtonsForState(state.lineState, state.serverExitRequested, state.backendControls);
        if (els.jogPanel) {
            els.jogPanel.querySelectorAll('.jog-hold-btn').forEach(b => { b.disabled = true; });
        }
        clearControlError();
        try {
            if (state.selectedAnalysisActive) {
                await apiPost('/api/diagnostics/selected/release', true);
            } else {
                const role = state.currentCamera;
                if (!role) return;
                await apiPost(`/api/diagnostics/selected/${encodeURIComponent(role)}`, true);
            }
        } finally {
            state.selectedAnalysisPending = false;
            updateViewModeControls();
            requestImmediateStatus();
        }
    });
}

// Совместимость с тестами — минимальный экспорт
if (typeof window !== 'undefined') {
    window.updateSelectedAnalysisStatus = updateSelectedAnalysisStatus;
}

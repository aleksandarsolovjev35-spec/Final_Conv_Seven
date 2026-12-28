'use strict';

let batchActionPending = false;
let refreshBatchesBusy = false;
let batchLoadingDepth = 0;
let batchListRenderKey = '';

// Место кнопки зависит только от состояния линии: во время цикла возврат
// невозможен, поэтому поле названия занимает её место. Pending запроса —
// это не «нельзя вернуться», а просто «уже выполняем»: кнопка остаётся
// видимой и лишь блокируется на время запроса.
function batchReturnAllowedByLine() {
    return ['IDLE', 'STOPPED'].includes(state.lineState)
        && !state.offline;
}

function batchReturnAvailable() {
    return batchReturnAllowedByLine() && !batchActionPending;
}

function syncActiveBatchReturn() {
    const bar = document.querySelector('.stats-summary-bar');
    const button = document.getElementById('active-batch-detach');
    if (!bar || !button) return;
    const placeAvailable = batchReturnAllowedByLine();
    const clickable = batchReturnAvailable();
    const nextState = placeAvailable ? 'available' : 'locked';

    if (bar.dataset.returnState !== nextState) {
        bar.dataset.returnState = nextState;
    }

    button.disabled = !clickable;
    button.setAttribute('aria-disabled', String(!clickable));
    if (placeAvailable) {
        button.removeAttribute('aria-hidden');
        button.removeAttribute('tabindex');
        if (clickable) {
            button.removeAttribute('aria-busy');
            button.setAttribute('aria-label', 'Вернуться к списку партий');
        } else {
            button.setAttribute('aria-busy', 'true');
            button.setAttribute('aria-label', 'Возврат к списку партий: загрузка');
        }
    } else {
        button.setAttribute('aria-hidden', 'true');
        button.setAttribute('tabindex', '-1');
        button.removeAttribute('aria-busy');
        button.setAttribute(
            'aria-label', 'Возврат к списку партий недоступен',
        );
    }
}

function syncBatchManagementButtons() {
    const sync = () => {
        const openBtn = document.getElementById('batch-open');
        if (openBtn) openBtn.disabled = !batchReturnAvailable();
        syncActiveBatchReturn();
    };
    const curtainPanel = document.getElementById('stats-panel');
    if (curtainPanel) {
        queueBatchSlotViewUpdate(curtainPanel, 'batch-management', sync);
    } else {
        sync();
    }
}

function batchOperatorStats(item = {}) {
    return Array.isArray(item.operator_stats) ? item.operator_stats : [];
}

function batchSlotReducedMotion() {
    return typeof window.matchMedia === 'function'
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function cancelBatchSlotCurtain(curtainPanel) {
    const curtain = curtainPanel._batchSlotCurtain;
    if (curtain) {
        if (curtain.holdTimer != null) clearTimeout(curtain.holdTimer);
        if (curtain.onDropEnd) curtainPanel.removeEventListener('animationend', curtain.onDropEnd);
        if (curtain.onRaiseEnd) curtainPanel.removeEventListener('animationend', curtain.onRaiseEnd);
    }
    curtainPanel.classList.remove('is-curtain-dropping', 'is-curtain-covered', 'is-curtain-raising');
    curtainPanel._batchSlotCurtain = null;
}

function queueBatchSlotViewUpdate(curtainPanel, key, callback) {
    if (typeof callback !== 'function') return;
    const curtain = curtainPanel._batchSlotCurtain;
    if (!curtain) {
        callback();
        return;
    }
    if (curtainPanel.classList.contains('is-curtain-dropping')
        || curtainPanel.classList.contains('is-curtain-raising')) {
        curtain.pendingViewUpdates.set(key, callback);
        return;
    }
    callback();
}

function flushBatchSlotViewUpdates(curtainPanel, curtain) {
    if (curtainPanel._batchSlotCurtain !== curtain) return;
    const updates = [...curtain.pendingViewUpdates.values()];
    curtain.pendingViewUpdates.clear();
    updates.forEach(callback => callback());
}

function batchSlotContentReady(targetMode) {
    return targetMode === 'thresholds'
        ? state.thresholdsRendered
        : state.batchListRendered;
}

function waitForBatchSlotContent(curtainPanel, curtain) {
    const checkContent = () => {
        if (curtainPanel._batchSlotCurtain !== curtain) return;
        if (!batchSlotContentReady(curtain.targetMode)) {
            curtain.holdTimer = setTimeout(checkContent, 32);
            return;
        }

        const nextFrame = callback => {
            if (typeof window.requestAnimationFrame === 'function') {
                window.requestAnimationFrame(callback);
            } else {
                curtain.holdTimer = setTimeout(callback, 16);
            }
        };
        // Два кадра: сначала браузер применяет новый режим, затем успевает
        // отрисовать его под закрытой шторкой, и только после этого она пойдёт вверх.
        nextFrame(() => {
            if (curtainPanel._batchSlotCurtain !== curtain) return;
            nextFrame(() => {
                if (curtainPanel._batchSlotCurtain !== curtain) return;
                const holdMs = batchSlotReducedMotion() ? 0 : 180;
                curtain.holdTimer = setTimeout(() => {
                    if (curtainPanel._batchSlotCurtain !== curtain) return;
                    curtainPanel.classList.remove('is-curtain-covered');
                    curtainPanel.classList.add('is-curtain-raising');
                    curtainPanel.addEventListener('animationend', curtain.onRaiseEnd);
                }, holdMs);
            });
        });
    };
    checkContent();
}

function animateBatchSlotWithCurtain(slotPanel, curtainPanel, targetMode) {
    if (slotPanel.dataset.slotMode === targetMode) return;
    cancelBatchSlotCurtain(curtainPanel);

    const curtain = {
        targetMode,
        holdTimer: null,
        onDropEnd: null,
        onRaiseEnd: null,
        pendingViewUpdates: new Map(),
    };
    curtainPanel._batchSlotCurtain = curtain;

    curtain.onRaiseEnd = (event) => {
        if (event.target !== curtainPanel || event.animationName !== 'batchPanelCurtainRaise') return;
        curtainPanel.removeEventListener('animationend', curtain.onRaiseEnd);
        if (curtainPanel._batchSlotCurtain !== curtain) return;
        curtainPanel.classList.remove('is-curtain-raising');
        const pendingUpdates = [...curtain.pendingViewUpdates.values()];
        curtain.pendingViewUpdates.clear();
        curtainPanel._batchSlotCurtain = null;
        pendingUpdates.forEach(callback => callback());
    };

    curtain.onDropEnd = (event) => {
        if (event.target !== curtainPanel || event.animationName !== 'batchPanelCurtainDrop') return;
        curtainPanel.removeEventListener('animationend', curtain.onDropEnd);
        if (curtainPanel._batchSlotCurtain !== curtain) return;
        curtainPanel.classList.remove('is-curtain-dropping');
        curtainPanel.classList.add('is-curtain-covered');
        slotPanel.dataset.slotMode = targetMode;
        flushBatchSlotViewUpdates(curtainPanel, curtain);
        waitForBatchSlotContent(curtainPanel, curtain);
    };

    // Сбрасываем прежнее состояние, чтобы новая шторка стартовала сверху.
    void curtainPanel.offsetWidth;
    curtainPanel.addEventListener('animationend', curtain.onDropEnd);
    curtainPanel.classList.add('is-curtain-dropping');
}

function setBatchSlot(selected, updatePanel, updateKey = 'batch-status') {
    const slotPanel = document.getElementById('thresholds-panel');
    if (!slotPanel) return;
    const curtainPanel = document.getElementById('stats-panel') || slotPanel;
    const nextSelected = Boolean(selected);
    const targetMode = nextSelected ? 'thresholds' : 'batches';
    const changed = state.batchSelected !== nextSelected;
    state.batchSelected = nextSelected;

    if (state.splashActive || batchSlotReducedMotion()) {
        // Под splash или при reduced motion применяем режим сразу, не ожидая
        // animationend от скрытого либо неподвижного элемента.
        cancelBatchSlotCurtain(curtainPanel);
        slotPanel.dataset.slotMode = targetMode;
    } else {
        const activeCurtain = curtainPanel._batchSlotCurtain;
        if (activeCurtain && activeCurtain.targetMode !== targetMode) {
            cancelBatchSlotCurtain(curtainPanel);
        }
        if (!curtainPanel._batchSlotCurtain && slotPanel.dataset.slotMode !== targetMode) {
            animateBatchSlotWithCurtain(slotPanel, curtainPanel, targetMode);
        }
    }
    queueBatchSlotViewUpdate(curtainPanel, updateKey, updatePanel);

    if (changed) {
        if (typeof updateArchiveButton === 'function') updateArchiveButton();
        if (typeof renderOperatorChip === 'function') renderOperatorChip();
        if (typeof updateYoloFeedbackButtons === 'function') {
            updateYoloFeedbackButtons();
        }
    }
}

function markBatchListRendered() {
    state.batchListRendered = true;
    if (typeof checkUiReady === 'function') checkUiReady();
}

function renderBatchList(items = [], activeId = null) {
    const list = document.getElementById('batch-list');
    if (!list) return;
    // Статус опрашивается каждые 100 мс в цикле: не пересобираем список,
    // если данные не изменились. Иначе карточки «прогружаются» заново.
    const key = JSON.stringify({items, activeId});
    if (batchListRenderKey === key && list.childNodes.length) {
        markBatchListRendered();
        return;
    }
    batchListRenderKey = key;
    // При обновлении данных и возврате из партии сохраняем раскрытую карточку.
    const expandedBatchIds = new Set(
        Array.from(list.querySelectorAll('.batch-card:not(.is-collapsed)'))
            .map(card => card.dataset.batchId)
            .filter(Boolean),
    );
    const fragment = document.createDocumentFragment();
    if (!items.length) {
        const empty = document.createElement('div');
        empty.className = 'batch-card-meta';
        empty.textContent = 'Архив партий пока пуст';
        fragment.appendChild(empty);
        list.replaceChildren(fragment);
        markBatchListRendered();
        return;
    }
    items.forEach(item => {
        const card = document.createElement('div');
        const batchId = String(item.batch_id ?? '');
        card.dataset.batchId = batchId;
        card.className = expandedBatchIds.has(batchId)
            ? 'batch-card'
            : 'batch-card is-collapsed';
        card.addEventListener('contextmenu', (e) => {
            if (!card.classList.contains('is-collapsed')) {
                e.preventDefault();
                card.classList.add('is-collapsed');
            }
        });

        // Шапка: название партии, галочка «партию возвращали» и крестик
        // закрытия для открытой партии.
        const head = document.createElement('div');
        head.className = 'batch-card-head';
        const title = document.createElement('span');
        title.className = 'batch-card-id';
        title.textContent = item.batch_id;
        const isOpen = item.status === 'OPEN' && !item.zipped;
        // Галочка говорит, что партию возвращали: признак хранится в
        // метаданных batch.json и передаётся аналитику.
        const returned = document.createElement('label');
        returned.className = 'batch-card-returned';
        const returnedInput = document.createElement('input');
        returnedInput.type = 'checkbox';
        returnedInput.checked = item.returned === true;
        returnedInput.disabled = batchActionPending || !isOpen;
        returnedInput.setAttribute('aria-label', 'Партию возвращали');
        returned.addEventListener('click', (e) => e.stopPropagation());
        returnedInput.addEventListener('change', () => {
            if (batchActionPending) return;
            batchRequest('/api/batches/returned', {
                batch_id: item.batch_id,
                returned: returnedInput.checked,
            });
        });
        const returnedText = document.createElement('span');
        returnedText.textContent = 'ВОЗВРАЩЕНА';
        returned.append(returnedInput, returnedText);
        head.append(title, returned);
        if (isOpen) {
            card.classList.add('is-open-card');
            if (item.batch_id === activeId) {
                card.classList.add('is-active-card');
            }
            card.addEventListener('click', () => {
                if (batchActionPending) return;
                if (card.classList.contains('is-collapsed')) {
                    list.querySelectorAll('.batch-card:not(.is-collapsed)').forEach(other => {
                        other.classList.add('is-collapsed');
                    });
                    card.classList.remove('is-collapsed');
                    return;
                }
                if (item.batch_id !== activeId) {
                    batchRequest('/api/batches/resume', {batch_id: item.batch_id});
                }
            });
            const close = document.createElement('button');
            close.type = 'button';
            close.className = 'batch-card-close';
            close.textContent = '✕';
            close.setAttribute('aria-label', 'Закрыть партию');
            close.setAttribute('aria-haspopup', 'dialog');
            close.disabled = batchActionPending;
            close.addEventListener('click', (e) => {
                e.stopPropagation();
                openBatchCloseModal(item);
            });
            head.append(close);
        } else {
            card.addEventListener('click', () => {
                card.classList.toggle('is-collapsed');
            });
        }

        // Блок «СТАТИСТИКА»: плитки счётчиков.
        const statsSection = document.createElement('div');
        statsSection.className = 'batch-card-section';
        const statsHead = document.createElement('div');
        statsHead.className = 'batch-card-heading';
        statsHead.textContent = 'СТАТИСТИКА';
        const statsGrid = document.createElement('div');
        statsGrid.className = 'batch-card-stats';
        const counts = item.counts || {};
        [
            ['годных', counts.good, 'is-good'],
            ['брак', counts.bad, 'is-bad'],
            ['зачистка', counts.cleanup, 'is-cleanup'],
        ].forEach(([label, value, cls]) => {
            const tile = document.createElement('div');
            tile.className = `batch-card-stat ${cls}`;
            tile.setAttribute('aria-label', label);
            const tileValue = document.createElement('span');
            tileValue.className = 'batch-card-stat-value';
            tileValue.textContent = value || 0;
            tile.append(tileValue);
            statsGrid.appendChild(tile);
        });
        const body = document.createElement('div');
        body.className = 'batch-card-body';
        const bodyInner = document.createElement('div');
        bodyInner.className = 'batch-card-body-inner';
        statsSection.append(statsHead, statsGrid);
        bodyInner.append(statsSection);

        // Блок «УЧАСТНИКИ»: имя слева, личный итог справа.
        const opRows = batchOperatorStats(item);
        if (opRows.length) {
            const ops = document.createElement('div');
            ops.className = 'batch-card-section batch-card-ops';
            const opsHead = document.createElement('div');
            opsHead.className = 'batch-card-heading';
            opsHead.textContent = 'УЧАСТНИКИ';
            ops.appendChild(opsHead);
            opRows.forEach(entry => {
                const row = document.createElement('div');
                row.className = 'batch-card-op';
                const name = document.createElement('div');
                name.className = 'batch-card-op-name';
                const nameText = document.createElement('span');
                nameText.className = 'batch-card-op-name-text';
                nameText.textContent = entry.operator || '—';
                name.append(nameText);
                const count = document.createElement('div');
                count.className = 'batch-card-stat is-accent batch-card-op-stat';
                count.setAttribute('aria-label', 'всего деталей');
                const countValue = document.createElement('span');
                countValue.className = 'batch-card-stat-value';
                countValue.textContent = entry.parts || 0;
                count.append(countValue);
                row.append(name, count);
                ops.appendChild(row);
            });
            bodyInner.appendChild(ops);
        }
        body.appendChild(bodyInner);
        card.append(head, body);
        fragment.appendChild(card);
    });
    // Одна вставка в DOM: карточки не появляются по одной на глазах.
    list.replaceChildren(fragment);
    markBatchListRendered();
}

// ─── Модальное окно закрытия партии ────────────────────────────────
// Закрытие необратимо, поэтому крестик карточки открывает подтверждение
// в стиле остальных окон HMI вместо браузерного confirm().

let batchClosePendingId = null;
let batchCloseReturnFocus = null;

function isBatchCloseModalOpen() {
    const modal = document.getElementById('batch-close-modal');
    return !!(modal && !modal.classList.contains('is-hidden'));
}

function openBatchCloseModal(item) {
    const modal = document.getElementById('batch-close-modal');
    if (!modal || !item || !item.batch_id || batchActionPending) return;
    batchClosePendingId = item.batch_id;
    batchCloseReturnFocus = document.activeElement;
    const nameNode = document.getElementById('batch-close-name');
    if (nameNode) nameNode.textContent = item.batch_id;
    const counts = item.counts || {};
    const values = {
        'batch-close-total': counts.total,
        'batch-close-good': counts.good,
        'batch-close-bad': counts.bad,
        'batch-close-cleanup': counts.cleanup,
    };
    Object.entries(values).forEach(([id, value]) => {
        const node = document.getElementById(id);
        if (node) node.textContent = value || 0;
    });
    const note = document.getElementById('batch-close-note');
    if (note) {
        note.textContent = (counts.total || 0) > 0
            ? 'Партия будет завершена, упакована в архив и отправлена аналитику.'
            : 'Партия пуста: она будет удалена без архива и отправки аналитику.';
    }
    modal.classList.remove('is-hidden');
    const cancelBtn = document.getElementById('batch-close-cancel');
    if (cancelBtn && typeof cancelBtn.focus === 'function') {
        // Необратимое действие: фокус сразу на отмене, а не на подтверждении.
        cancelBtn.focus();
    }
}

function closeBatchCloseModal() {
    const modal = document.getElementById('batch-close-modal');
    if (!modal) return;
    modal.classList.add('is-hidden');
    batchClosePendingId = null;
    const returnFocus = batchCloseReturnFocus;
    batchCloseReturnFocus = null;
    if (returnFocus && returnFocus.isConnected
        && typeof returnFocus.focus === 'function') {
        returnFocus.focus();
    }
}

function confirmBatchClose() {
    const batchId = batchClosePendingId;
    if (!batchId || batchActionPending) return;
    closeBatchCloseModal();
    batchRequest('/api/batches/close', {batch_id: batchId});
}

function updateBatchStatus(batch) {
    if (!batch) return;
    const selected = batch.selected === true;
    const activeName = batch.batch_id || '—';
    // Status polls omit the list. Keep their deferred UI update under a
    // separate key so one cannot replace a pending fresh /api/batches render.
    const updateKey = Array.isArray(batch.batches)
        ? 'batch-status-with-list'
        : 'batch-status';
    setBatchSlot(selected, () => {
        // Весь видимый статус правой панели меняется только под опущенной
        // шторкой, чтобы новые данные не опередили её движение. При выбранной
        // партии под шторкой поднимаем оператора над сводкой партии.
        const statsPanel = document.getElementById('stats-panel');
        if (statsPanel) statsPanel.classList.toggle('has-selected-batch', selected);
        const cycleStats = document.getElementById('stats-summary');
        if (cycleStats) cycleStats.classList.toggle('is-hidden', !selected);
        const activeToolbar = document.getElementById('active-batch-toolbar');
        if (activeToolbar) activeToolbar.hidden = !selected;
        const nameNode = document.getElementById('active-batch-name');
        if (nameNode) nameNode.textContent = activeName;
        if (Array.isArray(batch.batches)) {
            // В выбранном режиме список не виден: не пересобираем его на каждом
            // статусном тике, а обновляем данные при возврате к партиям.
            if (!selected || !state.batchListRendered) {
                renderBatchList(batch.batches, selected ? batch.batch_id : null);
            } else {
                markBatchListRendered();
            }
        } else {
            markBatchListRendered();
        }
        syncBatchManagementButtons();
    }, updateKey);
    if (typeof applyButtonsForState === 'function') {
        applyButtonsForState(state.lineState, state.serverExitRequested, state.backendControls);
    }
}

function setBatchLoading(loading) {
    const panel = document.getElementById('thresholds-panel');
    if (!panel) return;
    // Предзагрузка и действие пользователя могут идти одновременно:
    // счётчик не даёт одному запросу снять индикатор другого.
    if (loading) {
        batchLoadingDepth += 1;
        panel.dataset.batchLoading = 'true';
        return;
    }
    batchLoadingDepth = Math.max(0, batchLoadingDepth - 1);
    if (batchLoadingDepth === 0) delete panel.dataset.batchLoading;
}

async function batchRequest(path, payload) {
    if (batchActionPending || state.offline) return;
    batchActionPending = true;
    setBatchLoading(true);
    // Стрелка остаётся на месте: на время запроса она только disabled.
    syncBatchManagementButtons();
    document.querySelectorAll('#batch-list .batch-card-close').forEach(btn => {
        btn.disabled = true;
    });
    document.querySelectorAll('#batch-list .batch-card-returned input').forEach(input => {
        input.disabled = true;
    });
    try {
        const result = await apiPostJson(path, payload, true);
        if (path === '/api/batches/open' && result && result.ok === true) {
            const idInput = document.getElementById('batch-id-input');
            if (idInput) idInput.value = '';
        }
        const tasks = [apiGet('/api/batches')];
        if (typeof fetchStatus === 'function') {
            tasks.push(fetchStatus());
        }
        const [batchesPayload] = await Promise.all(tasks);
        batchActionPending = false;
        const finalBatch = batchesPayload || (result && result.batch) || null;
        if (finalBatch) updateBatchStatus(finalBatch);
    } finally {
        batchActionPending = false;
        setBatchLoading(false);
        syncBatchManagementButtons();
        document.querySelectorAll('#batch-list .batch-card-close').forEach(btn => {
            btn.disabled = false;
        });
        document.querySelectorAll('#batch-list .batch-card-returned input').forEach(input => {
            input.disabled = false;
        });
    }
}

async function refreshBatches() {
    if (refreshBatchesBusy) return;
    refreshBatchesBusy = true;
    setBatchLoading(true);
    try {
        const payload = await apiGet('/api/batches');
        if (payload) updateBatchStatus(payload);
        else markBatchListRendered();
    } finally {
        refreshBatchesBusy = false;
        setBatchLoading(false);
    }
}

function setupBatchManagement() {
    const bind = (id, callback) => {
        const node = document.getElementById(id);
        if (node) node.addEventListener('click', callback);
    };
    bind('batch-open', () => {
        const input = document.getElementById('batch-id-input');
        batchRequest('/api/batches/open', {
            batch_id: input ? input.value.trim() : '',
        });
    });
    bind('batch-close-confirm', confirmBatchClose);
    bind('batch-close-cancel', closeBatchCloseModal);
    bind('batch-close-backdrop', closeBatchCloseModal);
    bind('active-batch-detach', () => {
        if (!batchReturnAvailable()) return;
        batchRequest('/api/batches/detach');
    });
}

document.addEventListener('DOMContentLoaded', () => {
    setupBatchManagement();
    refreshBatches();
});

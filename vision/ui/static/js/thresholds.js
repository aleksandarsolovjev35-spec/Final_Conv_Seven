// thresholds.js — стабилизированная панель порогов
// - исправлены гонки при быстром переключении камер и при drag ползунка
'use strict';

const THRESHOLD_EDITABLE_STATES = ['IDLE', 'STOPPED'];

let thresholdsData = null;
let thresholdsBusy = false;
let thresholdsAutoSaveBusy = false;
let thresholdsBodyKey = null;
let thresholdsDirty = false;
let thresholdsCardIndex = 0;

// Накопленная дельта колёсика, после которой список сдвигается на строку.
// Один щелчок мыши (deltaY ~100) — ровно один шаг; тачпад копит мелкие
// дельты до того же порога и даёт тот же построчный темп.
const THRESHOLDS_WHEEL_TICK = 60;

let _threshFetchSeq = 0;

function thresholdsEditableBase() {
    // Пороги редактируются только в JOG на остановленной линии. Во время
    // анализа выбранного стоп-кадра они уже применены к показанному
    // результату — редактирование блокируется, чтобы исключить изменение
    // задним числом. Сама панель видна всегда: правая колонка больше не
    // прячет блоки ни в каком состоянии.
    const jogMode = !!(state.jogActive || state.jogTogglePending);
    return (
        !state.splashActive
        && !state.offline
        && !state.serverExitRequested
        && jogMode
        && !state.selectedAnalysisActive
        && !state.selectedAnalysisPending
        && THRESHOLD_EDITABLE_STATES.includes(state.lineState)
        && !!state.currentCamera
    );
}

function thresholdsEditableNow() {
    return (
        thresholdsEditableBase()
        && !state.controlPending
        && !state.startPending
        && !state.jogBusy
        && !state.selectedAnalysisPending
    );
}

function setThresholdsStatus(message, kind) {
    if (!els.thresholdsStatus) return;
    setIfChanged(els.thresholdsStatus, message || '');
    els.thresholdsStatus.classList.toggle('is-error', kind === 'error');
}

async function fetchThresholds(role) {
    if (!role) return;
    if (thresholdsBusy) return;
    const mySeq = ++_threshFetchSeq;
    thresholdsBusy = true;
    const data = await apiGet(`/api/thresholds?role=${encodeURIComponent(role)}`);
    thresholdsBusy = false;
    if (mySeq !== _threshFetchSeq) return; // устаревший ответ
    if (!data) return;
    if (data.role !== state.currentCamera) {
        // Роль сменилась пока грузили — грузим актуальную
        fetchThresholds(state.currentCamera);
        return;
    }
    thresholdsData = data;
    renderThresholdsPanel();
}

function updateThresholdsPanel(force) {
    // Панель не скрывается ни в каком состоянии линии — блокируется
    // только редактирование (is-locked + disabled поля).
    if (!thresholdsData || thresholdsData.role !== state.currentCamera) {
        thresholdsDirty = false;
        thresholdsData = null;
        thresholdsBodyKey = null;
        setThresholdsStatus('', '');
        // Без связи с backend не долбим его запросами: панель остаётся
        // видимой, данные подтянутся, когда связь вернётся.
        // Под сплэшем данные тоже подтягиваем: основной интерфейс должен
        // открыться уже с готовыми строками порогов, а не догружать их.
        if (!state.offline && !state.serverExitRequested
            && (state.bootDone || !state.splashActive)) {
            fetchThresholds(state.currentCamera);
        }
        return;
    }
    if (force && !thresholdsDirty && !thresholdsBusy) {
        fetchThresholds(state.currentCamera);
        return;
    }
    renderThresholdsPanel();
}

function renderThresholdsPanel() {
    if (!thresholdsData) return;
    state.thresholdsRendered = true;
    if (typeof checkUiReady === 'function') checkUiReady();
    const editable = thresholdsEditableNow() && thresholdsData.editable !== false;
    if (els.thresholdsPanel) els.thresholdsPanel.classList.toggle('is-locked', !editable);
    const key = `${thresholdsData.role}|${thresholdsData.revision}`;
    if (key !== thresholdsBodyKey) {
        thresholdsBodyKey = key;
        renderThresholdsBody();
    }
    setThresholdInputsEditable(editable && !thresholdsAutoSaveBusy);
}

function buildThresholdItem(param) {
    const item = document.createElement('div');
    item.className = 'thresholds-item';
    const span = document.createElement('span');
    span.className = 'thresholds-item-label';
    span.textContent = param.label || param.key;
    const description = String(param.description || '').trim();
    // Подсказка всегда начинается с полного читаемого названия, чтобы
    // усечённую подпись можно было прочитать целиком; технический ключ —
    // только дополнение для тех, кому он нужен.
    const fullName = param.label || param.key;
    // Браузерных title-подсказок больше нет: полный текст остаётся
    // доступным скринридеру через aria-label.
    const accessibleName = [
        fullName,
        description,
        param.key && param.key !== fullName ? `Технический ключ: ${param.key}` : '',
    ].filter(Boolean).join('. ');
    span.setAttribute('aria-label', accessibleName);
    item.appendChild(span);
    const input = document.createElement('input');
    input.type = 'number';
    input.className = 'thresholds-input';
    input.dataset.key = param.key;
    input.step = param.step || 'any';
    if (typeof param.min === 'number') input.min = param.min;
    if (typeof param.max === 'number') input.max = param.max;
    input.dataset.readonly = param.readonly === true ? 'true' : 'false';
    if (param.readonly === true) input.disabled = true;
    input.setAttribute('aria-label', param.label || param.key);
    input.setAttribute('inputmode', 'decimal');
    input.value = param.value;
    item.appendChild(input);
    // Клик по названию или пустой области строки переводит фокус сразу
    // в поле ввода: редактируется значение, а не весь блок.
    item.addEventListener('click', event => {
        if (event.target === input || input.disabled) return;
        input.focus();
        try { input.select(); } catch (_) { /* number: selection unsupported */ }
    });
    return item;
}

function setThresholdInputsEditable(editable) {
    if (!els.thresholdsBody) return;
    els.thresholdsBody.querySelectorAll('input.thresholds-input').forEach(input => {
        input.disabled = !editable || input.dataset.readonly === 'true';
    });
}

function renderThresholdsBody() {
    const body = els.thresholdsBody;
    if (!body) return;
    body.innerHTML = '';
    const rules = (thresholdsData && thresholdsData.rules) || [];
    if (!rules.length) {
        const empty = document.createElement('div');
        empty.className = 'thresholds-empty';
        empty.textContent = 'Пороги для выбранной камеры не найдены';
        body.appendChild(empty);
        return;
    }
    thresholdsCardIndex = 0;
    const scroll = document.createElement('div');
    scroll.className = 'thresholds-scroll';
    const tabs = document.createElement('div');
    tabs.className = 'thresholds-tabs';
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'Правила камеры');
    rules.forEach((group, index) => {
        const tab = document.createElement('button');
        tab.type = 'button';
        tab.className = 'thresholds-tab';
        tab.dataset.rule = group.rule || '';
        tab.setAttribute('role', 'tab');
        tab.setAttribute('aria-selected', 'false');
        tab.setAttribute('aria-label', group.label || group.rule);
        const tabLabel = document.createElement('span');
        tabLabel.className = 'thresholds-tab-label';
        tabLabel.textContent = group.label || group.rule;
        tab.appendChild(tabLabel);
        tab.addEventListener('click', () => {
            if (thresholdsCardIndex === index) return;
            thresholdsCardIndex = index;
            updateCardVisibility();
        });
        tabs.appendChild(tab);
        // Ряды по три заголовка: после каждого третьего правила (кроме
        // последнего) вставляем невидимый перенос. Оставшиеся вкладки
        // ложатся на следующий ряд и делят его ширину так же поровну,
        // как первая строка — стили и поведение у всех вкладок общие.
        if ((index + 1) % 3 === 0 && index !== rules.length - 1) {
            const rowBreak = document.createElement('div');
            rowBreak.className = 'thresholds-tab-break';
            tabs.appendChild(rowBreak);
        }
    });
    const THRESHOLDS_TAB_PAD = 20;
    const hoverCapable = !window.matchMedia || window.matchMedia('(hover: hover)').matches;
    tabs.addEventListener('pointerover', event => {
        if (!hoverCapable) return;
        const tab = event.target.closest('.thresholds-tab');
        if (!tab) return;
        const label = tab.querySelector('.thresholds-tab-label');
        const textWidth = label ? label.scrollWidth : 0;
        const targetBasis = (textWidth + THRESHOLDS_TAB_PAD) + 'px';
        // Событие всплывает от потомков: не перезаписываем ту же цель,
        // иначе переход постоянно перезапускается и выглядит дёрганым.
        if (tab.style.flexBasis === targetBasis) return;
        tab.classList.add('is-title-expanded');
        tab.style.flexBasis = targetBasis;
    });
    tabs.addEventListener('pointerout', event => {
        if (!hoverCapable) return;
        const tab = event.target.closest('.thresholds-tab');
        if (!tab) return;
        const next = event.relatedTarget;
        if (next && tab.contains(next)) return;
        // Активная вкладка остаётся раскрытой после ухода курсора.
        if (tab.classList.contains('is-active')) return;
        tab.classList.remove('is-title-expanded');
        tab.style.flexBasis = '';
    });
    // Курсор может покинуть ленту рывком и не дать pointerout на вкладке —
    // тогда заголовок остался бы раскрытым. Закрываем их одним проходом.
    tabs.addEventListener('pointerleave', () => {
        tabs.querySelectorAll('.thresholds-tab.is-title-expanded').forEach(tab => {
            if (tab.classList.contains('is-active')) return;
            tab.classList.remove('is-title-expanded');
            tab.style.flexBasis = '';
        });
    });
    scroll.appendChild(tabs);

    const cards = document.createElement('div');
    cards.className = 'thresholds-cards';
    rules.forEach((group, index) => {
        const card = document.createElement('section');
        card.className = 'thresholds-card';
        card.dataset.rule = group.rule || '';
        card.dataset.index = String(index);
        const cardBody = document.createElement('div');
        cardBody.className = 'thresholds-card-body';
        const rows = document.createElement('div');
        rows.className = 'thresholds-rows';
        for (const param of group.params || []) rows.appendChild(buildThresholdItem(param));
        cardBody.appendChild(rows);
        card.appendChild(cardBody);
        cards.appendChild(card);
    });
    scroll.append(cards);
    body.appendChild(scroll);

    const updateCardVisibility = () => {
        const total = rules.length;
        thresholdsCardIndex = Math.max(0, Math.min(total - 1, thresholdsCardIndex));
        [...cards.querySelectorAll('.thresholds-card')].forEach((card, index) => {
            const isActive = index === thresholdsCardIndex;
            card.classList.toggle('is-expanded', isActive);
            card.classList.toggle('is-active', isActive);
        });
        [...tabs.querySelectorAll('.thresholds-tab')].forEach((tab, index) => {
            const isActive = index === thresholdsCardIndex;
            tab.classList.toggle('is-active', isActive);
            tab.setAttribute('aria-selected', isActive ? 'true' : 'false');
            // Активная вкладка раскрывается до полного названия: открытое
            // правило читается сразу, а не только при наведении.
            if (isActive) {
                const label = tab.querySelector('.thresholds-tab-label');
                tab.classList.add('is-title-expanded');
                tab.style.flexBasis = ((label ? label.scrollWidth : 0) + THRESHOLDS_TAB_PAD) + 'px';
            } else {
                tab.classList.remove('is-title-expanded');
                tab.style.flexBasis = '';
            }
        });
        thresholdsScrollActiveTabIntoView();
        requestAnimationFrame(() => thresholdsScrollActiveTabIntoView());
    };

    cards.querySelectorAll('.thresholds-card').forEach(card => {
        const rows = card.querySelector('.thresholds-rows');
        if (!rows) return;
        // Колёсико мыши: один щелчок — ровно одна строка порогов.
        // Ползунка прокрутки в карточке больше нет, нативный скроллбар
        // скрыт стилями; список двигается шагом «высота строки + зазор»
        // с выравниванием по строкам и упором в границы списка.
        let wheelAccumulator = 0;
        rows.addEventListener('wheel', (event) => {
            const maxScroll = rows.scrollHeight - rows.clientHeight;
            if (maxScroll <= 0) return; // все строки видны: не перехватываем
            event.preventDefault();
            const unit = event.deltaMode === 1
                ? 40 // deltaMode «строки»
                : (event.deltaMode === 2 ? rows.clientHeight : 1);
            wheelAccumulator += event.deltaY * unit;
            if (Math.abs(wheelAccumulator) < THRESHOLDS_WHEEL_TICK) return;
            const direction = Math.sign(wheelAccumulator);
            wheelAccumulator = 0;
            const item = rows.querySelector('.thresholds-item');
            const gap = parseFloat(getComputedStyle(rows).rowGap) || 0;
            const step = item ? item.offsetHeight + gap : rows.clientHeight;
            const target = Math.round((rows.scrollTop + direction * step) / step) * step;
            rows.scrollTop = Math.max(0, Math.min(maxScroll, target));
        }, {passive: false});
    });

    updateCardVisibility();
}

function thresholdsScrollActiveTabIntoView() {
    const body = els.thresholdsBody;
    if (!body) return;
    const tabs = body.querySelector('.thresholds-tabs');
    const activeTab = tabs && tabs.querySelector('.thresholds-tab.is-active');
    if (!tabs || !activeTab) return;
    const left = activeTab.offsetLeft;
    const right = left + activeTab.offsetWidth;
    if (left < tabs.scrollLeft) tabs.scrollLeft = left;
    else if (right > tabs.scrollLeft + tabs.clientWidth) tabs.scrollLeft = right - tabs.clientWidth;
}

function restoreThresholdInput(input, message) {
    const previous = thresholdsData && thresholdsData.values
        ? thresholdsData.values[input.dataset.key]
        : undefined;
    if (previous !== undefined) input.value = String(previous);
    thresholdsDirty = false;
    setThresholdsStatus(message || '', message ? 'error' : '');
}

async function autoSaveThreshold(input) {
    if (!thresholdsData || !input || thresholdsAutoSaveBusy) return;
    if (!thresholdsEditableNow()) {
        restoreThresholdInput(input, '');
        return;
    }

    const key = input.dataset.key;
    const raw = String(input.value).trim();
    const previous = Number(thresholdsData.values[key]);
    const value = raw === '' ? NaN : Number(raw);
    if (
        raw === ''
        || !Number.isFinite(value)
        || !input.checkValidity()
    ) {
        restoreThresholdInput(input, 'Некорректное значение — восстановлено прежнее');
        return;
    }
    if (value === previous) {
        input.value = String(previous);
        thresholdsDirty = false;
        setThresholdsStatus('', '');
        return;
    }

    thresholdsAutoSaveBusy = true;
    setThresholdInputsEditable(false);
    setThresholdsStatus('Сохранение...', '');
    try {
        const result = await apiPostJson(
            '/api/thresholds',
            {role: state.currentCamera, values: {[key]: value}},
            true,
        );
        if (!result || !result.thresholds) {
            restoreThresholdInput(
                input, 'Не сохранено — восстановлено прежнее значение',
            );
            return;
        }

        thresholdsData = result.thresholds;
        thresholdsBodyKey = `${thresholdsData.role}|${thresholdsData.revision}`;
        const savedValue = thresholdsData.values[key];
        if (savedValue !== undefined) input.value = String(savedValue);
        thresholdsDirty = false;
        if (typeof thresholdsData.revision === 'number') {
            state.thresholdsRevision = thresholdsData.revision;
        }
        setThresholdsStatus('Сохранено', '');
    } finally {
        thresholdsAutoSaveBusy = false;
        renderThresholdsPanel();
    }
}

function setupThresholdsControls() {
    if (els.thresholdsBody) {
        els.thresholdsBody.addEventListener('input', event => {
            if (!event.target.matches('input.thresholds-input')) return;
            thresholdsDirty = true;
            setThresholdsStatus('', '');
        });
        els.thresholdsBody.addEventListener('change', event => {
            if (!event.target.matches('input.thresholds-input')) return;
            autoSaveThreshold(event.target);
        });
    }
    window.addEventListener('resize', () => {
        thresholdsScrollActiveTabIntoView();
    });
    updateThresholdsPanel();
}

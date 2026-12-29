(() => {
    const container = document.getElementById('dashboard-sections');
    if (!container) return;

    const ORDER_KEY = 'ai_sw_studio_dashboard_order_v1';
    const COLLAPSED_KEY = 'ai_sw_studio_dashboard_collapsed_v1';

    function safeRead(key, fallback) {
        try {
            const raw = window.localStorage.getItem(key);
            return raw ? JSON.parse(raw) : fallback;
        } catch {
            return fallback;
        }
    }

    function safeWrite(key, value) {
        try {
            window.localStorage.setItem(key, JSON.stringify(value));
        } catch {
            // Ignore storage quota or privacy-mode errors.
        }
    }

    function getSections() {
        return Array.from(container.querySelectorAll(':scope > section[data-section-id]'));
    }

    const defaultOrder = getSections().map((section) => section.dataset.sectionId);

    function applyOrder(order) {
        const byId = new Map(getSections().map((section) => [section.dataset.sectionId, section]));
        const seen = new Set();
        order.forEach((id) => {
            const el = byId.get(id);
            if (el) {
                container.appendChild(el);
                seen.add(id);
            }
        });
        defaultOrder.forEach((id) => {
            if (!seen.has(id) && byId.has(id)) {
                container.appendChild(byId.get(id));
            }
        });
        updateMoveButtons();
    }

    function applyCollapsed(collapsedList) {
        const collapsedSet = new Set(collapsedList);
        getSections().forEach((section) => {
            const id = section.dataset.sectionId;
            const isCollapsed = collapsedSet.has(id);
            section.classList.toggle('is-collapsed', isCollapsed);
            const btn = section.querySelector('[data-action="toggle-collapse"]');
            if (btn) {
                btn.setAttribute('aria-expanded', String(!isCollapsed));
                btn.textContent = isCollapsed ? 'Expand' : 'Collapse';
            }
        });
    }

    function updateMoveButtons() {
        const sections = getSections();
        sections.forEach((section, index) => {
            const up = section.querySelector('[data-action="move-up"]');
            const down = section.querySelector('[data-action="move-down"]');
            if (up) up.disabled = index === 0;
            if (down) down.disabled = index === sections.length - 1;
        });
    }

    function persistOrder() {
        const current = getSections().map((section) => section.dataset.sectionId);
        safeWrite(ORDER_KEY, current);
    }

    function persistCollapsed() {
        const collapsed = getSections()
            .filter((section) => section.classList.contains('is-collapsed'))
            .map((section) => section.dataset.sectionId);
        safeWrite(COLLAPSED_KEY, collapsed);
    }

    container.addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-action]');
        if (!btn) return;
        const section = btn.closest('section[data-section-id]');
        if (!section) return;

        const action = btn.dataset.action;
        if (action === 'toggle-collapse') {
            const willCollapse = !section.classList.contains('is-collapsed');
            section.classList.toggle('is-collapsed', willCollapse);
            btn.setAttribute('aria-expanded', String(!willCollapse));
            btn.textContent = willCollapse ? 'Expand' : 'Collapse';
            persistCollapsed();
        } else if (action === 'move-up' && section.previousElementSibling) {
            container.insertBefore(section, section.previousElementSibling);
            persistOrder();
            updateMoveButtons();
            btn.focus();
        } else if (action === 'move-down' && section.nextElementSibling) {
            container.insertBefore(section.nextElementSibling, section);
            persistOrder();
            updateMoveButtons();
            btn.focus();
        }
    });

    const resetBtn = document.getElementById('reset-dashboard-layout');
    if (resetBtn) {
        resetBtn.addEventListener('click', () => {
            try {
                window.localStorage.removeItem(ORDER_KEY);
                window.localStorage.removeItem(COLLAPSED_KEY);
            } catch {
                // Ignore storage errors.
            }
            applyOrder(defaultOrder);
            applyCollapsed([]);
        });
    }

    const savedOrder = safeRead(ORDER_KEY, null);
    if (Array.isArray(savedOrder) && savedOrder.length > 0) {
        applyOrder(savedOrder);
    } else {
        updateMoveButtons();
    }

    const savedCollapsed = safeRead(COLLAPSED_KEY, []);
    if (Array.isArray(savedCollapsed)) {
        applyCollapsed(savedCollapsed);
    }
})();

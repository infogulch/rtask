(() => {
  // --- Toast auto-dismiss ---
  function wireToasts(root = document) {
    root.querySelectorAll('.toast[data-auto-dismiss]').forEach((el) => {
      if (el.dataset.dismissWired) return;
      el.dataset.dismissWired = '1';
      const ms = parseInt(el.dataset.autoDismiss, 10) || 4000;
      setTimeout(() => el.remove(), ms);
    });
  }

  const toastObserver = new MutationObserver(() => wireToasts());
  const toastRoot = document.getElementById('toasts');
  if (toastRoot) toastObserver.observe(toastRoot, { childList: true });
  wireToasts();

  // --- Drag and drop (between columns & within-column reordering) ---
  let dragState = null;

  function isTransitionAllowed(boardEl, fromCol, toCol) {
    if (!boardEl || String(fromCol) === String(toCol)) return true;
    if (boardEl.dataset.strict !== '1') return true;
    try {
      const list = JSON.parse(boardEl.dataset.transitions || '[]');
      return list.some(
        (t) => String(t.from_column_id) === String(fromCol) && String(t.to_column_id) === String(toCol)
      );
    } catch {
      return true;
    }
  }

  function calcDropPosition(zone, clientY, draggedId) {
    const cards = [...zone.querySelectorAll('.kanban-card')].filter(
      (c) => c.dataset.itemId !== String(draggedId)
    );
    let pos = cards.length;
    for (let i = 0; i < cards.length; i++) {
      const rect = cards[i].getBoundingClientRect();
      if (clientY < rect.top + rect.height / 2) {
        pos = i;
        break;
      }
    }
    return pos;
  }

  document.addEventListener('dragstart', (e) => {
    const card = e.target.closest('.kanban-card[draggable="true"]');
    if (!card) return;
    dragState = {
      itemId: card.dataset.itemId,
      fromCol: card.dataset.columnId,
    };
    card.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', card.dataset.itemId);
  });

  document.addEventListener('dragend', () => {
    document.querySelectorAll('.kanban-card.dragging').forEach((c) => c.classList.remove('dragging'));
    document.querySelectorAll('.kanban-cards.drag-over, .kanban-cards.drag-disallowed').forEach((z) => {
      z.classList.remove('drag-over', 'drag-disallowed');
    });
    dragState = null;
  });

  document.addEventListener('dragover', (e) => {
    if (!dragState) return;
    const zone = e.target.closest('.kanban-cards[data-dropzone="true"]');
    if (!zone) return;
    e.preventDefault();
    const board = zone.closest('#board-area');
    const allowed = isTransitionAllowed(board, dragState.fromCol, zone.dataset.columnId);
    zone.classList.toggle('drag-over', allowed);
    zone.classList.toggle('drag-disallowed', !allowed);
    e.dataTransfer.dropEffect = allowed ? 'move' : 'none';
  });

  document.addEventListener('dragleave', (e) => {
    const zone = e.target.closest('.kanban-cards[data-dropzone="true"]');
    if (!zone) return;
    if (!zone.contains(e.relatedTarget)) {
      zone.classList.remove('drag-over', 'drag-disallowed');
    }
  });

  document.addEventListener('drop', (e) => {
    if (!dragState) return;
    const zone = e.target.closest('.kanban-cards[data-dropzone="true"]');
    if (!zone) return;
    e.preventDefault();
    zone.classList.remove('drag-over', 'drag-disallowed');

    const targetCol = zone.dataset.columnId;
    const position = calcDropPosition(zone, e.clientY, dragState.itemId);
    const board = zone.closest('#board-area');
    const qInput = board ? board.querySelector('input[name="q"]') : null;
    const colSelect = board ? board.querySelector('select[name="col"]') : null;
    const values = {
      column_id: targetCol,
      position: String(position),
      q: qInput ? qInput.value : '',
      col: colSelect ? colSelect.value : '',
    };

    if (window.htmx && typeof window.htmx.ajax === 'function') {
      window.htmx.ajax('POST', `/items/${dragState.itemId}/move`, {
        target: '#board-area',
        swap: 'outerMorph',
        values,
      });
    } else {
      const body = new URLSearchParams(values);
      fetch(`/items/${dragState.itemId}/move`, { method: 'POST', body }).then(() => location.reload());
    }
  });

  // --- SSE live sync ---
  const sseURL = document.body.dataset.sseUrl;
  const indicator = document.getElementById('sse-indicator');
  if (sseURL && typeof EventSource !== 'undefined') {
    const es = new EventSource(sseURL);
    es.addEventListener('connected', () => {
      if (indicator) indicator.className = 'sse-dot connected';
    });
    es.onopen = () => {
      if (indicator) indicator.className = 'sse-dot connected';
    };
    es.onerror = () => {
      if (indicator) indicator.className = 'sse-dot error';
    };

    let refreshTimer = null;
    es.addEventListener('update', (ev) => {
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => {
        if (!window.htmx || typeof window.htmx.ajax !== 'function') return;
        let kind = 'board';
        try {
          kind = JSON.parse(ev.data).kind || 'board';
        } catch {}

        // Avoid interrupting active typing in textareas/inputs
        const active = document.activeElement;
        const editingDesc = active && active.closest('#description-section');
        const editingComment = active && active.closest('#comments-section');

        if (kind === 'comments' && document.body.dataset.sseCommentsUrl && !editingComment) {
          window.htmx.ajax('GET', document.body.dataset.sseCommentsUrl, {
            target: '#comments-section',
            swap: 'outerMorph',
          });
          return;
        }
        if (kind === 'description' && document.body.dataset.sseDescUrl && !editingDesc) {
          window.htmx.ajax('GET', document.body.dataset.sseDescUrl, {
            target: '#description-section',
            swap: 'outerMorph',
          });
          return;
        }
        const board = document.getElementById('board-area');
        const refreshURL = document.body.dataset.sseRefreshUrl;
        if (board && refreshURL) {
          const q = board.querySelector('input[name="q"]')?.value || '';
          const col = board.querySelector('select[name="col"]')?.value || '';
          const params = new URLSearchParams();
          if (q) params.set('q', q);
          if (col) params.set('col', col);
          const url = params.toString() ? `${refreshURL}?${params}` : refreshURL;
          window.htmx.ajax('GET', url, { target: '#board-area', swap: 'outerMorph' });
        }
      }, 120);
    });
  }
})();

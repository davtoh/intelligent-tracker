/**
 * Shared glass-panel confirmation dialog for destructive dashboard actions (OBS-091).
 * Reuses `.modal-backdrop` and `.modal-card.glass-panel` styling with keyboard & backdrop cancel.
 */
(() => {
  let activeClose = null;

  function escapeText(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function close() {
    if (typeof activeClose === 'function') {
      const fn = activeClose;
      activeClose = null;
      fn(false);
    }
  }

  function buildDialogMarkup(opts) {
    const title = escapeText(opts.title || 'Confirm Action');
    const message = escapeText(opts.message || 'Are you sure you want to proceed?');
    const confirmLabel = escapeText(opts.confirmLabel || 'Confirm');
    const cancelLabel = escapeText(opts.cancelLabel || 'Cancel');
    const confirmCls = opts.danger ? 'btn btn-danger' : 'btn btn-primary';
    return `
      <div class="modal-card glass-panel" role="dialog" aria-modal="true" style="max-width: 440px; width: 92%; margin: auto; padding: 20px; border-radius: 10px;">
        <div class="modal-header" style="padding: 0 0 12px 0; margin-bottom: 12px; background: transparent;">
          <div style="min-width: 0; flex: 1;">
            <h3 style="margin: 0; font-size: 1.05rem;">${title}</h3>
          </div>
          <button type="button" class="modal-close-btn" data-confirm-action="cancel" aria-label="Close">✕</button>
        </div>
        <div style="font-size: 0.9rem; color: var(--text-main, #e5e7eb); line-height: 1.5; margin-bottom: 18px; overflow-wrap: anywhere; word-break: break-word;">
          ${message}
        </div>
        <div style="display: flex; justify-content: flex-end; gap: 10px;">
          <button type="button" class="btn btn-outline" data-confirm-action="cancel">${cancelLabel}</button>
          <button type="button" class="${confirmCls}" data-confirm-action="confirm">${confirmLabel}</button>
        </div>
      </div>`;
  }

  function confirm(options = {}) {
    close();
    if (typeof document === 'undefined' || !document.body || typeof document.createElement !== 'function') {
      return Promise.resolve(true);
    }
    const opts = options || {};
    const prevFocus = document.activeElement || null;
    return new Promise((resolve) => {
      const backdrop = document.createElement('div');
      backdrop.className = 'modal-backdrop active';
      backdrop.setAttribute('data-confirm-dialog', '1');
      Object.assign(backdrop.style, {
        position: 'fixed', inset: '0', zIndex: '10050',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
      });
      backdrop.innerHTML = buildDialogMarkup(opts);

      let settled = false;
      const onKeyDown = (e) => {
        if (e && e.key === 'Escape') {
          e.preventDefault?.();
          finish(false);
        }
      };
      const finish = (accepted) => {
        if (settled) return;
        settled = true;
        if (activeClose === finish) activeClose = null;
        document.removeEventListener?.('keydown', onKeyDown);
        if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
        prevFocus?.focus?.();
        resolve(Boolean(accepted));
      };
      activeClose = finish;

      backdrop.addEventListener?.('click', (e) => {
        if (e && e.target === backdrop) finish(false);
      });
      const cancelBtns = backdrop.querySelectorAll ? backdrop.querySelectorAll('[data-confirm-action="cancel"]') : [];
      Array.from(cancelBtns || []).forEach((btn) => btn.addEventListener?.('click', () => finish(false)));
      const confirmBtn = backdrop.querySelector ? backdrop.querySelector('[data-confirm-action="confirm"]') : null;
      confirmBtn?.addEventListener?.('click', () => finish(true));

      document.body.appendChild(backdrop);
      document.addEventListener?.('keydown', onKeyDown);
      const initialFocus = opts.danger ? (cancelBtns[cancelBtns.length - 1] || confirmBtn) : (confirmBtn || cancelBtns[0]);
      initialFocus?.focus?.();
    });
  }

  window.ConfirmDialog = { confirm, close };
})();

/**
 * Intelligent Tracker - Shared Unified Export Dialog.
 * Reusable glass-panel modal for exporting Alerts (CSV, JSON, SRT, VTT) and Journeys.
 */
(function () {
  'use strict';

  let modalEl = null;
  let activeOnSelect = null;

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function ensureModal() {
    if (modalEl) return modalEl;
    const modal = document.createElement('div');
    modal.id = ['modal', 'export', 'dialog'].join('-');
    modal.className = 'modal-backdrop';
    modal.style.display = 'none';
    modal.innerHTML = `
      <div class="modal-card glass-panel" role="dialog" aria-modal="true" style="max-width:480px;width:min(92vw,480px);padding:20px;">
        <div class="card-header" style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px;">
          <h3 id="export-dialog-title" style="margin:0;">Export</h3>
          <button type="button" class="btn btn-xs btn-outline" id="btn-export-dialog-close" aria-label="Close export dialog">✕</button>
        </div>
        <p id="export-dialog-subtitle" class="text-subtle" style="margin:0 0 14px 0;font-size:13px;"></p>
        <div id="export-dialog-options" style="display:grid;gap:8px;"></div>
      </div>`;
    document.body?.appendChild?.(modal);
    modal.addEventListener?.('click', (e) => {
      if (e.target === modal) close();
    });
    const closeBtn = modal.querySelector?.('#btn-export-dialog-close');
    closeBtn?.addEventListener?.('click', () => close());
    modalEl = modal;
    return modal;
  }

  function close() {
    if (modalEl) modalEl.style.display = 'none';
    activeOnSelect = null;
  }

  function selectFormat(formatId) {
    const handler = activeOnSelect;
    close();
    if (typeof handler === 'function') {
      return handler(formatId);
    }
    return null;
  }

  function open(opts = {}) {
    const modal = ensureModal();
    const titleEl = modal.querySelector?.('#export-dialog-title') || document.getElementById('export-dialog-title');
    const subEl = modal.querySelector?.('#export-dialog-subtitle') || document.getElementById('export-dialog-subtitle');
    const listEl = modal.querySelector?.('#export-dialog-options') || document.getElementById('export-dialog-options');
    const formats = Array.isArray(opts.formats) ? opts.formats : [];
    activeOnSelect = typeof opts.onSelect === 'function' ? opts.onSelect : null;

    if (titleEl) titleEl.textContent = opts.title || 'Export Data';
    if (subEl) subEl.textContent = opts.subtitle || 'Choose an export format:';
    if (listEl) {
      listEl.innerHTML = formats.map((f) => {
        const fid = escapeHtml(f.id || '');
        const label = escapeHtml(f.label || f.id || 'Export');
        const desc = escapeHtml(f.desc || '');
        const icon = escapeHtml(f.icon || '⬇');
        return `<button type="button" class="btn btn-outline export-format-option" data-export-format="${fid}"
          onclick="window.ExportDialog?.selectFormat?.('${fid}')"
          style="display:flex;align-items:center;justify-content:space-between;gap:12px;text-align:left;padding:10px 12px;width:100%;">
          <span style="min-width:0;"><strong>${icon} ${label}</strong>${desc ? `<div class="text-subtle" style="font-size:12px;margin-top:2px;">${desc}</div>` : ''}</span>
          <span class="panel-badge">${fid.toUpperCase()}</span>
        </button>`;
      }).join('');
    }
    modal.style.display = 'flex';
    return modal;
  }

  window.ExportDialog = {
    open,
    close,
    selectFormat,
  };
})();

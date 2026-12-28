/**
 * admin_wipe_ui.js
 * Selective Maintenance Wipe UI controller for #admin-pane-wipe (OBS-167).
 * Handles in-flight control locking, progress indicator, single-panel result
 * rendering (no duplicate #admin-modal-feedback banner), and per-scope rows.
 */
(function initAdminWipeUIModule(global) {
  'use strict';

  const SCOPE_LABELS = {
    dvr: 'DVR Ring Buffers',
    videos: 'Recorded Videos',
    crops: 'Sighting Crops',
    reports: 'Batch Reports',
    debug_session: 'Debug Captures',
    db: 'SQLite Database',
  };

  let inFlight = false;

  function el(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function clearTopFeedback(opts) {
    if (typeof opts?.clearFeedback === 'function') {
      opts.clearFeedback();
      return;
    }
    const box = el('admin-modal-feedback');
    if (box) {
      box.hidden = true;
      box.textContent = '';
    }
  }

  function getScopeCheckboxes() {
    const box = el('admin-wipe-scopes');
    if (!box || typeof box.querySelectorAll !== 'function') return [];
    return Array.from(box.querySelectorAll('input[type="checkbox"]'));
  }

  function getSelectedWipeScopes() {
    const scopes = [];
    getScopeCheckboxes().forEach((cb) => {
      if (cb.checked && cb.value) scopes.push(cb.value);
    });
    return scopes;
  }

  function isLockedByRbac(btn) {
    return global.AuthSession?.isAdmin?.() === false || btn?.dataset?.rbacViewLocked === '1';
  }

  function updateWipeButtonState() {
    const btn = el('btn-admin-execute-wipe');
    if (!btn) return;
    if (inFlight || isLockedByRbac(btn)) {
      btn.disabled = true;
      return;
    }
    const token = String(el('admin-wipe-confirm-token')?.value || '').trim();
    btn.disabled = !(token === 'WIPE' && getSelectedWipeScopes().length > 0);
  }

  function setControlsLocked(locked, scopes) {
    const btn = el('btn-admin-execute-wipe');
    const tokenEl = el('admin-wipe-confirm-token');
    const checkboxes = getScopeCheckboxes();

    if (tokenEl) tokenEl.disabled = locked;
    checkboxes.forEach((cb) => { cb.disabled = locked; });

    if (!btn) return;
    if (locked) {
      if (btn.dataset && btn.dataset.origLabel === undefined) {
        btn.dataset.origLabel = btn.textContent || '🗑️ Execute Scoped Wipe';
      }
      btn.disabled = true;
      btn.setAttribute?.('aria-busy', 'true');
      btn.textContent = `⏳ Wiping ${(scopes || []).length || ''} scope(s)...`;
      return;
    }
    btn.removeAttribute?.('aria-busy');
    if (btn.dataset && btn.dataset.origLabel !== undefined) {
      btn.textContent = btn.dataset.origLabel;
      delete btn.dataset.origLabel;
    }
    updateWipeButtonState();
  }

  function normalizeStatus(raw) {
    const s = String(raw || 'ok').toLowerCase();
    if (s === 'partial' || s === 'error' || s === 'skipped' || s === 'running') return s;
    return 'ok';
  }

  function makeNode(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearBox(box) {
    if (typeof box.replaceChildren === 'function') {
      box.replaceChildren();
    } else {
      box.innerHTML = '';
      if (Array.isArray(box.children)) box.children.length = 0;
    }
  }

  function renderProgress(scopes) {
    const box = el('admin-wipe-result');
    if (!box) return;
    const count = Array.isArray(scopes) ? scopes.length : 0;
    const msg = `Wiping ${count} selected scope(s)... Please wait.`;
    box.hidden = false;
    box.className = 'admin-wipe-result is-running';
    if (typeof document === 'undefined' || typeof document.createElement !== 'function' || typeof box.appendChild !== 'function') {
      box.textContent = msg;
      return;
    }
    clearBox(box);
    const header = makeNode('div', 'admin-wipe-summary');
    header.appendChild(makeNode('span', 'admin-wipe-badge is-running', 'RUNNING'));
    header.appendChild(makeNode('span', 'admin-wipe-summary-text', msg));
    box.appendChild(header);
  }

  function normalizeResults(data, requestedScopes) {
    if (Array.isArray(data?.results) && data.results.length > 0) {
      return data.results;
    }
    const removedSet = new Set(Array.isArray(data?.removed) ? data.removed : []);
    const allErrors = Array.isArray(data?.errors) ? data.errors : [];
    const scopes = Array.isArray(data?.scopes) && data.scopes.length > 0
      ? data.scopes
      : (requestedScopes || []);
    return scopes.map((scope) => {
      const removed = removedSet.has(scope);
      const status = allErrors.length > 0 ? (removed ? 'partial' : 'error') : (removed ? 'ok' : 'skipped');
      return { scope, status, removed_count: removed ? 1 : 0, errors: [] };
    });
  }

  function buildScopeRow(entry) {
    const scope = String(entry?.scope || 'unknown');
    const st = normalizeStatus(entry?.status);
    const count = Number.isFinite(Number(entry?.removed_count)) ? Number(entry.removed_count) : 0;
    const rowErrors = Array.isArray(entry?.errors) ? entry.errors : [];

    const row = makeNode('div', `admin-wipe-scope-row is-${st}`);
    const main = makeNode('div', 'admin-wipe-scope-main');
    main.appendChild(makeNode('span', 'admin-wipe-scope-name', SCOPE_LABELS[scope] || scope));
    main.appendChild(makeNode('span', `admin-wipe-badge is-${st}`, st.toUpperCase()));
    main.appendChild(makeNode('span', 'admin-wipe-scope-count', `${count} removed`));
    row.appendChild(main);

    if (rowErrors.length > 0) {
      const errList = makeNode('div', 'admin-wipe-scope-errors');
      rowErrors.forEach((msg) => {
        errList.appendChild(makeNode('div', 'admin-wipe-scope-error-item', String(msg)));
      });
      row.appendChild(errList);
    }
    return row;
  }

  function renderSummaryBox(box, status, summaryText, rows) {
    const st = normalizeStatus(status);
    box.hidden = false;
    box.className = `admin-wipe-result is-${st}`;
    if (typeof document === 'undefined' || typeof document.createElement !== 'function' || typeof box.appendChild !== 'function') {
      box.textContent = summaryText;
      return;
    }
    clearBox(box);
    const header = makeNode('div', 'admin-wipe-summary');
    header.appendChild(makeNode('span', `admin-wipe-badge is-${st}`, st.toUpperCase()));
    header.appendChild(makeNode('span', 'admin-wipe-summary-text', summaryText));
    box.appendChild(header);
    if (rows.length > 0) {
      const list = makeNode('div', 'admin-wipe-scope-list');
      rows.forEach((entry) => list.appendChild(buildScopeRow(entry)));
      box.appendChild(list);
    }
  }

  function clearResult() {
    if (inFlight) return;
    const box = el('admin-wipe-result');
    if (!box) return;
    clearBox(box);
    box.hidden = true;
    box.className = 'admin-wipe-result';
    box.textContent = '';
  }

  function renderError(message) {
    const box = el('admin-wipe-result');
    if (!box) return;
    renderSummaryBox(box, 'error', String(message || 'Maintenance wipe failed.'), []);
  }

  function renderResult(data, requestedScopes) {
    const box = el('admin-wipe-result');
    if (!box) return;
    const status = normalizeStatus(data?.status);
    const removedLen = Array.isArray(data?.removed) ? data.removed.length : 0;
    const errorLen = Array.isArray(data?.errors) ? data.errors.length : 0;
    const suffix = errorLen > 0 ? ` (${errorLen} error(s))` : '';
    const summaryText = `Wipe ${status}: removed ${removedLen} target(s)${suffix}.`;
    renderSummaryBox(box, status, summaryText, normalizeResults(data, requestedScopes));
  }

  async function executeWipe(opts) {
    if (inFlight) return null;
    const scopes = getSelectedWipeScopes();
    const tokenEl = el('admin-wipe-confirm-token');
    const confirmToken = String(tokenEl?.value || '').trim();
    clearTopFeedback(opts);
    if (scopes.length === 0) {
      renderError('Select at least one wipe scope before executing.');
      return null;
    }
    if (confirmToken !== 'WIPE') {
      renderError("Type exact confirmation token 'WIPE' before executing.");
      return null;
    }
    inFlight = true;
    setControlsLocked(true, scopes);
    renderProgress(scopes);
    try {
      const resp = await global.fetch('/api/admin/wipe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scopes, confirm_token: confirmToken }),
      });
      const data = resp ? await resp.json().catch(() => ({})) : {};
      if (!resp || !resp.ok) {
        const statusCode = resp ? resp.status : 'network';
        renderError(data.detail || `Maintenance wipe failed (${statusCode}).`);
        return null;
      }
      if (tokenEl) tokenEl.value = '';
      renderResult(data, scopes);
      return data;
    } catch (err) {
      renderError(err?.message || 'Maintenance wipe failed (network error).');
      return null;
    } finally {
      inFlight = false;
      setControlsLocked(false, scopes);
    }
  }

  const api = {
    SCOPE_LABELS,
    getSelectedWipeScopes,
    updateWipeButtonState,
    executeWipe,
    clearResult,
    renderProgress,
    renderResult,
    renderError,
    isInFlight: () => inFlight,
  };
  if (typeof window !== 'undefined') window.AdminWipeUI = api;
  global.AdminWipeUI = api;
})(typeof window !== 'undefined' ? window : globalThis);

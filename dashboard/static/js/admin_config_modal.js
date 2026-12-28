/**
 * admin_config_modal.js
 * Controller for #modal-admin-config: Account/RBAC login, centralized YAML
 * config & profile switcher, rolling DVR storage cap management, and guarded
 * maintenance wipe.
 */
(function initAdminConfigModalModule(global) {
  'use strict';

  let initialized = false;
  let activePane = 'admin-pane-auth';

  function el(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function showFeedback(msg, isError = false) {
    const box = el('admin-modal-feedback');
    if (!box) return;
    if (!msg) {
      box.hidden = true;
      box.textContent = '';
      return;
    }
    box.hidden = false;
    box.textContent = msg;
    box.className = isError ? 'admin-notice is-error' : 'admin-notice';
  }

  function switchPane(paneId) {
    activePane = paneId;
    if (typeof document === 'undefined') return;
    document.querySelectorAll('#modal-admin-config .admin-pane').forEach((p) => {
      p.classList.toggle('active', p.id === paneId);
    });
    document.querySelectorAll('#modal-admin-config .admin-pane-tab').forEach((btn) => {
      const match = btn.getAttribute('data-admin-pane') === paneId;
      btn.classList.toggle('active', match);
      btn.setAttribute('aria-selected', match ? 'true' : 'false');
    });
  }

  function renderAuthStatus(status) {
    const s = status || (global.AuthSession ? global.AuthSession.getStatus() : {});
    const set = (id, val) => { const n = el(id); if (n) n.textContent = String(val ?? '--'); };
    set('admin-stat-role', s.role_label || s.role || 'VIEW');
    set('admin-stat-subject', s.subject || 'anonymous');
    set('admin-stat-mode', s.auth_mode || 'enforce');
    set('admin-stat-method', s.auth_method || 'anonymous');
    const resumeBtn = el('btn-admin-resume-superuser');
    if (resumeBtn) {
      const canResume = String(s.auth_mode || '').toLowerCase() === 'superuser'
        && String(s.auth_method || '').toLowerCase() === 'view_stepdown';
      resumeBtn.hidden = !canResume;
    }
  }

  function populateConfigForm(cfg) {
    if (!cfg || typeof cfg !== 'object') return;
    const setVal = (id, v) => { const n = el(id); if (n && v !== undefined && v !== null) n.value = String(v); };
    const setChk = (id, v) => { const n = el(id); if (n) n.checked = Boolean(v); };

    setVal('admin-profile-select', cfg.active_profile || 'default');
    if (cfg.auth) {
      setChk('admin-require-login-view', cfg.auth.require_login_for_view);
      setVal('admin-session-ttl', cfg.auth.session_ttl_hours ?? 12);
      setChk('admin-hub-delegation', cfg.auth.hub_delegation_enabled);
    }
    if (cfg.enterprise_hub) {
      setChk('admin-hub-enabled', cfg.enterprise_hub.enabled);
      setVal('admin-hub-url', cfg.enterprise_hub.base_url || '');
      setVal('admin-hub-device-id', cfg.enterprise_hub.device_id || '');
      setVal('admin-hub-sync-interval', cfg.enterprise_hub.sync_interval_s ?? 30);
    }
    if (cfg.dvr) {
      setChk('admin-dvr-enabled', cfg.dvr.enabled);
      setVal('admin-dvr-max-mb', cfg.dvr.max_storage_mb ?? 512);
      setVal('admin-dvr-segment-sec', cfg.dvr.segment_seconds ?? 2);
      setVal('admin-dvr-cleanup-days', cfg.dvr.auto_cleanup_days ?? 7);
    }
  }

  async function loadDvrSessions() {
    const list = el('admin-dvr-sessions-list');
    if (!list) return;
    try {
      const resp = await global.fetch('/api/dvr/sessions?active_only=true', { cache: 'no-store' });
      if (!resp || !resp.ok) return;
      const data = await resp.json();
      const sessions = Array.isArray(data.sessions) ? data.sessions : [];
      if (sessions.length === 0) {
        list.innerHTML = '<div class="empty-state">No active DVR sessions.</div>';
        return;
      }
      list.innerHTML = '';
      for (const s of sessions) {
        const row = document.createElement('div');
        row.className = 'admin-dvr-row';
        const mb = ((Number(s.ring_bytes) || 0) / (1024 * 1024)).toFixed(1);
        const cap = Number(s.max_storage_mb) || 0;
        const left = document.createElement('span');
        left.textContent = `${s.camera_id || s.dvr_id} • ${s.segment_count || 0} segs`;
        const right = document.createElement('span');
        right.textContent = `${mb} / ${cap} MB`;
        row.appendChild(left);
        row.appendChild(right);
        list.appendChild(row);
      }
    } catch (_e) { /* non-fatal */ }
  }

  async function loadConfig() {
    const status = global.AuthSession ? await global.AuthSession.refresh() : null;
    renderAuthStatus(status);
    await loadDvrSessions();
    if (status && !status.is_admin) {
      showFeedback('Signed in as VIEW. Sign in as ADMIN to edit YAML config, DVR limits, or run maintenance wipes.');
      return null;
    }
    try {
      const resp = await global.fetch('/api/admin/config', { cache: 'no-store' });
      if (!resp || !resp.ok) {
        showFeedback(`Unable to load admin config (${resp ? resp.status : 'network'})`, true);
        return null;
      }
      const cfg = await resp.json();
      populateConfigForm(cfg);
      showFeedback('');
      return cfg;
    } catch (err) {
      showFeedback(err.message || 'Failed to load admin config', true);
      return null;
    }
  }

  function collectConfigPayload() {
    const num = (id, fallback) => {
      const n = el(id);
      const v = n ? Number(n.value) : NaN;
      return Number.isFinite(v) ? v : fallback;
    };
    const chk = (id) => Boolean(el(id) && el(id).checked);
    const str = (id) => (el(id) ? String(el(id).value || '').trim() : '');
    return {
      active_profile: str('admin-profile-select') || 'default',
      auth: {
        require_login_for_view: chk('admin-require-login-view'),
        session_ttl_hours: num('admin-session-ttl', 12),
        hub_delegation_enabled: chk('admin-hub-delegation'),
      },
      enterprise_hub: {
        enabled: chk('admin-hub-enabled'),
        base_url: str('admin-hub-url'),
        device_id: str('admin-hub-device-id'),
        sync_interval_s: num('admin-hub-sync-interval', 30),
      },
      dvr: {
        enabled: chk('admin-dvr-enabled'),
        max_storage_mb: num('admin-dvr-max-mb', 512),
        segment_seconds: num('admin-dvr-segment-sec', 2),
        auto_cleanup_days: num('admin-dvr-cleanup-days', 7),
      },
    };
  }

  async function saveConfig() {
    const payload = collectConfigPayload();
    const resp = await global.fetch('/api/admin/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = resp ? await resp.json().catch(() => ({})) : {};
    if (!resp || !resp.ok) {
      showFeedback(data.detail || `Config save failed (${resp ? resp.status : 'network'})`, true);
      return null;
    }
    populateConfigForm(data);
    showFeedback(`Saved YAML config (propagated to ${data.propagated_dvr_sessions ?? 0} DVR sessions).`);
    return data;
  }

  async function applyProfile() {
    const sel = el('admin-profile-select');
    const profile = sel ? sel.value : 'default';
    const resp = await global.fetch('/api/admin/profile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile }),
    });
    const data = resp ? await resp.json().catch(() => ({})) : {};
    if (!resp || !resp.ok) {
      showFeedback(data.detail || 'Profile switch failed', true);
      return null;
    }
    populateConfigForm(data);
    showFeedback(`Active profile switched to "${profile}".`);
    return data;
  }

  function getSelectedWipeScopes() {
    if (global.AdminWipeUI?.getSelectedWipeScopes) return global.AdminWipeUI.getSelectedWipeScopes();
    const box = el('admin-wipe-scopes');
    if (!box) return [];
    const scopes = [];
    box.querySelectorAll('input[type="checkbox"]').forEach((cb) => { if (cb.checked && cb.value) scopes.push(cb.value); });
    return scopes;
  }

  function updateWipeButtonState() {
    if (global.AdminWipeUI?.updateWipeButtonState) return global.AdminWipeUI.updateWipeButtonState();
    const btn = el('btn-admin-execute-wipe');
    if (!btn) return;
    if (global.AuthSession?.isAdmin?.() === false || btn.dataset?.rbacViewLocked === '1') {
      btn.disabled = true;
      return;
    }
    const token = String(el('admin-wipe-confirm-token')?.value || '').trim();
    btn.disabled = !(token === 'WIPE' && getSelectedWipeScopes().length > 0);
  }

  async function executeWipe() {
    if (global.AdminWipeUI?.executeWipe) return global.AdminWipeUI.executeWipe({ clearFeedback: () => showFeedback('') });
    const scopes = getSelectedWipeScopes();
    const tokenEl = el('admin-wipe-confirm-token');
    const confirmToken = String(tokenEl?.value || '').trim();
    const resp = await global.fetch('/api/admin/wipe', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scopes, confirm_token: confirmToken }),
    });
    const data = resp ? await resp.json().catch(() => ({})) : {};
    if (!resp || !resp.ok) { showFeedback(data.detail || 'Maintenance wipe failed', true); return null; }
    if (tokenEl) tokenEl.value = '';
    updateWipeButtonState();
    return data;
  }

  function clearWipeResult() {
    if (global.AdminWipeUI?.clearResult) {
      global.AdminWipeUI.clearResult();
      return;
    }
    const box = el('admin-wipe-result');
    if (box) { box.hidden = true; box.textContent = ''; }
  }

  function openModal() {
    const modal = el('modal-admin-config');
    if (!modal) return;
    clearWipeResult();
    modal.style.display = 'flex';
    loadConfig();
  }

  function closeModal() {
    const modal = el('modal-admin-config');
    if (modal) modal.style.display = 'none';
  }

  function bindAuthActions() {
    el('btn-admin-login')?.addEventListener('click', async () => {
      const u = el('admin-login-username')?.value || 'admin';
      const p = el('admin-login-password')?.value || '';
      try {
        await global.AuthSession.login(p, u);
        if (el('admin-login-password')) el('admin-login-password').value = '';
        await loadConfig();
        showFeedback('Signed in as ADMIN.');
      } catch (err) {
        showFeedback(err.message || 'Invalid credentials', true);
      }
    });
    el('btn-admin-logout')?.addEventListener('click', async () => {
      const ok = await global.AuthSession.logout();
      const status = global.AuthSession.getStatus();
      renderAuthStatus(status);
      if (status && !status.is_admin) clearWipeResult();
      if (status && status.is_admin) showFeedback('Session remains ADMIN (server auth status).', true);
      else if (ok === false) showFeedback('Sign out request failed.', true);
      else showFeedback('Signed out to VIEW role.');
    });
    el('btn-admin-resume-superuser')?.addEventListener('click', async () => {
      try {
        await global.AuthSession.resumeSuperuser();
        await loadConfig();
        showFeedback('Resumed Superuser (ADMIN) session.');
      } catch (err) {
        showFeedback(err.message || 'Unable to resume superuser session', true);
      }
    });
  }

  function bindEvents() {
    const modal = el('modal-admin-config');
    el('btn-admin-config')?.addEventListener('click', openModal);
    el('drawer-btn-admin')?.addEventListener('click', openModal);
    el('btn-close-admin-modal')?.addEventListener('click', closeModal);
    el('btn-admin-modal-done')?.addEventListener('click', closeModal);
    if (modal) {
      modal.addEventListener('click', (e) => { if (e.target === modal) closeModal(); });
      modal.querySelectorAll('.admin-pane-tab').forEach((btn) => {
        btn.addEventListener('click', () => switchPane(btn.getAttribute('data-admin-pane')));
      });
    }
    bindAuthActions();
    el('btn-admin-save-config')?.addEventListener('click', () => saveConfig());
    el('btn-admin-save-dvr')?.addEventListener('click', () => saveConfig());
    el('btn-admin-apply-profile')?.addEventListener('click', () => applyProfile());
    el('admin-wipe-confirm-token')?.addEventListener('input', updateWipeButtonState);
    el('admin-wipe-scopes')?.addEventListener('change', updateWipeButtonState);
    el('btn-admin-execute-wipe')?.addEventListener('click', () => executeWipe());
    global.addEventListener?.('auth-session-changed', (e) => {
      renderAuthStatus(e.detail);
      if (e.detail?.is_admin === false || global.AuthSession?.isAdmin?.() === false) clearWipeResult();
      updateWipeButtonState();
    });
  }

  function init() {
    if (initialized) return;
    initialized = true;
    bindEvents();
  }

  const api = {
    init,
    openModal,
    closeModal,
    switchPane,
    loadConfig,
    saveConfig,
    applyProfile,
    executeWipe,
    updateWipeButtonState,
    getActivePane: () => activePane,
  };
  if (typeof window !== 'undefined') window.AdminConfigModal = api;
  global.AdminConfigModal = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

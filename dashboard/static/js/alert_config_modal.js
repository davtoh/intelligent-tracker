/**
 * Intelligent Tracker - Alert Promotion Rules & Threshold Config Modal Controller.
 * Manages #modal-alert-config open/close, global alarm_min_severity policy, and entity list.
 */
(function () {
  'use strict';

  function syncPolicyInputs(policy = {}) {
    const threshEl = document.getElementById('alert-policy-alarm-threshold');
    const dwellEl = document.getElementById('alert-policy-dwell-override');
    const sensEl = document.getElementById('alert-policy-sensitivity');
    const thresh = String(policy.alarm_min_severity || policy.extra?.alarm_min_severity || 'warning').trim().toLowerCase();
    if (threshEl) threshEl.value = thresh || 'warning';
    if (dwellEl) {
      dwellEl.value = policy.dwell_override !== null && policy.dwell_override !== undefined ? String(policy.dwell_override) : '';
    }
    if (sensEl) {
      sensEl.value = policy.alert_sensitivity !== null && policy.alert_sensitivity !== undefined ? String(policy.alert_sensitivity) : '1.0';
    }
  }

  async function loadEntities() {
    const listEl = document.getElementById('alert-rule-entity-options');
    if (!listEl) return [];
    try {
      const res = await fetch('/entities');
      if (!res.ok) return [];
      const entities = await res.json();
      if (!Array.isArray(entities)) return [];
      const names = Array.from(new Set(entities.map((e) => String(e?.name || '').trim()).filter(Boolean))).sort();
      listEl.innerHTML = names
        .map((n) => `<option value="${n.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')}"></option>`)
        .join('');
      return names;
    } catch (err) {
      console.debug('[AlertConfigModal] Failed to load entities:', err);
      return [];
    }
  }

  async function open() {
    const modal = document.getElementById('modal-alert-config');
    if (!modal) return false;
    bindControls();
    modal.style.display = 'flex';
    await Promise.all([
      window.AlertRules?.loadRules?.(),
      window.AlertRules?.loadPolicy?.(false),
      loadEntities(),
    ]);
    syncPolicyInputs(window.AlertRules?.state?.policy || {});
    return true;
  }

  function close() {
    const modal = document.getElementById('modal-alert-config');
    if (modal) modal.style.display = 'none';
  }

  async function savePolicy() {
    const threshEl = document.getElementById('alert-policy-alarm-threshold');
    const dwellEl = document.getElementById('alert-policy-dwell-override');
    const sensEl = document.getElementById('alert-policy-sensitivity');
    const dwellRaw = String(dwellEl?.value || '').trim();
    const sensRaw = String(sensEl?.value || '').trim();
    const payload = {
      alarm_min_severity: String(threshEl?.value || 'warning').trim().toLowerCase() || 'warning',
      dwell_override: dwellRaw !== '' && Number.isFinite(Number(dwellRaw)) ? Number(dwellRaw) : null,
      alert_sensitivity: sensRaw !== '' && Number.isFinite(Number(sensRaw)) ? Number(sensRaw) : 1.0,
    };
    const res = await fetch('/api/alerts/policy', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const policy = data?.policy || payload;
    if (window.AlertRules?.state) {
      window.AlertRules.state.policy = policy;
    }
    syncPolicyInputs(policy);
    const statusEl = document.getElementById('alert-policy-status');
    if (statusEl) {
      statusEl.textContent = `Alarm: ${policy.alarm_min_severity || payload.alarm_min_severity}`;
    }
    window.showToast?.('Alert Policy Saved', `Security Alert threshold: ${policy.alarm_min_severity || payload.alarm_min_severity}`, 'success');
    return policy;
  }

  function bindControls() {
    const bindOnce = (id, ev, fn) => {
      const el = document.getElementById(id);
      if (el && !el.dataset?.bound) {
        if (el.dataset) el.dataset.bound = '1';
        el.addEventListener?.(ev, fn);
      }
    };
    bindOnce('btn-alerts-config', 'click', () => open());
    bindOnce('btn-alert-config-close', 'click', () => close());
    bindOnce('btn-alert-policy-save-all', 'click', () => savePolicy());
    const modal = document.getElementById('modal-alert-config');
    if (modal && !modal.dataset?.backdropBound) {
      if (modal.dataset) modal.dataset.backdropBound = '1';
      modal.addEventListener?.('click', (e) => {
        if (e.target === modal) close();
      });
    }
  }

  window.AlertConfigModal = {
    open,
    close,
    savePolicy,
    loadEntities,
    syncPolicyInputs,
    bindControls,
  };
})();

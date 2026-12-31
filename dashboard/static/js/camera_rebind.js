/**
 * Intelligent Tracker - Moved-IP Camera Rebind UI.
 * Renders Discovery rebind badges/buttons and the Diagnostics modal
 * "Find & Verify Moved IP" + 1-click "Rebind IP" panel without expanding
 * camera_modals.html (186L).
 */
(function () {
  'use strict';

  const SAFE_DETAIL_KEYS = ['mac', 'onvif_uuid', 'serial', 'model', 'vendor', 'preset', 'last_known_ip'];

  function escapeHtml(str) {
    if (window.CameraFormHelpers?.escapeHtml) return window.CameraFormHelpers.escapeHtml(str);
    return !str ? '' : String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function scrubCreds(text) {
    if (window.CameraFormHelpers?.scrubTextCredentials) return window.CameraFormHelpers.scrubTextCredentials(text);
    return text == null ? '' : String(text);
  }

  function showToast(message, type = 'info') {
    if (typeof window.showToast === 'function') window.showToast(message, type);
  }

  function isViewLocked() {
    return window.AuthSession?.isAdmin?.() === false;
  }

  function pickSafeDetails(details) {
    if (!details || typeof details !== 'object') return {};
    const out = {};
    SAFE_DETAIL_KEYS.forEach((k) => {
      const v = details[k];
      if (v !== null && v !== undefined && String(v).trim() !== '') out[k] = String(v).trim();
    });
    return out;
  }

  function renderRebindBadge(dev) {
    const rc = dev?.rebind_candidate;
    if (!rc || dev.already_added) return '';
    const name = escapeHtml(rc.camera_name || rc.camera_id || 'Camera');
    const title = `Possible IP move (${escapeHtml(rc.reason || 'match')}): ${escapeHtml(rc.old_ip)} -> ${escapeHtml(rc.new_ip)}`;
    return `<span class="badge badge-rebind-candidate" title="${title}">Moved IP? ${name}</span>`;
  }

  function renderRebindButton(dev) {
    const rc = dev?.rebind_candidate;
    if (!rc || dev.already_added) return '';
    const name = escapeHtml(rc.camera_name || rc.camera_id || 'Camera');
    const safeDet = escapeHtml(JSON.stringify(pickSafeDetails(dev.details)));
    const dis = isViewLocked() ? ' disabled' : '';
    const portAttr = rc.port ? ` data-port="${escapeHtml(String(rc.port))}"` : '';
    return `<button type="button" class="btn btn-xs btn-warning btn-rebind-discovered" data-camera-id="${escapeHtml(rc.camera_id)}" data-new-ip="${escapeHtml(rc.new_ip)}"${portAttr} data-details="${safeDet}" title="Rebind ${name} to ${escapeHtml(rc.new_ip)}"${dis}>🔁 Rebind ${name}</button>`;
  }

  async function rebindCameraIp(cameraId, newIp, opts = {}) {
    if (!cameraId || !newIp || isViewLocked()) return null;
    const payload = { new_ip: newIp, probe_first: Boolean(opts.probeFirst) };
    if (opts.newPort) payload.new_port = Number(opts.newPort);
    const safeDet = pickSafeDetails(opts.details);
    if (Object.keys(safeDet).length) payload.details = safeDet;
    try {
      const resp = await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/rebind-ip`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(`Rebind failed: ${scrubCreds(data.detail || 'Unknown error')}`, 'error');
        return null;
      }
      showToast(`Rebound ${cameraId} to ${newIp}${data.secret_preserved ? ' (credentials preserved)' : ''}.`, 'success');
      await window.CameraManager?.refreshCameras?.();
      if (typeof opts.onSuccess === 'function') opts.onSuccess(data);
      return data;
    } catch (e) {
      showToast(`Rebind request error: ${scrubCreds(e.message)}`, 'error');
      return null;
    }
  }

  function bindDiscoveryRebindActions(listEl, onRebound) {
    if (!listEl?.querySelectorAll) return;
    listEl.querySelectorAll('.btn-rebind-discovered').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (btn.disabled || isViewLocked()) return;
        const cameraId = btn.getAttribute('data-camera-id');
        const newIp = btn.getAttribute('data-new-ip');
        const portVal = parseInt(btn.getAttribute('data-port') || '', 10);
        let details = {};
        try { details = JSON.parse(btn.getAttribute('data-details') || '{}'); } catch (_) { details = {}; }
        btn.disabled = true;
        const prev = btn.textContent;
        btn.textContent = '⏳ Rebinding...';
        try {
          await rebindCameraIp(cameraId, newIp, {
            newPort: Number.isFinite(portVal) && portVal > 0 ? portVal : undefined,
            details,
            onSuccess: onRebound,
          });
        } finally {
          btn.disabled = isViewLocked();
          btn.textContent = prev;
        }
      });
    });
  }

  function isNetworkSource(source) {
    return typeof source === 'string' && /^(rtsp|rtsps|http|https|rtmp|rtmps):\/\//i.test(source.trim());
  }

  function renderCandidateRows(cameraId, candidates, bodyEl) {
    if (!bodyEl) return;
    if (!Array.isArray(candidates) || !candidates.length) {
      bodyEl.innerHTML = '<div class="empty-state" style="font-size:12px;">No moved-IP candidates found on the local subnet.</div>';
      return;
    }
    const dis = isViewLocked() ? ' disabled' : '';
    bodyEl.innerHTML = candidates.map((c) => {
      const badge = c.verified
        ? '<span class="badge" style="background:rgba(16,185,129,0.2);color:#34d399;">VERIFIED</span>'
        : `<span class="badge">${escapeHtml(String(c.confidence || 'candidate').toUpperCase())}</span>`;
      const meta = c.resolution ? ` · ${escapeHtml(c.resolution)}` : '';
      const err = !c.verified && c.probe_error ? `<div style="font-size:11px;color:#fca5a5;">${escapeHtml(scrubCreds(c.probe_error))}</div>` : '';
      const det = escapeHtml(JSON.stringify(pickSafeDetails(c.details)));
      return `<div class="discovered-device-card glass-panel" style="margin-top:6px;">
        <div class="dev-info">
          <div class="dev-title">${escapeHtml(c.new_ip)}:${escapeHtml(String(c.port || 554))} ${badge}</div>
          <div class="dev-sub"><span>${escapeHtml(c.reason || 'match')}</span><span>${escapeHtml(scrubCreds(c.suggested_source || ''))}</span>${meta}</div>
          ${err}
        </div>
        <div class="dev-actions">
          <button type="button" class="btn btn-xs btn-primary btn-diag-rebind-apply" data-camera-id="${escapeHtml(cameraId)}" data-new-ip="${escapeHtml(c.new_ip)}" data-port="${escapeHtml(String(c.port || ''))}" data-details="${det}"${dis}>Rebind IP</button>
        </div>
      </div>`;
    }).join('');
    bodyEl.querySelectorAll('.btn-diag-rebind-apply').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (btn.disabled || isViewLocked()) return;
        const cid = btn.getAttribute('data-camera-id');
        const newIp = btn.getAttribute('data-new-ip');
        const p = parseInt(btn.getAttribute('data-port') || '', 10);
        let det = {};
        try { det = JSON.parse(btn.getAttribute('data-details') || '{}'); } catch (_) { det = {}; }
        btn.disabled = true;
        btn.textContent = '⏳ Rebinding...';
        try {
          await rebindCameraIp(cid, newIp, {
            newPort: Number.isFinite(p) && p > 0 ? p : undefined,
            details: det,
            onSuccess: () => {
              window.CameraDiagnosticsUI?.refreshRecoveredLiveCamera?.(cid);
              window.CameraDiagnosticsUI?.openDiagnosticModal?.(cid);
            },
          });
        } finally {
          btn.disabled = isViewLocked();
          btn.textContent = 'Rebind IP';
        }
      });
    });
  }

  function renderDiagnosticsPanel(diagData) {
    const modal = document.getElementById('modal-camera-diagnostics');
    if (!modal) return;
    const body = modal.querySelector?.('.modal-body-scroll') || modal;
    let panel = document.getElementById('diag-rebind-panel');
    const netErr = diagData?.diagnostics?.network_probe?.error;
    const show = Boolean(diagData?.camera_id && isNetworkSource(diagData.source) && (diagData.status === 'error' || netErr));
    if (!show) {
      if (panel) panel.style.display = 'none';
      return;
    }
    if (!panel && typeof document.createElement === 'function') {
      panel = document.createElement('div');
      panel.id = 'diag-rebind-panel';
      panel.className = 'diag-advice-panel';
      const advice = modal.querySelector?.('.diag-advice-panel');
      if (advice?.parentNode?.insertBefore) advice.parentNode.insertBefore(panel, advice.nextSibling);
      else body.appendChild?.(panel);
    }
    if (!panel) return;
    panel.style.display = 'block';
    const dis = isViewLocked() ? ' disabled' : '';
    const errLine = netErr ? `<div style="font-size:11px;color:#fca5a5;margin-top:4px;">Network probe: ${escapeHtml(scrubCreds(netErr))}</div>` : '';
    panel.innerHTML = `<div class="diag-advice-title" style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <span>🔁 Camera IP Changed?</span>
      <button type="button" class="btn btn-xs btn-outline" id="btn-diag-find-rebind"${dis}>Find &amp; Verify Moved IP</button>
    </div>${errLine}<div id="diag-rebind-results" style="margin-top:6px;"></div>`;
    const btnFind = panel.querySelector?.('#btn-diag-find-rebind') || document.getElementById('btn-diag-find-rebind');
    const resultsEl = panel.querySelector?.('#diag-rebind-results') || document.getElementById('diag-rebind-results');
    btnFind?.addEventListener('click', async () => {
      if (btnFind.disabled || isViewLocked()) return;
      btnFind.disabled = true;
      btnFind.textContent = '⏳ Scanning Subnet...';
      if (resultsEl) resultsEl.innerHTML = '<div class="empty-state" style="font-size:12px;">Checking LAN discovery and /24 neighbors...</div>';
      try {
        const resp = await fetch(`/api/cameras/${encodeURIComponent(diagData.camera_id)}/discover-rebind`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ active_verify: true }),
        });
        const payload = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          if (resultsEl) resultsEl.innerHTML = `<div style="font-size:12px;color:#fca5a5;">${escapeHtml(scrubCreds(payload.detail || 'Scan failed'))}</div>`;
          return;
        }
        renderCandidateRows(diagData.camera_id, payload.candidates || [], resultsEl);
      } catch (e) {
        if (resultsEl) resultsEl.innerHTML = `<div style="font-size:12px;color:#fca5a5;">${escapeHtml(scrubCreds(e.message))}</div>`;
      } finally {
        btnFind.disabled = isViewLocked();
        btnFind.textContent = 'Find & Verify Moved IP';
      }
    });
  }

  window.CameraRebindUI = {
    pickSafeDetails,
    renderRebindBadge,
    renderRebindButton,
    bindDiscoveryRebindActions,
    rebindCameraIp,
    renderDiagnosticsPanel,
  };
})();

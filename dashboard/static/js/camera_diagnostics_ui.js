/**
 * Intelligent Tracker - Camera Diagnostics UI & Traceback Inspector.
 * Coordinates error banners, diagnostic modal presentation, lock releasing,
 * and direct 'Edit in Camera Manager' workflow transitions.
 */

(function () {
  'use strict';

  let currentDiagCameraId = null;
  const lastDiagStatus = new Map();
  const recoveringCameras = new Set();

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function scrubCreds(text) {
    if (window.CameraFormHelpers?.scrubTextCredentials) return window.CameraFormHelpers.scrubTextCredentials(text);
    if (text === null || text === undefined) return '';
    return String(text).replace(/\b((?:rtsp|rtsps|http|https|rtmp|rtmps|ws|wss):\/\/)([^:/\s@'"<>]*):([^\s/'"<>]+)@/gi, (f, s, u, p) => (p === '****' || /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/.test(p) ? f : `${s}${u}:****@`));
  }

  function maskSource(uri) {
    if (window.CameraFormHelpers?.maskSourceUri) return window.CameraFormHelpers.maskSourceUri(uri);
    return scrubCreds(uri);
  }

  function showToast(message, type = 'info') {
    if (typeof window.showToast === 'function') {
      window.showToast(message, type);
    } else {
      alert(message);
    }
  }

  function init() {
    bindEvents();
    // Intercept active camera updates to show/hide error overlays
    setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      checkActiveCameraHealth();
    }, 3000);
  }

  function isViewLockedControl(btn) {
    return window.AuthSession?.isAdmin?.() === false || btn?.dataset?.rbacViewLocked === '1';
  }

  function bindDiagActionButton(btn, urlForCam, label, busyLabel, idleLabel, onSuccess) {
    if (!btn) return;
    btn.addEventListener('click', async () => {
      if (!currentDiagCameraId) return;
      btn.disabled = true;
      btn.textContent = busyLabel;
      try {
        const resp = await fetch(urlForCam(encodeURIComponent(currentDiagCameraId)), { method: 'POST' });
        const data = await resp.json();
        if (resp.ok) {
          onSuccess(data);
          await openDiagnosticModal(currentDiagCameraId);
        } else {
          showToast(`${label} failed: ${scrubCreds(data.detail || 'Error')}`, 'warning');
        }
      } catch (e) {
        showToast(`Network error: ${scrubCreds(e.message)}`, 'error');
      } finally {
        btn.disabled = isViewLockedControl(btn);
        btn.textContent = idleLabel;
      }
    });
  }

  function bindEvents() {
    const modalDiag = document.getElementById('modal-camera-diagnostics');
    document.getElementById('modal-diag-close')?.addEventListener('click', closeDiagnosticModal);
    document.getElementById('modal-diag-cancel')?.addEventListener('click', closeDiagnosticModal);
    modalDiag?.addEventListener('click', (e) => {
      if (e.target === modalDiag) closeDiagnosticModal();
    });
    document.getElementById('diag-btn-edit-manager')?.addEventListener('click', () => {
      const camId = currentDiagCameraId;
      closeDiagnosticModal();
      if (camId && window.CameraManager?.editCamera) window.CameraManager.editCamera(camId);
      else {
        const modalCam = document.getElementById('modal-camera-manager');
        if (modalCam) modalCam.style.display = 'flex';
      }
    });
    bindDiagActionButton(
      document.getElementById('diag-btn-release-lock'),
      (cid) => `/api/cameras/${cid}/release`,
      'release',
      '⏳ Releasing...',
      '🔓 Release Device Lock',
      (data) => {
        if (data.retry?.status === 'online') {
          showToast('Camera lock released and stream restarted.', 'success');
          refreshRecoveredLiveCamera(currentDiagCameraId);
        } else {
          showToast(`Camera lock released: ${data.release_result?.status || 'Done'}`, 'success');
        }
      }
    );
    bindDiagActionButton(
      document.getElementById('diag-btn-probe-channel'),
      (cid) => `/api/cameras/${cid}/probe`,
      'probe',
      '⏳ Probing...',
      '⚡ Probe Hardware',
      (data) => {
        const operational = Boolean(data.probe?.operational);
        const recovered = data.retry?.status === 'online';
        const msg = recovered
          ? 'Camera hardware recovered and stream restarted.'
          : `Probe complete: Operational=${operational}`;
        showToast(msg, operational || recovered ? 'success' : 'warning');
        if (recovered || operational) {
          refreshRecoveredLiveCamera(currentDiagCameraId);
        }
      }
    );
  }

  async function refreshRecoveredLiveCamera(camId) {
    if (!camId) return;
    await window.CameraManager?.refreshCameras?.();
    const activeSelect = document.getElementById('active-camera-select');
    const isActive = !activeSelect || !activeSelect.value || activeSelect.value === camId;
    if (isActive) {
      if (typeof window.App?.switchCamera === 'function') window.App.switchCamera(camId);
      else if (typeof window.switchCamera === 'function') window.switchCamera(camId);
      const liveImg = document.getElementById('live-stream-img');
      if (typeof window.LivePlayer?.attachLiveStream === 'function') {
        window.LivePlayer.attachLiveStream(liveImg, camId, true);
      }
    }
    checkActiveCameraHealth();
  }

  async function retryCameraConnection(camId, btn) {
    if (!camId) return null;
    const origText = btn ? btn.textContent : '';
    if (btn) {
      btn.disabled = true;
      btn.textContent = '⏳ Retrying...';
    }
    try {
      const resp = await fetch(`/api/cameras/${encodeURIComponent(camId)}/retry`, { method: 'POST' });
      const data = await resp.json();
      if (resp.ok && data.status === 'online') {
        showToast('Camera reconnected successfully.', 'success');
        const banner = document.getElementById('active-camera-error-banner');
        if (banner) banner.style.display = 'none';
        refreshRecoveredLiveCamera(camId);
      } else {
        const detail = scrubCreds(data?.health?.last_error || data?.detail || 'Camera still offline.');
        showToast(`Retry failed: ${detail}`, 'warning');
      }
      return data;
    } catch (e) {
      showToast(`Network error: ${scrubCreds(e.message)}`, 'error');
      return null;
    } finally {
      if (btn) {
        btn.disabled = isViewLockedControl(btn);
        btn.textContent = origText || '🔄 Retry Connection';
      }
    }
  }

  function isLoadedCameraId(activeSelect, camId) {
    if (!camId) return false;
    const options = activeSelect?.options;
    if (options && typeof options.length === 'number') {
      return Array.from(options).some(opt => opt && opt.value === camId);
    }
    const inventory = window.CameraManager?.getActiveCameras?.();
    return Array.isArray(inventory) ? inventory.some(cam => cam && cam.id === camId) : false;
  }

  async function checkActiveCameraHealth() {
    const activeSelect = document.getElementById('active-camera-select');
    const camId = activeSelect ? activeSelect.value : '';
    if (!isLoadedCameraId(activeSelect, camId)) return;

    try {
      const resp = await fetch(`/api/cameras/${encodeURIComponent(camId)}/diagnostics`);
      if (!resp.ok) return;
      const data = await resp.json();

      updateLiveBanner(data);
    } catch (e) {
      // Ignore background network polling errors
    }
  }

  function maybeTriggerRecovery(diag, hadErrorBanner) {
    const camId = diag?.camera_id;
    const prev = camId ? lastDiagStatus.get(camId) : null;
    if (camId && diag?.status) lastDiagStatus.set(camId, diag.status);
    if (diag?.status !== 'online' || !camId || recoveringCameras.has(camId)) return;
    const liveImg = document.getElementById('live-stream-img');
    const offlinePoster = window.LivePlayer?.OFFLINE_POSTER_SVG || '';
    const imgSrc = String(liveImg?.src || '');
    const showingOffline = Boolean((offlinePoster && imgSrc === offlinePoster) || imgSrc.includes('Camera Offline'));
    const activeCam = document.getElementById('active-camera-select')?.value || '';
    if ((!activeCam || activeCam === camId) && (prev === 'error' || hadErrorBanner || showingOffline)) {
      recoveringCameras.add(camId);
      Promise.resolve(refreshRecoveredLiveCamera(camId)).finally(() => recoveringCameras.delete(camId));
    }
  }

  function updateLiveBanner(diag) {
    const videoWrapper = document.getElementById('video-wrapper');
    let banner = document.getElementById('active-camera-error-banner');
    if (diag.status === 'error') {
      if (diag?.camera_id) lastDiagStatus.set(diag.camera_id, 'error');
      if (!videoWrapper) return;
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'active-camera-error-banner';
        banner.className = 'camera-error-banner';
        videoWrapper.appendChild(banner);
      }
      banner.style.display = 'flex';
      const safeError = scrubCreds(diag.last_error || 'No frames received from video source.');
      banner.innerHTML = `
        <div class="camera-error-banner-text">
          <span class="camera-error-banner-title">⚠️ Camera Issue: ${escapeHtml(diag.error_code || 'Stream Offline')}</span>
          <span class="camera-error-banner-msg" title="${escapeHtml(scrubCreds(diag.last_error || ''))}">
            ${escapeHtml(safeError)}
          </span>
        </div>
        <div class="camera-error-banner-actions">
          <button class="btn btn-xs btn-outline" id="btn-banner-retry" style="color: #93c5fd; border-color: rgba(147, 197, 253, 0.5);">
            🔄 Retry Connection
          </button>
          <button class="btn btn-xs btn-outline" id="btn-banner-diagnose" style="color: #f87171; border-color: rgba(239, 68, 68, 0.5);">
            🛠️ Diagnose
          </button>
        </div>
      `;
      const retryBtn = banner.querySelector('#btn-banner-retry');
      if (retryBtn && window.AuthSession?.isAdmin?.() === false) {
        window.AuthViewGuards?.applyViewGuards?.(false);
      }
      retryBtn?.addEventListener('click', (e) => retryCameraConnection(diag.camera_id, e.currentTarget));
      banner.querySelector('#btn-banner-diagnose')?.addEventListener('click', () => openDiagnosticModal(diag.camera_id));
      return;
    }
    const hadErrorBanner = Boolean(banner && banner.style?.display !== 'none');
    if (banner) banner.style.display = 'none';
    maybeTriggerRecovery(diag, hadErrorBanner);
  }

  function renderDiagDetails(data) {
    const titleEl = document.getElementById('diag-modal-title');
    const statStatus = document.getElementById('diag-stat-status');
    const statCode = document.getElementById('diag-stat-code');
    const statSource = document.getElementById('diag-stat-source');
    const statDevice = document.getElementById('diag-stat-device');
    const statFailures = document.getElementById('diag-stat-failures');
    const adviceBody = document.getElementById('diag-advice-body');
    const traceBox = document.getElementById('diag-traceback-box');
    if (titleEl) titleEl.textContent = `Camera Diagnostics: ${data.name || data.camera_id} (${data.camera_id})`;
    if (statStatus) {
      statStatus.textContent = (data.status || 'unknown').toUpperCase();
      statStatus.className = `diag-stat-value status-${data.status === 'online' ? 'online' : 'error'}`;
    }
    if (statCode) statCode.textContent = data.error_code || 'OK';
    if (statSource) statSource.textContent = maskSource(data.source || '-');
    if (statDevice) statDevice.textContent = data.device_name || 'Generic / Unbound';
    if (statFailures) statFailures.textContent = String(data.failure_count || 0);
    if (adviceBody) adviceBody.textContent = scrubCreds(data.suggested_action || 'System running normally.');
    if (traceBox) {
      const details = [];
      const netErr = data.diagnostics?.network_probe?.error;
      if (data.last_error) details.push(`ERROR MESSAGE:\n${scrubCreds(data.last_error)}`);
      if (netErr) details.push(`\nNETWORK PROBE ERROR:\n${scrubCreds(netErr)}`);
      if (data.attempted_paths?.length) details.push(`\nATTEMPTED FILE PATHS:\n${data.attempted_paths.map(scrubCreds).join('\n')}`);
      if (data.diagnostics && Object.keys(data.diagnostics).length) {
        details.push(`\nHARDWARE PROBE DETAILS:\n${scrubCreds(JSON.stringify(data.diagnostics, null, 2))}`);
      }
      if (data.traceback) details.push(`\nTRACEBACK:\n${scrubCreds(data.traceback)}`);
      traceBox.textContent = details.length ? details.join('\n') : 'No active errors or tracebacks reported.';
    }
    window.CameraRebindUI?.renderDiagnosticsPanel?.(data);
  }

  async function openDiagnosticModal(cameraId) {
    currentDiagCameraId = cameraId;
    const modal = document.getElementById('modal-camera-diagnostics');
    if (!modal) return;
    modal.style.display = 'flex';
    const titleEl = document.getElementById('diag-modal-title');
    const statStatus = document.getElementById('diag-stat-status');
    const adviceBody = document.getElementById('diag-advice-body');
    if (titleEl) titleEl.textContent = `Camera Diagnostics: ${cameraId}`;
    if (statStatus) { statStatus.textContent = 'Loading...'; statStatus.className = 'diag-stat-value'; }
    try {
      const resp = await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/diagnostics`);
      if (!resp.ok) throw new Error('Could not fetch diagnostics');
      renderDiagDetails(await resp.json());
    } catch (e) {
      if (statStatus) statStatus.textContent = 'ERROR';
      if (adviceBody) adviceBody.textContent = scrubCreds(e.message);
    }
  }

  function closeDiagnosticModal() {
    const modal = document.getElementById('modal-camera-diagnostics');
    if (modal) modal.style.display = 'none';
  }

  // Export on window
  window.CameraDiagnosticsUI = {
    init: init,
    openDiagnosticModal: openDiagnosticModal,
    closeDiagnosticModal: closeDiagnosticModal,
    checkActiveCameraHealth: checkActiveCameraHealth,
    updateLiveBanner: updateLiveBanner,
    retryCameraConnection: retryCameraConnection,
    refreshRecoveredLiveCamera: refreshRecoveredLiveCamera,
  };

  document.addEventListener('DOMContentLoaded', init);
})();


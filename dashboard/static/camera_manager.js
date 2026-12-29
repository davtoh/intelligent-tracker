/**
 * Intelligent Tracker - Camera Manager & Multi-Camera VMS Controller.
 * 
 * Provides:
 * - Dynamic multi-camera grid switcher coordination
 * - Auto-discovery scanner coordination & preset URL generation
 * - Hot-add, edit, toggle, and removal of camera streams
 * - Modal configuration dialog management
 */

(function () {
  'use strict';

  let activeCameras = [];
  let cameraPresets = [];
  let focusedCameraId = null;
  let editingCameraId = null;
  let editingCameraObj = null;

  // Modal Elements & Inputs
  const modalCameraManager = document.getElementById('modal-camera-manager');
  const btnOpenCamManager = document.getElementById('btn-manage-cameras');
  const btnCloseCamManager = document.getElementById('modal-cam-close');
  const btnCancelCamManager = document.getElementById('modal-cam-cancel');
  const btnScanDevices = document.getElementById('btn-scan-devices');
  const activeCamerasTableBody = document.getElementById('active-cameras-table-body');
  const selectCamType = document.getElementById('cam-type-select');
  const presetSelect = document.getElementById('cam-preset-select');
  const camForm = document.getElementById('camera-config-form');
  const btnTestConnection = document.getElementById('btn-test-connection');
  const cameraSelectDropdown = document.getElementById('active-camera-select');
  const inputCamId = document.getElementById('cam-id-input');
  const inputCamName = document.getElementById('cam-name-input');
  const inputCamIp = document.getElementById('cam-ip-input');
  const inputCamPort = document.getElementById('cam-port-input');
  const inputCamUser = document.getElementById('cam-user-input');
  const inputCamPass = document.getElementById('cam-pass-input');
  const inputCamChannel = document.getElementById('cam-channel-input');
  const selectCamStream = document.getElementById('cam-stream-select');
  const inputCamSource = document.getElementById('cam-source-input');

  function showToast(message, type = 'info') {
    if (typeof window.showToast === 'function') window.showToast(message, type);
    else alert(message);
  }

  function escapeHtml(str) {
    if (window.CameraFormHelpers?.escapeHtml) return window.CameraFormHelpers.escapeHtml(str);
    return !str ? '' : String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function maskSource(uri) {
    if (window.CameraFormHelpers?.maskSourceUri) return window.CameraFormHelpers.maskSourceUri(uri);
    return uri == null ? '' : String(uri).replace(/\b((?:rtsp|rtsps|http|https|rtmp|rtmps|ws|wss):\/\/)([^:/\s@'"<>]*):([^\s/'"<>]+)@/gi, (f, s, u, p) => (p === '****' || /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/.test(p) ? f : `${s}${u}:****@`));
  }
  async function init() { bindEvents(); await loadPresets(); await refreshCameras(); }

  function bindDiscoveryControls() {
    if (btnScanDevices) {
      btnScanDevices.addEventListener('click', () => {
        window.CameraDiscovery?.scanDevices((selection) => {
          window.CameraFormHelpers?.applyDiscoverySelection(selection, {
            inputCamId, inputCamName, inputCamSource, selectCamType, editingCameraId,
          });
          if (!window.CameraFormHelpers) {
            if (inputCamId && !editingCameraId) inputCamId.value = selection.id || '';
            if (inputCamName) inputCamName.value = selection.name || '';
            if (inputCamSource) inputCamSource.value = selection.source || '';
          }
          window.CameraDiscovery?.testConnection();
        });
      });
    }

    document.getElementById('btn-release-cameras')?.addEventListener('click', () => {
      window.CameraDiscovery?.releaseCameras?.();
    });

    [presetSelect, inputCamIp, inputCamPort, inputCamUser, inputCamPass, inputCamChannel, selectCamStream].forEach(elem => {
      if (elem) {
        elem.addEventListener('input', () => window.CameraDiscovery?.updatePresetUrl());
        elem.addEventListener('change', () => window.CameraDiscovery?.updatePresetUrl());
      }
    });

    if (btnTestConnection) {
      btnTestConnection.addEventListener('click', () => window.CameraDiscovery?.testConnection());
    }
  }

  function bindEvents() {
    document.querySelectorAll('.grid-switch-btn').forEach(btn => {
      btn.addEventListener('click', (e) => setGridMode(e.currentTarget.getAttribute('data-grid')));
    });

    if (cameraSelectDropdown) {
      cameraSelectDropdown.addEventListener('change', (e) => focusCamera(e.target.value));
    }

    if (btnOpenCamManager) btnOpenCamManager.addEventListener('click', openModal);
    if (btnCloseCamManager) btnCloseCamManager.addEventListener('click', closeModal);
    if (btnCancelCamManager) btnCancelCamManager.addEventListener('click', closeModal);
    if (modalCameraManager) {
      modalCameraManager.addEventListener('click', (e) => {
        if (e.target === modalCameraManager) closeModal();
      });
    }

    bindDiscoveryControls();
    window.CameraFormHelpers?.bindPasswordToggle?.(inputCamPass, document.getElementById('btn-toggle-cam-pass'));
    if (camForm) camForm.addEventListener('submit', saveCamera);
  }

  async function openModal() {
    if (modalCameraManager) modalCameraManager.style.display = 'flex';
    const capPromise = window.CameraAIConfig?.loadCapabilities?.();
    refreshCameras();
    await capPromise;
  }

  function closeModal() {
    if (modalCameraManager) modalCameraManager.style.display = 'none';
    resetForm();
  }

  function resetForm() {
    editingCameraId = null;
    editingCameraObj = null;
    window.CameraAIConfig?.resetValues?.();
    if (window.CameraFormHelpers?.resetCameraFormState) window.CameraFormHelpers.resetCameraFormState({ camForm, inputCamId, inputCamPass, selectCamType, inputCamPort, inputCamChannel });
    else if (camForm) camForm.reset();
    if (inputCamPass) { inputCamPass.value = ''; inputCamPass.placeholder = 'Password'; if (inputCamPass.dataset) delete inputCamPass.dataset.hasPassword; }
    window.CameraFormHelpers?.resetPasswordToggle?.(inputCamPass, document.getElementById('btn-toggle-cam-pass'));
  }

  async function loadPresets() {
    try {
      const resp = await fetch('/api/cameras/presets');
      if (resp.ok) {
        cameraPresets = await resp.json();
        if (presetSelect) {
          presetSelect.innerHTML = cameraPresets.map(p =>
            `<option value="${p.id}">${escapeHtml(p.name)}</option>`
          ).join('');
        }
      }
    } catch (e) {
      console.warn('Could not load camera presets:', e);
    }
  }

  async function refreshCameras() {
    try {
      const resp = await fetch('/api/cameras');
      if (resp.ok) {
        activeCameras = await resp.json();
        window.ProcessingModeUI?.setAvailableCameras?.(activeCameras.map(c => c.id));
        focusedCameraId = window.CameraAIConfig?.resolveInitialCameraId?.(activeCameras, focusedCameraId) || focusedCameraId;
        renderActiveCamerasTable();
        updateCameraDropdown();
        window.CameraGrid?.renderGrid(activeCameras, focusedCameraId, focusCamera);
        if (window.CameraFormHelpers?.emitCamerasUpdated) window.CameraFormHelpers.emitCamerasUpdated(activeCameras);
        else if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') window.dispatchEvent(new CustomEvent('cameras-updated', { detail: { cameras: activeCameras.slice() } }));
      }
    } catch (e) {
      console.warn('Could not fetch active cameras:', e);
    }
  }

  function updateCameraDropdown() {
    if (!cameraSelectDropdown) return;
    cameraSelectDropdown.innerHTML = activeCameras.map(c =>
      `<option value="${c.id}" ${c.id === focusedCameraId ? 'selected' : ''}>${escapeHtml(c.name)} (${c.id})</option>`
    ).join('');
  }

  function renderActiveCamerasTable() {
    if (!activeCamerasTableBody) return;
    if (activeCameras.length === 0) {
      activeCamerasTableBody.innerHTML = '<tr><td colspan="6" class="text-center">No camera channels configured.</td></tr>';
      return;
    }
    const rowHtml = (c) => `<tr><td><strong>${escapeHtml(c.id)}</strong></td><td>${escapeHtml(c.name)}</td><td><code class="source-code">${escapeHtml(maskSource(c.source))}</code></td><td><span class="status-indicator ${c.status === 'online' ? 'online' : (c.status === 'paused' ? 'paused' : 'offline')}"></span>${escapeHtml(c.status.toUpperCase())} (${c.fps} FPS)</td><td><button class="btn btn-xs ${c.enabled ? 'btn-outline' : 'btn-primary'} btn-toggle-cam" data-id="${c.id}">${c.enabled ? '⏸ Pause' : '▶ Enable'}</button>${window.CameraAIConfig?.renderArmButton?.(c) || ''}</td><td><button class="btn btn-xs btn-outline btn-edit-cam" data-id="${c.id}" title="Edit Camera Settings">✏️</button><button class="btn btn-xs btn-outline btn-focus-cam" data-id="${c.id}" title="Focus Camera">🔍</button>${c.status === 'error' ? `<button class="btn btn-xs btn-outline btn-diag-cam" data-id="${c.id}" title="Inspect Error Trace" style="color: #f87171; border-color: rgba(239, 68, 68, 0.5);">🛠️</button>` : ''}<button class="btn btn-xs btn-danger btn-delete-cam" data-id="${c.id}" title="Delete Camera">🗑️</button></td></tr>`;
    activeCamerasTableBody.innerHTML = activeCameras.map(rowHtml).join('');
    bindTableActionButtons();
  }

  async function editCamera(id) {
    const cam = activeCameras.find(c => c.id === id);
    if (!cam) return;

    await openModal();
    editingCameraId = id;
    editingCameraObj = cam;

    if (inputCamId) { inputCamId.value = cam.id; inputCamId.disabled = true; }
    if (inputCamName) inputCamName.value = cam.name || '';
    if (inputCamSource) inputCamSource.value = maskSource(cam.source || '');
    if (inputCamUser) inputCamUser.value = cam.source_username || '';
    if (inputCamIp) inputCamIp.value = '';
    if (inputCamPort) inputCamPort.value = '554';
    if (inputCamPass) {
      inputCamPass.value = '';
      if (inputCamPass.dataset) inputCamPass.dataset.hasPassword = cam.has_password ? '1' : '';
      inputCamPass.placeholder = cam.has_password ? 'Saved (leave blank to keep)' : 'Password';
    }
    window.CameraFormHelpers?.resetPasswordToggle?.(inputCamPass, document.getElementById('btn-toggle-cam-pass'));
    const passHint = document.getElementById('cam-source-pass-hint');
    if (passHint) { passHint.textContent = cam.has_password ? '🔒 Password stored (leave blank to keep)' : ''; passHint.hidden = !cam.has_password; }
    if (selectCamType) selectCamType.value = cam.type || 'rtsp';
    window.CameraAIConfig?.setValues?.(cam);

    const btnSave = document.getElementById('btn-save-camera');
    if (btnSave) btnSave.textContent = '💾 Update Camera';
    showToast(`Editing camera '${cam.name}' (${id})`, 'info');
  }

  function bindTableActionButtons() {
    activeCamerasTableBody.querySelectorAll('.btn-edit-cam').forEach(btn => {
      btn.addEventListener('click', () => editCamera(btn.getAttribute('data-id')));
    });

    activeCamerasTableBody.querySelectorAll('.btn-diag-cam').forEach(btn => {
      btn.addEventListener('click', () => {
        window.CameraDiagnosticsUI?.openDiagnosticModal(btn.getAttribute('data-id'));
      });
    });

    activeCamerasTableBody.querySelectorAll('.btn-toggle-cam').forEach(btn => {
      btn.addEventListener('click', async () => {
        await fetch(`/api/cameras/${btn.getAttribute('data-id')}/toggle`, { method: 'POST' });
        await refreshCameras();
      });
    });
    window.CameraAIConfig?.bindArmButtons?.(activeCamerasTableBody, refreshCameras);

    activeCamerasTableBody.querySelectorAll('.btn-focus-cam').forEach(btn => {
      btn.addEventListener('click', () => {
        focusCamera(btn.getAttribute('data-id'));
        closeModal();
      });
    });

    activeCamerasTableBody.querySelectorAll('.btn-delete-cam').forEach(btn => {
      btn.addEventListener('click', async () => {
        const id = btn.getAttribute('data-id');
        if (confirm(`Remove camera stream '${id}'?`)) {
          await fetch(`/api/cameras/${id}`, { method: 'DELETE' });
          await refreshCameras();
        }
      });
    });
  }

  function buildCameraPayload(id, name, source) {
    const aiConfig = window.CameraAIConfig?.getValues?.();
    const camType = selectCamType?.value || undefined;
    const password = inputCamPass?.value || '';
    if (window.CameraFormHelpers?.buildCameraPayload) {
      return window.CameraFormHelpers.buildCameraPayload({
        id, name, source, camType, editingCamera: editingCameraObj, aiConfig, password,
      });
    }
    const payload = {
      id, name, source,
      type: camType || 'rtsp',
      detector: aiConfig?.detector || 'yolov8',
      tracker: aiConfig?.tracker || 'centroid',
      confidence: aiConfig?.confidence !== undefined ? aiConfig.confidence : 0.40,
      classes: aiConfig?.classes ?? null,
      tracked_categories: aiConfig?.tracked_categories ?? null,
      armed: Boolean(aiConfig?.armed),
      enabled: editingCameraObj ? editingCameraObj.enabled !== false : true,
    };
    if (password && password !== '****') payload.password = password;
    return payload;
  }

  async function handleSaveCameraResponse(resp, name, id, wasEditing) {
    const body = await resp.json().catch(() => ({}));
    if (resp.ok) {
      const st = String(body?.camera?.status || body?.status || '').toLowerCase();
      const degraded = Boolean(body?.degraded) || st === 'error' || st === 'offline' || st === 'failed';
      showToast(degraded ? `Camera '${name}' saved, but stream is currently offline (${body?.detail || st}).` : (wasEditing ? `Camera '${name}' updated!` : `Camera '${name}' added!`), degraded ? 'warning' : 'success');
      resetForm(); closeModal(); await refreshCameras(); focusCamera(id);
    } else if (body?.degraded) {
      showToast(body.detail || `Camera '${name}' updated, but stream restart failed.`, 'warning');
      await refreshCameras();
    } else {
      showToast(`Failed to save camera: ${body.detail || 'Unknown error'}`, 'error');
    }
  }

  async function saveCamera(e) {
    e.preventDefault();
    const id = inputCamId.value.trim(), name = inputCamName.value.trim(), source = inputCamSource.value.trim();
    if (!id || !name || !source) { showToast('Please fill Camera ID, Name, and Video Source.', 'warning'); return; }
    const payload = buildCameraPayload(id, name, source);
    const btnSave = document.getElementById('btn-save-camera'), prevText = btnSave ? btnSave.textContent : '', wasEditing = Boolean(editingCameraId);
    if (btnSave) { btnSave.disabled = true; btnSave.textContent = wasEditing ? '⏳ Updating & Probing...' : '⏳ Adding & Probing...'; }
    try {
      const url = editingCameraId ? `/api/cameras/${encodeURIComponent(editingCameraId)}` : '/api/cameras';
      const resp = await fetch(url, { method: editingCameraId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      await handleSaveCameraResponse(resp, name, id, wasEditing);
    } catch (err) {
      showToast(`Error saving camera: ${err.message}`, 'error');
    } finally {
      if (btnSave) { btnSave.disabled = false; btnSave.textContent = prevText || (editingCameraId ? '💾 Update Camera' : '💾 Save Camera'); }
    }
  }

  function focusCamera(cameraId) {
    focusedCameraId = cameraId;
    window.CameraGrid?.focusCamera(cameraId, activeCameras, focusCamera);
  }

  function setGridMode(mode) {
    window.CameraGrid?.setGridMode(mode, activeCameras, focusedCameraId, focusCamera);
  }

  const cleanupMultiGrid = () => {
    const mg = document.getElementById('multi-grid-container');
    if (mg) mg.innerHTML = '';
  };
  window.addEventListener('beforeunload', cleanupMultiGrid);
  window.addEventListener('pagehide', cleanupMultiGrid);

  window.CameraManager = {
    init,
    refreshCameras,
    focusCamera,
    setGridMode,
    editCamera,
    openModal,
    closeModal,
    getActiveCameras: () => activeCameras.slice(),
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

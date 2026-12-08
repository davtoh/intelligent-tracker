/**
 * Process Monitor Active Controls & Consequence-Explicit Confirmations (OBS-145).
 * Delegates confirmation prompts to window.ConfirmDialog and sends CSRF-authenticated
 * admin mutations for DVR stop/finalize, Live AI mode switching, hibernation, and eviction.
 */
(function (root) {
  'use strict';

  function _csrfToken() {
    if (root.AuthSession && typeof root.AuthSession.getCsrfToken === 'function') {
      return root.AuthSession.getCsrfToken() || '';
    }
    if (typeof document === 'undefined' || !document.cookie) return '';
    const m = document.cookie.match(/(?:^|;\s*)it_csrf=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  async function _confirmAction(opts) {
    if (root.ConfirmDialog && typeof root.ConfirmDialog.confirm === 'function') {
      return Boolean(await root.ConfirmDialog.confirm(opts));
    }
    return true;
  }

  async function _postJson(url, bodyObj) {
    const headers = { 'Content-Type': 'application/json' };
    const csrf = _csrfToken();
    if (csrf) headers['X-CSRF-Token'] = csrf;
    const init = { method: 'POST', headers };
    if (bodyObj !== undefined) init.body = JSON.stringify(bodyObj);
    const resp = await fetch(url, init);
    if (!resp.ok) {
      const payload = await resp.json().catch(() => ({}));
      const err = new Error(payload.detail || `Request failed (${resp.status})`);
      err.status = resp.status;
      throw err;
    }
    return resp.json().catch(() => ({}));
  }

  async function _finish(hooks) {
    if (hooks && typeof hooks.setError === 'function') hooks.setError('');
    if (hooks && typeof hooks.refresh === 'function') await hooks.refresh();
  }

  function _reportError(hooks, err, fallback) {
    const msg = (err && err.message) ? err.message : fallback;
    if (hooks && typeof hooks.setError === 'function') hooks.setError(msg);
  }

  async function cancelJob(jobId, hooks) {
    if (!jobId) return false;
    const ok = await _confirmAction({
      title: 'Cancel Background Job?',
      message: `Cancel job "${jobId}"? In-progress transcoding or analytics will abort immediately and partial outputs may be discarded.`,
      confirmLabel: 'Cancel Job',
      cancelLabel: 'Keep Running',
      danger: true,
    });
    if (!ok) return false;
    try {
      await _postJson(`/api/processes/jobs/${encodeURIComponent(jobId)}/cancel`);
      await _finish(hooks);
      return true;
    } catch (err) {
      _reportError(hooks, err, 'Cancel request failed');
      return false;
    }
  }

  async function finalizeOrphanDvr(dvrId, cameraId, hooks) {
    if (!dvrId) return false;
    const label = cameraId ? `${cameraId} (${dvrId})` : dvrId;
    const ok = await _confirmAction({
      title: 'Finalize Orphan DVR Ring Buffer?',
      message: `Force-release and finalize detached DVR ring "${label}"? This terminates any lingering FFmpeg writer and seals the buffer.`,
      confirmLabel: 'Finalize Orphan',
      cancelLabel: 'Keep',
      danger: true,
    });
    if (!ok) return false;
    try {
      await _postJson(`/api/dvr/${encodeURIComponent(dvrId)}/finalize`);
      await _finish(hooks);
      return true;
    } catch (err) {
      _reportError(hooks, err, 'DVR finalize failed');
      return false;
    }
  }

  async function stopDvr(dvrId, cameraId, isOrphan, hooks) {
    if (!dvrId) return false;
    if (isOrphan || !cameraId) {
      return finalizeOrphanDvr(dvrId, cameraId, hooks);
    }
    const ok = await _confirmAction({
      title: 'Stop Active DVR Recording?',
      message: `Stop active recording on "${cameraId}" (${dvrId})? Live recording and rolling timeshift capture will end and finalize to MP4.`,
      confirmLabel: 'Stop Recording',
      cancelLabel: 'Continue Recording',
      danger: true,
    });
    if (!ok) return false;
    try {
      try {
        await _postJson(`/api/cameras/${encodeURIComponent(cameraId)}/record/stop`);
      } catch (_stopErr) {
        await _postJson(`/api/dvr/${encodeURIComponent(dvrId)}/finalize`);
      }
      await _finish(hooks);
      return true;
    } catch (err) {
      _reportError(hooks, err, 'DVR stop failed');
      return false;
    }
  }

  const _MODE_COPY = {
    paused: {
      title: 'Pause Live AI Inference?',
      message: 'Switching to Paused halts live AI detection, tracking, and zone alerts across all cameras until resumed.',
      confirmLabel: 'Pause AI',
      danger: true,
    },
    full_realtime: {
      title: 'Switch to Full Realtime AI?',
      message: 'Full Realtime runs concurrent AI inference across all active cameras, increasing CPU and GPU utilization.',
      confirmLabel: 'Enable Full Realtime',
      danger: false,
    },
    focus_only: {
      title: 'Switch to Focus Only AI?',
      message: 'Focus Only restricts high-rate AI inference to the focused, armed, or actively recording cameras.',
      confirmLabel: 'Enable Focus Only',
      danger: false,
    },
  };

  async function setProcessingMode(mode, hooks) {
    const copy = _MODE_COPY[mode] || {
      title: `Switch AI Mode to "${mode}"?`,
      message: `Change live AI scheduler processing mode to "${mode}"?`,
      confirmLabel: 'Switch Mode',
      danger: mode === 'paused',
    };
    const ok = await _confirmAction({ ...copy, cancelLabel: 'Cancel' });
    if (!ok) return false;
    try {
      await _postJson('/api/system/processing-mode', { mode });
      if (root.ProcessingModeUI && typeof root.ProcessingModeUI.refresh === 'function') {
        await root.ProcessingModeUI.refresh();
      }
      await _finish(hooks);
      return true;
    } catch (err) {
      _reportError(hooks, err, 'Failed to change AI processing mode');
      return false;
    }
  }

  async function hibernateAllIdle(hooks) {
    const ok = await _confirmAction({
      title: 'Hibernate All Idle Streams?',
      message: 'Pause capture on all camera streams with zero viewers to save CPU/RAM. Cameras with active DVR recordings will be preserved and skipped.',
      confirmLabel: 'Hibernate Idle',
      cancelLabel: 'Cancel',
      danger: false,
    });
    if (!ok) return false;
    try {
      await _postJson('/api/system/hibernate_all');
      await _finish(hooks);
      return true;
    } catch (err) {
      _reportError(hooks, err, 'Hibernate idle streams failed');
      return false;
    }
  }

  async function evictCamera(cameraId, hooks) {
    if (!cameraId) return false;
    const ok = await _confirmAction({
      title: `Evict Viewers on "${cameraId}"?`,
      message: `Disconnect all active viewers from "${cameraId}" and place the stream into deep hibernation until a viewer reconnects.`,
      confirmLabel: 'Evict & Hibernate',
      cancelLabel: 'Cancel',
      danger: true,
    });
    if (!ok) return false;
    try {
      await _postJson(`/api/system/streams/${encodeURIComponent(cameraId)}/evict`);
      await _finish(hooks);
      return true;
    } catch (err) {
      _reportError(hooks, err, `Failed to evict viewers on ${cameraId}`);
      return false;
    }
  }

  function bindControls(byId, hooks) {
    const dvrList = byId('pm-dvr-list');
    if (dvrList) {
      dvrList.addEventListener('click', (e) => {
        const t = e.target && typeof e.target.closest === 'function' ? e.target.closest('[data-stop-dvr-id]') : null;
        if (t) {
          stopDvr(
            t.getAttribute('data-stop-dvr-id'),
            t.getAttribute('data-stop-dvr-cam'),
            t.getAttribute('data-stop-dvr-orphan') === '1',
            hooks,
          );
        }
      });
    }
    const aiList = byId('pm-live-ai-list');
    if (aiList) {
      aiList.addEventListener('click', (e) => {
        const t = e.target && typeof e.target.closest === 'function' ? e.target.closest('[data-evict-cam-id]') : null;
        if (t) evictCamera(t.getAttribute('data-evict-cam-id'), hooks);
      });
    }
    const focusBtn = typeof document !== 'undefined' ? document.getElementById('pm-btn-mode-focus') : byId('pm-btn-mode-focus');
    if (focusBtn) focusBtn.addEventListener('click', () => { setProcessingMode('focus_only', hooks); });
    const realtimeBtn = typeof document !== 'undefined' ? document.getElementById('pm-btn-mode-realtime') : byId('pm-btn-mode-realtime');
    if (realtimeBtn) realtimeBtn.addEventListener('click', () => { setProcessingMode('full_realtime', hooks); });
    const pauseBtn = typeof document !== 'undefined' ? document.getElementById('pm-btn-mode-pause') : byId('pm-btn-mode-pause');
    if (pauseBtn) pauseBtn.addEventListener('click', () => { setProcessingMode('paused', hooks); });
    const hibBtn = typeof document !== 'undefined' ? document.getElementById('pm-btn-hibernate-all') : byId('pm-btn-hibernate-all');
    if (hibBtn) hibBtn.addEventListener('click', () => { hibernateAllIdle(hooks); });
  }

  root.ProcessMonitorControls = {
    cancelJob,
    stopDvr,
    finalizeOrphanDvr,
    setProcessingMode,
    hibernateAllIdle,
    evictCamera,
    bindControls,
  };
})(typeof window !== 'undefined' ? window : globalThis);

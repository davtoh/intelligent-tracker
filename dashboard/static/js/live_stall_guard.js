/**
 * LiveStallGuard — client-side telemetry staleness, disconnect clearing,
 * and DVR stalled-recording indicator helper (OBS-179).
 */
(function () {
  const STALL_TIMEOUT_MS = 5000;
  const CHECK_INTERVAL_MS = 1000;

  let lastTelemetryMono = null;
  let lastCameraId = null;
  let stalledFired = false;
  let watchdogTimer = null;
  let contextGetter = null;

  function _nowMono() {
    return (typeof performance !== 'undefined' && typeof performance.now === 'function')
      ? performance.now()
      : Date.now();
  }

  function _clearCanvas() {
    const canvas = document.getElementById('interactive-canvas');
    if (canvas && typeof canvas.getContext === 'function') {
      const ctx = canvas.getContext('2d');
      if (ctx && typeof ctx.clearRect === 'function') {
        ctx.clearRect(0, 0, canvas.width || 0, canvas.height || 0);
      }
    }
  }

  function _resetFpsHud() {
    ['header-fps-val', 'drawer-fps-val'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = '0.0';
    });
  }

  function _syncRecordingStallBadge(recording) {
    const pill = document.getElementById('rec-status-pill');
    const bar = document.getElementById('camera-recording-bar');
    if (!pill && !bar) return;
    const isStalled = Boolean(recording && recording.is_recording && recording.stalled === true);
    let badge = document.getElementById('rec-stall-badge');
    if (!isStalled) {
      if (badge) badge.hidden = true;
      if (pill?.classList) pill.classList.remove('stalled');
      return;
    }
    if (pill?.classList) pill.classList.add('stalled');
    if (!badge && pill?.parentElement && typeof document.createElement === 'function') {
      badge = document.createElement('span');
      badge.id = 'rec-stall-badge';
      badge.className = 'rec-metric-chip rec-stall-badge';
      badge.setAttribute('role', 'status');
      pill.parentElement.insertBefore(badge, pill.nextSibling);
    }
    if (badge) {
      const dur = Number(recording.stall_duration_s || 0);
      badge.textContent = dur > 0 ? `STALLED (${dur.toFixed(0)}s)` : 'STALLED';
      badge.title = 'No incoming frames received for the active recording';
      badge.hidden = false;
    }
  }

  function clearStaleOverlay(reason = 'stalled') {
    const ctx = typeof contextGetter === 'function' ? contextGetter() : null;
    if (ctx?.state) ctx.state.tracks = [];
    if (window.latestTelemetry && (!lastCameraId || !window.latestTelemetry.camera_id || window.latestTelemetry.camera_id === lastCameraId)) {
      window.latestTelemetry = { ...window.latestTelemetry, fps: 0.0, active_tracks: [], status: reason };
    }
    _resetFpsHud();
    _clearCanvas();
    if (typeof ctx?.syncCanvas === 'function') ctx.syncCanvas();
  }

  function _tickWatchdog() {
    if (lastTelemetryMono === null || stalledFired) return;
    if ((_nowMono() - lastTelemetryMono) > STALL_TIMEOUT_MS) {
      stalledFired = true;
      clearStaleOverlay('stalled');
    }
  }

  function _ensureTimer() {
    if (watchdogTimer !== null || typeof setInterval !== 'function') return;
    watchdogTimer = setInterval(() => _tickWatchdog(), CHECK_INTERVAL_MS);
  }

  function stopWatchdog() {
    if (watchdogTimer !== null && typeof clearInterval === 'function') {
      clearInterval(watchdogTimer);
    }
    watchdogTimer = null;
  }

  function onTelemetry(data, ctx = null) {
    if (ctx) contextGetter = () => ctx;
    if (data?.camera_id) lastCameraId = data.camera_id;
    lastTelemetryMono = _nowMono();
    stalledFired = false;
    _ensureTimer();
    const st = String(data?.status || '').toLowerCase();
    if (st === 'error' || st === 'stalled' || st === 'offline') {
      _resetFpsHud();
      if (!Array.isArray(data?.active_tracks) || data.active_tracks.length === 0) {
        if (ctx?.state) ctx.state.tracks = [];
        _clearCanvas();
      }
    }
    _syncRecordingStallBadge(data?.recording);
  }

  function onDisconnect(status = 'offline', ctx = null) {
    if (ctx) contextGetter = () => ctx;
    stalledFired = true;
    lastTelemetryMono = null;
    clearStaleOverlay(status);
    _syncRecordingStallBadge(null);
  }

  function resetForCamera(camId, ctx = null) {
    if (ctx) contextGetter = () => ctx;
    lastCameraId = camId || null;
    lastTelemetryMono = null;
    stalledFired = false;
    _syncRecordingStallBadge(null);
  }

  window.LiveStallGuard = {
    STALL_TIMEOUT_MS,
    onTelemetry,
    onDisconnect,
    resetForCamera,
    clearStaleOverlay,
    stopWatchdog,
    _syncRecordingStallBadge,
    _tickWatchdog,
    _getState: () => ({ lastTelemetryMono, lastCameraId, stalledFired }),
  };
})();

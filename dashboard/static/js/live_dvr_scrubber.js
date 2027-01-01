/**
 * live_dvr_scrubber.js
 * Unified #live timeline scrubber reusing ScrubberTimelineSlider formatting:
 *  - Mode A (OBS-062): Video-backed #live camera seeking via POST /api/cameras/{id}/seek
 *  - Mode B (OBS-063): Rolling DVR timeshift playback on actively recording #live cameras
 *    with instant past-frame scrubbing and a "● LIVE" jump-to-present button.
 */
(function initLiveDvrScrubber(global) {
  'use strict';

  const SEEK_DEBOUNCE_MS = 180;
  const LIVE_EDGE_PCT = 98.5;

  const state = {
    cameraId: null,
    mode: 'hidden', // 'hidden' | 'video_seek' | 'dvr_timeshift'
    isScrubbing: false,
    isInPast: false,
    durationSec: 0,
    currentOffsetSec: 0,
    windowStartSec: 0,
    windowEndSec: 0,
    dvrPlaylistUrl: null,
    dvrId: null,
    dvrFilename: null,
    startedAt: null,
    isPaused: false,
    seekTimer: null,
    player: null,
    initialized: false,
  };

  function el(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function formatTime(sec) {
    if (global.ScrubberTimelineSlider && typeof global.ScrubberTimelineSlider.formatTime === 'function') {
      return global.ScrubberTimelineSlider.formatTime(sec);
    }
    const safe = Math.max(0, Number(sec) || 0);
    const m = Math.floor(safe / 60);
    const s = Math.floor(safe % 60);
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  const scheduleTimeout = (fn, ms) => global.setTimeout(fn, ms);
  const cancelTimeout = (id) => global.clearTimeout(id);

  function formatTimeLabel(span) {
    if (state.mode !== 'dvr_timeshift') {
      return `${formatTime(state.currentOffsetSec)} / ${formatTime(state.durationSec)}`;
    }
    const rel = state.isInPast
      ? `-${formatTime(Math.max(0, state.windowEndSec - state.currentOffsetSec))} / ${formatTime(span)}`
      : `LIVE • ${formatTime(span)}`;
    const clock = global.WallClock?.mediaWallClock?.(state.startedAt, state.currentOffsetSec) || '';
    return clock ? `${rel} • ${clock}` : rel;
  }

  function resolveStudioFilename() {
    return state.dvrFilename || global.CameraRecording?.getCachedStatus?.(state.cameraId)?.filename || null;
  }

  function updateExtraControls() {
    const pauseBtn = el('btn-live-dvr-pause');
    const studioBtn = el('btn-live-dvr-open-studio');
    if (pauseBtn) {
      pauseBtn.hidden = !(state.mode === 'dvr_timeshift' && state.isInPast);
      pauseBtn.textContent = state.isPaused ? '▶ Play' : '⏸ Pause';
      pauseBtn.setAttribute?.('aria-pressed', String(Boolean(state.isPaused)));
    }
    if (studioBtn) {
      studioBtn.hidden = !(state.mode === 'dvr_timeshift' && Boolean(resolveStudioFilename()));
    }
  }

  function updateUiControls() {
    const bar = el('live-dvr-scrubber-bar');
    const slider = el('live-dvr-slider');
    const timeLabel = el('live-dvr-time-label');
    const modeBadge = el('live-dvr-mode-badge');
    const liveBtn = el('btn-live-dvr-jump-live');
    if (!bar) return;

    bar.hidden = state.mode === 'hidden';
    if (bar.hidden) { updateExtraControls(); return; }

    const span = state.mode === 'dvr_timeshift'
      ? Math.max(0.1, state.windowEndSec - state.windowStartSec) : Math.max(0.1, state.durationSec);
    const relOffset = state.mode === 'dvr_timeshift'
      ? Math.max(0, state.currentOffsetSec - state.windowStartSec) : Math.max(0, state.currentOffsetSec);
    const pct = state.mode === 'dvr_timeshift' && !state.isInPast
      ? 100 : Math.max(0, Math.min(100, (relOffset / span) * 100));

    if (slider && !state.isScrubbing) slider.value = String(Math.round(pct * 10) / 10);
    if (timeLabel) timeLabel.textContent = formatTimeLabel(span);
    if (modeBadge) {
      modeBadge.textContent = state.mode === 'dvr_timeshift' ? 'DVR TIMESHIFT' : 'VIDEO SEEK';
      modeBadge.className = `live-dvr-badge ${state.mode === 'dvr_timeshift' ? 'is-dvr' : 'is-video'}`;
    }
    if (liveBtn) {
      liveBtn.hidden = state.mode !== 'dvr_timeshift';
      liveBtn.classList.toggle('is-at-live', !state.isInPast);
      liveBtn.textContent = state.isInPast ? '● JUMP TO LIVE' : '● LIVE';
    }
    updateExtraControls();
  }

  function showLiveFeed() {
    const vid = el('live-dvr-video');
    if (vid) { try { vid.pause?.(); } catch (_e) { /* ignore */ } }
    state.isPaused = false;
    if (global.LiveDvrLayout?.applyTimeshift) { global.LiveDvrLayout.applyTimeshift(false); return; }
    const img = el('live-stream-img');
    if (vid) vid.hidden = true;
    if (img) img.hidden = false;
  }

  function showDvrVideo() {
    if (global.LiveDvrLayout?.applyTimeshift) { global.LiveDvrLayout.applyTimeshift(true); return; }
    const img = el('live-stream-img'), vid = el('live-dvr-video');
    if (img) img.hidden = true;
    if (vid) vid.hidden = false;
  }

  function jumpToLive() {
    state.isInPast = false;
    state.currentOffsetSec = state.windowEndSec;
    if (state.player) state.player.detach();
    showLiveFeed();
    updateUiControls();
  }

  function enterDvrTimeshift(offsetSec) {
    if (!state.dvrPlaylistUrl) return false;
    const vid = el('live-dvr-video');
    if (!vid || !global.DvrMsePlayer) return false;
    if (!state.player) {
      state.player = global.DvrMsePlayer.create(vid, {
        onPlaylistUpdate(parsed) {
          if (parsed && parsed.totalDurationSec > 0) {
            state.windowEndSec = Math.max(state.windowEndSec, state.windowStartSec + parsed.totalDurationSec);
            updateUiControls();
          }
        },
      });
    }
    state.isInPast = true;
    state.isPaused = false;
    state.currentOffsetSec = offsetSec;
    showDvrVideo();
    const curState = state.player.getState();
    const localOffset = Math.max(0, offsetSec - state.windowStartSec);
    if (!curState.attached || curState.playlistUrl !== state.dvrPlaylistUrl) {
      state.player.attach(state.dvrPlaylistUrl, { initialOffsetSec: localOffset });
    } else {
      state.player.seekTo(localOffset);
    }
    if (typeof vid.play === 'function') {
      const p = vid.play();
      if (p && typeof p.catch === 'function') p.catch(() => {});
    }
    updateUiControls();
    return true;
  }

  function togglePause() {
    if (state.mode !== 'dvr_timeshift' || !state.isInPast) return false;
    const vid = el('live-dvr-video');
    if (!vid) return false;
    const shouldPlay = typeof vid.paused === 'boolean' ? vid.paused : state.isPaused;
    if (shouldPlay) {
      const p = vid.play?.();
      if (p && typeof p.catch === 'function') p.catch(() => {});
      state.isPaused = false;
    } else {
      vid.pause?.();
      state.isPaused = true;
    }
    updateUiControls();
    return state.isPaused;
  }

  function openInStudio() {
    const fname = resolveStudioFilename();
    if (!fname || typeof global.CameraRecording?.openInVideoStudio !== 'function') return false;
    global.CameraRecording.openInVideoStudio(fname);
    return true;
  }

  async function seekLiveVideo(cameraId, offsetSec) {
    if (!cameraId) return null;
    const url = `/api/cameras/${encodeURIComponent(cameraId)}/seek`;
    const resp = await global.fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ offset_sec: Math.max(0, Number(offsetSec) || 0) }),
    });
    if (!resp || !resp.ok) return null;
    const data = await resp.json();
    state.currentOffsetSec = Number(data.offset_sec) || 0;
    if (data.duration_s != null) state.durationSec = Number(data.duration_s) || state.durationSec;
    updateUiControls();
    return data;
  }

  function handleSliderInput(pctValue) {
    const pct = Math.max(0, Math.min(100, Number(pctValue) || 0));
    if (state.mode === 'dvr_timeshift') {
      if (pct >= LIVE_EDGE_PCT) {
        jumpToLive();
        return;
      }
      const span = Math.max(0, state.windowEndSec - state.windowStartSec);
      const targetOffset = state.windowStartSec + (pct / 100) * span;
      enterDvrTimeshift(targetOffset);
      return;
    }
    if (state.mode === 'video_seek' && state.cameraId && state.durationSec > 0) {
      const targetSec = (pct / 100) * state.durationSec;
      state.currentOffsetSec = targetSec;
      updateUiControls();
      if (state.seekTimer != null) cancelTimeout(state.seekTimer);
      state.seekTimer = scheduleTimeout(() => {
        state.seekTimer = null;
        seekLiveVideo(state.cameraId, targetSec);
      }, SEEK_DEBOUNCE_MS);
    }
  }

  function resetForCamera(cameraId) {
    if (state.seekTimer != null) { cancelTimeout(state.seekTimer); state.seekTimer = null; }
    if (state.isInPast) jumpToLive();
    Object.assign(state, {
      cameraId: cameraId || null, mode: 'hidden', durationSec: 0, currentOffsetSec: 0,
      windowStartSec: 0, windowEndSec: 0, dvrPlaylistUrl: null, dvrId: null, dvrFilename: null, startedAt: null,
    });
    updateUiControls();
  }

  function onTelemetry(data) {
    if (!data || typeof data !== 'object') return;
    const incomingCam = data.camera_id || state.cameraId;
    if (incomingCam && state.cameraId && incomingCam !== state.cameraId) resetForCamera(incomingCam);
    state.cameraId = incomingCam || state.cameraId;

    const dvr = data.dvr && typeof data.dvr === 'object' ? data.dvr : null;
    if (dvr && dvr.active && dvr.playlist_url) {
      state.mode = 'dvr_timeshift';
      state.dvrPlaylistUrl = dvr.playlist_url;
      state.dvrId = dvr.dvr_id || null;
      state.dvrFilename = dvr.filename || data.recording?.filename || state.dvrFilename || null;
      state.startedAt = dvr.started_at ?? null;
      state.windowStartSec = Number(dvr.window_start_sec) || 0;
      state.windowEndSec = Number(dvr.window_end_sec || dvr.duration_s) || 0;
      if (!state.isInPast) state.currentOffsetSec = state.windowEndSec;
      updateUiControls();
      return;
    }

    state.startedAt = null;
    state.dvrFilename = null;
    if (state.isInPast) jumpToLive();
    if (data.is_seekable && Number(data.media_duration_s) > 0) {
      state.mode = 'video_seek';
      state.durationSec = Number(data.media_duration_s);
      if (!state.isScrubbing && data.media_offset_sec != null) {
        state.currentOffsetSec = Number(data.media_offset_sec) || 0;
      }
      updateUiControls();
      return;
    }

    state.mode = 'hidden';
    updateUiControls();
  }

  function bindDom() {
    const slider = el('live-dvr-slider'), liveBtn = el('btn-live-dvr-jump-live'), vid = el('live-dvr-video');
    if (slider) {
      slider.addEventListener('pointerdown', () => { state.isScrubbing = true; });
      slider.addEventListener('pointerup', () => { state.isScrubbing = false; });
      slider.addEventListener('input', (e) => handleSliderInput(e.target.value));
      slider.addEventListener('change', () => { state.isScrubbing = false; });
    }
    if (liveBtn) liveBtn.addEventListener('click', () => jumpToLive());
    el('btn-live-dvr-pause')?.addEventListener?.('click', () => togglePause());
    el('btn-live-dvr-open-studio')?.addEventListener?.('click', () => openInStudio());
    if (vid) {
      vid.addEventListener('pause', () => { if (state.isInPast) { state.isPaused = true; updateExtraControls(); } });
      vid.addEventListener('play', () => { if (state.isInPast) { state.isPaused = false; updateExtraControls(); } });
      vid.addEventListener('timeupdate', () => {
        if (state.mode === 'dvr_timeshift' && state.isInPast && !state.isScrubbing) {
          state.currentOffsetSec = state.windowStartSec + (Number(vid.currentTime) || 0);
          updateUiControls();
        }
      });
    }
  }

  function hookTelemetryGateway() {
    const gw = global.TelemetryGateway;
    if (gw && typeof gw.updateKpiDisplays === 'function' && !gw.__dvrHooked) {
      const orig = gw.updateKpiDisplays;
      gw.updateKpiDisplays = function wrappedUpdateKpiDisplays(data, ...rest) {
        onTelemetry(data);
        return orig.call(this, data, ...rest);
      };
      gw.__dvrHooked = true;
    }
  }

  function init() {
    if (state.initialized) return;
    state.initialized = true;
    bindDom();
    hookTelemetryGateway();
    updateUiControls();
  }

  function getState() {
    return { ...state, player: undefined };
  }

  const api = {
    init, onTelemetry, handleSliderInput, seekLiveVideo, resetForCamera,
    enterDvrTimeshift, jumpToLive, togglePause, openInStudio, getState,
  };
  if (typeof window !== 'undefined') window.LiveDvrScrubber = api;
  global.LiveDvrScrubber = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }
})(typeof window !== 'undefined' ? window : globalThis);

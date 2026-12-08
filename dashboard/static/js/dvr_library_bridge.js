/**
 * dvr_library_bridge.js
 * Integrates active rolling CMAF/fMP4 DVR recordings into #videos without
 * adding any lines to video_library.js (<= 471L) and using a 2-line hook in
 * video_scrubber.js (< 340L).
 */
(function initDvrLibraryBridge(global) {
  'use strict';

  let activePlayer = null;
  let activeUrl = '';
  let activeFilename = '';
  let activeCameraId = '';
  let activeDvrId = '';
  let activeVideoEl = null;
  let activeDurationSec = 0;
  let manifestPollTimer = null;
  let initialized = false;

  const scheduleTimeout = (fn, ms) => (typeof global.setTimeout === 'function' ? global.setTimeout(fn, ms) : null);
  const cancelTimeout = (id) => {
    if (id != null && typeof global.clearTimeout === 'function') global.clearTimeout(id);
  };

  function isDvrSource(url, options = {}) {
    if (options && (options.isRecording || options.dvrId || options.dvrPlaylistUrl)) {
      return true;
    }
    const str = String(url || '');
    return str.includes('/api/dvr/') || /\.m3u8(\?|$)/i.test(str);
  }

  function isActiveRecordingFile(filename) {
    if (!filename) return false;
    const filterMeta = global.VideoLibraryFilters?.resolveFileMetadata?.(filename);
    if (filterMeta && filterMeta.is_recording) return true;
    const libMeta = global.VideoLibrary?.getVideoMeta?.(filename);
    if (libMeta && libMeta.is_recording) return true;
    return Boolean(activePlayer && activeFilename && activeFilename === filename);
  }

  function stopManifestPoll() {
    cancelTimeout(manifestPollTimer);
    manifestPollTimer = null;
  }

  function releaseTimelineFallback(videoEl, dur) {
    if (!videoEl || !(dur > 0)) return;
    activeDurationSec = dur;
    videoEl.__dvrDurationSec = dur;
    if (typeof document !== 'undefined' && global.ScrubberPlaybackState?.updateTimelineUI) {
      global.ScrubberPlaybackState.updateTimelineUI(
        videoEl,
        document.getElementById('scrubber-timeline-slider'),
        document.getElementById('scrubber-time-display'),
        { fallbackState: null, useFallbackOnly: false },
      );
    }
    if (typeof videoEl.dispatchEvent === 'function') {
      try {
        videoEl.dispatchEvent(typeof Event === 'function' ? new Event('durationchange') : { type: 'durationchange' });
      } catch (err) {
        console.debug('[DvrLibraryBridge] durationchange dispatch skipped:', err);
      }
    }
  }

  function resolveDvrId(playlistUrl, options = {}) {
    if (options?.dvrId || options?.dvr_id) return String(options.dvrId || options.dvr_id);
    const match = String(playlistUrl || '').match(/\/api\/dvr\/([^/?#]+)\//);
    return match ? decodeURIComponent(match[1]) : '';
  }

  async function pollLiveManifest(dvrId) {
    if (!dvrId || activeDvrId !== dvrId || !activePlayer || typeof global.fetch !== 'function') return;
    try {
      const resp = await global.fetch(`/api/dvr/${encodeURIComponent(dvrId)}/manifest`, { cache: 'no-store' });
      if (resp && resp.ok) {
        const data = await resp.json().catch(() => null);
        const dur = Number(data?.total_duration_sec ?? data?.duration_sec ?? 0);
        if (dur > 0 && activeVideoEl) releaseTimelineFallback(activeVideoEl, dur);
      }
    } catch (err) {
      console.debug('[DvrLibraryBridge] manifest poll skipped:', err);
    }
    if (activeDvrId === dvrId && activePlayer) {
      manifestPollTimer = scheduleTimeout(() => { pollLiveManifest(dvrId); }, 4000);
    }
  }

  function detach() {
    stopManifestPoll();
    if (activePlayer) {
      activePlayer.detach();
      activePlayer = null;
      global.ScrubberPlaybackState?.setBaseEpoch?.(null);
    }
    if (activeVideoEl) {
      activeVideoEl.__dvrDurationSec = 0;
      activeVideoEl = null;
    }
    activeUrl = '';
    activeFilename = '';
    activeCameraId = '';
    activeDvrId = '';
    activeDurationSec = 0;
  }

  function loadSource(videoEl, url, filename, options = {}) {
    if (!videoEl || !isDvrSource(url, options)) {
      detach();
      return false;
    }
    const playlistUrl = (options && options.dvrPlaylistUrl) || url;
    if (!global.DvrMsePlayer || typeof global.DvrMsePlayer.create !== 'function') {
      detach();
      return false;
    }
    detach();
    activeVideoEl = videoEl;
    activeFilename = String(filename || '');
    activeCameraId = String(options?.cameraId || options?.camera_id || '');
    activeDvrId = resolveDvrId(playlistUrl, options);
    activePlayer = global.DvrMsePlayer.create(videoEl, {
      pollIntervalMs: 2000,
      onPlaylistUpdate: (parsed) => {
        const dur = Number(parsed?.totalDurationSec) || 0;
        if (dur > 0) releaseTimelineFallback(videoEl, dur);
        if (typeof options.onPlaylistUpdate === 'function') options.onPlaylistUpdate(parsed);
      },
    });
    const result = activePlayer.attach(playlistUrl);
    if (!result || !result.ok) {
      detach();
      return false;
    }
    activeUrl = playlistUrl;
    if (options?.startedAt != null || options?.recordedAt != null) {
      global.ScrubberPlaybackState?.setBaseEpoch?.(options.startedAt ?? options.recordedAt);
    }
    if (activeDvrId) {
      manifestPollTimer = scheduleTimeout(() => { pollLiveManifest(activeDvrId); }, 4000);
    }
    return true;
  }

  function enhanceVideoCardHtml(html, file) {
    if (!file || (!file.is_recording && !file.dvr_id)) return html;
    let raw = String(html || '');
    if (file.is_recording) {
      raw = raw.replace(
        /(<button[^>]*class="[^"]*btn-del-video[^"]*"[^>]*)(>)/i,
        (m, open, close) => (open.includes('disabled') ? m : `${open} disabled title="Disabled while live DVR recording is active"${close}`),
      );
    }
    if (raw.includes('dvr-rec-badge')) return raw;
    const badge = '<span class="dvr-rec-badge" title="Active rolling DVR recording — instant playback enabled">● REC / DVR</span>';
    if (raw.includes('video-file-meta')) {
      return raw.replace(/(<div class="video-file-meta"[^>]*>)/, `$1${badge} `);
    }
    return `${badge}${raw}`;
  }

  function wrapVideoLibrary() {
    const lib = global.VideoLibrary;
    if (!lib || typeof lib.renderVideoFileCard !== 'function' || lib.__dvrBridgeWrapped) return;
    const origRender = lib.renderVideoFileCard;
    lib.renderVideoFileCard = function wrappedRenderVideoFileCard(file, activeFilenameArg, ...rest) {
      const html = origRender.call(this, file, activeFilenameArg, ...rest);
      return enhanceVideoCardHtml(html, file);
    };
    lib.__dvrBridgeWrapped = true;
  }

  function wrapScrubberOverlay() {
    const overlay = global.ScrubberOverlay;
    if (!overlay || typeof overlay.loadDetections !== 'function' || overlay.__dvrDetectionsWrapped) return;
    const origLoad = overlay.loadDetections;
    overlay.loadDetections = function wrappedLoadDetections(filename, ...rest) {
      if (isActiveRecordingFile(filename)) return Promise.resolve(null);
      return origLoad.call(this, filename, ...rest);
    };
    overlay.__dvrDetectionsWrapped = true;
  }

  function refreshDvrOnReturn() {
    if (typeof global.VideoScrubber?.loadVideosList === 'function') {
      global.VideoScrubber.loadVideosList({ force: true });
    } else if (typeof global.loadVideosList === 'function') {
      global.loadVideosList({ force: true });
    }
  }

  function init() {
    if (initialized) return;
    initialized = true;
    wrapVideoLibrary();
    wrapScrubberOverlay();
    if (typeof global.addEventListener === 'function') {
      global.addEventListener('video-recording-completed', () => refreshDvrOnReturn());
      global.addEventListener('tab-changed', (ev) => {
        const tab = ev?.detail?.tabId || ev?.detail?.tab || '';
        if (tab === 'tab-videos' || tab === 'videos') refreshDvrOnReturn();
      });
    }
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible' && activePlayer) refreshDvrOnReturn();
      });
    }
  }

  function getActiveState() {
    return {
      activeUrl,
      activeFilename,
      activeCameraId,
      activeDurationSec,
      playerState: activePlayer ? activePlayer.getState() : null,
    };
  }

  const api = {
    init,
    isDvrSource,
    isActiveRecordingFile,
    loadSource,
    detach,
    enhanceVideoCardHtml,
    refreshDvrOnReturn,
    getActiveState,
  };
  if (typeof window !== 'undefined') window.DvrLibraryBridge = api;
  global.DvrLibraryBridge = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

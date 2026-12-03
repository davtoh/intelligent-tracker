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
  let initialized = false;

  function isDvrSource(url, options = {}) {
    if (options && (options.isRecording || options.dvrId || options.dvrPlaylistUrl)) {
      return true;
    }
    const str = String(url || '');
    return str.includes('/api/dvr/') || /\.m3u8(\?|$)/i.test(str);
  }

  function detach() {
    if (activePlayer) {
      activePlayer.detach();
      activePlayer = null;
    }
    activeUrl = '';
  }

  function loadSource(videoEl, url, _filename, options = {}) {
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
    activePlayer = global.DvrMsePlayer.create(videoEl, {
      pollIntervalMs: 2000,
    });
    const result = activePlayer.attach(playlistUrl);
    if (!result || !result.ok) {
      detach();
      return false;
    }
    activeUrl = playlistUrl;
    return true;
  }

  function enhanceVideoCardHtml(html, file) {
    if (!file || (!file.is_recording && !file.dvr_id)) return html;
    const raw = String(html || '');
    if (raw.includes('dvr-rec-badge')) return raw;
    const badge = '<span class="dvr-rec-badge" title="Active rolling DVR recording — instant playback enabled">● REC / DVR</span>';
    if (raw.includes('video-file-meta')) {
      return raw.replace(
        /(<div class="video-file-meta"[^>]*>)/,
        `$1${badge} `,
      );
    }
    return `${badge}${raw}`;
  }

  function wrapVideoLibrary() {
    const lib = global.VideoLibrary;
    if (!lib || typeof lib.renderVideoFileCard !== 'function' || lib.__dvrBridgeWrapped) {
      return;
    }
    const origRender = lib.renderVideoFileCard;
    lib.renderVideoFileCard = function wrappedRenderVideoFileCard(file, activeFilename, ...rest) {
      const html = origRender.call(this, file, activeFilename, ...rest);
      return enhanceVideoCardHtml(html, file);
    };
    lib.__dvrBridgeWrapped = true;
  }

  function init() {
    if (initialized) return;
    initialized = true;
    wrapVideoLibrary();
    if (typeof global.addEventListener === 'function') {
      global.addEventListener('video-recording-completed', () => {
        if (typeof global.loadVideosList === 'function') {
          global.loadVideosList();
        }
      });
    }
  }

  function getActiveState() {
    return {
      activeUrl,
      playerState: activePlayer ? activePlayer.getState() : null,
    };
  }

  const api = {
    init,
    isDvrSource,
    loadSource,
    detach,
    enhanceVideoCardHtml,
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

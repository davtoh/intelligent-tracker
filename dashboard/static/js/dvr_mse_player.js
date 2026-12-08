/**
 * dvr_mse_player.js
 * Zero-CDN CMAF/fMP4 MediaSource Extensions (MSE) playlist player.
 * Parses HLS fMP4 playlists (index.m3u8 + init.mp4 + seg_XXXXXX.m4s),
 * supports instant past-segment seeking, live-window polling, and native HLS fallback.
 */
(function initDvrMsePlayerModule(global) {
  'use strict';

  const CODEC_CANDIDATES = [
    'video/mp4; codecs="avc1.42E01E"',
    'video/mp4; codecs="avc1.4D401E"',
    'video/mp4; codecs="avc1.64001F"',
  ];

  function resolveUrl(baseUrl, relPath) {
    if (!relPath) return '';
    if (/^https?:\/\//i.test(relPath) || relPath.startsWith('/')) return relPath;
    const cleanBase = String(baseUrl || '').split('?')[0];
    const slashIdx = cleanBase.lastIndexOf('/');
    const prefix = slashIdx >= 0 ? cleanBase.slice(0, slashIdx + 1) : '/';
    return `${prefix}${relPath}`;
  }

  function parseM3u8(text, baseUrl) {
    const lines = String(text || '').split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    let initUri = null;
    let mediaSequence = 0;
    let targetDuration = 2;
    let ended = false;
    let pendingDur = null;
    let cursorSec = 0;
    const segments = [];

    for (const line of lines) {
      if (line.startsWith('#EXT-X-MEDIA-SEQUENCE:')) {
        mediaSequence = parseInt(line.split(':')[1], 10) || 0;
      } else if (line.startsWith('#EXT-X-TARGETDURATION:')) {
        targetDuration = parseFloat(line.split(':')[1]) || 2;
      } else if (line.startsWith('#EXT-X-MAP:')) {
        const match = line.match(/URI="([^"]+)"/);
        if (match) initUri = resolveUrl(baseUrl, match[1]);
      } else if (line.startsWith('#EXTINF:')) {
        pendingDur = parseFloat(line.slice(8).split(',')[0]) || targetDuration;
      } else if (line === '#EXT-X-ENDLIST') {
        ended = true;
      } else if (!line.startsWith('#')) {
        const durationSec = pendingDur != null ? pendingDur : targetDuration;
        segments.push({
          uri: resolveUrl(baseUrl, line),
          name: line,
          startSec: cursorSec,
          endSec: cursorSec + durationSec,
          durationSec,
        });
        cursorSec += durationSec;
        pendingDur = null;
      }
    }
    return {
      initUri,
      mediaSequence,
      targetDuration,
      ended,
      totalDurationSec: cursorSec,
      segments,
    };
  }

  function pickSupportedMime() {
    const MS = global.MediaSource;
    if (!MS || typeof MS.isTypeSupported !== 'function') return null;
    for (const mime of CODEC_CANDIDATES) {
      if (MS.isTypeSupported(mime)) return mime;
    }
    return null;
  }

  function isMseSupported() {
    return Boolean(pickSupportedMime());
  }

  function isNativeHlsSupported(videoEl) {
    if (!videoEl || typeof videoEl.canPlayType !== 'function') return false;
    return Boolean(videoEl.canPlayType('application/vnd.apple.mpegurl'));
  }

  function create(videoEl, options = {}) {
    const pollIntervalMs = Math.max(500, Number(options.pollIntervalMs) || 2000);
    const onPlaylistUpdate = typeof options.onPlaylistUpdate === 'function' ? options.onPlaylistUpdate : null;
    const onError = typeof options.onError === 'function' ? options.onError : null;
    const scheduleTimeout = (fn, ms) => global.setTimeout(fn, ms);
    const cancelTimeout = (id) => global.clearTimeout(id);

    const state = {
      playlistUrl: '',
      mode: 'idle',
      mediaSource: null,
      sourceBuffer: null,
      objectUrl: null,
      initLoaded: false,
      appendedUris: new Set(),
      appendQueue: [],
      isAppending: false,
      segments: [],
      totalDurationSec: 0,
      ended: false,
      pollTimer: null,
      attached: false,
      generation: 0,
    };

    function clearPollTimer() {
      if (state.pollTimer != null) {
        cancelTimeout(state.pollTimer);
        state.pollTimer = null;
      }
    }

    function detach() {
      state.generation += 1;
      state.attached = false;
      clearPollTimer();
      state.appendQueue = [];
      state.isAppending = false;
      state.appendedUris.clear();
      state.initLoaded = false;
      state.segments = [];
      state.totalDurationSec = 0;
      state.ended = false;
      state.mode = 'idle';
      state.playlistUrl = '';
      if (state.objectUrl && global.URL && typeof global.URL.revokeObjectURL === 'function') {
        try { global.URL.revokeObjectURL(state.objectUrl); } catch (_e) { /* ignore */ }
      }
      state.objectUrl = null;
      state.sourceBuffer = null;
      state.mediaSource = null;
    }

    function flushAppendQueue() {
      const sb = state.sourceBuffer;
      if (!sb || state.isAppending || sb.updating || state.appendQueue.length === 0) return;
      const nextBuf = state.appendQueue.shift();
      state.isAppending = true;
      try {
        sb.appendBuffer(nextBuf);
      } catch (err) {
        state.isAppending = false;
        if (onError) onError(err);
      }
    }

    function enqueueBuffer(arrayBuf) {
      if (!arrayBuf || !state.attached) return;
      state.appendQueue.push(arrayBuf);
      flushAppendQueue();
    }

    async function fetchArrayBuffer(url) {
      const resp = await global.fetch(url, { cache: 'no-store' });
      if (!resp || !resp.ok) {
        throw new Error(`DVR fetch failed (${resp ? resp.status : 'network'}): ${url}`);
      }
      return resp.arrayBuffer();
    }

    async function appendNewSegments(parsed, gen) {
      if (parsed.initUri && !state.initLoaded) {
        const initBuf = await fetchArrayBuffer(parsed.initUri);
        if (gen !== state.generation || !state.attached) return;
        state.initLoaded = true;
        enqueueBuffer(initBuf);
      }
      for (const seg of parsed.segments) {
        if (gen !== state.generation || !state.attached) return;
        if (state.appendedUris.has(seg.uri)) continue;
        state.appendedUris.add(seg.uri);
        const segBuf = await fetchArrayBuffer(seg.uri);
        if (gen !== state.generation || !state.attached) return;
        enqueueBuffer(segBuf);
      }
    }

    function syncMediaDuration() {
      const ms = state.mediaSource;
      if (!ms || ms.readyState !== 'open' || state.sourceBuffer?.updating) return;
      if (Number.isFinite(state.totalDurationSec) && state.totalDurationSec > 0) {
        try { ms.duration = state.totalDurationSec; } catch (err) { console.debug('[DvrMsePlayer] duration sync skipped:', err); }
      }
      if (state.ended && state.appendQueue.length === 0) {
        try { ms.endOfStream(); } catch (err) { console.debug('[DvrMsePlayer] endOfStream skipped:', err); }
      }
    }

    async function pollPlaylist() {
      if (!state.attached || !state.playlistUrl) return null;
      const gen = state.generation;
      try {
        const resp = await global.fetch(state.playlistUrl, { cache: 'no-store' });
        if (!resp || !resp.ok) {
          const err = new Error(`Playlist HTTP ${resp ? resp.status : 'network'}`);
          err.status = resp ? resp.status : 0;
          throw err;
        }
        state.consecutiveErrors = 0;
        const text = await resp.text();
        if (gen !== state.generation || !state.attached) return null;
        const parsed = parseM3u8(text, state.playlistUrl);
        state.segments = parsed.segments;
        state.totalDurationSec = parsed.totalDurationSec;
        state.ended = parsed.ended;

        if (state.mode === 'mse' && state.sourceBuffer) {
          await appendNewSegments(parsed, gen);
          syncMediaDuration();
        }
        if (onPlaylistUpdate) onPlaylistUpdate(parsed);
        if (state.attached && !parsed.ended) {
          clearPollTimer();
          state.pollTimer = scheduleTimeout(() => { pollPlaylist(); }, pollIntervalMs);
        }
        return parsed;
      } catch (err) {
        state.consecutiveErrors = (state.consecutiveErrors || 0) + 1;
        const isEarly404 = Boolean(err && Number(err.status) === 404);
        const retryDelayMs = isEarly404
          ? Math.min(pollIntervalMs * Math.pow(2, Math.min(state.consecutiveErrors - 1, 4)), 15000)
          : pollIntervalMs;
        if (onError) onError(err, { status: err?.status || 0, attempt: state.consecutiveErrors, retryDelayMs });
        if (state.attached) {
          clearPollTimer();
          state.pollTimer = scheduleTimeout(() => { pollPlaylist(); }, retryDelayMs);
        }
        return null;
      }
    }

    function setupMse(mime, gen) {
      const ms = new global.MediaSource();
      state.mediaSource = ms;
      state.mode = 'mse';
      ms.addEventListener('sourceopen', () => {
        if (gen !== state.generation || !state.attached) return;
        try {
          const sb = ms.addSourceBuffer(mime);
          if ('mode' in sb) sb.mode = 'sequence';
          state.sourceBuffer = sb;
          sb.addEventListener('updateend', () => {
            state.isAppending = false;
            if (!sb.updating) syncMediaDuration();
            flushAppendQueue();
            if (!state.isAppending && !sb.updating && state.appendQueue.length === 0) syncMediaDuration();
          });
          pollPlaylist();
        } catch (err) {
          if (onError) onError(err);
        }
      });
      if (global.URL && typeof global.URL.createObjectURL === 'function') {
        state.objectUrl = global.URL.createObjectURL(ms);
        videoEl.src = state.objectUrl;
      }
    }

    function attach(playlistUrl, attachOpts = {}) {
      detach();
      if (!videoEl || !playlistUrl) return { ok: false, mode: 'idle' };
      state.playlistUrl = playlistUrl;
      state.attached = true;
      const gen = state.generation;
      const mime = pickSupportedMime();

      if (mime) {
        setupMse(mime, gen);
      } else if (isNativeHlsSupported(videoEl)) {
        state.mode = 'native_hls';
        videoEl.src = playlistUrl;
        if (typeof videoEl.load === 'function') videoEl.load();
        pollPlaylist();
      } else {
        state.mode = 'unsupported';
        if (onError) onError(new Error('Browser lacks MSE fMP4 and native HLS support'));
        return { ok: false, mode: 'unsupported' };
      }

      if (attachOpts.initialOffsetSec != null && Number.isFinite(attachOpts.initialOffsetSec)) {
        seekTo(attachOpts.initialOffsetSec);
      }
      return { ok: true, mode: state.mode };
    }

    function seekTo(offsetSec) {
      if (!videoEl) return 0;
      const maxDur = state.totalDurationSec > 0
        ? state.totalDurationSec
        : (Number.isFinite(videoEl.duration) ? videoEl.duration : 0);
      const clamped = Math.max(0, maxDur > 0 ? Math.min(Number(offsetSec) || 0, maxDur) : Number(offsetSec) || 0);
      try {
        videoEl.currentTime = clamped;
      } catch (_e) { /* ignore seek before metadata */ }
      return clamped;
    }

    function jumpToLive() {
      const target = Math.max(0, state.totalDurationSec - 0.5);
      return seekTo(target);
    }

    function getState() {
      return {
        attached: state.attached,
        mode: state.mode,
        playlistUrl: state.playlistUrl,
        segmentCount: state.segments.length,
        totalDurationSec: state.totalDurationSec,
        ended: state.ended,
        initLoaded: state.initLoaded,
      };
    }

    return { attach, detach, seekTo, jumpToLive, pollPlaylist, getState };
  }

  const api = {
    create,
    parseM3u8,
    pickSupportedMime,
    isMseSupported,
    isNativeHlsSupported,
  };
  if (typeof window !== 'undefined') window.DvrMsePlayer = api;
  global.DvrMsePlayer = api;
})(typeof window !== 'undefined' ? window : globalThis);

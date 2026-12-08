/**
 * Intelligent Tracker - Video Library Filters, Grouping & Sorting (OBS-128).
 * Wraps VideoLibrary.renderVideoFileCard & ScrubberLibraryBridge.loadVideosList
 * without modifying near-cap video_library.js or scrubber_library_bridge.js.
 */
(function initVideoLibraryFilters(global) {
  'use strict';

  const DEFAULT_STATE = Object.freeze({
    search: '',
    source: 'all',
    camera: 'all',
    date: '',
    groupBy: 'transcode_root',
    sortBy: 'newest',
  });

  let state = { ...DEFAULT_STATE };
  let allFiles = [];
  let lastContext = null;
  let controlsBound = false;

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function resolveTranscodeRoot(file) {
    if (file?.transcode_root) return String(file.transcode_root);
    const name = String(file?.filename || '').trim().split('/').pop() || '';
    return name.replace(/_h264(\.[^.]+)$/i, '$1').replace(/\.[^.]+$/, '');
  }

  function resolveEntryEpoch(file) {
    const raw = file?.recorded_at ?? file?.modified ?? 0;
    const num = Number(raw);
    return Number.isFinite(num) && num > 0 ? num : 0;
  }

  function formatLocalDateKey(epochSec) {
    const num = Number(epochSec);
    if (!Number.isFinite(num) || num <= 0) return '';
    const d = new Date(num * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  function filterVideos(files, filterState = state) {
    if (!Array.isArray(files)) return [];
    const q = String(filterState.search || '').trim().toLowerCase();
    const src = filterState.source || 'all';
    const cam = filterState.camera || 'all';
    const dateKey = String(filterState.date || '').trim();
    return files.filter((file) => {
      if (!file || typeof file !== 'object') return false;
      const entrySrc = file.source_type || (file.is_recording ? 'live_capture' : 'uploaded');
      if (src !== 'all' && entrySrc !== src) return false;
      if (cam !== 'all' && String(file.camera_id || '') !== cam) return false;
      if (dateKey && formatLocalDateKey(resolveEntryEpoch(file)) !== dateKey) return false;
      if (q) {
        const hay = `${file.filename || ''} ${file.camera_id || ''} ${resolveTranscodeRoot(file)}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function sortVideos(files, sortBy = state.sortBy) {
    if (!Array.isArray(files)) return [];
    const copy = files.slice();
    copy.sort((a, b) => {
      const aRec = Boolean(a?.is_recording);
      const bRec = Boolean(b?.is_recording);
      if (aRec !== bRec) return aRec ? -1 : 1;
      if (sortBy === 'oldest') return resolveEntryEpoch(a) - resolveEntryEpoch(b);
      if (sortBy === 'name_asc') return String(a?.filename || '').localeCompare(String(b?.filename || ''));
      if (sortBy === 'size_desc') return (Number(b?.size_bytes) || 0) - (Number(a?.size_bytes) || 0);
      if (sortBy === 'duration_desc') return (Number(b?.duration) || 0) - (Number(a?.duration) || 0);
      const diff = resolveEntryEpoch(b) - resolveEntryEpoch(a);
      return diff !== 0 ? diff : String(a?.filename || '').localeCompare(String(b?.filename || ''));
    });
    return copy;
  }

  function groupVideos(files, groupBy = state.groupBy) {
    const list = Array.isArray(files) ? files : [];
    if (groupBy === 'none' || list.length === 0) {
      return [{ key: 'all', label: null, items: list, collapsible: false }];
    }
    const buckets = new Map();
    list.forEach((file) => {
      let key = '';
      let label = null;
      if (groupBy === 'camera') {
        const cam = file.camera_id ? String(file.camera_id) : '';
        key = cam ? `cam:${cam}` : 'uploaded';
        label = cam ? `📹 ${cam}` : '📤 Uploaded';
      } else if (groupBy === 'date') {
        const dKey = formatLocalDateKey(resolveEntryEpoch(file));
        key = dKey || 'unknown';
        label = dKey ? `📅 ${dKey}` : '📅 Unknown Date';
      } else {
        const root = resolveTranscodeRoot(file) || String(file.filename || 'clip');
        key = `root:${root}`;
        label = `🎞️ ${root}`;
      }
      if (!buckets.has(key)) buckets.set(key, { key, label, items: [] });
      buckets.get(key).items.push(file);
    });
    return Array.from(buckets.values()).map((grp) => ({
      ...grp,
      collapsible: groupBy === 'transcode_root' ? grp.items.length >= 2 : true,
    }));
  }

  function buildMetaBadgesHtml(file) {
    if (!file || typeof file !== 'object') return '';
    const badges = [];
    if (file.source_type === 'live_capture' && !file.is_recording) {
      badges.push('<span class="video-meta-badge video-meta-badge-live" title="Recorded from live camera">🔴 Live</span>');
    }
    if (file.camera_id) {
      badges.push(`<span class="video-meta-badge video-meta-badge-cam" title="Source camera">${escapeHtml(file.camera_id)}</span>`);
    }
    if (file.has_analytics) {
      const count = Number(file.run_count) > 1 ? ` (${Number(file.run_count)})` : '';
      badges.push(`<span class="video-meta-badge video-meta-badge-indexed" title="Has indexed analytics runs">⚡ Indexed${count}</span>`);
    }
    return badges.length ? `<div class="video-meta-badges">${badges.join('')}</div>` : '';
  }

  function enhanceCardMetadataHtml(html, file) {
    const badgesHtml = buildMetaBadgesHtml(file);
    if (!badgesHtml) return html;
    const raw = String(html || '');
    if (raw.includes('video-meta-badges')) return raw;
    const marker = '<div class="video-file-actions">';
    const idx = raw.indexOf(marker);
    if (idx !== -1) {
      return `${raw.slice(0, idx)}${badgesHtml}${raw.slice(idx)}`;
    }
    return `${raw}${badgesHtml}`;
  }

  function hasActiveFilters() {
    return Boolean(
      state.search.trim()
      || state.source !== DEFAULT_STATE.source
      || state.camera !== DEFAULT_STATE.camera
      || state.date
      || state.groupBy !== DEFAULT_STATE.groupBy
      || state.sortBy !== DEFAULT_STATE.sortBy
    );
  }

  function syncControlElements() {
    if (typeof document === 'undefined') return;
    const map = {
      'video-filter-search': state.search,
      'video-filter-source': state.source,
      'video-filter-camera': state.camera,
      'video-filter-date': state.date,
      'video-group-by': state.groupBy,
      'video-sort-by': state.sortBy,
    };
    Object.entries(map).forEach(([id, val]) => {
      const el = document.getElementById(id);
      if (el && el.value !== val) el.value = val;
    });
    const resetBtn = document.getElementById('btn-video-filters-reset');
    if (resetBtn) resetBtn.hidden = !hasActiveFilters();
  }

  function populateCameraSelect(files) {
    if (typeof document === 'undefined') return;
    const select = document.getElementById('video-filter-camera');
    if (!select) return;
    const cams = Array.from(new Set(
      (files || []).map((f) => f?.camera_id).filter(Boolean).map(String)
    )).sort((a, b) => a.localeCompare(b));
    const prev = state.camera;
    select.innerHTML = '<option value="all">All Cameras</option>'
      + cams.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
    if (prev !== 'all' && cams.includes(prev)) {
      select.value = prev;
    } else {
      state.camera = 'all';
      select.value = 'all';
    }
  }

  function renderGroupHtml(group, activeFilename) {
    const cardsHtml = group.items
      .map((file) => global.VideoLibrary?.renderVideoFileCard?.(file, activeFilename) || '')
      .join('');
    if (!group.collapsible || !group.label) return cardsHtml;
    const title = escapeHtml(`${group.label} (${group.items.length})`);
    return `<details class="video-group-section" open><summary class="video-group-summary">${title}</summary><div class="video-group-items">${cardsHtml}</div></details>`;
  }

  function updateCountLabel(shown, total) {
    if (typeof document === 'undefined') return;
    const el = document.getElementById('video-library-count');
    if (!el) return;
    if (!total) { el.textContent = ''; return; }
    el.textContent = shown === total ? `${total}` : `${shown}/${total}`;
  }

  function applyCurrentFilters() {
    if (!lastContext?.videoFilesList) return [];
    const listEl = lastContext.videoFilesList;
    const filtered = sortVideos(filterVideos(allFiles, state), state.sortBy);
    updateCountLabel(filtered.length, allFiles.length);
    syncControlElements();
    if (allFiles.length === 0) return [];
    if (filtered.length === 0) {
      listEl.innerHTML = '<div class="empty-state">No recordings match the active filters.</div>';
      return [];
    }
    const activeFilename = lastContext.getCurrentFilename ? lastContext.getCurrentFilename() : null;
    const groups = groupVideos(filtered, state.groupBy);
    listEl.innerHTML = groups.map((g) => renderGroupHtml(g, activeFilename)).join('');
    global.ScrubberLibraryBridge?.bindVideoCardActions?.(listEl, {
      loadVideoIntoPlayer: lastContext.loadVideoIntoPlayer,
      reloadList: lastContext.reloadList,
    });
    global.VideoLibrary?.setActiveVideoCard?.(activeFilename);
    global.VideoJobClient?.updateSidebarCards?.();
    return filtered;
  }

  function setState(partial = {}) {
    state = { ...state, ...(partial || {}) };
    return applyCurrentFilters();
  }

  function reset() {
    state = { ...DEFAULT_STATE };
    return applyCurrentFilters();
  }

  function bindControls() {
    if (controlsBound || typeof document === 'undefined') return;
    const searchEl = document.getElementById('video-filter-search');
    const sourceEl = document.getElementById('video-filter-source');
    const cameraEl = document.getElementById('video-filter-camera');
    const dateEl = document.getElementById('video-filter-date');
    const groupEl = document.getElementById('video-group-by');
    const sortEl = document.getElementById('video-sort-by');
    const resetBtn = document.getElementById('btn-video-filters-reset');
    if (!searchEl && !sourceEl && !groupEl) return;
    controlsBound = true;
    searchEl?.addEventListener('input', (e) => setState({ search: e.target.value || '' }));
    sourceEl?.addEventListener('change', (e) => setState({ source: e.target.value || 'all' }));
    cameraEl?.addEventListener('change', (e) => setState({ camera: e.target.value || 'all' }));
    dateEl?.addEventListener('change', (e) => setState({ date: e.target.value || '' }));
    groupEl?.addEventListener('change', (e) => setState({ groupBy: e.target.value || 'transcode_root' }));
    sortEl?.addEventListener('change', (e) => setState({ sortBy: e.target.value || 'newest' }));
    resetBtn?.addEventListener('click', () => reset());
  }

  function wrapVideoLibrary() {
    const lib = global.VideoLibrary;
    if (!lib || typeof lib.renderVideoFileCard !== 'function' || lib.__libraryFiltersWrapped) return;
    const origRender = lib.renderVideoFileCard;
    lib.renderVideoFileCard = function wrappedRenderWithMeta(file, activeFilename, ...rest) {
      const html = origRender.call(this, file, activeFilename, ...rest);
      return enhanceCardMetadataHtml(html, file);
    };
    lib.__libraryFiltersWrapped = true;
  }

  function wrapLibraryBridge() {
    const bridge = global.ScrubberLibraryBridge;
    if (!bridge || typeof bridge.loadVideosList !== 'function' || bridge.__filtersWrapped) return;
    const origLoad = bridge.loadVideosList;
    bridge.loadVideosList = async function wrappedLoadVideosList(opts = {}) {
      const files = await origLoad.call(this, opts);
      allFiles = Array.isArray(files) ? files.slice() : [];
      lastContext = opts;
      populateCameraSelect(allFiles);
      applyCurrentFilters();
      return files;
    };
    bridge.__filtersWrapped = true;
  }

  function resolveFileMetadata(filename) {
    if (!filename) return null;
    const match = allFiles.find((f) => f && f.filename === filename);
    return match || global.VideoLibrary?.getVideoMeta?.(filename) || null;
  }

  function ensureTargetVisible(filename) {
    const meta = resolveFileMetadata(filename);
    if (!meta) return null;
    const visible = filterVideos(allFiles, state);
    if (!visible.some((f) => f && f.filename === filename)) reset();
    return meta;
  }

  let targetEventsBound = false;
  function bindTargetEvents() {
    if (targetEventsBound || typeof global.addEventListener !== 'function') return;
    targetEventsBound = true;
    const onRequest = (ev) => { ensureTargetVisible(ev?.detail?.filename); };
    global.addEventListener('video-select-request', onRequest, true);
    global.addEventListener('video-seek-request', onRequest, true);
  }

  function init() {
    wrapVideoLibrary();
    wrapLibraryBridge();
    bindControls();
    bindTargetEvents();
  }

  const api = {
    init, getState: () => ({ ...state }), setState, reset,
    resolveFileMetadata, ensureTargetVisible,
    resolveTranscodeRoot, resolveEntryEpoch, formatLocalDateKey,
    filterVideos, sortVideos, groupVideos, enhanceCardMetadataHtml,
    applyCurrentFilters, setAllFiles: (files, ctx) => {
      allFiles = Array.isArray(files) ? files.slice() : [];
      if (ctx) lastContext = ctx;
      populateCameraSelect(allFiles);
      return applyCurrentFilters();
    },
  };
  if (typeof window !== 'undefined') window.VideoLibraryFilters = api;
  global.VideoLibraryFilters = api;

  wrapVideoLibrary();
  wrapLibraryBridge();
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }
})(typeof window !== 'undefined' ? window : globalThis);

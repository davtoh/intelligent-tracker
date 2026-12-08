/**
 * live_dvr_layout.js
 * Manages #live DVR timeshift viewport layouts (PiP default, Single, Side-by-Side Split),
 * Live <-> Recording viewport swap, corner PiP preview toggle, Fullscreen resize sync,
 * and the "Canvas • RECORDING" HUD badge on #live-dvr-pane (OBS-115, OBS-116, OBS-118).
 */
(function initLiveDvrLayout(global) {
  'use strict';

  const VALID_MODES = ['single', 'pip', 'split'];
  const state = {
    mode: 'pip',
    primary: 'dvr',
    previewHidden: false,
    isInPast: false,
    hudSuffix: '',
    initialized: false,
  };

  function el(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function scheduleResizeSync() {
    const resize = () => {
      try {
        if (global.InteractiveCanvas?.syncSize) {
          global.InteractiveCanvas.syncSize(el('live-stream-img'), el('interactive-canvas'));
        } else {
          global.InteractiveCanvas?.resize?.();
        }
      } catch (_e) { /* ignore */ }
    };
    if (typeof global.requestAnimationFrame === 'function') {
      global.requestAnimationFrame(resize);
    } else {
      resize();
    }
  }

  function emitLayoutChanged() {
    if (typeof global.dispatchEvent !== 'function') return;
    const detail = getState();
    try {
      const ev = typeof CustomEvent === 'function'
        ? new CustomEvent('live-dvr-layout-changed', { detail })
        : { type: 'live-dvr-layout-changed', detail };
      global.dispatchEvent(ev);
    } catch (_e) { /* ignore */ }
  }

  function setAttr(node, name, val) {
    if (!node) return;
    if (typeof node.setAttribute === 'function') node.setAttribute(name, String(val));
    if (node.dataset) {
      const camel = name.replace(/^data-/, '').replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
      node.dataset[camel] = String(val);
    }
  }

  function clearAttr(node, name) {
    if (!node) return;
    if (typeof node.removeAttribute === 'function') node.removeAttribute(name);
    if (node.dataset) {
      const camel = name.replace(/^data-/, '').replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
      delete node.dataset[camel];
    }
  }

  function clearPaneInlinePos(node) {
    if (!node?.style) return;
    node.style.left = '';
    node.style.top = '';
    node.style.right = '';
    node.style.bottom = '';
  }

  function syncHudHubs() {
    const mgr = (typeof window !== 'undefined' && window.HudHubManager) || global.HudHubManager;
    const camId = (typeof window !== 'undefined' && window.App?.getActiveCameraId?.())
      || global.App?.getActiveCameraId?.()
      || el('active-camera-select')?.value
      || undefined;
    try { mgr?.syncDomHubs?.(camId); } catch (_e) { /* ignore */ }
  }

  function syncSwitcherControls() {
    const switcher = el('live-dvr-layout-switcher');
    if (switcher) switcher.hidden = !state.isInPast;
    if (typeof document !== 'undefined' && typeof document.querySelectorAll === 'function') {
      document.querySelectorAll('.live-dvr-mode-btn').forEach((btn) => {
        const btnMode = btn.getAttribute?.('data-dvr-mode') || btn.dataset?.dvrMode;
        const active = btnMode === state.mode;
        btn.classList?.toggle?.('active', active);
        btn.setAttribute?.('aria-pressed', String(active));
      });
    }
    const isPip = state.mode === 'pip';
    const swapBtn = el('btn-live-dvr-swap');
    const prevBtn = el('btn-live-dvr-preview-toggle');
    if (swapBtn) swapBtn.hidden = !isPip;
    if (prevBtn) {
      prevBtn.hidden = !isPip;
      prevBtn.setAttribute?.('aria-pressed', String(!state.previewHidden));
      prevBtn.textContent = state.previewHidden ? '👁 Show Live' : '👁 Preview';
    }
  }

  function syncHudBadge(dvrPaneVisible) {
    const badge = el('live-dvr-hud-badge');
    if (!badge) return;
    const isSmallDvrPip = state.mode === 'pip' && state.primary === 'live';
    const showBadge = Boolean(state.isInPast && dvrPaneVisible && !isSmallDvrPip);
    badge.hidden = !showBadge;
    const base = 'Canvas • RECORDING';
    badge.textContent = state.hudSuffix ? `${base} • ${state.hudSuffix}` : base;
  }

  function applyLiveOnlyLayout() {
    const wrapper = el('video-wrapper');
    const livePane = el('live-stream-pane');
    const dvrPane = el('live-dvr-pane');
    const liveImg = el('live-stream-img');
    const dvrVid = el('live-dvr-video');
    clearPaneInlinePos(livePane);
    clearPaneInlinePos(dvrPane);
    clearAttr(wrapper, 'data-dvr-layout');
    clearAttr(wrapper, 'data-dvr-primary');
    clearAttr(wrapper, 'data-dvr-preview-hidden');
    if (livePane) livePane.hidden = false;
    if (liveImg) liveImg.hidden = false;
    if (dvrPane) dvrPane.hidden = true;
    if (dvrVid) dvrVid.hidden = true;
    syncHudBadge(false);
    syncSwitcherControls();
    syncHudHubs();
    scheduleResizeSync();
    emitLayoutChanged();
  }

  function resolvePaneVisibility() {
    if (state.mode === 'single') return { showLive: false, showDvr: true };
    if (state.mode === 'split') return { showLive: true, showDvr: true };
    const showPreview = !state.previewHidden;
    return state.primary === 'live'
      ? { showLive: true, showDvr: showPreview }
      : { showLive: showPreview, showDvr: true };
  }

  function applyTimeshift(inPast, opts = {}) {
    if (opts && typeof opts.mode === 'string' && VALID_MODES.includes(opts.mode)) {
      state.mode = opts.mode;
    }
    state.isInPast = Boolean(inPast);
    if (!state.isInPast) {
      applyLiveOnlyLayout();
      return getState();
    }
    const wrapper = el('video-wrapper');
    const livePane = el('live-stream-pane');
    const dvrPane = el('live-dvr-pane');
    const liveImg = el('live-stream-img');
    const dvrVid = el('live-dvr-video');
    const vis = resolvePaneVisibility();
    clearPaneInlinePos(livePane);
    clearPaneInlinePos(dvrPane);
    setAttr(wrapper, 'data-dvr-layout', state.mode);
    setAttr(wrapper, 'data-dvr-primary', state.primary);
    setAttr(wrapper, 'data-dvr-preview-hidden', String(state.previewHidden));
    if (livePane) livePane.hidden = !vis.showLive;
    if (liveImg) liveImg.hidden = !vis.showLive;
    if (dvrPane) dvrPane.hidden = !vis.showDvr;
    if (dvrVid) dvrVid.hidden = !vis.showDvr;
    syncHudBadge(vis.showDvr);
    syncSwitcherControls();
    syncHudHubs();
    scheduleResizeSync();
    emitLayoutChanged();
    return getState();
  }

  function setMode(mode) {
    if (!VALID_MODES.includes(mode)) return getState();
    state.mode = mode;
    return applyTimeshift(state.isInPast);
  }

  function swapPrimary() {
    state.primary = state.primary === 'dvr' ? 'live' : 'dvr';
    if (state.mode !== 'pip') state.mode = 'pip';
    return applyTimeshift(state.isInPast);
  }

  function togglePreview(forceVisible) {
    state.previewHidden = typeof forceVisible === 'boolean' ? !forceVisible : !state.previewHidden;
    return applyTimeshift(state.isInPast);
  }

  function updateHudLabel(suffix) {
    state.hudSuffix = suffix ? String(suffix).trim() : '';
    const dvrPane = el('live-dvr-pane');
    syncHudBadge(Boolean(dvrPane && !dvrPane.hidden));
  }

  function bindEvents() {
    if (typeof document === 'undefined') return;
    document.querySelectorAll?.('.live-dvr-mode-btn')?.forEach((btn) => {
      btn.addEventListener?.('click', () => {
        const mode = btn.getAttribute?.('data-dvr-mode') || btn.dataset?.dvrMode;
        if (mode) setMode(mode);
      });
    });
    el('btn-live-dvr-swap')?.addEventListener?.('click', () => swapPrimary());
    el('btn-live-dvr-preview-toggle')?.addEventListener?.('click', () => togglePreview());
    document.addEventListener?.('fullscreenchange', () => scheduleResizeSync());
  }

  function init() {
    if (state.initialized) return;
    state.initialized = true;
    bindEvents();
    syncSwitcherControls();
  }

  function getState() {
    return { ...state };
  }

  const api = {
    init,
    applyTimeshift,
    setMode,
    swapPrimary,
    togglePreview,
    updateHudLabel,
    getState,
  };
  if (typeof window !== 'undefined') window.LiveDvrLayout = api;
  global.LiveDvrLayout = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

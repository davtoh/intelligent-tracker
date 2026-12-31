/**
 * Intelligent Tracker Web Dashboard - Main Coordinator & Hash Router.
 * Coordinates LivePlayer, InteractiveCanvas, TelemetryGateway, GalleryTimeline, and AnalyticsView.
 */

document.addEventListener('DOMContentLoaded', () => {
  'use strict';

  // Application State
  const state = {
    activeTab: 'tab-live',
    tracks: [],
    zones: [],
    tripwires: [],
    heatmap: null,
    sourceRes: null,
    hoveredTrack: null,
  };

  let activeCameraId = (() => { try { return window.localStorage?.getItem('it_focused_camera_id') || null; } catch (_) { return null; } })();
  let pendingLiveWsCamId = null;
  let activeLiveWsCamId = null;
  const videoImg = document.getElementById('live-stream-img');
  const canvas = document.getElementById('interactive-canvas');
  const ctx = canvas?.getContext('2d');
  const connStatusPill = document.getElementById('connection-status-pill');
  const connStatusText = document.getElementById('connection-status-text');
  const alertBadge = document.getElementById('header-alert-badge');

  function showToast(...args) {
    return window.AppUIHelpers?.showToast?.(...args);
  }
  window.showToast = window.showToast || showToast;

  function detachLiveStream() {
    window.LivePlayer?.detachLiveStream(videoImg);
  }

  function attachLiveStream(forceReconnect = false) {
    if (activeCameraId) window.LivePlayer?.attachLiveStream(videoImg, activeCameraId, forceReconnect);
  }

  // Tab Navigation & Hash Routing
  const navTabs = document.querySelectorAll('.nav-tab');
  const drawerTabs = document.querySelectorAll('.drawer-tab');
  const tabPanes = document.querySelectorAll('.tab-pane');

  function switchTab(targetTabId, updateHash = true, opts = {}) {
    const previousTab = state.activeTab;
    state.activeTab = targetTabId;

    navTabs.forEach(tab => {
      const isTarget = tab.getAttribute('data-tab') === targetTabId;
      tab.classList.toggle('active', isTarget);
      if (isTarget && tab.offsetParent !== null) {
        const wrapper = document.getElementById('nav-tabs-wrapper');
        if (wrapper && wrapper.scrollWidth > wrapper.clientWidth) {
          const wrapRect = wrapper.getBoundingClientRect();
          const tabRect = tab.getBoundingClientRect();
          const targetLeft = (tabRect.left - wrapRect.left) + wrapper.scrollLeft - (wrapper.clientWidth - tabRect.width) / 2;
          wrapper.scrollTo({ left: Math.max(0, targetLeft), behavior: 'smooth' });
          window.navTabsManager?.updateScrollButtons?.();
          setTimeout(() => window.navTabsManager?.updateScrollButtons?.(), 350);
        }
      }
    });

    if (window.scrollX !== 0) {
      window.scrollTo(0, window.scrollY);
    }

    drawerTabs.forEach(tab => {
      tab.classList.toggle('active', tab.getAttribute('data-tab') === targetTabId);
    });

    tabPanes.forEach(pane => {
      pane.classList.toggle('active', pane.id === targetTabId);
    });

    handleTabLifecycle(previousTab, targetTabId, opts);

    if (updateHash) {
      const cleanHash = '#' + targetTabId.replace('tab-', '');
      if (window.location.hash !== cleanHash) history.pushState(null, '', cleanHash);
    }
  }

  window.switchTab = switchTab;

  function handleTabLifecycle(previousTab, targetTabId, opts = {}) {
    if (previousTab === 'tab-videos' && targetTabId !== 'tab-videos') {
      window.VideoScrubber?.onTabLeave?.();
    } else if (previousTab === 'tab-live' && targetTabId !== 'tab-live') {
      detachLiveStream();
      window.GridTileOverlay?.stopAlertsPoll?.();
    }
    window.Studio?.syncStudioTabState?.(targetTabId === 'tab-studio');

    if (targetTabId === 'tab-live') {
      if (activeCameraId && (pendingLiveWsCamId === activeCameraId || activeLiveWsCamId !== activeCameraId)) {
        activeLiveWsCamId = activeCameraId;
        pendingLiveWsCamId = null;
        window.TelemetryGateway?.initWebSocket(activeCameraId, onTelemetryReceived, onWsStatusChange);
      }
      if (window.CameraGrid?.getGridMode?.() && window.CameraGrid.getGridMode() !== '1x1') window.GridTileOverlay?.startAlertsPoll?.();
      if (!window.LivePlayer?.isPaused()) attachLiveStream(false);
    } else if (targetTabId === 'tab-videos') {
      window.VideoScrubber?.loadVideosList();
      window.VideoScrubber?.onTabEnter?.();
    } else if (targetTabId === 'tab-gallery') {
      window.GalleryTimeline?.loadGallery();
    } else if (targetTabId === 'tab-timeline') {
      if (!opts.skipTimelineAutoLoad) {
        Promise.resolve(window.GalleryTimeline?.loadTimelineFilters?.()).then(() => {
          window.GalleryTimeline?.loadSightings?.();
        });
      }
    } else if (targetTabId === 'tab-analytics') {
      window.AnalyticsView?.initChart();
      window.LivePlayer?.attachHeatmapImage?.(document.getElementById('static-heatmap-img'));
    } else if (targetTabId === 'tab-alerts') {
      window.AnalyticsView?.loadAlerts();
    } else if (targetTabId === 'tab-studio') {
      const sSel = document.getElementById('studio-camera-select')?.value;
      const studioCam = (sSel && !sSel.startsWith('video:')) ? sSel : activeCameraId;
      if (studioCam && window.StudioMedia?.syncStudioCameraTelemetry) window.StudioMedia.syncStudioCameraTelemetry(studioCam);
      else if (studioCam) connectCameraTelemetry(studioCam);
      window.Studio?.renderBEV?.();
    } else if (targetTabId === 'tab-journey') { document.getElementById('journey-search-query')?.focus(); }
    else if (targetTabId === 'tab-review') { if (!opts.skipReviewAutoLoad) window.ReviewAndRSAC?.loadQueue('pending'); }
  }

  function handleHashRoute() {
    const parsed = window.AppNavigation?.parseHash?.(window.location.hash) || {
      route: (window.location.hash || '').replace('#', '').split('?')[0].trim().toLowerCase(),
      params: {},
    };
    const raw = parsed.route;
    if (!raw) return;
    const modalMap = {
      cameras: 'modal-camera-manager',
      enroll: 'modal-universal-enrollment',
      backup: 'modal-backup-manager',
      versions: 'modal-descriptor-versions',
    };
    if (modalMap[raw]) {
      if (raw === 'enroll' && window.UniversalEnrollment?.openModal) { window.UniversalEnrollment.openModal(); return; }
      if (raw === 'cameras' && window.CameraManager?.openModal) { window.CameraManager.openModal(); return; }
      const m = document.getElementById(modalMap[raw]);
      if (m) m.style.display = 'flex';
      return;
    }
    const tabId = raw.startsWith('tab-') ? raw : ('tab-' + raw);
    if (!document.getElementById(tabId)) return;
    const sourceRef = window.AppNavigation?.paramsToSourceRef?.(parsed.params || {}) || {};
    if (window.AppNavigation?.navigate) window.AppNavigation.navigate(tabId, sourceRef, { updateHash: false });
    else window.switchTab(tabId, false);
  }

  let _syncingCamera = false;
  function switchCamera(camId, opts) {
    if (!camId || (camId === activeCameraId && !opts?.force)) return;
    activeCameraId = camId;
    state.tracks = []; state.zones = []; state.tripwires = []; state.heatmap = null; window.LiveStallGuard?.resetForCamera?.(camId, { state, syncCanvas }); syncCanvas();
    if (window.AppUIHelpers?.clearTruncationState) window.AppUIHelpers.clearTruncationState(connStatusText);
    else window.TextTruncationManager?.clear?.(connStatusText);
    if (window.ActiveSourceContext) window.ActiveSourceContext.set({ kind: 'camera', cameraId: camId }, { silent: true }); else try { window.localStorage?.setItem('it_focused_camera_id', camId); } catch (err) { console.debug('localStorage focused camera write failed:', err); }
    const camSel = document.getElementById('active-camera-select');
    if (camSel && camSel.value !== camId) camSel.value = camId;
    const titleEl = document.getElementById('video-stream-title');
    if (titleEl && !titleEl.textContent.includes(`(${camId})`)) {
      titleEl.textContent = `Camera Feed: ${camId}`;
      titleEl.title = titleEl.textContent;
    }
    if (!_syncingCamera) {
      _syncingCamera = true;
      try { window.CameraManager?.focusCamera?.(camId); } finally { _syncingCamera = false; }
    }
    if (state.activeTab === 'tab-live') {
      activeLiveWsCamId = camId; pendingLiveWsCamId = null;
      window.TelemetryGateway?.initWebSocket(camId, onTelemetryReceived, onWsStatusChange);
      if (opts?.force) try { window.dispatchEvent?.(new CustomEvent('camera-rebound', { detail: { cameraId: camId } })); } catch (_e) { /* ignore */ }
      if (!window.LivePlayer?.isPaused?.()) attachLiveStream(true);
    } else {
      pendingLiveWsCamId = camId;
    }
  }

  function connectCameraTelemetry(camId) {
    if (!camId || activeLiveWsCamId === camId) return;
    activeLiveWsCamId = camId;
    pendingLiveWsCamId = null;
    window.TelemetryGateway?.initWebSocket(camId, onTelemetryReceived, onWsStatusChange);
  }

  function onTelemetryReceived(data) {
    if (data?.camera_id) { window.latestTelemetryByCamera = window.latestTelemetryByCamera || {}; window.latestTelemetryByCamera[data.camera_id] = data; }
    const sSel = document.getElementById('studio-camera-select')?.value;
    const studioCam = sSel && !sSel.startsWith('video:') ? sSel : null;
    const isStudioMatch = Boolean(state.activeTab === 'tab-studio' && studioCam && data?.camera_id === studioCam);
    const isLiveMatch = !data?.camera_id || !activeCameraId || data.camera_id === activeCameraId;
    if (!isLiveMatch && !isStudioMatch) return;
    window.latestTelemetry = data; window.LiveStallGuard?.onTelemetry?.(data, { state, syncCanvas });
    try { window.dispatchEvent?.(typeof CustomEvent === 'function' ? new CustomEvent('telemetry-updated', { detail: data }) : { type: 'telemetry-updated', detail: data }); } catch (_e) { /* ignore */ }
    if (!isLiveMatch) return;
    state.tracks = data.active_tracks || [];
    state.zones = data.zones || state.zones;
    state.tripwires = data.tripwires || state.tripwires;
    if (data.heatmap !== undefined) state.heatmap = data.heatmap;
    if ((typeof document !== 'undefined' && document.hidden) || state.activeTab !== 'tab-live') return;
    let totalCrossed = 0;
    if (data.tripwires) data.tripwires.forEach((tw) => { totalCrossed += (tw.in_count + tw.out_count); });
    window.TelemetryGateway?.updateKpiDisplays(data, state.tracks.length, totalCrossed, activeCameraId);
    window.AppUIHelpers?.syncLiveTelemetryDisplays?.(data, state, totalCrossed, alertBadge);
    window.LiveRenderScheduler ? window.LiveRenderScheduler.schedule(syncCanvas) : syncCanvas();
  }

  function onWsStatusChange(isOnline) {
    if (!isOnline) window.LiveStallGuard?.onDisconnect?.('offline', { state, syncCanvas });
    if (window.AppUIHelpers?.updateWsStatus) window.AppUIHelpers.updateWsStatus(isOnline, activeCameraId, connStatusPill, connStatusText);
    else if (connStatusPill) connStatusPill.className = `connection-status-pill ${isOnline ? 'online' : 'offline'}`;
  }

  function syncCanvas() {
    window.InteractiveCanvas?.syncSize(videoImg, canvas);
    window.InteractiveCanvas?.drawOverlay(ctx, canvas, videoImg, state.tracks, state.hoveredTrack, {
      zones: state.zones,
      tripwires: state.tripwires,
      heatmap: state.heatmap,
      sourceRes: state.sourceRes,
    });
    window.RoiDrawTagger?.redrawDragOverlay?.(canvas);
  }

  function bindCanvasEvents() {
    if (!canvas) return;
    canvas.addEventListener('mousemove', (e) => {
      if (window.RoiDrawTagger?.isDragging?.(canvas)) return;
      const rect = window.LiveRenderScheduler?.getRect ? window.LiveRenderScheduler.getRect(canvas) : canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const prevTrack = state.hoveredTrack;
      const nextTrack = window.InteractiveCanvas?.findHoveredTrack(mx, my, canvas, videoImg, state.tracks);
      state.hoveredTrack = nextTrack;
      const prevId = prevTrack ? (prevTrack.track_id ?? prevTrack.id) : null;
      const nextId = nextTrack ? (nextTrack.track_id ?? nextTrack.id) : null;
      if (prevId !== nextId) {
        window.LiveRenderScheduler ? window.LiveRenderScheduler.schedule(syncCanvas) : syncCanvas();
        if (nextTrack) {
          window.InteractiveCanvas?.updateTooltip(nextTrack, canvas, videoImg);
        } else {
          const tooltip = document.getElementById('track-tooltip');
          if (tooltip) tooltip.style.display = 'none';
        }
      }
    });

    canvas.addEventListener('mouseleave', () => {
      state.hoveredTrack = null;
      const tooltip = document.getElementById('track-tooltip');
      if (tooltip) tooltip.style.display = 'none';
      window.LiveRenderScheduler ? window.LiveRenderScheduler.schedule(syncCanvas) : syncCanvas();
    });

    canvas.addEventListener('click', () => {
      if (state.hoveredTrack) window.InteractiveCanvas?.openTagModal(state.hoveredTrack);
    });

    document.getElementById('tooltip-tag-btn')?.addEventListener('click', (e) => {
      e.stopPropagation();
      if (state.hoveredTrack) window.InteractiveCanvas?.openTagModal(state.hoveredTrack);
    });
  }

  // Setup Lifecycle Listeners
  navTabs.forEach(tab => tab.addEventListener('click', () => window.switchTab(tab.getAttribute('data-tab'))));
  window.addEventListener('hashchange', handleHashRoute);
  window.addEventListener('popstate', handleHashRoute);
  document.getElementById('view-all-alerts-link')?.addEventListener('click', () => window.switchTab('tab-alerts'));

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      window.GridTileOverlay?.stopAlertsPoll?.();
      if (state.activeTab === 'tab-videos') window.VideoScrubber?.onTabLeave?.();
      else if (state.activeTab === 'tab-live') detachLiveStream();
    } else {
      if (state.activeTab === 'tab-videos') window.VideoScrubber?.onTabEnter?.();
      else if (state.activeTab === 'tab-live') {
        if (window.CameraGrid?.getGridMode?.() && window.CameraGrid.getGridMode() !== '1x1') window.GridTileOverlay?.startAlertsPoll?.();
        if (!window.LivePlayer?.isPaused()) attachLiveStream(false);
      }
    }
  });

  window.addEventListener('resize', syncCanvas);
  videoImg?.addEventListener('load', syncCanvas);
  if (window.ResizeObserver && videoImg) {
    const ro = new ResizeObserver(syncCanvas);
    ro.observe(videoImg);
    const wrapper = document.getElementById('video-wrapper');
    if (wrapper) ro.observe(wrapper);
  }

  const cleanupLiveResources = () => {
    detachLiveStream();
    window.TelemetryGateway?.closeWebSocket();
  };
  window.addEventListener('beforeunload', cleanupLiveResources);
  window.addEventListener('pagehide', cleanupLiveResources);

  // Initialize Modules
  window.LivePlayer?.bindHudButtons(videoImg, () => activeCameraId);
  window.InteractiveCanvas?.initTagModal(() => activeCameraId);
  bindCanvasEvents();
  window.AppUIHelpers?.bindDrawerAndBackup?.(drawerTabs, (tabId, updateHash, opts) => window.switchTab(tabId, updateHash, opts));
  window.GalleryTimeline?.bindGalleryEvents();
  window.GalleryTimeline?.bindTimelineEvents();
  window.GalleryTimeline?.initSnapshotModal();
  window.AnalyticsView?.initHeatmap();

  if (window.location.hash) handleHashRoute();
  if ((state.activeTab === 'tab-live' || state.activeTab === 'tab-studio') && activeCameraId) {
    connectCameraTelemetry(activeCameraId);
  }

  // Global interfaces
  window.App = {
    switchCamera: switchCamera,
    getActiveCameraId: () => activeCameraId,
    connectCameraTelemetry,
    navigate: (tab, sourceRef, opts) => (window.AppNavigation?.navigate
      ? window.AppNavigation.navigate(tab, sourceRef, opts)
      : window.switchTab(String(tab || 'tab-live').startsWith('tab-') ? tab : `tab-${tab}`)),
  };
  window.showSnapshotModal = (imgUrl, title) => window.GalleryTimeline?.showSnapshotModal(imgUrl, title);
  window.loadGallery = () => window.GalleryTimeline?.loadGallery();
});

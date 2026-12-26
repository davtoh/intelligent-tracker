/**
 * Intelligent Tracker - Multiview Grid Tile AI Overlay, Armed Toggle & Pool Alerts.
 * Renders per-tile client-side bounding boxes via UnifiedCanvasOverlay, updates
 * live tile FPS/track/tier/ai_active state from MultiviewWsClient.onTelemetry,
 * toggles per-camera `armed` state via PATCH /api/cameras/{id}, and polls
 * pool-wide Recent Alerts when viewing multiview grids.
 */
(function () {
  'use strict';

  let alertsPollTimer = null;
  let alertsPollInFlight = false;
  const lastTelemetryByTile = new WeakMap();
  const lastSeqByTile = new WeakMap();
  const tileResizeObservers = new WeakMap();
  const tileDimsCache = new WeakMap();

  function escapeHtml(str) {
    if (!str) return '';
    return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function buildTileMediaHtml(cam, index, useWs, maxMjpegTiles = 4) {
    const idAttr = escapeHtml(cam.id);
    const overlay = `<canvas class="tile-overlay-canvas" data-camera-id="${idAttr}"></canvas>`;
    if (useWs) {
      return `<canvas class="tile-canvas" data-camera-id="${idAttr}" aria-label="${escapeHtml(cam.name)} live feed"></canvas>${overlay}`;
    }
    if (index < maxMjpegTiles) {
      return `<img src="/stream/${encodeURIComponent(cam.id)}?annotated=true" alt="${escapeHtml(cam.name)}" />${overlay}`;
    }
    return `
      <div class="tile-standby-poster" data-standby-tile="true">
        <span class="tile-standby-label">Standby (${maxMjpegTiles} live/page cap)</span>
        <button type="button" class="btn btn-xs btn-primary btn-tile-view" data-id="${idAttr}">🔍 View</button>
      </div>`;
  }

  function buildGridTileHtml(cam, focusedCameraId, index, useWs, statusClass, maxMjpegTiles = 4) {
    const idAttr = escapeHtml(cam.id);
    const armed = Boolean(cam.armed);
    const aiActive = (cam.ai_active !== undefined && cam.ai_active !== null) ? Boolean(cam.ai_active) : armed;
    const tier = escapeHtml(cam.priority_tier || 'P2');
    const armTitle = `Background AI ${armed ? 'Armed' : 'Disarmed'} (${tier} • ${aiActive ? 'active' : 'standby'})`;
    return `
      <div class="camera-grid-tile glass-panel ${cam.id === focusedCameraId ? 'focused-tile' : ''}" data-id="${idAttr}">
        <div class="tile-header">
          <span class="tile-title">${escapeHtml(cam.name)}</span>
          <div class="tile-header-badges">
            <span class="tile-rec-badge" data-camera-id="${idAttr}" hidden>REC</span>
            <span class="tile-status-badge ${statusClass}">${escapeHtml(statusClass.toUpperCase())}</span>
          </div>
        </div>
        <div class="tile-video-container">${buildTileMediaHtml(cam, index, useWs, maxMjpegTiles)}</div>
        <div class="tile-footer">
          <span class="tile-fps">${cam.fps ?? 0} FPS</span>
          <span class="tile-tracks">${cam.active_tracks_count || 0} tracks</span>
          <div class="tile-actions">
            <button type="button" class="btn btn-xs btn-outline btn-tile-arm ${aiActive ? 'active' : ''}" data-camera-id="${idAttr}" data-armed="${armed ? 'true' : 'false'}" data-ai-active="${aiActive ? 'true' : 'false'}" title="${armTitle}">${aiActive ? '🛡 AI ON' : '🛡 AI OFF'}</button>
            <button type="button" class="btn btn-xs btn-outline btn-tile-record" data-camera-id="${idAttr}" title="Start/Stop MP4 Recording">⏺ Rec</button>
            <button type="button" class="btn btn-xs btn-primary btn-tile-focus" data-id="${idAttr}">🔍 View 1x1</button>
          </div>
        </div>
      </div>`;
  }

  function findTile(gridContainer, camId) {
    if (!gridContainer || !camId) return null;
    const tiles = Array.from(gridContainer.querySelectorAll?.('.camera-grid-tile') || []);
    return tiles.find((t) => t.getAttribute?.('data-id') === camId) || null;
  }

  function disconnectTileObserver(tile) {
    const ro = tile && tileResizeObservers.get(tile);
    if (ro) {
      ro.disconnect?.();
      tileResizeObservers.delete(tile);
    }
    tileDimsCache.delete(tile);
  }

  function disconnectAllObservers(gridContainer) {
    const tiles = gridContainer?.querySelectorAll?.('.camera-grid-tile') || [];
    for (let i = 0; i < tiles.length; i += 1) disconnectTileObserver(tiles[i]);
  }

  function clearTileOverlay(tile) {
    lastTelemetryByTile.delete(tile);
    tileDimsCache.delete(tile);
    const canvas = tile?.querySelector?.('canvas.tile-overlay-canvas');
    if (!canvas) return;
    if (canvas.style) { canvas.style.width = ''; canvas.style.height = ''; }
    const ctx = canvas.getContext?.('2d');
    if (ctx) ctx.clearRect(0, 0, canvas.width || 0, canvas.height || 0);
  }

  function ensureTileResizeObserver(tile) {
    if (!tile || tileResizeObservers.has(tile) || typeof window.ResizeObserver !== 'function') return;
    const container = tile.querySelector?.('.tile-video-container') || tile;
    const ro = new window.ResizeObserver((entries) => {
      const cr = entries?.[0]?.contentRect;
      if (cr && cr.width > 0 && cr.height > 0) tileDimsCache.set(tile, { width: cr.width, height: cr.height });
      else tileDimsCache.delete(tile);
      const prev = lastTelemetryByTile.get(tile);
      if (prev) renderTileTracks(tile, prev);
    });
    ro.observe(container);
    tileResizeObservers.set(tile, ro);
  }

  function renderTileTracks(tile, msg) {
    const canvas = tile?.querySelector?.('canvas.tile-overlay-canvas');
    if (!canvas || !window.UnifiedCanvasOverlay) return;
    const ctx = canvas.getContext?.('2d');
    if (!ctx) return;
    const container = tile?.querySelector?.('.tile-video-container') || canvas.parentElement || canvas;
    let dims = tileDimsCache.get(tile);
    if (!dims) {
      const rect = container.getBoundingClientRect?.() || canvas.getBoundingClientRect?.() || { width: container.clientWidth || 320, height: container.clientHeight || 180 };
      const w = rect.width > 0 ? rect.width : (container.clientWidth || canvas.clientWidth || 320);
      const h = rect.height > 0 ? rect.height : (container.clientHeight || canvas.clientHeight || 180);
      dims = { width: w, height: h };
      if (rect.width > 0 && rect.height > 0) tileDimsCache.set(tile, dims);
    }
    const cssW = dims.width;
    const cssH = dims.height;
    const res = Array.isArray(msg.source_resolution) && msg.source_resolution.length >= 2 ? msg.source_resolution : [640, 480];
    window.UnifiedCanvasOverlay.syncCanvasDpr(canvas, ctx, cssW, cssH, undefined, { responsive: true });
    ensureTileResizeObserver(tile);
    lastTelemetryByTile.set(tile, msg);
    const box = window.UnifiedCanvasOverlay.computeCoverBox({ left: 0, top: 0, width: cssW, height: cssH }, null, res[0], res[1]);
    window.UnifiedCanvasOverlay.renderScene(ctx, {
      cameraId: msg.camera_id,
      tracks: Array.isArray(msg.tracks) ? msg.tracks : [],
      transform: { offsetX: box.offsetX, offsetY: box.offsetY, scaleX: box.scale, scaleY: box.scale },
      clearWidth: cssW,
      clearHeight: cssH,
      visibility: { bboxes: true, track_ids: true, dwell_timers: false, velocity: false, zones: false, tripwires: false, heatmap: false },
    });
  }

  function applyArmedButtonUi(btn, armed, tier, aiActive) {
    if (!btn) return;
    const isArmed = Boolean(armed);
    const isActive = (aiActive !== undefined && aiActive !== null) ? Boolean(aiActive) : isArmed;
    const armedStr = isArmed ? 'true' : 'false';
    const activeStr = isActive ? 'true' : 'false';
    const tierStr = tier ? String(tier) : '';
    const nextLabel = isActive ? '🛡 AI ON' : '🛡 AI OFF';
    const isViewLocked = btn.dataset?.rbacViewLocked === '1' || window.AuthSession?.isAdmin?.() === false;
    const nextTitle = `Background AI ${isArmed ? 'Armed' : 'Disarmed'} (${tierStr || 'P2'} • ${isActive ? 'active' : 'standby'})`;
    if (btn.dataset && btn.dataset.armed === armedStr && btn.dataset.aiActive === activeStr && (btn.dataset.tier || '') === tierStr && btn.textContent === nextLabel && (isViewLocked || btn.title === nextTitle)) {
      return;
    }
    if (btn.dataset) {
      btn.dataset.armed = armedStr;
      btn.dataset.aiActive = activeStr;
      if (tierStr) btn.dataset.tier = tierStr;
    }
    btn.classList?.toggle?.('active', isActive);
    if (btn.textContent !== nextLabel) btn.textContent = nextLabel;
    if (!isViewLocked && btn.title !== nextTitle) btn.title = nextTitle;
  }

  function handleTelemetry(msg, gridContainer) {
    if (!msg || !msg.camera_id) return;
    const tile = findTile(gridContainer || document.getElementById('multi-grid-container'), msg.camera_id);
    if (!tile) return;
    if (msg.paused || msg.stopped || (msg.status && msg.status !== 'online')) {
      clearTileOverlay(tile);
      return;
    }
    const badge = tile.querySelector?.('.tile-status-badge');
    if (badge && badge.textContent !== 'ONLINE') {
      badge.className = 'tile-status-badge online';
      badge.textContent = 'ONLINE';
    }
    if (msg.seq != null && lastSeqByTile.get(tile) === msg.seq && (!msg.tracks || !msg.tracks.length)) {
      clearTileOverlay(tile);
    }
    if (msg.seq != null) lastSeqByTile.set(tile, msg.seq);
    const fpsEl = tile.querySelector?.('.tile-fps');
    const fpsTxt = `${Number(msg.fps || 0).toFixed(1)} FPS`;
    if (fpsEl && fpsEl.textContent !== fpsTxt) fpsEl.textContent = fpsTxt;
    const tracks = Array.isArray(msg.tracks) ? msg.tracks : [];
    const tracksEl = tile.querySelector?.('.tile-tracks');
    const tracksTxt = `${tracks.length} tracks`;
    if (tracksEl && tracksEl.textContent !== tracksTxt) tracksEl.textContent = tracksTxt;
    const armed = msg.armed ?? msg.is_armed ?? false;
    applyArmedButtonUi(tile.querySelector?.('.btn-tile-arm'), armed, msg.priority_tier, msg.ai_active);
    renderTileTracks(tile, msg);
  }

  async function toggleCameraArmed(camId, btn, activeCameras) {
    if (!camId || !btn) return false;
    const prevArmed = btn.dataset?.armed === 'true';
    const nextArmed = !prevArmed;
    applyArmedButtonUi(btn, nextArmed, btn.dataset?.tier, nextArmed);
    try {
      const res = await fetch(`/api/cameras/${encodeURIComponent(camId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ armed: nextArmed }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const cam = (activeCameras || []).find((c) => c.id === camId);
      if (cam) cam.armed = nextArmed;
      return true;
    } catch (err) {
      applyArmedButtonUi(btn, prevArmed, btn.dataset?.tier, prevArmed);
      console.warn('[GridTileOverlay] Failed to toggle armed state:', err);
      return false;
    }
  }

  async function refreshPoolAlerts() {
    if (alertsPollInFlight || (typeof document !== 'undefined' && document.hidden)) return;
    alertsPollInFlight = true;
    try {
      const res = await fetch('/events?limit=10');
      if (!res.ok) return;
      const data = await res.json();
      const alerts = Array.isArray(data) ? data : (data?.items || data?.events || data?.alerts || []);
      const unreadCount = typeof data?.unread_alert_count === 'number'
        ? data.unread_alert_count
        : alerts.filter((a) => !a?.is_read).length;
      window.TelemetryGateway?.renderMiniAlerts?.(alerts);
      window.AppUIHelpers?.syncAlertBadges?.(unreadCount);
    } catch (err) {
      console.debug('[GridTileOverlay] Pool alerts poll skipped:', err);
    } finally {
      alertsPollInFlight = false;
    }
  }

  function startAlertsPoll(intervalMs = 4000) {
    if (!alertsPollTimer) {
      refreshPoolAlerts();
      alertsPollTimer = setInterval(() => refreshPoolAlerts(), intervalMs);
    }
  }

  function stopAlertsPoll() {
    if (alertsPollTimer) {
      clearInterval(alertsPollTimer);
      alertsPollTimer = null;
    }
  }

  function syncTileMeta(tile, cam, focusedCameraId, statusClass) {
    tile.classList?.toggle?.('focused-tile', cam.id === focusedCameraId);
    if (statusClass !== 'online') clearTileOverlay(tile);
    const badge = tile.querySelector?.('.tile-status-badge');
    if (badge) { badge.className = `tile-status-badge ${statusClass}`; badge.textContent = statusClass.toUpperCase(); }
    const fpsEl = tile.querySelector?.('.tile-fps');
    if (fpsEl) fpsEl.textContent = `${cam.fps ?? 0} FPS`;
    const tracksEl = tile.querySelector?.('.tile-tracks');
    if (tracksEl) tracksEl.textContent = `${cam.active_tracks_count || 0} tracks`;
    applyArmedButtonUi(tile.querySelector?.('.btn-tile-arm'), cam.armed, cam.priority_tier, cam.ai_active);
  }

  window.GridTileOverlay = {
    buildTileMediaHtml,
    buildGridTileHtml,
    handleTelemetry,
    renderTileTracks,
    clearTileOverlay,
    disconnectTileObserver,
    disconnectAllObservers,
    applyArmedButtonUi,
    syncTileMeta,
    toggleCameraArmed,
    refreshPoolAlerts,
    startAlertsPoll,
    stopAlertsPoll,
  };
})();

/**
 * Intelligent Tracker - World Tactical Minimap View
 * Renders calibrated multi-camera /api/topology/world-map telemetry with zoom/pan/fit,
 * World Map / Camera BEV toggle, drag-preview hooks, and inline world-pose editor.
 */
(function () {
  let cachedWorldMap = null;
  let lastFetchMs = 0;
  let fetchInFlight = false;
  let lastEditorCamId = null;
  let dragPreview = null;
  let lastRenderCtx = { canvas: null, activeCameraId: null, homography: null, zones: [], tripwires: [] };
  const viewport = { zoom: 1, panX: 0, panY: 0, viewMode: 'world', bevQuadMode: 'all' };

  function normalizeBounds(bounds) {
    if (Array.isArray(bounds) && bounds.length >= 4) return [Number(bounds[0] ?? 0), Number(bounds[1] ?? 0), Number(bounds[2] ?? 20), Number(bounds[3] ?? 20)];
    if (bounds && typeof bounds === 'object') return [Number(bounds.min_x ?? 0), Number(bounds.min_y ?? 0), Number(bounds.max_x ?? 20), Number(bounds.max_y ?? 20)];
    return [0, 0, 20, 20];
  }

  function effectiveBounds(bounds) {
    const [minX, minY, maxX, maxY] = normalizeBounds(bounds);
    const z = Math.max(0.5, Math.min(8.0, Number(viewport.zoom) || 1));
    const spanX = Math.max(1e-3, maxX - minX) / z;
    const spanY = Math.max(1e-3, maxY - minY) / z;
    const cx = (minX + maxX) / 2 + viewport.panX;
    const cy = (minY + maxY) / 2 + viewport.panY;
    return [cx - spanX / 2, cy - spanY / 2, spanX, spanY, z];
  }

  function toCanvasXY(wx, wy, bounds, width, height, pad) {
    const [minX, minY, spanX, spanY] = effectiveBounds(bounds);
    const drawW = Math.max(1, width - pad * 2);
    const drawH = Math.max(1, height - pad * 2);
    return [pad + ((wx - minX) / spanX) * drawW, pad + ((wy - minY) / spanY) * drawH];
  }

  function toWorldXY(cx, cy, bounds, width, height, pad) {
    const [minX, minY, spanX, spanY] = effectiveBounds(bounds);
    const drawW = Math.max(1, width - pad * 2);
    const drawH = Math.max(1, height - pad * 2);
    return [minX + ((cx - pad) / drawW) * spanX, minY + ((cy - pad) / drawH) * spanY];
  }

  function syncViewToggleUi() {
    const btn = typeof document !== 'undefined' ? document.getElementById('btn-minimap-view-toggle') : null;
    if (!btn) return;
    btn.textContent = viewport.viewMode === 'camera' ? '📷 Camera BEV' : '🗺️ World Map';
    if (btn.dataset) btn.dataset.viewMode = viewport.viewMode;
  }

  function fitToBounds() {
    viewport.zoom = 1; viewport.panX = 0; viewport.panY = 0;
    return { ...viewport };
  }

  function setZoom(nextZoom, anchorCanvasPt, bounds, width = 320, height = 320, pad = 20) {
    const clamped = Math.max(0.5, Math.min(8.0, Number(nextZoom) || 1));
    const b = bounds || cachedWorldMap?.bounds;
    if (Array.isArray(anchorCanvasPt) && anchorCanvasPt.length >= 2 && b) {
      const [wx0, wy0] = toWorldXY(anchorCanvasPt[0], anchorCanvasPt[1], b, width, height, pad);
      viewport.zoom = clamped;
      const [wx1, wy1] = toWorldXY(anchorCanvasPt[0], anchorCanvasPt[1], b, width, height, pad);
      viewport.panX += wx0 - wx1; viewport.panY += wy0 - wy1;
    } else { viewport.zoom = clamped; }
    return { ...viewport };
  }

  function panBy(dxCanvas, dyCanvas, bounds, width = 320, height = 320, pad = 20) {
    const [, , spanX, spanY] = effectiveBounds(bounds || cachedWorldMap?.bounds);
    const drawW = Math.max(1, width - pad * 2);
    const drawH = Math.max(1, height - pad * 2);
    viewport.panX -= (Number(dxCanvas) || 0) * (spanX / drawW);
    viewport.panY -= (Number(dyCanvas) || 0) * (spanY / drawH);
    return { ...viewport };
  }

  function setViewMode(mode) {
    viewport.viewMode = mode === 'camera' ? 'camera' : 'world';
    syncViewToggleUi();
    return viewport.viewMode;
  }

  function toggleViewMode() {
    return setViewMode(viewport.viewMode === 'world' ? 'camera' : 'world');
  }

  function drawMetricGrid(ctx, bounds, width, height, pad) {
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.14)';
    ctx.lineWidth = 1;
    const steps = 4;
    const drawW = width - pad * 2;
    const drawH = height - pad * 2;
    for (let i = 0; i <= steps; i += 1) {
      const gx = pad + (drawW * i) / steps;
      const gy = pad + (drawH * i) / steps;
      ctx.beginPath(); ctx.moveTo(gx, pad); ctx.lineTo(gx, height - pad); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad, gy); ctx.lineTo(width - pad, gy); ctx.stroke();
    }
    ctx.fillStyle = '#94a3b8';
    ctx.font = '10px sans-serif';
    const [, , spanX, spanY, z] = effectiveBounds(bounds);
    ctx.fillText(`World ${spanX.toFixed(0)}m × ${spanY.toFixed(0)}m (${z.toFixed(1)}x)`, pad, 13);
  }

  function drawZonesAndTransitions(ctx, data, bounds, width, height, pad) {
    (data.zones || []).forEach((zone) => {
      const pts = zone.global_polygon || [];
      if (pts.length < 3) return;
      ctx.beginPath();
      pts.forEach((pt, idx) => {
        const [cx, cy] = toCanvasXY(pt[0], pt[1], bounds, width, height, pad);
        if (idx === 0) ctx.moveTo(cx, cy); else ctx.lineTo(cx, cy);
      });
      ctx.closePath();
      ctx.fillStyle = zone.restricted ? 'rgba(239, 68, 68, 0.16)' : 'rgba(6, 182, 212, 0.14)';
      ctx.strokeStyle = zone.restricted ? 'rgba(239, 68, 68, 0.7)' : 'rgba(6, 182, 212, 0.65)';
      ctx.lineWidth = 1.25; ctx.fill(); ctx.stroke();
    });
    (data.transitions || []).forEach((tr) => {
      if (!tr.source_xy || !tr.target_xy) return;
      const [sx, sy] = toCanvasXY(tr.source_xy[0], tr.source_xy[1], bounds, width, height, pad);
      const [tx, ty] = toCanvasXY(tr.target_xy[0], tr.target_xy[1], bounds, width, height, pad);
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = tr.active ? 'rgba(129, 140, 248, 0.8)' : 'rgba(148, 163, 184, 0.4)';
      ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(tx, ty); ctx.stroke();
      ctx.restore();
    });
    window.WorldMinimapInteractions?.drawWorldTripwires?.(ctx, data?.tripwires, toCanvasXY, bounds, width, height, pad);
  }

  function setBevQuadMode(mode) {
    viewport.bevQuadMode = (mode === 'selected' || mode === 'off') ? mode : 'all';
    return viewport.bevQuadMode;
  }

  function drawCameraFovCones(ctx, cameras, bounds, width, height, pad, activeCameraId) {
    if (window.WorldMinimapFovHelper?.drawCameraFovCones) {
      window.WorldMinimapFovHelper.drawCameraFovCones(
        ctx, cameras, bounds, width, height, pad, activeCameraId, toCanvasXY, effectiveBounds, viewport.bevQuadMode
      );
      return;
    }
    const [, , spanX] = effectiveBounds(bounds);
    const pxPerMeter = (width - pad * 2) / spanX;
    (cameras || []).forEach((cam) => {
      const pose = cam.world_pose || {};
      const yawRad = (Number(pose.yaw_deg ?? 0) * Math.PI) / 180;
      const halfFov = ((Number(pose.fov_deg ?? 75) * Math.PI) / 180) / 2;
      const rangePx = Math.max(12, Number(pose.range_m ?? 12) * pxPerMeter);
      const [cx, cy] = toCanvasXY(Number(pose.origin_x ?? 0), Number(pose.origin_y ?? 0), bounds, width, height, pad);
      const isActive = activeCameraId && cam.camera_id === activeCameraId;
      if (viewport.bevQuadMode !== 'off' && (viewport.bevQuadMode !== 'selected' || isActive)) {
        ctx.beginPath(); ctx.moveTo(cx, cy);
        ctx.arc(cx, cy, rangePx, yawRad - halfFov, yawRad + halfFov); ctx.closePath();
        ctx.fillStyle = isActive ? 'rgba(6, 182, 212, 0.22)' : 'rgba(148, 163, 184, 0.10)'; ctx.fill();
      }
      ctx.beginPath(); ctx.arc(cx, cy, isActive ? 5.5 : 4, 0, Math.PI * 2);
      ctx.fillStyle = isActive ? '#06b6d4' : '#cbd5e1'; ctx.fill();
      ctx.fillStyle = '#e2e8f0'; ctx.font = '10px sans-serif';
      ctx.fillText(cam.camera_id || 'cam', cx + 7, cy + 3);
    });
  }

  function drawEntitiesAndVelocity(ctx, entities, bounds, width, height, pad) {
    const [, , spanX] = effectiveBounds(bounds);
    const pxPerMeter = (width - pad * 2) / spanX;
    (entities || []).forEach((ent) => {
      const traj = ent.global_trajectory || [];
      if (traj.length >= 2) {
        ctx.beginPath();
        traj.forEach((pt, idx) => {
          const [tx, ty] = toCanvasXY(pt[0], pt[1], bounds, width, height, pad);
          if (idx === 0) ctx.moveTo(tx, ty); else ctx.lineTo(tx, ty);
        });
        ctx.strokeStyle = ent.restricted ? 'rgba(239, 68, 68, 0.55)' : 'rgba(16, 185, 129, 0.55)';
        ctx.lineWidth = 1.5; ctx.stroke();
      }
      if (!ent.global_xy) return;
      const [ex, ey] = toCanvasXY(ent.global_xy[0], ent.global_xy[1], bounds, width, height, pad);
      const vx = Number(ent.vx ?? 0);
      const vy = Number(ent.vy ?? 0);
      if (Math.hypot(vx, vy) > 0.05) {
        ctx.beginPath(); ctx.moveTo(ex, ey);
        ctx.lineTo(ex + vx * pxPerMeter * 0.8, ey + vy * pxPerMeter * 0.8);
        ctx.strokeStyle = '#f59e0b'; ctx.lineWidth = 2; ctx.stroke();
      }
      ctx.beginPath(); ctx.arc(ex, ey, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = ent.restricted ? '#ef4444' : '#10b981'; ctx.fill();
      ctx.fillStyle = '#f8fafc'; ctx.font = '10px sans-serif';
      ctx.fillText(ent.name || ent.world_entity_id || 'entity', ex + 6, ey - 4);
    });
  }

  function renderWorldMap(canvas, worldMapData, activeCameraId) {
    if (!canvas || !canvas.getContext) return false;
    const ctx = canvas.getContext('2d');
    if (!ctx) return false;
    const w = canvas.width || 320;
    const h = canvas.height || 320;
    const pad = 20;
    const bounds = normalizeBounds(worldMapData?.bounds);
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#090d16';
    ctx.fillRect(0, 0, w, h);
    drawMetricGrid(ctx, bounds, w, h, pad);
    drawZonesAndTransitions(ctx, worldMapData, bounds, w, h, pad);
    drawCameraFovCones(ctx, worldMapData?.cameras, bounds, w, h, pad, activeCameraId);
    drawEntitiesAndVelocity(ctx, worldMapData?.entities, bounds, w, h, pad);
    const badge = document.getElementById('bev-metric-scale');
    if (badge) {
      const anyCalibrated = (worldMapData?.cameras || []).some((c) => c.calibrated);
      const nextText = anyCalibrated ? 'World Calibrated' : 'World Map', nextCls = anyCalibrated ? 'badge badge-success' : 'badge';
      if (badge.textContent !== nextText) badge.textContent = nextText;
      if (badge.className !== nextCls) badge.className = nextCls;
    }
    syncViewToggleUi();
    return true;
  }

  function syncPoseInputs(pose) {
    if (!pose) return;
    const map = {
      'world-pose-x': pose.origin_x ?? 0, 'world-pose-y': pose.origin_y ?? 0,
      'world-pose-yaw': pose.yaw_deg ?? 0, 'world-pose-fov': pose.fov_deg ?? 75, 'world-pose-range': pose.range_m ?? 12,
    };
    Object.entries(map).forEach(([id, val]) => { const el = document.getElementById(id); if (el) el.value = String(val); });
  }

  function populatePoseEditor(worldMapData, cameraId) {
    if (!cameraId || lastEditorCamId === cameraId) return;
    const cam = (worldMapData?.cameras || []).find((c) => c.camera_id === cameraId);
    if (!cam || !cam.world_pose) return;
    lastEditorCamId = cameraId;
    syncPoseInputs(cam.world_pose);
  }

  function getEffectiveWorldMap() {
    if (!cachedWorldMap) return null;
    if (!dragPreview) return cachedWorldMap;
    return {
      ...cachedWorldMap,
      cameras: (cachedWorldMap.cameras || []).map((c) => (
        c.camera_id === dragPreview.cameraId ? { ...c, world_pose: { ...(c.world_pose || {}), ...dragPreview.pose } } : c
      )),
    };
  }

  function setDragPreview(cameraId, pose) {
    dragPreview = cameraId && pose ? { cameraId, pose: { ...pose } } : null;
  }

  function hasWorldContent(data) {
    return Boolean(data && ((data.cameras?.length || 0) > 0 || (data.zones?.length || 0) > 0 || (data.tripwires?.length || 0) > 0 || (data.entities?.length || 0) > 0));
  }

  function renderActiveView(canvas, activeCameraId, homography, zones, tripwires) {
    if (!canvas) return;
    syncViewToggleUi();
    if (viewport.viewMode === 'camera') {
      window.BEVMinimap?.render(canvas, homography, zones, activeCameraId, { tripwires });
      return;
    }
    if (hasWorldContent(cachedWorldMap)) {
      populatePoseEditor(cachedWorldMap, activeCameraId);
      renderWorldMap(canvas, getEffectiveWorldMap(), activeCameraId);
      return;
    }
    window.BEVMinimap?.render(canvas, homography, zones, activeCameraId, { skipBadge: true, tripwires });
  }

  async function fetchAndRender(canvas, activeCameraId, homography, zones, force = false, tripwires = []) {
    if (!canvas) return;
    lastRenderCtx = { canvas, activeCameraId, homography, zones, tripwires };
    if (viewport.viewMode === 'camera') { renderActiveView(canvas, activeCameraId, homography, zones, tripwires); return; }
    if (dragPreview) { renderWorldMap(canvas, getEffectiveWorldMap(), activeCameraId); return; }
    const tabEl = typeof document !== 'undefined' ? document.getElementById('tab-studio') : null;
    if (!force && tabEl && !tabEl.classList?.contains('active')) return;
    const now = Date.now();
    if (!fetchInFlight && (force || now - lastFetchMs > 180 || !cachedWorldMap)) {
      fetchInFlight = true; lastFetchMs = now;
      try {
        const res = await fetch('/api/topology/world-map');
        if (res.ok) { cachedWorldMap = await res.json(); populatePoseEditor(cachedWorldMap, activeCameraId); }
      } catch (err) { console.debug('World map fetch fallback:', err); } finally { fetchInFlight = false; }
    }
    renderActiveView(canvas, activeCameraId, homography, zones, tripwires);
  }

  function rerender(canvasOverride, cameraIdOverride) {
    const c = canvasOverride || lastRenderCtx.canvas || document.getElementById('bev-minimap-canvas');
    const camId = cameraIdOverride || lastRenderCtx.activeCameraId;
    renderActiveView(c, camId, lastRenderCtx.homography, lastRenderCtx.zones, lastRenderCtx.tripwires);
  }

  async function savePose(cameraId, posePayload) {
    if (!cameraId) return null;
    const res = await fetch(`/api/topology/world-pose/${encodeURIComponent(cameraId)}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(posePayload),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    lastFetchMs = 0; lastEditorCamId = null;
    return res.json();
  }

  function bindPoseEditor(getCameraId) {
    const btn = document.getElementById('btn-save-world-pose');
    if (!btn || btn.dataset.bound === '1') return;
    btn.dataset.bound = '1';
    btn.addEventListener('click', async () => {
      const cameraId = typeof getCameraId === 'function' ? getCameraId() : '';
      if (!cameraId) return;
      const num = (id, def) => { const v = Number(document.getElementById(id)?.value); return Number.isFinite(v) ? v : def; };
      btn.disabled = true;
      try {
        await savePose(cameraId, {
          origin_x: num('world-pose-x', 0), origin_y: num('world-pose-y', 0), yaw_deg: num('world-pose-yaw', 0),
          fov_deg: Math.max(10, Math.min(180, num('world-pose-fov', 75))), range_m: Math.max(1, num('world-pose-range', 12)), scale: 1.0,
        });
        await fetchAndRender(document.getElementById('bev-minimap-canvas'), cameraId, lastRenderCtx.homography, lastRenderCtx.zones, true);
        window.showToast?.('World Pose Saved', `Updated ${cameraId} pose`, 'success');
      } catch (err) {
        window.showToast?.('Pose Save Failed', err.message || 'Error', 'error');
      } finally { btn.disabled = window.AuthSession?.isAdmin?.() === false || btn.dataset?.rbacViewLocked === '1'; }
    });
  }

  window.WorldTacticalMinimapView = {
    render: renderWorldMap, renderPreview: (canvas, camId) => renderWorldMap(canvas, getEffectiveWorldMap(), camId),
    fetchAndRender, rerender, savePose, bindPoseEditor, toCanvasXY, toWorldXY, normalizeBounds,
    getCachedWorldMap: getEffectiveWorldMap, setDragPreview, syncPoseInputs,
    getViewport: () => ({ ...viewport }), fitToBounds, setZoom, panBy, setViewMode, toggleViewMode,
    setBevQuadMode, getBevQuadMode: () => viewport.bevQuadMode,
  };
})();

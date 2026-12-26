/**
 * Intelligent Tracker - Unified 100% Client-Side Canvas Overlay Engine.
 * Shared HiDPI (<canvas>) vector rendering for #live and #videos viewports.
 */
(function () {
  'use strict';

  const PALETTES = [
    { id: 'cyan', name: 'Cyan', stroke: '#06b6d4', fill: 'rgba(6, 182, 212, 0.16)', labelBg: 'rgba(8, 145, 178, 0.92)', text: '#ffffff' },
    { id: 'amber', name: 'Amber', stroke: '#f59e0b', fill: 'rgba(245, 158, 11, 0.16)', labelBg: 'rgba(180, 83, 9, 0.92)', text: '#ffffff' },
    { id: 'purple', name: 'Purple', stroke: '#a855f7', fill: 'rgba(168, 85, 247, 0.16)', labelBg: 'rgba(126, 34, 206, 0.92)', text: '#ffffff' },
    { id: 'emerald', name: 'Emerald', stroke: '#10b981', fill: 'rgba(16, 185, 129, 0.16)', labelBg: 'rgba(4, 120, 87, 0.92)', text: '#ffffff' },
    { id: 'rose', name: 'Rose', stroke: '#f43f5e', fill: 'rgba(244, 63, 94, 0.16)', labelBg: 'rgba(190, 18, 60, 0.92)', text: '#ffffff' },
  ];

  const DEFAULT_VISIBILITY = Object.freeze({
    bboxes: true, track_ids: true, dwell_timers: true,
    velocity: false, trails: false, zones: true, tripwires: true, heatmap: false,
    hud_bar: true, clutter: false,
  });

  function unpackTransform(t) {
    return { ox: t?.offsetX || 0, oy: t?.offsetY || 0, sx: t?.scaleX || 1, sy: t?.scaleY || 1 };
  }

  function computeContainBox(elemRect, containerRect, mediaWidth, mediaHeight) {
    const mw = Number(mediaWidth) > 0 ? Number(mediaWidth) : 1, mh = Number(mediaHeight) > 0 ? Number(mediaHeight) : 1;
    const ew = Number(elemRect?.width) > 0 ? Number(elemRect.width) : mw, eh = Number(elemRect?.height) > 0 ? Number(elemRect.height) : mh;
    const mediaAspect = mw / mh, elemAspect = ew / eh;
    let renderW, renderH, renderLeft, renderTop;
    if (elemAspect > mediaAspect) {
      renderH = eh; renderW = renderH * mediaAspect; renderLeft = (ew - renderW) / 2; renderTop = 0;
    } else {
      renderW = ew; renderH = renderW / mediaAspect; renderLeft = 0; renderTop = (eh - renderH) / 2;
    }
    const baseLeft = containerRect ? (elemRect.left - containerRect.left) : 0;
    const baseTop = containerRect ? (elemRect.top - containerRect.top) : 0;
    return { offsetX: baseLeft + renderLeft, offsetY: baseTop + renderTop, renderW, renderH, scale: renderW / mw };
  }

  function computeCoverBox(elemRect, containerRect, mediaWidth, mediaHeight) {
    const mw = Number(mediaWidth) > 0 ? Number(mediaWidth) : 1, mh = Number(mediaHeight) > 0 ? Number(mediaHeight) : 1;
    const ew = Number(elemRect?.width) > 0 ? Number(elemRect.width) : mw, eh = Number(elemRect?.height) > 0 ? Number(elemRect.height) : mh;
    const scale = Math.max(ew / mw, eh / mh), renderW = mw * scale, renderH = mh * scale;
    const baseLeft = containerRect ? (elemRect.left - containerRect.left) : 0;
    const baseTop = containerRect ? (elemRect.top - containerRect.top) : 0;
    return { offsetX: baseLeft + (ew - renderW) / 2, offsetY: baseTop + (eh - renderH) / 2, renderW, renderH, scale };
  }

  function syncCanvasDpr(canvas, ctx, cssWidth, cssHeight, dpr, options = {}) {
    if (!canvas) return 1;
    const ratio = Number(dpr) > 0 ? Number(dpr) : (window.devicePixelRatio || 1);
    const w = Math.max(0, Number(cssWidth) || 0), h = Math.max(0, Number(cssHeight) || 0);
    const pixelW = Math.round(w * ratio), pixelH = Math.round(h * ratio);
    if (canvas.width !== pixelW || canvas.height !== pixelH) { canvas.width = pixelW; canvas.height = pixelH; }
    if (canvas.style) {
      canvas.style.width = options?.responsive ? '' : `${w}px`;
      canvas.style.height = options?.responsive ? '' : `${h}px`;
    }
    if (ctx && typeof ctx.setTransform === 'function') ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    return ratio;
  }

  function resolveScaleFactors(renderW, renderH, sourceRes, mediaWidth, mediaHeight) {
    const hasSrc = Array.isArray(sourceRes) && sourceRes.length >= 2;
    const srcW = hasSrc && Number(sourceRes[0]) > 0 ? Number(sourceRes[0]) : (Number(mediaWidth) || 1);
    const srcH = hasSrc && Number(sourceRes[1]) > 0 ? Number(sourceRes[1]) : (Number(mediaHeight) || 1);
    return { scaleX: renderW / srcW, scaleY: renderH / srcH };
  }

  function drawLabelPill(ctx, text, x, y, palette, avatarImg = null) {
    ctx.font = '11px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
    const pad = 4;
    const hasAvatar = Boolean(avatarImg && Number(avatarImg.naturalWidth ?? avatarImg.width ?? 0) > 0);
    const avatarInset = hasAvatar ? 18 : 0;
    const bgW = (ctx.measureText(text)?.width || text.length * 6) + (pad * 2) + avatarInset;
    ctx.fillStyle = palette?.labelBg || 'rgba(8, 145, 178, 0.92)';
    ctx.fillRect(x, y, bgW, 18);
    if (hasAvatar) window.OverlayAvatarCache?.drawCircularAvatar?.(ctx, avatarImg, x + 10, y + 9, 7, palette?.text || '#ffffff');
    ctx.fillStyle = palette?.text || '#ffffff'; ctx.textBaseline = 'top';
    ctx.fillText(text, x + pad + avatarInset, y + 2);
  }

  function buildTrackLabel(track, vis, labelPrefix) {
    const base = track.entity_name || track.identity_label || track.label || 'object';
    const parts = [String(labelPrefix || '') + base];
    if (track.confidence != null) parts.push(`${(Number(track.confidence) * 100).toFixed(0)}%`);
    const tid = track.id ?? track.track_id;
    if (vis.track_ids && tid != null) parts.push(`#${tid}`);
    if (vis.dwell_timers && track.dwell_time != null) parts.push(`${Number(track.dwell_time).toFixed(1)}s`);
    return parts.join(' ');
  }

  function drawTrackBox(ctx, track, transform, options = {}) {
    if (!ctx || !track?.bbox || track.bbox.length < 4) return;
    const vis = { ...DEFAULT_VISIBILITY, ...(options.visibility || {}) };
    const palette = options.palette || PALETTES[0];
    const { ox, oy, sx, sy } = unpackTransform(transform);
    const [bx, by, bw, bh] = track.bbox;
    const x = ox + (bx * sx), y = oy + (by * sy), w = bw * sx, h = bh * sy;
    if (vis.bboxes) {
      ctx.save();
      ctx.strokeStyle = palette.stroke || '#06b6d4';
      ctx.lineWidth = options.isHovered ? 3 : 2;
      if (options.isHovered) { ctx.shadowColor = palette.stroke || '#06b6d4'; ctx.shadowBlur = 12; }
      ctx.fillStyle = palette.fill || 'rgba(6, 182, 212, 0.16)';
      ctx.fillRect(x, y, w, h);
      ctx.strokeRect(x, y, w, h);
      ctx.restore();
    }
    if (vis.track_ids || vis.dwell_timers) {
      const avatarImg = track.avatar_url ? window.OverlayAvatarCache?.getAvatarImage?.(track.avatar_url) : null;
      const ov = options.labelOverride;
      const text = ov?.text || buildTrackLabel(track, vis, options.labelPrefix);
      drawLabelPill(ctx, text, ov ? ov.x : x, ov ? ov.y : Math.max(oy, y - 18), palette, avatarImg);
    }
  }

  function drawTrackTrail(ctx, track, transform, palette = PALETTES[0]) {
    if (!ctx || !Array.isArray(track?.trail) || track.trail.length < 2) return;
    const { ox, oy, sx, sy } = unpackTransform(transform);
    ctx.save();
    ctx.strokeStyle = palette?.stroke || '#06b6d4'; ctx.lineWidth = 2; ctx.globalAlpha = 0.75;
    if (ctx.lineCap !== undefined) ctx.lineCap = 'round';
    if (ctx.lineJoin !== undefined) ctx.lineJoin = 'round';
    ctx.beginPath();
    let started = false;
    for (const pt of track.trail) {
      if (!Array.isArray(pt) || pt.length < 2) continue;
      const px = ox + Number(pt[0]) * sx, py = oy + Number(pt[1]) * sy;
      if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
      if (!started) { ctx.moveTo(px, py); started = true; } else ctx.lineTo(px, py);
    }
    if (started) ctx.stroke();
    ctx.restore();
  }

  function drawVelocityVector(ctx, track, transform, palette = PALETTES[0]) {
    if (!ctx || !Array.isArray(track?.velocity) || track.velocity.length < 2) return;
    const [vx, vy] = track.velocity;
    if (Math.hypot(vx, vy) < 0.25) return;
    const { ox, oy, sx, sy } = unpackTransform(transform);
    const cx = Array.isArray(track.centroid) ? track.centroid[0] : (track.bbox[0] + track.bbox[2] / 2);
    const cy = Array.isArray(track.centroid) ? track.centroid[1] : (track.bbox[1] + track.bbox[3] / 2);
    const x1 = ox + (cx * sx), y1 = oy + (cy * sy);
    const x2 = x1 + (vx * sx * 0.4), y2 = y1 + (vy * sy * 0.4);
    const angle = Math.atan2(y2 - y1, x2 - x1);
    ctx.save();
    ctx.strokeStyle = palette.stroke || '#f59e0b'; ctx.fillStyle = palette.stroke || '#f59e0b'; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - 7 * Math.cos(angle - 0.5), y2 - 7 * Math.sin(angle - 0.5));
    ctx.lineTo(x2 - 7 * Math.cos(angle + 0.5), y2 - 7 * Math.sin(angle + 0.5));
    ctx.closePath(); ctx.fill();
    ctx.restore();
  }

  function drawZones(ctx, zones, transform, options = {}) {
    if (!ctx || !Array.isArray(zones)) return;
    const { ox, oy, sx, sy } = unpackTransform(transform);
    const showInactive = Boolean(options?.showInactive);
    zones.forEach((zone) => {
      const isActive = zone?.active !== false;
      if (!isActive && !showInactive) return;
      const pts = zone?.polygon || zone?.points;
      if (!Array.isArray(pts) || pts.length < 3) return;
      const breached = isActive && Boolean(zone.is_breached);
      ctx.save();
      if (!isActive) { ctx.globalAlpha = 0.45; ctx.setLineDash?.([6, 4]); }
      ctx.beginPath();
      pts.forEach((pt, idx) => (idx === 0 ? ctx.moveTo(ox + pt[0] * sx, oy + pt[1] * sy) : ctx.lineTo(ox + pt[0] * sx, oy + pt[1] * sy)));
      ctx.closePath();
      ctx.fillStyle = !isActive ? 'rgba(148, 163, 184, 0.10)' : (breached ? 'rgba(244, 63, 94, 0.22)' : 'rgba(16, 185, 129, 0.14)');
      ctx.strokeStyle = !isActive ? '#94a3b8' : (breached ? '#f43f5e' : '#10b981');
      ctx.lineWidth = 2; ctx.fill(); ctx.stroke();
      if (!isActive) ctx.setLineDash?.([]);
      const occ = isActive && zone.occupancy != null ? ` (${zone.occupancy})` : '', label = `${zone.name || 'Zone'}${occ}${isActive ? '' : ' [Inactive]'}`;
      drawLabelPill(ctx, label, ox + pts[0][0] * sx, oy + pts[0][1] * sy, { labelBg: !isActive ? 'rgba(71, 85, 105, 0.85)' : (breached ? 'rgba(190, 18, 60, 0.9)' : 'rgba(4, 120, 87, 0.9)') });
      ctx.restore();
    });
  }

  function computeTripwireFlipHandle(p1, p2, offset = 26) {
    if (!Array.isArray(p1) || !Array.isArray(p2) || p1.length < 2 || p2.length < 2) return null;
    const dx = Number(p2[0]) - Number(p1[0]), dy = Number(p2[1]) - Number(p1[1]);
    const len = Math.hypot(dx, dy);
    if (len < 1e-3) return null;
    const midX = (Number(p1[0]) + Number(p2[0])) / 2, midY = (Number(p1[1]) + Number(p2[1])) / 2;
    const nx = -dy / len, ny = dx / len;
    return {
      x: midX + nx * offset, y: midY + ny * offset, midX, midY, nx, ny, len,
      inTip: [midX + nx * offset, midY + ny * offset], outTip: [midX - nx * offset, midY - ny * offset],
    };
  }

  function drawNormalArrow(ctx, mx, my, tx, ty, color, label) {
    const a = Math.atan2(ty - my, tx - mx);
    ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(mx, my); ctx.lineTo(tx, ty); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(tx, ty); ctx.lineTo(tx - 6 * Math.cos(a - 0.55), ty - 6 * Math.sin(a - 0.55)); ctx.lineTo(tx - 6 * Math.cos(a + 0.55), ty - 6 * Math.sin(a + 0.55)); ctx.closePath(); ctx.fill();
    ctx.font = 'bold 10px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'; ctx.textBaseline = 'middle';
    ctx.fillText(label, tx + Math.cos(a) * 6, ty + Math.sin(a) * 6);
  }

  function drawTripwires(ctx, tripwires, transform, options = {}) {
    if (!ctx || !Array.isArray(tripwires)) return;
    const { ox, oy, sx, sy } = unpackTransform(transform), showInactive = Boolean(options?.showInactive);
    tripwires.forEach((tw) => {
      const isActive = tw?.active !== false;
      if (!isActive && !showInactive) return;
      const seg = tw?.line || tw?.line_segment;
      if (!Array.isArray(seg) || seg.length < 2) return;
      const p1 = Array.isArray(seg[0]) ? seg[0] : [seg[0], seg[1]], p2 = Array.isArray(seg[1]) ? seg[1] : [seg[2], seg[3]];
      const x1 = ox + p1[0] * sx, y1 = oy + p1[1] * sy, x2 = ox + p2[0] * sx, y2 = oy + p2[1] * sy;
      ctx.save(); if (!isActive) ctx.globalAlpha = 0.45;
      ctx.strokeStyle = isActive ? '#f59e0b' : '#94a3b8'; ctx.lineWidth = 2.5;
      ctx.setLineDash?.(isActive ? [6, 4] : [4, 6]); ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke(); ctx.setLineDash?.([]);
      const h = computeTripwireFlipHandle([x1, y1], [x2, y2], 22);
      if (h && h.len >= 12) { drawNormalArrow(ctx, h.midX, h.midY, h.inTip[0], h.inTip[1], isActive ? '#10b981' : '#94a3b8', 'IN'); drawNormalArrow(ctx, h.midX, h.midY, h.outTip[0], h.outTip[1], isActive ? '#f43f5e' : '#94a3b8', 'OUT'); }
      const counts = isActive && (tw.in_count != null || tw.out_count != null) ? ` ${tw.in_count || 0}/${tw.out_count || 0}` : '';
      drawLabelPill(ctx, `${tw.name || 'Tripwire'}${counts}${isActive ? '' : ' [Inactive]'}`, (x1 + x2) / 2, (y1 + y2) / 2 - 9, isActive ? PALETTES[1] : { labelBg: 'rgba(71, 85, 105, 0.85)', text: '#e2e8f0' });
      ctx.restore();
    });
  }

  function drawHeatmapLayer(ctx, heatmap, transform) {
    if (!ctx || !heatmap) return;
    const grid = Array.isArray(heatmap) ? heatmap : heatmap.grid;
    if (!Array.isArray(grid) || grid.length === 0 || !Array.isArray(grid[0])) return;
    const rows = grid.length, cols = grid[0].length, maxVal = Number(heatmap.max) > 0 ? Number(heatmap.max) : 1;
    const cellW = (transform?.renderW || ctx.canvas?.width || cols) / cols, cellH = (transform?.renderH || ctx.canvas?.height || rows) / rows;
    const { ox, oy } = unpackTransform(transform);
    ctx.save();
    for (let r = 0; r < rows; r += 1) {
      for (let c = 0; c < cols; c += 1) {
        const norm = Math.min(1, Math.max(0, Number(grid[r][c]) / maxVal));
        if (norm > 0.02) { ctx.fillStyle = `rgba(239, 68, 68, ${(norm * 0.55).toFixed(3)})`; ctx.fillRect(ox + c * cellW, oy + r * cellH, cellW + 0.5, cellH + 0.5); }
      }
    }
    ctx.restore();
  }

  function isOfflineScene(scene) {
    if (typeof scene.offline === 'boolean') return scene.offline;
    if (!scene.cameraId) return false;
    const cam = window.CameraManager?.getActiveCameras?.()?.find?.((c) => c.id === scene.cameraId);
    if (cam && ['offline', 'error', 'disabled'].includes(String(cam.status || '').toLowerCase())) return true;
    const img = typeof document !== 'undefined' ? document.getElementById('live-stream-img') : null, poster = window.LivePlayer?.OFFLINE_POSTER_SVG;
    const activeCam = window.App?.getActiveCameraId?.() || (typeof document !== 'undefined' ? document.getElementById('active-camera-select')?.value : null);
    return Boolean(img && poster && img.src === poster && (!activeCam || activeCam === scene.cameraId));
  }
  function renderScene(ctx, scene = {}) {
    if (!ctx) return;
    const offline = isOfflineScene(scene), vis = { ...DEFAULT_VISIBILITY, ...(scene.visibility || {}) }, transform = scene.transform || { offsetX: 0, offsetY: 0, scaleX: 1, scaleY: 1 };
    if (scene.clear !== false && scene.clearWidth && scene.clearHeight) ctx.clearRect(0, 0, scene.clearWidth, scene.clearHeight);
    if (offline) return;
    if (vis.heatmap && scene.heatmap) drawHeatmapLayer(ctx, scene.heatmap, transform);
    if (vis.zones && scene.zones) drawZones(ctx, scene.zones, transform);
    if (vis.tripwires && scene.tripwires) drawTripwires(ctx, scene.tripwires, transform);
    if (Array.isArray(scene.tracks)) {
      const hoveredId = scene.hoveredTrack ? (scene.hoveredTrack.id ?? scene.hoveredTrack.track_id) : null;
      const decluttered = vis.clutter ? window.CanvasHudOverlay?.resolveDeclutteredLabels?.(scene.tracks, transform, { visibility: vis, labelPrefix: scene.labelPrefix || '', declutter: true }) : null;
      const palette = scene.palette || PALETTES[0];
      scene.tracks.forEach((track, idx) => {
        const isHovered = hoveredId != null && (track.id ?? track.track_id) === hoveredId;
        if (vis.trails) drawTrackTrail(ctx, track, transform, palette);
        if (vis.bboxes || vis.track_ids || vis.dwell_timers) drawTrackBox(ctx, track, transform, { visibility: vis, palette, labelPrefix: scene.labelPrefix || '', isHovered, labelOverride: decluttered?.get?.(idx) || null });
        if (vis.velocity) drawVelocityVector(ctx, track, transform, palette);
      });
    }
    if (!window.LivePlayer?.isBurnedAnnotationMode?.()) {
      if (vis.hud_bar && window.HudHubManager?.isHubVisible?.(scene.cameraId, 'canvas_hub') !== false) window.CanvasHudOverlay?.drawCanvasHud?.(ctx, scene);
      window.HudHubManager?.drawCustomHubs?.(ctx, scene);
    }
  }
  window.UnifiedCanvasOverlay = { PALETTES, DEFAULT_VISIBILITY, computeContainBox, computeCoverBox, syncCanvasDpr, resolveScaleFactors, computeTripwireFlipHandle, drawTrackBox, drawTrackTrail, drawVelocityVector, drawZones, drawTripwires, drawHeatmapLayer, renderScene };
})();

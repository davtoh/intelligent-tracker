/**
 * Intelligent Tracker - 2D Bird's-Eye-View (BEV) Minimap Submodule.
 * Renders tactical top-down metric grid, calibrated ground zones, and active telemetry entities.
 */

(function () {
  'use strict';

  const MAX_TRAIL_POINTS = 60;
  const TRAIL_TTL_MS = 15000;
  const trailHistoryByCam = new Map();
  let lastRenderedCameraId = null;

  function clearTrails(cameraId) {
    if (cameraId != null && cameraId !== '') {
      trailHistoryByCam.delete(String(cameraId));
      if (lastRenderedCameraId === String(cameraId)) lastRenderedCameraId = null;
      return;
    }
    trailHistoryByCam.clear();
    lastRenderedCameraId = null;
  }

  function getTrailHistory(cameraId) {
    const camMap = trailHistoryByCam.get(String(cameraId || '__default__'));
    if (!camMap) return {};
    const out = {};
    camMap.forEach((pts, k) => { out[k] = pts.map((p) => ({ x: p.x, y: p.y, ts: p.ts })); });
    return out;
  }

  function drawMetricGrid(ctx, margin, innerW, innerH, gw, gh, cw, ch, g2c) {
    ctx.strokeStyle = '#334155';
    ctx.lineWidth = 1;
    ctx.strokeRect(margin, margin, innerW, innerH);

    ctx.fillStyle = '#64748b';
    ctx.font = '10px JetBrains Mono, monospace';

    const stepX = Math.max(2, Math.floor(gw / 4));
    for (let gx = stepX; gx < gw; gx += stepX) {
      const p1 = g2c(gx, 0);
      const p2 = g2c(gx, gh);
      ctx.beginPath();
      ctx.moveTo(p1.x, p1.y);
      ctx.lineTo(p2.x, p2.y);
      ctx.strokeStyle = '#1e293b';
      ctx.stroke();
      ctx.fillText(`${gx}m`, p1.x - 8, ch - margin + 14);
    }

    const stepY = Math.max(2, Math.floor(gh / 4));
    for (let gy = stepY; gy < gh; gy += stepY) {
      const p1 = g2c(0, gy);
      const p2 = g2c(gw, gy);
      ctx.beginPath();
      ctx.moveTo(p1.x, p1.y);
      ctx.lineTo(p2.x, p2.y);
      ctx.strokeStyle = '#1e293b';
      ctx.stroke();
      ctx.fillText(`${gy}m`, 6, p1.y + 3);
    }
  }

  function isHomographyCalibrated(homography) {
    return Boolean(
      homography
      && homography.is_calibrated
      && Array.isArray(homography.homography_matrix)
      && homography.homography_matrix.length === 3
    );
  }

  function projectWithHomography(px, py, homography, gw, gh, srcW, srcH) {
    if (isHomographyCalibrated(homography)) {
      const H = homography.homography_matrix;
      const denom = H[2][0] * px + H[2][1] * py + H[2][2];
      if (Math.abs(denom) > 1e-6) {
        return {
          x: (H[0][0] * px + H[0][1] * py + H[0][2]) / denom,
          y: (H[1][0] * px + H[1][1] * py + H[1][2]) / denom,
        };
      }
    }
    return { x: (px / srcW) * gw, y: (py / srcH) * gh };
  }

  function resolveSourceDimensions(homography, activeCameraId) {
    const tel = typeof window !== 'undefined' ? window.latestTelemetry : null;
    const camMatch = !tel?.camera_id || !activeCameraId || tel.camera_id === activeCameraId;
    const telRes = camMatch ? (tel?.source_resolution || tel?.resolution) : null;
    if (Array.isArray(telRes) && Number(telRes[0]) > 0 && Number(telRes[1]) > 0) {
      return { srcW: Number(telRes[0]), srcH: Number(telRes[1]) };
    }
    const hw = Number(homography?.frame_width);
    const hh = Number(homography?.frame_height);
    if (hw > 0 && hh > 0) return { srcW: hw, srcH: hh };
    return { srcW: 640, srcH: 480 };
  }

  function updateScaleBadge(calibrated) {
    if (typeof document === 'undefined') return;
    const badge = document.getElementById('bev-metric-scale');
    if (!badge) return;
    badge.textContent = calibrated ? 'Calibrated' : 'Pixel Est.';
    badge.classList?.toggle?.('badge-calibrated', calibrated);
    badge.classList?.toggle?.('badge-uncalibrated', !calibrated);
  }

  function drawProjectedZones(ctx, zones, homography, gw, gh, g2c, activeCameraId, opts = {}) {
    if (!zones) return;
    const showInactive = opts?.showInactive === true;
    const { srcW, srcH } = resolveSourceDimensions(homography, activeCameraId);
    zones.forEach((z) => {
      if (!showInactive && z?.active === false) return;
      if (!z.polygon || z.polygon.length < 3) return;
      ctx.beginPath();
      const gp0 = projectWithHomography(z.polygon[0][0], z.polygon[0][1], homography, gw, gh, srcW, srcH);
      const p0 = g2c(gp0.x, gp0.y);
      ctx.moveTo(p0.x, p0.y);
      for (let i = 1; i < z.polygon.length; i++) {
        const gp = projectWithHomography(z.polygon[i][0], z.polygon[i][1], homography, gw, gh, srcW, srcH);
        const pt = g2c(gp.x, gp.y);
        ctx.lineTo(pt.x, pt.y);
      }
      ctx.closePath();
      ctx.fillStyle = 'rgba(0, 200, 100, 0.2)';
      ctx.fill();
      ctx.strokeStyle = '#00ff88';
      ctx.lineWidth = 1.5;
      ctx.stroke();

      ctx.fillStyle = '#ffffff';
      ctx.font = '10px Inter, sans-serif';
      ctx.fillText(z.name, p0.x + 4, p0.y + 12);
    });
  }

  function drawProjectedTripwires(ctx, tripwires, homography, gw, gh, g2c, activeCameraId, opts = {}) {
    if (!Array.isArray(tripwires) || tripwires.length === 0) return;
    const showInactive = opts?.showInactive === true;
    const { srcW, srcH } = resolveSourceDimensions(homography, activeCameraId);
    tripwires.forEach((tw) => {
      if (!showInactive && tw?.active === false) return;
      const seg = Array.isArray(tw?.line_segment) && tw.line_segment.length >= 2
        ? tw.line_segment
        : (Array.isArray(tw?.line) && tw.line.length >= 2 ? tw.line : (tw?.pt1 && tw?.pt2 ? [tw.pt1, tw.pt2] : null));
      if (!seg) return;
      const gp1 = projectWithHomography(seg[0][0], seg[0][1], homography, gw, gh, srcW, srcH);
      const gp2 = projectWithHomography(seg[1][0], seg[1][1], homography, gw, gh, srcW, srcH);
      const p1 = g2c(gp1.x, gp1.y), p2 = g2c(gp2.x, gp2.y);
      ctx.save();
      ctx.beginPath(); ctx.moveTo(p1.x, p1.y); ctx.lineTo(p2.x, p2.y);
      ctx.strokeStyle = '#facc15'; ctx.lineWidth = 2; ctx.stroke();
      [p1, p2].forEach((pt) => { ctx.beginPath(); ctx.arc(pt.x, pt.y, 2.5, 0, Math.PI * 2); ctx.fillStyle = '#facc15'; ctx.fill(); });
      ctx.fillStyle = '#fef08a'; ctx.font = '10px Inter, sans-serif';
      if (tw.name) ctx.fillText(tw.name, Math.round((p1.x + p2.x) / 2) + 4, Math.round((p1.y + p2.y) / 2) - 4);
      ctx.restore();
    });
  }

  function resolveTrackGroundPos(trk, homography, gw, gh, srcW, srcH, calibrated) {
    if (calibrated && Array.isArray(trk.ground_pos) && trk.ground_pos.length >= 2) {
      return { x: Number(trk.ground_pos[0]), y: Number(trk.ground_pos[1]) };
    }
    if (Array.isArray(trk.bbox) && trk.bbox.length >= 4) {
      return projectWithHomography(trk.bbox[0] + trk.bbox[2] / 2, trk.bbox[1] + trk.bbox[3], homography, gw, gh, srcW, srcH);
    }
    return null;
  }

  function updateAndPruneTrails(camKey, entries, nowMs) {
    if (lastRenderedCameraId && lastRenderedCameraId !== camKey) {
      trailHistoryByCam.delete(lastRenderedCameraId);
    }
    lastRenderedCameraId = camKey;
    let camMap = trailHistoryByCam.get(camKey);
    if (!camMap) {
      camMap = new Map();
      trailHistoryByCam.set(camKey, camMap);
    }
    entries.forEach(({ key, gp, restricted }) => {
      let pts = camMap.get(key);
      if (!pts) { pts = []; camMap.set(key, pts); }
      const last = pts[pts.length - 1];
      if (last && Math.hypot(gp.x - last.x, gp.y - last.y) <= 1e-4) {
        last.ts = nowMs;
        last.restricted = restricted;
      } else {
        pts.push({ x: gp.x, y: gp.y, ts: nowMs, restricted });
        if (pts.length > MAX_TRAIL_POINTS) pts.splice(0, pts.length - MAX_TRAIL_POINTS);
      }
    });
    const cutoff = nowMs - TRAIL_TTL_MS;
    for (const [k, pts] of camMap.entries()) {
      const fresh = pts.filter((p) => p.ts >= cutoff);
      if (fresh.length === 0) camMap.delete(k);
      else if (fresh.length !== pts.length) camMap.set(k, fresh);
    }
    return camMap;
  }

  function drawGroundTrails(ctx, camMap, g2c) {
    if (!camMap) return;
    camMap.forEach((pts) => {
      if (!Array.isArray(pts) || pts.length < 2) return;
      ctx.beginPath();
      pts.forEach((pt, idx) => {
        const cp = g2c(pt.x, pt.y);
        if (idx === 0) ctx.moveTo(cp.x, cp.y);
        else ctx.lineTo(cp.x, cp.y);
      });
      const isRestricted = Boolean(pts[pts.length - 1]?.restricted);
      ctx.strokeStyle = isRestricted ? 'rgba(239, 68, 68, 0.55)' : 'rgba(16, 185, 129, 0.55)';
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });
  }

  function drawActiveEntities(ctx, homography, gw, gh, g2c, activeCameraId, opts = {}) {
    const tel = typeof window !== 'undefined' ? window.latestTelemetry : null;
    const activeTracks = tel?.active_tracks;
    if (!activeTracks) return;
    if (tel?.camera_id && activeCameraId && tel.camera_id !== activeCameraId) return;
    const calibrated = isHomographyCalibrated(homography);
    const { srcW, srcH } = resolveSourceDimensions(homography, activeCameraId);
    const entries = [];
    activeTracks.forEach((trk, idx) => {
      const gp = resolveTrackGroundPos(trk, homography, gw, gh, srcW, srcH, calibrated);
      if (!gp) return;
      const key = String(trk.id ?? trk.track_id ?? idx);
      entries.push({ trk, key, gp, restricted: trk.category === 'restricted' });
    });
    const camKey = String(activeCameraId || tel?.camera_id || '__default__');
    const nowMs = Number.isFinite(opts?.nowMs) ? opts.nowMs : Date.now();
    const vis = opts?.visibility || {};
    const showTrails = opts?.showTrails !== undefined ? opts.showTrails !== false : vis.trails === true;
    const showBboxes = vis.bboxes !== false;
    const showTrackIds = vis.track_ids !== false;
    const camMap = updateAndPruneTrails(camKey, entries, nowMs);
    if (showTrails) drawGroundTrails(ctx, camMap, g2c);
    if (!showBboxes && !showTrackIds) return;

    entries.forEach(({ trk, gp, restricted }) => {
      const cp = g2c(gp.x, gp.y);
      if (showBboxes) {
        ctx.beginPath();
        ctx.arc(cp.x, cp.y, 6, 0, Math.PI * 2);
        ctx.fillStyle = restricted ? '#ef4444' : '#22c55e';
        ctx.fill();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      if (showTrackIds) {
        ctx.fillStyle = '#f8fafc';
        ctx.font = 'bold 9px Inter, sans-serif';
        ctx.fillText(trk.entity_name || `#${trk.id ?? trk.track_id ?? ''}`, cp.x + 8, cp.y + 3);
      }
    });
  }

  function renderBEVMinimap(canvas, homography, zones, activeCameraId, opts = {}) {
    const calibrated = isHomographyCalibrated(homography);
    if (!opts?.skipBadge) updateScaleBadge(calibrated);
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const cw = canvas.width;
    const ch = canvas.height;
    ctx.clearRect(0, 0, cw, ch);

    ctx.fillStyle = '#0f172a';
    ctx.fillRect(0, 0, cw, ch);

    const margin = 35;
    const innerW = cw - 2 * margin;
    const innerH = ch - 2 * margin;

    const gw = (homography && homography.metric_width) ? homography.metric_width : 10.0;
    const gh = (homography && homography.metric_height) ? homography.metric_height : 10.0;

    const scaleX = innerW / gw;
    const scaleY = innerH / gh;

    const g2c = (gx, gy) => ({
      x: Math.round(margin + gx * scaleX),
      y: Math.round(margin + gy * scaleY),
    });

    drawMetricGrid(ctx, margin, innerW, innerH, gw, gh, cw, ch, g2c);

    ctx.fillStyle = '#00e5ff';
    ctx.font = 'bold 11px Inter, sans-serif';
    const modeTag = calibrated ? `${gw}m x ${gh}m` : 'Pixel Est.';
    ctx.fillText(`BEV: ${activeCameraId || 'N/A'} (${modeTag})`, margin, 20);

    const vis = opts?.visibility || {};
    if (vis.zones !== false) drawProjectedZones(ctx, zones, homography, gw, gh, g2c, activeCameraId, opts);
    if (vis.tripwires !== false) drawProjectedTripwires(ctx, opts?.tripwires, homography, gw, gh, g2c, activeCameraId, opts);
    drawActiveEntities(ctx, homography, gw, gh, g2c, activeCameraId, opts);
  }

  function redrawBEVMinimap(canvas, homography, zones, activeCameraId, opts = {}) {
    renderBEVMinimap(canvas, homography, zones, activeCameraId, { skipBadge: true, ...opts });
  }

  window.BEVMinimap = {
    render: renderBEVMinimap,
    redraw: redrawBEVMinimap,
    clearTrails,
    getTrailHistory,
    isCalibrated: isHomographyCalibrated,
    projectPoint: projectWithHomography,
    resolveSourceDimensions,
  };
})();


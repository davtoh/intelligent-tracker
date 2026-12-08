/**
 * Intelligent Tracker - Canvas HUD Overlay & De-clutter Layout Helper (OBS-085, OBS-090).
 * Provides greedy label-collision separation for De-clutter mode and normalized
 * HUD card rendering at user-configured placement coordinates.
 */

(function () {
  'use strict';

  const DEFAULT_HUD_POSITION = Object.freeze({ x: 0.02, y: 0.02, anchor: 'top-left' });
  const STORAGE_PREFIX = 'it_canvas_hud_pos_';
  const _positions = new Map();

  function clamp01(val, fallback) {
    const num = Number(val);
    if (!Number.isFinite(num)) return fallback;
    return Math.min(1, Math.max(0, num));
  }

  function clampHudPosition(pos) {
    if (!pos || typeof pos !== 'object') return { ...DEFAULT_HUD_POSITION };
    return {
      x: Number(clamp01(pos.x, DEFAULT_HUD_POSITION.x).toFixed(4)),
      y: Number(clamp01(pos.y, DEFAULT_HUD_POSITION.y).toFixed(4)),
      anchor: String(pos.anchor || 'top-left'),
    };
  }

  function getHudPosition(cameraId) {
    const key = String(cameraId || 'default');
    if (_positions.has(key)) return { ..._positions.get(key) };
    try {
      const raw = window.localStorage?.getItem(`${STORAGE_PREFIX}${key}`);
      if (raw) {
        const parsed = clampHudPosition(JSON.parse(raw));
        _positions.set(key, parsed);
        return { ...parsed };
      }
    } catch (e) { console.debug('HUD position localStorage read skipped:', e); }
    return { ...DEFAULT_HUD_POSITION };
  }

  function setHudPosition(cameraId, pos) {
    const key = String(cameraId || 'default');
    const clean = clampHudPosition(pos);
    _positions.set(key, clean);
    try {
      window.localStorage?.setItem(`${STORAGE_PREFIX}${key}`, JSON.stringify(clean));
    } catch (e) { console.debug('HUD position localStorage write skipped:', e); }
    return { ...clean };
  }

  function buildCompactLabel(track, vis, labelPrefix) {
    const base = track.entity_name || track.identity_label || track.label || 'obj';
    const shortBase = base.length > 14 ? `${base.slice(0, 12)}…` : base;
    const tid = track.id ?? track.track_id;
    const parts = [String(labelPrefix || '') + shortBase];
    if (vis.track_ids && tid != null) parts.push(`#${tid}`);
    if (vis.dwell_timers && track.dwell_time != null && Number(track.dwell_time) >= 1) {
      parts.push(`${Math.round(Number(track.dwell_time))}s`);
    }
    return parts.join(' ');
  }

  function rectsOverlap(a, b, pad = 2) {
    return !(a.x + a.w + pad <= b.x || b.x + b.w + pad <= a.x || a.y + a.h + pad <= b.y || b.y + b.h + pad <= a.y);
  }

  function resolveDeclutteredLabels(tracks, transform, options = {}) {
    if (!options.declutter || !Array.isArray(tracks) || tracks.length === 0) return null;
    const vis = options.visibility || {};
    const ox = transform?.offsetX || 0, oy = transform?.offsetY || 0;
    const sx = transform?.scaleX ?? 1, sy = transform?.scaleY ?? 1;
    const maxW = transform?.renderW || 1280, maxH = transform?.renderH || 720;
    const labelH = 18;

    const items = tracks.map((track, index) => {
      const [bx = 0, by = 0] = Array.isArray(track?.bbox) ? track.bbox : [0, 0];
      const text = buildCompactLabel(track, vis, options.labelPrefix);
      const w = Math.max(46, Math.round(text.length * 6.5) + 12);
      const x = Math.min(Math.max(ox, ox + bx * sx), Math.max(ox, ox + maxW - w));
      const y = Math.max(oy, oy + by * sy - labelH);
      return { index, text, x, y, w, h: labelH };
    }).sort((a, b) => a.y - b.y || a.x - b.x);

    const placed = [];
    const result = new Map();
    items.forEach((item) => {
      let curY = item.y;
      for (let step = 0; step < 10; step += 1) {
        const probe = { x: item.x, y: curY, w: item.w, h: item.h };
        const hit = placed.find((p) => rectsOverlap(probe, p, 2));
        if (!hit) break;
        const nextUp = hit.y - item.h - 2;
        const nextDown = hit.y + hit.h + 2;
        curY = nextUp >= oy ? nextUp : Math.min(oy + maxH - item.h, nextDown);
      }
      const finalRect = { x: item.x, y: Math.max(oy, curY), w: item.w, h: item.h, text: item.text, compact: true };
      placed.push(finalRect);
      result.set(item.index, finalRect);
    });
    return result;
  }

  function resolveHudCardRect(pos, cardW, cardH, renderW, renderH) {
    const clean = clampHudPosition(pos);
    const w = Math.max(16, Number(renderW) || 640);
    const h = Math.max(16, Number(renderH) || 480);
    const scale = w > 800 ? w / 640 : 1;
    const cw = Math.min(Math.max(16, w - 8), Math.round((Number(cardW) || 176) * scale));
    const ch = Math.min(Math.max(16, h - 8), Math.round((Number(cardH) || 42) * scale));
    const px = Math.min(Math.max(4, Math.round(clean.x * w)), Math.max(4, w - cw - 4));
    const py = Math.min(Math.max(4, Math.round(clean.y * h)), Math.max(4, h - ch - 4));
    return { x: px, y: py, width: cw, height: ch, scale, position: clean };
  }

  function drawCanvasHud(ctx, scene = {}) {
    if (!ctx) return null;
    const transform = scene.transform || {};
    const renderW = transform.renderW || scene.clearWidth || 640;
    const renderH = transform.renderH || scene.clearHeight || 480;
    const pos = clampHudPosition(scene.hudPosition || getHudPosition(scene.cameraId));
    const trackCount = Array.isArray(scene.tracks) ? scene.tracks.length : 0;
    const zoneCount = Array.isArray(scene.zones) ? scene.zones.length : 0;
    const fps = scene.telemetry?.fps != null ? `${Number(scene.telemetry.fps).toFixed(1)} FPS` : 'LIVE';
    const title = scene.cameraName || scene.cameraId || 'Canvas';
    const line1 = `${title} • ${fps}`;
    const clock = window.WallClock?.formatClock?.(scene.telemetry?.timestamp) || '';
    const line2 = `Tracks: ${trackCount}${zoneCount ? ` • Zones: ${zoneCount}` : ''}${clock ? ` • ${clock}` : ''}`;

    const rawW = Math.min(renderW - 12, Math.max(176, Math.max(line1.length, line2.length) * 6.8 + 20));
    const rect = resolveHudCardRect(pos, rawW, 42, renderW, renderH);
    const { x: px, y: py, width: cardW, height: cardH } = rect;
    const hub = scene.hub || window.HudHubManager?.getHub?.(scene.cameraId, 'canvas_hub');
    const colors = window.HubStyleHelper?.resolveRenderColors?.(hub, {
      bg_color: '#0f172a',
      bg_opacity: 0.78,
      text_color: '#f8fafc',
      sub_text_color: '#94a3b8',
      stroke_color: 'rgba(56, 189, 248, 0.55)',
    }) || {
      fillStyle: 'rgba(15, 23, 42, 0.78)',
      strokeStyle: 'rgba(56, 189, 248, 0.55)',
      textColor: '#f8fafc',
      subTextColor: '#94a3b8',
    };

    ctx.save();
    ctx.fillStyle = colors.fillStyle;
    ctx.strokeStyle = colors.strokeStyle;
    ctx.lineWidth = 1;
    ctx.fillRect(px, py, cardW, cardH);
    ctx.strokeRect(px, py, cardW, cardH);
    ctx.fillStyle = colors.textColor;
    ctx.font = 'bold 11px Inter, sans-serif';
    ctx.textBaseline = 'top';
    ctx.fillText(line1, px + 10, py + 7);
    ctx.fillStyle = colors.subTextColor;
    ctx.font = '11px Inter, sans-serif';
    ctx.fillText(line2, px + 10, py + 23);
    ctx.restore();
    return { x: px, y: py, width: cardW, height: cardH, position: pos };
  }

  window.CanvasHudOverlay = {
    DEFAULT_HUD_POSITION,
    clampHudPosition,
    getHudPosition,
    setHudPosition,
    resolveDeclutteredLabels,
    resolveHudCardRect,
    drawCanvasHud,
  };
})();

/**
 * Intelligent Tracker - Studio Interactive Canvas HUD Placement Tool (OBS-090).
 * Allows operators to click or drag to position the Canvas Boxes Top HUD card
 * in normalized [0..1] coordinates with corner snap hints and backend persistence.
 */

(function () {
  'use strict';

  const SNAP_MARGIN = 0.02;
  const SNAP_THRESHOLD = 0.045;
  let _dragging = false;
  let _previewPos = null;
  let _hoverPos = null;
  let _activeHubId = 'canvas_hub';

  function setActiveHub(hubId) {
    _activeHubId = String(hubId || 'canvas_hub');
    _previewPos = null;
    _hoverPos = null;
    return _activeHubId;
  }

  function getActiveHub() {
    return _activeHubId;
  }

  function clampNormalized(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return SNAP_MARGIN;
    return Math.min(1, Math.max(0, n));
  }

  function snapToCorner(nx, ny) {
    let x = clampNormalized(nx);
    let y = clampNormalized(ny);
    let anchor = 'custom';
    if (x <= SNAP_THRESHOLD) { x = SNAP_MARGIN; anchor = 'left'; }
    else if (x >= 1 - SNAP_THRESHOLD) { x = 1 - SNAP_MARGIN; anchor = 'right'; }
    if (y <= SNAP_THRESHOLD) { y = SNAP_MARGIN; anchor = anchor === 'right' ? 'top-right' : 'top-left'; }
    else if (y >= 1 - SNAP_THRESHOLD) { y = 1 - SNAP_MARGIN; anchor = anchor === 'right' ? 'bottom-right' : 'bottom-left'; }
    return { x: Number(x.toFixed(4)), y: Number(y.toFixed(4)), anchor };
  }

  function pointToNormalized(pt, canvas) {
    const w = canvas?.width || 640;
    const h = canvas?.height || 480;
    return snapToCorner((pt?.x || 0) / w, (pt?.y || 0) / h);
  }

  async function savePosition(cameraId, pos, hubId) {
    const clean = snapToCorner(pos.x, pos.y);
    const targetHub = String(hubId || _activeHubId || 'canvas_hub');
    if (window.HudHubManager?.saveHubPosition) {
      await window.HudHubManager.saveHubPosition(cameraId, targetHub, clean);
    } else {
      window.CanvasHudOverlay?.setHudPosition?.(cameraId, clean);
      if (cameraId && typeof fetch === 'function') {
        try {
          await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/overlays`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ hud_position: clean }),
          });
        } catch (err) {
          console.warn('Failed to persist hud_position:', err);
        }
      }
    }
    const label = window.HudHubManager?.getHub?.(cameraId, targetHub)?.label || 'HUD';
    window.showToast?.('HUD Position Saved', `Placed ${label} at (${Math.round(clean.x * 100)}%, ${Math.round(clean.y * 100)}%).`, 'success');
    return clean;
  }

  function onMouseDown(pt, canvas) {
    _dragging = true;
    _previewPos = pointToNormalized(pt, canvas);
    return _previewPos;
  }

  function onMouseMove(pt, canvas) {
    const next = pointToNormalized(pt, canvas);
    if (!_dragging) {
      _hoverPos = next;
      return null;
    }
    _previewPos = next;
    return _previewPos;
  }

  async function onMouseUp(pt, canvas, cameraId, hubId) {
    if (!_dragging && !_previewPos) return null;
    const finalPos = pt ? pointToNormalized(pt, canvas) : _previewPos;
    _dragging = false;
    _previewPos = finalPos;
    _hoverPos = null;
    return savePosition(cameraId, finalPos, hubId);
  }

  function drawPreview(ctx, canvas, cameraId, cursorPt) {
    if (!ctx || !canvas) return;
    const w = canvas.width || 640, h = canvas.height || 480;
    const hub = window.HudHubManager?.getHub?.(cameraId, _activeHubId);
    const pos = _previewPos
      || (cursorPt ? pointToNormalized(cursorPt, canvas) : null)
      || _hoverPos
      || (hub ? { x: hub.x, y: hub.y, anchor: hub.anchor } : null)
      || window.CanvasHudOverlay?.getHudPosition?.(cameraId)
      || { x: SNAP_MARGIN, y: SNAP_MARGIN, anchor: 'top-left' };
    const title = hub?.label || 'Canvas HUD';

    const rawW = Math.min(w - 12, Math.max(180, Math.round(title.length * 7 + 72)));
    const rect = window.CanvasHudOverlay?.resolveHudCardRect?.(pos, rawW, 42, w, h);
    const cardW = rect ? rect.width : rawW;
    const cardH = rect ? rect.height : 42;
    const px = rect ? rect.x : Math.round(4 + clampNormalized(pos.x) * Math.max(0, w - cardW - 8));
    const py = rect ? rect.y : Math.round(4 + clampNormalized(pos.y) * Math.max(0, h - cardH - 8));

    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.fillStyle = 'rgba(14, 165, 233, 0.22)';
    ctx.strokeStyle = '#38bdf8';
    ctx.lineWidth = 2;
    ctx.fillRect(px, py, cardW, cardH);
    ctx.strokeRect(px, py, cardW, cardH);
    ctx.setLineDash([]);
    ctx.fillStyle = '#e0f2fe';
    ctx.font = 'bold 11px Inter, sans-serif';
    ctx.textBaseline = 'top';
    ctx.fillText(`📍 ${title} (${pos.anchor})`, px + 10, py + 8);
    ctx.fillStyle = '#bae6fd';
    ctx.font = '10px Inter, sans-serif';
    ctx.fillText(`x: ${Math.round(pos.x * 100)}% • y: ${Math.round(pos.y * 100)}%`, px + 10, py + 24);
    ctx.restore();
  }

  window.StudioHudTool = {
    setActiveHub,
    getActiveHub,
    clampNormalized,
    snapToCorner,
    pointToNormalized,
    savePosition,
    onMouseDown,
    onMouseMove,
    onMouseUp,
    drawPreview,
    clearHover: () => { _hoverPos = null; },
    isDragging: () => _dragging,
  };
})();

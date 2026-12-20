/**
 * Intelligent Tracker - Direct Studio Canvas HUB Drag-Reposition Helper (OBS-140).
 * Enables idle-mode hit-testing and drag-repositioning for built-in (`canvas_hub`,
 * `bev_hub`, `preview_hub`) and custom HUBs directly on `#studio-drawing-canvas`.
 */
(function () {
  'use strict';

  const HIT_PAD = 4;
  let _scene = { activeCamera: null, mode: 'idle', overlayVisibility: {}, width: 640, height: 480 };
  let _drag = null;

  function clamp01(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return 0.02;
    return Number(Math.min(1, Math.max(0, n)).toFixed(4));
  }

  function syncScene(canvas, saved, mode) {
    _scene = {
      activeCamera: saved?.activeCamera || null,
      mode: mode || 'idle',
      overlayVisibility: saved?.overlayVisibility || {},
      width: canvas?.width || 640,
      height: canvas?.height || 480,
    };
  }

  function computeHubRect(hub, renderW, renderH) {
    const w = Math.max(16, Number(renderW) || 640);
    const h = Math.max(16, Number(renderH) || 480);
    let rawW = 176;
    let rawH = 42;
    if (hub.id === 'bev_hub' || hub.id === 'preview_hub') {
      rawW = 150;
      rawH = 36;
    } else if (hub.kind === 'custom') {
      const text = hub.label || hub.id;
      const dtype = hub.display_type || 'label';
      const padX = dtype === 'title' ? 12 : (dtype === 'tag' ? 9 : 10);
      rawH = dtype === 'title' ? 30 : (dtype === 'tag' ? 22 : 26);
      rawW = Math.min(w - 12, Math.max(72, Math.round(text.length * (dtype === 'title' ? 7.6 : 6.6)) + padX * 2));
    }
    if (window.CanvasHudOverlay?.resolveHudCardRect) {
      return window.CanvasHudOverlay.resolveHudCardRect(hub, rawW, rawH, w, h);
    }
    const px = Math.min(Math.max(4, Math.round(clamp01(hub.x) * w)), Math.max(4, w - rawW - 4));
    const py = Math.min(Math.max(4, Math.round(clamp01(hub.y) * h)), Math.max(4, h - rawH - 4));
    return { x: px, y: py, width: rawW, height: rawH };
  }

  function canEditHubs() {
    return window.AuthSession?.isAdmin?.() !== false;
  }

  function hitTestHub(pt, canvas) {
    if (!canEditHubs()) return null;
    if (!pt || _scene.mode !== 'idle' || !_scene.activeCamera) return null;
    if (_scene.overlayVisibility?.hud === false) return null;
    const hubs = window.HudHubManager?.getHubs?.(_scene.activeCamera);
    if (!hubs || typeof hubs !== 'object') return null;
    const w = canvas?.width || _scene.width || 640;
    const h = canvas?.height || _scene.height || 480;
    const ordered = [
      ...Object.values(hubs).filter((item) => item?.kind === 'custom').reverse(),
      hubs.preview_hub,
      hubs.bev_hub,
      hubs.canvas_hub,
    ].filter((item) => item && item.visible !== false);

    for (let i = 0; i < ordered.length; i += 1) {
      const hub = ordered[i];
      const rect = computeHubRect(hub, w, h);
      if (
        pt.x >= rect.x - HIT_PAD && pt.x <= rect.x + rect.width + HIT_PAD
        && pt.y >= rect.y - HIT_PAD && pt.y <= rect.y + rect.height + HIT_PAD
      ) {
        return { hub, rect };
      }
    }
    return null;
  }

  function onPointerDown(pt, canvas) {
    if (!canEditHubs()) { _drag = null; return false; }
    const hit = hitTestHub(pt, canvas);
    if (!hit) return false;
    _drag = {
      hubId: hit.hub.id,
      cameraId: _scene.activeCamera,
      offsetX: pt.x - hit.rect.x,
      offsetY: pt.y - hit.rect.y,
      rectW: hit.rect.width,
      rectH: hit.rect.height,
      moved: false,
      lastPos: { x: hit.hub.x, y: hit.hub.y, anchor: hit.hub.anchor || 'custom' },
    };
    return true;
  }

  function computeDraggedPos(pt, canvas) {
    const w = Math.max(16, canvas?.width || _scene.width || 640);
    const h = Math.max(16, canvas?.height || _scene.height || 480);
    const rawX = Math.min(Math.max(4, pt.x - _drag.offsetX), Math.max(4, w - _drag.rectW - 4));
    const rawY = Math.min(Math.max(4, pt.y - _drag.offsetY), Math.max(4, h - _drag.rectH - 4));
    return { x: clamp01(rawX / w), y: clamp01(rawY / h), anchor: 'custom' };
  }

  function onPointerMove(pt, canvas) {
    if (!canEditHubs()) { _drag = null; return false; }
    if (!_drag || !pt) return false;
    const nextPos = computeDraggedPos(pt, canvas);
    _drag.moved = true;
    _drag.lastPos = nextPos;
    window.HudHubManager?.setHubs?.(
      _drag.cameraId,
      { [_drag.hubId]: { x: nextPos.x, y: nextPos.y, anchor: nextPos.anchor } },
      { syncDom: false, refreshPills: false, emit: false },
    );
    window.Studio?.drawOverlay?.();
    return true;
  }

  function onPointerUp(pt, canvas) {
    if (!canEditHubs()) { _drag = null; return false; }
    if (!_drag) return false;
    const active = _drag;
    const finalPos = pt && active.moved
      ? computeDraggedPos(pt, canvas)
      : active.lastPos;
    _drag = null;
    if (active.moved && finalPos) {
      const snapped = window.StudioHudTool?.snapToCorner
        ? window.StudioHudTool.snapToCorner(finalPos.x, finalPos.y)
        : finalPos;
      window.HudHubManager?.saveHubPosition?.(active.cameraId, active.hubId, snapped);
    }
    window.Studio?.drawOverlay?.();
    return true;
  }

  function drawDragOutline(ctx, canvas) {
    if (!_drag || !ctx) return;
    const hub = window.HudHubManager?.getHub?.(_drag.cameraId, _drag.hubId);
    if (!hub) return;
    const rect = computeHubRect(hub, canvas?.width || _scene.width, canvas?.height || _scene.height);
    ctx.save();
    ctx.setLineDash?.([4, 3]);
    ctx.strokeStyle = '#22d3ee';
    ctx.lineWidth = 2;
    ctx.strokeRect(rect.x - 2, rect.y - 2, rect.width + 4, rect.height + 4);
    ctx.restore();
  }

  window.StudioHubDrag = {
    syncScene,
    computeHubRect,
    hitTestHub,
    onPointerDown,
    onPointerMove,
    onPointerUp,
    drawDragOutline,
    isDragging: () => Boolean(_drag),
    cancelDrag: () => { _drag = null; },
  };
})();

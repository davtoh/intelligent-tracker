/**
 * Intelligent Tracker - Live Monitor Draggable HUD Reposition Mode (OBS-119, OBS-121).
 * Lets operators toggle Reposition HUDs mode on #live to drag Canvas HUB, BEV HUB,
 * Preview HUB, and custom_* HUBs directly over the viewport without colliding with
 * RoiDrawTagger or track hover tooltips, persisting immediately to #studio and backend.
 */
(function () {
  'use strict';

  let _active = false;
  let _bound = false;
  let _drag = null;

  const el = (id) => (typeof document !== 'undefined' ? document.getElementById(id) : null);

  function resolveCameraId() {
    return window.App?.getActiveCameraId?.() || el('active-camera-select')?.value || null;
  }

  function clamp01(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return 0.02;
    return Number(Math.min(1, Math.max(0, n)).toFixed(4));
  }

  function clientToNormalized(clientX, clientY, container) {
    const rect = typeof container?.getBoundingClientRect === 'function'
      ? container.getBoundingClientRect()
      : { left: 0, top: 0, width: 640, height: 480 };
    const w = rect.width > 0 ? rect.width : 640;
    const h = rect.height > 0 ? rect.height : 480;
    const nx = clamp01((clientX - (rect.left || 0)) / w);
    const ny = clamp01((clientY - (rect.top || 0)) / h);
    if (window.StudioHudTool?.snapToCorner) return window.StudioHudTool.snapToCorner(nx, ny);
    return { x: nx, y: ny, anchor: 'custom' };
  }

  function hideTrackTooltip() {
    const tip = el('track-tooltip');
    if (tip?.style) tip.style.display = 'none';
  }

  function syncButtonAndLayer() {
    const btn = el('btn-live-reposition-huds');
    if (btn) {
      btn.setAttribute?.('aria-pressed', _active ? 'true' : 'false');
      btn.classList?.toggle?.('active', _active);
    }
    const layer = el('live-hud-reposition-layer');
    if (layer) layer.hidden = !_active;
    if (_active) {
      hideTrackTooltip();
      renderHandles();
    }
  }

  function attachHandleDrag(handle, hub, layer) {
    handle.addEventListener?.('pointerdown', (e) => {
      if (e.button != null && e.button !== 0) return;
      e.stopPropagation?.();
      e.preventDefault?.();
      _drag = { hubId: hub.id, pointerId: e.pointerId, handle, lastPos: { x: hub.x, y: hub.y, anchor: hub.anchor } };
      handle.setPointerCapture?.(e.pointerId);
      handle.classList?.add?.('is-dragging');
      hideTrackTooltip();
    });

    handle.addEventListener?.('pointermove', (e) => {
      if (!_drag || _drag.hubId !== hub.id) return;
      e.stopPropagation?.();
      const pos = clientToNormalized(e.clientX, e.clientY, layer);
      _drag.lastPos = pos;
      if (handle.style) {
        handle.style.left = `${Math.round(pos.x * 1000) / 10}%`;
        handle.style.top = `${Math.round(pos.y * 1000) / 10}%`;
      }
      hideTrackTooltip();
    });

    const finishDrag = async (e) => {
      if (!_drag || _drag.hubId !== hub.id) return;
      e.stopPropagation?.();
      const pos = e.clientX != null && e.clientY != null
        ? clientToNormalized(e.clientX, e.clientY, layer)
        : _drag.lastPos;
      if (e.pointerId != null) handle.releasePointerCapture?.(e.pointerId);
      handle.classList?.remove?.('is-dragging');
      _drag = null;
      const camId = resolveCameraId();
      if (window.HudHubManager?.saveHubPosition) {
        await window.HudHubManager.saveHubPosition(camId, hub.id, pos);
      } else if (hub.id === 'canvas_hub') {
        window.CanvasHudOverlay?.setHudPosition?.(camId, pos);
      }
      renderHandles();
    };

    handle.addEventListener?.('pointerup', finishDrag);
    handle.addEventListener?.('pointercancel', () => {
      if (_drag && _drag.hubId === hub.id) {
        handle.classList?.remove?.('is-dragging');
        _drag = null;
      }
    });
  }

  function renderHandles() {
    const layer = el('live-hud-reposition-layer');
    if (!layer || !_active) return;
    const camId = resolveCameraId();
    const hubs = window.HudHubManager?.getHubs?.(camId) || {
      canvas_hub: { id: 'canvas_hub', label: 'Canvas HUB', x: 0.02, y: 0.02, anchor: 'top-left', visible: true },
    };
    layer.innerHTML = '';
    Object.values(hubs).forEach((hub) => {
      const handle = document.createElement('div');
      handle.className = 'live-hud-drag-handle';
      if (hub.visible === false) handle.classList?.add?.('is-hidden-hub');
      handle.setAttribute?.('data-hub-id', hub.id);
      if (handle.dataset) handle.dataset.hubId = hub.id;
      if (handle.style) {
        handle.style.left = `${Math.round(clamp01(hub.x) * 1000) / 10}%`;
        handle.style.top = `${Math.round(clamp01(hub.y) * 1000) / 10}%`;
      }
      handle.textContent = `✥ ${hub.label || hub.id} (${Math.round(hub.x * 100)}%, ${Math.round(hub.y * 100)}%)`;
      attachHandleDrag(handle, hub, layer);
      layer.appendChild(handle);
    });
  }

  function setActive(next) {
    _active = Boolean(next);
    if (!_active) _drag = null;
    syncButtonAndLayer();
    return _active;
  }

  function toggle() { return setActive(!_active); }
  function isActive() { return _active; }

  function init() {
    if (_bound || typeof document === 'undefined') return;
    _bound = true;
    el('btn-live-reposition-huds')?.addEventListener?.('click', () => toggle());
    el('active-camera-select')?.addEventListener?.('change', () => { if (_active) renderHandles(); });
    window.addEventListener?.('hud-hubs-changed', () => { if (_active && !_drag) renderHandles(); });
    syncButtonAndLayer();
  }

  window.LiveHudReposition = { isActive, setActive, toggle, renderHandles, init };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }
})();

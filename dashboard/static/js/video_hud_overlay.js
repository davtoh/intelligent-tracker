/**
 * Video-Scoped HUD Overlay, Reposition Handles & Library HUD Filters
 * (OBS-148, OBS-150, OBS-161).
 *
 * - Enriches VideoLibraryFilters with HUD title/label/tag search & `hud_tag` grouping.
 * - Loads `/api/video-scenarios/{filename}` and renders video-scoped zones,
 *   tripwires, and time-resolved `hud_timeline` HUBs on `#scrubber-overlay-canvas`.
 * - Provides draggable HUB reposition handles inside `#video-hud-reposition-layer`
 *   persisted via `PUT /api/videos/{filename}/metadata/hubs`.
 */
(function initVideoHudOverlay() {
  let _cache = new Map(), _inflight = new Map(), _vpObserver = null, _observedViewport = null;
  let _activeFilename = null, _repositionActive = false, _initialized = false, _filtersWrapped = false, _scrubberWrapped = false;

  function escapeHtml(value) {
    return String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function resolveHubsAtTime(scenario, currentTime) {
    if (!scenario || typeof scenario !== 'object') return {};
    const timeline = Array.isArray(scenario.hud_timeline) ? scenario.hud_timeline : [];
    if (timeline.length > 0) {
      const t = Number.isFinite(Number(currentTime)) ? Number(currentTime) : 0;
      let lo = 0, hi = timeline.length - 1, best = 0;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if (Number(timeline[mid]?.time || 0) <= t + 0.001) { best = mid; lo = mid + 1; }
        else hi = mid - 1;
      }
      const chosen = timeline[best];
      if (chosen?.hubs && typeof chosen.hubs === 'object') return chosen.hubs;
    }
    return (scenario.hubs && typeof scenario.hubs === 'object') ? scenario.hubs : {};
  }

  function hasRenderableScenario(filename) {
    const key = String(filename || _activeFilename || '').trim();
    const sc = _cache.get(key);
    if (!sc) return false;
    const hasZones = Array.isArray(sc.zones) && sc.zones.some((z) => z && z.active !== false);
    const hasTw = Array.isArray(sc.tripwires) && sc.tripwires.some((t) => t && t.active !== false);
    const hubs = resolveHubsAtTime(sc, 0);
    const hasCustomOrMeta = Boolean(sc.has_video_metadata) && Object.values(hubs).some((h) => h && h.visible !== false);
    return hasZones || hasTw || hasCustomOrMeta;
  }

  async function loadScenario(filename, opts = {}) {
    const clean = String(filename || '').trim();
    if (!clean) return null;
    _activeFilename = clean;
    if (!opts.force && _cache.has(clean)) {
      window.ScrubberOverlay?.render?.(true);
      if (_repositionActive) renderRepositionHandles();
      return _cache.get(clean);
    }
    if (!opts.force && _inflight.has(clean)) return _inflight.get(clean);
    const req = (async () => {
      try {
        const res = await fetch(`/api/video-scenarios/${encodeURIComponent(clean)}`);
        if (!res.ok) return null;
        const data = await res.json();
        _cache.set(clean, data);
        if (_activeFilename === clean) {
          window.ScrubberOverlay?.render?.(true);
          if (_repositionActive) renderRepositionHandles();
        }
        return data;
      } catch (err) {
        console.warn('VideoHudOverlay: failed to load video scenario', err);
        return null;
      } finally {
        _inflight.delete(clean);
      }
    })();
    _inflight.set(clean, req);
    return req;
  }

  function invalidate(filename) {
    if (!filename) { _cache.clear(); return; }
    const clean = String(filename).trim();
    _cache.delete(clean);
    if (_activeFilename === clean) loadScenario(clean, { force: true });
  }

  function drawCustomVideoHub(ctx, hub, box) {
    if (!hub || hub.visible === false || hub.id === 'canvas_hub' || hub.kind === 'bev_hub' || hub.kind === 'preview_hub') return;
    const label = String(hub.label || hub.title || hub.id || 'HUB').trim();
    if (!label) return;
    const colors = window.HubStyleHelper?.resolveRenderColors?.(hub, { bg_color: '#0f172a', bg_opacity: 0.82, text_color: '#f8fafc' })
      || { fillStyle: 'rgba(15,23,42,0.82)', strokeStyle: 'rgba(148,163,184,0.45)', textColor: '#f8fafc' };
    const x = box.offsetX + Math.max(0, Math.min(0.95, Number(hub.x) || 0.02)) * box.renderW;
    const y = box.offsetY + Math.max(0, Math.min(0.95, Number(hub.y) || 0.02)) * box.renderH;
    ctx.save();
    ctx.font = '600 12px Inter, system-ui, sans-serif';
    const cardW = Math.min(Math.max(88, Math.ceil(ctx.measureText(label).width) + 22), Math.max(96, box.renderW - 12));
    const cardH = 26;
    const drawX = Math.max(box.offsetX + 4, Math.min(box.offsetX + box.renderW - cardW - 4, x));
    const drawY = Math.max(box.offsetY + 4, Math.min(box.offsetY + box.renderH - cardH - 4, y));
    ctx.fillStyle = colors.fillStyle; ctx.strokeStyle = colors.strokeStyle; ctx.lineWidth = 1;
    ctx.beginPath();
    if (typeof ctx.roundRect === 'function') ctx.roundRect(drawX, drawY, cardW, cardH, 6);
    else ctx.rect(drawX, drawY, cardW, cardH);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = colors.textColor; ctx.textBaseline = 'middle';
    ctx.fillText(label, drawX + 10, drawY + cardH / 2);
    ctx.restore();
  }

  function renderOnScrubberCanvas(ctx, opts) {
    if (!ctx || !opts) return;
    const key = String(opts.filename || _activeFilename || '').trim();
    const sc = _cache.get(key);
    if (!sc) return;
    const u = window.UnifiedCanvasOverlay;
    const vis = opts.visibility || {};
    const sx = (opts.videoW && opts.renderW) ? (opts.renderW / opts.videoW) : 1;
    const sy = (opts.videoH && opts.renderH) ? (opts.renderH / opts.videoH) : 1;
    const transform = {
      offsetX: opts.offsetX || 0, offsetY: opts.offsetY || 0,
      scaleX: sx, scaleY: sy, renderW: opts.renderW || 0, renderH: opts.renderH || 0,
    };
    if (vis.zones !== false && Array.isArray(sc.zones) && sc.zones.length > 0 && u?.drawZones) {
      u.drawZones(ctx, sc.zones, transform, { showInactive: false });
    }
    if (vis.tripwires !== false && Array.isArray(sc.tripwires) && sc.tripwires.length > 0 && u?.drawTripwires) {
      u.drawTripwires(ctx, sc.tripwires, transform, { showInactive: false });
    }
    if (vis.hud_bar === false) return;
    const hubs = resolveHubsAtTime(sc, opts.currentTime);
    const canvasHub = hubs.canvas_hub;
    if (sc.has_video_metadata && canvasHub && canvasHub.visible !== false && window.CanvasHudOverlay?.drawCanvasHud) {
      window.CanvasHudOverlay.drawCanvasHud(ctx, {
        cameraId: key, cameraName: canvasHub.label || key, hub: canvasHub,
        hudPosition: { x: canvasHub.x, y: canvasHub.y, anchor: canvasHub.anchor || 'top-left' },
        transform, tracks: [], visibility: vis,
      });
    }
    Object.values(hubs).forEach((hub) => drawCustomVideoHub(ctx, hub, transform));
  }

  function _ensureViewportObserver(viewport, video) {
    if (typeof ResizeObserver !== 'function' || !viewport || _observedViewport === viewport) return;
    _vpObserver?.disconnect?.();
    _observedViewport = viewport;
    _vpObserver = new ResizeObserver(() => { if (_repositionActive) syncRepositionLayer(); });
    _vpObserver.observe(viewport);
    if (video && video !== viewport) _vpObserver.observe(video);
  }
  function syncRepositionLayer() {
    const layer = document.getElementById('video-hud-reposition-layer');
    const video = document.getElementById('scrubber-video-player');
    const viewport = layer?.parentElement;
    if (!layer || !video || !viewport) return null;
    _ensureViewportObserver(viewport, video);
    const vpRect = viewport.getBoundingClientRect();
    const vRect = video.getBoundingClientRect();
    if (!vpRect.width || !vpRect.height || !vRect.width || !vRect.height) return null;
    const box = window.UnifiedCanvasOverlay?.computeContainBox?.(vRect, vpRect, video.videoWidth || vRect.width, video.videoHeight || vRect.height)
      || { offsetX: vRect.left - vpRect.left, offsetY: vRect.top - vpRect.top, renderW: vRect.width, renderH: vRect.height };
    const left = box.offsetX, top = box.offsetY;
    Object.assign(layer.style, { left: `${left}px`, top: `${top}px`, width: `${box.renderW}px`, height: `${box.renderH}px`, right: 'auto', bottom: 'auto' });
    return { left, top, width: box.renderW, height: box.renderH };
  }

  async function persistVideoHubPosition(filename, hubId, pos) {
    const sc = _cache.get(filename);
    if (!sc) return;
    const currentTime = document.getElementById('scrubber-video-player')?.currentTime || 0;
    const hubs = { ...(sc.hubs || {}) };
    const baseHub = { ...(hubs[hubId] || resolveHubsAtTime(sc, currentTime)[hubId] || { id: hubId, kind: 'custom' }) };
    baseHub.x = Math.round(pos.x * 10000) / 10000;
    baseHub.y = Math.round(pos.y * 10000) / 10000;
    hubs[hubId] = baseHub;
    sc.hubs = hubs;
    sc.has_video_metadata = true;
    const payload = { hubs: { [hubId]: baseHub } };
    if (Array.isArray(sc.hud_timeline) && sc.hud_timeline.length > 0) {
      const updatedTimeline = sc.hud_timeline.map((e) => ({
        time: e.time,
        hubs: { ...(e.hubs || {}), [hubId]: { ...(e.hubs?.[hubId] || baseHub), x: baseHub.x, y: baseHub.y } },
      }));
      sc.hud_timeline = updatedTimeline;
      payload.hud_timeline = updatedTimeline;
    }
    window.ScrubberOverlay?.render?.(true);
    try {
      await fetch(`/api/videos/${encodeURIComponent(filename)}/metadata/hubs`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } catch (err) {
      console.warn('VideoHudOverlay: failed to persist video HUB position', err);
    }
  }

  function attachHandleDrag(handle, layer, filename, hub) {
    let dragging = false;
    let startX = 0; let startY = 0;
    let origX = Number(hub.x) || 0.02; let origY = Number(hub.y) || 0.02;
    let curX = origX; let curY = origY;
    handle.addEventListener('pointerdown', (e) => {
      dragging = true;
      startX = e.clientX; startY = e.clientY;
      origX = curX; origY = curY;
      handle.setPointerCapture?.(e.pointerId);
      e.preventDefault();
    });
    handle.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const rect = layer.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      curX = Math.max(0.01, Math.min(0.95, origX + (e.clientX - startX) / rect.width));
      curY = Math.max(0.01, Math.min(0.95, origY + (e.clientY - startY) / rect.height));
      handle.style.left = `${(curX * 100).toFixed(2)}%`;
      handle.style.top = `${(curY * 100).toFixed(2)}%`;
    });
    const finish = (e) => {
      if (!dragging) return;
      dragging = false;
      handle.releasePointerCapture?.(e.pointerId);
      persistVideoHubPosition(filename, hub.id, { x: curX, y: curY });
    };
    handle.addEventListener('pointerup', finish);
    handle.addEventListener('pointercancel', finish);
  }

  function renderRepositionHandles() {
    const layer = document.getElementById('video-hud-reposition-layer');
    if (!layer) return;
    layer.innerHTML = '';
    if (!_repositionActive || !_activeFilename) return;
    syncRepositionLayer();
    const sc = _cache.get(_activeFilename);
    const currentTime = document.getElementById('scrubber-video-player')?.currentTime || 0;
    const hubs = resolveHubsAtTime(sc, currentTime);
    Object.values(hubs).forEach((hub) => {
      if (!hub || hub.visible === false || hub.kind === 'bev_hub' || hub.kind === 'preview_hub') return;
      const el = document.createElement('div');
      el.className = 'live-hud-drag-handle';
      el.dataset.hubId = hub.id;
      el.textContent = `⠿ ${hub.label || hub.title || hub.id}`;
      el.style.left = `${((Number(hub.x) || 0.02) * 100).toFixed(2)}%`;
      el.style.top = `${((Number(hub.y) || 0.02) * 100).toFixed(2)}%`;
      attachHandleDrag(el, layer, _activeFilename, hub);
      layer.appendChild(el);
    });
  }

  function setRepositionActive(active) {
    _repositionActive = Boolean(active);
    const layer = document.getElementById('video-hud-reposition-layer');
    const btn = document.getElementById('btn-video-reposition-huds');
    if (layer) layer.hidden = !_repositionActive;
    if (btn) { btn.setAttribute('aria-pressed', _repositionActive ? 'true' : 'false'); btn.classList?.toggle?.('active', _repositionActive); }
    if (_repositionActive) {
      if (_activeFilename && !_cache.has(_activeFilename)) loadScenario(_activeFilename);
      else renderRepositionHandles();
    } else if (layer) {
      layer.innerHTML = '';
    }
  }

  function wrapVideoLibraryFilters() {
    const vlf = window.VideoLibraryFilters;
    if (!vlf || _filtersWrapped || vlf.__videoHudFiltersWrapped) return;
    _filtersWrapped = true;
    vlf.__videoHudFiltersWrapped = true;
    const origFilter = vlf.filterVideos;
    const origGroup = vlf.groupVideos;
    const origEnhance = vlf.enhanceCardMetadataHtml;

    vlf.filterVideos = function filterVideosWithHud(files, state) {
      const q = String(state?.search ?? state?.query ?? '').trim().toLowerCase();
      if (!q) return origFilter(files, state);
      const baseFiltered = origFilter(files, { ...state, search: '', query: '' });
      return baseFiltered.filter((file) => {
        const hudHay = [
          ...(Array.isArray(file?.hud_titles) ? file.hud_titles : []),
          ...(Array.isArray(file?.hud_labels) ? file.hud_labels : []),
          ...(Array.isArray(file?.hud_tags) ? file.hud_tags : []),
        ].join(' ').toLowerCase();
        if (hudHay.includes(q)) return true;
        return origFilter([file], { ...state, search: q }).length > 0;
      });
    };

    vlf.groupVideos = function groupVideosWithHud(files, groupBy) {
      if (groupBy !== 'hud_tag') return origGroup(files, groupBy);
      const map = new Map();
      (files || []).forEach((file) => {
        const tags = (Array.isArray(file?.hud_tags) && file.hud_tags.length > 0)
          ? file.hud_tags : ['Untagged HUD'];
        tags.forEach((tag) => {
          const key = String(tag);
          if (!map.has(key)) map.set(key, { key, label: `🏷️ ${key}`, items: [] });
          map.get(key).items.push(file);
        });
      });
      return Array.from(map.values());
    };

    vlf.enhanceCardMetadataHtml = function enhanceCardWithHudBadges(html, file) {
      const base = origEnhance(html, file);
      const tags = Array.isArray(file?.hud_tags) ? file.hud_tags : [];
      if (!tags.length && !file?.has_video_metadata) return base;
      const label = tags.length ? tags.slice(0, 2).join(', ') : 'HUD';
      const badge = `<span class="video-meta-badge badge-hud-tag" title="HUD Tags: ${escapeHtml(tags.join(', ') || 'Video Metadata')}">🏷️ ${escapeHtml(label)}</span>`;
      const marker = '<div class="video-meta-badges">';
      return base.includes(marker) ? base.replace(marker, `${marker}${badge}`) : base;
    };
  }

  function wrapScrubberLoader() {
    const so = window.ScrubberOverlay;
    if (!so || _scrubberWrapped || so.__videoHudWrapped) return;
    _scrubberWrapped = true;
    so.__videoHudWrapped = true;
    const origLoad = so.loadDetections;
    so.loadDetections = function loadDetectionsWithScenario(filename, ...rest) {
      if (filename) loadScenario(filename);
      return origLoad ? origLoad.call(this, filename, ...rest) : undefined;
    };
  }

  function init() {
    if (_initialized) return;
    _initialized = true;
    wrapVideoLibraryFilters();
    wrapScrubberLoader();
    document.getElementById('btn-video-reposition-huds')?.addEventListener('click', () => setRepositionActive(!_repositionActive));
    window.addEventListener('video-select-request', (e) => { if (e?.detail?.filename) loadScenario(e.detail.filename); });
    window.addEventListener('resize', () => { if (_repositionActive) syncRepositionLayer(); });
  }

  window.VideoHudOverlay = {
    init, loadScenario, invalidate, resolveHubsAtTime, hasRenderableScenario,
    renderOnScrubberCanvas, setRepositionActive, syncRepositionLayer,
    getScenario: (filename) => _cache.get(String(filename || _activeFilename || '').trim()) || null,
    toggleReposition: () => setRepositionActive(!_repositionActive),
    isRepositionActive: () => _repositionActive,
  };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }
})();

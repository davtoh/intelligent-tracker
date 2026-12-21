/**
 * Intelligent Tracker - Generalized Multi-HUB Overlay Registry (OBS-119, OBS-121, OBS-122).
 * Manages per-camera HUB overlays (`canvas_hub`, `bev_hub`, `preview_hub`, `custom_*`),
 * localStorage + backend `/api/cameras/{id}/overlays` sync, custom HUB canvas rendering,
 * DOM PiP positioning, `#studio-overlay-control-bar` per-HUB pills, and custom HUB popover.
 */
(function () {
  'use strict';

  const STORAGE_PREFIX = 'it_camera_hubs_';
  const DISPLAY_TYPES = ['title', 'label', 'tag'];
  const DEFAULT_HUBS = Object.freeze({
    canvas_hub: Object.freeze({ id: 'canvas_hub', kind: 'canvas_hub', label: 'Canvas HUB', display_type: 'title', x: 0.02, y: 0.02, anchor: 'top-left', visible: true }),
    bev_hub: Object.freeze({ id: 'bev_hub', kind: 'bev_hub', label: 'BEV Minimap', display_type: 'label', x: 0.78, y: 0.68, anchor: 'bottom-right', visible: true }),
    preview_hub: Object.freeze({ id: 'preview_hub', kind: 'preview_hub', label: 'Preview PiP', display_type: 'label', x: 0.72, y: 0.72, anchor: 'bottom-right', visible: true }),
  });

  const _store = new Map();
  let _controlsBound = false;

  const clamp01 = (v, fb) => { const n = Number(v); return Number.isFinite(n) ? Number(Math.min(1, Math.max(0, n)).toFixed(4)) : fb; };
  const camKey = (id) => String(id || 'default');
  const cloneMap = (hubs) => Object.fromEntries(Object.entries(hubs).map(([k, v]) => [k, { ...v, ...(v?.style ? { style: { ...v.style } } : {}) }]));
  const cloneDefaultHubs = () => cloneMap(DEFAULT_HUBS);

  function normalizeHub(id, raw, fallback) {
    const base = fallback || DEFAULT_HUBS[id] || { id, kind: 'custom', label: id, display_type: 'label', x: 0.04, y: 0.16, anchor: 'top-left', visible: true };
    const src = raw && typeof raw === 'object' ? raw : {};
    const style = window.HubStyleHelper?.normalizeStyle ? window.HubStyleHelper.normalizeStyle(src.style, base.style) : (src.style || base.style || null);
    return {
      id, kind: DEFAULT_HUBS[id] ? id : 'custom',
      label: String(src.label ?? base.label ?? id).slice(0, 80),
      display_type: DISPLAY_TYPES.includes(src.display_type) ? src.display_type : base.display_type,
      x: clamp01(src.x, base.x), y: clamp01(src.y, base.y),
      anchor: String(src.anchor || base.anchor || 'top-left'),
      visible: src.visible !== undefined ? Boolean(src.visible) : base.visible !== false,
      ...(style ? { style } : {}),
    };
  }

  function loadStore(cameraId) {
    const key = camKey(cameraId);
    if (_store.has(key)) return _store.get(key);
    const hubs = cloneDefaultHubs();
    let hadSaved = false;
    try {
      const raw = window.localStorage?.getItem(`${STORAGE_PREFIX}${key}`);
      if (raw) {
        hadSaved = true;
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          Object.entries(parsed).forEach(([id, entry]) => {
            if (entry && typeof entry === 'object' && (DEFAULT_HUBS[id] || id.startsWith('custom_'))) {
              hubs[id] = normalizeHub(id, entry, hubs[id]);
            }
          });
        }
      }
    } catch (e) { console.debug('HudHubManager localStorage read skipped:', e); }
    const legacyPos = !hadSaved ? window.CanvasHudOverlay?.getHudPosition?.(key) : null;
    if (legacyPos) hubs.canvas_hub = normalizeHub('canvas_hub', legacyPos, hubs.canvas_hub);
    _store.set(key, hubs);
    return hubs;
  }

  function saveLocal(key, hubs) {
    try { window.localStorage?.setItem(`${STORAGE_PREFIX}${key}`, JSON.stringify(hubs)); }
    catch (e) { console.debug('HudHubManager localStorage write skipped:', e); }
  }

  function emitChanged(cameraId, hubs) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    const detail = { cameraId, hubs: cloneMap(hubs) };
    try {
      window.dispatchEvent(typeof CustomEvent === 'function' ? new CustomEvent('hud-hubs-changed', { detail }) : { type: 'hud-hubs-changed', detail });
    } catch (e) { console.debug('hud-hubs-changed dispatch skipped:', e); }
  }

  function resolveStudioCamera() {
    const sel = typeof document !== 'undefined' ? document.getElementById('studio-camera-select') : null;
    return sel?.value || window.App?.getActiveCameraId?.() || document.getElementById('active-camera-select')?.value || null;
  }
  const isLiveCam = (k) => { const c = window.App?.getActiveCameraId?.() || (typeof document !== 'undefined' ? document.getElementById('active-camera-select')?.value : null); return !c || c === k; };
  const isStudioCam = (k) => { const s = typeof document !== 'undefined' ? document.getElementById('studio-camera-select')?.value : null; return !s || s === k; };

  const getHubs = (cameraId) => cloneMap(loadStore(cameraId));
  const getHub = (cameraId, hubId) => { const h = loadStore(cameraId)[hubId]; return h ? { ...h } : null; };
  const isHubVisible = (cameraId, hubId) => { const h = loadStore(cameraId)[hubId]; return h ? h.visible !== false : true; };

  function setHubs(cameraId, incoming, options = {}) {
    const key = camKey(cameraId), hubs = loadStore(key);
    if (incoming && typeof incoming === 'object') {
      Object.entries(incoming).forEach(([id, entry]) => {
        if (entry === null && id.startsWith('custom_')) { delete hubs[id]; return; }
        if (entry && typeof entry === 'object' && (DEFAULT_HUBS[id] || id.startsWith('custom_'))) hubs[id] = normalizeHub(id, entry, hubs[id]);
      });
    }
    saveLocal(key, hubs);
    if (hubs.canvas_hub) window.CanvasHudOverlay?.setHudPosition?.(key, { x: hubs.canvas_hub.x, y: hubs.canvas_hub.y, anchor: hubs.canvas_hub.anchor });
    if (options.syncDom !== false && isLiveCam(key)) syncDomHubs(key);
    if (options.refreshPills !== false && isStudioCam(key)) renderStudioHubPills(key);
    if (options.emit !== false) emitChanged(key, hubs);
    return cloneMap(hubs);
  }

  async function persistPatch(cameraId, hubsPatch, extra = {}) {
    if (!cameraId || typeof fetch !== 'function') return;
    try {
      await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/overlays`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...extra, hubs: hubsPatch }),
      });
    } catch (err) { console.warn('Failed to persist HUB overlays:', err); }
  }

  function commitAndSync(key, hubs, redraw = true) {
    saveLocal(key, hubs);
    if (isLiveCam(key)) syncDomHubs(key);
    if (isStudioCam(key)) renderStudioHubPills(key);
    emitChanged(key, hubs);
    if (redraw) {
      window.Studio?.drawOverlay?.();
      if (window.InteractiveCanvas?.syncSize && typeof document !== 'undefined') {
        window.InteractiveCanvas.syncSize(document.getElementById('live-stream-img'), document.getElementById('interactive-canvas'));
      } else { window.InteractiveCanvas?.resize?.(); }
    }
  }

  async function saveHubPosition(cameraId, hubId, pos) {
    const key = camKey(cameraId);
    const hubs = loadStore(key);
    const targetId = hubId || 'canvas_hub';
    const updated = normalizeHub(targetId, { ...(hubs[targetId] || {}), x: pos?.x, y: pos?.y, anchor: pos?.anchor }, hubs[targetId]);
    hubs[targetId] = updated;
    const extra = {};
    if (targetId === 'canvas_hub') {
      const hp = { x: updated.x, y: updated.y, anchor: updated.anchor };
      window.CanvasHudOverlay?.setHudPosition?.(key, hp);
      extra.hud_position = hp;
    }
    commitAndSync(key, hubs);
    await persistPatch(cameraId, { [targetId]: updated }, extra);
    return { ...updated };
  }

  async function setHubVisibility(cameraId, hubId, visible) {
    const key = camKey(cameraId);
    const hubs = loadStore(key);
    const updated = { ...(hubs[hubId] || normalizeHub(hubId, {}, null)), visible: Boolean(visible) };
    hubs[hubId] = updated;
    commitAndSync(key, hubs);
    await persistPatch(cameraId, { [hubId]: updated });
    return { ...updated };
  }

  async function upsertCustomHub(cameraId, spec = {}) {
    const key = camKey(cameraId);
    const hubs = loadStore(key);
    const rawId = String(spec.id || '').trim();
    const isBuiltin = Boolean(DEFAULT_HUBS[rawId]);
    const id = isBuiltin || rawId.startsWith('custom_') ? rawId : `custom_${Date.now()}`;
    const updated = normalizeHub(id, { ...spec, id, kind: isBuiltin ? id : 'custom' }, hubs[id]);
    hubs[id] = updated;
    commitAndSync(key, hubs);
    await persistPatch(cameraId, { [id]: updated });
    return { ...updated };
  }

  async function deleteCustomHub(cameraId, hubId) {
    if (!hubId || !String(hubId).startsWith('custom_')) return false;
    const key = camKey(cameraId);
    const hubs = loadStore(key);
    delete hubs[hubId];
    commitAndSync(key, hubs);
    await persistPatch(cameraId, { [hubId]: null });
    return true;
  }

  function drawSingleCustomHub(ctx, hub, renderW, renderH) {
    const text = hub.label || hub.id;
    const dtype = hub.display_type || 'label';
    const font = dtype === 'title' ? 'bold 13px Inter, sans-serif' : (dtype === 'tag' ? 'bold 10px Inter, sans-serif' : '600 11px Inter, sans-serif');
    const padX = dtype === 'title' ? 12 : (dtype === 'tag' ? 9 : 10);
    const cardH = dtype === 'title' ? 30 : (dtype === 'tag' ? 22 : 26);
    const rawW = Math.min(renderW - 12, Math.max(72, Math.round(text.length * (dtype === 'title' ? 7.6 : 6.6)) + padX * 2));
    const rect = window.CanvasHudOverlay?.resolveHudCardRect?.(hub, rawW, cardH, renderW, renderH);
    const px = rect ? rect.x : Math.round(4 + clamp01(hub.x, 0.04) * Math.max(0, renderW - rawW - 8));
    const py = rect ? rect.y : Math.round(4 + clamp01(hub.y, 0.16) * Math.max(0, renderH - cardH - 8));
    const cardW = rect ? rect.width : rawW;

    const strokeDef = dtype === 'title' ? 'rgba(56, 189, 248, 0.75)' : (dtype === 'tag' ? 'rgba(34, 211, 238, 0.8)' : 'rgba(148, 163, 184, 0.55)');
    const colors = window.HubStyleHelper?.resolveRenderColors?.(hub, { bg_color: dtype === 'tag' ? '#06b6d4' : '#0f172a', bg_opacity: dtype === 'tag' ? 0.24 : 0.82, text_color: dtype === 'tag' ? '#cffafe' : '#f8fafc', stroke_color: strokeDef })
      || { fillStyle: dtype === 'tag' ? 'rgba(6, 182, 212, 0.24)' : 'rgba(15, 23, 42, 0.82)', strokeStyle: strokeDef, textColor: dtype === 'tag' ? '#cffafe' : '#f8fafc' };
    ctx.save();
    ctx.fillStyle = colors.fillStyle; ctx.strokeStyle = colors.strokeStyle; ctx.lineWidth = dtype === 'title' ? 1.5 : 1;
    ctx.fillRect(px, py, cardW, cardH); ctx.strokeRect(px, py, cardW, cardH);
    ctx.fillStyle = colors.textColor; ctx.font = font; ctx.textBaseline = 'top';
    ctx.fillText(text, px + padX, py + Math.round((cardH - 12) / 2));
    ctx.restore();
    return { id: hub.id, x: px, y: py, width: cardW, height: cardH };
  }

  function drawCustomHubs(ctx, scene = {}) {
    if (!ctx) return [];
    const hubs = loadStore(scene.cameraId);
    const t = scene.transform || {};
    const renderW = t.renderW || scene.clearWidth || 640;
    const renderH = t.renderH || scene.clearHeight || 480;
    const drawn = [];
    Object.values(hubs).forEach((hub) => {
      if (hub.kind === 'custom' && hub.visible !== false) drawn.push(drawSingleCustomHub(ctx, hub, renderW, renderH));
    });
    return drawn;
  }

  const clearDomPos = (n) => { if (n?.style) Object.assign(n.style, { left: '', top: '', right: '', bottom: '' }); };

  function applyNormalizedDomPosition(node, hub) {
    if (!node?.style || !hub) return;
    const nx = clamp01(hub.x, 0.72), ny = clamp01(hub.y, 0.68);
    const parent = node.parentElement || (typeof document !== 'undefined' ? document.getElementById('video-wrapper') : null);
    const cw = Number(parent?.clientWidth) || 0, ch = Number(parent?.clientHeight) || 0;
    const nw = Number(node.offsetWidth) || 0, nh = Number(node.offsetHeight) || 0;
    if (cw > 0 && ch > 0 && nw > 0 && nh > 0) {
      const left = Math.min(Math.max(4, Math.round(nx * cw)), Math.max(4, cw - nw - 4));
      const top = Math.min(Math.max(4, Math.round(ny * ch)), Math.max(4, ch - nh - 4));
      Object.assign(node.style, { left: `${left}px`, top: `${top}px`, right: 'auto', bottom: 'auto' });
      return;
    }
    Object.assign(node.style, { left: `${Math.round(nx * 1000) / 10}%`, top: `${Math.round(ny * 1000) / 10}%`, right: 'auto', bottom: 'auto' });
  }

  function syncDomHubs(cameraId) {
    if (typeof document === 'undefined') return;
    const hubs = loadStore(cameraId || resolveStudioCamera());
    const bevPip = document.getElementById('live-bev-pip-canvas');
    if (bevPip && hubs.bev_hub) applyNormalizedDomPosition(bevPip, hubs.bev_hub);
    const [livePane, dvrPane, wrapper] = ['live-stream-pane', 'live-dvr-pane', 'video-wrapper'].map((id) => document.getElementById(id));
    if (wrapper?.getAttribute?.('data-dvr-layout') !== 'pip' || !hubs.preview_hub) {
      clearDomPos(livePane); clearDomPos(dvrPane); return;
    }
    const [priPane, secPane] = (wrapper.getAttribute('data-dvr-primary') || 'dvr') === 'live' ? [livePane, dvrPane] : [dvrPane, livePane];
    clearDomPos(priPane);
    if (secPane) {
      applyNormalizedDomPosition(secPane, hubs.preview_hub);
      secPane.hidden = wrapper.getAttribute('data-dvr-preview-hidden') === 'true';
    }
  }

  function renderStudioHubPills(cameraId) {
    if (typeof document === 'undefined') return;
    const bar = document.getElementById('studio-overlay-control-bar');
    if (!bar) return;
    const camId = cameraId || resolveStudioCamera() || 'default';
    if (cameraId && !isStudioCam(camId)) return;
    const hubs = loadStore(camId);
    let group = bar.querySelector?.('.studio-hub-pills-group');
    if (!group) {
      group = document.createElement('div');
      group.className = 'studio-hub-pills-group';
      group.setAttribute?.('role', 'group'); group.setAttribute?.('aria-label', 'HUB overlay visibility toggles');
      bar.appendChild(group);
    }
    group.innerHTML = '';
    Object.values(hubs).forEach((hub) => {
      const btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'overlay-feature-pill';
      btn.setAttribute?.('data-hub-id', hub.id); if (btn.dataset) btn.dataset.hubId = hub.id;
      btn.setAttribute?.('aria-pressed', hub.visible !== false ? 'true' : 'false');
      btn.title = `Toggle ${hub.label || hub.id} visibility`; btn.textContent = hub.label || hub.id;
      btn.addEventListener?.('click', () => setHubVisibility(camId, hub.id, !isHubVisible(camId, hub.id)));
      group.appendChild(btn);
      const editBtn = document.createElement('button');
      editBtn.type = 'button'; editBtn.className = 'overlay-feature-pill hub-pill-edit';
      editBtn.setAttribute?.('data-hub-edit-id', hub.id); editBtn.title = `Edit ${hub.label || hub.id}`; editBtn.textContent = '✎';
      editBtn.addEventListener?.('click', () => openCustomHubPopover(camId, hub.id));
      group.appendChild(editBtn);
    });
  }

  function openCustomHubPopover(cameraId, hubId) {
    const pop = document.getElementById('studio-custom-hub-popover');
    if (!pop) return;
    const existing = hubId ? getHub(cameraId || resolveStudioCamera(), hubId) : null;
    const setVal = (id, v) => { const n = document.getElementById(id); if (n) n.value = v; };
    setVal('studio-custom-hub-id', existing?.id || ''); setVal('studio-custom-hub-label', existing?.label || '');
    setVal('studio-custom-hub-type', existing?.display_type || 'label');
    const vis = document.getElementById('studio-custom-hub-visible');
    if (vis) vis.checked = existing ? existing.visible !== false : true;
    const delBtn = document.getElementById('btn-studio-custom-hub-delete');
    if (delBtn) delBtn.hidden = !existing || existing.kind !== 'custom';
    window.HubStyleHelper?.populatePopoverStyle?.(existing);
    pop.hidden = false;
  }

  const closeCustomHubPopover = () => { const p = document.getElementById('studio-custom-hub-popover'); if (p) p.hidden = true; };
  const activateStudioHubPlacement = (hubId) => { window.StudioHudTool?.setActiveHub?.(hubId); window.Studio?.setMode?.('place_hud'); };

  function bindStudioControls() {
    if (_controlsBound || typeof document === 'undefined') return;
    _controlsBound = true;
    document.getElementById('btn-studio-place-hud')?.addEventListener('click', () => window.StudioHudTool?.setActiveHub?.('canvas_hub'));
    document.getElementById('btn-studio-place-bev-hub')?.addEventListener('click', () => activateStudioHubPlacement('bev_hub'));
    document.getElementById('btn-studio-place-preview-hub')?.addEventListener('click', () => activateStudioHubPlacement('preview_hub'));
    document.getElementById('btn-studio-add-custom-hub')?.addEventListener('click', () => openCustomHubPopover(resolveStudioCamera(), null));
    document.getElementById('btn-studio-custom-hub-cancel')?.addEventListener('click', closeCustomHubPopover);
    document.getElementById('btn-studio-custom-hub-save')?.addEventListener('click', async () => {
      const camId = resolveStudioCamera();
      const label = (document.getElementById('studio-custom-hub-label')?.value || '').trim();
      if (!label) return;
      const existingId = document.getElementById('studio-custom-hub-id')?.value || '';
      const saved = await upsertCustomHub(camId, {
        id: existingId, label,
        display_type: document.getElementById('studio-custom-hub-type')?.value || 'label',
        visible: Boolean(document.getElementById('studio-custom-hub-visible')?.checked ?? true),
        style: window.HubStyleHelper?.readPopoverStyle?.() || undefined,
      });
      closeCustomHubPopover();
      if (!existingId) activateStudioHubPlacement(saved.id);
    });
    window.HubStyleHelper?.bindPopoverStyleControls?.();
    document.getElementById('btn-studio-custom-hub-delete')?.addEventListener('click', async () => {
      const id = document.getElementById('studio-custom-hub-id')?.value || '';
      if (id) await deleteCustomHub(resolveStudioCamera(), id);
      closeCustomHubPopover();
    });
    document.getElementById('studio-camera-select')?.addEventListener('change', (e) => {
      const st = window.Studio?.getState?.();
      const isVid = st ? Boolean(st.isVideo) : (e.target?.selectedOptions?.[0]?.parentElement?.label === 'Recorded Videos');
      if (e.target?.value && !isVid) renderStudioHubPills(e.target.value);
    });
    renderStudioHubPills(resolveStudioCamera());
  }

  window.HudHubManager = {
    DEFAULT_HUBS, getHubs, getHub, isHubVisible, setHubs, saveHubPosition, setHubVisibility,
    upsertCustomHub, deleteCustomHub, drawCustomHubs, syncDomHubs, renderStudioHubPills,
    openCustomHubPopover, closeCustomHubPopover, bindStudioControls,
  };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindStudioControls);
    else bindStudioControls();
  }
})();

/**
 * Intelligent Tracker - Studio Overlays & Scenario UI Submodule.
 * Manages overlay checkboxes, camera overlay settings persistence,
 * and rendering lists for zones, tripwires, and topology transitions.
 */

(function () {
  'use strict';

  let _getState = () => ({});
  let _delegatedListsBound = false;
  let _liveScenario = { cameraId: null, homography: null, zones: [], tripwires: [] };
  let _liveScenarioFetchId = null, _liveScenarioGen = 0;

  const VALID_OVERLAY_KEYS = [
    'bboxes', 'track_ids', 'dwell_timers', 'velocity',
    'zones', 'tripwires', 'heatmap', 'bev_minimap', 'hud_bar', 'clutter',
  ];

  function escapeHtml(str) {
    return str == null ? '' : String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function resolveLiveTargetCamera() {
    return window.App?.getActiveCameraId?.() || document.getElementById('active-camera-select')?.value || null;
  }

  function isCameraOffline(camId) {
    const cam = camId ? window.CameraManager?.getActiveCameras?.()?.find?.((c) => c.id === camId) : null;
    if (cam && ['offline', 'error', 'disabled'].includes(String(cam.status || '').toLowerCase())) return true;
    const img = document.getElementById('live-stream-img'), poster = window.LivePlayer?.OFFLINE_POSTER_SVG;
    return Boolean(img && poster && img.src === poster);
  }

  function buildBevVisibility() {
    const ov = _getState().overlays || {}, vis = {};
    ['zones', 'tripwires', 'trails', 'bboxes', 'track_ids'].forEach((k) => {
      const el = document.getElementById(`overlay-toggle-${k}`);
      vis[k] = el ? Boolean(el.checked) : (ov[k] !== undefined ? Boolean(ov[k]) : k !== 'trails');
    });
    return vis;
  }

  function invalidateLiveScenario(camId) {
    if (!camId || _liveScenario.cameraId === camId) _liveScenario = { cameraId: null, homography: null, zones: [], tripwires: [] };
    if (!camId || _liveScenarioFetchId === camId) _liveScenarioFetchId = null;
    _liveScenarioGen += 1;
  }
  async function ensureLiveScenario(camId) {
    if (!camId || _liveScenario.cameraId === camId || _liveScenarioFetchId === camId) return;
    _liveScenarioFetchId = camId; const gen = _liveScenarioGen;
    try {
      const res = await fetch(`/api/scenarios/${encodeURIComponent(camId)}`);
      if (!res.ok || gen !== _liveScenarioGen || resolveLiveTargetCamera() !== camId) return;
      const data = await res.json();
      if (gen !== _liveScenarioGen || resolveLiveTargetCamera() !== camId) return;
      _liveScenario = { cameraId: camId, homography: data.homography || null, zones: data.zones || [], tripwires: data.tripwires || [] };
      const pip = document.getElementById('live-bev-pip-canvas');
      if (pip && !pip.hidden && !isCameraOffline(camId)) {
        window.BEVMinimap?.render(pip, _liveScenario.homography, _liveScenario.zones, camId, { skipBadge: true, tripwires: _liveScenario.tripwires, visibility: buildBevVisibility() });
      }
    } catch (err) { console.warn('Failed loading live BEV scenario:', err); }
    finally { if (_liveScenarioFetchId === camId && gen === _liveScenarioGen) _liveScenarioFetchId = null; }
  }

  function syncLiveBevPip(enabled) {
    const pip = document.getElementById('live-bev-pip-canvas');
    if (!pip) return;
    const camId = resolveLiveTargetCamera();
    const want = enabled === undefined ? Boolean(_getState().overlays?.bev_minimap) : Boolean(enabled);
    const show = want && !window.LivePlayer?.isBurnedAnnotationMode?.() && !isCameraOffline(camId);
    pip.hidden = !show;
    if (!show) return;
    window.HudHubManager?.syncDomHubs?.(camId);
    const opts = { skipBadge: true, visibility: buildBevVisibility() };
    if (!camId) { window.BEVMinimap?.render(pip, null, [], null, opts); return; }
    if (_liveScenario.cameraId === camId) { window.BEVMinimap?.render(pip, _liveScenario.homography, _liveScenario.zones, camId, { ...opts, tripwires: _liveScenario.tripwires }); return; }
    const state = _getState();
    if (state.activeCamera && state.activeCamera === camId) { window.BEVMinimap?.render(pip, state.homography, state.zones, camId, { ...opts, tripwires: state.tripwires }); return; }
    window.BEVMinimap?.render(pip, null, [], camId, opts);
    ensureLiveScenario(camId);
  }

  function init(getState) { _getState = getState; }

  async function loadCameraOverlays(cameraId, opts = {}) {
    if (!cameraId) return;
    const state = _getState();
    const liveCam = resolveLiveTargetCamera();
    const isLive = opts.source !== 'studio' && (!liveCam || cameraId === liveCam);
    try {
      const res = await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/overlays`);
      const curLive = resolveLiveTargetCamera(), stillLive = isLive && (!curLive || curLive === cameraId);
      if (res.ok) {
        const data = await res.json();
        const postLive = resolveLiveTargetCamera(), applyLive = stillLive && (!postLive || postLive === cameraId);
        if (applyLive) state.overlays = Object.assign(state.overlays || {}, data);
        if (data?.hud_position) window.CanvasHudOverlay?.setHudPosition?.(cameraId, data.hud_position);
        if (data?.hubs) window.HudHubManager?.setHubs?.(cameraId, data.hubs, { syncDom: applyLive, refreshPills: opts.source === 'studio' || applyLive });
        if (applyLive) updateOverlayCheckboxes();
      } else if (res.status === 404 && stillLive) {
        state.overlays = Object.assign(state.overlays || {}, { bev_minimap: false });
        updateOverlayCheckboxes();
      }
    } catch (err) { console.warn('Failed loading overlays:', err); }
  }

  async function updateOverlays(updates) {
    const state = _getState();
    state.overlays = Object.assign(state.overlays || {}, updates);
    const targetCam = resolveLiveTargetCamera();
    if (updates?.hud_position && targetCam) window.CanvasHudOverlay?.setHudPosition?.(targetCam, updates.hud_position);
    const savePromise = targetCam
      ? fetch(`/api/cameras/${encodeURIComponent(targetCam)}/overlays`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(updates),
      })
      : null;
    updateOverlayCheckboxes();
    if (!savePromise) return;
    try { await savePromise; } catch (err) { console.warn('Error saving overlays:', err); }
  }

  function updateOverlayCheckboxes() {
    const state = _getState();
    const overlays = state.overlays || {};
    Object.keys(overlays).forEach((key) => {
      const el = document.getElementById(`overlay-toggle-${key}`);
      if (el) el.checked = !!overlays[key];
    });
    syncLiveBevPip(Boolean(overlays.bev_minimap));
  }

  function bindOverlayToolbar() {
    const state = _getState(), container = document.getElementById('live-overlay-control-bar');
    if (container && window.OverlayControlBar?.mount) {
      window.OverlayControlBar.mount({ container, variant: 'live', values: state.overlays || {}, onToggle: (k, c) => updateOverlays({ [k]: c }) });
    } else {
      VALID_OVERLAY_KEYS.forEach((key) => document.getElementById(`overlay-toggle-${key}`)?.addEventListener('change', (e) => updateOverlays({ [key]: e.target.checked })));
    }
    document.getElementById('active-camera-select')?.addEventListener('change', (e) => { if (e.target?.value) loadCameraOverlays(e.target.value, { source: 'live' }); });
    document.getElementById('studio-camera-select')?.addEventListener('change', (e) => { const v = e.target?.value; if (v && !v.startsWith('video:') && e.target.selectedOptions?.[0]?.parentElement?.label !== 'Recorded Videos') loadCameraOverlays(v, { source: 'studio' }); });
    window.addEventListener?.('cameras-updated', () => { const c = resolveLiveTargetCamera(); if (c) loadCameraOverlays(c, { source: 'live' }); });
    window.addEventListener?.('camera-rebound', (e) => { const c = e?.detail?.cameraId || resolveLiveTargetCamera(); if (c) loadCameraOverlays(c, { source: 'live' }); });
    const initialCam = resolveLiveTargetCamera(); if (initialCam) loadCameraOverlays(initialCam);
  }

  async function toggleScenarioActive(kind, cameraId, name, nextActive) {
    if (!cameraId || !name) return false;
    if (window.VideoStudioBridge?.isVideoTarget?.(cameraId)) return window.VideoStudioBridge.toggleVideoScenarioActive(kind, cameraId, name, nextActive, _getState());
    const url = `/api/scenarios/${kind === 'zone' ? 'zones' : 'tripwires'}/${encodeURIComponent(cameraId)}/${encodeURIComponent(name)}`;
    try {
      const res = await fetch(url, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ active: Boolean(nextActive) }) });
      if (!res.ok) { const err = await res.json().catch(() => ({})); window.showToast?.(err.detail || `Failed to update ${kind}`, 'error'); return false; }
      const st = _getState(), hit = ((kind === 'zone' ? st.zones : st.tripwires) || []).find((it) => it && it.name === name);
      if (hit) hit.active = Boolean(nextActive);
      invalidateLiveScenario(cameraId);
      renderScenarioListUI(); window.Studio?.drawOverlay?.();
      window.showToast?.(`${kind === 'zone' ? 'Zone' : 'Tripwire'} "${name}" ${nextActive ? 'activated' : 'deactivated'}`, 'info');
      return true;
    } catch (err) { window.showToast?.(`Error updating ${kind}: ${err.message}`, 'error'); return false; }
  }

  function bindDelegatedScenarioActions() {
    if (_delegatedListsBound) return;
    _delegatedListsBound = true;
    const handleListClick = (e) => {
      const btn = e.target?.closest?.('button[data-action]');
      if (!btn) return;
      const { action, cameraId, name, linkId, nextActive } = btn.dataset;
      if (action === 'toggle-zone') toggleScenarioActive('zone', cameraId, name, nextActive === 'true');
      else if (action === 'toggle-tripwire') toggleScenarioActive('tripwire', cameraId, name, nextActive === 'true');
      else if (action === 'delete-zone') window.Studio?.deleteZone(cameraId, name);
      else if (action === 'rename-zone') window.StudioShapeEditor?.renameShape?.('zone', cameraId, name);
      else if (action === 'delete-tripwire') window.Studio?.deleteTripwire(cameraId, name);
      else if (action === 'rename-tripwire') window.StudioShapeEditor?.renameShape?.('tripwire', cameraId, name);
      else if (action === 'flip-tripwire') window.StudioShapeEditor?.flipTripwire?.(name);
      else if (action === 'delete-topology-link') window.Studio?.deleteTopologyLink(linkId);
    };
    ['studio-zones-list', 'studio-tripwires-list', 'topology-links-list'].forEach((id) => {
      document.getElementById(id)?.addEventListener('click', handleListClick);
    });
  }

  function renderZoneCardHtml(z, cam) {
    const isActive = z.active !== false;
    const cap = z.capacity_limit ? `<span class="badge">Cap: ${z.capacity_limit}</span>` : '';
    const inactiveBadge = isActive ? '' : '<span class="badge studio-inactive-badge">Inactive</span>';
    const dot = `rgb(${z.color[2]}, ${z.color[1]}, ${z.color[0]})`;
    return `<div class="studio-item-card${isActive ? '' : ' is-inactive'}"><div class="item-title"><span class="color-dot" style="background: ${dot};"></span><strong>${escapeHtml(z.name)}</strong>${cap}${inactiveBadge}</div>`
      + `<div class="item-sub">${z.polygon.length} vertices | Dwell: ${z.dwell_threshold}s</div><div class="item-actions">`
      + `<button class="btn btn-xs btn-outline studio-toggle-btn" data-action="toggle-zone" data-camera-id="${cam}" data-name="${escapeHtml(z.name)}" data-next-active="${isActive ? 'false' : 'true'}" title="${isActive ? 'Deactivate zone' : 'Activate zone'}">${isActive ? '⏸' : '▶'}</button>`
      + `<button class="btn btn-xs btn-outline" data-action="rename-zone" data-camera-id="${cam}" data-name="${escapeHtml(z.name)}" title="Rename zone">✏️</button>`
      + `<button class="btn btn-xs btn-outline-danger" data-action="delete-zone" data-camera-id="${cam}" data-name="${escapeHtml(z.name)}">🗑️</button></div></div>`;
  }

  function renderTripwireCardHtml(tw, cam) {
    const isActive = tw.active !== false;
    const inactiveBadge = isActive ? '' : '<span class="badge studio-inactive-badge">Inactive</span>';
    const dot = `rgb(${tw.color[2]}, ${tw.color[1]}, ${tw.color[0]})`;
    const seg = `(${tw.line_segment[0][0]}, ${tw.line_segment[0][1]}) -> (${tw.line_segment[1][0]}, ${tw.line_segment[1][1]})`;
    return `<div class="studio-item-card${isActive ? '' : ' is-inactive'}"><div class="item-title"><span class="color-dot" style="background: ${dot};"></span><strong>${escapeHtml(tw.name)}</strong><span class="badge">${tw.bidirectional ? 'IN/OUT' : 'One-Way'}</span>${inactiveBadge}</div>`
      + `<div class="item-sub">${seg}</div><div class="item-actions">`
      + `<button class="btn btn-xs btn-outline studio-toggle-btn" data-action="toggle-tripwire" data-camera-id="${cam}" data-name="${escapeHtml(tw.name)}" data-next-active="${isActive ? 'false' : 'true'}" title="${isActive ? 'Deactivate tripwire' : 'Activate tripwire'}">${isActive ? '⏸' : '▶'}</button>`
      + `<button class="btn btn-xs btn-outline" data-action="flip-tripwire" data-camera-id="${cam}" data-name="${escapeHtml(tw.name)}" title="Flip IN/OUT direction">⇄</button>`
      + `<button class="btn btn-xs btn-outline" data-action="rename-tripwire" data-camera-id="${cam}" data-name="${escapeHtml(tw.name)}" title="Rename tripwire">✏️</button>`
      + `<button class="btn btn-xs btn-outline-danger" data-action="delete-tripwire" data-camera-id="${cam}" data-name="${escapeHtml(tw.name)}">🗑️</button></div></div>`;
  }

  function renderScenarioListUI() {
    bindDelegatedScenarioActions();
    const state = _getState();
    const cam = escapeHtml(state.activeCamera);
    const zoneListEl = document.getElementById('studio-zones-list');
    if (zoneListEl) {
      zoneListEl.innerHTML = state.zones.length === 0
        ? (state.isVideo ? '<div class="empty-state">Video preview mode: select a camera profile to edit zones.</div>' : '<div class="empty-state">No zones defined. Click Draw Zone to create one.</div>')
        : state.zones.map((z) => renderZoneCardHtml(z, cam)).join('');
    }
    const twListEl = document.getElementById('studio-tripwires-list');
    if (twListEl) {
      twListEl.innerHTML = state.tripwires.length === 0
        ? (state.isVideo ? '<div class="empty-state">Video preview mode: select a camera profile to edit tripwires.</div>' : '<div class="empty-state">No tripwires defined. Click Draw Tripwire.</div>')
        : state.tripwires.map((tw) => renderTripwireCardHtml(tw, cam)).join('');
    }
  }

  function renderTopologyLinksUI() {
    bindDelegatedScenarioActions();
    const state = _getState(), listEl = document.getElementById('topology-links-list');
    if (!listEl) return;
    listEl.innerHTML = state.topologyLinks.length === 0
      ? '<div class="empty-state">No transition links registered. Click + Add Spatial Transition.</div>'
      : state.topologyLinks.map((l) => `<div class="topology-link-card glass-panel"><div class="link-flow"><span class="cam-badge">${escapeHtml(l.source_camera)}</span><span class="zone-badge">${escapeHtml(l.source_zone)}</span><span class="arrow">${l.bidirectional ? '⟷' : '⟶'}</span><span class="cam-badge">${escapeHtml(l.target_camera)}</span><span class="zone-badge">${escapeHtml(l.target_zone)}</span></div><div class="link-timing"><span>Transit Window: <strong>${l.t_min}s – ${l.t_max}s</strong></span> • <span>Prior Boost: <strong>+${(l.prior_boost * 100).toFixed(0)}%</strong></span></div><button class="btn btn-xs btn-outline-danger" data-action="delete-topology-link" data-link-id="${escapeHtml(l.link_id)}">🗑️ Remove</button></div>`).join('');
  }

  function filterStudioChannels(cams, vids) {
    const camList = Array.isArray(cams) ? cams : [], vidList = Array.isArray(vids) ? vids : [], activeRecordings = new Set();
    camList.forEach((c) => { const rec = c?.recording; if (rec?.is_recording && rec.filename) { const f = String(rec.filename); activeRecordings.add(f); activeRecordings.add(f.split('/').pop().split('\\').pop()); } });
    const cameras = camList.filter((c) => c?.id && c.enabled !== false && !['disabled', 'invalid'].includes(String(c.status || '').toLowerCase()));
    const videos = vidList.filter((v) => { const fn = String(v?.filename || '').trim(); return fn && !v.is_recording && !/\.part\.mp4$/i.test(fn) && !(typeof v.size_bytes === 'number' && v.size_bytes <= 0) && !activeRecordings.has(fn); });
    return { cameras, videos };
  }

  window.StudioOverlays = {
    init, loadCameraOverlays, updateOverlays, updateOverlayCheckboxes, bindOverlayToolbar,
    renderScenarioListUI, renderTopologyLinksUI, syncLiveBevPip, invalidateLiveScenario, filterStudioChannels, toggleScenarioActive, _getState: () => _getState(),
  };
})();


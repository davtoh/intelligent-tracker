/**
 * Intelligent Tracker - World Scenario Studio, Space Awareness & Homography Controller.
 */

(function () {
  'use strict';

  const BEV_QUAD_MODES = ['all', 'selected', 'off'];
  const BEV_QUAD_LABELS = { all: '📐 BEV Quad: All', selected: '📐 BEV Quad: Selected', off: '📐 BEV Quad: Off' };

  const studioState = {
    activeCamera: null, isVideo: false, mode: 'idle', bevQuadMode: 'all',
    points: [], zones: [], tripwires: [], homography: null, topologyLinks: [],
    overlays: { bboxes: true, track_ids: true, dwell_timers: true, velocity: false, zones: true, tripwires: true, heatmap: false, bev_minimap: false, hud_bar: true, clutter: false },
    overlayVisibility: { zones: true, tripwires: true, bev: true, hud: true, bboxes: false },
    canvas: null, ctx: null, bevCanvas: null, cameraName: null,
  };
  const isVideoId = (id) => /\.(mp4|mkv|avi|mov|webm|m4v|m3u8)$/i.test(String(id || '')) || String(id || '').startsWith('video:');

  const showToast = (t, b, type = 'info') => (typeof window.showToast === 'function' ? window.showToast(t, b, type) : console.warn(`[${type.toUpperCase()}] ${t}: ${b}`));

  function updateStudioStatus(msg, level = 'info') {
    const banner = document.getElementById('studio-status-banner');
    if (!banner) return;
    banner.textContent = msg;
    const show = level === 'warning' || level === 'error' || /error|warn|fail/i.test(String(msg || ''));
    if (banner.style) banner.style.display = show ? 'block' : 'none';
  }

  function setStudioMode(mode) {
    studioState.mode = mode;
    studioState.points = [];
    document.querySelectorAll('.studio-tool-btn').forEach((btn) => btn.classList.remove('active'));
    const cfg = {
      draw_zone: ['btn-mode-draw-zone', 'Mode: Draw Zone. Click vertices on video; double-click to close polygon.'],
      draw_tripwire: ['btn-mode-draw-tripwire', 'Mode: Draw Tripwire. Click start point, then click end point.'],
      calibrate_homography: ['btn-mode-homography', 'Mode: Calibrate Homography. Click 4 corners (TL -> TR -> BR -> BL).'],
      place_hud: ['btn-studio-place-hud', 'Mode: Place HUD. Click or drag to position the Canvas HUD box.'],
    }[mode];
    if (cfg) { document.getElementById(cfg[0])?.classList.add('active'); updateStudioStatus(cfg[1]); }
    else updateStudioStatus('Ready. Select a tool to begin.');
    drawOverlay();
  }

  function setBevQuadMode(nextMode) {
    const mode = BEV_QUAD_MODES.includes(nextMode) ? nextMode : 'all';
    studioState.bevQuadMode = mode;
    const btn = document.getElementById('btn-studio-bev-quad-toggle');
    if (btn) {
      btn.textContent = BEV_QUAD_LABELS[mode];
      if (btn.dataset) btn.dataset.quadMode = mode;
      btn.setAttribute?.('aria-pressed', mode !== 'off' ? 'true' : 'false');
    }
    window.WorldTacticalMinimapView?.setBevQuadMode?.(mode);
    drawOverlay();
    if (studioState.bevCanvas) renderBEVMinimap();
    return mode;
  }

  function resolveStudioTracks() {
    if (!studioState.activeCamera || studioState.isVideo || studioState.overlayVisibility?.bboxes !== true) return { tracks: [], sourceResolution: null };
    const tel = window.latestTelemetry;
    return Array.isArray(tel?.active_tracks) && tel?.camera_id === studioState.activeCamera
      ? { tracks: tel.active_tracks, sourceResolution: tel.source_resolution || tel.frame_size || null } : { tracks: [], sourceResolution: null };
  }

  function clearStudioLiveImage() {
    if (window.StudioMedia?.clearStudioLiveImage) return window.StudioMedia.clearStudioLiveImage();
    const img = document.getElementById('studio-live-img');
    if (!img) return;
    if (img.dataset) delete img.dataset.activeStreamSrc;
    if (window.MediaEmptyState) window.MediaEmptyState.showEmpty(img, 'No Active Camera Feed', 'Select a camera or recorded video.');
    else { img.removeAttribute?.('src'); if (img.style) img.style.display = 'none'; }
  }

  function drawOverlay(cursorPt) {
    const { tracks, sourceResolution } = resolveStudioTracks();
    const tel = !studioState.isVideo && window.latestTelemetry?.camera_id === studioState.activeCamera ? window.latestTelemetry : null;
    window.StudioCanvas?.drawOverlay(studioState.ctx, studioState.canvas, studioState.mode, studioState.points, cursorPt, {
      zones: studioState.zones, tripwires: studioState.tripwires, homography: studioState.homography, telemetry: tel,
      bevQuadMode: studioState.bevQuadMode, tracks, sourceResolution, overlayVisibility: studioState.overlayVisibility, activeCamera: studioState.activeCamera, cameraName: studioState.cameraName,
    });
  }

  function applyStudioChannel(targetId, isVideo) {
    if (!targetId) return;
    studioState.isVideo = Boolean(isVideo);
    const media = window.StudioMedia || window.StudioCanvas;
    if (media?.attachStudioMedia) { media.attachStudioMedia(targetId, isVideo, isStudioTabActive()); return; }
    const img = isVideo ? document.getElementById('studio-live-img') : null;
    if (img) { if (img.dataset) delete img.dataset.activeStreamSrc; img.removeAttribute?.('src'); if (img.style) img.style.display = 'none'; }
  }

  function initStudio() {
    studioState.canvas = document.getElementById('studio-drawing-canvas');
    if (studioState.canvas) { studioState.ctx = studioState.canvas.getContext('2d'); setupCanvasListeners(); }
    studioState.bevCanvas = document.getElementById('bev-minimap-canvas');
    window.StudioOverlays?.init(() => studioState);
    window.StudioShapeEditor?.init(() => studioState, { drawOverlay, updateStatus: updateStudioStatus, showToast });
    bindStudioUI();
    window.WorldTacticalMinimapView?.bindPoseEditor?.(() => studioState.activeCamera);
    window.WorldMinimapInteractions?.bind?.(() => studioState.activeCamera);
    window.StudioOverlays?.bindOverlayToolbar();
    window.JourneySearch?.bind();
    loadStudioChannels().then(() => {
      if (studioState.activeCamera) {
        const isVideo = document.getElementById('studio-camera-select')?.selectedOptions?.[0]?.parentElement?.label === 'Recorded Videos';
        loadCameraScenario(studioState.activeCamera);
        applyStudioChannel(studioState.activeCamera, isVideo);
      } else { clearStudioLiveImage(); }
    });
    loadTopologyLinks();
    syncStudioTabState(isStudioTabActive());
  }

  async function loadStudioChannels() {
    const sel = document.getElementById('studio-camera-select');
    if (!sel) return;
    const [camRes, vidRes] = await Promise.allSettled([fetch('/api/cameras'), fetch('/api/videos')]);
    const rawCams = camRes.status === 'fulfilled' && camRes.value.ok ? await camRes.value.json() : [];
    const rawVids = vidRes.status === 'fulfilled' && vidRes.value.ok ? await vidRes.value.json() : [];
    const filterFn = window.StudioOverlays?.filterStudioChannels || window.StudioMedia?.filterStudioChannels;
    const { cameras: cams, videos: vids } = filterFn ? filterFn(rawCams, rawVids) : { cameras: rawCams, videos: rawVids };
    sel.innerHTML = '';
    const appendGroup = (label, items, mapFn) => {
      if (!Array.isArray(items) || !items.length) return;
      const grp = document.createElement('optgroup');
      grp.label = label;
      items.forEach((it) => { const opt = mapFn(it); if (opt) grp.appendChild(opt); });
      if (grp.children.length) sel.appendChild(grp);
    };
    appendGroup('Camera Profiles', cams, (c) => c?.id && Object.assign(document.createElement('option'), { value: c.id, textContent: c.name ? `${c.name} (${c.id})` : c.id }));
    appendGroup('Recorded Videos', vids, (v) => v?.filename && Object.assign(document.createElement('option'), { value: v.filename, textContent: `🎬 ${v.filename}` }));
    if (!sel.options.length) sel.innerHTML = '<option value="">No cameras available</option>';
    const ctxRef = window.ActiveSourceContext?.get?.();
    const pref = studioState.activeCamera || ctxRef?.videoFilename || ctxRef?.cameraId || '';
    if (pref && [...sel.options].some((o) => o.value === pref)) { sel.value = pref; studioState.activeCamera = pref; }
    else studioState.activeCamera = sel.value || null;
    studioState.isVideo = sel.selectedOptions?.[0]?.parentElement?.label === 'Recorded Videos';
    studioState.cameraName = sel.selectedOptions?.[0]?.textContent || studioState.activeCamera;
  }

  function setupCanvasListeners() {
    window.StudioCanvas?.setupListeners(studioState.canvas, {
      onClick: (pt) => handleCanvasClick(pt),
      onMouseDown: (pt) => (studioState.mode === 'place_hud' ? (window.StudioHudTool?.onMouseDown?.(pt, studioState.canvas), drawOverlay(pt)) : studioState.mode === 'idle' && window.StudioShapeEditor?.onMouseDown?.(pt)),
      onMouseMove: (pt) => (studioState.mode === 'place_hud' ? (window.StudioHudTool?.onMouseMove?.(pt, studioState.canvas), drawOverlay(pt)) : studioState.mode === 'idle' ? (window.StudioShapeEditor?.onMouseMove?.(pt) && drawOverlay(pt)) : drawOverlay(pt)),
      onMouseUp: (pt) => (studioState.mode === 'place_hud' ? window.StudioHudTool?.onMouseUp?.(pt, studioState.canvas, studioState.activeCamera)?.then?.(() => setStudioMode('idle')) : studioState.mode === 'idle' && window.StudioShapeEditor?.onMouseUp?.(pt)),
      onDblClick: () => handleCanvasDblClick(),
    });
  }

  function handleCanvasClick(pt) {
    if (studioState.mode === 'idle') return;
    if (studioState.mode === 'draw_zone') {
      studioState.points.push([pt.x, pt.y]); drawOverlay();
      updateStudioStatus(`Zone vertex #${studioState.points.length} placed at (${pt.x}, ${pt.y}). Double-click to close polygon.`);
    } else if (studioState.mode === 'draw_tripwire') {
      studioState.points.push([pt.x, pt.y]); drawOverlay();
      if (studioState.points.length === 2) window.ScenarioModals?.openTripwireModal(studioState.points);
      else updateStudioStatus(`Tripwire start point set at (${pt.x}, ${pt.y}). Click end point.`);
    } else if (studioState.mode === 'calibrate_homography' && studioState.points.length < 4) {
      studioState.points.push([pt.x, pt.y]); drawOverlay();
      const cornerNames = ['Top-Left', 'Top-Right', 'Bottom-Right', 'Bottom-Left'];
      const nextIdx = studioState.points.length;
      if (nextIdx < 4) updateStudioStatus(`Corner ${nextIdx}/4 placed (${cornerNames[nextIdx - 1]}). Click corner #${nextIdx + 1} (${cornerNames[nextIdx]}).`);
      else { updateStudioStatus('All 4 ground corners selected! Enter metric dimensions and click Save Calibration.'); window.ScenarioModals?.openHomographyModal(studioState.points); }
    }
  }

  function handleCanvasDblClick() {
    if (studioState.mode !== 'draw_zone') return;
    if (studioState.points.length >= 3) window.ScenarioModals?.openZoneModal(studioState.points);
    else showToast('Validation Error', 'A polygonal zone requires at least 3 vertices.', 'warning');
  }

  async function loadCameraScenario(cameraId) {
    if (!cameraId) return;
    if (studioState.isVideo || isVideoId(cameraId)) { if (window.VideoStudioBridge?.loadIntoStudio) return window.VideoStudioBridge.loadIntoStudio(cameraId, studioState, drawOverlay); studioState.zones = []; studioState.tripwires = []; studioState.homography = null; window.StudioOverlays?.renderScenarioListUI?.(); drawOverlay(); renderBEVMinimap(); return; }
    try {
      const res = await fetch(`/api/scenarios/${encodeURIComponent(cameraId)}`);
      if (!res.ok) return;
      const data = await res.json();
      studioState.zones = data.zones || [];
      studioState.tripwires = data.tripwires || [];
      studioState.homography = data.homography || null;
      window.StudioOverlays?.renderScenarioListUI();
      drawOverlay();
      renderBEVMinimap();
    } catch (err) { console.warn('Failed to load scenario:', err); }
  }

  function renderBEVMinimap(force = false) {
    const canvas = studioState.bevCanvas || document.getElementById('bev-minimap-canvas');
    if (window.WorldTacticalMinimapView) return window.WorldTacticalMinimapView.fetchAndRender(canvas, studioState.activeCamera, studioState.homography, studioState.zones, force, studioState.tripwires);
    window.BEVMinimap?.render(canvas, studioState.homography, studioState.zones, studioState.activeCamera, { tripwires: studioState.tripwires });
  }

  function requireActiveCamera() {
    if (studioState.activeCamera && ((!studioState.isVideo && !isVideoId(studioState.activeCamera)) || window.VideoStudioBridge?.canEditVideo?.(studioState.activeCamera))) return true;
    showToast(studioState.isVideo ? 'Channel Not Editable' : 'No Channel Selected', studioState.isVideo ? 'Select a camera profile or an editable recorded video.' : 'Select a camera profile first.', 'warning');
    return false;
  }

  async function studioRequest(url, options, okTitle, okBody, errTitle, onSuccess) {
    try {
      const res = await fetch(url, options);
      if (res.ok) {
        const data = await res.json().catch(() => ({}));
        if (okTitle) showToast(okTitle, okBody, options?.method === 'DELETE' ? 'info' : 'success');
        if (onSuccess) onSuccess(data);
      }
    } catch (err) { showToast(errTitle, err.message, 'error'); }
  }

  const jsonPost = (body) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

  function saveZone(zoneData) {
    if (isVideoId(zoneData?.camera_id) || (!zoneData?.camera_id && studioState.isVideo)) return window.VideoStudioBridge?.saveVideoZone?.(zoneData, studioState, () => { setStudioMode('idle'); drawOverlay(); }) || Promise.resolve();
    if (!zoneData?.camera_id && !requireActiveCamera()) return Promise.resolve();
    return studioRequest('/api/scenarios/zones', jsonPost(zoneData), 'Zone Saved', `Spatial zone '${zoneData.name}' saved.`, 'Error saving zone', () => {
      setStudioMode('idle'); updateStudioStatus(`Zone '${zoneData.name}' saved successfully.`); window.StudioOverlays?.invalidateLiveScenario?.(zoneData.camera_id); loadCameraScenario(zoneData.camera_id);
    });
  }

  function deleteZone(camera_id, zone_name) {
    if (!camera_id || !confirm(`Delete zone '${zone_name}'?`)) return;
    return studioRequest(`/api/scenarios/zones/${encodeURIComponent(camera_id)}/${encodeURIComponent(zone_name)}`, { method: 'DELETE' },
      'Zone Deleted', `Zone '${zone_name}' removed.`, 'Error deleting zone', () => { updateStudioStatus(`Deleted zone '${zone_name}'.`); window.StudioOverlays?.invalidateLiveScenario?.(camera_id); loadCameraScenario(camera_id); });
  }

  function saveTripwire(tripwireData) {
    if (isVideoId(tripwireData?.camera_id) || (!tripwireData?.camera_id && studioState.isVideo)) return window.VideoStudioBridge?.saveVideoTripwire?.(tripwireData, studioState, () => { setStudioMode('idle'); drawOverlay(); }) || Promise.resolve();
    if (!tripwireData?.camera_id && !requireActiveCamera()) return Promise.resolve();
    return studioRequest('/api/scenarios/tripwires', jsonPost(tripwireData), 'Tripwire Saved', `Directional tripwire '${tripwireData.name}' saved.`, 'Error saving tripwire', () => {
      setStudioMode('idle'); updateStudioStatus(`Tripwire '${tripwireData.name}' saved successfully.`); window.StudioOverlays?.invalidateLiveScenario?.(tripwireData.camera_id); loadCameraScenario(tripwireData.camera_id);
    });
  }

  function deleteTripwire(camera_id, tripwire_name) {
    if (!camera_id || !confirm(`Delete tripwire '${tripwire_name}'?`)) return;
    return studioRequest(`/api/scenarios/tripwires/${encodeURIComponent(camera_id)}/${encodeURIComponent(tripwire_name)}`, { method: 'DELETE' },
      'Tripwire Deleted', `Tripwire '${tripwire_name}' removed.`, 'Error deleting tripwire', () => { updateStudioStatus(`Deleted tripwire '${tripwire_name}'.`); window.StudioOverlays?.invalidateLiveScenario?.(camera_id); loadCameraScenario(camera_id); });
  }

  function saveHomographyCalibration(data) {
    if (isVideoId(data?.camera_id) || (!data?.camera_id && !requireActiveCamera())) return Promise.resolve();
    return studioRequest('/api/scenarios/homography', jsonPost(data), 'Calibration Saved', `Homography calibrated for ${data.camera_id}.`, 'Calibration Error', (result) => {
      studioState.homography = result.homography || data; setStudioMode('idle'); window.StudioOverlays?.invalidateLiveScenario?.(data.camera_id);
      updateStudioStatus(`Homography calibrated for ${data.camera_id} (${data.metric_width}m x ${data.metric_height}m).`);
      drawOverlay(); renderBEVMinimap(true);
    });
  }

  async function loadTopologyLinks() {
    try { const res = await fetch('/api/topology/transitions'); if (!res.ok) return; studioState.topologyLinks = await res.json(); window.StudioOverlays?.renderTopologyLinksUI(); }
    catch (err) { console.warn('Failed to load topology transitions:', err); }
  }

  const saveTopologyLink = (linkData) => studioRequest('/api/topology/transitions', jsonPost(linkData), 'Transition Saved', 'Spatial transition link established.', 'Transition Error', () => {
    updateStudioStatus('Transition link active.'); loadTopologyLinks();
  });

  function deleteTopologyLink(linkId) {
    if (!confirm(`Remove transition link '${linkId}'?`)) return;
    return studioRequest(`/api/topology/transitions/${encodeURIComponent(linkId)}`, { method: 'DELETE' }, 'Transition Removed', `Link '${linkId}' deleted.`, 'Transition Delete Error', () => loadTopologyLinks());
  }

  function mountStudioOverlayBar() {
    const bar = document.getElementById('studio-overlay-control-bar');
    if (!bar || !window.OverlayControlBar?.renderScrubberBar) return;
    window.OverlayControlBar.renderScrubberBar(bar, {
      descriptors: [], showFeaturePills: true, variant: 'studio', featureToggles: window.OverlayControlBar.STUDIO_FEATURE_TOGGLES,
      featureVisibility: studioState.overlayVisibility, onToggleFeature: (key, enabled) => { studioState.overlayVisibility[key] = Boolean(enabled); drawOverlay(); },
    });
  }

  function bindStudioUI() {
    document.getElementById('btn-mode-draw-zone')?.addEventListener('click', () => setStudioMode(studioState.mode === 'draw_zone' ? 'idle' : 'draw_zone'));
    document.getElementById('btn-mode-draw-tripwire')?.addEventListener('click', () => setStudioMode(studioState.mode === 'draw_tripwire' ? 'idle' : 'draw_tripwire'));
    document.getElementById('btn-mode-homography')?.addEventListener('click', () => setStudioMode(studioState.mode === 'calibrate_homography' ? 'idle' : 'calibrate_homography'));
    document.getElementById('btn-studio-place-hud')?.addEventListener('click', () => setStudioMode(studioState.mode === 'place_hud' ? 'idle' : 'place_hud'));
    document.getElementById('btn-studio-bev-quad-toggle')?.addEventListener('click', () => {
      setBevQuadMode(BEV_QUAD_MODES[(BEV_QUAD_MODES.indexOf(studioState.bevQuadMode) + 1) % BEV_QUAD_MODES.length]);
    });
    document.getElementById('btn-studio-clear')?.addEventListener('click', () => {
      setStudioMode('idle'); studioState.points = []; drawOverlay(); updateStudioStatus('Canvas cleared. Mode: Idle.');
    });
    (window.StudioMedia || window.StudioCanvas)?.bindFreezeControl?.(() => studioState.activeCamera);
    mountStudioOverlayBar();
    document.getElementById('studio-live-img')?.addEventListener?.('load', () => drawOverlay());
    document.getElementById('studio-video-player')?.addEventListener?.('loadedmetadata', () => drawOverlay());
    document.getElementById('studio-video-player')?.addEventListener?.('loadeddata', () => drawOverlay());
    document.getElementById('studio-video-player')?.addEventListener?.('seeked', () => drawOverlay());
    document.getElementById('studio-camera-select')?.addEventListener('change', (e) => {
      const rawVal = e.target.value;
      if (!rawVal) return;
      const isVideo = rawVal.startsWith('video:') || e.target.selectedOptions?.[0]?.parentElement?.label === 'Recorded Videos';
      const targetId = rawVal.startsWith('video:') ? rawVal.slice(6) : rawVal;
      studioState.activeCamera = targetId; studioState.isVideo = isVideo;
      studioState.cameraName = e.target.selectedOptions?.[0]?.textContent || targetId;
      window.StudioShapeEditor?.cancelDrag?.(); setStudioMode('idle');
      window.ActiveSourceContext?.set?.(isVideo ? { kind: 'video', videoFilename: targetId } : { kind: 'camera', cameraId: targetId }, { skipLegacyCamera: true });
      updateStudioStatus(isVideo ? `Loaded recorded video '${targetId}' (video-scoped zones & HUDs).` : `Loaded scenario profile for '${targetId}'.`);
      loadCameraScenario(targetId); applyStudioChannel(targetId, isVideo);
      if (!isVideo) window.StudioMedia?.syncStudioCameraTelemetry?.(targetId);
    });
    document.getElementById('btn-add-transition-link')?.addEventListener('click', () => window.ScenarioModals?.openTransitionLinkModal(studioState.activeCamera));
    window.ScenarioModals?.init({
      onSaveZone: (data) => requireActiveCamera() && saveZone({ ...data, camera_id: studioState.activeCamera }),
      onSaveTripwire: (data) => requireActiveCamera() && saveTripwire({ ...data, camera_id: studioState.activeCamera }),
      onSaveHomography: (data) => requireActiveCamera() && saveHomographyCalibration({ ...data, camera_id: studioState.activeCamera }),
      onSaveTransition: (data) => saveTopologyLink(data),
      onCancel: () => setStudioMode('idle'),
    });
  }
  let minimapTimer = null, lastStudioTabActive = null;
  const isStudioTabActive = () => Boolean(document.getElementById('tab-studio')?.classList?.contains('active'));
  function startMinimapLoop() {
    if (minimapTimer !== null) return;
    minimapTimer = setInterval(() => { if (!document?.hidden && (isStudioTabActive() || studioState.overlays.bev_minimap)) renderBEVMinimap(); }, 2000);
  }
  function stopMinimapLoop() { if (minimapTimer !== null) { clearInterval(minimapTimer); minimapTimer = null; } }
  function syncStudioTabState(isActive) {
    const active = typeof isActive === 'boolean' ? isActive : isStudioTabActive();
    if (active === lastStudioTabActive) return;
    lastStudioTabActive = active;
    if (active) {
      if (studioState.activeCamera) {
        const selIsVid = document.getElementById('studio-camera-select')?.selectedOptions?.[0]?.parentElement?.label === 'Recorded Videos';
        (window.StudioMedia || window.StudioCanvas)?.attachStudioMedia?.(studioState.activeCamera, selIsVid || studioState.isVideo, true);
        if (!selIsVid && !studioState.isVideo) window.StudioMedia?.syncStudioCameraTelemetry?.(studioState.activeCamera);
        drawOverlay();
      }
      renderBEVMinimap(); startMinimapLoop();
    } else { window.StudioMedia?.detachStudioMedia?.(); stopMinimapLoop(); }
  }
  window.addEventListener('tab-changed', (ev) => syncStudioTabState(ev?.detail?.activeTab ? ev.detail.activeTab === 'tab-studio' : isStudioTabActive()));
  window.Studio = {
    init: initStudio, getState: () => ({ ...studioState }), setMode: setStudioMode, setBevQuadMode, getBevQuadMode: () => studioState.bevQuadMode,
    drawOverlay, saveHomographyCalibration, deleteZone, deleteTripwire, deleteTopologyLink,
    loadStudioChannels, renderBEV: renderBEVMinimap, startMinimapLoop, stopMinimapLoop,
    syncStudioTabState, syncTabVisibility: syncStudioTabState,
    selectZoneById: (id) => window.StudioCanvas?.selectZoneById?.(id, studioState, { updateStatus: updateStudioStatus, drawOverlay }),
    searchJourney: (q) => window.JourneySearch?.search(q), exportJourney: (q) => window.JourneySearch?.exportVideo(q),
  };
  document.addEventListener('DOMContentLoaded', initStudio);
})();

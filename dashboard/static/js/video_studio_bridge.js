/**
 * Video-Scoped Studio Scenario & HUB Authoring Bridge (OBS-161).
 *
 * Routes `#studio` zone, tripwire, and HUB edits for recorded video channels
 * through `/api/video-scenarios/{filename}` and `/api/videos/{filename}/metadata/hubs`
 * backed by SQLite `video_metadata`, while preserving `OBS-110` live-camera
 * isolation on `/api/scenarios/*` and `configs/scenarios.yaml`.
 */
(function initVideoStudioBridge() {
  const VIDEO_EXT_RE = /\.(mp4|mkv|avi|mov|webm|m4v|m3u8)$/i;
  let _hooksInstalled = false;

  function isVideoTarget(id) {
    const clean = String(id || '').trim();
    return Boolean(clean) && (VIDEO_EXT_RE.test(clean) || clean.startsWith('video:'));
  }

  function stripVideoPrefix(id) {
    const clean = String(id || '').trim();
    return clean.startsWith('video:') ? clean.slice(6) : clean;
  }

  function toStudioZone(z) {
    const pts = Array.isArray(z.polygon) ? z.polygon : (Array.isArray(z.points) ? z.points : []);
    return {
      name: String(z.name || 'Zone'),
      polygon: pts.map((p) => [Math.round(Number(p[0]) || 0), Math.round(Number(p[1]) || 0)]),
      points: pts.map((p) => [Math.round(Number(p[0]) || 0), Math.round(Number(p[1]) || 0)]),
      color: Array.isArray(z.color) && z.color.length >= 3 ? z.color : [0, 255, 136],
      dwell_threshold: Number(z.dwell_threshold ?? z.dwell_threshold_sec ?? 5),
      capacity_limit: z.capacity_limit ?? z.max_occupancy ?? null,
      zone_type: z.zone_type || 'general',
      active: z.active !== false,
    };
  }

  function fromStudioZone(z) {
    const pts = Array.isArray(z.polygon) ? z.polygon : (Array.isArray(z.points) ? z.points : []);
    return {
      name: String(z.name || 'Zone'),
      points: pts.map((p) => [Number(p[0]) || 0, Number(p[1]) || 0]),
      zone_type: z.zone_type || 'general',
      color: Array.isArray(z.color) && z.color.length >= 3 ? z.color : [0, 255, 136],
      max_occupancy: z.capacity_limit ?? z.max_occupancy ?? null,
      dwell_threshold_sec: z.dwell_threshold ?? z.dwell_threshold_sec ?? 5,
      active: z.active !== false,
    };
  }

  function toStudioTripwire(tw) {
    const seg = Array.isArray(tw.line_segment) && tw.line_segment.length >= 2
      ? tw.line_segment
      : [tw.pt1 || [0, 0], tw.pt2 || [100, 100]];
    const p1 = [Math.round(Number(seg[0][0]) || 0), Math.round(Number(seg[0][1]) || 0)];
    const p2 = [Math.round(Number(seg[1][0]) || 0), Math.round(Number(seg[1][1]) || 0)];
    return {
      name: String(tw.name || 'Tripwire'),
      line_segment: [p1, p2],
      pt1: p1,
      pt2: p2,
      color: Array.isArray(tw.color) && tw.color.length >= 3 ? tw.color : [0, 200, 255],
      bidirectional: tw.bidirectional !== false,
      direction_label_pos: tw.direction_label_pos || 'IN',
      direction_label_neg: tw.direction_label_neg || 'OUT',
      active: tw.active !== false,
    };
  }

  function fromStudioTripwire(tw) {
    const seg = Array.isArray(tw.line_segment) && tw.line_segment.length >= 2
      ? tw.line_segment
      : [tw.pt1 || [0, 0], tw.pt2 || [100, 100]];
    return {
      name: String(tw.name || 'Tripwire'),
      pt1: [Number(seg[0][0]) || 0, Number(seg[0][1]) || 0],
      pt2: [Number(seg[1][0]) || 0, Number(seg[1][1]) || 0],
      direction_label_pos: tw.direction_label_pos || 'IN',
      direction_label_neg: tw.direction_label_neg || 'OUT',
      color: Array.isArray(tw.color) && tw.color.length >= 3 ? tw.color : [0, 200, 255],
      active: tw.active !== false,
    };
  }

  async function loadIntoStudio(videoId, studioState, drawOverlay) {
    const filename = stripVideoPrefix(videoId);
    if (!filename || !studioState) return null;
    try {
      const res = await fetch(`/api/video-scenarios/${encodeURIComponent(filename)}`);
      if (!res.ok) return null;
      const data = await res.json();
      studioState.zones = (data.zones || []).map(toStudioZone);
      studioState.tripwires = (data.tripwires || []).map(toStudioTripwire);
      studioState.homography = null;
      if (data.hubs && window.HudHubManager?.setHubs) {
        window.HudHubManager.setHubs(videoId, data.hubs, { syncDom: false });
        window.HudHubManager.renderStudioHubPills?.(videoId);
      }
      window.StudioOverlays?.renderScenarioListUI?.();
      if (typeof drawOverlay === 'function') drawOverlay();
      else window.Studio?.drawOverlay?.();
      const banner = document.getElementById('studio-status-banner');
      if (banner) banner.textContent = `Editing video-scoped scenario & HUBs for '${filename}' (isolated from live cameras).`;
      return data;
    } catch (err) {
      console.warn('VideoStudioBridge: failed to load video scenario', err);
      return null;
    }
  }

  async function persistVideoScenario(videoId, studioState, okTitle, okBody) {
    const filename = stripVideoPrefix(videoId);
    if (!filename || !studioState) return null;
    const payload = {
      zones: (studioState.zones || []).map(fromStudioZone),
      tripwires: (studioState.tripwires || []).map(fromStudioTripwire),
    };
    const res = await fetch(`/api/video-scenarios/${encodeURIComponent(filename)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      window.showToast?.('Video Scenario Error', err.detail || 'Failed to save video scenario.', 'error');
      return null;
    }
    const saved = await res.json();
    studioState.zones = (saved.zones || []).map(toStudioZone);
    studioState.tripwires = (saved.tripwires || []).map(toStudioTripwire);
    window.VideoHudOverlay?.invalidate?.(filename);
    window.StudioOverlays?.renderScenarioListUI?.();
    window.Studio?.drawOverlay?.();
    if (okTitle) window.showToast?.(okTitle, okBody || '', 'success');
    return saved;
  }

  async function persistVideoHubs(videoId, hubsPatch) {
    const filename = stripVideoPrefix(videoId);
    if (!filename) return null;
    const res = await fetch(`/api/videos/${encodeURIComponent(filename)}/metadata/hubs`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ hubs: hubsPatch }),
    });
    if (!res.ok) return null;
    const saved = await res.json();
    if (saved.hubs && window.HudHubManager?.setHubs) {
      window.HudHubManager.setHubs(videoId, saved.hubs, { syncDom: false });
      window.HudHubManager.renderStudioHubPills?.(videoId);
    }
    window.VideoHudOverlay?.invalidate?.(filename);
    window.Studio?.drawOverlay?.();
    return saved;
  }

  async function saveVideoZone(zoneData, studioState, onDone) {
    if (!zoneData || !studioState) return null;
    const nextZone = toStudioZone(zoneData);
    studioState.zones = (studioState.zones || []).filter((z) => z.name !== nextZone.name).concat([nextZone]);
    const saved = await persistVideoScenario(
      zoneData.camera_id || studioState.activeCamera,
      studioState,
      'Video Zone Saved',
      `Video-scoped zone '${nextZone.name}' saved.`,
    );
    if (typeof onDone === 'function') onDone(saved);
    return saved;
  }

  async function saveVideoTripwire(tripwireData, studioState, onDone) {
    if (!tripwireData || !studioState) return null;
    const nextTw = toStudioTripwire(tripwireData);
    studioState.tripwires = (studioState.tripwires || []).filter((t) => t.name !== nextTw.name).concat([nextTw]);
    const saved = await persistVideoScenario(
      tripwireData.camera_id || studioState.activeCamera,
      studioState,
      'Video Tripwire Saved',
      `Video-scoped tripwire '${nextTw.name}' saved.`,
    );
    if (typeof onDone === 'function') onDone(saved);
    return saved;
  }

  async function toggleVideoScenarioActive(kind, videoId, name, nextActive, studioState) {
    if (!studioState) return false;
    const list = kind === 'zone' ? studioState.zones : studioState.tripwires;
    const hit = (list || []).find((it) => it && it.name === name);
    if (!hit) return false;
    hit.active = Boolean(nextActive);
    const saved = await persistVideoScenario(
      videoId,
      studioState,
      'Video Scenario Updated',
      `${kind === 'zone' ? 'Zone' : 'Tripwire'} '${name}' ${nextActive ? 'activated' : 'deactivated'}.`,
    );
    return Boolean(saved);
  }

  function installHubManagerHooks() {
    const hm = window.HudHubManager;
    if (!hm || hm.__videoBridgeWrapped) return;
    hm.__videoBridgeWrapped = true;
    const origSavePos = hm.saveHubPosition;
    const origSetVis = hm.setHubVisibility;
    const origUpsert = hm.upsertCustomHub;
    const origDelete = hm.deleteCustomHub;

    hm.saveHubPosition = async function saveHubPositionBridge(id, hubId, pos) {
      if (!isVideoTarget(id)) return origSavePos.call(this, id, hubId, pos);
      const cur = hm.getHub?.(id, hubId) || { id: hubId, kind: hubId === 'canvas_hub' ? 'canvas_hub' : 'custom' };
      const updated = { ...cur, x: pos.x, y: pos.y, anchor: pos.anchor || cur.anchor || 'top-left' };
      await persistVideoHubs(id, { [hubId]: updated });
      return updated;
    };
    hm.setHubVisibility = async function setHubVisibilityBridge(id, hubId, visible) {
      if (!isVideoTarget(id)) return origSetVis.call(this, id, hubId, visible);
      const cur = hm.getHub?.(id, hubId) || { id: hubId, kind: hubId === 'canvas_hub' ? 'canvas_hub' : 'custom' };
      await persistVideoHubs(id, { [hubId]: { ...cur, visible: Boolean(visible) } });
      return Boolean(visible);
    };
    hm.upsertCustomHub = async function upsertCustomHubBridge(id, hub) {
      if (!isVideoTarget(id)) return origUpsert.call(this, id, hub);
      const hubId = hub?.id || `custom_${Date.now().toString(36)}`;
      await persistVideoHubs(id, { [hubId]: { ...hub, id: hubId } });
      return hubId;
    };
    hm.deleteCustomHub = async function deleteCustomHubBridge(id, hubId) {
      if (!isVideoTarget(id)) return origDelete.call(this, id, hubId);
      await persistVideoHubs(id, { [hubId]: null });
      return true;
    };
  }

  function installStudioHooks() {
    if (_hooksInstalled) return;
    _hooksInstalled = true;
    installHubManagerHooks();
    const studio = window.Studio;
    if (studio && !studio.__videoBridgeWrapped) {
      studio.__videoBridgeWrapped = true;
      const origDelZone = studio.deleteZone;
      const origDelTw = studio.deleteTripwire;
      studio.deleteZone = async function deleteZoneBridge(id, name) {
        if (!isVideoTarget(id)) return origDelZone.call(this, id, name);
        const st = window.StudioOverlays?._getState?.();
        if (!st || (typeof confirm === 'function' && !confirm(`Delete video zone '${name}'?`))) return;
        st.zones = (st.zones || []).filter((z) => z.name !== name);
        return persistVideoScenario(id, st, 'Video Zone Deleted', `Zone '${name}' removed.`);
      };
      studio.deleteTripwire = async function deleteTripwireBridge(id, name) {
        if (!isVideoTarget(id)) return origDelTw.call(this, id, name);
        const st = window.StudioOverlays?._getState?.();
        if (!st || (typeof confirm === 'function' && !confirm(`Delete video tripwire '${name}'?`))) return;
        st.tripwires = (st.tripwires || []).filter((t) => t.name !== name);
        return persistVideoScenario(id, st, 'Video Tripwire Deleted', `Tripwire '${name}' removed.`);
      };
    }
  }

  window.VideoStudioBridge = {
    isVideoTarget,
    stripVideoPrefix,
    canEditVideo: (id) => isVideoTarget(id),
    toStudioZone,
    fromStudioZone,
    toStudioTripwire,
    fromStudioTripwire,
    loadIntoStudio,
    persistVideoScenario,
    persistVideoHubs,
    saveVideoZone,
    saveVideoTripwire,
    toggleVideoScenarioActive,
    installHooks: installStudioHooks,
  };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', installStudioHooks);
    else installStudioHooks();
  }
})();

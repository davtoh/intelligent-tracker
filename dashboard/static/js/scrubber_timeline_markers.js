/**
 * Intelligent Tracker - Layer-Filtered Event Marker Timeline & Hover Popover (OBS-129).
 * Subscribes to OverlayLayers & ScrubberOverlay visibility without modifying
 * near-cap overlay_layers.js or scrubber_overlay.js.
 */
(function initScrubberTimelineMarkers(global) {
  'use strict';

  const KIND_LABELS = { detection: 'Detection', crossing: 'Crossing', alarm: 'Alarm' };
  let lastMarkers = [];
  let lastDurationSec = 0;
  let fallbackEvents = [];
  let hooksBound = false;
  let playerBound = null;

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatOffset(sec) {
    const safe = Math.max(0, Number(sec) || 0);
    const m = Math.floor(safe / 60);
    const s = Math.floor(safe % 60);
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function resolveAlertKind(ev) {
    const raw = String(ev?.event_type || ev?.type || ev?.kind || '').toLowerCase();
    if (raw.includes('tripwire') || raw.includes('crossing')) return 'crossing';
    return 'alarm';
  }

  function extractReportMarkers(report, meta, vis, out) {
    if (!report || typeof report !== 'object') return;
    if (vis.bboxes !== false && Array.isArray(report.entities)) {
      report.entities.forEach((ent) => {
        const label = ent?.entity?.name || ent?.entity_name || (ent?.entity?.id ? `Entity #${ent.entity.id}` : 'Entity');
        const className = ent?.entity?.category || ent?.category || ent?.class_name || '';
        const direct = ent?.first_seen_sec ?? ent?.media_offset_sec ?? ent?.offset_sec;
        if (direct !== undefined && direct !== null && Number.isFinite(Number(direct))) {
          out.push({ offsetSec: Number(direct), kind: 'detection', label, className, confidence: ent?.confidence ?? null, ...meta });
        } else if (Array.isArray(ent?.timeline)) {
          ent.timeline.forEach((item) => {
            const off = item?.media_offset_sec ?? item?.offset_sec;
            if (off !== undefined && off !== null && Number.isFinite(Number(off))) {
              out.push({ offsetSec: Number(off), kind: 'detection', label, className: item?.class_name || className, confidence: item?.confidence ?? null, ...meta });
            }
          });
        }
      });
    }
    if (vis.tripwires !== false && Array.isArray(report.tripwire_events)) {
      report.tripwire_events.forEach((ev) => {
        const off = ev?.media_offset_sec ?? ev?.offset_sec ?? ev?.time;
        if (off !== undefined && off !== null && Number.isFinite(Number(off))) {
          out.push({ offsetSec: Number(off), kind: 'crossing', label: ev.tripwire_name || ev.tripwire_id || ev.label || 'Tripwire Crossing', className: ev.class_name || '', confidence: ev.confidence ?? null, ...meta });
        }
      });
    }
    if (vis.zones !== false && Array.isArray(report.zone_events)) {
      report.zone_events.forEach((ev) => {
        const off = ev?.media_offset_sec ?? ev?.offset_sec ?? ev?.time;
        if (off !== undefined && off !== null && Number.isFinite(Number(off))) {
          out.push({ offsetSec: Number(off), kind: 'alarm', label: ev.zone_name || ev.zone_id || ev.event_type || 'Zone Event', className: ev.class_name || '', confidence: ev.confidence ?? null, ...meta });
        }
      });
    }
    if (Array.isArray(report.alerts)) {
      report.alerts.forEach((al) => {
        const off = al?.media_offset_sec ?? al?.offset_sec ?? al?.time;
        if (off === undefined || off === null || !Number.isFinite(Number(off))) return;
        const kind = resolveAlertKind(al);
        if (kind === 'crossing' && vis.tripwires === false) return;
        out.push({ offsetSec: Number(off), kind, label: al.message || al.event_type || KIND_LABELS[kind], className: al.class_name || '', confidence: al.confidence ?? null, ...meta });
      });
    }
  }

  function extractFrameDetectionsMarkers(layer, meta, vis, out) {
    if (vis.bboxes === false || !Array.isArray(layer?.frameDetections)) return;
    layer.frameDetections.forEach((rec) => {
      const t = Number(rec?.time);
      if (!Number.isFinite(t) || t < 0 || !Array.isArray(rec?.tracks)) return;
      rec.tracks.forEach((trk) => {
        const label = trk.entity_name || trk.name || trk.label || (trk.entity_id ? `Entity #${trk.entity_id}` : (trk.track_id != null ? `Track #${trk.track_id}` : 'Detection'));
        out.push({
          offsetSec: t, kind: 'detection', label: String(label),
          className: trk.class_name || trk.label || '', confidence: trk.confidence ?? trk.score ?? null, ...meta,
        });
      });
    });
  }

  function clusterMarkers(rawMarkers, durationSec) {
    const dur = Number(durationSec) || 0;
    const buckets = new Map();
    rawMarkers.forEach((m) => {
      if (!Number.isFinite(m.offsetSec) || m.offsetSec < 0) return;
      const key = `${m.kind}::${m.runId}::${Math.round(m.offsetSec * 2)}`;
      const existing = buckets.get(key);
      if (!existing) {
        const clamped = dur > 0 ? Math.max(0, Math.min(dur, m.offsetSec)) : m.offsetSec;
        buckets.set(key, { ...m, offsetSec: clamped, pct: dur > 0 ? (clamped / dur) * 100 : 0, count: 1 });
      } else {
        existing.count += 1;
        if ((Number(m.confidence) || 0) > (Number(existing.confidence) || 0)) {
          existing.label = m.label;
          existing.className = m.className || existing.className;
          existing.confidence = m.confidence;
        }
      }
    });
    return Array.from(buckets.values()).sort((a, b) => a.offsetSec - b.offsetSec);
  }

  function extractMarkers(opts = {}) {
    const descriptors = Array.isArray(opts.descriptors) ? opts.descriptors : [];
    const activeSet = opts.activeRunIds instanceof Set
      ? opts.activeRunIds
      : (Array.isArray(opts.activeRunIds) ? new Set(opts.activeRunIds.map(String)) : null);
    const activeLayers = opts.activeLayers || null;
    const vis = opts.featureVisibility || global.ScrubberOverlay?.getFeatureVisibility?.() || {};
    const durationSec = Number(opts.durationSec) || 0;
    const raw = [];

    if (descriptors.length > 0) {
      descriptors.forEach((desc) => {
        const rid = String(desc?.runId || '');
        if (!rid || (activeSet && !activeSet.has(rid))) return;
        const meta = {
          runId: rid,
          runLabel: desc.shortLabel || (desc.runNum ? `R${desc.runNum}` : rid),
          color: desc.palette?.stroke || desc.palette?.fill || '#06b6d4',
        };
        extractReportMarkers(desc.run?.report, meta, vis, raw);
        const layer = activeLayers instanceof Map ? activeLayers.get(rid) : activeLayers?.[rid];
        extractFrameDetectionsMarkers(layer, meta, vis, raw);
      });
    } else if (opts.fallbackReport) {
      extractReportMarkers(opts.fallbackReport, { runId: 'default', runLabel: 'Run', color: '#06b6d4' }, vis, raw);
    }
    return clusterMarkers(raw, durationSec);
  }

  function ensurePopover(container) {
    const host = container?.parentElement || container;
    if (!host || typeof document === 'undefined') return null;
    let pop = host.querySelector('.scrubber-marker-popover');
    if (!pop) {
      pop = document.createElement('div');
      pop.className = 'scrubber-marker-popover glass-panel';
      pop.hidden = true;
      pop.setAttribute('role', 'tooltip');
      host.appendChild(pop);
    }
    return pop;
  }

  function showPopover(pop, marker) {
    if (!pop || !marker) return;
    const baseEpoch = global.ScrubberPlaybackState?.getBaseEpoch?.() ?? null;
    const wall = baseEpoch != null ? (global.WallClock?.mediaWallClock?.(baseEpoch, marker.offsetSec) || '') : '';
    const confStr = marker.confidence != null && Number.isFinite(Number(marker.confidence))
      ? ` · ${(Number(marker.confidence) * 100).toFixed(0)}%`
      : '';
    const clsStr = marker.className && marker.className !== marker.label ? ` (${marker.className})` : '';
    const extraStr = marker.count > 1 ? ` +${marker.count - 1}` : '';
    const kindLabel = KIND_LABELS[marker.kind] || 'Event';
    pop.innerHTML = `<div class="marker-pop-head"><span class="marker-pop-kind marker-kind-${escapeHtml(marker.kind)}">${escapeHtml(kindLabel)}</span><span class="marker-pop-layer" style="border-color:${escapeHtml(marker.color)}">${escapeHtml(marker.runLabel)}</span><span class="marker-pop-time">${formatOffset(marker.offsetSec)}${wall ? ` · ${escapeHtml(wall)}` : ''}</span></div>`
      + `<div class="marker-pop-body">${escapeHtml(marker.label)}${escapeHtml(clsStr)}${escapeHtml(confStr)}${escapeHtml(extraStr)}</div>`;
    pop.style.left = `${Math.max(8, Math.min(92, marker.pct)).toFixed(2)}%`;
    pop.hidden = false;
  }

  function seekToMarker(marker) {
    const offsetSec = Number(marker?.offsetSec);
    if (!Number.isFinite(offsetSec)) return;
    const player = typeof document !== 'undefined' ? document.getElementById('scrubber-video-player') : null;
    if (player) {
      const dur = Number(player.duration) || Number(player.__dvrDurationSec) || 0;
      player.currentTime = dur > 0 ? Math.max(0, Math.min(dur, offsetSec)) : Math.max(0, offsetSec);
      const slider = document.getElementById('scrubber-timeline-slider');
      const disp = document.getElementById('scrubber-time-display');
      global.ScrubberPlaybackState?.updateTimelineUI?.(player, slider, disp, { forceSlider: true });
      global.ScrubberOverlay?.render?.(true);
    }
    if (typeof global.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      global.dispatchEvent(new CustomEvent('video-tick-seek', { detail: { offsetSec, marker } }));
    }
  }

  function bindMarkerInteractions(container, markers, pop) {
    container.querySelectorAll('.scrubber-timeline-marker').forEach((btn) => {
      const idx = Number(btn.getAttribute('data-marker-idx'));
      const marker = markers[idx];
      btn.addEventListener('mouseenter', () => showPopover(pop, marker));
      btn.addEventListener('focus', () => showPopover(pop, marker));
      btn.addEventListener('mouseleave', () => { if (pop) pop.hidden = true; });
      btn.addEventListener('blur', () => { if (pop) pop.hidden = true; });
      btn.addEventListener('click', (e) => { e.stopPropagation?.(); seekToMarker(marker); });
    });
    const host = container.parentElement;
    if (host && !host.__markerProximityBound) {
      host.__markerProximityBound = true;
      host.addEventListener('mousemove', (e) => {
        if (!lastMarkers.length || !host.getBoundingClientRect) return;
        const rect = host.getBoundingClientRect();
        if (!rect || rect.width <= 0) return;
        const pct = ((e.clientX - rect.left) / rect.width) * 100;
        let nearest = null;
        let best = 2.5;
        lastMarkers.forEach((m) => { const d = Math.abs(m.pct - pct); if (d <= best) { best = d; nearest = m; } });
        const curPop = host.querySelector('.scrubber-marker-popover');
        if (nearest) showPopover(curPop, nearest);
        else if (curPop && !e.target?.closest?.('.scrubber-timeline-marker')) curPop.hidden = true;
      });
      host.addEventListener('mouseleave', () => {
        const curPop = host.querySelector('.scrubber-marker-popover');
        if (curPop) curPop.hidden = true;
      });
    }
  }

  function renderMarkers(markers, durationSec, containerEl = null) {
    const container = containerEl || (typeof document !== 'undefined' ? document.getElementById('scrubber-timeline-ticks') : null);
    lastMarkers = Array.isArray(markers) ? markers : [];
    lastDurationSec = Number(durationSec) || lastDurationSec;
    if (!container) return [];
    const pop = ensurePopover(container);
    if (!lastMarkers.length) {
      container.innerHTML = '';
      if (pop) pop.hidden = true;
      return [];
    }
    container.innerHTML = lastMarkers.map((m, idx) => {
      const title = `${m.runLabel} ${KIND_LABELS[m.kind] || 'Event'}: ${m.label} @ ${formatOffset(m.offsetSec)}`;
      return `<button type="button" class="scrubber-tick scrubber-timeline-marker scrubber-marker-${escapeHtml(m.kind)}" style="left: ${m.pct.toFixed(2)}%; --marker-color: ${escapeHtml(m.color)};" data-marker-idx="${idx}" data-offset-sec="${m.offsetSec.toFixed(3)}" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}"></button>`;
    }).join('');
    bindMarkerInteractions(container, lastMarkers, pop);
    return lastMarkers;
  }

  function refresh() {
    const player = typeof document !== 'undefined' ? document.getElementById('scrubber-video-player') : null;
    const durationSec = Number(player?.duration) || Number(player?.__dvrDurationSec) || lastDurationSec || 0;
    const descriptors = global.OverlayLayers?.getLayerDescriptors?.() || [];
    const activeRunIds = global.OverlayLayers?.getActiveRunIds?.() || [];
    const activeLayers = global.ScrubberOverlay?.getActiveLayers?.() || null;
    const featureVisibility = global.ScrubberOverlay?.getFeatureVisibility?.() || null;
    if (descriptors.length > 0) {
      const markers = extractMarkers({ descriptors, activeRunIds, activeLayers, featureVisibility, durationSec });
      return renderMarkers(markers, durationSec);
    }
    if (fallbackEvents.length > 0 && durationSec > 0) {
      const converted = fallbackEvents.map((ev) => ({
        offsetSec: Number(ev.offset_sec ?? ev.media_offset_sec ?? 0),
        kind: ev.kind === 'alert' ? 'alarm' : (ev.kind || 'detection'),
        label: ev.label || 'Event', className: '', confidence: ev.confidence ?? null,
        runId: 'default', runLabel: 'Run', color: ev.kind === 'alert' ? '#ef4444' : '#06b6d4',
      }));
      return renderMarkers(clusterMarkers(converted, durationSec), durationSec);
    }
    return renderMarkers([], durationSec);
  }

  function wrapMethod(obj, name, afterFn) {
    if (!obj || typeof obj[name] !== 'function' || obj[name].__markersWrapped) return;
    const orig = obj[name];
    const wrapped = function (...args) {
      const res = orig.apply(this, args);
      afterFn(res, ...args);
      return res;
    };
    wrapped.__markersWrapped = true;
    obj[name] = wrapped;
  }

  function bindHooks() {
    if (!hooksBound) {
      hooksBound = true;
      ['toggleLayer', 'setAllLayers', 'syncRuns', 'activateRun'].forEach((m) => wrapMethod(global.OverlayLayers, m, () => refresh()));
      ['setFeatureVisibility', 'setLayer', 'removeLayer', 'clearLayers'].forEach((m) => wrapMethod(global.ScrubberOverlay, m, () => refresh()));
      if (global.VideoTimelineLinks && typeof global.VideoTimelineLinks.renderTimelineTicks === 'function' && !global.VideoTimelineLinks.__markersWrapped) {
        const origRenderTicks = global.VideoTimelineLinks.renderTimelineTicks;
        global.VideoTimelineLinks.renderTimelineTicks = function wrappedRenderTicks(events, dur, containerEl) {
          fallbackEvents = Array.isArray(events) ? events : [];
          lastDurationSec = Number(dur) || lastDurationSec;
          if ((global.OverlayLayers?.getLayerDescriptors?.() || []).length > 0) return refresh();
          const res = origRenderTicks.call(this, events, dur, containerEl);
          return refresh() || res;
        };
        global.VideoTimelineLinks.__markersWrapped = true;
      }
    }
    const player = typeof document !== 'undefined' ? document.getElementById('scrubber-video-player') : null;
    if (player && playerBound !== player && typeof player.addEventListener === 'function') {
      playerBound = player;
      player.addEventListener('loadedmetadata', () => refresh());
      player.addEventListener('durationchange', () => refresh());
    }
  }

  const api = {
    init: bindHooks, extractMarkers, renderMarkers, refresh,
    getLastMarkers: () => lastMarkers.slice(),
  };
  if (typeof window !== 'undefined') window.ScrubberTimelineMarkers = api;
  global.ScrubberTimelineMarkers = api;

  bindHooks();
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindHooks);
    else bindHooks();
  }
})(typeof window !== 'undefined' ? window : globalThis);

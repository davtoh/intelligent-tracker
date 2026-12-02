/**
 * Intelligent Tracker - Journey Filters, Pagination & Multi-Format Export Controller.
 * Coordinates date/time bounds, quick presets, free-space filtering, pagination, and ExportDialog.
 */

(function () {
  'use strict';

  const state = {
    page: 1,
    pageSize: 50,
    totalHops: 0,
    hasMore: false,
    cameraId: '',
    zoneId: '',
    bound: false,
  };

  function toUtcIso(rawVal) {
    const text = String(rawVal ?? '').trim();
    if (!text) return '';
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(text)) {
      const parsed = new Date(text);
      if (!Number.isNaN(parsed.getTime())) return parsed.toISOString();
    }
    return text;
  }

  function toLocalInputValue(dateObj) {
    const pad = (n) => String(n).padStart(2, '0');
    return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}`
      + `T${pad(dateObj.getHours())}:${pad(dateObj.getMinutes())}`;
  }

  function getFilterState(overrides = {}) {
    const startEl = document.getElementById('journey-start-time');
    const endEl = document.getElementById('journey-end-time');
    const zonesEl = document.getElementById('journey-zones-events-only');
    return {
      startTime: overrides.startTime !== undefined ? toUtcIso(overrides.startTime) : toUtcIso(startEl?.value || ''),
      endTime: overrides.endTime !== undefined ? toUtcIso(overrides.endTime) : toUtcIso(endEl?.value || ''),
      zonesEventsOnly: overrides.zonesEventsOnly !== undefined ? Boolean(overrides.zonesEventsOnly) : Boolean(zonesEl?.checked),
      cameraId: overrides.cameraId !== undefined ? String(overrides.cameraId || '').trim() : state.cameraId,
      zoneId: overrides.zoneId !== undefined ? String(overrides.zoneId || '').trim() : state.zoneId,
      page: overrides.page !== undefined ? Math.max(1, Number(overrides.page) || 1) : state.page,
      pageSize: overrides.pageSize !== undefined ? Math.max(1, Number(overrides.pageSize) || 50) : state.pageSize,
    };
  }

  function setFilterState(next = {}) {
    const startEl = document.getElementById('journey-start-time');
    const endEl = document.getElementById('journey-end-time');
    const zonesEl = document.getElementById('journey-zones-events-only');
    if (startEl && next.startTime !== undefined) startEl.value = String(next.startTime || '');
    if (endEl && next.endTime !== undefined) endEl.value = String(next.endTime || '');
    if (zonesEl && next.zonesEventsOnly !== undefined) zonesEl.checked = Boolean(next.zonesEventsOnly);
    if (next.cameraId !== undefined) state.cameraId = String(next.cameraId || '').trim();
    if (next.zoneId !== undefined) state.zoneId = String(next.zoneId || '').trim();
    if (next.page !== undefined) state.page = Math.max(1, Number(next.page) || 1);
    if (next.pageSize !== undefined) state.pageSize = Math.max(1, Number(next.pageSize) || 50);
  }

  function resetPage() {
    state.page = 1;
  }

  function buildSearchParams(q, overrides = {}) {
    const trimmed = String(q ?? '').trim();
    const base = /^\d+$/.test(trimmed)
      ? `track_id=${encodeURIComponent(trimmed)}`
      : `entity_name=${encodeURIComponent(trimmed)}`;
    const f = getFilterState(overrides);
    const extra = [];
    if (f.startTime) extra.push(`start_time=${encodeURIComponent(f.startTime)}`);
    if (f.endTime) extra.push(`end_time=${encodeURIComponent(f.endTime)}`);
    if (f.cameraId) extra.push(`camera_id=${encodeURIComponent(f.cameraId)}`);
    if (f.zoneId) extra.push(`zone_id=${encodeURIComponent(f.zoneId)}`);
    if (f.zonesEventsOnly) extra.push('zones_events_only=true');
    if (f.page > 1) extra.push(`page=${encodeURIComponent(f.page)}`);
    if (f.pageSize !== 50) extra.push(`page_size=${encodeURIComponent(f.pageSize)}`);
    return extra.length ? `${base}&${extra.join('&')}` : base;
  }

  function buildExportPayload(q, overrides = {}) {
    const trimmed = String(q ?? '').trim();
    const payload = /^\d+$/.test(trimmed) ? { track_id: parseInt(trimmed, 10) } : { entity_name: trimmed };
    const f = getFilterState(overrides);
    if (f.startTime) payload.start_time = f.startTime;
    if (f.endTime) payload.end_time = f.endTime;
    if (f.cameraId) payload.camera_id = f.cameraId;
    if (f.zoneId) payload.zone_id = f.zoneId;
    if (f.zonesEventsOnly) payload.zones_events_only = true;
    return payload;
  }

  function updatePagination(journey) {
    const bar = document.getElementById('journey-pagination-bar');
    const prevBtn = document.getElementById('btn-journey-prev');
    const nextBtn = document.getElementById('btn-journey-next');
    const infoEl = document.getElementById('journey-page-info');
    if (!bar) return;
    const total = Number(journey?.total_hops ?? journey?.hops?.length ?? 0);
    const page = Math.max(1, Number(journey?.page ?? state.page));
    const pageSize = Math.max(1, Number(journey?.page_size ?? state.pageSize));
    const hasMore = Boolean(journey?.has_more);
    state.page = page;
    state.pageSize = pageSize;
    state.totalHops = total;
    state.hasMore = hasMore;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    if (total === 0) {
      bar.classList?.add('hidden');
      return;
    }
    bar.classList?.remove('hidden');
    if (infoEl) infoEl.textContent = `Page ${page} of ${totalPages} (${total} hops)`;
    if (prevBtn) prevBtn.disabled = page <= 1;
    if (nextBtn) nextBtn.disabled = !hasMore && page >= totalPages;
  }

  function applyPreset(preset) {
    const startEl = document.getElementById('journey-start-time');
    const endEl = document.getElementById('journey-end-time');
    const now = new Date();
    if (preset === 'all') {
      if (startEl) startEl.value = '';
      if (endEl) endEl.value = '';
    } else {
      const hoursMap = { '1h': 1, '24h': 24, '7d': 168 };
      const hours = hoursMap[preset] || 24;
      const from = new Date(now.getTime() - hours * 3600 * 1000);
      if (startEl) startEl.value = toLocalInputValue(from);
      if (endEl) endEl.value = toLocalInputValue(now);
    }
    resetPage();
    const q = (document.getElementById('journey-search-query')?.value || '').trim();
    if (q) window.JourneySearch?.search?.(q);
  }

  async function exportTranscript(entityNameOrId, fmt = 'vtt') {
    const statusDiv = document.getElementById('journey-export-status');
    const q = String(entityNameOrId ?? '').trim();
    if (!q) {
      if (statusDiv) statusDiv.innerHTML = '<div class="alert alert-danger">Enter an entity name or numeric Track ID first.</div>';
      return null;
    }
    const qs = buildSearchParams(q, { page: 1 });
    const url = `/api/journey/export-transcript?format=${encodeURIComponent(fmt)}&${qs}`;
    if (statusDiv) statusDiv.innerHTML = `⏳ Generating ${fmt.toUpperCase()} journey transcript...`;
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`Transcript export failed (${res.status})`);
      const text = await res.text();
      if (typeof Blob !== 'undefined' && typeof URL?.createObjectURL === 'function' && typeof document?.createElement === 'function') {
        const blob = new Blob([text], { type: res.headers?.get?.('content-type') || 'text/plain;charset=utf-8' });
        const dlUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = dlUrl;
        a.download = `journey_${q.replace(/[^a-z0-9_-]+/gi, '_').toLowerCase()}.${fmt}`;
        a.click?.();
        setTimeout(() => URL.revokeObjectURL?.(dlUrl), 1000);
      }
      if (statusDiv) {
        statusDiv.innerHTML = `<div class="alert alert-success">✅ <strong>${fmt.toUpperCase()} Transcript Ready!</strong> <a href="${url}" class="btn btn-sm btn-primary" download>⬇️ Download .${fmt}</a></div>`;
      }
      return text;
    } catch (err) {
      if (statusDiv) statusDiv.innerHTML = `<div class="alert alert-danger">❌ Transcript export failed: ${err.message}</div>`;
      return null;
    }
  }

  function openExportDialog(entityNameOrId) {
    const q = String(entityNameOrId ?? '').trim();
    if (!q) {
      window.JourneySearch?.exportVideo?.('');
      return;
    }
    if (!window.ExportDialog?.open) {
      window.JourneySearch?.exportVideo?.(q);
      return;
    }
    window.ExportDialog.open({
      title: 'Export Entity Journey',
      subtitle: `Choose an export format for "${q}":`,
      formats: [
        { id: 'mp4', label: 'MP4 Video + Captions', desc: 'Padded source-video cuts with synced .vtt & .srt sidecars', icon: '🎬' },
        { id: 'vtt', label: 'WebVTT Transcript (.vtt)', desc: 'HTML5 video caption track with hop timestamps', icon: '💬' },
        { id: 'srt', label: 'SubRip Transcript (.srt)', desc: 'Standard video subtitle transcript', icon: '📝' },
        { id: 'json', label: 'JSON Journey (.json)', desc: 'Full structured hops, events & provenance', icon: '📦' },
        { id: 'csv', label: 'CSV Table (.csv)', desc: 'Spreadsheet-ready hop and dwell summary', icon: '📊' },
      ],
      onSelect: (fmt) => {
        if (fmt === 'mp4') window.JourneySearch?.exportVideo?.(q);
        else exportTranscript(q, fmt);
      },
    });
  }

  function bindJourneyControls() {
    if (state.bound) return;
    state.bound = true;
    const triggerSearch = () => {
      const q = (document.getElementById('journey-search-query')?.value || '').trim();
      if (q) window.JourneySearch?.search?.(q);
    };
    const zonesEl = document.getElementById('journey-zones-events-only');
    if (zonesEl) zonesEl.addEventListener('change', () => { resetPage(); triggerSearch(); });
    const startEl = document.getElementById('journey-start-time');
    if (startEl) startEl.addEventListener('change', () => { resetPage(); triggerSearch(); });
    const endEl = document.getElementById('journey-end-time');
    if (endEl) endEl.addEventListener('change', () => { resetPage(); triggerSearch(); });
    const prevBtn = document.getElementById('btn-journey-prev');
    if (prevBtn) prevBtn.addEventListener('click', () => { if (state.page > 1) { state.page -= 1; triggerSearch(); } });
    const nextBtn = document.getElementById('btn-journey-next');
    if (nextBtn) nextBtn.addEventListener('click', () => { if (state.hasMore) { state.page += 1; triggerSearch(); } });
    const filterBar = document.getElementById('journey-filters-bar');
    if (filterBar) {
      filterBar.addEventListener('click', (e) => {
        const btn = e.target?.closest ? e.target.closest('[data-journey-preset]') : null;
        if (btn?.dataset?.journeyPreset) applyPreset(btn.dataset.journeyPreset);
      });
    }
  }

  window.JourneyControls = {
    bind: bindJourneyControls,
    getFilterState,
    setFilterState,
    resetPage,
    applyPreset,
    updatePagination,
    openExportDialog,
    exportTranscript,
    buildSearchParams,
    buildExportPayload,
  };
})();

/**
 * Intelligent Tracker - Telemetry Stream & KPI Dashboard Submodule.
 * Handles WebSocket connection lifecycle, telemetry ingestion, and KPI card updates.
 */

(function () {
  'use strict';

  const WS_BASE_RETRY_MS = 2000;
  const WS_MAX_RETRY_MS = 30000;
  let wsReconnectTimer = null;
  let wsReconnectAttempt = 0;
  let activeWs = null;

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function clearReconnectTimer() {
    if (wsReconnectTimer) {
      clearTimeout(wsReconnectTimer);
      wsReconnectTimer = null;
    }
  }

  function _detachActiveSocket() {
    if (!activeWs) return;
    activeWs.onclose = null;
    activeWs.onerror = null;
    try { activeWs.close(); } catch (err) {
      console.debug('[Telemetry] WebSocket shutdown close ignored error:', err);
    }
    activeWs = null;
  }

  function closeWebSocket() {
    clearReconnectTimer();
    wsReconnectAttempt = 0;
    _detachActiveSocket();
  }

  function _connectWebSocket(cameraId, onMessage, onStatusChange) {
    clearReconnectTimer();
    _detachActiveSocket();
    if (!cameraId) return;
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const rawToken = globalThis['MULTIVIEW_TOKEN'] || document.querySelector?.('meta[name="multiview-token"]')?.content || '';
    const token = rawToken ? `?token=${encodeURIComponent(rawToken)}` : '';
    const wsUrl = `${protocol}//${window.location.host}/ws/${encodeURIComponent(cameraId)}${token}`;
    try {
      activeWs = new WebSocket(wsUrl);
    } catch (e) {
      console.warn('WebSocket init error:', e);
      return;
    }
    const wasReconnect = wsReconnectAttempt > 0;
    activeWs.onopen = () => {
      onStatusChange?.(true);
      if (wasReconnect) window.AuthSession?.refresh?.();
    };
    activeWs.onmessage = (event) => {
      wsReconnectAttempt = 0;
      try { onMessage?.(JSON.parse(event.data)); } catch (err) { console.error('WS parse error:', err); }
    };
    activeWs.onclose = (event) => {
      onStatusChange?.(false);
      if (event?.code === 1008) return;
      const delay = Math.min(WS_MAX_RETRY_MS, WS_BASE_RETRY_MS * Math.pow(2, Math.min(wsReconnectAttempt, 4)));
      wsReconnectAttempt += 1;
      wsReconnectTimer = setTimeout(() => _connectWebSocket(cameraId, onMessage, onStatusChange), delay);
    };
    activeWs.onerror = () => activeWs?.close();
  }

  function initWebSocket(cameraId, onMessage, onStatusChange) {
    wsReconnectAttempt = 0;
    _connectWebSocket(cameraId, onMessage, onStatusChange);
  }

  let lastZonesHtml = '', lastTwHtml = '', lastAlertsHtml = '';
  function renderZones(zones) {
    const zonesContainer = document.getElementById('zones-container');
    const badge = document.getElementById('zone-count-badge');
    if (!zonesContainer) return;
    const activeZones = (Array.isArray(zones) ? zones : []).filter((z) => z && z.active !== false);

    if (!activeZones.length) {
      if (badge) badge.textContent = '0 zones';
      const emptyHtml = '<div class="empty-state">No zones defined</div>';
      if (emptyHtml !== lastZonesHtml) { lastZonesHtml = emptyHtml; zonesContainer.innerHTML = emptyHtml; }
      return;
    }
    if (badge) badge.textContent = `${activeZones.length} zone${activeZones.length > 1 ? 's' : ''}`;

    const html = activeZones.map(z => {
      const cap = z.capacity_limit || 10;
      const pct = Math.min(100, Math.round((z.occupancy / cap) * 100));
      let statusClass = '';
      let barClass = '';
      if (z.is_breached || (z.capacity_limit && z.occupancy >= z.capacity_limit)) {
        statusClass = 'breached';
        barClass = 'danger';
      } else if (pct > 75) {
        barClass = 'warning';
      }
      return `
        <div class="zone-item ${statusClass}">
          <div class="zone-info">
            <span>${escapeHtml(z.name)}</span>
            <span>${z.occupancy} ${z.capacity_limit ? '/ ' + z.capacity_limit : ''}</span>
          </div>
          <div class="zone-progress-bg">
            <div class="zone-progress-bar ${barClass}" style="width: ${pct}%"></div>
          </div>
        </div>
      `;
    }).join('');
    if (html !== lastZonesHtml) { lastZonesHtml = html; zonesContainer.innerHTML = html; }
  }

  function renderTripwires(tripwires) {
    const tripwiresContainer = document.getElementById('tripwires-container');
    if (!tripwiresContainer) return;
    const activeTripwires = (Array.isArray(tripwires) ? tripwires : []).filter((tw) => tw && tw.active !== false);

    if (!activeTripwires.length) {
      const emptyHtml = '<div class="empty-state">No tripwires defined</div>';
      if (emptyHtml !== lastTwHtml) { lastTwHtml = emptyHtml; tripwiresContainer.innerHTML = emptyHtml; }
      return;
    }
    const html = activeTripwires.map(tw => `
      <div class="tripwire-item">
        <span>${escapeHtml(tw.name)}</span>
        <div class="tw-counts">
          <span class="tw-in">IN: ${tw.in_count}</span>
          <span class="tw-out">OUT: ${tw.out_count}</span>
        </div>
      </div>
    `).join('');
    if (html !== lastTwHtml) { lastTwHtml = html; tripwiresContainer.innerHTML = html; }
  }

  function renderMiniAlerts(alerts) {
    const liveAlertsFeed = document.getElementById('live-alerts-feed');
    if (!liveAlertsFeed) return;

    if (!alerts.length) {
      const emptyHtml = '<div class="empty-state">No active security alerts</div>';
      if (emptyHtml !== lastAlertsHtml) { lastAlertsHtml = emptyHtml; liveAlertsFeed.innerHTML = emptyHtml; }
      return;
    }
    const html = alerts.slice(0, 5).map(a => {
      const type = a.event_type || 'alert';
      const sev = String(a.severity || '').toUpperCase();
      const isDanger = sev === 'CRITICAL' || sev === 'HIGH' || type.includes('intrusion') || type.includes('restricted') || type.includes('breach');
      const timeStr = a.timestamp ? new Date(a.timestamp * 1000).toLocaleTimeString() : '--:--';
      const subText = a.message || a.reason || a.title || a.summary || a.name || a.entity_name || a.suggested_name || a.zone_id || 'Security event';
      return `
        <div class="alert-mini-card ${isDanger ? 'intrusion' : ''}">
          <div class="alert-mini-header">
            <span>${escapeHtml(type.toUpperCase())}</span>
            <span class="alert-mini-time">${timeStr}</span>
          </div>
          <div class="alert-mini-sub">${escapeHtml(subText)}</div>
        </div>
      `;
    }).join('');
    if (html !== lastAlertsHtml) { lastAlertsHtml = html; liveAlertsFeed.innerHTML = html; }
  }

  function updateKpiDisplays(data, trackCount, totalCrossed, fallbackCamId) {
    const headerFps = document.getElementById('header-fps-val');
    const drawerFps = document.getElementById('drawer-fps-val');
    const resBadge = document.getElementById('stream-res-badge');
    const kpiActiveTracks = document.getElementById('kpi-active-tracks');
    const kpiTotalCrossed = document.getElementById('kpi-total-crossed');

    if (data.fps !== undefined) {
      const fpsStr = data.fps.toFixed(1);
      if (headerFps) headerFps.textContent = fpsStr;
      if (drawerFps) drawerFps.textContent = fpsStr;
    }
    if (resBadge && data.resolution) resBadge.textContent = data.resolution;
    if (kpiActiveTracks) kpiActiveTracks.textContent = trackCount;
    if (kpiTotalCrossed) kpiTotalCrossed.textContent = totalCrossed;
    if (data.recording) {
      window.CameraRecording?.onTelemetryUpdate?.(data.recording, data.camera_id);
    }
    updateConnectionStatus(data, fallbackCamId || data.camera_id);
    window.LivePlayer?.updateInferenceLagHud?.(data);
  }

  function _syncConnectionStatusText(txt, label) {
    if (!txt) return;
    if (window.AppUIHelpers?.syncConnectionStatusTruncation) {
      window.AppUIHelpers.syncConnectionStatusTruncation(txt, label, 24);
      return;
    }
    const text = String(label || '');
    const store = txt.dataset || txt;
    if (store.lastStatusLabel === text) return;
    txt.textContent = text;
    const isClipped = () => Number(txt.scrollWidth || 0) > Number(txt.clientWidth || 0) + 1;
    if (window.TextTruncationManager && (text.length > 24 || isClipped())) {
      window.TextTruncationManager.apply(txt, {
        fullText: text, mode: 'middle', maxLength: 24, preserveExt: false, label: 'Active Stream',
      });
      store.lastStatusLabel = text;
      store.lastStatusTruncated = '1';
      return;
    }
    window.TextTruncationManager?.clear?.(txt);
    txt.classList?.remove?.('truncate-trigger');
    txt.removeAttribute?.('data-full-text');
    txt.removeAttribute?.('data-truncate-label');
    txt.textContent = text;
    txt.title = text;
    store.lastStatusLabel = text;
    store.lastStatusTruncated = '0';
  }

  function updateConnectionStatus(data, fallbackCamId) {
    const raw = String(data?.status || data?.detector_status || '').trim().toLowerCase();
    if (!raw) return;
    let stateClass = 'online';
    let label = 'Online';
    if (raw === 'offline' || raw === 'error' || raw === 'disabled' || raw === 'disconnected') {
      stateClass = 'offline';
      label = 'Offline';
    } else if (raw === 'hibernating' || raw === 'paused' || raw === 'idle' || raw === 'standby') {
      stateClass = 'hibernating';
      label = 'Hibernating';
    } else if (raw === 'simulation' || raw === 'synthetic' || raw === 'mock' || raw === 'demo') {
      stateClass = 'simulation';
      label = 'Simulation';
    } else {
      const cam = data?.camera_id || fallbackCamId || '';
      label = cam ? `Connected (${cam})` : 'Connected';
    }
    const pill = document.getElementById('connection-status-pill');
    const txt = document.getElementById('connection-status-text');
    const drawerPill = document.getElementById('drawer-connection-status-pill');
    if (pill) pill.className = `connection-status-pill ${stateClass}`;
    _syncConnectionStatusText(txt, label);
    if (drawerPill) {
      drawerPill.className = `connection-status-pill ${stateClass}`;
      const span = drawerPill.querySelector?.('span:last-child');
      if (span) span.textContent = label;
    }
  }

  window.TelemetryGateway = {
    initWebSocket: initWebSocket,
    closeWebSocket: closeWebSocket,
    renderZones: renderZones,
    renderTripwires: renderTripwires,
    renderMiniAlerts: renderMiniAlerts,
    updateKpiDisplays: updateKpiDisplays,
    updateConnectionStatus: updateConnectionStatus,
  };
})();


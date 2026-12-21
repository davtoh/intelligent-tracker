/**
 * Pipeline Profiler & Bottlenecks renderer for #modal-process-monitor (OBS-166).
 * Displays per-camera capture/worker/AI FPS, drop rate, replay reloads, and
 * color-coded EWMA/p95 stage timings inside the existing Process Monitor modal.
 */
(function (root) {
  'use strict';

  const STAGE_LABELS = [
    ['detect_ms', 'det'],
    ['track_ms', 'trk'],
    ['reid_ms', 'reid'],
    ['analytics_ms', 'ana'],
    ['encode_ms', 'enc'],
    ['telemetry_ms', 'tel'],
  ];

  function _byId(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function _esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _severityClass(prof, lagMs) {
    const dropPct = Number(prof.drop_rate_pct || 0);
    const reloads = Number(prof.replay_reloads || 0);
    const bottleneck = String(prof.bottleneck || 'none');
    if (reloads > 1 || dropPct >= 15 || lagMs >= 500) return 'is-crit';
    if (dropPct >= 5 || lagMs >= 200 || bottleneck === 'frame_drops' || bottleneck === 'replay_reload') {
      return 'is-warn';
    }
    return 'is-ok';
  }

  function _renderStageChips(prof) {
    const stageMs = prof.stage_ms || {};
    const p95Ms = prof.stage_p95_ms || {};
    const bottleneckKey = prof.bottleneck && prof.bottleneck !== 'none' ? `${prof.bottleneck}_ms` : '';
    return STAGE_LABELS.map(([key, label]) => {
      const ewma = Number(stageMs[key] || 0);
      const p95 = Number(p95Ms[key] || 0);
      const isTop = key === bottleneckKey && ewma >= 1.0;
      const cls = isTop ? 'pm-stage-chip is-dominant' : 'pm-stage-chip';
      const title = `${label}: EWMA ${ewma.toFixed(1)} ms${p95 > 0 ? ` / p95 ${p95.toFixed(1)} ms` : ''}`;
      return `<span class="${cls}" title="${_esc(title)}">${_esc(label)} ${ewma.toFixed(1)}ms</span>`;
    }).join('');
  }

  function _renderRow(cam) {
    const prof = cam && cam.profiler ? cam.profiler : {};
    const capFps = Number(prof.capture_fps != null ? prof.capture_fps : (cam.fps || 0));
    const wkrFps = Number(prof.worker_fps || 0);
    const aiFps = Number(prof.ai_fps || 0);
    const dropPct = Number(prof.drop_rate_pct || 0);
    const reloads = Number(prof.replay_reloads || 0);
    const lagMs = Number(cam.inference_lag_ms || 0);
    const bottleneck = String(prof.bottleneck || 'none');
    const sev = _severityClass(prof, lagMs);
    const badgeLabel = bottleneck === 'none' ? 'balanced' : bottleneck.replace(/_/g, ' ');
    const rowCls = sev === 'is-crit' ? 'pm-row pm-perf-row is-stalled' : 'pm-row pm-perf-row';
    const reloadFlag = reloads > 1 ? ` class="pm-perf-alert"` : '';
    return `<div class="${rowCls}">`
      + `<div class="pm-row-main">`
      + `<div class="pm-row-title">${_esc(cam.camera_id || 'camera')} · Cap ${capFps.toFixed(1)} / Wkr ${wkrFps.toFixed(1)} / AI ${aiFps.toFixed(1)} FPS</div>`
      + `<div class="pm-row-meta">`
      + `<span>Drops ${dropPct.toFixed(1)}%</span>`
      + `<span>Lag ${lagMs.toFixed(0)}ms</span>`
      + `<span${reloadFlag}>Reloads ${reloads}</span>`
      + `</div>`
      + `<div class="pm-stage-strip">${_renderStageChips(prof)}</div>`
      + `</div>`
      + `<div class="pm-row-actions"><span class="pm-perf-badge ${sev}">${_esc(badgeLabel)}</span></div>`
      + `</div>`;
  }

  function render(liveAi) {
    const host = _byId('pm-perf-list');
    if (!host) return;
    const cams = liveAi && Array.isArray(liveAi.cameras) ? liveAi.cameras : [];
    if (cams.length === 0) {
      host.innerHTML = '<div class="pm-empty">No pipeline profiler samples yet.</div>';
      return;
    }
    host.innerHTML = cams.map(_renderRow).join('');
  }

  root.ProcessMonitorPerf = { render };
})(typeof window !== 'undefined' ? window : globalThis);

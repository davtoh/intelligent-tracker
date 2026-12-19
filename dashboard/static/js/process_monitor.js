/**
 * Role-Scoped Process Monitor Modal Controller (OBS-100).
 * Polls GET /api/processes only while open, hides admin-only sections for VIEW,
 * surfaces stall indicators & subprocess PIDs, and cancels jobs with CSRF headers.
 */
(function (root) {
  'use strict';

  const POLL_INTERVAL_MS = 3000;
  let _pollTimer = null, _isOpen = false, _initialized = false, _lastSnapshot = null, _inflightRefresh = null, _lastAuthKey = null;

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

  function _csrfToken() {
    if (root.AuthSession && typeof root.AuthSession.getCsrfToken === 'function') {
      return root.AuthSession.getCsrfToken() || '';
    }
    if (typeof document === 'undefined' || !document.cookie) return '';
    const m = document.cookie.match(/(?:^|;\s*)it_csrf=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function _setBannerError(msg) {
    const el = _byId('pm-error-banner');
    if (!el) return;
    if (!msg) {
      el.textContent = '';
      el.hidden = true;
    } else {
      el.textContent = String(msg);
      el.hidden = false;
    }
  }

  function _updateHeaderBadge(summary) {
    const badge = _byId('process-monitor-badge');
    if (!badge || !summary) return;
    const active = Number(summary.active_jobs || 0) + Number(summary.active_dvr_rings || 0);
    const stalled = Number(summary.stalled_count || 0);
    badge.textContent = String(stalled > 0 ? stalled : active);
    badge.classList.toggle('has-stall', stalled > 0);
    badge.style.display = (active > 0 || stalled > 0) ? 'inline-flex' : 'none';
    badge.title = stalled > 0
      ? `${stalled} stalled process(es) detected`
      : `${active} active background process(es)`;
  }

  function _renderJobsList(jobs) {
    const host = _byId('pm-jobs-list');
    if (!host) return;
    if (!Array.isArray(jobs) || jobs.length === 0) {
      host.innerHTML = '<div class="pm-empty">No active or recent jobs.</div>';
      return;
    }
    host.innerHTML = jobs.map((job) => {
      const stalled = job.health === 'stalled';
      const pidLabel = job.pid != null ? `PID ${job.pid}` : 'In-process';
      const stallMeta = stalled ? `<span>⚠ Stalled ${Math.round(job.stall_seconds || 0)}s</span>` : '';
      const cancelBtn = job.can_cancel
        ? `<button type="button" class="btn btn-sm btn-danger" data-cancel-job-id="${_esc(job.job_id)}">Cancel</button>`
        : '';
      return `<div class="pm-row${stalled ? ' is-stalled' : ''}">`
        + `<div class="pm-row-main">`
        + `<div class="pm-row-title" title="${_esc(job.filename)}">${_esc(job.job_type)} · ${_esc(job.filename)}</div>`
        + `<div class="pm-row-meta"><span>${_esc(job.stage || job.status)} (${Math.round(job.progress || 0)}%)</span>`
        + `<span>Owner: ${_esc(job.created_by)}</span><span>${_esc(pidLabel)}</span>${stallMeta}</div>`
        + `</div>`
        + `<div class="pm-row-actions"><span class="pm-health-badge health-${_esc(job.health)}">${_esc(job.health)}</span>${cancelBtn}</div>`
        + `</div>`;
    }).join('');
  }

  function _renderDvrList(rings) {
    const host = _byId('pm-dvr-list');
    if (!host) return;
    if (!Array.isArray(rings) || rings.length === 0) {
      host.innerHTML = '<div class="pm-empty">No DVR rings active.</div>';
      return;
    }
    host.innerHTML = rings.map((r) => {
      const stalled = r.health === 'stalled';
      const mb = (Number(r.ring_bytes || 0) / (1024 * 1024)).toFixed(1);
      const pidLabel = r.pid != null ? `PID ${r.pid}` : (r.using_fallback ? 'Fallback' : 'No PID');
      const orphanTag = r.is_orphan ? '<span>⚠ Orphan</span>' : '';
      const stopBtn = (r.can_stop || r.active)
        ? `<button type="button" class="btn btn-sm btn-danger pm-dvr-stop-action" data-stop-dvr-id="${_esc(r.dvr_id)}" data-stop-dvr-cam="${_esc(r.camera_id || '')}" data-stop-dvr-orphan="${r.is_orphan ? '1' : '0'}">${r.is_orphan ? 'Finalize Orphan' : 'Stop Recording'}</button>`
        : '';
      return `<div class="pm-row${stalled ? ' is-stalled' : ''}">`
        + `<div class="pm-row-main">`
        + `<div class="pm-row-title" title="${_esc(r.filename || r.dvr_id)}">${_esc(r.camera_id || 'camera')} · ${_esc(r.dvr_id)}</div>`
        + `<div class="pm-row-meta"><span>${_esc(pidLabel)}</span><span>${r.segment_count || 0} segs</span>`
        + `<span>${mb} / ${Number(r.max_storage_mb || 0).toFixed(0)} MB</span>${orphanTag}</div>`
        + `</div>`
        + `<div class="pm-row-actions"><span class="pm-health-badge health-${_esc(r.health)}">${_esc(r.health)}</span>${stopBtn}</div>`
        + `</div>`;
    }).join('');
  }

  function _renderLiveAi(liveAi) {
    const modeLabel = _byId('pm-scheduler-mode-label');
    const hostStrip = _byId('pm-host-metrics');
    const listEl = _byId('pm-live-ai-list');
    const sched = liveAi && liveAi.scheduler ? liveAi.scheduler : null;
    const host = liveAi && liveAi.host ? liveAi.host : null;
    const cams = liveAi && Array.isArray(liveAi.cameras) ? liveAi.cameras : [];

    const curMode = liveAi && liveAi.mode ? liveAi.mode : '';
    if (modeLabel) {
      const shed = sched ? sched.load_shed_stage : '--';
      const slots = (sched && sched.max_concurrent_inferences != null)
        ? ` · Slots ${sched.active_inferences || 0}/${sched.max_concurrent_inferences}`
        : '';
      const ewma = (sched && sched.ewma_inference_ms != null)
        ? ` · EWMA ${Math.round(Number(sched.ewma_inference_ms || 0))}ms`
        : '';
      modeLabel.textContent = `Mode: ${curMode || '--'} · Shed: ${shed}${slots}${ewma}`;
    }
    const modeBtns = [
      ['pm-btn-mode-focus', 'focus_only'],
      ['pm-btn-mode-realtime', 'full_realtime'],
      ['pm-btn-mode-pause', 'paused'],
    ];
    modeBtns.forEach(([id, m]) => {
      const btn = _byId(id);
      if (btn && btn.classList) btn.classList.toggle('is-active', curMode === m);
    });
    if (hostStrip) {
      hostStrip.innerHTML = host
        ? `<div class="pm-stat-chip"><span class="pm-stat-label">Host PID</span><strong class="pm-stat-val">${_esc(host.pid)}</strong></div>`
          + `<div class="pm-stat-chip"><span class="pm-stat-label">CPU</span><strong class="pm-stat-val">${Number(host.cpu_percent || 0).toFixed(1)}%</strong></div>`
          + `<div class="pm-stat-chip"><span class="pm-stat-label">RAM</span><strong class="pm-stat-val">${Number(host.memory_mb || 0).toFixed(0)} MB</strong></div>`
          + `<div class="pm-stat-chip"><span class="pm-stat-label">Threads</span><strong class="pm-stat-val">${_esc(host.thread_count)}</strong></div>`
        : '';
    }
    if (!listEl) return;
    if (cams.length === 0) {
      listEl.innerHTML = '<div class="pm-empty">No live camera pipelines registered.</div>';
      return;
    }
    listEl.innerHTML = cams.map((c) => {
      const stalled = c.health === 'stalled';
      const evictBtn = (c.is_running && !c.is_hibernating)
        ? `<button type="button" class="btn btn-sm btn-outline pm-evict-cam-action" data-evict-cam-id="${_esc(c.camera_id)}">Evict</button>`
        : '';
      return `<div class="pm-row${stalled ? ' is-stalled' : ''}">`
        + `<div class="pm-row-main">`
        + `<div class="pm-row-title">${_esc(c.camera_id)} · Tier ${_esc(c.priority_tier)}</div>`
        + `<div class="pm-row-meta"><span>${Number(c.fps || 0).toFixed(1)} / ${Number(c.target_fps || 0).toFixed(1)} FPS</span>`
        + `<span>Lag ${Number(c.inference_lag_ms || 0).toFixed(0)} ms</span>`
        + `<span>Subs: ${c.subscriber_count || 0}</span></div>`
        + `</div>`
        + `<div class="pm-row-actions"><span class="pm-health-badge health-${_esc(c.health)}">${_esc(c.health)}</span>${evictBtn}</div>`
        + `</div>`;
    }).join('');
  }

  function renderSnapshot(data) {
    if (!data || typeof data !== 'object') return;
    _lastSnapshot = data;
    const isAdmin = String(data.role || '').toUpperCase() === 'ADMIN';
    const summary = data.summary || {};

    const scopePill = _byId('pm-scope-pill');
    if (scopePill) {
      scopePill.textContent = isAdmin ? 'ADMIN · FULL SYSTEM' : 'VIEW · MY JOBS';
      scopePill.classList.toggle('role-admin', isAdmin);
    }
    const hint = _byId('pm-jobs-scope-hint');
    if (hint) hint.textContent = isAdmin ? 'All user & system jobs' : 'Only jobs submitted by your session';

    const setText = (id, val) => { const el = _byId(id); if (el) el.textContent = String(val); };
    setText('pm-stat-active-jobs', summary.active_jobs || 0);
    setText('pm-stat-stalled', summary.stalled_count || 0);
    setText('pm-stat-dvr', summary.active_dvr_rings || 0);
    setText('pm-stat-ai', summary.active_ai_cameras || 0);
    setText('pm-updated-at', `Updated ${new Date().toLocaleTimeString()}`);

    ['pm-dvr-section', 'pm-live-ai-section', 'pm-perf-section', 'pm-stat-dvr-wrap', 'pm-stat-ai-wrap', 'pm-ai-controls-bar'].forEach((id) => {
      const el = _byId(id);
      if (el) el.hidden = !isAdmin;
    });

    _renderJobsList(data.jobs || []);
    if (isAdmin) {
      _renderDvrList(data.dvr_rings || []);
      _renderLiveAi(data.live_ai || {});
      if (root.ProcessMonitorPerf && typeof root.ProcessMonitorPerf.render === 'function') {
        root.ProcessMonitorPerf.render(data.live_ai || {});
      }
    }
    _updateHeaderBadge(summary);
  }

  async function refresh() {
    if (_inflightRefresh) return _inflightRefresh;
    _inflightRefresh = (async () => {
      try {
        const resp = await fetch('/api/processes', { cache: 'no-store' });
        if (!resp.ok) { _setBannerError(`Failed to load processes (${resp.status})`); return null; }
        const data = await resp.json();
        _setBannerError(''); renderSnapshot(data); return data;
      } catch (err) {
        _setBannerError(err && err.message ? err.message : 'Process monitor request failed'); return null;
      } finally { _inflightRefresh = null; }
    })();
    return _inflightRefresh;
  }

  const _ctrlHooks = { refresh, setError: _setBannerError };

  async function cancelJob(jobId) {
    if (!jobId) return false;
    if (root.ProcessMonitorControls && typeof root.ProcessMonitorControls.cancelJob === 'function') {
      return root.ProcessMonitorControls.cancelJob(jobId, _ctrlHooks);
    }
    const headers = { 'Content-Type': 'application/json' };
    const csrf = _csrfToken();
    if (csrf) headers['X-CSRF-Token'] = csrf;
    try {
      const resp = await fetch(`/api/processes/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST', headers });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}));
        _setBannerError(body.detail || `Cancel failed (${resp.status})`);
        return false;
      }
      _setBannerError('');
      await refresh();
      return true;
    } catch (err) {
      _setBannerError(err && err.message ? err.message : 'Cancel request failed');
      return false;
    }
  }

  function _stopPolling() {
    if (_pollTimer !== null) {
      clearInterval(_pollTimer);
      _pollTimer = null;
    }
  }

  function open() {
    const modal = _byId('modal-process-monitor');
    if (!modal) return;
    _isOpen = true;
    modal.style.display = 'flex';
    refresh();
    _stopPolling();
    _pollTimer = setInterval(() => {
      if (_isOpen && !(typeof document !== 'undefined' && document.hidden)) refresh();
    }, POLL_INTERVAL_MS);
  }

  function close() {
    _isOpen = false;
    _stopPolling();
    const modal = _byId('modal-process-monitor');
    if (modal) modal.style.display = 'none';
  }

  function _bindEvents() {
    const openBtn = _byId('btn-process-monitor');
    const drawerBtn = _byId('drawer-btn-processes');
    const closeBtn = _byId('btn-close-process-monitor');
    const closeFooter = _byId('btn-close-process-monitor-footer');
    const refreshBtn = _byId('btn-refresh-process-monitor');
    const modal = _byId('modal-process-monitor');
    const jobsList = _byId('pm-jobs-list');

    if (openBtn) openBtn.addEventListener('click', open);
    if (drawerBtn) drawerBtn.addEventListener('click', open);
    if (closeBtn) closeBtn.addEventListener('click', close);
    if (closeFooter) closeFooter.addEventListener('click', close);
    if (refreshBtn) refreshBtn.addEventListener('click', () => { refresh(); });
    if (modal) {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) close();
      });
    }
    if (jobsList) {
      jobsList.addEventListener('click', (e) => {
        const target = e.target && typeof e.target.closest === 'function' ? e.target.closest('[data-cancel-job-id]') : null;
        if (target) cancelJob(target.getAttribute('data-cancel-job-id'));
      });
    }
    if (root.ProcessMonitorControls && typeof root.ProcessMonitorControls.bindControls === 'function') {
      root.ProcessMonitorControls.bindControls(_byId, _ctrlHooks);
    }
    if (typeof root.addEventListener === 'function') {
      root.addEventListener('keydown', (e) => {
        if (!_isOpen || e.key !== 'Escape') return;
        if (typeof document !== 'undefined' && typeof document.querySelector === 'function' && document.querySelector('[data-confirm-dialog]')) return;
        close();
      });
      root.addEventListener('auth-session-changed', (ev) => {
        const d = ev && ev.detail ? ev.detail : null;
        const key = d ? `${d.role || ''}:${d.subject || ''}:${Boolean(d.authenticated)}` : '';
        if (key && _lastAuthKey === null) {
          _lastAuthKey = key;
          if (_inflightRefresh || (_lastSnapshot && String(_lastSnapshot.role || '') === String(d.role || ''))) return;
        } else if (key && key === _lastAuthKey) { return; }
        _lastAuthKey = key || _lastAuthKey;
        refresh();
      });
      root.addEventListener('pagehide', close);
    }
  }

  function init() {
    if (_initialized) return;
    _initialized = true;
    _bindEvents();
    refresh();
  }

  root.ProcessMonitor = {
    init,
    open,
    close,
    refresh,
    cancelJob,
    renderSnapshot,
    isOpen: () => _isOpen,
    getLastSnapshot: () => _lastSnapshot,
  };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

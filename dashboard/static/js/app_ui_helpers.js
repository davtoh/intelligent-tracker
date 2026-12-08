/**
 * Intelligent Tracker - Dashboard UI, Toast & Mobile Drawer Helpers.
 * Extracted from app.js to enforce < 350L modularity budget.
 */

(function () {
  'use strict';

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function showToast(titleOrMsg, bodyOrType = 'info', type = 'info', actionText = null, onAction = null) {
    let title = titleOrMsg;
    let body = bodyOrType;
    let toastType = type;
    if (['info', 'success', 'warning', 'error', 'alert', 'review'].includes(bodyOrType) && type === 'info') {
      toastType = bodyOrType;
      body = titleOrMsg;
      title = toastType.toUpperCase();
    }

    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    toast.className = `toast-message ${toastType}`;
    const actionHtml = actionText ? `<div class="toast-action">${escapeHtml(actionText)}</div>` : '';
    toast.innerHTML = `
      <div class="toast-header">
        <span class="toast-title">${escapeHtml(title)}</span>
        <button class="toast-close" aria-label="Dismiss">&times;</button>
      </div>
      <div class="toast-body">${escapeHtml(body)}</div>
      ${actionHtml}
    `;

    toast.querySelector('.toast-close')?.addEventListener('click', () => toast.remove());
    if (actionText && onAction) {
      toast.querySelector('.toast-action')?.addEventListener('click', () => { onAction(); toast.remove(); });
    }

    container.appendChild(toast);
    setTimeout(() => { if (toast.parentElement) toast.remove(); }, 6000);
  }

  function syncAlertBadges(count) {
    const n = Math.max(0, Number(count ?? 0) || 0);
    const text = String(n);
    ['header-alert-badge', 'drawer-alert-badge', 'drawer-alert-count'].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.textContent = text;
      el.classList?.toggle?.('has-unread', n > 0);
    });
  }

  function bindDrawerActionButtons(closeDrawer) {
    const openModal = (modalId) => {
      closeDrawer();
      const modal = document.getElementById(modalId);
      if (modal) modal.style.display = 'flex';
    };
    document.getElementById('drawer-btn-enroll')?.addEventListener('click', () => {
      closeDrawer();
      if (window.UniversalEnrollment?.openModal) window.UniversalEnrollment.openModal();
      else openModal('modal-universal-enrollment');
    });
    document.getElementById('drawer-btn-cameras')?.addEventListener('click', () => {
      closeDrawer();
      if (window.CameraManager?.openModal) window.CameraManager.openModal();
      else openModal('modal-camera-manager');
    });
    document.getElementById('drawer-btn-backup')?.addEventListener('click', () => openModal('modal-backup-manager'));
  }

  function bindDrawerAndBackup(drawerTabs, switchTab) {
    const drawer = document.getElementById('mobile-nav-drawer');
    const drawerBackdrop = document.getElementById('mobile-drawer-backdrop');
    const openDrawer = () => {
      if (drawer) drawer.classList.add('open');
      if (drawerBackdrop) drawerBackdrop.style.display = 'block';
    };
    const closeDrawer = () => {
      if (drawer) drawer.classList.remove('open');
      if (drawerBackdrop) drawerBackdrop.style.display = 'none';
    };

    document.getElementById('btn-mobile-menu')?.addEventListener('click', openDrawer);
    document.getElementById('btn-close-drawer')?.addEventListener('click', closeDrawer);
    drawerBackdrop?.addEventListener('click', closeDrawer);

    drawerTabs.forEach((tab) => {
      tab.addEventListener('click', () => {
        switchTab(tab.getAttribute('data-tab'));
        closeDrawer();
      });
    });

    bindDrawerActionButtons(closeDrawer);
    window.BackupManager?.bind(showToast);
  }

  function clearTruncationState(el) {
    if (!el) return;
    window.TextTruncationManager?.clear?.(el);
    el.classList?.remove?.('truncate-trigger');
    ['data-full-text', 'data-truncate-label', 'aria-describedby', 'aria-expanded'].forEach((attr) => {
      el.removeAttribute?.(attr);
    });
    const store = el.dataset || el;
    delete store.lastStatusLabel;
    delete store.lastStatusTruncated;
  }

  function syncConnectionStatusTruncation(el, label, maxLength = 24) {
    if (!el) return;
    const text = String(label || '');
    const store = el.dataset || el;
    const prevLabel = store.lastStatusLabel;
    const prevTrunc = store.lastStatusTruncated;
    const isVisuallyClipped = () => Number(el.scrollWidth || 0) > Number(el.clientWidth || 0) + 1;
    if (prevLabel === text && (prevTrunc === '1' || !isVisuallyClipped())) return;
    if (prevLabel !== text) el.textContent = text;
    const shouldTruncate = Boolean(window.TextTruncationManager) && (text.length > maxLength || isVisuallyClipped());
    if (shouldTruncate) {
      window.TextTruncationManager.apply(el, {
        fullText: text, mode: 'middle', maxLength, preserveExt: false, label: 'Active Stream',
      });
      store.lastStatusLabel = text;
      store.lastStatusTruncated = '1';
      return;
    }
    clearTruncationState(el);
    el.textContent = text;
    el.title = text;
    store.lastStatusLabel = text;
    store.lastStatusTruncated = '0';
  }

  function updateWsStatus(isOnline, activeCameraId, connStatusPill, connStatusText) {
    if (connStatusPill) connStatusPill.className = `connection-status-pill ${isOnline ? 'online' : 'offline'}`;
    const drawerPill = document.getElementById('drawer-connection-status-pill');
    if (drawerPill) {
      drawerPill.className = `connection-status-pill ${isOnline ? 'online' : 'offline'}`;
      const span = drawerPill.querySelector?.('span:last-child');
      if (span) span.textContent = isOnline ? 'Online' : 'Offline';
    }
    if (connStatusText) {
      const fullText = isOnline ? `Connected (${activeCameraId})` : 'Reconnecting...';
      syncConnectionStatusTruncation(connStatusText, fullText, 24);
    }
  }

  function syncLiveTelemetryDisplays(data, state, totalCrossed, alertBadge) {
    if (Array.isArray(data.source_resolution) && data.source_resolution.length >= 2) state.sourceRes = data.source_resolution;
    else if (typeof data.resolution === 'string' && data.resolution.includes('x')) {
      const [rw, rh] = data.resolution.split('x').map(Number);
      if (rw > 0 && rh > 0) state.sourceRes = [rw, rh];
    }
    if (data.tripwires) window.AnalyticsView?.updateChart(totalCrossed);
    if (data.zones) window.TelemetryGateway?.renderZones(data.zones);
    if (data.tripwires) window.TelemetryGateway?.renderTripwires(data.tripwires);
    const unread = typeof data.unread_alert_count === 'number' ? data.unread_alert_count
      : (Array.isArray(data.recent_alerts) ? data.recent_alerts.filter((a) => !a?.is_read).length : null);
    if (unread !== null) {
      syncAlertBadges(unread);
      if (alertBadge && !document.getElementById('header-alert-badge')) alertBadge.textContent = String(unread);
    }
    if (data.recent_alerts) { window.TelemetryGateway?.renderMiniAlerts(data.recent_alerts); window.ReviewAndRSAC?.checkAlertEvents(data.recent_alerts); }
  }

  window.showToast = showToast;
  window.AppUIHelpers = {
    escapeHtml,
    showToast,
    syncAlertBadges,
    clearTruncationState,
    syncConnectionStatusTruncation,
    bindDrawerActionButtons,
    bindDrawerAndBackup,
    updateWsStatus,
    syncLiveTelemetryDisplays,
  };
})();

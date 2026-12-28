/**
 * RBAC VIEW-mode UI Guards (OBS-152).
 * Locks mutating #studio, camera, entity delete, RSAC/review, and admin controls
 * when the active AuthSession role is VIEW, including dynamically rendered rows.
 */
(function (global) {
  'use strict';

  const VIEW_LOCKED_SELECTORS = [
    // #studio drawing, pose, topology & modal submit controls
    '#btn-mode-draw-zone',
    '#btn-mode-draw-tripwire',
    '#btn-mode-homography',
    '#btn-studio-place-hud',
    '#btn-studio-place-bev-hub',
    '#btn-studio-place-preview-hub',
    '#btn-studio-add-custom-hub',
    '#btn-studio-custom-hub-save',
    '#btn-studio-custom-hub-delete',
    '.hub-pill-edit',
    '#btn-studio-clear',
    '#btn-save-world-pose',
    '#btn-add-transition-link',
    '#btn-modal-zone-save',
    '#btn-modal-tripwire-save',
    '#btn-modal-homography-save',
    '#btn-modal-transition-save',
    '[data-action="toggle-zone"]',
    '[data-action="rename-zone"]',
    '[data-action="delete-zone"]',
    '[data-action="toggle-tripwire"]',
    '[data-action="flip-tripwire"]',
    '[data-action="rename-tripwire"]',
    '[data-action="delete-tripwire"]',
    '[data-action="delete-topology-link"]',
    // Camera, multiview tile & live HUD mutating controls
    '#toggle-heatmap-btn',
    '#btn-live-reposition-huds',
    '#btn-video-reposition-huds',
    '#btn-record-start',
    '#btn-quick-tag',
    '#btn-scan-devices',
    '#btn-release-cameras',
    '#btn-save-camera',
    '#diag-btn-probe-channel',
    '#diag-btn-release-lock',
    '#diag-btn-edit-manager',
    '#btn-banner-retry',
    '#processing-mode-select',
    '.btn-tile-arm',
    '.btn-tile-record',
    '.btn-toggle-cam',
    '.btn-arm-cam',
    '.btn-edit-cam',
    '.btn-delete-cam',
    // Security Alerts mutating controls (RA-07)
    '#btn-alerts-ack-selected',
    '#btn-alerts-delete-selected',
    '#btn-alerts-mark-all-read',
    '#btn-alerts-bulk-clear',
    '#btn-alert-policy-save-all',
    '#btn-alerts-save-policy',
    '#btn-alert-rule-add',
    '.btn-alert-ack',
    '.btn-alert-delete',
    '.btn-alert-rule-toggle',
    '.btn-alert-rule-delete',
    // Entity delete, enrollment, categories & learned classes
    '#btn-manage-categories',
    '#btn-enroll-modal',
    '.btn-delete-entity',
    '.btn-rollback',
    '#btn-cat-import',
    '#btn-cat-create',
    '.btn-cat-save',
    '.btn-cat-del',
    '#cb-save-override',
    '.cb-del-override',
    '#cb-create-learned',
    '.cb-del-learned',
    '#btn-tag-correct',
    '#btn-tag-discourage',
    '#modal-tag-submit',
    '#btn-submit-enrollment',
    '#btn-submit-reassign',
    '#btn-modal-quick-enroll-save',
    // RSAC / Review & Admin modal mutating controls
    '#btn-review-bulk-dismiss',
    '.btn-confirm',
    '.btn-reassign',
    '.btn-enroll-new',
    '.btn-dismiss',
    '.btn-review-undo',
    '#btn-review-banner-undo',
    '.report-wrong-action',
    '#btn-admin-save-config',
    '#btn-admin-save-dvr',
    '#btn-admin-apply-profile',
    '#btn-admin-execute-wipe',
    // Process Monitor active controls (OBS-145)
    '#pm-btn-mode-focus',
    '#pm-btn-mode-realtime',
    '#pm-btn-mode-pause',
    '#pm-btn-hibernate-all',
    '.pm-dvr-stop-action',
    '.pm-evict-cam-action',
    // Live HUD overlay, camera title, snapshot & admin video controls (AUD-26)
    '.overlay-feature-pill[data-hub-id]',
    '#btn-live-title-edit-camera',
    '#live-overlay-control-bar input[type="checkbox"]',
    '#btn-resume-processing-mode',
    '#btn-snapshot-save',
    '#btn-upload-video',
    '#btn-video-add-camera',
    '#btn-add-as-camera',
    '.btn-del-video',
    '#btn-delete-report-run',
    '#btn-clear-report-runs',
    '#btn-reeval-report-run',
  ];

  const LOCK_TITLE = 'Admin login required (VIEW mode)';
  let lastIsAdmin = false;
  let observer = null;
  let pendingRaf = null;

  function setNodeLocked(node, admin) {
    if (!node) return;
    if (admin) {
      if (node.dataset && node.dataset.rbacViewLocked === '1') {
        node.disabled = false;
        delete node.dataset.rbacViewLocked;
        if (node.dataset.rbacOrigTitle !== undefined) {
          node.title = node.dataset.rbacOrigTitle;
          delete node.dataset.rbacOrigTitle;
        }
      }
      if (node.classList) node.classList.remove('rbac-readonly-locked');
      return;
    }
    if (!node.disabled) {
      if (node.dataset) {
        node.dataset.rbacViewLocked = '1';
        if (node.dataset.rbacOrigTitle === undefined) {
          node.dataset.rbacOrigTitle = node.title || '';
        }
      }
      node.disabled = true;
    }
    node.title = LOCK_TITLE;
    if (node.classList) node.classList.add('rbac-readonly-locked');
  }

  const LOCKED_SELECTOR = VIEW_LOCKED_SELECTORS.join(',');
  const IGNORED_CONTAINER_IDS = new Set([
    'zones-container', 'tripwires-container', 'live-alerts-feed',
    'stream-telemetry-hud', 'toast-container',
    'live-hud-reposition-layer', 'video-hud-reposition-layer',
  ]);
  const pendingRoots = new Set();
  let forceFullReapply = false;

  function isInsideIgnoredContainer(node) {
    let cur = node;
    while (cur) {
      if (cur.id && IGNORED_CONTAINER_IDS.has(cur.id)) return true;
      cur = cur.parentElement || cur.parentNode || null;
    }
    return false;
  }

  function applyViewGuards(isAdmin) {
    lastIsAdmin = Boolean(isAdmin);
    if (lastIsAdmin) {
      pendingRoots.clear();
      forceFullReapply = false;
    }
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
    const nodes = document.querySelectorAll(LOCKED_SELECTOR);
    for (let i = 0; i < nodes.length; i += 1) {
      setNodeLocked(nodes[i], lastIsAdmin);
    }
  }

  function applyPendingGuards() {
    if (forceFullReapply || pendingRoots.size > 50) {
      forceFullReapply = false;
      pendingRoots.clear();
      applyViewGuards(false);
      return;
    }
    const roots = Array.from(pendingRoots);
    pendingRoots.clear();
    roots.forEach((root) => {
      if (root.matches?.(LOCKED_SELECTOR)) setNodeLocked(root, false);
      const matches = root.querySelectorAll?.(LOCKED_SELECTOR) || [];
      for (let i = 0; i < matches.length; i += 1) setNodeLocked(matches[i], false);
    });
  }

  function scheduleReapply() {
    if (lastIsAdmin || pendingRaf !== null) return;
    const sched = typeof global.requestAnimationFrame === 'function'
      ? (fn) => global.requestAnimationFrame(fn)
      : (fn) => setTimeout(fn, 16);
    pendingRaf = sched(() => {
      pendingRaf = null;
      if (!lastIsAdmin) applyPendingGuards();
    });
  }

  function installMutationObserver() {
    if (observer || typeof MutationObserver !== 'function' || typeof document === 'undefined' || !document.body) {
      return;
    }
    observer = new MutationObserver((mutations) => {
      if (lastIsAdmin) return;
      if (!Array.isArray(mutations) || mutations.length === 0) {
        forceFullReapply = true;
        scheduleReapply();
        return;
      }
      let sawAdded = false;
      for (let i = 0; i < mutations.length; i += 1) {
        const rec = mutations[i];
        if (rec?.target && isInsideIgnoredContainer(rec.target)) continue;
        const added = rec?.addedNodes;
        if (!added || !added.length) continue;
        for (let j = 0; j < added.length; j += 1) {
          const node = added[j];
          if (node && (node.nodeType === 1 || node.querySelectorAll)) {
            pendingRoots.add(node);
            sawAdded = true;
          }
        }
      }
      if (sawAdded) scheduleReapply();
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  function init() {
    if (typeof global.addEventListener === 'function') {
      global.addEventListener('auth-session-changed', (evt) => {
        const detail = evt && evt.detail;
        applyViewGuards(Boolean(detail && detail.is_admin));
      });
    }
    if (global.AuthSession && typeof global.AuthSession.isAdmin === 'function') {
      applyViewGuards(global.AuthSession.isAdmin());
    }
    installMutationObserver();
  }

  const api = {
    applyViewGuards,
    getViewLockedSelectors: () => VIEW_LOCKED_SELECTORS.slice(),
    installMutationObserver,
    init,
  };
  if (typeof window !== 'undefined') window.AuthViewGuards = api;
  global.AuthViewGuards = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

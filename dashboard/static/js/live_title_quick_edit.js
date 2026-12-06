/**
 * live_title_quick_edit.js
 * Attaches TextTruncationManager popover + a quick-edit camera pencil button
 * (#btn-live-title-edit-camera) to #video-stream-title (OBS-104).
 */
(function initLiveTitleQuickEdit(global) {
  'use strict';

  let observer = null;
  let initialized = false;

  function el(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function resolveActiveCameraId() {
    const appCam = global.App?.getActiveCameraId?.();
    if (appCam) return appCam;
    const sel = el('active-camera-select');
    return sel && sel.value ? sel.value : null;
  }

  function triggerEditCamera(evt) {
    evt?.stopPropagation?.();
    const camId = resolveActiveCameraId();
    global.TextTruncationManager?.hidePopover?.();
    if (camId && typeof global.CameraManager?.editCamera === 'function') {
      global.CameraManager.editCamera(camId);
      return true;
    }
    return false;
  }

  function ensureEditButton() {
    if (typeof document === 'undefined') return null;
    let btn = el('btn-live-title-edit-camera');
    if (btn) return btn;
    const popover = el('text-truncation-popover');
    if (!popover) return null;
    const header = popover.querySelector?.('.truncate-popover-header');
    if (!header) return null;
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'btn-live-title-edit-camera';
    btn.className = 'truncate-popover-edit-btn';
    btn.hidden = true;
    btn.title = 'Edit Camera in Manager';
    btn.setAttribute?.('aria-label', 'Edit Camera in Manager');
    btn.textContent = '✏️ Edit';
    btn.addEventListener?.('click', triggerEditCamera);
    const copyBtn = header.querySelector?.('.truncate-popover-copy-btn');
    if (copyBtn && typeof header.insertBefore === 'function') {
      header.insertBefore(btn, copyBtn);
    } else {
      header.appendChild?.(btn);
    }
    return btn;
  }

  function wrapPopoverManager() {
    const mgr = global.TextTruncationManager;
    if (!mgr || typeof mgr.showPopover !== 'function' || mgr.__liveQuickEditWrapped) return;
    const origShow = mgr.showPopover.bind(mgr);
    mgr.showPopover = function wrappedShowPopover(targetEl, text, label = 'Details') {
      const res = origShow(targetEl, text, label);
      const editBtn = ensureEditButton();
      if (editBtn) editBtn.hidden = targetEl?.id !== 'video-stream-title';
      return res;
    };
    mgr.__liveQuickEditWrapped = true;
  }

  function syncTitleTrigger() {
    const titleEl = el('video-stream-title');
    const mgr = global.TextTruncationManager;
    if (!titleEl || !mgr || typeof mgr.apply !== 'function') return false;
    const fullText = String(titleEl.textContent || '').trim();
    if (!fullText) return false;
    if (titleEl.getAttribute?.('data-full-text') === fullText && titleEl.classList?.contains?.('truncate-trigger')) {
      return true;
    }
    mgr.apply(titleEl, { fullText, label: 'Camera Feed', format: false });
    return true;
  }

  function bindTitleObserver() {
    const titleEl = el('video-stream-title');
    if (!titleEl) return;
    el('active-camera-select')?.addEventListener?.('change', () => syncTitleTrigger());
    if (!observer && typeof MutationObserver === 'function') {
      observer = new MutationObserver(() => syncTitleTrigger());
      observer.observe(titleEl, { childList: true, characterData: true, subtree: true });
    }
  }

  function init() {
    if (initialized) return;
    initialized = true;
    global.TextTruncationManager?.init?.();
    wrapPopoverManager();
    ensureEditButton();
    syncTitleTrigger();
    bindTitleObserver();
  }

  const api = { init, syncTitleTrigger, triggerEditCamera, ensureEditButton };
  if (typeof window !== 'undefined') window.LiveTitleQuickEdit = api;
  global.LiveTitleQuickEdit = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }
})(typeof window !== 'undefined' ? window : globalThis);

/**
 * Intelligent Tracker - Scenario Studio Media & Freeze Submodule.
 * Handles Studio live MJPEG / recorded video attachment, MediaEmptyState, and freeze toggle.
 */

(function () {
  'use strict';

  let freezeCtrl = null;
  let freezeFallbackState = { frozen: false };

  function resolveStudioMediaElement() {
    const vid = document.getElementById('studio-video-player');
    if (vid && vid.style?.display !== 'none' && (vid.currentSrc || vid.src || vid.getAttribute?.('src'))) return vid;
    return document.getElementById('studio-live-img') || null;
  }

  function clearStudioLiveImage() {
    const img = document.getElementById('studio-live-img');
    if (!img) return;
    if (img.dataset) delete img.dataset.activeStreamSrc;
    if (window.MediaEmptyState) window.MediaEmptyState.showEmpty(img, 'No Active Camera Feed', 'Select a camera or recorded video.');
    else { img.removeAttribute?.('src'); if (img.style) img.style.display = 'none'; }
  }

  function syncFreezeButtonVisibility(isVideo, hasTarget) {
    const btn = document.getElementById('btn-studio-freeze-toggle');
    if (!btn) return;
    btn.disabled = Boolean(isVideo || !hasTarget);
    if (isVideo || !hasTarget) {
      freezeFallbackState.frozen = false;
      btn.textContent = '⏸ Freeze Frame'; btn.setAttribute?.('aria-pressed', 'false');
      btn.classList?.remove?.('active'); freezeCtrl?.reset?.();
    }
  }

  function applyFrozenUi(btn, img, imageSrc, frozen) {
    freezeFallbackState.frozen = frozen;
    btn.textContent = frozen ? '▶ Resume Live' : '⏸ Freeze Frame';
    btn.setAttribute?.('aria-pressed', frozen ? 'true' : 'false');
    btn.classList?.toggle?.('active', frozen);
    if (frozen && img && imageSrc) {
      if (window.MediaEmptyState?.setSource) window.MediaEmptyState.setSource(img, imageSrc);
      else { if (img.style) img.style.display = 'block'; img.src = imageSrc; }
    }
  }

  function bindFreezeControl(getCameraId) {
    const btn = document.getElementById('btn-studio-freeze-toggle'), img = document.getElementById('studio-live-img');
    if (!btn) return null;
    if (window.ActiveSourceContext?.bindFreezeToggle) {
      freezeCtrl = window.ActiveSourceContext.bindFreezeToggle({ button: btn, img, getCameraId, onError: (m) => window.showToast?.('Freeze Frame', m, 'warning') });
      return freezeCtrl;
    }
    if (!btn.dataset?.freezeBound) {
      if (btn.dataset) btn.dataset.freezeBound = '1';
      btn.addEventListener('click', async () => {
        const camId = String(getCameraId?.() || '').trim();
        if (freezeFallbackState.frozen) { applyFrozenUi(btn, img, null, false); if (img && camId) attachStudioMedia(camId, false, true); return; }
        if (!camId) return;
        const res = await fetch(`/api/cameras/${encodeURIComponent(camId)}/freeze_frame`);
        const data = await res.json().catch(() => ({}));
        if (res.ok && data?.image_base64) applyFrozenUi(btn, img, data.image_base64, true);
      });
    }
    return { isFrozen: () => freezeFallbackState.frozen };
  }

  function attachStudioMedia(targetId, isVideo, isActive = true) {
    const img = document.getElementById('studio-live-img');
    const vid = document.getElementById('studio-video-player');
    syncFreezeButtonVisibility(isVideo, Boolean(targetId));
    const triggerRedraw = () => window.Studio?.drawOverlay?.();
    if (isVideo) {
      if (img) {
        if (img.dataset) delete img.dataset.activeStreamSrc;
        if (window.MediaEmptyState) window.MediaEmptyState.hideEmpty(img, 'none');
        img.removeAttribute?.('src'); img.hidden = true; if (img.style) img.style.display = 'none';
      }
      if (vid && targetId) {
        vid.hidden = false; vid.removeAttribute?.('hidden'); if (vid.style) vid.style.display = 'block';
        const targetUrl = `/videos/${encodeURIComponent(targetId)}`;
        if (!String(vid.src || '').endsWith(targetUrl)) {
          vid.addEventListener?.('loadeddata', triggerRedraw, { once: true });
          vid.src = targetUrl; vid.load?.();
        }
      }
      return;
    }
    if (vid) { vid.pause?.(); vid.removeAttribute?.('src'); vid.hidden = true; if (vid.style) vid.style.display = 'none'; }
    if (img && targetId) {
      const streamBase = `/stream/${encodeURIComponent(targetId)}`;
      if (img.dataset) img.dataset.activeStreamSrc = streamBase;
      if (isActive) {
        img.hidden = false; img.removeAttribute?.('hidden');
        img.addEventListener?.('load', triggerRedraw, { once: true });
        const streamUrl = `${streamBase}?annotated=false&t=${Date.now()}`;
        if (window.MediaEmptyState) window.MediaEmptyState.setSource(img, streamUrl);
        else { if (img.style) img.style.display = 'block'; img.src = streamUrl; }
      }
    } else if (img && !targetId) clearStudioLiveImage();
  }

  function detachStudioMedia() {
    const vid = document.getElementById('studio-video-player');
    if (vid && !vid.hidden && vid.style?.display !== 'none') vid.pause?.();
  }

  let telemetryRedrawBound = false;
  function syncStudioCameras(ev) {
    const active = Boolean(document.getElementById('tab-studio')?.classList?.contains('active'));
    const syncImg = (p, n, v = false, pv = false) => {
      if (n === p && v === pv) return; if (!n) return clearStudioLiveImage();
      if (!active) document.getElementById('studio-live-img')?.removeAttribute?.('src');
      attachStudioMedia(n, v, active); if (!v && active) syncStudioCameraTelemetry(n);
    };
    if (window.Studio?.loadStudioChannels) {
      const s0 = window.Studio.getState?.(), pId = s0?.activeCamera || '', pVid = Boolean(s0?.isVideo);
      return Promise.resolve(window.Studio.loadStudioChannels()).then(() => { const s1 = window.Studio.getState?.(); if (s1) syncImg(pId, s1.activeCamera || '', Boolean(s1.isVideo), pVid); });
    }
    const sel = document.getElementById('studio-camera-select'), cams = ev?.detail?.cameras; if (!sel || !Array.isArray(cams)) return;
    const prev = sel.value || '', esc = (s) => String(s ?? '').replace(/[&<>"]/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[m]));
    sel.innerHTML = cams.length ? cams.map((c) => `<option value="${esc(c.id)}">${esc(c.name ? `${c.name} (${c.id})` : c.id)}</option>`).join('') : '<option value="">No cameras available</option>';
    sel.value = prev && cams.some((c) => c.id === prev) ? prev : (cams[0]?.id || ''); syncImg(prev, sel.value);
  }
  function bindTelemetryRedraw() {
    if (telemetryRedrawBound || typeof window.addEventListener !== 'function') return;
    telemetryRedrawBound = true;
    window.addEventListener('telemetry-updated', () => {
      if (!document.getElementById('tab-studio')?.classList?.contains('active')) return;
      window.Studio?.drawOverlay?.(); window.Studio?.renderBEV?.();
    });
    window.addEventListener('cameras-updated', (ev) => syncStudioCameras(ev));
    window.addEventListener('tab-changed', (ev) => { if (ev?.detail?.activeTab === 'tab-studio') syncStudioCameras(); });
  }
  function syncStudioCameraTelemetry(cameraId) {
    const camId = String(cameraId || '').trim();
    if (!camId || camId.startsWith('video:')) return;
    if (window.latestTelemetryByCamera?.[camId]) window.latestTelemetry = window.latestTelemetryByCamera[camId];
    window.App?.connectCameraTelemetry?.(camId); window.ProcessingModeUI?.syncCameraFocus?.(camId);
    window.Studio?.drawOverlay?.(); window.Studio?.renderBEV?.(true);
  }
  bindTelemetryRedraw();
  window.StudioMedia = { resolveStudioMediaElement, clearStudioLiveImage, syncFreezeButtonVisibility, bindFreezeControl, attachStudioMedia, detachStudioMedia, bindTelemetryRedraw, syncStudioCameraTelemetry, syncStudioCameras };
})();

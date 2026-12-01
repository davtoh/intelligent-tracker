/**
 * Intelligent Tracker - Live Freeze-Frame Pause Controller (OBS-086).
 * Captures a clean server freeze-frame when pausing #live so ROI drawing
 * stays unobstructed behind a non-blocking "⏸ Frozen" indicator.
 */

(function () {
  'use strict';

  let _frozen = false;
  let _pauseSeq = 0;

  function resolveWrapper(videoImg) {
    return videoImg?.parentElement
      || (typeof document !== 'undefined' ? document.getElementById('video-wrapper') : null);
  }

  function ensureFrozenBadge(videoImg) {
    const wrapper = resolveWrapper(videoImg);
    if (!wrapper || typeof document === 'undefined') return null;
    let badge = typeof wrapper.querySelector === 'function'
      ? wrapper.querySelector('.live-frozen-badge')
      : null;
    if (!badge && typeof document.createElement === 'function') {
      badge = document.createElement('div');
      badge.className = 'live-frozen-badge';
      badge.textContent = '⏸ Frozen';
      if (badge.style) {
        Object.assign(badge.style, {
          position: 'absolute', top: '12px', left: '12px', zIndex: '15',
          pointerEvents: 'none', padding: '4px 10px', borderRadius: '999px',
          background: 'rgba(15, 23, 42, 0.84)', color: '#f8fafc',
          border: '1px solid rgba(56, 189, 248, 0.55)', fontSize: '12px',
          fontWeight: '600', display: 'none', alignItems: 'center', gap: '6px',
        });
      }
      wrapper.appendChild?.(badge);
    }
    return badge;
  }

  function setFrozenBadgeVisible(videoImg, visible) {
    const badge = ensureFrozenBadge(videoImg);
    if (!badge) return;
    badge.hidden = !visible;
    if (badge.style) badge.style.display = visible ? 'inline-flex' : 'none';
  }

  function applyStandbyFallback(videoImg, standbyPoster) {
    setFrozenBadgeVisible(videoImg, false);
    if (videoImg && standbyPoster) videoImg.src = standbyPoster;
    return { frozen: false, fallback: true };
  }

  async function pauseWithFreezeFrame(videoImg, cameraId, opts = {}) {
    const seq = ++_pauseSeq;
    _frozen = true;
    const detachFn = opts.detach || window.LivePlayer?.detachLiveStream;
    detachFn?.(videoImg, { skipPoster: true });
    const standby = opts.standbyPoster || window.LivePlayer?.STANDBY_POSTER_SVG || '';

    if (!cameraId || typeof fetch !== 'function') {
      return applyStandbyFallback(videoImg, standby);
    }
    try {
      const res = await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/freeze_frame`);
      if (seq !== _pauseSeq || !_frozen) return { frozen: false, cancelled: true };
      if (!res.ok) return applyStandbyFallback(videoImg, standby);
      const data = await res.json();
      if (seq !== _pauseSeq || !_frozen) return { frozen: false, cancelled: true };
      if (!data?.image_base64) return applyStandbyFallback(videoImg, standby);
      if (videoImg) videoImg.src = data.image_base64;
      setFrozenBadgeVisible(videoImg, true);
      return { frozen: true, width: data.width, height: data.height };
    } catch (err) {
      console.warn('Freeze-frame capture failed, falling back to standby poster:', err);
      if (seq !== _pauseSeq || !_frozen) return { frozen: false, cancelled: true };
      return applyStandbyFallback(videoImg, standby);
    }
  }

  function resumeLiveFeed(videoImg, cameraId, opts = {}) {
    _pauseSeq += 1;
    _frozen = false;
    setFrozenBadgeVisible(videoImg, false);
    const attachFn = opts.attach || window.LivePlayer?.attachLiveStream;
    attachFn?.(videoImg, cameraId, true);
    return { resumed: true };
  }

  window.LivePauseController = {
    pauseWithFreezeFrame,
    resumeLiveFeed,
    setFrozenBadgeVisible,
    isFrozen: () => _frozen,
  };
})();

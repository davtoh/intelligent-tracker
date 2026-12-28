/**
 * Intelligent Tracker - Live Render Scheduler & DOMRect Cache (OBS-166).
 * Coalesces high-frequency WS telemetry redraws into a single requestAnimationFrame
 * callback and caches element DOMRects via ResizeObserver to eliminate forced
 * layout reads on every frame tick.
 */
(function (root) {
  'use strict';

  const _rectCache = new WeakMap();
  const _observed = new WeakSet();
  const _DEFAULT_SLOT = Symbol('default');
  const _pendingFns = new Map();
  let _rafId = null;
  let _epoch = 0;
  let _scheduledCount = 0;
  let _executedCount = 0;
  let _rectReads = 0;
  let _observer = null;
  let _windowListenersBound = false;

  function _bindWindowInvalidation() {
    if (_windowListenersBound || typeof root.addEventListener !== 'function') return;
    _windowListenersBound = true;
    const bump = () => { _epoch += 1; };
    root.addEventListener('resize', bump, { passive: true });
    root.addEventListener('scroll', bump, { passive: true, capture: true });
  }

  function _ensureObserver() {
    if (_observer || typeof root.ResizeObserver !== 'function') return _observer;
    _observer = new root.ResizeObserver((entries) => {
      _epoch += 1;
      if (!Array.isArray(entries)) return;
      for (const entry of entries) {
        const target = entry?.target;
        if (target && typeof target === 'object') _rectCache.delete(target);
      }
    });
    return _observer;
  }

  function observeRect(el) {
    if (!el || typeof el !== 'object') return;
    _bindWindowInvalidation();
    const obs = _ensureObserver();
    if (!obs || _observed.has(el)) return;
    try {
      obs.observe(el);
      _observed.add(el);
    } catch (_err) { /* ignore detached/non-Element stubs */ }
  }

  function invalidateRect(el) {
    if (el && typeof el === 'object') {
      _rectCache.delete(el);
      return;
    }
    _epoch += 1;
  }

  function getRect(el) {
    if (!el || typeof el !== 'object') return { left: 0, top: 0, width: 0, height: 0 };
    _bindWindowInvalidation();
    observeRect(el);
    const cached = _rectCache.get(el);
    if (cached && cached.epoch === _epoch) return cached.rect;
    let rect;
    if (typeof el.getBoundingClientRect === 'function') {
      _rectReads += 1;
      const raw = el.getBoundingClientRect() || {};
      rect = {
        left: Number(raw.left) || 0,
        top: Number(raw.top) || 0,
        width: Number(raw.width) || 0,
        height: Number(raw.height) || 0,
      };
    } else {
      rect = {
        left: Number(el.offsetLeft) || 0,
        top: Number(el.offsetTop) || 0,
        width: Number(el.clientWidth) || 0,
        height: Number(el.clientHeight) || 0,
      };
    }
    _rectCache.set(el, { epoch: _epoch, rect });
    return rect;
  }

  function _runPending() {
    _rafId = null;
    if (_pendingFns.size === 0) return;
    const batch = Array.from(_pendingFns.values());
    _pendingFns.clear();
    for (const fn of batch) {
      if (typeof fn === 'function') {
        _executedCount += 1;
        fn();
      }
    }
  }

  function schedule(fn, key) {
    if (typeof fn !== 'function') return false;
    _scheduledCount += 1;
    _pendingFns.set(key === undefined ? _DEFAULT_SLOT : key, fn);
    if (typeof root.requestAnimationFrame !== 'function') {
      _runPending();
      return true;
    }
    if (_rafId !== null) return false;
    _rafId = root.requestAnimationFrame(_runPending);
    return true;
  }

  function flush() {
    if (_rafId !== null && typeof root.cancelAnimationFrame === 'function') {
      root.cancelAnimationFrame(_rafId);
    }
    _runPending();
  }

  function cancel() {
    if (_rafId !== null && typeof root.cancelAnimationFrame === 'function') {
      root.cancelAnimationFrame(_rafId);
    }
    _rafId = null;
    _pendingFns.clear();
  }

  root.LiveRenderScheduler = {
    schedule,
    flush,
    cancel,
    observeRect,
    getRect,
    invalidateRect,
    isScheduled: () => _rafId !== null,
    getStats: () => ({ scheduledCount: _scheduledCount, executedCount: _executedCount, rectReads: _rectReads, epoch: _epoch }),
  };
})(typeof window !== 'undefined' ? window : globalThis);

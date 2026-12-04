/**
 * Intelligent Tracker - Browser-Local Wall-Clock Formatting Helper (OBS-127).
 * Normalizes Unix epochs and UTC SQLite datetime strings into browser-local time
 * while rejecting relative media offsets (<= 1e8).
 */
(function initWallClock(global) {
  'use strict';

  const MIN_EPOCH_SEC = 1e8;
  const SQLITE_UTC_RE = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?$/;
  const NUMERIC_RE = /^[+-]?\d+(\.\d+)?$/;

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function normalizeNumericEpoch(num) {
    if (!Number.isFinite(num)) return null;
    const sec = num > 1e11 ? num / 1000 : num;
    return sec > MIN_EPOCH_SEC ? sec : null;
  }

  function toEpochSeconds(val) {
    if (val == null || val === '' || typeof val === 'boolean') return null;
    if (typeof val === 'number') return normalizeNumericEpoch(val);
    if (val instanceof Date) return normalizeNumericEpoch(val.getTime() / 1000);
    if (typeof val === 'string') {
      const s = val.trim();
      if (!s) return null;
      if (NUMERIC_RE.test(s)) return normalizeNumericEpoch(Number(s));
      const ms = SQLITE_UTC_RE.test(s)
        ? Date.parse(`${s.replace(' ', 'T')}Z`)
        : Date.parse(s);
      return Number.isFinite(ms) ? normalizeNumericEpoch(ms / 1000) : null;
    }
    return null;
  }

  function formatClock(val) {
    const sec = toEpochSeconds(val);
    if (sec === null) return '';
    const d = new Date(sec * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }

  function formatDateTime(val) {
    const sec = toEpochSeconds(val);
    if (sec === null) return '';
    return new Date(sec * 1000).toLocaleString();
  }

  function formatDbUtc(rawStr) {
    if (rawStr == null || rawStr === '') return '';
    const sec = toEpochSeconds(rawStr);
    return sec !== null ? formatDateTime(sec) : String(rawStr);
  }

  function mediaWallClock(baseEpoch, offsetSec) {
    const base = toEpochSeconds(baseEpoch);
    if (base === null) return '';
    const off = Number(offsetSec);
    const safeOff = Number.isFinite(off) && off >= 0 ? off : 0;
    return formatClock(base + safeOff);
  }

  const api = {
    MIN_EPOCH_SEC,
    toEpochSeconds,
    formatClock,
    formatDateTime,
    formatDbUtc,
    mediaWallClock,
  };
  if (typeof window !== 'undefined') window.WallClock = api;
  global.WallClock = api;
})(typeof window !== 'undefined' ? window : globalThis);

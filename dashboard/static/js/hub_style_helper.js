/**
 * Intelligent Tracker - HUB Style Normalization, Swatch Palette & Popover Bindings (OBS-140).
 * Provides hex/opacity validation, RGBA conversion, canvas color resolution, and
 * style controls for `#studio-custom-hub-popover` without expanding `hud_hub_manager.js`.
 */
(function () {
  'use strict';

  const HEX_RE = /^#[0-9a-fA-F]{6}$/;
  const DEFAULT_STYLE = Object.freeze({
    bg_color: '#0f172a',
    bg_opacity: 0.8,
    text_color: '#f8fafc',
  });
  const BG_SWATCHES = Object.freeze(['#0f172a', '#082f49', '#1e1b4b', '#14532d', '#450a0a', '#18181b']);
  const TEXT_SWATCHES = Object.freeze(['#f8fafc', '#38bdf8', '#22d3ee', '#4ade80', '#facc15', '#f87171']);
  let _styleControlsBound = false;

  function normalizeHex(val, fallback) {
    const cleaned = String(val || '').trim().toLowerCase();
    return HEX_RE.test(cleaned) ? cleaned : fallback;
  }

  function clampOpacity(val, fallback) {
    const num = Number(val);
    if (!Number.isFinite(num)) return fallback;
    return Number(Math.min(1, Math.max(0, num)).toFixed(2));
  }

  function normalizeStyle(raw, fallback) {
    const hasRaw = raw && typeof raw === 'object'
      && (raw.bg_color != null || raw.bg_opacity != null || raw.text_color != null);
    const hasFb = fallback && typeof fallback === 'object'
      && (fallback.bg_color != null || fallback.bg_opacity != null || fallback.text_color != null);
    if (!hasRaw && !hasFb) return null;
    const base = hasFb ? fallback : DEFAULT_STYLE;
    const src = hasRaw ? raw : {};
    return {
      bg_color: normalizeHex(src.bg_color, normalizeHex(base.bg_color, DEFAULT_STYLE.bg_color)),
      bg_opacity: clampOpacity(
        src.bg_opacity ?? base.bg_opacity,
        clampOpacity(base.bg_opacity, DEFAULT_STYLE.bg_opacity),
      ),
      text_color: normalizeHex(src.text_color, normalizeHex(base.text_color, DEFAULT_STYLE.text_color)),
    };
  }

  function hexToRgba(hex, opacity) {
    const clean = normalizeHex(hex, DEFAULT_STYLE.bg_color);
    const alpha = clampOpacity(opacity, DEFAULT_STYLE.bg_opacity);
    const r = parseInt(clean.slice(1, 3), 16);
    const g = parseInt(clean.slice(3, 5), 16);
    const b = parseInt(clean.slice(5, 7), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function resolveRenderColors(hub, defaults = {}) {
    const style = normalizeStyle(hub?.style, null);
    const bgHex = style?.bg_color || defaults.bg_color || DEFAULT_STYLE.bg_color;
    const bgOp = style?.bg_opacity != null ? style.bg_opacity : (defaults.bg_opacity ?? DEFAULT_STYLE.bg_opacity);
    const textColor = style?.text_color || defaults.text_color || DEFAULT_STYLE.text_color;
    const subTextColor = style?.text_color ? hexToRgba(style.text_color, 0.78) : (defaults.sub_text_color || '#94a3b8');
    const strokeStyle = defaults.stroke_color || 'rgba(56, 189, 248, 0.55)';
    return {
      fillStyle: hexToRgba(bgHex, bgOp),
      strokeStyle,
      textColor,
      subTextColor,
      style: style || { bg_color: bgHex, bg_opacity: bgOp, text_color: textColor },
    };
  }

  function syncSwatchGroup(targetKey, activeHex) {
    if (typeof document === 'undefined') return;
    const pop = document.getElementById('studio-custom-hub-popover');
    const btns = pop?.querySelectorAll?.(`.hub-swatch-btn[data-style-target="${targetKey}"]`) || [];
    const norm = normalizeHex(activeHex, '');
    btns.forEach((btn) => {
      const match = normalizeHex(btn.getAttribute?.('data-color') || btn.dataset?.color, '') === norm;
      btn.classList?.toggle?.('is-active', match);
      btn.setAttribute?.('aria-pressed', match ? 'true' : 'false');
    });
  }

  function updateOpacityLabel(opacity) {
    const lbl = typeof document !== 'undefined' ? document.getElementById('studio-custom-hub-bg-opacity-val') : null;
    if (lbl) lbl.textContent = `${Math.round(clampOpacity(opacity, DEFAULT_STYLE.bg_opacity) * 100)}%`;
  }

  function populatePopoverStyle(hub) {
    if (typeof document === 'undefined') return;
    const style = normalizeStyle(hub?.style, DEFAULT_STYLE) || { ...DEFAULT_STYLE };
    const bgInput = document.getElementById('studio-custom-hub-bg-color');
    const opInput = document.getElementById('studio-custom-hub-bg-opacity');
    const txtInput = document.getElementById('studio-custom-hub-text-color');
    if (bgInput) bgInput.value = style.bg_color;
    if (opInput) opInput.value = String(style.bg_opacity);
    if (txtInput) txtInput.value = style.text_color;
    updateOpacityLabel(style.bg_opacity);
    syncSwatchGroup('bg_color', style.bg_color);
    syncSwatchGroup('text_color', style.text_color);
  }

  function readPopoverStyle() {
    if (typeof document === 'undefined') return { ...DEFAULT_STYLE };
    const bgInput = document.getElementById('studio-custom-hub-bg-color');
    const opInput = document.getElementById('studio-custom-hub-bg-opacity');
    const txtInput = document.getElementById('studio-custom-hub-text-color');
    return normalizeStyle({
      bg_color: bgInput?.value,
      bg_opacity: opInput?.value,
      text_color: txtInput?.value,
    }, DEFAULT_STYLE);
  }

  function bindPopoverStyleControls() {
    if (_styleControlsBound || typeof document === 'undefined') return;
    _styleControlsBound = true;
    const bgInput = document.getElementById('studio-custom-hub-bg-color');
    const opInput = document.getElementById('studio-custom-hub-bg-opacity');
    const txtInput = document.getElementById('studio-custom-hub-text-color');
    bgInput?.addEventListener?.('input', () => syncSwatchGroup('bg_color', bgInput.value));
    txtInput?.addEventListener?.('input', () => syncSwatchGroup('text_color', txtInput.value));
    opInput?.addEventListener?.('input', () => updateOpacityLabel(opInput.value));
    const pop = document.getElementById('studio-custom-hub-popover');
    const swatches = pop?.querySelectorAll?.('.hub-swatch-btn') || [];
    swatches.forEach((btn) => {
      btn.addEventListener?.('click', () => {
        const target = btn.getAttribute?.('data-style-target') || btn.dataset?.styleTarget;
        const color = normalizeHex(btn.getAttribute?.('data-color') || btn.dataset?.color, '');
        if (!color) return;
        if (target === 'bg_color' && bgInput) { bgInput.value = color; syncSwatchGroup('bg_color', color); }
        else if (target === 'text_color' && txtInput) { txtInput.value = color; syncSwatchGroup('text_color', color); }
      });
    });
  }

  window.HubStyleHelper = {
    DEFAULT_STYLE,
    BG_SWATCHES,
    TEXT_SWATCHES,
    normalizeHex,
    clampOpacity,
    normalizeStyle,
    hexToRgba,
    resolveRenderColors,
    populatePopoverStyle,
    readPopoverStyle,
    bindPopoverStyleControls,
  };
})();

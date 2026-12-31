/**
 * Intelligent Tracker - Camera Form & Payload Helpers.
 * Extracted from camera_manager.js to keep module size < 350L.
 */
(function () {
  'use strict';

  const MASKED_PASSWORD = '****';
  const ENV_TOKEN_RE = /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/;
  const URI_SCHEME_RE = /^(rtsp|rtsps|http|https|rtmp|rtmps|ws|wss):\/\//i;
  const TEXT_CRED_RE = /\b((?:rtsp|rtsps|http|https|rtmp|rtmps|ws|wss):\/\/)([^:/\s@'"<>]*):([^\s/'"<>]+)@/gi;

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function maskSourceUri(uri) {
    if (uri === null || uri === undefined) return '';
    const str = String(uri);
    const trimmed = str.trim();
    const schemeMatch = URI_SCHEME_RE.exec(trimmed);
    if (!schemeMatch) return str;
    const prefixLen = schemeMatch[0].length;
    const rest = trimmed.slice(prefixLen);
    const sepIdx = rest.search(/[/?#]/);
    const netloc = sepIdx >= 0 ? rest.slice(0, sepIdx) : rest;
    const tail = sepIdx >= 0 ? rest.slice(sepIdx) : '';
    const atIdx = netloc.lastIndexOf('@');
    if (atIdx < 0) return str;
    const userinfo = netloc.slice(0, atIdx);
    const hostport = netloc.slice(atIdx + 1);
    const colonIdx = userinfo.indexOf(':');
    if (colonIdx < 0) return str;
    const rawUser = userinfo.slice(0, colonIdx);
    const rawPass = userinfo.slice(colonIdx + 1);
    if (!rawPass || rawPass === MASKED_PASSWORD || ENV_TOKEN_RE.test(rawPass)) return str;
    return `${schemeMatch[0]}${rawUser}:${MASKED_PASSWORD}@${hostport}${tail}`;
  }

  function scrubTextCredentials(text) {
    if (text === null || text === undefined) return '';
    return String(text).replace(TEXT_CRED_RE, (full, scheme, user, pwd) => {
      if (pwd === MASKED_PASSWORD || ENV_TOKEN_RE.test(pwd)) return full;
      return `${scheme}${user}:${MASKED_PASSWORD}@`;
    });
  }

  function buildMaskedPreviewUri({ preset = 'generic', ip = '', port = '554', user = '', pass = '', hasPassword = false, channel = '1', stream = 'main' } = {}) {
    const cleanIp = String(ip || '').trim();
    if (!cleanIp) return '';
    const cleanPort = String(port || '554').trim();
    const cleanUser = String(user || '').trim();
    const cleanPass = String(pass || '').trim();
    const cleanChan = String(channel || '1').trim() || '1';
    const cleanStream = stream === 'sub' ? 'sub' : 'main';
    const userEnc = cleanUser ? encodeURIComponent(cleanUser) : '';
    const passToken = cleanPass ? (ENV_TOKEN_RE.test(cleanPass) ? cleanPass : MASKED_PASSWORD) : (hasPassword ? MASKED_PASSWORD : '');
    const prefix = (userEnc && passToken) ? `${userEnc}:${passToken}@` : (passToken ? `:${passToken}@` : (userEnc ? `${userEnc}@` : ''));
    const netloc = (cleanPort && cleanPort !== '554') ? `${prefix}${cleanIp}:${cleanPort}` : `${prefix}${cleanIp}`;
    if (preset === 'hikvision') return `rtsp://${netloc}/Streaming/Channels/${cleanChan}${cleanStream === 'main' ? '01' : '02'}`;
    if (preset === 'tapo') return `rtsp://${netloc}/${cleanStream === 'main' ? 'stream1' : 'stream2'}`;
    if (preset === 'ezviz') {
      const authEz = passToken ? `admin:${passToken}@` : prefix;
      const netlocEz = (cleanPort && cleanPort !== '554') ? `${authEz}${cleanIp}:${cleanPort}` : `${authEz}${cleanIp}`;
      return `rtsp://${netlocEz}/h264/ch${cleanChan}/${cleanStream}`;
    }
    if (preset === 'dahua') return `rtsp://${netloc}/cam/realmonitor?channel=${cleanChan}&subtype=${cleanStream === 'main' ? '0' : '1'}`;
    if (preset === 'xmeye') return `rtsp://${netloc}/stream${cleanStream === 'main' ? '0' : '1'}`;
    if (preset === 'openipc') return `rtsp://${netloc}/stream=${cleanStream === 'main' ? '0' : '1'}`;
    if (preset === 'thingino') return `rtsp://${netloc}/ch${cleanStream === 'main' ? '0' : '1'}`;
    return `rtsp://${netloc}/live`;
  }

  function resetPasswordToggle(inputEl, btnEl) {
    if (inputEl) inputEl.type = 'password';
    if (btnEl) {
      btnEl.setAttribute?.('aria-pressed', 'false');
      btnEl.setAttribute?.('aria-label', 'Show password');
      btnEl.title = 'Show password';
      btnEl.textContent = '👁';
    }
  }

  function bindPasswordToggle(inputEl, btnEl) {
    if (!inputEl || !btnEl) return { reset: () => resetPasswordToggle(inputEl, btnEl) };
    if (!btnEl.dataset?.pwToggleBound) {
      if (btnEl.dataset) btnEl.dataset.pwToggleBound = '1';
      btnEl.addEventListener('click', () => {
        if (btnEl.disabled || btnEl.dataset?.rbacViewLocked === '1' || window.AuthSession?.isAdmin?.() === false) return;
        const show = inputEl.type === 'password';
        inputEl.type = show ? 'text' : 'password';
        btnEl.setAttribute?.('aria-pressed', show ? 'true' : 'false');
        btnEl.setAttribute?.('aria-label', show ? 'Hide password' : 'Show password');
        btnEl.title = show ? 'Hide password' : 'Show password';
        btnEl.textContent = show ? '🙈' : '👁';
      });
    }
    resetPasswordToggle(inputEl, btnEl);
    return { reset: () => resetPasswordToggle(inputEl, btnEl) };
  }

  function emitCamerasUpdated(cameras) {
    if (typeof window.dispatchEvent !== 'function' || typeof CustomEvent !== 'function') return;
    window.dispatchEvent(new CustomEvent('cameras-updated', { detail: { cameras: Array.isArray(cameras) ? cameras.slice() : [] } }));
  }

  function inferCameraType(source, explicitType) {
    const t = String(explicitType || '').trim().toLowerCase();
    if (['rtsp', 'usb', 'video_file', 'synthetic'].includes(t)) return t;
    const s = String(source || '').trim().toLowerCase();
    if (s === 'synthetic' || s === 'mock') return 'synthetic';
    if (/^\d+$/.test(s) || s === 'real') return 'usb';
    if (/\.(mp4|avi|mkv|mov|webm)$/i.test(s)) return 'video_file';
    return 'rtsp';
  }

  const SAFE_DETAIL_KEYS = ['mac', 'onvif_uuid', 'serial', 'model', 'vendor', 'preset', 'last_known_ip'];

  function extractSafeDetails(details) {
    if (!details || typeof details !== 'object') return null;
    const out = {};
    SAFE_DETAIL_KEYS.forEach((k) => {
      const v = details[k];
      if (v !== null && v !== undefined && String(v).trim() !== '') out[k] = String(v).trim();
    });
    return Object.keys(out).length ? out : null;
  }

  function buildCameraPayload({ id, name, source, camType, editingCamera, aiConfig, password, details }) {
    const cfg = aiConfig || {
      detector: document.getElementById('cam-detector-select')?.value || 'yolov8',
      tracker: document.getElementById('cam-tracker-select')?.value || 'centroid',
      confidence: 0.40,
      classes: null,
      tracked_categories: null,
      armed: false,
    };
    const payload = {
      id,
      name,
      source,
      type: inferCameraType(source, camType),
      detector: cfg.detector || 'yolov8',
      tracker: cfg.tracker || 'centroid',
      confidence: cfg.confidence !== undefined ? cfg.confidence : 0.40,
      classes: cfg.classes,
      tracked_categories: cfg.tracked_categories ?? null,
      armed: Boolean(cfg.armed),
      agnostic_nms: cfg.agnostic_nms !== undefined ? Boolean(cfg.agnostic_nms) : true,
      enabled: editingCamera ? editingCamera.enabled !== false : true,
    };
    if (typeof password === 'string' && password.length > 0 && password !== MASKED_PASSWORD) {
      payload.password = password;
    }
    let safeDet = extractSafeDetails(details);
    if (!safeDet) {
      const rawDet = document.getElementById('cam-source-input')?.dataset?.discoveryDetails;
      if (rawDet) { try { safeDet = extractSafeDetails(JSON.parse(rawDet)); } catch (_) { safeDet = null; } }
    }
    if (safeDet) payload.details = safeDet;
    return payload;
  }

  function renderGalleryEntitiesHint(containerId, inputId, entities) {
    const box = document.getElementById(containerId);
    if (!box) return;
    const list = Array.isArray(entities) ? entities : [];
    if (!list.length) {
      box.textContent = 'No gallery entities enrolled yet — enroll in #gallery to match specific identities.';
      return;
    }
    const chips = list.slice(0, 12).map((e) => {
      const cat = String(e.category || 'person').trim() || 'person';
      return `<button type="button" class="btn-tag-preset btn-gallery-ent-chip" data-cat="${escapeHtml(cat)}">${escapeHtml(e.name)} (${escapeHtml(cat)})</button>`;
    }).join('');
    box.innerHTML = `<span style="margin-right:6px;">Gallery Entities:</span><div class="class-presets-bar">${chips}</div>`;
    box.querySelectorAll?.('.btn-gallery-ent-chip')?.forEach((btn) => btn.addEventListener('click', () => {
      const inp = document.getElementById(inputId);
      if (!inp) return;
      const cat = btn.getAttribute('data-cat');
      const cur = inp.value.split(',').map((s) => s.trim()).filter(Boolean);
      const idx = cur.indexOf(cat);
      if (idx >= 0) cur.splice(idx, 1); else cur.push(cat);
      inp.value = cur.join(', ');
      btn.classList?.toggle?.('active', idx < 0);
      if (typeof inp.dispatchEvent === 'function' && typeof Event === 'function') inp.dispatchEvent(new Event('change', { bubbles: true }));
    }));
  }

  function syncTrackedCategoriesUI(capabilities) {
    const classesInput = document.getElementById('cam-classes-input');
    const classesLabel = document.querySelector('label[for="cam-classes-input"]');
    if (classesLabel) classesLabel.textContent = 'Detector Classes (COCO) (comma-separated, empty for all)';
    if (!classesInput) return;
    if (document.getElementById('cam-tracked-categories-group')) {
      renderGalleryEntitiesHint('cam-gallery-entities-hint', 'cam-tracked-categories-input', capabilities?.enrolled_entities);
      return;
    }
    const parentGroup = classesInput.closest?.('.form-group') || classesInput.parentElement;
    if (!parentGroup || !parentGroup.parentNode || typeof document.createElement !== 'function') return;
    const wrap = document.createElement('div');
    wrap.className = 'form-group';
    wrap.id = 'cam-tracked-categories-group';
    const cats = Array.isArray(capabilities?.tracked_categories) ? capabilities.tracked_categories : [];
    const chips = cats.map(c => `<button type="button" class="btn-tag-preset btn-cat-chip" data-cat="${escapeHtml(c.id)}">${escapeHtml(c.name || c.id)}</button>`).join('');
    wrap.innerHTML = '<label for="cam-tracked-categories-input">Tracked Gallery Categories (semantic Re-ID filter, empty for all)</label>'
      + '<input type="text" id="cam-tracked-categories-input" class="form-input" placeholder="e.g. vip, staff, restricted" />'
      + '<small class="form-hint" style="display:block;color:#94a3b8;font-size:11px;margin-top:4px;">Semantic Re-ID filter over enrolled #gallery entities (leave empty to match all).</small>'
      + `<div class="class-presets-bar category-chip-picker-bar" data-chip-target="cam-tracked-categories-input">${chips}</div>`
      + '<div id="cam-gallery-entities-hint" class="form-hint" style="font-size:11px;color:#94a3b8;margin-top:6px;"></div>';
    parentGroup.parentNode.insertBefore(wrap, parentGroup.nextSibling);
    wrap.querySelectorAll?.('.btn-cat-chip')?.forEach(btn => btn.addEventListener('click', () => {
      const inp = document.getElementById('cam-tracked-categories-input');
      if (!inp) return;
      const val = btn.getAttribute('data-cat');
      const cur = inp.value.split(',').map(s => s.trim()).filter(Boolean);
      const idx = cur.indexOf(val);
      if (idx >= 0) cur.splice(idx, 1); else cur.push(val);
      inp.value = cur.join(', ');
      btn.classList.toggle('active', idx < 0);
    }));
    renderGalleryEntitiesHint('cam-gallery-entities-hint', 'cam-tracked-categories-input', capabilities?.enrolled_entities);
  }

  function _setContainerHidden(el, hidden) {
    if (!el) return;
    el.hidden = hidden;
    if (el.style) el.style.display = hidden ? 'none' : '';
  }

  function _getRtspContainers() {
    const presetGroup = document.getElementById('cam-preset-select')?.closest?.('.form-group');
    const ipRow = document.getElementById('cam-ip-input')?.closest?.('.form-row');
    const userRow = document.getElementById('cam-user-input')?.closest?.('.form-row');
    const chRow = document.getElementById('cam-channel-input')?.closest?.('.form-row');
    const srcGroup = document.getElementById('cam-source-input')?.closest?.('.form-group');
    return { presetGroup, ipRow, userRow, chRow, srcGroup };
  }

  function syncCameraTypeFields(camType, opts = {}) {
    const typeVal = String(camType ?? document.getElementById('cam-type-select')?.value ?? 'rtsp').trim().toLowerCase();
    const isSynth = typeVal === 'synthetic';
    const srcInput = document.getElementById('cam-source-input');
    const detSelect = document.getElementById('cam-detector-select');
    const { presetGroup, ipRow, userRow, chRow, srcGroup } = _getRtspContainers();
    if (srcInput) {
      srcInput.required = !isSynth;
      if (isSynth && opts.autoSet !== false) srcInput.value = 'synthetic';
      else if (!isSynth && opts.autoSet !== false && String(srcInput.value || '').trim().toLowerCase() === 'synthetic') srcInput.value = '';
    }
    if (isSynth && detSelect && opts.autoSet !== false) detSelect.value = 'mock';
    _setContainerHidden(srcGroup, isSynth);
    _setContainerHidden(presetGroup, isSynth);
    _setContainerHidden(ipRow, isSynth);
    _setContainerHidden(userRow, isSynth);
    _setContainerHidden(chRow, isSynth);
  }

  function bindCameraTypeListener() {
    const sel = document.getElementById('cam-type-select');
    if (!sel || sel.dataset?.itTypeBound === '1') return;
    if (sel.dataset) sel.dataset.itTypeBound = '1';
    sel.addEventListener?.('change', (e) => syncCameraTypeFields(e?.target?.value ?? sel.value, { autoSet: true }));
    syncCameraTypeFields(sel.value, { autoSet: false });
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener?.('DOMContentLoaded', bindCameraTypeListener);
    else bindCameraTypeListener();
  }

  function applyDiscoverySelection({ id, name, source, type, details }, els) {
    if (els.inputCamId && !els.editingCameraId) els.inputCamId.value = id || '';
    if (els.inputCamName) els.inputCamName.value = name || '';
    if (els.inputCamSource) {
      els.inputCamSource.value = maskSourceUri(source || '');
      const safeDet = extractSafeDetails(details);
      if (els.inputCamSource.dataset) {
        if (safeDet) els.inputCamSource.dataset.discoveryDetails = JSON.stringify(safeDet);
        else delete els.inputCamSource.dataset.discoveryDetails;
      }
    }
    if (els.selectCamType && type) {
      els.selectCamType.value = inferCameraType(source, type);
      syncCameraTypeFields(els.selectCamType.value, { autoSet: false });
    }
  }

  function resetCameraFormState(els) {
    if (els.camForm) els.camForm.reset();
    const srcEl = els.inputCamSource || document.getElementById('cam-source-input');
    if (srcEl?.dataset) delete srcEl.dataset.discoveryDetails;
    if (els.inputCamId) {
      els.inputCamId.readOnly = false;
      els.inputCamId.disabled = false;
    }
    const passEl = els.inputCamPass || document.getElementById('cam-pass-input');
    if (passEl) {
      passEl.value = '';
      passEl.placeholder = 'Password';
      if (passEl.dataset) delete passEl.dataset.hasPassword;
    }
    resetPasswordToggle(passEl, document.getElementById('btn-toggle-cam-pass'));
    const passHint = document.getElementById('cam-source-pass-hint');
    if (passHint) { passHint.textContent = ''; passHint.hidden = true; }
    if (els.selectCamType) els.selectCamType.value = 'rtsp';
    if (els.inputCamPort) els.inputCamPort.value = '554';
    if (els.inputCamChannel) els.inputCamChannel.value = '1';
    syncCameraTypeFields('rtsp', { autoSet: false });
    const btnSave = document.getElementById('btn-save-camera');
    if (btnSave) btnSave.textContent = '💾 Save Camera to VMS';
    const testImg = document.getElementById('test-preview-img');
    const testMeta = document.getElementById('test-preview-meta');
    if (testImg) {
      if (window.MediaEmptyState) window.MediaEmptyState.showEmpty(testImg, 'No Test Snapshot', 'Click Test Connection to preview.', true);
      else { testImg.removeAttribute?.('src'); testImg.style.display = 'none'; }
    }
    if (testMeta) testMeta.textContent = 'Click "Test Connection" to verify source.';
  }

  window.CameraFormHelpers = {
    MASKED_PASSWORD,
    escapeHtml,
    maskSourceUri,
    scrubTextCredentials,
    buildMaskedPreviewUri,
    bindPasswordToggle,
    resetPasswordToggle,
    emitCamerasUpdated,
    inferCameraType,
    buildCameraPayload,
    applyDiscoverySelection,
    resetCameraFormState,
    syncCameraTypeFields,
    bindCameraTypeListener,
    syncTrackedCategoriesUI,
    renderGalleryEntitiesHint,
  };
})();

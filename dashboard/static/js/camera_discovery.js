/**
 * Intelligent Tracker - Camera Auto-Discovery & RTSP Probe Submodule.
 * Handles LAN ONVIF broadcasts, USB device scanning, and connection pre-checks.
 */

(function () {
  'use strict';

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function showToast(message, type = 'info') {
    if (typeof window.showToast === 'function') {
      window.showToast(message, type);
    } else {
      alert(message);
    }
  }

  function buildRtspUrl(preset, netloc, ip, port, auth, channel, stream) {
    if (preset === 'hikvision') {
      return `rtsp://${netloc}/Streaming/Channels/${channel}${stream === 'main' ? '01' : '02'}`;
    }
    if (preset === 'tapo') {
      return `rtsp://${netloc}/${stream === 'main' ? 'stream1' : 'stream2'}`;
    }
    if (preset === 'ezviz') {
      const authEz = auth.passEnc ? `admin:${auth.passEnc}@` : auth.prefix;
      const netlocEz = (port && port !== '554') ? `${authEz}${ip}:${port}` : `${authEz}${ip}`;
      return `rtsp://${netlocEz}/h264/ch${channel}/${stream === 'main' ? 'main' : 'sub'}`;
    }
    if (preset === 'dahua') {
      return `rtsp://${netloc}/cam/realmonitor?channel=${channel}&subtype=${stream === 'main' ? '0' : '1'}`;
    }
    if (preset === 'xmeye') {
      return `rtsp://${netloc}/stream${stream === 'main' ? '0' : '1'}`;
    }
    if (preset === 'openipc') {
      return `rtsp://${netloc}/stream=${stream === 'main' ? '0' : '1'}`;
    }
    if (preset === 'thingino') {
      return `rtsp://${netloc}/ch${stream === 'main' ? '0' : '1'}`;
    }
    return `rtsp://${netloc}/live`;
  }

  function scrubText(text) {
    if (window.CameraFormHelpers?.scrubTextCredentials) return window.CameraFormHelpers.scrubTextCredentials(text);
    if (text === null || text === undefined) return '';
    return String(text).replace(/\b((?:rtsp|rtsps|http|https|rtmp|rtmps|ws|wss):\/\/)([^:/\s@'"<>]*):([^\s/'"<>]+)@/gi, (full, s, u, p) => (p === '****' || /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/.test(p) ? full : `${s}${u}:****@`));
  }

  function previewPresetUrl(opts) {
    if (window.CameraFormHelpers?.buildMaskedPreviewUri) {
      return window.CameraFormHelpers.buildMaskedPreviewUri(opts);
    }
    const { preset, ip, port, user, pass, hasPassword, channel, stream } = opts;
    const isEnv = /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/.test(pass);
    const userEnc = user ? encodeURIComponent(user) : '';
    const passToken = pass ? (isEnv ? pass : '****') : (hasPassword ? '****' : '');
    const prefix = (userEnc && passToken) ? `${userEnc}:${passToken}@` : (passToken ? `:${passToken}@` : (userEnc ? `${userEnc}@` : ''));
    const netloc = (port && port !== '554') ? `${prefix}${ip}:${port}` : `${prefix}${ip}`;
    return buildRtspUrl(preset, netloc, ip, port, { prefix, passEnc: passToken }, channel, stream);
  }

  function updatePresetUrl() {
    const camType = (document.getElementById('cam-type-select')?.value || '').toLowerCase();
    if (camType === 'synthetic') return;
    const preset = document.getElementById('cam-preset-select')?.value || 'generic';
    const ip = (document.getElementById('cam-ip-input')?.value || '').trim();
    if (!ip) return;
    const port = (document.getElementById('cam-port-input')?.value || '554').trim();
    const user = (document.getElementById('cam-user-input')?.value || '').trim();
    const passEl = document.getElementById('cam-pass-input');
    const pass = (passEl?.value || '').trim();
    const hasPassword = Boolean(passEl?.dataset?.hasPassword === '1');
    const channel = (document.getElementById('cam-channel-input')?.value || '1').trim() || '1';
    const stream = document.getElementById('cam-stream-select')?.value || 'main';
    const inputCamSource = document.getElementById('cam-source-input');
    if (!inputCamSource) return;
    inputCamSource.value = previewPresetUrl({ preset, ip, port, user, pass, hasPassword, channel, stream });
  }

  function renderTestPreview(data, errMsg = '') {
    const img = document.getElementById('test-preview-img');
    const meta = document.getElementById('test-preview-meta');
    if (data?.success) {
      if (img) {
        img.src = `data:image/jpeg;base64,${data.snapshot_base64}`;
        img.style.display = 'block';
      }
      const note = data.in_use && data.active_stream_id ? ` | Active (${escapeHtml(data.active_stream_id)})` : '';
      if (meta) meta.innerHTML = `<span style="color:#10b981;">✓ Connected</span> | ${escapeHtml(data.resolution)} @ ${data.fps} FPS${note}`;
      return;
    }
    if (img) img.style.display = 'none';
    if (meta) {
      if (data?.in_use) {
        const detail = scrubText(data.error || 'Camera is already in use by an active channel');
        meta.innerHTML = `<span style="color:#f59e0b;">● In Use</span>: ${escapeHtml(detail)}`;
        return;
      }
      if (data?.error_code === 'NO_PHYSICAL_CAMERA_AVAILABLE') {
        meta.innerHTML = `<span style="color:#ef4444;">✗ No Physical Camera</span>: ${escapeHtml(scrubText(data.error || 'No physical hardware camera available (only virtual cameras detected)'))}`;
        return;
      }
      const label = errMsg ? 'Request Error' : 'Connection Failed';
      const detail = scrubText(errMsg || data?.error || 'Unknown error');
      meta.innerHTML = `<span style="color:#ef4444;">✗ ${label}</span>: ${escapeHtml(detail)}`;
    }
  }

  async function testConnection(deviceName = '') {
    const btnTest = document.getElementById('btn-test-connection');
    const meta = document.getElementById('test-preview-meta');
    const sourceInput = document.getElementById('cam-source-input');
    const source = (sourceInput?.value || '').trim();
    if (!source) {
      showToast('Please enter a source (RTSP URL, USB index, or video file) to test.', 'warning');
      return;
    }
    const resolvedDeviceName = (
      typeof deviceName === 'string' && deviceName.trim()
        ? deviceName.trim()
        : (sourceInput?.dataset?.deviceName || '').trim()
    );
    const payload = resolvedDeviceName ? { source, device_name: resolvedDeviceName } : { source };
    const isNetSrc = /^(?:rtsp|rtsps|http|https|rtmp|rtmps|ws|wss):\/\//i.test(source);
    const camIdEl = document.getElementById('cam-id-input');
    const camId = (camIdEl?.value || '').trim();
    const passEl = document.getElementById('cam-pass-input');
    const rawPass = passEl?.value || '';
    const hasPassword = Boolean(passEl?.dataset?.hasPassword === '1' || camIdEl?.disabled);
    const ip = (document.getElementById('cam-ip-input')?.value || '').trim();
    const preset = document.getElementById('cam-preset-select')?.value || 'generic';
    const port = (document.getElementById('cam-port-input')?.value || '554').trim();
    const user = (document.getElementById('cam-user-input')?.value || '').trim();
    const channel = (document.getElementById('cam-channel-input')?.value || '1').trim() || '1';
    const stream = document.getElementById('cam-stream-select')?.value || 'main';
    if (isNetSrc && ip && rawPass && rawPass !== '****') {
      const generated = previewPresetUrl({ preset, ip, port, user, pass: rawPass, hasPassword, channel, stream });
      if (source === generated) {
        payload.preset = preset;
        payload.ip = ip;
        payload.port = parseInt(port, 10) || 554;
        payload.username = user;
        payload.password = rawPass;
        payload.channel = parseInt(channel, 10) || 1;
        payload.stream = stream;
      }
    } else if (isNetSrc && camId && hasPassword && (!rawPass || rawPass === '****')) {
      payload.camera_id = camId;
    }
    if (btnTest) { btnTest.disabled = true; btnTest.textContent = '⏳ Testing...'; }
    if (meta) meta.textContent = 'Connecting to video source...';
    try {
      const resp = await fetch('/api/cameras/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      renderTestPreview(await resp.json());
    } catch (e) {
      renderTestPreview(null, e.message);
    } finally {
      if (btnTest) { btnTest.disabled = window.AuthSession?.isAdmin?.() === false || btnTest.dataset?.rbacViewLocked === '1'; btnTest.textContent = '⚡ Test Connection'; }
    }
  }

  function buildCardMetaTags(dev) {
    const details = dev.details || {};
    const tags = [];
    if (details.model) {
      tags.push(`<span class="badge" title="Detected device model">${escapeHtml(String(details.model))}</span>`);
    }
    if (Array.isArray(details.streams) && details.streams.length > 0) {
      tags.push(`<span class="badge" title="ONVIF RTSP stream profiles">${details.streams.length} Stream${details.streams.length === 1 ? '' : 's'}</span>`);
    }
    if (details.p2p_only || dev.type === 'p2p') {
      const tip = details.bridge_guidance || 'P2P-only camera — use a go2rtc bridge or OpenIPC/Thingino firmware.';
      tags.push(`<span class="badge badge-p2p" title="${escapeHtml(String(tip))}">P2P · go2rtc bridge</span>`);
    }
    return tags.join('');
  }

  function renderDiscoveredCards(devices) {
    return devices.map(dev => {
      const devName = dev.device_name || dev.details?.device_name || dev.name || '';
      const isVirtual = Boolean(dev.details?.is_virtual || dev.type === 'virtual');
      const primaryBadge = isVirtual
        ? '<span class="badge" style="background:rgba(99,102,241,0.2);color:#818cf8;border:1px solid #6366f1;">VIRTUAL</span>'
        : `<span class="badge ${dev.type === 'usb' ? 'badge-usb' : (dev.type === 'p2p' ? 'badge-p2p' : 'badge-onvif')}">${escapeHtml((dev.type || 'rtsp').toUpperCase())}</span>`;
      const matchedName = dev.matched_camera_name || dev.matched_camera_id || 'Configured';
      const alreadyBadge = dev.already_added === true
        ? `<span class="badge badge-already-added" title="Already configured as ${escapeHtml(matchedName)}">Already Added (${escapeHtml(matchedName)})</span>`
        : '';
      const rebindBadge = window.CameraRebindUI?.renderRebindBadge?.(dev) || '';
      const rebindBtn = window.CameraRebindUI?.renderRebindButton?.(dev) || '';
      const detAttr = (dev.details && Object.keys(dev.details).length)
        ? ` data-details="${escapeHtml(JSON.stringify(dev.details))}"` : '';
      const extraTags = buildCardMetaTags(dev);
      const bridgeNote = (dev.details?.p2p_only && dev.details?.bridge_guidance)
        ? `<div class="dev-bridge-note" style="font-size:11px;color:#fbbf24;margin-top:4px;">${escapeHtml(String(dev.details.bridge_guidance))}</div>`
        : '';
      return `
        <div class="discovered-device-card glass-panel">
          <div class="dev-info">
            <div class="dev-title">${escapeHtml(dev.name)}</div>
            <div class="dev-sub">
              ${primaryBadge}${alreadyBadge}${rebindBadge}${extraTags}<span>${/^\d+$/.test(String(dev.source ?? '').trim()) ? '#' : ''}${escapeHtml(String(dev.source))}</span>
              ${dev.resolution ? `<span>${escapeHtml(dev.resolution)}</span>` : ''}
              ${dev.fps ? `<span>${escapeHtml(String(dev.fps))} FPS</span>` : ''}
            </div>
            ${bridgeNote}
          </div>
          <div class="dev-actions">
            ${rebindBtn}
            <button class="btn btn-xs btn-outline btn-test-discovered" data-source="${escapeHtml(String(dev.source))}" data-device-name="${escapeHtml(devName)}">Test</button>
            <button class="btn btn-xs btn-primary btn-add-discovered"
              data-id="${escapeHtml(dev.id)}" data-name="${escapeHtml(dev.name)}"
              data-source="${escapeHtml(String(dev.source))}" data-type="${escapeHtml(dev.type || '')}"
              data-device-name="${escapeHtml(devName)}"${detAttr}>➕ Add</button>
          </div>
        </div>`;
    }).join('');
  }

  function bindDiscoveredCardActions(listEl, onDeviceSelected) {
    listEl.querySelectorAll('.btn-test-discovered').forEach(btn => {
      btn.addEventListener('click', () => {
        const inputCamSource = document.getElementById('cam-source-input');
        const devName = btn.getAttribute('data-device-name') || '';
        if (inputCamSource) {
          inputCamSource.value = btn.getAttribute('data-source');
          if (inputCamSource.dataset) inputCamSource.dataset.deviceName = devName;
        }
        testConnection(devName);
      });
    });
    window.CameraRebindUI?.bindDiscoveryRebindActions?.(listEl, () => scanDevices(onDeviceSelected));
    listEl.querySelectorAll('.btn-add-discovered').forEach(btn => {
      btn.addEventListener('click', () => {
        let details;
        const rawDet = btn.getAttribute('data-details');
        if (rawDet) { try { details = JSON.parse(rawDet); } catch (_) { details = undefined; } }
        const selection = {
          id: btn.getAttribute('data-id'),
          name: btn.getAttribute('data-name'),
          source: btn.getAttribute('data-source'),
          type: btn.getAttribute('data-type') || undefined,
          device_name: btn.getAttribute('data-device-name') || btn.getAttribute('data-name'),
        };
        if (details) selection.details = details;
        if (onDeviceSelected) { onDeviceSelected(selection); return; }
        const inputCamId = document.getElementById('cam-id-input');
        const inputCamName = document.getElementById('cam-name-input');
        const inputCamSource = document.getElementById('cam-source-input');
        if (inputCamId) inputCamId.value = selection.id;
        if (inputCamName) inputCamName.value = selection.name;
        if (inputCamSource) inputCamSource.value = selection.source;
        testConnection();
      });
    });
  }

  async function scanDevices(onDeviceSelected) {
    const btnScan = document.getElementById('btn-scan-devices');
    const listEl = document.getElementById('discovered-devices-list');
    if (!btnScan || !listEl) return;
    btnScan.disabled = true;
    btnScan.textContent = '🔍 Scanning LAN & USB...';
    listEl.innerHTML = '<div class="empty-state">Probing hardware USB ports and LAN ONVIF broadcasts...</div>';
    try {
      const resp = await fetch('/api/cameras/discover');
      const devices = await resp.json();
      if (!devices || devices.length === 0) {
        listEl.innerHTML = '<div class="empty-state">No new cameras discovered. Ensure cameras are powered and on the same subnet. (Note: Inside Docker containers, USB webcams are isolated on the host; run on host via <code>python main.py</code> for direct USB access).</div>';
        return;
      }
      listEl.innerHTML = renderDiscoveredCards(devices);
      bindDiscoveredCardActions(listEl, onDeviceSelected);
    } catch (e) {
      listEl.innerHTML = `<div class="empty-state" style="color:#ef4444;">Discovery error: ${escapeHtml(e.message)}</div>`;
    } finally {
      btnScan.disabled = window.AuthSession?.isAdmin?.() === false || btnScan.dataset?.rbacViewLocked === '1';
      btnScan.textContent = '🔍 Scan for Devices';
    }
  }

  async function releaseCameras() {
    const btnRelease = document.getElementById('btn-release-cameras');
    if (btnRelease) {
      btnRelease.disabled = true;
      btnRelease.textContent = '⏳ Releasing...';
    }
    try {
      const resp = await fetch('/api/cameras/release', { method: 'POST' });
      const data = await resp.json();
      showToast(data.message || 'Camera handles released.', 'success');
      setTimeout(() => scanDevices(), 400);
    } catch (e) {
      showToast(`Failed to release: ${e.message}`, 'error');
    } finally {
      if (btnRelease) {
        btnRelease.disabled = window.AuthSession?.isAdmin?.() === false || btnRelease.dataset?.rbacViewLocked === '1';
        btnRelease.textContent = '🔓 Release Blocked';
      }
    }
  }

  window.CameraDiscovery = {
    updatePresetUrl: updatePresetUrl,
    testConnection: testConnection,
    scanDevices: scanDevices,
    releaseCameras: releaseCameras,
  };
})();


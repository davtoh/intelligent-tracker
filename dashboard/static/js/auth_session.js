/**
 * auth_session.js
 * Manages RBAC session state (/api/auth/status), renders VIEW / ADMIN / SUPERUSER
 * role badges on #btn-admin-config, injects X-CSRF-Token automatically on
 * cookie-authenticated mutating fetches, and applies non-destructive read-only
 * affordances in VIEW mode.
 */
(function initAuthSessionModule(global) {
  'use strict';

  const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
  const PASSIVE_REFRESH_MIN_MS = 2000;
  const ADMIN_ONLY_SELECTORS = [
    '#btn-open-enrollment',
    '#btn-manage-cameras',
    '#btn-backup-manager',
    '#btn-record-start',
    '#drawer-btn-enroll',
    '#drawer-btn-cameras',
    '#drawer-btn-backup',
  ];

  const state = {
    role: 'VIEW',
    subject: 'anonymous',
    auth_method: 'anonymous',
    auth_mode: 'enforce',
    authenticated: false,
    admin_password_configured: false,
    hub_delegation_enabled: false,
    require_login_for_view: false,
    csrfToken: '',
    loaded: false,
    fetchWrapped: false,
    lastRefreshAt: 0,
    listenersInstalled: false,
  };

  function readCookie(name) {
    if (typeof document === 'undefined' || !document.cookie) return '';
    const prefix = `${name}=`;
    const parts = document.cookie.split(';');
    for (const part of parts) {
      const trimmed = part.trim();
      if (trimmed.startsWith(prefix)) {
        return decodeURIComponent(trimmed.slice(prefix.length));
      }
    }
    return '';
  }

  function getCsrfToken() {
    return readCookie('it_csrf') || state.csrfToken || '';
  }

  function getRoleLabel() {
    const role = String(state.role || 'VIEW').toUpperCase();
    if (role !== 'ADMIN') return role;
    if (String(state.auth_mode).toLowerCase() === 'superuser') return 'SUPERUSER';
    return 'ADMIN';
  }

  function isAdmin() {
    return String(state.role || '').toUpperCase() === 'ADMIN';
  }

  function isSameOriginApi(input) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (!url) return false;
    if (url.startsWith('/') && !url.startsWith('//')) return true;
    if (typeof global.location !== 'undefined' && global.location && global.location.origin) {
      return url.startsWith(`${global.location.origin}/`);
    }
    return false;
  }

  function injectCsrfHeader(init) {
    const token = getCsrfToken();
    if (!token) return init;
    const next = { ...(init || {}) };
    if (typeof Headers !== 'undefined' && next.headers instanceof Headers) {
      if (!next.headers.has('X-CSRF-Token')) next.headers.set('X-CSRF-Token', token);
    } else {
      const headers = { ...(next.headers || {}) };
      const hasHeader = Object.keys(headers).some((k) => k.toLowerCase() === 'x-csrf-token');
      if (!hasHeader) headers['X-CSRF-Token'] = token;
      next.headers = headers;
    }
    return next;
  }

  function installFetchInterceptor() {
    if (state.fetchWrapped || typeof global.fetch !== 'function') return;
    const origFetch = global.fetch.bind(global);
    global.fetch = function authAwareFetch(input, init) {
      const method = String(
        (init && init.method) || (input && typeof input === 'object' && input.method) || 'GET',
      ).toUpperCase();
      if (MUTATING_METHODS.has(method) && isSameOriginApi(input)) {
        return origFetch(input, injectCsrfHeader(init));
      }
      return origFetch(input, init);
    };
    state.fetchWrapped = true;
  }

  function applyRoleUI() {
    if (typeof document === 'undefined') return;
    const roleLabel = getRoleLabel();
    const admin = isAdmin();

    if (document.body && document.body.dataset) {
      document.body.dataset.authRole = roleLabel;
    }

    const badge = document.getElementById('admin-role-badge');
    if (badge) {
      badge.textContent = roleLabel;
      badge.className = `admin-role-badge role-${roleLabel.toLowerCase()}`;
    }

    const drawerBadge = document.getElementById('drawer-admin-role-badge');
    if (drawerBadge) {
      drawerBadge.textContent = roleLabel;
      drawerBadge.className = `admin-role-badge role-${roleLabel.toLowerCase()}`;
    }

    for (const sel of ADMIN_ONLY_SELECTORS) {
      const node = document.querySelector(sel);
      if (!node) continue;
      if (admin) {
        if (node.dataset && node.dataset.rbacDisabled === '1') {
          node.disabled = false;
          delete node.dataset.rbacDisabled;
          if (node.dataset.origTitle) {
            node.title = node.dataset.origTitle;
            delete node.dataset.origTitle;
          }
        }
        node.classList.remove('rbac-readonly-locked');
      } else {
        if (!node.disabled) {
          if (node.dataset) {
            node.dataset.rbacDisabled = '1';
            if (node.title && !node.dataset.origTitle) node.dataset.origTitle = node.title;
          }
          node.disabled = true;
        }
        node.title = 'Admin login required (VIEW mode)';
        node.classList.add('rbac-readonly-locked');
      }
    }
    if (global.AuthViewGuards && typeof global.AuthViewGuards.applyViewGuards === 'function') {
      global.AuthViewGuards.applyViewGuards(admin);
    }
  }

  function emitChange() {
    if (typeof global.dispatchEvent === 'function' && typeof global.CustomEvent === 'function') {
      global.dispatchEvent(new global.CustomEvent('auth-session-changed', {
        detail: getStatus(),
      }));
    }
  }

  function applyPayload(data) {
    if (!data || typeof data !== 'object') return;
    state.role = data.role || 'VIEW';
    state.subject = data.subject || 'anonymous';
    state.auth_method = data.auth_method || 'anonymous';
    state.auth_mode = data.auth_mode || 'enforce';
    state.authenticated = Boolean(data.authenticated);
    state.admin_password_configured = Boolean(data.admin_password_configured);
    state.hub_delegation_enabled = Boolean(data.hub_delegation_enabled);
    state.require_login_for_view = Boolean(data.require_login_for_view);
    if (data.csrf_token) state.csrfToken = data.csrf_token;
    state.loaded = true;
    applyRoleUI();
    emitChange();
  }

  async function refresh() {
    try {
      const resp = await global.fetch('/api/auth/status', { cache: 'no-store' });
      if (!resp || !resp.ok) return getStatus();
      const data = await resp.json();
      applyPayload(data);
    } catch (_err) {
      applyRoleUI();
    } finally {
      state.lastRefreshAt = Date.now();
    }
    return getStatus();
  }

  function refreshIfStale(minIntervalMs = PASSIVE_REFRESH_MIN_MS) {
    if (Date.now() - state.lastRefreshAt < minIntervalMs) return Promise.resolve(getStatus());
    return refresh();
  }

  function installLifecycleListeners() {
    if (state.listenersInstalled) return;
    state.listenersInstalled = true;
    global.addEventListener?.('focus', () => { refreshIfStale(); });
    global.addEventListener?.('online', () => { refreshIfStale(0); });
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden) refreshIfStale();
      });
    }
  }

  async function resumeSuperuser() {
    const resp = await global.fetch('/api/auth/resume-superuser', { method: 'POST' });
    const data = resp ? await resp.json().catch(() => ({})) : {};
    if (!resp || !resp.ok) {
      throw new Error(data.detail || `Resume failed (${resp ? resp.status : 'network'})`);
    }
    await refresh();
    return getStatus();
  }

  async function login(password, username = 'admin') {
    const resp = await global.fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: String(password || ''), username: String(username || 'admin') }),
    });
    const data = resp ? await resp.json().catch(() => ({})) : {};
    if (!resp || !resp.ok) {
      throw new Error(data.detail || `Login failed (${resp ? resp.status : 'network'})`);
    }
    if (data.csrf_token) state.csrfToken = data.csrf_token;
    await refresh();
    return data;
  }

  async function logout() {
    const resp = await global.fetch('/api/auth/logout', { method: 'POST' });
    state.csrfToken = '';
    await refresh();
    return resp ? resp.ok : false;
  }

  function getStatus() {
    return {
      role: state.role,
      role_label: getRoleLabel(),
      subject: state.subject,
      auth_method: state.auth_method,
      auth_mode: state.auth_mode,
      authenticated: state.authenticated,
      is_admin: isAdmin(),
      admin_password_configured: state.admin_password_configured,
      hub_delegation_enabled: state.hub_delegation_enabled,
      require_login_for_view: state.require_login_for_view,
      loaded: state.loaded,
    };
  }

  function init() {
    installFetchInterceptor();
    installLifecycleListeners();
    applyRoleUI();
    return refresh();
  }

  const api = {
    init,
    refresh,
    refreshIfStale,
    getStatus,
    getCsrfToken,
    getRoleLabel,
    isAdmin,
    login,
    logout,
    resumeSuperuser,
    applyRoleUI,
  };
  if (typeof window !== 'undefined') window.AuthSession = api;
  global.AuthSession = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => { init(); });
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

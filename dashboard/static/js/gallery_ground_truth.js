/* Ground-Truth Versions, Negative Exemplars Modal & Gallery Card Decorator (OBS-077) */
(function () {
  function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function normalizeCropSrc(rawPath) {
    if (!rawPath) return '';
    const p = String(rawPath).replace(/\\/g, '/').trim();
    if (!p) return '';
    if (p.startsWith('http://') || p.startsWith('https://') || p.startsWith('/')) return p;
    const idx = p.indexOf('crops/');
    return idx >= 0 ? `/${p.slice(idx)}` : `/${p}`;
  }

  function refreshGallery() {
    if (typeof window.loadGallery === 'function') return window.loadGallery();
    if (typeof window.GalleryTimeline?.loadGallery === 'function') {
      return window.GalleryTimeline.loadGallery();
    }
    return undefined;
  }

  function renderNegativesSectionHtml(negatives) {
    if (!Array.isArray(negatives) || negatives.length === 0) {
      return '<div class="gt-empty muted" style="font-size:12px;color:#94a3b8;padding:6px 0;">No negative exemplars recorded for this identity.</div>';
    }
    return negatives.map((neg) => {
      const cropSrc = normalizeCropSrc(neg.crop_path);
      const thumb = cropSrc
        ? `<img src="${escapeHtml(cropSrc)}" alt="Negative crop" class="gt-neg-thumb" style="width:40px;height:40px;object-fit:cover;border-radius:6px;border:1px solid rgba(248,113,113,0.4);" onerror="this.onerror=null;this.src='/static/avatar-placeholder.svg';">`
        : '';
      const srcLabel = escapeHtml(neg.source || 'review_dismiss');
      const notes = escapeHtml(neg.notes || 'Dismissed candidate');
      const created = neg.created_at ? escapeHtml(String(neg.created_at).slice(0, 19).replace('T', ' ')) : '';
      return `
        <div class="gt-negative-item" data-negative-id="${neg.id}" style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:8px;background:rgba(248,113,113,0.08);border:1px solid rgba(248,113,113,0.25);margin-bottom:6px;">
          <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;">
            ${thumb}
            <div style="min-width:0;flex:1;">
              <div style="font-size:12px;font-weight:600;color:#fecaca;">🚫 ${srcLabel}</div>
              <div style="font-size:11px;color:#cbd5e1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${notes}">${notes}</div>
              ${created ? `<div style="font-size:10px;color:#94a3b8;">${created}</div>` : ''}
            </div>
          </div>
          <button type="button" class="btn btn-xs btn-outline btn-delete-negative" data-negative-id="${neg.id}" title="Remove false negative exemplar">✕ Remove</button>
        </div>`;
    }).join('');
  }

  function buildGroundTruthPanelHtml(data) {
    const counts = data.counts || {};
    const anchors = counts.anchor_count ?? (Array.isArray(data.anchors) ? data.anchors.length : 0);
    const negatives = Array.isArray(data.negatives) ? data.negatives : [];
    const decisions = counts.decision_count ?? (Array.isArray(data.review_decisions) ? data.review_decisions.length : 0);
    return `
      <div class="ground-truth-panel" style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(148,163,184,0.2);">
        <div class="gt-summary-pills" style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px;font-size:11px;">
          <span class="gt-pill gt-pill-anchors" style="padding:2px 8px;border-radius:999px;background:rgba(16,185,129,0.15);color:#6ee7b7;border:1px solid rgba(16,185,129,0.35);">🔒 ${anchors} Anchors</span>
          <span class="gt-pill gt-pill-negatives" style="padding:2px 8px;border-radius:999px;background:rgba(248,113,113,0.15);color:#fca5a5;border:1px solid rgba(248,113,113,0.35);">🚫 ${negatives.length} Negatives</span>
          <span class="gt-pill gt-pill-decisions" style="padding:2px 8px;border-radius:999px;background:rgba(56,189,248,0.15);color:#7dd3fc;border:1px solid rgba(56,189,248,0.35);">✓ ${decisions} Review Decisions</span>
        </div>
        <div class="gt-negatives-header" style="font-size:12px;font-weight:600;color:#e2e8f0;margin-bottom:6px;">Dismissed &amp; Reassigned Negative Exemplars</div>
        <div class="gt-negatives-list">${renderNegativesSectionHtml(negatives)}</div>
      </div>`;
  }

  async function deleteNegativeExemplar(negId, entityId, entityName, modal, container, renderVersionEntries) {
    try {
      const res = await fetch(`/api/tag/negatives/${negId}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      window.showToast?.('Negative Removed', `Removed negative exemplar #${negId} and reloaded galleries.`, 'success');
      await loadGroundTruthPanel(entityId, entityName, modal, container, renderVersionEntries);
      refreshGallery();
    } catch (err) {
      window.showToast?.('Delete Failed', err.message || 'Could not remove negative exemplar.', 'error');
    }
  }

  async function loadGroundTruthPanel(entityId, entityName, modal, container, renderVersionEntries) {
    let data = null;
    try {
      const gtRes = await fetch(`/api/entities/${entityId}/ground-truth`);
      if (gtRes && gtRes.ok) data = await gtRes.json();
    } catch (_) {
      data = null;
    }
    if (!data || !Array.isArray(data.versions)) {
      const vRes = await fetch(`/api/entities/${entityId}/versions`);
      if (!vRes.ok) throw new Error(`HTTP ${vRes.status}`);
      const vData = await vRes.json();
      renderVersionEntries(vData.versions || [], entityId, modal);
      return;
    }
    renderVersionEntries(data.versions || [], entityId, modal);
    const panelHtml = buildGroundTruthPanelHtml(data);
    if (typeof container.insertAdjacentHTML === 'function') {
      container.insertAdjacentHTML('beforeend', panelHtml);
    } else {
      container.innerHTML = `${container.innerHTML || ''}${panelHtml}`;
    }
    container.querySelectorAll?.('.btn-delete-negative').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const negId = Number(btn.getAttribute('data-negative-id'));
        if (negId) await deleteNegativeExemplar(negId, entityId, entityName, modal, container, renderVersionEntries);
      });
    });
  }

  function decorateGalleryCards(entities) {
    if (!Array.isArray(entities) || !document?.querySelectorAll) return;
    const byId = new Map(entities.map((e) => [String(e.id), e]));
    document.querySelectorAll('.entity-card[data-id]').forEach((card) => {
      const ent = byId.get(String(card.getAttribute('data-id')));
      if (!ent) return;
      const anchors = Number(ent.anchor_count ?? 0);
      const negatives = Number(ent.negative_count ?? 0);
      const existing = card.querySelector('.gt-card-badges');
      const html = `<div class="gt-card-badges" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px;font-size:10px;"><span class="gt-badge-anchor" style="color:#6ee7b7;">🔒 ${anchors} anchor${anchors === 1 ? '' : 's'}</span>${negatives > 0 ? `<span class="gt-badge-neg" style="color:#fca5a5;">🚫 ${negatives} neg</span>` : ''}</div>`;
      if (existing) {
        existing.outerHTML = html;
      } else {
        const stats = card.querySelector('.entity-stats');
        if (stats && typeof stats.insertAdjacentHTML === 'function') {
          stats.insertAdjacentHTML('afterend', html);
        }
      }
    });
  }

  function installGalleryDecorator() {
    const gt = window.GalleryTimeline;
    if (!gt || typeof gt.loadGallery !== 'function' || gt._gtDecorated) return;
    const origLoad = gt.loadGallery;
    gt.loadGallery = async function (...args) {
      const res = await origLoad.apply(this, args);
      try {
        const resp = await fetch('/entities');
        if (resp && resp.ok) decorateGalleryCards(await resp.json());
      } catch (_) {
        /* ignore badge decoration failure */
      }
      return res;
    };
    gt._gtDecorated = true;
  }

  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('DOMContentLoaded', installGalleryDecorator);
  }

  window.GalleryGroundTruth = {
    loadGroundTruthPanel,
    buildGroundTruthPanelHtml,
    renderNegativesSectionHtml,
    deleteNegativeExemplar,
    decorateGalleryCards,
    refreshGallery,
  };
})();

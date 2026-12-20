(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  await sleep(120);
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const overflowX = document.documentElement.scrollWidth > vw + 1;
  const rectOf = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return null;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return null;
    return { sel, left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
  };
  const boxes = ['.header-left', '.nav-tabs-container', '.header-right'].map(rectOf).filter(Boolean);
  const overlaps = [];
  for (let i = 0; i < boxes.length; i += 1) {
    for (let j = i + 1; j < boxes.length; j += 1) {
      const a = boxes[i];
      const b = boxes[j];
      const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (overlapX > 1 && overlapY > 1) {
        overlaps.push({ a: a.sel, b: b.sel, overlapX: Number(overlapX.toFixed(1)), overlapY: Number(overlapY.toFixed(1)) });
      }
    }
  }
  const navRect = rectOf('.nav-tabs-container');
  const navWidthRatio = navRect ? Number((navRect.width / vw).toFixed(4)) : 0;
  const enrollBtn = document.getElementById('btn-open-enrollment');
  const enrollColor = enrollBtn ? getComputedStyle(enrollBtn).color : null;
  let disabledChecks = null;
  {
    document.querySelector('.nav-tab[data-tab="tab-videos"]')?.click();
    await sleep(160);
    const analyzeEl = document.getElementById('btn-video-analyze');
    const addEl = document.getElementById('btn-video-add-camera');
    if (window.VideoJobUI?.syncActiveJobUI) {
      window.VideoJobUI.syncActiveJobUI({ getAllActiveJobs: () => [], getActiveJob: () => null }, '');
    } else if (analyzeEl) {
      analyzeEl.disabled = true;
    }
    if (addEl) addEl.disabled = true;
    await sleep(250);
    const snap = (el) => {
      if (!el) return null;
      const cs = getComputedStyle(el);
      return { id: el.id, disabled: Boolean(el.disabled), cursor: cs.cursor, opacity: parseFloat(cs.opacity), pointerEvents: cs.pointerEvents };
    };
    disabledChecks = { analyze: snap(analyzeEl), addCamera: snap(addEl) };
  }
  return {
    viewport: `${vw}x${vh}`,
    overflowX,
    navWidth: navRect ? Number(navRect.width.toFixed(1)) : 0,
    navWidthRatio,
    headerBoxes: boxes,
    overlaps,
    enrollColor,
    disabledChecks,
  };
})()

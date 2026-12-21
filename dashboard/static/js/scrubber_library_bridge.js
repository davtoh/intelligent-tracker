/**
 * Intelligent Tracker - Scrubber Library Sidebar & Codec UI Bridge.
 *
 * Manages video recordings sidebar fetching, card selection/deletion bindings,
 * loaded title truncation, and codec notice synchronization for VideoScrubber.
 */

(function () {
  'use strict';

  let deferredVideoSelection = null;
  let deferredReportFilename = null;
  let activeBridgeFilename = null;
  const recordedAtByFile = new Map();

  function applyScrubberBaseEpoch(epochOrNull) {
    const store = window.ScrubberPlaybackState;
    if (!store?.setBaseEpoch) return;
    store.setBaseEpoch(epochOrNull);
    const vp = document.getElementById('scrubber-video-player');
    if (!vp) return;
    const hasDur = Number.isFinite(Number(vp.duration)) && Number(vp.duration) > 0;
    const fb = !hasDur && activeBridgeFilename ? store.getState?.(activeBridgeFilename) : null;
    store.updateTimelineUI?.(vp, null, document.getElementById('scrubber-time-display'), { fallbackState: fb, useFallbackOnly: !hasDur });
  }

  function isVideosTabActive() {
    const tabEl = document.getElementById('tab-videos');
    if (!tabEl) return true;
    return Boolean(tabEl.classList?.contains('active'));
  }

  function loadHeavyVideoData(filename) {
    if (!filename) return;
    window.VideoBatch?.restoreReportForFile(filename);
    window.ScrubberOverlay?.loadDetections(filename);
    refreshTimelineTicks(filename, document.getElementById('scrubber-video-player')?.duration);
  }

  function updateLoadedTitle(filename) {
    const titleEl = document.getElementById('scrubber-loaded-title');
    if (!titleEl) return;
    if (!filename) {
      titleEl.textContent = '📼 Video Playback Scrubber';
      titleEl.title = 'Video Playback Scrubber';
      window.TextTruncationManager?.clear?.(titleEl);
      return;
    }
    const fullTitle = 'Loaded: ' + filename;
    if (window.TextTruncationManager) {
      window.TextTruncationManager.apply(titleEl, {
        fullText: fullTitle,
        mode: 'middle',
        maxLength: 38,
        preserveExt: true,
        label: 'Loaded Video File',
        onlyIfOverflow: true,
      });
    } else {
      titleEl.textContent = fullTitle;
      titleEl.title = fullTitle;
    }
  }

  function handlePlayerError(videoPlayer, currentVideoFilename, reloadList) {
    const err = videoPlayer?.error;
    let msg = 'Browser error playing video recording.';
    if (err && typeof MediaError !== 'undefined' && err.code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) {
      msg = 'Codec not supported natively by browser (e.g. HEVC/H.265). Convert to standard H.264 MP4 for instant browser playback.';
    }
    window.VideoLibrary?.showCodecNotice(msg, currentVideoFilename, (fn, opts) => {
      window.VideoLibrary?.transcodeVideo(fn, () => reloadList(), opts);
    });
  }

  function syncLoadedVideoUI(filename, isWebCompatible, codec, options = {}, context = {}) {
    activeBridgeFilename = filename || null;
    applyScrubberBaseEpoch(options.startedAt ?? options.recordedAt ?? (filename ? (recordedAtByFile.get(filename) ?? null) : null));
    updateLoadedTitle(filename);
    if (context.btnAddAsCamera && window.AuthSession?.isAdmin?.() !== false && context.btnAddAsCamera.dataset?.rbacViewLocked !== '1' && !options.isRecording && !window.DvrLibraryBridge?.isActiveRecordingFile?.(filename)) context.btnAddAsCamera.disabled = false;
    window.VideoJobClient?.setCurrentViewedFilename(filename);
    window.VideoBatch?.setCurrentBatchFilename(filename);
    if (isVideosTabActive()) {
      deferredReportFilename = null;
      loadHeavyVideoData(filename);
    } else {
      deferredReportFilename = filename;
    }

    if (isWebCompatible === false) {
      window.VideoLibrary?.showCodecNotice(
        `This video is encoded with '${(codec || 'HEVC').toUpperCase()}' which may not play in standard browsers without conversion.`,
        filename,
        (fn, opts) => window.VideoLibrary?.transcodeVideo(fn, () => context.reloadList?.(), opts),
        options
      );
      const activeJob = window.VideoJobClient?.getActiveJob(filename);
      if (activeJob && activeJob.job_type === 'transcode') {
        const noticeBtn = document.querySelector(`.btn-notice-convert[data-filename="${CSS.escape(filename)}"]`);
        if (noticeBtn) {
          noticeBtn.disabled = true;
          noticeBtn.textContent = `⏳ ${(activeJob.progress || 0).toFixed(0)}%`;
        }
      }
    }
    window.VideoLibrary?.setActiveVideoCard?.(filename);
  }

  function bindCardSelectionEvents(videoFilesList, loadVideoIntoPlayer) {
    videoFilesList.querySelectorAll('.video-file-card').forEach(card => {
      card.addEventListener('click', (e) => {
        if (e.target.closest('button, a, input, .video-action-dropdown')) return;
        card.querySelector('.btn-select-video')?.click();
      });
      card.addEventListener('keydown', (e) => {
        if ((e.key === 'Enter' || e.key === ' ') && e.target === card) {
          e.preventDefault();
          card.querySelector('.btn-select-video')?.click();
        }
      });
    });

    videoFilesList.querySelectorAll('.btn-select-video').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        loadVideoIntoPlayer(
          btn.getAttribute('data-url'),
          btn.getAttribute('data-filename'),
          btn.getAttribute('data-web') === 'true',
          btn.getAttribute('data-codec'),
          { convertedFilename: btn.getAttribute('data-converted') || null, recordedAt: recordedAtByFile.get(btn.getAttribute('data-filename')) ?? null }
        );
      });
    });
  }

  function bindVideoCardActions(videoFilesList, { loadVideoIntoPlayer, reloadList }) {
    bindCardSelectionEvents(videoFilesList, loadVideoIntoPlayer);

    const onTranscodeDone = (data) => {
      reloadList();
      if (data?.output_filename) {
        loadVideoIntoPlayer(data.video_url, data.output_filename, true, 'h264');
      }
    };

    window.VideoLibrary?.bindPairedActionControls?.(videoFilesList, (fn, opts) => {
      window.VideoLibrary?.transcodeVideo(fn, onTranscodeDone, opts);
    });

    videoFilesList.querySelectorAll('.btn-transcode-video').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const fn = btn.getAttribute('data-filename');
        window.VideoLibrary?.transcodeVideo(fn, onTranscodeDone, { force: false });
      });
    });

    videoFilesList.querySelectorAll('.btn-del-video').forEach(btn => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const fn = btn.getAttribute('data-filename');
        if (confirm(`Delete recording file '${fn}'?`)) {
          await fetch(`/api/videos/${encodeURIComponent(fn)}`, { method: 'DELETE' });
          await reloadList();
        }
      });
    });
  }

  async function loadVideosList({ videoFilesList, getCurrentFilename, loadVideoIntoPlayer, reloadList, forceRefresh = false, skipAutoLoad = false }) {
    if (!videoFilesList) return [];
    try {
      const url = forceRefresh ? `/api/videos?t=${Date.now()}` : '/api/videos';
      const resp = await fetch(url);
      const files = await resp.json();

      if (!files || files.length === 0) {
        recordedAtByFile.clear();
        window.VideoLibrary?.registerVideos?.([]);
        videoFilesList.innerHTML = '<div class="empty-state">No uploaded recordings found. Upload an MP4 or MKV recording to scrub and analyze.</div>';
        return [];
      }

      const activeFilename = getCurrentFilename();
      recordedAtByFile.clear();
      files.forEach(f => { if (f?.filename && f.recorded_at != null) recordedAtByFile.set(f.filename, f.recorded_at); });
      window.VideoLibrary?.registerVideos?.(files);
      videoFilesList.innerHTML = files.map(file => window.VideoLibrary?.renderVideoFileCard(file, activeFilename) || '').join('');
      bindVideoCardActions(videoFilesList, { loadVideoIntoPlayer, reloadList });
      window.VideoLibrary?.setActiveVideoCard?.(activeFilename);
      window.VideoJobClient?.updateSidebarCards();

      if (!activeFilename && !skipAutoLoad && !pendingSeek && files.length > 0) {
        const preferred = files.find(f => f.web_compatible) || files[0];
        if (isVideosTabActive()) {
          deferredVideoSelection = null;
          loadVideoIntoPlayer(preferred.video_url, preferred.filename, preferred.web_compatible, preferred.codec, {
            convertedFilename: preferred.converted_filename,
            recordedAt: preferred.recorded_at ?? null,
          });
        } else {
          deferredVideoSelection = { preferred, loadVideoIntoPlayer };
        }
      }
      return files;
    } catch (e) {
      console.warn('Could not load videos list:', e);
      return [];
    }
  }

  let pendingSeek = null;
  let boundPlayerForSeek = null;

  const resolvePairedFilename = (fn) => { const p = window.VideoLibrary?.getPairedH264?.(fn); return typeof p === 'string' ? p : (p?.convertedFilename || null); };
  function hasPendingSeek(filename) {
    if (!pendingSeek) return false;
    if (!filename) return true;
    return pendingSeek.filename === filename || resolvePairedFilename(pendingSeek.filename) === filename;
  }
  function clearPendingSeek() { pendingSeek = null; }

  function isVideoMetadataReady(videoPlayer) {
    if (!videoPlayer) return false;
    const dur = Number(videoPlayer.duration);
    if (Number.isFinite(dur) && dur > 0) return true;
    return Number(videoPlayer.readyState) >= 1 && Number.isFinite(dur) && dur >= 0;
  }

  function performPausedSeek(videoPlayer, offsetSec, updateTimeline) {
    const dur = Number(videoPlayer.duration);
    const target = Number.isFinite(dur) && dur > 0
      ? Math.max(0, Math.min(dur, Number(offsetSec) || 0))
      : Math.max(0, Number(offsetSec) || 0);
    try { videoPlayer.pause?.(); } catch (_e) { /* ignore pause errors */ }
    const btnPlayPause = typeof document !== 'undefined' ? document.getElementById?.('scrubber-btn-play') : null;
    if (btnPlayPause) btnPlayPause.textContent = '▶ Play';
    videoPlayer.currentTime = target;
    updateTimeline?.(true);
    window.ScrubberOverlay?.render?.();
    return target;
  }

  async function refreshTimelineTicks(filename, durationSec) {
    if (!filename || !Number.isFinite(durationSec) || durationSec <= 0) return;
    if (!window.VideoTimelineLinks) return;
    try {
      const resp = await fetch(`/api/videos/${encodeURIComponent(filename)}/reports`);
      if (!resp.ok) return;
      const runs = await resp.json();
      const latestRun = Array.isArray(runs) ? runs[0] : runs;
      const report = latestRun?.report || latestRun;
      if (!report || typeof report !== 'object') return;
      if (activeBridgeFilename && activeBridgeFilename !== filename) return;
      if (latestRun?.started_at != null) applyScrubberBaseEpoch(latestRun.started_at);
      const events = window.VideoTimelineLinks.extractEventsFromReport(report);
      window.VideoTimelineLinks.renderTimelineTicks(events, durationSec);
    } catch (e) {
      console.debug('[ScrubberLibraryBridge] Timeline ticks unavailable:', e);
    }
  }

  function applyPendingSeek(videoPlayer, getCurrentFilename, updateTimeline) {
    if (!pendingSeek || !videoPlayer) return false;
    const current = getCurrentFilename?.();
    const paired = resolvePairedFilename(pendingSeek.filename);
    if (current && pendingSeek.filename !== current && paired !== current) return false;
    if (!isVideoMetadataReady(videoPlayer)) return false;
    const req = pendingSeek;
    pendingSeek = null;
    performPausedSeek(videoPlayer, req.offsetSec, updateTimeline);
    if (req.runId) window.ScrubberOverlay?.loadDetections?.(current || req.filename, req.runId);
    return true;
  }

  function bindSeekListeners(videoPlayer, getCurrentFilename, updateTimeline) {
    if (!videoPlayer || boundPlayerForSeek === videoPlayer) return;
    boundPlayerForSeek = videoPlayer;
    const onReady = () => {
      applyPendingSeek(videoPlayer, getCurrentFilename, updateTimeline);
      refreshTimelineTicks(getCurrentFilename?.(), videoPlayer.duration);
    };
    videoPlayer.addEventListener('loadedmetadata', onReady);
    videoPlayer.addEventListener('canplay', () => applyPendingSeek(videoPlayer, getCurrentFilename, updateTimeline));
    videoPlayer.addEventListener('seeked', () => {
      updateTimeline?.(true);
      window.ScrubberOverlay?.render?.();
    });
  }

  function handleSeekRequest(e, context = {}) {
    const rawFn = e?.detail?.filename;
    const fn = resolvePairedFilename(rawFn) || rawFn;
    const offsetSec = Math.max(0, Number(e?.detail?.offsetSec) || 0);
    const runId = e?.detail?.runId || '';
    if (!fn) return false;
    const { getCurrentFilename, videoPlayer, loadVideoIntoPlayer, updateTimeline } = context;
    bindSeekListeners(videoPlayer, getCurrentFilename, updateTimeline);
    const current = getCurrentFilename?.();
    const isSameVideo = Boolean(current && (current === fn || current === rawFn));
    if (isSameVideo && isVideoMetadataReady(videoPlayer)) {
      pendingSeek = null;
      performPausedSeek(videoPlayer, offsetSec, updateTimeline);
      if (runId) window.ScrubberOverlay?.loadDetections?.(current, runId);
      return true;
    }
    pendingSeek = { filename: fn, offsetSec, runId };
    if (isSameVideo) return true;
    const cardBtn = document.querySelector(`.video-file-card[data-file="${CSS.escape(fn)}"] .btn-select-video`)
      || (rawFn && rawFn !== fn ? document.querySelector(`.video-file-card[data-file="${CSS.escape(rawFn)}"] .btn-select-video`) : null);
    if (cardBtn) cardBtn.click();
    else if (typeof loadVideoIntoPlayer === 'function') loadVideoIntoPlayer(`/videos/${encodeURIComponent(fn)}`, fn, true, 'h264');
    return true;
  }

  function flushDeferredVideoLoad() {
    if (!isVideosTabActive()) return false;
    if (deferredVideoSelection) {
      const { preferred, loadVideoIntoPlayer } = deferredVideoSelection;
      deferredVideoSelection = null;
      loadVideoIntoPlayer(preferred.video_url, preferred.filename, preferred.web_compatible, preferred.codec, {
        convertedFilename: preferred.converted_filename, recordedAt: preferred.recorded_at ?? null,
      });
      return true;
    }
    if (deferredReportFilename) {
      const fn = deferredReportFilename;
      deferredReportFilename = null;
      loadHeavyVideoData(fn);
      return true;
    }
    return false;
  }

  window.addEventListener?.('tab-changed', (e) => {
    if (e?.detail?.activeTab === 'tab-videos') flushDeferredVideoLoad();
  });

  window.ScrubberLibraryBridge = {
    updateLoadedTitle, handlePlayerError, syncLoadedVideoUI,
    bindVideoCardActions, loadVideosList, refreshTimelineTicks,
    applyPendingSeek, handleSeekRequest, hasPendingSeek, clearPendingSeek,
    isVideosTabActive, flushDeferredVideoLoad,
  };
})();


/**
 * Intelligent Tracker - Video Library Recording Refresh Helper
 * Extracted sibling of video_library.js (keeps video_library.js under budget).
 * Refreshes #videos recording status, active transcode jobs, and cache-busted
 * video player source when a live recording completes (OBS-064).
 */
(function () {
  function buildCacheBustedUrl(url, token = Date.now()) {
    if (!url) return '';
    const clean = String(url).replace(/([?&])_r=\d+/g, '$1').replace(/[?&]$/, '');
    const sep = clean.includes('?') ? '&' : '?';
    return `${clean}${sep}_r=${token}`;
  }

  function matchesTargetFilename(currentFn, targetFn, convertedFn) {
    if (!currentFn) return false;
    if (targetFn && currentFn === targetFn) return true;
    if (convertedFn && currentFn === convertedFn) return true;
    return false;
  }

  async function refreshLibraryAndPlayer(detail = {}) {
    const targetFn = detail?.filename || '';
    const convertedFn = detail?.convertedFilename || '';
    window.NavTabsManager?.clearFetchDedupCache?.();
    const files = await window.VideoScrubber?.loadVideosList?.({ forceRefresh: true });
    window.VideoJobClient?.refreshActiveJobs?.();

    const currentFn = window.VideoScrubber?.getCurrentFilename?.() || '';
    const player = window.VideoScrubber?.getVideoPlayer?.() || document.getElementById('scrubber-video-player');
    const shouldReloadPlayer = matchesTargetFilename(currentFn, targetFn, convertedFn)
      || Boolean(player?.error && currentFn);
    if (!shouldReloadPlayer) return { refreshed: true, reloadedPlayer: false };

    const list = Array.isArray(files) ? files : [];
    const matched = list.find((f) => f && (f.filename === currentFn || f.filename === targetFn || f.converted_filename === currentFn));
    const reloadFn = matched?.converted_filename && !matched.web_compatible
      ? matched.converted_filename
      : (matched?.filename || targetFn || currentFn);
    const baseUrl = matched?.converted_filename && !matched.web_compatible
      ? `/videos/${encodeURIComponent(matched.converted_filename)}`
      : (matched?.video_url || `/videos/${encodeURIComponent(reloadFn)}`);
    const isWebCompat = matched
      ? Boolean(matched.web_compatible || matched.converted_filename)
      : true;
    const codec = matched?.converted_filename && !matched.web_compatible
      ? 'h264'
      : (matched?.codec || 'h264');

    window.VideoLibrary?.hideCodecNotice?.();
    window.VideoScrubber?.loadVideoIntoPlayer?.(
      buildCacheBustedUrl(baseUrl),
      reloadFn,
      isWebCompat,
      codec,
      { convertedFilename: matched?.converted_filename || convertedFn, forceReload: true }
    );
    return { refreshed: true, reloadedPlayer: true, filename: reloadFn };
  }

  function handleRecordingCompleted(detail = {}) {
    return refreshLibraryAndPlayer(detail);
  }

  window.addEventListener?.('video-recording-completed', (e) => {
    handleRecordingCompleted(e?.detail || {});
  });

  window.VideoLibraryRefresh = {
    buildCacheBustedUrl,
    refreshLibraryAndPlayer,
    handleRecordingCompleted,
  };
})();

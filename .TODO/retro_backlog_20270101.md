# Retrospective Actionable Backlog (2027-01-01)

Slug: `retro_backlog_20270101` | Source: `2027-01-01` retrospective (`learning_proposal.md`), triaged from `compile-pending` (131 items -> actionable product/defect items only; hygiene/drift excluded).

## Milestone 1: Active Bugs, Traces & Defects

- [ ] **dashboard/static/js/live_player.js**: Fix `OBS-183` — hide `#live-dvr-scrubber-bar` in `/#live` when the selected source is neither recording nor a Video Studio clip
- [ ] **intelligent_tracker/video/_dvr_ffmpeg_helpers.py**: Fix `TRC-033` — guard atomic rename of `index.m3u8.tmp` to `index.m3u8` (line ~238) against missing temp file during teardown/races
- [ ] **intelligent_tracker/video/capture_helpers.py**: Verify whether active RTSP/USB probe traces (`TRC-038`, `TRC-039`, `TRC-040`, `TRC-041`, `TRC-042`) still reproduce after `session10` rebind and resolve stale ones in `.diagnostics/trace_catalog.json`
- [ ] **tests/test_step1_reid_sightings_and_locks.py**: Audit `DEFECT-002` (`GalleryMatcher.gallery_matrix` at line 112) — fix or dismiss as false positive via `diagnose.py`
- [ ] **intelligent_tracker/discovery/vendor_beacons.py**: Dismiss `DEFECT-015` (`ThreadPoolExecutor.submit(**kwargs)` false positive at line 312) via `diagnose.py dismiss-defect`

Verifier: `python -m unittest tests.test_step1_reid_sightings_and_locks`

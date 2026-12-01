# Session 3 Regressions, Overlays, Hardware Discovery & DVR Master Roadmap

> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 01–23`, Layers 1–5) & `docs/architecture/CURRENT_ARCHITECTURE.md` (branch `feature/debug-session-3-applications`, `HEAD` `71797f7`, `49` Session 3 HUD observations: `45` product `OBS-034`, `OBS-049`–`050`, `OBS-055`–`096` + `4` DevTools HUD `OBS-051`–`054`, plus `3` active traces `TRC-015`, `TRC-017`, `TRC-018`).
> **Cross-Machine Handoff Note**: This Master Roadmap is self-contained for pickup on macOS (Claude AI), where gitignored `.diagnostics/observations.jsonl` is unavailable. All `45` product observations, `3` active traces, and live-captured Windows DirectShow/PnP hardware evidence are embedded below. When fixes merge back to the Windows host, run `diagnose.py observations resolve --id OBS-XXX --resolution "..." --commit <sha>` for each verified observation.
> **How to use this document**: Execute one Step at a time via child plans linked in `.frontier/` (`--parent session3_regressions_overlays_hardware_and_dvr_master_roadmap --milestone <N>`). Only Step 1 is expanded into a child plan upfront; Steps 2–5 remain *Deferred to Next Turn / Milestone* until Step `N-1` passes its Review Gate. Every Step enforces modularity budgets (`<= 350L` soft / `< 500L` hard, `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`) and a mandatory **Review Gate**.
> **Separated Skills & Tooling Plans**: `OBS-051`–`OBS-054` target the `system-diagnostics` DevTools HUD overlay and are tracked in `<skills_root>/.TODO/debug_hud_ux_refinements_backlog.md`. Trace/brief tooling fixes (`brief_sections.py`, `trace_recorder.py`, and app diagnostic bridge follow-up) are tracked in `<skills_root>/.TODO/diagnostics_trace_and_brief_hardening_plan.md`.

---

## Step 1: P0 Regressions, Cross-Tab Studio<->Live Leaks & Deep-Link Seeking *(Active)*
- [ ] **Child Plan**: `.TODO/step_1_p0_regressions_studio_leaks_and_seek.md` (`--parent session3_regressions_overlays_hardware_and_dvr_master_roadmap --milestone 1`).
- [ ] **Goal**: Restore `#review` thumbnail previews (`OBS-071` regressed after `2d12060cf67026f689cabe66c39f07cdd8109b66`), `#gallery` newly enrolled ROI avatars (`OBS-095`), and `#timeline` sighting ROI crops (`OBS-058`); isolate `#studio` and `#live` channels, overlays, and recording dropdown state (`OBS-061`, `OBS-066`, `OBS-092`, `OBS-093`); and restore Clip/hop `media_offset_sec` seeking, `#timeline` filter retention across tab navigation, Processing Analytics toast target routing, and live recording reload in `#videos` (`OBS-059`, `OBS-060`, `OBS-064`, `OBS-067`, `OBS-072`, `OBS-096`).
- [ ] **Verifier**:
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" audit --path dashboard/static/review_and_rsac.js dashboard/static/js/universal_enrollment.js dashboard/static/js/gallery_timeline.js dashboard/static/studio.js dashboard/static/js/studio_media.js dashboard/static/js/studio_canvas.js dashboard/static/js/active_source_context.js dashboard/static/js/source_ref.js dashboard/static/js/scrubber_overlay.js dashboard/static/js/journey_view.js --max-lines 350 --max-fn-lines 40`
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" tests tests/test_step1_session3_regressions.py tests/test_step1_session3_studio_isolation.py tests/test_step1_session3_seek_and_routing.py`
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run deep_link_navigation_probe`
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run sightings_provenance_probe`
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run reversible_review_and_minimap_probe`
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run video_studio_contract_probe`
  - [ ] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" surface --verify --strict`
- [ ] **Review Gate**: Fresh reviewer inspects diff, modularity audit (`video_library.js` not expanded beyond baseline; touched JS modules `<= 350L`), and tests/probes before marking Step 1 complete and planning Step 2.

---

## Step 2: `#live` Overlays, Pause Feed, BEV/Box Alignment & UI Polish *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**: Remove the opaque Pause Feed cover and freeze overlays cleanly for ROI tagging (`OBS-086`), hide all overlay layers uniformly when `Canvas Boxes` is toggled off (`OBS-087`), hide Burned-only toggles (`Heatmap`, `Top HUD`) when in Canvas mode (`OBS-089`, `OBS-088`, `OBS-055`), verify/fix `De-clutter` (`OBS-085`), resolve static live/studio BEV coordinates for real objects (`OBS-056`) and burned-vs-canvas box misalignment on recorded MP4s (`OBS-057`), stabilize `#connection-status-pill` truncation popovers (`OBS-094`), fix long video title dialog overflow (`OBS-050`), add confirm/revert guards on destructive deletes (`OBS-091`), evaluate Record/Stop button merge (`OBS-083`), and optionally add `#studio` Canvas HUD label placement (`OBS-090`).
- [ ] **Target Scope**: `dashboard/static/interactive_canvas.js`, `dashboard/static/js/overlay_control_bar.js`, `dashboard/static/js/live_player.js`, `dashboard/static/js/scrubber_overlay.js`, `dashboard/static/js/world_minimap.js`, `dashboard/static/js/text_truncation.js`, `dashboard/static/js/telemetry.js`, `dashboard/static/studio.js`, `dashboard/services/stream_telemetry.py`, `dashboard/services/stream_recording.py`, `dashboard/static/css/*.css`.
- [ ] **Embedded SPIKE-1 Spec (`OBS-056`, `OBS-057` — Coordinate & PTS Alignment)**:
  - *Single Riskiest Assumption*: Recorded canvas misalignment (`OBS-057`) stems from either frame-rate/PTS drift vs `media_offset_sec`, letterbox/aspect scaling mismatch, or capture-vs-inference resolution mismatch; static BEV (`OBS-056`) stems from live telemetry failing to project/push calibrated world `(x, y)` coordinates per frame for non-synthetic detections.
  - *Metric & Thresholds*: Pixel delta `<= 2px` between burned and canvas boxes across a 10-frame synthetic recorded MP4; BEV world-coordinate update rate `>= 5 Hz` for moving live detections.
  - *Decision Rule*: Measure via a scratch probe in `.frontier/scratch/` before editing projection/overlay code; fix at the SSOT coordinate/PTS layer rather than patching JS pixel offsets.
- [ ] **Verifier**: `diagnose.py tests tests/test_step2_overlays_bev_and_alignment.py` + `diagnose.py probe run reversible_review_and_minimap_probe` + `diagnose.py surface --verify --strict`.

---

## Step 3: Windows Hardware Camera Discovery, Runtime Contention & Active Trace Hardening *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**: Fix Windows camera index/label off-by-one mismatch & virtual camera filtering (`OBS-079`–`082`) using the verified Windows hardware capture below, profile and eliminate `--local --debug --debug-observations` terminal slowdown & constant AI Lag (`OBS-049`), and resolve active runtime traces `TRC-015` (`async_inference_worker.py:101`), `TRC-017` (`stream_pool_coordinator.py:93`), and `TRC-018` (`WinError 32` DB lock during temp cleanup).
- [ ] **Target Scope**: `intelligent_tracker/camera_device_enum.py`, `intelligent_tracker/camera_device.py`, `intelligent_tracker/camera_resolver.py`, `dashboard/services/camera_diagnostics.py`, `dashboard/services/async_inference_worker.py`, `dashboard/services/stream_pool_coordinator.py`, `intelligent_tracker/database.py`, `dashboard/app.py`.
- [ ] **Embedded Empirical Windows Hardware Evidence (Captured Live on Windows Host with Physical Camera Connected)**:
  - `Win32_PnPEntity` physical camera inventory: `USB2.0 UVC PC Camera` (`USB/VID_05E3&PID_0510&MI_00`, status `OK`).
  - `ffmpeg -hide_banner -list_devices true -f dshow -i dummy` (DirectShow order matching `cv2.CAP_DSHOW`):
    - Index `0`: `"USB2.0 UVC PC Camera"` (`@device_pnp_...usb#vid_05e3&pid_0510...`, physical UVC)
    - Index `1`: `"OBS Virtual Camera"` (`@device_sw_{860BB310-5D01-11D0-BD3B-00A0C911CE86}...`, virtual software)
    - Index `2`: `"GoPro Webcam"` (`@device_sw_{860BB310-5D01-11D0-BD3B-00A0C911CE86}...`, virtual software)
  - **Verified Root Cause (`OBS-079`–`082`)**: `get_windows_device_names()` in `intelligent_tracker/camera_device_enum.py:14-37` reads only `HKCR/CLSID/{860BB310-5D01-11D0-BD3B-00A0C911CE86}/Instance`, returning `["OBS Virtual Camera", "GoPro Webcam"]` and omitting `@device_pnp_` UVC cameras. `CameraDeviceHandler.get_friendly_name(index)` (`camera_device.py:180-185`) indexes that 2-item list by OpenCV index `0..2`, shifting every label by 1 (`0` -> `"OBS Virtual Camera"` `is_virtual=True`, `1` -> `"GoPro Webcam"` `is_virtual=False`, `2` -> `"USB Camera 2"` `is_virtual=False`). Moreover `is_virtual_device()` (`camera_device.py:188-192`) omits `"gopro webcam"` and ignores `@device_sw_` vs `@device_pnp_` moniker type, while testing index `0` while `usb_0` holds the device returns `NO_FRAMES_RECORDED`.
- [ ] **Embedded SPIKE-2 Spec (`OBS-079`–`082` — Cross-Platform Device Identity)**:
  - *Riskiest Assumption*: Pure registry CLSID enumeration misses UVC PnP devices on Windows; we need a fast (< 1.5s) Windows enumerator returning `(index, name, device_path, is_virtual)` with `AVFoundation` / `V4L2` parity on macOS/Linux.
  - *Metric & Decision Rule*: Prototype DirectShow `ICreateDevEnum` (or bounded `ffmpeg -f dshow` / PowerShell fallback) and verify against mocked Windows DirectShow fixtures on macOS so `index 0 == USB2.0 UVC PC Camera (is_virtual=False)` and virtual cams are flagged `is_virtual=True`. Perform final Windows hardware smoke test on return.
- [ ] **Embedded SPIKE-3 Spec (`OBS-049` — Debug Contention & Constant AI Lag)**:
  - *Riskiest Assumption*: `--local --debug --debug-observations` triggers either stdout/logging lock contention, high-frequency polling/WS serialization overhead, or unintended re-inference on video-backed `#live` streams bypassing `CachedReplayProvider`.
  - *Metric & Thresholds*: Event-loop stall `< 50ms`, zero terminal input lag, zero constant AI lag on cached/synthetic streams, bounded log output rate.
  - *Decision Rule*: Profile CPU, thread states, and HTTP/WS cadence in a scratch harness before changing scheduler or logger parameters.
- [ ] **Verifier**: `diagnose.py tests tests/test_step3_hardware_discovery_and_traces.py` + `diagnose.py probe run camera_hardware` (mocked fixture tests on macOS; live Windows verify on return).

---

## Step 4: Alert Promotion Rules Dialog, Review<->Gallery Coupling & Journey/Transcript Exports *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**: Deliver a dedicated **Alert Promotion Rules Configuration Dialog** (rules for event type, zone, and entity determining what promotes to Security Alerts + unread badge + `INFO`/`WARNING`/`CRITICAL` severity — `OBS-034`, `OBS-075`, `OBS-076`), remove/fix `#studio` provenance links on `#review` (`OBS-078`), couple `#review` confirm/dismiss decisions with `#gallery` ground-truth entity versions & negative exemplars (`OBS-077`), fix missing `P1` alerts & `P2` `"General Area"` dwellings in `#journey` (`OBS-068`), add `#journey` pagination + date/time-range filtering (`OBS-069`), upgrade Journey MP4 export to use padded source video cuts (`OBS-070`), and add unified export dialogs (`CSV`, `JSON`, `.srt`/`.vtt` transcripts) in `#journey` and `#alerts` (`OBS-073`, `OBS-074`).
- [ ] **Target Scope**: `dashboard/static/js/alerts_view.js`, `dashboard/static/js/alerts_admin.js`, `dashboard/static/partials/tabs/alerts.html`, `dashboard/routers/events_admin.py`, `dashboard/services/alert_promotion_service.py`, `dashboard/static/review_and_rsac.js`, `dashboard/services/reversible_review_service.py`, `dashboard/static/js/journey_view.js`, `dashboard/services/journey_export_service.py`, `dashboard/routers/analytics.py`.
- [ ] **Verifier**: `diagnose.py tests tests/test_step4_alerts_rules_review_journey.py` + `diagnose.py probe run alerts_store_probe` + `diagnose.py surface --verify --strict`.

---

## Step 5: Frontier Architecture — Rolling DVR Timeshift & Centralized Admin RBAC *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**: Implement a storage-capped rolling ring-buffered video format enabling instant `#videos` playback and live-edge past scrubbing via `#scrubber-timeline-slider` for both live recordings and video-backed `#live` cameras (`OBS-084`, `OBS-063`, `OBS-062`), plus a centralized YAML-backed Admin Configuration UI with `VIEW`/`ADMIN` RBAC and a local CLI super-user flag aligned with `documentation/enterprise_hub_integration.rst` (`OBS-065`).
- [ ] **Embedded SPIKE-4 Spec (`OBS-084`, `OBS-062`, `OBS-063` — Rolling DVR Format)**:
  - *Riskiest Assumption*: Single-file MP4 recording blocks playback/seeking until `moov` atom finalization, whereas fragmented MP4 (`fMP4`) / HLS CMAF ring segments (`hls_flags delete_segments`) allow concurrent playback, instant scrubbing, and bounded disk eviction without Windows/macOS file locks.
  - *Metric & Thresholds*: Time-to-first-frame `< 1.5s`, past-scrub latency `< 500ms`, zero `PermissionError`/corrupt segments during oldest-segment eviction, disk usage strictly `<= configured_cap_mb`.
  - *Decision Rule*: Benchmark fMP4/CMAF ring vs `<video>`/MSE/HLS.js in a scratch prototype before writing production DVR controllers.
- [ ] **Embedded Design Gate (`OBS-065`)**: Author `ADR-24` in `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` defining config schema, `VIEW`/`ADMIN` tokens, and `enterprise_hub_integration.rst` contract before scaffolding auth middleware.
- [ ] **Verifier**: `diagnose.py tests tests/test_step5_dvr_timeshift_and_rbac.py` + `diagnose.py probe run video_studio_contract_probe` + `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`.

---

## Portable Observation & Trace Reference Table (45 Product OBS + 3 Traces)

| ID | Kind | Page | Selector | Symptom / Requirement (Sanitized) | Step | Windows Sync |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `OBS-034` | idea | `/#alerts` | `-` | Configurable filter/severity rules (e.g., `zone_exit` -> Security Alert). | Step 4 | Pending |
| `OBS-049` | note | `/#live` | `#stream-lag-badge` | Running `dashboard.server --local --debug --debug-observations` causes host terminal paste/typing lag and constant AI lag (even on synthetic/video-backed `#live` sources). | Step 3 | Pending |
| `OBS-050` | note | `/#videos` | `p:nth-of-type(1) > span` | Long video names overflow the dialog bounds. | Step 2 | Pending |
| `OBS-055` | error | `/#live` | `label.overlay-toggle-chip:nth-of-type(7)` | Toggling `Heatmap` shows nothing in Canvas Boxes mode. | Step 2 | Pending |
| `OBS-056` | error | `/#live` | `label.overlay-toggle-chip:nth-of-type(8)` | BEV Minimap shows real detected objects (e.g. `Car`) at a static position in `#live` and fails in `#studio` (only synthetic `P1`/`P2` move in `#studio`). | Step 2 | Pending |
| `OBS-057` | error | `/#videos` | `#scrubber-overlay-canvas` | Recorded live MP4 with HUD enabled shows both Canvas boxes and Burned boxes, but Canvas boxes do not align with Burned boxes. | Step 2 | Pending |
| `OBS-058` | error | `/#timeline` | `div.timeline-node:nth-of-type(26) > div.glass-panel.timeline-card:nth-of-type(2)` | Some timeline entries lack images and others show identical `#gallery` entity avatars instead of actual sighting ROIs. | Step 1 | Pending |
| `OBS-059` | error | `/#timeline` | `div.timeline-node:nth-of-type(41) ... button.btn.btn-xs:nth-of-type(1)` | Timeline `Clip` button opens the target video in `#videos` but does not seek/pause at the sighting timestamp. | Step 1 | Pending |
| `OBS-060` | error | `/#timeline` | `-` | Switching to another tab and returning to `#timeline` clears the active search/filters. | Step 1 | Pending |
| `OBS-061` | note | `/#live` | `#interactive-canvas` | `#live` BEV/zone overlay is polluted by the channel selected in `#studio` instead of the active `#live` camera. | Step 1 | Pending |
| `OBS-062` | idea | `/#live` | `#btn-video-add-camera` | Videos added from `#videos` to `#live` should expose a timeline scrubber integrated with live-recorded playback. | Step 5 | Pending |
| `OBS-063` | idea | `/#live` | `#btn-record-start` | Live camera recordings should expose `#scrubber-timeline-slider` to scrub past recorded frames vs the live edge. | Step 5 | Pending |
| `OBS-064` | error | `/#videos` | `div.video-file-card... > div.video-filesize > span` | Recording `#live` shows `UNKNOWN` unplayable card in `#videos`; even after stopping recording, clicking `Load` fails until loading another video first and reloading. | Step 1 | Pending |
| `OBS-065` | idea | `/#live` | `-` | Centralized YAML-backed Admin Configuration page/dialog with `VIEW`/`ADMIN` RBAC + CLI super-user flag integrated with `documentation/enterprise_hub_integration.rst`. | Step 5 | Pending |
| `OBS-066` | error | `/#studio` | `#studio-drawing-canvas` | `#studio` displays canvas boxes unrelated to the selected channel that do not track the `#live` feed. | Step 1 | Pending |
| `OBS-067` | error | `/#journey` | `div.hop-meta:nth-of-type(2) > button.btn.btn-xs:nth-of-type(1)` | `#journey` `Clip` links open `#videos` without seeking to the reported hop time. | Step 1 | Pending |
| `OBS-068` | note | `/#journey` | `div.journey-summary-card.glass-panel:nth-of-type(1)` | `P1` shows many Security Alerts in `#alerts` but only 1 entry in `#journey`; `P2` reports `"General Area"` dwellings despite no zone/line entry. | Step 4 | Pending |
| `OBS-069` | idea | `/#journey` | `-` | Add pagination and date/time-range filters to `#journey` for bounded journey queries. | Step 4 | Pending |
| `OBS-070` | idea | `/#journey` | `#btn-journey-export` | Upgrade `Export Journey MP4` to render padded source video cuts around each hop rather than static ROI frames. | Step 4 | Pending |
| `OBS-071` | error | `/#review` | `div.glass-panel.review-card:nth-of-type(1) ... img.review-thumb` | Image previews broke in `#review` after commit `2d12060cf67026f689cabe66c39f07cdd8109b66`; add regression tests. | Step 1 | Pending |
| `OBS-072` | error | `/#journey` | `div.hop-card.glass-panel:nth-of-type(1) ... button.btn.btn-xs:nth-of-type(2)` | Journey hop link opens `#videos` without seeking to the track timestamp. | Step 1 | Pending |
| `OBS-073` | idea | `/#journey` | `#btn-journey-export` | Export journeys as time-coded video transcripts (`.srt` / `.vtt` compatible, reusable for Journey MP4 captions). | Step 4 | Pending |
| `OBS-074` | idea | `/#alerts` | `#btn-alerts-export-csv` | Single export dialog in `#alerts` supporting `CSV`, `JSON`, and `.srt`/`.vtt` overlay transcripts. | Step 4 | Pending |
| `OBS-075` | idea | `/#alerts` | `#alerts-filter-severity` | Dedicated Alert Config dialog defining *when* events trigger a Security Alert & increment the unread badge (not just a view filter). | Step 4 | Pending |
| `OBS-076` | idea | `/#alerts` | `#alerts-filter-severity` | Configure rule severity (`INFO`/`WARNING`/`CRITICAL`) per event type (e.g. `tripwire_cross`) and per entity. | Step 4 | Pending |
| `OBS-077` | idea | `/#gallery` | `div.modal-backdrop:nth-of-type(3) > div.modal-card.glass-panel` | Couple `#review` Confirm/Dismiss actions with `#gallery` entity ground-truth versions and negative exemplars. | Step 4 | Pending |
| `OBS-078` | idea | `/#review` | `div.glass-panel.review-card:nth-of-type(1) ... button.btn.btn-xs:nth-of-type(2)` | Audit/remove `#studio` provenance links on `#review` candidates since entity IDs originate in `#live` or `#videos`. | Step 4 | Pending |
| `OBS-079` | note | `/#live` | `-` | Scanning devices with physical camera unplugged lists `OBS Virtual Camera` and `GoPro Webcam` as USB hardware. | Step 3 | Pending |
| `OBS-080` | note | `/#live` | `#btn-quick-real-cam` | With physical camera connected, `"USB Camera 2"` is actually `GoPro Webcam`, and `Real Cam` + test selects `OBS Virtual Camera`. | Step 3 | Pending |
| `OBS-081` | note | `/#live` | `#cam-source-input` | Testing `"OBS Virtual Camera"` reports `NO_FRAMES_RECORDED` because index `0` is held by configured `usb_0` (physical cam). | Step 3 | Pending |
| `OBS-082` | note | `/#live` | `-` | Device scan after renaming `usb_0` swaps labels across `USB Camera 2`, `GoPro Webcam`, and `OBS Virtual Camera`. | Step 3 | Pending |
| `OBS-083` | idea | `/#live` | `#btn-record-start` | Evaluate merging Start/Stop Recording buttons into one stateful toggle if layout clarity improves. | Step 2 | Pending |
| `OBS-084` | idea | `/#videos` | `-` | Storage-bounded rolling video format allowing instant `#videos` playback and live past-scrubbing with oldest-frame eviction. | Step 5 | Pending |
| `OBS-085` | note | `/#live` | `label.overlay-toggle-chip:nth-of-type(10)` | `De-clutter` toggle shows no visible effect on `#live` overlays. | Step 2 | Pending |
| `OBS-086` | error | `/#live` | `#btn-stream-pause-play` | `Pause Feed` places an opaque `"Live Stream Paused"` cover over the frame while overlays keep updating behind it, blocking ROI drawing. | Step 2 | Pending |
| `OBS-087` | error | `/#live` | `#btn-live-annotation-mode` | Toggling `Canvas Boxes` off hides bounding boxes but leaves Zones, BEV Minimap, and Tripwires visible. | Step 2 | Pending |
| `OBS-088` | note | `/#live` | `label.overlay-toggle-chip:nth-of-type(7)` | `Heatmap` toggle only affects Burned Boxes mode, appearing broken in Canvas mode. | Step 2 | Pending |
| `OBS-089` | error | `/#live` | `#btn-live-annotation-mode` | Hide Burned-only options (`Heatmap`, `Top HUD`) when `Canvas Boxes` mode is active. | Step 2 | Pending |
| `OBS-090` | idea | `/#studio` | `-` | Add a `#studio` tool to position `Top HUD` overlay placement for `Canvas Boxes` mode. | Step 2 | Pending |
| `OBS-091` | idea | `/#videos` | `#btn-delete-report-run` | Require confirmation dialog or Undo/Revert for destructive registry/report-run clear and delete actions. | Step 2 | Pending |
| `OBS-092` | error | `/#studio` | `#studio-camera-select` | `#studio` channel dropdown exposes recording sources that show broken `#studio-live-img-empty-state` until tab-switching swaps in `#studio-video-player`. | Step 1 | Pending |
| `OBS-093` | error | `/#studio` | `div.studio-overlay-bar:nth-of-type(2) ... button.overlay-feature-pill:nth-of-type(1)` | `#studio` renders paused `#videos` boxes regardless of selected channel and shows entity pills (`BBoxes`, `IDs`, `Dwell`, `Velocity`) instead of `Zones`, `Tripwires`, `BEV`, `HUD`. | Step 1 | Pending |
| `OBS-094` | error | `/#live` | `#connection-status-pill` | `text-truncation-popover` triggers inconsistently across camera names on `#connection-status-pill`. | Step 1/2 (M2) | Pending |
| `OBS-095` | note | `/#gallery` | `div.glass-panel.entity-card:nth-of-type(6) ... img.entity-avatar` | Newly created entity `"Taxi"` card lacks selected ROI image even after reload. | Step 1 | Pending |
| `OBS-096` | note | `/#videos` | `div.glass-panel:nth-of-type(18) > button.btn.btn-xs` | Clicking `"View"` on Processing Analytics notification opens the first video in the list instead of the notified job's video. | Step 1 | Pending |
| `TRC-015` | trace | backend | `dashboard/services/async_inference_worker.py:101` | `AttributeError: 'NoneType' object has no attribute 'inference_frame_seq'` (`3x`). | Step 3 | Active |
| `TRC-017` | trace | backend | `dashboard/services/stream_pool_coordinator.py:93` | `AttributeError: 'list' object has no attribute 'get'` (`1x`). | Step 3 | Active |
| `TRC-018` | trace | backend | `intelligent_tracker/database.py` (temp cleanup) | Windows `PermissionError [WinError 32]` locking `tracker.db` during `TemporaryDirectory` teardown (`1x`). | Step 3 | Active |

*(Note: `OBS-094` is tracked in Step 2 UI polish; all 45 product observations + 3 active traces map 1:1 to Steps 1–5 above.)*

---

## Scenario Combinations Matrix (Master Coverage)

| Scenario | Trigger | Expected Outcome | Step / Verifier |
| :--- | :--- | :--- | :--- |
| **Image & ROI Preview Integrity** | Open `#review`, enroll `"Taxi"` via ROI in `#gallery`, inspect `#timeline` cards | `#review` thumbs load cleanly; `"Taxi"` retains cropped avatar after reload; `#timeline` shows sighting crop or documented fallback | Step 1 (`test_step1_session3_regressions.py`) |
| **`#studio` <-> `#live` Isolation** | Load video in `#videos`, switch to `#studio`, change channel, return to `#live` | `#studio` hides entity pills & paused `#videos` boxes, filters invalid recordings, and never alters `#live` BEV/zones | Step 1 (`test_step1_session3_studio_isolation.py`) |
| **Deep-Link Seek, Timeline Filter & Live Reload** | Click Clip/hop in `#timeline`/`#journey`, return to `#timeline`, stop live recording, click Analytics toast `"View"` | `#videos` seeks & pauses at `media_offset_sec`; `#timeline` keeps search across tab switches; `#videos` refreshes stopped recording; toast opens exact target video | Step 1 (`test_step1_session3_seek_and_routing.py`) |
| **Live Pause, Layer Toggle & BEV Alignment** | Pause `#live` feed, toggle `Canvas Boxes` / `Heatmap`, play recorded HUD MP4 | Frozen frame stays unobstructed for ROI; Burned-only pills hidden in Canvas mode; canvas boxes match burned boxes (`<= 2px`) & BEV updates live | Step 2 (`test_step2_overlays_bev_and_alignment.py`) |
| **Windows DirectShow Camera Order & Debug Load** | Connect `USB2.0 UVC PC Camera` with `OBS` + `GoPro` installed; run `--debug-observations` | Index `0` resolves to `USB2.0 UVC PC Camera` (`is_virtual=False`); virtual drivers excluded from `Real Cam`; terminal/AI loop stays responsive | Step 3 (`test_step3_hardware_discovery_and_traces.py`) |
| **Alert Promotion Rules, Review Coupling & `.srt`/`.vtt`** | Configure `tripwire_cross` -> `CRITICAL`, confirm/dismiss in `#review`, export `#journey` | Only promoted rules raise Security Alerts/badge; `#review` updates Gallery versions/negatives; `#journey` exports padded cuts & `.srt`/`.vtt` | Step 4 (`test_step4_alerts_rules_review_journey.py`) |
| **Rolling DVR Scrub & Admin RBAC** | Start live recording, scrub past on `#live`, log in as `VIEW` vs `ADMIN` | Instant `#videos` playback + live-edge past scrub within disk cap; `VIEW` blocked from admin config/wipe mutations | Step 5 (`test_step5_dvr_timeshift_and_rbac.py`) |

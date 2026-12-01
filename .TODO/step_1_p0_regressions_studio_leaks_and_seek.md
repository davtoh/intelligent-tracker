# Step 1: P0 Regressions, Cross-Tab Studio<->Live Leaks & Deep-Link Seeking

> **Parent Master Roadmap**: `.TODO/session3_regressions_overlays_hardware_and_dvr_master_roadmap.md` (`--parent session3_regressions_overlays_hardware_and_dvr_master_roadmap --milestone 1`)
> **Architecture Blueprint**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 05, 10, 15, 16, 19, 21, 23`), `docs/architecture/CURRENT_ARCHITECTURE.md` (`OBS-058`–`061`, `OBS-064`, `OBS-066`–`067`, `OBS-071`–`072`, `OBS-092`–`093`, `OBS-095`–`096`)
> **Goal**: Eliminate the Session 3 P0 regressions across image/ROI previews (`OBS-071`, `OBS-095`, `OBS-058`), `#studio` <-> `#live` channel/overlay cross-contamination (`OBS-061`, `OBS-066`, `OBS-092`, `OBS-093`), and cross-tab Clip seeking, `#timeline` filter retention, Processing Analytics toast target routing, and active recording reload in `#videos` (`OBS-059`, `OBS-060`, `OBS-064`, `OBS-067`, `OBS-072`, `OBS-096`).

---

## Public Surface, Modularity Budgets & Contracts

### 1. Modularity Budget Guardrails
- Enforce `<= 350L` soft (`< 500L` hard), `<= 12` methods/class, `<= 40L`/function, zero CSS `!important`.
- **Tight-Cap Files**: `dashboard/static/js/video_library.js` (`471L` — WARN ceiling; extract new `#videos` recording-refresh/seek helpers into a focused module rather than growing `video_library.js`), `dashboard/static/studio.js` (`~345L` — keep `<= 350L`), `dashboard/static/js/universal_enrollment.js` (`~345L` — keep `<= 350L`), `dashboard/static/js/gallery_timeline.js` (`<= 350L`), `dashboard/static/js/active_source_context.js` (`<= 350L`).

### 2. Scenario Combinations Matrix
| Scenario | Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **`#review` Thumbnail Regression (`OBS-071`)** | Render pending review cards with saved crop paths and avatar fallbacks | Every valid review candidate renders its thumbnail (never broken `<img>`), backed by a test reproducing pre-`2d12060c` vs current behavior | `test_step1_session3_regressions.py` + `reversible_review_and_minimap_probe` |
| **Gallery ROI Avatar Persistence (`OBS-095`)** | Enroll new entity `"Taxi"` via ROI draw in `#gallery`, then reload page | Entity avatar displays selected ROI crop immediately and persists after full reload | `test_step1_session3_regressions.py` |
| **Timeline Sighting ROI vs Fallback (`OBS-058`)** | Record live/batch sightings for an entity and inspect `#timeline` cards | Sighting cards display sighting-specific crop when captured (never stale identical crop across distinct detections) and clear fallback otherwise | `test_step1_session3_regressions.py` + `sightings_provenance_probe` |
| **`#studio` Overlay & Channel Isolation (`OBS-066`, `OBS-092`, `OBS-093`)** | Pause video in `#videos`, switch to `#studio`, change `#studio-camera-select` | `#studio` shows spatial pills (`Zones`, `Tripwires`, `BEV`, `HUD`) — not entity `BBoxes`/`IDs`/`Dwell`/`Velocity`; never shows paused `#videos` boxes or broken recording empty-state | `test_step1_session3_studio_isolation.py` + `deep_link_navigation_probe` |
| **`#live` Isolation from `#studio` (`OBS-061`)** | Select Camera B in `#studio`, return to `#live` showing Camera A | `#live` `#interactive-canvas` BEV and zones strictly reflect Camera A | `test_step1_session3_studio_isolation.py` |
| **Clip / Hop Deep-Link Seeking (`OBS-059`, `OBS-067`, `OBS-072`)** | Click `Clip` / hop seek button from `#timeline` or `#journey` with `media_offset_sec` | `#videos` loads target video, waits for metadata/playable readiness, and seeks/pauses at exact `media_offset_sec` | `test_step1_session3_seek_and_routing.py` + `video_studio_contract_probe` |
| **`#timeline` Filter Retention (`OBS-060`)** | Search/filter in `#timeline`, switch to `#live` and back to `#timeline` | Search input and active filters remain intact across tab changes; only explicit Reset clears them | `test_step1_session3_seek_and_routing.py` |
| **Analytics Toast `"View"` & Stopped Recording (`OBS-096`, `OBS-064`)** | Run 2+ batch jobs and click toast `"View"`; stop a `#live` recording and open `#videos` | Toast navigates to the exact notified `video_filename`/`run_id`; `#videos` refreshes stopped recording to playable without switching videos | `test_step1_session3_seek_and_routing.py` + `video_studio_contract_probe` |

---

## Milestone 1: `#review`, `#gallery` & `#timeline` Image/ROI Preview Regressions *(Active)*

- [x] **dashboard/static/review_and_rsac.js**: Run `git diff 2d12060cf67026f689cabe66c39f07cdd8109b66..HEAD -- dashboard/static/review_and_rsac.js dashboard/routers/review.py intelligent_tracker/repositories/learning_repo.py` first to pinpoint the exact `#review` thumbnail regression, then restore thumbnail URL/base64 resolution and `MediaEmptyState` fallback (`OBS-071`).
- [x] **dashboard/routers/review.py**: Verify `/api/review/queue` serializes valid `crop_url` / `image_url` / avatar fallback fields and `intelligent_tracker/repositories/learning_repo.py` returns intact crop paths (`OBS-071`).
- [x] **dashboard/static/js/universal_enrollment.js**: Fix ROI crop upload/payload wiring on `"Enroll & Lock Anchor"` and check `dashboard/routers/entities.py` + `intelligent_tracker/enrollment.py` so newly enrolled entity cards (e.g. `"Taxi"`) persist and render their selected ROI avatar across reloads (`OBS-095`).
- [x] **intelligent_tracker/matching/_gallery_signals.py**: Audit sighting crop capture vs entity avatar fallback in `intelligent_tracker/matching/_gallery_signals.py` and `dashboard/static/js/gallery_timeline.js` so distinct sightings store/render real sighting ROIs when captured (and document crop throttling bounds where avatar fallback is intentional, `OBS-058`).
- [x] **tests/test_step1_session3_regressions.py**: Add isolated backend API + Node VM tests covering `#review` thumbnail serialization (`OBS-071`), enrollment ROI persistence across reload (`OBS-095`), and `#timeline` sighting crop vs fallback rendering (`OBS-058`).
- [x] **Verifier (Milestone 1)**:
  - [x] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" audit --path dashboard/static/review_and_rsac.js dashboard/routers/review.py intelligent_tracker/repositories/learning_repo.py dashboard/static/js/universal_enrollment.js dashboard/routers/analytics.py dashboard/routers/rsac.py intelligent_tracker/enrollment.py dashboard/static/js/gallery_timeline.js intelligent_tracker/matching/_gallery_signals.py --max-lines 350 --max-fn-lines 40`
  - [x] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" tests tests/test_step1_session3_regressions.py`
  - [x] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run reversible_review_and_minimap_probe`
  - [x] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run sightings_provenance_probe`
  - [x] `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" surface --verify --strict`

---

## Milestone 2: `#studio` <-> `#live` Channel/Overlay Isolation & Dropdown Sanity *(Deferred to Next Turn / Milestone)*

- [ ] **Scope**:
  - Isolate `#studio` canvas overlays from paused `#videos` scrubber tracks so `#studio-drawing-canvas` only draws data for the active `#studio` channel (`OBS-066`, `OBS-093`).
  - Replace entity-processing filter pills (`BBoxes`, `IDs`, `Dwell`, `Velocity`) in `#studio` with spatial calibration layer filters (`Zones`, `Tripwires`, `BEV`, `HUD`, `OBS-093`).
  - Sanitize `#studio-camera-select` against invalid/recording sources and fix the broken `#studio-live-img-empty-state` vs `#studio-video-player` swap on tab switch (`OBS-092`).
  - Decouple `#live` `#interactive-canvas` BEV and drawn zones from `#studio`'s selected camera (`OBS-061`).
- [ ] **Target Files**: `dashboard/static/studio.js`, `dashboard/static/js/studio_media.js`, `dashboard/static/js/studio_canvas.js`, `dashboard/static/js/active_source_context.js`, `dashboard/static/js/overlay_control_bar.js`, `dashboard/static/interactive_canvas.js`, `tests/test_step1_session3_studio_isolation.py`.

---

## Milestone 3: Cross-Tab Seek, `#timeline` Filter Persistence, Analytics Toast Routing & Active Recording Reload *(Deferred to Next Turn / Milestone)*

- [ ] **Scope**:
  - Fix `SourceRef` / `#videos` seek-after-load sequencing (`loadedmetadata` / readyState retry) so `#timeline` `Clip` and `#journey` hop buttons seek and pause cleanly at `media_offset_sec` (`OBS-059`, `OBS-067`, `OBS-072`).
  - Preserve `#timeline` search query and filter state across tab navigation, clearing only on explicit Reset (`OBS-060`).
  - Route Processing Analytics notification `"View"` clicks to the specific `job.video_filename` / `run_id` rather than the first list entry (`OBS-096`).
  - Refresh `#videos` recording status and video player source via extracted helper (never expanding `471L` `video_library.js`) when a live recording completes (`OBS-064`).
- [ ] **Target Files**: `dashboard/static/js/source_ref.js`, `dashboard/static/js/video_library_refresh.js` (or similar extracted helper alongside `dashboard/static/js/video_library.js`), `dashboard/static/js/scrubber_overlay.js`, `dashboard/static/js/gallery_timeline.js`, `dashboard/static/js/journey_view.js`, `dashboard/static/js/video_jobs_ui.js`, `tests/test_step1_session3_seek_and_routing.py`.

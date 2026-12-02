# Step 5: Rolling CMAF/fMP4 DVR Timeshift & Centralized YAML Admin RBAC

> **Parent Roadmap**: `.TODO/session3_regressions_overlays_hardware_and_dvr_master_roadmap.md` (Milestone 5 of 5)
> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADR-24` authored in Milestone 1), `documentation/enterprise_hub_integration.rst`, and [`davtoh/enterprise-website`](https://github.com/davtoh/enterprise-website) (`TRACKER_SHARED_SECRET` HMAC-SHA256 contract).
> **Addressed Observations**: `OBS-084` (storage-capped rolling DVR format), `OBS-063` (live recording past-scrubbing slider), `OBS-062` (video-backed `#live` camera slider), `OBS-065` (centralized YAML Admin Configuration modal + least-privilege `VIEW`/`ADMIN` RBAC + CLI `--super-user` / `--debug` flags).
> **Locked User Decisions**:
> 1. **Admin UI Surface**: Header Role Pill (`#btn-admin-config`) + standardized modal dialog (`#modal-admin-config`), preserving the 9-tab navigation bar and `spa_nine_tab_cdp_probe`.
> 2. **Least-Privilege Auth Posture**: Fail-closed `VIEW` (read-only) by default on both `dashboard.server` and direct ASGI `dashboard.app`. Explicit `--super-user` enables local `ADMIN` on loopback only (refusing non-loopback `--host` unless `--allow-remote-superuser` is passed). `--debug` (already isolated in `data/debug_session/` with zero production data) enables loopback super-user unless `--auth-mode enforce` is explicitly passed.
> 3. **Rolling DVR Finalization**: CMAF/fMP4 HLS ring during active recording (`max_storage_mb` oldest-segment eviction + instant `#videos` & `#live` playback/scrubbing) plus instant lossless `-c copy -movflags +faststart` remux to standard H.264 `.mp4` on Stop.

---

## Strict Modularity & Legacy Line-Cap Guardrails

All touched/created files MUST pass `diagnose.py audit --max-lines 350 --max-fn-lines 40` and all existing per-file budget tests:
- `dashboard/static/index.html < 180L` (currently `179L` -> consolidate modal includes into `partials/modals/all_modals.html` and new scripts into `partials/scripts_dvr_admin.html` to keep `<= 178L`).
- `dashboard/static/js/video_library.js <= 471L` (exact ceiling -> **0 lines added**; isolate DVR card rendering in `dashboard/static/js/dvr_library_bridge.js`).
- `dashboard/static/video_scrubber.js < 340L` (currently `337L` -> max 2-line delegation hook to `DvrMsePlayer`).
- `dashboard/services/stream_recording.py <= 350L` (currently `349L` -> isolate DVR bridge logic in `dashboard/services/recording_dvr_bridge.py`).
- `intelligent_tracker/video/capture_worker.py <= 350L` (currently `349L` -> isolate seek helper in `intelligent_tracker/video/seek_helper.py`).
- `dashboard/routers/cameras.py < 350L` (currently `349L` -> place `POST /api/cameras/{camera_id}/seek` in `dashboard/routers/dvr.py`).
- `dashboard/static/partials/tabs/live.html < 220L`, `dashboard/static/js/live_player.js <= 350L`, `dashboard/static/js/camera_recording.js < 350L`, `dashboard/static/partials/modals/*.html < 240L`.

---

## Milestone 1: SPIKE-4 Benchmark, ADR-24 Contract & Backend Rolling CMAF DVR + Live Video Seek *(Active)*

- [x] **.frontier/scratch/spike4_dvr_benchmark.py**: Prototype and run SPIKE-4 benchmarking FFmpeg rawvideo stdin pipe -> CMAF/fMP4 HLS ring (`init.mp4`, 2s `.m4s` segments, `index.m3u8`), measuring time-to-first-frame (`< 1.5s`), past-scrub latency (`< 500ms`), zero Windows `PermissionError` or corrupt segments during concurrent HTTP reads + oldest-segment eviction, disk cap enforcement (`<= configured_cap_mb`), and lossless H.264 `.mp4` remux on stop. Record pass/fail metrics before editing production DVR modules.
- [x] **docs/architecture/IDEAL_WORLD_ARCHITECTURE.md**: Author `ADR-24` (Rolling CMAF/fMP4 DVR + Live Seek + Centralized YAML Admin Config + Least-Privilege `VIEW`/`ADMIN` RBAC & Hub HMAC-SHA256 delegated tokens) and add Section 6 in `documentation/enterprise_hub_integration.rst` covering Hub-to-Edge delegated RBAC tokens (`TRACKER_SHARED_SECRET`) and Rolling DVR CMAF endpoints, preserving zero Sphinx `-W` warnings.
- [x] **intelligent_tracker/video/dvr_ring.py**: Implement `DvrRingConfig` and `RollingDvrWriter` (`<= 300L`, `<= 12` methods, `<= 40L`/fn) using FFmpeg rawvideo pipe -> CMAF/fMP4 HLS ring under `data/videos/.dvr/<dvr_id>/`, atomic playlist updates, strict `max_storage_mb` oldest-segment eviction with Windows `PermissionError` deferred-reap queue, single-clock monotonic pacing (`_wall_clock_now()` for wall timestamps), lossless `-c copy -movflags +faststart` remux to `.mp4` on `release()`, and clean fallback to `PipelineVideoWriter` when `ffmpeg` is unavailable.
- [x] **intelligent_tracker/video/seek_helper.py**: Implement thread-safe seek/duration helpers (`compute_video_duration_s`, `apply_pending_seek`) and wire `duration_s`, `is_seekable`, and `request_seek(offset_s)` into `intelligent_tracker/video/source.py` and `intelligent_tracker/video/capture_worker.py` (keeping `capture_worker.py <= 350L`).
- [x] **dashboard/services/dvr_service.py**: Implement `DvrService` (wired onto `app.state`) and `dashboard/services/recording_dvr_bridge.py` bridging `StreamRecordingController` (`dashboard/services/stream_recording.py <= 350L`) to `RollingDvrWriter`, emitting `media_offset_sec`, `media_duration_s`, `is_seekable`, and active `dvr` window metadata in `dashboard/services/stream_telemetry.py`, and listing active DVR sessions in `dashboard/routers/videos.py` (`GET /api/videos` with `is_recording: true`, `dvr_id`, `dvr_playlist_url`, `web_compatible: true`).
- [x] **dashboard/routers/dvr.py**: Expose thin routes (`GET /api/dvr/sessions`, `GET /api/dvr/{dvr_id}/manifest`, `GET /api/dvr/{dvr_id}/hls/{asset}` with `application/vnd.apple.mpegurl`/`video/mp4`/`video/iso.segment` MIME types and strict path-traversal rejection, plus `POST /api/cameras/{camera_id}/seek` resetting zone/tripwire state on seek) and mount in `dashboard/app.py`.
- [x] **tests/test_step5_dvr_backend.py**: Add unit and API tests covering `RollingDvrWriter` byte-cap eviction, Windows deferred-reap on `PermissionError`, lossless MP4 remux, `ffmpeg`-missing fallback, `VideoSource.request_seek()` + `POST /api/cameras/{id}/seek`, `/api/dvr/*` MIME & path-traversal rejection, telemetry `media_offset_sec`/`dvr` fields, and active DVR listing in `GET /api/videos`.

**Verifier**:
```bash
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" audit --path intelligent_tracker/video/dvr_ring.py intelligent_tracker/video/seek_helper.py intelligent_tracker/video/source.py intelligent_tracker/video/capture_worker.py dashboard/services/dvr_service.py dashboard/services/recording_dvr_bridge.py dashboard/services/stream_recording.py dashboard/services/stream_telemetry.py dashboard/routers/dvr.py dashboard/routers/videos.py --max-lines 350 --max-fn-lines 40
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" tests tests/test_step5_dvr_backend.py tests/test_camera_recording.py
python -m sphinx -W --keep-going documentation/ documentation/_build/html/
```

---

## Milestone 2: Centralized YAML Admin Config, Least-Privilege `VIEW`/`ADMIN` RBAC & Enterprise Hub Auth *(Deferred to Next Turn / Milestone)*

- [ ] **configs/app_settings.yaml**: Add clean, zero-secret centralized application settings schema (`active_profile`, `dvr`, `auth`, `enterprise_hub` non-secret fields) and implement `dashboard/services/admin_config_service.py` (validated YAML read/write, profile switching across `default.yaml`/`demo.yaml`/`retail.yaml`/`alert_demo.yaml`, live DVR/runtime propagation, masked secret status, and guarded selective `wipe_custom_data(scopes, confirm_token="WIPE")`).
- [ ] **dashboard/services/auth_service.py**: Implement fail-closed `AuthService` (`Role.VIEW`, `Role.ADMIN`, `enforce` default vs `superuser` explicit mode), PBKDF2-HMAC-SHA256 local admin password verification, signed `HttpOnly; SameSite=Lax` session cookie (`it_session`) + double-submit CSRF token (`it_csrf` / `X-CSRF-Token`), and Enterprise Hub HMAC-SHA256 delegated token verification (`Authorization: Bearer` / `X-Hub-Auth` using `TRACKER_SHARED_SECRET` and constant-time `hmac.compare_digest`).
- [ ] **dashboard/services/auth_middleware.py**: Implement pure ASGI `RbacAuthMiddleware` mounted in `dashboard/app.py` enforcing `ADMIN` on all mutating HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) and sensitive admin `GET` routes (`/api/admin/config`, `/api/backup/export`), CSRF validation on cookie-authenticated writes, and explicit auth-route/static exemptions.
- [ ] **dashboard/routers/auth.py**: Expose thin auth routes (`GET /api/auth/status`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/hub-exchange`) and `dashboard/routers/admin_config.py` `ADMIN`-only routes (`GET /api/admin/config`, `PUT /api/admin/config`, `POST /api/admin/profile`, `POST /api/admin/wipe`), mounted in `dashboard/app.py`.
- [ ] **dashboard/server.py**: Add `--super-user`, `--allow-remote-superuser`, and `--auth-mode` (`enforce|superuser`) CLI flags; default to `IT_AUTH_MODE=enforce` (`VIEW` least-privilege), refuse non-loopback super-user without `--allow-remote-superuser`, and enable isolated loopback super-user under `--debug` unless `--auth-mode enforce` is passed.
- [ ] **tests/__init__.py**: Scope `os.environ.setdefault("IT_AUTH_MODE", "superuser")` for legacy unauthenticated unit tests (and scope `IT_AUTH_MODE="superuser"` inside mutating temp-dir probes in `.diagnostics/probes/cold_boot_world_probe.py`, `studio_drag_put_probe.py`, `video_studio_contract_probe.py`, `spa_nine_tab_cdp_probe.py`), keeping production code 100% fail-closed.
- [ ] **tests/test_step5_admin_rbac_and_config.py**: Test fail-closed `enforce` mode (`VIEW` receives `403` on mutations), `ADMIN` login + cookie + CSRF enforcement, Enterprise Hub HMAC-SHA256 `VIEW`/`ADMIN` tokens + expiry/tamper rejection, `--super-user` non-loopback refusal, `--debug` isolated super-user + `--debug --auth-mode enforce`, YAML config CRUD + secret masking, and guarded selective wipe.

**Verifier**:
```bash
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" audit --path dashboard/services/auth_service.py dashboard/services/auth_middleware.py dashboard/services/admin_config_service.py dashboard/routers/auth.py dashboard/routers/admin_config.py dashboard/server.py dashboard/app.py --max-lines 350 --max-fn-lines 40
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" tests tests/test_step5_admin_rbac_and_config.py tests/test_dashboard.py tests/test_dashboard_di.py
```

---

## Milestone 3: Frontend DVR Scrubber, `#videos` Instant MSE Playback, `#modal-admin-config` UI & Final Master Roadmap Sign-Off *(Deferred to Next Turn / Milestone)*

- [ ] **dashboard/static/js/dvr_mse_player.js**: Implement zero-CDN CMAF/fMP4 MediaSource Extensions (`MediaSource` + `SourceBuffer`) playlist player with instant past-segment seeking, live-window polling, and native HLS fallback.
- [ ] **dashboard/static/js/live_dvr_scrubber.js**: Reuse `ScrubberTimelineSlider` inside `#live` (with `dashboard/static/css/live_dvr.css` and `#live-dvr-video` + `#live-dvr-scrubber-bar` in `dashboard/static/partials/tabs/live.html`) to unify (a) seeking video-backed `#live` cameras via `POST /api/cameras/{id}/seek` (`OBS-062`), and (b) scrubbing past frames of an actively recording `#live` camera with a `"● LIVE"` jump-to-present edge button (`OBS-063`).
- [ ] **dashboard/static/js/dvr_library_bridge.js**: Render active rolling DVR recordings (`● REC / DVR` badge + instant playback via `DvrMsePlayer`) in `#videos` with zero lines added to `video_library.js` (`<= 471L`) and a 2-line delegation hook in `dashboard/static/video_scrubber.js` (`< 340L`).
- [ ] **dashboard/static/js/auth_session.js**: Fetch `/api/auth/status`, render role badge on `#btn-admin-config` (`VIEW` / `ADMIN` / `SUPERUSER`), auto-inject `X-CSRF-Token` on cookie-authenticated mutating fetches, and apply non-destructive read-only affordances in `VIEW` mode.
- [ ] **dashboard/static/partials/modals/admin_modals.html**: Build standardized `#modal-admin-config` dialog (`< 240L`, backed by `dashboard/static/js/admin_config_modal.js` and `dashboard/static/css/admin_modal.css`) with panes for Account/RBAC Login, YAML Config & Profiles, DVR Storage Limits, and Guarded Admin Maintenance Wipe; consolidate `dashboard/static/index.html` (`< 180L`) via `partials/modals/all_modals.html`, `partials/scripts_dvr_admin.html`, `#btn-admin-config`, and `#drawer-btn-admin`.
- [ ] **tests/test_step5_dvr_timeshift_and_rbac.py**: Add Node VM frontend contract tests (`DvrMsePlayer`, `LiveDvrScrubber`, `AuthSession`, `AdminConfigModal`), line-budget verification across all touched modules, and end-to-end DVR + RBAC integration tests.
- [ ] **docs/architecture/CURRENT_ARCHITECTURE.md**: Document completed Step 5 DVR ring, live video seek, centralized YAML admin config, and `VIEW`/`ADMIN` RBAC contracts (zero `file:///` links or secrets) and record milestone completion in `CHANGELOG.md` via `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" changelog add`.
- [ ] **.diagnostics/observations.jsonl**: Resolve `OBS-084`, `OBS-063`, `OBS-062`, and `OBS-065` via `python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" observations resolve --id <ID> --resolution "..." --commit <sha> --path .` and confirm zero open Session 3 product observations via `diagnose.py observations list --path .`.

**Verifier**:
```bash
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" audit --path dashboard/static/js/dvr_mse_player.js dashboard/static/js/live_dvr_scrubber.js dashboard/static/js/dvr_library_bridge.js dashboard/static/js/auth_session.js dashboard/static/js/admin_config_modal.js dashboard/static/partials/modals/admin_modals.html dashboard/static/partials/tabs/live.html dashboard/static/index.html --max-lines 350 --max-fn-lines 40
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" tests tests/test_step5_dvr_timeshift_and_rbac.py tests/test_step3_architecture_budgets.py tests/test_step4_e2e_performance_and_modes.py
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run video_studio_contract_probe
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" probe run spa_nine_tab_cdp_probe
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" surface --verify --strict
python "<config_dir>/skills/system-diagnostics/scripts/diagnose.py" scan --path .
python -m unittest discover tests
python -m sphinx -W --keep-going documentation/ documentation/_build/html/
```

---

## Scenario Combinations Matrix

| Scenario | Trigger / Mode | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Rolling DVR Disk Cap & Eviction** | Record live camera past `max_storage_mb` with concurrent HTTP reads | Oldest `.m4s` segments evicted cleanly (zero `PermissionError` crash), disk stays `<= cap_mb`, playlist remains playable | SPIKE-4 + `test_step5_dvr_backend.py` |
| **Instant `#videos` Playback & Lossless Stop Remux** | Open `#videos` while `#live` is recording, then click Stop Recording | Active DVR plays immediately via `DvrMsePlayer` (never `UNKNOWN`); Stop remuxes losslessly to `_h264.mp4` | `test_step5_dvr_backend.py` + `test_step5_dvr_timeshift_and_rbac.py` |
| **Live-Edge Past Scrubbing (`OBS-063`)** | Drag `#live-dvr-slider` left during active recording, then click `"● LIVE"` | Stage switches seamlessly to `#live-dvr-video` at past offset while recording/AI continues; `"● LIVE"` returns to MJPEG | `test_step5_dvr_timeshift_and_rbac.py` |
| **Video-Backed `#live` Seek (`OBS-062`)** | Add video from `#videos` to `#live` and scrub `#live-dvr-slider` | Telemetry reports `media_offset_sec`/`media_duration_s`; dragging invokes `POST /api/cameras/{id}/seek` and resets zones | `test_step5_dvr_backend.py` + `test_step5_dvr_timeshift_and_rbac.py` |
| **Least-Privilege `VIEW` Default (`OBS-065`)** | Launch `dashboard.server` (no `--super-user`) and attempt `POST`/`PUT`/`DELETE` | Read-only `GET` views/streams work; all mutations and `/api/admin/config` return `401`/`403` until `ADMIN` auth | `test_step5_admin_rbac_and_config.py` |
| **CLI `--super-user` & `--debug` Guards** | Launch `--super-user --host 0.0.0.0` vs `--super-user --local` vs `--debug` | Non-loopback super-user refused without `--allow-remote-superuser`; loopback `--super-user` and isolated `--debug` grant local `ADMIN` (`--debug --auth-mode enforce` tests `VIEW`) | `test_step5_admin_rbac_and_config.py` |
| **Enterprise Hub HMAC-SHA256 Token** | Send `Authorization: Bearer <hub_token>` signed with `TRACKER_SHARED_SECRET` | Valid `ADMIN` token authorized; `VIEW` token denied `403` on mutations; expired/tampered token rejected `401` | `test_step5_admin_rbac_and_config.py` |
| **YAML Config Save & Guarded Wipe** | Sign in as `ADMIN`, open `#modal-admin-config`, update DVR cap, trigger scoped wipe | Settings persist to `configs/app_settings.yaml` & apply live; secrets stay masked; wipe requires `"WIPE"` confirmation | `test_step5_admin_rbac_and_config.py` + `test_step5_dvr_timeshift_and_rbac.py` |

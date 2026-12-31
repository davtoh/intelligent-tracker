# Session 10 Plan: Live Stall/DVR Hygiene, Active-Camera Rebind, Synthetic Demo UX & LAN IP-Change Rebinding

- **Slug**: `session10_live_recovery_synthetic_and_ip_rebind_plan`
- **Status**: `PENDING`
- **Scope**: `OBS-179`, `OBS-180`, `OBS-181`, `OBS-182`, `TRC-038`, `TRC-040`, `TRC-041`
- **Related plan**: `hud_picked_compositing_and_manual_attachments`
- **ADR**: `ADR-29`
- **Modularity Guardrails** (do not expand near-cap files):
  - `dashboard/static/camera_manager.js` (`344L`), `dashboard/services/camera_diagnostics.py` (`341L`), `dashboard/services/camera_secret_store.py` (`327L`), `dashboard/static/js/live_player.js` (`340L`), `dashboard/static/app.js` (`339L`), `dashboard/static/js/camera_grid.js` (`345L`), `dashboard/services/stream_recording.py` (`345L`), `intelligent_tracker/video/dvr_ring.py` (`337L`), `dashboard/services/async_inference_worker.py` (`342L`), `intelligent_tracker/video/capture_worker.py` (`345L`), `dashboard/services/diagnostic_bridge.py` (`348L`), `dashboard/static/partials/modals/camera_modals.html` (`186L`), `dashboard/routers/cameras.py` (`327L`), `dashboard/schemas.py` (`342L`).
  - Place new logic in dedicated modules: `dashboard/static/js/live_stall_guard.js`, `dashboard/services/camera_rebind_service.py`, `dashboard/static/js/camera_rebind.js`.
  - Keep `dashboard/routers/camera_discovery.py` (`32L`) as the thin router host for rebind endpoints.

---

## Scenario Combinations Matrix

| Scenario | Precondition | Action | Expected Outcome |
| :--- | :--- | :--- | :--- |
| Live RTSP feed stalls | `vs.read()` returns `(False, None)` for `>= 4s` | Stall threshold triggers; WS idle `> 5s` | `_measured_fps` resets to `0.0`, `active_tracks` & `AsyncInferenceWorker._latest_result` cleared, stall telemetry broadcast clears `#interactive-canvas` boxes/FPS, and `live_stall_guard.js` clears boxes on silence/disconnect |
| Active DVR recording during stream stall | Recording open via `RollingDvrWriter` | No frames arrive past `stall_s` / `max_duration_s` | Recording stays open (zero frozen-frame spam), exposes `stalled: true` + `stall_duration_s` in status/telemetry/UI, auto-finalizes on `max_duration_s` watchdog even with zero frames, and caps post-recovery catch-up frames cleanly |
| Edit port/source on active live camera | `PUT /api/cameras/{id}` on `activeCameraId` | `restart_stream` replaces `old_mgr` with `new_mgr` | `old_mgr.stop()` closes `/ws/{id}` (`1012`) & ends old MJPEG generator; frontend `switchCamera(id, { force: true })` reconnects `/ws/{id}`, forces MJPEG reconnect, and reloads `/api/cameras/{id}/overlays` without switching away and back |
| Add or edit `Synthetic Demo` camera | User selects `#cam-type-select = "synthetic"` | Click Test Connection / Save | Auto-fills `#cam-source-input = "synthetic"`, sets `detector = "mock"`, hides/un-requires RTSP fields, passes `/api/cameras/test` & save cleanly; backend normalizes `type="synthetic"` & `"demo"` alias with synthetic-aware diagnostics |
| Discovery card renders network URI | ONVIF/RTSP device returned by `/api/cameras/discover` | Render `.discovered-device-card` | Omits spurious leading `#` before `rtsp://...` (`camera_discovery.js:210`), keeping `#` strictly for numeric USB indices |
| Diagnostics generic attachment upload | `POST /api/diagnostics/observations/{id}/attachment` JSON `> 64 KB`, `<= 8 MiB` | Host FastAPI bridge reads body | `diagnostic_bridge.py` `_max_body_read()` allows `8 MiB + 1` (matching `/screenshot` and `/observations/import`) |
| ONVIF/vendor beacon discovery + save | Device emits UUID, MAC, serial, model, vendor, preset | Discover then click `+ Add` & Save | Identity fields persisted in `cfg["details"]` (`mac`, `onvif_uuid`, `serial`, `model`, `vendor`, `preset`, `last_known_ip`) |
| Offline RTSP camera changes DHCP IP | Saved `.68.77` offline; `.68.78` discovered on `/24` | Open Diagnostics modal / run discovery | `already_added` stays exact-endpoint strict; `rebind_candidate` flags Tier 1 (identity) / Tier 2 (`/24` + hint); modal surfaces `probe.network_probe.error` and opt-in "Find & Verify Moved IP" (active credential check using stored secret) |
| 1-click IP rebind | `POST /api/cameras/{id}/rebind-ip` with `new_ip` | Confirm rebind in Diagnostics or Discovery card | Rewrites only URI host/port preserving `:****@` and path (`/stream1`), preserves `.camera_secrets.json` password (updating `host`), keeps `camera_id`, zones, tripwires, and hubs intact, and restarts stream cleanly |
| Wedged `discover-usb` driver probe | Earlier `discover-usb` thread hangs in DirectShow/MSMF | Start/probe live channel (`real`, `0`, `1`) | Scoped/recoverable probe guard isolates discovery from live channel startup so unrelated probes are not permanently poisoned until restart (`TRC-038`/`040`/`041`) |

---

## Milestone 1: Live Stall Overlay/DVR Hygiene (`OBS-179`), Active-Camera Update Rebind (`OBS-180`), Synthetic Demo UX (`OBS-182`), `#rtsp://` Prefix Fix & `/attachment` Bridge Cap

**Goal**: Eliminate frozen boxes/FPS and un-watched DVR stalls, rebind active live cameras cleanly on port/source updates without switching away, make `Synthetic Demo` setup zero-friction and diagnostically clear, strip the spurious `#` prefix from network discovery URIs, and open the `8 MiB + 1` body cap for `POST /api/diagnostics/observations/{id}/attachment`.

- [x] **intelligent_tracker/video/capture_helpers.py**: Add helper to reset `_measured_fps = 0.0` cleanly on read failure, disconnect, or reconnect (no growth in `capture_worker.py` `345L`).
- [x] **intelligent_tracker/video/capture_worker.py**: Invoke the FPS-reset helper when capture reads fail or enter reconnection so stale FPS is never retained.
- [x] **dashboard/services/stream_worker_recovery.py**: In `publish_error_placeholders()`, clear `active_tracks`, reset `fps = 0.0`, set `status = "error"` / `"stalled"`, invoke `async_worker.clear_latest_result()`, and broadcast updated telemetry via `manager._broadcast_telemetry()` + `manager.notify_frame_ready()` so `/ws/{id}` clients clear overlays immediately.
- [x] **dashboard/services/stream_worker.py**: Trigger `publish_error_placeholders()` / stall telemetry broadcast on empty-frame stall transitions and clear `async_worker` cached tracks on stall/reconnect so `videoImg.onload` never redraws stale boxes over error placeholder JPEGs.
- [x] **intelligent_tracker/video/_dvr_ffmpeg_helpers.py**: Add bounded stall-recovery catch-up cap helper so post-stall resumption avoids long bursts of duplicate frozen CFR frames while keeping timeline progression bounded.
- [x] **intelligent_tracker/video/dvr_ring.py**: Track `last_frame_mono`, expose `stalled` + `stall_duration_s` in `snapshot()` / `dvr_manifest()`, and enforce `max_duration_s` checks via a watchdog helper callable even when `write()` is not receiving frames (keep `<= 345L`; place extra helpers in `_dvr_ffmpeg_helpers.py`).
- [x] **dashboard/services/recording_dvr_bridge.py**: Surface `stalled` / `stall_duration_s` in DVR session status and run a lightweight watchdog tick that finalizes stalled recordings once `max_duration_s` elapses (keep `stream_recording.py <= 345L`).
- [x] **dashboard/services/stream_recording.py**: Include `stalled` / `stall_duration_s` in `get_status()` / `snapshot()` using cached/lock-free reads and wire the `max_duration_s` stall watchdog check (stay within `345L` soft budget).
- [x] **dashboard/services/stream_subscribers.py**: Add `close_ws_subscribers()` / disconnect notification queue sentinel so stopping a `StreamManager` notifies all active `/ws/{camera_id}` listeners cleanly without holding locks across async sends.
- [x] **dashboard/stream_manager.py**: Call `close_ws_subscribers()` during `StreamManager.stop()` teardown so stopped managers release WS listeners immediately.
- [x] **dashboard/routers/streaming.py**: Exit `/ws/{camera_id}` (close code `1012` Service Restart) and terminate `_stream_frame_generator` promptly when the bound `StreamManager` stops or signals teardown instead of idling on the dead manager.
- [x] **intelligent_tracker/camera_resolver.py**: Recognize `"demo"` alongside `("synthetic", "mock", "test")` in `resolve_camera_source()` and reuse canonical synthetic normalization.
- [x] **intelligent_tracker/discovery/connection.py**: Recognize `"demo"` alongside `("synthetic", "mock")` in `_test_synthetic_source()` with clear synthetic success/detail metadata.
- [x] **dashboard/services/camera_config_store.py**: Normalize `type="synthetic"` updates cleanly (default empty/alias `source` to `"synthetic"` and ensure `detector="mock"` when switching to synthetic if unspecified).
- [x] **dashboard/services/camera_route_helpers.py**: Return explicit degraded/error status details (never silently report healthy `200` when `pool.streams.get(camera_id)` is `None` after an enabled camera save/restart).
- [x] **dashboard/services/camera_diagnostics.py**: Add synthetic-specific remediation hints when `type == "synthetic"` or source resolution fails on synthetic aliases (keep within `350L` by delegating or replacing generic copy succinctly).
- [x] **dashboard/services/diagnostic_bridge.py**: Update `_max_body_read()` and `_preflight_body_limit()` to allow `8 MiB + 1` for `POST /observations/{id}/attachment` (matching `/screenshot` and `/observations/import`) so generic HUD attachments work without truncation (keep `<= 350L`).
- [x] **dashboard/static/js/live_stall_guard.js**: New extracted module providing WS/telemetry staleness tracking (`lastTelemetryMono`, `> 5s` silence timer, disconnect clear hook), clearing `window.latestTelemetry` / `state.tracks` / FPS HUD / `#interactive-canvas`, and rendering subtle `STALLED` recording indicator when DVR `stalled === true`.
- [x] **dashboard/static/app.js**: Support `switchCamera(camId, { force: true })` (bypassing `camId === activeCameraId` early-return when `force` is set) and wire `window.LiveStallGuard` hooks cleanly without expanding past `350L`.
- [x] **dashboard/static/js/studio_overlays.js**: Reload `/api/cameras/{id}/overlays` when `switchCamera(id, { force: true })` fires or `cameras-updated` updates the active camera.
- [x] **dashboard/static/js/camera_grid.js**: Pass `{ force: true }` to `window.App.switchCamera(cam.id, { force: true })` inside `focusCamera()` after camera edit save so WS, MJPEG, and overlays rebind immediately (keep `<= 349L`).
- [x] **dashboard/static/js/camera_form_helpers.js**: Bind `#cam-type-select` `change` listener (zero additions to `camera_manager.js` `344L`) to auto-set `#cam-source-input = "synthetic"`, switch `#cam-detector-select = "mock"` when entering synthetic mode, hide and un-require `#cam-source-input` + RTSP fields, and restore required/visible state for other types.
- [x] **dashboard/static/js/camera_discovery.js**: Guard `#` prefix on `dev.source` (`L210`) so `#` is rendered only for numeric USB indices (never `#rtsp://...`), and guard `updatePresetUrl()` so editing RTSP fields never overwrites `"synthetic"` when `type === "synthetic"`.
- [x] **dashboard/static/partials/scripts_core.html**: Load `js/live_stall_guard.js` before `app.js` (keeping `nav_tabs_manager.js` loaded after `app.js`).
- [x] **tests/test_session10_live_stall_rebind_and_synthetic.py**: Add isolated backend + Node VM tests covering stall FPS/track clearing + WS broadcast, DVR `stalled` status + `max_duration_s` watchdog without incoming frames, WS `1012` close on `StreamManager.stop()`, active-camera `switchCamera(id, { force: true })` rebind, `#cam-type-select="synthetic"` UI/resolver/diagnostics parity, `#rtsp://` prefix fix, and `diagnostic_bridge.py` `8 MiB + 1` `/attachment` cap.

**Verifier (OS-agnostic)**:
- [x] POSIX: `.venv/bin/python -m unittest tests/test_session10_live_stall_rebind_and_synthetic.py tests/test_session8_wipe_and_diagnostics_backend.py tests/test_diagnostics_contract.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_modernization.py`
- [x] Windows: `.venv\Scripts\python.exe -m unittest tests/test_session10_live_stall_rebind_and_synthetic.py tests/test_session8_wipe_and_diagnostics_backend.py tests/test_diagnostics_contract.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_modernization.py`

---

## Milestone 2: LAN IP-Change Diagnosis & 1-Click Rebind (`OBS-181`) + USB Probe Guard Recovery (`TRC-038`/`040`/`041`)

*Deferred to Next Turn / Milestone*

**Goal**: Extract and persist network camera identity (`mac`, `onvif_uuid`, `serial`, `model`, `vendor`, `preset`, `last_known_ip`), detect likely DHCP IP-changed devices passively and via opt-in active credential verification, enable 1-click IP rebinding preserving `camera_id`/secrets/zones/tripwires/hubs, and prevent a wedged `discover-usb` driver probe from poisoning unrelated hardware probes indefinitely.

- [ ] **intelligent_tracker/discovery/onvif.py**: Extract `<wsa:EndpointReference>/<wsa:Address>` (`onvif_uuid`), parse `MAC` scope tokens, and infer vendor/preset hints (e.g., Tapo/C200) inside `_parse_onvif_packet()`.
- [ ] **intelligent_tracker/discovery/vendor_beacons.py**: Extract normalized lowercase colon-separated `mac` from Hikvision `<MAC>`, Dahua `Mac`, and XMeye `MAC` payloads (keep `<= 345L`).
- [ ] **intelligent_tracker/discovery/network.py**: Add bounded, best-effort stdlib ARP/neighbor lookup helper so devices omitting MAC from WS-Discovery (e.g. Tapo C200) can attach `details["mac"]` when visible on the LAN.
- [ ] **intelligent_tracker/discovery/scanner.py**: Add `"mac"` and `"onvif_uuid"` to `_MERGE_DETAIL_KEYS` and enrich discovered LAN cameras with best-effort ARP MAC metadata.
- [ ] **dashboard/schemas.py**: Add optional `details: Optional[Dict[str, Any]] = None` to `CameraUpdateRequest` (minimal 1-line addition to stay under `350L`).
- [ ] **dashboard/services/camera_config_store.py**: Merge safe identity keys inside `details` during `update_entry()` so edits and rebinds preserve/enrich `mac`, `onvif_uuid`, `serial`, `model`, `vendor`, `preset`, and `last_known_ip`.
- [ ] **dashboard/services/camera_discovery_match.py**: Keep `already_added` strictly for exact endpoint/USB matches; add `rebind_candidate` scoring against unmatched offline/errored network cameras (Tier 1: `mac` / `onvif_uuid` / `(vendor, serial)`; Tier 2: same `/24` IPv4 subnet + port + model/vendor/preset/path hint).
- [ ] **dashboard/services/camera_rebind_service.py**: New service implementing safe URI host/port rewriting (preserving scheme, username, `:****@`, path, query, fragment; rejecting embedded credentials/SSRF hosts), opt-in active credential verification (`discover_rebind_candidates()` testing stored `secret_store` credentials against `/24` candidates with bounded timeouts), and atomic `rebind_camera_ip()` via `pool.update_camera()` preserving `camera_id`, `.camera_secrets.json` password (updating `host`), zones, tripwires, and hubs.
- [ ] **dashboard/routers/camera_discovery.py**: Add thin `POST /api/cameras/{camera_id}/discover-rebind` and `POST /api/cameras/{camera_id}/rebind-ip` routes + Pydantic request models delegating to `camera_rebind_service.py` via `asyncio.to_thread` (with `Depends(get_camera_pool)`).
- [ ] **dashboard/static/js/camera_form_helpers.js**: Forward safe discovery identity metadata (`details`) in `applyDiscoverySelection()` and `buildCameraPayload()`.
- [ ] **dashboard/static/js/camera_discovery.js**: Delegate `rebind_candidate` card badge/button rendering & actions to `window.CameraRebindUI` and preserve `dev.details` on `.btn-add-discovered`.
- [ ] **dashboard/static/js/camera_diagnostics_ui.js**: Surface `probe.network_probe.error` instead of discarding it, and invoke `window.CameraRebindUI.renderDiagnosticsPanel(...)` inside `#modal-camera-diagnostics` when a network probe fails.
- [ ] **dashboard/static/js/camera_rebind.js**: New UI module rendering Discovery card `Rebind <camera>` action and Diagnostics modal `"Find & Verify Moved IP"` + 1-click `"Rebind IP"` panel (preserving existing `camera_modals.html` `186L` budget).
- [ ] **dashboard/static/index.html**: Load `js/camera_rebind.js` alongside camera discovery/diagnostics scripts (keeping `< 180L` / existing partial structure).
- [ ] **intelligent_tracker/camera_probe_guard.py**: Isolate probe guard buckets by scope (e.g., `discover-usb` vs. per-source `channel:<id>`) and clear stale wedged state once the thread exits or exceeds recovery cooldown, eliminating permanent poisoning across unrelated camera probes (`TRC-038`/`040`/`041`).
- [ ] **intelligent_tracker/discovery/usb.py**: Tag USB enumeration probes under the `discover-usb` guard scope so a blocked enumeration never blocks live `real`/RTSP/synthetic channel startup.
- [ ] **tests/test_session10_ip_rebind_and_probe_recovery.py**: Add isolated unit + `TestClient` + Node VM tests covering ONVIF UUID/MAC extraction, `details` persistence, Tier 1/2 `rebind_candidate` matching, opt-in credential verification (mocked), 1-click `rebind-ip` preserving `camera_id`/secret/zones/hubs, SSRF/credential injection rejection, and scoped `CameraProbeGuard` isolation.
- [ ] **.diagnostics/probes/live_stall_and_ip_rebind_probe.py**: Add workspace seam probe verifying empty-frame stall telemetry broadcast, WS teardown close on stream restart, synthetic normalization, and mocked IP-rebind secret/scenario preservation.

**Verifier (OS-agnostic)**:
- [ ] POSIX: `.venv/bin/python -m unittest tests/test_session10_ip_rebind_and_probe_recovery.py tests/test_session10_live_stall_rebind_and_synthetic.py tests/test_camera_probe_guard.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_modernization.py`
- [ ] Windows: `.venv\Scripts\python.exe -m unittest tests/test_session10_ip_rebind_and_probe_recovery.py tests/test_session10_live_stall_rebind_and_synthetic.py tests/test_camera_probe_guard.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_modernization.py`

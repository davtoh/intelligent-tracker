# Step 2 (Session 9): Discovery "Already Added" Badges, Video-to-Live Customization Promotion & Full ONVIF / LAN Vendor Detection

> **Master Roadmap**: `.TODO/session9_credentials_recovery_discovery_and_video_promotion_master_roadmap.md` (`Milestone 2 of 2`).
> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADR-28`) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§17).
> **Scope**: `OBS-177` (Discovery `"Already Added"` badges), `OBS-172` (Opt-in Video-to-Live HUB/Zone/Tripwire copy), `OBS-173` & `AUD-30` (Spec-compliant ONVIF WS-Discovery + stdlib SOAP client + passive/active LAN UDP vendor detection + XMeye/OpenIPC/Thingino presets).
> **Security Rule**: NEVER store, log, return, render, or commit plaintext passwords or partial secret prefixes across ONVIF SOAP probes, presets, discovery responses, tests, or traces. Always redact via `intelligent_tracker/video/uri_redaction.py`.

---

## Pre-Flight Invariants & Modularity Budgets

1. **Zero Near-Cap Expansion & Frozen Files**:
   - Do **NOT** touch frozen files: `dashboard/static/js/video_library.js` (`471L`), `dashboard/static/studio.js` (`348L`), `dashboard/services/camera_config_store.py` (`170L < 180L`), `dashboard/services/stream_pool_coordinator.py` (`232L < 240L`).
   - Do **NOT** add methods to `intelligent_tracker/scenarios.py` (`ScenarioManager` is at the `12`-method hard ceiling) or `dashboard/camera_pool.py` (`CameraPool` stays at `10` methods, `< 250L`).
   - Keep `dashboard/routers/cameras.py` (`325L -> <= 330L`), `dashboard/routers/videos.py` (`318L -> <= 340L`), `dashboard/schemas.py` (`339L -> <= 345L`), `dashboard/static/js/camera_discovery.js` (`260L -> <= 335L`), `dashboard/static/js/camera_form_helpers.js` (`261L -> <= 290L`), `dashboard/static/js/video_feed_modal.js` (`224L -> <= 310L`), and `dashboard/static/partials/modals/video_modals.html` (`238L -> <= 280L`).
   - Place new domain/service logic into dedicated compact modules (`< 260L` each, `<= 40L`/fn): `dashboard/services/camera_discovery_match.py`, `dashboard/services/video_promotion_service.py`, `dashboard/routers/camera_discovery.py`, `intelligent_tracker/discovery/onvif_soap.py`, and `intelligent_tracker/discovery/vendor_beacons.py`.
2. **Existing Component Reuse & Surface Parity**:
   - Reuse `.discovered-device-card` (`camera_discovery.js`), `.badge` (`badges.css`, zero `!important`), and `#modal-feed-promotion` (`video_modals.html`, `video_feed_modal.js`) — no overlapping new modals or duplicate controls.
   - Keep existing `btn-test-discovered` / `btn-add-discovered` `data-*` contracts and `VideoFeedModal` / `POST /api/videos/{filename}/add_as_camera` backward-compatible (`copy_hubs=False`, `copy_scenarios=False` defaults when omitted by legacy callers).
3. **Runtime Wiring & Clock/Lock Purity**:
   - Wire `annotate_discovered_cameras()` directly into `discover_cameras_sync()`, `overlays` + `ScenarioManager.apply_to_stream_manager()` directly into `POST /api/videos/{filename}/add_as_camera`, `discover_vendor_beacons()` into `discover_all_cameras()`, and `POST /api/cameras/onvif/probe` into `cameras.py` router (protected by fail-closed `ADMIN` RBAC).
   - Use `time.monotonic()` strictly for UDP discovery / beacon listen loops (`onvif.py`, `vendor_beacons.py`). Never hold pool/DB locks across network or SQLite I/O.
4. **Strict Test Isolation**:
   - All unit, `TestClient`, Node VM, and probe tests MUST use `tempfile.TemporaryDirectory()`, mocked sockets/HTTP handlers (zero real LAN traffic or live hardware locks), and reverse-order `addCleanup()`.

---

## Milestone 1: Discovery "Already Added" Matching & Badge UI (`OBS-177`)

- [x] **dashboard/services/camera_discovery_match.py**: Create compact matcher (`< 140L`) providing `extract_normalized_endpoint(source)` -> `(host.lower(), port || default_port)` (ignoring embedded credentials & stream path; supporting IPv6 brackets and `rtsp`/`rtsps`/`http`/`https`/`rtmp`/`rtmps` default ports) and `annotate_discovered_cameras(devices, pool)` stamping `already_added`, `matched_camera_id`, and `matched_camera_name` by normalized IP/RTSP endpoint, USB index / `StreamManager._resolved_source` / case-insensitive `device_name`, or `synthetic`.
- [x] **dashboard/services/camera_route_helpers.py**: Call `annotate_discovered_cameras(payload, pool)` at the end of `discover_cameras_sync(...)` so `GET /api/cameras/discover` always annotates discovered devices against active `CameraPool` entries and resolved USB sources.
- [x] **dashboard/static/js/camera_discovery.js** & **dashboard/static/css/badges.css**: Render `<span class="badge badge-already-added" title="...">Already Added (<matched_camera_name>)</span>` inside `.discovered-device-card` when `dev.already_added === true` (keeping cards visible and existing Test/Add `data-*` attributes intact), and add `.badge-already-added` + `.badge-p2p` styles in `badges.css` (zero `!important`, `>= 8px` gap).
- [x] **tests/test_step2_session9_discovery_matching.py**: Add isolated unit, `TestClient`, and Node VM tests verifying normalized `(host, port || default_port)` matching across differing credentials/paths/default ports, IPv6, USB index / `"real"` `_resolved_source` / `device_name` matching, and `.badge-already-added` rendering + legacy `camera_discovery.js` contract parity.

Verifier: `.venv/bin/python -m unittest tests.test_step2_session9_discovery_matching tests.test_camera_discovery_and_guard tests.test_step3_hardware_discovery tests.test_step1_session9_credentials_and_sync_ui`

---

## Milestone 2: Opt-In Video-to-Live Customization Promotion (`OBS-172`)

- [x] **dashboard/schemas.py** & **dashboard/camera_pool.py**: Add `copy_hubs: bool = False` and `copy_scenarios: bool = False` to `VideoAddAsCameraRequest` (`schemas.py <= 345L`), and add optional `overlays: dict[str, Any] | None = None` to `CameraPool.add_camera(...)` forwarding `**({"overlays": overlays} if overlays else {})` into `CameraConfigStore.build_and_store_entry(...)` (zero lines added to `camera_config_store.py` or `stream_pool_coordinator.py`; `CameraPool` stays `10` methods).
- [x] **dashboard/services/video_promotion_service.py**: Create service (`< 200L`) implementing canonical `hud_timeline` static snapshot resolution (`resolve_video_hubs_for_live` -> merges `hubs` + latest non-empty sorted `hud_timeline` entry, validates via `validate_hub_entry`, syncs `canvas_hub` -> `hud_position`), explicit `zones_json`/`tripwires_json` -> `ScenarioManager` mapping (`points -> polygon`, `max_occupancy -> capacity_limit`, `dwell_threshold_sec -> dwell_threshold`, `zone_type` -> `category_filter` except `"general"`/`"default"` -> `""`, `[pt1, pt2] -> line_segment` flipping `[pt2, pt1]` when `pos == "OUT"` & `neg == "IN"` and setting `bidirectional=False` when one direction label is empty), and live `sm.apply_to_stream_manager(mgr)` application.
- [x] **dashboard/routers/videos.py**: Inject `db: Optional[TrackerDB] = Depends(get_db)` and `sm: Optional[ScenarioManager] = Depends(get_scenario_mgr)` on `POST /api/videos/{filename}/add_as_camera`, resolve promoted `overlays` before `pool.add_camera(..., overlays=overlays)` when `copy_hubs=True`, promote zones/tripwires onto `sm` + live `mgr` after `add_camera` succeeds when `copy_scenarios=True`, and return `copied_hubs_count`, `copied_zones_count`, and `copied_tripwires_count`.
- [x] **dashboard/static/partials/modals/video_modals.html** & **dashboard/static/js/video_feed_modal.js**: Add compact `#feed-customizations-section` inside `#modal-feed-promotion` with `#feed-copy-hubs-checkbox` and `#feed-copy-scenarios-checkbox`; on `openModal(filename, videoPath)` reset state and async-fetch `GET /api/video-scenarios/{filename}` (guarded by `currentPromotionFilename === filename`), auto-checking boxes when saved items exist (unchecked + disabled `"None saved"` when `0`), and forward `copy_hubs` / `copy_scenarios` in the `POST` body without touching `video_library.js`.
- [x] **tests/test_step2_session9_video_promotion.py**: Add isolated `TemporaryDirectory` unit, `TestClient`, and Node VM tests verifying canonical `hud_timeline` static snapshot resolution, `zones_json`/`tripwires_json` -> `ScenarioManager` field mapping, opt-in checked vs unchecked promotion via `POST /api/videos/{filename}/add_as_camera` (including live `StreamManager` overlays & zones/tripwires), and `VideoFeedModal` async fetch/checkbox/isolation UX.
- [x] **Real-browser UI verification**: Verify `#videos` `#modal-feed-promotion` customization checkboxes and `#live` `#modal-camera-manager` discovery badges render without layout/console errors in headless Chrome via `diagnose.py probe run spa_nine_tab_cdp_probe`.

Verifier: `.venv/bin/python -m unittest tests.test_step2_session9_video_promotion tests.test_video_batch_feed_ui tests.test_step4_session6_zones_hub_styling_and_video_studio tests.test_step3_architecture_budgets`

---

## Milestone 3: Full Stdlib ONVIF SOAP, Passive LAN Vendor Detection, Presets, Seam Probe & Sign-Off (`OBS-173`, `AUD-30`)

- [ ] **intelligent_tracker/discovery/onvif.py** & **intelligent_tracker/discovery/onvif_soap.py**: Fix `WS_DISCOVERY_PROBE_XML` `wsa:Action` (`2005/04`), add `build_ws_discovery_probe_xml()` with fresh `uuid4` `MessageID`, send multi-NIC `IP_MULTICAST_IF` probes with safe fallback, switch `_collect_onvif_responses()` to `time.monotonic()`, and parse `XAddrs`/`Scopes` via namespace-aware `xml.etree.ElementTree`. Create stdlib `onvif_soap.py` (`< 260L`) implementing WS-Security `UsernameToken` SHA-1 Digest + HTTP Digest fallback, URL scheme/SSRF validation, `GetDeviceInformation`, `GetCapabilities` (Media `XAddr`), `GetProfiles`, `GetStreamUri` (main + sub RTSP URIs), and `probe_onvif_device_details()` with strict `uri_redaction.py` credential scrubbing.
- [ ] **intelligent_tracker/discovery/vendor_beacons.py**, **intelligent_tracker/discovery/scanner.py**, & **intelligent_tracker/discovery/__init__.py**: Implement bounded stdlib UDP vendor detection (`< 260L`, `time.monotonic()`, safe `OSError` bind fallback) for Hikvision SADP (`37020`), Dahua (`37810`), XMeye/HiSilicon NetIP (`34569`), Tuya LAN (`6666`/`6667`), and V380/Vue990/Beken/Ingenic P2P LAN beacons with `p2p_only` and actionable `go2rtc` bridge / OpenIPC / Thingino guidance; wire `include_vendor_beacons: bool = True` into `discover_all_cameras()` with IP-level deduplication/merge.
- [ ] **intelligent_tracker/discovery/presets.py**, **dashboard/routers/camera_discovery.py**, **dashboard/routers/cameras.py**, **dashboard/static/js/camera_form_helpers.js**, **dashboard/static/js/camera_discovery.js**, & **dashboard/static/partials/modals/camera_modals.html**: Add `xmeye`, `openipc`, and `thingino` presets (standard `rtsp://user:pass@host:port/path` for unified redaction parity) in backend & frontend; expose `POST /api/cameras/onvif/probe` via compact `camera_discovery.py` router mounted in 2 lines on `cameras.py` (`<= 330L`); render ONVIF model/stream details and P2P `go2rtc` bridge guidance tags in `.discovered-device-card` (`camera_discovery.js <= 335L`).
- [ ] **tests/test_step2_session9_onvif_and_beacons.py** & **.diagnostics/probes/discovery_onvif_and_video_promotion_probe.py**: Add mocked protocol unit & `TestClient` tests (WS-Discovery XML `2005/04` + fresh `MessageID` + multi-NIC + namespace `XAddrs`/`Scopes`, ONVIF SOAP Digest & HTTP Digest 401 + zero credential leaks, Hikvision/Dahua/XMeye/Tuya/V380 UDP parsers, `xmeye`/`openipc`/`thingino` Python + Node VM preset parity) and a workspace seam probe exercising real `CameraPool` + `TrackerDB` + `ScenarioManager` discovery matching, video promotion, and ONVIF/beacon parsing end-to-end.
- [ ] **Verification, Observations & Architecture Sync**: Run `diagnose.py audit`, `diagnose.py scan --path intelligent_tracker dashboard scripts`, `diagnose.py surface --verify --strict`, `diagnose.py probe run discovery_onvif_and_video_promotion_probe`, `diagnose.py probe run spa_nine_tab_cdp_probe`, full `unittest discover tests`, and Sphinx `-W`; resolve `OBS-177`, `OBS-172`, and `OBS-173` via `diagnose.py observations resolve --id <ID> --resolution "..." --commit <sha> --path .` (verifying none stay open via `diagnose.py observations list --path .`), and update `docs/architecture/CURRENT_ARCHITECTURE.md` §17 with Step 2 contracts.
- [ ] **CHANGELOG.md**: Record milestone completion via `diagnose.py changelog add --plan step_2_session9_discovery_video_promotion_and_onvif --no-commit-hint --title "Add discovery already-added badges, opt-in video customization promotion, and stdlib ONVIF/vendor LAN discovery"`.

Verifier: `.venv/bin/python -m unittest tests.test_step2_session9_onvif_and_beacons tests.test_discovery tests.test_step1_session9_credentials_backend tests.test_step2_session9_discovery_matching tests.test_step2_session9_video_promotion`

---

## Scenario Combinations Matrix

| Scenario | Inputs / Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Normalized IP/RTSP Match (`OBS-177`)** | Configured `rtsp://admin:****@192.168.101.44/stream1`; scan returns `rtsp://192.168.101.44:554/live` | `already_added=true`, `matched_camera_id` & `matched_camera_name` populated; `.badge-already-added` rendered on card | `test_step2_session9_discovery_matching.py` |
| **USB `"real"` / Index / Name Match (`OBS-177`)** | Configured camera with `source="real"`, `_resolved_source=0`, `device_name="USB2.0 UVC"`; scan returns USB index `0` | `already_added=true` matched via resolved index or normalized `device_name`; card stays visible with badge | `test_step2_session9_discovery_matching.py` |
| **Video Promotion With Customizations (`OBS-172`)** | Video has `hubs_json`, `hud_timeline_json`, `zones_json`, `tripwires_json`; submit `VideoFeedModal` with both checkboxes checked | New live camera persists validated static snapshot `overlays.hubs` + `ScenarioManager` zones/tripwires applied to live `StreamManager` | `test_step2_session9_video_promotion.py` & `discovery_onvif_and_video_promotion_probe` |
| **Video Promotion Opt-Out & Empty Metadata (`OBS-172`)** | Uncheck boxes (or video has no saved metadata) and submit `POST /api/videos/{fn}/add_as_camera` | Bare live camera created with `copied_hubs_count=0`, `copied_zones_count=0`, `copied_tripwires_count=0`; legacy callers unaffected | `test_step2_session9_video_promotion.py` |
| **ONVIF WS-Discovery & SOAP Digest (`OBS-173`, `AUD-30`)** | Run `probe_onvif_devices()` and `POST /api/cameras/onvif/probe` against mocked ONVIF XML + 401 HTTP Digest / WS-Security | `wsa:Action` uses `2005/04`, fresh `uuid4` `MessageID`, multi-NIC sockets, namespace-aware `XAddrs`, real manufacturer/model/main+sub URIs, zero leaked passwords | `test_step2_session9_onvif_and_beacons.py` |
| **Passive/Active LAN Vendor Beacons (`OBS-173`)** | Receive Hikvision SADP (`37020`), Dahua (`37810`), XMeye (`34569`), Tuya (`6666/6667`), or V380/P2P UDP beacons | Parsed vendor/model/IP with IP-level dedup; P2P-only devices display `go2rtc` bridge / OpenIPC / Thingino guidance badge | `test_step2_session9_onvif_and_beacons.py` |

---

## Verification Commands (OS-Agnostic)

```text
diagnose.py audit --path intelligent_tracker/discovery dashboard/services/camera_discovery_match.py dashboard/services/camera_route_helpers.py dashboard/services/video_promotion_service.py dashboard/routers/camera_discovery.py dashboard/routers/cameras.py dashboard/routers/videos.py dashboard/schemas.py dashboard/camera_pool.py dashboard/static/js/camera_discovery.js dashboard/static/js/camera_form_helpers.js dashboard/static/js/video_feed_modal.js dashboard/static/partials/modals/video_modals.html dashboard/static/partials/modals/camera_modals.html dashboard/static/css/badges.css --max-lines 350 --max-fn-lines 40
diagnose.py tests tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_video_promotion.py tests/test_step2_session9_onvif_and_beacons.py tests/test_discovery.py tests/test_video_batch_feed_ui.py tests/test_step3_architecture_budgets.py
diagnose.py probe run discovery_onvif_and_video_promotion_probe
diagnose.py probe run spa_nine_tab_cdp_probe
diagnose.py scan --path intelligent_tracker dashboard scripts
diagnose.py surface --verify --strict
MPLBACKEND=Agg .venv/bin/python -m unittest discover tests  # Windows: .venv\Scripts\python.exe
.venv/bin/python -m sphinx -W --keep-going documentation/ documentation/_build/html/
```

## Review Gate

Before closing Session 9 Master Roadmap at 100%, a fresh reviewer separate from the author must verify the full Step 2 diff, confirm all modularity budgets (`<= 350L`, `<= 12` methods/class, `<= 40L`/fn, frozen files untouched), confirm zero plaintext credentials across ONVIF probes/presets/logs/APIs, confirm all unit/Node VM/probe/scan/surface/Sphinx gates pass, and confirm `OBS-177`, `OBS-172`, and `OBS-173` are resolved with commit provenance.

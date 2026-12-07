# Backlog: Hardware Camera Index Shift, Warmup Timeout & Hotplug Recovery

## Problem Statement

Empirical DirectShow probing on Windows revealed a hardware-lifecycle failure chain when using `"real"` physical USB cameras alongside virtual camera drivers (`OBS Virtual Camera`, `GoPro Webcam`):

1. When the physical USB UVC camera (`USB2.0 UVC PC Camera`) stalls during cold initialization (`>8s` warmup) or drops off the USB bus, Windows DirectShow re-enumerates `OBS Virtual Camera` into index `0`.
2. Any already-created `VideoSource` (`intelligent_tracker/video/capture_worker.py`) or `StreamManager` (`mgr._resolved_source = 0`) that cached the resolved integer `0` continues opening and reconnecting to index `0` (`OBS Virtual Camera`) without re-checking `CameraDeviceHandler.get_device_infos()`, and `probe_camera_test_request` reuses that active pool snapshot via `_find_active_pool_snapshot`.
3. `POST /api/cameras/{id}/release` (`dashboard/routers/camera_diagnostics.py`) resolves stale `mgr._resolved_source` (`0`) first and accepts `dev_info` even when `is_virtual=True`, binding or recovering `OBS Virtual Camera` for a `"real"` camera channel.
4. `DEFAULT_CAMERA_PROBE_TIMEOUT_S = 8.0` (`intelligent_tracker/camera_probe_guard.py`) and single-frame `test_read` (`intelligent_tracker/camera_device.py`) reject cold USB UVC sensors that take `>8s` or emit dark warmup frames on initial open.
5. `HardwareWatcher` (`dashboard/services/hardware_watcher.py`) does not watch `PROBE_TIMEOUT` and consumes `self._baseline = current` on the first failed tick, so starting the server with the camera unplugged and plugging it in later fails to auto-recover.

## Milestone 1: Physical-Only Binding, Warmup & Hotplug Recovery

- [x] **intelligent_tracker/video/capture_worker.py**: Preserve logical source intent (`'real'`/`device_name`) alongside the resolved integer index in `VideoSource`; before opening or reconnecting a `'real'` webcam index, verify via `CameraDeviceHandler.get_device_infos()` that the target index is still non-virtual (re-resolving or failing offline instead of silently opening `OBS Virtual Camera` at index `0`).
- [x] **intelligent_tracker/camera_device.py**: In `open_camera(..., test_read=True)`, drain up to `5–8` warmup frames (bounded by `~2s`) when `cap.read()` returns a black frame during USB sensor warmup before discarding `CAP_DSHOW`, and avoid falling back to a virtual device when opening a physical index (keep `<= 337L` or extract helper to `intelligent_tracker/camera_device_enum.py`).
- [x] **intelligent_tracker/camera_probe_guard.py**: Raise `DEFAULT_CAMERA_PROBE_TIMEOUT_S` from `8.0s` to `15.0s` (still overridable via `IT_CAMERA_PROBE_TIMEOUT_S`) to accommodate cold USB UVC sensor initialization observed at `>8s` on Windows.
- [x] **dashboard/routers/camera_diagnostics.py**: In `_resolve_release_target()` and `_probe_and_recover_released_device()`, reject `dev_info` with `is_virtual=True` when the camera's configured source is `'real'`/`'physical'` so `POST /release` never binds or marks `OBS Virtual Camera` online.
- [x] **dashboard/services/hardware_watcher.py**: Add `PROBE_TIMEOUT` to `WATCHED_ERROR_CODES`, and add a configurable settle delay / bounded retry backoff after a newly attached device appears (so a camera still warming up on the first tick is retried instead of permanently consumed by `self._baseline = current`).
- [x] **tests/test_step1_session4_camera_recovery.py & tests/test_step1_session5_rbac_di_and_watcher.py**: Add regression tests covering DirectShow index-0 shift to `OBS Virtual Camera` on reconnect and `POST /release`, warmup frame drain, `PROBE_TIMEOUT` watching, and delayed hotplug retry.

## Scenario Combinations Matrix

| Scenario | Trigger / Hardware State | Expected Behavior |
|---|---|---|
| Physical USB at index `0` | `USB2.0 UVC PC Camera` enumerated at `#0`, `OBS Virtual Camera` at `#1` | `"real"` resolves to `#0`, streams and tests `USB2.0 UVC PC Camera` |
| Index `0` shifts to virtual | `USB2.0 UVC PC Camera` drops off bus; `OBS Virtual Camera` shifts to `#0` | `VideoSource` reconnect and `POST /release` refuse virtual `#0` and mark channel `offline` / `NO_PHYSICAL_CAMERA_AVAILABLE` |
| Unplugged boot -> hotplug | Server boots unplugged (`NO_PHYSICAL_CAMERA_AVAILABLE` or `PROBE_TIMEOUT`), user plugs USB cam | `HardwareWatcher` detects attach, retries with bounded warmup backoff, and recovers `usb_0` to `online` |
| Cold UVC black warmup frames | Sensor outputs dark frames for `1–2s` on first `CAP_DSHOW` open | `open_camera` drains warmup frames cleanly instead of failing or falling back to `MSMF`/`CAP_ANY` |

## Verification

```bash
python -m unittest tests.test_camera_device tests.test_camera_resolver tests.test_camera_diagnostics tests.test_step1_session4_camera_recovery tests.test_step1_session5_rbac_di_and_watcher
```

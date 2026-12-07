.. _enterprise_hub_integration:

Enterprise Cloud Hub Integration & Edge Protocol
================================================

This document specifies the integration architecture between the edge microservice (**intelligent_tracker**) and the central enterprise cloud management platform (**davtoh/enterprise-website**).

Overview & System Architecture
------------------------------

When deployed in physical environments (retail stores, warehouses, checkpoints, or corporate campuses), **intelligent_tracker** functions as an autonomous Edge AI Vision appliance. It handles local camera acquisition, high-framerate multi-object inference, Re-ID feature extraction, and spatial rules, while synchronizing with the central Enterprise Cloud Hub:

.. code-block:: text

    +-------------------------------------------------------+
    | Edge Vision Node (intelligent_tracker)                |
    | - RTSP/USB Acquisition & Multi-Camera Pool            |
    | - YOLOv8/v11 + OSNet Re-ID + Spatial Engine           |
    | - Embedded SQLite (TrackerDB) with Offline Cache      |
    | - FastAPI Daemon: MJPEG Streaming & Telemetry REST    |
    +-------------------------------------------------------+
           |                    ^                   ^
           | (Outbound Webhook) | (Range Requests)  | (Delta Sync)
           v                    v                   v
    +-------------------------------------------------------+
    | Enterprise Cloud Hub (enterprise-website)             |
    | - /api/v1/security/events/ (HMAC-SHA256 Webhook)      |
    | - /api/v1/gallery/stream/ (Zero-Copy Proxy)           |
    | - /api/v1/security/stream/telemetry/ (Canvas Overlay) |
    | - /api/v1/security/whitelist/ (ETag Delta Sync)       |
    | - /api/v1/security/access/ (Outbox Ingestion)         |
    +-------------------------------------------------------+

1. Edge-to-Hub Security Webhooks (HMAC-SHA256)
-----------------------------------------------

Critical security events (perimeter intrusions, tripwire crosses, restricted identity sightings, occupancy spikes) are delivered in real-time to the Hub:

* **Endpoint:** ``POST /api/v1/security/events/``
* **Authentication:** HMAC-SHA256 signature transmitted in the ``X-Tracker-Signature`` HTTP header.
* **Algorithm:** The hex digest of the HMAC computed over the raw UTF-8 JSON request body using the shared site secret:

.. code-block:: python

    import hmac
    import hashlib

    def compute_signature(secret: str, body_bytes: bytes) -> str:
        return hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()

* **Standardized Webhook Payload:**

.. code-block:: json

    {
      "event_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
      "event_type": "IntrusionAlert",
      "site_id": 1,
      "camera_id": "cam_01",
      "timestamp": "2026-10-28T14:30:00Z",
      "severity": "critical",
      "zone_id": "vault_perimeter",
      "entity_name": "Unknown Suspect",
      "snapshot_base64": "/9j/4AAQSkZJRgABAQ...",
      "metadata": {
        "confidence": 0.94,
        "dwell_time": 8.5,
        "ground_pos": [4.2, 12.8]
      }
    }

2. Zero-Copy Video Evidence Streaming (HTTP 206)
-------------------------------------------------

To prevent duplicating large MP4 files across WAN links, video clips remain stored on the local edge disk:

* **Edge Endpoint:** ``GET /videos/{filename}``
* **Range Request Support:** Served via Starlette ``FileResponse``, supporting standard HTTP ``Range: bytes=start-end`` headers and returning ``HTTP 206 Partial Content``.
* **Hub Streaming Reverse Proxy:** The Hub exposes ``GET /api/v1/gallery/stream/<video_id>/`` which transparently proxies Range requests to the edge node, allowing operators on the central web console to scrub and seek through edge recordings without public LAN exposure.

3. Live Stream Proxy, Multiview WebSocket & HTTP Telemetry
----------------------------------------------------------

* **MJPEG Live Feed:** ``GET /stream/{camera_id}`` generates continuous ``multipart/x-mixed-replace; boundary=frame`` frames (preserved for 1x1 focus, legacy proxies, and degraded fallback).
* **Multiview Thumbnail Multiplexer:** ``WS /ws/multiview`` streams FPS-capped downscaled JPEG thumbnails for grid views over a single binary WebSocket per client tab. See :ref:`multiview_streaming` for the 16-byte binary header specification, JSON control frames, reverse-proxy TLS/HTTP/2 recipes, and fallback limits.
* **WebSocket Origin & Token Security:** Both ``/ws/multiview`` and ``/ws/{camera_id}`` enforce same-origin or ``ALLOWED_ORIGINS`` checks before ``accept()`` (closing unauthorized origins with ``1008``). Set ``MULTIVIEW_TOKEN_SECRET`` to require short-lived HMAC-SHA256 ``?token=`` query credentials (``exp`` <= 300 s) for cross-origin Hub embeds, and configure ``FORWARDED_ALLOW_IPS`` when running behind a reverse proxy.
* **REST Telemetry Snapshot:** ``GET /api/cameras/{camera_id}/telemetry`` returns the current detection bounding boxes and tracking states for central HTML5 Canvas overlays:

.. code-block:: json

    {
      "camera_id": "cam_01",
      "status": "online",
      "fps": 29.8,
      "resolution": "1920x1080",
      "active_tracks": [
        {
          "id": 14,
          "bbox": [320, 180, 510, 640],
          "centroid": [415.0, 410.0],
          "ground_pos": [3.5, 8.2],
          "velocity": [0.15, -0.02],
          "label": "person",
          "confidence": 0.92,
          "dwell_time": 14.2,
          "entity_name": "Alice Johnson",
          "category": "vip"
        }
      ],
      "zones": [
        {
          "name": "Entrance Lobby",
          "occupancy": 3,
          "capacity_limit": 10
        }
      ],
      "tripwires": []
    }

4. Offline-First Cache Schema & Local Whitelist
-----------------------------------------------

To ensure autonomous gate operation during WAN outages, the local SQLite database (``TrackerDB``) maintains an offline mirror of authoritative credentials synchronized from the Hub:

* **Sync State Tracking (``tracker_sync_state``):** Tracks ``last_etag``, ``last_sync_timestamp``, and ``active_whitelist_count``.
* **Local Whitelist (``local_whitelist``):** Stores normalized license plates, pre-computed 512-d Re-ID embeddings, clearance tiers (``VIP``, ``STAFF``, ``CONTRACTOR``, ``VISITOR``, ``RESTRICTED``, ``BANNED``), validity windows (``valid_from``, ``valid_until``), and ban flags.
* **Offline Access Outbox (``offline_access_queue``):** Buffers gate access events when offline, flushing them to ``POST /api/v1/security/access/`` upon WAN restoration.

5. Edge VMS Dashboard Modernization
-----------------------------------

The edge web dashboard (``/``) is upgraded to provide matching ergonomics and responsiveness:

* **Fully Responsive Navigation:** Auto-scrolling horizontal tab bar with snap scrolling on mid screens and a slide-out hamburger drawer on mobile/tablet viewports (<1024px).
* **Standardized Modal Dialog Architecture:** Fixed headers, sticky action footers, and scrollable body containers with CSS scroll chaining containment (``overscroll-behavior: contain``), preventing form overflow across all screen sizes.
* **Elimination of Cumbersome Alert Prompts:** Replaced sequential browser ``prompt()`` and ``confirm()`` alert chains with dedicated in-page modal forms (Zone Builder, Tripwire Builder, Homography Calibration, Spatial Topology Transitions, Entity Quick-Enroll) and non-blocking toast notifications.
* **Bidirectional Hash Routing:** Synchronizes active tabs and dialog states to the URL (``#live``, ``#videos``, ``#gallery``, ``#cameras``), preserving deep links and browser Back/Forward navigation.
* **Foolproof Stream Reconnect:** Automatic detachment and clean reconnection of MJPEG streams on tab switching, eliminating broken image states.

6. Hub-to-Edge Delegated RBAC Tokens & Rolling CMAF DVR Endpoints
-----------------------------------------------------------------

To support least-privilege multi-operator administration and instant browser timeshift playback from both the local edge dashboard and an upstream Enterprise Hub, the edge node exposes centralized RBAC authentication and Rolling CMAF/fMP4 DVR streaming (``ADR-24``).

Hub-to-Edge Delegated RBAC Tokens (``TRACKER_SHARED_SECRET``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

All mutating administrative and configuration endpoints require the ``ADMIN`` role, while read-only monitoring, telemetry, and DVR playback routes are accessible to ``VIEW`` clients (default anonymous role unless ``auth.require_login_for_view`` is enabled in ``configs/app_settings.yaml``).

When an Enterprise Hub proxies or embeds an edge operator session, it mints a short-lived HMAC-SHA256 delegated bearer token signed with ``TRACKER_SHARED_SECRET``:

.. code-block:: text

   Authorization: Bearer <base64url(payload_json)>.<hex_hmac_sha256>

Where ``payload_json`` contains:

.. code-block:: json

   {
     "sub": "hub-operator@enterprise.example",
     "role": "ADMIN",
     "iss": "enterprise-hub",
     "exp": 1764694800
   }

The edge node verifies the signature in constant time (``hmac.compare_digest``), rejects expired tokens (``exp < now``), and grants ``ADMIN`` or ``VIEW`` scope without requiring a separate local password login.

CLI operator commands (``intelligent-tracker-ctl`` and ``intelligent-tracker ask``) accept the same delegated token via ``--token`` / ``IT_AUTH_TOKEN`` (or local session login via ``--password`` / ``IT_AUTH_PASSWORD`` with automatic ``it_session`` + ``X-CSRF-Token`` handling):

.. code-block:: bash

   intelligent-tracker-ctl --url "$APP_URL" --token "$IT_AUTH_TOKEN" list
   intelligent-tracker-ctl --url "$APP_URL" --token "$IT_AUTH_TOKEN" record start cam_01 --no-layers

Rolling CMAF/fMP4 DVR Endpoints
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Active camera recordings stream into a bounded rolling CMAF/fMP4 HLS ring (``data/videos/.dvr/<dvr_id>/``) containing an initialization segment (``init.mp4``), 2-second media fragments (``seg_*.m4s``), and an atomically updated HLS playlist (``index.m3u8``). On recording stop, the surviving ring segments are losslessly remuxed (``-c copy -movflags +faststart``) into a standard H.264 ``.mp4`` archive.

* ``GET /api/dvr/sessions``: Lists active and recently finalized DVR sessions with window bounds (``window_start_sec``, ``window_end_sec``, ``duration_s``), storage usage, and playlist URL.
* ``GET /api/dvr/{dvr_id}/manifest``: Returns live DVR metadata, segment count, cap utilization, and CMAF playlist URI for a specific session.
* ``GET /api/dvr/{dvr_id}/hls/{asset}``: Serves ``index.m3u8`` (``application/vnd.apple.mpegurl``), ``init.mp4`` (``video/mp4``), and ``seg_*.m4s`` (``video/iso.segment``) with strict filename/path-traversal validation.
* ``POST /api/cameras/{camera_id}/seek``: Requests a thread-safe seek (``{"offset_sec": <float>}``) on seekable file-backed live streams, resetting zone/tripwire state on jump.



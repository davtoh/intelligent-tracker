#!/usr/bin/env python3
"""Intelligent Tracker — Dashboard ASGI Server Launcher.

Starts the Uvicorn ASGI server with defensive reload configurations:
- Constrains file watching to 'dashboard' and 'intelligent_tracker' source directories.
- Explicitly excludes 'data/*', 'logs/*', and SQLite '*.db*' files from triggering reload loops.
- Supports HOST, PORT, and RELOAD environment variables, or CLI options (--host, --port, --local, --no-reload).
"""

import argparse
import os
from pathlib import Path
from typing import Any
import uvicorn

from dashboard.services import process_supervisor
from dashboard.services.debug_session import prepare_debug_session_env


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Return True if host refers exclusively to a local loopback interface."""
    return str(host or "").strip().lower() in _LOOPBACK_HOSTS


def _add_auth_args(parser: argparse.ArgumentParser) -> None:
    """Register RBAC authentication mode CLI flags."""
    parser.add_argument(
        "--super-user",
        action="store_true",
        help="Start in super-user ADMIN mode (loopback-only unless --allow-remote-superuser is set).",
    )
    parser.add_argument(
        "--allow-remote-superuser",
        action="store_true",
        help="Explicitly allow --super-user on non-loopback hosts (unsafe on untrusted networks).",
    )
    parser.add_argument(
        "--auth-mode",
        choices=("enforce", "superuser"),
        default=None,
        help="Explicit RBAC auth mode ('enforce' fail-closed VIEW default, or 'superuser').",
    )


def _add_debug_args(parser: argparse.ArgumentParser) -> None:
    """Register isolated debug session CLI flags."""
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Run in isolated debug mode (data/debug_session/, DEBUG logs, faulthandler, structured error events).",
    )
    parser.add_argument(
        "--clean-debug",
        action="store_true",
        help="Wipe existing debug session directory before booting in --debug mode.",
    )
    parser.add_argument(
        "--debug-dir",
        type=str,
        default=None,
        help="Custom debug session directory (default: TRACKER_DEBUG_DIR or data/debug_session).",
    )
    parser.add_argument(
        "--debug-observations",
        action="store_true",
        help="Enable local-only Frontier debug observation connector & HUD (FRONTIER_DEBUG_OBSERVATIONS=1).",
    )
    parser.add_argument(
        "--asyncio-debug",
        action="store_true",
        help="Opt-in to PYTHONASYNCIODEBUG=1 during --debug sessions (disabled by default to avoid loop overhead).",
    )
    parser.add_argument(
        "--verbose-console",
        action="store_true",
        help="Emit Uvicorn/console DEBUG logs to terminal during --debug (default keeps console at INFO).",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the dashboard server launcher."""
    parser = argparse.ArgumentParser(
        description="Run the Intelligent Tracker Dashboard ASGI Server."
    )
    parser.add_argument("--host", type=str, default=None, help="Bind interface host (default: HOST env or 0.0.0.0).")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: PORT env or 8000).")
    parser.add_argument(
        "--local",
        action="store_true",
        help="Bind exclusively to localhost (127.0.0.1) to avoid kernel spinlock deadlocks on secondary NICs.",
    )
    parser.add_argument("--reload", dest="reload", action="store_true", default=None, help="Enable auto-reload.")
    parser.add_argument("--no-reload", dest="reload", action="store_false", help="Disable auto-reload.")
    parser.add_argument("--demo", action="store_true", help="Enable opt-in demo scenarios (configs/alert_demo.yaml).")
    _add_auth_args(parser)
    _add_debug_args(parser)
    return parser.parse_args(argv)


def resolve_auth_mode_for_server(
    args: argparse.Namespace,
    host: str,
    debug_active: bool,
) -> tuple[str, str]:
    """Resolve (host, auth_mode) enforcing loopback guard for superuser and --debug isolation."""
    super_user = bool(getattr(args, "super_user", False))
    allow_remote = bool(getattr(args, "allow_remote_superuser", False))
    explicit_mode = getattr(args, "auth_mode", None)

    if super_user and explicit_mode == "enforce":
        raise SystemExit("Error: --super-user cannot be combined with --auth-mode enforce.")

    resolved_host = host
    if debug_active and not getattr(args, "host", None) and not getattr(args, "local", False) and not allow_remote:
        resolved_host = "127.0.0.1"

    if explicit_mode == "enforce":
        mode = "enforce"
    elif super_user or explicit_mode == "superuser":
        mode = "superuser"
    elif debug_active:
        mode = "superuser" if (is_loopback_host(resolved_host) or allow_remote) else "enforce"
    else:
        env_mode = os.getenv("IT_AUTH_MODE", "enforce").strip().lower()
        mode = "superuser" if env_mode == "superuser" else "enforce"

    if mode == "superuser" and not is_loopback_host(resolved_host) and not allow_remote:
        raise SystemExit(
            f"Refusing to start in superuser mode on non-loopback host '{resolved_host}'. "
            "Pass --local (127.0.0.1) or --allow-remote-superuser."
        )
    return resolved_host, mode


def resolve_config(args: argparse.Namespace) -> tuple[str, int, bool]:
    """Resolve bind host, port, and reload flag from CLI args and environment."""
    if args.local:
        host = "127.0.0.1"
    elif args.host:
        host = args.host
    else:
        host = os.getenv("HOST", "0.0.0.0")

    if args.port is not None:
        port = args.port
    else:
        port = int(os.getenv("PORT", "8000"))

    if args.reload is not None:
        reload = args.reload
    else:
        reload = os.getenv("RELOAD", "true").lower() in ("1", "true", "yes")

    return host, port, reload


def preflight_port_check(port: int, host: str = "0.0.0.0") -> bool:
    """Verify port availability before launching Uvicorn; auto-reclaim if occupied by stale tracker."""
    if process_supervisor.check_port_available(port, host=host):
        return True

    pids = process_supervisor.find_port_listeners(port)
    pids_desc = f"PID(s): {pids}" if pids else "unknown process"
    print(f"  [Port Pre-Flight] Port {port} is occupied ({pids_desc}). Attempting auto-reclaim...")

    if process_supervisor.reclaim_port(port, force=False):
        print(f"  [Port Pre-Flight] Successfully reclaimed port {port}.")
        return True

    print(f"  [Port Pre-Flight] Warning: Port {port} could not be automatically reclaimed. Startup may fail.")
    return False


def _configure_debug_env(args: argparse.Namespace) -> tuple[bool, dict[str, str]]:
    """Apply CLI debug/observation flags to environment and return (debug_active, debug_env)."""
    if args.debug_observations:
        os.environ["FRONTIER_DEBUG_OBSERVATIONS"] = "1"
    if getattr(args, "verbose_console", False):
        os.environ["IT_VERBOSE_CONSOLE"] = "1"
    if getattr(args, "asyncio_debug", False):
        os.environ["IT_ASYNCIO_DEBUG"] = "1"
    debug_active = bool(args.debug or args.clean_debug)
    debug_env: dict[str, str] = {}
    if debug_active:
        debug_dir = Path(args.debug_dir) if args.debug_dir else None
        debug_env = prepare_debug_session_env(
            debug_dir,
            clean=bool(args.clean_debug),
            asyncio_debug=bool(getattr(args, "asyncio_debug", False)),
        )
    return debug_active, debug_env


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for intelligent-tracker-server."""
    args = parse_args(argv)
    if args.demo:
        os.environ["IT_LOAD_DEMO_SCENARIOS"] = "1"
    debug_active, debug_env = _configure_debug_env(args)
    host, port, reload = resolve_config(args)
    host, auth_mode = resolve_auth_mode_for_server(args, host, debug_active)
    os.environ["IT_AUTH_MODE"] = auth_mode

    print("=== Starting Intelligent Tracker Dashboard ===")
    print(f"  Target: http://{host}:{port}")
    print(f"  Auth  : {auth_mode}")
    print(f"  Reload: {reload} (directories: dashboard/, intelligent_tracker/)")
    if debug_active:
        print(f"  [DEBUG] Session dir : {debug_env.get('TRACKER_DEBUG_DIR')}")
        print(f"  [DEBUG] Clean start : {bool(args.clean_debug)}")
        print("  [DEBUG] Inspector   : python scripts/debug_inspect.py")
    if os.getenv("FRONTIER_DEBUG_OBSERVATIONS") == "1":
        print("  [DEBUG] Observations: enabled (/api/diagnostics/*, loopback only)")

    process_supervisor.assign_to_job_object()
    preflight_port_check(port, host=host)

    uvicorn_kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "reload": reload,
        "log_level": "debug" if (debug_active and getattr(args, "verbose_console", False)) else "info",
        "proxy_headers": True,
    }
    forwarded_allow_ips = os.getenv("FORWARDED_ALLOW_IPS", "").strip()
    if forwarded_allow_ips:
        # Trusted-proxy constraint: specify explicit proxy IPs only (never "*"),
        # because proxy_headers=True lets trusted peers rewrite scope["client"].
        # /api/diagnostics/* additionally rejects forwarding headers as defense-in-depth.
        uvicorn_kwargs["forwarded_allow_ips"] = forwarded_allow_ips
    if reload:
        uvicorn_kwargs["reload_dirs"] = ["dashboard", "intelligent_tracker"]
        uvicorn_kwargs["reload_excludes"] = ["data/*", "logs/*", "*.db*", "*.sqlite*", ".diagnostics/*"]

    uvicorn.run("dashboard.app:app", **uvicorn_kwargs)


if __name__ == "__main__":
    main()

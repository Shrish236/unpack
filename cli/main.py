"""Command-line interface for Unpack (session observability watcher, server setup, and read-only MCP)."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import DEFAULT_SERVER_URL
from .kiro.commands import _cmd_status as _cmd_kiro_status
from .kiro.commands import dispatch_kiro_command, register_kiro_subparser
from .kiro.install import install_watcher_service, uninstall_watcher_service
from .kiro.watcher import DEFAULT_POLL_SECONDS
from .server_setup import SUPPORTED_HARNESSES, dispatch_server_command, register_server_subparser


def _resolve_install_harness(explicit: str | None) -> str:
    if explicit:
        return explicit.strip().lower()
    if sys.stdin.isatty():
        choices = "/".join(SUPPORTED_HARNESSES)
        while True:
            raw = input(f"Which coding agent harness are you using? [{choices}] (default: kiro): ").strip().lower()
            if not raw:
                return "kiro"
            if raw in SUPPORTED_HARNESSES:
                return raw
            print(f"Please choose one of: {', '.join(SUPPORTED_HARNESSES)}")
    return "kiro"


def _cmd_install(args: argparse.Namespace) -> int:
    harness = _resolve_install_harness(args.harness)
    if harness != "kiro":
        print(
            f"Background watcher support for harness '{harness}' is coming soon; "
            "currently Kiro (`--harness kiro`) is supported.",
            file=sys.stderr,
        )
        return 1

    res = install_watcher_service(
        server_url=args.server,
        token=args.token,
        poll_seconds=args.poll_seconds,
        start_service=not args.no_start,
    )
    print(f"Configured Kiro watcher at {res['config_path']} (server={args.server})")
    if res["service_path"]:
        print(f"Installed background watcher service at {res['service_path']} (started={res['started']})")
    if res["note"]:
        print(f"Note: {res['note']}")
    print("Client watcher is ready. (To run a local Unpack server, use `unpack server setup` + `unpack server up`.)")
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    res = uninstall_watcher_service(remove_config=args.remove_config)
    if res["removed_service"]:
        print(f"Removed background watcher service at {res['service_path']}.")
    else:
        print("No background watcher service found.")
    if res["removed_config"]:
        print("Removed local Kiro watcher config.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    if not hasattr(args, "sessions_dir"):
        args.sessions_dir = None
    return _cmd_kiro_status(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="unpack", description="Unpack AI coding session observability CLI")
    parser.add_argument("--version", action="version", version=f"unpack {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    install_p = subparsers.add_parser(
        "install", help="Install client-side Unpack background watcher for your coding harness"
    )
    install_p.add_argument(
        "--harness",
        choices=list(SUPPORTED_HARNESSES),
        default=None,
        help="Coding agent harness (default: kiro; prompts interactively if omitted)",
    )
    install_p.add_argument(
        "--server",
        default=DEFAULT_SERVER_URL,
        help=f"Unpack server URL (default: {DEFAULT_SERVER_URL})",
    )
    install_p.add_argument("--token", default=None, help="Ingest bearer token (for remote servers)")
    install_p.add_argument(
        "--poll-seconds",
        type=float,
        default=DEFAULT_POLL_SECONDS,
        help=f"Background watcher poll interval in seconds (default: {DEFAULT_POLL_SECONDS})",
    )
    install_p.add_argument(
        "--no-start",
        action="store_true",
        help="Install watcher config/service without starting it immediately",
    )

    uninstall_p = subparsers.add_parser("uninstall", help="Uninstall the background session watcher service")
    uninstall_p.add_argument(
        "--remove-config",
        action="store_true",
        help="Also delete the local watcher config file",
    )

    subparsers.add_parser("status", help="Show local Unpack watcher status")

    register_kiro_subparser(subparsers)
    register_server_subparser(subparsers)

    mcp_p = subparsers.add_parser("mcp", help="Run the read-only Unpack stdio MCP server for analyzer agents")
    mcp_p.add_argument(
        "--readonly",
        action="store_true",
        default=True,
        help="Enforce strictly read-only Postgres queries (always enabled)",
    )
    mcp_p.add_argument("--repo-id", type=int, default=None, help="Scoped repository ID")
    mcp_p.add_argument("--session-id", type=int, default=None, help="Optional scoped session ID")
    mcp_p.add_argument("--max-calls", type=int, default=6, help="Hard MCP tool call budget per run")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "install":
        return _cmd_install(args)
    if args.command == "uninstall":
        return _cmd_uninstall(args)
    if args.command == "status":
        return _cmd_status(args)
    if args.command == "kiro":
        return dispatch_kiro_command(args)
    if args.command == "server":
        return dispatch_server_command(args)
    if args.command == "mcp":
        from server.app.mcp_server import main as mcp_main

        mcp_argv: list[str] = ["--readonly", "--max-calls", str(args.max_calls)]
        if args.repo_id is not None:
            mcp_argv += ["--repo-id", str(args.repo_id)]
        if args.session_id is not None:
            mcp_argv += ["--session-id", str(args.session_id)]
        return mcp_main(mcp_argv)

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

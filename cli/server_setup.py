"""Server-side single-execution setup and launcher (`unpack server setup` / `unpack server up`).

Kept deliberately separate from `unpack install` (the developer-side client watcher/hook)
so moving the Unpack server to a remote host later requires zero duplicate setup.
"""

from __future__ import annotations

import argparse
import base64
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from cli.config import DEFAULT_SERVER_URL

SUPPORTED_HARNESSES = ("kiro", "gemini", "claude", "antigravity")

HARNESS_SERVER_DEFAULTS: dict[str, dict[str, str]] = {
    "kiro": {
        "LLM_BACKEND": "kiro",
        "LLM_MODEL": "claude-haiku-4.5",
        "LLM_EFFORT": "low",
        "ANALYSIS_ENABLED": "true",
    },
    "gemini": {
        "LLM_BACKEND": "gemini",
        "LLM_MODEL": "gemini-3.1-flash-lite",
        "LLM_EFFORT": "",
        "ANALYSIS_ENABLED": "true",
    },
    "antigravity": {
        "LLM_BACKEND": "gemini",
        "LLM_MODEL": "gemini-3.1-flash-lite",
        "LLM_EFFORT": "",
        "ANALYSIS_ENABLED": "true",
    },
    "claude": {
        "LLM_BACKEND": "kiro",
        "LLM_MODEL": "claude-haiku-4.5",
        "LLM_EFFORT": "low",
        "ANALYSIS_ENABLED": "true",
    },
}

_PLACEHOLDER_PREFIXES = ("replace_with_", "CHANGE_ME", "your_")


def _is_placeholder(val: str | None) -> bool:
    if not val or not val.strip():
        return True
    v = val.strip()
    return any(v.startswith(p) for p in _PLACEHOLDER_PREFIXES)


def is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """Return True if a local service is already accepting TCP connections on `host:port`."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def find_running_unpack_postgres_port() -> int | None:
    """If the `unpack-postgres` Docker container is already running, return its mapped host port."""
    if not shutil.which("docker"):
        return None
    try:
        proc = subprocess.run(
            ["docker", "port", "unpack-postgres", "5432/tcp"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if ":" in line:
            try:
                return int(line.rsplit(":", 1)[-1])
            except ValueError:
                continue
    return None


def pick_postgres_port(
    preferred: int = 5432,
    max_scan: int = 20,
    *,
    port_in_use_fn: Callable[[int], bool] | None = None,
    existing_container_port: int | None = None,
) -> int:
    """Use `preferred` (5432) if free; otherwise pick the first available higher port.

    If `unpack-postgres` is already running and mapped to a port, reuse that port.
    """
    if existing_container_port is not None:
        return existing_container_port
    check = port_in_use_fn or is_port_in_use
    for offset in range(max_scan):
        candidate = preferred + offset
        if not check(candidate):
            return candidate
    raise RuntimeError(f"No free TCP port found in range {preferred}..{preferred + max_scan - 1}")


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def _generate_fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def build_server_env(
    *,
    harness: str,
    postgres_port: int,
    base_url: str = DEFAULT_SERVER_URL,
    model: str | None = None,
    api_key: str | None = None,
    effort: str | None = None,
    existing: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build complete `.env` key/values for the chosen harness and Postgres port."""
    existing = existing or {}
    h = harness.strip().lower()
    defaults = HARNESS_SERVER_DEFAULTS.get(h, HARNESS_SERVER_DEFAULTS["kiro"])

    existing_backend = (existing.get("LLM_BACKEND") or "").strip().lower()
    same_backend = not existing_backend or existing_backend == defaults["LLM_BACKEND"]
    existing_model = (existing.get("LLM_MODEL") or "").strip()
    existing_effort = (existing.get("LLM_EFFORT") or "").strip()

    effective_model = (
        model
        if model is not None
        else (existing_model if (same_backend and not _is_placeholder(existing_model)) else defaults["LLM_MODEL"])
    )
    effective_effort = (
        effort
        if effort is not None
        else (existing_effort if (same_backend and existing_effort) else defaults["LLM_EFFORT"])
    )

    out: dict[str, str] = {
        "UNPACK_BASE_URL": base_url,
        "INTERNAL_API_URL": "http://127.0.0.1:8000",
        "POSTGRES_PORT": str(postgres_port),
        "DATABASE_URL": f"postgresql+asyncpg://unpack:unpackpass@localhost:{postgres_port}/unpack",
        "ANALYSIS_ENABLED": defaults["ANALYSIS_ENABLED"],
        "LLM_BACKEND": defaults["LLM_BACKEND"],
        "LLM_MODEL": effective_model,
        "LLM_EFFORT": effective_effort,
        "LLM_MAX_CALLS_PER_DAY": existing.get("LLM_MAX_CALLS_PER_DAY") or "50",
        "DEV_VIEWER_LOGIN": existing.get("DEV_VIEWER_LOGIN") or "local-dev",
        "DATA_DIR": existing.get("DATA_DIR") or "./data",
    }

    if api_key is not None:
        out["LLM_API_KEY"] = api_key
    elif defaults["LLM_BACKEND"] == "kiro":
        out["LLM_API_KEY"] = ""
    else:
        out["LLM_API_KEY"] = existing.get("LLM_API_KEY", "")

    for secret_key in ("SESSION_SECRET", "RENDER_TOKEN_SECRET", "ADMIN_TOKEN"):
        cur = existing.get(secret_key, "")
        if _is_placeholder(cur) or len(cur) < 32:
            out[secret_key] = secrets.token_hex(32)
        else:
            out[secret_key] = cur

    cur_fernet = existing.get("TOKEN_ENCRYPTION_KEY", "")
    if _is_placeholder(cur_fernet) or len(cur_fernet) < 40:
        out["TOKEN_ENCRYPTION_KEY"] = _generate_fernet_key()
    else:
        out["TOKEN_ENCRYPTION_KEY"] = cur_fernet

    return out


def write_env_file(env_path: Path, updates: dict[str, str], *, template_path: Path | None = None) -> Path:
    """Create or update `.env` in-place while preserving comments and unrelated keys."""
    source_lines: list[str] = []
    if env_path.is_file():
        source_lines = env_path.read_text(encoding="utf-8").splitlines()
    elif template_path and template_path.is_file():
        source_lines = template_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for raw in source_lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(raw)

    if remaining:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        for key, val in remaining.items():
            new_lines.append(f"{key}={val}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(env_path)
    return env_path


def _prompt_harness(default: str = "kiro") -> str:
    if not sys.stdin.isatty():
        return default
    choices = "/".join(SUPPORTED_HARNESSES)
    while True:
        raw = input(f"Which coding agent harness are you using? [{choices}] (default: {default}): ").strip().lower()
        if not raw:
            return default
        if raw in SUPPORTED_HARNESSES:
            return raw
        print(f"Please choose one of: {', '.join(SUPPORTED_HARNESSES)}")


def _repo_root_from_cwd(override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if (cwd / "server" / "alembic.ini").is_file():
        return cwd
    # Fall back to package source root when installed editable
    pkg_root = Path(__file__).resolve().parents[1]
    if (pkg_root / "server" / "alembic.ini").is_file():
        return pkg_root
    return cwd


def _wait_for_postgres(port: int, timeout_s: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if is_port_in_use(port):
            return True
        time.sleep(0.5)
    return False


def _cmd_server_setup(args: argparse.Namespace) -> int:
    root = _repo_root_from_cwd(args.project_dir)
    env_path = Path(args.env_file).expanduser() if args.env_file else (root / ".env")
    template_path = root / ".env.example"

    harness = args.harness or _prompt_harness(default="kiro")
    existing = parse_env_file(env_path)

    api_key = args.api_key
    backend_for_harness = HARNESS_SERVER_DEFAULTS[harness]["LLM_BACKEND"]
    if backend_for_harness != "kiro" and not api_key and not existing.get("LLM_API_KEY") and sys.stdin.isatty():
        api_key = input(f"Enter LLM_API_KEY for backend '{backend_for_harness}' (leave blank to set later): ").strip()

    if args.postgres_port is not None:
        pg_port = int(args.postgres_port)
    else:
        existing_container_port = find_running_unpack_postgres_port()
        pg_port = pick_postgres_port(preferred=5432, existing_container_port=existing_container_port)
        if pg_port != 5432 and existing_container_port is None:
            print(f"Note: host port 5432 is already in use; mapped Unpack Postgres to port {pg_port}.")

    env_values = build_server_env(
        harness=harness,
        postgres_port=pg_port,
        base_url=args.base_url,
        model=args.model,
        api_key=api_key,
        effort=args.effort,
        existing=existing,
    )
    write_env_file(env_path, env_values, template_path=template_path)
    print(
        f"Configured {env_path} "
        f"(harness={harness}, backend={env_values['LLM_BACKEND']}, "
        f"model={env_values['LLM_MODEL']}, postgres_port={pg_port})"
    )

    if args.env_only:
        return 0

    proc_env = os.environ.copy()
    proc_env.update(env_values)

    if not args.skip_docker:
        if not shutil.which("docker"):
            print("Warning: docker not found on PATH; skipping `docker compose up -d postgres`.", file=sys.stderr)
        else:
            print(f"Starting Postgres container on localhost:{pg_port}...")
            res = subprocess.run(
                ["docker", "compose", "up", "-d", "postgres"],
                cwd=str(root),
                env=proc_env,
                check=False,
            )
            if res.returncode != 0:
                print("Error: failed to start Postgres container via docker compose.", file=sys.stderr)
                return res.returncode
            if not _wait_for_postgres(pg_port, timeout_s=30.0):
                print(f"Error: Postgres did not become reachable on localhost:{pg_port}.", file=sys.stderr)
                return 1

    if not args.skip_migrate:
        alembic_ini = root / "server" / "alembic.ini"
        if alembic_ini.is_file():
            print("Running database migrations (alembic upgrade head)...")
            res = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "upgrade", "head"],
                cwd=str(root),
                env=proc_env,
                check=False,
            )
            if res.returncode != 0:
                print("Error: alembic migration failed.", file=sys.stderr)
                return res.returncode

    if not args.skip_ui:
        web_dir = root / "web"
        if web_dir.is_dir() and shutil.which("npm"):
            print("Building web dashboard (web/dist)...")
            if not (web_dir / "node_modules").is_dir():
                r_npm = subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=str(web_dir), check=False)
                if r_npm.returncode != 0:
                    print("Warning: `npm ci` failed; skipping UI build.", file=sys.stderr)
            if (web_dir / "node_modules").is_dir():
                r_build = subprocess.run(["npm", "run", "build"], cwd=str(web_dir), check=False)
                if r_build.returncode != 0:
                    print("Warning: `npm run build` failed.", file=sys.stderr)

    print("\nUnpack server setup complete!")
    print("Next steps:")
    print("  1. Start the server (API + dashboard + background worker):  unpack server up")
    print(f"  2. Install the client watcher on your dev machine:          unpack install --harness {harness}")
    if harness == "kiro":
        print(f"  3. Open the local Kiro dashboard:                           {args.base_url.rstrip('/')}/#/kiro")
    return 0


def _cmd_server_up(args: argparse.Namespace) -> int:
    root = _repo_root_from_cwd(args.project_dir)
    env_path = Path(args.env_file).expanduser() if args.env_file else (root / ".env")
    proc_env = os.environ.copy()
    if env_path.is_file():
        for k, v in parse_env_file(env_path).items():
            proc_env.setdefault(k, v)

    api_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "server.app.main:app",
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]
    if args.reload:
        api_cmd.append("--reload")
    worker_cmd = [sys.executable, "-m", "server.app.jobs.worker"]

    print(f"Starting Unpack API + dashboard on http://{args.host}:{args.port} (Ctrl-C to stop)...")
    api_proc = subprocess.Popen(api_cmd, cwd=str(root), env=proc_env)
    worker_proc = subprocess.Popen(worker_cmd, cwd=str(root), env=proc_env)

    def _shutdown(_signum: int, _frame: object) -> None:
        for p in (worker_proc, api_proc):
            if p.poll() is None:
                p.terminate()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        while True:
            api_rc = api_proc.poll()
            worker_rc = worker_proc.poll()
            if api_rc is not None or worker_rc is not None:
                _shutdown(signal.SIGTERM, None)
                break
            time.sleep(0.5)
    finally:
        for p in (worker_proc, api_proc):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

    return int(api_proc.returncode or worker_proc.returncode or 0)


def register_server_subparser(subparsers: argparse._SubParsersAction) -> None:
    srv_p = subparsers.add_parser(
        "server",
        help="Set up and run the Unpack server (API, dashboard, worker, Postgres)",
    )
    ssub = srv_p.add_subparsers(dest="server_command", required=True)

    setup_p = ssub.add_parser(
        "setup",
        help="Single-command server bootstrap (.env secrets, Postgres port, migrations, UI build)",
    )
    setup_p.add_argument(
        "--harness",
        choices=list(SUPPORTED_HARNESSES),
        default=None,
        help="Primary agent harness (prompts interactively if omitted)",
    )
    setup_p.add_argument("--model", default=None, help="Override LLM_MODEL (default: claude-haiku-4.5 for kiro)")
    setup_p.add_argument("--api-key", default=None, help="LLM_API_KEY (not needed for kiro)")
    setup_p.add_argument("--effort", default=None, help="Override LLM_EFFORT (default: low for kiro)")
    setup_p.add_argument("--base-url", default=DEFAULT_SERVER_URL, help="Server base URL (default: http://localhost:8000)")
    setup_p.add_argument("--postgres-port", type=int, default=None, help="Explicit Postgres host port (auto-picked if omitted)")
    setup_p.add_argument("--env-file", default=None, help="Path to .env file (default: <repo>/.env)")
    setup_p.add_argument("--project-dir", default=None, help="Path to Unpack checkout")
    setup_p.add_argument("--env-only", action="store_true", help="Only write .env without starting Docker, migrations, or UI build")
    setup_p.add_argument("--skip-docker", action="store_true", help="Skip `docker compose up -d postgres`")
    setup_p.add_argument("--skip-migrate", action="store_true", help="Skip `alembic upgrade head`")
    setup_p.add_argument("--skip-ui", action="store_true", help="Skip `npm run build` for web/")

    up_p = ssub.add_parser("up", help="Start Unpack API, web dashboard, and background worker together")
    up_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    up_p.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    up_p.add_argument("--reload", action="store_true", help="Enable uvicorn auto-reload")
    up_p.add_argument("--env-file", default=None, help="Path to .env file")
    up_p.add_argument("--project-dir", default=None, help="Path to Unpack checkout")


def dispatch_server_command(args: argparse.Namespace) -> int:
    if args.server_command == "setup":
        return _cmd_server_setup(args)
    if args.server_command == "up":
        return _cmd_server_up(args)
    return 1

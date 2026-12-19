"""CLI subcommands for `unpack kiro ...`."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cli.config import DEFAULT_SERVER_URL

from .install import install_watcher_service, uninstall_watcher_service
from .sessions import (
    discover_v3_sessions,
    get_kiro_home,
    get_unpack_state_dir,
    resolve_repo_for_workspace,
)
from .watcher import (
    DEFAULT_POLL_SECONDS,
    SpoolStore,
    StateStore,
    get_kiro_config_path,
    inspect_session_dir,
    load_kiro_config,
    sync_once,
    watch_loop,
)


def _mask(token: str | None) -> str:
    if not token:
        return "(none)"
    if len(token) <= 8:
        return "***"
    return f"{token[:4]}...{token[-4:]}"


def _api_get_json(server_url: str, path: str, token: str | None = None, timeout_s: float = 15.0) -> dict[str, Any]:
    url = f"{server_url.rstrip('/')}{path}"
    headers = {"Accept": "application/json", "User-Agent": "unpack-cli/0.2"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _api_post_json(
    server_url: str,
    path: str,
    body: dict[str, Any],
    token: str | None = None,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    url = f"{server_url.rstrip('/')}{path}"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "unpack-cli/0.2",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _resolve_session_target(raw: str | None, kiro_dir: Path | None) -> Path | None:
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            return candidate
        sessions, _ = discover_v3_sessions(kiro_dir)
        for s in sessions:
            if s.session_id == raw or s.session_dir.name == raw:
                return s.session_dir
        return None
    sessions, _ = discover_v3_sessions(kiro_dir)
    return sessions[0].session_dir if sessions else None


def _cmd_inspect(args: argparse.Namespace) -> int:
    kiro_dir = Path(args.kiro_dir).expanduser() if args.kiro_dir else None
    target = _resolve_session_target(args.session, kiro_dir)
    if target is None:
        print("No matching Kiro V3 session found.", file=sys.stderr)
        return 1

    data = inspect_session_dir(target, kiro_dir=kiro_dir)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    meta = data["meta"]
    repo = data["repo"]
    repo_label = f"{repo['owner']}/{repo['name']}" if repo else "(non-git workspace)"
    print(f"Kiro session: {meta['session_id'] or target.name}  [{meta['title'] or 'untitled'}]")
    print(f"  Repo:       {repo_label}")
    print(f"  Model:      {meta['model_id'] or '(unknown)'}  |  Agent: {meta['agent_mode'] or 'default'}")
    print(f"  Path:       {target}")
    snap = data["workspace_snapshot_counts"]
    print(
        f"  Workspace:  steering={snap['steering']} skills={snap['skills']} "
        f"mcp={snap['mcp_servers']} specs={snap['specs']}"
    )
    if data["unknown_record_types"]:
        print(f"  Unknown events ignored: {', '.join(data['unknown_record_types'])}")
    print(f"  Turns ({len(data['turns'])}):")
    for item in data["turns"]:
        t = item["turn"]
        t0 = item["tier0"]
        prompt = (t["prompt"] or "(no prompt)").replace("\n", " ")[:90]
        flags = ", ".join(f["flag"] for f in t0["flags"]) or "none"
        entities = ", ".join(e["canonical_key"] for e in t0["entities"]) or "none"
        credits_str = f"{t['credits']:.2f}" if isinstance(t["credits"], (int, float)) else "-"
        print(
            f"    T{t['turn_index']} [{t['stop_reason'] or 'open'}] credits={credits_str} "
            f"tools={t0['total_tool_calls']} (err={t0['failed_tool_calls']}) "
            f"llm={'yes' if t0['should_run_llm'] else 'skip'}"
        )
        print(f"      prompt:   {prompt}")
        print(f"      flags:    {flags}  |  entities: {entities}")
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(
        server_override=args.server,
        token_override=args.token,
        kiro_dir_override=Path(args.kiro_dir).expanduser() if args.kiro_dir else None,
        state_dir_override=Path(args.state_dir).expanduser() if args.state_dir else None,
    )
    repo_filter = getattr(args, "repo", None)
    if repo_filter and "/" not in repo_filter:
        print("--repo must be in owner/name format", file=sys.stderr)
        return 2
    if getattr(args, "reset", False) and not args.dry_run:
        cleared = StateStore(cfg.state_dir).reset(repo_full_name=repo_filter)
        if not repo_filter:
            SpoolStore(cfg.state_dir).clear()
        print(f"Reset local Kiro cursor for {cleared} tracked session(s).")
    report = sync_once(cfg, dry_run=args.dry_run, repo_filter=repo_filter)
    if args.dry_run and args.json:
        print(json.dumps(report.dry_run_payloads, indent=2, ensure_ascii=False))
        return 0
    mode = "dry-run" if args.dry_run else "sync"
    print(
        f"Unpack Kiro {mode}: scanned={report.sessions_scanned} "
        f"sent={report.turns_sent} spooled={report.turns_spooled} "
        f"drained={report.spool_drained} pending_spool={report.spool_remaining}"
    )
    if report.legacy_v2_count:
        print(
            f"Note: found {report.legacy_v2_count} legacy Kiro CLI V2 file(s) under ~/.kiro/sessions/cli/; "
            "switch to V3 (`kiro-cli settings chat.agentEngine v3`) to capture them.",
            file=sys.stderr,
        )
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(
        server_override=args.server,
        token_override=args.token,
        poll_override=args.poll_seconds,
        kiro_dir_override=Path(args.kiro_dir).expanduser() if args.kiro_dir else None,
        state_dir_override=Path(args.state_dir).expanduser() if args.state_dir else None,
    )

    def _log_tick(rep: object) -> None:
        turns_sent = getattr(rep, "turns_sent", 0)
        turns_spooled = getattr(rep, "turns_spooled", 0)
        drained = getattr(rep, "spool_drained", 0)
        if turns_sent or turns_spooled or drained:
            print(
                f"[unpack-kiro-watch] sent={turns_sent} spooled={turns_spooled} drained={drained}",
                flush=True,
            )

    return watch_loop(cfg, dry_run=args.dry_run, on_tick=_log_tick)


def _cmd_install(args: argparse.Namespace) -> int:
    res = install_watcher_service(
        server_url=args.server,
        token=args.token,
        poll_seconds=args.poll_seconds,
        start_service=not args.no_start,
    )
    print(f"Saved Kiro watcher config at {res['config_path']}")
    if res["service_path"]:
        print(f"Installed OS user service at {res['service_path']} (started={res['started']})")
    if res["note"]:
        print(f"Note: {res['note']}")
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    res = uninstall_watcher_service(remove_config=args.remove_config)
    print(
        f"Removed Kiro watcher service={res['removed_service']} "
        f"config={res['removed_config']}"
    )
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    kiro_dir = Path(args.kiro_dir).expanduser() if args.kiro_dir else None
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else None
    cfg = load_kiro_config(kiro_dir_override=kiro_dir, state_dir_override=state_dir)
    sessions, legacy_v2 = discover_v3_sessions(kiro_dir)
    state = StateStore(state_dir).load()
    spool = SpoolStore(state_dir).pending_files()
    print("Unpack Kiro Watcher Status")
    print(f"  Config file:     {get_kiro_config_path()}")
    print(f"  Server URL:      {cfg.server_url}")
    print(f"  Token:           {_mask(cfg.token)}")
    print(f"  Poll interval:   {cfg.poll_seconds:.1f}s")
    print(f"  Kiro dir:        {get_kiro_home(kiro_dir)}")
    print(f"  State dir:       {get_unpack_state_dir(state_dir)}")
    print(f"  V3 sessions:     {len(sessions)} (tracked={len(state.get('sessions', {}))})")
    print(f"  Legacy V2 files: {legacy_v2}")
    print(f"  Pending spool:   {len(spool)}")
    return 0


def _print_repo_suggestions(detail: dict[str, Any], *, include_all: bool, show_drafts: bool) -> None:
    repo_name = detail.get("repo", {}).get("full_name", "(unknown)")
    summary = detail.get("summary") or {}
    suggestions = detail.get("suggestions") or []
    visible = suggestions if include_all else [s for s in suggestions if s.get("status") == "open"]

    print(
        f"=== {repo_name} ===  "
        f"sessions={summary.get('sessions_count', 0)} "
        f"turns={summary.get('turns_count', 0)} "
        f"credits={summary.get('total_credits', 0.0):.2f} "
        f"failed_tools={summary.get('failed_tool_calls', 0)}"
    )
    if not visible:
        print("  No suggestions matching filter.")
        return

    for idx, s in enumerate(visible, start=1):
        kind = str(s.get("kind") or "suggestion").upper()
        status = str(s.get("status") or "open")
        target = s.get("target_path") or "-"
        print(
            f"  {idx}. [{kind}] ({status}) {s.get('title', '')} "
            f"[sessions={s.get('session_count', 0)}, hits={s.get('occurrence_count', 0)}, "
            f"credits={float(s.get('total_credits') or 0.0):.2f}]"
        )
        print(f"     {s.get('statement', '')}")
        if target != "-":
            print(f"     target: {target}")
        evidence = s.get("evidence") or []
        if evidence and isinstance(evidence[0], dict) and evidence[0].get("quote"):
            quote = str(evidence[0]["quote"]).replace("\n", " ")[:140]
            print(f'     quote:  "{quote}"')
        if show_drafts and s.get("draft_content"):
            print("     --- draft ---")
            for line in str(s["draft_content"]).splitlines():
                print(f"     | {line}")
            print("     -------------")


def _cmd_suggestions(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(server_override=args.server, token_override=args.token)
    try:
        repos_payload = _api_get_json(cfg.server_url, "/api/local/kiro/repos", token=cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Could not reach Unpack server at {cfg.server_url}: {exc}", file=sys.stderr)
        return 1

    available = repos_payload.get("repos") or []
    target_repos: list[tuple[str, str]] = []

    if args.repo:
        if "/" not in args.repo:
            print("--repo must be in owner/name format", file=sys.stderr)
            return 2
        owner, name = args.repo.split("/", 1)
        target_repos.append((owner, name))
    else:
        cwd_repo = resolve_repo_for_workspace(Path.cwd())
        available_keys = {(r["owner"], r["name"]) for r in available if isinstance(r, dict)}
        if cwd_repo is not None and (cwd_repo.owner, cwd_repo.name) in available_keys:
            target_repos.append((cwd_repo.owner, cwd_repo.name))
        else:
            target_repos.extend((r["owner"], r["name"]) for r in available if isinstance(r, dict))

    if not target_repos:
        if args.json:
            print(json.dumps({"repos": []}, indent=2))
        else:
            print("No Kiro sessions have been ingested yet. Run `unpack kiro sync` first.")
        return 0

    details: list[dict[str, Any]] = []
    for owner, name in target_repos:
        path = f"/api/local/kiro/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}"
        try:
            detail = _api_get_json(cfg.server_url, path, token=cfg.token)
        except urllib.error.HTTPError as exc:
            print(f"Error fetching {owner}/{name}: HTTP {exc.code}", file=sys.stderr)
            return 1
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"Error fetching {owner}/{name}: {exc}", file=sys.stderr)
            return 1
        details.append(detail)

    if args.json:
        print(json.dumps(details[0] if len(details) == 1 else {"repos": details}, indent=2, ensure_ascii=False))
        return 0

    for detail in details:
        _print_repo_suggestions(detail, include_all=args.all, show_drafts=not args.no_drafts)
    return 0


def _cmd_reanalyze(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(server_override=args.server, token_override=args.token)
    body: dict[str, Any] = {"failed_only": bool(args.failed_only)}
    if args.repo:
        if "/" not in args.repo:
            print("--repo must be in owner/name format", file=sys.stderr)
            return 2
        owner, name = args.repo.split("/", 1)
        body["owner"] = owner
        body["name"] = name
    try:
        res = _api_post_json(cfg.server_url, "/api/local/kiro/reanalyze", body, token=cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Could not trigger reanalysis at {cfg.server_url}: {exc}", file=sys.stderr)
        return 1
    print(f"Queued {res.get('queued_turns', 0)} turn(s) for sequential context-aware reanalysis.")
    return 0


def _print_repo_insight(repo_name: str, insight: dict[str, Any] | None) -> None:
    print(f"=== Repo Insights: {repo_name} ===")
    if not insight:
        print("  No cross-session synthesis run yet. Run `unpack kiro synthesize` to generate one.")
        return
    print(
        f"  Window: {insight.get('analyzed_sessions_count', 0)} sessions, "
        f"{insight.get('analyzed_turns_count', 0)} turns, "
        f"{float(insight.get('total_credits') or 0.0):.2f} credits "
        f"(model={insight.get('model_id') or '-'})"
    )
    if insight.get("executive_summary"):
        print(f"\n  Summary:\n    {insight['executive_summary']}")
    pain_points = insight.get("pain_points") or []
    if pain_points:
        print(f"\n  Top Pain Points ({len(pain_points)}):")
        for idx, pp in enumerate(pain_points, start=1):
            cat = str(pp.get("category") or "other").upper()
            print(
                f"    {idx}. [{cat}] {pp.get('title', '')} "
                f"(sessions={pp.get('sessions_affected', 0)}, credits={float(pp.get('credits_affected') or 0.0):.2f})"
            )
            print(f"       {pp.get('impact_summary', '')}")
    ctx = insight.get("context_health") or {}
    if ctx:
        print("\n  Context Health:")
        if ctx.get("summary"):
            print(f"    {ctx['summary']}")
        print(
            f"    avg_peak={ctx.get('avg_peak_context_pct', 'n/a')}%  "
            f"overload_sessions={ctx.get('overload_sessions_count', 0)}  "
            f"compacted_sessions={ctx.get('compacted_sessions_count', 0)}"
        )
        for rec in (ctx.get("recommendations") or [])[:5]:
            print(f"    - {rec}")


def _resolve_single_repo_arg(
    explicit: str | None,
    server_url: str,
    token: str | None,
) -> tuple[str, str] | None:
    if explicit:
        if "/" not in explicit:
            print("--repo must be in owner/name format", file=sys.stderr)
            return None
        owner, name = explicit.split("/", 1)
        return owner, name
    repos_payload = _api_get_json(server_url, "/api/local/kiro/repos", token=token)
    available = [r for r in (repos_payload.get("repos") or []) if isinstance(r, dict)]
    if not available:
        return None
    cwd_repo = resolve_repo_for_workspace(Path.cwd())
    if cwd_repo is not None:
        for r in available:
            if r.get("owner") == cwd_repo.owner and r.get("name") == cwd_repo.name:
                return cwd_repo.owner, cwd_repo.name
    return str(available[0]["owner"]), str(available[0]["name"])


def _cmd_synthesize(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(server_override=args.server, token_override=args.token)
    try:
        target = _resolve_single_repo_arg(args.repo, cfg.server_url, cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Could not reach Unpack server at {cfg.server_url}: {exc}", file=sys.stderr)
        return 1
    if target is None:
        print("No Kiro repository found. Run `unpack kiro sync` first or pass `--repo owner/name`.", file=sys.stderr)
        return 1

    owner, name = target
    path = f"/api/local/kiro/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}/synthesize"
    try:
        res = _api_post_json(
            cfg.server_url,
            path,
            {"window_sessions": int(args.window), "run_inline": not args.background},
            token=cfg.token,
        )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Synthesis failed for {owner}/{name}: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if res.get("status") == "queued":
        print(f"Queued cross-session synthesis job {res.get('job_id')} for {owner}/{name}.")
        return 0
    _print_repo_insight(f"{owner}/{name}", res.get("insight"))
    if res.get("suggestions_upserted"):
        print(f"\n  Upserted {res['suggestions_upserted']} synthesized suggestion(s). Run `unpack kiro suggestions` to inspect drafts.")
    return 0


def _cmd_insights(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(server_override=args.server, token_override=args.token)
    try:
        target = _resolve_single_repo_arg(args.repo, cfg.server_url, cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Could not reach Unpack server at {cfg.server_url}: {exc}", file=sys.stderr)
        return 1
    if target is None:
        print("No Kiro sessions ingested yet. Run `unpack kiro sync` first.")
        return 0

    owner, name = target
    path = f"/api/local/kiro/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}/insights"
    try:
        data = _api_get_json(cfg.server_url, path, token=cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Error fetching insights for {owner}/{name}: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    _print_repo_insight(f"{owner}/{name}", data.get("latest"))
    return 0


def _cmd_refresh(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(
        server_override=args.server,
        token_override=args.token,
        kiro_dir_override=Path(args.kiro_dir).expanduser() if args.kiro_dir else None,
        state_dir_override=Path(args.state_dir).expanduser() if args.state_dir else None,
    )
    owner: str | None = None
    name: str | None = None
    if args.repo:
        if "/" not in args.repo:
            print("--repo must be in owner/name format", file=sys.stderr)
            return 2
        owner, name = args.repo.split("/", 1)

    if args.server_only:
        body: dict[str, Any] = {
            "purge_sessions": False,
            "reparse_transcripts": True,
            "reset_suggestions": True,
            "reset_all_suggestions": bool(args.hard),
            "include_synthesis": not args.no_synthesize,
            "window_sessions": int(args.window),
        }
        if owner and name:
            body["owner"] = owner
            body["name"] = name
        try:
            res = _api_post_json(cfg.server_url, "/api/local/kiro/refresh", body, token=cfg.token)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"Could not trigger server refresh at {cfg.server_url}: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        print(
            "Unpack Kiro server refresh complete:\n"
            f"  Repos:              {', '.join(res.get('repos_affected') or []) or '(none)'}\n"
            f"  Turns re-parsed:    {res.get('turns_reparsed', 0)}\n"
            f"  Turns queued:       {res.get('turns_queued', 0)}\n"
            f"  Suggestions reset:  {res.get('suggestions_cleared', 0)}\n"
            f"  Insights reset:     {res.get('insights_cleared', 0)}\n"
            f"  Synthesis queued:   {res.get('synthesis_jobs_queued', 0)}\n"
            "  Worker will re-run Tier 1 turn analysis in turn order, then Tier 2 repo synthesis."
        )
        return 0

    # Full refresh: purge Kiro session/finding/insight state on server, reset local cursor, re-sync from Turn 1.
    purge_body: dict[str, Any] = {
        "purge_sessions": True,
        "reset_suggestions": True,
        "reset_all_suggestions": bool(args.hard),
        "include_synthesis": False,
    }
    if owner and name:
        purge_body["owner"] = owner
        purge_body["name"] = name

    server_res: dict[str, Any] = {}
    try:
        server_res = _api_post_json(cfg.server_url, "/api/local/kiro/refresh", purge_body, token=cfg.token)
    except urllib.error.HTTPError as exc:
        # If --repo was never ingested yet, still reset local cursors and sync fresh.
        if exc.code != 404:
            detail = ""
            try:
                raw_err = exc.read().decode("utf-8", errors="replace").strip()
                if raw_err:
                    detail = f" ({raw_err[:240]})"
            except OSError:
                pass
            print(f"Could not reset server state at {cfg.server_url}: HTTP {exc.code}{detail}", file=sys.stderr)
            return 1
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Could not reach Unpack server at {cfg.server_url}: {exc}", file=sys.stderr)
        return 1

    cursors_cleared = StateStore(cfg.state_dir).reset(repo_full_name=args.repo)
    spool_cleared = SpoolStore(cfg.state_dir).clear() if not args.repo else 0

    report = sync_once(cfg, dry_run=False, repo_filter=args.repo)

    synthesis_queued: list[str] = []
    if not args.no_synthesize:
        for repo_full in report.repos_synced:
            if "/" not in repo_full:
                continue
            r_owner, r_name = repo_full.split("/", 1)
            syn_path = (
                f"/api/local/kiro/repos/{urllib.parse.quote(r_owner, safe='')}/"
                f"{urllib.parse.quote(r_name, safe='')}/synthesize"
            )
            try:
                _api_post_json(
                    cfg.server_url,
                    syn_path,
                    {"window_sessions": int(args.window), "run_inline": False},
                    token=cfg.token,
                )
                synthesis_queued.append(repo_full)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                pass

    summary_out = {
        "mode": "full_refresh",
        "server_reset": server_res,
        "local_cursors_cleared": cursors_cleared,
        "local_spool_cleared": spool_cleared,
        "sessions_scanned": report.sessions_scanned,
        "turns_sent": report.turns_sent,
        "turns_spooled": report.turns_spooled,
        "repos_synced": report.repos_synced,
        "synthesis_queued_for": synthesis_queued,
    }
    if args.json:
        print(json.dumps(summary_out, indent=2, ensure_ascii=False))
        return 0

    print(
        "Unpack Kiro full refresh complete:\n"
        f"  Server purged:      sessions={server_res.get('sessions_cleared', 0)} "
        f"suggestions={server_res.get('suggestions_cleared', 0)} insights={server_res.get('insights_cleared', 0)}\n"
        f"  Local state reset:  cursors={cursors_cleared} spool={spool_cleared}\n"
        f"  Re-synced fresh:    scanned={report.sessions_scanned} turns_sent={report.turns_sent} "
        f"spooled={report.turns_spooled}\n"
        f"  Repos synced:       {', '.join(report.repos_synced) or '(none)'}\n"
        f"  Synthesis queued:   {', '.join(synthesis_queued) or '(none)'}\n"
        "  Ensure `unpack server up` (worker) is running to finish Tier 1 turn analysis + Tier 2 synthesis."
    )
    return 0


def register_kiro_subparser(subparsers: argparse._SubParsersAction) -> None:
    kiro_p = subparsers.add_parser("kiro", help="Passive Kiro V3 session watcher and inspector")
    ksub = kiro_p.add_subparsers(dest="kiro_command", required=True)

    # inspect
    insp = ksub.add_parser("inspect", help="Parse and inspect a local Kiro V3 session")
    insp.add_argument("--session", default=None, help="Session ID or path to sess_* directory")
    insp.add_argument("--kiro-dir", default=None, help="Override ~/.kiro directory")
    insp.add_argument("--json", action="store_true", help="Output parsed result as JSON")

    # sync
    sync_p = ksub.add_parser("sync", help="Run one capture & upload pass over ~/.kiro/sessions")
    sync_p.add_argument("--reset", action="store_true", help="Reset local watcher cursor before syncing from Turn 1")
    sync_p.add_argument("--repo", default=None, help="Limit sync/reset to one repository (owner/name)")
    sync_p.add_argument("--dry-run", action="store_true", help="Extract and scrub turns without sending")
    sync_p.add_argument("--json", action="store_true", help="Print dry-run payloads as JSON")
    sync_p.add_argument("--server", default=None, help="Override Unpack server URL")
    sync_p.add_argument("--token", default=None, help="Override ingest token")
    sync_p.add_argument("--kiro-dir", default=None, help="Override ~/.kiro directory")
    sync_p.add_argument("--state-dir", default=None, help="Override ~/.local/state/unpack directory")

    # refresh
    ref_p = ksub.add_parser(
        "refresh",
        help="Re-run all Kiro sessions and analysis from scratch without uninstalling/reinstalling",
    )
    ref_p.add_argument("--repo", default=None, help="Limit refresh to one repository (owner/name)")
    ref_p.add_argument(
        "--server-only",
        action="store_true",
        help="Re-parse stored transcripts and re-analyze on the server without re-uploading from ~/.kiro",
    )
    ref_p.add_argument("--no-synthesize", action="store_true", help="Skip queueing cross-session repo synthesis")
    ref_p.add_argument(
        "--hard",
        action="store_true",
        help="Also clear accepted and dismissed suggestions (by default only open suggestions reset)",
    )
    ref_p.add_argument("--window", type=int, default=30, help="Sessions window for synthesis (default: 30)")
    ref_p.add_argument("--server", default=None, help="Override Unpack server URL")
    ref_p.add_argument("--token", default=None, help="Override auth token")
    ref_p.add_argument("--kiro-dir", default=None, help="Override ~/.kiro directory")
    ref_p.add_argument("--state-dir", default=None, help="Override ~/.local/state/unpack directory")
    ref_p.add_argument("--json", action="store_true", help="Output raw JSON summary")

    # watch
    watch_p = ksub.add_parser("watch", help="Run the read-only Kiro background watcher loop")
    watch_p.add_argument("--poll-seconds", type=float, default=None, help="Poll interval in seconds")
    watch_p.add_argument("--dry-run", action="store_true", help="Extract turns without sending")
    watch_p.add_argument("--server", default=None, help="Override Unpack server URL")
    watch_p.add_argument("--token", default=None, help="Override ingest token")
    watch_p.add_argument("--kiro-dir", default=None, help="Override ~/.kiro directory")
    watch_p.add_argument("--state-dir", default=None, help="Override ~/.local/state/unpack directory")

    # install
    inst_p = ksub.add_parser("install", help="Save config and install OS background service")
    inst_p.add_argument("--server", default=DEFAULT_SERVER_URL, help="Unpack server base URL")
    inst_p.add_argument("--token", default=None, help="Ingest token (optional for localhost)")
    inst_p.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS, help="Poll interval")
    inst_p.add_argument("--no-start", action="store_true", help="Write service file without starting it")

    # uninstall
    uninst_p = ksub.add_parser("uninstall", help="Remove the OS background watcher service")
    uninst_p.add_argument("--remove-config", action="store_true", help="Also delete ~/.config/unpack/kiro.json")

    # status
    stat_p = ksub.add_parser("status", help="Show Kiro watcher config, sessions, and spool status")
    stat_p.add_argument("--kiro-dir", default=None, help="Override ~/.kiro directory")
    stat_p.add_argument("--state-dir", default=None, help="Override ~/.local/state/unpack directory")

    # suggestions
    sugg_p = ksub.add_parser("suggestions", help="Show Kiro usage summary and steering/skill suggestions")
    sugg_p.add_argument("--repo", default=None, help="Repository in owner/name format (defaults to cwd repo or all)")
    sugg_p.add_argument("--server", default=None, help="Override Unpack server URL")
    sugg_p.add_argument("--token", default=None, help="Override auth token")
    sugg_p.add_argument("--all", action="store_true", help="Include accepted and dismissed suggestions")
    sugg_p.add_argument("--no-drafts", action="store_true", help="Hide draft steering/skill file content")
    sugg_p.add_argument("--json", action="store_true", help="Output raw JSON from server")

    # reanalyze
    re_p = ksub.add_parser("reanalyze", help="Re-queue captured turns for context-aware analysis")
    re_p.add_argument("--repo", default=None, help="Limit to owner/name repository")
    re_p.add_argument("--failed-only", action="store_true", help="Only reanalyze turns that skipped or failed LLM")
    re_p.add_argument("--server", default=None, help="Override Unpack server URL")
    re_p.add_argument("--token", default=None, help="Override auth token")

    # synthesize
    syn_p = ksub.add_parser("synthesize", help="Run single-session cross-session synthesis across a repo's sessions")
    syn_p.add_argument("--repo", default=None, help="Repository in owner/name format (defaults to cwd repo)")
    syn_p.add_argument("--window", type=int, default=30, help="Number of recent sessions to synthesize (default: 30)")
    syn_p.add_argument("--background", action="store_true", help="Queue synthesis job on worker instead of running inline")
    syn_p.add_argument("--server", default=None, help="Override Unpack server URL")
    syn_p.add_argument("--token", default=None, help="Override auth token")
    syn_p.add_argument("--json", action="store_true", help="Output raw JSON")

    # insights
    ins_p = ksub.add_parser("insights", help="Show latest cross-session repository insights and pain points")
    ins_p.add_argument("--repo", default=None, help="Repository in owner/name format (defaults to cwd repo)")
    ins_p.add_argument("--server", default=None, help="Override Unpack server URL")
    ins_p.add_argument("--token", default=None, help="Override auth token")
    ins_p.add_argument("--json", action="store_true", help="Output raw JSON")

    # collate (Tier 2 single-session collation)
    col_p = ksub.add_parser("collate", help="Run Tier 2 holistic session collation for one session")
    col_p.add_argument("--session", required=True, help="Numeric session ID or external_session_id")
    col_p.add_argument("--background", action="store_true", help="Queue on worker instead of running inline")
    col_p.add_argument("--server", default=None, help="Override Unpack server URL")
    col_p.add_argument("--token", default=None, help="Override auth token")
    col_p.add_argument("--json", action="store_true", help="Output raw JSON")

    # usage (Unpack's own analysis LLM credits/tokens/cost overhead)
    usg_p = ksub.add_parser("usage", help="Show credits/tokens/cost spent by Unpack's own analysis calls")
    usg_p.add_argument("--repo", default=None, help="Filter to owner/name repository")
    usg_p.add_argument("--days", type=int, default=None, help="Limit to last N days")
    usg_p.add_argument("--server", default=None, help="Override Unpack server URL")
    usg_p.add_argument("--token", default=None, help="Override auth token")
    usg_p.add_argument("--json", action="store_true", help="Output raw JSON")


def _cmd_collate(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(server_override=args.server, token_override=args.token)
    path = f"/api/local/kiro/sessions/{urllib.parse.quote(str(args.session), safe='')}/collate"
    try:
        res = _api_post_json(cfg.server_url, path, {"run_inline": not args.background}, token=cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Session collation failed for {args.session}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if res.get("status") == "queued":
        print(f"Queued session collation job {res.get('job_id')} for {args.session}.")
        return 0
    ins = res.get("insight") or {}
    print(f"=== Session Insight ({args.session}) ===")
    print(
        f"  Outcome: {ins.get('outcome', 'unknown')}  |  Turns: {ins.get('turns_analyzed', 0)}  |  "
        f"Human interventions: {ins.get('human_interventions', 0)}  |  Credits: {float(ins.get('total_credits') or 0.0):.2f}"
    )
    if ins.get("session_summary"):
        print(f"  Summary: {ins['session_summary']}")
    if ins.get("path_assessment"):
        print(f"  Path:    {ins['path_assessment']}")
    return 0


def _cmd_usage(args: argparse.Namespace) -> int:
    cfg = load_kiro_config(server_override=args.server, token_override=args.token)
    params: dict[str, str] = {}
    if args.repo:
        if "/" not in args.repo:
            print("--repo must be in owner/name format", file=sys.stderr)
            return 2
        owner, name = args.repo.split("/", 1)
        params["owner"] = owner
        params["name"] = name
    if args.days is not None:
        params["days"] = str(int(args.days))
    qs = f"?{urllib.parse.urlencode(params)}" if params else ""
    try:
        data = _api_get_json(cfg.server_url, f"/api/local/kiro/usage{qs}", token=cfg.token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Could not fetch analysis usage from {cfg.server_url}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    u = data.get("usage") or {}
    label = data.get("repo") or "all repositories"
    print(f"=== Unpack Analysis Usage ({label}) ===")
    print(
        f"  Calls:   {u.get('total_calls', 0)} total ({u.get('ok_calls', 0)} ok, {u.get('error_calls', 0)} err)  |  "
        f"MCP queries: {u.get('total_mcp_tool_calls', 0)}  |  Avg latency: {u.get('avg_latency_ms', 0)}ms"
    )
    print(
        f"  Cost:    {float(u.get('total_credits') or 0.0):.4f} credits  |  "
        f"${float(u.get('total_cost_usd') or 0.0):.4f} USD  |  "
        f"tokens: {int(u.get('total_input_tokens') or 0) + int(u.get('total_output_tokens') or 0)}"
    )
    by_scope = u.get("by_scope") or {}
    if by_scope:
        print("  By tier:")
        for scope_name in ("turn", "session", "repo"):
            if scope_name in by_scope:
                s = by_scope[scope_name]
                print(
                    f"    - {scope_name:8s}: calls={s.get('calls', 0)} credits={float(s.get('credits_used') or 0.0):.4f} "
                    f"mcp_calls={s.get('mcp_tool_calls', 0)}"
                )
    return 0


def dispatch_kiro_command(args: argparse.Namespace) -> int:
    cmd = args.kiro_command
    if cmd == "inspect":
        return _cmd_inspect(args)
    if cmd == "sync":
        return _cmd_sync(args)
    if cmd == "refresh":
        return _cmd_refresh(args)
    if cmd == "watch":
        return _cmd_watch(args)
    if cmd == "install":
        return _cmd_install(args)
    if cmd == "uninstall":
        return _cmd_uninstall(args)
    if cmd == "status":
        return _cmd_status(args)
    if cmd == "suggestions":
        return _cmd_suggestions(args)
    if cmd == "reanalyze":
        return _cmd_reanalyze(args)
    if cmd == "synthesize":
        return _cmd_synthesize(args)
    if cmd == "insights":
        return _cmd_insights(args)
    if cmd == "collate":
        return _cmd_collate(args)
    if cmd == "usage":
        return _cmd_usage(args)
    return 1

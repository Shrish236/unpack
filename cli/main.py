"""The `unpack` command."""

from __future__ import annotations

import argparse
import fcntl
import logging
import logging.handlers
import os
import platform
import re
import shutil
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__, api, auth, harness, local_server, paths, service, updater, uploader
from .kiro import formats
from .kiro.ai import AT_ONCE, analysis_model, daily_limit
from .kiro.program import kiro_binary, offered_models
from .kiro.sessions import resolve_repo_for_workspace
from .runner import IMPORT_DAYS, Runner
from .store import MAX_WAITING_BYTES, OF_REPO, Store

log = logging.getLogger("unpack")
POLL_SECONDS = 5.0
SETTINGS_SECONDS = 1800.0
CREDITS_SECONDS = 60.0


def merged_settings(store: Store, server: str) -> dict[str, Any]:
    """What the server says, with this machine's own choices. Falls back to the last known answer."""
    import json

    try:
        fresh = auth.authed(server, "GET", "/api/v1/cli/config")
        store.set_note("settings", json.dumps(fresh))
    except (auth.SignedOut, api.ApiError, api.Unreachable):
        pass
    known = json.loads(store.note("settings", "{}"))
    own = paths.load_config()
    return known | {
        "ai": known.get("ai", True) and own.get("ai", True),
        "daily_credits": daily_limit(store),
        "analysis_model": analysis_model(store),
        "excluded_repos": [*known.get("excluded_repos", []), *own.get("excluded_repos", [])],
        "only_repos": own.get("only_repos", []),
        "import_days": own.get("import_days", IMPORT_DAYS),
        "auto_update": known.get("auto_update", True) and own.get("auto_update", True),
    }


def _log_to_file() -> None:
    folder = paths.state_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    handler = logging.handlers.RotatingFileHandler(folder / "unpack.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def cmd_run(args: argparse.Namespace) -> int:
    """The background loop."""
    paths.state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (paths.state_dir() / "watch.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Unpack is already running.")
        return 0
    _log_to_file()
    try:
        os.nice(10)
    except OSError:
        pass
    stop = False

    def _stop(*_: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    store = Store()
    if updater.started(store):
        return 1  # the service manager starts the older version
    server = paths.server_url()
    settings: dict[str, Any] = {}
    settings_at = -SETTINGS_SECONDS
    own_at = 0.0
    quiet_until = credits_at = 0.0
    runner: Runner | None = None  # the same one all the time: it remembers what it has read, and its reviews go on between the rounds
    log.info("Unpack %s started", __version__)
    while not stop:
        now = time.monotonic()
        changed = paths.config_path().stat().st_mtime if paths.config_path().exists() else 0.0
        if now - settings_at >= SETTINGS_SECONDS or changed != own_at:  # `unpack ignore` and `unpack ai` count at once
            settings, settings_at, own_at = merged_settings(store, server), now, changed
            store.prune()
            if settings["auto_update"] and updater.wanted(settings.get("release"), store) and updater.update(server, settings["release"], store):
                log.info("updated to %s; restarting", settings["release"]["version"])
                if runner:
                    runner.close()
                return 0
        runner = runner or Runner(store, server=server, settings=settings)
        runner.settings = settings
        try:
            runner.tick(wait_for_ai=False)
        except Exception:
            log.exception("this round failed")
        if now >= quiet_until:
            sent, problem = uploader.send_waiting(store, server)
            _note_problem(store, problem)
            quiet_until = now + {"": 0, "unreachable": 30, "cli_too_old": 600}.get(problem, 60)
            if sent:
                store.set_note("last_sent", str(time.time()))
            if not problem and now >= credits_at:
                uploader.send_credits(store, server)
                credits_at = now + CREDITS_SECONDS
        updater.healthy(store)
        for _ in range(int(POLL_SECONDS)):
            if stop:
                break
            time.sleep(1)
    if runner:
        runner.close()
    log.info("Unpack stopped")
    return 0


def _note_problem(store: Store, problem: str) -> None:
    before = store.note("upload_problem")
    if before == problem:
        return
    store.set_note("upload_problem", problem)
    if problem == "signed_out" and store.note("signed_in") == "yes":
        store.set_note("signed_in", "")
        auth.notify("Unpack is signed out", "Your results are kept on this machine. Run `unpack login` to send them.")


def cmd_sync(args: argparse.Namespace) -> int:
    """One round in the foreground."""
    store, server = Store(), paths.server_url()
    settings = merged_settings(store, server)
    runner = Runner(store, server=server, settings=settings, idle_seconds=0 if args.finish else 900, focus=args.repo)
    if args.repo and (why := runner.left_out(args.repo)):
        print(f"{args.repo} is not watched: {why}. See `unpack only` and `unpack ignore`, or the settings on the website.", file=sys.stderr)
        return 1
    sent, problem, more = 0, "", True
    while more:
        while runner.tick(budget_s=3600) and not args.finish:
            pass
        full = store.queue_full()
        n, problem = uploader.send_waiting(store, server, limit=10_000)
        sent += n
        more = full and n > 0 and not problem  # there is room again for the sessions that were left
    uploader.send_credits(store, server)
    total = len(runner.looked)
    if args.repo and not total and not store.rows(f"SELECT 1 FROM sessions WHERE {OF_REPO} LIMIT 1", args.repo, args.repo):
        print(f"No Kiro sessions of {args.repo} were found on this machine. Is the name right? Inside the repository, use `--repo .`", file=sys.stderr)
        return 1
    print(f"Looked at {total} sessions, sent {sent}." + (f" Problem: {problem.replace('_', ' ')}." if problem else ""))
    return 1 if problem else 0


def cmd_login(args: argparse.Namespace) -> int:
    server = (args.server or paths.server_url()).rstrip("/")
    api.check_url(server)
    try:
        where = auth.login(server, args.invite, open_browser=not args.no_browser, here=getattr(args, "this_computer", False))
    except (auth.SignedOut, api.ApiError, api.Unreachable) as exc:
        print(f"Sign-in failed: {exc}", file=sys.stderr)
        return 1
    paths.save_config(server=server)
    store = Store()
    store.set_note("signed_in", "yes")
    store.set_note("upload_problem", "")
    store.set_note("credits_sent", "")
    with store.tx() as db:
        db.execute("UPDATE uploads SET next_try = 0, server = ? WHERE dead = 0", (server,))
    print("Signed in." + (" The sign-in is kept in a private file, because this system has no key store." if where == "file" else ""))
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    ended = auth.logout(paths.server_url())
    Store().set_note("signed_in", "")
    print("Signed out." if ended else "Signed out here. The server could not be told; you can remove this machine under My devices.")
    return 0


def _signed_in(server: str) -> bool:
    try:
        return server.rstrip("/") == paths.server_url() and bool(auth.authed(server.rstrip("/"), "GET", "/api/v1/cli/config"))
    except (auth.SignedOut, api.ApiError, api.Unreachable):
        return False


def cmd_setup(args: argparse.Namespace) -> int:
    """Used by the install script: sign in, then start the background service."""
    if args.only:  # before anything is looked at
        _choose(args.only)
    if not harness.first_questions(args.harness, local=args.this_computer):
        return harness.STOPPED
    if kiro_binary() is None and not (Path.home() / ".kiro").is_dir():
        print("Note: Kiro was not found on this machine. Unpack will wait for its first session.")
    # An update keeps the sign-in.
    if (args.invite or not _signed_in(args.server or paths.server_url())) and (code := cmd_login(args)):
        return code
    ok, note = _start_background()
    if not ok:
        print(note)
        return 0
    own = paths.load_config()
    where = ", ".join(own.get("only_repos") or []) or "every repository you use Kiro in"
    past = f"your sessions of the last {days} days" if (days := int(own.get("import_days", IMPORT_DAYS))) else "all your past sessions"
    print(f"""
Unpack is ready: {paths.server_url()}
It runs in the background and looks at {where}.
It starts with {past}. The results appear one by one.{note and chr(10) + note}

  How far it is            unpack status
  Only some repositories   unpack only owner/name     (every one again: unpack only --all)
  Pause                    unpack stop                (go on: unpack start)
  Remove it                unpack uninstall
""")
    return 0


def _start_background() -> tuple[bool, str]:
    """Returns (running, note). Where nothing manages services, it runs until the computer restarts."""
    service.stop_without_manager()
    ok, note = service.install()
    if ok or platform.system() != "Linux":
        return ok, note
    service.remove()
    service.start_without_manager()
    for _ in range(50):
        if _locked():
            return True, "This system has no service manager (systemd). After a restart of the computer, run: unpack start"
        time.sleep(0.1)
    service.stop_without_manager()
    return False, note


def _ago(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%d %b %H:%M")


def cmd_status(args: argparse.Namespace) -> int:
    server = paths.server_url()
    store = Store()
    signed_in = auth.TokenStore(server).load() is not None
    states = {r["state"]: r["n"] for r in store.rows("SELECT state, count(*) AS n FROM sessions GROUP BY state")}
    waiting = store.rows("SELECT count(*) AS n FROM uploads WHERE dead = 0")[0]["n"]
    dead = store.rows("SELECT session_id, error FROM uploads WHERE dead = 1")
    own = paths.load_config()
    last = store.note("last_sent")
    print(f"Unpack {__version__}")
    on_this = local_server.exists() and local_server.url() == server
    print(f"  Server       {server}" + ("" if not on_this else ", on this computer" if local_server.running() else ", not running: run `unpack server start`"))
    print(f"  Signed in    {'yes' if signed_in else 'no: run `unpack login`'}")
    print(f"  Background   {'running' if service.running() or _locked() else 'not running: run `unpack start`'}")
    print(f"  Sessions     {states.get('finished', 0)} finished, {states.get('open', 0)} in progress, {states.get('skipped', 0)} skipped, "
          f"{states.get('failed', 0)} failed")
    if only := own.get("only_repos"):
        print(f"  Only         {', '.join(only)}")
    print(f"  To send      {waiting}" + (f" (last sent {_ago(float(last))})" if last else ""))
    if store.queue_full():
        print(f"               The list is full ({MAX_WAITING_BYTES // 1_000_000} MB). New sessions are checked again when the server has taken some of it. Nothing is lost.")
    if own.get("ai", True):
        limit = daily_limit(store)
        print(f"  AI review    on, {store.spent_today():.2f} of {limit:g} Kiro credits used today, with {analysis_model(store) or 'the default model of Kiro'}")
        backlog = store.rows("SELECT count(*) AS n FROM sessions WHERE ai = 'waiting' AND state = 'finished'")[0]["n"]
        if backlog:
            print(f"               {backlog} sessions wait for AI ({store.note('ai_problem') or f'up to {AT_ONCE} are read at the same time'})")
    else:
        print("  AI review    off")
    days = int(own.get("import_days", IMPORT_DAYS))
    to_do, too_old = Runner(store, server=server, settings=own).to_do()
    if to_do:
        print(f"  To check     {to_do} more")
    for r in store.rows("SELECT why, count(*) AS n FROM sessions WHERE state = 'skipped' GROUP BY why ORDER BY n DESC"):
        print(f"  Skipped      {r['n']}: {r['why']}")
    if too_old:
        print(f"  Too old      {too_old} from before the last {days} days. Include them: unpack days all")
    if older := formats.found():
        print(f"  Not read yet {older}")
    for r in store.rows("SELECT why, count(*) AS n FROM sessions WHERE state = 'failed' GROUP BY why ORDER BY n DESC LIMIT 5"):
        print(f"  Failed       {r['n']} sessions: {r['why'][:150]}")
    for d in dead[:5]:
        print(f"  Not accepted {d['session_id'][:20]}: {d['error'][:200]}")
    return 0


def _locked() -> bool:
    path = paths.state_dir() / "watch.lock"
    if not path.exists():
        return False
    with path.open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def cmd_start(args: argparse.Namespace) -> int:
    ok, note = _start_background()
    print(f"Unpack is running in the background. {note}".strip() if ok else note)
    return 0 if ok else 1


def cmd_stop(args: argparse.Namespace) -> int:
    managed, by_hand = service.remove(), service.stop_without_manager()
    print("Stopped." if managed or by_hand else "It was not running as a service.")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    local = local_server.exists()
    if local and not local_server.docker_ready():
        print("Start Docker first: the database is in it. Nothing was removed.", file=sys.stderr)
        return 1
    unsent = Store().rows("SELECT count(*) AS n FROM uploads WHERE dead = 0")[0]["n"]
    if not args.yes:
        what = ["the background program, its settings and the sign-in"]
        if not args.keep_data:
            what.append("the results kept on this computer")
        if local:
            what.append("the server and the website on this computer")
            what.append("its database stays, for a later installation" if args.keep_data else "its database, with all sessions, results and fixes")
        print("This removes:\n" + "\n".join(f"  - {w}" for w in what))
        if unsent and not local and not args.keep_data:
            print(f"{unsent} sessions were analysed but not sent yet. Their results would be lost; `unpack sync` sends them.")
        print("Kiro's own sessions and your repositories are not touched.")
        if not sys.stdin.isatty():
            print("Nothing was removed. Add --yes to go on without a question.", file=sys.stderr)
            return 1
        if input("Go on? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was removed.")
            return 1
    service.remove()
    service.stop_without_manager()
    auth.logout(paths.server_url())
    if local:
        local_server.remove(keep_data=args.keep_data)
    if not args.keep_data:
        for folder in (paths.state_dir(), paths.config_path().parent):
            if folder.name == "unpack":
                shutil.rmtree(folder, ignore_errors=True)
    link = Path.home() / ".local" / "bin" / "unpack"
    if link.is_symlink() and str(updater.home()) in os.readlink(link):
        link.unlink()
    if updater.link_path().exists():
        if local and args.keep_data:
            for part in ("current", "versions", "bin"):
                p = updater.home() / part
                p.unlink() if p.is_symlink() else shutil.rmtree(p, ignore_errors=True)
        else:
            shutil.rmtree(updater.home(), ignore_errors=True)
    print("Unpack is removed from this computer." + (" You can delete the folder you cloned too." if local else
          " What was already sent can be deleted on the website, under Settings."))
    return 0


def cmd_ai(args: argparse.Namespace) -> int:
    if args.value in ("on", "off"):
        paths.save_config(ai=args.value == "on")
        print(f"AI review is {args.value}.")
        return 0
    try:
        limit = float(args.value)
    except ValueError:
        limit = -1
    if not 0 <= limit <= 1000:
        print("Give `on`, `off`, or a number of Kiro credits per day.", file=sys.stderr)
        return 2
    paths.save_config(ai=True, daily_credits=limit)
    print(f"AI review may use up to {limit:g} Kiro credits a day.")
    return 0


def cmd_model(args: argparse.Namespace) -> int:
    """Two models: one reviews sessions, one finds patterns and writes the suggested fixes."""
    if args.what is None:
        suggests = paths.load_config().get("suggestion_model")
        print(f"  analysis     {analysis_model(Store()) or 'the default model of Kiro'}")
        print(f"  suggestions  {suggests or 'chosen by the server'}")
        if offered := offered_models():
            print("Kiro offers you: " + ", ".join(f"{name} ({price:g}x)" if price is not None else name for name, price in offered.items()))
        print("Change one: unpack model analysis NAME, or unpack model suggestions NAME; `default` goes back.")
        return 0
    if args.name is None or not re.fullmatch(r"\w[\w.:/\[\]-]{0,99}", args.name):
        print("Give the name of a model, or `default`. `unpack model` shows the names.", file=sys.stderr)
        return 2
    name = None if args.name == "default" else args.name
    offered = offered_models() if name else {}
    if offered and name not in offered:
        if args.what == "analysis":
            print(f"Kiro doesn't offer you {name}. It offers: {', '.join(offered)}", file=sys.stderr)
            return 2
        print(f"Kiro doesn't offer you {name}. That is right only if Claude Code writes your fixes (`LOCAL_AI=claude`).")
    if args.what == "analysis":
        paths.save_config(analysis_model=name)
        print(f"Sessions are reviewed with {analysis_model(Store()) or 'the default model of Kiro'} from now on. Those already reviewed stay as they are.")
    else:
        paths.save_config(suggestion_model=name)
        print(f"Suggested fixes come from {name or 'the model that the server chooses'} from now on, if the server runs on this computer.")
    return 0


# Sessions skipped because of a choice that has just changed are looked at again.
LOOK_AGAIN = "UPDATE sessions SET size = -1 WHERE state = 'skipped' AND why IN ('repository opted out', 'repository not chosen')"


def _choose(repos: list[str]) -> None:
    """Watch these repositories and no others. An empty list means all."""
    repos = sorted(set(repos))
    names = {r.lower() for r in repos}
    ignored = [r for r in paths.load_config().get("excluded_repos", []) if r.lower() not in names]
    paths.save_config(only_repos=repos or None, excluded_repos=ignored)
    with Store().tx() as db:
        db.execute(LOOK_AGAIN)
        if names:  # nothing waiting from the others may leave this machine any more
            db.execute(f"DELETE FROM uploads WHERE session_id NOT IN (SELECT id FROM sessions WHERE lower(repo) IN ({', '.join('?' * len(names))}))",
                       sorted(names))


def cmd_only(args: argparse.Namespace) -> int:
    if args.all and args.repos:
        print("Give names, or --all, but not both.", file=sys.stderr)
        return 2
    if args.all or args.repos:
        _choose(args.repos)
    only = paths.load_config().get("only_repos", [])
    print(f"Unpack looks only at {', '.join(only)}." if only else "Unpack looks at every repository you use Kiro in.")
    return 0


def _repo_name(value: str) -> str:
    """owner/name, or `.` for the repository of the current folder."""
    if value == ".":
        _, ref = resolve_repo_for_workspace([os.getcwd()])
        if ref is None:
            raise argparse.ArgumentTypeError("this folder is not in a git repository")
        return f"{ref['owner']}/{ref['name']}"
    if not re.fullmatch(r"[^\s/]+(/[^\s/]+)+", value):
        raise argparse.ArgumentTypeError("give a repository as owner/name, or `.` for the current folder")
    return value


def cmd_days(args: argparse.Namespace) -> int:
    if args.days is not None:
        paths.save_config(import_days=args.days)
    days = int(paths.load_config().get("import_days", IMPORT_DAYS))
    print(f"Unpack looks at sessions of the last {days} days." if days else "Unpack looks at all sessions, however old.")
    return 0


def _days(value: str) -> int:
    if value == "all":
        return 0
    if not value.isdigit() or not 1 <= int(value) <= 36500:
        raise argparse.ArgumentTypeError("give a number of days, or `all`")
    return int(value)


def cmd_ignore(args: argparse.Namespace) -> int:
    repos = set(paths.load_config().get("excluded_repos", []))
    repos = repos - {args.repo} if args.undo else repos | {args.repo}
    paths.save_config(excluded_repos=sorted(repos))
    with Store().tx() as db:
        if args.undo:
            db.execute(LOOK_AGAIN)
        else:  # nothing waiting from it may leave this machine any more
            db.execute(f"DELETE FROM uploads WHERE session_id IN (SELECT id FROM sessions WHERE {OF_REPO})", (args.repo, args.repo))
    print(f"{args.repo} is {'watched again' if args.undo else 'ignored'}.")
    return 0


HOW = {"always": "loads every time", "on_match": "loads for files matching {}", "on_description": "loads when the request fits its description",
       "on_request": "loads only when you name it", "never": "NEVER loads"}


def cmd_check(args: argparse.Namespace) -> int:
    """Reads only the files; no session, server or AI is needed."""
    from unpack_core.guidance import NO_PROBLEM, explain
    from unpack_core.snapshot import capture_workspace_snapshot

    from .git_info import GitError, get_repo_root

    folder = Path(args.folder).expanduser().resolve()
    try:
        root = get_repo_root(folder)
    except GitError:
        root = folder
    snap = capture_workspace_snapshot(root)
    items = [*snap["steering"], *snap["skills"]]
    bad = 0
    for i in sorted(items, key=lambda i: (i["scope"] == "global", i["path"])):
        why = explain(i)
        wrong = bool(why) and i["problem"] not in NO_PROBLEM
        bad += wrong
        print(f"{'✗' if wrong else '✓'} {i['path']}\n    {HOW[i['loads']].format(', '.join(i['patterns'])) + (': ' + why if why else '') if wrong or not why else why}")
        if i["loads"] == "on_description":
            print(f"    “{i['description'][:160]}”")
    print(f"{len(items)} steering and skill files, {bad} with a problem." if items else f"No steering or skill files were found for {root}.")
    return 1 if bad else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="unpack", description="Finds what goes wrong in your AI coding sessions.")
    p.add_argument("--version", action="version", version=f"unpack {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def _add(name: str, fn: Any, text: str) -> argparse.ArgumentParser:
        s = sub.add_parser(name, help=text, description=text)
        s.set_defaults(fn=fn)
        return s

    _add("status", cmd_status, "Show what Unpack is doing")
    _add("check", cmd_check, "Show how each steering and skill file loads, and which can't").add_argument(
        "folder", nargs="?", default=".", help="a folder in the repository; the default is this one")
    for name, fn, text in (("login", cmd_login, "Sign in"), ("setup", cmd_setup, "Sign in and start the background service")):
        s = _add(name, fn, text)
        s.add_argument("--server", help="address of the Unpack server")
        s.add_argument("--invite", help="invite code of a team")
        s.add_argument("--no-browser", action="store_true", help="only print the link")
    s.add_argument("--this-computer", action="store_true", help=argparse.SUPPRESS)  # the local installer has just set the server up
    s.add_argument("--harness", choices=tuple(harness.HARNESSES), help="your agentic harness; then no question is asked")
    s.add_argument("--only", action="append", type=_repo_name, metavar="OWNER/NAME", help="watch only this repository; can be given several times")
    _add("logout", cmd_logout, "Sign out on this machine")
    _add("start", cmd_start, "Start the background service")
    _add("stop", cmd_stop, "Stop and remove the background service")
    _add("ai", cmd_ai, "Turn AI review on or off, or set its daily limit").add_argument("value", help="on, off, or credits per day")
    s = _add("model", cmd_model, "Show or choose the AI models that review sessions and write suggested fixes")
    s.add_argument("what", nargs="?", choices=("analysis", "suggestions"))
    s.add_argument("name", nargs="?", metavar="NAME|default")
    s = _add("ignore", cmd_ignore, "Never analyse or send sessions of a repository")
    s.add_argument("repo", type=_repo_name, help="owner/name")
    s.add_argument("--undo", action="store_true")
    s = _add("only", cmd_only, "Watch only the repositories you name; without a name, show the choice")
    s.add_argument("repos", nargs="*", type=_repo_name, metavar="owner/name")
    s.add_argument("--all", action="store_true", help="watch every repository again")
    _add("days", cmd_days, "How far back to look for sessions").add_argument("days", nargs="?", type=_days, metavar="DAYS|all")
    _add("formats", lambda _: formats.show(), "Show how older Kiro files are built, without any of their contents")
    s = _add("sync", cmd_sync, "Analyse and send now")
    s.add_argument("--finish", action="store_true", help="treat open sessions as finished")
    s.add_argument("--repo", type=_repo_name, metavar="OWNER/NAME", help="only this repository")
    _add("run", cmd_run, "The background loop; normally started by the service")
    _add("server", lambda a: local_server.command(a.what), "The Unpack server on this computer, if there is one").add_argument(
        "what", nargs="?", default="status", choices=("status", "start", "stop", "restart"))
    s = _add("uninstall", cmd_uninstall, "Remove Unpack from this computer, with everything it stored")
    s.add_argument("--keep-data", action="store_true", help="keep local results and settings")
    s.add_argument("--yes", action="store_true", help="don't ask, even if some results were not sent")
    return p


def main(argv: list[str] | None = None) -> int:
    if platform.system() == "Windows":
        print("Unpack works on macOS and Linux for now.", file=sys.stderr)
        return 1
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except KeyboardInterrupt:
        return 130
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

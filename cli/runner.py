"""Watches session logs, checks them, and queues the results. Several sessions at a time, at low priority."""

from __future__ import annotations

import gzip
import json
import logging
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from unpack_core.ai import PROMPT_VERSION, AIUnavailable, unused
from unpack_core.ai.claims import false_claims, wrong_results
from unpack_core.ai.needed import candidates
from unpack_core.ai.problems import Problem, as_findings
from unpack_core.ai.review import (
    confirm,
    misread,
    reports_on,
    review_finding,
    take_answers,
    without_misread,
    worth_reviewing,
)
from unpack_core.ai.summary import ai_summary, code_summary
from unpack_core.ai.turns import read_turns
from unpack_core.checks import check_versions, run_checks
from unpack_core.guidance import Agents
from unpack_core.schema import (
    FINDING_FORMAT,
    Finding,
    SessionSummary,
    problem_place,
    validation_errors,
)
from unpack_core.secrets import SecretScanner
from unpack_core.strip import without_text
from unpack_core.timeline import build_timeline
from unpack_core.workspace import Workspace, read_repo_facts

from . import __version__, paths, registry
from .adapter import KINDS, Harness, Session, outdated
from .git_info import commit_at, current_branch
from .store import FIRST_HARNESS, OF_REPO, Store, session_key
from .where import Other, Where, read_unpack_yml_mode

log = logging.getLogger("unpack.runner")
IDLE_SECONDS = 15 * 60
OPTED_OUT = "repository opted out"
IMPORT_DAYS = 90  # `unpack days` changes it
AI_REST_SECONDS = 10 * 60
AT_ONCE = 4  # sessions that AI reads at the same time, and questions about one of them


def strip_text(findings: list[Finding], summary: SessionSummary) -> None:
    """For `capture: metadata`: keep types, steps and numbers, drop everything quoted from the session."""
    for f in findings:
        f.detail = f.verdict_reason = ""
        f.title = f.type.replace("_", " ").capitalize()
        f.target = ""
        f.data = {k: v for k, v in f.data.items() if isinstance(v, (int, float, bool))}
    summary.goal = summary.summary = summary.main_cause = summary.outcome_reason = summary.started_by_why = ""
    summary.files_changed, summary.check_ideas, summary.turn_notes = [], [], []


def merge_snapshots(first: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    """The guidance seen first, plus files that appeared later. Edits made during a session don't count against it."""
    out = {**now, "git": first.get("git") or now.get("git"), "agents": {**now.get("agents", {}), **first.get("agents", {})},
           "agents_seen": first.get("agents_seen", [])}
    for kind in KINDS:
        old = {i["path"]: i for i in first.get(kind, [])}
        fresh = {i["path"]: i for i in now.get(kind, [])}
        kept = [fresh[p] if outdated(i) and fresh.get(p, {}).get("content_hash") == i["content_hash"] else i for p, i in old.items()]
        out[kind] = [*kept, *({**i, "came_later": True} for p, i in fresh.items() if p not in old)]
    return out


def at_once[T, R](fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
    """The results in order. After a failure nothing new is begun, and the failure is raised."""
    with ThreadPoolExecutor(AT_ONCE) as pool:
        jobs = [pool.submit(fn, x) for x in items]
        try:
            return [j.result() for j in jobs]
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise


class NotSendable(ValueError):
    """The converted session breaks the format, so the server would refuse it."""


class Runner:
    def __init__(self, store: Store, *, server: str, settings: dict[str, Any] | None = None, kiro_dir: Path | None = None,
                 idle_seconds: float = IDLE_SECONDS, ask: Any = None, focus: str | None = None) -> None:
        self.store, self.server, self.idle_seconds = store, server, idle_seconds
        self.settings = settings or {}
        self.ask = ask
        self.focus = focus.lower() if focus else None  # look at this repository alone
        self.looked: set[str] = set()
        self.reviews: dict[str, Future[bool]] = {}  # sessions that AI reads now
        self._pool = ThreadPoolExecutor(AT_ONCE, thread_name_prefix="review")
        self._stop = threading.Event()
        self._no_ai: set[str] = set()  # harnesses whose AI could not be used in this round
        self._repos_of: dict[tuple[str, int], set[str]] = {}
        self.harnesses = registry.known({FIRST_HARNESS: kiro_dir})
        self.started = float(store.note("first_run") or 0)
        if not self.started:
            self.started = time.time()
            store.set_note("first_run", str(self.started))
        if store.note("version") != __version__:  # a new version may manage what the last one could not
            with store.tx() as db:
                db.execute("UPDATE sessions SET size = -1 WHERE state = 'failed' OR why = 'not in a git repository' OR id IN (SELECT session_id FROM uploads WHERE dead = 1)")
            store.set_note("version", __version__)
        for harness in self.harnesses:
            reads, note = f"{harness.converter_version}.{PROMPT_VERSION}", _note_of("converter", harness)
            if store.note(note) != reads:  # more is read from a session than before, so all of this harness are looked at once more
                with store.tx() as db:
                    db.execute("UPDATE sessions SET size = -1 WHERE harness = ? AND state IN ('open', 'finished')", (harness.id,))
                store.set_note(note, reads)

    # settings: the user's own file wins over the server's

    def _on(self) -> list[Harness]:
        chosen = registry.switched_on(paths.load_config())
        return [h for h in self.harnesses if h.id in chosen]

    def _ai(self, harness: Harness, imported: bool) -> Any | None:
        if self.settings.get("ai", True) is False:
            return None
        return self.ask or harness.asker(self.store, self.settings, imported=imported, stop=self._stop)

    def left_out(self, repo: str) -> str:
        """Why a repository is not looked at; empty if it is."""
        own = paths.load_config()  # `unpack ignore` counts at once, also for a session that is being read
        if repo.lower() in {str(r).lower() for r in (*self.settings.get("excluded_repos", []), *own.get("excluded_repos", []))}:
            return OPTED_OUT
        only = {str(r).lower() for r in own.get("only_repos") or self.settings.get("only_repos", [])}
        return "repository not chosen" if only and repo.lower() not in only else ""

    def too_old(self, mtime: float) -> bool:
        days = self.settings.get("import_days", IMPORT_DAYS)  # 0: no limit
        return bool(days) and time.time() - mtime > days * 86400

    def to_do(self) -> tuple[int, int]:
        """Sessions not looked at yet, and those that are too old to be."""
        known = {(r["harness"], r["dir"]) for r in self.store.rows("SELECT harness, dir FROM sessions")}
        new = [self.too_old(mtime) for h in self._on() for folder, _, mtime in h.sessions() if (h.id, str(folder)) not in known]
        return new.count(False), new.count(True)

    def _in_focus(self, folder: Path, size: int, harness: Harness | None = None) -> bool:
        if self.focus is None:
            return True
        harness = harness or self.harnesses[0]
        key = session_key(harness.id, harness.session_id(folder))
        if (key, size) not in self._repos_of:
            session = harness.read(folder)
            if session is None:
                return False
            where = harness.locate(folder, session, None)
            self._repos_of[key, size] = {n.lower() for n in (where.name, where.agent_repo, *(o.name for o in where.others)) if n}
        return self.focus in self._repos_of[key, size]

    def _allowed(self, where: Where) -> tuple[Where, str, str]:
        """(what may be looked at, how much of it may be kept, why not). A session holds text of every repository that was opened or
        changed in it, so the strictest wish counts. An agent's home that wants to stay out is only not mentioned."""
        modes = [read_unpack_yml_mode(where.project.root) if where.project.root else None]
        why, hide = self.left_out(where.name), set()
        for o in where.others:
            mode, out = read_unpack_yml_mode(o.root), self.left_out(o.name)
            if o.opened or o.changed:
                modes.append(mode)
                why = why or (out if out == OPTED_OUT else "")
            if out or (mode not in (None, "full") and not o.opened and not o.changed):
                hide.add(o.name)
        mode = "off" if "off" in modes else "metadata" if "metadata" in modes or self.settings.get("metadata_only") else "full"
        return where.without(hide), mode, OPTED_OUT if mode == "off" else why

    def tick(self, budget_s: float = 20.0, wait_for_ai: bool = True) -> int:
        """Look once. The fixed checks, which are quick, go through all sessions, the newest first. AI then reads several sessions at the same time.
        Without `wait_for_ai` it goes on reading after this returns."""
        end = time.monotonic() + budget_s
        self._no_ai = set()
        self._reap()
        if self.store.queue_full():
            self.started = time.time()  # what ends meanwhile is looked at later, like the sessions from before the installation
            return 0
        if not wait_for_ai:
            self._begin_reviews()
        now = time.time()
        known = {(r["harness"], r["dir"]): r for r in self.store.rows("SELECT id, harness, dir, size, mtime, state, imported, ai FROM sessions")}
        live, old = [], []
        for harness in self._on():
            for folder, size, mtime in harness.sessions():
                if session_key(harness.id, harness.session_id(folder)) in self.reviews:
                    continue  # looked at again when that is done
                row = known.get((harness.id, str(folder)))
                changed = row is None or row["size"] != size
                finishing = row is not None and row["state"] == "open" and now - mtime >= self.idle_seconds
                if not (changed or finishing):
                    continue
                if row is None and self.too_old(mtime):
                    continue
                if not self._in_focus(folder, size, harness):
                    continue
                imported = bool(row["imported"]) if row else mtime < self.started - self.idle_seconds
                (old if imported else live).append((mtime, folder, size, imported, harness))
        done = 0
        if self.settings.get("ai", True) is not False and self.store.rows("SELECT 1 FROM sessions WHERE ai = 'off' AND state = 'finished' LIMIT 1"):
            with self.store.tx() as db:  # AI was turned on again: what was checked without it gets its review
                db.execute("UPDATE sessions SET ai = 'waiting' WHERE ai = 'off' AND state = 'finished'")
        for group in (live, old):
            for mtime, folder, size, imported, harness in sorted(group, reverse=True, key=lambda x: x[0]):
                if time.monotonic() > end or self.store.queue_full():
                    return done
                self._safely(folder, size, mtime, imported, True, harness)
                done += 1
                if not wait_for_ai:
                    self._begin_reviews()
        if not wait_for_ai:
            self._begin_reviews()
            return done
        while (time.monotonic() <= end and self._begin_reviews()) or self.reviews:
            wait(self.reviews.values(), return_when=FIRST_COMPLETED)
            done += self._reap()
        return done

    def close(self) -> None:
        """Ends the reviews at their next question. What was answered is kept, so they go on from there later."""
        self._stop.set()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _reap(self) -> int:
        """Forgets the reviews that have ended. Returns how many of them got through."""
        ended = [self.reviews.pop(sid) for sid, job in list(self.reviews.items()) if job.done()]
        return sum(not j.cancelled() and j.result() for j in ended)

    def _safely(self, folder: Path, size: int, mtime: float, imported: bool, later: bool, harness: Harness) -> None:
        try:
            self.process(folder, size, mtime, imported, later, harness)
        except Exception as exc:  # one broken session must not stop the others
            why = f"not valid: {exc}" if isinstance(exc, NotSendable) else type(exc).__name__
            key = session_key(harness.id, harness.session_id(folder))
            log.warning("session %s could not be analysed: %s", key, why)
            self.store.save_session(key, harness=harness.id, dir=str(folder), size=size, mtime=mtime, state="failed", why=why,
                                    imported=int(imported))

    def _rest(self, harness: Harness) -> str:
        return f"{date.today()} {harness.limits(self.settings)}"  # a new day, limit or model ends the rest

    def _resting(self, harness: Harness) -> bool:
        until, _, why = self.store.note(_note_of("ai_rest", harness)).partition(" ")
        return self.settings.get("ai", True) is not False and self.ask is None and self.focus is None and why == self._rest(harness) and time.time() < float(until)

    def _begin_reviews(self) -> bool:
        """Gives AI finished sessions that wait for it, live ones and those with the most measured problems first. Whether any review is going on."""
        ready = {h.id: h for h in self._on() if h.id not in self._no_ai and not self._resting(h)}
        if not ready or self._stop.is_set() or len(self.reviews) >= AT_ONCE or self.store.queue_full():
            return bool(self.reviews)
        for r in self.store.rows(f"SELECT id, harness, dir FROM sessions WHERE ai = 'waiting' AND state = 'finished' AND harness IN ({', '.join('?' * len(ready))}) "
                                 "AND (? IS NULL OR " + OF_REPO + ") ORDER BY imported, priority DESC, mtime DESC LIMIT 200",
                                 *ready, self.focus, self.focus, self.focus):
            if len(self.reviews) >= AT_ONCE:
                break
            if r["id"] not in self.reviews:
                self.reviews[r["id"]] = self._pool.submit(self._review_one, Path(r["dir"]), ready[r["harness"]])
        return bool(self.reviews)

    def _review_one(self, folder: Path, harness: Harness) -> bool:
        key = session_key(harness.id, harness.session_id(folder))
        row = self.store.session(key)
        if row is None or harness.id in self._no_ai or self._stop.is_set():
            return False
        self._safely(folder, row["size"], row["mtime"], bool(row["imported"]), False, harness)
        after = self.store.session(key)
        if after is None or after["ai"] != "waiting":
            return True
        if not self._stop.is_set():  # no AI now, as without credits; the rest of this harness would fare no better
            self._no_ai.add(harness.id)
            self.store.set_note(_note_of("ai_rest", harness), f"{time.time() + AI_REST_SECONDS} {self._rest(harness)}")
        return False

    def process(self, folder: Path, size: int, mtime: float, imported: bool = False, later: bool = False, harness: Harness | None = None) -> str:
        """Analyse one session as far as it has got, `later` without AI for now. Returns its new state."""
        harness = harness or self.harnesses[0]
        sid = harness.session_id(folder)
        key = session_key(harness.id, sid)
        self.looked.add(key)
        row = self.store.session(key)
        base = {"harness": harness.id, "dir": str(folder), "size": size, "mtime": mtime, "imported": int(imported)}

        def _skip(why: str) -> str:
            self.store.save_session(key, **base, state="skipped", why=why, ai="")
            with self.store.tx() as db:
                db.execute("DELETE FROM uploads WHERE session_id = ?", (key,))
            return "skipped"

        session = harness.read(folder)
        if session is None:
            if time.time() - mtime > 3600:
                return _skip("unreadable")
            return "new"  # still being created
        places = session.places
        if any(paths.is_internal_eval_path(p) for p in places):
            return _skip("Unpack's own review")
        kept = _kept(row)
        seen = list(dict.fromkeys([*kept.get("agents_seen", []), *filter(None, [session.agent])]))
        where, mode, why = self._allowed(harness.locate(folder, session, seen))
        project = where.project
        root, ref, repo = project.root, project.ref, where.name
        if why:
            return _skip(why)
        base["also"] = "".join(f" {n} " for n in sorted({n.lower() for n in (*(o.name for o in where.others), where.agent_repo) if n and n != repo}))

        idle = time.time() - mtime >= self.idle_seconds
        turns = session.turns
        if turns == 0:
            if idle:
                return _skip("no finished turn")
            # Kept from the very start, before the agent can change its own rules or commit anything.
            first = self._guidance(harness, kept, where, imported, session)
            self.store.save_session(key, **base, state="open", repo=repo, snapshot=_pack(first, repo, seen))
            return "open"
        if row is not None and row["state"] == "open" and turns == row["turns"] and not idle:
            self.store.save_session(key, **base)
            return "open"

        parts = self._guidance(harness, kept, where, imported, session)
        guidance = harness.combine(where, parts, seen, places[0] if places else "")
        if guidance is not None:  # a log may keep only the agent chosen last, so each one is noted when it is seen
            guidance["agents_seen"] = seen
        scanner = SecretScanner(root)
        for p in dict.fromkeys([*map(Path, places), *(o.root for o in where.others)]):  # each of these folders may hold keys of its own
            if p != root and p.is_dir():
                scanner.env_file_secrets += SecretScanner(p, include_process_env=False).env_file_secrets
        redactions: dict[str, int] = {}
        lines, redactions = scanner.redact_value(session.lines, redactions)
        subs, redactions = scanner.redact_value(session.subs, redactions)
        clean_guidance = scanner.redact_value(guidance, {})[0] if guidance else None
        clean = replace(session, meta=scanner.redact_value(session.meta, {})[0], lines=lines, subs=subs)
        git = (guidance or {}).get("git") or {}
        repo_info = {"remote_url": _public_url(ref.get("remote_url")), "commit": git.get("commit"),
                     "branch": scanner.redact_value(git.get("branch"), {})[0] if git.get("branch") else None,
                     "worktree": project.worktree, "origin": harness.started_by(clean), "places": where.places()}

        text = harness.convert(clean, clean_guidance, repo_info)
        tl = build_timeline(text)
        facts = read_repo_facts(root) if root and not imported and project.kind != "worktree" else {}  # an old session saw other files
        there = {o.name: read_repo_facts(o.root) for o in where.others} if facts else {}
        ws = Workspace.from_snapshot(clean_guidance, all_facts([facts, *there.values()]) if there else facts)
        findings, errors = run_checks(tl, ws)
        summary = code_summary(tl, findings)

        state, ai = ("finished" if idle else "open"), ""
        if idle:
            answers = self.store.answers()
            findings, summary, ai = self._review(harness, tl, ws, findings, summary, imported, later)
            if ai == "waiting" and row is not None and (row["state"], row["ai"], row["size"]) == (state, ai, size) and self.store.answers() == answers:
                return state  # still no AI, so there is nothing new to send
        priority = sum(f.severity == "problem" for f in findings) + (summary.credits or 0) / 100

        # Text from the AI passes the scanner too.
        findings = [Finding.model_validate(x) for x in scanner.redact_value([f.model_dump() for f in findings], {})[0]]
        summary = SessionSummary.model_validate(scanner.redact_value(summary.model_dump(), {})[0])
        if mode == "metadata":
            strip_text(findings, summary)
            text = without_text(text)
            clean_guidance = None
        if errors_found := validation_errors(text):
            raise NotSendable(problem_place(errors_found[0]))
        revision = max(int(time.time() * 1000), (row["revision"] if row else 0) + 1)
        self.store.queue_upload(key, self.server, {
            "format": FINDING_FORMAT, "agent": harness.id, "revision": revision, "repo": {
                "owner": ref["owner"], "name": ref["name"], "default_branch": ref["default_branch"], "remote_url": repo_info["remote_url"],
            },
            **({"others": [_other(o, there.get(o.name), mode) for o in where.others]} if where.others else {}),
            **({"agent_repo": where.agent_repo} if where.agent_repo and mode == "full" else {}),
            "capture_mode": mode, "finished": idle, "imported": imported, "ai": ai or "off", "session": text,
            "guidance": _guidance_upload(clean_guidance),
            "commands": _commands(facts) if mode == "full" else None,
            "findings": [f.model_dump() for f in findings], "summary": summary.model_dump(),
            "versions": {"cli": __version__, "converter": harness.converter_version, "prompts": PROMPT_VERSION, "checks": check_versions()},
            "check_errors": errors, "redactions": redactions,
        })
        self.store.save_session(
            key, **base, state=state, why="", repo=repo, turns=turns, ai=ai, priority=priority, revision=revision,
            snapshot=_pack(parts, repo, seen),
        )
        if why := self._allowed(where)[2]:  # chosen while AI was reading
            return _skip(why)
        return state

    def _guidance(self, harness: Harness, kept: dict[str, Any], where: Where, imported: bool, session: Session) -> dict[str, dict[str, Any]]:
        """The rules and skills of each repository that has a part in the session, by its name. Empty when they can't be known."""
        project, parts = where.project, kept.get("parts", {})
        if "" in parts:  # noted by a version before 0.4.0, which knew only the folder that was opened
            opened = where.name if where.opened else next((o.name for o in where.others if o.opened), None)
            parts = {opened: parts[""]} if opened else {}
        began = session.created
        cwd = next((Path(p).expanduser() for p in session.places), None)
        out = {}
        # A folder that is gone may have been another state of the repository, so its rules are not known.
        if project.root and (project.kind in ("repo", "folder") or (project.kind in ("inside", "elsewhere") and cwd and cwd.is_dir())) and not (
                imported and project.kind == "folder"):
            out[where.name] = self._had(harness, project.root, parts.get(where.name), imported, began, project.kind != "folder")
        for o in where.others:
            out[o.name] = self._had(harness, o.root, parts.get(o.name), imported, began, False, o.listed if not o.opened and not o.changed else None)
        return {k: v for k, v in out.items() if v is not None}

    def _had(self, harness: Harness, root: Path, kept: dict[str, Any] | None, imported: bool, began: float | None, note_git: bool,
             listed: Agents | None = None) -> dict[str, Any] | None:
        """One repository's rules and skills as they were."""
        if imported and kept is not None and harness.complete(kept):
            return kept
        git: dict[str, str | None] = {}
        try:
            if kept is None and note_git and began is not None:
                git = {"commit": commit_at(root, began), "branch": None if imported else current_branch(root)}
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        if imported:
            try:
                then = harness.guidance_at(root, began, listed) if began is not None else None
            except (OSError, subprocess.SubprocessError, tarfile.TarError):
                then = None
            return then | {"git": git or (kept or {}).get("git") or {}} if then is not None else kept
        now = harness.guidance(root, listed) | {"git": git}
        return merge_snapshots(kept, now) if kept else now

    def _review(self, harness: Harness, tl: Any, ws: Workspace, findings: list[Finding], summary: SessionSummary,
                imported: bool, later: bool) -> tuple[list[Finding], SessionSummary, str]:
        """Tier 1 and 2 AI. Whatever was answered is kept if the credits run out half-way."""
        ask = self._ai(harness, imported)
        if ask is None:
            return findings, summary, "off"
        if later:
            return findings, summary, "waiting"
        try:
            findings = findings + (false_claims(ask, tl) or [])
            reports = reports_on(findings, tl, ws)
            found: list[Problem] = []
            notes = read_turns(ask, tl, list(reports.values()), found)
            findings = take_answers(ask, findings, reports, tl, ws, notes)
            summary = without_misread(summary, findings, tl).model_copy(update={"turn_notes": notes})
            todo = worth_reviewing(findings)
            places = [next(n for n, x in enumerate(findings) if x is f) for f in todo]
            for n, judged in zip(places, at_once(lambda f: review_finding(ask, f, tl, ws, notes), todo), strict=True):
                findings[n] = judged
            findings = findings + wrong_results(notes)

            def _sure(named: list[Problem], **how: bool) -> list[Finding]:
                """Those that a second reading confirms."""
                return [f for f in at_once(lambda f: confirm(ask, f, tl, ws, notes), as_findings(named, findings, **how)) if f is not None]

            findings = findings + _sure(found)

            def _agreed(f: Finding) -> bool:
                """A broad judgement needs a second reading too."""
                return not misread(ask, f, tl, ws, notes) if f.type == "human_correction" else confirm(ask, f, tl, ws, notes) is not None

            across: list[Problem] = []
            answer = ai_summary(ask, tl, [f for f in findings if f.verdict != "wrong"], summary, notes, across, _agreed, candidates(tl, ws, findings),
                                unused.candidates(tl, ws, findings))
            if answer is not None:
                summary, extra = answer
                named = [f for f in extra if f.check == unused.CHECK]
                findings = findings + [f for f in extra if f.check != unused.CHECK]
                # The review sees the text of the skill, not only its description.
                findings = findings + [f for f in at_once(lambda f: review_finding(ask, f, tl, ws, notes), named) if f.verdict == "real_problem"]
                findings = findings + _sure(across, whole_session=True)
        except AIUnavailable as exc:
            log.info("AI review is waiting: %s", exc)
            if not self._stop.is_set():
                self.store.set_note("ai_problem", str(exc)[:200])
            return findings, summary, "waiting"
        self.store.set_note("ai_problem", "")
        return findings, summary, "done"


def _note_of(name: str, harness: Harness) -> str:
    """The first harness keeps the name from the time when it was the only one."""
    return name if harness.id == FIRST_HARNESS else f"{name}:{harness.id}"


def _pack(parts: dict[str, dict[str, Any]], repo: str, seen: list[str]) -> bytes | None:
    """The rules of the repository itself, and `also` those of others."""
    also = {k: v for k, v in parts.items() if k != repo}
    return gzip.compress(json.dumps({**parts.get(repo, {}), "of": repo if repo in parts else "", "also": also, "agents_seen": seen}).encode()) if parts else None


def _kept(row: Any) -> dict[str, Any]:
    """What was noted of the rules when the session was last looked at."""
    if row is None or not row["snapshot"]:
        return {}
    kept = json.loads(gzip.decompress(row["snapshot"]))
    of, also, seen = kept.pop("of", None), kept.pop("also", {}), kept.get("agents_seen", [])
    return {"parts": {"": kept} if of is None else {**also, **({of: kept} if of else {})}, "agents_seen": seen}


def all_facts(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Of several repositories. What is unknown in one is unknown in all."""
    return {k: None if any(f.get(k) is None for f in facts) else sorted({x for f in facts for x in f[k]}) for k in ("make_targets", "scripts", "files")}


def _commands(facts: dict[str, Any] | None) -> dict[str, Any] | None:
    return {"make": facts.get("make_targets"), "scripts": facts.get("scripts")} if facts else None


def _other(o: Other, facts: dict[str, Any] | None, mode: str) -> dict[str, Any]:
    return {"owner": o.ref["owner"], "name": o.ref["name"], "default_branch": o.ref["default_branch"], "remote_url": _public_url(o.ref.get("remote_url")),
            "opened": o.opened, "changed": o.changed, "commands": _commands(facts) if mode == "full" else None}


def _public_url(url: str | None) -> str | None:
    """The remote address without any sign-in inside it. Local paths are not sent."""
    if not url:
        return None
    if "://" in url:
        scheme, rest = url.split("://", 1)
        if scheme == "file":
            return None
        host, _, path = rest.partition("/")
        return f"{scheme}://{host.rsplit('@', 1)[-1]}/{path}"
    return url if "@" in url and ":" in url else None


def _guidance_upload(snapshot: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    if snapshot is None:
        return None
    keep = ("path", "kind", "scope", "content_hash", "name", "description", "inclusion", "file_match_pattern", "text", "first_line",
            "header", "patterns", "loads", "problem", "problem_detail", "came_later", "given_by")
    # README files are not guidance the agent was given, and may be large.
    cut = {"description": 4000, "name": 300, "inclusion": 100, "file_match_pattern": 1000, "problem_detail": 500}
    return [{k: i[k][: cut[k]] if k in cut and isinstance(i.get(k), str) else i.get(k) for k in keep} | {k: i[k] for k in ("repo", "not_opened", "everywhere") if i.get(k)}
            for kind in ("steering", "skills") for i in snapshot.get(kind, [])]


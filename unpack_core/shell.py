"""Reads what a shell command did, from its text and output. Never runs anything.

`cat f` is a file read, `cat > f` is a file write, and `make test | tail` hides the test result from
the exit code. The checks need those facts, so this module works them out. When a command can't be
understood with confidence, `understood` is False and callers must treat its effects as unknown.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field

HEREDOC_RE = re.compile(
    r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n(.*?)(?:^[\t ]*\2[ \t]*$|\Z)", re.DOTALL | re.MULTILINE
)
_ENV_SET = re.compile(r"^[A-Za-z_]\w*=")
_WRAPPERS = {"sudo", "env", "time", "nohup", "command", "exec", "stdbuf", "nice", "builtin", "then",
             "do", "else", "!", "uv", "poetry", "pipenv", "bundle", "npx", "bunx", "pnpx", "xvfb-run"}
_RUNNER_SUBCOMMAND = {"uv": "run", "poetry": "run", "pipenv": "run", "bundle": "exec"}
_OPERATORS = {"&&", "||", ";", "|", "|&", "&", "\n", ";;"}
_READERS = {"cat", "head", "tail", "less", "more", "nl", "bat", "wc", "od", "xxd", "file", "stat"}
_SCANNERS = {"grep", "egrep", "fgrep", "rg", "ag", "awk", "sort", "uniq", "cut", "diff", "jq"}
_NO_FILES = {
    "echo", "printf", "ls", "pwd", "true", "false", "test", "[", "which", "whoami", "date", "sleep", "exit",
    "export", "find", "tree", "du", "df", "ps", "kill", "id", "uname", "type", "mkdir", "chmod", "set", "tr",
    "seq", "wait", "read", "source", ".", "basename", "dirname", "realpath", "cd", "xargs",
}
_QUIET_FLAGS = {"-s", "-q", "-v", "-vv", "-qq", "--silent", "--quiet", "--verbose"}
_INSTALLS = re.compile(
    r"^(?:pip3?|python3? -m pip|uv pip) install (?!.*(?:-r|--requirement|-e|--editable|\.)(?:\s|$))\S"
    r"|^(?:uv|poetry|cargo|pnpm|yarn|bun) add \S|^(?:npm|pnpm) (?:install|i|add) (?:-\S+ )*[^-\s]"
    r"|^go get \S|^gem install \S|^composer require \S"
)
_TEST_PROGRAMS = re.compile(
    r"^(?:"
    r"(?:make|just|task) (?:\S+ )*(?:test|tests|check|test-\S+|unit|unittest)(?![\w./])"
    r"|(?:python3?(?:\.\d+)? -m )?(?:pytest|py\.test)\b|python3?(?:\.\d+)? -m unittest\b"
    r"|python3? manage\.py test\b|tox\b|nox\b"
    r"|(?:npm|yarn|pnpm|bun) (?:run )?(?:test|t|e2e|integration|smoke)(?:[:-]\S+)?(?=\s|$)|(?:deno|hatch|flutter|dart|hardhat|forge|terraform|lein|sbt|bazel|bazelisk|composer|php artisan|rails|zig build) (?:run )?test(?:s|:\S+)?(?=\s|$)"
    r"|(?:npm|yarn|pnpm|bun) (?:workspaces? \S+ |-{1,2}\S+ (?:\S+ )?)+(?:run )?(?:test|e2e|integration|smoke)(?:[:-]\S+)?(?=\s|$)"
    r"|(?:turbo|nx|lerna)\b.* (?:test|e2e)(?:[:-]\S+)?(?=\s|$)|node\b(?: -\S+)* --test\b|gotestsum\b|ginkgo\b|behave\b|robot\b|rake (?:test|spec)\b"
    r"|xcodebuild\b.* test\b"
    r"|newman run\b|bru run\b|k6 run\b|hurl\b.* --test\b|(?:schemathesis|st) run\b|dredd\b|tavern-ci\b"
    r"|(?:jest|vitest|mocha|ava|playwright test|cypress run)\b"
    r"|go test\b|cargo (?:test|nextest)\b"
    r"|(?:mvn|\./mvnw|mvnw)\b.*\b(?:test|verify|integration-test)\b"
    r"|(?:gradle|\./gradlew|gradlew)\b.*\b(?:\w*[tT]est|check)\b"
    r"|dotnet test\b|rspec\b|phpunit\b|\./vendor/bin/phpunit\b|ctest\b|bats\b|swift test\b|mix test\b"
    r")"
)
_NOT_A_RUN = re.compile(r"\s(?:--version|--help|-h|--collect-only|--co|--listTests|--list|-n)(?:\s|$)")
_FAILED = re.compile(
    r"\b[1-9]\d* (?:failed|failing|errors?|failures?)\b|\b(?:Failures|Errors): [1-9]|FAILED \(|"
    r"^FAIL(?:ED)?\b|^--- FAIL|test result: FAILED|BUILD FAIL(?:URE|ED)|make: \*\*\* |"
    r"Tests:\s+[1-9]\d* failed|^(?:#|ℹ) fail [1-9]|\*\* TEST FAILED|Some tests failed|npm ERR!|ERROR collecting|INTERNALERROR|There (?:was|were) failing tests",
    re.MULTILINE,
)
_PASSED = re.compile(
    r"\b[1-9]\d* (?:passed|passing)\b|^OK(?: \(|$)|^ok\s+\S+|test result: ok|BUILD SUCCESS|"
    r"Tests:\s+[1-9]\d* passed|^(?:#|ℹ) pass [1-9]|\*\* TEST SUCCEEDED|All (?:\d+ )?tests passed|Successfully ran target \S*test|"
    r"\b[1-9]\d* (?:runs|examples|tests)\b.*\b0 failures|^DONE [1-9]\d* tests|\bPASSED in [\d.]+s|Tests run: [1-9]\d*, Failures: 0, Errors: 0|^PASS\b",
    re.MULTILINE,
)
_NONE_RAN = re.compile(r"no tests ran|collected 0 items|No tests found|no test files|Ran 0 tests")
# A script that the agent wrote to test something has no known name or output, only signs.
_RUNS_CODE = {"python", "python3", "node", "bash", "sh", "zsh", "ruby", "perl", "php", "deno", "bun", "ts-node", "tsx"}
_REQUESTS = {"curl", "wget", "http", "https", "xh", "grpcurl"}
_TEST_NAME = re.compile(r"^(?:tests?|e2e|smoke)(?:[_.-]|$)|[_.-](?:tests?|e2e|smoke|spec)$", re.IGNORECASE)
_NOT_TEST_NAME = re.compile(r"data|set_?up|fixture|util|helper|server|config|seed", re.IGNORECASE)
_TALLY = re.compile(
    r"\b\d+\s*(?:/|of|out of)\s*\d+\s+(?:\w+\s+){0,2}(?:passed|passing|pass|succeeded|successful)\b|\b\d+ (?:\w+ )?passed\b"
    r"|\b(?:passed|failed)\b\W{0,4}[:=]\W{0,4}\d+", re.IGNORECASE)
_MARKS = re.compile(r"^\W{0,6}(?:(?:PASS|FAIL)(?:ED)?\b|[✅✓✔❌✗✘])", re.MULTILINE)
_ABOUT_TESTS = re.compile(r"\b(?:tests?|expect\w*|status|passed|HTTP|[1-5]\d\d)\b", re.IGNORECASE)
_OWN_FAILED = re.compile(r"\bfailed\b\W{0,4}[:=]\W{0,4}[1-9]|\b[1-9]\d* (?:\w+ )?failed\b|^\W{0,6}(?:FAIL(?:ED)?\b(?!\W{0,4}[:=])|[❌✗✘])", re.IGNORECASE | re.MULTILINE)
_SHARE = re.compile(r"\b(\d+)\s*(?:/|of|out of)\s*(\d+)\s+(?:\w+\s+){0,2}(?:passed|passing|pass|succeeded|successful)\b", re.IGNORECASE)
_CODE_REQUEST = re.compile(r"\b(?:requests|httpx|session|client|axios)\.(?:get|post|put|patch|delete|request)\(|\bfetch\(|\burlopen\(")
_NOT_STARTED = re.compile(
    r"command not found|No module named|No rule to make target|Missing script|No such file or directory|"
    r"can't open file|not recognized as"
)


_NO_FILE = re.compile(r"/(?:dev|proc|sys)(?:/|$)")  # `< /dev/null` reads nothing


@dataclass
class ShellFacts:
    """What one shell call did. Paths are relative to the workspace when they are inside it."""

    reads: list[str] = field(default_factory=list)
    read_parts: dict[str, str] = field(default_factory=dict)  # path -> which part ("" = all of it)
    writes: list[str] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    moves: list[tuple[str, str]] = field(default_factory=list)
    written_text: dict[str, str] = field(default_factory=dict)  # only for `cat > f <<EOF`
    segments: list[str] = field(default_factory=list)  # each simple command, without its redirects
    ran_in: list[str] = field(default_factory=list)  # the folder of each segment
    installs: list[str] = field(default_factory=list)
    ran_tests: bool = False
    own_tests: bool = False  # they were a script of the agent's own, not a known test program
    sent_requests: bool = False  # it called a server, which is a way to try something out but not a test run
    test_result: str = "unknown"  # passed | failed | unknown
    clean: str = ""
    understood: bool = True

    @property
    def changes_files(self) -> bool:
        return bool(self.writes or self.deletes or self.moves)


def relative(path: str, cwd: str, root: str) -> str:
    """A path as seen from the workspace folder; paths outside it stay absolute."""
    p = path if posixpath.isabs(path) else posixpath.join(cwd or root or ".", path)
    p = posixpath.normpath(p)
    root = posixpath.normpath(root) if root else ""
    if root and (p == root or p.startswith(root + "/")):
        return posixpath.relpath(p, root)
    return p


def with_home(command: str, home: str) -> str:
    """The command with the home folder written out, so that `cd ~/shop` names a folder."""
    return re.sub(r"(?<![\w/.~-])(?:~|\$HOME\b|\$\{HOME\})(?=[/\s;&|\"']|$)", lambda _: home, command) if home else command


def _split(command: str) -> list[list[str]] | None:
    lex = shlex.shlex(command.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|<>()")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return [list(lex)]
    except ValueError:
        return None


def _segments(tokens: list[str]) -> list[tuple[str, list[str]]]:
    """[(operator before it, words)]"""
    out: list[tuple[str, list[str]]] = [("", [])]
    for tok in tokens:
        if tok in _OPERATORS:
            out.append((tok, []))
        else:
            out[-1][1].append(tok)
    return [(op, w) for op, w in out if w]


def _strip_wrappers(words: list[str]) -> list[str]:
    words = list(words)
    while words:
        head = words[0]
        if _ENV_SET.match(head):
            words.pop(0)
        elif head in ("timeout", "gtimeout"):
            words.pop(0)
            while words and (words[0].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", words[0])):
                words.pop(0)
        elif head in _RUNNER_SUBCOMMAND:
            if len(words) > 1 and words[1] == _RUNNER_SUBCOMMAND[head]:
                words = words[2:]
            else:
                break
        elif head in _WRAPPERS:
            words.pop(0)
        else:
            break
    if words and "/" in words[0] and not words[0].startswith("./"):
        words[0] = words[0].rsplit("/", 1)[1]  # /usr/bin/python3, .venv/bin/pytest
    return words


def _files(words: list[str], value_flags: str = "") -> list[str]:
    out, skip = [], False
    for w in words:
        if skip:
            skip = False
        elif w.startswith("-") and len(w) > 1:
            skip = len(w) == 2 and w[1] in value_flags
        elif w != "-":
            out.append(w)
    return out


def _looks_like_path(word: str) -> bool:
    return not re.search(r"[*?$`{}]", word) and not word.isdigit()


def test_result(output: str, exit_code: int | None, exit_is_reliable: bool) -> str:
    """The test outcome from the output first, then from the exit code when nothing hides it."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", output)
    if _FAILED.search(text) and not re.search(r"\b0 (?:failed|failures)\b(?!.*\b[1-9]\d* failed)", text):
        return "unknown" if _NOT_STARTED.search(text) and not re.search(r"\d+ (?:passed|failed)", text) else "failed"
    if _NONE_RAN.search(text) or (_NOT_STARTED.search(text) and not _PASSED.search(text)):
        return "unknown"
    if _PASSED.search(text):
        return "passed"
    if exit_is_reliable and exit_code is not None and text.strip():
        return "passed" if exit_code == 0 else "failed"
    return "unknown"


def _own_result(output: str) -> str:
    """Only what the output says: a script that ends well may still have found failures."""
    shares = [(int(a), int(b)) for a, b in _SHARE.findall(output)]
    if _OWN_FAILED.search(output) or any(a < b for a, b in shares):
        return "failed"
    return "passed" if _TALLY.search(output) or _MARKS.search(output) else "unknown"


_IN_CONTAINER = re.compile(r"^(?:docker|podman|docker-compose|podman-compose|nerdctl)\b")
_CONTAINER_VALUE = re.compile(  # flags that take the next word as their value
    r"^(?:-[a-zA-Z]*[efuwvplh]|--(?:file|env|env-file|user|workdir|volume|publish|name|project-name|profile|network|entrypoint|label|index|mount|platform|context|host))$")


def _inside(words: list[str]) -> list[str]:
    """What `docker compose exec api pytest` runs in the container: pytest. Empty if it runs nothing there that the text names."""
    rest, seen = list(words[1:]), False
    while rest:
        w = rest.pop(0)
        if _CONTAINER_VALUE.match(w):
            rest = rest[1:]
        elif w.startswith("-") or (w == "compose" and not seen) or (w == "container" and not seen):
            continue
        elif not seen:
            if w not in ("exec", "run"):
                return []
            seen = True
        else:  # the service, container or image
            break
    while len(rest) > 2 and rest[0].rsplit("/", 1)[-1] in ("sh", "bash") and re.fullmatch(r"-\w*c", rest[1]):
        inner = _split(rest[2])
        parts = _segments(inner[0]) if inner else []
        rest = parts[-1][1] if parts else []
    return _strip_wrappers(rest)


def _is_own_test(words: list[str]) -> bool:
    name = words[0]
    if name in _RUNS_CODE:
        name = next((w for w in words[1:] if not w.startswith("-") and w not in ("run", "HEREDOC")), "")
    elif not name.startswith("./") and not name.endswith(".sh"):
        return False
    stem = re.sub(r"\.\w+$", "", posixpath.basename(name))
    return bool(name and _TEST_NAME.search(stem) and not _NOT_TEST_NAME.search(stem))


def maybe_tests(facts: ShellFacts) -> bool:
    """A command that names tests as something to run, though no known program does it. Nobody can say then that no test ran."""
    return any(re.search(r"(?<![\w./-])(?:[\w-]+[:-])?(?:tests?|specs?|e2e)(?:[:-][\w-]+)*(?![\w./-])", s.partition(" ")[2])
               and s.split()[0] not in _READERS | _SCANNERS | _NO_FILES | {"git", "rm", "cp", "mv", "touch", "sed", "cd"} for s in facts.segments)


def _is_request(words: list[str], text: str) -> bool:
    """A call to a server whose answer matters. Fetching a file or an installer is none."""
    if words[0] not in _REQUESTS or len(words) < 2 or _NOT_A_RUN.search(text) or re.search(r"//(?:[\w-]+\.)*(?:github|githubusercontent|pypi|npmjs|debian|ubuntu)\.", text):
        return False
    if words[0] == "wget":
        return bool(re.search(r"--spider|-q?O\s?-", text))
    saved = re.search(r"\s(?:-\w*O|--remote-name|-\w*o|--output)(?:\s+(\S+))?", text) if words[0] == "curl" else None
    return saved is None or saved[1] == "/dev/null" or bool(re.search(r"\s(?:-w|--write-out)\b", text))


def read_shell(
    command: str, output: str = "", exit_code: int | None = None, *, cwd: str = "", root: str = ""
) -> ShellFacts:
    """Work out what a command read, wrote and tested."""
    facts = ShellFacts()
    cwd = cwd or root
    heredocs: list[str] = []

    def _doc(m: re.Match[str]) -> str:
        heredocs.append(m[4])
        return f" <<HEREDOC{len(heredocs) - 1} {m[3]}\n"

    parsed = _split(HEREDOC_RE.sub(_doc, command + "\n").strip())
    if parsed is None:
        facts.understood = False
        facts.clean = re.sub(r"\s+", " ", command).strip()
        return facts
    segments = _segments(parsed[0])
    cleaned: list[str] = []
    tests_at: list[int] = []
    own = runs_code = False
    for i, (op, raw_words) in enumerate(segments):
        words, doc = _redirects(raw_words, facts, cwd, root, heredocs)
        words = _strip_wrappers(words)
        if not words:
            continue
        text = " ".join(words)
        facts.segments.append(text)
        name = words[0]
        there = words[2] if len(words) > 3 and name in ("git", "make") and words[1] == "-C" else "."
        facts.ran_in.append(relative(there, cwd, root))
        piped_filter = op in ("|", "|&") and name in _READERS | _SCANNERS | {"tee", "cat"}
        if name == "cd" and op not in ("|", "|&"):
            if len(words) > 1:
                cwd = posixpath.normpath(posixpath.join(cwd or ".", words[1]))
                if relative(cwd, cwd, root) != ".":
                    cleaned.append(f"{op} cd {relative(cwd, cwd, root)}")
            continue
        if not piped_filter:
            kept = [w for w in words if w not in _QUIET_FLAGS]
            cleaned.append(f"{op} {' '.join(kept)}")
        run = " ".join(_inside(words)) if _IN_CONTAINER.match(name) else text
        if _TEST_PROGRAMS.match(run) and not (
            _NOT_A_RUN.search(run) and not re.search(r"pytest.* -n ", run)
        ):
            facts.ran_tests = True
            tests_at.append(i)
        elif _is_own_test(words) and not _NOT_A_RUN.search(text):
            own = True
        runs_code = runs_code or name in _RUNS_CODE | _REQUESTS or name.startswith("./") or name.endswith(".sh")
        into = segments[i + 1] if i + 1 < len(segments) and segments[i + 1][0] == "|" else ("", [""])
        if _is_request(words, text) and into[1][0] not in {"bash", "sh", "sudo", "tar"}:
            facts.sent_requests = True
        if name in _RUNS_CODE and _CODE_REQUEST.search(f"{text} {doc or ''}") or re.search(r"\$\(\s*curl\s", text):
            facts.sent_requests = True
        if _INSTALLS.match(text):
            facts.installs.append(text)
        _effects(words, facts, cwd, root, piped=op in ("|", "|&"))
        if doc is not None and name in {"python", "python3", "bash", "sh", "node", "ruby", "perl"}:
            facts.understood = False
    facts.clean = re.sub(r"^\s*(?:&&|;|\|\|)?\s*", "", " ".join(cleaned)).strip() or " ".join(
        re.sub(r"\s+", " ", command).split()
    )
    if facts.ran_tests:
        after = segments[tests_at[-1] + 1:]
        # `;` and `|` replace the test's exit code with the next command's; `&&` keeps a failure.
        reliable = all(op == "&&" for op, _ in after)
        facts.test_result = test_result(output, exit_code, reliable)
    else:
        plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
        marks = len(_MARKS.findall(plain)) >= 3 and _ABOUT_TESTS.search(plain)
        tally = _TALLY.search(plain) and re.search(r"(?i)pass|succe", plain)  # "6 files failed: 403" of an upload is no test
        if own or (runs_code and (tally or marks)):
            facts.ran_tests = facts.own_tests = True
            facts.test_result = _own_result(plain)
    for name_ in ("reads", "writes", "deletes"):
        setattr(facts, name_, [p for p in dict.fromkeys(getattr(facts, name_)) if not _NO_FILE.match(p)])
    facts.moves = [m for m in facts.moves if not any(_NO_FILE.match(p) for p in m)]
    return facts


_CD = re.compile(r"""\s*(?:\(\s*)?cd\s+(?:--\s+)?("[^"\n]*"|'[^'\n]*'|(?:\\.|[^\s;&|\\'"])+)[ \t]*(?:&&|;|\n)\s*(?=\S)""")


def without_cd(command: str) -> tuple[str, str]:
    """(folder, the command itself) for `cd folder && command`. Agents begin most commands that way, and it says nothing about what was run."""
    folder = ""
    while m := _CD.match(command):
        folder, command = posixpath.join(folder, m[1].strip("'\"")), command[m.end():]
    return folder, command


def as_run(command: str) -> str:
    """The command first, then where it ran, so that a cut never hides what was run."""
    folder, rest = without_cd(command)
    return f"{rest.strip()}  [in {folder}]" if folder else command


def _redirects(
    words: list[str], facts: ShellFacts, cwd: str, root: str, heredocs: list[str]
) -> tuple[list[str], str | None]:
    out: list[str] = []
    doc: str | None = None
    target: str | None = None
    i = 0
    while i < len(words):
        w = words[i]
        if w in ("(", ")", "{", "}"):
            i += 1
            continue
        if set(w) <= set("<>&|") and w and ("<" in w or ">" in w):
            nxt = words[i + 1] if i + 1 < len(words) else ""
            if out and re.fullmatch(r"[012]", out[-1]):
                out.pop()  # the 2 of `2>`
            if w == "<<" and nxt.startswith("HEREDOC"):
                doc = heredocs[int(nxt[7:])]
            elif w in (">", ">>", "&>", "&>>", ">|") and nxt and not nxt.startswith(("/dev/", "&")):
                if _looks_like_path(nxt):
                    target = relative(nxt, cwd, root)
                    facts.writes.append(target)
                else:
                    facts.understood = False
            elif w == "<" and nxt and _looks_like_path(nxt):
                facts.reads.append(relative(nxt, cwd, root))
            i += 2
            continue
        out.append(w)
        i += 1
    if target and doc is not None and out and out[0] in ("cat", "tee"):
        facts.written_text[target] = doc
    return out, doc


def _effects(words: list[str], facts: ShellFacts, cwd: str, root: str, *, piped: bool) -> None:
    name, args = words[0], words[1:]

    def rel(items: list[str]) -> list[str]:
        good = [relative(w, cwd, root) for w in items if _looks_like_path(w)]
        if len(good) != len(items):
            facts.understood = False
        return good

    if name in _READERS:
        files = rel(_files(args, "nc" if name in ("head", "tail") else ""))
        if not piped and name in ("cat", "head", "tail", "less", "more", "nl", "bat"):
            part = "" if name in ("cat", "less", "more", "nl", "bat") else " ".join([name, *[a for a in args if a not in files]][:4])
            for f in files:
                facts.reads.append(f)
                facts.read_parts[f] = part
    elif name in ("sed", "gsed"):
        rest = _files(args, "e")
        has_e = any(a == "-e" for a in args)
        files = rel(rest if has_e else rest[1:])
        if any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in args):
            facts.writes += files
        elif not piped:
            facts.reads += files
            for f in files:
                facts.read_parts[f] = rest[0] if rest and not has_e else "sed"
    elif name in _SCANNERS or name in _NO_FILES:
        if name == "find" and any(a in ("-delete", "-exec") for a in args):
            facts.understood = False
        if name == "xargs":
            facts.understood = False
    elif name == "tee":
        facts.writes += rel(_files(args))
    elif name in ("rm", "rmdir", "unlink"):
        facts.deletes += rel(_files(args))
    elif name == "touch":
        facts.writes += rel(_files(args, "drt"))
    elif name == "mv" or (name == "git" and args[:1] == ["mv"]):
        files = rel(_files(args if name == "mv" else args[1:]))
        if len(files) == 2:
            facts.moves.append((files[0], files[1]))
        else:
            facts.understood = False
    elif name == "cp":
        files = rel(_files(args))
        if len(files) == 2:
            facts.writes.append(files[1])
        else:
            facts.understood = False
    elif name == "git":
        sub = args[0] if args else ""
        if sub in ("checkout", "restore", "reset", "apply", "stash", "revert", "merge", "rebase", "pull",
                   "cherry-pick", "clean", "switch", "am"):
            facts.understood = False  # changes files, but the text doesn't say which
    elif name == "patch":
        facts.understood = False
    elif name in ("python", "python3", "node", "ruby", "perl", "bash", "sh", "zsh", "eval"):
        if name in ("bash", "sh", "zsh") and "-c" in args[:2] or name in ("eval",):
            facts.understood = False
        elif any(a in ("-c", "-e", "-") for a in args[:2]):
            code = " ".join(args)
            if re.search(r"write|open\([^)]*['\"][wax]|unlink|remove|rename|system|subprocess|replace\(", code):
                facts.understood = False


def same_error(first: str, second: str) -> bool:
    """Whether two failures of one command look like the same failure."""
    def _sig(text: str) -> str:
        text = re.sub(r"\x1b\[[0-9;]*m", "", text)
        text = re.sub(r"0x[0-9a-fA-F]+|\b\d+(?:\.\d+)?(?:s|ms)?\b|/tmp/\S+", "#", text)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        key = [ln for ln in lines if re.search(r"(?i)error|fail|not found|denied|no such|\*\*\*|exception", ln)]
        return "\n".join((key or lines)[-6:])
    return _sig(first) == _sig(second)

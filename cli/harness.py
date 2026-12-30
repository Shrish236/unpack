"""The questions of the first install: which agentic harness, and which AI models. `python -m cli.harness` asks them before anything is installed."""

from __future__ import annotations

import sys
from typing import TextIO

from . import paths
from .kiro.program import offered_models

HARNESSES = {"kiro": "Kiro", "claude-code": "Claude Code  (in progress)", "other": "Another one  (planned)"}
NOT_YET = {
    "claude-code": "Support for Claude Code is still in progress, so you can't use Unpack with it yet.",
    "other": "Unpack works only with Kiro for now. Support for more harnesses is planned.",
}
STOPPED = 3  # the exit code that tells the install scripts to stop


def first_questions(named: str | None = None, *, local: bool = False) -> bool:
    """Whether the install can go on. Asks only the first time, only in a terminal, and nothing if the harness was `named`."""
    if named is None and paths.load_config().get("harness"):
        return True
    with_terminal = _terminal() if named is None else None
    picked = named or "kiro"
    if with_terminal:
        with with_terminal as terminal:
            keys = list(HARNESSES)
            picked = keys[_choose(terminal, "Which agentic harness do you use?", [HARNESSES[k] for k in keys]) or 0]
            if picked not in NOT_YET:
                _ask_models(terminal, local)
    if picked in NOT_YET:
        print(f"\n{NOT_YET[picked]}\nUnpack was not installed. Please come back later: https://github.com/unpack-labs/unpack/blob/main/docs/harnesses.md")
        return False
    paths.save_config(harness=picked)
    return True


def _terminal() -> TextIO | None:
    """The person's keyboard, also when the installer itself came through a pipe."""
    if not sys.stdout.isatty():
        return None
    try:
        return open("/dev/tty", encoding="utf-8")
    except OSError:
        return None


def _ask_models(terminal: TextIO, local: bool) -> None:
    offered = offered_models()
    if not offered:
        print("\nUnpack uses the default AI model of Kiro. Once you are signed in to Kiro, `unpack model` shows the others.")
        return
    names = list(offered)
    lines = [f"{n:<22} {offered[n]:g}x credits" if offered[n] is not None else n for n in names]
    print("\nUnpack asks an AI model through your Kiro sign-in. A higher price uses up your credits sooner.")
    if (n := _choose(terminal, "Which model should review your sessions?", lines, "the default of Kiro")) is not None:
        paths.save_config(analysis_model=names[n])
    if local and (n := _choose(terminal, "Which model should write the suggested fixes? The list is the same.", lines, "the default of Kiro", show=False)) is not None:
        paths.save_config(suggestion_model=names[n])
    print("\nYou can change this at any time: unpack model")


def _choose(terminal: TextIO, question: str, options: list[str], default: str = "", show: bool = True) -> int | None:
    """The place of the chosen option, or None for the default. After three answers that fit nothing it takes the default too."""
    print(f"\n{question}")
    if show:
        for n, text in enumerate(options, 1):
            print(f"  {n}  {text}")
    for _ in range(3):
        print(f"Type a number from 1 to {len(options)}. Enter takes {default or options[0]}: ", end="", flush=True)
        typed = terminal.readline().strip().lower()
        if not typed:
            break
        if typed.isdecimal() and 1 <= int(typed) <= len(options):
            return int(typed) - 1
        if typed in (names := [o.split("  ")[0].lower() for o in options]):
            return names.index(typed)
        print("That is not in the list.")
    return None


def named_in(args: list[str]) -> str | None:
    """The value of `--harness`, among options that are meant for others."""
    for n, arg in enumerate(args):
        if arg == "--harness":
            return "".join(args[n + 1:n + 2])
        if arg.startswith("--harness="):
            return arg.partition("=")[2]
    return None


if __name__ == "__main__":
    name = named_in(sys.argv[1:])
    if name is not None and name not in HARNESSES:
        print(f"Unpack: --harness needs one of these: {', '.join(HARNESSES)}", file=sys.stderr)
        sys.exit(STOPPED)
    sys.exit(0 if first_questions(name, local="--this-computer" in sys.argv) else STOPPED)

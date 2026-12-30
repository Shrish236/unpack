"""Stands in for kiro-cli: answers with the stored answers, in the form in which the real program prints them."""

import json
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests import replay


def say(kind: str, **data: object) -> None:
    print(json.dumps({"type": kind, "sessionId": SESSION, "data": data}))


SESSION = f"sess_{uuid.uuid4()}"
with open(os.environ["FAKE_KIRO_LOG"], "a", encoding="utf-8") as log:
    if "--delete-session" in sys.argv:
        log.write("delete\n")
        sys.exit()
    prompt = sys.stdin.read()
    say("runStarted", model=sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "auto")
    try:
        text = replay.answer(prompt, [replay.load(n) for n in replay.names()] + [json.loads((replay.MOCKS / "repository.json").read_text())])
        log.write(replay.kind_of(prompt) + "\n")
        say("metering", meteringUsage=[{"value": 0.01, "unit": "credit"}])
        say("runFinished", finalText=text)
    except replay.NoAnswer as exc:
        log.write(f"NO ANSWER: {exc}\n")
        say("runError", message=str(exc))

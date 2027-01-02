"""The common format for usage, limits and harness names holds every harness, and never mixes units."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from unpack_core.schema import Cost, Finding, SessionSummary
from unpack_core.usage import (
    AccountAllowance,
    Amount,
    HarnessDescription,
    MixedUnits,
    Usage,
    usage_of_cost,
    usage_of_credits,
)

ROOT = Path(__file__).parent.parent
EXAMPLES = [json.loads(block) for block in re.findall(r"^```json\n(.*?)^```", (ROOT / "unpack_core/usage.md").read_text(), re.MULTILINE | re.DOTALL)]


def _credits(n: float | None, basis: str = "exact") -> Amount:
    return Amount(unit="credits", amount=n, basis=basis if n is not None else "unknown")


def test_each_harness_has_a_full_example_that_fits_the_format() -> None:
    assert [e["harness"]["id"] for e in EXAMPLES] == ["kiro", "claude-code", "parrot"]
    for example in EXAMPLES:
        harness = HarnessDescription.model_validate(example["harness"])
        usage = Usage.model_validate(example["usage"])
        assert usage.of(harness.unit.id) is not None, "usage is in the unit that the harness declares"
        allowances = [AccountAllowance.model_validate(a) for a in example["allowances"]]
        assert bool(allowances) == ("pause_at_percent" in harness.limits)
        assert (usage + usage).of(harness.unit.id).unit == harness.unit.id
        assert Usage.model_validate_json(usage.model_dump_json()) == usage


def test_adding_two_different_units_is_refused() -> None:
    tokens = Amount.of_tokens(input=1, output=2, cached=3)
    for a, b in ((_credits(1), tokens), (tokens, _credits(1)), (_credits(None), Amount(unit="seeds", amount=2))):
        with pytest.raises(MixedUnits):
            _ = a + b


def test_totals_keep_each_unit_on_its_own() -> None:
    kiro = Usage(amounts=(_credits(1.5),))
    claude = Usage(amounts=(Amount.of_tokens(input=10, output=5, cached=100),))
    total = sum([kiro, claude, kiro], Usage())
    assert [(a.unit, a.amount) for a in total.amounts] == [("credits", 3.0), ("tokens", 115)]


def test_cached_tokens_stay_apart_in_a_sum() -> None:
    total = Amount.of_tokens(input=10, output=5, cached=100) + Amount.of_tokens(input=1, output=2, cached=3)
    assert (total.amount, total.input, total.output, total.cached) == (121, 11, 7, 103)


def test_an_unknown_figure_makes_the_sum_unknown_not_smaller() -> None:
    total = _credits(2) + _credits(None)
    assert (total.amount, total.basis) == (None, "unknown")
    part = Amount.of_tokens(input=10, output=None, cached=0)
    assert (part.amount, part.basis) == (None, "unknown")
    total = part + Amount.of_tokens(input=1, output=2, cached=3)
    assert (total.amount, total.input, total.output, total.cached) == (None, 11, None, 3)


@pytest.mark.parametrize(("one", "other", "both"), [
    ("exact", "exact", "exact"), ("exact", "at_most", "at_most"), ("at_most", "estimate", "estimate"), ("estimate", "unknown", "unknown"),
])
def test_a_sum_is_only_as_certain_as_its_least_certain_part(one: str, other: str, both: str) -> None:
    assert (_credits(1, one) + _credits(2, other)).basis == both


@pytest.mark.parametrize("wrong", [
    {"unit": "credits", "amount": -1},
    {"unit": "credits", "amount": float("inf")},
    {"unit": "credits", "amount": 1, "cached": 1},
    {"unit": "credits", "basis": "exact"},
    {"unit": "percent", "amount": 31},
    {"unit": "tokens", "amount": 1.5},
    {"unit": "tokens", "amount": 7, "input": 1, "output": 2, "cached": 3},
    {"unit": "tokens", "amount": 2, "input": 3},
    {"unit": "tokens", "input": 1, "output": 2, "cached": 3},
])
def test_a_figure_that_can_not_be_right_is_refused(wrong: dict) -> None:
    with pytest.raises(ValidationError):
        Amount.model_validate(wrong)


def test_a_unit_is_listed_once() -> None:
    with pytest.raises(ValidationError):
        Usage(amounts=(_credits(1), _credits(2)))


def test_the_share_of_a_plan_says_that_it_counts_the_whole_account() -> None:
    reading = {"window": "5 hours", "read_at": "2027-01-04T10:12:00Z"}
    assert AccountAllowance(**reading, percent_used=31).text() == "Account limit (5 hours): 31% used by all use of your account, not only by Unpack"
    assert "unknown share" in AccountAllowance(**reading).text()
    with pytest.raises(ValidationError):
        AccountAllowance(window="week", read_at="2027-01-04T10:12:00")  # no time zone: the reset can't be compared


def test_sessions_and_findings_stored_in_the_old_format_are_still_read() -> None:
    """The stored results of the made-up sessions are in the format with `credits`."""
    findings, sessions = [], []
    for path in sorted((ROOT / "tests/mocks/expected").glob("*.json")):
        stored = json.loads(path.read_text())
        findings += [Finding.model_validate(f) for f in stored["findings"]]
        sessions.append(SessionSummary.model_validate(stored["summary"]))
    assert any(f.cost.credits is not None for f in findings) and any(s.credits is not None for s in sessions)
    for finding in findings:
        assert usage_of_cost(finding.cost).of("credits").amount == finding.cost.credits
    for session in sessions:
        assert usage_of_credits(session.credits).of("credits").amount == session.credits


@pytest.mark.parametrize(("old", "now"), [("upper_limit", "at_most"), ("after_first_failure", "exact"), ("unknown", "unknown")])
def test_an_old_cost_keeps_what_its_figure_meant(old: str, now: str) -> None:
    assert usage_of_cost(Cost(credits=0.4, basis=old)).amounts == (Amount(unit="credits", amount=0.4, basis=now),)


def test_an_old_cost_without_a_figure_is_unknown_not_free() -> None:
    assert usage_of_cost(Cost()) == usage_of_credits(None) == Usage(amounts=(Amount(unit="credits"),))
    assert usage_of_credits(0).of("credits").amount == 0, "nothing spent is a figure"

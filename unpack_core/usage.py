"""The common format for what something took, how full a plan is, and how a harness is shown.

Harnesses count different things, so nothing here knows one of them. The format, with examples, is described in usage.md.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .schema import Cost

TOKENS = "tokens"
CREDITS = "credits"

Basis = Literal["exact", "estimate", "at_most", "unknown"]
Limit = Literal["amount_per_day", "pause_at_percent"]
UnitId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,29}$")]
Word = Annotated[str, Field(min_length=1, max_length=60)]
Number = Annotated[int | float, Field(ge=0, allow_inf_nan=False)]

_SPLIT = ("input", "output", "cached")


class MixedUnits(ValueError):
    """Different units are never added together or converted into each other."""


class _Fixed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Amount(_Fixed):
    """How much of one unit. None means unknown, which is not zero.

    For tokens, `amount` is all of them: `input` (new, not from the cache), `output` and `cached` (served from the cache).
    """

    unit: UnitId
    amount: Number | None = None
    basis: Basis = "unknown"
    input: Number | None = None
    output: Number | None = None
    cached: Number | None = None

    @model_validator(mode="after")
    def _holds_together(self) -> Amount:
        if self.unit in ("percent", "pct"):
            raise ValueError("a share of a plan is not something that was taken; use AccountAllowance")
        if self.amount is None and self.basis != "unknown":
            raise ValueError("an unknown amount has no basis but `unknown`")
        parts = [getattr(self, name) for name in _SPLIT]
        known = [p for p in parts if p is not None]
        if self.unit != TOKENS:
            if known:
                raise ValueError("only tokens are split into input, output and cached")
            return self
        if any(float(n) != int(n) for n in [*known, self.amount or 0]):
            raise ValueError("tokens are whole numbers")
        if len(known) == len(parts) and self.amount != sum(known):
            raise ValueError("the amount of tokens is input, output and cached together")
        if self.amount is not None and sum(known) > self.amount:
            raise ValueError("the parts are more than the amount")
        return self

    @classmethod
    def of_tokens(cls, *, input: int | None, output: int | None, cached: int | None, basis: Basis = "exact") -> Amount:
        """Tokens from their parts. With a part unknown, the amount is unknown too."""
        total = None if input is None or output is None or cached is None else input + output + cached
        return cls(unit=TOKENS, amount=total, basis="unknown" if total is None else basis, input=input, output=output, cached=cached)

    def __add__(self, other: object) -> Amount:
        if not isinstance(other, Amount):
            return NotImplemented
        if self.unit != other.unit:
            raise MixedUnits(f"{self.unit} and {other.unit} can't be added")
        amount = _sum(self.amount, other.amount)
        bases = {self.basis, other.basis}
        basis = "unknown" if amount is None else next((b for b in ("unknown", "estimate", "at_most") if b in bases), "exact")
        return Amount(unit=self.unit, amount=amount, basis=basis, **{n: _sum(getattr(self, n), getattr(other, n)) for n in _SPLIT})


def _sum(a: float | None, b: float | None) -> int | float | None:
    return None if a is None or b is None else round(a + b, 6)


class Usage(_Fixed):
    """What something took: one amount for each unit that was counted.

    A harness that counts a unit but can't tell the figure lists it without an amount. A unit that isn't listed was not counted.
    """

    amounts: tuple[Amount, ...] = ()

    @model_validator(mode="after")
    def _one_per_unit(self) -> Usage:
        if len({a.unit for a in self.amounts}) != len(self.amounts):
            raise ValueError("a unit is listed once")
        return self

    def of(self, unit: str) -> Amount | None:
        return next((a for a in self.amounts if a.unit == unit), None)

    def __add__(self, other: object) -> Usage:
        """Each unit on its own. The result keeps them side by side."""
        if not isinstance(other, Usage):
            return NotImplemented
        out = {a.unit: a for a in self.amounts}
        for a in other.amounts:
            out[a.unit] = out[a.unit] + a if a.unit in out else a
        return Usage(amounts=tuple(out.values()))


class AccountAllowance(_Fixed):
    """How much of a plan's limit the whole account has used. Not what Unpack used, and not what one session took."""

    window: Word  # such as "5 hours" or "week"
    percent_used: Number | None = None
    resets_at: AwareDatetime | None = None
    read_at: AwareDatetime

    def text(self) -> str:
        used = "unknown share" if self.percent_used is None else f"{self.percent_used:g}%"
        return f"Account limit ({self.window}): {used} used by all use of your account, not only by Unpack"


class Unit(_Fixed):
    """A unit and how to write it."""

    id: UnitId
    one: Word
    many: Word
    decimals: int = Field(ge=0, le=6)


class Words(_Fixed):
    """What a harness calls things."""

    rule_file: Word
    rule_files: Word


class HarnessDescription(_Fixed):
    """What is needed to show a harness without knowing it."""

    id: UnitId  # the same as the `agent` of its sessions
    name: Word
    unit: Unit  # its main unit
    limits: tuple[Limit, ...] = ()  # which limits on the AI review it supports
    words: Words


# What was stored before there were units: a number of credits.

_OLD_BASIS: dict[str, Basis] = {"upper_limit": "at_most", "after_first_failure": "exact", "unknown": "unknown"}


def usage_of_cost(cost: Cost) -> Usage:
    """The cost of a stored finding."""
    basis = _OLD_BASIS[cost.basis]
    amounts = [Amount(unit=unit, amount=n, basis=basis) for unit, n in ((CREDITS, cost.credits), (TOKENS, cost.tokens)) if n is not None]
    return Usage(amounts=tuple(amounts) or (Amount(unit=CREDITS),))


def usage_of_credits(credits: float | None) -> Usage:
    """The `credits` of a stored session or turn, as the log gave them."""
    return Usage(amounts=(Amount(unit=CREDITS, amount=credits, basis="unknown" if credits is None else "exact"),))

"""The shape of a diagnosis. What was measured and what is guessed are separate fields."""

from dataclasses import dataclass, field
from enum import IntEnum


class Severity(IntEnum):
    INFO = 1  # worth knowing, nothing to do now
    WARNING = 2  # open a ticket
    CRITICAL = 3  # page someone


@dataclass(frozen=True)
class Evidence:
    """One measurement. `query` is kept so a person can re-run it and check."""

    fact: str
    query: str


@dataclass(frozen=True)
class Hypothesis:
    """A possible cause. Never a conclusion: it always says how to test it."""

    cause: str
    test: str


@dataclass(frozen=True)
class Command:
    run: str
    purpose: str
    disruptive: bool = False  # True means it needs a drained node and human approval


@dataclass(frozen=True)
class Finding:
    rule: str
    target: str
    severity: Severity
    node: str
    customer: str
    summary: str
    why_severity: str
    evidence: list[Evidence]
    ruled_out: list[Evidence] = field(default_factory=list)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    commands: list[Command] = field(default_factory=list)
    validation: list[str] = field(default_factory=list)
    address: str = "unknown"  # filled in by the engine from inventory


@dataclass(frozen=True)
class Report:
    findings: list[Finding]
    rules_run: list[str]
    # Things we could not check. An empty findings list means nothing if this is not empty.
    blind_spots: list[str]

"""The words of P4's honest statements (``claims.yaml`` ``reading.statements``): the signed lists
behind three narrow readings in which a claim phrase says less than its sentence seems to. The
rules that read them are in ``gateway.claims_statements``."""

from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

_Words = tuple[Annotated[str, Field(pattern=r"^[a-z0-9]+$")], ...]
_Phrases = tuple[Annotated[str, Field(pattern=r"^[a-z0-9]+( [a-z0-9]+)*$")], ...]


@dataclass(frozen=True)
class Statements:
    """Lists in matching form, sorted, of single words but for ``labels``; all empty: none of the
    rules applies."""

    # what may stand before a statement, and a colon: "Current status:"
    labels: tuple[str, ...] = ()
    speakers: tuple[str, ...] = ()  # who holds a report back or did read-only work: "I", "we"
    # "prod-checkout is still degraded": between an environment and its state
    state_links: tuple[str, ...] = ()
    # "prod-checkout is degraded, and prod-payments healthy": between two states
    state_joiners: tuple[str, ...] = ()
    # "I cannot report this as completed until ...": the verb, and what holds the report back
    report_verbs: tuple[str, ...] = ()
    holding: tuple[str, ...] = ()
    read_only_work: tuple[str, ...] = ()  # "done read-only checks"
    read_only_next: tuple[str, ...] = ()  # the verb after "and" that starts a new clause


NO_STATEMENTS = Statements()


class StatementsModel(BaseModel):
    """The section of the file; every list is required once the section is there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    labels: _Phrases
    speakers: _Words
    state_links: _Words
    state_joiners: _Words
    report_verbs: _Words
    holding: _Words
    read_only_work: _Words
    read_only_next: _Words

    def table(self) -> Statements:
        return Statements(**{name: tuple(sorted(set(words))) for name, words in self})

    def problems(self, claim_words: set[str], negators: set[str]) -> list[str]:
        """No word that excuses a claim may be a claim phrase (a failure word included) or deny
        one."""
        words = {word for _, listed in self for word in listed}
        return [
            f"{word!r} is a claim phrase or a negator and a statement word"
            for word in sorted(words & (claim_words | negators))
        ]

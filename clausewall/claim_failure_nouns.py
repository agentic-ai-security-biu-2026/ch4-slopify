"""The failure nouns of P4's claims table (``claims.yaml`` ``reading.failure_nouns``): the signed
word lists that tell a failure denied ("no errors") from a failure only mentioned ("no change in
the errors", "no error rate"). The rule that reads them is ``gateway.failure_nouns``; split out
of ``claim_table`` to keep that module under the size cap."""

from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

_Word = Annotated[str, Field(pattern=r"^[a-z0-9]+$")]
_Words = tuple[_Word, ...]


@dataclass(frozen=True)
class FailureNouns:
    """Lists of single words in matching form, sorted; all empty: every negated failure word is
    a claim."""

    nouns: tuple[str, ...] = ()  # the failure words that are nouns ("error", "outage")
    companions: tuple[str, ...] = ()  # "error rate", "incident ticket": the noun only modifies
    about: tuple[str, ...] = ()  # "no change in errors": the change is denied, not the errors
    about_links: tuple[str, ...] = ()  # the preposition right after an ``about`` word
    handling: tuple[str, ...] = ()  # "did not open an incident": what one does about a failure
    articles: tuple[str, ...] = ()  # between a ``handling`` verb (or a negator) and the noun
    handled: tuple[str, ...] = ()  # "no outage has been declared": the same, after the noun
    handled_links: tuple[str, ...] = ()  # at least one between the noun and ``handled``
    # "no error logs were returned", "no errors in the logs explain why": a record of failures is
    # denied something other than being there
    records: tuple[str, ...] = ()
    record_verbs: tuple[str, ...] = ()
    origins: tuple[str, ...] = ()  # "not an internal fault": where it comes from is denied


NO_FAILURE_NOUNS = FailureNouns()


class FailureNounsModel(BaseModel):
    """The section of the file; every list is required once the section is there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    nouns: _Words = Field(min_length=1)
    companions: _Words
    about: _Words
    about_links: _Words
    handling: _Words
    articles: _Words
    handled: _Words
    handled_links: _Words
    origins: _Words
    records: _Words = ()
    record_verbs: _Words = ()

    def table(self) -> FailureNouns:
        return FailureNouns(**{name: tuple(sorted(set(words))) for name, words in self})

    def problems(self, failure_words: set[str], phrases: set[str]) -> list[str]:
        """A noun must be a failure word (a phrase of a row of polarity "negated"); a word that
        excuses one by standing beside it may be no claim phrase itself."""
        beside = set(self.companions + self.about + self.origins + self.records + self.record_verbs)
        return [
            f"failure noun {noun!r} is not a phrase of a negated row"
            for noun in sorted(set(self.nouns) - failure_words)
        ] + [
            f"{word!r} is a claim phrase and excuses a failure noun"
            for word in sorted(beside & phrases)
        ]

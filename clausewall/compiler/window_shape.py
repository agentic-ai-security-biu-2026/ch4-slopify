"""The window: "during <calendar>, no <who> may <action> on <tiers>" (or "during" at the end).

A rule holds during all the windows of a calendar, and only them. One window named by its id
("the black friday freeze") and a window with more around it ("the freeze and the week after")
are asked about.
"""

import re
from collections.abc import Mapping

from clausewall.compiler.ambiguity import QuestionList
from clausewall.compiler.ir import Calendar
from clausewall.compiler.lexicon import Lexicon
from clausewall.compiler.prohibition_shape import ProhibitionShape
from clausewall.compiler.slots import Slots, merge

# "During the freeze and the week after, no agent may ...": a window plus a period of its own
_WINDOW_MORE = re.compile(r"(?P<more>(?:and|or|plus|through|until|to) .+?) , (?P<core>.+)")
_MORE_THAN_WINDOW = (
    "'{more}' stretches the calendar's windows, but a window rule holds during exactly the "
    "windows the calendar file lists, and anything around them is never worked out. Add the "
    "extra period to the calendar file as a window of its own, or drop those words: 'During "
    "<calendar>, no <who> may <action> on <tiers>.'"
)


class WindowShape(ProhibitionShape):
    def _window(self, text: str) -> Slots:
        match = re.fullmatch(r"during (?P<cal>.+?) , (?P<core>.+)", text) or re.fullmatch(
            r"(?P<core>.+?) during (?P<cal>.+)", text
        )
        if match is None:
            self.q.ask("sentence", "Write the window as 'During <calendar>, no <who> may ...'.")
            return {}
        cal = self.slots.lookup("calendar", "calendars", match["cal"], "a calendar the gateway has")
        if more := _WINDOW_MORE.fullmatch(match["core"]):
            self.q.ask("calendar", _MORE_THAN_WINDOW.format(more=more["more"]), hint=())
            return merge(self.prohibition(more["core"], "during"), cal)
        return merge(self.prohibition(match["core"], "during"), cal)


def named_window(
    text: str, lexicon: Lexicon, calendars: Mapping[str, Calendar], questions: QuestionList
) -> None:
    """'the black friday freeze': one dated window of a calendar, named by its id. A rule is
    limited to every window of a calendar, never one of them, so it is asked about (with the
    calendar that holds it), and never read as a recurring 'friday'."""
    names: dict[str, str] = {}
    for phrase, name in lexicon.tables["calendars"].items():  # the fullest name of each
        names[name] = max(names.get(name, ""), f"the {phrase}", key=len)
    for name, calendar in calendars.items():
        ids = [window.id for window in calendar.windows]
        for window in ids:
            words = " ".join(w for w in window.lower().split("-") if not w.isdigit())
            if _calendar_word(words, name, lexicon):
                continue  # 'close-2026-12' of the calendar 'close': the words name the calendar
            if words and re.search(rf"(?:^| ){re.escape(words)}(?= |$)", text):
                said = names.get(name, name)
                questions.ask(
                    "calendar",
                    f"'{words}' names one window ({window}) of the calendar '{name}', but a rule "
                    f"is limited to all the windows of a calendar, never to one of them. Write "
                    f"'During {said}, no <who> may ...' (its windows: {', '.join(ids)}), or put "
                    "this window in a calendar file of its own and name that.",
                    hint=(),
                )
                return


def _calendar_word(words: str, calendar: str, lexicon: Lexicon) -> bool:
    """Do a window id's words only repeat its own calendar's name ("close" in "close-2026-12" of
    the calendar 'close')? Then a sentence naming them names the calendar, which is read as
    the calendar, never as that one window. The same words naming another calendar are not
    skipped here: they are asked about, as any window name is."""
    said = lexicon.tables["calendars"].get(lexicon.norm(words))
    return said == calendar or (said is None and lexicon.norm(words) == lexicon.norm(calendar))

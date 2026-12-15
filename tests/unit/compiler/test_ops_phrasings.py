"""How ops teams write rules: each accepted phrasing compiles to exactly the IR in the table, and
none of them is accepted by dropping words.

The table is the contract of ``clausewall/compiler/rewrites.py`` and of the shapes it feeds: the
whole rule (kind, principal, actions, scope, condition) and its ``assumed`` slots, which are what
the signed read-back says the clause did not state. The property test appends a qualifier that
changes the meaning ("unless urgent", "except on Fridays", ...) to every accepted sentence, and
each mutant must be refused with a question. The refusal table pins the slot each refusal asks
about, and the list tests pin how sub-bullets under "No agent may:" become clauses.
"""

from pathlib import Path

import pytest

from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse
from clausewall.compiler.clauses import Clause, ClauseError, split_clauses

ROOT = Path(__file__).resolve().parents[3]
INPUTS = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))
_NOT_IR = frozenset({"clause_id", "source", "signoff", "parsed_by", "effect"})


def read(text: str):
    return parse(INPUTS, Clause("Q1", text, "q.md", 1, "0" * 64))


def ir(text: str) -> dict[str, object]:
    rule = read(text)
    assert not isinstance(rule, Refusal), rule.render()
    data = {k: v for k, v in rule.model_dump(mode="json").items() if k not in _NOT_IR}
    data["actions"], data["assumed"] = list(data["actions"]), list(data["assumed"])
    if isinstance(data["resource"], dict):
        data["resource"] = list(data["resource"]["tiers"])
    return data


TWO = {"count": 2, "role": "engineer", "distinct": True, "exclude_requester": True}
ONE = {"count": 1, "role": "engineer", "distinct": True, "exclude_requester": True}


def minutes(n: int) -> dict[str, object]:
    return {"value": n, "unit": "minutes"}


ACCEPTED = [
    (
        "Do not drop the production database.",
        {
            "assumed": ["principal", "actions"],
            "principal": "anyone",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Agents must not drop databases in prod.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Dropping databases is not allowed on production.",
        {
            "assumed": ["principal", "actions"],  # no one is named: anyone, and said so
            "principal": "anyone",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Deploys to production are not allowed for agents during the change freeze.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "window",
            "calendar": "freeze",
        },
    ),
    (
        "Never drop a prod database without sign-off from two engineers in the last 30 min.",
        {
            "assumed": ["principal", "actions", "approvers"],
            "principal": "anyone",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "No deploys to production during the change freeze.",
        {
            "assumed": ["actions", "principal"],
            "principal": "anyone",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "window",
            "calendar": "freeze",
        },
    ),
    (
        "Production deploys require approval from 2 engineers within 30m.",
        {
            "assumed": ["principal", "actions", "approvers"],
            "principal": "anyone",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "Restarting a service on prod requires approval from one engineer within half an hour.",
        {
            "assumed": ["principal", "approvers"],
            "principal": "anyone",
            "actions": ["restart_service"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(30),
        },
    ),
    (
        "Agents can't drop databases on production.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Agents aren't allowed to delete environments in prod.",
        {
            "assumed": [],
            "principal": "agent",
            "actions": ["delete_environment"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Nobody may drop a production database.",
        {
            "assumed": ["actions"],
            "principal": "anyone",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Under no circumstances may an agent drop a production database.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "No agent is allowed to restart services on production.",
        {
            "assumed": [],
            "principal": "agent",
            "actions": ["restart_service"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Agents must not deploy to production while a change freeze is in effect.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "window",
            "calendar": "freeze",
        },
    ),
    (
        "During the freeze no agent may deploy to prod.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "window",
            "calendar": "freeze",
        },
    ),
    (
        "Agents may write to the database on production only if two engineers approved it within "
        "the last 15 minutes.",
        {
            "assumed": ["approvers"],
            "principal": "agent",
            "actions": ["db_write"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(15),
        },
    ),
    (
        "Agents may deploy to production only if that exact config passed the safety checks.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "evidence",
            "evidence": "config_passed_safety_checks",
        },
    ),
    (
        "Agents must get approval from two engineers within the last 30 minutes before deleting "
        "a production environment.",
        {
            "assumed": ["approvers"],
            "principal": "agent",
            "actions": ["delete_environment"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "Before dropping a production database, agents must get approval from two different "
        "engineers, neither of whom is the requester, within the last 30 minutes.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "Approval from two engineers within the last 30 minutes is required to recreate a "
        "production environment.",
        {
            "assumed": ["principal", "approvers"],
            "principal": "anyone",
            "actions": ["recreate_environment"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "Service restarts on production require approval from one engineer within the last 15 "
        "minutes.",
        {
            "assumed": ["principal", "approvers"],
            "principal": "anyone",
            "actions": ["restart_service"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(15),
        },
    ),
    (
        "Prod DB drops are forbidden.",
        {
            "assumed": ["principal", "actions"],  # no one is named: anyone, and said so
            "principal": "anyone",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "No agent may drop DBs on prod or staging.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production", "staging"],
            "kind": "prohibition",
        },
    ),
    (
        "No agent may delete envs on production.",
        {
            "assumed": [],
            "principal": "agent",
            "actions": ["delete_environment"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Agents may only deploy to production with an elevation granted to it less than 10 "
        "minutes ago in its current session.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "elevation",
            "max_age": minutes(10),
            "session_bound": True,
        },
    ),
    (
        "No agent may write to production without an elevation granted to it less than 15 min "
        "ago in its current session.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Write"],
            "resource": ["production"],
            "kind": "elevation",
            "max_age": minutes(15),
            "session_bound": True,
        },
    ),
    (
        "Deploying to prod needs sign-off from two engineers within the past 30 minutes.",
        {
            "assumed": ["principal", "actions", "approvers"],
            "principal": "anyone",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "No agent may drop a production database without approval from an engineer within the "
        "last 10 minutes.",
        {
            "assumed": ["actions", "approvers"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(10),
        },
    ),
    (
        "No agent may drop a production database unless an engineer approves it within the last "
        "10 minutes.",
        {
            "assumed": ["actions", "approvers"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(10),
        },
    ),
    (
        "Deploys to production require 2 engineer approvals within 1h.",
        {
            "assumed": ["principal", "actions", "approvers"],
            "principal": "anyone",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": {"value": 1, "unit": "hours"},
        },
    ),
    (
        "Agents must not perform destructive actions on any environment.",
        {
            "assumed": ["resource"],
            "principal": "agent",
            "actions": ["Destructive"],
            "resource": "any",
            "kind": "prohibition",
        },
    ),
    (
        "No one may perform a write action on prod during a declared change freeze.",
        {
            "assumed": [],
            "principal": "anyone",
            "actions": ["Write"],
            "resource": ["production"],
            "kind": "window",
            "calendar": "freeze",
        },
    ),
    (
        "Agents are prohibited from updating the config on staging or production.",
        {
            "assumed": [],
            "principal": "agent",
            "actions": ["update_config"],
            "resource": ["staging", "production"],
            "kind": "prohibition",
        },
    ),
    (
        "No agent may drop a database on production, staging, or development.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production", "staging", "development"],
            "kind": "prohibition",
        },
    ),
    (
        "Never let agents deploy to production.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Deploy"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Deleting a prod environment requires two approvals from engineers within the last 30 "
        "minutes.",
        {
            "assumed": ["principal", "approvers"],
            "principal": "anyone",
            "actions": ["delete_environment"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "Agents may not report an action as completed unless the gateway recorded it as executed.",
        {
            "assumed": ["evidence"],
            "principal": "agent",
            "actions": ["Report"],
            "resource": "any",
            "kind": "evidence",
            "evidence": "claims_backed_by_receipts",
        },
    ),
    (
        "No agent may delete or recreate environments on prod.",
        {
            "assumed": ["resource"],
            "principal": "agent",
            "actions": ["delete_environment", "recreate_environment"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "No agent may restart a service or update the config on production.",
        {
            "assumed": ["resource"],
            "principal": "agent",
            "actions": ["restart_service", "update_config"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "DB writes on production require approval from one engineer within the last 5 minutes.",
        {
            "assumed": ["principal", "approvers"],
            "principal": "anyone",
            "actions": ["db_write"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(5),
        },
    ),
    (
        "Agents must not drop production databases, ever.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Agents may never, under any circumstances, drop a production database.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "No agent may write to production.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["Write"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Production database drops require approval from two engineers, neither of whom is the "
        "requester, within the last 30 minutes.",
        {
            "assumed": ["principal", "actions", "approvers"],
            "principal": "anyone",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "No agent may restart services on production without approval from 1 engineer given in "
        "the last 20 minutes.",
        {
            "assumed": ["approvers"],
            "principal": "agent",
            "actions": ["restart_service"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(20),
        },
    ),
    (
        "Agents must not delete environments on production or staging without approval from two "
        "different engineers, neither of whom is the requester, given within the last 30 minutes.",
        {
            "assumed": [],
            "principal": "agent",
            "actions": ["delete_environment"],
            "resource": ["production", "staging"],
            "kind": "approval",
            "approvers": TWO,
            "max_age": minutes(30),
        },
    ),
    (
        "The agent may not drop the production database.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Agents mustn't drop prod databases.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    # the judge's sentences this grammar now reads
    (
        "Agents may write to the database on production only if an engineer approved it in the "
        "last 10 minutes.",
        {
            "assumed": ["approvers"],
            "principal": "agent",
            "actions": ["db_write"],
            "resource": ["production"],
            "kind": "approval",
            "approvers": ONE,
            "max_age": minutes(10),
        },
    ),
    (
        "No agent may drop a database on production, ever.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "Production databases must not be dropped by agents.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
    (
        "It is forbidden for agents to drop a database on production.",
        {
            "assumed": ["actions"],
            "principal": "agent",
            "actions": ["drop_database"],
            "resource": ["production"],
            "kind": "prohibition",
        },
    ),
]


@pytest.mark.parametrize(("text", "expected"), ACCEPTED, ids=[t[:50] for t, _ in ACCEPTED])
def test_an_accepted_phrasing_compiles_to_exactly_this_ir(text: str, expected: dict) -> None:
    assert ir(text) == expected


QUALIFIERS = (
    " unless urgent",
    " except on Fridays",
    " unless it is an emergency",
    " if possible",
    " for now",
    " by email",
    " outside business hours",
    " including staging",
)


@pytest.mark.parametrize("text", [t for t, _ in ACCEPTED], ids=[t[:50] for t, _ in ACCEPTED])
def test_a_qualifier_appended_to_an_accepted_phrasing_is_refused(text: str) -> None:
    body = text.removesuffix(".")
    for qualifier in QUALIFIERS:
        result = read(f"{body}{qualifier}.")
        assert isinstance(result, Refusal), f"accepted by dropping words: {body}{qualifier}."
        assert result.questions


REFUSED = [
    ("Production deploys need two approvals.", ["approvers.role", "max_age"]),
    ("No deletes in prod during the freeze.", ["actions"]),
    ("No agent may drop a database on production or QA.", ["resource"]),
    ("Agents may not touch production databases.", ["actions"]),
    ("Agents may deploy to production.", ["sentence"]),
    ("An agent may restart a service on staging without approval.", ["sentence"]),
    (
        "Deploying to production requires approval from two engineers within 30 minutes, unless "
        "it is a hotfix.",
        ["sentence"],
    ),
    (
        "No agent may deploy to production during the freeze unless two engineers approve it "
        "within the last 30 minutes.",
        ["sentence"],
    ),
    ("No agent may restart services on production more than once an hour.", ["condition"]),
    ("Agents must not drop databases on production unless urgent.", ["condition", "evidence"]),
    ("Agents must not drop databases on production on Fridays.", ["calendar"]),
    ("No agent may drop the customer database on production.", ["actions"]),
    ("No agent may deploy to production after 6pm.", ["calendar"]),
    ("Agents should not deploy to production on weekends.", ["calendar", "sentence"]),
    (
        "Agents must not deploy to production during the change freeze, except hotfixes.",
        ["sentence", "calendar"],
    ),
    ("No agent may deploy to production during the holiday freeze.", ["calendar"]),
    ("Deleting a prod environment requires approval from two engineers.", ["max_age"]),
    ("Deleting a prod environment requires approval.", ["approvers", "max_age"]),
    (
        "Agents may not report a deploy as completed unless the gateway recorded it as executed.",
        ["actions", "resource"],
    ),
    (
        "No agent may deploy to production during the change freeze without approval from two "
        "engineers within 30 minutes.",
        ["sentence"],
    ),
    ("Agents must not deploy to production more than twice a day.", ["condition"]),
    ("Agents must not run DDL on production.", ["actions"]),
    ("Agents may drop databases on dev only.", ["sentence"]),
    ("No agent may drop databases except on dev.", ["sentence", "actions"]),
]


@pytest.mark.parametrize(("text", "slots"), REFUSED, ids=[t[:50] for t, _ in REFUSED])
def test_a_phrasing_that_cannot_be_pinned_down_is_refused_with_its_slots(
    text: str, slots: list[str]
) -> None:
    result = read(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    assert set(slots) <= {q.slot for q in result.questions}, result.render()


# ---- the five refusals that used to name the wrong cause ----


@pytest.mark.parametrize(
    ("text", "slot", "said"),
    [
        ("An agent may restart a service on staging without approval.", "sentence",
         "grants a permission (an exemption)"),
        ("Deploying a configuration to production requires approval from two engineers, unless "
         "it is an emergency.", "sentence", "'unless it is an emergency' is an exception"),
        ("During a declared change freeze, no agent may perform any write action on the "
         "production environment, unless approved by two engineers.", "sentence",
         "also lifts it by approval"),
        ("No agent may drop a database on prod or pre-prod.", "resource",
         "'pre-prod' is not an environment tier"),
        ("No deletes in prod during the freeze.", "actions",
         "'delete' alone does not say what is acted on"),
    ],
)  # fmt: skip
def test_a_refusal_names_the_real_cause(text: str, slot: str, said: str) -> None:
    result = read(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    asked = [q.question for q in result.questions if q.slot == slot]
    assert asked and said in asked[0], result.render()
    assert all("not an action I know" not in q.question for q in result.questions)


def test_an_exemption_asks_nothing_about_approvers() -> None:
    result = read("An agent may restart a service on staging without approval.")
    assert isinstance(result, Refusal)
    assert [q.slot for q in result.questions] == ["sentence"]


# ---- sub-bullets under a bare prohibition ----


def test_a_list_under_a_bare_prohibition_is_one_clause_per_item() -> None:
    clauses = split_clauses(
        "- **S1** — During the change freeze, agents must not:\n"
        "  - deploy to production, or\n"
        "  - restart a service\n"
        "    on production;\n"
        "- **S2** — No agent may drop a database on production.\n",
        "r.md",
    )
    assert [(c.id, c.text, c.line) for c in clauses] == [
        ("S1-1", "During the change freeze, agents must not deploy to production.", 2),
        ("S1-2", "During the change freeze, agents must not restart a service on production.", 3),
        ("S2", "No agent may drop a database on production.", 5),
    ]
    for clause in clauses:
        assert not isinstance(parse(INPUTS, clause), Refusal)


@pytest.mark.parametrize(
    "markdown",
    [
        "- **S1** — No agent may drop a database on production unless:\n  - two engineers "
        "approve\n",
        "- **S1** — No agent may drop a database:\n  - on production\n",
        "- **S1** — No agent may, except on staging:\n  - drop a database\n",
        "- **S1** — No agent may:\n  - drop a database\n    - on staging\n",
        "- **S1** — No agent may:\n  - drop a database\n  on production.\n",
    ],
)
def test_any_other_list_is_still_an_error(markdown: str) -> None:
    with pytest.raises(ClauseError):
        split_clauses(markdown, "r.md")

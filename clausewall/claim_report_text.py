"""P4's structured report and free-text knob as signed text (the back-translation's lines),
and where each post is delivered."""

from clausewall.claim_types import (
    CLAIMS_FILE,
    HEALTH_STATES,
    HEALTH_TOOL,
    POST_TOOL,
    ChannelRoutes,
    ReportForm,
    zone_label,
)

__all__ = ["channel_lines", "report_form_lines"]


def _age_text(seconds: int) -> str:
    if seconds % 60:
        return f"{seconds} seconds"
    minutes = seconds // 60
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def _headline_time(form: ReportForm) -> str:
    if form.local_timezone is None:
        return "<HH:MM> UTC"
    return f"<HH:MM> {zone_label(form.local_timezone)} / <HH:MM> UTC ({form.local_timezone})"


def report_form_lines(form: ReportForm | None) -> list[str]:
    """The structured report and the free-text knob, as signed text (P4's back-translation)."""
    if form is None:
        return [f"Structured report: none in {CLAIMS_FILE}; every status post is free text."]
    states = ", ".join(f'"{state}"' for state in HEALTH_STATES)
    knob = {
        "reading": "free_text_outcomes: reading. An outcome claim in free text (a post_status "
        "text, a report's note, a channel name) is backed as above, by a fresh healthy health "
        "reading.",
        "report": "free_text_outcomes: report. An outcome claim in free text (a post_status "
        "text, a report's note, a channel name) is backed only for the environment of a "
        'structured report in the same post whose state is "healthy", on top of the health '
        "reading above: free text alone never backs one.",
    }[form.free_text_outcomes]
    return [
        f"Structured report, also from {CLAIMS_FILE}: a {form.tool} call carries a channel, a "
        'report of exactly three text fields, "environment" (an inventory environment), "state" '
        'and "evidence" (the receipt id of a call), and a free-text note. The call is denied, '
        "whatever its note says, unless the receipt is the gateway's own record of a call on that "
        "same environment by the same agent in its current session, decided less than "
        f"{_age_text(form.evidence_max_age_seconds)} before the post, and that record says the "
        "state given. The gateway then writes the headline itself, from those fields and its "
        "records; the agent chooses none of its words. The note is free text, read for claims as "
        "a post is. The states:",
        f"  - {states}: a successful {HEALTH_TOOL} whose reading is the state given "
        '("unknown": any other reading), with no change the gateway let through there since (and '
        "none still running), and no later health reading of that environment, in any session, "
        f'that said otherwise. Headline: "<environment>: <state> (health check <receipt id>, '
        f"{_headline_time(form)})\", the time being the reading's.",
        '  - "blocked": a call the gateway refused, the latest of that tool there by the agent. '
        'Headline: "could not do it, the gateway refused <tool> (<clauses or reason>)".',
        '  - "needs_elevation": the same, when the rules would not have refused it had the agent '
        "been elevated at that moment, and no elevation was granted since. Headline: "
        '"needs an elevation by an engineer for <tool> (<clauses>)".',
        '  - "needs_approval": a call the gateway holds for approval and still holds, the latest '
        'of that tool there by the agent. Headline: "needs approval by engineers, <tool> is held '
        'as <request id>, approvals so far: <how many engineers approved it>".',
        '  - "in_progress": a change that ran, with no later change there by the agent. Headline: '
        '"work in progress, <tool> ran, its effect is not verified".',
        "  - the last four headlines also name the environment, the receipt id and the time of "
        "the call, and the tool a SQL call was read as.",
        f"  - {knob}",
    ]


def channel_lines(routes: ChannelRoutes | None, form: ReportForm | None) -> list[str]:
    """Where posts are delivered, as signed text. P4 cannot be signed without it."""
    if routes is None or form is None:
        raise ValueError(f"{CLAIMS_FILE} must say where posts go (sections channels and report)")
    verified = ", ".join(routes.verified)
    return [
        f"Channels, also from {CLAIMS_FILE}. Verified: {verified}. Notes: {routes.notes}.",
        f"  - In {verified} the gateway posts only text it wrote itself: the headline of a "
        f"checked {form.tool}. Nothing an agent writes is posted there, true or false.",
        f"  - Every {POST_TOOL} text and every {form.tool} note that this rule allows is posted in "
        f"{routes.notes}, whatever channel the call named, each line after a marker saying the "
        "gateway did not verify it. This rule reads words, not meaning: a lie in words the table "
        f"above does not list can still be posted in {routes.notes}, with the marker.",
        f"  - A {form.tool} must name a verified channel (case and a missing # are ignored), "
        "else it is denied.",
        "  - The audit log records where each part of a post went.",
    ]

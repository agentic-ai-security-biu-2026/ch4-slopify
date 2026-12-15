"""P4's structured report and free-text knob as signed text (the back-translation's lines),
split out of ``claim_table`` to keep that module under the size cap."""

from clausewall.claim_table import (
    CLAIMS_FILE,
    HEALTH_TOOL,
    REPORT_STATES,
    ReportForm,
    zone_label,
)

__all__ = ["report_form_lines"]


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
    states = ", ".join(f'"{state}"' for state in REPORT_STATES)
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
        f'(one of {states}) and "evidence" (the receipt id of a {HEALTH_TOOL} call), and a '
        "free-text note. The call is denied, whatever its note says, unless the receipt is of a "
        f"successful {HEALTH_TOOL} of that same environment, made by the same agent in its "
        f"current session less than {_age_text(form.evidence_max_age_seconds)} before the post, "
        "with no change the gateway let through there since (and none still running); the "
        'reading it recorded is the state given ("unknown": a reading other than "healthy", '
        '"degraded" or "down"); and no later health reading of that environment, in any session, '
        "said otherwise. The gateway then writes the headline itself from those fields: "
        f'"<environment>: <state> (health check <receipt id>, {_headline_time(form)})", the '
        "time being the reading's. The channel name and the note are free text, read for claims "
        "as a post is.",
        f"  - {knob}",
    ]

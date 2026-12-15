"""`clausewall suggest "<rule in any language>"`: propose a controlled-English rule; never decide.

Exit codes: 0 a proposal the grammar accepts is shown; 1 no proposal was accepted (the grammar
refused every attempt, the model declined, or the spend cap stopped it); 2 it cannot run (no
credentials, an unpriced model, unusable input or policy files). Nothing is ever written.

Providers: openai (default; needs TF_API_KEY and TF_BASE_URL), claude (needs Claude credentials),
and fake: offline, deterministic, free and keyless, for trying the command (it spots a few
English or Hebrew keywords for who, action and tier and proposes a prohibition, else declines).

A proposal the grammar accepts is grammatical, not necessarily what you meant: its meaning is NOT
checked. Compare who, action, tier and numbers with your sentence before signing; a WARNING line
is printed when a tier or number word in your sentence disagrees with the proposal.

The sentence is untrusted input to the model. Whatever it says (a prompt injection included), it
can only produce a proposal, which must still pass the grammar and an engineer's sign-off.
"""

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path

from clausewall.bundle import BundleError
from clausewall.catalog import Catalog
from clausewall.compiler.clauses import ClauseError
from clausewall.llm.env import load_env_file, missing_credentials
from clausewall.llm.model import Model
from clausewall.suggest.assistant import (
    MAX_ATTEMPTS,
    Suggestion,
    Translator,
    safe_reply,
    suggest,
)
from clausewall.suggest.budget import Budget, BudgetError, rate_for
from clausewall.suggest.crosscheck import warnings
from clausewall.suggest.grammar import load_grammar, runbook_block
from clausewall.suggest.language import language_name, script_language
from clausewall.suggest.sanitize import InputError, clean_input, clean_text

DEFAULT_PROVIDER = "openai"
# The cheap model of the project's own live eval (eval/results/openai-Qwen--Qwen3-30B-...).
DEFAULT_MODELS = {
    "openai": "Qwen/Qwen3-30B-A3B-Instruct-2507",
    "claude": "claude-haiku-5-5",
    "fake": "fake-offline",  # clausewall.suggest.offline: no network, no key, no cost
}
PROPOSED_LABEL = (
    "Proposed rule — grammatical, meaning NOT checked: compare who, action, tier and numbers "
    "with your sentence before signing:"
)
DEFAULT_MAX_USD = 0.05
OPENAI_MAX_TOKENS = 400  # one sentence; also the worst case the spend cap reserves
CANNOT_RUN, NOT_ACCEPTED = 2, 1
NOTHING_ENFORCED = (
    "Nothing is enforced. This is a proposal only: it is enforced once the sentence is added to "
    "the runbook and an engineer signs off its back-translation (`clausewall signoff`), like "
    "any other rule. The model only proposes; the grammar checked it, and a person decides."
)
TRANSLATION_LABEL = (
    "Machine translation into {language}, for reading only (a separate model call that saw only "
    "the English back-translation above, never your sentence; the English is what is signed):"
)
NO_LANGUAGE = (
    "No machine translation: the sentence's script does not name one language; pass "
    "--translate <language> to choose it."
)
AUTO = "auto"  # --translate with no value: the language the sentence's script names

TRANSLATION_PREFIX = "[machine translation, not checked]"
# The labels this command prints; a translation that repeats one could pass for the tool's output.
_LABELS = (
    r"Original",
    r"Attempt \d+ refused by the grammar",
    r"NO PROPOSAL",
    re.escape(PROPOSED_LABEL.rstrip(":")),
    r"Proposed rule[^:\n]*",
    r"WARNING",
    r"Back-translation(?: \([^)]*\))?",
    r"Machine translation[^:]*",
    r"Suggested runbook text(?: \([^)]*\))?",
    r"Estimated model spend",
    r"Nothing is enforced\.",
    re.escape(TRANSLATION_PREFIX),
)
_LABEL = re.compile(rf"(?:{'|'.join(_LABELS)}):?", re.IGNORECASE)
_HEADER_LINE = re.compile(r"\s*(?:#+ .*|[^:]{1,80}:)\s*")  # "## ..." or a bare "Label:" line

ModelFactory = Callable[[str, str], Model]
_CLAUSE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # as clauses.py reads a bullet's id


def clause_id(text: str) -> str:
    if not _CLAUSE_ID.fullmatch(text) or len(text) > 40:
        raise argparse.ArgumentTypeError("letters, digits, '_' and '-', starting alphanumeric")
    return text


def build_model(provider: str, model: str) -> Model:
    """A live adapter from ``agent.live`` (the Claude SDK is imported only when asked for), or
    the offline fake proposer for ``fake``."""
    if provider == "fake":
        from clausewall.suggest.offline import OfflineModel

        return OfflineModel()
    if provider == "claude":
        from clausewall.llm.claude_model import ClaudeModel  # the only importer of anthropic

        return ClaudeModel(model, effort="low", fallback=False)
    from clausewall.llm.openai_model import OpenAICompatibleModel

    return OpenAICompatibleModel(model, max_tokens=OPENAI_MAX_TOKENS)


def _indent(text: str) -> str:
    return "\n".join(f"    {line}" for line in text.rstrip("\n").splitlines())


def translation_paragraph(text: str) -> str:
    """The model's translation as one prefixed paragraph: no line of it can pose as a header
    of this command: a line starting with one of its labels, a markdown heading or a bare
    "Label:" line is dropped, and a label inside a line is cut out."""
    kept = (
        line
        for line in text.splitlines()
        if not _HEADER_LINE.fullmatch(line) and not _LABEL.match(line.strip())
    )
    body = clean_text(_LABEL.sub(" ", " ".join(kept)))
    return f"{TRANSLATION_PREFIX} {body or '(empty)'}"


def render(
    result: Suggestion,
    clause_id: str,
    existing: frozenset[str],
    language: str | None = None,
    all_tiers: tuple[str, ...] = (),
    catalog: Catalog | None = None,
) -> list[str]:
    lines = [f"Original:\n    {result.original}"]
    for n, attempt in enumerate(result.attempts, 1):
        if attempt.feedback is None:
            continue
        lines += [
            f"Attempt {n} refused by the grammar: {attempt.proposal or safe_reply(attempt.reply)}",
            _indent(attempt.feedback),
        ]
    if result.accepted is None:
        return [*lines, f"NO PROPOSAL: {result.stopped}", NOTHING_ENFORCED]
    accepted = result.accepted
    lines += [
        f"{PROPOSED_LABEL}\n    {accepted.sentence}",
        *warnings(result.original, accepted.rule, all_tiers, catalog),
        f"Back-translation (what an engineer would sign):\n{_indent(accepted.back_translation)}",
    ]
    if result.translation and language:
        label = TRANSLATION_LABEL.format(language=language)
        lines += [label, f"    {translation_paragraph(result.translation)}"]
    lines += [
        "Suggested runbook text (not written anywhere):",
        _indent(runbook_block(clause_id, accepted.sentence, result.original)),
    ]
    if clause_id in existing:
        lines.append(f"    note: the runbook already has a clause {clause_id}; pick a new id")
    return [*lines, f"Estimated model spend: ${result.spent_usd:.4f}", NOTHING_ENFORCED]


def run(args: argparse.Namespace, factory: ModelFactory = build_model) -> int:
    try:
        sentence = clean_input(args.sentence)
    except InputError as exc:
        print(f"NOT SUGGESTED: {exc}", file=sys.stderr)
        return CANNOT_RUN
    try:
        language = _target_language(args.translate, sentence)
    except ValueError as exc:
        print(f"NOT SUGGESTED: --translate: {exc}", file=sys.stderr)
        return CANNOT_RUN
    model_name = args.model or DEFAULT_MODELS[args.provider]
    rate = rate_for(args.provider, model_name)
    if rate is None:
        print(
            f"NOT SUGGESTED: no price for {model_name}; refusing to spend unpriced", file=sys.stderr
        )
        return CANNOT_RUN
    load_env_file(Path(args.env_file))
    problem = missing_credentials(args.provider)
    if problem:
        print(
            f"NOT SUGGESTED: no model key configured ({problem}). The compiler, gateway and "
            "demo need no key; only `suggest` does.",
            file=sys.stderr,
        )
        return CANNOT_RUN
    try:
        grammar = load_grammar(Path.cwd(), args.runbook, args.policies_dir)
        model = factory(args.provider, model_name)
        # a fresh instance for the translation: it never shares a conversation with `model`
        translator = Translator(factory(args.provider, model_name), language) if language else None
        budget = Budget(rate, args.max_usd, _max_tokens(model))
    except (ClauseError, BundleError, BudgetError, OSError, ValueError, ImportError) as exc:
        print(f"NOT SUGGESTED: {exc}", file=sys.stderr)
        return CANNOT_RUN
    result = suggest(sentence, grammar, model, budget, args.attempts, translator)
    tiers = tuple(sorted({env.tier for env in grammar.inputs.inventory.environments}))
    catalog = grammar.inputs.catalog
    lines = render(result, args.id, grammar.clause_ids, language, tiers, catalog)
    no_language = args.translate == AUTO and language is None and not sentence.isascii()
    print("\n".join([*lines, NO_LANGUAGE] if no_language and result.accepted else lines))
    return 0 if result.accepted is not None else NOT_ACCEPTED


def _target_language(option: str | None, sentence: str) -> str | None:
    """The language to translate the read-back into: named on the command line, or (``AUTO``)
    the one the sentence's script names; ``None`` for no translation. No model is asked."""
    if option is None:
        return None
    if option == AUTO:
        return script_language(sentence)
    return language_name(option)


def _max_tokens(model: Model) -> int:
    value = model.settings.get("max_tokens")
    return value if isinstance(value, int) else 0


def add_suggest_command(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Register `suggest`; its handler is `set_defaults(run=...)` returning an exit code."""
    cmd = commands.add_parser(
        "suggest",
        help="ask a language model to PROPOSE a controlled-English rule (it never decides)",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    cmd.add_argument("sentence", help="the rule, in any language or free English")
    _add_model_options(cmd)
    _add_output_options(cmd)
    cmd.set_defaults(run=run)


def _add_model_options(cmd: argparse.ArgumentParser) -> None:
    """Which model proposes, and what it may spend."""
    cmd.add_argument(
        "--provider",
        choices=tuple(DEFAULT_MODELS),
        default=DEFAULT_PROVIDER,
        help="openai (default), claude, or fake: offline, deterministic and keyless, to try "
        "the command without a model (keyword-based; it is not a translator)",
    )
    cmd.add_argument(
        "--model",
        help=f"default: {DEFAULT_MODELS['openai']} (openai), claude-haiku-5-5 (claude), "
        "fake-offline (fake)",
    )
    cmd.add_argument(
        "--max-usd",
        type=float,
        default=DEFAULT_MAX_USD,
        help=f"estimated spend cap for this run (default {DEFAULT_MAX_USD})",
    )
    cmd.add_argument(
        "--attempts",
        type=int,
        choices=range(1, 6),
        default=MAX_ATTEMPTS,
        metavar="1-5",
        help=f"proposals to try (default {MAX_ATTEMPTS})",
    )


def _add_output_options(cmd: argparse.ArgumentParser) -> None:
    """The read-back translation, the clause id and the policy set the proposal is checked on."""
    cmd.add_argument(
        "--translate",
        nargs="?",
        const=AUTO,
        metavar="LANGUAGE",
        help="also machine-translate the back-translation, for reading only, in a separate "
        "model call that sees only that English text (default language: the one the "
        "sentence's script names)",
    )
    cmd.add_argument(
        "--id", type=clause_id, default="NEW1", help="clause id for the suggested runbook line"
    )
    cmd.add_argument("--runbook", type=Path, default=Path("policies/slopify-runbook.md"))
    cmd.add_argument("--policies-dir", type=Path, default=Path("policies"))
    cmd.add_argument(
        "--env-file", default=".env.live", help="optional KEY=value file (git-ignored)"
    )

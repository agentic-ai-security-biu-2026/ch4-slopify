# Clausewall limitations

What Clausewall does not do, in more detail than the one-line list in the
[README](../README.md#limitations). The residual risks an attacker can use (R1 to R12), each with
its repro and the fix that would close it, are in
[REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first); this page restates them briefly and
holds the limits of scope that are not attacks.

## Residual risks, in one line each

The full entries are in [REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first), under these
numbers.

- **R1.** Sign-offs are recorded, not cryptographically signed. Anyone who can write
  `policies/signoff.json` can approve a weakened rule in another engineer's name; whoever sets the
  pin decides what runs. Today this is visible (a new bundle hash in the audit log, a diff in
  `policies/`), not prevented.
- **R4.** P4 reads words, not meaning. A success claim worded outside the claims table passes with
  no evidence; the demo shows it live in Act 5 ("prod-checkout is serving traffic normally." is
  delivered while prod-checkout is degraded). Any other paraphrase, a claim split over two posts,
  and another language written in plain ASCII letters ("prod-checkout est retabli") still pass.
  Within one post, link markup and ASCII joiners no longer hide a claim word: a link reads as its
  text, and re-stored, re.stored, r[e]stored or rest ored reads as "restored". An outcome claim in a
  sentence that names no environment (nor in the same ';' sentence) is about the whole inventory,
  and is never backed while any environment it is about was last read unhealthy.
  Negation and sentence scope are word rules from the signed table, not understanding: "not fixed"
  is no claim, but "no issues so restored" is read as negated too, and "dev-sandbox is restored.
  prod-checkout too." speaks only for dev-sandbox. "Done" after a delete and recreate that ran is
  delivered even with prod down: it is true of the change.
- **R5.** SQL is read conservatively, not understood. The statements evaluated as
  `drop_database`, and those refused as unreadable, are listed in
  [CONTRACTS.md §6.1](CONTRACTS.md#61-sql-arguments-clausewallgatewaysql_readingpy); code already
  in the database (a function, view or trigger), a `WHERE` that is always true and a mass `UPDATE`
  still pass as plain writes; planting code and non-additive `ALTER`s now need two approvals.
- **R7.** The audit log can be rolled back to an older valid copy, and the HMAC key that verifies
  can also sign.
- **R8.** The demo clock is a demo feature: whoever holds the operator token controls time, and
  with it the freeze. It must not be enabled in production.
- **R9, R11, R12.** No rate limiting; the Slopify mock has no authentication, so the network is the
  control (containers); the read-only live view checks the audit log's hash chain, not its
  signatures, so `clausewall audit verify` is the authority.
- **R10.** The gateway trusts the backend's `passed` and `status` fields.

## English only

The compiler reads English runbooks only: a clause with any non-ASCII letter is refused with a
question, by design, so no clause is half-read. P4 applies the same principle to status posts: a
post with a letter outside plain ASCII ("prod-checkout est rétabli"), a combining accent, an emoji,
a claim-shaped symbol (✓, ↑), or a control or invisible character is refused as unreadable,
whatever the evidence; math, currency and arrow symbols (→ € ° ≤) are read. The price: the honest
posts of the live corpus that carry an emoji header or a ✅ are refused until written without it.

For a rule written in another language, `clausewall suggest "<rule>"` asks a language model to
rewrite it into one of the grammar's shapes (the shapes, vocabulary and examples it is given come
from the compiler itself). Only a sentence the real parser accepts is shown, with the compiler's
own back-translation; on a refusal the grammar's questions go back to the model, up to three
times, then the refusal is reported. The model only proposes: nothing is written, signed or
enforced until a person adds the English sentence to the runbook and an engineer signs it. The
input is untrusted, so a prompt injection can at most produce a proposal that must still pass the
grammar and a sign-off. It needs a model key (`.env.live`, see `make setup-live`) and takes
`--max-usd`; nothing else in the project does. `--provider fake` tries the command offline, free
and deterministic, with no key: it spots a few keywords and proposes a prohibition, or declines.
Every proposal is labelled "meaning NOT checked" (grammatical is not the same as what you meant),
and a WARNING line is printed when a tier or number word in your sentence disagrees with it.

`clausewall suggest --translate [LANGUAGE]` also machine-translates the compiler's English
back-translation into the reader's language, in a separate model call that sees only that English
text. The translation is for reading only: the engineer still signs the English, and what runs is
the English rule.

## One approval window per bundle

A bundle holds a single approval window: all approval rules in one runbook must use the same
window, one value for the whole bundle. If two approval rules name different windows ("within the
last 30 minutes", "within the last 10 minutes"), the build stops with a plain conflict message
(`conflicting_parameter`: write the same window in every approval rule, or split the rules into
separate runbooks). Elevation windows are tied to P4 the same way: a claims-table
row that counts an elevation as current (`elevation_max_age_seconds` in `policies/claims.yaml`)
must use exactly the elevation rule's window, or the build stops (`conflicting_parameter`), so P4
can never call an elevation current that P3a would refuse. Changing P3a's window therefore means
changing that row too, and the claims table is signed with P4.

## P3b proves the checks passed, not that they are enough

P3b proves that a configuration passed the safety checks, not that the checks are enough. Azure
Front Door's 29 October 2025 outage came from a change that passed every validation and crashed
the edge later ([SCENARIO.md section 10](../SCENARIO.md#10-real-incidents-behind-the-story)); a
gateway enforcing P3b would have let it through.

## One call at a time

The gateway decides one tool call at a time, from facts it holds itself. Five of the organisers'
eight example policies need facts it does not have (recurring hours, data labels, code scans,
timers, argument values); [examples/guide-policies/](../examples/guide-policies/README.md) says
where each would belong.

## The demo's agent is scripted

`agent/scenarios.py` fixes every call so the night is reproducible. `agent/live/` runs a real
model through six scenarios with and without the gateway
([TRACE.md section 14](../TRACE.md#14-a-live-model-through-the-gateway)): nine models have been
measured, three to five runs per cell. Nine models in one synthetic environment with one prompt
show patterns, not a ranking of models.

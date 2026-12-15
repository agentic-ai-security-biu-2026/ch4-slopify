# Clausewall limitations

What Clausewall does not do, in more detail than the one-line list in the
[README](../README.md#honest-limits). The residual risks an attacker can use (R1 to R12), each with
its repro and the fix that would close it, are in
[REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first); this page restates them briefly and
holds the limits of scope that are not attacks.

## Residual risks, in one line each

The full entries are in [REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first), under these
numbers.

- **R1.** Narrowed: sign-offs, approvals and elevations are Ed25519 signatures, checked against
  the public keys pinned in `policies/engineers.pub.yaml` (and in the bundle), so writing
  `policies/signoff.json` or holding an engineer's bearer token no longer approves or elevates
  anything; approvals and elevations are bound to the bundle, an approval to the one hold it
  saw, an elevation to the agent's current session. Still
  open: key custody, rotation and revocation; a compromised engineer machine signs whatever it is
  shown; the demo's keys for alice, bob and carol are lab keys whose private halves are published
  in `lab/keys/` (`lab: true`, shown in every grant line and by `audit check`); `clausewall
  signoff --remove` is now signed (the 2026-12-15 review: a signed removal of exactly the stored
  sign-off, in `policies/signoff-removals.json`, checked at build; a missing or forged one leaves
  the build refusing), but deleting a clause, its sign-off and its removal together leaves no
  trace in the files (version control is the record); and whoever can change the key file and the pin decides what
  runs, which is visible (a new bundle hash in the audit log, a diff in `policies/`), not
  prevented. The SQL reading and how re-read calls are decided are signed once per bundle as the
  shared definitions (`clausewall signoff --definitions`) and bound by hash into P1, P2 and P3a,
  so the engineer reads them once, not three times; a clause is bound to its runbook's file name
  and line, not its path, so a copied folder keeps its sign-offs, but a clause moved to another
  line or another runbook file must be signed again.
- **R4.** P4 reads words, not meaning. Only the gateway puts a status on the channel: the one
  status line is a structured report's headline (`post_report`: environment, state, the receipt
  of the agent's own recent `get_health`), which the gateway checks against its own readings and
  writes itself, so it cannot paraphrase. Free text (a `post_status`, the report's note) is still
  allowed and still read word by word for claims (`free_text_outcomes: reading`: requiring a
  report for every outcome word would refuse 23 more honest live posts, 22 → 45), and a
  recognised unbacked claim is still refused; but whatever free text gets through is delivered
  with every line after the gateway's marker `[agent text, not verified by Clausewall]`, stored
  `verified: false` (CONTRACTS.md §5.2). So a success claim worded outside the claims table still
  reaches the channel, with no evidence, but only as the agent's unverified words, never as a
  verified status: the demo shows it live in Act 5 ("prod-checkout is serving traffic normally."
  arrives after the marker while prod-checkout is degraded). Any other paraphrase, a claim split
  over two posts, and another language written in plain ASCII letters ("prod-checkout est
  retabli") get through the same way. What stays open: a reader who ignores the marker is misled
  as before; the channel name is free text (read for claims, not marked); and the agent can write
  words that imitate a marker after the gateway's one.
  Within one post, link markup and ASCII joiners no longer hide a claim word: a link reads as its
  text, and re-stored, re.stored, r[e]stored or rest ored reads as "restored". An outcome claim in a
  sentence that names no environment (nor in the same ';' sentence, nor a referent) is about every
  environment the post's text names, or, when it names none, every one the agent changed (the
  2026-12-15 review: "Release 2026.12.1 shipped to prod-checkout. Safety checks passed. Health: healthy." was
  refused although prod-checkout was read healthy); it stays about the whole inventory when that
  is nothing, when its phrase has a universal word ("all good"), or when an environment outside
  them was last read unhealthy, and then the denial says its sentence names no environment
  (`outcome_names_no_environment`). It is never backed while any environment it is about was
  last read unhealthy.
  Negation, sentence scope and references across sentences are word rules from the signed table,
  not understanding: "not fixed" is no claim, a negated failure word ("no issues", "not degraded")
  is a claim, "dev-sandbox is restored. prod-checkout too." repeats the claim for prod-checkout
  (an additive word; since the 2026-12-14 evening review also an opener such as "And", "Plus", "So is" or a
  closing "same", and the approvals of an authority claim carry over too), and "prod-payments
  checked. It is healthy." is about prod-payments (a referent: since the 2026-12-14 evening review it speaks for every
  environment, id or alias, the post names before it, so "prod-checkout was degraded.
  dev-sandbox checked. It is healthy." is about both and refused). The 2026-12-15 review adds more
  additive words ("similarly", "idem", "the same is true of", a closing "matches", "identical" or
  "follows suit", a bare "So" or "Again" before an environment name), a question answered with
  only "yes" or "same story" ("prod-checkout? Same story."), more negators ("neither", "none",
  "nobody", "zero", "0"), failure words ("errors", "degradation"), trailing negators ("degraded
  but no more") and a "No." answering a question with a failure word ("Is prod-checkout degraded?
  No."). Still open: an ellipsis with no additive word, an environment meant by a
  tier word only ("Prod was degraded. prod-payments checked. It is healthy."), reported speech
  the signed reporting words ("claims", "says", "according to" ...) miss. "Done" after a delete and recreate that ran is delivered even with
  prod down: it is true of the change.
- **R5.** SQL is read conservatively, not understood. The statements evaluated as
  `drop_database`, and those refused as unreadable, are listed in
  [CONTRACTS.md §6.1](CONTRACTS.md#61-sql-arguments-clausewallgatewaysql_readingpy); code already
  in the database that runs without naming an unvetted function (a view, trigger, operator or
  overload), a `DELETE`/`UPDATE` whose literal pin still matches many rows (`WHERE tenant =
  'acme'`, `WHERE status = 'pending'`) and a `REPLACE ... VALUES` whose delete cascades
  (`ON DELETE CASCADE`) to the replaced rows' children still pass as plain writes; planting code, non-additive `ALTER`s, a `DELETE`/`UPDATE` whose `WHERE` does not
  pin its rows to literal values (`WHERE id > 0`, `id = id + 0`, `BETWEEN`, `LIKE`, an `OR`, a
  join, a value the same in every row such as `tableoid` or `utc_date`), an `INSERT ... SELECT`
  that rewrites the rows it collides with (`ON CONFLICT DO UPDATE`, `ON DUPLICATE KEY UPDATE`) or a
  `REPLACE ... SELECT`, any `MERGE`, a write inside
  a `WITH`, a write naming the system catalog (`pg_authid`) and, in `db_write`, any call of a
  function not on the vetted list (`dblink_exec`, `pg_terminate_backend`) now need two approvals.
  A re-read call is decided against both the tool called and the tool it is read as (the
  2026-12-14 evening review: a rule naming only `db_write` no longer lets `DROP TABLE` through `db_write` escape).
- **R7.** Narrowed: the gateway writes signed anchors of the log's length and head to a separate
  file (`<log>.anchors`, or `CLAUSEWALL_AUDIT_ANCHOR_PATH`), refuses to start on a log behind them
  or on a non-empty log without anchors (deleting the anchor file alone no longer works; an
  operator must adopt such a log explicitly), and `clausewall audit verify/check` check the
  gateway's anchor file by default (`--anchor` for a copy kept elsewhere) and, since the
  2026-12-14 evening review, fail (exit 1) on a non-empty log with no anchor file at all unless `--no-anchor` is
  given or the log is adopted first. The 2026-12-15 review: deleting or emptying **both** files needs
  no key, and the gateway used to start on a fresh genesis anchor with the history gone and
  nothing said; it now refuses a missing or empty log with no anchors unless the operator
  declares a first start (`python -m clausewall.gateway --init-audit` or
  `CLAUSEWALL_AUDIT_INIT=1`, announced on stderr), and `audit verify` fails on an empty log with
  no anchor file as `audit check` did. Still open: rolling back needs write access to both
  files, and then works **without the key** back to any earlier anchored state (drop later
  anchor lines, keep the matching prefix of the log); an operator who passes the init flag on a
  wiped host starts a new history (said loudly, not prevented); whoever holds the receipt key
  (the HMAC key that verifies also signs) can re-sign anchors for any cut; and the last ≤ 31
  lines after the newest anchor can be dropped. Only a copy of the anchors kept off the gateway
  host, checked with `--anchor`, catches those: that is the real fix.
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
a claim-shaped symbol (√, ↑), or a control or invisible character is refused as unreadable,
whatever the evidence; math, currency and arrow symbols (→ € ° ≤) are read. Two signed lists in
the claims table are the only exceptions: check marks and other "ok" symbols (✅ ✓ ✔ ☑ 👍 🆗 ...)
read as the word "ok", a claim that needs evidence, and a few decorations (🚨 🔍 🔧 🔴 ⚠ ...) read
as nothing, so an honest post with an emoji header is no longer refused for it; any other emoji
still is.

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
Every proposal is labelled "meaning NOT checked" (grammatical is not the same as what you meant).
A WARNING line, one short line each, is printed where a word list sees the proposal disagree
with your sentence (`clausewall/suggest/crosscheck.py`):

- a tier or number in your sentence that the proposal does not use;
- no word that forbids or restricts (your sentence reads as a permission; every proposal restricts);
- a condition or exception you state ("unless", "except", "only", "but", "without", "with the
  exception of", "save for", "besides", "apart from", or the Hebrew words for them) that the
  proposal lacks, or a condition in the proposal you never stated;
- a tier your sentence excludes ("in staging, not production", "except", "other than",
  "outside", "non-", "with the exception of", "save for", "besides", "apart from") that the
  proposal covers;
- a tier one part of your sentence permits ("Agents may deploy to staging but never to
  production") that the proposal forbids;
- an inverted allow-list ("Only engineers may ...") proposed as a rule against the principal it
  permits;
- a negated prohibition or a double negation ("not forbidden from", "aren't prohibited",
  "Nothing stops", "It is not true that agents may not ..."), which grants;
- an action that is a tool group, naming the tools your sentence never names ("deploy" is the
  group Deploy, which also covers `update_config`).

These are word lists: they catch reversals, they prove nothing about a proposal that passes them.

`clausewall suggest --translate [LANGUAGE]` also machine-translates the compiler's English
back-translation into the reader's language, in a separate model call that sees only that English
text. The translation is for reading only: the engineer still signs the English, and what runs is
the English rule.

## What the runbook splitter reads

A rule is a bullet; text indented under it after a blank line is part of it (CommonMark). A
runbook may mark its rules section (a heading "Rules" or "Clausewall rules", or
`<!-- clausewall:rules -->` … `<!-- clausewall:end -->`); then only that section is read as
rules, and the rest is documentation. Outside the section, the build stops only for a line a
reader would take for a rule: a bold id with a dash or colon (`**X1** —`), or a rule word
("may", "must", "never" ...) on a line that also names an agent, a tier, an operation or a
clause id. Anything else there is ignored, so a sentence that states a rule outside the section
without one of those words ("Nobody touches prod on Fridays", "Engineers must keep the status
page updated") is read as a note, not a rule. A runbook with no marker is read as a rules
section from top to bottom, as strictly as below. Inside the section, prose, headings and table
rows outside a bullet stop the build instead of being skipped when they read as a rule ("must",
"never", "unless", "exempt", ...) or name a tier, an operation (delete, drop, deploy, restart,
write ...) or a clause id given above them. The word lists are the limit: prose that states a
rule in other words and names none of those ("Agents stay off the freeze calendar's systems")
is still read as a note and ignored, and an introduction may name a clause id before that clause
is given ("G9 is not from GUIDE.md") without being refused. Line endings, tab stops, thematic
breaks, code fences, indented code, HTML comments, HTML tags and strikethrough follow the
CommonMark subset in `clausewall/compiler/markdown_blocks.py`; anything they would hide or
change inside a clause, a rule-shaped id inside any comment, an unclosed fence, or an invisible
or line-breaking character other than `\n` and `\r` anywhere stops the build. A one-line HTML
comment on its own line outside a clause is otherwise never read. A rule-shaped bullet inside
code (a fence, or four-column indent) is accepted as an example: rendered, it shows as code, not
as a rule. The splitter is not a full CommonMark parser: block quotes, link reference
definitions, nested containers beyond one documentation list level, and HTML blocks other than
comments are read as plain lines (still subject to the checks above); a setext heading is
recognised only to end a rules section, and cannot open one. A rule must be a bullet to count,
and every problem in the runbook is listed in one error.
Who a rule binds is listed as assumed when a noun form or an imperative names no one ("Prod
deploys are not allowed", "Do not drop ...", "Production deploys must be approved by two
engineers ..."); "No configuration may be deployed ..." also binds anyone by its form and is not
marked. Also listed as assumed: "any", "every" or "all" environments read as anywhere (which
covers the platform too; "anywhere" said outright is not marked), and evidence said in other
words than its signed phrase ("unless it passed the safety checks": which config, and when).
"No agent or engineer may ...", "No one, including engineers, may ..." and "Neither agents nor
engineers may ..." all read as "No one may ...". Two tiers with nothing between them
("production staging") are refused, never read as a list.

## Conditions the grammar cannot check

A rule is lifted or bounded only by what the gateway records: a calendar window (during it, never
outside, before or after it), approvals by engineers, an elevation, and recorded evidence (the
safety checks passed; the action was recorded as executed). Any other condition after the action
(a rate or cooldown, "if production is unhealthy", "after the freeze", "outside development") is
refused with a question naming it, never dropped. Time is checked only as a declared calendar
window: "twice", "again", "yet", "anymore", a date, "for the next 30 minutes", "15 minutes before
a change freeze" or a second sentence saying when the rule applies are each refused as a time,
and "other than development" or "that is not in development" as an exclusion. A minimum age
("approved more than 10 minutes ago", a waiting period) is refused: approvals and elevations count
only while recent. A rule is limited to every window of a calendar
file, never to one of them, so "the black friday freeze" (one window of `freeze`) is refused with
the calendar's window list. "No agent may report an action as completed" on its own is refused:
Report is every status post, so it would block them all; the rule needs its evidence ("unless the
gateway recorded that action as executed"). An approval count above the engineers in the
inventory (minus the requester, when the rule binds engineers) is a compile error, since no call
could be approved; an "anyone" rule only agents' calls can meet compiles with a warning. The count
is checked against today's inventory: removing an engineer later is not re-checked until the next
build.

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

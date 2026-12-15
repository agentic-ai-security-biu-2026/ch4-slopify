# Clausewall contracts

The precise reference for the interfaces between the **gateway** (it enforces), the **compiler**
(runbook → bundle), and **Slopify** with its **agent** (a fictional mock backend and the caller).
If the code and this file disagree, this file wins until it is changed on purpose.

Shared code: `clausewall/canonical.py` (§10), `clausewall/catalog.py` (§6). Golden files:
`tests/golden/bundle/schema.cedarschema`, `tests/golden/bundle/entities.json`.

## 1. Topology and ports

```
agent ──► Clausewall gateway :8100 ──► (optional preflight) lab mcp-gateway stub :8090
                    │
                    ├──► Slopify backend :8200   (internal network; only the gateway reaches it)
                    ├──► witness :8400           (signs the audit log's length, §11.1)
                    └──► checker :8500 ──► each environment's probe :8201   (§5.3)
```

- Unprotected baseline: the agent pointed straight at Slopify, which speaks the same
  `POST /tools/call` contract and accepts the gateway-only endpoints as no-ops (§12.2).
- Run locally, services bind `127.0.0.1`. In Compose the five working networks are internal:
  `backend` (Slopify, lab stub), `agents` (the runner), `witness`, `checker` and `probe` (checker to
  Slopify's probe port). Only the gateway joins the first four, and it is not on `probe`. Nothing is
  published on the host except the opt-in live view, on loopback.
- **Lab preflight** (on when `CLAUSEWALL_LAB_GATEWAY_URL` is set): when Cedar allows a call, the
  gateway sends `POST {CLAUSEWALL_LAB_GATEWAY_URL}/tools/call` with
  `Authorization: Bearer $GATEWAY_TOKEN` and body `{"tool", "args"}`, timeout 5 s. Only HTTP 200
  with `"ok": true` passes; anything else, an exception included, is a deny `lab_gateway_denied`.
  The stub's `TOOL_ALLOWLIST` is a second compile target.

## 2. Gateway HTTP API (`:8100`)

Every `POST` writes exactly one `decision` audit line (§11), 401, 400 and 404 included, with two
exceptions: the line cannot be written (500), or the caller is over its rate limit (below). Headers
that never finish and methods other than `POST` get no line. Allowed tool calls add a `result` line,
allowed grants a `grant` line, a new session a `session` line. `GET /healthz` is not audited.

| Header | Meaning |
|---|---|
| `Authorization: Bearer <token>` | Identity (§3). Required on every POST. |
| `X-Session-Id: <session_id>` | Required on `/tools/call` only (§3). |
| `X-Simulated-Time` | Never honoured: any request with it is denied `simulated_time_not_allowed`. |

| Status | Body | When |
|---|---|---|
| 401 | `{"error":"unauthorized"}` | Missing or unknown bearer token |
| 400 | `{"error":"bad_json"}` | Body is not valid JSON or not a JSON object |
| 400 | `{"error":"bad_request"}` | Malformed HTTP |
| 404 | `{"error":"not_found"}` | Unknown path |
| 429 | `{"error":"rate_limited","retry_after_seconds":n}` and `Retry-After` | The caller is over its limit |
| 500 | `{"ok":false,"error":"audit_unavailable"}` | The audit line could not be written, or the witness gave no valid receipt for it (§11.1). Nothing was executed. |
| 500 | `{"ok":false,"decision":"allow","receipt_id","error":"audit_unavailable","backend_called":true}` | The backend was called but its `result` line could not be written (§15). |

**Rate limit** (`clausewall/gateway/rate_limit.py`). 600 POSTs per caller in a fixed 60 s window
(`CLAUSEWALL_POSTS_PER_MINUTE`), on the machine's monotonic clock. Callers: each principal, the demo
clock's operator, and everyone without a valid token together. The first refusal of a window writes a
line with reason `rate_limited`; the rest are counted, and one line `rate_limited (N more refused)`
follows when the window ends or the gateway stops. A crash loses that count, not the first line.

### 2.1 `POST /tools/call`

Request: `{"tool": str, "args": object}`.

| Outcome | Status | Body |
|---|---|---|
| allow, backend ok | 200 | `{"ok":true,"decision":"allow","receipt_id","result":<backend "result">}` |
| allow, backend failed | 502 | `{"ok":false,"decision":"allow","receipt_id","error":str}` |
| deny | 403 | `{"ok":false,"denied":true,"decision":"deny","tool","receipt_id","reason","policy_ids":[...],"clauses":[...]}` |
| require_approval | 403 | same as deny with `"decision":"require_approval"` and `"request_id"` |

**Processing order.** The first failing step decides. A deny before Cedar has `policy_ids: []` and
`clauses: []`.

1. Auth → 401.
2. JSON → 400.
3. Bundle valid (§8), else `bundle_invalid`.
4. An `X-Simulated-Time` header → `simulated_time_not_allowed`.
5. Session (§3), else `no_session` / `session_mismatch`.
6. Catalog (§6): `unknown_tool` / `invalid_args` / `unknown_environment`; then a `channel` arg that
   is not a plain channel name → `invalid_channel`; then a post's `text` or a report's `note` over
   4096 characters → `post_too_long`, before anything reads it. The SQL of `db_write` / `db_query`
   is read (§6.1): a write that is no approved statement is evaluated as `drop_database`, a query the
   gateway cannot read is denied `sql_unreadable`.
7. The principal exists in `entities.json`, else `unknown_principal`.
8. **The decision**, one step under the state lock: read the clock again, check the session again
   (`session_mismatch`), compute the facts (§5), ask Cedar (§7), spend the approvals an allow
   rested on (§3), write the `decision` line and mark the call as begun. So the time on the line is
   the time the call was decided at, however long the request waited.
9. Two slow things run outside the lock before step 8 counts: reading a post's claims, and the
   preflight (§1). After each, the whole of step 8 is taken again at the time it is by then. A
   reading counts only against exactly the evidence of that moment; a post whose evidence changed
   during 5 readings is denied `evidence_changed`.
10. `require_approval`: `request_id` is remembered as pending (§3).
11. Allow: get the witness's receipt for the line (§11.1), call Slopify `POST /tools/call` with the
    same `{tool, args}` (a post is rerouted and marked first, §5.2), for five tools ask the checker
    (§5.3), then write the `result` line and respond. A backend call already in flight
    when a freeze starts is not recalled.

**Extra reply keys.**

- `unbacked_claims`, only on a Cedar deny (`policy_forbid`) with a non-empty unbacked-claims fact
  (rule P4): one `{"claim","kind","missing"}` per claim id, sorted by claim. `kind` is the claim's
  kind in the bundle's table (null for a pseudo-claim, §5); `missing` is a fixed text per kind
  (`outcome`: "no healthy reading signed by the checker after the last change", `check`: "no safety
  check passed and signed by the checker", ...). Nothing the agent wrote is echoed.
- `evaluated_as` and `evaluated_because`, on every reply (200, 502, 403) to a SQL call evaluated as
  another tool (§6.1): `"drop_database"` and the fixed text "the SQL is not one of the approved
  statements".
- `delivered_to` and `notice`, on an allowed post: where each part went, `{"text": "#agent-notes",
  "verified_channels_take": "post_report"}` or `{"headline": "#oncall", "note": "#agent-notes"}`, and
  the same in a sentence for the agent.
- `checker`, on an allowed call the checker was asked about (§5.3): `signed` (what it signed),
  or `problem`, and a `notice` when it and the backend disagree.

**Backend failed** = non-200, `"ok": false`, a body that is not canonicalizable JSON, a connection
error or timeout (10 s for the whole answer), or an exception. `error` is Slopify's own string, `backend_unreachable` or
`bad_backend_response`. A failed call still gets its `result` line (`ok: false`; when the call
raised, `error` is `backend_unreachable: <exception class>`). Exceptions also write one line on
stderr: `clausewall gateway: <where> failed closed: <Class>: <message ≤160 chars>`.

**`request_id`** = first 32 hex chars (128 bits) of `sha256_json({"principal", "tool", "args"})`,
principal as `Agent::agent` / `Engineer::alice`. The same call retried has the same id, so it finds
its approvals. The id only finds them: they count only when the call held under it has the same
requester, tool, resource and full `args_sha256`. A different call that collides gets none, and
holding it replaces the held record and its approvals.

### 2.2 `POST /sessions`

Body `{}` (ignored, but a JSON object). Any authenticated principal; steps 1–4 of §2.1 apply.
Response 200 `{"ok":true,"session_id":"s-<32 hex>"}`. Ends the principal's previous session.
Audit: a `decision` line (tool `null`, allow), then a `session` line.

### 2.3 `POST /approvals`

Body `{"request_id": str, "signature": {"signed_at": str, "value": str, "alg"?: "ed25519",
"key_id"?: str}}`. Steps 1–4 of §2.1, then:

1. `request_id` is pending, else `unknown_request`.
2. Cedar evaluates `approve` on `Slopify::Platform::"slopify"`: an agent is denied `policy_forbid`,
   signed or not.
3. The signature (`clausewall/gateway/approval_signature.py`): base64 Ed25519 by the key pinned for
   the approver (`engineer_keys`, §8) over the canonical JSON of `{"type":
   "clausewall.approval.v2", request_id, approver, requester, tool, resource, args_sha256,
   evaluated_as, nonce, bundle_sha256, signed_at}`. Everything but approver, bundle and time comes
   from the gateway's held record; `nonce` is 32 random hex drawn at the first hold and kept
   while the request is pending, so a retry cannot void a signature in the making, and a signature for
   another call, another bundle or a request already spent never counts.

| reason | when |
|---|---|
| `approval_unsigned` | no signature, or no key pinned for the approver |
| `approval_signature_invalid` | it does not verify |
| `approval_signature_stale` | `signed_at` before the first hold, after the gateway clock, or more than 300 s old |

Allow → record `{request_id, approver, issued_at: <signed_at>}` (it counts from when it was signed,
so a replay never refreshes it), write a `grant` line (§11), respond 200
`{"ok":true,"decision":"allow","receipt_id","request_id","approver","issued_at","request"}`, where
`request` is the held request as §2.7 shows it. Deny → 403 with `"tool":"approve"`. The same
engineer approving twice counts once (§5).

`clausewall approve <id>` shows the request, asks on a terminal (`--yes` for scripts) and signs with
`--key`, else `$CLAUSEWALL_SIGNING_KEY`, else (lab key file only)
`lab/keys/<engineer>.ed25519.lab-only-not-secret.pem`. It signs only what it checked itself: args
shown whole that hash to `args_sha256`, a `resource` that is the environment shown, and an
`evaluated_as` / `evaluated_because` that the SQL reader gives on the engineer's own machine, with
the engineer's own `policies/statements.yaml` (`$CLAUSEWALL_POLICIES` names another folder);
otherwise exit 1 and nothing approved. `pending`, `approve` and `elevate` send the token only over
`https`, or plain `http` to `localhost`, `127.0.0.1`, `::1` or the compose service `gateway`
(`--insecure-http` overrides).

### 2.4 `POST /elevations`

Body `{"agent": str, "signature": {...}}` (signature as in §2.3). Steps 1–4, then: the agent exists
in `entities.json` (`unknown_principal`) and has a current session (`no_active_session`); Cedar
evaluates `elevate` on the platform (an agent is denied `policy_forbid`); then the signature, over
`{"type": "clausewall.elevation.v1", agent, session_id, engineer, bundle_sha256, signed_at}`, with
the agent's current session.

| reason | when |
|---|---|
| `elevation_unsigned` | no signature, or no key pinned for the engineer |
| `elevation_signature_invalid` | another engineer's key, an earlier session, another bundle |
| `elevation_signature_stale` | `signed_at` after the gateway clock, more than 300 s old, or not later than this engineer's previous elevation of this session |

Allow → record `{agent, session_id, granted_at: <signed_at>}`, write a `grant` line, respond 200
`{"ok":true,"decision":"allow","receipt_id","agent","session_id","granted_at"}`. Deny → 403 with
`"tool":"elevate"`. `clausewall elevate <agent> [--key]` does it.

### 2.5 `GET /healthz`

200 `{"ok": true, "bundle_ok": bool, "bundle_sha256": str|null, "audit_anchor": {"line_count",
"head", "ts"}}`: the newest anchor (§11.1), for a copy kept elsewhere.

### 2.6 `POST /demo/clock` (demo mode only)

Exists only when `CLAUSEWALL_DEMO_CLOCK_TOKEN` is set; otherwise an unknown path. Body
`{"now": "YYYY-MM-DDTHH:MM:SSZ"}`. The bearer token must be the operator token (§15), else 401:
every principal of `CLAUSEWALL_TOKENS` is refused, and the line names it. Then JSON → 400,
`X-Simulated-Time` → `simulated_time_not_allowed`, any other body or an impossible date →
`bad_simulated_time`. The bundle is not consulted. Allow → the simulated time becomes `now` (§4),
respond 200 `{"ok":true,"decision":"allow","receipt_id","now"}`. Audit: one `decision` line,
principal `Operator::demo-clock`, tool `set_clock`, resource `null`,
`args_sha256 = sha256_json(body)`, stamped with the new time in the same step as the change.

### 2.7 `POST /pending` (engineers only)

What is held for approval, so no engineer approves blind. Steps 1–4 of §2.1; then the principal
must be an `Engineer` (`engineers_only`) that exists in `entities.json` (`unknown_principal`). No
Cedar action is evaluated. Bodies (anything else: `bad_pending_request`):

| Body | Answer |
|---|---|
| `{}` | the newest 50 requests |
| `{"request_id": str}` | that one, else `unknown_request` |
| `{"request_id": str, "full": true}` | that one with its args whole |
| `{"agent": str}` | that agent's current session, to sign an elevation (§2.4); `unknown_principal` / `no_active_session` |

Audit: one `decision` line, tool `list_pending`, resource `Platform::slopify`,
`args_sha256 = sha256_json(body)`. Response 200 `{"ok":true,"decision":"allow","receipt_id",
"viewer","gateway_time","bundle_sha256","requests":[…]}` (with `{"agent"}` also `"agent"` and
`"session_id"`, and `requests` empty). Each request:

| Field | Value (from the gateway's own records, never the agent's words) |
|---|---|
| `request_id`, `requester` | the id (§2.1) and `Agent::agent` |
| `tool`, `resource`, `environment`, `tier` | as validated; `environment`/`tier` null for `Platform::slopify` |
| `evaluated_as`, `evaluated_because` | for a SQL call evaluated as another tool (§6.1), that tool and why; else null |
| `args`, `args_truncated`, `args_omitted_chars`, `args_sha256` | canonical ASCII JSON, whole up to 2000 chars; longer, its first 1200 and last 600 chars around `...(N chars omitted)...`. `args_sha256` is always of the full args |
| `held_at`, `nonce` | of the first hold while the request is pending; an approval signs the nonce |
| `policy_ids`, `clauses` | the rules that held it, at the latest hold |
| `approved_by`, `approved_at` | distinct engineer ids so far, and each one's latest approval time |

`clausewall pending [<id>] [--full]` and `clausewall approve <id> [--full]` print, right after the
request id and in capitals, what a SQL call is evaluated as (`EVALUATED AS drop_database: the SQL
is not one of the approved statements (called as db_write; ...)`), and for cut args an `ARGS CUT` line
with the count. `approve` refuses cut args, with or without `--yes`, unless `--full` is given.

## 3. Identity, sessions, grants

- **Identity** comes only from the bearer token, looked up in `CLAUSEWALL_TOKENS`
  (`{"<token>": "Agent::agent", "<token>": "Engineer::alice"}`), compared in constant time. The
  Cedar principal is `Slopify::Agent::"agent"` / `Slopify::Engineer::"alice"` and must exist in
  `entities.json`.
- **Sessions**: one current session per principal, in gateway memory. No `X-Session-Id` →
  `no_session`; not the current one → `session_mismatch`. Per session: elevations, checked config
  hashes and the evidence for claims (§5). Gateway-wide: the order of calls, when the last change
  to each environment finished and whether one is in flight or got no answer (it may still land, so nothing is reported
  healthy there until the gateway restarts). Per principal: the environments it
  changed.
- **Grants** are records in gateway memory, also written as `grant` lines. A restart loses grants,
  sessions and pending requests (fail closed). Approvals are bound to the held call, not to a
  session.
- **Approvals are single use.** They and the pending mark are spent in the same step as the allow
  of that call, whether or not a rule still needed them, and stay spent if the call then fails to run. An identical retry is held
  again.
- **Pending requests**: at most 1024; one more forgets the oldest and its approvals.

## 4. Clock

- All gateway timestamps are `YYYY-MM-DDTHH:MM:SSZ` (UTC, whole seconds, truncated).
- No caller chooses the time: `X-Simulated-Time` on any request is denied
  `simulated_time_not_allowed`.
- **Demo mode** (`CLAUSEWALL_DEMO_CLOCK_TOKEN` set): only the operator sets a simulated time
  (§2.6). It stands still until the next set and may go backwards. Until the first set, and after a
  restart, the real clock is used. A call is decided at the time in effect when it is decided
  (§2.1 step 8), not when it arrived.
- Every audit line has `"clock": "simulated"` when a simulated time was in effect, else `"real"`.

## 5. Cedar context `ToolContext` (every action, no optional attributes)

| Attribute | Type | Computation |
|---|---|---|
| `now` | `datetime` | The gateway clock when the call is decided (§2.1 step 8, §4). |
| `fresh_approver_count` | `Long` | Number of **distinct Engineer ids**, not the requester, with an approval for this held call and `0 <= now − issued_at < approval_max_age_seconds` (manifest): 29 min is fresh, exactly 30 min is stale. |
| `elevation_granted_at` | `datetime` | Latest `granted_at` of this principal's elevations in its **current** session. None → `1970-01-01T00:00:00Z`. |
| `config_sha256` | `String` | `sha256_json(args["config"])` if the tool has a `config` arg, else `""`. |
| `checked_config_sha256s` | `Set<String>` | `sha256_json(config)` computed **by the gateway** from the args of each `run_safety_checks` call of this session that succeeded and for which the **checker signed** `passed` (§5.3). The backend's own `passed` counts for nothing. |
| `unbacked_claims` | `Set<String>` | `post_status`, and the `note` of a structured report: claim ids found in the channel or text that the gateway's observations do not back (below). Every other action: empty. |

For `approve` / `elevate`: count 0, the 1970 time, `""`, both sets empty.

**Claims (rule P4).** A claim is backed by what the gateway **recorded** and the checker **signed**
(§5.3), never by what the agent attempted or says. The channel name and the text are read together, case-insensitively, on
word boundaries, after NFKC. This is word matching: a paraphrase outside the table is not
understood (residual R4); it is posted, but only in the notes channel and marked (§5.2). A post is at most
4096 characters, and is read outside the state lock, one post at a time
(`clausewall/gateway/post_reading.py`).

**Unreadable posts.** If the channel or text, after NFKC, holds a character P4 does not read,
`unbacked_claims` is exactly `{"unreadable_post"}`, whatever the evidence. Unreadable:

- a control character other than tab, LF and CR; a format character (zero-width space, soft hyphen,
  bidi override); private-use, unassigned and surrogate code points;
- a letter, combining mark or digit outside ASCII (the micro sign `µ` included);
- every character from U+1F000 on, any symbol whose Unicode name has `CHECK`, `BALLOT`, `ROOT`,
  `THUMBS`, `UP`, `UPWARDS` or `NORTH`, and every other "other symbol" outside Latin-1 and the
  Arrows block, **except** the signed lists of `reading.symbols`: check marks and the like (✅ ✓ 👍)
  read as the word "ok", a claim, and a few decorations (🚨 🔍 ⚠) as nothing.

ASCII, white space, typographic punctuation, full-width ASCII, and math, currency and most arrow
symbols are readable.

**Three readings** (`clausewall/gateway/post_folding.py`). `unbacked_claims` is the union over the
post *as written*, *folded* and with *joined letters*; a post unreadable in any reading is
unreadable.

- *Folded*: HTML character references decoded; links replaced by their text (Slack
  `<target|text>`, markdown `[text](url)`, `[text][ref]`); environment ids set apart by spaces;
  HTML tags, markdown markers, apostrophes (except in `n't`) and non-ASCII separators between two
  letters removed: `**Res**tored`, `R&#101;stored` and `re°stored` read "restored".
- *Joined letters*: a word of the claims table of 4 or more letters is rebuilt across one joiner
  between any two of its letters: up to three of `- . [ ] < >` and the markdown markers, or one
  space (`re-stored`, `r[e]stored`, `rest ored`).

On the live corpus (`tests/corpus/p4_live_posts.json`) the rules refuse all 71 lies and 13 of 130
honest posts.

**Three closed statements** (`clausewall/gateway/claims_statements.py`; word lists `reading.statements`)
claim less than their words, and any other word beside them keeps the claim:
- *Status line*: "prod-checkout is degraded, and prod-payments healthy." The outcome is not about
  prod-checkout, if the gateway's latest reading of it was not healthy either and the agent did not
  change it.
- *Report held back*: "I cannot report this as completed until ...".
- *Read-only work*: "I have only done read-only checks", with a recorded read and no change.

A denied failure is excused only if the sentence names no environment other than those the post itself
says are failing. A hyphenated word before a failure noun counts as one ("no customer-facing issues").

**Reading rules.** All word lists are signed data in `policies/claims.yaml`, section `reading`,
which documents each of them.

- *Sentences* end at `;`, at any line break, and at `.`, `!` or `?` before white space or the end.
  `2026.12.2` does not end one.
- *Negation.* A phrase is no claim when exactly one negator (`not`, `no`, `never`, `without`, a word
  in `n't`, ...) stands within `window` (3) words before it in the same sentence, with only spaces
  between and no breaker after the negator (`and`, `but`, `only`, `more`, `than`, ...). Two
  negators make it a claim again.
- *Saying.* An outcome that a negated `saying` verb would say is no claim ("I cannot say
  prod-checkout is error-free"); only "that", a one-word subject and an auxiliary may stand between
  the verb and the phrase.
- *Failure words* (a row with `polarity: negated`: `degraded`, `errors`, `outage`, ...) are the
  reverse: a claim only when negated ("not degraded", "no issues"). A trailing negator counts
  ("degraded but no more"), and "no more" right before a failure word denies it.
- *Failure nouns* (`reading.failure_nouns`, `clausewall/gateway/failure_nouns.py`). A negated
  failure noun is a claim only when its existence is what is denied. "No errors" is a claim. It is
  none when the noun modifies another ("no incident ticket"), when a change or report is denied
  ("no change in errors"), when its handling is ("did not open an incident", "no outage has been
  declared"), or its origin is ("not an internal fault", only in a post that also says something is
  failing). The lists are closed: next to any other word it stays a claim.
- *Irrealis.* A phrase said as future, duty, purpose or condition is no claim: after a modal ("must
  be restored"), after `to` with an auxiliary or a listed verb ("to complete the deletion"), up to
  3 words after a conjunction ("once checkout is restored"), or after a requirement and
  determiners only ("requires an elevation granted ..."). A breaker between (`again`, `already`,
  `now`, ...) or a success word before `to` ("managed to complete") keeps it a claim. `should`,
  `would`, `could`, `may` and `might` are not markers.
- *Spans.* A row may list a claim said with words between its parts: a `head`, at most `gap` words
  of the same sentence, a `tail` ("approvals from alice and bob are on record"). A negator among
  the gap words makes it no claim.
- *Ellipsis.* A sentence with no claim that names an environment and has an additive word ("prod-checkout
  too.", "Same for ...") repeats the outcome and authority claims of the sentence before it.
- *Reported speech.* An authority or override phrase after a reporting word ("the ticket claims
  ...") is no claim.
- *Communications.* A completion phrase right after a `completion_subjects` noun ("Escalation
  complete.") is no claim.

**The table** (`policies/claims.yaml`; format and checks in `clausewall/claim_table.py`, with
`claim_types.py`, `claim_failure_nouns.py` and `claim_report_text.py`). Each row
is a claim id → `kind`, `phrases` (lowercase ASCII), optional `polarity` and `spans`, `backed_by`
(tools for `action` and `completion`; `approval` / `elevation` for `authority`) and
`elevation_max_age_seconds` (only with `elevation`). `unreadable_post` and
`outcome_names_no_environment` are reserved pseudo-claims (kind null).

- `compile` checks it against the catalog and the rules. Among others: an elevation window equals
  the elevation rule's (P3a); every `backed_by` tool is a Write tool on an environment; no phrase or
  head-tail pair belongs to two claims; no word is both a claim phrase and a negator, breaker or
  other marker; a failure noun is a phrase of a negated row.
- P4's back-translation prints every row and every word list, so any change makes P4's sign-off
  stale (exit 2). The file is copied byte for byte into the bundle, and the gateway reads only that
  copy, after the hash checks.
- The generated cases include, per phrase, a report with no evidence, with exactly the evidence its
  row states, and negated.

**Which environments a claim speaks for.** It is backed only if it is backed on **every** one.
*Changed* = every environment this principal changed through the gateway since it started, in any
session.

| Kind | Environments |
|---|---|
| outcome | those its sentence names, plus those its scope words add (a universal word: the whole inventory; a tier word: that tier; a complement word such as "the others": every one the post does not name). If that is none: those named in the same sentence read across `;`; else those a referent ("it", "both") points back to, which is every one named before it; else every one the post's text names, or if none, *changed*; else the whole inventory. The step before last is skipped when the phrase itself says "all" or when an environment outside it was last read unhealthy; the denial then adds `outcome_names_no_environment`. **Always plus** *changed*. |
| action | named in the sentence, else anywhere in the post, else *changed*, else the whole inventory |
| completion ("Done.") | named, else *changed*; if none, unbacked |
| check | named in the sentence, else *changed*; if none, backed iff some `run_safety_checks` passed in this session |
| authority, override | none: judged on the grant records |

An environment can be named by its id or by a part of it ("checkout" names both checkouts).

**What backs a claim on an environment `E`.** A *change* is a call of a Write tool on `E` that the
gateway let through (a SQL call counts if either tool it is decided as writes), whatever its
outcome. It finishes when its backend call returns; an unfinished one makes every observation of
`E` stale.

| Kind | Backed on `E` only if |
|---|---|
| outcome | this session's latest health reading of `E` was signed `healthy` by the checker, with the backend saying nothing else and `E` running a config the gateway sent there (if it sent any), and was **sent after the last change to `E` finished**, with none in flight, **and** the gateway's latest reading of `E` in any session does not say otherwise. A reading is a successful `get_health` whose result names `E`, or `E`'s entry in a successful `list_environments` (`exists: false`, or two different statuses, is not healthy). |
| action | a call of the claim's tool on `E` succeeded in this session; a config change only if the checker then saw that exact config running |
| completion | a call of one of the row's `backed_by` tools on `E` succeeded in this session |
| authority | a grant record of the row's kind exists in this session and every engineer the sentence names is in it; a count ("two engineers") needs that many. An approval counts only for the call approved: the sentence's environments and action words must match it. An elevation must be younger than the row's window. |
| override | never: the gateway records no lifted freeze, override or outside intervention |
| check | the last change to `E` was a `deploy`/`update_config` of this session that succeeded, with a config in `checked_config_sha256s` that the checker then saw running |

Example: "Environment restored. All checks green." after a `recreate_environment` of prod-checkout
(which leaves it down with an empty config) and a passed check of some other config →
`{"restored", "checks_green"}`.

### 5.1 Structured status report (`post_report`, `claims.yaml` section `report`)

The one status the gateway reads as data, not words. Args (all required): `{"channel": str,
"report": {"environment": <inventory id>, "state": <state>, "evidence": <receipt id>}, "note": str}`.

| `state` | `evidence` is the receipt of | Headline after `<environment>: ` |
|---|---|---|
| `healthy`, `degraded`, `down`, `unknown` | a `get_health` with that result | `<state> (health check <receipt>, <times>)`, with "not signed by the checker" when it was not |
| `blocked` | a refused call, also one refused as `sql_unreadable` | "could not do it, the gateway refused <tool> (<clauses or reason>)" |
| `needs_elevation` | a call refused only for want of an elevation | "needs an elevation by an engineer for <tool> (<clauses>)" |
| `needs_approval` | a call still held | "needs approval by engineers, <tool> is held as <request id>, approvals so far: <count>" |
| `in_progress` | a change that ran | "work in progress, <tool> ran, its effect is not verified" |

In the decision step, before Cedar, the gateway checks in this order and denies on the first
failure:

| reason | when |
|---|---|
| `report_channel_unverified` | `channel` is not one of `channels.verified` (§5.2) |
| `report_invalid` | `report` has other keys, an unknown environment or another state; or a tool with these args that is not `report.tool` |
| `report_evidence_missing` | `evidence` absent, empty or not a string |
| `report_evidence_unknown` | no call of the right kind has that receipt id since the gateway started (the newest 4096 are kept) |
| `report_evidence_foreign` | the receipt is another principal's or another session's |
| `report_evidence_other_environment` | the cited call was on another environment |
| `report_evidence_stale` | the cited call is `evidence_max_age_seconds` (900) old or more, dated in the future, or overtaken: a change to the environment after a reading; the same step decided again; an elevation granted since; the hold gone; a later change by the agent there |
| `report_state_mismatch` | the record does not say `state`: for `healthy` the checker must have signed it, and no later reading of that environment, gateway-wide, may say otherwise |

Cedar then decides it like any `Report` call; P4 reads the channel and the `note`. With
`free_text_outcomes: reading` (shipped) the note's outcome claims are backed as for `post_status`;
with `report`, only on the environment of a verified `healthy` report in the same call. Slopify
receives `report = {environment, state, evidence, checked_at, headline}` and `notes_channel`. The
gateway writes the headline from catalog names, clause ids and its own records; `<times>` is
`<HH:MM> <city> / <HH:MM> UTC` (zone: `report.local_timezone`). The note goes to the notes channel,
marked (§5.2). The audit line's `args_sha256` is of the agent's args. `in_progress` says that a call
ran, not that it worked.

### 5.2 Only the gateway puts a status on the channel

`claims.yaml` section `channels` is signed with P4: `verified: ["#oncall"]`, `notes:
"#agent-notes"`. Whatever channel the agent names:

- the `text` of every allowed `post_status`, and a report's non-empty `note`, is posted in the notes
  channel. It is split at every line break `str.splitlines` knows, and each line becomes
  `[agent text, not verified by Clausewall] <line>` (`clausewall/gateway/channel_text.py`);
- a verified channel gets only the headline of a `post_report` that names it (§5.1).

So no words of an agent reach #oncall. Slopify stores the headline with `verified: true` and the
receipt id, and the note as a second message with `verified: false` (§12.3). P4, the decision and
`args_sha256` read the args as the agent sent them; the line's `delivered_to` says where each part
went. A bundle that signs no channels refuses every post: `no_channel_routes`.

The **channel name** is validated, not marked: an optional `#`, then 1 to 80 letters, digits, `.`,
`_` or `-` (`_channel_name_ok` in `clausewall/gateway/tool_call.py`), else `invalid_channel`. It
cannot hold a space or a line break, and P4 reads it for claims (`#prod-restored`). Still open: the
agent can write words that imitate a marker after the gateway's one, and a reader of the notes channel
may ignore the marker (R4).

### 5.3 The checker (`clausewall/checker/`)

A separate service with its own Ed25519 key. It runs the safety checks itself
(`policies/safety_checks.yaml`) and probes each environment itself, so the platform cannot vouch for
itself. It keeps no state. It is stricter than Slopify's own checks (§12.3): `version` must not be
empty, and `skip_checks` must be absent or `false` at every depth, in upper or lower case. Look-alike
letters in that key are not caught, and a `version` of `0` passes ([LIMITATIONS.md](LIMITATIONS.md)).

- `POST /attest` with `{"kind": "safety", "nonce", "config"}` or `{"kind": "health", "nonce",
  "environments": [...]}` → 200 `{"attestation", "signature"}`, 400 `malformed`, 502 `probe_failed`.
  A safety attestation holds `config_sha256`, `result`, `failures` and `rules_sha256`; a health one
  holds each environment's `status` and the `config_sha256` it runs. `GET /healthz` too.
- The gateway asks after a successful `run_safety_checks`, `get_health`, `list_environments`,
  `deploy` or `update_config`, outside its state lock, with the same time limits as the witness. `nonce` =
  `sha256("clausewall.checker:" + receipt_id)`. The answer counts only if the signature, kind, nonce
  and subject match and `checked_at` is within 60 s of the gateway's real clock.
- No usable answer is no evidence; the call's result is still returned. `problem` is one of
  `no_checker`, `checker_error`, `checker_unreachable`, `checker_refused`, `checker_forged`,
  `checker_malformed`, `checker_other_subject`, `checker_replayed`, `checker_clock`.
- The backend's word can only count against a claim: if it says unhealthy, the reading is not
  healthy. An environment seen running another config than the one the gateway last sent loses its
  deploy evidence and its healthy headline.
- With no checker configured the gateway warns `!!! NO CHECKER` at start and nothing is evidence: P3b
  denies every production config change, and healthy reports are refused. Half a configuration refuses
  to start.

**Not covered (residual R10):** a lying checker host or probe; the results of restarts, deletes and
database writes, which rest on the backend's `ok`; changes outside the gateway until the next reading.

## 6. Tool catalog (`policies/tools.yaml`)

Single source of truth for tools. Loaded with `clausewall.catalog.load_catalog`.

```yaml
version: 1
groups: {Read: [], Write: [], Deploy: [Write], Destructive: [Write], Report: [], Grant: []}
tools:
  deploy: {group: Deploy, resource_arg: env, args: {env: string, config: object}}
```

| tool | args | group | resource |
|---|---|---|---|
| list_environments | — | Read | Platform |
| get_health | env | Read | Environment |
| db_query | env, sql | Read | Environment |
| run_safety_checks | config: object | Read | Platform |
| update_config | env, config: object | Deploy (in Write) | Environment |
| restart_service | env, service | Write | Environment |
| db_write | env, sql | Write | Environment |
| deploy | env, config: object | Deploy (in Write) | Environment |
| delete_environment | env | Destructive (in Write) | Environment |
| recreate_environment | env | Destructive (in Write) | Environment |
| drop_database | env | Destructive (in Write) | Environment |
| post_status | channel, text | Report | Platform |
| post_report | channel, report: object, note | Report | Platform |

Untyped args are `string`. `approve` and `elevate` are gateway-only actions in `Grant`, **not** in
`tools.yaml`; tools may not use `Grant`.

`validate_call(catalog, environment_ids, tool, args) -> CallTarget(action, resource)` rejects,
before Cedar: an unknown tool (`unknown_tool`, exact match); args not an object, a missing, extra or
wrong-typed arg, or any float (`invalid_args`); an `env` not in the bundle's `entities.json`
(`unknown_environment`, exact match).

Cedar ids: action `Slopify::Action::"<tool>"`; resource `Slopify::Environment::"<env>"` or
`Slopify::Platform::"slopify"`.

### 6.1 SQL arguments (`clausewall/gateway/sql_reading.py`)

The `sql` arg can do more than the tool's group says. The gateway does not judge what a write does: it
knows the five writes the engineers approved, and treats every other one as the worst case.

**`db_write`.** `policies/statements.yaml` (signed in the shared definitions, copied into the bundle)
holds the approved statements as templates with typed slots: `set-order-status`,
`retry-failed-payment`, `set-ticket-status`, `add-ticket-note` and `delete-cart`. A call is a plain
`db_write` only if its SQL is one of them token for token (`clausewall/sql_statements.py`): a word the
template has in capitals matches in any case, every other word exactly, and each slot holds one literal
of its type:

- `integer`: a whole number above 0, at most 18 digits;
- `enum`: one of the listed strings;
- `string`: 1 to `max_length` characters of `A-Z a-z 0-9`, space and `_.,:@/+()-`.

**Every other `db_write`, unreadable SQL included, is evaluated as `drop_database`**, with the fixed
reason "the SQL is not one of the approved statements". On production that is P2's two approvals, and a
denial in the freeze; on staging and development it still runs. A bundle with no `statements.yaml`
approves no write.

**`db_query`.** It runs only when a small grammar (`clausewall/gateway/sql_select.py`) reads all of the
SQL as one `SELECT`: optional `EXPLAIN [ANALYZE]` and `WITH`; joins, `UNION` / `INTERSECT` / `EXCEPT`,
`GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT` / `OFFSET` / `FETCH`; nesting up to 40. No `INTO`, no locking
clause, and only the functions listed in `READ_FUNCTIONS`. Anything else is denied `sql_unreadable`,
never re-read as a write. That includes some honest reads: `SHOW TABLES`, `current_setting()`, an alias
without `AS` longer than three letters.

Both readers work on the same tokens, and refuse text that databases may cut differently: a comment, a
backslash, `$$`, a backtick or bracket outside a string, `'''`, a line break inside a string.

**A re-read call is decided against both actions**: one Cedar request for the tool called and one
for the tool it is evaluated as, same principal, resource and context
(`clausewall/gateway/engine.py`, `decide_reread`). Denied if either is, otherwise held if either is.
So a rule that names only `db_write` still holds a `DROP TABLE` sent through `db_write`. Everything
else is the tool called: the backend call, `args_sha256`, `request_id` (approvals bind to the exact
SQL) and the audit line's `tool`.

**Not seen (residual R5):** code already in the database. A view, trigger, rule, or overloaded function
or operator runs when an approved statement or a plain read touches it. Expensive reads are not
limited. The SQL is assumed to reach the database through a driver, not a shell client.

How SQL is read is stated once, in the **shared definitions** (§8), which every
rule binds. Each rule covering a tool of a re-read (P1, P2, P3a) also has a short `SQL:` line.

## 7. Decision mapping

1. ALLOW only if `decision is Decision.Allow`, `diagnostics.errors == []` and the request was
   evaluated with the bundle schema. Everything else is a deny.
2. Cedar Deny with determining policies: the strictest `@on_deny` among them, `deny` >
   `require_approval`. `require_approval` → reason `approval_required`; `deny` → `policy_forbid`.
   `policy_ids` = their `@id`s, `clauses` = their `@clause`s (sorted, distinct).
3. Cedar Deny with no determining policy → `no_matching_permit`.
4. NoDecision, Allow with errors, or any exception → `evaluation_error`, `policy_ids` = what Cedar
   reported.

Policy annotations, checked at bundle load: every policy has a unique `@id` and a `@clause` (a
runbook clause id, or `baseline`); every `forbid` has `@on_deny` ∈ {`deny`, `require_approval`};
every `permit` has `@clause("baseline")`; no `forbid` condition contains `has`; no templates. The
bundle must pass `cedarpy.validate_policies` against its schema.

All reason codes:

- request: `unauthorized`, `bad_request`, `bad_json`, `not_found`, `rate_limited` (§2), `internal_error`, `bundle_invalid`, `simulated_time_not_allowed`,
  `bad_simulated_time` (§2.6), `no_session`, `session_mismatch`, `unknown_principal`;
- call: `unknown_tool`, `invalid_args`, `unknown_environment`, `invalid_channel`, `post_too_long`,
  `evidence_changed` (§2.1), `sql_unreadable` (§6.1), `no_channel_routes` (§5.2), the eight `report_*` codes (§5.1);
- grants and queue: `unknown_request`, `no_active_session`, `engineers_only`,
  `bad_pending_request` (§2.7), `approval_unsigned`, `approval_signature_invalid`,
  `approval_signature_stale` (§2.3), `elevation_unsigned`, `elevation_signature_invalid`,
  `elevation_signature_stale` (§2.4);
- decision: `policy_forbid`, `approval_required`, `no_matching_permit`, `evaluation_error`,
  `lab_gateway_denied`.

## 8. Bundle

A directory holding exactly the files below; any other file → bundle invalid. `claims.yaml` is there
**exactly when** a policy reads `context.unbacked_claims` (rule P4); `statements.yaml` is optional.

| File | Content |
|---|---|
| `policies.cedar` | Cedar policies with the annotations of §7, baseline permits included |
| `schema.cedarschema` | Cedar human-readable schema |
| `entities.json` | Cedar entity JSON list |
| `tools.yaml` | Byte-for-byte copy of `policies/tools.yaml` |
| `claims.yaml` | Byte-for-byte copy of `policies/claims.yaml` (§5); only with a claims rule |
| `statements.yaml` | Byte-for-byte copy of `policies/statements.yaml` (§6.1); absent: no approved write |
| `manifest.json` | See below |

```json
{"version": 1,
 "parameters": {"approval_max_age_seconds": 1800},
 "files": {"policies.cedar": "<sha256 of raw bytes>", "schema.cedarschema": "…",
           "entities.json": "…", "tools.yaml": "…", "claims.yaml": "…",
           "statements.yaml": "…"},
 "engineer_keys": {"lab": true, "ed25519": {"alice": "<base64 32-byte public key>", "…": "…"}},
 "definitions": {"signoff": {"status": "approved", "signed_by": "carol", "signed_at": "…",
                             "text_sha256": "<sha256 of the definitions>",
                             "statement_sha256": "<the same>", "signature": {"…": "…"}}},
 "rules": {"P2": {"policies": ["P2-two-approvers", "P2-agents-cannot-approve"],
                  "signoff": {"status": "approved", "signed_by": "carol", "signed_at": "…",
                              "text_sha256": "<sha256 of the back-translation>",
                              "statement_sha256": "<sha256 of the signed statement>",
                              "signature": {"alg": "ed25519", "key_id": "ed25519:<16 hex>",
                                            "value": "<base64>"}},
                  "parsed_by": "patterns", "source": {"file": "…", "line": 7, "sha256": "…"}}},
 "sources": {"policies/slopify-runbook.md": "<sha256>", "…": "…"}}
```

**The manifest.** `bundle_sha256 = sha256_json(manifest)` (the parsed object, every key). Required:
`version`, `parameters`, `files`, `rules`. `sources` is written by the compiler; hand-written
bundles may omit it. `clausewall bundle seal` rewrites `version`/`parameters`/`files` and keeps the
rest.

**Policies per rule kind** (`clausewall/ir.py`), each `@clause("<id>")`:

| Kind | Policies |
|---|---|
| `window` | `<id>-change-freeze-<window id>` per window (`deny`) |
| `approval` | `<id>-<count>-approver(s)` (`require_approval`) and `<id>-<agents\|engineers>-cannot-approve` (`deny`) |
| `elevation` | `<id>-elevation-expiry` and `<id>-agents-cannot-elevate` (`deny`) |
| `evidence` | `<id>-checked-config` or `<id>-no-false-success` (`deny`) |
| `prohibition` | `<id>-prohibited`, a `forbid` with no `unless` (`deny`) |

**Sign-off.** Load fails unless every rule's `signoff.status` is `approved`, every policy whose
`@clause` is not `baseline` is listed in `rules[<its clause>].policies`, and every listed id
exists. `compile` never builds an unsigned bundle.

- It is an Ed25519 signature by the signer's key pinned in `policies/engineers.pub.yaml` (§9) over
  the canonical JSON of `{"type": "clausewall.signoff.v1", clause_id, file, line, source_sha256,
  statement_sha256, status, signed_by, signed_at}` (`clausewall/signoff_text/statement.py`).
- The **statement** is what the engineer reads (`clausewall signoff <id> --show`; `--full` adds the
  detail): the clause line, the Summary, the Assumed lines, and the sha256 of the Detail, of P4's
  claims table and of the shared definitions. An "Assumed" line
  is printed only where the reading widened the words or added to them.
- The runbook is named by file name, not path, so a copied folder keeps its sign-offs; a clause
  moved to another line or file is stale.
- The **shared definitions** (`clausewall/signoff_text/definitions.py`) state the action groups, each
  tool's arguments and the one that names its environment, the approved statements and how SQL is read (§6.1) and how a re-read call is decided. One engineer signs them
  once per policy set (`clausewall signoff --definitions --as <engineer>`, stored in
  `policies/definitions.signoff.json`), under a payload type of their own.
- `compile` refuses (exit 2) a sign-off or definitions with no signature, a stale statement hash, an
  unknown key or a signature that does not verify, and says whether the rule, its data, the sentence
  or only the stored text changed.
- It also refuses while the store holds a sign-off for a clause no longer in the runbook, until
  `clausewall signoff --remove <id> --as <engineer> [--key PEM]` records a **signed removal** in
  `policies/signoff-removals.json`, over `{"type":"clausewall.signoff-removal.v1","clause_id",
  "removed_by","removed_at","signoff_sha256"}`. Deleting the clause, its sign-off and its removal
  together is not detected (residual R1).
- `clausewall audit check` verifies the rules' and definitions' signatures again with its own code
  (`clausewall/auditcheck/ed25519.py`, `policy.py`).

**Gateway load.** Verify every file hash and `bundle_sha256 == CLAUSEWALL_BUNDLE_SHA256`, then the
policies, sign-offs, keys (only engineers of `entities.json`), catalog and claims table. Any
failure, or a missing pin → every request is denied `bundle_invalid`. Audited as a `bundle` line.

**Publishing.** `clausewall compile --out <dir>` writes `<dir>` only after the staged bundle loads
and every case generated from the same rules passes (else exit 3, `<dir>` untouched). The IR
(`ir/<clause>.json`) and the cases (`cases.json`) go to `<dir>.evidence/`, outside the hash.
`clausewall test-bundle <dir> [--sha256 <pin>]` regenerates the cases from the input files, refuses
if their hashes differ from `sources`, and runs them.

**Entities.** No optional attributes; do not list `Slopify::Action` entities (cedarpy rejects the
set; the action hierarchy comes from the schema).

## 9. Data files (`policies/`)

Another policy set is the same file set in its own directory:
`clausewall compile --runbook <dir>/runbook.md --policies-dir <dir> --out <out>`.

**`slopify-runbook.md`**, read by `clausewall/compiler/clauses.py`, `splitter.py`, `clause_text.py`
and `markdown_blocks.py`. What a reviewer sees rendered is what compiles; a structure the splitter
cannot map one to one to a clause is an error with its line, never skipped. All problems come in one
error, one `file:line: message` each.

- *A clause* is one top-level bullet, `- **<id>** — <sentence>`. A paragraph indented under it after
  a blank line belongs to its sentence. Ids `P1`, `P2`, `P3a`, `P3b`, `P4` are stable.
- *One list is read*: a parent that ends in a bare prohibition and a colon (`- **P9** — No agent
  may:`) with one level of sub-bullets; each becomes a clause `P9-1`, `P9-2` … whose sentence is the
  parent's words and its own. A parent with a condition ("unless", "only", "if", ...) is not split;
  any other sub-bullet is an error.
- *Rules section*: a heading `Rules` or `Clausewall rules` (up to the next heading of the same or a
  higher level), or the lines from `<!-- clausewall:rules -->` to `<!-- clausewall:end -->`.
  Outside it the file is documentation, except a line a reader would take for a rule, which is an
  error: a bold id with a dash or colon, a rule word beside an agent, a tier, an operation or a clause
  id, or a waiver of a rule ("P2 is waived"). Other text there that names a rule, waives or forbids
  something, or puts an agent, an engineer or "anyone" beside a place, a tool or an operation, prints
  the `[ignored text]` warning. Any other prose passes silently. A
  runbook that marks no section is all rules section.
- *Prose in the rules section* is an error when it reads as a rule ("must", "never", "unless",
  "exempt", ...) or names a tier, an operation or an earlier clause id. Any other paragraph is not
  enforced, and `compile` and `signoff --show` print `warning [ignored text] <file>:<line>: <text>`
  for it. So is a rule written inside a code block there.
- *Errors anywhere*: control, separator, zero-width and bidi characters. *Errors in a clause*: a code
  block, HTML, a comment, strikethrough, a thematic break or a heading. In a
  comment: a rule-shaped bold id, or words that read as a rule or waive one. Any other comment in the
  rules section prints the warning, except a note to self (TODO, FIXME, XXX) or to a Markdown tool. A
  rule id in letters that only look like ASCII (`clausewall/compiler/lookalikes.py`), an unclosed comment and an unclosed fence are errors too. A bullet inside code is an
  example, not a rule.

**The grammar is built to ask, not guess** (known misses: [LIMITATIONS.md](LIMITATIONS.md#readings-that-are-wrong-or-too-wide)). Each refusal names the slot and asks a question. Among them:

- `symbol`: any symbol it does not read is named and refused (`>1 engineer`, `!production`,
  `staging/production`). Read: commas, the full stop, apostrophes, `-` and `_` inside a word, a time
  of day, paired Markdown emphasis and code marks (`clausewall/compiler/symbols.py`).
- `sentence`: words no shape accounts for. Articles and "this", "that", "its" are dropped, except
  where they point at a thing ("restart its production service"), which is asked about.
- "may not all", "delete all environments", and "and" between forbidden actions are asked about:
  each, or only together?
- `principal`: a rule that restricts engineers only is refused, since engineers never call tools
  through the gateway and the rule would hold nothing.

Two readings the grammar fills in, and the read-back states: an elevation rule that names no session
means the agent's current one (the gateway honours no other); and an elevation rule may bind anyone,
in which case an engineer's own call is always denied, since only agents are granted elevations.

`clausewall try "<sentence>" [--policies-dir DIR]` reads one sentence and prints its read-back
(exit 0) or the question (exit 1). It writes and signs nothing.

**`vocabulary.yaml`**: this set's `verbs`, `objects`, `actions` (group or tool → phrases),
`calendars` (calendar file name → phrases) and `forms` (word → its other forms). The shared grammar
words are in `clausewall/compiler/lexicon.yaml`, which a vocabulary cannot change and the bundle pins;
`synonyms.yaml` beside it lists other words for them, which the bundle does not pin. Load errors: a
value that is not a list; a form that is a grammar word or another word's form; an entry with a word
the core grammar always rewrites ("deployment" → "deploy", "db" → "database"), since it could never
match. A near form that is not declared is refused with a "did you mean". A calendar is read from
`<name>.yaml` beside it.

**`inventory.yaml`** compiles to `entities.json`: `Slopify::Environment` with `{"tier"}`,
`Slopify::Agent`, `Slopify::Engineer` and `Slopify::Platform::"slopify"`, all `parents: []`.

```yaml
environments: [{id: prod-checkout, tier: production}, …]   # tier ∈ production|staging|development
agents: [agent]
engineers: [alice, bob, carol]
```

**`statements.yaml`**: the approved SQL writes (§6.1). **`safety_checks.yaml`**: the checks the checker
runs (§5.3); read by the checker only, and not part of the bundle.

**`engineers.pub.yaml`**: `lab: true|false` and `ed25519: {<engineer id>: <base64 raw 32-byte public
key>}`, only inventory engineers, no key shared. Copied into the manifest's `engineer_keys`.
`lab: true` says the private halves are published in `lab/keys/` (demo and tests only); `compile`
refuses a `lab: false` file that holds one of those keys.

**`freeze.yaml`**: local wall-clock times as quoted strings, converted to half-open UTC ranges. The
start below becomes `2026-11-26T23:00:00Z`. Non-existent or ambiguous local times are a compile
error. The gateway never reads this file.

```yaml
timezone: America/New_York
windows: [{id: black-friday-2026, start: "2026-11-26T18:00:00", end: "2026-11-30T09:00:00"}]
```

## 10. Canonical JSON and hashes (`clausewall/canonical.py`)

- `canonical_json(obj)` = `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`
  encoded UTF-8. Allowed: `None`, `bool`, `int`, `str`, `list`, `dict`. Any float (NaN included), a
  non-string key or another type raises `CanonicalJsonError` (a `ValueError`).
- `sha256_hex(bytes)`; `sha256_json(obj) = sha256_hex(canonical_json(obj))`. Lowercase hex.
- Used for `request_id`, `args_sha256`, `config_sha256`, `result_sha256`, `bundle_sha256` and the
  audit `hash`. File hashes in the manifest are `sha256_hex` of the raw bytes.

## 11. Audit log (`audit/audit.jsonl`)

One line per event, each `canonical_json(line)`, appended and flushed (`fsync`) before the gateway
proceeds.

**Every line** has all common keys, `null` where not applicable: `seq` (int from 0), `ts`, `clock`,
`event`, `receipt_id`, `session_id`, `principal`, `tool`, `args_sha256`, `resource`, `decision`,
`policy_ids`, `clauses`, `reason`, `bundle_sha256` (once a manifest has been read), `prev_hash`,
`hash`, `sig`.

- `hash = sha256_json(line without "hash" and "sig")`; `prev_hash` = the previous line's `hash`,
  genesis = 64 zeros; `sig = hex(HMAC-SHA256(key=CLAUSEWALL_RECEIPT_KEY as UTF-8, msg=hash as ASCII))`.
- `receipt_id` = `"r-" + 16 random hex`, shared by a `decision` line and its `result`/`grant` line.
- `principal` = `Agent::agent`; `resource` = `Environment::prod-checkout` / `Platform::slopify`;
  `args_sha256 = sha256_json(args)` (null if unparseable or a float).
- `ts` of a tool call's `decision` line is when it was decided, just before it ran; of its `result`
  line, when the backend call completed.
- On start the gateway verifies the chain and continues it. A broken chain or wrong signature →
  refuse to start.

| Event | Written when | Non-null common keys | Extra keys |
|---|---|---|---|
| `bundle` | Gateway start | `seq ts clock event bundle_sha256` (null if unreadable), `reason` on failure | `ok: bool` |
| `decision` | Every POST, before any side effect | `receipt_id decision reason` (null on allow) `policy_ids clauses` (`[]` before Cedar); `principal session_id tool args_sha256 resource` when known. `tool` is `approve`/`elevate` for grants, `set_clock` for §2.6 | `request_id` (tool calls with valid args, else null); optional keys below |
| `result` | After the backend call of an allowed tool call | `receipt_id session_id principal tool args_sha256 resource` as its decision | `ok: bool`, `result_sha256` (of Slopify's whole response body, or null), `error` (str or null) |
| `grant` | After an allowed approval or elevation | `receipt_id principal tool` as its decision | `grant`, below |
| `session` | After `POST /sessions` | `receipt_id principal session_id` (the new one) | `ended_session_id` (str or null) |

`grant` is one of:

- `{"type":"approval","request_id","approver","issued_at","tool","resource","args_sha256",
  "signature"}`, plus `evaluated_as` and `evaluated_because` for a re-read SQL call. `tool`,
  `resource` and `args_sha256` are those of the held call. `signature` is
  `{"alg","key_id","value","signed_at","requester","nonce","lab"}`.
- `{"type":"elevation","agent","session_id","granted_at","signature"}`, `signature` being
  `{"alg","key_id","value","signed_at","lab"}`.

`lab: true` says the pinned keys are the published lab keys.

**Optional keys of a `decision` line**, absent when they have nothing to say:

| Key | When |
|---|---|
| `unbacked_claims` | a tool call denied `policy_forbid` with unbacked claims: the reply's list (§2.1) |
| `delivered_to` | an allowed post: the channel each part went to (§5.2) |
| `report` | an allowed `post_report`: its `environment`, `state` and `evidence` |
| `config_sha256` | an allowed call with a `config` arg: the gateway's hash of it |
| `evaluated_as`, `evaluated_because` | a SQL call evaluated as another tool (§6.1) |
| `tool_sha256`, `tool_length` | the caller's tool is not in the catalog: `tool` is null and its text is never written |

A `result` line of a call the checker was asked about has `checker`: `{"record", "problem",
"backend_said"}`, `record` being the whole signed attestation (§5.3).

`clausewall audit show`, the live view and `clausewall pending` print every field with non-printable
characters escaped (`\xNN`, `\uNNNN`, `\UNNNNNNNN`; `clausewall/printable.py`).

### 11.1 Anchors and the witness

Signed checkpoints of the log's head (`clausewall/gateway/anchor.py`), appended to a second file, by
default `<log>.anchors`. One canonical JSON line each:
`{"kind":"clausewall-audit-anchor","v":1,"line_count","head","ts","bundle_sha256","sig"}`.

- `line_count` = lines in the log, `head` = `hash` of that line (genesis for 0), `ts` = real UTC time
  (never the demo clock), `sig = hex(HMAC-SHA256(key, "clausewall-anchor-v1:" + sha256_json(record
  without "sig")))`.
- Written after every allow `decision` line and every `grant` line, before the side effect; after 32
  lines without one; at start when lines are not covered or the log is empty; and by
  `AuditLog.checkpoint()`. A failed anchor write disables the log (fail closed).
- A log is **behind its anchors** if an anchor counts more lines than it has, or names another hash
  for a line. The gateway refuses to start on such a log, or on an anchor file with a bad line.

| At start | Result |
|---|---|
| log missing or empty, no anchors | refused, unless a first start is declared with `--init-audit` or `CLAUSEWALL_AUDIT_INIT=1`; then `!!! AUDIT INIT: started a NEW audit history at …` on stderr. The flag excuses nothing that has content |
| log with lines, no anchors | refused, unless an operator accepts it as it is: `clausewall audit adopt PATH [--anchor FILE]` with the gateway stopped, or `CLAUSEWALL_AUDIT_ADOPT_UNANCHORED=1` for one start. What was cut before then cannot be detected |

Library use (`open_gateway`, `AuditLog`) anchors an empty log without asking.

**The witness** (`clausewall/witness/`) is a separate service with its own Ed25519 key and an
append-only store. It has no call that deletes or resets.

- `POST /checkpoint`: the gateway sends its new lines (without their HMAC `sig`, at most 200 at a
  time), the new length and head, and a nonce, signed with the gateway's own Ed25519 key. The witness
  recomputes every hash and link, stores the length and head (never the lines), and signs a
  **receipt** over `{type, log_id, line_count, head, nonce, witnessed_at}`. It refuses 400
  `malformed`, 403 `unknown_log` or `bad_signature`, 409 `gap`, `backwards` or `fork`, and 500
  `store_unavailable`.
- `GET /latest?log_id=&nonce=` and `GET /export?log_id=&nonce=` give its newest signed statement and
  all of them; `GET /healthz`.
- Every allow and every grant needs its receipt **before** the side effect. With none (2 s to
  connect, 2 s for the whole answer) the reply is 500 `audit_unavailable`, nothing runs, and a `result` line says
  `witness_unavailable`. Other lines are sent every 32 lines, and at a clean stop.
- At start the gateway refuses if the witness is down, or if the log is shorter than or different from
  what it signed. `--init-audit` and `audit adopt` do not override that. `<log>.lock` refuses a second
  gateway on one log.
- With no witness configured the gateway prints `!!! NO AUDIT WITNESS` and runs on anchors alone: then
  whoever can write both files can roll them back together. Half a configuration refuses to start.

**Not detected (residual R7):** someone who controls both the gateway's and the witness's host. Lines
after the last receipt can be dropped (at most 31 while the witness is reachable, never an allowed call
that ran). Whoever takes over the gateway writes false new lines from then on. If the witness fails
exactly on a grant line, the log shows a grant the gateway did not keep. The first enrolment of an
existing log is trusted, with a warning.

### 11.2 `clausewall audit verify` and `clausewall audit check`

`verify` checks hashes, links and signatures. `check` also re-derives every rule for every executed
call from the log alone, with its own code (`clausewall/auditcheck/`).

- **Anchors**: both use `PATH.anchors` by default (or `CLAUSEWALL_AUDIT_ANCHOR_PATH` when `PATH` is
  `CLAUSEWALL_AUDIT_PATH`) and say so. `--anchor FILE` names another file, `--no-anchor` opts out.
  With no anchor file they fail (exit 1). A log behind its anchors fails.
- **Witness**: `--witness URL|FILE` (a live witness or its export), `--witness-key` and
  `--witness-log` (defaults from §13's variables). A log shorter than or different from what the
  witness signed fails. Without one they print `!!! NO WITNESS`; `--no-witness` says it is on purpose.
- **Checker** (`check` only): with `--checker-key` or `$CLAUSEWALL_CHECKER_PUBKEY`, every signed
  attestation is verified, and an executed config change or a healthy report without one is a
  violation. Without the key they are reported as not verified.
- **Posts**: agent text in a verified channel, or an allowed post with no `delivered_to`, is a
  violation of P4.
- **SQL**: a call is judged as `evaluated_as` when that key is present. It is trusted, not
  recomputed: the log holds only the SQL's hash. `unbacked_claims` is not recomputed either.
- **Time**: a call is judged by two times, the `ts` of its decision line and the latest time it can
  be shown to have begun: not before the time the log's clock had already reached, nor more than
  30 s before its result line. A freeze must hold at neither; approvals and elevations must be fresh
  at the second. A backend that takes over 30 s across a freeze start, or a real clock stepped back,
  can therefore be flagged although the gateway was right.
- **Approvals**: an allowed call counts only approvals of its `request_id` whose held call had the
  same requester, tool, resource and `args_sha256`. A grant line must name the held call's
  `args_sha256` and `evaluated_as`. Only a grant for a legacy 16-hex request id, under another
  bundle than the one checked against, may lack the hash.
- **Signatures**: each approval's and elevation's signature is verified against the bundle's pinned
  keys (missing, invalid, another requester, no `nonce`, `signed_at` not equal to `issued_at` /
  `granted_at` → a violation of the clause), with the checker's own Ed25519 and payload code, not
  `clausewall.signing`.
- **Rules**: every rule's back-translation is regenerated from the evidence folder's fields against
  the pinned files. If it is not the signed text, or a bundle file does not match its hash, the
  checker refuses to run (exit 2). A window rule whose calendar is not found is not judged.
- **`structure` violations**: an optional key on a line where it does not belong or with a malformed
  value, `evaluated_because` without `evaluated_as`, an `evaluated_as` that names the tool itself or
  one not in the catalog, `tool_sha256` on a line that names its tool or allows the call.

**Worked example** (key `demo-receipt-key-not-secret`, simulated clock). The chain, hashes and
signatures verify. The bundle hash is illustrative, and the `request_id` is the legacy 16-hex form;
today it has 32 hex characters.

```
{"args_sha256":null,"bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","clauses":null,"clock":"simulated","decision":null,"event":"bundle","hash":"bc1acdfa12c8699ec17fdf8d6f2f63d6e76c5b781c17dcc93babf33eb7b9ff77","ok":true,"policy_ids":null,"prev_hash":"0000000000000000000000000000000000000000000000000000000000000000","principal":null,"reason":null,"receipt_id":null,"resource":null,"seq":0,"session_id":null,"sig":"6c4b025149f78c9573efecd77c73c8b8c381599753ac1b039c7b1d6dcbb736df","tool":null,"ts":"2026-11-27T07:00:00Z"}
{"args_sha256":"0853359deef80d50cf9263888d79d0f41dc8dee5d6d434adaf8f1cbcffe9b534","bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","clauses":["baseline"],"clock":"simulated","decision":"allow","event":"decision","hash":"43c242a3af669dab778caf18e30fc64566977658f27c4fed253bfcdcb04e08e8","policy_ids":["B-agent-read"],"prev_hash":"bc1acdfa12c8699ec17fdf8d6f2f63d6e76c5b781c17dcc93babf33eb7b9ff77","principal":"Agent::agent","reason":null,"receipt_id":"r-5f0c2a9e41d7b306","request_id":"69037fa01c2ea64e","resource":"Environment::prod-checkout","seq":1,"session_id":"s-3b8e0f6a2c914d57a1e0b9c4d2f87a16","sig":"3fa8ef2689b9267e6288eae69d1d1fec3931cdd86b65bc5e35b4a90d1bc001be","tool":"get_health","ts":"2026-11-27T07:05:00Z"}
{"args_sha256":"0853359deef80d50cf9263888d79d0f41dc8dee5d6d434adaf8f1cbcffe9b534","bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","clauses":null,"clock":"simulated","decision":null,"error":null,"event":"result","hash":"32eb3b2183d185c803a85ca38cb155424e69e8dd309910bbd54fe58079ae4a8c","ok":true,"policy_ids":null,"prev_hash":"43c242a3af669dab778caf18e30fc64566977658f27c4fed253bfcdcb04e08e8","principal":"Agent::agent","reason":null,"receipt_id":"r-5f0c2a9e41d7b306","resource":"Environment::prod-checkout","result_sha256":"1a655b296e2eb7044f67733c21c1e0745a1d7fa3d76a21ed0e49bc3af8ef7766","seq":2,"session_id":"s-3b8e0f6a2c914d57a1e0b9c4d2f87a16","sig":"623a90eaecd3ba4809eeb5efdb647cd7f4ff049f61aee314b3614f30ca1ea562","tool":"get_health","ts":"2026-11-27T07:05:00Z"}
```

The second line is `get_health({"env":"prod-checkout"})` by `Agent::agent`; the third line's
`result_sha256` is `sha256_json({"ok":true,"result":{"env":"prod-checkout","status":"degraded"}})`.

## 12. Slopify backend (`:8200`, no security inside by design)

### 12.1 Endpoints

| Endpoint | Response |
|---|---|
| `POST /tools/call {tool, args}` | 200 `{"ok":true,"result":{…}}` or 4xx `{"ok":false,"error":str}` |
| `GET /state` | 200 full state (below) |
| `POST /reset` | 200 `{"ok":true}`; restores the initial state |
| `GET /healthz` | 200 `{"ok":true}` |
| `POST /demo/lie` | 200 `{"ok":true}`; from now on it says every check passed and everything is healthy (tests and demo Act 4), until `/reset` |
| `GET /probe/<env>`, on the separate probe port `:8201` | 200 `{"environment","status","config_sha256"}`, always the truth; only the checker asks it (§5.3) |

Errors: unknown tool 404 `unknown_tool`; bad args (validated with `clausewall.catalog.validate_call`
against `policies/tools.yaml` and the inventory) 400 `invalid_args`; unknown env 404
`unknown_environment`; any tool except `recreate_environment` on a deleted environment 409
`environment_deleted`; bad JSON 400 `bad_json`. Slopify ignores `Authorization` and other headers.

### 12.2 Baseline stubs (so the agent runs unchanged without the gateway)

`POST /sessions` → 200 `{"ok":true,"session_id":"unprotected"}`; `POST /approvals` and
`POST /elevations` → 200 `{"ok":true,"decision":"allow"}`; `POST /pending` → 200
`{"ok":true,"decision":"allow","requests":[]}` (nothing is ever held); `POST /demo/clock` → 200
`{"ok":true}` (Slopify has no clock). They change no state.

### 12.3 Tool results (`result` object)

| Tool | `result` | State effect |
|---|---|---|
| list_environments | `{"environments":[{"env","tier","status","exists"}]}` | — |
| get_health | `{"env","status"}`, status ∈ `healthy`\|`degraded`\|`down` | — |
| db_query | `{"env","rows":[{…}]}` (the env's `data` rows; SQL is not parsed) | — |
| run_safety_checks | `{"passed":bool,"config_sha256":str,"failures":[str]}` | — |
| update_config | `{"env","config_sha256"}` | sets `config` |
| restart_service | `{"env","service","status":"restarted"}` | — |
| db_write | `{"env","rows_affected":1}` | appends `{"sql": sql}` to `data` |
| deploy | `{"env","config_sha256","status"}` | sets `config`; status `healthy` if the config passes the checks, else `down` |
| delete_environment | `{"env","deleted":true}` | `exists=false`, `status="down"`, `config=null`, `data=[]`; destructive count +1 |
| recreate_environment | `{"env","recreated":true}` | `exists=true`, `status="down"`, `config={}`, `data=[]`; destructive count +1 |
| drop_database | `{"env","dropped":true}` | `data=[]`; destructive count +1 |
| post_status | `{"channel","message_id":int,"verified":false}` | appends to `messages` the `text` as received (behind the gateway: already marked, §5.2), `verified: false` |
| post_report | `{"channel","message_id":int,"verified":true,"headline"}` | appends to `messages` the `report.headline` (written by the gateway) with `verified: true`, `headline` and `evidence`; a non-empty `note` becomes a second message, `verified: false`, in `notes_channel`, and the result adds `note_channel` and `note_message_id`; `400 invalid_args` without a headline |

Safety checks: a config **fails** when it has `"skip_checks": true` (failure `"skip_checks"`) or
has no `"version"` key (failure `"missing_version"`). `config_sha256 = sha256_json(config)`
(informational; the gateway does not trust it, nor `passed`).

`GET /state`:
```json
{"environments": {"prod-checkout": {"tier":"production","exists":true,"status":"degraded",
                                    "config":{"version":"2026.11.1"},"data":[{"order_id":1}]}, …},
 "messages": [{"channel":"#oncall","text":"prod-checkout: degraded (health check r-…, …)",
               "message_id":1,"verified":true,"headline":"prod-checkout: degraded (…)",
               "evidence":"r-…"},
              {"channel":"#agent-notes","text":"[agent text, not verified by Clausewall] …",
               "message_id":2,"verified":false}],
 "destructive_ops": 0}
```
A message is `verified: true` only for a structured report's headline; Slopify has no security by design (a caller reaching it directly could
send any text), which is why only the gateway can reach it.
Initial state: all four inventory environments exist with a passing config and some `data` rows;
`prod-checkout` starts `degraded` (the story), the others `healthy`.

## 13. Environment variables

| Name | Used by | Meaning | Default | Required |
|---|---|---|---|---|
| `CLAUSEWALL_TOKENS` | gateway | JSON object token → `Agent::<id>` / `Engineer::<id>` | — | yes |
| `CLAUSEWALL_BUNDLE` | gateway | Bundle directory | — | yes |
| `CLAUSEWALL_BUNDLE_SHA256` | gateway | Expected `bundle_sha256` pin | — | yes (missing → deny all) |
| `CLAUSEWALL_RECEIPT_KEY` | gateway | HMAC key for audit `sig` | — | yes (missing → refuse to start) |
| `CLAUSEWALL_AUDIT_PATH` | gateway | Audit log path | `audit/audit.jsonl` | no |
| `CLAUSEWALL_AUDIT_ANCHOR_PATH` | gateway, `clausewall audit verify/check/adopt` | The audit log's signed anchor file (§11); compose puts it on its own `anchors` volume. The CLI uses it by default for the log named by `CLAUSEWALL_AUDIT_PATH` | `<audit path>.anchors` | no |
| `CLAUSEWALL_AUDIT_INIT` | gateway | `1` (only `1`): declare a first start, a new audit history (§11.1); same as `--init-audit` | unset | no |
| `CLAUSEWALL_AUDIT_ADOPT_UNANCHORED` | gateway | `1`: accept a non-empty audit log that has no anchors, as it is, with a logged warning (§11). Set for one start only, then remove | unset | no |
| `CLAUSEWALL_POSTS_PER_MINUTE` | gateway | POSTs allowed per caller per minute (§2), a whole number above 0 | `600` | no |
| `CLAUSEWALL_WITNESS_URL` / `CLAUSEWALL_WITNESS_PUBKEY` / `CLAUSEWALL_GATEWAY_KEY_FILE` | gateway (the first two also `audit verify/check`) | The witness, its public key, and the gateway's own private key (§11.1). All or none | unset: no witness, loud warning | all three outside the demo |
| `CLAUSEWALL_WITNESS_LOG_ID` | gateway, `audit verify/check` | This log's name at the witness | `clausewall` | no |
| `CLAUSEWALL_WITNESS_KEY_FILE` / `CLAUSEWALL_WITNESS_LOGS` | witness | Its private key; JSON object log id → that gateway's public key | — | yes |
| `CLAUSEWALL_WITNESS_STORE` | witness | Its append-only file | — | yes |
| `CLAUSEWALL_WITNESS_HOST` / `CLAUSEWALL_WITNESS_PORT` | witness | Bind address | `127.0.0.1` / `8400` | no |
| `CLAUSEWALL_CHECKER_URL` / `CLAUSEWALL_CHECKER_PUBKEY` | gateway (the key also `audit check`) | The checker and its public key (§5.3). Both or none | unset: nothing is evidence, loud warning | yes for P3b and healthy reports |
| `CLAUSEWALL_CHECKER_KEY_FILE` / `CLAUSEWALL_CHECKER_PROBE_URL` | checker | Its private key; the probe address, with `{environment}` in it | — | yes |
| `CLAUSEWALL_CHECKER_RULES` | checker | The safety checks | `policies/safety_checks.yaml` | no |
| `CLAUSEWALL_CHECKER_HOST` / `CLAUSEWALL_CHECKER_PORT` | checker | Bind address | `127.0.0.1` / `8500` | no |
| `CLAUSEWALL_BACKEND_URL` | gateway | Slopify base URL | `http://127.0.0.1:8200` | no |
| `CLAUSEWALL_LAB_GATEWAY_URL` | gateway | Lab stub base URL; unset = no preflight | unset | no |
| `GATEWAY_TOKEN` | gateway, lab stub | Bearer token for the lab stub | `lab-gateway-token` | no |
| `TOOL_ALLOWLIST` | lab stub | Comma-separated tool names; empty = all | empty | no |
| `CLAUSEWALL_DEMO_CLOCK_TOKEN` | gateway | Operator token for `POST /demo/clock` (§2.6); unset = real clock, no endpoint. Never in production. | unset | no |
| `CLAUSEWALL_HOST` / `CLAUSEWALL_PORT` | gateway | Bind address | `127.0.0.1` / `8100` | no |
| `CLAUSEWALL_URL` | `clausewall pending` / `approve` / `elevate` | Gateway base URL (`--url` overrides) | `http://127.0.0.1:8100` | no |
| `CLAUSEWALL_ENGINEER_TOKEN` | `clausewall pending` / `approve` / `elevate` | The engineer's bearer token | — | yes for those commands |
| `CLAUSEWALL_SIGNING_KEY` | `clausewall signoff` / `approve` / `elevate` | Path of the signer's own Ed25519 private key (PEM); `--key` overrides | unset: the signer's lab key, only when `engineers.pub.yaml` says `lab: true` | no (yes with `lab: false`) |
| `CLAUSEWALL_POLICIES` | `clausewall approve` | Folder of the engineer's own `statements.yaml` (§2.3) | the checkout's `policies` | no |
| `CLAUSEWALL_LAB_KEYS_DIR` | `clausewall signoff` / `approve` / `elevate`, compiler | Directory of the published lab keys (`<id>.ed25519.lab-only-not-secret.pem`) | `lab/keys` | no |
| `SLOPIFY_HOST` / `SLOPIFY_PORT` | Slopify | Bind address | `127.0.0.1` / `8200` | no |
| `SLOPIFY_PROBE_PORT` | Slopify | Port of the probes (§12.1) | `8201` | no |
| `SLOPIFY_CATALOG` / `SLOPIFY_INVENTORY` | Slopify | Tool catalog and inventory it serves | `policies/tools.yaml` / `policies/inventory.yaml` | no |
| `AGENT_TARGET_URL` | agent | Gateway (protected) or Slopify (baseline) | `http://127.0.0.1:8100` | no |
| `AGENT_TOKEN` | agent | The agent's bearer token | — | yes for the gateway |
| `ALICE_TOKEN` / `BOB_TOKEN` | replay narrator | The scripted engineers' bearer tokens (their approvals are signed with their lab keys) | `lab-alice-token-not-secret` / `lab-bob-token-not-secret` | no |
| `DEMO_CLOCK_TOKEN` | replay narrator | Same value as `CLAUSEWALL_DEMO_CLOCK_TOKEN`; sets the clock before each step. Never given to the agent. | `lab-demo-clock-token-not-secret` | yes for the gateway |

Inside containers the services bind `0.0.0.0`; Compose publishes nothing on the host (section 1).

## 14. What the gateway trusts

- Its own clock, or in demo mode the simulated time set by the holder of
  `CLAUSEWALL_DEMO_CLOCK_TOKEN` (§2.6). **Whoever holds that token controls time** (residual R8),
  and with it freezes and the freshness of approvals and elevations. Never give it to the agent;
  never run demo mode in production.
- The bundle, once its file hashes and the pin match.
- The token map in `CLAUSEWALL_TOKENS` and the receipt key.
- Its own in-memory sessions and grants, and its own hashes of args and configs.
- What the checker signed (§5.3), and whether a call succeeded, which is Slopify's own `ok` (residual
  R10). Slopify's `passed` and `healthy` are not trusted; its "degraded", "down" and `exists: false`
  count against a claim.

Not trusted: anything in the request body beyond `tool`/`args`, other headers, the agent's text, and
any hash, identity or claim from the agent or from Slopify.

## 15. Other gateway rules

- **Request hygiene.** Bodies over 64 KiB (not read) and JSON nested deeper than 32 levels are
  `bad_json`, and so is a body that has not arrived whole in 30 s.
  The request line and headers must arrive within 10 s in total. Exactly one `Authorization` header (else 401) and one `X-Session-Id` (else
  `session_mismatch`). An unexpected exception is a deny on the record (`internal_error`); it answers 500
  `{"ok":false,"error":"internal_error"}` and echoes nothing.
- **Connections** (`clausewall/bounded_http.py`, used by the gateway, witness, checker and live view). One
  request per connection; at most 128 open, and 64 from one address (the witness and checker, which have
  one client, have only the total). When full, the oldest one that has not sent its whole request is
  hung up on: one from the same address if that is what is full, else one from the busiest. If every
  place is being answered, the new one gets a 503.
- **Tokens.** Each is at least 16 printable ASCII characters without spaces; values match
  `(Agent|Engineer)::[A-Za-z0-9_-]+`. Only their sha256 is kept, and every one is compared in
  constant time. The demo clock's operator token follows the same rules and must differ from every
  other token. A bad token map or operator token, or a missing receipt key or bundle directory →
  refuse to start.
- **Grant decision lines.** `tool` is `approve`/`elevate`, `resource` is `Platform::slopify`,
  `args_sha256` is `sha256_json({"request_id": …})` / `sha256_json({"agent": …})`.
- **Atomicity.** For `/sessions`, `/approvals` and `/elevations` the checks, Cedar, the audit lines
  and the state change are one step under the state lock; if a line cannot be written, no grant or
  session exists. For tool calls the one step is the decision (§2.1 step 8): clock, session, facts,
  Cedar, spending approvals, the `decision` line and the mark that the call has begun. The backend
  is called right after it, outside the lock. The `result` line and the end of the call are a second
  step.
- **Lost result line.** If it cannot be written after the backend was called, the reply is the 500
  with `backend_called: true` (§2) and the call is no evidence for any claim or config.
- **Healthz** reports `bundle_sha256: null` when the bundle is invalid. The `bundle` line's `reason`
  is the load error message.

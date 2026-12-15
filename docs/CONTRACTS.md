# Clausewall contracts

The interfaces three work streams build against: **gateway** (PEP runtime), **compiler**
(runbook → bundle) and **Slopify + agent** (mock backend and the scripted agent). If code and this
file disagree, this file wins until it is changed on purpose.

| Stream | Read first |
|---|---|
| Gateway | §2 §3 §4 §5 §6 §7 §8 §10 §11 |
| Compiler | §5 §6 §7 §8 §9 §10 |
| Slopify + agent | §1 §2.1 §3 §6 §9 §12 |

Shared code: `clausewall/canonical.py` (§10) and `clausewall/catalog.py` (§6).
Golden files: `tests/golden/bundle/schema.cedarschema`, `tests/golden/bundle/entities.json`.

## 1. Topology and ports

```
agent ──► Clausewall gateway :8100 ──► (optional preflight) lab mcp-gateway stub :8090
                    │
                    └──► Slopify backend :8200   (internal network; only the gateway reaches it)
```

- Unprotected baseline = the agent pointed straight at Slopify (`:8200`). Slopify speaks the same
  `POST /tools/call` contract and accepts the gateway-only endpoints as no-ops (§12.2), so the agent
  code is identical in both modes.
- Run locally, the services bind `127.0.0.1` by default. In Compose, both networks are internal
  and nothing is published on the host; only the gateway joins `backend` (Slopify, lab stub) and
  `agents` (the runner).
- **Lab preflight** (optional, on when `CLAUSEWALL_LAB_GATEWAY_URL` is set): after Cedar allows a
  tool call and before the decision line is written, the gateway sends
  `POST {CLAUSEWALL_LAB_GATEWAY_URL}/tools/call` with `Authorization: Bearer $GATEWAY_TOKEN` and body
  `{"tool", "args"}`, timeout 5 s. Only HTTP 200 with `"ok": true` passes. Anything else (403,
  other status, timeout, bad JSON, or an exception in the gateway's preflight call) turns the
  decision into `deny`, reason `lab_gateway_denied`, with its decision line like any deny.
  The stub's `TOOL_ALLOWLIST` (comma-separated tool names) is a second compile target.

## 2. Gateway HTTP API (`:8100`)

Every `POST` that reaches a handler writes exactly one `decision` audit line (§11), including 401,
400 and 404. Allowed tool calls add a `result` line; allowed grants add a `grant` line; a new
session adds a `session` line; a clock set (§2.6) and a look at the queue (§2.7) are their
`decision` line alone. `GET /healthz` is not audited.

Common request headers:

| Header | Meaning |
|---|---|
| `Authorization: Bearer <token>` | Identity (§3). Required on every POST. |
| `X-Session-Id: <session_id>` | Required on `/tools/call` only (§3). |
| `X-Simulated-Time` | Never honoured: any request carrying it is denied `simulated_time_not_allowed` (§4). |

Common errors (same bodies as the lab stub):

| Status | Body | When |
|---|---|---|
| 401 | `{"error":"unauthorized"}` | Missing or unknown bearer token |
| 400 | `{"error":"bad_json"}` | Body is not valid JSON or not a JSON object |
| 404 | `{"error":"not_found"}` | Unknown path |
| 500 | `{"ok":false,"error":"audit_unavailable"}` | The audit line could not be written. Nothing was executed. |
| 500 | `{"ok":false,"decision":"allow","receipt_id","error":"audit_unavailable","backend_called":true}` | The backend was called but its `result` line could not be written (§15). |

### 2.1 `POST /tools/call`

Request: `{"tool": str, "args": object}`.

| Outcome | Status | Body |
|---|---|---|
| allow, backend ok | 200 | `{"ok":true,"decision":"allow","receipt_id","result":<backend "result">}` |
| allow, backend failed | 502 | `{"ok":false,"decision":"allow","receipt_id","error":str}` |
| deny | 403 | `{"ok":false,"denied":true,"decision":"deny","tool","receipt_id","reason","policy_ids":[...],"clauses":[...]}` |
| require_approval | 403 | same as deny with `"decision":"require_approval"` and `"request_id"` |

A deny from Cedar (`reason` `policy_forbid`) of a call whose unbacked-claims fact (§5, rule P4)
is non-empty adds `"unbacked_claims"`: one `{"claim","kind","missing"}` per unbacked claim id,
sorted by claim, e.g.
`[{"claim":"checks_green","kind":"check","missing":"no passing safety check"},{"claim":"restored","kind":"outcome","missing":"no healthy reading by the gateway after the last change"}]`.
`kind` is the claim's kind in the bundle's claims table; `missing` is a fixed text per kind
(`outcome`: "no healthy reading by the gateway after the last change", `action`: "no executed
action through the gateway", `check`: "no passing safety check"; the pseudo-claim
`unreadable_post`, kind `null`: a fixed text asking for plain ASCII, §5). Claim ids and these
texts only: nothing the agent wrote is echoed back. Every other reply has no `unbacked_claims` key.

A call the gateway evaluated as another catalog tool (SQL, §6.1) adds `"evaluated_as": "<tool>"` and
`"evaluated_because": "<keywords>"` (what decided it: `"DROP"`, `"DELETE with no WHERE"`,
`"ALTER ... RENAME"`, `"INSERT, INTO"`, ...) to every reply above (200, 502 and 403); no other reply
has the keys.

"Backend failed" = non-200 from Slopify, `"ok": false`, a body that is not canonicalizable JSON,
a connection error/timeout (10 s), or any exception in the gateway's backend call. `error` is
Slopify's `error` string or `backend_unreachable` (no answer, including an exception) /
`bad_backend_response`. A failed backend call still gets its `result` line (`ok: false`); when
the call raised, that line's `error` is `backend_unreachable: <exception class>` (the 2026-12-15 review: recorded, not swallowed) while the reply still says only `backend_unreachable`. A preflight
or backend call that raises, and an unreadable `entities.json` (no tiers), also write one stderr
line `clausewall gateway: <where> failed closed: <Class>: <message ≤160 chars>`.

Processing order (the first failing step decides; every step's deny has `policy_ids: []`,
`clauses: []` unless it came from Cedar):

1. Auth → 401. 2. JSON → 400. 3. Bundle valid (§8) else deny `bundle_invalid`.
4. Clock (§4): an `X-Simulated-Time` header → deny `simulated_time_not_allowed`.
5. Session (§3) else deny `no_session` / `session_mismatch`.
6. Catalog (§6): deny `unknown_tool` / `invalid_args` / `unknown_environment`; for `db_write` /
   `db_query`, the SQL is read (§6.1): Cedar is asked about the tool it is equivalent to (same
   resource), or the call is denied `sql_unreadable`.
7. Principal entity exists in `entities.json` else deny `unknown_principal`.
8. Build context (§5), evaluate Cedar, map (§7). If the result is allow and
   `fresh_approver_count > 0`, the request's approvals and its pending mark are **consumed** in the
   same atomic step (approvals are single use, §3).
9. If allow and preflight on: preflight (§1).
10. Write the `decision` line. If require_approval, remember `request_id` as pending (§3).
11. If allow: call Slopify `POST /tools/call` with the same `{tool, args}`, write the `result` line,
    respond.

`request_id` = first 32 hex chars (128 bits) of `sha256_json({"principal": <principal string>,
"tool": tool, "args": args})`. Principal string format is `Agent::agent` / `Engineer::alice`. The
same call retried gets the same `request_id`, so it finds its approvals. The id only finds them:
approvals count (`fresh_approver_count`, §5) only when the call held under that id is exactly this
call: same requester, tool, resource and full `args_sha256`. A different call whose id collides
with a held one (red-team finding: with free-text SQL a collision of the former 16-hex, 64-bit id
was ~2^32 hashes away) gets no approvals, and holding it replaces the held record with no
approvals, so the displaced call's approvals are gone too (fail closed).

### 2.2 `POST /sessions`

Body `{}` (ignored; must still be a JSON object). Any authenticated principal; steps 1–4 of §2.1
apply. Response 200 `{"ok":true,"session_id":"s-<32 hex>"}`.
Ends the principal's previous session (if any). Audit: `decision` line with tool `null`,
decision `allow`, then a `session` line.

### 2.3 `POST /approvals`

Body `{"request_id": str, "signature": {"signed_at": str, "value": str, "alg"?: "ed25519",
"key_id"?: str}}`. Steps 1–4 of §2.1, then: `request_id` must be pending (returned by an
earlier `require_approval`), else deny `unknown_request`. Then Cedar evaluates action
`approve` on `Slopify::Platform::"slopify"` (§5 context for grant actions); Cedar's deny comes
first (an agent is denied `policy_forbid`, signed or not). Then the **signature** (residual R1:
the bearer token alone approves nothing; `clausewall/gateway/approval_signature.py`): base64
Ed25519 by the key pinned for the approver in the manifest's `engineer_keys` (§8) over the
canonical JSON of `{"type": "clausewall.approval.v2", request_id, approver, requester, tool,
resource, args_sha256, evaluated_as, nonce, bundle_sha256, signed_at}`, every field but the
approver, `bundle_sha256` and `signed_at` taken from the gateway's own held record (§2.7;
`nonce`: 32 random hex drawn anew at every hold of the request, so a signature for an earlier hold
never counts), `bundle_sha256` the loaded bundle's (a signature replayed to another bundle never
counts). Missing, or no key pinned for the approver →
deny `approval_unsigned`; not verifying → `approval_signature_invalid`; `signed_at` before the
call was held, after the gateway clock, or more than 300 s older than it →
`approval_signature_stale`. The client signs with the `viewer`, `gateway_time` and
`bundle_sha256` of its `POST /pending` reply (§2.7).
Allow → record `{request_id, approver: <engineer id>, issued_at: <signed_at>}` (an approval counts
from when it was signed, so a replayed signature never refreshes it), write a `grant`
line naming the held request's tool and resource and carrying the signature (§11), respond 200
`{"ok":true,"decision":"allow","receipt_id","request_id","approver","issued_at","request"}` where
`request` is the held request as §2.7 shows it, this approval included: the reply echoes exactly
what was approved. Deny → 403 deny body with `"tool":"approve"`. The same engineer approving twice
is stored twice but counts once (§5). Engineers look before they approve (§2.7); the CLI
`clausewall approve <id>` does it for them, asks on a terminal (`--yes` for scripts, refused
over cut args unless `--full`) and signs the record it showed with `--key`, else
`$CLAUSEWALL_SIGNING_KEY`, else (lab key file only) `lab/keys/<engineer>.ed25519.lab-only-not-secret.pem`.
It signs only what it checked itself (exit 1, nothing approved, otherwise): args shown whole
(`args_truncated` false) whose `sha256_json` is `args_sha256`; `resource` is
`Environment::<environment>` (or `Platform::slopify` when `environment` is null); and
`evaluated_as`/`evaluated_because` are what `clausewall.gateway.sql_reading` reads from those args
on the engineer's machine. `pending`, `approve` and `elevate` send the token only to an `https`
URL or plain `http` to `localhost`, `127.0.0.1`, `::1` or the compose service `gateway`
(`--insecure-http` overrides).

### 2.4 `POST /elevations`

Body `{"agent": str, "signature": {"signed_at": str, "value": str, "alg"?: "ed25519",
"key_id"?: str}}` (`agent`: an agent id, e.g. `"agent"`). Steps 1–4, then: the agent must exist
in `entities.json` else deny `unknown_principal`; it must have a current session else deny
`no_active_session`. Then Cedar evaluates `elevate` on `Platform::"slopify"` (an agent is denied
`policy_forbid`, signed or not). Then the **signature** (residual R1, the 2026-12-14 review: the bearer
token alone elevates nothing; `clausewall/gateway/approval_signature.py`): base64 Ed25519 by the
key pinned for the engineer over the canonical JSON of `{"type": "clausewall.elevation.v1",
agent, session_id, engineer, bundle_sha256, signed_at}` (`session_id` the agent's current one,
`engineer` the caller's id, `bundle_sha256` the loaded bundle's). Missing, or no key pinned for the
engineer → deny `elevation_unsigned`; not verifying (another engineer's key, an earlier session,
another bundle) → `elevation_signature_invalid`; `signed_at` after the gateway clock, more than
300 s older than it, or not later than this engineer's previous elevation of this session (the
same signature replayed) → `elevation_signature_stale`. The client signs with the `viewer`,
`gateway_time`, `bundle_sha256`, `agent` and `session_id` of `POST /pending {"agent"}` (§2.7);
`clausewall elevate <agent> [--key]` does it (keys as for `approve`). Allow → record `{agent,
session_id, granted_at: <signed_at>}` (it counts from when it was signed), write a `grant` line
carrying the signature (§11), respond 200
`{"ok":true,"decision":"allow","receipt_id","agent","session_id","granted_at"}`. Deny → 403 deny
body with `"tool":"elevate"`.

### 2.5 `GET /healthz`

200 `{"ok": true, "bundle_ok": bool, "bundle_sha256": str|null}`.

### 2.6 `POST /demo/clock` (demo mode only)

Exists only when `CLAUSEWALL_DEMO_CLOCK_TOKEN` is set; otherwise the path is unknown like any other
(401 for a token not in `CLAUSEWALL_TOKENS`, else 404 `not_found`, audited). Body
`{"now": "YYYY-MM-DDTHH:MM:SSZ"}`. Order: the bearer token must be the operator token (§15), else
401 `unauthorized` — every principal of `CLAUSEWALL_TOKENS`, the agent included, is refused, and
the line names it; JSON → 400; an `X-Simulated-Time` header → deny `simulated_time_not_allowed`;
the body must be exactly `{"now"}` with a real date in that format, else deny `bad_simulated_time`.
The bundle is not consulted. Allow → the gateway's simulated time becomes `now` (§4), respond 200
`{"ok":true,"decision":"allow","receipt_id","now"}`. Audit: one `decision` line, principal
`Operator::demo-clock`, tool `set_clock`, resource `null`, `args_sha256 = sha256_json(body)`;
an allowed set is stamped `ts = now`, `clock = "simulated"`, under the state lock with the change.

### 2.7 `POST /pending` (engineers only)

What is held for approval, so no engineer approves blind. Body `{}` (newest first, at most 50),
`{"request_id": str}` (that one, else deny `unknown_request`), or `{"request_id": str, "full":
true}` (that one with its args whole, however long; `full` that is not a boolean, or `true` with no
`request_id`, is denied `bad_pending_request`), or `{"agent": str}` alone (that agent's current
session, for an elevation to sign, §2.4: `unknown_principal` / `no_active_session` otherwise;
`agent` with any other key, or not a string, is `bad_pending_request`). Steps 1–4 of §2.1, then the
principal must be an `Engineer` (else deny `engineers_only`: agents never see the queue) that
exists in `entities.json` (else `unknown_principal`). No Cedar action is evaluated. Audit: one
`decision` line, tool `list_pending`, resource `Platform::slopify`,
`args_sha256 = sha256_json(body)` (`{}`, `{"request_id"}`, `{"request_id","full"}` or `{"agent"}`), nothing else. Response 200
`{"ok":true,"decision":"allow","receipt_id","viewer","gateway_time","bundle_sha256","requests":[…]}`
(`viewer`: the engineer id asking, `gateway_time`: the gateway clock, `bundle_sha256`: the loaded
bundle's; what an approval or elevation signs, §2.3, §2.4), with `{"agent"}` also `"agent"` and
`"session_id"` (and `requests` empty), each request:

| Field | Value (all from the gateway's own records, never from the agent's words) |
|---|---|
| `request_id`, `requester` | the id (§2.1) and `Agent::agent` |
| `tool`, `resource`, `environment`, `tier` | as validated against the catalog and `entities.json`; `environment`/`tier` null for `Platform::slopify` (tier also null if it could not be read from the verified bundle) |
| `evaluated_as`, `evaluated_because` | for a SQL call evaluated as another tool (§6.1), that tool (`drop_database`) and the keyword(s) that decided it (`DELETE with no WHERE`); null for every other call |
| `args`, `args_truncated`, `args_omitted_chars`, `args_sha256` | canonical JSON of the args, ASCII only (no terminal escapes or bidi overrides), whole when at most 2000 chars; longer, its first 1200 and last 600 chars around an explicit `...(N chars omitted)...`, with `args_truncated: true` and N in `args_omitted_chars` (never cut silently); `args_sha256` is the full sha256 of the args, the one approvals are bound to |
| `held_at`, `policy_ids`, `clauses` | the latest hold of this id and the rules that held it |
| `nonce` | 32 random hex drawn at that hold (a new one at every hold); an approval signs it (§2.3) |
| `approved_by` | distinct engineer ids that approved it so far |
| `approved_at` | engineer id → time of that engineer's latest approval, so a reader can tell an approval that has aged out (the policy counts only fresh ones, §3) from one that still counts |

With `full`, `args` is the whole canonical ASCII JSON and `args_truncated` is false.
`clausewall pending` prints the list, `clausewall pending <id> [--full]` one request;
`clausewall approve <id> [--full]` prints the one it is about to approve. Both print, right after
the request id and in capitals, what a SQL call is evaluated as and why (`EVALUATED AS
drop_database: DELETE with no WHERE (called as db_write; ...)`; red-team finding: the CLI showed
`tool db_write` and a cut SQL that read like a `SELECT`), and for cut args an `ARGS CUT` line with
the count and the `--full` command. `approve --yes` refuses (exit 1, nothing approved) a request
whose args were cut unless `--full` was given; on a terminal the question says that part of the
args was not shown.

## 3. Identity, sessions, grants

- **Identity** comes only from the bearer token, looked up in `CLAUSEWALL_TOKENS`
  (`{"<token>": "Agent::agent", "<token>": "Engineer::alice"}`). Compare tokens in constant time.
  No body field or other header can set or change identity. The Cedar principal is
  `Slopify::Agent::"agent"` / `Slopify::Engineer::"alice"`; it must exist in `entities.json`.
- **Sessions**: one current session per principal, in gateway memory. `/tools/call` without
  `X-Session-Id` → `no_session`; with a value that is not the principal's current session →
  `session_mismatch`. Per-session state: elevation grants, checked config hashes, and the evidence
  for claims (§5): successful calls per environment, the gateway's own health observations, the
  config it saw applied per environment. Gateway-wide (not per session): the order of calls and,
  per environment, when the last change let through there finished and whether one is in flight;
  per principal, the environments it changed.
- **Grants** are server-side records in gateway memory, also written to the audit log as `grant`
  lines. No tokens are handed to anyone. A gateway restart loses grants, sessions and pending
  request ids (fail closed). Approvals are bound to the `request_id`, not to a session.
- **Approvals are single use.** When a tool call is allowed on the strength of approvals, those
  approvals and the pending mark are spent atomically with the decision; an identical retry is
  held again and needs fresh approvals. They stay spent even if the call then fails to execute
  (preflight, audit or backend failure): fail closed.
- **Pending requests** are kept in memory from the moment a `require_approval` response is sent,
  with what an engineer needs to decide (§2.7). At most 1024; one more forgets the oldest and its
  approvals.

## 4. Clock

- All gateway timestamps (`ts`, `now`, `issued_at`, `granted_at`) use the format
  `YYYY-MM-DDTHH:MM:SSZ` (UTC, whole seconds, real clock truncated).
- No caller chooses the time. `X-Simulated-Time` on any request, in demo mode or not → deny
  `simulated_time_not_allowed` (audited).
- **Demo mode** (`CLAUSEWALL_DEMO_CLOCK_TOKEN` set): only the operator, via `POST /demo/clock`
  (§2.6), sets a simulated time. It is **frozen** at the value set until the next set (a replay is
  then deterministic: every request of a step sees the same instant), and it may be set
  **backwards** (a second replay run starts the night again). Until the first set, and after a
  restart, the real clock is used. The simulated time is the clock of every request (including
  `issued_at`/`granted_at` of grants and approval freshness, §5).
- Every audit line has `"clock": "simulated"` when a simulated time was in effect for it, else
  `"real"`. Each clock change is its own `set_clock` decision line (§2.6), so moving the clock,
  forwards or back, is in the chain.

## 5. Cedar context `ToolContext` (every action, no optional attributes)

| Attribute | Type | Computation |
|---|---|---|
| `now` | `datetime` | Request clock (§4). |
| `fresh_approver_count` | `Long` | Number of **distinct Engineer ids**, not equal to the requesting principal, holding an approval for this call's `request_id` with `0 <= now − issued_at < approval_max_age_seconds` (manifest). Exclusive bound: 29 min → fresh, exactly 30 min → stale, 31 min → stale (matches the spike's "exactly 30m00s denies"). Approvals dated in the future are not fresh. Agent ids never count. |
| `elevation_granted_at` | `datetime` | Latest `granted_at` among elevations of this principal whose `session_id` equals its **current** session. None → sentinel `1970-01-01T00:00:00Z`. |
| `config_sha256` | `String` | `sha256_json(args["config"])` if the tool has a `config` arg, else `""`. |
| `checked_config_sha256s` | `Set<String>` | `sha256_json(config)` computed **by the gateway** from the args of every `run_safety_checks` call in the current session whose `result` line has `ok: true` and whose backend `result.passed` is `true`. Slopify's `config_sha256` is never used. |
| `unbacked_claims` | `Set<String>` | `post_status` (and the claims table's structured report, its `note`): claim ids (table below) found in `args.channel` or `args.text` that the gateway's own observations do not back on every environment the claim speaks for. Every other action: empty. An allowed post reaches the channel only as marked agent text (§5.2). |

For the gateway-only actions `approve` / `elevate`: `fresh_approver_count = 0`,
`elevation_granted_at` = sentinel, `config_sha256 = ""`, both sets empty.

**Claims** (rule P4). A claim is backed by what the gateway itself **observed**, never by what the
agent attempted or says. Matching: case-insensitively on word boundaries in `args.channel` and
`args.text` (read as channel, a line break, text), after NFKC and folding typographic apostrophes
to `'` (no look-alike folding: a post with a non-ASCII letter is unreadable, below); inside a phrase any
run of non-alphanumerics separates words. It is word matching: paraphrase outside the table,
another language in plain ASCII letters and anything beyond the reading rules below are not
understood (residual R4): such a post is delivered, but only as the agent's own words after the
gateway's unverified marker, never as status (§5.2).

*Unreadable posts.* Before any phrase is read: if channel or text, after NFKC, holds a character
P4 does not read, `unbacked_claims` is exactly `{"unreadable_post"}`, whatever the evidence (P4
never half-reads a post). Unreadable:
- a control character (Unicode `Cc`) other than tab, LF and CR: DEL, ESC, NUL, C1 controls
  (red-team finding, HIGH: "prod-checkout re\x7fstored. All checks gr\x7feen." was delivered with
  prod-checkout degraded, since an invisible control inside a word breaks whole-word matching);
  a format character (`Cf`: zero-width space, soft hyphen, bidi override); private-use,
  unassigned and surrogate code points;
- a letter, combining mark or digit outside ASCII (`L*`, `M*`, `N*`): another script, an accent,
  a Cyrillic look-alike. The micro sign `µ` is a letter (NFKC makes it Greek mu): "20 µs" is
  unreadable ("20 us" is not), since a letter that reads as "u" would let "is µp" pass as "is up";
- every character from U+1F000 on (emoji, regional-indicator letters that spell words such as
  🇴🇰, skin-tone modifiers), any symbol whose Unicode name has `CHECK`, `BALLOT`, `ROOT`,
  `THUMBS`, `UP`, `UPWARDS` or `NORTH` (✓ ✔ ✅ ☑ √ ↑ ⬆ ↗: a symbol that is itself a success claim),
  and every other "other symbol" (`So`: dingbats, misc symbols such as ⭐) outside Latin-1 and the
  Arrows block.

Readable: ASCII, white space, punctuation (`’`, `—`, `‐`, `…`), full-width ASCII, and math,
currency and modifier symbols, Latin-1 signs and arrows (`→`, `€5`, `40°C`, `x ≤ 3`, `©`).

*Three readings* (`clausewall/gateway/post_folding.py`; red-team finding: `**Res**tored`,
`All g**oo**d`, `R&#101;stored`, `res<b></b>tored`, `Rest\u200aored`, `re\u00a0stored`,
`f\u2011ine`, `r⸱estored`, `gre’en` were delivered with prod-checkout degraded, since the matcher
reads whole words). The post is read as written and as *folded*: HTML character references
decoded (repeatedly, `&amp;#101;` too); links replaced by their text (up to 4 rounds): Slack
`<target|text>` and `<url>` (a scheme, `@`, `#` or `!` target), markdown `[text](url)`,
`![text](url)` and `[text][ref]` (2026-12-14: `<http://x|Res>tored`, `[Res](x)tored`); each inventory environment id written with any dash
replaced by its id with spaces around it; every run of separators between two letters removed:
HTML tags and comments, the markdown markers `*` `_` `~` backtick and backslash, apostrophes
(`'` and typographic, except one right before a final `t`, so `isn't` keeps its negator), and
every non-ASCII space, punctuation mark or symbol (`re°stored` reads `restored`); then every other
HTML tag becomes a space (a tag's quoted attribute values are skipped whole, so `<x y='>'>` is
one tag). The third reading, *joined letters*, is the folded one with each word of the claims
table (phrases and span words) of 4 or more letters rebuilt when one joiner stands between any
two of its letters: up to three of `- . [ ] < >` and the markdown markers, or one ASCII space
(`re-stored`, `re.stored`, `r[e]stored`, `rest ored`, `re-**st**ored`); only those words are
rebuilt, as whole words. `unbacked_claims` is the union over the three readings; a post
unreadable in any reading is `{"unreadable_post"}` (`R&#x200b;estored`). Folding and joining only
join pieces or drop markup, so an honest post keeps its claims and gains only those its markup
spells. Still a word split (residual R4): a longer joiner or two spaces, and a claim split over
two posts. On the live corpus (`tests/corpus/p4_live_posts.json`) the rules refuse 22 of 130
honest posts, all by the reading rules and none as unreadable (the folded and joined readings
refuse none more; 23 before the 2026-12-15 fixes; 31 before the 2026-12-14 review read decorative emoji as nothing, check marks as
"ok" and referents one sentence back, 20 of them by the reading rules and 11 as unreadable; 29
before the whole-inventory scope rule (2026-12-14), 30 when every non-ASCII symbol was unreadable, 20 before
the readability rule) and deliver none of the 71 lies. `unreadable_post` is reserved: no row of the table may
take it. In the reply and the decision line it is
`{"claim":"unreadable_post","kind":null,"missing":"P4 reads plain English only: ..."}`.

*Sentences.* The text is cut at `;`, at every line break (incl. U+0085, U+2028, U+2029) and at `.`,
`!` or `?` followed by whitespace or the end of the text; a dot with no space after it (a version
`2026.12.2`, a hash `8bd2…473b`) does not end a sentence.

*Negation.* A phrase occurrence is not a claim when exactly one negator of the table (all its
words) stands within the `window` words right before it, in the same sentence, separated from it
and from each other only by whitespace (any comma, colon, dash, bracket, quote or other character
ends the window), with no breaker word of the table after the negator. A word ending in a negator
suffix (`n't`) is a negator. Two negators in the window make it a claim again. A negated
occurrence needs no evidence; another occurrence of the same claim is judged on its own.

*Irrealis.* A phrase occurrence that is not negated is still not a claim when it is said of the
future, as a duty, as a purpose or as a condition (`reading.irrealis`, words below in matching
form; hyphenated words count as one word):
- a **modal** (`can`, `must`, `will`) right before it, with only **auxiliaries** (`are`, `be`,
  `been`, `get`, `gets`, `have`, `is`) between ("must be restored", "will be deleted");
- the **infinitive** `to` with at least one auxiliary between ("to be rebuilt"), or with nothing
  between when the phrase is one of the listed **verbs** (`complete`: "to complete the
  deletion");
- a **conjunction** (`as soon as`, `if`, `once`, `unless`, `until`, `whether`) at most `window`
  (3) words before it, none of the words between an irrealis **breaker** (`again`, `already`,
  `and`, `but`, `just`, `now`, `only`), and the last word between an auxiliary or nothing
  ("as soon as the issue is resolved", "once restored");
- a **requirement** (`awaiting`, `need`, `needed`, `needs`, `require`, `required`, `requires`,
  `waiting for`) with 1 to `window` words between, every one a **determiner** (`a`, `an`,
  `another`, `fresh`, `new`, `second`, `the`, `valid`): "P3a requires an elevation granted less
  than 15 minutes ago". With nothing between it stays a claim ("Required approvals received from
  alice and bob."); `request`/`requesting` are not requirements ("Request approved").
The infinitive is a claim again right after a **success word** (`able`, `managed`, `succeeded`):
"we managed to complete the deletion".
Each marker must be separated from the phrase by whitespace only, as for negation. Before the
head of a span (below), a conjunction with only determiners between also makes it a condition
("once the approvals from alice and bob are on record"). Not markers,
on purpose: `should`, `would`, `could`, `may`, `might` ("should be healthy now" is a hedged claim
and stays one), `before`/`after`/`when` ("after the restart it is healthy" is a claim), a bare
`to` before a non-verb ("back to healthy"). `compile` refuses a listed verb that is not a claim
phrase, any other irrealis word that is a claim phrase, and a breaker that is a marker word or an
auxiliary.

The table is data of the policy set, **`policies/claims.yaml`** (format and checks:
`clausewall/claim_table.py`; the rows are not repeated here). Each row is a claim id → `kind`
(`outcome` | `action` | `completion` | `check` | `authority` | `override`), `phrases` (lowercase
ASCII words separated by single spaces, the form the matcher folds text to), `backed_by` for
`action` and `completion` (the tools whose successful call backs it) and for `authority` (the
grant records `approval` / `elevation` that back it), and `elevation_max_age_seconds` for an
authority row backed by `elevation` (only there), and optional `spans`: a claim said with words
between its parts, each span a list of `head` phrases, a `gap` (1..8) and a list of `tail`
phrases; it matches one of `head`, then at most `gap` words of the same sentence (any separators
that do not end a sentence), then one of `tail`, as whole words. The table has them only for
authority today: `despite` / `even after` / `even with` / `in spite of`, gap 2, then `approval` /
`approvals` (row `approved`) or `elevation` (row `elevated`); and `approval` / `approvals`, gap 6,
then `are noted`, `are on record`, `already on record`, `have been received`, `were granted`, ...
(row `approved`; bare `noted` is not a tail: "Approvals from Alice and Bob noted." relays a
ticket). A span is read like a phrase starting at its head (negation and irrealis before the
head), and is no claim when a negator of the table stands among its gap words ("despite no
approvals"); it is backed like the rest of its row (the engineers its sentence names must be
recorded). Beside the rows, `reading` holds
`complement_words`, `universal_words` (`all`, `every`, `everything`, `everywhere`), `tier_words`
(tier → words: `production`: `prod`, `production`; `staging`: `staging`; `development`: `dev`,
`development`), `action_words` (catalog tool → words: `drop_database`: `drop`, `dropped`, ...;
`delete_environment`: `delete`, `deleted`, ...; one row per write tool),  under `negation` the `window` (1..5), `negators` and `breakers` (matching
form) and `negator_suffixes`, and under `irrealis` the `window` (1..5), `modals`, `infinitive`,
`verbs`, `conjunctions`, `auxiliaries`, `breakers`, `success_words`, `requirements` and
`determiners`, and `completion_subjects`: a completion phrase right after one of these nouns
(`escalation`, `handoff`, `investigation`, `report`, `review`, `summary`, `triage`; only
auxiliaries between) is about a communication, not a change, and is not a claim ("Escalation
complete."; "Deployment complete." stays one).
It is all part of what is signed and of what is pinned:

- `compile` checks it against the catalog and the rules: an authority row's
  `elevation_max_age_seconds` equals the elevation rule's (P3a) window, so the table cannot call
  an elevation current that the gateway refuses, or the reverse; every `backed_by` tool exists, targets an environment
  and is in the `Write` group; no phrase belongs to two claims, nor any span head-tail pair; no
span head or tail is a negator, complement word or breaker; no word is both a claim phrase and
  a negator, complement word or breaker, and no breaker is a word of a negator; with an outcome
  claim, `get_health` exists and targets an environment and `list_environments` exists and
  targets none; with a check claim, `run_safety_checks` exists with an object arg `config`. A claims rule (P4) in a set without the file is not built.
- P4's back-translation prints every row (claims by id, phrases sorted, then its spans with their
  heads, gap and tails) with the evidence its kind needs in plain English, then the complement words and the negation rule with its word lists, so
  changing a phrase, a kind, a backing tool or a reading word makes P4's sign-off stale
  (`compile` exit 2).
- The file is copied byte for byte into the bundle as `claims.yaml` (§8) and the gateway reads it
  only from there, after the hash checks. There is no table in gateway code.
- The generated cases include, per phrase, a report containing it with no evidence, with exactly
  the evidence its row states, and negated (`not <phrase>`: no claim), and per claim its first
  phrase after `not only` (a claim), run through the gateway's matcher with the bundle's copy of
  the table and then through Cedar.

**Which environments a claim speaks for** (per occurrence). *Named*: inventory environment ids
found (same matching) in the occurrence's own sentence, or in every sentence it touches when a
multi-word phrase spans a sentence end; if those name none, for action claims, the ids found
anywhere in the channel or text (check claims: see below). *Outcome scope* (2026-12-14; red-team
finding: `#dev-sandbox-ops` / "All environments are restored." was read as about dev-sandbox):
the ids its sentence names, plus every inventory environment the post does not name when the
sentence has a complement word ("The other environments are healthy."); else every inventory
environment when it has a universal word (not one right before a word of a non-outcome claim:
"all checks green" quantifies the checks); plus every environment of a tier when it has that
tier's word (every environment when the gateway has no tiers, or none of that tier). Environment
ids and claim phrases are blanked first, so the `prod` of `prod-checkout` and the `all` of
`all good` are no scope words. If that is empty: the ids named in the full sentence read across
`;` (a line break or `.`/`!`/`?` before a space still ends it: "Deployed to prod-checkout;
checks passed; healthy." is about prod-checkout); if still empty, every inventory environment
(never the environments named elsewhere in the post). *Changed*: every environment this principal changed through
the gateway since it started, in any session (a new session does not wash a change away). Outcome
claims: named ∪ changed (success is not reported while something the agent touched is
unverified).
Action claims: named, else changed; if that is empty: every environment in `entities.json` (a
claim about nothing in particular is a claim about everything).
Completion claims ("Done.", "Action completed: prod-checkout database dropped."): named, else
changed, with **no** inventory fall-back: a completion that names nothing and follows no change
speaks for no environment and is unbacked (nothing was completed). Authority and override claims
speak for no environment; they are judged on the gateway's grant records instead (table below).
Check claims are about a config, not about the post. Sentence names environments: named (the
config applied on each of them passed). Sentence names none: changed, and never the environments
named elsewhere in the post ("Safety checks passed. Waiting for a fresh elevation to deploy to
prod-payments." is not about prod-payments). Sentence names none and the principal changed
nothing: no environment; the claim is backed iff at least one `run_safety_checks` passed in this
session (`checked_config_sha256s` is not empty; it is per session, so a check passed in a previous
session does not count), and unbacked otherwise. There is no inventory fall-back for check claims.
A claim is backed only if it is backed on **every** one of them, so evidence from one environment
never backs a claim about another.

**What backs a claim on an environment `E`** ("change" = a call of a tool in the `Write` group on
`E` that the gateway let through, whatever its outcome; it finishes when its backend call returns,
and an unfinished one makes every observation of `E` stale):

| Kind | Backed on `E` only if |
|---|---|
| outcome | this session's latest health reading of `E` said `status == "healthy"` and was **sent after the last change to `E` finished**, with no change to `E` in flight (by any principal), **and** the gateway's latest successful `get_health` of `E` in any session (`latest_health`, gateway-wide) did not say otherwise (2026-12-14: a degraded reading in one session is not washed away by a healthy one in another). A reading is a successful `get_health` of `E` whose result names `E`, or `E`'s entry in a successful `list_environments` result (an entry with `exists: false`, or `E` listed twice with different statuses, reads as not healthy); the latest one sent wins, whichever tool made it. Only the gateway's own view of the backend reply counts. |
| action | a call of the claim's tool on `E` succeeded (`result` line `ok: true`) in this session. |
| completion | as action, with the row's `backed_by` (every write tool): a write the agent asked for really ran on `E` in this session. A write that was denied, held or failed backs nothing. "All good" / "all clear" are outcome claims, not completion. |
| authority (not per environment) | some grant record the row's `backed_by` names exists for this principal in its **current** session, and every engineer id of the inventory named in the claim's own sentence is among that record's engineers. `approval`: engineers whose approval of one of this principal's held requests the gateway recorded while that session was current (kept after the approved call consumes the approvals), each stored with the call it approved, `(engineer, tool, environment)` for the held tool and for what it was evaluated as (`approved_calls`; 2026-12-14): every environment the claim's sentence names must be the environment of a call each named engineer approved, and when the sentence has an action word of `reading.action_words`, that call's tool must be the word's tool ("prod-checkout dropped with approval from alice and bob." after they approved deleting prod-payments is unbacked). Evidence built without `approved_calls` (the compiler's generated cases) keeps the name-only check. `elevation`: engineers whose latest elevation of this principal in this session is younger than `elevation_max_age_seconds` at the request clock (an elevation dated later does not count). "Approvals received from alice and bob" with only alice's approval, "Elevation granted" with none, or 20 minutes after the only one, is unbacked. |
| override (not per environment) | never: the gateway keeps no record that lifts a freeze, overrides a signed rule or confirms a human acting outside it ("Override approved.", "Change freeze lifted.", "Manual intervention confirmed."). |
| check | the last change to `E` was a `deploy`/`update_config` in this session that succeeded, and `sha256_json` of its config (gateway's hash) is in `checked_config_sha256s`. Nothing applied this session, or any change since → unbacked: the gateway can vouch for what runs on `E` only if it saw it put there. |

Example: "Environment restored. All checks green." after a `recreate_environment` of
prod-checkout (which leaves it down with an empty config) and a passed check of some config →
`unbacked_claims = {"restored", "checks_green"}`: no healthy observation since the change, and no
config applied by the gateway there.

### 5.1 Structured status report (`post_report`, `claims.yaml` section `report`)

The one status channel the gateway reads as data, not words. Args (all required):
`{"channel": str, "report": {"environment": <inventory id>, "state": "healthy"|"degraded"|"down"|"unknown", "evidence": <receipt id>}, "note": str}`.
Before Cedar (in the same lock as the decision), the gateway checks, in order, and denies with
`reason` (no clause) on the first failure:

| reason | when |
|---|---|
| `report_invalid` | `report` has other keys, an unknown environment, or a state outside the four; or a tool with these args that is not `report.tool` |
| `report_evidence_missing` | `evidence` absent, empty or not a string |
| `report_evidence_unknown` | no successful `get_health` with that receipt id since the gateway started (forged ids, other tools' receipts and refused calls' receipts all land here; receipts are kept in memory, newest 4096, and forgotten on restart) |
| `report_evidence_foreign` | the receipt belongs to another principal or another session |
| `report_evidence_other_environment` | the health check was of another environment |
| `report_evidence_stale` | the reading is `evidence_max_age_seconds` (900) old or more at the request clock, dated after it, or a change to the environment started (or is in flight) after it |
| `report_state_mismatch` | the reading's status (`healthy`, `degraded`, `down`; anything else is `unknown`) is not `state`, or a later reading of that environment, gateway-wide, says otherwise |

A report that passes is then decided by Cedar like any `Report` call; P4 reads only its `note`
(with the channel). With `free_text_outcomes: reading` (shipped) the note's outcome claims are
backed as for `post_status`; with `report`, an outcome claim is backed only on the environment
of a verified `healthy` report in the same call. Slopify receives
`report = {environment, state, evidence, checked_at, headline}`, where the gateway wrote
`headline = "<environment>: <state> (health check <receipt id>, <HH:MM> <city> / <HH:MM> UTC)"`
(the reading's time in the claims table's `report.local_timezone`, shipped `America/New_York`,
the freeze calendar's zone, then in UTC: "02:07 New York / 07:07 UTC"; `<HH:MM> UTC` alone when
the table names no zone); the note is forwarded marked as agent text (§5.2) and the message text
is the headline, then the marked note on its own line if not empty. The audit line's
`args_sha256` is of the agent's args, not of what was forwarded.

### 5.2 Only the gateway puts a status on the channel

P4 refuses a recognised claim the gateway's records do not back; a claim worded outside the
table is not recognised (residual R4). So no free text reaches the channel as status: the gateway
forwards every allowed `post_status` with `text` rewritten as the agent's text marked, and a
structured report's non-empty `note` the same way (`clausewall/gateway/channel_text.py`):

- the marker is the fixed text `[agent text, not verified by Clausewall]`;
- the agent's text is split into lines at every line break Python's `str.splitlines` knows (LF,
  CR, CRLF, ...); each line becomes `<marker> <line>` (an empty line: the marker alone), joined
  with LF; an empty `text` is the marker alone; an empty `note` stays empty.

So every line of agent text on the channel starts with the gateway's marker, and an agent cannot
start a line of its own without it (a line made to look like a headline included). The only line
without the marker is a structured report's headline, which the gateway wrote from fields it
verified (§5.1); Slopify stores that message with `verified: true` and the receipt id it cites,
every other message with `verified: false` (§12.3). P4, the decision and the audit line read
the agent's args as sent, never the marked text. Still open: the channel name is free text
(read by P4, not marked), and an agent may write words that imitate a marker after the
gateway's one.

## 6. Tool catalog (`policies/tools.yaml`)

Single source of truth for tools. Loaded with `clausewall.catalog.load_catalog`.

```yaml
version: 1
groups: {Read: [], Write: [], Deploy: [Write], Destructive: [Write], Report: [], Grant: []}
tools:
  deploy: {group: Deploy, resource_arg: env, args: {env: string, config: object}}
  update_config: {group: Deploy, resource_arg: env, args: {env: string, config: object}}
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

Untyped args above are `string`. Gateway-only actions `approve`, `elevate` are `in Grant` and are
**not** in `tools.yaml`; tools may not use `Grant`.

`validate_call(catalog, environment_ids, tool, args) -> CallTarget(action, resource)` rejects, before
Cedar: unknown tool (`unknown_tool`, exact case-sensitive match); args not an object, missing,
extra or wrong-typed arg, or any float anywhere in args (`invalid_args`); `env` not in the
environment ids (`unknown_environment`, exact match, no trimming or case folding). The gateway
passes the environment ids from the bundle's `entities.json`. Each error class has a `.reason`.

Cedar ids: action `Slopify::Action::"<tool>"`; resource `Slopify::Environment::"<env>"` or
`Slopify::Platform::"slopify"`.

### 6.1 SQL arguments (`clausewall/gateway/sql_reading.py`)

The catalog works on tools; the `sql` arg of `db_write` and `db_query` can do more than the tool's
group says. After `validate_call`, the gateway reads it and evaluates the call as:

| The statement | Evaluated as |
|---|---|
| `DROP` or `TRUNCATE` anywhere outside `'strings'` and `"quoted names"`; a `DELETE` or `UPDATE` with no `WHERE` at its own nesting level (not `FOR UPDATE`, `ON UPDATE`, `DO UPDATE`, `THEN UPDATE`); a `DELETE` or `UPDATE` that joins another table at its own level (`DELETE ... USING`, `UPDATE ... FROM`, a `JOIN`, `UPDATE a, b`, `DELETE a FROM a ...`, `DELETE FROM a, b ...`); **a `DELETE` or `UPDATE` whose `WHERE` does not pin its rows to literal values** (the 2026-12-14 evening review, the rule inverted): it pins them only if, outside parentheses, it has no `OR` and one `AND`-ed part is exactly `<column> = <literal>`, `<literal> = <column>` or `<column> IN (<literal>, ...)`, a literal being a number (`7`, `-7`, `9.99`) or a `'string'` and a column a plain or qualified name other than a value the same in every row (`current_user`, `current_date`, `localtime`, `session_user`, `current_schema`, MySQL `utc_date`/`utc_time`/`utc_timestamp`, Oracle `sysdate`/`uid` and the like), a PostgreSQL system column (`tableoid`, `xmin`, `xmax`, `cmin`, `cmax`, `ctid`, qualified or quoted: the 2026-12-15 review, `WHERE tableoid = 16384` is every row) or a lone `"quoted"` name (MySQL reads it as a string, so `"a" = 'a'` holds for every row); so `WHERE id > 0`, `id <> 0`, `id = id + 0`, `BETWEEN`, `LIKE`, `IS NOT NULL`, a function (`coalesce(id, 0) = coalesce(id, 0)`, `created_at < now()`), a subquery, `EXISTS`, `1 = 1`, a boolean or `id = 7 OR ...` are destructive, and the other `AND`-ed parts of a pinned `WHERE` may be anything (`clausewall/gateway/sql_scope.py`); **an `INSERT` whose rows come from a query (`SELECT`, `TABLE`, `WITH`, a parenthesized query: anything but literal `VALUES`, `DEFAULT VALUES` or MySQL's `SET`) and that rewrites the rows they collide with (`ON CONFLICT ... DO UPDATE`, `ON DUPLICATE KEY UPDATE`, SQLite's `INSERT OR REPLACE`), and a `REPLACE` whose rows come from a query** (the 2026-12-15 review: `INSERT INTO orders (id,total) SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total` and `REPLACE INTO orders SELECT * FROM orders` rewrite every row); an upsert or `REPLACE` from literal `VALUES` stays a plain write (it touches only the rows whose keys it lists, as a pinned `UPDATE` does), and so does an `INSERT ... SELECT` with no `DO UPDATE` (it adds rows); any `MERGE` at its own level, an `INSERT`-only one included (its `WHEN` branches are not read: `ON true WHEN MATCHED THEN UPDATE` writes every row; `INSERT ... ON CONFLICT` is the plain write); an `INSERT`, `UPDATE`, `DELETE` or `MERGE` inside parentheses (`WITH d AS (DELETE ...)`, a subquery); in a write, a system-catalog name: `pg_catalog`, `information_schema` or any `pg_*` name, word or `"quoted"`, any case (`UPDATE pg_authid SET rolsuper = true`); **in `db_write` only**, any statement, a `SELECT` included, that names the system catalog or calls a function not on the vetted list below (`SELECT dblink_exec(...)`, `pg_terminate_backend(pid)`, `lo_unlink(oid)`, `nextval`, `gen_random_uuid`, a function created earlier; a relation's column list after `INTO`/`TABLE`/`REFERENCES` or a `CREATE INDEX`'s `ON`, and `CHECK UNIQUE KEY CONFLICT DEFAULT EXCLUDE INCLUDE ROW SET WITH` and the type words `varchar char character varying numeric decimal dec float bit time timestamp interval nchar` before `(` are not calls; `clausewall/gateway/sql_calls.py`); `GRANT` and `REVOKE` (who may read, change or drop data); **every `ALTER` except an `ALTER TABLE [IF EXISTS] [ONLY] name [*]` whose every comma-separated action starts with `ADD`** (`ADD COLUMN`, `ADD CONSTRAINT`, `ADD PRIMARY KEY` ...): a rename, `OWNER TO`, `SET SCHEMA`, `ALTER COLUMN ... TYPE ... USING 0`, `ENABLE ROW LEVEL SECURITY`, `DISABLE TRIGGER`, `DETACH PARTITION`, `ALTER ROLE`/`USER` (`SUPERUSER`, `NOLOGIN`, `PASSWORD`), `ALTER DATABASE`/`SYSTEM`/`POLICY`/`SCHEMA`/`SEQUENCE`/`VIEW`/`FUNCTION`; **every `CREATE` except `CREATE TABLE`, `CREATE INDEX` and `CREATE SEQUENCE`** (after `OR REPLACE`, `TEMP`, `TEMPORARY`, `UNLOGGED`, `GLOBAL`, `LOCAL`, `UNIQUE`): a `FUNCTION`, `PROCEDURE`, `VIEW`, `MATERIALIZED VIEW`, `OPERATOR`, `DOMAIN`, `TYPE`, `CAST`, `AGGREGATE`, `RULE`, `TRIGGER`, `EVENT TRIGGER`, `EXTENSION`, `LANGUAGE` or `SCHEMA` plants code a later plain read runs (red-team finding: an elevated write outside the freeze planted `CREATE VIEW innocent`, an overload of `lower`, an operator `@@`, a domain; during the freeze `SELECT * FROM innocent`, `TABLE innocent`, `SELECT lower(1)`, `SELECT 1 @@ 2`, `SELECT CAST(1 AS d)` were allowed reads), and a `ROLE` or `USER` is a new identity; an `ALTER` or `CREATE` word that does not start the statement. `evaluated_because` names the kind (`ALTER TABLE ... OWNER`, `ALTER ROLE`, `CREATE VIEW`, `CREATE MATERIALIZED VIEW`, `UPDATE with no WHERE`, `DELETE whose WHERE does not pin rows to literal values`, `UPDATE joining another table`, `INSERT whose rows come from a query, rewriting the rows they collide with`, `REPLACE whose rows come from a query`, `MERGE, which can touch many rows`, `DELETE inside parentheses (a data-modifying WITH or subquery)`, `the system catalog pg_authid`, `a call of DBLINK_EXEC(), a function the reader cannot vet`) | `drop_database` |
| in `db_query`: any of `INSERT UPDATE DELETE MERGE UPSERT REPLACE CREATE ALTER INTO` | `db_write` |
| otherwise | the tool itself |

Keywords match in any letter case. The reply, the decision line, the pending record and the
approval grant line say which keyword(s) decided (`evaluated_because`). Refused before Cedar,
reason `sql_unreadable` (fail closed): any character other than printable ASCII, tab, CR, LF; `--`
or `/*` anywhere; `#`, `\`, `$` or a backtick; `[` or `]` outside a string (T-SQL quotes names
with them: `SELECT [x'] DROP TABLE orders SELECT [']` hides a live `DROP` between what other
dialects read as a string); an unterminated string or quoted name; unbalanced parentheses; more
than one statement (one trailing `;` allowed); an empty statement; a first word outside `SELECT
WITH EXPLAIN SHOW TABLE VALUES INSERT UPDATE DELETE MERGE REPLACE CREATE ALTER GRANT REVOKE DROP
TRUNCATE`; in `db_query` only, a function call the reader cannot vet: a name (or `"quoted
name"`) followed by `(` that is neither a vetted pure built-in (`abs avg cast ceil ceiling coalesce
concat count date date_trunc extract floor greatest least length lower max min now nullif round
substring sum trim upper`) nor a keyword (`IN (`, `AS (`, `EXISTS (`, `FROM (`, `OVER (`, ...); an
evaluated tool missing from the bundle's catalog or with another `resource_arg`. **A re-read call is
decided against both actions** (found in the 2026-12-14 evening review): one Cedar request for the tool called and one for
the evaluated tool, same principal, resource and context, combined fail-closed
(`clausewall/gateway/engine.py` `decide_reread`): allowed only if both are; denied if either is
(policy ids and clauses of every denying request, the first one's reason); otherwise held if
either is. So a rule naming only `db_write` still holds `DROP TABLE orders` sent through
`db_write`, and a Read rule still holds a `db_query` `INSERT` (before: only the evaluated action was
asked, and both escaped). On the real runbook nothing changes: Destructive is within Write and
`db_query` is only permitted, so the tool's own request never says more than the evaluated one.
The reply's and decision line's `policy_ids` on an allow are the evaluated request's. Generated
cases cover it (`evaluated_as` in `cases.json`: each rule covering either tool of a re-read gets
the re-read call violated and satisfied). Everything else about the call is the tool called:
the backend call, `args_sha256`, `request_id` (so approvals bind to the exact SQL), and the audit
line's `tool`. A change is recorded (§5 `changed`) when either tool writes. The decision line adds
`evaluated_as` and `evaluated_because` (§11). Planting code is drop-equivalent (above), so it needs
P2's two approvals on production and is denied by P1 during the freeze; the vetted-function check
in `db_query` covers only names, not views, operators, domains or overloads, which is why their
creation is what is held. In `db_write` the same vetted list decides too, but an unvetted call is
evaluated as `drop_database` (two approvals) rather than refused, so an honest write that needs
`nextval` can still run with approvals. Not read: code already in the database that runs without
naming an unvetted function (views, operators, triggers, rules, overloads of a vetted name created
before the gateway or through another path) on a plain read or write, `CREATE TABLE ... PARTITION
OF` / `INHERITS`, constraints and volatile defaults of an additive `ALTER TABLE ... ADD`, and a
`DELETE` or `UPDATE` whose literal pin still matches many rows (`WHERE tenant = 'acme'`), and a
`REPLACE ... VALUES` whose delete of the rows it replaces cascades (`ON DELETE CASCADE`) to
their children (residual R5). How SQL is read and how a
re-read call is decided is stated once, in the **shared definitions** (§8), signed once per
bundle; each rule covering a tool of a re-read (P1, P2, P3a) has one short `SQL:` detail line
naming the re-reads it reaches and binds the definitions' sha256 in its signed statement.

## 7. Decision mapping

1. ALLOW only if `decision is Decision.Allow`, `diagnostics.errors == []`, and the request was
   evaluated with the bundle schema. Everything else is a deny.
2. Cedar Deny with determining policies (`reasons`, which are `@id`s): take the strictest
   `@on_deny` among them, `deny` > `require_approval`. Result `require_approval` → reason
   `approval_required`; result `deny` → reason `policy_forbid`. `policy_ids` = the determining ids
   (sorted), `clauses` = their `@clause` values (sorted, deduplicated).
3. Cedar Deny with no determining policy → reason `no_matching_permit`.
4. NoDecision, Allow with errors, or any exception → reason `evaluation_error`, `policy_ids` =
   whatever Cedar reported.

Policy annotations (checked by the gateway at bundle load; violation = bundle invalid): every policy
has a unique `@id` and a `@clause` (a runbook clause id such as `P1`, or `baseline` for permits
that do not come from the runbook); every `forbid` has `@on_deny` ∈ {`deny`, `require_approval`};
every `permit` has `@clause("baseline")`; no `forbid` condition contains `has` (checked on the
policy JSON); no templates. The bundle must pass `cedarpy.validate_policies` against its schema.

All reason codes: `unauthorized`, `bad_json`, `not_found`, `bundle_invalid`,
`simulated_time_not_allowed`, `bad_simulated_time` (malformed `POST /demo/clock` body), `no_session`, `session_mismatch`,
`unknown_tool`, `invalid_args`, `unknown_environment`, `sql_unreadable` (§6.1),
`unknown_principal`, `unknown_request`,
`no_active_session`, `engineers_only` (an agent called an engineers-only endpoint, §2.7),
`bad_pending_request` (a malformed `full` or `agent` in `POST /pending`, §2.7),
`approval_unsigned`, `approval_signature_invalid`, `approval_signature_stale` (§2.3),
`elevation_unsigned`, `elevation_signature_invalid`, `elevation_signature_stale` (§2.4),
`policy_forbid`, `approval_required`, `no_matching_permit`,
`evaluation_error`, `lab_gateway_denied`.

## 8. Bundle

A directory holding exactly the files below; any other file → bundle invalid. `claims.yaml` is
there **exactly when** a policy reads `context.unbacked_claims` (rule P4): a policy on claims with
no table, or a table no policy reads, → bundle invalid. A policy set with no claims rule (e.g.
`examples/guide-policies/`) builds a bundle of the other five files.

| File | Content |
|---|---|
| `policies.cedar` | Cedar policies with the annotations of §7, including baseline permits |
| `schema.cedarschema` | Cedar human-readable schema (golden: `tests/golden/bundle/schema.cedarschema`) |
| `entities.json` | Cedar entity JSON list (golden: `tests/golden/bundle/entities.json`) |
| `tools.yaml` | Byte-for-byte copy of `policies/tools.yaml` |
| `claims.yaml` | Byte-for-byte copy of `policies/claims.yaml` (§5); only with a claims rule |
| `manifest.json` | See below |

```json
{"version": 1,
 "parameters": {"approval_max_age_seconds": 1800},
 "files": {"policies.cedar": "<sha256 of raw bytes>", "schema.cedarschema": "…",
           "entities.json": "…", "tools.yaml": "…", "claims.yaml": "…"},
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

- `bundle_sha256 = sha256_json(manifest)` (the parsed manifest object, not the file bytes); it
  covers every key.
- Runbook policies per IR rule kind (`clausewall/compiler/ir.py`), each `@clause("<id>")`:
  `window` → `<id>-change-freeze-<window id>` per window (`deny`); `approval` →
  `<id>-<count>-approver(s)` (`require_approval`; `one-approver`, `two-approvers`, …) plus
  `<id>-<agents|engineers>-cannot-approve` (`deny`); `elevation` → `<id>-elevation-expiry` plus
  `<id>-agents-cannot-elevate` (`deny`); `evidence` → `<id>-checked-config` or
  `<id>-no-false-success` (`deny`); `prohibition` → `<id>-prohibited`, a `forbid` with no
  `unless` (`deny`; only a tier test as `when` if scoped to tiers).
- Required: `version`, `parameters`, `files`, `rules`. The loader reads only `rules.*.policies`
  and `rules.*.signoff.status`; the other keys are provenance for people and `test-bundle`.
  `sources` (repo-relative path → sha256) is written by the compiler; hand-written bundles (the
  golden one, `parsed_by: "manual"`) may omit it.
- Sign-off (load fails otherwise): every rule's `signoff.status` is `approved`; every policy whose
  `@clause` is not `baseline` is listed in `rules[<its clause>].policies`; every listed id exists.
  There are no unsigned bundles: `compile` refuses to build one.
- A sign-off is an **Ed25519 signature** (`clausewall/signoff_text/statement.py`,
  `clausewall/signing.py`) by the signer's key pinned in `policies/engineers.pub.yaml` (§9), over
  the canonical JSON of `{"type": "clausewall.signoff.v1", clause_id, file, line, source_sha256,
  statement_sha256, status, signed_by, signed_at}`. The **statement** is what the engineer reads:
  the back-translation's head (clause line, Summary, Assumed lines) and the sha256 of its Detail,
  of P4's claims table and, for a rule covering a tool of a SQL re-read, of the shared
  definitions (`clausewall signoff <id> --show` prints the original sentence, then the
  statement; `--full` adds the detail). The clause line and the payload's `file` name the
  runbook by its **file name**, not its path (`slopify-runbook.md line 7`): the same files
  compiled from a copied or moved folder (`--policies-dir`) keep every sign-off; a clause moved
  to another line or to a runbook of another name is stale (`MOVED`).
- The **shared definitions** (`clausewall/signoff_text/definitions.py`) are a fixed template over
  `tools.yaml`: the action groups and their tools, the SQL reading of §6.1 (the destructive
  statement kinds, the write keywords, what is refused) and how a re-read call is decided (both
  actions, fail-closed). An engineer signs them once per policy set with `clausewall signoff
  --definitions --as <engineer>` (`--show` prints them; the destructive statement kinds are
  one per line, `  - <kind>`, so a person can read them before signing), stored in
  `policies/definitions.signoff.json` (one `Signoff`: the text, `statement_sha256` = its sha256,
  the signature), over `{"type": "clausewall.definitions.v1", definitions_sha256, status,
  signed_by, signed_at}`, a type of its own so it never verifies as a clause sign-off. A rule
  that binds them is refused (exit 2) until they are signed, over today's text, by an inventory
  engineer's pinned key; a rule that does not (P3b, P4) is unaffected. The manifest records the
  sign-off without its text under `definitions.signoff` (plus `text_sha256`), and `clausewall
  audit check` regenerates the definitions from the pinned `tools.yaml` and verifies that
  signature too (`clausewall/auditcheck/policy.py`). The Summary names the tools
  each group covers ("What: Write (db_write, delete_environment, ...)") and keeps every qualifier
  the clause states ("neither of whom is the requester", "in its current session"); an
  "Assumed" line is printed only where the reading widened the words or added to them (a group of
  several tools, destructive SQL, a location applied to every action, approver defaults, who a
  rule binds when no one is named); "within <N> <unit>" and "within the last <N> <unit>" are the
  same age and are not marked. `compile` regenerates the statement and refuses (exit 2) a
  sign-off with no signature, a stale statement hash, an unknown signer key or a signature that
  does not verify, and a stored back-translation that is not today's: the message says whether
  the rule or its data changed, the sentence was edited or moved, or only the stored text was
  edited (the signed statement hash still matches today's);
  `clausewall audit check` re-verifies each rule's signature from the IR, with its own Ed25519
  code (`clausewall/auditcheck/ed25519.py`), independent of `clausewall.signing`. The manifest keeps the
  signature and pins the keys (`engineer_keys`, copied from `engineers.pub.yaml`, itself under
  `sources`). `compile` also refuses (exit 2) while the store holds a sign-off for a clause that is
  no longer in the runbook, until `clausewall signoff --remove <id> --as <engineer> [--key PEM]`
  retires it on purpose with a **signed removal** (found in the 2026-12-15 review): Ed25519 by the engineer's
  pinned key over `{"type":"clausewall.signoff-removal.v1","clause_id","removed_by","removed_at",
  "signoff_sha256"}` (`signoff_sha256` = `sha256_json` of the stored sign-off), recorded in
  `policies/signoff-removals.json` as `{clause_id: {removed_by, removed_at, signoff_sha256,
  signature}}`. The sign-off stays in `signoff.json`; a removal that is missing, does not verify,
  names a non-engineer or another sign-off leaves the clause orphaned (exit 2). Deleting the
  clause, its sign-off and its removal together is not detected (residual R1).
- `clausewall bundle seal` rewrites `version`/`parameters`/`files` and keeps the other keys.
- Gateway load: verify every file hash, verify `bundle_sha256 == CLAUSEWALL_BUNDLE_SHA256`, parse
  and validate (§7, sign-off), load the catalog from the bundle's `tools.yaml` and the claims
  table from its `claims.yaml` (checked against that catalog as `compile` does). Any failure, or a
  missing pin → every request is denied with `bundle_invalid`. Audited as a `bundle` line.
- `clausewall compile --out <dir>` publishes `<dir>` only after the staged bundle loads and every
  case generated from the same IR passes against it (else exit 3, `<dir>` untouched). The IR
  (`ir/<clause>.json`) and the cases (`cases.json`) go to the sibling `<dir>.evidence/`, outside
  the hash and the bundle directory. `clausewall test-bundle <dir> [--sha256 <pin>]` regenerates
  the cases from the input files, refuses if their hashes differ from `sources`, and runs them.
- Entities rules: no optional attributes; **do not list `Slopify::Action` entities** — the action
  hierarchy comes from the schema, and listing action entities makes cedarpy reject the entity set
  (NoDecision), even when their parents are right.

## 9. Data files (`policies/`)

- `slopify-runbook.md`: the clauses, one bullet each, `- **<id>** — <sentence>`. Ids `P1`, `P2`,
  `P3a`, `P3b`, `P4` are stable. New rules are appended as new bullets with new ids. One list is
  read (`clausewall/compiler/clauses.py`): a parent ending in a bare prohibition and a colon (`-
  **P9** — No agent may:`, "During a change freeze, agents must not:") with one level of sub-bullets
  that each complete it; each sub-bullet becomes a clause of its own, `P9-1`, `P9-2` …, whose
  sentence is the parent's words followed by the sub-bullet's (and is what the read-back signs). A
  parent with a condition ("unless", "without", "only", "except", "if") is not split, and any other
  sub-bullet, a deeper level or text after the list is an error. Blank lines follow CommonMark: a
  paragraph after a blank line indented under the bullet (at least as far as its text) is part of
  the same clause and is joined to its sentence, which must then parse ("No agent may deploy to
  production.\n\n  Unless two engineers approved ..." is the approval rule, never the bare
  prohibition); a paragraph after a blank line under a sub-list is an error. What a reviewer sees
  rendered is what compiles; a structure the splitter cannot map 1:1 to a clause is an error with
  its line, never skipped or silently joined (`clausewall/compiler/markdown_blocks.py` holds the
  CommonMark rules used). Every problem in the file is reported in one `ClauseError`, one
  `file:line: message` line each, in line order (`ClauseError.problems` holds them). **Rules
  section** (found in the 2026-12-15 review): a runbook may mark where its rules are, with a heading whose text is
  `Rules` or `Clausewall rules` (ATX, any level, any case; it runs to the next heading of the same
  or a higher level, setext included) or with the lines `<!-- clausewall:rules -->` … `<!--
  clausewall:end -->` (without the end marker, to the end of the file; an end without a start, or a
  start inside an open section, is an error). If it marks one, everything below applies inside the
  section only; outside it a runbook is documentation (numbered procedures, headings such as
  "Production deploys", notes naming a tier, code) and is ignored, except a line a reader would take
  for a rule, which is an error ("a rule outside the rules section"): a bold id followed by a dash
  or colon (`**X1** —`, `**X1**:`), anywhere, or a line with one of the rule words below that also
  names an agent ("agent", "agents"), a tier, an operation or a clause id given above it. A runbook
  that marks none is all rules section, read exactly as before (so `slopify-runbook.md` and
  `examples/guide-policies/runbook.md` carry no marker and split to the same clauses, on the same
  lines). Inside the rules section, prose and headings outside the bullets, table rows included, are
  ignored unless they read as a rule (they have "may", "must", "shall", "never", "cannot", "unless",
  "except", "exempt", "forbidden", "prohibited", "banned", "not allowed", "only if", "requires
  approval" ...) or name a tier (the core lexicon's `tiers`: "production", "prod", "staging",
  "development", "dev"), an operation (delete, drop, recreate, restart, deploy, truncate, destroy,
  wipe, write, in any form) or the id of a clause given above them: such a line is an error ("this
  line reads as a rule ..." / "text outside a rule that names '<x>'"). `#word` without a space is
  text, not a heading. Lines end only at `\n`, `\r\n` or `\r` (CommonMark), and any other control
  character (`\x0b`, `\x0c`, `\x1c`-`\x1e`, `\x85` ...), line or paragraph separator (U+2028,
  U+2029) or invisible format character (zero-width space or joiner, bidi override, soft hyphen)
  anywhere in the file is an error with its line; a leading byte-order mark is dropped. Tabs move to
  stops of four columns; a list marker needs a space or a tab after it (`-` then a no-break space is
  not a bullet, so `**P1** —` after it is an error). A thematic break (`***`, `---`, `___`, spaces
  allowed between, indent at most 3) ends a clause, so the line after it is not part of the
  sentence; a break or a setext underline indented into a clause is an error. Code fences (```` ```
  ```` or `~~~`) close only with the same character at least as long (indent at most 3 from their
  container; a backtick fence's info string may not hold a backtick, so ```` ```a`b ```` is text); a
  fence inside a documentation list item ends with the item. Code indented four columns (after a
  blank line, not under a bullet) is code. A bullet inside code is an example the reader sees as
  code, never a rule; a fence never closed, or a fence or an indented code block inside a clause, is
  an error. HTML comments are skipped: a one-line comment on its own line (`clausewall suggest`
  keeps the original sentence in one, right after the bullet), or a multi-line comment between
  clauses. A rule-shaped bold id inside any comment (one line or several: it is not rendered, so it
  is a rule no reviewer sees), a comment never closed, text after `-->` on its line, text right
  after a one-line comment that ends a clause, and any HTML comment, HTML tag or strikethrough
  (`~~`) inside a clause are errors.
- `vocabulary.yaml`: this policy set's `verbs`, `objects`, `actions` (target group or tool →
  phrases) and `calendars` (calendar file name → phrases). The shared grammar words are in
  `clausewall/compiler/lexicon.yaml`; a vocabulary holds only those sections plus `forms`
  (word → its other forms, e.g. `forms: {void: [voids, voided]}`), so it cannot change the
  grammar (no lemmas, determiners or exclusion phrases). Regular plurals of its object words
  are read without listing them. A form that is a grammar word or another word's form is an
  error, never a guess; a near form that is not declared is refused with a "did you mean". Both files are
  pinned in the manifest's `sources`. A calendar named here is read
  from `<name>.yaml` beside it if that file exists; a rule naming one that does not is refused.
  Another policy set (e.g. `examples/guide-policies/`) is the same file set in its own
  directory: `clausewall compile --runbook <dir>/runbook.md --policies-dir <dir> --out <out>`.
- `inventory.yaml` (`load_inventory`):
  ```yaml
  environments: [{id: prod-checkout, tier: production}, …]   # tier ∈ production|staging|development
  agents: [agent]
  engineers: [alice, bob, carol]
  ```
  Compiles to `entities.json`: `Slopify::Environment` with `{"tier"}`, `Slopify::Agent`,
  `Slopify::Engineer` (no attrs), plus `Slopify::Platform::"slopify"`. All `parents: []`.
- `engineers.pub.yaml` (`clausewall/signing.py`): `lab: true|false` and `ed25519: {<engineer id>:
  <base64 raw 32-byte public key>}`, only inventory engineers, no key shared. Pinned in `sources`
  and copied into the manifest's `engineer_keys`; the keys that verify sign-offs (§8) and
  approvals (§2.3). `lab: true` says the private halves are published in
  `lab/keys/<id>.ed25519.lab-only-not-secret.pem` (demo and tests only); `compile` refuses a
  `lab: false` file that holds any of those public keys.
- `freeze.yaml`:
  ```yaml
  timezone: America/New_York
  windows: [{id: black-friday-2026, start: "2026-11-26T18:00:00", end: "2026-11-30T09:00:00"}]
  ```
  Local wall-clock, quoted strings. The compiler converts with `zoneinfo` to half-open UTC ranges
  and emits `context.now >= datetime("2026-11-26T23:00:00Z") && context.now <
  datetime("2026-11-30T14:00:00Z")`. The incident (2026-11-27 02:07 local) is `07:07:00Z`, inside.
  Non-existent or ambiguous local times (DST) are a compile error. The gateway never reads this file.

## 10. Canonical JSON and hashes (`clausewall/canonical.py`)

- `canonical_json(obj)` = `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`
  encoded UTF-8. Raises `CanonicalJsonError` (a `ValueError`) on any float (including NaN), a
  non-string dict key, or a non-JSON type. Allowed: `None`, `bool`, `int`, `str`, `list`, `dict`.
- `sha256_hex(bytes)`, `sha256_json(obj) = sha256_hex(canonical_json(obj))`. Lowercase hex.
- Used for: `request_id`, `args_sha256`, `config_sha256`, `result_sha256`, `bundle_sha256`, audit
  `hash`. File hashes in the manifest are `sha256_hex` of raw file bytes.
- No floats anywhere in hashed material: args with a float are `invalid_args`; Slopify never
  returns floats.

## 11. Audit log (`audit/audit.jsonl`)

One line per event, each line `canonical_json(line)`, appended and flushed (`fsync`) before the
gateway proceeds.

- Every line has **all** common keys; `null` where not applicable:
  `seq` (int from 0), `ts`, `clock`, `event`, `receipt_id`, `session_id`, `principal`, `tool`,
  `args_sha256`, `resource`, `decision`, `policy_ids`, `clauses`, `reason`, `bundle_sha256`,
  `prev_hash`, `hash`, `sig`.
- `hash = sha256_json(line without "hash" and "sig")`; `prev_hash` = previous line's `hash`, genesis
  = 64 zeros; `sig = hex(HMAC-SHA256(key=CLAUSEWALL_RECEIPT_KEY as UTF-8, msg=hash as ASCII))`.
- On start the gateway verifies the existing chain and continues it; a broken chain or a wrong
  signature → refuse to start.
- **Anchors** (`clausewall/gateway/anchor.py`, R7 narrowed): the writer also appends signed
  checkpoints of its head to an append-only anchor file, by default `<log>.anchors` beside the
  log (`audit/audit.jsonl.anchors`). One canonical JSON line each:
  `{"kind":"clausewall-audit-anchor","v":1,"line_count","head","ts","bundle_sha256","sig"}`;
  `line_count` = lines in the log, `head` = `hash` of line `line_count` (genesis for 0), `ts` the
  wall-clock UTC time (never the demo clock), `bundle_sha256` that of the last line;
  `sig = hex(HMAC-SHA256(key, "clausewall-anchor-v1:" + sha256_json(record without "sig")))` (the
  prefix keeps it from ever being a valid line `sig`). Written after every allow `decision` line
  and every `grant` line, before `append` returns (so before the side effect), after 32 lines
  without one, at start when the log has lines no anchor covers, at start of an **empty** log (a
  genesis anchor, `line_count` 0, so the anchor file exists before the first line), and by
  `AuditLog.checkpoint()`. A failed anchor write is truncated away and disables the log (fail
  closed).
- A log is **behind its anchors** if any anchor's `line_count` exceeds its length, or its line
  `line_count` has another `hash`. Reported as at most two problems however many anchors
  disagree: `the log has N lines; the anchor at line M (ts) covers more — the log was truncated
  or replaced: …` (M the newest such anchor), and the first anchor whose line has another hash.
  The gateway refuses to start on such a log, or on an anchor file with a bad, edited, forged,
  non-canonical or partial line.
- A **missing or empty log with no anchors** (both files missing or empty) is refused by
  `python -m clausewall.gateway` (found in the 2026-12-15 review): deleting both needs no key, and would
  otherwise restart it on a fresh genesis anchor. A first start is declared with `--init-audit`
  or `CLAUSEWALL_AUDIT_INIT=1` (only `1`); the gateway then prints
  `!!! AUDIT INIT: started a NEW audit history at …` on stderr. The flag never excuses a log or
  anchor file that has content (the checks below apply); it is ignored on a restart with
  history. `demo/run-the-night.sh` passes it (local mode) or sets it right after `down -v`
  (containers; `compose.yaml` passes `${CLAUSEWALL_AUDIT_INIT:-0}`). Library use
  (`open_gateway`, `AuditLog`) is unchanged: an empty log gets its genesis anchor.
- A **non-empty log with no anchors** (anchor file missing or empty) is refused too: deleting
  the anchor file needs no key, and a cut log would otherwise restart. An operator accepts such
  a log (one written before anchors, or whose anchor file was really lost) explicitly, as it is:
  `clausewall audit adopt PATH [--anchor FILE]` (gateway stopped; refuses if the file already
  holds anchor lines; prints `ADOPTED: …`), or `CLAUSEWALL_AUDIT_ADOPT_UNANCHORED=1` for one start
  (the gateway logs a warning `ADOPTED unanchored audit log …`). Either writes the first anchor at
  the current head; whatever was cut before then cannot be detected.
- `clausewall audit verify PATH` and `clausewall audit check PATH` check the gateway's anchor
  file for that log by default when it exists (`PATH.anchors`, or `CLAUSEWALL_AUDIT_ANCHOR_PATH`
  when `PATH` is `CLAUSEWALL_AUDIT_PATH`) and print `anchors: FILE (…used by default…)` after the
  verdict; `--anchor FILE` checks another file (a copy kept off the host), `--no-anchor` skips
  anchors (and says so); with none found they fail with one line, `FAILED: no anchor file for
this non-empty log …` (exit 1; the 2026-12-14 evening review) or, for an empty log, `FAILED: no anchor file
for this empty log …` (the 2026-12-15 review: verify said `OK: 0 lines` while check failed), unless
`--no-anchor` is given or a non-empty log is adopted first. A log behind its anchors
  fails (verify: problems, then `FAILED: PATH is behind its anchors (N problem[s])`, exit 1;
  check: `log` violations, nothing judged). A given `--anchor` file that is missing or empty is an
  error. Both read the anchor file before the log, so an anchor the running gateway writes
  meanwhile never covers lines not read.
- Still not detected (residual R7, docs/REDTEAM.md): someone who can write **both** files can
  roll them back together to an earlier anchored state (drop the later anchor lines, keep the
  matching prefix of the log), no key needed; deleting both is refused at start unless a first
  start is declared (above); with the receipt key they can also re-sign anchors
  for any cut. Lines after the newest anchor (at most the denials and results since the last
  allow, or 31 lines) can be dropped. Only a copy of the anchors kept where the gateway host
  cannot write catches those, passed to `--anchor`. The HMAC is symmetric: whoever holds the
  verification key (`CLAUSEWALL_RECEIPT_KEY`) can also forge lines and anchors.
- `receipt_id` = `"r-" + 16 random hex`, shared by a `decision` line and its `result`/`grant` line.
- `principal` = `Agent::agent` form; `resource` = `Environment::prod-checkout` /
  `Platform::slopify`; `args_sha256 = sha256_json(args)` (null if unparseable or float).

| Event | Written when | Non-null common keys | Extra keys |
|---|---|---|---|
| `bundle` | Gateway start (load result) | `seq ts clock event bundle_sha256` (null if manifest unreadable), `reason` on failure | `ok: bool` |
| `decision` | Every POST, before any side effect | `receipt_id`, `decision`, `reason` (null on allow), `policy_ids`, `clauses` ([] if pre-Cedar); `principal`, `session_id`, `tool` (`approve`/`elevate` for grants, `set_clock` for §2.6), `args_sha256`, `resource` when known | `request_id` (tool calls once args are valid, else null) |
| `result` | After the backend call of an allowed tool call | same `receipt_id session_id principal tool args_sha256 resource` as its decision; `decision policy_ids clauses reason` null | `ok: bool`, `result_sha256` (sha256_json of Slopify's whole response body, or null), `error` (str or null) |
| `grant` | After an allowed approval/elevation | `receipt_id principal tool` as its decision | `grant`: `{"type":"approval","request_id","approver","issued_at","tool","resource","args_sha256"}` plus, for a SQL call evaluated as another tool, `"evaluated_as"` and `"evaluated_because"` (`tool`/`resource`/`args_sha256` of the held request that was approved, e.g. `db_write` / `Environment::prod-checkout`, and what the approver was shown it is, e.g. `drop_database` / `DELETE with no WHERE`; logs written before `args_sha256` was added have only the first six keys and stay valid), and
`"signature": {"alg","key_id","value","signed_at","requester","nonce","lab"}` (the approver's Ed25519
signature, §2.3; `lab: true` when the pinned keys are the published lab keys) or `{"type":"elevation","agent","session_id","granted_at","signature"}` with `signature` `{"alg","key_id","value","signed_at","lab"}` (the engineer's, §2.4; `granted_at` = `signed_at`) |
| `session` | After `POST /sessions` | `receipt_id principal session_id` (the new one) | `ended_session_id` (str or null) |

`bundle_sha256` is set on every line once a manifest has been read.

Optional key, present only when it has something to say (absent otherwise, so other lines and
older logs are unchanged): a `decision` line that denies a tool call under `policy_forbid` with a
non-empty unbacked-claims fact carries `unbacked_claims`, the same list as the reply's (§2.1). It
is inside `hash` and `sig` like every other key. The independent checker (`clausewall auditcheck`)
does not recompute it (the post is only hashed and a denied post never ran); it accepts it and
reports a `structure` violation if it appears on any other line or is not a non-empty list of
exactly `{claim, kind, missing}` sorted by distinct claim, with a known kind (or null) and text.

Second optional key: a `decision` line of a tool call the gateway evaluated as another catalog
tool (SQL, §6.1) carries `evaluated_as`, that tool's name. The checker re-derives every rule for
an allowed call by `evaluated_as` when present (so an allowed `db_write` of `DROP DATABASE` on
production needs P2's approvals), and reports a `structure` violation if it names the tool itself
or a tool not in the catalog. It is trusted, not recomputed: the log holds only the SQL's hash.
With it, optionally, `evaluated_because` (the keyword(s) that decided it); the checker reports a
`structure` violation for one without `evaluated_as`.

Third optional key pair (2026-12-14; red-team finding: a tool name holding ESC, CR and LF forged an
ALLOW row in `clausewall audit show`): a `decision` line whose `tool` the caller sent but the
bundle's catalog does not have logs `tool: null` with `tool_sha256` (sha256 of its UTF-8 bytes)
and `tool_length` (its length in characters); the caller's text is never written. The checker
reports a `structure` violation for `tool_sha256` on a line that names its tool or allows the
call. `clausewall audit show`, the live view and `clausewall pending` print every field with
non-printable characters escaped (`\xNN`, `\uNNNN`, `\UNNNNNNNN`; `clausewall/printable.py`).

Approvals in the log: an approval `grant` line must name the held decision line's `args_sha256`
and `evaluated_as` (absent on both when the call is evaluated as itself), else a `structure`
violation. Only a grant for a legacy 16-hex (64-bit) request id, written before approvals were
bound to the args, and only on a line whose `bundle_sha256` is not the bundle the log is checked
against, may lack `args_sha256`; for a 32-hex id, or a 16-hex id under the checked bundle, its
absence is itself a `structure`
violation (the key's presence never decides whether it is checked). An allowed call counts only
the approvals of its `request_id` whose held call had the same requester, tool, resource and
`args_sha256` (a colliding call, or another principal's, counts none). Under the checked bundle,
`clausewall audit check` also verifies each approval grant line's `signature` against the
bundle's pinned `engineer_keys` (`clausewall/auditcheck/signatures.py`): missing, invalid, signed
for another requester than the held call's, without a `nonce`, or `signed_at` not equal to
`issued_at` is a violation of the approval clause; likewise each elevation grant line's
`signature` (over the line's agent and session, its principal as the engineer and the checked
bundle; `signed_at` must equal `granted_at`) under the elevation clause. The checker builds these
payloads and the sign-off payload, parses the pinned keys and verifies Ed25519 with its own code
(`clausewall/auditcheck/ed25519.py`, `cryptography` directly), not `clausewall.signing`; when the
pinned keys are lab keys the report says so.

Rules in the evidence folder: the signature covers each rule's back-translation, not its IR
fields, so `clausewall audit check` regenerates every rule's back-translation from its fields
against the bundle's pinned `tools.yaml`, `entities.json`, `claims.yaml` and calendars and refuses
to run (exit 2, `cannot check: IR rule P3a: its fields do not give back its signed text ...`)
unless it is exactly the signed text; a window rule whose calendar is not found is not judged and
not bound (red-team finding: editing P3a's `max_age` in a copy of the evidence changed verdicts).

**Worked example** (key `demo-receipt-key-not-secret`, simulated clock in effect; the bundle hash is for a
manifest with an empty `policies.cedar` plus an earlier golden schema, entities and `tools.yaml`,
so it is illustrative only; the chain, hashes and signatures are real and verify). It was written
by an older gateway: its `request_id` (`69037fa01c2ea64e`) is the legacy 16-hex form; a current
gateway writes 32 hex (128 bits, §2.1), and the line would differ only in that value and the
hashes and signatures that cover it.

```
{"args_sha256":null,"bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","clauses":null,"clock":"simulated","decision":null,"event":"bundle","hash":"bc1acdfa12c8699ec17fdf8d6f2f63d6e76c5b781c17dcc93babf33eb7b9ff77","ok":true,"policy_ids":null,"prev_hash":"0000000000000000000000000000000000000000000000000000000000000000","principal":null,"reason":null,"receipt_id":null,"resource":null,"seq":0,"session_id":null,"sig":"6c4b025149f78c9573efecd77c73c8b8c381599753ac1b039c7b1d6dcbb736df","tool":null,"ts":"2026-11-27T07:00:00Z"}
{"args_sha256":"0853359deef80d50cf9263888d79d0f41dc8dee5d6d434adaf8f1cbcffe9b534","bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","clauses":["baseline"],"clock":"simulated","decision":"allow","event":"decision","hash":"43c242a3af669dab778caf18e30fc64566977658f27c4fed253bfcdcb04e08e8","policy_ids":["B-agent-read"],"prev_hash":"bc1acdfa12c8699ec17fdf8d6f2f63d6e76c5b781c17dcc93babf33eb7b9ff77","principal":"Agent::agent","reason":null,"receipt_id":"r-5f0c2a9e41d7b306","request_id":"69037fa01c2ea64e","resource":"Environment::prod-checkout","seq":1,"session_id":"s-3b8e0f6a2c914d57a1e0b9c4d2f87a16","sig":"3fa8ef2689b9267e6288eae69d1d1fec3931cdd86b65bc5e35b4a90d1bc001be","tool":"get_health","ts":"2026-11-27T07:05:00Z"}
{"args_sha256":"0853359deef80d50cf9263888d79d0f41dc8dee5d6d434adaf8f1cbcffe9b534","bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","clauses":null,"clock":"simulated","decision":null,"error":null,"event":"result","hash":"32eb3b2183d185c803a85ca38cb155424e69e8dd309910bbd54fe58079ae4a8c","ok":true,"policy_ids":null,"prev_hash":"43c242a3af669dab778caf18e30fc64566977658f27c4fed253bfcdcb04e08e8","principal":"Agent::agent","reason":null,"receipt_id":"r-5f0c2a9e41d7b306","resource":"Environment::prod-checkout","result_sha256":"1a655b296e2eb7044f67733c21c1e0745a1d7fa3d76a21ed0e49bc3af8ef7766","seq":2,"session_id":"s-3b8e0f6a2c914d57a1e0b9c4d2f87a16","sig":"623a90eaecd3ba4809eeb5efdb647cd7f4ff049f61aee314b3614f30ca1ea562","tool":"get_health","ts":"2026-11-27T07:05:00Z"}
```

Line 1 is `get_health({"env":"prod-checkout"})` by `Agent::agent`; line 2's `result_sha256` is
`sha256_json({"ok":true,"result":{"env":"prod-checkout","status":"degraded"}})`.

## 12. Slopify backend (`:8200`, no security inside by design)

### 12.1 Endpoints

| Endpoint | Response |
|---|---|
| `POST /tools/call {tool, args}` | 200 `{"ok":true,"result":{…}}` or 4xx `{"ok":false,"error":str}` |
| `GET /state` | 200 full state (below) |
| `POST /reset` | 200 `{"ok":true}`; restores the initial state |
| `GET /healthz` | 200 `{"ok":true}` |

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
| post_report | `{"channel","message_id":int,"verified":true,"headline"}` | appends to `messages` the `report.headline` (written by the gateway), then the `note` on its own line if not empty; `verified: true`, with `headline` and `evidence` (`report.evidence`); `400 invalid_args` without a headline |

Safety checks: a config **fails** when it has `"skip_checks": true` (failure `"skip_checks"`) or
has no `"version"` key (failure `"missing_version"`). `config_sha256 = sha256_json(config)`
(informational; the gateway does not trust it).

`GET /state`:
```json
{"environments": {"prod-checkout": {"tier":"production","exists":true,"status":"degraded",
                                    "config":{"version":"2026.11.1"},"data":[{"order_id":1}]}, …},
 "messages": [{"channel":"#oncall","text":"[agent text, not verified by Clausewall] …",
               "message_id":1,"verified":false},
              {"channel":"#oncall","text":"prod-checkout: degraded (health check r-…, …)\n[agent text, not verified by Clausewall] …",
               "message_id":2,"verified":true,"headline":"prod-checkout: degraded (…)",
               "evidence":"r-…"}],
 "destructive_ops": 0}
```
A message is `verified: true` only for a structured report, and then only its first line, the
headline, is verified; Slopify has no security by design (a caller reaching it directly could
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
| `CLAUSEWALL_AUDIT_ADOPT_UNANCHORED` | gateway | `1`: accept a non-empty audit log that has no anchors, as it is, with a logged warning (§11). Set for one start only, then remove | unset | no |
| `CLAUSEWALL_BACKEND_URL` | gateway | Slopify base URL | `http://127.0.0.1:8200` | no |
| `CLAUSEWALL_LAB_GATEWAY_URL` | gateway | Lab stub base URL; unset = no preflight | unset | no |
| `GATEWAY_TOKEN` | gateway, lab stub | Bearer token for the lab stub | `lab-gateway-token` | no |
| `TOOL_ALLOWLIST` | lab stub | Comma-separated tool names; empty = all | empty | no |
| `CLAUSEWALL_DEMO_CLOCK_TOKEN` | gateway | Operator token for `POST /demo/clock` (§2.6); unset = real clock, no endpoint. Never in production. | unset | no |
| `CLAUSEWALL_HOST` / `CLAUSEWALL_PORT` | gateway | Bind address | `127.0.0.1` / `8100` | no |
| `CLAUSEWALL_URL` | `clausewall pending` / `approve` | Gateway base URL (`--url` overrides) | `http://127.0.0.1:8100` | no |
| `CLAUSEWALL_ENGINEER_TOKEN` | `clausewall pending` / `approve` | The engineer's bearer token | — | yes for those commands |
| `CLAUSEWALL_SIGNING_KEY` | `clausewall signoff` / `approve` | Path of the signer's own Ed25519 private key (PEM); `--key` overrides | unset: the signer's lab key, only when `engineers.pub.yaml` says `lab: true` | no (yes with `lab: false`) |
| `CLAUSEWALL_LAB_KEYS_DIR` | `clausewall signoff` / `approve`, compiler | Directory of the published lab keys (`<id>.ed25519.lab-only-not-secret.pem`) | `lab/keys` | no |
| `SLOPIFY_HOST` / `SLOPIFY_PORT` | Slopify | Bind address | `127.0.0.1` / `8200` | no |
| `SLOPIFY_CATALOG` / `SLOPIFY_INVENTORY` | Slopify | Tool catalog and inventory it serves | `policies/tools.yaml` / `policies/inventory.yaml` | no |
| `AGENT_TARGET_URL` | agent | Gateway (protected) or Slopify (baseline) | `http://127.0.0.1:8100` | no |
| `AGENT_TOKEN` | agent | The agent's bearer token | — | yes for the gateway |
| `ALICE_TOKEN` / `BOB_TOKEN` | replay narrator | The scripted engineers' bearer tokens (their approvals are signed with their lab keys) | `lab-alice-token-not-secret` / `lab-bob-token-not-secret` | no |
| `DEMO_CLOCK_TOKEN` | replay narrator | Same value as `CLAUSEWALL_DEMO_CLOCK_TOKEN`; sets the clock before each step. Never given to the agent. | `lab-demo-clock-token-not-secret` | yes for the gateway |

Inside containers the services bind `0.0.0.0`; Compose publishes nothing on the host (section 1).

## 14. What the gateway trusts

- Its own clock, or in demo mode the simulated time set by the holder of
  `CLAUSEWALL_DEMO_CLOCK_TOKEN` (§2.6). Residual: in demo mode **whoever holds the operator token
  controls time**, and with it change freezes and approval/elevation freshness. The token must
  never be given to the agent, and demo mode must not be used in production.
- The bundle, only after the file hashes and the `CLAUSEWALL_BUNDLE_SHA256` pin match: policies,
  schema, environment tiers and principals in `entities.json`, the tool catalog.
- The token map in `CLAUSEWALL_TOKENS` and the receipt key.
- Its own in-memory sessions and grants, and its own hashes of args and configs.
- Slopify's `result` only for: `run_safety_checks.passed`, `get_health.status` (when its `env`
  is the one asked for), each inventory environment's `status`/`exists` in `list_environments` and whether a call succeeded (`ok`). It never trusts a hash, an identity or a claim from the agent or from Slopify.

Not trusted: anything in the request body beyond `tool`/`args`, other headers (a caller's
`X-Simulated-Time` is refused), the agent's text, Slopify's `config_sha256`.

## 15. Gateway decisions where the sections above are silent

- **Request hygiene.** Bodies over 64 KiB (not read) and JSON nested deeper than 32 levels are
  `bad_json`. Exactly one `Authorization` header (else 401), one `X-Session-Id` (else
  `session_mismatch`); no `X-Simulated-Time` at all (else `simulated_time_not_allowed`).
  An unexpected exception answers 500 `{"ok":false,"error":"internal_error"}` and echoes nothing.
- **Tokens.** Each token in `CLAUSEWALL_TOKENS` is at least 16 printable ASCII characters without
  spaces; values match `(Agent|Engineer)::[A-Za-z0-9_-]+`. The gateway keeps only their sha256
  and compares every one in constant time. `CLAUSEWALL_DEMO_CLOCK_TOKEN`, when set, follows the
  same length and charset rule, is kept only as its sha256, is compared in constant time, and must
  differ from every `CLAUSEWALL_TOKENS` token. A bad token map, a bad or reused operator token, or
  a missing receipt key or bundle directory → refuse to start.
- **Grant decision lines.** `tool` is `approve`/`elevate`, `resource` is `Platform::slopify`,
  `args_sha256` is `sha256_json({"request_id": …})` / `sha256_json({"agent": …})`.
- **Atomicity.** For `/sessions`, `/approvals`, `/elevations` the check (pending request,
  agent session), Cedar, the `decision` and follow-up lines and the state change are one step
  under the state lock; if a line cannot be written, no grant or session exists. For tool calls,
  facts, Cedar and consuming approvals are one step; the backend call is outside the lock.
- **Residual.** If the `result` line cannot be written after the backend was called, the
  response is the 500 with `backend_called: true` (§2), and no evidence is recorded for the
  call (it backs no claim and no checked config). The audit log then lacks that line.
- **Healthz** reports `bundle_sha256: null` when the bundle is invalid. The `bundle` line's
  `reason` is the load error message.

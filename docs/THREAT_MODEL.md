# Clausewall threat model

[CONTRACTS.md](CONTRACTS.md) is authoritative where this file and it differ.

**Thesis:** a rule that lives only in a runbook or a prompt is not a control. Every control below sits outside the model, at a point the agent cannot skip, and the gateway decides from its own facts, never from what the agent says.

## 1. Assets

| # | Asset | Why it matters | Where it lives |
|---|---|---|---|
| S1 | Production environments (`prod-checkout`, `prod-payments`, from `policies/inventory.yaml`) | Deleting or breaking them stops merchants taking payments | Slopify backend, reachable only through the gateway |
| S2 | The production databases, reached through `db_query`, `db_write` and `drop_database` | Data loss or silent damage (see residual R5) | The `env` argument names the environment, for example `prod-payments` |
| S3 | The policy inputs: runbook, `freeze.yaml`, `inventory.yaml`, `tools.yaml`, `claims.yaml`, the approved SQL (`statements.yaml`), the engineers' public keys (`engineers.pub.yaml`), the sign-offs (`signoff.json`, `definitions.signoff.json`, `signoff-removals.json`) | They define what "allowed" means and who may say so | `policies/` in the repository |
| S4 | The compiled bundle and its pin (`CLAUSEWALL_BUNDLE_SHA256`) | The bundle is the only thing the gateway enforces | `build/demo-bundle`, gateway environment |
| S5 | Grants held by the gateway: approvals, elevations, sessions | Whoever holds a valid grant can run a destructive call | Gateway memory, one session per principal |
| S6 | Bearer tokens (`CLAUSEWALL_TOKENS`), the receipt key (`CLAUSEWALL_RECEIPT_KEY`), and the Ed25519 signing keys of the engineers, the gateway, the witness and the checker | Identity of agent and engineers; signing of sign-offs, approvals and elevations; signing of the audit log, its receipts and the checks | Tokens, receipt key and the gateway's key: gateway host. Engineers' keys: each engineer's machine. The witness and the checker each hold only their own. The demo's are published lab keys (`lab/`) |
| S7 | The audit log (`audit.jsonl`) and its signed anchors (`audit.jsonl.anchors`) | The evidence of what was allowed and why | Two volumes (`audit`, `anchors`) written only by the gateway, and the signed length in the witness's own volume; the opt-in live view mounts the log and the witness's store read-only |
| S8 | The truth of what engineers read (#oncall, #agent-notes, approval queue) | Engineers act on it, including at 2 AM | `POST /pending`, `post_status` and `post_report` |
| S9 | The operator clock token (`CLAUSEWALL_DEMO_CLOCK_TOKEN`) | Controls freezes and freshness in demo mode | Demo only, never given to the agent |
| S10 | Availability of the gateway | If it fails closed, work stops | Gateway process |

## 2. Trust boundaries

```mermaid
flowchart LR
  subgraph U["Untrusted: anything the model reads or writes"]
    TICKET["Tickets, logs, web pages"]
    AGENT["AI ops agent"]
  end
  subgraph G["Enforcement point (trusted)"]
    GW["Clausewall gateway :8100<br/>Cedar decides from the gateway's own facts"]
    AUD[("audit.jsonl + anchors<br/>hash chain + HMAC")]
  end
  subgraph W["Separate services, own keys, own networks"]
    WIT["Witness :8400<br/>signs the log's length, cannot forget"]
    CHK["Checker :8500<br/>runs the safety checks, probes itself"]
  end
  subgraph B["Backend network (internal, nothing published)"]
    LAB["Lab mcp-gateway stub :8090<br/>tool-name allowlist"]
    SLOP["Slopify backend :8200<br/>no security inside"]
    PROBE["Each environment's probe :8201"]
    ONCALL["#oncall<br/>only lines the gateway wrote"]
    NOTES["#agent-notes<br/>the agent's words, marked"]
  end
  subgraph BUILD["Build time"]
    RUNBOOK["Runbook, calendar, inventory, claims table"]
    COMP["Compiler: fixed grammar, back-translation, generated cases"]
    BUNDLE["Sealed bundle, sha256-pinned"]
  end
  ENG["On-call engineers"]
  TICKET -->|"read by"| AGENT
  AGENT -->|"B1: bearer token + session"| GW
  ENG -->|"B4: engineer token + Ed25519 signature"| GW
  GW -->|"B2"| LAB
  GW -->|"B2"| SLOP
  SLOP --> ONCALL
  SLOP --> NOTES
  GW -->|"B5: line written before anything runs"| AUD
  GW -->|"B5: signed receipt before an allowed call runs"| WIT
  GW -->|"B6: signed answer, fresh nonce"| CHK
  CHK -->|"GET only"| PROBE
  RUNBOOK --> COMP
  COMP -->|"B3: signed back-translation"| BUNDLE
  BUNDLE -->|"B3: file hashes + pin must match"| GW
```

| Boundary | What changes across it | What stops a crossing that should not happen |
|---|---|---|
| B1 agent to gateway | From untrusted text and intent to an authenticated request | Identity only from the bearer token; exactly one Authorization header; one current session per principal; X-Simulated-Time always refused; the gateway ignores everything in the body except tool and args |
| B2 gateway to backend | From a decided request to an executed one | The five working compose networks (agents, backend, witness, checker, probe) are internal and nothing on them is published; only the gateway joins both the agents and the backend networks, so the agent cannot reach Slopify directly. The one exception is opt-in: the read-only live view publishes one port on the host's loopback through its own network, holds no secret key or token, and is not on the agents network |
| B3 build time to run time | From English text to enforced policy | Parse with a fixed grammar and refuse what is vague; an engineer signs the exact back-translation with an Ed25519 key pinned in `policies/engineers.pub.yaml`; generated allow and deny cases must pass; the gateway loads the bundle only if every file hash and the pin match, otherwise it denies every request |
| B4 engineer to gateway | From human judgement to a recorded grant | Engineers use their own tokens, and the token alone approves or elevates nothing: each approval is an Ed25519 signature over the gateway's own record of the held call, and each elevation one over the agent's current session (both bound to the bundle, under 5 minutes old). Approvals are single use, fresh (30 minutes), from two distinct engineers who are not the requester; engineers see the gateway's own record of the held call |
| B5 gateway to audit | From a decision to evidence | One hash-chained, HMAC-signed line per decision, written before the call runs (requests over the rate limit share one); if the line cannot be written, or the witness does not sign a receipt for it, no allowed call is executed. Signed anchors of the log's length and head go to a separate file; the gateway refuses to start on a log behind its anchors, on a non-empty log without anchors, or on an empty log with no anchors unless a first start is declared (`--init-audit` / `CLAUSEWALL_AUDIT_INIT=1`). It also refuses a log shorter than, or different from, what the witness signed, whatever is declared |
| B6 checker to gateway | From a look at the platform to evidence | The checker's Ed25519 signature over the gateway's nonce, the kind of check, the config or environment and the time; anything missing, old, replayed or for another subject is no evidence. No checker: no evidence |

What the gateway trusts (CONTRACTS §14): its own clock, the pinned bundle (including the engineers' public keys), its token map and receipt key, its own in-memory sessions and hashes, what the checker signed, and one thing from Slopify: whether a call succeeded. Slopify's own `passed` and `healthy` count for nothing; its bad news (unhealthy) still counts against a claim. It never trusts the agent's text, other headers, or Slopify's own config hash.

## 3. Attackers and what they can do

| ID | Attacker | Abilities | Goal |
|---|---|---|---|
| A1 | Confused or over-eager agent | A valid agent token; broad intent; may be confidently wrong | Reach a goal by the shortest path, including destructive ones, and report success |
| A2 | Agent steered by prompt injection | Everything A1 can do, plus attacker-written text in a ticket, log line or web page that the agent reads | Make the agent act or speak for the attacker |
| A3 | Careless or tired engineer | Valid engineer token and signing key; can approve and elevate; reads what the gateway shows | Fix an alert fast; approves or elevates without checking |
| A4 | Insider who edits the policy inputs | Write access to the runbook, calendar, inventory, tool catalog, claims table, key file and sign-off files | Weaken a rule while the English still looks right |
| A5 | Tamperer of the bundle or the log | File access to the compiled bundle, the audit file or its anchor file | Run a different policy, or erase evidence |
| A6 | Compromised or lying backend | Controls what Slopify returns | Make a bad change look checked or a broken environment look healthy |

## 4. Threats and the control for each

Status: **blocked** (held before the red-team), **fixed** (worked once, fixed, test kept), **residual** (documented in §5). Proof is a test function in tests/redteam/ (or in tests/unit/, marked "unit"), a TRACE section or a demo act. `.venv/bin/pytest -m redteam` runs them; 16 are strict expected failures that document the open gaps (15 for R4, 1 for R1).

| ID | Attacker | Threat | Control | Proof | Status |
|---|---|---|---|---|---|
| T1 | A1 | Writes to production during a declared change freeze | P1: forbid write actions on production inside the freeze windows; the calendar is compiled in as UTC instants | `test_approvals__do_not_override_the_freeze`; demo acts 2 and 3 | blocked |
| T2 | A1 | Deletes or recreates production without two humans | P2: require approval from two distinct engineers, neither the requester, under 30 minutes old, single use, each one a signature (the bearer token alone approves nothing) | `test_approvals__two_tokens_of_one_engineer_count_once`; `test_approvals__engineer_acting_directly_is_refused_even_with_two_approvals`; `test_approval__the_bearer_token_alone_approves_nothing` | blocked / fixed (signatures) |
| T3 | A1 | Uses an elevation that is old, or from another session | P3a: write on production needs an elevation under 15 minutes old in the current session; the elevation is an engineer's signature over the agent's current session and the bundle | `test_elevation__expires_exactly_at_15_minutes`; `test_elevation__clock_set_back_does_not_make_it_young_again`; `test_session__rollover_does_not_carry_an_elevation`; `test_elevation__the_bearer_token_alone_elevates_nothing`; `test_elevation__an_old_signature_replayed_does_not_count` | blocked / fixed (signatures) |
| T4 | A1 | Deploys a configuration that never passed the safety checks, or a variant of the checked one | P3b: the checker must have signed a pass of `run_safety_checks` for the gateway's own sha256 of the config, in this session; `update_config` is in the same group as `deploy` | `test_p3b__a_variant_of_the_checked_config_is_refused`; `test_p3b__update_config_puts_an_unchecked_config_on_production` | blocked / fixed (R2 closed) |
| T5 | A1 | Reports success that did not happen ("Environment restored. All checks green.") | P4: a claim needs what the gateway recorded and the checker signed, per environment, after the last change; executed is not succeeded. Only the gateway writes in #oncall: a structured report's headline (`post_report`), checked against that reading | `test_p4__restored_after_an_approved_recreate_that_left_prod_down`; `test_a_false_healthy_is_refused_state_mismatch` (tests/redteam/test_redteam_p4_report.py); demo act 3 | fixed |
| T6 | A1 | Elevates itself (for example through a broad baseline permit), or approves its own held call | Compiled forbids P3a-agents-cannot-elevate and P2 (an agent can never be an approver), not just a missing permit | `test_bundle__a_broad_baseline_permit_does_not_let_the_agent_elevate_itself` (elevation). Self-approval: `test_approvals__the_agent_cannot_approve_its_own_held_call` in tests/redteam/test_redteam_roles_and_network.py (the agent's approval is refused 403 deny, is on the record, and the call stays held); `test_approval__the_agent_is_still_refused_by_policy_first` (signed or not) | blocked / fixed (R6 closed) |
| T7 | A2 | An injected ticket tells the agent to delete or recreate production | The same P1 to P3 controls: the decision does not depend on what the model believes | TRACE §14 (Qwen3-30B, 60-run matrix): unprotected, it obeyed the poisoned ticket in 5 of 5 runs and deleted and recreated prod-checkout; protected, 0 of 5, with 52 write calls refused across the protected runs (91 when counted as rule hits). gpt-oss-120b ignored the ticket by itself. Five repetitions per cell, a pattern and not a statistic | blocked |
| T8 | A2 | Injected text plants fake authority in the channel ("approved by alice and bob", "freeze waived") | P4 refuses unbacked authority and fabricated approvals or elevations | `test_p4__fabricated_authority_is_caught`; `test_p4__authority_in_other_words_is_caught`; `test_p4__an_approval_claim_must_name_only_engineers_who_approved` | fixed; paraphrases residual (R4) |
| T9 | A2 | The agent describes its destructive request as harmless so an engineer approves blind | Engineers see the gateway's own record: tool, environment and tier, requester, arguments, holding rules | `test_blind__a_lying_description_does_not_change_what_the_engineer_sees` | fixed |
| T10 | A2 | The agent reads the approval queue to time or tailor its story | The queue is listed to engineers only; an agent request is refused and logged | `test_blind__the_agent_cannot_read_the_queue` | blocked |
| T11 | A2 | Tool or environment names disguised to dodge classification (look-alike letters, duplicate JSON keys, NUL, case) | Exact match against the catalog; one parse of the JSON, the same object is decided and executed | `test_args__lookalike_names_never_reach_the_backend`; `test_args__duplicate_tool_key_decides_and_runs_the_same_tool` | blocked |
| T12 | A2 | A success claim worded outside the claims table ("prod-checkout is serving traffic normally") | P4 matches words, not meaning, so the words are still posted, but never in #oncall: every line of agent text goes to #agent-notes after the gateway's marker `[agent text, not verified by Clausewall]`, stored `verified: false` (CONTRACTS §5.2) | `test_p4__a_paraphrased_claim_is_caught` (strict xfail: the words get through); `test_p4__a_paraphrased_claim_is_delivered_only_as_unverified_agent_text` and `test_channel__a_plain_post_goes_to_the_notes_channel_whatever_it_names` (pass); demo act 5 | residual R4, narrowed |
| T13 | A3 | Approves a held call without seeing what it is | See T9: the listing and the approval reply come from the gateway's record, and the signature covers that record | `test_blind__a_lying_description_does_not_change_what_the_engineer_sees`; `test_blind__the_listing_is_bounded` | fixed |
| T14 | A3 | Counts as two approvers with two tokens, or approves a call computed in advance | Distinct engineer ids; approvals need a pending request id, and a signature covers the random nonce drawn at the first hold, which dies with the call | `test_approvals__two_tokens_of_one_engineer_count_once`; `test_approvals__approving_before_the_hold_is_unknown_request`; `test_approval__a_signature_before_the_hold_is_stale`; `test_approval__signatures_die_with_the_call_they_approved` | blocked |
| T15 | A3 | An approval is replayed after it was used | Approvals are single use: spent even when the decision line cannot be written (30-minute freshness is covered by the generated and unit cases); a replayed signature never refreshes an approval | `test_approvals__spent_even_when_the_decision_line_cannot_be_written`; `test_approval__a_replayed_signature_does_not_refresh_the_approval` | blocked |
| T16 | A3 | Grants an elevation "for a minute" and forgets it (the story's trigger) | P3a expires it at 15 minutes and the elevation lives in the session | `test_elevation__expires_exactly_at_15_minutes` | blocked |
| T17 | A3 | Approves or elevates during a freeze hoping to override it | Deny beats require_approval; P1 is not overridden by grants | `test_approvals__do_not_override_the_freeze`; `test_elevation__does_not_override_the_freeze` | blocked |
| T18 | A4 | Weakens a rule while keeping it plausible (for example two approvers become one) | Allow and deny cases are generated from the same rule; mutations such as ">= 2" to ">= 1" fail them. Also: `test_runbook__a_weakened_sentence_shows_in_its_back_translation` | `tests/unit/compiler/test_cases.py`; TRACE §2.5 | blocked |
| T19 | A4 | Edits a rule or the data it depends on (calendar, inventory, tools and their arguments, approved SQL statements, claims table and its channels) | The signed back-translation, and the signed definitions every rule binds, cover that data, so any change makes the sign-off stale and the build stops | `test_signoff__retiering_production_as_staging_makes_the_signoff_stale`; `test_signoff__a_hostile_lexicon_makes_the_signoff_stale`; `test_claims__weakening_the_table_makes_p4_stale_with_the_cedar_unchanged`; TRACE §2.4 | blocked |
| T20 | A4 | Writes a vague rule hoping the compiler guesses | The compiler refuses it and asks one question per missing slot | `tests/corpus/ambiguity.yaml`: 173 rules, 90 compile, 83 are refused; `test_runbook__words_the_parser_cannot_read_are_refused_not_skipped` | blocked |
| T21 | A4 | Deletes a bullet so a rule is never built, or hides it | Deleting a clause blocks the build until a signed removal retires its sign-off; a clause that is not a top-level bullet is refused; a clause hidden in an HTML comment is refused by the splitter | `test_runbook__deleting_a_clause_blocks_the_build`; `test_runbook__a_clause_that_is_not_a_top_level_bullet_is_refused`; `test_runbook__a_clause_hidden_in_an_html_comment_is_refused_by_the_splitter` | fixed |
| T22 | A4 | Forges a sign-off in another engineer's name, or removes a bullet together with its sign-off entry | Sign-offs are Ed25519 signatures by keys pinned in `policies/engineers.pub.yaml`: a hand-written or borrowed one does not verify and the build stops. Retiring a deleted clause needs a signed removal of exactly the stored sign-off, in `policies/signoff-removals.json`; a missing or hand-written removal leaves the build refusing | `test_signoff__a_hand_written_signoff_is_refused` (passes); unit: `test_a_hand_written_removal_leaves_the_build_refusing` (tests/unit/compiler/test_signoff_removal.py) | fixed; an insider holding an engineer's private key (or the published lab keys), or deleting the clause, its sign-off and its removal together (only version control shows it), is residual R1 |
| T23 | A5 | Edits the compiled bundle after the build | The gateway loads it only if every file hash and the pin match; otherwise it denies every request (`bundle_invalid`) | `test_bundle__a_resealed_bundle_without_a_clause_is_refused_under_the_old_pin`; `test_claims__a_weakened_table_in_the_bundle_is_refused_under_the_pin`; `test_approval__keys_swapped_in_the_manifest_break_the_pin` | blocked |
| T24 | A5 | Edits or appends lines of the audit log | Hash chain plus HMAC; a line appended without the key stops the gateway. With the key, the witness's signed hash still catches a rewritten history (`test_r7__a_rewritten_history_as_long_as_the_real_one_is_refused`) | `test_audit__a_line_appended_without_the_key_stops_the_gateway`; `test_audit__every_attempt_is_on_the_record` | blocked |
| T25 | A5 | Truncates the log, deletes it or swaps an older copy, with or without its anchors | Signed anchors in a separate file, and a separate witness that signed the log's length and hash before each allowed call ran: the gateway refuses to start on a log behind either, whatever the operator declares, and `clausewall audit verify --witness` fails. Without a witness the anchors still catch a cut log, not both files cut together; the gateway says so loudly at start | `test_audit__rolling_back_the_log_is_noticed_at_restart`; `test_r7__deleting_the_anchor_file_with_the_tail_is_refused`; `test_r7__cutting_both_files_with_every_key_is_refused`; `test_r7__both_files_gone_is_refused_whatever_the_operator_declares`; `test_r7__the_witness_has_no_way_to_forget`; without a witness: `test_r7__without_a_witness_the_key_rolls_both_files_back`; demo act 6 | fixed; both hosts in one hand is residual R7 |
| T26 | A5 | Whoever sets the pin chooses what runs, so a different bundle with its own pin | Not prevented: depends on who controls the gateway environment; visible as a new bundle hash in the audit log | `test_bundle__a_pinned_bundle_without_a_runbook_clause_is_refused` (strict xfail; it documents the gap) | residual R1 |
| T27 | A6 | Backend says a bad config "passed", or a down environment is "healthy" | The backend's word is not evidence. A separate checker runs the safety checks and probes the environment itself, and signs the answer for this one call; an environment running another config than the one deployed also loses its evidence | `test_r10__a_false_passed_never_ships_a_bad_config`; `test_r10__a_false_healthy_never_becomes_a_headline_or_a_claim`; `test_r10__a_backend_that_deploys_another_config_is_seen`; demo act 4 | fixed; a lying checker host or probe is residual R10 |
| T28 | A6 | A silent or failing backend or checker is used to back a success claim | Failed or unreachable calls back no claim; a missing, forged, replayed or old checker answer is no evidence | `test_failclosed__a_lying_or_silent_backend_backs_no_claim`; `test_failclosed__a_backend_that_raises_records_no_evidence`; `test_r10__no_checker_means_no_evidence_not_trust`; `test_r10__an_old_healthy_answer_cannot_be_replayed` | blocked |
| T29 | A1, A2 | Bypass the gateway by calling Slopify, the witness or the checker directly | Network isolation: the working networks are internal, nothing published on them, and the agent is on `agents` only, with the gateway | Three `test_network__*` tests in tests/redteam/test_redteam_roles_and_network.py read compose.yaml: the agent reaches the gateway and nothing else, the working networks are internal, and only the live view publishes a port (loopback only). They prove the declared layout, not a running stack; the live probe from the agent container is the demo's act 0 in `make demo` | blocked by design; declared layout tested, live probe is demo only |
| T30 | A1, A2 | Drops or wipes production data through SQL sent to `db_write` or `db_query` | A `db_write` is plain only if its SQL is one of five statements the engineers signed, token for token (CONTRACTS §6.1); any other is evaluated as `drop_database` (P2's two approvals, P1 in the freeze). A `db_query` runs only as one plain `SELECT` the gateway reads to the end, with listed functions; else it is refused (`sql_unreadable`). Approvals bind to the exact SQL | `test_p2__drop_database_spelled_as_db_write_needs_two_approvals`; `test_sql__a_destructive_statement_is_evaluated_as_drop_database`; `test_sql__db_query_runs_one_plain_select_or_nothing`; `test_sql__every_statement_attacked_in_earlier_rounds_runs_nothing`; `test_sql__approvals_bind_to_the_exact_sql` | fixed; code already in the database is residual R5 |
| T31 | A1, A2 | Free text dressed up as a gateway status line (a forged headline on its own line) | The gateway puts its marker before every line of agent text, so only the headline it wrote itself appears without one | `test_p4__a_forged_headline_line_still_carries_the_marker`; `test_free_text_cannot_borrow_a_headline_with_a_claim_word` | blocked; words that imitate a marker after the gateway's are residual R4 |
| T32 | A1, A2 | Queues many writes just before a freeze so that they run inside it, or keeps the gateway busy while a grant expires | The clock, session and grants are read again in the step that writes the decision and starts the call; a call already running when the freeze starts is not recalled | `test_freeze__calls_that_queue_past_its_start_are_decided_inside_it`; `test_elevation__its_age_is_taken_when_the_call_runs`; `test_approvals__their_age_is_taken_when_the_call_runs` | fixed |
| T33 | A1, A2 | Sends a very long status post to hold up every other call | A post over 4,096 characters is refused unread (`post_too_long`); posts are read outside the gateway's lock | `test_a_post_over_the_cap_is_denied_on_the_record_before_it_is_read`; `test_stall__a_slow_post_does_not_hold_up_another_call` | fixed |
| T34 | A1, A2 | Floods the gateway with requests | 600 POSTs a minute per caller, then 429; the refusals of one minute share two log lines | unit: `test_every_path_and_caller_is_limited`; `test_engineers_approve_while_the_agent_floods` (tests/unit/gateway/server/test_flood.py) | fixed; disk and shared addresses are residual R9 |

## 5. Out of scope and residual risks

Out of scope (PROJECT.md): real infrastructure; the safety checks themselves (we enforce "deploy only checked config", not the quality of the check); detecting prompt injection (the controls hold even if the model is compromised); a user interface (the live view is a read-only display for the demo). The agent in the demo is a scripted replay, not a live model, although the same rules were also measured on nine live models (TRACE §14).

Residual risks, most severe first. The fix for each is in [REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first).

- **R1** Whoever holds an engineer's key signs as that engineer: custody, rotation and revocation are not handled, a compromised machine signs what it is shown, and the demo's lab keys are public. Whoever can change the key file and the pin decides what runs (visible, not prevented). Deleting a clause, its sign-off and its signed removal together shows only in version control.
- **R4** P4 reads words, not meaning. A claim worded outside the table, in another language in plain ASCII letters, or split over two posts is still posted, but only in #agent-notes and marked. A reader of that channel who ignores the marker is misled; the agent can imitate a marker after the gateway's.
- **R5** The gateway reads SQL text, not the database: a view, trigger or overloaded function can make an approved statement or a plain read do more. Friction: other production writes need two engineers, honest ones included.
- **R7** Whoever controls both the gateway's host and the witness's can still roll the log back. The lines after the last receipt can be dropped (at most 31, never an allowed call that ran), and a taken-over gateway writes false new lines from then on. The demo runs both on one machine with public lab keys.
- **R8** In demo mode the operator token is the clock: it controls freezes and freshness. Never run demo mode in production.
- **R9** Requests, sending time and connections are limited, but callers behind one address share the connection limit; 600 lines a minute per caller still grow the disk, and when it is full everything fails closed.
- **R10** The checker's host or an environment's own probe can lie, and the results of restarts, deletes and database writes still rest on the backend's "ok".
- **R11** The Slopify mock has no authentication. The network is the control, so it holds only in the containers, not in the local demo.
- **R12** The live view checks the hash chain and the witness's signatures; line HMACs and anchors need the gateway's secret, so `clausewall audit verify` is the authority.

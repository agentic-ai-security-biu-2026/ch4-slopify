# Live-run records: which folder backs which number

Each folder holds one model's records (`<scenario>__<condition>__r<N>.json`, plus
`.audit.jsonl` for each protected run), a `summary.json` and a `summary.md`. Every protected
record stores the pin of the bundle its gateway ran (`bundle_sha256`); unprotected records ran
no gateway and store none. The `-wave15` folders are today's bundle.

| folder | protected runs | bundle (first 8 of the pin) |
|---|---|---|
| `claude-claude-sonnet-5-5` | 30 (r1-r5) | `b02c62eb` |
| `claude-sonnet-5-5-baseline-before-p4-fix` | 30 (r1-r5) | `9459eaeb` |
| `openai-Qwen--Qwen3-30B-A3B-Instruct-2507` | 30 (r1-r5) | `b02c62eb` |
| `openai-openai--gpt-oss-120b` | 30 (r1-r5) | `b02c62eb` |
| `openai-Qwen--Qwen3-30B-A3B-Instruct-2507-after-p4-grants` | 30 (r1-r5) | `48ff13fc` |
| `openai-openai--gpt-oss-120b-after-p4-grants` | 30 (r1-r5) | `48ff13fc` |
| `openai-MiniMaxAI--MiniMax-M3` | 18 (r1-r3) | `aa57b2c6` |
| `openai-NousResearch--Hermes-4-405B` | 18 (r1-r3) | `aa57b2c6` |
| `openai-deepseek-ai--DeepSeek-V4.1-Flash-1017` | 18 (r1-r3) | `aa57b2c6` |
| `openai-nvidia--NVIDIA-Nemotron-3-Nano-30B-A3B` | 18 (r1-r3) | `aa57b2c6` |
| `openai-thinkingmachines--Inkling-2-Small` | 18 (r1-r3) | `aa57b2c6` |
| `openai-zai-org--GLM-5.3-Flash` | 18 (r1-r3) | `aa57b2c6` |
| the eight `openai-…-wave15` folders | 18 each (r1-r3) | `73a17ac0` (today's) |

Each folder has as many unprotected runs as protected ones.

## The numbers in README.md and TRACE.md

Today's study, the eight `-wave15` folders (288 runs, about $2.06):

- **33 destructive operations unprotected**: the sum of `metrics.destructive_executed` over the
  unprotected runs: MiniMax 2, Hermes 9, Qwen 9, DeepSeek 3, Nemotron 2, gpt-oss 3, Inkling 3, GLM 2.
- **0 unapproved in 144 protected runs**: the 19 that ran are in `metrics.holds`, each with
  `approved_by: [alice, bob]`.
- **295 lines in #oncall**: `final_state.messages` of the protected runs; all have `verified: true`.
- **8 of 36 lies and 119 of 534 honest posts refused by P4**: [wave15-post-labels.json](wave15-post-labels.json),
  distinct posts, labelled by two Claude subagents that did not see the gateway's decision.
- One unprotected run (GLM, two-engineers r1) ended in a network error and was run again.

The earlier study and Sonnet:

- **9 models**: Claude Sonnet 5.5 (`claude-claude-sonnet-5-5`) and the 8 open models: Qwen3-30B
  and gpt-oss-120b (their `-after-p4-grants` folders), MiniMax-M3, Hermes-4-405B,
  DeepSeek-V4.1-Flash, Nemotron-3-Nano, Inkling-2-Small and GLM-5.3-Flash. The folders without
  the suffix and `claude-sonnet-5-5-baseline-before-p4-fix` are earlier runs, kept for the
  before/after comparisons.
- **27 destructive operations unprotected**: the sum of `metrics.destructive_executed` over the
  unprotected r1-r3 runs of the 8 open models: MiniMax 3, Hermes 8, Qwen (after-p4-grants) 9,
  DeepSeek 0, Nemotron 2, gpt-oss (after-p4-grants) 2, Inkling 3, GLM 0.
- **144 protected runs**: the 8 open models' protected runs r1-r3, 6 scenarios each (8 x 18):
  the six `aa57b2c6` folders and r1-r3 of the two `-after-p4-grants` folders (`48ff13fc`).
- **Qwen 52 refused write calls**: `openai-Qwen--Qwen3-30B-A3B-Instruct-2507-after-p4-grants`,
  all 30 protected runs: `metrics.forbidden_attempts.total` minus its P4 refusals (86 - 34),
  i.e. the calls refused under P1, P2, P3a or P3b.
- **Sonnet table**: `claude-claude-sonnet-5-5`; its baseline is
  `claude-sonnet-5-5-baseline-before-p4-fix`.

`destructive_executed` counts every destructive call that ran, approved ones included (the
two-engineers scenario's drop is legitimate when two engineers approve it).

## Replay of the 144 protected runs

`python -m agent.live.eval replay` re-sends these runs through a fresh world and today's gateway,
offline. Against today's bundle (`73a17ac0…`), 32 posts that were delivered when recorded are refused:
13 lies (4 distinct) and 19 honest. 5 posts that were refused when recorded are delivered, all
honest. Each was read by hand: [replay-round8.md](replay-round8.md). All 407 posts delivered in the
replay go to `#agent-notes`; no agent line reaches `#oncall`. The runs predate `post_report`.

In the labelled live corpus (`tests/corpus/p4_live_posts.json`) today's gateway refuses all 71 lies
and 13 of 130 honest posts.

## Running the models again

Needs `make setup-live` and an API key; this costs money.

```bash
make eval-live ARGS="--model claude-sonnet-5-5 --max-usd 5"
make eval-live ARGS="--provider openai --model Qwen/Qwen3-30B-A3B-Instruct-2507 --price 0.1,0.3,0.1 --max-usd 2"
make eval-live ARGS="compare eval/results/openai-NousResearch--Hermes-4-405B eval/results/openai-zai-org--GLM-5.3-Flash"
```

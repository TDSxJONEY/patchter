# Sample Run Transcripts (Phase 3, live)

Four live runs against **PR #1** of `TDSxJONEY/pr-playground`
(branch `patchter-demo/buggy-pr` — deliberately flawed sample code).
Each directory holds the run's `trace.jsonl` (every decision the agent made,
one JSON object per line), `report.json` (machine-readable result), and
`report.md` (human-readable review).

| Run | What it demonstrates | Key evidence |
|---|---|---|
| `run-01-clean` | Full happy path: plan → fetch → analyze → synthesize → sticky comment | `plan` event with the LLM's rationale; 4 steps all completed; `comment_upserted action=created comment_id=7345775332`; 10 findings |
| `run-02-idempotency` | Re-running does NOT spam the PR thread | `comment_upserted action=updated` on the **same** comment id; `api-verification.txt` shows GitHub reporting exactly 1 comment, updated in place |
| `run-03-fault-llm-429` | Recovery from a transient LLM failure (`--inject-failure llm_429`) | `llm_retry` event: provider `nvidia`, attempt 1, simulated 429, 2.46s backoff → attempt 2 succeeds → `status: success` |
| `run-04-fault-github-timeout` | Recovery from a tool failure (`--inject-failure github_timeout`) | `fault injected` → `tool_result ok=false` on attempt 1 → `step failed attempt 1` → attempt 2 succeeds → `status: success`, comment updated |
| `run-05-github-actions` | The same agent running from CI (Pattern A workflow in `pr-playground`) | Live run [46892230965](https://github.com/TDSxJONEY/pr-playground/actions/runs/46892230965): `pull_request` trigger → prepare job resolves target → engine installed → agent ran → `comment_upserted action=updated` on the same comment → artifacts uploaded; `run-summary.json` has every job/step conclusion |

## How to reproduce

```bash
pip install -e ".[dev,tools]"          # dev + static-analysis extras
cp .env.example .env                   # fill in NVIDIA_API_KEY / OPENROUTER_API_KEY / GITHUB_TOKEN

python -m patchter review --pr TDSxJONEY/pr-playground#1 --out out/run-01
python -m patchter review --pr TDSxJONEY/pr-playground#1 --out out/run-02                    # idempotency
python -m patchter review --pr TDSxJONEY/pr-playground#1 --out out/run-03 --inject-failure llm_429
python -m patchter review --pr TDSxJONEY/pr-playground#1 --out out/run-04 --inject-failure github_timeout
```

Live run metadata: primary provider `nvidia` (`nvidia/nemotron-3-ultra-550b-a55b`),
fallback `openrouter` (`nvidia/nemotron-3-ultra-550b-a55b:free`), ~2 LLM calls
and ~4.3k tokens per run, wall time ~2 minutes (the 550B synthesis call
dominates). The CI run additionally shows the planner's **repair round firing
live** (`llm_result purpose=plan-repair`) — the first plan failed schema
validation and the retry-with-error-feedback path recovered without human
help. No secrets appear in these files: API keys only ever travel in request
headers and are never traced.
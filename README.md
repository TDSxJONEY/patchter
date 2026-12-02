# Patchter 🩹

**An autonomous PR-review agent.** Point it at a pull request in natural language:
it plans the review, fetches live data from GitHub, runs static analysis, reasons
over the evidence, recovers from failures on its own, and posts one structured
review back to the PR.

Built as a take-home assignment for an *Agentic AI Engineer* role — no dataset
provided, everything sourced live at inference time.

**Live demo:** [PR #1 review](https://github.com/TDSxJONEY/pr-playground/pull/1) ·
[CI run 46892230965](https://github.com/TDSxJONEY/pr-playground/actions/runs/46892230965) ·
[Run transcripts](examples/transcripts/) ·

## How it works

```
goal ──▶ Planner (LLM) ──▶ plan (JSON, traced) ──▶ Executor loop ──▶ Reporter
                                                   │  per step:
                                                   │  validate → tool → verify
                                                   │  fail → retry → replan → degrade
                                                   ▼
                                     Tools: github (live API) · code_exec (static analysis)
```

1. **Plan** — the LLM turns the goal into 2–6 ordered steps, validated against
   the tool registry. One repair round on malformed output, then a loud failure.
2. **Execute** — each step runs through the tool registry with per-step retries.
   On failure the planner re-plans the *remaining* work with the error as context.
   Budgets (max steps / LLM calls / replans) guarantee termination.
3. **Recover** — transient LLM failures (429/timeout) retry with backoff and fail
   over to a second provider; tool failures (404, timeouts) are diagnosed and
   documented. Failures can also be injected deterministically for demos:
   `--inject-failure llm_429|github_timeout`.
4. **Report** — findings merge deterministic analyzer output with LLM judgment,
   rendered as `report.md` / `report.json` plus a full `trace.jsonl` of every
   decision, and posted as **one sticky PR comment** (hidden marker; updated in
   place, never re-posted).

## Quick start

Requires Python ≥ 3.9 and one (ideally two) LLM API keys.

```bash
git clone https://github.com/TDSxJONEY/patchter.git
cd patchter
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,tools]"   # Windows; use .venv/bin/ elsewhere

cp .env.example .env      # fill in NVIDIA_API_KEY (or OPENROUTER_API_KEY) and GITHUB_TOKEN

.\.venv\Scripts\python.exe -m patchter review --pr TDSxJONEY/pr-playground#1
```

Outputs land in `out/`: `report.md` (human), `report.json` (machine),
`trace.jsonl` (every decision). The review also appears as a single comment on
the PR.

A GitHub token is optional for *reading* public PRs (60 req/h); set
`GITHUB_TOKEN` for 5,000 req/h and to post the sticky comment.

## CLI

```
python -m patchter review --pr <owner/repo#123 | URL> [options]
```

| Flag | Default | Meaning |
|---|---|---|
| `--pr` | *required* | PR as `owner/repo#123` or the full URL |
| `--goal` | correctness/security/maintainability review | Natural-language goal, steers the plan |
| `--out` | `out` | Output directory |
| `--dry-run` | off | Plan only — no tools are called |
| `--no-comment` | off | Skip posting/updating the PR comment |
| `--inject-failure` | none | `llm_429` or `github_timeout`: inject a failure once to demonstrate recovery |
| `--quiet` | off | Suppress the pretty trace echo |

Exit codes: `0` completed (success *or* partial), `2` usage/config error,
`3` the run failed (its report is still written and inspectable).

## Configuration

All configuration is environment-driven (see `.env.example`); a local `.env`
seeds missing values but never overrides real environment variables.

| Variable | Purpose |
|---|---|
| `LLM_PROVIDER` | `nvidia` \| `openrouter` \| `mock` (mock = offline tests) |
| `LLM_MODEL` / `LLM_FALLBACK_MODEL` | Primary / fallback model IDs |
| `LLM_FALLBACK_PROVIDER` | Fallback provider (optional but recommended) |
| `LLM_MAX_RETRIES`, `LLM_BACKOFF_BASE_SECONDS`, `LLM_TIMEOUT_SECONDS` | Retry policy; 120s request timeout |
| `NVIDIA_API_KEY`, `OPENROUTER_API_KEY` | Provider keys |
| `GITHUB_TOKEN` | GitHub token (reads + comment posting) |
| `AGENT_MAX_STEPS`, `AGENT_MAX_LLM_CALLS`, `AGENT_MAX_DIFF_LINES_PER_FILE` | Run budgets |

**Verified model pair (live, Phase 3):** `nvidia/nemotron-3-ultra-550b-a55b`
(NVIDIA NIM) with `nvidia/nemotron-3-ultra-550b-a55b:free` (OpenRouter) as
fallback. Avoid *reasoning* models — they spend the token budget on
`reasoning_content` and return `content=None`, which fails plan validation.

## GitHub Actions (Pattern A)

`TDSxJONEY/pr-playground` contains a self-contained workflow that reviews every
PR: it clones this engine, installs it, runs the agent, posts the sticky comment,
and uploads the trace/report as build artifacts. Triggers: `pull_request`
(opened/synchronize/reopened), `issue_comment` mentioning `@patchter`, and
`workflow_dispatch`. See
[`.github/workflows/pr-review.yml`](https://github.com/TDSxJONEY/pr-playground/blob/main/.github/workflows/pr-review.yml)
and [ARCHITECTURE.md](ARCHITECTURE.md) for the flow.

## Testing

```bash
.\.venv\Scripts\python.exe -m pytest      # 121 tests, fully offline (mock LLM + requests-mock)
.\.venv\Scripts\python.exe -m ruff check .
```

The suite covers settings, schema validation, retry/fallback policy, the tool
layer (incl. rate limits, denylists, sticky comments), planner repair rounds,
executor recovery, report rendering, and the CLI — with zero network calls.

## Repository layout

```
patchter/            the agent
  config.py          env-driven settings + provider routing
  schemas.py         Plan / Step / ToolResult / Finding / RunReport contracts
  llm_client.py      retry + backoff + provider-fallback OpenAI-compatible client
  planner.py         goal -> validated plan (one repair round)
  executor.py        step loop: retry -> replan -> degrade, budgets
  tools/github.py    live PR data, contents, sticky comment (denylist + rate limits)
  tools/code_exec.py static analysis only (builtin AST checks + flake8/radon/bandit)
  reporter.py        synthesis + report.md/json rendering
  runner.py          pipeline glue: goal in, structured report out
  faults.py          deterministic failure injection
  cli.py             `python -m patchter review`
tests/               121 offline tests
examples/transcripts/ five live runs (clean, idempotency, 2 fault recoveries, CI)
```

## Limitations & roadmap

See [WRITEUP.md](WRITEUP.md) for design decisions, failure modes, and the
empirical model findings, and [FUTURE.md](FUTURE.md) for the roadmap (reusable
workflows, GitHub App, auto-fix PRs, inline line comments).
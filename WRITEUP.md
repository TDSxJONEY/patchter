# Patchter — engineering write-up

**Problem.** Build a small agentic system that accepts a high-level goal, plans
it, uses ≥ 2 real tools, self-corrects on failure, and reports — with no
provided dataset, sourcing all data live. I built an autonomous PR-review agent:
given `review TDSxJONEY/pr-playground#1`, it plans the review, pulls live data
from the GitHub API, runs static analysis, synthesizes findings, recovers from
failures, and posts one sticky review comment. Target: ~5–7 days part-time;
rubric weighted planning, tool use, and robustness at 20% each.

**Approach.** A deliberately plain architecture — planner (LLM → validated
`Plan` JSON) → executor (per-step retry → replan-with-error-context → degraded
partial run, all budget-capped) → tools (`github`: PR data/contents/sticky
comment; `code_exec`: static analysis only) → reporter (merged findings into
`report.md`/`report.json`/`trace.jsonl`). Everything is offline-testable: a
`mock` LLM provider and `requests-mock` give 121 tests with zero network. The
same CLI runs locally and inside a self-contained GitHub Actions workflow
(Pattern A) that reviews every PR and uploads the trace as an artifact.

**Key tradeoffs.**
- *Custom loop over LangGraph/CrewAI.* The rubric rewards visible planning,
  tool orchestration, and error handling; a framework hides exactly those. Cost:
  I own retry/replan plumbing (~200 lines). Worth it — recovery behaviour is
  legible in `trace.jsonl`, which is also the deliverable transcript.
- *Full file contents over diffs.* Parsing a diff hunk as Python produces bogus
  syntax errors, so `get_contents` fetches whole files at the PR head SHA
  (denylisted: lockfiles, assets, vendor dirs). Diff-only inputs get diff-safe
  checks and an explicit note.
- *One sticky comment over per-run comments.* A PR-scoped marker means re-runs
  PATCH in place (verified live: two runs, one comment id). History lives in
  artifacts, not the PR thread.
- *Provider chain over single model.* Primary → fallback with backoff; free
  tiers fail often enough that resilience is the difference between a demo and a
  dead run.

**Failure modes handled.** Transient LLM failures (429/timeout) retry then fail
over with per-provider reasons preserved; tool failures (404, timeouts, quota
403s) back off or fail fast by class; malformed LLM plans get one repair round
then a loud `PlanError`; every stage failure degrades into a documented run
report instead of a crash. Recovery is also *demonstrable*: `--inject-failure
llm_429|github_timeout` makes the failure deterministic, and the live CI trace
caught the planner's repair round firing unprompted.

**Empirical findings (from live runs).** Of 8 probed models, only
`nvidia/nemotron-3-ultra-550b-a55b` (and its OpenRouter `:free` twin) returns
usable content — several "reasoning" models return HTTP 200 with
`content=None` after spending the token budget on `reasoning_content`, which
fails plan validation loudly (by design). The configured placeholder model was
**410 Gone** (EOL), invisible behind the fallback's 404 until I fixed the error
reporting — the live bug that justified per-provider error aggregation. Cost is
modest and predictable: ~2 LLM calls, ~4.3k tokens, ~2 min per review.

**Limitations.** Verification of tool results is structural, not semantic;
inline line-level comments aren't implemented (summary comment only); analysis
is Python-centric; synthesis quality depends on the free-tier 550B model; and
the workflow requires a per-repo copy (Pattern A) — see `FUTURE.md`.
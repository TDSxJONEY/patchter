# Architecture

Patchter is a single-process Python agent with three layers: a **planner** (LLM,
produces a validated step plan), an **executor** (runs steps through a tool
registry, recovers from failures, enforces budgets), and **tools** (GitHub API,
static analysis). A reporter merges deterministic analyzer findings with LLM
judgment into `report.md` / `report.json` / `trace.jsonl`, and — optionally —
one sticky PR comment. A thin CI wrapper (Pattern A) runs the same CLI on
GitHub-hosted runners.

## 1. The agent loop

![agent loop](docs/diagrams/agent-loop.svg)

```mermaid
flowchart TD
    G["Goal (natural language)"] --> P["Planner (LLM)<br/>goal -> plan JSON"]
    P --> V{"Schema + registry<br/>valid?"}
    V -->|"no, attempt 1"| R1["Repair round:<br/>error fed back to LLM"]
    R1 --> V
    V -->|"no, attempt 2"| F1["PlanError -><br/>documented failed report"]
    V -->|yes| E["Executor loop"]
    E --> S["Per step: fill context<br/>-> call tool -> verify"]
    S --> T{"Step ok?"}
    T -->|yes| N["Next step"]
    T -->|"no, retries left"| S
    T -->|"no, retries out"| RP{"Replans left?"}
    RP -->|yes| P
    RP -->|no| DEG["Record failure,<br/>continue degraded"]
    N --> M{"More steps<br/>& budget ok?"}
    M -->|yes| S
    M -->|no| SYN["Synthesis (LLM)<br/>tool outputs -> findings"]
    DEG --> SYN
    SYN --> REP["Reporter: report.md +<br/>report.json + trace.jsonl"]
    REP --> C["Sticky PR comment<br/>(find marker -> PATCH else POST)"]
    T1["github tool:<br/>PR data, contents, comments"] --> S
    T2["code_exec tool:<br/>static analysis"] --> S
```

**Design notes**

- *Plans are data.* `Plan`/`Step` are dataclasses validated against the tool
  registry before anything executes. The LLM gets exactly one repair round that
  quotes the validation error back, then the run fails loudly — a bad plan can
  never silently degrade a review.
- *Context injection.* The executor completes LLM-omitted plumbing (repo/number,
  the file list from a previous `get_files`/`get_contents` step) instead of
  failing the step for a missing argument.
- *Budgets are ceilings, not aspirations.* `AGENT_MAX_STEPS`,
  `AGENT_MAX_LLM_CALLS`, and a replan cap make termination unconditional — the
  failure mode of an LLM-driven loop without ceilings is burning a free-tier
  quota at 3am.
- *Verification is cheap and structural.* `ToolResult.ok and bool(output)`
  rejects "succeeded but useless" results (e.g. a racy `{}` from an API) before
  they starve the synthesis stage.

## 2. LLM retry & fallback routing

![llm routing](docs/diagrams/llm-routing.svg)

```mermaid
flowchart LR
    C["client.complete()"] --> A1["Provider 1, attempt 1"]
    A1 -->|"429 / timeout / 5xx"| A2["attempt 2: backoff + jitter<br/>emit llm_retry"]
    A1 -->|"401 / 400 / unknown bug"| SW["skip retries (structural)"]
    A2 -->|"fails again"| SW
    SW --> FB["Provider 2 (fallback)<br/>emit llm_provider_switch"]
    A1 -->|200| OK["response + usage accounting"]
    A2 -->|200| OK
    FB -->|200| OK
    FB -->|"all providers fail"| ERR["LLMError:<br/>every provider's reason listed"]
```

**Design notes**

- *Transient vs structural.* 429/timeout/5xx retry with exponential backoff +
  jitter; 401/400 and unknown exceptions do not — retrying a permission error
  only wastes quota, and retrying a *bug* hides it.
- *Fallback is a chain, not a coin flip.* The primary's retries are exhausted
  before the fallback is tried; when everything fails the error lists **every
  provider's reason** (a live 410 EOL model was once hidden behind a fallback
  404 — this is why that detail exists).
- *Recovery is observable.* `llm_retry` / `llm_provider_switch` events are
  emitted into `trace.jsonl`, so a green result can be audited for *how* it
  stayed green.

## 3. Pattern A CI/CD (in the reviewed repo)

![pattern a ci](docs/diagrams/pattern-a-ci.svg)

```mermaid
flowchart TD
    PR["pull_request<br/>opened / synchronize / reopened"] --> PREP
    IC["issue_comment: @patchter<br/>guard: non-bot + PR thread"] --> PREP
    WD["workflow_dispatch<br/>pr + goal + inject_failure"] --> PREP
    PREP["prepare job: resolve pr_ref + goal<br/>all event data via env: (never ${{ }} in run:)"] --> REV
    subgraph REV["review job (ubuntu-latest, timeout 10m, concurrency per PR)"]
        I1["setup-python 3.11"] --> I2["clone engine (TDSxJONEY/patchter)<br/>pip install -e engine[tools]"]
        I2 --> I3["python -m patchter review<br/>--pr $PR_REF --goal $GOAL --out out"]
        I3 --> I4["upload-artifact@v4: out/"]
    end
    I3 --> GH["GitHub API:<br/>read PR, fetch contents"]
    I3 --> LLM["LLM: nvidia -> openrouter fallback"]
    I3 --> CM["sticky comment:<br/>PATCH in place"]
    I4 --> ART["artifact: trace.jsonl, report.json, report.md"]
```

**Design notes**

- *Two jobs.* `prepare` normalizes any trigger into `pr_ref` + `goal` outputs
  (guard logic lives once); `review` is trigger-agnostic and does the expensive
  work only when there is something to review.
- *Injection safety by construction.* Event-controlled text (PR title, comment
  body, dispatch inputs) is passed to shells via `env:` and read as variables.
  `${{ }}` inside a `run:` block is textual substitution — i.e. code execution —
  and a script check asserts it never appears in one.
- *Self-trigger guard.* `issue_comment` requires a non-Bot author on a real PR
  thread mentioning `@patchter`, so the bot's own comment can't loop.
- *One comment, forever.* The agent's marker is PR-scoped, so every run finds
  and PATCHes the same comment. `concurrency` groups runs per PR so a burst of
  pushes queues instead of racing.

## 4. Module map

```
patchter/
  config.py      env -> Settings; provider table (nvidia/openrouter/mock); budgets
  schemas.py     Plan, Step, ToolResult, StepOutcome, Finding, RunReport, Usage
  llm_client.py  provider chain, retry/backoff/jitter, fallback, timeout, usage, events
  planner.py     goal -> plan prompt, schema+registry validation, one repair round
  executor.py    step loop, context injection, retry -> replan -> degrade, budgets
  tools/base.py  Tool contract: expected failures return ToolResult(ok=False)
  tools/github.py    get_pr / get_files / get_contents / upsert_comment
                     denylist (lockfiles, assets, vendor dirs), patch truncation,
                     rate-limit tracing + 429/quota-403 backoff
  tools/code_exec.py static analysis only: builtin AST checks always; flake8/radon/bandit
                     as allowlisted subprocesses (timeouts, output caps); diff-safe
                     checks when only patches are available
  reporter.py    synthesis prompt, finding merge, report.md/json rendering
  runner.py      pipeline: parse -> plan -> execute -> synthesize -> comment -> write
  faults.py      one-shot fault injection (github_timeout, llm_429) + client builder
  trace.py       append-only JSONL event log + pretty console echo
  cli.py         `python -m patchter review` (argparse, exit codes 0/2/3)
```

## 5. Trust & safety boundaries

| Boundary | Rule |
|---|---|
| PR code is never executed | `code_exec` runs an *allowlist* of static analyzers as subprocesses with timeouts/output caps — never the PR's code |
| API paths | Paths from the API are normalized before writing to the analysis sandbox |
| Secrets | Keys live only in request headers; `trace.jsonl` records inputs/outputs, never headers; a sanitizer verifies transcripts before they are committed |
| GitHub scope | Workflow declares exactly `contents: read, pull-requests: write, issues: write` |
| Budgets | Max steps / LLM calls / replans / per-file diff lines are all env-configurable ceilings |
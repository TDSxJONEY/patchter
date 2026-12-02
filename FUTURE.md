# Roadmap — what I'd build next

Ordered by (value ÷ effort) for turning Patchter from a strong demo into a
product.

## 1. Pattern B: one reusable workflow (hours)

Today each reviewed repo carries a copy of `pr-review.yml` (Pattern A) — fine
for one demo repo, drift-prone for many. The engine repo can expose the review
job as a reusable workflow and each target shrinks to ~10 lines:

```yaml
# in any repo you want reviewed
name: Patchter
on:
  pull_request: { types: [opened, synchronize] }
  issue_comment: { types: [created] }
jobs:
  review:
    uses: TDSxJONEY/patchter/.github/workflows/review.yml@main
    secrets: inherit
```

Why not now: cross-repo `secrets: inherit` + permissions plumbing is real
config work, and Pattern A demos and debugs with zero setup — the right call
for a 5–7 day assignment. The workflow file is already structured for it (the
`prepare` job isolates trigger normalization).

## 2. Inline line-level review comments (days)

The comment API accepts per-position review threads. Map each finding's
`file:line` to a diff position (`GET /pulls/{n}` → per-file `diff_hunk` line
offsets) and post review comments instead of a summary table. Biggest single
jump in reviewer utility; also the natural home for suggested-fix patches.

## 3. Auto-fix PRs (days–weeks)

`code_exec` already has the sandboxed-execution shape (allowlisted subprocesses,
caps). Extend the plan vocabulary with a `fix` tool that proposes edits as a
unified diff, applies the mechanically safe ones (`ruff --fix`-class changes),
and opens a **separate** branch/PR — never pushing to the reviewer's branch.
Guardrails: dry-run by default, diff-size cap, and a human-authored label on
every auto-PR.

## 4. Hosted GitHub App (weeks)

The production shape (what gitroaster-style SaaS does): install an App once per
account; a webhook service (FastAPI + queue + DB) subscribes to PR events, runs
the same engine, and posts reviews. Needed when per-repo workflow copies and
manual secret setup are unacceptable. The agent code doesn't change — only the
trigger layer and a token-exchange (App JWT → installation token) module.

## 5. Depth upgrades (as needed)

- **More tools:** test-runner (`pytest --collect-only` on the PR), secret
  scanning (`gitleaks`), dependency audit (`pip-audit`), doc-link checker —
  the registry makes each a one-line addition.
- **Better feedback loop:** evaluate the agent on its own playground PRs —
  known-planted issues as label ground truth, measure precision/recall of
  findings, track per-provider cost.
- **Non-Python support:** grammar-based checks (tree-sitter) for JS/TS/Go.
- **Cost guardrails:** per-repo monthly token budgets; cheap-model triage
  (small model screens hunks, 550B synthesizes only promising ones).
- **Memory across runs:** cache file contents per head SHA to cut API calls and
  tokens on `synchronize` bursts.

## Non-goals

Replacing human review for high-risk changes, reviewing generated/vendored code
(already denylisted), or anything that posts without reviewable evidence —
every finding must cite a line from the diff.
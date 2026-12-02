# Patchter review report (success ✅)

**Goal:** demo: add intentionally flawed sample code for patchter review

**Target:** TDSxJONEY/pr-playground#1

This PR successfully adds intentionally flawed sample code (eval, bare except, mutable default, swallowed exception, TODOs) to exercise Patchter's detection paths, and the static analyzer correctly flags all seeded issues. However, the README and PR description claim the demo also exercises denylist handling via lockfile/asset files, yet no such files are included. The GitHub Actions workflow introduces a supply-chain risk by cloning an unpinned external repository at runtime and may run concurrent reviews for the same PR due to `cancel-in-progress: false`.

### Findings (9)

| Severity | File | Line | Category | Issue | Suggested fix |
|---|---|---|---|---|---|
| 🔴 high | `.github/workflows/pr-review.yml` | 68 | security | The workflow clones the Patchter engine from GitHub at runtime without pinning to a specific commit or tag, making it... | Pin the clone to a known-good commit SHA or tag (e.g., `git clone --depth 1 --branch v1.2.3 https://github.com/TDSxJO... |
| 🔴 high | `app/calc.py` | 15 | security | use of eval() on dynamically built strings | Avoid eval/exec; use ast.literal_eval for data parsing or an explicit dispatch table. |
| 🟠 medium | `README.md` | 16 | correctness | README states the demo exercises denylist handling with lockfile/asset files, but no lockfile or asset files are adde... | Either add example lockfiles (e.g., package-lock.json, Cargo.lock) to the demo branch or update the README to remove ... |
| 🟠 medium | `app/calc.py` | 18 | maintainability | bare 'except:' catches everything incl. KeyboardInterrupt | Catch a specific exception (e.g. except ValueError). |
| 🟡 low | `.github/workflows/pr-review.yml` | 48 | maintainability | Concurrency is set to `cancel-in-progress: false`, so multiple workflow runs for the same PR (e.g., push + comment tr... | Set `cancel-in-progress: true` to ensure only the latest review run proceeds, or implement a locking mechanism. |
| 🟡 low | `app/calc.py` | 9 | correctness | mutable default argument in compute() | Default to None and create the value inside the function. |
| ℹ️ info | `README.md` | 16 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/calc.py` | 5 | maintainability | 2 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/report.py` | 17 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |

### How this review happened

**Plan** — First gather PR metadata and changed files, then fetch full file contents for thorough static analysis of the intentionally flawed sample code.

1. ✅ `github` — Fetch PR metadata to understand the change context
2. ✅ `github` — List all files changed in this PR
3. ✅ `github` — Retrieve full contents of each changed file for analysis
4. ✅ `code_exec` — Run static analysis on the fetched files to detect flaws

### Run metadata

- run: `1e95b388` · provider: `nvidia:nvidia/nemotron-3-ultra-550b-a55b`
- llm calls: 3 · tokens: 8770 (prompt 4346 / completion 4424)
- started: 2026-12-02T13:30:54+00:00 · finished: 2026-12-02T13:33:04+00:00
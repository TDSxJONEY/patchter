# Patchter review report (success ✅)

**Goal:** Review this pull request for correctness, security, and maintainability issues and suggest actionable fixes.

**Target:** TDSxJONEY/pr-playground#1

This PR is a deliberate demo containing seeded flaws (eval injection, bare except, mutable default, swallowed exceptions, TODOs) to exercise Patchter's detectors. The static analyzer correctly identifies all seeded issues. The PR description mentions lockfile/asset files for denylist testing, but none are present in the diff. Two additional judgment-level issues: the bare except in compute() swallows all exceptions while claiming errors are reported by the caller, and the mutable default list is mutated causing cross-call state leakage. The report.py table() function also lacks input validation but is low risk in this demo context.

### Findings (9)

| Severity | File | Line | Category | Issue | Suggested fix |
|---|---|---|---|---|---|
| 🔴 high | `app/calc.py` | 15 | security | use of eval() on dynamically built strings | Avoid eval/exec; use ast.literal_eval for data parsing or an explicit dispatch table. |
| 🟠 medium | `app/calc.py` | 18 | correctness | The bare `except:` block silently swallows all exceptions (including KeyboardInterrupt) and returns `None`, while the... | Catch specific exceptions (e.g., `except Exception:`) and either re-raise a custom error or return a structured resul... |
| 🟠 medium | `app/calc.py` | 9 | correctness | The mutable default argument `history=[]` is mutated via `history.append(result)`, causing the list to persist across... | Default to `None` and initialize a new list inside the function: `if history is None: history = []`. |
| 🟠 medium | `app/calc.py` | 18 | maintainability | bare 'except:' catches everything incl. KeyboardInterrupt | Catch a specific exception (e.g. except ValueError). |
| 🟡 low | `app/calc.py` | 9 | correctness | mutable default argument in compute() | Default to None and create the value inside the function. |
| ℹ️ info | `README.md` | — | docs | PR description and README reference lockfile/asset files for denylist handling, but no such files are added in this PR. | Add a sample lockfile (e.g., package-lock.json) or asset to verify denylist behavior, or update the description. |
| ℹ️ info | `README.md` | 16 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/calc.py` | 5 | maintainability | 2 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/report.py` | 17 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |

### How this review happened

**Plan** — First fetch PR metadata and changed files, then retrieve full file contents for thorough static analysis, and finally run automated code quality checks to identify correctness, security, and maintainability issues.

1. ✅ `github` — Fetch pull request metadata including title, description, and base/head branches
2. ✅ `github` — List all files changed in this pull request with their status and diff stats
3. ✅ `github` — Retrieve full contents of each changed file for comprehensive analysis
4. ✅ `code_exec` — Run static analysis (AST checks, flake8, radon, bandit) on the changed files to detect bugs, style issues, complexity, and security vulnerabilities

### Run metadata

- run: `65ddeb9d` · provider: `nvidia:nvidia/nemotron-3-ultra-550b-a55b`
- llm calls: 2 · tokens: 7121 (prompt 2173 / completion 4948)
- started: 2026-12-02T12:43:46+00:00 · finished: 2026-12-02T12:45:34+00:00
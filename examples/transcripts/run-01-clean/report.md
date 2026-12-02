# Patchter review report (success ✅)

**Goal:** Review this pull request for correctness, security, and maintainability issues and suggest actionable fixes.

**Target:** TDSxJONEY/pr-playground#1

This PR introduces a demo branch with intentionally flawed code to exercise Patchter's detection paths. While the purpose is valid for testing, the introduced issues (eval injection, bare except, mutable default, swallowed exceptions, inconsistent APIs) would be unacceptable in production code. The most critical finding is the use of eval() on untrusted input in compute(), which allows arbitrary code execution. The mutable default argument and bare except compound the risk by causing subtle state bugs and hiding failures.

### Findings (10)

| Severity | File | Line | Category | Issue | Suggested fix |
|---|---|---|---|---|---|
| 🔴 high | `app/calc.py` | 15 | security | use of eval() on dynamically built strings | Avoid eval/exec; use ast.literal_eval for data parsing or an explicit dispatch table. |
| 🟠 medium | `app/calc.py` | 22 | correctness | divide() returns None on ZeroDivisionError without documentation, causing potential TypeError downstream when callers... | Either raise a custom exception, return a sentinel value with clear docs, or use Optional[float] type hint and docume... |
| 🟠 medium | `app/calc.py` | 9 | maintainability | compute()'s history parameter uses a mutable default but the accumulated history is never exposed to callers, making ... | Remove the history parameter entirely, or return (result, history) tuple, or accept an optional caller-provided list. |
| 🟠 medium | `app/calc.py` | 18 | maintainability | bare 'except:' catches everything incl. KeyboardInterrupt | Catch a specific exception (e.g. except ValueError). |
| 🟡 low | `app/report.py` | 17 | correctness | summarize() returns inconsistent dict schemas: empty input yields only {'count': 0} while non-empty yields count/min/... | Return a consistent schema with all keys (min/max/mean as None) or raise ValueError for empty input like average() does. |
| 🟡 low | `app/report.py` | 5 | correctness | format_line() padding calculation can produce negative width when value length exceeds width-3, causing misaligned ou... | Guard the padding: max(0, width - len(str(value)) - 3) or truncate label/value. |
| 🟡 low | `app/calc.py` | 9 | correctness | mutable default argument in compute() | Default to None and create the value inside the function. |
| ℹ️ info | `README.md` | 16 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/calc.py` | 5 | maintainability | 2 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/report.py` | 17 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |

### How this review happened

**Plan** — First fetch PR metadata and changed files, then retrieve full file contents for thorough static analysis, and finally run automated code quality checks to identify correctness, security, and maintainability issues.

1. ✅ `github` — Fetch pull request metadata including title, description, and base/head branches
2. ✅ `github` — List all files changed in this pull request
3. ✅ `github` — Retrieve full contents of each changed file for comprehensive analysis
4. ✅ `code_exec` — Run static analysis (AST checks, flake8, radon, bandit) on the changed files

### Run metadata

- run: `351f55d7` · provider: `nvidia:nvidia/nemotron-3-ultra-550b-a55b`
- llm calls: 2 · tokens: 4349 (prompt 2173 / completion 2176)
- started: 2026-12-02T12:41:14+00:00 · finished: 2026-12-02T12:43:25+00:00
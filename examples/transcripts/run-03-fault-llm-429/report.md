# Patchter review report (success ✅)

**Goal:** Review this pull request for correctness, security, and maintainability issues and suggest actionable fixes.

**Target:** TDSxJONEY/pr-playground#1

This PR introduces intentionally flawed sample code to exercise Patchter's detection capabilities. Beyond the known issues (eval, bare except, mutable default, TODOs), the review identifies additional correctness concerns: silent exception swallowing in compute(), silent failure in divide(), potential negative padding in format_line(), and IndexError risk in table(). These should be addressed even in demo code to avoid propagating bad patterns.

### Findings (10)

| Severity | File | Line | Category | Issue | Suggested fix |
|---|---|---|---|---|---|
| 🔴 high | `app/calc.py` | 15 | security | use of eval() on dynamically built strings | Avoid eval/exec; use ast.literal_eval for data parsing or an explicit dispatch table. |
| 🟠 medium | `app/calc.py` | 18 | correctness | The bare except clause catches all exceptions and silently discards them, returning None implicitly. Callers cannot d... | Catch specific exceptions (e.g., SyntaxError, ValueError) and either re-raise or return a sentinel value; consider lo... |
| 🟠 medium | `app/calc.py` | 25 | correctness | divide() returns None on division by zero without any indication, which can cause downstream TypeError or logic error... | Raise a custom exception or return a tuple (success, value) to make the error explicit. |
| 🟠 medium | `app/report.py` | 13 | correctness | table() assumes each row has at least two elements; accessing row[0] and row[1] will raise IndexError for malformed r... | Validate row length or handle variable-length rows gracefully. |
| 🟠 medium | `app/calc.py` | 18 | maintainability | bare 'except:' catches everything incl. KeyboardInterrupt | Catch a specific exception (e.g. except ValueError). |
| 🟡 low | `app/report.py` | 6 | correctness | If width - len(str(value)) - 3 is negative, ljust does not pad, causing misaligned output. | Guard against negative padding: max(0, width - len(str(value)) - 3). |
| 🟡 low | `app/calc.py` | 9 | correctness | mutable default argument in compute() | Default to None and create the value inside the function. |
| ℹ️ info | `README.md` | 16 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/calc.py` | 5 | maintainability | 2 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/report.py` | 17 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |

### How this review happened

**Plan** — First gather PR metadata and changed files, then fetch full file contents for thorough static analysis covering correctness, security, and maintainability.

1. ✅ `github` — Fetch PR metadata (title, description, base/head branches) to understand context
2. ✅ `github` — List all files changed in this PR to know what needs review
3. ✅ `github` — Fetch full contents of each changed file for complete static analysis
4. ✅ `code_exec` — Run comprehensive static analysis (AST checks, flake8, radon, bandit) on the changed files

### Run metadata

- run: `53bfcccf` · provider: `nvidia:nvidia/nemotron-3-ultra-550b-a55b`
- llm calls: 2 · tokens: 5776 (prompt 2173 / completion 3603)
- started: 2026-12-02T12:51:59+00:00 · finished: 2026-12-02T12:53:59+00:00
# Patchter review report (success ✅)

**Goal:** Review this pull request for correctness, security, and maintainability issues and suggest actionable fixes.

**Target:** TDSxJONEY/pr-playground#1

This PR intentionally introduces flawed sample code to exercise Patchter's detection paths. While the demo purpose is clear, the code contains several judgment-level issues beyond the analyzer's mechanical findings: silent exception swallowing in compute(), a potential negative-width bug in format_line(), unchecked row indexing in table(), and a complete lack of test coverage for the new modules. These would be blockers in production code.

### Findings (10)

| Severity | File | Line | Category | Issue | Suggested fix |
|---|---|---|---|---|---|
| 🔴 high | `app/calc.py` | 15 | security | use of eval() on dynamically built strings | Avoid eval/exec; use ast.literal_eval for data parsing or an explicit dispatch table. |
| 🟠 medium | `app/calc.py` | 13 | correctness | compute() silently swallows all exceptions and returns None, masking failures | Either re-raise a specific exception or return a sentinel/error object; at minimum log the error. |
| 🟠 medium | `app/calc.py` | — | maintainability | New modules calc.py and report.py have no accompanying tests | Add unit tests covering normal and error paths for each public function. |
| 🟠 medium | `app/calc.py` | 18 | maintainability | bare 'except:' catches everything incl. KeyboardInterrupt | Catch a specific exception (e.g. except ValueError). |
| 🟡 low | `app/report.py` | 4 | correctness | format_line() padding width can become negative when value is long, causing misaligned output | Clamp the padding width to a minimum of 0 or handle overflow explicitly. |
| 🟡 low | `app/report.py` | 10 | correctness | table() assumes every row has at least two elements; will raise IndexError on malformed input | Validate row length before accessing row[0] and row[1], or use a safer iteration pattern. |
| 🟡 low | `app/calc.py` | 9 | correctness | mutable default argument in compute() | Default to None and create the value inside the function. |
| ℹ️ info | `README.md` | 16 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/calc.py` | 5 | maintainability | 2 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |
| ℹ️ info | `app/report.py` | 17 | maintainability | 1 TODO/FIXME marker(s) in this file | Track follow-ups as issues, or resolve before merge. |

### How this review happened

**Plan** — First gather PR metadata and changed files, then fetch full file contents for thorough static analysis covering correctness, security, and maintainability.

1. ✅ `github` — Fetch PR metadata to understand context, base/head branches, and description (attempt 2)
2. ✅ `github` — List all files changed in this PR to know what needs review
3. ✅ `github` — Retrieve full contents of each changed file for complete analysis (not just diffs)
4. ✅ `code_exec` — Run static analysis on all changed files for correctness, security (bandit), style (flake8), and complexity (radon)

### Run metadata

- run: `2634fce6` · provider: `nvidia:nvidia/nemotron-3-ultra-550b-a55b`
- llm calls: 2 · tokens: 5778 (prompt 2173 / completion 3605)
- started: 2026-12-02T12:54:09+00:00 · finished: 2026-12-02T12:55:58+00:00
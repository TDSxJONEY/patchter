"""Code-analysis tool: static analysis of PR file contents, never execution.

Security posture (deliberate tradeoff, recorded in MEMORY.md): the tool NEVER
runs code from the pull request. It writes file contents into a temp dir and
runs an ALLOWLIST of well-known static analyzers as subprocesses with tight
timeouts and output caps, plus dependency-free builtin AST checks that always
work even when flake8/radon/bandit aren't installed.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

from patchter.schemas import Finding, Severity, ToolResult
from patchter.tools.base import Tool

# Allowlisted external analyzers: name -> (argv prefix, timeout seconds).
ANALYZERS: dict[str, tuple[list[str], int]] = {
    "flake8": (["flake8", "--max-line-length=100", "--isolated"], 60),
    "radon": (["radon", "cc", "-s", "-j"], 60),
    "bandit": (["bandit", "-r", ".", "-f", "json", "-q"], 90),
}
OUTPUT_CAP_BYTES = 100_000  # per-analyzer stdout cap; keeps reports readable
LONG_LINE_LIMIT = 120
COMPLEXITY_THRESHOLD = 10


class CodeExecTool(Tool):
    name = "code_exec"
    description = (
        "Static analysis of pull-request file contents. Actions: analyze_files. "
        "Runs builtin AST checks always; flake8/radon/bandit when installed. "
        "Never executes PR code."
    )

    def run(self, **inputs: Any) -> ToolResult:
        try:
            self.require(inputs, "files")
            output = self._analyze(inputs)
        except (ValueError, TypeError) as exc:
            return self._fail(str(exc))
        return self._ok(output)

    # ---------- actions ----------

    def _analyze(self, inputs: dict[str, Any]) -> dict[str, Any]:
        files = inputs["files"]
        if not isinstance(files, list):
            raise TypeError("'files' must be a list of {path, content} objects")
        analyzers = inputs.get("analyzers") or ["builtin"]
        unknown = [name for name in analyzers if name != "builtin" and name not in ANALYZERS]
        if unknown:
            raise ValueError(
                f"unknown analyzers {unknown}; valid: {['builtin'] + sorted(ANALYZERS)}"
            )
        contents, patch_only = self._split_inputs(files)

        findings: list[Finding] = []
        notes: list[str] = []
        if "builtin" in analyzers:
            for path, content in contents.items():
                findings.extend(self._builtin_checks(path, content))
            for path, patch in patch_only.items():
                findings.extend(self._patch_checks(path, patch))
            if patch_only:
                notes.append(
                    f"{len(patch_only)} file(s) analyzed from diff only; AST checks "
                    "skipped — fetch full contents with github.get_contents first"
                )
        external = [name for name in analyzers if name != "builtin"]
        if external:
            ext_findings, ext_notes = self._run_external(contents, external)
            findings.extend(ext_findings)
            notes.extend(ext_notes)

        return {
            "files_analyzed": len(contents) + len(patch_only),
            "analyzers_run": list(analyzers),
            "findings": [finding.to_dict() for finding in findings],
            "notes": notes,
        }

    # ---------- builtin checks (no dependencies) ----------

    def _builtin_checks(self, path: str, content: str) -> list[Finding]:
        findings: list[Finding] = []
        if path.endswith(".py"):
            findings.extend(self._python_checks(path, content))
        findings.extend(self._generic_checks(path, content))
        return findings

    def _python_checks(self, path: str, content: str) -> list[Finding]:
        findings: list[Finding] = []
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError as exc:
            return [
                Finding(
                    file=path,
                    line=exc.lineno,
                    severity=Severity.CRITICAL,
                    category="syntax",
                    message=f"file does not parse: {exc.msg}",
                    suggested_fix="Fix the syntax error before requesting review.",
                    evidence=(exc.text or "").strip()[:200],
                )
            ]

        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in ("eval", "exec"):
                    findings.append(
                        Finding(
                            file=path,
                            line=node.lineno,
                            severity=Severity.HIGH,
                            category="security",
                            message=f"use of {node.func.id}() on dynamically built strings",
                            suggested_fix=(
                                "Avoid eval/exec; use ast.literal_eval for data "
                                "parsing or an explicit dispatch table."
                            ),
                            evidence=f"{node.func.id}(...) at line {node.lineno}",
                        )
                    )
                elif node.func.id == "open":
                    mode = self._open_mode(node)
                    has_encoding = any(kw.arg == "encoding" for kw in node.keywords)
                    if mode and "b" not in mode and not has_encoding:
                        findings.append(
                            Finding(
                                file=path,
                                line=node.lineno,
                                severity=Severity.LOW,
                                category="portability",
                                message="open() without explicit encoding",
                                suggested_fix="Pass encoding='utf-8' to open().",
                                evidence=f"open(mode={mode!r}) without encoding kwarg",
                            )
                        )
            if isinstance(node, ast.ExceptHandler):
                if node.type is None:
                    findings.append(
                        Finding(
                            file=path,
                            line=node.lineno,
                            severity=Severity.MEDIUM,
                            category="maintainability",
                            message="bare 'except:' catches everything incl. KeyboardInterrupt",
                            suggested_fix="Catch a specific exception (e.g. except ValueError).",
                            evidence="except: without exception type",
                        )
                    )
                elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    findings.append(
                        Finding(
                            file=path,
                            line=node.lineno,
                            severity=Severity.MEDIUM,
                            category="maintainability",
                            message="exception swallowed silently (except: pass)",
                            suggested_fix="Log the exception or handle it explicitly.",
                            evidence="except <E>: pass",
                        )
                    )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for default in list(node.args.defaults) + [
                    d for d in node.args.kw_defaults if d is not None
                ]:
                    if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                        findings.append(
                            Finding(
                                file=path,
                                line=node.lineno,
                                severity=Severity.LOW,
                                category="correctness",
                                message=f"mutable default argument in {node.name}()",
                                suggested_fix=(
                                    "Default to None and create the value inside the function."
                                ),
                                evidence=f"def {node.name}(...=<mutable>)",
                            )
                        )
            if isinstance(node, ast.ImportFrom) and any(
                alias.name == "*" for alias in node.names
            ):
                findings.append(
                    Finding(
                        file=path,
                        line=node.lineno,
                        severity=Severity.LOW,
                        category="maintainability",
                        message="star import pollutes the namespace",
                        suggested_fix="Import only the names you use.",
                        evidence="from x import *",
                    )
                )
        return findings

    def _generic_checks(self, path: str, content: str) -> list[Finding]:
        findings: list[Finding] = []
        lines = content.splitlines()
        for lineno, line in enumerate(lines, start=1):
            if len(line) > LONG_LINE_LIMIT:
                findings.append(
                    Finding(
                        file=path,
                        line=lineno,
                        severity=Severity.INFO,
                        category="style",
                        message=f"line longer than {LONG_LINE_LIMIT} characters",
                        suggested_fix="Wrap the line for readability.",
                        evidence=f"{len(line)} chars",
                    )
                )
        todos = [
            lineno
            for lineno, line in enumerate(lines, start=1)
            if "TODO" in line or "FIXME" in line
        ]
        if todos:
            findings.append(
                Finding(
                    file=path,
                    line=todos[0],
                    severity=Severity.INFO,
                    category="maintainability",
                    message=f"{len(todos)} TODO/FIXME marker(s) in this file",
                    suggested_fix="Track follow-ups as issues, or resolve before merge.",
                    evidence=f"lines: {todos[:5]}",
                )
            )
        return findings

    @staticmethod
    def _open_mode(call: ast.Call) -> str | None:
        """Best-effort extraction of the mode string of an open() call."""
        if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
            return str(call.args[1].value)
        for kw in call.keywords:
            if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                return str(kw.value.value)
        return "r"  # default mode

    # ---------- external analyzers (allowlisted subprocesses) ----------

    def _run_external(
        self, contents: dict[str, str], analyzers: list[str]
    ) -> tuple[list[Finding], list[str]]:
        findings: list[Finding] = []
        notes: list[str] = []
        with tempfile.TemporaryDirectory(prefix="patchter-") as workdir:
            for rel_path, content in contents.items():
                # Never trust paths from the API: keep them inside the sandbox.
                safe = os.path.normpath(rel_path).lstrip("\\/.")
                target = os.path.join(workdir, safe)
                os.makedirs(os.path.dirname(target) or workdir, exist_ok=True)
                with open(target, "w", encoding="utf-8", errors="replace") as handle:
                    handle.write(content)
            for name in analyzers:
                argv, timeout = ANALYZERS[name]
                if shutil.which(argv[0]) is None:
                    notes.append(f"{name} not installed; skipped (pip install patchter[tools])")
                    continue
                try:
                    proc = subprocess.run(  # allowlisted argv only; never a shell
                        check=False,  # linter exit codes are data, not failures
                        argv=argv,
                        cwd=workdir,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        env={"PATH": os.environ.get("PATH", ""), "HOME": workdir},
                    )
                except subprocess.TimeoutExpired:
                    notes.append(f"{name} timed out after {timeout}s; results may be partial")
                    continue
                findings.extend(self._parse_analyzer_output(name, (proc.stdout or "")[:OUTPUT_CAP_BYTES]))
        return findings, notes

    def _parse_analyzer_output(self, name: str, stdout: str) -> list[Finding]:
        findings: list[Finding] = []
        if not stdout.strip():
            return findings
        if name == "flake8":
            for line in stdout.splitlines():
                parts = line.split(":", 3)
                if len(parts) == 4 and parts[1].isdigit():
                    findings.append(
                        Finding(
                            file=parts[0],
                            line=int(parts[1]),
                            severity=Severity.LOW,
                            category="style",
                            message=parts[3].strip(),
                            suggested_fix="Apply the linter's suggestion.",
                            evidence=line.strip()[:200],
                        )
                    )
        elif name == "radon":
            try:
                data = json.loads(stdout)
            except ValueError:
                return findings
            for path, blocks in data.items():
                for block in blocks if isinstance(blocks, list) else []:
                    if block.get("type") == "method" and block.get("complexity", 0) > COMPLEXITY_THRESHOLD:
                        findings.append(
                            Finding(
                                file=path,
                                line=block.get("lineno"),
                                severity=Severity.MEDIUM,
                                category="maintainability",
                                message=(
                                    f"{block.get('name', '?')} has cyclomatic complexity "
                                    f"{block.get('complexity')} (>{COMPLEXITY_THRESHOLD})"
                                ),
                                suggested_fix="Split the function into smaller units.",
                                evidence=json.dumps(block)[:200],
                            )
                        )
        elif name == "bandit":
            try:
                data = json.loads(stdout)
            except ValueError:
                return findings
            for item in data.get("results", []):
                findings.append(
                    Finding(
                        file=item.get("filename", ""),
                        line=int(item.get("line_number") or 0) or None,
                        severity=Severity.coerce(
                            {
                                "LOW": "low",
                                "MEDIUM": "medium",
                                "HIGH": "high",
                            }.get(item.get("issue_severity", "LOW"), "low")
                        ),
                        category="security",
                        message=f"{item.get('test_name', '?')}: {item.get('issue_text', '')}",
                        suggested_fix="Review the flagged pattern; see bandit docs for the fix.",
                        evidence=item.get("code", "").strip()[:200],
                    )
                )
        return findings

    # ---------- helpers ----------

    @staticmethod
    def _split_inputs(files: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, str]]:
        """Split planned inputs into (full contents, diff-only patches).

        Full contents (from github.get_contents) get every check; patches
        (from github.get_files) get only diff-safe checks — parsing a diff
        hunk as Python would report bogus syntax errors.
        """
        contents: dict[str, str] = {}
        patch_only: dict[str, str] = {}
        for item in files:
            if not isinstance(item, dict):
                continue
            path = item.get("filename") or item.get("path")
            if not path:
                continue
            if item.get("content"):
                contents[path] = item["content"]
            elif item.get("patch"):
                patch_only[path] = item["patch"]
        return contents, patch_only

    def _patch_checks(self, path: str, patch: str) -> list[Finding]:
        """Diff-safe checks: run generic checks over the ADDED lines only."""
        return self._generic_checks(path, "\n".join(self._added_lines(patch)))

    @staticmethod
    def _added_lines(patch: str) -> list[str]:
        added: list[str] = []
        for line in patch.splitlines():
            if line.startswith(("+++", "---", "@@")):
                continue
            if line.startswith("+"):
                added.append(line[1:])
        return added

    def _ok(self, output: dict[str, Any]) -> ToolResult:
        return ToolResult(tool=self.name, ok=True, output=output)

    def _fail(self, error: str) -> ToolResult:
        return ToolResult(tool=self.name, ok=False, error=error)
"""Synthesis and rendering: tool outputs -> structured findings -> report.

Two finding sources are merged deliberately:
  * deterministic analyzer findings (code_exec) — mechanical, always trusted
  * LLM synthesis findings — judgment (design, logic, PR-description fit)
The synthesis prompt is told to focus on the second kind and not repeat lint
output, so the final report doesn't say the same thing twice.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from patchter.llm_client import LLMClient
from patchter.schemas import Finding, RunReport, Severity
from patchter.trace import TraceLogger

SYNTHESIS_SYSTEM_PROMPT = """You are the reviewer of Patchter, an autonomous pull-request \
review agent. Given the PR metadata, the changed files, and deterministic static-analysis \
output, produce a JSON review:

{
  "summary": "2-4 sentence executive summary of this PR's quality",
  "findings": [
    {
      "file": "path/within/repo",
      "line": <int or null>,
      "severity": "info|low|medium|high|critical",
      "category": "security|correctness|maintainability|performance|docs|general",
      "message": "what is wrong, concretely",
      "suggested_fix": "actionable fix",
      "evidence": "the line or diff excerpt that proves it"
    }
  ]
}

Rules:
- Focus on judgment-level issues: logic bugs, security holes, missing error handling, \
API misuse, and mismatches with the PR description. Do NOT repeat mechanical lint/builtin \
analyzer findings already provided below.
- Every finding must cite evidence from the diff. No speculation.
- If the PR looks good, return an empty findings list and say so in the summary.
- Output JSON only.
"""

STATUS_ICONS = {
    "success": "✅",
    "partial": "🟡",
    "failed": "🔴",
    "plan-only": "🧭",
}


@dataclass
class SynthesisResult:
    summary: str = ""
    findings: list[Finding] = field(default_factory=list)
    invalid_entries: int = 0


def synthesize_review(
    client: LLMClient,
    tracer: TraceLogger,
    *,
    goal: str,
    pr: dict[str, Any],
    files: list[dict[str, Any]],
    analysis: dict[str, Any],
) -> SynthesisResult:
    """Ask the LLM for judgment-level findings over the gathered evidence."""
    payload = {
        "goal": goal,
        "pr": {k: pr.get(k) for k in ("title", "body", "head_ref", "base_ref")},
        "files": files,
        "analyzer_findings": analysis.get("findings", []),
    }
    messages = [
        {"role": "system", "content": SYNTHESIS_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)[:60_000]},
    ]
    tracer.llm_call(client.providers[0].name, client.providers[0].model, "synthesis")
    response = client.complete(messages, purpose="synthesis", want_json=True)
    tracer.llm_result(response.provider, response.model, response.prompt_tokens, "synthesis")
    return _parse_synthesis(response.text)


def _parse_synthesis(raw_text: str) -> SynthesisResult:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return SynthesisResult(summary="(synthesis failed: model returned invalid JSON)")
    findings: list[Finding] = []
    invalid = 0
    for item in data.get("findings", []):
        try:
            findings.append(Finding.from_dict(item))
        except (ValueError, TypeError):
            invalid += 1  # a malformed finding shouldn't kill the whole report
    return SynthesisResult(
        summary=str(data.get("summary", "")), findings=findings, invalid_entries=invalid
    )


def render_markdown(report: RunReport, *, for_comment: bool = False) -> str:
    """Human-readable report: summary, findings table, execution trace."""
    icon = STATUS_ICONS.get(report.status.value, "❓")
    lines: list[str] = []
    if for_comment:
        lines.append(f"## {icon} Patchter review — {report.status.value}")
    else:
        lines.append(f"# Patchter review report ({report.status.value} {icon})")
        lines.append("")
        lines.append(f"**Goal:** {report.goal}")
        lines.append("")
        lines.append(f"**Target:** {report.repo}#{report.pr_number}")
    lines.append("")
    lines.append(report.summary or "_No summary produced._")
    lines.append("")

    # ---- findings ----
    lines.append(f"### Findings ({len(report.findings)})")
    lines.append("")
    if report.findings:
        lines.append("| Severity | File | Line | Category | Issue | Suggested fix |")
        lines.append("|---|---|---|---|---|---|")
        for finding in sorted(report.findings, key=lambda f: _severity_rank(f.severity)):
            lines.append(
                f"| {_severity_icon(finding.severity)} {finding.severity.value} "
                f"| `{finding.file}` "
                f"| {finding.line if finding.line is not None else '—'} "
                f"| {finding.category} "
                f"| {_cell(finding.message)} "
                f"| {_cell(finding.suggested_fix) or '—'} |"
            )
    else:
        lines.append("No findings. 🎉")
    lines.append("")

    # ---- execution trace ----
    lines.append("### How this review happened")
    lines.append("")
    if report.plan is not None:
        lines.append(f"**Plan** — {report.plan.rationale}")
        lines.append("")
        for step, outcome in zip(report.plan.steps, report.steps):
            status_icon = {"completed": "✅", "failed": "❌", "skipped": "⏭️"}.get(
                outcome.status, "❓"
            )
            attempts = f" (attempt {outcome.attempts})" if outcome.attempts > 1 else ""
            lines.append(f"{step_index(step, report)}. {status_icon} `{step.tool}` — "
                         f"{step.description}{attempts}")
            if outcome.error:
                lines.append(f"   - error: {outcome.error}")
    lines.append("")
    if report.failures:
        lines.append("**Failures & recoveries**")
        lines.append("")
        for failure in report.failures:
            lines.append(f"- {failure.get('step', '?')}: {failure.get('error', failure)}")
        lines.append("")

    # ---- metadata ----
    lines.append("### Run metadata")
    lines.append("")
    usage = report.usage
    lines.append(f"- run: `{report.run_id}` · provider: `{report.provider}`")
    lines.append(
        f"- llm calls: {usage.calls} · tokens: {usage.total_tokens} "
        f"(prompt {usage.prompt_tokens} / completion {usage.completion_tokens})"
    )
    lines.append(f"- started: {report.started_at} · finished: {report.finished_at}")
    return "\n".join(lines)


def write_outputs(out_dir: Path, report: RunReport, body_md: str) -> dict[str, Path]:
    """Write report.json / report.md; trace.jsonl is written by the tracer."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    json_path.write_text(report.to_json(), encoding="utf-8")
    md_path.write_text(body_md, encoding="utf-8")
    return {"report_json": json_path, "report_md": md_path}


# ---------- small helpers ----------

_SEVERITY_ORDER = ["info", "low", "medium", "high", "critical"]


def _severity_rank(severity: Severity) -> int:
    return -_SEVERITY_ORDER.index(severity.value)


def _severity_icon(severity: Severity) -> str:
    return {
        "critical": "🔥",
        "high": "🔴",
        "medium": "🟠",
        "low": "🟡",
        "info": "ℹ️",
    }[severity.value]


def _cell(text: str, limit: int = 120) -> str:
    text = " ".join((text or "").split()).replace("|", "\\|")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def step_index(step, report: RunReport) -> int:
    try:
        return report.plan.steps.index(step) + 1
    except ValueError:
        return 0
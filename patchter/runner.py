"""Pipeline glue: goal in, structured report out.

Order of operations:
  parse PR ref -> build client (with fault injection) -> plan -> execute ->
  synthesize -> render -> (optionally) update the sticky PR comment -> write
outputs. Every stage failure ends in a documented RunReport, never a crash —
which is why the report skeleton is built BEFORE any risky stage runs.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from patchter.config import ConfigError, Settings
from patchter.executor import Budgets, execute_plan
from patchter.faults import FaultInjector, build_client
from patchter.llm_client import LLMClient, LLMError
from patchter.planner import PlanError, ReviewRules, build_plan
from patchter.reporter import render_markdown, synthesize_review, write_outputs
from patchter.schemas import Finding, Plan, RunReport, RunStatus
from patchter.tools import build_registry
from patchter.trace import TraceLogger

PR_REF_PATTERN = re.compile(
    r"^(?:https?://github\.com/)?(?P<repo>[\w.-]+/[\w.-]+)"
    r"(?:/pull/(?P<num2>\d+))?(?:#(?P<num1>\d+))?/?$"
)

DEFAULT_GOAL = (
    "Review this pull request for correctness, security, and maintainability "
    "issues and suggest actionable fixes."
)


class BudgetExceeded(Exception):
    """Raised when the run would exceed its LLM-call budget."""


def parse_pr_ref(ref: str) -> tuple[str, int]:
    """Accept 'owner/repo#7', 'owner/repo/pull/7', or the full PR URL."""
    match = PR_REF_PATTERN.match(ref.strip())
    if not match or not (match.group("num1") or match.group("num2")):
        raise ValueError(f"cannot parse PR reference {ref!r}; use owner/repo#123 or the PR URL")
    number = match.group("num1") or match.group("num2")
    return match.group("repo"), int(number)


def _check_llm_budget(client: LLMClient, settings: Settings) -> None:
    if client.usage.calls >= settings.max_llm_calls:
        raise BudgetExceeded(
            f"LLM-call budget of {settings.max_llm_calls} exhausted; stopping to protect quota"
        )


def run_review(
    settings: Settings,
    pr_ref: str,
    *,
    goal: str = "",
    out_dir: Path = Path("out"),
    dry_run: bool = False,
    post_comment: bool = True,
    inject_failure: str | None = None,
    echo_trace: bool = True,
) -> RunReport:
    """Execute one full review run and return its structured report."""
    injector = FaultInjector(inject_failure)
    goal = goal.strip() or DEFAULT_GOAL
    run_id = uuid.uuid4().hex[:8]
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    report = RunReport(
        run_id=run_id,
        repo="",
        pr_number=None,
        goal=goal,
        status=RunStatus.SUCCESS,
        started_at=started_at,
        provider=f"{settings.llm_provider}:{settings.llm_model}",
    )
    client: Any = None

    with TraceLogger(out_dir / "trace.jsonl", echo=echo_trace) as tracer:
        tracer.run_start(run_id, goal, "", None)
        try:
            repo, number = parse_pr_ref(pr_ref)
            report.repo, report.pr_number = repo, number
            tracer.log("pr_resolved", repo=repo, pr=number)
            settings.validate_for_use()
            client = build_client(settings, injector, on_event=tracer.log)
            registry = build_registry(settings)
            budgets = Budgets(max_steps=settings.max_steps)
            report.plan = _plan(
                client=client,
                tracer=tracer,
                settings=settings,
                goal=goal,
                repo=repo,
                number=number,
                registry=registry,
            )
            if dry_run:
                report.status = RunStatus.SUCCESS
                report.summary = f"Plan-only run: {len(report.plan.steps)} steps planned."
                return report

            execution = execute_plan(
                report.plan,
                registry,
                tracer,
                context={"repo": repo, "number": number, "goal": goal},
                planner_fn=lambda failure: _plan(
                    client=client,
                    tracer=tracer,
                    settings=settings,
                    goal=goal,
                    repo=repo,
                    number=number,
                    registry=registry,
                    failure_context=failure,
                ),
                budgets=budgets,
                injector=injector,
            )
            report.steps = execution.outcomes
            report.failures = execution.failures

            _check_llm_budget(client, settings)
            pr = execution.merged_output("get_pr") or {"repo": repo, "number": number}
            files = (execution.merged_output("get_files") or {}).get("files", [])
            analysis = execution.merged_output("analyze_files") or {}
            synthesis = synthesize_review(
                client, tracer, goal=goal, pr=pr, files=files, analysis=analysis
            )
            report.findings = _merge_findings(synthesis.findings, analysis)
            report.summary = synthesis.summary
            report.file_summaries = synthesis.file_summaries
            report.changes = [
                {
                    "filename": f.get("filename", ""),
                    "status": f.get("status", ""),
                    "additions": f.get("additions", 0),
                    "deletions": f.get("deletions", 0),
                }
                for f in files
                if f.get("filename")
            ]

            if post_comment:
                _post_comment(registry, tracer, report, pr, run_repo=repo, number=number)
            report.status = (
                RunStatus.SUCCESS if not execution.failures else RunStatus.PARTIAL
            )
        except (PlanError, LLMError, BudgetExceeded, ValueError, ConfigError) as exc:
            report.status = RunStatus.FAILED
            report.failures.append({"step": "run", "error": str(exc)})
            report.summary = f"Run failed: {exc}"
            tracer.error("run failed", error=str(exc))
        finally:
            report.usage = client.usage if client is not None else report.usage
            report.finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            tracer.run_end(
                report.status.value, len(report.findings), len(report.failures)
            )
            body = render_markdown(report)
            write_outputs(out_dir, report, body)
    return report


def _plan(
    *,
    client: Any,
    tracer: TraceLogger,
    settings: Settings,
    goal: str,
    repo: str,
    number: int,
    registry: dict[str, Any],
    failure_context: dict[str, Any] | None = None,
) -> Plan:
    _check_llm_budget(client, settings)
    goal_with_context = goal
    if failure_context:
        goal_with_context += (
            "\n\nPrevious attempt failed at step: "
            f"{failure_context['failed_step']} (tool {failure_context['tool']}, "
            f"error: {failure_context['error']}). Plan a different approach for the "
            "remaining work."
        )
    return build_plan(
        client,
        tracer,
        goal=goal_with_context,
        repo=repo,
        number=number,
        tool_specs=[tool.spec() for tool in registry.values()],
        rules=ReviewRules(
            strictness=settings.strictness,
            ignore_paths=settings.ignore_paths,
            custom_instructions=settings.custom_instructions,
        ),
    )


def _merge_findings(
    synthesis_findings: list[Finding], analysis: dict[str, Any]
) -> list[Finding]:
    """Synthesis findings first (judgment), then deterministic analyzer findings."""
    merged = list(synthesis_findings)
    for item in analysis.get("findings", []):
        try:
            merged.append(Finding.from_dict(item))
        except (ValueError, TypeError):
            continue
    return merged


def _post_comment(
    registry: dict[str, Any],
    tracer: TraceLogger,
    report: RunReport,
    pr: dict[str, Any],
    *,
    run_repo: str,
    number: int,
) -> None:
    from patchter.tools.github import GitHubTool  # local import: optional stage

    github = registry.get("github")
    if not isinstance(github, GitHubTool):
        return
    body = render_markdown(report, for_comment=True)
    result = github.run(
        action="upsert_comment",
        repo=run_repo,
        number=number,
        body=body,
        run_id=report.run_id,
        head_sha=pr.get("head_sha", ""),
    )
    if result.ok:
        tracer.log("comment_upserted", **result.output)
    else:
        tracer.error("comment not posted", error=result.error)
        report.failures.append({"step": "post_comment", "error": result.error})
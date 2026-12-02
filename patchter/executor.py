"""Executor: run the plan step by step, with retries, replanning, and budgets.

Recovery policy (the robustness requirement):
  1. a failing step retries up to ``step.max_attempts``
  2. on final failure the planner is re-invoked with the error as context,
     and the remaining plan is replaced (max ``max_replans`` times)
  3. if replanning is impossible/exhausted, the failure is recorded and the
     run degrades to PARTIAL with a documented failure list — it never
     silently pretends the step succeeded.

Budgets (max steps / max replans) exist because an LLM-driven loop without
ceilings is how you burn a free-tier quota at 3am.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from patchter.faults import FaultInjector, github_fault_result
from patchter.schemas import Plan, Step, StepOutcome, ToolResult
from patchter.tools.base import Tool
from patchter.trace import TraceLogger

MAX_REPLANS = 2

PlannerFn = Callable[[dict[str, Any]], Plan]


@dataclass
class Budgets:
    max_steps: int = 12
    max_replans: int = MAX_REPLANS

    def exceeded_steps(self, executed: int) -> bool:
        return executed >= self.max_steps


@dataclass
class ExecutionResult:
    outcomes: list[StepOutcome] = field(default_factory=list)
    outputs: dict[str, Any] = field(default_factory=dict)
    failures: list[dict[str, Any]] = field(default_factory=list)
    replans: int = 0

    def merged_output(self, action: str) -> dict[str, Any]:
        return self.outputs.get(action, {})


def execute_plan(
    plan: Plan,
    registry: dict[str, Tool],
    tracer: TraceLogger,
    *,
    context: dict[str, Any],
    planner_fn: PlannerFn | None = None,
    budgets: Budgets | None = None,
    injector: FaultInjector | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ExecutionResult:
    """Execute (and re-plan) until the plan is exhausted or budgets hit."""
    injector = injector or FaultInjector()
    budgets = budgets or Budgets()
    result = ExecutionResult()
    steps = list(plan.steps)
    executed = 0
    index = 0

    while index < len(steps):
        step = steps[index]
        if budgets.exceeded_steps(executed):
            result.failures.append(
                {"step": step.description, "reason": f"step budget {budgets.max_steps} exhausted"}
            )
            tracer.error("step budget exhausted", step=step.description)
            break

        tool = registry.get(step.tool)
        tracer.step_start(index, step.tool, step.description)
        if tool is None:
            outcome = StepOutcome(step=step, status="failed", error=f"unknown tool {step.tool!r}")
            result.outcomes.append(outcome)
            result.failures.append({"step": step.description, "error": outcome.error})
            index += 1
            continue

        outcome, replanned = _run_step_with_recovery(
            step,
            tool,
            tracer,
            context=context,
            outputs=result.outputs,
            planner_fn=planner_fn,
            budgets=budgets,
            injector=injector,
            replans_used=result.replans,
            clock=clock,
        )
        executed += 1
        result.outcomes.append(outcome)
        if outcome.result is not None and outcome.result.ok:
            _merge_output(result.outputs, step, outcome.result)
        if outcome.status == "failed":
            result.failures.append(
                {"step": step.description, "error": outcome.error, "attempts": outcome.attempts}
            )
        if replanned is not None:
            # The failed step's outcome is already recorded; run the fresh
            # plan from its start (index 0), not from the failed position.
            steps = replanned
            index = 0
            result.replans += 1
        else:
            index += 1

    return result


def _run_step_with_recovery(
    step: Step,
    tool: Tool,
    tracer: TraceLogger,
    *,
    context: dict[str, Any],
    outputs: dict[str, Any],
    planner_fn: PlannerFn | None,
    budgets: Budgets,
    injector: FaultInjector,
    replans_used: int,
    clock: Callable[[], float],
):
    """Run one step with retries; on final failure, try a replan. Returns
    (outcome, replanned_steps_or_None)."""
    inputs = _fill_context(step.inputs, context, outputs)
    last_error = ""

    for attempt in range(1, step.max_attempts + 1):
        tracer.tool_call(tool.name, inputs)
        started = clock()
        fault = github_fault_result(injector) if tool.name == "github" else None
        if fault is not None:
            tracer.error("fault injected", fault=injector.name)
            result = fault
        else:
            result = tool.run(**inputs)
        duration_ms = int((clock() - started) * 1000)
        tracer.tool_result(tool.name, result.ok, duration_ms, result.error)
        _trace_rate_limit(tool, tracer)
        if result.ok and _verify(step, result):
            return StepOutcome(step=step, status="completed", result=result, attempts=attempt), None
        last_error = result.error or "verification failed: empty or implausible output"
        tracer.error("step failed", step=step.description, attempt=attempt, error=last_error)

    # retries exhausted -> try replanning the remaining plan once per budget
    if planner_fn is not None and replans_used < budgets.max_replans:
        try:
            new_plan = planner_fn(
                {
                    "failed_step": step.description,
                    "tool": tool.name,
                    "error": last_error,
                    "inputs": inputs,
                }
            )
            replanned = list(new_plan.steps)  # replaces the *remaining* plan
            tracer.replan(f"step '{step.description}' failed: {last_error}", len(replanned))
            return (
                StepOutcome(
                    step=step, status="failed", attempts=step.max_attempts, error=last_error
                ),
                replanned,
            )
        except Exception as exc:  # noqa: BLE001 - injected planner may raise anything; degrade, don't crash
            tracer.error("replan failed", error=str(exc))

    return StepOutcome(step=step, status="failed", attempts=step.max_attempts, error=last_error), None


def _trace_rate_limit(tool: Tool, tracer: TraceLogger) -> None:
    """Surface GitHub quota pressure BEFORE it turns into a failure."""
    rate = getattr(tool, "last_rate_limit", None)
    if isinstance(rate, dict) and rate.get("remaining") is not None and rate["remaining"] <= 5:
        tracer.log("github_rate_limit", tool=tool.name, **rate)


def _fill_context(
    inputs: dict[str, Any],
    context: dict[str, Any],
    outputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Complete step inputs with known run context and earlier tool outputs.

    LLMs routinely omit plumbing (repo/number, or the files list for analysis).
    Rather than failing the step, the executor wires in what it already knows —
    full contents from a get_contents step, else the file list from get_files.
    """
    filled = dict(inputs)
    if context.get("repo") and not filled.get("repo"):
        filled["repo"] = context["repo"]
    if context.get("number") and not filled.get("number"):
        filled["number"] = context["number"]
    if filled.get("action") == "analyze_files" and not filled.get("files"):
        outputs = outputs or {}
        fetched = outputs.get("get_contents", {}).get("contents")
        if fetched:
            filled["files"] = fetched
        else:
            listed = outputs.get("get_files", {}).get("files")
            if listed:
                filled["files"] = listed
    return filled


def _merge_output(outputs: dict[str, Any], step: Step, result: ToolResult) -> None:
    action = str(step.inputs.get("action", step.tool))
    outputs[action] = result.output


def _verify(step: Step, result: ToolResult) -> bool:
    """Cheap structural check: did the tool return something usable?"""
    return result.ok and bool(result.output)
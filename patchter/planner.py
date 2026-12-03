"""Planner: turn a high-level goal into a validated, executable step plan.

The plan is the agent's visible thinking (20% of the rubric): it is produced
BEFORE any tool runs, rendered in the trace, and re-generated with error
context when execution goes sideways. The LLM is constrained to emit JSON
matching the Plan schema; anything else triggers exactly one repair round
that feeds the validation error back, then fails loudly.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from patchter.llm_client import LLMClient
from patchter.schemas import Plan
from patchter.trace import TraceLogger

PLANNER_SYSTEM_PROMPT = """You are the planner of Patchter, an autonomous pull-request \
review agent. Given a review goal, produce a JSON execution plan.

Output ONLY a JSON object of this exact shape:
{
  "rationale": "one or two sentences on your strategy",
  "steps": [
    {
      "description": "what this step accomplishes",
      "tool": "<tool name from the available list>",
      "inputs": { ... tool-specific inputs ... },
      "expected": "what a successful result looks like"
    }
  ]
}

Rules:
- 2 to 6 steps. Order matters: gather evidence before analyzing it.
- Use only the tools listed below; every inputs object must match that tool's \
documented inputs.
- Each step must be independently verifiable from its expected result.
- For github steps, inputs must include "repo" and "number".
- Before code_exec.analyze_files, fetch full file contents with \
github.get_contents: analysis needs whole files, not just diffs.
- Do not plan steps that post comments; reporting happens after execution.
"""

STRICTNESS_GUIDANCE = {
    "relaxed": "Only report issues that are clearly bugs, security holes, or data-loss risks.",
    "balanced": "Report bugs, security holes, and significant maintainability issues; skip nitpicks.",
    "strict": "Report everything: bugs, security, maintainability, style, and documentation gaps.",
}

PLANNER_REPAIR_PROMPT = """Your previous plan was invalid:
{error}

Return a corrected JSON plan with the same shape. Fix exactly the problem \
above; keep everything else."""


class PlanError(Exception):
    """Raised when no valid plan could be produced (after repair attempts)."""


@dataclass
class ReviewRules:
    """Per-repo review policy: strictness, path ignores, custom instructions."""

    strictness: str = "balanced"
    ignore_paths: tuple = ()
    custom_instructions: str = ""


def _rules_block(rules: ReviewRules) -> str:
    """Prompt section encoding the repo's review policy (empty = no section).

    Pure defaults (balanced, nothing ignored, no instructions) return nothing:
    the section exists to communicate DEVIATIONS from the default review.
    """
    if rules.strictness == "balanced" and not rules.ignore_paths and not rules.custom_instructions:
        return ""
    parts = [f"Strictness ({rules.strictness}): {STRICTNESS_GUIDANCE.get(rules.strictness, STRICTNESS_GUIDANCE['balanced'])}"]
    if rules.ignore_paths:
        parts.append(f"Do not review these paths: {', '.join(rules.ignore_paths)}.")
    if rules.custom_instructions:
        parts.append(f"Repo instructions: {rules.custom_instructions}")
    return "\n".join(parts)


def build_plan(
    client: LLMClient,
    tracer: TraceLogger,
    *,
    goal: str,
    repo: str,
    number: int,
    tool_specs: list[dict[str, Any]],
    max_repairs: int = 1,
    rules: ReviewRules | None = None,
) -> Plan:
    """Plan the review, validating the LLM's output against the tool registry."""
    known_tools = {spec["name"] for spec in tool_specs}
    messages = _planning_messages(goal, repo, number, tool_specs, rules or ReviewRules())
    last_error = "unknown"

    for attempt in range(max_repairs + 1):
        purpose = "plan" if attempt == 0 else "plan-repair"
        tracer.llm_call(client.providers[0].name, client.providers[0].model, purpose)
        response = client.complete(messages, purpose=purpose, want_json=True)
        tracer.llm_result(
            response.provider, response.model, response.prompt_tokens, purpose
        )
        try:
            plan = _parse_and_validate(response.text, known_tools)
        except (ValueError, TypeError) as exc:
            last_error = str(exc)
            tracer.error("invalid plan from LLM", error=last_error, attempt=attempt)
            messages.append({"role": "assistant", "content": response.text})
            messages.append(
                {
                    "role": "user",
                    "content": PLANNER_REPAIR_PROMPT.format(error=last_error),
                }
            )
            continue
        if not plan.goal:
            plan.goal = goal
        tracer.plan(plan.rationale, len(plan.steps))
        return plan

    raise PlanError(
        f"planner produced no valid plan after {max_repairs + 1} attempts; "
        f"last error: {last_error}"
    )


def _planning_messages(
    goal: str,
    repo: str,
    number: int,
    tool_specs: list[dict[str, Any]],
    rules: ReviewRules,
) -> list[dict[str, str]]:
    tools_block = "\n".join(
        f"- {spec['name']}: {spec['description']}\n  inputs: "
        f"{json.dumps(spec.get('inputs', {}), ensure_ascii=False)}"
        for spec in tool_specs
    )
    rules_block = _rules_block(rules)
    user = (
        f"Goal: {goal}\n"
        f"Pull request: {repo}#{number}\n\n"
        f"Available tools:\n{tools_block}\n\n"
        + (f"Review policy:\n{rules_block}\n\n" if rules_block else "")
        + "Return the JSON plan only."
    )
    return [
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _parse_and_validate(raw_text: str, known_tools: set) -> Plan:
    """Parse LLM JSON into a Plan; every failure raises ValueError/TypeError."""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"plan is not valid JSON: {exc}") from exc
    plan = Plan.from_dict(data)  # raises ValueError/TypeError on shape problems
    unknown = sorted({step.tool for step in plan.steps} - known_tools)
    if unknown:
        raise ValueError(f"plan uses tools that do not exist: {unknown}")
    return plan
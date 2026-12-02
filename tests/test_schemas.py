"""Tests for the schema contracts: tolerant parsing, strict validation."""
import json

import pytest

from patchter.schemas import (
    Finding,
    Plan,
    RunReport,
    RunStatus,
    Severity,
    Step,
    StepOutcome,
    ToolResult,
    Usage,
)

VALID_PLAN = {
    "goal": "Review PR 7 for security issues",
    "rationale": "Fetch the PR, analyze changed files, then report findings.",
    "steps": [
        {
            "description": "Fetch PR metadata and diff",
            "tool": "github",
            "inputs": {"action": "get_files", "repo": "o/r", "number": 7},
            "expected": "changed file list with patches",
        },
        {
            "description": "Static-analysis of changed files",
            "tool": "code_exec",
            "inputs": {"action": "analyze_files", "files": []},
        },
    ],
}


def test_step_from_dict_rejects_unknown_fields():
    with pytest.raises(ValueError, match="unknown step fields"):
        Step.from_dict({"description": "x", "tool": "github", "evil": 1})


def test_step_from_dict_requires_description_and_tool():
    with pytest.raises(ValueError, match="non-empty"):
        Step.from_dict({"description": "", "tool": "github"})


def test_plan_from_dict_requires_non_empty_steps():
    with pytest.raises(ValueError, match="non-empty"):
        Plan.from_dict({"goal": "g", "steps": []})


def test_non_object_inputs_are_type_errors():
    with pytest.raises(TypeError, match="must be an object"):
        Plan.from_dict(["not", "an", "object"])
    with pytest.raises(TypeError, match="must be an object"):
        Step.from_dict({"description": "x", "tool": "t", "inputs": "not-an-object"})


def test_plan_roundtrip():
    plan = Plan.from_dict(VALID_PLAN)
    assert len(plan.steps) == 2
    assert plan.steps[0].max_attempts == 2  # default
    assert json.loads(json.dumps(plan.to_dict()))["steps"][1]["tool"] == "code_exec"


def test_severity_unknown_label_degrades_to_medium():
    assert Severity.coerce("apocalyptic") == Severity.MEDIUM
    assert Severity.coerce("HIGH") == Severity.HIGH


def test_finding_line_coercion():
    assert Finding.from_dict({"file": "a.py", "message": "m", "line": "42"}).line == 42
    assert Finding.from_dict({"file": "a.py", "message": "m"}).line is None


def test_finding_requires_file_and_message():
    with pytest.raises(ValueError):
        Finding.from_dict({"file": "a.py"})
    with pytest.raises(ValueError):
        Finding.from_dict({"message": "m"})


def test_usage_totals():
    usage = Usage()
    usage.add(10, 5)
    usage.add(1, 2)
    assert usage.calls == 2
    assert usage.total_tokens == 18


def test_run_report_serializes_status_and_plan():
    outcome = StepOutcome(
        step=Step.from_dict(VALID_PLAN["steps"][0]),
        status="completed",
        result=ToolResult(tool="github", ok=True, output={"files": []}),
        attempts=1,
    )
    report = RunReport(
        run_id="r1",
        repo="o/r",
        pr_number=7,
        goal="g",
        status=RunStatus.PARTIAL,
        plan=Plan.from_dict(VALID_PLAN),
        steps=[outcome],
    )
    data = report.to_dict()
    assert data["status"] == "partial"
    assert data["plan"]["steps"][0]["tool"] == "github"
    assert data["steps"][0]["result"]["ok"] is True
    # JSON round-trip must never crash.
    json.loads(report.to_json())
"""Data contracts for Patchter: plans, tool results, findings, run reports.

These dataclasses are the agent's "schema contracts" (tracked in MEMORY.md):
everything the planner emits, tools return, and the report renders is one of
these shapes, so validation and JSON serialization live in one place.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Severity(str, Enum):
    """Finding severity, ordered from least to most severe."""

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def coerce(cls, value: str) -> Severity:
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return cls.MEDIUM  # unknown labels degrade to the middle, never crash


class RunStatus(str, Enum):
    SUCCESS = "success"          # plan completed, report produced
    PARTIAL = "partial"          # finished with degradations worth reporting
    FAILED = "failed"            # could not complete; failure documented


@dataclass
class Step:
    """One planned action: which tool to call, with what inputs, why."""

    description: str
    tool: str
    inputs: dict[str, Any] = field(default_factory=dict)
    expected: str = ""
    max_attempts: int = 2

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Step:
        unknown = set(data) - {"description", "tool", "inputs", "expected", "max_attempts"}
        if unknown:
            raise ValueError(f"unknown step fields: {sorted(unknown)}")
        if not data.get("description") or not data.get("tool"):
            raise ValueError("step requires non-empty 'description' and 'tool'")
        inputs = data.get("inputs") or {}
        if not isinstance(inputs, dict):
            raise TypeError("step 'inputs' must be an object")
        return cls(
            description=str(data["description"]),
            tool=str(data["tool"]),
            inputs=inputs,
            expected=str(data.get("expected", "")),
            max_attempts=max(1, int(data.get("max_attempts", 2))),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Plan:
    """The planner's visible output: rationale + ordered steps."""

    goal: str
    rationale: str
    steps: list[Step]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Plan:
        if not isinstance(data, dict):
            raise TypeError("plan must be an object")
        steps_raw = data.get("steps")
        if not isinstance(steps_raw, list) or not steps_raw:
            raise ValueError("plan requires a non-empty 'steps' array")
        steps = [Step.from_dict(item) for item in steps_raw]
        return cls(
            goal=str(data.get("goal", "")),
            rationale=str(data.get("rationale", "")),
            steps=steps,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "rationale": self.rationale,
            "steps": [step.to_dict() for step in self.steps],
        }


@dataclass
class ToolResult:
    """What a tool call returned: ok flag, machine output, error if not ok."""

    tool: str
    ok: bool
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    attempts: int = 1
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StepOutcome:
    """A finished step: its result plus the verification verdict."""

    step: Step
    status: str  # completed | failed | skipped
    result: ToolResult | None = None
    error: str | None = None
    attempts: int = 0

    def to_dict(self) -> dict[str, Any]:
        data = {
            "description": self.step.description,
            "tool": self.step.tool,
            "inputs": self.step.inputs,
            "status": self.status,
            "attempts": self.attempts,
            "error": self.error,
        }
        if self.result is not None:
            data["result"] = self.result.to_dict()
        return data


@dataclass
class Finding:
    """A single review finding with evidence and a suggested fix."""

    file: str
    line: int | None
    severity: Severity
    category: str
    message: str
    suggested_fix: str = ""
    evidence: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Finding:
        required = ["file", "message"]
        for key in required:
            if not data.get(key):
                raise ValueError(f"finding requires non-empty {key!r}")
        line = data.get("line")
        return cls(
            file=str(data["file"]),
            line=int(line) if isinstance(line, (int, str)) and str(line).isdigit() else None,
            severity=Severity.coerce(data.get("severity", "medium")),
            category=str(data.get("category", "general")),
            message=str(data["message"]),
            suggested_fix=str(data.get("suggested_fix", "")),
            evidence=str(data.get("evidence", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["severity"] = self.severity.value
        return data


@dataclass
class Usage:
    """Token accounting across the run, per provider."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def add(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.calls += 1
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class RunReport:
    """The final structured artifact: what happened, why, and what was found."""

    run_id: str
    repo: str
    pr_number: int | None
    goal: str
    status: RunStatus
    plan: Plan | None = None
    steps: list[StepOutcome] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    usage: Usage = field(default_factory=Usage)
    started_at: str = ""
    finished_at: str = ""
    provider: str = ""
    changes: list[dict[str, Any]] = field(default_factory=list)  # file rows for the Changes table
    file_summaries: dict[str, str] = field(default_factory=dict)  # per-file synthesis summaries

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "repo": self.repo,
            "pr_number": self.pr_number,
            "goal": self.goal,
            "status": self.status.value,
            "plan": self.plan.to_dict() if self.plan else None,
            "steps": [step.to_dict() for step in self.steps],
            "findings": [finding.to_dict() for finding in self.findings],
            "failures": self.failures,
            "summary": self.summary,
            "usage": self.usage.to_dict(),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "provider": self.provider,
            "changes": self.changes,
            "file_summaries": self.file_summaries,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)
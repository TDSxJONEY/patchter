"""Tests for the executor: retries, replanning, budgets, fault injection."""
import pytest

from patchter.executor import Budgets, execute_plan
from patchter.faults import FaultInjector, github_fault_result
from patchter.schemas import Plan, Step, ToolResult
from patchter.trace import TraceLogger

CONTEXT = {"repo": "o/r", "number": 7}


class FakeTool:
    """Scriptable tool: returns queued results, records every call."""

    def __init__(self, name, results):
        self.name = name
        self.description = f"fake {name}"
        self.results = list(results)
        self.calls = []

    def run(self, **inputs):
        self.calls.append(inputs)
        item = self.results.pop(0) if self.results else ToolResult(
            tool=self.name, ok=False, error="no scripted result"
        )
        if callable(item):
            item = item()
        return item

    def spec(self):
        return {"name": self.name, "description": self.description, "inputs": {}}


def plan_of(*steps):
    return Plan(goal="g", rationale="r", steps=[Step(**s) for s in steps])


def run(plan, registry, planner_fn=None, budgets=None, injector=None):
    tracer = TraceLogger(path=None, echo=False)
    result = execute_plan(
        plan,
        registry,
        tracer,
        context=CONTEXT,
        planner_fn=planner_fn,
        budgets=budgets or Budgets(),
        injector=injector or FaultInjector(),
    )
    return result, tracer


# ---------- happy path ----------


def test_steps_run_in_order_and_outputs_merge():
    github = FakeTool("github", [ToolResult(tool="github", ok=True, output={"files": ["a.py"]})])
    code = FakeTool("code_exec", [ToolResult(tool="code_exec", ok=True, output={"findings": []})])
    plan = plan_of(
        {"description": "fetch", "tool": "github", "inputs": {"action": "get_files"},
         "expected": "files"},
        {"description": "analyze", "tool": "code_exec", "inputs": {"action": "analyze_files"}},
    )
    result, _tracer = run(plan, {"github": github, "code_exec": code})
    assert [o.status for o in result.outcomes] == ["completed", "completed"]
    assert result.failures == []
    assert result.merged_output("get_files")["files"] == ["a.py"]
    # context injection filled repo/number for the github step
    assert github.calls[0]["repo"] == "o/r"
    assert github.calls[0]["number"] == 7


def test_analyze_step_receives_fetched_contents_via_output_routing():
    """The LLM omits 'files'; the executor wires in earlier tool outputs."""
    github = FakeTool("github", [
        ToolResult(tool="github", ok=True, output={
            "contents": [{"filename": "a.py", "content": "x = 1\n"}],
            "skipped": [],
        })
    ])
    code = FakeTool("code_exec", [ToolResult(tool="code_exec", ok=True, output={"findings": []})])
    plan = plan_of(
        {"description": "fetch contents", "tool": "github",
         "inputs": {"action": "get_contents"}, "expected": "contents"},
        {"description": "analyze", "tool": "code_exec",
         "inputs": {"action": "analyze_files"}, "expected": "findings"},
    )
    result, _ = run(plan, {"github": github, "code_exec": code})
    assert [o.status for o in result.outcomes] == ["completed", "completed"]
    assert code.calls[0]["files"] == [{"filename": "a.py", "content": "x = 1\n"}]


def test_analyze_step_falls_back_to_file_list_when_no_contents_step():
    github = FakeTool("github", [
        ToolResult(tool="github", ok=True, output={"files": [
            {"filename": "a.py", "patch": "@@ x"}
        ]})
    ])
    code = FakeTool("code_exec", [ToolResult(tool="code_exec", ok=True, output={"findings": []})])
    plan = plan_of(
        {"description": "list files", "tool": "github",
         "inputs": {"action": "get_files"}, "expected": "file list"},
        {"description": "analyze", "tool": "code_exec",
         "inputs": {"action": "analyze_files"}, "expected": "findings"},
    )
    result, _ = run(plan, {"github": github, "code_exec": code})
    assert [o.status for o in result.outcomes] == ["completed", "completed"]
    assert code.calls[0]["files"] == [{"filename": "a.py", "patch": "@@ x"}]


def test_low_github_quota_is_traced_before_it_fails():
    """Quota pressure is an early-warning signal, not just a failure detail."""
    github = FakeTool("github", [ToolResult(tool="github", ok=True, output={"sha": "x"})])
    github.last_rate_limit = {"limit": 60, "remaining": 2, "reset_in": 900, "resource": "core"}
    plan = plan_of({"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"},
                    "expected": "pr"})
    _, tracer = run(plan, {"github": github})
    events = [e for e in tracer.events if e["event"] == "github_rate_limit"]
    assert len(events) == 1
    assert events[0]["remaining"] == 2
    assert events[0]["reset_in"] == 900


def test_healthy_quota_is_not_traced():
    github = FakeTool("github", [ToolResult(tool="github", ok=True, output={"sha": "x"})])
    github.last_rate_limit = {"limit": 5000, "remaining": 4321, "reset_in": 900}
    plan = plan_of({"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"},
                    "expected": "pr"})
    _, tracer = run(plan, {"github": github})
    assert not any(e["event"] == "github_rate_limit" for e in tracer.events)


def test_unknown_tool_fails_the_step_without_crashing():
    plan = plan_of({"description": "x", "tool": "telepathy", "inputs": {}})
    result, _ = run(plan, {})
    assert result.outcomes[0].status == "failed"
    assert "unknown tool" in result.failures[0]["error"]


# ---------- retries ----------


def test_retry_succeeds_within_max_attempts():
    flaky = FakeTool("github", [
        ToolResult(tool="github", ok=False, error="timeout"),
        ToolResult(tool="github", ok=True, output={"sha": "abc"}),
    ])
    plan = plan_of({"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"},
                    "expected": "pr", "max_attempts": 2})
    result, tracer = run(plan, {"github": flaky})
    assert result.outcomes[0].status == "completed"
    assert result.outcomes[0].attempts == 2
    assert len(flaky.calls) == 2
    assert any(e["event"] == "error" for e in tracer.events)


def test_retries_exhausted_records_failure():
    broken = FakeTool("github", [ToolResult(tool="github", ok=False, error="always down")])
    plan = plan_of({"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"},
                    "expected": "pr", "max_attempts": 2})
    result, _ = run(plan, {"github": broken})
    assert result.outcomes[0].status == "failed"
    assert result.outcomes[0].attempts == 2
    assert len(result.failures) == 1


def test_empty_output_fails_verification():
    # scripted twice: attempt 1 fails verification, attempt 2 confirms it
    empty = FakeTool("github", [ToolResult(tool="github", ok=True, output={})] * 2)
    plan = plan_of({"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"},
                    "expected": "pr"})
    result, _ = run(plan, {"github": empty})
    assert result.outcomes[0].status == "failed"
    assert "verification failed" in result.outcomes[0].error


# ---------- replanning ----------


def test_replan_replaces_remaining_plan_from_its_start():
    """Regression test: the first step of a replanned plan must actually run."""
    broken = FakeTool("github", [ToolResult(tool="github", ok=False, error="down")])
    fixed = FakeTool("github", [ToolResult(tool="github", ok=True, output={"ok": 1})])
    registry = {"github": broken}
    original = plan_of(
        {"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"}, "expected": "pr"}
    )
    replanned = plan_of(
        {"description": "retry differently", "tool": "github",
         "inputs": {"action": "get_pr"}, "expected": "pr"}
    )

    def planner_fn(failure):
        registry["github"] = fixed  # the new plan runs against the fixed tool
        return replanned

    result, tracer = run(original, registry, planner_fn=planner_fn)
    assert [o.status for o in result.outcomes] == ["failed", "completed"]
    assert result.replans == 1
    assert len(fixed.calls) == 1  # the replanned step actually executed
    assert any(e["event"] == "replan" for e in tracer.events)


def test_replan_budget_is_enforced():
    broken = FakeTool("github", [ToolResult(tool="github", ok=False, error="down")] * 10)
    original = plan_of(
        {"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"}, "expected": "pr"}
    )
    calls = {"n": 0}

    def planner_fn(failure):
        calls["n"] += 1
        return original  # planner keeps proposing the same broken step

    result, _ = run(
        original, {"github": broken}, planner_fn=planner_fn, budgets=Budgets(max_replans=2)
    )
    assert calls["n"] == 2  # replanned twice, then gave up
    assert result.replans == 2


def test_failing_replanner_degrades_gracefully():
    broken = FakeTool("github", [ToolResult(tool="github", ok=False, error="down")] * 5)
    original = plan_of(
        {"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"}, "expected": "pr"}
    )

    def exploding_planner(failure):
        raise RuntimeError("planner is down too")

    result, tracer = run(original, {"github": broken}, planner_fn=exploding_planner)
    assert result.outcomes[0].status == "failed"
    assert any(
        e["event"] == "error" and "replan failed" in str(e.get("message", ""))
        for e in tracer.events
    )


def test_step_budget_stops_the_run():
    tools = {"github": FakeTool("github", [ToolResult(tool="github", ok=True, output={"a": 1})] * 10)}
    long_plan = plan_of(*[
        {"description": f"step {i}", "tool": "github", "inputs": {"action": "get_pr"},
         "expected": "pr"}
        for i in range(10)
    ])
    result, _tracer = run(long_plan, tools, budgets=Budgets(max_steps=3))
    completed = [o for o in result.outcomes if o.status == "completed"]
    assert len(completed) == 3
    assert any("budget" in f["reason"] for f in result.failures)


# ---------- fault injection ----------


def test_github_timeout_fires_once_then_recovers():
    injector = FaultInjector("github_timeout")
    fault = github_fault_result(injector)
    assert fault is not None and not fault.ok
    assert github_fault_result(injector) is None  # fires exactly once


def test_injected_timeout_is_retried_by_the_executor():
    github = FakeTool("github", [ToolResult(tool="github", ok=True, output={"sha": "x"})])
    plan = plan_of({"description": "fetch", "tool": "github", "inputs": {"action": "get_pr"},
                    "expected": "pr", "max_attempts": 2})
    result, tracer = run(plan, {"github": github}, injector=FaultInjector("github_timeout"))
    assert result.outcomes[0].status == "completed"
    assert result.outcomes[0].attempts == 2  # fault consumed attempt 1
    assert any(e.get("fault") == "github_timeout" for e in tracer.events)


def test_faulty_llm_429_is_recovered_by_client_retry():
    """The injected 429 fires INSIDE the retry loop: attempt 1 dies, attempt
    2 (mock provider) succeeds — proving the client's own recovery handles it."""
    from patchter.config import ProviderSpec
    from patchter.faults import FaultyLLMClient

    mock_provider = ProviderSpec(
        name="mock", kind="mock", base_url="", api_key="", model="m"
    )
    faulty = FaultyLLMClient(
        [mock_provider], max_retries=2, sleep=lambda s: None, jitter=lambda: 0.0,
        injector=FaultInjector("llm_429"),
    )
    first = faulty.complete([{"role": "user", "content": "x"}], purpose="plan")
    assert first.provider == "mock"
    assert first.attempts == 2  # one burned on the injected 429
    # the fault is one-shot: the next call goes through untouched
    second = faulty.complete([{"role": "user", "content": "x"}], purpose="synthesis")
    assert second.attempts == 1


def test_unknown_fault_is_rejected_at_construction():
    with pytest.raises(ValueError, match="unknown fault"):
        FaultInjector("drop_database")
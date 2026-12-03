"""Tests for the planner: happy path, repair round, and loud failure."""
import pytest

from patchter.llm_client import LLMResponse
from patchter.planner import PlanError, build_plan
from patchter.trace import TraceLogger

TOOL_SPECS = [
    {
        "name": "github",
        "description": "github actions: get_pr, get_files, upsert_comment",
        "inputs": {"action": "get_files", "repo": "...", "number": 1},
    },
    {"name": "code_exec", "description": "analyze_files", "inputs": {"action": "analyze_files"}},
]

VALID_PLAN_JSON = """
{"rationale": "fetch then analyze",
 "steps": [
   {"description": "Fetch PR metadata", "tool": "github",
    "inputs": {"action": "get_pr", "repo": "o/r", "number": 7},
    "expected": "pr metadata"},
   {"description": "Analyze changed files", "tool": "code_exec",
    "inputs": {"action": "analyze_files"},
    "expected": "findings list"}
 ]}
"""


class StubClient:
    """Scripted stand-in for LLMClient; records the messages it received."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.providers = [type("P", (), {"name": "mock", "model": "mock-model"})()]
        self.calls = []

    def complete(self, messages, *, purpose="", want_json=False, **kwargs):
        self.calls.append({"purpose": purpose, "messages": list(messages), "want_json": want_json})
        if not self.responses:
            raise AssertionError("stub client ran out of scripted responses")
        text = self.responses.pop(0)
        return LLMResponse(
            text=text, provider="mock", model="mock-model",
            prompt_tokens=1, completion_tokens=1, attempts=1,
        )


def make(client):
    tracer = TraceLogger(path=None, echo=False)
    return build_plan(
        client,
        tracer,
        goal="Review PR 7 for security issues",
        repo="o/r",
        number=7,
        tool_specs=TOOL_SPECS,
    ), tracer


def test_valid_plan_is_returned_and_traced():
    plan, tracer = make(StubClient([VALID_PLAN_JSON]))
    assert len(plan.steps) == 2
    assert plan.goal == "Review PR 7 for security issues"  # goal backfilled
    assert [e["event"] for e in tracer.events] == ["llm_call", "llm_result", "plan"]


def test_goal_from_model_is_kept_when_present():
    payload = VALID_PLAN_JSON.replace('"rationale"', '"goal": "be terse", "rationale"')
    plan, _ = make(StubClient([payload]))
    assert plan.goal == "be terse"


def test_invalid_json_triggers_exactly_one_repair_then_succeeds():
    client = StubClient(["not json at all", VALID_PLAN_JSON])
    plan, tracer = make(client)
    assert len(plan.steps) == 2
    assert [c["purpose"] for c in client.calls] == ["plan", "plan-repair"]
    # the repair message must quote the validation error back to the model
    repair_msg = client.calls[1]["messages"][-1]["content"]
    assert "not valid JSON" in repair_msg
    assert any(e["event"] == "error" for e in tracer.events)


def test_unknown_tool_is_rejected_and_repair_still_fails_loudly():
    bad = """
    {"rationale": "use magic", "steps": [
      {"description": "do magic", "tool": "telepathy", "inputs": {}, "expected": "x"}]}
    """
    with pytest.raises(PlanError, match="no valid plan"):
        make(StubClient([bad, bad]))
    # 1 initial + 1 repair attempt, then give up


def test_valid_json_but_wrong_shape_fails_loudly():
    with pytest.raises(PlanError):
        make(StubClient(['{"steps": []}', '{"steps": []}']))


def test_json_mode_requested():
    client = StubClient([VALID_PLAN_JSON])
    make(client)
    assert client.calls[0]["want_json"] is True


def test_prompt_lists_only_registry_tools():
    client = StubClient([VALID_PLAN_JSON])
    make(client)
    prompt = client.calls[0]["messages"][1]["content"]
    assert "code_exec" in prompt
    assert "telepathy" not in prompt
    assert "o/r#7" in prompt  # PR context is passed to the planner


def test_review_rules_reach_the_prompt():
    from patchter.planner import STRICTNESS_GUIDANCE, ReviewRules

    rules = ReviewRules(
        strictness="strict",
        ignore_paths=("docs/**",),
        custom_instructions="flag TODO comments",
    )
    client = StubClient([VALID_PLAN_JSON])
    tracer = TraceLogger(path=None, echo=False)
    build_plan(
        client,
        tracer,
        goal="g",
        repo="o/r",
        number=7,
        tool_specs=TOOL_SPECS,
        rules=rules,
    )
    user_prompt = client.calls[0]["messages"][1]["content"]
    assert "Review policy:" in user_prompt
    assert STRICTNESS_GUIDANCE["strict"] in user_prompt
    assert "docs/**" in user_prompt
    assert "flag TODO comments" in user_prompt


def test_no_rules_means_no_policy_section():
    client = StubClient([VALID_PLAN_JSON])
    tracer = TraceLogger(path=None, echo=False)
    build_plan(
        client,
        tracer,
        goal="g",
        repo="o/r",
        number=7,
        tool_specs=TOOL_SPECS,
        rules=None,
    )
    assert "Review policy:" not in client.calls[0]["messages"][1]["content"]
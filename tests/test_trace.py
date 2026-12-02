"""Tests for the JSONL trace logger (offline)."""
import json

from patchter.trace import TraceLogger


def test_events_are_persisted_as_jsonl(tmp_path):
    path = tmp_path / "out" / "trace.jsonl"
    with TraceLogger(path, echo=False, clock=lambda: 1000.0) as trace:
        trace.log("plan", steps=2)
        trace.tool_call("github", {"action": "get_files"})
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first == {"ts": 1000.0, "event": "plan", "steps": 2}
    assert json.loads(lines[1])["event"] == "tool_call"


def test_events_are_also_buffered_in_memory():
    trace = TraceLogger(path=None, echo=False)
    trace.llm_call("nvidia", "m", "planning")
    assert trace.events[-1]["event"] == "llm_call"
    assert trace.events[-1]["model"] == "m"


def test_non_json_values_are_coerced_not_crashed(tmp_path):
    path = tmp_path / "trace.jsonl"
    with TraceLogger(path, echo=False) as trace:
        trace.log("weird", obj=object())  # default=str must keep JSON valid
    for line in path.read_text(encoding="utf-8").splitlines():
        json.loads(line)  # must not raise


def test_wrappers_emit_expected_event_names():
    trace = TraceLogger(path=None, echo=False)
    trace.run_start("r1", "g", "o/r", 3)
    trace.llm_result("mock", "m", 42, "plan")
    trace.plan("why", 2)
    trace.replan("tool failed", 1)
    trace.step_start(0, "github", "fetch")
    trace.tool_result("github", ok=False, duration_ms=5, error="boom")
    trace.error("bad", detail="x")
    trace.run_end("partial", findings=1, failures=1)
    names = [e["event"] for e in trace.events]
    assert names == [
        "run_start",
        "llm_result",
        "plan",
        "replan",
        "step_start",
        "tool_result",
        "error",
        "run_end",
    ]